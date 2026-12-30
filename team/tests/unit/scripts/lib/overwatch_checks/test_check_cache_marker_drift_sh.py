"""Tests of team/scripts/lib/overwatch-checks/check-cache-marker-drift.sh: which backlog marker it resets."""

from __future__ import annotations

import pytest

from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.fixtures.two_project import add_registered_project
from tests.unit.shell_harness import run_bash

_PROJECT = "demo"


@pytest.mark.rule("OVW-16")
def test_open_items_marked_processed_in_the_projects_queue_files_are_pending_again(tmp_path, two_project_root):
    project = add_registered_project(two_project_root, _PROJECT)
    queues = {}
    for kind, folder in (("BUG", "bugs"), ("PRIORITY", "priority")):
        (project / folder).mkdir()
        for number, state in ((1, "open"), (2, "done")):
            item = project / folder / f"{kind}-000{number}-example.md"
            item.write_text(f"# {kind}-000{number}: example\n\n## Status\n{state}\n", encoding="utf-8")
        queue = project / "tasks/queues" / f"{kind.lower()}_backlog.md"
        header = queue.read_text(encoding="utf-8")
        entries = "- [{}] {kind}-0001-example\n- [x] {kind}-0002-example\n"
        queue.write_text(header + entries.format("x", kind=kind), encoding="utf-8")
        queues[queue] = header + entries.format(" ", kind=kind)
    env = build_scrubbed_env(
        home_dir=tmp_path,
        extra_env={
            "KANBAN_ROOT": str(two_project_root),
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(two_project_root),
            "OVERWATCH_PROJECT": _PROJECT,
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp"),
        },
    )

    result = run_bash(tmp_path, "bash scripts/lib/overwatch-checks/check-cache-marker-drift.sh", base_env=env)

    assert result.returncode == 0, result.stderr
    assert {queue: queue.read_text(encoding="utf-8") for queue in queues} == queues
