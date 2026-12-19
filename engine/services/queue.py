# pyright: basic
"""Batch analysis task queue with state machine (TECHNICAL_SPEC §5.1)."""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum

import structlog

from engine.core.database import Database

logger = structlog.stdlib.get_logger()


def _reject_json_constant(value: str) -> None:
    raise ValueError(f"Invalid JSON constant: {value}")


def has_retryable_stage_failure(result_json: str | None) -> bool:
    """Check a stored result for a failed stage explicitly marked retryable."""
    if not isinstance(result_json, str):
        return False
    try:
        result = json.loads(result_json, parse_constant=_reject_json_constant)
    except (ValueError, RecursionError):
        return False
    if not isinstance(result, dict):
        return False
    outcomes = result.get("stage_outcomes")
    return isinstance(outcomes, dict) and any(
        isinstance(outcome, dict)
        and outcome.get("status") == "failed"
        and outcome.get("retryable") is True
        for outcome in outcomes.values()
    )


class TaskStatus(StrEnum):
    PENDING = "pending"
    PROCESSING = "processing"
    COMPLETED = "completed"
    FAILED = "failed"
    DEAD = "dead"
    CANCELLED = "cancelled"
    PAUSED = "paused"


# 合法状态转换（状态机严格管控，非法转换抛异常）
_LEGAL_TRANSITIONS: dict[TaskStatus, set[TaskStatus]] = {
    TaskStatus.PENDING: {TaskStatus.PROCESSING, TaskStatus.CANCELLED},
    TaskStatus.PROCESSING: {
        TaskStatus.COMPLETED,
        TaskStatus.FAILED,
        TaskStatus.PAUSED,
        TaskStatus.CANCELLED,
    },
    TaskStatus.FAILED: {
        TaskStatus.PENDING,
        TaskStatus.PAUSED,
        TaskStatus.DEAD,
        TaskStatus.CANCELLED,
    },
    TaskStatus.PAUSED: {TaskStatus.PENDING, TaskStatus.CANCELLED},
    # Terminal states：不允许再转出
    TaskStatus.COMPLETED: set(),
    TaskStatus.DEAD: set(),
    TaskStatus.CANCELLED: set(),
}

MAX_ATTEMPTS: int = 3

# 永久性失败 patterns — 文件本身坏了/格式不支持/不存在,重试也救不回来。
# 命中即跳过 retry 直接 DEAD,避免浪费 ~1s × MAX_ATTEMPTS 跑同一坏文件。
# 反例:模型 abort、MPS 错误、网络 timeout — 这些可能是瞬态,该走 retry。
_PERMANENT_FAILURE_PATTERNS: tuple[str, ...] = (
    "source_changed:",  # Requires explicit folder update, never a transient retry.
    "broken data stream",  # PIL: JPEG 数据流损坏
    "image file is truncated",  # PIL: 文件被截断(也可能瞬态,但实测都是真坏)
    "cannot identify image file",  # PIL: UnidentifiedImageError
    "Unsupported image format",  # 我们自己抛的(扩展名不在白名单)
    "File not found on disk",  # analyzer 的 FileNotFoundError 包装
)


def is_permanent_failure(error: str | None) -> bool:
    """识别永久性失败(文件级,不依赖运行环境) — 用于 mark_failed_with_retry 短路。"""
    if not error:
        return False
    return any(p in error for p in _PERMANENT_FAILURE_PATTERNS)


class IllegalTransitionError(Exception):
    """Attempted transition violates the state machine."""


class LostTaskClaimError(IllegalTransitionError):
    """A timeout or input change retired this particular attempt."""


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


@dataclass
class Task:
    """Projection of a task_queue row."""

    id: str
    photo_id: str
    library_id: str
    status: TaskStatus
    priority: int
    attempts: int
    error_message: str | None
    created_at: str
    started_at: str | None
    completed_at: str | None
    run_id: str | None = None
    input_revision: int = 0


def _row_to_task(row) -> Task:
    return Task(
        id=str(row["id"]),
        photo_id=str(row["photo_id"]),
        library_id=str(row["library_id"]),
        status=TaskStatus(str(row["status"])),
        priority=int(row["priority"]),
        attempts=int(row["attempts"]),
        error_message=(str(row["error_message"]) if row["error_message"] is not None else None),
        created_at=str(row["created_at"]),
        started_at=(str(row["started_at"]) if row["started_at"] is not None else None),
        completed_at=(str(row["completed_at"]) if row["completed_at"] is not None else None),
        run_id=str(row["run_id"]) if row["run_id"] else None,
        input_revision=int(row["input_revision"]),
    )


# ---------------------------------------------------------------------------
# Enqueue
# ---------------------------------------------------------------------------


async def _attach_legacy_runs(db: Database, library_id: str | None = None) -> None:
    """Adopt pre-migration tasks, inside the caller's write transaction."""
    sql = "SELECT DISTINCT library_id FROM task_queue WHERE run_id IS NULL"
    params: tuple[object, ...] = ()
    if library_id is not None:
        sql += " AND library_id=?"
        params = (library_id,)
    async with db.conn.execute(sql, params) as cur:
        libraries = await cur.fetchall()
    for row in libraries:
        run_id = str(uuid.uuid4())
        await db.conn.execute(
            "INSERT INTO analysis_runs(id,library_id,created_at) VALUES(?,?,?)",
            (run_id, row["library_id"], _now_iso()),
        )
        await db.conn.execute(
            "UPDATE task_queue SET run_id=? WHERE library_id=? AND run_id IS NULL",
            (run_id, row["library_id"]),
        )


async def get_library_control(db: Database, library_id: str) -> dict:
    async with (
        db.read_snapshot() as conn,
        conn.execute(
            "SELECT id,desired_state FROM analysis_runs WHERE library_id=? "
            "ORDER BY rowid DESC LIMIT 1",
            (library_id,),
        ) as cur,
    ):
        row = await cur.fetchone()
    return {
        "run_id": str(row["id"]) if row else None,
        "desired_state": str(row["desired_state"]) if row else None,
    }


async def get_task_force_rerun(db: Database, task: Task) -> bool:
    if not task.run_id:
        return False
    async with (
        db.read_snapshot() as conn,
        conn.execute("SELECT force_rerun FROM analysis_runs WHERE id=?", (task.run_id,)) as cur,
    ):
        row = await cur.fetchone()
    return bool(row and row[0])


async def get_run_desired_state(db: Database, run_id: str | None) -> str:
    async with (
        db.read_snapshot() as conn,
        conn.execute("SELECT desired_state FROM analysis_runs WHERE id=?", (run_id,)) as cur,
    ):
        row = await cur.fetchone()
    return str(row[0]) if row else "running"


async def enqueue_photos(
    db: Database,
    library_id: str,
    photo_ids: list[str],
    *,
    priority: int = 0,
    current_pipeline_version: str | None = None,
    force_rerun: bool = False,
) -> int:
    """Atomically enqueue one active task per photo and persist the run intent."""
    unique_ids = list(dict.fromkeys(photo_ids))
    if not unique_ids:
        return 0
    async with db.transaction() as conn:
        await _attach_legacy_runs(db, library_id)
        async with conn.execute(
            "SELECT r.id,r.desired_state FROM analysis_runs r JOIN task_queue t ON t.run_id=r.id "
            "WHERE r.library_id=? AND r.desired_state IN ('running','paused') "
            "AND t.status IN ('pending','processing','paused') ORDER BY r.rowid DESC LIMIT 1",
            (library_id,),
        ) as cur:
            run = await cur.fetchone()
        run_id = str(run["id"]) if run else str(uuid.uuid4())
        status = "paused" if run and run["desired_state"] == "paused" else "pending"
        inserted = 0
        run_created = run is not None
        now_iso = _now_iso()

        # 默认跳过已有有效 active 分析结果且源输入未变化的照片（含旧版本引擎
        # 产出的历史结果），避免应用升级后仅新增少量照片却触发全库重跑；
        # 需要用新引擎重跑时由调用方显式传 force_rerun=True。
        skip_analyzed_clause = (
            "AND NOT EXISTS ("
            "SELECT 1 FROM analysis_results ar "
            "WHERE ar.photo_id=p.id AND ar.is_active=1 "
            "AND ar.input_revision=p.input_revision "
            "AND (ar.input_hash IS p.file_hash OR ar.input_hash IS NULL))"
            if current_pipeline_version and not force_rerun
            else ""
        )

        # Set-based chunked insert (500 IDs/statement) keeps 50k libraries down to 100 SQL ops.
        chunk_size = 500
        for start in range(0, len(unique_ids), chunk_size):
            chunk = unique_ids[start : start + chunk_size]
            if not run_created:
                await conn.execute(
                    "INSERT INTO analysis_runs"
                    "(id,library_id,pipeline_version,force_rerun,created_at) "
                    "VALUES(?,?,?,?,?)",
                    (run_id, library_id, current_pipeline_version, int(force_rerun), now_iso),
                )
                run_created = True
            placeholders = ",".join("?" for _ in chunk)
            async with conn.execute(
                "INSERT INTO task_queue(id,photo_id,library_id,status,priority,attempts,"
                "created_at,run_id,input_revision) "
                "SELECT lower(hex(randomblob(16))),p.id,p.library_id,?,?,0,?,?,p.input_revision "
                f"FROM photos p WHERE p.id IN ({placeholders}) "
                f"AND p.library_id=? AND p.input_needs_scan=0 {skip_analyzed_clause} "
                "ON CONFLICT DO NOTHING RETURNING id",
                (status, priority, now_iso, run_id, *chunk, library_id),
            ) as cur:
                inserted += len(list(await cur.fetchall()))
        if run is None and run_created and inserted == 0:
            await conn.execute("DELETE FROM analysis_runs WHERE id=?", (run_id,))
    await logger.ainfo(
        "Enqueued analysis tasks",
        library_id=library_id,
        requested=len(photo_ids),
        inserted=inserted,
        force_rerun=force_rerun,
    )
    return inserted


async def enqueue_library(
    db: Database,
    library_id: str,
    *,
    priority: int = 0,
    current_pipeline_version: str | None = None,
    force_rerun: bool = False,
    retry_stage_failures: bool = False,
) -> int:
    """Enqueue all photos in a library that have file_hash (阶段 2 已完成).

    只对已补齐 SHA-256 的 photo 入队，避免把"还没准备好"的 photo 提前分析。
    传 current_pipeline_version 让 enqueue_photos 跳过已分析的，避免重复点击
    「开始分析」累积 task_queue（之前 bug：3173 个 task / 783 个 photo = 4× 膨胀）。

    Retry mode selects current results with retryable stage failures and persists
    force-rerun intent so the selected tasks can also resume after a restart.
    """
    if retry_stage_failures:
        # Keep eligibility and task insertion in the same write transaction.
        async with db.transaction() as conn:
            async with conn.execute(
                "SELECT p.id, ar.result_json FROM photos p "
                "JOIN analysis_results ar ON ar.photo_id=p.id "
                "AND ar.is_active=1 AND ar.input_revision=p.input_revision "
                "WHERE p.library_id=? AND p.file_hash IS NOT NULL AND p.input_needs_scan=0",
                (library_id,),
            ) as cur:
                photo_ids = [
                    str(row["id"])
                    async for row in cur
                    if has_retryable_stage_failure(row["result_json"])
                ]
            return await enqueue_photos(
                db,
                library_id,
                photo_ids,
                priority=priority,
                current_pipeline_version=current_pipeline_version,
                force_rerun=True,
            )

    async with (
        db.read_snapshot() as conn,
        conn.execute(
            "SELECT id FROM photos WHERE library_id = ? AND file_hash IS NOT NULL",
            (library_id,),
        ) as cur,
    ):
        rows = await cur.fetchall()
    photo_ids = [str(r["id"]) for r in rows]
    return await enqueue_photos(
        db,
        library_id,
        photo_ids,
        priority=priority,
        current_pipeline_version=current_pipeline_version,
        force_rerun=force_rerun,
    )


# ---------------------------------------------------------------------------
# Read
# ---------------------------------------------------------------------------


async def list_tasks(
    db: Database,
    library_id: str | None = None,
    status: TaskStatus | None = None,
    limit: int = 200,
) -> list[Task]:
    """List tasks filtered by library/status."""
    conditions: list[str] = []
    params: list[object] = []
    if library_id is not None:
        conditions.append("library_id = ?")
        params.append(library_id)
    if status is not None:
        conditions.append("status = ?")
        params.append(status.value)
    where = f"WHERE {' AND '.join(conditions)}" if conditions else ""
    params.append(limit)
    async with (
        db.read_snapshot() as conn,
        conn.execute(
            f"SELECT * FROM task_queue {where} ORDER BY priority DESC, created_at ASC LIMIT ?",
            params,
        ) as cur,
    ):
        rows = await cur.fetchall()
    return [_row_to_task(r) for r in rows]


async def get_stats(db: Database, library_id: str | None = None) -> dict[str, int]:
    """Return {status_value: count} for a library (or all libraries)."""
    if library_id is None:
        query = "SELECT status, COUNT(*) AS c FROM task_queue GROUP BY status"
        params: tuple = ()
    else:
        query = "SELECT status, COUNT(*) AS c FROM task_queue WHERE library_id = ? GROUP BY status"
        params = (library_id,)
    stats = {status.value: 0 for status in TaskStatus}
    async with db.read_snapshot() as conn, conn.execute(query, params) as cur:
        async for row in cur:
            stats[str(row["status"])] = int(row["c"])
    return stats


async def clear_terminal_tasks(db: Database, library_id: str) -> int:
    """Remove old terminal queue rows before a new analysis run starts.

    `task_queue` is the live progress ledger, not an audit log. Keeping completed
    rows from a previous run makes SSE totals grow across reruns (for example
    783 completed + 783 pending = 1566 total). Analysis history is preserved in
    `analysis_results`; stale terminal queue rows can be dropped safely.
    """
    async with db.transaction():
        conn = db.conn
        async with conn.execute(
            "DELETE FROM task_queue "
            "WHERE library_id = ? AND status IN ('completed', 'dead', 'cancelled') "
            "RETURNING id",
            (library_id,),
        ) as cur:
            rows = list(await cur.fetchall())
        return len(rows)


async def get_task(db: Database, task_id: str) -> Task | None:
    async with (
        db.read_snapshot() as conn,
        conn.execute(
            "SELECT * FROM task_queue WHERE id = ?",
            (task_id,),
        ) as cur,
    ):
        row = await cur.fetchone()
    return _row_to_task(row) if row else None


async def require_current_claim(db: Database, claim: Task) -> None:
    """Check inside the transaction publishing a result or changing task state.

    The sweeper can requeue an attempt while inference is still in a worker
    thread. A retry has the same task id, but a different start and attempt.
    """
    async with db.conn.execute(
        "SELECT 1 FROM task_queue WHERE id=? AND status='processing' "
        "AND started_at IS ? AND attempts=? AND input_revision=?",
        (claim.id, claim.started_at, claim.attempts, claim.input_revision),
    ) as cur:
        if await cur.fetchone() is None:
            raise LostTaskClaimError(f"Expired task attempt: {claim.id}")


# ---------------------------------------------------------------------------
# Pick next / transitions
# ---------------------------------------------------------------------------


async def pick_next(db: Database, library_id: str | None = None) -> Task | None:
    """Atomically pick the highest-priority pending task and mark it PROCESSING.

    单条 UPDATE ... WHERE id=(SELECT ...) RETURNING 保证领取和状态切换原子。
    返回被选中的 task（已切到 PROCESSING）；无待办时返回 None。
    """
    async with db.transaction():
        conn = db.conn
        await _attach_legacy_runs(db, library_id)
        now = _now_iso()
        if library_id is None:
            sql = (
                "UPDATE task_queue SET status = ?, started_at = ? "
                "WHERE id = ("
                "  SELECT id FROM task_queue WHERE status = 'pending' AND run_id IN "
                "(SELECT id FROM analysis_runs WHERE desired_state='running') "
                "  ORDER BY priority DESC, created_at ASC LIMIT 1"
                ") "
                "RETURNING *"
            )
            params: tuple[object, ...] = (TaskStatus.PROCESSING.value, now)
        else:
            sql = (
                "UPDATE task_queue SET status = ?, started_at = ? "
                "WHERE id = ("
                "  SELECT id FROM task_queue WHERE status = 'pending' AND run_id IN "
                "(SELECT id FROM analysis_runs WHERE desired_state='running') AND library_id = ? "
                "  ORDER BY priority DESC, created_at ASC LIMIT 1"
                ") "
                "RETURNING *"
            )
            params = (TaskStatus.PROCESSING.value, now, library_id)

        async with conn.execute(sql, params) as cur:
            updated = await cur.fetchone()
        return _row_to_task(updated) if updated else None


async def transition(
    db: Database,
    task_id: str,
    to: TaskStatus,
    *,
    error_message: str | None = None,
) -> Task:
    """Move a task to `to` status, validating against the state machine.

    副作用：
    - PROCESSING：清空 error_message、更新 started_at（如果是首次）
    - COMPLETED / DEAD / CANCELLED：写 completed_at
    - FAILED：累加 attempts，记录 error_message

    Raises:
        IllegalTransitionError: 不合法的转换
        RuntimeError: task 不存在
    """
    async with db.transaction():
        task = await get_task(db, task_id)
        if task is None:
            msg = f"Task not found: {task_id}"
            raise RuntimeError(msg)

        legal = _LEGAL_TRANSITIONS[task.status]
        if to not in legal:
            msg = (
                f"Illegal transition: {task.status.value} → {to.value} "
                f"(allowed: {sorted(s.value for s in legal)})"
            )
            raise IllegalTransitionError(msg)

        now = _now_iso()
        conn = db.conn
        params: list[object] = [to.value]
        sets: list[str] = ["status = ?"]

        if to is TaskStatus.PROCESSING:
            sets.append("started_at = COALESCE(started_at, ?)")
            params.append(now)
            sets.append("error_message = NULL")
        elif to in (TaskStatus.COMPLETED, TaskStatus.DEAD, TaskStatus.CANCELLED):
            sets.append("completed_at = ?")
            params.append(now)
            if to is TaskStatus.COMPLETED:
                sets.append("error_message = NULL")
        elif to is TaskStatus.FAILED:
            sets.append("attempts = attempts + 1")
            sets.append("error_message = ?")
            params.append(error_message)
            sets.append("completed_at = ?")
            params.append(now)
        elif to is TaskStatus.PAUSED:
            # keep error_message as-is
            pass
        elif to is TaskStatus.PENDING:
            # 重试：清 completed_at 和 started_at（下次 pick 会设）
            sets.append("started_at = NULL")
            sets.append("completed_at = NULL")
            if error_message is not None:
                sets.append("error_message = ?")
                params.append(error_message)

        params.append(task_id)
        await conn.execute(
            f"UPDATE task_queue SET {', '.join(sets)} WHERE id = ?",
            params,
        )
        updated = await get_task(db, task_id)
        assert updated is not None
        return updated


async def mark_failed_with_retry(
    db: Database,
    task_id: str,
    error: str,
) -> Task:
    """Shorthand: mark FAILED, then auto-requeue to PENDING or DEAD.

    attempts < MAX_ATTEMPTS 且非永久性失败 → FAILED → PENDING（重试）
    attempts >= MAX_ATTEMPTS 或 永久性文件级失败 → FAILED → DEAD（放弃)

    永久性失败短路:坏 JPG / 截断文件 / 不支持格式 / 文件不存在,这些重试也救不回来,
    立刻 DEAD 避免浪费 ~1s × MAX_ATTEMPTS 跑同一坏文件(实测一张坏 JPG 重试 3 次共
    340ms-1s,大库里几张坏文件会拖慢整体进度)。

    两次 transition 各自 commit。如果第二次抛(并发抢改 / DB busy / 状态机被绕),
    task 会永久停在 FAILED 永无人接管。这里加 fallback 兜底:第二步异常时直接
    SQL 强推到目标态(跳过状态机校验,只更新仍 FAILED 的行,避免覆盖被别处改动)。
    """
    async with db.transaction():
        task = await transition(db, task_id, TaskStatus.FAILED, error_message=error)
        permanent = is_permanent_failure(error)
        next_status = (
            TaskStatus.DEAD if permanent or task.attempts >= MAX_ATTEMPTS else TaskStatus.PENDING
        )
        desired_state = await get_run_desired_state(db, task.run_id)
        if desired_state == "cancelled":
            next_status = TaskStatus.CANCELLED
        elif desired_state == "paused" and next_status is TaskStatus.PENDING:
            next_status = TaskStatus.PAUSED
        if permanent:
            await logger.ainfo(
                "Task marked DEAD on permanent failure (no retry)",
                task_id=task_id,
                attempts=task.attempts,
                error=error[:120],
            )
        try:
            return await transition(db, task_id, next_status)
        except Exception:
            await logger.aexception(
                "mark_failed_with_retry: second transition failed, falling back to direct UPDATE",
                task_id=task_id,
                target=next_status.value,
            )
            # 直接 UPDATE,只在 status 仍是 FAILED 时生效(防止覆盖别处的 transition)
            if next_status is TaskStatus.PENDING:
                await db.conn.execute(
                    "UPDATE task_queue SET status = ?, started_at = NULL, completed_at = NULL "
                    "WHERE id = ? AND status = ?",
                    (TaskStatus.PENDING.value, task_id, TaskStatus.FAILED.value),
                )
            else:
                await db.conn.execute(
                    "UPDATE task_queue SET status = ?, completed_at = ? WHERE id = ? AND "
                    "status = ?",
                    (next_status.value, _now_iso(), task_id, TaskStatus.FAILED.value),
                )
            recovered = await get_task(db, task_id)
            if recovered is None:
                msg = f"Task vanished after fallback UPDATE: {task_id}"
                raise RuntimeError(msg) from None
            return recovered


# ---------------------------------------------------------------------------
# Startup recovery
# ---------------------------------------------------------------------------


async def reset_transient_tasks(db: Database, *, reason: str) -> int:
    """Reset tasks left in transient states back to pending.

    覆盖两类瞬态:
    1. PROCESSING:worker 卡死/进程被杀,任务永远在 PROCESSING。
    2. FAILED:mark_failed_with_retry 是两步 transition(FAILED → PENDING/DEAD),如果
       第一步 commit 成功后第二步还没跑完进程就 crash,task 会永远停在 FAILED。
       FAILED 不在 active states,worker 不会再 pick;sweeper 也只看 PROCESSING;
       mark_failed_with_retry 内部的 fallback UPDATE 也是同一进程内的失败兜底,跨
       重启不能修复。所以必须在启动时主动捞 FAILED 回 PENDING。

    策略:两类孤儿都回 PENDING + 重置 attempts=0 + 清 error_message + 清时间戳。
    重置 attempts 的理由:crash 是系统级中断,不应该把这一类中断算成任务自身的失败次
    数。否则极端场景(attempts 已 2,本次 PROCESSING 时 crash)会让下次失败立刻
    attempts=3 → DEAD,丢工作。bad-file 任务由 mark_failed_with_retry 中的
    is_permanent_failure 短路 + sweeper 兜底,不会无限循环。

    Returns: 恢复的任务数(两类合计)。
    """
    async with db.transaction():
        conn = db.conn
        await _attach_legacy_runs(db)
        # A legacy FAILED row can coexist with a newer active retry. Never
        # reactivate two rows for the same photo during crash recovery.
        await conn.execute(
            "UPDATE task_queue AS t SET status='cancelled' WHERE t.status='failed' "
            "AND EXISTS (SELECT 1 FROM task_queue o WHERE o.photo_id=t.photo_id AND o.id!=t.id "
            "AND (o.status IN ('pending','processing','paused') "
            "OR (o.status='failed' AND o.rowid<t.rowid)))"
        )
        now_iso = _now_iso()
        async with conn.execute(
            "UPDATE task_queue "
            "SET status = CASE (SELECT desired_state FROM analysis_runs WHERE id=run_id) "
            "WHEN 'paused' THEN 'paused' WHEN 'cancelled' THEN 'cancelled' ELSE 'pending' END, "
            "started_at = NULL, "
            "completed_at = CASE (SELECT desired_state FROM analysis_runs WHERE id=run_id) "
            "WHEN 'cancelled' THEN ? ELSE NULL END, "
            "    attempts = 0, error_message = NULL "
            "WHERE status IN ('processing', 'failed') "
            "RETURNING id, status",
            (now_iso,),
        ) as cur:
            rows = list(await cur.fetchall())
        recovered = len(rows)
        if recovered > 0:
            await logger.ainfo("Reset transient tasks", count=recovered, reason=reason)
        return recovered


async def recover_on_startup(db: Database) -> int:
    """Recover queue tasks left in transient states when the app crashed."""
    return await reset_transient_tasks(db, reason="startup")


# 一张照片正常分析(YOLO + pose + IQA + species)经验值 ~0.4-1s。冷启 species 第一推
# 包含 backbone JIT/cache 预热,5s 内能过。300s = 5 分钟,远超任何正常推理时长 + 留
# 出 bf16 backbone reload / GIL 拥塞等极端情况的 buffer。超过这个值仍 PROCESSING
# 视为某个 worker 卡死(MPS hang / 死锁 / I/O 永久阻塞),mark_failed 让 attempts 累加,
# 队列恢复推进。
STUCK_TASK_THRESHOLD_SEC = 300


async def mark_stuck_tasks_failed(
    db: Database,
    *,
    threshold_sec: int = STUCK_TASK_THRESHOLD_SEC,
) -> int:
    """Find PROCESSING tasks whose started_at is older than threshold and fail them.

    Used by a periodic background sweeper(lifespan 启动)。被卡死的 task 算一次失败,
    走 mark_failed_with_retry 路径:attempts<MAX → 回 PENDING 重试,>=MAX → DEAD。

    Returns: 处理的 stuck task 数。
    """
    cutoff = (datetime.now(UTC) - timedelta(seconds=threshold_sec)).isoformat()
    async with (
        db.read_snapshot() as conn,
        conn.execute(
            "SELECT * FROM task_queue WHERE status = ? AND started_at IS NOT NULL "
            "AND started_at < ?",
            (TaskStatus.PROCESSING.value, cutoff),
        ) as cur,
    ):
        stuck_tasks = [_row_to_task(row) for row in await cur.fetchall()]

    if not stuck_tasks:
        return 0

    handled = 0
    for task in stuck_tasks:
        try:
            async with db.transaction():
                await require_current_claim(db, task)
                await mark_failed_with_retry(
                    db,
                    task.id,
                    f"Stuck in PROCESSING > {threshold_sec}s — assumed worker hang",
                )
            handled += 1
        except IllegalTransitionError:
            await logger.ainfo("Stuck task already moved by worker", task_id=task.id)
        except Exception:
            logger.exception("Failed to mark stuck task as failed", task_id=task.id)
    if handled > 0:
        await logger.awarning(
            "Marked stuck tasks as failed",
            count=handled,
            threshold_sec=threshold_sec,
        )
    return handled


# ---------------------------------------------------------------------------
# Pause / resume / cancel batch ops
# ---------------------------------------------------------------------------


async def pause_library(db: Database, library_id: str) -> int:
    """Pause queued-but-not-started tasks in a library.

    PROCESSING tasks are deliberately left alone. ONNX/torch inference is not
    safely interruptible; the worker will finish the current photo, then stop
    because no PENDING tasks remain.
    """
    async with db.transaction():
        conn = db.conn
        await _attach_legacy_runs(db, library_id)
        await conn.execute(
            "UPDATE analysis_runs SET desired_state=? WHERE library_id=?"
            " AND desired_state='running'",
            ("paused", library_id),
        )
        async with conn.execute(
            "UPDATE task_queue SET status = 'paused' "
            "WHERE library_id = ? AND status = 'pending' "
            "RETURNING id",
            (library_id,),
        ) as cur:
            rows = list(await cur.fetchall())
        return len(rows)


async def resume_library(db: Database, library_id: str) -> int:
    """Resume all PAUSED tasks in a library → PENDING."""
    async with db.transaction():
        conn = db.conn
        await _attach_legacy_runs(db, library_id)
        await conn.execute(
            "UPDATE analysis_runs SET desired_state=? WHERE library_id=?"
            " AND desired_state='paused'",
            ("running", library_id),
        )
        async with conn.execute(
            "UPDATE task_queue SET status = 'pending' "
            "WHERE library_id = ? AND status = 'paused' "
            "RETURNING id",
            (library_id,),
        ) as cur:
            rows = list(await cur.fetchall())
        return len(rows)


async def cancel_library(db: Database, library_id: str) -> int:
    """Cancel queued tasks in a library, leaving in-flight work to finish."""
    async with db.transaction():
        conn = db.conn
        await _attach_legacy_runs(db, library_id)
        await conn.execute(
            "UPDATE analysis_runs SET desired_state=? WHERE library_id=?"
            " AND desired_state IN ('running','paused')",
            ("cancelled", library_id),
        )
        async with conn.execute(
            "UPDATE task_queue SET status = 'cancelled', completed_at = ? "
            "WHERE library_id = ? AND status IN ('pending', 'paused') "
            "RETURNING id",
            (_now_iso(), library_id),
        ) as cur:
            rows = list(await cur.fetchall())
        return len(rows)
