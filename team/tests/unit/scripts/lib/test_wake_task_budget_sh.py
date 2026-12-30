"""Tests of scripts/lib/wake_task_budget.sh: how long one task may run, and what a stop at that limit leaves behind."""

from __future__ import annotations

import contextlib
import os
import pathlib
import shlex
import signal
import sys
from collections.abc import Iterator

import pytest

from tests.fixtures.deadline_wait import wait_until
from tests.fixtures.dispatch_root import Dispatch
from tests.fixtures.git_lane import GitLane
from tests.fixtures.recording_shims import RecordingShims
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.fixtures.status_sections import block_record, field, section
from tests.fixtures.throwaway_repo import ThrowawayRepo
from tests.unit.shell_harness import run_bash

TASK = "CODER-20260115-001-add-login"
SOURCE = "ai_rc/v0.2.0"
FEATURE = f"ai_feature/{TASK}"
WRITER_TASK = "WRITER-20260115-001-guide"


# -- the limit a dispatch is armed with ----------------------------------------------


def armed_seconds(tmp_path: pathlib.Path, *, project_spent: int = 0, batch_spent: int = 0, **ceilings: int) -> int:
    """The seconds the watchdog is armed with; a ceiling left out is not set in the wake at all."""
    names = {"task": "MAX_TASK_SECONDS", "project": "_eff_project", "batch": "MAX_RUNTIME_SECONDS"}
    env = {names[name]: str(value) for name, value in ceilings.items()}
    env |= {"_project_start_epoch": str(100_000 - project_spent), "WAKE_START_EPOCH": str(100_000 - batch_spent)}
    result = run_bash(
        tmp_path,
        "set -euo pipefail\nsource scripts/lib/wake_task_budget.sh\n_wd_epoch_now() { echo 100000; }\n"
        'wd_chain_task_timeout_budget\necho "$_task_timeout_budget_seconds"',
        base_env=build_scrubbed_env(home_dir=tmp_path, extra_env=env),
    )
    assert result.returncode == 0, result.stderr
    return int(result.stdout)


@pytest.mark.rule("DISP-05")
@pytest.mark.parametrize(
    ("ceilings", "smallest"),
    [
        pytest.param({"task": 100, "project": 500, "batch": 900}, 100, id="per-task limit"),
        pytest.param({"task": 600, "project": 500, "batch": 900}, 300, id="rest of the project budget"),
        pytest.param({"task": 600, "project": 900, "batch": 700}, 200, id="rest of the batch budget"),
        pytest.param({"task": 0, "project": 500, "batch": 900}, 300, id="zero turns the per-task limit off"),
        pytest.param({"task": 600, "project": 0, "batch": 900}, 400, id="zero turns the project budget off"),
        pytest.param({"task": 600, "project": 500, "batch": 0}, 300, id="zero turns the batch budget off"),
    ],
)
def test_the_watchdog_is_armed_with_the_smallest_bound_in_force(tmp_path, ceilings, smallest):
    assert armed_seconds(tmp_path, project_spent=200, batch_spent=500, **ceilings) == smallest


@pytest.mark.rule("DISP-05")
def test_a_ceiling_that_is_not_set_is_its_documented_default_and_not_unlimited(tmp_path):
    assert armed_seconds(tmp_path) == 5400
    assert armed_seconds(tmp_path, task=0) == 14400


@pytest.mark.rule("DISP-05")
def test_a_budget_spent_at_dispatch_still_arms_the_watchdog(tmp_path):
    # 0 seconds would mean no watchdog at all.
    assert 0 < armed_seconds(tmp_path, project_spent=510, task=600, project=500, batch=900) < 10


# -- stopping the provider ------------------------------------------------------------

# The provider's CLI: it starts a tool that answers SIGTERM by carrying on, then waits for ever itself.
_HANGING_PROVIDER = """\
exec 3<> "$WORK/never"
bash -c 'trap "echo \\$EPOCHREALTIME >> \\"$WORK/term\\"" TERM
echo $$ > "$WORK/tool.pid"; while :; do read -r _ <&3; done' &
echo $$ > "$WORK/cli.pid"
until [[ -s "$WORK/tool.pid" ]]; do read -r -t 0.05 _ <&3; done
{then}
while :; do read -r _ <&3; done
"""

# The clock passes the armed limit once the provider runs; the grace after that is real time.
# No run id is set, so only the stop of the process group can end the provider.
_FIRE_ONCE_RUNNING = """\
_wd_epoch_now() { local now; now="$(date +%s)"; [[ ! -e "$WORK/running" ]] || now=$(( now + 500 )); echo "$now"; }
agent_run_begin() { :; }
pgai_lock_reverify_or_narrate() { return 0; }
wd_finalize_task() { wd_drain_provider_process_group; }
export WAKE_SHELL=$$
_eff_task=3600 _eff_project=400 _project_start_epoch=$(( $(date +%s) - 100 ))
wd_chain_task_timeout_budget
process_one_task
echo "$EPOCHREALTIME"
"""


class Provider:
    """The hanging provider of one test: its two processes, and when the tool got a SIGTERM."""

    def __init__(self, dispatch: Dispatch) -> None:
        self.dispatch = dispatch
        self.work = dispatch.work
        os.mkfifo(self.work / "never")
        dispatch.add_task(WRITER_TASK)

    def install(self, then: str) -> None:
        """Put the CLI on PATH; it runs the bash *then* once its tool is up."""
        self.dispatch.shims.add("claude", body=_HANGING_PROVIDER.replace("{then}", then))

    def pids(self) -> list[int]:
        return [int(path.read_text(encoding="utf-8")) for path in sorted(self.work.glob("*.pid"))]

    def alive(self) -> list[int]:
        """The provider's processes that still run (a zombie does not)."""
        running = []
        for pid in self.pids():
            with contextlib.suppress(FileNotFoundError, ProcessLookupError):
                stat = pathlib.Path(f"/proc/{pid}/stat").read_text(encoding="utf-8")
                if stat.rpartition(")")[2].split()[0] != "Z":
                    running.append(pid)
        return running

    def term_times(self) -> list[float]:
        log = self.work / "term"
        return [float(line) for line in log.read_text(encoding="utf-8").splitlines()] if log.exists() else []


@pytest.fixture
def provider(
    two_project_root: pathlib.Path, tmp_path: pathlib.Path, recording_shims: RecordingShims
) -> Iterator[Provider]:
    held = Provider(Dispatch(two_project_root, tmp_path, recording_shims))
    yield held
    for pid in held.alive():
        with contextlib.suppress(ProcessLookupError):
            os.kill(pid, signal.SIGKILL)


@pytest.mark.rule("DISP-05")
def test_a_fired_watchdog_ends_the_whole_process_group_with_term_then_kill_after_the_grace(provider):
    provider.install('touch "$WORK/running"')

    result = provider.dispatch.run(_FIRE_ONCE_RUNNING, agent="writer", KILL_GRACE_SECONDS="2")

    assert len(provider.pids()) == 2
    assert provider.alive() == []
    # A grace of 2 whole seconds is more than 1 second of real time.
    assert float(result.stdout.splitlines()[-1]) - provider.term_times()[0] > 1


@pytest.mark.rule("DISP-05")
def test_a_wake_stopped_by_a_signal_takes_the_providers_process_group_with_it(provider):
    provider.install('kill -TERM "$WAKE_SHELL"')

    result = provider.dispatch.bash(_FIRE_ONCE_RUNNING, agent="writer", KILL_GRACE_SECONDS="1")

    assert result.returncode != 0
    assert len(provider.pids()) == 2
    wait_until(lambda: not provider.alive(), limit=3, what="the end of the provider's processes")
    assert provider.term_times(), "the tool was killed without a SIGTERM first"


# -- a stop at the batch or project budget --------------------------------------------

# The libraries a budget stop uses, without the rest of the wake.
_STOP_LIBS = """\
set -euo pipefail
AGENT="$WAKE_AGENT" KANBAN_ROOT="$PGAI_AGENT_KANBAN_ROOT_PATH" LOG_FILE="$WORK/batch.log"
log() { printf '%s\\n' "$*" >&2; }
for lib in project_paths pp_run_ops error_contract wake_task_state wake_task_transition wake_task_budget; do
  source "scripts/lib/$lib.sh"
done
"""

# One dispatch the watchdog stops 60 s in, below the per-task limit; prints the state the task is left in.
_STOP = f"""
task_status="$TASKS_ROOT/{TASK}/status.md"
running() {{ sed -i '/{TASK}/s/\\[.\\]/[A]/' "$BACKLOG"
  sed -i '/^## State$/{{n;s/.*/WORKING/}}' "$task_status"; }}
stop() {{
  running
  requeue_after_budget_stop {TASK} "$task_status" "$LOG_FILE" 60 "${{1:-5400}}" \\
    CODER "" {FEATURE} "$PP_dev_tree_path" >&2
  sed -n '/^## State$/{{n;p}}' "$task_status"
}}
commit_more() {{
  local tree="$PP_dev_tree_path" ref="refs/heads/{FEATURE}"
  git -C "$tree" update-ref "$ref" "$(git -C "$tree" commit-tree -p "$ref" -m more "$ref^{{tree}}")"
}}
"""


@pytest.fixture
def lane(
    two_project_root: pathlib.Path,
    tmp_path: pathlib.Path,
    recording_shims: RecordingShims,
    throwaway_repo: ThrowawayRepo,
) -> GitLane:
    """A git project with one task whose feature branch holds a commit of its own."""
    lane = GitLane(two_project_root, tmp_path, recording_shims, throwaway_repo, source=SOURCE)
    lane.repo.git("branch", FEATURE, SOURCE)
    lane.advance(FEATURE, "work.txt")
    return lane


@pytest.mark.rule("DISP-16")
@pytest.mark.parametrize("max_task", ["5400", "0"], ids=["below the per-task limit", "no per-task limit"])
def test_the_first_budget_stop_returns_the_task_to_backlog_and_counts_nothing(lane, max_task):
    lane.add_git_task(TASK)
    status = lane.task_dir(TASK) / "status.md"
    tip = lane.tip(FEATURE)

    lane.run(f"{_STOP}stop {max_task}", load=_STOP_LIBS)

    assert (section(status, "State"), lane.marker(TASK)) == ("BACKLOG", " ")
    assert section(status, "Needs Human") == "no"
    assert field(status, "Zero Progress", "count") in (None, "0")
    assert lane.tip(FEATURE) == tip


@pytest.mark.rule("DISP-16")
def test_the_fourth_stop_in_a_row_with_no_new_commit_blocks_the_task_at_a_cap_of_three(lane):
    lane.add_git_task(TASK)
    status = lane.task_dir(TASK) / "status.md"
    tip = lane.tip(FEATURE)

    result = lane.run(f"{_STOP}stop; stop; stop; stop", load=_STOP_LIBS, ZERO_PROGRESS_CAP="3")

    assert result.stdout.split() == ["BACKLOG", "BACKLOG", "BACKLOG", "BLOCKED"]
    assert (section(status, "Needs Human"), lane.marker(TASK)) == ("yes", "B")
    assert lane.tip(FEATURE) == tip


@pytest.mark.rule("DISP-16")
def test_a_budget_stop_after_a_new_commit_resets_the_count(lane):
    lane.add_git_task(TASK)

    result = lane.run(f"{_STOP}stop; stop; commit_more; stop; stop", load=_STOP_LIBS, ZERO_PROGRESS_CAP="2")

    # Counted on, the second stop at each commit would be the second cycle of two.
    assert result.stdout.split() == ["BACKLOG", "BACKLOG", "BACKLOG", "BACKLOG"]
    assert field(lane.task_dir(TASK) / "status.md", "Zero Progress", "count") == "1"


# -- what a requeue records for the next dispatch --------------------------------------


@pytest.mark.rule("DISP-04")
@pytest.mark.parametrize("blocked_before", [False, True], ids=["no block record", "block record"])
def test_a_budget_stop_marks_the_task_to_resume_on_its_branch(lane, blocked_before):
    lane.add_git_task(TASK, **({"Block_Record": block_record("fresh")} if blocked_before else {}))
    status = lane.task_dir(TASK) / "status.md"

    lane.run(f"{_STOP}stop", load=_STOP_LIBS)

    if blocked_before:
        assert section(status, "Block Record") == block_record("branch")
    else:
        assert section(status, "Resume Mode") == "branch"
        assert section(status, "Block Record") is None


@pytest.mark.rule("DISP-04")
@pytest.mark.parametrize(
    "requeue",
    [
        pytest.param(
            f'requeue_after_timeout_with_commits {TASK} "$task_status" "$LOG_FILE" 5400 CODER "ahead=1"',
            id="timeout with commits",
        ),
        pytest.param(
            f'zero_progress_advance_or_escalate {TASK} "$task_status" clean_exit_no_progress "no progress" test.key',
            id="zero-progress stop",
        ),
    ],
)
def test_a_task_requeued_after_its_agent_ended_is_dispatched_on_its_branch_with_its_commits(lane, requeue):
    lane.add_git_task(TASK)
    tip = lane.tip(FEATURE)

    [worktree] = lane.worktrees(
        f'{_STOP}running\n{requeue} >&2\n[[ "$(get_state "$task_status")" == BACKLOG ]]\nsetup_worktree {TASK}'
    )

    assert lane.head(worktree) == (FEATURE, tip)
    assert (worktree / "work.txt").exists()


# -- the record of the block repeated stops end in -------------------------------------


@pytest.mark.rule("BLOCK-02")
def test_the_stop_that_reaches_the_cap_leaves_one_block_record_naming_the_budget_stops(lane):
    # What three stops in a row at this commit have recorded; the next one is the fourth.
    lane.add_git_task(
        TASK,
        Budget_Stop=f"tip: {lane.tip(FEATURE)}\nstops: 3",
        Zero_Progress="reason_code: budget_stop_no_progress\ncount: 2\nlimit: 3\ndetail: none",
    )
    status = lane.task_dir(TASK) / "status.md"

    result = lane.run(f"{_STOP}stop", load=_STOP_LIBS, ZERO_PROGRESS_CAP="3")

    assert result.stdout.split() == ["BLOCKED"]
    assert status.read_text(encoding="utf-8").count("## Block Record") == 1
    assert field(status, "Block Record", "reason_code") == "zero_progress"
    assert field(status, "Block Record", "owner_role") == "CODER"
    assert "budget_stops=4" in field(status, "Block Record", "evidence").split("; ")


# -- what neither a missing branch nor a failing check may hide --------------------------


@pytest.mark.rule("DISP-16")
def test_repeated_stops_of_a_task_with_no_feature_branch_end_blocked_too(lane):
    lane.add_git_task(TASK)
    lane.repo.git("branch", "-D", FEATURE)

    result = lane.run(f"{_STOP}stop; stop", load=_STOP_LIBS, ZERO_PROGRESS_CAP="1")

    assert result.stdout.split() == ["BACKLOG", "BLOCKED"]
    assert section(lane.task_dir(TASK) / "status.md", "Needs Human") == "yes"


@pytest.mark.rule("DISP-04")
def test_a_requeue_whose_commits_cannot_be_counted_still_resumes_on_the_branch(lane):
    lane.add_git_task(TASK)
    tip = lane.tip(FEATURE)
    # Only the requeue's own count fails; the next dispatch can count again.
    lane.shims.add(
        "python3",
        body='[[ -z "${NO_COUNT:-}" || " $* " != *" unmerged_branch_commits "* ]] || exit 3\n'
        f'exec {shlex.quote(sys.executable)} "$@"',
    )

    [worktree] = lane.worktrees(
        f"{_STOP}running\n"
        f'NO_COUNT=1 zero_progress_advance_or_escalate {TASK} "$task_status" clean_exit_no_progress "none" t.key >&2\n'
        f"setup_worktree {TASK}"
    )

    assert section(lane.task_dir(TASK) / "status.md", "Resume Mode") == "branch"
    assert lane.head(worktree) == (FEATURE, tip)
