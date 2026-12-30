#!/usr/bin/env python3
"""
items.py — intake-item scans for the discovery pipeline's bash stages.

Each command prints exactly what its bash caller captures and writes its
narration to stderr; none of them moves, renames or quarantines a file (the
bash stage does that from the output).

Commands (``python3 -m pgai_agent_kanban.discovery.items <command> ...``):

  scan DIR ID_PREFIX [REJECTED_FILE] [REQUIREMENTS_DIR]
      Print one absolute path per line for each item in DIR that is a
      candidate for the next bundle, in file-name order. An item is a
      candidate when its file name matches the canonical pattern for
      ID_PREFIX (``BUG-`` or ``PRIORITY-``; ``PRIORITY-`` also accepts a
      ``vX.Y.Z-bugfix-<slug>.md`` name) and its ``## Status`` is ``open``
      or absent. A ``running`` item that no bundle in REQUIREMENTS_DIR
      lists at all is orphaned -- the bundle that set it running was
      archived, purged or deleted -- and is offered again, with a
      ``WARNING:`` stderr line naming it. Every other item is left out:
      a ``needs-operator`` item (waiting on an operator answer) and one in
      a closed state (``done``, ``wont-do``, ``duplicate``) with a
      ``skipping <name>: ...`` stderr line; a ``running`` item every
      listing bundle has closed -- carried, which is how a release leaves
      an item it shipped without fixing (see
      pgai_agent_kanban.lib.bundle_items) -- with a ``skipping <name>:
      carried ...`` stderr line, since the discovery pass converts it to
      ``needs-operator`` (pgai_agent_kanban.discovery.carried) rather than
      bundling it again; a ``running`` item a live bundle lists,
      silently; and an ``open`` item an ``open`` requirement above the
      last release lists as a ride-along, with a ``skipping <name>: listed
      as a ride-along ...`` stderr line, since that requirement's plan
      tickets it (pgai_agent_kanban.lib.bundle_items.ride_along_holders);
      it is offered again once no such requirement lists it. The status is the first word of ``## Status`` as
      lib.terminal_states.canonical_state reads it (``wont-do, see x``
      is closed). A file that cannot be read is left out with a
      ``skipping <name>: cannot be read (<reason>)`` stderr line; a DIR
      that cannot be listed still raises. The scan itself writes no item file. A name
      that does not match is reported on stderr as
      ``ERROR: rejecting <name>: <reason>`` and, when REJECTED_FILE is
      given, appended there as ``<name>\\t<reason>``. The backlog cache is
      not consulted: its markers are derived from the same headers.
      REQUIREMENTS_DIR defaults to the ``requirements`` directory beside
      DIR.
  record-rejection STATE_FILE NAME COUNT WHEN [REASON]
      Rewrite STATE_FILE with NAME's row set to ``NAME\\tCOUNT\\tWHEN\\tREASON``
      (appended last), keeping every other row as written. Like
      forget-rejection, the rewrite is atomic: a concurrent reader sees the
      old table or the new one, never a partial file.
  forget-rejection STATE_FILE NAME
      Rewrite STATE_FILE without NAME's row. A missing file is left missing.
  quarantine-name REJECTED_DIR NAME
      Print the name a file called NAME is quarantined under in
      REJECTED_DIR: NAME itself when REJECTED_DIR holds no file of that
      name, else the first of ``<stem>-2.md``, ``<stem>-3.md``, ... (the
      counter goes before ``.md``, or at the end of a name without it) that
      REJECTED_DIR does not hold, so an earlier rejected file is never
      overwritten.
  suggest-name NAME ID_PREFIX DIR
      Print a name the ledger gate accepts for the rejected NAME:
      ``<PREFIX>-NNNN-<slug>.md``, keeping NAME's own ledger number or
      else taking DIR's next free one
      (pgai_agent_kanban.lib.ledger_filename_contract.suggest_valid_name).
  locate-quarantined PROJECT_ROOT REJECTED_DIR NAME
      Print ``<path>\t<restore-dir>`` for the quarantined file called NAME:
      where it sits now -- REJECTED_DIR (the project's rejected/ directory)
      first, then the legacy priority/.rejected/, bugs/.rejected/ and
      requirements/.rejected/ under PROJECT_ROOT -- and the intake directory
      recovery moves it back into, read from its .reason sidecar
      (original_dir, then original_type) or else its BUG-/PRIORITY- prefix.
      <restore-dir> is empty when its origin cannot be told. Prints nothing
      when no quarantined file has that name (see
      pgai_agent_kanban.dashboard._rejected.find_quarantined).
  collisions BUGS_DIR SCANNER_DIR
      Print one ``WARNING: <message>`` line on stderr per BUG-NNNN number
      two bug files share, using detect_duplicate_bug_ids from the
      lib/bug_scanner.py under SCANNER_DIR (the pm-agent directory).
  order FILES
      Print the newline-separated item lines in FILES (each a path,
      optionally followed by a tab and an annotation) with every item whose
      file carries a filled ``## Known Issue Carry Forward`` field first,
      each group in its given order. Blank lines are dropped.
  severity FILE
      Print the text after ``**Severity:**`` in FILE, stripped, or an empty
      line when there is none.
  bug-ages
      Read one bug file path per line on stdin and print
      ``<path>\t<age>\t<date>`` for each, in input order: <date> is the
      text after the file's ``**Date:**`` header line, stripped, and <age>
      is the whole number of days from that date to today (UTC). Only the
      leading ``YYYY-MM-DD`` of <date> is read, so a full ISO timestamp
      works too. <age> is ``-`` when the header is missing, the date
      cannot be parsed, or the file cannot be read (never empty, so a bash
      ``read`` splitting on tabs keeps the columns). Blank input lines are
      skipped.
  task-state STATUS_FILE
      Print the ``## State`` value of STATUS_FILE upper-cased: its first
      line once HTML comments are dropped, a bold wrapper unwrapped. Print
      ``UNPARSEABLE`` when the section is absent or empty, or when the file
      cannot be read or is not valid UTF-8 (named in one ``WARNING:``
      stderr line); either way it exits 0.
  task-states TASKS_DIR
      Read one task ID per line on stdin and print ``<ID>\t<STATE>`` for
      each, in input order: STATE is what ``task-state`` prints for
      ``TASKS_DIR/<ID>/status.md``, or ``NO-FOLDER`` when that file does not
      exist. Blank input lines are skipped. A file that cannot be read
      prints its UNPARSEABLE line like any other, so every ID gets a line.
      One process answers a whole queue, which keeps the discovery
      chain-busy check to a few seconds on a project with hundreds of queue
      entries.

Every command exits 0 on success; a wrong argument count prints the usage
on stderr and exits 2. ``--help`` prints this text and exits 0.
"""

from __future__ import annotations

import datetime
import pathlib
import re
import sys
import warnings
from typing import TextIO

# Run by file path (``python3 .../items.py``) or loaded from a file outside
# its package, this module has no parent package and the interpreter puts
# only its own directory on sys.path, so the package import below would not
# resolve. Put this file's own package root -- the directory holding the
# pgai_agent_kanban/ this file sits in -- at the front of sys.path so the
# import resolves from the same tree, never another. Imported as a package
# member, sys.path is left untouched.
if not __package__:
    _OWN_PACKAGE_ROOT = str(pathlib.Path(__file__).resolve().parents[2])
    if _OWN_PACKAGE_ROOT not in sys.path:
        sys.path.insert(0, _OWN_PACKAGE_ROOT)

from pgai_agent_kanban.dashboard._rejected import find_quarantined  # noqa: E402
from pgai_agent_kanban.lib import bundle_items  # noqa: E402
from pgai_agent_kanban.lib.atomic_write import atomic_write  # noqa: E402
from pgai_agent_kanban.lib.bug_filing import load_bug_scanner  # noqa: E402
from pgai_agent_kanban.lib.ledger_filename_contract import (  # noqa: E402
    build_remedy as _ledger_build_remedy,
    ledger_filename_re as _ledger_filename_re,
    ledger_sort_key as _ledger_sort_key,
    suggest_valid_name as _ledger_suggest_valid_name,
)
from pgai_agent_kanban.lib.terminal_states import (  # noqa: E402
    NEEDS_OPERATOR_STATE,
    RUNNING_STATE,
    TERMINAL_STATES,
    canonical_state,
)
from pgai_agent_kanban.task_status import read_section, section_value  # noqa: E402

__all__ = [
    "bug_ages",
    "bug_filed_date",
    "bug_severity",
    "forget_rejection",
    "order_bundle_items",
    "record_rejection",
    "report_bug_id_collisions",
    "scan_unhandled_items",
    "task_state",
    "task_states",
]

# TESTER Path C filenames produced in priority/: v<X.Y.Z>-bugfix-<slug>.md,
# accepted in addition to PRIORITY- names when the prefix is "PRIORITY-".
_PATH_C_RE = re.compile(r"^v[0-9]+\.[0-9]+\.[0-9]+-bugfix-\S+\.md$", re.IGNORECASE)

# BUG- and PRIORITY- are siblings: both use the number-field,
# date-optional-AFTER-the-number form from ledger_filename_contract. Any
# other prefix falls back to the historical loose pattern.
_LEDGER_PREFIXES = {"BUG-", "PRIORITY-"}


def scan_unhandled_items(
    dir_path: pathlib.Path,
    id_prefix: str,
    rejected_file: str = "",
    requirements_dir: pathlib.Path | None = None,
    *,
    err: TextIO = sys.stderr,
) -> list[str]:
    """Return the absolute paths of the bundling candidates in *dir_path*.

    See the ``scan`` command in the module docstring for the rules. Writes
    rejection and skip narration to *err*, and ``<name>\\t<reason>`` lines to
    *rejected_file* when it is non-empty.
    """
    if requirements_dir is None:
        requirements_dir = dir_path.parent / "requirements"
    listings = bundle_items.bundle_listings(requirements_dir)
    carried = bundle_items.carried_names_from(listings)
    listed = frozenset(listings)
    holders = bundle_items.ride_along_holders(requirements_dir)

    if id_prefix.upper() in _LEDGER_PREFIXES:
        canonical_re = _ledger_filename_re(id_prefix)
        path_c_re_active = _PATH_C_RE if id_prefix.upper() == "PRIORITY-" else None
    else:
        canonical_re = re.compile(rf"^{re.escape(id_prefix)}\d{{4,}}-.+\.md$", re.IGNORECASE)
        path_c_re_active = None
    expected_pattern = f"{id_prefix}NNNN-<slug>.md"

    rejected_fh = open(rejected_file, "w", encoding="utf-8") if rejected_file else None
    results: list[str] = []
    try:
        # Offered in ledger-number order (e.g. BUG-9999 before BUG-10000).
        for entry in sorted(dir_path.iterdir(), key=lambda p: _ledger_sort_key(p.name)):
            if not entry.is_file() or not entry.name.endswith(".md"):
                continue
            if entry.name == "README.md":
                continue

            is_path_c = path_c_re_active is not None and path_c_re_active.match(entry.name)
            if not canonical_re.match(entry.name) and not is_path_c:
                # Refuse-and-prescribe: name the defect and the next free
                # number; never rename. stderr only -- stdout is the
                # validated-items stream the caller bundles.
                if id_prefix.upper() in _LEDGER_PREFIXES:
                    rejection_reason = _ledger_build_remedy(entry.name, id_prefix, dir_path)
                else:
                    rejection_reason = f"malformed filename (expected pattern: {expected_pattern})"
                print(f"ERROR: rejecting {entry.name}: {rejection_reason}", file=err)
                if rejected_fh is not None:
                    rejected_fh.write(entry.name + "\t" + rejection_reason + "\n")
                continue

            # The ## Status header is the sole gate; a missing header reads
            # as open. The closed states (lib.terminal_states: done,
            # wont-do, duplicate, with the retired "superseded" read as
            # wont-do) are resolved for good, and needs-operator waits on
            # an operator answer that sets it back to open. running is in
            # flight -- unless every bundle listing the item has closed,
            # which means a release shipped it unfixed (carried: the
            # discovery pass converts it to needs-operator, never bundles
            # it again), or no bundle lists it at all, which means its
            # bundle left requirements/ while it was unfinished (orphaned:
            # offered again).
            # The state is the first word as canonical_state reads it, so
            # "wont-do, superseded" is closed and "running, again" in flight.
            # A file that cannot be read is named and passed over.
            try:
                text = entry.read_text(encoding="utf-8", errors="replace")
            except OSError as exc:
                print(f"skipping {entry.name}: cannot be read ({exc.strerror or exc})", file=err)
                continue
            status_tokens = section_value(text, "Status", closed_fences=True).split()
            if status_tokens:
                word = status_tokens[0].lower()
                status = canonical_state(word)
                if status in TERMINAL_STATES:
                    print(f"skipping {entry.name}: terminal state '{word}'", file=err)
                    continue
                if status == NEEDS_OPERATOR_STATE:
                    print(
                        f"skipping {entry.name}: '{word}' (waiting on an operator-inbox answer,"
                        " which sets it back to open)",
                        file=err,
                    )
                    continue
                if status == RUNNING_STATE:
                    if bundle_items.is_carried(status, entry.name, carried):
                        print(
                            f"skipping {entry.name}: carried -- every bundle listing it closed with"
                            f" it still 'running'; the discovery pass converts it to"
                            f" {NEEDS_OPERATOR_STATE} instead of bundling it again",
                            file=err,
                        )
                        continue
                    if bundle_items.is_orphaned(status, entry.name, listed):
                        print(
                            f"WARNING: re-offering {entry.name}: its ## Status is 'running' but no"
                            f" bundle in {requirements_dir} lists it (the bundle that set it"
                            " running was archived, purged or deleted)",
                            file=err,
                        )
                    else:
                        continue
            # An open requirement that lists the item as a ride-along will
            # ticket it in its own plan; bundling it too would ticket it twice.
            if entry.name in holders:
                print(
                    f"skipping {entry.name}: listed as a ride-along by the open requirement"
                    f" {holders[entry.name]}, whose plan tickets it",
                    file=err,
                )
                continue
            results.append(str(entry.resolve()))
    finally:
        if rejected_fh is not None:
            rejected_fh.close()
    return results


#: Scratch-file prefix for the rejection-count TSV rewrites, so a scratch
#: file left by a killed process names its writer.
_REJECTION_STATE_TMP_PREFIX = ".discovery_rejections_tmp_"


def _write_rejection_state(state_file: pathlib.Path, lines: list[str]) -> None:
    """Replace the rejection-count TSV with *lines*, one per row, atomically.

    Goes through the shared atomic writer: a concurrent reader sees the old
    complete table or the new one, never a partial file, and an existing
    file keeps its permission bits. On failure the ``OSError`` propagates
    and *state_file* is untouched.
    """
    atomic_write(
        state_file,
        "\n".join(lines) + "\n",
        prefix=_REJECTION_STATE_TMP_PREFIX,
        encoding="utf-8",
        preserve_mode=True,
    )


def record_rejection(state_file: pathlib.Path, filename: str, new_count: str, now: str, reason: str = "") -> None:
    """Set *filename*'s row in the rejection-count TSV, appended last (atomic rewrite)."""
    lines = []
    if state_file.is_file():
        for line in state_file.read_text(encoding="utf-8").splitlines():
            parts = line.split("\t")
            if len(parts) >= 2 and parts[0] == filename:
                continue
            lines.append(line)
    lines.append(f"{filename}\t{new_count}\t{now}\t{reason}")
    _write_rejection_state(state_file, lines)


def forget_rejection(state_file: pathlib.Path, filename: str) -> None:
    """Drop *filename*'s row from the rejection-count TSV, if the file exists (atomic rewrite)."""
    if state_file.is_file():
        lines = [
            line
            for line in state_file.read_text(encoding="utf-8").splitlines()
            if not (line.split("\t")[0] == filename)
        ]
        _write_rejection_state(state_file, lines)


def quarantine_name(rejected_dir: pathlib.Path, filename: str) -> str:
    """Return the name *filename* is quarantined under in *rejected_dir*, never one already there.

    *filename* itself when *rejected_dir* holds no entry of that name;
    otherwise the first ``<stem>-N.md`` (N from 2 up; the counter is
    appended to a name without ``.md``) it does not hold.
    """
    if not (rejected_dir / filename).exists():
        return filename
    stem, ext = (filename[:-3], ".md") if filename.endswith(".md") else (filename, "")
    counter = 2
    while (rejected_dir / f"{stem}-{counter}{ext}").exists():
        counter += 1
    return f"{stem}-{counter}{ext}"


def report_bug_id_collisions(bugs_dir: str, scanner_dir: str, *, err: TextIO = sys.stderr) -> None:
    """Write one ``WARNING:`` line to *err* per duplicated BUG number.

    *scanner_dir* is the pm-agent directory; its lib/bug_scanner.py is
    loaded by file path (bug_filing.load_bug_scanner), so the result does
    not depend on which top-level ``lib`` is on sys.path, and sys.path is
    left unchanged.
    """
    try:
        detect_duplicate_bug_ids = load_bug_scanner(scanner_dir).detect_duplicate_bug_ids
    except ImportError as e:
        print(f"WARNING: _disc_check_bug_id_collisions: could not import bug_scanner: {e}", file=err)
        return
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        detect_duplicate_bug_ids(bugs_dir)
    for w in caught:
        print(f"WARNING: {w.message}", file=err)


def _carries_known_issue(line: str) -> bool:
    """True when the item a bundle line names has a filled Known Issue Carry
    Forward field (a non-empty body, as task_status.read_section reads it).
    An unreadable file or an empty field reads as unmarked."""
    try:
        text = pathlib.Path(line.split("\t", 1)[0]).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    return bool(read_section(text, "Known Issue Carry Forward", closed_fences=True))


def order_bundle_items(files_raw: str) -> list[str]:
    """Return the non-blank lines of *files_raw*, marked items first."""
    lines = [line for line in files_raw.splitlines() if line.strip()]
    marked = [line for line in lines if _carries_known_issue(line)]
    unmarked = [line for line in lines if not _carries_known_issue(line)]
    return marked + unmarked


_SEVERITY_RE = re.compile(r"\*\*Severity:\*\*\s*(.+)", re.IGNORECASE)


def bug_severity(path: str) -> str:
    """The ``**Severity:**`` text of the bug file at *path*, or ``""``."""
    with open(path, encoding="utf-8", errors="replace") as handle:
        text = handle.read()
    m = _SEVERITY_RE.search(text)
    return m.group(1).strip() if m else ""


_DATE_LINE_RE = re.compile(r"^[ \t]*\*\*Date:\*\*[ \t]*(.*)$", re.IGNORECASE | re.MULTILINE)
_LEADING_DATE_RE = re.compile(r"([0-9]{4})-([0-9]{2})-([0-9]{2})")


def bug_filed_date(path: str) -> tuple[datetime.date | None, str]:
    """The date on the ``**Date:**`` header line of the bug file at *path*.

    Returns ``(date, raw)``: *raw* is the header's text, stripped (``""``
    when the line is absent or the file cannot be read); *date* is its
    leading ``YYYY-MM-DD`` parsed, or ``None`` when that is missing or not a
    real calendar date.
    """
    try:
        with open(path, encoding="utf-8", errors="replace") as handle:
            text = handle.read()
    except OSError:
        return None, ""
    m = _DATE_LINE_RE.search(text)
    if not m:
        return None, ""
    raw = m.group(1).strip()
    d = _LEADING_DATE_RE.match(raw)
    if not d:
        return None, raw
    try:
        return datetime.date(int(d.group(1)), int(d.group(2)), int(d.group(3))), raw
    except ValueError:
        return None, raw


def bug_ages(paths: list[str], today: datetime.date | None = None) -> list[tuple[str, int | None, str]]:
    """``(path, age_days, raw_date)`` for each non-blank path, in order.

    *age_days* is ``(today - filed date).days`` (UTC today by default), or
    ``None`` when :func:`bug_filed_date` finds no parseable date.
    """
    if today is None:
        today = datetime.datetime.now(datetime.UTC).date()
    out: list[tuple[str, int | None, str]] = []
    for raw_path in paths:
        path = raw_path.strip()
        if not path:
            continue
        filed, raw = bug_filed_date(path)
        out.append((path, None if filed is None else (today - filed).days, raw))
    return out


def task_state(status_file: str) -> str:
    """The upper-cased ``## State`` value of *status_file*, or UNPARSEABLE.

    The value is :func:`pgai_agent_kanban.task_status.section_value`'s: the
    first line once HTML comments are dropped (so the template's
    ``<!-- One of: ... -->`` line above ``BACKLOG`` reads BACKLOG), a bold
    wrapper unwrapped, trailing text kept (``BACKLOG (requeued)`` is not
    BACKLOG). UNPARSEABLE when the section is absent or carries no value,
    and when the file cannot be read or is not valid UTF-8 -- that case is
    also named in one ``WARNING:`` stderr line -- so a bad file reads as a
    task still occupying the chain, never as a finished one.
    """
    try:
        text = pathlib.Path(status_file).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        print(f"task-state: WARNING: cannot read {status_file} ({exc}); reading it as UNPARSEABLE", file=sys.stderr)
        return "UNPARSEABLE"
    return section_value(text, "State").upper() or "UNPARSEABLE"


def task_states(tasks_dir: str, task_ids: list[str]) -> list[tuple[str, str]]:
    """``(task_id, state)`` for each non-blank id, in order.

    *state* is :func:`task_state` of ``<tasks_dir>/<task_id>/status.md``, or
    ``NO-FOLDER`` when that file does not exist.
    """
    root = pathlib.Path(tasks_dir)
    out: list[tuple[str, str]] = []
    for raw in task_ids:
        task_id = raw.strip()
        if not task_id:
            continue
        status_file = root / task_id / "status.md"
        try:
            present = status_file.is_file()
        except OSError:
            present = True  # cannot even stat it: task_state reads it as UNPARSEABLE
        if not present:
            out.append((task_id, "NO-FOLDER"))
            continue
        out.append((task_id, task_state(str(status_file))))
    return out


_USAGE = {
    "scan": "scan DIR ID_PREFIX [REJECTED_FILE] [REQUIREMENTS_DIR]",
    "record-rejection": "record-rejection STATE_FILE NAME COUNT WHEN [REASON]",
    "forget-rejection": "forget-rejection STATE_FILE NAME",
    "quarantine-name": "quarantine-name REJECTED_DIR NAME",
    "suggest-name": "suggest-name NAME ID_PREFIX DIR",
    "locate-quarantined": "locate-quarantined PROJECT_ROOT REJECTED_DIR NAME",
    "collisions": "collisions BUGS_DIR SCANNER_DIR",
    "order": "order FILES",
    "severity": "severity FILE",
    "bug-ages": "bug-ages  (bug file paths on stdin)",
    "task-state": "task-state STATUS_FILE",
    "task-states": "task-states TASKS_DIR  (task IDs on stdin)",
}
_ARITY = {
    "scan": (2, 4),
    "record-rejection": (4, 5),
    "forget-rejection": (2, 2),
    "quarantine-name": (2, 2),
    "suggest-name": (3, 3),
    "locate-quarantined": (3, 3),
    "collisions": (2, 2),
    "order": (1, 1),
    "severity": (1, 1),
    "bug-ages": (0, 0),
    "task-state": (1, 1),
    "task-states": (1, 1),
}


def main(argv: list | None = None) -> int:
    """Command-line entry point; see the module docstring."""
    args = list(sys.argv[1:] if argv is None else argv)
    if not args or args[0] in ("-h", "--help"):
        print(__doc__.strip())
        return 0
    command, rest = args[0], args[1:]
    arity = _ARITY.get(command)
    if arity is None or not arity[0] <= len(rest) <= arity[1]:
        print(
            "usage: python3 -m pgai_agent_kanban.discovery.items "
            + (_USAGE.get(command) or "{" + ",".join(_USAGE) + "} ..."),
            file=sys.stderr,
        )
        return 2
    if command == "scan":
        requirements_dir = pathlib.Path(rest[3]) if len(rest) > 3 and rest[3] else None
        for path in scan_unhandled_items(
            pathlib.Path(rest[0]),
            rest[1],
            rest[2] if len(rest) > 2 else "",
            requirements_dir,
        ):
            print(path)
    elif command == "record-rejection":
        record_rejection(pathlib.Path(rest[0]), rest[1], rest[2], rest[3], rest[4] if len(rest) > 4 else "")
    elif command == "forget-rejection":
        forget_rejection(pathlib.Path(rest[0]), rest[1])
    elif command == "quarantine-name":
        print(quarantine_name(pathlib.Path(rest[0]), rest[1]))
    elif command == "suggest-name":
        print(_ledger_suggest_valid_name(rest[0], rest[1], rest[2]))
    elif command == "locate-quarantined":
        quarantined = find_quarantined(rest[0], rest[1], rest[2])
        if quarantined is not None:
            print(f"{quarantined.path}\t{quarantined.restore_dir or ''}")
    elif command == "collisions":
        report_bug_id_collisions(rest[0], rest[1])
    elif command == "order":
        for line in order_bundle_items(rest[0]):
            print(line)
    elif command == "severity":
        print(bug_severity(rest[0]))
    elif command == "bug-ages":
        for path, age, raw in bug_ages(sys.stdin.read().splitlines()):
            print(f"{path}\t{'-' if age is None else age}\t{raw}")
    elif command == "task-state":
        print(task_state(rest[0]))
    elif command == "task-states":
        for task_id, state in task_states(rest[0], sys.stdin.read().splitlines()):
            print(f"{task_id}\t{state}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
