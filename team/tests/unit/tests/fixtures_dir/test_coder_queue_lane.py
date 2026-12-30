"""Tests of tests/fixtures/coder_queue_lane.py."""

from __future__ import annotations

import pathlib

import pytest

from tests.fixtures.coder_queue_lane import Lane

pytestmark = pytest.mark.rule("TEST-29")

TASK = "CODER-20260115-001-first"
BACKLOG = "# Status\n\n## State\nBACKLOG\n"


def test_an_added_task_is_in_the_queue_and_has_the_status_it_was_given(
    two_project_root: pathlib.Path, tmp_path: pathlib.Path
):
    lane = Lane(two_project_root, tmp_path)

    status = lane.add(TASK, "B", BACKLOG)
    without_status = lane.add("CODER-20260115-002-second", " ", None)

    assert status == two_project_root / "projects/project-a/tasks" / TASK / "status.md"
    assert status.read_text(encoding="utf-8") == BACKLOG
    assert without_status.parent.is_dir() and not without_status.exists()
    assert lane.marker(TASK) == "B"
    assert lane.queue_line("x", "a line") == len(lane.queue.read_text(encoding="utf-8").splitlines())


def test_a_script_runs_strict_with_the_chain_loaded_for_the_project(
    two_project_root: pathlib.Path, tmp_path: pathlib.Path
):
    lane = Lane(two_project_root, tmp_path)
    lane.add(TASK, " ", BACKLOG)

    result = lane.run("get_first_pending_task\nfalse\necho went-on")

    assert (result.returncode, result.stdout) == (1, f"{TASK}\n"), result.stderr
