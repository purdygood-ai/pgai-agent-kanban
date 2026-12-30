"""Tests of scripts/lib/discovery_items.sh: which intake items a pass offers for bundling."""

# ruff: noqa: F811 -- ``lane`` is a fixture imported by name

from __future__ import annotations

import os

import pytest

from tests.fixtures.discovery_lane import (
    Lane,
    lane,  # noqa: F401 -- the fixture
    section,
    write_bundle,
)
from tests.unit.shell_harness import BashResult

_STATE_DIR = ".discovery-state"


def _tune(lane: Lane, **keys: int) -> None:
    """Write kanban.cfg with these [discovery] keys and nothing else."""
    lines = "".join(f"{key} = {value}\n" for key, value in keys.items())
    (lane.root / "kanban.cfg").write_text(f"[discovery]\n{lines}", encoding="utf-8")


def _scan(lane: Lane, *, before: str = "", extra_env: dict[str, str] | None = None) -> BashResult:
    """Scan the project's bugs as the bug step does, after the bash commands in *before*."""
    bugs, state = lane.project / "bugs", lane.project / _STATE_DIR
    find = f"_disc_find_unhandled_items '{bugs}' '' BUG- '{state}' demo"
    result = lane.run(f"{before}{find}", extra_env=extra_env)
    assert result.returncode == 0, result.stderr
    return result


# --- the settle marker --------------------------------------------------------


@pytest.mark.rule("DISC-10")
@pytest.mark.parametrize(
    ("settle_seconds", "marker_age", "held"),
    [(90, 89, True), (90, 90, False), (0, 0, False)],
    ids=["younger than the window", "window over", "window of 0"],
)
def test_an_item_is_held_only_while_its_settle_marker_is_young(lane, fixed_clock, settle_seconds, marker_age, held):
    _tune(lane, settle_seconds=settle_seconds)
    marked, other = lane.bug(1), lane.bug(2)
    written = fixed_clock.epoch - marker_age
    marker = lane.project / _STATE_DIR / "settle" / f"{marked.name}.settle"
    marker.parent.mkdir(parents=True)
    marker.write_text(f"{written}\n{marked}\n", encoding="utf-8")
    os.utime(marker, (written, written))

    result = _scan(lane, extra_env=fixed_clock.env)

    assert result.stdout.splitlines() == ([str(other)] if held else [str(marked), str(other)])


@pytest.mark.rule("DISC-10")
def test_an_item_just_reset_with_a_marker_waits_for_the_next_pass(lane, fixed_clock):
    _tune(lane, settle_seconds=60)
    bug = lane.bug(1, status="running")

    reset = f"_disc_reset_item_status_to_open '{bug}' '{lane.project / _STATE_DIR}' && "
    result = _scan(lane, before=reset, extra_env=fixed_clock.env)

    assert section(bug, "Status") == "open"
    assert result.stdout == ""


@pytest.mark.rule("DISC-10")
def test_a_file_written_this_second_is_offered_at_once(lane, fixed_clock):
    _tune(lane, settle_seconds=60)
    bug = lane.bug(1)
    os.utime(bug, (fixed_clock.epoch, fixed_clock.epoch))

    # The second scan shows that the first one wrote no marker either.
    for _pass in range(2):
        assert _scan(lane, extra_env=fixed_clock.env).stdout.splitlines() == [str(bug)]


# --- malformed names and shared numbers ---------------------------------------


@pytest.mark.rule("DISC-10")
@pytest.mark.parametrize(
    "name",
    [
        pytest.param("BUG-7-short-number.md", id="plain"),
        pytest.param("BUG-0007-lock-leak (1).md", id="parentheses"),
        pytest.param("BUG-0007-lock-leak[1].md", id="bracket"),
        pytest.param("BUG-0007-lock+leak*.md", id="plus-and-star"),
    ],
)
def test_a_malformed_name_is_quarantined_at_the_rejection_threshold(lane, name):
    _tune(lane, reject_threshold=2)
    good = lane.bug(1)
    malformed = lane.project / "bugs" / name
    malformed.write_text("# Bug\n\n## Status\nopen\n", encoding="utf-8")
    rejected = lane.project / "rejected" / name

    assert _scan(lane).stdout.splitlines() == [str(good)]
    assert malformed.exists() and not rejected.exists()

    assert _scan(lane).stdout.splitlines() == [str(good)]
    assert not malformed.exists()
    assert rejected.read_text(encoding="utf-8") == "# Bug\n\n## Status\nopen\n"


@pytest.mark.rule("DISC-10")
def test_a_rejection_count_is_read_from_the_row_of_exactly_that_name_and_other_rows_are_kept(lane):
    _tune(lane, reject_threshold=3)
    name = "BUG-0007-lock-leak (1).md"
    malformed = lane.project / "bugs" / name
    malformed.write_text("# Bug\n\n## Status\nopen\n", encoding="utf-8")
    state = lane.project / _STATE_DIR / "rejected-counts.tsv"
    state.parent.mkdir(parents=True)
    others = f"{name}.old\t2\t2026-01-01T00:00:00+00:00\tmalformed\nBUG-9-x.md\t1\t2026-01-01T00:00:00+00:00\n"
    state.write_text(others, encoding="utf-8")

    counts = []
    for _pass in range(2):
        _scan(lane)
        rows = state.read_text(encoding="utf-8").splitlines()
        counts += [row.split("\t")[1] for row in rows if row.split("\t")[0] == name]
        assert state.read_text(encoding="utf-8").startswith(others)
    third = _scan(lane)

    assert counts == ["1", "2"]
    assert f"{name}: quarantined after 3 failed parse(s)" in third.stderr
    assert state.read_text(encoding="utf-8") == others  # the moved file's row is dropped, the others kept
    assert not malformed.exists()
    assert (lane.project / "rejected" / name).is_file()
    assert (lane.project / "rejected" / f"{name}.reason").is_file()


@pytest.mark.rule("DISC-10")
def test_two_bugs_with_one_number_are_warned_about_and_both_offered(lane):
    first = lane.bug(1)
    second = first.with_name("BUG-0001-other-defect.md")
    second.write_text(first.read_text(encoding="utf-8"), encoding="utf-8")

    result = _scan(lane, before=f"_disc_check_bug_id_collisions '{first.parent}' && ")

    assert sorted(result.stdout.splitlines()) == sorted([str(first), str(second)])
    assert any("WARNING" in line and "BUG-0001" in line for line in result.stderr.splitlines())


# --- items a bundle left running ----------------------------------------------


@pytest.mark.rule("DISC-12")
def test_only_the_running_item_no_bundle_lists_is_offered_again(lane):
    orphaned, carried, in_flight = (lane.bug(number, status="running") for number in (1, 2, 3))
    write_bundle(lane, "v0.1.1-bugfix-bundle-20260101.md", carried, status="done")
    write_bundle(lane, "v0.1.2-bugfix-bundle-20260102.md", in_flight, status="running")

    assert _scan(lane).stdout.splitlines() == [str(orphaned)]


@pytest.mark.rule("DISC-12")
def test_the_pass_parks_a_carried_item_and_does_not_offer_it(lane):
    carried = lane.bug(1, status="running")
    write_bundle(lane, "v0.1.1-bugfix-bundle-20260101.md", carried, status="done")

    convert = f"_disc_convert_carried_items demo '{carried.parent}' discovery_step_bugs && "
    result = _scan(lane, before=convert)

    assert section(carried, "Status") == "needs-operator"
    assert result.stdout == ""
