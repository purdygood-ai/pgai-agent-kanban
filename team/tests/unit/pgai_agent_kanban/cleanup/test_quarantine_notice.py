"""Tests of team/pgai_agent_kanban/cleanup/quarantine_notice.py: which inbox entry keeps the pollution quarantine."""

from __future__ import annotations

import pathlib
import shutil

import pytest

from pgai_agent_kanban.cleanup import quarantine_notice
from pgai_agent_kanban.ops.context import OpsContext
from pgai_agent_kanban.overwatch import inbox

TASK = "CODER-20260101-001-x"


@pytest.fixture
def pollution(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> pathlib.Path:
    """The pollution folder of a temp root every install of the test shares; no kanban root in the environment."""
    monkeypatch.delenv("PGAI_AGENT_KANBAN_ROOT_PATH", raising=False)
    monkeypatch.delenv("KANBAN_ROOT", raising=False)
    folder = tmp_path / "temp" / "pollution"
    (folder / TASK).mkdir(parents=True)
    (folder / TASK / "notes.txt").write_text("my notes\n", encoding="utf-8")
    return folder


def _install(root: pathlib.Path, *projects: str) -> pathlib.Path:
    """A kanban root holding a directory for each of *projects*."""
    (root / "locks").mkdir(parents=True, exist_ok=True)
    for project in projects:
        (root / "projects" / project).mkdir(parents=True, exist_ok=True)
    return root


def _run_cleanup_in(monkeypatch: pytest.MonkeyPatch, root: pathlib.Path) -> None:
    """Make *root* the kanban root of the running cleanup."""
    monkeypatch.setenv("PGAI_AGENT_KANBAN_ROOT_PATH", str(root))


def _notify(pollution: pathlib.Path, root: pathlib.Path, project: str = "app") -> str:
    """What the wake's pollution sweep runs after a move: write the notice and its inbox entry under *root*."""
    line = quarantine_notice.notify(pollution, project, TASK, "/dev-tree", kanban_root=root)
    assert "written" in line, line
    return quarantine_notice.read_notice(quarantine_notice.notice_path(pollution, project))["entry"]


def _close(root: pathlib.Path, entry_id: str, project: str = "app") -> None:
    inbox.close_entry(OpsContext(kanban_root=root), project, entry_id)


@pytest.mark.rule("CLEAN-16")
def test_a_moved_install_keeps_the_quarantine_while_its_entry_is_open(tmp_path, pollution, monkeypatch):
    old = _install(tmp_path / "kanban", "app")
    entry = _notify(pollution, old)
    moved = old.rename(tmp_path / "kanban-moved")
    _run_cleanup_in(monkeypatch, moved)

    held_by = quarantine_notice.open_notice(pollution)
    assert entry in held_by and "app" in held_by

    _close(moved, entry)
    assert quarantine_notice.open_notice(pollution) == ""


@pytest.mark.rule("CLEAN-16")
@pytest.mark.parametrize("move", [False, True], ids=["in place", "moved"])
def test_a_removed_project_holds_nothing(tmp_path, pollution, monkeypatch, move):
    root = _install(tmp_path / "kanban", "app")
    _notify(pollution, root)
    if move:
        root = root.rename(tmp_path / "kanban-moved")
    _run_cleanup_in(monkeypatch, root)
    shutil.rmtree(root / "projects" / "app")

    assert quarantine_notice.open_notice(pollution) == ""


@pytest.mark.rule("CLEAN-16")
def test_another_installs_open_entry_keeps_the_quarantine_from_this_installs_cleanup(tmp_path, pollution, monkeypatch):
    other = _install(tmp_path / "other", "app")
    entry = _notify(pollution, other)
    _run_cleanup_in(monkeypatch, _install(tmp_path / "kanban", "app"))

    assert entry in quarantine_notice.open_notice(pollution)


@pytest.mark.rule("CLEAN-16")
def test_closing_one_of_two_projects_entries_in_a_moved_install_keeps_the_quarantine(tmp_path, pollution, monkeypatch):
    old = _install(tmp_path / "kanban", "app", "web")
    _notify(pollution, old, "app")
    web_entry = _notify(pollution, old, "web")
    moved = old.rename(tmp_path / "kanban-moved")
    _run_cleanup_in(monkeypatch, moved)

    _close(moved, quarantine_notice.read_notice(quarantine_notice.notice_path(pollution, "app"))["entry"])
    held_by = quarantine_notice.open_notice(pollution)
    assert web_entry in held_by and "web" in held_by


@pytest.mark.rule("CLEAN-16")
def test_an_open_entry_of_the_same_number_about_something_else_holds_nothing(tmp_path, pollution, monkeypatch):
    first = _install(tmp_path / "first", "app")
    entry = _notify(pollution, first)
    _close(first, entry)
    second = _install(tmp_path / "second", "app")
    other = inbox.write_entry(
        OpsContext(kanban_root=second),
        "app",
        source="rc:v1.0.0",
        question="Ship it?",
        meanwhile="Waiting.",
        how_to_answer="Answer it.",
    )
    assert other.entry_id == entry
    _run_cleanup_in(monkeypatch, second)

    assert quarantine_notice.open_notice(pollution) == ""


@pytest.mark.rule("CLEAN-16")
def test_a_new_install_at_the_old_path_does_not_release_the_moved_installs_quarantine(tmp_path, pollution, monkeypatch):
    old = _install(tmp_path / "kanban", "app")
    entry = _notify(pollution, old)
    moved = old.rename(tmp_path / "kanban-moved")
    _install(tmp_path / "kanban", "app")
    _run_cleanup_in(monkeypatch, moved)

    assert entry in quarantine_notice.open_notice(pollution)


@pytest.mark.rule("CLEAN-16")
@pytest.mark.parametrize("move", [False, True], ids=["in place", "moved"])
def test_check_without_a_kanban_root_in_the_environment_asks_only_the_recorded_root(
    tmp_path, pollution, capsys, move
):
    root = _install(tmp_path / "kanban", "app")
    entry = _notify(pollution, root)
    if move:
        root.rename(tmp_path / "kanban-moved")

    assert quarantine_notice.main(["check", "--dir", str(pollution)]) == 0
    printed = capsys.readouterr().out.strip()
    if move:
        assert printed == "-"
    else:
        assert entry in printed
