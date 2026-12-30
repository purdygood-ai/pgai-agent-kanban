"""Tests of ``scripts/lib/wake_driver.sh``: what stops a chain, its repo lock and its budgets.

The chain under test is the real one, loaded the way a wake entry script loads
it (``chain_lane.py``). Only the four stages of one task are stand-ins: the
agent's turn there is one line in ``dispatched.log``, the test's own bash, and
DONE.
"""

from __future__ import annotations

import datetime
import pathlib
import shutil

import pytest

from pgai_agent_kanban.overwatch.block_record import write_block_record
from tests.fixtures.chain_lane import Lane
from tests.fixtures.deadline_wait import wait_until
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.fixtures.status_sections import field, section
from tests.unit.shell_harness import BashResult, run_bash

_FIRST = "WRITER-20260115-001-first"
_SECOND = "WRITER-20260115-002-second"
_THIRD = "WRITER-20260115-003-third"


def _state(status: pathlib.Path) -> str:
    return status.read_text(encoding="utf-8").split("## State\n", 1)[1].split("\n", 1)[0]


@pytest.fixture
def lane(two_project_root: pathlib.Path, tmp_path: pathlib.Path) -> Lane:
    return Lane(two_project_root, tmp_path)


@pytest.mark.rule("HALT-01")
def test_a_halted_project_is_left_as_it_is_while_its_sibling_dispatches_in_the_same_firing(lane):
    lane.add_task(_FIRST)
    lane.add_task(_SECOND, state="WAITING", needs=_FIRST)
    lane.add_task(_THIRD, state="WORKING")
    lane.add_task(_FIRST, project="project-b")
    (lane.project("project-a") / "HALT").touch()
    before = {name: text for name, text in lane.task_files().items() if "project-a" in name}

    lane.run("wake_common_run")

    assert lane.dispatched == [("project-b", "writer", _FIRST)]
    assert {name: text for name, text in lane.task_files().items() if "project-a" in name} == before


@pytest.mark.rule("WAKE-06")
def test_a_log_folder_that_cannot_be_made_is_named_once_and_the_task_is_worked(lane):
    lane.add_task(_FIRST)
    shutil.rmtree(lane.root / "logs", ignore_errors=True)
    (lane.root / "logs").write_text("", encoding="utf-8")

    result = lane.run("run_project_chain project-a")

    assert lane.dispatched == [("project-a", "writer", _FIRST)]
    assert len([line for line in result.stderr.splitlines() if str(lane.root / "logs/agents") in line]) == 1


@pytest.mark.rule("HALT-01", "HALT-03")
def test_a_halt_written_during_a_task_lets_it_finish_and_stops_the_batch_before_the_next(lane):
    first, second = lane.add_task(_FIRST), lane.add_task(_SECOND)

    lane.run('agent_turn() { touch "$TEAM_ROOT/projects/project-a/HALT"; }\nrun_project_chain project-a')

    assert lane.dispatched == [("project-a", "writer", _FIRST)]
    assert (_state(first), _state(second)) == ("DONE", "BACKLOG")


@pytest.mark.rule("HALT-01")
def test_a_batch_halted_mid_run_still_returns_a_met_waiting_task_to_backlog(lane):
    lane.add_task(_FIRST)
    waiting = lane.add_task(_SECOND, state="WAITING", needs=_FIRST)

    lane.run('agent_turn() { touch "$TEAM_ROOT/projects/project-a/HALT"; }\nrun_project_chain project-a')

    assert lane.dispatched == [("project-a", "writer", _FIRST)]
    assert _state(waiting) == "BACKLOG"


@pytest.mark.rule("HALT-02")
@pytest.mark.parametrize("project_halt", [False, True], ids=["root HALT alone", "root and project HALT"])
def test_a_root_halt_stops_every_chain_role_in_every_project(lane, project_halt):
    roles = ("pm", "coder", "writer", "tester", "cm", "po")
    for project in ("project-a", "project-b"):
        for role in roles:
            lane.add_task(f"{role.upper()}-20260115-001-task", project=project, role=role)
    (lane.root / "HALT").touch()
    if project_halt:
        (lane.project("project-a") / "HALT").touch()
    before = lane.task_files()

    lane.run(f"""
eval "real_$(declare -f run_project_chain)"
run_project_chain() {{ printf '%s\\n' "$AGENT $1" >> "$WORK/entered.log"; real_run_project_chain "$@"; }}
for AGENT in {" ".join(roles)}; do (wake_common_run) || exit 1; done
""")

    assert not (lane.work / "entered.log").exists(), "a role entered a project's chain"
    assert lane.dispatched == []
    assert lane.task_files() == before


@pytest.mark.rule("HALT-02")
def test_a_root_halt_written_during_a_task_stops_the_batch_before_the_next(lane):
    lane.add_task(_FIRST)
    lane.add_task(_SECOND)

    lane.run('agent_turn() { touch "$TEAM_ROOT/HALT"; }\nrun_project_chain project-a')

    assert lane.dispatched == [("project-a", "writer", _FIRST)]


@pytest.mark.rule("HALT-13")
def test_a_stop_file_written_during_a_task_lets_it_finish_and_stops_the_batch_before_the_next(lane):
    first, second = lane.add_task(_FIRST), lane.add_task(_SECOND)

    lane.run('agent_turn() { touch "$TEAM_ROOT/STOP"; }\nrun_project_chain project-a')

    assert lane.dispatched == [("project-a", "writer", _FIRST)]
    assert (_state(first), _state(second)) == ("DONE", "BACKLOG")


@pytest.mark.rule("HALT-07")
def test_a_role_goes_on_working_its_queue_while_a_halt_after_waits_for_that_role(lane):
    queued = [f"CODER-20260115-{name}" for name in ("001-first", "002-second")]
    for task_id in queued:
        lane.add_task(task_id, role="coder")
    (lane.project("project-a") / "HALT-AFTER").write_text("coder\n", encoding="utf-8")

    lane.run("AGENT=coder\nwake_common_run")

    assert lane.dispatched == [("project-a", "coder", task_id) for task_id in queued]


@pytest.mark.rule("LOCK-01")
def test_a_chain_holds_the_repo_lock_from_task_selection_to_its_end(lane):
    lane.add_task(_FIRST)

    lane.run("""
probe() {  # is the lock free to another process at this point of the chain?
  local held=held
  flock -n "$(pp_repo_lock_path project-a)" true && held=free
  printf '%s %s\\n' "$1" "$held" >> "$WORK/probes.log"
}
eval "real_$(declare -f get_first_pending_task)"
get_first_pending_task() { probe selection; real_get_first_pending_task; }
agent_turn() { probe agent; }
recheck_blocked_tasks() { probe recheck; }
run_project_chain project-a
probe ended
""")

    probes = [line.split() for line in (lane.work / "probes.log").read_text(encoding="utf-8").splitlines()]
    assert {name for name, _ in probes} == {"selection", "agent", "recheck", "ended"}
    assert [name for name, held in probes if held == "free"] == ["ended"]
    assert probes[-2][0] == "recheck", "the last step before the end was the end-of-batch re-check"


@pytest.mark.rule("LOCK-01")
def test_a_project_another_agent_works_gets_no_second_one_and_its_sibling_has_its_own_lock(lane, process_holder):
    lane.add_task(_FIRST)
    lane.add_task(_FIRST, project="project-b")
    lock = lane.root / "locks/repo-wake-project-a.lock"
    taken = lane.work / "taken"
    holder = process_holder.start(["flock", str(lock), "bash", "-c", 'touch "$0"; read -r _', str(taken)])
    wait_until(taken.exists, what="the other agent's hold on the repo lock")
    lock.write_text(
        f"holder=coder\npid={holder.pid}\nop=wake-chain:project-a\ntask=CODER-20260115-001-task\n", encoding="utf-8"
    )

    lane.run("wake_common_run")

    assert lane.dispatched == [("project-b", "writer", _FIRST)]


@pytest.mark.rule("LOCK-01")
def test_a_chain_the_model_check_ends_leaves_the_lock_free_for_the_next_agent(lane):
    lane.add_task(_FIRST)

    lane.run("""
provider_model_preflight() { return 1; }
run_project_chain project-a
flock -n "$(pp_repo_lock_path project-a)" touch "$WORK/free"
""")

    assert lane.dispatched == []
    assert (lane.work / "free").exists()


@pytest.mark.rule("WAKE-05")
@pytest.mark.parametrize(
    "limits",
    [
        {"max_tasks_per_wake": 1, "max_runtime_seconds": 1000, "max_project_seconds": 900},
        {"max_runtime_seconds": 1000, "max_project_seconds": 100},
    ],
    ids=["task count", "project runtime"],
)
def test_the_first_limit_reached_ends_each_projects_own_count(lane, limits):
    lane.set_limits(max_task_seconds=50, **limits)
    for project in ("project-a", "project-b"):
        lane.add_task(_FIRST, project=project)
        lane.add_task(_SECOND, project=project)

    lane.run("agent_turn() { advance_clock 100; }\nwake_common_run")

    assert lane.dispatched == [("project-a", "writer", _FIRST), ("project-b", "writer", _FIRST)]


@pytest.mark.rule("WAKE-05")
def test_the_batch_runtime_cap_ends_the_batch_before_its_next_task(lane):
    lane.set_limits(max_task_seconds=50, max_runtime_seconds=100, max_project_seconds=1000)
    lane.add_task(_FIRST)
    lane.add_task(_SECOND)

    lane.run("agent_turn() { advance_clock 100; }\nrun_project_chain project-a")

    assert lane.dispatched == [("project-a", "writer", _FIRST)]


@pytest.mark.rule("WAKE-05")
def test_the_wait_for_the_lock_is_not_on_the_project_clock(lane):
    lane.set_limits(max_task_seconds=50, max_runtime_seconds=1000, max_project_seconds=100)
    lane.add_task(_FIRST)

    lane.run("""
eval "real_$(declare -f wlw_acquire_chain_lock)"
wlw_acquire_chain_lock() { advance_clock 100; real_wlw_acquire_chain_lock "$@"; }
run_project_chain project-a
""")

    assert lane.dispatched == [("project-a", "writer", _FIRST)]


def _run_wake(lane: Lane, shims, *args: str) -> BashResult:
    """The wake entry script itself, over a registry with no project."""
    (lane.root / "projects.cfg").write_text("", encoding="utf-8")
    env = build_scrubbed_env(
        home_dir=lane.work,
        extra_path_dirs=[shims.bin_dir],
        extra_env={
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(lane.root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(lane.work / "temp"),
        },
    )
    return run_bash(lane.work, f"bash scripts/wake/claude.sh --agent=writer {' '.join(args)}", base_env=env)


@pytest.mark.rule("WAKE-05")
@pytest.mark.parametrize("argument", ["--max-tasks=many", "--sleep=soon"])
def test_a_value_that_is_no_number_is_refused_before_the_lock_is_taken(lane, recording_shims, argument):
    flock = recording_shims.add("flock", passthrough=True)

    result = _run_wake(lane, recording_shims, argument)

    assert result.returncode != 0
    assert argument.partition("=")[2] in result.stderr
    assert flock.calls == []
    assert list((lane.root / "locks").iterdir()) == []


@pytest.mark.rule("WAKE-05")
@pytest.mark.parametrize(("argument", "seconds"), [("--sleep=08", "8"), ("--sleep=09", "9")])
def test_a_sleep_value_with_a_leading_zero_is_a_decimal_number(lane, recording_shims, argument, seconds):
    recording_shims.add("claude", stdout="2.1.251 (Claude Code)\n")
    sleep = recording_shims.add("sleep")

    result = _run_wake(lane, recording_shims, argument)

    assert result.returncode == 0, result.stderr
    assert sleep.calls[0] == [seconds]


def _leave(lane: Lane, task_id: str, state: str, marker: str, *, needs_human: str = "no", needs: str = "none"):
    """Queue a task as an earlier wake left it: *state* in its status.md, *marker* in the queue; its status.md."""
    status = lane.add_task(task_id, needs=needs)
    text = status.read_text(encoding="utf-8")
    text = text.replace("## State\nBACKLOG", f"## State\n{state}").replace("Human\nno", f"Human\n{needs_human}")
    status.write_text(text, encoding="utf-8")
    queue = lane.project("project-a") / "tasks/queues/writer_backlog.md"
    lines = queue.read_text(encoding="utf-8").replace(f"- [ ] {task_id}", f"- [{marker}] {task_id}")
    queue.write_text(lines, encoding="utf-8")
    return status


def _markers(queue: pathlib.Path) -> dict[str, str]:
    """The marker of each task in the queue file *queue*."""
    lines = queue.read_text(encoding="utf-8").splitlines()
    return {line[6:].split()[0]: line[3] for line in lines if line.startswith("- [")}


@pytest.mark.rule("BLOCK-04")
@pytest.mark.parametrize(
    ("decision", "worked"),
    [("real_pp_run_ops", []), ("false", [_THIRD])],
    ids=["a systemic block dispatches nothing", "a decision that cannot be read holds nothing"],
)
def test_two_blocks_with_one_reason_hold_the_project_only_while_the_decision_can_be_read(lane, decision, worked):
    for task_id in (_FIRST, _SECOND):
        write_block_record(_leave(lane, task_id, "BLOCKED", "B", needs_human="yes"), "per_task_timeout", "WRITER")
    lane.add_task(_THIRD)

    lane.run(f"""
eval "real_$(declare -f pp_run_ops)"
pp_run_ops() {{ if [[ "$1" == *.block_storm ]]; then {decision} "$@"; else real_pp_run_ops "$@"; fi; }}
run_project_chain project-a
""")

    assert [task_id for _, _, task_id in lane.dispatched] == worked


@pytest.mark.rule("BLOCK-04")
@pytest.mark.parametrize(
    ("setting", "value", "blocks"),
    [
        ("block_hold_cap", 300, [("per_task_timeout", 10), ("per_task_timeout", 10)]),
        ("block_storm_window", 300, [("per_task_timeout", 10), ("per_task_timeout", 0)]),
        ("systemic_block_reasons", "none", [("invalid_assignment", 0)]),
    ],
    ids=["the hold passed its cap", "the blocks are further apart than the window", "the reason is off the list"],
)
def test_the_operators_own_limits_decide_what_holds_the_project(lane, setting, value, blocks):
    lane.set_limits(**{setting: value})
    for task_id, (code, minutes_ago) in zip((_FIRST, _SECOND), blocks, strict=False):
        when = datetime.datetime.now(datetime.UTC) - datetime.timedelta(minutes=minutes_ago)
        write_block_record(_leave(lane, task_id, "BLOCKED", "B", needs_human="yes"), code, "WRITER", now=when)
    lane.add_task(_THIRD)

    lane.run("run_project_chain project-a")

    # Under the built-in limits each of these holds the project for up to an hour.
    assert lane.dispatched == [("project-a", "writer", _THIRD)]


@pytest.mark.rule("TASK-07")
def test_a_held_project_still_returns_a_waiting_task_whose_prerequisite_is_met_to_backlog(lane):
    write_block_record(_leave(lane, _FIRST, "BLOCKED", "B", needs_human="yes"), "invalid_assignment", "WRITER")
    _leave(lane, _SECOND, "DONE", "x")
    waiting = _leave(lane, _THIRD, "WAITING", "W", needs=_SECOND)
    ready = lane.add_task("WRITER-20260115-004-ready")

    lane.run("run_project_chain project-a")

    assert (lane.dispatched, _state(ready)) == ([], "BACKLOG"), "the project was not held"
    assert _state(waiting) == "BACKLOG"


@pytest.mark.rule("BLOCK-04")
def test_a_task_that_ends_blocked_holds_only_its_dependent_and_the_next_independent_task_runs(lane):
    lane.set_limits(stop_on_blocked="false")
    lane.add_task(_FIRST).with_name("README.md").unlink()
    dependent = lane.add_task(_SECOND, state="WAITING", needs=_FIRST)
    lane.add_task(_THIRD)

    lane.run("run_project_chain project-a")

    assert lane.dispatched == [("project-a", "writer", _THIRD)]
    assert _state(dependent) == "WAITING"


@pytest.mark.rule("BLOCK-04")
def test_with_stop_on_blocked_a_blocked_task_ends_its_own_projects_batch_only(lane):
    lane.set_limits(stop_on_blocked="true")
    lane.add_task(_FIRST).with_name("README.md").unlink()
    lane.add_task(_SECOND)
    lane.add_task(_FIRST, project="project-b")

    lane.run("wake_common_run")

    assert lane.dispatched == [("project-b", "writer", _FIRST)]


@pytest.mark.rule("DISP-21")
def test_a_task_deleted_during_its_session_releases_the_task_that_waits_on_it(lane):
    lane.add_task(_FIRST)
    waiting = lane.add_task(_SECOND, state="WAITING", needs=_FIRST)
    folder = waiting.parent.parent / _FIRST

    # The operator deletes the task while its agent works; the session then writes a record of its own.
    lane.run(f"""
agent_turn() {{
  [[ "$task_id" == {_FIRST} ]] || return 0
  scripts/delete.sh --project project-a --key {_FIRST} --force >/dev/null
  mkdir -p "{folder}/logs" && echo '{{"event": "returned"}}' >> "{folder}/logs/dispatch.jsonl"
}}
run_project_chain project-a
run_project_chain project-a
""")

    assert not folder.exists()
    archived = lane.root / "archive/project-a/tasks" / _FIRST
    assert (archived / "logs/dispatch.jsonl").read_text(encoding="utf-8") == '{"event": "returned"}\n'
    assert lane.dispatched == [("project-a", "writer", _FIRST), ("project-a", "writer", _SECOND)]


@pytest.mark.rule("DISP-22")
def test_a_task_not_started_because_it_left_backlog_lets_the_chain_go_on_to_the_next(lane):
    lane.add_task(_FIRST)
    lane.add_task(_SECOND)

    # The invoke stage finds the first task retired meanwhile and returns without starting it.
    lane.run(f"""
eval "_dispatch_one() $(declare -f wd_invoke_task | tail -n +2)"
wd_invoke_task() {{
  [[ "$task_id" == {_FIRST} ]] || {{ _dispatch_one; return; }}
  sed -i "s/^BACKLOG$/WONT-DO/" "$task_status"  # the operator's retirement, which the stage found
  return 3
}}
wd_finalize_task() {{ echo "$task_id" >> "$WORK/finalized"; LAST_TASK_FINAL_STATE="$(get_state "$task_status")"; }}
run_project_chain project-a
""")

    assert lane.dispatched == [("project-a", "writer", _SECOND)]
    assert (lane.work / "finalized").read_text(encoding="utf-8").split() == [_SECOND]


@pytest.mark.rule("DISP-01")
def test_a_task_with_no_readme_is_blocked_before_its_agent_starts(lane):
    status = lane.add_task(_FIRST)
    status.with_name("README.md").unlink()

    lane.run("run_project_chain project-a")

    assert _state(status) == "BLOCKED"
    assert _markers(lane.project("project-a") / "tasks/queues/writer_backlog.md") == {_FIRST: "B"}
    assert str(status.with_name("README.md")) in section(status, "Blockers")
    assert lane.dispatched == []
    assert section(status, "Zero Progress") is None


@pytest.mark.rule("BLOCK-02")
def test_a_task_blocked_for_its_missing_readme_gets_one_block_record_that_says_so(lane):
    status = lane.add_task(_FIRST)
    status.with_name("README.md").unlink()

    lane.run("run_project_chain project-a")

    assert status.read_text(encoding="utf-8").count("## Block Record") == 1
    assert field(status, "Block Record", "reason_code") == "missing_readme"
    assert field(status, "Block Record", "owner_role") == "WRITER"


@pytest.mark.rule("TASK-05")
def test_the_queue_markers_are_right_before_the_wake_dispatches(lane):
    done, blocked, waiting = (f"WRITER-20260115-{number}" for number in ("011-done", "012-blocked", "013-waiting"))
    _leave(lane, done, "DONE", "B")
    _leave(lane, blocked, "BLOCKED", "A", needs_human="yes")
    _leave(lane, waiting, "WAITING", "A", needs=blocked)
    lane.add_task(_FIRST)

    lane.run('agent_turn() { cp "$BACKLOG" "$WORK/at-dispatch.md"; }\nrun_project_chain project-a')

    at_dispatch = _markers(lane.work / "at-dispatch.md")
    assert {task_id: at_dispatch[task_id] for task_id in (done, blocked, waiting)} == {
        done: "x",
        blocked: "B",
        waiting: "W",
    }


@pytest.mark.rule("TASK-05")
def test_a_wake_with_nothing_to_dispatch_still_brings_the_queue_markers_right(lane):
    done, blocked = "WRITER-20260115-011-done", "WRITER-20260115-012-blocked"
    _leave(lane, done, "DONE", "B")
    _leave(lane, blocked, "BLOCKED", "A", needs_human="yes")

    lane.run("run_project_chain project-a")

    assert lane.dispatched == []
    assert _markers(lane.project("project-a") / "tasks/queues/writer_backlog.md") == {done: "x", blocked: "B"}


@pytest.mark.rule("DISP-02")
def test_a_working_task_no_run_holds_is_worked_again_also_when_it_is_the_only_one_queued(lane):
    lane.add_task(_FIRST, state="WORKING")

    lane.run("run_project_chain project-a")

    assert lane.dispatched == [("project-a", "writer", _FIRST)]


# From here on the lock is another chain's; every later step of this chain that writes is noted, then really run.
_LOSE_THE_LOCK = """
lose_the_lock() {
  local lock
  lock="$(pp_repo_lock_path project-a)"
  rm "$lock"
  cp "$WORK/new-holder" "$lock"
  cp -R "$TASKS_ROOT" "$WORK/at-loss"
}
for step in reconcile_stale_active recheck_waiting_tasks recheck_blocked_tasks sweep_running_intake_census \\
    wd_finalize_task; do
  eval "real_$(declare -f "$step")"
  eval "$step() { if [[ -e \\"\\$WORK/at-loss\\" ]]; then echo $step >> \\"\\$WORK/after-loss.log\\"; fi; real_$step; }"
done
"""


@pytest.mark.rule("LOCK-04")
@pytest.mark.parametrize(
    "moment",
    [
        'agent_turn() { transition_task_state "$task_id" "$task_status" DONE; lose_the_lock; }',
        "sleep() { lose_the_lock; }",
    ],
    ids=["during the agent's turn", "before the next dispatch"],
)
def test_a_chain_that_lost_the_lock_writes_nothing_more(lane, process_holder, moment):
    record = f"holder=coder\npid={process_holder.start().pid}\nop=wake-chain:project-a\ntask=OTHER\n"
    (lane.work / "new-holder").write_text(record, encoding="utf-8")
    lane.add_task(_FIRST)
    lane.add_task(_SECOND)
    # Its prerequisite is done when the lock is lost: a re-check would promote it.
    lane.add_task(_THIRD, state="WAITING", needs=_FIRST)

    lane.run(f"{_LOSE_THE_LOCK}\n{moment}\nrun_project_chain project-a")

    assert lane.dispatched == [("project-a", "writer", _FIRST)]
    assert not (lane.work / "after-loss.log").exists(), (lane.work / "after-loss.log").read_text(encoding="utf-8")
    at_loss = lane.work / "at-loss"
    now = lane.project("project-a") / "tasks"
    for path in at_loss.rglob("*.md"):
        assert (now / path.relative_to(at_loss)).read_bytes() == path.read_bytes(), path.name
    assert (lane.root / "locks/repo-wake-project-a.lock").read_text(encoding="utf-8") == record


@pytest.mark.rule("LOCK-06")
@pytest.mark.parametrize(("deferrals", "discovers"), [(2, True), (3, False)], ids=["below the limit", "at the limit"])
def test_pm_skips_discovery_while_a_role_that_kept_losing_the_lock_has_a_task_ready(lane, deferrals, discovers):
    lane.set_limits(lock_starvation_firings=3)
    lane.add_task("CM-20260115-001-release", role="cm")
    before = lane.task_files()

    lane.run(f"""
wd_run_pm_discovery() {{ touch "$WORK/discovered"; }}
AGENT=cm
for (( n = 0; n < {deferrals}; n++ )); do wlw_starvation_note_deferral project-a; done
AGENT=pm
run_project_chain project-a
""")

    assert (lane.work / "discovered").exists() == discovers
    assert lane.task_files() == before


@pytest.mark.rule("OVW-18")
def test_a_chain_that_blocked_two_tasks_nudges_triage_once_with_its_lock_released(lane):
    blocked = [lane.add_task(task_id) for task_id in (_FIRST, _SECOND)]
    for status in blocked:
        status.with_name("README.md").unlink()

    lane.run("""
fire_block_triage_nudge() {
  local held=held
  flock -n "$(pp_repo_lock_path project-a)" true && held=free
  printf '%s %s\\n' "$1" "$held" >> "$WORK/nudges.log"
}
run_project_chain project-a
""")

    assert [_state(status) for status in blocked] == ["BLOCKED", "BLOCKED"]
    assert (lane.work / "nudges.log").read_text(encoding="utf-8").splitlines() == ["project-a free"]


@pytest.mark.rule("WAKE-13")
def test_an_idle_pass_is_not_followed_by_a_second_round_of_re_checks(lane):
    steps = ("recheck_waiting_tasks", "recheck_blocked_tasks", "sweep_running_intake_census")

    lane.run(f"""
for step in {" ".join(steps)}; do eval "$step() {{ echo $step >> \\"\\$WORK/steps.log\\"; }}"; done
run_project_chain project-a
""")

    assert sorted((lane.work / "steps.log").read_text(encoding="utf-8").split()) == sorted(steps)
