"""Tests of ``scripts/dashboard/training-logs.sh``: which projects the task-notes window shows."""

from __future__ import annotations

import pathlib

import pytest

from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.fixtures.two_project import build_two_project_root
from tests.unit.shell_harness import BashResult, run_bash

#: The setting the window names when it shows no project.
PROJECT_SETTING = "[training] reasoning_trace = true"


def _render(tmp_path: pathlib.Path, root: pathlib.Path, extra_env: dict[str, str]) -> BashResult:
    """One pass of the window over *root*, colourless, with *extra_env* on top of a scrubbed environment."""
    env = build_scrubbed_env(
        home_dir=tmp_path,
        extra_env={
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp"),
            "NO_COLOR": "1",
            **extra_env,
        },
    )
    return run_bash(tmp_path, f"bash scripts/dashboard/training-logs.sh --kanban-root {root}", base_env=env)


@pytest.mark.rule("DASH-21")
def test_the_deprecated_variable_shows_every_project_and_without_it_the_window_names_the_project_setting(
    tmp_path: pathlib.Path,
):
    # Neither project turns its notes on nor has a notes folder yet.
    root = build_two_project_root(tmp_path)

    every = _render(tmp_path, root, {"PGAI_REASONING_TRACE": "1"})
    none = _render(tmp_path, root, {})

    assert every.returncode == 0, every.stderr
    assert "project-a" in every.stdout and "project-b" in every.stdout
    assert none.returncode == 0, none.stderr
    assert PROJECT_SETTING in none.stdout
    assert "project-a" not in none.stdout and "PGAI_REASONING_TRACE" not in none.stdout
