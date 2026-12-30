"""Tests of tests/fixtures/private_tmux.py."""

from __future__ import annotations

import os
import pathlib
import subprocess

import pytest

from tests.fixtures.binary_guard import short_tmux_tmpdir
from tests.fixtures.deadline_wait import wait_until
from tests.fixtures.private_tmux import private_tmux_server

pytestmark = pytest.mark.rule("TEST-29")


def _sockets(directory: pathlib.Path) -> list[pathlib.Path]:
    return [path for path in directory.rglob("*") if path.is_socket()]


def test_the_server_and_its_socket_are_gone_after_teardown(short_tmux_tmpdir: pathlib.Path):
    with private_tmux_server(short_tmux_tmpdir) as server:
        server.new_session("board", "printf ready; exec cat", width=90, height=20)
        wait_until(lambda: "ready" in server.run("capture-pane", "-p", "-t", "board").stdout, what="the pane's text")
        shown = server.run("display-message", "-p", "-t", "board", "#{pid} #{window_width} #{window_height}").stdout
        pid, *size = shown.split()
        assert size == ["90", "20"]
        assert [path.name for path in _sockets(short_tmux_tmpdir)] == [server.socket_name]
    assert _sockets(short_tmux_tmpdir) == []
    wait_until(lambda: not pathlib.Path("/proc", pid).exists(), what="the end of the tmux server")


def test_a_server_a_script_started_with_plain_tmux_is_gone_with_its_socket_after_teardown():
    with short_tmux_tmpdir() as directory, private_tmux_server(directory) as server:
        env = {"PATH": os.environ["PATH"], "HOME": str(directory), **server.env}
        subprocess.run(
            ["tmux", "-f", "/dev/null", "new-session", "-d", "-s", "mine", "exec cat"], env=env, check=True, timeout=10
        )
        listed = server.run("list-sessions", "-F", "#{session_name} #{pid}", default_socket=True)
        name, pid = listed.stdout.split()
        assert name == "mine"
        (socket,) = _sockets(directory)
    assert not socket.exists()
    wait_until(lambda: not pathlib.Path("/proc", pid).exists(), what="the end of the script's tmux server")


def test_the_server_gets_a_home_inside_the_tests_folder_and_no_histfile(
    short_tmux_tmpdir: pathlib.Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("HISTFILE", str(short_tmux_tmpdir / "callers-history"))
    with private_tmux_server(short_tmux_tmpdir) as server:
        server.new_session("board")
        shown = server.run("show-environment", "-g").stdout.splitlines()
    environment = dict(line.split("=", 1) for line in shown if "=" in line)
    assert pathlib.Path(environment["HOME"]).is_relative_to(short_tmux_tmpdir)
    assert "HISTFILE" not in environment
