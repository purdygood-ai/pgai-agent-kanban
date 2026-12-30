"""Tests of tests/fixtures/release_lane.py."""

from __future__ import annotations

import pytest

from tests.fixtures.release_lane import lane as lane  # a fixture "squashed" builds on
from tests.fixtures.release_lane import squashed as squashed  # the fixture

pytestmark = pytest.mark.rule("TEST-29")


def test_a_stage_runs_with_the_releases_libraries_and_globals_on_the_open_rc(lane):
    assert lane.repo.git("diff", "--name-only", "ai_main", "ai_rc/v1.1.0") == "feature.txt"
    result = lane.run('declare -F cm_halt; echo "$ACTIVE_RC $RC_BRANCH $_CM_PUSH_TO_REMOTE $EXTRA"', EXTRA="more")
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == ["cm_halt", "v1.1.0 ai_rc/v1.1.0 false more"]
    assert not lane.halt_file.exists() and not lane.inbox() and lane.tag_commit() == ""


def test_a_squashed_lane_has_the_rc_on_main_and_gets_its_tag_from_the_finalize_stage(squashed):
    lane = squashed.lane
    assert squashed.main() == squashed.release
    assert lane.repo.git("rev-parse", f"{squashed.release}^") == squashed.before
    assert lane.repo.git("show", f"{squashed.release}:feature.txt") == "feature"
    assert lane.tag_commit() == ""
    result = squashed.finalize()
    assert result.returncode == 9, result.stderr
    assert "post-tag tagged" in result.stdout.splitlines()
    assert lane.tag_commit() == squashed.release
