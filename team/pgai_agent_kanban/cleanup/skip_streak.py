#!/usr/bin/env python3
"""
skip_streak.py -- count the temp purge's skipped install-wide sweeps in a row.

The temp purge (``temp_purge_sweep``, ``team/scripts/lib/temp_purge.sh``)
sweeps the install-wide entries of the temp root only when no lock under
``<kanban root>/locks/`` is held at that instant. On a busy install that can
skip run after run. Every cleanup run that reaches the sweep -- ``cleanup.sh``
(Step 6 and ``--temp-only``) and ``cleanup_logs.sh``, which runs
``cleanup.sh --temp-only`` -- reports its install-wide outcome here:

``skipped --lock PATH``
    The sweep was skipped because *PATH* was held. The streak grows by one.
    At :data:`STREAK_THRESHOLD` (7) skips in a row one operator inbox entry
    is written, to the project whose lock was held last; it is not written
    again while the streak lasts. Nothing waits on the entry.
``swept``
    The install-wide entries were swept. The streak, if any, ends: its
    record is removed, so seven further skips write one new entry.

Only scheduled cleanup runs report a skip. While the record exists, the end
of each wake retries the sweep when no lock is held
(``temp_purge_retry_after_wake``); a retry that sweeps reports ``swept``, and
one skipped again reports nothing, so it neither grows the streak nor writes
a second entry.

The streak record
-----------------
``<kanban root>/logs/temp-purge-install-skip.streak``, one JSON object:
``count``, ``since`` (the first skip's UTC time), ``project`` (the last
project a held lock resolved to), ``lock`` and ``op`` (the last held lock and
the op its holder recorded) and ``entry`` (the inbox entry written for this
streak, ``""`` until one is). It lives outside the temp root, so the purge
never removes it. A record that cannot be read as one is narrated and the
streak starts again from it.

Every read and write of the record happens while holding
``<kanban root>/locks/temp-purge-skip-streak.lock`` (provenance
``holder=cleanup op=temp-purge-skip-streak task=none``), waited for up to
:data:`LOCK_WAIT_SECONDS`, so two cleanup runs finishing together count 2.
A run that cannot take it in that time leaves the streak as it was.

Which project the entry goes to
-------------------------------
The held lock of each skip is resolved to a registered project
(``projects.cfg``, priority order), first match wins:

1. a lock :func:`pgai_agent_kanban.ops.locks.project_lock_files` lists for
   the project -- its chain lock ``repo-wake-<repo id>.lock``, its
   ``overwatch-<project>.lock`` and its ``wake-batch-<agent>-<project>.lock``;
2. a lock whose provenance ``task=`` names a task folder in the project's
   tasks directory;
3. a lock whose provenance ``op=`` holds the project's name as one of its
   ``:``-separated parts (``wake-chain:<project>``).

A lock none of these resolves (a kanban-wide lock with no project in its
name or record) leaves the project an earlier skip of the streak resolved;
with none, the entry goes to the first registered project. With no
registered project the entry is not written, and the run says so.

The entry's source is ``temp-purge``; its question names the streak's
length and first skip, so a new streak never matches an older open entry.

Every outcome is advisory: a failed inbox write, a busy lock or an
unwritable record is narrated on stdout and never changes the cleanup run's
exit status or its sweep. A failed inbox write leaves the entry unwritten,
so the next skip tries again (``once``: an identical open entry is reused).

Usage
-----
    python3 -m pgai_agent_kanban.cleanup.skip_streak --kanban-root ROOT skipped --lock PATH
    python3 -m pgai_agent_kanban.cleanup.skip_streak --kanban-root ROOT swept

The module also runs by file path
(``python3 team/pgai_agent_kanban/cleanup/skip_streak.py --help``).

Exit codes: 0 -- the outcome was recorded, or why not was narrated; 2 -- bad
arguments.

Public API:
    STREAK_THRESHOLD, INBOX_SOURCE, LOCK_WAIT_SECONDS
    streak_path(kanban_root) -> pathlib.Path
    streak_lock_path(kanban_root) -> pathlib.Path
    lock_project(kanban_root, lock, projects) -> str
    record_skipped(kanban_root, lock, *, now=None) -> list[str]
    record_swept(kanban_root) -> list[str]
    main(argv=None) -> int
"""

import argparse
import datetime
import json
import os
import pathlib
import shlex
import sys
import time
from typing import Self

# Run by file path (``python3 .../skip_streak.py``) or loaded from a file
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

from pgai_agent_kanban.lib.atomic_write import atomic_write  # noqa: E402
from pgai_agent_kanban.lib.timeutil import format_iso  # noqa: E402
from pgai_agent_kanban.ops.context import OpsContext  # noqa: E402
from pgai_agent_kanban.ops.errors import OpsError  # noqa: E402
from pgai_agent_kanban.ops.locks import (  # noqa: E402
    LockContended,
    acquire_lock,
    lock_field,
    project_lock_files,
    read_provenance,
)
from pgai_agent_kanban.ops.projects import registered_project_names  # noqa: E402
from pgai_agent_kanban.overwatch import inbox  # noqa: E402

__all__ = [
    "INBOX_SOURCE",
    "LOCK_WAIT_SECONDS",
    "STREAK_THRESHOLD",
    "lock_project",
    "main",
    "record_skipped",
    "record_swept",
    "streak_lock_path",
    "streak_path",
]

#: Skipped install-wide sweeps in a row that write the one inbox entry.
STREAK_THRESHOLD = 7
#: The inbox entry's source.
INBOX_SOURCE = "temp-purge"
#: How long a run waits for another run's streak update to finish.
LOCK_WAIT_SECONDS = 15.0
_LOCK_POLL_SECONDS = 0.05
_LOCK_HOLDER = "cleanup"
_LOCK_OP = "temp-purge-skip-streak"
_ATOMIC_PREFIX = ".temp-purge-install-skip.streak."


def streak_path(kanban_root: os.PathLike | str) -> pathlib.Path:
    """``<kanban_root>/logs/temp-purge-install-skip.streak``, the streak record (it need not exist)."""
    return pathlib.Path(kanban_root) / "logs" / "temp-purge-install-skip.streak"


def streak_lock_path(kanban_root: os.PathLike | str) -> pathlib.Path:
    """``<kanban_root>/locks/temp-purge-skip-streak.lock``, held while the record is read and written."""
    return pathlib.Path(kanban_root) / "locks" / "temp-purge-skip-streak.lock"


# ---------------------------------------------------------------------------
# Which project a held lock belongs to
# ---------------------------------------------------------------------------


def lock_project(kanban_root: os.PathLike | str, lock: os.PathLike | str, projects: list[str]) -> str:
    """The registered project *lock* belongs to, or ``""`` when none is named.

    *projects* is the registry in priority order; the first match wins, by
    lock name (:func:`project_lock_files`), then the provenance ``task=``
    (a task folder in that project's tasks directory), then the provenance
    ``op=`` (one ``:``-separated part equal to the project's name).
    """
    root = pathlib.Path(kanban_root)
    lock_text = os.path.normpath(str(lock))
    locks_dir = str(root / "locks")
    for project in projects:
        if lock_text in (os.path.normpath(path) for path in project_lock_files(locks_dir, project)):
            return project
    record = read_provenance(lock_text)
    task = lock_field(record, "task").strip()
    if task and task != "none" and "/" not in task and not task.startswith("."):
        ctx = OpsContext(kanban_root=root)
        for project in projects:
            if (ctx.tasks_dir(project) / task).is_dir():
                return project
    op_parts = [part.strip() for part in lock_field(record, "op").split(":")]
    for project in projects:
        if project in op_parts:
            return project
    return ""


# ---------------------------------------------------------------------------
# The streak record
# ---------------------------------------------------------------------------


def _read_streak(path: pathlib.Path, notes: list[str]) -> dict:
    """The record at *path*, or an empty streak when there is none or it cannot be read."""
    empty = {"count": 0, "since": "", "project": "", "lock": "", "op": "", "entry": ""}
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return empty
    except OSError as exc:
        notes.append(f"WARNING: could not read the install-wide skip streak {path} ({exc}); counting from 0")
        return empty
    try:
        data = json.loads(text)
        count = int(data.get("count", 0))
    except (ValueError, TypeError, AttributeError):
        notes.append(f"WARNING: the install-wide skip streak {path} is not a streak record; counting from 0")
        return empty
    streak = dict(empty)
    for key in ("since", "project", "lock", "op", "entry"):
        value = data.get(key, "")
        streak[key] = value if isinstance(value, str) else ""
    streak["count"] = max(count, 0)
    return streak


def _write_streak(path: pathlib.Path, streak: dict, notes: list[str]) -> None:
    """Write *streak* to *path* atomically, narrating a failure."""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write(path, json.dumps(streak, indent=2, sort_keys=True) + "\n", prefix=_ATOMIC_PREFIX)
    except OSError as exc:
        notes.append(
            f"WARNING: could not record the install-wide skip streak in {path} ({exc}); "
            f"ls -ld {shlex.quote(str(path.parent))}"
        )


class _StreakLock:
    """The streak's advisory lock, waited for up to :data:`LOCK_WAIT_SECONDS`.

    ``held`` is False when it could not be taken; the reason is in ``notes``.
    """

    def __init__(self, kanban_root: pathlib.Path, notes: list[str]) -> None:
        self._path = streak_lock_path(kanban_root)
        self._notes = notes
        self._held = None

    @property
    def held(self) -> bool:
        return self._held is not None

    def __enter__(self) -> Self:
        deadline = time.monotonic() + LOCK_WAIT_SECONDS
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            self._notes.append(f"WARNING: cannot create {self._path.parent} ({exc}); the skip streak is left as it was")
            return self
        while True:
            try:
                self._held = acquire_lock(self._path, holder=_LOCK_HOLDER, pid=os.getpid(), op=_LOCK_OP, task="none")
                return self
            except LockContended as busy:
                if time.monotonic() >= deadline:
                    self._notes.append(
                        f"WARNING: could not take {self._path} within {LOCK_WAIT_SECONDS:g}s "
                        f"(holder: {busy.describe()}); the install-wide skip streak is left as it was"
                    )
                    return self
                time.sleep(_LOCK_POLL_SECONDS)
            except OpsError as exc:
                self._notes.append(f"WARNING: cannot take {self._path} ({exc}); the skip streak is left as it was")
                return self

    def __exit__(self, *exc_info: object) -> None:
        if self._held is not None:
            self._held.release()
            self._held = None


# ---------------------------------------------------------------------------
# The inbox entry
# ---------------------------------------------------------------------------


def _write_inbox_entry(root: pathlib.Path, project: str, streak: dict, notes: list[str]) -> str:
    """Write the streak's one inbox entry to *project*; return its ID, or ``""`` when it was not written."""
    locks_dir = root / "locks"
    question = (
        f"The temp purge has skipped the install-wide entries of the temp root on {streak['count']} cleanup "
        f"runs in a row since {streak['since']}, because a lock under {locks_dir} was held each time "
        f"(last: {streak['lock']}, op={streak['op'] or 'unknown'}). Is something holding that lock longer "
        f"than it should?"
    )
    meanwhile = (
        "Each run swept every project subtree whose chain lock was free, left the install-wide entries for "
        "later and carried on. While this streak lasts, every wake that ends with no lock held retries the "
        "sweep by itself, and the daily log cleanup retries it each day. Nothing waits on this entry."
    )
    how_to_answer = (
        f"Nothing needs running by hand: the first wake that ends with no lock held sweeps the install-wide "
        f"entries and ends the streak. If the streak keeps growing, a lock is held whenever a wake ends; list "
        f"the locks and who holds them: {shlex.quote(str(root / 'scripts' / 'release-locks.sh'))}. Once the "
        f"streak has ended, close this entry: "
        f"{shlex.quote(str(root / 'scripts' / 'inbox.sh'))} --project {project} close --id followed by "
        f"this entry's INBOX ID."
    )
    try:
        entry = inbox.write_entry(
            OpsContext(kanban_root=root),
            project,
            source=INBOX_SOURCE,
            question=question,
            meanwhile=meanwhile,
            how_to_answer=how_to_answer,
            once=True,
        )
    except (inbox.InboxError, OSError) as exc:
        notes.append(
            f"WARNING: {streak['count']} skipped install-wide sweeps in a row, and the operator inbox entry "
            f"for project {project} was not written: {exc}. The next skipped sweep tries again."
        )
        return ""
    notes.append(
        f"{streak['count']} skipped install-wide sweeps in a row: operator inbox entry {entry.entry_id} "
        f"written to project {project} (source {INBOX_SOURCE})"
    )
    return entry.entry_id


# ---------------------------------------------------------------------------
# The two outcomes
# ---------------------------------------------------------------------------


def record_skipped(
    kanban_root: os.PathLike | str, lock: os.PathLike | str, *, now: datetime.datetime | None = None
) -> list[str]:
    """Count one skipped install-wide sweep, blocked by *lock*; return the narration lines.

    The streak's :data:`STREAK_THRESHOLD`-th skip writes the inbox entry
    (and a later skip retries one that failed); every other skip writes
    none.
    """
    root = pathlib.Path(kanban_root)
    notes: list[str] = []
    with _StreakLock(root, notes) as held:
        if not held.held:
            return notes
        path = streak_path(root)
        streak = _read_streak(path, notes)
        try:
            projects = registered_project_names(root)
        except (OSError, OpsError, ValueError) as exc:
            notes.append(f"WARNING: could not read the project registry ({exc}); the lock names no project")
            projects = []
        lock_text = str(lock)
        streak["count"] += 1
        if not streak["since"]:
            streak["since"] = format_iso(now or datetime.datetime.now(datetime.UTC))
        streak["lock"] = lock_text
        streak["op"] = lock_field(read_provenance(lock_text), "op").strip()
        owner = lock_project(root, lock_text, projects)
        if owner:
            streak["project"] = owner
        elif streak["project"] not in projects:
            streak["project"] = ""
        if streak["count"] >= STREAK_THRESHOLD and not streak["entry"]:
            target = streak["project"] or (projects[0] if projects else "")
            if target:
                streak["entry"] = _write_inbox_entry(root, target, streak, notes)
            else:
                notes.append(
                    f"WARNING: {streak['count']} skipped install-wide sweeps in a row, and no project is "
                    f"registered in {root / 'projects.cfg'} to write the operator inbox entry to"
                )
        elif streak["entry"]:
            notes.append(
                f"install-wide skip streak: {streak['count']} in a row since {streak['since']}; operator inbox "
                f"entry {streak['entry']} was written for this streak"
            )
        else:
            notes.append(
                f"install-wide skip streak: {streak['count']} in a row since {streak['since']}; the operator "
                f"inbox hears of it at {STREAK_THRESHOLD}"
            )
        _write_streak(path, streak, notes)
    return notes


def record_swept(kanban_root: os.PathLike | str) -> list[str]:
    """End the skip streak, if any: the install-wide entries were swept. Return the narration lines."""
    root = pathlib.Path(kanban_root)
    path = streak_path(root)
    notes: list[str] = []
    if not path.exists():
        return notes
    with _StreakLock(root, notes) as held:
        if not held.held:
            return notes
        streak = _read_streak(path, notes)
        try:
            path.unlink()
        except FileNotFoundError:
            return notes
        except OSError as exc:
            notes.append(f"WARNING: could not end the install-wide skip streak: cannot remove {path} ({exc})")
            return notes
        if streak["count"]:
            notes.append(f"install-wide entries swept: the skip streak of {streak['count']} since {streak['since']} ends")
    return notes


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="python3 -m pgai_agent_kanban.cleanup.skip_streak",
        description=(
            "Record one cleanup run's install-wide temp sweep outcome. Seven skipped sweeps in a row write one "
            "operator inbox entry, to the project whose lock was held last; a swept run ends the streak."
        ),
        epilog=(
            "The streak is kept in <kanban root>/logs/temp-purge-install-skip.streak. Every outcome is advisory: "
            "a failed inbox write is narrated and the exit status stays 0. Exit 2 on bad arguments."
        ),
    )
    parser.add_argument("--kanban-root", required=True, metavar="DIR", help="The kanban root (required).")
    verbs = parser.add_subparsers(dest="outcome", required=True, metavar="{skipped,swept}")
    skipped = verbs.add_parser("skipped", help="The install-wide sweep was skipped because --lock was held.")
    skipped.add_argument("--lock", required=True, metavar="PATH", help="The held lock that stopped the sweep.")
    verbs.add_parser("swept", help="The install-wide entries were swept; the streak ends.")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    """Entry point for CLI invocation: print each narration line on stdout, exit 0."""
    args = _parse_args(argv)
    if args.outcome == "skipped":
        notes = record_skipped(args.kanban_root, args.lock)
    else:
        notes = record_swept(args.kanban_root)
    for note in notes:
        print(note)
    return 0


if __name__ == "__main__":
    sys.exit(main())
