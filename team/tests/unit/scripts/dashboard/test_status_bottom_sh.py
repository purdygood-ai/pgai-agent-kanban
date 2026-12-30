"""Tests of ``scripts/dashboard/status-bottom.sh``: the renderer of the dashboard's bottom status line."""

from __future__ import annotations

import pathlib
import re

import pytest

from tests.fixtures.deadline_wait import wait_until
from tests.fixtures.fixed_clock import FixedClock
from tests.fixtures.private_tmux import PrivateTmux
from tests.fixtures.recording_shims import RecordingShims
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import run_bash

RENDER = 'bash scripts/dashboard/status-bottom.sh "$ROOT"'
COLOR = {"NO_COLOR": "", "TERM": "xterm-256color"}


def _run(root: pathlib.Path, script: str, extra_env: dict[str, str] | None = None) -> str:
    """What *script* prints, run in plain-text mode with the kanban root in ``$ROOT``."""
    env = build_scrubbed_env(
        home_dir=root.parent,
        extra_env={
            "ROOT": str(root),
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(root.parent / "temp"),
            "NO_COLOR": "1",
        }
        | (extra_env or {}),
    )
    done = run_bash(root.parent, script, base_env=env)
    assert done.returncode == 0, done.stderr
    return done.stdout


def _deferrals(bar: str) -> list[str]:
    return [segment for segment in bar.split(" | ") if segment.startswith("DEFER")]


# ---------------------------------------------------------------------------
# Values the operator changes in config
# ---------------------------------------------------------------------------


@pytest.mark.rule("DASH-10")
def test_a_changed_pm_mode_shows_on_the_next_render_of_a_running_dashboard(two_project_root: pathlib.Path):
    # The dashboard reads the config once when it starts, and its renders inherit that environment.
    script = f"""
source scripts/lib/config_loader.sh
config_startup_prelude "$ROOT"
for mode in automatic manual automatic; do
    sed -i "s/^pm_mode = .*/pm_mode = $mode/" "$ROOT/kanban.cfg"
    {RENDER}
    echo
done
"""

    bars = _run(two_project_root, script).splitlines()

    modes = [segment for bar in bars for segment in bar.split(" | ") if segment.startswith("PM:")]
    assert modes == ["PM:auto", "PM:manual", "PM:auto"]


@pytest.mark.rule("DASH-10")
def test_a_deferral_armed_since_the_last_render_is_on_the_bar_with_no_bug_waiting(two_project_root: pathlib.Path):
    before = _run(two_project_root, RENDER)
    (two_project_root / "projects/project-a/DEFER-LOW-BUGS").write_text("until=v1.2.0\n", encoding="utf-8")

    after = _run(two_project_root, RENDER)

    assert _deferrals(before) == []
    assert _deferrals(after) == ["DEFER project-a <=low until v1.2.0 (0 waiting)"]


@pytest.mark.rule("DASH-10")
@pytest.mark.parametrize("project", ["", "project-a"], ids=["global-bar", "project-bar"])
def test_a_deferral_posture_that_cannot_be_read_is_shown_as_unreadable(two_project_root: pathlib.Path, project: str):
    broken = two_project_root / "projects/project-a/DEFER-LOW-BUGS"
    broken.write_text("low bugs can wait\n", encoding="utf-8")

    bar = _run(two_project_root, f"{RENDER} {project}")

    assert _deferrals(bar) == [f"DEFER CONFIG UNREADABLE: {broken}"]


# ---------------------------------------------------------------------------
# HALT segments
# ---------------------------------------------------------------------------


def _halts(bar: str) -> list[str]:
    """The text of each HALT segment, without tmux style markup and the glyph before it."""
    segments = re.sub(r"#\[[^]]*\]", "", bar).split(" | ")
    return [segment[segment.index("HALT") :] for segment in segments if "HALT" in segment]


@pytest.mark.rule("DASH-03")
@pytest.mark.parametrize("form", ["", "--tmux-format"], ids=["finished-text", "tmux-format"])
def test_every_active_halt_and_drain_has_its_segment_on_the_colored_bar(two_project_root: pathlib.Path, form: str):
    # The plain-text form is proved with the other readers of the halt state (lib/test_halt_scope_sh.py).
    (two_project_root / "HALT-AFTER").write_text("tester\n", encoding="utf-8")
    (two_project_root / "projects/project-a/HALT").touch()
    (two_project_root / "projects/project-a/HALT-AFTER").write_text("rc:v1.2.3\n", encoding="utf-8")
    (two_project_root / "projects/project-b/HALT-AFTER").write_text("coder\n", encoding="utf-8")

    bar = _run(two_project_root, f"{RENDER} {form}", COLOR)

    # A HALT-AFTER at the kanban root is for no project: it has no segment.
    assert _halts(bar) == ["HALT project-a", "HALT-AFTER project-a until v1.2.3", "HALT-AFTER project-b coder"]


@pytest.mark.rule("DASH-03")
def test_a_bar_too_narrow_for_everything_drops_the_clock_and_never_a_halt(two_project_root: pathlib.Path):
    (two_project_root / "HALT").touch()
    (two_project_root / "projects/project-b/HALT-AFTER").write_text("coder\n", encoding="utf-8")

    bar = _run(two_project_root, RENDER, {"PGAI_DASHBOARD_STATUS_MAX_WIDTH": "20"})

    assert bar == "[HALT GLOBAL] | [HALT-AFTER:project-b coder]"


@pytest.mark.rule("DASH-02", "DASH-03")
def test_the_colored_bar_says_unknown_when_the_halt_state_cannot_be_read(
    two_project_root: pathlib.Path, recording_shims: RecordingShims
):
    assert _halts(_run(two_project_root, RENDER, COLOR)) == []
    recording_shims.add("python3", exit_code=1)

    bar = _run(two_project_root, f'PATH="{recording_shims.bin_dir}:$PATH"; {RENDER}', COLOR)

    assert _halts(bar) == ["HALT: unknown"]


# ---------------------------------------------------------------------------
# The form tmux expands
# ---------------------------------------------------------------------------


@pytest.fixture
def board(private_tmux: PrivateTmux) -> PrivateTmux:
    """The server with a dashboard session "board" whose status row is the bottom line in its tmux form."""
    for command in (
        ("new-session", "-d", "-s", "board", "exec cat"),
        ("set-option", "-t", "board", "status-format[0]", "#{T:@pgai_status_bottom}"),
    ):
        done = private_tmux.run(*command, default_socket=True)
        assert done.returncode == 0, done.stderr
    return private_tmux


def _store(board: PrivateTmux, line: str) -> None:
    assert board.run("set-option", "-t", "board", "@pgai_status_bottom", line, default_socket=True).returncode == 0


@pytest.mark.rule("DASH-15")
def test_tmux_draws_the_clock_at_its_own_time_not_at_the_time_of_the_render(
    two_project_root: pathlib.Path, board: PrivateTmux, fixed_clock: FixedClock
):
    # The render runs at a fixed time in the past; tmux's own clock goes on.
    _store(board, _run(two_project_root, f"{RENDER} --tmux-format", fixed_clock.env))

    # One command, so both halves are expanded at the same second.
    both = "#{T:@pgai_status_bottom}=%a %Y-%m-%dT%H:%M:%S"
    shown = board.run("display-message", "-p", "-t", "board", both, default_socket=True).stdout.strip()

    bar, _, tmux_time = shown.partition("=")
    assert bar.split(" | ")[-1] == tmux_time
    assert not tmux_time.endswith(fixed_clock.iso.removesuffix("Z"))


@pytest.mark.rule("DASH-15")
def test_text_from_a_file_is_drawn_as_written_and_never_becomes_a_job_a_format_or_a_style(
    two_project_root: pathlib.Path, board: PrivateTmux, tmp_path: pathlib.Path
):
    job_ran = tmp_path / "job-ran"
    text = f"v1#(>{job_ran})#{{session_name}}#[reverse]##[bold]#S##100%%Y"
    (two_project_root / "VERSION").write_text(f"{text}\n", encoding="utf-8")
    _store(board, _run(two_project_root, f"{RENDER} --tmux-format"))

    # A second tmux shows the attached dashboard, so its screen holds the status row as it is drawn.
    board.new_session("screen", "exec env -u TMUX tmux -f /dev/null attach -t board", width=300, height=10)

    def drawn() -> list[str]:
        rows = board.run("capture-pane", "-p", "-t", "screen").stdout.splitlines()
        return [row for row in rows if "PM:auto" in row]

    row = wait_until(drawn, what="the status row on the screen")[0]
    assert row.split(" | ")[0] == text
    assert not job_ran.exists()
