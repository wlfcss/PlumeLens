"""GPS helpers shared by location backfill and archive geo aggregation."""

from __future__ import annotations

import json
import math
from collections.abc import Mapping, Sequence
from typing import cast

# Coarse SQL prefilter shared by progress and backfill. Actual validity
# is decided by the same EXIF parser used for map points.
GPS_CANDIDATE_SQL = """(
    (exif_json LIKE '%"GPSLatitude"%' AND exif_json LIKE '%"GPSLongitude"%')
    OR (exif_json LIKE '%"GPSInfo"%'
        AND exif_json LIKE '%"2"%' AND exif_json LIKE '%"4"%')
)"""


def is_valid_coord(lat: float, lon: float) -> bool:
    """Reject nonfinite/out-of-range values and the common all-zero EXIF placeholder."""
    return -90 <= lat <= 90 and -180 <= lon <= 180 and not (abs(lat) < 0.001 and abs(lon) < 0.001)


def _scalar_to_number(value: object) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int | float | str):
        try:
            number = float(value)
        except (OverflowError, ValueError):
            return None
        return number if math.isfinite(number) else None
    if isinstance(value, Mapping):
        mapping = cast(Mapping[str, object], value)
        numerator = _scalar_to_number(mapping.get("numerator"))
        denominator = _scalar_to_number(mapping.get("denominator"))
    elif isinstance(value, Sequence) and not isinstance(value, bytes | bytearray):
        sequence = cast(Sequence[object], value)
        if len(sequence) != 2:
            return None
        numerator = _scalar_to_number(sequence[0])
        denominator = _scalar_to_number(sequence[1])
    else:
        return None
    if numerator is None or denominator in (None, 0):
        return None
    number = numerator / denominator
    return number if math.isfinite(number) else None


def _gps_part_to_decimal(value: object) -> float | None:
    if isinstance(value, Sequence) and not isinstance(value, str | bytes | bytearray):
        sequence = cast(Sequence[object], value)
        if len(sequence) == 3:
            degree = _scalar_to_number(sequence[0])
            minute = _scalar_to_number(sequence[1])
            second = _scalar_to_number(sequence[2])
            if degree is None or minute is None or second is None:
                return None
            if degree < 0 or not 0 <= minute < 60 or not 0 <= second < 60:
                return None
            return degree + minute / 60.0 + second / 3600.0
    return _scalar_to_number(cast(object, value))


def _ref_text(ref: object) -> str:
    if isinstance(ref, bytes):
        return ref.decode("ascii", errors="ignore").strip().upper()
    return str(ref).strip().upper()


def gps_coordinate_to_decimal(value: object, ref: object) -> float | None:
    decimal = _gps_part_to_decimal(value)
    if decimal is None or not math.isfinite(decimal) or decimal < 0:
        return None
    ref_text = _ref_text(ref)
    if ref is None or not ref_text or ref_text == "NONE":
        return None
    if ref_text in {"S", "W"}:
        return -decimal
    if ref_text not in {"N", "E"}:
        return None
    return decimal


def _mapping_value(mapping: Mapping[str, object], *keys: str) -> object | None:
    for key in keys:
        if key in mapping:
            return mapping[key]
    return None


def gps_from_mapping(gps: Mapping[str, object]) -> tuple[float, float] | None:
    lat_ref = _ref_text(_mapping_value(gps, "GPSLatitudeRef", "1"))
    lon_ref = _ref_text(_mapping_value(gps, "GPSLongitudeRef", "3"))
    if lat_ref not in {"N", "S"} or lon_ref not in {"E", "W"}:
        return None
    lat = gps_coordinate_to_decimal(_mapping_value(gps, "GPSLatitude", "2"), lat_ref)
    lon = gps_coordinate_to_decimal(_mapping_value(gps, "GPSLongitude", "4"), lon_ref)
    if lat is None or lon is None or not is_valid_coord(lat, lon):
        return None
    return lat, lon


def parse_gps_from_exif(exif_json: str | None) -> tuple[float, float] | None:
    if not exif_json:
        return None
    try:
        raw: object = json.loads(exif_json)
    except Exception:
        return None
    if not isinstance(raw, Mapping):
        return None
    exif = cast(Mapping[str, object], raw)
    gps = exif.get("GPSInfo")
    if not isinstance(gps, Mapping):
        if "GPSLatitude" in exif and "GPSLongitude" in exif:
            return gps_from_mapping(exif)
        return None
    return gps_from_mapping(cast(Mapping[str, object], gps))
