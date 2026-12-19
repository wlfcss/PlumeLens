"""Selection contract over real SQL/API data, including multi-bird identities."""

from __future__ import annotations

import asyncio
import json
import threading
from pathlib import Path

import pytest
from engine.api.schemas.selection import SelectionQueryRequest
from engine.core.database import Database
from engine.main import create_app
from engine.services.decisions import (
    Decision,
    list_species_overrides,
    set_decision,
    set_species_override,
)
from engine.services.selection import SelectionRevisionConflict, freeze_selection, query_selection
from httpx import ASGITransport, AsyncClient

KING = "sci:Alcedo atthis"
EGRET = "sci:Egretta garzetta"
UNKNOWN = "state:unidentified"
NAMES = {
    KING: ("普通翠鸟", "common kingfisher"),
    EGRET: ("白鹭", "little egret"),
    "sci:Urocissa erythroryncha": ("红嘴蓝鹊", "red-billed blue magpie"),
}


def bird(key: str, *, flying: bool = False, review: bool = False, index: int = 0) -> dict:
    name, english = NAMES.get(key, ("未知鸟", "unknown"))
    kp = {"x": 10, "y": 10, "confidence": 0.9}
    return {
        "bbox": {"x1": index * 100, "y1": 0, "x2": index * 100 + 80, "y2": 80, "confidence": 0.9},
        "pose": {
            **dict.fromkeys(("bill", "crown", "nape", "left_eye", "right_eye"), kp),
            "head_visible": True,
            "eye_visible": True,
            "posture": "flying" if flying else "perched",
        },
        "quality": {"combined": 0.8 - index * 0.1},
        "species": name,
        "species_candidates": [
            {
                "canonical_sci": key[4:] if key != UNKNOWN else "Alcedo atthis",
                "canonical_zh": name,
                "canonical_en": english,
                "confidence": 0.95 if not review else 0.38,
                "recognition_state": "unrecognized"
                if key == UNKNOWN
                else ("uncertain" if review else "recognized"),
            }
        ],
    }


async def seed_photo(
    db: Database,
    tmp: Path,
    photo_id: str,
    grade: str,
    birds: list[dict],
    *,
    scene_id: int | None = None,
    status: str = "done",
    library_id: str = "folder",
) -> None:
    async with db.transaction() as conn:
        await conn.execute(
            "INSERT INTO photos (id, library_id, file_path, file_name, file_size, "
            "file_mtime, file_hash, format, created_at, scene_id) "
            "VALUES (?, ?, ?, ?, 10, ?, ?, 'JPG', ?, ?)",
            (
                photo_id,
                library_id,
                str(tmp / f"{photo_id}.jpg"),
                f"{photo_id}.jpg",
                "2026-11-17T08:00:00",
                f"hash-{photo_id}",
                "2026-11-17T08:00:00",
                scene_id,
            ),
        )
        if status == "done":
            await conn.execute(
                "INSERT INTO analysis_results (id, photo_id, pipeline_version, result_json, "
                "quality_score, grade, bird_count, species, created_at, is_active) "
                "VALUES (?, ?, 'test-v1', ?, 0.8, ?, ?, ?, ?, 1)",
                (
                    f"result-{photo_id}",
                    photo_id,
                    json.dumps({"detections": birds}),
                    grade,
                    len(birds),
                    birds[0]["species"] if birds else None,
                    "2026-11-17T08:00:00",
                ),
            )
        elif status == "failed":
            await conn.execute(
                "INSERT INTO task_queue (id, photo_id, library_id, status, created_at) "
                "VALUES (?, ?, ?, 'dead', '2026-11-17T08:00:00')",
                (f"task-{photo_id}", photo_id, library_id),
            )


@pytest.fixture
async def selection_client(tmp_path: Path):
    app = create_app()
    db = Database(tmp_path / "selection.db")
    await db.connect()
    app.state.db = db
    async with db.transaction() as conn:
        await conn.execute(
            "INSERT INTO libraries (id, display_name, parent_path, root_path, created_at, "
            "last_opened_at) VALUES ('folder', '外拍', ?, ?, 'now', 'now')",
            (str(tmp_path.parent), str(tmp_path)),
        )
    data = [
        ("p1", "select", [bird(KING)]),
        ("p2", "usable", [bird(KING), bird(KING, index=1)]),
        ("p3", "record", [bird(KING, flying=True, review=True)]),
        ("p4", "select", [bird(EGRET, flying=True)]),
        ("p5", "record", [bird("sci:Urocissa erythroryncha")]),
        ("p6", "usable", [bird(KING), bird(EGRET, flying=True, index=1)]),
        ("p7", "reject", [bird(KING, flying=True)]),
        ("p8", "usable", [bird(UNKNOWN, flying=True)]),
        ("p9", "select", [bird(KING, review=True)]),
    ]
    for photo_id, grade, birds in data:
        await seed_photo(db, tmp_path, photo_id, grade, birds)
    await seed_photo(db, tmp_path, "p10", "reject", [], status="failed")
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        yield client, db, tmp_path
    await db.close()


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ({}, {"p1", "p2", "p3", "p4", "p5", "p6", "p8", "p9"}),
        ({"species_keys": [KING]}, {"p1", "p2", "p3", "p6", "p9"}),
        ({"species_keys": [KING, EGRET]}, {"p1", "p2", "p3", "p4", "p6", "p9"}),
        ({"species_keys": [KING], "include_review": False}, {"p1", "p2", "p6"}),
        ({"species_keys": [KING], "only_flying": True}, {"p3"}),
        ({"species_keys": [KING], "only_flying": True, "include_review": False}, set()),
        ({"species_keys": [EGRET], "only_flying": True}, {"p4", "p6"}),
        ({"species_keys": [UNKNOWN], "only_flying": True}, {"p8"}),
        ({"species_keys": [KING], "only_flying": True, "grades": ["reject"]}, {"p7"}),
        ({"only_flying": True, "include_review": False}, {"p3", "p4", "p6", "p8"}),
        ({"include_review": False}, {"p1", "p2", "p3", "p4", "p5", "p6", "p8", "p9"}),
        ({"grades": []}, set()),
        ({"photo_query": "P6"}, {"p6"}),
    ],
)
async def test_membership_and_same_bird_flight(selection_client, body, expected) -> None:
    client, _db, _tmp = selection_client
    response = await client.post("/library/folder/selection/query", json=body)
    assert response.status_code == 200, response.text
    data = response.json()
    assert set(data["matched_photo_ids"]) == expected
    assert data["matched_count"] == len(expected)


async def test_facets_ignore_own_selection_and_deduplicate(selection_client) -> None:
    client, _db, _tmp = selection_client
    first = (await client.post("/library/folder/selection/query", json={})).json()
    second = (
        await client.post("/library/folder/selection/query", json={"species_keys": [KING]})
    ).json()
    assert first["facets"] == second["facets"]
    assert first["projection_revision"] == second["projection_revision"]
    assert (await client.get("/library/folder")).json()["projection_revision"] == (
        first["projection_revision"]
    )
    assert (await client.get("/library/folder?limit=1")).json()["projection_revision"] is None
    facets = {row["key"]: row for row in first["facets"]}
    assert facets[KING]["photo_count"] == 5
    assert facets[KING]["review_photo_count"] == 2
    assert facets[EGRET]["photo_count"] == 2
    assert sum(row["photo_count"] for row in first["facets"]) == 9
    assert "common kingfisher" in facets[KING]["search_aliases"]
    flying = (
        await client.post("/library/folder/selection/query", json={"only_flying": True})
    ).json()
    counts = {row["key"]: row["photo_count"] for row in flying["facets"]}
    assert counts[KING] == 1
    assert counts[EGRET] == 2


async def test_large_summary_stream_preserves_json_and_yields_between_batches(
    selection_client, monkeypatch
) -> None:
    from engine.api.routes import library

    client, _db, _tmp = selection_client
    url = "/library/folder?view=summary&include_selection_snapshot=true"
    buffered = await client.get(url)
    assert buffered.status_code == 200, buffered.text
    assert "content-length" in buffered.headers

    monkeypatch.setattr(library, "_SUMMARY_STREAM_THRESHOLD", 1)
    monkeypatch.setattr(library, "_SUMMARY_ROWS_PER_CHUNK", 3)
    encoded_sizes: list[int] = []
    between_chunks = asyncio.Event()
    between_chunks.set()
    encode = library._encode_summary_rows

    def observe_chunk(rows):
        assert between_chunks.is_set()
        between_chunks.clear()
        asyncio.get_running_loop().call_soon(between_chunks.set)
        encoded_sizes.append(len(rows))
        return encode(rows)

    monkeypatch.setattr(library, "_encode_summary_rows", observe_chunk)
    streamed = await client.get(url)
    assert streamed.status_code == 200, streamed.text
    assert streamed.headers["content-type"] == "application/json"
    assert "content-length" not in streamed.headers
    assert streamed.content == buffered.content
    assert encoded_sizes == [3, 3, 3, 1]

    query = await client.post(
        "/library/folder/selection/query",
        params={"projection_revision": streamed.json()["projection_revision"]},
        json={"species_keys": [KING]},
    )
    live = await client.post("/library/folder/selection/query", json={"species_keys": [KING]})
    assert query.status_code == 200, query.text
    assert live.status_code == 200, live.text
    assert query.json() == live.json()
    assert set(query.json()["matched_photo_ids"]) == {"p1", "p2", "p3", "p6", "p9"}

    page = await client.get("/library/folder?view=summary&limit=3")
    full = await client.get("/library/folder")
    assert "content-length" in page.headers
    assert "content-length" in full.headers
    assert page.json()["projection_revision"] is None
    assert full.json()["projection_revision"] == streamed.json()["projection_revision"]


async def test_summary_batches_keep_one_revision_and_reuse_unchanged_selection_rows(
    selection_client, monkeypatch
) -> None:
    from engine.api.routes import library
    from engine.services import library_summary

    client, db, tmp = selection_client
    await seed_photo(db, tmp, "p11", "select", [bird(KING)], scene_id=1)
    await seed_photo(db, tmp, "p12", "select", [bird(KING)], scene_id=1)
    async with db.transaction() as conn:
        # The larger scene crosses every output batch but is still projected
        # together. Its original positions must survive the scene ordering.
        await conn.execute("UPDATE photos SET scene_id = 1 WHERE id IN ('p1', 'p3', 'p9')")
        await conn.execute("UPDATE photos SET scene_id = 2 WHERE id IN ('p2', 'p4')")
    url = "/library/folder?view=summary&include_selection_snapshot=true"
    cache = client._transport.app.state.selection_projections
    original = (await client.get(url)).json()
    first = next(photo for photo in original["photos"] if photo["id"] == "p1")
    assert first["group_species_latin"] == KING[4:]
    assert first["group_species_total"] == 5
    previous = cache.get("folder", original["projection_revision"])
    assert previous is not None

    monkeypatch.setattr(library, "_SUMMARY_STREAM_THRESHOLD", 1)
    monkeypatch.setattr(library, "_SUMMARY_ROWS_PER_CHUNK", 3)
    monkeypatch.setattr(library_summary, "_SCENE_BATCH_SIZE", 2)
    headers = {"Accept": "application/x-ndjson"}

    def decode(batch_response):
        assert batch_response.status_code == 200
        assert batch_response.headers["content-type"] == "application/x-ndjson"
        frames = [json.loads(line) for line in batch_response.text.splitlines()]
        photos = [photo for batch in frames[1:-1] for photo in batch]
        assert len(photos) == frames[-1]
        return frames[0] | {"photos": photos}

    assert decode(await client.get(url, headers=headers)) == original
    async with db.transaction() as conn:
        await conn.execute(
            "INSERT INTO photo_decisions (photo_id, decision, updated_at) "
            "VALUES ('p1', 'reject', '2026-11-20')"
        )
    current = decode(await client.get(url, headers=headers))
    assert current["projection_revision"] != original["projection_revision"]
    updated = cache.get("folder", current["projection_revision"])
    assert updated is not None
    before_by_id = {photo.id: photo for photo in previous.photos}
    after_by_id = {photo.id: photo for photo in updated.photos}
    assert after_by_id["p1"] is not before_by_id["p1"]
    assert after_by_id["p1"].decision == "reject"
    assert after_by_id["p2"] is before_by_id["p2"]
    endpoint = "/library/folder/selection/query"
    query = {"species_keys": [KING], "sort": "name"}
    live = await client.post(endpoint, json=query)
    pinned = await client.post(
        endpoint, params={"projection_revision": current["projection_revision"]}, json=query
    )
    old = await client.post(
        endpoint, params={"projection_revision": original["projection_revision"]}, json=query
    )
    assert pinned.status_code == old.status_code == live.status_code == 200
    assert pinned.json() == live.json()
    assert "p1" in old.json()["matched_photo_ids"]
    assert "p1" not in pinned.json()["matched_photo_ids"]


async def test_summary_filters_match_full_view_and_review_loads_complete_metadata(
    selection_client,
) -> None:
    client, db, tmp = selection_client
    best = bird(KING, flying=True)
    best["pose"]["tail"] = {"x": 18, "y": 42, "confidence": 0.91}
    best["species_candidates"].append(bird(EGRET)["species_candidates"][0])
    await seed_photo(db, tmp, "review-row", "select", [best, bird(EGRET, index=1)])
    gps = {
        "GPSLatitude": [31, 0, 0],
        "GPSLatitudeRef": "N",
        "GPSLongitude": [121, 0, 0],
        "GPSLongitudeRef": "E",
    }
    exif = {"Make": "Test Camera", "LensModel": "600mm", "FocalLength": 600, "GPSInfo": gps}
    async with db.transaction() as conn:
        await conn.execute(
            "UPDATE photos SET exif_json = ? WHERE id = 'review-row'",
            (json.dumps(exif),),
        )

    summary_response = await client.get(
        "/library/folder?view=summary&include_selection_snapshot=true"
    )
    assert summary_response.status_code == 200, summary_response.text
    summary = summary_response.json()
    full = (await client.get("/library/folder")).json()
    assert summary["projection_revision"] == full["projection_revision"]
    assert [row["id"] for row in summary["photos"]] == [row["id"] for row in full["photos"]]
    compact = next(row for row in summary["photos"] if row["id"] == "review-row")
    assert compact["best_detection"]["pose"]["posture"] == "flying"
    assert compact["best_detection"]["pose"].get("tail") is None
    assert "species_candidates" not in compact["best_detection"]
    assert compact["best_detection"]["candidate_confidence"] == 0.95
    assert (compact.get("exif") or {}).get("Make") is None
    assert (compact.get("exif") or {}).get("FocalLength") == 600
    assert (compact.get("exif") or {}).get("GPSInfo") == gps

    review_response = await client.get("/library/photo/review-row/review")
    assert review_response.status_code == 200, review_response.text
    review = review_response.json()
    assert review["library_id"] == "folder"
    hydrated = review["photo"]
    assert hydrated == next(row for row in full["photos"] if row["id"] == "review-row")
    assert hydrated["review_revision"] == compact["review_revision"]
    assert hydrated["review_revision"]
    assert hydrated["best_detection"]["pose"]["tail"] == best["pose"]["tail"]
    assert hydrated["exif"] == exif
    assert len(hydrated["best_detection"]["species_candidates"]) == 2
    assert (await client.get("/library/photo/missing/review")).status_code == 404

    query = {
        "species_keys": [KING],
        "only_flying": True,
        "include_review": False,
        "sort": "name",
    }
    route = "/library/folder/selection/query"
    pinned = await client.post(
        route, params={"projection_revision": summary["projection_revision"]}, json=query
    )
    live = await client.post(route, json=query)
    assert pinned.status_code == live.status_code == 200
    assert pinned.json() == live.json()
    assert pinned.json()["matched_photo_ids"] == ["review-row"]

    async with db.transaction() as conn:
        await conn.execute(
            "UPDATE photos SET thumb_preview = 'preview/repaired.jpg', city = 'Refreshed city' "
            "WHERE id = 'review-row'"
        )
    refreshed = (await client.get("/library/folder?view=summary")).json()
    assert refreshed["projection_revision"] == summary["projection_revision"]
    display_only = next(row for row in refreshed["photos"] if row["id"] == "review-row")
    assert display_only["review_revision"] != compact["review_revision"]

    # A re-analysis can replace heavy data while retaining the same source revision.
    best["pose"]["tail"]["x"] = 25
    async with db.transaction() as conn:
        await conn.execute(
            "UPDATE analysis_results SET result_json = ? WHERE photo_id = 'review-row'",
            (json.dumps({"detections": [best, bird(EGRET, index=1)]}),),
        )
    replacement = (await client.get("/library/photo/review-row/review")).json()["photo"]
    assert replacement["input_revision"] == hydrated["input_revision"]
    assert replacement["review_revision"] != display_only["review_revision"]
    assert replacement["best_detection"]["pose"]["tail"]["x"] == 25
    with pytest.raises(SelectionRevisionConflict):
        await freeze_selection(
            db, "folder", SelectionQueryRequest(**query), summary["projection_revision"]
        )


async def test_selected_absent_species_is_retained_at_zero(selection_client) -> None:
    client, _db, _tmp = selection_client
    data = (
        await client.post(
            "/library/folder/selection/query",
            json={
                "species_keys": ["sci:Ardea cinerea"],
            },
        )
    ).json()
    assert data["matched_count"] == 0
    assert (
        next(row for row in data["facets"] if row["key"] == "sci:Ardea cinerea")["photo_count"] == 0
    )


async def test_pending_failed_and_no_bird_are_not_unknown_species(selection_client) -> None:
    client, db, tmp = selection_client
    await seed_photo(db, tmp, "pending", "record", [], status="pending")
    await seed_photo(db, tmp, "no-bird", "reject", [])
    all_data = (
        await client.post(
            "/library/folder/selection/query",
            json={
                "include_no_bird": True,
                "include_failed": True,
            },
        )
    ).json()
    assert {"pending", "p10", "no-bird"} <= set(all_data["matched_photo_ids"])
    assert all_data["pending_count"] == all_data["failed_count"] == all_data["no_bird_count"] == 1
    unknown = (
        await client.post(
            "/library/folder/selection/query",
            json={
                "species_keys": [UNKNOWN],
                "include_no_bird": True,
                "include_failed": True,
            },
        )
    ).json()
    assert unknown["matched_photo_ids"] == ["p8"]


async def test_pending_photos_respect_manual_grade_without_inventing_bird_evidence(
    selection_client,
) -> None:
    client, db, tmp = selection_client
    for photo_id in ("pending-rejected", "pending-usable", "pending-unrated"):
        await seed_photo(db, tmp, photo_id, "record", [], status="pending")
    for photo_id, decision in (("pending-rejected", "reject"), ("pending-usable", "usable")):
        response = await client.put(f"/decisions/photo/{photo_id}", json={"decision": decision})
        assert response.status_code == 200, response.text

    for filters, expected in (
        ({}, {"pending-usable", "pending-unrated"}),
        ({"grades": ["reject"]}, {"pending-rejected", "pending-unrated"}),
        ({"grades": ["select"]}, {"pending-unrated"}),
        ({"species_keys": [KING]}, set()),
        ({"only_flying": True}, set()),
    ):
        response = await client.post(
            "/library/folder/selection/query", json={"photo_query": "pending-", **filters}
        )
        assert response.status_code == 200, response.text
        assert set(response.json()["matched_photo_ids"]) == expected


async def test_manual_species_and_grade_override_raw_model(selection_client) -> None:
    client, db, _tmp = selection_client
    await set_species_override(
        db,
        "p8",
        0,
        {
            "canonical_sci": "Alcedo atthis",
            "canonical_zh": "普通翠鸟",
            "canonical_en": None,
        },
    )
    await set_decision(db, "p7", Decision.SELECT)
    unknown = await query_selection(db, "folder", SelectionQueryRequest(species_keys=[UNKNOWN]))
    assert "p8" not in unknown.matched_photo_ids
    king = (
        await client.post(
            "/library/folder/selection/query",
            json={
                "species_keys": [KING],
                "include_review": False,
            },
        )
    ).json()
    assert {"p7", "p8"} <= set(king["matched_photo_ids"])
    # A source replacement must not apply a previous input's manual boxes.
    async with db.transaction() as conn:
        await conn.execute("UPDATE photos SET input_revision = 1 WHERE id = 'p8'")
        await conn.execute("UPDATE analysis_results SET input_revision = 1 WHERE photo_id = 'p8'")
    restored = await query_selection(db, "folder", SelectionQueryRequest(species_keys=[UNKNOWN]))
    assert "p8" in restored.matched_photo_ids


@pytest.mark.parametrize("uncertain", [False, True])
async def test_full_scene_consensus_precedes_filter_and_matches_library(
    selection_client, uncertain
):
    client, db, tmp = selection_client
    for index in range(1, 4):
        await seed_photo(db, tmp, f"c{index}", "select", [bird(EGRET)], scene_id=22)
    await seed_photo(db, tmp, "c4", "select", [bird(KING, review=uncertain)], scene_id=22)
    rows = (await client.get("/library/folder")).json()["photos"]
    current = next(photo for photo in rows if photo["id"] == "c4")
    assert current["species_source"] == ("group_consensus" if uncertain else "conflict")
    key = EGRET if uncertain else KING
    response = (
        await client.post(
            "/library/folder/selection/query",
            json={
                "species_keys": [key],
                "photo_query": "c4",
                "include_review": False,
            },
        )
    ).json()
    assert response["matched_photo_ids"] == (["c4"] if uncertain else [])
    # Fetching just this photo still expands the same whole scene.
    index = next(i for i, photo in enumerate(rows) if photo["id"] == "c4")
    page = (await client.get(f"/library/folder?limit=1&offset={index}")).json()["photos"][0]
    assert page["species_source"] == current["species_source"]
    review = (await client.get("/library/photo/c4/review")).json()["photo"]
    assert review == current


async def test_topk_other_candidates_do_not_create_membership(selection_client) -> None:
    client, db, tmp = selection_client
    detection = bird(KING)
    detection["species_candidates"].append(bird(EGRET)["species_candidates"][0])
    await seed_photo(db, tmp, "topk", "select", [detection])
    data = (
        await client.post(
            "/library/folder/selection/query",
            json={
                "species_keys": [EGRET],
                "photo_query": "topk",
            },
        )
    ).json()
    assert data["matched_count"] == 0


async def test_consensus_manual_vote_metadata_is_shared_by_summary_review_and_export(
    selection_client,
) -> None:
    client, db, tmp = selection_client
    for photo_id in ("a-manual", "b-vote", "c-vote"):
        await seed_photo(db, tmp, photo_id, "select", [bird(KING)], scene_id=83)
    await seed_photo(db, tmp, "z-follower", "select", [bird(EGRET, review=True)], scene_id=83)
    await set_species_override(
        db,
        "a-manual",
        0,
        {"canonical_sci": "Alcedo atthis", "canonical_zh": "普通翠鸟", "canonical_en": None},
    )
    full = (await client.get("/library/folder")).json()
    summary = (
        await client.get("/library/folder?view=summary&include_selection_snapshot=true")
    ).json()
    assert summary["projection_revision"] == full["projection_revision"]
    follower = next(row for row in summary["photos"] if row["id"] == "z-follower")
    assert follower["species_source"] == "group_consensus"
    review = (await client.get("/library/photo/z-follower/review")).json()["photo"]
    assert review["review_revision"] == follower["review_revision"]
    assert review["best_detection"]["species_english"] == "common kingfisher"
    query = {"species_keys": [KING], "photo_query": "common kingfisher"}
    selected = await client.post(
        "/library/folder/selection/query",
        params={"projection_revision": summary["projection_revision"]},
        json=query,
    )
    assert selected.status_code == 200, selected.text
    assert "z-follower" in selected.json()["matched_photo_ids"]
    frozen = await freeze_selection(
        db, "folder", SelectionQueryRequest(**query), summary["projection_revision"]
    )
    assert "z-follower" in frozen.photo_ids


async def test_manual_species_english_survives_replaced_raw_candidates(selection_client) -> None:
    client, db, _tmp = selection_client
    await set_species_override(
        db,
        "p1",
        0,
        {
            "canonical_sci": "Egretta garzetta",
            "canonical_zh": "白鹭",
            "canonical_en": "Little egret manual confirmation",
        },
    )
    # p1's original TopK still only contains kingfisher. Its effective English
    # metadata must come from the override, not from that superseded model.
    detail = (await client.get("/library/folder")).json()
    photo = next(photo for photo in detail["photos"] if photo["id"] == "p1")
    assert photo["best_detection"]["species_english"] == "Little egret manual confirmation"
    data = (
        await client.post(
            "/library/folder/selection/query",
            json={
                "species_keys": [EGRET],
                "photo_query": "manual confirmation",
            },
        )
    ).json()
    assert data["matched_photo_ids"] == ["p1"]
    egret = next(facet for facet in data["facets"] if facet["key"] == EGRET)
    assert "Little egret manual confirmation" in egret["search_aliases"]


async def test_freeze_and_revision_guard(selection_client) -> None:
    _client, db, _tmp = selection_client
    query = SelectionQueryRequest(species_keys=[KING])
    preview = await query_selection(db, "folder", query)
    snapshot = await freeze_selection(db, "folder", query, preview.projection_revision)
    assert snapshot.photo_ids == tuple(preview.matched_photo_ids)
    assert all(photo.file_hash and photo.input_revision == 0 for photo in snapshot.photos)
    await set_species_override(
        db,
        "p1",
        0,
        {
            "canonical_sci": "Egretta garzetta",
            "canonical_zh": "白鹭",
            "canonical_en": None,
        },
    )
    assert next(photo for photo in snapshot.photos if photo.id == "p1").species_latin == (
        "Alcedo atthis"
    )
    with pytest.raises(SelectionRevisionConflict):
        await freeze_selection(db, "folder", query, preview.projection_revision)
    new_preview = await query_selection(db, "folder", query)
    assert "p1" not in new_preview.matched_photo_ids
    async with db.transaction() as conn:
        await conn.execute("UPDATE photos SET input_revision = input_revision + 1 WHERE id = 'p2'")
    assert (await query_selection(db, "folder", query)).projection_revision != (
        new_preview.projection_revision
    )


async def test_selection_stays_on_the_requested_detail_revision(selection_client) -> None:
    client, db, _tmp = selection_client
    detail_url = "/library/folder?include_selection_snapshot=true"
    selection_url = "/library/folder/selection/query"
    body = {"species_keys": [KING], "sort": "name"}
    detail = (await client.get(detail_url)).json()
    revision = detail["projection_revision"]
    before = (await client.post(selection_url, json=body)).json()
    assert before["projection_revision"] == revision
    assert before["matched_photo_ids"] == ["p1", "p2", "p3", "p6", "p9"]

    await set_decision(db, "p1", Decision.REJECT)
    newer_detail = (await client.get(detail_url)).json()
    latest = (await client.post(selection_url, json=body)).json()
    assert latest["matched_photo_ids"] == ["p2", "p3", "p6", "p9"]
    assert latest["projection_revision"] == newer_detail["projection_revision"] != revision
    assert next(f["photo_count"] for f in latest["facets"] if f["key"] == KING) == 4

    pinned = await client.post(selection_url, params={"projection_revision": revision}, json=body)
    assert pinned.status_code == 200, pinned.text
    assert pinned.json() == before
    with pytest.raises(SelectionRevisionConflict):
        await freeze_selection(db, "folder", SelectionQueryRequest(**body), revision)

    await set_decision(db, "p2", Decision.REJECT)
    third = (await client.get(detail_url)).json()
    assert third["projection_revision"] not in {revision, latest["projection_revision"]}
    expired = await client.post(selection_url, params={"projection_revision": revision}, json=body)
    assert expired.status_code == 409
    assert expired.json() == {"detail": "Selection snapshot expired"}


@pytest.mark.parametrize("view", ["summary", "full"])
async def test_pinned_batch_checks_requested_rows_against_selection(selection_client, view):
    client, db, tmp = selection_client
    detail = (await client.get("/library/folder?view=summary&include_selection_snapshot=1")).json()
    url = f"/library/folder/photos/batch?projection_revision={detail['projection_revision']}"
    body = {"photo_ids": ["p2", "p1", "p2"], "view": view}
    async with db.transaction() as conn:
        await conn.execute("UPDATE photos SET city='Updated' WHERE id='p2'")
    batch = await client.post(url, json=body)
    assert batch.status_code == 200
    assert [row["id"] for row in batch.json()["photos"]] == ["p2", "p1"]
    assert batch.json()["photos"][0]["city"] == "Updated"

    await set_decision(db, "p1", Decision.REJECT)
    assert (await client.post(url, json=body)).status_code == 409
    assert (await client.post(url, json={"photo_ids": ["p2"]})).status_code == 200
    await seed_photo(db, tmp, "new", "select", [bird(KING)])
    assert (await client.post(url, json={"photo_ids": ["new"]})).status_code == 409
    async with db.transaction() as conn:
        await conn.execute("DELETE FROM photos WHERE id='p2'")
    assert (await client.post(url, json={"photo_ids": ["p2"]})).status_code == 409


async def test_replaced_input_does_not_inherit_failure_or_species(selection_client):
    client, db, _tmp = selection_client
    await set_decision(db, "p10", Decision.USABLE)
    async with db.transaction() as conn:
        await conn.execute("UPDATE task_queue SET error_message='broken data stream'")
        await conn.execute("UPDATE photos SET input_revision=1 WHERE id='p10'")
    review = (await client.get("/library/photo/p10/review")).json()["photo"]
    assert review["analysis_status"] == "pending"
    assert review["analysis_error"] is None and review["analysis_error_code"] is None
    assert review["decision"] == "usable"
    result = await query_selection(db, "folder", SelectionQueryRequest())
    assert result.pending_count == 1 and result.failed_count == 0
    assert "p10" in result.matched_photo_ids


async def test_rejected_detection_cannot_leak_denormalized_species(selection_client):
    client, db, _tmp = selection_client
    async with db.transaction() as conn:
        await conn.execute("UPDATE analysis_results SET species='旧鸟种' WHERE photo_id='p8'")
    row = (await client.get("/library/photo/p8/review")).json()["photo"]
    assert row["species_source"] == "none"
    assert row["species"] is None and row["best_detection"]["species"] is None
    result = await query_selection(db, "folder", SelectionQueryRequest(photo_query="旧鸟种"))
    assert result.matched_photo_ids == []


async def test_overlapping_detections_keep_separate_manual_species(selection_client):
    client, db, tmp = selection_client
    first, second = bird(KING), bird(KING, index=1, flying=True)
    second["bbox"].update(x1=40, x2=120)  # IoU = 1/3, a valid match for either bird.
    await seed_photo(db, tmp, "overlap", "select", [first, second])
    route = "/decisions/photo/overlap/species"
    review = "/library/photo/overlap/review"

    async def identities():
        photo = (await client.get(review)).json()["photo"]
        return [(d["species_latin"], d["manual_species"]) for d in photo["detections"]]

    body = {"canonical_sci": EGRET[4:], "bbox": second["bbox"]}
    assert (await client.put(f"{route}/1", json=body)).status_code == 200
    assert await identities() == [(KING[4:], False), (EGRET[4:], True)]
    query = SelectionQueryRequest(species_keys=[EGRET], only_flying=True, photo_query="overlap")
    assert (await query_selection(db, "folder", query)).matched_photo_ids == ["overlap"]
    other = {"canonical_sci": "Ardea alba", "bbox": first["bbox"]}
    assert (await client.put(f"{route}/0", json=other)).status_code == 200
    assert await identities() == [("Ardea alba", True), (EGRET[4:], True)]
    async with db.transaction() as conn:
        await conn.execute(
            "UPDATE analysis_results SET result_json=? WHERE photo_id='overlap'",
            (json.dumps({"detections": [second, first]}),),
        )
    assert await identities() == [(EGRET[4:], True), ("Ardea alba", True)]
    clear = {"canonical_sci": None, "bbox": first["bbox"]}
    assert (await client.put(f"{route}/1", json=clear)).status_code == 200
    assert await identities() == [(EGRET[4:], True), (KING[4:], False)]
    assert (await client.put(f"{route}/1", json=clear)).status_code == 200
    assert await identities() == [(EGRET[4:], True), (KING[4:], False)]


@pytest.mark.parametrize("edit_first", [False, True])
async def test_shifted_overlapping_birds_keep_their_own_overrides(selection_client, edit_first):
    client, db, tmp = selection_client
    birds = [bird(KING), bird(KING, index=1)]
    for detection, x in zip(birds, [30, 90], strict=True):
        detection["bbox"].update(x1=x, x2=x + 100)
    await seed_photo(db, tmp, "shift", "select", birds)
    route = "/decisions/photo/shift/species"

    async def write(index, species):
        body = {"canonical_sci": species, "bbox": birds[index]["bbox"], "input_revision": 0}
        assert (await client.put(f"{route}/{index}", json=body)).status_code == 200

    async def identities():
        review = (await client.get("/library/photo/shift/review")).json()["photo"]
        return [(d["species_latin"], d["manual_species"]) for d in review["detections"]]

    await write(0, "Ardea alba")
    await write(1, EGRET[4:])
    for detection, x in zip(birds, [0, 55], strict=True):
        detection["bbox"].update(x1=x, x2=x + 100)
    async with db.transaction() as conn:
        await conn.execute(
            "UPDATE analysis_results SET result_json=? WHERE photo_id='shift'",
            (json.dumps({"detections": birds}),),
        )
    assert await identities() == [("Ardea alba", True), (EGRET[4:], True)]
    if edit_first:
        await write(1, "Ardea cinerea")
        assert await identities() == [("Ardea alba", True), ("Ardea cinerea", True)]
    await write(1, None)
    assert await identities() == [("Ardea alba", True), (KING[4:], False)]
    await write(1, None)
    assert await identities() == [("Ardea alba", True), (KING[4:], False)]


@pytest.mark.parametrize("old_x", [50, 60])
@pytest.mark.parametrize("edit_before_clear", [False, True])
async def test_a_hidden_override_cannot_displace_or_replace_a_reviewed_bird(
    selection_client, old_x, edit_before_clear
):
    client, db, tmp = selection_client
    route = "/decisions/photo/crowded/species"
    birds = [bird(KING), bird(KING, index=1)]

    def move(positions):
        for detection, (x, y) in zip(birds, positions, strict=True):
            detection["bbox"].update(x1=x, y1=y, x2=x + 100, y2=y + 100)
        return [d["bbox"].copy() for d in birds]

    async def reanalyze():
        async with db.transaction() as conn:
            await conn.execute(
                "UPDATE analysis_results SET result_json=? WHERE photo_id='crowded'",
                (json.dumps({"detections": birds}),),
            )

    async def manual_names():
        row = (await client.get("/library/photo/crowded/review")).json()["photo"]
        return [d["species_latin"] if d["manual_species"] else None for d in row["detections"]]

    original = [(old_x, 0), (60, 48)]
    old_boxes = move(original)
    await seed_photo(db, tmp, "crowded", "select", birds)
    for index, name in enumerate(["Ardea alba", "Ardea cinerea"]):
        response = await client.put(
            f"{route}/{index}", json={"bbox": old_boxes[index], "canonical_sci": name}
        )
        assert response.status_code == 200
    assert await manual_names() == ["Ardea alba", "Ardea cinerea"]
    boxes = move([(60, 0), (110, 0)])
    await reanalyze()
    assert await manual_names() == ["Ardea alba", None]
    body = {"bbox": boxes[0], "canonical_sci": None, "input_revision": 0}
    if old_x == 60:
        stale = await client.put(f"{route}/0", json=body | {"reviewed_boxes": old_boxes})
        assert stale.status_code == 409
        assert await manual_names() == ["Ardea alba", None]
    if edit_before_clear:
        result = await client.put(f"{route}/0", json=body | {"canonical_sci": EGRET[4:]})
        assert result.status_code == 200
        assert await manual_names() == [EGRET[4:], None]
    for _ in range(2):
        assert (await client.put(f"{route}/0", json=body)).status_code == 200
        assert await manual_names() == [None, None]
        await db.close()
        await db.connect()
        assert await manual_names() == [None, None]
    move(original)
    await reanalyze()
    assert await manual_names() == [None, "Ardea cinerea"]
    async with db.transaction() as conn:
        await conn.execute("DELETE FROM photos WHERE id='crowded'")
        async with conn.execute("SELECT * FROM photo_species_override_exclusions") as cur:
            assert not await cur.fetchall()


@pytest.mark.parametrize(
    ("original", "singletons"), [([0, 45, 90], [0, 90]), ([0, 80, 160], [28, 132])]
)
async def test_hidden_override_survives_clears_in_multiple_layouts(
    selection_client, original, singletons
):
    client, db, tmp = selection_client
    route = "/decisions/photo/trio/species"

    def detections(xs):
        birds = [bird(KING, index=i) for i in range(len(xs))]
        for detection, x in zip(birds, xs, strict=True):
            detection["bbox"].update(x1=x, x2=x + 100, y2=100)
        return birds

    async def reanalyze(xs):
        async with db.transaction() as conn:
            await conn.execute(
                "UPDATE analysis_results SET result_json=?,bird_count=? WHERE photo_id='trio'",
                (json.dumps({"detections": detections(xs)}), len(xs)),
            )

    async def manual_names():
        row = (await client.get("/library/photo/trio/review")).json()["photo"]
        return [d["species_latin"] if d["manual_species"] else None for d in row["detections"]]

    async def write(xs, index, name):
        boxes = [d["bbox"] for d in detections(xs)]
        body = {"canonical_sci": name, "bbox": boxes[index], "reviewed_boxes": boxes}
        response = await client.put(f"{route}/{index}", json=body)
        assert response.status_code == 200, response.text

    await seed_photo(db, tmp, "trio", "select", detections(original))
    for i, name in enumerate(["A", "B", "C"]):
        await write(original, i, name)
    assert await manual_names() == ["A", "B", "C"]
    for x, name in zip(singletons, ["A", "C"], strict=True):
        await reanalyze([x])
        assert await manual_names() == [name]
        await write([x], 0, None)
        assert await manual_names() == [None]

    await db.close()
    await db.connect()
    for x in singletons:
        await reanalyze([x])
        assert await manual_names() == [None]
        await write([x], 0, None)
        assert await manual_names() == [None]
    assert len((await list_species_overrides(db, "folder"))["trio"]) == 1
    await reanalyze(original)
    assert await manual_names() == [None, "B", None]
    await write(original, 1, "B2")
    for x in singletons:
        await reanalyze([x])
        assert await manual_names() == [None]
    await reanalyze(original)
    assert await manual_names() == [None, "B2", None]


@pytest.mark.parametrize(
    "invalid",
    [
        {"y1": 10, "x2": 80, "y2": 90},
        {"x1": 30, "y1": 10, "x2": 30, "y2": 90},
        {"x1": 30, "y1": None, "x2": 80, "y2": 90},
    ],
)
async def test_invalid_neighbor_uses_same_placeholder_for_review_and_write(
    selection_client, invalid
):
    client, db, tmp = selection_client
    birds = [bird(KING) | {"bbox": invalid}, bird(KING, index=1)]
    await seed_photo(db, tmp, "mixed", "select", birds)
    review = "/library/photo/mixed/review"
    route = "/decisions/photo/mixed/species"
    row = (await client.get(review)).json()["photo"]
    boxes = [d["bbox"] for d in row["detections"]]
    assert [boxes[0][k] for k in ("x1", "y1", "x2", "y2")] == [0, 0, 0, 0]
    body = {"canonical_sci": EGRET[4:], "reviewed_boxes": boxes, "input_revision": 0}
    for bbox in (boxes[0], None):
        assert (await client.put(f"{route}/0", json=body | {"bbox": bbox})).status_code == 409
    assert (await client.put(f"{route}/1", json=body | {"bbox": boxes[1]})).status_code == 200
    saved = (await client.get(review)).json()["photo"]["detections"]
    assert [d["manual_species"] for d in saved] == [False, True]
    assert saved[1]["species_latin"] == EGRET[4:]


async def test_clear_legacy_override_with_review_placeholder(selection_client):
    client, db, tmp = selection_client
    detection = bird(KING)
    del detection["bbox"]
    await seed_photo(db, tmp, "legacy", "select", [detection])
    await set_species_override(
        db, "legacy", 0, {"canonical_sci": EGRET[4:], "canonical_zh": None, "canonical_en": None}
    )
    review = "/library/photo/legacy/review"
    row = (await client.get(review)).json()["photo"]["detections"][0]
    assert row["manual_species"]
    bbox = {key: row["bbox"][key] for key in ("x1", "y1", "x2", "y2")}
    assert all(value == 0 for value in bbox.values())
    url = "/decisions/photo/legacy/species/0"
    body = {"canonical_sci": None, "bbox": bbox}
    assert (await client.put(url, json=body)).status_code == 409
    assert (await client.put(url, json=body | {"input_revision": 1})).status_code == 409
    body["input_revision"] = 0
    assert (await client.put(url, json=body | {"canonical_sci": "Ardea alba"})).status_code == 409
    assert (await client.put("/decisions/photo/legacy/species/1", json=body)).status_code == 409
    assert (await client.put(url, json=body)).status_code == 200
    assert not (await client.get(review)).json()["photo"]["detections"][0]["manual_species"]
    assert (await client.put(url, json=body)).status_code == 409


async def test_placeholder_cannot_clear_boxed_or_stale_overrides(selection_client):
    client, db, _tmp = selection_client
    url = "/decisions/photo/p1/species/0"
    body = {"canonical_sci": EGRET[4:], "bbox": bird(KING)["bbox"], "input_revision": 0}
    assert (await client.put(url, json=body)).status_code == 200
    clear = {"canonical_sci": None, "bbox": dict.fromkeys(body["bbox"], 0), "input_revision": 0}
    assert (await client.put(url, json=clear)).status_code == 409
    detection = bird(KING)
    del detection["bbox"]
    async with db.transaction() as conn:
        await conn.execute(
            "UPDATE analysis_results SET result_json=? WHERE photo_id='p1'",
            (json.dumps({"detections": [detection]}),),
        )
    assert (await client.put(url, json=clear)).status_code == 409
    async with db.transaction() as conn:
        await conn.execute(
            "UPDATE photo_species_overrides SET bbox_x1=NULL, bbox_y1=NULL, bbox_x2=NULL, "
            "bbox_y2=NULL, input_revision=1 WHERE photo_id='p1'"
        )
    assert (await client.put(url, json=clear)).status_code == 409
    async with (
        db.read_snapshot() as conn,
        conn.execute(
            "SELECT canonical_sci FROM photo_species_overrides WHERE photo_id='p1'"
        ) as cur,
    ):
        assert [row[0] for row in await cur.fetchall()] == [EGRET[4:]]


async def test_species_write_rejects_stale_detection_and_input(selection_client):
    client, db, _tmp = selection_client
    url = "/decisions/photo/p6/species/0"
    body = {"canonical_sci": "Ardea alba", "bbox": bird(KING)["bbox"], "input_revision": 0}
    assert (await client.put(url, json=body)).status_code == 200
    stale = body | {"canonical_sci": None, "bbox": bird(KING, index=1)["bbox"]}
    assert (await client.put(url, json=stale)).status_code == 409
    async with db.transaction() as conn:
        await conn.execute("UPDATE photos SET input_revision=1 WHERE id='p6'")
    assert (await client.put(url, json=body)).status_code == 409
    async with db.transaction() as conn:
        await conn.execute("UPDATE analysis_results SET input_revision=1 WHERE photo_id='p6'")
    assert (await client.put(url, json=body)).status_code == 409
    assert (await client.put(url, json=body | {"input_revision": 1})).status_code == 200
    async with (
        db.read_snapshot() as conn,
        conn.execute(
            "SELECT input_revision FROM photo_species_overrides WHERE photo_id='p6' ORDER BY 1"
        ) as cur,
    ):
        assert [row[0] for row in await cur.fetchall()] == [0, 1]


async def test_offset_without_limit_keeps_scene_context_but_never_pins_partial_library(
    selection_client, monkeypatch
):
    from engine.api.routes import library

    client, db, tmp = selection_client
    for index in range(4):
        await seed_photo(
            db, tmp, f"z{index}", "select", [bird(KING, review=index == 3)], scene_id=8
        )
    original = (await client.get("/library/folder?view=summary")).json()
    expected = original["photos"][-1]
    assert expected["id"] == "z3" and expected["species_source"] == "group_consensus"
    monkeypatch.setattr(library, "_SUMMARY_STREAM_THRESHOLD", 1)
    url = "/library/folder?view=summary&include_selection_snapshot=1&offset=13"
    for accept in ("application/json", "application/x-ndjson"):
        response = await client.get(url, headers={"Accept": accept})
        page = response.json()
        assert page["photos"] == [expected]
        assert page["photo_total"] == 14 and page["photo_offset"] == 13
        assert page["projection_revision"] is None and page["next_offset"] is None


async def test_detail_counts_and_page_rows_share_sql_snapshot(selection_client, monkeypatch):
    from engine.api.routes import library

    client, db, _tmp = selection_client
    sync_status = library._sync_library_path_status

    async def delete_during_path_check(database, row):
        async with db.transaction() as conn:
            await conn.execute("DELETE FROM photos WHERE id='p9'")
        return await sync_status(database, row)

    monkeypatch.setattr(library, "_sync_library_path_status", delete_during_path_check)
    page = (await client.get("/library/folder?limit=1&offset=9")).json()
    assert page["next_offset"] is None
    assert page["photo_total"] == 9 + len(page["photos"])
    assert page["library"]["analyzed_count"] == page["photo_total"] - 1


async def test_capture_time_preserves_iso_and_prevents_distant_scene_consensus(selection_client):
    client, db, tmp = selection_client
    for index, time in enumerate(
        [
            "2026-11-17T08:15:00Z",
            "2026:11:17 08:01:00+00:00",
            "0000:00:00 00:00:00",
            "2026-11-17T08:00:02+00:00",
        ]
    ):
        await seed_photo(
            db, tmp, f"time{index}", "select", [bird(KING, review=index == 3)], scene_id=72
        )
        async with db.transaction() as conn:
            await conn.execute(
                "UPDATE photos SET file_mtime='2026-11-17T08:00:00Z', exif_json=? WHERE id=?",
                (json.dumps({"DateTimeOriginal": time}), f"time{index}"),
            )
    rows = (await client.get("/library/folder")).json()["photos"]
    times = [photo for photo in rows if photo["id"].startswith("time")]
    assert times[0]["shot_at"] == "2026-11-17T08:15:00Z"
    assert times[1]["shot_at"] == "2026-11-17T08:01:00+00:00"
    assert times[2]["shot_at"] == "2026-11-17T08:00:00Z"
    assert times[3]["species_source"] == "model_unconfirmed"
    query = SelectionQueryRequest(photo_query="time", max_per_group=1)
    preview = await query_selection(db, "folder", query)
    assert preview.matched_photo_ids == ["time2"]
    snapshot = await freeze_selection(db, "folder", query, preview.projection_revision)
    assert snapshot.photo_ids == ("time2",)


@pytest.mark.parametrize("accept", ["application/json", "application/x-ndjson"])
async def test_late_projection_cannot_restore_deleted_library(
    selection_client, monkeypatch, accept
):
    from engine.api.routes import library

    client, db, _tmp = selection_client
    cache = client._transport.app.state.selection_projections
    monkeypatch.setattr(library, "_SUMMARY_STREAM_THRESHOLD", 1)

    async def delete_after_read(database, summary):
        async with db.transaction() as conn:
            await conn.execute("DELETE FROM libraries WHERE id='folder'")
        cache.discard_library("folder")
        return summary.status

    monkeypatch.setattr(library, "_sync_library_path_status", delete_after_read)
    response = await client.get(
        "/library/folder?view=summary&include_selection_snapshot=1", headers={"Accept": accept}
    )
    assert cache.latest("folder") is None
    assert response.status_code == 409


async def test_selection_reads_committed_state_while_writer_is_open(selection_client) -> None:
    client, db, _tmp = selection_client
    selection_url = "/library/folder/selection/query"
    body = {"species_keys": [KING], "grades": ["select"], "sort": "name"}
    before = (await client.post(selection_url, json=body)).json()
    written = asyncio.Event()
    finish = asyncio.Event()

    async def writer() -> None:
        async with db.transaction():
            await set_decision(db, "p1", Decision.REJECT)
            written.set()
            await finish.wait()

    task = asyncio.create_task(writer())
    try:
        await asyncio.wait_for(written.wait(), timeout=2)
        response = await asyncio.wait_for(client.post(selection_url, json=body), timeout=2)
        assert response.status_code == 200, response.text
        assert response.json() == before
    finally:
        finish.set()
        await task

    after = (await client.post(selection_url, json=body)).json()
    assert before["matched_photo_ids"] == ["p1", "p9"]
    assert after["matched_photo_ids"] == ["p9"]
    assert after["projection_revision"] != before["projection_revision"]
    detail = (await client.get("/library/folder")).json()
    assert detail["projection_revision"] == after["projection_revision"]


async def test_query_is_read_only_and_folder_scoped(selection_client) -> None:
    client, db, tmp = selection_client
    async with db.transaction() as conn:
        await conn.execute(
            "INSERT INTO libraries (id, display_name, parent_path, root_path, created_at, "
            "last_opened_at) VALUES ('other', '其他', ?, ?, 'now', 'now')",
            (str(tmp), str(tmp / "other")),
        )
    await seed_photo(db, tmp, "foreign", "select", [bird(KING)], library_id="other")
    before = db.conn.total_changes
    response = await client.post("/library/folder/selection/query", json={})
    assert response.status_code == 200
    assert "foreign" not in response.json()["matched_photo_ids"]
    assert db.conn.total_changes == before
    assert (await client.post("/library/missing/selection/query", json={})).status_code == 404


async def test_projection_releases_write_lock_and_retains_sql_snapshot(
    selection_client, monkeypatch
) -> None:
    from engine.services import library_projection

    _client, db, _tmp = selection_client
    entered = threading.Event()
    released = threading.Event()
    original = library_projection.project_library_photos

    def blocked_projection(*args):
        entered.set()
        assert released.wait(5), "Projection test was not released"
        return original(*args)

    monkeypatch.setattr(library_projection, "project_library_photos", blocked_projection)
    task = asyncio.create_task(
        query_selection(db, "folder", SelectionQueryRequest(species_keys=[KING], grades=["select"]))
    )
    try:
        assert await asyncio.to_thread(entered.wait, 5)
        # All SQL inputs precede this later write. CPU projection must neither
        # hold the write lock nor observe a mixture of those two revisions.
        await asyncio.wait_for(set_decision(db, "p1", Decision.REJECT), timeout=2)
    finally:
        released.set()
    before = await task
    assert "p1" in before.matched_photo_ids
    after = await query_selection(
        db, "folder", SelectionQueryRequest(species_keys=[KING], grades=["select"])
    )
    assert "p1" not in after.matched_photo_ids
    assert before.projection_revision != after.projection_revision


async def test_archive_projection_cannot_cache_another_tasks_uncommitted_grade(selection_client):
    from engine.api.routes.archive import _load_geo_photos

    _client, db, _tmp = selection_client
    entered = asyncio.Event()
    release = asyncio.Event()

    async def rollback_writer():
        try:
            async with db.transaction():
                await set_decision(db, "p1", Decision.REJECT)
                entered.set()
                await release.wait()
                raise RuntimeError("Rollback only this writer")
        except RuntimeError:
            pass

    writer = asyncio.create_task(rollback_writer())
    await entered.wait()
    reader = asyncio.create_task(_load_geo_photos(db, "p.library_id=?", ("folder",)))
    try:
        await asyncio.sleep(0.02)
        if reader.done():
            # Non-blocking WAL snapshot read may complete immediately, but it
            # must observe only committed state (never the uncommitted reject).
            assert "p1" in {photo.photo.id for photo in reader.result()}
    finally:
        release.set()
    await writer
    photos = await reader
    assert "p1" in {photo.photo.id for photo in photos}


@pytest.mark.parametrize(
    "body",
    [
        {"species_keys": ["翠鸟"]},
        {"species_keys": ["sci:"]},
        {"species_keys": ["state:no-bird"]},
        {"grades": ["精选"]},
        {"unexpected_filter": True},
        {"sort": "random"},
    ],
)
async def test_invalid_filters_are_rejected(selection_client, body) -> None:
    client, _db, _tmp = selection_client
    assert (await client.post("/library/folder/selection/query", json=body)).status_code == 422


async def test_score_sort_prioritizes_effective_grade_and_stable_tiebreakers_through_freeze(
    selection_client,
) -> None:
    client, db, tmp = selection_client
    burst_rows = [
        ("b-auto-high", "usable", 0.85, "2026-11-17T08:10:00+00:00", "BURST_0001.JPG"),
        ("b-manual-up", "record", 0.62, "2026-11-17T08:10:01+00:00", "BURST_0002.JPG"),
        ("b-tie-late", "usable", 0.75, "2026-11-17T08:10:03+00:00", "BURST_0003.JPG"),
        ("b-tie-early", "usable", 0.75, "2026-11-17T16:10:02+08:00", "BURST_0009.JPG"),
        ("b-tie-name-b", "usable", 0.75, "2026-11-17T08:10:03+00:00", "BURST_0004.JPG"),
        ("b-tie-id-b", "usable", 0.75, "2026-11-17T08:10:03+00:00", "BURST_0003.JPG"),
    ]
    async with db.transaction() as conn:
        for photo_id, grade, score, shot_at, file_name in burst_rows:
            await conn.execute(
                "INSERT INTO photos (id, library_id, file_path, file_name, file_size, "
                "file_mtime, file_hash, format, created_at, scene_id) "
                "VALUES (?, 'folder', ?, ?, 10, ?, ?, 'JPG', ?, 77)",
                (
                    photo_id,
                    str(tmp / f"{photo_id}.jpg"),
                    file_name,
                    shot_at,
                    f"hash-{photo_id}",
                    shot_at,
                ),
            )
            await conn.execute(
                "INSERT INTO analysis_results (id, photo_id, pipeline_version, result_json, "
                "quality_score, grade, bird_count, species, created_at, is_active) "
                "VALUES (?, ?, 'test-v1', ?, ?, ?, 1, '普通翠鸟', ?, 1)",
                (
                    f"result-{photo_id}",
                    photo_id,
                    json.dumps({"detections": [bird(KING)]}),
                    score,
                    grade,
                    shot_at,
                ),
            )
    await set_decision(db, "b-manual-up", Decision.SELECT)

    full_query = {"photo_query": "BURST_", "sort": "score"}
    full_response = await client.post("/library/folder/selection/query", json=full_query)
    assert full_response.status_code == 200, full_response.text
    full_data = full_response.json()
    expected_full = [
        "b-manual-up",
        "b-auto-high",
        "b-tie-early",
        "b-tie-id-b",
        "b-tie-late",
        "b-tie-name-b",
    ]
    assert full_data["matched_photo_ids"] == expected_full
    frozen_full = await freeze_selection(
        db,
        "folder",
        SelectionQueryRequest(**full_query),
        full_data["projection_revision"],
    )
    assert list(frozen_full.photo_ids) == expected_full

    usable_only = {"photo_query": "BURST_", "grades": ["usable"], "sort": "score"}
    filtered_response = await client.post("/library/folder/selection/query", json=usable_only)
    assert filtered_response.status_code == 200, filtered_response.text
    filtered_data = filtered_response.json()
    expected_filtered = [
        "b-auto-high",
        "b-tie-early",
        "b-tie-id-b",
        "b-tie-late",
        "b-tie-name-b",
    ]
    assert filtered_data["matched_photo_ids"] == expected_filtered
    frozen_filtered = await freeze_selection(
        db,
        "folder",
        SelectionQueryRequest(**usable_only),
        filtered_data["projection_revision"],
    )
    assert list(frozen_filtered.photo_ids) == expected_filtered


async def test_selection_max_per_group_retains_top_n_per_scene_and_matches_freeze(
    selection_client,
) -> None:
    """Per-group Top-N keeps highest-ranked photos per scene across sort modes and freeze."""
    client, db, tmp = selection_client
    entries = [
        # Scene 101 (4 frames): manual SELECT on low-score frame wins #1, then auto USABLE 0.88
        ("s1-manual", 101, "TOP_S1_A.JPG", "2026-04-12T08:00:01+00:00", 0.55, "record", KING),
        ("s1-high", 101, "TOP_S1_B.JPG", "2026-04-12T08:00:02+00:00", 0.88, "usable", KING),
        ("s1-mid", 101, "TOP_S1_C.JPG", "2026-04-12T08:00:03+00:00", 0.76, "usable", KING),
        ("s1-low", 101, "TOP_S1_D.JPG", "2026-04-12T08:00:04+00:00", 0.62, "record", KING),
        # Scene 102 (3 frames): newest frame has lowest score; Top-1 must still pick highest score
        ("s2-high", 102, "TOP_S2_A.JPG", "2026-04-12T08:05:01+00:00", 0.84, "usable", EGRET),
        ("s2-mid", 102, "TOP_S2_B.JPG", "2026-04-12T08:05:02+00:00", 0.71, "usable", EGRET),
        ("s2-newest-low", 102, "TOP_S2_C.JPG", "2026-04-12T08:05:09+00:00", 0.61, "record", EGRET),
        # Ungrouped photo (scene_id=None) stays in its own singleton group
        (
            "solo-unclustered",
            None,
            "TOP_SOLO.JPG",
            "2026-04-12T08:10:00+00:00",
            0.64,
            "record",
            EGRET,
        ),
    ]
    async with db.transaction() as conn:
        for photo_id, scene_id, file_name, shot_at, score, grade, sp in entries:
            await conn.execute(
                "INSERT INTO photos (id, library_id, file_path, file_name, file_size, "
                "file_mtime, file_hash, format, created_at, scene_id) "
                "VALUES (?, 'folder', ?, ?, 10, ?, ?, 'JPG', ?, ?)",
                (
                    photo_id,
                    str(tmp / file_name),
                    file_name,
                    shot_at,
                    f"hash-{photo_id}",
                    shot_at,
                    scene_id,
                ),
            )
            await conn.execute(
                "INSERT INTO analysis_results (id, photo_id, pipeline_version, result_json, "
                "quality_score, grade, bird_count, species, created_at, is_active) "
                "VALUES (?, ?, 'test-v1', ?, ?, ?, 1, ?, ?, 1)",
                (
                    f"result-{photo_id}",
                    photo_id,
                    json.dumps({"detections": [bird(sp)]}),
                    score,
                    grade,
                    NAMES[sp][0],
                    shot_at,
                ),
            )
    await set_decision(db, "s1-manual", Decision.SELECT)

    # Top-1 per group ordered by score
    top1_query = {"photo_query": "TOP_", "max_per_group": 1, "sort": "score"}
    top1_resp = await client.post("/library/folder/selection/query", json=top1_query)
    assert top1_resp.status_code == 200, top1_resp.text
    top1_data = top1_resp.json()
    expected_top1 = ["s1-manual", "s2-high", "solo-unclustered"]
    assert top1_data["matched_photo_ids"] == expected_top1
    assert top1_data["matched_count"] == 3
    # Species facets still reflect full pre-cap counts (4 kingfisher + 4 egret)
    facet_counts = {f["key"]: f["photo_count"] for f in top1_data["facets"]}
    assert facet_counts[KING] == 4
    assert facet_counts[EGRET] == 4

    # Freeze selection reproduces the exact same Top-1 members under the same revision
    frozen_top1 = await freeze_selection(
        db,
        "folder",
        SelectionQueryRequest(**top1_query),
        top1_data["projection_revision"],
    )
    assert list(frozen_top1.photo_ids) == expected_top1

    # Top-1 per group with display sort="time" still picks quality winners, then orders newest-first
    top1_time = await client.post(
        "/library/folder/selection/query",
        json={"photo_query": "TOP_", "max_per_group": 1, "sort": "time"},
    )
    assert top1_time.status_code == 200
    assert top1_time.json()["matched_photo_ids"] == ["solo-unclustered", "s2-high", "s1-manual"]

    # Top-2 per group keeps 2 from Scene 1 + 2 from Scene 2 + 1 singleton
    top2_resp = await client.post(
        "/library/folder/selection/query",
        json={"photo_query": "TOP_", "max_per_group": 2, "sort": "score"},
    )
    assert top2_resp.status_code == 200
    assert top2_resp.json()["matched_photo_ids"] == [
        "s1-manual",
        "s1-high",
        "s2-high",
        "s2-mid",
        "solo-unclustered",
    ]

    # Validation rejects out-of-range values
    bad_zero = await client.post("/library/folder/selection/query", json={"max_per_group": 0})
    assert bad_zero.status_code == 422
    bad_large = await client.post("/library/folder/selection/query", json={"max_per_group": 51})
    assert bad_large.status_code == 422
