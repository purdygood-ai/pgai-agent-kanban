#!/usr/bin/env python3
"""
quarantine_notice.py -- the operator-inbox notice that keeps the pollution quarantine.

After a dispatch, the wake's pollution sweep (``wake_driver_finalize.sh``)
moves untracked files that appeared in a project's dev tree into
``<temp root>/pollution/<task>/``. The temp purge would remove that folder by
age, so every move is announced first:

``notify``
    Called by the sweep after each move. The first move for a project writes
    one operator-inbox entry to that project naming the folder, and records
    it in a notice file in the folder, ``pollution/.notice-<project>``. While
    that entry is open, later moves write nothing more. Once the operator
    closes it, the next move writes a new entry.
``open_notice``
    Called by the temp purge planner (``temp_plan``). The ``pollution``
    folder is kept at any age while one of its notice files names an entry
    that is still open, or names none because the inbox write failed (the
    next move tries again). The entry is looked up under the kanban root the
    notice records and, when it is not open there, under the kanban root of
    the running cleanup, so a notice still holds after the install was moved
    to another folder. A notice whose project directory exists under neither
    root, or whose entry is closed or gone from both inboxes, holds nothing:
    the folder then follows its age rule. Only an entry whose Source is
    ``pollution-quarantine`` counts, because entry numbers restart in every
    project of every install.

The notice file
---------------
Three ``key=value`` lines (read liberally: blank lines, spaces around ``=``
and unknown keys are ignored)::

    project=<project name>
    kanban_root=<kanban root the inbox lives under>
    entry=<INBOX-NNNN, empty until the entry is written>

It is written before the inbox entry, so a move whose entry could not be
written still keeps the folder.

Usage
-----
    python3 -m pgai_agent_kanban.cleanup.quarantine_notice notify --dir POLLUTION_DIR \\
        --project NAME --task TASK_ID --dev-tree PATH [--kanban-root ROOT]
    python3 -m pgai_agent_kanban.cleanup.quarantine_notice check --dir POLLUTION_DIR

``notify`` prints one line: what it did. ``check`` prints why the folder is
kept, or ``-`` when no notice holds it. The module also runs by file path
(``python3 team/pgai_agent_kanban/cleanup/quarantine_notice.py --help``).

Exit codes: 0 -- done (a failed inbox write is narrated, never an error);
2 -- bad arguments.

Public API:
    NOTICE_PREFIX, INBOX_SOURCE
    notice_path(pollution_dir, project) -> pathlib.Path
    read_notice(path) -> dict[str, str]
    notify(pollution_dir, project, task_id, dev_tree, *, kanban_root=None) -> str
    open_notice(pollution_dir) -> str
    main(argv=None) -> int
"""

from __future__ import annotations

import argparse
import os
import pathlib
import shlex
import sys

# Run by file path (``python3 .../quarantine_notice.py``) or loaded from a
# file outside its package, this module has no parent package and the
# interpreter puts only its own directory on sys.path, so the package imports
# below would not resolve. Put this file's own package root -- the directory
# holding the pgai_agent_kanban/ this file sits in -- at the front of sys.path
# so the imports resolve from the same tree, never another. Imported as a
# package member, sys.path is left untouched.
if not __package__:
    _OWN_PACKAGE_ROOT = str(pathlib.Path(__file__).resolve().parents[2])
    if _OWN_PACKAGE_ROOT not in sys.path:
        sys.path.insert(0, _OWN_PACKAGE_ROOT)

from pgai_agent_kanban.lib import ini  # noqa: E402
from pgai_agent_kanban.lib.atomic_write import atomic_write  # noqa: E402

__all__ = [
    "INBOX_SOURCE",
    "NOTICE_PREFIX",
    "main",
    "notice_path",
    "notify",
    "open_notice",
    "read_notice",
]

#: A notice file's name is this prefix followed by the project name.
NOTICE_PREFIX = ".notice-"
#: The Source of every entry this module writes.
INBOX_SOURCE = "pollution-quarantine"

_KEYS = ("project", "kanban_root", "entry")


def notice_path(pollution_dir: str | os.PathLike[str], project: str) -> pathlib.Path:
    """The notice file of *project* in *pollution_dir*."""
    return pathlib.Path(pollution_dir) / f"{NOTICE_PREFIX}{project}"


def read_notice(path: str | os.PathLike[str]) -> dict[str, str]:
    """The ``project``, ``kanban_root`` and ``entry`` a notice file records (``""`` for a missing key).

    Raises:
        OSError: the file cannot be read.
    """
    values = dict.fromkeys(_KEYS, "")
    for line in pathlib.Path(path).read_text(encoding="utf-8", errors="replace").splitlines():
        key, sep, value = line.partition("=")
        key = key.strip().lower().replace("-", "_")
        if sep and key in values:
            values[key] = value.strip()
    return values


def _write_notice(path: pathlib.Path, project: str, kanban_root: pathlib.Path, entry: str) -> None:
    atomic_write(path, f"project={project}\nkanban_root={kanban_root}\nentry={entry}\n", prefix=".notice_tmp_")


def _entry_state(kanban_root: pathlib.Path, project: str, entry_id: str) -> str:
    """``open``, ``closed`` (closed, removed, or no project directory) or ``unreadable``.

    Only an open entry of this module's :data:`INBOX_SOURCE` is ``open``: an
    open entry with the same number about something else is another entry.
    """
    from pgai_agent_kanban.ops.context import OpsContext
    from pgai_agent_kanban.overwatch import inbox

    if not (kanban_root / "projects" / project).is_dir():
        return "closed"
    try:
        entries = inbox.list_open(OpsContext(kanban_root=kanban_root), project)
    except (inbox.InboxError, OSError):
        return "unreadable"
    ours = (entry for entry in entries if entry.source.strip() == INBOX_SOURCE)
    return "open" if any(entry.entry_id == entry_id for entry in ours) else "closed"


def _running_root() -> pathlib.Path | None:
    """The kanban root of the running process, or None when the environment names none."""
    from pgai_agent_kanban.ops.context import OpsContext

    try:
        return OpsContext.from_env().kanban_root
    except RuntimeError:
        return None


def _texts(project: str, pollution_dir: pathlib.Path, dev_tree: str, task_id: str, root: pathlib.Path) -> dict:
    inbox_sh = shlex.quote(str(root / "scripts" / "inbox.sh"))
    return {
        "question": (
            f"The wake moved files that appeared in project {project}'s dev tree during a dispatch into "
            f"{pollution_dir}. Do you need any of them back? The temp purge keeps that folder while this "
            f"entry is open."
        ),
        "meanwhile": (
            f"Task {task_id} left untracked files in the dev tree {dev_tree or '(unknown)'}; they were moved "
            f"to {pollution_dir / task_id}, one folder per task, and the chain carried on. Later moves for "
            f"this project go to the same folder and write no further entry while this one is open."
        ),
        "how_to_answer": (
            f"List what was moved: ls -laR {shlex.quote(str(pollution_dir))}. Move back any file you need "
            f"with mv. Then close this entry: {inbox_sh} --project {project} close --id followed by this "
            f"entry's INBOX ID; the temp purge then removes the folder by its age rule."
        ),
    }


def notify(
    pollution_dir: str | os.PathLike[str],
    project: str,
    task_id: str,
    dev_tree: str = "",
    *,
    kanban_root: str | os.PathLike[str] | None = None,
) -> str:
    """Announce a quarantine move for *project*; return one line saying what was done.

    Writes one inbox entry when the project's notice names no open entry,
    and records it in the notice file; otherwise writes nothing. A failed
    inbox write leaves the notice with no entry (the folder is still kept)
    and is narrated in the returned line.
    """
    from pgai_agent_kanban.ops.context import OpsContext
    from pgai_agent_kanban.overwatch import inbox

    if not ini.is_project_name(project):
        return f"WARNING: quarantine notice: {project!r} is not a project name; no inbox entry written"
    folder = pathlib.Path(pollution_dir)
    ctx = OpsContext(kanban_root=kanban_root) if kanban_root else OpsContext.from_env()
    root = ctx.kanban_root
    path = notice_path(folder, project)
    if path.is_file():
        try:
            recorded = read_notice(path)
        except OSError:
            recorded = dict.fromkeys(_KEYS, "")
        if recorded["entry"] and _entry_state(root, project, recorded["entry"]) != "closed":
            return (
                f"quarantine notice: inbox entry {recorded['entry']} for project {project} is still open; none written"
            )
    try:
        folder.mkdir(parents=True, exist_ok=True)
        _write_notice(path, project, root, "")
    except OSError as exc:
        return f"WARNING: quarantine notice: cannot write {path} ({exc}); no inbox entry written"
    try:
        entry = inbox.write_entry(
            ctx, project, source=INBOX_SOURCE, once=True, **_texts(project, folder, dev_tree, task_id, root)
        )
    except (inbox.InboxError, OSError) as exc:
        return (
            f"WARNING: quarantine notice: the inbox entry for project {project} was not written ({exc}); "
            f"the temp purge keeps {folder} and the next move tries again"
        )
    try:
        _write_notice(path, project, root, entry.entry_id)
    except OSError as exc:
        return f"WARNING: quarantine notice: inbox entry {entry.entry_id} written but {path} not updated ({exc})"
    return f"quarantine notice: inbox entry {entry.entry_id} written to project {project} naming {folder}"


def open_notice(pollution_dir: str | os.PathLike[str]) -> str:
    """Why the purge keeps *pollution_dir*: a description of a notice that holds it, or ``""``."""
    folder = pathlib.Path(pollution_dir)
    try:
        names = sorted(child.name for child in folder.iterdir() if child.name.startswith(NOTICE_PREFIX))
    except OSError:
        return ""
    running = _running_root() if names else None
    for name in names:
        try:
            recorded = read_notice(folder / name)
        except OSError:
            return f"its notice {name} cannot be read"
        project = recorded["project"] or name[len(NOTICE_PREFIX) :]
        if not recorded["entry"]:
            return f"the operator-inbox entry for project {project} is not written yet"
        if not ini.is_project_name(project) or not recorded["kanban_root"]:
            continue
        recorded_root = pathlib.Path(recorded["kanban_root"])
        state = _entry_state(recorded_root, project, recorded["entry"])
        # The install may have moved since the notice was written: ask its root as it is now.
        if state == "closed" and running is not None and running != recorded_root.resolve():
            state = _entry_state(running, project, recorded["entry"])
        if state == "open":
            return f"operator-inbox entry {recorded['entry']} of project {project} is open"
        if state == "unreadable":
            return f"the inbox of project {project} cannot be read to see whether {recorded['entry']} is open"
    return ""


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="python3 -m pgai_agent_kanban.cleanup.quarantine_notice",
        description=(
            "The operator-inbox notice of the pollution quarantine: notify writes one entry per project "
            "while none is open; check says whether a notice keeps the folder from the temp purge."
        ),
    )
    sub = parser.add_subparsers(dest="command", required=True)
    notify_cmd = sub.add_parser("notify", help="Announce a quarantine move; write the project's entry if none is open.")
    notify_cmd.add_argument("--dir", required=True, help="The pollution folder (<temp root>/pollution).")
    notify_cmd.add_argument("--project", required=True, help="The project whose dev tree the files came from.")
    notify_cmd.add_argument("--task", required=True, help="The task whose dispatch left the files.")
    notify_cmd.add_argument("--dev-tree", default="", help="The dev tree the files were moved out of.")
    notify_cmd.add_argument("--kanban-root", default="", help="The kanban root (default: from the environment).")
    check_cmd = sub.add_parser("check", help="Print why a notice keeps the folder, or '-'.")
    check_cmd.add_argument("--dir", required=True, help="The pollution folder (<temp root>/pollution).")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    """Entry point for CLI invocation."""
    args = _parse_args(argv)
    if args.command == "notify":
        print(notify(args.dir, args.project, args.task, args.dev_tree, kanban_root=args.kanban_root or None))
    else:
        print(open_notice(args.dir) or "-")
    return 0


if __name__ == "__main__":
    sys.exit(main())
