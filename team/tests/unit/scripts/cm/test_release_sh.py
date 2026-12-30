"""Tests of scripts/cm/release.sh: what the release driver itself adds to its stages."""

from __future__ import annotations

import pathlib
import re
import shlex
import subprocess
import sys

import pytest

from pgai_agent_kanban import task_status
from pgai_agent_kanban.cm.read_state_field import read_state_field
from pgai_agent_kanban.cm.verification_retry import CASE_TESTER_BLOCKED, record_requeue
from pgai_agent_kanban.ops.context import OpsContext
from pgai_agent_kanban.overwatch.inbox import list_open
from tests.fixtures.real_command import real_command
from tests.fixtures.recording_shims import RecordingShims
from tests.fixtures.release_script import (
    lane_files,
    register_lane,
    run_release,
)
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.fixtures.ship_policy_sandbox import (
    PROJECT,
    RC_BRANCH,
    TESTER_TASK,
    VERSION,
    ShipPolicyLane,
    build_lane,
)
from tests.unit.shell_harness import BashResult, run_bash


@pytest.mark.rule("SHIP-05")
def test_a_release_whose_verification_did_not_run_requeues_it_and_exits_4(tmp_path):
    lane = build_lane(tmp_path, "pass", "matrix")
    register_lane(lane)
    status = lane.project_root / "tasks" / TESTER_TASK / "status.md"
    status.write_text(
        "# Status\n\n## State\nBLOCKED\n\n## Blockers\nthe suite did not start\n",
        encoding="utf-8",
    )
    result = run_release(tmp_path, lane)
    assert result.returncode == 4, result.stderr
    assert task_status.section_value(status.read_text(encoding="utf-8"), "State") == "BACKLOG"
    assert not lane.halt_file.exists()
    assert not (lane.repo / ".git" / "refs" / "tags" / VERSION).exists()


@pytest.mark.rule("SHIP-05", "SHIP-06")
def test_a_rerun_while_the_requeued_verification_is_open_exits_4_and_changes_nothing(
    tmp_path,
):
    lane = build_lane(tmp_path, "pass", "matrix")
    register_lane(lane)
    status = lane.project_root / "tasks" / TESTER_TASK / "status.md"
    status.write_text("# Status\n\n## State\nWORKING\n", encoding="utf-8")
    record_requeue(
        lane.project_root,
        VERSION,
        TESTER_TASK,
        case=CASE_TESTER_BLOCKED,
        cause="the suite did not start",
        requeued_by="cm-release",
        now="2026-01-15T12:00:00Z",
    )
    before = lane_files(lane)
    result = run_release(tmp_path, lane)
    assert result.returncode == 4, result.stderr
    after = lane_files(lane)
    # The refusal ledger has its own test (test_release_verification_retry_sh.py); a reflog is git's own diary.
    changed = {name for name in before.keys() | after.keys() if before.get(name) != after.get(name)}
    assert changed <= {
        f"kanban/projects/{PROJECT}/refusal-ledger.md",
        "dev_repo/.git/logs/HEAD",
    }


@pytest.fixture
def lane(tmp_path: pathlib.Path) -> ShipPolicyLane:
    """A registered lane whose RC adds one file and is ready to ship; its repository stands on main."""
    lane = build_lane(tmp_path, "pass", "matrix")
    register_lane(lane)
    _commit(lane, "feature.txt", "feature\n")
    _git(lane, "checkout", "-q", "main")
    return lane


def _git(lane: ShipPolicyLane, *args: str) -> str:
    done = subprocess.run(["git", "-C", str(lane.repo), *args], capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    return done.stdout.strip()


def _commit(lane: ShipPolicyLane, name: str, text: str) -> None:
    path = lane.repo / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    _git(lane, "add", "--", name)
    _git(lane, "commit", "-q", "-m", f"add {name}")


def _add_hook(lane: ShipPolicyLane, phase: str, body: str) -> pathlib.Path:
    hook = lane.project_root / "hooks" / f"cm-release-{phase}.sh"
    hook.parent.mkdir(exist_ok=True)
    hook.write_text(f"#!/bin/bash\n{body}\n", encoding="utf-8")
    hook.chmod(0o755)
    return hook


def _release_with(
    lane: ShipPolicyLane,
    base: pathlib.Path,
    *,
    path: pathlib.Path | None = None,
    **variables: str,
):
    """Run release.sh with commands put ahead on PATH or variables set; its pid is in <base>/release.pid."""
    env = build_scrubbed_env(
        home_dir=base,
        extra_path_dirs=[path] if path else [],
        extra_env={
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(lane.root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(base / "temp"),
            **variables,
        },
    )
    script = f"echo $$ > {shlex.quote(str(base / 'release.pid'))}; exec bash scripts/cm/release.sh --project {PROJECT}"
    result: BashResult = run_bash(base, script, base_env=env)
    return result


def _release_left(lane: ShipPolicyLane) -> dict[str, str]:
    """What a release changes only once every gate has passed, and main, which a stop before that puts back."""
    return {
        "main": _git(lane, "rev-parse", "main"),
        "RC branch": _git(lane, "for-each-ref", f"refs/heads/{RC_BRANCH}", "--format=%(objectname)"),
        "tag": _git(lane, "for-each-ref", f"refs/tags/{VERSION}", "--format=%(objectname)"),
        "Active RC": read_state_field(str(lane.project_root / "release-state.md"), "Active RC"),
    }


@pytest.mark.rule("REL-03")
@pytest.mark.parametrize("gate", ["pre-squash hook", "fidelity gate", "pre-tag hook"])
def test_a_gate_that_vetoes_the_release_leaves_the_rc_open_and_main_as_it_was(tmp_path, lane, gate):
    if gate == "fidelity gate":
        _commit(lane, "foreign.txt", "made on main during the RC\n")
    else:
        _add_hook(lane, gate.removesuffix(" hook"), "exit 3")
    before = _release_left(lane)

    result = run_release(tmp_path, lane)

    assert result.returncode == 1, result.stdout
    assert _release_left(lane) == before
    assert len(list_open(OpsContext(lane.root), PROJECT)) == 1


@pytest.mark.rule("REL-03")
def test_failing_post_tag_steps_do_not_abort_the_tagged_release(tmp_path, lane, recording_shims: RecordingShims):
    marker = tmp_path / "post-tag-ran"
    _add_hook(lane, "post-tag", f"touch {shlex.quote(str(marker))}; exit 3")
    failing = r"pgai_agent_kanban\.(metrics\.|archive)"
    python = recording_shims.add("python3", body=f'[[ "$*" =~ {failing} ]] && exit 3\nexec {sys.executable} "$@"')

    result = _release_with(lane, tmp_path, path=recording_shims.bin_dir)

    assert marker.exists(), result.stderr
    assert any(re.search(failing, " ".join(call)) for call in python.calls)
    assert result.returncode == 0, result.stderr
    after = _release_left(lane)
    assert after["tag"] == after["main"]
    assert (after["RC branch"], after["Active RC"]) == ("", "none")
    assert _git(lane, "show", f"{VERSION}:feature.txt") == "feature"


@pytest.mark.rule("REL-03")
def test_an_uncommitted_change_to_a_tracked_file_is_neither_squashed_nor_lost(tmp_path, lane):
    squashed = tmp_path / "squashed"
    _add_hook(
        lane,
        "pre-tag",
        f"git show main:README.md main:feature.txt > {shlex.quote(str(squashed))}; exit 3",
    )
    edited = lane.repo / "README.md"
    edited.write_text("the operator's edit\n", encoding="utf-8")
    before = _release_left(lane)

    result = run_release(tmp_path, lane)

    assert result.returncode == 1, result.stderr
    assert "feature" in squashed.read_text(encoding="utf-8")
    assert "the operator's edit" not in squashed.read_text(encoding="utf-8")
    assert edited.read_text(encoding="utf-8") == "the operator's edit\n"
    assert _release_left(lane) == before


@pytest.mark.rule("REL-03")
@pytest.mark.parametrize("tag_made", [False, True], ids=["before-the-tag-exists", "after-the-tag-exists"])
def test_a_signal_while_the_tag_is_cut_never_leaves_main_and_the_tag_apart(
    tmp_path, lane, recording_shims: RecordingShims, tag_made
):
    before = _release_left(lane)
    real = shlex.quote(real_command("git"))
    signal = f'kill -TERM "$(cat {shlex.quote(str(tmp_path / "release.pid"))})"'
    cut = f'{real} "$@"; {signal}; exit 0' if tag_made else f"{signal}; exit 1"
    recording_shims.add(
        "git",
        body=f'[[ " $* " == *" tag "*" {VERSION} "* ]] && {{ {cut}; }}\nexec {real} "$@"',
    )

    result = _release_with(lane, tmp_path, path=recording_shims.bin_dir)

    assert result.returncode == 143, result.stderr
    after = _release_left(lane)
    if tag_made:
        assert after["tag"] == after["main"] != before["main"]
        assert (after["RC branch"], after["Active RC"]) == (
            before["RC branch"],
            before["Active RC"],
        )
    else:
        assert after == before


@pytest.mark.rule("REL-03")
def test_a_hangup_before_the_tag_exists_puts_main_back(tmp_path, lane, recording_shims: RecordingShims):
    before = _release_left(lane)
    hang_up = f'kill -HUP "$(cat {shlex.quote(str(tmp_path / "release.pid"))})"; exit 0'
    recording_shims.add(
        "git",
        body=f'[[ " $* " == *" tag "*" {VERSION} "* ]] && {{ {hang_up}; }}\n'
        f'exec {shlex.quote(real_command("git"))} "$@"',
    )

    result = _release_with(lane, tmp_path, path=recording_shims.bin_dir)

    assert result.returncode == 129, result.stderr
    assert _release_left(lane) == before


@pytest.mark.rule("REL-03")
def test_a_failed_git_step_after_the_squash_stops_the_release_and_puts_main_back(
    tmp_path, lane, recording_shims: RecordingShims
):
    before = _release_left(lane)
    git = recording_shims.add(
        "git",
        body='[[ " $* " == *" add --force VERSION "* ]] && { echo "add refused" >&2; exit 1; }\n'
        f'exec {shlex.quote(real_command("git"))} "$@"',
    )

    result = _release_with(lane, tmp_path, path=recording_shims.bin_dir)

    assert any(call[-2:] == ["--force", "VERSION"] for call in git.calls), result.stderr
    assert result.returncode == 1, result.stderr
    assert "cm-release.git-step.failed" in result.stderr
    assert _release_left(lane) == before


@pytest.mark.rule("REL-04")
def test_stray_paths_in_the_squash_are_warned_about_and_squashed_by_default(tmp_path, lane):
    _git(lane, "checkout", "-q", RC_BRANCH)
    _commit(lane, "artifacts/scratch.txt", "stray\n")
    squashed = tmp_path / "squashed"
    # The hook ends the run once the squash is made; what follows is not this rule's.
    _add_hook(
        lane,
        "pre-tag",
        f"git ls-tree -r --name-only main > {shlex.quote(str(squashed))}; exit 3",
    )

    result = run_release(tmp_path, lane)

    assert "artifacts/scratch.txt" in result.stderr
    assert "artifacts/scratch.txt" in squashed.read_text(encoding="utf-8").splitlines()
    assert not lane.halt_file.exists()


@pytest.mark.rule("REL-04")
def test_stray_paths_in_strict_mode_halt_before_the_squash_with_one_inbox_entry(tmp_path, lane):
    _git(lane, "checkout", "-q", RC_BRANCH)
    _commit(lane, "artifacts/scratch.txt", "stray\n")
    main = _git(lane, "rev-parse", "main")

    result = _release_with(lane, tmp_path, CM_SQUASH_STRICT_POLLUTION_GUARD="true")

    assert result.returncode == 1, result.stderr
    assert "artifacts/scratch.txt" in result.stderr
    assert lane.halt_file.exists()
    assert len(list_open(OpsContext(lane.root), PROJECT)) == 1
    assert _git(lane, "rev-parse", "main") == main


def _hold_at_the_approval_gate(lane: ShipPolicyLane) -> None:
    gate = lane.project_root / "tasks" / f"HUMAN-APPROVE-{VERSION}-003"
    gate.mkdir()
    (gate / "README.md").write_text(f"# Task: {gate.name}\n\n## Release Version\n{VERSION}\n", encoding="utf-8")
    (gate / "status.md").write_text("# Status\n\n## State\nWAITING\n", encoding="utf-8")


@pytest.mark.rule("REL-19")
@pytest.mark.parametrize(
    ("stop", "flags", "status"),
    [
        ("halt", ["--detailed-exit"], 7),
        ("halt", [], 1),
        ("approval gate", ["--detailed-exit"], 9),
        ("approval gate", [], 1),
        ("halt", ["--decide-only", "--detailed-exit"], 3),
    ],
    ids=lambda value: value if isinstance(value, str) else None,
)
def test_detailed_exit_tells_a_halt_and_an_approval_refusal_apart(tmp_path, stop, flags, status):
    lane = build_lane(tmp_path, "trigger-2" if stop == "halt" else "pass", "matrix")
    register_lane(lane)
    if stop == "approval gate":
        _hold_at_the_approval_gate(lane)
    before = _release_left(lane)

    result = run_release(tmp_path, lane, *flags)

    assert result.returncode == status, result.stderr
    assert lane.halt_file.exists() == (stop == "halt" and "--decide-only" not in flags)
    assert _release_left(lane) == before


@pytest.mark.rule("REL-19")
def test_a_release_in_a_diagnosis_session_is_refused_before_it_touches_anything(tmp_path, lane, recording_shims):
    git = recording_shims.add("git", passthrough=True)
    before = lane_files(lane)

    result = _release_with(lane, tmp_path, path=recording_shims.bin_dir, PGAI_CM_DIAGNOSIS="1")

    assert result.returncode == 1, result.stdout
    assert "cm-release.diagnosis-session-refused" in result.stderr
    assert git.calls == []
    assert lane_files(lane) == before


# The declared-intent entry of a lane, and the reason a forced release gives.
INTENT = f"{RC_BRANCH} leaves main on purpose, so {VERSION} may ship."


def _declare_intent(lane: ShipPolicyLane, declaration: str) -> None:
    (lane.project_root / "INTENT.md").write_text(
        f"# Intent\n\n## Entries\n\n- 2026-01-15: {declaration}\n", encoding="utf-8"
    )


def _forced_release(base: pathlib.Path, lane: ShipPolicyLane, *flags: str, in_wake: bool) -> tuple[BashResult, bool]:
    """Run release.sh --force on a lane the matrix stops; the result, and whether the stop was passed.

    The pre-squash hook is what runs next once the stop is passed. It ends the run there.
    """
    passed = base / "stop-passed"
    _add_hook(lane, "pre-squash", f"touch {shlex.quote(str(passed))}; exit 3")
    env = build_scrubbed_env(
        home_dir=base,
        extra_env={
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(lane.root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(base / "temp"),
            **({"PGAI_AGENT_WAKE_ACTIVE": "1"} if in_wake else {}),
        },
    )
    command = ["scripts/cm/release.sh", "--project", PROJECT, "--force", *flags]
    result = run_bash(base, f"bash {shlex.join(command)}", base_env=env)
    return result, passed.exists()


@pytest.fixture
def stopped_lane(tmp_path: pathlib.Path) -> ShipPolicyLane:
    """A registered lane whose release the matrix stops at trigger 2."""
    lane = build_lane(tmp_path, "trigger-2", "matrix")
    register_lane(lane)
    return lane


@pytest.mark.rule("SHIP-10")
@pytest.mark.parametrize(
    ("flags", "in_wake", "error"),
    [
        pytest.param([], False, "operator-force.reason-required", id="no-reason"),
        pytest.param(
            ["--reason", " \t "],
            False,
            "operator-force.reason-required",
            id="blank-reason",
        ),
        pytest.param(
            ["--reason", INTENT],
            True,
            "operator-force.agent-wake-refused",
            id="in-an-agent-wake",
        ),
        pytest.param(
            ["--overwatch-lane-b-ship", "--reason", "main may ship."],
            True,
            "overwatch-lane-b.intent-not-matched",
            id="in-a-wake-with-no-matching-intent-entry",
        ),
    ],
)
def test_a_forced_release_without_its_authority_is_refused_and_changes_nothing(
    tmp_path, stopped_lane, flags, in_wake, error
):
    _declare_intent(stopped_lane, INTENT)
    before = _release_left(stopped_lane)

    result, passed = _forced_release(tmp_path, stopped_lane, *flags, in_wake=in_wake)

    assert result.returncode == 1, result.stdout
    assert f"cm-release.{error}" in result.stderr
    assert not passed
    assert not stopped_lane.halt_file.exists()
    assert _release_left(stopped_lane) == before


@pytest.mark.rule("SHIP-10")
@pytest.mark.parametrize("who", ["operator", "overwatch"])
def test_a_forced_release_with_its_authority_passes_the_stop(tmp_path, stopped_lane, who):
    flags = ["--reason", INTENT]
    if who == "overwatch":
        _declare_intent(stopped_lane, INTENT)
        flags.append("--overwatch-lane-b-ship")

    result, passed = _forced_release(tmp_path, stopped_lane, *flags, in_wake=who == "overwatch")

    assert passed, result.stderr


@pytest.mark.rule("SHIP-10")
def test_an_intent_entry_about_a_longer_version_is_no_permission_to_ship(tmp_path, stopped_lane):
    for path in stopped_lane.project_root.rglob("*.md"):
        text = path.read_text(encoding="utf-8")
        path.write_text(text.replace(VERSION, "v1.0.1"), encoding="utf-8")
    _git(stopped_lane, "branch", "-m", RC_BRANCH, "rc/v1.0.1")
    entry = "rc/v1.0.10 leaves main on purpose, so v1.0.10 may ship."
    _declare_intent(stopped_lane, entry)
    before = _release_left(stopped_lane)

    result, passed = _forced_release(
        tmp_path,
        stopped_lane,
        "--overwatch-lane-b-ship",
        "--reason",
        entry,
        in_wake=True,
    )

    assert result.returncode == 1, result.stdout
    assert "cm-release.overwatch-lane-b.intent-not-matched" in result.stderr
    assert "does not name the open release v1.0.1" in result.stderr
    assert not passed
    assert not stopped_lane.halt_file.exists()
    assert _release_left(stopped_lane) == before


@pytest.mark.rule("SHIP-10")
def test_an_intent_entry_is_no_permission_to_ship_when_no_release_is_open(tmp_path, stopped_lane):
    state = stopped_lane.project_root / "release-state.md"
    state.write_text(state.read_text(encoding="utf-8").replace(f"## Active RC\n{VERSION}", "## Active RC\nnone"))
    _declare_intent(stopped_lane, INTENT)

    result, passed = _forced_release(
        tmp_path, stopped_lane, "--overwatch-lane-b-ship", "--reason", INTENT, in_wake=True
    )

    assert result.returncode == 1, result.stdout
    assert "cm-release.overwatch-lane-b.intent-not-matched" in result.stderr
    assert "names no open release" in result.stderr
    assert not passed
