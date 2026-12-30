"""Tests of scripts/lib/version_resolve.sh: the clean source of a given version."""

from __future__ import annotations

import pathlib

import pytest

from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.fixtures.throwaway_repo import ThrowawayRepo
from tests.unit.shell_harness import BashResult, run_bash

pytestmark = pytest.mark.rule("VER-08")

_TAG = "ai_v1.2.0"


def _materialize(tmp_path: pathlib.Path, repo: ThrowawayRepo, tag: str) -> BashResult:
    """Call version_resolve_materialize as install.sh and upgrade.sh do, under strict mode."""
    env = build_scrubbed_env(
        home_dir=tmp_path,
        extra_env={"PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp"), "REPO": str(repo.tree), "TAG": tag},
    )
    script = 'set -euo pipefail; source scripts/lib/version_resolve.sh; version_resolve_materialize "$REPO" "$TAG"'
    return run_bash(tmp_path, script, base_env=env)


@pytest.fixture
def tagged(throwaway_repo: ThrowawayRepo) -> ThrowawayRepo:
    """The throwaway repository with a release tag one commit behind its checked-out branch, and a local change."""
    throwaway_repo.commit("released.txt", "in the release\n")
    throwaway_repo.git("tag", _TAG)
    throwaway_repo.commit("released.txt", "after the release\n")
    (throwaway_repo.tree / "base.txt").write_text("not committed\n", encoding="utf-8")
    return throwaway_repo


@pytest.mark.parametrize("hook_status", [None, 1], ids=["no-hook", "failing-hook"])
def test_a_given_version_is_laid_down_from_its_tag_with_the_repository_untouched(
    tmp_path: pathlib.Path, tagged: ThrowawayRepo, hook_status: int | None
) -> None:
    if hook_status is not None:
        tagged.post_checkout_hook(tmp_path / "hook.log", hook_status)
    before = (tagged.git("rev-parse", "--abbrev-ref", "HEAD"), tagged.git("rev-parse", "HEAD"), tagged.git("status"))

    result = _materialize(tmp_path, tagged, _TAG)

    assert result.returncode == 0, result.stderr
    [printed] = result.stdout.splitlines()
    assert (pathlib.Path(printed) / "released.txt").read_text(encoding="utf-8") == "in the release\n"
    assert (tagged.git("rev-parse", "--abbrev-ref", "HEAD"), tagged.git("rev-parse", "HEAD"), tagged.git("status")) == (
        before
    )
    assert any("post-checkout" in line for line in result.stderr.splitlines()) is (hook_status is not None)


def test_a_tag_that_does_not_exist_fails_with_no_worktree_left(tmp_path: pathlib.Path, tagged: ThrowawayRepo) -> None:
    tagged.post_checkout_hook(tmp_path / "hook.log", 1)

    result = _materialize(tmp_path, tagged, "ai_v9.9.9")

    assert (result.returncode, result.stdout) == (1, "")
    assert tagged.git("worktree", "list", "--porcelain").count("worktree ") == 1
