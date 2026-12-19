# pyright: basic
"""Analyzer: orchestrate pipeline invocation for a single photo.

Flow:
    photo_id → lookup photo row → check cache for pipeline_version
        ↓ miss
        run PipelineManager.analyze() → store_result()
        ↓
    return AnalysisOutcome (PipelineResult + "from_cache" flag)

Pipeline readiness 校验：analyzer 在 pipeline not ready 时抛 RuntimeError，
由 API 层转成 503。
"""

from __future__ import annotations

import asyncio
import json
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import aiosqlite
import structlog

from engine.core.database import Database
from engine.core.logging import anonymize_filename
from engine.pipeline.manager import PipelineManager
from engine.pipeline.models import BirdAnalysis, PipelineResult, PoseInfo
from engine.pipeline.preprocess import RAW_EXTENSIONS
from engine.services.cache import get_result_for_version, store_result
from engine.services.photo_input import (
    SourceChangedError,
    StalePhotoInputError,
    mark_source_changed,
    source_fingerprint,
)
from engine.services.queue import Task
from engine.services.scanner import _light_fingerprint, _sha256_file

logger = structlog.stdlib.get_logger()


def _build_anonymized_file_info(
    row: Any,
    file_path: Path,
    companion_path: Path | None,
    *,
    width: int | None = None,
    height: int | None = None,
    companion_used: bool = False,
) -> dict[str, Any]:
    """Build privacy-safe technical metadata for an analyzed image."""
    w = width if width and width > 0 else (int(row["width"]) if row["width"] else None)
    h = height if height and height > 0 else (int(row["height"]) if row["height"] else None)
    ext = file_path.suffix.lower().lstrip(".") or str(row["format"] or "").lower() or "unknown"
    is_raw = f".{ext}" in RAW_EXTENSIONS

    camera_make: str | None = None
    camera_model: str | None = None
    lens_model: str | None = None
    orientation: int | None = None
    raw_exif = row["exif_json"]
    if isinstance(raw_exif, str) and raw_exif:
        try:
            exif = json.loads(raw_exif)
            if isinstance(exif, dict):
                camera_make = str(exif["Make"]).strip() if exif.get("Make") else None
                camera_model = str(exif["Model"]).strip() if exif.get("Model") else None
                lens_model = str(exif["LensModel"]).strip() if exif.get("LensModel") else None
                if exif.get("Orientation") is not None:
                    orientation = int(exif["Orientation"])
        except Exception:  # noqa: BLE001
            pass

    info: dict[str, Any] = {
        "name": anonymize_filename(str(file_path)),
        "format": ext,
        "is_raw": is_raw,
        "size_bytes": int(row["file_size"]) if row["file_size"] is not None else None,
        "width": w,
        "height": h,
        "megapixels": round((w * h) / 1_000_000, 1) if w and h else None,
        "orientation": orientation,
        "has_companion": companion_path is not None,
        "companion_used": companion_used,
    }
    if companion_path is not None:
        info["companion_format"] = (
            companion_path.suffix.lower().lstrip(".")
            or str(row["companion_format"] or "").lower()
            or None
        )
        info["companion_size_bytes"] = (
            int(row["companion_size"]) if row["companion_size"] is not None else None
        )
    if camera_make:
        info["camera_make"] = camera_make
    if camera_model:
        info["camera_model"] = camera_model
    if lens_model:
        info["lens_model"] = lens_model
    return info


@dataclass
class AnalysisOutcome:
    """Analyzer 返回值：结果 + 元信息（是否命中缓存）。"""

    result: PipelineResult
    from_cache: bool  # True: 命中历史缓存；False: 新跑 ONNX 推理


async def analyze_photo(
    db: Database,
    pipeline: PipelineManager,
    photo_id: str,
    *,
    force_rerun: bool = False,
    expected_input_revision: int | None = None,
    claim: Task | None = None,
) -> AnalysisOutcome:
    """Analyze one photo, using cache if available.

    Args:
        photo_id: photos 表主键
        force_rerun: True → 忽略缓存命中，强制重跑（"重新分析"）

    Raises:
        RuntimeError: 找不到 photo，或 pipeline 尚未就绪
        FileNotFoundError: photo.file_path 指向的文件不存在

    Returns:
        AnalysisOutcome（含 from_cache 标志）
    """
    t_total_start = time.perf_counter()
    if not pipeline.is_ready:
        msg = "Pipeline not ready; core models not loaded"
        raise RuntimeError(msg)

    async with (
        db.transaction() as conn,
        conn.execute(
            "SELECT p.*, (SELECT source_fingerprint FROM analysis_results ar "
            "WHERE ar.photo_id=p.id "
            "AND ar.is_active=1 AND ar.input_revision=p.input_revision "
            "AND ar.input_hash IS p.file_hash LIMIT 1) "
            "AS previous_fingerprint "
            "FROM photos p WHERE p.id=?",
            (photo_id,),
        ) as cur,
    ):
        row = await cur.fetchone()
    if row is None:
        msg = f"Photo not found: {photo_id}"
        raise RuntimeError(msg)
    try:
        return await _analyze_photo(
            db,
            pipeline,
            photo_id,
            row,
            t_total_start,
            force_rerun=force_rerun,
            expected_input_revision=expected_input_revision,
            claim=claim,
        )
    except SourceChangedError as exc:
        # Also covers source checks in store_result after waiting for a writer.
        await mark_source_changed(
            db,
            exc.photo_id,
            exc.input_revision,
            expected_scan_fingerprint=row["scan_fingerprint"],
            claim=claim,
        )
        raise


async def _analyze_photo(
    db: Database,
    pipeline: PipelineManager,
    photo_id: str,
    row: aiosqlite.Row,
    t_total_start: float,
    *,
    force_rerun: bool,
    expected_input_revision: int | None,
    claim: Task | None,
) -> AnalysisOutcome:
    library_id = str(row["library_id"])
    file_path = Path(str(row["file_path"]))
    companion_raw = row["companion_path"]
    companion_path = Path(str(companion_raw)) if companion_raw else None
    # photos.width/height 是主文件(JPG)EXIF 维度。companion fallback 后,result.bbox
    # 在 RAW 像素空间,需要按比例缩放到主文件空间,UI bboxToPercentBoxes 才能正确渲染。
    primary_width = int(row["width"]) if row["width"] is not None else 0
    primary_height = int(row["height"]) if row["height"] is not None else 0

    revision = int(row["input_revision"])
    if row["input_needs_scan"]:
        raise SourceChangedError(photo_id, revision, "Source requires a folder rescan")
    if expected_input_revision is not None and revision != expected_input_revision:
        raise StalePhotoInputError(f"Photo changed after task claim: {photo_id}")
    t_fp_start = time.perf_counter()
    before = await asyncio.to_thread(source_fingerprint, file_path, companion_path)
    if any(
        recorded and before != recorded
        for recorded in (row["scan_fingerprint"], row["previous_fingerprint"])
    ):
        raise SourceChangedError(photo_id, revision, "Recorded source identity changed")
    try:
        current_size, current_mtime = await asyncio.to_thread(_light_fingerprint, file_path)
    except FileNotFoundError:
        pass  # Keep the existing missing-file error path.
    else:
        if current_size != int(row["file_size"]) or current_mtime != row["file_mtime"]:
            raise SourceChangedError(photo_id, revision, "Source metadata changed since scanning")
    if companion_path is not None and row["companion_size"] is not None:
        try:
            comp_size, comp_mtime = await asyncio.to_thread(_light_fingerprint, companion_path)
        except FileNotFoundError:
            raise SourceChangedError(photo_id, revision, "Companion source disappeared") from None
        if comp_size != int(row["companion_size"]) or (
            row["companion_mtime"] is not None and comp_mtime != row["companion_mtime"]
        ):
            raise SourceChangedError(photo_id, revision, "Companion source metadata changed")
    recorded_hash = str(row["file_hash"] or "")
    has_sha = len(recorded_hash) == 64 and all(
        c in "0123456789abcdef" for c in recorded_hash.lower()
    )
    # Legacy rows may have only a SHA. Check it before a cache hit or
    # RAW fallback can associate the current source with an older result.
    if (
        has_sha
        and row["scan_fingerprint"] is None
        and await asyncio.to_thread(_sha256_file, file_path) != recorded_hash
    ):
        raise SourceChangedError(photo_id, revision, "Primary source SHA-256 changed")
    t_fp_ms = (time.perf_counter() - t_fp_start) * 1000
    analyzed_source = file_path
    current_version = pipeline.pipeline_version

    t_cache_ms = 0.0
    if not force_rerun:
        t_cache_start = time.perf_counter()
        cached = await get_result_for_version(db, photo_id, current_version)
        t_cache_ms = (time.perf_counter() - t_cache_start) * 1000
        if cached is not None and not any(
            stage.status == "failed" and stage.retryable is True
            for stage in cached.stage_outcomes.values()
        ):
            # 命中仍需确保 active（可能被手动切换过）
            if before != await asyncio.to_thread(source_fingerprint, file_path, companion_path):
                raise SourceChangedError(photo_id, revision, "Photo changed during cache lookup")
            t_store_start = time.perf_counter()
            await store_result(
                db,
                photo_id,
                cached,
                expected_input_revision=revision,
                expected_input_hash=row["file_hash"],
                fingerprint=before,
                claim=claim,
            )
            t_store_ms = (time.perf_counter() - t_store_start) * 1000
            total_ms = (time.perf_counter() - t_total_start) * 1000
            await logger.ainfo(
                "photo_analysis_done",
                category="task_metric",
                library_id=library_id,
                photo_id=photo_id,
                pipeline_version=current_version,
                from_cache=True,
                file=_build_anonymized_file_info(
                    row,
                    file_path,
                    companion_path,
                    width=cached.image_width or primary_width,
                    height=cached.image_height or primary_height,
                    companion_used=cached.companion_used,
                ),
                stages_ms={
                    "fingerprint": round(t_fp_ms, 1),
                    "cache_lookup": round(t_cache_ms, 1),
                    "db_store": round(t_store_ms, 1),
                    "total": round(total_ms, 1),
                },
                outcome={
                    "bird_count": cached.bird_count,
                    "grade": cached.best.grade.value if cached.best else None,
                    "yolo_cpu_fallback": cached.yolo_cpu_fallback,
                },
            )
            return AnalysisOutcome(result=cached, from_cache=True)

    # 同步 stat 对本地文件来说耗时可忽略，不值得额外 asyncio.to_thread 包装
    if not file_path.exists():  # noqa: ASYNC240
        msg = f"File not found on disk: {file_path}"
        raise FileNotFoundError(msg)

    try:
        result = await pipeline.analyze(file_path, photo_id=photo_id)
    except (OSError, ValueError) as e:
        # 仅在"读图阶段错误"时 fallback 到 companion(RAW)。覆盖范围:
        #   - PIL OSError "broken data stream" / "image file is truncated"
        #   - PIL UnidentifiedImageError(继承 OSError)
        #   - rawpy LibRawIOError(继承 OSError)
        #   - 我们自己的 ValueError("Unsupported image format")
        # 不 fallback:模型 abort / MPS GPU 错误 / 内存爆 / 算法异常 — 这些跟主/同伴
        # 文件无关,fallback 也是浪费,直接 raise 让 task_queue 记 DEAD。
        if companion_path is None or not companion_path.exists():  # noqa: ASYNC240
            await logger.awarning(
                "photo_analysis_failed",
                category="task_metric",
                library_id=library_id,
                photo_id=photo_id,
                file=_build_anonymized_file_info(row, file_path, companion_path),
                stages_ms={
                    "fingerprint": round(t_fp_ms, 1),
                    "cache_lookup": round(t_cache_ms, 1),
                    "total": round((time.perf_counter() - t_total_start) * 1000, 1),
                },
                error_stage="decode",
                error_type=type(e).__name__,
            )
            raise
        await logger.awarning(
            "Pipeline failed on primary, trying companion fallback",
            photo_id=photo_id,
            primary=str(file_path),
            companion=str(companion_path),
            error=str(e),
        )
        result = await pipeline.analyze(companion_path, photo_id=photo_id)
        analyzed_source = companion_path
        result.companion_used = True
        # bbox/keypoint 来自 RAW 像素空间(image_width/image_height = RAW 尺寸);
        # 主文件(JPG)EXIF 维度可能不同(典型差异 几px ~ 几% 边距),需缩放到主文件空间
        # 否则前端 row.width/height 做归一化后 bbox 整体偏移。
        if (
            primary_width > 0
            and primary_height > 0
            and result.image_width > 0
            and result.image_height > 0
            and (result.image_width != primary_width or result.image_height != primary_height)
        ):
            sx = primary_width / result.image_width
            sy = primary_height / result.image_height
            await logger.ainfo(
                "Rescaling companion fallback bbox to primary space",
                photo_id=photo_id,
                analyzed_dims=(result.image_width, result.image_height),
                primary_dims=(primary_width, primary_height),
                scale=(sx, sy),
            )
            # result.best 是 detections 中某条的引用(manager 用 max() 选出),
            # 缩放 detections 已覆盖 best,不要再单独缩放 best 否则会双重缩放。
            for det in result.detections:
                _scale_detection(det, sx, sy)
            result.image_width = primary_width
            result.image_height = primary_height
        await logger.ainfo(
            "Companion fallback succeeded",
            photo_id=photo_id,
            companion=str(companion_path),
        )
    except Exception as exc:
        await logger.aerror(
            "photo_analysis_failed",
            category="task_metric",
            library_id=library_id,
            photo_id=photo_id,
            file=_build_anonymized_file_info(row, file_path, companion_path),
            stages_ms={
                "fingerprint": round(t_fp_ms, 1),
                "cache_lookup": round(t_cache_ms, 1),
                "total": round((time.perf_counter() - t_total_start) * 1000, 1),
            },
            error_stage="inference",
            error_type=type(exc).__name__,
        )
        raise

    after = await asyncio.to_thread(source_fingerprint, file_path, companion_path)
    if before != after:
        raise SourceChangedError(photo_id, revision, "Photo changed during inference")
    if analyzed_source == file_path and has_sha:
        # Primary file size/mtime matched the scanned row before inference and its
        # stat fingerprint did not change during inference; reuse the persisted SHA-256
        # instead of re-reading a 50 MB RAW file from disk a second time.
        source_hash = recorded_hash
    else:
        source_hash = await asyncio.to_thread(_sha256_file, analyzed_source)
    t_store_start = time.perf_counter()
    await store_result(
        db,
        photo_id,
        result,
        expected_input_revision=revision,
        expected_input_hash=row["file_hash"],
        source_path=str(analyzed_source),
        source_hash=source_hash,
        fingerprint=before,
        claim=claim,
    )
    t_store_ms = (time.perf_counter() - t_store_start) * 1000
    total_ms = (time.perf_counter() - t_total_start) * 1000

    stages = dict(result.stage_timings)
    stages["fingerprint"] = round(t_fp_ms, 1)
    stages["cache_lookup"] = round(t_cache_ms, 1)
    stages["db_store"] = round(t_store_ms, 1)
    stages["total"] = round(total_ms, 1)
    top_state = (
        result.best.species_candidates[0].recognition_state
        if result.best and result.best.species_candidates
        else None
    )
    await logger.ainfo(
        "photo_analysis_done",
        category="task_metric",
        library_id=library_id,
        photo_id=photo_id,
        pipeline_version=current_version,
        from_cache=False,
        file=_build_anonymized_file_info(
            row,
            file_path,
            companion_path,
            width=result.image_width or primary_width,
            height=result.image_height or primary_height,
            companion_used=result.companion_used,
        ),
        stages_ms=stages,
        outcome={
            "bird_count": result.bird_count,
            "grade": result.best.grade.value if result.best else None,
            "yolo_cpu_fallback": result.yolo_cpu_fallback,
            "species_state": top_state,
        },
    )

    return AnalysisOutcome(result=result, from_cache=False)


def _scale_detection(det: BirdAnalysis, sx: float, sy: float) -> None:
    """In-place scale bbox + pose keypoints by (sx, sy) for coord-space migration."""
    det.bbox.x1 *= sx
    det.bbox.x2 *= sx
    det.bbox.y1 *= sy
    det.bbox.y2 *= sy
    if det.pose is not None:
        _scale_pose(det.pose, sx, sy)


def _scale_pose(pose: PoseInfo, sx: float, sy: float) -> None:
    """In-place scale all 11 keypoints of a PoseInfo."""
    for kp_name in (
        "bill",
        "crown",
        "nape",
        "left_eye",
        "right_eye",
        "belly",
        "breast",
        "back",
        "tail",
        "left_wing",
        "right_wing",
    ):
        kp = getattr(pose, kp_name)
        kp.x *= sx
        kp.y *= sy
