"""Inventory and evaluation outputs must leave source trees untouched."""

import subprocess
import sys
from pathlib import Path

import pytest
from evals import run_eval

ROOT = Path(__file__).resolve().parents[2]


def _photos_and_alias(tmp_path: Path) -> tuple[Path, Path]:
    photos, alias = tmp_path / "Photos", tmp_path / "photos"
    photos.mkdir()
    if not alias.exists():
        alias.symlink_to(photos, target_is_directory=True)
    assert alias.samefile(photos)
    return photos, alias


def test_inventory_standalone_protects_case_alias(tmp_path: Path) -> None:
    photos, alias = _photos_and_alias(tmp_path)
    source = photos / "bird.jpg"
    source.write_bytes(b"original")
    args = [
        sys.executable,
        "-I",
        "-S",
        ROOT / "scripts/verify-photo-sources.py",
        photos,
        "--inventory",
    ]
    for output in (alias / "bird.jpg", alias / "new" / "list.json", photos.parent):
        result = subprocess.run([*args, output], cwd=tmp_path, capture_output=True)
        assert result.returncode == 2 and b"outside the source" in result.stderr
    assert source.read_bytes() == b"original"
    assert not (photos / "new").exists()
    safe = alias / "unused" / ".." / ".." / "reports" / "list.json"
    subprocess.run([*args, safe], cwd=tmp_path, check=True)
    subprocess.run([*args, safe, "--verify"], cwd=tmp_path, check=True)
    assert (tmp_path / "reports" / "list.json").is_file()
    assert not (photos / "unused").exists()


@pytest.mark.parametrize("protected", ["--dataset", "--golden"])
def test_eval_protects_existing_and_missing_roots(tmp_path: Path, protected: str) -> None:
    photos, alias = _photos_and_alias(tmp_path)
    other = "--golden" if protected == "--dataset" else "--dataset"
    args = ["--pipeline-version", "test", other, str(tmp_path / "other"), protected]
    for folder, output in (
        (photos, alias / "new" / "manifest.json"),
        (photos / "future", alias / "FUTURE" / "manifest.json"),
        (photos / "future" / "data", alias / "FUTURE"),
    ):
        with pytest.raises(SystemExit) as error:
            run_eval.main([*args, str(folder), "--output", str(output)])
        assert error.value.code == 2
    assert not list(photos.iterdir())
    safe = alias / "sibling" / "manifest.json"
    assert run_eval.main([*args, str(photos / "future"), "--output", str(safe)]) == 0
    assert safe.is_file()
