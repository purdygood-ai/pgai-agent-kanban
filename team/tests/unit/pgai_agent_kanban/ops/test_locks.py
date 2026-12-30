"""Tests of ``pgai_agent_kanban/ops/locks.py``: taking a lock from Python, and what a forced release leaves alone."""

from __future__ import annotations

import fcntl
import os
import pathlib
import signal
import subprocess
from collections.abc import Iterator

import pytest

from pgai_agent_kanban.ops import locks
from pgai_agent_kanban.ops.context import OpsContext
from tests.fixtures.process_holder import ProcessHolder

NAME = "repo-wake-project-a"

# Holds the flock of the file it is given, and answers SIGTERM with a line instead of letting go.
_STUBBORN_HOLDER = 'trap "echo asked" TERM; exec 9>>"$1"; flock -n 9 || exit 3; echo held; while :; do read -r _; done'


@pytest.fixture
def lock(two_project_root: pathlib.Path) -> pathlib.Path:
    """The path of one project's repo lock; no file is there yet."""
    return two_project_root / "locks" / f"{NAME}.lock"


def _start_time(pid: int) -> str:
    """The kernel's start time of *pid*: field 22 of its stat line, counted past the command name."""
    return pathlib.Path(f"/proc/{pid}/stat").read_text(encoding="utf-8").rpartition(") ")[2].split()[19]


def _record(path: pathlib.Path, pid: int, pid_start: str = "") -> None:
    """Write the record of a lock *pid* took long ago, in place, so a flock on the file stays as it is."""
    start = f"pid_start={pid_start}\n" if pid_start else ""
    path.write_text(
        f"holder=wake\npid={pid}\nop=wake-chain:project-a\ntask=none\nacquired_at=2020-01-15T11:00:00Z\n{start}",
        encoding="utf-8",
    )


def _on_disk(path: pathlib.Path) -> tuple[int, bytes] | None:
    """The file at *path*, as its inode and its bytes; None when there is none."""
    return (path.stat().st_ino, path.read_bytes()) if path.exists() else None


def _take(path: pathlib.Path) -> locks.HeldLock:
    return locks.acquire_lock(path, holder="taker", pid=os.getpid(), op="repair", task="none")


# --- taking a lock ----------------------------------------------------------


@pytest.mark.rule("LOCK-03")
@pytest.mark.parametrize("pid_now", ["gone", "another process"])
def test_the_lock_a_dead_process_left_goes_to_the_next_taker(
    lock: pathlib.Path, process_holder: ProcessHolder, pid_now: str
) -> None:
    _record(lock, process_holder.dead_pid() if pid_now == "gone" else process_holder.start().pid)

    with _take(lock):
        assert "holder=taker\n" in lock.read_text(encoding="utf-8")
        with lock.open("rb") as probe, pytest.raises(BlockingIOError):
            fcntl.flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)


@pytest.mark.rule("LOCK-03")
@pytest.mark.parametrize("recorded", [True, False], ids=["with a record", "without a record"])
def test_a_live_holders_lock_is_never_taken_or_removed_however_old_it_is(lock: pathlib.Path, recorded: bool) -> None:
    lock.touch()
    if recorded:
        _record(lock, os.getpid(), _start_time(os.getpid()))
    os.utime(lock, (0, 0))
    before = _on_disk(lock)

    with lock.open("rb") as held:  # a flock keeps out every other descriptor, this process's own included
        fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with pytest.raises(locks.LockContended):
            _take(lock)

        assert _on_disk(lock) == before


@pytest.fixture
def next_chain(two_project_root: pathlib.Path) -> Iterator[pathlib.Path]:
    """A lock file a live holder has taken, still beside the lock's path: the test moves it there."""
    path = two_project_root / "next-lock"
    _record(path, os.getpid(), _start_time(os.getpid()))
    with path.open("rb") as held:
        fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield path


@pytest.mark.rule("LOCK-07")
def test_a_holder_that_lets_go_late_leaves_the_next_holders_file(lock: pathlib.Path, next_chain: pathlib.Path) -> None:
    held = _take(lock)
    expected = _on_disk(next_chain)
    next_chain.replace(lock)

    held.release()

    assert _on_disk(lock) == expected


@pytest.mark.rule("LOCK-07")
def test_a_taker_does_not_replace_the_file_of_a_chain_that_took_the_lock_first(
    lock: pathlib.Path, next_chain: pathlib.Path, process_holder: ProcessHolder, monkeypatch: pytest.MonkeyPatch
) -> None:
    _record(lock, process_holder.dead_pid())
    expected = _on_disk(next_chain)
    real_flock = fcntl.flock

    def flock(fd: int, operation: int) -> None:
        # The taker has the dead holder's file open: the next chain takes the lock before the taker's flock.
        if next_chain.exists() and os.path.samestat(os.fstat(fd), lock.stat()):
            next_chain.replace(lock)
        real_flock(fd, operation)

    monkeypatch.setattr(locks.fcntl, "flock", flock)

    with pytest.raises(locks.LockContended):
        _take(lock)

    assert _on_disk(lock) == expected


# --- a release --------------------------------------------------------------


@pytest.mark.rule("LOCK-07")
def test_a_release_of_a_dead_holders_lock_leaves_the_file_of_a_chain_that_took_it_meanwhile(
    two_project_root: pathlib.Path,
    lock: pathlib.Path,
    next_chain: pathlib.Path,
    process_holder: ProcessHolder,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _record(lock, process_holder.dead_pid())
    expected = _on_disk(next_chain)
    real_take = locks._take_flock

    def take(fd: int) -> bool:
        next_chain.replace(lock)
        return real_take(fd)

    monkeypatch.setattr(locks, "_take_flock", take)

    locks.release_lock(OpsContext(two_project_root), NAME)

    assert _on_disk(lock) == expected


# --- a forced release -------------------------------------------------------


@pytest.mark.rule("LOCK-07")
@pytest.mark.parametrize("now_held_by", ["the next chain", "nobody"])
def test_force_signals_nobody_when_the_lock_changed_hands_since_it_was_read(
    two_project_root: pathlib.Path,
    lock: pathlib.Path,
    process_holder: ProcessHolder,
    monkeypatch: pytest.MonkeyPatch,
    now_held_by: str,
) -> None:
    first, second = process_holder.start(), process_holder.start()
    _record(lock, first.pid, _start_time(first.pid))
    next_lock = two_project_root / "next-lock"
    _record(next_lock, second.pid, _start_time(second.pid))
    expected = _on_disk(next_lock) if now_held_by == "the next chain" else None
    signaled = []

    def kill(pid: int, number: int) -> None:
        # The module asks whether the recorded pid lives once it has read the record: the lock changes hands there.
        if number != 0:
            signaled.append((pid, signal.Signals(number).name))
            return
        if now_held_by == "nobody":
            lock.unlink(missing_ok=True)
        elif next_lock.exists():
            next_lock.replace(lock)
        os.kill(pid, 0)

    monkeypatch.setattr(locks, "_kill", kill)

    with next_lock.open("rb") as held:
        fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
        released = locks.release_lock(OpsContext(two_project_root), NAME, force=True, grace_seconds=0)

    assert signaled == []
    assert _on_disk(lock) == expected
    assert released.outcome == "holder_let_go"


@pytest.mark.rule("LOCK-07")
@pytest.mark.parametrize("recorded", ["the holder", "its dead parent"])
def test_a_holder_that_has_not_let_go_when_the_wait_ends_keeps_its_lock(
    two_project_root: pathlib.Path,
    lock: pathlib.Path,
    process_holder: ProcessHolder,
    monkeypatch: pytest.MonkeyPatch,
    recorded: str,
) -> None:
    holder = process_holder.start(
        ["bash", "-c", _STUBBORN_HOLDER, "holder", str(lock)], stdout=subprocess.PIPE, text=True
    )
    assert holder.stdout.readline() == "held\n"
    _record(lock, holder.pid if recorded == "the holder" else process_holder.dead_pid())
    before = _on_disk(lock)
    pauses: list[float] = []
    monkeypatch.setattr(locks, "_sleep", pauses.append)

    with pytest.raises(locks.LockRefusal) as refused:
        locks.release_lock(OpsContext(two_project_root), NAME, force=True, grace_seconds=3)

    assert (refused.value.exit_code, refused.value.error) == (5, "release_locks.holder_not_released")
    assert sum(pauses) == 3
    assert _on_disk(lock) == before
    assert holder.stdout.readline() == "asked\n"
    assert holder.poll() is None


@pytest.mark.rule("LOCK-07")
def test_a_forced_release_fails_while_a_child_of_the_ended_holder_keeps_the_lock(
    two_project_root: pathlib.Path, lock: pathlib.Path, process_holder: ProcessHolder, monkeypatch: pytest.MonkeyPatch
) -> None:
    # SIGTERM ends the shell; its child inherited the lock's descriptor and stays.
    parent = 'exec 9>>"$1"; flock -n 9 || exit 3; cat <&0 & echo held; wait'
    holder = process_holder.start(["bash", "-c", parent, "holder", str(lock)], stdout=subprocess.PIPE, text=True)
    assert holder.stdout.readline() == "held\n"
    _record(lock, holder.pid, _start_time(holder.pid))
    before = _on_disk(lock)
    monkeypatch.setattr(locks, "_sleep", lambda _seconds: holder.wait(timeout=5))

    with pytest.raises(locks.LockRefusal) as refused:
        locks.release_lock(OpsContext(two_project_root), NAME, force=True, grace_seconds=2)

    assert (refused.value.exit_code, refused.value.error) == (5, "release_locks.holder_not_released")
    assert holder.returncode == -signal.SIGTERM
    assert _on_disk(lock) == before
