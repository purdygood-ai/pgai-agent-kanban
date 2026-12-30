"""Tests of tests/fixtures/session_guard.py."""

from __future__ import annotations

import os
import uuid

import pytest

from tests.fixtures import session_guard
from tests.fixtures.deadline_wait import wait_until
from tests.fixtures.process_holder import ProcessHolder
from tests.fixtures.process_liveness import is_alive
from tests.fixtures.session_guard import EXIT_CLEAN, EXIT_SURVIVORS, guarded_processes, kill_marked

pytestmark = pytest.mark.rule("TEST-32")


def test_killing_by_marker_ends_each_marked_process_and_no_other(process_holder: ProcessHolder):
    marker = f"PGAI_TEST_KILL_MARKED_{uuid.uuid4().hex[:12]}=1"
    marked_env = {**os.environ, marker.split("=")[0]: "1"}
    marked = process_holder.start(env=marked_env)
    left_its_session = process_holder.start(["bash", "-c", "setsid -f cat; read -r _"], env=marked_env)
    wait_until(lambda: len(guarded_processes(marker)) == 3, limit=5, what="three marked processes")
    unmarked = process_holder.start()

    assert kill_marked(marker, stall_seconds=5) == EXIT_CLEAN

    assert guarded_processes(marker) == []
    assert not is_alive(marked.pid)
    assert not is_alive(left_its_session.pid)
    assert is_alive(unmarked.pid)


def test_survivors_that_stop_changing_are_reported_not_waited_on(monkeypatch: pytest.MonkeyPatch):
    signalled: list[int] = []
    monkeypatch.setattr(session_guard, "guarded_processes", lambda *_: [4194999])
    monkeypatch.setattr(session_guard.os, "kill", lambda pid, _signal: signalled.append(pid))

    assert kill_marked("PGAI_TEST_KILL_MARKED_stuck=1", stall_seconds=0.2) == EXIT_SURVIVORS
    assert set(signalled) == {4194999}
