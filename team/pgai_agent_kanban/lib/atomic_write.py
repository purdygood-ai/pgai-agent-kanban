"""
atomic_write.py — the one atomic file writer for the kanban's Python code.

Every module that replaces a file's whole contents (status.md, queue files,
ledgers, bug reports, release-state.md) calls ``atomic_write`` rather than
carrying its own temp-file-and-rename copy.

How it writes
-------------
1. A scratch file is created with ``tempfile.mkstemp`` in the SAME directory
   as the target, so the final rename never crosses a filesystem boundary.
2. The content is written, flushed, and ``os.fsync``-ed before the file is
   closed, so the bytes are on disk before they become visible.
3. ``os.replace`` renames the scratch file over the target. POSIX guarantees
   that rename is atomic: a concurrent reader sees either the old complete
   file or the new complete file, never a partial one.

On any failure the scratch file is removed and the ``OSError`` propagates
unchanged. Callers that report failures through their own error type catch
``OSError`` at the call site and wrap it there.

A rewritten file keeps its mode and a link stays a link. The scratch file
is created by ``mkstemp`` (mode 0600 under the usual umask) and is given
the permission bits of the file it replaces before the rename, so a
``status.md`` at 0664 stays at 0664 and a private file at 0600 or 0400
stays private. A file that does not exist yet gets 0600. A caller that
passes ``preserve_mode=False`` gets 0600 whatever the old mode was. A
target that is a symbolic link is resolved first, through every link in
the chain, and the scratch file is made beside the last file, so the link
is kept and the file it points to gets the new text, also when that file
does not exist yet. A link that loops, or that points into a folder that
does not exist, is refused with an ``OSError`` naming the link; nothing
is written.

Serializing a read-change-write
-------------------------------
The rename keeps every read whole, but two writers that each read the file,
change it in memory and rename their version over it can still lose one
change: the later rename discards what the earlier one added. A writer that
rebuilds the file from what it read holds ``serialized_update`` around the
read and the write. It takes an exclusive ``fcntl.flock`` on a lock file
beside the target, WAITING for it rather than failing, and records who holds
it (``holder``, ``pid``, ``op``, ``task``) in that file. The lock is
advisory; the file exists only while it is held and is removed as the block
ends, and the lock is released explicitly then, so a child process forked
inside the block does not keep it held. A holder that dies releases it.
Readers take no lock.

Public API:
    atomic_write(target, content, *, prefix=..., encoding="utf-8",
                 errors="strict", preserve_mode=True) -> None
    serialized_update(lock_path, *, holder, op, task="none") -> context manager

Usage:
    from pgai_agent_kanban.lib.atomic_write import atomic_write

    try:
        atomic_write(status_file, new_text, prefix=".task_status_tmp_")
    except OSError as exc:
        raise MyError(f"failed writing {status_file}: {exc}") from exc

    with serialized_update(f"{ledger}.lock", holder="my-writer", op="append"):
        text = read(ledger)
        atomic_write(ledger, text + block)
"""

from __future__ import annotations

import contextlib
import errno
import fcntl
import os
import stat
import tempfile
from collections.abc import Iterator
from typing import Union

__all__ = ["DEFAULT_PREFIX", "atomic_write", "serialized_update"]

#: Scratch-file name prefix used when the caller does not name its own.
#: Leading dot keeps the scratch file out of casual directory listings.
DEFAULT_PREFIX = ".atomic_write_tmp_"

_PathLike = Union[str, "os.PathLike[str]"]


def atomic_write(
    target: _PathLike,
    content: str,
    *,
    prefix: str = DEFAULT_PREFIX,
    encoding: str = "utf-8",
    errors: str = "strict",
    preserve_mode: bool = True,
) -> None:
    """Replace *target*'s contents with *content* atomically.

    The parent directory of *target* must already exist; a missing directory
    is an ``OSError`` like any other write failure.

    Args:
        target:   Destination path (``str`` or ``os.PathLike``). It need not
                  exist yet; if it does, it is replaced. A symbolic link is
                  kept: the last file of its chain gets the new text.
        content:  Text to write.
        prefix:   Scratch-file name prefix inside the target's directory.
                  Callers pass a module-specific prefix so a scratch file
                  left by a killed process names its writer.
        encoding: Text encoding for *content*.
        errors:   The encoder's error handler (``str.encode``'s *errors*).
                  ``strict`` raises on a character *encoding* cannot
                  represent; ``surrogateescape`` writes back the original
                  bytes of text decoded with that same handler.
        preserve_mode: When True (the default) and *target* exists, the
                  new file keeps *target*'s permission bits instead of the
                  scratch file's 0600. A *target* that does not exist yet
                  gets 0600 either way.

    Raises:
        OSError: *target* is a link that loops or points into a folder that
            does not exist, or the scratch file could not be created,
            written, synced, or renamed over *target*. The scratch file has
            been removed and *target* is untouched.
        UnicodeEncodeError: *content* holds a character the encoder cannot
            write under *errors*; the scratch file has been removed and
            *target* is untouched.
    """
    target_str = os.fspath(target)
    try:
        found = os.lstat(target_str)
    except FileNotFoundError:
        found = None
    if found is not None and stat.S_ISLNK(found.st_mode):
        target_str = _link_destination(target_str)
        try:
            found = os.stat(target_str)
        except FileNotFoundError:
            found = None
    target_dir = os.path.dirname(os.path.abspath(target_str))
    tmp_path = None
    try:
        target_mode = None
        if preserve_mode and found is not None:
            target_mode = stat.S_IMODE(found.st_mode)
        fd, tmp_path = tempfile.mkstemp(prefix=prefix, dir=target_dir)
        with os.fdopen(fd, "w", encoding=encoding, errors=errors) as handle:
            if target_mode is not None:
                os.fchmod(handle.fileno(), target_mode)
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, target_str)
        tmp_path = None
    finally:
        if tmp_path is not None:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass


def _link_destination(link: str) -> str:
    """The last file of the link chain that starts at *link*.

    The file need not exist yet, but its folder must.

    Raises:
        OSError: the chain loops (``ELOOP``) or ends in a folder that does
            not exist (``ENOENT``); the error names *link*.
    """
    destination = os.path.realpath(link)
    if os.path.islink(destination):
        raise OSError(errno.ELOOP, "symbolic link loops; nothing written", link)
    if not os.path.isdir(os.path.dirname(destination)):
        raise OSError(
            errno.ENOENT,
            f"symbolic link points to {destination}, whose folder does not exist; nothing written",
            link,
        )
    return destination


@contextlib.contextmanager
def serialized_update(lock_path: _PathLike, *, holder: str, op: str, task: str = "none") -> Iterator[None]:
    """Hold an exclusive advisory lock on *lock_path* for one read-change-write.

    The lock file's directory is created when missing. The call waits until
    no other holder has the lock, then writes ``holder``, ``pid``, ``op`` and
    ``task`` lines into the lock file so a wedged holder can be named. When
    the block ends the lock file is removed while still locked, then
    unlocked with ``LOCK_UN`` before its descriptor is closed, so it exists
    only while someone holds it and leaves nothing behind. Unlocking rather
    than only closing releases the lock even when a process forked inside
    the block still holds an inherited copy of the descriptor: ``flock``
    locks belong to the open file description, which that child shares. A
    waiter that wakes on a removed file opens the path again; a
    holder that dies releases its ``flock`` with its last descriptor, and its
    leftover file is taken over by the next caller. A provenance line that
    cannot be written leaves the lock held all the same.

    Args:
        lock_path: The lock file, conventionally ``<target>.lock`` or a dot
                   file beside the target.
        holder:    The program taking the lock.
        op:        What it is about to change.
        task:      The task the change is for; the literal ``none`` when it
                   is not scoped to one task.

    Raises:
        OSError: the lock file could not be created, opened or locked.
    """
    lock_str = os.fspath(lock_path)
    os.makedirs(os.path.dirname(os.path.abspath(lock_str)), exist_ok=True)
    while True:
        fd = os.open(lock_str, os.O_RDWR | os.O_CREAT, 0o644)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            try:
                current = os.stat(lock_str)
            except FileNotFoundError:
                current = None
            opened = os.fstat(fd)
        except BaseException:
            os.close(fd)
            raise
        if current is not None and (current.st_dev, current.st_ino) == (opened.st_dev, opened.st_ino):
            break
        # The holder before this one removed the file this descriptor locks.
        os.close(fd)
    try:
        record = f"holder={holder}\npid={os.getpid()}\nop={op}\ntask={task or 'none'}\n"
        try:
            os.ftruncate(fd, 0)
            os.pwrite(fd, record.encode("utf-8"), 0)
        except OSError:
            pass
        yield
    finally:
        try:
            os.unlink(lock_str)
        except OSError:
            pass
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        except OSError:
            # Closing the descriptor below still releases the lock unless a
            # forked child shares it; never let the release mask the block's
            # own outcome.
            pass
        os.close(fd)
