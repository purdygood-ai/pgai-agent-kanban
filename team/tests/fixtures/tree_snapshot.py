"""What a run changed on disk: the content of a folder before it and after it, and the paths that differ."""

from __future__ import annotations

import pathlib
from collections.abc import Mapping


def snapshot(folder: pathlib.Path) -> dict[str, bytes | str]:
    """Every path under *folder* with its content; a link counts as the path it names."""
    found: dict[str, bytes | str] = {}
    for path in folder.rglob("*"):
        name = str(path.relative_to(folder))
        if path.is_symlink():
            found[name] = f"link to {path.readlink()}"
        else:
            found[name] = path.read_bytes() if path.is_file() else "folder"
    return found


def changes(before: Mapping[str, bytes | str], after: Mapping[str, bytes | str]) -> list[str]:
    """The paths added, removed or rewritten between two snapshots."""
    return sorted(name for name in before.keys() | after.keys() if before.get(name) != after.get(name))
