"""Tests of team/scripts/lib/cm/release_resume.sh: a release killed after its tag is finished by running it again."""

from __future__ import annotations

import pytest

from pgai_agent_kanban.cm.read_state_field import read_state_field
from tests.fixtures.release_lane import ReleaseLane
from tests.fixtures.release_lane import lane as lane  # the fixture
from tests.fixtures.release_reruns import ready_to_tag as ready_to_tag  # the fixture
from tests.fixtures.release_reruns import run_releases, set_active_rc
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import BashResult, run_bash

pytestmark = pytest.mark.rule("REL-18")

VERSION = "v1.1.0"
TAG = f"ai_{VERSION}"
RC_BRANCH = f"ai_rc/{VERSION}"

#: What bash reports for a run ended by SIGKILL.
KILLED = 137


def _keep_local(lane: ReleaseLane) -> None:
    """Make the project one that never pushes."""
    cfg = lane.project / "project.cfg"
    text = cfg.read_text(encoding="utf-8")
    cfg.write_text(text.replace("[project]\n", "[project]\npush_to_remote = false\n"), encoding="utf-8")


def _run(lane: ReleaseLane, script: str, *, setup: str = ":", push: bool = False) -> list[str]:
    """Run *script* with run_releases; the exit status of each, in order."""
    result = run_releases(lane, script, setup=setup, push=push)
    assert "exit " in result.stdout, result.stderr
    return [line.removeprefix("exit ") for line in result.stdout.splitlines() if line.startswith("exit ")]


def _state(lane: ReleaseLane) -> str:
    return (lane.project / "release-state.md").read_text(encoding="utf-8")


def _field(lane: ReleaseLane, name: str) -> str:
    return read_state_field(str(lane.project / "release-state.md"), name)


def _assert_released(lane: ReleaseLane, release: str) -> None:
    """The release of *release*, main's commit before the close, is closed and nothing of the close is left over."""
    assert lane.repo.git("rev-parse", "ai_main") == release
    assert lane.tag_commit() == release
    assert lane.repo.git("branch", "--list", RC_BRANCH) == ""
    assert (_field(lane, "Active RC"), _field(lane, "Last Released")) == ("none", VERSION)
    assert not lane.halt_file.exists()
    assert list((lane.project / "release-state").glob("*.closing")) == []


@pytest.mark.parametrize("part", range(5))
def test_a_release_killed_after_each_post_tag_step_finishes_the_rest_once_each(ready_to_tag, part):
    """The run is killed after every step of one fifth of the close in turn, then run to its end."""
    _keep_local(ready_to_tag)
    release = ready_to_tag.repo.git("rev-parse", "ai_main")
    script = f"""
mapfile -t steps < <(cm_release_close_steps)
printf '%s\\n' "${{steps[@]}}" > "$STEP_LOG.expected"
unset 'steps[-1]'  # the last step ends the release: there is nothing left to finish after it
size=$(( (${{#steps[@]}} + 4) / 5 ))
next=first_run
for step in "${{steps[@]:{part} * size:size}}"; do KILL_AT=$step; $next; next=run_again; done
KILL_AT=; run_again"""

    exits = _run(ready_to_tag, script)

    assert exits[:-1] == [str(KILLED)] * (len(exits) - 1) and len(exits) > 2
    assert exits[-1] == "0"
    steps = (ready_to_tag.base / "steps.log").read_text(encoding="utf-8").split()
    assert steps == (ready_to_tag.base / "steps.log.expected").read_text(encoding="utf-8").split()
    _assert_released(ready_to_tag, release)


AUTO_SHIP = (
    "_CM_AUTO_SHIP_EVENTS=($'2026-01-15T12:00:00Z\\t2\\tcm-release.trigger-2.systemic-risk-high\\t'); "
    "_VERIFICATION_UNVERIFIED=yes; _TESTER_TASK_ID=TESTER-20260115-001-verify"
)


@pytest.mark.parametrize(
    ("step", "heading", "setup"),
    [
        ("auto-resolve-event", "Auto-Resolve Event", "_CM_AUTORESOLVE_LOG=$'--- squash ---\\n  - gone.txt\\n'"),
        ("operator-override-event", "Operator Override", f"_cm_record_operator_override_event {VERSION} a.stop reason"),
        ("auto-ship-events", "Auto-Ship Event", AUTO_SHIP),
        ("campaign-spend", "Campaign Spend Event", ":"),
        ("auto-push", "Push Lag Event", ":"),
    ],
    ids=["auto-resolve", "operator-override", "auto-ship-and-its-inbox-entry", "campaign-spend", "push-lag"],
)
def test_a_kill_between_a_post_write_and_its_record_never_writes_it_twice(ready_to_tag, step, heading, setup):
    push = step == "auto-push"
    if push:
        refuse = ready_to_tag.repo.remote / "hooks" / "pre-receive"
        refuse.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
        refuse.chmod(0o755)
    else:
        _keep_local(ready_to_tag)
    if step == "campaign-spend":
        (ready_to_tag.project / "DEFER-LOW-BUGS").write_text(f"until={VERSION}\n", encoding="utf-8")
    # The re-run is stopped once it has recorded the step: what the later steps do is not looked at here.
    script = f"KILL_UNRECORDED={step}; first_run; KILL_UNRECORDED=; KILL_AT={step}; run_again"

    exits = _run(ready_to_tag, script, setup=setup, push=push)

    assert exits == [str(KILLED)] * 2
    assert _state(ready_to_tag).count(f"## {heading}\n") == 1
    assert len(ready_to_tag.inbox()) == (1 if step == "auto-ship-events" else 0)


def test_a_campaign_file_removed_before_its_spend_was_recorded_is_spent_once_by_the_rerun(ready_to_tag):
    _keep_local(ready_to_tag)
    campaign = ready_to_tag.project / "DEFER-LOW-BUGS"
    campaign.write_text(f"until={VERSION}\n", encoding="utf-8")

    exits = _run(
        ready_to_tag,
        "first_run; KILL_AT=campaign-spend; run_again",
        setup="_cm_release_campaign_spend_append_audit() { kill -KILL $BASHPID; }",
    )

    assert exits == [str(KILLED)] * 2
    assert not campaign.exists()
    assert _state(ready_to_tag).count("## Campaign Spend Event\n") == 1


def test_a_rerun_with_another_version_active_exits_1_and_changes_nothing_but_one_inbox_entry(ready_to_tag):
    _keep_local(ready_to_tag)
    assert _run(ready_to_tag, "KILL_AT=rc-branch-local-delete; first_run") == [str(KILLED)]
    set_active_rc(ready_to_tag, "v1.2.0")

    def everything_else() -> tuple:
        files = {path: path.read_bytes() for path in ready_to_tag.project.rglob("*") if path.is_file()}
        files.pop(ready_to_tag.project / "operator-inbox.md", None)
        return files, ready_to_tag.repo.git("for-each-ref"), ready_to_tag.repo.git("status", "--porcelain")

    before = everything_else()

    assert _run(ready_to_tag, "run_again; run_again") == ["1", "1"]

    assert everything_else() == before
    (entry,) = ready_to_tag.inbox()
    assert VERSION in entry.question


def test_a_rerun_after_a_kill_between_the_squash_and_the_tag_keeps_the_rc_whose_work_is_on_main(lane):
    _keep_local(lane)
    lane.repo.git("checkout", "-q", RC_BRANCH)
    lane.repo.commit("README.md", "written by the RC\n", "a readme")
    lane.repo.git("checkout", "-q", "ai_main")
    lane.repo.git("merge", "-q", "--squash", RC_BRANCH)
    lane.repo.git("commit", "-q", "-m", f"Release {VERSION}")
    # The release's own commit on the RC's file: squashing the RC a second time would conflict with it.
    killed_at = lane.repo.commit(
        "README.md", "written by the RC, with the changelog named\n", "Add CHANGELOG.md reference to README.md"
    )
    set_active_rc(lane, VERSION)
    before = _state(lane)

    exits = _run(lane, "( set -e; PROJECT_ARG=demo; cm_release_preflight; cm_release_squash_to_main ); report $?")

    assert exits == ["0"]
    assert lane.repo.git("rev-parse", "ai_main") == killed_at
    assert lane.repo.git("branch", "--list", "--format=%(refname:short)", RC_BRANCH) == RC_BRANCH
    assert _state(lane) == before
    assert not lane.halt_file.exists()
    assert not lane.inbox()


def test_a_release_ship_rc_tagged_but_could_not_push_is_finished_by_running_the_release(ready_to_tag):
    """Runs the real release.sh: a tag and an RC branch, and no close marker, are what such a ship leaves."""
    repo = ready_to_tag.repo
    release = repo.git("rev-parse", "ai_main")
    repo.git("push", "-q", "origin", RC_BRANCH)
    repo.git("tag", TAG)

    result = _release(ready_to_tag)

    assert result.returncode == 0, result.stderr
    _assert_released(ready_to_tag, release)
    assert repo.remote_git("for-each-ref", "--format=%(refname) %(objectname)").splitlines() == [
        f"refs/heads/ai_main {release}",
        f"refs/tags/{TAG} {release}",
    ]


def _release(lane: ReleaseLane) -> BashResult:
    env = build_scrubbed_env(
        home_dir=lane.base,
        extra_env={
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(lane.root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(lane.base / "temp"),
        },
    )
    return run_bash(lane.base, "bash scripts/cm/release.sh --project demo", base_env=env)


def test_a_release_killed_before_its_post_tag_hook_runs_the_hook_once_on_the_rerun(ready_to_tag):
    _keep_local(ready_to_tag)
    ran = ready_to_tag.base / "hook-ran"
    hook = ready_to_tag.project / "hooks" / "cm-release-post-tag.sh"
    hook.parent.mkdir(exist_ok=True)
    hook.write_text(f"#!/usr/bin/env bash\necho ran >> '{ran}'\n", encoding="utf-8")
    hook.chmod(0o755)

    exits = _run(ready_to_tag, "KILL_AT=tag-narration; first_run; KILL_AT=post-tag-hook; run_again; run_again")

    # The second re-run finds the hook step recorded and goes on to the end.
    assert exits == [str(KILLED), str(KILLED), "0"]
    assert ran.read_text(encoding="utf-8") == "ran\n"


def test_a_rerun_with_another_version_active_runs_no_post_tag_step_that_was_left(ready_to_tag):
    _keep_local(ready_to_tag)
    assert _run(ready_to_tag, "KILL_AT=tag-narration; first_run") == [str(KILLED)]
    set_active_rc(ready_to_tag, "v1.2.0")
    refs = ready_to_tag.repo.git("for-each-ref")

    assert _run(ready_to_tag, "run_again") == ["1"]

    assert ready_to_tag.repo.git("for-each-ref") == refs
    assert (ready_to_tag.base / "steps.log").read_text(encoding="utf-8").split() == ["tag-narration"]
    assert len(ready_to_tag.inbox()) == 1


def test_an_rc_that_got_new_work_after_its_tag_is_not_closed_as_the_tagged_release(ready_to_tag):
    _keep_local(ready_to_tag)
    repo = ready_to_tag.repo
    assert _run(ready_to_tag, "KILL_AT=tag-narration; first_run") == [str(KILLED)]
    repo.git("checkout", "-q", RC_BRANCH)
    late = repo.commit("late.txt", "work the tag does not hold\n", "late work")
    repo.git("checkout", "-q", "ai_main")
    before = _state(ready_to_tag)

    _run(ready_to_tag, "run_again")

    assert repo.git("rev-parse", RC_BRANCH) == late
    assert _state(ready_to_tag) == before


@pytest.mark.rule("REL-28")
def test_a_tagged_release_is_finished_when_only_the_post_checkout_hook_fails(ready_to_tag):
    repo = ready_to_tag.repo
    release = repo.git("rev-parse", "ai_main")
    repo.git("push", "-q", "origin", RC_BRANCH)
    repo.git("tag", TAG)
    repo.post_checkout_hook(ready_to_tag.base / "hook.log", 1)

    result = _release(ready_to_tag)

    assert result.returncode == 0, result.stderr
    assert "checking out ai_main to finish its close" in result.stdout
    _assert_released(ready_to_tag, release)
    assert any("post-checkout" in line and "exited 1" in line for line in result.stderr.splitlines())
