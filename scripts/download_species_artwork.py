"""Download packaged species artwork using image URLs in engine/models/species_wiki.parquet.

The runtime app never fetches Wikimedia images. It serves files from
resources/species-artwork via the plumelens://species-artwork protocol.

Usage:
    uv run python scripts/download_species_artwork.py
    uv run python scripts/download_species_artwork.py --force
"""

from __future__ import annotations

import argparse
import asyncio
import io
import json
import re
import shutil
import tempfile
import unicodedata
import urllib.parse
from contextlib import ExitStack
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pyarrow.parquet as pq
from PIL import Image

SOURCE_PARQUET = Path("engine/models/species_wiki.parquet")
TAXONOMY_PATH = Path("engine/models/species/canonical_extended.parquet")
SOURCE_JSON = Path("renderer/src/lib/species-wiki.json")
OUTPUT_DIR = Path("resources/species-artwork")
MANIFEST_PATH = OUTPUT_DIR / "manifest.json"

MAX_IMAGE_BYTES = 8 * 1024 * 1024
DEFAULT_DELAY_SECONDS = 1.0
DEFAULT_RETRIES = 4
USER_AGENT = "PlumeLens/0.7.5 (https://github.com/wlfcss/PlumeLens; packaged species artwork)"
VALID_EXTENSIONS = (".jpg", ".png", ".webp")
PRESERVED_ITEM_FIELDS = (
    "bytes",
    "optimized",
    "commons_title",
    "commons_page_url",
    "license",
    "license_url",
    "artist",
    "credit",
    "attribution_required",
    "copyrighted",
    "attribution_status",
)
PRESERVED_WEBP_MANIFEST_FIELDS = (
    "artwork_format",
    "optimized_at",
    "webp_quality",
    "attribution_generated_at",
    "attribution_count",
    "attribution_missing_count",
)
EXT_BY_MIME = {
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
}


def species_artwork_key(name: str) -> str:
    normalized = unicodedata.normalize("NFKD", name.strip())
    key = re.sub(r"[^a-zA-Z0-9]+", "_", normalized).strip("_").lower()
    if not key:
        raise ValueError(f"Invalid species key: {name!r}")
    return key


def normalize_source_url(value: object) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    parsed = urllib.parse.urlparse(value.strip())
    if parsed.scheme != "https":
        return None
    if parsed.hostname != "upload.wikimedia.org":
        return None
    if parsed.username or parsed.password:
        return None
    return urllib.parse.urlunparse(parsed._replace(fragment=""))


def extension_from_url(source: str) -> str | None:
    suffix = Path(urllib.parse.urlparse(source).path).suffix.lower()
    if suffix == ".jpeg":
        return ".jpg"
    return suffix if suffix in VALID_EXTENSIONS else None


def extension_from_response(response: httpx.Response, source: str) -> str | None:
    content_type = response.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    return (
        EXT_BY_MIME.get(content_type)
        or extension_from_url(str(response.url))
        or extension_from_url(source)
    )


def existing_artwork_file(key: str) -> Path | None:
    for ext in VALID_EXTENSIONS:
        candidate = OUTPUT_DIR / f"{key}{ext}"
        if candidate.exists():
            return candidate
    return None


def load_existing_manifest() -> dict[str, Any]:
    if not MANIFEST_PATH.exists():
        return {}
    manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    if not isinstance(manifest, dict) or not isinstance(manifest.get("items"), list):
        raise SystemExit(f"Invalid artwork manifest: {MANIFEST_PATH}")
    return manifest


def merge_preserved_manifest_fields(
    results: list[dict[str, Any]],
    existing_manifest: dict[str, Any],
) -> None:
    existing_items = existing_manifest.get("items")
    if not isinstance(existing_items, list):
        return
    existing_by_key = {
        item.get("key"): item
        for item in existing_items
        if isinstance(item, dict) and item.get("key")
    }
    for result in results:
        existing = existing_by_key.get(result.get("key"))
        if not isinstance(existing, dict):
            continue
        if existing.get("source_url") != result.get("source_url"):
            continue
        for field in PRESERVED_ITEM_FIELDS:
            if field in {"bytes", "optimized"} and result.get("status") != "cached":
                continue
            if field in existing and field not in result:
                result[field] = existing[field]


async def download_one(
    client: httpx.AsyncClient,
    sci: str,
    source: str,
    force: bool,
    retries: int,
    previous: dict[str, Any] | None = None,
    *,
    staging_dir: Path | None = None,
) -> dict[str, Any]:
    key = species_artwork_key(sci)
    existing = existing_artwork_file(key)
    if (
        existing
        and not force
        and previous
        and previous.get("file") == existing.name
        and previous.get("source_url") == source
        and existing.stat().st_size > 0
    ):
        return {
            "canonical_sci": sci,
            "key": key,
            "file": existing.name,
            "source_url": source,
            "status": "cached",
        }

    for attempt in range(retries + 1):
        try:
            response = await client.get(source, follow_redirects=True)
            response.raise_for_status()
            break
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code != 429 or attempt >= retries:
                raise
            retry_after = exc.response.headers.get("retry-after")
            wait_seconds = float(retry_after) if retry_after and retry_after.isdigit() else 30.0
            wait_seconds = min(wait_seconds * (attempt + 1), 180.0)
            print(
                f"429 for {sci}; waiting {wait_seconds:.0f}s before retry {attempt + 1}/{retries}",
                flush=True,
            )
            await asyncio.sleep(wait_seconds)
    else:
        raise RuntimeError("unreachable retry state")

    content_length = int(response.headers.get("content-length") or 0)
    if content_length > MAX_IMAGE_BYTES:
        raise ValueError(f"image too large by content-length: {content_length}")
    payload = response.content
    if not payload or len(payload) > MAX_IMAGE_BYTES:
        raise ValueError(f"invalid image size: {len(payload)}")
    ext = extension_from_response(response, source)
    if ext is None:
        raise ValueError(
            f"unsupported content-type: {response.headers.get('content-type', 'unknown')}"
        )

    # A failed refresh (including an HTML error page served as HTTP 200)
    # must not replace a working image or acquire its attribution.
    with Image.open(io.BytesIO(payload)) as image:
        if EXT_BY_MIME.get(image.get_format_mimetype()) != ext:
            raise ValueError("Image format does not match the response")
        image.load()
    target = (staging_dir or OUTPUT_DIR) / f"{key}{ext}"
    tmp = target.with_suffix(f"{ext}.tmp")
    try:
        tmp.write_bytes(payload)
        tmp.replace(target)
    finally:
        tmp.unlink(missing_ok=True)
    # Standalone callers expect the image immediately. Batch refreshes retire
    # other extensions only when publishing the staged images and manifest.
    if staging_dir is None:
        for stale_ext in VALID_EXTENSIONS:
            if stale_ext != ext:
                target.with_suffix(stale_ext).unlink(missing_ok=True)
    return {
        "canonical_sci": sci,
        "key": key,
        "file": target.name,
        "source_url": source,
        "status": "downloaded",
        "bytes": len(payload),
    }


def load_taxonomy() -> set[str]:
    names = pq.read_table(TAXONOMY_PATH, columns=["canonical_sci"])["canonical_sci"].to_pylist()
    if not names or not all(names) or len(names) != len(set(names)):
        raise SystemExit(f"Invalid or duplicate scientific names: {TAXONOMY_PATH}")
    return set(names)


def load_rows(limit: int | None) -> list[tuple[str, str]]:
    names = load_taxonomy()
    if SOURCE_PARQUET.exists():
        raw_index = {
            str(row["canonical_sci"]): row
            for row in pq.read_table(SOURCE_PARQUET).to_pylist()
            if row.get("canonical_sci")
        }
    elif SOURCE_JSON.exists():
        raw_index = json.loads(SOURCE_JSON.read_text(encoding="utf-8"))
    else:
        raise SystemExit(f"Missing {SOURCE_PARQUET} (and legacy {SOURCE_JSON})")
    rows: list[tuple[str, str]] = []
    seen_keys: dict[str, str] = {}
    for sci in sorted(names):
        item = raw_index.get(sci, {})
        key = species_artwork_key(sci)
        owner = seen_keys.get(key)
        if owner and owner != sci:
            raise SystemExit(f"Artwork key collision: {owner!r} and {sci!r} -> {key!r}")
        seen_keys[key] = sci
        source = normalize_source_url(item.get("image_url"))
        if source:
            rows.append((sci, source))

    if not rows:
        raise SystemExit("No current species have eligible artwork URLs")
    if limit is None and len(rows) != len(names):
        raise SystemExit(f"Missing eligible artwork URLs for {len(names) - len(rows)} species")
    if limit is not None:
        rows = rows[:limit]
    return rows


async def download_rows(
    rows: list[tuple[str, str]],
    delay: float,
    force: bool,
    retries: int,
    *,
    staging_dir: Path | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    timeout = httpx.Timeout(30.0, connect=10.0)
    headers = {
        "Accept": "image/avif,image/webp,image/png,image/jpeg,image/*;q=0.8",
        "User-Agent": USER_AGENT,
    }

    results: list[dict[str, Any]] = []
    failures: list[dict[str, str]] = []
    previous = {item["canonical_sci"]: item for item in load_existing_manifest().get("items", [])}
    async with httpx.AsyncClient(headers=headers, timeout=timeout) as client:
        for index, (sci, source) in enumerate(rows, start=1):
            requested_remote = False
            try:
                result = await download_one(
                    client, sci, source, force, retries, previous.get(sci), staging_dir=staging_dir
                )
                requested_remote = result.get("status") != "cached"
                results.append(result)
                if index % 25 == 0 or index == len(rows):
                    print(f"{index}/{len(rows)} artwork files processed", flush=True)
            except Exception as exc:
                requested_remote = True
                failures.append(
                    {
                        "canonical_sci": sci,
                        "source_url": source,
                        "error": str(exc),
                    }
                )
                print(f"FAILED {index}/{len(rows)} {sci}: {exc}", flush=True)
            if requested_remote and delay > 0 and index < len(rows):
                await asyncio.sleep(delay)
    return results, failures


def archive_retired_artwork(
    previous: list[dict[str, Any]], current: list[dict[str, Any]], rollback: ExitStack
) -> None:
    if OUTPUT_DIR.is_symlink():
        return
    names = {item["canonical_sci"] for item in current}
    referenced = {Path(item["file"]).stem.casefold() for item in current}
    backup = None
    for item in previous:
        sci, filename = item["canonical_sci"], item.get("file")
        if sci in names or not isinstance(sci, str) or not isinstance(filename, str):
            continue
        try:
            key = species_artwork_key(sci)
        except ValueError:
            continue
        if (
            item.get("key") != key
            or key in referenced
            or filename not in {f"{key}{ext}" for ext in VALID_EXTENSIONS}
        ):
            continue
        path = OUTPUT_DIR / filename
        if path.is_symlink() or not path.is_file():
            continue
        if backup is None:
            # A fresh sibling directory is outside the electron-builder artwork glob.
            backup = Path(
                tempfile.mkdtemp(prefix="retired-species-artwork-", dir=OUTPUT_DIR.parent)
            )
            rollback.callback(backup.rmdir)
            print(f"Backing up retired artwork to {backup}", flush=True)
        moved = path.rename(backup / filename)
        rollback.callback(moved.rename, path)


def publish_artwork(staged: Path, backup: Path, rollback: ExitStack) -> None:
    target = OUTPUT_DIR / staged.name
    for ext in VALID_EXTENSIONS:
        old = target.with_suffix(ext)
        if old.is_file() or old.is_symlink():
            saved = old.rename(backup / old.name)
            rollback.callback(saved.rename, old)
    staged.replace(target)
    rollback.callback(target.unlink, missing_ok=True)


def write_manifest(
    results: list[dict[str, Any]],
    failures: list[dict[str, str]],
    *,
    partial: bool = False,
    staging_dir: Path | None = None,
) -> None:
    staged_files = []
    if staging_dir is not None:
        # Check before merging previous entries, which may also say "downloaded".
        downloaded = {item["file"] for item in results if item.get("status") == "downloaded"}
        staged_files = sorted(p for p in staging_dir.iterdir() if p.suffix in VALID_EXTENSIONS)
        if {p.name for p in staged_files} != downloaded:
            raise SystemExit("Staged artwork differs from the download results")
    existing_manifest = load_existing_manifest()
    merge_preserved_manifest_fields(results, existing_manifest)
    updated = {item["canonical_sci"] for item in results}
    previous = existing_manifest.get("items", [])
    if partial or failures:
        # Preserve ownership for the next full retry, even for retired species.
        results.extend(item for item in previous if item["canonical_sci"] not in updated)
        pending = {
            item["canonical_sci"]: item
            for item in existing_manifest.get("failures", [])
            if item["canonical_sci"] not in updated
        }
        pending.update((item["canonical_sci"], item) for item in failures)
        failures = [pending[name] for name in sorted(pending)]
    elif updated != load_taxonomy():
        # The catalog may have changed while downloading.
        raise SystemExit("Artwork refresh does not cover the current taxonomy")
    results.sort(key=lambda item: item["canonical_sci"])
    manifest = {
        "version": 1,
        "generated_at": datetime.now(UTC).isoformat(),
        "source": (SOURCE_PARQUET if SOURCE_PARQUET.exists() else SOURCE_JSON).as_posix(),
        "count": len(results),
        "failed_count": len(failures),
        "items": results,
        "failures": failures,
    }
    if results and all(str(item.get("file", "")).endswith(".webp") for item in results):
        for field in PRESERVED_WEBP_MANIFEST_FIELDS:
            if field in existing_manifest:
                manifest[field] = existing_manifest[field]
    if "attribution_count" in manifest:
        count = sum(item.get("attribution_status") == "resolved" for item in results)
        manifest["attribution_count"] = count
        manifest["attribution_missing_count"] = len(results) - count
    # Keep originals outside the packaged glob. Only delete them on success.
    backup = Path(tempfile.mkdtemp(prefix="artwork-rollback-", dir=OUTPUT_DIR.parent))
    with ExitStack() as rollback:
        rollback.callback(backup.rmdir)
        tmp = backup / "manifest.json.tmp"
        rollback.callback(tmp.unlink, missing_ok=True)
        tmp.write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True),
            encoding="utf-8",
        )
        # Do not expose the old attribution while installing new images.
        if MANIFEST_PATH.exists():
            saved = MANIFEST_PATH.rename(backup / MANIFEST_PATH.name)
            rollback.callback(saved.rename, MANIFEST_PATH)
        for staged in staged_files:
            publish_artwork(staged, backup, rollback)
        if not partial and not failures:
            archive_retired_artwork(previous, results, rollback)
        tmp.replace(MANIFEST_PATH)
        rollback.pop_all()
    shutil.rmtree(backup)
    print(
        f"Wrote {len(results)} artwork files to {OUTPUT_DIR} "
        f"({len(failures)} failures, manifest: {MANIFEST_PATH})",
        flush=True,
    )
    if failures:
        raise SystemExit(1)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument("--delay", type=float, default=DEFAULT_DELAY_SECONDS)
    parser.add_argument("--retries", type=int, default=DEFAULT_RETRIES)
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args()
    if args.limit is not None and args.limit < 1:
        parser.error("--limit must be positive")
    rows = load_rows(args.limit)
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="artwork-download-", dir=OUTPUT_DIR.parent) as tmp:
        staging_dir = Path(tmp)
        results, failures = asyncio.run(
            download_rows(
                rows=rows,
                delay=args.delay,
                force=args.force,
                retries=args.retries,
                staging_dir=staging_dir,
            )
        )
        write_manifest(results, failures, partial=args.limit is not None, staging_dir=staging_dir)


if __name__ == "__main__":
    main()
