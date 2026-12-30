"""Tests of team/scripts/lib/cm/release_set_aside.sh: what a release sets aside before Step 4a's checkout."""

from __future__ import annotations

import pathlib

import pytest

from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.fixtures.throwaway_repo import ThrowawayRepo
from tests.fixtures.two_project import add_registered_project
from tests.unit.shell_harness import BashResult, run_bash

VERSION = "v1.1.0"
RC_BRANCH = f"ai_rc/{VERSION}"
NOTES = f"release-notes/{VERSION}.md"

# A release that stopped before its squash: the RC branch was checked out, then main again.
STOPPED = 'git -C "$REPO_ROOT" checkout -q "$RC_BRANCH" && git -C "$REPO_ROOT" checkout -q ai_main'
# A release that shipped a change to the line the operator edited.
SHIPPED_THE_SAME_LINE = (
    "printf 'release\\n' > \"$REPO_ROOT/base.txt\" && git -C \"$REPO_ROOT\" commit -q -m release -- base.txt"
)


@pytest.fixture
def project(two_project_root: pathlib.Path, throwaway_repo: ThrowawayRepo) -> pathlib.Path:
    """A registered project whose dev tree is the throwaway repository, its RC branch cut from main."""
    path = add_registered_project(two_project_root, "demo")
    cfg = path / "project.cfg"
    cfg.write_text(
        cfg.read_text(encoding="utf-8").replace("dev_tree_path = /dev/null", f"dev_tree_path = {throwaway_repo.tree}"),
        encoding="utf-8",
    )
    throwaway_repo.git("branch", RC_BRANCH)
    return path


def _run(tmp_path: pathlib.Path, project: pathlib.Path, repo: ThrowawayRepo, script: str) -> BashResult:
    """Run *script* with the set-aside's functions loaded and the globals a release gives them."""
    root = str(project.parents[1])
    env = build_scrubbed_env(
        home_dir=tmp_path,
        extra_env={
            "PGAI_AGENT_KANBAN_ROOT_PATH": root,
            "KANBAN_ROOT": root,
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp"),
            "REPO_ROOT": str(repo.tree),
            "PROJECT_NAME": project.name,
            "ACTIVE_RC": VERSION,
            "RC_BRANCH": RC_BRANCH,
        },
    )
    libs = "for lib in pp_run_ops git_checkout cm/release_set_aside; do source scripts/lib/$lib.sh; done\n"
    return run_bash(tmp_path, libs + script, base_env=env)


def _around(between: str) -> str:
    return f"cm_release_set_aside_changes\n{between}\ncm_release_put_back_changes\n"


def _write(repo: ThrowawayRepo, name: str, text: str, *, stage: bool = False) -> None:
    path = repo.tree / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    if stage:
        repo.git("add", "--", name)


def _staged(repo: ThrowawayRepo) -> list[str]:
    return sorted(name for name in repo.git("diff", "--cached", "--name-only", "-z").split("\0") if name)


def _inbox(project: pathlib.Path) -> str:
    path = project / "operator-inbox.md"
    return path.read_text(encoding="utf-8") if path.exists() else ""


@pytest.mark.rule("REL-36")
@pytest.mark.parametrize("notes_staged", [True, False], ids=["notes-staged", "notes-not-staged"])
def test_a_stopped_release_puts_the_changes_back_and_leaves_staged_notes_staged(
    tmp_path, project, throwaway_repo, notes_staged
):
    _write(throwaway_repo, NOTES, f"# {VERSION}\n", stage=notes_staged)
    _write(throwaway_repo, "docs/a b.md", "a new page\n", stage=True)
    _write(throwaway_repo, "base.txt", "base\nmy edit\n")

    result = _run(tmp_path, project, throwaway_repo, _around(STOPPED))

    assert result.returncode == 0, result.stderr
    assert "Put back the uncommitted changes" in result.stdout, result.stdout + result.stderr
    assert "WARNING" not in result.stderr, result.stderr
    assert throwaway_repo.git("stash", "list") == ""
    assert (throwaway_repo.tree / "base.txt").read_text(encoding="utf-8") == "base\nmy edit\n"
    assert _staged(throwaway_repo) == sorted(["docs/a b.md", *([NOTES] if notes_staged else [])])
    assert _inbox(project) == ""


@pytest.mark.rule("REL-36")
@pytest.mark.parametrize("notes_tracked", [True, False], ids=["notes-the-branch-tracks", "new-notes"])
def test_a_file_staged_and_then_edited_keeps_both_versions(tmp_path, project, throwaway_repo, notes_tracked):
    if notes_tracked:
        throwaway_repo.commit(NOTES, "s0\n", "notes")
        throwaway_repo.git("branch", "-f", RC_BRANCH, "ai_main")
    _write(throwaway_repo, NOTES, "s1\n", stage=True)
    _write(throwaway_repo, NOTES, "s1\ns2\n")
    _write(throwaway_repo, "base.txt", "base\none\n", stage=True)
    _write(throwaway_repo, "base.txt", "base\none\ntwo\n")

    result = _run(tmp_path, project, throwaway_repo, _around(STOPPED))

    assert result.returncode == 0, result.stderr
    assert throwaway_repo.git("stash", "list") == ""
    status = {line[3:]: line[:2] for line in _status_lines(throwaway_repo)}
    assert status == {"base.txt": "MM", NOTES: "MM" if notes_tracked else "AM"}
    assert throwaway_repo.git("show", f":{NOTES}") == "s1"
    assert (throwaway_repo.tree / NOTES).read_text(encoding="utf-8") == "s1\ns2\n"
    assert throwaway_repo.git("show", ":base.txt") == "base\none"
    assert (throwaway_repo.tree / "base.txt").read_text(encoding="utf-8") == "base\none\ntwo\n"


def _status_lines(repo: ThrowawayRepo) -> list[str]:
    """``git status --short`` of the tracked files, one line each, leading spaces kept."""
    return [line for line in repo.git("-c", "core.quotePath=false", "status", "--short", "-uno").split("\n") if line]


@pytest.mark.rule("REL-36")
@pytest.mark.parametrize("notes_staged", [True, False], ids=["notes-staged", "notes-not-staged"])
def test_a_change_that_does_not_apply_is_kept_in_its_stash_with_one_warning_and_one_inbox_entry(
    tmp_path, project, throwaway_repo, notes_staged
):
    if notes_staged:
        _write(throwaway_repo, NOTES, f"# {VERSION}\n", stage=True)
    _write(throwaway_repo, "base.txt", "my edit\n")

    result = _run(tmp_path, project, throwaway_repo, _around(SHIPPED_THE_SAME_LINE))

    assert result.returncode == 0, result.stderr
    (stash,) = throwaway_repo.git("stash", "list", "--format=%H").split()
    assert throwaway_repo.git("show", f"{stash}:base.txt") == "my edit"
    assert f"WARNING: kept git stash {stash}" in result.stderr, result.stderr
    assert _inbox(project).count(f"git stash {stash}") == 1, _inbox(project)
    assert (throwaway_repo.tree / "base.txt").read_text(encoding="utf-8") == "release\n"
    assert _staged(throwaway_repo) == ([NOTES] if notes_staged else [])


def _worktree(repo: ThrowawayRepo, path: pathlib.Path, branch: str, *options: str) -> pathlib.Path:
    repo.git("worktree", "add", "-q", *options, str(path), branch)
    return path


def _branch_of(path: pathlib.Path, repo: ThrowawayRepo) -> str:
    return repo.git("-C", str(path), "branch", "--show-current")


@pytest.mark.rule("REL-37")
def test_each_worktree_on_the_rc_branch_is_detached_with_its_files_and_one_line(tmp_path, project, throwaway_repo):
    first = _worktree(throwaway_repo, tmp_path / "first", RC_BRANCH)
    locked = _worktree(throwaway_repo, tmp_path / "locked", RC_BRANCH, "--force")
    throwaway_repo.git("worktree", "lock", str(locked))
    throwaway_repo.git("branch", "elsewhere")
    other = _worktree(throwaway_repo, tmp_path / "other", "elsewhere")
    (first / "unsaved.txt").write_text("note\n", encoding="utf-8")
    (first / "base.txt").write_text("an uncommitted edit\n", encoding="utf-8")
    script = 'cm_release_free_rc_branch\ngit_checkout "$REPO_ROOT" "$RC_BRANCH"'

    result = _run(tmp_path, project, throwaway_repo, script)

    assert result.returncode == 0, result.stderr
    detached = [line for line in result.stdout.splitlines() if "Detached the worktree at" in line]
    assert len(detached) == 2, result.stdout
    assert any(str(first) in line for line in detached) and any(str(locked) in line for line in detached)
    assert str(other) not in result.stdout + result.stderr
    assert [_branch_of(path, throwaway_repo) for path in (first, locked, other)] == ["", "", "elsewhere"]
    assert (first / "unsaved.txt").read_text(encoding="utf-8") == "note\n"
    assert (first / "base.txt").read_text(encoding="utf-8") == "an uncommitted edit\n"
    assert throwaway_repo.git("branch", "--show-current") == RC_BRANCH


@pytest.mark.rule("REL-37")
def test_a_worktree_in_the_middle_of_a_merge_is_one_warning_and_the_checkout_still_stops(
    tmp_path, project, throwaway_repo
):
    stuck = _worktree(throwaway_repo, tmp_path / "stuck", RC_BRANCH)
    throwaway_repo.git("-C", str(stuck), "branch", "side")
    for branch, text in ((RC_BRANCH, "rc\n"), ("side", "side\n")):
        throwaway_repo.git("-C", str(stuck), "checkout", "-q", branch)
        (stuck / "base.txt").write_text(text, encoding="utf-8")
        throwaway_repo.git("-C", str(stuck), "commit", "-q", "-am", branch)
    throwaway_repo.git("-C", str(stuck), "checkout", "-q", RC_BRANCH)
    assert run_bash(tmp_path, f"git -C '{stuck}' merge -q side").returncode != 0

    result = _run(
        tmp_path, project, throwaway_repo, 'cm_release_free_rc_branch\ngit -C "$REPO_ROOT" checkout -q "$RC_BRANCH"'
    )

    assert result.returncode != 0
    warnings = [line for line in result.stderr.splitlines() if "WARNING" in line]
    assert len(warnings) == 1 and str(stuck) in warnings[0], result.stderr
    assert _branch_of(stuck, throwaway_repo) == RC_BRANCH
    assert throwaway_repo.git("branch", "--show-current") == "ai_main"
