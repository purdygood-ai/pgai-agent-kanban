"""Tests of ``scripts/collect-reasoning-traces.sh``: the reasoning traces of one kind of agent, across projects or for one."""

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

    done = run_bash(two_project_root.parent, f"bash scripts/collect-reasoning-traces.sh coder {words}", base_env=env)

    assert done.returncode == 1
    assert done.stdout == ""
    assert "collect-reasoning-traces.sh: --project needs a value (see collect-reasoning-traces.sh --help)" in done.stderr
