"""Tests of pgai_agent_kanban/cm/release_version.py: one reading of a task's Release Version for all its readers."""

from __future__ import annotations

import pathlib

import pytest
from pgai_agent_kanban.archive.plan import HOLD_IN_ACTIVE_RC, plan
from pgai_agent_kanban.cm import ship_policy_report_inputs
from pgai_agent_kanban.cm.claimed_items import derive_shipped_item_ids_from_tasks
from pgai_agent_kanban.cm.release_version import release_version_of, task_release_version, version_token
from tests.fixtures.archive_sandbox import ArchiveSandbox

pytestmark = pytest.mark.rule("VER-06")

RC = "v1.4.0"


def _tied_to_the_rc(tmp_path: pathlib.Path, written: str) -> dict[str, bool]:
    """For each reader: does it tie a finished TESTER task with this Release Version to RC, the active one?"""
    sandbox = ArchiveSandbox(tmp_path, active_rc=RC, last_released="v1.3.0")
    task = sandbox.add_task(sandbox.task_id("TESTER", 1), release_version=written)
    readme = task / "README.md"
    text = readme.read_text(encoding="utf-8")
    readme.write_text(
        text.replace("CODER", "TESTER").replace("Example.", "Fixes BUG-0001."),
        encoding="utf-8",
    )
    # The archive looks only at tasks older than the newest one of the role.
    sandbox.add_task(sandbox.task_id("TESTER", 2), release_version="v1.5.0")

    tasks_dir = str(sandbox.project_root / "tasks")
    release_state = str(sandbox.project_root / "release-state.md")
    lookup = ship_policy_report_inputs.tester_task_lookup(tasks_dir, RC, release_state)
    held = {item.item_id: item.code for item in plan(sandbox.project, 1, kanban_root=sandbox.root).held}
    return {
        "ship policy": lookup.task_dir == str(task),
        "promotion": derive_shipped_item_ids_from_tasks(tasks_dir, RC) == {"BUG-0001"},
        "archive": held.get(task.name) == HOLD_IN_ACTIVE_RC,
    }


@pytest.mark.parametrize(
    "written",
    [
        pytest.param("**v1.4.0**", id="bold"),
        pytest.param("`v1.4.0`", id="code"),
        pytest.param("v1.4.0 <!-- set at planning -->", id="comment"),
        pytest.param("v1.4.0 (second round)", id="text-after-it"),
        pytest.param("1.4.0", id="without-the-v"),
        pytest.param("__v1.4.0__", id="bold-underscores"),
        pytest.param("ai_v1.4.0", id="branch-prefix"),
    ],
)
def test_a_formatted_value_ties_the_task_to_its_rc_for_every_reader(tmp_path, written):
    assert _tied_to_the_rc(tmp_path, written) == {
        "ship policy": True,
        "promotion": True,
        "archive": True,
    }


@pytest.mark.parametrize(
    "written",
    ["TBD", "after v1.4.0", "v1.4", "**v1.4.1** (after v1.4.0)"],
    ids=["a-word", "version-not-first", "two-components", "another-version-first"],
)
def test_a_value_whose_first_word_is_not_the_rc_ties_the_task_for_no_reader(tmp_path, written):
    assert _tied_to_the_rc(tmp_path, written) == {
        "ship policy": False,
        "promotion": False,
        "archive": False,
    }


@pytest.mark.rule("OVW-25")
def test_a_readme_holding_a_byte_that_is_not_utf8_still_names_its_release(tmp_path):
    readme = tmp_path / "README.md"
    readme.write_bytes(b"# Task\n\n## Goal\nIt\x92s slow \xff here.\n\n## Release Version\nv1.4.0\n")

    assert task_release_version(readme) == RC


@pytest.mark.parametrize(
    ("written", "token"),
    [
        pytest.param("**v1.4.0**", "v1.4.0", id="bold"),
        pytest.param("__v1.4.0__", "v1.4.0", id="bold-underscores"),
        pytest.param("_v1.4.0_", "v1.4.0", id="italic-underscores"),
        pytest.param("__1.4.0__", "v1.4.0", id="bold-underscores-without-the-v"),
        pytest.param("___v1.4.0___", "v1.4.0", id="bold-italic-underscores"),
        pytest.param("__v1.4.0__ (second round)", "v1.4.0", id="bold-underscores-and-text-after-it"),
        pytest.param("ai_v1.4.0", "ai_v1.4.0", id="underscore-inside-the-word"),
        pytest.param("__TBD__", "tbd", id="a-word-in-bold-underscores"),
        pytest.param("__", "none", id="underscores-alone"),
        pytest.param("__none__", "none", id="none-in-bold-underscores"),
    ],
)
def test_underscores_around_the_first_word_are_dropped_and_one_inside_it_stays(written, token):
    assert version_token(written) == token


def test_a_branch_prefix_is_taken_off_only_by_the_release_version_reading():
    assert (version_token("ai_v1.4.0"), release_version_of("ai_v1.4.0")) == ("ai_v1.4.0", "v1.4.0")
