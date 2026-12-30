"""Tests of tests/fixtures/deadline_wait.py."""

from __future__ import annotations

import time

import pytest

from tests.fixtures.deadline_wait import wait_until

pytestmark = pytest.mark.rule("TEST-29")


def test_a_condition_that_already_holds_returns_its_value_at_once():
    started = time.monotonic()
    assert wait_until(lambda: "ready", limit=30) == "ready"
    assert time.monotonic() - started < 1


def test_the_wait_ends_as_soon_as_the_condition_holds():
    answers = iter([None, None, "ready"])
    started = time.monotonic()
    assert wait_until(lambda: next(answers), limit=30) == "ready"
    assert time.monotonic() - started < 5


def test_the_wait_fails_at_its_limit_and_names_what_it_waited_for():
    started = time.monotonic()
    with pytest.raises(pytest.fail.Exception, match="the marker file"):
        wait_until(lambda: False, limit=0.1, what="the marker file")
    assert time.monotonic() - started >= 0.1
