"""
wake_task.py
============
One queued task, the stub provider CLI that works it, and the wake that
dispatches it, for a test of what surrounds one provider call. The wake's
libraries are the real ones; the CLI is ``claude_provider_stub.py``'s or
``codex_provider_stub.py``'s.

    def test_the_agent_ends_the_task(two_project_root, tmp_path):
        task = WakeTask(two_project_root, tmp_path)
        task.call_provider("Do the task.\\n")
        assert (call_count(task.control), task.section("State")) == (1, "DONE")

``run`` takes any script; the bash functions there are ``in_task <command>``
(run a stage with the locals of ``process_one_task``), ``call_provider`` (one
provider call) and ``whole_task`` (preparation to finalize, under the repo
lock). ``JUMP_AT=<file>`` moves the watchdog's clock an hour ahead once that
file exists.
"""

from __future__ import annotations

import json
import pathlib

from tests.fixtures.claude_provider_stub import install_claude_provider_stub
from tests.fixtures.codex_provider_stub import install_codex_provider_stub
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import BashResult, run_bash

# A wake's libraries, a fast poll, and stand-ins for the bookkeeping around a
# dispatch that no test here is about (each of them starts processes).
_LOAD = """\
SLEEP=0 ACTIVE_PROVIDER="$PROVIDER" TEAM_ROOT="$PGAI_AGENT_KANBAN_ROOT_PATH" SCRIPT_DIR="$PWD/scripts/wake"
source scripts/lib/script_common.sh
for lib in active_provider "provider_$PROVIDER" wake_common worktree wake_bracket wake_driver; do
  source "scripts/lib/$lib.sh"
done
set -E
LOG_FILE="$WORK/batch.log"
: > "$LOG_FILE"
sleep() { command sleep 0.05; }
wd_setup_task_worktree() { :; }
wd_codegraph_paragraph() { :; }
wake_bracket_pre_dispatch() { :; }
wake_bracket_post_session() { :; }
metrics_rollup_refresh_for_task() { :; }
# The watchdog's clock: it jumps an hour ahead once the file $JUMP_AT names has been there.
_wd_epoch_now() {
  [[ ! -e "${JUMP_AT:-}" ]] || : > "$WORK/jumped"
  if [[ -e "$WORK/jumped" ]]; then echo "$(( EPOCHSECONDS + 3600 ))"; else echo "$EPOCHSECONDS"; fi
}
_CURRENT_PROJECT=project-a TASKS_ROOT="$(pp_tasks_dir project-a)" BACKLOG="$(pp_queue_path project-a "$AGENT")"
QUEUE_DIR="$TASKS_ROOT/queues"
export PGAI_PROJECT_ROOT="$(pp_project_root project-a)"

# The locals process_one_task holds for its stages, for a test that runs one stage alone.
in_task() {
  local task_id="$TASK" task_dir="$TASKS_ROOT/$TASK" role="${AGENT^^}" SUBAGENT="$AGENT" prompt=""
  local task_readme="$task_dir/README.md" task_status="$task_dir/status.md"
  local task_log_dir="$task_dir/logs" task_artifact_dir="$task_dir/artifacts"
  local selected_model="" model_source="CLI default" selected_effort="" effort_source=""
  local _task_worktree_path="" _task_feature_branch="" _canonical_dev_tree_path="" _park_resting_branch=""
  local _sweep_canonical_tree="" _debug_gate=false role_reminder="" project_readme_line=""
  local task_start_ts agent_exit _task_killed _litter_snapshot_file _pollution_pre_snapshot _pollution_snapshot_ok
  local _provider_pgid _provider_deadline_epoch _provider_group_sigkilled _provider_timeout_seconds
  "$@"
}
# One provider call with the bytes of $WORK/body as its prompt.
call_provider() {
  prompt="$(cat "$WORK/body"; printf .)"
  prompt="${prompt%.}"
  _wd_run_provider_and_capture_tokens
}
# The task at the head of the queue, from preparation to finalize, under the project's repo lock.
whole_task() {
  local _project_lock_file _project_lock_fd _project_lock_lost=false _chain_blocked_a_task=false
  _project_lock_file="$(pp_repo_lock_path project-a)"
  pgai_lock_acquire "$_project_lock_file" "$AGENT" "$$" wake-chain:project-a "$TASK" _project_lock_fd
  process_one_task
  pgai_lock_release "$_project_lock_file" "$_project_lock_fd"
}
"""


class WakeTask:
    """One queued task of ``project-a``, the stub CLI that works it, and the wake that dispatches it."""

    def __init__(
        self,
        root: pathlib.Path,
        work: pathlib.Path,
        *,
        role: str = "writer",
        provider: str = "claude",
        readme: str = "",
    ) -> None:
        self.root, self.work, self.role, self.provider = root, work, role, provider
        self.project = root / "projects/project-a"
        self.task_id = f"{role.upper()}-20260115-001-task"
        self.dir = self.project / "tasks" / self.task_id
        self.status = self.dir / "status.md"
        self.control = work / "control"
        (self.dir / "logs").mkdir(parents=True)
        (self.dir / "artifacts").mkdir()
        (self.dir / "README.md").write_text(
            f"# {self.task_id}\n\n## Role\n{role.upper()}\n\n## Prerequisites\n- none\n{readme}",
            encoding="utf-8",
        )
        self.status.write_text(
            f"# Status\n\n## Task\n{self.task_id}\n\n## State\nBACKLOG\n\n## Summary\nnone\n\n"
            "## Blockers\nnone\n\n## Needs Human\nno\n",
            encoding="utf-8",
        )
        (self.project / f"tasks/queues/{role}_backlog.md").write_text(f"- [ ] {self.task_id}\n", encoding="utf-8")
        # A document project has no dev tree, so its dispatch needs no git repository.
        self.set_project_cfg()
        self.set_kanban_cfg()
        install = install_claude_provider_stub if provider == "claude" else install_codex_provider_stub
        install(work / "bin", self.control)

    def set_project_cfg(self, extra: str = "") -> None:
        (self.project / "project.cfg").write_text(
            f"[project]\nproject_name = project-a\nworkflow_type = document\n{extra}",
            encoding="utf-8",
        )

    def set_kanban_cfg(self, extra: str = "") -> None:
        (self.root / "kanban.cfg").write_text(
            f"[wake]\nlock_wait_seconds = 0\nkill_grace_seconds = 1\n{extra}",
            encoding="utf-8",
        )

    def run(self, script: str, **variables: str) -> BashResult:
        """Load the wake, then run *script* with *variables* exported; a failing script fails the test."""
        env = build_scrubbed_env(
            home_dir=self.work / "home",
            extra_path_dirs=[self.work / "bin"],
            extra_env={
                "PGAI_AGENT_KANBAN_ROOT_PATH": str(self.root),
                "PGAI_AGENT_KANBAN_TEMP_DIR": str(self.work / "temp"),
                "WORK": str(self.work),
                "AGENT": self.role,
                "PROVIDER": self.provider,
                "TASK": self.task_id,
                **variables,
            },
        )
        result = run_bash(self.work, f"{_LOAD}\n{script}", base_env=env)
        assert result.returncode == 0, result.stderr
        return result

    def call_provider(self, body: str, **variables: str) -> BashResult:
        """Make one provider call with *body* as its prompt, the task WORKING as a dispatch leaves it."""
        (self.work / "body").write_text(body, encoding="utf-8")
        self.status.write_text(
            self.status.read_text(encoding="utf-8").replace("BACKLOG", "WORKING"),
            encoding="utf-8",
        )
        return self.run(
            'in_task call_provider; printf "%s" "$PROVIDER_AGENT_EXIT_CODE" > "$WORK/exit"',
            **variables,
        )

    @property
    def log(self) -> list[str]:
        """The lines of the wake's batch log."""
        return (self.work / "batch.log").read_text(encoding="utf-8").splitlines()

    @property
    def tokens(self) -> dict:
        return json.loads((self.dir / "artifacts/tokens.json").read_text(encoding="utf-8"))

    def section(self, heading: str) -> str:
        """The body of *heading* in the task's status.md, or "" when there is none."""
        _, found, rest = self.status.read_text(encoding="utf-8").partition(f"## {heading}\n")
        return rest.partition("\n## ")[0].strip() if found else ""

    @property
    def queue_line(self) -> str:
        return (self.project / f"tasks/queues/{self.role}_backlog.md").read_text(encoding="utf-8").strip()
