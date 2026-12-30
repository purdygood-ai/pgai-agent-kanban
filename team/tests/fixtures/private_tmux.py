"""
private_tmux.py
===============
A tmux server of the test's own: its own socket name in its own socket
directory, never the operator's server. Both are gone after teardown.

    def test_a_pane_shows_the_text(private_tmux):
        private_tmux.new_session("board", "printf ready; exec cat", width=120, height=40)
        wait_until(lambda: "ready" in private_tmux.run("capture-pane", "-p", "-t", "board").stdout)

No server runs until ``new_session`` starts one. A script under test that
calls plain ``tmux`` gets ``private_tmux.env`` in its environment: with that
``TMUX_TMPDIR`` even the default socket is inside the private directory, and
teardown stops a server the script started there too. ``private_tmux.run``
talks to the named socket; ``run(..., default_socket=True)`` to the one such
a script used.

``private_tmux.home`` is a home folder inside the socket directory: ``run``
gives it as ``HOME``, with no ``HISTFILE``, so a server it starts hands every
pane a scratch home and no interactive shell there writes to the caller's
history. Each process must still set its own history settings; the server's
environment hides nothing a pane leaves out.

A host without tmux skips the test with the shared narration
(binary_guard.require_binary).
"""

from __future__ import annotations

import contextlib
import dataclasses
import os
import pathlib
import subprocess
import uuid
from collections.abc import Iterator

import pytest

from tests.fixtures.binary_guard import require_binary, teardown_private_tmux


@dataclasses.dataclass(frozen=True)
class PrivateTmux:
    """One private server: the tmux binary, the socket name, the variables that place the socket and its home."""

    tmux: str
    socket_name: str
    env: dict[str, str]
    home: str

    def run(self, *args: str, default_socket: bool = False) -> subprocess.CompletedProcess:
        """Run one tmux command on the private server; returns the finished process (text output)."""
        # TMUX names the server the test run itself sits in and HISTFILE the caller's history: neither reaches
        # the child, whose home is the test's own.
        withheld = ("TMUX", "TMUX_PANE", "HISTFILE")
        inherited = {name: value for name, value in os.environ.items() if name not in withheld}
        env = inherited | {"HOME": self.home} | self.env
        socket = [] if default_socket else ["-L", self.socket_name]
        return subprocess.run(
            [self.tmux, "-f", "/dev/null", *socket, *args], capture_output=True, text=True, timeout=10, env=env
        )

    def new_session(self, name: str, command: str = "exec cat", *, width: int = 200, height: int = 50) -> None:
        """Start a detached session running *command*, which must not exit while the session is needed."""
        size = ("-x", str(width), "-y", str(height))
        # tmux 3.2 gives a new server's first detached session its default size, so the size is set again.
        done = self.run("new-session", "-d", "-s", name, *size, command, ";", "resize-window", "-t", name, *size)
        assert done.returncode == 0, f"tmux new-session failed: {done.stderr}"


@contextlib.contextmanager
def private_tmux_server(socket_dir: pathlib.Path) -> Iterator[PrivateTmux]:
    """Yield a PrivateTmux with its socket under *socket_dir*; stop the server and remove its socket on exit."""
    guard = require_binary("tmux", label="private-tmux")
    # The name shape pgai_agent_kanban.testing.tmux_sockets recognizes as a test's own server.
    name = f"pgai-test-{os.getpid()}-{uuid.uuid4().hex[:8]}"
    home = socket_dir / "home"
    home.mkdir(exist_ok=True)
    server = PrivateTmux(guard.path, name, {"TMUX_TMPDIR": str(socket_dir)}, str(home))
    try:
        yield server
    finally:
        teardown_private_tmux(guard, name, env={**os.environ, **server.env})


@pytest.fixture
def private_tmux(short_tmux_tmpdir: pathlib.Path) -> Iterator[PrivateTmux]:
    """Pytest fixture: a tmux server of the test's own, on its own socket."""
    with private_tmux_server(short_tmux_tmpdir) as server:
        yield server
