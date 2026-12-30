"""Tests of what a wake does with its project's lock when it has no task to dispatch."""

from __future__ import annotations

import pathlib
import re

import pytest

from tests.fixtures.process_holder import ProcessHolder
from tests.fixtures.repo_wake_lock import repo_lock, run_wake
from tests.unit.shell_harness import BashResult

# The chain's frame around its idle pass. The re-checks, the census and the task lookup are stand-ins that note
# what the lock file says when they run ("free", or the task of the record); a test gives them work to do.
_CHAIN = """
source scripts/lib/wake_driver_idle.sh
LOCK="$(pp_repo_lock_path project-a)"
look() {
  if [[ ! -e "$LOCK" ]]; then echo "saw=$1 free"; return 0; fi
  echo "saw=$1 $(pgai_lock_field "$(cat "$LOCK")" task)"; stat -c 'inode=%i' "$LOCK"
}
write() { look "write-$1"; }
recheck_waiting_tasks() { look waiting; }
recheck_blocked_tasks() { look blocked; }
sweep_running_intake_census() { look census; }
get_first_pending_task() { :; }
wd_model_preflight_or_refuse() { :; }
before_the_pass() { :; }
chain() {
  local _project_lock_file="$LOCK" _project_lock_fd="" _project_lock_rc=0 _project_lock_lost=false
  local _project_lock_held=true _project_lock_acquired_at="$EPOCHREALTIME" _CURRENT_PROJECT=project-a
  local _dispatch_gated=false _no_dispatchable_task=true _idle_pass_done=false _preflight_model="" STOP_REASON=""
  wlw_acquire_chain_lock project-a "$LOCK" _project_lock_fd
  before_the_pass
  wd_run_idle_pass project-a
  look after
  echo "pass-over=${_idle_pass_done}"
  _wd_release_chain_lock project-a
}
"""


def _run_chain(root: pathlib.Path, tmp_path: pathlib.Path, script: str, **extra_env: str) -> BashResult:
    return run_wake(root, tmp_path, f"{_CHAIN}\n{script}\nchain", **extra_env)


def _seen(result: BashResult) -> list[str]:
    """What the stand-ins saw, in order, then whether the pass was over."""
    return [line.removeprefix("saw=") for line in result.stdout.splitlines() if re.match("saw=|pass-over=", line)]


@pytest.mark.rule("LOCK-05")
def test_an_idle_pass_lets_the_lock_go_before_its_re_checks_and_census(
    two_project_root: pathlib.Path, tmp_path: pathlib.Path
) -> None:
    result = _run_chain(two_project_root, tmp_path, "")

    assert _seen(result) == ["waiting free", "blocked free", "census free", "after free", "pass-over=true"]


@pytest.mark.rule("LOCK-05")
def test_each_write_of_an_idle_pass_holds_the_lock_for_that_write_only(
    two_project_root: pathlib.Path, tmp_path: pathlib.Path
) -> None:
    result = _run_chain(
        two_project_root,
        tmp_path,
        """
recheck_waiting_tasks() {
  wd_queue_write_under_lock TASK-1 "first promotion" write one; look between
  wd_queue_write_under_lock TASK-2 "second promotion" write two; look waiting
}
sweep_running_intake_census() { wd_queue_write_under_lock none "closure" write three; look census; }
""",
    )

    assert _seen(result) == [
        "write-one TASK-1",
        "between free",
        "write-two TASK-2",
        "waiting free",
        "blocked free",
        "write-three none",
        "census free",
        "after free",
        "pass-over=true",
    ]


@pytest.mark.rule("LOCK-05")
def test_a_write_that_cannot_take_the_lock_is_not_made_and_the_pass_ends(
    two_project_root: pathlib.Path, tmp_path: pathlib.Path, process_holder: ProcessHolder
) -> None:
    # Another process has the lock at the first write and is gone by the second.
    result = _run_chain(
        two_project_root,
        tmp_path,
        """
recheck_waiting_tasks() {
  local other
  printf 'holder=overwatch\\npid=%s\\nop=repair\\ntask=OTHER\\nacquired_at=2026-01-10T00:00:00Z\\n' "$OTHER_PID" > "$LOCK"
  exec {other}<"$LOCK"; flock -n "$other"
  wd_queue_write_under_lock TASK-1 "first promotion" write one || true
  look refused
  rm "$LOCK"; exec {other}<&-
}
recheck_blocked_tasks() { wd_queue_write_under_lock TASK-2 "second promotion" write two || true; }
get_first_pending_task() { echo TASK-3; }
""",
        OTHER_PID=str(process_holder.start().pid),
    )

    assert _seen(result) == ["refused OTHER", "census free", "after free", "pass-over=true"]


@pytest.mark.rule("LOCK-05")
def test_an_idle_pass_takes_the_lock_back_when_a_re_check_makes_a_task_dispatchable(
    two_project_root: pathlib.Path, tmp_path: pathlib.Path
) -> None:
    result = _run_chain(two_project_root, tmp_path, "get_first_pending_task() { echo TASK-1; }")

    assert _seen(result) == ["waiting free", "blocked free", "census free", "after none", "pass-over=false"]


@pytest.mark.rule("LOCK-05")
@pytest.mark.parametrize(
    ("mode", "seen"),
    [
        ("automatic", ["before none", "after none", "pass-over=false"]),
        ("manual", ["before none", "waiting free", "blocked free", "census free", "after free", "pass-over=true"]),
    ],
)
def test_an_idle_pm_keeps_the_lock_only_in_automatic_mode(
    two_project_root: pathlib.Path, tmp_path: pathlib.Path, mode: str, seen: list[str]
) -> None:
    result = _run_chain(
        two_project_root, tmp_path, "before_the_pass() { look before; }", AGENT="pm", PGAI_KANBAN_PM_MODE=mode
    )

    assert _seen(result) == seen
    inodes = re.findall(r"^inode=(\d+)$", result.stdout, re.M)
    assert len(set(inodes)) == 1  # one hold: the lock was not taken a second time


@pytest.mark.rule("LOCK-04")
def test_an_idle_pass_that_lost_the_lock_runs_no_re_check_and_leaves_the_new_holders_lock(
    two_project_root: pathlib.Path, tmp_path: pathlib.Path, process_holder: ProcessHolder
) -> None:
    record = f"holder=tester\npid={process_holder.start().pid}\nop=wake-chain:project-a\ntask=OTHER\n"

    result = _run_chain(
        two_project_root,
        tmp_path,
        'before_the_pass() { rm "$LOCK"; printf "%s" "$NEW_RECORD" > "$LOCK"; }',
        NEW_RECORD=record,
    )

    assert _seen(result) == ["after OTHER", "pass-over=true"]
    assert repo_lock(two_project_root).read_text(encoding="utf-8") == record
