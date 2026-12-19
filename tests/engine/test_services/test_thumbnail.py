"""Tests for thumbnail service (JPEG path; RAW path tested via integration elsewhere)."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from engine.core.database import Database
from engine.services.event_bus import subscribe_library_events, unsubscribe_library_events
from engine.services.thumbnail import (
    GRID_LONG_EDGE,
    PREVIEW_LONG_EDGE,
    ensure_thumbnails_for_photo,
    generate_library_thumbnails,
    generate_thumbnails,
)
from PIL import Image


@pytest.fixture
async def db_with_photos(tmp_path: Path) -> tuple[Database, Path]:
    """Setup: database + 3 real JPEG files + 3 photos rows."""
    db = Database(tmp_path / "thumb_test.db")
    await db.connect()
    await db.conn.execute(
        "INSERT INTO libraries (id, display_name, parent_path, root_path, "
        "created_at, last_opened_at) VALUES ('lib-1', 'X', '/p', '/p/r', "
        "'2026-04-24', '2026-04-24')",
    )
    photo_dir = tmp_path / "photos"
    photo_dir.mkdir()
    for i in range(3):
        path = photo_dir / f"p{i}.jpg"
        # 制作一张大于 PREVIEW_LONG_EDGE(1920) 的原图，确认 resize 真的缩小且控制单测像素量
        Image.new("RGB", (2400, 1800), color=(10 * i, 20 * i, 30 * i)).save(
            path,
            "JPEG",
            quality=85,
        )
        await db.conn.execute(
            "INSERT INTO photos (id, file_path, file_name, file_size, "
            "file_mtime, created_at, library_id) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (f"photo-{i}", str(path), f"p{i}.jpg", 100, "2026-04-24", "2026-04-24", "lib-1"),
        )
    await db.conn.commit()
    yield db, tmp_path / "cache"
    await db.close()


class TestGenerateThumbnails:
    async def test_creates_both_levels(self, tmp_path: Path) -> None:
        src = tmp_path / "a.jpg"
        Image.new("RGB", (2400, 1800), (50, 100, 150)).save(src, "JPEG")
        cache = tmp_path / "cache"

        paths = await generate_thumbnails(src, "photo-a", cache)
        assert paths.grid.exists()
        assert paths.preview.exists()

        with Image.open(paths.grid) as g:
            assert max(g.size) == GRID_LONG_EDGE
        with Image.open(paths.preview) as p:
            assert max(p.size) == PREVIEW_LONG_EDGE

    async def test_preserves_aspect_ratio(self, tmp_path: Path) -> None:
        src = tmp_path / "landscape.jpg"
        Image.new("RGB", (2400, 1200), (200, 200, 200)).save(src, "JPEG")
        cache = tmp_path / "cache"

        paths = await generate_thumbnails(src, "ls", cache)
        with Image.open(paths.grid) as g:
            # 2400:1200 = 2:1 → grid 应是 384×192
            assert g.size == (384, 192)
        with Image.open(paths.preview) as p:
            assert p.size == (1920, 960)

    async def test_small_source_not_upscaled(self, tmp_path: Path) -> None:
        """若原图已经比目标尺寸小，不应放大。"""
        src = tmp_path / "tiny.jpg"
        Image.new("RGB", (200, 150), (100, 100, 100)).save(src, "JPEG")
        cache = tmp_path / "cache"

        paths = await generate_thumbnails(src, "tiny", cache)
        with Image.open(paths.preview) as p:
            assert p.size == (200, 150)
        with Image.open(paths.grid) as g:
            # grid 也不会放大（但 preview 已经 <= 384 直接复用）
            assert max(g.size) <= GRID_LONG_EDGE


class TestEnsureThumbnailsForPhoto:
    async def test_legacy_decode_rejects_different_published_stamp(
        self, db_with_photos: tuple[Database, Path], monkeypatch
    ) -> None:
        from engine.services import thumbnail
        from engine.services.photo_input import source_fingerprint

        db, cache = db_with_photos

        async def publish_other_stamp(source, photo_id, cache_root):
            paths = await generate_thumbnails(source, photo_id, cache_root)
            async with db.transaction() as conn:
                await conn.execute(
                    "UPDATE photos SET scan_fingerprint=? WHERE id=?",
                    (source_fingerprint(source.with_name("p1.jpg")), photo_id),
                )
            return paths

        monkeypatch.setattr(thumbnail, "generate_thumbnails", publish_other_stamp)
        assert await ensure_thumbnails_for_photo(db, "photo-0", cache) is None
        async with db.conn.execute(
            "SELECT thumb_grid,thumb_preview FROM photos WHERE id='photo-0'"
        ) as cur:
            assert tuple(await cur.fetchone()) == (None, None)

    async def test_builds_and_updates_photos_table(
        self,
        db_with_photos: tuple[Database, Path],
    ) -> None:
        db, cache = db_with_photos
        paths = await ensure_thumbnails_for_photo(db, "photo-0", cache)
        assert paths is not None
        assert paths.grid.exists()

        async with db.conn.execute(
            "SELECT thumb_grid, thumb_preview FROM photos WHERE id='photo-0'"
        ) as cur:
            row = await cur.fetchone()
        assert row is not None
        assert row["thumb_grid"] == "grid/photo-0.jpg"
        assert row["thumb_preview"] == "preview/photo-0.jpg"

    async def test_second_call_reuses_existing(
        self,
        db_with_photos: tuple[Database, Path],
    ) -> None:
        db, cache = db_with_photos
        first = await ensure_thumbnails_for_photo(db, "photo-1", cache)
        assert first is not None
        mtime1 = first.grid.stat().st_mtime

        # 手动把 mtime 往前拨 100 秒（避免 async 里 time.sleep），用于观测是否被重建
        import os

        os.utime(first.grid, (mtime1 - 100, mtime1 - 100))

        # 二次调用应该复用（mtime 不会被覆盖）
        second = await ensure_thumbnails_for_photo(db, "photo-1", cache)
        assert second is not None
        assert second.grid.stat().st_mtime == first.grid.stat().st_mtime

    async def test_force_rebuilds(
        self,
        db_with_photos: tuple[Database, Path],
    ) -> None:
        db, cache = db_with_photos
        first = await ensure_thumbnails_for_photo(db, "photo-2", cache)
        assert first is not None
        mtime1 = first.grid.stat().st_mtime

        # 手动把 mtime 往前拨 100 秒（避免 async 里 time.sleep），用于观测是否被重建
        import os

        os.utime(first.grid, (mtime1 - 100, mtime1 - 100))

        second = await ensure_thumbnails_for_photo(db, "photo-2", cache, force=True)
        assert second is not None
        # force 后 mtime 应被刷新
        assert second.grid.stat().st_mtime > mtime1 - 100

    async def test_missing_source_returns_none(
        self,
        tmp_path: Path,
    ) -> None:
        db = Database(tmp_path / "missing_src.db")
        await db.connect()
        try:
            await db.conn.execute(
                "INSERT INTO libraries (id, display_name, parent_path, root_path, "
                "created_at, last_opened_at) VALUES ('lib-1', 'X', '/p', '/p/r', "
                "'2026-04-24', '2026-04-24')",
            )
            await db.conn.execute(
                "INSERT INTO photos (id, file_path, file_name, file_size, "
                "file_mtime, created_at, library_id) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    "photo-missing",
                    "/nonexistent/file.jpg",
                    "file.jpg",
                    0,
                    "2026-04-24",
                    "2026-04-24",
                    "lib-1",
                ),
            )
            await db.conn.commit()
            result = await ensure_thumbnails_for_photo(db, "photo-missing", tmp_path / "cache")
            assert result is None
        finally:
            await db.close()


class TestBatchGenerate:
    async def test_library_batch(
        self,
        db_with_photos: tuple[Database, Path],
    ) -> None:
        db, cache = db_with_photos
        report = await generate_library_thumbnails(
            db,
            "lib-1",
            cache,
            concurrency=2,
        )
        assert report["built"] == 3
        assert report["failed"] == 0

        # 第二次运行应全部跳过（因为 photos.thumb_grid 已填）
        report2 = await generate_library_thumbnails(
            db,
            "lib-1",
            cache,
            concurrency=2,
        )
        # 第二轮 SELECT 条件是 thumb_grid IS NULL OR thumb_preview IS NULL
        # 所有 photo 已填 → 返回空列表 → 0 built
        assert report2["built"] == 0

    async def test_library_batch_publishes_thumbnail_events(
        self,
        db_with_photos: tuple[Database, Path],
    ) -> None:
        db, cache = db_with_photos
        queue = subscribe_library_events("lib-1")
        try:
            report = await generate_library_thumbnails(
                db,
                "lib-1",
                cache,
                concurrency=2,
            )
            first_event = await asyncio.wait_for(queue.get(), timeout=1)
            assert report["built"] == 3
            assert first_event["type"] == "thumbnail_batch"
            assert first_event["payload"]["built"]

            final_event = await asyncio.wait_for(queue.get(), timeout=1)
            assert final_event["type"] == "thumbnail_complete"
            assert final_event["payload"]["built"] == 3
        finally:
            unsubscribe_library_events("lib-1", queue)


@pytest.mark.parametrize("shape", [(1, 3000), (3000, 1)])
async def test_extremely_narrow_images_keep_one_pixel(shape, tmp_path):
    source = tmp_path / "thin.jpg"
    Image.new("RGB", shape, color="red").save(source)
    paths = await generate_thumbnails(source, "thin", tmp_path / "cache")
    with Image.open(paths.grid) as grid:
        assert sorted(grid.size) == [1, GRID_LONG_EDGE]


def test_cleanup_visits_each_cache_directory_once_and_preserves_other_photos(tmp_path, monkeypatch):
    from engine.services.thumbnail import delete_thumbnails_for_photos

    for kind in ("grid", "preview"):
        folder = tmp_path / kind
        folder.mkdir()
        for name in ("a.jpg", "b-r1.jpg", "a-r32.jpg", "b-random.jpg", "ab-r2.jpg"):
            (folder / name).write_bytes(b"fixture")
    passes = []
    glob = Path.glob

    def counted_glob(folder, *args, **kwargs):
        passes.append(folder)
        return glob(folder, *args, **kwargs)

    monkeypatch.setattr(Path, "glob", counted_glob)
    assert delete_thumbnails_for_photos(iter(["a", "b"]), tmp_path) == 6
    assert len(passes) <= 2
    for kind in ("grid", "preview"):
        assert {p.name for p in (tmp_path / kind).iterdir()} == {"b-random.jpg", "ab-r2.jpg"}
