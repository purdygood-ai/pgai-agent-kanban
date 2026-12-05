"""
test_wake_done_linger.py
========================
The wake's bound on a provider session that outlives its task
(team/scripts/lib/wake_done_linger.sh, polled from the watchdog block in
wake_driver_invoke.sh).

Covered behaviour:

  * the library alone, on a controlled clock and controlled status.md
    mtimes: the linger record (state, reached_at, stop_at) appears when the
    state is first read terminal, the bound falls due exactly
    done_linger_seconds later, a state that leaves DONE/WONT-DO clears both,
    disarm removes the record and its stamp, and a bound of 0 (or a
    malformed value) never falls due; the configured bound is
    DONE_LINGER_SECONDS, else the registry default 120;
  * the real watchdog block, the real provider_dispatch (provider_claude.sh)
    against the ``claude`` stub, which writes its task DONE through the real
    task-status.sh and then hangs: the wake stops the group about
    done_linger_seconds after DONE, logs one line naming the task, the state
    and the seconds waited, does not count a timeout, leaves the task DONE,
    removes the record and keeps the call in tokens.json -- merged by its own
    capture when it handles SIGTERM, by the post-stop pass when only SIGKILL
    ends it; while it lingers, why's verdict names the task, its state and
    when the wake stops it;
  * the cases the rule must leave alone: with the bound at 0 the wake waits
    for the session; a session that exits by itself within the bound is not
    signalled; a task still WORKING is never stopped by it.

No real model is called and no load is generated: the stub sleeps, bounds
are a few seconds on the real clock, and every harness runs in its own
session, which teardown SIGKILLs (test_wake_driver_usage_recovery's
``_Dispatch``).
"""

from __future__ import annotations

import pathlib
import re
import subprocess

import pytest

from pgai_agent_kanban.lib.md_sections import section_value
from tests.fixtures.claude_provider_stub import (
    set_stub_hang_seconds,
    set_stub_hang_state,
    set_stub_mode,
    set_stub_session_records,
)
from tests.unit.test_wake_driver_usage_recovery import _DRIVER_INVOKE, _TASK, _Dispatch

_TEAM_DIR = pathlib.Path(__file__).resolve().parents[2]  # team/
_LIB_DIR = _TEAM_DIR / "scripts" / "lib"
_LINGER_RECOVERY_CALL = '[[ "${_wd_linger_stopped}" != "true" ]] || wd_recover_linger_stopped_call_usage'
_RECORD = "logs/done-linger.txt"
_STOP_LINE_RE = re.compile(
    rf"task {re.escape(_TASK)}: still running (\d+)s after the task reached (\S+) "
    r"\(done_linger_seconds=(\d+)\); sending SIGTERM to provider process group (\d+)"
)


# ---------------------------------------------------------------------------
# The library on a controlled clock
# ---------------------------------------------------------------------------


def _run_lib(tmp_path: pathlib.Path, body: str, *, linger: str | None) -> str:
    """Run *body* with wake_task_budget.sh (and so wake_done_linger.sh) loaded,
    in a function that declares the _wd_linger_* locals as the watchdog does."""
    env_line = "unset DONE_LINGER_SECONDS" if linger is None else f"export DONE_LINGER_SECONDS={linger}"
    script = f"""
set -uo pipefail
export PGAI_AGENT_KANBAN_TEMP_DIR={str(tmp_path / 'temp')!r}
source {str(_LIB_DIR / 'temp.sh')!r}
source {str(_LIB_DIR / 'wake_task_budget.sh')!r}
log() {{ echo "LOG: $*"; }}
{env_line}
task_id=T-1
status={str(tmp_path / 'task' / 'status.md')!r}
record={str(tmp_path / 'task' / _RECORD)!r}
# put STATE MTIME: rewrite status.md with STATE and pin its mtime.
put() {{ printf '# Status\\n\\n## State\\n%s\\n' "$1" > "$status"; touch -d "@$2" "$status"; }}
due() {{ if wd_done_linger_due "$1"; then echo "DUE@$1=yes"; else echo "DUE@$1=no"; fi; }}
rec() {{ if [[ -f "$record" ]]; then echo "REC=$(tr '\\n' ' ' < "$record")"; else echo "REC=none"; fi; }}
_case() {{
  local _wd_linger_limit=0 _wd_linger_status="" _wd_linger_record="" _wd_linger_ref="" _wd_linger_state=""
  local _wd_linger_since=""
{body}
}}
_case
"""
    (tmp_path / "task" / "logs").mkdir(parents=True, exist_ok=True)
    proc = subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=60, cwd=str(_TEAM_DIR))
    assert proc.returncode == 0, proc.stderr
    return proc.stdout


def test_the_record_appears_on_the_first_terminal_read_and_the_bound_falls_due_after_it(tmp_path):
    out = _run_lib(
        tmp_path,
        """
  put WORKING 1000; wd_done_linger_arm "$status"; echo "LIMIT=$_wd_linger_limit"
  due 1001; rec
  put DONE 1002; due 1005; rec; due 1014; due 1015
  put WORKING 1016; due 1016; rec
  put WONT-DO 1017; due 1020; rec
  ref="$_wd_linger_ref"; wd_done_linger_disarm; rec; [[ -e "$ref" ]] && echo REF=kept || echo REF=gone
""",
        linger="10",
    )
    lines = out.splitlines()
    assert "LIMIT=10" in lines
    assert lines[lines.index("DUE@1001=no") + 1] == "REC=none"
    assert lines[lines.index("DUE@1005=no") + 1] == "REC=state=DONE reached_at=1005 stop_at=1015 "
    assert "DUE@1014=no" in lines and "DUE@1015=yes" in lines
    assert lines[lines.index("DUE@1016=no") + 1] == "REC=none", "a state that leaves DONE clears the record"
    assert lines[lines.index("DUE@1020=no") + 1] == "REC=state=WONT-DO reached_at=1020 stop_at=1030 "
    assert lines[-2:] == ["REC=none", "REF=gone"]
    read_lines = [line for line in lines if line.startswith("LOG: ")]
    assert len(read_lines) == 2 and "T-1: DONE read while its provider session is still running" in read_lines[0]


@pytest.mark.parametrize("linger", ["0", "2m"], ids=["off", "malformed"])
def test_a_bound_of_zero_or_a_malformed_value_never_falls_due(tmp_path, linger):
    out = _run_lib(
        tmp_path,
        """
  put DONE 1000; wd_done_linger_arm "$status"; echo "LIMIT=$_wd_linger_limit"
  due 5000; rec
""",
        linger=linger,
    )
    assert out.splitlines() == ["LIMIT=0", "DUE@5000=no", "REC=none"]


def test_the_configured_bound_is_the_environment_else_the_registry_default(tmp_path):
    out = _run_lib(tmp_path, "  wd_configured_done_linger_seconds", linger=None)
    assert out.strip() == "120"
    out = _run_lib(tmp_path, "  wd_configured_done_linger_seconds", linger="45")
    assert out.strip() == "45"


def test_a_record_an_earlier_dispatch_left_is_removed_when_the_watchdog_arms(tmp_path):
    out = _run_lib(
        tmp_path,
        """
  mkdir -p "${record%/*}"; printf 'state=DONE\\nreached_at=1\\nstop_at=2\\n' > "$record"
  put WORKING 1000; wd_done_linger_arm "$status"; rec
""",
        linger="10",
    )
    assert out.splitlines() == ["REC=none"]


# ---------------------------------------------------------------------------
# The real watchdog block against the claude stub
# ---------------------------------------------------------------------------


def _watchdog_through_linger_recovery() -> str:
    """wd_invoke_task's text from the watchdog block to the end of the line
    that runs the post-stop usage pass, verbatim."""
    text = _DRIVER_INVOKE.read_text(encoding="utf-8")
    begin = text.index("# WATCHDOG-INVOKE-BEGIN")
    call = text.index(_LINGER_RECOVERY_CALL, text.index("# WATCHDOG-INVOKE-END"))
    return text[begin : text.index("\n", call)]


def _run_watchdog(dispatch: _Dispatch, *, linger: int, budget: int = 60, grace: int = 2, why: bool = False) -> dict:
    """Run the watchdog through the post-stop pass with DONE_LINGER_SECONDS=*linger*;
    with *why*, a side job prints why's verdict line for the project once the
    linger record appears. Returns the harness's KEY=value lines."""
    record = dispatch.task_dir / _RECORD
    root = dispatch.task_dir.parents[3]
    side_job = ""
    if why:
        side_job = f"""(
  for _i in $(seq 1 100); do
    if [[ -f {str(record)!r} ]]; then
      echo "WHY=$(python3 -m pgai_agent_kanban.ops resolve_verdicts --kanban-root={str(root)!r} --render=why sample)"
      break
    fi
    sleep 0.2
  done
) > {str(dispatch.tmp / 'why.out')!r} 2>&1 &
_why_pid=$!
"""
    body = f"""DONE_LINGER_SECONDS={linger}
_run_watchdog() {{
{_watchdog_through_linger_recovery()}
echo "LINGER_STOPPED=${{_wd_linger_stopped}}"   # a local of the block, as in wd_invoke_task
}}
{side_job}_t0=$(date +%s)
_run_watchdog
echo "ELAPSED=$(( $(date +%s) - _t0 ))"
echo "TASK_KILLED=${{_task_killed}}"
echo "EXIT=${{PROVIDER_AGENT_EXIT_CODE}}"
echo "SIGKILLED=${{_provider_group_sigkilled}}"
[[ -z "${{_why_pid:-}}" ]] || wait "$_why_pid"
"""
    stdout = dispatch.run(body, budget=budget, grace=grace, timeout=budget + 60)
    values = dict(line.split("=", 1) for line in stdout.splitlines() if "=" in line)
    if why:
        values["WHY"] = (dispatch.tmp / "why.out").read_text(encoding="utf-8")
    return values


def _state(dispatch: _Dispatch) -> str:
    return section_value(dispatch.status.read_text(encoding="utf-8"), "State")


@pytest.mark.parametrize(
    ("mode", "sigkilled"), [("hang", False), ("hang-ignore-term", True)], ids=["sigterm", "sigkill"]
)
def test_a_session_that_outlives_its_done_task_is_stopped_and_the_task_stays_done(tmp_path, mode, sigkilled):
    dispatch = _Dispatch(tmp_path)
    set_stub_session_records(dispatch.control)
    set_stub_mode(dispatch.control, mode)
    set_stub_hang_seconds(dispatch.control, 120)
    set_stub_hang_state(dispatch.control, "DONE")

    values = _run_watchdog(dispatch, linger=3, why=not sigkilled)

    assert (values["TASK_KILLED"], values["LINGER_STOPPED"]) == ("false", "true"), values
    assert values["SIGKILLED"] == str(sigkilled).lower()
    assert int(values["ELAPSED"]) < 30, "stopped by the linger bound, long before the 60s budget"
    log_text = dispatch.log_text()
    stops = _STOP_LINE_RE.findall(log_text)
    assert len(stops) == 1, log_text
    waited, state, bound, _pgid = stops[0]
    assert (state, bound) == ("DONE", "3") and 3 <= int(waited) <= 5, stops
    assert "timeout fired" not in log_text
    assert _state(dispatch) == "DONE"
    assert not (dispatch.task_dir / _RECORD).exists(), "the record goes with the session"
    [entry] = dispatch.tokens["dispatches"]
    assert entry["session_id"] == dispatch.argv_session_id(1)
    assert entry["killed"] is True
    assert entry["exit_code"] == (137 if sigkilled else 143)
    assert entry["cost_source"] == "session-record"
    if not sigkilled:
        why = values["WHY"]
        assert why.startswith("WHY=sample: RUNNING — task " + _TASK + " is DONE but its agent session is still running")
        assert "holds the lane" in why and "the wake stops that session at " in why


def test_with_the_bound_off_the_wake_waits_for_the_session(tmp_path):
    dispatch = _Dispatch(tmp_path)
    set_stub_mode(dispatch.control, "hang")
    set_stub_hang_seconds(dispatch.control, 4)
    set_stub_hang_state(dispatch.control, "DONE")

    values = _run_watchdog(dispatch, linger=0)

    assert (values["LINGER_STOPPED"], values["TASK_KILLED"], values["EXIT"]) == ("false", "false", "0"), values
    assert int(values["ELAPSED"]) >= 4
    assert not _STOP_LINE_RE.search(dispatch.log_text())
    assert _state(dispatch) == "DONE"


def test_a_session_that_exits_within_the_bound_is_not_signalled(tmp_path):
    dispatch = _Dispatch(tmp_path)
    set_stub_mode(dispatch.control, "hang")
    set_stub_hang_seconds(dispatch.control, 3)
    set_stub_hang_state(dispatch.control, "DONE")

    values = _run_watchdog(dispatch, linger=30)

    assert (values["LINGER_STOPPED"], values["TASK_KILLED"], values["EXIT"]) == ("false", "false", "0"), values
    log_text = dispatch.log_text()
    assert "DONE read while its provider session is still running" in log_text, "the poll saw the terminal state"
    assert not _STOP_LINE_RE.search(log_text)
    assert not (dispatch.task_dir / _RECORD).exists()
    [entry] = dispatch.tokens["dispatches"]
    assert entry["killed"] is False


def test_a_task_still_working_is_never_stopped_by_the_bound(tmp_path):
    dispatch = _Dispatch(tmp_path)
    set_stub_mode(dispatch.control, "hang")
    set_stub_hang_seconds(dispatch.control, 4)

    values = _run_watchdog(dispatch, linger=1)

    assert (values["LINGER_STOPPED"], values["TASK_KILLED"], values["EXIT"]) == ("false", "false", "0"), values
    assert int(values["ELAPSED"]) >= 4
    assert not _STOP_LINE_RE.search(dispatch.log_text())
    assert _state(dispatch) == "WORKING"
