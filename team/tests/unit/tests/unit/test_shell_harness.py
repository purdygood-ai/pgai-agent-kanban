"""Tests of tests/unit/shell_harness.py."""

from __future__ import annotations

import os
import pathlib
import shlex
import subprocess

import pytest

from tests.fixtures.deadline_wait import wait_until
from tests.fixtures.session_guard import guarded_processes, kill_marked
from tests.unit import shell_harness
from tests.unit.shell_harness import run_bash, run_bash_marker

pytestmark = pytest.mark.rule("TEST-31")


@pytest.fixture
def marker(tmp_path: pathlib.Path):
    """The marker of the test's scripts; whatever still carries it is ended at teardown."""
    entry = run_bash_marker(tmp_path)
    try:
        yield entry
    finally:
        kill_marked(entry, stall_seconds=5)


@pytest.mark.parametrize(
    "script",
    ['x="$(sleep 300 || true)"', 'x="$(setsid sleep 300 || true)"', "setsid sleep 300"],
    ids=["a-subshell", "a-setsid-child-of-a-subshell", "a-setsid-child"],
)
def test_a_script_whose_time_limit_fires_raises_and_leaves_no_process(tmp_path, marker: str, script: str):
    with pytest.raises(subprocess.TimeoutExpired):
        run_bash(tmp_path, script, timeout=1)

    assert guarded_processes(marker) == []


def test_a_script_stopped_by_another_exception_raises_it_and_leaves_no_process(
    tmp_path, marker: str, monkeypatch: pytest.MonkeyPatch
):
    ready = tmp_path / "ready"

    def stopped(self, *args, **kwargs):
        wait_until(ready.exists, limit=5, what="the script's subshell")
        raise RuntimeError("stopped while the script runs")

    monkeypatch.setattr(subprocess.Popen, "communicate", stopped)

    with pytest.raises(RuntimeError, match="stopped while the script runs"):
        run_bash(tmp_path, f'x="$(touch {ready}; sleep 300 || true)"', timeout=30)

    assert guarded_processes(marker) == []


def test_every_process_of_a_script_carries_its_marker(tmp_path, marker: str):
    # Read with a builtin: a file of /proc/<pid> opened before an exec reads empty after it.
    entries = 'mapfile -d "" e < /proc/"$BASHPID"/environ; printf "%s\\n" "${e[@]}"'
    script = f'echo "$({entries})"; setsid -w bash -c {shlex.quote(entries)}'

    result = run_bash(tmp_path, script)

    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines().count(marker) == 2


def test_a_script_that_ends_in_time_starts_one_process_and_ends_none(tmp_path, monkeypatch: pytest.MonkeyPatch):
    started: list[object] = []
    real_init = subprocess.Popen.__init__

    def counted(self, args, *rest, **kwargs):
        started.append(args)
        real_init(self, args, *rest, **kwargs)

    monkeypatch.setattr(subprocess.Popen, "__init__", counted)
    ended: list[str] = []
    monkeypatch.setattr(shell_harness, "kill_marked", lambda entry, **_: ended.append(entry))

    result = run_bash(tmp_path, "exit 3")

    assert result.returncode == 3
    assert started == [["bash", "-c", "exit 3"]]
    assert ended == []


@pytest.mark.parametrize("base_env", [None, {"PATH": "/usr/bin:/bin", "HOME": "/nonexistent"}], ids=["inherited", "given"])
def test_two_calls_of_one_test_get_the_same_environment(tmp_path, base_env):
    first = run_bash(tmp_path, "env -0", base_env=base_env)
    second = run_bash(tmp_path, "env -0", base_env=base_env)

    assert first.stdout == second.stdout
    assert run_bash_marker(tmp_path) in first.stdout.split("\0")


def test_the_script_runs_in_the_process_group_of_pytest(tmp_path):
    result = run_bash(tmp_path, "awk '{print $5, $6}' /proc/$$/stat")

    assert result.stdout.split() == [str(os.getpgrp()), str(os.getsid(0))]
