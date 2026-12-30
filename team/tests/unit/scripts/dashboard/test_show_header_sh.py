"""Tests of ``scripts/dashboard/show-header.sh``: the header of one project, in window 0 and in its drill window."""

from __future__ import annotations

import pathlib
import re
import shlex
import shutil
import subprocess

import pytest

from tests.fixtures.dashboard_render_fixture import install_package_anchor
from tests.fixtures.recording_shims import RecordingShims
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import run_bash


@pytest.fixture
def root(two_project_root: pathlib.Path) -> pathlib.Path:
    """A root with project-a and project-b that holds the dashboard's helpers, as an install does."""
    install_package_anchor(two_project_root)
    return two_project_root


def _run(root: pathlib.Path, project: str) -> subprocess.CompletedProcess[str]:
    env = build_scrubbed_env(
        home_dir=root.parent,
        extra_path_dirs=[root.parent / "shim-bin"],
        extra_env={
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(root.parent / "temp"),
            "NO_COLOR": "1",
        },
    )
    return run_bash(root.parent, f"bash scripts/dashboard/show-header.sh --project {project}", base_env=env)


def _chain(root: pathlib.Path) -> tuple[str, list[str]]:
    """The headline of project-a's header (``chain=<headline>``) and the text of each bracket after it."""
    done = _run(root, "project-a")
    assert done.returncode == 0, done.stderr
    (line,) = [line for line in done.stdout.splitlines() if "chain=" in line]
    return re.search(r"chain=(\w+)", line)[1], re.findall(r"\[([^]]*)\]", line)


@pytest.mark.rule("DASH-03")
@pytest.mark.parametrize(
    ("sentinels", "headline", "brackets"),
    [
        pytest.param({}, "RUNNING", [], id="nothing-active"),
        pytest.param(
            {"HALT": "", "projects/project-a/HALT-AFTER": "coder\n"},
            "HALT",
            ["HALT GLOBAL", "HALT-AFTER project-a coder"],
            id="global-halt-and-the-projects-drain",
        ),
        pytest.param(
            {"HALT-AFTER": "coder\n", "projects/project-a/HALT": "", "projects/project-a/HALT-AFTER": "rc:v1.2.3\n"},
            "HALT",
            ["HALT project-a", "HALT-AFTER project-a until v1.2.3"],
            id="the-projects-halt-and-drain",
        ),
        pytest.param({"HALT-AFTER": "coder\n"}, "RUNNING", [], id="kanban-root-halt-after-is-ignored"),
    ],
)
def test_the_header_names_every_active_global_and_project_halt(
    root: pathlib.Path, sentinels: dict[str, str], headline: str, brackets: list[str]
):
    for name, text in sentinels.items():
        (root / name).write_text(text, encoding="utf-8")

    assert _chain(root) == (headline, brackets)


@pytest.mark.rule("DASH-02", "DASH-03")
def test_the_header_says_unknown_when_the_halt_state_cannot_be_read(
    root: pathlib.Path, recording_shims: RecordingShims
):
    real = shlex.quote(shutil.which("python3"))
    recording_shims.add("python3", body=f'[[ "$*" == *halt_state.py* ]] && exit 1\nexec {real} "$@"')

    # The kanban-wide HALT is one file test and is read whatever the helper does.
    assert _chain(root) == ("UNKNOWN", ["HALT project-a: unknown"])


@pytest.mark.rule("DASH-03")
def test_a_mistyped_project_name_gets_an_error_and_no_header(root: pathlib.Path):
    done = _run(root, "projct-a")

    assert done.returncode != 0
    assert "chain=" not in done.stdout
    assert "projct-a" in done.stderr


@pytest.mark.rule("DASH-20")
def test_a_pseudocron_schedule_no_scheduler_runs_shows_the_start_command_in_place_of_the_firings(
    root: pathlib.Path, recording_shims: RecordingShims
):
    recording_shims.add("crontab", stdout="")
    (root / "pseudocron.cfg").write_text("12 scripts/wake-batch.sh --agent=pm\n", encoding="utf-8")

    done = _run(root, "project-a")

    assert done.returncode == 0, done.stderr
    assert "Next cron firings:" in done.stdout
    assert f"python3 {root}/scripts/pseudocron.py" in done.stdout
    assert not re.search(r":12|\(in \d", done.stdout)
