"""Tests of ``scripts/dashboard/git-recent-tags.sh``: whose release tags the tag pane shows."""

from __future__ import annotations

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
    return run_bash(root.parent, " ".join(["bash scripts/dashboard/git-recent-tags.sh", *args]), base_env=env)


def _render(root: pathlib.Path, *args: str, **extra_env: str) -> str:
    """What the pane prints for the kanban root *root*."""
    done = _run(root, *args, **extra_env)
    assert done.returncode == 0, done.stderr
    return done.stdout


@pytest.mark.rule("DASH-06")
def test_the_tag_pane_reads_each_projects_own_dev_tree_with_its_branch_prefix(
    two_project_root: pathlib.Path, throwaway_repo_template: ThrowawayRepo, tmp_path: pathlib.Path
):
    trees = {}
    for name, prefix, version in (
        ("project-a", "ai_", "v1.1.0"),
        ("project-b", "rel_", "v2.1.0"),
        ("dashboard", "ai_", "v3.0.0"),
    ):
        repo = copy_throwaway_repo(throwaway_repo_template, tmp_path / name)
        repo.git("tag", f"{prefix}{version}")
        # A tag the project's prefix does not cover is not the project's.
        repo.git("tag", "other_v7.0.0")
        trees[name] = repo.tree
        if name != "dashboard":
            use_dev_tree(two_project_root, name, repo.tree, prefix)

    # PGAI_DEV_TREE_PATH is the checkout the dashboard itself was started with.
    shown = {
        name: _render(two_project_root, f"--project {name}", PGAI_DEV_TREE_PATH=str(trees["dashboard"]))
        for name in ("project-a", "project-b")
    }

    versions = ("v1.1.0", "v2.1.0", "v3.0.0", "v7.0.0")
    assert [version for version in versions if version in shown["project-a"]] == ["v1.1.0"]
    assert [version for version in versions if version in shown["project-b"]] == ["v2.1.0"]


@pytest.mark.rule("DASH-06")
@pytest.mark.parametrize("is_folder", [False, True], ids=["missing", "not-a-repository"])
def test_a_dev_tree_that_cannot_be_read_is_named_and_the_next_project_still_shown(
    two_project_root: pathlib.Path, throwaway_repo: ThrowawayRepo, tmp_path: pathlib.Path, is_folder: bool
):
    unreadable = tmp_path / "gone-tree"
    if is_folder:
        unreadable.mkdir()
    use_dev_tree(two_project_root, "project-a", unreadable, "ai_")
    throwaway_repo.git("tag", "ai_v1.0.0")
    use_dev_tree(two_project_root, "project-b", throwaway_repo.tree, "ai_")

    shown = _render(two_project_root)

    assert str(unreadable) in shown
    assert "v1.0.0" in shown


@pytest.mark.rule("DASH-02", "DASH-06")
def test_a_repository_whose_tags_cannot_be_read_is_named(two_project_root: pathlib.Path, throwaway_repo: ThrowawayRepo):
    throwaway_repo.git("tag", "ai_v1.0.0")
    (throwaway_repo.tree / ".git" / "packed-refs").write_text("not a ref line\n", encoding="utf-8")
    use_dev_tree(two_project_root, "project-a", throwaway_repo.tree, "ai_")

    shown = _render(two_project_root, "--project project-a")

    assert str(throwaway_repo.tree) in shown
    assert "(no tags found)" not in shown


@pytest.mark.rule("DASH-02", "DASH-06")
def test_a_damaged_repository_is_named_and_the_next_projects_tags_still_listed(
    two_project_root: pathlib.Path, throwaway_repo_template: ThrowawayRepo, tmp_path: pathlib.Path
):
    damaged = copy_throwaway_repo(throwaway_repo_template, tmp_path / "damaged")
    damaged.git("tag", "ai_v1.0.0")
    (damaged.tree / ".git" / "packed-refs").write_text("not a ref line\n", encoding="utf-8")
    use_dev_tree(two_project_root, "project-a", damaged.tree, "ai_")
    healthy = copy_throwaway_repo(throwaway_repo_template, tmp_path / "healthy")
    healthy.git("tag", "ai_v2.0.0")
    use_dev_tree(two_project_root, "project-b", healthy.tree, "ai_")

    first, second = _render(two_project_root).split("=== Recent Tags (newest first): project-b ===")

    assert f"git tags could not be read: {damaged.tree}" in first
    assert "ai_v2.0.0" in second


@pytest.mark.rule("DASH-06")
def test_a_repository_with_no_matching_tag_shows_no_tags_found(
    two_project_root: pathlib.Path, throwaway_repo: ThrowawayRepo
):
    use_dev_tree(two_project_root, "project-a", throwaway_repo.tree, "ai_")

    shown = _render(two_project_root, "--project project-a")

    assert "(no tags found)" in shown
    assert str(throwaway_repo.tree) not in shown


@pytest.mark.rule("DASH-06")
def test_a_project_without_a_dev_tree_is_named_and_borrows_no_other_checkout(
    two_project_root: pathlib.Path, throwaway_repo: ThrowawayRepo
):
    throwaway_repo.git("tag", "v3.0.0")
    cfg = two_project_root / "projects/project-a/project.cfg"
    cfg.write_text(cfg.read_text(encoding="utf-8").replace("dev_tree_path = /dev/null\n", ""), encoding="utf-8")

    shown = _render(two_project_root, "--project project-a", PGAI_DEV_TREE_PATH=str(throwaway_repo.tree))

    assert "v3.0.0" not in shown
    assert any("not available" in line and "project-a" in line for line in shown.splitlines())


@pytest.mark.rule("DASH-06")
def test_the_tag_pane_runs_no_network_git(
    two_project_root: pathlib.Path, throwaway_repo: ThrowawayRepo, recording_shims: RecordingShims
):
    throwaway_repo.git("tag", "ai_v1.0.0")
    use_dev_tree(two_project_root, "project-a", throwaway_repo.tree, "ai_")
    git = recording_shims.add("git", passthrough=True)

    assert "v1.0.0" in _render(two_project_root)
    assert git.calls
    assert [call for call in git.calls if not set(NETWORK_CAPABLE_VERBS).isdisjoint(call)] == []


@pytest.mark.rule("COMMON-05")
@pytest.mark.parametrize("args", [pytest.param(('--project', '""'), id="empty"), pytest.param(("--project",), id="last-word")])
def test_a_project_flag_without_a_value_is_refused_before_any_project_is_read(
    two_project_root: pathlib.Path, recording_shims: RecordingShims, args
):
    git = recording_shims.add("git", passthrough=True)

    done = _run(two_project_root, *args, PGAI_PROJECT_NAME="project-a")

    assert done.returncode == 1
    assert done.stdout == ""
    assert "git-recent-tags.sh: --project needs a value (see git-recent-tags.sh --help)" in done.stderr
    assert git.calls == []
