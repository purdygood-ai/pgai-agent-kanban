"""Tests of tests/fixtures/release_reruns.py."""

from __future__ import annotations

import pytest

from pgai_agent_kanban.cm.read_state_field import read_state_field
from tests.fixtures.release_lane import (
    lane as lane,  # a fixture "ready_to_tag" builds on
)
from tests.fixtures.release_reruns import ready_to_tag as ready_to_tag  # the fixture
from tests.fixtures.release_reruns import run_releases, set_active_rc

pytestmark = pytest.mark.rule("TEST-29")


def test_the_lane_holds_the_squashed_rc_and_an_open_rc_but_no_tag(ready_to_tag):
    repo = ready_to_tag.repo
    assert repo.git("rev-parse", "ai_main^{tree}") == repo.git("rev-parse", "ai_rc/v1.1.0^{tree}")
    assert ready_to_tag.tag_commit() == ""
    state = str(ready_to_tag.project / "release-state.md")
    assert read_state_field(state, "Active RC") == "v1.1.0"
    set_active_rc(ready_to_tag, "v1.2.0")
    assert read_state_field(state, "Active RC") == "v1.2.0"


def test_a_run_is_killed_at_the_named_step_and_the_next_one_goes_on_after_it(ready_to_tag):
    result = run_releases(ready_to_tag, "KILL_AT=post-tag-hook; first_run; KILL_AT=finalization-narration; run_again")
    assert result.stdout.splitlines() == ["exit 137", "exit 137"], result.stderr
    steps = (ready_to_tag.base / "steps.log").read_text(encoding="utf-8").split()
    assert steps == ["tag-narration", "post-tag-hook", "finalization-narration"]
    assert ready_to_tag.tag_commit() == ready_to_tag.repo.git("rev-parse", "ai_main")
