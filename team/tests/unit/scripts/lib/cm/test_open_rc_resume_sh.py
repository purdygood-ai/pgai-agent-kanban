"""Tests of team/scripts/lib/cm/open_rc_resume.sh: a killed open-rc.sh is finished by the same command, no other."""

from __future__ import annotations

import json
import signal

import pytest

from pgai_agent_kanban.cm.bundle_family import compute_family_key
from tests.fixtures.open_lane import STEPS, OpenLane
from tests.fixtures.open_lane import lane as lane  # the fixture

VERSION = "v1.4.0"
RC_BRANCH = f"ai_rc/{VERSION}"
CM_TASK = "CM-20260115-001-open-rc"


def _kill_after(lane: OpenLane, step: str) -> None:
    """Open the RC for CM_TASK, killed as soon as *step* has done its work; the next run meets no kill."""
    command, match = STEPS[step]
    shim = lane.wrap(command, match, f'"$real" "$@"; {lane.signal("KILL")}; exit 0')
    result = lane.run(VERSION, CM_TASK)
    shim.path.unlink()
    assert result.returncode == -signal.SIGKILL, result.stderr
    assert lane.field("Active RC") == VERSION


def _second_try_of_a_requirement(lane: OpenLane) -> None:
    """Give the version a requirements file whose first RC was cancelled, so this open is attempt 2."""
    requirements = lane.project / "requirements"
    requirements.mkdir(exist_ok=True)
    (requirements / f"{VERSION}-widget.md").write_text("# Add the widget\n", encoding="utf-8")
    cancelled = {
        "rc": "v1.3.0",
        "outcome": "cancelled",
        "attempt": 1,
        "family_key": compute_family_key(["widget.md"]),
        "closed_at": "2026-01-14T08:00:00Z",
    }
    lane.record.parent.mkdir()
    (lane.record.parent / "v1.3.0.json").write_text(json.dumps(cancelled), encoding="utf-8")


@pytest.mark.rule("REL-18")
@pytest.mark.parametrize("step", ["the release-state write", "the branch cut", "the push"])
def test_the_same_command_finishes_a_killed_open_with_one_branch_the_same_commit_and_attempt(lane, step):
    _second_try_of_a_requirement(lane)
    commit = lane.repo.git("rev-parse", "ai_main")
    _kill_after(lane, step)
    was_pushed = step == "the push"
    assert (RC_BRANCH in lane.repo.git("branch", "--list", RC_BRANCH)) == (step != "the release-state write")
    assert (RC_BRANCH in lane.repo.remote_git("branch", "--list", RC_BRANCH)) == was_pushed
    record = lane.record.read_bytes() if was_pushed else None
    if step != "the release-state write":
        # Main moves on before the re-run: the branch that exists must not follow it.
        newer = lane.repo.git(
            "commit-tree",
            "ai_main^{tree}",
            "-p",
            "ai_main",
            "-m",
            "a newer commit of main",
        )
        lane.repo.git("push", "-q", "origin", f"{newer}:refs/heads/ai_main")

    result = lane.run(VERSION, CM_TASK)

    assert result.returncode == 0, result.stderr
    assert (lane.field("Active RC"), lane.field("RC Opened By Task")) == (
        VERSION,
        CM_TASK,
    )
    for git in (lane.repo.git, lane.repo.remote_git):
        assert git("for-each-ref", "--format=%(refname)", "refs/heads").splitlines() == [
            "refs/heads/ai_main",
            f"refs/heads/{RC_BRANCH}",
        ]
        assert git("rev-parse", RC_BRANCH) == commit
    assert lane.repo.git("rev-parse", "--abbrev-ref", "HEAD") == "ai_main"
    opened = json.loads(lane.record.read_text(encoding="utf-8"))
    assert (opened["outcome"], opened["attempt"]) == ("in_progress", 2)
    if was_pushed:
        assert lane.record.read_bytes() == record


@pytest.mark.rule("REL-18")
@pytest.mark.parametrize("task", [["CM-20260115-009-open-rc"], []], ids=["another-task-id", "no-task-id"])
def test_a_killed_open_is_not_taken_over_by_another_task(lane, task):
    _kill_after(lane, "the push")
    before = lane.everything()

    result = lane.run(VERSION, *task)

    assert result.returncode == 1, result.stdout
    assert "cm-open-rc.active-rc-exists" in result.stderr
    assert lane.everything() == before


@pytest.mark.rule("REL-18")
def test_the_same_command_adds_no_second_commit_to_a_branch_with_refreshed_documents(lane):
    """The rollup of an earlier release arrives after the kill, so the pace in the documents is stale again."""
    block = "<!-- MEASURED-PACE-GENERATED:BEGIN -->\n<!-- MEASURED-PACE-GENERATED:END -->\n"
    for doc in ("README.md", "HOW_TO.md"):
        lane.repo.commit(doc, block, doc)
    # A project that never pushes: the commits of the branch here are what is looked at.
    cfg = lane.project / "project.cfg"
    text = cfg.read_text(encoding="utf-8")
    cfg.write_text(text.replace("[project]\n", "[project]\npush_to_remote = false\n"), encoding="utf-8")
    _kill_after(lane, "the per-RC record write")
    commit = lane.repo.git("rev-parse", RC_BRANCH)
    assert commit != lane.repo.git("rev-parse", "ai_main"), "the open refreshed no document"
    rollups = lane.project / "metrics" / "rc"
    rollups.mkdir(parents=True)
    rollup = {
        "rc": "v1.3.0",
        "outcome": "shipped",
        "wall_time_minutes": 60,
        "tasks": {"total": 2, "by_agent": {"coder": 2}},
    }
    (rollups / "v1.3.0.json").write_text(json.dumps(rollup), encoding="utf-8")

    result = lane.run(VERSION, CM_TASK)

    assert result.returncode == 0, result.stderr
    assert lane.repo.git("rev-parse", RC_BRANCH) == commit


@pytest.mark.rule("REL-28", "REL-18")
def test_a_failed_resume_returns_the_dev_tree_to_main_when_only_the_post_checkout_hook_fails(lane):
    _kill_after(lane, "the branch cut")
    kept = lane.repo.git("rev-parse", RC_BRANCH)
    lane.repo.post_checkout_hook(lane.base / "hook.log", 1)
    lane.wrap("git", STEPS["the push"][1], "exit 128")

    result = lane.run(VERSION, CM_TASK)

    assert result.returncode == 1, result.stderr
    assert "Rolled back: dev tree returned to ai_main." in result.stderr
    assert "WARNING: could not check out ai_main" not in result.stderr
    assert lane.repo.git("symbolic-ref", "--short", "HEAD") == "ai_main"
    assert lane.repo.git("rev-parse", RC_BRANCH) == kept
