"""Tests of the decision wake: every stop of a project found, decided once and carried out."""

from __future__ import annotations

import datetime
import errno
import json
import os
import pathlib
from types import SimpleNamespace

import pytest

from pgai_agent_kanban import task_status
from pgai_agent_kanban.metrics import blocked_ledger
from pgai_agent_kanban.ops.context import OpsContext
from pgai_agent_kanban.ops.locks import acquire_lock, repo_lock_path
from pgai_agent_kanban.overwatch import block_stage_deferral, halt_first, inbox
from pgai_agent_kanban.overwatch.block_record import update_block_record, write_block_record
from pgai_agent_kanban.overwatch.decision_wake import WakeReport, run_project
from pgai_agent_kanban.overwatch.halt_provenance import provenance_lines
from tests.fixtures.fixed_clock import FIXED_NOW
from tests.fixtures.two_project import add_registered_project

_PROJECT = "demo"
_TASK = "CODER-20260101-001-example"
_HOUR = datetime.timedelta(hours=1)
#: The counters file is the runaway detector's own memory; the lock files are the locks'.
_NOT_A_RECORD = ("runaway-counters.json", ".lock")


@pytest.fixture
def root(two_project_root: pathlib.Path) -> pathlib.Path:
    """A kanban root with the project under test."""
    add_registered_project(two_project_root, _PROJECT)
    return two_project_root


def _project(root: pathlib.Path) -> pathlib.Path:
    return root / "projects" / _PROJECT


def _status(root: pathlib.Path, task_id: str = _TASK) -> pathlib.Path:
    return _project(root) / "tasks" / task_id / "status.md"


def _field(root: pathlib.Path, heading: str, task_id: str = _TASK) -> str:
    return task_status.section_value(_status(root, task_id).read_text(encoding="utf-8"), heading).strip()


def _add_task(
    root: pathlib.Path,
    state: str = "BLOCKED",
    *,
    task_id: str = _TASK,
    needs_human: str = "no",
    reason: str | None = None,
    role: str = "CODER",
) -> None:
    """A task folder in *state* with its queue line; *reason* gives it a Block Record two hours old."""
    status = _status(root, task_id)
    status.parent.mkdir()
    (status.parent / "README.md").write_text(f"# Task: {task_id}\n\n## Role\n{role}\n", encoding="utf-8")
    status.write_text(
        f"# Status\n\n## State\n{state}\n\n## Summary\nWorked on it.\n\n## Blockers\nnone\n\n"
        f"## Needs Human\n{needs_human}\n",
        encoding="utf-8",
    )
    if reason:
        write_block_record(status, reason, role, now=FIXED_NOW - 2 * _HOUR)
    with (_project(root) / "tasks" / "queues" / f"{role.lower()}_backlog.md").open("a", encoding="utf-8") as queue:
        queue.write(f"- [{'B' if state == 'BLOCKED' else ' '}] {task_id}\n")


def _cm_halt(root: pathlib.Path) -> pathlib.Path:
    """The HALT a release writes on one of its triggers."""
    halt = _project(root) / "HALT"
    lines = ["# HALT created by CM at 2026-01-15T11:00:00Z: stopped", *provenance_lines("cm-release", "stopped", "2")]
    halt.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return halt


def _operator_halt(root: pathlib.Path) -> None:
    (_project(root) / "HALT").write_text("stopped by hand\n", encoding="utf-8")


def _ship_six_releases(root: pathlib.Path) -> None:
    """One more release in the last hour than the default threshold allows."""
    records = _project(root) / "release-state"
    records.mkdir()
    for number in range(1, 7):
        closed = (FIXED_NOW - datetime.timedelta(minutes=number)).isoformat()
        record = {"rc": f"v1.0.{number}", "outcome": "shipped", "closed_at": closed}
        (records / f"v1.0.{number}.json").write_text(json.dumps(record), encoding="utf-8")


def _set_overwatch_key(root: pathlib.Path, line: str) -> None:
    with (_project(root) / "project.cfg").open("a", encoding="utf-8") as config:
        config.write(f"\n[overwatch]\n{line}\n")


def _fire(root: pathlib.Path, *, minutes: int = 0, **options: object) -> WakeReport:
    now = FIXED_NOW + datetime.timedelta(minutes=minutes)
    return run_project(root, _PROJECT, now=now, env={}, **options)


def _items(report: WakeReport) -> list[tuple[str, str]]:
    return [(result.stop.item, result.stop.subject) for result in report.results]


def _entries(root: pathlib.Path) -> tuple[inbox.InboxEntry, ...]:
    return inbox.list_open(OpsContext(kanban_root=root), _PROJECT)


def _records(root: pathlib.Path) -> dict[str, str]:
    """Every file of the project a decision could write to, with its text."""
    return {
        str(path.relative_to(root)): path.read_text(encoding="utf-8")
        for path in sorted(_project(root).rglob("*"))
        if path.is_file() and not path.name.endswith(_NOT_A_RECORD)
    }


def _assert_one_entry_about_the_task(root: pathlib.Path, *, others: int = 0) -> inbox.InboxEntry:
    """One open entry about the task (beside *others* about other stops), naming it and the commands that
    resolve its block."""
    entries = _entries(root)
    assert len(entries) == 1 + others
    (entry,) = [entry for entry in entries if entry.source == _TASK]
    command = f"{root}/scripts/task-status.sh --project {_PROJECT} --key {_TASK} --state"
    assert entry.source == _TASK
    assert _TASK in entry.question
    assert f"{command} BACKLOG --needs-human no" in entry.how_to_answer
    assert f"{command} WONT-DO --needs-human no" in entry.how_to_answer
    return entry


# ---------------------------------------------------------------------------
# Each stop once, in order
# ---------------------------------------------------------------------------


@pytest.mark.rule("OVW-06")
@pytest.mark.parametrize(
    ("write_halt", "item"),
    [pytest.param(_operator_halt, "halt", id="halt"), pytest.param(_cm_halt, "rc-failure", id="rc-level-failure")],
)
def test_the_halt_is_decided_first_then_blocked_tasks_then_tasks_asking_for_a_human(root, write_halt, item):
    blocked, asking = ("WRITER-20260101-009-blocked", "CODER-20260101-001-asking")
    _add_task(root, "BACKLOG", task_id=asking, needs_human="yes")
    _add_task(root, task_id=blocked, role="WRITER")
    write_halt(root)

    report = _fire(root, dry_run=True)

    assert _items(report) == [(item, "halt:demo"), ("block", blocked), ("needs-human", asking)]


@pytest.mark.rule("OVW-06")
def test_a_runaway_is_decided_for_the_project_itself_when_nothing_in_it_is_stopped(root):
    _ship_six_releases(root)

    report = _fire(root)

    assert _items(report) == [("project", "project:demo")]
    assert (_project(root) / "HALT").exists()


@pytest.mark.rule("OVW-06")
@pytest.mark.parametrize(
    "stop",
    [
        pytest.param(lambda root: _add_task(root, reason="missing_readme"), id="question-parked-about-a-block"),
        pytest.param(
            lambda root: _add_task(root),
            id="question-parked-about-a-block-with-no-record",
        ),
        pytest.param(lambda root: _add_task(root, "BACKLOG", needs_human="yes"), id="question-parked-for-a-human"),
        pytest.param(lambda root: _add_task(root, reason="agent_unclassified"), id="block-in-its-first-cool-down"),
        pytest.param(_ship_six_releases, id="runaway-project"),
        pytest.param(
            lambda root: (_operator_halt(root), _add_task(root)),
            id="block-under-an-operator-halt",
        ),
    ],
)
def test_a_firing_that_finds_the_same_stop_again_writes_nothing_new(root, stop):
    stop(root)
    _fire(root)
    after_the_first = _records(root)

    _fire(root, minutes=5)

    assert _records(root) == after_the_first


# ---------------------------------------------------------------------------
# The repo lock, the backups and the budgets
# ---------------------------------------------------------------------------


@pytest.mark.rule("OVW-04")
def test_the_first_cool_down_of_a_block_is_recorded_after_a_backup_of_the_status(root):
    _add_task(root, reason="agent_unclassified")
    before = _status(root).read_text(encoding="utf-8")

    _fire(root)

    assert _status(root).read_text(encoding="utf-8") != before
    (backup,) = (_project(root) / "overwatch" / "backups").rglob(f"{_TASK}/status.md")
    assert backup.read_text(encoding="utf-8") == before


@pytest.mark.rule("OVW-04")
def test_the_first_cool_down_of_a_block_is_not_recorded_while_the_repo_lock_is_held(root):
    _add_task(root, reason="agent_unclassified")
    before = _status(root).read_text(encoding="utf-8")

    with acquire_lock(repo_lock_path(root, _PROJECT), holder="coder", pid=os.getpid(), op="wake", task="none"):
        _fire(root, lock_wait_seconds=0)

    assert _status(root).read_text(encoding="utf-8") == before


@pytest.mark.rule("OVW-04")
def test_a_repo_lock_held_past_the_wait_ends_the_run_at_the_first_stop(root):
    first, second = "CODER-20260101-001-first", "CODER-20260101-002-second"
    for task_id in (first, second):
        _add_task(root, "BACKLOG", task_id=task_id, needs_human="yes")

    with acquire_lock(repo_lock_path(root, _PROJECT), holder="coder", pid=os.getpid(), op="wake", task="none"):
        report = _fire(root, lock_wait_seconds=0)

    assert _items(report) == [("needs-human", first)]


@pytest.mark.rule("OVW-08")
@pytest.mark.parametrize(("budget", "state"), [(1, "BLOCKED"), (2, "BACKLOG")], ids=["spent", "one-left"])
def test_the_projects_requeue_budget_bounds_the_requeues_of_a_task(root, budget, state):
    _set_overwatch_key(root, f"requeue_budget = {budget}")
    _add_task(root, reason="agent_unclassified")
    update_block_record(_status(root), record_requeue="zero_progress", cooldown_until=FIXED_NOW - _HOUR)

    _fire(root)

    assert _field(root, "State") == state


@pytest.mark.rule("OVW-08")
def test_a_reset_that_did_not_help_is_not_made_a_second_time(root):
    _add_task(root, reason="invalid_state")
    _fire(root)
    after_the_first = _field(root, "State")
    task_status.write_task_status(_status(root), state="BLOCKED", needs_human="yes")
    write_block_record(_status(root), "invalid_state", "CODER", now=FIXED_NOW + _HOUR / 2)

    _fire(root, minutes=60)

    assert (after_the_first, _field(root, "State")) == ("BACKLOG", "BLOCKED")
    _assert_one_entry_about_the_task(root)


# ---------------------------------------------------------------------------
# What goes to the operator inbox
# ---------------------------------------------------------------------------


def _fail_on_a_provider_error(root: pathlib.Path, *, retry: int, minutes: int) -> None:
    """The task's agent met the outage once more: the block the wake writes, with *retry* of 3 retries counted."""
    status = _status(root)
    at_the_cap = retry >= 3
    task_status.write_task_status(status, state="BLOCKED", needs_human="yes" if at_the_cap else "no")
    retries = f"reason_code: transient_api_error\nretry_count: {retry}\nretry_limit: 3\nlast_error: 529 Overloaded"
    text = task_status.set_or_append_section(status.read_text(encoding="utf-8"), "Transient Retry", retries)
    status.write_text(text, encoding="utf-8")
    write_block_record(status, "transient_api_error", "CODER", now=FIXED_NOW + datetime.timedelta(minutes=minutes))


@pytest.mark.rule("BLOCK-05")
def test_a_provider_outage_over_many_firings_ends_as_one_question_about_a_blocked_task_and_no_halt(root):
    _add_task(root, "BACKLOG")
    states = []
    for retry in range(1, 5):  # two retries below the cap, the return to BACKLOG at the cap, then the question
        _fail_on_a_provider_error(root, retry=retry, minutes=60 * retry)
        _fire(root, minutes=60 * retry + 30)
        states.append(_field(root, "State"))
        if retry < 3:  # the retry is the transient-error handler's own
            task_status.write_task_status(_status(root), state="BACKLOG", needs_human="no")
            update_block_record(_status(root), record_requeue="transient_api_error")

    _fire(root, minutes=360)

    assert states == ["BLOCKED", "BLOCKED", "BACKLOG", "BLOCKED"]
    assert _field(root, "State") == "BLOCKED"
    _assert_one_entry_about_the_task(root)
    assert not (_project(root) / "HALT").exists()


@pytest.mark.rule("OVW-07")
def test_a_task_asking_for_a_human_is_parked_as_one_question_and_stops_asking(root):
    _add_task(root, "BACKLOG", needs_human="yes")

    _fire(root)
    _fire(root, minutes=60)

    entry = _assert_one_entry_about_the_task(root)
    assert _field(root, "Needs Human") == "no"
    assert entry.entry_id in _field(root, "Blockers")


@pytest.mark.rule("OVW-07")
@pytest.mark.parametrize("reason", [None, "missing_readme"], ids=["no-record", "record"])
def test_a_question_about_a_block_leaves_the_task_blocked_with_the_record_it_had(root, reason):
    _add_task(root, needs_human="yes", reason=reason)
    record_before = task_status.read_section(_status(root).read_text(encoding="utf-8"), "Block Record")

    for hours in (0, 12, 24):
        _fire(root, minutes=60 * hours)

    _assert_one_entry_about_the_task(root)
    assert (_field(root, "State"), _field(root, "Needs Human")) == ("BLOCKED", "no")
    assert task_status.read_section(_status(root).read_text(encoding="utf-8"), "Block Record") == record_before
    ledger = blocked_ledger.parse_records(str(blocked_ledger.ledger_path_for_project(root, _PROJECT)))
    kinds = [record["kind"] for record in ledger if record["source"] == task_status.task_ledger_source(_TASK)]
    assert kinds == ["block-start", "block-end"]


@pytest.mark.rule("OVW-07")
def test_a_classifier_table_that_does_not_load_leaves_one_question_per_stop(root, tmp_path):
    _add_task(root, reason="invalid_state")
    broken = tmp_path / "table.yaml"
    broken.write_text("reason_codes: [\n", encoding="utf-8")

    for minutes in (0, 60):
        _fire(root, minutes=minutes, table_path=str(broken))

    _assert_one_entry_about_the_task(root)
    assert _field(root, "Needs Human") == "no"


@pytest.mark.rule("OVW-07")
def test_a_verb_block_triage_false_keeps_unrun_is_reported_once_and_changes_no_task(root):
    _add_task(root, reason="zero_progress")
    before = _status(root).read_text(encoding="utf-8")

    for minutes in (0, 60):
        _fire(root, minutes=minutes, triage_enabled=False)

    assert "requeue" in _assert_one_entry_about_the_task(root).question
    assert _status(root).read_text(encoding="utf-8") == before


@pytest.mark.rule("OVW-07")
def test_a_repair_halt_that_cannot_be_written_leaves_one_entry_and_the_verb_unrun(root, monkeypatch):
    _add_task(root, reason="invalid_state")

    def no_space(*_args: object) -> bool:
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(halt_first, "write_repair_halt", no_space)

    for minutes in (0, 60):
        _fire(root, minutes=minutes)

    assert "reset-to-backlog" in _assert_one_entry_about_the_task(root).question
    assert _field(root, "State") == "BLOCKED"
    assert _field(root, "Needs Human") == "no"


@pytest.mark.rule("OVW-07")
def test_an_error_while_a_verb_is_carried_out_leaves_one_entry_naming_the_verb(root):
    _add_task(root, reason="invalid_state")
    backups = _project(root) / "overwatch" / "backups"
    backups.rmdir()
    backups.write_text("in the way\n", encoding="utf-8")

    for minutes in (0, 60):
        _fire(root, minutes=minutes)

    assert "reset-to-backlog" in _assert_one_entry_about_the_task(root).question
    assert _field(root, "Needs Human") == "no"


@pytest.mark.rule("OVW-07")
def test_a_verb_whose_handler_refuses_asks_the_operator_and_raises_no_needs_human(root):
    # The project has no readable dev tree, so the commits of the killed attempt cannot be saved first.
    _add_task(root, reason="per_task_timeout")

    _fire(root)

    _assert_one_entry_about_the_task(root)
    assert _field(root, "State") == "BLOCKED"
    assert _field(root, "Needs Human") == "no"


@pytest.mark.rule("OVW-07")
def test_a_resolution_stage_that_fails_leaves_one_entry_naming_the_halt(root, monkeypatch):
    halt = _cm_halt(root)
    before = halt.read_bytes()

    def fail(*_args: object) -> None:
        raise OSError(errno.EIO, "Input/output error")

    monkeypatch.setattr(block_stage_deferral, "run_resolution_stage", fail)

    for minutes in (0, 60):
        _fire(root, minutes=minutes)

    assert halt.read_bytes() == before
    (entry,) = _entries(root)
    assert "resolution-stage" in entry.question
    assert f"{root}/scripts/unhalt.sh --project {_PROJECT}" in entry.how_to_answer


@pytest.mark.rule("OVW-07")
def test_a_resolution_stage_that_declines_a_halt_leaves_only_its_own_question(root, monkeypatch):
    _cm_halt(root)
    ctx = OpsContext(kanban_root=root)

    def ask_in_lane_c(_project_name: str, _kanban_root: str) -> SimpleNamespace:
        inbox.write_entry(
            ctx, _PROJECT, source="rc:v1.4.0", question="Lane C: what now?", meanwhile="-", how_to_answer="-"
        )
        return SimpleNamespace(status="declined", reason="classified Lane C", ledger_entry_id=None)

    monkeypatch.setattr(block_stage_deferral, "run_resolution_stage", ask_in_lane_c)

    _fire(root)

    assert [entry.source for entry in _entries(root)] == ["rc:v1.4.0"]


@pytest.mark.rule("OVW-07")
def test_a_blocked_task_that_cannot_be_decided_for_a_bad_requeue_budget_is_asked_about(root):
    _set_overwatch_key(root, "requeue_budget = three")
    _add_task(root, reason="invalid_state")
    asking = "CODER-20260101-002-asking"
    _add_task(root, "BACKLOG", task_id=asking, needs_human="yes")
    task_files = [_status(root), _status(root).parent / "README.md", _project(root) / "tasks/queues/coder_backlog.md"]
    before = [path.read_text(encoding="utf-8") for path in task_files]

    _fire(root)
    _fire(root, minutes=60)

    entry = _assert_one_entry_about_the_task(root, others=1)
    assert "requeue_budget" in entry.question and "'three'" in entry.question
    assert str(_project(root) / "project.cfg") in entry.question
    assert [path.read_text(encoding="utf-8") for path in task_files] == before
    assert _field(root, "Needs Human", asking) == "no"


@pytest.mark.rule("OVW-07")
def test_a_bad_requeue_budget_in_kanban_cfg_is_named_with_its_file_and_a_dry_run_asks_nothing(root):
    with (root / "kanban.cfg").open("a", encoding="utf-8") as config:
        config.write("\n[overwatch]\nrequeue_budget = 2.5\n")
    _add_task(root, reason="invalid_state")

    dry = _fire(root, dry_run=True)
    assert _entries(root) == ()
    assert [line.result for line in dry.results] == ["failed"]

    _fire(root)

    entry = _assert_one_entry_about_the_task(root)
    assert "'2.5'" in entry.question and str(root / "kanban.cfg") in entry.question


@pytest.mark.rule("OVW-07")
def test_a_blocked_task_is_decided_once_its_requeue_budget_is_corrected(root):
    _set_overwatch_key(root, "requeue_budget = three")
    _add_task(root, reason="invalid_state")
    _fire(root)
    config = _project(root) / "project.cfg"
    config.write_text(config.read_text(encoding="utf-8").replace("= three", "= 3"), encoding="utf-8")

    report = _fire(root, minutes=60)

    assert [line.result for line in report.results] != ["failed"]
    assert _field(root, "State") == "BACKLOG"


@pytest.mark.rule("OVW-07")
def test_no_question_is_asked_about_a_task_the_same_firing_has_just_closed(root, monkeypatch):
    _add_task(root)
    _cm_halt(root)

    def cancel_the_rc(_project_name: str, _kanban_root: str) -> SimpleNamespace:
        task_status.write_task_status(_status(root), state="WONT-DO")
        (_project(root) / "HALT").unlink()
        return SimpleNamespace(status="executed", reason="cancelled and rebundled", ledger_entry_id=None)

    monkeypatch.setattr(block_stage_deferral, "run_resolution_stage", cancel_the_rc)

    report = _fire(root)

    assert ("block", _TASK) in _items(report)
    assert _entries(root) == ()
    assert _field(root, "Blockers") == "none"


@pytest.mark.rule("OVW-11")
def test_a_detector_a_bad_threshold_turned_off_is_one_inbox_entry_naming_the_key(root):
    _set_overwatch_key(root, "runaway_releases_per_hour = many")
    _ship_six_releases(root)

    for minutes in (0, 5):
        _fire(root, minutes=minutes)

    (entry,) = _entries(root)
    assert "runaway_releases_per_hour" in entry.question
    assert str(_project(root) / "project.cfg") in entry.how_to_answer
    assert not (_project(root) / "HALT").exists()
