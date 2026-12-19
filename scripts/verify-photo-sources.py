"""Read-only SHA-256 inventory/verification of the user's test photo directory."""

import argparse
import hashlib
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from engine.core.path_overlap import path_overlap

parser = argparse.ArgumentParser()
parser.add_argument("root", type=Path)
parser.add_argument("--inventory", type=Path, required=True)
parser.add_argument("--verify", action="store_true")
args = parser.parse_args()
root = args.root.resolve()
if not root.is_dir():
    parser.error("The source directory does not exist")
inventory = args.inventory.parent.resolve() / args.inventory.name
if not args.verify:
    if path_overlap(inventory.resolve(), root):
        parser.error("Write the inventory outside the source directory")
    if inventory.is_symlink() or (inventory.exists() and inventory.stat().st_nlink > 1):
        parser.error("The inventory output must not be a linked file")
files = sorted(path for path in root.rglob("*") if path.is_file())
if args.verify:
    expected = json.loads(inventory.read_text(encoding="utf-8"))
    expected_files = {entry["relative"]: entry for entry in expected["files"]}
    actual_names = {path.relative_to(root).as_posix() for path in files}
    if len(expected_files) != len(expected["files"]) or actual_names != expected_files.keys():
        raise SystemExit("Source file list changed or inventory contains duplicate entries")
entries = []
for index, path in enumerate(files):
    before = path.stat()
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for block in iter(lambda: source.read(4 * 1024 * 1024), b""):
            digest.update(block)
    after = path.stat()
    if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
        raise RuntimeError(f"Source changed while reading file #{index + 1}")
    entry = {
        "relative": path.relative_to(root).as_posix(),
        "size": before.st_size,
        "mtime_ns": before.st_mtime_ns,
        "sha256": digest.hexdigest(),
    }
    if args.verify and entry != expected_files[entry["relative"]]:
        raise RuntimeError(f"Source integrity mismatch at file #{index + 1}")
    entries.append(entry)
    if (index + 1) % 100 == 0:
        print(f"Checked {index + 1}/{len(files)}", flush=True)
if not args.verify:
    inventory.parent.mkdir(parents=True, exist_ok=True)
    inventory.write_text(
        json.dumps({"root": str(root), "files": entries}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
print(
    f"{'Verified' if args.verify else 'Inventoried'} {len(entries)} files, "
    f"{sum(entry['size'] for entry in entries)} bytes",
    flush=True,
)
