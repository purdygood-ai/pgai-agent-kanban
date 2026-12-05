#!/usr/bin/env python3
"""
detached_run.py — start a long command detached, then wait on it in bounded calls.

A command that runs for many minutes inside one tool call holds the caller
for that whole time. This module starts the command in the background,
fully detached from the caller, and lets the caller wait on it in calls
that each end after a bounded number of seconds.

Usage:
    python3 -m pgai_agent_kanban.lib.detached_run --base DIR start [--name N] [--wait]
        [--seconds S] [--lines L] -- COMMAND [ARG...]
    python3 -m pgai_agent_kanban.lib.detached_run --base DIR wait NAME [--seconds S] [--lines L]
    python3 -m pgai_agent_kanban.lib.detached_run --base DIR status NAME
    python3 -m pgai_agent_kanban.lib.detached_run --base DIR tail NAME [--lines L]
    python3 -m pgai_agent_kanban.lib.detached_run --base DIR stop NAME [--grace S]

--base DIR (required by every form) is the directory the job directories
live under: the project temp dir, which the caller resolves (the bash
entry passes the resolved value; this module has no resolver for it).

Forms:
  start   Start COMMAND (everything after --) detached and print the state
          line. With --wait it then waits exactly as wait does. A name that
          is still running is refused (exit 65); the directory of a
          finished, stopped or lost job of that name is replaced.
  wait    Return as soon as the job ends, or after the wait bound. Running:
          print the state line and the newest output line. Finished,
          stopped or lost: print the state line and the last L lines.
  status  Print the state line.
  tail    Print the last L lines of the job's output.
  stop    When the job is alive: write stopped, send SIGTERM to the job's
          process group, SIGKILL after the grace, then stop every process
          still carrying the job's PGAI_DETACHED_RUN value -- what left the
          group, such as a child in a session of its own -- through
          python3 -m pgai_agent_kanban.lib.process_reap --env (SIGTERM, then
          SIGKILL after the same grace). A job that has already ended is not
          signalled. Then print the state line.

Options:
  --name N     Job name: letters, digits, '.', '_', '-', at most 40
               characters. Default: generated as r<N>, unique within the task.
  --wait       (start) Wait after starting, exactly as wait does.
  --seconds S  Wait bound in seconds, a whole number from 1 to 3600
               (default 110, which returns inside a 120-second tool timeout).
  --lines L    Lines printed from the end of the output, a whole number from
               1 to 400 (default 60).
  --grace S    (stop) Seconds from SIGTERM to SIGKILL, a whole number from 0
               to 120 (default 10).

Job directory: DIR/detached/TASK/NAME/, where TASK is $PGAI_TASK_ID, or
no-task-UID (the caller's numeric uid) when that is unset. It holds:
  command     the command line, shell-quoted
  pgid        the job's process group id and its leader's /proc start time
  supervisor  the supervisor's pid and /proc start time
  started     epoch seconds when the job started
  output.log  the command's stdout and stderr together
  exit        written atomically when the command ends: its exit status, or
              128 plus the signal number that ended it
  stopped     epoch seconds, written by stop before it signals the job

How start detaches: it double-forks a supervisor into a session of its own.
The supervisor closes every descriptor it inherited, keeps the caller's
working directory, and runs COMMAND in a process group of its own with
/dev/null as stdin and output.log as stdout and stderr; it waits for the
command and writes exit. start returns as soon as pgid is written, and no
descriptor of the caller's stays open in the job, so a reader of start's
output sees end-of-file at once. The command's environment is the
caller's, unchanged, plus PGAI_DETACHED_RUN set to a value unique to the
job. A caller that runs this module through a wrapper which changes the
environment first (as the bash entry does, to give the module its own
PYTHONPATH) passes the environment it started with instead: an env -0
snapshot on an open descriptor, named by PGAI_DETACHED_CALLER_ENV_FD. That
variable is never part of the job's environment; a value that is not a
readable descriptor prints one warning line and the job gets this
process's environment. wait only polls (at most every 0.5 s); it is not
the job's parent.

Deadline outside a dispatch: a job started with PGAI_AGENT_RUN_ID unset or
empty has no end-of-run reap to stop it, so its supervisor stops it once
it has run [wake] max_task_seconds: SIGTERM to the job's process group,
SIGKILL after 10 s, then every process still carrying the job's
PGAI_DETACHED_RUN value is stopped as stop does (a reap that cannot run
or leaves one running says so in output.log), and only then exit is
written, as for any signal (143 or 137; the state line reads finished). The value is read at start from kanban.cfg
under $PGAI_AGENT_KANBAN_ROOT_PATH (no root set: no file is read): unset
or blank means 5400 seconds, 0 means no deadline, and any other value that
is not a whole number prints one warning line and uses 5400. A job started
with PGAI_AGENT_RUN_ID set is never stopped by its supervisor.

A recorded pid counts as alive only while its /proc start time still
matches the recorded one, so a reused pid is never taken for the job.

State line (one line):
  run NAME: running elapsed=Ss log=PATH
  run NAME: finished exit=N elapsed=Ss log=PATH
  run NAME: stopped exit=N elapsed=Ss log=PATH
  run NAME: lost log=PATH       (no exit, and neither the supervisor nor the
                                 job's group leader is alive)

Output bounds: every printed line is cut at 500 characters, and one call
prints at most 24 KB; when the requested lines do not fit, the newest that
fit are printed.

Exit status:
  wait, status, start,  0 while the job is running (a wait that reaches its
  stop                  bound is a normal exit 0); the command's own exit
                        status once it finished or was stopped; 67 when lost
  tail                  0
  runner errors         64 usage error, 65 the name is already running,
                        66 no job of that name, 71 the job directory or the
                        supervisor could not be created, or stopped could
                        not be written
A command can itself exit 64 to 71: the state line, not the exit code,
tells a runner error from the command's own status. Every runner error
prints an error/message/remedy block on stderr. --help prints this text
and exits 0.
"""

from __future__ import annotations

import argparse
import dataclasses
import os
import pathlib
import re
import select
import shlex
import shutil
import signal
import subprocess
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from typing import NoReturn, TextIO

# Started by file path (python3 .../lib/detached_run.py) there is no parent
# package: put the package root this file sits in -- the directory holding
# pgai_agent_kanban/ -- at the front of sys.path so any package import
# resolves from the same tree, never another. Imported as a package member,
# sys.path is left untouched.
if not __package__:
    _OWN_PACKAGE_ROOT = str(pathlib.Path(__file__).resolve().parents[2])
    if _OWN_PACKAGE_ROOT not in sys.path:
        sys.path.insert(0, _OWN_PACKAGE_ROOT)

from pgai_agent_kanban.env import resolve_kanban_root_or_default  # noqa: E402
from pgai_agent_kanban.lib.atomic_write import atomic_write  # noqa: E402
from pgai_agent_kanban.lib.error_contract import emit_error_contract, module_file_command  # noqa: E402
from pgai_agent_kanban.lib.ini import read_line_value  # noqa: E402
from pgai_agent_kanban.lib.process_reap import _is_running, _stat_fields  # noqa: E402
from pgai_agent_kanban.lib.text import one_line  # noqa: E402
from pgai_agent_kanban.lib.wake_budget import MAX_TASK_SECONDS_DEFAULT  # noqa: E402

__all__ = [
    "DEFAULT_GRACE_SECONDS",
    "DEFAULT_LINES",
    "DEFAULT_WAIT_SECONDS",
    "ENV_CALLER_ENV_FD",
    "ENV_RUN_ID",
    "EXIT_LOST",
    "EXIT_NAME_RUNNING",
    "EXIT_OK",
    "EXIT_OS_ERROR",
    "EXIT_UNKNOWN_NAME",
    "EXIT_USAGE",
    "JobState",
    "MAX_GRACE_SECONDS",
    "SUPERVISOR_KILL_GRACE_SECONDS",
    "configured_max_task_seconds",
    "ended_at",
    "job_alive",
    "job_dir",
    "job_environment",
    "jobs_root",
    "main",
    "name_problem",
    "newest_line",
    "read_state",
    "run_id",
    "started_at",
    "stop_job",
    "supervisor_deadline",
    "tail_lines",
    "task_dir_name",
    "wait_for",
]

EXIT_OK = 0
EXIT_USAGE = 64
EXIT_NAME_RUNNING = 65
EXIT_UNKNOWN_NAME = 66
EXIT_LOST = 67
EXIT_OS_ERROR = 71

DEFAULT_WAIT_SECONDS = 110
MAX_WAIT_SECONDS = 3600
DEFAULT_LINES = 60
MAX_LINES = 400
NAME_MAX_CHARS = 40
LINE_MAX_CHARS = 500
OUTPUT_MAX_BYTES = 24 * 1024
POLL_SECONDS = 0.5
DEFAULT_GRACE_SECONDS = 10
MAX_GRACE_SECONDS = 120
#: Seconds the supervisor waits after SIGTERM before SIGKILL when it stops a
#: job that reached its deadline.
SUPERVISOR_KILL_GRACE_SECONDS = 10

#: Environment variable every job's command carries, set to the job's run id.
ENV_RUN_ID = "PGAI_DETACHED_RUN"
#: The dispatch's run id; a job started without it gets a supervisor deadline.
ENV_AGENT_RUN_ID = "PGAI_AGENT_RUN_ID"
#: The descriptor holding the caller's ``env -0`` snapshot, which start gives
#: the job instead of this process's own environment.
ENV_CALLER_ENV_FD = "PGAI_DETACHED_CALLER_ENV_FD"

STATE_RUNNING = "running"
STATE_FINISHED = "finished"
STATE_STOPPED = "stopped"
STATE_LOST = "lost"

FILE_COMMAND = "command"
FILE_PGID = "pgid"
FILE_SUPERVISOR = "supervisor"
FILE_STARTED = "started"
FILE_LOG = "output.log"
FILE_EXIT = "exit"
FILE_STOPPED = "stopped"

_PROG = "python3 -m pgai_agent_kanban.lib.detached_run"
_WRITE_PREFIX = ".detached_run_tmp_"
_NAME_RE = re.compile(r"[A-Za-z0-9._-]+")
_GENERATED_NAME_RE = re.compile(r"r([0-9]+)")
_TASK_UNSAFE_RE = re.compile(r"[^A-Za-z0-9._-]")
_WHOLE_NUMBER_RE = re.compile(r"\s*([0-9]+)\s*")
# How long start waits for the supervisor to report that pgid is written.
_READY_TIMEOUT_SECONDS = 30.0
# Exit statuses for a command that could not be executed, as a shell reports them.
_EXIT_NOT_FOUND = 127
_EXIT_NOT_EXECUTABLE = 126
# Furthest back from the end of output.log a tail read reaches.
_TAIL_WINDOW_BYTES = 4 * 1024 * 1024
_TAIL_BLOCK_BYTES = 64 * 1024
# How often a group being stopped is checked for members left.
_GROUP_POLL_SECONDS = 0.1
# How long a group is watched for its members' exit after SIGKILL.
_KILL_SETTLE_SECONDS = 5.0
# How long stop waits for the supervisor to write exit once the group is gone.
_EXIT_SETTLE_SECONDS = 10.0
# Added to process_reap's own two grace periods to bound its whole run.
_REAP_SLACK_SECONDS = 60
_PROCESS_REAP = pathlib.Path(__file__).resolve().with_name("process_reap.py")


# ---------------------------------------------------------------------------
# Job directory layout
# ---------------------------------------------------------------------------


def task_dir_name(environ: Mapping[str, str]) -> str:
    """The job directory's task component: ``$PGAI_TASK_ID``, else ``no-task-<uid>``.

    Characters other than letters, digits, ``.``, ``_`` and ``-`` become
    ``_`` so the value is always one path component.
    """
    task = (environ.get("PGAI_TASK_ID") or "").strip()
    if not task:
        return f"no-task-{os.getuid()}"
    safe = _TASK_UNSAFE_RE.sub("_", task)
    return safe if safe not in (".", "..") else safe.replace(".", "_")


def jobs_root(base: str | os.PathLike[str], environ: Mapping[str, str]) -> pathlib.Path:
    """``<base>/detached/<task>``: the directory holding this task's job directories."""
    return pathlib.Path(os.path.abspath(base)) / "detached" / task_dir_name(environ)


def job_dir(base: str | os.PathLike[str], name: str, environ: Mapping[str, str]) -> pathlib.Path:
    """``<base>/detached/<task>/<name>``."""
    return jobs_root(base, environ) / name


def name_problem(name: str) -> str | None:
    """Why *name* is not a valid job name, or None when it is."""
    if not _NAME_RE.fullmatch(name):
        return f"job name {name!r} may hold only letters, digits, '.', '_' and '-'"
    if len(name) > NAME_MAX_CHARS:
        return f"job name {name!r} is {len(name)} characters; the most is {NAME_MAX_CHARS}"
    if name in (".", ".."):
        return f"job name {name!r} names a directory, not a job"
    return None


def run_id(task: str, name: str, supervisor_pid: int, supervisor_start: str) -> str:
    """The ``PGAI_DETACHED_RUN`` value of one job: unique among live processes."""
    return f"{task}/{name}/{supervisor_pid}.{supervisor_start}"


# ---------------------------------------------------------------------------
# The job's environment
# ---------------------------------------------------------------------------


def _parse_env_snapshot(data: bytes) -> dict[str, str]:
    """``env -0`` output as a mapping; an entry with no ``=`` or an empty name is skipped."""
    environment = {}
    for entry in data.split(b"\0"):
        name, sep, value = entry.partition(b"=")
        if sep and name:
            environment[os.fsdecode(name)] = os.fsdecode(value)
    return environment


def job_environment(environ: Mapping[str, str], *, warn: TextIO | None = None) -> dict[str, str]:
    """The environment a started job gets, before ``PGAI_DETACHED_RUN`` is added.

    With ``PGAI_DETACHED_CALLER_ENV_FD`` set in *environ*, the caller's
    ``env -0`` snapshot read to end-of-file from that descriptor, which is
    then closed. Without it, *environ* itself. Either way the variable is
    not in the result. A value that is not a readable descriptor prints one
    warning line on *warn* (stderr when None) and falls back to *environ*:
    the job still runs, so nothing is refused.
    """
    raw = environ.get(ENV_CALLER_ENV_FD)
    own = {name: value for name, value in environ.items() if name != ENV_CALLER_ENV_FD}
    if raw is None:
        return own
    problem = None
    match = _WHOLE_NUMBER_RE.fullmatch(raw)
    if not match:
        problem = "not a descriptor number"
    else:
        try:
            with open(int(match.group(1)), "rb", closefd=True) as snapshot:
                return _parse_env_snapshot(snapshot.read())
        except (OSError, ValueError) as exc:
            problem = getattr(exc, "strerror", None) or str(exc)
    stream = warn if warn is not None else sys.stderr
    stream.write(
        f"detached_run: warning: {ENV_CALLER_ENV_FD}={one_line(raw)!r} cannot be read ({one_line(problem)});"
        " the job gets this process's environment instead of the caller's\n"
    )
    return own


# ---------------------------------------------------------------------------
# The supervisor's deadline for a job started outside a dispatch
# ---------------------------------------------------------------------------


def configured_max_task_seconds(cfg: str | os.PathLike[str], *, warn: TextIO | None = None) -> int:
    """``[wake] max_task_seconds`` from the kanban.cfg at *cfg*, read as the wake reads it.

    An absent file, section or key, or a blank value, is the wake's default
    (5400). ``0`` is returned as 0: the bound is disabled. A value that is
    not a whole number prints one warning line on *warn* (stderr when None)
    and is read as the default; nothing is refused, since a job can run
    whatever the deadline.
    """
    raw = read_line_value(cfg, "wake", "max_task_seconds")
    if raw is None or not raw.strip():
        return MAX_TASK_SECONDS_DEFAULT
    match = _WHOLE_NUMBER_RE.fullmatch(raw)
    if match:
        return int(match.group(1))
    stream = warn if warn is not None else sys.stderr
    stream.write(
        f"detached_run: warning: [wake] max_task_seconds in {cfg} is {one_line(raw)!r}, not a whole number;"
        f" the supervisor's deadline uses the default {MAX_TASK_SECONDS_DEFAULT} s\n"
    )
    return MAX_TASK_SECONDS_DEFAULT


def supervisor_deadline(environ: Mapping[str, str], *, warn: TextIO | None = None) -> int | None:
    """Seconds after which the supervisor stops the job, or None for no deadline.

    A job started inside a dispatch (``PGAI_AGENT_RUN_ID`` set and not
    blank) is stopped by the dispatch's end-of-run reap, so it gets none.
    Otherwise the deadline is ``[wake] max_task_seconds`` from kanban.cfg
    under the kanban root (``PGAI_AGENT_KANBAN_ROOT_PATH``); a configured 0
    means no deadline. With no root set there is no kanban.cfg to read, so
    the deadline is the wake's default, as for an absent key.
    """
    if (environ.get(ENV_AGENT_RUN_ID) or "").strip():
        return None
    try:
        root = resolve_kanban_root_or_default(environ.get("PGAI_AGENT_KANBAN_ROOT_PATH") or None)
    except RuntimeError:
        return MAX_TASK_SECONDS_DEFAULT
    seconds = configured_max_task_seconds(root / "kanban.cfg", warn=warn)
    return seconds if seconds > 0 else None


# ---------------------------------------------------------------------------
# Ending a job's process group
# ---------------------------------------------------------------------------


def _signal_group(pgid: int, signum: int) -> bool:
    """Send *signum* to group *pgid*; False when the group has no member left.

    Signal 0 only asks whether a member is left. A member that is an
    unreaped zombie still counts, so the job's parent must reap it while
    it waits (the ``reap`` hook of :func:`_end_group`).
    """
    try:
        os.killpg(pgid, signum)
    except (ProcessLookupError, PermissionError):
        return False
    return True


def _group_left(pgid: int, seconds: float, reap: Callable[[], object]) -> bool:
    """Wait up to *seconds* for group *pgid* to empty; True when members are still left."""
    deadline = time.monotonic() + seconds
    while True:
        reap()
        if not _signal_group(pgid, 0):
            return False
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return True
        time.sleep(min(_GROUP_POLL_SECONDS, remaining))


def _end_group(pgid: int, grace: float, reap: Callable[[], object] = lambda: None) -> None:
    """SIGTERM process group *pgid*, then SIGKILL whatever is left after *grace* seconds.

    Returns once the group is empty, or once it has been watched for a few
    seconds after SIGKILL. *reap* is called on every check: the job's
    parent passes its own reaping poll so its child's zombie does not keep
    the group counted as alive.
    """
    if not _signal_group(pgid, signal.SIGTERM):
        return
    if _group_left(pgid, grace, reap):
        _signal_group(pgid, signal.SIGKILL)
        _group_left(pgid, _KILL_SETTLE_SECONDS, reap)


def _exited_within(proc: subprocess.Popen, seconds: float) -> bool:
    """Block up to *seconds* for *proc* to exit, without polling where Linux allows; True when it has."""
    try:
        pidfd = os.pidfd_open(proc.pid)
    except (AttributeError, OSError):
        pidfd = -1
    if pidfd >= 0:
        try:
            select.select([pidfd], [], [], seconds)
        finally:
            os.close(pidfd)
        return proc.poll() is not None
    deadline = time.monotonic() + seconds
    while proc.poll() is None:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False
        time.sleep(min(1.0, remaining))
    return True


def _wait_with_deadline(
    proc: subprocess.Popen, deadline: int | None, reap_left: Callable[[], object] = lambda: None
) -> int:
    """Wait for *proc* and return its returncode.

    Past *deadline* seconds its group is ended first, and then *reap_left*
    is called to stop what left the group -- a child in a session or group
    of its own -- so nothing of the job outlives the return.
    """
    if deadline is not None and not _exited_within(proc, deadline):
        _end_group(proc.pid, SUPERVISOR_KILL_GRACE_SECONDS, reap=proc.poll)
        reap_left()
    return proc.wait()


# ---------------------------------------------------------------------------
# Reading a job's state
# ---------------------------------------------------------------------------


@dataclasses.dataclass(frozen=True)
class JobState:
    """What a job directory says about its job.

    Attributes:
        name:      The job's name (its directory's name).
        state:     ``running``, ``finished``, ``stopped`` or ``lost``.
        log:       Path of the job's ``output.log``.
        elapsed:   Whole seconds run so far (running) or in total (finished,
                   stopped); None when lost.
        exit_code: The command's exit status once finished or stopped, else None.
    """

    name: str
    state: str
    log: pathlib.Path
    elapsed: int | None = None
    exit_code: int | None = None

    def line(self) -> str:
        """The one-line state line."""
        if self.state == STATE_LOST:
            return f"run {self.name}: lost log={self.log}"
        elapsed = f"elapsed={self.elapsed or 0}s"
        if self.state == STATE_RUNNING:
            return f"run {self.name}: running {elapsed} log={self.log}"
        return f"run {self.name}: {self.state} exit={self.exit_code} {elapsed} log={self.log}"

    def exit_status(self) -> int:
        """The status ``wait`` and ``status`` exit with for this state."""
        if self.state == STATE_RUNNING:
            return EXIT_OK
        if self.state == STATE_LOST:
            return EXIT_LOST
        return self.exit_code if self.exit_code is not None else EXIT_LOST


def _read_int(path: pathlib.Path) -> int | None:
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    match = re.fullmatch(r"\s*(-?[0-9]+)\s*", text)
    return int(match.group(1)) if match else None


def _read_process_record(path: pathlib.Path) -> tuple[int, str] | None:
    """``(pid, start time)`` from a ``pid start-time`` file, or None."""
    try:
        parts = path.read_text(encoding="utf-8", errors="replace").split()
    except OSError:
        return None
    if len(parts) < 2 or not (parts[0].isdigit() and parts[1].isdigit()):
        return None
    return int(parts[0]), parts[1]


def _recorded_alive(path: pathlib.Path) -> bool:
    """True while the process a record file names still runs with the recorded start time."""
    record = _read_process_record(path)
    return record is not None and record[0] > 1 and _is_running(*record)


def job_alive(job: pathlib.Path) -> bool:
    """True while the job's supervisor or its process group leader still runs.

    Each counts only while its ``/proc`` start time matches the one recorded
    in ``supervisor`` or ``pgid``, so a reused pid is never taken for the job.
    """
    return _recorded_alive(job / FILE_SUPERVISOR) or _recorded_alive(job / FILE_PGID)


def started_at(job: pathlib.Path) -> int | None:
    """The epoch seconds the job's ``started`` file records, or None when it is missing or unreadable."""
    return _read_int(job / FILE_STARTED)


def ended_at(job: pathlib.Path) -> float | None:
    """The modification time of the job's ``exit`` file, or None while it holds no exit status."""
    if _read_int(job / FILE_EXIT) is None:
        return None
    try:
        return (job / FILE_EXIT).stat().st_mtime
    except OSError:
        return None


def _start_time(pid: int) -> str:
    """*pid*'s start time in clock ticks since boot (``/proc/<pid>/stat`` field 22), or ``0``."""
    fields = _stat_fields(pid)
    return fields[19] if fields else "0"


def read_state(job: pathlib.Path, *, now: Callable[[], float] = time.time) -> JobState | None:
    """The state of the job whose directory is *job*, or None when there is no such directory."""
    if not job.is_dir():
        return None
    log = job / FILE_LOG
    started = started_at(job)
    for attempt in range(2):
        exit_code = _read_int(job / FILE_EXIT)
        if exit_code is not None:
            try:
                ended = (job / FILE_EXIT).stat().st_mtime
            except OSError:
                ended = now()
            elapsed = max(0, int(ended - started)) if started is not None else None
            state = STATE_STOPPED if (job / FILE_STOPPED).exists() else STATE_FINISHED
            return JobState(job.name, state, log, elapsed, exit_code)
        if attempt == 0 and job_alive(job):
            elapsed = max(0, int(now() - started)) if started is not None else None
            return JobState(job.name, STATE_RUNNING, log, elapsed)
        # Neither process is alive. Read exit once more: a supervisor that
        # wrote it and exited between the two reads above has finished.
    return JobState(job.name, STATE_LOST, log)


def wait_for(
    job: pathlib.Path,
    seconds: float,
    *,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> JobState | None:
    """Poll *job* until it is no longer running or *seconds* pass; return its last state.

    Polls at most every 0.5 s. None when the job directory has gone.
    """
    deadline = clock() + seconds
    while True:
        state = read_state(job)
        if state is None or state.state != STATE_RUNNING:
            return state
        remaining = deadline - clock()
        if remaining <= 0:
            return state
        sleep(min(POLL_SECONDS, remaining))


# ---------------------------------------------------------------------------
# Reading output
# ---------------------------------------------------------------------------


def tail_lines(log: pathlib.Path, count: int) -> list[str]:
    """The last *count* lines of *log* (fewer when it has fewer), oldest first.

    Reads back from the end of the file no further than it must, and never
    more than 4 MB: a line that starts further back is returned from where
    the read began. A missing log has no lines.
    """
    if count <= 0:
        return []
    try:
        with open(log, "rb") as handle:
            size = handle.seek(0, os.SEEK_END)
            position, data = size, b""
            while position > 0 and data.count(b"\n") <= count and size - position < _TAIL_WINDOW_BYTES:
                step = min(_TAIL_BLOCK_BYTES, position)
                position -= step
                handle.seek(position)
                data = handle.read(step) + data
    except FileNotFoundError:
        return []
    lines = data.split(b"\n")
    if lines and lines[-1] == b"":
        lines.pop()
    return [raw.decode("utf-8", "replace").rstrip("\r") for raw in lines[-count:]]


def newest_line(log: pathlib.Path) -> str | None:
    """The newest non-blank output line, or None when there is none yet.

    A line redrawn with carriage returns (a progress bar) reads as its
    last drawn segment.
    """
    for line in reversed(tail_lines(log, 20)):
        segments = [part for part in line.split("\r") if part.strip()]
        if segments:
            return segments[-1]
    return None


class _BoundedOutput:
    """Prints lines cut at 500 characters, at most 24 KB in all, to one stream."""

    def __init__(self, stream: TextIO, limit: int = OUTPUT_MAX_BYTES) -> None:
        self._stream = stream
        self._remaining = limit

    @staticmethod
    def _text(line: str) -> str:
        return line[:LINE_MAX_CHARS] + "\n"

    def line(self, line: str) -> None:
        """Print *line* when it fits in what is left of the budget."""
        text = self._text(line)
        size = len(text.encode("utf-8", "replace"))
        if size <= self._remaining:
            self._stream.write(text)
            self._remaining -= size

    def lines(self, lines: Sequence[str]) -> None:
        """Print the newest of *lines* that fit in what is left of the budget, oldest first."""
        chosen: list[str] = []
        for line in reversed(lines):
            text = self._text(line)
            size = len(text.encode("utf-8", "replace"))
            if size > self._remaining:
                break
            chosen.append(text)
            self._remaining -= size
        self._stream.write("".join(reversed(chosen)))


# ---------------------------------------------------------------------------
# Starting a job
# ---------------------------------------------------------------------------


def _remove_job_dir(path: pathlib.Path) -> None:
    """Move *path* aside, then delete it; a path already gone is fine."""
    aside = path.with_name(f".{path.name}.replaced.{os.getpid()}")
    try:
        os.rename(path, aside)
    except FileNotFoundError:
        return
    if aside.is_dir() and not aside.is_symlink():
        shutil.rmtree(aside, ignore_errors=True)
    else:
        aside.unlink(missing_ok=True)


def _claim_generated_name(jobs: pathlib.Path) -> str:
    """Create the next ``r<N>`` job directory under *jobs* and return its name."""
    taken = (int(m.group(1)) for entry in os.listdir(jobs) if (m := _GENERATED_NAME_RE.fullmatch(entry)))
    number = max(taken, default=0) + 1
    while True:
        name = f"r{number}"
        try:
            (jobs / name).mkdir()
            return name
        except FileExistsError:
            number += 1


def _close_inherited_descriptors(keep: int) -> None:
    """Close every descriptor but *keep*, then put /dev/null on 0, 1 and 2."""
    try:
        descriptors = [int(entry) for entry in os.listdir("/proc/self/fd")]
    except OSError:
        descriptors = list(range(min(os.sysconf("SC_OPEN_MAX"), 65536)))
    for fd in descriptors:
        if fd != keep:
            try:
                os.close(fd)
            except OSError:
                pass
    devnull = os.open(os.devnull, os.O_RDWR)
    for fd in (0, 1, 2):
        if fd != devnull:
            os.dup2(devnull, fd)
    if devnull > 2:
        os.close(devnull)


def _status_from_returncode(returncode: int) -> int:
    """A command's exit status as a shell reports it: 128 plus the signal for a signalled one."""
    return 128 - returncode if returncode < 0 else returncode


def _signal_ready(fd: int) -> None:
    try:
        os.write(fd, b"1")
    except OSError:
        pass
    try:
        os.close(fd)
    except OSError:
        pass


def _reap_left_at_deadline(job: pathlib.Path) -> None:
    """Stop what left the group of a job its deadline ended; warnings go to its output.log."""
    with open(job / FILE_LOG, "a", encoding="utf-8", errors="replace") as warn:
        _reap_left_group(job, SUPERVISOR_KILL_GRACE_SECONDS, warn, form="deadline")


def _supervise(
    job: pathlib.Path,
    argv: Sequence[str],
    task: str,
    ready_fd: int,
    deadline: int | None,
    environment: Mapping[str, str],
) -> NoReturn:
    """Run *argv* as the job, write ``exit`` when it ends, and exit. Runs in the supervisor.

    The job's environment is *environment* plus ``PGAI_DETACHED_RUN``. With
    a *deadline* (seconds), a job still running when it passes has its
    group ended (SIGTERM, SIGKILL after 10 s) and then every process still
    carrying its ``PGAI_DETACHED_RUN`` value stopped; exit then holds the
    signal's status like any other.
    """
    log_fd = -1
    try:
        _close_inherited_descriptors(keep=ready_fd)
        own_pid = os.getpid()
        own_start = _start_time(own_pid)
        atomic_write(job / FILE_SUPERVISOR, f"{own_pid} {own_start}\n", prefix=_WRITE_PREFIX)
        job_env = dict(environment)
        job_env[ENV_RUN_ID] = run_id(task, job.name, own_pid, own_start)
        log_fd = os.open(job / FILE_LOG, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        try:
            proc = subprocess.Popen(  # noqa: S603 -- argv is the caller's own command line
                list(argv),
                stdin=subprocess.DEVNULL,
                stdout=log_fd,
                stderr=subprocess.STDOUT,
                env=job_env,
                process_group=0,
                close_fds=True,
            )
        except OSError as exc:
            reason = exc.strerror or str(exc)
            os.write(log_fd, f"detached_run: cannot run {argv[0]}: {reason}\n".encode("utf-8", "replace"))
            status = _EXIT_NOT_FOUND if isinstance(exc, FileNotFoundError) else _EXIT_NOT_EXECUTABLE
            atomic_write(job / FILE_EXIT, f"{status}\n", prefix=_WRITE_PREFIX)
            _signal_ready(ready_fd)
            os._exit(0)
        os.close(log_fd)
        log_fd = -1
        atomic_write(job / FILE_PGID, f"{proc.pid} {_start_time(proc.pid)}\n", prefix=_WRITE_PREFIX)
        _signal_ready(ready_fd)
        returncode = _wait_with_deadline(proc, deadline, reap_left=lambda: _reap_left_at_deadline(job))
        atomic_write(job / FILE_EXIT, f"{_status_from_returncode(returncode)}\n", prefix=_WRITE_PREFIX)
    except BaseException as exc:  # noqa: BLE001 -- the supervisor has no caller to raise to
        # The job's own output is the only channel left; say what stopped it there.
        try:
            fd = log_fd if log_fd >= 0 else os.open(job / FILE_LOG, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
            os.write(fd, f"detached_run: supervisor stopped: {exc!r}\n".encode("utf-8", "replace"))
        except OSError:
            pass
    finally:
        os._exit(0)


def _spawn_supervisor(
    job: pathlib.Path, argv: Sequence[str], task: str, deadline: int | None, environment: Mapping[str, str]
) -> None:
    """Double-fork the supervisor into a session of its own; return once pgid is written.

    The supervisor reports readiness by writing one byte on a pipe and
    closing it; a supervisor that dies first closes it too, so the wait
    ends either way (and after 30 s at the outside).
    """
    read_fd, write_fd = os.pipe()
    sys.stdout.flush()
    sys.stderr.flush()
    first = os.fork()
    if first == 0:
        try:
            os.close(read_fd)
            os.setsid()
            if os.fork() == 0:
                _supervise(job, argv, task, write_fd, deadline, environment)
        finally:
            os._exit(0)
    os.close(write_fd)
    try:
        os.waitpid(first, 0)
        deadline = time.monotonic() + _READY_TIMEOUT_SECONDS
        while (remaining := deadline - time.monotonic()) > 0:
            readable, _w, _x = select.select([read_fd], [], [], remaining)
            if readable:
                os.read(read_fd, 1)
                break
    finally:
        os.close(read_fd)


def _prepare_job_dir(jobs: pathlib.Path, name: str | None) -> tuple[str, JobState | None]:
    """Create the job directory and return ``(name, None)``, or ``(name, state)`` of a running job.

    A finished, stopped or lost job of the same name is replaced.
    """
    jobs.mkdir(parents=True, exist_ok=True)
    if name is None:
        return _claim_generated_name(jobs), None
    path = jobs / name
    existing = read_state(path)
    if existing is not None and existing.state == STATE_RUNNING:
        return name, existing
    if existing is not None or os.path.lexists(path):
        _remove_job_dir(path)
    try:
        path.mkdir()
    except FileExistsError:
        # Another start claimed the name between the check and the mkdir.
        return name, read_state(path) or JobState(name, STATE_RUNNING, path / FILE_LOG)
    return name, None


def _start(
    jobs: pathlib.Path,
    name: str,
    argv: Sequence[str],
    task: str,
    deadline: int | None,
    environment: Mapping[str, str],
) -> JobState:
    path = jobs / name
    atomic_write(path / FILE_COMMAND, shlex.join(argv) + "\n", prefix=_WRITE_PREFIX)
    atomic_write(path / FILE_STARTED, f"{int(time.time())}\n", prefix=_WRITE_PREFIX)
    (path / FILE_LOG).touch()
    _spawn_supervisor(path, argv, task, deadline, environment)
    return read_state(path) or JobState(name, STATE_LOST, path / FILE_LOG)


# ---------------------------------------------------------------------------
# Stopping a job
# ---------------------------------------------------------------------------


def _reap_left_group(job: pathlib.Path, grace: int, warn: TextIO, *, form: str = "stop") -> None:
    """Stop every process still carrying the job's ``PGAI_DETACHED_RUN`` value.

    Runs ``process_reap --env`` from this module's own tree. A reap that
    cannot run or leaves a process running is narrated as one line on
    *warn*, naming *form* (what ended the group): the job's group is
    already ended, so nothing is refused.
    """
    supervisor = _read_process_record(job / FILE_SUPERVISOR)
    if supervisor is None:
        warn.write(f"detached_run: warning: {form}: no readable supervisor record in {job}; nothing was reaped by env\n")
        return
    entry = f"{ENV_RUN_ID}={run_id(job.parent.name, job.name, *supervisor)}"
    reap_grace = max(1, grace)
    command = [sys.executable, str(_PROCESS_REAP), "--env", entry, "--grace", str(reap_grace)]
    try:
        proc = subprocess.run(  # noqa: S603 -- a fixed module of this tree
            command,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=2 * reap_grace + _REAP_SLACK_SECONDS,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        warn.write(f"detached_run: warning: {form}: {shlex.join(command)} did not complete: {one_line(str(exc))}\n")
        return
    if proc.returncode != 0:
        detail = next((line for line in (proc.stderr + proc.stdout).splitlines() if line.strip()), "no output")
        warn.write(
            f"detached_run: warning: {form}: {shlex.join(command)} exited {proc.returncode}: {one_line(detail)}\n"
        )


def stop_job(job: pathlib.Path, grace: int, *, warn: TextIO | None = None) -> JobState | None:
    """Stop the job whose directory is *job*; return its state afterwards (None when absent).

    Only a job whose group leader is alive (same pid and start time as
    recorded) is signalled: ``stopped`` is written first, the group gets
    SIGTERM, SIGKILL after *grace* seconds, and then every process still
    carrying the job's ``PGAI_DETACHED_RUN`` value is reaped. A job that has
    already ended -- finished, stopped or lost -- is left alone, and so is
    whatever process now stands at its old group id.
    """
    stream = warn if warn is not None else sys.stderr
    state = read_state(job)
    if state is None or state.state != STATE_RUNNING:
        return state
    leader = _read_process_record(job / FILE_PGID)
    if leader is not None and leader[0] > 1 and _is_running(*leader):
        atomic_write(job / FILE_STOPPED, f"{int(time.time())}\n", prefix=_WRITE_PREFIX)
        _end_group(leader[0], grace)
        _reap_left_group(job, grace, stream)
    # The supervisor writes exit once its child is reaped; give it a moment.
    return wait_for(job, _EXIT_SETTLE_SECONDS)


# ---------------------------------------------------------------------------
# Command line
# ---------------------------------------------------------------------------


class _UsageError(Exception):
    """A command line this module cannot act on; the message is one line."""


class _Parser(argparse.ArgumentParser):
    """An argument parser whose errors become a dual-channel usage refusal."""

    def error(self, message: str) -> NoReturn:  # noqa: D102 -- argparse hook
        raise _UsageError(message)


_NAME_HELP = "the job's name, as given to start --name or shown in its state line"


def _parser() -> argparse.ArgumentParser:
    parser = _Parser(
        prog=_PROG,
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--base", metavar="DIR", help="directory the job directories live under (required)")
    forms = parser.add_subparsers(dest="form", metavar="FORM", required=True)

    def _seconds(sub: argparse.ArgumentParser) -> None:
        sub.add_argument(
            "--seconds",
            metavar="S",
            help=f"wait bound in seconds, a whole number 1 to {MAX_WAIT_SECONDS} (default {DEFAULT_WAIT_SECONDS})",
        )

    def _lines(sub: argparse.ArgumentParser) -> None:
        sub.add_argument(
            "--lines",
            metavar="L",
            help=f"lines printed from the end of the output, 1 to {MAX_LINES} (default {DEFAULT_LINES})",
        )

    start = forms.add_parser(
        "start",
        help="start COMMAND (after --) detached and print the state line",
        usage=f"{_PROG} --base DIR start [--name N] [--wait] [--seconds S] [--lines L] -- COMMAND [ARG...]",
    )
    start.add_argument("--name", metavar="N", help="job name (default: generated r<N>)")
    start.add_argument("--wait", action="store_true", help="then wait exactly as the wait form does")
    _seconds(start)
    _lines(start)

    wait = forms.add_parser("wait", help="wait until the job ends or the wait bound passes")
    wait.add_argument("name", metavar="NAME", help=_NAME_HELP)
    _seconds(wait)
    _lines(wait)

    status = forms.add_parser("status", help="print the state line")
    status.add_argument("name", metavar="NAME", help=_NAME_HELP)

    tail = forms.add_parser("tail", help="print the last L lines of the output")
    tail.add_argument("name", metavar="NAME", help=_NAME_HELP)
    _lines(tail)

    stop = forms.add_parser(
        "stop", help="end a running job (SIGTERM, SIGKILL after the grace) and print the state line"
    )
    stop.add_argument("name", metavar="NAME", help=_NAME_HELP)
    stop.add_argument(
        "--grace",
        metavar="S",
        help=f"seconds from SIGTERM to SIGKILL, 0 to {MAX_GRACE_SECONDS} (default {DEFAULT_GRACE_SECONDS})",
    )
    return parser


def _whole_number(value: str | None, flag: str, low: int, high: int, default: int) -> int:
    if value is None:
        return default
    match = _WHOLE_NUMBER_RE.fullmatch(value)
    if not match or not low <= int(match.group(1)) <= high:
        raise _UsageError(f"{flag} must be a whole number from {low} to {high}, got {value!r}")
    return int(match.group(1))


@dataclasses.dataclass(frozen=True)
class _Request:
    form: str
    base: str
    name: str | None
    command: list[str]
    wait: bool
    seconds: int
    lines: int
    grace: int


def _split_command(argv: Sequence[str]) -> tuple[list[str], list[str] | None]:
    """Options before the first ``--``, and the command after it (None without ``--``)."""
    argv = list(argv)
    if "--" not in argv:
        return argv, None
    index = argv.index("--")
    return argv[:index], argv[index + 1 :]


def _request(argv: Sequence[str]) -> _Request | int:
    """Parse *argv* into a request, or return the exit status of ``--help``."""
    options, command = _split_command(argv)
    try:
        args = _parser().parse_args(options)
    except SystemExit as exc:
        # Only --help exits through argparse here; errors raise _UsageError.
        return EXIT_OK if not exc.code else EXIT_USAGE
    if not args.base:
        raise _UsageError(f"--base DIR is required before the {args.form} form")
    if args.form == "start":
        if not command:
            raise _UsageError("start needs the command after --, as in: start --name build -- make all")
    elif command is not None:
        raise _UsageError(f"the {args.form} form takes no command; only start runs one after --")
    name = args.name
    if name is not None and (problem := name_problem(name)):
        raise _UsageError(problem)
    return _Request(
        form=args.form,
        base=args.base,
        name=name,
        command=command or [],
        wait=bool(getattr(args, "wait", False)),
        seconds=_whole_number(getattr(args, "seconds", None), "--seconds", 1, MAX_WAIT_SECONDS, DEFAULT_WAIT_SECONDS),
        lines=_whole_number(getattr(args, "lines", None), "--lines", 1, MAX_LINES, DEFAULT_LINES),
        grace=_whole_number(getattr(args, "grace", None), "--grace", 0, MAX_GRACE_SECONDS, DEFAULT_GRACE_SECONDS),
    )


def _own_command(*args: str) -> str:
    return module_file_command(os.path.abspath(__file__), *args)


def _refuse_usage(message: str, form: str | None) -> int:
    # BLOCK-WORTHY: an invariant by design -- a command line that names no
    # form, a malformed name or an out-of-range bound starts and reads nothing.
    remedy = _own_command(form, "--help") if form else _own_command("--help")
    emit_error_contract("detached_run.usage", f"detached_run: {one_line(message)}", remedy)
    # CENSUS-ANCHOR: detached-run-usage-01
    return EXIT_USAGE


def _refuse_running(request: _Request, state: JobState) -> int:
    # BLOCK-WORTHY: an invariant by design -- replacing a running job's
    # directory would cut the record its supervisor and waiters still use.
    emit_error_contract(
        "detached_run.name_running",
        f"detached_run: job {state.name!r} is still running ({state.line()}); nothing was started.",
        _own_command("--base", request.base, "wait", state.name),
    )
    # CENSUS-ANCHOR: detached-run-name-running-01
    return EXIT_NAME_RUNNING


def _refuse_unknown(request: _Request, jobs: pathlib.Path) -> int:
    listing = next((p for p in (jobs, jobs.parent, pathlib.Path(request.base)) if p.is_dir()), None)
    remedy = f"ls -1 {shlex.quote(str(listing))}" if listing else _own_command("--help")
    # BLOCK-WORTHY: an invariant by design -- a name with no job directory
    # has no state to report and no output to read.
    emit_error_contract(
        "detached_run.unknown_name",
        f"detached_run: no job named {request.name!r} under {jobs}.",
        remedy,
    )
    # CENSUS-ANCHOR: detached-run-unknown-name-01
    return EXIT_UNKNOWN_NAME


def _refuse_os_error(exc: OSError, where: pathlib.Path) -> int:
    path = pathlib.Path(exc.filename) if exc.filename else where
    probe = next((p for p in (path, *path.parents) if p.exists()), pathlib.Path("/"))
    # BLOCK-WORTHY: the job directory, the supervisor or the stopped record
    # could not be created, so no job runs or is signalled and no state can
    # be recorded.
    emit_error_contract(
        "detached_run.os_error",
        f"detached_run: {one_line(exc.strerror or str(exc))} at {path}; no job was started, read or stopped.",
        f"ls -ld {shlex.quote(str(probe))}",
    )
    # CENSUS-ANCHOR: detached-run-os-error-01
    return EXIT_OS_ERROR


def _print_waited(state: JobState, lines: int, out: _BoundedOutput) -> None:
    out.line(state.line())
    if state.state == STATE_RUNNING:
        newest = newest_line(state.log)
        if newest is not None:
            out.line(newest)
    else:
        out.lines(tail_lines(state.log, lines))


def _run(request: _Request, out: _BoundedOutput) -> int:
    environ = os.environ
    jobs = jobs_root(request.base, environ)
    if request.form == "start":
        name, running = _prepare_job_dir(jobs, request.name)
        if running is not None:
            return _refuse_running(request, running)
        state = _start(
            jobs,
            name,
            request.command,
            task_dir_name(environ),
            supervisor_deadline(environ),
            job_environment(environ),
        )
        out.line(state.line())
        if not request.wait:
            return state.exit_status()
        request = dataclasses.replace(request, name=name)
    path = jobs / (request.name or "")
    if request.name is None or not path.is_dir():
        return _refuse_unknown(request, jobs)
    if request.form == "tail":
        out.lines(tail_lines(path / FILE_LOG, request.lines))
        return EXIT_OK
    if request.form == "status":
        state = read_state(path)
    elif request.form == "stop":
        state = stop_job(path, request.grace)
    else:
        state = wait_for(path, request.seconds)
    if state is None:
        return _refuse_unknown(request, jobs)
    if request.form in ("status", "stop"):
        out.line(state.line())
    else:
        _print_waited(state, request.lines, out)
    return state.exit_status()


def main(argv: Sequence[str] | None = None) -> int:
    """Command-line entry point; see the module docstring."""
    argv = list(sys.argv[1:] if argv is None else argv)
    try:
        request = _request(argv)
    except _UsageError as exc:
        form = next((a for a in argv if a in ("start", "wait", "status", "tail", "stop")), None)
        return _refuse_usage(str(exc), form)
    if isinstance(request, int):
        return request
    out = _BoundedOutput(sys.stdout)
    try:
        return _run(request, out)
    except OSError as exc:
        return _refuse_os_error(exc, jobs_root(request.base, os.environ))


if __name__ == "__main__":
    sys.exit(main())
