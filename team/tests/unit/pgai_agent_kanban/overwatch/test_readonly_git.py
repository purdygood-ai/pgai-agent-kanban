"""Tests of the one way block triage runs git: reads and worktree-registration cleanup only."""

from __future__ import annotations

import datetime
import os
import pathlib
import subprocess

import pytest

from pgai_agent_kanban.overwatch.block_record import load_block_record, write_block_record
from pgai_agent_kanban.overwatch.readonly_git import ReadOnlyGitRefused, run_readonly_git, run_worktree_cleanup
from pgai_agent_kanban.overwatch.worktree_residue import clear_residue
from tests.fixtures.recording_shims import RecordingShims
from tests.fixtures.throwaway_repo import ThrowawayRepo
from tests.fixtures.two_project import add_registered_project

_TASK = "CODER-20260101-001-example"


def _refs(repo: ThrowawayRepo) -> str:
    """Every ref with its commit, and what HEAD points at."""
    return repo.git("for-each-ref", "--format=%(refname) %(objectname)") + "\n" + repo.git("symbolic-ref", "HEAD")


def _stale_worktree(repo: ThrowawayRepo, base: pathlib.Path) -> pathlib.Path:
    """A worktree of the task on its own feature branch, whose commit the main branch also holds."""
    path = base / _TASK
    repo.git("worktree", "add", "-q", "-b", "feature/example", str(path))
    return path


@pytest.mark.rule("OVW-10")
def test_a_read_only_command_runs_and_returns_what_git_printed(throwaway_repo):
    head = throwaway_repo.commit("a.txt", "text\n")

    result = run_readonly_git(throwaway_repo.tree, "rev-parse", "HEAD")

    assert result.ok
    assert result.stdout.strip() == head


@pytest.mark.rule("OVW-21")
def test_output_asked_for_as_exact_bytes_comes_back_with_git_s_line_endings_and_undecodable_bytes(
    throwaway_repo: ThrowawayRepo, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    (throwaway_repo.tree / "run.bat").write_bytes(b"echo one\r\necho two\r\n")
    throwaway_repo.git("add", "run.bat")
    throwaway_repo.git("commit", "-q", "-m", "bat")
    (throwaway_repo.tree / "run.bat").write_bytes(b"echo one\r\necho two\r\na\rb\r\ncaf\xe9\n")
    printed = subprocess.run(
        ["git", "-C", str(throwaway_repo.tree), "diff", "HEAD"], capture_output=True, check=True
    ).stdout

    result = run_readonly_git(throwaway_repo.tree, "diff", "HEAD", exact_bytes=True)

    assert b"a\rb\r\n" in printed
    assert result.stdout.encode("utf-8", "surrogateescape") == printed


@pytest.mark.rule("OVW-10")
@pytest.mark.parametrize(
    "command",
    [
        pytest.param(("branch", "new-branch"), id="creates-a-ref"),
        pytest.param(("update-ref", "refs/heads/side", "HEAD~1"), id="moves-a-ref"),
        pytest.param(("branch", "-D", "side"), id="deletes-a-ref"),
        pytest.param(("commit", "--allow-empty", "-m", "change"), id="commits"),
        pytest.param(("checkout", "side"), id="moves-head"),
        pytest.param(("worktree", "add", "-b", "new-branch", "../added"), id="writing-form-of-a-readable-command"),
    ],
)
def test_a_command_that_writes_is_refused_and_leaves_every_ref_as_it_was(throwaway_repo, command):
    throwaway_repo.commit("a.txt", "text\n")
    throwaway_repo.git("branch", "side")
    before = _refs(throwaway_repo)

    with pytest.raises(ReadOnlyGitRefused):
        run_readonly_git(throwaway_repo.tree, *command)

    assert _refs(throwaway_repo) == before


@pytest.mark.rule("OVW-10")
@pytest.mark.parametrize(
    "command",
    [
        pytest.param(("add", "../added"), id="not-a-cleanup"),
        pytest.param(("remove", "--force", "{worktree}"), id="forced-removal"),
        pytest.param(("remove", "--force"), id="option-in-place-of-the-path"),
    ],
)
def test_the_worktree_cleanup_takes_nothing_but_an_unforced_removal_or_a_prune(throwaway_repo, tmp_path, command):
    worktree = _stale_worktree(throwaway_repo, tmp_path / "worktrees")
    (worktree / "unsaved.txt").write_text("work\n", encoding="utf-8")

    with pytest.raises(ReadOnlyGitRefused):
        run_worktree_cleanup(throwaway_repo.tree, *(word.format(worktree=worktree) for word in command))

    assert (worktree / "unsaved.txt").read_text(encoding="utf-8") == "work\n"
    assert not (tmp_path / "added").exists()


@pytest.mark.rule("OVW-10")
def test_clearing_a_stale_worktree_runs_only_reads_and_cleanup_and_keeps_every_ref(
    throwaway_repo: ThrowawayRepo,
    recording_shims: RecordingShims,
    two_project_root: pathlib.Path,
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
):
    project = add_registered_project(two_project_root, "demo")
    config = project / "project.cfg"
    config.write_text(config.read_text().replace("/dev/null", str(throwaway_repo.tree)), encoding="utf-8")
    task = project / "tasks" / _TASK
    task.mkdir()
    (task / "README.md").write_text(
        "# Task\n\n## Role\nCODER\n\n## Source Branch\nai_main\n\n## Feature Branch\nfeature/example\n",
        encoding="utf-8",
    )
    (task / "status.md").write_text("# Status\n\n## State\nBLOCKED\n", encoding="utf-8")
    write_block_record(task / "status.md", "worktree_create_failed", "CODER", ["branch=feature/example"])
    worktree = _stale_worktree(throwaway_repo, tmp_path / "worktrees")
    before = _refs(throwaway_repo)
    git = recording_shims.add("git", passthrough=True)
    monkeypatch.setenv("PATH", str(recording_shims.bin_dir), prepend=":")

    clear_residue(
        task,
        task / "artifacts" / "block-evidence",
        load_block_record(task / "status.md"),
        tmp_path / "worktrees",
        now=datetime.datetime(2026, 1, 15, 12, tzinfo=datetime.UTC),
    )

    triage_calls = list(git.calls)
    assert not worktree.exists()
    assert _refs(throwaway_repo) == before
    writes = [call[2:] for call in triage_calls if call[2:3] == ["worktree"] and call[3] != "list"]
    assert writes == [["worktree", "remove", str(worktree)], ["worktree", "prune"]]
    # Every other call is one of the reads: none names a command that can write a ref or a commit.
    reads = {"rev-parse", "rev-list", "log", "diff", "merge-base", "show-ref", "for-each-ref", "status", "worktree"}
    assert {call[2] for call in triage_calls} <= reads
