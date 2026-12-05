"""
test_ship_policy_unreadable_tester_lookup.py
============================================
Step 4d's TESTER-task lookup never turns an unreadable task tree into the
no-TESTER-task row (SHIP-FUNCTIONAL). Each case runs the real ship-policy
stage (cm_release_apply_ship_policy) against a sandbox lane
(tests/fixtures/ship_policy_sandbox.py):

  - An unrelated task README holding a byte that is not valid UTF-8 does
    not hide the TESTER task: the release decides exactly as the same lane
    without that file.
  - A lookup that fails outright ships SHIP-KNOWN-BUGS (Status KNOWN-BUGS),
    files one bug, and writes no HALT file, whatever the TESTER report says.
"""

from __future__ import annotations

import re

import pytest

from tests.fixtures.binary_guard import require_binary
from tests.fixtures.ship_policy_sandbox import build_lane, run_ship_policy

_REPORT_DECISION = 'echo "decision=$_SHIP_DECISION status=$_RELEASE_NOTES_STATUS"'

# The lookup module fails; every other pp_run_ops call runs as shipped.
_FAILING_LOOKUP = """eval "_shipped_$(declare -f pp_run_ops)"
pp_run_ops() {
  if [[ "$1" == pgai_agent_kanban.cm.ship_policy_report_inputs && "$2" == lookup ]]; then
    echo "Traceback (most recent call last): lookup failed" >&2
    return 1
  fi
  _shipped_pp_run_ops "$@"
}"""


@pytest.fixture(autouse=True)
def _require_git() -> None:
    require_binary("git", label="ship-policy-unreadable-tester-lookup")


def _diag(result) -> str:
    return f"--- stdout ---\n{result.stdout}\n--- stderr ---\n{result.stderr}"


def _decision(result) -> str:
    match = re.search(r"^decision=(\S+) status=(\S*)$", result.stdout, re.MULTILINE)
    assert match, _diag(result)
    return match.group(1)


def test_an_undecodable_task_readme_does_not_hide_the_tester_task(tmp_path):
    plain = build_lane(tmp_path / "plain", "serious-small", "always")
    plain_result = run_ship_policy(tmp_path / "plain", plain, _REPORT_DECISION)
    assert plain_result.returncode == 0, _diag(plain_result)

    lane = build_lane(tmp_path / "bad-byte", "serious-small", "always")
    other = lane.project_root / "tasks" / "CODER-20260601-002-unrelated"
    other.mkdir(parents=True)
    (other / "README.md").write_bytes(b"# Task\n\n## Role\nCODER \xff\n\n## Release Version\nv1.4.0\n")
    (other / "status.md").write_text("# Status\n\n## State\nDONE\n", encoding="utf-8")
    result = run_ship_policy(tmp_path / "bad-byte", lane, _REPORT_DECISION)

    assert result.returncode == 0, _diag(result)
    assert _decision(result) == _decision(plain_result) == "SHIP-NON-FUNCTIONAL", _diag(result)
    assert not lane.halt_file.exists()


@pytest.mark.parametrize("fixture", ["pass", "serious-small"])
def test_a_failed_lookup_ships_known_bugs_and_files_a_bug(tmp_path, fixture):
    lane = build_lane(tmp_path, fixture, "always")
    result = run_ship_policy(tmp_path, lane, _REPORT_DECISION, before=_FAILING_LOOKUP)

    assert result.returncode == 0, _diag(result)
    assert _decision(result) == "SHIP-KNOWN-BUGS", _diag(result)
    assert "status=KNOWN-BUGS" in result.stdout
    assert not lane.halt_file.exists(), "a failed lookup never halts"
    assert "cm-release.ship-policy.tester-lookup-unreadable" in result.stderr, _diag(result)
    filed = [p for p in (lane.project_root / "bugs").glob("BUG-*.md") if "fixture" not in p.name]
    assert len(filed) == 1, _diag(result)
    assert "TESTER Lookup" in filed[0].read_text(encoding="utf-8")
