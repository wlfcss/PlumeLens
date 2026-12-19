"""Export publication and frozen-input regressions use temporary files only."""

# ruff: noqa: ASYNC240 -- tiny local fixture files; no production IO runs on the event loop.

from __future__ import annotations

import hashlib
import json
import os
import shutil
import stat
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from engine.api.schemas.export import ExportLibraryRequest
from engine.api.schemas.selection import SelectionQueryRequest
from engine.core.database import Database
from engine.pipeline.models import PipelineResult
from engine.services import exporter
from engine.services.cache import store_result
from engine.services.photo_input import source_fingerprint
from engine.services.selection import query_selection


def _photo(source: Path) -> exporter.ExportPhoto:
    return exporter.ExportPhoto(
        id="p1",
        file_path=str(source),
        file_name=source.name,
        file_mtime="2026-11-17",
        exif_json=None,
        companion_path=None,
        decision=None,
        grade="select",
        quality_score=0.9,
        bird_count=1,
        species="普通翠鸟",
    )


def test_copy_failure_never_publishes_partial_final_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = tmp_path / "source" / "a.jpg"
    source.parent.mkdir()
    source.write_bytes(b"original-photo")
    dest = tmp_path / "output" / "a.jpg"

    def fail_sync(_fd: int) -> None:
        raise OSError("disk full after write")

    monkeypatch.setattr(exporter.os, "fsync", fail_sync)
    with pytest.raises(OSError, match="disk full"):
        exporter._copy_file(source, dest)
    assert not dest.exists()
    assert list(dest.parent.iterdir()) == []
    assert source.read_bytes() == b"original-photo"


def test_cancel_during_file_copy_cleans_temporary_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = tmp_path / "source.CR3"
    source.write_bytes(b"a" * (2 * 1024 * 1024))
    dest = tmp_path / "output" / "source.CR3"
    cancel = threading.Event()
    checks = iter([False, True])
    monkeypatch.setattr(cancel, "is_set", lambda: next(checks))
    with pytest.raises(exporter._ExportCancelled):
        exporter._copy_file(source, dest, cancel_event=cancel)
    assert not dest.exists()
    assert list(dest.parent.iterdir()) == []


def test_atomic_metadata_failure_keeps_previous_complete_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dest = tmp_path / "metadata.xmp"
    dest.write_bytes(b"complete-old-metadata")

    def fail_sync(_fd: int) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(exporter.os, "fsync", fail_sync)
    with pytest.raises(OSError):
        exporter._write_text_file(dest, "new metadata")
    assert dest.read_bytes() == b"complete-old-metadata"
    assert list(tmp_path.iterdir()) == [dest]


def test_readonly_jpeg_metadata_is_written_before_first_publication(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = tmp_path / "原片.JPEG"
    original = b"\xff\xd8\xff\xd9"
    source.write_bytes(original)
    source.chmod(stat.S_IREAD)
    dest = tmp_path / "输出 & photos" / "原片.JPEG"
    original_replace = os.replace
    published: list[bytes] = []

    def replace(staged: Path, final: Path) -> None:
        if final == dest:
            # Simulate Windows refusing to replace the published read-only JPEG.
            if final.exists() and not (final.stat().st_mode & stat.S_IWRITE):
                raise PermissionError("cannot overwrite a read-only file")
            published.append(staged.read_bytes())
        original_replace(staged, final)

    monkeypatch.setattr(exporter.os, "replace", replace)
    try:
        status = exporter._copy_file(
            source, dest, jpeg_xmp=exporter._xmp_packet(_photo(source), source)
        )
        assert status == "embedded"
        assert published == [dest.read_bytes()]
        assert b'xmp:Rating="5"' in published[0]
        assert source.read_bytes() == original
        assert not (source.stat().st_mode & stat.S_IWRITE)
        assert not (dest.stat().st_mode & stat.S_IWRITE)
        assert list(dest.parent.iterdir()) == [dest]
    finally:
        source.chmod(stat.S_IREAD | stat.S_IWRITE)
        if dest.exists():
            dest.chmod(stat.S_IREAD | stat.S_IWRITE)


@pytest.mark.skipif(sys.platform != "darwin", reason="Requires macOS Finder-style file flags")
def test_finder_locked_source_jpeg_exports_without_locking_the_staging_file(tmp_path: Path) -> None:
    source = tmp_path / "原片.jpg"
    original = b"\xff\xd8\xff\xd9"
    source.write_bytes(original)
    dest = tmp_path / "output" / source.name
    os.chflags(source, stat.UF_IMMUTABLE | stat.UF_NODUMP)
    try:
        status = exporter._copy_file(
            source, dest, jpeg_xmp=exporter._xmp_packet(_photo(source), source)
        )
        assert status == "embedded"
        assert b'xmp:Rating="5"' in dest.read_bytes()
        assert source.read_bytes() == original
        assert source.stat().st_flags & stat.UF_IMMUTABLE
        assert not dest.stat().st_flags & stat.UF_IMMUTABLE
        assert dest.stat().st_flags & stat.UF_NODUMP
        assert list(dest.parent.iterdir()) == [dest]
    finally:
        os.chflags(source, 0)
        if dest.parent.exists():
            for candidate in dest.parent.iterdir():
                os.chflags(candidate, 0)


@pytest.mark.parametrize("stop", ["cancel", "publish-failure"])
def test_windows_cleanup_removes_staged_jpeg_after_readonly_attributes_applied(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stop: str
) -> None:
    source = tmp_path / "source.jpg"
    source.write_bytes(b"\xff\xd8\xff\xd9")
    source.chmod(stat.S_IREAD)
    dest = tmp_path / "output" / "source.jpg"
    cancel = threading.Event()
    original_stat = Path.stat
    original_unlink = Path.unlink
    original_copystat = shutil.copystat
    blocked_deletions: list[Path] = []

    def simulate_stat(path: Path, *, follow_symlinks: bool = True):
        actual = original_stat(path, follow_symlinks=follow_symlinks)
        if not follow_symlinks and path.parent == dest.parent:
            return SimpleNamespace(
                st_mode=actual.st_mode,
                st_file_attributes=(
                    0 if actual.st_mode & stat.S_IWRITE else stat.FILE_ATTRIBUTE_READONLY
                ),
            )
        return actual

    def simulate_unlink(path: Path, *, missing_ok: bool = False):
        if (
            path.parent == dest.parent
            and path.exists()
            and not (path.stat().st_mode & stat.S_IWRITE)
        ):
            blocked_deletions.append(path)
            raise PermissionError("Windows read-only bit prevents unlink")
        original_unlink(path, missing_ok=missing_ok)

    def copy_readonly(src: Path, dst: Path) -> None:
        original_copystat(src, dst)
        if stop == "cancel":
            cancel.set()

    def fail_publish(_src: Path, _dst: Path) -> None:
        raise PermissionError("destination unavailable")

    monkeypatch.setattr(
        exporter,
        "os",
        SimpleNamespace(
            fsync=os.fsync,
            replace=fail_publish,
            name="nt",
        ),
    )
    monkeypatch.setattr(Path, "stat", simulate_stat)
    monkeypatch.setattr(Path, "unlink", simulate_unlink)
    monkeypatch.setattr(shutil, "copystat", copy_readonly)
    try:
        expected = exporter._ExportCancelled if stop == "cancel" else PermissionError
        with pytest.raises(expected):
            exporter._copy_file(
                source,
                dest,
                cancel_event=cancel,
                jpeg_xmp=exporter._xmp_packet(_photo(source), source),
            )
        assert not dest.exists()
        assert len(blocked_deletions) == 1
        assert list(dest.parent.iterdir()) == []
        assert not (source.stat().st_mode & stat.S_IWRITE)
    finally:
        source.chmod(stat.S_IREAD | stat.S_IWRITE)


def test_changed_input_is_not_copied_under_old_snapshot(tmp_path: Path) -> None:
    source = tmp_path / "source" / "a.jpg"
    source.parent.mkdir()
    source.write_bytes(b"before")
    photo = _photo(source)
    exporter._freeze_file_inputs([photo])
    source.write_bytes(b"different-input")
    target = tmp_path / "output"
    result = exporter._run_export(
        library_id="lib",
        library_name="Lib",
        root_path=str(source.parent),
        target_dir=str(target),
        photos=[photo],
        body=ExportLibraryRequest(target_dir=str(target), include_companions=False),
    )
    assert result.failed_count == 1
    assert result.exported_count == 0
    assert not list(Path(result.output_dir).glob("*.jpg"))
    report = json.loads(Path(result.manifest.json_path or "").read_text(encoding="utf-8"))
    assert report["导出摘要"]["任务状态"] == "部分失败"
    assert "发生变化" in report["照片清单"][0]["错误原因"]


def test_hash_catches_same_size_same_mtime_replacement(tmp_path: Path) -> None:
    source = tmp_path / "a.jpg"
    source.write_bytes(b"before")
    stat = source.stat()
    fingerprint = exporter._fingerprint(source)
    expected_hash = hashlib.sha256(b"before").hexdigest()
    source.write_bytes(b"after!")
    os.utime(source, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    # ctime is now part of the cheap guard; the immutable hash independently
    # protects a source whose current stat was accepted at snapshot time.
    assert exporter._fingerprint(source)[:4] == fingerprint[:4]
    with pytest.raises(exporter.ExportError, match="input hash"):
        exporter._copy_file(
            source,
            tmp_path / "output" / "a.jpg",
            expected_fingerprint=exporter._fingerprint(source),
            expected_hash=expected_hash,
        )
    assert not list((tmp_path / "output").iterdir())


def test_companion_failure_rolls_back_complete_photo_members(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = tmp_path / "source" / "a.jpg"
    source.parent.mkdir()
    source.write_bytes(b"jpeg")
    companion = source.with_suffix(".CR3")
    companion.write_bytes(b"raw")
    photo = _photo(source)
    photo.companion_path = str(companion)
    original = exporter.shutil.copystat

    def fail_companion(src: Path, dst: Path) -> None:
        if src == companion:
            raise OSError("companion copy failed")
        original(src, dst)

    monkeypatch.setattr(exporter.shutil, "copystat", fail_companion)
    target = tmp_path / "output"
    result = exporter._run_export(
        library_id="lib",
        library_name="Lib",
        root_path=str(source.parent),
        target_dir=str(target),
        photos=[photo],
        body=ExportLibraryRequest(target_dir=str(target)),
    )
    assert result.failed_count == 1
    assert result.exported_count == result.companion_count == 0
    assert {p.suffix for p in Path(result.output_dir).iterdir()} == {".csv", ".json"}
    assert source.read_bytes() == b"jpeg"
    assert companion.read_bytes() == b"raw"


def test_restarted_job_is_explicitly_interrupted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from engine.core.config import settings

    monkeypatch.setattr(settings, "data_dir", tmp_path)
    job = exporter.ExportJob("restart-job", "lib", total=2, total_bytes=100)
    job.snapshot_path = exporter._job_snapshot_path(job.job_id)
    job.set_output_dir(str(tmp_path / "exported"))
    job.record(exported_main=True)
    exporter._JOBS.pop(job.job_id, None)
    try:
        restored = exporter.get_export_job(job.job_id)
        assert restored is not None
        snapshot = restored.snapshot()
        assert snapshot["status"] == "failed"
        assert snapshot["error"]["code"] == "job_interrupted"
        assert snapshot["output_dir"] == str(tmp_path / "exported")
        assert snapshot["processed"] == snapshot["exported"] == 1
        assert exporter.get_export_job("../../private") is None
    finally:
        exporter._JOBS.pop(job.job_id, None)


@pytest.fixture
async def analyzed_raw_input(tmp_path: Path):
    root = tmp_path / "source"
    root.mkdir()
    source = root / "a.jpg"
    raw = root / "a.CR3"
    source.write_bytes(b"original-primary-jpeg")
    raw.write_bytes(b"original-raw-inference-input")
    db = Database(tmp_path / "input.db")
    await db.connect()
    async with db.transaction() as conn:
        await conn.execute(
            "INSERT INTO libraries (id,display_name,parent_path,root_path,created_at,"
            "last_opened_at) "
            "VALUES ('lib','Lib',?,?,'now','now')",
            (str(tmp_path), str(root)),
        )
        await conn.execute(
            "INSERT INTO photos (id,library_id,file_path,file_name,file_size,file_mtime,file_hash,"
            "format,created_at,companion_path,companion_format,companion_size) "
            "VALUES ('p1','lib',?,'a.jpg',?,'now',?,'JPG','now',?,'CR3',?)",
            (
                str(source),
                source.stat().st_size,
                hashlib.sha256(source.read_bytes()).hexdigest(),
                str(raw),
                raw.stat().st_size,
            ),
        )
    bird = {
        "bbox": {"x1": 0, "y1": 0, "x2": 20, "y2": 20, "confidence": 0.9},
        "quality": {"clipiqa": 0.8, "hyperiqa": 0.8, "combined": 0.8},
        "grade": "select",
        "species": "普通翠鸟",
        "species_candidates": [
            {
                "canonical_sci": "Alcedo atthis",
                "canonical_zh": "普通翠鸟",
                "confidence": 0.9,
                "recognition_state": "recognized",
            }
        ],
    }
    result = PipelineResult.model_validate(
        {
            "photo_id": "p1",
            "detections": [bird],
            "best": bird,
            "bird_count": 1,
            "pipeline_version": "raw-v1",
            "duration_ms": 1,
            "companion_used": True,
        }
    )
    await store_result(
        db,
        "p1",
        result,
        expected_input_revision=0,
        source_path=str(raw),
        source_hash=hashlib.sha256(raw.read_bytes()).hexdigest(),
        fingerprint=source_fingerprint(source, raw),
    )
    try:
        yield db, source, raw, tmp_path / "output"
    finally:
        await db.close()


async def test_changed_analyzed_raw_is_rejected_before_selection_export(analyzed_raw_input):
    db, source, raw, target = analyzed_raw_input
    query = SelectionQueryRequest(species_keys=["sci:Alcedo atthis"])
    preview = await query_selection(db, "lib", query)
    assert preview.matched_photo_ids == ["p1"]
    raw.write_bytes(b"a different RAW with a different bird")
    body = ExportLibraryRequest(
        target_dir=str(target),
        scope="selection",
        selection_query=query,
        projection_revision=preview.projection_revision,
        formats=["CR3"],
    )
    with pytest.raises(exporter.ExportError) as caught:
        await exporter.export_library(db, "lib", body)
    assert caught.value.code == "source_changed"
    assert not list(target.rglob("*.CR3"))
    assert source.read_bytes() == b"original-primary-jpeg"


async def test_raw_export_records_and_checks_the_actual_inference_hash(analyzed_raw_input):
    db, _source, raw, target = analyzed_raw_input
    expected_hash = hashlib.sha256(raw.read_bytes()).hexdigest()
    result = await exporter.export_library(
        db, "lib", ExportLibraryRequest(target_dir=str(target), formats=["CR3"])
    )
    assert result.failed_count == 0
    assert result.companion_count == 1
    assert next(Path(result.output_dir).rglob("*.CR3")).read_bytes() == raw.read_bytes()
    manifest = json.loads(Path(result.manifest.json_path or "").read_text(encoding="utf-8"))
    assert manifest["导出摘要"]["输入快照"][0]["推理源哈希"] == expected_hash
    assert manifest["导出摘要"]["输入快照"][0]["推理源"] == "同伴文件"


@pytest.mark.parametrize("copy_relink", [False, True])
async def test_same_content_relink_keeps_inference_provenance_valid(
    analyzed_raw_input, copy_relink: bool
):
    db, source, raw, target = analyzed_raw_input
    moved = source.parent.with_name("moved")
    if copy_relink:
        moved.mkdir()
        shutil.copy2(source, moved / source.name)
        shutil.copy2(raw, moved / raw.name)
    else:
        source.parent.rename(moved)
    next_source, next_raw = moved / source.name, moved / raw.name
    async with db.transaction() as conn:
        await conn.execute("UPDATE libraries SET root_path=? WHERE id='lib'", (str(moved),))
        await conn.execute(
            "UPDATE photos SET file_path=?,companion_path=? WHERE id='p1'",
            (str(next_source), str(next_raw)),
        )
    result = await exporter.export_library(
        db, "lib", ExportLibraryRequest(target_dir=str(target), formats=["CR3"])
    )
    assert result.failed_count == 0
    assert result.companion_count == 1
    assert next(Path(result.output_dir).rglob("*.CR3")).read_bytes() == next_raw.read_bytes()


async def test_actual_raw_hash_is_verified_even_when_recorded_stat_matches(analyzed_raw_input):
    db, _source, _raw, target = analyzed_raw_input
    async with db.transaction() as conn:
        await conn.execute("UPDATE analysis_results SET source_hash=?", ("0" * 64,))
    result = await exporter.export_library(
        db, "lib", ExportLibraryRequest(target_dir=str(target), formats=["CR3"])
    )
    assert result.failed_count == 1
    assert result.companion_count == 0
    assert not list(Path(result.output_dir).rglob("*.CR3"))


def test_companion_replacement_preserving_mtime_is_not_accepted_mid_job(tmp_path: Path):
    source = tmp_path / "source" / "a.jpg"
    source.parent.mkdir()
    source.write_bytes(b"jpeg")
    raw = source.with_suffix(".CR3")
    raw.write_bytes(b"old-raw")
    photo = _photo(source)
    photo.companion_path = str(raw)
    exporter._freeze_file_inputs([photo])
    original_stat = raw.stat()
    if sys.platform == "win32":
        # A seven-byte fixture can be rewritten within one NTFS clock tick.
        # Ensure this models a distinct physical revision, as a real RAW write does.
        time.sleep(0.03)
    raw.write_bytes(b"new-raw")
    os.utime(raw, ns=(original_stat.st_atime_ns, original_stat.st_mtime_ns))
    result = exporter._run_export(
        library_id="lib",
        library_name="Lib",
        root_path=str(source.parent),
        target_dir=str(tmp_path / "output"),
        photos=[photo],
        body=ExportLibraryRequest(target_dir=str(tmp_path / "output")),
    )
    assert result.failed_count == 1
    assert result.exported_count == result.companion_count == 0
    assert not list(Path(result.output_dir).rglob("*.jpg"))
    assert not list(Path(result.output_dir).rglob("*.CR3"))


def test_flat_export_keeps_each_photo_and_its_metadata_together(tmp_path: Path) -> None:
    root = tmp_path / "src"
    target = tmp_path / "dst"
    photos = []
    for idx in range(2):
        source = root / str(idx) / "burst.jpg"
        source.parent.mkdir(parents=True)
        source.write_bytes(b"\xff\xd8\xff\xd9")
        photo = _photo(source)
        photo.id = str(idx)
        if idx:
            source.with_suffix(".CR3").write_bytes(b"paired raw")
            photo.species = "白鹭"
        photos.append(photo)
    result = exporter._run_export(
        library_id="lib",
        library_name="Lib",
        root_path=str(root),
        target_dir=str(target),
        photos=photos,
        body=ExportLibraryRequest(
            target_dir=str(target), preserve_structure=False, include_xmp_sidecars=True
        ),
    )
    output = Path(result.output_dir)
    assert result.exported_count == result.xmp_count == 2
    assert (output / "burst-1.jpg").exists()
    assert (output / "burst-1.CR3").read_bytes() == b"paired raw"
    assert "白鹭" in (output / "burst-1.xmp").read_text()
    assert not (output / "burst.xmp").exists()
    for path in (result.manifest.csv, result.manifest.json_path):
        assert path and str(target) not in Path(path).read_text()


def test_disappearing_companion_rolls_back_completed_jpeg(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, target = tmp_path / "src", tmp_path / "dst"
    root.mkdir()
    source, companion = root / "a.jpg", root / "a.CR3"
    source.write_bytes(b"jpeg")
    companion.write_bytes(b"raw")
    original_copy = exporter._copy_file

    def remove_after_copy(src, dest, **kwargs):
        result = original_copy(src, dest, **kwargs)
        if src == source:
            companion.rename(root / "moved.CR3")
        return result

    monkeypatch.setattr(exporter, "_copy_file", remove_after_copy)
    result = exporter._run_export(
        library_id="lib",
        library_name="Lib",
        root_path=str(root),
        target_dir=str(target),
        photos=[_photo(source)],
        body=ExportLibraryRequest(target_dir=str(target), include_xmp_sidecars=True),
    )
    assert result.failed_count == 1
    assert result.exported_count == result.companion_count == result.xmp_count == 0
    assert {p.suffix for p in Path(result.output_dir).iterdir()} == {".csv", ".json"}


@pytest.mark.parametrize("when", ["before_freeze", "after_freeze", "missing"])
async def test_raw_inference_and_raw_only_delivery_do_not_depend_on_jpeg(
    analyzed_raw_input, monkeypatch: pytest.MonkeyPatch, when: str
) -> None:
    db, source, raw, target = analyzed_raw_input
    async with db.transaction() as conn:
        await conn.execute(
            "UPDATE photos SET scan_fingerprint=?", (source_fingerprint(source, raw),)
        )
    if when == "after_freeze":
        create = exporter._create_output_dir

        def change_jpeg(path: Path) -> Path:
            source.write_bytes(b"unrelated JPEG")
            return create(path)

        monkeypatch.setattr(exporter, "_create_output_dir", change_jpeg)
    elif when == "missing":
        source.unlink()
    else:
        source.write_bytes(b"unrelated JPEG")
    body = ExportLibraryRequest(target_dir=str(target), formats=["CR3"])
    result = await exporter.export_library(db, "lib", body)
    assert result.failed_count == result.skipped_missing == 0
    assert result.companion_count == 1
    assert next(target.rglob("*.CR3")).read_bytes() == raw.read_bytes()
    assert not list(target.rglob("*.jpg"))
    if when == "before_freeze":
        body.formats = ["JPG"]
        with pytest.raises(exporter.ExportError) as caught:
            await exporter.export_library(db, "lib", body)
        assert caught.value.code == "source_changed"


async def test_jpeg_only_still_depends_on_raw_inference_after_snapshot(
    analyzed_raw_input, monkeypatch: pytest.MonkeyPatch
) -> None:
    db, _source, raw, target = analyzed_raw_input
    create = exporter._create_output_dir

    def change_raw(path: Path) -> Path:
        raw.write_bytes(b"other bird")
        return create(path)

    monkeypatch.setattr(exporter, "_create_output_dir", change_raw)
    result = await exporter.export_library(
        db, "lib", ExportLibraryRequest(target_dir=str(target), formats=["JPG"])
    )
    assert result.failed_count == 1
    assert not list(target.rglob("*.jpg"))


@pytest.mark.parametrize("changed", ["replaced", "legacy_replaced", "unpaired", "needs_rescan"])
async def test_export_respects_scanned_pair_even_when_inference_uses_jpeg(
    analyzed_raw_input, changed: str
) -> None:
    db, source, raw, target = analyzed_raw_input
    paired = changed != "unpaired"
    fingerprint = source_fingerprint(source, raw if paired else None)
    async with db.transaction() as conn:
        await conn.execute(
            "UPDATE photos SET scan_fingerprint=?, companion_path=?, input_needs_scan=?",
            (
                None if changed == "legacy_replaced" else fingerprint,
                str(raw) if paired else None,
                int(changed == "needs_rescan"),
            ),
        )
        await conn.execute(
            "UPDATE analysis_results SET source_path=?, source_hash=?, source_fingerprint=?",
            (str(source), hashlib.sha256(source.read_bytes()).hexdigest(), fingerprint),
        )
    body = ExportLibraryRequest(target_dir=str(target))
    if not paired:
        result = await exporter.export_library(db, "lib", body)
        assert result.exported_count == 1
        assert result.companion_count == 0
        assert not list(target.rglob("*.CR3"))
        return
    if changed.endswith("replaced"):
        previous = raw.stat()
        replacement = raw.with_suffix(".new")
        replacement.write_bytes(b"x" * previous.st_size)
        os.utime(replacement, ns=(previous.st_atime_ns, previous.st_mtime_ns))
        replacement.replace(raw)
    with pytest.raises(exporter.ExportError) as caught:
        await exporter.export_library(db, "lib", body)
    assert caught.value.code == "source_changed"
    assert not target.exists()
    if changed.endswith("replaced"):
        # A stale RAW does not prevent delivery of the unchanged, verified JPEG alone.
        body.formats = ["JPG"]
        result = await exporter.export_library(db, "lib", body)
        assert result.exported_count == 1 and result.companion_count == 0


def test_case_variant_raw_does_not_shadow_embedded_jpeg_xmp(tmp_path: Path) -> None:
    root, target = tmp_path / "src", tmp_path / "dst"
    jpeg, raw = root / "a" / "bird.jpg", root / "b" / "BIRD.CR3"
    jpeg.parent.mkdir(parents=True)
    raw.parent.mkdir()
    jpeg.write_bytes(b"\xff\xd8\xff\xd9")
    raw.write_bytes(b"raw")
    second = _photo(raw)
    second.id = "p2"
    result = exporter._run_export(
        library_id="lib",
        library_name="Lib",
        root_path=str(root),
        target_dir=str(target),
        photos=[_photo(jpeg), second],
        body=ExportLibraryRequest(
            target_dir=str(target), preserve_structure=False, include_xmp_sidecars=True
        ),
    )
    output = Path(result.output_dir)
    assert result.exported_count == result.xmp_count == 2
    assert (output / "bird.jpg").is_file()
    assert (output / "BIRD-1.CR3").is_file()
    assert (output / "BIRD-1.xmp").is_file()
    assert not (output / "BIRD.xmp").exists()


@pytest.mark.parametrize(
    "options",
    [{"formats": ["JPG"]}, {"copy_files": False, "include_xmp_sidecars": True}, {}],
)
async def test_missing_inference_raw_skips_group_for_every_delivery_mode(
    analyzed_raw_input, options
):
    db, _source, raw, target = analyzed_raw_input
    raw.unlink()
    body = ExportLibraryRequest(target_dir=str(target), **options)
    result = await exporter.export_library(db, "lib", body)
    assert result.skipped_missing == result.selected_count == 1
    assert result.exported_count == result.companion_count == result.xmp_count == 0
    assert result.failed_count == 0


def test_missing_group_does_not_reserve_space_for_undeliverable_files(tmp_path: Path):
    valid = tmp_path / "valid.jpg"
    valid.write_bytes(b"jpeg")
    raw = tmp_path / "missing.CR3"
    raw.write_bytes(b"raw" * 1024)
    missing = _photo(raw.with_suffix(".jpg"))
    missing.companion_path = str(raw)
    body = ExportLibraryRequest(target_dir=str(tmp_path / "out"), include_xmp_sidecars=True)
    expected = exporter._estimate_export_bytes([_photo(valid)], body)
    assert exporter._estimate_export_bytes([_photo(valid), missing], body) == expected
    exporter._freeze_file_inputs([missing], body)
    Path(missing.file_path).write_bytes(b"reappeared")
    assert exporter._estimate_export_bytes([missing], body) == 0


@pytest.mark.parametrize("decision", ["reject", "usable", None])
async def test_later_pairing_keeps_standalone_raw_decision_and_delivers_once(
    analyzed_raw_input, decision
):
    db, _source, raw, target = analyzed_raw_input
    async with db.transaction() as conn:
        await conn.execute(
            "INSERT INTO photos (id,library_id,file_path,file_name,file_size,file_mtime,file_hash,"
            "format,created_at) VALUES ('raw','lib',?,'a.CR3',?,'now',?,'CR3','now')",
            (str(raw), raw.stat().st_size, hashlib.sha256(raw.read_bytes()).hexdigest()),
        )
        if decision:
            await conn.execute(
                "INSERT INTO photo_decisions (photo_id,decision,updated_at) VALUES ('raw',?,'now')",
                (decision,),
            )
    formats = await exporter.list_export_formats(db, "lib")
    stat = next(f for f in formats if f.ext == "CR3")
    assert stat.count == 1 and stat.bytes == raw.stat().st_size
    body = ExportLibraryRequest(target_dir=str(target), formats=["CR3"], include_xmp_sidecars=True)
    result = await exporter.export_library(db, "lib", body)
    expected = int(decision != "reject")
    assert result.selected_count == result.xmp_count == expected
    assert result.exported_count + result.companion_count == expected
    assert len(list(target.rglob("*.CR3"))) == len(list(target.rglob("*.xmp"))) == expected
    if expected:
        rating = 4 if decision == "usable" else 5
        assert f'xmp:Rating="{rating}"' in next(target.rglob("*.xmp")).read_text(encoding="utf-8")
