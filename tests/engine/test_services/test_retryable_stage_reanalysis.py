"""Contract tests for targeted reanalysis of retryable stage failures."""

from __future__ import annotations

import asyncio
import hashlib
import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
from engine.api.routes import analysis
from engine.api.schemas.analysis import AnalysisBatchRequest
from engine.core.database import Database
from engine.pipeline.models import PipelineResult, StageOutcome
from engine.services.analyzer import analyze_photo
from engine.services.cache import get_active_result, store_result
from engine.services.queue import enqueue_library, enqueue_photos, has_retryable_stage_failure
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from pydantic import ValidationError

LIBRARY = "test-library"
VERSION = "v1-test"
HEALTHY = StageOutcome(status="ok", reason="completed")
RETRYABLE = StageOutcome(status="failed", reason="error", retryable=True)
PERMANENT = StageOutcome(status="failed", reason="error", retryable=False)


@pytest.mark.parametrize(
    "payload",
    [
        None,
        "",
        "{corrupt",
        "[" * 2000 + "]" * 2000,
        "[]",
        "42",
        "null",
        "{}",
        '{"stage_outcomes":[]}',
        '{"stage_outcomes":{"stage":42}}',
        '{"stage_outcomes":{"stage":{"status":"failed","retryable":false}}}',
        '{"stage_outcomes":{"stage":{"status":"failed","retryable":1}}}',
        '{"stage_outcomes":{"stage":{"status":"failed","retryable":"true"}}}',
        '{"stage_outcomes":{"stage":{"status":"failed"}}}',
        '{"extra":NaN,"stage_outcomes":{"stage":{"status":"failed","retryable":true}}}',
    ],
)
def test_retryable_stage_failure_rejects_ineligible_payloads(payload: str | None) -> None:
    assert has_retryable_stage_failure(payload) is False


@pytest.mark.parametrize("status", ["ok", "skipped", "unavailable", "failed"])
def test_retryable_stage_failure_requires_failed_status(status: str) -> None:
    payload = json.dumps(
        {"stage_outcomes": {"unknown": None, "species": {"status": status, "retryable": True}}}
    )
    assert has_retryable_stage_failure(payload) is (status == "failed")


@pytest.fixture
async def db(tmp_path: Path) -> AsyncIterator[Database]:
    database = Database(tmp_path / "retry.db")
    await database.connect()
    try:
        async with database.transaction() as conn:
            await conn.execute(
                "INSERT INTO libraries(id,display_name,parent_path,root_path,created_at,"
                "last_opened_at) VALUES(?,?,?,?,?,?)",
                (LIBRARY, "Birds", str(tmp_path), str(tmp_path), "2026-04-24", "2026-04-24"),
            )
        yield database
    finally:
        await database.close()


def _result(photo_id: str, stage: StageOutcome | None) -> PipelineResult:
    return PipelineResult(
        photo_id=photo_id,
        detections=[],
        best=None,
        bird_count=0,
        pipeline_version=VERSION,
        duration_ms=0,
        stage_outcomes={"species": stage} if stage else {},
    )


async def _add_photo(
    db: Database,
    directory: Path,
    photo_id: str,
    stage: StageOutcome | None = None,
    *,
    hashed: bool = True,
    needs_scan: bool = False,
) -> Path:
    path = directory / f"{photo_id}.jpg"
    contents = photo_id.encode()
    path.write_bytes(contents)
    stat = path.stat()
    async with db.transaction() as conn:
        await conn.execute(
            "INSERT INTO photos(id,file_path,file_name,file_size,file_mtime,created_at,"
            "library_id,file_hash,input_needs_scan) VALUES(?,?,?,?,?,?,?,?,?)",
            (
                photo_id,
                str(path),
                path.name,
                stat.st_size,
                datetime.fromtimestamp(stat.st_mtime, tz=UTC).isoformat(),
                "2026-04-24",
                LIBRARY,
                hashlib.sha256(contents).hexdigest() if hashed else None,
                int(needs_scan),
            ),
        )
    if stage is not None:
        await store_result(db, photo_id, _result(photo_id, stage))
    return path


async def _queued_photos(db: Database) -> set[str]:
    async with db.read_snapshot() as conn, conn.execute("SELECT photo_id FROM task_queue") as cur:
        return {row["photo_id"] for row in await cur.fetchall()}


async def test_enqueue_library_retry_filters_results_and_deduplicates(
    db: Database,
    tmp_path: Path,
) -> None:
    for photo_id in ("retry", "inactive", "stale"):
        await _add_photo(db, tmp_path, photo_id, RETRYABLE)
    await _add_photo(db, tmp_path, "no-hash", RETRYABLE, hashed=False)
    await _add_photo(db, tmp_path, "needs-scan", RETRYABLE, needs_scan=True)
    await _add_photo(db, tmp_path, "healthy", HEALTHY)
    await _add_photo(db, tmp_path, "permanent", PERMANENT)
    await _add_photo(db, tmp_path, "unanalyzed")

    async with db.transaction() as conn:
        await conn.execute("UPDATE analysis_results SET is_active=0 WHERE photo_id='inactive'")
        await conn.execute("UPDATE photos SET input_revision=input_revision+1 WHERE id='stale'")

    assert (
        await enqueue_library(
            db,
            LIBRARY,
            current_pipeline_version=VERSION,
            retry_stage_failures=True,
        )
        == 1
    )
    assert (
        await enqueue_library(
            db,
            LIBRARY,
            current_pipeline_version=VERSION,
            retry_stage_failures=True,
        )
        == 0
    )
    assert await _queued_photos(db) == {"retry"}


@pytest.mark.parametrize("options", [{}, {"retry_stage_failures": False}])
async def test_enqueue_library_default_still_skips_analyzed_photos(
    db: Database,
    tmp_path: Path,
    options: dict[str, bool],
) -> None:
    await _add_photo(db, tmp_path, "retry", RETRYABLE)
    await _add_photo(db, tmp_path, "unanalyzed")

    assert await enqueue_library(db, LIBRARY, current_pipeline_version=VERSION, **options) == 1
    assert await _queued_photos(db) == {"unanalyzed"}


def _pipeline() -> MagicMock:
    pipeline = MagicMock(is_ready=True, pipeline_version=VERSION)

    async def analyze(_path: Path, *, photo_id: str) -> PipelineResult:
        return _result(photo_id, HEALTHY)

    pipeline.analyze = AsyncMock(side_effect=analyze)
    return pipeline


@pytest.mark.parametrize(
    ("stage", "expect_cache"),
    [(RETRYABLE, False), (PERMANENT, True), (HEALTHY, True), (None, True)],
    ids=["retryable", "permanent", "healthy", "legacy"],
)
async def test_analyze_photo_reuses_cache_without_retryable_failures(
    db: Database,
    tmp_path: Path,
    stage: StageOutcome | None,
    expect_cache: bool,
) -> None:
    photo_id = "cached"
    path = await _add_photo(db, tmp_path, photo_id, stage)
    cached = _result(photo_id, stage)
    if stage is None:
        await store_result(db, photo_id, cached)
        async with db.transaction() as conn:
            await conn.execute(
                "UPDATE analysis_results SET result_json=? WHERE photo_id=?",
                (cached.model_dump_json(exclude={"stage_outcomes"}), photo_id),
            )

    pipeline = _pipeline()
    outcome = await analyze_photo(db, pipeline, photo_id, force_rerun=False)

    assert outcome.from_cache is expect_cache
    if expect_cache:
        pipeline.analyze.assert_not_awaited()
        assert outcome.result == cached
    else:
        pipeline.analyze.assert_awaited_once_with(path, photo_id=photo_id)
        assert outcome.result == _result(photo_id, HEALTHY)
        assert await get_active_result(db, photo_id) == outcome.result


def test_analysis_batch_request_rerun_modes() -> None:
    default = AnalysisBatchRequest(library_id=LIBRARY)
    assert (default.force_rerun, default.retry_stage_failures) == (False, False)
    assert AnalysisBatchRequest(library_id=LIBRARY, retry_stage_failures=True).retry_stage_failures
    assert AnalysisBatchRequest(library_id=LIBRARY, force_rerun=True).force_rerun
    with pytest.raises(ValidationError, match="mutually exclusive"):
        AnalysisBatchRequest(library_id=LIBRARY, force_rerun=True, retry_stage_failures=True)


@pytest.fixture
async def batch_client(db: Database) -> AsyncIterator[tuple[AsyncClient, MagicMock]]:
    app = FastAPI()
    app.include_router(analysis.router)
    pipeline = _pipeline()
    app.state.db = db
    app.state.pipeline = pipeline
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            yield client, pipeline
    finally:
        worker = analysis._workers.pop(LIBRARY, None)
        if worker is not None:
            await asyncio.wait_for(worker, timeout=5)


async def test_batch_rejects_conflicting_rerun_modes(
    batch_client: tuple[AsyncClient, MagicMock],
) -> None:
    client, pipeline = batch_client
    response = await client.post(
        "/analysis/batch",
        json={"library_id": LIBRARY, "force_rerun": True, "retry_stage_failures": True},
    )
    assert response.status_code == 422
    pipeline.analyze.assert_not_awaited()


async def test_batch_retry_conflicts_with_active_tasks(
    batch_client: tuple[AsyncClient, MagicMock],
    db: Database,
    tmp_path: Path,
) -> None:
    client, pipeline = batch_client
    await _add_photo(db, tmp_path, "pending")
    assert await enqueue_photos(db, LIBRARY, ["pending"]) == 1

    response = await client.post(
        "/analysis/batch",
        json={"library_id": LIBRARY, "retry_stage_failures": True},
    )
    assert response.status_code == 409
    assert await _queued_photos(db) == {"pending"}
    pipeline.analyze.assert_not_awaited()


async def test_batch_retry_reanalyzes_only_eligible_photos(
    batch_client: tuple[AsyncClient, MagicMock],
    db: Database,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, pipeline = batch_client
    retry_path = await _add_photo(db, tmp_path, "retry", RETRYABLE)
    await _add_photo(db, tmp_path, "healthy", HEALTHY)
    await _add_photo(db, tmp_path, "needs-scan", RETRYABLE, needs_scan=True)
    await _add_photo(db, tmp_path, "no-hash", RETRYABLE, hashed=False)

    start_worker = MagicMock(wraps=analysis.start_library_worker)
    monkeypatch.setattr(analysis, "start_library_worker", start_worker)
    response = await client.post(
        "/analysis/batch",
        json={"library_id": LIBRARY, "retry_stage_failures": True},
    )

    assert response.status_code == 200, response.text
    assert response.json()["enqueued"] == 1
    start_worker.assert_called_once_with(
        db,
        pipeline,
        LIBRARY,
        analysis.settings.analysis_concurrency,
        force_rerun=True,
    )
    await asyncio.wait_for(analysis._workers[LIBRARY], timeout=5)
    pipeline.analyze.assert_awaited_once_with(retry_path, photo_id="retry")
    assert await _queued_photos(db) == {"retry"}
    assert await get_active_result(db, "healthy") == _result("healthy", HEALTHY)
    assert await get_active_result(db, "retry") == _result("retry", HEALTHY)


async def test_batch_retry_without_candidates_preserves_terminal_tasks(
    batch_client: tuple[AsyncClient, MagicMock], db: Database, tmp_path: Path
) -> None:
    client, pipeline = batch_client
    await _add_photo(db, tmp_path, "completed", HEALTHY)
    assert await enqueue_photos(db, LIBRARY, ["completed"]) == 1
    async with db.transaction() as conn:
        await conn.execute("UPDATE task_queue SET status='completed' WHERE photo_id='completed'")

    response = await client.post(
        "/analysis/batch",
        json={"library_id": LIBRARY, "retry_stage_failures": True},
    )

    assert response.status_code == 200, response.text
    assert response.json()["enqueued"] == 0
    assert response.json()["stats"]["completed"] == 1
    assert await _queued_photos(db) == {"completed"}
    pipeline.analyze.assert_not_awaited()
