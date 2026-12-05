"""
test_saved_task_figures.py
==========================
Unit tests for pgai_agent_kanban.metrics.saved_task_figures: which tasks'
own figures a saved roll-up holds, the figures a rebuild carries for tasks
gone from the project, and summing code-graph query blocks.

Every roll-up is a file under tmp_path.
"""

from __future__ import annotations

import json
import pathlib

import pytest

from pgai_agent_kanban.metrics import saved_task_figures as stf


def _write(path: pathlib.Path, data: object) -> pathlib.Path:
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


@pytest.mark.parametrize(
    ("data", "expected"),
    [
        ({"task_ids": ["A", "B"], "task_figures": {"A": {}, "B": {}}}, {"A", "B"}),
        ({"task_ids": ["A", "B"]}, set()),
        ({"tasks": [{"task_id": "A"}, {"no_id": 1}]}, {"A"}),
        ({"tasks": {"total": 3}}, set()),
        (["not", "an", "object"], set()),
    ],
    ids=["day-with-figures", "day-without-figures", "rc-entries", "count-only", "not-an-object"],
)
def test_held_task_ids(data, expected) -> None:
    assert stf.held_task_ids(data) == frozenset(expected)


def test_carried_day_figures_are_those_of_tasks_not_live(tmp_path) -> None:
    rollup = _write(tmp_path / "day.json", {"task_figures": {"B": {"cost_usd": 2.0}, "A": {"cost_usd": 1.0}}})
    assert stf.carried_day_figures(rollup, ["A"]) == {"B": {"cost_usd": 2.0}}
    assert stf.carried_day_figures(tmp_path / "missing.json", []) == {}


def test_carried_rc_entries_keep_their_order_and_saved_unpriced_models(tmp_path) -> None:
    tasks = [{"task_id": "A", "model": "m1"}, {"task_id": "B", "model": "m2"}, {"task_id": "C", "model": "m3"}]
    rollup = _write(tmp_path / "rc.json", {"tasks": tasks, "unpriced_models": ["m2", "m1"]})
    entries, unpriced = stf.carried_rc_entries(rollup, ["A"])
    assert [e["task_id"] for e in entries] == ["B", "C"]
    assert unpriced == {"m2"}


def test_merge_query_counts_sums_each_block() -> None:
    one = {"total": 2, "by_subcommand": {"where": 2, "callers": 0}, "by_agent": {"coder": 2}}
    two = {"total": 1, "by_subcommand": {"where": 0, "callers": 1}, "by_agent": {"cm": 1}}
    assert stf.merge_query_counts([one, None, two]) == {
        "total": 3,
        "by_subcommand": {"where": 2, "callers": 1},
        "by_agent": {"cm": 1, "coder": 2},
    }
    assert stf.merge_query_counts([None]) is None
