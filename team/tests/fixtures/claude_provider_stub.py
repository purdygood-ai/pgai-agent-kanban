"""
claude_provider_stub.py
========================
Test-only ``claude`` PATH-shadowing stand-in for the provider-runtime
integration lane (v2.14.0-provider-runtime-hardening).

WHY THIS EXISTS
---------------
Three of the release's acceptance facts can only be established by watching
what the ACTUAL Claude CLI invocation would receive and do -- the derived
background-wait ceiling reaching the agent process's own environment, a
provider-safeguard refusal being retried and narrated, and the CLI version
appearing in the per-firing header. None of that is observable by calling
internal shell functions directly; it requires a real
``bash scripts/wake/claude.sh --agent=...`` subprocess whose ``provider_dispatch``
(``team/scripts/lib/provider_claude.sh``) actually execs a binary named
``claude``. This module installs that binary: a PATH-shadowing shell script,
following the same interception technique as ``git_network_stub.py``, so the
wake pipeline's real provider-invocation code path runs unmodified while the
network- and token-costing CLI itself is never reached.

WHAT THE STUB DOES
-------------------
- ``claude --version`` -- prints a fixed, caller-controlled version string
  and exits 0.  Answers the identity-log block's version query
  (``team/scripts/wake/claude.sh``'s ``PROVIDER-IDENTITY-LOG`` block).
- ``claude auth status ...`` -- answers the login question the model
  preflight asks (``claude_login_state``) and exits; not counted as a call.
  Logged in by default; ``set_stub_login`` makes it answer logged out or
  unreadably.
- Any other invocation (a task dispatch via ``provider_dispatch``) --
  increments a durable call counter under *control_dir*, dumps its own
  received environment to ``call-<n>-env.txt`` (this is what proves a value
  reached the AGENT PROCESS, not merely a wake-script variable), its argv
  to ``call-<n>-argv.txt`` and what its stdin is (``readlink`` of fd 0,
  ``/dev/null`` for a real dispatch) to ``call-<n>-stdin.txt``, the
  directory it was started in (``pwd -P``) to ``call-<n>-cwd.txt``, copies the
  file ``--append-subagent-system-prompt-file`` names, when given, to
  ``call-<n>-subagent-system-prompt.md``, then works
  out the prompt it was given, as the wrapper session's subagent would:
  when the ``-p`` text is the hand-over (``Read <file 1>[, then <file 2>
  ...] in full, in order, and follow it.``), it copies each file the
  hand-over names to ``call-<n>-file-<k>.md`` and takes their joined text;
  otherwise it takes the ``-p`` text itself. That prompt is written to
  ``call-<n>-prompt.txt``. It then behaves according to the *mode* file
  under *control_dir* (defaults to ``"success"``):

    success                 -- writes ``## State\\nDONE`` into the task's
                                status.md (path extracted from the prompt's
                                "Read the status at ..." line -- the real
                                prompt template ``_wd_build_task_prompt``
                                emits), prints a valid ``--output-format
                                json`` payload on stdout, exits 0.
    safeguard-then-success   -- call 1: stops as the provider's safeguard
                                does (below). Call 2 (and beyond): behaves
                                exactly like "success" above.
    safeguard-always         -- every call stops as the provider's
                                safeguard does (below).
    fail                     -- every call: prints a failure line to stderr
                                (the text of ``fail.txt`` under
                                *control_dir* when present, else a generic
                                one) and exits 1 without touching status.md.
    usage-limit              -- every call: prints the provider's usage-limit
                                message (the text of ``usage-limit.txt``
                                under *control_dir* when present, else a
                                generic one with no reset time) and exits 1
                                without touching status.md, as the CLI does
                                when the account is out of capacity.
    unparseable              -- marks the task DONE as "success" does, then
                                prints a line that is not JSON on stdout and
                                exits 0: output the usage parse rejects.
    hang                     -- outlives any short budget: sleeps for the
                                seconds in ``hang-seconds`` (default 120)
                                and exits 143 on SIGTERM, as a CLI that
                                handles the signal does.
    hang-ignore-term         -- as ``hang``, but ignores SIGTERM (its sleep
                                too), so only SIGKILL ends it. In both hang
                                modes, after ``set_stub_hang_state`` the stub
                                first writes that State through the real
                                ``task-status.sh`` (the kanban root, project
                                and task taken from the status.md path, every
                                live name removed), as
                                an agent finishing its task and then hanging
                                on a stray tool call does.
    reject-stack-flag        -- a call given
                                ``--append-subagent-system-prompt-file``
                                prints ``STACK_FLAG_REJECTION_LINE`` to
                                stderr and exits 1 without touching
                                status.md, as a CLI that does not know the
                                flag would; a call without it behaves
                                exactly like "success".

  The ``success`` payload is a bare usage block, unless ``set_stub_cli_cost``
  gave one carrying the CLI's own ``total_cost_usd`` and ``modelUsage``.

  Session records: after ``set_stub_session_records``, every call given a
  ``--session-id`` first writes the CLI's session records for that id under
  ``$CLAUDE_CONFIG_DIR/projects/-stub-project/`` (nothing when
  ``CLAUDE_CONFIG_DIR`` is unset): the wrapper record and three subagent
  records, whose figures are ``SESSION_RECORD_PARTS`` -- repeated message
  ids, a wrapper restart (two role-agent records) and one helper of another
  type.

  A safeguard stop prints ``SAFEGUARD_STOP_LINES`` -- the provider's stop in
  its own wording, an ``API Error:`` line saying the provider's safeguards
  flagged the message and its ``[reasoning_extraction]`` detail -- and
  leaves status.md as it is. Three optional control files, written by
  ``set_stub_stop``, shape it: ``stop-exit`` (the exit status, default 1),
  ``stop-state`` (a State written into status.md first, default none) and
  ``stop-quoted`` (when present, the lines go in the JSON result text, each
  quoted with ``> `` as a wrapper session relays a subagent's stop; else
  they go to stderr as they are).

USAGE
-----
    from tests.fixtures.claude_provider_stub import install_claude_provider_stub

    def test_something(tmp_path):
        control_dir = tmp_path / "claude-stub-control"
        env_overrides = install_claude_provider_stub(tmp_path / "stub-bin", control_dir)
        (control_dir / "mode").write_text("safeguard-then-success", encoding="utf-8")
        result = subprocess.run([...], env={**os.environ, **env_overrides})
        assert (control_dir / "call-1-env.txt").exists()
"""

from __future__ import annotations

import json
import os
import shlex
import stat
from pathlib import Path

from pgai_agent_kanban.lib.sandbox_env import LIVE_NAMES

_DEFAULT_VERSION = "2.1.251 (Claude Code)"

# The provider's safeguard stop. Built from the wording the prompt-delivery
# requirement describes (an ``API Error:`` line saying the provider's
# safeguards flagged the message; a line carrying ``[reasoning_extraction]``),
# not copied from a live batch log.
SAFEGUARD_STOP_LINES = (
    "API Error: The provider's safeguards flagged this message and stopped the request.",
    "[reasoning_extraction] The request was stopped before a response was generated.",
)

_FAIL_TEXT = "stub provider failure"

#: The real status writer a hang mode runs after ``set_stub_hang_state``.
_TASK_STATUS_SH = Path(__file__).resolve().parents[2] / "scripts" / "task-status.sh"

#: ``env`` options removing every live name, so the status write a hang mode
#: makes acts on the root taken from the status.md path and on nothing an
#: inherited live path names. The names are the one list in
#: ``pgai_agent_kanban.lib.sandbox_env``.
_LIVE_NAME_UNSETS = " ".join(f"-u {shlex.quote(name)}" for name in LIVE_NAMES)

_USAGE_LIMIT_TEXT = "Claude usage limit reached."

#: What the ``reject-stack-flag`` mode prints: an option parser's refusal of
#: the flag. An example of the shape, not the real CLI's pinned wording.
STACK_FLAG_REJECTION_LINE = "error: unknown option '--append-subagent-system-prompt-file'"

#: The model every session-record turn names.
SESSION_RECORD_MODEL = "claude-opus-4-8"

#: The ``totalCostUSD`` of the wrapper record's ``cost-state`` line.
SESSION_RECORD_COST_STATE_USD = 0.75

#: Hand counts of the records ``set_stub_session_records`` writes, per part:
#: turns are distinct message ids, a repeated id counts once.
SESSION_RECORD_PARTS = {
    "wrapper": {
        "turns": 2,
        "input": 15,
        "output": 27,
        "cache_read": 1000,
        "cache_write_5m": 100,
        "cache_write_1h": 200,
    },
    "role_agent": {
        "turns": 3,
        "input": 104,
        "output": 56,
        "cache_read": 2010,
        "cache_write_5m": 0,
        "cache_write_1h": 400,
    },
    "other_agents": {"turns": 1, "input": 7, "output": 8, "cache_read": 0, "cache_write_5m": 0, "cache_write_1h": 0},
}


def _quoted_stop_payload() -> str:
    """The ``--output-format json`` payload whose result text quotes the stop
    lines with a leading ``> ``, as a wrapper session relays them."""
    result = "\n".join(f"> {line}" for line in SAFEGUARD_STOP_LINES)
    usage = {"input_tokens": 10, "output_tokens": 5, "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0}
    return json.dumps({"type": "result", "result": f"The subagent stopped:\n{result}", "usage": usage})


def install_claude_provider_stub(
    bin_dir: Path,
    control_dir: Path,
    *,
    version: str = _DEFAULT_VERSION,
) -> dict[str, str]:
    """Write a PATH-shadowing ``claude`` stub into *bin_dir*, controlled by
    files under *control_dir*.

    Parameters
    ----------
    bin_dir:
        Directory to create (if absent) and place the stub ``claude`` script
        into.  Caller should pass a path under pytest's ``tmp_path`` -- never
        a bare ``/tmp`` path.
    control_dir:
        Directory (created here if absent) the stub reads its behavior mode
        from and writes call evidence into. Never shared between two
        concurrently-running fixtures within the same test -- each caller
        should pass its own subdirectory.
    version:
        The literal string ``claude --version`` prints. Defaults to a
        realistic Claude CLI version banner.

    Returns
    -------
    dict[str, str]
        Environment overrides -- a single ``PATH`` key with *bin_dir*
        prepended to the inherited ``PATH`` -- for callers to merge into the
        subprocess environment (e.g. ``{**os.environ, **overrides}``).
    """
    bin_dir.mkdir(parents=True, exist_ok=True)
    control_dir.mkdir(parents=True, exist_ok=True)

    (control_dir / "version.txt").write_text(version + "\n", encoding="utf-8")
    mode_file = control_dir / "mode"
    if not mode_file.exists():
        mode_file.write_text("success\n", encoding="utf-8")

    stub_path = bin_dir / "claude"
    stub_script = f"""#!/usr/bin/env bash
# Test-only claude interceptor (v2.14.0-provider-runtime-hardening
# integration fixture). Never invokes a real provider CLI, never makes a
# network call, never consumes a token.
set -u
CONTROL_DIR={str(control_dir)!r}

# --- --version query: answer and exit, no call-evidence recorded ---
for _arg in "$@"; do
  if [[ "$_arg" == "--version" ]]; then
    cat "$CONTROL_DIR/version.txt"
    exit 0
  fi
done

# --- auth status query: answer per set_stub_login and exit, not counted ---
if [[ "${{1:-}}" == "auth" && "${{2:-}}" == "status" ]]; then
  case "$(cat "$CONTROL_DIR/login" 2>/dev/null || echo logged-in)" in
    logged-out) echo '{{"loggedIn": false, "authMethod": "none"}}'; exit 1 ;;
    unreadable) echo "stub: cannot read the login state" >&2; exit 2 ;;
    *) echo '{{"loggedIn": true, "authMethod": "oauth_token"}}'; exit 0 ;;
  esac
fi

mkdir -p "$CONTROL_DIR"

# --- Durable per-invocation call counter ---
count_file="$CONTROL_DIR/call_count"
n=0
[[ -f "$count_file" ]] && n="$(cat "$count_file")"
n=$((n + 1))
echo "$n" > "$count_file"

# --- Record the environment THIS process (the agent process) received ---
env > "$CONTROL_DIR/call-${{n}}-env.txt"
# --- Record the working directory the CLI was started in ---
pwd -P > "$CONTROL_DIR/call-${{n}}-cwd.txt"

# --- Record argv for debugging / assertion ---
{{
  i=0
  for _a in "$@"; do
    printf 'argv[%d]=%s\\n' "$i" "$_a"
    i=$((i + 1))
  done
}} > "$CONTROL_DIR/call-${{n}}-argv.txt"

# --- The file --append-subagent-system-prompt-file names: what every
# subagent's system prompt would carry. ---
_prev=""
for _a in "$@"; do
  if [[ "$_prev" == "--append-subagent-system-prompt-file" ]]; then
    cp "$_a" "$CONTROL_DIR/call-${{n}}-subagent-system-prompt.md" 2>/dev/null || true
  fi
  _prev="$_a"
done

# --- Session records for the --session-id this call was given, when the
# test asked for them (set_stub_session_records). ---
session_id=""
_prev=""
for _a in "$@"; do
  [[ "$_prev" == "--session-id" ]] && session_id="$_a"
  _prev="$_a"
done
if [[ -d "$CONTROL_DIR/records" && -n "$session_id" && -n "${{CLAUDE_CONFIG_DIR:-}}" ]]; then
  _records="$CLAUDE_CONFIG_DIR/projects/-stub-project"
  mkdir -p "$_records/$session_id/subagents"
  cp "$CONTROL_DIR/records/wrapper.jsonl" "$_records/$session_id.jsonl"
  cp "$CONTROL_DIR/records/subagents/"* "$_records/$session_id/subagents/"
fi

# --- Record what stdin is (a real dispatch gives /dev/null) ---
readlink /proc/self/fd/0 > "$CONTROL_DIR/call-${{n}}-stdin.txt" 2>/dev/null || echo unknown > "$CONTROL_DIR/call-${{n}}-stdin.txt"

# --- Extract the -p argument ---
p_text=""
_prev=""
for _a in "$@"; do
  if [[ "$_prev" == "-p" ]]; then
    p_text="$_a"
  fi
  _prev="$_a"
done

# --- The prompt: the files a hand-over names, joined in order, else the -p
# text itself. Each named file is copied as call evidence. ---
prompt_file="$CONTROL_DIR/call-${{n}}-prompt.txt"
_reads=""
_handover_re='"Read (.+) in full, in order, and follow it\\."'
if [[ "$p_text" =~ $_handover_re ]]; then
  _reads="${{BASH_REMATCH[1]}}"
fi
if [[ -n "$_reads" ]]; then
  : > "$prompt_file"
  k=0
  while [[ -n "$_reads" ]]; do
    _file="${{_reads%%, then *}}"
    if [[ "$_file" == "$_reads" ]]; then _reads=""; else _reads="${{_reads#*, then }}"; fi
    k=$((k + 1))
    cp "$_file" "$CONTROL_DIR/call-${{n}}-file-${{k}}.md" 2>/dev/null || : > "$CONTROL_DIR/call-${{n}}-file-${{k}}.md"
    cat "$_file" >> "$prompt_file" 2>/dev/null || true
  done
else
  printf '%s' "$p_text" > "$prompt_file"
fi

mode="success"
[[ -f "$CONTROL_DIR/mode" ]] && mode="$(cat "$CONTROL_DIR/mode")"

# The task's status.md, from the real prompt text ("Read the status at <path>
# to determine ...", emitted verbatim by _wd_build_task_prompt in
# wake_driver_prompt.sh).
status_path="$(grep -oE 'Read the status at [^[:space:]]+' "$prompt_file" | head -n1 | awk '{{print $NF}}')"

if [[ "$mode" == "safeguard-always" || ( "$mode" == "safeguard-then-success" && "$n" -eq 1 ) ]]; then
  stop_exit=1
  [[ -f "$CONTROL_DIR/stop-exit" ]] && stop_exit="$(cat "$CONTROL_DIR/stop-exit")"
  if [[ -f "$CONTROL_DIR/stop-state" && -n "$status_path" && -f "$status_path" ]]; then
    printf '# Status\\n\\n## State\\n%s\\n\\n## Summary\\nStub provider wrote this state before its stop.\\n' \\
      "$(cat "$CONTROL_DIR/stop-state")" > "$status_path"
  fi
  if [[ -f "$CONTROL_DIR/stop-quoted" ]]; then
    printf '%s\\n' {shlex.quote(_quoted_stop_payload())}
  else
    printf '%s\\n' {" ".join(shlex.quote(line) for line in SAFEGUARD_STOP_LINES)} >&2
  fi
  exit "$stop_exit"
fi

if [[ "$mode" == "reject-stack-flag" ]]; then
  for _a in "$@"; do
    if [[ "$_a" == "--append-subagent-system-prompt-file" ]]; then
      echo {STACK_FLAG_REJECTION_LINE!r} >&2
      exit 1
    fi
  done
fi

if [[ "$mode" == "fail" ]]; then
  if [[ -f "$CONTROL_DIR/fail.txt" ]]; then
    cat "$CONTROL_DIR/fail.txt" >&2
  else
    echo {_FAIL_TEXT!r} >&2
  fi
  exit 1
fi

if [[ "$mode" == "hang" || "$mode" == "hang-ignore-term" ]]; then
  hang_seconds=120
  [[ -f "$CONTROL_DIR/hang-seconds" ]] && hang_seconds="$(cat "$CONTROL_DIR/hang-seconds")"
  if [[ -f "$CONTROL_DIR/hang-state" && "$status_path" == */projects/*/tasks/*/status.md ]]; then
    _task_dir="${{status_path%/status.md}}"; _root="${{_task_dir%/projects/*}}"
    _rest="${{_task_dir#"$_root"/projects/}}"
    env {_LIVE_NAME_UNSETS} KANBAN_ROOT="$_root" PGAI_AGENT_KANBAN_ROOT_PATH="$_root" \
      bash {shlex.quote(str(_TASK_STATUS_SH))} --project "${{_rest%%/*}}" --key "${{_task_dir##*/}}" \
      --state "$(cat "$CONTROL_DIR/hang-state")" >/dev/null 2>&1
  fi
  if [[ "$mode" == "hang-ignore-term" ]]; then trap '' TERM; else trap 'exit 143' TERM; fi
  sleep "$hang_seconds" &
  wait "$!"
  exit 0
fi

if [[ "$mode" == "usage-limit" ]]; then
  if [[ -f "$CONTROL_DIR/usage-limit.txt" ]]; then
    cat "$CONTROL_DIR/usage-limit.txt"
  else
    echo {_USAGE_LIMIT_TEXT!r}
  fi
  exit 1
fi

# --- Success path: mark the task's status.md DONE, as a real agent turn
# would. ---
if [[ -n "$status_path" && -f "$status_path" ]]; then
  cat > "$status_path" <<'STATUSEOF'
# Status

## Task
stub-task

## State
DONE

## Summary
Stub provider completed the task (integration test double; no real CLI invoked).

## Artifacts
none

## Blockers
none

## Needs Human
no

## Next Recommended Step
none

## Instruction Conflicts
none
STATUSEOF
fi

if [[ "$mode" == "unparseable" ]]; then
  echo "stub output that is not JSON"
elif [[ -f "$CONTROL_DIR/success-payload.json" ]]; then
  cat "$CONTROL_DIR/success-payload.json"
else
  echo '{{"type":"result","result":"stub agent completed the task","usage":{{"input_tokens":10,"output_tokens":5,"cache_creation_input_tokens":0,"cache_read_input_tokens":0}}}}'
fi
exit 0
"""
    stub_path.write_text(stub_script, encoding="utf-8")
    stub_path.chmod(stub_path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)

    existing_path = os.environ.get("PATH", "")
    return {"PATH": f"{bin_dir}{os.pathsep}{existing_path}"}


def set_stub_mode(control_dir: Path, mode: str) -> None:
    """Overwrite the behavior mode a previously-installed stub reads.

    *mode* is one of ``"success"`` (default), ``"safeguard-then-success"``,
    ``"safeguard-always"``, ``"fail"``, ``"usage-limit"``, ``"unparseable"``,
    ``"hang"``, ``"hang-ignore-term"`` or ``"reject-stack-flag"`` -- see this
    module's docstring for what each does.
    """
    (control_dir / "mode").write_text(mode + "\n", encoding="utf-8")


def set_stub_login(control_dir: Path, state: str) -> None:
    """Set how ``claude auth status`` answers: ``"logged-in"`` (the default),
    ``"logged-out"`` (``loggedIn`` false, exit 1, as the real CLI does) or
    ``"unreadable"`` (no JSON, exit 2)."""
    (control_dir / "login").write_text(state + "\n", encoding="utf-8")


def set_stub_stop(control_dir: Path, *, exit_code: int = 1, state: str | None = None, quoted: bool = False) -> None:
    """Shape the stub's safeguard stop: its exit status, a State written into
    status.md before it (None leaves status.md untouched), and whether the
    stop lines are quoted in the JSON result text instead of printed to
    stderr."""
    (control_dir / "stop-exit").write_text(f"{exit_code}\n", encoding="utf-8")
    state_file = control_dir / "stop-state"
    if state is None:
        state_file.unlink(missing_ok=True)
    else:
        state_file.write_text(state, encoding="utf-8")
    quoted_file = control_dir / "stop-quoted"
    if quoted:
        quoted_file.write_text("yes\n", encoding="utf-8")
    else:
        quoted_file.unlink(missing_ok=True)


def set_stub_failure_text(control_dir: Path, text: str) -> None:
    """Set the line the ``fail`` mode prints to stderr."""
    (control_dir / "fail.txt").write_text(text + "\n", encoding="utf-8")


def _turn(msg_id: str, input_tokens: int, output_tokens: int, cache_read: int = 0, split: tuple | None = None) -> dict:
    """One assistant line of a session record; *split* is the (5m, 1h)
    cache-write pair, None for a line without a ``cache_creation`` object."""
    usage: dict = {"input_tokens": input_tokens, "output_tokens": output_tokens, "cache_read_input_tokens": cache_read}
    if split is not None:
        usage["cache_creation_input_tokens"] = sum(split)
        usage["cache_creation"] = {"ephemeral_5m_input_tokens": split[0], "ephemeral_1h_input_tokens": split[1]}
    message = {"id": msg_id, "model": SESSION_RECORD_MODEL, "usage": usage}
    return {"type": "assistant", "message": message}


def set_stub_session_records(control_dir: Path, *, role: str = "coder", cost_state: bool = True) -> None:
    """Have every later call given a ``--session-id`` write session records
    for it (this module's docstring says where), whose per-part figures are
    ``SESSION_RECORD_PARTS``. The role-agent records name *role* as their
    ``agentType``; *cost_state* adds the wrapper's ``cost-state`` line
    (``SESSION_RECORD_COST_STATE_USD``), without which the session total is
    priced."""
    wrapper_w1 = _turn("msg_w1", 10, 20, 1000, (100, 200))
    wrapper = [wrapper_w1, wrapper_w1, _turn("msg_w2", 5, 7)]
    if cost_state:
        wrapper.append({"type": "cost-state", "totalCostUSD": SESSION_RECORD_COST_STATE_USD})
    role_r1 = _turn("msg_r1", 100, 50, 2000, (0, 400))
    subagents = {
        "agent-r1": (role, [role_r1, role_r1, _turn("msg_r2", 1, 2)]),
        "agent-r2": (role, [_turn("msg_r3", 3, 4, 10)]),
        "agent-h1": ("Explore", [_turn("msg_h1", 7, 8)]),
    }
    records = control_dir / "records"
    (records / "subagents").mkdir(parents=True, exist_ok=True)
    (records / "wrapper.jsonl").write_text("".join(json.dumps(line) + "\n" for line in wrapper), encoding="utf-8")
    for name, (agent_type, lines) in subagents.items():
        body = "".join(json.dumps(line) + "\n" for line in lines)
        (records / "subagents" / f"{name}.jsonl").write_text(body, encoding="utf-8")
        (records / "subagents" / f"{name}.meta.json").write_text(
            json.dumps({"agentType": agent_type}), encoding="utf-8"
        )


def set_stub_cli_cost(control_dir: Path, cost_usd: float, model: str = SESSION_RECORD_MODEL) -> None:
    """Make the ``success`` payload carry the CLI's own cost: ``total_cost_usd``
    *cost_usd* and a one-model ``modelUsage`` block for *model*."""
    model_usage = {
        model: {
            "inputTokens": 10,
            "outputTokens": 5,
            "cacheReadInputTokens": 0,
            "cacheCreationInputTokens": 0,
            "costUSD": cost_usd,
        }
    }
    payload = {
        "type": "result",
        "result": "stub agent completed the task",
        "usage": {
            "input_tokens": 10,
            "output_tokens": 5,
            "cache_creation_input_tokens": 0,
            "cache_read_input_tokens": 0,
        },
        "total_cost_usd": cost_usd,
        "modelUsage": model_usage,
    }
    (control_dir / "success-payload.json").write_text(json.dumps(payload) + "\n", encoding="utf-8")


def set_stub_hang_seconds(control_dir: Path, seconds: int) -> None:
    """Set how long the ``hang`` and ``hang-ignore-term`` modes sleep."""
    (control_dir / "hang-seconds").write_text(f"{seconds}\n", encoding="utf-8")


def set_stub_hang_state(control_dir: Path, state: str) -> None:
    """Make the ``hang`` and ``hang-ignore-term`` modes write *state* into the
    task's status.md through ``task-status.sh`` before they hang."""
    (control_dir / "hang-state").write_text(f"{state}\n", encoding="utf-8")


def call_count(control_dir: Path) -> int:
    """Number of times the stub has been invoked in task-dispatch mode
    (``--version`` and ``auth status`` queries are not counted)."""
    count_file = control_dir / "call_count"
    if not count_file.exists():
        return 0
    return int(count_file.read_text(encoding="utf-8").strip() or "0")


def call_env(control_dir: Path, n: int) -> dict[str, str]:
    """Parse the environment dump the stub wrote for call *n* (1-indexed)
    into a dict. Raises FileNotFoundError if that call never happened."""
    env_file = control_dir / f"call-{n}-env.txt"
    text = env_file.read_text(encoding="utf-8")
    result: dict[str, str] = {}
    for line in text.splitlines():
        if "=" not in line:
            continue
        key, _, value = line.partition("=")
        result[key] = value
    return result


def call_prompt(control_dir: Path, n: int) -> str:
    """The prompt call *n* (1-indexed) acted on: the joined files its
    hand-over named, or its ``-p`` text when it got no hand-over. Raises
    FileNotFoundError if that call never happened."""
    return (control_dir / f"call-{n}-prompt.txt").read_text(encoding="utf-8")


def call_argv(control_dir: Path, n: int) -> list[str]:
    """Call *n*'s (1-indexed) argv, one element per ``argv[i]=`` line of the
    stub's dump (an element holding a line break spans the following
    lines). Raises FileNotFoundError if that call never happened."""
    argv: list[str] = []
    for line in (control_dir / f"call-{n}-argv.txt").read_text(encoding="utf-8").splitlines():
        if line.startswith(f"argv[{len(argv)}]="):
            argv.append(line.partition("=")[2])
        elif argv:
            argv[-1] += "\n" + line
    return argv


def call_subagent_system_prompt(control_dir: Path, n: int) -> str | None:
    """The file call *n* (1-indexed) named in
    ``--append-subagent-system-prompt-file``, as the stub copied it; None
    when the call named none."""
    copy = control_dir / f"call-{n}-subagent-system-prompt.md"
    return copy.read_text(encoding="utf-8") if copy.exists() else None
