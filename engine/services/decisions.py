# pyright: basic
"""Manual photo grading.

The app has one visible grading vocabulary: select / usable / record / reject.
Pipeline results provide the system grade; rows in photo_decisions are manual
overrides and take precedence when present.
"""

from __future__ import annotations

import json
import math
from datetime import UTC, datetime
from enum import StrEnum
from typing import NotRequired, TypedDict

import aiosqlite
import structlog

from engine.core.database import Database
from engine.services import archive_cache

logger = structlog.stdlib.get_logger()


class Decision(StrEnum):
    """Manual grade override for a photo."""

    SELECT = "select"
    USABLE = "usable"
    RECORD = "record"
    REJECT = "reject"


class SpeciesOverrideConflict(RuntimeError):
    """The submitted bird no longer identifies the reviewed detection."""


BirdBox = tuple[float, float, float, float]
EMPTY_BIRD_BOX: BirdBox = (0.0, 0.0, 0.0, 0.0)
SPECIES_OVERRIDE_MATCH_IOU = 0.3


class SpeciesOverride(TypedDict):
    """Manual species override payload (set 调用方传入)。"""

    canonical_sci: str
    canonical_zh: str | None
    canonical_en: str | None


class SpeciesOverrideRecord(TypedDict):
    """list_species_overrides 返回的记录 — 含 bird_index + bbox 用于 read-time 匹配。

    bbox 是 (x1, y1, x2, y2) 原图像素坐标（与 detection.bbox 同坐标系）。
    None 表示老数据（v5 schema 无 bbox 字段），caller 应 fallback 到 bird_index 匹配。
    """

    bird_index: int
    canonical_sci: str
    canonical_zh: str | None
    canonical_en: str | None
    bbox: BirdBox | None
    excluded_layouts: NotRequired[frozenset[str]]


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


async def _ensure_photos_exist(db: Database, photo_ids: list[str]) -> None:
    unique_ids = list(dict.fromkeys(photo_ids))
    if not unique_ids:
        return

    found: set[str] = set()
    chunk_size = 500
    for start in range(0, len(unique_ids), chunk_size):
        chunk = unique_ids[start : start + chunk_size]
        placeholders = ",".join("?" for _ in chunk)
        async with db.conn.execute(
            f"SELECT id FROM photos WHERE id IN ({placeholders})",
            chunk,
        ) as cur:
            async for row in cur:
                found.add(str(row["id"]))

    missing = [pid for pid in unique_ids if pid not in found]
    if missing:
        msg = f"Photo not found: {missing[0]}"
        raise RuntimeError(msg)


async def get_decision(db: Database, photo_id: str) -> Decision | None:
    """Lookup the manual grade override for a photo.

    Returns None when the photo has no explicit manual override.
    """
    async with (
        db.read_snapshot() as conn,
        conn.execute(
            "SELECT decision FROM photo_decisions WHERE photo_id = ?",
            (photo_id,),
        ) as cur,
    ):
        row = await cur.fetchone()
    if row is None:
        return None
    return Decision(str(row["decision"]))


async def set_decision(db: Database, photo_id: str, decision: Decision | None) -> Decision | None:
    """Upsert or clear the manual grade override for a photo.

    Raises:
        RuntimeError: photo_id not in photos table.
    """
    async with db.transaction():
        async with db.conn.execute(
            "SELECT 1 FROM photos WHERE id = ?",
            (photo_id,),
        ) as cur:
            if await cur.fetchone() is None:
                msg = f"Photo not found: {photo_id}"
                raise RuntimeError(msg)

        if decision is None:
            await db.conn.execute("DELETE FROM photo_decisions WHERE photo_id = ?", (photo_id,))
        else:
            now = _now_iso()
            # UPSERT: INSERT ... ON CONFLICT DO UPDATE
            await db.conn.execute(
                "INSERT INTO photo_decisions (photo_id, decision, updated_at) "
                "VALUES (?, ?, ?) "
                "ON CONFLICT(photo_id) DO UPDATE SET decision = excluded.decision, "
                "updated_at = excluded.updated_at",
                (photo_id, decision.value, now),
            )
    # Invalidate after COMMIT so concurrent archive readers never repopulate stale state.
    archive_cache.invalidate()
    if decision is None:
        await logger.ainfo("Decision cleared", photo_id=photo_id)
        return None
    await logger.ainfo("Decision set", photo_id=photo_id, decision=decision.value)
    return decision


async def set_decisions_batch(
    db: Database,
    updates: list[tuple[str, Decision | None]],
) -> int:
    """Bulk upsert multiple (photo_id, decision) pairs in one transaction.

    Use-case: "keep best 1" — 把一张置 select，其他置 reject。

    Returns: 成功写入的行数。
    """
    if not updates:
        return 0
    # Deduplicate keeping last-write-wins semantics per photo_id.
    deduped = dict(updates)
    async with db.transaction():
        await _ensure_photos_exist(db, list(deduped.keys()))
        now = _now_iso()
        rows = [(pid, d.value, now) for pid, d in deduped.items() if d is not None]
        clear_ids = [(pid,) for pid, d in deduped.items() if d is None]
        if rows:
            await db.conn.executemany(
                "INSERT INTO photo_decisions (photo_id, decision, updated_at) "
                "VALUES (?, ?, ?) "
                "ON CONFLICT(photo_id) DO UPDATE SET decision = excluded.decision, "
                "updated_at = excluded.updated_at",
                rows,
            )
        if clear_ids:
            await db.conn.executemany(
                "DELETE FROM photo_decisions WHERE photo_id = ?",
                clear_ids,
            )
    # Invalidate after COMMIT so concurrent archive readers see the committed grades.
    archive_cache.invalidate()
    return len(deduped)


async def list_decisions(
    db: Database,
    library_id: str,
) -> dict[str, Decision]:
    """All manual overrides for photos in a library, as {photo_id: Decision}.

    Photos without a row in photo_decisions are omitted.
    """
    async with (
        db.read_snapshot() as conn,
        conn.execute(
            "SELECT pd.photo_id, pd.decision FROM photo_decisions pd "
            "JOIN photos p ON pd.photo_id = p.id "
            "WHERE p.library_id = ?",
            (library_id,),
        ) as cur,
    ):
        rows = await cur.fetchall()
    return {str(r["photo_id"]): Decision(str(r["decision"])) for r in rows}


async def count_by_decision(db: Database, library_id: str) -> dict[str, int]:
    """Summary counts per manual grade for a library."""
    counts = {d.value: 0 for d in Decision}
    async with (
        db.read_snapshot() as conn,
        conn.execute(
            "SELECT pd.decision, COUNT(*) AS c FROM photo_decisions pd "
            "JOIN photos p ON pd.photo_id = p.id "
            "WHERE p.library_id = ? GROUP BY pd.decision",
            (library_id,),
        ) as cur,
    ):
        async for row in cur:
            counts[str(row["decision"])] = int(row["c"])
    return counts


def detection_box(detection: object) -> BirdBox | None:
    bbox = detection.get("bbox") if isinstance(detection, dict) else None
    if not isinstance(bbox, dict):
        return None
    try:
        box = float(bbox["x1"]), float(bbox["y1"]), float(bbox["x2"]), float(bbox["y2"])
    except (KeyError, TypeError, ValueError, OverflowError):
        return None
    if not all(map(math.isfinite, box)) or box[0] >= box[2] or box[1] >= box[3]:
        return None
    return box


def box_iou(a: BirdBox, b: BirdBox) -> float:
    """Intersection over union in original-image coordinates."""
    inter_x1 = max(a[0], b[0])
    inter_y1 = max(a[1], b[1])
    inter_x2 = min(a[2], b[2])
    inter_y2 = min(a[3], b[3])
    inter_w = max(0.0, inter_x2 - inter_x1)
    inter_h = max(0.0, inter_y2 - inter_y1)
    inter = inter_w * inter_h
    if inter <= 0:
        return 0.0
    area_a = (a[2] - a[0]) * (a[3] - a[1])
    area_b = (b[2] - b[0]) * (b[3] - b[1])
    union = area_a + area_b - inter
    if union <= 0:
        return 0.0
    return inter / union


def _minimum_cost_assignment(costs: list[list[int]]) -> dict[int, int]:
    """Rectangular Hungarian algorithm, rows <= columns. Return row -> column."""
    rows, columns = len(costs), len(costs[0])
    # Slot zero is the root of each alternating tree. Potentials keep the
    # reduced costs of matched edges at zero as we extend the assignment.
    row_price = [0] * (rows + 1)
    col_price = [0] * (columns + 1)
    owner = [0] * (columns + 1)
    previous = [0] * (columns + 1)
    for row in range(1, rows + 1):
        owner[0] = row
        col = 0
        visited: set[int] = set()
        slack: dict[int, int] = {}
        while owner[col]:
            visited.add(col)
            active = owner[col]
            for other, cost in enumerate(costs[active - 1], 1):
                if other in visited:
                    continue
                reduced = cost - row_price[active] - col_price[other]
                if other not in slack or reduced < slack[other]:
                    slack[other] = reduced
                    previous[other] = col
            col = min(slack, key=slack.__getitem__)
            delta = slack.pop(col)
            for used in visited:
                row_price[owner[used]] += delta
                col_price[used] -= delta
            for other in slack:
                slack[other] -= delta
        # A free column closes an augmenting path back to the new row.
        while col:
            owner[col] = owner[previous[col]]
            col = previous[col]
    return {owner[j] - 1: j - 1 for j in range(1, columns + 1) if owner[j]}


def _match_boxes(overlaps: dict[tuple[int, int], float]) -> dict[int, int]:
    """Prefer exact identities, then pair count, total IoU and same-index pairs."""
    if len(overlaps) <= 1:
        return {index: key for index, key in overlaps}
    indices = sorted({index for index, _ in overlaps})
    keys = sorted({key for _, key in overlaps})
    size = min(len(indices), len(keys))
    # Float denominators are powers of two. Scale to exact integers so even
    # the smallest IoU difference outweighs all same-index tie breakers.
    scale = max(iou.as_integer_ratio()[1] for iou in overlaps.values())
    bonus = size + 1
    pair_bonus = bonus * scale
    exact_bonus = bonus * pair_bonus
    # Editing the label on a reviewed box must keep it there even if moving
    # it onto another bird would allow one more approximate match.
    costs = {
        (index, key): -(
            (exact_bonus * (iou == 1) + pair_bonus + int(iou * scale)) * bonus + (index == key)
        )
        for (index, key), iou in overlaps.items()
    }
    # Zero-cost filler edges complete the rectangle. Within each priority,
    # one extra match outweighs all lower priorities combined.
    if len(indices) <= len(keys):
        matrix = [[costs.get((i, k), 0) for k in keys] for i in indices]
        pairs = ((indices[r], keys[c]) for r, c in _minimum_cost_assignment(matrix).items())
    else:
        matrix = [[costs.get((i, k), 0) for i in indices] for k in keys]
        pairs = ((indices[c], keys[r]) for r, c in _minimum_cost_assignment(matrix).items())
    return {i: k for i, k in pairs if (i, k) in overlaps}


def detection_layout(detections: dict[int, BirdBox | None]) -> str:
    """Order-independent identity for temporarily unmatched historical labels."""
    return json.dumps(sorted(box or () for box in detections.values()), separators=(",", ":"))


def match_species_override_indices(
    detections: dict[int, BirdBox | None], overrides: dict[int, BirdBox | None]
) -> dict[int, int]:
    """Assign boxes one-to-one, then fall back to legacy index-only rows."""
    overlaps = {
        (index, key): iou
        for index, box in detections.items()
        if box is not None
        for key, saved in overrides.items()
        if saved is not None and (iou := box_iou(box, saved)) >= SPECIES_OVERRIDE_MATCH_IOU
    }
    matched = _match_boxes(overlaps)
    for key, saved in overrides.items():
        if saved is None and key in detections:
            matched.setdefault(key, key)
    return matched


def _active_detections(result_json: str | None) -> dict[int, dict]:
    if not result_json:
        return {}
    try:
        result = json.loads(result_json)
    except (ValueError, TypeError):
        return {}
    detections = result.get("detections") if isinstance(result, dict) else None
    if not isinstance(detections, list):
        return {}
    return {i: bird for i, bird in enumerate(detections) if isinstance(bird, dict)}


def _saved_box(row: aiosqlite.Row) -> BirdBox | None:
    x1, y1, x2, y2 = row["bbox_x1"], row["bbox_y1"], row["bbox_x2"], row["bbox_y2"]
    if None in (x1, y1, x2, y2):
        return None
    return float(x1), float(y1), float(x2), float(y2)


async def _preserve_surviving_matches(
    db: Database,
    photo_id: str,
    input_revision: int,
    detections: dict[int, BirdBox | None],
    remaining: dict[int, BirdBox | None],
    expected: dict[int, int],
) -> None:
    """Keep every other label on its bird, including previously hidden labels."""
    anchors: dict[int, BirdBox] = {}
    excluded: set[int] = set()
    while True:
        after = match_species_override_indices(detections, remaining)
        if after == expected:
            break
        promoted = set(after.values()) - set(expected.values())
        if promoted:
            excluded.update(promoted)
            for key in promoted:
                del remaining[key]
            continue
        # Only refresh boxes that would move. Recheck because fixing one
        # may expose a different competing match. Each row changes at most once.
        changed = False
        for index, key in expected.items():
            box = detections[index]
            if after.get(index) == key or box is None or remaining[key] in (None, box):
                continue
            anchors[key] = remaining[key] = box
            changed = True
        if not changed:
            raise SpeciesOverrideConflict("Ambiguous detections; refresh before editing species")
    if excluded:
        layout = detection_layout(detections)
        await db.conn.executemany(
            "INSERT INTO photo_species_override_exclusions (photo_id,bird_index,detection_layout) "
            "VALUES (?,?,?) ON CONFLICT(photo_id,bird_index,detection_layout) DO NOTHING",
            [(photo_id, key, layout) for key in excluded],
        )
    if anchors:
        await db.conn.executemany(
            "UPDATE photo_species_overrides SET bbox_x1=?, bbox_y1=?, bbox_x2=?, bbox_y2=? "
            "WHERE photo_id=? AND input_revision=? AND bird_index=?",
            [(*box, photo_id, input_revision, key) for key, box in anchors.items()],
        )


async def _resolve_db_bird_index(
    db: Database,
    photo_id: str,
    input_revision: int,
    caller_bird_index: int,
    bbox: BirdBox | None,
    detections: dict[int, BirdBox | None],
    *,
    for_clear: bool,
) -> int | None:
    """Use the same one-to-one assignment as the review, including overlapping birds."""
    async with db.conn.execute(
        "SELECT bird_index, bbox_x1, bbox_y1, bbox_x2, bbox_y2, input_revision, "
        "EXISTS (SELECT 1 FROM photo_species_override_exclusions e "
        "WHERE e.photo_id=o.photo_id AND e.bird_index=o.bird_index AND e.detection_layout=?) "
        "AS is_excluded FROM photo_species_overrides o WHERE photo_id=?",
        (detection_layout(detections), photo_id),
    ) as cur:
        rows = await cur.fetchall()
    existing = {int(row["bird_index"]) for row in rows}
    current = {
        int(row["bird_index"]): _saved_box(row)
        for row in rows
        if int(row["input_revision"]) == input_revision and not row["is_excluded"]
    }
    if detections:
        matched = match_species_override_indices(detections, current)
        if caller_bird_index in matched:
            target = matched[caller_bird_index]
            if for_clear:
                del current[target]
                del matched[caller_bird_index]
            else:
                current[target] = bbox
            await _preserve_surviving_matches(
                db, photo_id, input_revision, detections, current, matched
            )
            return target
    elif bbox is None:
        if caller_bird_index in current:
            return caller_bird_index
    else:
        # Older callers may supply a box before an active result is available.
        matched = match_species_override_indices({caller_bird_index: bbox}, current)
        if caller_bird_index in matched:
            return matched[caller_bird_index]
        saved = current.get(caller_bird_index)
        if not for_clear and saved is not None and box_iou(bbox, saved) > 0:
            return caller_bird_index
    if for_clear:
        return None
    if caller_bird_index in existing and bbox is None:
        # An index-only row cannot be stored in a different slot. Keep history.
        raise SpeciesOverrideConflict("Photo changed; refresh before editing species")
    target = max(existing) + 1 if caller_bird_index in existing else caller_bird_index
    if detections and caller_bird_index in detections:
        current[target] = bbox
        matched[caller_bird_index] = target
        await _preserve_surviving_matches(
            db, photo_id, input_revision, detections, current, matched
        )
    return target


async def set_species_override(
    db: Database,
    photo_id: str,
    bird_index: int,
    species: SpeciesOverride | None,
    *,
    bbox: BirdBox | None = None,
    expected_input_revision: int | None = None,
    reviewed_boxes: list[BirdBox] | None = None,
    require_current_detection: bool = False,
) -> SpeciesOverride | None:
    """Set or clear a manual species override for one detected bird.

    `bird_index` 是 caller(UI)看到的 detections 数组位置(不稳定 — pipeline_version
    bump 后可能错配)。`bbox` 是该 detection 当时的原图像素坐标 (x1, y1, x2, y2);
    给了 bbox → 后端先 IoU 反查 DB 已存在的 override 行,以稳定身份 UPSERT/DELETE,
    避免 bump 后删错行 / 留 stale 行。bbox=None 兼容老调用方(v5 schema)。
    """
    target_bird_index: int | None = None
    async with db.transaction():
        if bird_index < 0:
            msg = f"Invalid bird index: {bird_index}"
            raise RuntimeError(msg)

        async with db.conn.execute(
            "SELECT p.input_revision, ar.result_json FROM photos p "
            "LEFT JOIN analysis_results ar ON ar.photo_id=p.id AND ar.is_active=1 "
            "AND ar.input_revision=p.input_revision WHERE p.id=?",
            (photo_id,),
        ) as cur:
            photo = await cur.fetchone()
            if photo is None:
                msg = f"Photo not found: {photo_id}"
                raise RuntimeError(msg)
            input_revision = int(photo["input_revision"])

        if expected_input_revision is not None and input_revision != expected_input_revision:
            raise SpeciesOverrideConflict("Photo changed; refresh before editing species")
        birds = _active_detections(photo["result_json"])
        detections = {i: detection_box(bird) for i, bird in birds.items()}
        current_box = detections.get(bird_index)
        if reviewed_boxes is not None and reviewed_boxes != [
            box or EMPTY_BIRD_BOX for box in detections.values()
        ]:
            raise SpeciesOverrideConflict("Detections changed; refresh before editing species")
        # The review renders missing historical boxes as four zeros. This
        # sentinel may only clear an index-only row in the reviewed revision.
        placeholder = bbox == EMPTY_BIRD_BOX
        if placeholder:
            if (
                species is not None
                or expected_input_revision != input_revision
                or bird_index not in birds
                or birds[bird_index].get("bbox") not in (None, {})
            ):
                raise SpeciesOverrideConflict("Detection changed; refresh before editing species")
            bbox = None
        elif bbox is not None and bbox != current_box:
            if require_current_detection:
                raise SpeciesOverrideConflict("Detection changed; refresh before editing species")
            detections = {}
        elif bbox is None:
            if require_current_detection and detections and bird_index not in detections:
                raise RuntimeError(f"Invalid bird index: {bird_index}")
            if (
                require_current_detection
                and bird_index in birds
                and current_box is None
                and (species is not None or birds[bird_index].get("bbox") not in (None, {}))
            ):
                raise SpeciesOverrideConflict("Detection changed; refresh before editing species")
            bbox = current_box

        target_bird_index = await _resolve_db_bird_index(
            db,
            photo_id,
            input_revision,
            bird_index,
            bbox,
            detections,
            for_clear=species is None,
        )

        if species is None:
            if placeholder:
                async with db.conn.execute(
                    "DELETE FROM photo_species_overrides WHERE photo_id=? AND bird_index=? "
                    "AND input_revision=? AND bbox_x1 IS NULL AND bbox_y1 IS NULL "
                    "AND bbox_x2 IS NULL AND bbox_y2 IS NULL",
                    (photo_id, target_bird_index, input_revision),
                ) as cur:
                    if cur.rowcount != 1:
                        raise SpeciesOverrideConflict(
                            "Detection changed; refresh before editing species"
                        )
            elif target_bird_index is not None:
                await db.conn.execute(
                    "DELETE FROM photo_species_overrides WHERE photo_id = ? AND bird_index = ?",
                    (photo_id, target_bird_index),
                )
        else:
            assert target_bird_index is not None
            now = _now_iso()
            bbox_x1 = bbox[0] if bbox else None
            bbox_y1 = bbox[1] if bbox else None
            bbox_x2 = bbox[2] if bbox else None
            bbox_y2 = bbox[3] if bbox else None
            await db.conn.execute(
                "INSERT INTO photo_species_overrides "
                "(photo_id, bird_index, canonical_sci, canonical_zh, canonical_en, "
                " bbox_x1, bbox_y1, bbox_x2, bbox_y2, updated_at, input_revision) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(photo_id, bird_index) DO UPDATE SET "
                "canonical_sci = excluded.canonical_sci, "
                "canonical_zh = excluded.canonical_zh, "
                "canonical_en = excluded.canonical_en, "
                "bbox_x1 = excluded.bbox_x1, "
                "bbox_y1 = excluded.bbox_y1, "
                "bbox_x2 = excluded.bbox_x2, "
                "bbox_y2 = excluded.bbox_y2, "
                "updated_at = excluded.updated_at, input_revision = excluded.input_revision",
                (
                    photo_id,
                    target_bird_index,
                    species["canonical_sci"],
                    species.get("canonical_zh"),
                    species.get("canonical_en"),
                    bbox_x1,
                    bbox_y1,
                    bbox_x2,
                    bbox_y2,
                    now,
                    input_revision,
                ),
            )

    # Invalidate after COMMIT so concurrent archive reads see the committed override.
    archive_cache.invalidate()
    if species is None:
        await logger.ainfo(
            "Species override cleared",
            photo_id=photo_id,
            caller_bird_index=bird_index,
            db_bird_index=target_bird_index,
        )
        return None
    await logger.ainfo(
        "Species override set",
        photo_id=photo_id,
        caller_bird_index=bird_index,
        db_bird_index=target_bird_index,
        canonical_sci=species["canonical_sci"],
        has_bbox=bbox is not None,
    )
    return species


async def list_species_overrides(
    db: Database,
    library_id: str,
    photo_ids: list[str] | None = None,
    *,
    connection: aiosqlite.Connection | None = None,
) -> dict[str, list[SpeciesOverrideRecord]]:
    """Return manual species overrides in a library, grouped by photo_id.

    Each record carries bird_index + bbox（v6 schema 之后写入的会有 bbox；老数据 None）。
    Caller (library.py) uses bbox 做 IoU 匹配新 detections；老数据 fallback 到 bird_index。
    Pass a connection to read these rows in the caller's snapshot.
    """
    if connection is None:
        async with db.read_snapshot() as conn:
            return await list_species_overrides(db, library_id, photo_ids, connection=conn)

    unique_photo_ids: list[str] | None = None
    if photo_ids is not None:
        unique_photo_ids = list(dict.fromkeys(photo_ids))
        if not unique_photo_ids:
            return {}

    out: dict[str, list[SpeciesOverrideRecord]] = {}
    base_sql = (
        "SELECT pso.photo_id, pso.bird_index, pso.canonical_sci, "
        "pso.canonical_zh, pso.canonical_en, "
        "pso.bbox_x1, pso.bbox_y1, pso.bbox_x2, pso.bbox_y2, "
        "(SELECT json_group_array(e.detection_layout) FROM photo_species_override_exclusions e "
        "WHERE e.photo_id=pso.photo_id AND e.bird_index=pso.bird_index) AS excluded_layouts "
        "FROM photo_species_overrides pso "
        "JOIN photos p ON pso.photo_id = p.id "
        "WHERE p.library_id = ? AND pso.input_revision=p.input_revision"
    )

    conn = connection

    async def _collect(sql: str, params: tuple[object, ...]) -> None:
        async with conn.execute(sql, params) as cur:
            async for row in cur:
                photo_id = str(row["photo_id"])
                record: SpeciesOverrideRecord = {
                    "bird_index": int(row["bird_index"]),
                    "canonical_sci": str(row["canonical_sci"]),
                    "canonical_zh": (
                        str(row["canonical_zh"]) if row["canonical_zh"] is not None else None
                    ),
                    "canonical_en": (
                        str(row["canonical_en"]) if row["canonical_en"] is not None else None
                    ),
                    "bbox": _saved_box(row),
                }
                if row["excluded_layouts"] != "[]":
                    record["excluded_layouts"] = frozenset(json.loads(row["excluded_layouts"]))
                out.setdefault(photo_id, []).append(record)

    if unique_photo_ids is None:
        await _collect(base_sql, (library_id,))
    else:
        chunk_size = 500
        for start in range(0, len(unique_photo_ids), chunk_size):
            chunk = unique_photo_ids[start : start + chunk_size]
            placeholders = ",".join("?" for _ in chunk)
            await _collect(
                f"{base_sql} AND pso.photo_id IN ({placeholders})",
                (library_id, *chunk),
            )
    return out
