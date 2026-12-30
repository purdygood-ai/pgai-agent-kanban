"""Tests of ``scripts/dashboard/board-reflow.sh``: re-laying out a board window after a resize."""

from __future__ import annotations

import os
import pathlib
import subprocess

import pytest

from tests.fixtures.deadline_wait import wait_until
from tests.fixtures.private_tmux import PrivateTmux
from tests.fixtures.process_holder import ProcessHolder
from tests.fixtures.recording_shims import RecordingShims
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import run_bash

#: Wide enough for the columns beside a 40% workbench, and too narrow for them.
WIDE, NARROW = (220, 50), (150, 40)
NO_WORKBENCH, WORKBENCH = "0 0", "40 160"
#: The tmux verbs that move or size a pane.
PANE_VERBS = {"break-pane", "join-pane", "resize-pane", "swap-pane", "move-pane", "select-layout"}


class BoardHost:
    """A tmux server of the test's own with board windows on it."""

    def __init__(self, tmp_path: pathlib.Path, root: pathlib.Path, server: PrivateTmux) -> None:
        self.tmp_path = tmp_path
        self.root = root
        self.server = server

    def env(self, *path_dirs: pathlib.Path) -> dict[str, str]:
        names = {**self.server.env, "PGAI_AGENT_KANBAN_ROOT_PATH": str(self.root)}
        return build_scrubbed_env(home_dir=self.tmp_path, extra_path_dirs=list(path_dirs), extra_env=names)

    def tmux(self, *args: str) -> str:
        done = self.server.run(*args, default_socket=True)
        assert done.returncode == 0, done.stderr
        return done.stdout

    def build(self, session: str, size: tuple[int, int], workbench: str) -> None:
        """A session whose one window is a board (four columns, a shell row), as the dashboard's builder makes it."""
        self.tmux("new-session", "-d", "-s", session, "-n", "operator", "exec cat")
        self.resize(session, size)
        script = (
            "source scripts/dashboard/lib/board_window.sh"
            f" && dashboard_build_board_window {session} operator 15 3 {workbench} merged"
        )
        done = run_bash(self.tmp_path, script, base_env=self.env())
        assert done.returncode == 0, done.stderr

    def resize(self, session: str, size: tuple[int, int]) -> None:
        self.tmux("resize-window", "-t", f"={session}:operator", "-x", str(size[0]), "-y", str(size[1]))

    def reflow(self, session: str) -> None:
        script = f"bash scripts/dashboard/board-reflow.sh --window {session}:operator"
        done = run_bash(self.tmp_path, script, base_env=self.env())
        # tmux paints a hook command's output over the operator's pane, so there must be none.
        assert (done.returncode, done.stdout, done.stderr) == (0, "", "")

    def panes(self, session: str, fields: str) -> list[str]:
        return self.tmux("list-panes", "-t", f"={session}:operator", "-F", fields).splitlines()

    def sizes(self, session: str) -> list[str]:
        return self.panes(session, "#{pane_width}x#{pane_height}")

    def shells(self, session: str) -> list[str]:
        """The panes in order, each by its identity and the process that runs in it."""
        return self.panes(session, "#{pane_id} #{pane_pid} #{pane_dead}")


@pytest.fixture
def host(tmp_path: pathlib.Path, minimal_kanban_root: pathlib.Path, private_tmux: PrivateTmux) -> BoardHost:
    return BoardHost(tmp_path, minimal_kanban_root, private_tmux)


@pytest.mark.rule("DASH-14")
def test_a_resized_board_gets_the_widths_of_a_board_built_at_that_size(host: BoardHost):
    host.build("resized", WIDE, NO_WORKBENCH)
    host.build("fresh", NARROW, NO_WORKBENCH)
    shells = host.shells("resized")

    host.resize("resized", NARROW)
    assert host.sizes("resized") != host.sizes("fresh"), "tmux alone already gives every column its width"
    host.reflow("resized")

    assert host.sizes("resized") == host.sizes("fresh")
    assert host.shells("resized") == shells


@pytest.mark.rule("DASH-14")
def test_the_workbench_leaves_a_narrow_board_and_comes_back_as_the_same_pane(host: BoardHost):
    host.build("board", WIDE, WORKBENCH)
    built, sizes = host.shells("board"), host.sizes("board")

    host.resize("board", NARROW)
    host.reflow("board")
    beside = host.shells("board")
    (workbench,) = set(built) - set(beside)
    assert beside == [pane for pane in built if pane != workbench]
    everywhere = host.tmux("list-panes", "-s", "-t", "=board", "-F", "#{pane_id} #{pane_pid} #{pane_dead}")
    assert workbench in everywhere.splitlines()

    host.resize("board", WIDE)
    host.reflow("board")
    assert host.shells("board") == built
    assert host.sizes("board") == sizes


@pytest.mark.rule("DASH-14")
def test_a_pane_the_operator_split_by_hand_keeps_its_shell_and_its_place(host: BoardHost):
    host.build("board", WIDE, WORKBENCH)
    host.tmux("split-window", "-d", "-v", "-t", "=board:operator.2", "exec cat")
    host.resize("board", NARROW)
    shells, sizes = host.shells("board"), host.sizes("board")

    host.reflow("board")

    assert host.shells("board") == shells
    assert host.sizes("board") == sizes


@pytest.mark.rule("DASH-14")
def test_a_reflow_started_during_another_waits_for_it_and_the_last_size_wins(
    host: BoardHost, process_holder: ProcessHolder
):
    host.build("board", WIDE, WORKBENCH)
    built, sizes = host.shells("board"), host.sizes("board")
    gate = host.tmp_path / "gate"
    os.mkfifo(gate)
    first, second = (RecordingShims(host.tmp_path / name) for name in ("first", "second"))
    # The first reflow stops at the first pane it moves, until the gate opens; the gate stops it once.
    stop = f'if [[ "$1" == break-pane && -p "{gate}" ]]; then read -r _ < "{gate}"; mv "{gate}" "{gate}.open"; fi\n'
    first.add("tmux", body=f'{stop}exec {host.server.tmux} "$@"')
    second.add("tmux", passthrough=True)
    pause = second.add("sleep", passthrough=True)

    def start_reflow(shims: RecordingShims) -> subprocess.Popen:
        script = "scripts/dashboard/board-reflow.sh"
        team = pathlib.Path(__file__).resolve().parents[4]
        return process_holder.start(
            ["bash", script, "--window", "board:operator"], env=host.env(shims.bin_dir), cwd=team
        )

    def panes_touched(shims: RecordingShims) -> list[str]:
        return [args[0] for name, args in shims.calls if name == "tmux" and args[0] in PANE_VERBS]

    host.resize("board", NARROW)
    reflows = [start_reflow(first)]
    wait_until(lambda: panes_touched(first), what="the first reflow's first pane move")
    host.resize("board", WIDE)
    reflows.append(start_reflow(second))
    wait_until(lambda: pause.calls or panes_touched(second), what="the second reflow's wait or its first pane move")
    assert panes_touched(second) == []

    gate.write_text("go\n", encoding="utf-8")
    assert [reflow.wait(timeout=8) for reflow in reflows] == [0, 0]
    assert host.shells("board") == built
    assert host.sizes("board") == sizes
