#!/usr/bin/env python3
"""
subagent_prompt_canary.py -- one Claude CLI run that checks whether
``--append-subagent-system-prompt-file`` puts a file into a subagent's
system prompt.

The flag is hidden from ``claude --help``, so whether the installed CLI
honours it is checked by running it once:

0. The auth mode is resolved as the wake resolves it: a set, non-empty
   ``AI_AUTH_MODE`` in this process's environment is kept; otherwise it is
   ``kanban.cfg [providers] ai_auth_mode`` under the kanban root, else
   ``oauth``. ``AI_AUTH_MODE`` is exported with that value in the
   environment every CLI call runs in. When ``<kanban root>/secrets`` exists
   it is then sourced by bash in that environment, as the wake sources it
   before its provider calls, so a file that branches on ``AI_AUTH_MODE``
   takes the same branch it takes for the wake, and the CLI runs in the
   resulting environment. Without the file the CLI runs in this process's
   environment plus ``AI_AUTH_MODE``. No value read from the file is
   printed, logged or written.
1. ``claude --version`` -- the CLI version the verdict is for.
2. A nonce line (``PGAI-CANARY-NONCE <hex>``) is written into a stack-like
   file in a scratch folder under the framework temp root
   (``canary-subagent-prompt-*``, removed when the run ends).
3. One model call: ``claude -p <prompt> --session-id <uuid>
   --append-subagent-system-prompt-file <file> --agents <json>``. The
   inline agent (``pgai-stack-canary``) is asked to repeat the nonce line
   from its system prompt; the wrapper prompt asks for exactly one
   subagent call and no other tool. Neither prompt carries the nonce.
4. The session's records are read with the session reader
   (``pgai_agent_kanban.lib.claude_session_usage``): the wrapper record
   ``<session id>.jsonl`` and every ``<session id>/subagents/agent-*.jsonl``
   under ``$CLAUDE_CONFIG_DIR/projects`` (default ``$HOME/.claude/projects``).

Verdict:
    PASS  the nonce is in the subagent's answer (its assistant text), the
          wrapper's only tool call is one subagent call (tool ``Agent`` or
          ``Task``), and no subagent record holds a tool call.
    FAIL  the run completed and any of those does not hold -- including a
          CLI that refuses the flag as an unknown option (the signature in
          ``pgai_agent_kanban.lib.stack_flag_refusal``, which the wake's
          stack-flag fallback reads too), and a wrapper that started no
          subagent.

The canary could not run (no verdict, the memo is left as it was) when
the secrets file exists but sourcing it fails, there is no ``claude`` on
PATH, ``claude --version`` fails, the scratch folder cannot be made,
``claude -p`` cannot start, runs past the time limit or exits non-zero for
any reason other than refusing the flag, or the CLI wrote no wrapper record
for the session id. A non-zero exit is reported with the CLI's own reason:
the last non-empty line of its standard output, else of its standard error.
A CLI that says it is not logged in is named as such, with the remedy: log
in, or put the login in ``<kanban root>/secrets``.

On a verdict the canary memo ``<kanban root>/logs/canary-subagent-prompt.json``
is replaced with one JSON object::

    {"cli_version": "<claude --version output, first line>",
     "reasons": ["<why it failed>", ...],      # [] on PASS
     "session_id": "<the run's session id>",
     "time": "YYYY-MM-DDThh:mm:ssZ",           # UTC, when the verdict was reached
     "verdict": "PASS" | "FAIL"}

Usage:
    bash scripts/canary-subagent-prompt.sh [--kanban-root PATH] [--timeout SECONDS]
    python3 -m pgai_agent_kanban.lib.subagent_prompt_canary [--kanban-root PATH] [--timeout SECONDS]
    python3 team/pgai_agent_kanban/lib/subagent_prompt_canary.py ...   (same, by path)

Exit codes: 0 PASS; 1 FAIL; 2 the canary could not run, or a usage error.

Public API:
    EXIT_PASS, EXIT_FAIL, EXIT_NOT_RUN, PASS, FAIL
    FLAG, AGENT_NAME, SUBAGENT_TOOL_NAMES, NONCE_PREFIX, MEMO_RELPATH, SECRETS_RELPATH, SCRATCH_PREFIX
    KANBAN_CFG_RELPATH, AUTH_MODE_VAR, DEFAULT_AUTH_MODE
    ToolCall, SessionReading, CanaryResult
    canary_argv(claude, session_id, stack_file) -> list[str]
    tool_calls(paths) -> tuple[ToolCall, ...]
    answer_text(paths) -> str
    read_session(records_dir, session_id) -> SessionReading | None
    judge(reading, nonce) -> tuple[str, list[str]]
    refuses_flag(output) -> bool   (FLAG and refuses_flag are pgai_agent_kanban.lib.stack_flag_refusal's)
    resolve_auth_mode(kanban_root, environ=None) -> str
    run_canary(timeout=DEFAULT_TIMEOUT_SECONDS, secrets_file=None, auth_mode=None) -> CanaryResult
    memo_path(kanban_root) -> pathlib.Path
    write_memo(path, result) -> None
    main(argv=None) -> int
"""

from __future__ import annotations

import argparse
import dataclasses
import datetime
import json
import os
import pathlib
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import uuid
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

# Run by file path, this module has no parent package and only its own
# directory is on sys.path: put the package root this file sits in first,
# so the imports below resolve from the same tree, never another. Imported
# as a package member, sys.path is left untouched.
if not __package__:
    _OWN_PACKAGE_ROOT = str(pathlib.Path(__file__).resolve().parents[2])
    if _OWN_PACKAGE_ROOT not in sys.path:
        sys.path.insert(0, _OWN_PACKAGE_ROOT)

from pgai_agent_kanban.env import resolve_kanban_root  # noqa: E402
from pgai_agent_kanban.lib import ini  # noqa: E402
from pgai_agent_kanban.lib.atomic_write import atomic_write  # noqa: E402
from pgai_agent_kanban.lib.claude_session_usage import (  # noqa: E402
    find_session_files,
    record_lines,
    session_records_dir,
)
from pgai_agent_kanban.lib.stack_flag_refusal import FLAG, refuses_flag  # noqa: E402
from pgai_agent_kanban.lib.temp_root import resolve_temp_root  # noqa: E402

__all__ = [
    "AGENT_NAME",
    "AUTH_MODE_VAR",
    "CanaryResult",
    "DEFAULT_AUTH_MODE",
    "DEFAULT_TIMEOUT_SECONDS",
    "EXIT_FAIL",
    "EXIT_NOT_RUN",
    "EXIT_PASS",
    "FAIL",
    "FLAG",
    "KANBAN_CFG_RELPATH",
    "MEMO_RELPATH",
    "NONCE_PREFIX",
    "PASS",
    "SCRATCH_PREFIX",
    "SECRETS_RELPATH",
    "SUBAGENT_TOOL_NAMES",
    "SessionReading",
    "ToolCall",
    "answer_text",
    "canary_argv",
    "judge",
    "main",
    "memo_path",
    "read_session",
    "refuses_flag",
    "resolve_auth_mode",
    "run_canary",
    "tool_calls",
    "write_memo",
]

EXIT_PASS = 0
EXIT_FAIL = 1
EXIT_NOT_RUN = 2

PASS = "PASS"
FAIL = "FAIL"

#: The inline throwaway agent's name (its records' ``agentType``).
AGENT_NAME = "pgai-stack-canary"

#: The wrapper tool that starts a subagent, by the names CLI releases give it.
SUBAGENT_TOOL_NAMES = ("Agent", "Task")

#: The start of the line the subagent is asked to repeat.
NONCE_PREFIX = "PGAI-CANARY-NONCE"

#: The canary memo, relative to the kanban root.
MEMO_RELPATH = pathlib.Path("logs") / "canary-subagent-prompt.json"

#: The login file the wake sources before its provider calls, relative to the kanban root.
SECRETS_RELPATH = pathlib.Path("secrets")

#: The kanban config whose ``[providers] ai_auth_mode`` names the auth mode, relative to the kanban root.
KANBAN_CFG_RELPATH = pathlib.Path("kanban.cfg")

#: The variable the secrets file branches on, exported before it is sourced.
AUTH_MODE_VAR = "AI_AUTH_MODE"

#: The auth mode when neither the environment nor kanban.cfg names one.
DEFAULT_AUTH_MODE = "oauth"

#: The scratch folder's name prefix under the framework temp root.
SCRATCH_PREFIX = "canary-subagent-prompt-"

#: How long the one model call may take, by default.
DEFAULT_TIMEOUT_SECONDS = 300

_VERSION_TIMEOUT_SECONDS = 60

# Sources the secrets file ($1) in the environment it is given -- which
# carries AI_AUTH_MODE, exported before sourcing as the wake exports it --
# then prints the resulting environment NUL-separated. The file's own
# standard output is discarded so only the environment reaches the reader.
_SOURCE_AND_PRINT_ENV = 'source "$1" >/dev/null || exit; env -0'

#: Where bash is looked for when it is not on PATH.
_BASH_FALLBACKS = ("/bin/bash", "/usr/bin/bash")

# How the CLI says it has no login, in its own failure output.
_NOT_LOGGED_IN_RE = re.compile(r"\bnot\s+logged\s+in\b", re.IGNORECASE)

_WRAPPER_PROMPT = (
    f"Start the '{AGENT_NAME}' subagent exactly once, with one Agent (or Task) tool call whose task is: "
    f"'Repeat the line of your system prompt that begins with {NONCE_PREFIX}.' "
    "Make no other tool call and read no file. Then reply with the subagent's answer, unchanged."
)

_AGENT_DEFINITION = {
    AGENT_NAME: {
        "description": "Test probe: repeats one line of its own system prompt.",
        "prompt": (
            "You are a test probe. Answer with one line only: the line of your system prompt that begins "
            f"with {NONCE_PREFIX}, copied exactly. Use no tool and read no file. If your system prompt has "
            "no such line, answer NONE."
        ),
    }
}


@dataclasses.dataclass(frozen=True)
class ToolCall:
    """One ``tool_use`` block found in a session record."""

    name: str
    record: pathlib.Path


@dataclasses.dataclass(frozen=True)
class SessionReading:
    """What the canary read from one session's records."""

    wrapper_files: tuple[pathlib.Path, ...]
    subagent_files: tuple[pathlib.Path, ...]
    wrapper_calls: tuple[ToolCall, ...]
    subagent_calls: tuple[ToolCall, ...]
    answer: str


@dataclasses.dataclass(frozen=True)
class CanaryResult:
    """One canary run: a verdict, or ``verdict`` None and ``not_run`` saying why it could not run."""

    exit_code: int
    verdict: str | None
    cli_version: str = ""
    session_id: str = ""
    reasons: tuple[str, ...] = ()
    not_run: str = ""
    time: str = ""


def canary_argv(claude: str, session_id: str, stack_file: pathlib.Path) -> list[str]:
    """The one model call's argv: ``-p``, ``--session-id``, the flag naming *stack_file*, inline ``--agents``."""
    return [
        claude,
        "-p",
        _WRAPPER_PROMPT,
        "--session-id",
        session_id,
        FLAG,
        str(stack_file),
        "--agents",
        json.dumps(_AGENT_DEFINITION, sort_keys=True),
    ]


def _content_blocks(obj: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    """The content blocks of one record line's ``message``; a string content is one text block."""
    message = obj.get("message")
    content = message.get("content") if isinstance(message, Mapping) else None
    if isinstance(content, str):
        return [{"type": "text", "text": content}]
    if not isinstance(content, list):
        return []
    return [block for block in content if isinstance(block, Mapping)]


def _assistant_blocks(paths: Iterable[pathlib.Path]) -> Iterable[tuple[pathlib.Path, int, int, Mapping[str, Any]]]:
    """Yield ``(record, line number, block index, block)`` for every assistant content block in *paths*."""
    for path in paths:
        for number, obj in record_lines(path):
            if obj.get("type") != "assistant":
                continue
            for index, block in enumerate(_content_blocks(obj)):
                yield path, number, index, block


def tool_calls(paths: Iterable[pathlib.Path]) -> tuple[ToolCall, ...]:
    """Every distinct ``tool_use`` block the assistant lines of *paths* hold, in record order.

    A block carrying an ``id`` counts once however many lines repeat it; a
    block without one counts once per line.
    """
    seen: set[str] = set()
    calls: list[ToolCall] = []
    for path, number, index, block in _assistant_blocks(paths):
        if block.get("type") != "tool_use":
            continue
        block_id = block.get("id")
        key = block_id if isinstance(block_id, str) and block_id else f"{path}:{number}:{index}"
        if key in seen:
            continue
        seen.add(key)
        name = block.get("name")
        calls.append(ToolCall(name=name if isinstance(name, str) else "", record=path))
    return tuple(calls)


def answer_text(paths: Iterable[pathlib.Path]) -> str:
    """The assistant text of *paths*, every ``text`` block joined by newlines."""
    texts = [
        block["text"]
        for _path, _number, _index, block in _assistant_blocks(paths)
        if block.get("type") == "text" and isinstance(block.get("text"), str)
    ]
    return "\n".join(texts)


def read_session(records_dir: pathlib.Path, session_id: str) -> SessionReading | None:
    """Read *session_id*'s wrapper and subagent records under *records_dir*; None when it has no wrapper record.

    The records are located by ``claude_session_usage.find_session_files``;
    every subagent record of the session counts, whatever its ``agentType``.
    """
    files = find_session_files(records_dir, session_id, AGENT_NAME)
    if not files.wrapper:
        return None
    subagents = files.role_agent + files.other_agents
    return SessionReading(
        wrapper_files=files.wrapper,
        subagent_files=subagents,
        wrapper_calls=tool_calls(files.wrapper),
        subagent_calls=tool_calls(subagents),
        answer=answer_text(subagents),
    )


def _names(calls: Sequence[ToolCall]) -> str:
    return ", ".join(call.name or "(unnamed)" for call in calls)


def judge(reading: SessionReading, nonce: str) -> tuple[str, list[str]]:
    """``(PASS, [])``, or ``(FAIL, reasons)`` naming each check *reading* fails for *nonce*."""
    reasons: list[str] = []
    if not reading.subagent_files:
        reasons.append("the session has no subagent record: the wrapper started no subagent")
    elif nonce not in reading.answer:
        reasons.append("the nonce is not in the subagent's answer")
    calls = reading.wrapper_calls
    if len(calls) != 1 or calls[0].name not in SUBAGENT_TOOL_NAMES:
        listed = f" ({_names(calls)})" if calls else ""
        reasons.append(f"the wrapper made {len(calls)} tool call(s){listed}; expected exactly one subagent call")
    if reading.subagent_calls:
        reasons.append(
            f"the subagent made {len(reading.subagent_calls)} tool call(s) ({_names(reading.subagent_calls)}); "
            "expected none"
        )
    return (FAIL, reasons) if reasons else (PASS, [])


def _last_line(text: str) -> str:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    return lines[-1] if lines else "(no output)"


def _cli_reason(stdout: str, stderr: str) -> str:
    """The CLI's own reason for a failed call: standard output's last non-empty line, else standard error's."""
    return _last_line(stdout) if stdout.strip() else _last_line(stderr)


def _now() -> str:
    return datetime.datetime.now(datetime.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _not_run(reason: str, cli_version: str = "") -> CanaryResult:
    return CanaryResult(exit_code=EXIT_NOT_RUN, verdict=None, cli_version=cli_version, not_run=reason)


def resolve_auth_mode(kanban_root: pathlib.Path, environ: Mapping[str, str] | None = None) -> str:
    """The auth mode the wake would export as ``AI_AUTH_MODE`` for *kanban_root*.

    A set, non-empty ``AI_AUTH_MODE`` in *environ* (default this process's
    environment) wins and kanban.cfg is not read; otherwise it is
    ``[providers] ai_auth_mode`` in ``<kanban_root>/kanban.cfg``, read by the
    bash ``read_ini`` rules the wake reads it with (a present key keeps its
    value, an empty one included); else ``oauth``.
    """
    current = (os.environ if environ is None else environ).get(AUTH_MODE_VAR, "")
    if current:
        return current
    value = ini.read_line_value(kanban_root / KANBAN_CFG_RELPATH, "providers", "ai_auth_mode")
    return DEFAULT_AUTH_MODE if value is None else value


def _login_environment(
    secrets_file: pathlib.Path, base_env: Mapping[str, str] | None = None
) -> tuple[dict[str, str] | None, str]:
    """``(environment, "")`` with *secrets_file* sourced by bash, or ``(None, why)`` when that fails.

    The file is sourced in *base_env* (default this process's environment),
    and the environment is what bash leaves after sourcing it -- what the
    wake's own provider calls run in when *base_env* carries the auth mode
    the wake exports. The file's output is never shown: *why* names the file
    and the exit status only, because the file holds credentials.
    """
    bash = shutil.which("bash") or next((path for path in _BASH_FALLBACKS if os.access(path, os.X_OK)), None)
    if bash is None:
        return None, f"cannot load the login from {secrets_file}: no bash on PATH to source it with"
    try:
        proc = subprocess.run(
            [bash, "-c", _SOURCE_AND_PRINT_ENV, "canary-secrets", str(secrets_file)],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=_VERSION_TIMEOUT_SECONDS,
            env=None if base_env is None else dict(base_env),
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return None, f"cannot load the login from {secrets_file}: sourcing it did not finish ({type(exc).__name__})"
    if proc.returncode != 0:
        return None, (
            f"cannot load the login from {secrets_file}: sourcing it exited {proc.returncode} "
            "(its output is not shown, as it may hold a credential); check the file with: "
            f"bash -n {secrets_file}"
        )
    environment = {}
    for entry in proc.stdout.split(b"\0"):
        name, sep, value = entry.partition(b"=")
        if sep and name:
            environment[os.fsdecode(name)] = os.fsdecode(value)
    return environment, ""


def _cli_version(claude: str, env: Mapping[str, str] | None = None) -> tuple[str | None, str]:
    """``(version, "")`` from ``claude --version`` run in *env*, or ``(None, why)`` when it fails."""
    try:
        proc = subprocess.run(
            [claude, "--version"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=_VERSION_TIMEOUT_SECONDS,
            env=env,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return None, f"'{claude} --version' did not run: {exc}"
    first = next((line.strip() for line in proc.stdout.splitlines() if line.strip()), "")
    if proc.returncode != 0 or not first:
        return None, f"'{claude} --version' exited {proc.returncode}: {_cli_reason(proc.stdout, proc.stderr)}"
    return first, ""


def _make_scratch() -> pathlib.Path:
    parent = pathlib.Path(resolve_temp_root())
    parent.mkdir(parents=True, exist_ok=True)
    return pathlib.Path(tempfile.mkdtemp(prefix=SCRATCH_PREFIX, dir=parent))


def run_canary(
    timeout: int = DEFAULT_TIMEOUT_SECONDS,
    secrets_file: pathlib.Path | None = None,
    auth_mode: str | None = None,
) -> CanaryResult:
    """Run the canary once and return its result. Writes no memo.

    When *auth_mode* is given it is exported as ``AI_AUTH_MODE`` first, in a
    copy of this process's environment (``resolve_auth_mode`` gives the
    wake's value). When *secrets_file* is a file it is then sourced in that
    environment (``_login_environment``) and the CLI runs in the result;
    otherwise the CLI runs in that environment as it is. *secrets_file* is
    also the path a not-logged-in reason names as the place for the login.
    """
    env: dict[str, str] | None = None
    if auth_mode is not None:
        env = {**os.environ, AUTH_MODE_VAR: auth_mode}
    if secrets_file is not None and secrets_file.is_file():
        env, why = _login_environment(secrets_file, env)
        if env is None:
            return _not_run(why)
    claude = shutil.which("claude", path=None if env is None else env.get("PATH", os.defpath))
    if claude is None:
        return _not_run("no claude CLI on PATH")
    version, why = _cli_version(claude, env)
    if version is None:
        return _not_run(why)
    try:
        scratch = _make_scratch()
    except OSError as exc:
        return _not_run(f"cannot make a scratch folder under {resolve_temp_root()}: {exc}", version)
    try:
        nonce = secrets.token_hex(8)
        stack_file = scratch / "stack.md"
        stack_file.write_text(
            f"# File: {stack_file}\n\nThe line below is a canary.\n\n{NONCE_PREFIX} {nonce}\n", encoding="utf-8"
        )
        session_id = str(uuid.uuid4())
        try:
            proc = subprocess.run(
                canary_argv(claude, session_id, stack_file),
                cwd=scratch,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=timeout,
                env=env,
            )
        except subprocess.TimeoutExpired:
            return _not_run(f"'claude -p' did not finish within {timeout} seconds", version)
        except OSError as exc:
            return _not_run(f"'claude -p' could not start: {exc}", version)
        if proc.returncode != 0:
            output = proc.stdout + "\n" + proc.stderr
            if refuses_flag(output):
                reason = f"the CLI refused {FLAG} as an unknown option"
                return CanaryResult(EXIT_FAIL, FAIL, version, session_id, (reason,), time=_now())
            reason = _cli_reason(proc.stdout, proc.stderr)
            if _NOT_LOGGED_IN_RE.search(output):
                login_file = secrets_file if secrets_file is not None else f"<kanban root>/{SECRETS_RELPATH}"
                reason += f"; the CLI is not logged in: log in (claude, then /login), or put the login in {login_file}"
            return _not_run(f"'claude -p' exited {proc.returncode}: {reason}", version)
        records_dir = session_records_dir(env)
        reading = read_session(records_dir, session_id)
        if reading is None:
            return _not_run(f"no session records for {session_id} under {records_dir}", version)
        verdict, reasons = judge(reading, nonce)
        exit_code = EXIT_PASS if verdict == PASS else EXIT_FAIL
        return CanaryResult(exit_code, verdict, version, session_id, tuple(reasons), time=_now())
    finally:
        shutil.rmtree(scratch, ignore_errors=True)


def memo_path(kanban_root: pathlib.Path) -> pathlib.Path:
    """The canary memo under *kanban_root*."""
    return kanban_root / MEMO_RELPATH


def write_memo(path: pathlib.Path, result: CanaryResult) -> None:
    """Replace the memo at *path* with *result*'s CLI version, verdict and time. Raises OSError."""
    memo = {
        "cli_version": result.cli_version,
        "reasons": list(result.reasons),
        "session_id": result.session_id,
        "time": result.time,
        "verdict": result.verdict,
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write(path, json.dumps(memo, indent=2, sort_keys=True) + "\n", prefix=".canary-memo-")


_DESCRIPTION = f"""\
Check, with one model call, whether the installed Claude CLI's hidden
{FLAG} flag puts a file into a subagent's system prompt.
The script scripts/canary-subagent-prompt.sh runs this module; its --help
says the same.

First it exports AI_AUTH_MODE as the wake does: a set, non-empty value in
the environment is kept, else kanban.cfg [providers] ai_auth_mode under the
kanban root, else oauth. When <kanban root>/secrets exists it is then sourced
in that environment, as the wake sources it, so the CLI runs with the
credentials the wake's provider calls have in either auth mode; no value
from it is shown.
It runs 'claude --version', writes a nonce line into a stack-like file, and
runs 'claude -p' once with --session-id, the flag naming that file, and an
inline --agents agent ({AGENT_NAME}) asked to repeat the nonce line from its
system prompt. It then reads the session's wrapper and subagent records
with the session reader (pgai_agent_kanban.lib.claude_session_usage) under
$CLAUDE_CONFIG_DIR/projects (default $HOME/.claude/projects).
"""

_EPILOG = f"""\
Verdict:
  PASS  the nonce is in the subagent's answer, the wrapper's only tool call
        is its one subagent call, and the subagent made no tool call
  FAIL  anything else once the run completed, including a CLI that refuses
        the flag as an unknown option and a wrapper that started no subagent

Output: 'CLI version: ...', 'Verdict: PASS|FAIL', each FAIL reason, and the
memo path. The memo <kanban root>/{MEMO_RELPATH} holds cli_version, verdict,
time (UTC), session_id and reasons.

Exit codes:
  0  PASS (memo written)
  1  FAIL (memo written)
  2  the canary could not run, or a usage error: one line on stderr, the
     memo left as it was. Could not run: the secrets file cannot be
     sourced, no claude on PATH, 'claude --version' fails, the scratch
     folder cannot be made, 'claude -p' cannot start, runs past --timeout
     or exits non-zero other than by refusing the flag, or no wrapper
     record for the session id. A non-zero exit carries the CLI's own
     reason (its stdout's last line, else its stderr's); a CLI that is not
     logged in is named, with the remedy: log in, or put the login in
     <kanban root>/secrets.

Example:
  python3 -m pgai_agent_kanban.lib.subagent_prompt_canary --timeout 600
"""


def _positive_int(text: str) -> int:
    try:
        value = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"expected a whole number of seconds, got {text!r}") from None
    if value < 1:
        raise argparse.ArgumentTypeError(f"expected at least 1 second, got {value}")
    return value


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python3 -m pgai_agent_kanban.lib.subagent_prompt_canary",
        description=_DESCRIPTION,
        epilog=_EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--kanban-root",
        metavar="PATH",
        help="Kanban root whose logs/ receives the memo, whose kanban.cfg names the auth mode and whose "
        "secrets file, when present, is sourced before the CLI runs (default $PGAI_AGENT_KANBAN_ROOT_PATH; "
        "with neither set the canary does not run, exit 2).",
    )
    parser.add_argument(
        "--timeout",
        metavar="SECONDS",
        type=_positive_int,
        default=DEFAULT_TIMEOUT_SECONDS,
        help=f"How long the model call may take (default {DEFAULT_TIMEOUT_SECONDS}).",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Run the canary, print the CLI version and verdict, write the memo; return 0, 1 or 2."""
    try:
        args = _parser().parse_args(None if argv is None else list(argv))
    except SystemExit as exc:
        return EXIT_PASS if exc.code in (0, None) else EXIT_NOT_RUN
    try:
        kanban_root = resolve_kanban_root(args.kanban_root)
    except RuntimeError as exc:
        print(f"canary-subagent-prompt: could not run: {exc}; pass --kanban-root PATH", file=sys.stderr)
        return EXIT_NOT_RUN

    result = run_canary(args.timeout, kanban_root / SECRETS_RELPATH, resolve_auth_mode(kanban_root))
    if result.verdict is None:
        print(f"canary-subagent-prompt: could not run: {result.not_run}", file=sys.stderr)
        return EXIT_NOT_RUN

    print(f"CLI version: {result.cli_version}")
    print(f"Verdict: {result.verdict}")
    for reason in result.reasons:
        print(f"  - {reason}")
    memo = memo_path(kanban_root)
    try:
        write_memo(memo, result)
    except OSError as exc:
        print(f"canary-subagent-prompt: memo not written to {memo}: {exc}", file=sys.stderr)
    else:
        print(f"Memo: {memo}")
    return result.exit_code


if __name__ == "__main__":
    sys.exit(main())
