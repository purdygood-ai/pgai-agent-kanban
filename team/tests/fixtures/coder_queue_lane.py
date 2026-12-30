"""
coder_queue_lane.py
===================
One project's CODER queue, and bash run the way a wake's chain runs it: the
wake's own libraries loaded for that project, under the wake's strict mode.

    def test_the_open_task_is_served(two_project_root, tmp_path):
        lane = Lane(two_project_root, tmp_path)
        status = lane.add("CODER-20260115-001-first", " ", "# Status\\n\\n## State\\nBACKLOG\\n")
        assert lane.run("get_first_pending_task").stdout == "CODER-20260115-001-first\\n"

*root* is a kanban root that holds a project called ``project-a``, as the
``two_project_root`` fixture builds it. The project has no dev tree; a test
that needs one writes its project.cfg.
"""

from __future__ import annotations

import pathlib

from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import BashResult, run_bash

_PROJECT = "project-a"

# What a chain has loaded and set for its project before it reads the queue, under the wake's strict mode.
_CHAIN = """\
set -euo pipefail
AGENT=coder SLEEP=0 TEAM_ROOT="$PGAI_AGENT_KANBAN_ROOT_PATH" SCRIPT_DIR="$PWD/scripts/wake"
for lib in active_provider provider_claude wake_common worktree wake_bracket wake_driver; do
  source "scripts/lib/$lib.sh"
done
"""


class Lane:
    """The CODER queue and task folders of ``project-a``, one of the projects of *root*."""

    def __init__(self, root: pathlib.Path, tmp_path: pathlib.Path) -> None:
        self.root = root
        self.tmp_path = tmp_path
        self.tasks = root / "projects" / _PROJECT / "tasks"
        self.queue = self.tasks / "queues" / "coder_backlog.md"

    def queue_line(self, marker: str, text: str) -> int:
        """Append one queue line; its line number."""
        with self.queue.open("a", encoding="utf-8") as queue:
            queue.write(f"- [{marker}] {text}\n")
        return len(self.queue.read_text(encoding="utf-8").splitlines())

    def add(self, task_id: str, marker: str, status: str | bytes | None) -> pathlib.Path:
        """Queue a task whose status.md holds *status* (None: it has none); the status.md path."""
        folder = self.tasks / task_id
        folder.mkdir()
        (folder / "README.md").write_text(
            f"# {task_id}\n\n## Role\nCODER\n\n## Prerequisites\nnone\n", encoding="utf-8"
        )
        path = folder / "status.md"
        if status is not None:
            path.write_bytes(status if isinstance(status, bytes) else status.encode())
        self.queue_line(marker, f"{task_id} \u2014 a step")
        return path

    def run(self, script: str) -> BashResult:
        """Run *script* in the loaded chain."""
        env = build_scrubbed_env(
            home_dir=self.tmp_path,
            extra_env={
                "PGAI_AGENT_KANBAN_ROOT_PATH": str(self.root),
                "PGAI_AGENT_KANBAN_TEMP_DIR": str(self.tmp_path / "temp"),
                "PGAI_PROJECT_NAME": _PROJECT,
            },
        )
        return run_bash(self.tmp_path, _CHAIN + script, base_env=env)

    def marker(self, task_id: str) -> str:
        """The queue marker of the task."""
        lines = self.queue.read_text(encoding="utf-8").splitlines()
        return next(line[3] for line in lines if line.startswith("- [") and task_id in line)
