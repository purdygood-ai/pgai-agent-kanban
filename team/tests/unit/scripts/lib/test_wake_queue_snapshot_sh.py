"""Tests of ``scripts/lib/wake_queue_snapshot.sh``: a pass that reads its queue once decides as separate scans do.

One pass is the chain's own steps over a queue, in the chain's order. Separate
scans are what a pass falls back on when its snapshot cannot be taken.
"""

from __future__ import annotations

import pathlib
import shlex
import shutil

import pytest

from tests.fixtures.coder_queue_lane import Lane
from tests.fixtures.recording_shims import RecordingShims, Shim

FIRST = "CODER-20260115-001-first"
SECOND = "CODER-20260115-002-second"
THIRD = "CODER-20260115-003-third"
_SNAPSHOT = "pgai_agent_kanban.lib.queue_scan snapshot"
_SCAN = "pgai_agent_kanban.ops scan_queue"
_PASS = "{ reconcile_stale_active; recheck_waiting_tasks; recheck_blocked_tasks; } >&2\nget_first_pending_task\n"


def _status(state: str, *, needs_human: str = "no", blocked_reason: str = "none") -> str:
    return (
        f"# Status\n\n## State\n{state}\n\n## Summary\nnone\n\n## Blockers\nnone\n\n"
        f"## Blocked By Agent\nnone\n\n## Blocked Reason\n{blocked_reason}\n\n## Needs Human\n{needs_human}\n"
    )


def _require(lane: Lane, task_id: str, needed: str) -> None:
    """Make *needed* the one prerequisite of *task_id*."""
    readme = lane.tasks / task_id / "README.md"
    readme.write_text(f"# {task_id}\n\n## Role\nCODER\n\n## Prerequisites\n- {needed}\n", encoding="utf-8")


def _starts(python: Shim, what: str) -> int:
    """How many Python starts were for *what*."""
    return sum(f" {what} " in f" {' '.join(call)} " for call in python.calls)


@pytest.fixture
def lane(two_project_root: pathlib.Path, tmp_path: pathlib.Path) -> Lane:
    return Lane(two_project_root, tmp_path)


def _picked(lane: Lane, shims: RecordingShims, script: str) -> list[str]:
    """Run *script* with *shims* on PATH once the chain is loaded; the tasks it picked."""
    result = lane.run(f'PATH="{shims.bin_dir}:$PATH"\nhash -r\n{script}')
    assert result.returncode == 0, result.stderr
    return result.stdout.split()


@pytest.mark.rule("WAKE-13")
@pytest.mark.parametrize("scans", ["one snapshot", "separate scans"])
def test_a_pass_makes_the_same_decisions_from_its_snapshot_as_from_separate_scans(
    lane: Lane, recording_shims: RecordingShims, scans: str
) -> None:
    refuse = f'[[ " $* " != *" {_SNAPSHOT} "* ]] || exit 1\n' if scans == "separate scans" else ""
    real = shlex.quote(shutil.which("python3") or "")
    python = recording_shims.add("python3", body=f'{refuse}exec {real} "$@"')
    release_is_over = _status("BLOCKED", blocked_reason="Active RC is open")
    # Name, marker and status before the pass; marker and state after it.
    tasks = [
        ("waiting-met", "W", _status("WAITING"), (" ", "BACKLOG")),
        ("waiting-unmet", "W", _status("WAITING"), ("W", "WAITING")),
        ("blocked-cleared", "B", release_is_over, (" ", "BACKLOG")),
        ("blocked-for-a-human", "B", _status("BLOCKED", needs_human="yes"), ("B", "BLOCKED")),
        ("orphaned", "A", _status("WORKING"), (" ", "BACKLOG")),
        ("blocked-under-active", "A", _status("BLOCKED", needs_human="yes"), ("B", "BLOCKED")),
        ("closed-under-blocked", "B", _status("WONT-DO"), ("x", "WONT-DO")),
        ("open", " ", _status("BACKLOG"), (" ", "BACKLOG")),
        ("finished", "x", _status("DONE"), ("x", "DONE")),
    ]
    ids = {name: f"CODER-20260115-{number:03d}-{name}" for number, (name, *_) in enumerate(tasks, start=1)}
    for name, marker, status, _ in tasks:
        lane.add(ids[name], marker, status)
    _require(lane, ids["waiting-met"], ids["finished"])
    _require(lane, ids["waiting-unmet"], ids["open"])

    picked = _picked(lane, recording_shims, _PASS)

    # The first task is one the pass itself returned to BACKLOG before it picked.
    assert picked == [ids["waiting-met"]]
    assert _markers_and_states(lane, ids) == {name: after for name, _, _, after in tasks}
    assert (_starts(python, _SCAN) > 0) == (scans == "separate scans")


def _markers_and_states(lane: Lane, ids: dict[str, str]) -> dict[str, tuple[str, str]]:
    found = {}
    for name, task_id in ids.items():
        text = (lane.tasks / task_id / "status.md").read_text(encoding="utf-8")
        found[name] = (lane.marker(task_id), text.partition("## State\n")[2].split("\n", 1)[0])
    return found


@pytest.mark.rule("WAKE-13")
def test_a_pass_that_changes_nothing_reads_its_queue_in_one_python_start(
    lane: Lane, recording_shims: RecordingShims
) -> None:
    python = recording_shims.add("python3", passthrough=True)
    lane.add(FIRST, "W", _status("WAITING"))
    _require(lane, FIRST, THIRD)
    lane.add(SECOND, "B", _status("BLOCKED", needs_human="yes"))
    lane.add(THIRD, " ", _status("BACKLOG"))

    assert _picked(lane, recording_shims, _PASS) == [THIRD]
    assert (_starts(python, _SNAPSHOT), _starts(python, _SCAN)) == (1, 0)


@pytest.mark.rule("WAKE-13")
def test_a_task_another_process_closed_during_the_pass_is_not_picked_from_the_snapshot(
    lane: Lane, recording_shims: RecordingShims
) -> None:
    closed = lane.add(FIRST, " ", _status("BACKLOG"))
    lane.add(SECOND, " ", _status("BACKLOG"))

    # Not in a subshell, so the second pick could be served from what the first one kept.
    picked = _picked(
        lane,
        recording_shims,
        f"get_first_pending_task\nsed -i 's/^BACKLOG$/WONT-DO/' '{closed}'\nget_first_pending_task",
    )

    assert picked == [FIRST, SECOND]
