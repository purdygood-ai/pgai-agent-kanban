"""Tests of tests/fixtures/throwaway_repo.py."""

from __future__ import annotations

import pathlib

import pytest

pytestmark = pytest.mark.rule("TEST-29")


def test_the_remote_is_inside_the_tests_own_root_and_takes_a_push(throwaway_repo, tmp_path: pathlib.Path):
    remote = pathlib.Path(throwaway_repo.git("remote", "get-url", "origin"))
    assert remote.is_relative_to(tmp_path)
    assert throwaway_repo.git("remote") == "origin"
    commit = throwaway_repo.commit("notes/a.txt", "text\n", "add a note")
    throwaway_repo.git("push", "-q", "origin", "ai_main")
    assert throwaway_repo.remote_git("rev-parse", "ai_main") == commit


def test_a_change_in_one_copy_does_not_reach_the_template(throwaway_repo, throwaway_repo_template):
    before = throwaway_repo_template.git("rev-parse", "HEAD")
    throwaway_repo.commit("notes.txt", "text\n")
    throwaway_repo.git("push", "-q", "origin", "ai_main")
    assert throwaway_repo.git("rev-parse", "HEAD~1") == before
    assert throwaway_repo_template.git("rev-parse", "HEAD") == before
    assert throwaway_repo_template.remote_git("rev-parse", "ai_main") == before


def test_a_commit_on_the_remote_leaves_the_working_tree_and_reaches_the_tracking_ref(throwaway_repo):
    before = throwaway_repo.git("rev-parse", "HEAD")
    (throwaway_repo.tree / "base.txt").write_text("not committed\n", encoding="utf-8")

    theirs = throwaway_repo.commit_on_remote("theirs.txt", "hello\n", "somebody else's commit")

    assert throwaway_repo.remote_git("rev-parse", "ai_main") == theirs
    assert throwaway_repo.git("rev-parse", "origin/ai_main", "HEAD").split() == [theirs, before]
    assert throwaway_repo.git("status", "--porcelain") == "M base.txt"
    assert throwaway_repo.git("worktree", "list", "--porcelain").count("worktree ") == 1


@pytest.mark.parametrize("in_hooks_path", [False, True], ids=["git-hooks-folder", "core-hooks-path"])
def test_a_post_checkout_hook_writes_a_line_per_run_and_ends_with_its_status(
    throwaway_repo, tmp_path: pathlib.Path, in_hooks_path: bool
):
    log = tmp_path / "hook.log"
    throwaway_repo.post_checkout_hook(log, 0, tmp_path / "hooks" if in_hooks_path else None)
    throwaway_repo.git("checkout", "-q", "-b", "other")
    throwaway_repo.git("checkout", "-q", "ai_main")
    assert len(log.read_text(encoding="utf-8").splitlines()) == 2

    throwaway_repo.post_checkout_hook(log, 3, tmp_path / "hooks" if in_hooks_path else None)
    with pytest.raises(AssertionError, match="checkout"):
        throwaway_repo.git("checkout", "-q", "other")
