"""Tests of ``scripts/dashboard/git-status.sh``: whose repository the git pane reads, and what it leaves alone."""

from __future__ import annotations

import os
import pathlib

import pytest

from tests.fixtures.git_network_stub import NETWORK_CAPABLE_VERBS
from tests.fixtures.project_dev_tree import use_dev_tree
from tests.fixtures.recording_shims import RecordingShims
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.fixtures.throwaway_repo import ThrowawayRepo, copy_throwaway_repo
from tests.unit.shell_harness import BashResult, run_bash


def _run(root: pathlib.Path, *args: str, **extra_env: str) -> BashResult:
    """Run the pane once with *args* for the kanban root *root*."""
    env = build_scrubbed_env(
        home_dir=root.parent,
        extra_path_dirs=[root.parent / "shim-bin"],
        extra_env={
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(root.parent / "temp"),
            "NO_COLOR": "1",
            # A folder that is no repository stays none, whatever holds the test's temp folder.
            "GIT_CEILING_DIRECTORIES": str(root.parent),
            **extra_env,
        },
    )
    return run_bash(root.parent, " ".join(["bash scripts/dashboard/git-status.sh", *args]), base_env=env)


def _render(root: pathlib.Path, *args: str, **extra_env: str) -> str:
    """What the pane prints for the kanban root *root*."""
    done = _run(root, *args, **extra_env)
    assert done.returncode == 0, done.stderr
    return done.stdout


@pytest.mark.rule("DASH-06")
def test_the_git_pane_runs_no_network_git(
    two_project_root: pathlib.Path, throwaway_repo: ThrowawayRepo, recording_shims: RecordingShims
):
    throwaway_repo.git("branch", "ai_rc/v1.1.0")
    throwaway_repo.git("tag", "ai_v1.0.0")
    use_dev_tree(two_project_root, "project-a", throwaway_repo.tree, "ai_")
    git = recording_shims.add("git", passthrough=True)

    shown = _render(two_project_root)

    assert "ai_rc/v1.1.0" in shown
    assert git.calls
    assert [call for call in git.calls if not set(NETWORK_CAPABLE_VERBS).isdisjoint(call)] == []


@pytest.mark.rule("DASH-06")
def test_the_git_pane_never_writes_the_index_of_the_dev_tree(
    two_project_root: pathlib.Path, throwaway_repo: ThrowawayRepo
):
    use_dev_tree(two_project_root, "project-a", throwaway_repo.tree, "ai_")
    # Same content, another time: a plain git status now takes the index lock to store the new time.
    os.utime(throwaway_repo.tree / "base.txt", (1_000_000_000, 1_000_000_000))
    index = throwaway_repo.tree / ".git" / "index"
    before = (index.stat().st_ino, index.read_bytes())

    _render(two_project_root)

    assert (index.stat().st_ino, index.read_bytes()) == before
    throwaway_repo.git("status")
    assert index.read_bytes() != before[1], "the tree gave git status no reason to write the index"


@pytest.mark.rule("DASH-06")
def test_the_git_pane_reads_each_projects_own_dev_tree_with_its_branch_prefix(
    two_project_root: pathlib.Path, throwaway_repo_template: ThrowawayRepo, tmp_path: pathlib.Path
):
    trees = {}
    for name, prefix in (("project-a", "ai_"), ("project-b", "rel_"), ("dashboard", "own_")):
        trees[name] = repo = copy_throwaway_repo(throwaway_repo_template, tmp_path / name)
        repo.git("checkout", "-q", "-B", f"{prefix}main")
        repo.commit("change.txt", "text\n", f"work of {name}")
        repo.git("branch", f"{prefix}rc/v1.1.0")
        repo.git("tag", f"{prefix}v1.0.0")
        # A ref the project's prefix does not cover is not the project's.
        repo.git("branch", "other_rc/v7.0.0")
        repo.git("tag", "other_v7.0.0")
        if name != "dashboard":
            use_dev_tree(two_project_root, name, repo.tree, prefix)

    # PGAI_DEV_TREE_PATH is the checkout the dashboard itself was started with.
    shown = {
        name: _render(two_project_root, f"--project {name}", PGAI_DEV_TREE_PATH=str(trees["dashboard"].tree))
        for name in ("project-a", "project-b")
    }

    for name, prefix in (("project-a", "ai_"), ("project-b", "rel_")):
        for text in (str(trees[name].tree), f"work of {name}", f"{prefix}rc/v1.1.0", f"{prefix}v1.0.0"):
            assert text in shown[name], f"{name}: {text} is not shown:\n{shown[name]}"
    assert "rel_" not in shown["project-a"]
    assert "ai_v" not in shown["project-b"]
    for text in ("other_", "own_", "work of dashboard"):
        assert text not in "".join(shown.values())


@pytest.mark.rule("DASH-06")
@pytest.mark.parametrize("is_folder", [False, True], ids=["missing", "not-a-repository"])
def test_a_dev_tree_that_cannot_be_read_is_named_and_the_next_project_still_shown(
    two_project_root: pathlib.Path, throwaway_repo: ThrowawayRepo, tmp_path: pathlib.Path, is_folder: bool
):
    unreadable = tmp_path / "gone-tree"
    if is_folder:
        unreadable.mkdir()
    use_dev_tree(two_project_root, "project-a", unreadable, "ai_")
    throwaway_repo.commit("change.txt", "text\n", "work of project-b")
    use_dev_tree(two_project_root, "project-b", throwaway_repo.tree, "ai_")

    shown = _render(two_project_root)

    refusals = [line for line in shown.splitlines() if "not available" in line]
    assert len(refusals) == 1
    assert str(unreadable) in refusals[0]
    assert "work of project-b" in shown


@pytest.mark.rule("GIT-06")
@pytest.mark.parametrize(
    ("configured", "remote", "ahead"),
    [("git_remote_name = upstream", "upstream", 3), ("", "origin", 2)],
    ids=["configured", "default"],
)
def test_the_sync_status_is_read_against_the_projects_remote(
    two_project_root: pathlib.Path, throwaway_repo: ThrowawayRepo, configured: str, remote: str, ahead: int
):
    # Two remotes that each lack another number of commits.
    throwaway_repo.git("update-ref", "refs/remotes/upstream/ai_main", "HEAD")
    throwaway_repo.commit("one.txt", "text\n")
    throwaway_repo.git("update-ref", "refs/remotes/origin/ai_main", "HEAD")
    throwaway_repo.commit("two.txt", "text\n")
    throwaway_repo.commit("three.txt", "text\n")
    use_dev_tree(two_project_root, "project-a", throwaway_repo.tree, "ai_")
    cfg = two_project_root / "projects" / "project-a" / "project.cfg"
    cfg.write_text(cfg.read_text(encoding="utf-8").replace("git_remote_name = origin", configured), encoding="utf-8")

    shown = _render(two_project_root, "--project project-a")

    compared = [line for line in shown.splitlines() if "/ai_main" in line]
    assert len(compared) == 1, shown
    assert f"{remote}/ai_main" in compared[0]
    assert str(ahead) in compared[0].split()


@pytest.mark.rule("DASH-02")
def test_a_sync_state_git_cannot_count_is_unknown_and_not_in_sync(
    two_project_root: pathlib.Path, throwaway_repo: ThrowawayRepo
):
    use_dev_tree(two_project_root, "project-a", throwaway_repo.tree, "ai_")
    # The remote's branch names a commit this repository does not hold.
    (throwaway_repo.tree / ".git/refs/remotes/origin/ai_main").write_text("1" * 40 + "\n", encoding="utf-8")

    shown = _render(two_project_root, "--project project-a")

    (line,) = [line for line in shown.splitlines() if "Current:" in line]
    assert "unknown" in line
    assert "in sync" not in line


def _uncommitted(shown: str) -> list[str]:
    """The lines under "Uncommitted Changes" in the first project of *shown*, without the rule."""
    section = shown.partition("Uncommitted Changes")[2].partition("In-flight")[0]
    return [line.strip() for line in section.splitlines() if line.strip() and not line.strip().startswith("─")]


@pytest.mark.rule("DASH-02")
def test_uncommitted_changes_git_cannot_read_are_shown_as_unknown(
    two_project_root: pathlib.Path, throwaway_repo: ThrowawayRepo
):
    use_dev_tree(two_project_root, "project-a", throwaway_repo.tree, "ai_")
    (throwaway_repo.tree / ".git/index").write_bytes(b"not an index")

    shown = _render(two_project_root, "--project project-a")

    section = shown.partition("Uncommitted Changes")[2].partition("In-flight")[0]
    assert "unknown" in section


@pytest.mark.rule("DASH-02")
def test_a_damaged_index_shows_the_rest_of_its_project_and_every_later_project(
    two_project_root: pathlib.Path, throwaway_repo_template: ThrowawayRepo, tmp_path: pathlib.Path
):
    damaged = copy_throwaway_repo(throwaway_repo_template, tmp_path / "damaged")
    damaged.git("branch", "ai_rc/v1.1.0")
    (damaged.tree / ".git/index").write_bytes(b"not an index")
    use_dev_tree(two_project_root, "project-a", damaged.tree, "ai_")
    healthy = copy_throwaway_repo(throwaway_repo_template, tmp_path / "healthy")
    healthy.git("branch", "ai_rc/v2.1.0")
    use_dev_tree(two_project_root, "project-b", healthy.tree, "ai_")

    shown = _render(two_project_root)

    assert _uncommitted(shown) == ["unknown"]
    assert "ai_rc/v1.1.0" in shown
    assert "ai_rc/v2.1.0" in shown


@pytest.mark.rule("DASH-02")
@pytest.mark.parametrize(
    ("changes", "lines"),
    [({}, ["none"]), ({"staged.txt": True, "untracked.txt": False}, ["1 staged", "1 untracked"])],
    ids=["clean", "one-staged-one-untracked"],
)
def test_a_readable_tree_shows_none_or_its_counts(
    two_project_root: pathlib.Path, throwaway_repo: ThrowawayRepo, changes: dict[str, bool], lines: list[str]
):
    for name, staged in changes.items():
        (throwaway_repo.tree / name).write_text("new\n", encoding="utf-8")
        if staged:
            throwaway_repo.git("add", name)
    use_dev_tree(two_project_root, "project-a", throwaway_repo.tree, "ai_")

    assert _uncommitted(_render(two_project_root, "--project project-a")) == lines


@pytest.mark.rule("COMMON-05")
@pytest.mark.parametrize("args", [pytest.param(('--project', '""'), id="empty"), pytest.param(("--project",), id="last-word")])
def test_a_project_flag_without_a_value_is_refused_before_any_project_is_read(
    two_project_root: pathlib.Path, recording_shims: RecordingShims, args
):
    git = recording_shims.add("git", passthrough=True)

    done = _run(two_project_root, *args, PGAI_PROJECT_NAME="project-a")

    assert done.returncode == 1
    assert done.stdout == ""
    assert "git-status.sh: --project needs a value (see git-status.sh --help)" in done.stderr
    assert git.calls == []
