"""Tests of team/scripts/lib/git_remote_default.sh: the remote a project uses when it names none."""

from __future__ import annotations

import pathlib

import pytest

from pgai_agent_kanban.lib.git_remote import DEFAULT_REMOTE_NAME, resolve_git_remote_name
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import run_bash

pytestmark = pytest.mark.rule("GIT-06")


def test_the_bash_and_python_defaults_are_both_origin(tmp_path: pathlib.Path):
    result = run_bash(
        tmp_path,
        'set -euo pipefail; source scripts/lib/git_remote_default.sh; printf %s "$PP_GIT_REMOTE_NAME_DEFAULT"',
        base_env=build_scrubbed_env(home_dir=tmp_path),
    )

    assert (result.stdout, DEFAULT_REMOTE_NAME) == ("origin", "origin")


@pytest.mark.parametrize(
    ("project_cfg", "remote"),
    [
        pytest.param("[project]\ngit_remote_name = upstream\n", "upstream", id="configured"),
        pytest.param("[project]\nworkflow_type = release\n", "origin", id="absent"),
        pytest.param("[project]\ngit_remote_name =\n", "origin", id="blank"),
        pytest.param(None, "origin", id="no-config-file"),
    ],
)
def test_bash_and_python_name_the_same_remote_for_a_project(
    two_project_root: pathlib.Path, tmp_path: pathlib.Path, project_cfg: str | None, remote: str
):
    project = two_project_root / "projects/project-a"
    (project / "project.cfg").unlink()
    if project_cfg is not None:
        (project / "project.cfg").write_text(project_cfg, encoding="utf-8")
    env = build_scrubbed_env(
        home_dir=tmp_path,
        extra_env={
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(two_project_root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp"),
        },
    )

    result = run_bash(
        tmp_path,
        "set -euo pipefail; source scripts/lib/project_paths.sh; pp_git_remote_name project-a",
        base_env=env,
    )

    assert (result.returncode, result.stdout.strip()) == (0, remote), result.stderr
    assert resolve_git_remote_name(project, "project-a") == remote
