"""Tests of pgai_agent_kanban/deep_verify/schedule.py: when a scheduled deep-verify run is due."""

from __future__ import annotations

import datetime

import pytest

from pgai_agent_kanban.deep_verify import schedule

DEFAULT_WINDOW = "03:00-03:59"
IN_WINDOW = "2026-01-15T03:15:00+00:00"


def _due(
    now: str = IN_WINDOW,
    *,
    last: str | None = None,
    mode: str = "weekly",
    window: str = DEFAULT_WINDOW,
) -> bool:
    """Whether a scheduled run at *now* is due after a latest record stamped *last* (None: no record)."""
    decision = schedule.evaluate_due(
        project="demo",
        mode=mode,
        last_run_iso=last,
        now=datetime.datetime.fromisoformat(now),
        offhours_window_raw=window,
    )
    assert "demo" in decision.narration and len(decision.narration.splitlines()) == 1
    return decision.due


@pytest.mark.rule("TEST-25")
def test_a_project_never_verified_is_due_inside_the_window():
    assert _due()


@pytest.mark.rule("TEST-25")
def test_a_project_whose_schedule_is_off_is_never_due():
    assert not _due(mode="off")


@pytest.mark.rule("TEST-25")
@pytest.mark.parametrize(
    ("now", "window"),
    [
        ("2026-01-15T02:59:59+00:00", DEFAULT_WINDOW),
        ("2026-01-15T04:00:00+00:00", DEFAULT_WINDOW),
        ("2026-01-15T03:15:00+00:00", "23:30-01:00"),
        ("2026-01-15T04:00:00+00:00", ""),
    ],
    ids=[
        "before",
        "after",
        "outside an overnight window",
        "outside the default window",
    ],
)
def test_no_run_is_due_outside_the_off_hours_window(now, window):
    assert not _due(now, window=window)


@pytest.mark.rule("TEST-25")
@pytest.mark.parametrize(
    ("last", "now", "window", "due"),
    [
        (
            "2026-01-09T03:15:00+00:00",
            "2026-01-15T03:15:00+00:00",
            DEFAULT_WINDOW,
            False,
        ),
        (
            "2026-01-08T03:15:00+00:00",
            "2026-01-15T03:15:00+00:00",
            DEFAULT_WINDOW,
            True,
        ),
        (
            "2026-01-08T05:40:00+00:00",
            "2026-01-15T03:15:00+00:00",
            DEFAULT_WINDOW,
            True,
        ),
        ("2026-01-08T00:30:00+00:00", "2026-01-14T23:45:00+00:00", "23:30-01:00", True),
    ],
    ids=[
        "six days back",
        "a week back",
        "a week back, ended after the window",
        "a week back, over midnight",
    ],
)
def test_a_verified_project_is_due_again_at_the_same_slot_a_week_later(last, now, window, due):
    assert _due(now, last=last, window=window) is due


@pytest.mark.rule("TEST-25")
def test_a_latest_record_whose_time_cannot_be_read_counts_as_never_verified(capsys: pytest.CaptureFixture[str]):
    assert _due(last="last-week")
    assert not _due("2026-01-15T12:00:00+00:00", last="last-week")
    assert not _due(last="last-week", mode="off")

    assert schedule.main(["my-app", "weekly", "last-week", IN_WINDOW, ""]) == 0
    due, narration = capsys.readouterr().out.splitlines()
    assert due == "due=true" and "last-week" in narration
