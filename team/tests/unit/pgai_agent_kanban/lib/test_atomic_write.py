"""Tests of team/pgai_agent_kanban/lib/atomic_write.py: whole-file replacement and the serialized update lock."""

from __future__ import annotations

import codecs
import contextlib
import errno
import fcntl
import os
import pathlib
from collections.abc import Iterator

import pytest

from pgai_agent_kanban.lib.atomic_write import atomic_write, serialized_update

OLD = "old first\nold last\n"
NEW = "new first\nnew last\n"
#: A character UTF-8 cannot encode: the encoder stops on it half way through the text.
UNENCODABLE = "\udcff"


@pytest.fixture(params=[True, False], ids=["existing-file", "new-file"])
def target(request: pytest.FixtureRequest, tmp_path: pathlib.Path) -> pathlib.Path:
    """A status file alone in its folder: once with old content, once not there yet."""
    path = tmp_path / "task" / "status.md"
    path.parent.mkdir()
    if request.param:
        path.write_text(OLD, encoding="utf-8")
    return path


def folder(target: pathlib.Path) -> dict[str, str]:
    """Every file beside *target*, itself included, with its content."""
    return {path.name: path.read_text(encoding="utf-8") for path in target.parent.iterdir()}


@pytest.mark.rule("COMMON-03")
def test_a_reader_during_the_write_sees_no_part_of_the_new_content(target: pathlib.Path):
    before = folder(target)
    during = []

    def read_half_way(error: UnicodeEncodeError) -> tuple[str, int]:
        """The encoder's error handler: runs while the text is being written."""
        during.append(folder(target))
        return "", error.end

    codecs.register_error("atomic-write-reader", read_half_way)
    atomic_write(target, f"new first\n{UNENCODABLE}new last\n", errors="atomic-write-reader")

    assert len(during) == 1
    assert during[0].get(target.name) == before.get(target.name)
    # The one other file is the temp file: it is made beside the target, not in the temp root.
    assert len(during[0].keys() - {target.name}) == 1
    assert folder(target) == {target.name: NEW}


@pytest.mark.rule("COMMON-03")
def test_a_reader_that_opened_the_file_before_the_write_reads_the_whole_old_content(tmp_path: pathlib.Path):
    path = tmp_path / "status.md"
    path.write_text(OLD, encoding="utf-8")

    with path.open(encoding="utf-8") as reader:
        atomic_write(path, NEW)
        seen = reader.read()

    assert (seen, path.read_text(encoding="utf-8")) == (OLD, NEW)


@pytest.mark.rule("COMMON-03")
@pytest.mark.parametrize("failure", ["half-way-through-the-text", "disk-full"])
def test_a_failed_write_leaves_the_folder_as_it_was(
    target: pathlib.Path, monkeypatch: pytest.MonkeyPatch, failure: str
):
    before = folder(target)
    content, expected = f"new first\n{UNENCODABLE}new last\n", UnicodeEncodeError
    if failure == "disk-full":
        content, expected = NEW, OSError

        def no_space(_fd: int) -> None:
            raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))

        monkeypatch.setattr(os, "fsync", no_space)

    with pytest.raises(expected):
        atomic_write(target, content)

    assert folder(target) == before


@contextlib.contextmanager
def forked_child() -> Iterator[None]:
    """A forked copy of this process, holding every open descriptor, alive until the block ends."""
    read_end, write_end = os.pipe()
    pid = os.fork()
    if pid == 0:
        os.close(write_end)
        os.read(read_end, 1)  # returns when the parent closes its end, or dies
        os._exit(0)
    os.close(read_end)
    try:
        yield
    finally:
        os.close(write_end)
        os.waitpid(pid, 0)


def is_free(waiter: int) -> bool:
    """Whether a writer waiting on the open lock file *waiter* gets the lock now."""
    try:
        fcntl.flock(waiter, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return False
    return True


@pytest.mark.rule("COMMON-03")
@pytest.mark.filterwarnings("ignore:.*fork.*:DeprecationWarning")  # the forked child only waits on a pipe
@pytest.mark.parametrize("forks", [False, True], ids=["no-child", "forked-child-still-running"])
def test_a_waiting_writer_gets_the_lock_once_the_holder_is_done(tmp_path: pathlib.Path, forks: bool):
    lock = tmp_path / "ledger.md.lock"
    with contextlib.ExitStack() as cleanup:
        with serialized_update(lock, holder="first-writer", op="append"):
            waiter = os.open(lock, os.O_RDWR)
            cleanup.callback(os.close, waiter)
            if forks:
                cleanup.enter_context(forked_child())
            free_during = is_free(waiter)
        free_after = is_free(waiter)

    assert (free_during, free_after) == (False, True)


@pytest.mark.rule("COMMON-03")
def test_a_waiter_that_got_the_lock_of_a_removed_file_still_keeps_other_writers_out(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
):
    lock = tmp_path / "ledger.md.lock"
    real_flock = fcntl.flock
    removals = []

    def flock_as_the_holder_leaves(fd: int, operation: int) -> None:
        """The first lock comes free as its holder ends, and the holder removes the file."""
        real_flock(fd, operation)
        if not removals:
            removals.append(lock)
            lock.unlink()

    monkeypatch.setattr(fcntl, "flock", flock_as_the_holder_leaves)
    with serialized_update(lock, holder="waiter", op="append"):
        other = os.open(lock, os.O_RDWR | os.O_CREAT)
        try:
            other_gets_in = is_free(other)
        finally:
            os.close(other)

    assert removals == [lock]
    assert not other_gets_in


@pytest.mark.rule("COMMON-03")
def test_the_lock_is_free_after_an_update_that_failed(tmp_path: pathlib.Path):
    lock = tmp_path / "ledger.md.lock"
    with contextlib.ExitStack() as cleanup:
        with pytest.raises(OSError, match="disk full"):
            with serialized_update(lock, holder="first-writer", op="append"):
                waiter = os.open(lock, os.O_RDWR)
                cleanup.callback(os.close, waiter)
                raise OSError("disk full")

        assert is_free(waiter)
