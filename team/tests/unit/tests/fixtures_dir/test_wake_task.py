"""Tests of tests/fixtures/wake_task.py."""

from __future__ import annotations

import pytest

from tests.fixtures.claude_provider_stub import call_count, call_prompt
from tests.fixtures.wake_task import WakeTask

pytestmark = pytest.mark.rule("TEST-29")


@pytest.mark.parametrize("provider", ["claude", "codex"])
def test_one_provider_call_reaches_the_stub_of_the_provider_named(two_project_root, tmp_path, provider):
    task = WakeTask(two_project_root, tmp_path, provider=provider)
    body = f"Read the status at {task.status} to see what earlier sessions left.\n"

    task.call_provider(body)

    assert call_count(task.control) == 1
    assert body.strip() in call_prompt(task.control, 1)
    assert (tmp_path / "exit").read_text(encoding="utf-8") == "0"
    assert task.tokens["provider"] == provider


def test_a_whole_dispatch_takes_the_task_from_its_queue_to_its_end(two_project_root, tmp_path):
    task = WakeTask(two_project_root, tmp_path, role="coder")
    assert (task.section("State"), task.queue_line) == ("BACKLOG", f"- [ ] {task.task_id}")

    task.run("whole_task")

    assert (task.section("State"), task.queue_line) == ("DONE", f"- [x] {task.task_id}")
    assert task.log
