"""
dev_tree_sandbox.py -- a throwaway kanban root and project dev tree for the wake's dev-tree stages.

``make(tmp_path)`` builds:

* a kanban root under *tmp_path* with ``projects.cfg`` naming project
  ``demo``, its folder and project.cfg, and one CODER task folder (README with a
  ``## Source Branch``, a plain status.md);
* a scratch git repository as the project's dev tree, holding ``ai_main``
  (checked out), the RC branch and the task's feature branch, all at one
  commit that tracks ``base.txt``;
* the framework temp root inside the kanban root, with the worktree base
  pinned under it.

``dispatch(sb, ...)`` runs one dispatch's dev-tree stages in real bash, the
real stage files sourced: ``wd_setup_task_worktree`` (park or leave alone,
then the task worktree), ``wd_pollution_pre_snapshot``, the caller's
*during* snippet (what happens while the agent runs), then
``wd_pollution_sweep``, the worktree teardown and ``wd_devtree_restore`` --
the order ``process_one_task`` runs them in. Only collaborators outside the
dev tree are stubbed (task-state writers, the workflow plugin). The stage's
sandbox guard (a kanban root under /tmp is never parked) is switched off,
since the dev tree here is the scratch repository. With ``signal=True`` the
wake's own exit handling is installed (``cleanup_on_exit`` on EXIT and
SIGTERM, as ``wake_bootstrap.sh`` installs it) and the script stops itself
with SIGTERM where the agent would be running.

Nothing here touches the live install or the operator's dev tree.
"""

from __future__ import annotations

import dataclasses
import pathlib
import subprocess
import textwrap

from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env

_TEAM_DIR = pathlib.Path(__file__).resolve().parents[2]
LIB = _TEAM_DIR / "scripts" / "lib"
PROJECT = "demo"
TASK_ID = "CODER-20260101-001-example-task"
RESTING = "ai_main"
RC_BRANCH = "ai_rc/v9.9.9"
FEATURE_BRANCH = f"ai_feature/{TASK_ID}"


@dataclasses.dataclass
class DevTreeSandbox:
    """Paths of one sandbox."""

    root: pathlib.Path

    @property
    def repo(self) -> pathlib.Path:
        return self.root / "devtree"

    @property
    def temp(self) -> pathlib.Path:
        return self.root / "tmp"

    @property
    def pollution(self) -> pathlib.Path:
        return self.temp / "pollution"

    @property
    def task_dir(self) -> pathlib.Path:
        return self.root / "projects" / PROJECT / "tasks" / TASK_ID

    @property
    def inbox(self) -> pathlib.Path:
        return self.root / "projects" / PROJECT / "operator-inbox.md"

    @property
    def log(self) -> pathlib.Path:
        return self.root / "wake.log"


def git(repo: pathlib.Path, *args: str) -> str:
    """Run git in *repo*; return its stripped stdout."""
    result = subprocess.run(
        ["git", "-C", str(repo), "-c", "user.email=fixture@example.invalid", "-c", "user.name=fixture", *args],
        check=True,
        capture_output=True,
        text=True,
        timeout=60,
    )
    return result.stdout.strip()


def head(repo: pathlib.Path) -> str:
    """The checked-out branch, or ``""`` on a detached HEAD."""
    return subprocess.run(
        ["git", "-C", str(repo), "symbolic-ref", "-q", "--short", "HEAD"], capture_output=True, text=True, timeout=30
    ).stdout.strip()


def make(tmp_path: pathlib.Path) -> DevTreeSandbox:
    """Build the sandbox (see the module docstring)."""
    sb = DevTreeSandbox(tmp_path / "kanban")
    for d in (sb.repo, sb.temp / "worktrees", sb.task_dir / "logs", sb.root / "home", sb.root / "logs"):
        d.mkdir(parents=True)
    (sb.root / "projects.cfg").write_text(f"[project:{PROJECT}]\npriority = 1\n", encoding="utf-8")
    (sb.root / "projects" / PROJECT / "project.cfg").write_text(
        f"[project]\nproject_name = {PROJECT}\n", encoding="utf-8"
    )
    (sb.root / "projects" / PROJECT / "release-state.md").write_text(
        "# Release State\n\n## Active RC\nnone\n\n## RC Opened At\nnone\n\n## RC Opened By Task\nnone\n",
        encoding="utf-8",
    )
    git(sb.repo, "init", "-q", "-b", RESTING)
    (sb.repo / "base.txt").write_text("base\n", encoding="utf-8")
    git(sb.repo, "add", "base.txt")
    git(sb.repo, "commit", "-q", "-m", "base")
    git(sb.repo, "branch", RC_BRANCH)
    git(sb.repo, "branch", FEATURE_BRANCH, RC_BRANCH)
    (sb.task_dir / "status.md").write_text(
        f"# Status\n\n## Task\n{TASK_ID}\n\n## State\nBACKLOG\n\n## Needs Human\nno\n", encoding="utf-8"
    )
    (sb.task_dir / "README.md").write_text(
        f"# Task\n\n## Task ID\n{TASK_ID}\n\n## Role\nCODER\n\n## Workflow Type\nrelease\n\n"
        f"## Source Branch\n{RC_BRANCH}\n",
        encoding="utf-8",
    )
    return sb


def env(sb: DevTreeSandbox) -> dict:
    """The subprocess environment: every live-install name pointed into the sandbox."""
    return build_scrubbed_env(
        home_dir=sb.root / "home",
        extra_env={
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(sb.temp),
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(sb.root),
            "KANBAN_ROOT": str(sb.root),
            "PGAI_WORKTREE_BASE": str(sb.temp / "worktrees"),
        },
    )


_SIGNAL_SETUP = """\
source '{lib}/script_common.sh'
source '{lib}/exit_trap.sh'
exit_trap_add cleanup_on_exit
trap 'cleanup_on_exit TERM' SIGTERM
_prior_pre_hook() {{ echo "PRIOR_PRE_HOOK_RAN exit=$1"; }}
CLEANUP_ON_EXIT_PRE_HOOK=_prior_pre_hook
"""


def dispatch(
    sb: DevTreeSandbox, *, during: str = "", signal: bool = False, subagent: str = "coder"
) -> subprocess.CompletedProcess:
    """Run one dispatch's dev-tree stages (see the module docstring); the wake log is in ``sb.log``."""
    script = textwrap.dedent(f"""\
        set -uo pipefail
        cd '{_TEAM_DIR}'
        export LOG_FILE='{sb.log}'
        log() {{ echo "[test] wake: $*" >> "$LOG_FILE"; }}
        source '{LIB}/temp.sh'
        source '{LIB}/worktree.sh'
        source '{LIB}/pp_run_ops.sh'
        source '{LIB}/block_record.sh'
        source '{LIB}/wake_driver_task_setup.sh'
        source '{LIB}/wake_driver_worktree.sh'
        """)
    if signal:
        script += _SIGNAL_SETUP.format(lib=LIB)
    script += textwrap.dedent(f"""\
        wd_devtree_root_is_sandbox() {{ return 1; }}
        task_id='{TASK_ID}'; task_readme='{sb.task_dir}/README.md'; task_status='{sb.task_dir}/status.md'
        TEAM_ROOT='{sb.root}'; LAST_TASK_FINAL_STATE=""
        SUBAGENT={subagent}; role={subagent.upper()}; _CURRENT_PROJECT={PROJECT}
        PP_dev_tree_path='{sb.repo}'; _sweep_canonical_tree='{sb.repo}'
        _task_feature_branch=""; _task_worktree_path=""; _task_workflow_type=""
        _task_source_branch=""; _canonical_dev_tree_path='{sb.repo}'; _park_resting_branch=""; role_reminder=""
        _pollution_pre_snapshot=""; _pollution_snapshot_ok=false
        pp_prefix_branch() {{ echo "ai_$2"; }}
        _update_readme_feature_branch() {{ :; }}
        wf_load_plugin() {{ return 0; }}
        wf_git_mode() {{ echo branch; }}
        set_state() {{ echo "UNEXPECTED set_state $*" >&2; }}
        set_block() {{ :; }}; normalize_status_file() {{ :; }}; mark_backlog() {{ :; }}
        _wd_append_summary_finding() {{ :; }}
        wd_setup_task_worktree
        echo "SETUP_FINAL=[$LAST_TASK_FINAL_STATE] WORKTREE=[$_task_worktree_path]"
        wd_pollution_pre_snapshot
        echo "SNAPSHOT_OK=[$_pollution_snapshot_ok]"
        """)
    script += textwrap.dedent(during) + "\n"
    if signal:
        script += "kill -TERM $$\n"
    script += textwrap.dedent("""\
        wd_pollution_sweep
        [[ -z "$_task_worktree_path" ]] || teardown_task_worktree "$task_id" "$_canonical_dev_tree_path"
        wd_devtree_restore "post-teardown"
        echo "DISPATCH_DONE"
        """)
    return subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=120, env=env(sb))


def wake_log(sb: DevTreeSandbox) -> str:
    """The wake log lines the dispatch wrote."""
    return sb.log.read_text(encoding="utf-8") if sb.log.exists() else ""
