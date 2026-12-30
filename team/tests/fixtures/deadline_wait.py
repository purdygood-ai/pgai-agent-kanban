"""
deadline_wait.py
================
The one wait of the unit suite: poll a condition, return as soon as it
holds, fail the test at a stated limit. It replaces every fixed sleep.

    from tests.fixtures.deadline_wait import wait_until

    wait_until(lambda: marker.exists(), what="the marker file")
    pid = wait_until(lambda: pid_file.read_text().strip(), limit=3, what="the pid")

A test that drives a slow real process for longer than a few seconds uses
``wait_while_progressing`` (process_progress.py), which ends on a stall
rather than on a limit.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import TypeVar

import pytest

T = TypeVar("T")

#: Seconds a wait lasts at most when the caller names no limit.
DEFAULT_LIMIT_SECONDS = 5.0
_POLL_SECONDS = 0.02


def wait_until(condition: Callable[[], T], *, limit: float = DEFAULT_LIMIT_SECONDS, what: str = "the condition") -> T:
    """Return the first true value *condition* gives; fail the test, naming
    *what*, when none came within *limit* seconds.

    A condition that already holds returns without a wait. The condition is
    asked once more at the limit, so a loaded host cannot skip the last look.
    """
    deadline = time.monotonic() + limit
    while True:
        last_look = time.monotonic() >= deadline
        value = condition()
        if value:
            return value
        if last_look:
            pytest.fail(f"{what} did not hold within {limit:g}s (last value: {value!r})")
        time.sleep(_POLL_SECONDS)
