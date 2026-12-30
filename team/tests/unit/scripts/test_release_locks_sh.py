"""Tests of ``scripts/release-locks.sh``: listing locks, and releasing one without freeing a held one.

The script runs over real lock files; a process of the test holds the flock
of those that are held.
"""

from __future__ import annotations

import pathlib
import select
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor

import pytest

from tests.fixtures.deadline_wait import wait_until
from tests.fixtures.process_holder import ProcessHolder
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import BashResult, run_bash

NAME = "repo-wake-project-a"
TASK = "CODER-20260115-001-step"

# Takes the flock of the file it is given and says so. Then it either waits
# until it is ended, or ("releases") waits to be asked with SIGTERM, says so,
# and lets go of the lock once a line is there on its standard input.
_HOLDER = """\
import fcntl, pathlib, signal, sys
lock = pathlib.Path(sys.argv[1])
releases = sys.argv[2] == "releases"
if releases:
    signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGTERM})
held = lock.open("a")
fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
print("held", flush=True)
if releases:
    signal.sigwait({signal.SIGTERM})
    print("asked", flush=True)
sys.stdin.readline()
if releases:
    lock.unlink()
"""


@pytest.fixture
def lock(two_project_root: pathlib.Path) -> pathlib.Path:
    """The path of one project's repo lock; no file is there yet."""
    return two_project_root / "locks" / f"{NAME}.lock"


def _hold(process_holder: ProcessHolder, lock: pathlib.Path, how: str = "stays") -> subprocess.Popen:
    """A process that holds the flock of *lock*."""
    argv = [sys.executable, "-c", _HOLDER, str(lock), how]
    holder = process_holder.start(argv, stdout=subprocess.PIPE, text=True)
    assert holder.stdout.readline() == "held\n"
    return holder


def _record(lock: pathlib.Path, pid: int, pid_start: str = "") -> None:
    """Write *lock*'s record, in place, so the flock on the file stays as it is."""
    start = f"pid_start={pid_start}\n" if pid_start else ""
    lock.write_text(
        f"holder=wake\npid={pid}\nop=task-run\ntask={TASK}\nacquired_at=2026-01-15T11:00:00Z\n{start}", encoding="utf-8"
    )


def _start_time(pid: int) -> str:
    """The kernel's start time of *pid*: field 22 of its stat line, counted past the command name."""
    return pathlib.Path(f"/proc/{pid}/stat").read_text(encoding="utf-8").rpartition(") ")[2].split()[19]


def _release_locks(tmp_path: pathlib.Path, root: pathlib.Path, args: str = "") -> BashResult:
    """Run the script over *root* with *args*."""
    env = build_scrubbed_env(
        home_dir=tmp_path,
        extra_env={
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp"),
            "KILL_GRACE_SECONDS": "1",
        },
    )
    return run_bash(tmp_path, f"bash scripts/release-locks.sh {args}", base_env=env)


def _locks_on_disk(root: pathlib.Path) -> dict[str, tuple[int, int, bytes]]:
    """Every file in the lock folders of *root*: its inode, its modification time and its bytes."""
    files = [path for path in root.rglob("*") if "locks" in path.relative_to(root).parts[:-1] and path.is_file()]
    return {str(path): (path.stat().st_ino, path.stat().st_mtime_ns, path.read_bytes()) for path in files}


@pytest.mark.rule("LOCK-07")
def test_the_listing_shows_every_lock_and_changes_none(
    two_project_root: pathlib.Path, tmp_path: pathlib.Path, lock: pathlib.Path, process_holder: ProcessHolder
):
    holder = _hold(process_holder, lock)
    _record(lock, holder.pid, _start_time(holder.pid))
    left_over = two_project_root / "locks" / "repo-wake-project-b.lock"
    _record(left_over, process_holder.dead_pid())
    without_record = two_project_root / "projects" / "project-a" / "locks" / "operator-inbox-project-a.lock"
    without_record.parent.mkdir(exist_ok=True)
    without_record.touch()
    before = _locks_on_disk(two_project_root)

    result = _release_locks(tmp_path, two_project_root)

    assert result.returncode == 0, result.stderr
    entries = {path: body for path, _, body in (part.partition("\n") for part in result.stdout.split("lock: ")[1:])}
    assert set(entries) == {str(lock), str(left_over), str(without_record)}
    assert f"pid {holder.pid}" in entries[str(lock)] and TASK in entries[str(lock)]
    assert "stale" in entries[str(left_over)] and "stale" not in entries[str(lock)]
    assert "unparseable" in entries[str(without_record)]
    assert _locks_on_disk(two_project_root) == before
    assert holder.poll() is None


@pytest.mark.rule("LOCK-07")
def test_a_lock_a_dead_holder_left_behind_is_released(
    two_project_root: pathlib.Path, tmp_path: pathlib.Path, lock: pathlib.Path, process_holder: ProcessHolder
):
    _record(lock, process_holder.dead_pid())

    result = _release_locks(tmp_path, two_project_root, f"--release {NAME}")

    assert result.returncode == 0, result.stderr
    assert lock.read_bytes() == b""


@pytest.mark.rule("LOCK-07")
@pytest.mark.parametrize(
    ("recorded", "error"),
    [("holder", "release_locks.holder_alive"), ("dead parent", "release_locks.orphan_holder")],
    ids=["live-holder", "dead-holder-with-its-descriptor-still-held"],
)
def test_a_lock_still_held_is_not_released_without_force(
    two_project_root: pathlib.Path,
    tmp_path: pathlib.Path,
    lock: pathlib.Path,
    process_holder: ProcessHolder,
    recorded: str,
    error: str,
):
    holder = _hold(process_holder, lock)
    if recorded == "holder":
        _record(lock, holder.pid, _start_time(holder.pid))
    else:
        _record(lock, process_holder.dead_pid())
    before = _locks_on_disk(two_project_root)

    result = _release_locks(tmp_path, two_project_root, f"--release {NAME}")

    assert (result.returncode, error in result.stderr) == (4, True), result.stderr
    assert str(holder.pid) in result.stderr
    assert _locks_on_disk(two_project_root) == before
    assert holder.poll() is None


@pytest.mark.rule("LOCK-07")
def test_force_asks_a_live_holder_and_waits_for_it_to_let_go(
    two_project_root: pathlib.Path, tmp_path: pathlib.Path, lock: pathlib.Path, process_holder: ProcessHolder
):
    holder = _hold(process_holder, lock, "releases")
    _record(lock, holder.pid, _start_time(holder.pid))
    before = _locks_on_disk(two_project_root)

    with ThreadPoolExecutor(max_workers=1) as pool:
        release = pool.submit(_release_locks, tmp_path, two_project_root, f"--release {NAME} --force")
        wait_until(
            lambda: release.done() or select.select([holder.stdout], [], [], 0)[0], limit=8, what="the holder's signal"
        )
        assert not release.done(), release.result().stderr
        assert holder.stdout.readline() == "asked\n"
        while_waiting = _locks_on_disk(two_project_root)
        waits = not release.done()
        holder.stdin.write("\n")
        holder.stdin.flush()
        result = release.result()

    assert waits and while_waiting == before
    assert result.returncode == 0, result.stderr
    assert holder.wait() == 0
    # The bound it names is twice kill_grace_seconds (1 here) plus 10 seconds, so a holder may use its own grace first.
    assert " 12s " in result.stdout


@pytest.mark.rule("LOCK-07")
def test_force_asks_the_process_that_keeps_a_dead_holders_descriptor(
    two_project_root: pathlib.Path, tmp_path: pathlib.Path, lock: pathlib.Path, process_holder: ProcessHolder
):
    child = _hold(process_holder, lock, "releases")
    _record(lock, process_holder.dead_pid())
    # It lets go as soon as it is asked.
    child.stdin.write("\n")
    child.stdin.flush()

    result = _release_locks(tmp_path, two_project_root, f"--release {NAME} --force")

    assert result.returncode == 0, result.stderr
    assert (child.stdout.readline(), child.wait()) == ("asked\n", 0)


@pytest.mark.rule("LOCK-07")
def test_force_takes_a_recorded_pid_with_another_start_time_for_a_dead_holder_and_asks_the_real_one(
    two_project_root: pathlib.Path, tmp_path: pathlib.Path, lock: pathlib.Path, process_holder: ProcessHolder
):
    holder = _hold(process_holder, lock, "releases")
    bystander = process_holder.start()
    _record(lock, bystander.pid, "1")
    # It lets go as soon as it is asked.
    holder.stdin.write("\n")
    holder.stdin.flush()

    result = _release_locks(tmp_path, two_project_root, f"--release {NAME} --force")

    assert result.returncode == 0, result.stderr
    assert bystander.poll() is None
    assert (holder.stdout.readline(), holder.wait()) == ("asked\n", 0)


@pytest.mark.rule("LOCK-07")
def test_force_signals_nobody_when_the_record_has_no_start_time_and_its_pid_does_not_have_the_file_open(
    two_project_root: pathlib.Path, tmp_path: pathlib.Path, lock: pathlib.Path, process_holder: ProcessHolder
):
    holder = _hold(process_holder, lock)
    bystander = process_holder.start()
    _record(lock, bystander.pid)
    before = _locks_on_disk(two_project_root)

    result = _release_locks(tmp_path, two_project_root, f"--release {NAME} --force")

    assert (bystander.poll(), holder.poll()) == (None, None), result.stdout
    assert (result.returncode, "release_locks.holder_unverified" in result.stderr) == (5, True), result.stderr
    assert _locks_on_disk(two_project_root) == before


@pytest.mark.rule("LOCK-07")
def test_a_name_that_fits_several_locks_is_refused(
    two_project_root: pathlib.Path, tmp_path: pathlib.Path, lock: pathlib.Path, process_holder: ProcessHolder
):
    _record(lock, process_holder.dead_pid())
    _record(two_project_root / "locks" / "repo-wake-project-b.lock", process_holder.dead_pid())
    before = _locks_on_disk(two_project_root)

    result = _release_locks(tmp_path, two_project_root, "--release repo-wake")

    assert (result.returncode, "release_locks.ambiguous" in result.stderr) == (2, True), result.stderr
    assert NAME in result.stderr and "repo-wake-project-b" in result.stderr
    assert _locks_on_disk(two_project_root) == before


@pytest.mark.rule("LOCK-07")
@pytest.mark.parametrize(
    "args",
    ["--release", '--release ""', "--release=", "--release --force"],
    ids=["nothing-after-it", "empty-name", "empty-after-equals", "a-flag-after-it"],
)
def test_release_without_a_lock_name_is_a_usage_error(
    two_project_root: pathlib.Path, tmp_path: pathlib.Path, lock: pathlib.Path, process_holder: ProcessHolder, args: str
):
    _record(lock, process_holder.dead_pid())
    before = _locks_on_disk(two_project_root)

    result = _release_locks(tmp_path, two_project_root, args)

    assert (result.returncode, result.stdout) == (1, ""), result.stderr
    assert "release_locks.release_required" in result.stderr
    assert _locks_on_disk(two_project_root) == before
