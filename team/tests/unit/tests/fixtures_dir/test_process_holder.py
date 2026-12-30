"""Tests of tests/fixtures/process_holder.py."""

from __future__ import annotations

import os
import pathlib

import pytest

from tests.fixtures.deadline_wait import wait_until
from tests.fixtures.process_holder import ProcessHolder

pytestmark = pytest.mark.rule("TEST-29")


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def test_a_held_process_and_its_child_are_gone_after_teardown(tmp_path: pathlib.Path):
    holder = ProcessHolder()
    child_file = tmp_path / "child"
    try:
        proc = holder.start(
            ["bash", "-c", 'cat <&0 & echo $! > "$1.new"; mv "$1.new" "$1"; wait', "x", str(child_file)]
        )
        wait_until(child_file.exists, what="the child's pid file")
        child = int(child_file.read_text())
        assert _alive(proc.pid)
        assert _alive(child)
    finally:
        holder.end_all()
    assert not _alive(proc.pid)
    wait_until(lambda: not _alive(child), what="the end of the child")


def test_teardown_accepts_a_process_that_has_already_exited():
    holder = ProcessHolder()
    proc = holder.start(["true"])
    assert proc.wait(timeout=5) == 0
    holder.end_all()
    assert not _alive(proc.pid)


def test_the_dead_pid_belongs_to_no_process(process_holder: ProcessHolder):
    assert not _alive(process_holder.dead_pid())
