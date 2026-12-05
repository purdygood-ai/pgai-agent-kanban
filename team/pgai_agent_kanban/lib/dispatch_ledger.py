"""
dispatch_ledger.py -- write and read a task's dispatch ledger.

The wake appends to ``<task_dir>/logs/dispatch.jsonl`` around each provider
invocation, and OVERWATCH's transient-error check reads the latest record
to find the span of the firing's batch log that belongs to the task.
``team/scripts/lib/overwatch_protocol.sh`` (``dispatch_record_append``,
``dispatch_record_latest``) owns the ledger path and calls this module
through ``pp_run_ops``; its ``dispatch_record_*`` comment block describes
the record and when each event is written.

A record is one JSON object per line, keys sorted::

    {"agent": ..., "batch_log": ..., "event": "dispatched"|"returned",
     "exit_code": <int>|null, "offset_end": <int>|null,
     "offset_start": <int>, "provider": ..., "recorded_at": "<UTC>Z",
     "session_id": <str>|null}             (a "dispatched" record), or
     "session_ids": [<str>|null, ...]}     (a "returned" record)

A "dispatched" record's ``session_id`` is the session id the dispatch's
first provider call runs under, null when that call has none (argv
delivery, or a provider whose id is known only once its output starts).
A "returned" record's ``session_ids`` lists the id of every call of the
span in call order, null for a call without one. Records written before
these fields existed lack them.

The last usable line is the task's most recent dispatch. Records are only
ever appended, with one exception: while a dispatch is open, the wake may
correct its "dispatched" record's ``session_id`` once, when the id reserved
for the first call goes unused (``amend_dispatched_session``).

Usage:
    python3 -m pgai_agent_kanban.lib.dispatch_ledger append -- LEDGER EVENT AGENT PROVIDER BATCH_LOG OFFSET_START [OFFSET_END] [EXIT_CODE] [SESSION_ID ...]
    python3 -m pgai_agent_kanban.lib.dispatch_ledger latest -- LEDGER
    python3 -m pgai_agent_kanban.lib.dispatch_ledger amend-session -- LEDGER RESERVED_ID [SESSION_ID]

Verbs:
  append  Append one record (see ``dispatch_record``); the SESSION_ID
          values are the dispatch's call session ids. Prints nothing and
          exits 0; when LEDGER cannot be written, prints
          ``dispatch_record_append: cannot write <LEDGER>: <error>`` on
          stderr and exits 1.
  latest  Print the latest usable record as one tab-separated line,
          ``<batch_log>\\t<offset_start>\\t<offset_end>`` (see
          ``latest_dispatch_span``), and exit 0. Exit 1, printing nothing,
          when LEDGER is missing or holds no usable record; exit 1 with one
          stderr line when it exists but cannot be read.
  amend-session
          When the latest usable record is a "dispatched" record whose
          session_id is RESERVED_ID, replace that session_id with
          SESSION_ID (null when blank or absent; see
          ``amend_dispatched_session``). Prints nothing and exits 0 whether
          or not a record matched; exit 1 with one stderr line when LEDGER
          exists but cannot be read or rewritten.

``--help`` (on its own or after a verb) prints usage and exits 0.

Public API:
    RECORDED_AT_FORMAT
    as_int(raw) -> int | None
    dispatch_record(event, agent, provider, batch_log, offset_start,
                    offset_end="", exit_code="", now=None,
                    session_ids=()) -> dict
    append_dispatch_record(ledger, record) -> None
    latest_dispatch_span(ledger) -> tuple[str, str, str] | None
    amend_dispatched_session(ledger, reserved_id, session_id="") -> bool
    main(argv=None) -> int
"""

from __future__ import annotations

import argparse
import datetime
from collections.abc import Sequence
import json
import os
import pathlib
import sys

# Run by file path, this module has no parent package and only its own
# directory is on sys.path: put the package root this file sits in first,
# so the import below resolves from the same tree, never another. Imported
# as a package member, sys.path is left untouched.
if not __package__:
    _OWN_PACKAGE_ROOT = str(pathlib.Path(__file__).resolve().parents[2])
    if _OWN_PACKAGE_ROOT not in sys.path:
        sys.path.insert(0, _OWN_PACKAGE_ROOT)

from pgai_agent_kanban.lib.atomic_write import atomic_write  # noqa: E402
from pgai_agent_kanban.lib.subcommand_cli import subcommand_main  # noqa: E402

__all__ = [
    "RECORDED_AT_FORMAT",
    "amend_dispatched_session",
    "append_dispatch_record",
    "as_int",
    "dispatch_record",
    "latest_dispatch_span",
    "main",
]

#: strftime format of a record's ``recorded_at`` (UTC, second precision).
RECORDED_AT_FORMAT = "%Y-%m-%dT%H:%M:%SZ"


def as_int(raw: str | None) -> int | None:
    """Return *raw* as an int when, stripped, it is all digits; otherwise None.

    An empty or None *raw*, a sign, a decimal point or any other character
    reads as None, so a field the wake could not measure is stored as null.
    """
    raw = (raw or "").strip()
    return int(raw) if raw.isdigit() else None


def dispatch_record(
    event: str,
    agent: str,
    provider: str,
    batch_log: str,
    offset_start: str,
    offset_end: str = "",
    exit_code: str = "",
    now: datetime.datetime | None = None,
    session_ids: Sequence[str] = (),
) -> dict:
    """Build one ledger record from the wake's string arguments.

    ``offset_start`` is stored as an int, 0 when it is not all digits;
    ``offset_end`` and ``exit_code`` are stored as ints, or None (null)
    when empty or not all digits (see ``as_int``). ``recorded_at`` is *now*
    (default the current UTC time) in ``RECORDED_AT_FORMAT``.

    *session_ids* are the dispatch's call session ids. A "dispatched"
    record stores the first as ``session_id`` (None when there is none);
    every other event stores them all, in order, as ``session_ids``. A
    blank id, surrounding whitespace stripped, is stored as None, never as
    an empty string.
    """
    stamp = now if now is not None else datetime.datetime.now(datetime.UTC)
    ids = [(raw or "").strip() or None for raw in session_ids]
    record = {
        "recorded_at": stamp.strftime(RECORDED_AT_FORMAT),
        "event": event,
        "agent": agent,
        "provider": provider,
        "batch_log": batch_log,
        "offset_start": as_int(offset_start) or 0,
        "offset_end": as_int(offset_end),
        "exit_code": as_int(exit_code),
    }
    if event == "dispatched":
        record["session_id"] = ids[0] if ids else None
    else:
        record["session_ids"] = ids
    return record


def append_dispatch_record(ledger: str, record: dict) -> None:
    """Append *record* to *ledger* as one JSON line with sorted keys.

    The file is created when absent; its directory must already exist.
    Raises OSError when the file cannot be opened or written.
    """
    with open(ledger, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, sort_keys=True) + "\n")


def _usable_record(line: str) -> dict | None:
    """Return *line* parsed when it is a JSON object with a non-empty ``batch_log``, else None."""
    line = line.strip()
    if not line:
        return None
    try:
        obj = json.loads(line)
    except ValueError:
        return None
    return obj if isinstance(obj, dict) and obj.get("batch_log") else None


def latest_dispatch_span(ledger: str) -> tuple | None:
    """Return ``(batch_log, offset_start, offset_end)`` of *ledger*'s latest record.

    The latest record is the last line that parses as a JSON object with a
    non-empty ``batch_log``; blank lines, lines that are not JSON, and JSON
    that is not such an object are skipped, so a torn write never masks an
    earlier good record. Undecodable bytes are replaced, not fatal.

    All three values are strings: ``offset_start`` is the record's value
    when it is a non-negative int, else ``"0"``; ``offset_end`` is the
    record's value when it is a non-negative int, else ``""`` (the span is
    still open and runs to the end of the batch log).

    Returns None when the file holds no usable record. Raises OSError when
    it cannot be opened (a missing file included), so callers check
    existence first.
    """
    latest = None
    with open(ledger, encoding="utf-8", errors="replace") as fh:
        for line in fh:
            latest = _usable_record(line) or latest
    if latest is None:
        return None
    start = latest.get("offset_start")
    end = latest.get("offset_end")
    return (
        str(latest["batch_log"]),
        str(start if isinstance(start, int) and start >= 0 else 0),
        str(end) if isinstance(end, int) and end >= 0 else "",
    )


def amend_dispatched_session(ledger: str, reserved_id: str, session_id: str = "") -> bool:
    """Correct the open dispatch's ``session_id`` when its reserved id went unused.

    When *ledger*'s latest usable record (as ``latest_dispatch_span`` reads
    it) is a "dispatched" record whose ``session_id`` is *reserved_id*, that
    line is replaced by the same record with ``session_id`` set to
    *session_id* -- None (null) when blank -- and every other line is kept
    byte for byte. The file is replaced atomically and keeps its mode.
    Returns True when the record was corrected, False when no such record
    exists (a blank *reserved_id*, a missing ledger, or a latest record that
    is a "returned" one or names another id), leaving the file untouched.

    Raises OSError when an existing *ledger* cannot be read or rewritten.
    """
    reserved_id = (reserved_id or "").strip()
    if not reserved_id or not os.path.exists(ledger):
        return False
    with open(ledger, encoding="utf-8", errors="replace", newline="") as fh:
        lines = fh.read().splitlines(keepends=True)
    latest_index = None
    for index, line in enumerate(lines):
        if _usable_record(line) is not None:
            latest_index = index
    if latest_index is None:
        return False
    record = _usable_record(lines[latest_index])
    if record.get("event") != "dispatched" or record.get("session_id") != reserved_id:
        return False
    record["session_id"] = (session_id or "").strip() or None
    lines[latest_index] = json.dumps(record, sort_keys=True) + "\n"
    atomic_write(ledger, "".join(lines), prefix=".dispatch_ledger_tmp_", preserve_mode=True)
    return True


def _cmd_append(args: argparse.Namespace) -> int:
    record = dispatch_record(
        args.event,
        args.agent,
        args.provider,
        args.batch_log,
        args.offset_start,
        args.offset_end,
        args.exit_code,
        session_ids=args.session_ids,
    )
    try:
        append_dispatch_record(args.ledger, record)
    except OSError as exc:
        print(f"dispatch_record_append: cannot write {args.ledger}: {exc}", file=sys.stderr)
        return 1
    return 0


def _cmd_latest(args: argparse.Namespace) -> int:
    try:
        span = latest_dispatch_span(args.ledger)
    except FileNotFoundError:
        return 1
    except OSError as exc:
        print(f"dispatch_record_latest: cannot read {args.ledger}: {exc}", file=sys.stderr)
        return 1
    if span is None:
        return 1
    print("\t".join(span))
    return 0


def _cmd_amend_session(args: argparse.Namespace) -> int:
    try:
        amend_dispatched_session(args.ledger, args.reserved_id, args.session_id)
    except OSError as exc:
        print(f"dispatch_record_amend_session: cannot rewrite {args.ledger}: {exc}", file=sys.stderr)
        return 1
    return 0


_RECORD_EPILOG = """\
Each record is one JSON object per line, keys sorted: agent, batch_log,
event (dispatched or returned), exit_code, offset_end, offset_start,
provider, recorded_at, and
  session_id   on a dispatched record: the session id of the dispatch's
               first provider call, null when it has none;
  session_ids  on a returned record: every call's session id in call
               order, null for a call without one.
latest reads only batch_log, offset_start and offset_end, so its output is
the same for records with and without the session fields. amend-session
rewrites only an open dispatched record's session_id.
"""


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python3 -m pgai_agent_kanban.lib.dispatch_ledger",
        description="Append to, or read the latest record of, a task's dispatch ledger.",
        epilog=_RECORD_EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    verbs = parser.add_subparsers(dest="verb", metavar="VERB")
    verbs.required = True

    append = verbs.add_parser(
        "append",
        help="Append one dispatch record.",
        description=(
            "Append one record; non-digit offsets and exit codes are stored as null. A dispatched record stores "
            "the first SESSION_ID as session_id; a returned record stores every SESSION_ID, in order, as "
            "session_ids. A blank SESSION_ID is stored as null."
        ),
    )
    append.add_argument("ledger", help="The task's logs/dispatch.jsonl path.")
    append.add_argument("event", help="dispatched or returned.")
    append.add_argument("agent", help="Agent role, e.g. coder.")
    append.add_argument("provider", help="Provider name, e.g. claude.")
    append.add_argument("batch_log", help="Absolute path of the firing's batch log.")
    append.add_argument("offset_start", help="Byte offset where the task's output begins, e.g. 0.")
    append.add_argument("offset_end", nargs="?", default="", help="Byte offset where it ends; empty while open.")
    append.add_argument("exit_code", nargs="?", default="", help="Provider exit code; empty while open.")
    append.add_argument(
        "session_ids",
        nargs="*",
        metavar="SESSION_ID",
        help="A call's session id, in call order; empty for a call without one. Needs OFFSET_END and EXIT_CODE "
        "before it, empty on a dispatched record.",
    )
    append.set_defaults(func=_cmd_append)

    latest = verbs.add_parser(
        "latest",
        help="Print the latest record's batch log and byte span.",
        description="Print '<batch_log>\\t<offset_start>\\t<offset_end>'; exit 1 when there is no usable record.",
    )
    latest.add_argument("ledger", help="The task's logs/dispatch.jsonl path.")
    latest.set_defaults(func=_cmd_latest)

    amend = verbs.add_parser(
        "amend-session",
        help="Correct the open dispatched record's session id.",
        description=(
            "When the latest record is a dispatched record whose session_id is RESERVED_ID, set its session_id "
            "to SESSION_ID (null when blank or absent). Any other ledger is left untouched; exit 0 either way."
        ),
    )
    amend.add_argument("ledger", help="The task's logs/dispatch.jsonl path.")
    amend.add_argument("reserved_id", help="The session id the dispatched record names, reserved for the first call.")
    amend.add_argument(
        "session_id", nargs="?", default="", help="The id the first call ran under; empty or absent when none."
    )
    amend.set_defaults(func=_cmd_amend_session)

    return parser


main = subcommand_main(_build_parser)


if __name__ == "__main__":
    sys.exit(main())
