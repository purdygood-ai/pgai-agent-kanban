"""Tests of ``scripts/dashboard/show-status-window.sh``: the one-screen status pane."""

from __future__ import annotations

import pathlib
import re

import pytest

from tests.fixtures.recording_shims import RecordingShims
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import run_bash


@pytest.mark.rule("DASH-20")
def test_a_pseudocron_schedule_no_scheduler_runs_shows_the_start_command_in_place_of_the_firings(
    two_project_root: pathlib.Path, recording_shims: RecordingShims
):
    recording_shims.add("crontab", stdout="")
    (two_project_root / "pseudocron.cfg").write_text("12 scripts/wake-batch.sh --agent=pm\n", encoding="utf-8")
    env = build_scrubbed_env(
        home_dir=two_project_root.parent,
        extra_path_dirs=[recording_shims.bin_dir],
        extra_env={
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(two_project_root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(two_project_root.parent / "temp"),
            "PGAI_PROJECT_NAME": "project-a",
            "NO_COLOR": "1",
        },
    )

    done = run_bash(two_project_root.parent, "bash scripts/dashboard/show-status-window.sh", base_env=env)

    assert done.returncode == 0, done.stderr
    assert "Next cron firings:" in done.stdout
    assert f"python3 {two_project_root}/scripts/pseudocron.py" in done.stdout
    assert not re.search(r"\(in \d|\bin \d+ min", done.stdout)
