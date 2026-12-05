"""
test_ship_policy_tester_task_lookup.py
======================================
The CM ship-policy stage's TESTER-task lookup,
pgai_agent_kanban.cm.ship_policy_report_inputs.tester_task_lookup, and the
``lookup`` mode of that module's command line, which
read_ship_policy_tester_lookup (team/scripts/lib/cm/
release_ship_policy_report.sh) runs through pp_run_ops.

Coverage:
  - A TESTER task for the RC is found, with its state and report path.
  - No matching task (an empty or missing tasks directory, or only
    non-TESTER tasks) prints the not-found values.
  - A TESTER task for a different RC is neither found nor a mismatch.
  - Selection: the last DONE candidate wins over a later non-DONE one; with
    no DONE candidate the last candidate wins.
  - The current open: given release-state.md, a TESTER task created before
    the RC's current open (RC Opened At, or an RC Opened By Task dated on
    or before it, to the sequence) is not a candidate, so an earlier open's
    DONE task never wins over the current open's unfinished one, even when
    the RC was cancelled and reopened the same day; an RC opened once still
    finds its TESTER task; within one open a DONE task still
    wins over a later WONT-DO retry; when no candidate dates from the
    current open, or RC Opened At is none, missing or not a timestamp,
    every candidate is kept; a version with no TESTER task is still not
    found. Through the bash reader too.
  - A DONE task without a report is found with an empty report path: the
    missing-ordered-report input the matrix requeues.
  - Through the bash reader: the stdout lines, exit 0, and the mismatch
    narration on stderr ahead of the values when both streams are merged.
  - A task README holding a byte that is not valid UTF-8 never hides the
    TESTER task.
  - Through the bash reader, a lookup that fails or prints no
    tester_task_found= line ends with tester_task_found=unreadable.
  - A usage error on the module's command line exits 2.

Normalized-match and mismatch reporting through the bash reader are covered
in test_cm_ship_policy_bash.py.
"""

from __future__ import annotations

import pathlib

import pytest

# Imported as a module: a bare tester_task_lookup name here would be
# collected by pytest as a test function.
from pgai_agent_kanban.cm import ship_policy_report_inputs as inputs
from tests.unit.shell_harness import run_bash

# Path to the library under test, relative to team/ (run_bash's cwd).
_LIB = "scripts/lib/cm/release_ship_policy_report.sh"

_NOT_FOUND = [
    "tester_task_dir=",
    "tester_task_id=none",
    "tester_state=none",
    "tester_report_path=",
    "tester_task_found=no",
]


def _task(
    tasks_dir: pathlib.Path,
    task_id: str,
    *,
    role: str = "TESTER",
    version: str = "v1.2.3",
    state: str = "DONE",
    with_report: bool = True,
) -> pathlib.Path:
    task_dir = tasks_dir / task_id
    task_dir.mkdir(parents=True)
    (task_dir / "README.md").write_text(
        f"# Task: {task_id}\n\n## Role\n{role}\n\n## Release Version\n{version}\n", encoding="utf-8"
    )
    (task_dir / "status.md").write_text(f"# Status\n\n## State\n{state}\n", encoding="utf-8")
    if with_report:
        (task_dir / "artifacts").mkdir()
        (task_dir / "artifacts" / "report.md").write_text("## Recommendation\nPASS\n", encoding="utf-8")
    return task_dir


def test_matching_tester_task_is_found_with_its_state_and_report(tmp_path):
    tasks = tmp_path / "tasks"
    task_dir = _task(tasks, "TESTER-20260601-001-verify")
    result = inputs.tester_task_lookup(str(tasks), "v1.2.3")
    assert result.found
    assert result.task_dir == str(task_dir)
    assert result.state == "DONE"
    assert result.mismatches == [] and result.notes == []
    assert inputs.lookup_lines(result) == [
        f"tester_task_dir={task_dir}",
        "tester_task_id=TESTER-20260601-001-verify",
        "tester_state=DONE",
        f"tester_report_path={task_dir / 'artifacts' / 'report.md'}",
        "tester_task_found=yes",
    ]


def test_found_task_without_a_report_prints_an_empty_report_path(tmp_path):
    tasks = tmp_path / "tasks"
    _task(tasks, "TESTER-20260601-001-verify", state="WORKING", with_report=False)
    lines = inputs.lookup_lines(inputs.tester_task_lookup(str(tasks), "v1.2.3"))
    assert "tester_report_path=" in lines
    assert "tester_state=WORKING" in lines
    assert "tester_task_found=yes" in lines


def test_done_task_without_a_report_is_found_and_reads_as_a_missing_ordered_report(tmp_path):
    """A DONE TESTER task with no artifacts/report.md is the missing-ordered-
    report input: found, state DONE, empty report path -- which the matrix
    reads as verification that did not run (requeued once, never HALT), not
    as the test-not-required row."""
    tasks = tmp_path / "tasks"
    task_dir = _task(tasks, "TESTER-20260601-001-verify", state="DONE", with_report=False)
    lines = inputs.lookup_lines(inputs.tester_task_lookup(str(tasks), "v1.2.3"))
    assert lines == [
        f"tester_task_dir={task_dir}",
        "tester_task_id=TESTER-20260601-001-verify",
        "tester_state=DONE",
        "tester_report_path=",
        "tester_task_found=yes",
    ]
    decision = run_bash(
        tmp_path,
        "source scripts/lib/cm/release_ship_policy.sh && "
        "cm_ship_policy done none none no yes unknown unknown no available",
    )
    assert decision.returncode == 0, decision.stderr
    assert decision.stdout.strip() == "REQUEUE-VERIFICATION"


def test_no_matching_task_prints_the_not_found_values(tmp_path):
    tasks = tmp_path / "tasks"
    _task(tasks, "CODER-20260601-001-build", role="CODER")
    (tasks / "TESTER-20260601-002-no-readme").mkdir()
    for tasks_dir in (tasks, tmp_path / "missing"):
        result = inputs.tester_task_lookup(str(tasks_dir), "v1.2.3")
        assert not result.found
        assert inputs.lookup_lines(result) == _NOT_FOUND


def test_tester_task_for_a_different_rc_is_neither_found_nor_a_mismatch(tmp_path):
    tasks = tmp_path / "tasks"
    _task(tasks, "TESTER-20260601-001-verify", version="v1.2.2")
    result = inputs.tester_task_lookup(str(tasks), "v1.2.3")
    assert not result.found
    assert result.mismatches == [] and result.notes == []
    assert inputs.lookup_lines(result) == _NOT_FOUND


def test_last_done_candidate_wins_over_a_later_unfinished_one(tmp_path):
    tasks = tmp_path / "tasks"
    _task(tasks, "TESTER-20260601-001-first", state="DONE")
    done = _task(tasks, "TESTER-20260601-002-second", state="done")
    _task(tasks, "TESTER-20260601-003-third", state="WORKING")
    result = inputs.tester_task_lookup(str(tasks), "v1.2.3")
    assert (result.task_dir, result.state) == (str(done), "done")


def test_without_a_done_candidate_the_last_candidate_wins(tmp_path):
    tasks = tmp_path / "tasks"
    _task(tasks, "TESTER-20260601-001-first", state="BLOCKED")
    last = _task(tasks, "TESTER-20260601-002-second", state="WORKING")
    result = inputs.tester_task_lookup(str(tasks), "v1.2.3")
    assert (result.task_dir, result.state) == (str(last), "WORKING")


def test_bash_reader_prints_the_values_and_exits_zero(tmp_path):
    tasks = tmp_path / "tasks"
    task_dir = _task(tasks, "TESTER-20260601-001-verify")
    _task(tasks, "TESTER-20260601-002-other", version="v9.9.9")
    result = run_bash(tmp_path, f"source {_LIB} && read_ship_policy_tester_lookup '{tasks}' 'v1.2.3'")
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == [
        f"tester_task_dir={task_dir}",
        "tester_task_id=TESTER-20260601-001-verify",
        "tester_state=DONE",
        f"tester_report_path={task_dir / 'artifacts' / 'report.md'}",
        "tester_task_found=yes",
    ]
    assert result.stderr == ""


def test_bash_reader_narrates_mismatches_ahead_of_the_values_when_streams_merge(tmp_path):
    tasks = tmp_path / "tasks"
    task_dir = _task(tasks, "TESTER-20260601-001-verify", role="tester")
    result = run_bash(tmp_path, f"source {_LIB} && read_ship_policy_tester_lookup '{tasks}' 'v1.2.3' 2>&1")
    assert result.returncode == 0, result.stdout
    lines = result.stdout.splitlines()
    readme = task_dir / "README.md"
    assert lines[0] == (
        f"TESTER task TESTER-20260601-001-verify: Role 'tester' in {readme} matched TESTER only after normalization"
    )
    assert lines[1:] == [
        f"tester_task_dir={task_dir}",
        "tester_task_id=TESTER-20260601-001-verify",
        "tester_state=DONE",
        f"tester_report_path={readme.parent / 'artifacts' / 'report.md'}",
        "tester_task_found=yes",
        "mismatch_field=Role",
        "mismatch_raw=tester",
        f"mismatch_path={readme}",
    ]


def test_bash_reader_on_a_missing_tasks_directory_prints_not_found(tmp_path):
    result = run_bash(tmp_path, f"source {_LIB} && read_ship_policy_tester_lookup '{tmp_path / 'missing'}' 'v1.2.3'")
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == _NOT_FOUND


def test_an_undecodable_readme_never_hides_the_tester_task(tmp_path):
    tasks = tmp_path / "tasks"
    other = tasks / "CODER-20260601-001-build"
    other.mkdir(parents=True)
    (other / "README.md").write_bytes(b"# Task\n\n## Role\nCODER \xff\n")
    (other / "status.md").write_text("# Status\n\n## State\nDONE\n", encoding="utf-8")
    task_dir = _task(tasks, "TESTER-20260601-002-verify")
    result = inputs.tester_task_lookup(str(tasks), "v1.2.3")
    assert (result.task_dir, result.state) == (str(task_dir), "DONE")


@pytest.mark.parametrize(
    "stub",
    [
        'echo "Traceback: boom" >&2; return 1',
        'echo "tester_task_found=yes"; return 1',
        "return 0",
    ],
)
def test_bash_reader_reports_a_failed_lookup_as_unreadable(tmp_path, stub):
    result = run_bash(
        tmp_path,
        f"source {_LIB} && pp_run_ops() {{ {stub}; }} && read_ship_policy_tester_lookup '{tmp_path}' 'v1.2.3'",
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines()[-1] == "tester_task_found=unreadable"
    assert "TESTER-task lookup" in result.stderr and "failed" in result.stderr


def test_lookup_mode_missing_an_argument_is_a_usage_error(tmp_path):
    result = run_bash(
        tmp_path,
        "source scripts/lib/pp_run_ops.sh && "
        f"pp_run_ops pgai_agent_kanban.cm.ship_policy_report_inputs lookup '{tmp_path}'",
    )
    assert result.returncode == 2
    assert "active_rc" in result.stderr


# ---------------------------------------------------------------------------
# The RC's current open (release-state.md)
# ---------------------------------------------------------------------------


def _release_state(path: pathlib.Path, opened_at: str, opened_by: str = "none") -> pathlib.Path:
    path.write_text(
        f"# Release State\n\n## Active RC\nv1.2.0\n\n## RC Opened At\n{opened_at}\n\n"
        f"## RC Opened By Task\n{opened_by}\n",
        encoding="utf-8",
    )
    return path


def _reopened_rc(tmp_path: pathlib.Path) -> tuple[pathlib.Path, pathlib.Path, pathlib.Path]:
    """An earlier open's DONE TESTER task with a report, and the current
    open's BLOCKED one, both for v1.2.0."""
    tasks = tmp_path / "tasks"
    earlier = _task(tasks, "TESTER-20261110-001-verify-1-2-0", version="v1.2.0", state="DONE")
    current = _task(tasks, "TESTER-20261112-004-verify-1-2-0", version="v1.2.0", state="BLOCKED", with_report=False)
    return tasks, earlier, current


@pytest.mark.parametrize("opened_at", ["2026-11-12T09:30:00+00:00", "2026-11-12T09:30:00Z", "2026-11-12"])
def test_an_earlier_opens_done_task_is_not_a_candidate_for_the_current_open(tmp_path, opened_at):
    tasks, earlier, current = _reopened_rc(tmp_path)
    state = _release_state(tmp_path / "release-state.md", opened_at)

    unscoped = inputs.tester_task_lookup(str(tasks), "v1.2.0")
    scoped = inputs.tester_task_lookup(str(tasks), "v1.2.0", str(state))

    assert (unscoped.task_dir, unscoped.state) == (str(earlier), "DONE")
    assert (scoped.task_dir, scoped.state) == (str(current), "BLOCKED")
    assert scoped.mismatches == []
    assert scoped.notes == [
        f"TESTER task(s) TESTER-20261110-001-verify-1-2-0 for v1.2.0 predate its current open "
        f"(RC Opened At {opened_at}) and are not candidates"
    ]
    assert "tester_state=BLOCKED" in inputs.lookup_lines(scoped)


def test_an_open_task_planned_before_the_open_ran_extends_the_current_open(tmp_path):
    """The open task and its TESTER task are planned together; the TESTER
    task can predate RC Opened At and still belong to the current open."""
    tasks = tmp_path / "tasks"
    _task(tasks, "TESTER-20261109-002-verify-1-2-0", version="v1.2.0", state="DONE")
    planned = _task(tasks, "TESTER-20261111-007-verify-1-2-0", version="v1.2.0", state="WORKING", with_report=False)
    state = _release_state(tmp_path / "release-state.md", "2026-11-12T00:10:00+00:00", "CM-20261111-006-open-rc-1-2-0")

    result = inputs.tester_task_lookup(str(tasks), "v1.2.0", str(state))

    assert (result.task_dir, result.state) == (str(planned), "WORKING")
    assert "RC Opened By Task CM-20261111-006-open-rc-1-2-0" in result.notes[0]


def test_a_same_day_cancelled_opens_done_task_is_not_a_candidate_for_the_reopen(tmp_path):
    """Cancelled and reopened at the same version on the same day: the
    cancelled open's DONE task shares the reopen's date but carries a lower
    sequence than the reopen's open task, so the reopen's task is chosen."""
    tasks = tmp_path / "tasks"
    _task(tasks, "TESTER-20261112-004-verify-1-2-0", version="v1.2.0", state="DONE")
    reopen = _task(tasks, "TESTER-20261112-021-verify-1-2-0", version="v1.2.0", state="WORKING", with_report=False)
    state = _release_state(tmp_path / "release-state.md", "2026-11-12T15:40:00+00:00", "CM-20261112-020-open-rc-1-2-0")

    result = inputs.tester_task_lookup(str(tasks), "v1.2.0", str(state))

    assert (result.task_dir, result.state) == (str(reopen), "WORKING")
    assert result.notes == [
        "TESTER task(s) TESTER-20261112-004-verify-1-2-0 for v1.2.0 predate its current open "
        "(RC Opened By Task CM-20261112-020-open-rc-1-2-0) and are not candidates"
    ]


def test_an_rc_opened_once_finds_its_tester_task_planned_with_the_open_task(tmp_path):
    tasks = tmp_path / "tasks"
    tester = _task(tasks, "TESTER-20261112-005-verify-1-2-0", version="v1.2.0", state="DONE")
    state = _release_state(tmp_path / "release-state.md", "2026-11-12T09:30:00+00:00", "CM-20261112-004-open-rc-1-2-0")

    result = inputs.tester_task_lookup(str(tasks), "v1.2.0", str(state))

    assert (result.task_dir, result.state) == (str(tester), "DONE")
    assert result.notes == []


def test_within_one_open_a_done_task_wins_over_a_later_wont_do_retry(tmp_path):
    tasks = tmp_path / "tasks"
    done = _task(tasks, "TESTER-20261112-004-verify-1-2-0", version="v1.2.0", state="DONE")
    _task(tasks, "TESTER-20261113-002-verify-1-2-0-retry", version="v1.2.0", state="WONT-DO", with_report=False)
    state = _release_state(tmp_path / "release-state.md", "2026-11-12T09:30:00+00:00")

    result = inputs.tester_task_lookup(str(tasks), "v1.2.0", str(state))

    assert (result.task_dir, result.state) == (str(done), "DONE")
    assert result.notes == []


def test_with_no_candidate_from_the_current_open_every_candidate_is_kept(tmp_path):
    """A TESTER task is never reported missing because of its date: that
    row would ship the RC unverified."""
    tasks = tmp_path / "tasks"
    only = _task(tasks, "TESTER-20260601-001-verify", version="v1.2.0", state="DONE")
    state = _release_state(tmp_path / "release-state.md", "2026-11-12T09:30:00+00:00")

    result = inputs.tester_task_lookup(str(tasks), "v1.2.0", str(state))

    assert (result.task_dir, result.state) == (str(only), "DONE")
    assert result.notes == [
        "no TESTER task for v1.2.0 dates from its current open (RC Opened At 2026-11-12T09:30:00+00:00); "
        "choosing among the earlier one(s): TESTER-20260601-001-verify"
    ]


@pytest.mark.parametrize("opened_at", ["none", "", "yesterday", None])
def test_an_unreadable_rc_opened_at_keeps_every_candidate(tmp_path, opened_at):
    tasks, earlier, _ = _reopened_rc(tmp_path)
    state = tmp_path / "release-state.md"
    if opened_at is not None:
        _release_state(state, opened_at)

    result = inputs.tester_task_lookup(str(tasks), "v1.2.0", str(state))

    assert (result.task_dir, result.state) == (str(earlier), "DONE")
    assert result.notes == []


def test_a_version_with_no_tester_task_is_still_not_found_for_the_current_open(tmp_path):
    tasks, _, _ = _reopened_rc(tmp_path)
    state = _release_state(tmp_path / "release-state.md", "2026-11-12T09:30:00+00:00")

    result = inputs.tester_task_lookup(str(tasks), "v1.3.0", str(state))

    assert not result.found
    assert inputs.lookup_lines(result) == _NOT_FOUND


def test_bash_reader_scopes_the_lookup_to_the_current_open(tmp_path):
    tasks, _, current = _reopened_rc(tmp_path)
    state = _release_state(tmp_path / "release-state.md", "2026-11-12T09:30:00+00:00")

    result = run_bash(tmp_path, f"source {_LIB} && read_ship_policy_tester_lookup '{tasks}' 'v1.2.0' '{state}'")

    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == [
        f"tester_task_dir={current}",
        "tester_task_id=TESTER-20261112-004-verify-1-2-0",
        "tester_state=BLOCKED",
        "tester_report_path=",
        "tester_task_found=yes",
    ]
    assert "predate its current open" in result.stderr
