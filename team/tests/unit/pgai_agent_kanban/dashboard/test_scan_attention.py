"""Tests of the attention pane's scanners."""

from __future__ import annotations

import pathlib

import pytest

from pgai_agent_kanban.dashboard import scan_attention
from pgai_agent_kanban.ops.context import OpsContext
from pgai_agent_kanban.overwatch import inbox


@pytest.mark.rule("INBOX-06")
def test_the_inbox_block_counts_and_lists_the_entries_in_open(
    two_project_root: pathlib.Path, capsys: pytest.CaptureFixture[str]
) -> None:
    ctx = OpsContext(kanban_root=two_project_root)
    for question in ("First?", "Second?", "Third?"):
        inbox.write_entry(
            ctx, "project-a", source="rc:v1.2.3", question=question, meanwhile="Waited.", how_to_answer="Say yes."
        )
    inbox.answer_entry(ctx, "project-a", "INBOX-0001", "yes")  # answered, still in Open
    inbox.close_entry(ctx, "project-a", "INBOX-0002")

    scan_attention.scan_inbox_section(str(two_project_root), use_color=False)

    lines = [line.strip() for line in capsys.readouterr().out.splitlines()]
    assert "project-a: 2 open" in lines
    assert sorted(line.split()[0] for line in lines if line.startswith("INBOX-")) == ["INBOX-0001", "INBOX-0003"]
    assert not any(line.startswith("project-b:") for line in lines)
