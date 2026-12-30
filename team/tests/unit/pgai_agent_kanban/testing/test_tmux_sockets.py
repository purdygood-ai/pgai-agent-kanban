"""Tests of pgai_agent_kanban/testing/tmux_sockets.py: which tmux servers and sockets the sweep may remove."""

from __future__ import annotations

import os
import socket
from collections.abc import Iterator
from pathlib import Path

import pytest

from pgai_agent_kanban.testing import tmux_sockets


class SocketDir:
    """A tmux socket directory; a listening socket stands for a live server, a closed one for a dead server."""

    def __init__(self, path: Path, now: int) -> None:
        self.path = path
        self._now = now
        self._servers: dict[str, socket.socket] = {}

    def add(self, name: str, *, live: bool, age: float = 3600) -> None:
        """Make the socket *name*, *age* seconds old."""
        server = socket.socket(socket.AF_UNIX)
        server.bind(str(self.path / name))
        if live:
            server.listen()
            self._servers[name] = server
        else:
            server.close()
        os.utime(self.path / name, (self._now - age,) * 2)

    def stop(self, _tmux: str, path: Path) -> str:
        """End the server on *path*, in place of tmux's kill-server; the empty answer means it ended."""
        self._servers.pop(path.name).close()
        return ""

    @property
    def names(self) -> set[str]:
        return {path.name for path in self.path.iterdir()}

    @property
    def live(self) -> set[str]:
        return set(self._servers)

    def close(self) -> None:
        for server in self._servers.values():
            server.close()


@pytest.fixture
def sockets(short_tmux_tmpdir: Path, fixed_clock) -> Iterator[SocketDir]:
    directory = SocketDir(short_tmux_tmpdir, fixed_clock.epoch)
    yield directory
    directory.close()


@pytest.mark.rule("TEST-10")
def test_a_dead_servers_socket_is_removed(sockets, fixed_clock):
    sockets.add("pgai-demo-old", live=False)
    tmux_sockets.sweep_stale_sockets(sockets.path, now=fixed_clock.epoch)
    assert sockets.names == set()


@pytest.mark.rule("TEST-10")
def test_a_live_servers_socket_and_a_file_not_of_a_test_run_stay_however_old(sockets, fixed_clock):
    sockets.add("pgai-demo-live", live=True)
    sockets.add("default", live=False)
    (sockets.path / "pgai-notes").touch()
    os.utime(sockets.path / "pgai-notes", (0, 0))
    tmux_sockets.sweep_stale_sockets(sockets.path, now=fixed_clock.epoch)
    assert sockets.names == {"pgai-demo-live", "default", "pgai-notes"}


@pytest.mark.rule("TEST-10")
def test_only_a_server_whose_test_process_is_dead_is_ended_and_at_any_age(sockets, fixed_clock, process_holder):
    dead = process_holder.dead_pid()
    leftovers = {f"pgai-test-{dead}-ab12": 0, f"pgai-test-{dead}-cd34": 3600}
    kept = {
        f"pgai-test-{os.getpid()}-ab12",  # its test runs
        "pgai-test-1-ab12",  # a live process this user may not signal
        "pgai-test-0-ab12",  # no process id
        f"pgai-test-{dead}",  # not a name a test gives
        f"pgai-demo-{dead}-ab12",
        "board",
    }
    for name, age in leftovers.items():
        sockets.add(name, live=True, age=age)
    for name in kept:
        sockets.add(name, live=True)
    tmux_sockets.end_leftover_servers([sockets.path], now=fixed_clock.epoch, tmux="tmux", kill=sockets.stop)
    assert sockets.live == kept
    assert sockets.names == kept


@pytest.mark.rule("TEST-10")
def test_another_users_servers_and_sockets_are_left_alone(sockets, fixed_clock, process_holder, monkeypatch):
    server, stale = (f"pgai-test-{process_holder.dead_pid()}-{end}" for end in ("ab12", "cd34"))
    sockets.add(server, live=True)
    sockets.add(stale, live=False)
    # The sweep asks who it runs as; the files stay this user's, so they are another user's to it.
    other = os.getuid() + 1
    monkeypatch.setattr(tmux_sockets.os, "getuid", lambda: other)
    tmux_sockets.end_leftover_servers([sockets.path], now=fixed_clock.epoch, tmux="tmux", kill=sockets.stop)
    tmux_sockets.sweep_stale_sockets(sockets.path, now=fixed_clock.epoch)
    monkeypatch.undo()
    assert sockets.live == {server}
    assert sockets.names == {server, stale}
