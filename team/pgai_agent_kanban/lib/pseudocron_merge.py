"""
pseudocron_merge.py -- apply a pseudocron tier template without losing the operator's lines.

A tier change rewrites ``pseudocron.cfg`` from the chosen tier's template.
The file may carry lines the operator wrote: an opt-in job the template
ships commented out and the operator enabled, a job of their own, a note.
:func:`merge_schedule` returns the new file: the template, with each opt-in
the operator had enabled printed enabled in the opt-in's place, followed by
every operator line under one ``KEPT_HEADER`` comment.

How each line of the current file is read:

  - A blank line, a comment identical to a comment of any shipped tier
    template (``--template`` and every ``--other-template``), a
    ``# Tier: small|medium|large`` header, ``KEPT_HEADER`` itself, or a
    commented-out kanban job is template text: the new template replaces it.
  - A job the new template carries (compared ignoring runs of whitespace)
    is replaced by the template's copy.
  - A job that is one of the new template's commented-out opt-ins,
    uncommented -- the same text, or a job writing to the same
    ``>> <log>`` target, so an edited copy counts -- is printed, as the
    operator wrote it, in the opt-in's place.
  - Any other kanban job -- one whose command is a script under
    ``scripts/`` that a shipped template schedules, or a ``wake*.sh``
    dispatcher -- belongs to the old tier and is dropped.
  - Every other line -- the operator's own jobs and comments -- is kept, in
    its original order, after the template.

A second merge over its own result changes nothing. :func:`dropped_lines`
names each job of the old file the new one does not carry, for the caller
to list beside the backup path.

Usage (command line, for install-pseudocron.sh)::

    python3 -m pgai_agent_kanban.lib.pseudocron_merge merge --current pseudocron.cfg \\
        --template pseudocron-medium.cfg.example --other-template pseudocron-small.cfg.example
    python3 -m pgai_agent_kanban.lib.pseudocron_merge dropped BEFORE AFTER

``merge`` prints the merged file; ``dropped`` prints each job line of
BEFORE that AFTER does not carry, one per line. Exit status: 0 on success,
1 when a file cannot be read.

Public API:
    KEPT_HEADER
    merge_schedule(current, template, other_templates=()) -> str
    dropped_lines(before, after) -> list[str]
    main(argv=None) -> int
"""

from __future__ import annotations

import argparse
import os
import re
import sys
from collections.abc import Iterable, Sequence

__all__ = ["KEPT_HEADER", "dropped_lines", "main", "merge_schedule"]

#: The comment line the kept operator lines follow in a merged file.
KEPT_HEADER = "# --- Operator lines kept from the previous pseudocron.cfg ---"

_TIER_HEADER_RE = re.compile(r"^#\s*tier:\s*(small|medium|large)\s*$", re.IGNORECASE)
_MINUTE_RE = re.compile(r"^[0-9]+$")
_LOG_TARGET_RE = re.compile(r">>\s*(\S+)")
_WAKE_SCRIPT_RE = re.compile(r"^wake[A-Za-z0-9_.-]*\.sh$")


def _norm(line: str) -> str:
    """*line* with runs of whitespace collapsed and its ends stripped."""
    return " ".join(line.split())


def _is_comment(line: str) -> bool:
    return line.lstrip().startswith("#")


def _uncomment(line: str) -> str:
    """*line* without its leading ``#`` and the whitespace after it."""
    return line.lstrip()[1:].lstrip()


def _job_command(line: str) -> str:
    """The command word of a pseudocron job line (``<minute> <command...>``), or ""."""
    fields = line.split()
    if len(fields) < 2 or not _MINUTE_RE.match(fields[0]):
        return ""
    return fields[1]


def _log_target(line: str) -> str:
    match = _LOG_TARGET_RE.search(line)
    return match.group(1) if match else ""


class _Template:
    """What the shipped templates say about the lines a schedule may hold."""

    def __init__(self, template: str, other_templates: Iterable[str]) -> None:
        self.lines = template.splitlines()
        self.active: set[str] = set()
        self.optin_by_text: dict[str, int] = {}
        self.optin_by_log: dict[str, int] = {}
        self.comments: set[str] = set()
        self.scripts: set[str] = set()
        for index, line in enumerate(self.lines):
            if _is_comment(line):
                body = _uncomment(line)
                if _job_command(body):
                    self.optin_by_text.setdefault(_norm(body), index)
                    log = _log_target(body)
                    if log:
                        self.optin_by_log.setdefault(log, index)
            elif line.strip():
                self.active.add(_norm(line))
        for text in (template, *other_templates):
            for line in text.splitlines():
                if _is_comment(line):
                    self.comments.add(_norm(line))
                command = _job_command(_uncomment(line) if _is_comment(line) else line)
                if "scripts/" in command:
                    self.scripts.add(os.path.basename(command))

    def is_kanban_job(self, line: str) -> bool:
        """True for a job running a script a shipped template schedules, or a wake dispatcher."""
        command = _job_command(line)
        if "scripts/" not in command:
            return False
        name = os.path.basename(command)
        return name in self.scripts or bool(_WAKE_SCRIPT_RE.match(name))

    def is_template_text(self, line: str) -> bool:
        """True for a blank line or a comment the templates own (see the module docstring)."""
        if not line.strip():
            return True
        if not _is_comment(line):
            return False
        normed = _norm(line)
        if normed in self.comments or normed == KEPT_HEADER or _TIER_HEADER_RE.match(normed):
            return True
        return self.is_kanban_job(_uncomment(line))

    def enabled_slot(self, line: str) -> int | None:
        """The index of the new template's opt-in *line* enables, or None."""
        slot = self.optin_by_text.get(_norm(line))
        if slot is None:
            log = _log_target(line)
            slot = self.optin_by_log.get(log) if log else None
        return slot


def merge_schedule(current: str, template: str, other_templates: Sequence[str] = ()) -> str:
    """Return *template* applied over the schedule *current*, keeping the operator's lines.

    Args:
        current:         The schedule file's text as it is now.
        template:        The new tier template's text.
        other_templates: The other shipped tier templates' text, so comments
                         and scripts an earlier tier wrote are read as
                         template text, not as the operator's.

    Returns:
        The new file text, newline-terminated (the module docstring says
        which lines are kept, enabled in place, or dropped).
    """
    shipped = _Template(template, other_templates)
    enabled: dict[int, list[str]] = {}
    kept: list[str] = []
    for line in current.splitlines():
        if shipped.is_template_text(line):
            continue
        if not _is_comment(line) and _job_command(line):
            if _norm(line) in shipped.active:
                continue
            slot = shipped.enabled_slot(line)
            if slot is not None:
                enabled.setdefault(slot, []).append(line.rstrip())
                continue
            if shipped.is_kanban_job(line):
                continue
        kept.append(line.rstrip())
    out: list[str] = []
    for index, line in enumerate(shipped.lines):
        out.extend(enabled.get(index, [line]))
    if kept:
        while out and not out[-1].strip():
            out.pop()
        out += ["", KEPT_HEADER, *kept]
    return "\n".join(out) + "\n"


def dropped_lines(before: str, after: str) -> list[str]:
    """Each job line of *before* that *after* does not carry, in *before*'s order.

    Lines are compared ignoring runs of whitespace; comments and blank lines
    are never listed.
    """
    carried = {_norm(line) for line in after.splitlines()}
    return [
        line.rstrip()
        for line in before.splitlines()
        if line.strip() and not _is_comment(line) and _norm(line) not in carried
    ]


def _read(path: str) -> str:
    with open(path, encoding="utf-8", errors="surrogateescape") as handle:
        return handle.read()


def _cli_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python3 -m pgai_agent_kanban.lib.pseudocron_merge",
        description="Apply a pseudocron tier template over an existing pseudocron.cfg, keeping the operator's lines.",
        epilog=(
            "Exit status: 0 on success; 1 when a file cannot be read. Example: "
            "python3 -m pgai_agent_kanban.lib.pseudocron_merge merge --current pseudocron.cfg "
            "--template pseudocron-medium.cfg.example > pseudocron.cfg.new"
        ),
    )
    commands = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")
    merge = commands.add_parser(
        "merge",
        help="print the merged schedule",
        description=(
            "Print the new schedule: the template's lines, each opt-in the operator enabled kept "
            "enabled in its place, and the operator's own lines after them."
        ),
    )
    merge.add_argument("--current", required=True, metavar="FILE", help="the schedule file as it is now")
    merge.add_argument("--template", required=True, metavar="FILE", help="the new tier's template")
    merge.add_argument(
        "--other-template",
        action="append",
        default=[],
        metavar="FILE",
        help="another shipped tier template, read for its comments and scripts; repeatable",
    )
    dropped = commands.add_parser(
        "dropped",
        help="print each job line of BEFORE that AFTER does not carry",
        description="Print each job line of BEFORE that AFTER does not carry, one per line, in BEFORE's order.",
    )
    dropped.add_argument("before", metavar="BEFORE", help="the schedule file before the change")
    dropped.add_argument("after", metavar="AFTER", help="the schedule file after the change")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Command-line entry: ``merge`` prints the merged schedule, ``dropped`` the dropped job lines."""
    args = _cli_parser().parse_args(argv)
    try:
        if args.command == "merge":
            others = [_read(path) for path in args.other_template]
            sys.stdout.write(merge_schedule(_read(args.current), _read(args.template), others))
        else:
            for line in dropped_lines(_read(args.before), _read(args.after)):
                print(line)
    except OSError as exc:
        print(f"pseudocron_merge: cannot read {exc.filename}: {exc.strerror}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
