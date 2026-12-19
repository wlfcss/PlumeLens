"""Tests for SQLite database layer (schema, pragmas, constraints)."""

from __future__ import annotations

import asyncio
from pathlib import Path

import aiosqlite
import pytest
from engine.core.database import SCHEMA_VERSION, Database


@pytest.fixture
async def db(tmp_path: Path) -> Database:
    """Fresh on-disk database per test (not :memory: so WAL mode is exercised)."""
    db = Database(tmp_path / "test.db")
    await db.connect()
    yield db
    await db.close()


class TestDatabaseInit:
    async def test_connect_creates_file(self, tmp_path: Path) -> None:
        db_path = tmp_path / "init.db"
        assert not db_path.exists()
        db = Database(db_path)
        await db.connect()
        try:
            assert db_path.exists()
        finally:
            await db.close()

    async def test_connect_is_idempotent(self, db: Database) -> None:
        # Second connect() should be a no-op, not open a new connection
        original_conn = db.conn
        await db.connect()
        assert db.conn is original_conn

    async def test_schema_version_recorded(self, db: Database) -> None:
        version = await db.get_schema_version()
        assert version == SCHEMA_VERSION

    async def test_raises_before_connect(self, tmp_path: Path) -> None:
        db = Database(tmp_path / "x.db")
        with pytest.raises(RuntimeError, match="not connected"):
            _ = db.conn

    async def test_close_is_safe_without_connect(self, tmp_path: Path) -> None:
        db = Database(tmp_path / "noop.db")
        await db.close()  # should not raise


class TestSchema:
    async def test_reopen_pre_review_v15_adds_override_exclusions(self, db: Database) -> None:
        async with db.transaction() as conn:
            await conn.execute("DROP TABLE photo_species_override_exclusions")
        await db.close()
        await db.connect()
        assert await db.get_schema_version() == SCHEMA_VERSION
        assert "photo_species_override_exclusions" in await db.list_tables()
        async with db.conn.execute("PRAGMA foreign_key_check") as cur:
            assert not await cur.fetchall()

    async def test_all_expected_tables_created(self, db: Database) -> None:
        tables = await db.list_tables()
        assert set(tables) >= {
            "libraries",
            "photos",
            "analysis_results",
            "photo_decisions",
            "photo_species_overrides",
            "task_queue",
        }

    async def test_pragmas_applied(self, db: Database) -> None:
        async with db.conn.execute("PRAGMA journal_mode;") as cur:
            row = await cur.fetchone()
        assert row is not None
        # SQLite 返回小写字符串 "wal"
        assert str(row[0]).lower() == "wal"

        async with db.conn.execute("PRAGMA foreign_keys;") as cur:
            row = await cur.fetchone()
        assert row is not None
        assert int(row[0]) == 1

        async with db.conn.execute("PRAGMA busy_timeout;") as cur:
            row = await cur.fetchone()
        assert row is not None
        assert int(row[0]) == 5000


class TestReadSnapshot:
    @staticmethod
    async def _read_value(conn: aiosqlite.Connection) -> str:
        async with conn.execute("SELECT value FROM snapshot_test") as cur:
            row = await cur.fetchone()
            assert row is not None
            return str(row["value"])

    @staticmethod
    async def _seed(db: Database) -> None:
        async with db.transaction() as conn:
            await conn.execute("CREATE TABLE snapshot_test(value TEXT NOT NULL)")
            await conn.execute("INSERT INTO snapshot_test VALUES('original')")

    async def test_writer_commits_between_reads_without_changing_snapshot(
        self, db: Database
    ) -> None:
        await self._seed(db)

        async def change() -> None:
            async with db.transaction() as conn:
                await conn.execute("UPDATE snapshot_test SET value='new'")

        async with db.read_snapshot() as reader:
            assert reader is not db.conn
            assert await self._read_value(reader) == "original"
            await asyncio.wait_for(asyncio.create_task(change()), timeout=2)
            async with db.read_snapshot() as nested:
                assert nested is reader
                assert await self._read_value(nested) == "original"

        async with db.read_snapshot() as fresh:
            assert fresh is reader
            assert await self._read_value(fresh) == "new"

    async def test_only_own_write_transaction_is_reused(self, db: Database) -> None:
        await self._seed(db)

        async def read_in_other_task() -> str:
            async with db.read_snapshot() as reader:
                return await self._read_value(reader)

        async with db.transaction() as writer:
            await writer.execute("UPDATE snapshot_test SET value='uncommitted'")
            async with db.read_snapshot() as same_task:
                assert same_task is writer
                assert await self._read_value(same_task) == "uncommitted"
            reader_task = asyncio.create_task(read_in_other_task())
            assert await asyncio.wait_for(reader_task, timeout=2) == "original"

        async with db.read_snapshot() as reader:
            assert await self._read_value(reader) == "uncommitted"

    async def test_readonly_connection_handles_escaped_file_uri(self, tmp_path: Path) -> None:
        db = Database(tmp_path / "图库 #50%" / "photos #2%.db")
        await db.connect()
        try:
            await self._seed(db)
            async with db.read_snapshot() as reader:
                assert await self._read_value(reader) == "original"
                with pytest.raises(aiosqlite.OperationalError, match="readonly"):
                    await reader.execute("UPDATE snapshot_test SET value='corrupted'")
        finally:
            await db.close()

    async def test_cancelled_snapshot_releases_reader_connection(self, db: Database) -> None:
        await self._seed(db)
        entered = asyncio.Event()

        async def cancelled_reader() -> None:
            async with db.read_snapshot() as reader:
                assert await self._read_value(reader) == "original"
                entered.set()
                await asyncio.Future[None]()

        reader = asyncio.create_task(cancelled_reader())
        await asyncio.wait_for(entered.wait(), timeout=2)
        reader.cancel()
        with pytest.raises(asyncio.CancelledError):
            await reader

        async with db.transaction() as writer:
            await writer.execute("UPDATE snapshot_test SET value='new'")
        async with db.read_snapshot() as fresh:
            assert await self._read_value(fresh) == "new"


class TestConstraints:
    """验证关键约束在数据库层真正生效（不靠应用逻辑）。"""

    async def _insert_library(self, db: Database, lib_id: str = "lib-1") -> None:
        await db.conn.execute(
            "INSERT INTO libraries (id, display_name, parent_path, root_path, "
            "created_at, last_opened_at) VALUES (?, ?, ?, ?, ?, ?)",
            (lib_id, "Test", "/parent", f"/root/{lib_id}", "2026-04-24", "2026-04-24"),
        )

    async def _insert_photo(
        self,
        db: Database,
        photo_id: str = "p1",
        lib_id: str = "lib-1",
    ) -> None:
        await db.conn.execute(
            "INSERT INTO photos (id, file_path, file_name, file_size, file_mtime, "
            "created_at, library_id) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                photo_id,
                f"/photos/{photo_id}.jpg",
                f"{photo_id}.jpg",
                1000,
                "2026-04-24",
                "2026-04-24",
                lib_id,
            ),
        )

    async def test_reopen_v15_preserves_and_extends_single_layout_exclusions(
        self, db: Database
    ) -> None:
        async with db.transaction() as conn:
            await self._insert_library(db)
            await self._insert_photo(db)
            await conn.execute(
                "INSERT INTO photo_species_overrides "
                "(photo_id,bird_index,canonical_sci,updated_at) "
                "VALUES ('p1',1,'Ardea alba','2026-04-24')"
            )
            await conn.execute("DROP TABLE photo_species_override_exclusions")
            await conn.execute(
                "CREATE TABLE photo_species_override_exclusions (photo_id TEXT NOT NULL, "
                "bird_index INTEGER NOT NULL, detection_layout TEXT NOT NULL, "
                "PRIMARY KEY (photo_id,bird_index), FOREIGN KEY (photo_id,bird_index) "
                "REFERENCES photo_species_overrides(photo_id,bird_index) ON DELETE CASCADE)"
            )
            await conn.execute("INSERT INTO photo_species_override_exclusions VALUES ('p1',1,'a')")

        await db.close()
        await db.connect()
        assert await db.get_schema_version() == 15
        async with db.transaction() as conn:
            insert = "INSERT INTO photo_species_override_exclusions VALUES ('p1',1,?)"
            await conn.execute(insert, ("b",))
            with pytest.raises(aiosqlite.IntegrityError):
                await conn.execute(insert, ("a",))
            await conn.execute("DELETE FROM photo_species_overrides WHERE photo_id='p1'")
            async with conn.execute("SELECT * FROM photo_species_override_exclusions") as cur:
                assert not await cur.fetchall()

    async def test_partial_unique_active_result(self, db: Database) -> None:
        """uq_analysis_active：每张照片至多一条 is_active=1。"""
        await self._insert_library(db)
        await self._insert_photo(db)

        # 第一条 active 应该成功
        await db.conn.execute(
            "INSERT INTO analysis_results (id, photo_id, pipeline_version, "
            "result_json, created_at, is_active) VALUES (?, ?, ?, ?, ?, ?)",
            ("r1", "p1", "v1-aaa", "{}", "2026-04-24", 1),
        )
        await db.conn.commit()

        # 第二条 active（同一 photo_id，不同 pipeline_version）应该被部分唯一索引阻止
        with pytest.raises(aiosqlite.IntegrityError):
            await db.conn.execute(
                "INSERT INTO analysis_results (id, photo_id, pipeline_version, "
                "result_json, created_at, is_active) VALUES (?, ?, ?, ?, ?, ?)",
                ("r2", "p1", "v1-bbb", "{}", "2026-04-24", 1),
            )
            await db.conn.commit()

    async def test_partial_unique_allows_one_active_one_inactive(
        self,
        db: Database,
    ) -> None:
        """is_active=0 的记录不受部分唯一索引限制（历史版本可保留）。"""
        await self._insert_library(db)
        await self._insert_photo(db)

        # 历史 inactive + 当前 active，都应允许
        await db.conn.execute(
            "INSERT INTO analysis_results (id, photo_id, pipeline_version, "
            "result_json, created_at, is_active) VALUES (?, ?, ?, ?, ?, ?)",
            ("r_old", "p1", "v1-old", "{}", "2026-04-24", 0),
        )
        await db.conn.execute(
            "INSERT INTO analysis_results (id, photo_id, pipeline_version, "
            "result_json, created_at, is_active) VALUES (?, ?, ?, ?, ?, ?)",
            ("r_new", "p1", "v1-new", "{}", "2026-04-24", 1),
        )
        await db.conn.commit()

        async with db.conn.execute(
            "SELECT COUNT(*) FROM analysis_results WHERE photo_id = 'p1'"
        ) as cur:
            row = await cur.fetchone()
        assert row is not None
        assert row[0] == 2

    async def test_photo_path_unique(self, db: Database) -> None:
        await self._insert_library(db)
        await self._insert_photo(db, photo_id="p1")
        await db.conn.commit()

        # 同 file_path 不同 id → UNIQUE 约束应拒绝
        with pytest.raises(aiosqlite.IntegrityError):
            await db.conn.execute(
                "INSERT INTO photos (id, file_path, file_name, file_size, "
                "file_mtime, created_at, library_id) VALUES (?, ?, ?, ?, ?, ?, ?)",
                ("p2", "/photos/p1.jpg", "p1.jpg", 2000, "2026-04-25", "2026-04-25", "lib-1"),
            )
            await db.conn.commit()

    async def test_foreign_key_enforced(self, db: Database) -> None:
        # 插入引用不存在 library_id 的 photo，应被 FK 拒绝
        with pytest.raises(aiosqlite.IntegrityError):
            await db.conn.execute(
                "INSERT INTO photos (id, file_path, file_name, file_size, "
                "file_mtime, created_at, library_id) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    "p_orphan",
                    "/x/y.jpg",
                    "y.jpg",
                    100,
                    "2026-04-24",
                    "2026-04-24",
                    "nonexistent-library",
                ),
            )
            await db.conn.commit()

    async def test_cascade_delete_removes_photos_and_results(
        self,
        db: Database,
    ) -> None:
        await self._insert_library(db)
        await self._insert_photo(db, photo_id="p1")
        await db.conn.execute(
            "INSERT INTO analysis_results (id, photo_id, pipeline_version, "
            "result_json, created_at, is_active) VALUES (?, ?, ?, ?, ?, ?)",
            ("r1", "p1", "v1-x", "{}", "2026-04-24", 1),
        )
        await db.conn.commit()

        # 删除 library 应级联删除 photo 和 analysis_results
        await db.conn.execute("DELETE FROM libraries WHERE id = 'lib-1'")
        await db.conn.commit()

        async with db.conn.execute("SELECT COUNT(*) FROM photos") as cur:
            row = await cur.fetchone()
        assert row is not None
        assert row[0] == 0
        async with db.conn.execute(
            "SELECT COUNT(*) FROM analysis_results",
        ) as cur:
            row = await cur.fetchone()
        assert row is not None
        assert row[0] == 0


class TestMigration:
    """覆盖老库升级路径 — 防止类似 v7→v8 添加 province 索引时引用不存在列的崩溃回归。

    测试策略:手工建一个 vN 的库(只有 vN 时期的列),再用 Database.connect() 让它
    走真实的 _migrate_from 路径升到当前版本,验证不抛 + 列已加 + 索引可建。
    """

    async def _create_v6_photos_table(self, conn: aiosqlite.Connection) -> None:
        """v6 时期的 photos 表 schema(没有 v7 companion_*, 没有 v8 country/province/...)。"""
        await conn.execute(
            """
            CREATE TABLE photos (
                id TEXT PRIMARY KEY,
                file_path TEXT NOT NULL UNIQUE,
                file_name TEXT NOT NULL,
                file_size INTEGER NOT NULL,
                file_mtime TEXT NOT NULL,
                file_hash TEXT,
                format TEXT,
                width INTEGER,
                height INTEGER,
                exif_json TEXT,
                thumb_grid TEXT,
                thumb_preview TEXT,
                scene_id INTEGER,
                created_at TEXT NOT NULL,
                library_id TEXT NOT NULL
            )
            """,
        )
        await conn.commit()

    async def test_upgrade_from_v7_does_not_crash_on_province_index(
        self,
        tmp_path: Path,
    ) -> None:
        """v7 → v8 升级:添加 country/province/city/district/place 列 + ix_photos_province
        index。回归测试 v0.4.0 dist 时漏掉的 'no such column: province' 崩溃 —
        过去的 _SCHEMA_STATEMENTS 把 CREATE INDEX ix_photos_province 放在 ALTER TABLE
        ADD COLUMN province 之前执行 → 老库的 photos 表还没有 province 列,index 报错。"""
        db_path = tmp_path / "v7.db"
        # 1) 手工搭一个 v7 老库 — 关键缺 country/province/city/district/place 列
        async with aiosqlite.connect(str(db_path)) as conn:
            await self._create_v6_photos_table(conn)
            # 模拟 v7 末尾 ALTER:加 companion_*
            for col, ctype in (
                ("companion_path", "TEXT"),
                ("companion_format", "TEXT"),
                ("companion_size", "INTEGER"),
            ):
                await conn.execute(f"ALTER TABLE photos ADD COLUMN {col} {ctype}")
            await conn.execute("PRAGMA user_version = 7")
            await conn.commit()

        # 2) 用 Database 走真实 migration — 这里之前会崩
        db = Database(db_path)
        await db.connect()
        try:
            assert await db.get_schema_version() == SCHEMA_VERSION

            # 验证 v8 列被加上
            async with db.conn.execute("PRAGMA table_info(photos)") as cur:
                cols = {row[1] for row in await cur.fetchall()}
            for required in ("country", "province", "city", "district", "place"):
                assert required in cols, f"v8 column {required} missing after migration"

            # 验证索引被建上
            async with db.conn.execute(
                "SELECT name FROM sqlite_master WHERE type='index' AND tbl_name='photos'"
            ) as cur:
                indexes = {str(r[0]) for r in await cur.fetchall()}
            assert "ix_photos_province" in indexes
            assert "ix_photos_library_geo_city" in indexes
            assert "ix_photos_library_geo_place" in indexes
            assert "ix_photos_library_mtime" in indexes
        finally:
            await db.close()

    async def test_upgrade_from_v6_full_chain(self, tmp_path: Path) -> None:
        """v6 → v7 → v8 链式升级 — 跑全 migration 路径,验证最终 schema 正确。"""
        db_path = tmp_path / "v6.db"
        async with aiosqlite.connect(str(db_path)) as conn:
            await self._create_v6_photos_table(conn)
            # 还需建 photo_species_overrides(v6 加了 bbox)
            await conn.execute(
                """
                CREATE TABLE photo_species_overrides (
                    photo_id TEXT NOT NULL,
                    bird_index INTEGER NOT NULL DEFAULT 0,
                    canonical_sci TEXT NOT NULL,
                    canonical_zh TEXT,
                    canonical_en TEXT,
                    bbox_x1 REAL,
                    bbox_y1 REAL,
                    bbox_x2 REAL,
                    bbox_y2 REAL,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (photo_id, bird_index)
                )
                """,
            )
            await conn.execute("PRAGMA user_version = 6")
            await conn.commit()

        db = Database(db_path)
        await db.connect()
        try:
            assert await db.get_schema_version() == SCHEMA_VERSION
            async with db.conn.execute("PRAGMA table_info(photos)") as cur:
                cols = {row[1] for row in await cur.fetchall()}
            # v7 列 + v8 列都应到位
            for required in (
                "companion_path",
                "companion_format",
                "companion_size",
                "country",
                "province",
                "city",
                "district",
                "place",
            ):
                assert required in cols, f"column {required} missing after full migration"
        finally:
            await db.close()

    async def test_v10_fixes_lanius_giganteu_typo(self, tmp_path: Path) -> None:
        """v10 migration 把老 override 记录里的 'Lanius giganteu' 改写成 'Lanius giganteus'。

        老用户在 v9 之前如果对青藏楔尾伯劳做过手动修正,记录里 sci 是错的,
        canonical 表已修正后这条 override 就匹配不到任何当前 detection。
        migration 上线时要把它原地升级。
        """
        import aiosqlite

        db_path = tmp_path / "v9_typo.db"

        # 模拟 v9 库:老 override 行用错拼写
        async with aiosqlite.connect(str(db_path)) as conn:
            await conn.execute(
                "CREATE TABLE photo_species_overrides ("
                "photo_id TEXT, bird_index INTEGER, "
                "canonical_sci TEXT, canonical_zh TEXT, canonical_en TEXT, "
                "bbox_x1 REAL, bbox_y1 REAL, bbox_x2 REAL, bbox_y2 REAL, "
                "updated_at TEXT NOT NULL, PRIMARY KEY (photo_id, bird_index))"
            )
            await conn.execute(
                "INSERT INTO photo_species_overrides "
                "(photo_id, bird_index, canonical_sci, updated_at) "
                "VALUES ('p1', 0, 'Lanius giganteu', '2026-01-01T00:00:00')"
            )
            await conn.execute(
                "INSERT INTO photo_species_overrides "
                "(photo_id, bird_index, canonical_sci, updated_at) "
                "VALUES ('p2', 0, 'Cyanistes caeruleus', '2026-01-01T00:00:00')"
            )
            await conn.execute("PRAGMA user_version = 9")
            await conn.commit()

        db = Database(db_path)
        await db.connect()
        try:
            assert await db.get_schema_version() == SCHEMA_VERSION
            async with db.conn.execute(
                "SELECT photo_id, canonical_sci FROM photo_species_overrides ORDER BY photo_id"
            ) as cur:
                rows = await cur.fetchall()
            sci_by_photo = {row["photo_id"]: row["canonical_sci"] for row in rows}
            assert sci_by_photo["p1"] == "Lanius giganteus", "v10 应把 typo 升级"
            assert sci_by_photo["p2"] == "Cyanistes caeruleus", "其它 sci 不应被动"
        finally:
            await db.close()

    async def test_idempotent_reconnect(self, tmp_path: Path) -> None:
        """同一库连两次不应炸 — _migrate_from 的 ALTER TABLE 必须靠 'duplicate column'
        suppressor 兜底。这是基础不变量,任何版本都成立。"""
        db_path = tmp_path / "twice.db"
        db1 = Database(db_path)
        await db1.connect()
        await db1.close()
        # 第二次:库已 v8,不应再尝试 ALTER(或 ALTER 应被静默吞)
        db2 = Database(db_path)
        await db2.connect()
        try:
            assert await db2.get_schema_version() == SCHEMA_VERSION
        finally:
            await db2.close()


async def test_v10_migration_collapses_duplicate_active_tasks_and_keeps_history(tmp_path: Path):
    from engine.core.database import _SCHEMA_STATEMENTS

    path = tmp_path / "v10.db"
    async with aiosqlite.connect(path) as conn:
        for statement in _SCHEMA_STATEMENTS:
            await conn.execute(statement)
        await conn.execute(
            "INSERT INTO libraries(id,display_name,parent_path,root_path,"
            "created_at,last_opened_at) "
            "VALUES('L','L','/p','/p/r','2026','2026')"
        )
        await conn.execute(
            "INSERT INTO photos(id,file_path,file_name,file_size,file_mtime,file_hash,created_at,"
            "library_id) VALUES('P','/p/a.jpg','a.jpg',1,'2026','abc','2026','L')"
        )
        for task_id in ("first", "second"):
            await conn.execute(
                "INSERT INTO task_queue(id,photo_id,library_id,status,created_at) "
                "VALUES(?,'P','L','pending','2026')",
                (task_id,),
            )
        await conn.execute("PRAGMA user_version=10")
        await conn.commit()
    db = Database(path)
    await db.connect()
    try:
        async with db.conn.execute("SELECT id,status FROM task_queue ORDER BY rowid") as cur:
            assert [tuple(row) for row in await cur.fetchall()] == [
                ("first", "pending"),
                ("second", "cancelled"),
            ]
        assert "analysis_input_history" in await db.list_tables()
        async with db.conn.execute("PRAGMA index_list(task_queue)") as cur:
            assert "uq_queue_active_photo" in {row[1] for row in await cur.fetchall()}
    finally:
        await db.close()


async def test_newer_database_is_not_silently_downgraded(tmp_path: Path):
    path = tmp_path / "future.db"
    async with aiosqlite.connect(path) as conn:
        await conn.execute(f"PRAGMA user_version={SCHEMA_VERSION + 1}")
    db = Database(path)
    try:
        with pytest.raises(RuntimeError, match="newer"):
            await db.connect()
    finally:
        await db.close()
    async with aiosqlite.connect(path) as conn:
        async with conn.execute("PRAGMA user_version") as cur:
            assert (await cur.fetchone())[0] == SCHEMA_VERSION + 1
        async with conn.execute("SELECT COUNT(*) FROM sqlite_master") as cur:
            assert (await cur.fetchone())[0] == 0
