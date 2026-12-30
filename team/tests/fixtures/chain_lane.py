"""
chain_lane.py
=============
The queues of a two-project root and the wake that works them: the real
``run_project_chain`` with stand-ins for the four stages of one task, so a
test sees which tasks are given to an agent without starting one.

    def test_a_halted_project_starts_nothing(two_project_root, tmp_path):
        lane = Lane(two_project_root, tmp_path)
        lane.add_task("WRITER-20260115-001-first")
        (lane.project("project-a") / "HALT").touch()
        lane.run("run_project_chain project-a")
        assert lane.dispatched == []

In the script of ``run``: ``agent_turn`` is what the agent does (redefine
it), ``advance_clock <seconds>`` moves the wake's clock, ``AGENT`` is the
role (writer unless the script sets it). ``PmLane`` is a PM whose tasks are
found by its discovery.
"""

from __future__ import annotations

import pathlib

from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import BashResult, run_bash

# A wake's libraries, the stand-in task stages, and a clock the test moves.
_CHAIN = """\
AGENT=writer SLEEP=0 TEAM_ROOT="$PGAI_AGENT_KANBAN_ROOT_PATH" SCRIPT_DIR="$PWD/scripts/wake"
for lib in active_provider provider_claude wake_common worktree wake_bracket wake_driver; do
  source "scripts/lib/$lib.sh"
done

CLOCK_FILE="$WORK/clock"
printf '%s' "$WAKE_START_EPOCH" > "$CLOCK_FILE"
clock_epoch_into() { printf -v "$1" '%s' "$(< "$CLOCK_FILE")"; }
_wd_epoch_now() { cat "$CLOCK_FILE"; }
advance_clock() { printf '%s' "$(( $(< "$CLOCK_FILE") + $1 ))" > "$CLOCK_FILE"; }
sleep() { :; }

provider_model_preflight() { return 0; }
agent_turn() { :; }
wd_prepare_task() { :; }
wd_setup_task_worktree() { :; }
wd_invoke_task() {
  printf '%s %s %s\\n' "$_CURRENT_PROJECT" "$AGENT" "$task_id" >> "$WORK/dispatched.log"
  agent_turn
  transition_task_state "$task_id" "$task_status" DONE
}
wd_finalize_task() { LAST_TASK_FINAL_STATE="$(get_state "$task_status")"; }
"""


class Lane:
    """The two-project root of one test, its queues, and the wake that works them."""

    def __init__(self, root: pathlib.Path, work: pathlib.Path) -> None:
        self.root = root
        self.work = work
        self.set_limits()
        for name in ("project-a", "project-b"):
            cfg = self.project(name) / "project.cfg"
            # A document project has no dev tree, so a chain on it needs no git repository.
            cfg.write_text(f"[project]\nproject_name = {name}\nworkflow_type = document\n", encoding="utf-8")

    def project(self, name: str) -> pathlib.Path:
        return self.root / "projects" / name

    def set_limits(self, **limits: int) -> None:
        """Write kanban.cfg's ``[wake]`` section: *limits* over roomy defaults."""
        keys = {"max_tasks_per_wake": 5, "lock_wait_seconds": 0} | limits
        body = "".join(f"{key} = {value}\n" for key, value in keys.items())
        (self.root / "kanban.cfg").write_text(f"[wake]\n{body}", encoding="utf-8")

    def add_task(
        self,
        task_id: str,
        *,
        project: str = "project-a",
        role: str = "writer",
        state: str = "BACKLOG",
        needs: str = "none",
    ) -> pathlib.Path:
        """Queue a task in *state* that has *needs* as its prerequisite; its status.md."""
        task = self.project(project) / "tasks" / task_id
        task.mkdir()
        (task / "README.md").write_text(
            f"# {task_id}\n\n## Role\n{role.upper()}\n\n## Prerequisites\n- {needs}\n", encoding="utf-8"
        )
        status = task / "status.md"
        status.write_text(
            f"# Status\n\n## Task\n{task_id}\n\n## State\n{state}\n\n## Summary\nnone\n\n"
            "## Blockers\nnone\n\n## Needs Human\nno\n",
            encoding="utf-8",
        )
        marker = {"BACKLOG": " ", "WAITING": "W", "WORKING": "A"}[state]
        with (self.project(project) / "tasks/queues" / f"{role}_backlog.md").open("a", encoding="utf-8") as queue:
            queue.write(f"- [{marker}] {task_id}\n")
        return status

    def run(self, script: str) -> BashResult:
        """Load the chain, then run *script*; a failing script fails the test."""
        env = build_scrubbed_env(
            home_dir=self.work,
            extra_env={
                "PGAI_AGENT_KANBAN_ROOT_PATH": str(self.root),
                "PGAI_AGENT_KANBAN_TEMP_DIR": str(self.work / "temp"),
                "WORK": str(self.work),
            },
        )
        result = run_bash(self.work, f"{_CHAIN}\n{script}", base_env=env)
        assert result.returncode == 0, result.stderr
        return result

    @property
    def dispatched(self) -> list[tuple[str, str, str]]:
        """Every task given to an agent, in order: (project, role, task ID)."""
        log = self.work / "dispatched.log"
        return [tuple(line.split()) for line in log.read_text(encoding="utf-8").splitlines()] if log.exists() else []

    def task_files(self) -> dict[str, bytes]:
        """The bytes of every queue file and every status.md."""
        files = [*self.root.glob("projects/*/tasks/queues/*.md"), *self.root.glob("projects/*/tasks/*/status.md")]
        return {str(path.relative_to(self.root)): path.read_bytes() for path in files}


class PmLane(Lane):
    """A PM whose queue is empty until its discovery runs."""

    @property
    def queue(self) -> pathlib.Path:
        return self.project("project-a") / "tasks/queues/pm_backlog.md"

    def run_discovering(self, *, meanwhile: str = ":") -> None:
        """Run one PM chain that finds the queued tasks through discovery, *meanwhile* happening as it does."""
        queue = self.queue
        found = queue.read_text(encoding="utf-8")
        (self.work / "found.md").write_text(found, encoding="utf-8")
        queue.write_text("# PM Backlog\n", encoding="utf-8")
        self.run(f"""
AGENT=pm
LOCK="$(pp_repo_lock_path project-a)"
PROJECT="$TEAM_ROOT/projects/project-a"
discovery_run_pipeline() {{
  cat "$WORK/found.md" > "$PROJECT/tasks/queues/pm_backlog.md"
  {meanwhile}
  DISCOVERY_LAST_STATUS=produced_work
}}
run_project_chain project-a
""")
