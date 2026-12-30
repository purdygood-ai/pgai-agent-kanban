"""
queue_scan.py — the wake's queue scans, and one snapshot of all of them.

A queue line is a Markdown list item: an optional ``- ``, a bracketed
marker, the item key, and an optional description. :func:`scan_queue`
returns the keys of the lines a set of ``MARKERS=STATES`` rules
(:func:`parse_scan_rule`) selects, reading each task's ``## State`` through
the light section reader (:mod:`pgai_agent_kanban.lib.md_sections`).
:mod:`pgai_agent_kanban.ops` re-exports :func:`scan_queue`,
:func:`parse_scan_rule`, :func:`bracket_marker` and :data:`CANONICAL_MARKERS`
unchanged, and its ``scan_queue`` verb runs :func:`scan_verb` through
:func:`ops_cli_main`.

The module imports only the standard library's ``os``, ``re``, ``sys``,
``io`` and ``pathlib``, ``lib/md_sections`` (with ``lib/markdown_fence``),
``lib/ops_errors`` and ``lib/queue_task_id_scan``, so a scan never loads an
ops verb module. The errors it raises are the ops classes themselves:
``except pgai_agent_kanban.ops.IoError`` catches them.

Command line
------------
``python3 -m pgai_agent_kanban.lib.queue_scan snapshot QUEUE TASKS_ROOT ID_PATTERN``

    Runs, in one start, the four scans the wake makes of an agent backlog
    and the id gate's four malformed-line checks, in this order:

    ==================  ==================================================
    section             the separate call it reproduces
    ==================  ==================================================
    pending             ``ops scan_queue QUEUE TASKS_ROOT ID_PATTERN 1 ' B=,BACKLOG'``
    waiting             ``ops scan_queue QUEUE TASKS_ROOT ID_PATTERN 0 'W=,WAITING,BACKLOG,WORKING' ' []=WAITING'``
    blocked             ``ops scan_queue QUEUE TASKS_ROOT ID_PATTERN 0 'B=BLOCKED'``
    active              ``ops scan_queue QUEUE TASKS_ROOT ID_PATTERN 0 'A=*' 'BW []=DONE,WONT-DO'``
    malformed-pending   ``lib.queue_task_id_scan -- QUEUE ' B' ID_PATTERN``
    malformed-waiting   ``lib.queue_task_id_scan -- QUEUE 'W ' ID_PATTERN``
    malformed-blocked   ``lib.queue_task_id_scan -- QUEUE 'B' ID_PATTERN``
    malformed-active    ``lib.queue_task_id_scan -- QUEUE 'A' ID_PATTERN``
    ==================  ==================================================

    Each section is four NUL-terminated fields on stdout:
    ``NAME`` NUL ``STATUS`` NUL ``STDOUT`` NUL ``STDERR`` NUL, where STATUS,
    STDOUT and STDERR are the exit status, standard output and standard
    error of that separate call, byte for byte (a NUL inside STDOUT or
    STDERR is dropped, as a bash command substitution drops it). The
    sections read the queue file and the status files independently, as
    the separate calls do, so a caller replaying a section's STDERR prints
    the narration that one call would have printed. One exception: an
    exception the separate call would not catch (an ID_PATTERN that is not
    a regex) ends that section with status 1 and a traceback in STDERR,
    whose frames differ from the separate call's. Bash reads the fields
    with ``mapfile -d ''``.

    Exit 0, or 1 with one stderr line and nothing on stdout when the
    arguments are not ``snapshot QUEUE TASKS_ROOT ID_PATTERN``. ``--help``
    prints this text and exits 0.

    Example:
        python3 -m pgai_agent_kanban.lib.queue_scan snapshot \\
            tasks/queues/coder_backlog.md tasks '^(CLAUDE-)?[A-Z]+-[0-9]{8}-([0-9]{3}|[1-9][0-9]{3,5})-[a-z0-9-]+$'

Public API:
    CANONICAL_MARKERS                               the five queue markers, in state order
    bracket_marker(content) -> str                  the marker a bracket's content reads as
    parse_scan_rule(rule) -> (markers, states)      one ``MARKERS=STATES`` rule
    scan_queue(queue, tasks_root, rules, ...)       the selected keys, in file order
    scan_verb(args) -> int                          the ``ops scan_queue`` verb
    ops_cli_main(argv=None) -> int                  that verb as ``python3 -m pgai_agent_kanban.ops`` runs it
    SNAPSHOT_SECTIONS                               the snapshot's sections, in order
    snapshot(queue, tasks_root, id_pattern)         [(name, status, stdout, stderr)]
    main(argv=None) -> int
"""

from __future__ import annotations

import io
import os
import re
import sys
from pathlib import Path

# Run by file path (``python3 .../queue_scan.py``) or loaded from a file
# outside its package, this module has no parent package and the interpreter
# puts only its own directory on sys.path, so the package imports below
# would not resolve. Put this file's own package root -- the directory
# holding the pgai_agent_kanban/ this file sits in -- at the front of
# sys.path so they resolve from the same tree, never another. Imported as a
# package member, sys.path is left untouched.
if not __package__:
    _OWN_PACKAGE_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.realpath(__file__))))
    if _OWN_PACKAGE_ROOT not in sys.path:
        sys.path.insert(0, _OWN_PACKAGE_ROOT)

from pgai_agent_kanban.lib.md_sections import (  # noqa: E402
    CANONICAL_STATES,
    read_section_uncommented,
    section_value,
)
from pgai_agent_kanban.lib.ops_errors import NO_CLOBBER_MARKER, IoError, OpsError  # noqa: E402
from pgai_agent_kanban.lib.queue_task_id_scan import print_malformed_entries  # noqa: E402

__all__ = [
    "CANONICAL_MARKERS",
    "IoError",
    "OpsError",
    "SNAPSHOT_SECTIONS",
    "bracket_marker",
    "main",
    "ops_cli_main",
    "parse_scan_rule",
    "scan_queue",
    "scan_verb",
    "snapshot",
]

#: The five marker characters a queue line may carry, in state order:
#: BACKLOG, WAITING, WORKING, BLOCKED, DONE/WONT-DO.
CANONICAL_MARKERS: tuple[str, ...] = (" ", "W", "A", "B", "x")


def bracket_marker(content: str) -> str:
    """Return the marker a queue line's bracket *content* reads as.

    Surrounding whitespace is dropped, so ``[ W ]`` reads "W".  A bracket
    holding only whitespace (``[ ]``) reads as the pending marker " "; the
    empty ``[]`` alias reads as "" so a reader can tell the two apart (the
    wake's pending scan serves ``[ ]`` lines and leaves ``[]`` ones alone).
    """
    stripped = content.strip()
    if stripped:
        return stripped
    return " " if content else ""


# A queue line as the wake's scans read it: an optional "- ", a bracketed
# marker, then the key and an optional description.
_QUEUE_LINE_RE = re.compile(r"^\s*-?\s*\[([^\]\n]*)\]\s+(\S+)(?:\s+.*)?$")


#: A State body that is BLOCKED with a remark after it: the word, then a
#: character that is no letter, digit or hyphen.
_BLOCKED_WITH_REMARK = re.compile(r"BLOCKED(?:[^\w-]|_)")


def _task_state_body(status_file: Path) -> tuple[str, bool]:
    """Return the ``## State`` body of *status_file* and whether it names a task state.

    The body is stripped and uppercased, ``""`` when the file does not
    exist, the heading is absent, or the body is empty.  HTML comments are
    dropped (the template's ``<!-- One of: ... -->`` line above the value);
    the rest of the body is used whole (no first-line or bold handling), so
    a value reads exactly as the writer left it.

    The flag is True when the State value -- read liberally, through
    :func:`pgai_agent_kanban.lib.md_sections.section_value` (first line,
    bold unwrapped) -- is one of the six task states.  ``BACKLOG
    (requeued)`` reads False; ``**BLOCKED**`` reads True, though its body
    is not ``BLOCKED``.  A ``BLOCKED`` with a remark after it (``BLOCKED:
    why``, ``BLOCKED (why)``) reads as ``("BLOCKED", True)``; a longer word
    such as ``BLOCKEDISH`` does not.

    Raises:
        IoError: The file exists but cannot be read (an OS error, or bytes
                 that are not valid UTF-8).  :func:`scan_queue` catches it
                 per task, so one bad file never fails a whole scan.
    """
    if not status_file.is_file():
        return "", False
    try:
        text = status_file.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise IoError(f"scan_queue: cannot read {status_file}: {exc}") from exc
    body = (read_section_uncommented(text, "State") or "").upper()
    if _BLOCKED_WITH_REMARK.match(body):
        return "BLOCKED", True
    return body, section_value(text, "State").upper() in CANONICAL_STATES


def _narrate_unreadable_status(key: str, status_file: Path, exc: IoError) -> None:
    """Name a task :func:`scan_queue` left out because its status.md is unreadable.

    One stderr line: the key, the file, the reason, and that the rest of
    the scan went on.  The wake's log captures it, so the bad file is named
    on every firing until it is fixed.
    """
    reason = str(exc.__cause__ or exc)
    print(
        f"scan_queue: WARNING: skipped {key}: cannot read {status_file} ({reason}); "
        "the other tasks are still scanned. To bring the task back, rewrite the "
        "file as valid UTF-8 (iconv -f utf-8 -t utf-8 -c drops the invalid bytes)",
        file=sys.stderr,
    )


def _narrate_missing_folder(key: str, task_dir: Path) -> None:
    """Name a queue line :func:`scan_queue` left out because its task has no folder.

    One stderr line: the key, the folder that is not there, and how to take
    the line away. The wake's log captures it, so the line is named on every
    firing until it is removed, while the tasks behind it are still served.
    """
    project = task_dir.parent.parent.name
    print(
        f"scan_queue: WARNING: skipped {key}: its queue line names no task folder ({task_dir} does not exist); "
        f"the other tasks are still scanned. When the task was deleted, finish the delete to take the line "
        f"away: delete.sh --project {project} --key {key} --force",
        file=sys.stderr,
    )


def parse_scan_rule(rule: str) -> tuple[frozenset[str], frozenset[str] | None]:
    """Parse a ``MARKERS=STATES`` scan rule for :func:`scan_queue`.

    MARKERS is one or more queue-marker characters (space for pending);
    the two characters ``[]`` inside it name the empty-bracket alias, which
    a rule matches only when it names it.  STATES is ``*`` (any state,
    status.md need not exist) or a comma list of ``## State`` values, where
    an empty item stands for a task with no usable state: an empty or
    absent ``## State``, no status.md at all, or a value that is none of
    the six task states (``BACKLOG (requeued)``).  ``" B=,BACKLOG"``
    selects ``[ ]`` and ``[B]`` lines whose task is BACKLOG or has no usable
    state, so the wake's prep stage blocks the latter visibly;
    ``" []=WAITING"`` selects ``[ ]`` and ``[]`` lines whose task is WAITING.

    Returns:
        ``(markers, states)``: the marker strings (see
        :func:`bracket_marker`; "" is the alias) and the states, or
        ``None`` for ``*``.

    Raises:
        OpsError: no ``=``, no marker, or a character that is not a marker.
    """
    marker_text, sep, states = rule.partition("=")
    if not sep or not marker_text:
        raise OpsError(f"scan_queue: rule {rule!r} is not MARKERS=STATES " "(for example 'W=*' or ' B=,BACKLOG')")
    alias = "[]" in marker_text
    chars = marker_text.replace("[]", "")
    unknown = sorted({char for char in chars if char not in CANONICAL_MARKERS})
    if unknown:
        raise OpsError(
            f"scan_queue: rule {rule!r} names {', '.join(map(repr, unknown))}, "
            "not one of the queue markers ' ', 'W', 'A', 'B', 'x'"
        )
    markers = frozenset(chars) | ({""} if alias else set())
    if states.strip() == "*":
        return markers, None
    return markers, frozenset(item.strip().upper() for item in states.split(","))


def scan_queue(
    queue_file: Path | str,
    tasks_root: Path | str,
    rules: list[tuple[frozenset[str], frozenset[str] | None]],
    *,
    id_pattern: str | None = None,
    limit: int = 0,
    unreadable: list[Path] | None = None,
) -> list[str]:
    """Return the keys of queue lines selected by *rules*, in file order.

    A line is selected when its marker (read by :func:`bracket_marker`) is
    one of the markers of the first rule that names it, and its
    task's ``## State`` body — read from ``<tasks_root>/<key>/status.md``
    through :func:`pgai_agent_kanban.lib.md_sections.read_section_uncommented`,
    stripped and uppercased, ``""`` when there is no status.md or no value
    — is one of that rule's states (or the rule's states are ``None``:
    any).  A rule naming the empty state also selects a task whose State
    value is none of the six task states (see :func:`_task_state_body`).

    Args:
        queue_file: The agent backlog file.
        tasks_root: Directory holding one folder per task key.
        rules:      ``(markers, states)`` pairs, see :func:`parse_scan_rule`.
        id_pattern: A regex every key must match from its start; keys that
                    do not are skipped, so they never become a path.
        limit:      Stop after this many keys; 0 means no limit.
        unreadable: When given, each status.md the scan could not read is
                    appended to it.

    A task whose status.md a rule needs but cannot be read -- bytes that are
    not valid UTF-8, or an OS error -- is left out of the result and named
    in one stderr line; the other tasks are still scanned, so one bad file
    never empties a whole queue's scan.  A rule whose states are ``None``
    never reads status.md, so such a task is still selected by it.

    A line a rule would select for an empty state whose key has no folder
    under *tasks_root* at all (a delete that moved the folder and stopped
    before it removed the line) is left out and named in one stderr line,
    so it never holds up the lines behind it.  A folder that is there but
    has no status.md, or an empty one, is still selected, so the wake
    blocks it.  The folder is tested only for a line whose status.md gave
    no state; a line with a readable state costs no extra test.

    Raises:
        IoError: the queue file cannot be read.
    """
    path = Path(queue_file)
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise IoError(f"scan_queue: cannot read queue file {path}: {exc}") from exc
    canonical = re.compile(id_pattern) if id_pattern else None
    found: list[str] = []
    for line in text.splitlines():
        m = _QUEUE_LINE_RE.match(line)
        if m is None:
            continue
        key = m.group(2)
        if canonical is not None and not canonical.match(key):
            continue
        marker = bracket_marker(m.group(1))
        rule = next((r for r in rules if marker in r[0]), None)
        if rule is None:
            continue
        states = rule[1]
        if states is not None:
            status_file = Path(tasks_root) / key / "status.md"
            try:
                state, is_task_state = _task_state_body(status_file)
            except IoError as exc:
                _narrate_unreadable_status(key, status_file, exc)
                if unreadable is not None:
                    unreadable.append(status_file)
                continue
            if state not in states and (is_task_state or "" not in states):
                continue
            if not state and not status_file.parent.is_dir():
                _narrate_missing_folder(key, status_file.parent)
                continue
        found.append(key)
        if limit and len(found) >= limit:
            break
    return found


def scan_verb(args: list[str]) -> int:
    """Run the ``scan_queue QUEUE_FILE TASKS_ROOT ID_PATTERN LIMIT RULE...`` verb.

    Prints each selected key on its own line and returns 0, or prints the
    usage line to stderr and returns 1 when the arguments are short or
    LIMIT is not a number. An empty ID_PATTERN keeps every key.

    Raises:
        OpsError: a RULE is not ``MARKERS=STATES`` (the caller prints it and
                  exits 1).
        IoError:  the queue file cannot be read (the caller exits 4).
    """
    if len(args) < 5 or not args[3].isdigit():
        print(
            "write scan_queue: QUEUE_FILE, TASKS_ROOT, ID_PATTERN, LIMIT (a "
            "number, 0 for all) and at least one MARKERS=STATES rule are required",
            file=sys.stderr,
        )
        return 1
    rules = [parse_scan_rule(rule) for rule in args[4:]]
    for key in scan_queue(Path(args[0]), Path(args[1]), rules, id_pattern=args[2] or None, limit=int(args[3])):
        print(key)
    return 0


def ops_cli_main(argv: list[str] | None = None) -> int:
    """Run ``scan_queue QUEUE_FILE TASKS_ROOT ID_PATTERN LIMIT RULE...`` as the ops CLI does.

    *argv* (default ``sys.argv[1:]``) starts with the verb, as
    ``python3 -m pgai_agent_kanban.ops`` passes it. An OpsError the scan
    raises is printed to stderr and exits with the ops CLI's code, so the
    verb's output and exit status are those of ``ops.write._cli_main``,
    which serves the same verb; ``ops/__main__.py`` routes it here so a scan
    loads no ops verb module.
    """
    args = sys.argv[1:] if argv is None else list(argv)
    try:
        return scan_verb(args[1:])
    except OpsError as exc:
        print(exc, file=sys.stderr)
        return _ops_cli_exit_code(exc)


# ---------------------------------------------------------------------------
# The snapshot: every scan the wake makes of one queue, in one start
# ---------------------------------------------------------------------------

#: ``(name, kind, arguments)`` per snapshot section, in output order. A
#: ``scan`` section's arguments are the ``LIMIT RULE...`` the wake passes to
#: ``ops scan_queue``; a ``malformed`` section's is the id gate's marker class.
SNAPSHOT_SECTIONS: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    ("pending", "scan", ("1", " B=,BACKLOG")),
    ("waiting", "scan", ("0", "W=,WAITING,BACKLOG,WORKING", " []=WAITING")),
    ("blocked", "scan", ("0", "B=BLOCKED")),
    ("active", "scan", ("0", "A=*", "BW []=DONE,WONT-DO")),
    ("malformed-pending", "malformed", (" B",)),
    ("malformed-waiting", "malformed", ("W ",)),
    ("malformed-blocked", "malformed", ("B",)),
    ("malformed-active", "malformed", ("A",)),
)

_SNAPSHOT_USAGE = (
    "queue_scan: usage: snapshot QUEUE TASKS_ROOT ID_PATTERN, e.g. python3 -m pgai_agent_kanban.lib.queue_scan "
    "snapshot tasks/queues/coder_backlog.md tasks '^(CLAUDE-)?[A-Z]+-[0-9]{8}-([0-9]{3}|[1-9][0-9]{3,5})-[a-z0-9-]+$'"
)


def _ops_cli_exit_code(exc: OpsError) -> int:
    """The ``ops`` CLI's exit code for an error a scan raises: 4 for IoError, else 1.

    The subset of ``ops.errors.cli_exit_code`` a scan can reach (the scan
    raises no other ops error), kept here so the snapshot loads no ops
    module; like that table, a message carrying the no-clobber marker
    exits 3.
    """
    if isinstance(exc, IoError):
        return 4
    return 3 if NO_CLOBBER_MARKER in str(exc) else 1


def _run_captured(run) -> tuple[int, str, str]:
    """Run *run()* with stdout and stderr captured, as a separate process would end.

    Returns ``(status, stdout, stderr)``: *run*'s return value; or, for an
    OpsError, its message on stderr and the ops CLI's exit code; or, for any
    other exception, its traceback on stderr and 1, the interpreter's status
    for an uncaught exception.
    """
    out, err = io.StringIO(), io.StringIO()
    saved = sys.stdout, sys.stderr
    sys.stdout, sys.stderr = out, err
    try:
        try:
            status = run()
        except OpsError as exc:
            print(exc, file=sys.stderr)
            status = _ops_cli_exit_code(exc)
        except Exception:  # an exception the separate call would not catch either
            import traceback

            traceback.print_exc()
            status = 1
    finally:
        sys.stdout, sys.stderr = saved
    return status, out.getvalue(), err.getvalue()


def snapshot(queue_file: str, tasks_root: str, id_pattern: str) -> list[tuple[str, int, str, str]]:
    """Return ``(name, status, stdout, stderr)`` for every :data:`SNAPSHOT_SECTIONS` entry, in order.

    Each section is what its separate call would exit with and print (see
    the module docstring); the sections share nothing but the arguments.
    """
    results = []
    for name, kind, extra in SNAPSHOT_SECTIONS:
        if kind == "scan":
            args = [queue_file, tasks_root, id_pattern, *extra]
            status, out, err = _run_captured(lambda args=args: scan_verb(args))
        else:
            marker_class = extra[0]
            status, out, err = _run_captured(
                lambda marker_class=marker_class: print_malformed_entries(queue_file, marker_class, id_pattern)
            )
        results.append((name, status, out, err))
    return results


def snapshot_output(sections: list[tuple[str, int, str, str]]) -> str:
    """Frame *sections* as the snapshot's stdout: four NUL-terminated fields each."""
    fields = []
    for name, status, out, err in sections:
        fields.extend((name, str(status), out.replace("\0", ""), err.replace("\0", "")))
    return "".join(f"{field}\0" for field in fields)


def main(argv: list[str] | None = None) -> int:
    """Run the command line; return the exit status."""
    argv = sys.argv[1:] if argv is None else list(argv)
    if argv[:1] in (["--help"], ["-h"]):
        print(__doc__)
        return 0
    if len(argv) != 4 or argv[0] != "snapshot":
        print(_SNAPSHOT_USAGE, file=sys.stderr)
        return 1
    sys.stdout.write(snapshot_output(snapshot(argv[1], argv[2], argv[3])))
    return 0


if __name__ == "__main__":
    sys.exit(main())
