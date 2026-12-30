"""Tests of ``scripts/dashboard/metrics.sh``: the metrics pane."""

from __future__ import annotations

import pathlib
import re
import shutil

import pytest

from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.fixtures.tokens_json_shapes import flat_call, write_dispatch_shape
from tests.unit.shell_harness import run_bash

NO_ACTIVITY = "(no activity yet today)"


def _add_task(project: pathlib.Path, number: int, ended: str) -> None:
    """Add a task of *project* that ended at the UTC time *ended*."""
    task = project / f"tasks/CODER-20260115-{number:03d}-example"
    write_dispatch_shape(task / "artifacts/tokens.json", [flat_call()], now=ended)
    (task / "README.md").write_text(f"# {task.name}\n\n## Role\nCODER\n", encoding="utf-8")


def _today(root: pathlib.Path, now: str, time_zone: str = "UTC") -> tuple[str, dict[str, list[str]]]:
    """The Today block at *now*: the day it names, and the lines under each project."""
    env = build_scrubbed_env(
        home_dir=root.parent,
        extra_env={
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(root.parent / "temp"),
            "TZ": time_zone,
        },
    )
    done = run_bash(root.parent, f"bash scripts/dashboard/metrics.sh --no-color --now {now}", base_env=env)
    assert done.returncode == 0, done.stderr
    heading, *lines = done.stdout[done.stdout.index("Today") :].splitlines()
    blocks: dict[str, list[str]] = {}
    name = ""
    for line in lines:
        if line.startswith("==="):
            break
        if line.startswith("    "):
            blocks[name].append(line.strip())
        elif line.strip():
            name = line.strip()
            assert name not in blocks
            blocks[name] = []
    return re.findall(r"\d{4}-\d\d-\d\d", heading)[0], blocks


@pytest.mark.rule("DASH-11")
@pytest.mark.parametrize(
    ("time_zone", "now", "day", "tasks"),
    [
        pytest.param("EST5", "2026-01-15T22:00:00-05:00", "2026-01-16", 2, id="local-day-behind"),
        pytest.param("JST-9", "2026-01-16T08:00:00+09:00", "2026-01-15", 1, id="local-day-ahead"),
    ],
)
def test_today_is_the_utc_day_whatever_the_local_time_zone(
    two_project_root: pathlib.Path, time_zone: str, now: str, day: str, tasks: int
):
    for number, ended in enumerate(("2026-01-15T20:00:00Z", "2026-01-16T01:00:00Z", "2026-01-16T02:00:00Z"), start=1):
        _add_task(two_project_root / "projects/project-a", number, ended)

    shown, blocks = _today(two_project_root, now, time_zone)

    assert shown == day
    assert [line.split()[-1] for line in blocks["project-a"] if line.startswith("Tasks")] == [str(tasks)]


@pytest.mark.rule("DASH-11")
def test_each_registered_project_has_one_block_and_an_unlisted_folder_has_none(two_project_root: pathlib.Path):
    _add_task(two_project_root / "projects/project-a", 1, "2026-01-15T11:00:00Z")
    shutil.copytree(two_project_root / "projects/project-a", two_project_root / "projects/unlisted")

    _day, blocks = _today(two_project_root, "2026-01-15T12:00:00Z")

    assert sorted(blocks) == ["project-a", "project-b"]
    assert NO_ACTIVITY not in blocks["project-a"]
    assert blocks["project-b"] == [NO_ACTIVITY]
