"""
dispatch_root.py
================
Queued tasks in a kanban root, and the wake of one role with its real
libraries loaded, for a test that runs a stage of one task's dispatch.

    def test_a_missing_role_blocks_the_task(two_project_root, tmp_path, recording_shims):
        recording_shims.add("claude", stdout="{}\\n")
        dispatch = Dispatch(two_project_root, tmp_path, recording_shims)
        status = dispatch.add_task("CODER-20260115-001-add-login", readme={"Role": ""})
        dispatch.run("process_one_task")
        assert section(status, "State") == "BLOCKED"

The root is one of ``two_project_root``; the tasks are project-a's unless a
call names another project. The provider's CLI is a shim the test adds.
``git_lane.py`` is the same for a project with a dev tree.
"""

from __future__ import annotations

import pathlib
import re

from tests.fixtures.recording_shims import RecordingShims
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import BashResult, run_bash

_PROJECT = "project-a"

# A wake's libraries.
_WAKE = """\
AGENT="$WAKE_AGENT" ACTIVE_PROVIDER=claude SLEEP=0
TEAM_ROOT="$PGAI_AGENT_KANBAN_ROOT_PATH" SCRIPT_DIR="$PWD/scripts/wake"
for lib in active_provider provider_claude wake_common worktree wake_bracket wake_driver; do
  source "scripts/lib/$lib.sh"
done
"""
# What run_project_chain sets before a task: the project's config and queue.
_ENTER = """\
enter_project() {
  _CURRENT_PROJECT="$1"
  pp_load_config "$1"
  TASKS_ROOT="$(pp_tasks_dir "$1")"
  QUEUE_DIR="$TASKS_ROOT/queues"
  BACKLOG="$(pp_queue_path "$1" "$AGENT")"
}
enter_project project-a
"""


class Dispatch:
    """The kanban root one test's tasks live in, and the wake that dispatches them."""

    def __init__(self, root: pathlib.Path, work: pathlib.Path, shims: RecordingShims) -> None:
        self.root = root
        self.work = work
        self.shims = shims
        self.configure(_PROJECT, workflow_type="document")

    def configure(self, project: str, **values: object) -> None:
        """Write *project*'s ``project.cfg`` with *values* as its ``[project]`` keys."""
        lines = "".join(f"{key} = {value}\n" for key, value in {"project_name": project, **values}.items())
        (self.root / "projects" / project / "project.cfg").write_text(f"[project]\n{lines}", encoding="utf-8")

    def task_dir(self, task_id: str, project: str = _PROJECT) -> pathlib.Path:
        return self.root / "projects" / project / "tasks" / task_id

    def add_task(
        self,
        task_id: str,
        *,
        project: str = _PROJECT,
        readme: dict[str, str] | None = None,
        state: str | None = "BACKLOG",
        marker: str = " ",
        status: dict[str, str] | None = None,
    ) -> pathlib.Path:
        """Queue *task_id* for the agent its ID names; its status.md.

        *readme* and *status* are extra ``## <heading>`` sections of the two
        files; a *state* of ``None`` leaves the ``## State`` heading out.
        """
        role = task_id.split("-", 1)[0]
        folder = self.task_dir(task_id, project)
        folder.mkdir()
        sections = {"Role": role, "Workflow Type": "document", "Prerequisites": "- none"} | (readme or {})
        (folder / "README.md").write_text(_document(task_id, sections), encoding="utf-8")
        fields = {"Task": task_id, "Role": role, "State": state, "Model": "none", "Summary": "none"}
        fields |= {"Blockers": "none", "Needs Human": "no"} | (status or {})
        path = folder / "status.md"
        path.write_text(
            _document("Status", {name: body for name, body in fields.items() if body is not None}), encoding="utf-8"
        )
        with self.queue(role, project).open("a", encoding="utf-8") as queue:
            queue.write(f"- [{marker}] {task_id}\n")
        return path

    def queue(self, role: str, project: str = _PROJECT) -> pathlib.Path:
        return self.root / "projects" / project / "tasks/queues" / f"{role.lower()}_backlog.md"

    def marker(self, task_id: str) -> str:
        """The queue marker of *task_id*."""
        text = self.queue(task_id.split("-", 1)[0]).read_text(encoding="utf-8")
        found = re.findall(rf"^- \[(.)\] {re.escape(task_id)}$", text, re.MULTILINE)
        assert len(found) == 1, text
        return found[0]

    def bash(self, script: str, *, agent: str = "coder", load: str = _WAKE, **env: str) -> BashResult:
        """Load the wake for *agent* (or what the bash *load* loads), then run *script* in it."""
        extra = {
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(self.root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(self.work / "temp"),
            "WAKE_AGENT": agent,
            "WORK": str(self.work),
        }
        base = build_scrubbed_env(home_dir=self.work, extra_path_dirs=[self.shims.bin_dir], extra_env=extra | env)
        return run_bash(self.work, f"{load}\n{_ENTER}\n{script}", base_env=base)

    def run(self, script: str, **options: str) -> BashResult:
        """As :meth:`bash`; a failing script fails the test."""
        result = self.bash(script, **options)
        assert result.returncode == 0, result.stderr
        return result


def _document(title: str, sections: dict[str, str]) -> str:
    return f"# {title}\n" + "".join(f"\n## {name}\n{body}\n" for name, body in sections.items())
