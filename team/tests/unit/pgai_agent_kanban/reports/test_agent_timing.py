"""Tests of pgai_agent_kanban/reports/agent_timing.py: the average wake time per role and project."""

from __future__ import annotations

import pathlib
from collections.abc import Callable, Mapping

import pytest

from pgai_agent_kanban.reports import agent_timing
from tests.fixtures.fixed_clock import FixedClock

pytestmark = pytest.mark.rule("TOK-10")

#: One table row: role and project, then average seconds, wakes and total seconds.
Rows = dict[tuple[str, str], tuple[float, int, int]]


def wake_line(stamp: str, role: str, project: str, seconds: int) -> str:
    """The line a wake batch writes when it is done with a project."""
    return (
        f"[{stamp}] wake({role}): project {project}: done: completed=1 "
        f'project_elapsed={seconds}s batch_elapsed={seconds + 5}s reason="no more work"\n'
    )


def table_rows(text: str) -> Rows:
    """The data rows of the printed table; an empty dict when it has none."""
    cells = [[cell.strip() for cell in line.strip("|").split("|")] for line in text.splitlines() if line[:1] == "|"]
    return {(row[0], row[1]): (float(row[2]), int(row[3]), int(row[4])) for row in cells[1:]}


@pytest.fixture
def report(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    fixed_clock: FixedClock,
) -> Callable[..., Rows]:
    """Run the report at the fixed instant over a root whose logs/ holds the given files."""
    root = tmp_path / "root"
    (root / "logs" / "agents").mkdir(parents=True)
    monkeypatch.setenv("PGAI_AGENT_KANBAN_ROOT_PATH", str(root))
    monkeypatch.setenv("KANBAN_ROOT", str(root))
    fixed_clock.freeze(agent_timing)

    def run(logs: Mapping[str, str], *arguments: str) -> Rows:
        for name, text in logs.items():
            (root / "logs" / name).write_text(text, encoding="utf-8")
        monkeypatch.setattr("sys.argv", ["agent_timing", *arguments])
        agent_timing.main()
        return table_rows(capsys.readouterr().out)

    return run


@pytest.mark.parametrize(
    ("arguments", "coder_on_a"),
    [
        pytest.param([], (150.0, 2, 300), id="seven days by default"),
        pytest.param(["--days", "10"], (400.0, 3, 1200), id="ten days"),
    ],
)
def test_wake_time_is_averaged_per_role_and_project_over_the_last_days(
    report: Callable[..., Rows], arguments: list[str], coder_on_a: tuple[float, int, int]
) -> None:
    logs = {
        "agents/coder-batch-1.log": wake_line("2026-01-15T10:00:00+00:00", "coder", "project-a", 100)
        + wake_line("2026-01-15T10:05:00+00:00", "coder", "project-b", 30),
        "agents/coder-batch-2.log": wake_line("2026-01-10T10:00:00+00:00", "coder", "project-a", 200),
        "agents/coder-batch-3.log": wake_line("2026-01-07T10:00:00+00:00", "coder", "project-a", 900),
        "agents/coder-batch-4.log": wake_line("2026-01-01T10:00:00+00:00", "coder", "project-a", 5000),
        "agents/tester-batch-1.log": wake_line("2026-01-14T10:00:00+00:00", "tester", "project-a", 60),
    }

    assert report(logs, *arguments) == {
        ("coder", "project-a"): coder_on_a,
        ("coder", "project-b"): (30.0, 1, 30),
        ("tester", "project-a"): (60.0, 1, 60),
    }


HALTED = "[2026-01-15T11:00:00+00:00] wake(coder): project project-a: per-project HALT present, skipping\n"
FIRING = '[2026-01-15T11:00:00+00:00] wake-batch(coder): done: completed=0 reason="HALT present at /kanban/HALT"\n'


@pytest.mark.parametrize(
    "without_a_wake",
    [
        pytest.param({"cron-coder.log": FIRING * 3}, id="minutes with no batch log"),
        pytest.param({"agents/coder-batch-2.log": HALTED}, id="a log with no elapsed lines"),
    ],
)
def test_a_minute_without_a_timed_wake_adds_nothing_to_the_average(
    report: Callable[..., Rows], without_a_wake: dict[str, str]
) -> None:
    assert report(without_a_wake) == {}

    timed = {"agents/coder-batch-1.log": wake_line("2026-01-15T10:00:00+00:00", "coder", "project-a", 100)}

    assert report(timed) == {("coder", "project-a"): (100.0, 1, 100)}


def test_a_wake_line_whose_timestamp_has_no_offset_is_counted_in_its_days(report: Callable[..., Rows]) -> None:
    log = (
        wake_line("2026-01-05T10:00:00", "coder", "project-a", 900)
        + wake_line("2026-01-14T10:00:00", "coder", "project-a", 100)
        + wake_line("2026-01-14T11:00:00+00:00", "coder", "project-a", 200)
    )

    assert report({"agents/coder-batch-1.log": log}) == {("coder", "project-a"): (150.0, 2, 300)}
