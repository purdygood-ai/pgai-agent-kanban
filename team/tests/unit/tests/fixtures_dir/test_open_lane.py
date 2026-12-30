"""Tests of tests/fixtures/open_lane.py."""

from __future__ import annotations

import pytest

from tests.fixtures.open_lane import STEPS, OpenLane
from tests.fixtures.open_lane import lane as lane  # the fixture
from tests.fixtures.real_command import wake_git_guard as wake_git_guard  # the fixture

pytestmark = pytest.mark.rule("TEST-29")


def test_the_lane_has_no_rc_open_and_its_run_opens_one(lane: OpenLane):
    assert lane.field("Active RC") == "none"
    before = lane.everything()

    result = lane.run("v1.4.0")

    assert result.returncode == 0, result.stderr
    assert lane.field("Active RC") == "v1.4.0"
    assert lane.record.is_file()
    assert lane.pid_file.read_text(encoding="utf-8").strip().isdigit()
    changed = {key for key, value in lane.everything().items() if before.get(key) != value}
    assert {"release-state.md", "branches and tags", "on the remote"} <= changed


@pytest.mark.parametrize("step", STEPS)
def test_a_wrapped_step_is_met_once_in_an_open(lane: OpenLane, step: str):
    met = lane.base / "met"
    command, match = STEPS[step]
    lane.wrap(command, match, f'echo met >> {met}; exec "$real" "$@"')

    result = lane.run("v1.4.0")

    assert result.returncode == 0, result.stderr
    assert met.read_text(encoding="utf-8") == "met\n"


@pytest.mark.rule("TEST-30")
def test_a_wrapped_git_step_reaches_git_with_the_git_guard_first_on_path(lane: OpenLane, wake_git_guard):
    met = lane.base / "met"
    command, match = STEPS["the branch cut"]
    lane.wrap(command, match, f'echo met >> {met}; exec "$real" "$@"')

    result = lane.run("v1.4.0")

    assert result.returncode == 0, result.stderr
    assert met.read_text(encoding="utf-8") == "met\n"
    assert lane.field("Active RC") == "v1.4.0"
