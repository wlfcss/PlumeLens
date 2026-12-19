"""SQLite database connection management (WAL mode, aiosqlite)."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncGenerator
from pathlib import Path

import aiosqlite
import structlog

logger = structlog.stdlib.get_logger()

SCHEMA_VERSION = 15
_READ_POOL_SIZE = 4

# A hidden label can compete for a cleared slot in more than one detection layout.
_CREATE_OVERRIDE_EXCLUSIONS = """
    CREATE TABLE IF NOT EXISTS photo_species_override_exclusions (
        photo_id TEXT NOT NULL,
        bird_index INTEGER NOT NULL,
        detection_layout TEXT NOT NULL,
        PRIMARY KEY (photo_id, bird_index, detection_layout),
        FOREIGN KEY (photo_id, bird_index)
            REFERENCES photo_species_overrides(photo_id, bird_index) ON DELETE CASCADE
    );
"""

# SQL 放在模块常量里便于审阅与测试
_SCHEMA_STATEMENTS: tuple[str, ...] = (
    # --- libraries：用户导入的文件夹（选片工作区的根单位） ---
    """
    CREATE TABLE IF NOT EXISTS libraries (
        id TEXT PRIMARY KEY,
        display_name TEXT NOT NULL,
        parent_path TEXT NOT NULL,
        root_path TEXT NOT NULL UNIQUE,
        status TEXT NOT NULL DEFAULT 'idle',
        recursive INTEGER NOT NULL DEFAULT 1,
        created_at TEXT NOT NULL,
        last_opened_at TEXT NOT NULL,
        last_scanned_at TEXT,
        last_analyzed_at TEXT
    );
    """,
    "CREATE INDEX IF NOT EXISTS ix_libraries_status ON libraries(status);",
    """
    CREATE INDEX IF NOT EXISTS ix_libraries_last_opened
        ON libraries(last_opened_at DESC);
    """,
    # --- photos：扫描入库的照片元数据 ---
    """
    CREATE TABLE IF NOT EXISTS photos (
        id TEXT PRIMARY KEY,
        file_path TEXT NOT NULL UNIQUE,
        file_name TEXT NOT NULL,
        file_size INTEGER NOT NULL,
        file_mtime TEXT NOT NULL,
        file_hash TEXT,                  -- 后台补强（SHA-256 全量哈希）
        format TEXT,
        width INTEGER,
        height INTEGER,
        exif_json TEXT,
        thumb_grid TEXT,
        thumb_preview TEXT,
        scene_id INTEGER,                -- 场景分组 id（同 library 内部，从 0 起）
        -- v7：JPG/RAW 同名 pair 的同伴文件信息(主 entry 走 file_path,companion 不入
        -- photos 单独 entry,只在主 entry 里记。导出 RAW / UI 显示 +RAW 标签用)。
        -- pair 检测规则: 同目录 + 同 stem + 一个 IMAGE_EXTENSIONS + 一个 RAW_EXTENSIONS。
        -- 主 entry 优先 IMAGE(JPG 等,跑管线快);仅有 RAW 时主就是 RAW,companion=NULL。
        companion_path TEXT,             -- 同伴文件绝对路径,无 pair 时 NULL
        companion_format TEXT,           -- 同伴文件大写格式名(CR3/NEF/ARW/JPG...)
        companion_size INTEGER,          -- 同伴文件字节数(UI 显示+导出确认)
        -- v8: GPS reverse geocoding 持久化(羽迹三级地图聚合用)。photos 表里
        -- 这 5 列是从 exif.GPSInfo 解析后调 reverse_geocoding 填的;无 GPS 时全 NULL。
        -- lifespan 启动期 backfill_locations 后台扫一遍补全。
        country TEXT,                    -- "中国" / "United States" / ...
        province TEXT,                   -- "江苏省" / "California"  (admin1)
        city TEXT,                       -- "苏州市" / "San Francisco" (admin2)
        district TEXT,                   -- "姑苏区" / "Mission" (admin3 / 市辖区)
        place TEXT,                      -- POI 名称: "太湖湿地公园" / 街道地址 / 完整 display_name
        created_at TEXT NOT NULL,
        library_id TEXT NOT NULL,
        FOREIGN KEY (library_id) REFERENCES libraries(id) ON DELETE CASCADE
    );
    """,
    "CREATE INDEX IF NOT EXISTS ix_photos_library ON photos(library_id, created_at);",
    "CREATE INDEX IF NOT EXISTS ix_photos_hash ON photos(file_hash);",
    # 注意：ix_photos_province (province 索引) 只能在 v8 migration 里建,
    # 不能放进 _SCHEMA_STATEMENTS — v7→v8 升级路径上 ALTER TABLE ADD COLUMN
    # province 还没跑,这里 CREATE INDEX 会报 "no such column: province"。
    # --- analysis_results：每张照片的分析结果（按 pipeline_version 区分） ---
    """
    CREATE TABLE IF NOT EXISTS analysis_results (
        id TEXT PRIMARY KEY,
        photo_id TEXT NOT NULL,
        pipeline_version TEXT NOT NULL,
        result_json TEXT NOT NULL,
        quality_score REAL,
        grade TEXT,
        bird_count INTEGER NOT NULL DEFAULT 0,
        species TEXT,
        created_at TEXT NOT NULL,
        is_active INTEGER NOT NULL DEFAULT 1,
        FOREIGN KEY (photo_id) REFERENCES photos(id) ON DELETE CASCADE,
        UNIQUE(photo_id, pipeline_version)
    );
    """,
    # 部分唯一索引：保证每张照片至多一条 active（数据库层约束，不依赖应用逻辑）
    """
    CREATE UNIQUE INDEX IF NOT EXISTS uq_analysis_active
        ON analysis_results(photo_id)
        WHERE is_active = 1;
    """,
    """
    CREATE INDEX IF NOT EXISTS ix_analysis_quality
        ON analysis_results(quality_score DESC);
    """,
    "CREATE INDEX IF NOT EXISTS ix_analysis_grade ON analysis_results(grade);",
    # --- task_queue：批量分析任务队列（状态机持久化） ---
    """
    CREATE TABLE IF NOT EXISTS task_queue (
        id TEXT PRIMARY KEY,
        photo_id TEXT NOT NULL,
        library_id TEXT NOT NULL,
        status TEXT NOT NULL,
        priority INTEGER NOT NULL DEFAULT 0,
        attempts INTEGER NOT NULL DEFAULT 0,
        error_message TEXT,
        created_at TEXT NOT NULL,
        started_at TEXT,
        completed_at TEXT,
        FOREIGN KEY (photo_id) REFERENCES photos(id) ON DELETE CASCADE,
        FOREIGN KEY (library_id) REFERENCES libraries(id) ON DELETE CASCADE
    );
    """,
    """
    CREATE INDEX IF NOT EXISTS ix_queue_status_priority
        ON task_queue(status, priority, created_at);
    """,
    """
    CREATE INDEX IF NOT EXISTS ix_queue_library_status
        ON task_queue(library_id, status);
    """,
    # --- photo_decisions：用户对每张照片的人工评级覆盖 ---
    # 只保存人工覆盖值；无行表示使用系统自动 grade。
    """
    CREATE TABLE IF NOT EXISTS photo_decisions (
        photo_id TEXT PRIMARY KEY,
        decision TEXT NOT NULL,  -- select / usable / record / reject
        updated_at TEXT NOT NULL,
        FOREIGN KEY (photo_id) REFERENCES photos(id) ON DELETE CASCADE
    );
    """,
    "CREATE INDEX IF NOT EXISTS ix_decisions_decision ON photo_decisions(decision);",
    # --- photo_species_overrides：用户对每张照片中每只鸟的人工鸟种覆盖 ---
    # 主键 (photo_id, bird_index) — bird_index 是写入时 detections 数组的位置。
    # 但 bird_index 不是稳定 ID（pipeline_version bump / IoU dedup 后 detections
    # 数组重排会让旧 bird_index 错配）。read-time 优先用 bbox_x1/y1/x2/y2 与新
    # detections 做 IoU 匹配（>= IoU 阈值才认为是同一只鸟），bird_index 仅作为
    # 老数据 fallback。bbox 字段在 v6 schema 加入，老数据为 NULL。
    """
    CREATE TABLE IF NOT EXISTS photo_species_overrides (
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
        PRIMARY KEY (photo_id, bird_index),
        FOREIGN KEY (photo_id) REFERENCES photos(id) ON DELETE CASCADE
    );
    """,
    """
    CREATE INDEX IF NOT EXISTS ix_species_overrides_photo
        ON photo_species_overrides(photo_id);
    """,
    _CREATE_OVERRIDE_EXCLUSIONS,
)


class Database:
    """Async SQLite wrapper with WAL mode and schema lifecycle.

    SQLite has one write connection and one bounded read-snapshot connection.
    WAL lets the snapshot reader and writer proceed concurrently.

    Usage (typically from FastAPI lifespan):
        db = Database(path)
        await db.connect()
        app.state.db = db
        ...
        await db.close()

    Services access the underlying aiosqlite connection via `.conn`:
        async with db.conn.execute("SELECT ...") as cur:
            ...
    """

    def __init__(self, db_path: Path) -> None:
        self._path = db_path
        self._conn: aiosqlite.Connection | None = None
        self._read_pool: list[aiosqlite.Connection] = []
        self._read_queue: asyncio.LifoQueue[aiosqlite.Connection] | None = None
        self._write_lock = asyncio.Lock()
        # Serializes export registration with deletion, never the photo copies.
        self.export_registration_lock = asyncio.Lock()
        self._transaction_owner: asyncio.Task[object] | None = None
        self._read_owners: dict[asyncio.Task[object], aiosqlite.Connection] = {}
        self._savepoint_counter = 0

    @contextlib.asynccontextmanager
    async def transaction(self) -> AsyncGenerator[aiosqlite.Connection, None]:
        """Own a short write transaction; nested calls in the same task use savepoints.

        Every production writer participates in this API. Do not call commit or
        rollback inside the scope, or await image/model/network work here. Task
        identity (rather than a ContextVar) prevents child tasks inheriting the
        parent's ownership and accidentally committing each other's writes.
        """
        task = asyncio.current_task()
        if task is None:
            raise RuntimeError("A database transaction requires an asyncio task")
        conn = self.conn
        if self._transaction_owner is task:
            self._savepoint_counter += 1
            savepoint = f"nested_{self._savepoint_counter}"
            await conn.execute(f"SAVEPOINT {savepoint}")
            try:
                yield conn
            except BaseException:
                await conn.execute(f"ROLLBACK TO SAVEPOINT {savepoint}")
                await conn.execute(f"RELEASE SAVEPOINT {savepoint}")
                raise
            else:
                await conn.execute(f"RELEASE SAVEPOINT {savepoint}")
            return

        async with self._write_lock:
            self._transaction_owner = task
            try:
                await conn.execute("BEGIN IMMEDIATE")
                yield conn
                await conn.commit()
            except BaseException:
                await conn.rollback()
                raise
            finally:
                self._transaction_owner = None

    @contextlib.asynccontextmanager
    async def read_snapshot(self) -> AsyncGenerator[aiosqlite.Connection, None]:
        """Read across queries without joining another task's write transaction."""
        task = asyncio.current_task()
        if task is None:
            raise RuntimeError("A database snapshot requires an asyncio task")

        # Export and similar operations must keep all reads in their own
        # transaction, including that transaction's uncommitted writes.
        if self._transaction_owner is task:
            yield self.conn
            return
        if str(self._path) == ":memory:":
            async with self.transaction() as conn:
                yield conn
            return

        existing = self._read_owners.get(task)
        if existing is not None:
            yield existing
            return

        if self._read_queue is None:
            raise RuntimeError("Database not connected; call connect() first")

        reader = await self._read_queue.get()
        self._read_owners[task] = reader
        try:
            # Deferred BEGIN pins the WAL snapshot on the first SELECT.
            await reader.execute("BEGIN")
            yield reader
        finally:
            try:
                await reader.rollback()
            finally:
                self._read_owners.pop(task, None)
                self._read_queue.put_nowait(reader)

    @property
    def path(self) -> Path:
        return self._path

    @property
    def conn(self) -> aiosqlite.Connection:
        if self._conn is None:
            msg = "Database not connected; call connect() first"
            raise RuntimeError(msg)
        return self._conn

    async def connect(self) -> None:
        """Open SQLite connections, configure PRAGMAs, ensure schema.

        Safe to call multiple times — subsequent calls are no-ops if connected.
        """
        if self._conn is not None:
            return

        # 保证父目录存在（首次启动时 ~/.plumelens/ 可能刚创建）
        self._path.parent.mkdir(parents=True, exist_ok=True)
        await logger.ainfo("Opening database", path=str(self._path))

        conn = await aiosqlite.connect(str(self._path))
        conn.row_factory = aiosqlite.Row
        self._conn = conn

        try:
            await self._configure_pragmas()
            await self._ensure_schema()
            if str(self._path) != ":memory:":
                uri = self._path.resolve().as_uri()
                if not uri.startswith("file:///"):
                    # SQLite's default URI handler expects an empty authority.
                    # Keep the initial // of a Windows UNC path in the path itself.
                    uri = "file:////" + uri.removeprefix("file://")
                queue: asyncio.LifoQueue[aiosqlite.Connection] = asyncio.LifoQueue(
                    maxsize=_READ_POOL_SIZE
                )
                for _ in range(_READ_POOL_SIZE):
                    reader = await aiosqlite.connect(f"{uri}?mode=ro", timeout=5, uri=True)
                    reader.row_factory = aiosqlite.Row
                    await reader.execute("PRAGMA query_only = ON;")
                    await reader.execute("PRAGMA busy_timeout = 5000;")
                    await reader.execute("PRAGMA temp_store = MEMORY;")
                    await reader.execute("PRAGMA cache_size = -16000;")
                    self._read_pool.append(reader)
                    queue.put_nowait(reader)
                self._read_queue = queue
        except BaseException:
            await self.close()
            raise

    async def _configure_pragmas(self) -> None:
        assert self._conn is not None
        # WAL：允许读写并发；崩溃恢复更强
        await self._conn.execute("PRAGMA journal_mode = WAL;")
        # 写超时 5 秒（在 busy 时自动重试）
        await self._conn.execute("PRAGMA busy_timeout = 5000;")
        # 外键约束打开（默认关闭，容易踩坑）
        await self._conn.execute("PRAGMA foreign_keys = ON;")
        # WAL 配合 NORMAL 同步模式，性能显著优于 FULL 且安全性足够
        await self._conn.execute("PRAGMA synchronous = NORMAL;")
        # 临时表使用内存
        await self._conn.execute("PRAGMA temp_store = MEMORY;")
        # 64 MB 页缓存 + 256 MB mmap 加速大库扫描与聚合
        await self._conn.execute("PRAGMA cache_size = -64000;")
        with contextlib.suppress(Exception):
            await self._conn.execute("PRAGMA mmap_size = 268435456;")
        await self._conn.commit()

    async def _ensure_schema(self) -> None:
        assert self._conn is not None
        async with self.transaction():
            # 记录之前的 user_version（迁移用）
            async with self._conn.execute("PRAGMA user_version;") as cur:
                row = await cur.fetchone()
            prior_version = int(row[0]) if row else 0
            if prior_version > SCHEMA_VERSION:
                raise RuntimeError(
                    f"Database schema {prior_version} is newer than supported schema "
                    f"{SCHEMA_VERSION}. Open this library with an updated app."
                )

            for stmt in _SCHEMA_STATEMENTS:
                await self._conn.execute(stmt)

            await self._migrate_from(prior_version)

            # 记录 schema 版本
            await self._conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION};")

    async def _migrate_from(self, prior_version: int) -> None:
        """对老库做增量列添加（CREATE TABLE IF NOT EXISTS 不会改已存在的表结构）。"""
        assert self._conn is not None
        if prior_version < 3:
            # v3：photos 加 scene_id（之前 v1/v2 表没这列）
            try:
                await self._conn.execute(
                    "ALTER TABLE photos ADD COLUMN scene_id INTEGER",
                )
                await logger.ainfo(
                    "DB migrated",
                    from_version=prior_version,
                    added="photos.scene_id",
                )
            except Exception as e:
                # 如果列已存在（重复迁移），SQLite 会抛 OperationalError；忽略
                if "duplicate column" not in str(e).lower():
                    raise
        if prior_version < 4:
            # v4：人工筛选从 selected/maybe/rejected/unreviewed 迁移到
            # 与系统 grade 同一套 select/usable/record/reject。unreviewed 代表无人工覆盖，
            # 直接删行；maybe 无一一对应档位，按保守口径归入 record。
            await self._conn.execute(
                "UPDATE photo_decisions SET decision = 'select' WHERE decision = 'selected'",
            )
            await self._conn.execute(
                "UPDATE photo_decisions SET decision = 'record' WHERE decision = 'maybe'",
            )
            await self._conn.execute(
                "UPDATE photo_decisions SET decision = 'reject' WHERE decision = 'rejected'",
            )
            await self._conn.execute(
                "DELETE FROM photo_decisions WHERE decision = 'unreviewed'",
            )
            await logger.ainfo(
                "DB migrated",
                from_version=prior_version,
                changed="photo_decisions.grade_values",
            )
        if prior_version < 6:
            # v6：photo_species_overrides 加 bbox 字段 — 不再用 bird_index 这种
            # 不稳定下标作为主匹配（IoU dedup / pipeline_version bump 让数组
            # 重排，旧 bird_index 会错配）。新数据写入时记 bbox，read-time 用
            # IoU 匹配新 detections；老数据 bbox=NULL，仍 fallback 到 bird_index。
            for col in ("bbox_x1", "bbox_y1", "bbox_x2", "bbox_y2"):
                try:
                    await self._conn.execute(
                        f"ALTER TABLE photo_species_overrides ADD COLUMN {col} REAL",
                    )
                except Exception as e:
                    if "duplicate column" not in str(e).lower():
                        raise
            await logger.ainfo(
                "DB migrated",
                from_version=prior_version,
                added="photo_species_overrides.bbox_*",
            )
        if prior_version < 7:
            # v7：photos 加 companion_path/format/size 三列。JPG/RAW 同名 pair 主
            # entry(优先 IMAGE,无 IMAGE 才 RAW)记 companion 同伴文件信息,RAW 同伴
            # 不入 photos 单独 entry — 避免一对照片被分析两次/各打一次决策。
            # 老数据列默认 NULL → 启动期 backfill_companion(scanner) 扫一次填充,
            # 之后 scan_library 每次都维护。
            for col, ctype in (
                ("companion_path", "TEXT"),
                ("companion_format", "TEXT"),
                ("companion_size", "INTEGER"),
            ):
                try:
                    await self._conn.execute(
                        f"ALTER TABLE photos ADD COLUMN {col} {ctype}",
                    )
                except Exception as e:
                    if "duplicate column" not in str(e).lower():
                        raise
            await logger.ainfo(
                "DB migrated",
                from_version=prior_version,
                added="photos.companion_*",
            )
        if prior_version < 8:
            # v8：photos 加 country/province/city/district/place 五列(reverse
            # geocoding 持久化)。羽迹页面三级地图聚合用 province / city,
            # 三级 marker 弹卡用 place。lifespan 启动期 backfill 后台填充。
            for col in ("country", "province", "city", "district", "place"):
                try:
                    await self._conn.execute(
                        f"ALTER TABLE photos ADD COLUMN {col} TEXT",
                    )
                except Exception as e:
                    if "duplicate column" not in str(e).lower():
                        raise
            # 索引 province 加快"羽迹按省聚合"查询
            with contextlib.suppress(Exception):
                await self._conn.execute(
                    "CREATE INDEX IF NOT EXISTS ix_photos_province "
                    "ON photos(library_id, province) WHERE province IS NOT NULL",
                )
            await logger.ainfo(
                "DB migrated",
                from_version=prior_version,
                added="photos.{country,province,city,district,place}",
            )
        if prior_version < 9:
            # v9：补性能索引。这里只建不改数据，覆盖:
            # - library_detail / export 按库 + 拍摄时间顺序读取 photos
            # - queue.pick_next 按库领取 pending task
            # - archive geo 按省/市/place 查询
            performance_indexes = (
                "CREATE INDEX IF NOT EXISTS ix_photos_library_mtime "
                "ON photos(library_id, file_mtime)",
                "CREATE INDEX IF NOT EXISTS ix_queue_library_pick "
                "ON task_queue(library_id, status, priority DESC, created_at ASC)",
                "CREATE INDEX IF NOT EXISTS ix_photos_library_geo_city "
                "ON photos(library_id, province, city) "
                "WHERE province IS NOT NULL AND city IS NOT NULL",
                "CREATE INDEX IF NOT EXISTS ix_photos_library_geo_place "
                "ON photos(library_id, province, city, place) "
                "WHERE province IS NOT NULL AND city IS NOT NULL",
            )
            for stmt in performance_indexes:
                with contextlib.suppress(Exception):
                    await self._conn.execute(stmt)
            await logger.ainfo(
                "DB migrated",
                from_version=prior_version,
                added="performance_indexes_v9",
            )
        if prior_version < 10:
            # v10:修正学名拼写 — canonical_extended.parquet 历史版本误把 v4
            # extra 物种 "Lanius giganteus"(IOC/BirdLife/Przevalski 1887 标准)
            # 拼成 "Lanius giganteu"(少 's')。canonical 表已修正,这里同步修
            # 用户手动鸟种修正记录里的 sci 字段,避免老 override 与新 sci 不匹配。
            await self._conn.execute(
                "UPDATE photo_species_overrides SET canonical_sci = ? WHERE canonical_sci = ?",
                ("Lanius giganteus", "Lanius giganteu"),
            )
            await logger.ainfo(
                "DB migrated",
                from_version=prior_version,
                changed="photo_species_overrides.canonical_sci typo fix",
            )
        if prior_version < 11:
            for table, columns in (
                (
                    "photos",
                    (("input_revision", "INTEGER NOT NULL DEFAULT 0"), ("companion_mtime", "TEXT")),
                ),
                (
                    "analysis_results",
                    (
                        ("input_revision", "INTEGER NOT NULL DEFAULT 0"),
                        ("input_hash", "TEXT"),
                        ("source_path", "TEXT"),
                        ("source_hash", "TEXT"),
                        ("source_fingerprint", "TEXT"),
                    ),
                ),
                (
                    "task_queue",
                    (("input_revision", "INTEGER NOT NULL DEFAULT 0"), ("run_id", "TEXT")),
                ),
                ("photo_species_overrides", (("input_revision", "INTEGER NOT NULL DEFAULT 0"),)),
            ):
                for column, definition in columns:
                    await self._conn.execute(
                        f"ALTER TABLE {table} ADD COLUMN {column} {definition}"
                    )
            await self._conn.execute(
                "CREATE TABLE analysis_runs ("
                "id TEXT PRIMARY KEY, library_id TEXT NOT NULL, "
                "desired_state TEXT NOT NULL DEFAULT 'running', pipeline_version TEXT, "
                "force_rerun INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL, "
                "FOREIGN KEY (library_id) REFERENCES libraries(id) ON DELETE CASCADE)"
            )
            await self._conn.execute(
                "CREATE INDEX ix_analysis_runs_library ON analysis_runs(library_id, created_at)"
            )
            # A previous application could enqueue duplicates concurrently. Keep
            # the earliest claim and retain the other rows as cancelled history.
            await self._conn.execute(
                "UPDATE task_queue SET status='cancelled' "
                "WHERE status IN ('pending','processing','paused') AND rowid NOT IN ("
                "SELECT MIN(rowid) FROM task_queue WHERE status IN "
                "('pending','processing','paused') "
                "GROUP BY photo_id)"
            )
            await self._conn.execute(
                "CREATE UNIQUE INDEX uq_queue_active_photo ON task_queue(photo_id) "
                "WHERE status IN ('pending','processing','paused')"
            )
            await self._conn.execute("CREATE INDEX ix_queue_photo ON task_queue(photo_id)")
            # Legacy results have no recorded input hash; attach the known
            # original identity. Future scans invalidate them on revision change.
            await self._conn.execute(
                "UPDATE analysis_results SET input_hash=("
                "SELECT file_hash FROM photos WHERE id=analysis_results.photo_id)"
            )
        if prior_version < 12:
            await self._conn.execute(
                "CREATE TABLE analysis_input_history ("
                "id TEXT PRIMARY KEY, photo_id TEXT NOT NULL, pipeline_version TEXT NOT NULL, "
                "input_revision INTEGER NOT NULL, input_hash TEXT, source_hash TEXT, "
                "result_json TEXT NOT NULL, snapshot_json TEXT NOT NULL, "
                "archived_at TEXT NOT NULL, "
                "FOREIGN KEY(photo_id) REFERENCES photos(id) ON DELETE CASCADE, "
                "UNIQUE(photo_id,pipeline_version,input_revision,source_hash))"
            )
        if prior_version < 13:
            await self._conn.execute(
                "ALTER TABLE photos ADD COLUMN input_needs_scan INTEGER NOT NULL DEFAULT 0"
            )
        if prior_version < 14:
            # v14：补齐跨库地理聚合、单图场景检索、待哈希补强及任务队列状态监控索引
            v14_indexes = (
                "CREATE INDEX IF NOT EXISTS ix_photos_library_scene "
                "ON photos(library_id, scene_id) WHERE scene_id IS NOT NULL",
                "CREATE INDEX IF NOT EXISTS ix_photos_geo_province_city "
                "ON photos(province, city, district) WHERE province IS NOT NULL",
                "CREATE INDEX IF NOT EXISTS ix_photos_library_mtime_id "
                "ON photos(library_id, file_mtime, id)",
                "CREATE INDEX IF NOT EXISTS ix_photos_pending_hash "
                "ON photos(library_id) WHERE file_hash IS NULL",
                "CREATE INDEX IF NOT EXISTS ix_queue_run_status "
                "ON task_queue(run_id, status) WHERE run_id IS NOT NULL",
                "CREATE INDEX IF NOT EXISTS ix_queue_processing_started "
                "ON task_queue(started_at) WHERE status = 'processing'",
                "CREATE INDEX IF NOT EXISTS ix_analysis_runs_state "
                "ON analysis_runs(desired_state, created_at)",
            )
            for stmt in v14_indexes:
                with contextlib.suppress(Exception):
                    await self._conn.execute(stmt)
            await logger.ainfo(
                "DB migrated",
                from_version=prior_version,
                added="performance_indexes_v14",
            )
        if prior_version < 15:
            # Reuse only provenance already recorded for this revision. Never
            # attribute today's file on disk to an older, unverified scan.
            async with self._conn.execute("PRAGMA table_info(photos)") as cur:
                columns = {row[1] for row in await cur.fetchall()}
            if "scan_fingerprint" not in columns:
                await self._conn.execute("ALTER TABLE photos ADD COLUMN scan_fingerprint TEXT")
            await self._conn.execute(
                "UPDATE photos SET scan_fingerprint=ar.source_fingerprint "
                "FROM analysis_results AS ar WHERE ar.photo_id=photos.id AND ar.is_active=1 "
                "AND ar.input_revision=photos.input_revision AND ar.input_hash IS photos.file_hash "
                "AND ar.source_fingerprint IS NOT NULL AND photos.scan_fingerprint IS NULL"
            )
        if prior_version == 15:
            # Early v15 builds keyed exclusions by photo and bird only.
            async with self._conn.execute(
                "PRAGMA table_info(photo_species_override_exclusions)"
            ) as cur:
                primary_key = {row["name"] for row in await cur.fetchall() if row["pk"]}
            if primary_key == {"photo_id", "bird_index"}:
                await self._conn.execute(
                    "ALTER TABLE photo_species_override_exclusions RENAME TO old_exclusions"
                )
                await self._conn.execute(_CREATE_OVERRIDE_EXCLUSIONS)
                await self._conn.execute(
                    "INSERT INTO photo_species_override_exclusions "
                    "SELECT photo_id, bird_index, detection_layout FROM old_exclusions"
                )
                await self._conn.execute("DROP TABLE old_exclusions")

    async def get_schema_version(self) -> int:
        """Return the PRAGMA user_version as stored in this database."""
        assert self._conn is not None
        async with self._conn.execute("PRAGMA user_version;") as cur:
            row = await cur.fetchone()
        return int(row[0]) if row else 0

    async def close(self) -> None:
        """Close the snapshot pool and write connection after in-flight scopes finish."""
        current = asyncio.current_task()
        if current is not None and current in self._read_owners:
            raise RuntimeError("Cannot close the database from inside its read snapshot")
        if self._transaction_owner is not None and self._transaction_owner is current:
            raise RuntimeError("Cannot close the database from inside its write transaction")
        async with self._write_lock:
            if self._conn is None and not self._read_pool:
                return
            try:
                if self._read_queue is not None:
                    # Drain every pooled reader so active read snapshots finish cleanly.
                    checked_out: list[aiosqlite.Connection] = []
                    for _ in range(len(self._read_pool)):
                        checked_out.append(await self._read_queue.get())
                    for reader in checked_out:
                        await reader.close()
                else:
                    for reader in self._read_pool:
                        await reader.close()
            finally:
                self._read_pool.clear()
                self._read_queue = None
                self._read_owners.clear()
                if self._conn is not None:
                    try:
                        await self._conn.close()
                    finally:
                        self._conn = None
                        await logger.ainfo("Database closed")

    async def list_tables(self) -> list[str]:
        """List all user tables (utility for tests/diagnostics)."""
        assert self._conn is not None
        async with self._conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name;"
        ) as cur:
            rows = await cur.fetchall()
        return [str(r[0]) for r in rows]
