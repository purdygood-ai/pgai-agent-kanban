"""
file_tree.py
============
Everything below a folder as one value, to show that a script changed nothing
there, or exactly what it added.

    before = tree(root)
    ...run the script...
    assert tree(root) == before
"""

from __future__ import annotations

import pathlib


def tree(root: pathlib.Path) -> dict[str, bytes | None]:
    """Every path below *root*, relative to it, with a file's content; ``None`` for a folder."""
    return {
        str(path.relative_to(root)): path.read_bytes() if path.is_file() else None for path in sorted(root.rglob("*"))
    }
