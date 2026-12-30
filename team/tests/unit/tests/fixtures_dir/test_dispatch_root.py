"""Tests of tests/fixtures/dispatch_root.py."""

from __future__ import annotations

import pytest

from tests.fixtures.dispatch_root import Dispatch
from tests.fixtures.status_sections import section

pytestmark = pytest.mark.rule("TEST-29")

_TASK = "CODER-20260115-001-add-login"


@pytest.fixture
def dispatch(two_project_root, tmp_path, recording_shims) -> Dispatch:
    return Dispatch(two_project_root, tmp_path, recording_shims)


def test_a_task_is_queued_for_the_role_its_id_names_with_the_marker_and_sections_asked_for(dispatch):
    status = dispatch.add_task(_TASK, readme={"Role": "JANITOR"}, state=None, marker="B", status={"Resume Mode": "x"})

    assert dispatch.marker(_TASK) == "B"
    assert section(status, "State") is None
    assert section(status, "Resume Mode") == "x"
    assert section(status.with_name("README.md"), "Role") == "JANITOR"


def test_a_script_runs_in_the_wake_of_its_agent_inside_the_project(dispatch):
    dispatch.add_task(_TASK)

    result = dispatch.run('printf "%s %s\\n" "$AGENT" "$(get_first_pending_task)"', agent="coder")

    assert result.stdout.splitlines()[-1] == f"coder {_TASK}"


def test_a_failing_script_fails_the_test(dispatch):
    assert dispatch.bash("exit 3").returncode == 3
    with pytest.raises(AssertionError):
        dispatch.run("exit 3")
