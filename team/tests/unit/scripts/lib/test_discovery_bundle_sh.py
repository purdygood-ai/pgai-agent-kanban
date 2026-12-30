"""Tests of scripts/lib/discovery_bundle.sh: the scan for requirements that never shipped."""

# ruff: noqa: F811 -- ``lane`` is a fixture imported by name

from __future__ import annotations

import pathlib

import pytest

from tests.fixtures.discovery_lane import lane  # noqa: F401 -- the fixture

_LIB = pathlib.Path(__file__).resolve().parents[4] / "scripts" / "lib"


@pytest.mark.rule("INTAKE-07")
def test_only_a_requirement_at_or_below_the_live_version_without_release_notes_is_stale(lane):
    # The project's last release is v0.1.1.
    for name in (
        "v0.1.0-below-live.md",
        "v0.1.1-at-live.md",
        "v0.1.2-queued.md",
        "v0.0.8-shipped.md",
        "v0.0.7-bugfix-bundle-20260110.md",
        "v0.0.6-priority-bundle-20260110.md",
    ):
        lane.requirement(name)
    notes = lane.project / "release-notes"
    notes.mkdir()
    # Notes of a version that only starts with the same characters are not the file's own.
    for name in ("v0.0.8.md", "v0.1.10.md"):
        (notes / name).write_text("# Notes\n", encoding="utf-8")

    result = lane.run(f"source {_LIB}/semver.sh && discovery_scan_stale_requirements demo")

    assert result.returncode == 0, result.stderr
    listed = [line.split("\t")[:3] for line in result.stdout.splitlines()]
    assert sorted(listed) == [
        ["v0.1.0-below-live.md", "v0.1.0", "v0.1.1"],
        ["v0.1.1-at-live.md", "v0.1.1", "v0.1.1"],
    ]
