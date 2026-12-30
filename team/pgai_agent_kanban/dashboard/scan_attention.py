#!/usr/bin/env python3
"""
scan_attention.py — Standalone attention scanners for the pgai kanban dashboard.

team/scripts/dashboard/attention.sh calls these scanners:

  1. Blocked-tasks scanner: scans task directories for
     tasks whose status.md contains ``state: BLOCKED`` and prints a
     formatted summary.

  2. Quarantine alerts scanner: scans project directories
     for files approaching quarantine and files already quarantined
     (the project's rejected/ and the legacy <intake>/.rejected/ dirs).

The output is a contract — do NOT change output format, ANSI codes,
Unicode characters, indentation, or spacing without filing a separate bug.

Additionally:

  3. Rejected-files scanner: walks each project's ``rejected/`` directory,
     reads the companion ``.reason`` sidecar for each quarantined file, and
     prints a ``QUARANTINED FILES`` section listing project, type, filename,
     reason, and retry_count.  The section is suppressed when no files exist.

  4. Operator-inbox scanner: reads each project's operator inbox
     (``projects/<name>/operator-inbox.md``) and prints an ``OPERATOR INBOX``
     section with the project's open count and one line per open entry,
     newest first.  The section is suppressed when no entry is open in any
     project.

  5. Needs-operator scanner: counts each project's bug and priority items
     at ``needs-operator`` and prints a ``NEEDS OPERATOR`` section with the
     project's count and the newest open inbox question that names one of
     those items, read through the inbox module.  The section is
     suppressed when no project has a needs-operator item.

Usage (CLI):
    python3 team/pgai_agent_kanban/dashboard/scan_attention.py \\
        blocked-tasks [<tasks_root>] [--root PROJECT TASKS_DIR]...
            [--color | --no-color]

    python3 team/pgai_agent_kanban/dashboard/scan_attention.py \\
        quarantine <kanban_root> [--color | --no-color] [--threshold N]

    python3 team/pgai_agent_kanban/dashboard/scan_attention.py \\
        rejected-files <kanban_root> [--color | --no-color]

    python3 team/pgai_agent_kanban/dashboard/scan_attention.py \\
        stale-working-tasks [<tasks_root>] [--root PROJECT TASKS_DIR]...
            [--color | --no-color] [--max-task-seconds N]

    python3 team/pgai_agent_kanban/dashboard/scan_attention.py \\
        transient-tasks [<tasks_root>] [--root PROJECT TASKS_DIR]...
            [--color | --no-color]

    python3 team/pgai_agent_kanban/dashboard/scan_attention.py \\
        overwatch-section <kanban_root> [--color | --no-color] [--max-entries N]

    python3 team/pgai_agent_kanban/dashboard/scan_attention.py \\
        pending-approvals <kanban_root> [--color | --no-color]

    python3 team/pgai_agent_kanban/dashboard/scan_attention.py \\
        inbox <kanban_root> [--color | --no-color]

    python3 team/pgai_agent_kanban/dashboard/scan_attention.py \\
        needs-operator <kanban_root> [--color | --no-color]

Usage (import):
    from pgai_agent_kanban.dashboard.scan_attention import (
        scan_blocked_tasks,
        scan_quarantine,
        scan_rejected,
        scan_stale_working_tasks,
        scan_transient_tasks,
        scan_overwatch_section,
        scan_pending_approvals_attention,
        scan_inbox_section,
        scan_needs_operator_section,
    )
    scan_blocked_tasks(tasks_root="/path/to/tasks", use_color=True)
    scan_blocked_tasks(tasks_root=[("alpha", "/k/projects/alpha/tasks"),
                                   ("beta", "/k/projects/beta/tasks")],
                       use_color=True)
    scan_quarantine(kanban_root="/path/to/kanban", use_color=True, threshold=3)
    scan_rejected(kanban_root="/path/to/kanban", use_color=True)
    scan_stale_working_tasks(tasks_root="/path/to/tasks", use_color=True,
                             max_task_seconds=5400)
    scan_transient_tasks(tasks_root="/path/to/tasks", use_color=True)
    scan_overwatch_section(kanban_root="/path/to/kanban", use_color=True)
    scan_pending_approvals_attention(kanban_root="/path/to/kanban", use_color=True)
    scan_inbox_section(kanban_root="/path/to/kanban", use_color=True)
    scan_needs_operator_section(kanban_root="/path/to/kanban", use_color=True)

Task roots:
    The blocked, transient and stale-working scanners read one tasks
    directory, or every project's tasks directory in one call (``--root
    PROJECT TASKS_DIR`` per project, in display order). Given projects,
    each task prints as ``<project>: <task id>`` and the section's empty
    line prints once, only when no project has an item in it.

Projects:
    The quarantine, rejected-files, pending-approvals, inbox, needs-operator
    and OVERWATCH scanners walk the projects ``projects.cfg`` registers that
    have a folder under ``projects/`` (every folder when it registers none),
    the list the dashboard's halt readers use.

Unreadable inputs:
    A file or directory a scanner cannot read or parse is skipped, and the
    skip is counted. A scanner that skipped any prints one closing line,
    ``  unreadable: N (first: <path>: <reason>)``, after its own output, so
    an empty section is never a read failure in disguise.

Exit codes:
    0 — always (an unreadable input is counted on the pane, never fatal)
"""

from __future__ import annotations

import argparse
import dataclasses
import functools
import os
import pathlib
import re
import sys
import time
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta

# Run by file path (``python3 .../scan_attention.py``) or loaded from a file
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

from pgai_agent_kanban.cm.read_state_field import read_release_state_field  # noqa: E402
from pgai_agent_kanban.dashboard._rejected import (  # noqa: E402
    INTAKE_DIRS,
    UNKNOWN_ORIGIN,
    quarantined_files,
)
from pgai_agent_kanban.dashboard.rejected_listing import RECOVER_HINT  # noqa: E402
from pgai_agent_kanban.dashboard.scan_human_approvals import collect_pending_approvals  # noqa: E402
from pgai_agent_kanban.lib import ini  # noqa: E402
from pgai_agent_kanban.lib.wake_budget import MAX_TASK_SECONDS_DEFAULT  # noqa: E402
from pgai_agent_kanban.task_status import read_section, section_lines  # noqa: E402
from pgai_agent_kanban.task_status import section_value as _read_field  # noqa: E402

# Rejected-task sidecar parser (read_reason_sidecar), imported lazily below.
# Import is deferred inside scan_rejected so the module remains importable even
# when the kanban package root is not on sys.path at import time; the function
# itself adds the necessary path before use.
_REJECTED_MODULE = None


def _get_read_reason_sidecar():
    """Return read_reason_sidecar, importing _rejected lazily on first call."""
    global _REJECTED_MODULE
    if _REJECTED_MODULE is None:
        # Ensure the package root (team/) is importable.
        _this_dir = pathlib.Path(__file__).parent  # .../dashboard/
        _pkg_root = _this_dir.parent.parent  # .../team/
        _pkg_root_str = str(_pkg_root)
        if _pkg_root_str not in sys.path:
            sys.path.insert(0, _pkg_root_str)
        from pgai_agent_kanban.dashboard._rejected import read_reason_sidecar

        _REJECTED_MODULE = read_reason_sidecar
    return _REJECTED_MODULE


# ---------------------------------------------------------------------------
# Unreadable-input count
# ---------------------------------------------------------------------------


@dataclasses.dataclass
class UnreadableInputs:
    """Inputs one scanner call skipped because they could not be read or parsed.

    Attributes:
        count: How many were skipped.
        first: ``<path>: <reason>`` for the first one ("" when count is 0).
    """

    count: int = 0
    first: str = ""


_UNREADABLE = UnreadableInputs()


def unreadable_inputs() -> UnreadableInputs:
    """The inputs the most recent scanner call skipped as unreadable."""
    return dataclasses.replace(_UNREADABLE)


def _note_unreadable(path: str | os.PathLike[str], exc: BaseException) -> None:
    """Count one input the running scanner skipped; the first is named."""
    if _UNREADABLE.count == 0:
        reason = getattr(exc, "strerror", None) or str(exc) or type(exc).__name__
        _UNREADABLE.first = f"{path}: {reason}"
    _UNREADABLE.count += 1


def _reports_unreadable(scanner):
    """Run *scanner* with a fresh count and close its output with the count line.

    The line, ``  unreadable: N (first: <path>: <reason>)``, is printed
    only when the scanner skipped something, so a clean pane is unchanged.
    """

    @functools.wraps(scanner)
    def wrapper(*args, **kwargs):
        global _UNREADABLE
        _UNREADABLE = UnreadableInputs()
        result = scanner(*args, **kwargs)
        if _UNREADABLE.count:
            use_color = kwargs.get("use_color", args[1] if len(args) > 1 else False)
            dim, reset = ("\033[2m", "\033[0m") if use_color else ("", "")
            print(f"  {dim}unreadable: {_UNREADABLE.count} (first: {_UNREADABLE.first}){reset}")
        return result

    return wrapper


# ---------------------------------------------------------------------------
# Blocked-tasks scanner
# ---------------------------------------------------------------------------

# The earlier name of task_status.section_lines, kept for existing importers.
_read_section = section_lines

#: What the task scanners accept as their task roots: one tasks directory, or
#: ``(project, tasks directory)`` pairs scanned in the order given.
TaskRoots = str | os.PathLike[str] | Sequence[tuple[str, str | os.PathLike[str]]]


def _task_roots(tasks_root: TaskRoots) -> list[tuple[str, pathlib.Path]]:
    """Return ``(project, tasks_dir)`` pairs for a task scanner's *tasks_root*.

    A single path is one root with no project name, so its tasks print
    without a project prefix; a sequence of pairs is kept in its own order.
    """
    if isinstance(tasks_root, (str, os.PathLike)):
        return [("", pathlib.Path(tasks_root))]
    return [(name, pathlib.Path(path)) for name, path in tasks_root]


def _task_label(project: str, task_id: str) -> str:
    """``<project>: <task id>``, or the bare task id when *project* is empty."""
    return f"{project}: {task_id}" if project else task_id


def _format_elapsed(secs: int) -> str:
    """Format elapsed seconds as human-readable string."""
    secs = max(0, secs)
    if secs < 60:
        return f"{secs}s ago"
    elif secs < 3600:
        return f"{secs // 60}m ago"
    else:
        hrs = secs // 3600
        mins = (secs % 3600) // 60
        return f"{hrs}h {mins}m ago"


def _is_transient_blocked(status_text: str) -> bool:
    """Return True when a BLOCKED task was caused by a transient API error.

    A task qualifies as transient when ALL of the following are true:
      1. ## State is BLOCKED
      2. ## Needs Human is "no" (or absent)
      3. ## Blocked Reason starts with "TRANSIENT API ERROR"

    This mirrors the wake scripts' transient-error detection logic so that the
    attention window renders transient blocks in a separate section instead
    of alongside real Needs-Human=yes blocks.
    """
    needs_human = _read_field(status_text, "Needs Human").lower()
    if needs_human == "yes":
        return False
    blocked_reason = _read_field(status_text, "Blocked Reason")
    return blocked_reason.upper().startswith("TRANSIENT API ERROR")


@_reports_unreadable
def scan_blocked_tasks(tasks_root: TaskRoots, use_color: bool) -> None:
    """Scan task directories for BLOCKED state and print formatted output.

    Called by team/scripts/dashboard/attention.sh's blocked-tasks section.

    Transient API error blocks are rendered in their own section
    by scan_transient_tasks; this function excludes them so they do not appear
    in both sections simultaneously.

    Args:
        tasks_root:  Path to the tasks directory to scan, or ``(project, tasks_dir)``
                     pairs scanned in that order: each task then prints as
                     ``<project>: <task id>``, and the empty line prints once, only
                     when no root has a task for this section.
        use_color:   When True, emit ANSI color codes and Unicode symbols.
    """
    # ANSI codes
    RESET = "\033[0m" if use_color else ""
    C_RED = "\033[0;31m" if use_color else ""
    C_BOLD = "\033[1m" if use_color else ""
    C_DIM = "\033[2m" if use_color else ""
    C_CYAN = "\033[0;36m" if use_color else ""
    C_YEL = "\033[0;33m" if use_color else ""
    ARROW = "▶" if use_color else ">"

    found_any = False
    now = int(time.time())

    for proj_name, tasks_root_path in _task_roots(tasks_root):
        if not tasks_root_path.is_dir():
            continue
        for task_dir in sorted(tasks_root_path.iterdir()):
            if not task_dir.is_dir():
                continue
            task_id = task_dir.name
            # Skip special subdirectories
            if task_id in {"archive", "queues", "plans"}:
                continue
            status_file = task_dir / "status.md"
            if not status_file.is_file():
                continue
            try:
                status_text = status_file.read_text(errors="replace")
            except OSError as exc:
                _note_unreadable(status_file, exc)
                continue

            state = _read_field(status_text, "State").upper()
            if state != "BLOCKED":
                continue

            # Exclude transient blocks — they appear in the TRANSIENT section.
            if _is_transient_blocked(status_text):
                continue

            found_any = True

            # Get mtime for "blocked since"
            try:
                mtime = int(status_file.stat().st_mtime)
                elapsed_secs = now - mtime
                blocked_since = datetime.fromtimestamp(mtime).strftime("%H:%M:%S")
                elapsed_str = _format_elapsed(elapsed_secs)
            except (OSError, OverflowError, ValueError) as exc:
                _note_unreadable(status_file, exc)
                blocked_since = "unknown"
                elapsed_str = ""

            # Extract reason and next step
            reason_lines = section_lines(status_text, "Blocked Reason", max_lines=5)
            if not reason_lines:
                reason_lines = section_lines(status_text, "Blockers", max_lines=5)
            next_step_lines = section_lines(status_text, "Next Recommended Step", max_lines=5)

            # Render the blocked task block
            print(f"\n{ARROW} {C_RED}{C_BOLD}{_task_label(proj_name, task_id)}{RESET}")
            if blocked_since != "unknown":
                print(f"  Blocked since: {C_DIM}{blocked_since} ({elapsed_str}){RESET}")
            if reason_lines:
                print(f"  {C_YEL}Reason:{RESET}")
                for line in reason_lines:
                    print(f"    {line}")
            if next_step_lines:
                print(f"\n  {C_CYAN}Recommended next step:{RESET}")
                for line in next_step_lines:
                    print(f"    {line}")
            print("")

    if not found_any:
        print(f"\n  {C_DIM}(no blocked tasks — system running normally){RESET}")
        print("")


@_reports_unreadable
def scan_transient_tasks(tasks_root: TaskRoots, use_color: bool) -> None:
    """Scan task directories for BLOCKED transient API error tasks.

    Renders tasks whose Blocked Reason begins with "TRANSIENT API ERROR" and
    whose Needs Human=no under a visually distinct TRANSIENT / RETRYABLE section
    in the attention window.  These tasks are excluded from scan_blocked_tasks so
    they do not appear in both sections.

    Args:
        tasks_root:  Path to the tasks directory to scan, or ``(project, tasks_dir)``
                     pairs scanned in that order: each task then prints as
                     ``<project>: <task id>``, and the empty line prints once, only
                     when no root has a task for this section.
        use_color:   When True, emit ANSI color codes and Unicode symbols.
    """
    # ANSI codes — cyan/green palette to signal "retryable, not alarming"
    RESET = "\033[0m" if use_color else ""
    C_CYAN = "\033[0;36m" if use_color else ""
    C_BOLD = "\033[1m" if use_color else ""
    C_DIM = "\033[2m" if use_color else ""
    C_YEL = "\033[0;33m" if use_color else ""
    ARROW = "⟳" if use_color else ">"

    found_any = False
    now = int(time.time())

    for proj_name, tasks_root_path in _task_roots(tasks_root):
        if not tasks_root_path.is_dir():
            continue
        for task_dir in sorted(tasks_root_path.iterdir()):
            if not task_dir.is_dir():
                continue
            task_id = task_dir.name
            if task_id in {"archive", "queues", "plans"}:
                continue
            status_file = task_dir / "status.md"
            if not status_file.is_file():
                continue
            try:
                status_text = status_file.read_text(errors="replace")
            except OSError as exc:
                _note_unreadable(status_file, exc)
                continue

            state = _read_field(status_text, "State").upper()
            if state != "BLOCKED":
                continue

            if not _is_transient_blocked(status_text):
                continue

            found_any = True

            # Get mtime for "blocked since"
            try:
                mtime = int(status_file.stat().st_mtime)
                elapsed_secs = now - mtime
                blocked_since = datetime.fromtimestamp(mtime).strftime("%H:%M:%S")
                elapsed_str = _format_elapsed(elapsed_secs)
            except (OSError, OverflowError, ValueError) as exc:
                _note_unreadable(status_file, exc)
                blocked_since = "unknown"
                elapsed_str = ""

            # Extract reason
            reason_lines = section_lines(status_text, "Blocked Reason", max_lines=3)
            if not reason_lines:
                reason_lines = section_lines(status_text, "Blockers", max_lines=3)

            # Render the transient task block
            print(f"\n{ARROW} {C_CYAN}{C_BOLD}{_task_label(proj_name, task_id)}{RESET}")
            if blocked_since != "unknown":
                print(f"  Transient since: {C_DIM}{blocked_since} ({elapsed_str}){RESET}")
            if reason_lines:
                print(f"  {C_YEL}Reason:{RESET}")
                for line in reason_lines:
                    print(f"    {line}")
            print(f"  {C_DIM}(will auto-retry on next wake){RESET}")
            print("")

    if not found_any:
        print(f"\n  {C_DIM}(no transient API errors pending retry){RESET}")
        print("")


# ---------------------------------------------------------------------------
# Quarantine alerts scanner
# ---------------------------------------------------------------------------


def _iter_projects(kanban_root: pathlib.Path):
    """Yield (project_name, project_root) for every project the sections list.

    The list the dashboard's halt readers use (``halt_scope_projects`` over
    ``registered_projects``): each project ``projects.cfg`` registers that
    has a folder under ``projects/``, alphabetically -- or every folder when
    ``projects.cfg`` registers none. Hidden folders are skipped, as the
    bash ``projects/*/`` glob skips them. With no ``projects/`` folder
    nothing is yielded.
    """
    # Imported here, not at module top: main_window imports ops.read, which
    # imports this module.
    from pgai_agent_kanban.dashboard.main_window import halt_scope_projects
    from pgai_agent_kanban.lib.metrics.common import registered_projects

    kanban_root = pathlib.Path(kanban_root)
    for name in halt_scope_projects(kanban_root, registered_projects(kanban_root)):
        if not name.startswith("."):
            yield name, kanban_root / "projects" / name


def _scan_state_file(state_file: pathlib.Path, threshold: int) -> list[tuple[str, int, str]]:
    """Return list of (filename, count, reason) for pending rejections (count < threshold).

    Reads the 4-column TSV format: filename<TAB>count<TAB>timestamp<TAB>reason
    Legacy 3-column rows (no reason) are accepted; reason defaults to ''.
    Only rows where count < threshold are included — files already quarantined
    have had their row removed from the state file by _disc_maybe_quarantine.
    """
    results: list[tuple[str, int, str]] = []
    if not state_file.is_file():
        return results
    try:
        for raw_line in state_file.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line:
                continue
            parts = line.split("\t")
            if len(parts) < 2:
                continue
            fname = parts[0]
            try:
                count = int(parts[1])
            except ValueError as exc:
                _note_unreadable(state_file, exc)
                continue
            reason = parts[3] if len(parts) >= 4 else ""
            if 1 <= count < threshold:
                results.append((fname, count, reason))
    except OSError as exc:
        _note_unreadable(state_file, exc)
    return results


@_reports_unreadable
def scan_quarantine(kanban_root: str, use_color: bool, threshold: int) -> None:
    """Scan project directories for quarantine alerts and print formatted output.

    Called by team/scripts/dashboard/attention.sh's quarantine section.

    Per project, one group per intake directory -- ``priority``, ``bugs``,
    ``requirements``, then ``rejected`` for files whose origin cannot be
    told -- shows up to two blocks:

    - a warning block: files the discovery state file counts as rejected
      fewer than *threshold* times (``priority`` and ``bugs`` only);
    - a terminal block: files already quarantined, as
      ``dashboard._rejected.quarantined_files`` finds them in the project's
      ``rejected/`` directory and the legacy ``<intake>/.rejected/``
      directories, grouped by the intake directory each came from, closed
      by a ``Recover:`` line in the flag form ``recover-rejected.sh``
      accepts (``rejected_listing.RECOVER_HINT`` with the project named).

    Args:
        kanban_root:  Path to the kanban root directory.
        use_color:    When True, emit ANSI color codes and Unicode symbols.
        threshold:    Rejection count at which a file is considered quarantined.
    """
    kanban_root_path = pathlib.Path(kanban_root)

    # ANSI codes
    RESET = "\033[0m" if use_color else ""
    C_RED = "\033[0;31m" if use_color else ""
    C_BOLD = "\033[1m" if use_color else ""
    C_DIM = "\033[2m" if use_color else ""
    C_YEL = "\033[0;33m" if use_color else ""
    WARN = "⚠" if use_color else "!"
    TERM_ = "\U0001f534" if use_color else "X"

    found_any = False

    for proj_name, proj_root in _iter_projects(kanban_root_path):
        # Both priority/ and bugs/ use the same .discovery-state/rejected-counts.tsv
        # at the project root.  Filenames self-identify their intake directory
        # (PRIORITY-* or BUG-*), so we read the state file once per project and
        # bucket entries by prefix.
        state_file = proj_root / ".discovery-state" / "rejected-counts.tsv"

        # Read pending warnings from the shared state file.
        all_warnings = _scan_state_file(state_file, threshold)

        # Bucket warnings by intake directory based on filename prefix.
        warn_by_dir: dict = {"priority": [], "bugs": []}
        for fname, count, reason in all_warnings:
            if fname.upper().startswith("PRIORITY-"):
                warn_by_dir["priority"].append((fname, count, reason))
            elif fname.upper().startswith("BUG-"):
                warn_by_dir["bugs"].append((fname, count, reason))
            # Unknown prefix: silently skip (forward compat).

        # Terminal (already quarantined) files from the shared lookup: the
        # project's rejected/ directory and the legacy <intake>/.rejected/
        # dirs, bucketed by the intake directory each file came from.
        terminals_by_dir: dict[str, list[str]] = {}
        for quarantined in quarantined_files(proj_root, proj_root / "rejected"):
            terminals_by_dir.setdefault(quarantined.origin, []).append(quarantined.name)
        recover_hint = RECOVER_HINT.replace("<name>", proj_name)

        for subdir_name in (*INTAKE_DIRS, UNKNOWN_ORIGIN):
            warnings = warn_by_dir.get(subdir_name, [])
            terminals = sorted(terminals_by_dir.get(subdir_name, []))

            if not warnings and not terminals:
                continue

            found_any = True

            if warnings:
                print(
                    f"\n  {C_YEL}{WARN} {proj_name} [{subdir_name}]: "
                    f"{len(warnings)} file(s) approaching quarantine{RESET}"
                )
                for fname, count, reason in warnings:
                    reason_str = f"  {reason}" if reason else ""
                    print(f"      {fname}  " f"({count}/{threshold}){reason_str}")

            if terminals:
                print(
                    f"\n  {C_RED}{TERM_} {proj_name} [{subdir_name}]: " f"{len(terminals)} file(s) quarantined{RESET}"
                )
                for fname in terminals:
                    print(f"      {fname}")
                print(f"      {C_DIM}Recover: {recover_hint}{RESET}")

    if not found_any:
        print(f"\n  {C_DIM}(no quarantine alerts){RESET}")
    print("")


# ---------------------------------------------------------------------------
# Quarantined-files section scanner
# ---------------------------------------------------------------------------

_REASON_TRUNCATE = 60  # max chars for reason column before truncating


@_reports_unreadable
def scan_rejected(kanban_root: str, use_color: bool) -> None:
    """Scan each project's rejected/ directory and print a QUARANTINED FILES section.

    Walks ``kanban_root/projects/<name>/rejected/`` for every registered project.
    For each file found, reads the companion ``<filename>.reason`` sidecar (parsed
    with the _rejected module).  Skips files whose name ends in ``.reason`` (those
    are the sidecars themselves, not quarantined items).

    When at least one quarantined file exists across all projects, emits:

        QUARANTINED FILES
        ─────…
          <project>  <type>  <filename>  <reason (truncated)>  retry:<N>

    When zero quarantined files exist, emits nothing (no header, no body).

    Args:
        kanban_root: Path to the kanban root directory.
        use_color:   When True, emit ANSI color codes.
    """
    kanban_root_path = pathlib.Path(kanban_root)
    read_reason_sidecar = _get_read_reason_sidecar()

    # ANSI codes — reuse the same C_* palette as scan_blocked_tasks /
    # scan_quarantine so the visual language is consistent.
    RESET = "\033[0m" if use_color else ""
    C_RED = "\033[0;31m" if use_color else ""
    C_BOLD = "\033[1m" if use_color else ""
    C_DIM = "\033[2m" if use_color else ""
    C_CYAN = "\033[0;36m" if use_color else ""
    C_YEL = "\033[0;33m" if use_color else ""

    # Collect all rows first so we can suppress the section entirely when empty.
    rows: list[tuple[str, str, str, str, str]] = []  # (project, type, filename, reason, retry)

    for proj_name, proj_root in _iter_projects(kanban_root_path):
        rejected_dir = proj_root / "rejected"
        if not rejected_dir.is_dir():
            continue
        try:
            entries = sorted(e for e in rejected_dir.iterdir() if e.is_file() and not e.name.startswith("."))
        except OSError as exc:
            _note_unreadable(rejected_dir, exc)
            continue

        for entry in entries:
            # Skip sidecar files — they are metadata, not quarantined items.
            if entry.name.endswith(".reason"):
                continue

            sidecar = rejected_dir / (entry.name + ".reason")
            if sidecar.is_file():
                info = read_reason_sidecar(sidecar)
                orig_type = info.get("original_type") or "(unknown)"
                reason_raw = info.get("reason") or "(no reason)"
                retry_raw = info.get("retry_count")
                retry_str = retry_raw if retry_raw is not None else "?"
            else:
                orig_type = "(unknown)"
                reason_raw = "(no sidecar)"
                retry_str = "?"

            # Truncate reason to a sensible display width.
            if len(reason_raw) > _REASON_TRUNCATE:
                reason_display = reason_raw[: _REASON_TRUNCATE - 1] + "…"
            else:
                reason_display = reason_raw

            rows.append((proj_name, orig_type, entry.name, reason_display, retry_str))

    if not rows:
        # Zero quarantined files — emit nothing (suppress section entirely).
        return

    # Render section header.
    print(f"\n{C_RED}{C_BOLD}QUARANTINED FILES{RESET}")

    # One row per item.
    for proj_name, orig_type, fname, reason_display, retry_str in rows:
        print(
            f"  {C_YEL}{proj_name}{RESET}"
            f"  {C_DIM}{orig_type}{RESET}"
            f"  {fname}"
            f"  {C_CYAN}{reason_display}{RESET}"
            f"  {C_DIM}retry:{retry_str}{RESET}"
        )
    print("")


# ---------------------------------------------------------------------------
# Stale WORKING tasks scanner
# ---------------------------------------------------------------------------


@_reports_unreadable
def scan_stale_working_tasks(
    tasks_root: TaskRoots,
    use_color: bool,
    max_task_seconds: int,
) -> None:
    """Scan task directories for WORKING tasks whose age exceeds max_task_seconds.

    A task is "stale" when ``now - status_file_mtime > max_task_seconds``.
    The mtime of status.md is used as a proxy for when the task entered
    WORKING state (the wake script writes state=WORKING just before invoking
    the agent).

    When ``max_task_seconds <= 0`` the check is disabled and the function
    emits nothing.

    Designed to surface long-running tasks BEFORE the watchdog kill so the
    operator can notice and intervene.  Called from dashboard-attention.sh
    (window 2 attention surface) and rendered in window-0 right column.

    Args:
        tasks_root:        Path to the tasks directory to scan, or ``(project, tasks_dir)``
                           pairs scanned in that order: each task then prints as
                           ``<project>: <task id>``, and the empty line prints once, only
                           when no root has a task for this section.
        use_color:         When True, emit ANSI color codes and Unicode symbols.
        max_task_seconds:  Age threshold in seconds.  Tasks older than this
                           are highlighted as attention-worthy.
    """
    if max_task_seconds <= 0:
        return

    # ANSI codes — same palette as scan_blocked_tasks for visual consistency.
    RESET = "\033[0m" if use_color else ""
    C_YEL = "\033[0;33m" if use_color else ""
    C_BOLD = "\033[1m" if use_color else ""
    C_DIM = "\033[2m" if use_color else ""
    C_CYAN = "\033[0;36m" if use_color else ""
    CLOCK = "⏰" if use_color else "~"  # alarm clock symbol

    found_any = False
    now = int(time.time())

    for proj_name, tasks_root_path in _task_roots(tasks_root):
        if not tasks_root_path.is_dir():
            continue
        for task_dir in sorted(tasks_root_path.iterdir()):
            if not task_dir.is_dir():
                continue
            task_id = task_dir.name
            if task_id in {"archive", "queues", "plans"}:
                continue
            status_file = task_dir / "status.md"
            if not status_file.is_file():
                continue
            try:
                status_text = status_file.read_text(errors="replace")
            except OSError as exc:
                _note_unreadable(status_file, exc)
                continue

            state = _read_field(status_text, "State").upper()
            if state != "WORKING":
                continue

            # Age check using status.md mtime.
            try:
                mtime = int(status_file.stat().st_mtime)
                age_secs = now - mtime
            except (OSError, OverflowError, ValueError) as exc:
                _note_unreadable(status_file, exc)
                continue

            if age_secs <= max_task_seconds:
                continue

            found_any = True
            elapsed_str = _format_elapsed(age_secs)
            started_at = datetime.fromtimestamp(mtime).strftime("%H:%M:%S")

            # Extract summary and role for context.
            summary_lines = section_lines(status_text, "Summary", max_lines=2)
            role = _read_field(status_text, "Role") or ""

            role_str = f" [{role}]" if role else ""
            print(f"\n{CLOCK} {C_YEL}{C_BOLD}{_task_label(proj_name, task_id)}{RESET}" f"{C_DIM}{role_str}{RESET}")
            print(
                f"  Still WORKING since: {C_DIM}{started_at} ({elapsed_str})"
                f" — age {age_secs}s > threshold {max_task_seconds}s{RESET}"
            )
            if summary_lines:
                print(f"  {C_CYAN}Summary:{RESET}")
                for line in summary_lines:
                    print(f"    {line}")
            print("")

    if not found_any:
        print(f"\n  {C_DIM}(no stale WORKING tasks — " f"all active tasks within {max_task_seconds}s threshold){RESET}")
        print("")


# ---------------------------------------------------------------------------
# Pending-approvals attention stratum
# ---------------------------------------------------------------------------

@_reports_unreadable
def scan_pending_approvals_attention(kanban_root: str, use_color: bool) -> None:
    """Render every pending HUMAN-APPROVE gate as a needs-human row.

    The gates are the ones ``scan_human_approvals.collect_pending_approvals``
    returns -- the same list the human-review window, the status line's
    APPROVAL count and GET /approvals read: a WAITING or BACKLOG gate of a
    project this pane lists that still counts for its version's cut (a gate
    a cancel retired is not pending). Each row uses the raised-hand (✋)
    class and a project label, and the section is designed to appear above
    the OVERWATCH ledger in attention.sh. A gate file that cannot be read
    adds to the section's ``unreadable:`` line.

    Output format per gate (with color):
        ✋  HUMAN-APPROVE-v1.10.0-001  [proj-name]
           RC: v1.10.0
           Approve: scripts/close.sh --project proj-name --key HUMAN-APPROVE-v1.10.0-001
           Reject:  scripts/wontdo.sh --project proj-name --key HUMAN-APPROVE-v1.10.0-001 --note '<reason>'

    When no pending gates exist, emits a "(no pending approvals)" message so the
    section is always present in the pane.

    Args:
        kanban_root: Path to the kanban root directory.
        use_color:   When True, emit ANSI color codes and Unicode symbols.
    """
    # ANSI codes — same palette as scan_blocked_tasks for visual consistency.
    RESET = "\033[0m" if use_color else ""
    C_RED = "\033[0;31m" if use_color else ""
    C_BOLD = "\033[1m" if use_color else ""
    C_DIM = "\033[2m" if use_color else ""
    C_CYAN = "\033[0;36m" if use_color else ""
    C_GRN = "\033[0;32m" if use_color else ""
    HAND = "✋" if use_color else "!"  # ✋ raised hand

    pending = collect_pending_approvals(kanban_root, on_unreadable=_note_unreadable)
    for gate in pending:
        # Header row: ✋ task-id [project]
        print(f"\n{HAND} {C_RED}{C_BOLD}{gate['task_id']}{RESET}" f"  {C_DIM}[{gate['project']}]{RESET}")
        print(f"   RC: {C_CYAN}{gate['rc']}{RESET}" f"   state: {C_DIM}{gate['state']}{RESET}")
        # Approve / reject commands
        print(f"   {C_GRN}Approve:{RESET}  {gate['approve_cmd']}")
        print(f"   {C_RED}Reject: {RESET}  {gate['reject_cmd']}")
        print("")

    if not pending:
        print(f"\n  {C_DIM}(no pending approvals){RESET}")
    print("")


# ---------------------------------------------------------------------------
# Operator inbox section scanner
# ---------------------------------------------------------------------------

_INBOX_QUESTION_TRUNCATE = 100  # max chars of the newest question shown
_INBOX_DIVIDER_WIDTH = 68  # attention.sh's section divider width


def _inbox_entry_text(entry, c_cyan: str, c_dim: str, reset: str) -> str:
    """Return one inbox entry as the attention pane shows it, without indent.

    ``INBOX-NNNN  <date>  (<source>)  <question>`` -- the source and the
    question cut to their first line, the question further cut at
    :data:`_INBOX_QUESTION_TRUNCATE` characters with a trailing ``…``.
    """
    question = (entry.question.splitlines() or [""])[0]
    if len(question) > _INBOX_QUESTION_TRUNCATE:
        question = question[:_INBOX_QUESTION_TRUNCATE] + "…"
    source = (entry.source.splitlines() or [""])[0]
    return f"{c_cyan}{entry.entry_id}{reset}  {c_dim}{entry.date}  ({source}){reset}  {question}"


@_reports_unreadable
def scan_inbox_section(kanban_root: str, use_color: bool) -> None:
    """Print the OPERATOR INBOX section: each project's open count and every open entry.

    Called by team/scripts/dashboard/attention.sh. Every project directory
    under ``kanban_root/projects/`` is read through
    ``metrics.inbox_view.read_open_entries`` (the inbox module's
    ``list_open_newest_first``). A project with open entries renders::

        ? OPERATOR INBOX
        --------------------------------------------------------------------

          <project>: <N> open
            INBOX-NNNN  <date>  (<source>)  <first line of the question, cut at 100 characters>
            ... one line per open entry, newest first ...
            Answer: scripts/inbox.sh --project <project> list

    Every open entry gets its line, whatever wrote it -- an agent's
    question, a decision-wake action that did not run, a runaway detector a
    setting turned off -- so no open question is hidden behind a newer one.

    A project whose inbox cannot be read renders ``  <project>: inbox
    unreadable`` instead, so a question is never hidden by a bad file. A
    project with no open entries renders nothing, and when no project has
    anything to show the section is suppressed entirely -- no header, no
    divider -- as the QUARANTINED FILES section is.

    Args:
        kanban_root: Path to the kanban root directory.
        use_color:   When True, emit ANSI color codes and Unicode symbols.
    """
    # Imported here, not at module top, so the other scanners in this file
    # keep working on a tree whose inbox modules fail to import.
    from pgai_agent_kanban.metrics.inbox_view import PROBLEM_NO_PROJECT, read_open_entries

    kanban_root_path = pathlib.Path(kanban_root)

    RESET = "\033[0m" if use_color else ""
    C_BOLD = "\033[1m" if use_color else ""
    C_DIM = "\033[2m" if use_color else ""
    C_CYAN = "\033[0;36m" if use_color else ""
    C_YEL = "\033[0;33m" if use_color else ""
    TRAY = "\U0001f4e5" if use_color else "?"  # inbox tray symbol
    RULE = "─" if use_color else "-"

    blocks: list[list[str]] = []
    for proj_name, _proj_root in _iter_projects(kanban_root_path):
        if not ini.is_project_name(proj_name):
            continue
        entries, problem = read_open_entries(kanban_root_path, proj_name)
        if entries is None:
            if problem != PROBLEM_NO_PROJECT:
                blocks.append([f"  {C_YEL}{C_BOLD}{proj_name}{RESET}: {problem}"])
            continue
        if not entries:
            continue
        block = [f"  {C_YEL}{C_BOLD}{proj_name}{RESET}: {len(entries)} open"]
        for entry in entries:
            block.append(f"    {_inbox_entry_text(entry, C_CYAN, C_DIM, RESET)}")
        block.append(f"    {C_DIM}Answer: scripts/inbox.sh --project {proj_name} list{RESET}")
        blocks.append(block)

    if not blocks:
        # No open entry anywhere -- emit nothing (suppress section entirely).
        return

    print(f"\n{C_YEL}{C_BOLD}{TRAY} OPERATOR INBOX{RESET}")
    print(RULE * _INBOX_DIVIDER_WIDTH)
    for block in blocks:
        print("")
        for line in block:
            print(line)
    print("")


# ---------------------------------------------------------------------------
# Needs-operator section scanner
# ---------------------------------------------------------------------------

#: The intake directories whose items can be set to needs-operator.
_NEEDS_OPERATOR_INTAKE_DIRS = ("bugs", "priority")


def _source_names_key(source: str, keys: set[str]) -> bool:
    """Return True when an inbox entry's *source* names one of *keys*.

    The source's first line, stripped, names a key when it equals it or is
    its leading ID (``BUG-NNNN`` for ``BUG-NNNN-some-slug``).
    ``ops.write.set_needs_operator`` writes the whole key.
    """
    first = (source.strip().splitlines() or [""])[0].strip()
    if not first:
        return False
    return any(key == first or key.startswith(first + "-") for key in keys)


@_reports_unreadable
def scan_needs_operator_section(kanban_root: str, use_color: bool) -> None:
    """Print the NEEDS OPERATOR section: each project's needs-operator count and newest question.

    Called by team/scripts/dashboard/attention.sh. For every project
    directory under ``kanban_root/projects/``, the items at
    ``needs-operator`` in its ``bugs/`` and ``priority/`` directories are
    counted (``status_line.needs_operator_keys``); the newest question is
    the newest open inbox entry whose Source names one of them, read
    through ``metrics.inbox_view.read_open_entries``. A project with any
    such item renders::

        ? NEEDS OPERATOR
        --------------------------------------------------------------------

          <project>: <N> needs-operator
            Newest: INBOX-NNNN  <date>  (<item key>)  <first line of the question, cut at 100 characters>
            Answer: scripts/inbox.sh --project <project> list

    When no open entry names any of the project's items the Newest line
    reads ``Newest: (no open inbox question)``; when the inbox cannot be
    read it reads ``Newest: (inbox unreadable)``. A project with no
    needs-operator item renders nothing, and when no project has one the
    section is suppressed entirely -- no header, no divider.

    Args:
        kanban_root: Path to the kanban root directory.
        use_color:   When True, emit ANSI color codes and Unicode symbols.
    """
    # Imported here, not at module top, so the other scanners in this file
    # keep working on a tree whose inbox modules fail to import.
    from pgai_agent_kanban.dashboard.status_line import needs_operator_keys
    from pgai_agent_kanban.metrics.inbox_view import read_open_entries

    kanban_root_path = pathlib.Path(kanban_root)

    RESET = "\033[0m" if use_color else ""
    C_BOLD = "\033[1m" if use_color else ""
    C_DIM = "\033[2m" if use_color else ""
    C_CYAN = "\033[0;36m" if use_color else ""
    C_YEL = "\033[0;33m" if use_color else ""
    MARK = "\u2753" if use_color else "?"  # question mark ornament
    RULE = "─" if use_color else "-"

    blocks: list[list[str]] = []
    for proj_name, proj_root in _iter_projects(kanban_root_path):
        if not ini.is_project_name(proj_name):
            continue
        keys: list[str] = []
        for intake_dir in _NEEDS_OPERATOR_INTAKE_DIRS:
            keys.extend(needs_operator_keys(proj_root / intake_dir))
        if not keys:
            continue
        entries, problem = read_open_entries(kanban_root_path, proj_name)
        if entries is None:
            newest_text = f"{C_DIM}({problem}){RESET}"
        else:
            key_set = set(keys)
            newest = next((e for e in entries if _source_names_key(e.source, key_set)), None)
            if newest is None:
                newest_text = f"{C_DIM}(no open inbox question){RESET}"
            else:
                newest_text = _inbox_entry_text(newest, C_CYAN, C_DIM, RESET)
        blocks.append(
            [
                f"  {C_YEL}{C_BOLD}{proj_name}{RESET}: {len(keys)} needs-operator",
                f"    Newest: {newest_text}",
                f"    {C_DIM}Answer: scripts/inbox.sh --project {proj_name} list{RESET}",
            ]
        )

    if not blocks:
        # No needs-operator item anywhere -- emit nothing (suppress section entirely).
        return

    print(f"\n{C_YEL}{C_BOLD}{MARK} NEEDS OPERATOR{RESET}")
    print(RULE * _INBOX_DIVIDER_WIDTH)
    for block in blocks:
        print("")
        for line in block:
            print(line)
    print("")


# ---------------------------------------------------------------------------
# OVERWATCH section scanner
# ---------------------------------------------------------------------------

# Action names from check-transient-api-error.sh that map to TRANSIENT type.
_OVERWATCH_TRANSIENT_ACTIONS = frozenset(
    {
        "transient-auto-requeued",
        "dry-run-transient-would-requeue",
    }
)

# Action names that map to needs-human type (ceiling reached, bug filed, etc.)
_OVERWATCH_NEEDS_HUMAN_ACTIONS = frozenset(
    {
        "transient-ceiling-bug-filed",
        "dry-run-transient-ceiling-would-bug-file",
        "worktree-carries-commits-bug-filed",
        "bug-filed",
        "auto-fix-aborted",
    }
)

#: The entry types the OVERWATCH section shows; "info" records never are.
_OVERWATCH_SHOWN_TYPES = frozenset({"TRANSIENT", "needs-human"})

#: How much older than the newest record of its project's actions.log a shown
#: entry may be before it leaves the section.
_OVERWATCH_ENTRY_WINDOW = timedelta(days=7)


def _record_time(timestamp: str) -> datetime | None:
    """An actions.log record's timestamp as an aware datetime (UTC when it names no zone), or None when unreadable."""
    try:
        moment = datetime.fromisoformat(timestamp.strip())
    except ValueError:
        return None
    return moment if moment.tzinfo is not None else moment.replace(tzinfo=UTC)


def _overwatch_section_entries(entries: list[dict], max_entries: int) -> list[dict]:
    """The entries the OVERWATCH section shows for one project, newest first.

    *entries* is the project's whole actions.log, newest first, as
    ``_parse_overwatch_action_log`` returns it. Kept are the TRANSIENT and
    needs-human entries no more than ``_OVERWATCH_ENTRY_WINDOW`` older than
    the newest record of any type, however many routine records follow
    them; an entry whose timestamp cannot be read is never dropped for its
    age. At most *max_entries* are returned (0: no limit).
    """
    times = [moment for moment in (_record_time(entry["timestamp"]) for entry in entries) if moment is not None]
    cutoff = max(times) - _OVERWATCH_ENTRY_WINDOW if times else None
    shown: list[dict] = []
    for entry in entries:
        if entry["type"] not in _OVERWATCH_SHOWN_TYPES:
            continue
        moment = _record_time(entry["timestamp"])
        if cutoff is not None and moment is not None and moment < cutoff:
            continue
        shown.append(entry)
        if max_entries > 0 and len(shown) >= max_entries:
            break
    return shown


# ---------------------------------------------------------------------------
# In-progress resolution marker / Decision-event readers.
#
# A silent recovery is indistinguishable from a system that quietly did
# something wrong: while OVERWATCH's three-lane resolution stage
# (pgai_agent_kanban.overwatch.resolution_stage) is actively running Lane
# A's recovery drill or Lane B's force-ship, it writes an in-progress
# marker at <project_root>/overwatch/resolving.md
# (resolution_stage.write_resolving_marker) and removes it once the
# outcome is recorded (clear_resolving_marker). The lane verdict
# (pgai_agent_kanban.ops.verdict, behind why.sh and GET /verdicts) reads the
# identical file, so why.sh and this attention window can never disagree
# about whether a lane is currently resolving.
# ---------------------------------------------------------------------------


def _read_resolving_marker(proj_root: pathlib.Path) -> dict | None:
    """Return {"lane", "attempt", "version", "started_at"} from
    <proj_root>/overwatch/resolving.md, or None when the marker is absent
    or malformed (missing a required field). Never raises: a read error is
    treated identically to "no marker" — the attention window must not
    crash a live dashboard render over a transient/partial write.
    """
    marker = proj_root / "overwatch" / "resolving.md"
    if not marker.is_file():
        return None
    try:
        text = marker.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        _note_unreadable(marker, exc)
        return None

    fields: dict[str, str] = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or ":" not in line:
            continue
        key, _, val = line.partition(":")
        fields[key.strip()] = val.strip()

    lane = fields.get("lane")
    attempt = fields.get("attempt")
    version = fields.get("version")
    if not (lane and attempt and version):
        return None
    return {"lane": lane, "attempt": attempt, "version": version, "started_at": fields.get("started_at", "")}


_OVERWATCH_DECISION_FIELD_RE = {
    "lane": re.compile(r"^Lane:\s*(.*)$", re.MULTILINE),
    "version": re.compile(r"^Version:\s*(.*)$", re.MULTILINE),
    "outcome": re.compile(r"^Outcome:\s*(.*)$", re.MULTILINE),
    "timestamp": re.compile(r"^Timestamp:\s*(.*)$", re.MULTILINE),
}


def _read_last_overwatch_decision(release_state_path: pathlib.Path) -> dict | None:
    """Return {"lane", "version", "outcome", "timestamp"} for the LAST
    "## OVERWATCH Decision" event block in *release_state_path*
    (release-state.md is append-only, so the last occurrence is the most
    recent decision -- resolution_stage.write_decision_event's own
    contract). The block is read by ``task_status.read_section`` with
    ``last=True``, as the lane verdict (``ops.verdict``) reads it: the body
    of the last such heading, ending at the next level-2 heading. Within
    the block the first ``Lane:``, ``Version:``, ``Outcome:`` and
    ``Timestamp:`` lines are the fields. Returns None when the file is
    absent, unreadable, or carries no such block.
    """
    if not release_state_path.is_file():
        return None
    try:
        text = release_state_path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        _note_unreadable(release_state_path, exc)
        return None

    last = read_section(text, "OVERWATCH Decision", last=True)
    if last is None:
        return None

    result: dict[str, str] = {}
    for name, pattern in _OVERWATCH_DECISION_FIELD_RE.items():
        m = pattern.search(last)
        result[name] = m.group(1).strip() if m else ""
    return result


def _read_active_rc(release_state_path: pathlib.Path) -> str:
    """Return the "## Active RC" field's value, or "" when absent/unreadable.
    Used as the staleness guard: a Decision event is only surfaced when its
    own Version still matches the project's current Active RC — the same
    guard the lane verdict (pgai_agent_kanban.ops.verdict) applies, so the
    two surfaces agree on when a decision is still "live" versus superseded.

    Read through ``cm.read_state_field.read_release_state_field``; a field
    the loader refuses (missing heading, empty, not ``none``/vX.Y.Z) reads
    as "", exactly as an absent file does.
    """
    if not release_state_path.is_file():
        return ""
    try:
        return read_release_state_field(str(release_state_path), "Active RC")
    except (OSError, ValueError) as exc:
        _note_unreadable(release_state_path, exc)
        return ""


def _parse_overwatch_action_log(
    log_path: pathlib.Path,
    max_entries: int,
) -> list[dict]:
    """Parse the OVERWATCH action log and return a list of structured entry dicts.

    Each entry dict contains:
        timestamp (str):  ISO 8601 timestamp as recorded
        name      (str):  detection script name (e.g. "check-transient-api-error")
        target    (str):  affected resource (task ID, path, or project name)
        action    (str):  what was done (e.g. "transient-auto-requeued")
        backup    (str):  backup path or "none"
        reason    (str):  human-readable explanation
        type      (str):  "TRANSIENT", "needs-human", or "info"

    The record contract is the writers' (overwatch_log_action,
    resolution_stage.log_action, overwatch-revert.sh, and the bare-/tmp
    litter report wake_tmp_litter_check_and_report in temp.sh): one record per
    LF-terminated line, six tab-separated fields. Records are split at LF
    only, so a vertical tab, form feed or Unicode line separator inside a
    field stays part of it, and a line's own surrounding whitespace (a CR
    before the LF included) is trimmed without crossing a tab, so a record
    with an empty reason is still returned, with reason "".

    Records are returned in reverse-chronological order (newest first),
    capped at max_entries.  Blank lines and malformed lines (< 6
    tab-separated fields) are silently skipped.

    Args:
        log_path:    Path to the actions.log file.
        max_entries: Maximum number of entries to return (0 = unlimited).
    """
    if not log_path.is_file():
        return []

    entries: list[dict] = []
    try:
        raw_lines = log_path.read_bytes().decode("utf-8", errors="replace").split("\n")
    except OSError as exc:
        _note_unreadable(log_path, exc)
        return []

    for line in reversed(raw_lines):
        if not line.strip():
            continue
        parts = line.split("\t")
        if len(parts) < 6:
            continue
        # Trim the line's ends inside its first and last fields only, so an
        # all-whitespace field never takes a tab with it.
        parts[0] = parts[0].lstrip()
        parts[-1] = parts[-1].rstrip()
        ts, name, target, action, backup, reason = (parts[0], parts[1], parts[2], parts[3], parts[4], parts[5])

        # Determine type from action name.
        if action in _OVERWATCH_TRANSIENT_ACTIONS:
            item_type = "TRANSIENT"
        elif action in _OVERWATCH_NEEDS_HUMAN_ACTIONS:
            item_type = "needs-human"
        else:
            item_type = "info"

        entries.append(
            {
                "timestamp": ts,
                "name": name,
                "target": target,
                "action": action,
                "backup": backup,
                "reason": reason,
                "type": item_type,
            }
        )

        if max_entries > 0 and len(entries) >= max_entries:
            break

    return entries


@_reports_unreadable
def scan_overwatch_section(
    kanban_root: str,
    use_color: bool,
    max_entries: int = 50,
) -> None:
    """Scan per-project OVERWATCH action logs and print an OVERWATCH section.

    Reads ``kanban_root/projects/<name>/overwatch/actions.log`` for each
    registered project.  Renders the most recent OVERWATCH actions grouped by
    project, with TRANSIENT items (type="TRANSIENT") visually distinct from
    needs-human items (type="needs-human").

    The ``type`` field in the structured data is the machine-readable
    discriminator: "TRANSIENT" for tasks auto-requeued after a transient API
    error, "needs-human" for anomalies that require operator attention (ceiling
    reached, bug filed, etc.), and "info" for routine sweep events.

    Only TRANSIENT and needs-human entries are rendered, newest first and
    at most *max_entries* per project, however many info entries
    (sweep-start, sweep-end, check-ok) follow them; info entries are
    suppressed in the display. An entry leaves the section once it is more
    than seven days older than the newest record in its project's
    actions.log; one whose timestamp cannot be read is never dropped for
    its age.

    Also renders, per project, at most one of:

      - a "resolving" entry when OVERWATCH's three-lane resolution stage is
        actively running (an in-progress marker at
        ``<project_root>/overwatch/resolving.md`` — see
        ``_read_resolving_marker``), visually distinct from both TRANSIENT
        and needs-human so an in-progress autonomous recovery is never
        mistaken for a block still waiting on a human; or
      - a "decision" entry summarising the most recent "## OVERWATCH
        Decision" event in release-state.md, shown only while that
        decision's own Version still matches the project's current Active
        RC (the same staleness guard pgai_agent_kanban.ops.verdict applies)
        and only when the project's ship-policy HALT is still present (a
        Decision recorded against a HALT that has since cleared has
        nothing left for the operator to act on here).

    A "resolving" entry always takes priority over a "decision" entry for
    the same project — an in-progress attempt must never be shadowed by a
    stale prior decision.

    When no OVERWATCH data exists for any project, emits a "(no recent
    OVERWATCH activity)" message so the section is always present.

    Args:
        kanban_root:  Path to the kanban root directory.
        use_color:    When True, emit ANSI color codes and Unicode symbols.
        max_entries:  Maximum TRANSIENT and needs-human entries shown per
                      project (default 50; 0 shows every one in the window).
    """
    kanban_root_path = pathlib.Path(kanban_root)

    # ANSI codes — cyan for TRANSIENT (retryable) and for the in-progress
    # resolving state, red for needs-human (alarm), plain bold for a
    # completed decision (informational, not an alarm).
    RESET = "\033[0m" if use_color else ""
    C_RED = "\033[0;31m" if use_color else ""
    C_CYAN = "\033[0;36m" if use_color else ""
    C_BOLD = "\033[1m" if use_color else ""
    C_DIM = "\033[2m" if use_color else ""
    C_YEL = "\033[0;33m" if use_color else ""
    SHIELD = "\U0001f6e1" if use_color else "W"  # shield symbol for OVERWATCH

    found_any = False

    for proj_name, proj_root in _iter_projects(kanban_root_path):
        release_state_path = proj_root / "release-state.md"

        resolving = _read_resolving_marker(proj_root)
        decision = None
        if not resolving and (proj_root / "HALT").is_file():
            candidate = _read_last_overwatch_decision(release_state_path)
            if candidate and candidate.get("version") == _read_active_rc(release_state_path):
                decision = candidate

        log_path = proj_root / "overwatch" / "actions.log"
        # The whole log: routine records must not use up the section's limit.
        visible = _overwatch_section_entries(_parse_overwatch_action_log(log_path, 0), max_entries)
        if not (resolving or decision or visible):
            continue

        found_any = True

        proj_upper = proj_name.upper().replace("-", "_")
        print(f"\n  {C_BOLD}{proj_upper}{RESET}")

        if resolving:
            arrow = "⟳" if use_color else ">"  # matches the TRANSIENT arrow style
            print(f"\n  {arrow} {C_CYAN}{C_BOLD}resolving{RESET}  {C_DIM}{resolving.get('started_at', '')}{RESET}")
            print(
                f"    OVERWATCH resolving (lane {resolving['lane']}, "
                f"attempt {resolving['attempt']}) for {resolving['version']}"
            )
            print("")
        elif decision:
            check = "✓" if use_color else "*"
            outcome = decision.get("outcome", "")
            if len(outcome) > 160:
                outcome = outcome[:160] + "…"
            print(f"\n  {check} {C_CYAN}{C_BOLD}decision{RESET}  {C_DIM}{decision.get('timestamp', '')}{RESET}")
            print(f"    OVERWATCH Decision recorded (lane {decision['lane']}, {decision['version']})")
            if outcome:
                print(f"    {C_YEL}outcome:{RESET} {outcome}")
            print("")

        for entry in visible:
            ts = entry["timestamp"]
            target = entry["target"]
            action = entry["action"]
            reason = entry["reason"]
            etype = entry["type"]

            if etype == "TRANSIENT":
                # Cyan palette: retryable, not alarming.
                label_color = C_CYAN
                label = "TRANSIENT"
                arrow = "⟳" if use_color else ">"
            else:
                # Red palette: needs operator attention.
                label_color = C_RED
                label = "needs-human"
                arrow = "⚠" if use_color else "!"

            print(f"\n  {arrow} {label_color}{C_BOLD}{label}{RESET}" f"  {C_DIM}{ts}{RESET}")
            print(f"    target: {target}")
            print(f"    action: {action}")
            if reason and reason != "none":
                # Truncate long reason lines for display.
                reason_display = reason[:100] + "…" if len(reason) > 100 else reason
                print(f"    {C_YEL}reason:{RESET} {reason_display}")
            print("")

    if not found_any:
        print(f"\n  {C_DIM}(no recent OVERWATCH activity){RESET}")
    print("")


# ---------------------------------------------------------------------------
# CLI entry point
# ---------------------------------------------------------------------------


def _add_task_root_arguments(parser: argparse.ArgumentParser) -> None:
    """Add the task scanners' root arguments: one TASKS_ROOT, or --root pairs."""
    parser.add_argument(
        "tasks_root",
        nargs="?",
        default=None,
        help="Path to one tasks directory to scan; its tasks print without a project prefix.",
    )
    parser.add_argument(
        "--root",
        dest="roots",
        nargs=2,
        action="append",
        default=[],
        metavar=("PROJECT", "TASKS_DIR"),
        help=(
            "A project's tasks directory, repeated once per project in display order; "
            "each task prints as '<project>: <task id>' and the section's empty line prints once."
        ),
    )


def _task_roots_from_args(args: argparse.Namespace) -> TaskRoots:
    """The task roots one scanner call reads: TASKS_ROOT first, then each --root pair."""
    roots: list[tuple[str, str]] = [] if args.tasks_root is None else [("", args.tasks_root)]
    roots.extend((name, path) for name, path in args.roots)
    return roots


def main() -> None:
    """CLI entry point: select blocked-tasks, quarantine, or rejected-files scanner."""
    parser = argparse.ArgumentParser(
        description=(
            "Attention scanners for the pgai kanban dashboard. "
            "Scans for BLOCKED tasks, quarantine alerts, or quarantined files."
        ),
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    # --- blocked-tasks subcommand ---
    p_blocked = subparsers.add_parser(
        "blocked-tasks",
        help="Scan task directories for BLOCKED state.",
    )
    _add_task_root_arguments(p_blocked)
    color_group_b = p_blocked.add_mutually_exclusive_group()
    color_group_b.add_argument(
        "--color",
        dest="use_color",
        action="store_true",
        default=True,
        help="Enable ANSI color output (default).",
    )
    color_group_b.add_argument(
        "--no-color",
        dest="use_color",
        action="store_false",
        help="Disable ANSI color output.",
    )

    # --- quarantine subcommand ---
    p_quarantine = subparsers.add_parser(
        "quarantine",
        help="Scan project directories for quarantine alerts.",
    )
    p_quarantine.add_argument(
        "kanban_root",
        help="Path to the kanban root directory.",
    )
    color_group_q = p_quarantine.add_mutually_exclusive_group()
    color_group_q.add_argument(
        "--color",
        dest="use_color",
        action="store_true",
        default=True,
        help="Enable ANSI color output (default).",
    )
    color_group_q.add_argument(
        "--no-color",
        dest="use_color",
        action="store_false",
        help="Disable ANSI color output.",
    )
    p_quarantine.add_argument(
        "--threshold",
        type=int,
        default=3,
        metavar="N",
        help="Rejection count at which a file is quarantined (default: 3).",
    )

    # --- rejected-files subcommand ---
    p_rejected = subparsers.add_parser(
        "rejected-files",
        help="Scan project rejected/ directories and print QUARANTINED FILES section.",
    )
    p_rejected.add_argument(
        "kanban_root",
        help="Path to the kanban root directory.",
    )
    color_group_r = p_rejected.add_mutually_exclusive_group()
    color_group_r.add_argument(
        "--color",
        dest="use_color",
        action="store_true",
        default=True,
        help="Enable ANSI color output (default).",
    )
    color_group_r.add_argument(
        "--no-color",
        dest="use_color",
        action="store_false",
        help="Disable ANSI color output.",
    )

    # --- stale-working-tasks subcommand ---
    p_stale = subparsers.add_parser(
        "stale-working-tasks",
        help=(
            "Scan task directories for WORKING tasks whose age exceeds "
            "max-task-seconds.  Shows them as attention-worthy BEFORE the "
            "watchdog kill lands."
        ),
    )
    _add_task_root_arguments(p_stale)
    color_group_s = p_stale.add_mutually_exclusive_group()
    color_group_s.add_argument(
        "--color",
        dest="use_color",
        action="store_true",
        default=True,
        help="Enable ANSI color output (default).",
    )
    color_group_s.add_argument(
        "--no-color",
        dest="use_color",
        action="store_false",
        help="Disable ANSI color output.",
    )
    p_stale.add_argument(
        "--max-task-seconds",
        type=int,
        default=MAX_TASK_SECONDS_DEFAULT,
        metavar="N",
        help=(
            "Age threshold in seconds.  WORKING tasks older than this are "
            "shown as attention-worthy.  0 disables the check (default: %(default)s, "
            "the [wake] max_task_seconds default)."
        ),
    )

    # --- transient-tasks subcommand ---
    p_transient = subparsers.add_parser(
        "transient-tasks",
        help=(
            "Scan task directories for BLOCKED tasks caused by transient API "
            "errors (e.g. 529 Overloaded).  These tasks have Needs Human=no "
            "and will be auto-retried on the next wake."
        ),
    )
    _add_task_root_arguments(p_transient)
    color_group_t = p_transient.add_mutually_exclusive_group()
    color_group_t.add_argument(
        "--color",
        dest="use_color",
        action="store_true",
        default=True,
        help="Enable ANSI color output (default).",
    )
    color_group_t.add_argument(
        "--no-color",
        dest="use_color",
        action="store_false",
        help="Disable ANSI color output.",
    )

    # --- pending-approvals subcommand ---
    p_pending = subparsers.add_parser(
        "pending-approvals",
        help=(
            "Scan all registered projects for pending HUMAN-APPROVE gate tasks "
            "and render them in the needs-human stratum of the attention pane.  "
            "Each row shows the task ID, project label, RC version, and the "
            "approve/reject commands.  Positioned above the OVERWATCH ledger."
        ),
    )
    p_pending.add_argument(
        "kanban_root",
        help="Path to the kanban root directory.",
    )
    color_group_pa = p_pending.add_mutually_exclusive_group()
    color_group_pa.add_argument(
        "--color",
        dest="use_color",
        action="store_true",
        default=True,
        help="Enable ANSI color output (default).",
    )
    color_group_pa.add_argument(
        "--no-color",
        dest="use_color",
        action="store_false",
        help="Disable ANSI color output.",
    )

    # --- inbox subcommand ---
    p_inbox = subparsers.add_parser(
        "inbox",
        help=(
            "Print the OPERATOR INBOX section: each project's open inbox count "
            "and newest open question.  Prints nothing when no entry is open."
        ),
    )
    p_inbox.add_argument(
        "kanban_root",
        help="Path to the kanban root directory.",
    )
    color_group_in = p_inbox.add_mutually_exclusive_group()
    color_group_in.add_argument(
        "--color",
        dest="use_color",
        action="store_true",
        default=True,
        help="Enable ANSI color output (default).",
    )
    color_group_in.add_argument(
        "--no-color",
        dest="use_color",
        action="store_false",
        help="Disable ANSI color output.",
    )

    # --- needs-operator subcommand ---
    p_needs_op = subparsers.add_parser(
        "needs-operator",
        help=(
            "Print the NEEDS OPERATOR section: each project's count of bug and "
            "priority items at needs-operator and the newest open inbox "
            "question naming one of them.  Prints nothing when no project "
            "has a needs-operator item."
        ),
    )
    p_needs_op.add_argument(
        "kanban_root",
        help="Path to the kanban root directory.",
    )
    color_group_no = p_needs_op.add_mutually_exclusive_group()
    color_group_no.add_argument(
        "--color",
        dest="use_color",
        action="store_true",
        default=True,
        help="Enable ANSI color output (default).",
    )
    color_group_no.add_argument(
        "--no-color",
        dest="use_color",
        action="store_false",
        help="Disable ANSI color output.",
    )

    # --- overwatch-section subcommand ---
    p_overwatch = subparsers.add_parser(
        "overwatch-section",
        help=(
            "Scan per-project OVERWATCH action logs and print an OVERWATCH "
            "section.  TRANSIENT items (auto-requeued transient API errors) "
            "are rendered in a distinct style from needs-human items (ceiling "
            "reached, bug filed, etc.)."
        ),
    )
    p_overwatch.add_argument(
        "kanban_root",
        help="Path to the kanban root directory.",
    )
    color_group_ow = p_overwatch.add_mutually_exclusive_group()
    color_group_ow.add_argument(
        "--color",
        dest="use_color",
        action="store_true",
        default=True,
        help="Enable ANSI color output (default).",
    )
    color_group_ow.add_argument(
        "--no-color",
        dest="use_color",
        action="store_false",
        help="Disable ANSI color output.",
    )
    p_overwatch.add_argument(
        "--max-entries",
        type=int,
        default=50,
        metavar="N",
        help="Maximum TRANSIENT and needs-human entries shown per project (default: 50). 0 means no limit.",
    )

    args = parser.parse_args()

    if args.command == "blocked-tasks":
        scan_blocked_tasks(tasks_root=_task_roots_from_args(args), use_color=args.use_color)
    elif args.command == "quarantine":
        scan_quarantine(
            kanban_root=args.kanban_root,
            use_color=args.use_color,
            threshold=args.threshold,
        )
    elif args.command == "rejected-files":
        scan_rejected(kanban_root=args.kanban_root, use_color=args.use_color)
    elif args.command == "stale-working-tasks":
        scan_stale_working_tasks(
            tasks_root=_task_roots_from_args(args),
            use_color=args.use_color,
            max_task_seconds=args.max_task_seconds,
        )
    elif args.command == "transient-tasks":
        scan_transient_tasks(tasks_root=_task_roots_from_args(args), use_color=args.use_color)
    elif args.command == "pending-approvals":
        scan_pending_approvals_attention(
            kanban_root=args.kanban_root,
            use_color=args.use_color,
        )
    elif args.command == "inbox":
        scan_inbox_section(kanban_root=args.kanban_root, use_color=args.use_color)
    elif args.command == "needs-operator":
        scan_needs_operator_section(kanban_root=args.kanban_root, use_color=args.use_color)
    elif args.command == "overwatch-section":
        scan_overwatch_section(
            kanban_root=args.kanban_root,
            use_color=args.use_color,
            max_entries=args.max_entries,
        )


if __name__ == "__main__":
    main()
