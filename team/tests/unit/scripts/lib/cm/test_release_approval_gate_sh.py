"""Tests of scripts/lib/cm/release_approval_gate.sh: a release waits for the approval gate of its RC's current cut."""

from __future__ import annotations

import json
import pathlib
import subprocess
import sys

import pytest

from tests.fixtures.recording_shims import RecordingShims
from tests.fixtures.release_lane import ReleaseLane
from tests.fixtures.release_lane import lane as lane  # the fixture
from tests.fixtures.release_script import lane_files, register_lane
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.fixtures.ship_policy_sandbox import PROJECT, build_lane
from tests.fixtures.ship_policy_sandbox import VERSION as POLICY_VERSION
from tests.unit.shell_harness import BashResult, run_bash

pytestmark = pytest.mark.rule("SHIP-13")

VERSION = "v1.1.0"

NOT_DONE = "cm-release.approval-gate-not-done"
UNREADABLE = "cm-release.approval-gate-unreadable"

# Two cuts of VERSION on one day: the first was canceled at 11:00, the second is open since 12:00.
EARLIER_GATE = f"HUMAN-APPROVE-{VERSION}-003"
EARLIER_OPEN_TASK = "CM-20260115-001-open-rc"
CANCELED_AT = "2026-01-15T11:00:00+00:00"
CURRENT_GATE = f"HUMAN-APPROVE-{VERSION}-013"
CURRENT_OPEN_TASK = "CM-20260115-011-open-rc"


def _write_gate(tasks: pathlib.Path, gate: str, state: str, *sections: tuple[str, str]) -> None:
    """A gate task's folder."""
    folder = tasks / gate
    folder.mkdir()
    body = "".join(f"\n## {heading}\n{value}\n" for heading, value in sections)
    (folder / "README.md").write_text(f"# Task: {gate}\n{body}", encoding="utf-8")
    (folder / "status.md").write_text(f"# Status\n\n## State\n{state}\n", encoding="utf-8")


def _open_current_cut(lane: ReleaseLane, opened_by: str = CURRENT_OPEN_TASK) -> None:
    (lane.project / "release-state.md").write_text(
        f"# Release State\n\n## Active RC\n{VERSION}\n\n## RC Opened At\n2026-01-15T12:00:00Z\n\n"
        f"## RC Opened By Task\n{opened_by}\n",
        encoding="utf-8",
    )


def _write_current_gate(lane: ReleaseLane, state: str) -> None:
    _write_gate(
        lane.project / "tasks",
        CURRENT_GATE,
        state,
        ("Prerequisites", "- CODER-20260115-012-work"),
        ("RC Open Task", CURRENT_OPEN_TASK),
        ("Created At", "2026-01-15T11:30:00+00:00"),
    )


def _write_earlier_gate(lane: ReleaseLane, state: str) -> None:
    _write_gate(
        lane.project / "tasks",
        EARLIER_GATE,
        state,
        ("Prerequisites", "- CODER-20260115-002-work"),
        ("RC Open Task", EARLIER_OPEN_TASK),
        ("Created At", "2026-01-15T09:00:00+00:00"),
    )


def _check(lane: ReleaseLane) -> BashResult:
    """Run the stage; the word "released" follows when it lets the release go on."""
    return lane.run("source scripts/lib/cm/release_approval_gate.sh; cm_release_approval_gate_check; echo released")


def _errors(result: BashResult) -> list[str]:
    return [line.split(":", 1)[1].strip() for line in result.stderr.splitlines() if line.startswith("error:")]


@pytest.mark.parametrize("state", ["DONE", "WONT-DO"])
def test_only_a_done_gate_lets_the_release_go_on(lane, state):
    _open_current_cut(lane)
    _write_current_gate(lane, state)

    result = _check(lane)

    if state == "DONE":
        assert result.returncode == 0, result.stderr
        assert result.stdout.splitlines()[-1] == "released"
    else:
        assert result.returncode == 1, result.stderr
        assert "released" not in result.stdout.splitlines()
        assert _errors(result) == [NOT_DONE]
        assert CURRENT_GATE in result.stderr
        assert "\nmessage:" in result.stderr and "\nremedy:" in result.stderr


def test_an_rc_with_no_gate_of_its_own_passes_with_one_line(lane):
    _open_current_cut(lane)
    _write_gate(lane.project / "tasks", f"HUMAN-APPROVE-{VERSION}0-003", "WAITING")

    result = _check(lane)

    assert result.returncode == 0, result.stderr
    step, line, end = result.stdout.splitlines()
    assert step.startswith("[Step ")
    assert VERSION in line
    assert end == "released"
    assert result.stderr == ""


def test_the_check_is_given_the_release_state_that_tells_an_earlier_cuts_gate_apart(lane):
    """The current cut was opened by hand: the record of the cancel alone shows the rejected gate is not its own."""
    _open_current_cut(lane, opened_by="none")
    _write_earlier_gate(lane, "WONT-DO")
    _write_current_gate(lane, "DONE")
    history = lane.project / "release-state" / "history"
    history.mkdir(parents=True)
    record = {"rc": VERSION, "closed_at": CANCELED_AT, "outcome": "cancelled"}
    (history / f"{VERSION}-20260115T110000Z.json").write_text(json.dumps(record), encoding="utf-8")

    result = _check(lane)

    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines()[-1] == "released"


@pytest.mark.parametrize(("key", "readable"), [(NOT_DONE, True), (UNREADABLE, False)], ids=["not-done", "unreadable"])
def test_a_refusal_comes_before_the_ship_policy_and_leaves_the_dev_tree_as_it_was_found(
    tmp_path, recording_shims: RecordingShims, key, readable
):
    """Runs the real release.sh on an RC whose report makes the ship policy write a HALT."""
    lane = build_lane(tmp_path, "trigger-2", "matrix")
    register_lane(lane)
    _write_gate(lane.project_root / "tasks", f"HUMAN-APPROVE-{POLICY_VERSION}-003", "WAITING" if readable else "DONE")
    subprocess.run(["git", "-C", str(lane.repo), "checkout", "-q", "-b", "work", "main"], check=True)
    if not readable:
        recording_shims.add("python3", body=f'[[ "$*" == *approval_gate* ]] && exit 3\nexec "{sys.executable}" "$@"')
    env = build_scrubbed_env(
        home_dir=tmp_path,
        extra_path_dirs=[recording_shims.bin_dir],
        extra_env={
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(lane.root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp"),
        },
    )
    before = lane_files(lane)

    result = run_bash(tmp_path, f"bash scripts/cm/release.sh --project {PROJECT}", base_env=env)

    assert result.returncode == 1, result.stderr
    assert _errors(result) == [key]
    after = lane_files(lane)
    changed = {name for name in before.keys() | after.keys() if before.get(name) != after.get(name)}
    # The record of the refusal itself, and git's own diary and stat cache, which every checkout rewrites.
    assert changed <= {
        f"kanban/projects/{PROJECT}/refusal-ledger.md",
        "dev_repo/.git/logs/HEAD",
        "dev_repo/.git/index",
    }
    assert (lane.repo / ".git" / "HEAD").read_text(encoding="utf-8") == "ref: refs/heads/work\n"


@pytest.mark.rule("SHIP-13", "REL-28")
def test_a_refusal_returns_the_dev_tree_to_where_it_was_found_when_only_the_post_checkout_hook_fails(tmp_path):
    """Runs the real release.sh: its Step 4a checkout and the refusal's checkout back both meet the failing hook."""
    lane = build_lane(tmp_path, "trigger-2", "matrix")
    register_lane(lane)
    _write_gate(lane.project_root / "tasks", f"HUMAN-APPROVE-{POLICY_VERSION}-003", "WAITING")
    subprocess.run(["git", "-C", str(lane.repo), "checkout", "-q", "-b", "work", "main"], check=True)
    hook = lane.repo / ".git" / "hooks" / "post-checkout"
    hook.write_text(f"#!/bin/sh\necho \"$*\" >> '{tmp_path / 'hook.log'}'\nexit 1\n", encoding="utf-8")
    hook.chmod(0o755)
    env = build_scrubbed_env(
        home_dir=tmp_path,
        extra_env={
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(lane.root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp"),
        },
    )

    result = run_bash(tmp_path, f"bash scripts/cm/release.sh --project {PROJECT}", base_env=env)

    assert result.returncode == 1, result.stderr
    assert _errors(result) == [NOT_DONE]
    assert "Returned the working copy" in result.stdout
    assert "could not be returned" not in result.stderr
    assert (lane.repo / ".git" / "HEAD").read_text(encoding="utf-8") == "ref: refs/heads/work\n"
    assert len((tmp_path / "hook.log").read_text(encoding="utf-8").splitlines()) == 2
    assert len([line for line in result.stderr.splitlines() if "post-checkout" in line and "exited 1" in line]) == 2
