"""Tests of scripts/lib/wake_worktree_dirty.sh: what the wake keeps of a worktree it is about to remove."""

from __future__ import annotations

from pathlib import Path

import pytest

from pgai_agent_kanban.overwatch.block_gate import UNTRACKED_FILE_LIMIT
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.fixtures.throwaway_repo import ThrowawayRepo
from tests.unit.shell_harness import BashResult, run_bash

_TASK = "CODER-20260115-001-add-a-thing"
_FEATURE = f"ai_feature/{_TASK}"
# Both calls answer 0 when the worktree may be removed, 1 when it must stay.
_LOAD = "set -euo pipefail\nsource scripts/lib/wake_worktree_dirty.sh\n"
_SAVE = 'wake_worktree_save_uncommitted "$TASK_DIR" "$TREE"\n'
_KEEP_COMMITS = 'wake_worktree_keep_detached_commits line "$TASK" "$TREE" "$FEATURE"\n'


def _run(tmp_path: Path, repo: ThrowawayRepo, script: str, *, task: str = _TASK) -> BashResult:
    env = build_scrubbed_env(
        home_dir=tmp_path,
        extra_env={
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp"),
            "TASK": task,
            "TASK_DIR": str(tmp_path / "task"),
            "TREE": str(repo.tree),
            "FEATURE": f"ai_feature/{task}",
        },
    )
    return run_bash(tmp_path, _LOAD + script, base_env=env)


def _patches(tmp_path: Path) -> list[Path]:
    return sorted((tmp_path / "task/artifacts/block-evidence").glob("*.patch"))


@pytest.mark.rule("DISP-20")
def test_uncommitted_work_is_saved_as_a_patch_that_restores_it(tmp_path: Path, throwaway_repo: ThrowawayRepo) -> None:
    (throwaway_repo.tree / "base.txt").write_text("edited\n", encoding="utf-8")
    (throwaway_repo.tree / "new.txt").write_text("new\n", encoding="utf-8")
    done = _run(tmp_path, throwaway_repo, _SAVE)
    assert done.returncode == 0, done.stderr
    [patch] = _patches(tmp_path)

    throwaway_repo.git("worktree", "add", "-q", "--detach", str(tmp_path / "restored"))
    throwaway_repo.git("-C", str(tmp_path / "restored"), "apply", str(patch))
    assert (tmp_path / "restored/base.txt").read_text(encoding="utf-8") == "edited\n"
    assert (tmp_path / "restored/new.txt").read_text(encoding="utf-8") == "new\n"


@pytest.mark.rule("DISP-20")
@pytest.mark.parametrize("show_untracked", ["normal", "no"])
def test_a_new_file_alone_is_saved_whatever_git_is_set_to_show(
    tmp_path: Path, throwaway_repo: ThrowawayRepo, show_untracked: str
) -> None:
    throwaway_repo.git("config", "status.showUntrackedFiles", show_untracked)
    (throwaway_repo.tree / "new.txt").write_text("new\n", encoding="utf-8")
    done = _run(tmp_path, throwaway_repo, _SAVE)
    assert done.returncode == 0, done.stderr
    [patch] = _patches(tmp_path)

    (throwaway_repo.tree / "new.txt").unlink()
    throwaway_repo.git("apply", str(patch))
    assert (throwaway_repo.tree / "new.txt").read_text(encoding="utf-8") == "new\n"


@pytest.mark.rule("DISP-20")
def test_the_same_patch_is_not_written_twice(tmp_path: Path, throwaway_repo: ThrowawayRepo) -> None:
    (throwaway_repo.tree / "base.txt").write_text("edited\n", encoding="utf-8")
    done = _run(tmp_path, throwaway_repo, _SAVE + _SAVE)
    assert done.returncode == 0, done.stderr
    assert len(_patches(tmp_path)) == 1


@pytest.mark.rule("DISP-20")
def test_a_later_save_of_other_work_keeps_the_earlier_patch(tmp_path: Path, throwaway_repo: ThrowawayRepo) -> None:
    (throwaway_repo.tree / "base.txt").write_text("first\n", encoding="utf-8")
    done = _run(tmp_path, throwaway_repo, f'{_SAVE}echo second > "$TREE/base.txt"\n{_SAVE}')
    assert done.returncode == 0, done.stderr
    texts = [patch.read_text(encoding="utf-8") for patch in _patches(tmp_path)]
    assert sorted("+first" in text for text in texts) == [False, True]
    assert sorted("+second" in text for text in texts) == [False, True]


@pytest.mark.rule("DISP-20")
@pytest.mark.parametrize(
    "obstacle", ["file-over-the-save-limit", "evidence-folder-not-writable", "unreadable-worktree"]
)
def test_a_worktree_whose_changes_cannot_be_saved_is_kept(
    tmp_path: Path, throwaway_repo: ThrowawayRepo, obstacle: str
) -> None:
    (throwaway_repo.tree / "base.txt").write_text("edited\n", encoding="utf-8")
    if obstacle == "file-over-the-save-limit":
        with (throwaway_repo.tree / "big.bin").open("wb") as big:
            big.truncate(UNTRACKED_FILE_LIMIT + 1)
    elif obstacle == "evidence-folder-not-writable":
        (tmp_path / "task").mkdir()
        (tmp_path / "task/artifacts").write_text("a file where the folder goes\n", encoding="utf-8")
    else:
        (throwaway_repo.tree / ".git").rename(tmp_path / "git-directory-moved-away")
    done = _run(tmp_path, throwaway_repo, f'{_SAVE.strip()} || {{ echo "$WAKE_WORKTREE_KEPT_REASON"; exit 1; }}')
    assert done.returncode == 1, done.stderr
    assert str(throwaway_repo.tree) in done.stdout


@pytest.mark.rule("DISP-20")
@pytest.mark.parametrize("feature_branch", ["missing", "behind"])
def test_commits_made_on_a_detached_head_go_on_the_feature_branch(
    tmp_path: Path, throwaway_repo: ThrowawayRepo, feature_branch: str
) -> None:
    if feature_branch == "behind":
        throwaway_repo.git("branch", _FEATURE)
    throwaway_repo.git("checkout", "-q", "--detach")
    throwaway_repo.commit("one.txt", "one\n")
    tip = throwaway_repo.commit("two.txt", "two\n")
    done = _run(tmp_path, throwaway_repo, _KEEP_COMMITS)
    assert done.returncode == 0, done.stderr
    assert throwaway_repo.git("rev-parse", f"refs/heads/{_FEATURE}") == tip


@pytest.mark.rule("DISP-20")
def test_detached_commits_that_diverged_from_the_feature_branch_go_on_a_side_branch(
    tmp_path: Path, throwaway_repo: ThrowawayRepo
) -> None:
    throwaway_repo.git("checkout", "-q", "-b", _FEATURE)
    feature_tip = throwaway_repo.commit("feature.txt", "feature\n")
    throwaway_repo.git("checkout", "-q", "--detach", "ai_main")
    detached_tip = throwaway_repo.commit("detached.txt", "detached\n")
    done = _run(tmp_path, throwaway_repo, _KEEP_COMMITS)
    assert done.returncode == 0, done.stderr
    assert throwaway_repo.git("rev-parse", f"refs/heads/{_FEATURE}") == feature_tip
    holding = throwaway_repo.git("branch", "--format=%(refname:short)", "--points-at", detached_tip).splitlines()
    side_branches = [name for name in holding if name.startswith(f"{_FEATURE}-detached-")]
    assert len(side_branches) == 1, holding


@pytest.mark.rule("DISP-20")
def test_a_writers_commits_on_a_detached_head_go_on_its_feature_branch(
    tmp_path: Path, throwaway_repo: ThrowawayRepo
) -> None:
    writer_task = "WRITER-20260115-001-write-a-guide"
    throwaway_repo.git("checkout", "-q", "--detach")
    tip = throwaway_repo.commit("guide.md", "guide\n")
    done = _run(tmp_path, throwaway_repo, _KEEP_COMMITS, task=writer_task)
    assert done.returncode == 0, done.stderr
    assert throwaway_repo.git("rev-parse", f"refs/heads/ai_feature/{writer_task}") == tip


@pytest.mark.rule("DISP-20")
def test_a_worktree_whose_detached_commits_no_branch_can_take_is_kept(
    tmp_path: Path, throwaway_repo: ThrowawayRepo
) -> None:
    # Git holds no branch "ai_feature/<x>" beside a branch "ai_feature".
    throwaway_repo.git("branch", "ai_feature")
    throwaway_repo.git("checkout", "-q", "--detach")
    tip = throwaway_repo.commit("detached.txt", "detached\n")
    done = _run(tmp_path, throwaway_repo, f'{_KEEP_COMMITS.strip()} || {{ echo "$line"; exit 1; }}')
    assert done.returncode == 1, done.stderr
    assert str(throwaway_repo.tree) in done.stdout
    assert throwaway_repo.git("rev-parse", "HEAD") == tip
