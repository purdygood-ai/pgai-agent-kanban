"""Tests of team/scripts/lib/overwatch_lib.sh: one OVERWATCH firing at a time on a project."""

from __future__ import annotations

import pathlib

import pytest

from tests.fixtures.deadline_wait import wait_until
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import BashResult, run_bash

_TEAM = pathlib.Path(__file__).resolve().parents[4]

# One firing for project $1: its work adds a line to the file $2, then runs $3.
_FIRING = """\
set -euo pipefail
source scripts/lib/overwatch_lib.sh
source scripts/lib/overwatch_protocol.sh
act() { echo acted >> "$1"; eval "$2"; }
overwatch_run_with_firing_lock "$1" overwatch-sweep act "$2" "$3"
"""


@pytest.fixture
def env(tmp_path: pathlib.Path, two_project_root: pathlib.Path) -> dict[str, str]:
    return build_scrubbed_env(
        home_dir=tmp_path,
        extra_env={
            "KANBAN_ROOT": str(two_project_root),
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(two_project_root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp"),
        },
    )


@pytest.fixture
def firing_at_work(tmp_path, env, process_holder):
    """A firing in the middle of its work on project-a; its work so far is the one line of the file."""
    acted = tmp_path / "acted-on-project-a"
    argv = ["bash", "-c", _FIRING, "firing", "project-a", str(acted), "read -r _ || true"]
    firing = process_holder.start(argv, env=env, cwd=str(_TEAM))
    wait_until(acted.exists, what="the first firing's work")
    return firing, acted


def _fire(tmp_path: pathlib.Path, env: dict[str, str], project: str, acted: pathlib.Path) -> BashResult:
    return run_bash(tmp_path, f"set -- {project} {acted} true\n{_FIRING}", base_env=env)


def _log_rows(root: pathlib.Path, project: str) -> list[list[str]]:
    log = root / "projects" / project / "overwatch" / "actions.log"
    return [line.split("\t") for line in log.read_text(encoding="utf-8").splitlines()]


@pytest.mark.rule("OVW-03")
def test_a_firing_that_finds_the_project_held_does_nothing_logs_the_skip_and_exits_0(
    tmp_path, two_project_root, env, firing_at_work
):
    _firing, acted = firing_at_work

    result = _fire(tmp_path, env, "project-a", acted)

    assert result.returncode == 0, result.stderr
    assert acted.read_text(encoding="utf-8") == "acted\n"
    assert "overwatch.firing_lock_held" in result.stderr
    (row,) = _log_rows(two_project_root, "project-a")
    assert row[1:4] == ["overwatch-sweep", "project-a", "firing-skipped:lock-held"]


@pytest.mark.rule("OVW-03")
def test_a_firing_works_on_another_project_while_one_is_held(tmp_path, two_project_root, env, firing_at_work):
    acted = tmp_path / "acted-on-project-b"

    result = _fire(tmp_path, env, "project-b", acted)

    assert result.returncode == 0, result.stderr
    assert acted.read_text(encoding="utf-8") == "acted\n"
    assert _log_rows(two_project_root, "project-b") == []


@pytest.mark.rule("OVW-03")
def test_the_next_firing_works_on_the_project_once_the_first_has_ended(tmp_path, env, firing_at_work):
    firing, acted = firing_at_work
    firing.stdin.close()
    firing.wait(timeout=5)

    result = _fire(tmp_path, env, "project-a", acted)

    assert result.returncode == 0, result.stderr
    assert acted.read_text(encoding="utf-8") == "acted\nacted\n"
