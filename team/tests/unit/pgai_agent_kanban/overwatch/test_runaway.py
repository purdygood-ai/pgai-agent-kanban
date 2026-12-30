"""Tests of team/pgai_agent_kanban/overwatch/runaway.py: the HALT the runaway detector writes."""

from __future__ import annotations

import datetime
import json
import pathlib
from collections.abc import Callable

import pytest
from pgai_agent_kanban.ops.context import OpsContext
from pgai_agent_kanban.overwatch import inbox, runaway
from pgai_agent_kanban.overwatch.block_record import (
    update_block_record,
    write_block_record,
)
from pgai_agent_kanban.overwatch.runaway import COUNTER_RELEASES, record_event, run
from tests.fixtures.fixed_clock import FixedClock
from tests.fixtures.two_project import add_registered_project


@pytest.mark.rule("HALT-05")
def test_a_runaway_halts_its_own_project_only_and_names_itself(two_project_root, fixed_clock):
    ctx = OpsContext(kanban_root=two_project_root)
    # Six releases in one hour: one more than the documented default of five.
    for patch in range(6):
        record_event(
            ctx,
            "project-a",
            COUNTER_RELEASES,
            key=f"release:v1.0.{patch}",
            at=fixed_clock.iso,
        )

    run(ctx, "project-a", now=fixed_clock.now)

    halts = [path.relative_to(two_project_root).as_posix() for path in two_project_root.rglob("HALT")]
    assert halts == ["projects/project-a/HALT"]
    header = (two_project_root / halts[0]).read_text(encoding="utf-8").splitlines()
    assert "# halt-writer: overwatch-runaway" in header
    for field in ("# halt-reason: ", "# remedy: "):
        assert any(line.startswith(field) and line.removeprefix(field).strip() for line in header), field


_PROJECT = "demo"


_NEIGHBOR = "neighbor"


_TASK = "CODER-20260101-001-example"


_MINUTE = datetime.timedelta(minutes=1)


_HOUR = datetime.timedelta(hours=1)


@pytest.fixture
def root(two_project_root: pathlib.Path) -> pathlib.Path:
    """A kanban root with the project under test and a neighbor."""
    add_registered_project(two_project_root, _PROJECT)
    add_registered_project(two_project_root, _NEIGHBOR)
    return two_project_root


def _project(root: pathlib.Path, name: str = _PROJECT) -> pathlib.Path:
    return root / "projects" / name


def _run(root: pathlib.Path, now: datetime.datetime, project: str = _PROJECT) -> runaway.RunawayResult:
    return runaway.run(OpsContext(kanban_root=root), project, now=now)


def _entries(root: pathlib.Path, project: str = _PROJECT) -> tuple[inbox.InboxEntry, ...]:
    return inbox.list_open(OpsContext(kanban_root=root), project)


def _closed_rc(
    root: pathlib.Path,
    number: int,
    at: datetime.datetime,
    outcome: str,
    project: str = _PROJECT,
) -> None:
    """The record of RC v1.0.<number>, closed at *at* with *outcome*."""
    record = _project(root, project) / "release-state" / f"v1.0.{number}.json"
    record.parent.mkdir(exist_ok=True)
    record.write_text(
        json.dumps(
            {
                "rc": f"v1.0.{number}",
                "outcome": outcome,
                "opened_at": at.isoformat(),
                "closed_at": at.isoformat(),
            }
        ),
        encoding="utf-8",
    )


def _ship(
    root: pathlib.Path,
    count: int,
    now: datetime.datetime,
    *,
    first: int = 1,
    project: str = _PROJECT,
) -> None:
    """*count* releases, one a minute, the last a minute before *now*."""
    for back in range(count):
        _closed_rc(root, first + back, now - (back + 1) * _MINUTE, "shipped", project)


def _set_overwatch_key(root: pathlib.Path, line: str) -> None:
    with (_project(root) / "project.cfg").open("a", encoding="utf-8") as config:
        config.write(f"\n[overwatch]\n{line}\n")


def _block(root: pathlib.Path, reason: str, at: datetime.datetime) -> None:
    """Block the task at *at*, as the detector then reads it from the task's Block Record."""
    status = _project(root) / "tasks" / _TASK / "status.md"
    status.parent.mkdir(exist_ok=True)
    if not status.exists():
        status.write_text("# Status\n\n## State\nBLOCKED\n", encoding="utf-8")
    write_block_record(status, reason, "CODER", now=at)
    runaway.observe(OpsContext(kanban_root=root), _PROJECT, now=at)


def _requeue(root: pathlib.Path, reason: str) -> None:
    update_block_record(_project(root) / "tasks" / _TASK / "status.md", record_requeue=reason)


def _add_release(root: pathlib.Path, number: int, now: datetime.datetime) -> None:
    _closed_rc(root, number, now - number * _MINUTE, "shipped")


def _add_cancelled_rc(root: pathlib.Path, number: int, now: datetime.datetime) -> None:
    _closed_rc(root, number, now - number * _HOUR, "cancelled")


def _add_block(root: pathlib.Path, number: int, now: datetime.datetime) -> None:
    _block(root, "invalid_state", now - datetime.timedelta(days=1) + number * _HOUR)


def _add_inbox_entry(root: pathlib.Path, number: int, now: datetime.datetime) -> None:
    inbox.write_entry(
        OpsContext(kanban_root=root),
        _PROJECT,
        source=f"BUG-{number:04d}",
        question=f"Question {number}?",
        meanwhile="Nothing waits.",
        how_to_answer="Answer it.",
        now=now - number * _MINUTE,
    )


@pytest.mark.rule("OVW-11")
@pytest.mark.parametrize(
    ("counter", "default", "add_event"),
    [
        pytest.param("releases_per_hour", 5, _add_release, id="releases"),
        pytest.param("rc_cycles_per_day", 2, _add_cancelled_rc, id="rc-cancel-cycles"),
        pytest.param("reason_repeats", 3, _add_block, id="one-task-blocking-the-same-way"),
        pytest.param("inbox_entries_per_day", 20, _add_inbox_entry, id="inbox-entries"),
    ],
)
def test_a_project_is_halted_by_the_event_that_exceeds_the_default_threshold_not_by_the_one_that_meets_it(
    root: pathlib.Path,
    fixed_clock: FixedClock,
    counter: str,
    default: int,
    add_event: Callable[[pathlib.Path, int, datetime.datetime], None],
):
    halt = _project(root) / "HALT"
    for number in range(1, default + 1):
        add_event(root, number, fixed_clock.now)
    _run(root, fixed_clock.now)
    assert not halt.exists()

    add_event(root, default + 1, fixed_clock.now)
    _run(root, fixed_clock.now)

    lines = halt.read_text(encoding="utf-8").splitlines()
    assert "# halt-writer: overwatch-runaway" in lines
    assert f"# runaway-counter: {counter}" in lines
    assert f"# runaway-threshold: {default}" in lines
    assert f"# runaway-count: {default + 1}" in lines


@pytest.mark.rule("OVW-11")
def test_only_the_project_whose_counter_exceeded_its_own_threshold_is_halted(root, fixed_clock):
    _set_overwatch_key(root, "runaway_releases_per_hour = 1")
    for project in (_PROJECT, _NEIGHBOR):
        _ship(root, 2, fixed_clock.now, project=project)

    for project in (_PROJECT, _NEIGHBOR):
        _run(root, fixed_clock.now, project)

    assert [path.parent.name for path in sorted(root.glob("projects/*/HALT"))] == [_PROJECT]
    assert not (root / "HALT").exists()
    assert _entries(root, _NEIGHBOR) == ()


@pytest.mark.rule("OVW-11")
def test_a_threshold_of_zero_turns_its_counter_off(root, fixed_clock):
    _set_overwatch_key(root, "runaway_releases_per_hour = 0")
    _ship(root, 6, fixed_clock.now)

    _run(root, fixed_clock.now)

    assert not (_project(root) / "HALT").exists()


@pytest.mark.rule("OVW-11")
def test_an_existing_halt_is_left_as_it_is_and_nothing_is_asked(root, fixed_clock):
    halt = _project(root) / "HALT"
    halt.write_text("stopped by hand\n", encoding="utf-8")
    _ship(root, 6, fixed_clock.now)

    result = _run(root, fixed_clock.now)

    assert halt.read_text(encoding="utf-8") == "stopped by hand\n"
    assert result.outcome == "already-halted"
    assert _entries(root) == ()


@pytest.mark.rule("OVW-11")
def test_a_stop_by_two_counters_writes_one_inbox_entry_naming_both_and_the_way_to_resume(root, fixed_clock):
    _ship(root, 6, fixed_clock.now)
    for number in (11, 12, 13):
        _closed_rc(root, number, fixed_clock.now - number * _MINUTE, "cancelled")

    _run(root, fixed_clock.now)

    (entry,) = _entries(root)
    assert "releases_per_hour" in entry.question
    assert "rc_cycles_per_day" in entry.question
    assert f"{root}/scripts/unhalt.sh --project {_PROJECT}" in entry.how_to_answer


@pytest.mark.rule("OVW-11")
def test_the_detector_never_clears_its_own_halt_once_the_project_is_quiet(root, fixed_clock):
    _ship(root, 6, fixed_clock.now)
    _run(root, fixed_clock.now)
    halt = _project(root) / "HALT"
    written = halt.read_text(encoding="utf-8")

    result = _run(root, fixed_clock.now + 48 * _HOUR)

    assert result.trips == ()
    assert halt.read_text(encoding="utf-8") == written


@pytest.mark.rule("OVW-11")
def test_a_resumed_project_trips_again_only_on_events_newer_than_the_trip(root, fixed_clock):
    halt = _project(root) / "HALT"
    _ship(root, 6, fixed_clock.now)
    _run(root, fixed_clock.now)
    halt.unlink()

    later = fixed_clock.now + 10 * _MINUTE
    _ship(root, 5, later, first=20)
    _run(root, later)
    assert not halt.exists()

    _closed_rc(root, 30, later, "shipped")
    _run(root, later)
    assert halt.exists()


@pytest.mark.rule("OVW-11")
def test_a_task_parked_after_a_provider_outage_does_not_halt_its_project_hours_later(root, fixed_clock):
    # Each retry of the outage raises the record's requeues before the task blocks again;
    # after the last one the task stays blocked and the sweep reads it every hour.
    for attempt in range(6):
        if attempt:
            _requeue(root, "transient_api_error")
        _block(root, "transient_api_error", fixed_clock.now + attempt * 10 * _MINUTE)

    for hours in range(1, 9):
        _run(root, fixed_clock.now + hours * _HOUR)

    assert not (_project(root) / "HALT").exists()
    assert _entries(root) == ()


@pytest.mark.rule("OVW-11")
def test_a_threshold_that_is_not_a_whole_number_checks_nothing_for_that_project_and_names_the_key(root, fixed_clock):
    _set_overwatch_key(root, "runaway_inbox_entries_per_day = many")
    for project in (_PROJECT, _NEIGHBOR):
        _ship(root, 6, fixed_clock.now, project=project)

    with pytest.raises(runaway.RunawayError) as refused:
        _run(root, fixed_clock.now)
    _run(root, fixed_clock.now, _NEIGHBOR)

    assert "runaway_inbox_entries_per_day" in refused.value.message
    assert str(_project(root) / "project.cfg") in refused.value.message
    assert not (_project(root) / "HALT").exists()
    assert (_project(root, _NEIGHBOR) / "HALT").exists()


@pytest.mark.rule("OVW-11")
def test_a_halt_that_appears_while_the_detector_decides_is_not_replaced(root, fixed_clock, monkeypatch):
    halt = _project(root) / "HALT"
    _ship(root, 6, fixed_clock.now)
    compose = runaway._halt_body

    def compose_while_the_operator_halts(*args):
        halt.write_text("stopped by hand\n", encoding="utf-8")
        return compose(*args)

    monkeypatch.setattr(runaway, "_halt_body", compose_while_the_operator_halts)

    result = _run(root, fixed_clock.now)

    assert halt.read_text(encoding="utf-8") == "stopped by hand\n"
    assert result.outcome == "already-halted"
    assert _entries(root) == ()


@pytest.mark.rule("OVW-11")
def test_the_detectors_own_inbox_entry_does_not_count_towards_a_stop(root, fixed_clock):
    _set_overwatch_key(root, "runaway_inbox_entries_per_day = 1")
    _ship(root, 6, fixed_clock.now)
    _run(root, fixed_clock.now)
    assert len(_entries(root)) == 1
    halt = _project(root) / "HALT"
    halt.unlink()
    _add_inbox_entry(root, 1, fixed_clock.now)

    _run(root, fixed_clock.now + _MINUTE)

    assert not halt.exists()
