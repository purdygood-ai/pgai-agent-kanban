"""Tests of scripts/lib/cm/release_known_issue.sh: the Bugs Skipped table a release renders."""

from __future__ import annotations

import pathlib
import re

import pytest

from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import run_bash

# provenance-allowlist: synthetic fixture task ID
TASK = "CODER-20260115-001-fix-the-board"

pytestmark = pytest.mark.rule("REL-07")


def _stdout(tmp_path: pathlib.Path, call: str, *path_dirs: pathlib.Path) -> str:
    """What *call* prints with the library sourced as the release sources it."""
    env = build_scrubbed_env(
        home_dir=tmp_path,
        extra_path_dirs=path_dirs,
        extra_env={"PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp")},
    )
    result = run_bash(
        tmp_path, f"source scripts/lib/cm/release_known_issue.sh\nset -euo pipefail\n{call}", base_env=env
    )
    assert result.returncode == 0, result.stderr
    return result.stdout.strip()


def _bug(tmp_path: pathlib.Path, number: int, symptom: str, *, public_id: str = "", severity: str = "low") -> str:
    path = tmp_path / "bugs" / f"BUG-{number:04d}-item.md"
    path.parent.mkdir(exist_ok=True)
    path.write_text(
        f"# BUG-{number:04d}-item\n\n## Symptom\n{symptom}\n\n## Public ID\n{public_id}\n\n## Severity\n{severity}\n",
        encoding="utf-8",
    )
    return str(path)


def _cells(row: str) -> list[str]:
    return [cell.strip() for cell in row.strip("|").split("|")]


def test_no_cell_of_a_row_keeps_a_part_of_a_task_id(tmp_path):
    bug = _bug(tmp_path, 1, f"The board freezes after {TASK} ran.", public_id=TASK, severity=TASK)
    row = _stdout(tmp_path, f"build_bugs_skipped_notes_block '{bug}' 'Deferred because {TASK} covers the area.'")

    cells = _cells(row)
    assert len(cells) == 4
    leaking = [cell for cell in cells if re.search(r"coder|20260115|fix-the-board", cell, re.IGNORECASE)]
    assert leaking == []
    assert cells[0].startswith("The board freezes after ")
    assert cells[3].startswith("Deferred because ") and cells[3].endswith(" covers the area.")


def test_the_table_has_a_header_and_one_row_per_unfixed_finding_of_the_report(tmp_path):
    findings = {1: "bug", 2: "gap", 3: "stale-assertion", 4: "pass"}
    for number in findings:
        _bug(tmp_path, number, f"Defect {number} seen.")
    report = tmp_path / "report.md"
    report.write_text(
        "# Verification Report\n\n## Findings\n\n"
        + "\n".join(
            f"### Finding {number}: Seen\n\n**Category:** {category}\n**Fix Effort:** small\n"
            f"**Systemic Risk:** low\n**Filed As:** BUG-{number:04d}\n\n- Traces to: a deliverable\n"
            for number, category in findings.items()
        ),
        encoding="utf-8",
    )

    table = _stdout(
        tmp_path,
        f"cm_build_bugs_skipped_ship_block '{report}' '{tmp_path}/bugs'; printf '%s\\n' \"$_BUGS_SKIPPED_NOTES_BLOCK\"",
    )

    header, separator, *rows = table.splitlines()
    assert len(_cells(header)) == 4
    assert set(separator) == {"|", "-"}
    assert [_cells(row)[0].removesuffix(" seen.") for row in rows] == ["Defect 1", "Defect 2", "Defect 3"]
    assert all(_cells(row)[3] for row in rows)


def test_notes_no_reader_can_check_still_hold_their_placeholder_and_have_no_status_heading(tmp_path, recording_shims):
    """The two answers that stop the release: a reader that breaks never lets a surviving placeholder ship."""
    notes = tmp_path / "v1.1.0.md"
    notes.write_text("# Notes\n\n## Status\nPENDING-RELEASE\n", encoding="utf-8")
    reader = recording_shims.add("python3", stderr="broken\n", exit_code=3)

    answers = _stdout(
        tmp_path,
        f"if cm_release_notes_status_has_placeholder '{notes}'; then echo placeholder; fi\n"
        f"if cm_release_notes_has_status_heading '{notes}'; then echo heading; fi",
        recording_shims.bin_dir,
    )

    assert reader.calls
    assert answers.split() == ["placeholder"]
