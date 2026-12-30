"""
test_cm_release_decide_only.py
==============================
End-to-end tests for ``cm/release.sh --decide-only``: the run that resolves
the project, validates the active RC, applies the ship-policy matrix with the
project's ship posture and prints the decision a full release would reach,
writing nothing but the window record of a trigger-8 HALT.

Every fixture drives the real cm-open-rc.sh and cm-release.sh against a
synthetic git repository and kanban root under tmp_path (push_to_remote is
false on every fixture project; the operator's live install is never
referenced).

Coverage:
  - On each ship-policy fixture -- a clean PASS report (SHIP-FUNCTIONAL),
    a BLOCKED TESTER task (REQUEUE-VERIFICATION, exit 4, under every
    posture), trigger 2 (systemic risk high with a
    regression), trigger 3 (serious concerns plus a large fix), trigger 8
    (the last three releases NON-FUNCTIONAL), the unrecognized-TESTER-state
    row and the no-row-matched row (both SHIP-KNOWN-BUGS, the full run
    filing one bug) -- under ship_posture=matrix, with the
    key absent (which has no built-in value and resolves to matrix; the
    decider leaves no operator inbox entry for it, the full run leaves
    one) and under always:
      * stdout is exactly one 'ship-policy: decision=… posture=… trigger=…
        notes_status=…' line, followed on HALT by the would-be HALT's
        error/message/remedy lines, and the exit status is 0 for a ship,
        3 for HALT and 4 for REQUEUE-VERIFICATION;
      * the dev tree's HEAD (symbolic ref and tree hash), every branch and
        tag ref, the working-tree status, release-state.md, the bugs/
        directory, both HALT files and every other file under the kanban
        root are byte-identical before and after -- including trigger 8
        under always, where the full run files a bug -- except that a
        trigger-8 HALT adds its window record under release-state/;
      * a full release on an identical copy of the sandbox, taken before
        the decider ran, reaches the same decision: the same ship decision and notes status when the decider
        exits 0, and a HALT file carrying the same error key and remedy
        when it exits 3; the remedy of a trigger 2 or 3 HALT names the
        forced ship, and that of a trigger 8 HALT does not.
  - The trigger-8 pattern check reads the RC branch's release-notes/ whether
    or not the dev tree has the RC branch checked out, and agrees with the
    full run either way.
  - A trigger-8 HALT the decider reports, written by hand and removed with
    unhalt.sh, is acknowledged: the next decide-only run passes Step 4c over
    the same three releases, and a fourth NON-FUNCTIONAL release forms a new
    window that the next run reports as trigger 8 again.
  - A second decide-only run with no HALT written between it and the first
    reports trigger 8 again and never narrates a cleared HALT; so does one
    run while the hand-written HALT is still in place.
  - A reopened RC whose current TESTER task is BLOCKED, beside an earlier
    open's DONE task with a report, takes the requeue path, not a ship.
  - The decider runs under an agent wake (PGAI_AGENT_WAKE_ACTIVE=1) without
    the operator-only --force refusal, and refuses --force/--reason with a
    dual-channel message, writing nothing.
  - With --detailed-exit, in a diagnosis session (PGAI_CM_DIAGNOSIS=1), or
    both, the decider still runs, writes nothing and keeps its statuses: 0
    for a ship, 4 for a requeue and 3 (never 7) for a HALT.
  - --help documents --decide-only and the help-presence lint passes.

The no-row-matched row cannot be reached by a report the shipped readers
normalize (every systemic-risk token they print is lower case), so that
fixture reaches it the one way the unit tests do -- by handing the matrix an
upper-case "HIGH" -- through a BASH_ENV file both the decide-only and the
full run load: it sources the real report reader and wraps
read_ship_policy_report_values. Nothing else in the release is altered.
"""

from __future__ import annotations

import hashlib
import json
import pathlib
import re
import shutil
import subprocess
from dataclasses import dataclass
from collections.abc import Callable

import pytest

from tests.fixtures.binary_guard import require_binary
from tests.integration.test_cm_release_ship_posture import (
    _PROJECT,
    _RELEASE_SCRIPT,
    Lane,
    _blocked_tester,
    _trigger_2_lane,
    _trigger_3_lane,
    _trigger_8_lane,
    _working_tester,
)
from tests.integration.test_cm_release_synthetic import (
    _git_local,
    _git_tag_exists,
    _run_cm_script,
)


@pytest.fixture(autouse=True)
def _require_git() -> None:
    """Skip every test in this module when git is not on PATH."""
    require_binary("git", label="cm-release-decide-only")


_TEAM_DIR = pathlib.Path(__file__).parent.parent.parent  # team/

_KEY_T2 = "cm-release.trigger-2.systemic-risk-high"
_KEY_T3 = "cm-release.trigger-3.serious-concerns-large-fix"
_KEY_T8 = "cm-release.trigger-8.last-3-rcs-non-functional"

_LINE_RE = re.compile(
    r"^ship-policy: decision=(?P<decision>\S+)\s+posture=(?P<posture>\S+)\s+"
    r"trigger=(?P<trigger>\S+)\s+notes_status=(?P<notes_status>\S+)\s*$"
)
_PROCEEDING_RE = re.compile(r"Proceeding with release: (\S+) \(release notes Status: ([^)]*)\)")

# The postures each fixture runs under: the key set to matrix, absent, and
# set to always.
_POSTURES = {"matrix": "matrix", "absent": None, "always": "always"}


def _resolved_posture(posture: str | None) -> str:
    """The posture a fixture lane resolves to: ship_posture has no built-in
    value, so an absent key resolves to matrix."""
    return "always" if posture == "always" else "matrix"


# ---------------------------------------------------------------------------
# Fixture builders
# ---------------------------------------------------------------------------


def _clean_pass(lane: Lane) -> dict | None:
    lane.open_rc()
    lane.rc_work()
    lane.tester_task()
    return None


def _unmatched_row(lane: Lane) -> dict | None:
    """A DONE report with high systemic risk handed to the matrix as "HIGH"."""
    lane.open_rc()
    lane.rc_work()
    lane.tester_task(systemic_risk="high")
    bash_env = lane.repo.parent.parent / "unmatched_row_bash_env.sh"
    bash_env.write_text(
        "# Test-only: the matrix sees the report's Systemic Risk as an upper-case\n"
        "# token, which no named HALT row matches.\n"
        f"source {_TEAM_DIR / 'scripts' / 'lib' / 'cm' / 'release_ship_policy_report.sh'}\n"
        "read_ship_policy_report_values() {\n"
        '  pp_run_ops pgai_agent_kanban.cm.ship_policy_report_inputs values "$1" '
        "| sed 's/^systemic_risk=high$/systemic_risk=HIGH/'\n"
        "}\n",
        encoding="utf-8",
    )
    return {"BASH_ENV": str(bash_env)}


def _lane_builder(build: Callable[[Lane], dict | None]) -> Callable:
    def make(tmp_path: pathlib.Path, posture: str | None):
        lane = Lane(tmp_path, posture, "v0.7.0")
        return lane, build(lane)

    return make


def _posture_builder(build: Callable[[pathlib.Path, str], Lane]) -> Callable:
    def make(tmp_path: pathlib.Path, posture: str | None):
        return build(tmp_path, posture), None

    return make


@dataclass(frozen=True)
class Expected:
    """What the decider prints (and the full run reaches) for one fixture."""

    decision: str
    trigger: str
    notes_status: str
    halt_key: str = ""


_SHIP_FUNCTIONAL = Expected("SHIP-FUNCTIONAL", "none", "FUNCTIONAL")


@dataclass(frozen=True)
class Scenario:
    make: Callable
    matrix: Expected
    always: Expected


_SCENARIOS = {
    "clean_ship_functional": Scenario(_lane_builder(_clean_pass), _SHIP_FUNCTIONAL, _SHIP_FUNCTIONAL),
    # Verification that did not run is requeued once, under either posture.
    "trigger_1_tester_blocked": Scenario(
        _lane_builder(_blocked_tester),
        Expected("REQUEUE-VERIFICATION", "none", "none"),
        Expected("REQUEUE-VERIFICATION", "none", "none"),
    ),
    "trigger_2_systemic_risk_high": Scenario(
        _posture_builder(_trigger_2_lane),
        Expected("HALT", "2", "none", _KEY_T2),
        Expected("SHIP-NON-FUNCTIONAL", "2", "NON-FUNCTIONAL"),
    ),
    "trigger_3_serious_concerns_large_fix": Scenario(
        _posture_builder(_trigger_3_lane),
        Expected("HALT", "3", "none", _KEY_T3),
        Expected("SHIP-NON-FUNCTIONAL", "3", "NON-FUNCTIONAL"),
    ),
    "trigger_8_last_three_non_functional": Scenario(
        _posture_builder(_trigger_8_lane),
        Expected("HALT", "8", "none", _KEY_T8),
        Expected("SHIP-FUNCTIONAL", "8", "FUNCTIONAL"),
    ),
    # An unrecognised TESTER state and the no-row-matched catch-all take the
    # SHIP-WITH-CONCERNS row (the full run files a bug), under either posture.
    "unrecognized_tester_state": Scenario(
        _lane_builder(_working_tester),
        Expected("SHIP-KNOWN-BUGS", "none", "KNOWN-BUGS"),
        Expected("SHIP-KNOWN-BUGS", "none", "KNOWN-BUGS"),
    ),
    "unmatched_row": Scenario(
        _lane_builder(_unmatched_row),
        Expected("SHIP-KNOWN-BUGS", "none", "KNOWN-BUGS"),
        Expected("SHIP-KNOWN-BUGS", "none", "KNOWN-BUGS"),
    ),
}


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _diag(result: subprocess.CompletedProcess) -> str:
    return f"--- exit {result.returncode} ---\n--- stdout ---\n{result.stdout}\n--- stderr ---\n{result.stderr}"


def _decide(lane: Lane, extra_env: dict | None = None, args: tuple = ()) -> subprocess.CompletedProcess:
    return _run_cm_script(
        _RELEASE_SCRIPT,
        ["--decide-only", *args],
        lane.root,
        _PROJECT,
        repo_root=lane.repo,
        extra_env=extra_env,
    )


def _files(root: pathlib.Path) -> dict:
    """Every file under *root*, relative path -> sha256 of its bytes."""
    return {
        str(path.relative_to(root)): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def _snapshot(lane: Lane) -> dict:
    """Everything a decide-only run must leave untouched."""
    repo = lane.repo
    bugs = lane.proj / "bugs"
    return {
        "head_ref": _git_local(repo, "rev-parse", "--symbolic-full-name", "HEAD"),
        "head_tree": _git_local(repo, "rev-parse", "HEAD^{tree}"),
        "refs": _git_local(repo, "for-each-ref", "--format=%(refname) %(objectname)"),
        "status": _git_local(repo, "status", "--porcelain", "--untracked-files=all"),
        "release_state": (lane.proj / "release-state.md").read_bytes(),
        "bugs": _files(bugs) if bugs.is_dir() else None,
        "project_halt": (lane.proj / "HALT").exists(),
        "root_halt": (lane.root / "HALT").exists(),
        "kanban_root_files": _files(lane.root),
    }


_WINDOW_RECORD = f"projects/{_PROJECT}/release-state/non-functional-pattern-halted-window"


def _assert_unchanged(
    before: dict, after: dict, result: subprocess.CompletedProcess, *, window: str | None = None
) -> None:
    """*after* equals *before*; with *window*, the kanban root also gained
    exactly the trigger-8 window record naming it."""
    expected = dict(before)
    if window is not None:
        expected["kanban_root_files"] = {
            **before["kanban_root_files"],
            _WINDOW_RECORD: hashlib.sha256(f"{window}\n".encode()).hexdigest(),
        }
    for key in expected:
        assert after[key] == expected[key], f"--decide-only changed {key}\n{_diag(result)}"


def _parse(result: subprocess.CompletedProcess) -> tuple:
    """(decision-line fields, the HALT contract lines) from decider stdout."""
    lines = result.stdout.splitlines()
    assert lines, _diag(result)
    match = _LINE_RE.match(lines[0])
    assert match, f"first stdout line is not the decision line\n{_diag(result)}"
    assert sum(1 for line in lines if line.startswith("ship-policy:")) == 1, _diag(result)
    return match.groupdict(), lines[1:]


def _assert_decision(result: subprocess.CompletedProcess, expected: Expected, posture: str) -> None:
    fields, rest = _parse(result)
    assert fields == {
        "decision": expected.decision,
        "posture": posture,
        "trigger": expected.trigger,
        "notes_status": expected.notes_status,
    }, _diag(result)
    if expected.decision == "HALT":
        assert result.returncode == 3, _diag(result)
        assert len(rest) == 3, _diag(result)
        assert re.match(rf"^error:\s+{re.escape(expected.halt_key)}$", rest[0]), _diag(result)
        assert rest[1].startswith("message: ") and rest[2].startswith("remedy: "), _diag(result)
    elif expected.decision == "REQUEUE-VERIFICATION":
        assert result.returncode == 4, _diag(result)
        assert rest == [], _diag(result)
    else:
        assert result.returncode == 0, _diag(result)
        assert rest == [], _diag(result)


class _Copy:
    """A full copy of one fixture's sandbox (repo, bare remote, kanban root)."""

    def __init__(self, lane: Lane, dest: pathlib.Path):
        src = lane.repo.parent
        shutil.copytree(src, dest, symlinks=True)
        self.repo = dest / lane.repo.name
        self.root = dest / lane.root.name
        self.proj = self.root / "projects" / _PROJECT
        self.version = lane.version
        cfg = self.proj / "project.cfg"
        cfg.write_text(
            cfg.read_text(encoding="utf-8").replace(f"dev_tree_path = {lane.repo}", f"dev_tree_path = {self.repo}"),
            encoding="utf-8",
        )

    def release(self, extra_env: dict | None) -> subprocess.CompletedProcess:
        return _run_cm_script(_RELEASE_SCRIPT, [], self.root, _PROJECT, repo_root=self.repo, extra_env=extra_env)

    def halt_key(self) -> str | None:
        halt = self.proj / "HALT"
        if not halt.is_file():
            return None
        match = re.search(r"error:\s+(\S+)", halt.read_text(encoding="utf-8"))
        return match.group(1) if match else ""


def _assert_full_run_agrees(
    decided: subprocess.CompletedProcess, full: subprocess.CompletedProcess, copy: _Copy, lane: Lane
) -> None:
    fields, rest = _parse(decided)
    if decided.returncode == 4:
        assert full.returncode == 4, f"decider requeued verification, full run did not\n{_diag(full)}"
        assert copy.halt_key() is None, _diag(full)
        assert not _git_tag_exists(copy.repo, copy.version), _diag(full)
        assert "REQUEUE-VERIFICATION" in full.stdout, _diag(full)
    elif decided.returncode == 0:
        assert full.returncode == 0, f"decider shipped, full run did not\n{_diag(full)}"
        assert copy.halt_key() is None, _diag(full)
        assert _git_tag_exists(copy.repo, copy.version), _diag(full)
        proceeding = _PROCEEDING_RE.search(full.stdout)
        assert proceeding, _diag(full)
        assert proceeding.groups() == (fields["decision"], fields["notes_status"]), _diag(full)
    else:
        assert decided.returncode == 3, _diag(decided)
        assert full.returncode != 0, f"decider halted, full run shipped\n{_diag(full)}"
        assert not _git_tag_exists(copy.repo, copy.version), _diag(full)
        assert copy.halt_key() == rest[0].split()[1], _diag(full)
        # The same remedy, read in the copy's paths, as the HALT file holds.
        remedy = rest[2].removeprefix("remedy:").strip()
        for path in ("root", "repo"):
            remedy = remedy.replace(str(getattr(lane, path)), str(getattr(copy, path)))
        halt = re.search(r"^# remedy:\s+(.*)$", (copy.proj / "HALT").read_text(encoding="utf-8"), re.MULTILINE)
        assert halt and halt.group(1) == remedy, _diag(full)


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("posture_id", sorted(_POSTURES))
@pytest.mark.parametrize("scenario_id", sorted(_SCENARIOS))
def test_decide_only_writes_nothing_and_agrees_with_the_full_run(tmp_path, scenario_id, posture_id):
    scenario = _SCENARIOS[scenario_id]
    posture = _POSTURES[posture_id]
    lane, extra_env = scenario.make(tmp_path / "decide", posture)
    resolved = _resolved_posture(posture)
    expected = scenario.always if resolved == "always" else scenario.matrix

    # The copy is taken first: a trigger-8 HALT the decider reports records
    # its window, which CM's hand-written HALT and the unhalt then acknowledge.
    copy = _Copy(lane, tmp_path / "full")
    before = _snapshot(lane)
    decided = _decide(lane, extra_env)
    window = "v0.1.0.md,v0.2.0.md,v0.3.0.md" if expected.trigger == "8" and expected.decision == "HALT" else None
    _assert_unchanged(before, _snapshot(lane), decided, window=window)
    _assert_decision(decided, expected, resolved)
    if expected.decision == "HALT":
        # Only a stop --force may pass names the forced ship.
        assert ("--force" in decided.stdout) == (expected.trigger in ("2", "3")), _diag(decided)

    full = copy.release(extra_env)
    _assert_full_run_agrees(decided, full, copy, lane)
    if (scenario_id == "trigger_8_last_three_non_functional" and resolved == "always") or scenario_id in (
        "unrecognized_tester_state",
        "unmatched_row",
    ):
        # The full run files the bug the decider only narrated.
        assert len(list((copy.proj / "bugs").glob("BUG-*.md"))) == 1, _diag(full)
        assert list((lane.proj / "bugs").glob("BUG-*.md")) == [], _diag(decided)


def _pattern_on_rc_branch_only(tmp_path: pathlib.Path) -> Lane:
    """Three NON-FUNCTIONAL release notes committed on the RC branch alone."""
    lane = Lane(tmp_path, "matrix", "v0.4.0")
    lane.open_rc()
    _git_local(lane.repo, "checkout", lane.rc_branch)
    for version in ("v0.1.0", "v0.2.0", "v0.3.0"):
        (lane.repo / "release-notes" / f"{version}.md").write_text(
            f"# Release Notes: {_PROJECT} {version}\n\n## Status\nNON-FUNCTIONAL\n",
            encoding="utf-8",
        )
    _git_local(lane.repo, "add", "release-notes")
    _git_local(lane.repo, "commit", "-m", "docs: three earlier release notes")
    _git_local(lane.repo, "checkout", "main")
    lane.tester_task()
    return lane


@pytest.mark.parametrize("checked_out", ["main", "rc"])
def test_pattern_check_reads_the_rc_branch_notes_without_a_checkout(tmp_path, checked_out):
    lane = _pattern_on_rc_branch_only(tmp_path / "decide")
    if checked_out == "rc":
        _git_local(lane.repo, "checkout", lane.rc_branch)

    copy = _Copy(lane, tmp_path / "full")
    before = _snapshot(lane)
    decided = _decide(lane)
    _assert_unchanged(before, _snapshot(lane), decided, window="v0.1.0.md,v0.2.0.md,v0.3.0.md")
    _assert_decision(decided, Expected("HALT", "8", "none", _KEY_T8), "matrix")

    _assert_full_run_agrees(decided, copy.release(None), copy, lane)


def _unhalt(lane: Lane) -> subprocess.CompletedProcess:
    """The removal unhalt.sh makes once it has resolved the project: its
    ops call on the project root. (The shared Lane project name carries an
    underscore, which unhalt.sh's registry lookup does not accept.)"""
    return _run_cm_script(
        _TEAM_DIR / "scripts" / "lib" / "pp_run_ops.sh",
        ["pgai_agent_kanban.ops", "unhalt", str(lane.proj)],
        lane.root,
        _PROJECT,
        repo_root=lane.repo,
    )


def _write_halt_by_hand(lane: Lane) -> None:
    """The HALT file CM writes when --decide-only reports a HALT."""
    (lane.proj / "HALT").write_text(
        "# HALT created by CM at 2026-11-14T10:00:00Z\n"
        "# Reason: Trigger 8: the last three releases were NON-FUNCTIONAL\n"
        "# Resolution: Operator review required. See CM task status.md for full reason.\n",
        encoding="utf-8",
    )


def test_a_decide_only_trigger_8_halt_is_acknowledged_by_the_unhalt(tmp_path):
    lane = _trigger_8_lane(tmp_path, "matrix")
    first_window = "v0.1.0.md,v0.2.0.md,v0.3.0.md"

    first = _decide(lane)
    _assert_decision(first, Expected("HALT", "8", "none", _KEY_T8), "matrix")
    assert (lane.root / _WINDOW_RECORD).read_text(encoding="utf-8") == f"{first_window}\n", _diag(first)

    _write_halt_by_hand(lane)
    unhalted = _unhalt(lane)
    assert unhalted.returncode == 0, _diag(unhalted)
    assert not (lane.proj / "HALT").exists(), _diag(unhalted)

    second = _decide(lane)
    _assert_decision(second, _SHIP_FUNCTIONAL, "matrix")
    assert f"Pattern already halted on this window ({first_window})" in second.stderr, _diag(second)

    # A fourth NON-FUNCTIONAL release forms a new window.
    _git_local(lane.repo, "checkout", lane.rc_branch)
    (lane.repo / "release-notes" / "v0.3.5.md").write_text(
        f"# Release Notes: {_PROJECT} v0.3.5\n\n## Status\nNON-FUNCTIONAL\n", encoding="utf-8"
    )
    _git_local(lane.repo, "add", "release-notes")
    _git_local(lane.repo, "commit", "-m", "docs: a fourth NON-FUNCTIONAL release")
    _git_local(lane.repo, "checkout", "main")

    third = _decide(lane)
    _assert_decision(third, Expected("HALT", "8", "none", _KEY_T8), "matrix")
    assert (lane.root / _WINDOW_RECORD).read_text(encoding="utf-8") == "v0.2.0.md,v0.3.0.md,v0.3.5.md\n"


def test_a_second_decide_only_run_with_no_halt_between_reports_trigger_8_again(tmp_path):
    lane = _trigger_8_lane(tmp_path, "matrix")
    window = "v0.1.0.md,v0.2.0.md,v0.3.0.md"
    t8 = Expected("HALT", "8", "none", _KEY_T8)

    first = _decide(lane)
    _assert_decision(first, t8, "matrix")
    assert not (lane.proj / "HALT").exists(), _diag(first)

    second = _decide(lane)
    _assert_decision(second, t8, "matrix")
    assert "the HALT was cleared" not in second.stderr, _diag(second)
    assert f"Pattern already reported on this window ({window}), but no HALT on it has been cleared" in second.stderr
    assert (lane.root / _WINDOW_RECORD).read_text(encoding="utf-8") == f"{window}\n", _diag(second)

    # The HALT CM writes by hand, still in place, acknowledges nothing either.
    _write_halt_by_hand(lane)
    third = _decide(lane)
    _assert_decision(third, t8, "matrix")
    assert "the HALT was cleared" not in third.stderr, _diag(third)
    assert "its HALT is still in place" in third.stderr, _diag(third)


def test_a_reopened_rc_decides_on_its_current_tester_task_not_an_earlier_opens(tmp_path):
    lane = Lane(tmp_path, "matrix", "v0.7.0")
    lane.open_rc()
    lane.rc_work()
    for task_id, state, report in (
        ("TESTER-20261110-001-verify-0-7-0", "DONE", True),
        ("TESTER-20261112-004-verify-0-7-0", "BLOCKED", False),
    ):
        task_dir = lane.proj / "tasks" / task_id
        (task_dir / "artifacts").mkdir(parents=True)
        (task_dir / "README.md").write_text(
            f"# Task: {task_id}\n\n## Role\nTESTER\n\n## Release Version\n{lane.version}\n", encoding="utf-8"
        )
        (task_dir / "status.md").write_text(f"# Status\n\n## State\n{state}\n", encoding="utf-8")
        if report:
            (task_dir / "artifacts" / "report.md").write_text(
                f"# Verification Report: {lane.version}\n\n## Recommendation\nPASS\n\n## Systemic Risk\nlow\n",
                encoding="utf-8",
            )
    state_file = lane.proj / "release-state.md"
    state_file.write_text(
        re.sub(
            r"(## RC Opened At\s*\n)[^\n]*", r"\g<1>2026-11-12T09:30:00+00:00", state_file.read_text(encoding="utf-8")
        ),
        encoding="utf-8",
    )

    decided = _decide(lane)

    _assert_decision(decided, Expected("REQUEUE-VERIFICATION", "none", "none"), "matrix")
    assert "TESTER-20261112-004-verify-0-7-0" in decided.stderr, _diag(decided)


def test_decide_only_runs_under_an_agent_wake(tmp_path):
    lane, _ = _lane_builder(_clean_pass)(tmp_path, None)
    before = _snapshot(lane)
    decided = _decide(lane, {"PGAI_AGENT_WAKE_ACTIVE": "1"})
    _assert_unchanged(before, _snapshot(lane), decided)
    assert "agent-wake-refused" not in decided.stderr, _diag(decided)
    _assert_decision(decided, _SHIP_FUNCTIONAL, _resolved_posture(None))


@pytest.mark.parametrize(
    "flags, env",
    [(("--detailed-exit",), {}), ((), {"PGAI_CM_DIAGNOSIS": "1"}), (("--detailed-exit",), {"PGAI_CM_DIAGNOSIS": "1"})],
    ids=["detailed_exit", "diagnosis_session", "both"],
)
@pytest.mark.parametrize(
    "scenario_id", ["clean_ship_functional", "trigger_1_tester_blocked", "trigger_2_systemic_risk_high"]
)
def test_decide_only_keeps_its_statuses_with_detailed_exit_and_in_a_diagnosis_session(
    tmp_path, scenario_id, flags, env
):
    scenario = _SCENARIOS[scenario_id]
    lane, extra_env = scenario.make(tmp_path, "matrix")
    before = _snapshot(lane)
    decided = _decide(lane, {**(extra_env or {}), **env}, args=flags)
    _assert_unchanged(before, _snapshot(lane), decided)
    _assert_decision(decided, scenario.matrix, "matrix")


@pytest.mark.parametrize(
    "flags",
    [("--force", "--reason", "ship it"), ("--reason", "ship it"), ("--force",)],
    ids=["force_and_reason", "reason_only", "force_only"],
)
@pytest.mark.parametrize("wake", ["0", "1"])
def test_decide_only_refuses_override_flags_and_writes_nothing(tmp_path, flags, wake):
    lane, _ = _lane_builder(_blocked_tester)(tmp_path, None)
    before = _snapshot(lane)
    decided = _decide(lane, {"PGAI_AGENT_WAKE_ACTIVE": wake}, args=flags)
    _assert_unchanged(before, _snapshot(lane), decided)
    assert decided.returncode == 1, _diag(decided)
    assert decided.stdout == "", _diag(decided)
    assert re.search(r"^error:\s+cm-release\.decide-only\.override-flag-refused$", decided.stderr, re.MULTILINE), _diag(
        decided
    )
    assert re.search(r"^remedy:\s+\S", decided.stderr, re.MULTILINE), _diag(decided)


@pytest.mark.parametrize(
    "project_args, env_project, expected_project",
    [
        (("--project", "other-proj"), _PROJECT, "other-proj"),
        ((), _PROJECT, _PROJECT),
        ((), "", "PROJECT_NAME"),
    ],
    ids=["project_flag_wins", "env_project_name", "neither_set_placeholder"],
)
def test_decide_only_override_refusal_remedy_names_the_requested_project(
    tmp_path,
    project_args,
    env_project,
    expected_project,
):
    """The refusal's remedy runs the decider for the project the operator asked about.

    ``--project`` wins over ``PGAI_PROJECT_NAME``; with neither, the remedy
    names the upper-case ``PROJECT_NAME`` placeholder (never a real project,
    since project names are lower-case). The refusal still exits 1 and
    writes nothing.
    """
    lane, _ = _lane_builder(_clean_pass)(tmp_path, None)
    before = _snapshot(lane)
    decided = _run_cm_script(
        _RELEASE_SCRIPT,
        [*project_args, "--decide-only", "--force", "--reason", "x"],
        lane.root,
        env_project,
        repo_root=lane.repo,
    )
    _assert_unchanged(before, _snapshot(lane), decided)
    assert decided.returncode == 1, _diag(decided)
    assert re.search(r"^error:\s+cm-release\.decide-only\.override-flag-refused$", decided.stderr, re.MULTILINE), _diag(
        decided
    )
    remedy = re.search(r"^remedy:\s+(.*)$", decided.stderr, re.MULTILINE)
    assert remedy, _diag(decided)
    assert re.search(rf"--project\s+{re.escape(expected_project)}\s+--decide-only", remedy.group(1)), _diag(decided)
    assert "--force" not in remedy.group(1) and "--reason" not in remedy.group(1), _diag(decided)
    for other in {"pgai-agent-kanban", _PROJECT, "other-proj"} - {expected_project}:
        assert other not in remedy.group(1), _diag(decided)


def test_help_documents_decide_only_and_the_help_lint_passes(tmp_path):
    help_result = subprocess.run(["bash", str(_RELEASE_SCRIPT), "--help"], capture_output=True, text=True)
    assert help_result.returncode == 0, help_result.stderr
    assert "--decide-only" in help_result.stdout
    assert "ship-policy: decision=" in help_result.stdout
    # The help lint exits 0 whatever it finds; its verdict is the findings file.
    findings_path = tmp_path / "help_presence.json"
    lint = subprocess.run(
        ["python3", str(_TEAM_DIR / "scripts" / "lint_help_presence.py"), "--findings-file", str(findings_path)],
        capture_output=True,
        text=True,
    )
    assert lint.returncode == 0, f"{lint.stdout}\n{lint.stderr}"
    findings = json.loads(findings_path.read_text(encoding="utf-8"))
    assert findings == [], f"{findings}\n{lint.stdout}"
