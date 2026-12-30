"""Tests of tests/fixtures/git_lane.py."""

from __future__ import annotations

import pytest

from tests.fixtures.git_lane import GitLane

pytestmark = pytest.mark.rule("TEST-29")

_SOURCE = "ai_rc/v0.2.0"
_TASK = "CODER-20260115-001-add-login"


@pytest.fixture
def lane(two_project_root, tmp_path, recording_shims, throwaway_repo) -> GitLane:
    return GitLane(two_project_root, tmp_path, recording_shims, throwaway_repo, source=_SOURCE)


def test_commits_are_added_to_a_branch_without_moving_the_dev_tree(lane):
    before = lane.repo.git("rev-parse", "HEAD")

    tip = lane.advance(_SOURCE, "one.txt", "two.txt")

    assert lane.branches()[_SOURCE] == tip == lane.tip(_SOURCE)
    assert lane.repo.git("rev-list", "--count", f"{before}..{tip}") == "2"
    assert lane.repo.git("rev-parse", "HEAD") == before


def test_a_dispatched_task_gets_a_worktree_cut_from_the_lanes_source_branch(lane):
    tip = lane.advance(_SOURCE, "one.txt")
    lane.add_git_task(_TASK)

    [worktree] = lane.dispatch(_TASK)

    assert lane.head(worktree) == (f"ai_feature/{_TASK}", tip)
