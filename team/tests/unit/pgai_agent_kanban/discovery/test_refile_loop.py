"""Tests of pgai_agent_kanban/discovery/refile_loop.py: one live record per defect."""

from __future__ import annotations

import io
import pathlib

import pytest

from pgai_agent_kanban.discovery.refile_loop import close_refile_duplicates
from tests.fixtures.discovery_lane import section

pytestmark = pytest.mark.rule("DISC-11")


@pytest.fixture
def bugs_dir(two_project_root: pathlib.Path) -> pathlib.Path:
    folder = two_project_root / "projects/project-a/bugs"
    folder.mkdir(exist_ok=True)
    return folder


def _bug(
    bugs_dir: pathlib.Path, number: int, slug: str, *, status: str = "open", symptom: str = "It fails."
) -> pathlib.Path:
    path = bugs_dir / f"BUG-{number:04d}-{slug}.md"
    path.write_text(f"# Bug\n\n## Status\n{status}\n\n## Symptom\n{symptom}\n", encoding="utf-8")
    return path


def _statuses(*bugs: pathlib.Path) -> list[str]:
    return [section(bug, "Status") for bug in bugs]


@pytest.mark.parametrize(
    ("slug", "symptom"),
    [
        ("refiled-lock-leak", "It fails."),
        ("lock-leak-second", "It fails."),
        ("lock-leak-3rd", "It fails."),
        ("lock-leak-3", "It fails."),
        ("worker-hangs", "This is the same defect as BUG-0003."),
    ],
    ids=["re-file word", "ordinal word", "ordinal number", "trailing counter", "body cites the bug"],
)
def test_a_refiled_bug_is_closed_as_a_duplicate_of_the_lowest_number(bugs_dir, slug, symptom):
    kept = _bug(bugs_dir, 3, "lock-leak")
    refiled = _bug(bugs_dir, 12, slug, symptom=symptom)

    close_refile_duplicates(bugs_dir, err=io.StringIO())

    assert _statuses(kept, refiled) == ["open", "duplicate"]
    assert "BUG-0003" in section(refiled, "Close Note")


def test_the_lowest_running_bug_is_kept_and_no_running_bug_is_closed(bugs_dir):
    first = _bug(bugs_dir, 1, "lock-leak")
    kept = _bug(bugs_dir, 2, "lock-leak-again", status="running")
    also_running = _bug(bugs_dir, 3, "lock-leak-repeated", status="running")
    parked = _bug(bugs_dir, 4, "lock-leak-refiled", status="needs-operator")

    close_refile_duplicates(bugs_dir, err=io.StringIO())

    assert _statuses(first, kept, also_running, parked) == ["duplicate", "running", "running", "duplicate"]
    assert all("BUG-0002" in section(bug, "Close Note") for bug in (first, parked))


def test_a_closed_bug_does_not_take_the_place_of_the_live_record(bugs_dir):
    fixed = _bug(bugs_dir, 1, "lock-leak", status="done")
    kept = _bug(bugs_dir, 2, "lock-leak-again")
    refiled = _bug(bugs_dir, 3, "lock-leak-third")

    close_refile_duplicates(bugs_dir, err=io.StringIO())

    assert _statuses(fixed, kept, refiled) == ["done", "open", "duplicate"]


@pytest.mark.parametrize(
    ("slug", "other_slug", "symptom"),
    [
        ("lock-leak-on-start", "lock-leak-on-stop", "It fails."),
        ("pane-shows-3-columns", "pane-shows-4-columns", "It fails."),
        ("lock-leak-2", "lock-leak-3", "It fails."),
        ("lock-leak", "another-lock-leak", "It fails."),
        ("lock-leak", "worker-hangs", "Seen while BUG-0001 is still open."),
    ],
    ids=["real word", "number inside", "two counters", "count word that is no marker", "passing mention"],
)
def test_bugs_that_name_two_defects_both_stay_open(bugs_dir, slug, other_slug, symptom):
    bugs = _bug(bugs_dir, 1, slug), _bug(bugs_dir, 2, other_slug, symptom=symptom)

    close_refile_duplicates(bugs_dir, err=io.StringIO())

    assert _statuses(*bugs) == ["open", "open"]
