"""Tests of ``pgai_agent_kanban/lib/metrics/metrics_pane.py``: the Today block of the metrics pane."""

from __future__ import annotations

import json

import pytest

from pgai_agent_kanban.lib.metrics.metrics_pane import metrics_pane_lines

DAY = "2026-01-15"
NO_ACTIVITY = "(no activity yet today)"


def _day(**changes: object) -> dict:
    """A day roll-up as the metrics aggregator writes it."""
    record = {
        "rcs_shipped": ["v1.1.0", "v1.2.0"],
        "rcs_included": ["v1.1.0", "v1.2.0", "v1.3.0"],
        "wall": {"seconds": 5400, "task_count": 4},
        "tokens": {"total": {"input": 100, "output": 200, "cache_read": 600, "cache_write": 100}},
        "tasks": {"total": 7},
    }
    return record | changes


def _today_block(*projects: dict) -> dict[str, dict[str, str] | str]:
    """What the Today block shows: per project its figures by label, or its one line of text."""
    lines = list(metrics_pane_lines(False, DAY, json.dumps(projects)))
    assert DAY in lines[0]
    end = next(number for number, line in enumerate(lines) if number and line.startswith("==="))
    shown: dict[str, dict[str, str] | str] = {}
    name = ""
    for line in filter(str.strip, lines[1:end]):
        if not line.startswith("    "):
            name = line.strip()
            shown[name] = {}
        elif ":" in line:
            label, _, value = line.partition(":")
            shown[name][label.strip()] = value.strip()
        else:
            shown[name] = line.strip()
    return shown


@pytest.mark.rule("DASH-11")
def test_the_today_block_shows_the_days_figures_of_each_project():
    other = _day(rcs_shipped=[], rcs_included=["v0.1.0"], wall={"seconds": 600, "task_count": 1}, tasks={"total": 1})

    shown = _today_block({"name": "alpha", "day": _day()}, {"name": "beta", "day": other}, {"name": "gamma"})

    assert list(shown) == ["alpha", "beta", "gamma"]
    tokens = shown["alpha"].pop("Tokens")
    assert "1K" in tokens
    assert "60%" in tokens  # 600 of the 1000 tokens were read from the cache
    assert shown["alpha"] == {"RCs shipped": "2", "RCs touched": "3", "Wall time": "1h 30m", "Tasks": "7"}
    assert shown["beta"].pop("Tokens") == tokens
    assert shown["beta"] == {"RCs shipped": "0", "RCs touched": "1", "Wall time": "10m", "Tasks": "1"}
    assert shown["gamma"] == NO_ACTIVITY


@pytest.mark.rule("DASH-11")
def test_a_day_with_no_task_duration_shows_its_wall_time_as_unknown():
    shown = _today_block({"name": "alpha", "day": _day(wall={"seconds": 0, "task_count": 0})})

    assert shown["alpha"]["Wall time"] == "(unknown)"


@pytest.mark.rule("DASH-11")
def test_a_day_that_counts_no_task_shows_no_activity():
    empty = _day(rcs_shipped=[], rcs_included=[], tasks={"total": 0})

    assert _today_block({"name": "alpha", "day": empty}) == {"alpha": NO_ACTIVITY}
