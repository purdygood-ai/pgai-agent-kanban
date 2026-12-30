"""Tests of ``scripts/dashboard/lib/activation_hook.sh``: telling a window's panes that it became visible."""

from __future__ import annotations

import os
import pathlib
import subprocess
from collections.abc import Callable

import pytest

from tests.fixtures.deadline_wait import wait_until
from tests.fixtures.private_tmux import PrivateTmux
from tests.fixtures.process_holder import ProcessHolder
from tests.fixtures.recording_shims import RecordingShims, Shim
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import run_bash

SCRIPTS = pathlib.Path(__file__).resolve().parents[5] / "scripts" / "dashboard"


class HookHost:
    """A tmux server of the test's own whose sessions get the dashboard's activation hook."""

    def __init__(
        self, tmp_path: pathlib.Path, root: pathlib.Path, server: PrivateTmux, processes: ProcessHolder
    ) -> None:
        self.tmp_path = tmp_path
        self.root = root
        self.server = server
        self.processes = processes

    def library(self, name: str, call: str) -> str:
        """The output of one function of ``lib/<name>``."""
        names = {**self.server.env, "PGAI_AGENT_KANBAN_ROOT_PATH": str(self.root)}
        env = build_scrubbed_env(home_dir=self.tmp_path, extra_env=names)
        done = run_bash(self.tmp_path, f"source scripts/dashboard/lib/{name} && {call}", base_env=env)
        assert done.returncode == 0, done.stderr
        return done.stdout

    def install(self, session: str, scripts: pathlib.Path) -> None:
        self.library("activation_hook.sh", f"dashboard_install_activation_hook '{self.root}' {session} '{scripts}'")

    def tmux(self, *args: str) -> str:
        done = self.server.run(*args, default_socket=True)
        assert done.returncode == 0, done.stderr
        return done.stdout

    def session(self, name: str) -> None:
        """A session with two windows, ``first`` (the one shown) and ``second``."""
        self.tmux("new-session", "-d", "-s", name, "-n", "first", "exec cat")
        self.tmux("new-window", "-d", "-t", f"={name}:", "-n", "second", "exec cat")

    def switch(self, session: str, window: str) -> None:
        self.tmux("select-window", "-t", f"={session}:{window}")

    def attach(self, session: str) -> None:
        """Attach a client; in control mode it needs no terminal."""
        env = {name: value for name, value in os.environ.items() if name not in ("TMUX", "TMUX_PANE")}
        self.processes.start(
            [self.server.tmux, "-C", "attach-session", "-t", f"={session}"],
            env=env | self.server.env,
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
        )
        wait_until(lambda: self.tmux("list-clients", "-t", f"={session}"), what="the attached client")


@pytest.fixture
def host(
    tmp_path: pathlib.Path,
    minimal_kanban_root: pathlib.Path,
    private_tmux: PrivateTmux,
    process_holder: ProcessHolder,
) -> HookHost:
    return HookHost(tmp_path, minimal_kanban_root, private_tmux, process_holder)


@pytest.fixture
def sender(tmp_path: pathlib.Path, recording_shims: RecordingShims) -> Shim:
    """A stand-in for the script the hook starts, which wakes the panes of the window now shown."""
    return recording_shims.add("activation-hook-sender.sh", at=tmp_path / "scripts" / "activation-hook-sender.sh")


def _woken_sessions(sender: Shim) -> list[str]:
    return [args[args.index("--session") + 1] for args in sender.calls]


BECOMES_VISIBLE = {
    "window-switch": lambda host, session: host.switch(session, "second"),
    "attach": lambda host, session: host.attach(session),
}


@pytest.mark.rule("DASH-08")
@pytest.mark.parametrize("show", BECOMES_VISIBLE.values(), ids=BECOMES_VISIBLE.keys())
def test_a_window_that_becomes_visible_has_the_panes_of_its_session_woken(
    host: HookHost, sender: Shim, show: Callable[[HookHost, str], None]
):
    host.session("board")
    host.install("board", sender.path.parent)
    assert sender.calls == []

    show(host, "board")

    (args,) = wait_until(lambda: sender.calls, what="the call that wakes the panes")
    assert dict(zip(args[::2], args[1::2], strict=True)) == {"--kanban-root": str(host.root), "--session": "board"}


@pytest.mark.rule("DASH-08")
@pytest.mark.parametrize("show", BECOMES_VISIBLE.values(), ids=BECOMES_VISIBLE.keys())
def test_a_removed_hook_wakes_nothing_and_leaves_the_hook_of_another_dashboard(
    host: HookHost, sender: Shim, show: Callable[[HookHost, str], None]
):
    for name in ("board", "other"):
        host.session(name)
        host.install(name, sender.path.parent)

    host.library("activation_hook.sh", "dashboard_remove_activation_hook board")
    show(host, "board")
    show(host, "other")

    wait_until(lambda: "other" in _woken_sessions(sender), what="the call for the other dashboard")
    assert _woken_sessions(sender) == ["other"]


@pytest.mark.rule("DASH-14")
def test_a_pane_split_by_hand_keeps_its_shell_across_window_switches(host: HookHost):
    woken = host.tmp_path / "woken"
    armed = host.library("pane_readiness.sh", f"dashboard_pane_armed_dir '{host.root}' board").strip()

    def armed_pane(index: int) -> str:
        """A pane the dashboard built: it reports itself armed, and here notes each wake-up."""
        report = host.library("pane_readiness.sh", f"dashboard_pane_arm_report '{armed}' board.{index}")
        return f"exec bash -c 'trap \"echo {index} >> {woken}\" USR1; {report}; while :; do read -r _; done'"

    host.tmux("new-session", "-d", "-s", "board", "-n", "board", armed_pane(0))
    host.tmux("split-window", "-d", "-t", "=board:board.0", armed_pane(1))
    host.tmux("new-window", "-d", "-t", "=board:", "-n", "away", "exec cat")
    wait_until(lambda: len(os.listdir(armed)) == 2, what="both panes' armed reports")
    host.install("board", SCRIPTS)
    # The new pane takes the place, and so the number, of the second pane.
    pane = "#{pane_index} #{pane_id} #{pane_pid}"
    split = host.tmux("split-window", "-d", "-t", "=board:board.0", "-P", "-F", pane, "exec bash --norc --noprofile")
    assert split.startswith("1 ")

    host.switch("board", "away")
    host.switch("board", "board")

    # The panes are signalled in order, so the last pane's wake-up comes after the split pane's turn.
    wait_until(lambda: woken.exists() and "1" in woken.read_text().split(), what="the wake-up of the last pane")
    assert split in host.tmux("list-panes", "-t", "=board:board", "-F", pane).splitlines(keepends=True)
    answer = host.tmp_path / "answer"
    host.tmux("send-keys", "-t", split.split()[1], f"echo $$ > {answer}", "Enter")
    wait_until(lambda: answer.exists() and answer.read_text(), what="the split pane's shell answering")
    assert answer.read_text().strip() == split.split()[2]
