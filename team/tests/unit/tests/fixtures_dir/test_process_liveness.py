"""Tests of tests/fixtures/process_liveness.py."""

from __future__ import annotations

import pathlib
import subprocess

import pytest

from tests.fixtures.deadline_wait import wait_until
from tests.fixtures.process_holder import ProcessHolder
from tests.fixtures.process_liveness import is_alive

pytestmark = pytest.mark.rule("TEST-29")


def test_a_held_process_is_alive_and_a_collected_one_is_not(process_holder: ProcessHolder):
    assert is_alive(process_holder.start().pid)
    assert not is_alive(process_holder.dead_pid())


def test_an_ended_process_its_parent_has_not_collected_is_not_alive():
    with subprocess.Popen(["cat"], stdin=subprocess.PIPE) as ended:
        assert is_alive(ended.pid)
        ended.stdin.close()
        wait_until(lambda: not is_alive(ended.pid), what="the end of the process")
        assert pathlib.Path(f"/proc/{ended.pid}").exists()
