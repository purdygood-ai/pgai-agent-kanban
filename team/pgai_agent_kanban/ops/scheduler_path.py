"""
scheduler_path.py -- which scheduler drives a kanban root, its state, and the
PATH its scheduled wakes run with, so a provider tool found on the
operator's own PATH can be checked against the PATH a scheduled wake
actually gets.

    found = read_scheduler_path(kanban_root)
    found.path      # "dir:dir:..." or None when it could not be read
    found.source    # "crontab" | "bundled scheduler" | "" (where the PATH came from)
    found.reason    # why it could not be read ("" when it was)
    found.fault     # True when that reason is a fault, not a scheduler state
    found.kind      # "crontab" | "bundled scheduler" | "none"
    found.running   # bundled scheduler: True / False; None for the others
    found.pid       # the running bundled scheduler's pid, or None
    found.last_fired_at, found.last_fired_age_seconds
                    # bundled scheduler: the last "fired" line of
                    # logs/pseudocron.log, or None when there is none
    found.status_line()           # "scheduler: bundled scheduler, not running, ..."
    found.to_dict()               # the same state as JSON-ready fields
    found.which("codex")          # the tool on that PATH, or None
    shell_env_remedy("/opt/codex/bin/codex")
    # 'export PATH="/opt/codex/bin:$PATH"' -- the line to add to shell-env

Where the PATH comes from, first match wins:

crontab            A crontab job line that runs a script under the root's
                   ``scripts/`` (by the rule of
                   ``container.lifecycle.crontab_job_lines``: the root
                   written out, quoted, through ``$HOME``, ``~`` or a
                   crontab variable, or a ``cd <root> &&`` before a
                   relative ``scripts/...``): the ``PATH=`` assignment
                   in force for it (cron's default ``/usr/bin:/bin`` when
                   there is none),
                   with the root's ``shell-env`` sourced over it. Read by
                   ``scripts/lib/scheduler_job_path.sh --crontab``, which
                   uses ``scripts/lib/crontab_python_path.sh`` -- the same
                   computation the upgrade's crontab Python check makes.
                   ``$PGAI_CRONTAB_CMD`` names the crontab command when set.
bundled scheduler  The root has ``pseudocron.cfg``: the environment of the
                   process holding the root's scheduler lock (below) with
                   ``pseudocron.env``'s ``PATH`` laid over it, as the
                   scheduler lays it over its jobs' environment; with no
                   such process, or one whose environment this host cannot
                   read, ``pseudocron.env``'s ``PATH`` alone. Then
                   ``shell-env`` is sourced over it
                   (``scheduler_job_path.sh --base``).

Neither: the PATH is not read (``path`` None) and ``reason`` says why; a
caller then judges on its own PATH alone. Two of those reasons are states of
the scheduler, not faults -- no scheduler configured, and a bundled
scheduler configured but not running with no ``PATH`` in ``pseudocron.env``
-- and leave ``fault`` False; a caller states them (``status_line``) rather
than warning. So does a running bundled scheduler whose environment this
host cannot read, with no ``PATH`` in ``pseudocron.env``. ``shell-env``
failing to apply to the bundled scheduler's PATH, and a running scheduler
whose environment has no ``PATH``, are faults (``fault`` True).

The bundled scheduler's state is read whatever its PATH. Its scheduler lock
decides whether it runs: ``pseudocron.py`` holds
``<root>/locks/scheduler/pseudocron.lock``
(:func:`pgai_agent_kanban.ops.locks.scheduler_lock_path`) for as long as it
runs, however its root was named at its start, and the kernel drops the
flock when it exits. Running is that lock's flock held, read from the
kernel's lock table (``<proc_root>/locks``) so the read never takes, waits
on or alters the lock; a lock file left behind by a killed scheduler is not
running. The pid is the one the lock record names when the kernel confirms
it holds the flock, else the holder pid the kernel names; none when it names
no single one, such as a holder in another pid namespace. Where the lock
table cannot be read, the record alone decides
(:func:`pgai_agent_kanban.ops.locks.pid_liveness_verdict`). The process
table is read only for that pid's ``PATH``. Alongside: the age of the last
``fired`` line in ``<root>/logs/pseudocron.log``
(:func:`pgai_agent_kanban.container.lifecycle.read_heartbeat`, the reader
``container-status.sh`` reports the heartbeat through).

Nothing is written and no tool is run: a tool is looked up on the PATH by
file, never started.

Public API:
    SchedulerPath
    read_scheduler_path(kanban_root, *, script=None, proc_root="/proc", now=None) -> SchedulerPath
    scheduler_lock_holder(root, proc_root) -> (held, pid)
    shell_env_remedy(tool_path) -> str
"""

from __future__ import annotations

import dataclasses
import datetime
import os
import pathlib
import re
import shutil
import subprocess

from pgai_agent_kanban.container.lifecycle import heartbeat_log_path, read_heartbeat
from pgai_agent_kanban.dashboard.schedule_text import PSEUDOCRON_CFG_NAME, _load_pseudocron, pseudocron_script_path
from pgai_agent_kanban.lib.detached_run import _parse_env_snapshot
from pgai_agent_kanban.lib.timeutil import format_iso
from pgai_agent_kanban.ops.locks import (
    format_age_seconds,
    lock_field,
    pid_liveness_verdict,
    read_provenance,
    scheduler_lock_path,
)

__all__ = [
    "KIND_NONE",
    "SOURCE_BUNDLED",
    "SOURCE_CRONTAB",
    "SchedulerPath",
    "read_scheduler_path",
    "scheduler_lock_holder",
    "shell_env_remedy",
]

SOURCE_CRONTAB = "crontab"
SOURCE_BUNDLED = "bundled scheduler"
#: :attr:`SchedulerPath.kind` when neither scheduler is set up for the root.
KIND_NONE = "none"

#: Seconds the crontab read and the shell-env step may take together.
_READ_TIMEOUT_SECONDS = 30

_SCRIPT = pathlib.PurePosixPath("scripts") / "lib" / "scheduler_job_path.sh"
_PSEUDOCRON_ENV_NAME = "pseudocron.env"
_PID = re.compile(r"-?\d+")


@dataclasses.dataclass(frozen=True)
class SchedulerPath:
    """The scheduled jobs' PATH, where it was read from, or why it was not;
    and which scheduler drives the root, in what state."""

    path: str | None
    source: str = ""
    reason: str = ""
    #: The scheduler that drives the root: ``crontab``, ``bundled scheduler``
    #: or ``none`` (:data:`KIND_NONE`).
    kind: str = KIND_NONE
    #: True when :attr:`reason` is a fault (``shell-env`` failing to apply),
    #: False when the PATH was read or :attr:`reason` is a scheduler state.
    fault: bool = False
    #: Bundled scheduler only: whether its ``pseudocron.py`` runs (else None).
    running: bool | None = None
    #: The running bundled scheduler's pid, or None.
    pid: int | None = None
    #: Bundled scheduler only: the last ``fired`` line of ``logs/pseudocron.log``.
    last_fired_at: datetime.datetime | None = None
    last_fired_age_seconds: int | None = None

    @property
    def readable(self) -> bool:
        """True when the PATH was read."""
        return self.path is not None

    def status_line(self) -> str:
        """One ``scheduler:`` line: which scheduler drives the root, and the bundled one's state."""
        if self.kind == SOURCE_CRONTAB:
            return "scheduler: crontab"
        if self.kind != SOURCE_BUNDLED:
            return "scheduler: none configured"
        if not self.running:
            state = "not running"
        else:
            state = f"running (pid {self.pid})" if self.pid else "running"
        if self.last_fired_age_seconds is not None:
            state += f", last fired {format_age_seconds(self.last_fired_age_seconds)} ago"
        return f"scheduler: bundled scheduler, {state}"

    def to_dict(self) -> dict:
        """The scheduler state as a JSON-ready dict.

        Keys: ``kind`` (``crontab`` | ``bundled scheduler`` | ``none``),
        ``running`` and ``pid`` (bundled scheduler only, else None),
        ``last_fired_at`` (ISO-8601) and ``last_fired_age_seconds`` (None
        when there is no ``fired`` line), ``path_read`` (the PATH was read)
        and ``reason`` (why it was not, else None).
        """
        return {
            "kind": self.kind,
            "running": self.running,
            "pid": self.pid,
            "last_fired_at": format_iso(self.last_fired_at) if self.last_fired_at else None,
            "last_fired_age_seconds": self.last_fired_age_seconds,
            "path_read": self.readable,
            "reason": self.reason or None,
        }

    def which(self, tool: str) -> str | None:
        """*tool* found on this PATH, or None (also None when the PATH was not read)."""
        if self.path is None:
            return None
        return shutil.which(tool, path=self.path)


def shell_env_remedy(tool_path: str) -> str:
    """The ``shell-env`` line that puts *tool_path*'s folder on every scheduled job's PATH."""
    return f'export PATH="{os.path.dirname(tool_path)}:$PATH"'


def _run_script(script: str, *args: str) -> str | None:
    """The PATH ``scheduler_job_path.sh`` prints, or None when it prints none."""
    try:
        done = subprocess.run(
            ["bash", script, *args],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            errors="replace",
            timeout=_READ_TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    lines = done.stdout.splitlines()
    if done.returncode != 0 or not lines or not lines[-1].strip():
        return None
    return lines[-1].strip()


def _flock_holder_pids(lock_file: pathlib.Path, proc_root: pathlib.Path) -> list[int] | None:
    """Pids the kernel's lock table names as holding a flock on the file now at *lock_file*.

    Read from ``<proc_root>/locks`` rather than by trying the lock, so asking
    never takes it and never contends with a scheduler that is starting.
    Matched by inode alone, as the dashboard's build-lock reader matches: on
    an overlay filesystem the table names the backing device, not the one
    ``stat`` reports. A blocked waiter's line (``->`` after the ordinal) is
    skipped. A holder the kernel cannot name in this pid namespace reads as
    a pid of 0 or below.

    Returns:
        The holder pids (empty when nothing holds the lock or the file is
        gone), or None when the lock table cannot be read.
    """
    try:
        inode = os.stat(lock_file).st_ino
    except OSError:
        return []
    try:
        table = (proc_root / "locks").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    suffix = f":{inode}"
    holders: list[int] = []
    for line in table.splitlines():
        fields = line.split()
        if len(fields) < 6 or fields[1] != "FLOCK" or not fields[5].endswith(suffix):
            continue
        holders.append(int(fields[4]) if _PID.fullmatch(fields[4]) else 0)
    return holders


def scheduler_lock_holder(root: pathlib.Path, proc_root: pathlib.Path) -> tuple[bool, int | None]:
    """Whether *root*'s scheduler lock is held, and its holder's pid on this host (None when unknown).

    The lock is read, never taken: the flock from the kernel's lock table,
    the pid from the lock record (see the module docstring).
    """
    lock = scheduler_lock_path(root)
    record = read_provenance(lock)
    recorded = lock_field(record, "pid")
    recorded_pid = int(recorded) if recorded.isdigit() and int(recorded) > 0 else None
    holders = _flock_holder_pids(lock, proc_root)
    if holders is None:
        # No lock table to read: the record alone decides, judged without trying the lock.
        if record and pid_liveness_verdict(record) == "held":
            return True, recorded_pid
        return False, None
    if not holders:
        return False, None
    if recorded_pid is not None and recorded_pid in holders:
        return True, recorded_pid
    visible = {pid for pid in holders if pid > 0}
    return True, (visible.pop() if len(visible) == 1 else None)


def _process_path(pid: int, proc_root: pathlib.Path) -> str | None:
    """``PATH`` in *pid*'s environment (``""`` when unset), or None when that environment cannot be read."""
    try:
        environment = _parse_env_snapshot(pathlib.Path(proc_root, str(pid), "environ").read_bytes())
    except OSError:
        return None
    return environment.get("PATH", "")


def _pseudocron_env_path(root: pathlib.Path) -> str | None:
    """``PATH`` set in ``<root>/pseudocron.env``, read by the scheduler's own parser, or None."""
    env_file = root / _PSEUDOCRON_ENV_NAME
    if not env_file.is_file():
        return None
    try:
        pseudocron = _load_pseudocron(pseudocron_script_path())
        values = pseudocron.parse_env(env_file.read_text(encoding="utf-8", errors="replace"), source=str(env_file))
    except Exception:  # noqa: BLE001 -- an unreadable file reads as no PATH set
        return None
    return values.get("PATH") or None


def read_scheduler_path(
    kanban_root: os.PathLike | str,
    *,
    script: os.PathLike | str | None = None,
    proc_root: os.PathLike | str = "/proc",
    now: datetime.datetime | None = None,
) -> SchedulerPath:
    """Read which scheduler drives *kanban_root*, its state, and the PATH its wakes run with.

    Args:
        kanban_root: The kanban root (its crontab job lines, ``shell-env``,
            ``pseudocron.cfg``, ``pseudocron.env`` and
            ``logs/pseudocron.log`` are read).
        script: ``scheduler_job_path.sh``; default the copy in this
            package's own tree.
        proc_root: The process table: its ``locks`` file says whether the
            scheduler lock is held, and the holder's ``environ`` gives its
            ``PATH``.
        now: The time the last ``fired`` line's age is measured to;
            default the current time.

    Returns:
        The :class:`SchedulerPath`. Never raises: a PATH that cannot be read
        comes back with ``path`` None and the reason.
    """
    root = pathlib.Path(kanban_root)
    own_tree = pathlib.Path(__file__).resolve().parents[2]
    script_path = str(script) if script is not None else str(own_tree / _SCRIPT)

    from_crontab = _run_script(script_path, "--crontab", str(root))
    if from_crontab is not None:
        return SchedulerPath(from_crontab, SOURCE_CRONTAB, kind=SOURCE_CRONTAB)

    if not (root / PSEUDOCRON_CFG_NAME).is_file():
        return SchedulerPath(
            None,
            reason=f"no crontab job runs {root}/scripts/ and no bundled scheduler is configured "
            f"({root / PSEUDOCRON_CFG_NAME} is absent)",
        )
    proc = pathlib.Path(proc_root)
    running, pid = scheduler_lock_holder(root, proc)
    process_path = _process_path(pid, proc) if running and pid else None
    heartbeat = read_heartbeat(heartbeat_log_path(root), now=now)
    state = {
        "kind": SOURCE_BUNDLED,
        "running": running,
        "pid": pid if running else None,
        "last_fired_at": heartbeat.last_fired_at,
        "last_fired_age_seconds": heartbeat.age_seconds,
    }
    base = _pseudocron_env_path(root) or process_path or None
    if base is None and not running:
        # A stopped scheduler is a state the status line reports, not a fault.
        return SchedulerPath(
            None,
            reason=f"the bundled scheduler is not running for {root}, and {root / _PSEUDOCRON_ENV_NAME} sets no PATH",
            **state,
        )
    if base is None and process_path is None:
        # Running, as its lock shows, in a process whose environment this host
        # cannot read (another user's, or one in another pid namespace): a
        # state the caller judges on its own PATH, not a fault.
        return SchedulerPath(
            None,
            reason=f"the bundled scheduler running for {root} is a process whose environment this host "
            f"cannot read, and {root / _PSEUDOCRON_ENV_NAME} sets no PATH",
            **state,
        )
    if base is None:
        return SchedulerPath(
            None,
            reason=f"the bundled scheduler running for {root} has no PATH, "
            f"and {root / _PSEUDOCRON_ENV_NAME} sets none",
            fault=True,
            **state,
        )
    from_scheduler = _run_script(script_path, "--base", str(root), base)
    if from_scheduler is None:
        return SchedulerPath(
            None,
            reason=f"{root}/shell-env could not be applied to the bundled scheduler's PATH",
            fault=True,
            **state,
        )
    return SchedulerPath(from_scheduler, SOURCE_BUNDLED, **state)
