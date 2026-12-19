# pyright: basic
"""羽迹页面聚合 API — 三级地图按省/市/拍摄点聚合鸟种数 + 照片数。

数据流:
- photos.country/province/city/district/place 由 location_backfill 持久化
- 鸟种来自 analysis_results 的 best detection 物种(JSON 字段) ∪ photo_species_overrides
- 请求路径不做 reverse_geocoding;先用 SQL 过滤有效照片,再按羽迹有效物种口径聚合

API:
- GET /archive/geo/provinces → 一级中国地图:每个省鸟种数 + 照片数
- GET /archive/geo/cities?province=江苏省 → 二级省地图:每个市鸟种数 + 照片数
- GET /archive/geo/spots?province=...&city=... → 三级市内 marker:每个拍摄点
  (lat/lon, place 名, 鸟种, 照片缩略图)
"""

from __future__ import annotations

import re
import unicodedata
from collections import Counter
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, Field

from engine.api.schemas.library import PhotoRow
from engine.core.database import Database
from engine.services import archive_cache
from engine.services.decisions import SpeciesOverrideRecord, list_species_overrides
from engine.services.geo_constants import UNRESOLVED_COUNTRY
from engine.services.gps import GPS_CANDIDATE_SQL, parse_gps_from_exif
from engine.services.library_projection import project_library_photos
from engine.services.location_backfill import OFFLINE_SARS

router = APIRouter(prefix="/archive", tags=["archive"])


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
async def _db(request: Request) -> Database:
    db = getattr(request.app.state, "db", None)
    if db is None:
        raise HTTPException(status_code=503, detail="Database not initialized")
    return db


# ---------------------------------------------------------------------------
# Schemas
# ---------------------------------------------------------------------------
class GeoSpecies(BaseModel):
    name: str
    latin_name: str | None = None
    english_name: str | None = None
    photo_count: int = 1


class GeoProvinceRow(BaseModel):
    province: str
    photo_count: int  # 该省照片总数
    species_count: int  # 该省去重后的鸟种数(拉丁名 distinct)


class GeoCityRow(BaseModel):
    city: str
    photo_count: int
    species_count: int


class GeoSpotPhoto(BaseModel):
    photo_id: str
    file_name: str
    species: list[GeoSpecies] = Field(default_factory=list)
    # Back-compat fields for old renderers. New UI reads `species`.
    species_latin: str | None = None
    species_zh: str | None = None
    thumb_grid: str | None
    grade: str | None
    quality_score: float | None


class GeoSpot(BaseModel):
    """单个拍摄地点。

    优先按 reverse geocoding 持久化的 place 名聚合,表示一个物理地点
    (如"洋湖国家湿地公园")有哪些鸟;缺少 place 时才退回 GPS round 到
    4 位小数(≈ 11m)聚合。
    """

    lat: float
    lon: float
    place: str | None
    photo_count: int
    species_count: int
    species: list[GeoSpecies] = Field(default_factory=list)
    photos: list[GeoSpotPhoto]  # 该点照片样本(默认最多 500 张,避免响应过大)


class GeoSummary(BaseModel):
    """整体进度:有多少照片有 GPS、多少已 backfill 完成。前端用于显示
    "解析地理位置 120/300..." 进度条。"""

    total_with_gps: int  # 有可用经纬度的照片总数
    resolved: int  # 有可用经纬度且已解析到真实地名的照片数
    pending: int  # 有可用经纬度但未填充地名
    unresolved_count: int = 0  # 有可用经纬度但 provider 链路无法解析
    photos_without_gps: int  # 没有可用经纬度的


class ArchiveSpeciesSummaryRow(BaseModel):
    """全局羽迹物种聚合条目（跨全部图库、按羽迹口径去重计数）。"""

    key: str
    name: str
    latin_name: str | None = None
    english_name: str | None = None
    photo_count: int
    best_score: float | None = None
    first_seen_at: str | None = None
    latest_seen_at: str | None = None
    library_count: int


class ArchiveSpeciesSummaryResponse(BaseModel):
    total_species: int
    total_photos: int
    species: list[ArchiveSpeciesSummaryRow]


# ---------------------------------------------------------------------------
# Effective archive species projection
# ---------------------------------------------------------------------------
ARCHIVE_GRADES = {"select", "usable", "record"}
ARCHIVE_SPECIES_SOURCES = {"manual", "model", "group_consensus"}


@dataclass
class _GeoPhoto:
    library_id: str
    photo: PhotoRow
    exif_json: str | None
    province: str | None
    city: str | None
    district: str | None
    place: str | None
    thumb_grid: str | None


# 直辖市 / 特别行政区:province == city,二级地图必须按 district 而非 city 聚合,
# 否则只有一个跟省同名的桶,无法下钻。location_backfill._split_components 已显式
# 把这几个 province 写成 city = province。
_DIRECT_CONTROLLED_PROVINCES: frozenset[str] = frozenset(
    {"北京市", "上海市", "天津市", "重庆市", "香港特别行政区", "澳门特别行政区"}
)

_UNKNOWN_AREA = "未知区域"

# Older offline lookups wrote (country, admin1, NULL, NULL, NULL). There is
# no provider column, so only translate that exact shape for the map. Never
# rewrite stored locations or infer a district from the nearest town.
_LEGACY_SAR_AREAS: dict[tuple[str, str | None], tuple[str, str | None]] = {
    (country, admin1): (province, district)
    for country, (province, districts) in OFFLINE_SARS.items()
    for admin1, district in [*districts.items(), (None, None)]
}

_ARCHIVE_PHOTO_SELECT = (
    "SELECT p.id, p.library_id, p.file_path, p.file_name, p.format, p.width, p.height, "
    "p.thumb_grid, p.thumb_preview, p.created_at, p.file_mtime, p.exif_json, "
    "p.scene_id, p.companion_path, p.companion_format, p.companion_size, "
    "p.input_revision, p.file_hash, p.country, p.province, p.city, p.district, p.place, "
    "NULL AS task_status, NULL AS task_error, "
    "ar.pipeline_version, ar.grade, ar.quality_score, ar.bird_count, ar.species, "
    "ar.result_json, pd.decision "
    "FROM photos p "
    "LEFT JOIN analysis_results ar ON ar.photo_id = p.id AND ar.is_active = 1 "
    "AND ar.input_revision = p.input_revision "
    "LEFT JOIN photo_decisions pd ON pd.photo_id = p.id "
)


def _project_geo_rows_sync(
    all_context_rows: list[Any],
    target_rows: list[Any],
    target_ids: set[str],
    overrides: dict[str, list[SpeciesOverrideRecord]],
) -> list[_GeoPhoto]:
    # Scene IDs are local to a library. Reuse the selection projection within
    # each library so overrides, malformed legacy data and consensus agree.
    projected_by_id: dict[str, _GeoPhoto] = {}
    by_library: dict[str, list[Any]] = {}
    for row in all_context_rows:
        by_library.setdefault(str(row["library_id"]), []).append(row)
    for lib_id, context in by_library.items():
        targets = [row for row in context if str(row["id"]) in target_ids]
        projected = project_library_photos(targets, context, overrides)
        for row, photo in zip(targets, projected, strict=True):
            assert isinstance(photo, PhotoRow)
            province, district = photo.province, photo.district
            if photo.country and photo.city is None and district is None and photo.place is None:
                province, district = _LEGACY_SAR_AREAS.get(
                    (photo.country, province), (province, district)
                )
            projected_by_id[photo.id] = _GeoPhoto(
                library_id=lib_id,
                photo=photo,
                exif_json=row["exif_json"],
                province=province,
                city=photo.city,
                district=district,
                place=photo.place,
                thumb_grid=photo.thumb_grid,
            )
    return [
        projected_by_id[str(row["id"])] for row in target_rows if str(row["id"]) in projected_by_id
    ]


async def _load_geo_photos(
    db: Database,
    where_sql: str,
    params: tuple[object, ...] = (),
) -> list[_GeoPhoto]:
    import asyncio

    async with db.read_snapshot() as conn:
        async with conn.execute(
            _ARCHIVE_PHOTO_SELECT + f"WHERE ({where_sql}) "
            "AND ar.pipeline_version IS NOT NULL "
            "AND ar.bird_count > 0 "
            "AND COALESCE(pd.decision, ar.grade) IN ('select', 'usable', 'record') "
            "ORDER BY p.library_id, p.file_mtime ASC, p.id ASC",
            params,
        ) as cur:
            target_rows = list(await cur.fetchall())

        if not target_rows:
            return []

        # Include the whole scene. Pending photos contribute to its time span
        # even though they have no species vote and cannot be archive targets.
        target_ids = {str(r["id"]) for r in target_rows}
        scenes_by_library: dict[str, set[int]] = {}
        for r in target_rows:
            if r["scene_id"] is not None:
                scenes_by_library.setdefault(str(r["library_id"]), set()).add(int(r["scene_id"]))

        context_by_id: dict[str, Any] = {str(r["id"]): r for r in target_rows}
        for lib_id, scene_set in scenes_by_library.items():
            scene_list = sorted(scene_set)
            for start in range(0, len(scene_list), 500):
                chunk = scene_list[start : start + 500]
                placeholders = ",".join("?" for _ in chunk)
                async with conn.execute(
                    _ARCHIVE_PHOTO_SELECT
                    + f"WHERE p.library_id = ? AND p.scene_id IN ({placeholders}) "
                    "ORDER BY p.file_mtime ASC, p.id ASC",
                    (lib_id, *chunk),
                ) as cur:
                    for r in await cur.fetchall():
                        context_by_id.setdefault(str(r["id"]), r)

        all_context_rows = list(context_by_id.values())
        ids_by_library: dict[str, list[str]] = {}
        for row in all_context_rows:
            ids_by_library.setdefault(str(row["library_id"]), []).append(str(row["id"]))
        overrides: dict[str, list[SpeciesOverrideRecord]] = {}
        for lib_id, ids in ids_by_library.items():
            overrides.update(await list_species_overrides(db, lib_id, ids, connection=conn))

    return await asyncio.to_thread(
        _project_geo_rows_sync, all_context_rows, target_rows, target_ids, overrides
    )


async def _load_region_photos(
    db: Database, province: str, city: str | None = None
) -> list[_GeoPhoto]:
    is_direct = province in _DIRECT_CONTROLLED_PROVINCES
    if is_direct and city == province:
        city = None  # Legacy clients request all districts using the municipality name.
    where = "p.province = ?"
    params: tuple[object, ...] = (province,)
    if city is not None:
        area = "p.district" if is_direct else "p.city"
        condition = f"{area} = ?"
        if city == _UNKNOWN_AREA:
            condition = f"({condition} OR {area} IS NULL OR {area} = '')"
        where += f" AND {condition}"
        params += (city,)

    for country, (region, districts) in OFFLINE_SARS.items():
        if region != province:
            continue
        # Include only the raw keys for the requested map bucket, in the
        # same snapshot as records already using canonical province names.
        keys = [key for key, name in districts.items() if city is None or city == name]
        raw = ["p.province IS NULL"] if city in (None, _UNKNOWN_AREA) else []
        if keys:
            raw.append(f"p.province IN ({','.join('?' for _ in keys)})")
        if raw:
            where += (
                " OR (p.country = ? AND p.city IS NULL AND p.district IS NULL "
                f"AND p.place IS NULL AND ({' OR '.join(raw)}))"
            )
            params += (country, *keys)
    return await _load_geo_photos(db, where, params)


def _get_geo_cache(key: str) -> Any | None:
    return archive_cache.get(key)


def _set_geo_cache(key: str, value: Any, *, expected_generation: int | None = None) -> Any:
    return archive_cache.put(key, value, expected_generation=expected_generation)


def _archive_species_for_photo(photo: PhotoRow) -> list[GeoSpecies]:
    grade = photo.decision or photo.grade
    if (
        photo.pipeline_version is None
        or (photo.bird_count or 0) <= 0
        or grade not in ARCHIVE_GRADES
    ):
        return []

    detections = photo.detections or (
        [] if photo.best_detection is None else [photo.best_detection]
    )
    out: list[GeoSpecies] = []
    seen: set[str] = set()
    for detection in detections:
        if detection.species_source not in ARCHIVE_SPECIES_SOURCES:
            continue
        if not (detection.species or detection.species_latin):
            continue
        species = GeoSpecies(
            name=detection.species or detection.species_latin or "",
            latin_name=detection.species_latin,
            english_name=detection.species_english,
        )
        key = species.latin_name or f"name:{species.name}"
        if key in seen:
            continue
        seen.add(key)
        out.append(species)
    return out


def _species_key(species: GeoSpecies) -> str:
    return species.latin_name or f"name:{species.name}"


def _species_summary(species_items: list[GeoSpecies]) -> list[GeoSpecies]:
    counts: Counter[str] = Counter()
    meta: dict[str, GeoSpecies] = {}
    for species in species_items:
        key = _species_key(species)
        counts[key] += 1
        meta.setdefault(key, species)
    return [
        GeoSpecies(
            name=meta[key].name,
            latin_name=meta[key].latin_name,
            english_name=meta[key].english_name,
            photo_count=count,
        )
        for key, count in sorted(counts.items(), key=lambda item: (-item[1], meta[item[0]].name))
    ]


_PLACE_PUNCT_RE = re.compile(r"[\s,，、;；:：|/\\]+")


def _normalize_place_name(place: str | None) -> str | None:
    """把 provider 返回的 place 规范化成聚合 key。

    同一个物理地点的照片经常有几米到几百米的 GPS 差异,但 reverse
    geocoding 已经给出相同 POI/地点名。城市层级应表达"这个地点有哪些鸟",
    所以不能再按坐标网格拆分。这里只做保守规范化:unicode 兼容折叠、
    去空白和常见分隔符;不做激进截断,避免把同城不同地点误合并。
    """
    if place is None:
        return None
    normalized = unicodedata.normalize("NFKC", place).strip()
    if not normalized:
        return None
    normalized = _PLACE_PUNCT_RE.sub("", normalized)
    return normalized or None


def _gps_from_exif(exif_json: str | None) -> tuple[float, float] | None:
    return parse_gps_from_exif(exif_json)


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------
def _tally_geo_summary_sync(rows: list[Any]) -> tuple[int, int, int]:
    has_gps = 0
    resolved = 0
    unresolved = 0
    for row in rows:
        if _gps_from_exif(str(row["exif_json"]) if row["exif_json"] is not None else None) is None:
            continue
        has_gps += 1
        country = str(row["country"]) if row["country"] is not None else None
        if country == UNRESOLVED_COUNTRY:
            unresolved += 1
        elif country is not None:
            resolved += 1
    return has_gps, resolved, unresolved


@router.get("/geo/summary", response_model=GeoSummary)
async def geo_summary(request: Request) -> GeoSummary:
    """整体地理解析进度 — 羽迹页面顶部进度条用。

    pending 必须只计"有可用经纬度但还没 backfill"的。部分相机会写入空的
    GPSInfo 容器(GPSVersionID/GPSSatellites 等),但不含 GPSLatitude/GPSLongitude;
    这些照片要算作无坐标,否则进度条会永远显示 X/Y。
    """
    import asyncio

    db = await _db(request)
    async with db.read_snapshot() as conn:
        async with conn.execute("SELECT COUNT(*) AS total FROM photos") as cur:
            total_row = await cur.fetchone()
        async with conn.execute(
            f"SELECT exif_json, country FROM photos WHERE {GPS_CANDIDATE_SQL} "
            "AND input_needs_scan=0",
        ) as cur:
            rows = list(await cur.fetchall())

    total = int(total_row["total"] or 0) if total_row is not None else 0
    has_gps, resolved, unresolved = await asyncio.to_thread(_tally_geo_summary_sync, rows)
    pending = max(0, has_gps - resolved - unresolved)
    return GeoSummary(
        total_with_gps=has_gps,
        resolved=resolved,
        pending=pending,
        unresolved_count=unresolved,
        photos_without_gps=max(0, total - has_gps),
    )


@router.get("/geo/provinces", response_model=list[GeoProvinceRow])
async def geo_provinces(request: Request) -> list[GeoProvinceRow]:
    """一级地图:每个省的照片数 + 鸟种数(去重后)。"""
    db = await _db(request)
    cache_key = f"{db.path}:provinces"
    cached = _get_geo_cache(cache_key)
    if cached is not None:
        return cached

    cache_gen = archive_cache.generation()
    photos = await _load_geo_photos(
        db, "p.province IS NOT NULL OR p.country IN (?, ?)", tuple(OFFLINE_SARS)
    )
    by_province: dict[str, dict[str, Any]] = {}
    for item in photos:
        if not item.province or _gps_from_exif(item.exif_json) is None:
            continue
        species = _archive_species_for_photo(item.photo)
        if not species:
            continue
        bucket = by_province.setdefault(item.province, {"species": set(), "photos": 0})
        bucket["photos"] += 1
        for entry in species:
            bucket["species"].add(_species_key(entry))

    return _set_geo_cache(
        cache_key,
        [
            GeoProvinceRow(
                province=prov,
                photo_count=int(b["photos"]),
                species_count=len(b["species"]),
            )
            for prov, b in sorted(by_province.items(), key=lambda x: -int(x[1]["photos"]))
        ],
        expected_generation=cache_gen,
    )


@router.get("/geo/cities", response_model=list[GeoCityRow])
async def geo_cities(
    request: Request,
    province: str = Query(..., description="省名(如 '江苏省')"),
) -> list[GeoCityRow]:
    """二级地图:某省内每个市的照片数 + 鸟种数。

    直辖市 / 特别行政区(province == city,如"北京市/上海市/香港特别行政区")按
    district 聚合 — 否则只有一个跟省同名的桶,完全失去市级分辨力。
    GeoCityRow.city 字段在直辖市分支下实际承载的是 district 名(如"朝阳区"),
    前端把 city 当做"二级桶名"用,语义上兼容。
    """
    db = await _db(request)
    cache_key = f"{db.path}:cities:{province}"
    cached = _get_geo_cache(cache_key)
    if cached is not None:
        return cached

    cache_gen = archive_cache.generation()
    is_direct = province in _DIRECT_CONTROLLED_PROVINCES
    # Offline GeoNames may only resolve a province. Keep these photos reachable
    # through the same fallback as municipalities with missing districts.
    photos = await _load_region_photos(db, province)

    by_bucket: dict[str, dict[str, Any]] = {}
    for item in photos:
        if _gps_from_exif(item.exif_json) is None:
            continue
        bucket_key = (item.district if is_direct else item.city) or _UNKNOWN_AREA
        species = _archive_species_for_photo(item.photo)
        if not species:
            continue
        bucket = by_bucket.setdefault(bucket_key, {"species": set(), "photos": 0})
        bucket["photos"] += 1
        for entry in species:
            bucket["species"].add(_species_key(entry))

    return _set_geo_cache(
        cache_key,
        [
            GeoCityRow(
                city=name,
                photo_count=int(b["photos"]),
                species_count=len(b["species"]),
            )
            for name, b in sorted(by_bucket.items(), key=lambda x: -int(x[1]["photos"]))
        ],
        expected_generation=cache_gen,
    )


@router.get("/geo/spots", response_model=list[GeoSpot])
async def geo_spots(
    request: Request,
    province: str = Query(...),
    city: str = Query(...),
    max_photos_per_spot: int = Query(500, ge=1, le=1000),
) -> list[GeoSpot]:
    """三级地图:某省某市的所有拍摄地点。

    聚合口径是"物理地点优先":同一个 place 名下的照片合成一个 GeoSpot,
    用于回答"洋湖国家湿地公园有哪些鸟"。只有 place 缺失时,才按 GPS
    4 位小数 round 兜底生成临时点位。

    直辖市分支:`city` 参数实际是 district 名(geo_cities 直辖市路径返回的是 district
    伪装成 city),这里 SQL 过滤要按 district 字段。
    """
    db = await _db(request)
    cache_key = f"{db.path}:spots:{province}:{city}:{max_photos_per_spot}"
    cached = _get_geo_cache(cache_key)
    if cached is not None:
        return cached

    cache_gen = archive_cache.generation()
    photos = await _load_region_photos(db, province, city)

    spots: dict[str, dict[str, Any]] = {}
    for item in photos:
        species = _archive_species_for_photo(item.photo)
        if not species:
            continue
        gps = _gps_from_exif(item.exif_json)
        if gps is None:
            continue
        lat, lon = gps

        place_key = _normalize_place_name(item.place)
        key = (
            f"place:{place_key}"
            if place_key is not None
            else f"gps:{round(lat, 4):.4f},{round(lon, 4):.4f}"
        )
        bucket = spots.setdefault(
            key,
            {
                "lat_sum": 0.0,
                "lon_sum": 0.0,
                "place": item.place,
                "photos": [],
                "photo_total": 0,  # 真实总数(独立于 photos 列表的 cap)
                "species": [],
            },
        )
        bucket["photo_total"] = int(bucket["photo_total"]) + 1
        bucket["lat_sum"] = float(bucket["lat_sum"]) + lat
        bucket["lon_sum"] = float(bucket["lon_sum"]) + lon
        if bucket["place"] is None and item.place is not None:
            bucket["place"] = item.place
        bucket["species"].extend(species)
        if len(bucket["photos"]) < max_photos_per_spot:
            primary = species[0] if species else None
            bucket["photos"].append(
                GeoSpotPhoto(
                    photo_id=item.photo.id,
                    file_name=item.photo.file_name,
                    species=species,
                    species_latin=primary.latin_name if primary else None,
                    species_zh=primary.name if primary else None,
                    thumb_grid=item.thumb_grid,
                    grade=item.photo.decision or item.photo.grade,
                    quality_score=(
                        float(item.photo.quality_score)
                        if item.photo.quality_score is not None
                        else None
                    ),
                )
            )

    return _set_geo_cache(
        cache_key,
        [
            GeoSpot(
                lat=float(b["lat_sum"]) / max(1, int(b["photo_total"])),
                lon=float(b["lon_sum"]) / max(1, int(b["photo_total"])),
                place=b["place"],
                # 真实总数(可能 > max_photos_per_spot,bucket["photos"] 列表只截断展示);
                # 前端 tooltip 显示总数,弹卡片缩略图列表显示截断后的样本。
                photo_count=int(b["photo_total"]),
                species_count=len({_species_key(s) for s in b["species"]}),
                species=_species_summary(b["species"]),
                photos=b["photos"],
            )
            for b in sorted(spots.values(), key=lambda x: -int(x["photo_total"]))
        ],
        expected_generation=cache_gen,
    )


def _shot_at_sort_key(value: str) -> tuple[int, float, str]:
    try:
        ts = datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
        return (0, ts, value)
    except ValueError:
        return (1, 0.0, value)


@router.get("/species/summary", response_model=ArchiveSpeciesSummaryResponse)
async def archive_species_summary(request: Request) -> ArchiveSpeciesSummaryResponse:
    """跨全部图库聚合已确认羽迹物种（照片数、最高分、首见/最近拍摄时间与图库数）。"""
    db = await _db(request)
    cache_key = f"{db.path}:species-summary"
    cached = _get_geo_cache(cache_key)
    if cached is not None:
        return cached

    cache_gen = archive_cache.generation()
    photos = await _load_geo_photos(db, "1=1", ())
    eligible_photo_ids: set[str] = set()
    aggregates: dict[str, dict[str, Any]] = {}

    for item in photos:
        species_list = _archive_species_for_photo(item.photo)
        if not species_list:
            continue
        eligible_photo_ids.add(item.photo.id)
        shot_at = item.photo.shot_at or None
        shot_key = _shot_at_sort_key(shot_at) if shot_at else None
        score = float(item.photo.quality_score) if item.photo.quality_score is not None else None
        seen_in_photo: set[str] = set()
        for sp in species_list:
            key = _species_key(sp)
            if key in seen_in_photo:
                continue
            seen_in_photo.add(key)
            bucket = aggregates.get(key)
            if bucket is None:
                aggregates[key] = {
                    "key": key,
                    "name": sp.name,
                    "latin_name": sp.latin_name,
                    "english_name": sp.english_name,
                    "photo_ids": {item.photo.id},
                    "library_ids": {item.library_id},
                    "best_score": score,
                    "first_seen_at": shot_at,
                    "first_seen_key": shot_key,
                    "latest_seen_at": shot_at,
                    "latest_seen_key": shot_key,
                }
                continue
            bucket["photo_ids"].add(item.photo.id)
            bucket["library_ids"].add(item.library_id)
            if not bucket["english_name"] and sp.english_name:
                bucket["english_name"] = sp.english_name
            if score is not None and (
                bucket["best_score"] is None or score > float(bucket["best_score"])
            ):
                bucket["best_score"] = score
            if shot_at and shot_key is not None:
                if bucket["first_seen_key"] is None or shot_key < bucket["first_seen_key"]:
                    bucket["first_seen_at"] = shot_at
                    bucket["first_seen_key"] = shot_key
                if bucket["latest_seen_key"] is None or shot_key > bucket["latest_seen_key"]:
                    bucket["latest_seen_at"] = shot_at
                    bucket["latest_seen_key"] = shot_key

    rows = [
        ArchiveSpeciesSummaryRow(
            key=str(bucket["key"]),
            name=str(bucket["name"]),
            latin_name=bucket["latin_name"],
            english_name=bucket["english_name"],
            photo_count=len(bucket["photo_ids"]),
            best_score=bucket["best_score"],
            first_seen_at=bucket["first_seen_at"],
            latest_seen_at=bucket["latest_seen_at"],
            library_count=len(bucket["library_ids"]),
        )
        for bucket in sorted(
            aggregates.values(),
            key=lambda b: (
                -len(b["photo_ids"]),
                -(float(b["best_score"]) if b["best_score"] is not None else -1.0),
                str(b["key"]),
            ),
        )
    ]
    return _set_geo_cache(
        cache_key,
        ArchiveSpeciesSummaryResponse(
            total_species=len(rows),
            total_photos=len(eligible_photo_ids),
            species=rows,
        ),
        expected_generation=cache_gen,
    )
