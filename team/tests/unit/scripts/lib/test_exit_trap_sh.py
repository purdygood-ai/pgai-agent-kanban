"""Tests of team/scripts/lib/exit_trap.sh: every registered exit cleanup runs."""

from __future__ import annotations

import pathlib

import pytest

from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import BashResult, run_bash

LOAD = "set -euo pipefail; source scripts/lib/exit_trap.sh\n"


def run(tmp_path: pathlib.Path, script: str) -> BashResult:
    """Run *script* in strict mode with the library loaded; each cleanup prints its own name."""
    return run_bash(tmp_path, LOAD + script, base_env=build_scrubbed_env(home_dir=tmp_path))


@pytest.mark.rule("COMMON-06")
@pytest.mark.parametrize(
    ("ending", "status"),
    [
        pytest.param("true", 0, id="end-of-script"),
        pytest.param("exit 3", 3, id="exit-status"),
        pytest.param("(exit 4); echo unreachable", 4, id="failed-command"),
    ],
)
def test_the_cleanups_of_a_script_and_of_two_libraries_all_run(tmp_path, ending, status):
    result = run(
        tmp_path,
        f"""trap 'echo script' EXIT
        exit_trap_add 'echo library-one'
        source scripts/lib/exit_trap.sh
        exit_trap_add 'echo library-two'
        {ending}""",
    )

    assert sorted(result.stdout.split()) == ["library-one", "library-two", "script"]
    assert result.returncode == status


@pytest.mark.rule("COMMON-06")
def test_a_cleanup_that_fails_does_not_stop_the_others(tmp_path):
    result = run(
        tmp_path,
        """trap 'echo script' EXIT
        exit_trap_add 'echo first'
        exit_trap_add 'false; no_such_command 2>/dev/null'
        exit_trap_add 'echo last'""",
    )

    assert sorted(result.stdout.split()) == ["first", "last", "script"]
    assert result.returncode == 0


@pytest.mark.rule("COMMON-06")
def test_a_plain_trap_set_between_two_registrations_runs_with_both(tmp_path):
    result = run(
        tmp_path,
        """exit_trap_add 'echo before'
        trap 'echo plain' EXIT
        exit_trap_add 'echo after'""",
    )

    assert sorted(result.stdout.split()) == ["after", "before", "plain"]


@pytest.mark.rule("COMMON-06")
def test_a_plain_trap_set_over_an_earlier_plain_trap_replaces_it(tmp_path):
    result = run(
        tmp_path,
        """trap 'echo script' EXIT
        exit_trap_add 'echo library-one'
        trap 'echo plain' EXIT
        exit_trap_add 'echo library-two'""",
    )

    assert sorted(result.stdout.split()) == ["library-one", "library-two", "plain"]


@pytest.mark.rule("COMMON-06")
def test_a_subshell_runs_its_own_cleanup_and_leaves_the_parents_for_the_parent(tmp_path):
    result = run(
        tmp_path,
        """exit_trap_add 'echo parent'
        (exit_trap_add 'echo child'; echo in-subshell)
        echo back-in-parent""",
    )

    assert result.stdout.split() == ["in-subshell", "child", "back-in-parent", "parent"]


@pytest.mark.rule("COMMON-06")
def test_dropping_one_cleanup_keeps_the_others(tmp_path):
    result = run(
        tmp_path,
        """trap 'echo script' EXIT
        exit_trap_add 'echo kept'
        exit_trap_add 'echo dropped'
        exit_trap_remove 'echo dropped'""",
    )

    assert sorted(result.stdout.split()) == ["kept", "script"]
