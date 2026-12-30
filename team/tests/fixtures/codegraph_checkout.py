"""
codegraph_checkout.py
=====================
The files a code graph is built from, the ``[codegraph]`` section that steers
the build, and a before/after picture of a checkout the graph may only read.

    write_tree(repo.tree, {"app.py": "def main():\\n    pass\\n", "old.py": None})
    set_codegraph(root / "kanban.cfg", dispatch_build_seconds=2)
    before = snapshot(repo.tree)
    ...build or ask...
    assert snapshot(repo.tree) == before

``snapshot`` holds modification times as well, so a file made and removed
again shows; ``file_tree.tree`` compares content only.
"""

from __future__ import annotations

import pathlib
from collections.abc import Mapping

Snapshot = dict[str, tuple[int, bytes | None]]


def write_tree(root: pathlib.Path, files: Mapping[str, str | None]) -> None:
    """Write each file of *files* under *root*; a value of None deletes the file."""
    for name, text in files.items():
        path = root / name
        if text is None:
            path.unlink()
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


def set_codegraph(cfg: pathlib.Path, **values: object) -> None:
    """Make *values* the whole ``[codegraph]`` section, the last one, of the config file *cfg*."""
    text = cfg.read_text(encoding="utf-8").partition("\n[codegraph]\n")[0]
    lines = "".join(f"{key} = {value}\n" for key, value in values.items())
    cfg.write_text(f"{text}\n[codegraph]\n{lines}", encoding="utf-8")


def snapshot(root: pathlib.Path) -> Snapshot:
    """Every file and folder under *root*, ``.git`` included, with its modification time and a file's bytes.

    A file made and removed again shows as well, as a new modification time of its folder.
    """
    return {
        str(path.relative_to(root)): (
            path.lstat().st_mtime_ns,
            path.read_bytes() if path.is_file() else None,
        )
        for path in (root, *root.rglob("*"))
    }
