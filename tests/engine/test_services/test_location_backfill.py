"""Tests for GPS location backfill filtering."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from engine.core.database import Database


@pytest.fixture
async def db(tmp_path: Path) -> Database:
    database = Database(tmp_path / "location.db")
    await database.connect()
    await database.conn.execute(
        "INSERT INTO libraries (id, display_name, parent_path, root_path, "
        "created_at, last_opened_at) VALUES "
        "('lib-location', 'Location', '/tmp', '/tmp/location', '2026-04-24', '2026-04-24')"
    )
    yield database
    await database.close()


async def _insert_photo(db: Database, photo_id: str, exif: dict[str, Any]) -> None:
    await db.conn.execute(
        "INSERT INTO photos (id, file_path, file_name, file_size, file_mtime, file_hash, "
        "exif_json, created_at, library_id) "
        "VALUES (?, ?, ?, 100, '2026-04-24', ?, ?, '2026-04-24', 'lib-location')",
        (
            photo_id,
            f"/tmp/location/{photo_id}.jpg",
            f"{photo_id}.jpg",
            f"hash-{photo_id}",
            json.dumps(exif),
        ),
    )


async def test_location_backfill_ignores_empty_gps_container(
    db: Database,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from engine.services import location_backfill

    calls: list[tuple[float, float, str]] = []

    async def fake_reverse(lat: float, lon: float, lang: str) -> dict[str, object] | None:
        calls.append((lat, lon, lang))
        return {"display_name": "中国上海市浦东新区世纪公园", "source": "test"}

    monkeypatch.setattr(location_backfill, "reverse", fake_reverse)

    await _insert_photo(
        db,
        "empty-gps",
        {"GPSInfo": {"GPSVersionID": "\u0002\u0003", "GPSSatellites": ""}},
    )
    await _insert_photo(
        db,
        "valid-gps",
        {
            "GPSInfo": {
                "GPSLatitudeRef": "N",
                "GPSLatitude": [31, 14, 0],
                "GPSLongitudeRef": "E",
                "GPSLongitude": [121, 28, 0],
            }
        },
    )
    await db.conn.commit()

    result = await location_backfill.backfill_library_locations(db, "lib-location")

    assert result == {"total": 1, "filled": 1, "skipped": 0, "unresolved": 0}
    assert len(calls) == 1
    async with db.conn.execute(
        "SELECT id, country FROM photos ORDER BY id",
    ) as cur:
        rows = await cur.fetchall()
    assert [(row["id"], row["country"]) for row in rows] == [
        ("empty-gps", None),
        ("valid-gps", "中国"),
    ]


async def test_location_backfill_marks_unresolved_gps_once(
    db: Database,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from engine.services import location_backfill
    from engine.services.geo_constants import UNRESOLVED_COUNTRY

    calls: list[tuple[float, float, str]] = []

    async def fake_reverse(lat: float, lon: float, lang: str) -> dict[str, object] | None:
        calls.append((lat, lon, lang))
        return None

    monkeypatch.setattr(location_backfill, "reverse", fake_reverse)

    await _insert_photo(
        db,
        "unresolved-gps",
        {
            "GPSInfo": {
                "GPSLatitudeRef": "N",
                "GPSLatitude": [31, 14, 0],
                "GPSLongitudeRef": "E",
                "GPSLongitude": [121, 28, 0],
            }
        },
    )
    await db.conn.commit()

    first = await location_backfill.backfill_library_locations(db, "lib-location")
    second = await location_backfill.backfill_library_locations(db, "lib-location")

    assert first == {"total": 1, "filled": 0, "skipped": 0, "unresolved": 1}
    assert second == {"total": 0, "filled": 0, "skipped": 0, "unresolved": 0}
    assert len(calls) == 1
    async with db.conn.execute("SELECT country FROM photos WHERE id = 'unresolved-gps'") as cur:
        row = await cur.fetchone()
    assert row["country"] == UNRESOLVED_COUNTRY


def test_location_gps_parser_accepts_exif_rationals() -> None:
    from engine.services.location_backfill import _parse_gps_from_exif

    coords = _parse_gps_from_exif(
        json.dumps(
            {
                "GPSInfo": {
                    "GPSLatitudeRef": "N",
                    "GPSLatitude": [
                        {"numerator": 31, "denominator": 1},
                        {"numerator": 14, "denominator": 1},
                        {"numerator": 30, "denominator": 1},
                    ],
                    "GPSLongitudeRef": "E",
                    "GPSLongitude": [[121, 1], [28, 1], [15, 1]],
                }
            }
        )
    )

    assert coords is not None
    assert coords[0] == pytest.approx(31.2416666667)
    assert coords[1] == pytest.approx(121.4708333333)


def test_location_gps_parser_rejects_missing_refs() -> None:
    from engine.services.location_backfill import _parse_gps_from_exif

    coords = _parse_gps_from_exif(
        json.dumps(
            {
                "GPSInfo": {
                    "GPSLatitude": [31, 14, 30],
                    "GPSLongitude": [121, 28, 15],
                }
            }
        )
    )

    assert coords is None


async def test_location_backfill_marks_broken_gps_once(db: Database) -> None:
    from engine.services import location_backfill
    from engine.services.geo_constants import UNRESOLVED_COUNTRY

    await _insert_photo(
        db,
        "broken-gps",
        {
            "GPSInfo": {
                "GPSLatitude": [31, 14, 30],
                "GPSLongitude": [121, 28, 15],
            }
        },
    )
    await db.conn.commit()

    first = await location_backfill.backfill_library_locations(db, "lib-location")
    second = await location_backfill.backfill_library_locations(db, "lib-location")

    assert first == {"total": 1, "filled": 0, "skipped": 0, "unresolved": 1}
    assert second == {"total": 0, "filled": 0, "skipped": 0, "unresolved": 0}
    async with db.conn.execute("SELECT country FROM photos WHERE id = 'broken-gps'") as cur:
        row = await cur.fetchone()
    assert row["country"] == UNRESOLVED_COUNTRY


@pytest.mark.parametrize(
    "latitude,ref,longitude",
    [
        ([91, 0, 0], "N", 121),
        ([31, 60, 0], "N", 121),
        ([31, 0, -1], "N", 121),
        (31, "W", 121),
        (31, "N", "NaN"),
        ([1, "inf"], "N", 121),
        ({"numerator": 1, "denominator": [1e300, 1e-200]}, "N", 121),
        (31, "S", 181),
        (0, "N", 0),
        (10**320, "N", 121),
    ],
)
def test_invalid_gps_never_creates_a_map_point(latitude, ref, longitude) -> None:
    from engine.services.gps import parse_gps_from_exif

    raw = json.dumps({"GPSInfo": {"1": ref, "2": latitude, "3": "E", "4": longitude}})
    assert parse_gps_from_exif(raw) is None


async def test_offline_location_persists_once_with_legacy_numeric_gps(db, monkeypatch) -> None:
    import numpy as np
    from engine.services import geocoder, location_backfill

    coords = np.array([[31.2, 121.5]])
    entries = [{"country": "China", "admin1": "Shanghai", "admin2": "", "name": "Shanghai"}]
    monkeypatch.setattr(geocoder, "_offline_data", (coords, entries))
    monkeypatch.setattr(geocoder, "_offline_load_failed", False)
    monkeypatch.setattr(location_backfill, "reverse", geocoder._provider_offline)
    await _insert_photo(db, "numeric", {"GPSInfo": {"1": "N", "2": 31.2, "3": "E", "4": 121.5}})
    await db.conn.commit()
    first = await location_backfill.backfill_library_locations(db, "lib-location")
    assert first["filled"] == 1
    async with db.conn.execute("SELECT country,province,city,place FROM photos") as cursor:
        assert tuple(await cursor.fetchone()) == ("中国", "上海市", "上海市", None)
    second = await location_backfill.backfill_library_locations(db, "lib-location")
    assert second["total"] == 0


async def test_late_geocoding_failure_does_not_erase_a_success(db, monkeypatch) -> None:
    from engine.services import location_backfill

    gps = {
        "GPSLatitudeRef": "N",
        "GPSLatitude": 31.2,
        "GPSLongitudeRef": "E",
        "GPSLongitude": 121.5,
    }
    await _insert_photo(db, "race", {"GPSInfo": gps})
    await db.conn.commit()

    async def late_failure(*args):
        async with db.transaction() as conn:
            await conn.execute("UPDATE photos SET country='中国', province='上海市'")
        return None

    monkeypatch.setattr(location_backfill, "reverse", late_failure)
    status = await location_backfill.backfill_one(db, "race", json.dumps({"GPSInfo": gps}))
    assert status == "skipped"
    async with db.conn.execute("SELECT country, province FROM photos") as cursor:
        assert tuple(await cursor.fetchone()) == ("中国", "上海市")
