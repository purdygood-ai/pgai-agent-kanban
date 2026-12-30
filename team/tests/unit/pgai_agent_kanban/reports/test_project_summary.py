"""Tests of pgai_agent_kanban/reports/project_summary.py: the age of the last release."""

from __future__ import annotations

import json
import pathlib
from datetime import UTC, datetime, timedelta

import pytest

from pgai_agent_kanban.reports.project_summary import ProjectReport, _load_release_notes, render_project_report

# A fixed clock in the evening (UTC), the hour a date-as-midnight count shows as the age.
NOW = datetime(2026, 12, 28, 19, 30, tzinfo=UTC)


def _report(tmp_path: pathlib.Path, *, notes_date: str = "", record: str | None = None) -> ProjectReport:
    """The report of a project with release notes v0.1.0 (dated *notes_date*) and per-release record *record*."""
    project = tmp_path / "projects" / "demo"
    (project / "release-notes").mkdir(parents=True)
    (project / "release-notes" / "v0.0.9.md").write_text("# Release Notes v0.0.9\n\n**Release Date:** 2026-01-02\n")
    date_line = f"**Release Date:** {notes_date}\n\n" if notes_date else ""
    (project / "release-notes" / "v0.1.0.md").write_text(f"# Release Notes v0.1.0\n\n{date_line}## Summary\nA page.\n")
    if record is not None:
        (project / "release-state").mkdir()
        (project / "release-state" / "v0.1.0.json").write_text(record, encoding="utf-8")
    return ProjectReport("demo", [], [], [], _load_release_notes(tmp_path, project), [])


def _shipped(closed_at: datetime, outcome: str = "shipped") -> str:
    return json.dumps({"rc": "v0.1.0", "outcome": outcome, "closed_at": closed_at.strftime("%Y-%m-%dT%H:%M:%SZ")})


@pytest.mark.rule("PROJ-21")
@pytest.mark.parametrize(
    ("back", "age"),
    [
        (timedelta(0), "0h ago"),
        (timedelta(hours=3), "3h ago"),
        (timedelta(hours=50), "2d ago"),
        (-timedelta(hours=2), "0h ago"),
    ],
)
def test_the_age_of_a_release_with_a_shipped_record_counts_from_its_ship_time(tmp_path, back, age):
    report = _report(tmp_path, notes_date=NOW.date().isoformat(), record=_shipped(NOW - back))

    assert report.time_since_last_release(now=NOW) == age


@pytest.mark.rule("PROJ-21")
@pytest.mark.parametrize(
    ("days_back", "age"),
    [(0, "today"), (1, "1d ago"), (2, "2d ago"), (-1, "today")],
)
def test_without_a_record_the_age_is_whole_days_of_the_local_calendar(tmp_path, days_back, age):
    local_today = NOW.astimezone().date()
    report = _report(tmp_path, notes_date=(local_today - timedelta(days=days_back)).isoformat())

    assert report.time_since_last_release(now=NOW) == age


@pytest.mark.rule("PROJ-21")
@pytest.mark.parametrize(
    "record",
    [None, "{ not json\n", _shipped(NOW, outcome="cancelled"), '{"rc": "v0.1.0", "outcome": "shipped"}', "[]"],
    ids=["absent", "unreadable", "cancelled", "no-closed-at", "not-an-object"],
)
def test_a_record_that_is_absent_unreadable_or_not_shipped_is_passed_over(tmp_path, record):
    dated = _report(tmp_path / "dated", notes_date=NOW.astimezone().date().isoformat(), record=record)
    undated = _report(tmp_path / "undated", record=record)

    assert dated.time_since_last_release(now=NOW) == "today"
    assert undated.time_since_last_release(now=NOW) == "unknown"


@pytest.mark.rule("PROJ-21")
def test_every_form_of_the_report_shows_the_same_age_and_the_dates_of_the_notes(tmp_path):
    shipped = datetime.now(tz=UTC) - timedelta(days=10, hours=1)
    report = _report(tmp_path, notes_date="2026-12-01", record=_shipped(shipped))

    overview = json.loads(render_project_report(report, fmt="json"))["overview"]
    text = render_project_report(report, fmt="text")
    markdown = render_project_report(report, fmt="md")

    assert overview["time_since_last_release"] == "10d ago"
    assert f"  {'Time since last release':<28} 10d ago" in text.splitlines()
    assert "**Time since last release:** 10d ago" in markdown.splitlines()
    assert (overview["current_version"], overview["first_release"], overview["last_shipped"]) == (
        "v0.1.0",
        "2026-01-02",
        "2026-12-01",
    )
