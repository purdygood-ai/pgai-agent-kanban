"""
test_release_state_records.py
=============================
pgai_agent_kanban.cm.release_state_records tells a post-tag writer whether
release-state.md already holds its record for this version.

  - A record matches when one ``## <heading>`` section holds every line the
    writer names; a section under another heading, or one holding only some
    of the lines, does not.
  - The same heading repeats once per event; every section is read, in file
    order, so a later event of this version is found behind an earlier
    version's.
  - An earlier version's record, carrying that version's value, never
    matches the current version.
  - Lines compare liberally: letter case, a leading list bullet, spacing
    around the first colon and runs of spaces or tabs; CRLF files read the
    same.
  - The command line exits 0 for a record that is there, 1 for one that is
    not (a missing file included) and prints nothing.
"""

import pathlib
import subprocess
import sys

import pytest

from pgai_agent_kanban.cm.release_state_records import has_record, record_blocks

_TEAM_DIR = pathlib.Path(__file__).resolve().parents[2]

_STATE = (
    "# Release State\n\n## Active RC\nnone\n\n## Last Released\nv1.5.0\n\n"
    "## Auto-Ship Event\nTimestamp: 2026-01-01T00:00:00Z\nVersion: v1.4.0\nTrigger: 2\n\n"
    "## Push Lag Event\nTimestamp: 2026-01-01T00:00:00Z\nVersion: v1.4.0\nRemote: origin\n\n"
    "## Auto-Ship Event\nTimestamp: 2026-02-01T00:00:00Z\nVersion: v1.5.0\nTrigger: 8\n"
    "Filed Bug: BUG-0044\n\n"
    "## Campaign Spend Event\n- Timestamp: 2026-02-01T00:00:00+00:00\n"
    "- Trigger: DEFER-LOW-BUGS campaign spend at ship of v1.5.0\n"
)


def test_every_section_under_a_repeated_heading_is_read_in_file_order() -> None:
    blocks = record_blocks(_STATE, "Auto-Ship Event")
    assert [block[1] for block in blocks] == ["Version: v1.4.0", "Version: v1.5.0"], blocks


@pytest.mark.parametrize(
    ("heading", "lines", "expected"),
    [
        ("Auto-Ship Event", ["Version: v1.5.0", "Trigger: 8"], True),
        ("Auto-Ship Event", ["Version: v1.4.0", "Trigger: 2"], True),
        # Each line must sit in the same section: v1.5.0 shipped trigger 8, not 2.
        ("Auto-Ship Event", ["Version: v1.5.0", "Trigger: 2"], False),
        ("Push Lag Event", ["Version: v1.4.0"], True),
        # An earlier version's record does not stand for the current one.
        ("Push Lag Event", ["Version: v1.5.0"], False),
        # The line is the right one, under another heading.
        ("Operator Override", ["Version: v1.5.0"], False),
        ("Campaign Spend Event", ["Trigger: DEFER-LOW-BUGS campaign spend at ship of v1.5.0"], True),
        ("Campaign Spend Event", ["Trigger: DEFER-LOW-BUGS campaign spend at ship of v1.4.0"], False),
    ],
)
def test_a_record_matches_only_when_one_section_holds_every_line(heading, lines, expected) -> None:
    assert has_record(_STATE, heading, lines) is expected


@pytest.mark.parametrize(
    "line",
    [
        "version: V1.5.0",
        "Version:v1.5.0",
        "  Version  :   v1.5.0  ",
        "- Version: v1.5.0",
        "Version:\tv1.5.0",
    ],
)
def test_lines_compare_by_meaning_not_spacing_case_or_bullet(line: str) -> None:
    assert has_record(_STATE, "auto-ship event", [line, "* Trigger: 8"])


def test_a_crlf_file_reads_the_same() -> None:
    assert has_record(_STATE.replace("\n", "\r\n"), "Push Lag Event", ["Version: v1.4.0"])


def test_a_file_without_the_heading_has_no_record() -> None:
    assert not has_record("# Release State\n\n## Active RC\nnone\n", "Push Lag Event", ["Version: v1.4.0"])


def _has(path: pathlib.Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-m", "pgai_agent_kanban.cm.release_state_records", "has", str(path), *args],
        cwd=str(_TEAM_DIR),
        capture_output=True,
        text=True,
        timeout=60,
    )


@pytest.mark.parametrize(
    ("version", "returncode"),
    [("v1.5.0", 0), ("v1.6.0", 1)],
)
def test_command_line_exits_0_for_a_record_there_and_1_for_one_missing(
    tmp_path: pathlib.Path, version: str, returncode: int
) -> None:
    state = tmp_path / "release-state.md"
    state.write_text(_STATE, encoding="utf-8")
    result = _has(state, "--heading", "Auto-Ship Event", "--line", f"Version: {version}", "--line", "Trigger: 8")
    assert result.returncode == returncode, result.stderr
    assert result.stdout == ""


def test_command_line_reports_a_missing_file_as_no_record(tmp_path: pathlib.Path) -> None:
    result = _has(tmp_path / "absent.md", "--heading", "Push Lag Event", "--line", "Version: v1.4.0")
    assert result.returncode == 1, result.stderr
    assert result.stdout == ""
