"""
report_command.py
=================
A kanban root for the report commands (``cost-report.sh``, ``agent-timing.sh``,
``metrics-report.sh``), the run of one of them, and what it left on disk.

    add_task(root)
    before = snapshot(root)
    result = run_report(tmp_path, root, TEAM / "scripts" / "cost-report.sh", "--project demo --rc v1.2.3")
    assert snapshot(root) == before
"""

from __future__ import annotations

import pathlib

from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.fixtures.tokens_json_shapes import flat_call, write_dispatch_shape
from tests.unit.shell_harness import BashResult, run_bash


def add_task(root: pathlib.Path, *, model: str = "claude-opus-5-5") -> None:
    """Give project ``demo`` one task of v1.2.3 that used a million input tokens and has no cost of its own."""
    task_dir = root / "projects" / "demo" / "tasks" / "CODER-20260517-001-a"
    write_dispatch_shape(task_dir / "artifacts" / "tokens.json", [flat_call(1_000_000, 0, 0, 0)], model=model)
    (task_dir / "README.md").write_text("# Task\n\n## Release Version\nv1.2.3\n", encoding="utf-8")


def snapshot(root: pathlib.Path) -> dict[pathlib.Path, bytes]:
    """Every file under *root* with its content, Python's own bytecode cache left out."""
    return {
        path.relative_to(root): path.read_bytes()
        for path in root.rglob("*")
        if path.is_file() and "__pycache__" not in path.parts
    }


def run_report(tmp_path: pathlib.Path, root: pathlib.Path, script: pathlib.Path, arguments: str) -> BashResult:
    """Run *script* for the kanban root *root* from a folder that is neither the root nor the source tree."""
    extra = {"PGAI_AGENT_KANBAN_ROOT_PATH": str(root), "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp")}
    env = build_scrubbed_env(home_dir=tmp_path, extra_env=extra)
    return run_bash(tmp_path, f"bash '{script}' {arguments}", base_env=env, cwd=tmp_path)
