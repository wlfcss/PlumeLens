"""Only synthetic catalog rows and mock HTTP responses, never refresh shipped files."""

import io
import json
import sys
from pathlib import Path
from unittest.mock import Mock

import httpx
import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from PIL import Image
from scripts import download_species_artwork as art
from scripts import fetch_species_wiki as wiki

SOURCE = "https://upload.wikimedia.org/new.jpg"


@pytest.fixture
def artwork(tmp_path: Path, monkeypatch) -> Path:
    root = tmp_path / "resources" / "species-artwork"
    root.mkdir(parents=True)
    monkeypatch.setattr(art, "OUTPUT_DIR", root)
    monkeypatch.setattr(art, "MANIFEST_PATH", root / "manifest.json")
    monkeypatch.setattr(art, "SOURCE_PARQUET", tmp_path / "wiki.parquet")
    monkeypatch.setattr(art, "TAXONOMY_PATH", tmp_path / "taxonomy.parquet")
    names = ["A bird", "B bird"]
    pq.write_table(pa.table({"canonical_sci": names}), art.TAXONOMY_PATH)
    pq.write_table(
        pa.table({"canonical_sci": names, "image_url": [SOURCE, SOURCE]}), art.SOURCE_PARQUET
    )
    items = []
    for name in names:
        key = art.species_artwork_key(name)
        filename = f"{key}.webp"
        (root / filename).write_bytes(name.encode())
        items.append({"canonical_sci": name, "key": key, "file": filename, "source_url": SOURCE})
    items[1]["source_url"] = "https://upload.wikimedia.org/old.webp"
    art.MANIFEST_PATH.write_text(json.dumps({"items": items}))
    monkeypatch.setattr(sys, "argv", ["download", "--delay", "0"])
    monkeypatch.setattr(httpx.AsyncClient, "get", Mock(side_effect=httpx.HTTPError("offline")))
    return root


def test_limit_preserves_unresolved_artwork_failure_until_success(artwork, monkeypatch) -> None:
    with pytest.raises(SystemExit):
        art.main()
    failed = art.load_existing_manifest()
    assert failed["failures"] == [
        {"canonical_sci": "B bird", "source_url": SOURCE, "error": "offline"}
    ]
    monkeypatch.setattr(sys, "argv", ["download", "--limit", "1"])
    with pytest.raises(SystemExit):
        art.main()
    partial = art.load_existing_manifest()
    assert partial["failed_count"] == 1 and partial["failures"] == failed["failures"]
    assert partial["items"] == failed["items"]
    retry = {"canonical_sci": "B bird", "source_url": SOURCE, "error": "retry failed"}
    with pytest.raises(SystemExit):
        art.write_manifest([], [retry], partial=True)
    assert art.load_existing_manifest()["failures"] == [retry]
    art.write_manifest([{**partial["items"][1], "source_url": SOURCE}], [], partial=True)
    resolved = art.load_existing_manifest()
    assert resolved["failed_count"] == 0 and resolved["failures"] == []


def test_only_complete_success_moves_retired_artwork(artwork, tmp_path, monkeypatch) -> None:
    pq.write_table(pa.table({"canonical_sci": ["A bird"]}), art.TAXONOMY_PATH)
    retired = artwork / "b_bird.webp"
    unrelated = artwork / "unrelated.webp"
    unrelated.write_bytes(b"unrelated")
    monkeypatch.setattr(sys, "argv", ["download", "--limit", "1"])
    art.main()
    assert retired.read_bytes() == b"B bird"
    monkeypatch.setattr(sys, "argv", ["download", "--force"])
    with pytest.raises(SystemExit):
        art.main()
    assert retired.read_bytes() == b"B bird"
    monkeypatch.setattr(sys, "argv", ["download"])
    art.main()
    assert not retired.exists()
    (backup,) = tmp_path.rglob(retired.name)
    assert not backup.is_relative_to(artwork) and backup.read_bytes() == b"B bird"
    assert unrelated.read_bytes() == b"unrelated"
    assert (artwork / "a_bird.webp").read_bytes() == b"A bird"
    manifest = art.load_existing_manifest()
    assert manifest["count"] == 1 and manifest["failed_count"] == 0


def test_missing_url_cannot_retire_current_artwork(artwork) -> None:
    pq.write_table(
        pa.table({"canonical_sci": ["A bird"], "image_url": [SOURCE]}), art.SOURCE_PARQUET
    )
    original = art.MANIFEST_PATH.read_bytes()
    with pytest.raises(SystemExit, match="Missing eligible artwork URLs"):
        art.main()
    assert art.MANIFEST_PATH.read_bytes() == original
    assert (artwork / "b_bird.webp").read_bytes() == b"B bird"


def test_retirement_skips_unsafe_and_still_referenced_files(artwork) -> None:
    pq.write_table(pa.table({"canonical_sci": ["A bird"]}), art.TAXONOMY_PATH)
    outside = artwork.parent / "outside.webp"
    outside.write_bytes(b"outside")
    link = artwork / "link.webp"
    link.symlink_to(outside)
    manifest = art.load_existing_manifest()
    manifest["items"][1]["key"] = "wrong_key"
    manifest["items"].extend(
        [
            {"canonical_sci": "A-bird", "key": "a_bird", "file": "a_bird.webp"},
            {"canonical_sci": "Link", "key": "link", "file": "link.webp"},
            {"canonical_sci": "Outside", "key": "outside", "file": "../outside.webp"},
        ]
    )
    art.MANIFEST_PATH.write_text(json.dumps(manifest))
    art.main()
    assert (artwork / "a_bird.webp").read_bytes() == b"A bird"
    assert (artwork / "b_bird.webp").read_bytes() == b"B bird"
    assert outside.read_bytes() == b"outside" and link.is_symlink()


def test_retirement_rolls_back_if_manifest_replace_fails(artwork, monkeypatch) -> None:
    pq.write_table(pa.table({"canonical_sci": ["A bird"]}), art.TAXONOMY_PATH)
    original = art.MANIFEST_PATH.read_bytes()
    monkeypatch.setattr(Path, "replace", Mock(side_effect=OSError("cannot replace manifest")))
    with pytest.raises(OSError, match="cannot replace manifest"):
        art.main()
    assert art.MANIFEST_PATH.read_bytes() == original
    assert (artwork / "b_bird.webp").read_bytes() == b"B bird"


@pytest.mark.parametrize("fail_at", ["c_bird.jpg", "manifest.json", None])
def test_refresh_publishes_images_and_licenses_together(artwork, monkeypatch, fail_at) -> None:
    # Replace B in place, change C's extension, add D and retire A.
    names = ["B bird", "C bird", "D bird"]
    pq.write_table(pa.table({"canonical_sci": names}), art.TAXONOMY_PATH)
    pq.write_table(
        pa.table({"canonical_sci": names, "image_url": [SOURCE] * 3}), art.SOURCE_PARQUET
    )
    manifest = art.load_existing_manifest()
    old = manifest["items"][1]
    old.update(license="old license", attribution_status="resolved", optimized={"bytes": 6})
    manifest["items"].append(
        {**old, "canonical_sci": "C bird", "key": "c_bird", "file": "c_bird.webp"}
    )
    (artwork / "c_bird.webp").write_bytes(b"C bird")
    art.MANIFEST_PATH.write_text(json.dumps(manifest))
    original = {path.name: path.read_bytes() for path in artwork.iterdir()}

    def image_bytes(fmt):
        buf = io.BytesIO()
        Image.new("RGB", (2, 2)).save(buf, fmt)
        return buf.getvalue()

    webp, jpg = image_bytes("WEBP"), image_bytes("JPEG")
    responses = iter([("image/webp", webp), ("image/jpeg", jpg), ("image/webp", webp)])

    async def get(_client, url, **_kwargs):
        assert {p.name: p.read_bytes() for p in artwork.iterdir()} == original
        mime, payload = next(responses)
        return httpx.Response(
            200, request=httpx.Request("GET", url), headers={"content-type": mime}, content=payload
        )

    monkeypatch.setattr(httpx.AsyncClient, "get", get)
    replace = Path.replace

    def fail_replace(path, target):
        if target.parent == artwork and target.name == fail_at:
            assert (artwork / "b_bird.webp").read_bytes() == webp
            assert not (artwork / "c_bird.webp").exists()
            if fail_at == "manifest.json":
                assert (artwork / "c_bird.jpg").read_bytes() == jpg
                assert (artwork / "d_bird.webp").read_bytes() == webp
                assert not (artwork / "a_bird.webp").exists()
            raise OSError("publish failed")
        return replace(path, target)

    monkeypatch.setattr(Path, "replace", fail_replace)
    if fail_at:
        with pytest.raises(OSError, match="publish failed"):
            art.main()
        assert {p.name: p.read_bytes() for p in artwork.iterdir()} == original
        assert list(artwork.parent.iterdir()) == [artwork]
        return

    art.main()
    assert (artwork / "b_bird.webp").read_bytes() == webp
    assert (artwork / "c_bird.jpg").read_bytes() == jpg
    assert (artwork / "d_bird.webp").read_bytes() == webp
    assert not (artwork / "c_bird.webp").exists()
    assert not (artwork / "a_bird.webp").exists()
    items = art.load_existing_manifest()["items"]
    assert [item["canonical_sci"] for item in items] == names
    assert all(item["source_url"] == SOURCE for item in items)
    assert all("license" not in item and "optimized" not in item for item in items)


def test_artwork_limits_only_apply_to_current_taxonomy(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(art, "SOURCE_PARQUET", tmp_path / "wiki.parquet")
    monkeypatch.setattr(art, "TAXONOMY_PATH", tmp_path / "taxonomy.parquet")
    pq.write_table(pa.table({"canonical_sci": ["C bird", "B bird"]}), art.TAXONOMY_PATH)
    pq.write_table(
        pa.table({"canonical_sci": ["A retired", "C bird", "B bird"], "image_url": [SOURCE] * 3}),
        art.SOURCE_PARQUET,
    )
    assert art.load_rows(None) == [("B bird", SOURCE), ("C bird", SOURCE)]
    assert art.load_rows(1) == [("B bird", SOURCE)]


async def test_changed_artwork_refresh_preserves_old_file_until_valid(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setattr(art, "OUTPUT_DIR", tmp_path)
    monkeypatch.setattr(art, "MANIFEST_PATH", tmp_path / "manifest.json")
    old = {
        "canonical_sci": "A bird",
        "key": "a_bird",
        "source_url": "https://upload.wikimedia.org/old.webp",
        "file": "a_bird.webp",
        "license": "old license",
        "optimized": {"status": "kept"},
    }
    other = {"canonical_sci": "B bird", "key": "b_bird", "file": "b_bird.webp"}
    art.MANIFEST_PATH.write_text(json.dumps({"items": [old, other]}))
    original = tmp_path / old["file"]
    original.write_bytes(b"existing")
    payload = io.BytesIO()
    Image.new("RGB", (2, 2)).save(payload, "JPEG")
    responses = iter([b"<html>", payload.getvalue()])

    def handle(request):
        return httpx.Response(200, content=next(responses), headers={"content-type": "image/jpeg"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
        with pytest.raises(OSError):
            await art.download_one(client, "A bird", SOURCE, False, 0, old)
        assert original.read_bytes() == b"existing"
        result = await art.download_one(client, "A bird", SOURCE, False, 0, old)
        assert result["status"] == "downloaded" and not original.exists()
        assert (tmp_path / result["file"]).read_bytes() == payload.getvalue()
        cached = await art.download_one(client, "A bird", SOURCE, False, 0, result)
        assert cached["status"] == "cached"
    art.write_manifest([result], [], partial=True)
    updated = art.load_existing_manifest()
    assert updated["count"] == 2
    assert updated["items"] == [result, other]
    assert "license" not in result and "optimized" not in result
    with pytest.raises(SystemExit):
        art.write_manifest([], [{"canonical_sci": "A bird"}], partial=True)
    assert art.load_existing_manifest()["items"] == [result, other]


def test_force_refresh_keeps_unprocessed_and_failed_species(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(wiki, "OUTPUT_PATH", tmp_path / "cache.parquet")
    monkeypatch.setattr(wiki, "TAXONOMY_PATH", tmp_path / "taxonomy.parquet")
    monkeypatch.setattr(wiki, "SLEEP_BETWEEN_BATCHES", 0)
    monkeypatch.setattr(wiki, "BATCH_SIZE", 1)
    names = ["A", "B", "C"]
    pq.write_table(pa.table({"canonical_sci": names}), wiki.TAXONOMY_PATH)
    wiki._save_results([{"canonical_sci": name, "en_extract": "old"} for name in names])
    batch = [{"canonical_sci": "A", "en_extract": "new", "zh_extract": None}]
    monkeypatch.setattr(
        wiki, "_collect_batch", Mock(side_effect=[batch, httpx.HTTPError("offline")])
    )
    monkeypatch.setattr(sys, "argv", ["fetch", "--force", "--limit", "2"])
    with pytest.raises(SystemExit, match="Failed to refresh 1"):
        wiki.main()
    refreshed = wiki._load_existing()
    assert {k: v["en_extract"] for k, v in refreshed.items()} == {
        "A": "new",
        "B": "old",
        "C": "old",
    }


def test_mediawiki_errors_cannot_replace_good_cache_with_empty_rows() -> None:
    def handle(request):
        return httpx.Response(200, json={"error": {"code": "maxlag"}})

    with httpx.Client(transport=httpx.MockTransport(handle)) as client:
        with pytest.raises(httpx.HTTPError):
            wiki._mediawiki_query(client, "en", ["A bird"])
        with pytest.raises(httpx.HTTPError):
            wiki._commons_image_candidates(client, "A bird")


def test_missing_license_is_not_resolved_and_does_not_erase_cached_license() -> None:
    from scripts import generate_species_artwork_attributions as attribution

    source = {"source_url": SOURCE}
    cached = {
        **source,
        "license": "CC0",
        "attribution_status": "resolved",
        "artist": "Example",
        "commons_title": "File:new.jpg",
    }
    metadata = {"file:new.jpg": {"artist": "Example", "license": None}}
    manifest = {"items": [source, cached]}
    assert attribution.enrich_manifest(manifest, metadata) == (1, 1)
    assert source["attribution_status"] == "missing"
    assert cached["license"] == "CC0"
