"""Tests of team/scripts/lib/metrics_rollup_refresh.sh."""

from __future__ import annotations

import dataclasses
import json
import pathlib
import shutil
import sys

import pytest

from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.fixtures.tokens_json_shapes import per_model_call, write_dispatch_shape
from tests.unit.shell_harness import run_bash

PROJECT = "demo"
RC = "v1.2.3"
OPEN_RC = "v1.3.0"
CODER, WRITER, TESTER = "CODER-20260517-001-a", "WRITER-20260517-002-b", "TESTER-20260517-003-late"
HISTORY = "rc,project\nv1.2.3,demo\n"


@dataclasses.dataclass
class Refreshed:
    """A project after a late task of a closed release, and one of an open release, wrote their usage."""

    project_dir: pathlib.Path
    #: Each roll-up as saved at the close, and as a reader that opened it then reads it afterwards.
    saved: dict[str, str]
    held_open: dict[str, str]

    def rollup(self, kind: str) -> dict:
        """The ``metrics`` or ``usage`` roll-up of the closed release now on disk."""
        return json.loads(rollup_paths(self.project_dir)[kind].read_text(encoding="utf-8"))


def rollup_paths(project_dir: pathlib.Path) -> dict[str, pathlib.Path]:
    """The two roll-ups of the closed release."""
    return {
        "metrics": project_dir / "metrics" / "rc" / f"{RC}.json",
        "usage": project_dir / "usage" / "rc" / f"{RC}-tokens.json",
    }


def add_task(project_dir: pathlib.Path, task_id: str, rc: str, input_tokens: int) -> pathlib.Path:
    """Add a task of *rc* that has written its tokens.json; return its folder."""
    task_dir = project_dir / "tasks" / task_id
    role = task_id.split("-")[0]
    call = per_model_call("claude-sonnet-5-5", 0.25, input_tokens)
    write_dispatch_shape(task_dir / "artifacts" / "tokens.json", [call], agent=role.lower(), rc_version=rc)
    readme = f"# Task\n\n## Role\n{role}\n\n## Release Version\n{rc}\n"
    (task_dir / "README.md").write_text(readme, encoding="utf-8")
    return task_dir


@pytest.fixture(scope="module")
def refreshed(tmp_path_factory: pytest.TempPathFactory) -> Refreshed:
    """Close a release with two tasks, purge one, then let a late task of it and one of an open release finish."""
    work = tmp_path_factory.mktemp("rollup-refresh")
    root = work / "root"
    project_dir = root / "projects" / PROJECT
    extra = {"PGAI_AGENT_KANBAN_ROOT_PATH": str(root), "PGAI_AGENT_KANBAN_TEMP_DIR": str(work / "temp")}
    env = build_scrubbed_env(home_dir=work, extra_env=extra)
    add_task(project_dir, CODER, RC, 10)
    purged = add_task(project_dir, WRITER, RC, 200)
    scope = f"--project {PROJECT} --rc {RC} --kanban-root '{root}'"
    build = f"python3 pm-agent/aggregate_tokens.py {scope} && python3 scripts/lib/metrics_aggregator.py {scope}"
    closed = run_bash(work, build, base_env=env)
    assert closed.returncode == 0, closed.stderr
    (project_dir / "metrics" / "history.csv").write_text(HISTORY, encoding="utf-8")
    paths = rollup_paths(project_dir)
    saved = {kind: path.read_text(encoding="utf-8") for kind, path in paths.items()}

    shutil.rmtree(purged)
    late = add_task(project_dir, TESTER, RC, 3000)
    unclosed = add_task(project_dir, "CODER-20260518-001-c", OPEN_RC, 1)
    with paths["metrics"].open(encoding="utf-8") as metrics, paths["usage"].open(encoding="utf-8") as usage:
        calls = " && ".join(f"metrics_rollup_refresh_for_task '{task}' '{root}' {PROJECT}" for task in (late, unclosed))
        script = f"set -euo pipefail; source scripts/lib/metrics_rollup_refresh.sh; {calls}"
        result = run_bash(work, script, base_env=env)
        held_open = {"metrics": metrics.read(), "usage": usage.read()}
    assert result.returncode == 0, result.stderr
    return Refreshed(project_dir, saved, held_open)


@pytest.mark.rule("TOK-07")
def test_a_late_task_of_a_closed_release_is_counted_in_both_of_its_rollups(refreshed: Refreshed):
    metrics = refreshed.rollup("metrics")
    assert metrics["tasks"]["by_agent"]["tester"] == 1
    assert metrics["tokens"]["by_agent"]["tester"]["input"] == 3000
    late = [task for task in refreshed.rollup("usage")["tasks"] if task["task_id"] == TESTER]
    assert [(task["input"], task["cost_usd"]) for task in late] == [(3000, 0.25)]


@pytest.mark.rule("TOK-07")
def test_a_task_of_a_release_with_no_rollup_yet_builds_none(refreshed: Refreshed):
    assert not list(refreshed.project_dir.glob(f"metrics/rc/{OPEN_RC}*"))
    assert not list(refreshed.project_dir.glob(f"usage/rc/{OPEN_RC}*"))


@pytest.mark.rule("TOK-08")
def test_a_refresh_leaves_the_history_row_of_the_release_as_written(refreshed: Refreshed):
    assert (refreshed.project_dir / "metrics" / "history.csv").read_text(encoding="utf-8") == HISTORY


@pytest.mark.rule("TOK-11")
@pytest.mark.parametrize("kind", ["usage", "metrics"])
def test_a_refresh_keeps_the_figures_of_a_purged_task(refreshed: Refreshed, kind: str):
    rollup = refreshed.rollup(kind)
    total = rollup["totals"]["input_tokens"] if kind == "usage" else rollup["tokens"]["total"]["input"]
    tasks = len(rollup["tasks"]) if kind == "usage" else rollup["tasks"]["total"]
    # 10 of the coder, 200 of the purged writer, 3000 of the late tester.
    assert (total, tasks) == (3210, 3)


@pytest.mark.rule("TOK-11")
def test_a_reader_that_has_a_rollup_open_during_a_refresh_reads_the_whole_saved_one(refreshed: Refreshed):
    assert refreshed.held_open == refreshed.saved
    leftovers = [path.name for path in refreshed.project_dir.glob("*/rc/*") if path.name.startswith(".")]
    assert leftovers == []


@pytest.mark.rule("TOK-11")
def test_a_refresh_that_fails_keeps_both_saved_rollups(tmp_path: pathlib.Path, recording_shims):
    root = tmp_path / "root"
    project_dir = root / "projects" / PROJECT
    late = add_task(project_dir, TESTER, RC, 3000)
    paths = rollup_paths(project_dir)
    for path in paths.values():
        path.parent.mkdir(parents=True)
        path.write_text('{"workflow_type": "release"}\n', encoding="utf-8")
    saved = {kind: path.read_bytes() for kind, path in paths.items()}
    # Both aggregators fail; every other python3 call runs.
    python = recording_shims.add(
        "python3", body=f'case "$1" in */*aggregat*.py) exit 3 ;; esac\nexec "{sys.executable}" "$@"'
    )
    env = build_scrubbed_env(
        home_dir=tmp_path,
        extra_path_dirs=[recording_shims.bin_dir],
        extra_env={"PGAI_AGENT_KANBAN_ROOT_PATH": str(root), "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp")},
    )

    script = "source scripts/lib/metrics_rollup_refresh.sh; "
    result = run_bash(tmp_path, f"{script}metrics_rollup_refresh_for_task '{late}' '{root}' {PROJECT}", base_env=env)

    assert result.returncode == 0, result.stderr
    tried = [pathlib.Path(call[0]).name for call in python.calls if call[0].endswith(".py")]
    assert sorted(tried) == ["aggregate_tokens.py", "metrics_aggregator.py"]
    assert {kind: path.read_bytes() for kind, path in paths.items() if path.exists()} == saved
