"""Tests of team/scripts/cm/finalize-release.sh: when it publishes a finished release."""

from __future__ import annotations

import pathlib

import pytest

from tests.fixtures.recording_shims import RecordingShims
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.fixtures.throwaway_repo import ThrowawayRepo
from tests.unit.shell_harness import run_bash

PROJECT = "project-a"
MAIN = "ai_main"
TAG = "ai_v1.0.0"
NETWORK_VERBS = {"fetch", "ls-remote", "pull", "push"}


@pytest.mark.rule("REL-11", "REL-10")
@pytest.mark.parametrize(
    ("case", "pushes"),
    [
        pytest.param("push-setting-absent", True, id="project-that-pushes"),
        pytest.param("opted-out", False, id="opted-out"),
        pytest.param("no-dev-tree-path", False, id="unresolved-with-an-inherited-repository"),
    ],
)
def test_the_release_is_published_only_when_the_project_pushes(
    tmp_path,
    two_project_root: pathlib.Path,
    throwaway_repo: ThrowawayRepo,
    recording_shims: RecordingShims,
    case,
    pushes,
):
    config = {
        "push-setting-absent": f"dev_tree_path = {throwaway_repo.tree}\n",
        "opted-out": f"dev_tree_path = {throwaway_repo.tree}\npush_to_remote = false\n",
        "no-dev-tree-path": "push_to_remote = true\n",
    }[case]
    (two_project_root / "projects" / PROJECT / "project.cfg").write_text(
        f"[project]\nbranch_prefix = ai_\n{config}", encoding="utf-8"
    )
    before = throwaway_repo.remote_git("rev-parse", MAIN)
    released = throwaway_repo.commit("release-notes/v1.0.0.md", "# Release v1.0.0\n")
    throwaway_repo.git("tag", TAG)
    git = recording_shims.add("git", passthrough=True)
    gh = recording_shims.add("gh")
    env = build_scrubbed_env(
        home_dir=tmp_path,
        extra_path_dirs=[recording_shims.bin_dir],
        extra_env={
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(two_project_root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp"),
            "REPO_ROOT": str(throwaway_repo.tree),
            "PGAI_DEV_TREE_PATH": str(throwaway_repo.tree),
            "GIT_CONFIG_GLOBAL": "/dev/null",
            "GIT_CONFIG_NOSYSTEM": "1",
        },
    )

    result = run_bash(tmp_path, f"bash scripts/cm/finalize-release.sh --project {PROJECT} -y {TAG}", base_env=env)

    assert result.returncode == 0, result.stderr
    network_calls = [call for call in git.calls if NETWORK_VERBS & set(call)]
    assert (bool(network_calls), bool(gh.calls)) == (pushes, pushes)
    assert throwaway_repo.remote_git("rev-parse", MAIN) == (released if pushes else before)
    assert throwaway_repo.remote_git("tag", "--list") == (TAG if pushes else "")


@pytest.mark.rule("REL-34", "REL-11")
def test_the_github_release_waits_for_a_remote_that_refused_main_and_is_created_once_it_takes_it(
    tmp_path, two_project_root: pathlib.Path, throwaway_repo: ThrowawayRepo, recording_shims: RecordingShims
):
    (two_project_root / "projects" / PROJECT / "project.cfg").write_text(
        f"[project]\nbranch_prefix = ai_\ndev_tree_path = {throwaway_repo.tree}\n", encoding="utf-8"
    )
    throwaway_repo.commit("release-notes/v1.0.0.md", "# Release v1.0.0\n")
    throwaway_repo.git("tag", TAG)
    refuse_main = throwaway_repo.remote / "hooks" / "pre-receive"
    refuse_main.parent.mkdir(exist_ok=True)
    refuse_main.write_text(
        f'#!/bin/sh\nwhile read -r old new ref; do [ "$ref" != refs/heads/{MAIN} ] || exit 1; done\n',
        encoding="utf-8",
    )
    refuse_main.chmod(0o755)
    gh = recording_shims.add("gh")
    env = build_scrubbed_env(
        home_dir=tmp_path,
        extra_path_dirs=[recording_shims.bin_dir],
        extra_env={
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(two_project_root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp"),
        },
    )
    command = f"bash scripts/cm/finalize-release.sh --project {PROJECT} -y {TAG}"

    refused = run_bash(tmp_path, command, base_env=env)

    assert refused.returncode == 0, refused.stderr
    assert throwaway_repo.remote_git("tag", "--list") == TAG
    assert f"[Step 5] {MAIN} is not on origin yet; skipping GitHub release creation." in refused.stdout
    assert f"GitHub release: skipped ({MAIN} is not on origin yet)" in refused.stdout
    assert [call for call in gh.calls if "create" in call] == []

    refuse_main.unlink()
    taken = run_bash(tmp_path, command, base_env=env)

    assert taken.returncode == 0, taken.stderr
    assert "GitHub release: created" in taken.stdout
    assert len([call for call in gh.calls if "create" in call]) == 1


@pytest.mark.rule("REL-10")
def test_late_edits_of_the_release_notes_are_tagged_without_asking_the_remote_of_an_opted_out_project(
    tmp_path, two_project_root: pathlib.Path, throwaway_repo: ThrowawayRepo, recording_shims: RecordingShims
):
    (two_project_root / "projects" / PROJECT / "project.cfg").write_text(
        f"[project]\nbranch_prefix = ai_\ndev_tree_path = {throwaway_repo.tree}\npush_to_remote = false\n",
        encoding="utf-8",
    )
    throwaway_repo.commit("release-notes/v1.0.0.md", "# Release v1.0.0\n")
    throwaway_repo.git("tag", TAG)
    polished = "# Release v1.0.0\n\nPolished.\n"
    (throwaway_repo.tree / "release-notes/v1.0.0.md").write_text(polished, encoding="utf-8")
    remote = throwaway_repo.remote_git("for-each-ref")
    git = recording_shims.add("git", passthrough=True)
    env = build_scrubbed_env(
        home_dir=tmp_path,
        extra_path_dirs=[recording_shims.bin_dir],
        extra_env={
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(two_project_root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp"),
        },
    )

    result = run_bash(tmp_path, f"bash scripts/cm/finalize-release.sh --project {PROJECT} -y {TAG}", base_env=env)

    assert result.returncode == 0, result.stderr
    assert throwaway_repo.git("show", f"{TAG}:release-notes/v1.0.0.md") == polished.strip()
    assert [call for call in git.calls if NETWORK_VERBS & set(call)] == []
    assert throwaway_repo.remote_git("for-each-ref") == remote


@pytest.mark.rule("REL-26")
def test_the_printed_set_aside_command_saves_late_polish_in_a_patch_that_applies_whatever_the_diff_settings(
    tmp_path, two_project_root: pathlib.Path, throwaway_repo: ThrowawayRepo
):
    (two_project_root / "projects" / PROJECT / "project.cfg").write_text(
        f"[project]\nbranch_prefix = ai_\ndev_tree_path = {throwaway_repo.tree}\npush_to_remote = false\n",
        encoding="utf-8",
    )
    notes = throwaway_repo.tree / "release-notes/v1.0.0.md"
    throwaway_repo.commit("release-notes/v1.0.0.md", "# Release v1.0.0\n\n" + "".join(f"line {n}\n" for n in range(9)))
    throwaway_repo.git("tag", TAG)
    throwaway_repo.commit("later.txt", "a commit after the tag\n")
    polished = notes.read_text(encoding="utf-8").replace("line 4\n", "line 4, polished\n")
    notes.write_text(polished, encoding="utf-8")
    settings = tmp_path / "gitconfig"
    env = build_scrubbed_env(
        home_dir=tmp_path,
        extra_env={
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(two_project_root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp"),
            "GIT_CONFIG_GLOBAL": str(settings),
            "GIT_CONFIG_NOSYSTEM": "1",
        },
    )
    settings.write_text("", encoding="utf-8")
    refused = run_bash(tmp_path, f"bash scripts/cm/finalize-release.sh --project {PROJECT} -y {TAG}", base_env=env)
    assert refused.returncode == 1, refused.stderr
    remedy = next(line for line in refused.stderr.splitlines() if line.startswith("remedy:"))
    save_and_discard = remedy.removeprefix("remedy:").strip().rpartition(" && ")[0]
    patch = save_and_discard.split("> '")[1].split("'")[0]

    lost = {}
    for config in (
        "[color]\n\tui = always\n",
        "[diff]\n\texternal = echo\n",
        "[diff]\n\tnoprefix = true\n",
        "[diff]\n\tcontext = 0\n",
    ):
        notes.write_text(polished, encoding="utf-8")
        settings.write_text(config, encoding="utf-8")
        set_aside = run_bash(tmp_path, save_and_discard, base_env=env)
        settings.write_text("", encoding="utf-8")
        applied = run_bash(tmp_path, f"git -C {throwaway_repo.tree} apply {patch}", base_env=env)
        if set_aside.returncode or applied.returncode or notes.read_text(encoding="utf-8") != polished:
            lost[config] = set_aside.stderr + applied.stderr
    assert lost == {}
