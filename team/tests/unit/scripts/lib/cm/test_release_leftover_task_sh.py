"""Tests of team/scripts/lib/cm/release_leftover_task.sh: a release task ships its own version or nothing."""

from __future__ import annotations

import pathlib

import pytest

from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.fixtures.throwaway_repo import ThrowawayRepo
from tests.fixtures.two_project import add_registered_project
from tests.unit.shell_harness import BashResult, run_bash

pytestmark = pytest.mark.rule("REL-30")

TASK = "CM-20990101-001-release-1-0-0"
VERSION = "v1.0.0"
TAG = f"ai_{VERSION}"
OPEN = "v1.1.0"
LEFTOVER = "[cm-release] Leftover release task:"
NO_RC_BRANCH = "ERROR: no local ai_rc/* branch found.\nThere is no active release candidate to close.\n"
_LIBS = "error_contract pp_run_ops config_loader project_paths dev_tree projects cm_release_hooks cm/release_preflight"


@pytest.fixture
def project(two_project_root: pathlib.Path, throwaway_repo: ThrowawayRepo) -> pathlib.Path:
    """A registered, local-only project with no RC open, and release task TASK for VERSION."""
    path = add_registered_project(two_project_root, "demo")
    cfg = path / "project.cfg"
    cfg.write_text(
        cfg.read_text(encoding="utf-8").replace(
            "dev_tree_path = /dev/null",
            f"dev_tree_path = {throwaway_repo.tree}\nbranch_prefix = ai_\npush_to_remote = false",
        ),
        encoding="utf-8",
    )
    task = path / "tasks" / TASK
    task.mkdir(parents=True)
    (task / "README.md").write_text(f"# {TASK}\n\n## Release Version\n{VERSION}\n", encoding="utf-8")
    (task / "status.md").write_text(
        f"# Status\n\n## Task\n{TASK}\n\n## State\nWORKING\n\n## Summary\nnone\n\n## Needs Human\nno\n",
        encoding="utf-8",
    )
    return path


def _open(project: pathlib.Path, repo: ThrowawayRepo) -> None:
    """Make OPEN the Active RC, with its RC branch."""
    state = project / "release-state.md"
    state.write_text(state.read_text(encoding="utf-8").replace("none", OPEN, 1), encoding="utf-8")
    repo.git("branch", f"ai_rc/{OPEN}")


def _preflight(tmp_path: pathlib.Path, project: pathlib.Path, *, task: str = TASK, **variables: str) -> BashResult:
    """Run the release's own preflight for the project, as release.sh does, for *task* ("" for none)."""
    root = str(project.parents[1])
    env = build_scrubbed_env(
        home_dir=tmp_path,
        extra_env={
            "PGAI_AGENT_KANBAN_ROOT_PATH": root,
            "KANBAN_ROOT": root,
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp"),
            "PROJECT_ARG": project.name,
        },
    )
    script = (
        f"for lib in {_LIBS}; do source scripts/lib/$lib.sh; done; source scripts/lib/cm/release_ship_posture.sh; "
        'set -euo pipefail; git_step() { shift; "$@"; }; cm_release_preflight; echo "preflight passed"'
    )
    return run_bash(
        tmp_path,
        script,
        base_env=env,
        extra_env={"PGAI_TASK_ID": task, "PGAI_CM_SCRIPTED_RELEASE_TASK": "", **variables},
    )


def _refs_and_state(project: pathlib.Path, repo: ThrowawayRepo) -> tuple[str, str]:
    return repo.git("for-each-ref", "--format=%(refname) %(objectname)"), (project / "release-state.md").read_text(
        encoding="utf-8"
    )


def _leftover_lines(result: BashResult) -> list[str]:
    return [line for line in result.stdout.splitlines() if line.startswith(LEFTOVER)]


def test_a_task_for_a_released_version_with_no_release_open_exits_6_and_changes_nothing(
    tmp_path, project, throwaway_repo
):
    throwaway_repo.git("tag", TAG)
    before = _refs_and_state(project, throwaway_repo)

    result = _preflight(tmp_path, project)

    assert result.returncode == 6, result.stdout + result.stderr
    lines = _leftover_lines(result)
    assert len(lines) == 1 and VERSION in lines[0] and TAG in lines[0], result.stdout
    assert "cm-release.leftover-release-task" in result.stderr
    assert "remedy" in result.stderr
    assert NO_RC_BRANCH not in result.stderr
    assert _refs_and_state(project, throwaway_repo) == before


@pytest.mark.parametrize("case", ["no task", "version not tagged", "task not CM"])
def test_with_no_release_open_and_no_released_task_step_2_stops_on_the_missing_rc_branch(
    tmp_path, project, throwaway_repo, case
):
    task = {"no task": "", "task not CM": "CODER-20990101-001-release-1-0-0"}.get(case, TASK)
    if case != "version not tagged":
        throwaway_repo.git("tag", TAG)

    result = _preflight(tmp_path, project, task=task)

    assert result.returncode == 1, result.stdout + result.stderr
    assert result.stderr.endswith(NO_RC_BRANCH), result.stderr
    assert _leftover_lines(result) == []


def test_a_decide_only_run_with_no_release_open_ends_the_same_with_and_without_the_task(
    tmp_path, project, throwaway_repo
):
    throwaway_repo.git("tag", TAG)

    without = _preflight(tmp_path, project, task="", _CM_DECIDE_ONLY="true")
    with_task = _preflight(tmp_path, project, _CM_DECIDE_ONLY="true")

    assert (with_task.returncode, with_task.stdout, with_task.stderr) == (
        without.returncode,
        without.stdout,
        without.stderr,
    )
    assert with_task.returncode == 1 and with_task.stderr.endswith(NO_RC_BRANCH), with_task.stderr


@pytest.mark.parametrize(("tagged", "code", "state"), [(True, 6, "WORKING"), (False, 5, "WONT-DO")])
def test_a_task_for_another_version_while_a_release_is_open_ships_nothing(
    tmp_path, project, throwaway_repo, tagged, code, state
):
    _open(project, throwaway_repo)
    if tagged:
        throwaway_repo.git("tag", TAG)
    before = _refs_and_state(project, throwaway_repo)

    result = _preflight(tmp_path, project)

    assert result.returncode == code, result.stdout + result.stderr
    lines = _leftover_lines(result)
    assert len(lines) == 1 and VERSION in lines[0] and OPEN in lines[0], result.stdout
    assert _refs_and_state(project, throwaway_repo) == before
    status = (project / "tasks" / TASK / "status.md").read_text(encoding="utf-8")
    assert f"## State\n{state}\n" in status, result.stderr


def test_a_task_for_the_open_release_goes_on_past_the_check(tmp_path, project, throwaway_repo):
    _open(project, throwaway_repo)
    readme = project / "tasks" / TASK / "README.md"
    readme.write_text(readme.read_text(encoding="utf-8").replace(VERSION, OPEN), encoding="utf-8")

    result = _preflight(tmp_path, project)

    assert _leftover_lines(result) == []
    assert f"Found RC branch: ai_rc/{OPEN}" in result.stdout, result.stdout + result.stderr
