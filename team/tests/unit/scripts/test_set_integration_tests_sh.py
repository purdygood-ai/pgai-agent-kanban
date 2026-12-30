"""Tests of scripts/set-integration-tests.sh: the call with no action, and the level --show prints."""

from __future__ import annotations

import pathlib

import pytest

from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import BashResult, run_bash


@pytest.fixture
def project_cfg(two_project_root) -> pathlib.Path:
    path = two_project_root / "projects/project-a/project.cfg"
    with path.open("a", encoding="utf-8") as cfg:
        cfg.write("\n[testing]\nintegration_tests = full\n")
    return path


@pytest.fixture
def run(tmp_path, two_project_root):
    """Run the script on project-a with the given options."""

    def run(options: str = "") -> BashResult:
        env = build_scrubbed_env(
            home_dir=tmp_path,
            extra_env={
                "PGAI_AGENT_KANBAN_ROOT_PATH": str(two_project_root),
                "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp"),
            },
        )
        return run_bash(tmp_path, f"bash scripts/set-integration-tests.sh --project project-a {options}", base_env=env)

    return run


@pytest.mark.rule("TEST-20")
def test_a_call_with_no_action_is_refused_and_changes_nothing(run, project_cfg):
    before = project_cfg.read_bytes()
    done = run()
    assert (done.returncode, done.stdout) == (1, "")
    assert "--show" in done.stderr and "--level" in done.stderr
    assert project_cfg.read_bytes() == before


@pytest.mark.rule("TEST-20")
def test_show_prints_the_level_of_the_project(run, project_cfg):
    done = run("--show")
    assert (done.returncode, done.stdout) == (0, "full\n"), done.stderr
