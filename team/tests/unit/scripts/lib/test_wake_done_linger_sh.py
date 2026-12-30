"""Tests of ``scripts/lib/wake_done_linger.sh``: the bound on a session that outlives its finished task."""

from __future__ import annotations

import pathlib

import pytest

from pgai_agent_kanban.ops.verdict import resolve_project_verdict
from tests.fixtures.claude_provider_stub import (
    call_count,
    set_stub_hang_state,
    set_stub_mode,
)
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.fixtures.wake_task import WakeTask
from tests.unit.shell_harness import run_bash

_LIMIT = 120


@pytest.fixture
def task(two_project_root: pathlib.Path, tmp_path: pathlib.Path) -> WakeTask:
    return WakeTask(two_project_root, tmp_path)


def _set_state(task: WakeTask, state: str) -> None:
    task.status.write_text(f"# Status\n\n## Task\n{task.task_id}\n\n## State\n{state}\n", encoding="utf-8")


def _poll(task: WakeTask, polls: str, limit: str = str(_LIMIT)) -> list[str]:
    """Arm the bound on *task* and run *polls*, where ``poll SECOND`` prints whether the session is to be stopped."""
    script = f"""
log() {{ :; }}
source scripts/lib/wake_done_linger.sh
poll() {{ if wd_done_linger_due "$1"; then echo stop; else echo wait; fi; }}
watch() {{
  local task_id={task.task_id} _wd_linger_limit _wd_linger_status _wd_linger_record _wd_linger_ref
  local _wd_linger_state _wd_linger_since
  wd_done_linger_arm {task.status}
  {polls}
}}
watch
"""
    env = build_scrubbed_env(home_dir=task.work / "home", extra_env={"DONE_LINGER_SECONDS": limit})
    result = run_bash(task.work, script, base_env=env)
    assert result.returncode == 0, result.stderr
    return result.stdout.split()


@pytest.mark.rule("DISP-17")
@pytest.mark.parametrize("state", ["DONE", "WONT-DO"])
def test_a_session_that_outlives_its_finished_task_is_stopped_and_the_task_keeps_its_state(task, state):
    set_stub_mode(task.control, "hang")
    set_stub_hang_state(task.control, state)
    task.set_kanban_cfg(f"done_linger_seconds = {_LIMIT}\n")
    record = task.dir / "logs/done-linger.txt"

    # The watchdog's clock passes the bound once the wake has read the state; the stub never ends by itself.
    task.run("whole_task", JUMP_AT=str(record))

    assert (task.section("State"), task.section("Needs Human")) == (state, "no")
    assert task.queue_line == f"- [x] {task.task_id}"
    assert call_count(task.control) == 1
    assert "count: 0" in task.section("Zero Progress").splitlines()
    assert "retry" not in task.status.read_text(encoding="utf-8").lower()
    assert not record.exists()


@pytest.mark.rule("DISP-17")
def test_the_session_is_stopped_at_the_bound_and_not_before(task):
    _set_state(task, "WORKING")

    polls = f"poll 1000; sed -i s/WORKING/DONE/ {task.status}; poll 5000; poll 5119; poll 5120"

    assert _poll(task, polls) == ["wait", "wait", "wait", "stop"]


@pytest.mark.rule("DISP-17")
def test_a_state_that_leaves_done_clears_the_record(task):
    _set_state(task, "DONE")
    record = task.dir / "logs/done-linger.txt"

    look = f"[[ -e {record} ]] && echo record || echo none"
    polls = f"poll 1000; {look}; sed -i s/DONE/WORKING/ {task.status}; poll 1060; {look}; poll 9000"

    assert _poll(task, polls) == ["wait", "record", "wait", "none", "wait"]


@pytest.mark.rule("DISP-17")
@pytest.mark.parametrize("value", ["0", "2m", "-5"], ids=["zero", "with a unit", "negative"])
def test_zero_or_a_malformed_value_turns_the_bound_off(task, value):
    _set_state(task, "DONE")

    assert _poll(task, "poll 1000; poll 1000000", limit=value) == ["wait", "wait"]
    assert not (task.dir / "logs/done-linger.txt").exists()


@pytest.mark.rule("DISP-17")
def test_the_lane_reads_running_while_the_session_lingers_but_not_from_a_record_a_killed_wake_left(
    task,
):
    reached = 1_800_000_000
    _set_state(task, "DONE")
    _poll(task, f"poll {reached}")

    meanwhile = resolve_project_verdict(task.root, "project-a", now=reached + 60)
    a_day_later = resolve_project_verdict(task.root, "project-a", now=reached + 86_400)

    assert (meanwhile.verdict, meanwhile.task_id, meanwhile.task_state) == (
        "RUNNING",
        task.task_id,
        "DONE",
    )
    assert a_day_later.verdict != "RUNNING"
