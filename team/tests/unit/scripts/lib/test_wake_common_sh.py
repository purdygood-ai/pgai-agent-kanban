"""Tests of ``scripts/lib/wake_common.sh``: what becomes of a task whose agent did not finish it.

Every test loads the wake's real libraries through ``wake_common.sh``. Most call
the one stage that decides (``_STAGES``); a test about what the end of an
agent's turn clears runs the real chain (``_CHAIN``), where only the stages
before the finalize stage are stand-ins and the turn is the test's own bash.
"""

from __future__ import annotations

import json
import os
import pathlib
import re
import shutil
import time

import pytest

from pgai_agent_kanban.cleanup.skip_streak import record_skipped, streak_path
from pgai_agent_kanban.lib import provider_signatures
from tests.fixtures.repo_wake_lock import hold_lock
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import run_bash

TEAM = pathlib.Path(__file__).resolve().parents[4]
TASK = "TESTER-20260115-001-check-login"
OVERLOADED = "API Error: 529 Overloaded"
# A signature of each class that is never retried, on a provider line of its own.
REFUSED = "API Error: 401 authentication_error: invalid x-api-key"
UNPAID = "API Error: 400 Your credit balance is too low to access the API"

# The libraries as a wake entry script loads them, and the project a chain is on.
_STAGES = """\
set -euo pipefail
AGENT=tester SLEEP=0 TEAM_ROOT="$PGAI_AGENT_KANBAN_ROOT_PATH" SCRIPT_DIR="$PWD/scripts/wake"
for lib in active_provider provider_claude wake_common worktree wake_bracket wake_driver; do
  source "scripts/lib/$lib.sh"
done
TASKS_ROOT="$TEAM_ROOT/projects/project-a/tasks" QUEUE_DIR="$TASKS_ROOT/queues"
BACKLOG="$QUEUE_DIR/tester_backlog.md"
STATUS="$TASKS_ROOT/$TASK/status.md"
exits() { handle_working_after_exit "$TASK" "$STATUS" "$WORK/batch.log" 1; }
"""

_CHAIN = """\
sleep() { :; }
provider_model_preflight() { return 0; }
wd_prepare_task() { role=TESTER SUBAGENT=tester; }
wd_setup_task_worktree() { :; }
wd_invoke_task() {
  transition_task_state "$task_id" "$task_status" WORKING
  agent_turn
  agent_exit=0 _task_killed=false
}
"""

_MARKERS = {"BACKLOG": " ", "WORKING": "A", "BLOCKED": "B"}


class Lane:
    """One task in the tester queue of ``project-a``, and the wake stages run on it."""

    def __init__(self, root: pathlib.Path, work: pathlib.Path) -> None:
        self.root = root
        self.work = work
        project = root / "projects/project-a"
        # A document project has no dev tree, so nothing here needs a git repository.
        (project / "project.cfg").write_text(
            "[project]\nproject_name = project-a\nworkflow_type = document\n", encoding="utf-8"
        )
        self.queue = project / "tasks/queues/tester_backlog.md"
        self.status = project / "tasks" / TASK / "status.md"
        self.status.parent.mkdir()
        (project / "bugs").mkdir()
        (self.status.parent / "README.md").write_text(
            f"# {TASK}\n\n## Role\nTESTER\n\n## Prerequisites\n- none\n", encoding="utf-8"
        )
        self.limits()

    def limits(self, **keys: int) -> None:
        """Write kanban.cfg's ``[wake]`` section: one task a firing, and *keys*."""
        body = "".join(f"{key} = {value}\n" for key, value in {"max_tasks_per_wake": 1, **keys}.items())
        (self.root / "kanban.cfg").write_text(f"[wake]\n{body}", encoding="utf-8")

    def task(self, state: str, *, needs_human: str = "no", **records: str) -> None:
        """Put the task in *state*, with one more section per record (``Block_Record="..."``)."""
        extra = "".join(f"\n## {name.replace('_', ' ')}\n{body}\n" for name, body in records.items())
        self.status.write_text(
            f"# Status\n\n## Task\n{TASK}\n\n## State\n{state}\n\n## Summary\nnone\n\n## Blocked Reason\nnone\n\n"
            f"## Blockers\nnone\n\n## Needs Human\n{needs_human}\n{extra}",
            encoding="utf-8",
        )
        self.queue.write_text(f"- [{_MARKERS[state]}] {TASK}\n", encoding="utf-8")

    def log(self, *lines: str) -> None:
        """What the agent's turn left in the batch log."""
        (self.work / "batch.log").write_text("".join(f"{line}\n" for line in lines), encoding="utf-8")

    def dispatch_ledger(self) -> None:
        """Record batch.log as what the task's last dispatch printed, in the hour it ran."""
        span = {"batch_log": str(self.work / "batch.log"), "offset_start": 0, "offset_end": None}
        records = [
            {"recorded_at": "2026-01-15T08:00:00+00:00", "event": "dispatched", **span},
            {"recorded_at": "2026-01-15T09:00:00+00:00", "event": "returned", **span},
        ]
        ledger = self.status.parent / "logs/dispatch.jsonl"
        ledger.parent.mkdir(exist_ok=True)
        ledger.write_text("".join(json.dumps(record) + "\n" for record in records), encoding="utf-8")

    def run(self, script: str, *, tree: pathlib.Path = TEAM) -> str:
        """Run *script* from *tree*, the kanban's own files; what it printed."""
        env = build_scrubbed_env(
            home_dir=self.work,
            extra_env={
                "PGAI_AGENT_KANBAN_ROOT_PATH": str(self.root),
                "PGAI_AGENT_KANBAN_TEMP_DIR": str(self.work / "temp"),
                "WORK": str(self.work),
                "TASK": TASK,
            },
        )
        result = run_bash(self.work, script, base_env=env, cwd=tree)
        assert result.returncode == 0, result.stderr
        return result.stdout

    def stage(self, script: str, *, tree: pathlib.Path = TEAM) -> None:
        self.run(_STAGES + script, tree=tree)

    def sweep(self, *, tree: pathlib.Path = TEAM) -> None:
        """Run OVERWATCH's transient-error check on the project."""
        self.dispatch_ledger()
        self.run(
            'export KANBAN_ROOT="$PGAI_AGENT_KANBAN_ROOT_PATH" OVERWATCH_PROJECT=project-a\n'
            "bash scripts/lib/overwatch-checks/check-transient-api-error.sh",
            tree=tree,
        )

    def fire(self, agent_turn: str) -> None:
        """Run the project's chain, whose agent does *agent_turn*."""
        self.stage(f"{_CHAIN}agent_turn() {{ {agent_turn}; }}\nrun_project_chain project-a")

    def section(self, heading: str) -> str:
        """The body of one ``##`` section of status.md, empty when the file has none."""
        text = self.status.read_text(encoding="utf-8")
        found = re.search(rf"^## {heading}\n(.*?)(?=^## |\Z)", text, re.MULTILINE | re.DOTALL)
        return found.group(1).strip() if found else ""

    def field(self, heading: str, name: str) -> str:
        """The value of one ``name: value`` line of a record section."""
        found = re.search(rf"^{name}: (.*)$", self.section(heading), re.MULTILINE)
        return found.group(1) if found else ""

    @property
    def outcome(self) -> tuple[str, str, str]:
        """State, Needs Human, and the reason code of the Block Record."""
        return self.section("State"), self.section("Needs Human"), self.field("Block Record", "reason_code")


@pytest.fixture
def lane(two_project_root: pathlib.Path, tmp_path: pathlib.Path) -> Lane:
    return Lane(two_project_root, tmp_path)


def _block_record(code: str) -> str:
    """A Block Record as docs/overwatch.md shows it, old enough that no backoff window is open."""
    return (
        f"reason_code: {code}\nowner_role: TESTER\nattempts: 0\n"
        "first_blocked_at: 2026-01-15T09:00:00+00:00\nlast_blocked_at: 2026-01-15T09:00:00+00:00\n"
        "cooldown_until: none\nevidence: none\nresume: fresh\nrequeues: 0\nrequeue_reasons: none"
    )


def _retried(count: int) -> str:
    return (
        f"reason_code: transient_api_error\nretry_count: {count}\nretry_limit: 2\n"
        f"provider: claude\nlast_error: {OVERLOADED}"
    )


@pytest.mark.rule("BLOCK-05")
@pytest.mark.parametrize(
    "error",
    [OVERLOADED, "API Error: The provider's safeguards flagged this message and stopped the request."],
    ids=["overloaded", "safeguard stop"],
)
def test_a_transient_error_in_the_last_50_log_lines_blocks_the_task_for_a_retry(lane, error):
    lane.task("WORKING")
    lane.log(error, *["output"] * 49)

    lane.stage("exits")

    assert lane.outcome == ("BLOCKED", "no", "transient_api_error")
    assert lane.field("Transient Retry", "retry_count") == "1"


@pytest.mark.rule("BLOCK-05")
def test_a_transient_error_further_back_than_50_lines_starts_no_retry(lane):
    lane.task("WORKING")
    lane.log(OVERLOADED, *["output"] * 50)

    lane.stage("exits")

    assert lane.outcome == ("BACKLOG", "no", "")
    assert lane.section("Transient Retry") == ""


@pytest.mark.rule("BLOCK-05")
def test_a_transient_error_at_the_retry_cap_leaves_the_task_to_a_human(lane):
    lane.limits(transient_retry_cap=2)
    lane.task("WORKING", Transient_Retry=_retried(1), Block_Record=_block_record("transient_api_error"))
    lane.log(OVERLOADED)

    lane.stage("exits")

    assert lane.outcome == ("BLOCKED", "yes", "transient_api_error")


@pytest.mark.rule("BLOCK-05")
@pytest.mark.parametrize(("retries", "expected"), [(1, ("BACKLOG", "no")), (2, ("BLOCKED", "yes"))])
def test_the_overwatch_sweep_retries_up_to_the_same_cap(lane, retries, expected):
    lane.limits(transient_retry_cap=2)
    lane.task("BLOCKED", Transient_Retry=_retried(retries), Block_Record=_block_record("transient_api_error"))
    lane.log(OVERLOADED)

    lane.sweep()

    assert lane.outcome[:2] == expected


@pytest.mark.rule("BLOCK-05")
@pytest.mark.parametrize(
    ("blocked_for", "retries", "state"),
    [
        ("transient_api_error", 1, "BACKLOG"),
        ("zero_progress", 1, "BLOCKED"),
        ("transient_api_error", 2, "BLOCKED"),
    ],
    ids=["transient block", "old retry record, block for another reason", "retries used up"],
)
def test_the_retry_goes_out_only_for_a_block_that_is_transient_now(lane, blocked_for, retries, state):
    lane.limits(transient_retry_cap=2)
    lane.task("BLOCKED", Transient_Retry=_retried(retries), Block_Record=_block_record(blocked_for))

    lane.stage("recheck_blocked_tasks")

    assert lane.section("State") == state


@pytest.mark.rule("BLOCK-05")
@pytest.mark.parametrize("end", ["DONE", "WONT-DO"])
def test_a_finished_task_keeps_no_retry_count(lane, end):
    lane.task("BACKLOG", Transient_Retry=_retried(1))

    lane.fire(f'transition_task_state "$task_id" "$task_status" {end}')

    assert lane.section("State") == end
    assert lane.field("Transient Retry", "retry_count") in ("", "0")


@pytest.mark.rule("BLOCK-06")
@pytest.mark.parametrize("line", [REFUSED, UNPAID], ids=["refusal", "billing"])
def test_a_refusal_or_billing_error_beside_a_transient_one_starts_no_retry(lane, line):
    lane.task("WORKING")
    lane.log(line, OVERLOADED)

    lane.stage("exits")

    assert lane.section("Transient Retry") == ""
    assert lane.field("Block Record", "reason_code") != "transient_api_error"


@pytest.mark.rule("BLOCK-06")
@pytest.mark.parametrize(
    "reply",
    [
        ["I fixed the reader in scripts/rate_limit.sh."],
        ["The page's section on HTTP 503 is out of date."],
        ["Every call went over the API rate", "limit of the test server."],
        ["429 passed, 2 failed in 31.40s"],
    ],
    ids=["file name", "status in prose", "split across a line", "number in the closing message"],
)
def test_the_agents_own_words_never_turn_its_block_into_a_retry(lane, reply):
    lane.task("BLOCKED", needs_human="yes", Block_Record=_block_record("agent_unclassified"))
    lane.log(*reply)
    before = lane.status.read_text(encoding="utf-8")

    lane.stage('reclassify_agent_unclassified_block "$TASK" "$STATUS" "$WORK/batch.log" 0 || true')

    assert lane.status.read_text(encoding="utf-8") == before


@pytest.mark.rule("BLOCK-06")
def test_refusal_words_in_the_agents_reply_do_not_hide_the_providers_transient_error(lane):
    lane.task("BLOCKED", needs_human="yes", Block_Record=_block_record("agent_unclassified"))
    lane.log(OVERLOADED, "The login page answers 403 Forbidden and its quota exceeded banner is wrong.")

    lane.stage('reclassify_agent_unclassified_block "$TASK" "$STATUS" "$WORK/batch.log" 0')

    assert lane.outcome == ("BLOCKED", "no", "transient_api_error")


@pytest.mark.rule("BLOCK-07")
def test_exits_without_progress_return_the_task_to_the_queue_until_the_cap(lane):
    lane.limits(zero_progress_cap=2)
    lane.task("WORKING")
    lane.log("I looked at the login page.")

    lane.stage('exits\ncp "$STATUS" "$WORK/first.md"\ntransition_task_state "$TASK" "$STATUS" WORKING\nexits')

    assert lane.outcome[:2] == ("BLOCKED", "yes")
    lane.status.write_bytes((lane.work / "first.md").read_bytes())
    assert lane.outcome == ("BACKLOG", "no", "")


@pytest.mark.rule("BLOCK-07")
def test_an_orphaned_task_returns_to_the_queue_until_the_cap(lane, process_holder):
    lane.limits(zero_progress_cap=2)
    lane.task("WORKING")
    orphan = f'task_liveness_record "$TASK" claude {process_holder.dead_pid()} dispatch\nreconcile_stale_active\n'

    lane.stage(f'{orphan}cp "$STATUS" "$WORK/first.md"\ntransition_task_state "$TASK" "$STATUS" WORKING\n{orphan}')

    assert lane.outcome[:2] == ("BLOCKED", "yes")
    lane.status.write_bytes((lane.work / "first.md").read_bytes())
    assert lane.outcome == ("BACKLOG", "no", "")


@pytest.mark.rule("BLOCK-07")
@pytest.mark.parametrize(
    ("turn", "count"),
    [
        (":", "2"),
        ('transition_task_state "$task_id" "$task_status" BACKLOG', "0"),
    ],
    ids=["no progress", "own state change"],
)
def test_a_state_change_of_the_tasks_own_starts_the_count_again(lane, turn, count):
    lane.task("BACKLOG", Zero_Progress="reason_code: clean_exit_no_progress\ncount: 1\nlimit: 3\ndetail: none")

    lane.fire(turn)

    assert lane.section("State") == "BACKLOG"
    assert lane.field("Zero Progress", "count") == count


@pytest.fixture(scope="module")
def tree_with_a_new_signature(tmp_path_factory: pytest.TempPathFactory) -> pathlib.Path:
    """A copy of the kanban's own files whose signature table has two more lines."""
    tree = tmp_path_factory.mktemp("tree")
    for folder in ("scripts", "pgai_agent_kanban", "config"):
        shutil.copytree(TEAM / folder, tree / folder)
    with (tree / "config/provider-error-signatures.txt").open("a", encoding="utf-8") as table:
        table.write("transient  tenant_moving     tenant is moving\nrefusal    tenant_suspended  tenant suspended\n")
    return tree


def _wake(lane: Lane, tree: pathlib.Path) -> str:
    lane.task("WORKING")
    lane.stage("exits", tree=tree)
    return lane.section("State")


def _sweep(lane: Lane, tree: pathlib.Path) -> str:
    lane.task("BLOCKED", Transient_Retry=_retried(1), Block_Record=_block_record("transient_api_error"))
    lane.sweep(tree=tree)
    return lane.section("State")


def _classifier(lane: Lane, tree: pathlib.Path) -> str:
    lane.task("WORKING")
    lane.dispatch_ledger()
    module = "pgai_agent_kanban.overwatch.block_evidence"
    return lane.run(f"python3 -m {module} zero-progress-code {lane.status.parent}", tree=tree).strip()


@pytest.mark.rule("PROV-07")
@pytest.mark.parametrize(
    ("reader", "line", "verdict"),
    [
        (_wake, "API Error: tenant is moving", "BLOCKED"),
        (_sweep, "API Error: tenant is moving", "BACKLOG"),
        (_classifier, "API Error: tenant suspended", "provider_refusal"),
    ],
    ids=["wake", "overwatch sweep", "block evidence"],
)
def test_a_signature_added_to_the_table_is_known_to_every_reader(
    lane, tree_with_a_new_signature, reader, line, verdict
):
    assert provider_signatures.classify(line) is None, "the shipped table already has the signature"
    lane.limits(transient_retry_cap=2)
    lane.log(line)

    assert reader(lane, tree_with_a_new_signature) == verdict


# The batch's loop over its projects: which it enters, in what order, and what
# it does before the first. The chain of one project is the recording shim
# ``chain``, called with the project's name and what the loop exported for it.
_LOOP = """\
PATH="$WORK/shim-bin:$PATH"
run_project_chain() { chain "$1" "$PGAI_PROJECT_NAME" "$PGAI_PROJECT_ROOT" "$PGAI_TASKS_DIR"; }
"""


@pytest.fixture
def chain(recording_shims):
    """The stand-in for a project's chain; ``sleep`` is one too, so nothing waits."""
    recording_shims.add("sleep")
    return recording_shims.add("chain")


def _entered(chain) -> list[str]:
    """The projects whose chain was started, in order."""
    return [args[0] for args in chain.calls]


@pytest.mark.rule("WAKE-02")
@pytest.mark.parametrize("second_config", ["project.cfg", "PROJECT.cfg"])
def test_each_project_is_worked_with_its_own_config_and_none_of_the_one_before(lane, second_config):
    lane.task("BACKLOG")
    first, second = (lane.root / "projects" / name for name in ("project-a", "project-b"))
    shutil.copytree(first / "tasks" / TASK, second / "tasks" / TASK)
    shutil.copy(lane.queue, second / "tasks/queues")
    with (first / "project.cfg").open("a", encoding="utf-8") as cfg:
        cfg.write("branch_prefix = alpha/\n\n[versioning]\nmax_patch = 7\n")
    # The second project names neither key.
    (second / "project.cfg").unlink()
    section = "[project]\n" if second_config == "project.cfg" else ""
    (second / second_config).write_text(f"{section}project_name=project-b\nworkflow_type=document\n", encoding="utf-8")

    lane.stage(f"""{_CHAIN}
agent_turn() {{
  printf '%s|' "$_CURRENT_PROJECT" "$PP_project_name" "${{PP_branch_prefix:-}}" "${{PP_max_patch:-}}" >> "$WORK/turns"
  echo >> "$WORK/turns"
  transition_task_state "$task_id" "$task_status" DONE
}}
# What follows a turn and the housekeeping between tasks are not what is asked here.
for name in wd_finalize_task reconcile_stale_active reconcile_terminal_worktrees \\
    reconcile_terminal_liveness_records recheck_waiting_tasks recheck_blocked_tasks sweep_running_intake_census; do
  eval "$name() {{ :; }}"
done
wake_common_run""")

    turns = (lane.work / "turns").read_text(encoding="utf-8").splitlines()
    assert turns == ["project-a|project-a|alpha/|7|", "project-b|project-b|||"]


@pytest.mark.rule("WAKE-02")
def test_a_project_retried_at_the_end_of_the_batch_is_worked_as_itself_again(lane, recording_shims, chain):
    # Another chain holds project-a's repo lock on the first pass only (status 3).
    held = '[[ $1 == project-a && ! -e "$WORK/freed" ]] || exit 0\ntouch "$WORK/freed"\nexit 3'
    recording_shims.add("chain", body=held)

    lane.stage(f"{_LOOP}wake_common_run")

    projects = lane.root / "projects"
    assert chain.calls == [
        [name, name, str(projects / name), str(projects / name / "tasks")]
        for name in ("project-a", "project-b", "project-a")
    ]


@pytest.mark.rule("WAKE-02")
def test_a_batch_started_for_one_project_enters_no_other(lane, chain):
    lane.run(f"export PGAI_WAKE_BATCH_PROJECT=project-b\n{_STAGES}{_LOOP}wake_common_run")

    assert _entered(chain) == ["project-b"]


@pytest.mark.rule("WAKE-02")
def test_a_wake_run_directly_takes_no_guard_and_visits_every_project(lane, chain, process_holder):
    # A batch of the same role for project-a still runs: a firing would skip that project.
    record = lane.root / "locks/wake-batch-tester-project-a.record"
    running = f"holder=wake-batch\npid={process_holder.start().pid}\nop=wake-batch:tester:project-a\ntask=none\n"
    record.write_text(running, encoding="utf-8")

    lane.stage(f"{_LOOP}wake_common_run")

    assert _entered(chain) == ["project-a", "project-b"]
    assert list((lane.root / "locks").glob("wake-batch-*")) == [record]
    assert record.read_text(encoding="utf-8") == running


@pytest.mark.rule("WAKE-10")
def test_a_batch_started_directly_sleeps_its_stagger_once_before_any_project(lane, recording_shims, chain):
    lane.stage(f"{_LOOP}SLEEP=21\nwake_common_run")

    assert recording_shims.calls[0] == ("sleep", ["21"])
    assert recording_shims.calls.count(("sleep", ["21"])) == 1
    assert _entered(chain) == ["project-a", "project-b"]


@pytest.mark.rule("HALT-13")
@pytest.mark.parametrize(
    ("appears", "entered"),
    [
        ("before the batch", []),
        ("project-a", ["project-a"]),
        ("project-b", ["project-a", "project-b"]),
    ],
    ids=["before the batch", "during the first project", "during the last project"],
)
def test_a_stop_file_starts_no_further_project_and_no_retry_pass(lane, recording_shims, chain, appears, entered):
    stop_file = lane.root / "STOP"
    # Every project is contended (status 3), so each one entered is due a retry.
    recording_shims.add("chain", body=f'[[ $1 != {appears.split()[0]} ]] || touch "{stop_file}"\nexit 3')
    if appears == "before the batch":
        stop_file.touch()

    lane.stage(f"{_LOOP}wake_common_run")  # and exits 0

    assert _entered(chain) == entered
    assert stop_file.exists()


@pytest.mark.rule("HALT-09")
def test_a_halt_after_at_the_kanban_root_is_warned_of_once_a_batch_and_stops_no_project(lane, chain):
    (lane.root / "HALT-AFTER").write_text("rc\n", encoding="utf-8")

    lane.stage(f"{_LOOP}wake_common_run")

    assert _entered(chain) == ["project-a", "project-b"]
    [log] = (lane.root / "logs/agents").glob("*.log")
    warnings = [line for line in log.read_text(encoding="utf-8").splitlines() if "HALT-AFTER is ignored" in line]
    assert len(warnings) == 1
    assert warnings[0].endswith(
        f"WARNING: {lane.root}/HALT-AFTER is ignored: HALT-AFTER is for one project. Remove the file and use "
        f"{lane.root}/scripts/halt-after.sh --project NAME, or {lane.root}/scripts/halt-global.sh to stop every "
        "project."
    )
    assert (lane.root / "HALT-AFTER").read_text(encoding="utf-8") == "rc\n"
    assert list(lane.root.rglob("HALT")) == []


@pytest.mark.rule("CFG-08")
def test_the_batch_skips_a_disabled_project(lane, chain):
    (lane.root / "projects.cfg").write_text(
        "[project:project-a]\npriority = 1\nenabled = false\n\n[project:project-b]\npriority = 2\nenabled = true\n",
        encoding="utf-8",
    )

    lane.stage(f"{_LOOP}wake_common_run")

    assert _entered(chain) == ["project-b"]


@pytest.mark.rule("HALT-13")
@pytest.mark.parametrize("configured", [False, True], ids=["no stop_file set", "stop_file set"])
def test_the_old_stop_file_stops_the_batch_only_while_no_stop_file_is_set(lane, chain, configured):
    old = lane.work / "temp/wakeup/stop"
    old.parent.mkdir(parents=True)
    (lane.work / "temp").chmod(0o700)
    old.touch()
    if configured:
        with (lane.root / "kanban.cfg").open("a", encoding="utf-8") as cfg:
            cfg.write(f"stop_file = {lane.work}/operator/pause\n")

    lane.stage(f"{_LOOP}wake_common_run")

    assert _entered(chain) == (["project-a", "project-b"] if configured else [])
    [log] = (lane.root / "logs/agents").glob("*.log")
    lines = log.read_text(encoding="utf-8").splitlines()
    # The line that names the old place says where the file goes now.
    assert any(str(old) in line and str(lane.root / "STOP") in line for line in lines) != configured


@pytest.mark.rule("HALT-13")
def test_a_stop_file_that_appears_during_a_retry_starts_no_further_retry(lane, recording_shims):
    # Both projects are contended (status 3); the third chain is the first retry.
    recording_shims.add("sleep")
    body = f'echo >> "$WORK/chains"\n[[ $(wc -l < "$WORK/chains") != 3 ]] || touch "{lane.root}/STOP"\nexit 3'
    chain = recording_shims.add("chain", body=body)

    lane.stage(f"{_LOOP}wake_common_run")

    assert _entered(chain) == ["project-a", "project-b", "project-a"]


@pytest.mark.rule("BLOCK-11")
@pytest.mark.parametrize(
    ("halt", "source", "halted"),
    [
        ("HALT", "halt:global", ["project-a", "project-b"]),
        ("projects/project-a/HALT", "halt:project", ["project-a"]),
    ],
    ids=["global", "project"],
)
def test_a_batch_under_a_halt_opens_its_interval_and_the_first_batch_without_it_closes_it(
    lane, chain, halt, source, halted
):
    (lane.root / halt).touch()
    lane.stage(f"{_LOOP}wake_common_run")
    assert not set(halted) & set(_entered(chain))
    (lane.root / halt).unlink()

    lane.stage(f"{_LOOP}wake_common_run")

    recorded = {}
    for ledger in lane.root.glob("projects/*/metrics/blocked-intervals.jsonl"):
        records = [json.loads(line) for line in ledger.read_text(encoding="utf-8").splitlines()]
        recorded[ledger.parents[1].name] = [(record["kind"], record["source"]) for record in records]
    assert recorded == dict.fromkeys(halted, [("block-start", source), ("block-end", source)])


@pytest.mark.rule("CLEAN-19")
@pytest.mark.parametrize(
    ("streak", "held", "swept"),
    [(True, False, True), (True, True, False), (False, False, False)],
    ids=["a skipped sweep, every lock free", "a skipped sweep, a lock held", "no skipped sweep"],
)
def test_a_wake_that_ends_with_no_lock_held_retries_the_temp_sweep_a_scheduled_cleanup_skipped(
    lane, chain, process_holder, streak, held, swept
):
    no_tmux = lane.work / "no-tmux"
    no_tmux.mkdir()
    entry = lane.work / "temp/dashboard"
    entry.mkdir(parents=True)
    then = time.time() - 3 * 86400
    os.utime(entry, (then, then))
    lock = lane.root / "locks/deep-verify.lock"
    if streak:
        record_skipped(lane.root, lock)
    count = streak_path(lane.root).read_text(encoding="utf-8") if streak else ""
    if held:
        hold_lock(process_holder, lane.work, lock, holder="deep-verify", op="deep-verify", task="none")

    lane.stage(f'export TMUX_TMPDIR="{no_tmux}" PGAI_TEST_TMUX_ROOT="{no_tmux}"\n{_LOOP}wake_common_run')

    [log] = (lane.root / "logs/agents").glob("tester-batch-*.log")
    purge_lines = [line for line in log.read_text(encoding="utf-8").splitlines() if re.search("temp[ _]purge", line)]
    summaries = [line for line in purge_lines if "temp_purge:" in line and "install-wide entries: swept" in line]
    assert (entry.exists(), bool(summaries)) == (not swept, swept)
    assert streak_path(lane.root).exists() == (streak and not swept)
    if held:
        assert streak_path(lane.root).read_text(encoding="utf-8") == count
    if not streak:
        assert purge_lines == []
