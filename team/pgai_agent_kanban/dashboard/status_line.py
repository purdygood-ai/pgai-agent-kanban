#!/usr/bin/env python3
"""
status_line.py — the facts the dashboard's bottom status line renders,
gathered in one process.

``team/scripts/dashboard/status-bottom.sh`` renders the bottom status line
for the global bar and for a per-project drill bar. Formatting (glyphs,
colour markup, segment order, the width budget) stays in that script; the
file-system facts behind the flag segments come from one call to this
module instead of one Python process per halt scope, per draining token and
per bug file:

* every stop in force -- each project's ``HALT`` and ``HALT-AFTER``, and
  the kanban root's ``HALT`` -- with a draining token already put into
  words by :func:`pgai_agent_kanban.halt_after.token.describe_token`;
* how many HUMAN-APPROVE gate tasks are pending (WAITING or BACKLOG, and not retired by a cancel);
* how many open bugs the deferral posture holds back, per deferral scope.

The same bug reading serves two more dashboard surfaces:
:func:`bug_status_split` (the Metrics pane's open / deferred /
needs-operator bug line) and :func:`needs_operator_keys` (the attention
pane's NEEDS OPERATOR section), so every pane that counts bugs agrees.

The deferral posture itself (is deferral on, at which level, until which
version) is resolved before this module is called -- by
:func:`pgai_agent_kanban.lib.defer_posture.scope_summaries`, through the
dashboard's ``dashboard_defer_scopes`` -- and arrives here as a LEVEL
argument; this module only counts the bugs a resolved level defers.

Severity decision
-----------------
:func:`severity_defer_decision` and :data:`SEVERITY_VOCABULARY` come from
:mod:`pgai_agent_kanban.lib.defer_posture`, the one Python reader of the
deferral posture: the Python form of ``_disc_severity_defer_decision`` in
``team/scripts/lib/discovery_defer.sh`` -- the per-bug decision discovery
applies -- which must answer exactly as it does: the vocabulary
``low < medium < high < critical`` matched case-insensitively after
trimming surrounding whitespace and then one trailing period; anything else
is ``"unparseable"`` and never deferred. A unit test drives both
implementations with the same inputs.

Usage (CLI)
-----------
::

    python3 -m pgai_agent_kanban.dashboard.status_line facts KANBAN_ROOT \\
        [--halt-scope NAME DIR]... [--defer-count NAME LEVEL [BUGS_DIR...]]...

Prints one line per fact, fields joined by the ASCII unit separator
(0x1F, the dashboard's DFS_SEP), in this order:

* ``halt<SEP>STATE<SEP>SCOPE<SEP>DESCRIBED_EVENT`` -- one per stop in
  force (STATE ``halted`` or ``draining``; a project with both prints the
  ``halted`` line first), or one ``unknown`` line for a scope that cannot be
  read, in ``--halt-scope`` order; a scope whose directory is missing or
  that is not halted prints nothing;
* ``approvals<SEP>N`` -- always exactly one line;
* ``defer<SEP>NAME<SEP>N`` -- one per ``--defer-count``, in order.

::

    python3 -m pgai_agent_kanban.dashboard.status_line deferred-ids BUGS_DIR LEVEL

Prints the compact ID (``BUG-NNNN``, else the file stem) of every open bug
in BUGS_DIR the LEVEL defers, one per line, in file-name order.

Exit codes: 0 always for a well-formed call (unreadable files are skipped);
2 for a malformed argument list (argparse's usage error).
"""

from __future__ import annotations

import argparse
import dataclasses
import pathlib
import re
import sys
from collections.abc import Iterable, Sequence

# Run by file path (``python3 .../status_line.py``) or loaded from a file
# outside its package, this module has no parent package and the interpreter
# puts only its own directory on sys.path, so the package imports below would
# not resolve. Put this file's own package root -- the directory holding the
# pgai_agent_kanban/ this file sits in -- at the front of sys.path so the
# imports resolve from the same tree, never another. Imported as a package
# member, sys.path is left untouched.
if not __package__:
    _OWN_PACKAGE_ROOT = str(pathlib.Path(__file__).resolve().parents[2])
    if _OWN_PACKAGE_ROOT not in sys.path:
        sys.path.insert(0, _OWN_PACKAGE_ROOT)

from pgai_agent_kanban.dashboard.halt_state import halt_stops, read_halt  # noqa: E402
from pgai_agent_kanban.dashboard.scan_human_approvals import collect_pending_approvals  # noqa: E402
from pgai_agent_kanban.halt_after.token import describe_token  # noqa: E402
from pgai_agent_kanban.lib.file_text import read_text_or_none  # noqa: E402
from pgai_agent_kanban.lib.ledger_filename_contract import ledger_sort_key  # noqa: E402
from pgai_agent_kanban.lib.defer_posture import (  # noqa: E402
    SEVERITY_VOCABULARY,
    severity_defer_decision,
)
from pgai_agent_kanban.lib.terminal_states import (  # noqa: E402
    NEEDS_OPERATOR_STATE,
    canonical_state,
)
from pgai_agent_kanban.task_status import section_value  # noqa: E402

__all__ = [
    "BugStatusSplit",
    "FIELD_SEP",
    "GLOBAL_SCOPE",
    "SEVERITY_VOCABULARY",
    "bug_status_split",
    "deferred_bug_ids",
    "halt_rows",
    "needs_operator_keys",
    "pending_approval_count",
    "severity_defer_decision",
    "status_facts",
]

#: The dashboard's field separator (DFS_SEP in dashboard/lib/defer_scope.sh):
#: not whitespace, so bash ``read`` keeps empty fields.
FIELD_SEP = "\x1f"

#: The scope word for the kanban-root sentinels.
GLOBAL_SCOPE = "GLOBAL"

# A bug's "## Status" is read as pgai_agent_kanban.board.read_intake_status
# reads it for the dashboard's bug cards (the first token of
# task_status.section_value, read through terminal_states.canonical_state, so
# "open," and "**open**" are "open"), and its "**Severity:**" as discovery reads it
# (_disc_bug_severity), so a count here can never disagree with either.
_BUG_SEVERITY_RE = re.compile(r"\*\*Severity:\*\*\s*(.+)", re.IGNORECASE)
_COMPACT_BUG_ID_RE = re.compile(r"(BUG-[0-9]+)", re.IGNORECASE)


# ---------------------------------------------------------------------------
# HALT / HALT-AFTER
# ---------------------------------------------------------------------------


def halt_rows(
    scopes: Iterable[tuple[str, pathlib.Path | str]],
) -> list[tuple[str, str, str]]:
    """Return ``(state, scope, described_event)`` for every stop in force.

    *scopes* is ``(scope_name, directory)`` pairs in display order --
    ``GLOBAL`` and the kanban root first, then each project and its own
    root. A project gives one row per stop :func:`halt_stops` lists, the
    ``halted`` row first, so a ``HALT-AFTER`` pending beside a ``HALT`` is
    named too. ``GLOBAL`` gives a row for the root ``HALT`` only:
    HALT-AFTER is for one project, so a file of that name at the kanban
    root is no stop. A directory that does not exist, or that holds no
    stop, gives no row. *described_event* is the draining token in words
    (``"until v1.2.3"``, ``"coder"``); it is ``""`` for a halted row and for
    a draining row without a token. A directory whose stops cannot be read
    gives one ``("unknown", scope, "")`` row: an unread state is never shown
    as no stop.
    """
    rows: list[tuple[str, str, str]] = []
    for scope, directory in scopes:
        root = pathlib.Path(directory)
        if not root.is_dir():
            continue
        try:
            if scope == GLOBAL_SCOPE:
                halt = read_halt(root)
                stops = [halt] if halt else []
            else:
                stops = halt_stops(root)
        except Exception:  # noqa: BLE001 -- an unread halt state shows as unknown, never as no stop
            rows.append(("unknown", scope, ""))
            continue
        for state, event in stops:
            if state == "halted":
                rows.append(("halted", scope, ""))
                continue
            described = ""
            if event:
                try:
                    described = describe_token(event)
                except Exception:  # noqa: BLE001 -- show the raw token instead
                    described = event
            rows.append(("draining", scope, described))
    return rows


# ---------------------------------------------------------------------------
# APPROVAL
# ---------------------------------------------------------------------------


def pending_approval_count(kanban_root: pathlib.Path | str) -> int:
    """Return how many HUMAN-APPROVE gates are pending approval.

    The gates ``scan_human_approvals.collect_pending_approvals`` returns --
    the list the attention pane, the human-review window and GET /approvals
    show: WAITING or BACKLOG, in a project the dashboard lists, and still
    counted for its version's cut (a gate a cancel retired is not pending).
    """
    return len(collect_pending_approvals(kanban_root))


# ---------------------------------------------------------------------------
# Deferred bugs
# ---------------------------------------------------------------------------


@dataclasses.dataclass(frozen=True)
class _IntakeRecord:
    """One intake file as the dashboard counts it."""

    path: pathlib.Path
    status: str  # first token of ``## Status`` through ``canonical_state``; "" when absent
    severity: str  # the ``**Severity:**`` value, trimmed; "" when absent


def _intake_records(intake_dir: pathlib.Path | str) -> list[_IntakeRecord]:
    """Return every readable ``*.md`` intake file in *intake_dir*, in ledger-number order.

    Ordered by :func:`ledger_sort_key`: by the number a ``BUG-``/``PRIORITY-``
    name carries (e.g. ``BUG-9999`` comes before ``BUG-10000``), then by name.

    README files and unreadable files are skipped; a missing directory
    yields ``[]``. Subdirectories (an archive) are not descended into.
    """
    directory = pathlib.Path(intake_dir)
    if not directory.is_dir():
        return []
    records: list[_IntakeRecord] = []
    for item_file in sorted(directory.glob("*.md"), key=lambda p: ledger_sort_key(p.name)):
        if not item_file.is_file() or item_file.name.upper().startswith("README"):
            continue
        text = read_text_or_none(item_file)
        if text is None:
            continue
        status = section_value(text, "Status", closed_fences=True).split()
        severity = _BUG_SEVERITY_RE.search(text)
        records.append(
            _IntakeRecord(
                path=item_file,
                status=canonical_state(status[0]) if status else "",
                severity=severity.group(1).strip() if severity else "",
            )
        )
    return records


def deferred_bug_ids(bugs_dir: pathlib.Path | str, level: str) -> list[str]:
    """Return the compact IDs of the open bugs in *bugs_dir* *level* defers.

    A bug is a candidate when its ``## Status`` is ``open``; README files
    are skipped. Its ``**Severity:**`` value is judged by
    :func:`severity_defer_decision`. The ID is the file stem's leading
    ``BUG-<digits>`` (the form every bug card displays), else the whole
    stem. A missing directory yields ``[]``.
    """
    ids: list[str] = []
    for record in _intake_records(bugs_dir):
        if record.status != "open":
            continue
        if severity_defer_decision(record.severity, level) != "deferred":
            continue
        compact = _COMPACT_BUG_ID_RE.match(record.path.stem)
        ids.append(compact.group(1) if compact else record.path.stem)
    return ids


@dataclasses.dataclass(frozen=True)
class BugStatusSplit:
    """A project's live bug count, split by what each bug is waiting on.

    Attributes:
        open:           ``open`` bugs the resolved level keeps (they can
                        trigger or join a bugfix RC).
        deferred:       ``open`` bugs the resolved level defers -- the same
                        bugs :func:`deferred_bug_ids` lists.
        needs_operator: bugs at ``needs-operator``, waiting on an operator
                        answer in the inbox.
    """

    open: int = 0
    deferred: int = 0
    needs_operator: int = 0

    @property
    def total(self) -> int:
        """Every bug the split counts."""
        return self.open + self.deferred + self.needs_operator


def bug_status_split(bugs_dir: pathlib.Path | str, level: str = "") -> BugStatusSplit:
    """Return *bugs_dir*'s open / deferred / needs-operator bug counts.

    An ``open`` bug counts as deferred when :func:`severity_defer_decision`
    says *level* defers it, else as open; pass ``""`` for *level* when the
    resolved posture is not deferring, so nothing is deferred. A bug whose
    ``## Status`` reads as ``needs-operator`` (``terminal_states.canonical_state``)
    counts as needs-operator. Every other status (``running``, closed
    states) is not counted. A missing directory gives all zeros.
    """
    open_count = deferred = needs_operator = 0
    for record in _intake_records(bugs_dir):
        if record.status == "open":
            if level and severity_defer_decision(record.severity, level) == "deferred":
                deferred += 1
            else:
                open_count += 1
        elif canonical_state(record.status) == NEEDS_OPERATOR_STATE:
            needs_operator += 1
    return BugStatusSplit(open=open_count, deferred=deferred, needs_operator=needs_operator)


def needs_operator_keys(intake_dir: pathlib.Path | str) -> list[str]:
    """Return the key (file name without ``.md``) of every needs-operator item in *intake_dir*.

    *intake_dir* is a project's ``bugs/`` or ``priority/`` directory; the
    key is what ``ops.write.set_needs_operator`` writes as the item's inbox
    entry Source. File-name order; a missing directory yields ``[]``.
    """
    return [
        record.path.stem
        for record in _intake_records(intake_dir)
        if canonical_state(record.status) == NEEDS_OPERATOR_STATE
    ]


# ---------------------------------------------------------------------------
# All facts, one call
# ---------------------------------------------------------------------------


def status_facts(
    kanban_root: pathlib.Path | str,
    halt_scopes: Sequence[tuple[str, pathlib.Path | str]],
    defer_counts: Sequence[tuple[str, str, Sequence[pathlib.Path | str]]],
) -> list[tuple[str, ...]]:
    """Return every fact the status line needs, as field tuples.

    ``("halt", state, scope, described_event)`` per active halt scope, then
    ``("approvals", n)``, then ``("defer", name, n)`` per *defer_counts*
    entry ``(name, level, bugs_dirs)`` -- n summed over its bug directories.
    n of ``approvals`` is ``unknown`` when a project folder cannot be read,
    so the halt rows of the projects that can are still reported.
    """
    facts: list[tuple[str, ...]] = [
        ("halt", state, scope, described) for state, scope, described in halt_rows(halt_scopes)
    ]
    try:
        approvals = str(pending_approval_count(kanban_root))
    except OSError:
        approvals = "unknown"
    facts.append(("approvals", approvals))
    for name, level, bugs_dirs in defer_counts:
        total = sum(len(deferred_bug_ids(bugs_dir, level)) for bugs_dir in bugs_dirs)
        facts.append(("defer", name, str(total)))
    return facts


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="status_line.py",
        description=(
            "Gather the facts the dashboard's bottom status line renders "
            "(halt scopes, pending approvals, deferred-bug counts) in one call."
        ),
    )
    sub = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")

    facts = sub.add_parser(
        "facts",
        help="print halt, approvals and defer facts, one per line",
        description=(
            "Print one line per fact, fields joined by the 0x1F unit "
            "separator: halt<SEP>STATE<SEP>SCOPE<SEP>DESCRIBED_EVENT per "
            "active scope, approvals<SEP>N, then defer<SEP>NAME<SEP>N per "
            "--defer-count."
        ),
    )
    facts.add_argument(
        "kanban_root", metavar="KANBAN_ROOT", help="the kanban root whose projects/*/tasks are scanned for approvals"
    )
    facts.add_argument(
        "--halt-scope",
        nargs=2,
        action="append",
        default=[],
        metavar=("NAME", "DIR"),
        help="a halt scope to check, in display order: its name (GLOBAL or a "
        "project) and the directory holding its HALT / HALT-AFTER files",
    )
    facts.add_argument(
        "--defer-count",
        nargs="+",
        action="append",
        default=[],
        metavar="NAME LEVEL BUGS_DIR",
        help="count open bugs LEVEL (low, medium or high) defers across zero "
        "or more BUGS_DIR directories, reported under NAME",
    )

    ids = sub.add_parser(
        "deferred-ids",
        help="print the IDs of the open bugs a level defers",
        description="Print the compact ID of every open bug in BUGS_DIR that LEVEL defers.",
    )
    ids.add_argument("bugs_dir", metavar="BUGS_DIR", help="a project's bugs/ directory")
    ids.add_argument("level", metavar="LEVEL", help="the resolved deferral level: low, medium or high")
    return parser


def main(argv: list[str] | None = None) -> int:
    """Run the status-line CLI: print the bottom status line's facts.

    ``facts KANBAN_ROOT [--halt-scope NAME DIR ...] [--defer-count NAME LEVEL
    [BUGS_DIR ...] ...]`` prints one 0x1F-separated fact per line;
    ``deferred-ids BUGS_DIR LEVEL`` prints one deferred open bug ID per line.
    Exit codes: 0 printed; 2 usage error (argparse, including a
    ``--defer-count`` with fewer than NAME and LEVEL).
    """
    parser = _build_parser()
    args = parser.parse_args(argv)

    if args.command == "deferred-ids":
        for bug_id in deferred_bug_ids(args.bugs_dir, args.level):
            print(bug_id)
        return 0

    defer_counts = []
    for entry in args.defer_count:
        if len(entry) < 2:
            parser.error("--defer-count needs NAME and LEVEL, then zero or more BUGS_DIR")
        defer_counts.append((entry[0], entry[1], entry[2:]))
    halt_scopes = [(name, directory) for name, directory in args.halt_scope]
    for fact in status_facts(args.kanban_root, halt_scopes, defer_counts):
        print(FIELD_SEP.join(fact))
    return 0


if __name__ == "__main__":
    sys.exit(main())
