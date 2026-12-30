"""Tests of scripts/lib/cm/release_operator_override.sh: what release.sh --force passes and records."""

from __future__ import annotations

import pathlib
import re

import pytest

from pgai_agent_kanban.ops.context import OpsContext
from pgai_agent_kanban.overwatch.inbox import list_open
from tests.fixtures.ship_policy_sandbox import (
    KEY_T2,
    KEY_T3,
    KEY_T8,
    PROJECT,
    TESTER_TASK,
    VERSION,
    build_lane,
    run_ship_policy,
    section,
)

pytestmark = pytest.mark.rule("SHIP-10")

REASON = "The failing lane is an outage upstream."
FORCE = f"FORCE_ARG=true FORCE_REASON='{REASON}'"
SHOW_EVENT = 'printf "%s\\n" "${_CM_OPERATOR_OVERRIDE_LOG:-no event}"'


@pytest.mark.parametrize(("lane_kind", "key"), [("trigger-2", KEY_T2), ("trigger-3", KEY_T3)])
def test_force_passes_the_stop_and_records_the_override(tmp_path: pathlib.Path, lane_kind: str, key: str):
    lane = build_lane(tmp_path, lane_kind, "matrix", writer_notes=True)
    result = run_ship_policy(tmp_path, lane, before=FORCE, after=SHOW_EVENT)
    assert result.returncode == 0, result.stderr
    assert not lane.halt_file.exists()
    assert section(lane.notes_file.read_text(encoding="utf-8"), "Status") == "SHIPPED-BY-OPERATOR-OVERRIDE"
    event = result.stdout.split("## Operator Override\n", 1)[1].splitlines()
    assert event[0].startswith("Timestamp: ")
    assert event[1:] == [f"Version: {VERSION}", f"Stop Overridden: {key}", f"Reason: {REASON}"]


@pytest.mark.parametrize("force", [FORCE, ""], ids=["forced", "unforced"])
def test_force_does_not_pass_the_pattern_stop(tmp_path: pathlib.Path, force: str):
    lane = build_lane(tmp_path, "trigger-8", "matrix")
    assert run_ship_policy(tmp_path, lane, before=force).returncode == 1
    halt = lane.halt_file.read_text(encoding="utf-8")
    assert f"# halt-reason: {KEY_T8}" in halt.splitlines()
    assert "--force" not in halt


def _remedies(lane, stderr: str) -> dict[str, str]:
    """The stop's remedy as the HALT file, the HALT Event and stderr each hold it."""
    halt = re.search(r"^# remedy:\s+(.*)$", lane.halt_file.read_text(encoding="utf-8"), re.MULTILINE)
    state = (lane.project_root / "release-state.md").read_text(encoding="utf-8").partition("## HALT Event")[2]
    event = re.search(r"^remedy:\s+(.*)$", state, re.MULTILINE)
    shown = re.search(r"^remedy:\s+(.*)$", stderr, re.MULTILINE)
    return {
        name: m.group(1) if m else "" for name, m in (("halt file", halt), ("halt event", event), ("stderr", shown))
    }


def _inbox_remedy(lane) -> str:
    """The remedy line of the one open inbox entry the stop wrote."""
    (entry,) = list_open(OpsContext(lane.root), PROJECT)
    return entry.how_to_answer.splitlines()[0].removeprefix("Remedy: ")


@pytest.mark.rule("SHIP-15")
@pytest.mark.parametrize(("lane_kind", "key"), [("trigger-2", KEY_T2), ("trigger-3", KEY_T3)])
def test_a_stop_force_may_pass_names_the_forced_ship_after_its_own_remedy(tmp_path: pathlib.Path, lane_kind, key):
    lane = build_lane(tmp_path, lane_kind, "matrix")

    result = run_ship_policy(tmp_path, lane)

    assert result.returncode == 1, result.stderr
    assert f"# halt-reason: {key}" in lane.halt_file.read_text(encoding="utf-8").splitlines()
    remedies = _remedies(lane, result.stderr)
    remedies["inbox"] = _inbox_remedy(lane)
    remedy = remedies["halt file"]
    assert set(remedies.values()) == {remedy}, remedies
    command = f'`{lane.root}/scripts/cm/release.sh --project {PROJECT} --force --reason "write your reason here"`'
    report = str(lane.project_root / "tasks" / TESTER_TASK / "artifacts" / "report.md")
    assert 0 < remedy.index(report) < remedy.index(command)
    after = remedy[remedy.index(command) :]
    assert "release-state.md" in after and "SHIPPED-BY-OPERATOR-OVERRIDE" in after


def test_force_has_nothing_to_pass_under_always(tmp_path: pathlib.Path):
    lane = build_lane(tmp_path, "trigger-2", "always", writer_notes=True)
    result = run_ship_policy(tmp_path, lane, before=FORCE, after=SHOW_EVENT)
    assert result.returncode == 0, result.stderr
    assert section(lane.notes_file.read_text(encoding="utf-8"), "Status") == "NON-FUNCTIONAL"
    assert result.stdout.splitlines()[-1] == "no event"


def test_the_next_run_without_force_halts_again(tmp_path: pathlib.Path):
    lane = build_lane(tmp_path, "trigger-2", "matrix")
    assert run_ship_policy(tmp_path, lane, before=FORCE).returncode == 0
    assert run_ship_policy(tmp_path, lane).returncode == 1
    assert f"# halt-reason: {KEY_T2}" in lane.halt_file.read_text(encoding="utf-8").splitlines()
