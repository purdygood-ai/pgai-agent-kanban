"""Tests of team/scripts/cm/push-watchdog.sh: it pushes what a release left unpushed."""

from __future__ import annotations

import pathlib
import shlex

import pytest

from tests.fixtures.real_command import real_command
from tests.fixtures.recording_shims import RecordingShims
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.fixtures.throwaway_repo import ThrowawayRepo
from tests.unit.shell_harness import BashResult, run_bash

PROJECT = "project-a"
MAIN = "ai_main"
RC = "ai_rc/v1.0.0"
NETWORK_VERBS = {"fetch", "pull", "push", "ls-remote"}


def configure(root: pathlib.Path, repo: ThrowawayRepo, *lines: str, prefix: str = "ai_") -> None:
    """Point project-a at *repo*. project-b keeps the fixture's dev tree, which is no repository."""
    (root / "projects" / PROJECT / "project.cfg").write_text(
        f"[project]\ndev_tree_path = {repo.tree}\nbranch_prefix = {prefix}\n" + "".join(f"{line}\n" for line in lines),
        encoding="utf-8",
    )


def watchdog(
    tmp_path: pathlib.Path, root: pathlib.Path, *path_dirs: pathlib.Path, words: str = "", returncode: int = 0
) -> BashResult:
    """Run the watchdog once with *words*, over every project of *root* when they name none.

    It exits 0 whatever its pushes do; *returncode* is the exit a refused command line gives.
    """
    env = build_scrubbed_env(
        home_dir=tmp_path,
        extra_path_dirs=path_dirs,
        extra_env={
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp"),
            "GIT_CONFIG_GLOBAL": "/dev/null",
            "GIT_CONFIG_NOSYSTEM": "1",
        },
    )
    result = run_bash(tmp_path, f"bash scripts/cm/push-watchdog.sh {words}", base_env=env)
    assert result.returncode == returncode, result.stderr
    return result


def remote_refs(repo: ThrowawayRepo, kind: str) -> set[str]:
    """The short names of the remote's branches (kind ``heads``) or tags (kind ``tags``)."""
    return set(repo.remote_git("for-each-ref", "--format=%(refname:lstrip=2)", f"refs/{kind}").splitlines())


def push_rc_branch(repo: ThrowawayRepo, branch: str = RC) -> str:
    """Put *branch* on the remote only, one commit ahead of main; that commit's hash."""
    repo.git("checkout", "-q", "-b", branch)
    tip = repo.commit("feature.txt", f"{branch}\n")
    repo.git("push", "-q", "origin", branch)
    repo.git("checkout", "-q", MAIN)
    return tip


def record_push_lag(root: pathlib.Path, branch: str = RC, version: str = "v1.0.0", rc_tip: str = "") -> None:
    """Append the Push Lag Event a release writes when the remote refused the RC branch's delete."""
    tip_line = f"RC Tip: {rc_tip}\n" if rc_tip else ""
    with (root / "projects" / PROJECT / "release-state.md").open("a", encoding="utf-8") as handle:
        handle.write(
            "\n## Push Lag Event\nTimestamp: 2026-01-15T12:00:00Z\n"
            f"Version: {version}\nRemote: origin\n{tip_line}Not On Remote:\n"
            f"  - {branch} (still on origin; deletion failed)\n"
        )


@pytest.mark.rule("REL-11")
@pytest.mark.parametrize(
    ("prefix", "own_tag", "foreign_tag"),
    [pytest.param("ai_", "ai_v1.0.0", "v9.0.0", id="prefixed"), pytest.param("", "v1.0.0", "ai_v9.0.0", id="bare")],
)
def test_main_and_the_projects_own_missing_release_tags_reach_the_remote(
    two_project_root, tmp_path, throwaway_repo, prefix, own_tag, foreign_tag
):
    main = f"{prefix}main"
    if main != MAIN:
        throwaway_repo.git("branch", "-m", main)
        throwaway_repo.git("push", "-q", "origin", main)
    configure(two_project_root, throwaway_repo, prefix=prefix)
    released = throwaway_repo.commit("release.txt", "released\n")
    for tag in (own_tag, foreign_tag, f"{prefix}vnext"):
        throwaway_repo.git("tag", tag)

    watchdog(tmp_path, two_project_root)

    assert throwaway_repo.remote_git("rev-parse", main) == released
    assert remote_refs(throwaway_repo, "tags") == {own_tag}


@pytest.mark.rule("REL-11")
def test_only_the_rc_branch_of_the_push_lag_event_is_deleted(two_project_root, tmp_path, throwaway_repo):
    configure(two_project_root, throwaway_repo)
    tip = push_rc_branch(throwaway_repo)
    push_rc_branch(throwaway_repo, "ai_rc/v1.1.0")
    record_push_lag(two_project_root, rc_tip=tip)
    record_push_lag(two_project_root, branch="ai_rc/v1.1.0", version="v1.2.0")

    watchdog(tmp_path, two_project_root)

    assert remote_refs(throwaway_repo, "heads") == {MAIN, "ai_rc/v1.1.0"}


@pytest.mark.rule("REL-11")
def test_an_rc_branch_that_gained_a_commit_after_the_release_is_kept(two_project_root, tmp_path, throwaway_repo):
    configure(two_project_root, throwaway_repo)
    released_tip = throwaway_repo.git("rev-parse", MAIN)
    late_commit = push_rc_branch(throwaway_repo)
    record_push_lag(two_project_root, rc_tip=released_tip)

    watchdog(tmp_path, two_project_root)

    assert throwaway_repo.remote_git("rev-parse", RC) == late_commit


@pytest.mark.rule("REL-11")
def test_a_refused_rc_branch_delete_is_retried_by_the_next_run(two_project_root, tmp_path, throwaway_repo):
    configure(two_project_root, throwaway_repo)
    record_push_lag(two_project_root, rc_tip=push_rc_branch(throwaway_repo))
    throwaway_repo.remote_git("config", "receive.denyDeletes", "true")

    watchdog(tmp_path, two_project_root)
    assert RC in remote_refs(throwaway_repo, "heads")
    throwaway_repo.remote_git("config", "receive.denyDeletes", "false")
    watchdog(tmp_path, two_project_root)

    assert remote_refs(throwaway_repo, "heads") == {MAIN}


@pytest.mark.rule("REL-11")
def test_the_rc_branch_stays_while_the_remote_refuses_main(two_project_root, tmp_path, throwaway_repo):
    configure(two_project_root, throwaway_repo)
    record_push_lag(two_project_root, rc_tip=push_rc_branch(throwaway_repo))
    throwaway_repo.commit("release.txt", "released\n")
    hook = throwaway_repo.remote / "hooks" / "update"
    hook.parent.mkdir(exist_ok=True)
    hook.write_text(f'#!/bin/bash\n[[ "$1" != refs/heads/{MAIN} ]]\n', encoding="utf-8")
    hook.chmod(0o755)

    watchdog(tmp_path, two_project_root)

    assert RC in remote_refs(throwaway_repo, "heads")


@pytest.mark.rule("REL-11")
def test_a_halted_project_is_skipped_and_the_others_are_still_pushed(two_project_root, tmp_path, throwaway_repo):
    configure(two_project_root, throwaway_repo)
    (two_project_root / "projects" / PROJECT / "HALT").touch()
    before = throwaway_repo.remote_git("rev-parse", MAIN)
    released = throwaway_repo.commit("release.txt", "released\n")

    watchdog(tmp_path, two_project_root)
    assert throwaway_repo.remote_git("rev-parse", MAIN) == before

    other = two_project_root / "projects" / "project-b" / "project.cfg"
    other.write_text((two_project_root / "projects" / PROJECT / "project.cfg").read_text(encoding="utf-8"))
    watchdog(tmp_path, two_project_root)
    assert throwaway_repo.remote_git("rev-parse", MAIN) == released


@pytest.mark.rule("REL-10", "REL-11")
@pytest.mark.parametrize("skipped", ["opted-out", "unresolved"])
def test_a_project_that_does_not_push_contacts_no_remote(
    two_project_root, tmp_path, throwaway_repo, recording_shims: RecordingShims, skipped
):
    configure(two_project_root, throwaway_repo, "push_to_remote = false")
    if skipped == "unresolved":
        (two_project_root / "projects" / PROJECT / "project.cfg").write_text("[project]\npush_to_remote = true\n")
    throwaway_repo.commit("release.txt", "released\n")
    git = recording_shims.add("git", passthrough=True)

    watchdog(tmp_path, two_project_root, recording_shims.bin_dir)

    assert [call for call in git.calls if NETWORK_VERBS & set(call)] == []
    assert (two_project_root / "projects" / PROJECT / "logs" / "cm-push-watchdog.log").stat().st_size > 0


@pytest.mark.rule("REL-11")
@pytest.mark.parametrize("failing", ["the-whole-remote", "only-ls-remote"])
def test_an_unreachable_remote_does_not_make_every_tag_count_as_unpushed(
    two_project_root, tmp_path, throwaway_repo, recording_shims: RecordingShims, failing
):
    configure(two_project_root, throwaway_repo)
    for tag in ("ai_v1.0.0", "ai_v1.1.0"):
        throwaway_repo.git("tag", tag)
        throwaway_repo.git("push", "-q", "origin", tag)
    if failing == "the-whole-remote":
        throwaway_repo.git("remote", "set-url", "origin", str(tmp_path / "gone.git"))
        git = recording_shims.add("git", passthrough=True)
    else:
        real_git = shlex.quote(real_command("git"))
        git = recording_shims.add(
            "git",
            body=f'[[ " $* " == *" ls-remote "* ]] && {{ echo "fatal: remote hung up" >&2; exit 128; }}\n'
            f'exec {real_git} "$@"',
        )

    watchdog(tmp_path, two_project_root, recording_shims.bin_dir)

    assert [call for call in git.calls if "fetch" in call], "the watchdog never asked the remote"
    assert [call for call in git.calls if "push" in call] == []
    assert len([call for call in git.calls if "ls-remote" in call]) == 1
    log = (two_project_root / "projects" / PROJECT / "logs" / "cm-push-watchdog.log").read_text(encoding="utf-8")
    assert log.count("could not list release tags on origin") == 1
    assert "Tags missing from" not in log
    assert "All local release tags are present" not in log


@pytest.mark.rule("REL-11")
def test_only_the_release_tag_the_remote_lacks_is_pushed_by_its_own_ref(
    two_project_root, tmp_path, throwaway_repo, recording_shims: RecordingShims
):
    configure(two_project_root, throwaway_repo)
    for tag in ("ai_v1.0.0", "ai_v1.1.0", "ai_v1.2.0"):
        throwaway_repo.git("tag", tag)
        if tag != "ai_v1.1.0":
            throwaway_repo.git("push", "-q", "origin", tag)
    git = recording_shims.add("git", passthrough=True)

    watchdog(tmp_path, two_project_root, recording_shims.bin_dir)

    assert [call[call.index("push") + 1 :] for call in git.calls if "push" in call] == [
        ["origin", "refs/tags/ai_v1.1.0"]
    ]
    assert remote_refs(throwaway_repo, "tags") == {"ai_v1.0.0", "ai_v1.1.0", "ai_v1.2.0"}


@pytest.mark.rule("COMMON-05")
@pytest.mark.parametrize(
    "words",
    [
        pytest.param('--project ""', id="empty"),
        pytest.param("--project", id="last-word"),
        pytest.param("--project --dry-run", id="before-a-flag"),
    ],
)
def test_a_project_flag_without_a_value_is_refused_before_any_git_command(
    two_project_root, tmp_path, throwaway_repo, recording_shims: RecordingShims, words
):
    configure(two_project_root, throwaway_repo)
    throwaway_repo.commit("release.txt", "released\n")
    git = recording_shims.add("git", passthrough=True)

    result = watchdog(tmp_path, two_project_root, recording_shims.bin_dir, words=words, returncode=1)

    assert "push-watchdog.sh: --project needs a value (see push-watchdog.sh --help)" in result.stderr
    assert git.calls == []
