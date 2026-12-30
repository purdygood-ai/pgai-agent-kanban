"""Tests of tests/fixtures/file_tree.py."""

from __future__ import annotations

import pathlib

import pytest

from tests.fixtures.file_tree import tree

pytestmark = pytest.mark.rule("TEST-29")


def test_every_file_and_folder_is_listed_with_its_content(tmp_path: pathlib.Path):
    root = tmp_path / "root"
    (root / "logs").mkdir(parents=True)
    (root / "bugs/open").mkdir(parents=True)
    (root / "bugs/open/a.md").write_bytes(b"caf\xe9\n")
    assert tree(root) == {
        "bugs": None,
        "bugs/open": None,
        "bugs/open/a.md": b"caf\xe9\n",
        "logs": None,
    }


@pytest.mark.parametrize("change", ["content", "new folder", "removed file"])
def test_a_change_anywhere_below_the_folder_shows(tmp_path: pathlib.Path, change: str):
    root = tmp_path / "root"
    note = root / "docs/note.md"
    note.parent.mkdir(parents=True)
    note.write_text("before\n", encoding="utf-8")
    before = tree(root)
    if change == "content":
        note.write_text("after!\n", encoding="utf-8")
    elif change == "new folder":
        (root / "docs/empty").mkdir()
    else:
        note.unlink()
    assert tree(root) != before
