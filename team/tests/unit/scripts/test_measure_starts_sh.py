"""Tests of team/scripts/measure-starts.sh: the command that counts what a batch or a pane starts."""

from __future__ import annotations

import pathlib

import pytest

from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import run_bash


@pytest.mark.rule("COMMON-10")
def test_without_its_tracer_it_says_so_in_one_line_and_runs_nothing(tmp_path, recording_shims):
    tools = tmp_path / "tools"
    tools.mkdir()
    for tool in pathlib.Path("/usr/bin").iterdir():
        if tool.name != "strace":
            (tools / tool.name).symlink_to(tool)
    root = tmp_path / "kanban"
    (root / "projects/demo").mkdir(parents=True)
    batch = recording_shims.add("claude.sh", at=tmp_path / "scripts/wake/claude.sh")
    env = build_scrubbed_env(
        home_dir=tmp_path,
        extra_env={"PATH": str(tools), "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp")},
    )

    result = run_bash(
        tmp_path,
        f"bash scripts/measure-starts.sh --kanban-root '{root}' --scripts-dir '{tmp_path}/scripts' --batch coder demo",
        base_env=env,
    )

    assert (result.returncode, result.stdout) == (3, "")
    assert len(result.stderr.splitlines()) == 1
    assert "strace" in result.stderr
    assert batch.calls == []
