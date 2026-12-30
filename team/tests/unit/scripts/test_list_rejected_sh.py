"""Tests of team/scripts/list-rejected.sh."""

from __future__ import annotations

import pathlib
import shlex

import pytest

from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import run_bash

HELD = {"project-a": "PRIORITY-2-sound-effects.md", "project-b": "BUG-7-login-fails.md"}


@pytest.mark.rule("INTAKE-07")
@pytest.mark.parametrize(
    ("arguments", "listed"),
    [
        pytest.param([], ["project-a", "project-b"], id="every-project"),
        pytest.param(["--project", "project-b"], ["project-b"], id="one-project"),
    ],
)
def test_the_quarantined_files_of_the_projects_asked_for_are_printed(
    tmp_path: pathlib.Path, two_project_root: pathlib.Path, arguments: list[str], listed: list[str]
) -> None:
    for project, name in HELD.items():
        folder = two_project_root / "projects" / project / "rejected"
        folder.mkdir(exist_ok=True)
        (folder / name).write_text("# A draft\n", encoding="utf-8")
    env = build_scrubbed_env(
        home_dir=tmp_path,
        extra_env={
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(two_project_root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp"),
        },
    )

    result = run_bash(tmp_path, shlex.join(["bash", "scripts/list-rejected.sh", *arguments]), base_env=env)

    assert result.returncode == 0, result.stderr
    assert result.stderr == ""
    assert [project for project, name in HELD.items() if name in result.stdout] == listed
