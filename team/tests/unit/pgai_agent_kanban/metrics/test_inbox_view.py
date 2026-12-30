"""Tests of the operator-inbox figures metrics-report.sh prints."""

from __future__ import annotations

import pathlib

import pytest

from pgai_agent_kanban.metrics import inbox_view
from pgai_agent_kanban.ops.context import OpsContext
from pgai_agent_kanban.overwatch import inbox


@pytest.mark.rule("INBOX-06")
def test_the_printed_count_is_each_projects_entries_in_open(two_project_root: pathlib.Path) -> None:
    ctx = OpsContext(kanban_root=two_project_root)
    for question in ("First?", "Second?", "Third?"):
        inbox.write_entry(
            ctx, "project-a", source="rc:v1.2.3", question=question, meanwhile="Waited.", how_to_answer="Say yes."
        )
    inbox.answer_entry(ctx, "project-a", "INBOX-0001", "yes")  # answered, still in Open
    inbox.close_entry(ctx, "project-a", "INBOX-0002")

    lines = inbox_view.count_lines(two_project_root, ["project-a", "project-b"])

    assert [line.strip() for line in lines] == ["project-a: 2 open", "project-b: 0 open"]
