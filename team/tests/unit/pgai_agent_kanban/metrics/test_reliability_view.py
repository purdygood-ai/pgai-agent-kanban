"""Tests of the streak lines the rc-metrics pane and the reliability report print."""

from __future__ import annotations

import pathlib
import re

import pytest

from pgai_agent_kanban.metrics import reliability_view
from pgai_agent_kanban.metrics.blocked_ledger import append_block_end, append_block_start
from pgai_agent_kanban.metrics.reliability import write_reliability
from tests.fixtures.fixed_clock import FixedClock

PROJECT = "alpha"
LAST_REFRESH = "2026-01-14T00:00:00+00:00"


def _block(root: pathlib.Path, start: str, end: str, *, cleared_by: str, cause: str = "chain") -> None:
    ledger = str(root / "projects" / PROJECT / "metrics/blocked-intervals.jsonl")
    append_block_start(ledger, "v0.1.0", "halt:project", start, cause=cause)
    append_block_end(ledger, "v0.1.0", "halt:project", end, block_class=cleared_by)


def _rendered_hours(
    surface: str, root: pathlib.Path, streak_file: str, capsys: pytest.CaptureFixture[str]
) -> dict[str, int]:
    """The hours of each streak line, as the pane's section or the report's text prints them now."""
    capsys.readouterr()
    if surface == "pane":
        text = "\n".join(
            reliability_view.reliability_section_lines([{"name": PROJECT, "reliability_file": streak_file}])
        )
    else:
        assert reliability_view.main(["text", "--kanban-root", str(root), PROJECT]) == 0
        text = capsys.readouterr().out
    return {name: int(hours) for name, hours in re.findall(r"^\s*(Hands-off|Clean):.*?/\s*(\d+)h\b", text, re.M)}


@pytest.mark.rule("BLOCK-14")
@pytest.mark.parametrize("surface", ["pane", "report"])
def test_streak_hours_run_to_the_time_of_rendering_not_to_the_last_refresh(
    tmp_path: pathlib.Path, fixed_clock: FixedClock, capsys: pytest.CaptureFixture[str], surface: str
) -> None:
    (tmp_path / "projects" / PROJECT / "metrics").mkdir(parents=True)
    _block(tmp_path, "2026-01-09T00:00:00+00:00", "2026-01-10T00:00:00+00:00", cleared_by="human")
    _block(tmp_path, "2026-01-12T00:00:00+00:00", "2026-01-13T00:00:00+00:00", cleared_by="any")
    streak_file = write_reliability(PROJECT, kanban_root=tmp_path, now=LAST_REFRESH)

    fixed_clock.freeze(reliability_view)

    # From the 10th and from the 13th to the clock's noon of the 15th.
    hours = _rendered_hours(surface, tmp_path, streak_file, capsys)
    assert hours == {"Hands-off": 5 * 24 + 12, "Clean": 2 * 24 + 12}


@pytest.mark.rule("BLOCK-14")
@pytest.mark.parametrize("surface", ["pane", "report"])
def test_a_streak_with_no_block_ages_from_the_first_ledger_record_to_the_time_of_rendering(
    tmp_path: pathlib.Path, fixed_clock: FixedClock, capsys: pytest.CaptureFixture[str], surface: str
) -> None:
    (tmp_path / "projects" / PROJECT / "metrics").mkdir(parents=True)
    _block(tmp_path, "2026-01-09T00:00:00+00:00", "2026-01-10T00:00:00+00:00", cleared_by="human", cause="operator")
    streak_file = write_reliability(PROJECT, kanban_root=tmp_path, now=LAST_REFRESH)

    fixed_clock.freeze(reliability_view)

    hours = _rendered_hours(surface, tmp_path, streak_file, capsys)
    assert hours == {"Hands-off": 6 * 24 + 12, "Clean": 6 * 24 + 12}
