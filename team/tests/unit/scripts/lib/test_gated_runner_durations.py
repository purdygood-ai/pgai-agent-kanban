"""Tests of scripts/lib/gated_runner_durations.py: the slowest-tests record and the reports it is made from."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from scripts.lib import gated_runner_durations as durations


def _report(path: Path, seconds: dict[str, float]) -> str:
    """Write a lane's JUnit report: test name -> its seconds; the report's path."""
    cases = "".join(
        f'<testcase classname="tests.unit.test_a" name="{name}" time="{time}"/>' for name, time in seconds.items()
    )
    total = sum(seconds.values())
    text = f'<testsuites><testsuite tests="{len(seconds)}" time="{total}">{cases}</testsuite></testsuites>'
    path.write_text(text, encoding="utf-8")
    return str(path)


def _record(out: Path, *reports: str) -> dict:
    assert durations.main(["record", "--suite", "unit", "--out", str(out), *reports]) == 0
    return json.loads(out.read_text(encoding="utf-8"))


@pytest.mark.rule("TEST-08")
@pytest.mark.parametrize(
    "text",
    [
        pytest.param(None, id="no-report"),
        pytest.param("", id="empty-report"),
        pytest.param('<testsuites><testsuite tests="9" time="9"><testcase name="x" time="9"/>', id="cut-short"),
    ],
)
def test_a_lane_without_a_readable_report_is_skipped_and_the_other_lane_recorded(tmp_path, text):
    unreadable = tmp_path / "unit-parallel.xml"
    if text is not None:
        unreadable.write_text(text, encoding="utf-8")
    serial = _report(tmp_path / "unit-serial.xml", {"test_slow": 2.5, "test_quick": 0.5})
    record = _record(tmp_path / "out.json", str(unreadable), serial)
    assert record["tests"] == [{"test": "tests.unit.test_a::test_slow", "seconds": 2.5}]
    assert (record["test_count"], record["total_seconds"]) == (2, 3.0)


@pytest.mark.rule("TEST-08")
def test_a_run_whose_every_lane_left_no_report_writes_no_record_and_is_no_failure(tmp_path):
    out = tmp_path / "out.json"
    assert durations.main(["record", "--suite", "unit", "--out", str(out), str(tmp_path / "gone.xml")]) == 0
    assert not out.exists()
