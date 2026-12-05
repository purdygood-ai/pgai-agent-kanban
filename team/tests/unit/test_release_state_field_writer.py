"""
test_release_state_field_writer.py
==================================
Behavioural tests for the release-state.md field writer
(``write_rc_state.py release-state`` / ``update_release_state_fields``) and
for the three CM entry points that route through it.

Contract under test: opening, releasing and cancelling an RC change only the
four schema fields — Active RC, RC Opened At, RC Opened By Task, Last
Released — and keep every block appended after them (``## HALT Event``,
``## Operator Override``, ...) byte-for-byte. After every step the file
still passes the release-state loader.

Raising Last Released (``write_rc_state.py release-state --raise-last-released``
/ ``raise_last_released``) sets it only when the field holds no version or a
lower one, compared as semver, reading the field from the field region only
(a heading-shaped line inside an event never counts), and refuses to be
combined with ``--last-released``.

Appending an Auto-Ship Event (``write_rc_state.py auto-ship-event`` /
``append_auto_ship_event``) adds one ``## Auto-Ship Event`` block after
everything already in the file, keeps every existing byte, never overwrites
an earlier event, and refuses a multi-line or empty value, a non-numeric
trigger or a missing file without writing anything.

Design:
  - Writer-level tests import the module and work on files under pytest's
    ``tmp_path``.
  - The lifecycle test drives the shipped entry points (``cm/open-rc.sh``,
    ``cm/release.sh``, ``cm/cancel-rc.sh``) as real subprocesses, from a
    working directory outside the repository, under an environment rebuilt
    with ``build_scrubbed_env``. Every path lives under ``tmp_path``: a
    throwaway kanban root and a local git repository with no remote.
    ``push_to_remote = false`` keeps the scripts off origin entirely.
  - Each subprocess runs in its own process group, killed whole on timeout.
"""

from __future__ import annotations

import os
import pathlib
import re
import signal
import stat
import subprocess
import sys

import pytest
from tests.fixtures.binary_guard import require_binary
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.fixtures.section_reader_modules import copy_section_reader_modules

from pgai_agent_kanban.cm.read_state_field import load_release_state
from pgai_agent_kanban.cm.write_rc_state import (
    append_auto_ship_event,
    raise_last_released,
    render_release_state,
    restore_release_state_fields,
    update_release_state_fields,
)

_TEAM_DIR = pathlib.Path(__file__).resolve().parent.parent.parent  # team/
_CM_SCRIPTS = _TEAM_DIR / "scripts" / "cm"
_OPEN_RC = _CM_SCRIPTS / "open-rc.sh"
_RELEASE = _CM_SCRIPTS / "release.sh"
_CANCEL_RC = _CM_SCRIPTS / "cancel-rc.sh"
_WRITER = _TEAM_DIR / "pgai_agent_kanban" / "cm" / "write_rc_state.py"
_CM_PY_SRC = _TEAM_DIR / "pgai_agent_kanban" / "cm"

_PROJECT = "release-state-writer-fixture"
_TIMEOUT_SECONDS = 120

_FIELDS_IDLE = (
    "# Release State\n"
    "\n"
    "## Active RC\n"
    "none\n"
    "\n"
    "## RC Opened At\n"
    "none\n"
    "\n"
    "## RC Opened By Task\n"
    "none\n"
    "\n"
    "## Last Released\n"
    "v0.0.9\n"
)

# Two appended event blocks shaped as the CM helpers append them. The
# trailing spaces, the heading-shaped reason line and the multi-line body are
# deliberate: each is something a whole-file rewrite or a careless line
# editor would alter.
_EVENT_BLOCKS = (
    "\n"
    "## HALT Event\n"
    "Timestamp: 2026-01-02T03:04:05Z\n"
    "CM Task: cm-release.sh (automated)\n"
    "error: cm-release.fixture-halt\n"
    "message: fixture halt kept for the audit trail   \n"
    "remedy: rm projects/fixture/HALT\n"
    "\n"
    "## Operator Override\n"
    "Timestamp: 2026-01-02T04:05:06Z\n"
    "Version: v0.0.9\n"
    "Stop Overridden: cm-release.fixture-stop\n"
    "Reason: shipped by hand; quoted the field below verbatim\n"
    "## Last Released\n"
    "v9.9.9\n"
)


# ---------------------------------------------------------------------------
# Writer-level behaviour
# ---------------------------------------------------------------------------


def test_only_named_field_lines_change_and_events_are_kept(tmp_path: pathlib.Path) -> None:
    """Setting all four fields edits exactly their value lines; the event tail is untouched."""
    path = tmp_path / "release-state.md"
    path.write_text(_FIELDS_IDLE + _EVENT_BLOCKS, encoding="utf-8")

    update_release_state_fields(
        str(path),
        {
            "Active RC": "v0.1.0",
            "RC Opened At": "2026-02-01T00:00:00+00:00",
            "RC Opened By Task": "CM-fixture-open",
            "Last Released": "v0.0.9",
        },
    )

    text = path.read_text(encoding="utf-8")
    assert text.endswith(_EVENT_BLOCKS), text
    assert (
        text
        == _FIELDS_IDLE.replace("## Active RC\nnone\n", "## Active RC\nv0.1.0\n")
        .replace("## RC Opened At\nnone\n", "## RC Opened At\n2026-02-01T00:00:00+00:00\n")
        .replace("## RC Opened By Task\nnone\n", "## RC Opened By Task\nCM-fixture-open\n")
        + _EVENT_BLOCKS
    )
    assert load_release_state(str(path)) == {
        "Active RC": "v0.1.0",
        "RC Opened At": "2026-02-01T00:00:00+00:00",
        "RC Opened By Task": "CM-fixture-open",
        "Last Released": "v0.0.9",
    }


def test_missing_field_is_inserted_above_appended_blocks(tmp_path: pathlib.Path) -> None:
    """An absent schema heading is added beside its siblings, not inside or after an event.

    The override block quotes a '## Last Released' line; it must neither be
    edited nor be mistaken for the real field.
    """
    fields_without_last_released = _FIELDS_IDLE.split("\n## Last Released\n")[0] + "\n"
    path = tmp_path / "release-state.md"
    path.write_text(fields_without_last_released + _EVENT_BLOCKS, encoding="utf-8")

    update_release_state_fields(str(path), {"Last Released": "v0.1.0"})

    text = path.read_text(encoding="utf-8")
    assert text == fields_without_last_released + "\n## Last Released\nv0.1.0\n" + _EVENT_BLOCKS, text
    assert load_release_state(str(path))["Last Released"] == "v0.1.0"


def test_unnamed_fields_are_left_exactly_as_found(tmp_path: pathlib.Path) -> None:
    """Fields not passed to the writer keep their bytes, odd spacing included."""
    original = _FIELDS_IDLE.replace("## Last Released\nv0.0.9\n", "## Last Released\n\nv0.0.9  \n")
    rendered = render_release_state(original, {"Active RC": "v0.2.0"})
    assert rendered == original.replace("## Active RC\nnone\n", "## Active RC\nv0.2.0\n")


def test_missing_file_is_created_in_canonical_shape(tmp_path: pathlib.Path) -> None:
    """A file that does not exist yet is created with the title and all named fields."""
    path = tmp_path / "release-state.md"
    update_release_state_fields(
        str(path),
        {
            "Active RC": "none",
            "RC Opened At": "none",
            "RC Opened By Task": "none",
            "Last Released": "none",
        },
    )
    assert path.read_text(encoding="utf-8") == _FIELDS_IDLE.replace("v0.0.9", "none")
    assert stat.S_IMODE(path.stat().st_mode) & 0o600 == 0o600


def test_write_replaces_the_file_and_keeps_its_mode(tmp_path: pathlib.Path) -> None:
    """The write lands by rename (new inode), keeps permission bits, leaves no temp file."""
    state_dir = tmp_path / "project"
    state_dir.mkdir()
    path = state_dir / "release-state.md"
    path.write_text(_FIELDS_IDLE + _EVENT_BLOCKS, encoding="utf-8")
    path.chmod(0o640)
    inode_before = path.stat().st_ino

    update_release_state_fields(str(path), {"Active RC": "v0.1.0"})

    assert path.stat().st_ino != inode_before
    assert stat.S_IMODE(path.stat().st_mode) == 0o640
    assert sorted(p.name for p in state_dir.iterdir()) == ["release-state.md"]


def test_cli_refuses_an_empty_value_and_leaves_the_file_untouched(tmp_path: pathlib.Path) -> None:
    """An empty value would leave a file the loader refuses, so nothing is written."""
    path = tmp_path / "release-state.md"
    path.write_text(_FIELDS_IDLE + _EVENT_BLOCKS, encoding="utf-8")
    result = subprocess.run(
        [sys.executable, str(_WRITER), "release-state", str(path), "--active-rc", ""],
        capture_output=True,
        text=True,
        timeout=30,
        cwd=str(tmp_path),
    )
    assert result.returncode == 2, _diagnostic(result.returncode, result.stdout, result.stderr)
    assert "use 'none' for an unset field" in result.stderr
    assert path.read_text(encoding="utf-8") == _FIELDS_IDLE + _EVENT_BLOCKS


@pytest.mark.parametrize(
    ("version", "expected"),
    [
        pytest.param("v0.0.8", "v0.0.9", id="lower-version-keeps-the-field"),
        pytest.param("v0.0.9", "v0.0.9", id="same-version-keeps-the-field"),
        pytest.param("v0.0.10", "v0.0.10", id="higher-version-raises-it-as-semver"),
    ],
)
def test_raise_last_released_never_lowers_and_keeps_the_events(
    tmp_path: pathlib.Path, version: str, expected: str
) -> None:
    """The event tail's own '## Last Released / v9.9.9' lines are never read as the field."""
    path = tmp_path / "release-state.md"
    path.write_text(_FIELDS_IDLE + _EVENT_BLOCKS, encoding="utf-8")

    kept = raise_last_released(str(path), version, {"Active RC": "none"})

    assert kept == expected
    assert path.read_text(encoding="utf-8") == _FIELDS_IDLE.replace("v0.0.9", expected) + _EVENT_BLOCKS


def _writer_cli(tmp_path: pathlib.Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(_WRITER), "release-state", *args],
        capture_output=True,
        text=True,
        timeout=30,
        cwd=str(tmp_path),
    )


def test_cli_raise_last_released_prints_the_value_it_leaves(tmp_path: pathlib.Path) -> None:
    path = tmp_path / "release-state.md"
    path.write_text(_FIELDS_IDLE, encoding="utf-8")

    lower = _writer_cli(tmp_path, str(path), "--raise-last-released", "v0.0.8")
    higher = _writer_cli(tmp_path, str(path), "--raise-last-released", "v0.1.0")

    assert lower.returncode == 0, _diagnostic(lower.returncode, lower.stdout, lower.stderr)
    assert lower.stdout == "  Last Released kept at v0.0.9 (not lowered to v0.0.8)\n"
    assert higher.returncode == 0, _diagnostic(higher.returncode, higher.stdout, higher.stderr)
    assert higher.stdout == "  Last Released -> v0.1.0\n"
    assert path.read_text(encoding="utf-8") == _FIELDS_IDLE.replace("v0.0.9", "v0.1.0")


def test_cli_refuses_raise_last_released_with_last_released(tmp_path: pathlib.Path) -> None:
    path = tmp_path / "release-state.md"
    path.write_text(_FIELDS_IDLE, encoding="utf-8")

    result = _writer_cli(tmp_path, str(path), "--last-released", "v0.1.0", "--raise-last-released", "v0.1.0")

    assert result.returncode == 2, _diagnostic(result.returncode, result.stdout, result.stderr)
    assert "pass one of them" in result.stderr, result.stderr
    assert path.read_text(encoding="utf-8") == _FIELDS_IDLE


# ---------------------------------------------------------------------------
# Field rollback (``restore_release_state_fields`` / ``restore-fields``)
# ---------------------------------------------------------------------------

# A block another writer appends while an RC opens, shaped as HALT-AFTER
# promotion appends it (a leading blank line, then the heading).
_HALT_EVENT = (
    "\n"
    "## HALT Event\n"
    "- Timestamp: 2026-01-03T00:00:00Z\n"
    "- Trigger: HALT-AFTER rc auto-promotion\n"
    "- Event drained: rc (v0.0.9 shipped)\n"
    "- Promoted: HALT-AFTER \u2192 HALT\n"
)

_OPEN_FIELDS = {
    "Active RC": "v0.1.0",
    "RC Opened At": "2026-01-03T00:00:00+00:00",
    "RC Opened By Task": "CM-fixture-open-1",
    "Last Released": "v0.0.9",
}

# Run-start files the rollback must put back: the idle fields alone, with
# events already appended, without a final newline, and a fresh project's
# file that has no Last Released heading (the open inserts one).
_RUN_START_FILES = [
    pytest.param(_FIELDS_IDLE, id="fields-only"),
    pytest.param(_FIELDS_IDLE + _EVENT_BLOCKS, id="with-events"),
    pytest.param(_FIELDS_IDLE.rstrip("\n"), id="no-final-newline"),
    pytest.param(_FIELDS_IDLE.split("\n\n## Last Released")[0] + "\n", id="no-last-released"),
]


@pytest.mark.parametrize("run_start", _RUN_START_FILES)
def test_restore_puts_the_fields_back_and_keeps_a_block_appended_since(tmp_path: pathlib.Path, run_start: str) -> None:
    """Open's field write, another writer's append, then the rollback: the
    file is the run-start file with the appended block after it."""
    path = tmp_path / "release-state.md"
    path.write_text(run_start, encoding="utf-8")
    update_release_state_fields(str(path), _OPEN_FIELDS)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(_HALT_EVENT)

    restore_release_state_fields(str(path), run_start)

    separator = "" if run_start.endswith("\n") else "\n"
    assert path.read_text(encoding="utf-8") == run_start + separator + _HALT_EVENT


@pytest.mark.parametrize("run_start", _RUN_START_FILES)
def test_restore_with_nothing_appended_is_the_run_start_file_byte_for_byte(
    tmp_path: pathlib.Path, run_start: str
) -> None:
    path = tmp_path / "release-state.md"
    path.write_text(run_start, encoding="utf-8")
    path.chmod(0o640)
    update_release_state_fields(str(path), _OPEN_FIELDS)

    restore_release_state_fields(str(path), run_start)

    assert path.read_bytes() == run_start.encode("utf-8")
    assert stat.S_IMODE(path.stat().st_mode) == 0o640
    assert not list(tmp_path.glob(".release-state.*")), "a scratch file was left beside the file"


def test_restore_recreates_a_missing_file_from_the_snapshot(tmp_path: pathlib.Path) -> None:
    path = tmp_path / "release-state.md"

    restore_release_state_fields(str(path), _FIELDS_IDLE + _EVENT_BLOCKS)

    assert path.read_text(encoding="utf-8") == _FIELDS_IDLE + _EVENT_BLOCKS


@pytest.mark.parametrize("source", ["stdin", "file"])
def test_cli_restore_fields_takes_the_snapshot_from_stdin_or_a_file(tmp_path: pathlib.Path, source: str) -> None:
    path = tmp_path / "release-state.md"
    path.write_text(_FIELDS_IDLE, encoding="utf-8")
    update_release_state_fields(str(path), _OPEN_FIELDS)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(_HALT_EVENT)
    snapshot = tmp_path / "snapshot.md"
    snapshot.write_text(_FIELDS_IDLE, encoding="utf-8")

    result = subprocess.run(
        [sys.executable, str(_WRITER), "restore-fields", str(path), "--snapshot", "-" if source == "stdin" else str(snapshot)],
        input=_FIELDS_IDLE if source == "stdin" else None,
        capture_output=True,
        text=True,
        timeout=30,
        cwd=str(tmp_path),
    )

    assert result.returncode == 0, _diagnostic(result.returncode, result.stdout, result.stderr)
    assert result.stdout == ""
    assert path.read_text(encoding="utf-8") == _FIELDS_IDLE + _HALT_EVENT


def test_cli_restore_fields_refuses_an_unreadable_snapshot(tmp_path: pathlib.Path) -> None:
    path = tmp_path / "release-state.md"
    path.write_text(_FIELDS_IDLE, encoding="utf-8")

    result = subprocess.run(
        [sys.executable, str(_WRITER), "restore-fields", str(path), "--snapshot", str(tmp_path / "absent.md")],
        capture_output=True,
        text=True,
        timeout=30,
        cwd=str(tmp_path),
    )

    assert result.returncode == 2, _diagnostic(result.returncode, result.stdout, result.stderr)
    assert "cannot read the snapshot" in result.stderr, result.stderr
    assert path.read_text(encoding="utf-8") == _FIELDS_IDLE


# ---------------------------------------------------------------------------
# Auto-Ship Event append (``append_auto_ship_event`` / ``auto-ship-event``)
# ---------------------------------------------------------------------------

# The four schema fields followed by one Operator Override, shaped as the
# release script appends it.
_FIELDS_WITH_OVERRIDE = (
    _FIELDS_IDLE
    + "\n"
    + "## Operator Override\n"
    + "Timestamp: 2026-01-02T04:05:06Z\n"
    + "Version: v0.0.9\n"
    + "Stop Overridden: cm-release.trigger-2.systemic-risk-high\n"
    + "Reason: shipped by hand   \n"
)

_TRIGGER_2_EVENT = dict(
    timestamp="2026-02-03T04:05:06Z",
    version="v0.1.0",
    trigger=2,
    error_key="cm-release.trigger-2.systemic-risk-high",
    ship_posture="always",
    tester_task="TESTER-fixture-verify",
)
_TRIGGER_2_BLOCK = (
    "## Auto-Ship Event\n"
    "Timestamp: 2026-02-03T04:05:06Z\n"
    "Version: v0.1.0\n"
    "Trigger: 2\n"
    "Error Key: cm-release.trigger-2.systemic-risk-high\n"
    "Ship Posture: always\n"
    "TESTER Task: TESTER-fixture-verify\n"
)
_TRIGGER_8_EVENT = dict(
    timestamp="2026-03-04T05:06:07Z",
    version="v0.2.0",
    trigger="8",
    error_key="cm-release.trigger-8.last-3-rcs-non-functional",
    ship_posture="always",
    tester_task="TESTER-fixture-verify-2",
    filed_bug="BUG-fixture-repeated-non-functional.md",
)
_TRIGGER_8_BLOCK = (
    "## Auto-Ship Event\n"
    "Timestamp: 2026-03-04T05:06:07Z\n"
    "Version: v0.2.0\n"
    "Trigger: 8\n"
    "Error Key: cm-release.trigger-8.last-3-rcs-non-functional\n"
    "Ship Posture: always\n"
    "TESTER Task: TESTER-fixture-verify-2\n"
    "Filed Bug: BUG-fixture-repeated-non-functional.md\n"
)
_LOADED_IDLE = {
    "Active RC": "none",
    "RC Opened At": "none",
    "RC Opened By Task": "none",
    "Last Released": "v0.0.9",
}


def test_auto_ship_event_appends_after_override_and_keeps_every_byte(tmp_path: pathlib.Path) -> None:
    """The event lands after the fields and the override, one blank line apart, and nothing before it moves."""
    path = tmp_path / "release-state.md"
    path.write_text(_FIELDS_WITH_OVERRIDE, encoding="utf-8")

    block = append_auto_ship_event(str(path), **_TRIGGER_2_EVENT)

    assert block == _TRIGGER_2_BLOCK
    assert path.read_text(encoding="utf-8") == _FIELDS_WITH_OVERRIDE + "\n" + _TRIGGER_2_BLOCK
    assert load_release_state(str(path)) == _LOADED_IDLE


def test_second_auto_ship_event_adds_a_second_block(tmp_path: pathlib.Path) -> None:
    """A second append keeps the first event intact and adds its own block after it."""
    path = tmp_path / "release-state.md"
    path.write_text(_FIELDS_WITH_OVERRIDE, encoding="utf-8")

    append_auto_ship_event(str(path), **_TRIGGER_2_EVENT)
    append_auto_ship_event(str(path), **_TRIGGER_8_EVENT)

    text = path.read_text(encoding="utf-8")
    assert text == _FIELDS_WITH_OVERRIDE + "\n" + _TRIGGER_2_BLOCK + "\n" + _TRIGGER_8_BLOCK
    assert text.count("## Auto-Ship Event\n") == 2
    assert load_release_state(str(path)) == _LOADED_IDLE


@pytest.mark.parametrize(
    "existing, separator",
    [
        pytest.param(_FIELDS_IDLE, "\n", id="ends_in_newline"),
        pytest.param(_FIELDS_IDLE + "\n", "", id="already_ends_in_blank_line"),
        pytest.param(_FIELDS_IDLE.rstrip("\n"), "\n\n", id="last_line_unterminated"),
    ],
)
def test_auto_ship_event_separator_adds_bytes_and_never_changes_them(
    tmp_path: pathlib.Path, existing: str, separator: str
) -> None:
    """Whatever the file ends in, its bytes are an exact prefix and one blank line precedes the event."""
    path = tmp_path / "release-state.md"
    path.write_text(existing, encoding="utf-8")
    append_auto_ship_event(str(path), **_TRIGGER_2_EVENT)
    assert path.read_text(encoding="utf-8") == existing + separator + _TRIGGER_2_BLOCK


def test_field_writer_after_an_event_keeps_it_and_inserts_fields_above(tmp_path: pathlib.Path) -> None:
    """A later RC open or release edits only the fields; an absent field goes above the event, never inside it."""
    without_last_released = _FIELDS_IDLE.split("\n## Last Released\n")[0] + "\n"
    path = tmp_path / "release-state.md"
    path.write_text(without_last_released, encoding="utf-8")
    append_auto_ship_event(str(path), **_TRIGGER_2_EVENT)

    update_release_state_fields(str(path), {"Active RC": "v0.2.0", "Last Released": "v0.1.0"})

    assert path.read_text(encoding="utf-8") == (
        without_last_released.replace("## Active RC\nnone\n", "## Active RC\nv0.2.0\n")
        + "## Last Released\nv0.1.0\n\n"
        + _TRIGGER_2_BLOCK
    )


def test_auto_ship_event_default_timestamp_is_utc_seconds(tmp_path: pathlib.Path) -> None:
    path = tmp_path / "release-state.md"
    path.write_text(_FIELDS_IDLE, encoding="utf-8")
    event = {k: v for k, v in _TRIGGER_2_EVENT.items() if k != "timestamp"}
    block = append_auto_ship_event(str(path), **event)
    assert re.search(r"^Timestamp: \d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$", block, re.M), block


def test_auto_ship_event_keeps_mode_and_leaves_no_temp_file(tmp_path: pathlib.Path) -> None:
    state_dir = tmp_path / "project"
    state_dir.mkdir()
    path = state_dir / "release-state.md"
    path.write_text(_FIELDS_IDLE, encoding="utf-8")
    path.chmod(0o640)
    append_auto_ship_event(str(path), **_TRIGGER_2_EVENT)
    assert stat.S_IMODE(path.stat().st_mode) == 0o640
    assert sorted(p.name for p in state_dir.iterdir()) == ["release-state.md"]


@pytest.mark.parametrize(
    "override, message_part",
    [
        pytest.param(
            {"version": "v0.1.0\n## Last Released\nv9.9.9"},
            "'Version' needs a single-line",
            id="multi_line_value_could_plant_a_heading",
        ),
        pytest.param({"error_key": "   "}, "'Error Key' needs a single-line", id="blank_value"),
        pytest.param({"tester_task": None}, "'TESTER Task' needs a single-line", id="missing_value"),
        pytest.param({"filed_bug": ""}, "'Filed Bug' needs a single-line", id="empty_filed_bug"),
        pytest.param({"trigger": "two"}, "positive whole number", id="trigger_not_a_number"),
        pytest.param({"trigger": 0}, "positive whole number", id="trigger_zero"),
        pytest.param({"trigger": "-3"}, "positive whole number", id="trigger_negative"),
    ],
)
def test_auto_ship_event_refuses_bad_values_and_writes_nothing(
    tmp_path: pathlib.Path, override: dict, message_part: str
) -> None:
    path = tmp_path / "release-state.md"
    path.write_text(_FIELDS_WITH_OVERRIDE, encoding="utf-8")
    with pytest.raises(ValueError, match=re.escape(message_part)):
        append_auto_ship_event(str(path), **{**_TRIGGER_2_EVENT, **override})
    assert path.read_text(encoding="utf-8") == _FIELDS_WITH_OVERRIDE


def test_auto_ship_event_refuses_a_missing_file_and_creates_nothing(tmp_path: pathlib.Path) -> None:
    path = tmp_path / "release-state.md"
    with pytest.raises(FileNotFoundError):
        append_auto_ship_event(str(path), **_TRIGGER_2_EVENT)
    assert not path.exists()


def _event_cli(tmp_path: pathlib.Path, path: pathlib.Path, *extra: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(_WRITER), "auto-ship-event", str(path), *extra],
        capture_output=True,
        text=True,
        timeout=30,
        cwd=str(tmp_path),
    )


_TRIGGER_8_ARGV = (
    "--version",
    "v0.2.0",
    "--trigger",
    "8",
    "--error-key",
    "cm-release.trigger-8.last-3-rcs-non-functional",
    "--ship-posture",
    "always",
    "--tester-task",
    "TESTER-fixture-verify-2",
    "--filed-bug",
    "BUG-fixture-repeated-non-functional.md",
    "--timestamp",
    "2026-03-04T05:06:07Z",
)


def test_cli_auto_ship_event_appends_the_same_block_as_the_function(tmp_path: pathlib.Path) -> None:
    path = tmp_path / "release-state.md"
    path.write_text(_FIELDS_WITH_OVERRIDE, encoding="utf-8")
    result = _event_cli(tmp_path, path, *_TRIGGER_8_ARGV)
    assert result.returncode == 0, _diagnostic(result.returncode, result.stdout, result.stderr)
    assert path.read_text(encoding="utf-8") == _FIELDS_WITH_OVERRIDE + "\n" + _TRIGGER_8_BLOCK


@pytest.mark.parametrize(
    "replace, stderr_part",
    [
        pytest.param(("--trigger", "eight"), "positive whole number", id="bad_trigger"),
        pytest.param(("--ship-posture", ""), "'Ship Posture' needs a single-line", id="empty_posture"),
    ],
)
def test_cli_auto_ship_event_refuses_bad_values_and_leaves_the_file_untouched(
    tmp_path: pathlib.Path, replace: tuple, stderr_part: str
) -> None:
    path = tmp_path / "release-state.md"
    path.write_text(_FIELDS_WITH_OVERRIDE, encoding="utf-8")
    argv = list(_TRIGGER_8_ARGV)
    argv[argv.index(replace[0]) + 1] = replace[1]
    result = _event_cli(tmp_path, path, *argv)
    assert result.returncode == 2, _diagnostic(result.returncode, result.stdout, result.stderr)
    assert stderr_part in result.stderr
    assert path.read_text(encoding="utf-8") == _FIELDS_WITH_OVERRIDE


def test_cli_auto_ship_event_refuses_a_missing_file(tmp_path: pathlib.Path) -> None:
    path = tmp_path / "release-state.md"
    result = _event_cli(tmp_path, path, *_TRIGGER_8_ARGV)
    assert result.returncode == 2, _diagnostic(result.returncode, result.stdout, result.stderr)
    assert f"release-state.md not found: {path}" in result.stderr
    assert not path.exists()


# ---------------------------------------------------------------------------
# Lifecycle through the shipped entry points
# ---------------------------------------------------------------------------


def _git(repo: pathlib.Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()


def _build_repo(tmp_path: pathlib.Path) -> pathlib.Path:
    """A local repo on ``main`` with no remote."""
    repo = tmp_path / "dev_repo"
    repo.mkdir()
    _git(repo, "init", "--initial-branch=main")
    _git(repo, "config", "--local", "user.email", "test@pgai.local")
    _git(repo, "config", "--local", "user.name", "PGAI Test")
    (repo / "README.md").write_text("# fixture\n", encoding="utf-8")
    # The changelog writer reads this manifest; empty means nothing published.
    (repo / "release-notes").mkdir()
    (repo / "release-notes" / "PUBLISHED").write_text("", encoding="utf-8")
    _git(repo, "add", "README.md", "release-notes/PUBLISHED")
    _git(repo, "commit", "-m", "Initial commit")
    return repo


def _build_kanban_root(tmp_path: pathlib.Path, repo: pathlib.Path) -> pathlib.Path:
    """A throwaway kanban root whose release-state.md carries two event blocks."""
    root = tmp_path / "kanban_root"
    proj = root / "projects" / _PROJECT
    (proj / "tasks" / "queues").mkdir(parents=True)
    (proj / "release-state").mkdir()
    for sub in ("logs", "locks", "tmp"):
        (root / sub).mkdir()

    (root / "kanban.cfg").write_text("[paths]\n\n[chain]\npm_mode = automatic\n", encoding="utf-8")
    (root / "projects.cfg").write_text(f"[project:{_PROJECT}]\npriority=1\nenabled=true\n", encoding="utf-8")
    (proj / "project.cfg").write_text(
        "[project]\n"
        f"project_name = {_PROJECT}\n"
        f"dev_tree_path = {repo}\n"
        "workflow_type = release\n"
        "is_self_build = false\n"
        "push_to_remote = false\n"
        "\n"
        "[versioning]\n"
        "max_patch = 99\n"
        "max_minor = 9\n"
        "max_major = 0\n",
        encoding="utf-8",
    )
    (proj / "release-state.md").write_text(_FIELDS_IDLE + _EVENT_BLOCKS, encoding="utf-8")

    # The CM scripts reach their python helpers under the kanban root, as the
    # live install lays them out.
    cm_dir = root / "pgai_agent_kanban" / "cm"
    cm_dir.mkdir(parents=True)
    for src in _CM_PY_SRC.glob("*.py"):
        (cm_dir / src.name).write_text(src.read_text(encoding="utf-8"), encoding="utf-8")
    copy_section_reader_modules(cm_dir.parent)
    return root


def _add_passing_tester_task(root: pathlib.Path, version: str) -> None:
    """A DONE TESTER task with a PASS / low-risk report, which release.sh requires."""
    task_id = f"TESTER-20260101-001-verify-{version.replace('.', '-')}"
    task_dir = root / "projects" / _PROJECT / "tasks" / task_id
    (task_dir / "artifacts").mkdir(parents=True)
    (task_dir / "README.md").write_text(
        f"# {task_id}\n\n## Role\nTESTER\n\n## Release Version\n{version}\n",
        encoding="utf-8",
    )
    (task_dir / "status.md").write_text("# Status\n\n## State\nDONE\n\n## Summary\nfixture\n", encoding="utf-8")
    (task_dir / "artifacts" / "report.md").write_text(
        f"# TESTER Report for {version}\n\n"
        "## Recommendation\nPASS\n\n"
        "## Systemic Risk\nlow\n\n"
        "## Summary\nAll checks passed.\n",
        encoding="utf-8",
    )


def _commit_on_rc_branch(repo: pathlib.Path, version: str) -> None:
    """Stand-in for coder work merged into the RC branch."""
    _git(repo, "checkout", f"rc/{version}")
    (repo / f"feature-{version}.txt").write_text("feature\n", encoding="utf-8")
    _git(repo, "add", f"feature-{version}.txt")
    _git(repo, "commit", "-m", f"feature for {version}")
    _git(repo, "checkout", "main")


def _env(
    tmp_path: pathlib.Path,
    root: pathlib.Path,
    repo: pathlib.Path,
    *,
    path_dirs: tuple[pathlib.Path, ...] = (),
    extra_env: dict | None = None,
) -> dict:
    """The scrubbed environment the CM scripts run under; *path_dirs* go first on PATH."""
    (tmp_path / "home").mkdir(exist_ok=True)
    return build_scrubbed_env(
        home_dir=tmp_path / "home",
        # The interpreter running this suite, so the scripts' python3 has the
        # version the tree is written for.
        extra_path_dirs=[*path_dirs, pathlib.Path(sys.executable).parent],
        extra_env={
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(root),
            "KANBAN_ROOT": str(root),
            "TEAM_ROOT": str(root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(root / "tmp"),
            "PGAI_PROJECT_NAME": _PROJECT,
            "REPO_ROOT": str(repo),
            **(extra_env or {}),
        },
    )


def _run(
    tmp_path: pathlib.Path,
    root: pathlib.Path,
    repo: pathlib.Path,
    argv: list[str],
    *,
    path_dirs: tuple[pathlib.Path, ...] = (),
    extra_env: dict | None = None,
):
    foreign_cwd = tmp_path / "elsewhere"
    foreign_cwd.mkdir(exist_ok=True)
    env = _env(tmp_path, root, repo, path_dirs=path_dirs, extra_env=extra_env)
    proc = subprocess.Popen(
        ["bash", *argv],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
        cwd=str(foreign_cwd),
        start_new_session=True,
    )
    try:
        stdout, stderr = proc.communicate(timeout=_TIMEOUT_SECONDS)
    except subprocess.TimeoutExpired:
        os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
        proc.communicate()
        raise
    return proc.returncode, stdout, stderr


def _diagnostic(rc: int, stdout: str, stderr: str) -> str:
    return f"exit={rc}\n--- stdout ---\n{stdout}\n--- stderr ---\n{stderr}"


def _assert_step_result(state_path: pathlib.Path, step: str, run, expected: dict) -> None:
    """Events kept byte-for-byte, fields set as expected, loader accepts the file."""
    rc, stdout, stderr = run
    diag = _diagnostic(rc, stdout, stderr)
    assert rc == 0, f"{step} failed\n{diag}"
    text = state_path.read_text(encoding="utf-8")
    assert _EVENT_BLOCKS in text, (
        f"{step} did not keep the appended event blocks byte-for-byte\n" f"--- release-state.md ---\n{text}\n{diag}"
    )
    assert text.index("## Active RC") < text.index("## HALT Event"), text
    loaded = load_release_state(str(state_path))
    for heading, want in expected.items():
        got = loaded[heading]
        if want is _TIMESTAMP:
            assert re.fullmatch(
                r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}([+-]\d{2}:\d{2}|Z)?", got
            ), f"{step}: '## {heading}' is {got!r}, expected a timestamp\n{text}"
        else:
            assert got == want, f"{step}: '## {heading}' is {got!r}, expected {want!r}\n{text}"


_TIMESTAMP = object()


def test_open_release_open_cancel_keep_event_blocks(tmp_path: pathlib.Path) -> None:
    """open-rc, release, open-rc again and cancel-rc each keep both event blocks
    byte-for-byte and leave the four fields at that step's values."""
    require_binary("git", label="release-state-field-writer")
    repo = _build_repo(tmp_path)
    root = _build_kanban_root(tmp_path, repo)
    state = root / "projects" / _PROJECT / "release-state.md"

    _assert_step_result(
        state,
        "open-rc v0.1.0",
        _run(tmp_path, root, repo, [str(_OPEN_RC), "--project", _PROJECT, "v0.1.0", "CM-fixture-open-1"]),
        {
            "Active RC": "v0.1.0",
            "RC Opened At": _TIMESTAMP,
            "RC Opened By Task": "CM-fixture-open-1",
            "Last Released": "v0.0.9",
        },
    )

    _commit_on_rc_branch(repo, "v0.1.0")
    _add_passing_tester_task(root, "v0.1.0")
    _assert_step_result(
        state,
        "release v0.1.0",
        _run(tmp_path, root, repo, [str(_RELEASE), "--project", _PROJECT]),
        {"Active RC": "none", "RC Opened At": "none", "RC Opened By Task": "none", "Last Released": "v0.1.0"},
    )

    _assert_step_result(
        state,
        "open-rc v0.2.0",
        _run(tmp_path, root, repo, [str(_OPEN_RC), "--project", _PROJECT, "v0.2.0", "CM-fixture-open-2"]),
        {
            "Active RC": "v0.2.0",
            "RC Opened At": _TIMESTAMP,
            "RC Opened By Task": "CM-fixture-open-2",
            "Last Released": "v0.1.0",
        },
    )

    _assert_step_result(
        state,
        "cancel-rc v0.2.0",
        _run(tmp_path, root, repo, [str(_CANCEL_RC), "--project", _PROJECT, "--key", "v0.2.0", "--yes"]),
        {"Active RC": "none", "RC Opened At": "none", "RC Opened By Task": "none", "Last Released": "v0.1.0"},
    )


# ---------------------------------------------------------------------------
# open-rc.sh: the rollback keeps appended blocks; the repo lock serialises
# ---------------------------------------------------------------------------

_LOCK_PROVENANCE_SH = _TEAM_DIR / "scripts" / "lib" / "lock_provenance.sh"
_OPEN_TASK = "CM-fixture-open-1"


def _git_shim(tmp_path: pathlib.Path, needle: str, act: str) -> pathlib.Path:
    """A PATH directory whose git runs the shell snippet *act* when its
    arguments contain *needle*, then (unless *act* exits) the real git."""
    exec_path = subprocess.run(["git", "--exec-path"], capture_output=True, text=True, check=True).stdout.strip()
    shims = tmp_path / "shims"
    shims.mkdir(exist_ok=True)
    shim = shims / "git"
    shim.write_text(
        f'#!/usr/bin/env bash\ncase " $* " in *"{needle}"*) {act} ;; esac\nexec "{exec_path}/git" "$@"\n',
        encoding="utf-8",
    )
    shim.chmod(0o755)
    return shims


@pytest.mark.parametrize("run_start", [_FIELDS_IDLE, _FIELDS_IDLE + _EVENT_BLOCKS], ids=["fields-only", "with-events"])
@pytest.mark.parametrize(
    ("append_on", "fail_on"),
    [(" checkout -b ", " checkout -b "), (" checkout main ", " checkout -b ")],
    ids=["appended-after-the-field-write", "appended-before-the-field-write"],
)
def test_failed_open_keeps_a_block_appended_meanwhile_and_restores_the_rc_fields(
    tmp_path: pathlib.Path, run_start: str, append_on: str, fail_on: str
) -> None:
    """A writer appends a ## HALT Event after open-rc's snapshot, and a later
    step (the branch cut) fails: the rollback keeps the block and puts Active
    RC, RC Opened At and RC Opened By Task back to their run-start values."""
    require_binary("git", label="release-state-field-writer")
    repo = _build_repo(tmp_path)
    root = _build_kanban_root(tmp_path, repo)
    state = root / "projects" / _PROJECT / "release-state.md"
    state.write_text(run_start, encoding="utf-8")
    halt = tmp_path / "halt-event.txt"
    halt.write_text(_HALT_EVENT, encoding="utf-8")
    append = f'cat "{halt}" >> "{state}"'
    act = f"{append}; exit 1" if append_on == fail_on else append
    if append_on != fail_on:
        act = f'{append} ;; *"{fail_on}"*) exit 1'
    shims = _git_shim(tmp_path, append_on, act)

    rc, stdout, stderr = _run(
        tmp_path, root, repo, [str(_OPEN_RC), "--project", _PROJECT, "v0.1.0", _OPEN_TASK], path_dirs=(shims,)
    )

    diag = _diagnostic(rc, stdout, stderr)
    assert rc == 1, diag
    assert "attempting rollback" in stderr and "Rolled back: project-scoped release-state.md restored." in stderr, diag
    assert "WARNING" not in stderr, diag
    assert state.read_text(encoding="utf-8") == run_start + _HALT_EVENT, diag
    loaded = load_release_state(str(state))
    assert (loaded["Active RC"], loaded["RC Opened At"], loaded["RC Opened By Task"]) == ("none", "none", "none")
    assert not (root / "locks" / f"repo-wake-{_PROJECT}.lock").exists(), "the open's own lock was not released"


def _start_lock_holder(
    tmp_path: pathlib.Path, root: pathlib.Path, repo: pathlib.Path, *, task: str = "none", then: str = ""
) -> subprocess.Popen:
    """A separate process -- not an ancestor of the open -- that takes the
    project's repo lock, says "held", waits for a line on stdin, runs *then*
    and lets go."""
    lock = root / "locks" / f"repo-wake-{_PROJECT}.lock"
    script = (
        f'source "{_LOCK_PROVENANCE_SH}"\n'
        'fd=""\n'
        f'pgai_lock_acquire "{lock}" fixture "$$" fixture-writer "{task}" fd || exit 3\n'
        'echo held\n'
        'read -r _\n'
        f'{then}\n'
        f'pgai_lock_release "{lock}" "$fd"\n'
    )
    holder = subprocess.Popen(
        ["bash", "-c", script],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
        env=_env(tmp_path, root, repo),
        start_new_session=True,
    )
    assert holder.stdout.readline() == "held\n"
    return holder


def _start_open(tmp_path: pathlib.Path, root: pathlib.Path, repo: pathlib.Path, *, wait: str) -> subprocess.Popen:
    return subprocess.Popen(
        ["bash", str(_OPEN_RC), "--project", _PROJECT, "v0.1.0", _OPEN_TASK],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=_env(tmp_path, root, repo, extra_env={"LOCK_WAIT_SECONDS": wait}),
        start_new_session=True,
    )


def test_hand_run_open_waits_for_another_lock_holder_and_keeps_its_block(tmp_path: pathlib.Path) -> None:
    """While another process holds the repo lock the open waits; the holder
    appends a ## HALT Event and lets go, and the open's field write keeps it."""
    require_binary("git", label="release-state-field-writer")
    repo = _build_repo(tmp_path)
    root = _build_kanban_root(tmp_path, repo)
    state = root / "projects" / _PROJECT / "release-state.md"
    halt = tmp_path / "halt-event.txt"
    halt.write_text(_HALT_EVENT, encoding="utf-8")
    holder = _start_lock_holder(tmp_path, root, repo, then=f'cat "{halt}" >> "{state}"')
    opener = _start_open(tmp_path, root, repo, wait="60")
    try:
        waiting = opener.stdout.readline()
        while waiting and "waiting up to" not in waiting:
            waiting = opener.stdout.readline()
        assert waiting.startswith("[cm-open-rc] waiting up to 60s (lock_wait_seconds) for the repo lock "), waiting
        assert "held by holder=fixture pid=" in waiting and "op=fixture-writer" in waiting, waiting
        holder.communicate("go\n", timeout=_TIMEOUT_SECONDS)
        stdout, stderr = opener.communicate(timeout=_TIMEOUT_SECONDS)
    finally:
        for proc in (holder, opener):
            if proc.poll() is None:
                os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
                proc.communicate()

    diag = _diagnostic(opener.returncode, stdout, stderr)
    assert holder.returncode == 0
    assert opener.returncode == 0, diag
    assert "[cm-open-rc] repo lock acquired after waiting." in stdout, diag
    text = state.read_text(encoding="utf-8")
    assert text.endswith(_EVENT_BLOCKS + _HALT_EVENT), text
    assert load_release_state(str(state))["Active RC"] == "v0.1.0", text
    assert not (root / "locks" / f"repo-wake-{_PROJECT}.lock").exists(), "the open's lock was not released"


def test_hand_run_open_refuses_when_another_holder_keeps_the_lock(tmp_path: pathlib.Path) -> None:
    """With the wait spent (LOCK_WAIT_SECONDS=0) the open refuses with
    cm-open-rc.repo-lock-busy, names the holder, offers a runnable longer
    wait, and changes nothing."""
    require_binary("git", label="release-state-field-writer")
    repo = _build_repo(tmp_path)
    root = _build_kanban_root(tmp_path, repo)
    state = root / "projects" / _PROJECT / "release-state.md"
    before = state.read_bytes()
    holder = _start_lock_holder(tmp_path, root, repo)
    try:
        rc, stdout, stderr = _run(
            tmp_path,
            root,
            repo,
            [str(_OPEN_RC), "--project", _PROJECT, "v0.1.0", _OPEN_TASK],
            extra_env={"LOCK_WAIT_SECONDS": "0"},
        )
    finally:
        holder.communicate("go\n", timeout=_TIMEOUT_SECONDS)

    diag = _diagnostic(rc, stdout, stderr)
    assert rc == 1, diag
    assert "error:   cm-open-rc.repo-lock-busy" in stderr, diag
    assert "holder=fixture pid=" in stderr and "op=fixture-writer task=none" in stderr, diag
    assert f"remedy:  LOCK_WAIT_SECONDS=600 '{root}/scripts/cm/open-rc.sh' --project '{_PROJECT}' 'v0.1.0' '{_OPEN_TASK}'" in stderr, diag
    assert state.read_bytes() == before
    assert _git(repo, "branch", "--list", "rc/*") == ""


@pytest.mark.parametrize("chain", ["ancestor", "same-task"])
def test_open_under_its_own_wake_chain_lock_does_not_wait(tmp_path: pathlib.Path, chain: str) -> None:
    """A lock held by an ancestor of the open (the wake chain it runs inside),
    or one whose record names the open's own task id and a live pid, is the
    chain's own hold: the open runs under it at once and leaves the record."""
    require_binary("git", label="release-state-field-writer")
    repo = _build_repo(tmp_path)
    root = _build_kanban_root(tmp_path, repo)
    state = root / "projects" / _PROJECT / "release-state.md"
    lock = root / "locks" / f"repo-wake-{_PROJECT}.lock"
    open_argv = [str(_OPEN_RC), "--project", _PROJECT, "v0.1.0", _OPEN_TASK]
    if chain == "ancestor":
        chain_script = (
            f'source "{_LOCK_PROVENANCE_SH}"\n'
            'fd=""\n'
            f'pgai_lock_acquire "{lock}" fixture "$$" "wake-chain:{_PROJECT}" none fd || exit 3\n'
            'rc=0; bash "$@" || rc=$?\n'
            f'grep -qx "pid=$$" "{lock}" || {{ echo "chain record changed" >&2; exit 4; }}\n'
            f'pgai_lock_release "{lock}" "$fd"\n'
            'exit "$rc"\n'
        )
        rc, stdout, stderr = _run(
            tmp_path, root, repo, ["-c", chain_script, "chain", *open_argv], extra_env={"LOCK_WAIT_SECONDS": "0"}
        )
    else:
        holder = _start_lock_holder(tmp_path, root, repo, task=_OPEN_TASK)
        try:
            rc, stdout, stderr = _run(tmp_path, root, repo, open_argv, extra_env={"LOCK_WAIT_SECONDS": "0"})
            assert f"task={_OPEN_TASK}" in lock.read_text(encoding="utf-8")
        finally:
            holder.communicate("go\n", timeout=_TIMEOUT_SECONDS)

    diag = _diagnostic(rc, stdout, stderr)
    assert rc == 0, diag
    assert "is held by the wake chain this run belongs to (holder=fixture pid=" in stdout, diag
    assert "waiting up to" not in stdout and "repo-lock-busy" not in stderr, diag
    assert load_release_state(str(state))["Active RC"] == "v0.1.0"
