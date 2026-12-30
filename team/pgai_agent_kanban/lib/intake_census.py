"""
intake_census.py -- which tasks still hold a running intake item open.

The wake closes a running ``finalize=report`` requirements item only once
every task that cites it has finished (``close_intake_on_finalize_report``
and ``sweep_running_intake_census`` in team/scripts/lib/wake_lifecycle.sh).
This module is that census.

A task cites an item when a path in its README's ``## Inputs`` names the
item's file. Both sides are resolved the same way before they are compared
-- ``os.path.realpath``, so a root reached through a symlink, a doubled
slash or a ``.``/``..`` segment compares equal to the plain spelling -- and
a README whose ``## Inputs`` holds the item's path as written still counts.
Only absolute paths ending ``.md`` are read from ``## Inputs``: each
whitespace-separated word, and each stretch of a line from a ``/`` that
starts a word to the next ``.md`` that ends one, spaces included, is taken
with surrounding quotes, backticks, brackets and trailing punctuation
dropped. The section ends at the next ``##`` or ``###`` heading.

Usage:
    python3 -m pgai_agent_kanban.lib.intake_census sibling-census TASKS_ROOT REQ_PATH

prints one line and exits 0:

    ok:<N>
        <N> task folders cite REQ_PATH, every one is DONE or WONT-DO, and
        at least one outside ``## Role`` PM is DONE (a README with no
        ``## Role`` counts as such work). ``ok:0`` means no task cites it;
        the wake keeps such an item running rather than closing it.
    skip:<N> sibling(s), <M> non-terminal: <id>:<STATE>, ...
        <M> of the <N> citing tasks are not finished, each named with its
        state.
    skip:<N> sibling(s), all finished, none but a PM task DONE: <id>:<STATE>, ...; ...
        Every citing task is finished but none did the work (only PM tasks
        are DONE, or every other task is WONT-DO). Each task is named with
        its state, followed by the two commands that settle the item,
        runnable as printed: ``reset.sh --project P --key K`` plans it
        again and ``close.sh --project P --key K --state wont-do`` drops
        it. P is the name of TASKS_ROOT's parent folder, K is REQ_PATH's
        file name less ``.md``, and the scripts are this tree's own.
        The wake keeps the item running, as for any ``skip:`` line.

The folders read are those directly under TASKS_ROOT (``queues`` and
dot-names excluded) that hold both a README.md and a status.md, in byte
order of their names.
A task's state is the first word of its ``## State`` value
(:func:`pgai_agent_kanban.lib.md_sections.section_value`: HTML comments
dropped, a bold wrapper unwrapped), upper-cased, or UNKNOWN when status.md
cannot be read or carries no value. Bytes that are not valid UTF-8 read as
U+FFFD, as ``read_md_field`` reads them. A README that cannot be read is
not a citing task. A missing TASKS_ROOT reads as no tasks. A wrong argument
list prints the usage on stderr and exits 2; ``--help`` prints this text
and exits 0.

Public API:
    citing_paths(inputs_body) -> list[str]
    cites(inputs_body, req_path) -> bool
    sibling_census(tasks_root, req_path) -> str
    main(argv=None) -> int
"""

from __future__ import annotations

import os
import pathlib
import re
import shlex
import sys

# Run by file path (``python3 .../intake_census.py``) or loaded from a file
# outside its package, this module has no parent package and the interpreter
# puts only its own directory on sys.path, so the package import below would
# not resolve. Put this file's own package root -- the directory holding the
# pgai_agent_kanban/ this file sits in -- at the front of sys.path so the
# import resolves from the same tree, never another. Imported as a package
# member, sys.path is left untouched.
if not __package__:
    _OWN_PACKAGE_ROOT = str(pathlib.Path(__file__).resolve().parents[2])
    if _OWN_PACKAGE_ROOT not in sys.path:
        sys.path.insert(0, _OWN_PACKAGE_ROOT)

from pgai_agent_kanban.lib.md_sections import read_section, section_value  # noqa: E402

__all__ = ["citing_paths", "cites", "sibling_census", "main"]

_TERMINAL = ("DONE", "WONT-DO")
# A citing task in this role plans the work; it never does it.
_PLANNER_ROLE = "PM"
# The operator verbs the no-work skip line names: this tree's own scripts/.
_SCRIPTS_DIR = pathlib.Path(__file__).resolve().parents[2] / "scripts"
# Characters a path word in ## Inputs may be wrapped in or followed by.
_WRAPPING = "`'\"()[]<>{}"
_TRAILING = ".,;:"
# From each "/" that starts a word (after any wrapping), the shortest stretch
# of the same line to a ".md" that ends a word (before any wrapping or
# trailing punctuation). A lookahead, so a stretch from an earlier "/" that
# runs through a later one does not hide the later one's own stretch.
_SPACED_PATH_RE = re.compile(
    rf"(?<!\S)(?=[{re.escape(_WRAPPING)}]*(/[^\n]*?\.md)[{re.escape(_WRAPPING + _TRAILING)}]*(?!\S))"
)
_USAGE = "usage: python3 -m pgai_agent_kanban.lib.intake_census sibling-census TASKS_ROOT REQ_PATH"


def _resolved(path: str) -> str:
    """*path* resolved the one way both sides of a comparison are."""
    return os.path.realpath(path)


def citing_paths(inputs_body: str) -> list[str]:
    """The absolute ``.md`` paths named in a ``## Inputs`` body, words first, each once.

    Each whitespace-separated word is stripped of a leading list dash,
    surrounding quotes, backticks and brackets, and trailing punctuation;
    the words left that start with ``/`` and end with ``.md`` are returned
    as written. A path may hold spaces, so each stretch of a line from a
    ``/`` that starts a word to the next ``.md`` that ends one, wrapping and
    trailing punctuation left out, is returned too: ``/my k/a.md`` from
    ``- `/my k/a.md` (the brief)``. A stretch that is no real path names
    no file, so it matches no item once resolved.
    """
    found: list[str] = []
    for word in inputs_body.split():
        word = word.strip(_WRAPPING).rstrip(_TRAILING).strip(_WRAPPING)
        if word.startswith("/") and word.endswith(".md"):
            found.append(word)
    found += (path for path in _SPACED_PATH_RE.findall(inputs_body) if path not in found)
    return found


def cites(inputs_body: str, req_path: str) -> bool:
    """True when *inputs_body* names *req_path*, as written or resolved."""
    if req_path in inputs_body:
        return True
    target = _resolved(req_path)
    return any(_resolved(path) == target for path in citing_paths(inputs_body))


def _task_state(status_file: pathlib.Path) -> str:
    """The first word of *status_file*'s State value, upper-cased, or UNKNOWN."""
    try:
        words = section_value(status_file.read_text(encoding="utf-8", errors="replace"), "State").split()
    except OSError:
        words = []
    return words[0].upper() if words else "UNKNOWN"


def _did_work(readme_text: str, state: str) -> bool:
    """True when a citing task is DONE and is not a PM task (no ``## Role`` counts as work)."""
    if state != "DONE":
        return False
    words = section_value(readme_text, "Role").split()
    return not words or words[0].upper() != _PLANNER_ROLE


def _no_work_skip(tasks_root: pathlib.Path, req_path: str, finished: list[str]) -> str:
    """The skip line for an item whose citing tasks all finished without doing its work."""
    project = shlex.quote(pathlib.Path(os.path.abspath(tasks_root)).parent.name)
    key = shlex.quote(os.path.basename(req_path).removesuffix(".md"))
    reset = f"{shlex.quote(str(_SCRIPTS_DIR / 'reset.sh'))} --project {project} --key {key}"
    close = f"{shlex.quote(str(_SCRIPTS_DIR / 'close.sh'))} --project {project} --key {key} --state wont-do"
    return (
        f"skip:{len(finished)} sibling(s), all finished, none but a PM task DONE: {', '.join(finished)}; "
        f"plan it again: {reset}; or drop it: {close}"
    )


def sibling_census(tasks_root: pathlib.Path | str, req_path: str) -> str:
    """The census line for *req_path* over the task folders in *tasks_root* (module docstring)."""
    root = pathlib.Path(tasks_root)
    try:
        folders = sorted(
            (p for p in root.iterdir() if p.name != "queues" and not p.name.startswith(".")),
            key=lambda p: os.fsencode(p.name),
        )
    except OSError:
        folders = []
    name = os.path.basename(req_path)
    total = 0
    worked = False
    finished: list[str] = []
    open_tasks: list[str] = []
    for folder in folders:
        readme, status = folder / "README.md", folder / "status.md"
        if not (readme.is_file() and status.is_file()):
            continue
        try:
            text = readme.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        # Cheap filter first: every spelling of the path ends in the same name.
        if name not in text:
            continue
        inputs = read_section(text, "Inputs", end_at_subheading=True)
        if not inputs or not cites(inputs, req_path):
            continue
        total += 1
        state = _task_state(status)
        if state not in _TERMINAL:
            open_tasks.append(f"{folder.name}:{state}")
            continue
        finished.append(f"{folder.name}:{state}")
        worked = worked or _did_work(text, state)
    if not open_tasks:
        if total and not worked:
            return _no_work_skip(root, req_path, finished)
        return f"ok:{total}"
    return f"skip:{total} sibling(s), {len(open_tasks)} non-terminal: {', '.join(open_tasks)}"


def main(argv: list[str] | None = None) -> int:
    """Command-line entry point; see the module docstring."""
    args = list(sys.argv[1:] if argv is None else argv)
    if args and args[0] in ("-h", "--help"):
        print(__doc__.strip())
        return 0
    if len(args) != 3 or args[0] != "sibling-census":
        print(_USAGE, file=sys.stderr)
        return 2
    print(sibling_census(args[1], args[2]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
