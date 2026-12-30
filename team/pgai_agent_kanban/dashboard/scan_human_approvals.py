#!/usr/bin/env python3
"""
scan_human_approvals.py — Scanner for pending HUMAN-APPROVE gate tasks.

Scans all registered projects (the attention pane's project list: each
project projects.cfg registers that has a folder, or every folder when it
registers none) for tasks whose task ID starts with
"HUMAN-APPROVE" and whose status is WAITING or BACKLOG (pending approval),
then prints a formatted listing suitable for dashboard window 13. A gate
that does not count under release.sh's per-cut rule
(``approval_gate.gate_standing`` with the project's release-state.md: one a
cancel retired, or one of an earlier cut of the open version) is not
pending and is not listed.

Each row includes:
  - project name
  - target RC / item awaiting approval (from task README ## Release Version)
  - age (elapsed time since status.md was last modified)
  - show content (the task's ## Goal section from README.md)
  - review commands: ordered list of copy-paste-ready command strings:
      scripts/show.sh --project <proj> --key <task-id>  (always present)
      scripts/show-test-report.sh --project <proj> --key <rc-version>
        (present only when the RC target version is known, i.e. starts with "v")
  - approve command: scripts/close.sh --project <proj> --key <task-id>
  - reject command:  scripts/wontdo.sh --project <proj> --key <task-id> --note '<reason>'
      (--note records why the gate was rejected in its status.md ## Close Note)

Empty state: one line — "no approvals pending."

Usage (CLI):
    python3 team/pgai_agent_kanban/dashboard/scan_human_approvals.py \\
        <kanban_root> [--color | --no-color]

Usage (import — window 13 renderer):
    from pgai_agent_kanban.dashboard.scan_human_approvals import (
        scan_pending_approvals,
    )
    scan_pending_approvals(kanban_root="/path/to/kanban", use_color=True)

Usage (import — structured data):
    from pgai_agent_kanban.dashboard.scan_human_approvals import (
        collect_pending_approvals,
    )
    records = collect_pending_approvals(kanban_root="/path/to/kanban")
    # returns list[dict] — see collect_pending_approvals docstring for field spec.

Exit codes:
    0 — always (errors in individual task reads are silently skipped)
"""

from __future__ import annotations

import argparse
import os
import pathlib
import shlex
import sys
import time
from collections.abc import Callable

# Run by file path (``python3 .../scan_human_approvals.py``) or loaded from a
# file outside its package, this module has no parent package and the
# interpreter puts only its own directory on sys.path, so the package import
# below would not resolve. Put this file's own package root -- the directory
# holding the pgai_agent_kanban/ this file sits in -- at the front of sys.path
# so the import resolves from the same tree, never another. Imported as a
# package member, sys.path is left untouched.
if not __package__:
    _OWN_PACKAGE_ROOT = str(pathlib.Path(__file__).resolve().parents[2])
    if _OWN_PACKAGE_ROOT not in sys.path:
        sys.path.insert(0, _OWN_PACKAGE_ROOT)

from pgai_agent_kanban.cm.approval_gate import STANDING_COUNTED, gate_standing  # noqa: E402
from pgai_agent_kanban.task_status import section_lines  # noqa: E402
from pgai_agent_kanban.task_status import section_value as _read_field  # noqa: E402

# ---------------------------------------------------------------------------
# Field reader helpers (mirrors pattern in scan_attention.py)
# ---------------------------------------------------------------------------


def _script_path(script: str, kanban_root: str | os.PathLike[str] | None) -> str:
    """``scripts/<script>`` as the panes print it, or the installed path under *kanban_root*, shell-quoted."""
    if kanban_root is None:
        return f"scripts/{script}"
    return shlex.quote(str(pathlib.Path(kanban_root) / "scripts" / script))


def approve_command(proj: str, task_id: str, *, kanban_root: str | os.PathLike[str] | None = None) -> str:
    """Return the copy-paste command that approves an approval gate (closes it DONE).

    The panes print ``scripts/close.sh ...``, run from the kanban root; with
    *kanban_root* the command names the script installed under it, so it
    runs from any directory (the ``why`` verdict line prints that form).
    Every surface that prints an approve command takes it from here.
    """
    return f"{_script_path('close.sh', kanban_root)} --project {proj} --key {task_id}"


def reject_command(proj: str, task_id: str, *, kanban_root: str | os.PathLike[str] | None = None) -> str:
    """Return the copy-paste command that rejects an approval gate.

    The command retires the gate as WONT-DO and carries ``--note`` with a
    ``<reason>`` slot for the operator to replace: wontdo.sh records that
    text in the gate's status.md under ``## Close Note``.  Every surface that
    prints a reject command (window 13, the attention pane, GET /approvals,
    the ``why`` verdict line) takes it from here; *kanban_root* is as for
    :func:`approve_command`.
    """
    return f"{_script_path('wontdo.sh', kanban_root)} --project {proj} --key {task_id} --note '<reason>'"


def _format_age(secs: int) -> str:
    """Format elapsed seconds as human-readable age string."""
    secs = max(0, secs)
    if secs < 60:
        return f"{secs}s"
    elif secs < 3600:
        return f"{secs // 60}m"
    elif secs < 86400:
        hrs = secs // 3600
        mins = (secs % 3600) // 60
        return f"{hrs}h {mins}m"
    else:
        days = secs // 86400
        hrs = (secs % 86400) // 3600
        return f"{days}d {hrs}h"


# ---------------------------------------------------------------------------
# Project discovery
# ---------------------------------------------------------------------------


def _iter_projects(kanban_root: pathlib.Path):
    """Yield (project_name, project_tasks_path) for each project with a tasks/ folder.

    The project list the attention pane and the dashboard's halt readers
    use (``halt_scope_projects`` over ``registered_projects``): each project
    ``projects.cfg`` registers that has a folder under ``projects/``,
    alphabetically -- or every folder when ``projects.cfg`` registers none.
    Hidden folders are skipped; with no ``projects/`` folder nothing is
    yielded.
    """
    # Imported here, not at module top: main_window imports status_line,
    # which imports this module.
    from pgai_agent_kanban.dashboard.main_window import halt_scope_projects
    from pgai_agent_kanban.lib.metrics.common import registered_projects

    kanban_root = pathlib.Path(kanban_root)
    for name in halt_scope_projects(kanban_root, registered_projects(kanban_root)):
        tasks_dir = kanban_root / "projects" / name / "tasks"
        if not name.startswith(".") and tasks_dir.is_dir():
            yield (name, tasks_dir)


# ---------------------------------------------------------------------------
# Pending approval scanner — internal helper
# ---------------------------------------------------------------------------

_PENDING_STATES = {"WAITING", "BACKLOG"}
_SKIP_DIRS = {"archive", "queues", "plans"}

#: Receives each gate file a scan could not read, and the error it raised.
UnreadableHook = Callable[[pathlib.Path, OSError], None]


def _collect_pending_approvals(
    kanban_root: pathlib.Path, on_unreadable: UnreadableHook | None = None
) -> list[dict]:
    """Return a list of pending HUMAN-APPROVE task dicts sorted by project + task_id.

    The projects walked are :func:`_iter_projects`'s. A gate whose status.md,
    or README.md, cannot be read is passed to *on_unreadable* as
    ``(path, exception)`` -- the attention pane counts it on its
    ``unreadable:`` line -- and a gate whose status.md cannot be read is
    skipped.

    Each dict contains:
      project      — project name
      task_id      — task ID (folder name, always starts with "HUMAN-APPROVE")
      release_ver  — ## Release Version from README.md (or task_id if absent)
      goal_lines   — list of strings from ## Goal section of README.md (show content)
      age_str      — human-readable age of the task's status.md mtime
      state        — WAITING or BACKLOG

    A gate that does not count for its version's current cut (module
    docstring) is skipped.

    This private helper is used internally by scan_pending_approvals (the window-14
    renderer) and by collect_pending_approvals (the public data API).
    """
    now = int(time.time())
    results = []

    for proj_name, tasks_dir in _iter_projects(kanban_root):
        if not tasks_dir.is_dir():
            continue
        for task_dir in sorted(tasks_dir.iterdir()):
            if not task_dir.is_dir():
                continue
            task_id = task_dir.name
            if task_id in _SKIP_DIRS:
                continue
            if not task_id.startswith("HUMAN-APPROVE"):
                continue

            status_file = task_dir / "status.md"
            readme_file = task_dir / "README.md"

            if not status_file.is_file():
                continue

            try:
                status_text = status_file.read_text(errors="replace")
            except OSError as exc:
                if on_unreadable is not None:
                    on_unreadable(status_file, exc)
                continue

            state = _read_field(status_text, "State").upper()
            if state not in _PENDING_STATES:
                continue
            release_state = str(tasks_dir.parent / "release-state.md")
            if gate_standing(str(tasks_dir), [task_id], release_state)[task_id] != STANDING_COUNTED:
                continue

            # Age from status.md mtime
            try:
                mtime = int(status_file.stat().st_mtime)
                age_secs = now - mtime
                age_str = _format_age(age_secs)
            except OSError:
                age_str = "unknown"

            # Read README for release version and goal (show content)
            release_ver = task_id  # fallback
            goal_lines: list[str] = []
            if readme_file.is_file():
                try:
                    readme_text = readme_file.read_text(errors="replace")
                    rv = _read_field(readme_text, "Release Version")
                    if rv:
                        release_ver = rv
                    goal_lines = section_lines(readme_text, "Goal", max_lines=4)
                except OSError as exc:
                    if on_unreadable is not None:
                        on_unreadable(readme_file, exc)

            results.append(
                {
                    "project": proj_name,
                    "task_id": task_id,
                    "release_ver": release_ver,
                    "goal_lines": goal_lines,
                    "age_str": age_str,
                    "state": state,
                }
            )

    # Sort: project name ascending, then task_id ascending
    results.sort(key=lambda r: (r["project"], r["task_id"]))
    return results


# ---------------------------------------------------------------------------
# Public pure function — structured records for API and other consumers
# ---------------------------------------------------------------------------


def _build_review_cmds(proj: str, task_id: str, rc: str) -> list[str]:
    """Return the ordered list of copy-paste-ready review command strings.

    Always includes the show.sh command for the gate task itself.  Includes
    the show-test-report.sh command only when the RC target version is known
    (identified by starting with "v") — never guesses or invents a key.

    Args:
        proj:    Project name.
        task_id: Approval task ID (e.g. "HUMAN-APPROVE-v1.10.0-099").
        rc:      RC version string from ## Release Version in README.md.
                 When absent, the fallback value is the task_id itself, which
                 will not start with "v" and so the test-report line is omitted.

    Returns:
        Ordered list of verbatim command strings; always at least one entry.
    """
    cmds: list[str] = [
        f"scripts/show.sh --project {proj} --key {task_id}",
    ]
    # Include the test-report line only when the version is recognisable
    # (starts with "v").  The fallback value for ## Release Version is the
    # task_id itself, which starts with "HUMAN-APPROVE" — never "v".
    if rc.startswith("v"):
        cmds.append(f"scripts/show-test-report.sh --project {proj} --key {rc}")
    return cmds


def collect_pending_approvals(
    kanban_root: str | os.PathLike[str],
    project: str | None = None,
    *,
    on_unreadable: UnreadableHook | None = None,
) -> list[dict]:
    """Return pending HUMAN-APPROVE records as structured data.

    Pure function: no I/O side effects, no print output.  The window-13
    renderer (scan_pending_approvals, through the same scan), the attention
    pane, the status line's APPROVAL count and the GET /approvals endpoint
    all read pending approvals here -- one implementation, every surface
    shows the same gates.

    Args:
        kanban_root: Path to the kanban root directory (string or path-like).
        project:     When supplied, return only records for this project name.
                     When None, return records for every project
                     :func:`_iter_projects` walks (aggregation view).
        on_unreadable: Called as ``(path, exception)`` for each gate file
                     that cannot be read (see _collect_pending_approvals).

    Returns:
        List of dicts, one per pending HUMAN-APPROVE task, sorted by project
        name then task_id.  Each dict has the following keys:

          task_id        — task folder name (e.g. "HUMAN-APPROVE-v1.10.0-099")
          project        — project name (e.g. "pgai-agent-kanban")
          state          — "WAITING" or "BACKLOG"
          rc             — RC version string from ## Release Version in README.md
          target_version — same as rc (alias; both are included for API consumers)
          age            — human-readable age string (e.g. "2h 5m")
          review         — show content from ## Goal in README.md (lines joined with " | ")
          review_cmds    — ordered list of verbatim operator review command strings:
                           [0] scripts/show.sh --project <p> --key <task-id> (always)
                           [1] scripts/show-test-report.sh --project <p> --key <rc>
                               (present only when target version is known)
          approve_cmd    — verbatim operator approve command string
          reject_cmd     — verbatim operator reject command string

        Returns an empty list when no approvals are pending (clean system).

    Raises:
        No exceptions.  Unreadable task folders are skipped (and reported
        to *on_unreadable* when given).
    """
    root = pathlib.Path(kanban_root)
    raw_records = _collect_pending_approvals(root, on_unreadable)

    records = []
    for r in raw_records:
        proj = r["project"]
        task_id = r["task_id"]
        rc = r["release_ver"]
        review = " | ".join(r["goal_lines"]) if r["goal_lines"] else ""
        review_cmds = _build_review_cmds(proj, task_id, rc)
        approve_cmd = approve_command(proj, task_id)
        reject_cmd = reject_command(proj, task_id)

        records.append(
            {
                "task_id": task_id,
                "project": proj,
                "state": r["state"],
                "rc": rc,
                "target_version": rc,
                "age": r["age_str"],
                "review": review,
                "review_cmds": review_cmds,
                "approve_cmd": approve_cmd,
                "reject_cmd": reject_cmd,
            }
        )

    if project is not None:
        records = [rec for rec in records if rec["project"] == project]

    return records


# ---------------------------------------------------------------------------
# Window-14 renderer — consumes collect_pending_approvals via _collect_pending_approvals
# ---------------------------------------------------------------------------


def scan_pending_approvals(kanban_root: str, use_color: bool = True) -> None:
    """Print the pending-approvals listing for dashboard window 13.

    Empty state: prints exactly one line — "no approvals pending."

    Each entry renders (in order):
      - Header: task-id and project label
      - RC/target, age, state
      - Show content (goal lines)
      - Review: block with copy-paste-ready review commands (show.sh always;
        show-test-report.sh when the RC version is known) — ABOVE Approve/Reject
      - Approve: verbatim approve command
      - Reject:  verbatim reject command

    Consumes _collect_pending_approvals() for the underlying data; the same
    data source backs the GET /approvals endpoint via collect_pending_approvals().
    """
    root = pathlib.Path(kanban_root)

    RESET = "\033[0m" if use_color else ""
    C_BOLD = "\033[1m" if use_color else ""
    C_DIM = "\033[2m" if use_color else ""
    C_RED = "\033[0;31m" if use_color else ""
    C_YEL = "\033[0;33m" if use_color else ""
    C_CYAN = "\033[0;36m" if use_color else ""
    C_GRN = "\033[0;32m" if use_color else ""
    C_BLU = "\033[0;34m" if use_color else ""
    HAND = "✋" if use_color else "!"  # ✋

    pending = _collect_pending_approvals(root)

    if not pending:
        print(f"  {C_DIM}no approvals pending.{RESET}")
        return

    for entry in pending:
        proj = entry["project"]
        task_id = entry["task_id"]
        ver = entry["release_ver"]
        age = entry["age_str"]
        state = entry["state"]
        goals = entry["goal_lines"]
        review_cmds = _build_review_cmds(proj, task_id, ver)

        # Header row: ✋ task-id [project]
        print(f"{HAND} {C_BOLD}{C_RED}{task_id}{RESET}" f"  {C_DIM}[{proj}]{RESET}")
        print(f"  RC/target:  {C_CYAN}{ver}{RESET}" f"   age: {C_DIM}{age}{RESET}" f"   state: {C_DIM}{state}{RESET}")

        # Show content (goal lines from README)
        if goals:
            for line in goals:
                print(f"  {line}")

        # Review block — copy-paste-ready commands ABOVE Approve/Reject
        print(f"  {C_BLU}Review:{RESET}")
        for cmd in review_cmds:
            print(f"    {cmd}")

        # Approve command
        print(f"  {C_GRN}Approve:{RESET}  {approve_command(proj, task_id)}")
        # Reject command
        print(f"  {C_RED}Reject: {RESET}  {reject_command(proj, task_id)}")
        print("")


# ---------------------------------------------------------------------------
# CLI entry point
# ---------------------------------------------------------------------------


def _main() -> None:
    parser = argparse.ArgumentParser(
        description="Scan for pending HUMAN-APPROVE gate tasks (dashboard window 13).",
    )
    parser.add_argument(
        "kanban_root",
        help="Path to the kanban root directory.",
    )
    parser.add_argument(
        "--color",
        dest="color",
        action="store_true",
        default=True,
        help="Enable ANSI color codes (default).",
    )
    parser.add_argument(
        "--no-color",
        dest="color",
        action="store_false",
        help="Disable ANSI color codes.",
    )
    args = parser.parse_args()

    use_color = args.color
    if os.environ.get("NO_COLOR") or os.environ.get("TERM") == "dumb":
        use_color = False

    scan_pending_approvals(args.kanban_root, use_color=use_color)


if __name__ == "__main__":
    _main()
