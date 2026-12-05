"""
test_cm_approval_gate.py
========================
pgai_agent_kanban.cm.approval_gate: which HUMAN-APPROVE tasks hold an RC's
release, and which of them are not DONE.

Coverage:
  - A gate of the RC's version counts and is unmet in every state but DONE.
  - Only the current cut's gate counts. Opened by a task: a gate naming its
    open task counts exactly when that is RC Opened By Task, whatever its
    sequence; a gate without one counts when its sequence is the open
    task's plus two on the open's day, or its prerequisites date from the
    open, so an earlier cut's gate (approved or rejected, written before
    gates named their open task included) never counts, and a current open
    with no gate of its own counts none.
  - Opened by hand: with an earlier cut on record as closed, only a gate
    created after that close counts (Created At, else a later day of its
    dated ids than the close's), so a gate without Created At dated the
    day the earlier cut closed does not count even when the open is that
    day, while the open's own gate holds it until DONE; a gate that cannot
    be placed counts as of uncertain cut. With none on record, a gate dated
    by its prerequisites counts, and when none dates from the open every
    gate counts as of uncertain cut (fails closed).
  - Without a release-state.md every gate of the version counts.
  - Gates of another version, and non-gate folders, are ignored.
  - The CLI prints the gate and unmet lines and exits 0.
  - Retiring: retire_gates appends ## Retired to every unretired gate of the
    version (status.md untouched, a re-run retires nothing); a retired gate
    never counts, whatever the open and the fallbacks.
  - gate_standing, the rule every reader asks: retired for a retired gate
    whatever the Active RC, its own version reopened included; counted for
    the open cut's gate and for an unretired gate with no open cut of its
    version; earlier-cut for an unretired earlier cut's gate of the open
    version. The standing CLI prints it.
  - The refusal every shipping path prints: gate_refusal names each unmet
    gate in one message, names a gate of uncertain cut as possibly of an
    earlier cut that the cancel retires, approves each undecided gate with close.sh, then
    takes the caller's step (re-run, or requeue the release task with
    reset.sh), then cancels; a rejected-only gate is the cancel command
    alone, and a met gate refuses nothing. release_check scopes to the cut
    only when the Active RC is the version. The refusal CLI prints the
    check lines and the error, message and remedy lines.
"""

from __future__ import annotations

import json
import pathlib
import subprocess
import sys

import pytest

from pgai_agent_kanban.cm import approval_gate as ag

_MODULE = pathlib.Path(__file__).resolve().parents[2] / "pgai_agent_kanban" / "cm" / "approval_gate.py"


def _gate(
    tasks: pathlib.Path,
    task_id: str,
    state: str | None,
    prerequisites: str = "none",
    *,
    open_task: str | None = None,
    created_at: str | None = None,
) -> pathlib.Path:
    """A gate folder with a README listing *prerequisites* (and, when given, the
    cut's *open_task* and *created_at*) and, unless *state* is None, a status.md."""
    folder = tasks / task_id
    folder.mkdir(parents=True)
    cut = ""
    if open_task is not None:
        cut += f"\n## RC Open Task\n{open_task}\n"
    if created_at is not None:
        cut += f"\n## Created At\n{created_at}\n"
    (folder / "README.md").write_text(
        f"# Task\n\n## Task ID\n{task_id}\n\n## Role\nHUMAN\n\n## Prerequisites\n{prerequisites}\n{cut}",
        encoding="utf-8",
    )
    if state is not None:
        (folder / "status.md").write_text(f"# Status\n\n## State\n{state}\n", encoding="utf-8")
    return folder


def _release_state(tmp_path: pathlib.Path, opened_at: str, opened_by: str) -> str:
    path = tmp_path / "release-state.md"
    path.write_text(
        "# Release State\n\n## Active RC\nv1.2.3\n\n"
        f"## RC Opened At\n{opened_at}\n\n## RC Opened By Task\n{opened_by}\n",
        encoding="utf-8",
    )
    return str(path)


def _closed_cut(tmp_path: pathlib.Path, closed_at: str, *, archived: bool = True) -> None:
    """A per-RC record of an earlier cut of v1.2.3 that closed at *closed_at*."""
    folder = tmp_path / "release-state" / ("history" if archived else "")
    folder.mkdir(parents=True, exist_ok=True)
    name = f"v1.2.3-cancelled-{closed_at[:10]}.json" if archived else "v1.2.3.json"
    (folder / name).write_text(
        json.dumps({"rc": "v1.2.3", "outcome": "cancelled", "opened_at": closed_at, "closed_at": closed_at}),
        encoding="utf-8",
    )


@pytest.mark.parametrize(
    ("state", "unmet"),
    [
        ("DONE", []),
        ("done", []),
        ("WONT-DO", [("HUMAN-APPROVE-v1.2.3-012", "WONT-DO")]),
        ("BACKLOG", [("HUMAN-APPROVE-v1.2.3-012", "BACKLOG")]),
        ("WAITING", [("HUMAN-APPROVE-v1.2.3-012", "WAITING")]),
        ("BLOCKED", [("HUMAN-APPROVE-v1.2.3-012", "BLOCKED")]),
        (None, [("HUMAN-APPROVE-v1.2.3-012", "MISSING")]),
    ],
)
def test_a_gate_is_met_only_at_done(tmp_path, state, unmet):
    _gate(tmp_path / "tasks", "HUMAN-APPROVE-v1.2.3-012", state)
    check = ag.approval_gate_check(str(tmp_path / "tasks"), "v1.2.3")
    assert [gate for gate, _state in check.gates] == ["HUMAN-APPROVE-v1.2.3-012"]
    assert check.unmet == unmet


def test_gates_of_other_versions_and_other_folders_are_ignored(tmp_path):
    tasks = tmp_path / "tasks"
    _gate(tasks, "HUMAN-APPROVE-v1.2.4-012", "WONT-DO")
    _gate(tasks, "HUMAN-APPROVE-v1.2.30-012", "WONT-DO")
    _gate(tasks, "CODER-20261125-001-x", "WONT-DO")
    _gate(tasks, "HUMAN-APPROVE-1.2.3-020", "BACKLOG")
    check = ag.approval_gate_check(str(tasks), "v1.2.3")
    assert check.gates == [("HUMAN-APPROVE-1.2.3-020", "BACKLOG")]


def test_no_gate_and_a_missing_tasks_directory_hold_nothing(tmp_path):
    assert ag.approval_gate_check(str(tmp_path / "absent"), "v1.2.3").gates == []
    (tmp_path / "tasks").mkdir()
    assert ag.approval_gate_check(str(tmp_path / "tasks"), "v1.2.3").unmet == []


def test_the_open_task_sequence_picks_the_current_gate_over_a_cancelled_open(tmp_path):
    tasks = tmp_path / "tasks"
    _gate(tasks, "HUMAN-APPROVE-v1.2.3-005", "WONT-DO", "- CODER-20261124-001-x, TESTER-20261124-004-verify-1-2-3")
    _gate(tasks, "HUMAN-APPROVE-v1.2.3-012", "DONE")
    state = _release_state(tmp_path, "2026-11-25T00:46:37+00:00", "CM-20261125-010-open-rc-1-2-3")
    check = ag.approval_gate_check(str(tasks), "v1.2.3", state)
    assert check.gates == [("HUMAN-APPROVE-v1.2.3-012", "DONE")]
    assert check.unmet == []
    assert any("HUMAN-APPROVE-v1.2.3-005" in note and "predate" in note for note in check.notes)


def test_a_gate_dated_by_its_tester_prerequisite_is_the_current_one(tmp_path):
    tasks = tmp_path / "tasks"
    _gate(tasks, "HUMAN-APPROVE-v1.2.3-099", "BACKLOG", "- CODER-20261125-008-x, TESTER-20261125-011-verify-1-2-3")
    state = _release_state(tmp_path, "2026-11-25T00:46:37+00:00", "CM-20261125-010-open-rc-1-2-3")
    check = ag.approval_gate_check(str(tasks), "v1.2.3", state)
    assert check.unmet == [("HUMAN-APPROVE-v1.2.3-099", "BACKLOG")]


def test_a_recut_rc_with_only_a_cancelled_opens_gate_has_none(tmp_path):
    tasks = tmp_path / "tasks"
    _gate(tasks, "HUMAN-APPROVE-v1.2.3-005", "WONT-DO", "- CODER-20261125-001-x, TESTER-20261125-004-verify-1-2-3")
    state = _release_state(tmp_path, "2026-11-25T09:00:00+00:00", "CM-20261125-010-open-rc-1-2-3")
    check = ag.approval_gate_check(str(tasks), "v1.2.3", state)
    assert check.gates == []
    assert any("no approval gate of its own" in note for note in check.notes)


def test_an_open_run_by_hand_counts_a_gate_dated_from_its_day(tmp_path):
    tasks = tmp_path / "tasks"
    _gate(tasks, "HUMAN-APPROVE-v1.2.3-005", "WONT-DO", "- TESTER-20261120-004-verify-1-2-3")
    _gate(tasks, "HUMAN-APPROVE-v1.2.3-012", "BACKLOG", "- TESTER-20261125-011-verify-1-2-3")
    state = _release_state(tmp_path, "2026-11-25T09:00:00+00:00", "cm/open-rc.sh (manual)")
    check = ag.approval_gate_check(str(tasks), "v1.2.3", state)
    assert check.gates == [("HUMAN-APPROVE-v1.2.3-012", "BACKLOG")]


def test_an_open_run_by_hand_with_no_dated_gate_counts_every_gate(tmp_path):
    tasks = tmp_path / "tasks"
    _gate(tasks, "HUMAN-APPROVE-v1.2.3-005", "WONT-DO", "- TESTER-20261120-004-verify-1-2-3")
    state = _release_state(tmp_path, "2026-11-25T09:00:00+00:00", "cm/open-rc.sh (manual)")
    check = ag.approval_gate_check(str(tasks), "v1.2.3", state)
    assert check.unmet == [("HUMAN-APPROVE-v1.2.3-005", "WONT-DO")]
    assert any("every gate counts" in note for note in check.notes)


def test_no_rc_opened_at_counts_every_gate(tmp_path):
    tasks = tmp_path / "tasks"
    _gate(tasks, "HUMAN-APPROVE-v1.2.3-005", "WONT-DO")
    _gate(tasks, "HUMAN-APPROVE-v1.2.3-012", "DONE")
    state = _release_state(tmp_path, "none", "none")
    check = ag.approval_gate_check(str(tasks), "v1.2.3", state)
    assert check.unmet == [("HUMAN-APPROVE-v1.2.3-005", "WONT-DO")]
    assert len(check.gates) == 2


@pytest.mark.parametrize(
    ("state", "unmet_line"),
    [("DONE", "unmet=none"), ("WONT-DO", "unmet=HUMAN-APPROVE-v1.2.3-012:WONT-DO")],
)
def test_cli_by_file_path_prints_the_gate_and_unmet_lines(tmp_path, state, unmet_line):
    _gate(tmp_path / "tasks", "HUMAN-APPROVE-v1.2.3-012", state)
    result = subprocess.run(
        [sys.executable, str(_MODULE), "check", "--", str(tmp_path / "tasks"), "v1.2.3"],
        capture_output=True,
        text=True,
        cwd=tmp_path,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == [f"gate=HUMAN-APPROVE-v1.2.3-012 state={state}", unmet_line]


# ---------------------------------------------------------------------------
# A gate belongs to one cut
# ---------------------------------------------------------------------------

_OPEN = "CM-20261125-010-open-rc-1-2-3"
_EARLIER_OPEN = "CM-20261120-010-open-rc-1-2-3"


@pytest.mark.parametrize("earlier_state", ["DONE", "WONT-DO"])
def test_a_task_open_counts_only_the_gate_naming_its_open_task(tmp_path, earlier_state):
    tasks = tmp_path / "tasks"
    _gate(tasks, "HUMAN-APPROVE-v1.2.3-012", earlier_state, "- TESTER-20261120-011-verify-1-2-3", open_task=_EARLIER_OPEN)
    _gate(tasks, "HUMAN-APPROVE-v1.2.3-013", "WAITING", "- TESTER-20261125-011-verify-1-2-3", open_task=_OPEN)
    state = _release_state(tmp_path, "2026-11-25T00:46:37+00:00", _OPEN)
    check = ag.approval_gate_check(str(tasks), "v1.2.3", state)
    assert check.gates == [("HUMAN-APPROVE-v1.2.3-013", "WAITING")]
    assert any("HUMAN-APPROVE-v1.2.3-012" in note and "predate" in note for note in check.notes)


def test_a_gate_naming_another_open_task_never_counts_on_its_sequence(tmp_path):
    tasks = tmp_path / "tasks"
    _gate(tasks, "HUMAN-APPROVE-v1.2.3-012", "DONE", "- TESTER-20261125-011-verify-1-2-3", open_task=_EARLIER_OPEN)
    state = _release_state(tmp_path, "2026-11-25T00:46:37+00:00", _OPEN)
    check = ag.approval_gate_check(str(tasks), "v1.2.3", state)
    assert check.gates == []
    assert any("no approval gate of its own" in note for note in check.notes)


@pytest.mark.parametrize("earlier_state", ["DONE", "WONT-DO"])
def test_an_earlier_cuts_gate_without_an_open_task_at_the_natural_sequence_does_not_count(tmp_path, earlier_state):
    tasks = tmp_path / "tasks"
    _gate(tasks, "HUMAN-APPROVE-v1.2.3-012", earlier_state, "- CODER-20261120-008-x, TESTER-20261120-011-verify-1-2-3")
    state = _release_state(tmp_path, "2026-11-25T00:46:37+00:00", _OPEN)
    check = ag.approval_gate_check(str(tasks), "v1.2.3", state)
    assert check.gates == []
    assert ag.check_lines(check) == ["unmet=none"]


def test_a_gate_without_an_open_task_at_the_natural_sequence_on_the_opens_day_counts(tmp_path):
    tasks = tmp_path / "tasks"
    _gate(tasks, "HUMAN-APPROVE-v1.2.3-012", "WAITING", "- CODER-20261125-008-x")
    state = _release_state(tmp_path, "2026-11-25T00:46:37+00:00", _OPEN)
    assert ag.approval_gate_check(str(tasks), "v1.2.3", state).unmet == [("HUMAN-APPROVE-v1.2.3-012", "WAITING")]


@pytest.mark.parametrize("opened_by", ["none", "cm/open-rc.sh (manual)"])
@pytest.mark.parametrize("archived", [True, False])
def test_a_hand_open_with_no_gate_of_its_own_is_not_held_by_an_earlier_cuts_rejection(tmp_path, opened_by, archived):
    tasks = tmp_path / "tasks"
    _gate(
        tasks,
        "HUMAN-APPROVE-v1.2.3-012",
        "WONT-DO",
        "- TESTER-20261125-011-verify-1-2-3",
        open_task=_OPEN,
        created_at="2026-11-25T00:40:00+00:00",
    )
    _closed_cut(tmp_path, "2026-11-25T03:00:00Z", archived=archived)
    state = _release_state(tmp_path, "2026-11-25T09:00:00+00:00", opened_by)
    check = ag.approval_gate_check(str(tasks), "v1.2.3", state)
    assert check.gates == []
    assert ag.check_lines(check) == ["unmet=none"]


def test_a_hand_open_with_a_gate_of_its_own_counts_only_that_gate(tmp_path):
    tasks = tmp_path / "tasks"
    _gate(
        tasks,
        "HUMAN-APPROVE-v1.2.3-012",
        "WONT-DO",
        "- TESTER-20261125-011-verify-1-2-3",
        open_task=_OPEN,
        created_at="2026-11-25T00:40:00+00:00",
    )
    _gate(
        tasks,
        "HUMAN-APPROVE-v1.2.3-013",
        "WAITING",
        "- TESTER-20261125-031-verify-1-2-3",
        open_task="CM-20261125-030-open-rc-1-2-3",
        created_at="2026-11-25T04:00:00+00:00",
    )
    _closed_cut(tmp_path, "2026-11-25T03:00:00Z")
    state = _release_state(tmp_path, "2026-11-25T09:00:00+00:00", "cm/open-rc.sh (manual)")
    check = ag.approval_gate_check(str(tasks), "v1.2.3", state)
    assert check.gates == [("HUMAN-APPROVE-v1.2.3-013", "WAITING")]


@pytest.mark.parametrize(
    ("dated", "counted"),
    [("20261120", False), ("20261124", True)],
)
def test_a_hand_open_places_a_gate_without_created_at_by_the_day_of_its_dated_ids(tmp_path, dated, counted):
    tasks = tmp_path / "tasks"
    _gate(tasks, "HUMAN-APPROVE-v1.2.3-005", "WONT-DO", f"- TESTER-{dated}-004-verify-1-2-3")
    _closed_cut(tmp_path, "2026-11-21T03:00:00Z")
    state = _release_state(tmp_path, "2026-11-25T09:00:00+00:00", "cm/open-rc.sh (manual)")
    check = ag.approval_gate_check(str(tasks), "v1.2.3", state)
    assert check.gates == ([("HUMAN-APPROVE-v1.2.3-005", "WONT-DO")] if counted else [])


def test_a_close_after_the_open_and_another_versions_close_do_not_bound_the_cut(tmp_path):
    tasks = tmp_path / "tasks"
    _gate(tasks, "HUMAN-APPROVE-v1.2.3-005", "WONT-DO", "- TESTER-20261120-004-verify-1-2-3")
    _closed_cut(tmp_path, "2026-11-26T03:00:00Z")
    other = tmp_path / "release-state" / "history" / "v1.2.4-cancelled.json"
    other.write_text(json.dumps({"rc": "v1.2.4", "closed_at": "2026-11-22T00:00:00Z"}), encoding="utf-8")
    state = _release_state(tmp_path, "2026-11-25T09:00:00+00:00", "cm/open-rc.sh (manual)")
    check = ag.approval_gate_check(str(tasks), "v1.2.3", state)
    assert check.unmet == [("HUMAN-APPROVE-v1.2.3-005", "WONT-DO")]
    assert any("every gate counts" in note for note in check.notes)


def test_a_hand_open_is_not_held_by_a_gate_without_created_at_dated_the_day_an_earlier_cut_closed(tmp_path):
    tasks = tmp_path / "tasks"
    _gate(tasks, "HUMAN-APPROVE-v1.2.3-021", "WONT-DO", "- CODER-20261125-019-x, TESTER-20261125-020-verify-1-2-3")
    _closed_cut(tmp_path, "2026-11-25T05:17:50Z")
    state = _release_state(tmp_path, "2026-11-25T05:17:57+00:00", "cm/open-rc.sh (manual)")
    check = ag.approval_gate_check(str(tasks), "v1.2.3", state)
    assert check.gates == []
    assert check.uncertain == []
    assert any("HUMAN-APPROVE-v1.2.3-021" in note and "no approval gate of its own" in note for note in check.notes)
    result = subprocess.run(
        [sys.executable, str(_MODULE), "check", "--release-state", state, "--", str(tasks), "v1.2.3"],
        capture_output=True,
        text=True,
        cwd=tmp_path,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == ["unmet=none"]


@pytest.mark.parametrize(
    "readme",
    [
        {"created_at": "2026-11-25T05:18:30+00:00"},
        {"open_task": "CM-20261125-030-open-rc-1-2-3", "created_at": "2026-11-25T05:40:00Z"},
    ],
)
def test_a_same_day_hand_opens_own_gate_holds_it_until_done(tmp_path, readme):
    tasks = tmp_path / "tasks"
    current = "HUMAN-APPROVE-v1.2.3-022"
    _gate(tasks, "HUMAN-APPROVE-v1.2.3-021", "WONT-DO", "- TESTER-20261125-020-verify-1-2-3")
    folder = _gate(tasks, current, "WAITING", "- TESTER-20261125-030-verify-1-2-3", **readme)
    _closed_cut(tmp_path, "2026-11-25T05:17:50Z")
    state = _release_state(tmp_path, "2026-11-25T05:17:57+00:00", "cm/open-rc.sh (manual)")
    assert ag.approval_gate_check(str(tasks), "v1.2.3", state).unmet == [(current, "WAITING")]
    (folder / "status.md").write_text("# Status\n\n## State\nDONE\n", encoding="utf-8")
    check = ag.approval_gate_check(str(tasks), "v1.2.3", state)
    assert check.gates == [(current, "DONE")]
    assert check.unmet == []


def test_a_hand_open_counts_a_gate_it_cannot_place_as_of_uncertain_cut(tmp_path):
    tasks = tmp_path / "tasks"
    _gate(tasks, "HUMAN-APPROVE-v1.2.3-021", "WONT-DO")
    _closed_cut(tmp_path, "2026-11-25T05:17:50Z")
    state = _release_state(tmp_path, "2026-11-25T05:17:57+00:00", "cm/open-rc.sh (manual)")
    check = ag.approval_gate_check(str(tasks), "v1.2.3", state)
    assert check.unmet == [("HUMAN-APPROVE-v1.2.3-021", "WONT-DO")]
    assert check.uncertain == ["HUMAN-APPROVE-v1.2.3-021"]
    assert any("HUMAN-APPROVE-v1.2.3-021" in note and "cannot be told" in note for note in check.notes)


def test_cli_reports_a_new_cuts_gate_unmet_until_done_never_the_earlier_done_gate(tmp_path):
    tasks = tmp_path / "tasks"
    _gate(tasks, "HUMAN-APPROVE-v1.2.3-012", "DONE", "- TESTER-20261120-011-verify-1-2-3", open_task=_EARLIER_OPEN)
    new_gate = _gate(tasks, "HUMAN-APPROVE-v1.2.3-013", "WAITING", "- TESTER-20261125-011-verify-1-2-3", open_task=_OPEN)
    state = _release_state(tmp_path, "2026-11-25T00:46:37+00:00", _OPEN)

    def run() -> list[str]:
        result = subprocess.run(
            [sys.executable, str(_MODULE), "check", "--release-state", state, "--", str(tasks), "v1.2.3"],
            capture_output=True,
            text=True,
            cwd=tmp_path,
        )
        assert result.returncode == 0, result.stderr
        assert "HUMAN-APPROVE-v1.2.3-012" not in result.stdout
        assert "HUMAN-APPROVE-v1.2.3-012" in result.stderr
        return result.stdout.splitlines()

    assert run() == ["gate=HUMAN-APPROVE-v1.2.3-013 state=WAITING", "unmet=HUMAN-APPROVE-v1.2.3-013:WAITING"]
    (new_gate / "status.md").write_text("# Status\n\n## State\nDONE\n", encoding="utf-8")
    assert run() == ["gate=HUMAN-APPROVE-v1.2.3-013 state=DONE", "unmet=none"]


# ---------------------------------------------------------------------------
# Retiring, and the standing every reader asks
# ---------------------------------------------------------------------------


def _state_file(tmp_path: pathlib.Path, active: str) -> str:
    path = tmp_path / "release-state.md"
    path.write_text(
        f"# Release State\n\n## Active RC\n{active}\n\n## RC Opened At\nnone\n\n## RC Opened By Task\nnone\n",
        encoding="utf-8",
    )
    return str(path)


def test_retire_gates_retires_every_gate_of_the_version_once_and_leaves_status_alone(tmp_path):
    tasks = tmp_path / "tasks"
    first = _gate(tasks, "HUMAN-APPROVE-v1.2.3-005", "WONT-DO")
    second = _gate(tasks, "HUMAN-APPROVE-v1.2.3-012", "DONE", open_task=_OPEN)
    other = _gate(tasks, "HUMAN-APPROVE-v1.2.4-012", "WAITING")
    status_before = (first / "status.md").read_bytes()
    readme_before = (first / "README.md").read_text(encoding="utf-8")

    retired, failures = ag.retire_gates(str(tasks), "v1.2.3", "ai_rc/v1.2.3")

    assert retired == [("HUMAN-APPROVE-v1.2.3-005", "WONT-DO"), ("HUMAN-APPROVE-v1.2.3-012", "DONE")]
    assert failures == []
    assert (first / "status.md").read_bytes() == status_before
    text = (first / "README.md").read_text(encoding="utf-8")
    assert text.startswith(readme_before)
    assert "## Retired\n" in text and "ai_rc/v1.2.3" in text
    assert ag.gate_retired(str(first)) and ag.gate_retired(str(second))
    assert not ag.gate_retired(str(other))
    assert ag.retire_gates(str(tasks), "v1.2.3", "ai_rc/v1.2.3") == ([], [])
    assert (first / "README.md").read_text(encoding="utf-8") == text


@pytest.mark.parametrize("opened_at", ["none", "2026-11-25T00:46:37+00:00"])
def test_a_retired_gate_never_counts_even_where_every_gate_would(tmp_path, opened_at):
    tasks = tmp_path / "tasks"
    _gate(tasks, "HUMAN-APPROVE-v1.2.3-012", "WONT-DO", "- CODER-20261125-008-x")
    ag.retire_gates(str(tasks), "v1.2.3", "rc/v1.2.3")
    state = _release_state(tmp_path, opened_at, _OPEN)
    for release_state in (None, state):
        check = ag.approval_gate_check(str(tasks), "v1.2.3", release_state)
        assert check.gates == []
        assert any("retired" in note for note in check.notes)


def test_a_new_cuts_gate_counts_beside_a_retired_one(tmp_path):
    tasks = tmp_path / "tasks"
    _gate(tasks, "HUMAN-APPROVE-v1.2.3-012", "DONE", open_task=_EARLIER_OPEN)
    ag.retire_gates(str(tasks), "v1.2.3", "rc/v1.2.3")
    _gate(tasks, "HUMAN-APPROVE-v1.2.3-013", "WAITING", open_task=_OPEN)
    state = _release_state(tmp_path, "none", "none")
    check = ag.approval_gate_check(str(tasks), "v1.2.3", state)
    assert check.unmet == [("HUMAN-APPROVE-v1.2.3-013", "WAITING")]


def test_gate_standing_follows_the_open_cut(tmp_path):
    tasks = tmp_path / "tasks"
    _gate(tasks, "HUMAN-APPROVE-v1.2.3-012", "WONT-DO", open_task=_EARLIER_OPEN)
    _gate(tasks, "HUMAN-APPROVE-v1.2.3-013", "WAITING", open_task=_OPEN)
    _gate(tasks, "HUMAN-APPROVE-v1.2.3-014", "DONE", open_task=_EARLIER_OPEN)
    (tasks / "HUMAN-APPROVE-v1.2.3-014" / "README.md").write_text(
        "# Task\n\n## Retired\n2026-11-24T00:00:00+00:00 -- retired\n", encoding="utf-8"
    )
    ids = [f"HUMAN-APPROVE-v1.2.3-{seq}" for seq in ("012", "013", "014", "099")]
    state = _release_state(tmp_path, "2026-11-25T00:46:37+00:00", _OPEN)
    assert ag.gate_standing(str(tasks), ids, state) == {
        "HUMAN-APPROVE-v1.2.3-012": ag.STANDING_EARLIER_CUT,
        "HUMAN-APPROVE-v1.2.3-013": ag.STANDING_COUNTED,
        "HUMAN-APPROVE-v1.2.3-014": ag.STANDING_RETIRED,
        "HUMAN-APPROVE-v1.2.3-099": ag.STANDING_COUNTED,
    }
    for no_open in (_state_file(tmp_path, "none"), None, str(tmp_path / "absent.md")):
        assert ag.gate_standing(str(tasks), ids, no_open) == {
            "HUMAN-APPROVE-v1.2.3-012": ag.STANDING_COUNTED,
            "HUMAN-APPROVE-v1.2.3-013": ag.STANDING_COUNTED,
            "HUMAN-APPROVE-v1.2.3-014": ag.STANDING_RETIRED,
            "HUMAN-APPROVE-v1.2.3-099": ag.STANDING_COUNTED,
        }
    assert ag.gate_standing(str(tasks), ids[2:3], _state_file(tmp_path, "v1.2.4")) == {ids[2]: ag.STANDING_RETIRED}


@pytest.mark.parametrize("gate_state", ["WONT-DO", "BACKLOG", "DONE"])
@pytest.mark.parametrize(
    ("opened_at", "opened_by"),
    [
        ("2026-11-25T00:46:37+00:00", _OPEN),
        ("2026-11-25T00:46:37+00:00", "none"),
        ("2026-11-25T00:46:37+00:00", "cm/open-rc.sh (manual)"),
    ],
    ids=["by-the-same-task", "by-hand", "by-hand-labelled"],
)
def test_a_retired_gate_stays_retired_when_its_version_is_reopened(tmp_path, gate_state, opened_at, opened_by):
    tasks = tmp_path / "tasks"
    _gate(tasks, "HUMAN-APPROVE-v1.2.3-012", gate_state, open_task=_OPEN)
    ag.retire_gates(str(tasks), "v1.2.3", "rc/v1.2.3")
    _gate(tasks, "HUMAN-APPROVE-v1.2.3-011", "WONT-DO", open_task=_EARLIER_OPEN)
    state = _release_state(tmp_path, opened_at, opened_by)
    standing = ag.gate_standing(str(tasks), ["HUMAN-APPROVE-v1.2.3-012", "HUMAN-APPROVE-v1.2.3-011"], state)
    assert standing["HUMAN-APPROVE-v1.2.3-012"] == ag.STANDING_RETIRED
    if opened_by == _OPEN:
        # A gate of an earlier cut that no cancel retired keeps its meaning: it neither holds nor releases.
        assert standing["HUMAN-APPROVE-v1.2.3-011"] == ag.STANDING_EARLIER_CUT
    assert "HUMAN-APPROVE-v1.2.3-012" not in dict(ag.approval_gate_check(str(tasks), "v1.2.3", state).gates)


def test_cli_standing_prints_one_line_per_gate(tmp_path):
    tasks = tmp_path / "tasks"
    _gate(tasks, "HUMAN-APPROVE-v1.2.3-012", "WONT-DO")
    _gate(tasks, "HUMAN-APPROVE-v1.2.3-013", "WAITING")
    ag.retire_gates(str(tasks), "v1.2.3", "rc/v1.2.3")
    _gate(tasks, "HUMAN-APPROVE-v1.2.4-002", "WAITING")
    state = _state_file(tmp_path, "none")
    result = subprocess.run(
        [
            sys.executable,
            str(_MODULE),
            "standing",
            "--release-state",
            state,
            "--",
            str(tasks),
            "HUMAN-APPROVE-v1.2.3-013",
            "HUMAN-APPROVE-v1.2.4-002",
        ],
        capture_output=True,
        text=True,
        cwd=tmp_path,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == ["HUMAN-APPROVE-v1.2.3-013 retired", "HUMAN-APPROVE-v1.2.4-002 counted"]


# ---------------------------------------------------------------------------
# The refusal every shipping path prints
# ---------------------------------------------------------------------------

_ROOT = "/srv/kanban"
_RERUN = ag.rerun_step(f"{_ROOT}/scripts/cm/release.sh --project demo")
_CANCEL = f"{_ROOT}/scripts/cm/cancel-rc.sh --project demo --key v1.2.3"


def _refusal(gates: list[tuple[str, str]], after: str = _RERUN) -> tuple[str, str, str] | None:
    check = ag.ApprovalGateCheck(gates=gates)
    return ag.gate_refusal(
        check, "v1.2.3", "rc/v1.2.3", "main", kanban_root=_ROOT, project="demo", after_approval=after
    )


def test_a_met_gate_and_no_gate_refuse_nothing():
    assert _refusal([]) is None
    assert _refusal([("HUMAN-APPROVE-v1.2.3-012", "DONE")]) is None


def test_a_pending_gate_is_approved_then_re_run_or_cancelled():
    error, message, remedy = _refusal([("HUMAN-APPROVE-v1.2.3-012", "BACKLOG"), ("HUMAN-APPROVE-v1.2.3-013", "DONE")])
    assert error == ag.NOT_DONE_ERROR == "cm-release.approval-gate-not-done"
    assert message == (
        "v1.2.3 is not released: its approval gate is not DONE (HUMAN-APPROVE-v1.2.3-012:BACKLOG). A release goes "
        "ahead only once its gate is approved (DONE); WONT-DO means it was rejected. Nothing was changed: "
        "rc/v1.2.3, main and the tags are as they were."
    )
    assert remedy == (
        f"To approve: {_ROOT}/scripts/close.sh --project demo --key HUMAN-APPROVE-v1.2.3-012, then re-run "
        f"{_ROOT}/scripts/cm/release.sh --project demo. To abandon the release instead: {_CANCEL}"
    )


def test_the_wakes_release_requeues_its_task_instead_of_a_by_hand_re_run():
    after = ag.requeue_step(_ROOT, "demo", "CM-20261125-014-release-1-2-3")
    _error, _message, remedy = _refusal([("HUMAN-APPROVE-v1.2.3-012", "BACKLOG")], after)
    assert remedy == (
        f"To approve: {_ROOT}/scripts/close.sh --project demo --key HUMAN-APPROVE-v1.2.3-012, then return the "
        f"release task to the queue with {_ROOT}/scripts/reset.sh --project demo --key "
        f"CM-20261125-014-release-1-2-3, and the wake runs the release. To abandon the release instead: {_CANCEL}"
    )
    assert "release.sh" not in remedy.replace("cancel-rc.sh", "")


def test_a_rejected_gate_is_the_cancel_command_alone():
    _error, message, remedy = _refusal([("HUMAN-APPROVE-v1.2.3-012", "WONT-DO")])
    assert "HUMAN-APPROVE-v1.2.3-012:WONT-DO" in message
    assert remedy == _CANCEL


@pytest.mark.parametrize(
    ("state", "remedy_tail"),
    [("WONT-DO", _CANCEL), ("BACKLOG", f"To abandon the release instead: {_CANCEL}")],
)
def test_a_gate_of_uncertain_cut_is_named_as_possibly_earlier_with_the_cancel_that_retires_it(state, remedy_tail):
    check = ag.ApprovalGateCheck(
        gates=[("HUMAN-APPROVE-v1.2.3-012", "WONT-DO"), ("HUMAN-APPROVE-v1.2.3-021", state)],
        uncertain=["HUMAN-APPROVE-v1.2.3-021"],
    )
    _error, message, remedy = ag.gate_refusal(
        check, "v1.2.3", "rc/v1.2.3", "main", kanban_root=_ROOT, project="demo", after_approval=_RERUN
    )
    assert message.endswith(
        " The cut of HUMAN-APPROVE-v1.2.3-021 cannot be placed, so it may be a leftover gate of an earlier cut of "
        "v1.2.3, counted so the release fails closed; cancelling the RC with cm/cancel-rc.sh retires it."
    )
    assert remedy.endswith(remedy_tail)


def test_a_hand_open_that_cannot_tell_its_gates_apart_names_them_in_the_refusal(tmp_path):
    tasks = tmp_path / "tasks"
    _gate(tasks, "HUMAN-APPROVE-v1.2.3-005", "WONT-DO", "- TESTER-20261120-004-verify-1-2-3")
    state = _release_state(tmp_path, "2026-11-25T09:00:00+00:00", "cm/open-rc.sh (manual)")
    check = ag.approval_gate_check(str(tasks), "v1.2.3", state)
    assert check.uncertain == ["HUMAN-APPROVE-v1.2.3-005"]
    _error, message, remedy = ag.gate_refusal(
        check, "v1.2.3", "rc/v1.2.3", "main", kanban_root=_ROOT, project="demo", after_approval=_RERUN
    )
    assert "The cut of HUMAN-APPROVE-v1.2.3-005 cannot be placed" in message
    assert remedy == _CANCEL


def test_a_task_open_and_no_rc_opened_at_mark_no_gate_uncertain(tmp_path):
    tasks = tmp_path / "tasks"
    _gate(tasks, "HUMAN-APPROVE-v1.2.3-012", "WAITING", "- CODER-20261125-008-x")
    task_open = _release_state(tmp_path, "2026-11-25T00:46:37+00:00", _OPEN)
    assert ag.approval_gate_check(str(tasks), "v1.2.3", task_open).uncertain == []
    no_open = _release_state(tmp_path, "none", "none")
    assert ag.approval_gate_check(str(tasks), "v1.2.3", no_open).uncertain == []
    assert ag.approval_gate_check(str(tasks), "v1.2.3").uncertain == []


def test_release_check_scopes_to_the_cut_only_for_the_active_rc(tmp_path):
    tasks = tmp_path / "tasks"
    _gate(tasks, "HUMAN-APPROVE-v1.2.3-005", "WONT-DO", open_task=_EARLIER_OPEN)
    _release_state(tmp_path, "2026-11-25T10:00:00+00:00", _OPEN)
    assert ag.release_check(tmp_path, "v1.2.3").gates == []
    (tmp_path / "release-state.md").write_text("# Release State\n\n## Active RC\nnone\n", encoding="utf-8")
    assert ag.release_check(tmp_path, "v1.2.3").unmet == [("HUMAN-APPROVE-v1.2.3-005", "WONT-DO")]


@pytest.mark.parametrize("release_task", ["", "CM-20261125-014-release-1-2-3"])
def test_cli_refusal_prints_the_check_lines_then_the_refusal(tmp_path, release_task):
    tasks = tmp_path / "tasks"
    _gate(tasks, "HUMAN-APPROVE-v1.2.3-012", "BACKLOG")
    task_args = ["--release-task", release_task] if release_task else []
    result = subprocess.run(
        [
            sys.executable,
            str(_MODULE),
            "refusal",
            "--kanban-root",
            _ROOT,
            "--project",
            "demo",
            "--rc-branch",
            "rc/v1.2.3",
            "--main-branch",
            "main",
            *task_args,
            "--",
            str(tasks),
            "v1.2.3",
        ],
        capture_output=True,
        text=True,
        cwd=tmp_path,
    )
    assert result.returncode == 0, result.stderr
    lines = result.stdout.splitlines()
    assert lines[:3] == [
        "gate=HUMAN-APPROVE-v1.2.3-012 state=BACKLOG",
        "unmet=HUMAN-APPROVE-v1.2.3-012:BACKLOG",
        "error=cm-release.approval-gate-not-done",
    ]
    after = ag.requeue_step(_ROOT, "demo", release_task) if release_task else _RERUN
    _error, message, remedy = _refusal([("HUMAN-APPROVE-v1.2.3-012", "BACKLOG")], after)
    assert lines[3:] == [f"message={message}", f"remedy={remedy}"]


def test_cli_refusal_prints_no_refusal_for_a_met_gate(tmp_path):
    _gate(tmp_path / "tasks", "HUMAN-APPROVE-v1.2.3-012", "DONE")
    result = subprocess.run(
        [
            sys.executable,
            str(_MODULE),
            "refusal",
            "--kanban-root",
            _ROOT,
            "--project",
            "demo",
            "--rc-branch",
            "rc/v1.2.3",
            "--main-branch",
            "main",
            "--",
            str(tmp_path / "tasks"),
            "v1.2.3",
        ],
        capture_output=True,
        text=True,
        cwd=tmp_path,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == ["gate=HUMAN-APPROVE-v1.2.3-012 state=DONE", "unmet=none"]
