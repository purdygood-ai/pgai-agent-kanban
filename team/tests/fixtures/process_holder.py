"""
process_holder.py
=================
Keeps a process alive for the length of a test, and ends it at teardown.

A test that needs "a live pid" (a lock's owner, a running wake, a busy
agent) starts it here instead of with ``sleep 60``. The held process waits
on its standard input, so no clock is involved.

    def test_a_lock_of_a_live_owner_is_kept(process_holder):
        owner = process_holder.start()          # a Popen; owner.pid is alive
        gone = process_holder.dead_pid()        # a pid no process has

A command line that a check reads out of ``/proc`` goes in *argv*; the
command must wait by itself, as bash's ``read`` does on the held input:

    process_holder.start(["bash", "-c", "read -r _", "wake-batch.sh", "--agent=coder"])

Every process is started through ``session_guard.popen_in_guarded_session``:
it, and whatever it started, is gone after teardown and after a killed test
run alike.
"""

from __future__ import annotations

import subprocess
from collections.abc import Iterator, Sequence

import pytest

from tests.fixtures.session_guard import end_guarded_session, popen_in_guarded_session


class ProcessHolder:
    """Starts processes that stay alive until :meth:`end` or :meth:`end_all`."""

    def __init__(self) -> None:
        self._held: list[subprocess.Popen] = []

    def start(self, argv: Sequence[str] = ("cat",), **popen_kwargs: object) -> subprocess.Popen:
        """Start *argv* (by default ``cat``) with its standard input held open; returns the Popen.

        *popen_kwargs* go to Popen (``env=``, ``cwd=``, ``stdout=``).
        """
        popen_kwargs.setdefault("stdin", subprocess.PIPE)
        proc = popen_in_guarded_session(list(argv), **popen_kwargs)
        self._held.append(proc)
        return proc

    def end(self, proc: subprocess.Popen) -> None:
        """End *proc* and all it started; harmless when it has already exited."""
        end_guarded_session(proc)
        proc.wait()
        for stream in (proc.stdin, proc.stdout, proc.stderr):
            if stream is not None:
                stream.close()

    def dead_pid(self) -> int:
        """The pid of a process that ran and is gone."""
        proc = subprocess.Popen(["true"])
        proc.wait()
        return proc.pid

    def end_all(self) -> None:
        """End every process this holder started."""
        while self._held:
            self.end(self._held.pop())


@pytest.fixture
def process_holder() -> Iterator[ProcessHolder]:
    """Pytest fixture: a ProcessHolder whose processes are ended at teardown."""
    holder = ProcessHolder()
    try:
        yield holder
    finally:
        holder.end_all()
