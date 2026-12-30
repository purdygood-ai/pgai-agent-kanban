"""Tests of pgai_agent_kanban/archive/plan.py: what an archive run would move, and the tasks still needed."""

from __future__ import annotations

import pathlib

import pytest
from pgai_agent_kanban.archive.plan import HOLD_PREREQUISITE, _cli_main, needed_tasks, plan
from tests.fixtures.archive_sandbox import ArchiveSandbox


def _waiting_project(tmp_path: pathlib.Path) -> tuple[ArchiveSandbox, dict[str, str]]:
    """A project whose unfinished tasks name prerequisites in every written form; the tasks by role."""
    sandbox = ArchiveSandbox(tmp_path)
    names = ("first", "second", "third", "fourth", "fifth", "sixth", "seventh")
    ids = {name: sandbox.task_id("CODER", number, slug=name) for number, name in enumerate(names, start=1)}
    release = sandbox.task_id("CM", 8, slug="release")
    sandbox.add_task(ids["first"])
    sandbox.add_task(ids["second"])
    sandbox.add_task(release, "WAITING", prerequisites=(ids["first"], f"{ids['second']} (merged first)"))
    backlog = sandbox.add_task(ids["third"], "BACKLOG")
    readme = backlog / "README.md"
    readme.write_text(
        readme.read_text(encoding="utf-8").replace(
            "## Prerequisites\nnone\n", f"## Prerequisites\n{ids['first']}, {ids['fourth']}\n"
        ),
        encoding="utf-8",
    )
    sandbox.add_task(ids["fourth"])
    sandbox.add_task(ids["fifth"], None, prerequisites=(ids["sixth"],))
    sandbox.add_task(ids["sixth"], "DONE", prerequisites=(ids["seventh"],))
    sandbox.add_task(ids["seventh"])
    return sandbox, {**ids, "release": release}


@pytest.mark.rule("CLEAN-03")
def test_needed_tasks_maps_what_each_unfinished_task_names_and_nothing_a_finished_one_names(
    tmp_path: pathlib.Path,
) -> None:
    sandbox, ids = _waiting_project(tmp_path)

    assert needed_tasks(sandbox.project_root) == {
        ids["first"]: [ids["release"], ids["third"]],
        ids["second"]: [ids["release"]],
        ids["fourth"]: [ids["third"]],
        ids["sixth"]: [ids["fifth"]],
    }


@pytest.mark.rule("CLEAN-03")
def test_the_needed_tasks_verb_prints_each_prerequisite_with_the_first_task_that_names_it(
    tmp_path: pathlib.Path, capsys: pytest.CaptureFixture[str]
) -> None:
    sandbox, ids = _waiting_project(tmp_path)

    code = _cli_main(["needed_tasks", "--project-root", str(sandbox.project_root)])

    assert code == 0
    assert capsys.readouterr().out.splitlines() == [
        f"{ids['first']} {ids['release']}",
        f"{ids['second']} {ids['release']}",
        f"{ids['fourth']} {ids['third']}",
        f"{ids['sixth']} {ids['fifth']}",
    ]


@pytest.mark.rule("CLEAN-03")
def test_a_project_without_a_tasks_folder_needs_no_task(tmp_path: pathlib.Path) -> None:
    assert needed_tasks(tmp_path / "no-project") == {}


@pytest.mark.rule("CLEAN-02")
def test_the_plan_holds_a_finished_task_an_unfinished_task_names_and_moves_one_a_finished_task_names(
    tmp_path: pathlib.Path,
) -> None:
    sandbox, ids = _waiting_project(tmp_path)
    sandbox.add_task(sandbox.task_id("CODER", 99, slug="newest"))

    result = plan(sandbox.project, 1, kanban_root=sandbox.root)

    held = {item.item_id: (item.code, item.detail) for item in result.held}
    assert {ids[name]: held[ids[name]][0] for name in ("first", "second", "fourth", "sixth")} == {
        ids[name]: HOLD_PREREQUISITE for name in ("first", "second", "fourth", "sixth")
    }
    assert ids["release"] in held[ids["first"]][1]
    assert ids["seventh"] in result.ids_in("tasks")
