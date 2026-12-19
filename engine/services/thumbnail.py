# pyright: basic
"""Dual-level thumbnail generation service.

两级缩略图策略（TECHNICAL_SPEC §8.4）：
- grid: 长边 384px, JPEG 80%, 用于网格浏览（虚拟列表大量渲染）
- preview: 长边 1920px, JPEG 85%, 用于单张预览

RAW 文件优化（TECHNICAL_SPEC §9.4）：优先用 rawpy.extract_thumb() 读取相机
内嵌的全尺寸 JPEG 预览（CR3 实测能到 8192×5464），避免完整 RAW 解码的高 CPU
开销。只有内嵌预览不够大时才回退完整解码。

缓存位置：`~/.plumelens/derived/thumbnails/{grid,preview}/{photo_id}.jpg`
"""

from __future__ import annotations

import asyncio
import contextlib
import io
import os
import time
import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from weakref import WeakKeyDictionary

import structlog
from PIL import Image, ImageOps

from engine.core.config import settings
from engine.core.database import Database
from engine.core.orientation import exif_orientation, orient_image, raw_orientation
from engine.core.windows_resources import MemoryBoundLimiter
from engine.pipeline.preprocess import IMAGE_EXTENSIONS, RAW_EXTENSIONS
from engine.services.event_bus import publish_library_event
from engine.services.photo_input import mark_source_changed, source_fingerprint

logger = structlog.stdlib.get_logger()
_decode_limits: WeakKeyDictionary[asyncio.AbstractEventLoop, MemoryBoundLimiter] = (
    WeakKeyDictionary()
)

# 两级尺寸定义
GRID_LONG_EDGE = 384
PREVIEW_LONG_EDGE = 1920
GRID_QUALITY = 80
PREVIEW_QUALITY = 85

# 内嵌 RAW 预览至少需要该尺寸才能用于 preview；不够大时回退完整解码
MIN_EMBEDDED_FOR_PREVIEW = PREVIEW_LONG_EDGE

# Avoid a top-level "cache" directory under Electron's userData. Chromium owns
# "Cache" there, and macOS' default case-insensitive filesystem makes "cache"
# collide with it.
THUMBNAIL_CACHE_ROOT = Path("derived") / "thumbnails"


def thumbnail_cache_root(data_dir: Path) -> Path:
    """Return the app-owned thumbnail root for a PlumeLens data directory."""
    return data_dir / THUMBNAIL_CACHE_ROOT


@dataclass
class ThumbnailPaths:
    """生成的缩略图文件路径（绝对路径）。"""

    grid: Path
    preview: Path


def delete_thumbnails_for_photos(photo_ids: Iterable[str], cache_root: Path) -> int:
    """删除这些 photo 的 grid + preview 缩略图,返回实际删掉的文件数。

    库被移除后 DB 行随 CASCADE 一起没了,缓存文件却再无任何引用能找到它们 ——
    不在这里清就是永久泄漏(实测单个用户 derived/thumbnails 已到 3.2 GB)。
    单个文件删除失败不影响其余(权限/占用),只记账不抛。
    """
    removed = 0
    ids = set(photo_ids)
    if not ids:
        return 0
    # One pass per directory, even when removing tens of thousands of photos.
    for kind in ("grid", "preview"):
        for path in (cache_root / kind).glob("*.jpg"):
            stem = path.stem
            if stem not in ids:
                photo_id, _, revision = stem.rpartition("-r")
                if photo_id not in ids or not revision.isdecimal():
                    continue
            try:
                path.unlink()
            except FileNotFoundError:
                continue
            except OSError as e:
                logger.warning("Failed to delete thumbnail", path=str(path), error=str(e))
                continue
            removed += 1
    return removed


def _resize_long_edge(img: Image.Image, long_edge: int) -> Image.Image:
    """Resize preserving aspect ratio so the longer side equals `long_edge`."""
    w, h = img.size
    if max(w, h) <= long_edge:
        return img
    if w >= h:
        new_w = long_edge
        new_h = max(1, round(h * long_edge / w))
    else:
        new_h = long_edge
        new_w = max(1, round(w * long_edge / h))
    return img.resize((new_w, new_h), Image.Resampling.LANCZOS)


def _save_jpeg(img: Image.Image, out: Path, quality: int) -> None:
    """Ensure RGB + save JPEG atomically via temp file and os.replace."""
    out.parent.mkdir(parents=True, exist_ok=True)
    rgb = img.convert("RGB") if img.mode != "RGB" else img
    tmp = out.with_name(f".{out.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp")
    try:
        rgb.save(tmp, "JPEG", quality=quality, optimize=True)
        os.replace(tmp, out)
    except BaseException:
        with contextlib.suppress(OSError):
            tmp.unlink(missing_ok=True)
        raise


def _decode_preview(image: Image.Image) -> Image.Image:
    """Decode JPEG at the nearest useful native resolution for display only.

    Pillow's JPEG decoder can discard unneeded DCT coefficients before allocating
    full-resolution pixels. Keep the inference loader separate and lossless.
    """
    ratio = min(1.0, PREVIEW_LONG_EDGE / max(image.size))
    target = (max(1, round(image.width * ratio)), max(1, round(image.height * ratio)))
    image.draft("RGB", target)
    image.load()
    return image


def _load_source_image(path: Path) -> Image.Image:
    """Load an image as PIL.Image with EXIF orientation applied.

    Strategy:
    - RAW：先 rawpy.extract_thumb（通常是相机内嵌全尺寸 JPEG，几 MB 而非 60MB）
      若内嵌预览宽高都不足以生成 preview 级（<1920px），回退完整 rawpy 解码
    - 标准图：Pillow 直接打开
    """
    suffix = path.suffix.lower()

    if suffix in IMAGE_EXTENSIONS:
        img = Image.open(path)
        _decode_preview(img)
        return ImageOps.exif_transpose(img) or img

    if suffix in RAW_EXTENSIONS:
        # RAW helper returns pixels already in the common display orientation.
        return _load_raw_with_embedded_preview(path)

    msg = f"Unsupported image format: {suffix}"
    raise ValueError(msg)


def _load_raw_with_embedded_preview(path: Path) -> Image.Image:
    """Try embedded preview first (fast), fall back to full decode (slow but correct)."""
    import rawpy

    # rawpy exports C-extension enums dynamically, outside its static module API.
    thumb_format = getattr(rawpy, "ThumbFormat")  # noqa: B009 - dynamic C-extension export
    try:
        with rawpy.imread(str(path)) as raw:
            orientation = raw_orientation(path, int(raw.sizes.flip))
            thumb = raw.extract_thumb()
            if thumb.format == thumb_format.JPEG and isinstance(
                thumb.data, (bytes, bytearray, memoryview)
            ):
                embedded = Image.open(io.BytesIO(thumb.data))
                _decode_preview(embedded)
                # 不够大 → 回退完整解码（仅当 preview 级别需要时）
                if max(embedded.size) >= MIN_EMBEDDED_FOR_PREVIEW:
                    return orient_image(embedded, exif_orientation(embedded) or orientation)
                # 小于阈值：继续往下走完整解码
                logger.info(
                    "Embedded RAW preview too small, falling back to full decode",
                    path=str(path),
                    size=embedded.size,
                )
            elif thumb.format == thumb_format.BITMAP:
                import numpy as np

                if (
                    isinstance(thumb.data, np.ndarray)
                    and thumb.data.ndim == 3
                    and thumb.data.shape[2] == 3
                ):
                    return orient_image(Image.fromarray(thumb.data.astype("uint8")), orientation)
    except Exception as e:
        logger.warning(
            "extract_thumb failed, falling back to full decode",
            path=str(path),
            error=str(e),
        )

    # Fallback：完整 RAW 解码
    with rawpy.imread(str(path)) as raw:
        orientation = raw_orientation(path, int(raw.sizes.flip))
        rgb = raw.postprocess(
            use_camera_wb=True,
            output_bps=8,
            no_auto_bright=True,
            user_flip=0,
        )
    import numpy as np

    arr: np.ndarray = rgb
    return orient_image(Image.fromarray(arr.astype("uint8")), orientation)


def _generate_pair_sync(
    source: Path,
    photo_id: str,
    cache_root: Path,
) -> ThumbnailPaths:
    """同步生成 grid + preview 缩略图（runs in thread pool）。"""
    grid_path = cache_root / "grid" / f"{photo_id}.jpg"
    preview_path = cache_root / "preview" / f"{photo_id}.jpg"

    img = _load_source_image(source)

    preview_img = _resize_long_edge(img, PREVIEW_LONG_EDGE)
    _save_jpeg(preview_img, preview_path, PREVIEW_QUALITY)

    grid_img = _resize_long_edge(preview_img, GRID_LONG_EDGE)
    _save_jpeg(grid_img, grid_path, GRID_QUALITY)

    return ThumbnailPaths(grid=grid_path, preview=preview_path)


async def generate_thumbnails(
    source: Path,
    photo_id: str,
    cache_root: Path,
) -> ThumbnailPaths:
    """Async wrapper — runs decode + resize + save in a thread pool."""
    loop = asyncio.get_running_loop()
    if loop not in _decode_limits:
        _decode_limits[loop] = MemoryBoundLimiter(
            settings.thumbnail_concurrency, bytes_per_worker=512 * 1024**2
        )
    return await _decode_limits[loop].run_in_thread(
        _generate_pair_sync, source, photo_id, cache_root
    )


async def ensure_thumbnails_for_photo(
    db: Database,
    photo_id: str,
    cache_root: Path,
    *,
    force: bool = False,
) -> ThumbnailPaths | None:
    """Ensure thumbnails exist for the given photo (build if missing, update photos table).

    Args:
        photo_id: photos.id
        cache_root: ~/.plumelens/derived/thumbnails/（内部会分 grid/ 和 preview/）
        force: True → 即使 photos.thumb_grid 已存在也重建

    Returns:
        ThumbnailPaths if built or already present; None if the source file is missing.

    JPG→RAW companion fallback:与 analyzer 一致 — 主文件解码失败(broken data stream
    / truncated 等 PIL OSError)且有 companion RAW pair 时,自动用 companion 重生。
    避免选片页对坏 JPG 永远空缩略图(虽然 pipeline 会 fallback 成功,但 thumbnail
    层之前没复用这个 fallback)。
    """
    async with (
        db.read_snapshot() as conn,
        conn.execute(
            "SELECT p.file_path,p.companion_path,p.thumb_grid,p.thumb_preview,p.input_revision,"
            "p.input_needs_scan,p.scan_fingerprint,(SELECT source_fingerprint "
            "FROM analysis_results ar WHERE ar.photo_id=p.id AND ar.is_active=1 "
            "AND ar.input_revision=p.input_revision LIMIT 1) AS previous_fingerprint "
            "FROM photos p WHERE p.id=?",
            (photo_id,),
        ) as cur,
    ):
        row = await cur.fetchone()
    if row is None:
        msg = f"Photo not found: {photo_id}"
        raise RuntimeError(msg)

    source = Path(str(row["file_path"]))
    companion_raw = row["companion_path"]
    companion = Path(str(companion_raw)) if companion_raw else None
    revision = int(row["input_revision"])
    # Revision-specific names prevent an old decode overwriting the current input.
    thumbnail_id = photo_id if revision == 0 else f"{photo_id}-r{revision}"
    if row["input_needs_scan"]:
        return None
    fingerprint = await asyncio.to_thread(source_fingerprint, source, companion)
    if any(
        recorded and fingerprint != recorded
        for recorded in (row["scan_fingerprint"], row["previous_fingerprint"])
    ):
        await mark_source_changed(
            db, photo_id, revision, expected_scan_fingerprint=row["scan_fingerprint"]
        )
        return None
    grid_rel = row["thumb_grid"]
    preview_rel = row["thumb_preview"]

    if not force and grid_rel and preview_rel:
        grid_p = cache_root / str(grid_rel)
        preview_p = cache_root / str(preview_rel)
        if grid_p.exists() and preview_p.exists():
            return ThumbnailPaths(grid=grid_p, preview=preview_p)

    if not source.exists():  # noqa: ASYNC240
        logger.warning("Source missing, cannot build thumbnails", photo_id=photo_id)
        return None

    try:
        paths = await generate_thumbnails(source, thumbnail_id, cache_root)
    except (OSError, ValueError) as e:
        # 文件级损坏 → 试 companion RAW(扩展名是 RAW 才走,走的是 rawpy 的另一条路径,
        # 跟坏 JPG 完全独立)。companion 存在性已经在 ALTER TABLE 时校验过(scanner 维护)。
        if companion is None or not companion.exists():  # noqa: ASYNC240
            raise
        await logger.awarning(
            "Thumbnail failed on primary, trying companion fallback",
            photo_id=photo_id,
            primary=str(source),
            companion=str(companion),
            error=str(e)[:120],
        )
        paths = await generate_thumbnails(companion, thumbnail_id, cache_root)
        await logger.ainfo(
            "Companion thumbnail fallback succeeded",
            photo_id=photo_id,
            companion=str(companion),
        )

    if fingerprint != await asyncio.to_thread(source_fingerprint, source, companion):
        await mark_source_changed(
            db, photo_id, revision, expected_scan_fingerprint=row["scan_fingerprint"]
        )
        return None
    grid_rel_str = f"grid/{thumbnail_id}.jpg"
    preview_rel_str = f"preview/{thumbnail_id}.jpg"
    async with db.transaction() as conn:
        if fingerprint != source_fingerprint(source, companion):
            await mark_source_changed(
                db, photo_id, revision, expected_scan_fingerprint=row["scan_fingerprint"]
            )
            return None
        # A parallel first analysis can fill a legacy NULL with exactly
        # the fingerprint we decoded. Any other change still loses the write.
        async with conn.execute(
            "UPDATE photos SET thumb_grid=?,thumb_preview=? WHERE id=? AND input_revision=? "
            "AND file_path=? AND companion_path IS ? AND input_needs_scan=0 "
            "AND (scan_fingerprint IS ? OR (? IS NULL AND scan_fingerprint=?)) RETURNING id",
            (
                grid_rel_str,
                preview_rel_str,
                photo_id,
                revision,
                str(source),
                str(companion) if companion else None,
                row["scan_fingerprint"],
                row["scan_fingerprint"],
                fingerprint,
            ),
        ) as cur:
            if await cur.fetchone() is None:
                return None

    await logger.ainfo(
        "Thumbnails generated",
        photo_id=photo_id,
        grid=str(paths.grid),
        preview=str(paths.preview),
    )
    return paths


async def generate_library_thumbnails(
    db: Database,
    library_id: str,
    cache_root: Path,
    *,
    concurrency: int | None = None,
    batch_size: int = 64,
) -> dict[str, int]:
    """Build thumbnails for all photos in a library that don't have them yet.

    Returns:
        {"built": N, "skipped": M, "failed": K}
    """
    built = 0
    skipped = 0
    failed = 0
    sem = asyncio.Semaphore(concurrency or settings.thumbnail_concurrency)

    async def _one(
        pid: str,
        thumb_grid: str | None,
        thumb_preview: str | None,
    ) -> tuple[str, str]:
        """Returns (photo_id, 'built' / 'skipped' / 'failed')."""
        async with sem:
            try:
                # 先看磁盘上文件是否齐全；齐全则 skip 不重做
                if thumb_grid and thumb_preview:
                    grid_p = cache_root / thumb_grid
                    preview_p = cache_root / thumb_preview
                    if grid_p.exists() and preview_p.exists():
                        return pid, "skipped"
                # 否则真生成（force=True 让 ensure 不再走它内部的存在判断，避免双重 check）
                result = await ensure_thumbnails_for_photo(db, pid, cache_root, force=True)
                return pid, "built" if result is not None else "failed"
            except Exception as e:
                logger.warning("Thumbnail failed", photo_id=pid, error=str(e))
                return pid, "failed"

    # 取所有照片（不止 thumb_grid IS NULL 的），但分页处理：
    # 真实图片解码由 semaphore 控制并发，DB 记录和 coroutine 也不一次性堆整库。
    batch_t0 = time.perf_counter()
    last_rowid = 0
    while True:
        async with (
            db.read_snapshot() as conn,
            conn.execute(
                "SELECT rowid AS scan_rowid, id, thumb_grid, thumb_preview "
                "FROM photos WHERE library_id = ? AND rowid > ? "
                "ORDER BY rowid LIMIT ?",
                (library_id, last_rowid, batch_size),
            ) as cur,
        ):
            rows = list(await cur.fetchall())
        if not rows:
            break

        outcomes = await asyncio.gather(
            *[
                _one(
                    str(row["id"]),
                    str(row["thumb_grid"]) if row["thumb_grid"] else None,
                    str(row["thumb_preview"]) if row["thumb_preview"] else None,
                )
                for row in rows
            ]
        )
        last_rowid = int(rows[-1]["scan_rowid"])
        built_ids: list[str] = []
        failed_ids: list[str] = []
        for pid, outcome in outcomes:
            if outcome == "built":
                built += 1
                built_ids.append(pid)
            elif outcome == "skipped":
                skipped += 1
            else:
                failed += 1
                failed_ids.append(pid)

        if built_ids or failed_ids:
            publish_library_event(
                library_id,
                "thumbnail_batch",
                {
                    "built": built_ids,
                    "failed": failed_ids,
                    "built_count": built,
                    "skipped_count": skipped,
                    "failed_count": failed,
                },
            )

    report = {"built": built, "skipped": skipped, "failed": failed}
    if built > 0 or failed > 0:
        await logger.ainfo(
            "thumbnail_batch_done",
            category="task_metric",
            library_id=library_id,
            built=built,
            skipped=skipped,
            failed=failed,
            stages_ms={"total": round((time.perf_counter() - batch_t0) * 1000, 1)},
        )
    publish_library_event(library_id, "thumbnail_complete", report)
    return report
