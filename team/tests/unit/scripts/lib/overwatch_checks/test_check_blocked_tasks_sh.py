"""Tests of team/scripts/lib/overwatch-checks/check-blocked-tasks.sh: it names the blocks triage cannot see."""

from __future__ import annotations

import pathlib

import pytest

from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.fixtures.two_project import add_registered_project
from tests.unit.shell_harness import run_bash

_PROJECT = "demo"
_WITHOUT_RECORD = "CODER-20260101-001-no-record"
_WITH_RECORD = "CODER-20260101-002-recorded"
_RECORD = """
## Block Record
reason_code: per_task_timeout
owner_role: CODER
attempts: 0
first_blocked_at: 2026-01-01T12:00:00+00:00
last_blocked_at: 2026-01-01T12:00:00+00:00
cooldown_until: none
evidence: none
resume: fresh
requeues: 0
requeue_reasons: none
"""


@pytest.fixture
def project(two_project_root) -> pathlib.Path:
    """A project with an open bug and two blocked tasks, one of them without a Block Record."""
    folder = add_registered_project(two_project_root, _PROJECT)
    (folder / "bugs").mkdir()
    (folder / "bugs/BUG-0001-example.md").write_text("# BUG-0001: example\n\n## Status\nopen\n", encoding="utf-8")
    for task, record in ((_WITHOUT_RECORD, ""), (_WITH_RECORD, _RECORD)):
        (folder / "tasks" / task).mkdir()
        (folder / "tasks" / task / "README.md").write_text(f"# Task: {task}\n\n## Role\nCODER\n", encoding="utf-8")
        (folder / "tasks" / task / "status.md").write_text(
            f"# Status\n\n## State\nBLOCKED\n\n## Needs Human\nyes\n{record}", encoding="utf-8"
        )
        with (folder / "tasks/queues/coder_backlog.md").open("a", encoding="utf-8") as queue:
            queue.write(f"- [B] {task}\n")
    return folder


def _files(root: pathlib.Path) -> dict[str, bytes]:
    return {str(path.relative_to(root)): path.read_bytes() for path in root.rglob("*") if path.is_file()}


@pytest.mark.rule("OVW-16")
def test_a_blocked_task_without_a_record_is_named_and_no_file_is_written(tmp_path, project):
    root = project.parents[1]
    env = build_scrubbed_env(
        home_dir=tmp_path,
        extra_env={
            "KANBAN_ROOT": str(root),
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(root),
            "OVERWATCH_PROJECT": _PROJECT,
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp"),
        },
    )
    before = _files(root)

    result = run_bash(tmp_path, "bash scripts/lib/overwatch-checks/check-blocked-tasks.sh", base_env=env)

    assert result.returncode == 0, result.stderr
    assert _WITHOUT_RECORD in result.stderr
    assert _WITH_RECORD not in result.stderr
    assert _files(root) == before
