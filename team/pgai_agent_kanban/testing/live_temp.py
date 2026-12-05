"""
live_temp.py -- what a test run added to the live temp root.

The unit-test runner gives pytest its own scratch root, so a test has no
reason to write the live framework temp root. Around the suite the runner
lists that root's top level and its ``projects/`` folder, and after the
suite reports each new entry nothing but a wake, the dashboard, cron or an
agent in a wake running beside the suite makes. This module is that listing
and that comparison.

An entry is accepted -- never reported -- when it is:

  - at the top level, a name the name list knows
    (:func:`pgai_agent_kanban.lib.temp_names.lookup`), a provider CLI
    session folder (:data:`~pgai_agent_kanban.lib.temp_names.PROVIDER_SESSION_PATTERNS`),
    or an agent's scratch folder (:data:`AGENT_SCRATCH_PATTERNS`: the
    ``sandbox-XXXXXX`` recipe, or a role word, optionally a task sequence
    number, then ``-`` and more, as ``tester055-bugs-wxLv`` from
    ``mktemp -d -p "$PGAI_AGENT_KANBAN_TEMP_DIR" tester055-bugs-XXXX``);
  - at the top level, when the kanban root registers at least one project,
    a registered project's runner scratch root: the fixed name
    ``pgai_<name>_tmp`` (:data:`PROJECT_RUNNER_ROOT_PATTERN`, as
    ``pgai_myapp_tmp``) a managed project's test runner makes under the
    ``TMPDIR`` a wake exports, ``pgai_kanban_tmp`` excepted -- the same
    shape ``_pgai_tmp_is_managed_project_temp_root`` in
    ``scripts/lib/temp.sh`` reads as a managed project's root;
  - under ``projects/``, a project registered in the kanban root's
    ``projects.cfg``.

Everything else that appeared during the suite -- a test's literal-path
write of any other name included -- is reported by full path. Agent scratch
folders stay off the temp name list, so the temp purge never plans to
remove one; accepting them here changes only what this check reports.
The module reads names only: it never opens, changes or removes an entry.

CLI:

  python3 -m pgai_agent_kanban.testing.live_temp list ROOT
      Print the listing of ROOT, one entry per line: each top-level name,
      then ``projects/<name>`` for each entry in ROOT/projects. An absent
      ROOT lists nothing. Exits 0.

  python3 -m pgai_agent_kanban.testing.live_temp compare ROOT --before FILE [--kanban-root DIR]
      Read an earlier listing from FILE (``-`` for stdin), list ROOT again,
      and print the full path of each new entry that is not accepted, one
      per line. --kanban-root names the root whose projects.cfg says which
      projects are registered (default: none registered, so neither a
      ``projects/<name>`` entry nor a ``pgai_<name>_tmp`` runner root is
      accepted). Exits 0, or 2 when FILE cannot be read.
"""

from __future__ import annotations

import argparse
import os
import pathlib
import sys
from collections.abc import Iterable, Sequence

# Started by file path, this module has no parent package: put the
# pgai_agent_kanban/ this file sits in at the front of sys.path so the
# imports below resolve from the same tree. Imported as a package member,
# sys.path is left untouched.
if not __package__:
    _OWN_PACKAGE_ROOT = str(pathlib.Path(__file__).resolve().parents[2])
    if _OWN_PACKAGE_ROOT not in sys.path:
        sys.path.insert(0, _OWN_PACKAGE_ROOT)

from pgai_agent_kanban.lib import temp_names, temp_root  # noqa: E402
from pgai_agent_kanban.ops.projects import registered_project_names  # noqa: E402

#: The folder whose entries are listed one level down.
PROJECTS_DIR = "projects"

#: Top-level scratch folders an agent makes in the live temp root from a
#: wake that may run beside the suite: the sandbox recipe (``sandbox-XXXXXX``)
#: and a role word with an optional task sequence number (``tester055-bugs-wxLv``).
#: The two-letter roles need the number, so a short ``pm-``/``po-``/``cm-``
#: name a test writes is still reported. Shell globs, matched by
#: :func:`pgai_agent_kanban.lib.temp_names.pattern_matches`.
AGENT_SCRATCH_PATTERNS = (
    "sandbox-?*",
    "tester*-?*",
    "coder*-?*",
    "writer*-?*",
    "overwatch*-?*",
    "pm[0-9]*-?*",
    "po[0-9]*-?*",
    "cm[0-9]*-?*",
)

#: The fixed-name scratch root a managed project's test runner keeps under
#: the shared ``pgai_`` prefix (``pgai_myapp_tmp``). A wake exports the live
#: temp root as ``TMPDIR``, so a sibling project's runner started in a
#: concurrent wake makes this name at the top level. A shell glob, matched
#: by :func:`pgai_agent_kanban.lib.temp_names.pattern_matches`.
PROJECT_RUNNER_ROOT_PATTERN = "pgai_?*_tmp"

#: The kanban's own default temp-root name: never a sibling project's
#: runner root, so a ``pgai_kanban_tmp`` inside the live root is reported.
KANBAN_TEMP_ROOT_NAME = temp_root.DEFAULT_TMP_SUBDIR


def list_entries(root: str | os.PathLike[str]) -> list[str]:
    """The listing of *root*: its top-level names, then ``projects/<name>``
    for each entry of ``root/projects``, sorted. An absent or unreadable
    *root* (or ``projects/``) contributes nothing."""
    base = pathlib.Path(root)
    entries: list[str] = []
    try:
        entries.extend(child.name for child in base.iterdir())
    except OSError:
        return []
    projects = base / PROJECTS_DIR
    if projects.is_dir() and not projects.is_symlink():
        try:
            entries.extend(f"{PROJECTS_DIR}/{child.name}" for child in projects.iterdir())
        except OSError:
            pass
    return sorted(entries)


def is_project_runner_root(name: str, registered: Iterable[str]) -> bool:
    """True when top-level *name* is a registered project's runner scratch
    root: *registered* names at least one project and *name* has the
    ``pgai_<name>_tmp`` shape (:data:`PROJECT_RUNNER_ROOT_PATTERN`) without
    being :data:`KANBAN_TEMP_ROOT_NAME`. The name alone cannot say which
    registered project made it; with none registered, no runner made it."""
    if name == KANBAN_TEMP_ROOT_NAME or not any(True for _ in registered):
        return False
    return temp_names.pattern_matches(PROJECT_RUNNER_ROOT_PATTERN, name)


def is_accepted(entry: str, registered: Iterable[str]) -> bool:
    """True when *entry* (a line of :func:`list_entries`) is one a wake, the
    dashboard, cron or a concurrent wake's agent makes: a registered project
    under ``projects/``, or at the top level a listed name, a provider
    session folder, an agent scratch folder (:data:`AGENT_SCRATCH_PATTERNS`)
    or a registered project's runner scratch root (:func:`is_project_runner_root`)."""
    names = list(registered)
    prefix = f"{PROJECTS_DIR}/"
    if entry.startswith(prefix):
        return entry[len(prefix) :] in set(names)
    if temp_names.lookup(entry) is not None:
        return True
    patterns = (*temp_names.PROVIDER_SESSION_PATTERNS, *AGENT_SCRATCH_PATTERNS)
    if any(temp_names.pattern_matches(pattern, entry) for pattern in patterns):
        return True
    return is_project_runner_root(entry, names)


def new_entries(before: Iterable[str], after: Iterable[str], registered: Iterable[str]) -> list[str]:
    """The entries of *after* absent from *before* that are not accepted, sorted."""
    known = set(before)
    names = list(registered)
    return sorted(entry for entry in set(after) - known if not is_accepted(entry, names))


def _read_listing(source: str) -> list[str]:
    text = sys.stdin.read() if source == "-" else pathlib.Path(source).read_text(encoding="utf-8")
    return [line for line in text.splitlines() if line.strip()]


def main(argv: Sequence[str] | None = None) -> int:
    """Command-line entry point: ``list ROOT`` or ``compare ROOT --before FILE``."""
    parser = argparse.ArgumentParser(
        prog="python3 -m pgai_agent_kanban.testing.live_temp",
        description="List the live temp root, or report what a test run added to it.",
    )
    sub = parser.add_subparsers(dest="command", required=True)
    listing = sub.add_parser("list", help="print ROOT's top level and projects/ entries, one per line")
    listing.add_argument("root", help="the temp root to list")
    compare = sub.add_parser(
        "compare",
        help=(
            "print the full path of each new entry no wake, dashboard, cron, agent scratch step"
            " or registered project's runner makes"
        ),
    )
    compare.add_argument("root", help="the temp root to list again")
    compare.add_argument("--before", required=True, help="the earlier listing, a file or - for stdin")
    compare.add_argument("--kanban-root", default="", help="the kanban root whose projects.cfg registers projects")
    args = parser.parse_args(argv)

    if args.command == "list":
        for entry in list_entries(args.root):
            print(entry)
        return 0

    try:
        before = _read_listing(args.before)
    except OSError as exc:
        print(f"live_temp: cannot read the earlier listing {args.before}: {exc}", file=sys.stderr)
        return 2
    registered = registered_project_names(args.kanban_root) if args.kanban_root else []
    root = args.root.rstrip("/") or "/"
    for entry in new_entries(before, list_entries(args.root), registered):
        print(f"{root}/{entry}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
