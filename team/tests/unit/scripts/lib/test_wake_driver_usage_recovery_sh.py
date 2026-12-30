"""Tests of ``scripts/lib/wake_driver_usage_recovery.sh``: the cost of a provider call that was stopped from outside."""

from __future__ import annotations

import json
import os
import pathlib
import signal
import subprocess

import pytest

from tests.fixtures.claude_provider_stub import SESSION_RECORD_COST_STATE_USD, set_stub_mode, set_stub_session_records
from tests.fixtures.claude_session_records import cost_state_line, write_session
from tests.fixtures.deadline_wait import wait_until
from tests.fixtures.recording_shims import RecordingShims
from tests.fixtures.wake_task import WakeTask

EARLIER_CALL_USD = 0.25


@pytest.fixture
def writer(two_project_root: pathlib.Path, tmp_path: pathlib.Path) -> WakeTask:
    """A task that already paid for one provider call, its session ``earlier``."""
    task = WakeTask(two_project_root, tmp_path)
    counts = {"input_tokens": 10, "output_tokens": 5, "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0}
    record = {
        "provider": "claude",
        "agent": "writer",
        "rc_version": "none",
        "invocations": 1,
        "elapsed_seconds": 30,
        "timestamp": "2026-01-15T12:00:00Z",
        "total_cost_usd": EARLIER_CALL_USD,
        "model_usage": {"claude-opus-4-8": {**counts, "cost_usd": EARLIER_CALL_USD}},
        "dispatches": [{"session_id": "earlier", "provider": "claude", "exit_code": 0, "killed": False}],
    }
    (task.dir / "artifacts/tokens.json").write_text(json.dumps(record), encoding="utf-8")
    return task


def _calls(task: WakeTask) -> list[tuple[bool, int]]:
    """(killed, exit code) of each call in the task's tokens.json."""
    return [(call["killed"], call["exit_code"]) for call in task.tokens["dispatches"]]


@pytest.mark.rule("TOK-03")
def test_a_call_that_ignores_sigterm_is_killed_and_its_cost_joins_the_earlier_call(
    writer: WakeTask, recording_shims: RecordingShims, tmp_path: pathlib.Path
):
    set_stub_mode(writer.control, "hang-ignore-term")
    set_stub_session_records(writer.control, role=writer.role)
    # The stub's own wait tells that it hangs, SIGTERM ignored; the watchdog's clock then passes the limit.
    hanging = tmp_path / "hanging"
    recording_shims.add(
        "sleep",
        at=writer.work / "bin/sleep",
        body=f'[[ "$1" != 120 ]] || echo "$$" > {hanging}\nexec /usr/bin/sleep "$@"',
    )

    try:
        writer.run(
            "in_task wd_invoke_task",
            MAX_TASK_SECONDS="600",
            KILL_GRACE_SECONDS="1",
            JUMP_AT=str(hanging),
            CLAUDE_CONFIG_DIR=str(tmp_path / "cli"),
        )
    except subprocess.TimeoutExpired:  # the wake never ended the call: end its process group here
        os.killpg(os.getpgid(int(hanging.read_text(encoding="utf-8"))), signal.SIGKILL)
        raise

    process = pathlib.Path("/proc", hanging.read_text(encoding="utf-8").strip())
    wait_until(lambda: not process.exists(), what="the end of the call that ignores SIGTERM")
    assert writer.tokens["total_cost_usd"] == EARLIER_CALL_USD + SESSION_RECORD_COST_STATE_USD
    assert _calls(writer) == [(False, 0), (True, 137)]


@pytest.mark.rule("TOK-03")
@pytest.mark.parametrize(
    ("recover", "exit_code"),
    [
        pytest.param("wd_recover_killed_call_usage", 137, id="task-timeout"),
        pytest.param("wd_recover_linger_stopped_call_usage", 137, id="task-already-finished"),
        pytest.param("wd_recover_signal_stopped_call_usage 143", 143, id="wake-stopped"),
    ],
)
def test_what_a_stopped_call_records_while_it_ends_is_not_lost(
    writer: WakeTask, tmp_path: pathlib.Path, recover: str, exit_code: int
):
    record = write_session(tmp_path / "late", "stopped", [cost_state_line(0.5)])
    script = f"""
stopped_call() {{
  dispatch_prompt_record_session "$task_log_dir" stopped
  mkfifo "$WORK/go"
  exec 8<> "$WORK/go"
  set -m
  ( read -r _ <&8; mkdir -p "$CLAUDE_CONFIG_DIR"; mv {record} "$CLAUDE_CONFIG_DIR/projects" ) &
  _provider_pgid=$!
  set +m
  sleep() {{ echo go >&8; command sleep 0.05; }}  # the call ends only while the recovery waits for it
  {recover}
  echo go >&8
  wait
}}
in_task stopped_call
"""

    writer.run(script, CLAUDE_CONFIG_DIR=str(tmp_path / "cli"))

    assert writer.tokens["total_cost_usd"] == EARLIER_CALL_USD + 0.5
    assert _calls(writer) == [(False, 0), (True, exit_code)]


@pytest.mark.rule("TOK-03")
def test_a_killed_call_with_no_session_record_is_counted_and_the_earlier_cost_is_kept(writer: WakeTask):
    writer.run(
        """
killed_call() {
  dispatch_prompt_record_session "$task_log_dir" killed
  _provider_pgid=""
  wd_recover_killed_call_usage
}
in_task killed_call
"""
    )

    tokens = writer.tokens
    assert (tokens["invocations"], tokens["total_cost_usd"], tokens["captured"]) == (2, EARLIER_CALL_USD, False)
    assert _calls(writer) == [(False, 0), (True, 137)]
