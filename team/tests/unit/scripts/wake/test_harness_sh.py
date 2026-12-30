"""Tests of ``scripts/wake/harness.sh``: the wake script that runs the real wake with a stand-in for the agent."""

from __future__ import annotations

import pytest

from pgai_agent_kanban.overwatch.block_record import REASON_CODES, load_block_record
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import run_bash

_TASK = "TESTER-20260115-001-check-login"


@pytest.mark.rule("BLOCK-02")
def test_a_task_with_no_readme_is_blocked_with_one_block_record(two_project_root, tmp_path, recording_shims):
    recording_shims.add("sleep")
    (two_project_root / "kanban.cfg").write_text("[providers]\nactive = harness\n", encoding="utf-8")
    tasks = two_project_root / "projects/project-a/tasks"
    status = tasks / _TASK / "status.md"
    status.parent.mkdir()
    status.write_text(f"# Status\n\n## Task\n{_TASK}\n\n## State\nBACKLOG\n\n## Summary\nnone\n", encoding="utf-8")
    (tasks / "queues/tester_backlog.md").write_text(f"- [ ] {_TASK}\n", encoding="utf-8")
    env = build_scrubbed_env(
        home_dir=tmp_path,
        extra_path_dirs=[recording_shims.bin_dir],
        extra_env={
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(two_project_root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp"),
        },
    )

    result = run_bash(tmp_path, "bash scripts/wake/harness.sh --agent=tester", base_env=env)

    assert result.returncode == 0, result.stderr
    text = status.read_text(encoding="utf-8")
    assert "## State\nBLOCKED\n" in text
    assert text.count("## Block Record") == 1
    record = load_block_record(status)
    assert record is not None
    assert record.reason_code in REASON_CODES
    assert (record.reason_code, record.owner_role) == ("missing_readme", "TESTER")
