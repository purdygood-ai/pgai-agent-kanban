"""Tests of tests/fixtures/plan_lane.py."""

from __future__ import annotations

import pytest

from tests.fixtures.plan_lane import Lane, release_plan, work
from tests.fixtures.plan_lane import lane as lane  # the fixture

pytestmark = pytest.mark.rule("TEST-29")


def test_an_accepted_plan_is_read_back_as_tickets_by_slug(lane: Lane):
    tickets = lane.materialize(release_plan(work(1, "add-login", goal="Add the login page.")))
    ticket = tickets["add-login"]
    assert ticket.folder.is_relative_to(lane.tasks)
    assert ticket.section("Goal") == "Add the login page."
    assert ticket.id in [task_id for ids in lane.queued().values() for task_id in ids]


def test_a_refused_plan_gives_its_exit_status_and_its_message(lane: Lane):
    before = lane.snapshot()
    code, stderr = lane.run(release_plan(work(1, "add-login", role="DESIGNER")))
    assert code == 1
    assert "DESIGNER" in stderr
    assert lane.snapshot() == before
