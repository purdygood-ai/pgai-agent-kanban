"""Tests of scripts/lib/cm/release_decide_only.sh, run through the script that offers it: `release.sh --decide-only`."""

from __future__ import annotations

import re

import pytest

from tests.fixtures.release_script import lane_files, register_lane, run_release
from tests.fixtures.ship_policy_sandbox import (
    KEY_T2,
    TESTER_TASK,
    ShipPolicyLane,
    build_lane,
)


def _on_main(lane: ShipPolicyLane) -> None:
    """Leave the repository on main, so a run that checks out the RC branch changes HEAD."""
    (lane.repo / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")


def _decision(stdout: str) -> dict[str, str]:
    line = stdout.splitlines()[0]
    assert line.startswith("ship-policy: ")
    return dict(re.findall(r"(\w+)=(\S+)", line))


@pytest.mark.rule("SHIP-01")
@pytest.mark.parametrize(
    ("report", "posture", "decision", "trigger", "notes_status"),
    [
        pytest.param("pass", "matrix", "SHIP-FUNCTIONAL", "none", "FUNCTIONAL", id="clean-report"),
        pytest.param(
            "trigger-2",
            "always",
            "SHIP-NON-FUNCTIONAL",
            "2",
            "NON-FUNCTIONAL",
            id="shipped-through-stop",
        ),
        pytest.param(
            "unreadable",
            "matrix",
            "SHIP-KNOWN-BUGS",
            "none",
            "KNOWN-BUGS",
            id="report-a-bug-is-filed-for",
        ),
    ],
)
def test_a_ship_decision_is_printed_with_exit_0_and_nothing_is_written(
    tmp_path, report, posture, decision, trigger, notes_status
):
    lane = build_lane(tmp_path, "pass" if report == "unreadable" else report, posture)
    register_lane(lane)
    _on_main(lane)
    if report == "unreadable":
        path = lane.project_root / "tasks" / TESTER_TASK / "artifacts" / "report.md"
        path.write_text(
            path.read_text(encoding="utf-8").replace("\nPASS\n", "\nPASSABLE\n"),
            encoding="utf-8",
        )
    before = lane_files(lane)
    result = run_release(tmp_path, lane, "--decide-only")
    assert result.returncode == 0, result.stderr
    assert len(result.stdout.splitlines()) == 1
    assert _decision(result.stdout) == {
        "decision": decision,
        "posture": posture,
        "trigger": trigger,
        "notes_status": notes_status,
    }
    assert lane_files(lane) == before


@pytest.mark.rule("SHIP-01")
def test_a_halt_decision_exits_3_with_the_error_block_and_writes_no_halt(tmp_path):
    lane = build_lane(tmp_path, "trigger-2", "matrix")
    register_lane(lane)
    _on_main(lane)
    before = lane_files(lane)
    result = run_release(tmp_path, lane, "--decide-only")
    assert result.returncode == 3, result.stderr
    assert _decision(result.stdout) == {
        "decision": "HALT",
        "posture": "matrix",
        "trigger": "2",
        "notes_status": "none",
    }
    block = dict(line.split(":", 1) for line in result.stdout.splitlines()[1:] if ":" in line)
    assert block["error"].strip() == KEY_T2
    assert block["message"].strip() and block["remedy"].strip()
    assert lane_files(lane) == before


@pytest.mark.rule("SHIP-01")
def test_a_trigger_8_halt_writes_only_its_window_record_and_a_rerun_halts_again(
    tmp_path,
):
    lane = build_lane(tmp_path, "trigger-8", "matrix")
    register_lane(lane)
    _on_main(lane)
    before = lane_files(lane)
    record = lane.project_root / "release-state" / "non-functional-pattern-halted-window"
    for _run in ("first", "again"):
        result = run_release(tmp_path, lane, "--decide-only")
        assert result.returncode == 3, result.stderr
        decision = _decision(result.stdout)
        assert (decision["decision"], decision["trigger"]) == ("HALT", "8")
        after = lane_files(lane)
        assert {name for name in after if after[name] != before.get(name)} == {str(record.relative_to(tmp_path))}
        assert set(before) <= set(after)
