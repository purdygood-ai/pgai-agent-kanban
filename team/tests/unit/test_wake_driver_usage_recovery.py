"""
test_wake_driver_usage_recovery.py
==================================
A Claude provider call's tokens.json entry, end to end through the wake's
real invoke stage: the capture function in wake_driver_invoke.sh, the real
provider_dispatch (provider_claude.sh) against the ``claude`` stub
(tests/fixtures/claude_provider_stub.py), and the usage-recovery stage
(wake_driver_usage_recovery.sh) that reads the call's session records.

Covered behaviour:

  * a successful call's entry carries its own session id (the one its argv
    and the session ids file hold), exit code 0, killed false, its elapsed
    seconds, cost_source ``cli`` and the session reader's wrapper,
    role_agent and other_agents figures;
  * a call whose output does not parse, with session records, gets the
    records' usage and cost: cost_source ``session-record`` when they hold a
    cost-state line, ``estimated`` when the total is priced;
  * a call that outlives a short budget after writing its records: with
    SIGTERM handled, its own capture records it killed with the recovered
    usage; with SIGTERM ignored, SIGKILL ends it and the wake merges every
    unmerged id of the session ids file once the group is gone, never one
    already merged; a killed call without records is captured:false with
    zero cost, earlier entries intact;
  * through wd_invoke_task's dispatch-ledger span, a killed call is named
    once in the returned record's session_ids, whether its own capture
    recorded it (SIGTERM handled) or the post-kill pass did (SIGKILL);
  * wd_invoke_task runs that pass right after the watchdog, only after a kill;
  * with every limit off, a SIGTERM or SIGHUP that stops the wake while the
    call runs leaves one entry for its session, killed, with the wake's exit
    status (128 + the signal) and the recovered usage, through the wake's
    real exit traps; only that unwatched path arms the traps' usage hook;
  * through that span, with or without the watchdog, the dispatched record
    names the session the first call ran under, or null when it ran under
    none, and agrees with the returned record's first id: the prompt-file
    path keeps the reserved id its argv and session ids file hold; an
    unwritable prompt folder (argv delivery, or a body too large for argv)
    and a hand-over that cannot be built release the reservation;
  * a Codex call, through the real provider_codex.sh against the ``codex``
    stub (tests/fixtures/codex_provider_stub.py): its entry and the
    returned ledger record name the stream's thread.started thread id (the
    dispatched record names none; the call's session ids file line gets the
    same id once the call ends, or ``unknown`` when the stream names none,
    which the unmerged-sessions reader takes as an empty id), its part
    objects' turns and cache-write lifetime split are
    null, its role_agent part carries the stream's tokens and their cost
    priced from token_pricing.json (cost_source ``estimated``), the other
    parts zero, and its tokens are the flat totals as before; a stream that fails
    to parse still merges an entry; a killed call (SIGTERM handled, or
    SIGKILL, whose call the post-kill pass merges with no id) is
    captured:false at zero cost, earlier entries and totals intact.

No real model is called: the stub writes fake session records under a
CLAUDE_CONFIG_DIR inside tmp_path, and kills are proved with the stub
sleeping past a budget of a few seconds, never with synthetic load. Every
process a harness starts is in its own session, and teardown SIGKILLs
whatever of that session is left.
"""

from __future__ import annotations

import json
import os
import pathlib
import re
import signal
import subprocess
import sys
import time

import pytest

from pgai_agent_kanban.lib import claude_session_usage, token_capture
from tests.fixtures.codex_provider_stub import STUB_USAGE, install_codex_provider_stub, stub_thread_id
from tests.unit.test_wake_exit_signal_stops_provider_group import _EXEC_WITH_DEFAULT_SIGNALS, _bootstrap_trap_lines
from tests.fixtures.claude_provider_stub import (
    SESSION_RECORD_COST_STATE_USD,
    SESSION_RECORD_MODEL,
    SESSION_RECORD_PARTS,
    install_claude_provider_stub,
    set_stub_cli_cost,
    set_stub_hang_seconds,
    set_stub_mode,
    set_stub_session_records,
)

_TEAM_DIR = pathlib.Path(__file__).resolve().parents[2]  # team/
_LIB_DIR = _TEAM_DIR / "scripts" / "lib"
_DRIVER_INVOKE = _LIB_DIR / "wake_driver_invoke.sh"
_PRICING = json.loads((_LIB_DIR / "token_pricing.json").read_text(encoding="utf-8"))
_TASK = "CODER-20260101-001-usage-recovery"
_CODEX_MODEL = "gpt-5.3-codex"  # a codex row of token_pricing.json
_WATCHDOG_BEGIN = "# WATCHDOG-INVOKE-BEGIN"
_RECOVERY_CALL = '[[ "${_task_killed}" != "true" ]] || wd_recover_killed_call_usage'


def _watchdog_through_recovery() -> str:
    """wd_invoke_task's text from the watchdog block to the end of the line
    that runs the post-kill recovery pass, verbatim."""
    text = _DRIVER_INVOKE.read_text(encoding="utf-8")
    begin = text.index(_WATCHDOG_BEGIN)
    call = text.index(_RECOVERY_CALL, text.index("# WATCHDOG-INVOKE-END"))
    return text[begin : text.index("\n", call)]


def _kill_session(session_id: int) -> None:
    """SIGKILL every process still in *session_id* (the harness's own session)."""
    listing = subprocess.run(["ps", "-eo", "pid=,sid="], capture_output=True, text=True, timeout=10).stdout
    for line in listing.splitlines():
        pid, sid = line.split()
        if int(sid) == session_id:
            try:
                os.kill(int(pid), signal.SIGKILL)
            except ProcessLookupError:
                pass


class _Dispatch:
    """One task folder, a *provider* stub and a CLAUDE_CONFIG_DIR, and a
    runner for a harness that sources that provider's lib and the real
    invoke stage."""

    def __init__(self, tmp_path: pathlib.Path, provider: str = "claude") -> None:
        self.tmp = tmp_path
        self.provider = provider
        self.task_dir = tmp_path / "kanban" / "projects" / "sample" / "tasks" / _TASK
        (self.task_dir / "logs").mkdir(parents=True)
        (self.task_dir / "artifacts").mkdir()
        self.status = self.task_dir / "status.md"
        self.status.write_text("# Status\n\n## State\nWORKING\n", encoding="utf-8")
        self.cfg = tmp_path / "kanban" / "kanban.cfg"
        self.cfg.write_text(f"[providers]\nactive = {provider}\n", encoding="utf-8")
        self.control = tmp_path / "stub-control"
        install_stub = install_codex_provider_stub if provider == "codex" else install_claude_provider_stub
        self.stub_env = install_stub(tmp_path / "stub-bin", self.control)
        self.model = _CODEX_MODEL if provider == "codex" else SESSION_RECORD_MODEL
        self.claude_home = tmp_path / "claude-home"
        self.log = tmp_path / "wake.log"
        self.log.write_text("", encoding="utf-8")

    @property
    def tokens(self) -> dict:
        return json.loads((self.task_dir / "artifacts" / "tokens.json").read_text(encoding="utf-8"))

    @property
    def sessions_file(self) -> pathlib.Path:
        return self.task_dir / "logs" / "dispatch-sessions.txt"

    def ledger(self) -> list[dict]:
        text = (self.task_dir / "logs" / "dispatch.jsonl").read_text(encoding="utf-8")
        return [json.loads(line) for line in text.splitlines()]

    def session_ids(self) -> list[str]:
        return [line.split("\t")[0] for line in self.sessions_file.read_text(encoding="utf-8").splitlines()]

    def argv_session_id(self, n: int) -> str:
        argv = (self.control / f"call-{n}-argv.txt").read_text(encoding="utf-8").splitlines()
        values = [line.split("=", 1)[1] for line in argv]
        return values[values.index("--session-id") + 1]

    def report(self, session_id: str) -> dict:
        report = claude_session_usage.session_usage(session_id, "coder", self.claude_home / "projects", _PRICING)
        assert report is not None, f"no session records for {session_id}"
        return report

    def script(self, body: str, *, budget: int = 0, grace: int = 30) -> str:
        """The harness: the stage set-up, then *body*; *budget* > 0 arms the
        watchdog at that many seconds."""
        prompt = f"You are the coder agent for the kanban task at {self.task_dir}.\nRead the status at {self.status} to see.\n"
        return f"""
set -uo pipefail
export SCRIPT_DIR='{_TEAM_DIR}/scripts/wake' AGENT=coder
source scripts/lib/ini_parser.sh
source scripts/lib/config_loader.sh
load_config '{self.cfg}'
source scripts/lib/temp.sh
source scripts/lib/wake_task_budget.sh
source scripts/lib/provider_{self.provider}.sh
source scripts/lib/wake_driver_invoke.sh
log() {{ printf '[%s] wake(%s): %s\\n' "$(date -Iseconds)" "$AGENT" "$*" >> "$LOG_FILE"; }}
get_release_state_field() {{ return 1; }}
SUBAGENT=coder; task_id={_TASK}; LOG_FILE='{self.log}'; task_dir='{self.task_dir}'
task_status='{self.status}'; task_log_dir='{self.task_dir}/logs'; task_artifact_dir='{self.task_dir}/artifacts'
selected_model='{self.model}'; model_source='test'; selected_effort=''; effort_source=''
_wd_telemetry_gate_active=false; _wd_safeguard_retry_ran=false; _wd_prompt_sans_telemetry=''
prompt={prompt!r}
_task_timeout_budget_seconds={budget}; KILL_GRACE_SECONDS={grace}
{body}
"""

    def env(self) -> dict[str, str]:
        return {
            **os.environ,
            **self.stub_env,
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(self.tmp / "temp"),
            "CLAUDE_CONFIG_DIR": str(self.claude_home),
            "KANBAN_ROOT": str(_TEAM_DIR),
        }

    def run(self, body: str, *, budget: int = 0, grace: int = 30, timeout: int = 60) -> str:
        """Run *body* after the stage set-up; *budget* > 0 arms the watchdog
        at that many seconds. Returns the harness stdout."""
        proc = subprocess.Popen(
            ["bash", "-c", self.script(body, budget=budget, grace=grace)],
            cwd=str(_TEAM_DIR),
            env=self.env(),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            start_new_session=True,
        )
        try:
            stdout, stderr = proc.communicate(timeout=timeout)
        finally:
            _kill_session(proc.pid)
            if proc.poll() is None:
                proc.communicate()
        assert proc.returncode == 0, f"stdout:\n{stdout}\nstderr:\n{stderr}\nlog:\n{self.log_text()}"
        return stdout

    def log_text(self) -> str:
        return self.log.read_text(encoding="utf-8")


def _assert_parts_match_records(entry: dict, report: dict) -> None:
    for part, counts in SESSION_RECORD_PARTS.items():
        assert {field: entry[part][field] for field in counts} == counts, part
        assert entry[part] == report[part], part


# ---------------------------------------------------------------------------
# One call, no watchdog: the capture function's own merge.
# ---------------------------------------------------------------------------


def test_a_successful_call_records_its_own_session_id_exit_and_session_parts(tmp_path: pathlib.Path) -> None:
    dispatch = _Dispatch(tmp_path)
    set_stub_session_records(dispatch.control)
    set_stub_cli_cost(dispatch.control, 0.5)

    dispatch.run("_wd_run_provider_and_capture_tokens")

    [entry] = dispatch.tokens["dispatches"]
    assert entry["session_id"] == dispatch.argv_session_id(1) == dispatch.session_ids()[0]
    assert (entry["exit_code"], entry["killed"], entry["cost_source"]) == (0, False, "cli")
    assert isinstance(entry["elapsed_seconds"], int) and entry["elapsed_seconds"] >= 0
    _assert_parts_match_records(entry, dispatch.report(entry["session_id"]))
    assert dispatch.tokens["total_cost_usd"] == pytest.approx(0.5), "the CLI's own cost is the call's total"
    assert "token capture status: success" in dispatch.log_text()


@pytest.mark.parametrize(
    ("cost_state", "cost_source"), [(True, "session-record"), (False, "estimated")], ids=["cost-state", "priced"]
)
def test_an_unparseable_output_takes_usage_and_cost_from_the_session_records(
    tmp_path: pathlib.Path, cost_state: bool, cost_source: str
) -> None:
    dispatch = _Dispatch(tmp_path)
    set_stub_session_records(dispatch.control, cost_state=cost_state)
    set_stub_mode(dispatch.control, "unparseable")

    dispatch.run("_wd_run_provider_and_capture_tokens")

    tokens = dispatch.tokens
    [entry] = tokens["dispatches"]
    report = dispatch.report(entry["session_id"])
    expected_cost = SESSION_RECORD_COST_STATE_USD if cost_state else report["priced_cost_usd"]
    assert (entry["exit_code"], entry["killed"], entry["cost_source"]) == (0, False, cost_source)
    _assert_parts_match_records(entry, report)
    assert tokens["captured"] is False and tokens["reason"].endswith(token_capture.RECOVERED_REASON_SUFFIX)
    assert tokens["total_cost_usd"] == pytest.approx(expected_cost)
    assert tokens["model_usage"][SESSION_RECORD_MODEL]["output_tokens"] == report["total"]["output"]
    assert "token capture status: RECOVERED" in dispatch.log_text()


# ---------------------------------------------------------------------------
# A call that outlives the budget: the watchdog block and the post-kill pass.
# ---------------------------------------------------------------------------

_EARLIER_ENTRY_ID = "earlier-call"


def _seed_earlier_call(dispatch: _Dispatch) -> dict:
    """A tokens.json holding one earlier, captured call; returns its entry."""
    token_capture.write_tokens_record(
        {"total_cost_usd": 0.25, "model_usage": {"m1": {"output_tokens": 2, "cost_usd": 0.25}}},
        dispatch.task_dir / "artifacts" / "tokens.json",
        "m1",
        "claude",
        "coder",
        5,
        session_id=_EARLIER_ENTRY_ID,
        exit_code=0,
    )
    return dispatch.tokens["dispatches"][0]


def _run_killed(dispatch: _Dispatch, *, mode: str, grace: int) -> str:
    set_stub_mode(dispatch.control, mode)
    set_stub_hang_seconds(dispatch.control, 120)
    body = f"""_run_watchdog() {{
{_watchdog_through_recovery()}
}}
_run_watchdog
echo "TASK_KILLED=${{_task_killed}}"
echo "SIGKILLED=${{_provider_group_sigkilled}}"
echo "PGID=${{_provider_pgid}}"
"""
    stdout = dispatch.run(body, budget=3, grace=grace, timeout=90)
    assert "TASK_KILLED=true" in stdout, stdout
    return stdout


def test_a_call_that_handles_sigterm_is_recorded_killed_with_its_recovered_usage(tmp_path: pathlib.Path) -> None:
    dispatch = _Dispatch(tmp_path)
    set_stub_session_records(dispatch.control)
    earlier = _seed_earlier_call(dispatch)

    stdout = _run_killed(dispatch, mode="hang", grace=20)

    assert "SIGKILLED=false" in stdout, stdout
    tokens = dispatch.tokens
    first, entry = tokens["dispatches"]
    assert first == earlier
    assert entry["session_id"] == dispatch.argv_session_id(1)
    assert (entry["killed"], entry["exit_code"], entry["cost_source"]) == (True, 143, "session-record")
    _assert_parts_match_records(entry, dispatch.report(entry["session_id"]))
    assert tokens["total_cost_usd"] == pytest.approx(0.25 + SESSION_RECORD_COST_STATE_USD)
    assert "no call in" in dispatch.log_text(), "the post-kill pass found the call already merged"


def test_a_sigkilled_call_is_merged_after_the_group_is_gone_for_every_unmerged_id(tmp_path: pathlib.Path) -> None:
    dispatch = _Dispatch(tmp_path)
    set_stub_session_records(dispatch.control)
    earlier = _seed_earlier_call(dispatch)
    # This dispatch's earlier calls: one its own capture merged, one with no
    # session records that nothing merged.
    dispatch.sessions_file.write_text(
        f"{_EARLIER_ENTRY_ID}\t2026-01-01T00:00:00+00:00\nlost-call\t2026-01-01T00:00:00+00:00\n", encoding="utf-8"
    )

    stdout = _run_killed(dispatch, mode="hang-ignore-term", grace=2)

    assert "SIGKILLED=true" in stdout, stdout
    pgid = re.search(r"^PGID=(\d+)$", stdout, re.M).group(1)
    killed_id = dispatch.argv_session_id(1)
    assert dispatch.session_ids() == [_EARLIER_ENTRY_ID, "lost-call", killed_id]
    tokens = dispatch.tokens
    first, lost, killed = tokens["dispatches"]
    assert first == earlier, "an id already merged is never merged again"
    assert (lost["session_id"], lost["killed"], lost["cost_source"]) == ("lost-call", True, "none")
    assert lost["role_agent"]["cost_usd"] is None
    assert (killed["session_id"], killed["killed"], killed["exit_code"]) == (killed_id, True, 137)
    assert killed["cost_source"] == "session-record"
    _assert_parts_match_records(killed, dispatch.report(killed_id))
    assert tokens["total_cost_usd"] == pytest.approx(0.25 + SESSION_RECORD_COST_STATE_USD)
    log_text = dispatch.log_text()
    sigkill_at = log_text.index(f"provider process group {pgid} still alive; sending SIGKILL")
    assert sigkill_at < log_text.index(f"session {killed_id} merged from its session records")
    assert "session lost-call has no session records" in log_text


def test_a_killed_call_without_session_records_is_uncaptured_at_zero_cost(tmp_path: pathlib.Path) -> None:
    dispatch = _Dispatch(tmp_path)
    earlier = _seed_earlier_call(dispatch)

    _run_killed(dispatch, mode="hang", grace=20)

    tokens = dispatch.tokens
    first, entry = tokens["dispatches"]
    assert first == earlier
    assert (entry["killed"], entry["cost_source"], entry["session_id"]) == (True, "none", dispatch.argv_session_id(1))
    assert tokens["captured"] is False
    assert tokens["total_cost_usd"] == pytest.approx(0.25), "a killed call with nothing recorded adds no cost"
    assert tokens["model_usage"]["m1"]["output_tokens"] == 2


@pytest.mark.parametrize(("mode", "grace"), [("hang", 20), ("hang-ignore-term", 2)], ids=["sigterm", "sigkill"])
def test_a_killed_call_is_named_once_in_the_returned_ledger_record(
    tmp_path: pathlib.Path, mode: str, grace: int
) -> None:
    dispatch = _Dispatch(tmp_path)
    set_stub_session_records(dispatch.control)
    set_stub_mode(dispatch.control, mode)
    set_stub_hang_seconds(dispatch.control, 120)
    text = _DRIVER_INVOKE.read_text(encoding="utf-8")
    span = text[text.index("# DISPATCH-LEDGER-BEGIN") : text.index("# DISPATCH-LEDGER-END")]
    body = f"""source scripts/lib/overwatch_protocol.sh
ACTIVE_PROVIDER=claude; agent_exit=''
_run_ledger_span() {{
{span}
}}
_run_ledger_span
echo "TASK_KILLED=${{_task_killed}}"
"""
    stdout = dispatch.run(body, budget=3, grace=grace, timeout=90)

    assert "TASK_KILLED=true" in stdout, stdout
    killed_id = dispatch.argv_session_id(1)
    ledger = [json.loads(line) for line in (dispatch.task_dir / "logs" / "dispatch.jsonl").read_text().splitlines()]
    assert ledger[0]["session_id"] == killed_id, ledger
    assert (ledger[1]["session_ids"], ledger[1]["exit_code"]) == ([killed_id], 124), ledger
    assert [entry["session_id"] for entry in dispatch.tokens["dispatches"]] == [killed_id]


def test_wd_invoke_task_runs_the_recovery_pass_after_the_watchdog_only_after_a_kill() -> None:
    text = _DRIVER_INVOKE.read_text(encoding="utf-8")
    body = text[text.index("wd_invoke_task() {") :]
    end, call, reap = (body.index(marker) for marker in ("# WATCHDOG-INVOKE-END", _RECOVERY_CALL, "agent_run_end "))
    assert end < call < reap


# ---------------------------------------------------------------------------
# No watchdog: a signal that stops the wake mid-call still records the call.
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("sig", [signal.SIGTERM, signal.SIGHUP], ids=["sigterm", "sighup"])
def test_a_wake_stopped_by_a_signal_without_a_watchdog_records_the_call_killed(
    tmp_path: pathlib.Path, sig: signal.Signals
) -> None:
    dispatch = _Dispatch(tmp_path)
    set_stub_session_records(dispatch.control)
    set_stub_mode(dispatch.control, "hang")
    set_stub_hang_seconds(dispatch.control, 120)
    # The wake's real exit traps, and an agent run begun as wd_invoke_task
    # begins it, around the dispatch-ledger span with every limit off.
    body = f"""source scripts/lib/script_common.sh
{_bootstrap_trap_lines()}
agent_run_begin "$task_id" "$task_log_dir/process-reap.log"
{_ledger_span_body(dispatch)}
echo "the dispatch returned without the signal" >> "$LOG_FILE"
"""
    proc = subprocess.Popen(
        [sys.executable, "-c", _EXEC_WITH_DEFAULT_SIGNALS, "bash", "-c", dispatch.script(body, budget=0)],
        cwd=str(_TEAM_DIR),
        env=dispatch.env(),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
    )
    # The stub writes its prompt file once its session records are in place.
    started = dispatch.control / "call-1-prompt.txt"
    try:
        backstop = time.monotonic() + 120  # bounds a stub that never starts; never reached while it runs
        while not started.exists() and proc.poll() is None and time.monotonic() < backstop:
            time.sleep(0.05)
        assert started.exists(), f"the stub provider never started; rc={proc.poll()}\n{proc.communicate()}"
        os.kill(proc.pid, sig)
        stdout, stderr = proc.communicate(timeout=90)
    finally:
        _kill_session(proc.pid)
        if proc.poll() is None:
            proc.communicate()

    expected_exit = 128 + int(sig)
    log_text = dispatch.log_text()
    assert proc.returncode == expected_exit, f"stdout:\n{stdout}\nstderr:\n{stderr}\nlog:\n{log_text}"
    assert "the dispatch returned without the signal" not in log_text, log_text
    killed_id = dispatch.argv_session_id(1)
    [entry] = dispatch.tokens["dispatches"]
    assert (entry["session_id"], entry["killed"], entry["exit_code"]) == (killed_id, True, expected_exit)
    assert entry["cost_source"] == "session-record"
    _assert_parts_match_records(entry, dispatch.report(killed_id))
    assert f"usage recovery after the wake was stopped: session {killed_id} merged from its session records" in log_text


def test_only_the_unwatched_dispatch_arms_the_exit_traps_usage_hook() -> None:
    text = _DRIVER_INVOKE.read_text(encoding="utf-8")
    block = text[text.index(_WATCHDOG_BEGIN) : text.index("# WATCHDOG-INVOKE-END")]
    unwatched = block[block.index("# Timeout disabled") :]
    arm = "CLEANUP_ON_EXIT_USAGE_HOOK=wd_recover_signal_stopped_call_usage"
    assert block.count(arm) == 1 and arm in unwatched, "the watchdog path keeps its own post-kill pass"
    assert unwatched.index(arm) < unwatched.index("_wd_run_dispatch_body") < unwatched.index(
        'CLEANUP_ON_EXIT_USAGE_HOOK=""'
    )


# ---------------------------------------------------------------------------
# The dispatched record names the session the first call ran under, or none.
# ---------------------------------------------------------------------------

_UNWRITABLE_PROMPT_FILES = '_wd_write_prompt_files() { _wd_prompt_write_error="no space left on device"; return 1; }'
_FIRST_CALL_SET_UPS = {
    "prompt-files-written": "",
    "prompt-files-unwritable": _UNWRITABLE_PROMPT_FILES,
    "prompt-too-large-for-argv": f"{_UNWRITABLE_PROMPT_FILES}\n_WD_PROMPT_ARGV_FALLBACK_LIMIT=1",
    "hand-over-unbuilt": """eval "_real_$(declare -f pp_run_ops)"
pp_run_ops() {
  [[ "$1 ${2:-}" != "pgai_agent_kanban.lib.dispatch_prompt handover" ]] || { echo "hand-over unavailable"; return 1; }
  _real_pp_run_ops "$@"
}""",
}


def _first_call_argv_session_id(dispatch: _Dispatch) -> str | None:
    """The --session-id of the stub's first call; None when it holds none or never ran."""
    argv_file = dispatch.control / "call-1-argv.txt"
    if not argv_file.exists():
        return None
    values = [line.split("=", 1)[1] for line in argv_file.read_text(encoding="utf-8").splitlines()]
    return values[values.index("--session-id") + 1] if "--session-id" in values else None


@pytest.mark.parametrize("budget", [0, 60], ids=["direct", "watchdog"])
@pytest.mark.parametrize("set_up", list(_FIRST_CALL_SET_UPS), ids=list(_FIRST_CALL_SET_UPS))
def test_the_dispatched_record_names_the_first_calls_own_session_or_none(
    tmp_path: pathlib.Path, set_up: str, budget: int
) -> None:
    dispatch = _Dispatch(tmp_path)
    set_stub_session_records(dispatch.control)

    dispatch.run(f"{_FIRST_CALL_SET_UPS[set_up]}\n{_ledger_span_body(dispatch)}", budget=budget)

    dispatched, returned = dispatch.ledger()
    argv_id = _first_call_argv_session_id(dispatch)
    assert dispatched["session_id"] == argv_id == returned["session_ids"][0], (dispatched, returned)
    sessions = dispatch.session_ids() if dispatch.sessions_file.exists() else []
    log_text = dispatch.log_text()
    if set_up == "prompt-files-written":
        assert argv_id and sessions == [argv_id], "the normal path's id is the one its session ids file holds"
        assert "reserved session id" not in log_text
    else:
        assert argv_id is None and sessions == [], "no session holds an id when the first call runs under none"
        assert "does not run under its reserved session id" in log_text, log_text
    if set_up in ("prompt-too-large-for-argv", "hand-over-unbuilt"):
        assert not (dispatch.control / "call-1-argv.txt").exists(), "the call fails without starting the CLI"


# ---------------------------------------------------------------------------
# Codex: the stream's thread id is the session id; nothing is recovered.
# ---------------------------------------------------------------------------

_EARLIER_CODEX_USAGE = {"input_tokens": 7, "output_tokens": 3, "cache_read_input_tokens": 2}
_FLAT_TOTALS = ("input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")


def _seed_earlier_codex_call(dispatch: _Dispatch) -> dict:
    """A flat tokens.json holding one earlier, captured Codex call; returns the file."""
    token_capture.write_tokens_record(
        _EARLIER_CODEX_USAGE,
        dispatch.task_dir / "artifacts" / "tokens.json",
        dispatch.model,
        "codex",
        "coder",
        5,
        session_id="earlier-thread",
        exit_code=0,
    )
    return dispatch.tokens


def _ledger_span_body(dispatch: _Dispatch) -> str:
    text = _DRIVER_INVOKE.read_text(encoding="utf-8")
    span = text[text.index("# DISPATCH-LEDGER-BEGIN") : text.index("# DISPATCH-LEDGER-END")]
    return f"""source scripts/lib/overwatch_protocol.sh
ACTIVE_PROVIDER={dispatch.provider}; agent_exit=''
_run_ledger_span() {{
{span}
}}
_run_ledger_span
echo "TASK_KILLED=${{_task_killed}}"
"""


def test_a_codex_call_records_its_thread_id_with_null_turns_and_lifetime_split(tmp_path: pathlib.Path) -> None:
    dispatch = _Dispatch(tmp_path, "codex")

    dispatch.run(_ledger_span_body(dispatch))

    thread_id = stub_thread_id(1)
    dispatched, returned = dispatch.ledger()
    assert dispatched["session_id"] is None, "a thread id exists only once the stream starts"
    assert returned["session_ids"] == [thread_id]
    tokens = dispatch.tokens
    [entry] = tokens["dispatches"]
    assert (entry["session_id"], entry["provider"]) == (thread_id, "codex")
    [line] = dispatch.sessions_file.read_text(encoding="utf-8").splitlines()
    assert line.split("\t")[0] == entry["session_id"], "the Codex line names the session tokens.json names"
    assert (entry["exit_code"], entry["killed"], entry["cost_source"]) == (0, False, "estimated")
    unknown_to_codex = ("turns", "cache_write_5m", "cache_write_1h")
    for part in token_capture.DISPATCH_PARTS:
        assert [entry[part][field] for field in unknown_to_codex] == [None, None, None], part
    rates = _PRICING["providers"]["codex"]["models"][_CODEX_MODEL]
    carried = {
        "input": STUB_USAGE["input_tokens"],
        "output": STUB_USAGE["output_tokens"],
        "cache_read": STUB_USAGE["cached_input_tokens"],
    }
    expected_cost = (
        carried["input"] * rates["input_per_1m"]
        + carried["output"] * rates["output_per_1m"]
        + carried["cache_read"] * rates["cache_read_per_1m"]
    ) / 1_000_000
    role_agent = entry[token_capture.OWN_USAGE_PART]
    assert token_capture.OWN_USAGE_PART == "role_agent"
    assert {field: role_agent[field] for field in carried} == carried
    assert role_agent["cost_usd"] == pytest.approx(expected_cost) and expected_cost > 0
    for part in ("wrapper", "other_agents"):
        assert {field: entry[part][field] for field in (*carried, "cost_usd")} == {
            "input": 0,
            "output": 0,
            "cache_read": 0,
            "cost_usd": 0.0,
        }, part
    assert "captured" not in tokens
    assert [tokens[key] for key in _FLAT_TOTALS] == [
        STUB_USAGE["input_tokens"],
        STUB_USAGE["output_tokens"],
        STUB_USAGE["cached_input_tokens"],
        0,
    ], "Codex tokens are the flat totals of the stream's turn.completed usage"
    assert "total_cost_usd" not in tokens
    assert "token capture status: success" in dispatch.log_text()


def test_a_codex_stream_naming_no_session_leaves_an_unknown_line_every_reader_parses(tmp_path: pathlib.Path) -> None:
    dispatch = _Dispatch(tmp_path, "codex")
    set_stub_mode(dispatch.control, "no-thread")

    dispatch.run(_ledger_span_body(dispatch))

    [line] = dispatch.sessions_file.read_text(encoding="utf-8").splitlines()
    session_id, started = line.split("\t")
    assert session_id == "unknown" and started, line
    [entry] = dispatch.tokens["dispatches"]
    assert entry["session_id"] is None and entry["exit_code"] == 0
    assert dispatch.ledger()[1]["session_ids"] == [None]
    log_text = dispatch.log_text()
    assert "named no session id; this call's line in" in log_text and "WARNING" not in log_text, log_text
    tokens_json = dispatch.task_dir / "artifacts" / "tokens.json"
    assert token_capture.unmerged_session_ids(dispatch.sessions_file, tokens_json) == []
    assert token_capture.unmerged_session_ids(dispatch.sessions_file, tokens_json, call_ids=[""]) == []
    leftover = token_capture.unmerged_session_ids(dispatch.sessions_file, tokens_json, call_ids=[])
    assert [sid for sid, _seconds in leftover] == [""], "an unknown line no capture accounts for is an id-less call"


def test_a_codex_stream_that_fails_to_parse_still_merges_an_entry(tmp_path: pathlib.Path) -> None:
    dispatch = _Dispatch(tmp_path, "codex")
    earlier = _seed_earlier_codex_call(dispatch)
    set_stub_mode(dispatch.control, "unparseable")

    dispatch.run("_wd_run_provider_and_capture_tokens")

    tokens = dispatch.tokens
    first, entry = tokens["dispatches"]
    assert first == earlier["dispatches"][0]
    assert (entry["session_id"], entry["exit_code"], entry["cost_source"]) == (stub_thread_id(1), 0, "none")
    assert tokens["captured"] is False and tokens["reason"].startswith("cannot parse the codex usage block")
    assert [tokens[key] for key in _FLAT_TOTALS] == [earlier[key] for key in _FLAT_TOTALS]
    assert tokens["invocations"] == 2
    assert "token capture status: INCOMPLETE" in dispatch.log_text()


@pytest.mark.parametrize(
    ("mode", "grace", "session_id", "exit_code"),
    [("hang", 20, stub_thread_id(1), 143), ("hang-ignore-term", 2, None, 137)],
    ids=["sigterm", "sigkill"],
)
def test_a_killed_codex_call_is_uncaptured_at_zero_cost_and_keeps_earlier_entries(
    tmp_path: pathlib.Path, mode: str, grace: int, session_id: str | None, exit_code: int
) -> None:
    dispatch = _Dispatch(tmp_path, "codex")
    earlier = _seed_earlier_codex_call(dispatch)
    set_stub_mode(dispatch.control, mode)
    set_stub_hang_seconds(dispatch.control, 120)

    stdout = dispatch.run(_ledger_span_body(dispatch), budget=3, grace=grace, timeout=90)

    assert "TASK_KILLED=true" in stdout, stdout
    tokens = dispatch.tokens
    first, entry = tokens["dispatches"]
    assert first == earlier["dispatches"][0]
    assert (entry["session_id"], entry["killed"], entry["exit_code"], entry["cost_source"]) == (
        session_id,
        True,
        exit_code,
        "none",
    )
    assert all(value is None for part in token_capture.DISPATCH_PARTS for value in entry[part].values())
    assert tokens["captured"] is False
    assert [tokens[key] for key in _FLAT_TOTALS] == [earlier[key] for key in _FLAT_TOTALS]
    assert "total_cost_usd" not in tokens, "a killed Codex call adds no cost"
    assert dispatch.ledger()[1]["session_ids"] == [session_id]
    if session_id is None:
        assert "a call with no session id (its stream was lost with it) merged" in dispatch.log_text()
    else:
        assert "no call in" in dispatch.log_text(), "the post-kill pass found the call already merged"
