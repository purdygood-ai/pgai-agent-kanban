"""Tests of team/scripts/lib/cm_release_hooks.sh: which copy of a release or deep-verify hook is used."""

from __future__ import annotations

import pathlib
import re

import pytest

from tests.fixtures.release_lane import ReleaseLane
from tests.fixtures.release_lane import lane as lane  # the fixture
from tests.unit.shell_harness import BashResult, run_bash

RC_BRANCH = "ai_rc/v1.1.0"

ALLOWED = "allow_in_repo_hooks = true"
IN_REPO = ".pgai/hooks/cm-release-pre-tag.sh"


def _hook_file(phase: str) -> str:
    return "deep-verify.sh" if phase == "deep-verify" else f"cm-release-{phase}.sh"


def _configure(lane: ReleaseLane, *lines: str) -> None:
    with (lane.project / "project.cfg").open("a", encoding="utf-8") as cfg:
        cfg.write("\n[hooks]\n" + "".join(f"{line}\n" for line in lines))


def _write_hook(path: pathlib.Path, says: str) -> pathlib.Path:
    """An executable hook that prints ``ran <says>``."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"#!/bin/bash\necho ran {says}\n", encoding="utf-8")
    path.chmod(0o755)
    return path


def _commit_on_the_rc(lane: ReleaseLane, name: str, *, says: str = "", mode: int = 0o755, link_to: str = "") -> None:
    """Commit the hook, or a symlink to *link_to*, on the RC branch, and leave main checked out."""
    lane.repo.git("checkout", "-q", RC_BRANCH)
    path = lane.repo.tree / name
    if link_to:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.symlink_to(link_to)
    else:
        _write_hook(path, says).chmod(mode)
    lane.repo.git("add", "--", name)
    lane.repo.git("commit", "-q", "-m", f"add {name}")
    lane.repo.git("checkout", "-q", "ai_main")


def _resolve_and_run(lane: ReleaseLane, phase: str = "pre-tag") -> BashResult:
    """Resolve the hook of *phase* as a release does, and run what was resolved."""
    return lane.run(
        f'cm_resolve_and_enforce_hook demo {phase} "$PROJECT_HOOKS_DIR" "$REPO_ROOT" "$RC_BRANCH"\n'
        '[[ -z "$CM_RESOLVED_HOOK_PATH" ]] || "$CM_RESOLVED_HOOK_PATH"'
    )


def _said(result: BashResult) -> tuple[list[str], list[str], list[str]]:
    """The resolution lines, the "also found, not used" lines, and what the hooks that ran printed."""
    lines = result.stdout.splitlines()
    hidden = [line for line in lines if "also found, not used" in line]
    return (
        [line for line in lines if " hook: " in line and line not in hidden],
        hidden,
        [line.removeprefix("ran ") for line in lines if line.startswith("ran ")],
    )


@pytest.mark.rule("REL-09", "REL-20")
@pytest.mark.parametrize(
    ("phase", "places"),
    [
        pytest.param("pre-squash", ("cfg", "kanban-side", "in-repo"), id="release-hook-in-all-three"),
        pytest.param("pre-tag", ("kanban-side", "in-repo"), id="release-hook-in-the-lower-two"),
        pytest.param("post-tag", ("in-repo",), id="release-hook-in-the-repository-only"),
        pytest.param("deep-verify", ("cfg", "kanban-side", "in-repo"), id="deep-verify-hook-in-all-three"),
        pytest.param("deep-verify", ("in-repo",), id="deep-verify-hook-in-the-repository-only"),
    ],
)
def test_the_highest_place_that_holds_a_hook_wins_and_each_hidden_copy_is_named(lane, phase, places):
    key = "deep_verify_hook" if phase == "deep-verify" else f"cm_release_{phase.replace('-', '_')}_hook"
    if "cfg" in places:
        _commit_on_the_rc(lane, "ops/hook.sh", says="cfg")
    if "kanban-side" in places:
        _write_hook(lane.project / "hooks" / _hook_file(phase), "kanban-side")
    _commit_on_the_rc(lane, f".pgai/hooks/{_hook_file(phase)}", says="in-repo")
    _configure(lane, ALLOWED, *([f"{key} = ops/hook.sh"] if "cfg" in places else []))

    result = _resolve_and_run(lane, phase)

    assert result.returncode == 0, result.stderr
    (used,), hidden, ran = _said(result)
    assert ran == [places[0]]
    assert used.startswith(f"{phase} hook: ") and f"(source: {places[0]}" in used
    assert len(hidden) == len(places) - 1
    for line, place in zip(hidden, places[1:], strict=True):
        assert _hook_file(phase) in line and f"(source: {place})" in line


@pytest.mark.rule("REL-20")
def test_a_hook_set_by_absolute_path_is_used_as_it_is_on_disk(lane):
    script = _write_hook(lane.base / "shared" / "tag-check.sh", "absolute")
    kanban_side = _write_hook(lane.project / "hooks" / "cm-release-pre-tag.sh", "kanban-side")
    _configure(lane, f"cm_release_pre_tag_hook = {script}")

    result = _resolve_and_run(lane)

    assert result.returncode == 0, result.stderr
    assert _said(result) == (
        [f"pre-tag hook: {script} (source: cfg)"],
        [f"pre-tag hook: also found, not used: {kanban_side} (source: kanban-side)"],
        ["absolute"],
    )


@pytest.mark.rule("REL-20")
@pytest.mark.parametrize("above", [None, "kanban-side"], ids=["the-only-hook", "below-a-kanban-side-hook"])
def test_an_in_repo_hook_that_is_not_allowed_is_reported_as_found_and_never_run(lane, above):
    _commit_on_the_rc(lane, IN_REPO, says="in-repo")
    if above:
        _write_hook(lane.project / "hooks" / "cm-release-pre-tag.sh", above)

    result = _resolve_and_run(lane)

    assert result.returncode == 0, result.stderr
    (line,), hidden, ran = _said(result)
    assert IN_REPO in line and "allow_in_repo_hooks" in line
    assert hidden == []
    assert ran == ([above] if above else [])


@pytest.mark.rule("REL-20")
def test_a_required_phase_whose_only_hook_is_a_disallowed_in_repo_one_halts(lane):
    _commit_on_the_rc(lane, IN_REPO, says="in-repo")
    _configure(lane, "cm_release_pre_tag_hook_required = true")

    result = _resolve_and_run(lane)

    assert result.returncode == 1, result.stderr
    assert lane.halt_file.exists()
    assert _said(result)[2] == []


@pytest.mark.rule("REL-20")
def test_the_line_of_an_allowed_in_repo_hook_names_its_path_and_blob_id(lane):
    _commit_on_the_rc(lane, IN_REPO, says="in-repo")
    _configure(lane, ALLOWED)

    result = _resolve_and_run(lane)

    (line,), _, _ = _said(result)
    assert IN_REPO in line
    assert lane.repo.git("rev-parse", f"{RC_BRANCH}:{IN_REPO}") in line


@pytest.mark.rule("REL-20")
def test_a_hook_committed_as_a_symlink_runs_its_committed_executable_target(lane):
    _commit_on_the_rc(lane, "ops/tag-check.sh", says="the-target")
    _commit_on_the_rc(lane, IN_REPO, link_to="../../ops/tag-check.sh")
    _configure(lane, ALLOWED)

    result = _resolve_and_run(lane)

    assert result.returncode == 0, result.stderr
    assert _said(result)[2] == ["the-target"]


@pytest.mark.rule("REL-09", "REL-20")
@pytest.mark.parametrize("broken", ["not-executable", "link-to-a-missing-file", "link-out-of-the-repository"])
def test_an_in_repo_hook_that_cannot_run_is_refused_by_name(lane, broken):
    if broken == "not-executable":
        _commit_on_the_rc(lane, IN_REPO, says="in-repo", mode=0o644)
    elif broken == "link-to-a-missing-file":
        _commit_on_the_rc(lane, IN_REPO, link_to="../../ops/absent.sh")
    else:
        _commit_on_the_rc(lane, IN_REPO, link_to=str(_write_hook(lane.base / "outside.sh", "outside")))
    _configure(lane, ALLOWED)

    result = _resolve_and_run(lane)

    assert result.returncode != 0
    assert IN_REPO in result.stderr
    assert _said(result)[2] == []


@pytest.mark.rule("REL-09", "CLEAN-07")
def test_the_copy_of_an_in_repo_hook_is_removed_when_the_hook_fails(lane):
    _commit_on_the_rc(lane, IN_REPO, says='"$0"; exit 3')  # prints the path it runs from, then fails
    _configure(lane, ALLOWED)

    result = lane.run(
        'cm_resolve_and_enforce_hook demo pre-tag "$PROJECT_HOOKS_DIR" "$REPO_ROOT" "$RC_BRANCH"\n'
        '_run_release_hook cm-release-pre-tag "$CM_RESOLVED_HOOK_PATH" --inbox'
    )

    assert result.returncode == 1, result.stderr
    (ran_from,) = [line.partition("] ran ")[2] for line in result.stdout.splitlines() if "] ran " in line]
    assert pathlib.Path(ran_from).is_relative_to(lane.base / "temp")
    assert not pathlib.Path(ran_from).exists()


def _fix_text(lane: ReleaseLane, branch: str = "") -> tuple[str, str, str]:
    """Resolve the pre-tag hook as a release does; return its path and the words a failure of it uses."""
    result = lane.run(
        'cm_resolve_and_enforce_hook demo pre-tag "$PROJECT_HOOKS_DIR" "$REPO_ROOT" "$RC_BRANCH" >/dev/null\n'
        f'cm_hook_fix_text "$CM_RESOLVED_HOOK_PATH" {branch}\n'
        'printf "%s\\n" "$CM_RESOLVED_HOOK_PATH" "$CM_HOOK_FIX_WHERE" "$CM_HOOK_FIX_STEPS"'
    )
    assert result.returncode == 0, result.stderr
    path, where, steps = result.stdout.splitlines()
    return path, where, steps


@pytest.mark.rule("REL-09", "REL-20")
@pytest.mark.parametrize(
    ("kept_at", "cfg"),
    [
        pytest.param(IN_REPO, ALLOWED, id="in-repo-hook"),
        pytest.param("ops/tag-check.sh", "cm_release_pre_tag_hook = ops/tag-check.sh", id="relative-cfg-path"),
    ],
)
def test_a_failure_of_a_hook_read_from_the_rc_branch_names_its_repository_path_and_the_commit_there(
    lane, kept_at, cfg
):
    _commit_on_the_rc(lane, kept_at, says="broken")
    _configure(lane, cfg)

    copy, where, steps = _fix_text(lane)

    for words in (where, steps):
        assert kept_at in words and RC_BRANCH in words and str(lane.repo.tree) in words
        assert copy not in words and "cm-release-hook" not in words
    assert "<" not in steps and ">" not in steps

    # The printed checkout and commit, run as printed around a fix, land it where the next release reads it.
    checkout = re.search(r"git -C \S+ checkout \S+", steps).group(0)
    commit = re.search(r"git -C \S+ commit -m '[^']*' -- \S+", steps).group(0)
    assert run_bash(lane.base, checkout).returncode == 0
    _write_hook(lane.repo.tree / kept_at, "fixed")
    assert run_bash(lane.base, commit).returncode == 0
    lane.repo.git("checkout", "-q", "ai_main")
    assert _said(_resolve_and_run(lane))[2] == ["fixed"]


@pytest.mark.rule("REL-09", "REL-20")
@pytest.mark.parametrize("place", ["kanban-side", "absolute-path"])
def test_a_failure_of_a_hook_at_a_path_of_its_own_names_that_path_and_no_branch(lane, place):
    if place == "kanban-side":
        hook = _write_hook(lane.project / "hooks" / "cm-release-pre-tag.sh", place)
    else:
        hook = _write_hook(lane.base / "shared" / "tag-check.sh", place)
        _configure(lane, f"cm_release_pre_tag_hook = {hook}")

    path, where, steps = _fix_text(lane, RC_BRANCH)

    assert path == where == str(hook)
    assert str(hook) in steps and RC_BRANCH not in steps


@pytest.mark.rule("REL-09")
def test_a_hook_in_the_working_copy_given_a_branch_names_the_commit_on_that_branch(lane):
    lane.repo.git("checkout", "-q", RC_BRANCH)
    _write_hook(lane.repo.tree / "ops" / "tag-check.sh", "broken")
    _configure(lane, "cm_release_pre_tag_hook = ./ops/tag-check.sh")
    resolved = lane.run(
        'cm_resolve_and_enforce_hook demo pre-tag "$PROJECT_HOOKS_DIR" "$REPO_ROOT" >/dev/null\n'
        'cm_hook_fix_text "$CM_RESOLVED_HOOK_PATH"; echo "$CM_HOOK_FIX_STEPS"\n'
        f'cm_hook_fix_text "$CM_RESOLVED_HOOK_PATH" {RC_BRANCH}; echo "$CM_HOOK_FIX_STEPS"'
    )

    assert resolved.returncode == 0, resolved.stderr
    without_branch, with_branch = resolved.stdout.splitlines()
    assert RC_BRANCH not in without_branch and f"{lane.repo.tree}/./ops/tag-check.sh" in without_branch
    assert "-- ops/tag-check.sh" in with_branch and f"checkout {RC_BRANCH}" in with_branch


@pytest.mark.rule("REL-20")
@pytest.mark.parametrize("target", ["not-executable", "a-link-back"])
def test_a_link_that_reaches_no_executable_committed_file_is_refused(lane, target):
    if target == "not-executable":
        _commit_on_the_rc(lane, "ops/tag-check.sh", says="the-target", mode=0o644)
    else:
        _commit_on_the_rc(lane, "ops/tag-check.sh", link_to=f"../{IN_REPO}")
    _commit_on_the_rc(lane, IN_REPO, link_to="../../ops/tag-check.sh")
    _configure(lane, ALLOWED)

    result = _resolve_and_run(lane)

    assert result.returncode != 0
    assert IN_REPO in result.stderr
    assert _said(result)[2] == []


@pytest.mark.rule("REL-20")
def test_a_committed_hook_the_cfg_names_is_refused_when_it_is_not_executable(lane):
    _commit_on_the_rc(lane, "ops/tag-check.sh", says="cfg", mode=0o644)
    _write_hook(lane.project / "hooks" / "cm-release-pre-tag.sh", "kanban-side")
    _configure(lane, "cm_release_pre_tag_hook = ops/tag-check.sh")

    result = _resolve_and_run(lane)

    assert result.returncode != 0
    assert "ops/tag-check.sh" in result.stderr
    assert _said(result)[2] == []


def _resolve_in_the_working_copy(lane: ReleaseLane) -> BashResult:
    """Resolve the deep-verify hook as deep-verify.sh does, with no branch named, and run what was resolved."""
    return lane.run(
        'cm_resolve_and_enforce_hook demo deep-verify "$PROJECT_HOOKS_DIR" "$REPO_ROOT"\n'
        '[[ -z "$CM_RESOLVED_HOOK_PATH" ]] || bash "$CM_RESOLVED_HOOK_PATH"'
    )


@pytest.mark.rule("REL-20")
def test_a_working_copy_hook_that_is_not_allowed_is_reported_as_found_and_never_run(lane):
    hook = _write_hook(lane.repo.tree / ".pgai/hooks/deep-verify.sh", "in-repo")

    result = _resolve_in_the_working_copy(lane)

    assert result.returncode == 0, result.stderr
    (line,), hidden, ran = _said(result)
    assert str(hook) in line and "allow_in_repo_hooks" in line
    assert (hidden, ran) == ([], [])


@pytest.mark.rule("REL-20")
def test_a_working_copy_hook_that_is_not_executable_is_refused_by_name(lane):
    hook = _write_hook(lane.repo.tree / ".pgai/hooks/deep-verify.sh", "in-repo")
    hook.chmod(0o644)
    _configure(lane, ALLOWED)

    result = _resolve_in_the_working_copy(lane)

    assert result.returncode != 0
    assert str(hook) in result.stderr
    assert _said(result)[2] == []


REFUSED_SPELLINGS = ["True", "yes", "on"]
NOT_A_BOOLEAN = "project_paths.hook_flag.not_a_boolean"


def _contracts(result: BashResult) -> dict[str, tuple[str, str]]:
    """Each dual-channel error on stderr: its message and remedy, by its error key."""
    lines = result.stderr.splitlines()
    return {
        line.removeprefix("error:").strip(): (
            lines[at + 1].removeprefix("message:").strip(),
            lines[at + 2].removeprefix("remedy:").strip(),
        )
        for at, line in enumerate(lines)
        if line.startswith("error:") and at + 2 < len(lines)
    }


def _assert_refused_and_cleared_by_its_remedy(lane: ReleaseLane, result: BashResult, key: str, value: str, again):
    """The refusal names *key*, *value* and the project.cfg; its remedy, run as printed, leaves nothing to refuse."""
    message, remedy = _contracts(result)[NOT_A_BOOLEAN]
    assert key in message and f"'{value}'" in message and str(lane.project / "project.cfg") in message
    assert "<" not in remedy and ">" not in remedy
    assert run_bash(lane.base, remedy).returncode == 0
    assert NOT_A_BOOLEAN not in _contracts(again())


@pytest.mark.rule("REL-20")
@pytest.mark.parametrize("value", REFUSED_SPELLINGS)
@pytest.mark.parametrize("phase", ["pre-squash", "pre-tag", "post-tag"])
def test_a_required_key_that_is_not_true_or_false_is_refused_and_its_phase_halts_with_no_hook(lane, phase, value):
    key = f"cm_release_{phase.replace('-', '_')}_hook_required"
    _configure(lane, f"{key} = {value}")

    result = _resolve_and_run(lane, phase)

    assert result.returncode == 1, result.stderr
    assert lane.halt_file.exists()
    halt_message, _ = _contracts(result)[f"cm-release.hook-required-missing.{phase}"]
    assert f"{key}={value} " in halt_message and f"{key}=true" not in halt_message
    lane.halt_file.unlink()
    _assert_refused_and_cleared_by_its_remedy(lane, result, key, value, lambda: _resolve_and_run(lane, phase))


@pytest.mark.rule("REL-20")
@pytest.mark.parametrize("value", REFUSED_SPELLINGS)
def test_an_allow_in_repo_hooks_that_is_not_true_or_false_is_refused_and_the_in_repo_hook_is_not_run(lane, value):
    _commit_on_the_rc(lane, IN_REPO, says="in-repo")
    _configure(lane, f"allow_in_repo_hooks = {value}")

    result = _resolve_and_run(lane)

    assert result.returncode == 0, result.stderr
    (line,), hidden, ran = _said(result)
    assert IN_REPO in line and "found and not allowed" in line
    assert (hidden, ran) == ([], [])
    _assert_refused_and_cleared_by_its_remedy(lane, result, "allow_in_repo_hooks", value, lambda: _resolve_and_run(lane))


@pytest.mark.rule("REL-20")
def test_a_deep_verify_run_reads_allow_in_repo_hooks_the_same_way_and_never_halts(lane):
    _write_hook(lane.repo.tree / ".pgai/hooks/deep-verify.sh", "in-repo")
    _configure(lane, "allow_in_repo_hooks = yes")

    result = _resolve_in_the_working_copy(lane)

    assert result.returncode == 0, result.stderr
    assert _said(result)[2] == []
    assert list(_contracts(result)) == [NOT_A_BOOLEAN]
    assert not lane.halt_file.exists()


@pytest.mark.rule("REL-20")
@pytest.mark.parametrize("value", ["true", "false", "", None], ids=["true", "false", "blank", "absent"])
def test_true_false_blank_or_absent_hook_booleans_refuse_nothing(lane, value):
    _write_hook(lane.project / "hooks" / "cm-release-pre-tag.sh", "kanban-side")
    _commit_on_the_rc(lane, IN_REPO, says="in-repo")
    if value is not None:
        _configure(lane, f"allow_in_repo_hooks = {value}", f"cm_release_pre_tag_hook_required = {value}")

    result = _resolve_and_run(lane)

    assert result.returncode == 0, result.stderr
    assert _contracts(result) == {}
    assert _said(result)[2] == ["kanban-side"]
