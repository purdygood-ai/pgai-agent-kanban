#!/usr/bin/env python3
"""
unregistered.py -- remove the bookkeeping of projects projects.cfg no longer registers.

A project removed from ``projects.cfg`` without ``remove-project.sh --force``
leaves records under ``<kanban root>/locks/`` and a subtree in the temp
tree that nothing else ever reads or removes. ``cleanup.sh`` runs this module
on every full run; it removes exactly these, for a project name that is not
registered:

* ``locks/wake-batch-<agent>-<p>.record`` and ``.lock`` -- the project is
  read from the ``op`` of the record or its lock
  (``ops.locks._wake_batch_lock_project``), never from the file name alone;
  the record goes unless the batch it names is still running.
* ``locks/lock-starvation/<p>/``.
* ``locks/overwatch-<p>.lock`` and ``locks/overwatch-runaway-<p>.lock``; an
  ``overwatch-runaway-<x>.lock`` is also the overwatch lock of a project
  ``runaway-<x>``, and is kept when either reading names a registered
  project.
* ``locks/operator-inbox-<p>.lock`` and ``projects/<p>/locks/operator-inbox-<p>.lock``
  -- the only file removed inside a project folder.
* ``locks/task-liveness/<task>.record`` whose task folder is in
  ``projects/<p>/tasks/`` and in no registered project (a record whose task
  folder is nowhere is ``cleanup.sh`` Step 2b's); it goes only when its
  agent is provably dead.
* ``locks/wake-idle-<agent>-<p>.stamp`` and ``locks/wake-halt-<agent>-<p>.stamp``
  (an agent name holds no ``-``).
* ``locks/repo-wake-<id>.lock`` when no registered project's name sanitises
  to ``<id>`` (``ops.locks._repo_id``).
* ``<temp root>/projects/<p>/``, only when its owner marker
  (:data:`~pgai_agent_kanban.lib.temp_root.PROJECT_OWNER_MARKER`, written
  by ``pgai_project_temp_dir``) names this install -- its install id, where
  it is now or moved since, or, for a marker written before markers held an
  id, its kanban root -- nothing in it was modified within the last day and
  no process runs inside it. Several installs may share one temp root: a
  subtree whose marker names another install is that install's and is
  kept with one line naming it; a subtree with no marker (made
  before markers were written) or one that cannot be read is kept with one
  line giving the command that removes it by hand.

A lock file goes only when a non-blocking exclusive flock on it is granted;
the flock is held across the unlink, so a lock another process holds is kept
and named with its holder. Under ``--dry-run`` the same probe runs (released
at once) and nothing is removed. Names that are not project names, every
record that names no project (``wake-batch-<agent>.record``, the install-wide
locks) and everything of a registered project are never touched. When
projects.cfg cannot be read, or registers no project, nothing is removed:
without a registry every project would look unregistered.

``remove-project.sh --force`` removes the temp subtree, wake-batch,
lock-starvation and task-liveness leftovers of the one project it removes
(``ops.projects._project_leftovers``); this sweep catches what a removal
without ``--force``, or a project taken out of projects.cfg by hand, left
behind.

Output: one line per item removed (``[DRY-RUN] would remove`` under
``--dry-run``) or kept, with the item's kind, its project and, for a kept
item, why; then one summary line. A removal that fails is a WARNING line and
the sweep carries on.

Usage
-----
    python3 -m pgai_agent_kanban.cleanup.unregistered --kanban-root ROOT [--dry-run]

The module also runs by file path
(``python3 team/pgai_agent_kanban/cleanup/unregistered.py --help``). The
temp root is resolved as every other reader resolves it
(:func:`pgai_agent_kanban.lib.temp_root.resolve_temp_root`,
``PGAI_AGENT_KANBAN_TEMP_DIR`` first).

Exit codes: 0 -- done (including nothing to do, and a registry that could
not be used); 1 -- at least one removal failed; 2 -- bad arguments.

Public API:
    TEMP_IDLE_SECONDS
    Item, SweepResult
    plan(kanban_root, registered, temp_root, *, now=None) -> list[Item]
    sweep(kanban_root, *, dry_run=False, now=None) -> SweepResult
    main(argv=None) -> int
"""

import argparse
import dataclasses
import os
import pathlib
import shlex
import shutil
import sys
import time
from collections.abc import Callable, Iterable

# Run by file path (``python3 .../unregistered.py``) or loaded from a file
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

from pgai_agent_kanban.cleanup.temp_plan import newest_mtime  # noqa: E402
from pgai_agent_kanban.container.lifecycle import task_liveness_dir  # noqa: E402
from pgai_agent_kanban.lib import ini  # noqa: E402
from pgai_agent_kanban.lib.process_reap import find_by_cwd, protected_by_cwd  # noqa: E402
from pgai_agent_kanban.lib.stdio import write_stdout  # noqa: E402
from pgai_agent_kanban.lib.temp_root import (  # noqa: E402
    OWNER_MOVED,
    OWNER_OWN,
    PROJECT_OWNER_MARKER,
    marker_verdict,
    owner_identity,
    read_owner_marker,
    resolve_temp_root,
)
from pgai_agent_kanban.ops.context import OpsContext  # noqa: E402
from pgai_agent_kanban.ops.locks import (  # noqa: E402
    _REPO_LOCK_PREFIX,
    _WAKE_BATCH_LOCK_PREFIX,
    _fd_names_path,
    _repo_id,
    _take_flock,
    _wake_batch_lock_project,
    describe_provenance,
    pid_liveness_verdict,
    read_provenance,
)
from pgai_agent_kanban.ops.projects import _LOCK_STARVATION_RELATIVE  # noqa: E402
from pgai_agent_kanban.overwatch.inbox import _LOCK_HOLDER as _INBOX_LOCK_HOLDER  # noqa: E402
from pgai_agent_kanban.overwatch.inbox import inbox_lock_path  # noqa: E402
from pgai_agent_kanban.overwatch.runaway import _LOCK_HOLDER as _RUNAWAY_LOCK_HOLDER  # noqa: E402

__all__ = ["TEMP_IDLE_SECONDS", "Item", "SweepResult", "main", "plan", "sweep"]

#: A project's temp subtree goes only when nothing in it changed for this long (one day).
TEMP_IDLE_SECONDS = 86400

_PREFIX = "unregistered:"
_LOCK_SUFFIX = ".lock"
_STAMP_SUFFIX = ".stamp"
_RECORD_SUFFIX = ".record"
#: ``overwatch_acquire_firing_lock`` (overwatch_lib.sh): ``locks/overwatch-<project>.lock``.
_OVERWATCH_LOCK_PREFIX = "overwatch-"
#: wake_batch_precheck.sh: ``locks/wake-idle-<agent>-<project>.stamp`` and ``wake-halt-...``.
_WAKE_STAMP_PREFIXES = {"wake-idle-": "wake-idle stamp", "wake-halt-": "wake-halt stamp"}

# How an item is removed.
_LOCK = "lock"  # a flock probe must be granted, held across the unlink
_RECORD = "record"  # kept while the pid it records is alive
_TASK_RECORD = "task-record"  # kept unless its agent is provably dead
_FILE = "file"  # unlinked
_TREE = "tree"  # a directory, removed with everything in it
_TEMP_TREE = "temp-tree"  # a directory that goes only when idle and no process runs in it


@dataclasses.dataclass(frozen=True)
class Item:
    """One piece of bookkeeping that names an unregistered project.

    Attributes:
        path:    The file or directory.
        kind:    What it is, as the narration names it (``"overwatch lock"``).
        project: The unregistered project it belongs to (for a repo-wake
                 lock, the lock id).
        how:     How it is removed: a lock (flock probe first), a record
                 (kept while its pid is alive), a task-liveness record
                 (kept unless its agent is provably dead), a file, a tree,
                 or a temp tree (idle for :data:`TEMP_IDLE_SECONDS` and no
                 process inside first).
        keep:    A reason it is kept, decided while planning; ``""`` when
                 it goes.
    """

    path: pathlib.Path
    kind: str
    project: str
    how: str
    keep: str = ""


@dataclasses.dataclass
class SweepResult:
    """What a sweep did: narration lines and the counts behind its summary line."""

    lines: list[str] = dataclasses.field(default_factory=list)
    removed: int = 0
    kept: int = 0
    failed: int = 0


# ---------------------------------------------------------------------------
# Planning: find every item, decide what planning alone can decide
# ---------------------------------------------------------------------------


def _entries(directory: pathlib.Path) -> list[os.DirEntry]:
    """Non-hidden entries of *directory* in name order; empty when it cannot be listed."""
    try:
        found = [e for e in os.scandir(directory) if not e.name.startswith(".")]
    except OSError:
        return []
    return sorted(found, key=lambda e: e.name)


def _regular_files(directory: pathlib.Path) -> list[os.DirEntry]:
    found = []
    for entry in _entries(directory):
        try:
            if entry.is_file(follow_symlinks=False):
                found.append(entry)
        except OSError:
            continue
    return found


def _dirs(directory: pathlib.Path) -> list[os.DirEntry]:
    found = []
    for entry in _entries(directory):
        try:
            if entry.is_dir(follow_symlinks=False):
                found.append(entry)
        except OSError:
            continue
    return found


def _unregistered(name: str, registered: frozenset[str]) -> bool:
    """True when *name* is a project name projects.cfg does not register."""
    return ini.is_project_name(name) and name not in registered


def _wake_batch_items(locks_dir: pathlib.Path, registered: frozenset[str]) -> list[Item]:
    """Each wake-batch ``.record`` and ``.lock`` whose own ``op`` names an unregistered project."""
    items = []
    for entry in _regular_files(locks_dir):
        name = entry.name
        if not name.startswith(_WAKE_BATCH_LOCK_PREFIX):
            continue
        if name.endswith(_RECORD_SUFFIX):
            stem, how, kind = name[: -len(_RECORD_SUFFIX)], _RECORD, "wake-batch record"
        elif name.endswith(_LOCK_SUFFIX):
            stem, how, kind = name[: -len(_LOCK_SUFFIX)], _LOCK, "wake-batch lock"
        else:
            continue
        project = _wake_batch_lock_project(str(locks_dir), stem)
        if project and _unregistered(project, registered):
            items.append(Item(pathlib.Path(entry.path), kind, project, how))
    return items


def _starvation_items(root: pathlib.Path, registered: frozenset[str]) -> list[Item]:
    """Each ``locks/lock-starvation/<p>/`` folder of an unregistered project."""
    return [
        Item(pathlib.Path(e.path), "lock-starvation counts", e.name, _TREE)
        for e in _dirs(root / _LOCK_STARVATION_RELATIVE)
        if _unregistered(e.name, registered)
    ]


def _overwatch_items(locks_dir: pathlib.Path, registered: frozenset[str]) -> list[Item]:
    """Each overwatch and overwatch-runaway lock no reading of whose name is registered."""
    runaway_prefix = f"{_RUNAWAY_LOCK_HOLDER}-"
    items = []
    for entry in _regular_files(locks_dir):
        name = entry.name
        if not (name.startswith(_OVERWATCH_LOCK_PREFIX) and name.endswith(_LOCK_SUFFIX)):
            continue
        # (kind, project) for every way the name can be read.
        readings = [("overwatch lock", name[len(_OVERWATCH_LOCK_PREFIX) : -len(_LOCK_SUFFIX)])]
        if name.startswith(runaway_prefix):
            readings.insert(0, ("overwatch-runaway lock", name[len(runaway_prefix) : -len(_LOCK_SUFFIX)]))
        valid = [(kind, project) for kind, project in readings if ini.is_project_name(project)]
        if valid and not any(project in registered for _, project in valid):
            kind, project = valid[0]
            items.append(Item(pathlib.Path(entry.path), kind, project, _LOCK))
    return items


def _inbox_items(ctx: OpsContext, registered: frozenset[str]) -> list[Item]:
    """The operator-inbox lock of each unregistered project, in ``locks/`` and in its own folder."""
    prefix = f"{_INBOX_LOCK_HOLDER}-"
    items = []
    for entry in _regular_files(ctx.kanban_root / "locks"):
        name = entry.name
        if name.startswith(prefix) and name.endswith(_LOCK_SUFFIX):
            project = name[len(prefix) : -len(_LOCK_SUFFIX)]
            if _unregistered(project, registered):
                items.append(Item(pathlib.Path(entry.path), "operator-inbox lock", project, _LOCK))
    for entry in _dirs(ctx.kanban_root / "projects"):
        if not _unregistered(entry.name, registered):
            continue
        path = inbox_lock_path(ctx, entry.name)
        if path.is_file() and not path.is_symlink():
            items.append(Item(path, "operator-inbox lock", entry.name, _LOCK))
    return items


def _liveness_items(ctx: OpsContext, registered: frozenset[str]) -> list[Item]:
    """Each task-liveness record whose task folder only unregistered projects hold."""
    project_dirs = [e.name for e in _dirs(ctx.kanban_root / "projects")]
    items = []
    for entry in _regular_files(task_liveness_dir(ctx.kanban_root)):
        if not entry.name.endswith(_RECORD_SUFFIX):
            continue
        task = entry.name[: -len(_RECORD_SUFFIX)]
        if not task or (ctx.kanban_root / "tasks" / task).is_dir():
            continue
        holders = [name for name in project_dirs if (ctx.tasks_dir(name) / task).is_dir()]
        if not holders or any(name in registered for name in holders):
            continue
        owners = [name for name in holders if ini.is_project_name(name)]
        if owners:
            items.append(Item(pathlib.Path(entry.path), "task-liveness record", owners[0], _TASK_RECORD))
    return items


def _stamp_items(locks_dir: pathlib.Path, registered: frozenset[str]) -> list[Item]:
    """Each wake-idle and wake-halt stamp of an unregistered project."""
    items = []
    for entry in _regular_files(locks_dir):
        name = entry.name
        if not name.endswith(_STAMP_SUFFIX):
            continue
        for prefix, kind in _WAKE_STAMP_PREFIXES.items():
            if not name.startswith(prefix):
                continue
            agent, _, project = name[len(prefix) : -len(_STAMP_SUFFIX)].partition("-")
            if agent.isalpha() and agent.islower() and _unregistered(project, registered):
                items.append(Item(pathlib.Path(entry.path), kind, project, _FILE))
    return items


def _repo_lock_items(locks_dir: pathlib.Path, registered: frozenset[str]) -> list[Item]:
    """Each ``repo-wake-<id>.lock`` whose id no registered project's name sanitises to."""
    registered_ids = {_repo_id(name) for name in registered}
    items = []
    for entry in _regular_files(locks_dir):
        name = entry.name
        if not (name.startswith(_REPO_LOCK_PREFIX) and name.endswith(_LOCK_SUFFIX)):
            continue
        repo_id = name[len(_REPO_LOCK_PREFIX) : -len(_LOCK_SUFFIX)]
        if repo_id and repo_id not in registered_ids:
            items.append(Item(pathlib.Path(entry.path), "repo-wake lock", repo_id, _LOCK))
    return items


def _format_age(seconds: float) -> str:
    seconds = max(0, int(seconds))
    if seconds < 3600:
        return f"{seconds // 60}m"
    return f"{seconds // 3600}h {(seconds % 3600) // 60}m"


def _owner_keep(subtree: pathlib.Path, kanban_root: pathlib.Path) -> str:
    """``""`` when *subtree*'s owner marker names the install at *kanban_root*, else why the subtree is kept.

    The marker records the kanban root and install id of the install that
    created the subtree; :func:`~pgai_agent_kanban.lib.temp_root.marker_verdict`
    decides whether that is this install, where it is or moved since. A
    subtree with no marker, an unreadable one or one naming no root is kept,
    the reason naming the command that removes it by hand.
    """
    marker = subtree / PROJECT_OWNER_MARKER
    by_hand = f"remove it by hand once no install uses it: rm -rf -- {shlex.quote(str(subtree))}"
    try:
        fields = read_owner_marker(subtree)
    except OSError as exc:
        return f"its owner marker {marker} could not be read ({exc}); {by_hand}"
    if fields is None:
        return f"it has no owner marker ({PROJECT_OWNER_MARKER}), so the install that made it is unknown; {by_hand}"
    named, named_id = fields
    if not named and not named_id:
        return f"its owner marker {marker} names no kanban root; {by_hand}"
    own_root, own_id = owner_identity(kanban_root)
    if marker_verdict(named, named_id, own_root, own_id) in (OWNER_OWN, OWNER_MOVED):
        return ""
    if named_id and named_id != own_id:
        return (
            f"its owner marker names another install (install id {named_id}, at kanban root {named}), "
            f"not this one ({kanban_root}); only that install removes it"
        )
    if named_id:
        return (
            f"its owner marker names kanban root {named}, which holds this install's id too (a copy of this "
            f"install), not this one ({kanban_root}); only that install removes it"
        )
    return f"its owner marker names kanban root {named}, not this one ({kanban_root}); only that install removes it"


def _temp_items(
    temp_root: pathlib.Path, kanban_root: pathlib.Path, registered: frozenset[str], now: float
) -> list[Item]:
    """Each ``<temp root>/projects/<p>/`` (or ``<p>@<hash>/``) of an unregistered project ``<p>``.

    The project is the folder name up to its first ``@``: a second install
    with a project of the same name keeps that project in ``<p>@<hash>``
    (:func:`pgai_agent_kanban.lib.temp_root.project_temp_dir`). Kept when
    its owner marker does not name *kanban_root* (:func:`_owner_keep`) or
    something in it changed within the last day.
    """
    items = []
    for entry in _dirs(temp_root / "projects"):
        project = entry.name.split("@", 1)[0]
        if not _unregistered(project, registered):
            continue
        path = pathlib.Path(entry.path)
        owner = _owner_keep(path, kanban_root)
        if owner:
            items.append(Item(path, "temp subtree", project, _TEMP_TREE, keep=owner))
            continue
        try:
            age = now - newest_mtime(path)
        except OSError as exc:
            items.append(Item(path, "temp subtree", project, _TEMP_TREE, keep=f"its age could not be read ({exc})"))
            continue
        keep = ""
        if age < TEMP_IDLE_SECONDS:
            keep = f"something in it was modified {_format_age(age)} ago, within the last day"
        items.append(Item(path, "temp subtree", project, _TEMP_TREE, keep=keep))
    return items


def plan(
    kanban_root: os.PathLike | str,
    registered: Iterable[str],
    temp_root: os.PathLike | str,
    *,
    now: float | None = None,
) -> list[Item]:
    """Every item of bookkeeping under *kanban_root* and *temp_root* that names a project not in *registered*.

    Reads only: nothing is removed, probed or signalled. An item whose
    fate planning alone decides (a temp subtree another install's marker
    owns, one with no marker, one modified within the last day) carries
    its reason in :attr:`Item.keep`; a lock's probe, a
    record's liveness and the process scan of a temp subtree happen when
    the item is carried out (:func:`sweep`).
    """
    ctx = OpsContext(kanban_root=pathlib.Path(kanban_root))
    names = frozenset(registered)
    locks_dir = ctx.kanban_root / "locks"
    moment = time.time() if now is None else now
    return [
        *_wake_batch_items(locks_dir, names),
        *_starvation_items(ctx.kanban_root, names),
        *_overwatch_items(locks_dir, names),
        *_inbox_items(ctx, names),
        *_liveness_items(ctx, names),
        *_stamp_items(locks_dir, names),
        *_repo_lock_items(locks_dir, names),
        *_temp_items(pathlib.Path(temp_root), ctx.kanban_root, names, moment),
    ]


# ---------------------------------------------------------------------------
# Carrying a plan out
# ---------------------------------------------------------------------------


def _remove_lock(path: pathlib.Path, dry_run: bool) -> str:
    """Unlink the lock at *path* under a granted non-blocking flock; ``""``, or why it stays.

    The flock is held across the unlink, so no other process can take the
    lock between the probe and the removal; an acquirer that opened the old
    file finds its path replaced and retries on the new one. Under
    *dry_run* the probe runs and is released at once. Raises OSError when
    the file cannot be opened or removed.
    """
    fd = os.open(path, os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW)
    try:
        if not _take_flock(fd):
            return f"held by another process ({describe_provenance(read_provenance(path))})"
        if not _fd_names_path(fd, path):
            return "it was replaced while it was probed; the next run looks again"
        if not dry_run:
            os.unlink(path)
    finally:
        os.close(fd)
    return ""


def _remove_record(path: pathlib.Path, dry_run: bool) -> str:
    """Unlink the record at *path* unless the process it records is alive."""
    record = read_provenance(path)
    verdict = pid_liveness_verdict(record)
    if verdict == "held":
        return f"the process it records is still running ({describe_provenance(record)})"
    if not dry_run:
        os.unlink(path)
    return ""


def _remove_task_record(path: pathlib.Path, dry_run: bool) -> str:
    """Unlink a task-liveness record only when its agent is provably dead, as ``task_liveness_is_alive`` reads it."""
    record = read_provenance(path)
    verdict = pid_liveness_verdict(record)
    if verdict != "stale":
        return f"its agent is alive or its record is unreadable (liveness {verdict})"
    if not dry_run:
        os.unlink(path)
    return ""


def _remove_file(path: pathlib.Path, dry_run: bool) -> str:
    if not dry_run:
        os.unlink(path)
    return ""


def _remove_tree(path: pathlib.Path, dry_run: bool) -> str:
    if not dry_run:
        shutil.rmtree(path)
    return ""


def _remove_temp_tree(path: pathlib.Path, dry_run: bool) -> str:
    """Remove an idle temp subtree unless a process runs inside it, this sweep or a process that started it included."""
    running = find_by_cwd(path) + protected_by_cwd(path)
    if running:
        first = running[0]
        more = f" and {len(running) - 1} more" if len(running) > 1 else ""
        return f"process {first.pid} ({first.command}){more} runs inside it"
    return _remove_tree(path, dry_run)


_REMOVERS: dict[str, Callable[[pathlib.Path, bool], str]] = {
    _LOCK: _remove_lock,
    _RECORD: _remove_record,
    _TASK_RECORD: _remove_task_record,
    _FILE: _remove_file,
    _TREE: _remove_tree,
    _TEMP_TREE: _remove_temp_tree,
}


def _carry_out(item: Item, dry_run: bool, result: SweepResult) -> None:
    """Remove *item* (or say it would go), or narrate why it stays."""
    label = f"{item.kind} of unregistered project '{item.project}'"
    if item.kind == "repo-wake lock":
        label = f"repo-wake lock '{item.project}', which no registered project resolves to"
    keep = item.keep
    if not keep:
        try:
            keep = _REMOVERS[item.how](item.path, dry_run)
        except FileNotFoundError:
            return
        except OSError as exc:
            warning = f"{_PREFIX} WARNING: could not remove {item.path} ({label}): {exc}; ls -ld {item.path}"
            result.lines.append(warning)
            result.failed += 1
            return
    if keep:
        result.lines.append(f"{_PREFIX} kept {item.path} ({label}): {keep}")
        result.kept += 1
        return
    verb = "[DRY-RUN] would remove" if dry_run else "removed"
    result.lines.append(f"{_PREFIX} {verb} {item.path} ({label})")
    result.removed += 1


def sweep(kanban_root: os.PathLike | str, *, dry_run: bool = False, now: float | None = None) -> SweepResult:
    """Remove the bookkeeping of every project projects.cfg does not register.

    Nothing is removed when projects.cfg cannot be read or registers no
    project; one line says why. The temp root is resolved for
    *kanban_root* as every other reader resolves it.
    """
    root = pathlib.Path(kanban_root)
    result = SweepResult()
    cfg = root / "projects.cfg"
    try:
        registered = [entry.name for entry in ini.projects_registry(root)]
    except (ini.IniError, UnicodeDecodeError, ini.ProjectNameRuleError, OSError) as exc:
        result.lines.append(
            f"{_PREFIX} skipped: {cfg} could not be read as a project registry ({exc}); nothing removed. "
            "Correct the file and the next cleanup run sweeps"
        )
        return result
    if not registered:
        result.lines.append(
            f"{_PREFIX} skipped: {cfg} registers no project, so every project would read as unregistered; "
            "nothing removed"
        )
        return result
    items = plan(root, registered, resolve_temp_root(root), now=now)
    for item in items:
        _carry_out(item, dry_run, result)
    verb = "would remove" if dry_run else "removed"
    result.lines.append(
        f"{_PREFIX} bookkeeping of unregistered projects: {verb} {result.removed}, kept {result.kept}, "
        f"failed {result.failed} (registered: {' '.join(registered)})"
    )
    return result


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="python3 -m pgai_agent_kanban.cleanup.unregistered",
        description=(
            "Remove the bookkeeping under <kanban root>/locks/ and the temp tree that names a project "
            "projects.cfg does not register: wake-batch records and locks (project read from their op), "
            "lock-starvation counts, overwatch, overwatch-runaway and operator-inbox locks, task-liveness "
            "records, wake-idle and wake-halt stamps, repo-wake locks no registered project resolves to, and "
            "the project's temp subtree once nothing in it changed for a day, when its owner marker "
            f"({PROJECT_OWNER_MARKER}) names this install. A lock goes only when a non-blocking flock on it "
            "is granted."
        ),
        epilog=(
            "Nothing of a registered project and no install-wide record is touched; a temp subtree whose "
            "marker names another kanban root, or that has no marker, is kept with one line saying so; with "
            "projects.cfg unreadable or empty nothing is removed. Exit 0 when done, 1 when a removal failed, 2 on bad "
            "arguments."
        ),
    )
    parser.add_argument("--kanban-root", required=True, metavar="DIR", help="The kanban root (required).")
    parser.add_argument(
        "--dry-run", action="store_true", help="List what would be removed and what is kept; remove nothing."
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    """Entry point for CLI invocation: sweep, print the narration, exit 0 or 1."""
    args = _parse_args(argv)
    result = sweep(args.kanban_root, dry_run=args.dry_run)
    write_stdout("".join(f"{line}\n" for line in result.lines))
    return 1 if result.failed else 0


if __name__ == "__main__":
    sys.exit(main())
