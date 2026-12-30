#!/usr/bin/env python3
"""
schedule_text.py — the schedule text the dashboard's schedule readers parse.

The dashboard's next-firing and status readers (status-band.sh,
next-cron-firings.sh, show-header.sh, show-multi.sh, show-status-window.sh
and the schedule pane sizing in create.sh) parse crontab text. A host that
schedules the wakes with pseudocron has no kanban crontab entries: its
schedule is ``<kanban root>/pseudocron.cfg``. This module answers the text
those readers parse: the crontab when it schedules any kanban entry of this
root, else the pseudocron schedule written as crontab lines
(``pseudocron.crontab_text``, parsed by ``pseudocron.parse_config`` -- the
scheduler's own reader), else the crontab with no other install's entries,
which the readers show as no schedule.

A ``pseudocron.cfg`` schedule runs only while the bundled scheduler runs.
When that schedule is the answer, no crontab job line runs a script of this
root, and the root's scheduler lock is not held
(``ops.scheduler_path.scheduler_lock_holder``: one look at the lock file and
one read of ``/proc/locks``; the lock is never taken), the text ends with one
comment line, ``SCHEDULER_STOPPED_MARK`` then :func:`scheduler_stopped_notice`.
Every cron parser skips it as a comment, so the readers keep the same rows;
the panes that show a next run show the notice or ``not running`` instead
(``dashboard_schedule_stopped_notice`` in ``scripts/dashboard/lib/schedule_text.sh``).

Only this root's kanban lines count: ``cron_parser.lines_for_root`` drops
every kanban job line that is not this root's by the rule of
``pgai_agent_kanban.container.lifecycle.crontab_job_lines`` (another root's
script path, a relative one with no ``cd <root> &&`` before it), so an
install beside one that owns the crontab never shows the other's cadence.

Usage (CLI):
    python3 team/pgai_agent_kanban/dashboard/schedule_text.py \\
        <kanban_root> <cron_parser_path> < crontab_text

    kanban_root       — the kanban root holding pseudocron.cfg
    cron_parser_path  — absolute path to team/pm-agent/lib/cron_parser.py
    stdin             — the crontab text the caller read (may be empty)

Output:
    The schedule text, on stdout; with a pseudocron schedule no scheduler
    runs, its last line is the stopped-scheduler comment.

Exit codes:
    0 — always. A pseudocron.cfg that cannot be read or loaded leaves the
        crontab text (this root's lines) as the answer.
"""

from __future__ import annotations

import argparse
import importlib.util
import pathlib
import shlex
import sys

# Run by file path this module has no parent package; put its own package
# root (the directory holding pgai_agent_kanban/) first on sys.path so the
# package import below resolves from the same tree, never another.
if not __package__:
    _OWN_PACKAGE_ROOT = str(pathlib.Path(__file__).resolve().parents[2])
    if _OWN_PACKAGE_ROOT not in sys.path:
        sys.path.insert(0, _OWN_PACKAGE_ROOT)

from pgai_agent_kanban.lib.cron_parser_loader import load_cron_parser  # noqa: E402

__all__ = [
    "PSEUDOCRON_CFG_NAME",
    "SCHEDULER_STOPPED_MARK",
    "pseudocron_script_path",
    "schedule_text",
    "scheduler_stopped_notice",
]

PSEUDOCRON_CFG_NAME = "pseudocron.cfg"
#: The start of the comment line that ends a pseudocron schedule no scheduler
#: runs; scripts/dashboard/lib/schedule_text.sh matches the same text.
SCHEDULER_STOPPED_MARK = "# pgai-kanban bundled scheduler not running: "


def pseudocron_script_path() -> pathlib.Path:
    """The pseudocron.py beside this package: ``scripts/pseudocron.py`` under
    the directory holding ``pgai_agent_kanban/`` (``team/`` in the repository,
    the kanban root in an install)."""
    return pathlib.Path(__file__).resolve().parents[2] / "scripts" / "pseudocron.py"


def _load_pseudocron(script_path: pathlib.Path):
    """Load pseudocron.py from *script_path* through importlib."""
    spec = importlib.util.spec_from_file_location("pseudocron", script_path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _schedules_kanban_entries(crontab_text: str, parser) -> bool:
    """True when *crontab_text* resolves at least one kanban roster entry.

    Without a loadable parser, any non-blank crontab counts, so the crontab
    keeps its place as the answer the readers have always used.
    """
    if not crontab_text.strip():
        return False
    if parser is None:
        return True
    try:
        return bool(parser.next_firings(crontab_text))
    except Exception:  # noqa: BLE001 — a dashboard read degrades, never raises
        return True


def _own_lines(crontab_text: str, kanban_root: pathlib.Path, parser) -> str:
    """*crontab_text* without other installs' kanban lines (unchanged when
    the parser cannot be loaded or filter)."""
    if parser is None or not crontab_text:
        return crontab_text
    try:
        return parser.lines_for_root(crontab_text, kanban_root)
    except Exception:  # noqa: BLE001 — a dashboard read degrades, never raises
        return crontab_text


def scheduler_stopped_notice(kanban_root: pathlib.Path) -> str:
    """The one line a pane shows in place of next runs when *kanban_root*'s bundled scheduler is not running.

    It names the command that starts the scheduler as ``why.sh`` prints it,
    runnable as printed, and that a scheduler in a container is not seen.
    """
    from pgai_agent_kanban.overwatch.halt_provenance import installed_script_command

    start = (
        f"PGAI_AGENT_KANBAN_ROOT_PATH={shlex.quote(str(kanban_root))} python3 "
        + installed_script_command(kanban_root, "pseudocron.py")
    )
    return (
        f"bundled scheduler not running; start it with {start} "
        "(a scheduler inside a container running this root is not visible from here)"
    )


def _bundled_scheduler_stopped(crontab_text: str, kanban_root: pathlib.Path, proc_root: pathlib.Path) -> bool:
    """True when no crontab job line runs a script of *kanban_root* and its scheduler lock is not held.

    Reads the lock, never takes it; a read that fails reads as running, so
    the panes keep the text they have always shown.
    """
    # Imported here: ops.scheduler_path imports from this module.
    from pgai_agent_kanban.container.lifecycle import crontab_job_lines
    from pgai_agent_kanban.ops.scheduler_path import scheduler_lock_holder

    try:
        if crontab_text.strip() and crontab_job_lines(crontab_text, kanban_root):
            return False
        held, _pid = scheduler_lock_holder(kanban_root, proc_root)
    except Exception:  # noqa: BLE001 — a dashboard read degrades, never raises
        return False
    return not held


def schedule_text(
    crontab_text: str,
    kanban_root: pathlib.Path,
    cron_parser_path: pathlib.Path,
    pseudocron_path: pathlib.Path | None = None,
    proc_root: pathlib.Path = pathlib.Path("/proc"),
) -> str:
    """Return the schedule text the dashboard's readers parse.

    Args:
        crontab_text: What ``crontab -l`` printed ("" for none).
        kanban_root: The kanban root; only its crontab lines count, and its
            ``pseudocron.cfg`` is read when the crontab schedules none.
        cron_parser_path: The cron_parser.py the readers parse with.
        pseudocron_path: The pseudocron.py whose reader parses the schedule
            (default: ``pseudocron_script_path()``).
        proc_root: The process table whose ``locks`` file says whether the
            scheduler lock is held.

    Returns:
        This root's crontab lines when they schedule a kanban entry or no
        pseudocron schedule is readable; else the pseudocron jobs as crontab
        lines, the root quoted as a shell word, ending with the
        ``SCHEDULER_STOPPED_MARK`` line when the bundled scheduler is not
        running.
    """
    try:
        parser = load_cron_parser(cron_parser_path)
    except Exception:  # noqa: BLE001 — a dashboard read degrades, never raises
        parser = None
    own = _own_lines(crontab_text, kanban_root, parser)
    if _schedules_kanban_entries(own, parser):
        return own
    cfg = kanban_root / PSEUDOCRON_CFG_NAME
    if not cfg.is_file():
        return own
    try:
        pseudocron = _load_pseudocron(pseudocron_path or pseudocron_script_path())
        jobs = pseudocron.parse_config(cfg.read_text(encoding="utf-8"), source=str(cfg))
        converted = pseudocron.crontab_text(jobs, shlex.quote(str(kanban_root)))
    except Exception:  # noqa: BLE001 — a dashboard read degrades, never raises
        return own
    if not converted:
        return own
    if _bundled_scheduler_stopped(crontab_text, kanban_root, proc_root):
        ending = "" if converted.endswith("\n") else "\n"
        return f"{converted}{ending}{SCHEDULER_STOPPED_MARK}{scheduler_stopped_notice(kanban_root)}\n"
    return converted


def main(argv: list[str] | None = None) -> int:
    """CLI entry point: print the schedule text for a kanban root."""
    parser = argparse.ArgumentParser(
        prog="schedule_text.py",
        description=(
            "Print the schedule text the dashboard's schedule readers parse: this root's lines of the crontab "
            "read on stdin when they schedule a kanban entry, else <kanban_root>/pseudocron.cfg written as "
            "crontab lines."
        ),
    )
    parser.add_argument("kanban_root", type=pathlib.Path, help="the kanban root holding pseudocron.cfg")
    parser.add_argument("cron_parser_path", type=pathlib.Path, help="path to pm-agent/lib/cron_parser.py")
    args = parser.parse_args(argv)
    sys.stdout.write(schedule_text(sys.stdin.read(), args.kanban_root, args.cron_parser_path))
    return 0


if __name__ == "__main__":
    sys.exit(main())
