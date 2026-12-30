"""Tests of scripts/lib/cm/release_integration_level.sh: the integration test level a release records and reports."""

from __future__ import annotations

import json
import re
import subprocess

import pytest

from pgai_agent_kanban.archive.apply import archive_deleted_task
from tests.fixtures.release_lane import ReleaseLane
from tests.fixtures.release_lane import lane as lane  # the fixture
from tests.fixtures.release_reruns import ready_to_tag as ready_to_tag  # the fixture
from tests.fixtures.release_reruns import run_releases
from tests.fixtures.release_script import register_lane, run_release
from tests.fixtures.ship_policy_sandbox import TESTER_TASK, build_lane, section
from tests.fixtures.ship_policy_sandbox import VERSION as POLICY_VERSION
from tests.unit.shell_harness import BashResult

pytestmark = pytest.mark.rule("SHIP-14")

VERSION = "v1.1.0"

# The release's close with only the step that writes the per-RC record and the closing summary left in it.
CLOSE = """
for lib in origin_summary integration_level; do source scripts/lib/cm/release_$lib.sh; done
RELEASE_TAG=ai_$ACTIVE_RC
_CM_FIXED_IN_OUTCOME="not run"  # what a caller that skips that step hands to the summary
no_hook() { :; }
skipped=()
for step in $(cm_release_close_steps); do
  [[ $step == shipped-state-json || $step == summary ]] || skipped+=("$step")
done
cm_release_close origin no_hook "${skipped[@]}"
"""


def _verify(lane: ReleaseLane, *, record: str | None = None, field: str | None = None) -> None:
    """The TESTER task's level record and the integration field of its report, each only when given."""
    artifacts = lane.project / "tasks" / TESTER_TASK / "artifacts"
    artifacts.mkdir(parents=True)
    if record is not None:
        (artifacts / "integration-level.txt").write_text(f"{record}\n", encoding="utf-8")
    report = "# Verification Report\n\n## Recommendation\nPASS\n\n## Systemic Risk\nlow\n"
    if field is not None:
        report += f"\n## Integration Tests\n{field}\n"
    (artifacts / "report.md").write_text(report, encoding="utf-8")


def _recorded(lane: ReleaseLane) -> dict:
    record = lane.project / "release-state" / f"{VERSION}.json"
    return json.loads(record.read_text(encoding="utf-8"))


def _reported(output: str) -> tuple[str, str | None]:
    """The level and the not-run count of the closing summary's one verification line."""
    (line,) = re.findall(r"^  - Verification: integration tests (.+)\.$", output, re.MULTILINE)
    if line == "not reported":
        return line, None
    match = re.fullmatch(r"at level (\S+), (\S+) not run", line)
    assert match, line
    return match.group(1), match.group(2)


def _close(lane: ReleaseLane) -> BashResult:
    return lane.run(CLOSE, _TESTER_TASK_ID=TESTER_TASK)


@pytest.mark.parametrize(
    ("record", "field", "recorded", "reported"),
    [
        pytest.param("standard 69", "full; 0 not run", ("standard", 69), ("standard", "69"), id="level-record"),
        pytest.param("standard 6.9", None, ("standard", None), ("standard", "unknown"), id="count-not-a-whole-number"),
        pytest.param(None, "full; 0 not run", ("full", 0), ("full", "0"), id="report-field-only"),
        pytest.param(None, None, ("not reported", None), ("not reported", None), id="neither"),
    ],
)
def test_the_level_and_count_are_in_the_per_rc_record_and_the_closing_summary(lane, record, field, recorded, reported):
    _verify(lane, record=record, field=field)

    result = _close(lane)

    assert result.returncode == 0, result.stderr
    assert _recorded(lane)["integration_tests"] == dict(zip(("level", "not_run"), recorded, strict=True))
    assert _reported(result.stdout) == reported


def test_a_deleted_tester_tasks_level_is_read_from_the_archive(lane):
    """A resumed close has the task's ID alone, as here, and finds the folder from it."""
    _verify(lane, record="standard 69")
    archive_deleted_task("demo", lane.project / "tasks" / TESTER_TASK, kanban_root=lane.root, log=lambda _: None)

    result = _close(lane)

    assert result.returncode == 0, result.stderr
    assert _reported(result.stdout) == ("standard", "69")
    assert str(lane.root / "archive" / "demo" / "tasks" / TESTER_TASK / "artifacts") in result.stdout


def test_a_failed_write_of_the_record_only_warns(lane):
    _verify(lane, record="standard 69")
    in_the_way = lane.project / "release-state" / f"{VERSION}.json"
    in_the_way.mkdir(parents=True)

    result = _close(lane)

    assert result.returncode == 0, result.stderr
    (warning,) = result.stderr.splitlines()
    assert "WARNING" in warning and str(in_the_way) in warning
    assert _reported(result.stdout) == ("standard", "69")
    assert not lane.halt_file.exists()


def test_a_resumed_close_keeps_the_level_the_first_run_read(ready_to_tag):
    """The first run is killed once it has recorded the level; the level record then changes under the second."""
    _verify(ready_to_tag, record="standard 69")
    level_file = ready_to_tag.project / "tasks" / TESTER_TASK / "artifacts" / "integration-level.txt"
    script = f"KILL_AT=shipped-state-json; first_run; KILL_AT=; echo 'full 0' > '{level_file}'; run_again"

    result = run_releases(ready_to_tag, script, setup=f"_TESTER_TASK_ID={TESTER_TASK}", push=True)

    assert result.stdout.splitlines() == ["exit 137", "exit 0"], result.stderr
    assert _reported(result.stderr) == ("standard", "69")
    assert _recorded(ready_to_tag)["integration_tests"] == {"level": "standard", "not_run": 69}


@pytest.mark.parametrize(
    ("report", "level", "status", "notes_status"),
    [("pass", "off unknown", 0, "FUNCTIONAL"), ("trigger-2", "full 0", 1, None)],
    ids=["a-clean-report-ships-with-no-integration-run", "a-stop-stays-a-stop-with-every-test-run"],
)
def test_the_level_changes_neither_the_decision_nor_the_notes_status_nor_the_exit_code(
    tmp_path, report, level, status, notes_status
):
    """Runs the real release.sh: the report alone decides, whatever the level says."""
    lane = build_lane(tmp_path, report, "matrix")
    register_lane(lane)
    artifacts = lane.project_root / "tasks" / TESTER_TASK / "artifacts"
    (artifacts / "integration-level.txt").write_text(f"{level}\n", encoding="utf-8")

    result = run_release(tmp_path, lane)

    assert result.returncode == status, result.stderr
    assert lane.halt_file.exists() == (notes_status is None)
    tags = subprocess.run(
        ["git", "-C", str(lane.repo), "tag", "--list"], capture_output=True, text=True, check=True
    ).stdout.split()
    assert tags == ([POLICY_VERSION] if notes_status else [])
    if notes_status:
        notes = subprocess.run(
            ["git", "-C", str(lane.repo), "show", f"main:release-notes/{POLICY_VERSION}.md"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout
        assert section(notes, "Status") == notes_status
        assert _reported(result.stdout) == ("off", "unknown")
