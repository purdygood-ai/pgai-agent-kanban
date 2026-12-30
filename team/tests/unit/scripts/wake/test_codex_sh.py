"""Tests of ``scripts/wake/codex.sh``: what a wake script does when it is, and is not, the active provider's."""

from __future__ import annotations

import pathlib
import resource
import shlex
import shutil

import pytest

from tests.fixtures.chain_lane import Lane
from tests.fixtures.recording_shims import RecordingShims
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import BashResult, run_bash

_TEAM = pathlib.Path(__file__).resolve().parents[4]
_TASKS = ("WRITER-20260115-001-first", "WRITER-20260115-002-second")

# The real driver with short tasks: the stages of a task and the housekeeping
# between tasks are stand-ins; the call of the provider's CLI is the provider
# library's own.
_SHORT_TASKS = """
source {driver}
for name in reconcile_stale_active reconcile_terminal_worktrees reconcile_terminal_liveness_records \\
    recheck_waiting_tasks recheck_blocked_tasks sweep_running_intake_census; do
  eval "$name() {{ :; }}"
done
wd_prepare_task() {{ :; }}
wd_setup_task_worktree() {{ :; }}
wd_invoke_task() {{
  transition_task_state "$task_id" "$task_status" WORKING
  provider_dispatch "$task_id" "" "the CLI default" "" "" "$task_id" "$LOG_FILE" writer "$LOG_FILE.answer"
  transition_task_state "$task_id" "$task_status" DONE
}}
wd_finalize_task() {{ LAST_TASK_FINAL_STATE="$(get_state "$task_status")"; }}
"""


class Wake(Lane):
    """The wake entry scripts themselves, fired on a root with two queued tasks."""

    def __init__(self, root: pathlib.Path, work: pathlib.Path, shims: RecordingShims) -> None:
        super().__init__(root, work)
        self.shims = shims
        self.cfg = root / "kanban.cfg"
        (root / "projects.cfg").write_text("[project:project-a]\npriority=1\nenabled=true\n", encoding="utf-8")
        for task in _TASKS:
            self.add_task(task)

    def activate(self, provider: str) -> None:
        with self.cfg.open("a", encoding="utf-8") as cfg:
            cfg.write(f"\n[providers]\nactive = {provider}\n")

    def fire(self, provider: str, *, team: pathlib.Path = _TEAM) -> BashResult:
        """Run *provider*'s wake script out of the tree *team*."""
        env = build_scrubbed_env(
            home_dir=self.work,
            extra_path_dirs=[self.shims.bin_dir],
            extra_env={
                "PGAI_AGENT_KANBAN_ROOT_PATH": str(self.root),
                "PGAI_AGENT_KANBAN_TEMP_DIR": str(self.work / "temp"),
                "PAUSE_BETWEEN_TASKS": "0",
            },
        )
        result = run_bash(self.work, f"bash {team}/scripts/wake/{provider}.sh --agent=writer", base_env=env)
        assert result.returncode == 0, result.stderr
        return result

    def everything(self) -> dict[str, bytes | None]:
        """Every path under the root, with the bytes of each file."""
        return {str(path): path.read_bytes() if path.is_file() else None for path in self.root.rglob("*")}

    def tree_with_short_tasks(self) -> pathlib.Path:
        """A tree of links to this one, but for the driver's task stages."""
        tree = self.work / "team"
        # scripts/wake is a folder of its own too: the entry scripts reach lib/ through "..". They are copies, as
        # an entry script started through a link finds the tree the link points into.
        for folder in ("scripts/lib", "scripts/wake", "scripts", "."):
            (tree / folder).mkdir(parents=True, exist_ok=True)
            for entry in (_TEAM / folder).iterdir():
                if (tree / folder / entry.name).exists():
                    continue
                if folder == "scripts/wake" and entry.is_file():
                    shutil.copy2(entry, tree / folder / entry.name)
                else:
                    (tree / folder / entry.name).symlink_to(entry)
        driver = tree / "scripts/lib/wake_driver.sh"
        driver.unlink()
        real = shlex.quote(str(_TEAM / "scripts/lib/wake_driver.sh"))
        driver.write_text(_SHORT_TASKS.format(driver=real), encoding="utf-8")
        return tree


@pytest.fixture
def wake(two_project_root: pathlib.Path, tmp_path: pathlib.Path, recording_shims: RecordingShims) -> Wake:
    return Wake(two_project_root, tmp_path, recording_shims)


@pytest.mark.rule("PROV-03")
@pytest.mark.parametrize(("inactive", "active"), [("codex", "claude"), ("claude", "codex")])
def test_the_inactive_providers_wake_ends_at_once_with_nothing_locked_or_read(
    wake: Wake, inactive: str, active: str
) -> None:
    wake.activate(active)
    # What a lock, a queue read, a provider call or a wait would start.
    for command in ("flock", "python3", "git", "sleep", "timeout", "claude", "codex"):
        wake.shims.add(command)
    before = wake.everything()
    used = resource.getrusage(resource.RUSAGE_CHILDREN)

    wake.fire(inactive)

    now = resource.getrusage(resource.RUSAGE_CHILDREN)
    assert wake.shims.calls == []
    assert wake.everything() == before
    # Processor time: nothing above waits, and a busy machine does not change it.
    assert (now.ru_utime + now.ru_stime) - (used.ru_utime + used.ru_stime) < 1.0


@pytest.mark.rule("PROV-03")
def test_a_switch_in_mid_batch_leaves_the_firing_with_the_provider_it_started_with(wake: Wake) -> None:
    wake.activate("codex")
    claude = wake.shims.add("claude")
    codex = wake.shims.add(
        "codex",
        body=f"""
if [[ "${{!#}}" == {_TASKS[0]} ]]; then sed -i 's/^active = codex$/active = claude/' {shlex.quote(str(wake.cfg))}; fi
echo '{{"type":"turn.completed","usage":{{}}}}'
""",
    )

    wake.fire("codex", team=wake.tree_with_short_tasks())

    assert "active = claude" in wake.cfg.read_text(encoding="utf-8")
    assert [call[-1] for call in codex.calls if call[-1] in _TASKS] == list(_TASKS)
    assert claude.calls == []
