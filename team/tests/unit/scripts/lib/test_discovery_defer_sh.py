"""Tests of scripts/lib/discovery_defer.sh: which bugs wait, and what bundles the ones that waited."""

# ruff: noqa: F811 -- ``lane`` is a fixture imported by name

from __future__ import annotations

import datetime

import pytest

from tests.fixtures.discovery_lane import (
    Lane,
    bundled,
    lane,  # noqa: F401 -- the fixture
    section,
)

pytestmark = pytest.mark.rule("DISC-07")

# Exit status of Lane.run when the call found nothing to do.
NO_WORK = 9

# The filter's one read of today's date, answered with $TODAY; the rest of that command is the real one.
_FIXED_DAY = """\
eval "real_$(declare -f pp_run_ops)"
pp_run_ops() {
    [[ "${2:-}" == bug-ages ]] || { real_pp_run_ops "$@"; return; }
    PYTHONPATH="$(pp_pythonpath)" python3 -P -c '
import datetime, functools, os
from pgai_agent_kanban.discovery import items
today = datetime.date.fromisoformat(os.environ["TODAY"])
items.bug_ages = functools.partial(items.bug_ages, today=today)
items.main(["bug-ages"])'
}
"""


def _defer(lane: Lane, *, level: str = "low", **keys: str) -> None:
    """Turn deferral on at *level*, with any further [release] keys."""
    lines = {"deferred_bugs": "true", "deferred_bug_level": level} | keys
    lane.configure(release="\n".join(f"{key} = {value}" for key, value in lines.items()))


def _to_bundle(lane: Lane, today: datetime.date) -> list[str]:
    """The bug files the deferral filter gives the bug step to bundle on the day *today*, of all the filed ones."""
    bugs = sorted(str(path) for path in (lane.project / "bugs").glob("BUG-*.md"))
    result = lane.run(
        f'{{ {_FIXED_DAY}\n_disc_bug_deferral_filter demo "$BUGS"; }}',
        extra_env={"BUGS": "\n".join(bugs), "TODAY": today.isoformat()},
    )
    assert result.returncode == 0, result.stderr
    return [line.split("\t")[0] for line in result.stdout.splitlines()]


def _bundled_bugs(lane: Lane) -> list[str]:
    """What the pass bundled, after checking that exactly the bundled bugs left ``open``."""
    items = sorted(item for bundle in lane.bundles() for item in bundled(bundle))
    moved = sorted(str(bug) for bug in (lane.project / "bugs").glob("BUG-*.md") if section(bug, "Status") != "open")
    assert moved == items
    return items


@pytest.mark.parametrize("severity", [None, "urgent"], ids=["no severity line", "unknown word"])
def test_a_bug_with_an_unreadable_severity_opens_an_rc(lane, severity):
    _defer(lane, level="high")
    lane.requirement("v0.2.0-feature.md", target="v0.2.0")
    bug = lane.bug(1, severity=severity)

    result = lane.run("discovery_step_bugs demo")

    assert result.returncode == 0, result.stderr
    assert _bundled_bugs(lane) == [str(bug)]


@pytest.mark.parametrize("piggyback", ["true", "false"])
def test_a_deferred_bug_rides_beside_one_above_the_level_only_with_piggyback_on(lane, piggyback):
    _defer(lane, level="medium", defer_piggyback=piggyback)
    held, above = lane.bug(1, severity="medium"), lane.bug(2, severity="high")

    result = lane.run("discovery_step_bugs demo")

    assert result.returncode == 0, result.stderr
    expected = [held, above] if piggyback == "true" else [above]
    assert _bundled_bugs(lane) == [str(bug) for bug in expected]


@pytest.mark.parametrize(
    ("waiting", "swept"),
    [("nothing", True), ("a finished requirement", True), ("a requirement", False), ("a priority item", False)],
)
def test_deferred_bugs_are_bundled_only_when_nothing_else_waits(lane, waiting, swept):
    _defer(lane, level="medium")
    bugs = [lane.bug(1, severity="low"), lane.bug(2, severity="medium")]
    if waiting == "a priority item":
        lane.priority(1)
    elif waiting != "nothing":
        status = "done" if "finished" in waiting else "open"
        lane.requirement("v0.2.0-feature.md", target="v0.2.0", status=status)

    result = lane.run("discovery_step_bugs demo")

    assert result.returncode == (0 if swept else NO_WORK), result.stderr
    assert _bundled_bugs(lane) == ([str(bug) for bug in bugs] if swept else [])


def test_an_exceeded_bound_bundles_every_deferred_bug_while_a_requirement_waits(lane):
    _defer(lane, deferred_max_count="1")
    lane.requirement("v0.2.0-feature.md", target="v0.2.0")
    bugs = [lane.bug(1, severity="low"), lane.bug(2, severity="low")]

    result = lane.run("discovery_step_bugs demo")

    assert result.returncode == 0, result.stderr
    assert _bundled_bugs(lane) == [str(bug) for bug in bugs]


@pytest.mark.parametrize(
    ("bound", "oldest", "fires"),
    [
        ({"deferred_max_count": "2"}, 1, False),
        ({"deferred_max_age_days": "30"}, 30, False),
        ({"deferred_max_age_days": "30"}, 31, True),
        ({"deferred_max_age_days": "30"}, None, False),
    ],
    ids=["count at the bound", "age at the bound", "one day older", "no date"],
)
def test_a_bound_lets_the_deferred_bugs_go_only_once_it_is_exceeded(lane, fixed_clock, bound, oldest, fires):
    _defer(lane, **bound)
    lane.requirement("v0.2.0-feature.md", target="v0.2.0")
    today = fixed_clock.now.date()
    dates = [None if days is None else (today - datetime.timedelta(days=days)).isoformat() for days in (oldest, 1)]
    bugs = [lane.bug(number, severity="low", date=date) for number, date in enumerate(dates, start=1)]

    assert _to_bundle(lane, today) == ([str(bug) for bug in bugs] if fires else [])


def test_the_oldest_deferred_bug_fires_the_age_bound_wherever_it_is_listed(lane, fixed_clock):
    _defer(lane, deferred_max_age_days="30")
    lane.requirement("v0.2.0-feature.md", target="v0.2.0")
    today = fixed_clock.now.date()
    bugs = [
        lane.bug(number, severity="low", date=(today - datetime.timedelta(days=days)).isoformat())
        for number, days in ((1, 1), (2, 31), (3, 2))
    ]

    assert _to_bundle(lane, today) == [str(bug) for bug in bugs]


def test_an_exceeded_bound_adds_no_deferred_bug_to_one_above_the_level_with_piggyback_off(lane, fixed_clock):
    today = fixed_clock.now.date()
    _defer(lane, defer_piggyback="false", deferred_max_count="1", deferred_max_age_days="30")
    for number in (1, 2):
        lane.bug(number, severity="low", date=(today - datetime.timedelta(days=60)).isoformat())
    above = lane.bug(3, severity="high")

    assert _to_bundle(lane, today) == [str(above)]


@pytest.mark.parametrize(("key", "value"), [("deferred_max_count", "five"), ("deferred_max_age_days", "2.5")])
def test_a_bound_that_is_no_whole_number_bundles_nothing_and_is_named(lane, key, value):
    _defer(lane, **{key: value})
    lane.bug(1, severity="high")
    lane.bug(2, severity="low")

    result = lane.run("discovery_step_bugs demo")

    assert result.returncode == NO_WORK, result.stderr
    assert _bundled_bugs(lane) == []
    assert f"defer_posture.invalid_{key}" in result.stderr
    assert value in result.stderr
    assert str(lane.project / "project.cfg") in result.stderr
