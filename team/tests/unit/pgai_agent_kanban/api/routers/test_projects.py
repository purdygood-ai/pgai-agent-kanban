"""Tests of the project routes."""

from __future__ import annotations

import pathlib

import pytest

import pgai_agent_kanban.api.app  # noqa: F401 -- loaded once here, not inside the first test's time
from pgai_agent_kanban.ops.context import OpsContext
from pgai_agent_kanban.overwatch import inbox
from tests.fixtures.route_cli_parity import build_api_client


@pytest.mark.rule("INBOX-06")
def test_the_inbox_route_lists_as_open_the_entries_in_open(two_project_root: pathlib.Path) -> None:
    ctx = OpsContext(kanban_root=two_project_root)
    for question in ("First?", "Second?", "Third?"):
        inbox.write_entry(
            ctx, "project-a", source="rc:v1.2.3", question=question, meanwhile="Waited.", how_to_answer="Say yes."
        )
    inbox.answer_entry(ctx, "project-a", "INBOX-0001", "yes")  # answered, still in Open
    inbox.close_entry(ctx, "project-a", "INBOX-0002")

    response = build_api_client(two_project_root).get("/projects/project-a/inbox")

    assert response.status_code == 200
    body = response.json()
    assert [entry["entry_id"] for entry in body["open"]] == ["INBOX-0001", "INBOX-0003"]
    assert [entry["entry_id"] for entry in body["done"]] == ["INBOX-0002"]


@pytest.mark.rule("CFG-02")
def test_a_registered_name_the_name_rule_rejects_has_no_project_card(two_project_root: pathlib.Path) -> None:
    rejected = ("My_App", "bad.name")
    with (two_project_root / "projects.cfg").open("a", encoding="utf-8") as registry:
        for name in rejected:
            (two_project_root / "projects" / name).mkdir()
            registry.write(f"\n[project:{name}]\npriority = 3\nenabled = true\n")
    client = build_api_client(two_project_root)

    answers = {name: client.get(f"/projects/{name}").status_code for name in ("project-a", *rejected)}

    assert answers == {"project-a": 200, "My_App": 404, "bad.name": 404}


@pytest.mark.rule("CFG-02")
@pytest.mark.parametrize("line", ["stray", "workflow_type = release"], ids=["stray-line", "key-written-twice"])
def test_the_project_card_shows_the_settings_of_a_project_cfg_with_one_bad_line(
    line: str, two_project_root: pathlib.Path
) -> None:
    # As bash reads it: the stray line is skipped, and the first of two values of a key counts.
    settings = {"workflow_type": "document", "dev_tree_path": "/srv/tree", "git_repo_url": "https://git.example/a.git"}
    first, *others = (f"{key} = {value}" for key, value in settings.items())
    (two_project_root / "projects/project-a/project.cfg").write_text(
        "\n".join(["[project]", first, line, *others, ""]), encoding="utf-8"
    )

    response = build_api_client(two_project_root).get("/projects/project-a")

    assert response.status_code == 200
    card = response.json()
    assert [card[field] for field in ("workflow_type", "dev_tree_path", "git_repo")] == list(settings.values())
    assert [warning for warning in card["warnings"] if "project-a/project.cfg" in warning] != []
