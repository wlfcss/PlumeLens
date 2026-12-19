"""Tests for /archive geo aggregation."""

from __future__ import annotations

import asyncio
import json
from collections import OrderedDict
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from engine.core.database import Database
from httpx import ASGITransport, AsyncClient


def _gps(lat_sec: int = 0, lon_sec: int = 0) -> str:
    return json.dumps(
        {
            "GPSInfo": {
                "GPSLatitudeRef": "N",
                "GPSLatitude": [31, 14, lat_sec],
                "GPSLongitudeRef": "E",
                "GPSLongitude": [121, 28, lon_sec],
            }
        }
    )


def _gps_rational() -> str:
    return json.dumps(
        {
            "GPSInfo": {
                "GPSLatitudeRef": "S",
                "GPSLatitude": [[31, 1], [14, 1], [30, 1]],
                "GPSLongitudeRef": "W",
                "GPSLongitude": [
                    {"numerator": 121, "denominator": 1},
                    {"numerator": 28, "denominator": 1},
                    {"numerator": 15, "denominator": 1},
                ],
            }
        }
    )


def _pose(head_visible: bool) -> dict[str, object]:
    kp = {"x": 10.0, "y": 10.0, "confidence": 0.9}
    return {
        "bill": kp,
        "crown": kp,
        "nape": kp,
        "left_eye": kp,
        "right_eye": kp,
        "head_visible": head_visible,
        "eye_visible": head_visible,
    }


def _result(species: str, sci: str, *, head_visible: bool = True, score: float = 0.8) -> str:
    return json.dumps(
        {
            "detections": [
                {
                    "bbox": {"x1": 10, "y1": 20, "x2": 110, "y2": 120, "confidence": 0.9},
                    "pose": _pose(head_visible),
                    "quality": {"clipiqa": score, "hyperiqa": score, "combined": score},
                    "grade": "select",
                    "species": species,
                    "species_candidates": [
                        {
                            "canonical_sci": sci,
                            "canonical_zh": species,
                            "canonical_en": None,
                            "confidence": score,
                        }
                    ],
                }
            ],
            "best": None,
            "bird_count": 1,
        }
    )


@pytest.fixture
async def archive_db(tmp_path: Path):
    from engine.core.config import settings
    from engine.services.geo_constants import UNRESOLVED_COUNTRY

    settings.data_dir = tmp_path
    db = Database(tmp_path / "archive.db")
    await db.connect()

    await db.conn.execute(
        "INSERT INTO libraries "
        "(id, display_name, parent_path, root_path, created_at, last_opened_at) "
        "VALUES "
        "('lib-archive', 'Archive', '/tmp', '/tmp/archive', '2026-04-24', '2026-04-24')"
    )
    photos = [
        ("p1", "keep.jpg", "select", "须浮鸥", "Chlidonias hybrida", True, None),
        ("p2", "reject.jpg", "reject", "白鹭", "Egretta garzetta", True, None),
        ("p3", "hidden.jpg", "select", "苍鹭", "Ardea cinerea", False, None),
        ("p4", "manual.jpg", "select", "苍鹭", "Ardea cinerea", False, "Zosterops simplex"),
    ]
    for idx, (pid, name, grade, species, sci, head_visible, _override) in enumerate(photos):
        await db.conn.execute(
            "INSERT INTO photos (id, file_path, file_name, file_size, file_mtime, file_hash, "
            "exif_json, country, province, city, place, created_at, library_id) "
            "VALUES (?, ?, ?, 100, ?, ?, ?, "
            "'中国', '上海市', '上海市', '测试湿地', ?, 'lib-archive')",
            (
                pid,
                f"/tmp/archive/{name}",
                name,
                f"2026-04-24T00:0{idx}:00",
                f"hash-{pid}",
                _gps(idx, idx),
                "2026-04-24",
            ),
        )
        await db.conn.execute(
            "INSERT INTO analysis_results (id, photo_id, pipeline_version, result_json, "
            "quality_score, grade, bird_count, species, created_at, is_active) "
            "VALUES (?, ?, 'v1', ?, 0.8, ?, 1, ?, '2026-04-24', 1)",
            (f"ar-{pid}", pid, _result(species, sci, head_visible=head_visible), grade, species),
        )
    await db.conn.execute(
        "INSERT INTO photos (id, file_path, file_name, file_size, file_mtime, file_hash, "
        "exif_json, created_at, library_id) "
        "VALUES ('p-empty-gps', '/tmp/archive/empty-gps.jpg', 'empty-gps.jpg', 100, "
        "'2026-04-24T00:10:00', 'hash-empty-gps', ?, '2026-04-24', 'lib-archive')",
        (json.dumps({"GPSInfo": {"GPSVersionID": "\u0002\u0003", "GPSSatellites": ""}}),),
    )
    await db.conn.execute(
        "INSERT INTO photos (id, file_path, file_name, file_size, file_mtime, file_hash, "
        "exif_json, created_at, library_id) "
        "VALUES ('p-no-gps', '/tmp/archive/no-gps.jpg', 'no-gps.jpg', 100, "
        "'2026-04-24T00:11:00', 'hash-no-gps', ?, '2026-04-24', 'lib-archive')",
        (json.dumps({"Make": "Canon"}),),
    )
    await db.conn.execute(
        "INSERT INTO photos (id, file_path, file_name, file_size, file_mtime, file_hash, "
        "exif_json, country, created_at, library_id) "
        "VALUES ('p-unresolved', '/tmp/archive/unresolved.jpg', 'unresolved.jpg', 100, "
        "'2026-04-24T00:12:00', 'hash-unresolved', ?, ?, '2026-04-24', 'lib-archive')",
        (_gps(20, 20), UNRESOLVED_COUNTRY),
    )
    await db.conn.execute(
        "INSERT INTO photo_species_overrides (photo_id, bird_index, canonical_sci, canonical_zh, "
        "canonical_en, bbox_x1, bbox_y1, bbox_x2, bbox_y2, updated_at) "
        "VALUES ('p4', 0, 'Zosterops simplex', '暗绿绣眼鸟', 'Swinhoe''s white-eye', "
        "10, 20, 110, 120, '2026-04-24')"
    )
    await db.conn.commit()
    yield db
    await db.close()


@pytest.fixture
async def archive_client(archive_db: Database):
    from engine.main import create_app

    app = create_app()
    app.state.db = archive_db
    app.state.pipeline = MagicMock()
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        yield client


async def test_geo_counts_only_archive_eligible_effective_species(
    archive_client: AsyncClient,
) -> None:
    provinces = (await archive_client.get("/archive/geo/provinces")).json()
    assert provinces == [{"province": "上海市", "photo_count": 2, "species_count": 2}]

    spots = (await archive_client.get("/archive/geo/spots?province=上海市&city=上海市")).json()
    # Same physical place should merge even when photos were taken at slightly
    # different GPS coordinates inside that place.
    assert len(spots) == 1
    assert spots[0]["place"] == "测试湿地"
    assert spots[0]["photo_count"] == 2
    assert spots[0]["species_count"] == 2
    species = {item["latin_name"] for spot in spots for item in spot["species"]}
    assert species == {"Chlidonias hybrida", "Zosterops simplex"}


async def test_offline_city_buckets_round_trip_to_original_photos(
    archive_client: AsyncClient, archive_db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    from engine.services import geocoder, location_backfill

    # Xindu and Zouzhuang in the bundled GeoNames data. Only Xindu has admin2.
    # Run the actual provider chain with an isolated cache and no external I/O.
    for key in ("PLUMELENS_AMAP_KEY", "PLUMELENS_BAIDU_AK", "PLUMELENS_TENCENT_KEY"):
        monkeypatch.delenv(key, raising=False)
    cache: OrderedDict[tuple[int, int, str], geocoder.GeocodeResult | None] = OrderedDict()
    monkeypatch.setattr(geocoder, "_cache", cache)
    monkeypatch.setattr(geocoder, "_nominatim_lock", asyncio.Lock())
    monkeypatch.setattr(geocoder, "_nominatim_last_ts", 0.0)
    monkeypatch.setattr(geocoder, "_http_get_json", MagicMock(return_value=None))
    async with archive_db.transaction() as conn:
        for pid, lat, lon in (("p1", 33.33987, 120.14594), ("p4", 34.6, 118.05)):
            await conn.execute(
                "UPDATE photos SET country=NULL, province=NULL, city=NULL, place=NULL, "
                "exif_json=? WHERE id=?",
                (json.dumps({"GPSInfo": {"1": "N", "2": lat, "3": "E", "4": lon}}), pid),
            )
    result = await location_backfill.backfill_library_locations(archive_db, "lib-archive")
    assert result["filled"] == 2
    provinces = (await archive_client.get("/archive/geo/provinces")).json()
    assert provinces == [{"province": "江苏省", "photo_count": 2, "species_count": 2}]
    cities = (await archive_client.get("/archive/geo/cities?province=江苏省")).json()
    assert {row["city"]: row["photo_count"] for row in cities} == {"Yancheng Shi": 1, "未知区域": 1}
    for city, pid in (("Yancheng Shi", "p1"), ("未知区域", "p4")):
        spots = (
            await archive_client.get(
                "/archive/geo/spots", params={"province": "江苏省", "city": city}
            )
        ).json()
        assert [p["photo_id"] for spot in spots for p in spot["photos"]] == [pid]
        assert spots[0]["place"] is None


@pytest.mark.parametrize(
    ("country", "admin1", "lat", "lon", "province", "district"),
    [
        ("Hong Kong", "Tsuen Wan", 22.37137, 114.11329, "香港特别行政区", "荃湾区"),
        ("Macao", "Our Lady of Carmo", 22.15583, 113.55694, "澳门特别行政区", "嘉模堂区"),
        ("Macao", None, 22.20056, 113.54611, "澳门特别行政区", None),
    ],
)
async def test_offline_sar_drilldown_combines_new_and_legacy_locations_without_rewriting(
    archive_client: AsyncClient,
    archive_db: Database,
    monkeypatch: pytest.MonkeyPatch,
    country: str,
    admin1: str | None,
    lat: float,
    lon: float,
    province: str,
    district: str | None,
) -> None:
    from engine.services import geocoder, location_backfill

    monkeypatch.setattr(location_backfill, "reverse", geocoder._provider_offline)
    gps = json.dumps({"GPSInfo": {"1": "N", "2": lat, "3": "E", "4": lon}})
    async with archive_db.transaction() as conn:
        await conn.execute(
            "UPDATE photos SET country=NULL, province=NULL, city=NULL, place=NULL, "
            "exif_json=? WHERE id IN ('p1','p4')",
            (gps,),
        )
        await conn.execute(
            "UPDATE photos SET country=?, province=? WHERE id='p4'", (country, admin1)
        )
    result = await location_backfill.backfill_library_locations(archive_db, "lib-archive")
    assert result["filled"] == 1
    provinces = (await archive_client.get("/archive/geo/provinces")).json()
    assert provinces == [{"province": province, "photo_count": 2, "species_count": 2}]
    cities = (await archive_client.get("/archive/geo/cities", params={"province": province})).json()
    area = district or "未知区域"
    assert cities == [{"city": area, "photo_count": 2, "species_count": 2}]
    for name in (area, province, "其他区"):
        spots = (
            await archive_client.get(
                "/archive/geo/spots", params={"province": province, "city": name}
            )
        ).json()
        ids = {photo["photo_id"] for spot in spots for photo in spot["photos"]}
        assert ids == (set() if name == "其他区" else {"p1", "p4"})
    async with archive_db.conn.execute(
        "SELECT country,province,city,district,place FROM photos "
        "WHERE id IN ('p1','p4') ORDER BY id"
    ) as cursor:
        assert [tuple(row) for row in await cursor.fetchall()] == [
            ("中国", province, province, district, None),
            (country, admin1, None, None, None),
        ]


async def test_sar_compatibility_does_not_reinterpret_detailed_or_unrelated_locations(
    archive_client: AsyncClient, archive_db: Database
) -> None:
    async with archive_db.transaction() as conn:
        await conn.execute(
            "UPDATE photos SET country='Hong Kong', province='Tsuen Wan', city=NULL "
            "WHERE id='p1'"  # Existing place makes this different from an offline record.
        )
        await conn.execute(
            "UPDATE photos SET country='Macao', province='Tsuen Wan', city=NULL, place=NULL "
            "WHERE id='p4'"
        )
    provinces = (await archive_client.get("/archive/geo/provinces")).json()
    assert provinces == [{"province": "Tsuen Wan", "photo_count": 2, "species_count": 2}]
    for province in ("香港特别行政区", "澳门特别行政区"):
        assert (
            await archive_client.get("/archive/geo/cities", params={"province": province})
        ).json() == []


@pytest.mark.parametrize("province", ["上海市", "江苏省"])
async def test_empty_area_and_null_area_share_one_drilldown(
    archive_client: AsyncClient, archive_db: Database, province: str
) -> None:
    async with archive_db.transaction() as conn:
        await conn.execute(
            "UPDATE photos SET province=?, city=NULL, district=NULL WHERE id='p1'", (province,)
        )
        await conn.execute(
            "UPDATE photos SET province=?, city='', district='' WHERE id='p4'", (province,)
        )
    cities = (await archive_client.get("/archive/geo/cities", params={"province": province})).json()
    assert cities == [{"city": "未知区域", "photo_count": 2, "species_count": 2}]
    spots = (
        await archive_client.get(
            "/archive/geo/spots", params={"province": province, "city": "未知区域"}
        )
    ).json()
    assert {p["photo_id"] for spot in spots for p in spot["photos"]} == {"p1", "p4"}


async def test_geo_summary_ignores_empty_gps_container(
    archive_client: AsyncClient,
) -> None:
    summary = (await archive_client.get("/archive/geo/summary")).json()
    assert summary == {
        "total_with_gps": 5,
        "resolved": 4,
        "pending": 0,
        "unresolved_count": 1,
        "photos_without_gps": 2,
    }


def test_archive_gps_parser_accepts_exif_rationals() -> None:
    from engine.services.gps import parse_gps_from_exif

    coords = parse_gps_from_exif(_gps_rational())

    assert coords is not None
    assert coords[0] == pytest.approx(-31.2416666667)
    assert coords[1] == pytest.approx(-121.4708333333)


async def test_archive_species_summary_aggregates_confirmed_species_globally(
    archive_client: AsyncClient,
) -> None:
    response = await archive_client.get("/archive/species/summary")
    assert response.status_code == 200, response.text
    payload = response.json()
    # p1 (须浮鸥, select, model) 与 p4 (暗绿绣眼鸟, select, manual override) 入档；
    # p2 (reject) 与 p3 (head_visible=False -> model_unconfirmed) 排除。
    assert payload["total_species"] == 2
    assert payload["total_photos"] == 2
    by_latin = {row["latin_name"]: row for row in payload["species"]}
    assert set(by_latin) == {"Chlidonias hybrida", "Zosterops simplex"}
    assert by_latin["Chlidonias hybrida"]["photo_count"] == 1
    assert by_latin["Chlidonias hybrida"]["best_score"] == 0.8
    assert by_latin["Chlidonias hybrida"]["library_count"] == 1
    assert by_latin["Zosterops simplex"]["name"] == "暗绿绣眼鸟"
    assert by_latin["Zosterops simplex"]["first_seen_at"] == "2026-04-24T00:03:00"


async def test_archive_ignores_broken_analysis_and_preserves_effective_labels(
    archive_client: AsyncClient, archive_db: Database
) -> None:
    async with archive_db.transaction() as conn:
        await conn.execute(
            "UPDATE analysis_results SET result_json=? WHERE photo_id='p1'",
            (json.dumps({"detections": [{"bbox": {"x1": "invalid"}}]}),),
        )
        await conn.execute(
            "UPDATE analysis_results SET result_json=? WHERE photo_id='p4'",
            (_result("旧模型名称", "Zosterops simplex"),),
        )
    summary = (await archive_client.get("/archive/species/summary")).json()
    assert summary["total_photos"] == 1
    assert summary["species"][0]["name"] == "暗绿绣眼鸟"
    assert summary["species"][0]["english_name"] == "Swinhoe's white-eye"


async def test_geo_summary_and_map_share_gps_validation(
    archive_client: AsyncClient, archive_db: Database
) -> None:
    async with archive_db.transaction() as conn:
        await conn.execute(
            "UPDATE photos SET exif_json=? WHERE id='p1'",
            (json.dumps({"GPSInfo": {"1": "N", "2": 91, "3": "E", "4": 121}}),),
        )
        await conn.execute(
            "UPDATE photos SET exif_json=? WHERE id='p-no-gps'",
            (json.dumps({"GPSInfo": {"1": "N", "2": 31, "3": "E", "4": 121}}),),
        )
    summary = (await archive_client.get("/archive/geo/summary")).json()
    assert summary["total_with_gps"] == 5
    assert summary["pending"] == 1
    assert summary["resolved"] == 3
    provinces = (await archive_client.get("/archive/geo/provinces")).json()
    assert provinces == [{"province": "上海市", "photo_count": 1, "species_count": 1}]
    cities = (await archive_client.get("/archive/geo/cities?province=上海市")).json()
    assert cities[0]["photo_count"] == 1
    assert (await archive_client.get("/archive/species/summary")).json()["total_photos"] == 2


@pytest.mark.parametrize(("last_time", "count"), [("00:00:04", 4), ("00:06:05", 3)])
async def test_archive_consensus_includes_unanalyzed_scene_time_span(
    archive_client: AsyncClient, archive_db: Database, last_time: str, count: int
) -> None:
    from engine.api.routes.archive import ARCHIVE_SPECIES_SOURCES
    from engine.services.library_projection import load_library_photos

    async with archive_db.transaction() as conn:
        await conn.execute("DELETE FROM photo_species_overrides")
        for index, photo_id in enumerate(("p1", "p2", "p3", "p4")):
            await conn.execute(
                "UPDATE photos SET scene_id=1, file_mtime=? WHERE id=?",
                (f"2026-04-24T00:00:0{index}", photo_id),
            )
            await conn.execute(
                "UPDATE analysis_results SET result_json=?, grade='select', species='白鹭' "
                "WHERE photo_id=?",
                (_result("白鹭", "Egretta garzetta", head_visible=index < 3), photo_id),
            )
        await conn.execute(
            "UPDATE photos SET scene_id=1, file_mtime=? WHERE id='p-no-gps'",
            (f"2026-04-24T{last_time}",),
        )
    selection = await load_library_photos(archive_db, "lib-archive")
    assert sum(p.species_source in ARCHIVE_SPECIES_SOURCES for p in selection) == count
    summary = (await archive_client.get("/archive/species/summary")).json()
    assert summary["total_photos"] == count
    provinces = (await archive_client.get("/archive/geo/provinces")).json()
    assert provinces == [{"province": "上海市", "photo_count": count, "species_count": 1}]
