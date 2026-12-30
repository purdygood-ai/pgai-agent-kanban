"""Tests of tests/fixtures/repo_wake_lock.py."""

from __future__ import annotations

import pathlib

import pytest

from tests.fixtures.process_holder import ProcessHolder
from tests.fixtures.repo_wake_lock import hold_lock, repo_lock, run_wake

pytestmark = pytest.mark.rule("TEST-29")


def test_a_held_lock_names_its_live_holder(tmp_path: pathlib.Path, process_holder: ProcessHolder):
    lock = tmp_path / "locks/some.lock"

    owner = hold_lock(process_holder, tmp_path, lock, holder="coder", op="an-operation", task="TASK-1")

    assert owner.poll() is None
    record = lock.read_text(encoding="utf-8").splitlines()
    assert {"holder=coder", f"pid={owner.pid}", "op=an-operation", "task=TASK-1"} <= set(record)


@pytest.mark.parametrize("held", [False, True], ids=["free", "held"])
def test_a_wake_takes_a_free_repo_lock_and_not_a_held_one(two_project_root, tmp_path, process_holder, held: bool):
    if held:
        hold_lock(process_holder, tmp_path, repo_lock(two_project_root))

    result = run_wake(two_project_root, tmp_path, "take project-a", LOCK_WAIT_SECONDS="0")

    assert ("taken=0" in result.stdout.splitlines()) is not held


def test_a_wakes_clock_moves_by_its_pauses_and_its_log_goes_to_the_named_file(two_project_root, tmp_path):
    script = 'after_pause() { echo "clock=$NOW"; }; pgai_lock_wait_pause 5; log "a line"'

    result = run_wake(two_project_root, tmp_path, script)

    assert result.stdout.splitlines()[:2] == ["pause=5", "clock=1000005"]
    assert "a line" in (tmp_path / "wake.log").read_text(encoding="utf-8")
