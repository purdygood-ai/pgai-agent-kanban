"""
test_show_active.py
===================
The active-task pane (team/scripts/dashboard/show-active.sh) prints the
working task's Goal from its README and its Summary and Blockers from its
status.md, each section cut to its first non-blank lines, and reads each
file in one section-reader start.

Every fixture lives under pytest's tmp_path; no live task folder or kanban
install is read or written.
"""

from __future__ import annotations

import pathlib

from tests.fixtures.dashboard_render_fixture import (
    build_dashboard_project_root,
    clean_subprocess_env,
    run_dashboard_script,
)
from tests.fixtures.section_reader_starts import SECTION_READER_MODULE, install_start_log

_TEAM_DIR = pathlib.Path(__file__).resolve().parents[2]
_SHOW_ACTIVE = _TEAM_DIR / "scripts" / "dashboard" / "show-active.sh"
# provenance-allowlist: synthetic fixture task ID (test DATA the pane reads).
_TASK_ID = "CODER-20260101-001-demo"

_README = """# Task: demo

## Role
CODER

## Goal
Ship the first line.

Second line after a blank.
Third line.
Fourth line is cut.
### Detail
kept in the Goal body

## Constraints
- not shown
"""

_STATUS = """# Status

## State
WORKING

## Summary
one
two

three
four
five
six is cut

## Blockers
waiting on a fixture

## Needs Human
no
"""

# The pane after its Started/Elapsed lines, which carry the clock.
_EXPECTED = [
    "",
    "Goal:",
    "  Ship the first line.",
    "  Second line after a blank.",
    "  Third line.",
    "",
    "Summary:",
    "  one",
    "  two",
    "  three",
    "  four",
    "  five",
    "",
    "Blockers:",
    "  waiting on a fixture",
    "",
]


def _run_pane(tmp_path: pathlib.Path, status: str = _STATUS) -> tuple[list[str], list[str]]:
    """Run the pane over a fixture with one WORKING task.

    Returns the output lines after the Elapsed line and the argument lines
    of every section-reader start that names a file of the task.
    """
    fixture = build_dashboard_project_root(tmp_path)
    task_dir = fixture.kanban_root / "projects" / fixture.project_name / "tasks" / _TASK_ID
    task_dir.mkdir(parents=True)
    (task_dir / "README.md").write_text(_README, encoding="utf-8")
    (task_dir / "status.md").write_text(status, encoding="utf-8")
    bin_dir, start_log = install_start_log(tmp_path)
    env = clean_subprocess_env(kanban_root=fixture.kanban_root)
    env["PATH"] = f"{bin_dir}:{env['PATH']}"

    result = run_dashboard_script(
        ["bash", str(_SHOW_ACTIVE), "--kanban-root", str(fixture.kanban_root), "--project", fixture.project_name],
        env=env,
        timeout=60,
    )

    assert result.returncode == 0, result.stderr
    lines = result.stdout.splitlines()
    assert lines[:4] == ["[ Active Task ]", "", f"Task:  {_TASK_ID}", "Role:  CODER"], result.stdout
    assert lines[4].startswith("Started: ") and lines[5].startswith("Elapsed: "), result.stdout
    starts = start_log.read_text(encoding="utf-8").splitlines()
    reads = [line for line in starts if f"-m {SECTION_READER_MODULE} " in line and f" {task_dir}/" in line]
    return lines[6:], reads


def test_pane_prints_goal_summary_and_blockers_reading_each_file_once(tmp_path: pathlib.Path) -> None:
    lines, reads = _run_pane(tmp_path)

    assert lines == _EXPECTED
    assert [line.rsplit(" ", 1)[-1].rsplit("/", 1)[-1] for line in reads] == ["README.md", "status.md"], reads


def test_pane_omits_absent_and_placeholder_sections(tmp_path: pathlib.Path) -> None:
    lines, reads = _run_pane(tmp_path, "# Status\n\n## State\nWORKING\n\n## Summary\nnone\n")

    assert lines == _EXPECTED[:6]
    assert len(reads) == 2, reads
