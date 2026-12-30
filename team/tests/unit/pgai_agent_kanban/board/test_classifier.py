"""Tests of ``pgai_agent_kanban/board/classifier.py``: the one classifier behind the columns and GET /board."""

from __future__ import annotations

import json
import pathlib
import types

import pytest

from pgai_agent_kanban.api.routers.board import get_board
from pgai_agent_kanban.board import classify_input_item, classify_queue_item
from pgai_agent_kanban.dashboard.column_render.multi import ProjectSource, gather_project_entries

ACTIVE_RC = "v1.1.0"
LAST_RELEASED = "v1.0.0"


def _intake(project: pathlib.Path, folder: str, name: str, status: str) -> pathlib.Path:
    path = project / folder / f"{name}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"# {name}\n\n## Status\n{status}\n", encoding="utf-8")
    return path


def _bundle(project: pathlib.Path, version: str, status: str, *items: pathlib.Path) -> None:
    path = _intake(project, "requirements", f"{version}-bundle", status)
    listed = "".join(f"- {item.name} (`{item}`)\n" for item in items)
    with path.open("a", encoding="utf-8") as bundle:
        bundle.write(f"\n## Target Version\n{version}\n\n## Bundled Items\n{listed}")


def _task(project: pathlib.Path, task_id: str, state: str) -> str:
    """Write the task's status.md; returns its queue line, whose marker says nothing about the state."""
    folder = project / "tasks" / task_id
    folder.mkdir(parents=True)
    (folder / "status.md").write_text(f"# Status\n\n## State\n{state}\n", encoding="utf-8")
    return f"- [ ] {task_id}\n"


@pytest.mark.rule("DASH-05")
@pytest.mark.parametrize("closed", ["wont-do", "duplicate"])
def test_an_item_closed_without_work_keeps_its_own_status(tmp_path: pathlib.Path, closed: str):
    bug = _intake(tmp_path, "bugs", "BUG-0001-example", closed)

    assert classify_input_item(bug, "BUGS", ACTIVE_RC, LAST_RELEASED) == closed


@pytest.mark.rule("DASH-05")
def test_a_wont_do_task_is_not_done():
    assert classify_queue_item("WONT-DO") == "wont-do"
    assert classify_queue_item("DONE") == "done"


@pytest.mark.rule("DASH-05")
def test_a_superseded_item_reads_as_wont_do(tmp_path: pathlib.Path):
    priority = _intake(tmp_path, "priority", "PRIORITY-0001-example", "superseded")

    assert classify_input_item(priority, "PRIORITIES", ACTIVE_RC, LAST_RELEASED) == "wont-do"


@pytest.mark.rule("DASH-05")
@pytest.mark.parametrize(
    ("bundles", "expected"), [(["done"], "carried"), (["done", "running"], "working")], ids=["all-closed", "one-live"]
)
def test_a_running_item_is_carried_once_every_bundle_listing_it_is_closed(
    tmp_path: pathlib.Path, bundles: list[str], expected: str
):
    bug = _intake(tmp_path, "bugs", "BUG-0001-example", "running")
    for number, status in enumerate(bundles):
        _bundle(tmp_path, f"v1.0.{number}", status, bug)

    assert classify_input_item(bug, "BUGS", ACTIVE_RC, LAST_RELEASED) == expected


@pytest.mark.rule("DASH-05")
def test_the_columns_and_the_board_read_give_every_item_the_same_status(two_project_root: pathlib.Path):
    project = two_project_root / "projects" / "project-a"
    (project / "release-state.md").write_text(
        f"# Release State\n\n## Active RC\n{ACTIVE_RC}\n\n## Last Released\n{LAST_RELEASED}\n", encoding="utf-8"
    )
    bugs = ["open", "running", "needs-operator", "done", "wont-do", "duplicate", "superseded", "blocked"]
    for number, status in enumerate(bugs, start=1):
        _intake(project, "bugs", f"BUG-000{number}-example", status)
    carried = _intake(project, "bugs", "BUG-0009-example", "running")
    _bundle(project, LAST_RELEASED, "done", carried)
    _bundle(project, ACTIVE_RC, "running")
    _bundle(project, "v1.2.0", "open")
    states = ["BACKLOG", "WAITING", "WORKING", "BLOCKED", "DONE", "WONT-DO"]
    queue = [_task(project, f"CODER-20260115-00{n}-example", state) for n, state in enumerate(states, start=1)]
    backlog = project / "tasks" / "queues" / "coder_backlog.md"
    backlog.write_text("# CODER Backlog\n\n" + "".join(queue), encoding="utf-8")

    config = types.SimpleNamespace(kanban_root=two_project_root)
    app = types.SimpleNamespace(state=types.SimpleNamespace(api_cfg=config))
    answer = json.loads(get_board(types.SimpleNamespace(app=app), project=None, warnings=[]).body)
    board = {column["name"]: {item["key"]: item["status"] for item in column["items"]} for column in answer["columns"]}
    board["CODER"] = {key.split("-", 1)[1].rsplit("-", 1)[0]: status for key, status in board["CODER"].items()}

    def column(subcommand: str, column_type: str, **paths: str) -> dict[str, str]:
        source = ProjectSource("project-a", "", active_rc=ACTIVE_RC, last_released=LAST_RELEASED, **paths)
        entries = gather_project_entries(source, subcommand=subcommand, column_type=column_type, use_color=False)
        return {entry["display_id"].split()[0]: entry["board_status"] for entry in entries}

    drawn = {
        "BUGS": column("input", "bugs", input_dir=str(project / "bugs")),
        "REQUIREMENTS": column("input", "requirements", input_dir=str(project / "requirements")),
        "CODER": column("queue", "coder", backlog_file=str(backlog), tasks_dir=str(project / "tasks")),
    }

    assert drawn == {name: board[name] for name in drawn}
    assert list(drawn["BUGS"].values()).count("wont-do") == 2
    assert drawn["BUGS"]["BUG-0009"] == "carried"
    assert drawn["BUGS"]["BUG-0003"] == "needs-operator"
    assert drawn["CODER"]["20260115-006"] == "wont-do"
    assert len(drawn["REQUIREMENTS"]) == 3
