"""
board_build_lock.py
====================
The board snapshot's build lock (``<snapshot>.lock``, taken by
``team/scripts/lib/dashboard/column_render_board.sh`` through
``lib/lock_provenance.sh``) as a test sets it up.

A column counts a builder as running only while the lock file's flock is
held AND its record names a live process, so a test standing in for a
builder must do both: ``held_board_build_lock`` writes the record and holds
an exclusive flock on that file for the ``with`` block, the way a real
builder holds it while it builds. ``write_board_build_lock_record`` writes
the record alone -- the file a killed builder leaves behind.
"""

from __future__ import annotations

import fcntl
import os
import pathlib
from collections.abc import Iterator
from contextlib import contextmanager


def board_build_lock_path(snapshot: pathlib.Path) -> pathlib.Path:
    """The build lock path for <snapshot>."""
    return pathlib.Path(f"{snapshot}.lock")


def write_board_build_lock_record(snapshot: pathlib.Path, pid: int) -> pathlib.Path:
    """Write a build-lock record naming <pid>, with no flock held, and return its path."""
    lock = board_build_lock_path(snapshot)
    lock.write_text(
        f"holder=dashboard\npid={pid}\nop=board-snapshot-build\ntask=none\nacquired_at=2026-01-01T00:00:00Z\n",
        encoding="utf-8",
    )
    return lock


@contextmanager
def held_board_build_lock(snapshot: pathlib.Path) -> Iterator[pathlib.Path]:
    """Hold <snapshot>'s build lock as a builder that never finishes: a record
    naming this (live) test process, and an exclusive flock on that file until
    the block exits."""
    lock = write_board_build_lock_record(snapshot, os.getpid())
    fd = os.open(lock, os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield lock
    finally:
        os.close(fd)
