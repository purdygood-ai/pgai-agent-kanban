#!/usr/bin/env python3
"""
lifecycle.py — shared logic behind the container lifecycle scripts
(``container-up.sh``, ``container-down.sh``, ``container-status.sh``).

The kanban runs either on the host (cron fires the wake scripts) or in one
named container (pseudocron fires them inside it), never both. This module
answers the questions those scripts ask, from text the scripts hand it:

* **Container state** — absent / stopped / running, the image it runs, its
  uptime and the kanban root it was started for, parsed from
  ``<engine> container inspect NAME`` output.
* **Scheduler** — whether the in-container pseudocron is running, parsed
  from the container's process table (``<engine> exec NAME ps -eo
  pid=,args=``).
* **Heartbeat** — the age of the last ``fired (minute=NN)`` line in
  ``<kanban root>/logs/pseudocron.log``.
* **Host-crontab wake lines** — the non-comment crontab lines that invoke
  a kanban wake script of this kanban root (``crontab -l`` output), and the
  ``grep -E`` pattern that removes the root's wake, sweep and cleanup jobs.
* **Scheduler entries naming a path** — the lines of the root's
  ``pseudocron.cfg`` and of a crontab that run a given root-relative path,
  which upgrade.sh reports for an orphan it moves aside.
* **Temp root** — the kanban's temp root (resolved by
  :func:`pgai_agent_kanban.lib.temp_root.resolve_temp_root`) and whether
  the container mounts it, read from the inspect output's ``Mounts`` list.
  One that is not mounted lives on the container's own writable layer.
* **Agent sessions** — the agent dispatches still running in the
  container, with role and task ID.
* **Wake drivers** — the wake scripts (``wake-batch.sh``, ``wake.sh``,
  ``wake-now.sh``) still running in the container. A driver outlives its
  agent CLI: it finalizes the task after the CLI exits and may start the
  next one, so the container is busy while either kind runs.
* **OVERWATCH sweeps** — ``overwatch-sweep.sh`` still running in the
  container. A wake starts one detached after blocking a task; stopped
  mid-repair it would leave the project HALT its repair created, so the
  container is busy while one runs too.

This module never runs a container engine. The bash scripts make every
engine call through ``pgai_docker`` (``scripts/lib/docker_use.sh``), so the
docker-use log records it, and pass the output here. The module reads only
files on the kanban root, which is bind-mounted at the same path on the
host and in the container.

Agent sessions
--------------
Each agent dispatch writes a liveness record,
``<kanban root>/locks/task-liveness/<TASK-ID>.record``, holding
``holder=<provider>``, ``pid=<pid>``, ``op=dispatch`` and ``task=<TASK-ID>``.
Records outlive their process, and a pid written inside the container
belongs to the container's PID namespace, so the host cannot judge it with
``kill -0``. A record is therefore a *running session* only when its pid
appears in the container's own process table AND that process's command
line names the record's task ID or its provider — the second check keeps a
recycled pid, or a record written on the host, from reading as a session.
The role is the task ID's leading role word (``CODER`` for
``CODER-YYYYMMDD-NNN-slug``).

Wake drivers
------------
A wake driver is a process in the container's table whose program is one
of the wake scripts, or a shell (``bash``, ``sh``, ``dash``) whose first
non-option argument is one -- the shape a script started through its
``#!/usr/bin/env bash`` line, or through ``bash -c``, has in ``ps``. A
process that merely mentions a wake script further along its command line
(an editor, ``tail`` on a log) is not one. Drivers need no liveness record:
the process table alone says whether one still runs. An OVERWATCH sweep is
recognised the same way, by ``overwatch-sweep.sh`` in that position.

Root-anchored matching
----------------------
Given the kanban root, the scheduler, wake drivers and sweeps are found by
the root-anchored script path (``<root>/scripts/pseudocron.py``) in each
process line's whole argument string, so a root path holding a space is
recognised, and an absolute path under another root is not counted. A
relative script path (``scripts/wake-batch.sh``, as pseudocron's jobs run
it) still counts.

Command line
------------
``python3 -m pgai_agent_kanban.container.lifecycle VERB [options]``; each
verb reads engine or crontab output from ``--input FILE`` (``-`` or omitted
reads stdin). Text output is ``key=value`` lines; ``--format json`` prints
one JSON object. Exit codes are shared by every verb:

  0  the answer is "yes" (running / found / present)
  3  the answer is "no"  (absent or stopped / none found)
  1  the input could not be read, or the engine query failed
  2  usage error

Verbs:

  container-state   container state from ``container inspect`` output, with
                    the kanban root the container was started for;
                    ``--exit-code`` / ``--stderr-file`` carry the engine's
                    status so a "no such container" failure reads as absent
                    and any other failure exits 1.  0 running, 3 otherwise.
  scheduler         pseudocron processes in a ``ps -eo pid=,args=`` table;
                    with a kanban root (``--kanban-root`` or the
                    environment) only that root's ``scripts/pseudocron.py``
                    counts.  0 when at least one runs, 3 when none.
  heartbeat         last heartbeat in ``logs/pseudocron.log``;
                    ``--since`` ignores heartbeats before a start time.
                    0 when one is found, 3 when none.
  crontab-wake-lines  prints each kanban wake line of a crontab; with a
                    kanban root (``--kanban-root`` or the environment) only
                    that root's.  0 when there is at least one, 3 when none.
  crontab-job-lines  prints ``<line number><TAB><line>`` for each kanban
                    job line of a crontab (wake, OVERWATCH sweep, cleanup;
                    :func:`crontab_job_lines`); with a kanban root
                    (``--kanban-root`` or the environment) only that root's.
                    0 when there is at least one, 3 when none.
  crontab-removal-pattern  prints the ``grep -E`` pattern matching every
                    wake, OVERWATCH-sweep and cleanup job line of the kanban
                    root (``--kanban-root`` or the environment), for
                    ``grep -Ev`` to remove.  0.
  scheduler-entries  prints ``<source>:<line number>`` for each line of
                    ``<root>/pseudocron.cfg`` and of a crontab
                    (``--crontab-file``) that runs the root-relative
                    ``--path`` (needs ``--kanban-root``).  0 when there is
                    at least one, 3 when none.
  sessions          running agent sessions, wake drivers and OVERWATCH
                    sweeps (needs ``--kanban-root`` and the ``ps`` table):
                    one ``role= task= pid= provider=`` line per session,
                    then one ``driver= pid=`` line per wake driver, then
                    one ``sweep= pid=`` line per OVERWATCH sweep.  0 when
                    the container is busy (at least one of any kind runs),
                    3 when it is idle.
  status            the whole status block (or ``--format json``) from the
                    inspect output, the ``ps`` table, the crontab, the
                    heartbeat log and the resolved temp root.  0 when the container runs with a live
                    scheduler, 3 otherwise, 1 when the state query failed.

Run ``... lifecycle VERB --help`` for each verb's options.
"""

from __future__ import annotations

import argparse
import dataclasses
import datetime
import json
import os
import pathlib
import re
import sys
from collections.abc import Iterable, Sequence

# Run by file path or loaded from a file outside its package, this module
# has no parent package and the interpreter puts only its own directory on
# sys.path, so the package imports below would not resolve. Put this file's
# own package root -- the directory holding the pgai_agent_kanban/ this file
# sits in -- at the front of sys.path so they resolve from the same tree,
# never another. Imported as a package member, sys.path is left untouched.
if not __package__:
    _OWN_PACKAGE_ROOT = str(pathlib.Path(__file__).resolve().parents[2])
    if _OWN_PACKAGE_ROOT not in sys.path:
        sys.path.insert(0, _OWN_PACKAGE_ROOT)

from pgai_agent_kanban.env import resolve_kanban_root  # noqa: E402
from pgai_agent_kanban.lib.temp_root import resolve_temp_root  # noqa: E402
from pgai_agent_kanban.lib.timeutil import format_iso, try_parse_iso  # noqa: E402
from pgai_agent_kanban.ops.locks import (  # noqa: E402
    format_age_seconds,
    lock_field,
    read_provenance,
)

__all__ = [
    "AgentSession",
    "ContainerQueryError",
    "ContainerState",
    "Heartbeat",
    "Mount",
    "Process",
    "STATE_ABSENT",
    "STATE_RUNNING",
    "STATE_STOPPED",
    "StatusReport",
    "TempRoot",
    "OVERWATCH_SWEEP_SCRIPTS",
    "OverwatchSweep",
    "WAKE_DRIVER_SCRIPTS",
    "WakeDriver",
    "build_status_report",
    "classify_query_failure",
    "CRONTAB_JOB_SCRIPTS",
    "CRONTAB_WAKE_SCRIPTS",
    "crontab_job_line_numbers",
    "crontab_job_lines",
    "crontab_removal_pattern",
    "crontab_wake_lines",
    "SchedulerEntry",
    "scheduler_entries_naming",
    "heartbeat_log_path",
    "list_agent_sessions",
    "main",
    "overwatch_sweep_processes",
    "parse_container_state",
    "parse_heartbeat",
    "parse_process_table",
    "read_heartbeat",
    "render_status_text",
    "scheduler_processes",
    "task_liveness_dir",
    "temp_root_mount",
    "wake_driver_processes",
]

STATE_ABSENT = "absent"
STATE_STOPPED = "stopped"
STATE_RUNNING = "running"

EXIT_YES = 0
EXIT_ERROR = 1
EXIT_USAGE = 2
EXIT_NO = 3

#: The scheduler log, relative to the kanban root (docs/docker.md, step 7).
HEARTBEAT_LOG_RELATIVE = pathlib.PurePosixPath("logs") / "pseudocron.log"

#: The per-dispatch liveness records, relative to the kanban root.
TASK_LIVENESS_RELATIVE = pathlib.PurePosixPath("locks") / "task-liveness"

#: The wake scripts whose running process keeps the container busy: each
#: dispatches agents and finalizes their tasks after the agent CLI exits.
WAKE_DRIVER_SCRIPTS = frozenset({"wake-batch.sh", "wake.sh", "wake-now.sh"})

#: The OVERWATCH sweep runner, whose running process keeps the container busy:
#: a sweep stopped mid-repair leaves the project HALT its repair created.
OVERWATCH_SWEEP_SCRIPTS = frozenset({"overwatch-sweep.sh"})

#: Shells that run a wake script named as their first non-option argument.
_DRIVER_SHELLS = frozenset({"bash", "sh", "dash"})

#: Bytes read per step when scanning the heartbeat log backwards.
_TAIL_CHUNK_BYTES = 64 * 1024


class ContainerQueryError(Exception):
    """The engine's answer to a state query could not be read as a state.

    Raised for a failed query that is not "no such container" (the daemon
    is down, permission is denied) and for output that is not inspect JSON.
    The message names what was received so the caller can print it as-is.
    """


@dataclasses.dataclass(frozen=True)
class Mount:
    """One entry of a container's ``Mounts`` list: where it shows inside the
    container (``destination``), what it mounts (``source``, empty when the
    engine reports none) and its kind (``bind``, ``volume``, ``tmpfs`` ...)."""

    destination: str
    source: str = ""
    type: str = ""


@dataclasses.dataclass(frozen=True)
class ContainerState:
    """One container's state as the engine reports it.

    ``image``, ``started_at`` and ``uptime_seconds`` are ``None`` when the
    engine did not report them; ``uptime_seconds`` is set only while the
    container runs. ``engine_status`` is the engine's own status word
    (``running``, ``exited``, ``created`` ...), empty when absent.
    ``mounts`` is the container's ``Mounts`` list (empty when absent); it is
    reported through :class:`TempRoot`, not by :meth:`to_dict`.
    ``kanban_root`` is the kanban root the container was started for, its
    ``PGAI_AGENT_KANBAN_ROOT_PATH`` (both launchers set it), ``None`` when
    its environment names none.
    """

    name: str
    state: str
    image: str | None = None
    started_at: datetime.datetime | None = None
    uptime_seconds: int | None = None
    engine_status: str = ""
    mounts: tuple[Mount, ...] = ()
    kanban_root: str | None = None

    @property
    def running(self) -> bool:
        """True when the engine reports the container as running."""
        return self.state == STATE_RUNNING

    def to_dict(self) -> dict:
        """Return the container state as a JSON-ready dict.

        Keys: ``name``, ``state``, ``image``, ``started_at`` (ISO-8601 or None),
        ``uptime_seconds``, ``uptime`` (human-readable age), ``engine_status``
        and ``kanban_root`` (the root it was started for, or None).
        """
        return {
            "name": self.name,
            "state": self.state,
            "image": self.image,
            "started_at": format_iso(self.started_at) if self.started_at else None,
            "uptime_seconds": self.uptime_seconds,
            "uptime": _format_age(self.uptime_seconds),
            "engine_status": self.engine_status,
            "kanban_root": self.kanban_root,
        }


@dataclasses.dataclass(frozen=True)
class Process:
    """One row of a ``ps -eo pid=,args=`` table."""

    pid: int
    args: str


@dataclasses.dataclass(frozen=True)
class Heartbeat:
    """The last scheduler heartbeat found in the pseudocron log.

    ``last_fired_at`` is ``None`` when the log is missing or holds no
    ``fired`` line (at or after ``since``, when one was given).
    """

    last_fired_at: datetime.datetime | None
    age_seconds: int | None

    @property
    def found(self) -> bool:
        """True when a scheduler heartbeat timestamp was read."""
        return self.last_fired_at is not None

    def to_dict(self) -> dict:
        """Return the heartbeat as a JSON-ready dict.

        Keys: ``found``, ``last_fired_at`` (ISO-8601 or None), ``age_seconds`` and
        ``age`` (human-readable).
        """
        return {
            "found": self.found,
            "last_fired_at": format_iso(self.last_fired_at) if self.last_fired_at else None,
            "age_seconds": self.age_seconds,
            "age": _format_age(self.age_seconds),
        }


@dataclasses.dataclass(frozen=True)
class AgentSession:
    """An agent dispatch still running in the container."""

    role: str
    task_id: str
    pid: int
    provider: str

    def to_dict(self) -> dict:
        """Return the session as a dict with keys ``role``, ``task_id``, ``pid`` and ``provider``."""
        return dataclasses.asdict(self)


@dataclasses.dataclass(frozen=True)
class WakeDriver:
    """A wake script still running in the container: its pid and the
    script's file name (``wake-batch.sh``, ``wake.sh`` or ``wake-now.sh``)."""

    pid: int
    script: str

    def to_dict(self) -> dict:
        """Return the wake driver as a dict with keys ``pid`` and ``script``."""
        return dataclasses.asdict(self)


@dataclasses.dataclass(frozen=True)
class OverwatchSweep(WakeDriver):
    """An OVERWATCH sweep still running in the container: its pid and the
    script's file name (``overwatch-sweep.sh``)."""


@dataclasses.dataclass(frozen=True)
class TempRoot:
    """The kanban's temp root and whether the container mounts it.

    ``mounted`` is True when a container mount sits at ``path`` or at a
    directory above it (the temp root is then on the mounted filesystem),
    False when the container exists and none does (the temp root is on the
    container's own writable layer), and None when there is no container
    to ask. ``mount_*`` describe the mount found, None when there is none.
    """

    path: str
    mounted: bool | None
    mount_type: str | None = None
    mount_source: str | None = None
    mount_destination: str | None = None

    def to_dict(self) -> dict:
        """Return the temp root as a dict with keys ``path``, ``mounted`` (True,
        False, or None when unknown), ``mount_type``, ``mount_source`` and
        ``mount_destination``."""
        return dataclasses.asdict(self)

    def describe(self) -> str:
        """The value of the plain block's ``temp root`` line."""
        if self.mounted is None:
            return f"{self.path} (mount unknown: no container)"
        if not self.mounted:
            return f"{self.path} (not mounted: on the container's own layer)"
        if self.mount_destination and _canonical(self.mount_destination) not in _path_forms(self.path):
            return f"{self.path} (mounted, under the mount at {self.mount_destination})"
        if self.mount_source and _canonical(self.mount_source) not in _path_forms(self.path):
            return f"{self.path} (mounted from {self.mount_source})"
        return f"{self.path} (mounted)"


@dataclasses.dataclass(frozen=True)
class StatusReport:
    """Everything ``container-status.sh`` shows, in one value.

    ``errors`` holds operator-facing problem lines (host cron wake lines
    while the container runs; more than one scheduler). ``exit_code`` is 0
    when the container runs with a live scheduler, 3 otherwise.
    :meth:`to_dict` reports the crontab's wake lines by count only.
    """

    container: ContainerState
    scheduler_pids: tuple[int, ...]
    heartbeat: Heartbeat
    sessions: tuple[AgentSession, ...]
    crontab_wake_lines: tuple[str, ...]
    errors: tuple[str, ...]
    temp_root: TempRoot | None = None

    @property
    def scheduler_running(self) -> bool:
        """True when at least one scheduler process id was found."""
        return bool(self.scheduler_pids)

    @property
    def exit_code(self) -> int:
        """Return ``EXIT_YES`` (0) when the container and its scheduler are both running, else ``EXIT_NO`` (3)."""
        return EXIT_YES if self.container.running and self.scheduler_running else EXIT_NO

    def to_dict(self) -> dict:
        """Return the whole status report as a JSON-ready dict.

        Keys: ``container`` (``ContainerState.to_dict``), ``scheduler``
        (``running``, ``pids``), ``heartbeat`` (``Heartbeat.to_dict``),
        ``agent_sessions`` (a list of ``AgentSession.to_dict``), ``host_crontab``
        (``wake_lines_present``, ``wake_line_count`` -- the lines themselves are
        never included), ``temp_root`` (``TempRoot.to_dict``: the resolved temp
        root's ``path`` and whether the container mounts it; None when the
        report was built without one), ``errors`` and ``exit_code``.
        """
        return {
            "container": self.container.to_dict(),
            "scheduler": {
                "running": self.scheduler_running,
                "pids": list(self.scheduler_pids),
            },
            "heartbeat": self.heartbeat.to_dict(),
            "agent_sessions": [s.to_dict() for s in self.sessions],
            # The wake lines are counted, never echoed: a crontab line may
            # carry an operator's environment assignments.
            "host_crontab": {
                "wake_lines_present": bool(self.crontab_wake_lines),
                "wake_line_count": len(self.crontab_wake_lines),
            },
            "temp_root": self.temp_root.to_dict() if self.temp_root else None,
            "errors": list(self.errors),
            "exit_code": self.exit_code,
        }


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------


def _utc_now() -> datetime.datetime:
    return datetime.datetime.now(datetime.UTC)


def _format_age(seconds: int | None) -> str | None:
    return None if seconds is None else format_age_seconds(seconds)


def _seconds_between(earlier: datetime.datetime, later: datetime.datetime) -> int:
    """Whole seconds from *earlier* to *later*, never negative."""
    return max(int((later - earlier).total_seconds()), 0)


# Engines write sub-second precision of up to nine digits; the stdlib
# parser keeps microseconds, so anything past six digits is dropped first.
_FRACTION_RE = re.compile(r"(\.\d{6})\d+")


def _parse_engine_time(value: object) -> datetime.datetime | None:
    """Parse an engine timestamp; ``None`` for a blank, unparseable or
    zero-value (``0001-01-01...``, a never-started container) time."""
    if not isinstance(value, str) or not value.strip():
        return None
    parsed = try_parse_iso(_FRACTION_RE.sub(r"\1", value.strip()))
    if parsed is None or parsed.year <= 1:
        return None
    return parsed


# ---------------------------------------------------------------------------
# Container state
# ---------------------------------------------------------------------------

# How docker and podman word "that container does not exist" on a failed
# inspect: "Error: No such object: x", "Error response from daemon: No such
# container: x", "Error: no such container x".
_NO_SUCH_RE = re.compile(r"no\s+such\s+(?:object|container)", re.IGNORECASE)


def classify_query_failure(stderr: str, exit_code: int) -> str:
    """Classify a failed ``container inspect``.

    Returns ``STATE_ABSENT`` when the engine said the container does not
    exist; raises :class:`ContainerQueryError` for any other failure, whose
    message carries the engine's exit code and its first stderr line.
    """
    if _NO_SUCH_RE.search(stderr or ""):
        return STATE_ABSENT
    first = next((ln.strip() for ln in (stderr or "").splitlines() if ln.strip()), "")
    detail = first or "no error text"
    raise ContainerQueryError(f"container state query failed (engine exit {exit_code}): {detail}")


def parse_container_state(
    inspect_output: str,
    *,
    name: str = "",
    now: datetime.datetime | None = None,
) -> ContainerState:
    """Parse ``<engine> container inspect NAME`` output into a state.

    Empty output, or an empty JSON array, is ``absent``. The first object's
    ``State.Status`` decides the rest: ``running`` is running, every other
    status (``exited``, ``created``, ``paused``, ``restarting``, ``dead``,
    podman's ``stopped`` / ``configured``) is stopped -- a container in
    any of those runs no scheduler. ``State.Running`` stands in when
    ``State.Status`` is missing. The image is ``Config.Image`` (the name the
    container was run with), else podman's ``ImageName``, else ``Image``.
    The mounts are the ``Mounts`` list's entries that name a
    ``Destination``; any other entry is skipped. The kanban root is the
    value of ``PGAI_AGENT_KANBAN_ROOT_PATH`` in ``Config.Env``.

    Raises :class:`ContainerQueryError` when the output is not inspect JSON.
    """
    text = (inspect_output or "").strip()
    if not text:
        return ContainerState(name=name, state=STATE_ABSENT)
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ContainerQueryError(
            f"container state query returned output that is not inspect JSON ({exc.msg}): {text[:120]!r}"
        ) from None
    if isinstance(data, dict):
        data = [data]
    if not isinstance(data, list):
        raise ContainerQueryError(f"container inspect output is not a JSON array: {text[:120]!r}")
    if not data:
        return ContainerState(name=name, state=STATE_ABSENT)
    obj = data[0]
    if not isinstance(obj, dict):
        raise ContainerQueryError(f"container inspect entry is not a JSON object: {text[:120]!r}")

    state_obj = obj.get("State") if isinstance(obj.get("State"), dict) else {}
    status = str(state_obj.get("Status") or "").strip().lower()
    if status:
        running = status == "running"
    else:
        running = state_obj.get("Running") is True
        status = "running" if running else ""

    config = obj.get("Config") if isinstance(obj.get("Config"), dict) else {}
    image = config.get("Image") or obj.get("ImageName") or obj.get("Image") or None
    reported_name = str(obj.get("Name") or "").lstrip("/")
    started_at = _parse_engine_time(state_obj.get("StartedAt"))

    uptime = None
    if running and started_at is not None:
        uptime = _seconds_between(started_at, now or _utc_now())
    return ContainerState(
        name=name or reported_name,
        state=STATE_RUNNING if running else STATE_STOPPED,
        image=str(image) if image else None,
        started_at=started_at,
        uptime_seconds=uptime,
        engine_status=status,
        mounts=_parse_mounts(obj.get("Mounts")),
        kanban_root=_env_value(config.get("Env"), "PGAI_AGENT_KANBAN_ROOT_PATH"),
    )


def _env_value(env: object, name: str) -> str | None:
    """The value of *name* in an inspect ``Config.Env`` list of
    ``NAME=value`` strings; ``None`` when it is absent or empty."""
    if not isinstance(env, list):
        return None
    prefix = f"{name}="
    for entry in env:
        if isinstance(entry, str) and entry.startswith(prefix):
            return entry[len(prefix) :] or None
    return None


def _parse_mounts(value: object) -> tuple[Mount, ...]:
    """The ``Mounts`` entries of one inspect object that name a destination."""
    if not isinstance(value, list):
        return ()
    mounts = []
    for entry in value:
        if not isinstance(entry, dict):
            continue
        destination = str(entry.get("Destination") or "").strip()
        if destination:
            mounts.append(
                Mount(
                    destination=destination,
                    source=str(entry.get("Source") or "").strip(),
                    type=str(entry.get("Type") or "").strip(),
                )
            )
    return tuple(mounts)


# ---------------------------------------------------------------------------
# Temp root
# ---------------------------------------------------------------------------


def _canonical(path: str) -> str:
    """*path* made absolute and normalised, without following symlinks."""
    return os.path.normpath(os.path.abspath(path))


def _path_forms(path: str) -> tuple[str, ...]:
    """*path* as spelled and with symlinks resolved, each canonical: the
    launcher mounts the resolved form, an operator may spell either."""
    return tuple(dict.fromkeys((_canonical(path), os.path.realpath(path))))


def temp_root_mount(path: str, container: ContainerState) -> TempRoot:
    """Whether *container* mounts the temp root at *path*.

    An absent container answers None (unknown). Otherwise the mount whose
    destination is *path* -- as spelled or with symlinks resolved -- wins,
    else the deepest mount whose destination is a directory above it; with
    neither the temp root is not mounted. A mount at ``/`` never counts.
    """
    if container.state == STATE_ABSENT:
        return TempRoot(path=path, mounted=None)
    forms = _path_forms(path)
    best: Mount | None = None
    best_depth = -1
    for mount in container.mounts:
        dest = _canonical(mount.destination)
        if dest == os.sep:
            continue
        if dest in forms:
            depth = len(dest) + 1  # an exact match outranks every parent
        elif any(form.startswith(dest + os.sep) for form in forms):
            depth = len(dest)
        else:
            continue
        if depth > best_depth:
            best, best_depth = mount, depth
    if best is None:
        return TempRoot(path=path, mounted=False)
    return TempRoot(
        path=path,
        mounted=True,
        mount_type=best.type or None,
        mount_source=best.source or None,
        mount_destination=best.destination,
    )


# ---------------------------------------------------------------------------
# Process table and scheduler
# ---------------------------------------------------------------------------

_PS_ROW_RE = re.compile(r"^\s*(\d+)\s+(\S.*?)\s*$")


def parse_process_table(ps_output: str) -> list[Process]:
    """Parse ``ps -eo pid=,args=`` output into processes.

    Lines that do not start with a pid (a header, a blank line, an error
    message) are skipped, so ``ps -eo pid,args`` with its header parses too.
    """
    processes = []
    for line in (ps_output or "").splitlines():
        match = _PS_ROW_RE.match(line)
        if match:
            processes.append(Process(pid=int(match.group(1)), args=match.group(2)))
    return processes


def _basename(token: str) -> str:
    return token.rsplit("/", 1)[-1]


def _is_python(program: str) -> bool:
    return program.startswith("python")


def _is_shell(program: str) -> bool:
    return program in _DRIVER_SHELLS


def _root_forms(kanban_root: os.PathLike | str) -> tuple[str, ...]:
    """The spellings of *kanban_root* a process line may carry: as given
    and resolved through symlinks, each without a trailing slash."""
    given = os.path.normpath(os.fspath(kanban_root))
    forms = [given]
    resolved = os.path.realpath(given)
    if resolved != given:
        forms.append(resolved)
    return tuple(f.rstrip("/") for f in forms)


def _anchored_script(args: str, scripts: Iterable[str], runner, kanban_root: os.PathLike | str) -> str:
    """The script in *scripts* a command line runs from ``<root>/scripts/``,
    or ``""``.

    The root-anchored path is found in the whole argument string, so a root
    holding a space matches: the line runs it when the path is its program,
    or follows a *runner* program and its options, and ends at whitespace
    or the end of the line.
    """
    for root in _root_forms(kanban_root):
        for name in scripts:
            path = f"{root}/scripts/{name}"
            start = args.find(path)
            while start >= 0:
                end = start + len(path)
                prefix = args[:start]
                ends_cleanly = end == len(args) or args[end].isspace()
                if ends_cleanly and (not prefix or prefix[-1].isspace()):
                    tokens = prefix.split()
                    if not tokens:
                        return name
                    if runner(_basename(tokens[0])) and all(t.startswith("-") for t in tokens[1:]):
                        return name
                start = args.find(path, start + 1)
    return ""


# Path steps that name no folder of their own: "//" and "/./".
_REPEATED_SLASH_RE = re.compile(r"/{2,}")
_DOT_STEP_RE = re.compile(r"/\.(?=/)")
# "/<name>/..", <name> holding no space (the text may be two arguments
# there) and not itself "." or "..".
_PARENT_STEP_RE = re.compile(r"/(?!\.\.?/)[^/\s]+/\.\.(?=/|\s|$)")


def _reduce_path_steps(args: str) -> str:
    """*args* with the ``//``, ``/./`` and ``/<name>/..`` steps of its paths
    reduced, so ``<root>/scripts/wake/../overwatch-sweep.sh`` reads as the
    ``<root>/scripts/overwatch-sweep.sh`` it runs. It works on the text, not
    on whitespace-split words, so a root holding a space is kept whole."""
    text = _DOT_STEP_RE.sub("", _REPEATED_SLASH_RE.sub("/", args))
    while True:
        reduced = _PARENT_STEP_RE.sub("", text, count=1)
        if reduced == text:
            return text
        text = reduced


def _script_run(
    args: str,
    scripts: Iterable[str],
    runner,
    kanban_root: os.PathLike | str | None = None,
) -> str:
    """The script in *scripts* a command line runs, or ``""``.

    A line runs a script when its program is the script, or a *runner*
    program (a Python interpreter, a shell) whose first non-option argument
    is. Without *kanban_root* any path to the script counts. With it, an
    absolute path counts only under ``<kanban_root>/scripts/`` -- matched
    against the whole line, so a root holding a space is recognised and
    another root's copy is not -- and a relative path counts as before.
    The line's paths are read with their ``//``, ``/./`` and ``/<name>/..``
    steps reduced first (:func:`_reduce_path_steps`), so a script started as
    ``<root>/scripts/wake/../overwatch-sweep.sh`` is the root's sweep.
    """
    scripts = frozenset(scripts)
    args = _reduce_path_steps(args)
    if kanban_root is not None:
        anchored = _anchored_script(args, scripts, runner, kanban_root)
        if anchored:
            return anchored
    tokens = args.split()
    if not tokens:
        return ""
    script = tokens[0]
    if _basename(script) not in scripts:
        if not runner(_basename(tokens[0])):
            return ""
        script = next((t for t in tokens[1:] if not t.startswith("-")), "")
        if _basename(script) not in scripts:
            return ""
    if kanban_root is not None and script.startswith("/"):
        return ""
    return _basename(script)


def scheduler_processes(
    processes: Iterable[Process],
    kanban_root: os.PathLike | str | None = None,
) -> list[Process]:
    """The pseudocron scheduler processes in a process table.

    A scheduler is a process whose program is ``pseudocron.py`` itself or a
    Python interpreter running it. The tmux server and the ``sh -c`` wrapper
    that started it also mention ``pseudocron.py`` in their arguments and
    are not counted, so one scheduler reads as one and two read as two.
    With *kanban_root*, only that root's ``scripts/pseudocron.py`` (or a
    relative path) counts, whatever the root path holds (see
    :func:`_script_run`).
    """
    return [p for p in processes if _script_run(p.args, ("pseudocron.py",), _is_python, kanban_root)]


# ---------------------------------------------------------------------------
# Heartbeat
# ---------------------------------------------------------------------------

# pseudocron writes one line per dispatch:
#   2026-10-11T07:49:04Z fired (minute=49): scripts/wake-batch.sh ...
_FIRED_RE = re.compile(r"^\s*(?P<ts>\S+)\s+fired\s*\(\s*minute\s*=\s*\d+\s*\)")


def heartbeat_log_path(kanban_root: os.PathLike | str) -> pathlib.Path:
    """``<kanban root>/logs/pseudocron.log``."""
    return pathlib.Path(kanban_root) / HEARTBEAT_LOG_RELATIVE


def _fired_at(line: str) -> datetime.datetime | None:
    match = _FIRED_RE.match(line)
    if not match:
        return None
    return try_parse_iso(match.group("ts"))


def _last_fired(lines: Iterable[str]) -> datetime.datetime | None:
    """The timestamp of the last ``fired`` line in *lines* (file order)."""
    last = None
    for line in lines:
        fired = _fired_at(line)
        if fired is not None:
            last = fired
    return last


def _heartbeat_from(
    fired: datetime.datetime | None,
    since: datetime.datetime | None,
    now: datetime.datetime | None,
) -> Heartbeat:
    if fired is None or (since is not None and fired < since):
        return Heartbeat(last_fired_at=None, age_seconds=None)
    return Heartbeat(last_fired_at=fired, age_seconds=_seconds_between(fired, now or _utc_now()))


def parse_heartbeat(
    log_text: str,
    *,
    now: datetime.datetime | None = None,
    since: datetime.datetime | None = None,
) -> Heartbeat:
    """The last heartbeat in pseudocron log text.

    The heartbeat is the last ``<timestamp> fired (minute=NN): ...`` line;
    startup banners and error lines are not heartbeats. With *since*, a
    heartbeat older than *since* does not count (a scheduler just started
    has not beaten yet even when an earlier run left ``fired`` lines).
    """
    return _heartbeat_from(_last_fired((log_text or "").splitlines()), since, now)


def _last_fired_in_file(path: pathlib.Path) -> datetime.datetime | None:
    """Scan *path* backwards in chunks for its last ``fired`` line, so a
    long-running log is not read whole on every poll."""
    with open(path, "rb") as fh:
        fh.seek(0, os.SEEK_END)
        position = fh.tell()
        carry = b""
        while position > 0:
            step = min(_TAIL_CHUNK_BYTES, position)
            position -= step
            fh.seek(position)
            block = fh.read(step) + carry
            lines = block.split(b"\n")
            # The first piece may be the tail of a line that starts in the
            # previous chunk; hold it back unless this is the file's start.
            carry = lines.pop(0) if position > 0 else b""
            for raw in reversed(lines):
                fired = _fired_at(raw.decode("utf-8", errors="replace"))
                if fired is not None:
                    return fired
        return None


def read_heartbeat(
    log_path: os.PathLike | str,
    *,
    now: datetime.datetime | None = None,
    since: datetime.datetime | None = None,
) -> Heartbeat:
    """The last heartbeat in the pseudocron log at *log_path*.

    A missing or unreadable log has no heartbeat. See :func:`parse_heartbeat`.
    """
    path = pathlib.Path(log_path)
    try:
        fired = _last_fired_in_file(path)
    except OSError:
        fired = None
    return _heartbeat_from(fired, since, now)


# ---------------------------------------------------------------------------
# Host crontab
# ---------------------------------------------------------------------------

# A crontab environment assignment: NAME=value (optionally spaced).
_ENV_ASSIGNMENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*\s*=")

#: The kanban wake entry points a host crontab fires: the lines whose
#: presence means cron drives the board.
CRONTAB_WAKE_SCRIPTS = WAKE_DRIVER_SCRIPTS

#: Every kanban job a host crontab runs from ``<root>/scripts/``, as the
#: shipped ``crontab-*.example`` templates do: the wake entry points, the
#: OVERWATCH sweep and the two cleanups. The container's pseudocron runs the
#: same jobs, so none of them may stay on the host while it runs.
CRONTAB_JOB_SCRIPTS = CRONTAB_WAKE_SCRIPTS | OVERWATCH_SWEEP_SCRIPTS | {"cleanup/cleanup.sh", "cleanup/cleanup_logs.sh"}

# Characters a path in a crontab command is made of; any other character
# (a quote, whitespace, '=', ';', ...) ends one. The removal pattern's
# bracket expression [/[:alnum:]._-] names the same set.
_PATH_PUNCTUATION = frozenset("/._-")

# The characters an extended regular expression gives a meaning to.
_ERE_SPECIAL = frozenset("\\.[]()*+?{}|^$")


def _is_path_char(char: str) -> bool:
    return char.isalnum() or char in _PATH_PUNCTUATION


def _cron_command(line: str) -> str | None:
    """The command part of a crontab job line, or ``None`` when the line is
    not a job (too few fields for a schedule)."""
    fields = line.split(None, 1 if line.startswith("@") else 5)
    expected = 2 if line.startswith("@") else 6
    if len(fields) < expected:
        return None
    return fields[-1]


@dataclasses.dataclass(frozen=True)
class _CronJob:
    """One crontab job line: the line stripped, its command part, its
    1-based line number, and the crontab's assignments in force at it."""

    line: str
    command: str
    number: int
    names: dict[str, str]

    def names_root(self, spelling: str, kanban_root: os.PathLike | str) -> bool:
        """Whether the directory *spelling* names *kanban_root* once the
        names in it are replaced as cron and its shell would replace them."""
        return _names_root(_expand_cron_spelling(spelling, self.names), kanban_root)


def _assignment_value(line: str) -> tuple[str, str]:
    """The name and value of a crontab assignment line. One pair of matching
    quotes around the value is removed; nothing inside it is expanded, as
    cron expands nothing in an assignment."""
    name, _, value = line.partition("=")
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        value = value[1:-1]
    return name.strip(), value


def _cron_job_commands(crontab_text: str) -> list[_CronJob]:
    """Each job line of crontab text, in file order.

    Blank lines, comments (a commented-out job included) and environment
    assignments are not job lines. Each job carries the assignments above
    it, ``HOME`` defaulting to the user's home folder as cron sets it.
    """
    names = {"HOME": os.path.expanduser("~")}
    jobs = []
    for number, raw in enumerate((crontab_text or "").splitlines(), start=1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if _ENV_ASSIGNMENT_RE.match(line):
            name, value = _assignment_value(line)
            names[name] = value
            continue
        command = _cron_command(line)
        if command is not None:
            jobs.append(_CronJob(line, command, number, dict(names)))
    return jobs


# A shell parameter in a crontab command: $NAME or ${NAME}.
_CRON_NAME_RE = re.compile(r"\$(?:\{([A-Za-z_][A-Za-z0-9_]*)\}|([A-Za-z_][A-Za-z0-9_]*))")


def _without_quotes(spelling: str) -> str | None:
    """*spelling* with its shell quotes removed, as the shell reads
    ``"/srv/kanban"`` or ``'/srv/kanban'`` as ``/srv/kanban``; ``None`` when
    a ``$`` stands inside single quotes, where the shell keeps it as text.
    A quote still open at the end is one the path goes on inside."""
    out = []
    quote = ""
    for char in spelling:
        if quote:
            if char == quote:
                quote = ""
                continue
            if quote == "'" and char == "$":
                return None
            out.append(char)
        elif char in "\"'":
            quote = char
        else:
            out.append(char)
    return "".join(out)


def _quote_open_at(command: str, at: int) -> str:
    """The quote character open at offset *at* of *command*, or ``""``."""
    quote = ""
    for char in command[:at]:
        if quote:
            if char == quote:
                quote = ""
        elif char in "\"'":
            quote = char
    return quote


def _expand_cron_spelling(spelling: str, names: dict[str, str]) -> str | None:
    """*spelling* with its quotes removed and ``$NAME``, ``${NAME}`` and a
    leading ``~`` replaced from *names*, the crontab's assignments in force
    at its line (``HOME`` always among them); ``None`` when it uses a name
    *names* does not hold or another shell expansion. A spelling with
    neither ``$`` nor a leading, unquoted ``~`` is returned with only its
    quotes removed."""
    text = _without_quotes(spelling)
    if text is None:
        return None
    if "$" not in text and not spelling.startswith("~"):
        return text
    if spelling.startswith("~"):
        if len(text) > 1 and text[1] != "/":
            return None  # ~user: another user's home
        text = "${HOME}" + text[1:]
    missing = False

    def replace(match: re.Match) -> str:
        nonlocal missing
        name = match.group(1) or match.group(2)
        if name not in names:
            missing = True
            return ""
        return names[name]

    expanded = _CRON_NAME_RE.sub(replace, text)
    if missing or "$" in _CRON_NAME_RE.sub("", text):
        return None
    return expanded


def _relative_script_re(scripts: Iterable[str]) -> re.Pattern:
    """A script in *scripts* reached through any ``scripts/`` directory."""
    names = "|".join(re.escape(s) for s in sorted(scripts))
    return re.compile(rf"(?:^|[\s/'\"=;&|(])scripts/(?:{names})(?=$|[\s'\";&|)])")


def _script_root_spellings(command: str, scripts: Iterable[str]) -> list[str]:
    """The directory spellings ``D``, as written, for which *command* names
    ``D/scripts/S``, S one of *scripts*.

    The script path ends at a character that is not a path character
    (``"/srv/kanban/scripts/wake-batch.sh" --agent=pm`` names
    ``/srv/kanban``). Its start is not known from the text alone -- a quoted
    root may hold a space -- so every ``/``, ``$`` or ``~`` before it that
    starts a path, at the start of the command or after a non-path
    character, gives one candidate: an absolute path, or one that starts
    with a shell parameter (``$ROOT``, ``${ROOT}``, ``"$ROOT"``) or the
    home folder (``~/kanban``). The caller keeps those that name its root
    once expanded (:meth:`_CronJob.names_root`). A relative ``scripts/S``
    gives none, since cron runs a job from the user's home, unless a
    ``cd D &&`` or ``cd D ;`` stands before it (:func:`_cd_folder_spellings`).
    """
    return _cron_path_root_spellings(command, scripts) + _cd_folder_spellings(command, scripts)


def _cron_path_root_spellings(command: str, scripts: Iterable[str]) -> list[str]:
    """The root spellings written directly before ``/scripts/S`` in
    *command* (:func:`_quoted_spellings_before`), without the ``cd`` folders."""
    return _quoted_spellings_before(command, [f"scripts/{script}" for script in sorted(scripts)])


def _quoted_spellings_before(command: str, rel_paths: Iterable[str]) -> list[str]:
    """The spellings of :func:`_spellings_before`, each led by the quote
    open where it starts in *command*, so it reads as the shell reads it:
    ``"/srv/kanban"/scripts/S`` gives ``"/srv/kanban"``, not
    ``/srv/kanban"``, and the root of ``"/srv/it's/scripts/S"`` keeps its
    ``'`` as text."""
    return [
        _quote_open_at(command, command.find(f"{spelling}/")) + spelling
        for spelling in _spellings_before(command, rel_paths)
    ]


# A `cd` word at the start of a command, and `cd <folder> &&` / `cd <folder> ;`
# there with the folder as written, its quotes kept.
_CD_WORD_RE = re.compile(r"(?:^|(?<=[\s;&|(]))cd(?=[\s;&|]|$)")
_CD_FOLDER_RE = re.compile(r"cd\s+((?:\"[^\"]*\"|'[^']*'|[^\s;&|\"'])+)\s*(?:&&|;)")


def _cd_folder_spellings(command: str, scripts: Iterable[str]) -> list[str]:
    """The folder spellings ``D``, as written, of each ``cd D &&`` or
    ``cd D ;`` in *command* that stands before a relative ``scripts/S`` or
    ``./scripts/S``, S one of *scripts*, with no other ``cd`` between them:
    the folder the relative path is read against. A ``cd`` in another form
    as the last before the path gives none."""
    found = []
    for rel in (f"scripts/{script}" for script in sorted(scripts)):
        at = command.find(rel)
        while at >= 0:
            end = at + len(rel)
            start = at - 2 if command[max(at - 2, 0) : at] == "./" else at
            whole = (end == len(command) or not _is_path_char(command[end])) and (
                start == 0 or not _is_path_char(command[start - 1])
            )
            words = list(_CD_WORD_RE.finditer(command, 0, start)) if whole else []
            if words:
                folder = _CD_FOLDER_RE.match(command, words[-1].start())
                if folder and folder.end() <= start:
                    found.append(folder.group(1))
            at = command.find(rel, at + 1)
    return found


def _spellings_before(command: str, rel_paths: Iterable[str]) -> list[str]:
    """The directory spellings ``D``, as written, for which *command* names
    ``D/<rel>`` as a whole path, rel one of *rel_paths* (see
    :func:`_script_root_spellings`)."""
    found = []
    for rel in rel_paths:
        needle = f"/{rel}"
        at = command.find(needle)
        while at >= 0:
            end = at + len(needle)
            if end == len(command) or not _is_path_char(command[end]):
                for i in range(at):
                    if command[i] in "/$~" and (i == 0 or not _is_path_char(command[i - 1])):
                        found.append(command[i:at])
            at = command.find(needle, at + 1)
    return found


def _names_root(spelling: str | None, kanban_root: os.PathLike | str) -> bool:
    """Whether the directory *spelling* is *kanban_root*: the same path as
    written, or the same directory once symlinks are resolved. Only an
    absolute path can name it; a relative one would be read against the
    current folder."""
    if not spelling or not os.path.isabs(spelling):
        return False
    if os.path.normpath(spelling) in _root_forms(kanban_root):
        return True
    return os.path.realpath(spelling) == os.path.realpath(os.fspath(kanban_root))


def crontab_job_lines(
    crontab_text: str,
    kanban_root: os.PathLike | str | None = None,
    *,
    scripts: Iterable[str] = CRONTAB_JOB_SCRIPTS,
) -> list[str]:
    """The kanban job lines in crontab text, stripped, in file order.

    A job line (a five-field or ``@keyword`` schedule then a command) is a
    kanban job when its command runs one of *scripts* -- by default
    :data:`CRONTAB_JOB_SCRIPTS` -- under a ``scripts/`` directory. Blank
    lines, comments (a commented-out job included), environment assignments
    and every other job are not.

    With *kanban_root*, a line counts only when the script's path lies under
    that root: ``<root>/scripts/<script>`` with the root as written or
    resolved through symlinks, a root holding a space included, or written
    through ``$NAME`` / ``${NAME}`` (the crontab's own assignment of NAME
    above the line), ``$HOME`` or a leading ``~`` (the user's home, or the
    crontab's ``HOME=`` line) that cron's shell expands to it. A name not
    assigned above the line does not count. Another root's lines do not
    count, and neither does a relative ``scripts/<script>`` path, since cron
    runs a job from the user's home, unless the line changes into the root
    first: ``cd <root> && bash scripts/<script>`` or ``cd <root>;
    ./scripts/<script>``, the root spelled any way above. Quotes around the
    root alone (``"<root>"/scripts/<script>``) are read as the shell reads
    them. Without a root, any ``scripts/<script>`` path counts.
    """
    return [job.line for job in _kanban_jobs(crontab_text, kanban_root, scripts)]


def crontab_job_line_numbers(
    crontab_text: str,
    kanban_root: os.PathLike | str | None = None,
    *,
    scripts: Iterable[str] = CRONTAB_JOB_SCRIPTS,
) -> list[int]:
    """The 1-based line numbers of the lines :func:`crontab_job_lines`
    reports for the same arguments, in file order: one rule says which
    crontab lines are a root's kanban jobs, and a reader that needs to know
    where such a line sits (the ``PATH=`` line in force above it, say) asks
    this rather than matching the text itself."""
    return [job.number for job in _kanban_jobs(crontab_text, kanban_root, scripts)]


def _kanban_jobs(crontab_text: str, kanban_root: os.PathLike | str | None, scripts: Iterable[str]) -> list[_CronJob]:
    """The job lines of *crontab_text* that run one of *scripts* by the rule
    :func:`crontab_job_lines` states, in file order."""
    scripts = frozenset(scripts)
    relative = _relative_script_re(scripts) if kanban_root is None else None
    found = []
    for job in _cron_job_commands(crontab_text):
        if relative is not None:
            if relative.search(job.command):
                found.append(job)
        elif any(job.names_root(s, kanban_root) for s in _script_root_spellings(job.command, scripts)):
            found.append(job)
    return found


def crontab_wake_lines(crontab_text: str, kanban_root: os.PathLike | str | None = None) -> list[str]:
    """The kanban wake lines in crontab text, stripped, in file order.

    A wake line is a job line whose command invokes a kanban wake script
    under a ``scripts/`` directory -- ``scripts/wake-batch.sh`` as every
    shipped ``crontab-*.example`` does, or ``scripts/wake.sh`` /
    ``scripts/wake-now.sh``. With *kanban_root*, only that root's wake lines
    count (:func:`crontab_job_lines`); the sweep and cleanup jobs are never
    wake lines.
    """
    return crontab_job_lines(crontab_text, kanban_root, scripts=CRONTAB_WAKE_SCRIPTS)


def _ere_escape(text: str) -> str:
    return "".join("\\" + c if c in _ERE_SPECIAL else c for c in text)


def crontab_removal_pattern(crontab_text: str, kanban_root: os.PathLike | str) -> str:
    """The ``grep -E`` pattern matching every kanban job line of
    *kanban_root* in a crontab, for ``grep -Ev`` to remove.

    It matches a job line -- one starting with a schedule (a digit, ``*``
    or ``@``), so comments and environment assignments are kept -- whose
    command names ``<root>/scripts/<script>`` for each script of
    :data:`CRONTAB_JOB_SCRIPTS`, the path set off by a non-path character
    on both sides, or runs ``cd <root> &&`` (or ``;``) and then a relative
    ``scripts/<script>`` or ``./scripts/<script>``. The root spellings are
    the root as given and resolved, plus every spelling *crontab_text*'s
    job lines use for it as written (a symlink to the root,
    ``$PGAI_AGENT_KANBAN_ROOT_PATH``, ``~/kanban``, ``"<root>"``), so
    the pattern removes the lines :func:`crontab_job_lines` reports for the
    root and keeps another root's. A spelling whose meaning depends on the
    line -- a variable another root's lines assign too -- goes in only when
    every job line using it names this root, since ``grep`` cannot tell the
    lines apart; the lines it leaves are deleted by hand with
    ``crontab -e``. The pattern is plain ERE (POSIX classes, no
    back-references), for GNU and BSD grep alike.
    """
    given = {s for s in _root_forms(kanban_root) if s}
    alternatives = []
    for read in (_cron_path_root_spellings, _cd_folder_spellings):
        naming: set[str] = set()
        elsewhere: set[str] = set()
        for job in _cron_job_commands(crontab_text):
            for spelling in read(job.command, CRONTAB_JOB_SCRIPTS):
                (naming if job.names_root(spelling, kanban_root) else elsewhere).add(spelling)
        spellings = given | (naming - elsewhere)
        alternatives.append("|".join(_ere_escape(s) for s in sorted(spellings, key=lambda s: (-len(s), s))))
    roots, cd_roots = alternatives
    names = "|".join(_ere_escape(s) for s in sorted(CRONTAB_JOB_SCRIPTS))
    edge = "[^/[:alnum:]._-]"
    path_form = f"{edge}({roots})/scripts/({names})({edge}|$)"
    cd_form = f"{edge}cd[[:space:]]+({cd_roots})[[:space:]]*(&&|;)(.*{edge})?(\\./)?scripts/({names})({edge}|$)"
    return f"^[[:space:]]*[@*[:digit:]].*({path_form}|{cd_form})"


#: The ``source`` of a :class:`SchedulerEntry` for each file it is read from.
PSEUDOCRON_SOURCE = "pseudocron.cfg"
CRONTAB_SOURCE = "crontab"


@dataclasses.dataclass(frozen=True)
class SchedulerEntry:
    """One scheduler line that runs a path: which file (``pseudocron.cfg``
    or ``crontab``), its 1-based line number there, and the line stripped."""

    source: str
    line_number: int
    line: str

    def to_dict(self) -> dict:
        """Return the scheduler entry as a dict with keys ``source``, ``line_number`` and ``line``."""
        return dataclasses.asdict(self)


def _names_path_token(text: str, path: str) -> bool:
    """Whether *path* occurs in *text* as a whole path: the character before
    it and the one after it, where there is one, are not path characters.
    ``scripts/job.sh`` is named by ``7 scripts/job.sh >> log`` and by
    ``"scripts/job.sh"``, not by ``scripts/job.sh.bak`` or
    ``other/scripts/job.sh``."""
    if not path:
        return False
    at = text.find(path)
    while at >= 0:
        end = at + len(path)
        before_ok = at == 0 or not _is_path_char(text[at - 1])
        after_ok = end == len(text) or not _is_path_char(text[end])
        if before_ok and after_ok:
            return True
        at = text.find(path, at + 1)
    return False


def scheduler_entries_naming(
    kanban_root: os.PathLike | str,
    rel_path: str,
    *,
    pseudocron_text: str = "",
    crontab_text: str = "",
) -> list[SchedulerEntry]:
    """The scheduler lines that run *rel_path*, a path relative to
    *kanban_root* (``scripts/my-own-job.sh``): pseudocron.cfg lines first,
    then crontab lines, each in file order.

    * A ``pseudocron.cfg`` line counts when it is not blank or a comment and
      names the path root-relative (``scripts/x.sh`` or ``./scripts/x.sh``,
      as pseudocron runs commands from the root) or absolute
      (``<root>/scripts/x.sh``, the root as given or resolved).
    * A crontab line counts when it is a job line (not a comment, a
      commented-out job or an environment assignment) whose command names
      the absolute path, the root written out or through a name the
      crontab assigns above the line, ``$HOME`` or ``~``; cron runs a job
      from the user's home, so a relative path there does not reach the
      root.

    A path counts only as a whole path (:func:`_names_path_token`), so
    ``scripts/x.sh.bak`` never matches ``scripts/x.sh``. Nothing is written.
    """
    rel = rel_path.strip().lstrip("/")
    if rel.startswith("./"):
        rel = rel[2:]
    if not rel:
        return []
    absolute = [f"{root}/{rel}" for root in _root_forms(kanban_root)]
    found: list[SchedulerEntry] = []
    for number, raw in enumerate((pseudocron_text or "").splitlines(), start=1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if any(_names_path_token(line, p) for p in (rel, f"./{rel}", *absolute)):
            found.append(SchedulerEntry(PSEUDOCRON_SOURCE, number, line))
    for job in _cron_job_commands(crontab_text):
        if any(job.names_root(d, kanban_root) for d in _quoted_spellings_before(job.command, [rel])):
            found.append(SchedulerEntry(CRONTAB_SOURCE, job.number, job.line))
    return found


# ---------------------------------------------------------------------------
# Agent sessions
# ---------------------------------------------------------------------------

# Task IDs open with their role word: <ROLE>-YYYYMMDD-NNN-slug.
_TASK_ROLE_RE = re.compile(r"^([A-Za-z]+)-\d{8}-")


def task_liveness_dir(kanban_root: os.PathLike | str) -> pathlib.Path:
    """``<kanban root>/locks/task-liveness``."""
    return pathlib.Path(kanban_root) / TASK_LIVENESS_RELATIVE


def _role_of(task_id: str) -> str:
    match = _TASK_ROLE_RE.match(task_id)
    return match.group(1).upper() if match else ""


def _names_session(args: str, task_id: str, provider: str) -> bool:
    """True when a command line belongs to the dispatch a record describes."""
    if task_id and task_id in args:
        return True
    if not provider:
        return False
    return any(_basename(token) == provider for token in args.split())


def list_agent_sessions(
    kanban_root: os.PathLike | str,
    processes: Iterable[Process],
) -> list[AgentSession]:
    """The agent sessions running in the container, ordered by task ID.

    A liveness record under ``locks/task-liveness/`` is a running session
    when its pid is in *processes* (the container's own table) and that
    process's command line names the record's task ID or its provider (see
    the module docstring). Records without a usable pid or task are skipped.
    """
    by_pid = {proc.pid: proc for proc in processes}
    directory = task_liveness_dir(kanban_root)
    try:
        records = sorted(p for p in directory.iterdir() if p.name.endswith(".record"))
    except OSError:
        return []
    sessions = []
    for path in records:
        record = read_provenance(path)
        pid_text = lock_field(record, "pid").strip()
        task_id = lock_field(record, "task").strip() or path.name[: -len(".record")]
        provider = lock_field(record, "holder").strip()
        if not pid_text.isdigit() or not task_id:
            continue
        proc = by_pid.get(int(pid_text))
        if proc is None or not _names_session(proc.args, task_id, provider):
            continue
        sessions.append(AgentSession(role=_role_of(task_id), task_id=task_id, pid=proc.pid, provider=provider))
    return sorted(sessions, key=lambda s: s.task_id)


def _driver_script(
    args: str,
    scripts: frozenset = WAKE_DRIVER_SCRIPTS,
    kanban_root: os.PathLike | str | None = None,
) -> str:
    """The script in *scripts* a command line runs, or ``""`` when it runs none."""
    return _script_run(args, scripts, _is_shell, kanban_root)


def wake_driver_processes(
    processes: Iterable[Process],
    kanban_root: os.PathLike | str | None = None,
) -> list[WakeDriver]:
    """The wake drivers in a process table, ordered by pid.

    Each process running a wake script counts once, so a ``wake-batch.sh``
    and the ``wake.sh`` it started read as two (see the module docstring
    for what counts as running one). With *kanban_root*, a script started by
    absolute path counts only under that root, a space in it included.
    """
    found = []
    for proc in processes:
        script = _driver_script(proc.args, WAKE_DRIVER_SCRIPTS, kanban_root)
        if script:
            found.append(WakeDriver(pid=proc.pid, script=script))
    return sorted(found, key=lambda d: d.pid)


def overwatch_sweep_processes(
    processes: Iterable[Process],
    kanban_root: os.PathLike | str | None = None,
) -> list[OverwatchSweep]:
    """The OVERWATCH sweeps in a process table, ordered by pid.

    A process runs a sweep when its program, or the first non-option
    argument of a ``bash``/``sh``/``dash`` program, is ``overwatch-sweep.sh``
    -- the same reading :func:`wake_driver_processes` applies to wake scripts,
    *kanban_root* included.
    """
    found = []
    for proc in processes:
        script = _driver_script(proc.args, OVERWATCH_SWEEP_SCRIPTS, kanban_root)
        if script:
            found.append(OverwatchSweep(pid=proc.pid, script=script))
    return sorted(found, key=lambda d: d.pid)


# ---------------------------------------------------------------------------
# Status report
# ---------------------------------------------------------------------------


def build_status_report(
    container: ContainerState,
    *,
    processes: Sequence[Process] = (),
    kanban_root: os.PathLike | str | None = None,
    crontab_text: str = "",
    now: datetime.datetime | None = None,
    scheduler_root: os.PathLike | str | None = None,
    temp_root: str | None = None,
) -> StatusReport:
    """Assemble the status of the kanban container.

    *processes* is the container's process table; it is ignored unless the
    container runs (a stopped container runs no scheduler and no session).
    The heartbeat is read from *kanban_root*'s pseudocron log, so it is
    reported even when the container is down (the age shows how long ago
    the board last beat). With *scheduler_root*, only a scheduler running
    that root's ``scripts/pseudocron.py`` counts (:func:`scheduler_processes`).
    With *kanban_root*, only that root's host-crontab wake lines count
    (:func:`crontab_wake_lines`); without it, any root's do. *temp_root* is
    the temp root to report (:func:`temp_root_mount`); None resolves it with
    :func:`resolve_temp_root` for *kanban_root*. The temp root is
    information: it adds no error line and never changes the exit code.
    """
    now = now or _utc_now()
    live = list(processes) if container.running else []
    schedulers = tuple(p.pid for p in scheduler_processes(live, scheduler_root))
    sessions: tuple[AgentSession, ...] = ()
    heartbeat = Heartbeat(last_fired_at=None, age_seconds=None)
    if kanban_root is not None:
        sessions = tuple(list_agent_sessions(kanban_root, live))
        heartbeat = read_heartbeat(heartbeat_log_path(kanban_root), now=now)
    wake_lines = tuple(crontab_wake_lines(crontab_text, kanban_root))

    errors = []
    if container.running and wake_lines:
        errors.append(
            f"host crontab carries {len(wake_lines)} kanban wake line(s) while container "
            f"{container.name} runs: two schedulers drive one board; remove the host wake lines"
        )
    if len(schedulers) > 1:
        errors.append(
            f"{len(schedulers)} schedulers run in container {container.name} "
            f"(pids {', '.join(str(p) for p in schedulers)}): exactly one may run"
        )
    return StatusReport(
        container=container,
        scheduler_pids=schedulers,
        heartbeat=heartbeat,
        sessions=sessions,
        crontab_wake_lines=wake_lines,
        errors=tuple(errors),
        temp_root=temp_root_mount(temp_root or resolve_temp_root(kanban_root), container),
    )


def _label(text: str) -> str:
    return f"{text + ':':<17}"


def render_status_text(report: StatusReport) -> str:
    """The plain status block ``container-status.sh`` prints."""
    c = report.container
    lines = [f"{_label('container')}{c.name or '-'} ({c.state})"]
    lines.append(f"{_label('image')}{c.image or '-'}")
    lines.append(f"{_label('uptime')}{_format_age(c.uptime_seconds) or '-'}")
    if report.temp_root is not None:
        lines.append(f"{_label('temp root')}{report.temp_root.describe()}")
    if report.scheduler_running:
        pids = ", ".join(str(p) for p in report.scheduler_pids)
        lines.append(f"{_label('scheduler')}running (pid {pids})")
    else:
        lines.append(f"{_label('scheduler')}not running")
    hb = report.heartbeat
    if hb.found:
        lines.append(f"{_label('last heartbeat')}{_format_age(hb.age_seconds)} ago ({format_iso(hb.last_fired_at)})")
    else:
        lines.append(f"{_label('last heartbeat')}none")
    lines.append(f"{_label('agent sessions')}{len(report.sessions)}")
    for session in report.sessions:
        lines.append(f"  {session.role or '-':<8} {session.task_id}")
    count = len(report.crontab_wake_lines)
    lines.append(
        f"{_label('host crontab')}{count} kanban wake line(s)"
        if count
        else f"{_label('host crontab')}no kanban wake lines"
    )
    for error in report.errors:
        lines.append(f"ERROR: {error}")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _read_input(path: str | None) -> str:
    if path in (None, "-"):
        return sys.stdin.read()
    return pathlib.Path(path).read_text(encoding="utf-8", errors="replace")


def _read_optional(path: str | None) -> str:
    """Text of *path*, or ``""`` when no path was given."""
    if not path:
        return ""
    return pathlib.Path(path).read_text(encoding="utf-8", errors="replace")


def _parse_time_arg(value: str | None, flag: str) -> datetime.datetime | None:
    if value is None:
        return None
    parsed = try_parse_iso(value)
    if parsed is None:
        raise argparse.ArgumentTypeError(
            f"{flag} expects an ISO-8601 timestamp such as 2026-10-11T07:49:04Z, got {value!r}"
        )
    return parsed


def _emit(fmt: str, data: dict, text_lines: Sequence[str]) -> None:
    if fmt == "json":
        print(json.dumps(data, indent=2))
    elif text_lines:
        print("\n".join(text_lines))


def _kv(data: dict) -> list[str]:
    """``key=value`` lines for a flat dict; ``None`` renders empty."""
    out = []
    for key, value in data.items():
        if isinstance(value, bool):
            value = "yes" if value else "no"
        elif isinstance(value, (list, tuple)):
            value = ",".join(str(v) for v in value)
        elif value is None:
            value = ""
        out.append(f"{key}={value}")
    return out


def _container_state_from_args(args: argparse.Namespace, now: datetime.datetime | None) -> ContainerState:
    if args.exit_code:
        # A failed query has no state to parse; its stderr decides between
        # absent and a failed query, and the inspect output is not read.
        classify_query_failure(_read_optional(args.stderr_file), args.exit_code)
        return ContainerState(name=args.name, state=STATE_ABSENT)
    return parse_container_state(_read_input(args.input), name=args.name, now=now)


def _add_common(p: argparse.ArgumentParser, *, input_help: str) -> None:
    p.add_argument("--input", metavar="FILE", default=None, help=f"{input_help} (default: stdin; '-' reads stdin)")
    p.add_argument(
        "--format", choices=("text", "json"), default="text", help="output form (default: text key=value lines)"
    )
    p.add_argument(
        "--now",
        metavar="ISO",
        default=None,
        help="the current time, ISO-8601 (default: the clock); fixes ages for tests",
    )


def _add_state_query(p: argparse.ArgumentParser) -> None:
    p.add_argument(
        "--name", default="", help="the container name, reported back (default: the name in the inspect output)"
    )
    p.add_argument(
        "--exit-code",
        type=int,
        default=0,
        metavar="N",
        help="the engine's exit status for the inspect; non-zero reads as absent when the engine said 'no such container', else as a failed query (exit 1)",
    )
    p.add_argument(
        "--stderr-file", metavar="FILE", default=None, help="file holding the engine's stderr for the inspect"
    )


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python3 -m pgai_agent_kanban.container.lifecycle",
        description=(
            "Answer the container lifecycle scripts' questions from engine, crontab and log output. "
            "Exit 0 = yes, 3 = no, 1 = unreadable input or failed engine query, 2 = usage error."
        ),
    )
    sub = parser.add_subparsers(dest="command", metavar="VERB")

    p = sub.add_parser(
        "container-state",
        help="container state from 'container inspect' output",
        description="Print state, image, started_at, uptime and the kanban root it was started for from '<engine> container inspect NAME' output. Exit 0 running, 3 absent or stopped, 1 failed query.",
    )
    _add_common(p, input_help="file holding the inspect output")
    _add_state_query(p)

    p = sub.add_parser(
        "scheduler",
        help="pseudocron processes in a 'ps -eo pid=,args=' table",
        description="Print whether a pseudocron scheduler runs and its pids. Exit 0 when at least one runs, 3 when none.",
    )
    _add_common(p, input_help="file holding the container's 'ps -eo pid=,args=' output")
    p.add_argument(
        "--kanban-root",
        metavar="PATH",
        default=None,
        help=(
            "kanban root whose scripts/pseudocron.py counts, a path with spaces included; another root's "
            "does not (default: $PGAI_AGENT_KANBAN_ROOT_PATH; with neither, any pseudocron.py counts)"
        ),
    )

    p = sub.add_parser(
        "heartbeat",
        help="last heartbeat in logs/pseudocron.log",
        description="Print the last 'fired (minute=NN)' heartbeat and its age. Exit 0 when one is found, 3 when none.",
    )
    p.add_argument(
        "--kanban-root",
        metavar="PATH",
        default=None,
        help="kanban root whose logs/pseudocron.log is read (default: $PGAI_AGENT_KANBAN_ROOT_PATH)",
    )
    p.add_argument("--log", metavar="FILE", default=None, help="read this log instead of the kanban root's")
    p.add_argument("--since", metavar="ISO", default=None, help="ignore heartbeats before this ISO-8601 time")
    p.add_argument(
        "--format", choices=("text", "json"), default="text", help="output form (default: text key=value lines)"
    )
    p.add_argument("--now", metavar="ISO", default=None, help="the current time, ISO-8601 (default: the clock)")

    p = sub.add_parser(
        "crontab-wake-lines",
        help="kanban wake lines in crontab text",
        description=(
            "Print each kanban wake line of a crontab ('crontab -l' output); with a kanban root, only the "
            "lines whose wake script lies under that root. Exit 0 when there is at least one, 3 when none."
        ),
    )
    _add_common(p, input_help="file holding the crontab text")
    p.add_argument(
        "--kanban-root",
        metavar="PATH",
        default=None,
        help=(
            "kanban root whose wake lines count, a path with spaces included; another root's do not "
            "(default: $PGAI_AGENT_KANBAN_ROOT_PATH; with neither, any root's count)"
        ),
    )

    p = sub.add_parser(
        "crontab-job-lines",
        help="kanban job lines in crontab text, with their line numbers",
        description=(
            "Print '<line number><TAB><line>' for each kanban job line of a crontab ('crontab -l' output): a "
            "line that runs a wake, overwatch-sweep or cleanup script; with a kanban root, only the lines "
            "whose script lies under that root, the root written out, quoted, through $HOME, ~ or a variable "
            "the crontab sets, or changed into with 'cd <root> &&' before a relative scripts/<script>. "
            "Exit 0 when there is at least one, 3 when none."
        ),
    )
    _add_common(p, input_help="file holding the crontab text")
    p.add_argument(
        "--kanban-root",
        metavar="PATH",
        default=None,
        help=(
            "kanban root whose job lines count, a path with spaces included; another root's do not "
            "(default: $PGAI_AGENT_KANBAN_ROOT_PATH; with neither, any root's count)"
        ),
    )

    p = sub.add_parser(
        "crontab-removal-pattern",
        help="grep -E pattern matching a kanban root's job lines in crontab text",
        description=(
            "Print the 'grep -E' pattern matching every job line of a crontab ('crontab -l' output) that "
            "runs this root's wake, overwatch-sweep or cleanup scripts, for 'grep -Ev' to remove; another "
            "root's lines, comments, assignments and other jobs do not match. The crontab text adds any "
            "other spelling its lines use for the root (a symlink). Exit 0."
        ),
    )
    _add_common(p, input_help="file holding the crontab text")
    p.add_argument(
        "--kanban-root",
        metavar="PATH",
        default=None,
        help="kanban root whose job lines the pattern matches (default: $PGAI_AGENT_KANBAN_ROOT_PATH)",
    )

    p = sub.add_parser(
        "scheduler-entries",
        help="pseudocron.cfg and crontab lines that run a root-relative path",
        description=(
            "Print '<source>:<line number>' (source pseudocron.cfg or crontab) for each line of "
            "<root>/pseudocron.cfg naming --path root-relative or absolute, then each crontab job line "
            "naming its absolute path; comments and paths that only share a prefix do not count. "
            "Reads only. Exit 0 when there is at least one, 3 when none."
        ),
    )
    p.add_argument(
        "--path", required=True, metavar="REL", help="path relative to the kanban root, e.g. scripts/cleanup/cleanup.sh"
    )
    p.add_argument(
        "--crontab-file",
        metavar="FILE",
        default=None,
        help="file holding 'crontab -l' output ('-' for stdin; omit for none)",
    )
    p.add_argument(
        "--kanban-root",
        metavar="PATH",
        default=None,
        help="kanban root whose pseudocron.cfg is read (default: $PGAI_AGENT_KANBAN_ROOT_PATH)",
    )
    p.add_argument(
        "--format", choices=("text", "json"), default="text", help="output form (default: text '<source>:<line>' lines)"
    )

    p = sub.add_parser(
        "sessions",
        help="agent sessions, wake drivers and OVERWATCH sweeps running in the container",
        description=(
            "Print one 'role=R task=T pid=P provider=X' line per running agent session, then one "
            "'driver=SCRIPT pid=P' line per running wake driver (wake-batch.sh, wake.sh, wake-now.sh), "
            "then one 'sweep=overwatch-sweep.sh pid=P' line per running OVERWATCH sweep. "
            "Exit 0 when the container is busy (at least one of any kind runs), 3 when it is idle."
        ),
    )
    _add_common(p, input_help="file holding the container's 'ps -eo pid=,args=' output")
    p.add_argument(
        "--kanban-root",
        metavar="PATH",
        default=None,
        help="kanban root holding locks/task-liveness/ (default: $PGAI_AGENT_KANBAN_ROOT_PATH)",
    )

    p = sub.add_parser(
        "status",
        help="the whole container status block",
        description="Print the container status block (or --format json). Exit 0 running with a live scheduler, 3 otherwise, 1 failed state query.",
    )
    _add_common(p, input_help="file holding the 'container inspect' output")
    _add_state_query(p)
    p.add_argument(
        "--ps-file",
        metavar="FILE",
        default=None,
        help="file holding the container's 'ps -eo pid=,args=' output (omit when the container is not running)",
    )
    p.add_argument(
        "--crontab-file", metavar="FILE", default=None, help="file holding the host 'crontab -l' output (omit for none)"
    )
    p.add_argument(
        "--kanban-root",
        metavar="PATH",
        default=None,
        help=(
            "kanban root for the heartbeat log, the agent sessions and the temp root, whose kanban.cfg "
            "[paths] it reads unless PGAI_AGENT_KANBAN_TEMP_DIR is set (default: $PGAI_AGENT_KANBAN_ROOT_PATH)"
        ),
    )
    return parser


def _kanban_root_arg(value: str | None) -> str | None:
    """Return the kanban root a verb reads, or None when there is none.

    An explicit ``--kanban-root`` wins. Otherwise the root comes from the
    canonical resolver (``$PGAI_AGENT_KANBAN_ROOT_PATH``, made absolute);
    when that variable is unset or empty the resolver refuses, and the
    root is None so each verb decides whether it needs one (``heartbeat``
    and ``sessions`` print a usage error, ``status`` reports without it).
    """
    if value:
        return value
    try:
        return str(resolve_kanban_root())
    except RuntimeError:
        return None


def _run(args: argparse.Namespace, parser: argparse.ArgumentParser) -> int:
    now = _parse_time_arg(getattr(args, "now", None), "--now")

    if args.command == "container-state":
        state = _container_state_from_args(args, now)
        _emit(args.format, state.to_dict(), _kv(state.to_dict()))
        return EXIT_YES if state.running else EXIT_NO

    if args.command == "scheduler":
        root = _kanban_root_arg(args.kanban_root)
        pids = [p.pid for p in scheduler_processes(parse_process_table(_read_input(args.input)), root)]
        data = {"scheduler": bool(pids), "pids": pids}
        _emit(args.format, data, _kv(data))
        return EXIT_YES if pids else EXIT_NO

    if args.command == "heartbeat":
        since = _parse_time_arg(args.since, "--since")
        if args.log:
            log_path = pathlib.Path(args.log)
        else:
            root = _kanban_root_arg(args.kanban_root)
            if root is None:
                parser.error("heartbeat needs --log or --kanban-root (or PGAI_AGENT_KANBAN_ROOT_PATH set)")
            log_path = heartbeat_log_path(root)
        hb = read_heartbeat(log_path, now=now, since=since)
        data = {"heartbeat": hb.found, **{k: v for k, v in hb.to_dict().items() if k != "found"}}
        _emit(args.format, data, _kv(data))
        return EXIT_YES if hb.found else EXIT_NO

    if args.command == "crontab-wake-lines":
        lines = crontab_wake_lines(_read_input(args.input), _kanban_root_arg(args.kanban_root))
        _emit(args.format, {"wake_lines": lines}, lines)
        return EXIT_YES if lines else EXIT_NO

    if args.command == "crontab-job-lines":
        text = _read_input(args.input)
        root = _kanban_root_arg(args.kanban_root)
        jobs = [{"line_number": job.number, "line": job.line} for job in _kanban_jobs(text, root, CRONTAB_JOB_SCRIPTS)]
        _emit(args.format, {"job_lines": jobs}, [f"{job['line_number']}\t{job['line']}" for job in jobs])
        return EXIT_YES if jobs else EXIT_NO

    if args.command == "crontab-removal-pattern":
        root = _kanban_root_arg(args.kanban_root)
        if root is None:
            parser.error("crontab-removal-pattern needs --kanban-root (or PGAI_AGENT_KANBAN_ROOT_PATH set)")
        pattern = crontab_removal_pattern(_read_input(args.input), root)
        _emit(args.format, {"pattern": pattern}, [pattern])
        return EXIT_YES

    if args.command == "scheduler-entries":
        root = _kanban_root_arg(args.kanban_root)
        if root is None:
            parser.error("scheduler-entries needs --kanban-root (or PGAI_AGENT_KANBAN_ROOT_PATH set)")
        cfg = pathlib.Path(root) / PSEUDOCRON_SOURCE
        pseudocron_text = cfg.read_text(encoding="utf-8", errors="replace") if cfg.is_file() else ""
        crontab_text = _read_input(args.crontab_file) if args.crontab_file else ""
        entries = scheduler_entries_naming(root, args.path, pseudocron_text=pseudocron_text, crontab_text=crontab_text)
        _emit(
            args.format,
            {"entries": [e.to_dict() for e in entries]},
            [f"{e.source}:{e.line_number}" for e in entries],
        )
        return EXIT_YES if entries else EXIT_NO

    if args.command == "sessions":
        root = _kanban_root_arg(args.kanban_root)
        if root is None:
            parser.error("sessions needs --kanban-root (or PGAI_AGENT_KANBAN_ROOT_PATH set)")
        processes = parse_process_table(_read_input(args.input))
        sessions = list_agent_sessions(root, processes)
        drivers = wake_driver_processes(processes, root)
        sweeps = overwatch_sweep_processes(processes, root)
        text = [f"role={s.role} task={s.task_id} pid={s.pid} provider={s.provider}" for s in sessions]
        text += [f"driver={d.script} pid={d.pid}" for d in drivers]
        text += [f"sweep={w.script} pid={w.pid}" for w in sweeps]
        data = {
            "sessions": [s.to_dict() for s in sessions],
            "wake_drivers": [d.to_dict() for d in drivers],
            "overwatch_sweeps": [w.to_dict() for w in sweeps],
        }
        _emit(args.format, data, text)
        return EXIT_YES if sessions or drivers or sweeps else EXIT_NO

    if args.command == "status":
        state = _container_state_from_args(args, now)
        root = _kanban_root_arg(args.kanban_root)
        report = build_status_report(
            state,
            processes=parse_process_table(_read_optional(args.ps_file)),
            kanban_root=root,
            crontab_text=_read_optional(args.crontab_file),
            now=now,
            scheduler_root=root,
        )
        if args.format == "json":
            print(json.dumps(report.to_dict(), indent=2))
        else:
            print(render_status_text(report))
        return report.exit_code

    parser.print_help()
    return EXIT_USAGE


def main(argv: list[str] | None = None) -> int:
    """CLI entry point; returns the exit code (see the module docstring)."""
    parser = _parser()
    args = parser.parse_args(argv)
    try:
        return _run(args, parser)
    except argparse.ArgumentTypeError as exc:
        parser.error(str(exc))
    except ContainerQueryError as exc:
        print(f"lifecycle: {exc}", file=sys.stderr)
        return EXIT_ERROR
    except OSError as exc:
        print(f"lifecycle: cannot read input: {exc}", file=sys.stderr)
        return EXIT_ERROR
    return EXIT_ERROR  # unreachable: parser.error exits


if __name__ == "__main__":
    sys.exit(main())
