"""Tests of team/pgai_agent_kanban/overwatch/halt_clearing.py: when the cause of a chain HALT is resolved."""

from __future__ import annotations

import json
import pathlib

import pytest

from pgai_agent_kanban.overwatch.halt_clearing import (
    check_notes_status_green,
    check_rc_cancelled,
    check_task_reset,
    halt_written_at,
)
from tests.fixtures.two_project import add_registered_project

_VERSION = "v1.1.0"
_BRANCH = f"ai_rc/{_VERSION}"
_BUG = "BUG-0007-example.md"
_TASK = "TESTER-20260101-004-verify"


@pytest.fixture
def project(two_project_root: pathlib.Path) -> pathlib.Path:
    """A project with a CM HALT from noon, whose release was cancelled at 13:00 with all its work returned."""
    folder = add_registered_project(two_project_root, "demo")
    (folder / "HALT").write_text("# HALT created by CM at 2026-01-15T12:00:00Z: stopped\n", encoding="utf-8")
    for name in ("bugs", "requirements", "release-state"):
        (folder / name).mkdir()
    _record_cancel(folder, "2026-01-15T13:00:00Z")
    (folder / "bugs" / _BUG).write_text("# BUG-0007\n\n## Status\nopen\n", encoding="utf-8")
    return folder


def _record_cancel(project: pathlib.Path, closed_at: str) -> None:
    record = {"rc": _VERSION, "outcome": "cancelled", "closed_at": closed_at, "cargo": [f"bugs/{_BUG}"]}
    (project / "release-state" / f"{_VERSION}.json").write_text(json.dumps(record), encoding="utf-8")


def _open_an_rc(project: pathlib.Path) -> None:
    state = project / "release-state.md"
    state.write_text(state.read_text(encoding="utf-8").replace("none", "v1.2.0", 1), encoding="utf-8")


def _leave_the_cargo_running(project: pathlib.Path) -> None:
    (project / "bugs" / _BUG).write_text("# BUG-0007\n\n## Status\nrunning\n", encoding="utf-8")


def _requirements_file(project: pathlib.Path, extra: str = "") -> None:
    text = f"# Release\n\n## Status\nrunning\n{extra}"
    (project / "requirements" / f"{_VERSION}-work.md").write_text(text, encoding="utf-8")


def _rc_cancelled(project: pathlib.Path) -> bool:
    return check_rc_cancelled(project, halt_written_at(project / "HALT")).passed


@pytest.mark.rule("OVW-12")
@pytest.mark.parametrize(
    "arrange",
    [
        pytest.param(lambda project: None, id="everything-returned"),
        pytest.param(
            lambda project: _requirements_file(project, f"\n## Bundled Items\n- bugs/{_BUG}\n"),
            id="a-generated-bundle-still-reads-running",
        ),
    ],
)
def test_a_release_cancelled_after_the_halt_with_its_work_returned_resolves_the_cause(project, arrange):
    arrange(project)

    assert _rc_cancelled(project)


@pytest.mark.rule("OVW-12")
@pytest.mark.parametrize(
    "arrange",
    [
        pytest.param(_open_an_rc, id="an-rc-is-open"),
        pytest.param(lambda project: _record_cancel(project, "2026-01-15T11:00:00Z"), id="cancelled-before-the-halt"),
        pytest.param(_leave_the_cargo_running, id="cargo-still-running"),
        pytest.param(_requirements_file, id="the-operators-requirements-file-still-running"),
    ],
)
def test_the_cause_stays_open_while_the_cancel_is_missing_or_incomplete(project, arrange):
    arrange(project)

    assert not _rc_cancelled(project)


# Bytes that are not UTF-8: a curly quote pasted from a Windows program (0x92) and a stray 0xFF.
_NOT_UTF8 = b"It\x92s slow \xff here.\n"


def _with_bytes_not_utf8(path: pathlib.Path) -> None:
    path.write_bytes(path.read_bytes() + b"\n## Symptom\n" + _NOT_UTF8)


@pytest.mark.rule("OVW-25")
@pytest.mark.parametrize(
    ("arrange", "resolved"),
    [
        pytest.param(lambda project: None, True, id="cargo-returned"),
        pytest.param(_leave_the_cargo_running, False, id="cargo-still-running"),
        pytest.param(_requirements_file, False, id="the-operators-requirements-file-still-running"),
    ],
)
def test_a_byte_that_is_not_utf8_in_the_cargo_or_requirements_file_does_not_change_the_answer(
    project, arrange, resolved
):
    arrange(project)
    for path in [project / "bugs" / _BUG, *(project / "requirements").glob("*.md")]:
        _with_bytes_not_utf8(path)

    assert _rc_cancelled(project) is resolved


@pytest.mark.rule("OVW-12")
@pytest.mark.parametrize(
    ("state", "resolved"), [("BACKLOG", True), ("WAITING", True), ("BLOCKED", False), ("WORKING", False)]
)
def test_a_task_counts_as_reset_only_in_backlog_or_waiting(project, state, resolved):
    status = project / "tasks" / _TASK / "status.md"
    status.parent.mkdir()
    status.write_text(f"# Status\n\n## State\n{state}\n", encoding="utf-8")

    assert check_task_reset(project, _TASK).passed is resolved


@pytest.mark.rule("OVW-12")
@pytest.mark.parametrize(
    ("notes", "resolved"),
    [
        pytest.param("# v1.1.0\n\n## Status\nPENDING-RELEASE\n", True, id="status-section"),
        pytest.param("# v1.1.0\n\nPENDING-RELEASE\n", False, id="no-status-section"),
    ],
)
def test_release_notes_count_as_repaired_only_with_a_status_section(throwaway_repo, notes, resolved):
    throwaway_repo.git("checkout", "-q", "-b", _BRANCH)
    throwaway_repo.commit(f"release-notes/{_VERSION}.md", notes)
    throwaway_repo.git("checkout", "-q", "ai_main")

    assert check_notes_status_green(_VERSION, str(throwaway_repo.tree), _BRANCH).passed is resolved
