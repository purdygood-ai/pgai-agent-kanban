#!/usr/bin/env python3
"""
temp_plan.py -- plan the temp purge of one directory, in one process.

The directory is a project subtree (``<temp root>/projects/<name>``, a
project's ``PP_TEMP_DIR``) or the install-wide temp root. Every top-level
entry gets a decision, ``remove`` or ``keep``, and a reason; the bash purge
(``temp_purge_remove``, ``team/scripts/lib/temp_purge.sh``) carries out the
``remove`` lines, its process scan included. Planning removes nothing,
signals nothing and takes no lock.

Rules
-----
Age
    The time since the newest modification time (``lstat``, symlinks never
    followed) of the entry and everything under it, so a folder in use is
    never old. An entry is old once its age is over its rule; at exactly
    the rule it is kept.
Listed names (:data:`pgai_agent_kanban.lib.temp_names.TEMP_NAMES`)
    ``self`` and ``purge`` entries are removed once older than their age
    rule. ``keep`` entries are kept at any age.
The quarantine
    ``pollution/`` is kept at any age while a notice in it names an
    operator-inbox entry that is still open, or names none yet
    (:func:`pgai_agent_kanban.cleanup.quarantine_notice.open_notice`); it
    follows its age rule once no notice holds it.
Containers
    The container folder itself is never removed; each entry inside it is
    judged on its own, by the container's age rule:

    - ``worktrees/<task>``: kept at any age while the task's ``## State``
      (``<tasks dir>/<task>/status.md``) is WORKING, BLOCKED or TESTING in
      any of the tasks dirs given -- the install-wide plan is given every
      registered project's, since a shared ``worktree_base`` holds every
      project's worktrees in one folder; any other worktree -- a finished
      task's, or one no task names -- is removed once older than the rule.
    - ``worktrees/<project>/``, where *project* owns one of the tasks dirs
      given (``<root>/projects/<project>/tasks``): the folder a shared
      ``worktree_base`` gives that project's worktrees. It is never removed;
      each ``<task>`` inside it is judged as above against that project's
      tasks dir.
    - ``wakeup/stop`` (the stop file's old default place) is kept at any
      age; the other ``wakeup/`` entries follow the rule.
    - ``detached/<task>/<name>/`` (a detached runner job folder, read
      through :mod:`pgai_agent_kanban.lib.detached_run`): kept at any age
      while its supervisor or job group leader is alive, by the pid and
      start time the runner records. Once neither is, it is removed when
      the rule has passed since its ``exit`` file was written or, with no
      ``exit``, since the time ``started`` records; with neither record it
      follows the rule by age. A ``detached/<task>/`` folder is kept while
      it holds an entry, each judged on its own, and follows the rule by
      age once empty. Any other entry follows the rule by age.
    - ``token_capture/`` entries follow the rule.
    - ``test-runs/pgai-test-run.*`` (a unit-test scratch root): kept at any
      age while the runner its ``.runner-record`` names is still the same
      live process (:func:`pgai_agent_kanban.ops.locks.pid_liveness_verdict`),
      or while a process has its working directory inside it, by the
      purge's process scan (:func:`pgai_agent_kanban.lib.process_reap.find_by_cwd`,
      one scan of ``test-runs/`` per plan, made only once an entry is old;
      when ``/proc`` cannot be listed an old entry is kept); otherwise it
      follows the rule. Any other ``test-runs/`` entry is judged as an
      unlisted name.
Unlisted names
    In a project subtree an unlisted entry is agent scratch: removed once
    older than ``--scratch-max-days``, and kept at any age when that is 0.
    At the install-wide root an unlisted entry -- provider session folders
    (``claude-*``, ``codex-*``, ``gemini-*``) included -- is kept at any age.
The stop file
    Neither the configured stop file (``--stop-file``) nor
    ``<temp root>/wakeup/stop`` is ever planned for removal. An entry that
    holds one and would otherwise be removed is kept, and the entries
    beside the path to the stop file are planned for removal instead.
Project subtrees
    An entry that is, or holds, a path given with ``--exclude`` (the
    registered project subtrees, when planning the install-wide root) is
    kept whole.
Names
    A name holding a tab or a newline is kept, since it cannot be written
    on one plan line.

Output
------
One line per entry, in name order, a container's own line ahead of its
entries' lines::

    <decision><TAB><reason><TAB><absolute path>

``<decision>`` is ``remove`` or ``keep``. ``<reason>`` is a key
(:data:`REASONS`) optionally followed by ``: `` and a plain description;
``${reason%%:*}`` gives the key. The path is the last field, written as
the file system spells it, so bash reads each line with
``IFS=$'\\t' read -r decision reason path``.

Usage
-----
    python3 -m pgai_agent_kanban.cleanup.temp_plan --scope project \\
        --dir <project subtree> --tasks-dir <project tasks dir> \\
        [--scratch-max-days N] [--stop-file PATH] [--temp-root DIR]
    python3 -m pgai_agent_kanban.cleanup.temp_plan --scope install \\
        [--dir <temp root>] [--tasks-dir <project tasks dir>]... \\
        [--exclude <project subtree>]... [--stop-file PATH]

The module also runs by file path
(``python3 team/pgai_agent_kanban/cleanup/temp_plan.py --help``).

Exit codes: 0 -- a plan was printed (nothing at all when the directory does
not exist; a note says so on stderr); 2 -- bad arguments.

Public API:
    REMOVE, KEEP, PROJECT_SCOPE, INSTALL_SCOPE, SCOPES, LIVE_TASK_STATES
    DEFAULT_SCRATCH_MAX_DAYS, REASONS
    Decision
    newest_mtime(path, *, stop_at=None) -> float
    task_state(status_file) -> str
    plan_directory(directory, *, scope, ...) -> list[Decision]
    format_plan(decisions) -> bytes
    main(argv=None) -> int
"""

from __future__ import annotations

import argparse
import dataclasses
import os
import pathlib
import stat
import sys
import time
from collections.abc import Iterable, Sequence

# Run by file path (``python3 .../temp_plan.py``) or loaded from a file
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

from pgai_agent_kanban.cleanup import quarantine_notice  # noqa: E402
from pgai_agent_kanban.lib import detached_run, process_reap, temp_names  # noqa: E402
from pgai_agent_kanban.lib.temp_names import TEMP_NAMES, TempName  # noqa: E402
from pgai_agent_kanban.lib.temp_root import resolve_temp_root  # noqa: E402
from pgai_agent_kanban.ops import locks  # noqa: E402
from pgai_agent_kanban.task_status import first_value_line, read_section, read_state  # noqa: E402

__all__ = [
    "DEFAULT_SCRATCH_MAX_DAYS",
    "INSTALL_SCOPE",
    "KEEP",
    "LIVE_TASK_STATES",
    "PROJECT_SCOPE",
    "REASONS",
    "REMOVE",
    "SCOPES",
    "Decision",
    "format_plan",
    "main",
    "newest_mtime",
    "plan_directory",
    "task_state",
]

#: The decision for an entry the purge removes.
REMOVE = "remove"
#: The decision for an entry the purge leaves in place.
KEEP = "keep"

#: A project subtree: unlisted entries are agent scratch.
PROJECT_SCOPE = "project"
#: The install-wide temp root: unlisted entries are never removed.
INSTALL_SCOPE = "install"
SCOPES = (PROJECT_SCOPE, INSTALL_SCOPE)

#: Task states whose worktree is kept at any age.
LIVE_TASK_STATES = frozenset({"WORKING", "BLOCKED", "TESTING"})

#: ``[cleanup] scratch_max_days`` when the caller names none.
DEFAULT_SCRATCH_MAX_DAYS = 7

#: The reason keys a plan line carries, each with what it means.
REASONS = {
    "old": "older than its age rule",
    "young": "not older than its age rule",
    "keep-class": "a keep name on the temp name list, kept at any age",
    "container": "a container folder: never removed, its entries are judged one by one",
    "project-worktrees": "a project's folder of worktrees under a shared worktree_base: kept, its worktrees are "
    "judged one by one",
    "live-task": "the worktree of a WORKING, BLOCKED or TESTING task",
    "job-folders": "a detached/<task> folder holding entries: kept, its job folders are judged one by one",
    "live-job": "a detached job folder whose supervisor or job group leader is alive",
    "live-test-run": "a test-runs/ scratch root whose runner is still running, or a running process has its working "
    "directory in",
    "unlisted": "a name the temp name list does not hold, outside a project subtree",
    "scratch-kept": "agent scratch while scratch_max_days is 0",
    "stop-file": "the operator stop file",
    "holds-stop-file": "a folder on the path to the operator stop file",
    "project-subtree": "a registered project subtree, swept on its own",
    "holds-project-subtree": "a folder holding a registered project subtree",
    "not-a-directory": "a container name that is not a real directory",
    "unreadable": "its age could not be read",
    "unsafe-name": "a name holding a tab or a newline",
    "quarantine-notice": "the pollution quarantine while its operator-inbox notice is open",
}

_DAY_SECONDS = 86400
_WAKEUP = "wakeup"
_DETACHED = "detached"
_WORKTREES = "worktrees"
_TEST_RUNS = "test-runs"
#: The entries of test-runs/ the purge may remove: the unit-test scratch roots.
_TEST_RUN_PATTERN = "pgai-test-run.*"
#: The runner record inside a scratch root (gated_runner_scratch_root_create,
#: team/scripts/lib/gated_runner_lint.sh, GATED_RUNNER_SCRATCH_RECORD_NAME).
_TEST_RUN_RECORD = ".runner-record"
_WAKEUP_STOP = "stop"
_POLLUTION = "pollution"
_STATUS_FILE = "status.md"


@dataclasses.dataclass(frozen=True)
class Decision:
    """One plan line: what happens to *path* and why."""

    decision: str
    reason: str
    path: str
    detail: str = ""

    @property
    def removes(self) -> bool:
        """True when the purge removes the entry."""
        return self.decision == REMOVE

    def line(self) -> str:
        """The plan line, without its newline: ``decision<TAB>reason[: detail]<TAB>path``."""
        reason = f"{self.reason}: {self.detail}" if self.detail else self.reason
        reason = reason.replace("\t", " ").replace("\n", " ")
        return f"{self.decision}\t{reason}\t{self.path}"


def newest_mtime(path: str | os.PathLike[str], *, stop_at: float | None = None) -> float:
    """The newest modification time of *path* and everything under it.

    Times are read with ``lstat``: a symlink's own time counts and the walk
    never follows one. With *stop_at*, the walk ends at the first time at or
    after it, since the entry is then known not to be old.

    Raises:
        OSError: *path* or something under it cannot be read.
    """
    top = os.lstat(path)
    newest = top.st_mtime
    if stop_at is not None and newest >= stop_at:
        return newest
    if not stat.S_ISDIR(top.st_mode):
        return newest
    pending = [os.fspath(path)]
    while pending:
        with os.scandir(pending.pop()) as entries:
            for entry in entries:
                info = entry.stat(follow_symlinks=False)
                if info.st_mtime > newest:
                    newest = info.st_mtime
                    if stop_at is not None and newest >= stop_at:
                        return newest
                if stat.S_ISDIR(info.st_mode):
                    pending.append(entry.path)
    return newest


def task_state(status_file: str | os.PathLike[str]) -> str:
    """A task's ``## State`` value, uppercased and reduced to its first word, or ``""``.

    Read through the shared section reader: the canonical
    :func:`pgai_agent_kanban.task_status.read_state` first, then -- for a
    hand-edited heading such as ``##State`` -- the free-spacing reading the
    bash purge used (``read_md_field --free-spacing --end-at-subheading``).
    Bold markers around the word are dropped, so ``**WORKING**`` and
    ``WORKING (retrying)`` both read as ``WORKING``.
    """
    value = read_state(status_file)
    if not value:
        try:
            text = pathlib.Path(status_file).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            return ""
        body = read_section(text, "State", free_spacing=True, end_at_subheading=True)
        value = first_value_line(body or "").upper()
    words = value.strip("*_ \t").split()
    return words[0].strip("*_") if words else ""


def _render_days(days: int) -> str:
    return f"{days}-day"


def _render_age(seconds: float) -> str:
    """A whole-minute age: ``3d 04h 05m``, ``4h 05m`` or ``5m``."""
    minutes = max(0, int(seconds // 60))
    days, minutes = divmod(minutes, 1440)
    hours, minutes = divmod(minutes, 60)
    if days:
        return f"{days}d {hours:02d}h {minutes:02d}m"
    if hours:
        return f"{hours}h {minutes:02d}m"
    return f"{minutes}m"


def _forms(path: str) -> tuple[str, ...]:
    """*path* spelled lexically and with its symlinks resolved."""
    lexical = os.path.abspath(path)
    real = os.path.realpath(path)
    return (lexical,) if real == lexical else (lexical, real)


def _relation(path: str, targets: Iterable[str]) -> str:
    """``"is"`` when *path* is one of *targets*, ``"holds"`` when one sits under it, else ``""``."""
    forms = _forms(path)
    holds = False
    for target in targets:
        for form in forms:
            if target == form:
                return "is"
            prefix = form if form.endswith(os.sep) else form + os.sep
            if target.startswith(prefix):
                holds = True
    return "holds" if holds else ""


def _is_real_dir(path: str) -> bool:
    try:
        return stat.S_ISDIR(os.lstat(path).st_mode)
    except OSError:
        return False


def _unsafe_name(name: str) -> bool:
    """True when *name* holds a tab or a newline, which a plan line cannot carry."""
    return "\t" in name or "\n" in name


def _unsafe_decision(path: str) -> Decision:
    """The keep line for a path a plan line cannot carry, its tabs and newlines shown escaped."""
    shown = path.replace("\t", "\\t").replace("\n", "\\n")
    return Decision(KEEP, "unsafe-name", shown, "a tab or a newline cannot be written on a plan line")


def _child_names(directory: str) -> list[str]:
    """Every entry name of *directory*, dot names included, in name order."""
    with os.scandir(directory) as entries:
        return sorted(entry.name for entry in entries)


class _Planner:
    """The context one plan is made in, and the rules applied to each entry."""

    def __init__(
        self,
        *,
        scope: str,
        tasks_dirs: Sequence[str],
        scratch_max_days: int,
        protected: Sequence[str],
        excluded: Sequence[str],
        now: float,
        names: tuple[TempName, ...],
    ) -> None:
        self.scope = scope
        self.tasks_dirs = tuple(tasks_dirs)
        self.scratch_max_days = scratch_max_days
        self.protected = tuple(form for path in protected for form in _forms(path))
        self.excluded = tuple(form for path in excluded for form in _forms(path))
        self.now = now
        self.names = names
        self._processes: dict[str, list[process_reap.ProcessRecord] | None] = {}

    # -- one entry ----------------------------------------------------------

    def project_tasks_dir(self, name: str) -> str | None:
        """The tasks dir given for project *name* (``<root>/projects/<name>/tasks``), or None."""
        for tasks_dir in self.tasks_dirs:
            path = pathlib.PurePath(os.path.normpath(tasks_dir))
            if path.name == "tasks" and path.parent.name == name and path.parent.parent.name == "projects":
                return tasks_dir
        return None

    def owner_state(self, task_id: str, tasks_dirs: Sequence[str] | None = None) -> str:
        """The ``## State`` of task *task_id* across the tasks dirs: a live state wherever it is found first.

        A task ID two projects share is judged live when either project's
        task is, so a worktree is never removed while any owner may be in
        it. Otherwise the first state found, or ``""`` when no tasks dir
        holds the task. *tasks_dirs* narrows the search (one project's).
        """
        found = ""
        for tasks_dir in self.tasks_dirs if tasks_dirs is None else tasks_dirs:
            state = task_state(os.path.join(tasks_dir, task_id, _STATUS_FILE))
            if state in LIVE_TASK_STATES:
                return state
            found = found or state
        return found

    def entry(self, path: str, name: str, judge) -> list[Decision]:
        """The plan lines for one entry: the guards first, then *judge*'s rule."""
        if _unsafe_name(name):
            return [_unsafe_decision(path)]
        stop = _relation(path, self.protected)
        if stop == "is":
            return [Decision(KEEP, "stop-file", path)]
        excluded = _relation(path, self.excluded)
        if excluded == "is":
            return [Decision(KEEP, "project-subtree", path)]
        if excluded == "holds":
            return [Decision(KEEP, "holds-project-subtree", path)]
        decisions = judge(path, name)
        if stop == "holds" and decisions and decisions[0].removes and decisions[0].path == path:
            return self.around_stop_file(path, decisions[0])
        return decisions

    def around_stop_file(self, path: str, planned: Decision) -> list[Decision]:
        """Keep the path to the stop file under *path*; plan the entries beside it as *planned* was."""
        if not _is_real_dir(path):
            return [Decision(KEEP, "holds-stop-file", path, "a symlink or file leading to the stop file")]
        try:
            names = _child_names(path)
        except OSError as exc:
            return [Decision(KEEP, "unreadable", path, f"cannot list it: {exc.strerror or exc}")]
        decisions = [Decision(KEEP, "holds-stop-file", path)]
        for name in names:
            child = os.path.join(path, name)
            if _unsafe_name(name):
                decisions.append(_unsafe_decision(child))
                continue
            relation = _relation(child, self.protected)
            if relation == "is":
                decisions.append(Decision(KEEP, "stop-file", child))
            elif relation == "holds":
                decisions.extend(self.around_stop_file(child, planned))
            else:
                decisions.append(Decision(REMOVE, planned.reason, child, f"beside the stop file; {planned.detail}"))
        return decisions

    # -- rules --------------------------------------------------------------

    def age_decision(self, path: str, rule_days: int, rule_name: str) -> Decision:
        """Remove *path* once it is older than *rule_days*, else keep it."""
        rule_seconds = rule_days * _DAY_SECONDS
        cutoff = self.now - rule_seconds
        try:
            newest = newest_mtime(path, stop_at=cutoff)
        except OSError as exc:
            return Decision(KEEP, "unreadable", path, f"{exc.strerror or exc}: {exc.filename or path}")
        age = self.now - newest
        rule = f"the {_render_days(rule_days)} rule of {rule_name}"
        if newest < cutoff:
            return Decision(REMOVE, "old", path, f"{_render_age(age)} since the newest change, over {rule}")
        if age < 0:
            return Decision(KEEP, "young", path, f"changed in the future, within {rule}")
        return Decision(KEEP, "young", path, f"changed {_render_age(age)} ago, within {rule}")

    def by_age_rule(self, rule_days: int, rule_name: str = "its container"):
        """A judge applying one age rule."""

        def judge(path: str, _name: str) -> list[Decision]:
            return [self.age_decision(path, rule_days, rule_name)]

        return judge

    def top_level(self, path: str, name: str) -> list[Decision]:
        """The rule for a top-level entry of the planned directory."""
        listed = temp_names.lookup(name, self.names)
        if listed is None:
            return [self.unlisted(path, name)]
        if listed.temp_class == temp_names.KEEP:
            return [Decision(KEEP, "keep-class", path, f"{listed.pattern} is kept at any age")]
        if listed.temp_class == temp_names.CONTAINER:
            return self.container(path, listed)
        if listed.pattern == _POLLUTION and _is_real_dir(path):
            held_by = quarantine_notice.open_notice(path)
            if held_by:
                return [Decision(KEEP, "quarantine-notice", path, held_by)]
        return [self.age_decision(path, listed.age_days, listed.pattern)]

    def unlisted(self, path: str, name: str) -> Decision:
        """Agent scratch in a project subtree; never removed anywhere else."""
        if self.scope == INSTALL_SCOPE:
            provider = any(temp_names.pattern_matches(p, name) for p in temp_names.PROVIDER_SESSION_PATTERNS)
            what = "a provider session folder" if provider else "not on the temp name list"
            return Decision(KEEP, "unlisted", path, f"{what}, outside a project subtree")
        if self.scratch_max_days == 0:
            return Decision(KEEP, "scratch-kept", path, "agent scratch is kept while scratch_max_days is 0")
        return self.age_decision(path, self.scratch_max_days, "agent scratch (scratch_max_days)")

    def container(self, path: str, listed: TempName) -> list[Decision]:
        """The container's own keep line, then one judgement per entry inside it."""
        if not _is_real_dir(path):
            return [Decision(KEEP, "not-a-directory", path, f"{listed.pattern} is a container; this is not a folder")]
        try:
            names = _child_names(path)
        except OSError as exc:
            return [Decision(KEEP, "unreadable", path, f"cannot list it: {exc.strerror or exc}")]
        decisions = [Decision(KEEP, "container", path, f"{listed.pattern}: its entries are judged one by one")]
        judge = self.container_judge(listed)
        for name in names:
            decisions.extend(self.entry(os.path.join(path, name), name, judge))
        return decisions

    def container_judge(self, listed: TempName):
        """The judge for the entries of container *listed*."""
        rule_name = f"{listed.pattern}/"
        by_age = self.by_age_rule(listed.age_days, rule_name)
        if listed.pattern == _WORKTREES:

            def task_worktree(tasks_dirs: Sequence[str] | None):
                def judge(path: str, name: str) -> list[Decision]:
                    state = self.owner_state(name, tasks_dirs)
                    if state in LIVE_TASK_STATES:
                        return [Decision(KEEP, "live-task", path, f"task {name} is {state}")]
                    planned = self.age_decision(path, listed.age_days, rule_name)
                    owner = f"task state {state}" if state else "no task status found"
                    return [dataclasses.replace(planned, detail=f"{owner}; {planned.detail}")]

                return judge

            by_task = task_worktree(None)

            def worktree(path: str, name: str) -> list[Decision]:
                project_tasks = self.project_tasks_dir(name)
                if project_tasks is None or not _is_real_dir(path):
                    return by_task(path, name)
                try:
                    names = _child_names(path)
                except OSError as exc:
                    return [Decision(KEEP, "unreadable", path, f"cannot list it: {exc.strerror or exc}")]
                decisions = [Decision(KEEP, "project-worktrees", path, f"project {name}'s worktrees")]
                judge = task_worktree((project_tasks,))
                for child in names:
                    decisions.extend(self.entry(os.path.join(path, child), child, judge))
                return decisions

            return worktree
        if listed.pattern == _WAKEUP:

            def wakeup(path: str, name: str) -> list[Decision]:
                if name == _WAKEUP_STOP:
                    return [Decision(KEEP, "stop-file", path, "the stop file's old default place")]
                return by_age(path, name)

            return wakeup
        if listed.pattern == _DETACHED:

            def task_folder(path: str, _name: str) -> list[Decision]:
                return self.detached_task(path, listed.age_days, rule_name)

            return task_folder
        if listed.pattern == _TEST_RUNS:

            def test_run(path: str, name: str) -> list[Decision]:
                if not temp_names.pattern_matches(_TEST_RUN_PATTERN, name):
                    return [self.unlisted(path, name)]
                return [self.test_run_root(path, listed.age_days, rule_name)]

            return test_run
        return by_age

    def processes_under(self, directory: str) -> list[process_reap.ProcessRecord] | None:
        """The processes working in *directory* or below it, scanned once per plan; None when /proc is unlistable."""
        if directory not in self._processes:
            process_reap.reset_read_failures()
            found = process_reap.find_by_cwd(directory)
            self._processes[directory] = None if process_reap.read_failures().listing else found
        return self._processes[directory]

    def test_run_root(self, path: str, rule_days: int, rule_name: str) -> Decision:
        """A unit-test scratch root: by the age rule, but kept while its runner lives or a process works inside it."""
        planned = self.age_decision(path, rule_days, rule_name)
        if not planned.removes:
            return planned
        record = locks.read_provenance(os.path.join(path, _TEST_RUN_RECORD))
        if record and locks.pid_liveness_verdict(record) == "held":
            runner = locks.describe_provenance(record)
            return Decision(KEEP, "live-test-run", path, f"its runner is still running ({runner})")
        processes = self.processes_under(os.path.dirname(path))
        if processes is None:
            return Decision(KEEP, "unreadable", path, "the process scan could not list /proc")
        real = os.path.realpath(path)
        inside = [p for p in processes if p.cwd == real or p.cwd.startswith(real.rstrip(os.sep) + os.sep)]
        if inside:
            first = inside[0]
            more = f" and {len(inside) - 1} more" if len(inside) > 1 else ""
            return Decision(KEEP, "live-test-run", path, f"pid {first.pid} ({first.command}){more} works in it")
        return planned

    def detached_task(self, path: str, rule_days: int, rule_name: str) -> list[Decision]:
        """A ``detached/<task>`` folder: kept with one judgement per job folder; by age once empty."""
        if not _is_real_dir(path):
            return [self.age_decision(path, rule_days, rule_name)]
        try:
            names = _child_names(path)
        except OSError as exc:
            return [Decision(KEEP, "unreadable", path, f"cannot list it: {exc.strerror or exc}")]
        if not names:
            planned = self.age_decision(path, rule_days, rule_name)
            return [dataclasses.replace(planned, detail=f"no job folders; {planned.detail}")]
        decisions = [Decision(KEEP, "job-folders", path, "its job folders are judged one by one")]
        job_rule = f"{rule_name}<task>/<name>/"

        def job(job_path: str, _name: str) -> list[Decision]:
            return [self.job_folder(job_path, rule_days, job_rule)]

        for name in names:
            decisions.extend(self.entry(os.path.join(path, name), name, job))
        return decisions

    def job_folder(self, path: str, rule_days: int, rule_name: str) -> Decision:
        """A detached runner job folder, judged by the records the runner writes in it."""
        if not _is_real_dir(path):
            return self.age_decision(path, rule_days, rule_name)
        job = pathlib.Path(path)
        if detached_run.job_alive(job):
            return Decision(KEEP, "live-job", path, "its supervisor or job group leader is alive")
        ended = detached_run.ended_at(job)
        if ended is not None:
            return self.since_decision(path, ended, "exit written", rule_days, rule_name)
        started = detached_run.started_at(job)
        if started is not None:
            return self.since_decision(path, started, "started", rule_days, rule_name)
        planned = self.age_decision(path, rule_days, rule_name)
        return dataclasses.replace(planned, detail=f"no exit or started record; {planned.detail}")

    def since_decision(self, path: str, since: float, event: str, rule_days: int, rule_name: str) -> Decision:
        """Remove *path* once more than *rule_days* have passed since *event* at *since*, else keep it."""
        age = self.now - since
        rule = f"the {_render_days(rule_days)} rule of {rule_name}"
        if age > rule_days * _DAY_SECONDS:
            return Decision(REMOVE, "old", path, f"nothing alive; {event} {_render_age(age)} ago, over {rule}")
        if age < 0:
            return Decision(KEEP, "young", path, f"nothing alive; {event} in the future, within {rule}")
        return Decision(KEEP, "young", path, f"nothing alive; {event} {_render_age(age)} ago, within {rule}")


def plan_directory(
    directory: str | os.PathLike[str],
    *,
    scope: str,
    tasks_dir: str | os.PathLike[str] | Iterable[str | os.PathLike[str]] | None = None,
    scratch_max_days: int = DEFAULT_SCRATCH_MAX_DAYS,
    stop_files: Iterable[str | os.PathLike[str]] = (),
    temp_root: str | os.PathLike[str] | None = None,
    excluded: Iterable[str | os.PathLike[str]] = (),
    now: float | None = None,
    names: tuple[TempName, ...] = TEMP_NAMES,
) -> list[Decision]:
    """Plan the purge of *directory*'s entries; remove nothing.

    Args:
        directory:        A project subtree or the install-wide temp root.
        scope:            :data:`PROJECT_SCOPE` (unlisted entries are agent
                          scratch) or :data:`INSTALL_SCOPE` (unlisted entries
                          are kept).
        tasks_dir:        The tasks directory of the project that owns the
                          ``worktrees/`` entries, or several -- every
                          project whose worktrees may sit there; a worktree
                          is live when its task is live in any of them.
                          Without one no worktree is live and each follows
                          the age rule.
        scratch_max_days: Agent scratch's age rule in days; 0 keeps it.
        stop_files:       The configured stop file(s); blank values are
                          ignored.
        temp_root:        The temp root whose ``wakeup/stop`` is kept;
                          defaults to :func:`resolve_temp_root`.
        excluded:         Paths kept whole, with every entry holding one
                          (the registered project subtrees).
        now:              The time ages are measured to (epoch seconds);
                          defaults to the current time.
        names:            The temp name list.

    Returns:
        The decisions, one per entry, in name order; a container's own
        line comes before its entries'. Empty when *directory* is not a
        folder.

    Raises:
        ValueError: an unknown *scope* or a negative *scratch_max_days*.
    """
    if scope not in SCOPES:
        raise ValueError(f"scope must be one of {', '.join(SCOPES)}, not {scope!r}")
    if scratch_max_days < 0:
        raise ValueError(f"scratch_max_days must be 0 or more, not {scratch_max_days}")
    root = os.path.abspath(os.fspath(directory))
    if not os.path.isdir(root):
        return []
    root_for_stop = os.fspath(temp_root) if temp_root is not None else resolve_temp_root()
    protected = [os.fspath(path) for path in stop_files if str(path).strip()]
    protected.append(os.path.join(root_for_stop, _WAKEUP, _WAKEUP_STOP))
    if tasks_dir is None:
        tasks_dirs: list[str] = []
    elif isinstance(tasks_dir, (str, os.PathLike)):
        tasks_dirs = [os.fspath(tasks_dir)]
    else:
        tasks_dirs = [os.fspath(path) for path in tasks_dir]
    planner = _Planner(
        scope=scope,
        tasks_dirs=[path for path in tasks_dirs if str(path).strip()],
        scratch_max_days=scratch_max_days,
        protected=protected,
        excluded=[os.fspath(path) for path in excluded if str(path).strip()],
        now=time.time() if now is None else now,
        names=names,
    )
    decisions: list[Decision] = []
    for name in _child_names(root):
        decisions.extend(planner.entry(os.path.join(root, name), name, planner.top_level))
    return decisions


def format_plan(decisions: Iterable[Decision]) -> bytes:
    """The plan as bytes, one newline-ended line per decision, paths as the file system spells them."""
    return b"".join(os.fsencode(decision.line()) + b"\n" for decision in decisions)


def _non_negative_days(value: str) -> int:
    try:
        days = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"expected a whole number of days, got {value!r}") from None
    if days < 0:
        raise argparse.ArgumentTypeError(f"expected 0 or more days, got {days}")
    return days


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="python3 -m pgai_agent_kanban.cleanup.temp_plan",
        description=(
            "Plan the temp purge of one directory -- a project subtree or the install-wide temp root -- "
            "and print one line per entry: <decision><TAB><reason><TAB><path>, decision remove or keep. "
            "Removes nothing, signals nothing and takes no lock."
        ),
        epilog=(
            "Age is the time since the newest modification time of an entry and everything under it. "
            "Listed names follow their age rule from the temp name list (lib/temp_names.py); keep names are "
            "kept at any age; a container is never removed, only its entries: worktrees/<task> is kept while "
            "the task is WORKING, BLOCKED or TESTING in any --tasks-dir, wakeup/stop is kept, and a detached/<task>/<name>/ job "
            "folder is kept while its supervisor or job group leader is alive, then removed once the rule has "
            "passed since its exit file or, with no exit, since its started time, and a test-runs/pgai-test-run.* "
            "scratch root is kept while its runner is running or a process works inside it. pollution/ is kept "
            "while its operator-inbox notice is open. In a project subtree an unlisted "
            "entry is agent scratch, removed once older than --scratch-max-days; at the install-wide root an "
            "unlisted entry is kept. The stop file and <temp root>/wakeup/stop are never planned for removal. "
            "Exit 0 with a plan (nothing when the directory does not exist), 2 on bad arguments."
        ),
    )
    parser.add_argument(
        "--scope",
        required=True,
        choices=SCOPES,
        help="project: DIR is a project subtree and unlisted entries are agent scratch; "
        "install: DIR is the install-wide temp root and unlisted entries are kept.",
    )
    parser.add_argument(
        "--dir",
        dest="directory",
        metavar="DIR",
        help="The directory whose entries are planned. Required with --scope project; "
        "with --scope install it defaults to the framework temp root.",
    )
    parser.add_argument(
        "--tasks-dir",
        action="append",
        default=[],
        metavar="DIR",
        help="A tasks directory of a project owning the worktrees/ entries: a worktree named for a task "
        "whose <DIR>/<task>/status.md ## State is WORKING, BLOCKED or TESTING is kept. Repeatable -- with a "
        "shared worktree_base, the install-wide plan names every project's -- and a worktree is kept when its "
        "task is live in any of them. Without one, every worktree follows the age rule.",
    )
    parser.add_argument(
        "--scratch-max-days",
        type=_non_negative_days,
        default=DEFAULT_SCRATCH_MAX_DAYS,
        metavar="N",
        help=f"Agent scratch in a project subtree is removed once older than N days; 0 keeps it "
        f"(default {DEFAULT_SCRATCH_MAX_DAYS}). Not used with --scope install.",
    )
    parser.add_argument(
        "--stop-file",
        action="append",
        default=[],
        metavar="PATH",
        help="The operator stop file the wake checks; never planned for removal, nor anything on the path to it. "
        "Repeatable; a blank value is ignored.",
    )
    parser.add_argument(
        "--temp-root",
        metavar="DIR",
        help="The temp root whose wakeup/stop is never planned for removal (default: the framework temp root).",
    )
    parser.add_argument(
        "--exclude",
        action="append",
        default=[],
        metavar="PATH",
        help="A path kept whole, with any entry holding it -- the registered project subtrees when planning "
        "the install-wide root. Repeatable.",
    )
    parser.add_argument(
        "--now",
        type=float,
        metavar="EPOCH",
        help="Measure ages to this time, in seconds since the epoch (default: now), for a reproducible plan.",
    )
    args = parser.parse_args(argv)
    if args.directory is None:
        if args.scope == PROJECT_SCOPE:
            parser.error("--dir is required with --scope project (the project subtree to plan)")
        args.directory = resolve_temp_root()
    return args


def main(argv: list[str] | None = None) -> int:
    """Entry point for CLI invocation."""
    args = _parse_args(argv)
    if not os.path.isdir(args.directory):
        print(f"temp_plan: {args.directory} is not a directory; nothing to plan", file=sys.stderr)
        return 0
    decisions = plan_directory(
        args.directory,
        scope=args.scope,
        tasks_dir=args.tasks_dir,
        scratch_max_days=args.scratch_max_days,
        stop_files=args.stop_file,
        temp_root=args.temp_root,
        excluded=args.exclude,
        now=args.now,
    )
    sys.stdout.flush()
    sys.stdout.buffer.write(format_plan(decisions))
    sys.stdout.buffer.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
