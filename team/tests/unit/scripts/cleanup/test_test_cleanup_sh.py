"""Tests of scripts/cleanup/test-cleanup.sh: the leaked test folders it removes, and when it leaves them."""

from __future__ import annotations

import os
import pathlib
import time

import pytest

from tests.fixtures.process_holder import ProcessHolder
from tests.fixtures.repo_wake_lock import hold_lock
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import BashResult, run_bash


def _test_cleanup(tmp_path: pathlib.Path, root: pathlib.Path, *args: str) -> BashResult:
    """Run test-cleanup.sh for the kanban *root*, its temp root and system temp folder under *tmp_path*."""
    env = build_scrubbed_env(
        home_dir=tmp_path / "home",
        extra_env={
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(root),
            "KANBAN_ROOT": str(root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp"),
            "TMPDIR": str(tmp_path / "system-temp"),
            "TMUX_TMPDIR": str(tmp_path / "no-tmux"),
            "PGAI_TEST_TMUX_ROOT": str(tmp_path / "no-tmux"),
        },
    )
    return run_bash(tmp_path, " ".join(["bash scripts/cleanup/test-cleanup.sh", *args]), base_env=env)


@pytest.mark.rule("CLEAN-18")
@pytest.mark.parametrize("holder", ["running", "ended"])
def test_a_leaked_test_folder_stays_while_a_wake_lock_is_held_by_a_running_process(
    tmp_path: pathlib.Path, process_holder: ProcessHolder, holder: str
) -> None:
    for name in ("home", "system-temp", "no-tmux"):
        (tmp_path / name).mkdir()
    root = tmp_path / "kanban"
    leaked = tmp_path / "temp/tmp.leaked"
    leaked.mkdir(parents=True)
    hour_and_more = time.time() - 2 * 3600
    os.utime(leaked, (hour_and_more, hour_and_more))
    owner = hold_lock(process_holder, tmp_path, root / "locks/repo-wake-project-a.lock", task="T-1")
    if holder == "ended":
        process_holder.end(owner)

    listed = _test_cleanup(tmp_path, root)
    removed = _test_cleanup(tmp_path, root, "--delete")

    assert (listed.returncode, removed.returncode) == (0, 0), listed.stderr + removed.stderr
    assert str(leaked) in listed.stdout
    named = f"repo-wake-project-a.lock (holder=tester pid={owner.pid} op=wake-chain:project-a task=T-1)"
    if holder == "running":
        assert named in listed.stdout and named in removed.stdout
        assert leaked.is_dir()
    else:
        assert "repo-wake-project-a.lock" not in listed.stdout + removed.stdout
        assert not leaked.exists()
