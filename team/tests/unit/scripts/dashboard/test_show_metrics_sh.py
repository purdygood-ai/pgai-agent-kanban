"""Tests of ``scripts/dashboard/show-metrics.sh``: the release metrics table of one project or of every project."""

from __future__ import annotations

import pathlib

import pytest

from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import run_bash


@pytest.mark.rule("COMMON-05")
@pytest.mark.parametrize("words", [pytest.param('--project ""', id="empty"), pytest.param("--project", id="last-word")])
def test_a_project_flag_without_a_value_is_refused_before_any_project_is_read(two_project_root: pathlib.Path, words):
    env = build_scrubbed_env(
        home_dir=two_project_root.parent,
        extra_env={
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(two_project_root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(two_project_root.parent / "temp"),
            "PGAI_PROJECT_NAME": "project-a",
        },
    )

    done = run_bash(two_project_root.parent, f"bash scripts/dashboard/show-metrics.sh {words}", base_env=env)

    assert done.returncode == 1
    assert done.stdout == ""
    assert "show-metrics.sh: --project needs a value (see show-metrics.sh --help)" in done.stderr
