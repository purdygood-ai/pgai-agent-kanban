"""Tests of team/scripts/lib/cm/release_halt_after_spend.sh: what a release does with an armed HALT-AFTER."""

from __future__ import annotations

import pathlib

import pytest

from tests.fixtures.recording_shims import RecordingShims
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import BashResult, run_bash

SHIPPED = "# Release State\n\n## Active RC\nnone\n\n## Last Released\nv1.0.0\n"

# The step as a release runs it: strict mode, its release-state written, more steps to come.
SPEND_STEP = """
set -euo pipefail
source scripts/lib/halt_after_invoke.sh
source scripts/lib/cm/release_halt_after_spend.sh
cm_release_spend_halt_after_sentinel "$KANBAN_ROOT/projects/project-a" "$KANBAN_ROOT"
echo the-next-step-runs
"""


@pytest.fixture
def project(two_project_root: pathlib.Path) -> pathlib.Path:
    """The folder of project-a at the moment v1.0.0 has shipped and no RC is open."""
    path = two_project_root / "projects" / "project-a"
    (path / "release-state.md").write_text(SHIPPED, encoding="utf-8")
    return path


def _spend(tmp_path: pathlib.Path, project: pathlib.Path, *path_dirs: pathlib.Path) -> BashResult:
    root = project.parents[1]
    env = build_scrubbed_env(
        home_dir=tmp_path,
        extra_path_dirs=path_dirs,
        extra_env={
            "KANBAN_ROOT": str(root),
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp"),
        },
    )
    return run_bash(tmp_path, SPEND_STEP, base_env=env)


def _assert_release_went_on(result: BashResult) -> None:
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines()[-1] == "the-next-step-runs"


@pytest.mark.rule("HALT-12")
@pytest.mark.parametrize("token", ["rc:v1.0.0", "rc:v0.9.0", "coder"])
def test_a_satisfied_sentinel_halts_the_project_before_a_follow_on_rc_can_open(tmp_path, project, token):
    (project / "HALT-AFTER").write_text(f"{token}\n", encoding="utf-8")

    result = _spend(tmp_path, project)

    _assert_release_went_on(result)
    assert (project / "HALT").exists()
    assert not (project / "HALT-AFTER").exists()
    assert (project / "release-state.md").read_text(encoding="utf-8").count("## HALT Event") == 1


@pytest.mark.rule("HALT-12")
@pytest.mark.parametrize("token", ["rc:v2.0.0", "coder"])
def test_a_sentinel_still_draining_stays_armed_after_the_release(tmp_path, project, token):
    (project / "HALT-AFTER").write_text(f"{token}\n", encoding="utf-8")
    task = project / "tasks" / "CODER-20260115-001-work"
    task.mkdir(parents=True)
    (task / "status.md").write_text("# Status\n\n## State\nBACKLOG\n\n## Role\nCODER\n", encoding="utf-8")

    result = _spend(tmp_path, project)

    _assert_release_went_on(result)
    assert not (project / "HALT").exists()
    assert (project / "HALT-AFTER").read_text(encoding="utf-8") == f"{token}\n"
    assert (project / "release-state.md").read_text(encoding="utf-8") == SHIPPED


@pytest.mark.rule("HALT-12")
def test_a_halt_after_at_the_kanban_root_is_not_spent_by_a_release(tmp_path, project):
    root = project.parents[1]
    (root / "projects/project-b/release-state.md").write_text(SHIPPED, encoding="utf-8")
    (root / "HALT-AFTER").write_text("rc:v1.0.0\n", encoding="utf-8")

    result = _spend(tmp_path, project)

    _assert_release_went_on(result)
    assert "no HALT-AFTER sentinel present in the project; nothing to spend." in result.stdout
    assert [path.relative_to(root) for path in root.rglob("HALT")] == []
    assert (root / "HALT-AFTER").read_text(encoding="utf-8") == "rc:v1.0.0\n"
    assert (project / "release-state.md").read_text(encoding="utf-8") == SHIPPED


@pytest.mark.rule("HALT-12")
def test_an_evaluator_that_crashes_does_not_fail_the_release(
    tmp_path: pathlib.Path, project: pathlib.Path, recording_shims: RecordingShims
) -> None:
    (project / "HALT-AFTER").write_text("rc:v1.0.0\n", encoding="utf-8")
    evaluator = recording_shims.add("python3", exit_code=139, stderr="Segmentation fault\n")

    result = _spend(tmp_path, project, recording_shims.bin_dir)

    _assert_release_went_on(result)
    assert evaluator.calls
    assert (project / "HALT-AFTER").read_text(encoding="utf-8") == "rc:v1.0.0\n"
    assert (project / "release-state.md").read_text(encoding="utf-8") == SHIPPED


@pytest.mark.rule("HALT-12")
def test_a_promotion_that_fails_half_way_does_not_roll_the_release_back(tmp_path, project):
    (project / "HALT-AFTER").write_text("rc:v1.0.0\n", encoding="utf-8")
    # Read-only, so the HALT Event cannot be appended to it.
    release_state = project / "release-state.md"
    release_state.chmod(0o444)

    result = _spend(tmp_path, project)

    _assert_release_went_on(result)
    assert release_state.read_text(encoding="utf-8").startswith(SHIPPED)
