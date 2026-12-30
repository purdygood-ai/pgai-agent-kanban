"""Tests of tests/fixtures/codegraph_checkout.py."""

from __future__ import annotations

import configparser
import os
import pathlib

import pytest

from tests.fixtures.codegraph_checkout import set_codegraph, snapshot, write_tree

pytestmark = pytest.mark.rule("TEST-29")


def test_files_are_written_in_new_folders_and_none_deletes_one(tmp_path: pathlib.Path):
    write_tree(tmp_path, {"pkg/deep/mod.py": "x = 1\n", "old.py": "y = 2\n"})
    write_tree(tmp_path, {"old.py": None})
    files = {path.relative_to(tmp_path).as_posix(): path.read_text() for path in tmp_path.rglob("*.py")}
    assert files == {"pkg/deep/mod.py": "x = 1\n"}


def test_the_codegraph_section_is_replaced_and_the_rest_of_the_file_kept(
    tmp_path: pathlib.Path,
):
    cfg = tmp_path / "project.cfg"
    cfg.write_text("[project]\nbranch_prefix = ai_\n", encoding="utf-8")
    set_codegraph(cfg, enabled="false")
    set_codegraph(cfg, dispatch_build_seconds=2)
    read = configparser.ConfigParser()
    read.read(cfg)
    assert {name: dict(read[name]) for name in read.sections()} == {
        "project": {"branch_prefix": "ai_"},
        "codegraph": {"dispatch_build_seconds": "2"},
    }


@pytest.mark.parametrize("change", ["content", "made and removed"])
def test_a_snapshot_differs_after_any_write_and_not_without_one(tmp_path: pathlib.Path, change: str):
    write_tree(tmp_path, {"pkg/mod.py": "x = 1\n"})
    # A time of its own: a write in the clock tick that made the folder would keep the same one.
    os.utime(tmp_path / "pkg", (1_600_000_000, 1_600_000_000))
    before = snapshot(tmp_path)
    assert snapshot(tmp_path) == before
    if change == "content":
        write_tree(tmp_path, {"pkg/mod.py": "x = 2\n"})
    else:
        write_tree(tmp_path, {"pkg/lock": ""})
        write_tree(tmp_path, {"pkg/lock": None})
    assert snapshot(tmp_path) != before
