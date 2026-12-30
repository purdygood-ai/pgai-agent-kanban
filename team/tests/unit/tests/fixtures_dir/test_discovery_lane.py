"""Tests of tests/fixtures/discovery_lane.py."""

# ruff: noqa: F811 -- ``lane`` is a fixture imported by name

from __future__ import annotations

import pytest

from tests.fixtures.discovery_lane import (
    bundled,
    lane,  # noqa: F401 -- the fixture
    refusals,
    section,
    write_bundle,
)

pytestmark = pytest.mark.rule("TEST-29")


def test_a_new_lane_is_an_idle_project_whose_steps_say_there_is_no_work(lane):
    assert section(lane.project / "release-state.md", "Active RC") == "none"
    assert section(lane.project / "release-state.md", "Last Released") == "v0.1.1"

    assert lane.run("_disc_chain_idle demo").returncode == 0
    assert lane.run("discovery_step_priority demo").returncode == 9


def test_a_written_bundle_lists_its_item_and_is_among_the_projects_bundles(lane):
    bug = lane.bug(1, severity=None, status="running")

    write_bundle(lane, "v0.1.2-bugfix-bundle-20260110.md", bug, status="open")

    (bundle,) = lane.bundles()
    assert bundled(bundle) == [str(bug)]
    assert (section(bundle, "Status"), section(bug, "Status")) == ("open", "running")
    assert "Severity" not in bug.read_text(encoding="utf-8")


def test_only_the_discovery_log_line_with_version_and_ceiling_is_a_refusal():
    refusal = "[2026-01-15T12:00:00+00:00] discovery: v0.1.22 is over max_patch=21"
    others = ["message: v0.1.22 is over max_patch=21", "[2026-01-15T12:00:00+00:00] discovery: v0.1.22 is next"]

    assert refusals([*others, refusal], "v0.1.22", "max_patch=21") == [refusal]


def test_the_stand_in_launcher_records_its_call_and_queues_a_ticket(lane, recording_shims):
    lane.stub_pm(recording_shims)
    requirement = lane.requirement("v0.2.0-feature.md", target="v0.2.0")

    assert lane.run("discovery_step_requirements demo").returncode == 0

    assert recording_shims.calls == [("pm-agent.sh", [str(requirement)])]
    assert "- [ ] PM-001-decompose" in (lane.project / "tasks/queues/pm_backlog.md").read_text(encoding="utf-8")
