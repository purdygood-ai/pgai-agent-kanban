"""Tests of team/pgai_agent_kanban/archive/move.py: a move to another filesystem."""

from __future__ import annotations

import errno
import os
import pathlib

import pytest

from pgai_agent_kanban.archive import move

pytestmark = pytest.mark.rule("CLEAN-02")

needs_file_permissions = pytest.mark.skipif(os.geteuid() == 0, reason="root ignores file modes")


@pytest.fixture(autouse=True)
def other_filesystem(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make the archive look like another filesystem: the direct rename into it fails as the kernel's would."""

    def refuse(source: pathlib.Path, destination: pathlib.Path) -> None:
        raise OSError(errno.EXDEV, os.strerror(errno.EXDEV), str(source), None, str(destination))

    monkeypatch.setattr(move, "_rename", refuse)


@pytest.fixture
def task(tmp_path: pathlib.Path) -> pathlib.Path:
    """A finished task folder: a status file, a file that is not UTF-8, an empty folder."""
    folder = tmp_path / "live/tasks/CODER-20260101-001-work"
    (folder / "artifacts").mkdir(parents=True)
    (folder / "logs").mkdir()
    (folder / "status.md").write_text("## State\nDONE\n", encoding="utf-8")
    (folder / "artifacts/raw.bin").write_bytes(b"\xff\x00raw")
    return folder


def _contents(folder: pathlib.Path) -> dict[str, bytes | str | None]:
    """Everything below *folder*: a file's bytes, a symbolic link's target, None for a folder."""
    found: dict[str, bytes | str | None] = {}
    for path in folder.rglob("*"):
        name = path.relative_to(folder).as_posix()
        if path.is_symlink():
            found[name] = os.readlink(path)
        else:
            found[name] = path.read_bytes() if path.is_file() else None
    return found


def test_a_folder_arrives_complete_and_leaves_its_old_place(tmp_path: pathlib.Path, task: pathlib.Path) -> None:
    archived = tmp_path / "archive/tasks" / task.name
    before = _contents(task)

    how = move.move_path(task, archived)

    assert how == move.MOVED_BY_COPY  # the stand-in reached the code that crosses filesystems
    assert _contents(archived) == before
    assert not task.exists()
    assert [path.name for path in archived.parent.iterdir()] == [task.name]


def test_symbolic_links_in_a_folder_move_as_links_and_their_targets_stay(
    tmp_path: pathlib.Path, task: pathlib.Path
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "kept.txt").write_text("kept\n", encoding="utf-8")
    links = {"to-folder": str(outside), "to-file": str(outside / "kept.txt"), "to-nothing": str(tmp_path / "missing")}
    for name, target in links.items():
        (task / "artifacts" / name).symlink_to(target)
    archived = tmp_path / "archive/tasks" / task.name

    move.move_path(task, archived)

    moved = _contents(archived)
    assert {name: moved.get(f"artifacts/{name}") for name in links} == links
    assert _contents(outside) == {"kept.txt": b"kept\n"}
    assert not task.exists()


def test_an_item_that_is_itself_a_symbolic_link_moves_as_a_link(tmp_path: pathlib.Path, task: pathlib.Path) -> None:
    link = task.with_name("CODER-20260101-002-link")
    link.symlink_to(task)
    before = _contents(task)
    archived = tmp_path / "archive/tasks" / link.name

    move.move_path(link, archived)

    assert (archived.is_symlink(), os.readlink(archived)) == (True, str(task))
    assert not link.is_symlink()
    assert _contents(task) == before


@needs_file_permissions
def test_a_copy_that_fails_leaves_the_item_in_place_and_the_next_move_completes(
    tmp_path: pathlib.Path, task: pathlib.Path
) -> None:
    archived = tmp_path / "archive/tasks" / task.name
    before = _contents(task)
    locked = task / "artifacts/raw.bin"
    locked.chmod(0o000)

    with pytest.raises(move.ArchiveMoveError):
        move.move_path(task, archived)
    locked.chmod(0o600)

    assert _contents(task) == before
    assert not archived.exists()

    move.move_path(task, archived)

    assert _contents(archived) == before
    assert not task.exists()


@needs_file_permissions
def test_an_item_that_cannot_be_removed_after_the_copy_is_complete_in_the_archive(
    tmp_path: pathlib.Path, task: pathlib.Path
) -> None:
    archived = tmp_path / "archive/tasks" / task.name
    before = _contents(task)
    task.parent.chmod(0o500)

    try:
        with pytest.raises(move.ArchiveMoveError):
            move.move_path(task, archived)
    finally:
        task.parent.chmod(0o700)

    assert _contents(archived) == before


def test_an_item_already_at_the_destination_is_refused_and_both_files_stay(tmp_path: pathlib.Path) -> None:
    live, archived = tmp_path / "live/BUG-0001-example.md", tmp_path / "archive/BUG-0001-example.md"
    for path, text in ((live, "live\n"), (archived, "archived\n")):
        path.parent.mkdir()
        path.write_text(text, encoding="utf-8")

    with pytest.raises(move.ArchiveMoveError):
        move.move_path(live, archived)

    assert (live.read_text(encoding="utf-8"), archived.read_text(encoding="utf-8")) == ("live\n", "archived\n")
