"""
test_git_dir_paths.py
=====================
team/scripts/lib/git_dir_paths.sh: git_dir_paths_resolve finds a dev
tree's git dir and common dir from its .git and commondir files alone, on
hand-built layouts (no git runs): a plain checkout, a worktree checkout
naming its git dir absolutely or relatively, a bare repository, and a tree
with no git dir or an unreadable .git file.
"""

from __future__ import annotations

import pathlib
import shlex

import pytest

from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import run_bash

_LIB = pathlib.Path(__file__).resolve().parents[2] / "scripts" / "lib" / "git_dir_paths.sh"


def _write(path: pathlib.Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _main_repo(base: pathlib.Path) -> pathlib.Path:
    main = base / "main"
    _write(main / ".git" / "HEAD", "ref: refs/heads/main\n")
    (main / ".git" / "refs" / "heads").mkdir(parents=True)
    _write(main / ".git" / "worktrees" / "wt" / "HEAD", "ref: refs/heads/feature\n")
    _write(main / ".git" / "worktrees" / "wt" / "commondir", "../..\n")
    return main


def _resolve(tmp_path: pathlib.Path, dev: pathlib.Path) -> tuple[int, str, str]:
    script = (
        f"set -euo pipefail\nsource {shlex.quote(str(_LIB))}\n"
        f"rc=0; git_dir_paths_resolve {shlex.quote(str(dev))} || rc=$?\n"
        'printf "%s\\n%s\\n%s\\n" "$rc" "$GIT_DIR_PATHS_GIT_DIR" "$GIT_DIR_PATHS_COMMON_DIR"\n'
    )
    result = run_bash(tmp_path, script, cwd=tmp_path, base_env=build_scrubbed_env(home_dir=tmp_path))
    assert result.returncode == 0, result.stderr
    rc, git_dir, common_dir = result.stdout.split("\n")[:3]
    return int(rc), git_dir, common_dir


def test_a_plain_checkout_is_its_own_git_dir_and_common_dir(tmp_path: pathlib.Path) -> None:
    main = _main_repo(tmp_path)
    assert _resolve(tmp_path, main) == (0, str(main / ".git"), str(main / ".git"))


@pytest.mark.parametrize("form", ["absolute", "relative"])
def test_a_worktree_checkout_names_its_git_dir_and_the_main_repositorys_common_dir(
    tmp_path: pathlib.Path, form: str
) -> None:
    main = _main_repo(tmp_path)
    worktree = tmp_path / "wt"
    target = main / ".git" / "worktrees" / "wt" if form == "absolute" else pathlib.Path("../main/.git/worktrees/wt")
    _write(worktree / ".git", f"gitdir: {target}\r\n")
    assert _resolve(tmp_path, worktree) == (0, str(main / ".git" / "worktrees" / "wt"), str(main / ".git"))


def test_a_bare_repository_is_its_own_git_dir(tmp_path: pathlib.Path) -> None:
    bare = tmp_path / "bare.git"
    _write(bare / "HEAD", "ref: refs/heads/main\n")
    (bare / "refs").mkdir()
    assert _resolve(tmp_path, bare) == (0, str(bare), str(bare))


@pytest.mark.parametrize("layout", ["no-git-dir", "a-dot-git-file-with-no-gitdir-line", "a-gitdir-that-is-gone"])
def test_a_tree_with_no_readable_git_dir_returns_1_and_names_none(tmp_path: pathlib.Path, layout: str) -> None:
    dev = tmp_path / "dev"
    dev.mkdir()
    if layout == "a-dot-git-file-with-no-gitdir-line":
        _write(dev / ".git", "not a gitdir line\n")
    elif layout == "a-gitdir-that-is-gone":
        _write(dev / ".git", f"gitdir: {tmp_path / 'gone'}\n")
    assert _resolve(tmp_path, dev) == (1, "", "")
