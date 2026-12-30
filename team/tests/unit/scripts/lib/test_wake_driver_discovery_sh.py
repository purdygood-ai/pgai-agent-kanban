"""Tests of ``scripts/lib/wake_driver_discovery.sh``: the one dispatch that may follow a PM's discovery.

The chain is the real one, loaded and driven by ``PmLane``. Discovery is a
stand-in: it puts the queue the test prepared in place, then does what the
test says happened meanwhile.
"""

from __future__ import annotations

import pathlib

import pytest

from tests.fixtures.chain_lane import PmLane

_FIRST = "PM-20260115-001-first"
_SECOND = "PM-20260115-002-second"


@pytest.fixture
def pm_lane(two_project_root: pathlib.Path, tmp_path: pathlib.Path) -> PmLane:
    return PmLane(two_project_root, tmp_path)


@pytest.mark.rule("WAKE-07")
def test_a_task_discovery_queued_is_processed_once_in_the_same_firing_and_the_next_one_waits(pm_lane):
    pm_lane.add_task(_FIRST, role="pm")
    second = pm_lane.add_task(_SECOND, role="pm")
    before = second.read_bytes()

    pm_lane.run_discovering()

    assert pm_lane.dispatched == [("project-a", "pm", _FIRST)]
    assert second.read_bytes() == before
    assert f"- [ ] {_SECOND}" in pm_lane.queue.read_text(encoding="utf-8")


@pytest.mark.rule("WAKE-07")
@pytest.mark.parametrize(
    "meanwhile",
    [
        pytest.param('touch "$TEAM_ROOT/HALT"', id="root HALT written"),
        pytest.param('touch "$PROJECT/HALT"', id="project HALT written"),
        pytest.param(
            r"""printf '# Release State\n\n## Active RC\nv0.2.0\n' > "$PROJECT/release-state.md" """,
            id="RC opened",
        ),
        pytest.param('rm "$PROJECT/release-state.md"; mkdir "$PROJECT/release-state.md"', id="Active RC unreadable"),
        pytest.param(r"""rm "$LOCK"; printf 'holder=tester\npid=1\n' > "$LOCK" """, id="repo lock lost"),
    ],
)
def test_a_task_discovery_queued_waits_when_a_condition_fails_meanwhile(pm_lane, meanwhile):
    status = pm_lane.add_task(_FIRST, role="pm")
    before = status.read_bytes()

    pm_lane.run_discovering(meanwhile=meanwhile)

    assert pm_lane.dispatched == []
    assert status.read_bytes() == before
    assert f"- [ ] {_FIRST}" in pm_lane.queue.read_text(encoding="utf-8")


@pytest.mark.rule("WAKE-07")
def test_a_discovery_that_left_no_backlog_task_starts_no_agent(pm_lane):
    status = pm_lane.add_task(_FIRST, role="pm", state="WAITING", needs=_SECOND)
    pm_lane.add_task(_SECOND, role="writer", state="WORKING")
    before = status.read_bytes()

    pm_lane.run_discovering()

    assert pm_lane.dispatched == []
    assert status.read_bytes() == before


@pytest.mark.rule("LOCK-05")
@pytest.mark.parametrize("owned", [True, False], ids=["still its lock", "taken over during the scan"])
def test_discovery_writes_only_under_the_lock_its_chain_still_owns(pm_lane, process_holder, owned):
    project = pm_lane.project("project-a")
    (project / "bugs").mkdir(exist_ok=True)
    bug = project / "bugs/BUG-0001-defect.md"
    bug.write_text(
        "# Bug\n\n**Date:** 2026-01-10\n**Severity:** high\n\n## Status\nopen\n\n## Symptom\nIt fails.\n",
        encoding="utf-8",
    )
    lock = pm_lane.root / "locks/repo-wake-project-a.lock"
    new_record = f"holder=tester\npid={process_holder.start().pid}\nop=wake-chain:project-a\ntask=none\n"
    (pm_lane.work / "new-record").write_text(new_record, encoding="utf-8")
    before = bug.read_bytes()

    # The real discovery runs; the lock changes hands just before the chain is asked whether it owns it.
    pm_lane.run(f"""
AGENT=pm
LOCK="$(pp_repo_lock_path project-a)"
eval "real_$(declare -f wd_discovery_confirm_repo_lock)"
wd_discovery_confirm_repo_lock() {{
  {":" if owned else 'rm "$LOCK"; cp "$WORK/new-record" "$LOCK"'}
  echo asked >> "$WORK/asked.log"
  real_wd_discovery_confirm_repo_lock "$@"
}}
run_project_chain project-a
""")

    assert (pm_lane.work / "asked.log").exists(), "discovery found nothing to write"
    assert (bug.read_bytes() != before) == owned
    assert bool(list((project / "requirements").glob("*-bundle-*.md"))) == owned
    assert (lock.read_text(encoding="utf-8") if lock.exists() else None) == (None if owned else new_record)


@pytest.mark.rule("HALT-13")
def test_a_stop_file_that_appears_during_discovery_holds_the_task_it_queued(pm_lane):
    status = pm_lane.add_task(_FIRST, role="pm")
    before = status.read_bytes()

    pm_lane.run_discovering(meanwhile='touch "$TEAM_ROOT/STOP"')

    assert pm_lane.dispatched == []
    assert status.read_bytes() == before
    assert (pm_lane.root / "STOP").exists()
