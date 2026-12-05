"""
test_metrics_rollup_freshness.py — Unit tests for pgai_agent_kanban.metrics.rollup_freshness.

Coverage:
  - needs_rebuild: a missing roll-up, one older than its newest input, one
    newer than every input, and one with no inputs; a roll-up that names its
    tasks against a task that moved away, one that was deleted, one that
    moved in, and a newer task elsewhere; one that names no tasks against a
    newer and an older task elsewhere; one that carries only a task count.
    A roll-up a rebuild would shrink is kept as saved: one naming a task
    that no longer exists and holding no figures of that task's own, even
    beside a task that moved away or a newer input, and one naming no tasks
    (or only a count) with no input of its own; kept_reason says why only
    when its inputs changed since it was written. One that holds the purged
    task's own figures (an RC roll-up's tasks entries, a day roll-up's
    task_figures) is rebuilt by the other rules, since the rebuild carries
    them.
  - cost-report.sh --day (real script, subprocess, sandbox root) leaves a
    saved roll-up byte-identical and prints its figures with a NOTE when
    its day has no task left, or one of its two tasks was purged and the
    other re-dated; a task dispatched again on a later day is still counted
    on that later day only, and metrics-report.sh --day keeps a metrics day
    roll-up whose task was purged. A day roll-up that holds its tasks'
    figures, counting X and a since-purged Y, is rebuilt when X moves to a
    later day (X counted on that day only, Y's saved figures kept) and when
    a new task Z lands on its day (Z added).
  - scan_inputs / rc_inputs / stale_days: each task tokens.json read with its
    UTC day, release and task ID; only the days in range whose roll-up is
    stale are named, a day whose every task moved to a later day included.
  - The CLI metrics-report.sh runs prints stale or fresh, and
    metrics-report.sh --day rebuilds a day roll-up a later tokens.json made
    stale, and one still counting a task re-recorded on a later day (real
    script, subprocess, sandbox root).
  - With its own lib/metrics_aggregator.py missing, metrics-report.sh --day
    warns that it cannot auto-aggregate, naming that path, and never runs the
    copy in the project's dev_tree_path checkout.

Every fixture is built under tmp_path; nothing reads the live install.
"""

from __future__ import annotations

import json
import os
import pathlib
import shutil
import subprocess
import sys
import time

import pytest

from pgai_agent_kanban.metrics import rollup_freshness as rf
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env

_TEAM_DIR = pathlib.Path(__file__).resolve().parents[2]
_PROJECT = "demo"
_DAY = "2026-06-02"


def _task(root: pathlib.Path, task_id: str, day: str, input_tokens: int, mtime: float) -> pathlib.Path:
    """A task of v1.0.0 whose tokens.json is timestamped on *day* and modified at *mtime*."""
    task = root / "projects" / _PROJECT / "tasks" / task_id
    (task / "artifacts").mkdir(parents=True)
    (task / "README.md").write_text("# Task\n\n## Role\nCODER\n\n## Release Version\n1.0.0\n", encoding="utf-8")
    tokens = {
        "provider": "claude",
        "agent": "coder",
        "invocations": 1,
        "timestamp": f"{day}T10:00:00Z",
        "total_cost_usd": 1.0,
        "model_usage": {"claude-opus-4-8": {"input_tokens": input_tokens, "output_tokens": 5, "cost_usd": 1.0}},
    }
    path = task / "artifacts" / "tokens.json"
    path.write_text(json.dumps(tokens), encoding="utf-8")
    os.utime(path, (mtime, mtime))
    return path


def _rollup(path: pathlib.Path, mtime: float, payload: dict | None = None) -> pathlib.Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload or {}) + "\n", encoding="utf-8")
    os.utime(path, (mtime, mtime))
    return path


@pytest.mark.parametrize(
    "rollup_mtime, input_mtimes, expected",
    [
        (None, [100.0], True),
        (100.0, [50.0, 150.0], True),
        (200.0, [50.0, 150.0], False),
        (200.0, [], False),
        (None, [], True),
    ],
    ids=["missing", "older-than-newest-input", "newer-than-every-input", "no-inputs", "missing-no-inputs"],
)
def test_needs_rebuild(tmp_path, rollup_mtime, input_mtimes, expected):
    rollup = tmp_path / "rollup.json"
    if rollup_mtime is not None:
        _rollup(rollup, rollup_mtime)
    inputs = [rf.TokensInput(_DAY, "v1.0.0", m) for m in input_mtimes]
    assert rf.needs_rebuild(rollup, inputs) is expected
    assert rf.needs_rebuild(rollup, inputs, inputs) is expected


_MOVED, _DELETED, _ARRIVED = "CODER-20260601-001-moved", "CODER-20260601-002-deleted", "CODER-20260601-003-arrived"


def _input(task_id: str, day: str, mtime: float, version: str = "v1.0.0") -> rf.TokensInput:
    return rf.TokensInput(day, version, mtime, task_id)


@pytest.mark.parametrize(
    "recorded, own, elsewhere, expected",
    [
        ({"task_ids": [_MOVED]}, [], [_input(_MOVED, "2026-06-03", 50.0)], True),
        ({"task_ids": [_DELETED]}, [], [], False),
        ({"task_ids": []}, [_input(_ARRIVED, _DAY, 50.0)], [], True),
        ({"task_ids": [_ARRIVED]}, [_input(_ARRIVED, _DAY, 50.0)], [_input(_MOVED, "2026-06-03", 500.0)], False),
        ({"tasks": [{"task_id": _MOVED}]}, [], [_input(_MOVED, _DAY, 50.0, "v2.0.0")], True),
        ({}, [_input(_ARRIVED, _DAY, 50.0)], [_input(_MOVED, "2026-06-03", 500.0)], True),
        ({}, [_input(_ARRIVED, _DAY, 50.0)], [_input(_MOVED, "2026-06-03", 50.0)], False),
        ({}, [], [_input(_MOVED, "2026-06-03", 500.0)], False),
        ({"tasks": {"total": 1}}, [_input(_ARRIVED, _DAY, 50.0)], [_input(_MOVED, "2026-06-03", 500.0)], False),
        ({"tasks": {"total": 2}}, [_input(_ARRIVED, _DAY, 50.0)], [_input(_MOVED, "2026-06-03", 500.0)], True),
        ({"tasks": {"total": 2}}, [_input(_ARRIVED, _DAY, 50.0)], [_input(_MOVED, "2026-06-03", 50.0)], False),
        ({"tasks": {"total": 2}}, [], [_input(_MOVED, "2026-06-03", 500.0)], False),
        ({"task_ids": [_MOVED, _DELETED]}, [], [_input(_MOVED, "2026-06-03", 500.0)], False),
        ({"task_ids": [_DELETED, _ARRIVED]}, [_input(_ARRIVED, _DAY, 500.0)], [], False),
        ({"tasks": [{"task_id": _DELETED}]}, [_input(_ARRIVED, _DAY, 500.0)], [], True),
        (
            {"task_ids": [_MOVED, _DELETED], "task_figures": {_MOVED: {}, _DELETED: {}}},
            [],
            [_input(_MOVED, "2026-06-03", 500.0)],
            True,
        ),
        (
            {"task_ids": [_DELETED, _MOVED], "task_figures": {_DELETED: {}, _MOVED: {}}},
            [_input(_MOVED, _DAY, 50.0), _input(_ARRIVED, _DAY, 50.0)],
            [],
            True,
        ),
        ({"task_ids": [_DELETED], "task_figures": {_DELETED: {}}}, [], [], False),
    ],
    ids=[
        "names-a-task-that-moved-away",
        "names-a-task-that-no-longer-exists",
        "misses-a-task-that-moved-in",
        "names-its-tasks-and-a-newer-task-is-elsewhere",
        "rc-names-a-task-now-of-another-release",
        "names-none-and-a-newer-task-is-elsewhere",
        "names-none-and-every-task-elsewhere-is-older",
        "names-none-with-no-input-is-kept",
        "count-matches",
        "count-differs-and-a-newer-task-is-elsewhere",
        "count-differs-and-nothing-newer-is-elsewhere",
        "count-with-no-input-is-kept",
        "names-a-purged-task-beside-one-that-moved-away-is-kept",
        "names-a-purged-task-beside-a-newer-input-is-kept",
        "rc-holds-a-purged-tasks-figures-and-is-rebuilt",
        "holds-a-purged-tasks-figures-beside-one-that-moved-away-is-rebuilt",
        "holds-a-purged-tasks-figures-and-a-new-task-arrived-is-rebuilt",
        "holds-only-a-purged-tasks-figures-and-nothing-changed-is-kept",
    ],
)
def test_needs_rebuild_compares_the_tasks_a_roll_up_counted(tmp_path, recorded, own, elsewhere, expected):
    rollup = _rollup(tmp_path / "rollup.json", 100.0, recorded)
    assert rf.needs_rebuild(rollup, own, [*own, *elsewhere]) is expected


@pytest.mark.parametrize(
    "recorded, own, elsewhere, expected",
    [
        ({"task_ids": [_MOVED, _DELETED]}, [], [_input(_MOVED, "2026-06-03", 500.0)], "1 of the 2 task(s)"),
        ({}, [], [_input(_MOVED, "2026-06-03", 500.0)], "names no tasks"),
        ({"tasks": {"total": 3}}, [], [_input(_MOVED, "2026-06-03", 500.0)], "names no tasks"),
        ({"task_ids": [_DELETED]}, [], [], None),
        ({}, [], [_input(_MOVED, "2026-06-03", 50.0)], None),
        ({"task_ids": [_MOVED]}, [], [_input(_MOVED, "2026-06-03", 500.0)], None),
        ({}, [_input(_ARRIVED, _DAY, 500.0)], [], None),
    ],
    ids=[
        "a-task-is-gone",
        "names-none-no-input",
        "count-no-input",
        "a-task-is-gone-and-nothing-changed",
        "names-none-and-nothing-newer",
        "every-task-still-exists",
        "names-none-has-input",
    ],
)
def test_kept_reason_says_why_a_roll_up_is_read_as_saved(tmp_path, recorded, own, elsewhere, expected):
    rollup = _rollup(tmp_path / "rollup.json", 100.0, recorded)
    reason = rf.kept_reason(rollup, own, [*own, *elsewhere])
    assert reason is None if expected is None else expected in reason
    assert rf.kept_reason(tmp_path / "missing.json", own, [*own, *elsewhere]) is None


def test_stale_days_names_the_days_in_range_whose_roll_up_is_stale(tmp_path):
    root = tmp_path / "kanban"
    tasks = root / "projects" / _PROJECT / "tasks"
    _task(root, "CODER-20260601-001-a", "2026-06-01", 10, 1000.0)
    _task(root, "CODER-20260602-002-b", "2026-06-02", 10, 3000.0)
    _task(root, "CODER-20260603-003-c", "2026-06-03", 10, 1000.0)
    _task(root, "CODER-20260701-004-d", "2026-07-01", 10, 1000.0)
    _task(root, "CODER-20260604-005-e", "2026-06-05", 10, 1500.0)
    daily = root / "projects" / _PROJECT / "usage" / "daily"
    _rollup(daily / "2026-06-01.json", 2000.0, {"task_ids": ["CODER-20260601-001-a"]})
    _rollup(daily / "2026-06-02.json", 2000.0, {"task_ids": ["CODER-20260602-002-b"]})
    # Every task day 4 counted was re-recorded on day 5; day 5 has no roll-up yet.
    _rollup(daily / "2026-06-04.json", 2000.0, {"task_ids": ["CODER-20260604-005-e"]})
    _rollup(daily / "2026-06-06.json", 2000.0, {"task_ids": []})
    # Day 7 counted a task since purged; day 8 predates task_ids and has no task left.
    _rollup(daily / "2026-06-07.json", 2000.0, {"task_ids": ["CODER-20260607-006-purged"]})
    _rollup(daily / "2026-06-08.json", 2000.0, {"totals": {"cost_usd": 12.34}})

    inputs = rf.scan_inputs(tasks)

    assert sorted((i.day, i.rc_version, i.task_id) for i in inputs) == [
        ("2026-06-01", "v1.0.0", "CODER-20260601-001-a"),
        ("2026-06-02", "v1.0.0", "CODER-20260602-002-b"),
        ("2026-06-03", "v1.0.0", "CODER-20260603-003-c"),
        ("2026-06-05", "v1.0.0", "CODER-20260604-005-e"),
        ("2026-07-01", "v1.0.0", "CODER-20260701-004-d"),
    ]
    assert len(rf.rc_inputs(inputs, "1.0.0")) == 5 and rf.rc_inputs(inputs, "v2.0.0") == []
    assert rf.stale_days(daily, inputs, "2026-06-01", "2026-06-30") == [
        "2026-06-02",
        "2026-06-03",
        "2026-06-04",
        "2026-06-05",
    ]


def _env(tmp_path: pathlib.Path, root: pathlib.Path) -> dict[str, str]:
    (root / "tmp").mkdir(exist_ok=True)
    return build_scrubbed_env(
        home_dir=tmp_path / "home",
        extra_path_dirs=[pathlib.Path(sys.executable).parent],
        extra_env={
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(root),
            "KANBAN_ROOT": str(root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(root / "tmp"),
        },
    )


def _run(tmp_path: pathlib.Path, root: pathlib.Path, *command: str) -> subprocess.CompletedProcess:
    cwd = tmp_path / "cwd"
    cwd.mkdir(exist_ok=True)
    return subprocess.run(
        list(command), capture_output=True, text=True, env=_env(tmp_path, root), cwd=str(cwd), timeout=120
    )


def test_the_cli_prints_stale_or_fresh(tmp_path):
    root = tmp_path / "kanban"
    _task(root, "CODER-20260602-001-a", _DAY, 10, 1000.0)
    rollup = root / "projects" / _PROJECT / "metrics" / "day" / f"{_DAY}.json"
    tasks = str(root / "projects" / _PROJECT / "tasks")
    module = str(_TEAM_DIR / "pgai_agent_kanban" / "metrics" / "rollup_freshness.py")

    for mtime, expected in ((500.0, "stale"), (2000.0, "fresh")):
        _rollup(rollup, mtime)
        result = _run(tmp_path, root, sys.executable, module, "day", "--tasks-dir", tasks, "--day", _DAY, str(rollup))
        assert (result.returncode, result.stdout) == (0, f"{expected}\n"), result.stderr


def test_metrics_report_day_rebuilds_a_roll_up_a_later_tokens_json_made_stale(tmp_path):
    root = tmp_path / "kanban"
    now = time.time()
    _task(root, "CODER-20260602-001-a", _DAY, 100, now - 2000)
    report = [str(_TEAM_DIR / "scripts" / "metrics-report.sh"), "--project", _PROJECT, "--kanban-root", str(root)]

    first = _run(tmp_path, root, *report, "--day", _DAY)
    assert first.returncode == 0, first.stderr
    assert json.loads(first.stdout)["tokens"]["total"]["input"] == 100
    rollup = root / "projects" / _PROJECT / "metrics" / "day" / f"{_DAY}.json"
    os.utime(rollup, (now - 1000, now - 1000))
    _task(root, "CODER-20260602-002-b", _DAY, 50, now)

    second = _run(tmp_path, root, *report, "--day", _DAY)

    assert second.returncode == 0, second.stderr
    assert "out of date with the tokens.json files it counts" in second.stderr
    assert json.loads(second.stdout)["tokens"]["total"]["input"] == 150


def test_metrics_report_day_rebuilds_a_roll_up_that_counts_a_task_re_recorded_on_a_later_day(tmp_path):
    root = tmp_path / "kanban"
    now = time.time()
    moved = _task(root, "CODER-20260602-001-a", _DAY, 100, now - 3000)
    _task(root, "CODER-20260602-002-b", _DAY, 50, now - 3000)
    report = [str(_TEAM_DIR / "scripts" / "metrics-report.sh"), "--project", _PROJECT, "--kanban-root", str(root)]

    first = _run(tmp_path, root, *report, "--day", _DAY)
    assert first.returncode == 0, first.stderr
    assert json.loads(first.stdout)["tasks"]["total"] == 2
    rollup = root / "projects" / _PROJECT / "metrics" / "day" / f"{_DAY}.json"
    os.utime(rollup, (now - 2000, now - 2000))
    tokens = json.loads(moved.read_text(encoding="utf-8"))
    tokens["timestamp"] = "2026-06-03T09:00:00Z"
    moved.write_text(json.dumps(tokens), encoding="utf-8")

    second = _run(tmp_path, root, *report, "--day", _DAY)

    assert second.returncode == 0, second.stderr
    rebuilt = json.loads(second.stdout)
    assert (rebuilt["tasks"]["total"], rebuilt["tokens"]["total"]["input"]) == (1, 50)


def _saved_day_rollup(path: pathlib.Path, cost: float, mtime: float, task_ids: list[str] | None) -> bytes:
    """Write a saved usage/daily roll-up of *cost* over three invocations; return its bytes."""
    payload: dict = {"date": path.stem, "project": _PROJECT, "rcs_shipped": ["v1.0.0"]}
    if task_ids is not None:
        payload["task_ids"] = task_ids
    payload["totals"] = {"input_tokens": 300, "output_tokens": 30, "cost_usd": cost, "invocations": 3}
    payload["by_agent"] = {"coder": {"input": 300, "output": 30, "cost_usd": cost, "invocations": 3}}
    payload["by_model"] = {"claude-opus-4-8": {"input": 300, "output": 30, "cost_usd": cost, "invocations": 3}}
    _rollup(path, mtime, payload)
    return path.read_bytes()


def _cost_report_day(tmp_path: pathlib.Path, root: pathlib.Path, day: str) -> subprocess.CompletedProcess:
    script = str(_TEAM_DIR / "scripts" / "cost-report.sh")
    return _run(tmp_path, root, script, "--project", _PROJECT, "--kanban-root", str(root), "--day", day)


def test_cost_report_day_reads_a_saved_roll_up_with_no_task_left_as_saved(tmp_path):
    root = tmp_path / "kanban"
    now = time.time()
    _task(root, "CODER-20260605-001-later", "2026-06-05", 10, now)
    rollup = root / "projects" / _PROJECT / "usage" / "daily" / "2026-06-01.json"
    before = _saved_day_rollup(rollup, 12.34, now - 5000, None)

    result = _cost_report_day(tmp_path, root, "2026-06-01")

    assert result.returncode == 0, result.stderr
    assert rollup.read_bytes() == before
    assert "$12.34" in result.stdout and "no data" not in result.stdout
    assert f"NOTE: figures read from the saved roll-up {rollup}" in result.stderr


def test_cost_report_day_keeps_a_roll_up_with_a_purged_task_whose_figures_it_does_not_hold(tmp_path):
    root = tmp_path / "kanban"
    now = time.time()
    purged, redated = "CODER-20260602-001-purged", "CODER-20260602-002-redated"
    _task(root, redated, "2026-06-04", 10, now)
    rollup = root / "projects" / _PROJECT / "usage" / "daily" / f"{_DAY}.json"
    before = _saved_day_rollup(rollup, 9.0, now - 5000, [purged, redated])

    result = _cost_report_day(tmp_path, root, _DAY)

    assert result.returncode == 0, result.stderr
    assert rollup.read_bytes() == before
    assert "$9.00" in result.stdout
    assert "1 of the 2 task(s) it counts no longer exist and it holds no figures of their own" in result.stderr


def test_cost_report_day_counts_a_task_dispatched_again_on_its_later_day_only(tmp_path):
    root = tmp_path / "kanban"
    now = time.time()
    task_id = "CODER-20260602-001-again"
    _task(root, task_id, "2026-06-04", 10, now)
    rollup = root / "projects" / _PROJECT / "usage" / "daily" / f"{_DAY}.json"
    _saved_day_rollup(rollup, 1.0, now - 5000, [task_id])

    earlier = _cost_report_day(tmp_path, root, _DAY)
    later = _cost_report_day(tmp_path, root, "2026-06-04")

    assert earlier.returncode == later.returncode == 0, earlier.stderr + later.stderr
    assert json.loads(rollup.read_text(encoding="utf-8"))["task_ids"] == []
    assert "no data" in earlier.stdout and "NOTE:" not in earlier.stderr
    assert "$1.00" in later.stdout


def _day_rollup_json(root: pathlib.Path, day: str) -> dict:
    return json.loads((root / "projects" / _PROJECT / "usage" / "daily" / f"{day}.json").read_text(encoding="utf-8"))


def _built_day_with_x_and_y(tmp_path: pathlib.Path) -> tuple[pathlib.Path, pathlib.Path, pathlib.Path, float]:
    """A root whose day roll-up was built by cost-report.sh over X (10 input) and Y (20 input), then Y purged."""
    root = tmp_path / "kanban"
    now = time.time()
    x = _task(root, "CODER-20260602-001-x", _DAY, 10, now - 5000)
    y = _task(root, "CODER-20260602-002-y", _DAY, 20, now - 5000)
    built = _cost_report_day(tmp_path, root, _DAY)
    assert built.returncode == 0, built.stderr
    assert _day_rollup_json(root, _DAY)["totals"]["input_tokens"] == 30
    rollup = root / "projects" / _PROJECT / "usage" / "daily" / f"{_DAY}.json"
    os.utime(rollup, (now - 4000, now - 4000))
    shutil.rmtree(y.parent.parent)
    return root, x, rollup, now


def test_cost_report_day_moves_a_redated_task_and_keeps_a_purged_tasks_saved_figures(tmp_path):
    root, x, rollup, now = _built_day_with_x_and_y(tmp_path)
    tokens = json.loads(x.read_text(encoding="utf-8"))
    tokens["timestamp"] = "2026-06-04T09:00:00Z"
    x.write_text(json.dumps(tokens), encoding="utf-8")
    os.utime(x, (now, now))

    earlier = _cost_report_day(tmp_path, root, _DAY)
    later = _cost_report_day(tmp_path, root, "2026-06-04")

    assert earlier.returncode == later.returncode == 0, earlier.stderr + later.stderr
    rebuilt = _day_rollup_json(root, _DAY)
    assert rebuilt["task_ids"] == ["CODER-20260602-002-y"]
    assert (rebuilt["totals"]["input_tokens"], rebuilt["totals"]["cost_usd"]) == (20, 1.0)
    assert rebuilt["task_figures"]["CODER-20260602-002-y"]["input"] == 20
    assert "NOTE:" not in earlier.stderr
    assert _day_rollup_json(root, "2026-06-04")["task_ids"] == ["CODER-20260602-001-x"]


def test_cost_report_day_adds_a_new_task_beside_a_purged_tasks_saved_figures(tmp_path):
    root, _x, rollup, now = _built_day_with_x_and_y(tmp_path)
    _task(root, "CODER-20260602-003-z", _DAY, 40, now)

    result = _cost_report_day(tmp_path, root, _DAY)

    assert result.returncode == 0, result.stderr
    rebuilt = _day_rollup_json(root, _DAY)
    assert rebuilt["task_ids"] == ["CODER-20260602-001-x", "CODER-20260602-002-y", "CODER-20260602-003-z"]
    assert (rebuilt["totals"]["input_tokens"], rebuilt["totals"]["cost_usd"]) == (70, 3.0)
    assert rebuilt["by_agent"]["coder"]["invocations"] == 3
    assert "$3.00" in result.stdout


def test_cost_report_day_leaves_a_roll_up_whose_every_task_was_purged_byte_identical(tmp_path):
    root, x, rollup, _now = _built_day_with_x_and_y(tmp_path)
    shutil.rmtree(x.parent.parent)
    before = rollup.read_bytes()

    result = _cost_report_day(tmp_path, root, _DAY)

    assert result.returncode == 0, result.stderr
    assert rollup.read_bytes() == before
    assert "$2.00" in result.stdout


def test_metrics_report_day_keeps_a_roll_up_whose_task_was_purged(tmp_path):
    root = tmp_path / "kanban"
    now = time.time()
    purged = _task(root, "CODER-20260602-001-a", _DAY, 100, now - 3000)
    report = [str(_TEAM_DIR / "scripts" / "metrics-report.sh"), "--project", _PROJECT, "--kanban-root", str(root)]
    first = _run(tmp_path, root, *report, "--day", _DAY)
    assert first.returncode == 0, first.stderr
    rollup = root / "projects" / _PROJECT / "metrics" / "day" / f"{_DAY}.json"
    os.utime(rollup, (now - 2000, now - 2000))
    before = rollup.read_bytes()
    shutil.rmtree(purged.parent.parent)
    _task(root, "CODER-20260605-002-later", "2026-06-05", 50, now)

    second = _run(tmp_path, root, *report, "--day", _DAY)

    assert second.returncode == 0, second.stderr
    assert rollup.read_bytes() == before
    assert (json.loads(second.stdout)["tasks"]["total"], json.loads(second.stdout)["tokens"]["total"]["input"]) == (
        1,
        100,
    )


def _install_without_aggregator(tmp_path: pathlib.Path) -> pathlib.Path:
    """An install root whose scripts/lib holds every lib file but metrics_aggregator.py."""
    install = tmp_path / "install"
    lib = install / "scripts" / "lib"
    lib.mkdir(parents=True)
    for entry in (_TEAM_DIR / "scripts" / "lib").iterdir():
        if entry.name != "metrics_aggregator.py":
            (lib / entry.name).symlink_to(entry)
    for shared in ("pgai_agent_kanban", "config"):
        (install / shared).symlink_to(_TEAM_DIR / shared)
    script = install / "scripts" / "metrics-report.sh"
    script.write_bytes((_TEAM_DIR / "scripts" / "metrics-report.sh").read_bytes())
    script.chmod(0o755)
    return install


def test_metrics_report_day_without_its_own_aggregator_warns_and_runs_no_checkout_copy(tmp_path):
    root = tmp_path / "kanban"
    _task(root, "CODER-20260602-001-a", _DAY, 100, time.time())
    checkout = tmp_path / "checkout"
    marker = tmp_path / "checkout-aggregator-ran"
    checkout_aggregator = checkout / "team" / "scripts" / "lib" / "metrics_aggregator.py"
    checkout_aggregator.parent.mkdir(parents=True)
    checkout_aggregator.write_text(f"import pathlib\npathlib.Path({str(marker)!r}).write_text('ran')\n", encoding="utf-8")
    (root / "projects" / _PROJECT / "project.cfg").write_text(
        f"[project]\ndev_tree_path = {checkout}\n", encoding="utf-8"
    )
    install = _install_without_aggregator(tmp_path)
    own_aggregator = install / "scripts" / "lib" / "metrics_aggregator.py"

    result = _run(
        tmp_path,
        root,
        str(install / "scripts" / "metrics-report.sh"),
        "--project",
        _PROJECT,
        "--kanban-root",
        str(root),
        "--day",
        _DAY,
    )

    assert not marker.exists(), "the checkout's metrics_aggregator.py ran"
    assert result.returncode == 2, result.stderr
    assert f"WARNING: {own_aggregator} not found; cannot auto-aggregate." in result.stderr
    assert str(checkout) not in result.stderr
