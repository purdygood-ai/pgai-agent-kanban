"""Tests of ``scripts/dashboard/show-multi.sh``: the main window's three panes and the one gather behind them."""

from __future__ import annotations

import pathlib
import re
import shlex
import shutil

import pytest

from tests.fixtures.dashboard_render_fixture import install_package_anchor
from tests.fixtures.fixed_clock import FixedClock
from tests.fixtures.recording_shims import RecordingShims
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import run_bash

GATHER = ["pgai_agent_kanban.dashboard.main_window", "build"]


@pytest.fixture
def board_root(two_project_root: pathlib.Path) -> pathlib.Path:
    """Two projects that differ in everything the three panes show."""
    project_a, project_b = (two_project_root / "projects" / name for name in ("project-a", "project-b"))
    state = project_a / "release-state.md"
    text = state.read_text(encoding="utf-8").replace("## Active RC\nnone", "## Active RC\nv1.3.0")
    state.write_text(f"{text}\n## Last Released\nv1.2.0\n", encoding="utf-8")
    (project_b / "HALT").touch()
    tasks = {
        project_a: [("CODER-20260115-001-first", "x", "DONE"), ("CODER-20260115-002-second", "B", "BLOCKED")],
        project_b: [("WRITER-20260115-003-third", " ", "BACKLOG")],
    }
    for project, rows in tasks.items():
        for task, marker, task_state in rows:
            (project / "tasks" / task).mkdir()
            (project / "tasks" / task / "status.md").write_text(
                f"# Status\n\n## State\n{task_state}\n", encoding="utf-8"
            )
            queue = project / "tasks" / "queues" / f"{task.split('-')[0].lower()}_backlog.md"
            with queue.open("a", encoding="utf-8") as backlog:
                backlog.write(f"- [{marker}] {task}\n")
    return two_project_root


def _pane(root: pathlib.Path, clock: FixedClock, mode: str, **extra_env: str) -> str:
    """What the main window's *mode* pane prints."""
    env = build_scrubbed_env(
        home_dir=root.parent,
        extra_path_dirs=[root.parent / "shim-bin"],
        extra_env={
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(root.parent / "temp"),
            "NO_COLOR": "1",
            **clock.env,
            **extra_env,
        },
    )
    done = run_bash(root.parent, f"bash scripts/dashboard/show-multi.sh --mode {mode}", base_env=env)
    assert done.returncode == 0, done.stderr
    return done.stdout


@pytest.mark.rule("DASH-15")
def test_the_main_windows_three_panes_are_drawn_from_one_gather(
    board_root: pathlib.Path, recording_shims: RecordingShims, fixed_clock: FixedClock
):
    python = recording_shims.add("python3", passthrough=True)

    panes = {mode: _pane(board_root, fixed_clock, mode) for mode in ("header", "queues", "progress")}

    assert "v1.3.0" in panes["header"]
    # One of the two tasks of project-a is done.
    assert "1/2" in panes["queues"]
    assert "1/2" in panes["progress"]
    for shown in panes.values():
        assert "project-a" in shown
        assert "project-b" in shown
    assert len([call for call in python.calls if GATHER == call[2:4]]) == 1


@pytest.mark.rule("DASH-15")
@pytest.mark.parametrize("mode", ["header", "queues", "progress"])
def test_a_pane_drawn_from_the_shared_gather_prints_what_its_own_gather_prints(
    board_root: pathlib.Path, recording_shims: RecordingShims, fixed_clock: FixedClock, mode: str
):
    python = recording_shims.add("python3", passthrough=True)

    # The off-switch brings back the gather each pane did for itself.
    own = _pane(board_root, fixed_clock, mode, PGAI_DASHBOARD_REDRAW_ON_CHANGE="false")
    assert not [call for call in python.calls if GATHER == call[2:4]]
    shared = _pane(board_root, fixed_clock, mode)
    assert [call for call in python.calls if GATHER == call[2:4]]

    assert shared == own


@pytest.mark.rule("DASH-02")
@pytest.mark.parametrize("redraw_on_change", ["true", "false"], ids=["shared-gather", "own-gather"])
def test_the_header_shows_the_active_rc_of_a_release_state_that_cannot_be_read_as_unknown(
    board_root: pathlib.Path, fixed_clock: FixedClock, redraw_on_change: str
):
    release_state = board_root / "projects" / "project-a" / "release-state.md"
    release_state.unlink()
    release_state.symlink_to("/proc/self/mem")  # a regular file whose first read fails, for root too

    header = _pane(board_root, fixed_clock, "header", PGAI_DASHBOARD_REDRAW_ON_CHANGE=redraw_on_change)

    assert re.findall(r"(?m)^  RC: (\S+)", header) == ["unknown", "none"]


def _halts(header: str) -> tuple[str, dict[str, str]]:
    """The halt text of the header's framework line, and of each project's own line."""
    framework, *projects = re.split(r"^═══ ", header, flags=re.MULTILINE)
    own = {text.split()[0]: re.search(r"HALT\(local\): (.*)", text)[1].strip() for text in projects}
    return re.search(r"HALT.*", framework)[0].strip(), own


@pytest.mark.rule("DASH-03")
@pytest.mark.parametrize(
    ("sentinels", "fleet", "own"),
    [
        pytest.param(
            {"HALT": "", "projects/project-a/HALT-AFTER": "coder\n", "projects/project-b/HALT": ""},
            "HALT GLOBAL",
            ["HALT-AFTER coder", "YES"],
            id="global-halt",
        ),
        pytest.param(
            {"HALT-AFTER": "rc:v1.2.3\n", "projects/project-a/HALT-AFTER": "coder\n"},
            "HALT-AFTER PROJECT",
            ["HALT-AFTER coder", "off"],
            id="kanban-root-halt-after-is-ignored",
        ),
        pytest.param(
            {"projects/project-a/HALT-AFTER": "coder\n", "projects/project-b/HALT": ""},
            "HALT PROJECT",
            ["HALT-AFTER coder", "YES"],
            id="one-project-drains-and-one-is-halted",
        ),
        pytest.param(
            {"projects/project-b/HALT-AFTER": "coder\n"},
            "HALT-AFTER PROJECT",
            ["off", "HALT-AFTER coder"],
            id="one-project-drains",
        ),
        pytest.param(
            {"projects/unlisted/HALT": ""}, "HALT: off", ["off", "off"], id="folder-the-registry-does-not-list"
        ),
    ],
)
def test_the_header_shows_the_fleets_halt_and_each_projects_own(
    two_project_root: pathlib.Path, fixed_clock: FixedClock, sentinels: dict[str, str], fleet: str, own: list[str]
):
    (two_project_root / "projects/unlisted").mkdir()
    for name, text in sentinels.items():
        (two_project_root / name).write_text(text, encoding="utf-8")

    shown = _halts(_pane(two_project_root, fixed_clock, "header"))

    assert shown == (fleet, dict(zip(("project-a", "project-b"), own, strict=True)))


@pytest.mark.rule("DASH-03")
def test_a_projects_pending_halt_after_is_still_shown_while_it_is_halted(
    two_project_root: pathlib.Path, fixed_clock: FixedClock
):
    (two_project_root / "projects/project-b/HALT-AFTER").write_text("rc:v1.2.3\n", encoding="utf-8")
    (two_project_root / "projects/project-b/HALT").touch()

    shown = _halts(_pane(two_project_root, fixed_clock, "header"))

    assert shown == ("HALT PROJECT", {"project-a": "off", "project-b": "YES, HALT-AFTER until v1.2.3"})


@pytest.mark.rule("DASH-02", "DASH-03")
def test_the_header_says_unknown_when_the_halt_state_cannot_be_read(
    two_project_root: pathlib.Path, recording_shims: RecordingShims, fixed_clock: FixedClock
):
    real = shlex.quote(shutil.which("python3"))
    failing = '[[ "$*" == *status_line* || "$*" == *main_window* ]] && exit 1'
    recording_shims.add("python3", body=f'{failing}\nexec {real} "$@"')

    shown = _halts(_pane(two_project_root, fixed_clock, "header"))

    assert shown == ("HALT: unknown", {"project-a": "unknown", "project-b": "unknown"})


@pytest.mark.rule("DASH-03")
def test_the_header_of_a_root_with_one_project_shows_the_projects_halt_and_drain(
    two_project_root: pathlib.Path, fixed_clock: FixedClock
):
    install_package_anchor(two_project_root)
    registry = two_project_root / "projects.cfg"
    registry.write_text(registry.read_text(encoding="utf-8").partition("[project:project-b]")[0], encoding="utf-8")
    (two_project_root / "HALT-AFTER").write_text("coder\n", encoding="utf-8")
    (two_project_root / "projects/project-a/HALT").touch()
    (two_project_root / "projects/project-a/HALT-AFTER").write_text("writer\n", encoding="utf-8")

    header = _pane(two_project_root, fixed_clock, "header")

    assert re.findall(r"\[(HALT[^]]*)\]", header) == ["HALT project-a", "HALT-AFTER project-a writer"]


@pytest.mark.rule("DASH-20")
def test_the_header_of_a_pseudocron_schedule_no_scheduler_runs_shows_the_start_command_and_no_firing(
    board_root: pathlib.Path, recording_shims: RecordingShims, fixed_clock: FixedClock
):
    recording_shims.add("crontab", stdout="")
    (board_root / "pseudocron.cfg").write_text("12 scripts/wake-batch.sh --agent=pm\n", encoding="utf-8")

    header = _pane(board_root, fixed_clock, "header")

    (line,) = [line for line in header.splitlines() if line.startswith("Next cron firings:")]
    assert f"python3 {board_root}/scripts/pseudocron.py" in line
    assert not re.search(r":12|\(in \d", line)
