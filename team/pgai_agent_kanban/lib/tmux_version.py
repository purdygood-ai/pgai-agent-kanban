"""
tmux_version.py — read the version number out of ``tmux -V`` output.

``tmux -V`` prints ``tmux <version>``, and the version word varies by build:
a release (``3.4``), a patch release (``3.3a``), a development build
(``next-3.4``) or a release candidate (``3.4-rc``). The reader takes the
first ``MAJOR.MINOR`` (or bare ``MAJOR``) number in the word after
``tmux``, so all of those read as the release they belong to.

The dashboard launcher (``scripts/dashboard/create.sh``) checks its tmux
floor through the command line below, and the cold-build test that checks
tmux inside a built image imports :func:`read_tmux_version`, so both read a
version the same way.

Public API
----------
    read_tmux_version(text) -> tuple[int, int] | None

Command line
------------
    python3 -m pgai_agent_kanban.lib.tmux_version [TEXT]

TEXT is ``tmux -V`` output; with no TEXT it is read from stdin. Prints
``MAJOR.MINOR`` and exits 0, or prints nothing and exits 1 when no version
can be read.
"""

from __future__ import annotations

import argparse
import re
import sys

_VERSION_NUMBER = re.compile(r"(\d+)(?:\.(\d+))?")


def read_tmux_version(text: str) -> tuple[int, int] | None:
    """Return ``(major, minor)`` from ``tmux -V`` output, or None when none can be read.

    *text* is the whole output (``tmux 3.3a``) or the version word alone
    (``3.3a``). A missing minor reads as 0. Examples: ``tmux 3.3a`` ->
    ``(3, 3)``, ``tmux 3.4`` -> ``(3, 4)``, ``tmux next-3.4`` -> ``(3, 4)``,
    ``tmux master`` -> None.
    """
    words = text.split()
    if words and words[0].lower() == "tmux":
        words = words[1:]
    if not words:
        return None
    match = _VERSION_NUMBER.search(words[0])
    if match is None:
        return None
    return int(match.group(1)), int(match.group(2) or 0)


def main(argv: list[str] | None = None) -> int:
    """Print ``MAJOR.MINOR`` for the given ``tmux -V`` output; exit 1 when none can be read."""
    parser = argparse.ArgumentParser(
        prog="python3 -m pgai_agent_kanban.lib.tmux_version",
        description="Print MAJOR.MINOR from `tmux -V` output (argument, else stdin); exit 1 when unreadable.",
    )
    parser.add_argument("text", nargs="?", help="tmux -V output, e.g. 'tmux 3.3a'; read from stdin when omitted")
    args = parser.parse_args(argv)
    text = args.text if args.text is not None else sys.stdin.read()
    version = read_tmux_version(text)
    if version is None:
        return 1
    print(f"{version[0]}.{version[1]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
