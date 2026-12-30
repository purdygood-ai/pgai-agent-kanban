"""Tests of ``scripts/dashboard/show-progress.sh``: the progress pane of a project."""

from __future__ import annotations

import pathlib

import pytest

from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import BashResult, run_bash


def _run(root: pathlib.Path, words: str) -> BashResult:
    """Run show-progress.sh with the argument *words* (shell syntax), project-a named in the environment."""
    env = build_scrubbed_env(
        home_dir=root.parent,
        extra_env={
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(root.parent / "temp"),
            "PGAI_PROJECT_NAME": "project-a",
            "NO_COLOR": "1",
        },
    )
    return run_bash(root.parent, f"bash scripts/dashboard/show-progress.sh {words}", base_env=env)


@pytest.mark.rule("COMMON-05")
@pytest.mark.parametrize(
    "words",
    [
        pytest.param('--project ""', id="empty"),
        pytest.param("--project", id="last-word"),
        pytest.param("--project=", id="equals-sign-and-nothing-after-it"),
    ],
)
def test_a_project_flag_without_a_value_is_refused_before_any_project_is_read(two_project_root: pathlib.Path, words):
    done = _run(two_project_root, words)

    assert done.returncode == 1
    assert done.stdout == ""
    assert "show-progress.sh: --project needs a value (see show-progress.sh --help)" in done.stderr


@pytest.mark.rule("COMMON-05")
@pytest.mark.parametrize(
    "words", [pytest.param("--project project-b", id="two-words"), pytest.param("--project=project-b", id="one-word")]
)
def test_the_project_named_on_the_command_line_wins_over_the_environment_in_either_spelling(
    two_project_root: pathlib.Path, words: str
):
    # project-a, the project of the environment, has no task; project-b has two.
    for task in ("CODER-20260115-001-first", "CODER-20260115-002-second"):
        status = two_project_root / "projects" / "project-b" / "tasks" / task / "status.md"
        status.parent.mkdir()
        status.write_text("# Status\n\n## State\nBACKLOG\n", encoding="utf-8")

    done = _run(two_project_root, words)

    assert done.returncode == 0, done.stderr
    assert "Total: 2 tickets" in done.stdout
