"""Tests of tests/fixtures/tree_snapshot.py."""

from __future__ import annotations

import pathlib

import pytest

from tests.fixtures.tree_snapshot import changes, snapshot

pytestmark = pytest.mark.rule("TEST-29")


def test_a_snapshot_holds_files_folders_and_links_by_their_path_in_the_folder(tmp_path: pathlib.Path):
    folder = tmp_path / "folder"
    (folder / "logs").mkdir(parents=True)
    (folder / "logs/a.log").write_bytes(b"line \xff\n")
    (folder / "current").symlink_to("logs", target_is_directory=True)

    assert snapshot(folder) == {"logs": "folder", "logs/a.log": b"line \xff\n", "current": "link to logs"}


def test_the_changes_are_the_paths_added_removed_and_rewritten(tmp_path: pathlib.Path):
    for name in ("kept", "removed", "rewritten"):
        (tmp_path / name).write_text("before", encoding="utf-8")
    before = snapshot(tmp_path)
    (tmp_path / "removed").unlink()
    (tmp_path / "rewritten").write_text("after", encoding="utf-8")
    (tmp_path / "added").mkdir()

    assert changes(before, snapshot(tmp_path)) == ["added", "removed", "rewritten"]
    assert changes(before, before) == []
