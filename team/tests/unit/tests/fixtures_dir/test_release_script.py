"""Tests of tests/fixtures/release_script.py."""

from __future__ import annotations

import pathlib

import pytest

from tests.fixtures.release_script import lane_files, register_lane, run_release
from tests.fixtures.ship_policy_sandbox import VERSION, build_lane

pytestmark = pytest.mark.rule("TEST-29")


def test_the_release_script_finds_a_lane_only_once_it_is_registered(tmp_path: pathlib.Path):
    lane = build_lane(tmp_path, "pass", "matrix")
    assert run_release(tmp_path, lane, "--decide-only").returncode != 0
    register_lane(lane)
    result = run_release(tmp_path, lane, "--decide-only")
    assert result.returncode == 0, result.stderr
    assert result.stdout.startswith("ship-policy: ")


def test_the_files_of_a_lane_show_a_change_in_its_root_and_in_its_repository(tmp_path: pathlib.Path):
    lane = build_lane(tmp_path, "pass", "matrix")
    before = lane_files(lane)
    assert lane_files(lane) == before
    lane.halt_file.write_text("stop\n", encoding="utf-8")
    tag = lane.repo / ".git" / "refs" / "tags" / VERSION
    tag.write_text("0" * 40 + "\n", encoding="utf-8")
    after = lane_files(lane)
    assert after.keys() - before.keys() == {str(path.relative_to(tmp_path)) for path in (lane.halt_file, tag)}
