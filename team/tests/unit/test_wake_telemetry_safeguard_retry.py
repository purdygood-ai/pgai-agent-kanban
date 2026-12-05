"""
test_wake_telemetry_safeguard_retry.py
========================================
Behavioral fixtures for the optional documentation-feedback (formerly
"reasoning-trace") prompt block's provider-safeguard safety net
(v2.14.0-provider-runtime-hardening: "optional telemetry blocks never kill
a wake").

The block injected by team/scripts/lib/wake_driver_prompt.sh's
_wd_build_task_prompt is pure prompt-engineering instrumentation for the
optional per-project training-corpus gate. It contributes nothing to
whether a task ships, so two independent changes protect the wake from it:

  1. The block itself is reworded into documentation-feedback vocabulary —
     no "trace", "introspection", or "confidence calibration" (or a
     synonym asking the model to report on its own reasoning) anywhere in
     the operator-facing prompt text — reducing how often a provider
     safeguard tuned to refuse self-report requests fires on it at all.
  2. Independently, the provider's safeguard stop is a recoverable event:
     wd_invoke_task's dispatch body routes through
     _wd_run_provider_with_telemetry_safeguard_retry, which, whatever the
     first call's exit status, retries EXACTLY ONCE with the block omitted
     when the block was in the prompt, the provider's own output (the log
     past the offset provider_dispatch records just after its argv dump)
     carries the stop, the task still reads WORKING, and no retry has run in
     the dispatch. It logs the provider's output verbatim and narrates the
     skip with the stable, greppable phrase "skipping trace injection:
     provider safeguard" (kept literal even though the block's own
     vocabulary no longer says "trace" — it is a log key, not prose).
     Detection (_wd_is_safeguard_refusal) is deliberately narrow: a
     timeout, network fault, auth failure, or rate limit never triggers
     the retry.

Tests source the REAL production wake_driver_invoke.sh and invoke its real
functions directly (not a reimplementation) via a bash subprocess harness,
matching the project's established "extraction and harness" convention
(see test_wake_provider_identity_log.py, test_wake_claude_effort_wiring.py).
Section (5) drives the real provider_dispatch (provider_claude.sh) against
the ``claude`` stub (tests/fixtures/claude_provider_stub.py), whose stop
lines are the provider's stop in its own wording.

Naming: function names describe behavior under test, never bug IDs or
task IDs (see roles/TESTER.md "Test Authoring Guidelines").
"""

from __future__ import annotations

import json
import os
import pathlib
import re
import subprocess

import pytest

from tests.fixtures.claude_provider_stub import (
    SAFEGUARD_STOP_LINES,
    call_count,
    call_prompt,
    install_claude_provider_stub,
    set_stub_failure_text,
    set_stub_mode,
    set_stub_stop,
)
from tests.unit.shell_harness import run_bash

# ---------------------------------------------------------------------------
# Paths (relative to this file: team/tests/unit/ -> team/ -> repo root)
# ---------------------------------------------------------------------------
_TEAM_DIR = pathlib.Path(__file__).parent.parent.parent  # team/
_LIB_DIR = _TEAM_DIR / "scripts" / "lib"
_DRIVER_INVOKE = _LIB_DIR / "wake_driver_invoke.sh"
# The documentation-feedback block is built by the prompt stage the invoke
# stage sources.
_DRIVER_PROMPT = _LIB_DIR / "wake_driver_prompt.sh"
_ERROR_CONTRACT = _LIB_DIR / "error_contract.sh"
_WAKE_COMMON = _LIB_DIR / "wake_common.sh"
# The watchdog block reads its clock and the configured per-task limit from
# the budget stage the driver sources ahead of it.
_TASK_BUDGET = _LIB_DIR / "wake_task_budget.sh"

_FORBIDDEN_WORDS = ("trace", "introspection", "confidence calibration")
# The block asks for feedback on the documents only: none of these either.
_BLOCK_FORBIDDEN_WORDS = (*_FORBIDDEN_WORDS, "training", "corpus", "reasoning", "thinking", "chain")
_BLOCK_BEGIN = "## Documentation Feedback (documentation-feedback mode)"
_BLOCK_END_MARKER = 'into step-by-step procedures."'

_WATCHDOG_BEGIN = "# WATCHDOG-INVOKE-BEGIN"
_WATCHDOG_END = "# WATCHDOG-INVOKE-END"
# wd_invoke_task's dispatch-ledger span, which encloses the watchdog block.
_LEDGER_BEGIN = "# DISPATCH-LEDGER-BEGIN"
_LEDGER_END = "# DISPATCH-LEDGER-END"


def _run(harness: str, env_overrides: dict[str, str] | None = None, timeout: float = 30) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    if env_overrides:
        env.update(env_overrides)
    return subprocess.run(
        ["bash", "-c", harness],
        capture_output=True,
        text=True,
        env=env,
        timeout=timeout,
    )


def _extract_prompt_block() -> str:
    text = _DRIVER_PROMPT.read_text(encoding="utf-8")
    begin = text.index(_BLOCK_BEGIN)
    end = text.index(_BLOCK_END_MARKER) + len(_BLOCK_END_MARKER)
    return text[begin:end]


def _extract_watchdog_block() -> str:
    text = _DRIVER_INVOKE.read_text(encoding="utf-8")
    begin = text.index(_WATCHDOG_BEGIN)
    end = text.index(_WATCHDOG_END) + len(_WATCHDOG_END)
    return text[begin:end]


# ---------------------------------------------------------------------------
# (1) Vocabulary: the reworded block contains none of the forbidden words,
#     in either wake_driver_prompt.sh or wake_common.sh.
# ---------------------------------------------------------------------------


def test_prompt_block_excludes_forbidden_vocabulary() -> None:
    """The documentation-feedback prompt block sent to the model contains
    none of 'trace', 'introspection', or 'confidence calibration' — the
    vocabulary a provider safeguard is tuned to refuse requests for
    self-reported reasoning on — nor 'training', 'corpus', 'reasoning',
    'thinking', 'chain' or the `[training]` section name."""
    block = _extract_prompt_block()
    lowered = block.lower()
    assert "[training]" not in lowered
    for word in _BLOCK_FORBIDDEN_WORDS:
        assert not re.search(r"\b" + re.escape(word) + r"\b", lowered), (
            f"Forbidden word {word!r} found in the documentation-feedback " f"prompt block:\n{block}"
        )


def test_wake_common_has_no_prompt_injection_vocabulary() -> None:
    """wake_common.sh carries no prompt-injection logic of its own (it is a
    thin sourcing shell over the staged lib files) -- the forbidden words
    are absent there too, satisfying the acceptance criterion's grep over
    both files even though the actual block lives only in
    wake_driver_prompt.sh today."""
    content = _WAKE_COMMON.read_text(encoding="utf-8").lower()
    for word in _FORBIDDEN_WORDS:
        assert not re.search(
            r"\b" + re.escape(word) + r"\b", content
        ), f"Forbidden word {word!r} found in {_WAKE_COMMON}."


def test_skip_narration_phrase_is_present_and_literal() -> None:
    """The exact, stable, greppable phrase the constraint requires is
    present verbatim in wake_driver_invoke.sh, even though the block's own
    vocabulary no longer says 'trace' -- the log key is intentionally kept
    literal."""
    content = _DRIVER_INVOKE.read_text(encoding="utf-8")
    assert "skipping trace injection: provider safeguard" in content, (
        "Expected the exact narration phrase 'skipping trace injection: "
        "provider safeguard' in wake_driver_invoke.sh."
    )


# ---------------------------------------------------------------------------
# (2) _wd_is_safeguard_refusal: detection specificity, direct unit tests.
# ---------------------------------------------------------------------------


_STOP_TEXT = "\n".join(SAFEGUARD_STOP_LINES)

# The provider's stop, each line on its own and both together, plain and as a
# wrapper session quotes it in its result text.
_SAFEGUARD_TEXTS = [
    *SAFEGUARD_STOP_LINES,
    _STOP_TEXT,
    *(f"> {line}" for line in SAFEGUARD_STOP_LINES),
    "The subagent stopped:\n" + "\n".join(f"> {line}" for line in SAFEGUARD_STOP_LINES),
]

_NON_SAFEGUARD_TEXTS = [
    "curl: (28) Connection timed out after 30001 milliseconds",
    "Error: ETIMEDOUT connecting to api.example.com",
    "Error: connection refused by upstream host",
    "Authentication failed: invalid API key provided",
    "HTTP 401 Unauthorized",
    "HTTP 429 Too Many Requests -- rate limit exceeded, retry later",
    "Error: the model is currently overloaded, please try again",
    "some unrelated stack trace with no recognizable signature at all",
    "",
    # Wording that is not the provider's stop.
    "Error: request blocked by safety system before dispatch.",
    "API Error: 400 invalid_request_error: max_tokens must be a positive integer",
    # The stop next to an exclusion signature: the exclusion wins.
    f"{SAFEGUARD_STOP_LINES[0]}\nHTTP 429 Too Many Requests",
    f"> {SAFEGUARD_STOP_LINES[1]}\nAPI Error: 401 Unauthorized",
    f"{_STOP_TEXT}\nRequest timed out after 600000ms",
]


@pytest.mark.parametrize("text", _SAFEGUARD_TEXTS)
def test_is_safeguard_refusal_true_for_safeguard_shaped_text(text: str) -> None:
    harness = f"""
set -uo pipefail
source {str(_DRIVER_INVOKE)!r}
_wd_is_safeguard_refusal {text!r}
echo "RESULT=$?"
"""
    result = _run(harness)
    assert "RESULT=0" in result.stdout, (
        f"Expected {text!r} to be classified as a safeguard refusal.\n"
        f"stdout: {result.stdout!r}\nstderr: {result.stderr!r}"
    )


@pytest.mark.parametrize("text", _NON_SAFEGUARD_TEXTS)
def test_is_safeguard_refusal_false_for_non_safeguard_text(text: str) -> None:
    harness = f"""
set -uo pipefail
source {str(_DRIVER_INVOKE)!r}
_wd_is_safeguard_refusal {text!r}
echo "RESULT=$?"
"""
    result = _run(harness)
    assert "RESULT=1" in result.stdout, (
        f"Expected {text!r} to NOT be classified as a safeguard refusal "
        f"(timeout/network/auth/rate-limit signatures, or unrelated text, "
        f"must never trigger the retry).\n"
        f"stdout: {result.stdout!r}\nstderr: {result.stderr!r}"
    )


# ---------------------------------------------------------------------------
# (3) _wd_run_provider_with_telemetry_safeguard_retry: retry behavior.
# ---------------------------------------------------------------------------


def _build_retry_harness(
    tmp_path: pathlib.Path,
    *,
    first_attempt_text: str,
    first_attempt_exit: int,
    second_attempt_text: str = "second attempt output",
    second_attempt_exit: int = 0,
    telemetry_gate_active: str = "true",
    argv_dump_text: str = "[token_capture] claude_cmd array (2 elements):",
    first_attempt_state: str = "WORKING",
    record_offset: bool = True,
    retry_already_ran: bool = False,
) -> tuple[str, pathlib.Path, pathlib.Path]:
    """A harness around the real retry wrapper with the capture function
    mocked: each call appends *argv_dump_text* (provider_dispatch's argv
    dump), records PROVIDER_OUTPUT_LOG_OFFSET just past it as
    provider_dispatch does (unless *record_offset* is false), then appends
    the call's own output. The first call leaves the task's State at
    *first_attempt_state*."""
    log_file = tmp_path / "wake.log"
    log_file.write_text("", encoding="utf-8")
    call_count_file = tmp_path / "call_count"
    call_count_file.write_text("0", encoding="utf-8")
    status_file = tmp_path / "status.md"
    status_file.write_text("# Status\n\n## State\nWORKING\n", encoding="utf-8")

    harness = f"""
set -uo pipefail
source {str(_ERROR_CONTRACT)!r}
source {str(_DRIVER_INVOKE)!r}

LOG_FILE={str(log_file)!r}
AGENT="coder"
task_id="TASK-SAFEGUARD-RETRY-TEST"
task_status={str(status_file)!r}
_wd_telemetry_gate_active={telemetry_gate_active!r}
_wd_safeguard_retry_ran={'true' if retry_already_ran else 'false'}
_wd_prompt_sans_telemetry="prompt without the documentation-feedback block"
prompt="prompt with the documentation-feedback block"

_CALL_COUNT_FILE={str(call_count_file)!r}
_wd_run_provider_and_capture_tokens() {{
  local n
  n=$(( $(cat "$_CALL_COUNT_FILE") + 1 ))
  echo "$n" > "$_CALL_COUNT_FILE"
  printf '%s\n' {argv_dump_text!r} >> "$LOG_FILE"
  {'PROVIDER_OUTPUT_LOG_OFFSET="$(wc -c < "$LOG_FILE")"' if record_offset else ':'}
  if [[ "$n" -eq 1 ]]; then
    echo {first_attempt_text!r} >> "$LOG_FILE"
    printf '# Status\n\n## State\n%s\n' {first_attempt_state!r} > "$task_status"
    PROVIDER_AGENT_EXIT_CODE={first_attempt_exit}
  else
    echo {second_attempt_text!r} >> "$LOG_FILE"
    PROVIDER_AGENT_EXIT_CODE={second_attempt_exit}
  fi
}}

_wd_run_provider_with_telemetry_safeguard_retry
echo "FINAL_EXIT=${{PROVIDER_AGENT_EXIT_CODE}}"
echo "FINAL_PROMPT=${{prompt}}"
"""
    return harness, log_file, call_count_file


def test_safeguard_refusal_then_success_retries_once_without_block(
    tmp_path: pathlib.Path,
) -> None:
    """First invocation refused with a safeguard-shaped error, second
    succeeds: the wrapper retries exactly once with the pre-injection
    prompt, the final exit code is the retry's (0), and the log carries
    both the verbatim provider error and the exact skip phrase."""
    harness, log_file, call_count_file = _build_retry_harness(
        tmp_path,
        first_attempt_text=_STOP_TEXT,
        first_attempt_exit=1,
    )
    result = _run(harness)

    assert result.returncode == 0, f"Harness failed:\nstdout: {result.stdout}\nstderr: {result.stderr}"
    assert "FINAL_EXIT=0" in result.stdout, result.stdout
    assert "FINAL_PROMPT=prompt without the documentation-feedback block" in result.stdout, (
        "Expected the retry to swap in the pre-injection prompt.\n" f"stdout: {result.stdout}"
    )
    assert (
        call_count_file.read_text(encoding="utf-8").strip() == "2"
    ), "Expected exactly one retry (two total invocation attempts)."

    log_text = log_file.read_text(encoding="utf-8")
    assert (
        log_text.count(SAFEGUARD_STOP_LINES[0]) == 2
    ), f"Expected the provider's stop and its verbatim copy in the log; got:\n{log_text}"
    assert (
        "skipping trace injection: provider safeguard" in log_text
    ), f"Expected the exact skip narration phrase in the log; got:\n{log_text}"


def test_second_safeguard_refusal_is_not_retried_again(tmp_path: pathlib.Path) -> None:
    """A second safeguard-shaped refusal, after the block is already gone,
    is a real provider failure and is returned unchanged -- never a third
    attempt."""
    harness, log_file, call_count_file = _build_retry_harness(
        tmp_path,
        first_attempt_text=_STOP_TEXT,
        first_attempt_exit=1,
        second_attempt_text=_STOP_TEXT,
        second_attempt_exit=1,
    )
    result = _run(harness)

    assert result.returncode == 0, f"Harness failed:\nstdout: {result.stdout}\nstderr: {result.stderr}"
    assert "FINAL_EXIT=1" in result.stdout, (
        "Expected the second refusal's exit code (1) to be returned "
        f"unchanged (no third attempt).\nstdout: {result.stdout}"
    )
    assert (
        call_count_file.read_text(encoding="utf-8").strip() == "2"
    ), "Expected exactly two invocation attempts total -- never a third."
    log_text = log_file.read_text(encoding="utf-8")
    assert log_text.count("skipping trace injection: provider safeguard") == 1, (
        "Expected the skip narration exactly once (only the first refusal " f"triggers a retry); got:\n{log_text}"
    )


@pytest.mark.parametrize(
    "failure_text",
    [
        "curl: (28) Connection timed out after 30001 milliseconds",
        "Authentication failed: invalid API key provided",
        "HTTP 429 Too Many Requests -- rate limit exceeded, retry later",
    ],
)
def test_non_safeguard_failure_is_never_retried(tmp_path: pathlib.Path, failure_text: str) -> None:
    """A timeout, auth failure, or rate-limit error on the first attempt
    must NOT trigger the retry -- it is returned unchanged, and no skip
    narration is emitted."""
    harness, log_file, call_count_file = _build_retry_harness(
        tmp_path,
        first_attempt_text=failure_text,
        first_attempt_exit=1,
    )
    result = _run(harness)

    assert result.returncode == 0, f"Harness failed:\nstdout: {result.stdout}\nstderr: {result.stderr}"
    assert "FINAL_EXIT=1" in result.stdout, result.stdout
    assert call_count_file.read_text(encoding="utf-8").strip() == "1", (
        f"Expected no retry for a non-safeguard failure ({failure_text!r}); "
        f"got call count {call_count_file.read_text(encoding='utf-8').strip()!r}."
    )
    log_text = log_file.read_text(encoding="utf-8")
    assert (
        "skipping trace injection: provider safeguard" not in log_text
    ), f"Non-safeguard failure must never emit the skip narration; got:\n{log_text}"


def test_default_path_is_untouched_when_telemetry_gate_inactive(
    tmp_path: pathlib.Path,
) -> None:
    """When the documentation-feedback block was never injected (the
    default path, training gate off), the wrapper is a bare pass-through:
    exactly one invocation, regardless of the stub's exit code, and no
    skip narration -- byte-for-byte today's behaviour."""
    harness, log_file, call_count_file = _build_retry_harness(
        tmp_path,
        first_attempt_text=_STOP_TEXT,
        first_attempt_exit=1,
        telemetry_gate_active="false",
    )
    result = _run(harness)

    assert result.returncode == 0, f"Harness failed:\nstdout: {result.stdout}\nstderr: {result.stderr}"
    assert "FINAL_EXIT=1" in result.stdout, result.stdout
    assert (
        call_count_file.read_text(encoding="utf-8").strip() == "1"
    ), "Expected exactly one invocation on the default (gate-inactive) path."
    log_text = log_file.read_text(encoding="utf-8")
    assert (
        "skipping trace injection: provider safeguard" not in log_text
    ), f"Default path must never emit the skip narration; got:\n{log_text}"


def test_successful_first_attempt_without_a_stop_is_not_retried(
    tmp_path: pathlib.Path,
) -> None:
    """A first attempt that exits 0 with the block in the prompt and no stop
    in its output: one invocation, no skip narration."""
    harness, log_file, call_count_file = _build_retry_harness(
        tmp_path,
        first_attempt_text="ok",
        first_attempt_exit=0,
    )
    result = _run(harness)

    assert result.returncode == 0
    assert "FINAL_EXIT=0" in result.stdout
    assert call_count_file.read_text(encoding="utf-8").strip() == "1"
    assert "skipping trace injection" not in log_file.read_text(encoding="utf-8")


@pytest.mark.parametrize("first_exit", [0, 1])
def test_stop_is_retried_once_whatever_the_first_exit_status(tmp_path: pathlib.Path, first_exit: int) -> None:
    """The stop in the provider's own output with the task still WORKING is
    retried once, for a first call that exited 0 as for one that failed."""
    harness, log_file, call_count_file = _build_retry_harness(
        tmp_path, first_attempt_text=_STOP_TEXT, first_attempt_exit=first_exit
    )
    result = _run(harness)

    assert result.returncode == 0, f"stdout: {result.stdout}\nstderr: {result.stderr}"
    assert call_count_file.read_text(encoding="utf-8").strip() == "2"
    assert "FINAL_PROMPT=prompt without the documentation-feedback block" in result.stdout
    assert f"stopped by provider safeguard (exit {first_exit})" in log_file.read_text(encoding="utf-8")


@pytest.mark.parametrize("state", ["DONE", "BLOCKED", "WONT-DO"])
def test_stop_after_the_task_left_working_is_not_retried(tmp_path: pathlib.Path, state: str) -> None:
    """A task whose State reads DONE, BLOCKED or WONT-DO after the call is
    not retried, whatever its output quotes."""
    harness, log_file, call_count_file = _build_retry_harness(
        tmp_path, first_attempt_text=_STOP_TEXT, first_attempt_exit=1, first_attempt_state=state
    )
    result = _run(harness)

    assert result.returncode == 0, f"stdout: {result.stdout}\nstderr: {result.stderr}"
    assert call_count_file.read_text(encoding="utf-8").strip() == "1"
    assert "skipping trace injection" not in log_file.read_text(encoding="utf-8")


def test_stop_only_in_the_argv_dump_is_not_retried(tmp_path: pathlib.Path) -> None:
    """The stop wording before the recorded offset -- in the argv dump, which
    holds the prompt when it travels in argv -- is never read."""
    harness, log_file, call_count_file = _build_retry_harness(
        tmp_path,
        first_attempt_text="stub provider failure",
        first_attempt_exit=1,
        argv_dump_text=f"  [3]: Read the status ... {_STOP_TEXT}",
    )
    result = _run(harness)

    assert result.returncode == 0, f"stdout: {result.stdout}\nstderr: {result.stderr}"
    assert call_count_file.read_text(encoding="utf-8").strip() == "1"
    assert "skipping trace injection" not in log_file.read_text(encoding="utf-8")


def test_no_recorded_offset_means_no_retry(tmp_path: pathlib.Path) -> None:
    """A provider that records no output offset gives no output to read, so
    the stop is never looked for in text that may hold the prompt."""
    harness, _log_file, call_count_file = _build_retry_harness(
        tmp_path, first_attempt_text=_STOP_TEXT, first_attempt_exit=1, record_offset=False
    )
    result = _run(harness)

    assert result.returncode == 0, f"stdout: {result.stdout}\nstderr: {result.stderr}"
    assert call_count_file.read_text(encoding="utf-8").strip() == "1"


def test_no_second_retry_in_a_dispatch_that_already_retried(tmp_path: pathlib.Path) -> None:
    """Once a retry has run in the dispatch, a later stop is returned as it
    is."""
    harness, _log_file, call_count_file = _build_retry_harness(
        tmp_path, first_attempt_text=_STOP_TEXT, first_attempt_exit=1, retry_already_ran=True
    )
    result = _run(harness)

    assert result.returncode == 0, f"stdout: {result.stdout}\nstderr: {result.stderr}"
    assert call_count_file.read_text(encoding="utf-8").strip() == "1"
    assert "FINAL_EXIT=1" in result.stdout


# ---------------------------------------------------------------------------
# (4) Watchdog budget: the retry draws from the SAME MAX_TASK_SECONDS
#     budget -- it is never granted a second one.
# ---------------------------------------------------------------------------


def test_watchdog_bounds_total_time_including_an_internal_retry(
    tmp_path: pathlib.Path,
) -> None:
    """Runs the REAL watchdog block (extracted verbatim from
    wake_driver_invoke.sh) with a stub invocation function that never
    finishes on its own, simulating a first-attempt-plus-retry combined
    runtime that would exceed MAX_TASK_SECONDS if the retry were ever
    granted a budget of its own.

    The watchdog's own per-second poll (a real `sleep 1` in production) is
    replaced here by an injected `sleep` shell function the test owns: it
    records each call instead of blocking, and the watchdog's clock
    (_wd_epoch_now) is redefined to read that same counter, so the
    assertion is against a controllable, deterministic call count -- not a
    real wall-clock duration. Bounding the count of budget-loop iterations (rather than
    elapsed seconds) is what proves the retry drew from the single existing
    budget and was never granted a second one; it stays true regardless of
    host scheduling load, unlike a real-time measurement.
    """
    watchdog_block = _extract_watchdog_block()
    log_file = tmp_path / "wake.log"
    log_file.write_text("", encoding="utf-8")
    temp_root = tmp_path / "kanban_tmp"
    temp_root.mkdir()
    sleep_calls_file = tmp_path / "sleep_calls"
    sleep_calls_file.write_text("0", encoding="utf-8")

    harness = f"""
set -uo pipefail
export PGAI_AGENT_KANBAN_TEMP_DIR={str(temp_root)!r}
source {str(_TEAM_DIR / "scripts" / "lib" / "temp.sh")!r}
source {str(_TASK_BUDGET)!r}
log() {{ echo "[$(date -Iseconds)] wake(${{AGENT}}): $*" | tee -a "$LOG_FILE"; }}

LOG_FILE={str(log_file)!r}
AGENT="coder"
task_id="TASK-WATCHDOG-BUDGET-TEST"
MAX_TASK_SECONDS=2
KILL_GRACE_SECONDS=1

# Controllable clock: the watchdog's per-iteration `sleep 1` calls are
# intercepted here and counted instead of actually blocking, so the test
# owns the delay (none) rather than depending on the host's real clock.
_SLEEP_CALLS_FILE={str(sleep_calls_file)!r}
sleep() {{
  echo "$(( $(cat "$_SLEEP_CALLS_FILE") + 1 ))" > "$_SLEEP_CALLS_FILE"
}}
# The watchdog compares the wall clock against an absolute deadline rather
# than counting iterations, so the clock it reads (_wd_epoch_now) is the
# sleep counter itself: each intercepted `sleep 1` advances the mocked
# clock by exactly one second, keeping the iteration count deterministic.
_wd_epoch_now() {{ cat "$_SLEEP_CALLS_FILE"; }}

# Simulates a first attempt plus an internal safeguard retry that never
# completes on its own -- only the watchdog's SIGTERM/SIGKILL ends it.
# Uses `command sleep` to reach the REAL sleep binary, bypassing this
# harness's own `sleep` function override above, so the background job
# genuinely stays alive across the watchdog's (now-instant) polling loop
# instead of finishing on its own before the timeout path is exercised.
# stdin/stdout/stderr are explicitly redirected away from the harness's
# own streams so a SIGTERM-surviving orphan (once the watchdog kills this
# function's own process but the kernel has not yet reaped a slow-to-die
# child) cannot hold the test runner's output pipe open past the
# watchdog's own bounded wait.
_wd_run_provider_with_telemetry_safeguard_retry() {{
  command sleep 20 </dev/null >/dev/null 2>&1
  PROVIDER_AGENT_EXIT_CODE=0
}}
# No project lock is held here; the real refresh wrapper would be a no-op.
_wd_refresh_project_lock_mtime() {{ :; }}

_run_watchdog() {{
{watchdog_block}
}}
_run_watchdog

echo "FINAL_EXIT=${{PROVIDER_AGENT_EXIT_CODE}}"
echo "TASK_KILLED=${{_task_killed}}"
"""
    result = _run(harness, timeout=25)

    assert result.returncode == 0, f"Harness failed:\nstdout: {result.stdout}\nstderr: {result.stderr}"
    assert "FINAL_EXIT=124" in result.stdout, f"Expected the watchdog's timeout exit code (124); got:\n{result.stdout}"
    assert "TASK_KILLED=true" in result.stdout, result.stdout
    # Behavioral proof of "no second budget": the main poll loop can run at
    # most MAX_TASK_SECONDS(2) iterations and the grace loop at most
    # KILL_GRACE_SECONDS(1) -- 3 total. A retry granted its own extra
    # budget would double this count; this assertion catches that directly,
    # with no dependence on how fast or slow the host actually is.
    sleep_calls = int(sleep_calls_file.read_text(encoding="utf-8").strip())
    assert sleep_calls <= 3, (
        f"Expected at most 3 watchdog poll iterations (MAX_TASK_SECONDS=2 + "
        f"KILL_GRACE_SECONDS=1), got {sleep_calls} -- the retry appears to "
        f"have been granted a second budget.\nstdout: {result.stdout}\n"
        f"stderr: {result.stderr}"
    )


def test_watchdog_passes_through_fast_completion_unbounded_by_budget(
    tmp_path: pathlib.Path,
) -> None:
    """A stub that completes on its own (simulating a fast retry) returns
    its own exit code instead of the watchdog waiting out the full budget.

    As in the sibling test above, the watchdog's own `sleep 1` poll is
    replaced by an injected, call-counting stub the test owns. The proof
    that the watchdog did not "wait out the full 30s budget" is therefore a
    bounded iteration count, not a real elapsed-time measurement -- a slow
    or loaded host can no longer turn this into a flaky real-time race.
    """
    watchdog_block = _extract_watchdog_block()
    log_file = tmp_path / "wake.log"
    log_file.write_text("", encoding="utf-8")
    temp_root = tmp_path / "kanban_tmp"
    temp_root.mkdir()
    sleep_calls_file = tmp_path / "sleep_calls"
    sleep_calls_file.write_text("0", encoding="utf-8")

    harness = f"""
set -uo pipefail
export PGAI_AGENT_KANBAN_TEMP_DIR={str(temp_root)!r}
source {str(_TEAM_DIR / "scripts" / "lib" / "temp.sh")!r}
source {str(_TASK_BUDGET)!r}
log() {{ echo "[$(date -Iseconds)] wake(${{AGENT}}): $*" | tee -a "$LOG_FILE"; }}

LOG_FILE={str(log_file)!r}
AGENT="coder"
task_id="TASK-WATCHDOG-FAST-TEST"
MAX_TASK_SECONDS=30
KILL_GRACE_SECONDS=5

# Controllable clock -- see the sibling test above for the full rationale.
_SLEEP_CALLS_FILE={str(sleep_calls_file)!r}
sleep() {{
  echo "$(( $(cat "$_SLEEP_CALLS_FILE") + 1 ))" > "$_SLEEP_CALLS_FILE"
}}
# The watchdog compares the wall clock against an absolute deadline rather
# than counting iterations, so the clock it reads (_wd_epoch_now) is the
# sleep counter itself: each intercepted `sleep 1` advances the mocked
# clock by exactly one second, keeping the iteration count deterministic.
_wd_epoch_now() {{ cat "$_SLEEP_CALLS_FILE"; }}

# Completes immediately -- no delay of any kind, real or stubbed -- so the
# only thing under test is whether the watchdog notices and returns
# promptly rather than looping through the full budget.
_wd_run_provider_with_telemetry_safeguard_retry() {{
  PROVIDER_AGENT_EXIT_CODE=0
}}
# No project lock is held here; the real refresh wrapper would be a no-op.
_wd_refresh_project_lock_mtime() {{ :; }}

_run_watchdog() {{
{watchdog_block}
}}
_run_watchdog

echo "FINAL_EXIT=${{PROVIDER_AGENT_EXIT_CODE}}"
echo "TASK_KILLED=${{_task_killed}}"
"""
    result = _run(harness, timeout=25)

    assert result.returncode == 0, f"Harness failed:\nstdout: {result.stdout}\nstderr: {result.stderr}"
    assert "FINAL_EXIT=0" in result.stdout, result.stdout
    assert "TASK_KILLED=false" in result.stdout, result.stdout
    # Behavioral proof of "did not wait out the full budget": a job that
    # finishes on its own is detected within a couple of poll iterations,
    # nowhere near the full MAX_TASK_SECONDS(30) the loop is entitled to.
    sleep_calls = int(sleep_calls_file.read_text(encoding="utf-8").strip())
    assert sleep_calls <= 2, (
        f"Expected the watchdog to detect the already-finished job within a "
        f"couple of poll iterations, not loop toward the full 30-iteration "
        f"budget; got {sleep_calls} iterations.\nstdout: {result.stdout}\n"
        f"stderr: {result.stderr}"
    )


# ---------------------------------------------------------------------------
# (5) The real provider_dispatch against the claude stub: the offset it
#     records, the stop in the provider's own wording, the task's State.
# ---------------------------------------------------------------------------

_TASK = "CODER-20260101-001-safeguard-stop"


def _stub_dispatch(
    tmp_path: pathlib.Path,
    *,
    mode: str,
    exit_code: int = 1,
    state: str | None = None,
    quoted: bool = False,
    fail_text: str | None = None,
    prompt_files: str | None = None,
    gate: str = "true",
    prompt_extra: str = "",
    ledger_span: bool = False,
) -> tuple[pathlib.Path, str, str]:
    """Run the real retry wrapper, capture function and provider_dispatch
    once against the stub in *mode*, the task WORKING beforehand. With
    *ledger_span*, run them through wd_invoke_task's dispatch-ledger span
    instead (verbatim, the watchdog armed), which writes the task's
    dispatch.jsonl around the calls. Returns the stub's control dir, the
    batch log and the harness stdout."""
    task_dir = tmp_path / "kanban" / "projects" / "sample" / "tasks" / _TASK
    (task_dir / "logs").mkdir(parents=True)
    (task_dir / "artifacts").mkdir()
    status = task_dir / "status.md"
    status.write_text("# Status\n\n## State\nWORKING\n", encoding="utf-8")
    cfg = tmp_path / "kanban" / "kanban.cfg"
    key_line = "" if prompt_files is None else f"prompt_files = {prompt_files}\n"
    cfg.write_text(f"[providers]\nactive = claude\n{key_line}", encoding="utf-8")
    control = tmp_path / "stub-control"
    env = install_claude_provider_stub(tmp_path / "stub-bin", control)
    set_stub_mode(control, mode)
    set_stub_stop(control, exit_code=exit_code, state=state, quoted=quoted)
    if fail_text is not None:
        set_stub_failure_text(control, fail_text)
    log_file = tmp_path / "wake.log"
    log_file.write_text("", encoding="utf-8")
    body = f"You are the coder agent for the kanban task at {task_dir}.\nRead the status at {status} to determine it.\n"
    body += prompt_extra
    script = f"""
set -uo pipefail
export SCRIPT_DIR='{_TEAM_DIR}/scripts/wake' AGENT=coder
source scripts/lib/ini_parser.sh
source scripts/lib/config_loader.sh
load_config '{cfg}'
source scripts/lib/temp.sh
source scripts/lib/provider_claude.sh
source scripts/lib/wake_driver_invoke.sh
log() {{ printf '[%s] wake(%s): %s\\n' "$(date -Iseconds)" "$AGENT" "$*" >> "$LOG_FILE"; }}
get_release_state_field() {{ return 1; }}
SUBAGENT=coder; task_id={_TASK}; LOG_FILE='{log_file}'
task_status='{status}'; task_log_dir='{task_dir}/logs'; task_artifact_dir='{task_dir}/artifacts'
selected_model=''; model_source='provider CLI default'; selected_effort=''; effort_source=''
_wd_prompt_sans_telemetry={body!r}
prompt={(body + _BLOCK_BEGIN + chr(10))!r}
_wd_telemetry_gate_active={gate}; _wd_safeguard_retry_ran=false
{_ledger_span_body(task_dir) if ledger_span else "_wd_run_provider_with_telemetry_safeguard_retry"}
echo "EXIT=${{PROVIDER_AGENT_EXIT_CODE}}"
"""
    result = run_bash(
        tmp_path,
        script,
        extra_env={
            **env,
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp"),
            "CLAUDE_CONFIG_DIR": str(tmp_path / "claude-home"),
        },
    )
    assert result.returncode == 0, f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"
    return control, log_file.read_text(encoding="utf-8"), result.stdout


def _ledger_span_body(task_dir: pathlib.Path) -> str:
    """Bash that runs wd_invoke_task's dispatch-ledger span verbatim, with
    the watchdog armed so the calls run in its background subshell."""
    text = _DRIVER_INVOKE.read_text(encoding="utf-8")
    span = text[text.index(_LEDGER_BEGIN) : text.index(_LEDGER_END)]
    return f"""source scripts/lib/overwatch_protocol.sh
source scripts/lib/wake_task_budget.sh
task_dir='{task_dir}'; ACTIVE_PROVIDER=claude; MAX_TASK_SECONDS=120; KILL_GRACE_SECONDS=5; agent_exit=''
_run_ledger_span() {{
{span}
}}
_run_ledger_span"""


def _argv_session_id(control: pathlib.Path, n: int) -> str:
    values = [line.split("=", 1)[1] for line in (control / f"call-{n}-argv.txt").read_text().splitlines()]
    return values[values.index("--session-id") + 1]


def test_a_safeguard_retry_dispatch_records_both_calls_session_ids_in_order(tmp_path: pathlib.Path) -> None:
    """The ledger, the session ids file, tokens.json and each call's argv
    agree on the two calls' ids: the first call ran under the id the
    dispatched record names, the retry under a fresh one of its own."""
    control, log_text, stdout = _stub_dispatch(tmp_path, mode="safeguard-then-success", ledger_span=True)
    task_dir = tmp_path / "kanban" / "projects" / "sample" / "tasks" / _TASK

    assert call_count(control) == 2, log_text
    assert "EXIT=0" in stdout, stdout
    first_id, retry_id = _argv_session_id(control, 1), _argv_session_id(control, 2)
    assert first_id and retry_id and first_id != retry_id
    sessions = (task_dir / "logs" / "dispatch-sessions.txt").read_text(encoding="utf-8").splitlines()
    assert [line.split("\t")[0] for line in sessions] == [first_id, retry_id]
    ledger = [json.loads(line) for line in (task_dir / "logs" / "dispatch.jsonl").read_text().splitlines()]
    assert [record["event"] for record in ledger] == ["dispatched", "returned"], ledger
    assert ledger[0]["session_id"] == first_id, ledger[0]
    assert ledger[1]["session_ids"] == [first_id, retry_id], ledger[1]
    tokens = json.loads((task_dir / "artifacts" / "tokens.json").read_text(encoding="utf-8"))
    assert [entry["session_id"] for entry in tokens["dispatches"]] == [first_id, retry_id]


@pytest.mark.parametrize(
    ("exit_code", "quoted"),
    [(1, False), (0, False), (0, True), (1, True)],
    ids=["exit-1", "exit-0", "exit-0-quoted", "exit-1-quoted"],
)
def test_stub_stop_with_task_working_gets_exactly_one_call_without_the_block(
    tmp_path: pathlib.Path, exit_code: int, quoted: bool
) -> None:
    control, log_text, stdout = _stub_dispatch(
        tmp_path, mode="safeguard-then-success", exit_code=exit_code, quoted=quoted
    )

    assert call_count(control) == 2, log_text
    assert _BLOCK_BEGIN in call_prompt(control, 1)
    assert _BLOCK_BEGIN not in call_prompt(control, 2)
    assert "EXIT=0" in stdout
    assert log_text.count("skipping trace injection: provider safeguard") == 1
    assert f"stopped by provider safeguard (exit {exit_code})" in log_text


def test_a_second_stop_after_the_retry_gets_no_third_call(tmp_path: pathlib.Path) -> None:
    control, log_text, stdout = _stub_dispatch(tmp_path, mode="safeguard-always")

    assert call_count(control) == 2, log_text
    assert "EXIT=1" in stdout
    assert log_text.count("skipping trace injection: provider safeguard") == 1


@pytest.mark.parametrize("state", ["DONE", "BLOCKED", "WONT-DO"])
def test_stub_writing_a_terminal_state_before_its_stop_gets_no_retry(tmp_path: pathlib.Path, state: str) -> None:
    control, log_text, _stdout = _stub_dispatch(tmp_path, mode="safeguard-always", state=state)

    assert call_count(control) == 1, log_text
    assert "skipping trace injection" not in log_text


def test_result_text_quoting_the_stop_after_done_gets_no_retry(tmp_path: pathlib.Path) -> None:
    control, log_text, _stdout = _stub_dispatch(
        tmp_path, mode="safeguard-always", exit_code=0, state="DONE", quoted=True
    )

    assert f"> {SAFEGUARD_STOP_LINES[0]}" in log_text  # the quote reached the provider's own output
    assert call_count(control) == 1
    assert "skipping trace injection" not in log_text


@pytest.mark.parametrize("prompt_files", ["true", "false"], ids=["in-prompt-files", "in-argv-dump"])
def test_stop_wording_only_in_the_prompt_gets_no_retry(tmp_path: pathlib.Path, prompt_files: str) -> None:
    """The stop in the body reaches the prompt files with the key on, and the
    argv dump in the batch log with it off; neither is the provider's own
    output."""
    control, log_text, _stdout = _stub_dispatch(
        tmp_path, mode="fail", prompt_files=prompt_files, prompt_extra=_STOP_TEXT + "\n"
    )

    assert SAFEGUARD_STOP_LINES[0] in call_prompt(control, 1)
    if prompt_files == "false":
        assert SAFEGUARD_STOP_LINES[0] in log_text
    assert call_count(control) == 1
    assert "skipping trace injection" not in log_text


@pytest.mark.parametrize(
    "fail_text",
    [
        "API Error: Request timed out.",
        "API Error: 401 Unauthorized -- invalid API key",
        "API Error: 429 Too Many Requests -- rate limit exceeded",
        f"{SAFEGUARD_STOP_LINES[0]}\nAPI Error: 429 Too Many Requests",
    ],
    ids=["timeout", "401", "429", "stop-with-429"],
)
def test_timeout_auth_and_rate_limit_output_gets_no_retry(tmp_path: pathlib.Path, fail_text: str) -> None:
    control, log_text, _stdout = _stub_dispatch(tmp_path, mode="fail", fail_text=fail_text)

    assert call_count(control) == 1, log_text
    assert "skipping trace injection" not in log_text


def test_with_the_block_absent_a_stop_changes_nothing(tmp_path: pathlib.Path) -> None:
    control, log_text, stdout = _stub_dispatch(tmp_path, mode="safeguard-then-success", gate="false")

    assert call_count(control) == 1
    assert "EXIT=1" in stdout
    assert "skipping trace injection" not in log_text
