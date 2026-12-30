"""Tests of tests/fixtures/open_rc.py."""

from __future__ import annotations

import json

import pytest

from tests.fixtures.open_rc import open_rc as open_rc  # the fixture

pytestmark = pytest.mark.rule("TEST-29")


def test_the_rc_is_open_in_the_fields_the_branches_and_the_record(open_rc):
    assert open_rc.fields()["Active RC"] == "v1.1.0"
    assert "none" not in open_rc.fields().values()
    assert open_rc.branches() == ("ai_rc/v1.1.0", "ai_rc/v1.1.0")
    assert json.loads(open_rc.record.read_text(encoding="utf-8"))["outcome"] == "in_progress"
    assert open_rc.archived() == []


def test_the_snapshot_changes_when_one_place_of_the_rc_is_cleared(open_rc):
    before = open_rc.snapshot()
    assert open_rc.snapshot() == before
    open_rc.repo.git("push", "-q", "origin", "--delete", "ai_rc/v1.1.0")
    assert open_rc.branches() == ("ai_rc/v1.1.0", "")
    assert open_rc.snapshot() != before
