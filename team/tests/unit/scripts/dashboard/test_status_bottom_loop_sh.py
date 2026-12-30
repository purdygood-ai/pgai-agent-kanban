"""Tests of ``scripts/dashboard/status-bottom-loop.sh``: the background loop behind the bottom status line."""

from __future__ import annotations

import pathlib
import subprocess

import pytest

from tests.fixtures.deadline_wait import wait_until
from tests.fixtures.private_tmux import PrivateTmux
from tests.fixtures.process_holder import ProcessHolder
from tests.fixtures.recording_shims import RecordingShims
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env

TEAM_DIR = pathlib.Path(__file__).resolve().parents[4]
BOTH_FORMS = pytest.mark.parametrize("redraw", ["periodic", "change+slow"])

# Prints the file "line", writes the file "error" to stderr and exits with the file "status".
# It carries the real renderer's name: the loop looks up what to watch by that name.
_RENDERER = """\
#!/bin/bash
echo render >> "$HOME/renders"
cat "$HOME/error" >&2
cat "$HOME/line"
exit "$(< "$HOME/status")"
"""


class StatusBar:
    """The dashboard session "board", its renderer, and the loop that keeps its bottom line."""

    def __init__(
        self,
        home: pathlib.Path,
        root: pathlib.Path,
        server: PrivateTmux,
        shims: RecordingShims,
        holder: ProcessHolder,
    ) -> None:
        self.home = home
        self.root = root
        self.server = server
        self.holder = holder
        self.tmux_shim = shims.add("tmux", passthrough=True)
        self._shim_dir = shims.bin_dir
        self.log = root / "logs" / "dashboard" / "logs" / "status-bottom.log"
        self.renderer = home / "status-bottom.sh"
        self.renderer.write_text(_RENDERER, encoding="utf-8")
        self.renderer.chmod(0o755)
        self.renderer_prints("first line")
        for session in ("board", "board-2"):
            self.tmux("new-session", "-d", "-s", session, "exec cat")

    def tmux(self, *args: str) -> str:
        done = self.server.run(*args, default_socket=True)
        assert done.returncode == 0, done.stderr
        return done.stdout

    def renderer_prints(self, line: str, *, status: int = 0, error: str = "") -> None:
        """What the next render does; written before the root changes, so an on-change render sees it."""
        for name, text in (("line", line), ("status", str(status)), ("error", error)):
            (self.home / name).write_text(text, encoding="utf-8")
        (self.root / "HALT").write_text("", encoding="utf-8")

    def start(self, redraw: str) -> subprocess.Popen:
        """Start the loop, as if a client were attached, and return after its first line is on the bar."""
        env = build_scrubbed_env(
            home_dir=self.home,
            extra_path_dirs=[self._shim_dir],
            extra_env={
                **self.server.env,
                "PGAI_AGENT_KANBAN_ROOT_PATH": str(self.root),
                "PGAI_DASHBOARD_CADENCE_FORCE_STATE": "active",
                "PGAI_DASHBOARD_SLOW_REFRESH_SECONDS": "600",
                "PGAI_DASHBOARD_FULL_REPAINT_SECONDS": "600",
            },
        )
        loop = self.holder.start(
            ["bash", "scripts/dashboard/status-bottom-loop.sh", "--session", "board", "--interval", "1"]
            + ["--redraw", redraw, "--", str(self.renderer)],
            env=env,
            cwd=TEAM_DIR,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
        )
        wait_until(lambda: self.bar() == "first line", what="the first line on the bar")
        return loop

    def bar(self) -> str:
        """The bottom line as tmux draws it."""
        return self.tmux("display-message", "-p", "-t", "=board:", "#{@pgai_status_bottom}").removesuffix("\n")

    def renders(self) -> int:
        return len((self.home / "renders").read_text(encoding="utf-8").splitlines())

    def logged(self) -> str:
        return self.log.read_text(encoding="utf-8") if self.log.exists() else ""


@pytest.fixture
def status_bar(
    tmp_path: pathlib.Path,
    two_project_root: pathlib.Path,
    private_tmux: PrivateTmux,
    recording_shims: RecordingShims,
    process_holder: ProcessHolder,
) -> StatusBar:
    home = tmp_path / "home"
    home.mkdir()
    return StatusBar(home, two_project_root, private_tmux, recording_shims, process_holder)


@pytest.mark.rule("DASH-15")
@BOTH_FORMS
def test_a_render_that_prints_nothing_keeps_the_line_and_its_exit_status_is_logged(status_bar: StatusBar, redraw: str):
    status_bar.start(redraw)

    status_bar.renderer_prints("", status=113)
    wait_until(lambda: "113" in status_bar.logged(), what="the exit status in the log")
    assert status_bar.bar() == "first line"

    status_bar.renderer_prints("back again")
    wait_until(lambda: status_bar.bar() == "back again", what="the next printed line on the bar")


@pytest.mark.rule("DASH-15")
@BOTH_FORMS
def test_a_printed_line_is_shown_whatever_the_exit_status_and_errors_go_to_the_log(status_bar: StatusBar, redraw: str):
    loop = status_bar.start(redraw)

    status_bar.renderer_prints("second line", status=3, error="renderer-error\n")
    wait_until(lambda: status_bar.bar() != "first line", what="the second line on the bar")

    assert status_bar.bar() == "second line"
    assert "renderer-error" in status_bar.logged()
    status_bar.tmux("kill-session", "-t", "=board")
    assert loop.communicate(timeout=5)[0] == b""


@pytest.mark.rule("DASH-15")
@BOTH_FORMS
def test_the_loop_ends_with_its_session_and_leaves_no_process(status_bar: StatusBar, redraw: str):
    loop = status_bar.start(redraw)

    status_bar.tmux("kill-session", "-t", "=board")

    assert loop.wait(timeout=5) == 0
    assert _processes_of_session(loop.pid) == []
    assert status_bar.tmux("list-sessions", "-F", "#{session_name}").split() == ["board-2"]


@pytest.mark.rule("DASH-15")
def test_the_on_change_loop_renders_again_only_when_something_changed(status_bar: StatusBar):
    status_bar.start("change+slow")
    ticks = len(status_bar.tmux_shim.calls)
    wait_until(lambda: len(status_bar.tmux_shim.calls) >= ticks + 3, what="three more ticks of the loop")
    assert status_bar.renders() == 1

    (status_bar.root / "projects" / "project-b" / "HALT").write_text("", encoding="utf-8")
    wait_until(lambda: status_bar.renders() == 2, what="the render after a project was halted")


@pytest.mark.rule("DASH-15")
def test_text_in_a_periodic_line_runs_no_shell_job_and_expands_no_format(status_bar: StatusBar):
    status_bar.start("periodic")
    text = f"#(touch {status_bar.home}/job-ran) #{{session_name}}"

    status_bar.renderer_prints(text)
    wait_until(lambda: status_bar.bar() != "first line", what="the second line on the bar")

    assert status_bar.bar() == text
    assert not (status_bar.home / "job-ran").exists()


def _processes_of_session(session_id: int) -> list[str]:
    """The command names of the live processes in the process session *session_id*."""
    found = []
    for stat in pathlib.Path("/proc").glob("[0-9]*/stat"):
        try:
            name, _, rest = stat.read_text(encoding="utf-8", errors="replace").rpartition(")")
        except OSError:
            continue
        if int(rest.split()[3]) == session_id:
            found.append(name)
    return found
