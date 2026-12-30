#!/usr/bin/env python3
"""
main_window.py — one gather for the dashboard's main window.

``show-multi.sh`` draws the main window in three panes -- ``header``,
``queues`` and ``progress`` -- and each pane used to gather its own data.
The ``build`` verb collects, in one Python start, everything those three
modes print for every registered project, from the modules that already
answer each question:

* the framework version: ``<kanban_root>/VERSION``, else ``unknown`` (the
  tiers ``get_kanban_version`` runs for ``show-multi.sh``, which passes no
  repository root);
* the halt rows of every scope (``dashboard.status_line.halt_rows`` over
  ``dashboard.halt_state``) and the fleet and per-project halt state the
  header derives from them;
* each project's priority (``lib.ini.projects_registry``), Active RC
  (``ops.read.get_release_state``, else the tolerant field read when the
  file fails validation), last released version
  (``lib.released_version.last_released_version``) and data.sh's halt
  pair (``dashboard.halt_state.halt_flag_and_text``);
* each project's queue pane, as ``show-queues.sh --project P`` prints it
  (``ops.read.render_queues`` over ``ops.read.get_queues``);
* each project's task counts, as data.sh publishes them
  (``dashboard.task_counts``);
* each project's last-shipped list -- data.sh's ``LAST_SHIPPED_1..5``,
  ``LAST_SHIPPED_AGO_1..5`` and ``LAST_SHIPPED_NOTE`` -- read by
  :func:`last_shipped` below.

The cron schedule is not gathered: the header reads it itself.

Snapshot document
-----------------
``build`` prints one document of ``KEY=value`` lines, one value per line
(a newline inside a value is written as a space, as data.sh writes it).
Keys before the first section header describe the whole window::

    SNAPSHOT_FORMAT=1
    BUILD_STARTED_AT=<epoch seconds the build started>
    KANBAN_ROOT=<absolute kanban root>
    KANBAN_VERSION=<framework version>
    PROJECTS=<registered project names, priority order, space-separated>
    HALT_SUMMARY=GLOBAL|PROJECT|draining|none|unknown
    HALT_GLOBAL_DRAIN=<"HALT-AFTER PROJECT" or "">
    HALT_ROW=<state><TAB><scope><TAB><described event>   (one per row)

``HALT_ROW`` lines are the rows ``dashboard_halt_rows`` prints, in the same
order: ``normal`` with empty fields when nothing is active, ``unknown`` with
empty fields when the halt state could not be read.

Then one section per registered project, in priority order::

    [project <name>]
    PRIORITY=<priority as written, or ?>
    ACTIVE_RC=<vX.Y.Z, none, or unknown when it cannot be read as either>
    LAST_RELEASED=<vX.Y.Z, none, or unknown when it cannot be read>
    RELEASE_STATE_ERROR=<first line of the validation refusal, or "">
    HALT_LOCAL=off|halted|draining|unknown
    HALT_LOCAL_EVENT=<described event of a pending HALT-AFTER, or "">
    HALT_FLAG=yes|no
    HALT_TEXT=<"", HALT, HALT-AFTER <event> or HALT, HALT-AFTER <event>>
    TOTAL_TICKETS=...            (every line dashboard.task_counts prints)
    LAST_SHIPPED_NOTE=...
    LAST_SHIPPED_1=... LAST_SHIPPED_AGO_1=...   (through 5)
    QUEUES_EXIT=<what show-queues.sh --project <name> exits with>
    QUEUES_LINE=<one line of its stdout>         (repeated, in order)
    QUEUES_STDERR_LINE=<one line of its stderr>  (repeated, in order)

``--json`` prints the same snapshot as one JSON object instead.
:func:`parse_snapshot` reads the document back.

Reads only
----------
The build writes nothing and takes no lock. Its git reads are local
(``tag``, ``for-each-ref``, ``rev-parse``, ``log``, run with
``GIT_OPTIONAL_LOCKS=0``) in each project's own dev tree, resolved through
``lib.dev_tree.project_dev_tree``; no remote is contacted.

Usage (CLI)
-----------
::

    python3 -m pgai_agent_kanban.dashboard.main_window build [--kanban-root PATH] [--json]

The kanban root is ``--kanban-root``, else ``PGAI_AGENT_KANBAN_ROOT_PATH``.
Exit codes: 0 the snapshot was printed; 1 no kanban root was named, or it
is not a directory (a dual-channel refusal on stderr, nothing on stdout);
2 a usage error.
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import os
import pathlib
import subprocess
import sys
import time
from collections.abc import Iterable, Mapping, Sequence

# Run by file path (``python3 .../main_window.py``) or loaded from a file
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

from pgai_agent_kanban.cm.read_state_field import read_state_field  # noqa: E402
from pgai_agent_kanban.dashboard.halt_state import halt_flag_and_text  # noqa: E402
from pgai_agent_kanban.dashboard.status_line import GLOBAL_SCOPE, halt_rows  # noqa: E402
from pgai_agent_kanban.dashboard.task_counts import format_task_counts, scan_task_counts  # noqa: E402
from pgai_agent_kanban.env import resolve_kanban_root  # noqa: E402
from pgai_agent_kanban.lib import ini  # noqa: E402
from pgai_agent_kanban.lib.branch_prefix import (  # noqa: E402
    InvalidBranchPrefixError,
    ini_branch_prefix_for_project_root,
)
from pgai_agent_kanban.lib.dev_tree import project_dev_tree  # noqa: E402
from pgai_agent_kanban.lib.error_contract import emit_error_contract, module_file_command  # noqa: E402
from pgai_agent_kanban.lib.released_version import (  # noqa: E402
    NOTHING_RELEASED,
    UNKNOWN_VERSION,
    last_released_version,
)
from pgai_agent_kanban.ops.context import OpsContext  # noqa: E402
from pgai_agent_kanban.ops.errors import OpsError  # noqa: E402
from pgai_agent_kanban.ops.read import get_release_state, render_queues  # noqa: E402

__all__ = [
    "LAST_SHIPPED_SLOTS",
    "SNAPSHOT_FORMAT",
    "FleetHalt",
    "LastShipped",
    "MainWindowSnapshot",
    "ProjectSnapshot",
    "build_snapshot",
    "fleet_halt",
    "format_snapshot",
    "halt_scope_projects",
    "last_shipped",
    "main",
    "parse_snapshot",
    "shipped_age",
]

#: The snapshot document's format number; a reader refuses another.
SNAPSHOT_FORMAT = 1

#: How many shipped tags the last-shipped list holds.
LAST_SHIPPED_SLOTS = 5

#: The note data.sh's LAST_SHIPPED_NOTE carries when the dev tree is unreadable.
_TREE_UNAVAILABLE = "git tree not available: "

_RELEASE_VERSION_PREFIX = "v"

_ACTIVE_RC_FIELD = "Active RC"

#: The kanban root a remedy names when none was given.
_EXAMPLE_KANBAN_ROOT = pathlib.Path.home() / "pgai_agent_kanban"


# ---------------------------------------------------------------------------
# Last shipped
# ---------------------------------------------------------------------------


@dataclasses.dataclass(frozen=True)
class LastShipped:
    """A project's last-shipped list, as data.sh publishes it.

    Attributes:
        tags: Up to five ``(tag, age)`` pairs, newest version first; the age
              is ``"Ns ago"`` / ``"Nm ago"`` / ``"Nh ago"`` / ``"Nd ago"``, or
              ``""`` when the tag's commit time could not be read.
        note: ``""`` when the dev tree was read, else
              ``"git tree not available: <path or reason>"``.
    """

    tags: tuple[tuple[str, str], ...]
    note: str

    def fields(self) -> list[tuple[str, str]]:
        """The ``LAST_SHIPPED_*`` keys in data.sh's order, empty past the last tag."""
        out = [("LAST_SHIPPED_NOTE", self.note)]
        for index in range(1, LAST_SHIPPED_SLOTS + 1):
            tag, age = self.tags[index - 1] if index <= len(self.tags) else ("", "")
            out += [(f"LAST_SHIPPED_{index}", tag), (f"LAST_SHIPPED_AGO_{index}", age)]
        return out


def _local_git(tree: str, args: Sequence[str]) -> str | None:
    """``git -C <tree> <args>`` with optional locks off; its stdout, or ``None`` when it fails."""
    env = {**os.environ, "GIT_OPTIONAL_LOCKS": "0"}
    try:
        done = subprocess.run(
            ["git", "-C", tree, *args],
            capture_output=True,
            text=True,
            errors="replace",
            stdin=subprocess.DEVNULL,
            env=env,
            check=False,
        )
    except OSError:
        return None
    return done.stdout if done.returncode == 0 else None


def shipped_age(epoch: str, now: int) -> str:
    """The age data.sh prints beside a shipped tag committed at *epoch*.

    ``""`` unless *epoch* is all digits; otherwise the whole seconds, minutes,
    hours or days since then -- under 60 s ``"Ns ago"``, under an hour
    ``"Nm ago"``, under a day ``"Nh ago"``, else ``"Nd ago"``.
    """
    if not epoch.isascii() or not epoch.isdigit():
        return ""
    diff = now - int(epoch)
    if diff < 60:
        return f"{diff}s ago"
    if diff < 3600:
        return f"{diff // 60}m ago"
    if diff < 86400:
        return f"{diff // 3600}h ago"
    return f"{diff // 86400}d ago"


def _tag_commit_times(tree: str, tags: Sequence[str]) -> dict[str, str]:
    """The commit time (epoch seconds, as text) of each tag in *tags*.

    What ``git log -1 --format=%ct <tag>`` prints for each, read for every
    tag pointing at a commit (directly, or through one annotated tag) by one
    ``for-each-ref``; any other tag falls back to its own ``git log``. A tag
    whose time cannot be read is absent from the answer.
    """
    times: dict[str, str] = {}
    listing = _local_git(
        tree,
        [
            "for-each-ref",
            "--format=%(refname:strip=2)%09%(objecttype)%09%(committerdate:unix)"
            "%09%(*objecttype)%09%(*committerdate:unix)",
            *[f"refs/tags/{tag}" for tag in tags],
        ],
    )
    for line in (listing or "").splitlines():
        fields = line.split("\t")
        if len(fields) != 5 or fields[0] not in tags:
            continue
        name, kind, when, peeled_kind, peeled_when = fields
        if kind == "commit":
            times[name] = when
        elif kind == "tag" and peeled_kind == "commit":
            times[name] = peeled_when
    for tag in tags:
        if tag not in times:
            logged = _local_git(tree, ["log", "-1", "--format=%ct", tag])
            if logged is not None:
                times[tag] = logged.strip()
    return times


def last_shipped(project_root: pathlib.Path, project: str, now: int) -> LastShipped:
    """Read *project*'s last-shipped list from its own dev tree, as data.sh does.

    The tree is the project's own ``[project] dev_tree_path``
    (:func:`project_dev_tree`); the tags are those ``git tag --list
    '<branch_prefix>*' --sort=-version:refname`` lists (every tag when the
    project sets no prefix, or one ``pp_branch_prefix`` refuses), the first
    five; each age is :func:`shipped_age` of the tag's commit time against
    *now*.

    A tree that is not configured yields no tags and a note naming why; a
    tree whose tag list git cannot read -- not a repository, or one whose
    tags are unreadable -- yields no tags and a note naming the tree. A
    repository with no tags yields an empty list and no note.
    """
    tree = project_dev_tree(project_root)
    if not tree:
        return LastShipped((), f"{_TREE_UNAVAILABLE}(dev tree path not configured for project {project})")
    try:
        prefix = ini_branch_prefix_for_project_root(project_root)
    except InvalidBranchPrefixError:
        prefix = ""
    listed = _local_git(tree, ["tag", "--list", f"{prefix}*", "--sort=-version:refname"])
    if listed is None:
        # The listing failed: the tree is named, never shown as a repository with no tags.
        return LastShipped((), f"{_TREE_UNAVAILABLE}{tree}")
    tags = [line for line in listed.splitlines() if line][:LAST_SHIPPED_SLOTS]
    if not tags:
        return LastShipped((), "")
    times = _tag_commit_times(tree, tags)
    return LastShipped(tuple((tag, shipped_age(times.get(tag, ""), now)) for tag in tags), "")


# ---------------------------------------------------------------------------
# Halt state
# ---------------------------------------------------------------------------


@dataclasses.dataclass(frozen=True)
class FleetHalt:
    """The halt state the main window's header shows.

    Attributes:
        rows:         The ``(state, scope, described_event)`` rows
                      ``dashboard_halt_rows`` prints: the active scopes, else
                      one ``("normal", "", "")``, or one ``("unknown", "", "")``
                      when the state could not be read.
        summary:      ``GLOBAL`` or ``PROJECT`` when something is halted,
                      ``draining`` when only a HALT-AFTER is pending, ``none``,
                      or ``unknown``.
        global_drain: ``"HALT-AFTER PROJECT"`` when a project's HALT-AFTER
                      is pending, else ``""`` (HALT-AFTER is for one
                      project; there is no kanban-wide one).
        local:        ``{project: (state, described_event)}`` for every
                      project with an active row: ``halted`` when it has a
                      halted row (a HALT-AFTER pending beside it does not
                      make it draining), and the described event of its
                      pending HALT-AFTER, if any.
    """

    rows: tuple[tuple[str, str, str], ...]
    summary: str
    global_drain: str
    local: Mapping[str, tuple[str, str]]

    def project_state(self, project: str) -> tuple[str, str]:
        """``(HALT_LOCAL, HALT_LOCAL_EVENT)`` for *project*, as its header line words it.

        ``unknown`` when the fleet state is unknown, ``halted`` or
        ``draining`` (with the described event of a pending HALT-AFTER,
        beside a HALT too) from the project's own rows, else ``off``.
        """
        if self.summary == "unknown":
            return ("unknown", "")
        state, described = self.local.get(project, ("", ""))
        if state in ("halted", "draining"):
            return (state, described)
        return ("off", "")


def halt_scope_projects(kanban_root: pathlib.Path, registered: Iterable[str]) -> list[str]:
    """The project list every dashboard halt reader builds its scopes from.

    ``dashboard_halt_scope_projects``: each project folder under
    ``<kanban_root>/projects/``, alphabetically, that *registered* names --
    or every folder when *registered* is empty.
    """
    names = set(registered)
    projects_dir = kanban_root / "projects"
    folders = sorted(entry.name for entry in projects_dir.iterdir() if entry.is_dir()) if projects_dir.is_dir() else []
    return [name for name in folders if not names or name in names]


def fleet_halt(rows: Sequence[tuple[str, str, str]]) -> FleetHalt:
    """Derive the header's halt summary from *rows*, as ``show-multi.sh`` does.

    A halt wins over a drain: ``GLOBAL`` when the kanban-root scope is
    halted, ``PROJECT`` when only projects are; then ``draining`` when a
    project's HALT-AFTER is pending; ``none`` otherwise. An ``unknown`` row
    makes the summary ``unknown``. A project's halted row keeps it halted
    when its draining row follows: both stops stay in the rows.
    """
    summary = "none"
    global_drain = ""
    local: dict[str, tuple[str, str]] = {}
    for state, scope, described in rows:
        if state == "unknown":
            summary = "unknown"
        elif state == "halted":
            if summary == "unknown":
                continue
            if scope == GLOBAL_SCOPE:
                summary = GLOBAL_SCOPE
            elif summary != GLOBAL_SCOPE:
                summary = "PROJECT"
        elif state == "draining":
            global_drain = "HALT-AFTER PROJECT"
        if scope and scope != GLOBAL_SCOPE:
            kept = local.get(scope, ("", ""))[0]
            local[scope] = ("halted" if kept == "halted" else state, described)
    if summary == "none" and global_drain:
        summary = "draining"
    return FleetHalt(tuple(rows), summary, global_drain, local)


def _read_halt_rows(kanban_root: pathlib.Path, scope_projects: Sequence[str]) -> list[tuple[str, str, str]]:
    """``dashboard_halt_rows`` over GLOBAL and *scope_projects*."""
    scopes = [(GLOBAL_SCOPE, kanban_root)] + [(name, kanban_root / "projects" / name) for name in scope_projects]
    try:
        rows = halt_rows(scopes)
    except Exception:  # noqa: BLE001 -- an unread halt state shows as unknown, never as off
        return [("unknown", "", "")]
    return rows or [("normal", "", "")]


# ---------------------------------------------------------------------------
# Per-project reads
# ---------------------------------------------------------------------------


@dataclasses.dataclass(frozen=True)
class ProjectSnapshot:
    """What the main window shows for one project.

    Attributes:
        name:                The project name.
        priority:            ``priority`` as projects.cfg writes it, or ``?``.
        active_rc:           The Active RC (``vX.Y.Z``), ``none``, or
                             ``unknown`` when release-state.md cannot be read
                             or its Active RC is neither.
        last_released:       The last released version, ``none`` when
                             nothing has been released, or ``unknown`` when
                             it cannot be read.
        release_state_error: The first line of release-state.md's validation
                             refusal, or ``""`` when it loaded.
        halt_local:          ``off``, ``halted``, ``draining`` or ``unknown``.
        halt_local_event:    The described draining event, or ``""``.
        halt_flag:           data.sh's ``HALT_FLAG``.
        halt_text:           data.sh's ``HALT_TEXT``.
        task_counts:         data.sh's task-count lines, ``(key, value)`` in order.
        last_shipped:        The last-shipped list.
        queues_exit:         What ``show-queues.sh --project <name>`` exits with.
        queues_stdout:       What it prints on stdout.
        queues_stderr:       What it prints on stderr.
    """

    name: str
    priority: str
    active_rc: str
    last_released: str
    release_state_error: str
    halt_local: str
    halt_local_event: str
    halt_flag: str
    halt_text: str
    task_counts: tuple[tuple[str, str], ...]
    last_shipped: LastShipped
    queues_exit: int
    queues_stdout: str
    queues_stderr: str


def _is_release_version(value: str) -> bool:
    parts = value[len(_RELEASE_VERSION_PREFIX) :].split(".") if value.startswith(_RELEASE_VERSION_PREFIX) else []
    return len(parts) == 3 and all(part.isascii() and part.isdigit() for part in parts)


def _active_rc(ctx: OpsContext, project: str) -> tuple[str, str]:
    """``(active_rc, refusal)``: the Active RC the header shows, and any validation refusal.

    The validated release state (``get_release_state``) when it loads;
    otherwise the field as the header reads it whatever the other fields
    hold, with the refusal's first line. Whitespace is removed: ``none``
    (and a missing file or field) reads ``none``, a ``vX.Y.Z`` reads as
    itself, anything else -- and a file that cannot be read -- ``unknown``.
    """
    refusal = ""
    try:
        try:
            value = get_release_state(ctx, project).get(_ACTIVE_RC_FIELD, "none")
        except OpsError as exc:
            refusal = next((line.strip() for line in str(exc).splitlines() if line.strip()), type(exc).__name__)
            value = read_state_field(str(ctx.release_state_path(project)), _ACTIVE_RC_FIELD, errors="replace")
    except OSError:
        return (UNKNOWN_VERSION, refusal)
    value = "".join(value.split())
    if not value or value.lower() == "none":
        return ("none", refusal)
    return (value if _is_release_version(value) else UNKNOWN_VERSION, refusal)


def _last_released(ctx: OpsContext, project: str) -> str:
    """The header's Last Released: ``none`` for nothing released, ``unknown`` when the lookup fails."""
    try:
        value = last_released_version(ctx.kanban_root, project)
    except Exception:  # noqa: BLE001 -- an unread version shows as unknown, never as none
        return UNKNOWN_VERSION
    return "none" if not value or value == NOTHING_RELEASED else value


def _queue_pane(ctx: OpsContext, project: str) -> tuple[int, str, str]:
    """``(exit, stdout, stderr)`` of ``show-queues.sh --project <project>``."""
    try:
        pane = render_queues(ctx, project, project, False)
    except Exception as exc:  # noqa: BLE001 -- show-queues.sh exits 1 on any failed read
        text = str(exc)
        return (1, "", text if text.endswith("\n") or not text else text + "\n")
    return (0, pane.stdout, pane.stderr)


def _task_count_fields(ctx: OpsContext, project: str) -> tuple[tuple[str, str], ...]:
    """data.sh's task-count lines for *project*, as ``(key, value)`` pairs in order."""
    pairs = (line.partition("=") for line in format_task_counts(scan_task_counts(ctx.tasks_dir(project))).splitlines())
    return tuple((key, value) for key, sep, value in pairs if sep)


def _project_snapshot(ctx: OpsContext, entry: ini.ProjectEntry, fleet: FleetHalt, now: int) -> ProjectSnapshot:
    name = entry.name
    project_root = ctx.project_root(name)
    active_rc, refusal = _active_rc(ctx, name)
    halt_local, halt_local_event = fleet.project_state(name)
    halt_flag, halt_text = halt_flag_and_text(project_root, ctx.kanban_root)
    queues_exit, queues_stdout, queues_stderr = _queue_pane(ctx, name)
    priority = entry.options.get("priority")
    return ProjectSnapshot(
        name=name,
        priority=priority.strip() if priority is not None else "?",
        active_rc=active_rc,
        last_released=_last_released(ctx, name),
        release_state_error=refusal,
        halt_local=halt_local,
        halt_local_event=halt_local_event,
        halt_flag=halt_flag,
        halt_text=halt_text,
        task_counts=_task_count_fields(ctx, name),
        last_shipped=last_shipped(project_root, name, now),
        queues_exit=queues_exit,
        queues_stdout=queues_stdout,
        queues_stderr=queues_stderr,
    )


# ---------------------------------------------------------------------------
# The snapshot
# ---------------------------------------------------------------------------


@dataclasses.dataclass(frozen=True)
class MainWindowSnapshot:
    """Everything the main window's three panes print, for every registered project.

    Attributes:
        build_started_at: Epoch seconds the build started; the last-shipped
                          ages are measured from it.
        kanban_root:      The kanban root read.
        kanban_version:   The framework version the header shows.
        halt:             The fleet halt state.
        projects:         One :class:`ProjectSnapshot` per registered project,
                          in projects.cfg priority order.
    """

    build_started_at: int
    kanban_root: str
    kanban_version: str
    halt: FleetHalt
    projects: tuple[ProjectSnapshot, ...]


def _framework_version(kanban_root: pathlib.Path) -> str:
    """``<kanban_root>/VERSION`` with whitespace removed, else ``unknown``."""
    version_file = kanban_root / "VERSION"
    try:
        text = version_file.read_text(encoding="utf-8", errors="replace") if version_file.is_file() else ""
    except OSError:
        text = ""
    return "".join(text.split()) or UNKNOWN_VERSION


def _registry(kanban_root: pathlib.Path) -> list[ini.ProjectEntry]:
    """projects.cfg's projects in priority order; none when the file cannot be read."""
    try:
        return ini.projects_registry(kanban_root)
    except Exception:  # noqa: BLE001 -- an unreadable registry lists no project, as projects_cfg_list does
        return []


def build_snapshot(kanban_root: pathlib.Path | str, *, now: int | None = None) -> MainWindowSnapshot:
    """Gather the main window's snapshot for *kanban_root*.

    Args:
        kanban_root: The kanban root (the directory holding projects.cfg).
        now:         The build's start, epoch seconds; default the current time.

    Returns:
        The snapshot. Nothing is written.
    """
    started = int(time.time()) if now is None else now
    ctx = OpsContext(kanban_root=pathlib.Path(kanban_root))
    registry = _registry(ctx.kanban_root)
    names = [entry.name for entry in registry]
    fleet = fleet_halt(_read_halt_rows(ctx.kanban_root, halt_scope_projects(ctx.kanban_root, names)))
    return MainWindowSnapshot(
        build_started_at=started,
        kanban_root=str(ctx.kanban_root),
        kanban_version=_framework_version(ctx.kanban_root),
        halt=fleet,
        projects=tuple(_project_snapshot(ctx, entry, fleet, started) for entry in registry),
    )


def _one_line(value: object) -> str:
    return str(value).replace("\r\n", " ").replace("\n", " ")


def _text_lines(key: str, text: str) -> list[str]:
    return [f"{key}={_one_line(line)}" for line in text.splitlines()]


def format_snapshot(snapshot: MainWindowSnapshot) -> str:
    """Render *snapshot* as the ``KEY=value`` document the module docstring describes."""
    halt = snapshot.halt
    lines = [
        f"SNAPSHOT_FORMAT={SNAPSHOT_FORMAT}",
        f"BUILD_STARTED_AT={snapshot.build_started_at}",
        f"KANBAN_ROOT={_one_line(snapshot.kanban_root)}",
        f"KANBAN_VERSION={_one_line(snapshot.kanban_version)}",
        f"PROJECTS={' '.join(project.name for project in snapshot.projects)}",
        f"HALT_SUMMARY={halt.summary}",
        f"HALT_GLOBAL_DRAIN={_one_line(halt.global_drain)}",
    ]
    lines += [f"HALT_ROW={_one_line(chr(9).join(row))}" for row in halt.rows]
    for project in snapshot.projects:
        lines.append(f"[project {project.name}]")
        fields = [
            ("PRIORITY", project.priority),
            ("ACTIVE_RC", project.active_rc),
            ("LAST_RELEASED", project.last_released),
            ("RELEASE_STATE_ERROR", project.release_state_error),
            ("HALT_LOCAL", project.halt_local),
            ("HALT_LOCAL_EVENT", project.halt_local_event),
            ("HALT_FLAG", project.halt_flag),
            ("HALT_TEXT", project.halt_text),
            *project.task_counts,
            *project.last_shipped.fields(),
            ("QUEUES_EXIT", str(project.queues_exit)),
        ]
        lines += [f"{key}={_one_line(value)}" for key, value in fields]
        lines += _text_lines("QUEUES_LINE", project.queues_stdout)
        lines += _text_lines("QUEUES_STDERR_LINE", project.queues_stderr)
    return "\n".join(lines) + "\n"


def _snapshot_json(snapshot: MainWindowSnapshot) -> str:
    document = dataclasses.asdict(snapshot)
    document["format"] = SNAPSHOT_FORMAT
    return json.dumps(document, indent=2, sort_keys=True) + "\n"


def parse_snapshot(text: str) -> dict[str, object]:
    """Read a :func:`format_snapshot` document back.

    Returns:
        ``{"window": {KEY: value}, "halt_rows": [(state, scope, event)],
        "projects": {name: {KEY: value, "QUEUES_LINE": [...],
        "QUEUES_STDERR_LINE": [...]}}}``, projects in document order. A
        line that is neither a section header nor ``KEY=value`` is skipped.
    """
    window: dict[str, str] = {}
    rows: list[tuple[str, ...]] = []
    projects: dict[str, dict[str, object]] = {}
    current: dict[str, object] | None = None
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("[project ") and stripped.endswith("]"):
            current = {"QUEUES_LINE": [], "QUEUES_STDERR_LINE": []}
            projects[stripped[len("[project ") : -1].strip()] = current
            continue
        key, sep, value = line.partition("=")
        if not sep:
            continue
        key = key.strip()
        if current is None:
            if key == "HALT_ROW":
                rows.append(tuple((value.split("\t") + ["", ""])[:3]))
            else:
                window[key] = value
        elif key in ("QUEUES_LINE", "QUEUES_STDERR_LINE"):
            current[key].append(value)  # type: ignore[union-attr]
        else:
            current[key] = value
    return {"window": window, "halt_rows": rows, "projects": projects}


# ---------------------------------------------------------------------------
# Command line
# ---------------------------------------------------------------------------


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="main_window.py",
        description="Gather what the dashboard's main window shows, for every registered project, in one start.",
    )
    sub = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")
    build = sub.add_parser(
        "build",
        help="print the main window's snapshot",
        description=(
            "Print the main window's snapshot: the header, queues and progress values of every "
            "registered project, as KEY=value lines (or JSON with --json). Reads only."
        ),
    )
    build.add_argument(
        "--kanban-root",
        metavar="PATH",
        default=None,
        help="the kanban root to read (default: $PGAI_AGENT_KANBAN_ROOT_PATH)",
    )
    build.add_argument("--json", action="store_true", help="print the snapshot as one JSON object")
    return parser


def _resolve_root(flag: str | None) -> pathlib.Path | None:
    """The kanban root to read, or ``None`` after printing the refusal."""
    example = module_file_command(__file__, "build", "--kanban-root", str(_EXAMPLE_KANBAN_ROOT))
    try:
        root = resolve_kanban_root(flag)
    except RuntimeError:
        # BLOCK-WORTHY (docs/blocking-site-census.md): with no kanban root named
        # there is nothing to read; a snapshot of an empty window would draw
        # the main window as though no project were registered.
        # CENSUS-ANCHOR: main-window-no-kanban-root-01
        emit_error_contract(
            "main_window.no_kanban_root",
            "main_window.py build: no kanban root named; pass --kanban-root or set PGAI_AGENT_KANBAN_ROOT_PATH.",
            example,
        )
        return None
    if not root.is_dir():
        # BLOCK-WORTHY (docs/blocking-site-census.md): a kanban root that is not
        # a directory holds no projects; a snapshot of it would draw an empty
        # window indistinguishable from a kanban with nothing registered.
        # CENSUS-ANCHOR: main-window-kanban-root-missing-01
        emit_error_contract(
            "main_window.kanban_root_missing",
            f"main_window.py build: kanban root {root} is not a directory.",
            example,
        )
        return None
    return root


def main(argv: list[str] | None = None) -> int:
    """Run the main-window CLI (see the module docstring). Exit 0 printed, 1 refused, 2 usage error."""
    args = _build_parser().parse_args(argv)
    root = _resolve_root(args.kanban_root)
    if root is None:
        return 1
    snapshot = build_snapshot(root)
    text = _snapshot_json(snapshot) if args.json else format_snapshot(snapshot)
    sys.stdout.flush()
    sys.stdout.buffer.write(text.encode("utf-8"))
    sys.stdout.buffer.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
