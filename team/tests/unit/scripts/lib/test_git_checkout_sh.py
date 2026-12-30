"""Tests of scripts/lib/git_checkout.sh: a checkout and a worktree add whose result is what git did."""

from __future__ import annotations

import pathlib
import shlex
from collections.abc import Sequence

import pytest

from tests.fixtures.recording_shims import RecordingShims
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.fixtures.throwaway_repo import ThrowawayRepo
from tests.unit.shell_harness import BashResult, run_bash

pytestmark = pytest.mark.rule("GIT-09")


def _call(
    tmp_path: pathlib.Path, *words: object, before: str = "", path_dirs: Sequence[pathlib.Path] = ()
) -> BashResult:
    """Call one function of the library as a strict caller does, after the bash in *before*."""
    env = build_scrubbed_env(home_dir=tmp_path, extra_path_dirs=path_dirs)
    call = shlex.join(str(word) for word in words)
    return run_bash(tmp_path, f"set -euo pipefail; source scripts/lib/git_checkout.sh; {before}\n{call}", base_env=env)


def _hook_runs(log: pathlib.Path) -> int:
    return len(log.read_text(encoding="utf-8").splitlines()) if log.exists() else 0


def _names_the_hook(stderr: str, status: int) -> bool:
    return any("post-checkout" in line and f"exited {status}" in line for line in stderr.splitlines())


@pytest.fixture
def repo(throwaway_repo: ThrowawayRepo) -> ThrowawayRepo:
    """The throwaway repository with a second branch, ``ai_rc/v1.0.0``, that adds rc.txt and changes base.txt."""
    throwaway_repo.git("checkout", "-q", "-b", "ai_rc/v1.0.0")
    throwaway_repo.commit("rc.txt", "rc\n")
    throwaway_repo.commit("base.txt", "rc\n")
    throwaway_repo.git("checkout", "-q", "ai_main")
    return throwaway_repo


@pytest.mark.parametrize(
    ("in_hooks_path", "status"),
    [pytest.param(False, 1, id="git-hooks-folder"), pytest.param(True, 3, id="core-hooks-path")],
)
@pytest.mark.parametrize(
    ("args", "branch"),
    [
        pytest.param(("-q", "ai_rc/v1.0.0"), "ai_rc/v1.0.0", id="another-branch"),
        pytest.param(("-q", "ai_main"), "ai_main", id="the-branch-it-is-on"),
        pytest.param(("-q", "-b", "ai_feature/T-1", "ai_rc/v1.0.0"), "ai_feature/T-1", id="new-branch"),
        pytest.param(("-q", "--no-overwrite-ignore", "--detach"), "HEAD", id="detach"),
    ],
)
def test_a_checkout_git_made_counts_as_made_when_only_the_hook_failed(
    tmp_path: pathlib.Path, repo: ThrowawayRepo, in_hooks_path: bool, status: int, args: tuple[str, ...], branch: str
) -> None:
    log = tmp_path / "hook.log"
    repo.post_checkout_hook(log, status, tmp_path / "hooks" if in_hooks_path else None)

    result = _call(tmp_path, "git_checkout", repo.tree, *args)

    assert result.returncode == 0, result.stderr
    assert repo.git("rev-parse", "--abbrev-ref", "HEAD") == branch
    assert _hook_runs(log) == 1
    # git answers 1 for a checkout whatever the hook's own status was.
    assert _names_the_hook(result.stderr, 1)


@pytest.mark.parametrize(
    ("in_hooks_path", "status"),
    [pytest.param(False, 1, id="git-hooks-folder"), pytest.param(True, 3, id="core-hooks-path")],
)
@pytest.mark.parametrize(
    ("args", "head"),
    [
        pytest.param(("{wt}", "ai_rc/v1.0.0"), "ai_rc/v1.0.0", id="existing-branch"),
        pytest.param(("-b", "ai_feature/T-1", "{wt}", "ai_rc/v1.0.0"), "ai_feature/T-1", id="new-branch"),
        pytest.param(("--force", "--detach", "{wt}", "ai_rc/v1.0.0"), "HEAD", id="detached"),
    ],
)
def test_a_worktree_git_made_counts_as_made_when_only_the_hook_failed(
    tmp_path: pathlib.Path, repo: ThrowawayRepo, in_hooks_path: bool, status: int, args: tuple[str, ...], head: str
) -> None:
    log = tmp_path / "hook.log"
    worktree = tmp_path / "wt"
    repo.post_checkout_hook(log, status, tmp_path / "hooks" if in_hooks_path else None)

    result = _call(tmp_path, "git_worktree_add", repo.tree, *(a.format(wt=worktree) for a in args))

    assert result.returncode == 0, result.stderr
    assert (worktree / "rc.txt").is_file()
    assert repo.git("-C", str(worktree), "rev-parse", "--abbrev-ref", "HEAD") == head
    assert _hook_runs(log) == 1
    # git passes the hook's own status on for a worktree.
    assert _names_the_hook(result.stderr, status)


def test_silent_keeps_gits_output_back_but_not_the_line_naming_the_hook(
    tmp_path: pathlib.Path, repo: ThrowawayRepo
) -> None:
    repo.post_checkout_hook(tmp_path / "hook.log", 1)

    result = _call(tmp_path, "git_checkout", "--silent", repo.tree, "ai_rc/v1.0.0")

    assert result.returncode == 0
    assert result.stdout == ""
    assert [_names_the_hook(line, 1) for line in result.stderr.splitlines()] == [True]


@pytest.mark.parametrize(
    ("before", "args", "status"),
    [
        pytest.param('echo changed > "$TREE/base.txt"', ("-q", "ai_rc/v1.0.0"), 1, id="would-overwrite-a-changed-file"),
        pytest.param('touch "$TREE/.git/index.lock"', ("-q", "ai_rc/v1.0.0"), 128, id="locked-index"),
        pytest.param('touch "$TREE/.git/index.lock"', ("-q", "ai_main"), 128, id="locked-index-same-branch"),
        pytest.param(
            'git -C "$TREE" worktree add -q "$TREE/../held" ai_rc/v1.0.0 2>/dev/null || true',
            ("-q", "ai_rc/v1.0.0"),
            128,
            id="branch-another-worktree-holds",
        ),
        pytest.param("", ("-q", "no-such-branch"), 1, id="branch-that-does-not-exist"),
    ],
)
def test_a_checkout_git_refused_still_fails_with_gits_status(
    tmp_path: pathlib.Path, repo: ThrowawayRepo, before: str, args: tuple[str, ...], status: int
) -> None:
    repo.post_checkout_hook(tmp_path / "hook.log", 1)
    head = repo.git("rev-parse", "HEAD")

    result = _call(tmp_path, "git_checkout", repo.tree, *args, before=f"TREE={shlex.quote(str(repo.tree))}; {before}")

    assert result.returncode == status
    assert (repo.git("rev-parse", "--abbrev-ref", "HEAD"), repo.git("rev-parse", "HEAD")) == ("ai_main", head)
    assert "post-checkout" not in result.stderr


@pytest.mark.parametrize(
    "args", [("-q", "ai_main"), ("-q", "ai_rc/v1.0.0"), ("-q", "--detach")], ids=["same-branch", "other", "detach"]
)
def test_a_checkout_that_meets_unmerged_paths_still_fails(
    tmp_path: pathlib.Path, repo: ThrowawayRepo, args: tuple[str, ...]
) -> None:
    repo.commit("base.txt", "ours\n")
    repo.git("checkout", "-q", "-b", "theirs", "HEAD~1")
    repo.commit("base.txt", "theirs\n")
    repo.git("checkout", "-q", "ai_main")
    repo.post_checkout_hook(tmp_path / "hook.log", 1)
    merge = f"git -C {shlex.quote(str(repo.tree))} merge -q theirs >/dev/null 2>&1 || true"

    result = _call(tmp_path, "git_checkout", repo.tree, *args, before=merge)

    assert result.returncode == 1
    assert repo.git("rev-parse", "--abbrev-ref", "HEAD") == "ai_main"
    assert repo.git("ls-files", "-u") != ""


@pytest.mark.parametrize(
    "args",
    [
        pytest.param(("{wt}", "no-such-ref"), id="ref-that-does-not-exist"),
        pytest.param(("{wt}", "ai_main"), id="branch-the-repository-has-checked-out"),
        pytest.param(("-b", "ai_main", "{wt}", "ai_rc/v1.0.0"), id="new-branch-that-exists"),
    ],
)
def test_a_worktree_git_refused_still_fails_with_no_folder_left(
    tmp_path: pathlib.Path, repo: ThrowawayRepo, args: tuple[str, ...]
) -> None:
    repo.post_checkout_hook(tmp_path / "hook.log", 5)
    worktree = tmp_path / "wt"

    result = _call(tmp_path, "git_worktree_add", repo.tree, *(a.format(wt=worktree) for a in args))

    # git's own status: 128 for most refusals, 255 when its branch-creating child refused.
    assert result.returncode in (128, 255)
    assert not worktree.exists()
    assert "post-checkout" not in result.stderr


@pytest.mark.parametrize("hook_status", [None, 1], ids=["no-hook", "failing-hook"])
def test_a_call_starts_one_git_and_a_failed_checkout_one_more(
    tmp_path: pathlib.Path, repo: ThrowawayRepo, recording_shims: RecordingShims, hook_status: int | None
) -> None:
    if hook_status is not None:
        repo.post_checkout_hook(tmp_path / "hook.log", hook_status)
    # The real git is the first one on PATH after the shim's own folder.
    git = recording_shims.add("git", body='PATH="${PATH#*:}" exec git "$@"')
    worktree = tmp_path / "wt"

    checkout = _call(tmp_path, "git_checkout", repo.tree, "-q", "ai_rc/v1.0.0", path_dirs=[recording_shims.bin_dir])
    checkout_calls = list(git.calls)
    add = _call(tmp_path, "git_worktree_add", repo.tree, worktree, "ai_main", path_dirs=[recording_shims.bin_dir])

    assert (checkout.returncode, add.returncode) == (0, 0)
    tree = str(repo.tree)
    verbs = [next(word for word in call if not word.startswith("-") and word != tree) for call in checkout_calls]
    assert verbs == (["checkout"] if hook_status is None else ["checkout", "status"])
    assert [call[2:4] for call in git.calls[len(checkout_calls) :]] == [["worktree", "add"]]
