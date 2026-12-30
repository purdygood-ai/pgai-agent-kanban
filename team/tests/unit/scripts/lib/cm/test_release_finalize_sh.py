"""Tests of scripts/lib/cm/release_finalize.sh: what must hold before a release tag is cut, and what a stop leaves."""

from __future__ import annotations

import pytest

from tests.fixtures.release_lane import lane as lane  # a fixture "squashed" builds on
from tests.fixtures.release_lane import squashed as squashed  # the fixture
from tests.unit.shell_harness import BashResult

VERSION = "v1.1.0"
TAG = f"ai_{VERSION}"
RC_BRANCH = f"ai_rc/{VERSION}"


def _steps(result: BashResult) -> list[str]:
    return [line for line in result.stdout.splitlines() if line.endswith((" tagged", " untagged"))]


@pytest.mark.rule("REL-06")
@pytest.mark.parametrize("stop", ["in-the-post-tag-hook", "in-a-later-step"])
def test_a_stop_after_the_tag_leaves_main_and_the_tag_on_the_release_commit(squashed, stop):
    later = "_cm_release_close_release_state_write() { exit 9; }"
    if stop == "in-the-post-tag-hook":
        result = squashed.finalize(post_tag="exit 9")
    else:
        result = squashed.finalize(post_tag=":", stubs=later)
    assert result.returncode == 9, result.stderr
    assert _steps(result) == ["pre-tag untagged", "resolve untagged", "post-tag tagged"]
    assert squashed.lane.tag_commit() == squashed.release
    assert squashed.main() == squashed.release


@pytest.mark.rule("REL-06")
def test_a_version_file_that_disagrees_with_the_tag_stops_before_the_tag(squashed):
    squashed.lane.repo.commit("VERSION", "v1.0.9\n", "a wrong version")
    result = squashed.finalize()
    assert result.returncode not in (0, 9), result.stderr
    assert "post-tag tagged" not in _steps(result)
    assert squashed.lane.tag_commit() == ""


@pytest.mark.rule("REL-06")
def test_a_release_commit_without_a_version_file_stops_before_the_tag(squashed):
    squashed.lane.repo.git("rm", "-q", "VERSION")
    squashed.lane.repo.git("commit", "-q", "-m", "no version file")
    result = squashed.finalize()
    assert result.returncode not in (0, 9), result.stderr
    assert "post-tag tagged" not in _steps(result)
    assert squashed.lane.tag_commit() == ""


@pytest.mark.rule("REL-06")
def test_a_local_tag_on_another_commit_halts_and_is_not_moved(squashed):
    squashed.lane.repo.git("tag", TAG, squashed.before)
    result = squashed.finalize()
    assert result.returncode == 1, result.stderr
    assert squashed.lane.halt_file.exists()
    assert "post-tag tagged" not in _steps(result)
    assert squashed.lane.tag_commit() == squashed.before


@pytest.mark.rule("REL-06")
def test_a_tag_already_on_the_remote_exits_6_with_one_inbox_entry_and_changes_nothing(squashed):
    lane = squashed.lane
    lane.repo.git("push", "-q", "origin", f"{squashed.before}:refs/tags/{TAG}")
    remote_refs = lane.repo.remote_git("for-each-ref")
    state = (lane.project / "release-state.md").read_bytes()

    result = squashed.finalize(push=True)

    assert result.returncode == 6, result.stderr
    (entry,) = lane.inbox()
    assert TAG in entry.question
    assert not lane.halt_file.exists()
    assert squashed.main() == squashed.before
    assert lane.tag_commit() == ""
    assert lane.repo.git("branch", "--list", RC_BRANCH)
    assert (lane.project / "release-state.md").read_bytes() == state
    assert lane.repo.remote_git("for-each-ref") == remote_refs


@pytest.mark.rule("REL-06", "REL-09")
def test_a_failed_pre_tag_hook_restores_main_and_leaves_one_inbox_entry_and_no_tag(squashed):
    lane = squashed.lane
    copy = lane.base / "hook-copy.sh"
    copy.write_text("#!/bin/bash\nexit 3\n", encoding="utf-8")
    copy.chmod(0o755)
    run_the_copy = (
        f"CM_RESOLVED_HOOK_PATH='{copy}' CM_RESOLVED_HOOK_IS_TEMP=1; "
        '_run_release_hook cm-release-pre-tag "$CM_RESOLVED_HOOK_PATH" --inbox'
    )

    result = squashed.finalize(pre_tag=run_the_copy)

    assert result.returncode == 1, result.stderr
    assert _steps(result) == ["pre-tag untagged"]
    assert lane.tag_commit() == ""
    assert squashed.main() == squashed.before
    assert len(lane.inbox()) == 1
    assert not lane.halt_file.exists()
    assert not copy.exists()


@pytest.mark.rule("REL-09")
def test_a_required_post_tag_hook_that_is_missing_halts_before_there_is_a_tag(squashed):
    lane = squashed.lane
    with (lane.project / "project.cfg").open("a", encoding="utf-8") as cfg:
        cfg.write("\n[hooks]\ncm_release_post_tag_hook_required = true\n")
    find_the_hook = 'cm_resolve_and_enforce_hook demo post-tag "$PROJECT_HOOKS_DIR" "$REPO_ROOT" "$RC_BRANCH"'

    result = squashed.finalize(resolve=find_the_hook)

    assert result.returncode == 1, result.stderr
    assert lane.halt_file.exists()
    assert lane.tag_commit() == ""
    assert squashed.main() == squashed.before
