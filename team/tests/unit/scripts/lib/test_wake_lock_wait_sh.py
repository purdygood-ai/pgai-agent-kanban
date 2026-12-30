"""Tests of how a wake takes its project's lock while another process holds it."""

from __future__ import annotations

import os
import pathlib
import re

import pytest

from tests.fixtures.process_holder import ProcessHolder
from tests.fixtures.repo_wake_lock import hold_lock, repo_lock, run_wake
from tests.unit.shell_harness import BashResult

TASK = "CM-20260110-009-release"


def _said(result: BashResult, *keys: str) -> list[str]:
    """The ``key=value`` lines the script itself printed, in order."""
    return [line for line in result.stdout.splitlines() if line.split("=", 1)[0] in keys]


def _pauses(result: BashResult) -> list[int]:
    return [int(line.split("=")[1]) for line in _said(result, "pause")]


@pytest.mark.rule("LOCK-06")
def test_a_contended_wake_defers_at_once_while_other_projects_remain(
    two_project_root: pathlib.Path, tmp_path: pathlib.Path, process_holder: ProcessHolder
) -> None:
    hold_lock(process_holder, tmp_path, repo_lock(two_project_root))

    result = run_wake(two_project_root, tmp_path, "take project-a 1", LOCK_WAIT_SECONDS="30")

    assert _said(result, "pause", "taken") == ["taken=1"]


@pytest.mark.rule("LOCK-06")
def test_a_contended_wake_waits_with_backoff_up_to_the_configured_seconds(
    two_project_root: pathlib.Path, tmp_path: pathlib.Path, process_holder: ProcessHolder
) -> None:
    hold_lock(process_holder, tmp_path, repo_lock(two_project_root))

    result = run_wake(two_project_root, tmp_path, "take project-a", LOCK_WAIT_SECONDS="30")

    assert _said(result, "taken") == ["taken=1"]
    assert _pauses(result)[:5] == [1, 2, 4, 8, 8]
    assert sum(_pauses(result)) <= 30


@pytest.mark.rule("LOCK-06")
def test_a_waiting_wake_takes_the_lock_once_the_holder_lets_go(
    two_project_root: pathlib.Path, tmp_path: pathlib.Path, process_holder: ProcessHolder
) -> None:
    lock = repo_lock(two_project_root)
    owner = hold_lock(process_holder, tmp_path, lock)

    result = run_wake(
        two_project_root,
        tmp_path,
        'after_pause() { [[ $NOW -lt 1000003 ]] || { kill -KILL "$OWNER"; flock -w 5 "$LOCK" true; }; }; take project-a',
        OWNER=str(owner.pid),
        LOCK=str(lock),
    )

    assert _said(result, "pause", "taken", "holder") == ["pause=1", "pause=2", "taken=0", "holder=cm"]


@pytest.mark.rule("LOCK-06")
@pytest.mark.parametrize("holder_op", ["overwatch-repair", "discovery-write:project-a", "no-record"])
def test_a_holder_that_is_not_a_wake_chain_is_not_waited_for(
    two_project_root: pathlib.Path, tmp_path: pathlib.Path, process_holder: ProcessHolder, holder_op: str
) -> None:
    lock = repo_lock(two_project_root)
    hold_lock(process_holder, tmp_path, lock, op=holder_op)
    if holder_op == "no-record":
        lock.write_text("", encoding="utf-8")
        ahead = lock.stat().st_mtime + 3600  # new however slowly the test runs
        os.utime(lock, (ahead, ahead))

    result = run_wake(two_project_root, tmp_path, "take project-a", LOCK_WAIT_SECONDS="30")

    assert _said(result, "pause", "taken") == ["taken=1"]


@pytest.mark.rule("LOCK-06")
def test_the_wait_ends_with_the_batch_budget(
    two_project_root: pathlib.Path, tmp_path: pathlib.Path, process_holder: ProcessHolder
) -> None:
    hold_lock(process_holder, tmp_path, repo_lock(two_project_root))

    result = run_wake(
        two_project_root,
        tmp_path,
        "WAKE_START_EPOCH=$(( NOW - 95 )); take project-a",
        LOCK_WAIT_SECONDS="30",
        MAX_RUNTIME_SECONDS="100",
    )

    assert _said(result, "taken") == ["taken=1"]
    assert 0 < sum(_pauses(result)) <= 5


@pytest.mark.rule("LOCK-06", "HALT-13")
def test_the_wait_ends_when_the_stop_file_appears(
    two_project_root: pathlib.Path, tmp_path: pathlib.Path, process_holder: ProcessHolder
) -> None:
    hold_lock(process_holder, tmp_path, repo_lock(two_project_root))

    result = run_wake(
        two_project_root, tmp_path, 'after_pause() { : > "$STOP_FILE"; }; take project-a', LOCK_WAIT_SECONDS="30"
    )

    assert _said(result, "pause", "taken") == ["pause=1", "taken=1"]


@pytest.mark.rule("LOCK-06")
def test_both_attempts_of_a_firing_share_one_wait_budget_per_project(
    two_project_root: pathlib.Path, tmp_path: pathlib.Path, process_holder: ProcessHolder
) -> None:
    for project in ("project-a", "project-b"):
        hold_lock(process_holder, tmp_path, repo_lock(two_project_root, project), op=f"wake-chain:{project}")

    script = "take project-a; take project-a; take project-b"
    result = run_wake(two_project_root, tmp_path, script, LOCK_WAIT_SECONDS="7")

    attempts = result.stdout.split("taken=1\n")[:3]
    assert [sum(map(int, re.findall(r"^pause=(\d+)$", text, re.M))) for text in attempts] == [7, 0, 7]


@pytest.fixture
def ready_task(two_project_root: pathlib.Path) -> pathlib.Path:
    """The status file of the BACKLOG task in project-a's cm queue."""
    tasks = two_project_root / "projects/project-a/tasks"
    (tasks / "queues/cm_backlog.md").write_text(f"# CM Backlog\n\n- [ ] {TASK} — Release\n", encoding="utf-8")
    status = tasks / TASK / "status.md"
    status.parent.mkdir()
    status.write_text("# Status\n\n## State\nBACKLOG\n\n## Summary\nnone\n", encoding="utf-8")
    return status


@pytest.mark.rule("LOCK-06")
@pytest.mark.parametrize(
    ("firings", "after_each"),
    [("3", ["nobody", "nobody", f"cm {TASK}", f"cm {TASK}"]), ("0", ["nobody"] * 4)],
    ids=["third-deferral", "guard-off"],
)
def test_a_role_that_keeps_losing_the_lock_goes_before_pm_discovery(
    two_project_root: pathlib.Path,
    tmp_path: pathlib.Path,
    ready_task: pathlib.Path,
    firings: str,
    after_each: list[str],
) -> None:
    before = ready_task.read_bytes()

    result = run_wake(
        two_project_root,
        tmp_path,
        "for firing in 1 2 3 4; do wlw_starvation_note_deferral project-a; starved; done",
        LOCK_STARVATION_FIRINGS=firings,
    )

    assert _said(result, "first") == [f"first={who}" for who in after_each]
    assert ready_task.read_bytes() == before


@pytest.mark.rule("LOCK-06")
def test_pm_discovery_resumes_once_the_losing_roles_task_runs(
    two_project_root: pathlib.Path, tmp_path: pathlib.Path, ready_task: pathlib.Path
) -> None:
    result = run_wake(
        two_project_root,
        tmp_path,
        """
for firing in 1 2 3; do wlw_starvation_note_deferral project-a; done; starved
sed -i 's/^BACKLOG$/WORKING/' "$STATUS"; starved
""",
        STATUS=str(ready_task),
    )

    assert _said(result, "first") == [f"first=cm {TASK}", "first=nobody"]


@pytest.mark.rule("LOCK-06")
def test_the_deferral_count_starts_over_when_the_role_takes_the_lock(
    two_project_root: pathlib.Path, tmp_path: pathlib.Path, ready_task: pathlib.Path
) -> None:
    result = run_wake(
        two_project_root,
        tmp_path,
        """
lose() { wlw_starvation_note_deferral project-a; }
lose; lose; lose; starved
wlw_starvation_note_acquired project-a; starved
lose; lose; starved
lose; starved
""",
    )

    assert _said(result, "first") == [f"first=cm {TASK}", "first=nobody", "first=nobody", f"first=cm {TASK}"]


needs_file_permissions = pytest.mark.skipif(os.geteuid() == 0, reason="root can write a folder whatever its mode")


@pytest.fixture
def unwritable_locks(two_project_root: pathlib.Path):
    """The kanban root's ``locks/`` folder, not writable for the length of the test."""
    locks = two_project_root / "locks"
    locks.chmod(0o555)
    yield locks
    locks.chmod(0o755)


@needs_file_permissions
@pytest.mark.rule("LOCK-08")
def test_an_unwritable_locks_folder_is_reported_once_in_the_inbox_and_not_as_contention(
    two_project_root: pathlib.Path, tmp_path: pathlib.Path, unwritable_locks: pathlib.Path
) -> None:
    result = run_wake(
        two_project_root, tmp_path, "take project-a; AGENT=tester; take project-a", LOCK_WAIT_SECONDS="30"
    )

    assert _said(result, "pause", "taken") == ["taken=2", "taken=2"]
    inbox = (two_project_root / "projects/project-a/operator-inbox.md").read_text(encoding="utf-8")
    assert inbox.count("### INBOX-") == 1
    assert str(unwritable_locks) in inbox
    assert "contended" not in re.findall(r"^error:\s+\S+\.(\w+)$", result.stderr, re.M)


@needs_file_permissions
@pytest.mark.rule("LOCK-08")
def test_the_log_says_so_when_the_inbox_entry_cannot_be_written_either(
    two_project_root: pathlib.Path, tmp_path: pathlib.Path, unwritable_locks: pathlib.Path
) -> None:
    inbox = two_project_root / "projects/project-a/operator-inbox.md"
    inbox.mkdir()

    result = run_wake(two_project_root, tmp_path, "take project-a")

    assert _said(result, "taken") == ["taken=2"]
    log = (tmp_path / "wake.log").read_text(encoding="utf-8").splitlines()
    assert any(str(unwritable_locks) in line for line in log), log
    assert any(str(inbox) in line for line in log), log
