"""Tests of team/pgai_agent_kanban/cm/release_resolve.py: the release's own cancel after a squash conflict."""

from __future__ import annotations

import json
import pathlib
import re

import pytest

from pgai_agent_kanban.cm.release_resolve import OUTCOME_CANCELLED, OUTCOME_HALT, resolve_squash_conflict_for_release
from pgai_agent_kanban.ops.context import OpsContext
from pgai_agent_kanban.overwatch import inbox
from tests.fixtures.recording_shims import RecordingShims, Shim
from tests.fixtures.ship_policy_sandbox import PROJECT, VERSION, ShipPolicyLane, build_lane
from tests.fixtures.throwaway_repo import ThrowawayRepo

MAIN = "ai_main"
RC = f"ai_rc/{VERSION}"
_CANCEL = "scripts/cm/cancel-rc.sh"
_TIP_RE = re.compile(r"the cancelled RC's tip was ([0-9a-f]{40})")


@pytest.fixture(autouse=True)
def _role_may_contact_the_remote(monkeypatch):
    """The release runs as the cm role, the one role that asks the remote."""
    monkeypatch.setenv("PGAI_AGENT_ROLE", "cm")


def _lane(tmp_path: pathlib.Path, repo: ThrowawayRepo, *, push: bool = True) -> ShipPolicyLane:
    """A project whose RC ``ai_rc/<version>`` holds one task merge, in *repo*, pushed to its remote."""
    lane = build_lane(tmp_path, "trigger-3", None)
    (lane.root / "projects.cfg").write_text(f"[project:{PROJECT}]\npriority=1\nenabled=true\n", encoding="utf-8")
    (lane.project_root / "project.cfg").write_text(
        f"[project]\ndev_tree_path = {repo.tree}\nbranch_prefix = ai_\npush_to_remote = {str(push).lower()}\n\n"
        "[release]\nmax_rc_retries = 3\n",
        encoding="utf-8",
    )
    (lane.project_root / "release-state").mkdir()
    (lane.project_root / "release-state" / f"{VERSION}.json").write_text(
        json.dumps({"rc": VERSION, "attempt": 1, "outcome": "open"}), encoding="utf-8"
    )
    feature = "ai_feature/CODER-20260601-002-build"
    repo.git("checkout", "-q", "-b", RC)
    repo.git("checkout", "-q", "-b", feature)
    repo.commit("app.txt", "rc side\n", "work")
    repo.git("checkout", "-q", RC)
    repo.git("merge", "-q", "--no-ff", "--no-edit", feature)
    repo.git("branch", "-q", "-D", feature)
    repo.git("push", "-q", "origin", RC)
    repo.git("checkout", "-q", MAIN)
    return lane


def _cancel_script(shims: RecordingShims, lane: ShipPolicyLane) -> Shim:
    return shims.add(_CANCEL, at=lane.root / _CANCEL)


def _resolve(lane: ShipPolicyLane, repo: ThrowawayRepo):
    return resolve_squash_conflict_for_release(
        str(lane.root),
        PROJECT,
        VERSION,
        rc_branch=RC,
        main_branch=MAIN,
        main_sha=repo.git("rev-parse", MAIN),
        rc_tip=repo.git("rev-parse", RC),
        paths=["app.txt"],
        repo_root=str(repo.tree),
    )


def _entry(lane: ShipPolicyLane) -> inbox.InboxEntry:
    (entry,) = inbox.list_open(OpsContext(kanban_root=lane.root), PROJECT)
    return entry


def _named_tip(lane: ShipPolicyLane) -> str:
    return _TIP_RE.search(_entry(lane).meanwhile).group(1)


@pytest.mark.rule("REL-25")
@pytest.mark.parametrize("hotfixes", [1, 2])
def test_a_hotfix_only_the_remote_has_is_taken_in_and_named_by_the_cancel(
    tmp_path, throwaway_repo, recording_shims, hotfixes
):
    lane = _lane(tmp_path, throwaway_repo)
    cancel = _cancel_script(recording_shims, lane)
    made = [
        throwaway_repo.commit_on_remote(f"hotfix{n}.txt", "fix\n", f"Fix number {n}", branch=RC)
        for n in range(hotfixes)
    ]

    result = _resolve(lane, throwaway_repo)

    assert (result.outcome, len(cancel.calls)) == (OUTCOME_CANCELLED, 1)
    tip = _named_tip(lane)
    for commit in made:
        throwaway_repo.git("merge-base", "--is-ancestor", commit, tip)
    # The entry's own command brings the work back.
    recover = re.search(r"`git -C \S+ branch (\S+) ([0-9a-f]{40})`", _entry(lane).how_to_answer)
    assert recover and recover.group(2) == tip
    assert throwaway_repo.git("show", f"{tip}:hotfix0.txt") == "fix"


@pytest.mark.rule("REL-25")
def test_remote_commits_that_cannot_be_fast_forwarded_stop_the_cancel_and_the_entry_says_why(
    tmp_path, throwaway_repo, recording_shims
):
    lane = _lane(tmp_path, throwaway_repo)
    cancel = _cancel_script(recording_shims, lane)
    hotfix = throwaway_repo.commit_on_remote("hotfix.txt", "fix\n", "Fix the login crash", branch=RC)
    throwaway_repo.git("checkout", "-q", RC)
    ours = throwaway_repo.commit("apart.txt", "apart\n", "a commit of the dev tree's own")
    throwaway_repo.git("checkout", "-q", MAIN)

    result = _resolve(lane, throwaway_repo)

    assert (result.outcome, cancel.calls) == (OUTCOME_HALT, [])
    assert throwaway_repo.git("rev-parse", RC) == ours
    assert throwaway_repo.remote_git("rev-parse", RC) == hotfix
    assert f"origin/{RC}" in _entry(lane).question and "fast-forward" in _entry(lane).question


@pytest.mark.rule("REL-25")
@pytest.mark.parametrize(
    "case",
    ["nothing-only-the-remote-has", "a-direct-commit-in-the-dev-tree", "no-rc-branch-on-the-remote"],
)
def test_with_no_commit_only_the_remote_has_the_cancel_names_the_dev_trees_tip(
    tmp_path, throwaway_repo, recording_shims, case
):
    lane = _lane(tmp_path, throwaway_repo)
    cancel = _cancel_script(recording_shims, lane)
    if case == "a-direct-commit-in-the-dev-tree":
        throwaway_repo.git("checkout", "-q", RC)
        throwaway_repo.commit("hotfix.txt", "fix\n", "Fix the login crash")
        throwaway_repo.git("checkout", "-q", MAIN)
    elif case == "no-rc-branch-on-the-remote":
        throwaway_repo.git("push", "-q", "origin", "--delete", RC)
    tip = throwaway_repo.git("rev-parse", RC)

    result = _resolve(lane, throwaway_repo)

    assert (result.outcome, len(cancel.calls)) == (OUTCOME_CANCELLED, 1)
    assert _named_tip(lane) == tip


@pytest.mark.rule("REL-25")
def test_a_project_that_does_not_push_is_not_asked_for_its_remote(tmp_path, throwaway_repo, recording_shims):
    lane = _lane(tmp_path, throwaway_repo, push=False)
    cancel = _cancel_script(recording_shims, lane)
    tip = throwaway_repo.git("rev-parse", RC)
    throwaway_repo.commit_on_remote("hotfix.txt", "fix\n", "Fix the login crash", branch=RC)
    # A fetch of the remote's RC branch would write this ref again.
    throwaway_repo.git("update-ref", "-d", f"refs/remotes/origin/{RC}")

    result = _resolve(lane, throwaway_repo)

    assert (result.outcome, len(cancel.calls)) == (OUTCOME_CANCELLED, 1)
    assert _named_tip(lane) == tip
    assert throwaway_repo.git("for-each-ref", f"refs/remotes/origin/{RC}") == ""
