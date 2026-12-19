"""Cross-service regressions for input changes, task control, and write ownership."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import shutil
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock
from xml.etree import ElementTree

import pytest
from engine.api.schemas.export import ExportLibraryRequest
from engine.core.database import Database
from engine.main import create_app
from engine.pipeline.models import (
    BirdAnalysis,
    BoundingBox,
    PipelineResult,
    QualityGrade,
    QualityScores,
)
from engine.services.analyzer import analyze_photo
from engine.services.cache import get_active_result, get_result_for_version, store_result
from engine.services.decisions import (
    Decision,
    get_decision,
    list_species_overrides,
    set_decision,
    set_species_override,
)
from engine.services.exporter import ExportError, export_library
from engine.services.photo_input import StalePhotoInputError, source_fingerprint
from engine.services.queue import (
    TaskStatus,
    cancel_library,
    enqueue_library,
    enqueue_photos,
    get_library_control,
    get_task_force_rerun,
    mark_failed_with_retry,
    pause_library,
    pick_next,
    recover_on_startup,
    resume_library,
)
from engine.services.scanner import backfill_hashes, scan_library
from engine.services.thumbnail import ensure_thumbnails_for_photo
from httpx import ASGITransport, AsyncClient
from PIL import Image


def result(photo_id: str, version: str = "v-test") -> PipelineResult:
    bird = BirdAnalysis(
        bbox=BoundingBox(x1=1, y1=2, x2=40, y2=35, confidence=0.9),
        quality=QualityScores(clipiqa=0.7, hyperiqa=0.7, combined=0.7),
        grade=QualityGrade.USABLE,
    )
    return PipelineResult(
        photo_id=photo_id,
        detections=[bird],
        best=bird,
        bird_count=1,
        pipeline_version=version,
        duration_ms=1,
    )


@pytest.fixture
async def source(tmp_path: Path):
    root = tmp_path / "photos"
    root.mkdir()
    image = root / "a.jpg"
    Image.new("RGB", (64, 48), "red").save(image)
    db = Database(tmp_path / "test.db")
    await db.connect()
    async with db.transaction() as conn:
        await conn.execute(
            "INSERT INTO libraries(id,display_name,parent_path,root_path,"
            "created_at,last_opened_at) "
            "VALUES('L','original',?,?,?,?)",
            (str(tmp_path), str(root), "2026", "2026"),
        )
    await scan_library(db, "L", root)
    await backfill_hashes(db, "L")
    async with db.conn.execute("SELECT id FROM photos") as cur:
        photo_id = str((await cur.fetchone())[0])
    yield db, root, image, photo_id
    await db.close()


async def test_failed_writer_cannot_rollback_another_task(source):
    db, _, _, _ = source
    first_entered, second_waiting, release = asyncio.Event(), asyncio.Event(), asyncio.Event()
    second_entered = asyncio.Event()

    async def failing_writer():
        with pytest.raises(ValueError):
            async with db.transaction() as conn:
                await conn.execute("UPDATE libraries SET display_name='rolled-back' WHERE id='L'")
                first_entered.set()
                await release.wait()
                raise ValueError("injected failure")

    async def successful_writer():
        second_waiting.set()
        async with db.transaction() as conn:
            second_entered.set()
            async with conn.execute("SELECT display_name FROM libraries WHERE id='L'") as cur:
                assert (await cur.fetchone())[0] == "original"
            await conn.execute("UPDATE libraries SET display_name='committed' WHERE id='L'")

    first = asyncio.create_task(failing_writer())
    await first_entered.wait()
    second = asyncio.create_task(successful_writer())
    await second_waiting.wait()
    assert not second_entered.is_set()
    release.set()
    await asyncio.gather(first, second)
    async with db.conn.execute("SELECT display_name FROM libraries WHERE id='L'") as cur:
        assert (await cur.fetchone())[0] == "committed"


async def test_nested_service_transaction_keeps_outer_ownership(source):
    db, _, _, pid = source
    async with db.transaction() as conn:
        await set_decision(db, pid, Decision.SELECT)
        with pytest.raises(ValueError):
            async with db.transaction():
                await set_decision(db, pid, Decision.REJECT)
                raise ValueError("rollback only nested work")
        assert await get_decision(db, pid) is Decision.SELECT
        await conn.execute("UPDATE libraries SET display_name='outer' WHERE id='L'")
    assert await get_decision(db, pid) is Decision.SELECT


async def test_relinked_copy_can_reuse_analysis_and_export_existing_xmp(source, tmp_path: Path):
    db, root, image, photo_id = source
    original_xmp = b"""<x:xmpmeta xmlns:x="adobe:ns:meta/">
      <rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">
        <rdf:Description rdf:about="" xmlns:edit="https://example.com/photo-edit/"
          edit:History="original-edit-history"/>
      </rdf:RDF>
    </x:xmpmeta>"""
    Image.new("RGB", (64, 48), "blue").save(image, xmp=original_xmp)
    original_bytes = image.read_bytes()
    await scan_library(db, "L", root)
    await backfill_hashes(db, "L")
    prior_result = result(photo_id)
    await store_result(
        db,
        photo_id,
        prior_result,
        source_path=str(image),
        source_hash=hashlib.sha256(original_bytes).hexdigest(),
        fingerprint=source_fingerprint(image),
    )
    await set_decision(db, photo_id, Decision.SELECT)

    moved_root = tmp_path / "迁移位置 (副本)"
    moved_root.mkdir()
    relocated = moved_root / image.name
    shutil.copyfile(image, relocated)
    image.unlink()
    root.rmdir()

    app = create_app()
    app.state.db = db
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post("/library/L/relink", json={"root_path": str(moved_root)})
    assert response.status_code == 200, response.text
    assert response.json()["matched_photos"] == 1
    assert await get_active_result(db, photo_id) == prior_result
    assert await get_decision(db, photo_id) is Decision.SELECT

    pipeline = MagicMock(is_ready=True, pipeline_version=prior_result.pipeline_version)
    pipeline.analyze = AsyncMock()
    assert (await analyze_photo(db, pipeline, photo_id)).from_cache
    pipeline.analyze.assert_not_awaited()

    exported = await export_library(
        db,
        "L",
        ExportLibraryRequest(target_dir=str(tmp_path / "交付"), include_xmp_sidecars=True),
    )
    assert exported.exported_count == 1 and exported.xmp_count == 1
    output = Path(exported.output_dir) / image.name
    with Image.open(output) as copy, Image.open(relocated) as original:
        assert copy.tobytes() == original.tobytes()
        packet = ElementTree.fromstring(copy.info["xmp"])
    description = packet.find(".//{http://www.w3.org/1999/02/22-rdf-syntax-ns#}Description")
    assert description is not None
    assert description.get("{https://example.com/photo-edit/}History") == "original-edit-history"
    rating = "{http://ns.adobe.com/xap/1.0/}Rating"
    assert (description.get(rating) or description.findtext(rating)) == "5"
    assert relocated.read_bytes() == original_bytes


async def test_cancelled_transaction_rolls_back_and_releases_owner(source):
    db, _, _, _ = source
    entered = asyncio.Event()

    async def writer():
        async with db.transaction() as conn:
            await conn.execute("UPDATE libraries SET display_name='cancelled' WHERE id='L'")
            entered.set()
            await asyncio.Event().wait()

    task = asyncio.create_task(writer())
    await entered.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    async with (
        db.transaction() as conn,
        conn.execute("SELECT display_name FROM libraries WHERE id='L'") as cur,
    ):
        assert (await cur.fetchone())[0] == "original"


async def test_rescan_changes_all_derivatives_but_preserves_manual_history(source, tmp_path: Path):
    db, root, image, pid = source
    await store_result(db, pid, result(pid))
    await set_decision(db, pid, Decision.SELECT)
    await set_species_override(
        db,
        pid,
        0,
        {
            "canonical_sci": "Egretta garzetta",
            "canonical_zh": "白鹭",
            "canonical_en": None,
        },
    )
    old = await ensure_thumbnails_for_photo(db, pid, tmp_path / "thumbs")
    assert old is not None
    async with db.transaction() as conn:
        await conn.execute(
            "UPDATE photos SET scene_id=1,country='中国',province='江苏省' WHERE id=?", (pid,)
        )
    Image.new("RGB", (80, 48), "blue").save(image)
    report = await scan_library(db, "L", root)
    assert report.updated == 1
    await backfill_hashes(db, "L")
    assert await get_result_for_version(db, pid, "v-test") is None
    assert await get_active_result(db, pid) is None
    assert await enqueue_library(db, "L", current_pipeline_version="v-test") == 1
    assert await get_decision(db, pid) is Decision.SELECT
    assert await list_species_overrides(db, "L") == {}
    async with db.conn.execute("SELECT * FROM photos WHERE id=?", (pid,)) as cur:
        row = await cur.fetchone()
    assert row["input_revision"] == 1
    assert all(row[column] is None for column in ("thumb_grid", "scene_id", "country", "province"))
    async with db.conn.execute("SELECT count(*) FROM photo_species_overrides") as cur:
        assert (await cur.fetchone())[0] == 1
    new = await ensure_thumbnails_for_photo(db, pid, tmp_path / "thumbs")
    assert new is not None and new.grid != old.grid
    assert new.grid.read_bytes() != old.grid.read_bytes()


async def test_source_changes_during_inference_cannot_replace_new_active(source):
    db, root, image, pid = source
    entered, release = asyncio.Event(), asyncio.Event()

    async def slow_inference(*args, **kwargs):
        entered.set()
        await release.wait()
        return result(pid)

    pipeline = MagicMock(is_ready=True, pipeline_version="v-test")
    pipeline.analyze = AsyncMock(side_effect=slow_inference)
    task = asyncio.create_task(analyze_photo(db, pipeline, pid))
    await entered.wait()
    Image.new("RGB", (96, 48), "blue").save(image)
    await scan_library(db, "L", root)
    await backfill_hashes(db, "L")
    await store_result(db, pid, result(pid, "new-input"), expected_input_revision=1)
    release.set()
    with pytest.raises(StalePhotoInputError):
        await task
    active = await get_active_result(db, pid)
    assert active is not None and active.pipeline_version == "new-input"


async def test_cached_analysis_records_actual_source_sha(source):
    db, _, image, pid = source
    pipeline = MagicMock(is_ready=True, pipeline_version="v-test")
    pipeline.analyze = AsyncMock(return_value=result(pid))
    await analyze_photo(db, pipeline, pid)
    async with db.conn.execute("SELECT source_hash,source_path FROM analysis_results") as cur:
        row = await cur.fetchone()
    assert row["source_hash"] == hashlib.sha256(image.read_bytes()).hexdigest()
    assert row["source_path"] == str(image)
    assert (await analyze_photo(db, pipeline, pid)).from_cache
    Image.new("RGB", (72, 48), "blue").save(image)
    assert await get_result_for_version(db, pid, "v-test") is None


async def test_concurrent_enqueue_deduplicates_including_duplicate_request_ids(source):
    db, _, _, pid = source
    counts = await asyncio.gather(*[enqueue_photos(db, "L", [pid, pid]) for _ in range(10)])
    assert sum(counts) == 1
    async with db.conn.execute("SELECT count(*) FROM task_queue WHERE status='pending'") as cur:
        assert (await cur.fetchone())[0] == 1


@pytest.mark.parametrize(
    "control,expected", [(pause_library, TaskStatus.PAUSED), (cancel_library, TaskStatus.CANCELLED)]
)
async def test_inflight_failure_respects_persisted_control_after_restart(source, control, expected):
    db, _, _, pid = source
    await enqueue_photos(db, "L", [pid], current_pipeline_version="v-test", force_rerun=True)
    task = await pick_next(db, "L")
    assert task is not None
    await control(db, "L")
    path = db.path
    await db.close()
    await db.connect()
    assert db.path == path
    retried = await mark_failed_with_retry(db, task.id, "transient GPU error")
    assert retried.status is expected
    assert await pick_next(db, "L") is None
    if expected is TaskStatus.PAUSED:
        await resume_library(db, "L")
        resumed = await pick_next(db, "L")
        assert resumed is not None and await get_task_force_rerun(db, resumed)


@pytest.mark.parametrize(
    "control,expected", [(pause_library, "paused"), (cancel_library, "cancelled")]
)
async def test_startup_recovery_keeps_control_intent(source, control, expected):
    db, _, _, pid = source
    await enqueue_photos(db, "L", [pid])
    assert await pick_next(db, "L") is not None
    await control(db, "L")
    await recover_on_startup(db)
    assert await pick_next(db, "L") is None
    async with db.conn.execute("SELECT status FROM task_queue") as cur:
        assert (await cur.fetchone())[0] == expected
    assert (await get_library_control(db, "L"))["desired_state"] == expected


@pytest.mark.parametrize("active_only", [False, True])
async def test_cache_reader_never_resurrects_another_tasks_rolled_back_result(source, active_only):
    db, _, _, pid = source
    original = result(pid)
    original.duration_ms = 100
    await store_result(db, pid, original)
    entered, release = asyncio.Event(), asyncio.Event()

    async def rollback_writer():
        with pytest.raises(ValueError):
            async with db.transaction():
                transient = result(pid)
                transient.duration_ms = 900
                await store_result(db, pid, transient)
                entered.set()
                await release.wait()
                raise ValueError("abort outer publication")

    writer = asyncio.create_task(rollback_writer())
    await entered.wait()
    read = asyncio.create_task(
        get_active_result(db, pid) if active_only else get_result_for_version(db, pid, "v-test")
    )
    await asyncio.sleep(0)
    assert not read.done()
    release.set()
    await writer
    observed = await read
    assert observed is not None and observed.duration_ms == 100
    await store_result(db, pid, observed)
    assert (await get_active_result(db, pid)).duration_ms == 100


async def test_source_changes_while_publication_waits_for_write_owner(source, monkeypatch):
    from engine.services import analyzer as analyzer_service

    db, _, image, pid = source
    inference_entered, finish_inference = asyncio.Event(), asyncio.Event()
    writer_entered, release_writer, publish_waiting = (
        asyncio.Event(),
        asyncio.Event(),
        asyncio.Event(),
    )

    async def infer(*args, **kwargs):
        inference_entered.set()
        await finish_inference.wait()
        return result(pid)

    async def publish(*args, **kwargs):
        publish_waiting.set()
        return await store_result(*args, **kwargs)

    async def hold_owner():
        async with db.transaction():
            writer_entered.set()
            await release_writer.wait()

    monkeypatch.setattr(analyzer_service, "store_result", publish)
    pipeline = MagicMock(is_ready=True, pipeline_version="v-test")
    pipeline.analyze = AsyncMock(side_effect=infer)
    analysis = asyncio.create_task(analyze_photo(db, pipeline, pid))
    await inference_entered.wait()
    writer = asyncio.create_task(hold_owner())
    await writer_entered.wait()
    finish_inference.set()
    await publish_waiting.wait()
    Image.new("RGB", (96, 48), "blue").save(image)
    release_writer.set()
    await writer
    with pytest.raises(StalePhotoInputError, match="before publication"):
        await analysis
    assert await get_active_result(db, pid) is None


async def test_old_thumbnail_decode_cannot_publish_after_rescan(source, monkeypatch, tmp_path):
    from engine.services import thumbnail

    db, root, image, pid = source
    generated, release = asyncio.Event(), asyncio.Event()
    original_generate = thumbnail.generate_thumbnails

    async def delayed_generation(*args, **kwargs):
        paths = await original_generate(*args, **kwargs)
        generated.set()
        await release.wait()
        return paths

    monkeypatch.setattr(thumbnail, "generate_thumbnails", delayed_generation)
    task = asyncio.create_task(ensure_thumbnails_for_photo(db, pid, tmp_path / "thumbs"))
    await generated.wait()
    Image.new("RGB", (96, 48), "blue").save(image)
    await scan_library(db, "L", root)
    release.set()
    assert await task is None
    async with db.conn.execute("SELECT thumb_grid FROM photos WHERE id=?", (pid,)) as cur:
        assert (await cur.fetchone())[0] is None
    monkeypatch.setattr(thumbnail, "generate_thumbnails", original_generate)
    latest = await ensure_thumbnails_for_photo(db, pid, tmp_path / "thumbs")
    assert latest is not None and latest.grid.name == f"{pid}-r1.jpg"


async def test_recovery_does_not_revive_failed_history_beside_new_active_task(source):
    db, _, _, pid = source
    await enqueue_photos(db, "L", [pid])
    task = await pick_next(db, "L")
    from engine.services.queue import transition

    await transition(db, task.id, TaskStatus.FAILED, error_message="legacy failed row")
    await enqueue_photos(db, "L", [pid])
    await recover_on_startup(db)
    async with db.conn.execute(
        "SELECT count(*) FROM task_queue WHERE status IN ('pending','processing','paused')"
    ) as cur:
        assert (await cur.fetchone())[0] == 1


async def test_same_pipeline_rerun_archives_previous_input_result(source):
    from engine.services.cache import list_input_history

    db, root, image, pid = source
    old = result(pid)
    old.duration_ms = 100
    await store_result(db, pid, old)
    Image.new("RGB", (96, 48), "blue").save(image)
    await scan_library(db, "L", root)
    await backfill_hashes(db, "L")
    new = result(pid)
    new.duration_ms = 900
    await store_result(db, pid, new, expected_input_revision=1)
    assert (await get_active_result(db, pid)).duration_ms == 900
    history = await list_input_history(db, pid)
    assert len(history) == 1 and history[0]["input_revision"] == 0
    assert PipelineResult.model_validate_json(history[0]["result_json"]).duration_ms == 100
    assert history[0]["input_hash"] != hashlib.sha256(image.read_bytes()).hexdigest()


async def test_child_task_cannot_inherit_parent_transaction_ownership(source):
    db, _, _, pid = source
    attempted, acquired = asyncio.Event(), asyncio.Event()

    async def child():
        attempted.set()
        async with db.transaction():
            acquired.set()
            await set_decision(db, pid, Decision.SELECT)

    async with db.transaction():
        task = asyncio.create_task(child())
        await attempted.wait()
        assert not acquired.is_set()
    await task
    assert await get_decision(db, pid) is Decision.SELECT


async def test_force_rerun_of_unscanned_replacement_requires_explicit_update(source, tmp_path):
    from engine.api.routes.analysis import _run_one_task
    from engine.services.queue import get_stats

    db, root, image, pid = source
    pipeline = MagicMock(is_ready=True, pipeline_version="v-test")
    pipeline.analyze = AsyncMock(return_value=result(pid))
    await analyze_photo(db, pipeline, pid)
    await set_decision(db, pid, Decision.SELECT)
    await set_species_override(
        db,
        pid,
        0,
        {
            "canonical_sci": "Egretta garzetta",
            "canonical_zh": "白鹭",
            "canonical_en": None,
        },
    )
    await ensure_thumbnails_for_photo(db, pid, tmp_path / "thumbs")
    async with db.transaction() as conn:
        await conn.execute("UPDATE photos SET scene_id=7,country='中国' WHERE id=?", (pid,))
    Image.new("RGB", (96, 48), "blue").save(image)
    pipeline.analyze.reset_mock()
    await enqueue_photos(db, "L", [pid], current_pipeline_version="v-test", force_rerun=True)
    assert await _run_one_task(db, pipeline, "L")
    pipeline.analyze.assert_not_awaited()
    assert (await get_stats(db, "L"))["dead"] == 1  # No automatic transient retry.
    async with db.conn.execute("SELECT * FROM photos WHERE id=?", (pid,)) as cur:
        row = await cur.fetchone()
    assert row["input_needs_scan"] == 1 and row["input_revision"] == 1
    assert all(row[column] is None for column in ("file_hash", "thumb_grid", "scene_id", "country"))
    assert await get_active_result(db, pid) is None
    assert await get_decision(db, pid) is Decision.SELECT
    assert await list_species_overrides(db, "L") == {}
    assert await backfill_hashes(db, "L") == 0
    with pytest.raises(StalePhotoInputError, match="source_changed"):
        await analyze_photo(db, pipeline, pid, force_rerun=True)
    await scan_library(db, "L", root)
    await backfill_hashes(db, "L")
    assert not (await analyze_photo(db, pipeline, pid)).from_cache
    pipeline.analyze.assert_awaited_once()


async def test_thumbnail_repair_does_not_mix_new_pixels_with_old_active_analysis(source, tmp_path):
    db, _, image, pid = source
    pipeline = MagicMock(is_ready=True, pipeline_version="v-test")
    pipeline.analyze = AsyncMock(return_value=result(pid))
    await analyze_photo(db, pipeline, pid)
    await ensure_thumbnails_for_photo(db, pid, tmp_path / "thumbs")
    Image.new("RGB", (96, 48), "blue").save(image)
    assert await ensure_thumbnails_for_photo(db, pid, tmp_path / "thumbs", force=True) is None
    assert await get_active_result(db, pid) is None
    async with db.conn.execute(
        "SELECT input_needs_scan,thumb_grid FROM photos WHERE id=?", (pid,)
    ) as cur:
        row = await cur.fetchone()
    assert row["input_needs_scan"] == 1 and row["thumb_grid"] is None


def _replace_keep_size_mtime(path: Path, *, change_bytes: bool) -> None:
    info = path.stat()
    original = path.read_bytes()
    replacement = path.with_suffix(".new")
    replacement.write_bytes(original[:-1] + b"!" if change_bytes else original)
    os.utime(replacement, ns=(info.st_atime_ns, info.st_mtime_ns))
    replacement.replace(path)


@pytest.mark.parametrize("companion", [False, True])
async def test_rescan_detects_equal_size_same_mtime_replacement(source, companion):
    db, root, image, pid = source
    replaced = image
    if companion:
        replaced = image.with_suffix(".CR3")
        replaced.write_bytes(b"raw")
        await scan_library(db, "L", root)
    await set_decision(db, pid, Decision.SELECT)
    await store_result(
        db, pid, result(pid), fingerprint=source_fingerprint(image, replaced if companion else None)
    )
    _replace_keep_size_mtime(replaced, change_bytes=True)
    report = await scan_library(db, "L", root)
    assert report.updated == 1 and not report.errors
    assert await get_decision(db, pid) is Decision.SELECT
    assert await backfill_hashes(db, "L") == int(not companion)
    assert await enqueue_library(db, "L", current_pipeline_version="v-test") == 1
    async with db.conn.execute("SELECT file_hash FROM photos") as cur:
        assert (await cur.fetchone())[0] == hashlib.sha256(image.read_bytes()).hexdigest()


async def test_rescan_rebases_identical_bytes_without_losing_overrides(source):
    db, root, image, pid = source
    await store_result(db, pid, result(pid), fingerprint=source_fingerprint(image))
    await set_species_override(db, pid, 0, {"canonical_sci": "Egretta garzetta"})
    _replace_keep_size_mtime(image, change_bytes=False)
    assert (await scan_library(db, "L", root)).unchanged == 1
    assert await get_active_result(db, pid) == result(pid)
    assert pid in await list_species_overrides(db, "L")
    assert await enqueue_library(db, "L", current_pipeline_version="v-test") == 0


async def test_first_analysis_rejects_same_mtime_replacement_after_hashing(source):
    db, _, image, pid = source
    _replace_keep_size_mtime(image, change_bytes=True)
    pipeline = MagicMock(is_ready=True, pipeline_version="v-test")
    pipeline.analyze = AsyncMock(return_value=result(pid))
    with pytest.raises(StalePhotoInputError):
        await analyze_photo(db, pipeline, pid)
    pipeline.analyze.assert_not_awaited()
    assert await get_active_result(db, pid) is None


async def test_hash_backfill_rejects_changed_file_since_scan(source):
    db, root, image, _ = source
    image.write_bytes(b"old")
    await scan_library(db, "L", root)
    _replace_keep_size_mtime(image, change_bytes=True)
    assert await backfill_hashes(db, "L") == 0
    async with db.conn.execute("SELECT input_needs_scan,file_hash FROM photos") as cur:
        assert tuple(await cur.fetchone()) == (1, None)


async def test_companion_backfill_losing_race_cannot_invalidate_fresh_analysis(source, monkeypatch):
    from engine.services import scanner

    db, root, image, pid = source
    raw = image.with_suffix(".CR3")
    raw.write_bytes(b"raw")
    old_to_thread = asyncio.to_thread
    pairing_started, resume = asyncio.Event(), asyncio.Event()

    async def pause_after_read(func, *args, **kwargs):
        outcome = await old_to_thread(func, *args, **kwargs)
        if func is scanner._resolve_pairs and not pairing_started.is_set():
            pairing_started.set()
            await resume.wait()
        return outcome

    monkeypatch.setattr(asyncio, "to_thread", pause_after_read)
    backfill = asyncio.create_task(scanner.backfill_companion_for_library(db, "L"))
    await asyncio.wait_for(pairing_started.wait(), timeout=3)
    try:
        assert (await scan_library(db, "L", root)).updated == 1
        await store_result(db, pid, result(pid), fingerprint=source_fingerprint(image, raw))
    finally:
        resume.set()
        updated = await backfill
    assert updated == 0
    assert await get_active_result(db, pid) == result(pid)


async def test_disconnected_library_preserves_active_result_and_pauses_queue(source, tmp_path):
    from engine.services.analysis_worker import run_one_task
    from engine.services.queue import get_stats

    db, root, image, pid = source
    await store_result(db, pid, result(pid), fingerprint=source_fingerprint(image))
    thumbs = tmp_path / "thumbs"
    old = await ensure_thumbnails_for_photo(db, pid, thumbs)
    assert old is not None
    await enqueue_photos(db, "L", [pid], force_rerun=True)
    offline = root.rename(tmp_path / "disconnected")
    assert await ensure_thumbnails_for_photo(db, pid, thumbs, force=True) is None
    pipeline = MagicMock(is_ready=True, pipeline_version="v-test")
    pipeline.analyze = AsyncMock(return_value=result(pid))
    await run_one_task(db, pipeline, "L")
    pipeline.analyze.assert_not_awaited()
    async with db.conn.execute(
        "SELECT l.status,p.input_needs_scan,p.thumb_grid FROM photos p "
        "JOIN libraries l ON p.library_id=l.id"
    ) as cur:
        assert tuple(await cur.fetchone()) == ("path_missing", 0, f"grid/{pid}.jpg")
    assert (await get_stats(db, "L"))["paused"] == 1
    assert (await get_library_control(db, "L"))["desired_state"] == "paused"
    offline.rename(root)
    assert await get_active_result(db, pid) == result(pid)
    await resume_library(db, "L")
    assert await run_one_task(db, pipeline, "L")
    assert (await get_stats(db, "L"))["completed"] == 1


@pytest.mark.parametrize("failure", [False, True])
async def test_timed_out_worker_cannot_overwrite_retry_or_finish_its_claim(source, failure):
    from engine.services.analysis_worker import run_one_task
    from engine.services.queue import get_task, mark_stuck_tasks_failed

    db, _, _, pid = source
    await enqueue_photos(db, "L", [pid])
    entered, release = asyncio.Event(), asyncio.Event()

    async def old_inference(*args, **kwargs):
        entered.set()
        await release.wait()
        if failure:
            raise RuntimeError("late inference error")
        return result(pid, "expired")

    pipeline = MagicMock(is_ready=True, pipeline_version="expired")
    pipeline.analyze = AsyncMock(side_effect=old_inference)
    old_worker = asyncio.create_task(run_one_task(db, pipeline, "L"))
    await asyncio.wait_for(entered.wait(), timeout=3)
    try:
        assert await mark_stuck_tasks_failed(db, threshold_sec=0) == 1
        retry = await pick_next(db, "L")
        assert retry and retry.attempts == 1
        await store_result(db, pid, result(pid, "retry"))
    finally:
        release.set()
        await old_worker
    assert await get_task(db, retry.id) == retry
    assert await get_active_result(db, pid) == result(pid, "retry")


@pytest.mark.parametrize("companion", [False, True])
async def test_legacy_hash_checks_both_light_stamps_before_reading(source, monkeypatch, companion):
    from engine.services import scanner

    db, root, image, _ = source
    raw = image.with_suffix(".CR3")
    raw.write_bytes(b"raw")
    await scan_library(db, "L", root)
    async with db.transaction() as conn:
        await conn.execute("UPDATE photos SET file_hash=NULL,scan_fingerprint=NULL")
    target = raw if companion else image
    old = target.stat()
    target.write_bytes(target.read_bytes() + b"!")
    os.utime(target, ns=(old.st_atime_ns, old.st_mtime_ns))
    hash_file = MagicMock(wraps=scanner._sha256_file)
    monkeypatch.setattr(scanner, "_sha256_file", hash_file)
    assert await backfill_hashes(db, "L") == 0
    hash_file.assert_not_called()
    async with db.conn.execute("SELECT input_needs_scan,scan_fingerprint FROM photos") as cur:
        assert tuple(await cur.fetchone()) == (1, None)


@pytest.mark.parametrize("hash_stage", ["v14", "after_upgrade", "already_stamped"])
async def test_v14_replacement_before_hash_refreshes_metadata(source, hash_stage):
    db, root, image, pid = source
    exif = Image.Exif()
    exif[0x0110] = "Old"
    Image.new("RGB", (64, 48), "red").save(image, exif=exif)
    await scan_library(db, "L", root)
    await set_decision(db, pid, Decision.SELECT)
    async with db.transaction() as conn:
        await conn.execute("ALTER TABLE photos DROP COLUMN scan_fingerprint")
        await conn.execute("PRAGMA user_version=14")
    old = image.stat()
    exif[0x0110] = "New"
    # Also exercise an earlier v15 backfill where only the EXIF differs.
    dimensions = (64, 48) if hash_stage == "already_stamped" else (48, 64)
    Image.new("RGB", dimensions, "red").save(image, exif=exif)
    os.utime(image, ns=(old.st_atime_ns, old.st_mtime_ns + 10_000_000_000))
    assert image.stat().st_size == old.st_size
    digest = hashlib.sha256(image.read_bytes()).hexdigest()
    if hash_stage == "v14":
        # v14 backfilled the bytes on disk without checking the original scan.
        async with db.transaction() as conn:
            await conn.execute("UPDATE photos SET file_hash=?", (digest,))
    await db.close()
    await db.connect()
    if hash_stage == "already_stamped":
        async with db.transaction() as conn:
            await conn.execute(
                "UPDATE photos SET file_hash=?,scan_fingerprint=?",
                (digest, source_fingerprint(image)),
            )
    elif hash_stage == "after_upgrade":
        assert await backfill_hashes(db, "L") == 0
        async with db.conn.execute(
            "SELECT input_needs_scan,file_hash,scan_fingerprint FROM photos"
        ) as cur:
            assert tuple(await cur.fetchone()) == (1, None, None)

    report = await scan_library(db, "L", root)
    assert not report.errors
    await backfill_hashes(db, "L")
    async with db.conn.execute(
        "SELECT width,height,exif_json,file_hash,scan_fingerprint FROM photos"
    ) as cur:
        width, height, metadata, sha, stamp = await cur.fetchone()
    assert (width, height) == dimensions
    assert json.loads(metadata)["Model"] == "New"
    assert (sha, stamp) == (digest, source_fingerprint(image))
    assert await get_decision(db, pid) is Decision.SELECT
    assert (await scan_library(db, "L", root)).unchanged == 1


async def test_legacy_touch_keeps_verified_species_override(source):
    db, root, image, pid = source
    async with db.transaction() as conn:
        await conn.execute("UPDATE photos SET scan_fingerprint=NULL")
    digest = hashlib.sha256(image.read_bytes()).hexdigest()
    await store_result(db, pid, result(pid), source_path=str(image), source_hash=digest)
    await set_species_override(db, pid, 0, {"canonical_sci": "Egretta garzetta"})
    old = image.stat()
    os.utime(image, ns=(old.st_atime_ns, old.st_mtime_ns + 10_000_000_000))
    assert (await scan_library(db, "L", root)).unchanged == 1
    assert await get_active_result(db, pid) == result(pid)
    assert pid in await list_species_overrides(db, "L")


async def test_legacy_thumbnail_publishes_after_first_analysis(source, monkeypatch, tmp_path):
    from engine.services import thumbnail

    db, _, image, pid = source
    async with db.transaction() as conn:
        await conn.execute("UPDATE photos SET scan_fingerprint=NULL")
    pipeline = MagicMock(is_ready=True, pipeline_version="v-test")
    pipeline.analyze = AsyncMock(return_value=result(pid))
    generate = thumbnail.generate_thumbnails

    async def publish_after_decode(*args, **kwargs):
        paths = await generate(*args, **kwargs)
        await analyze_photo(db, pipeline, pid)
        return paths

    monkeypatch.setattr(thumbnail, "generate_thumbnails", publish_after_decode)
    report = await thumbnail.generate_library_thumbnails(db, "L", tmp_path / "thumbs")
    assert report == {"built": 1, "skipped": 0, "failed": 0}
    async with db.conn.execute(
        "SELECT scan_fingerprint,thumb_grid,thumb_preview FROM photos"
    ) as cur:
        assert tuple(await cur.fetchone()) == (
            source_fingerprint(image),
            f"grid/{pid}.jpg",
            f"preview/{pid}.jpg",
        )


async def test_v14_migration_keeps_verified_analysis_and_species_override(source):
    db, root, image, pid = source
    fingerprint = source_fingerprint(image)
    await store_result(db, pid, result(pid), fingerprint=fingerprint)
    await set_species_override(db, pid, 0, {"canonical_sci": "Egretta garzetta"})
    async with db.transaction() as conn:
        await conn.execute("ALTER TABLE photos DROP COLUMN scan_fingerprint")
        await conn.execute("PRAGMA user_version=14")
    await db.close()
    await db.connect()
    async with db.conn.execute("SELECT scan_fingerprint FROM photos") as cur:
        assert (await cur.fetchone())[0] == fingerprint
    assert (await scan_library(db, "L", root)).unchanged == 1
    assert await get_active_result(db, pid) == result(pid)
    assert pid in await list_species_overrides(db, "L")


async def test_pause_during_last_inference_reaches_completed_state(source):
    from engine.services.analysis_worker import mark_library_analysis_idle
    from engine.services.queue import transition

    db, _, _, pid = source
    await enqueue_photos(db, "L", [pid])
    last_task = await pick_next(db, "L")
    assert await pause_library(db, "L") == 0
    await transition(db, last_task.id, TaskStatus.COMPLETED)
    await mark_library_analysis_idle(db, "L")
    assert (await get_library_control(db, "L"))["desired_state"] == "completed"


async def test_exif_refresh_does_not_import_metadata_from_unscanned_replacement(
    source, monkeypatch
):
    from engine.services import scanner

    db, _, image, pid = source
    await store_result(db, pid, result(pid), fingerprint=source_fingerprint(image))

    def changed_during_probe(path):
        _replace_keep_size_mtime(path, change_bytes=True)
        return {"exif_json": '{"Make":"Other"}'}

    monkeypatch.setattr(scanner, "_probe_image_meta", changed_during_probe)
    report = await scanner.refresh_library_exif(db, "L")
    assert report["refreshed"] == 0
    async with db.conn.execute("SELECT exif_json FROM photos") as cur:
        assert (await cur.fetchone())[0] is None


async def test_regroup_invalidates_archive_and_skips_inputs_requiring_rescan(source, tmp_path):
    from engine.services import archive_cache
    from engine.services.photo_input import mark_source_changed
    from engine.services.scene_grouper import regroup_library

    db, _, _, pid = source
    archive_cache.put("stale", "old species consensus")
    report = await regroup_library(db, "L", tmp_path)
    assert report["scanned"] == 1
    assert archive_cache.get("stale") is None
    await mark_source_changed(db, pid, 0)
    report = await regroup_library(db, "L", tmp_path)
    assert report["scanned"] == 0
    async with db.conn.execute("SELECT scene_id FROM photos") as cur:
        assert (await cur.fetchone())[0] is None


async def test_legacy_scan_verifies_primary_when_companion_arrives(source):
    db, root, image, _ = source
    async with db.transaction() as conn:
        await conn.execute("UPDATE photos SET scan_fingerprint=NULL")
    _replace_keep_size_mtime(image, change_bytes=True)
    image.with_suffix(".CR3").write_bytes(b"raw")
    report = await scan_library(db, "L", root)
    assert not report.errors and report.updated == 1
    assert await backfill_hashes(db, "L") == 1
    async with db.conn.execute("SELECT file_hash FROM photos") as cur:
        assert (await cur.fetchone())[0] == hashlib.sha256(image.read_bytes()).hexdigest()


async def test_legacy_cache_without_physical_stamp_cannot_adopt_replacement(source):
    db, _, image, pid = source
    async with db.transaction() as conn:
        await conn.execute("UPDATE photos SET scan_fingerprint=NULL")
    await store_result(db, pid, result(pid))
    _replace_keep_size_mtime(image, change_bytes=True)
    pipeline = MagicMock(is_ready=True, pipeline_version="v-test")
    pipeline.analyze = AsyncMock(return_value=result(pid))
    with pytest.raises(StalePhotoInputError):
        await analyze_photo(db, pipeline, pid)
    pipeline.analyze.assert_not_awaited()


@pytest.mark.parametrize("hashed", [False, True])
async def test_relink_before_first_analysis_uses_scan_stamps_for_both_files(source, hashed):
    db, root, image, pid = source
    raw = image.with_suffix(".CR3")
    raw.write_bytes(b"raw")
    await scan_library(db, "L", root)
    if not hashed:
        async with db.transaction() as conn:
            await conn.execute("UPDATE photos SET file_hash=NULL")
    await set_decision(db, pid, Decision.SELECT)
    moved = root.rename(root.with_name("renamed")).resolve()
    app = create_app()
    app.state.db = db
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post("/library/L/relink", json={"root_path": str(moved)})
    assert response.status_code == 200, response.text
    assert response.json()["relinked_companions"] == 1
    async with db.conn.execute("SELECT input_needs_scan,scan_fingerprint FROM photos") as cur:
        assert tuple(await cur.fetchone()) == (
            0,
            source_fingerprint(moved / image.name, moved / raw.name),
        )
    assert (await scan_library(db, "L", moved)).unchanged == 1
    assert await get_decision(db, pid) is Decision.SELECT


async def test_offline_error_of_cancelled_attempt_does_not_pause_the_new_run(source):
    from engine.services.analysis_worker import run_one_task
    from engine.services.queue import get_stats, list_tasks

    db, root, _, pid = source
    await enqueue_photos(db, "L", [pid])
    entered, release = asyncio.Event(), asyncio.Event()

    async def interrupted(*args, **kwargs):
        entered.set()
        await release.wait()
        raise FileNotFoundError("disconnected")

    pipeline = MagicMock(is_ready=True, pipeline_version="v-test")
    pipeline.analyze = AsyncMock(side_effect=interrupted)
    worker = asyncio.create_task(run_one_task(db, pipeline, "L"))
    await asyncio.wait_for(entered.wait(), timeout=3)
    try:
        await cancel_library(db, "L")
        Image.new("RGB", (64, 48), "green").save(root / "b.jpg")
        await scan_library(db, "L", root)
        await backfill_hashes(db, "L")
        assert await enqueue_library(db, "L") == 1
        offline = root.rename(root.with_name("offline"))
    finally:
        release.set()
        await worker
    offline.rename(root)
    assert (await get_library_control(db, "L"))["desired_state"] == "running"
    await resume_library(db, "L")
    tasks = await list_tasks(db, library_id="L")
    assert next(t for t in tasks if t.photo_id == pid).status == TaskStatus.CANCELLED
    pipeline.analyze = AsyncMock(side_effect=lambda path, photo_id: result(photo_id))
    assert await run_one_task(db, pipeline, "L")
    assert (await get_stats(db, "L"))["pending"] == 0


async def test_rescan_recovers_standalone_raw_now_paired(source, monkeypatch):
    from engine.api.routes import analysis

    db, root, _, _ = source
    raw = root / "b.CR3"
    raw.write_bytes(b"old")
    await scan_library(db, "L", root)
    async with db.conn.execute("SELECT id FROM photos WHERE file_path=?", (str(raw),)) as cur:
        raw_id = (await cur.fetchone())[0]
    await set_decision(db, raw_id, Decision.SELECT)
    _replace_keep_size_mtime(raw, change_bytes=True)
    jpg = root / "b.jpg"
    Image.new("RGB", (64, 48)).save(jpg)
    assert await backfill_hashes(db, "L") == 0

    app = create_app()
    app.state.db = db
    app.state.pipeline = MagicMock(is_ready=True, pipeline_version="v-test")
    monkeypatch.setattr(analysis, "start_library_worker", MagicMock())
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        assert (await client.post("/analysis/batch", json={"library_id": "L"})).status_code == 409
        assert (await scan_library(db, "L", root)).added == 1
        assert (await scan_library(db, "L", root)).added == 0
        response = await client.post("/analysis/batch", json={"library_id": "L"})
    assert response.status_code == 200, response.text
    assert await get_decision(db, raw_id) is Decision.SELECT
    async with db.conn.execute("SELECT id,file_path,companion_path,file_hash FROM photos") as cur:
        rows = {r["file_path"]: r for r in await cur.fetchall()}
    assert len(rows) == 3 and rows[str(jpg)]["companion_path"] == str(raw)
    assert rows[str(raw)]["id"] == raw_id and rows[str(raw)]["companion_path"] is None
    assert rows[str(raw)]["file_hash"] == hashlib.sha256(raw.read_bytes()).hexdigest()


@pytest.mark.parametrize("replace_primary", [False, True])
async def test_rescan_rebases_verified_raw_fallback(source, replace_primary):
    db, root, image, pid = source
    raw = image.with_suffix(".CR3")
    raw.write_bytes(b"raw")
    await scan_library(db, "L", root)
    pipeline = MagicMock(is_ready=True, pipeline_version="v-test")
    pipeline.analyze = AsyncMock(side_effect=[OSError("decode"), result(pid)])
    prior = (await analyze_photo(db, pipeline, pid)).result
    assert prior.companion_used
    await set_species_override(db, pid, 0, {"canonical_sci": "Egretta garzetta"})
    if replace_primary:
        _replace_keep_size_mtime(image, change_bytes=False)
    _replace_keep_size_mtime(raw, change_bytes=False)
    raw.touch()
    report = await scan_library(db, "L", root)
    assert report.unchanged == 1 and not report.errors
    assert await get_active_result(db, pid) == prior
    assert pid in await list_species_overrides(db, "L")
    assert (await analyze_photo(db, pipeline, pid)).from_cache
    async with db.conn.execute("SELECT input_revision,scan_fingerprint FROM photos") as cur:
        assert tuple(await cur.fetchone()) == (1, source_fingerprint(image, raw))


@pytest.mark.parametrize("case", ["missing", "changed", "old_revision", "conflict", "wrong_stamp"])
async def test_rescan_cannot_reuse_unverified_raw(source, case):
    db, root, image, pid = source
    raw = image.with_suffix(".CR3")
    raw.write_bytes(b"raw")
    await scan_library(db, "L", root)
    await store_result(
        db,
        pid,
        result(pid),
        source_path=str(raw),
        source_hash=None if case == "missing" else hashlib.sha256(raw.read_bytes()).hexdigest(),
        fingerprint=source_fingerprint(image, raw),
    )
    if case == "wrong_stamp":
        async with db.transaction() as conn:
            await conn.execute(
                "UPDATE analysis_results SET source_fingerprint=?", (source_fingerprint(image),)
            )
    if case == "old_revision":
        async with db.transaction() as conn:
            await conn.execute("UPDATE analysis_results SET input_revision=0")
    if case == "conflict":
        await store_result(
            db,
            pid,
            result(pid, "other"),
            source_path=str(raw),
            source_hash="0" * 64,
            fingerprint=source_fingerprint(image, raw),
        )
    _replace_keep_size_mtime(raw, change_bytes=case == "changed")
    assert (await scan_library(db, "L", root)).updated == 1
    assert await get_active_result(db, pid) is None


@pytest.mark.parametrize("stage", ["inference", "publication", "thumbnail", "hash"])
async def test_late_task_cannot_invalidate_verified_rescan(source, tmp_path, monkeypatch, stage):
    from engine.services import analyzer, scanner, thumbnail
    from engine.services.analysis_worker import run_one_task
    from engine.services.queue import get_stats

    db, root, image, pid = source
    pipeline = MagicMock(is_ready=True, pipeline_version="v-test")

    async def rescan():
        _replace_keep_size_mtime(image, change_bytes=False)
        assert (await scan_library(db, "L", root)).unchanged == 1

    if stage == "hash":
        async with db.transaction() as conn:
            await conn.execute("UPDATE photos SET file_hash=NULL")
        original_thread = asyncio.to_thread

        async def competing_backfill(func, *args, **kwargs):
            value = await original_thread(func, *args, **kwargs)
            if func is scanner._sha256_file:
                monkeypatch.setattr(asyncio, "to_thread", original_thread)
                assert await scanner._backfill_hashes_impl(db, "L") == 1
                await rescan()
            return value

        monkeypatch.setattr(asyncio, "to_thread", competing_backfill)
        assert await backfill_hashes(db, "L") == 0
    else:
        await store_result(db, pid, result(pid), fingerprint=source_fingerprint(image))
        await set_species_override(db, pid, 0, {"canonical_sci": "Egretta garzetta"})
        if stage == "thumbnail":
            generate = thumbnail.generate_thumbnails

            async def decode(*args, **kwargs):
                paths = await generate(*args, **kwargs)
                await rescan()
                return paths

            monkeypatch.setattr(thumbnail, "generate_thumbnails", decode)
            late = await ensure_thumbnails_for_photo(db, pid, tmp_path / "thumbs", force=True)
            assert late is None
        else:

            async def infer(*args, **kwargs):
                if stage == "inference":
                    await rescan()
                return result(pid, "late")

            async def publish(*args, **kwargs):
                if stage == "publication":
                    await rescan()
                return await store_result(*args, **kwargs)

            monkeypatch.setattr(analyzer, "store_result", publish)
            pipeline.analyze = AsyncMock(side_effect=infer)
            await enqueue_photos(db, "L", [pid], force_rerun=True)
            assert await run_one_task(db, pipeline, "L")
            assert (await get_stats(db, "L"))["cancelled"] == 1
        assert await get_active_result(db, pid) == result(pid)
        assert pid in await list_species_overrides(db, "L")
    async with db.conn.execute(
        "SELECT input_revision,input_needs_scan,scan_fingerprint,file_hash FROM photos"
    ) as cur:
        assert tuple(await cur.fetchone()) == (
            0,
            0,
            source_fingerprint(image),
            hashlib.sha256(image.read_bytes()).hexdigest(),
        )


async def test_superseded_claim_cannot_mark_same_scan_changed(source):
    from engine.services.photo_input import mark_source_changed
    from engine.services.queue import LostTaskClaimError, get_task, mark_stuck_tasks_failed

    db, _, image, pid = source
    await enqueue_photos(db, "L", [pid])
    first = await pick_next(db, "L")
    assert first is not None
    assert await mark_stuck_tasks_failed(db, threshold_sec=0) == 1
    retry = await pick_next(db, "L")
    assert retry is not None and retry.attempts == 1
    await store_result(db, pid, result(pid), claim=retry)
    with pytest.raises(LostTaskClaimError):
        await mark_source_changed(
            db, pid, 0, expected_scan_fingerprint=source_fingerprint(image), claim=first
        )
    assert await get_task(db, retry.id) == retry
    assert await get_active_result(db, pid) == result(pid)


async def test_null_scan_stamp_does_not_match_a_newly_verified_scan(source):
    from engine.services.photo_input import mark_source_changed

    db, root, image, pid = source
    async with db.transaction() as conn:
        await conn.execute("UPDATE photos SET scan_fingerprint=NULL")
    _replace_keep_size_mtime(image, change_bytes=False)
    assert (await scan_library(db, "L", root)).unchanged == 1
    await store_result(db, pid, result(pid), fingerprint=source_fingerprint(image))
    await mark_source_changed(db, pid, 0, expected_scan_fingerprint=None)
    assert await get_active_result(db, pid) == result(pid)


@pytest.mark.parametrize("legacy_null", [False, True])
@pytest.mark.parametrize("replacement", ["changed_raw", "identical_jpeg", "identical_raw"])
async def test_first_analysis_after_v14_upgrade_tracks_both_sources(
    source, tmp_path, legacy_null, replacement
):
    db, root, image, pid = source
    raw = image.with_suffix(".CR3")
    raw.write_bytes(b"raw")
    await scan_library(db, "L", root)
    async with db.transaction() as conn:
        await conn.execute("ALTER TABLE photos DROP COLUMN scan_fingerprint")
        await conn.execute("PRAGMA user_version=14")
    await db.close()
    await db.connect()
    async with db.conn.execute("SELECT file_hash,scan_fingerprint FROM photos") as cur:
        assert tuple(await cur.fetchone()) == (hashlib.sha256(image.read_bytes()).hexdigest(), None)

    pipeline = MagicMock(is_ready=True, pipeline_version="v-test")
    use_raw = replacement == "identical_raw"
    pipeline.analyze = AsyncMock(
        side_effect=[OSError("decode"), result(pid)] if use_raw else [result(pid)]
    )
    prior = (await analyze_photo(db, pipeline, pid)).result
    assert prior.companion_used == use_raw
    await set_species_override(db, pid, 0, {"canonical_sci": "Egretta garzetta"})
    if legacy_null:
        # Earlier v15 publications wrote only the analysis fingerprint.
        async with db.transaction() as conn:
            await conn.execute("UPDATE photos SET scan_fingerprint=NULL")
    else:
        async with db.conn.execute("SELECT scan_fingerprint FROM photos") as cur:
            assert (await cur.fetchone())[0] == source_fingerprint(image, raw)

    _replace_keep_size_mtime(
        image if replacement == "identical_jpeg" else raw, change_bytes=replacement == "changed_raw"
    )
    export = ExportLibraryRequest(target_dir=str(tmp_path / "export"))
    if replacement == "changed_raw":
        with pytest.raises(ExportError) as caught:
            await export_library(db, "L", export)
        assert caught.value.code == "source_changed"
    report = await scan_library(db, "L", root)
    assert not report.errors
    if replacement == "changed_raw":
        assert report.updated == 1
        assert await get_active_result(db, pid) is None
        assert await list_species_overrides(db, "L") == {}
        assert (await export_library(db, "L", export)).companion_count == 0
        assert not await asyncio.to_thread(lambda: list(Path(export.target_dir).rglob("*.CR3")))
        assert await enqueue_library(db, "L", current_pipeline_version="v-test") == 1
    else:
        assert report.unchanged == 1
        assert await get_active_result(db, pid) == prior
        assert pid in await list_species_overrides(db, "L")
        assert (await analyze_photo(db, pipeline, pid)).from_cache


@pytest.mark.parametrize("action", ["rescan", "cache_hit"])
async def test_legacy_conflicting_fingerprints_are_not_adopted(source, action):
    db, root, image, pid = source
    await store_result(db, pid, result(pid, "old"), fingerprint=source_fingerprint(image))
    _replace_keep_size_mtime(image, change_bytes=False)
    await store_result(db, pid, result(pid), fingerprint=source_fingerprint(image))
    async with db.transaction() as conn:
        await conn.execute("UPDATE photos SET scan_fingerprint=NULL")
    if action == "rescan":
        assert (await scan_library(db, "L", root)).updated == 1
    else:
        pipeline = MagicMock(is_ready=True, pipeline_version="v-test")
        with pytest.raises(StalePhotoInputError):
            await analyze_photo(db, pipeline, pid)
    assert await get_active_result(db, pid) is None
    async with db.conn.execute(
        "SELECT COUNT(DISTINCT source_fingerprint) FROM analysis_results"
    ) as cur:
        assert (await cur.fetchone())[0] == 2


async def test_legacy_raw_publication_checks_primary_hash_again(source):
    db, root, image, pid = source
    image.with_suffix(".CR3").write_bytes(b"raw")
    await scan_library(db, "L", root)
    async with db.transaction() as conn:
        await conn.execute("UPDATE photos SET scan_fingerprint=NULL")

    async def infer(path, *args, **kwargs):
        if Path(path) == image:
            raise OSError("decode")
        async with db.transaction() as conn:
            await conn.execute("UPDATE photos SET file_hash=?", ("0" * 64,))
        return result(pid)

    pipeline = MagicMock(is_ready=True, pipeline_version="v-test")
    pipeline.analyze = AsyncMock(side_effect=infer)
    with pytest.raises(StalePhotoInputError, match="before publication"):
        await analyze_photo(db, pipeline, pid)
    async with db.conn.execute("SELECT file_hash,scan_fingerprint FROM photos") as cur:
        assert tuple(await cur.fetchone()) == ("0" * 64, None)
    assert await get_active_result(db, pid) is None


async def test_legacy_scan_fingerprint_rolls_back_with_failed_publication(source):
    import sqlite3

    db, _, _, pid = source
    async with db.transaction() as conn:
        await conn.execute("UPDATE photos SET scan_fingerprint=NULL")
        await conn.execute(
            "CREATE TRIGGER fail_publication BEFORE INSERT ON analysis_results "
            "BEGIN SELECT RAISE(ABORT, 'failed publication'); END"
        )
    pipeline = MagicMock(is_ready=True, pipeline_version="v-test")
    pipeline.analyze = AsyncMock(return_value=result(pid))
    with pytest.raises(sqlite3.IntegrityError, match="failed publication"):
        await analyze_photo(db, pipeline, pid)
    async with db.conn.execute("SELECT scan_fingerprint FROM photos") as cur:
        assert (await cur.fetchone())[0] is None
    assert await get_active_result(db, pid) is None
