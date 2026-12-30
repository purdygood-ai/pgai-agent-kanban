"""Tests of scripts/lib/cm/release_ship_posture.sh: how the ship posture answers a ship-policy stop."""

from __future__ import annotations

import pathlib

import pytest

from pgai_agent_kanban.ops.context import OpsContext
from pgai_agent_kanban.overwatch.inbox import list_open
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.fixtures.ship_policy_sandbox import (
    KEY_T2,
    KEY_T3,
    KEY_T8,
    PROJECT,
    VERSION,
    build_lane,
    run_ship_policy,
    section,
)
from tests.unit.shell_harness import run_bash

STOPS = [("trigger-2", "2", KEY_T2), ("trigger-3", "3", KEY_T3), ("trigger-8", "8", KEY_T8)]
APPEND = "cm_release_append_auto_ship_events"
EVENT = "## Auto-Ship Event"


def _posture(tmp_path: pathlib.Path, script: str):
    return run_bash(
        tmp_path,
        f"set -euo pipefail; source scripts/lib/cm/release_ship_posture.sh; {script}",
        base_env=build_scrubbed_env(home_dir=tmp_path),
    )


@pytest.mark.rule("SHIP-08")
@pytest.mark.parametrize(("lane_kind", "trigger", "key"), STOPS)
def test_under_always_the_stop_ships_and_is_recorded_once(
    tmp_path: pathlib.Path, lane_kind: str, trigger: str, key: str
):
    lane = build_lane(tmp_path, lane_kind, "always", writer_notes=True)
    release_state = lane.project_root / "release-state.md"

    # The close stage appends the events; a resumed close asks a second time.
    result = run_ship_policy(tmp_path, lane, after=f"{APPEND}\n{APPEND}")

    assert result.returncode == 0, result.stderr
    assert not lane.halt_file.exists()
    events = release_state.read_text(encoding="utf-8").split(EVENT)[1:]
    assert len(events) == 1
    assert {f"Version: {VERSION}", f"Trigger: {trigger}", f"Error Key: {key}", "Ship Posture: always"} <= set(
        events[0].splitlines()
    )
    notes = lane.notes_file.read_text(encoding="utf-8")
    assert section(notes, "Status") == ("FUNCTIONAL" if trigger == "8" else "NON-FUNCTIONAL")
    line = f"Auto-shipped under ship_posture=always (would have halted: trigger {trigger} — {key})"
    assert section(notes, "Known Issues").splitlines().count(line) == 1


@pytest.mark.rule("SHIP-08")
@pytest.mark.parametrize(("lane_kind", "trigger", "key"), STOPS)
def test_under_matrix_the_stop_halts(tmp_path: pathlib.Path, lane_kind: str, trigger: str, key: str):
    lane = build_lane(tmp_path, lane_kind, "matrix")
    result = run_ship_policy(tmp_path, lane, after=APPEND)
    assert result.returncode == 1
    header = lane.halt_file.read_text(encoding="utf-8").splitlines()
    assert {f"# halt-reason: {key}", f"# halt-trigger: {trigger}"} <= set(header)
    assert EVENT not in (lane.project_root / "release-state.md").read_text(encoding="utf-8")


@pytest.mark.rule("SHIP-08")
def test_a_release_that_halts_after_the_ship_policy_leaves_no_event(tmp_path: pathlib.Path):
    lane = build_lane(tmp_path, "trigger-2", "always")
    result = run_ship_policy(
        tmp_path, lane, after=f'cm_halt "cm-release.trigger-11.fidelity-gate" "main differs" "look at main"\n{APPEND}'
    )
    assert result.returncode == 1
    assert lane.halt_file.exists()
    assert EVENT not in (lane.project_root / "release-state.md").read_text(encoding="utf-8")


@pytest.mark.rule("SHIP-08")
def test_always_passes_no_other_trigger(tmp_path: pathlib.Path):
    result = _posture(
        tmp_path,
        "for t in 1 2 3 4 5 5b 6 7 8 9 10 11 none; do ! cm_ship_posture_passes always $t || echo $t; done",
    )
    assert result.stdout.split() == ["2", "3", "8"]


@pytest.mark.rule("SHIP-08")
def test_a_posture_resolver_that_fails_reads_matrix(tmp_path: pathlib.Path):
    result = _posture(
        tmp_path,
        'pp_ship_posture() { echo always; return 1; }; PROJECT_NAME=demo; cm_ship_posture_read; echo "$_SHIP_POSTURE"',
    )
    assert (result.returncode, result.stdout) == (0, "matrix\n")


@pytest.mark.rule("SHIP-09")
def test_under_always_the_pattern_files_one_bug_and_later_releases_cite_it(tmp_path: pathlib.Path):
    lane = build_lane(tmp_path, "trigger-8", "always")
    bugs = lane.project_root / "bugs"

    first = run_ship_policy(tmp_path, lane, after=APPEND)
    filed = sorted(bugs.glob("BUG-*.md"))
    # A later release over the same three releases, with no record of its own yet.
    (lane.project_root / "release-state.md").write_text(
        f"# Release State\n\n## Active RC\n{VERSION}\n", encoding="utf-8"
    )
    second = run_ship_policy(tmp_path, lane, after=APPEND)

    assert (first.returncode, second.returncode) == (0, 0)
    assert not lane.halt_file.exists()
    assert len(filed) == 1
    text = filed[0].read_text(encoding="utf-8")
    assert all(version in text for version in ("v1.1.0", "v1.2.0", "v1.3.0"))
    assert sorted(bugs.glob("BUG-*.md")) == filed
    bug_id = "-".join(filed[0].stem.split("-")[:2])
    assert f"Filed Bug: {bug_id}" in (lane.project_root / "release-state.md").read_text(encoding="utf-8")


@pytest.mark.rule("SHIP-08")
def test_an_absent_posture_ships_as_matrix_and_leaves_one_inbox_entry(tmp_path: pathlib.Path):
    lane = build_lane(tmp_path, "pass", None)

    result = run_ship_policy(tmp_path, lane, after='printf "\\nposture=%s\\n" "$_SHIP_POSTURE"')

    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines()[-1] == "posture=matrix"
    (entry,) = list_open(OpsContext(lane.root), PROJECT)
    assert "ship_posture" in entry.question


@pytest.mark.rule("SHIP-08")
def test_under_always_two_stops_of_one_release_are_each_recorded(tmp_path: pathlib.Path):
    lane = build_lane(tmp_path, "trigger-2", "always", writer_notes=True)
    for earlier in ("v1.1.0", "v1.2.0", "v1.3.0"):
        notes = lane.repo / "release-notes" / f"{earlier}.md"
        notes.write_text("# Notes\n\n## Status\nNON-FUNCTIONAL\n", encoding="utf-8")

    result = run_ship_policy(tmp_path, lane, after=APPEND)

    assert result.returncode == 0, result.stderr
    events = (lane.project_root / "release-state.md").read_text(encoding="utf-8").split(EVENT)[1:]
    assert len(events) == 2
    recorded = {line for event in events for line in event.splitlines() if line.startswith("Error Key: ")}
    assert recorded == {f"Error Key: {KEY_T2}", f"Error Key: {KEY_T8}"}
    known = section(lane.notes_file.read_text(encoding="utf-8"), "Known Issues")
    assert (known.count(KEY_T2), known.count(KEY_T8)) == (1, 1)
