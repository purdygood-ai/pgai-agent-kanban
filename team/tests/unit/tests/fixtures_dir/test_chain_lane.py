"""Tests of tests/fixtures/chain_lane.py."""

from __future__ import annotations

import pytest

from tests.fixtures.chain_lane import Lane, PmLane
from tests.fixtures.status_sections import section

pytestmark = pytest.mark.rule("TEST-29")

_FIRST = "WRITER-20260115-001-first"
_SECOND = "WRITER-20260115-002-second"


def test_a_chain_gives_each_ready_task_to_the_stand_in_agent_in_queue_order(two_project_root, tmp_path):
    lane = Lane(two_project_root, tmp_path)
    first = lane.add_task(_FIRST)
    lane.add_task(_SECOND)

    lane.run('agent_turn() { echo "$task_id" >> "$WORK/turns"; }\nrun_project_chain project-a')

    assert lane.dispatched == [("project-a", "writer", _FIRST), ("project-a", "writer", _SECOND)]
    assert (tmp_path / "turns").read_text(encoding="utf-8").split() == [_FIRST, _SECOND]
    assert section(first, "State") == "DONE"


def test_a_lane_nothing_ran_in_has_given_no_task_away_and_shows_every_task_file(two_project_root, tmp_path):
    lane = Lane(two_project_root, tmp_path)
    status = lane.add_task(_FIRST, project="project-b")

    assert lane.dispatched == []
    assert lane.task_files()[str(status.relative_to(two_project_root))] == status.read_bytes()


def test_a_pm_finds_its_task_only_through_its_discovery(two_project_root, tmp_path):
    lane = PmLane(two_project_root, tmp_path)
    lane.add_task("PM-20260115-001-plan", role="pm")

    lane.run_discovering(meanwhile='cp "$WORK/dispatched.log" "$WORK/before" 2>/dev/null || echo none > "$WORK/before"')

    assert (tmp_path / "before").read_text(encoding="utf-8") == "none\n"
    assert lane.dispatched == [("project-a", "pm", "PM-20260115-001-plan")]
