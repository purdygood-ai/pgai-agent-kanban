"""
test_wake_exit_signal_stops_provider_group.py
==============================================
A wake stopped by SIGTERM or SIGHUP stops its provider's process group
before it releases any lock.

The wake runs the provider CLI in a process group of its own, under a wrapper
subshell that traps TERM to a no-op (team/scripts/lib/wake_driver_invoke.sh's
watchdog block), and exposes that group's id as
CLEANUP_ON_EXIT_PROCESS_GROUP. The exit trap wake_bootstrap.sh installs
(script_common.sh's cleanup_on_exit, on EXIT/SIGTERM/SIGINT/SIGHUP) stops
that group -- SIGTERM, KILL_GRACE_SECONDS, SIGKILL -- and only then runs the
pre-hook through which lock_provenance.sh releases every lock the wake holds.

Each scenario runs a stub wake: the REAL trap lines extracted from
wake_bootstrap.sh, the REAL script_common.sh and lock_provenance.sh, a lock
taken with the real pgai_lock_acquire, and the REAL watchdog block extracted
verbatim from wake_driver_invoke.sh, around a stub provider that only sleeps
-- one foreground sleeper and one double-forked grandchild, both inheriting
the lock descriptor, as a provider CLI does. Once both sleepers are up the
test signals the stub wake and asserts:
  * the wake exits;
  * no process of the provider group survives;
  * at the moment the lock-release hook ran, the provider group had no
    member left and the lock file was still in place -- the release came
    after the group was empty, never before;
  * the lock file is gone afterwards.

Scenarios: SIGTERM and SIGHUP with a provider that dies on SIGTERM, and
SIGTERM with a provider that ignores it (the SIGKILL-after-grace path).

A second, smaller stub -- script_common.sh and the same trap lines around a
``sleep`` loop -- checks the exit status: 143, 130 and 129 for SIGTERM,
SIGINT and SIGHUP with the cleanup run, while a normal exit, an ``exit N``
and a failing command under ``set -e`` keep their own status, and the usage
hook (CLEANUP_ON_EXIT_USAGE_HOOK) runs once, before the pre-hook, handed the
same status. Each waits on
a marker file the stub writes once its traps are in place, never on a fixed
sleep. The signalled stubs start with the default disposition for INT, TERM
and HUP whatever the test process inherited (a suite launched as a background
job inherits SIGINT ignored, which bash cannot trap), and their verdict rests
on the stub's own loop: a stub that keeps looping after the signal failed to
act on it, however slowly the host schedules it.

Every process a scenario starts is owned by the test: the stub wake runs in
its own session and the provider group's id is written to a file the moment
it is known; teardown SIGKILLs both groups whether or not the assertions
passed (docs/test-authoring-guidelines.md "Own every process your
subprocess starts"). All files live under pytest's tmp_path.
"""

from __future__ import annotations

import os
import pathlib
import re
import signal
import subprocess
import sys
import time

import pytest

_TEAM_DIR = pathlib.Path(__file__).resolve().parent.parent.parent  # team/
_LIB_DIR = _TEAM_DIR / "scripts" / "lib"
_BOOTSTRAP = _LIB_DIR / "wake_bootstrap.sh"
_DRIVER_INVOKE = _LIB_DIR / "wake_driver_invoke.sh"

_WATCHDOG_BEGIN = "# WATCHDOG-INVOKE-BEGIN"
_WATCHDOG_END = "# WATCHDOG-INVOKE-END"

# A per-task limit far beyond the scenario: the stop must come from the
# signal, never from the watchdog's own deadline.
_MAX_TASK_SECONDS = 600
_KILL_GRACE_SECONDS = 3
_STARTUP_TIMEOUT = 30
_EXIT_TIMEOUT = 4 * _KILL_GRACE_SECONDS + 30

# The sleep-loop stub appends a line to its tick file after every pass of its
# loop. A trapped signal ends the loop within the pass in flight, so this many
# passes after the signal mean the stub did not act on it.
_PASSES_PROVING_THE_SIGNAL_WAS_NOT_ACTED_ON = 3
# A backstop for a stub that neither exits nor makes progress: the host stopped
# running it altogether. It only bounds the test; it is never reached while the
# stub is scheduled at all, however slowly.
_NO_PROGRESS_BACKSTOP_SECONDS = 600

# Exec the stub with the default disposition for the signals the tests send.
# A signal ignored on entry cannot be trapped by a non-interactive bash, and a
# test process started as a background job (as the gated runner starts each
# suite) inherits SIGINT ignored.
_EXEC_WITH_DEFAULT_SIGNALS = (
    "import os, signal, sys\n"
    "for s in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):\n"
    "    signal.signal(s, signal.SIG_DFL)\n"
    "os.execvp(sys.argv[1], sys.argv[1:])\n"
)


def _bootstrap_trap_lines() -> str:
    """The exit-trap installation lines exactly as wake_bootstrap.sh writes them.

    The EXIT registration goes through lib/exit_trap.sh (``exit_trap_add
    cleanup_on_exit``) and each signal trap is a ``trap 'cleanup_on_exit
    <SIG>' <SIGNAL>`` line; all are taken, with the helper they need sourced
    first.
    """
    text = _BOOTSTRAP.read_text(encoding="utf-8")
    lines = re.findall(r"^\s*(?:trap\s+['\"]?cleanup_on_exit\b.*|exit_trap_add\s+cleanup_on_exit)\s*$", text, re.M)
    lines = [line.strip() for line in lines]
    assert any(
        line.startswith("exit_trap_add") for line in lines
    ), f"no 'exit_trap_add cleanup_on_exit' line found in {_BOOTSTRAP}"
    assert any(line.startswith("trap ") for line in lines), f"no 'trap cleanup_on_exit' line found in {_BOOTSTRAP}"
    return "\n".join([f"source {str(_LIB_DIR / 'exit_trap.sh')!r}", *lines])


def _watchdog_block() -> str:
    text = _DRIVER_INVOKE.read_text(encoding="utf-8")
    begin = text.index(_WATCHDOG_BEGIN)
    end = text.index(_WATCHDOG_END) + len(_WATCHDOG_END)
    return text[begin:end]


def _stub_provider(marker: str, *, ignore_sigterm: bool) -> str:
    """A provider stand-in that only sleeps; never a real provider call."""
    trap_line = (
        "trap '' TERM   # an ignored disposition survives exec: both sleepers ignore it" if ignore_sigterm else ""
    )
    return f"""#!/usr/bin/env bash
{trap_line}
( ( exec -a {marker}-grandchild sleep 600 ) & )
exec -a {marker}-foreground sleep 600
"""


def _harness(work: pathlib.Path, marker: str, *, ignore_sigterm: bool) -> str:
    stub = work / "stub-provider.sh"
    stub.write_text(_stub_provider(marker, ignore_sigterm=ignore_sigterm), encoding="utf-8")
    temp_root = work / "kanban_tmp"
    temp_root.mkdir()
    return f"""
set -uo pipefail
export PGAI_AGENT_KANBAN_TEMP_DIR={str(temp_root)!r}
source {str(_LIB_DIR / 'temp.sh')!r}
source {str(_LIB_DIR / 'wake_task_budget.sh')!r}
source {str(_LIB_DIR / 'script_common.sh')!r}
{_bootstrap_trap_lines()}

LOG_FILE={str(work / 'wake.log')!r}
AGENT="coder"
task_id="TASK-EXIT-SIGNAL-{marker}"
MAX_TASK_SECONDS={_MAX_TASK_SECONDS}
KILL_GRACE_SECONDS={_KILL_GRACE_SECONDS}
log() {{ echo "[$(date -Iseconds)] wake(${{AGENT}}): $*" >> "$LOG_FILE"; }}

# Registered BEFORE lock_provenance.sh is sourced, so that file chains it
# ahead of its own release (its "prior hook"): it records, at the moment the
# lock release begins, how many members the provider group still has and
# whether the lock file is still in place.
_record_release_moment() {{
  local pg members lock_present=no
  pg="$(cat {str(work / 'pgid')!r} 2>/dev/null)"
  members="$(ps -eo pgid=,stat= | awk -v g="$pg" '$1 == g && $2 !~ /^Z/' | wc -l)"
  [[ -e {str(work / 'repo.lock')!r} ]] && lock_present=yes
  echo "members=${{members}} lock_present=${{lock_present}}" >> {str(work / 'release_moment')!r}
}}
CLEANUP_ON_EXIT_PRE_HOOK=_record_release_moment
source {str(_LIB_DIR / 'lock_provenance.sh')!r}
pgai_lock_acquire {str(work / 'repo.lock')!r} wake-coder "$$" wake none REPO_LOCK_FD || exit 7

_wd_refresh_project_lock_mtime() {{ :; }}
_wd_run_provider_with_telemetry_safeguard_retry() {{
  echo "$BASHPID" > {str(work / 'pgid')!r}
  bash {str(stub)!r} </dev/null >/dev/null 2>&1
  PROVIDER_AGENT_EXIT_CODE=$?
}}

_run_watchdog() {{
{_watchdog_block()}
}}
_run_watchdog
echo "watchdog returned without a signal" >> "$LOG_FILE"
"""


def _group_members(pgid: int) -> list[str]:
    out = subprocess.run(["ps", "-eo", "pid=,pgid=,stat=,args="], capture_output=True, text=True, check=True).stdout
    return [
        line.strip()
        for line in out.splitlines()
        if len(line.split()) >= 3 and line.split()[1] == str(pgid) and not line.split()[2].startswith("Z")
    ]


def _marker_processes(marker: str) -> list[str]:
    out = subprocess.run(["pgrep", "-af", marker], capture_output=True, text=True).stdout
    return [line for line in out.splitlines() if "pgrep" not in line]


def _killpg(pgid: int) -> None:
    try:
        os.killpg(pgid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass


@pytest.mark.parametrize(
    ("sig", "ignore_sigterm"),
    [(signal.SIGTERM, False), (signal.SIGHUP, False), (signal.SIGTERM, True)],
    ids=["sigterm-cooperative-provider", "sighup-cooperative-provider", "sigterm-provider-ignores-term"],
)
def test_exit_signal_stops_the_provider_group_before_the_lock_is_released(
    tmp_path: pathlib.Path, sig: signal.Signals, ignore_sigterm: bool
) -> None:
    marker = f"wake-exit-stub-{sig.name.lower()}-{'deaf' if ignore_sigterm else 'coop'}-{os.getpid()}"
    script = tmp_path / "stub-wake.sh"
    script.write_text(_harness(tmp_path, marker, ignore_sigterm=ignore_sigterm), encoding="utf-8")
    pgid_file = tmp_path / "pgid"

    wake = subprocess.Popen(
        ["bash", str(script)],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
    )
    provider_pgid = 0
    try:
        deadline = time.monotonic() + _STARTUP_TIMEOUT
        while time.monotonic() < deadline:
            if pgid_file.is_file() and pgid_file.read_text(encoding="utf-8").strip().isdigit():
                provider_pgid = int(pgid_file.read_text(encoding="utf-8").strip())
            if provider_pgid and len(_marker_processes(marker)) >= 2:
                break
            if wake.poll() is not None:
                break
            time.sleep(0.2)
        assert (
            provider_pgid and len(_marker_processes(marker)) >= 2
        ), f"the stub provider never came up; wake rc={wake.poll()}\n{wake.stderr.read() if wake.poll() is not None else ''}"
        assert (tmp_path / "repo.lock").is_file(), "fixture precondition: the stub wake holds its lock"

        os.kill(wake.pid, sig)
        stdout, stderr = wake.communicate(timeout=_EXIT_TIMEOUT)
        assert wake.returncode == 128 + sig, f"a wake ended by {sig.name} exits 128+{int(sig)}\n{stderr}"

        survivors = _group_members(provider_pgid) + _marker_processes(marker)
        assert not survivors, f"processes of the provider group survived {sig.name} on the wake: {survivors}\n{stderr}"

        moments = (tmp_path / "release_moment").read_text(encoding="utf-8").splitlines()
        assert moments, f"the lock-release hook never ran\n{stderr}"
        assert moments[0] == "members=0 lock_present=yes", (
            f"when the lock release began the provider group must already be empty and the lock still "
            f"held; recorded {moments[0]!r}\n{stderr}"
        )
        assert not (tmp_path / "repo.lock").exists(), f"the lock must be released on the way out\n{stderr}"
        assert f"stopping process group {provider_pgid}" in stderr, stderr
        if ignore_sigterm:
            assert f"sending SIGKILL to the group" in stderr, stderr
        log_text = (tmp_path / "wake.log").read_text(encoding="utf-8")
        assert "watchdog returned without a signal" not in log_text, log_text
    finally:
        _killpg(wake.pid)
        if provider_pgid:
            _killpg(provider_pgid)
        if wake.poll() is None:
            wake.communicate(timeout=10)


def _sleep_loop_wake(work: pathlib.Path, body: str) -> pathlib.Path:
    """A stub wake: script_common.sh and wake_bootstrap.sh's real trap lines, then *body*.

    The cleanup's pre-hook appends the status it will exit with to
    ``cleanup_ran``; ``ready`` is written once the traps are in place.
    """
    script = work / "sleep-loop-wake.sh"
    script.write_text(
        f"""set -euo pipefail
source {str(_LIB_DIR / 'script_common.sh')!r}
{_bootstrap_trap_lines()}
_record_cleanup() {{ echo "$1" >> {str(work / 'cleanup_ran')!r}; }}
CLEANUP_ON_EXIT_PRE_HOOK=_record_cleanup
: > {str(work / 'ready')!r}
{body}
""",
        encoding="utf-8",
    )
    return script


def _passes(ticks: pathlib.Path) -> int:
    """How many loop passes the sleep-loop stub has recorded in *ticks*."""
    try:
        return len(ticks.read_text(encoding="utf-8").splitlines())
    except FileNotFoundError:
        return 0


def _wait_for_ready_or_exit(wake: subprocess.Popen, ready: pathlib.Path) -> None:
    """Return once *ready* exists or the stub exited; fail only if the host never ran it."""
    started = time.monotonic()
    while not ready.exists() and wake.poll() is None:
        if time.monotonic() - started > _NO_PROGRESS_BACKSTOP_SECONDS:
            pytest.fail(
                f"the stub wake made no progress for {_NO_PROGRESS_BACKSTOP_SECONDS}s before setting its traps: "
                "the host did not run it, which says nothing about the trap"
            )
        time.sleep(0.05)


def _wait_for_exit_or_proof_it_ignored(wake: subprocess.Popen, ticks: pathlib.Path, sig: signal.Signals) -> str:
    """Wait for the signalled stub to exit and return its stderr.

    Fails when the stub's loop keeps passing after the signal -- the signal was
    not acted on -- which no amount of host load produces. The wall-clock bound
    applies only while the loop makes no progress at all.
    """
    at_signal = _passes(ticks)
    last_seen, last_progress = at_signal, time.monotonic()
    while wake.poll() is None:
        seen = _passes(ticks)
        if seen - at_signal >= _PASSES_PROVING_THE_SIGNAL_WAS_NOT_ACTED_ON:
            pytest.fail(
                f"the stub wake ran {seen - at_signal} more loop passes after {sig.name} and is still running: "
                f"{sig.name} was not acted on (a signal ignored when the wake started cannot be trapped)"
            )
        if seen != last_seen:
            last_seen, last_progress = seen, time.monotonic()
        elif time.monotonic() - last_progress > _NO_PROGRESS_BACKSTOP_SECONDS:
            pytest.fail(
                f"the stub wake neither exited nor made progress for {_NO_PROGRESS_BACKSTOP_SECONDS}s after "
                f"{sig.name}: the host did not run it, which says nothing about the trap"
            )
        time.sleep(0.05)
    return wake.communicate()[1]


@pytest.mark.parametrize(
    "sig",
    [signal.SIGTERM, signal.SIGINT, signal.SIGHUP],
    ids=["sigterm-exits-143", "sigint-exits-130", "sighup-exits-129"],
)
def test_a_wake_ended_by_a_signal_exits_128_plus_its_number_after_cleanup(
    tmp_path: pathlib.Path, sig: signal.Signals
) -> None:
    ticks = tmp_path / "ticks"
    script = _sleep_loop_wake(tmp_path, f"while :; do sleep 1; echo pass >> {str(ticks)!r}; done")
    wake = subprocess.Popen(
        [sys.executable, "-c", _EXEC_WITH_DEFAULT_SIGNALS, "bash", str(script)],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
    )
    try:
        _wait_for_ready_or_exit(wake, tmp_path / "ready")
        assert (tmp_path / "ready").exists(), f"the stub wake never set its traps; rc={wake.poll()}"

        os.kill(wake.pid, sig)
        stderr = _wait_for_exit_or_proof_it_ignored(wake, ticks, sig)

        expected = 128 + int(sig)
        assert wake.returncode == expected, f"{sig.name} must end the wake with {expected}\n{stderr}"
        ran = (tmp_path / "cleanup_ran").read_text(encoding="utf-8").split()
        assert ran and set(ran) == {str(expected)}, f"the cleanup must run, handed {expected}; recorded {ran}"
    finally:
        _killpg(wake.pid)
        if wake.poll() is None:
            wake.communicate(timeout=10)


@pytest.mark.parametrize(
    ("body", "expected"),
    [("exit 0", 0), ("exit 3", 3), ("false", 1), ("true", 0)],
    ids=["normal-exit", "explicit-exit-status", "failing-command-under-set-e", "falls-off-the-end"],
)
def test_a_wake_that_exits_on_its_own_keeps_its_own_status(tmp_path: pathlib.Path, body: str, expected: int) -> None:
    script = _sleep_loop_wake(tmp_path, body)
    done = subprocess.run(["bash", str(script)], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60)

    assert done.returncode == expected, done.stderr
    ran = (tmp_path / "cleanup_ran").read_text(encoding="utf-8").split()
    assert ran == [str(expected)], f"the EXIT-trap cleanup runs once, handed {expected}; recorded {ran}"


def test_the_usage_hook_runs_once_before_the_pre_hook_handed_the_signal_status(tmp_path: pathlib.Path) -> None:
    order = tmp_path / "order"
    ticks = tmp_path / "ticks"
    script = _sleep_loop_wake(
        tmp_path,
        f"""_record_usage() {{ echo "usage $1" >> {str(order)!r}; }}
_record_cleanup_order() {{ echo "pre-hook $1" >> {str(order)!r}; }}
CLEANUP_ON_EXIT_USAGE_HOOK=_record_usage
CLEANUP_ON_EXIT_PRE_HOOK=_record_cleanup_order
: > {str(tmp_path / 'hooks-set')!r}
while :; do sleep 1; echo pass >> {str(ticks)!r}; done""",
    )
    wake = subprocess.Popen(
        [sys.executable, "-c", _EXEC_WITH_DEFAULT_SIGNALS, "bash", str(script)],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
    )
    try:
        _wait_for_ready_or_exit(wake, tmp_path / "hooks-set")
        assert (tmp_path / "hooks-set").exists(), f"the stub wake never set its hooks; rc={wake.poll()}"

        os.kill(wake.pid, signal.SIGTERM)
        stderr = _wait_for_exit_or_proof_it_ignored(wake, ticks, signal.SIGTERM)

        assert wake.returncode == 143, stderr
        lines = order.read_text(encoding="utf-8").splitlines()
        assert lines[:2] == ["usage 143", "pre-hook 143"], lines
        assert lines.count("usage 143") == 1, f"the EXIT trap's re-entry must not run the usage hook again: {lines}"
    finally:
        _killpg(wake.pid)
        if wake.poll() is None:
            wake.communicate(timeout=10)

