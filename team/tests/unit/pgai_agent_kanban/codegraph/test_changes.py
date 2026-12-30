"""Tests of pgai_agent_kanban/codegraph/changes.py: what a checkout changed since a base, read without touching it."""

from __future__ import annotations

import os
import pathlib
import shlex

import pytest

from pgai_agent_kanban.codegraph import builder
from pgai_agent_kanban.codegraph.changes import Status, changed_since
from tests.fixtures.codegraph_checkout import snapshot, write_tree
from tests.fixtures.real_command import real_command
from tests.fixtures.recording_shims import RecordingShims
from tests.fixtures.throwaway_repo import ThrowawayRepo

PROJECT = "project-a"
LONG_AGO = 1_600_000_000


def changes_of(
    kanban_root: pathlib.Path, root: pathlib.Path, base: str | None = None
) -> dict[str, tuple[Status, tuple[tuple[int, int], ...] | None]]:
    """How each changed path of the checkout *root* changed since *base*, and its changed lines."""
    location = builder.locate(PROJECT, root, kanban_root=kanban_root)
    return {change.path: (change.status, change.ranges) for change in changed_since(location, base).paths}


def numbered(count: int, **edits: str) -> str:
    """*count* lines, each its own number, but for the lines *edits* gives as ``line_<number>``."""
    return "".join(edits.get(f"line_{number}", str(number)) + "\n" for number in range(1, count + 1))


# -- the checkout is left alone --------------------------------------------------


@pytest.mark.rule("CG-12")
def test_a_change_question_leaves_the_checkout_and_its_index_untouched(
    two_project_root: pathlib.Path, throwaway_repo: ThrowawayRepo
) -> None:
    throwaway_repo.commit("kept.py", "kept = 1\n")
    write_tree(throwaway_repo.tree, {"base.txt": "edited\n", "new.py": "new = 1\n"})
    # Same content under another time: a git that may write the index records the new time in it.
    os.utime(throwaway_repo.tree / "kept.py", (LONG_AGO, LONG_AGO))
    before = snapshot(throwaway_repo.tree)

    changed = changes_of(two_project_root, throwaway_repo.tree, "HEAD")

    assert set(changed) == {"base.txt", "new.py"}
    assert snapshot(throwaway_repo.tree) == before


@pytest.mark.rule("CG-12")
def test_a_change_question_reads_an_index_in_the_cache_folder_of_the_graph(
    two_project_root: pathlib.Path,
    throwaway_repo: ThrowawayRepo,
    recording_shims: RecordingShims,
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    write_tree(throwaway_repo.tree, {"base.txt": "edited\n"})
    graph_dir = builder.locate(PROJECT, throwaway_repo.tree, kanban_root=two_project_root).graph_dir
    log = tmp_path / "index-files"
    # The third word is the git command, after ``-C <root>``.
    record = f'printf "%s %s\\n" "$3" "${{GIT_INDEX_FILE:-own}}" >> {shlex.quote(str(log))}'
    recording_shims.add("git", body=f'{record}\nexec {shlex.quote(real_command("git"))} "$@"')
    monkeypatch.setenv("PATH", str(recording_shims.bin_dir), prepend=os.pathsep)

    changed = changes_of(two_project_root, throwaway_repo.tree, "HEAD")

    assert set(changed) == {"base.txt"}
    runs = [line.split(" ", 1) for line in log.read_text(encoding="utf-8").splitlines()]
    index_files = [index for command, index in runs if command not in ("rev-parse", "merge-base")]
    assert index_files
    assert [index for index in index_files if graph_dir not in pathlib.Path(index).parents] == []


# -- what counts as changed ------------------------------------------------------


@pytest.mark.rule("CG-12")
def test_every_changed_file_keeps_its_own_lines_when_git_is_set_to_join_nearby_hunks(
    two_project_root: pathlib.Path, throwaway_repo: ThrowawayRepo
) -> None:
    write_tree(
        throwaway_repo.tree,
        {"a.txt": numbered(12), "b.txt": numbered(12), "c.txt": numbered(12)},
    )
    throwaway_repo.git("add", "-A")
    throwaway_repo.git("commit", "-q", "-m", "three files")
    throwaway_repo.git("config", "diff.interHunkContext", "10")
    write_tree(
        throwaway_repo.tree,
        {
            "a.txt": numbered(12, line_3="x", line_7="x"),
            "b.txt": numbered(12, line_5="x"),
            "c.txt": numbered(12, line_2="x", line_11="x"),
        },
    )

    assert changes_of(two_project_root, throwaway_repo.tree, "HEAD") == {
        "a.txt": (Status.MODIFIED, ((3, 3), (7, 7))),
        "b.txt": (Status.MODIFIED, ((5, 5),)),
        "c.txt": (Status.MODIFIED, ((2, 2), (11, 11))),
    }


@pytest.mark.rule("CG-12")
def test_a_same_size_edit_made_in_the_tick_that_wrote_the_index_is_a_change(
    two_project_root: pathlib.Path, throwaway_repo: ThrowawayRepo
) -> None:
    # One tick for the file, the index and the edit; the change time cannot be set, so git is told to ignore it.
    throwaway_repo.git("config", "core.trustctime", "false")
    source, index = (
        throwaway_repo.tree / "mod.py",
        throwaway_repo.tree / ".git" / "index",
    )
    throwaway_repo.commit("mod.py", "value = 1\n")
    os.utime(source, (LONG_AGO, LONG_AGO))
    throwaway_repo.git("update-index", "--refresh")
    os.utime(index, (LONG_AGO, LONG_AGO))
    source.write_text("value = 2\n", encoding="utf-8")
    os.utime(source, (LONG_AGO, LONG_AGO))

    assert changes_of(two_project_root, throwaway_repo.tree, "HEAD") == {"mod.py": (Status.MODIFIED, ((1, 1),))}


@pytest.mark.rule("CG-12")
def test_a_task_worktree_reports_its_own_commits_and_uncommitted_work_and_none_of_the_rc(
    two_project_root: pathlib.Path,
    throwaway_repo: ThrowawayRepo,
    tmp_path: pathlib.Path,
) -> None:
    project = two_project_root / "projects" / PROJECT
    write_tree(project, {"release-state.md": "# Release State\n\n## Active RC\nv1.2.0\n"})
    cfg = (project / "project.cfg").read_text(encoding="utf-8")
    write_tree(
        project,
        {"project.cfg": cfg.replace("[project]\n", "[project]\nbranch_prefix = ai_\n")},
    )
    throwaway_repo.git("checkout", "-q", "-b", "ai_rc/v1.2.0")
    throwaway_repo.commit("rc_before.py", "before = 1\n")
    task = ThrowawayRepo(tmp_path / "task", throwaway_repo.remote)
    throwaway_repo.git("worktree", "add", "-q", "-b", "feature", str(task.tree))
    throwaway_repo.commit("rc_after.py", "after = 1\n")
    task.commit("first.py", "first = 1\n")
    task.commit("second.py", "second = 1\n")
    write_tree(task.tree, {"base.txt": "edited\n", "untracked.py": "new = 1\n"})

    assert changes_of(two_project_root, task.tree) == {
        "base.txt": (Status.MODIFIED, ((1, 1),)),
        "first.py": (Status.ADDED, None),
        "second.py": (Status.ADDED, None),
        "untracked.py": (Status.ADDED, None),
    }
