"""Tests of team/scripts/lib/overwatch-checks/check-orphan-rc-branches.sh: which RC branches it deletes, and where."""

from __future__ import annotations

import pathlib

import pytest

from pgai_agent_kanban.discovery.items import bug_filed_date, bug_severity
from pgai_agent_kanban.ops.context import OpsContext
from pgai_agent_kanban.overwatch import inbox
from tests.fixtures.failing_intake import failing_intake
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.fixtures.throwaway_repo import ThrowawayRepo
from tests.fixtures.two_project import add_registered_project
from tests.unit.shell_harness import run_bash

_PROJECT = "demo"
_MAIN = "ai_main"
_TAG = "ai_v1.1.0"
_BRANCH = "ai_rc/v1.1.0"
_CHECK = "scripts/lib/overwatch-checks/check-orphan-rc-branches.sh"
_NETWORK_VERBS = {"fetch", "ls-remote", "pull", "push"}


@pytest.fixture
def project(two_project_root, throwaway_repo) -> pathlib.Path:
    """A project over the test's repository, with no RC open, a bugs folder and no push setting."""
    folder = add_registered_project(two_project_root, _PROJECT)
    (folder / "bugs").mkdir()
    _configure(folder, throwaway_repo)
    return folder


def _configure(project: pathlib.Path, repo: ThrowawayRepo, *lines: str) -> None:
    config = ["[project]", f"dev_tree_path = {repo.tree}", "branch_prefix = ai_", *lines]
    (project / "project.cfg").write_text("\n".join(config) + "\n", encoding="utf-8")


def _run_check(
    tmp_path: pathlib.Path, project: pathlib.Path, *path_dirs: pathlib.Path, script: str = f"bash {_CHECK}"
) -> None:
    env = build_scrubbed_env(
        home_dir=tmp_path,
        extra_path_dirs=path_dirs,
        extra_env={
            "KANBAN_ROOT": str(project.parents[1]),
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(project.parents[1]),
            "OVERWATCH_PROJECT": _PROJECT,
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp"),
            "GIT_CONFIG_GLOBAL": "/dev/null",
            "GIT_CONFIG_NOSYSTEM": "1",
        },
    )
    result = run_bash(tmp_path, script, base_env=env)
    assert result.returncode == 0, result.stderr


def _rc_branch(repo: ThrowawayRepo) -> str:
    """The RC branch with one commit of work, main checked out again; the branch's tip."""
    repo.git("checkout", "-q", "-b", _BRANCH)
    tip = repo.commit("work.txt", "work\n")
    repo.git("checkout", "-q", _MAIN)
    return tip


def _squash_release(repo: ThrowawayRepo) -> None:
    repo.git("merge", "-q", "--squash", _BRANCH)
    repo.git("commit", "-q", "-m", "release")
    repo.git("tag", _TAG)


def _merge_release(repo: ThrowawayRepo) -> None:
    repo.git("merge", "-q", "--no-ff", "-m", "release", _BRANCH)
    repo.commit("notes.txt", "notes\n")
    repo.git("tag", _TAG)


def _release_without_the_work(repo: ThrowawayRepo) -> None:
    repo.git("tag", _TAG)


def _release_before_the_work(repo: ThrowawayRepo) -> None:
    """The tag was cut first; the work reached main only after it."""
    repo.git("tag", _TAG)
    repo.git("merge", "-q", _BRANCH)


def _no_release(repo: ThrowawayRepo) -> None:
    """The work is on main, but no tag was cut."""
    repo.git("merge", "-q", _BRANCH)


def _branches(repo: ThrowawayRepo) -> list[str]:
    return repo.git("for-each-ref", "--format=%(refname:short)", f"refs/heads/{_BRANCH}").splitlines()


def _remote_branches(repo: ThrowawayRepo) -> list[str]:
    return repo.remote_git("for-each-ref", "--format=%(refname:short)", f"refs/heads/{_BRANCH}").splitlines()


def _bugs_naming_the_branch(project: pathlib.Path) -> int:
    return sum(_BRANCH in path.read_text(encoding="utf-8") for path in (project / "bugs").glob("BUG-*.md"))


@pytest.mark.rule("OVW-14")
@pytest.mark.parametrize(
    ("release", "kept"),
    [
        pytest.param(_squash_release, False, id="squash-release"),
        pytest.param(_merge_release, False, id="merge-release"),
        pytest.param(_release_without_the_work, True, id="tag-without-the-work"),
        pytest.param(_release_before_the_work, True, id="work-on-main-after-the-tag"),
        pytest.param(_no_release, True, id="no-tag"),
    ],
)
def test_a_local_rc_branch_is_deleted_only_when_its_tag_holds_its_work(
    tmp_path, project, throwaway_repo, release, kept
):
    _rc_branch(throwaway_repo)
    release(throwaway_repo)

    _run_check(tmp_path, project)

    assert _branches(throwaway_repo) == ([_BRANCH] if kept else [])


@pytest.mark.rule("OVW-14")
def test_a_branch_that_gained_a_commit_after_it_was_proven_released_is_kept(tmp_path, project, throwaway_repo):
    _rc_branch(throwaway_repo)
    _squash_release(throwaway_repo)
    later = throwaway_repo.commit("later.txt", "later work\n")
    throwaway_repo.git("reset", "-q", "--hard", _TAG)
    # The commit lands between the proof and the repair that takes the repo lock.
    script = f"""
        source scripts/lib/overwatch_protocol.sh; source {_CHECK}
        eval "real_$(declare -f overwatch_halt_first_fix)"
        overwatch_halt_first_fix() {{
            git -C {throwaway_repo.tree} update-ref refs/heads/{_BRANCH} {later}
            real_overwatch_halt_first_fix "$@"
        }}
        overwatch_check_orphan_rc_branches"""

    _run_check(tmp_path, project, script=script)

    assert throwaway_repo.git("rev-parse", _BRANCH) == later


@pytest.mark.rule("OVW-14")
@pytest.mark.parametrize(
    ("setting", "pushes"),
    [("push_to_remote = true", True), ("", True), ("push_to_remote = false", False)],
    ids=["push", "push-by-default", "no-push"],
)
def test_the_remote_branch_is_deleted_only_when_the_project_pushes(
    tmp_path, project, throwaway_repo, recording_shims, setting, pushes
):
    _configure(project, throwaway_repo, setting)
    _rc_branch(throwaway_repo)
    throwaway_repo.git("push", "-q", "origin", _BRANCH)
    _squash_release(throwaway_repo)
    git = recording_shims.add("git", passthrough=True)

    _run_check(tmp_path, project, recording_shims.bin_dir)

    assert _branches(throwaway_repo) == []
    assert _remote_branches(throwaway_repo) == ([] if pushes else [_BRANCH])
    assert any(_NETWORK_VERBS & set(call) for call in git.calls) is pushes


@pytest.mark.rule("OVW-14")
def test_a_remote_branch_holding_later_work_is_kept_and_named_in_one_inbox_entry(tmp_path, project, throwaway_repo):
    proven = _rc_branch(throwaway_repo)
    throwaway_repo.git("checkout", "-q", _BRANCH)
    later = throwaway_repo.commit("later.txt", "later work\n")
    throwaway_repo.git("push", "-q", "origin", _BRANCH)
    throwaway_repo.git("reset", "-q", "--hard", proven)
    throwaway_repo.git("checkout", "-q", _MAIN)
    _squash_release(throwaway_repo)

    _run_check(tmp_path, project)

    assert throwaway_repo.remote_git("rev-parse", _BRANCH) == later
    (entry,) = inbox.list_open(OpsContext(kanban_root=project.parents[1]), _PROJECT)
    assert _BRANCH in entry.question


@pytest.mark.rule("OVW-14")
def test_a_report_that_could_not_be_filed_is_filed_by_the_next_sweep(tmp_path, project, throwaway_repo):
    _rc_branch(throwaway_repo)
    _release_without_the_work(throwaway_repo)
    (project / "bugs").rmdir()
    _run_check(tmp_path, project)
    (project / "bugs").mkdir(exist_ok=True)
    assert _bugs_naming_the_branch(project) == 0

    _run_check(tmp_path, project)

    assert _bugs_naming_the_branch(project) == 1


@pytest.mark.rule("OVW-14", "OVW-27")
def test_a_released_branch_checked_out_in_a_linked_worktree_is_kept_and_reported_once(
    tmp_path, project, throwaway_repo
):
    _rc_branch(throwaway_repo)
    _squash_release(throwaway_repo)
    throwaway_repo.git("worktree", "add", "-q", str(tmp_path / "linked"), _BRANCH)

    _run_check(tmp_path, project)
    _run_check(tmp_path, project)

    assert _branches(throwaway_repo) == [_BRANCH]
    assert _bugs_naming_the_branch(project) == 1
    [bug] = (project / "bugs").glob("BUG-*.md")
    assert bug_severity(str(bug)) == "low"
    assert bug_filed_date(str(bug))[0] is not None


@pytest.mark.rule("OVW-14")
def test_a_report_intake_failed_to_file_is_filed_by_the_next_sweep(tmp_path, project, throwaway_repo):
    _rc_branch(throwaway_repo)
    _release_without_the_work(throwaway_repo)
    intake = failing_intake(tmp_path)
    script = f"""
        source scripts/lib/overwatch_protocol.sh; source {_CHECK}
        {intake.shell_override}
        overwatch_check_orphan_rc_branches"""
    _run_check(tmp_path, project, script=script)
    assert (intake.calls(), _bugs_naming_the_branch(project)) == (1, 0)

    _run_check(tmp_path, project)

    assert _bugs_naming_the_branch(project) == 1
