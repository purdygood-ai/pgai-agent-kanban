#!/usr/bin/env python3
"""
release_state_records.py -- is a record already in release-state.md?

After the tag, ``cm/release.sh`` appends records to the project's
release-state.md: the Auto-Resolve Event, the Operator Override event, the
Auto-Ship Events, the Campaign Spend Event and the Push Lag Event
(``team/scripts/lib/cm/release_close.sh`` and the stages it calls). A run
killed after one of those appends, and run again, must not append it a
second time. Each writer asks this module first, through the bash helper
``cm_release_record_missing`` (``team/scripts/lib/cm/release_record_once.sh``),
and writes only when its own record for this version is not there yet.

A record is one ``## <heading>`` section; the same heading repeats, once per
event. Each writer names the lines that make a record its own, e.g.
``Version: v1.2.3`` and ``Trigger: 2`` for an Auto-Ship Event. A record
matches when one section under the heading holds every one of those lines.
A record of an earlier version carries that version's value, so it never
matches the current one.

Reading is liberal, the way a hand-edited file varies: the heading is found
by the one section reader (``pgai_agent_kanban.task_status``), and a line
compares equal whatever its letter case, its leading list bullet (``-``,
``*`` or ``+``), the spacing around its first colon, and its runs of spaces
or tabs.

This module reads only; it never writes release-state.md.

Usage (CLI)::

    python3 -m pgai_agent_kanban.cm.release_state_records has \\
        <release-state.md> --heading "Auto-Ship Event" \\
        --line "Version: v1.2.3" --line "Trigger: 2"

Exit 0 when the record is there, 1 when it is not (a missing file has no
record), 2 for bad arguments (argparse). Prints nothing.
"""

import argparse
import pathlib
import re
import sys

# Run by file path the module has no parent package; put this tree's own
# package root first so the package imports resolve from the same tree.
# Imported as a package member, sys.path is left untouched.
if not __package__:
    _OWN_PACKAGE_ROOT = str(pathlib.Path(__file__).resolve().parents[2])
    if _OWN_PACKAGE_ROOT not in sys.path:
        sys.path.insert(0, _OWN_PACKAGE_ROOT)

from pgai_agent_kanban import task_status as ts  # noqa: E402

_BULLET_RE = re.compile(r"^[-*+]\s+")
_FIRST_COLON_RE = re.compile(r"\s*:\s*")
_SPACE_RUN_RE = re.compile(r"\s+")


def record_blocks(text: str, heading: str) -> list[list[str]]:
    """The body lines of every ``## <heading>`` section in *text*, in file order.

    Each body is read by the one section reader; its span only moves the
    read past that section to the next one under the same repeated heading.
    """
    blocks: list[list[str]] = []
    rest = text.replace("\r\n", "\n")
    while True:
        body = ts.read_section(rest, heading)
        span = ts.section_span(rest, heading)
        if body is None or span is None:
            return blocks
        blocks.append(body.splitlines())
        rest = rest[span.body_end :]


def _normal(line: str) -> str:
    """*line* in the form two record lines are compared in."""
    text = _BULLET_RE.sub("", line.strip())
    text = _FIRST_COLON_RE.sub(": ", text, count=1)
    return _SPACE_RUN_RE.sub(" ", text).casefold()


def has_record(text: str, heading: str, lines: list[str]) -> bool:
    """True when one ``## <heading>`` section of *text* holds every line of *lines*.

    With no *lines*, any section under the heading is a match.
    """
    wanted = {_normal(line) for line in lines}
    for block in record_blocks(text, heading):
        if wanted <= {_normal(line) for line in block}:
            return True
    return False


def main(argv: list[str] | None = None) -> int:
    """Run the ``has`` command; return 0 (record there), 1 (not there) or 2 (bad arguments)."""
    parser = argparse.ArgumentParser(
        prog="python3 -m pgai_agent_kanban.cm.release_state_records",
        description="Tell whether release-state.md already holds a record.",
    )
    sub = parser.add_subparsers(dest="command", required=True)
    has = sub.add_parser(
        "has",
        help="exit 0 when a '## <heading>' section holds every --line, 1 when none does",
    )
    has.add_argument("release_state", help="path to the project's release-state.md")
    has.add_argument("--heading", required=True, help="the record's heading without '## ', e.g. 'Push Lag Event'")
    has.add_argument(
        "--line",
        action="append",
        default=[],
        help="a line the record must hold, e.g. 'Version: v1.2.3'; repeat for each line",
    )
    args = parser.parse_args(argv)

    path = pathlib.Path(args.release_state)
    if not path.is_file():
        return 1
    text = path.read_text(encoding="utf-8", errors="replace")
    return 0 if has_record(text, args.heading, args.line) else 1


if __name__ == "__main__":
    sys.exit(main())
