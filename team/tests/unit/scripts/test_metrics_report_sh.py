"""Tests of metrics-report.sh: what the command itself adds to the modules it calls."""

from __future__ import annotations

import pathlib

import pytest

from pgai_agent_kanban.ops.context import OpsContext
from pgai_agent_kanban.overwatch import inbox
from tests.fixtures.report_command import add_task, run_report, snapshot
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import run_bash

TEAM = pathlib.Path(__file__).resolve().parents[3]


@pytest.mark.rule("INBOX-06")
def test_the_inbox_report_prints_the_open_count_of_every_registered_project(
    tmp_path: pathlib.Path, two_project_root: pathlib.Path
) -> None:
    inbox.write_entry(
        OpsContext(kanban_root=two_project_root),
        "project-b",
        source="rc:v1.2.3",
        question="Push it?",
        meanwhile="Waited.",
        how_to_answer="Say yes.",
    )
    env = build_scrubbed_env(
        home_dir=tmp_path,
        extra_env={
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(two_project_root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp"),
        },
    )

    result = run_bash(tmp_path, "bash scripts/metrics-report.sh --inbox", base_env=env)

    assert result.returncode == 0, result.stderr
    assert [line.strip() for line in result.stdout.splitlines()] == ["project-a: 0 open", "project-b: 1 open"]


@pytest.mark.rule("TOK-06")
def test_asking_for_a_release_nothing_names_exits_2_and_writes_nothing(tmp_path: pathlib.Path) -> None:
    root = tmp_path / "root"
    add_task(root)  # a task of v1.2.3
    before = snapshot(root)

    result = run_report(tmp_path, root, TEAM / "scripts" / "metrics-report.sh", "--project demo --rc v9.9.9")

    assert result.returncode == 2, result.stderr
    assert result.stdout == ""
    assert snapshot(root) == before
