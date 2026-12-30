#!/usr/bin/env python3
"""
codex_provider.py — the Python half of the Codex wake provider.

``team/scripts/lib/provider_codex.sh`` runs the ``codex`` CLI and calls this
module for everything that reads or rewrites what the CLI produced: the
model-preflight scan, the configured-model read, the usage parse, and the
session id a call's line in the session ids file names.

Usage:
    python3 -m pgai_agent_kanban.lib.codex_provider capture-stdin [--prefix TEXT]
    python3 -m pgai_agent_kanban.lib.codex_provider preflight-error MODEL CLI_EXIT [JSONL_FILE]
    python3 -m pgai_agent_kanban.lib.codex_provider config-model CONFIG_FILE
    python3 -m pgai_agent_kanban.lib.codex_provider key-provider [CONFIG_FILE]
    python3 -m pgai_agent_kanban.lib.codex_provider parse-jsonl JSONL_FILE RESULT_TEXT_FILE
    python3 -m pgai_agent_kanban.lib.codex_provider stamp-model USAGE_JSON MODEL
    python3 -m pgai_agent_kanban.lib.codex_provider record-session SESSIONS_FILE STARTED [JSONL_FILE]

Verbs:
  capture-stdin    Copy stdin, byte for byte, into a new file in the kanban
                   temp root (``resolve_temp_root()``, created mode 0700
                   when missing) named ``<prefix>XXXXXXXX`` (default prefix
                   ``pf_jsonl_``), and print its path. The file is kept.
                   Exit 0; exit 1 when the file cannot be created or the
                   temp root is another user's folder.
  preflight-error  Scan a preflight's whole JSONL output for a failure.
                   Print the message and exit 0 when the stream holds an
                   ``error`` or ``turn.failed`` event and no
                   ``turn.completed`` event (the first such event's
                   message), or when the CLI exited non-zero with neither a
                   failure event nor a completed turn (no output, plain
                   text only, or progress events only); print nothing and
                   exit 1 when the model was accepted -- a completed turn
                   passes whatever error events came before it. An empty, blank-only
                   or unreadable JSONL_FILE reads as no output. Output that
                   is not UTF-8 exits 1 with one stderr line.
  config-model     Print the ``model = ...`` value of a codex TOML config,
                   or ``unknown`` when the file is missing, unreadable or
                   has no such key. Exit 0.
  key-provider     Say whether a codex TOML config selects a key-based
                   model provider (:func:`key_provider_variable`). Print
                   the name of the variable its ``env_key`` names and exit
                   0 when it does; print nothing and exit 1 when it does
                   not. A file that is not valid TOML exits 1 with one
                   ``WARNING:`` line naming the file on stderr. CONFIG_FILE
                   defaults to the file the Codex CLI reads in this
                   environment (:func:`codex_config_path`). The value of
                   the variable is never read.
  parse-jsonl      Write the agent's text from a ``codex exec --json``
                   stream to RESULT_TEXT_FILE and print the flat usage
                   record as one line of JSON (see
                   ``pgai_agent_kanban.lib.provider_usage``), its
                   ``session_id`` the stream's ``thread.started`` thread id
                   when it names one. Exit 0. Every other outcome prints a
                   ``{"captured":false,"reason":...}`` record and exits 1:
                   a stream with no ``turn.completed`` event (one stderr
                   line; the record keeps the ``session_id``), a malformed
                   usage block (one stderr line; the record names the
                   stream's thread id as ``session_id`` when it has one),
                   and a JSONL_FILE that cannot be read (RESULT_TEXT_FILE
                   is emptied).
  stamp-model      Print USAGE_JSON with ``canonical_model_id`` set to
                   MODEL, as one line of JSON. Exit 0; exit 1 when
                   USAGE_JSON is not a JSON object.
  record-session   Put the session id a finished call's stream named (the
                   ``thread.started`` thread id, the usage record's
                   ``session_id``) on the call's line of the session ids
                   file SESSIONS_FILE: the line written with an empty id
                   and start time STARTED. A stream that names none, an
                   unreadable or omitted JSONL_FILE, writes ``unknown``
                   (``dispatch_prompt.fill_session_id``). Prints the id
                   written and exits 0. Exit 1 with one stderr line when
                   SESSIONS_FILE cannot be read or written or has no such
                   line.

``--help`` (on its own or after a verb) prints usage and exits 0.

Public API:
    DEFAULT_CAPTURE_PREFIX
    copy_stream_to_temp_file(stream, prefix=DEFAULT_CAPTURE_PREFIX) -> str
    preflight_error_message(model, cli_exit, jsonl_path) -> str | None
    read_config_model(config_path) -> str
    codex_config_path(env=None) -> pathlib.Path
    key_provider_variable(config_path) -> str
    ConfigFileError
    main(argv=None) -> int
"""

from __future__ import annotations

import argparse
import json
import os
import pathlib
import re
import sys
import tempfile
import tomllib
from collections.abc import Mapping
from typing import BinaryIO, Union

# Run by file path, this module has no parent package and only its own
# directory is on sys.path: put the package root this file sits in first,
# so the import below resolves from the same tree, never another. Imported
# as a package member, sys.path is left untouched.
if not __package__:
    _OWN_PACKAGE_ROOT = str(pathlib.Path(__file__).resolve().parents[2])
    if _OWN_PACKAGE_ROOT not in sys.path:
        sys.path.insert(0, _OWN_PACKAGE_ROOT)

from pgai_agent_kanban.lib import dispatch_prompt, provider_usage  # noqa: E402
from pgai_agent_kanban.lib.provider_home import provider_home_dir  # noqa: E402
from pgai_agent_kanban.lib.subcommand_cli import subcommand_main  # noqa: E402
from pgai_agent_kanban.lib.temp_root import ensure_temp_root  # noqa: E402

__all__ = [
    "DEFAULT_CAPTURE_PREFIX",
    "ConfigFileError",
    "codex_config_path",
    "copy_stream_to_temp_file",
    "key_provider_variable",
    "main",
    "preflight_error_message",
    "read_config_model",
]

#: File-name prefix of the file ``capture-stdin`` creates.
DEFAULT_CAPTURE_PREFIX = "pf_jsonl_"

# ``model = "x"``, ``model = 'x'`` or ``model = x`` at the start of a line;
# the value stops at a quote, a ``#`` comment or the end of the line.
_MODEL_LINE_RE = re.compile(r'^\s*model\s*=\s*["\']?([^"\'#\n\r]+)["\']?', re.M)

#: The name of the Codex CLI's configuration file in its home directory.
CONFIG_FILE_NAME = "config.toml"

# An env_key the status may name: a shell variable name, so it can be
# exported from secrets or claude-env. Anything else (a pasted key, say) is
# never printed and reads as no env_key.
_VARIABLE_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

#: How much of a plain-text preflight error the failure message quotes.
_PLAIN_TEXT_LIMIT = 200

PathLike = Union[str, "os.PathLike[str]"]


def copy_stream_to_temp_file(stream: BinaryIO, prefix: str = DEFAULT_CAPTURE_PREFIX) -> str:
    """Copy everything readable from binary *stream* into a new temp file.

    The file is created in the kanban temp root
    (:func:`pgai_agent_kanban.lib.temp_root.ensure_temp_root`: created mode
    0700 when missing, made private when open to others) with a name starting *prefix*, and is not deleted: the caller
    owns it. ``TMPDIR`` plays no part, so a capture outside a wake lands in
    the same root as one inside it.

    Returns:
        The new file's path.

    Raises:
        OSError: The file cannot be created or written, or the temp root is
            refused (``TempRootRefusedError``: another user's folder).
    """
    data = stream.read()
    root = pathlib.Path(ensure_temp_root())
    with tempfile.NamedTemporaryFile(delete=False, prefix=prefix, dir=root) as handle:
        handle.write(data)
        return handle.name


def preflight_error_message(model: str, cli_exit: int, jsonl_path: PathLike | None) -> str | None:
    """Return why a codex model preflight failed, or None when it passed.

    Reads the whole JSONL stream a ``codex exec --json`` preflight wrote to
    *jsonl_path*, in order. Every stream opens with ``thread.started`` and
    ``turn.started``, so no single position decides:

    * a ``turn.completed`` event -- the model answered, so it was accepted,
      whatever ``error`` events (a reconnect notice, say) came before it;
    * otherwise an ``error`` or ``turn.failed`` event -- the check failed:
      ``model '<model>' rejected by codex: <message>``, the message of the
      first such event (an ``error`` event's ``message``, a ``turn.failed``
      event's ``error.message``, or ``unknown error`` when it carries none),
      with a zero *cli_exit* as with a non-zero one. The caller
      (provider_codex.sh's provider_model_preflight) reads the message to
      tell a refused model from a limit, a CLI that cannot run, a passing
      provider error or one that names no model.

    With neither, a zero *cli_exit* is a pass. A non-zero one means the CLI
    itself is suspect:

    * the file holds no non-blank line that is not a JSON event (empty,
      only newlines or whitespace, missing, unreadable, *jsonl_path* empty,
      or progress events only):
      ``codex exited <cli_exit> with no output; check CLI installation``
      (``with no output reporting an error`` when progress events came);
    * it holds plain text (``Error: Not logged in.``):
      ``codex exited <cli_exit> with no JSON output: "<text>"; check CLI
      installation or log in`` -- or, when that text names *model*,
      ``model '<model>' rejected by codex: <text>``. *<text>* is the
      non-blank lines joined by single spaces, cut to 200 characters.

    A line that parses as JSON but is not an object reads as plain text.

    Args:
        model:      The model name the message quotes.
        cli_exit:   The preflight CLI's exit status.
        jsonl_path: The captured JSONL; empty or None reads as no output.

    Raises:
        ValueError: The file is not valid UTF-8.
    """
    try:
        text = pathlib.Path(jsonl_path).read_text(encoding="utf-8") if jsonl_path else ""
        lines = text.splitlines()
    except OSError:
        lines = []

    plain_text: list[str] = []
    saw_event = False
    failure: str | None = None
    for raw in lines:
        raw = raw.strip()
        if not raw:
            continue
        try:
            event = json.loads(raw)
        except json.JSONDecodeError:
            event = None
        if not isinstance(event, dict):
            plain_text.append(raw)
            continue
        saw_event = True
        kind = event.get("type")
        if kind == "turn.completed":
            return None
        if kind in _FAILURE_EVENTS and failure is None:
            failure = f"model '{model}' rejected by codex: {_event_message(event)}"

    if failure is not None:
        return failure
    if cli_exit == 0:
        return None
    if not plain_text:
        detail = "no output reporting an error" if saw_event else "no output"
        return f"codex exited {cli_exit} with {detail}; check CLI installation"
    quoted = " ".join(plain_text)[:_PLAIN_TEXT_LIMIT]
    if _text_names_model(quoted, model):
        return f"model '{model}' rejected by codex: {quoted}"
    return f'codex exited {cli_exit} with no JSON output: "{quoted}"; check CLI installation or log in'


# Stream events that end a preflight turn without a completed turn.
_FAILURE_EVENTS = ("error", "turn.failed")


def _event_message(event: dict) -> str:
    """The message a failure event carries, or ``unknown error``.

    An ``error`` event carries it as ``message``; a ``turn.failed`` event
    as ``error.message`` (or a bare ``error`` string).
    """
    message = event.get("message")
    if isinstance(message, str) and message.strip():
        return message
    error = event.get("error")
    if isinstance(error, dict):
        error = error.get("message")
    if isinstance(error, str) and error.strip():
        return error
    return "unknown error"


def _text_names_model(text: str, model: str) -> bool:
    """True when *text* names *model* as a whole word, case-insensitively.

    ``gpt-5`` is not named by ``gpt-5.3`` or ``gpt-5-mini``; a sentence's
    closing dot after the name still counts. An empty or ``unknown`` model
    is never named.
    """
    if not model or model == "unknown":
        return False
    pattern = rf"(?<![\w.-]){re.escape(model)}(?![\w-]|\.\w)"
    return re.search(pattern, text, re.IGNORECASE) is not None


def read_config_model(config_path: PathLike) -> str:
    """Return the ``model`` value set in the codex TOML config at *config_path*.

    The first line of the form ``model = "<value>"`` (double, single or no
    quotes) wins; the value is stripped of surrounding whitespace. Returns
    ``unknown`` when the file is missing or unreadable or sets no model.
    A key such as ``model_reasoning_effort`` is not ``model``.
    """
    try:
        text = pathlib.Path(config_path).read_text(encoding="utf-8")
        match = _MODEL_LINE_RE.search(text)
        return match.group(1).strip() if match else "unknown"
    except Exception:  # noqa: BLE001 -- any failure to read means "not configured here"
        return "unknown"


class ConfigFileError(ValueError):
    """A Codex configuration file that exists and cannot be read, or is not valid TOML.

    The message starts with the file's path and gives the reason (the
    parser's own message and position), never the file's text.
    """


def codex_config_path(env: Mapping[str, str] | None = None) -> pathlib.Path:
    """Return the configuration file the Codex CLI reads in *env*.

    ``$CODEX_HOME/config.toml`` when ``CODEX_HOME`` is set and non-empty,
    else ``$HOME/.codex/config.toml`` -- the home
    :func:`pgai_agent_kanban.lib.provider_home.provider_home_dir` resolves
    for codex. *env* defaults to ``os.environ``.
    """
    return provider_home_dir("codex", CONFIG_FILE_NAME, env)


def key_provider_variable(config_path: PathLike) -> str:
    """Return the variable a key-based Codex model provider reads its key from, or "".

    The one place the kanban decides whether a Codex setup is key-based.
    It is when the file's top-level ``model_provider`` names a
    ``[model_providers.<id>]`` table whose ``env_key`` is a non-empty
    variable name; the result is that name. Every other setup returns "":
    a missing file, no ``model_provider``, a ``model_provider`` with no
    table or with no ``env_key``, an ``env_key`` that is not a variable
    name, and a file that sets a top-level ``profile`` (a profile may pick
    another provider, so nothing is assumed). Only the file is read; the
    value of the variable never is.

    Raises:
        ConfigFileError: The file exists and is not valid UTF-8 TOML, or
            cannot be read.
    """
    path = pathlib.Path(config_path)
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, IsADirectoryError, NotADirectoryError):
        return ""
    except OSError as exc:
        raise ConfigFileError(f"{path} cannot be read ({exc.strerror or type(exc).__name__})") from None
    except UnicodeDecodeError:
        raise ConfigFileError(f"{path} is not valid TOML (not UTF-8 text)") from None
    except tomllib.TOMLDecodeError as exc:
        raise ConfigFileError(f"{path} is not valid TOML ({exc})") from None
    if "profile" in data:
        return ""
    provider_id = data.get("model_provider")
    tables = data.get("model_providers")
    if not isinstance(provider_id, str) or not isinstance(tables, dict):
        return ""
    table = tables.get(provider_id.strip())
    env_key = table.get("env_key") if isinstance(table, dict) else None
    if not isinstance(env_key, str) or not _VARIABLE_NAME_RE.match(env_key.strip()):
        return ""
    return env_key.strip()


# ---------------------------------------------------------------------------
# Command line
# ---------------------------------------------------------------------------


def _cmd_capture_stdin(args: argparse.Namespace) -> int:
    try:
        print(copy_stream_to_temp_file(sys.stdin.buffer, prefix=args.prefix))
    except OSError as exc:
        print(f"codex_provider: cannot capture stdin to a temp file: {exc}", file=sys.stderr)
        return 1
    return 0


def _cmd_preflight_error(args: argparse.Namespace) -> int:
    try:
        message = preflight_error_message(args.model, args.cli_exit, args.jsonl_file)
    except (ValueError, AttributeError) as exc:
        print(f"codex_provider: cannot scan preflight output {args.jsonl_file}: {exc}", file=sys.stderr)
        return 1
    if message is None:
        return 1
    print(message)
    return 0


def _cmd_config_model(args: argparse.Namespace) -> int:
    print(read_config_model(args.config_file))
    return 0


def _cmd_key_provider(args: argparse.Namespace) -> int:
    path = args.config_file or codex_config_path()
    try:
        variable = key_provider_variable(path)
    except ConfigFileError as exc:
        print(f"WARNING: the Codex configuration file {exc}; read as naming no key-based provider", file=sys.stderr)
        return 1
    if not variable:
        return 1
    print(variable)
    return 0


def _cmd_parse_jsonl(args: argparse.Namespace) -> int:
    try:
        record = provider_usage.parse_codex_jsonl(args.jsonl_file, args.result_text_file)
    except OSError as exc:
        print(f"{provider_usage.WARNING_PREFIX}: cannot read jsonl_file: {exc}", file=sys.stderr)
        print(json.dumps({"captured": False, "reason": f"cannot read jsonl_file: {exc}"}))
        return 1
    except (ValueError, TypeError, AttributeError) as exc:
        print(
            f"{provider_usage.WARNING_PREFIX}: cannot parse usage in {args.jsonl_file}: {exc}",
            file=sys.stderr,
        )
        # The call still has its session: the merge names it on the entry.
        record = {"captured": False, "reason": f"cannot parse the codex usage block: {exc}"}
        thread_id = provider_usage.codex_thread_id(args.jsonl_file)
        if thread_id is not None:
            record["session_id"] = thread_id
        print(provider_usage.compact_json(record))
        return 1
    print(provider_usage.compact_json(record))
    return 0 if record.get("captured") is not False else 1


def _cmd_stamp_model(args: argparse.Namespace) -> int:
    try:
        record = json.loads(args.usage_json)
        if not isinstance(record, dict):
            raise TypeError(f"expected a JSON object, got {type(record).__name__}")
    except (ValueError, TypeError) as exc:
        print(f"codex_provider: cannot stamp canonical_model_id: {exc}", file=sys.stderr)
        return 1
    print(provider_usage.compact_json(provider_usage.stamp_canonical_model_id(record, args.model)))
    return 0


def _cmd_record_session(args: argparse.Namespace) -> int:
    thread_id = provider_usage.codex_thread_id(args.jsonl_file) if args.jsonl_file else None
    session_id = thread_id or dispatch_prompt.UNKNOWN_SESSION_ID
    try:
        filled = dispatch_prompt.fill_session_id(args.sessions_file, args.started, session_id)
    except OSError as exc:
        print(f"codex_provider: cannot record session {session_id} in {args.sessions_file}: {exc}", file=sys.stderr)
        return 1
    if not filled:
        print(
            f"codex_provider: {args.sessions_file} has no line with an empty id started at {args.started}; "
            f"session {session_id} not recorded",
            file=sys.stderr,
        )
        return 1
    print(session_id)
    return 0


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python3 -m pgai_agent_kanban.lib.codex_provider",
        description="Read and rewrite what the codex CLI produced for the Codex wake provider.",
    )
    verbs = parser.add_subparsers(dest="verb", metavar="VERB")
    verbs.required = True

    capture = verbs.add_parser(
        "capture-stdin",
        help="Copy stdin into a new temp file and print its path.",
        description="Copy stdin into a new file in the kanban temp root and print its path.",
    )
    capture.add_argument(
        "--prefix",
        default=DEFAULT_CAPTURE_PREFIX,
        help=f"File-name prefix of the new file (default: {DEFAULT_CAPTURE_PREFIX}).",
    )
    capture.set_defaults(func=_cmd_capture_stdin)

    preflight = verbs.add_parser(
        "preflight-error",
        help="Print why a model preflight failed; exit 1 when it passed.",
        description="Print the preflight's error message and exit 0, or print nothing and exit 1 when the model was accepted.",
    )
    preflight.add_argument("model", help="The model name the message quotes.")
    preflight.add_argument("cli_exit", type=int, help="The preflight CLI's exit status.")
    preflight.add_argument(
        "jsonl_file",
        nargs="?",
        default="",
        help="The preflight's captured JSONL output (empty or omitted reads as no output).",
    )
    preflight.set_defaults(func=_cmd_preflight_error)

    config = verbs.add_parser(
        "config-model",
        help="Print the model a codex config.toml sets, or 'unknown'.",
        description="Print the model = value of a codex TOML config, or 'unknown'.",
    )
    config.add_argument("config_file", help="Path of the codex config.toml.")
    config.set_defaults(func=_cmd_config_model)

    key = verbs.add_parser(
        "key-provider",
        help="Print the variable a key-based codex model provider reads its key from; exit 1 when there is none.",
        description=(
            "Print the env_key variable of the [model_providers.<id>] table the codex config's model_provider "
            "names, and exit 0. Exit 1 printing nothing when the file is missing, sets no model_provider, names "
            "no table or no env_key, or sets a top-level profile; exit 1 with one WARNING line on stderr when "
            "the file is not valid TOML. The value of the variable is never read."
        ),
    )
    key.add_argument(
        "config_file",
        nargs="?",
        default="",
        help="Path of the codex config.toml (default: $CODEX_HOME/config.toml, else ~/.codex/config.toml).",
    )
    key.set_defaults(func=_cmd_key_provider)

    parse = verbs.add_parser(
        "parse-jsonl",
        help="Write the agent text and print the usage record of a codex JSONL stream.",
        description=(
            "Write the agent's text to RESULT_TEXT_FILE and print the flat usage record as JSON, its session_id "
            "the stream's thread.started thread id. A stream with no turn.completed event, a malformed usage "
            "block or an unreadable file prints a captured:false record instead (keeping the session_id when "
            "the stream names one) and exits 1."
        ),
    )
    parse.add_argument("jsonl_file", help="The captured 'codex exec --json' stream.")
    parse.add_argument("result_text_file", help="Where the agent's text is written.")
    parse.set_defaults(func=_cmd_parse_jsonl)

    stamp = verbs.add_parser(
        "stamp-model",
        help="Print a usage record with canonical_model_id set.",
        description="Print USAGE_JSON with canonical_model_id set to MODEL, as one line of JSON.",
    )
    stamp.add_argument("usage_json", help="The usage record, as JSON text.")
    stamp.add_argument("model", help="The model id to record.")
    stamp.set_defaults(func=_cmd_stamp_model)

    record = verbs.add_parser(
        "record-session",
        help="Put a finished call's session id on its line of the session ids file.",
        description=(
            "Put the thread.started thread id of JSONL_FILE (or 'unknown' when it names none) on the line of "
            "SESSIONS_FILE written with an empty id and start time STARTED, and print it. Exit 1, naming the "
            "file on stderr, when SESSIONS_FILE cannot be read or written or has no such line."
        ),
    )
    record.add_argument("sessions_file", help="The session ids file, <task dir>/logs/dispatch-sessions.txt.")
    record.add_argument("started", help="The call's start time, as its line records it.")
    record.add_argument(
        "jsonl_file",
        nargs="?",
        default="",
        help="The call's captured 'codex exec --json' stream (empty or omitted records 'unknown').",
    )
    record.set_defaults(func=_cmd_record_session)

    return parser


main = subcommand_main(_build_parser)


if __name__ == "__main__":
    sys.exit(main())
