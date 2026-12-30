"""scripts/intake.sh: its arguments, its exit status and its output channels.

The routing, naming and numbering decisions are proven at the module it calls,
in pgai_agent_kanban/ops/test_write.py.
"""

from __future__ import annotations

import pathlib

import pytest

from tests.fixtures.hand_filed_bug import write_hand_filed_bug
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import run_bash

INTAKE_FOLDERS = ("bugs", "priority", "requirements")


@pytest.fixture
def project(two_project_root: pathlib.Path) -> pathlib.Path:
    """project-a with its three intake folders."""
    project_dir = two_project_root / "projects" / "project-a"
    for name in INTAKE_FOLDERS:
        (project_dir / name).mkdir()
    return project_dir


def _intake(tmp_path: pathlib.Path, project: pathlib.Path, name: str, text: str):
    """Stage *text* as *name* and run intake.sh on it; (result, staged path)."""
    staged = tmp_path / "staged" / name
    staged.parent.mkdir()
    staged.write_text(text, encoding="utf-8")
    env = build_scrubbed_env(
        home_dir=tmp_path,
        extra_env={
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(project.parents[1]),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp"),
            "STAGED": str(staged),
        },
    )
    return run_bash(tmp_path, 'bash scripts/intake.sh --project project-a "$STAGED"', base_env=env), staged


def _filed(project: pathlib.Path) -> dict[str, str]:
    """Every file in the intake folders, by its path in the project, with its text."""
    return {
        str(path.relative_to(project)): path.read_text(encoding="utf-8")
        for name in INTAKE_FOLDERS
        for path in (project / name).iterdir()
    }


@pytest.mark.rule("INTAKE-01")
def test_a_deposit_exits_0_prints_the_filed_path_and_leaves_the_source(tmp_path, project):
    result, staged = _intake(tmp_path, project, "PRIORITY-0007-faster-boot.md", "# faster boot\n")

    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == [f"intake: deposited {project / 'priority' / staged.name}"]
    assert _filed(project) == {f"priority/{staged.name}": "# faster boot\n"}
    assert staged.read_text(encoding="utf-8") == "# faster boot\n"


@pytest.mark.rule("INTAKE-01")
def test_a_refused_name_exits_2_on_stderr_and_copies_nothing(tmp_path, project):
    result, staged = _intake(tmp_path, project, "notes for later.txt", "text\n")

    assert result.returncode == 2
    assert result.stdout == ""
    assert staged.name in result.stderr
    assert _filed(project) == {}


@pytest.mark.rule("INTAKE-03")
def test_an_existing_target_exits_3_and_keeps_its_content(tmp_path, project):
    (project / "priority" / "PRIORITY-0007-faster-boot.md").write_text("the first one\n", encoding="utf-8")

    result, staged = _intake(tmp_path, project, "PRIORITY-0007-faster-boot.md", "the second one\n")

    assert result.returncode == 3
    assert result.stdout == ""
    assert staged.name in result.stderr
    assert _filed(project) == {f"priority/{staged.name}": "the first one\n"}


@pytest.mark.rule("INTAKE-05")
def test_a_draft_of_a_live_bugs_defect_exits_5_and_names_that_bug_on_stderr(tmp_path, project):
    live = write_hand_filed_bug(project / "bugs", "BUG-0003", "lock-leak")

    result, _staged = _intake(tmp_path, project, "BUG-0009-lock-leak-again.md", "# BUG-0009-lock-leak-again\n")

    assert result.returncode == 5
    assert result.stdout == ""
    assert "BUG-0003" in result.stderr
    assert list(_filed(project)) == [f"bugs/{live.name}"]
