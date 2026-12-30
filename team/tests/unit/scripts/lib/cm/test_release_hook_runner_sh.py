"""Tests of scripts/lib/cm/release_hook_runner.sh: how a release runs one lifecycle hook and what its failure means."""

from __future__ import annotations

import os
import pathlib
import re
import signal

import pytest

from tests.fixtures.deadline_wait import wait_until
from tests.fixtures.release_lane import ReleaseLane
from tests.fixtures.release_lane import lane as lane  # the fixture
from tests.fixtures.release_script import register_lane, run_release
from tests.fixtures.ship_policy_sandbox import VERSION, ShipPolicyLane, build_lane
from tests.unit.shell_harness import BashResult

pytestmark = pytest.mark.rule("REL-09")

#: Bash that blocks for as long as its process lives: nothing ever writes to the pipe it reads.
BLOCK = 'exec 8<>"$PIPE"; read -r _ <&8'


def _hook(lane: ReleaseLane, body: str, *, mode: int = 0o755) -> pathlib.Path:
    path = lane.base / "the-hook.sh"
    path.write_text(f"#!/bin/bash\n{body}\n", encoding="utf-8")
    path.chmod(mode)
    return path


def _run_hook(lane: ReleaseLane, phase: str, hook: pathlib.Path, flag: str = "", *, limit: int = 30) -> BashResult:
    """Run the hook of one phase as the release does, then print a line when the release goes on."""
    return lane.run(
        f"_run_release_hook cm-release-{phase} '{hook}' {flag}; echo release-goes-on",
        CM_HOOK_TIMEOUT_SECONDS=str(limit),
        PIPE=str(lane.base / "pipe"),
    )


def _goes_on(result: BashResult) -> bool:
    return result.returncode == 0 and result.stdout.splitlines()[-1:] == ["release-goes-on"]


def _alive(pid: int) -> bool:
    """True while *pid* runs; a zombie has ended."""
    try:
        stat = pathlib.Path(f"/proc/{pid}/stat").read_text(encoding="utf-8")
    except (FileNotFoundError, ProcessLookupError):
        return False
    return stat.rpartition(")")[2].split()[0] != "Z"


def test_a_failed_post_tag_hook_is_only_a_warning(lane):
    result = _run_hook(lane, "post-tag", _hook(lane, "exit 3"), "--no-block")
    assert _goes_on(result), result.stderr
    assert "cm-release-post-tag" in result.stderr
    assert not lane.inbox()
    assert not lane.halt_file.exists()


def test_a_missing_hook_is_skipped_with_one_line(lane):
    result = _run_hook(lane, "pre-tag", lane.base / "no-such-hook.sh", "--inbox")
    assert _goes_on(result), result.stderr
    line, _ = (result.stdout + result.stderr).splitlines()
    assert "cm-release-pre-tag" in line


def test_a_pre_tag_hook_that_is_not_executable_is_skipped_with_a_warning(lane):
    ran = lane.base / "ran"
    result = _run_hook(lane, "pre-tag", _hook(lane, f"touch '{ran}'", mode=0o644), "--inbox")
    assert _goes_on(result), result.stderr
    assert "cm-release-pre-tag" in result.stderr
    assert not ran.exists()


def test_a_hook_past_its_time_limit_fails_and_its_whole_process_group_ends(lane):
    os.mkfifo(lane.base / "pipe")
    pids = lane.base / "pids"
    hook = _hook(lane, f"( {BLOCK} ) &\necho $! $$ > '{pids}'\n{BLOCK}")
    result = _run_hook(lane, "pre-tag", hook, "--inbox", limit=1)
    assert result.returncode != 0
    assert "release-goes-on" not in result.stdout
    group = [int(pid) for pid in pids.read_text(encoding="utf-8").split()]
    assert len(group) == 2
    wait_until(lambda: not any(map(_alive, group)), what="the end of the hook's process group")


def test_a_process_the_hook_leaves_behind_holding_its_output_does_not_hold_the_release(lane):
    os.mkfifo(lane.base / "pipe")
    left = lane.base / "left"
    hook = _hook(lane, f"( {BLOCK} ) &\necho $! > '{left}'\nexit 0")
    try:
        # A run that waited for the process would reach the limit and fail.
        result = _run_hook(lane, "pre-tag", hook, "--inbox", limit=6)
        assert _goes_on(result), result.stderr
        assert _alive(int(left.read_text(encoding="utf-8")))
    finally:
        if left.exists():
            os.kill(int(left.read_text(encoding="utf-8")), signal.SIGKILL)


@pytest.fixture
def lane_with_a_failing_pre_squash_hook(tmp_path: pathlib.Path) -> ShipPolicyLane:
    """A project whose release is ready to ship but for its pre-squash hook, which exits 43."""
    built = build_lane(tmp_path, "pass", "matrix")
    register_lane(built)
    hook = built.project_root / "hooks" / "cm-release-pre-squash.sh"
    hook.parent.mkdir()
    hook.write_text("#!/bin/bash\nexit 43\n", encoding="utf-8")
    hook.chmod(0o755)
    return built


def test_a_failed_pre_squash_hook_halts_the_release_before_main_moves(tmp_path, lane_with_a_failing_pre_squash_hook):
    failing = lane_with_a_failing_pre_squash_hook
    heads = failing.repo / ".git" / "refs" / "heads"
    before = (heads / "main").read_bytes()
    result = run_release(tmp_path, failing)
    assert result.returncode == 1, result.stderr
    assert failing.halt_file.exists()
    assert (heads / "main").read_bytes() == before
    assert (heads / "rc" / VERSION).exists()
    assert not (failing.repo / ".git" / "refs" / "tags" / VERSION).exists()


@pytest.mark.parametrize("code", [43, 5])
def test_the_halt_of_a_failed_hook_names_the_exit_code_of_the_hook(
    tmp_path, lane_with_a_failing_pre_squash_hook, code
):
    hook = lane_with_a_failing_pre_squash_hook.project_root / "hooks" / "cm-release-pre-squash.sh"
    hook.write_text(f"#!/bin/bash\nexit {code}\n", encoding="utf-8")
    result = run_release(tmp_path, lane_with_a_failing_pre_squash_hook)
    assert result.returncode == 1, result.stderr
    halt = lane_with_a_failing_pre_squash_hook.halt_file.read_text(encoding="utf-8")
    assert re.search(rf"(?<![-\w/:]){code}(?![-\w/:])", halt), halt


@pytest.mark.parametrize(
    ("body", "flag", "status"),
    [
        pytest.param("exit 43", "--exit-code", 43, id="exit-code-mode"),
        pytest.param("sleep 30", "--exit-code", 124, id="exit-code-mode-past-the-limit"),
        pytest.param("exit 43", "--inbox", 1, id="inbox-mode"),
        pytest.param("exit 43", "", 1, id="no-mode"),
    ],
)
def test_a_failed_blocking_hook_exits_with_its_own_code_only_for_a_caller_that_asks(lane, body, flag, status):
    result = _run_hook(lane, "pre-squash", _hook(lane, body), flag, limit=1)
    assert result.returncode == status, result.stderr
    assert f"rc={124 if status == 124 else 43}" in result.stderr


@pytest.mark.rule("REL-09", "REL-28")
def test_a_branch_a_hook_moved_is_checked_out_again_when_only_the_post_checkout_hook_fails(lane):
    lane.repo.post_checkout_hook(lane.base / "checkout-hook.log", 1)
    moving = _hook(lane, 'git -C "$REPO_ROOT" checkout -q ai_rc/v1.1.0 || true')

    result = _run_hook(lane, "pre-tag", moving)

    assert _goes_on(result), result.stderr
    assert "left ai_rc/v1.1.0 checked out" in result.stderr
    assert "could not be checked out again" not in result.stderr
    assert any("post-checkout" in line and "exited 1" in line for line in result.stderr.splitlines())
    assert lane.repo.git("symbolic-ref", "--short", "HEAD") == "ai_main"



@pytest.mark.rule("REL-09")
@pytest.mark.parametrize("kept", ["in-repo", "kanban-side"])
def test_a_failed_hook_names_the_file_to_fix_on_its_cause_line_in_its_remedy_and_in_its_inbox_entry(lane, kept):
    rc_branch, in_repo = "ai_rc/v1.1.0", ".pgai/hooks/cm-release-pre-tag.sh"
    if kept == "in-repo":
        lane.repo.git("checkout", "-q", rc_branch)
        hook = lane.repo.tree / in_repo
        hook.parent.mkdir(parents=True)
        hook.write_text("#!/bin/bash\nexit 3\n", encoding="utf-8")
        hook.chmod(0o755)
        lane.repo.git("add", "--", in_repo)
        lane.repo.git("commit", "-q", "-m", "add the hook")
        lane.repo.git("checkout", "-q", "ai_main")
        with (lane.project / "project.cfg").open("a", encoding="utf-8") as cfg:
            cfg.write("\n[hooks]\nallow_in_repo_hooks = true\n")
        names = [in_repo, rc_branch, str(lane.repo.tree), "commit"]
    else:
        hook = lane.project / "hooks" / "cm-release-pre-tag.sh"
        hook.parent.mkdir(parents=True, exist_ok=True)
        hook.write_text("#!/bin/bash\nexit 3\n", encoding="utf-8")
        hook.chmod(0o755)
        names = [str(hook)]

    result = lane.run(
        'cm_resolve_and_enforce_hook demo pre-tag "$PROJECT_HOOKS_DIR" "$REPO_ROOT" "$RC_BRANCH"\n'
        '_run_release_hook cm-release-pre-tag "$CM_RESOLVED_HOOK_PATH" --inbox'
    )

    assert result.returncode == 1, result.stderr
    lines = result.stderr.splitlines()
    cause = lines[next(at for at, line in enumerate(lines) if line.endswith("Cause(s):")) + 1]
    (remedy,) = [line.removeprefix("remedy:").strip() for line in lines if line.startswith("remedy:")]
    (entry,) = lane.inbox()
    for text in (cause, remedy, entry.how_to_answer):
        assert all(name in text for name in names), text
        assert str(lane.base / "temp") not in text and "cm-release-hook" not in text, text
    assert (rc_branch in remedy) == (kept == "in-repo")
