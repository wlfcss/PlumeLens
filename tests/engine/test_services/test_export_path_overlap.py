"""Export preflight must isolate the source even on case-insensitive volumes."""

from pathlib import Path

import pytest
from engine.api.schemas.export import ExportLibraryRequest
from engine.services.exporter import ExportError, _prepare_export


def _prepare(root: Path, target: Path) -> None:
    _prepare_export(
        root_path=str(root),
        target_dir=str(target),
        photos=[],
        body=ExportLibraryRequest(target_dir=str(target)),
    )


def test_export_detects_both_directions_through_directory_alias(tmp_path: Path) -> None:
    photos, alias = tmp_path / "Photos", tmp_path / "photos"
    (photos / "shoot").mkdir(parents=True)
    if not alias.exists():
        alias.symlink_to(photos, target_is_directory=True)
    assert alias.samefile(photos)
    for source, target, code in (
        (photos, alias, "target_inside_source"),
        (photos, alias / "shoot" / "new" / "output", "target_inside_source"),
        (photos / "shoot", alias, "target_contains_source"),
    ):
        with pytest.raises(ExportError) as error:
            _prepare(source, target)
        assert error.value.code == code
    assert not (photos / "shoot" / "new").exists()
    _prepare(photos / "shoot", alias / "sibling" / "output")


def test_export_allows_distinct_sibling_with_similar_name(tmp_path: Path) -> None:
    photos, target = tmp_path / "Photos", tmp_path / "photos"
    photos.mkdir()
    if target.exists():
        # On case-sensitive volumes the spelling difference alone suffices.
        target = tmp_path / "Photos Backup"
    target.mkdir()
    assert not photos.samefile(target)
    _prepare(photos, target / "new")
