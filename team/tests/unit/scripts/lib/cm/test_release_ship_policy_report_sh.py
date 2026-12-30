"""Tests of scripts/lib/cm/release_ship_policy_report.sh: the window of releases the pattern stop halted on."""

from __future__ import annotations

import pathlib

import pytest

from pgai_agent_kanban.archive.apply import archive_deleted_task
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.fixtures.ship_policy_sandbox import PROJECT, TESTER_TASK, VERSION, build_lane, run_ship_policy, section
from tests.unit.shell_harness import run_bash

WINDOW = "v1.1.0.md,v1.2.0.md,v1.3.0.md"
NEWER = "v1.2.0.md,v1.3.0.md,v1.3.1.md"
HALT = 'touch "$_CM_PROJECT_ROOT/HALT"'
UNHALT = "bash scripts/unhalt.sh --project project-a"

# The lookup command ends well and prints nothing; every other module command runs for real.
LOOKUP_WITHOUT_AN_ANSWER = """
eval "real_$(declare -f pp_run_ops)"
pp_run_ops() { [[ "$*" == *"report_inputs lookup"* ]] || real_pp_run_ops "$@"; }
"""


@pytest.mark.rule("SHIP-09")
@pytest.mark.parametrize(
    ("decide_only", "between", "window", "passes"),
    [
        ("false", f"{HALT}; {UNHALT}", WINDOW, True),
        ("false", HALT, WINDOW, False),
        ("false", f"{HALT}; {UNHALT}", NEWER, False),
        ("true", f"{HALT}; {UNHALT}", WINDOW, True),
        ("true", ":", WINDOW, False),
    ],
    ids=[
        "unhalted",
        "HALT still in place",
        "a newer release forms a new window",
        "decide-only HALT unhalted",
        "decide-only HALT never placed",
    ],
)
def test_only_the_window_whose_halt_was_cleared_passes(
    two_project_root: pathlib.Path, tmp_path: pathlib.Path, decide_only: str, between: str, window: str, passes: bool
):
    script = f"""set -euo pipefail
source scripts/lib/cm/release_ship_policy_report.sh
_CM_PROJECT_ROOT="$PGAI_AGENT_KANBAN_ROOT_PATH/projects/project-a" _CM_DECIDE_ONLY={decide_only}
cm_record_non_functional_pattern_window {WINDOW}
{between}
cm_non_functional_pattern_window_acknowledged {window} && echo passes || echo halts
"""
    env = build_scrubbed_env(
        home_dir=tmp_path,
        extra_env={
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(two_project_root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp"),
        },
    )
    result = run_bash(tmp_path, script, base_env=env)
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines()[-1] == ("passes" if passes else "halts")


@pytest.mark.rule("SHIP-07")
@pytest.mark.parametrize("fault", ["a task file cannot be read", "it ends without an answer"])
def test_a_tester_lookup_that_fails_ships_known_bugs_and_files_one_bug(tmp_path: pathlib.Path, fault: str):
    lane = build_lane(tmp_path, "pass", "matrix", writer_notes=True)
    stub = ""
    if fault == "a task file cannot be read":
        readme = lane.project_root / "tasks" / TESTER_TASK / "README.md"
        readme.unlink()
        readme.symlink_to("/proc/self/mem")  # a regular file whose first byte nobody can read, not even root
    else:
        stub = LOOKUP_WITHOUT_AN_ANSWER

    result = run_ship_policy(tmp_path, lane, before=stub)

    assert result.returncode == 0, result.stderr
    assert not lane.halt_file.exists()
    assert section(lane.notes_file.read_text(encoding="utf-8"), "Status") == "KNOWN-BUGS"
    (bug,) = (lane.project_root / "bugs").glob("BUG-*.md")
    assert str(lane.project_root / "tasks") in bug.read_text(encoding="utf-8")


@pytest.mark.rule("SHIP-07")
def test_the_tester_report_of_a_canceled_cut_does_not_decide_for_the_version_cut_again(tmp_path: pathlib.Path):
    lane = build_lane(tmp_path, "pass", "matrix", writer_notes=True)
    # The first cut's TESTER task is DONE with a PASS; the second cut's own task has not finished.
    (lane.project_root / "release-state.md").write_text(
        f"# Release State\n\n## Active RC\n{VERSION}\n\n## RC Opened At\n2026-06-03T09:00:00Z\n\n"
        "## RC Opened By Task\nCM-20260603-001-open-rc\n",
        encoding="utf-8",
    )
    current = lane.project_root / "tasks" / "TESTER-20260603-002-verify-release"
    current.mkdir()
    (current / "README.md").write_text(
        f"# Task: {current.name}\n\n## Role\nTESTER\n\n## Release Version\n{VERSION}\n", encoding="utf-8"
    )
    (current / "status.md").write_text("# Status\n\n## State\nWORKING\n", encoding="utf-8")

    result = run_ship_policy(tmp_path, lane, 'printf "\\ntester=%s\\n" "$_TESTER_TASK_ID"')

    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines()[-1] == f"tester={current.name}"
    assert section(lane.notes_file.read_text(encoding="utf-8"), "Status") == "KNOWN-BUGS"


@pytest.mark.rule("SHIP-09")
def test_the_active_rcs_own_notes_are_no_part_of_the_pattern(tmp_path: pathlib.Path):
    lane = build_lane(tmp_path, "trigger-8", "matrix")
    notes = lane.repo / "release-notes"
    (notes / "v1.1.0.md").write_text("# Notes\n\n## Status\nFUNCTIONAL\n", encoding="utf-8")
    # What an earlier run of this release stamped; it is not shipped yet.
    lane.notes_file.write_text("# Notes\n\n## Status\nNON-FUNCTIONAL\n", encoding="utf-8")

    result = run_ship_policy(tmp_path, lane)

    assert result.returncode == 0, result.stderr
    assert not lane.halt_file.exists()


@pytest.mark.rule("SHIP-07", "SHIP-08")
@pytest.mark.parametrize(("posture", "halts", "status"), [("matrix", True, None), ("always", False, "NON-FUNCTIONAL")])
def test_a_deleted_tester_tasks_report_decides_the_release_as_before_the_delete(
    tmp_path: pathlib.Path, posture: str, halts: bool, status: str | None
):
    lane = build_lane(tmp_path, "trigger-2", posture, writer_notes=True)
    archive_deleted_task(PROJECT, lane.project_root / "tasks" / TESTER_TASK, kanban_root=lane.root, log=lambda _: None)
    report = lane.root / "archive" / PROJECT / "tasks" / TESTER_TASK / "artifacts" / "report.md"

    result = run_ship_policy(tmp_path, lane)

    assert f"  TESTER report:       {report}\n" in result.stdout, result.stderr
    assert lane.halt_file.exists() == halts
    if status is not None:
        assert result.returncode == 0, result.stderr
        assert section(lane.notes_file.read_text(encoding="utf-8"), "Status") == status


@pytest.mark.rule("SHIP-07")
@pytest.mark.parametrize("where", ["live", "archived", "neither"])
def test_the_tester_task_folder_is_the_live_one_else_the_archived_one(tmp_path: pathlib.Path, where: str):
    root = tmp_path / "kanban"
    tasks = root / "projects" / PROJECT / "tasks"
    live, archived = tasks / TESTER_TASK, root / "archive" / PROJECT / "tasks" / TESTER_TASK
    archived.mkdir(parents=True)
    if where == "live":
        live.mkdir(parents=True)
    elif where == "neither":
        archived.rmdir()
    script = f"""set -euo pipefail
source scripts/lib/cm/release_ship_policy_report.sh
read_ship_policy_tester_task_dir '{tasks}' '{TESTER_TASK}'
"""
    result = run_bash(tmp_path, script)

    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == [str(archived if where == "archived" else live)]
