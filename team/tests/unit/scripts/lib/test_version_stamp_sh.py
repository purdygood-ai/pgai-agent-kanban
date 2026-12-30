"""Tests of team/scripts/lib/version_stamp.sh: the version files a deposit writes into the kanban root."""

from __future__ import annotations

import pathlib
import shlex

import pytest

from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import run_bash

STALE_DETAIL = "ai_v1.0.0  deposit-sha=0000000000000000000000000000000000000000\n"


@pytest.fixture
def root(tmp_path: pathlib.Path) -> pathlib.Path:
    """A kanban root an older deposit stamped."""
    root = tmp_path / "root"
    root.mkdir()
    (root / "VERSION").write_text("v1.0.0\n", encoding="utf-8")
    (root / "VERSION_DETAIL").write_text(STALE_DETAIL, encoding="utf-8")
    return root


def _stamp(tmp_path: pathlib.Path, tree: pathlib.Path, root: pathlib.Path, *options: str) -> None:
    """Stamp *root* from *tree*; *options* are the stamp override, the branch prefix and the installed tag."""
    call = shlex.join(["stamp_version_files", str(tree), str(root), *options])
    result = run_bash(
        tmp_path,
        f"set -euo pipefail; source scripts/lib/version_stamp.sh; {call}",
        base_env=build_scrubbed_env(home_dir=tmp_path),
    )
    assert result.returncode == 0, result.stderr


def _read(path: pathlib.Path) -> str | None:
    return path.read_text(encoding="utf-8") if path.exists() else None


def _plain_tree(tmp_path: pathlib.Path, version: str | None) -> pathlib.Path:
    """A source tree that is not a git checkout."""
    tree = tmp_path / "export"
    tree.mkdir()
    if version is not None:
        (tree / "VERSION").write_text(version, encoding="utf-8")
    return tree


@pytest.mark.rule("PROJ-09")
def test_the_committed_version_file_is_stamped_verbatim_whatever_the_tag_says(tmp_path, throwaway_repo, root):
    throwaway_repo.commit("VERSION", "v1.19.0\n")
    throwaway_repo.git("tag", "ai_v1.20.0")

    _stamp(tmp_path, throwaway_repo.tree, root, "", "ai_")

    assert _read(root / "VERSION") == "v1.19.0\n"


@pytest.mark.rule("PROJ-09")
@pytest.mark.parametrize("commits_past_the_tag", [0, 1])
def test_a_checkout_without_a_version_file_is_stamped_with_the_clean_tag(
    tmp_path, throwaway_repo, root, commits_past_the_tag
):
    throwaway_repo.git("tag", "ai_v1.19.0")
    for number in range(commits_past_the_tag):
        throwaway_repo.commit("later.txt", f"{number}\n")

    _stamp(tmp_path, throwaway_repo.tree, root, "", "ai_")

    assert _read(root / "VERSION") == "ai_v1.19.0\n"


@pytest.mark.rule("PROJ-09")
@pytest.mark.parametrize("prefix", ["ai_", ""], ids=["prefix-known", "prefix-unknown"])
def test_the_detail_names_the_branch_prefixed_tag_and_the_deposited_commit(tmp_path, throwaway_repo, root, prefix):
    throwaway_repo.git("tag", "v1.5.0")  # an older release of the bare shape
    throwaway_repo.commit("VERSION", "v1.19.0\n")
    throwaway_repo.git("tag", "ai_v1.19.0")
    head = throwaway_repo.commit("later.txt", "later\n")

    _stamp(tmp_path, throwaway_repo.tree, root, "", prefix)

    detail = _read(root / "VERSION_DETAIL")
    describe, _, sha = detail.removesuffix("\n").partition("  deposit-sha=")
    tag, _, abbreviated = describe.partition("-1-g")
    assert (tag, sha) == ("ai_v1.19.0", head)
    assert abbreviated and head.startswith(abbreviated)


@pytest.mark.rule("PROJ-09")
def test_a_linked_worktree_counts_as_a_git_checkout(tmp_path, throwaway_repo, root):
    head = throwaway_repo.commit("VERSION", "v1.19.0\n")
    throwaway_repo.git("tag", "ai_v1.19.0")
    worktree = tmp_path / "linked"
    throwaway_repo.git("worktree", "add", "-q", "--detach", str(worktree), "ai_v1.19.0")

    _stamp(tmp_path, worktree, root, "", "ai_", "ai_v1.19.0")

    assert _read(root / "VERSION") == "v1.19.0\n"
    assert _read(root / "VERSION_DETAIL") == f"ai_v1.19.0  deposit-sha={head}\n"


@pytest.mark.rule("PROJ-09")
@pytest.mark.parametrize(
    ("version", "stamped"),
    [("v1.19.0\n", "v1.19.0\n"), (None, "v1.0.0\n")],
    ids=["committed-version", "no-version-and-no-git-writes-none"],
)
def test_a_tree_that_is_no_git_checkout_leaves_no_detail(tmp_path, root, version, stamped):
    _stamp(tmp_path, _plain_tree(tmp_path, version), root)

    assert _read(root / "VERSION") == stamped
    assert _read(root / "VERSION_DETAIL") is None


@pytest.mark.rule("PROJ-09")
def test_a_stamped_version_replaces_the_tree_identity_and_removes_the_detail(tmp_path, throwaway_repo, root):
    throwaway_repo.commit("VERSION", "v1.19.0\n")
    throwaway_repo.git("tag", "ai_v1.19.0")

    _stamp(tmp_path, throwaway_repo.tree, root, "v9.9.9-local")

    assert _read(root / "VERSION") == "v9.9.9-local\n"
    assert _read(root / "VERSION_DETAIL") is None
