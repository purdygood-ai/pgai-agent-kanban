"""Tests of ``pgai_agent_kanban/dashboard/status_line.py``: the facts behind the dashboard's bottom line."""

from __future__ import annotations

import os
import pathlib

import pytest

from pgai_agent_kanban.dashboard import status_line


def _add_bug(root: pathlib.Path, number: int, severity: str) -> None:
    """File an open bug of project-a."""
    bugs = root / "projects" / "project-a" / "bugs"
    bugs.mkdir(exist_ok=True)
    text = f"# Bug\n\n**Severity:** {severity}\n\n## Status\nopen\n"
    (bugs / f"BUG-{number:04d}-example.md").write_text(text, encoding="utf-8")


def _waiting(root: pathlib.Path, level: str, capsys: pytest.CaptureFixture[str]) -> list[str]:
    """The deferral facts of one render, for a posture that defers project-a's bugs up to *level*."""
    bugs = str(root / "projects" / "project-a" / "bugs")
    assert status_line.main(["facts", str(root), "--defer-count", "project-a", level, bugs]) == 0
    facts = [line.split(status_line.FIELD_SEP) for line in capsys.readouterr().out.splitlines()]
    return [count for kind, *rest in facts if kind == "defer" for count in rest[1:]]


@pytest.mark.rule("DASH-10")
def test_a_deferral_that_holds_nothing_back_is_still_reported(
    two_project_root: pathlib.Path, capsys: pytest.CaptureFixture[str]
):
    assert _waiting(two_project_root, "low", capsys) == ["0"]  # no bug was ever filed

    _add_bug(two_project_root, 1, "high")
    assert _waiting(two_project_root, "low", capsys) == ["0"]


@pytest.mark.rule("DASH-10")
def test_the_waiting_count_follows_the_level_set_since_the_last_render(
    two_project_root: pathlib.Path, capsys: pytest.CaptureFixture[str]
):
    for number, severity in enumerate(("low", "medium", "high"), start=1):
        _add_bug(two_project_root, number, severity)

    counts = [_waiting(two_project_root, level, capsys) for level in ("low", "medium", "low")]

    assert counts == [["1"], ["2"], ["1"]]


@pytest.mark.skipif(os.geteuid() == 0, reason="root can read a folder whatever its mode")
@pytest.mark.rule("DASH-02")
def test_a_halt_scope_that_cannot_be_read_is_shown_as_unknown(two_project_root: pathlib.Path):
    project = two_project_root / "projects" / "project-a"
    (project / "HALT").touch()
    project.chmod(0)
    try:
        rows = status_line.halt_rows(
            [("GLOBAL", two_project_root), ("project-a", project), ("gone", two_project_root / "projects" / "gone")]
        )
    finally:
        project.chmod(0o755)

    assert rows == [("unknown", "project-a", "")]


@pytest.mark.skipif(os.geteuid() == 0, reason="root can read a folder whatever its mode")
@pytest.mark.rule("DASH-02")
def test_a_project_folder_that_cannot_be_searched_leaves_the_other_projects_halts_reported(
    two_project_root: pathlib.Path,
):
    projects = {name: two_project_root / "projects" / name for name in ("project-a", "project-b")}
    (projects["project-b"] / "HALT").touch()
    projects["project-a"].chmod(0)
    try:
        facts = status_line.status_facts(two_project_root, [("GLOBAL", two_project_root), *projects.items()], [])
    finally:
        projects["project-a"].chmod(0o755)

    assert facts == [
        ("halt", "unknown", "project-a", ""),
        ("halt", "halted", "project-b", ""),
        ("approvals", "unknown"),
    ]


@pytest.mark.rule("DASH-03")
def test_a_draining_scope_and_a_halted_one_are_both_shown(two_project_root: pathlib.Path):
    projects = {name: two_project_root / "projects" / name for name in ("project-a", "project-b")}
    (two_project_root / "HALT-AFTER").write_text("rc:v1.4.0\n", encoding="utf-8")
    (projects["project-a"] / "HALT").touch()
    (projects["project-a"] / "HALT-AFTER").write_text("rc:v1.4.0\n", encoding="utf-8")
    (projects["project-b"] / "HALT-AFTER").write_text("coder\n", encoding="utf-8")

    rows = status_line.halt_rows([("GLOBAL", two_project_root), *projects.items()])

    # A HALT-AFTER at the kanban root is no stop; a project's own pending one is named beside its HALT.
    assert [(state, scope) for state, scope, _event in rows] == [
        ("halted", "project-a"),
        ("draining", "project-a"),
        ("draining", "project-b"),
    ]
    assert "v1.4.0" in rows[1][2] and "coder" in rows[2][2]
