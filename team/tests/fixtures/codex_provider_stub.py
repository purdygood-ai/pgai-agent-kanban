"""
codex_provider_stub.py
======================
Test-only ``codex`` PATH-shadowing stand-in, so the real ``provider_dispatch``
(``team/scripts/lib/provider_codex.sh``) runs unmodified while the network-
and token-costing CLI is never reached.

WHAT THE STUB DOES
------------------
Every invocation increments a durable call counter under *control_dir* and
records its argv to ``call-<n>-argv.txt`` (one ``argv[<i>]=<value>`` line per
argument), the environment it received to ``call-<n>-env.txt`` (read it with
``claude_provider_stub.call_env``), the directory it was started in
(``pwd -P``) to ``call-<n>-cwd.txt``, what its stdin is (``readlink`` of fd 0) to ``call-<n>-stdin.txt``
and the bytes it read from stdin to ``call-<n>-stdin.bin``. Its prompt is
what ``codex exec`` itself would take: stdin when the last argument is ``-``,
else the last argument. That prompt is written to ``call-<n>-prompt.txt``.
Every stream it prints, except in the ``no-thread`` mode, opens with a
``thread.started`` event naming call *n*'s thread id, ``stub_thread_id(n)``,
as ``codex exec --json`` does. It then behaves according to the *mode* file under *control_dir* (default
``"success"``):

    success                 -- writes ``## State\\nDONE`` into the task's
                                status.md (the path from the prompt's "Read
                                the status at ..." line), prints a JSONL
                                stream with an agent message and a
                                ``turn.completed`` usage block
                                (``STUB_USAGE``), exits 0.
    working                 -- prints the same stream and exits 0 without
                                touching status.md, so the task still reads
                                WORKING.
    no-thread               -- as "success", but the stream has no
                                ``thread.started`` event, so it names no
                                session id.
    safeguard-then-success  -- call 1 stops as the provider's safeguard does
                                (below); later calls behave as "success".
    safeguard-always        -- every call stops as the provider's safeguard
                                does.
    unparseable             -- marks the task DONE as "success" does, then
                                prints a stream whose ``turn.completed``
                                usage block holds a count that is not a
                                number, which the usage parse rejects;
                                exits 0.
    hang                    -- prints the ``thread.started`` event alone,
                                then outlives any short budget: sleeps for
                                the seconds in ``hang-seconds`` (default
                                120) and exits 143 on SIGTERM, as a CLI that
                                handles the signal does.
    hang-ignore-term        -- as ``hang``, but ignores SIGTERM (its sleep
                                too), so only SIGKILL ends it.

A safeguard stop prints ``SAFEGUARD_STOP_LINES`` (the provider's stop in its
own wording, shared with ``claude_provider_stub``) to stderr and leaves
status.md as it is. The control files are the ``claude`` stub's, so its
helpers drive this stub too: ``set_stub_mode``, ``set_stub_hang_seconds``, ``set_stub_stop`` (``stop-exit``,
the exit status, default 1; ``stop-state``, a State written into status.md
first; ``stop-quoted``, the lines go in the agent message, each quoted with
``> ``, instead of stderr), ``call_count`` and ``call_prompt``.

USAGE
-----
    from tests.fixtures.codex_provider_stub import install_codex_provider_stub
    from tests.fixtures.claude_provider_stub import call_prompt, set_stub_mode

    env_overrides = install_codex_provider_stub(tmp_path / "stub-bin", tmp_path / "codex-control")
"""

from __future__ import annotations

import json
import os
import shlex
import stat
from pathlib import Path

from tests.fixtures.claude_provider_stub import SAFEGUARD_STOP_LINES

#: The usage block of every ``turn.completed`` event the stub prints.
STUB_USAGE = {"input_tokens": 10, "output_tokens": 5, "cached_input_tokens": 0}

_USAGE_EVENT = json.dumps({"type": "turn.completed", "usage": STUB_USAGE})
_UNPARSEABLE_USAGE_EVENT = json.dumps({"type": "turn.completed", "usage": {**STUB_USAGE, "output_tokens": "five"}})

# Call <n>'s thread id is this prefix and <n> as twelve digits.
_THREAD_ID_PREFIX = "0199a213-81c0-7800-8aa1-"


def stub_thread_id(n: int) -> str:
    """The thread id the stub's ``thread.started`` event names on call *n* (from 1)."""
    return f"{_THREAD_ID_PREFIX}{n:012d}"


def _message_event(text: str) -> str:
    """One ``item.completed`` agent-message event, as ``codex exec --json`` prints it."""
    return json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": text}})


def install_codex_provider_stub(bin_dir: Path, control_dir: Path) -> dict[str, str]:
    """Write a PATH-shadowing ``codex`` stub into *bin_dir*, controlled by
    files under *control_dir* (both created here when absent; pass paths
    under pytest's ``tmp_path``).

    Returns the environment overrides -- a ``PATH`` key with *bin_dir*
    prepended to the inherited ``PATH`` -- for the caller's subprocess.
    """
    bin_dir.mkdir(parents=True, exist_ok=True)
    control_dir.mkdir(parents=True, exist_ok=True)
    mode_file = control_dir / "mode"
    if not mode_file.exists():
        mode_file.write_text("success\n", encoding="utf-8")

    quoted_stop = "The agent stopped:\n" + "\n".join(f"> {line}" for line in SAFEGUARD_STOP_LINES)
    stub_script = f"""#!/usr/bin/env bash
# Test-only codex interceptor. Never invokes a real provider CLI, never makes
# a network call, never consumes a token.
set -u
CONTROL_DIR={shlex.quote(str(control_dir))}
count_file="$CONTROL_DIR/call_count"
n=0
[[ -f "$count_file" ]] && n="$(cat "$count_file")"
n=$((n + 1))
echo "$n" > "$count_file"
env > "$CONTROL_DIR/call-${{n}}-env.txt"
# --- Record the working directory the CLI was started in ---
pwd -P > "$CONTROL_DIR/call-${{n}}-cwd.txt"

i=0
for _a in "$@"; do
  printf 'argv[%d]=%s\\n' "$i" "$_a"
  i=$((i + 1))
done > "$CONTROL_DIR/call-${{n}}-argv.txt"
readlink /proc/self/fd/0 > "$CONTROL_DIR/call-${{n}}-stdin.txt" 2>/dev/null || echo unknown > "$CONTROL_DIR/call-${{n}}-stdin.txt"
cat > "$CONTROL_DIR/call-${{n}}-stdin.bin"

prompt_file="$CONTROL_DIR/call-${{n}}-prompt.txt"
if [[ "${{!#}}" == "-" ]]; then
  cp "$CONTROL_DIR/call-${{n}}-stdin.bin" "$prompt_file"
else
  printf '%s' "${{!#}}" > "$prompt_file"
fi

mode="$(cat "$CONTROL_DIR/mode" 2>/dev/null || echo success)"
status_path="$(grep -oE 'Read the status at [^[:space:]]+' "$prompt_file" | head -n1 | awk '{{print $NF}}')"
[[ "$mode" == "no-thread" ]] || printf '{{"type":"thread.started","thread_id":"{_THREAD_ID_PREFIX}%012d"}}\\n' "$n"

if [[ "$mode" == "hang" || "$mode" == "hang-ignore-term" ]]; then
  hang_seconds=120
  [[ -f "$CONTROL_DIR/hang-seconds" ]] && hang_seconds="$(cat "$CONTROL_DIR/hang-seconds")"
  if [[ "$mode" == "hang-ignore-term" ]]; then trap '' TERM; else trap 'exit 143' TERM; fi
  sleep "$hang_seconds" &
  wait "$!"
  exit 0
fi

if [[ "$mode" == "safeguard-always" || ( "$mode" == "safeguard-then-success" && "$n" -eq 1 ) ]]; then
  if [[ -f "$CONTROL_DIR/stop-state" && -n "$status_path" && -f "$status_path" ]]; then
    printf '# Status\\n\\n## State\\n%s\\n' "$(cat "$CONTROL_DIR/stop-state")" > "$status_path"
  fi
  if [[ -f "$CONTROL_DIR/stop-quoted" ]]; then
    printf '%s\\n' {shlex.quote(_message_event(quoted_stop))} {shlex.quote(_USAGE_EVENT)}
  else
    printf '%s\\n' {" ".join(shlex.quote(line) for line in SAFEGUARD_STOP_LINES)} >&2
  fi
  exit "$(cat "$CONTROL_DIR/stop-exit" 2>/dev/null || echo 1)"
fi

if [[ " success safeguard-then-success unparseable no-thread " == *" $mode "* ]] \\
    && [[ -n "$status_path" && -f "$status_path" ]]; then
  printf '# Status\\n\\n## State\\nDONE\\n' > "$status_path"
fi
usage_event={shlex.quote(_USAGE_EVENT)}
[[ "$mode" == "unparseable" ]] && usage_event={shlex.quote(_UNPARSEABLE_USAGE_EVENT)}
printf '%s\\n' {shlex.quote(_message_event("stub agent finished its turn"))} "$usage_event"
exit 0
"""
    stub_path = bin_dir / "codex"
    stub_path.write_text(stub_script, encoding="utf-8")
    stub_path.chmod(stub_path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return {"PATH": f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}"}
