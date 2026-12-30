"""
session_guard.py
================
Start a test's child in its own session and end everything that child
started when the test process dies -- SIGKILL included -- or when the test
lets go of it.

WHY THIS EXISTS
---------------
A test gives a child its own session (start_new_session=True) so that its
teardown can end the child's whole process group with one killpg(). That
teardown is a `finally:` block, and a killed test process never runs it:
the child, outside the process group a test runner ends, is reparented to
init and runs until the host restarts. A descendant that leaves the group
on its own -- a stream renderer the child started under setsid, say -- is
missed even by a teardown that does run.

WHAT IT GUARANTEES
------------------
popen_in_guarded_session() starts the child exactly as subprocess.Popen
with start_new_session=True would (same arguments, same Popen object, the
child's pid is its process group id), and first starts a watcher: a small
process in a session of its own holding the read end of a pipe whose only
write end stays in the test process. The child's environment carries a
marker variable unique to this start, which every descendant inherits,
setsid or not. The watcher SIGKILLs every process that carries the marker
or belongs to the child's session, rescanning until none is left, when:

  - the test process dies, however it dies: the kernel closes the write
    end and the watcher reads end-of-file; or
  - the test calls end_guarded_session(proc), or the Popen object is
    garbage collected -- the write end is closed the same way.

The watcher exits on its own once nothing carrying the marker and nothing
in the session is left, so a child that finished leaves no watcher behind.

WHAT IT DOES NOT COVER
----------------------
A descendant that clears its environment AND leaves the session, and a
process forked from the test process without exec (it inherits the write
end, so the pipe stays open until it exits too).

WHEN TO USE IT
--------------
Wherever a test would write subprocess.Popen(..., start_new_session=True):
drop popen_in_guarded_session() in its place and keep the teardown as it
is; add end_guarded_session(proc) after it to also take down whatever left
the group. It needs /proc; on a host without it the calling test is
skipped with a narrated reason, never passed silently.

kill_marked(marker) is the watcher's reap on its own, for a caller that
gave its child a marker itself: run_bash() ends every process of a script
whose time limit fired with it, without a watcher or a session of its own.

This file is also the watcher itself, run by path with only the standard
library (python3 -I session_guard.py --watch ...), so nothing here may
import pytest or the tests package at module level.
"""

from __future__ import annotations

import argparse
import contextlib
import os
import pathlib
import select
import signal
import subprocess
import sys
import time
import uuid
import weakref
from collections.abc import Mapping, Sequence

# Prefix of the per-start marker variable a guarded child and every
# descendant carry; the full name is the prefix plus a unique hex suffix.
GUARD_ENV_PREFIX = "PGAI_TEST_SESSION_GUARD_"

# How long the watcher keeps killing a survivor set that no longer changes
# before it gives up: only a process stuck in the kernel outlasts SIGKILL.
_REAP_STALL_SECONDS = 30.0
# How often the watcher re-checks for survivors once the child has exited
# (or when the host offers no pidfd to wait on).
_IDLE_POLL_SECONDS = 1.0
_KILL_ROUND_SECONDS = 0.05

# Watcher exit statuses: 0 nothing is left, 3 survivors outlasted SIGKILL.
EXIT_CLEAN = 0
EXIT_SURVIVORS = 3

_PROC = pathlib.Path("/proc")
_THIS_FILE = pathlib.Path(__file__).resolve()


# ---------------------------------------------------------------------------
# /proc readers (the watcher's; standard library only)
# ---------------------------------------------------------------------------


def _stat_fields(pid: int) -> list[str] | None:
    """Fields of /proc/<pid>/stat after the parenthesised command name
    (0 state, 1 ppid, 2 pgrp, 3 session, 19 start time), or None once the
    process is gone."""
    try:
        raw = (_PROC / str(pid) / "stat").read_text()
    except (FileNotFoundError, ProcessLookupError, PermissionError):
        return None
    return raw[raw.rindex(")") + 2 :].split()


def guarded_processes(marker: str, session: int | None = None, leader_start: str | None = None) -> list[int]:
    """Pids of every live process that carries the environment entry
    <marker> (NAME=VALUE) or belongs to session <session>, sorted, leaving
    out zombies and the calling process. Session membership counts only
    while the session is provably the one registered: its leader is gone
    or still has kernel start time <leader_start>."""
    needle = marker.encode()
    by_session = session is not None and leader_start is not None
    if by_session:
        leader = _stat_fields(session)
        by_session = leader is None or leader[19] == leader_start
    own = os.getpid()
    found = []
    for entry in _PROC.iterdir():
        if not entry.name.isdigit() or int(entry.name) == own:
            continue
        pid = int(entry.name)
        fields = _stat_fields(pid)
        if fields is None or fields[0] in ("Z", "X", "x"):
            continue
        if by_session and int(fields[3]) == session:
            found.append(pid)
            continue
        try:
            if needle in (entry / "environ").read_bytes().split(b"\0"):
                found.append(pid)
        except (FileNotFoundError, ProcessLookupError, PermissionError):
            continue
    return sorted(found)


def kill_marked(
    marker: str,
    session: int | None = None,
    leader_start: str | None = None,
    *,
    stall_seconds: float = _REAP_STALL_SECONDS,
) -> int:
    """SIGKILL every process guarded_processes() names -- each that carries
    the environment entry <marker> (NAME=VALUE), setsid or not, and with
    <session> each of that session -- rescanning until none is left.
    EXIT_CLEAN once none is left; EXIT_SURVIVORS when the survivors stop
    changing for <stall_seconds>, so a process stuck in the kernel never
    holds the caller forever."""
    last: list[int] | None = None
    last_change = time.monotonic()
    while True:
        survivors = guarded_processes(marker, session, leader_start)
        if not survivors:
            return EXIT_CLEAN
        for pid in survivors:
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.kill(pid, signal.SIGKILL)
        if survivors != last:
            last, last_change = survivors, time.monotonic()
        elif time.monotonic() - last_change >= stall_seconds:
            return EXIT_SURVIVORS
        time.sleep(_KILL_ROUND_SECONDS)


def _read_registration(fd: int) -> int | None:
    """The child's pid the test writes as one line, or None when the pipe
    reached end-of-file first (the test died, or the child never started)."""
    data = b""
    while not data.endswith(b"\n"):
        chunk = os.read(fd, 64)
        if not chunk:
            return None
        data += chunk
    try:
        return int(data.strip())
    except ValueError:
        return None


def _watch(fd: int, marker: str) -> int:
    """The watcher's life: wait for the registration, then for the pipe's
    end-of-file (reap and exit) or for nothing guarded to be left (exit)."""
    session = _read_registration(fd)
    if session is None:
        # The test is gone or the child never started; whatever did start
        # carries the marker.
        return kill_marked(marker, None, None)
    leader = _stat_fields(session)
    leader_start = leader[19] if leader is not None else None
    try:
        pidfd = os.pidfd_open(session) if leader is not None else -1
    except (AttributeError, OSError):
        pidfd = -1
    while True:
        waiting_on = [fd] if pidfd < 0 else [fd, pidfd]
        # With a pidfd the leader's exit wakes the select; without one the
        # timeout is the survivor re-check interval.
        ready, _, _ = select.select(waiting_on, [], [], None if pidfd >= 0 else _IDLE_POLL_SECONDS)
        if fd in ready and not os.read(fd, 64):
            return kill_marked(marker, session, leader_start)
        if pidfd >= 0 and pidfd in ready:
            os.close(pidfd)
            pidfd = -1
        if pidfd < 0 and not guarded_processes(marker, session, leader_start):
            return EXIT_CLEAN


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Watcher for popen_in_guarded_session(): ends a guarded child's session "
        "when the pipe on --fd reaches end-of-file."
    )
    parser.add_argument("--watch", action="store_true", required=True, help="run as the watcher")
    parser.add_argument("--fd", type=int, required=True, help="read end of the test's pipe")
    parser.add_argument("--marker", required=True, help="NAME=VALUE environment entry every guarded process carries")
    args = parser.parse_args(argv)
    return _watch(args.fd, args.marker)


# ---------------------------------------------------------------------------
# Test side
# ---------------------------------------------------------------------------


class SessionGuard:
    """What popen_in_guarded_session() attaches to the Popen it returns
    (as its `session_guard` attribute): the watcher process, the marker
    entry, and the write end that keeps the watcher waiting."""

    def __init__(self, watcher: subprocess.Popen, marker: str, write_fd: int) -> None:
        self.watcher = watcher
        self.marker = marker
        self._release = weakref.finalize(self, os.close, write_fd)

    def release(self) -> None:
        """Close the write end: the watcher reaps the session and exits."""
        self._release()


def _guarded_env(env: Mapping[str, str] | None, marker_name: str) -> dict[str, str]:
    child_env = dict(os.environ if env is None else env)
    child_env[marker_name] = "1"
    return child_env


def popen_in_guarded_session(args: Sequence[str] | str, **popen_kwargs: object) -> subprocess.Popen:
    """Start <args> as subprocess.Popen(args, **popen_kwargs,
    start_new_session=True) would, and guarantee that the child and every
    process it starts are SIGKILLed when the test process dies (SIGKILL
    included), when end_guarded_session() is called, or when the returned
    Popen is garbage collected -- whichever comes first.

    Use it in place of any Popen call that passes start_new_session=True;
    the returned object is that Popen, its pid still its process group id,
    so an existing killpg/wait teardown keeps working unchanged. The
    guarantee reaches descendants that left the session (they still carry
    the per-start marker variable in their environment). Needs /proc: on a
    host without it the calling test is skipped with a narrated reason.

    start_new_session is always set; passing it False is refused, as is
    process_group or preexec_fn, which would undo the new session."""
    if popen_kwargs.pop("start_new_session", True) is not True:
        raise ValueError("popen_in_guarded_session() always starts a new session; drop start_new_session=False")
    for refused in ("process_group", "preexec_fn"):
        if refused in popen_kwargs:
            raise ValueError(f"popen_in_guarded_session() does not accept {refused}: it would undo the new session")
    if not (_PROC / "self" / "environ").exists():
        import pytest  # imported here: the watcher runs this file without pytest

        reason = "popen_in_guarded_session: /proc is not available on this host"
        print(f"SKIP: {reason}")
        pytest.skip(reason)

    marker_name = f"{GUARD_ENV_PREFIX}{uuid.uuid4().hex[:12]}"
    marker = f"{marker_name}=1"
    read_fd, write_fd = os.pipe()
    # The watcher inherits no guard marker, so no outer guard's reap
    # mistakes it for a guarded process, and holds none of the test's
    # stdio, so no reader waiting on the test's output waits on it.
    watcher_env = {k: v for k, v in os.environ.items() if not k.startswith(GUARD_ENV_PREFIX)}
    try:
        watcher = subprocess.Popen(
            [sys.executable, "-I", str(_THIS_FILE), "--watch", "--fd", str(read_fd), "--marker", marker],
            pass_fds=(read_fd,),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env=watcher_env,
            start_new_session=True,
        )
    except BaseException:
        os.close(write_fd)
        raise
    finally:
        os.close(read_fd)
    guard = SessionGuard(watcher, marker, write_fd)

    popen_kwargs["env"] = _guarded_env(popen_kwargs.get("env"), marker_name)  # type: ignore[arg-type]
    try:
        proc = subprocess.Popen(args, start_new_session=True, **popen_kwargs)  # type: ignore[call-overload]
    except BaseException:
        guard.release()
        raise
    proc.session_guard = guard  # type: ignore[attr-defined]
    try:
        os.write(write_fd, f"{proc.pid}\n".encode())
    except BrokenPipeError:
        # The watcher is already gone, so the guarantee cannot hold: end the
        # child now rather than hand back an unguarded one.
        with contextlib.suppress(ProcessLookupError):
            os.killpg(proc.pid, signal.SIGKILL)
        proc.wait()
        guard.release()
        raise RuntimeError(
            f"popen_in_guarded_session: the watcher exited with status {watcher.wait()} before the child "
            f"{list(args) if not isinstance(args, str) else args!r} could be registered; the child was killed"
        ) from None
    return proc


def end_guarded_session(proc: subprocess.Popen) -> None:
    """SIGKILL whatever is left of <proc>'s guarded session -- the session
    itself and every process carrying its marker, wherever it went -- and
    wait for the watcher to finish. Call it in teardown, after any killpg
    and wait of the child's own; calling it twice is harmless. Fails the
    test, naming them, when processes outlast SIGKILL."""
    guard: SessionGuard | None = getattr(proc, "session_guard", None)
    if guard is None:
        raise ValueError(f"pid {proc.pid} was not started by popen_in_guarded_session()")
    guard.release()
    try:
        status = guard.watcher.wait(timeout=_REAP_STALL_SECONDS * 2)
    except subprocess.TimeoutExpired:
        guard.watcher.kill()
        guard.watcher.wait()
        status = None
    if status != EXIT_CLEAN:
        import pytest  # imported here: the watcher runs this file without pytest

        pytest.fail(
            f"the session guard of pid {proc.pid} could not end everything it guards "
            f"(watcher status {status}); still alive: {guarded_processes(guard.marker)}"
        )


if __name__ == "__main__":
    sys.exit(main())
