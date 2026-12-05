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

Only this root's kanban lines count: ``cron_parser.lines_for_root`` drops
every kanban job line whose script path (bare or quoted) is under another
root and that sits outside this root's managed block, so an install beside
one that owns the crontab never shows the other's cadence.

Usage (CLI):
    python3 team/pgai_agent_kanban/dashboard/schedule_text.py \\
        <kanban_root> <cron_parser_path> < crontab_text

    kanban_root       — the kanban root holding pseudocron.cfg
    cron_parser_path  — absolute path to team/pm-agent/lib/cron_parser.py
    stdin             — the crontab text the caller read (may be empty)

Output:
    The schedule text, on stdout.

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

__all__ = ["PSEUDOCRON_CFG_NAME", "pseudocron_script_path", "schedule_text"]

PSEUDOCRON_CFG_NAME = "pseudocron.cfg"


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


def schedule_text(
    crontab_text: str,
    kanban_root: pathlib.Path,
    cron_parser_path: pathlib.Path,
    pseudocron_path: pathlib.Path | None = None,
) -> str:
    """Return the schedule text the dashboard's readers parse.

    Args:
        crontab_text: What ``crontab -l`` printed ("" for none).
        kanban_root: The kanban root; only its crontab lines count, and its
            ``pseudocron.cfg`` is read when the crontab schedules none.
        cron_parser_path: The cron_parser.py the readers parse with.
        pseudocron_path: The pseudocron.py whose reader parses the schedule
            (default: ``pseudocron_script_path()``).

    Returns:
        This root's crontab lines when they schedule a kanban entry or no
        pseudocron schedule is readable; else the pseudocron jobs as crontab
        lines, the root quoted as a shell word.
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
    return converted or own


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
