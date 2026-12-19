"""Read-only checks for output paths that must stay separate from source trees."""

import os
import unicodedata
from pathlib import Path
from typing import Literal


def _existing_anchor(path: Path) -> tuple[Path, os.stat_result, tuple[str, ...]]:
    for anchor in (path, *path.parents):
        try:
            info = anchor.stat()
        except (FileNotFoundError, NotADirectoryError):
            continue
        # Only missing components lack an identity. Treat spelling variants of
        # those conservatively without creating a probe in a source directory.
        tail = tuple(
            unicodedata.normalize("NFC", part.casefold()) for part in path.relative_to(anchor).parts
        )
        return anchor, info, tail
    raise FileNotFoundError("Cannot identify an existing path ancestor")


def path_overlap(output: Path, source: Path) -> Literal["inside", "contains"] | None:
    """Compare resolved paths in both directions. Equality counts as inside."""
    if output.is_relative_to(source):
        return "inside"
    if source.is_relative_to(output):
        return "contains"

    # resolve() follows symlinks but can retain a different spelling on APFS.
    dest, dest_stat, dest_tail = _existing_anchor(output)
    root, root_stat, root_tail = _existing_anchor(source)
    if os.path.samestat(dest_stat, root_stat):
        if dest_tail[: len(root_tail)] == root_tail:
            return "inside"
        if root_tail[: len(dest_tail)] == dest_tail:
            return "contains"
    elif not root_tail and any(os.path.samestat(p.stat(), root_stat) for p in dest.parents):
        return "inside"
    elif not dest_tail and any(os.path.samestat(p.stat(), dest_stat) for p in root.parents):
        return "contains"
    return None
