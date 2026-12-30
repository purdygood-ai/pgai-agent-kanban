"""Tests of team/scripts/lib/cm/release_preflight.sh: the HALT CM writes, and the release lock it holds."""

from __future__ import annotations

import pathlib
import re
import shlex
import subprocess

import pytest

from tests.fixtures.nondefault_git_config import (
    DECOY_REMOTE,
    ORIGIN_ONLY_TAG,
    REMOTE_NAME,
    UPSTREAM_ONLY_TAG,
    build_nondefault_git_config_root,
)
from tests.fixtures.real_command import real_command
from tests.fixtures.release_lane import Squashed
from tests.fixtures.release_script import register_lane
from tests.fixtures.repo_wake_lock import hold_lock
from tests.fixtures.ship_policy_sandbox import PROJECT as LANE_PROJECT
from tests.fixtures.ship_policy_sandbox import RC_BRANCH as LANE_RC_BRANCH
from tests.fixtures.ship_policy_sandbox import VERSION as LANE_VERSION
from tests.fixtures.ship_policy_sandbox import ShipPolicyLane, build_lane
from tests.fixtures.release_lane import lane as lane  # a fixture "squashed" builds on
from tests.fixtures.release_lane import squashed as squashed  # the fixture
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.fixtures.two_project import add_registered_project
from tests.unit.shell_harness import BashResult, run_bash

RC_BRANCH = "ai_rc/v1.1.0"

FIRST = ("cm-release.trigger-5.squash-conflict", "the squash into main conflicted", "resolve the first conflict")
SECOND = ("cm-release.trigger-4.pre-squash-hook-failed", "the hook failed", "fix the hook")


@pytest.fixture
def project(two_project_root: pathlib.Path, throwaway_repo) -> pathlib.Path:
    """A registered, local-only project with one open RC on a branch of its dev tree."""
    path = add_registered_project(two_project_root, "demo")
    cfg = path / "project.cfg"
    text = cfg.read_text(encoding="utf-8")
    cfg.write_text(
        text.replace(
            "dev_tree_path = /dev/null",
            f"dev_tree_path = {throwaway_repo.tree}\nbranch_prefix = ai_\npush_to_remote = false",
        ),
        encoding="utf-8",
    )
    state = path / "release-state.md"
    state.write_text(state.read_text(encoding="utf-8").replace("none", "v1.1.0", 1), encoding="utf-8")
    throwaway_repo.git("branch", "ai_rc/v1.1.0")
    return path


def _halt_after_preflight(tmp_path: pathlib.Path, project: pathlib.Path, stop: tuple[str, str, str]) -> BashResult:
    """Run the release's own preflight for the project, then stop it as a CM trigger does."""
    root = str(project.parents[1])
    env = build_scrubbed_env(
        home_dir=tmp_path,
        extra_env={
            "PGAI_AGENT_KANBAN_ROOT_PATH": root,
            "KANBAN_ROOT": root,
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp"),
            "PROJECT_ARG": project.name,
        },
    )
    libs = (
        "error_contract pp_run_ops config_loader project_paths dev_tree projects cm_release_hooks cm/release_preflight"
    )
    script = (
        f"for lib in {libs}; do source scripts/lib/$lib.sh; done; source scripts/lib/cm/release_ship_posture.sh; "
        'set -euo pipefail; git_step() { shift; "$@"; }; cm_release_preflight; cm_halt "$KEY" "$MESSAGE" "$REMEDY"'
    )
    key, message, remedy = stop
    return run_bash(tmp_path, script, base_env=env, extra_env={"KEY": key, "MESSAGE": message, "REMEDY": remedy})


@pytest.mark.rule("HALT-05", "SHIP-11")
def test_a_cm_halt_stops_its_own_project_only_and_names_writer_reason_and_remedy(tmp_path, project):
    root = project.parents[1]

    result = _halt_after_preflight(tmp_path, project, FIRST)

    assert result.returncode == 1, result.stderr
    assert [path.relative_to(root).as_posix() for path in root.rglob("HALT")] == ["projects/demo/HALT"]
    header = (project / "HALT").read_text(encoding="utf-8").splitlines()
    assert "# halt-writer: cm-release" in header
    assert f"# halt-reason: {FIRST[0]}" in header
    assert any(line.startswith("# remedy:") and FIRST[2] in line for line in header)


@pytest.mark.rule("HALT-04", "SHIP-11")
def test_a_second_cm_halt_keeps_the_first_one(tmp_path, project):
    _halt_after_preflight(tmp_path, project, FIRST)
    first = (project / "HALT").read_bytes()

    result = _halt_after_preflight(tmp_path, project, SECOND)

    assert result.returncode == 1, result.stderr
    assert FIRST[0].encode() in first
    assert (project / "HALT").read_bytes() == first


@pytest.mark.rule("HALT-04")
def test_a_cm_halt_leaves_the_empty_halt_an_operator_touched_as_it_is(tmp_path, project):
    (project / "HALT").touch()

    result = _halt_after_preflight(tmp_path, project, FIRST)

    assert result.returncode == 1, result.stderr
    assert FIRST[0] in result.stderr
    assert (project / "HALT").read_bytes() == b""


def _labels(text: str) -> dict[str, str]:
    """The "label: value" lines of a HALT file or a HALT Event, with or without the comment mark."""
    return dict(re.findall(r"^(?:# )?([\w-]+): +(.+)$", text, re.MULTILINE))


ISO_UTC = r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ"


@pytest.mark.rule("SHIP-11")
def test_the_halt_file_is_a_comment_header_with_time_trigger_and_error_block(tmp_path, project):
    _halt_after_preflight(tmp_path, project, FIRST)

    text = (project / "HALT").read_text(encoding="utf-8")
    assert all(line.startswith("# ") for line in text.splitlines())
    assert re.fullmatch(f"# HALT created by CM at {ISO_UTC}", text.splitlines()[0])
    key, message, remedy = FIRST
    assert _labels(text).items() >= {"halt-trigger": "5", "error": key, "message": message, "remedy": remedy}.items()


@pytest.mark.rule("SHIP-11")
def test_every_cm_halt_appends_its_event_and_leaves_the_rc_branch_and_fields(tmp_path, project, throwaway_repo):
    state = project / "release-state.md"
    before = state.read_text(encoding="utf-8")
    refs = throwaway_repo.git("for-each-ref")

    for stop in (FIRST, SECOND):
        assert _halt_after_preflight(tmp_path, project, stop).returncode == 1

    after = state.read_text(encoding="utf-8")
    assert after.startswith(before)
    events = [_labels(event) for event in after[len(before) :].split("## HALT Event\n")[1:]]
    assert [(event["error"], event["message"], event["remedy"]) for event in events] == [FIRST, SECOND]
    assert all(re.fullmatch(ISO_UTC, event["Timestamp"]) for event in events)
    assert throwaway_repo.git("for-each-ref") == refs


@pytest.mark.rule("SHIP-11")
def test_a_halt_between_the_squash_and_the_tag_puts_main_back(squashed: Squashed):
    release = squashed.lane
    rc_head = release.repo.git("rev-parse", RC_BRANCH)
    state = (release.project / "release-state.md").read_text(encoding="utf-8")
    assert squashed.main() == squashed.release != squashed.before
    key, message, remedy = SECOND

    result = release.run(
        'cm_halt "$KEY" "$MESSAGE" "$REMEDY"', MAIN_SHA=squashed.before, KEY=key, MESSAGE=message, REMEDY=remedy
    )

    assert result.returncode == 1, result.stderr
    assert release.halt_file.exists()
    assert squashed.main() == squashed.before
    assert release.repo.git("rev-parse", RC_BRANCH) == rc_head
    assert (release.project / "release-state.md").read_text(encoding="utf-8").startswith(state)


@pytest.mark.rule("GIT-06")
def test_the_preflight_fetches_from_and_pushes_to_the_configured_remote(tmp_path):
    fx = build_nondefault_git_config_root(tmp_path)
    cfg = fx.project_root / "project.cfg"
    cfg.write_text(
        cfg.read_text(encoding="utf-8").replace("push_to_remote = false", "push_to_remote = true"), encoding="utf-8"
    )
    (rc_branch,) = fx.git("for-each-ref", "--format=%(refname)", "refs/heads/zz_rc/").splitlines()
    remotes = {name: pathlib.Path(fx.git("remote", "get-url", name)) for name in (REMOTE_NAME, DECOY_REMOTE)}
    for bare in remotes.values():
        fx.git("update-ref", "-d", rc_branch, repo=bare)

    # The stop after the preflight changes no remote; the preflight ran to its end when its HALT is there.
    _halt_after_preflight(tmp_path, fx.project_root, FIRST)

    assert (fx.project_root / "HALT").exists()
    tags = fx.git("tag").splitlines()
    assert UPSTREAM_ONLY_TAG in tags
    assert ORIGIN_ONLY_TAG not in tags
    pushed = {name: fx.git("for-each-ref", "--format=%(objectname)", rc_branch, repo=remotes[name]) for name in remotes}
    assert pushed == {REMOTE_NAME: fx.git("rev-parse", rc_branch), DECOY_REMOTE: ""}


@pytest.mark.rule("REL-11")
def test_a_failed_push_of_an_rc_branch_the_remote_lacks_prints_the_remotes_reason(tmp_path, project, throwaway_repo):
    cfg = project / "project.cfg"
    cfg.write_text(
        cfg.read_text(encoding="utf-8").replace("push_to_remote = false", "push_to_remote = true"), encoding="utf-8"
    )
    hook = throwaway_repo.remote / "hooks" / "pre-receive"
    hook.parent.mkdir(exist_ok=True)
    hook.write_text("#!/bin/sh\necho 'branch quota reached' >&2\nexit 1\n", encoding="utf-8")
    hook.chmod(0o755)

    result = _halt_after_preflight(tmp_path, project, FIRST)

    assert result.returncode == 1
    assert "cm-release.rc-repush-failed" in result.stderr
    assert "branch quota reached" in result.stderr
    assert throwaway_repo.remote_git("branch", "--list", "ai_rc/v1.1.0") == ""


@pytest.fixture
def ready_lane(tmp_path: pathlib.Path) -> ShipPolicyLane:
    """A registered lane whose RC adds one file and is ready to ship; its repository stands on main."""
    ready = build_lane(tmp_path, "pass", "matrix")
    register_lane(ready)
    feature = ready.repo / "feature.txt"
    feature.write_text("feature\n", encoding="utf-8")
    for args in (("add", "feature.txt"), ("commit", "-q", "-m", "add feature.txt"), ("checkout", "-q", "main")):
        subprocess.run(["git", "-C", str(ready.repo), *args], check=True, capture_output=True)
    return ready


def _release_beside(tmp_path: pathlib.Path, lane: ShipPolicyLane, script: str, **variables: str) -> BashResult:
    """Run *script*, in which ``release`` runs release.sh for the lane as a child of the script's shell."""
    env = build_scrubbed_env(
        home_dir=tmp_path,
        extra_env={
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(lane.root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp"),
            "REPO_LOCK": str(lane.root / "locks" / f"repo-wake-{LANE_PROJECT}.lock"),
            **variables,
        },
    )
    release = f'release() {{ bash scripts/cm/release.sh --project {LANE_PROJECT} > "$RELEASE_LOG" 2>&1; }}\n'
    return run_bash(tmp_path, release + script, base_env=env, extra_env={"RELEASE_LOG": str(tmp_path / "release.log")})


def _tag(lane: ShipPolicyLane) -> str:
    done = subprocess.run(["git", "-C", str(lane.repo), "tag", "--list", LANE_VERSION], capture_output=True, text=True)
    return done.stdout.strip()


@pytest.mark.rule("REL-24")
def test_a_release_beside_a_repo_lock_another_process_holds_starts_at_once_and_ships(
    tmp_path, ready_lane, process_holder
):
    hold_lock(process_holder, tmp_path, ready_lane.root / "locks" / f"repo-wake-{LANE_PROJECT}.lock")

    result = _release_beside(tmp_path, ready_lane, 'release; echo "release=$?"', LOCK_WAIT_SECONDS="0")

    assert "release=0" in result.stdout, (tmp_path / "release.log").read_text(encoding="utf-8")
    assert _tag(ready_lane) == LANE_VERSION
    assert not (ready_lane.root / "locks" / f"release-{LANE_PROJECT}.lock").exists()


@pytest.mark.rule("REL-24")
def test_a_release_run_by_the_holder_of_the_repo_lock_ships_and_leaves_that_hold(tmp_path, ready_lane):
    script = (
        'source scripts/lib/lock_provenance.sh; fd=""; pgai_lock_acquire "$REPO_LOCK" cm "$$" wake-chain:x none fd\n'
        'release; echo "release=$?"; grep "^pid=" "$REPO_LOCK"; echo "shell=$$"'
    )

    result = _release_beside(tmp_path, ready_lane, script, LOCK_WAIT_SECONDS="0")

    lines = result.stdout.splitlines()
    assert "release=0" in lines, (tmp_path / "release.log").read_text(encoding="utf-8")
    shell = next(line for line in lines if line.startswith("shell=")).removeprefix("shell=")
    assert f"pid={shell}" in lines
    assert _tag(ready_lane) == LANE_VERSION


@pytest.mark.rule("REL-24", "REL-03")
def test_a_release_stopped_before_its_tag_puts_main_and_the_staged_change_back_and_leaves_no_release_lock(
    tmp_path, ready_lane, recording_shims
):
    repo, lock = ready_lane.repo, ready_lane.root / "locks" / f"release-{LANE_PROJECT}.lock"
    main = subprocess.run(["git", "-C", str(repo), "rev-parse", "main"], capture_output=True, text=True).stdout
    (repo / "README.md").write_text("the operator's staged edit\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "README.md"], check=True)
    real = shlex.quote(real_command("git"))
    seen = shlex.quote(str(tmp_path / "lock-at-tag"))
    pid_file = shlex.quote(str(tmp_path / "release.pid"))
    stop = f'cp {shlex.quote(str(lock))} {seen}; kill -TERM "$(cat {pid_file})"; exit 1'
    recording_shims.add("git", body=f'[[ " $* " == *" tag "*" {LANE_VERSION} "* ]] && {{ {stop}; }}\nexec {real} "$@"')
    script = f"echo $$ > {pid_file}; exec bash scripts/cm/release.sh --project {LANE_PROJECT}"
    env = build_scrubbed_env(
        home_dir=tmp_path,
        extra_path_dirs=[recording_shims.bin_dir],
        extra_env={
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(ready_lane.root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp"),
        },
    )

    result = run_bash(tmp_path, script, base_env=env)

    assert result.returncode == 143, result.stderr
    assert f"op=release:{LANE_PROJECT}" in (tmp_path / "lock-at-tag").read_text(encoding="utf-8").splitlines()
    assert subprocess.run(["git", "-C", str(repo), "rev-parse", "main"], capture_output=True, text=True).stdout == main
    staged = subprocess.run(
        ["git", "-C", str(repo), "diff", "--cached", "--name-only"], capture_output=True, text=True
    )
    assert staged.stdout.split() == ["README.md"]
    assert not lock.exists()


@pytest.mark.rule("REL-37")
@pytest.mark.parametrize("decide_only", [False, True], ids=["release", "decide-only"])
def test_a_release_detaches_a_worktree_on_the_rc_branch_before_its_checkout(tmp_path, ready_lane, decide_only):
    worktree = tmp_path / "look"
    subprocess.run(
        ["git", "-C", str(ready_lane.repo), "worktree", "add", "-q", str(worktree), LANE_RC_BRANCH],
        check=True,
        capture_output=True,
    )
    (worktree / "unsaved.txt").write_text("note\n", encoding="utf-8")
    flag = " --decide-only" if decide_only else ""
    script = f'bash scripts/cm/release.sh --project {LANE_PROJECT}{flag} > "$RELEASE_LOG" 2>&1; echo "release=$?"'

    result = _release_beside(tmp_path, ready_lane, script)

    log = (tmp_path / "release.log").read_text(encoding="utf-8")
    assert "release=0" in result.stdout, log
    branch = subprocess.run(["git", "-C", str(worktree), "branch", "--show-current"], capture_output=True, text=True)
    assert (worktree / "unsaved.txt").read_text(encoding="utf-8") == "note\n"
    if decide_only:
        assert (branch.stdout.strip(), _tag(ready_lane)) == (LANE_RC_BRANCH, "")
        assert "Detached the worktree at" not in log
    else:
        assert (branch.stdout.strip(), _tag(ready_lane)) == ("", LANE_VERSION)
        assert f"Detached the worktree at {worktree} from {LANE_RC_BRANCH}" in log


def _post_checkout_hook(repo: pathlib.Path, log: pathlib.Path, status: int, folder: pathlib.Path | None = None) -> None:
    """Give *repo* a post-checkout hook that writes one line to *log* per run and exits *status*."""
    hooks = folder or repo / ".git" / "hooks"
    hooks.mkdir(parents=True, exist_ok=True)
    (hooks / "post-checkout").write_text(f"#!/bin/sh\necho \"$*\" >> '{log}'\nexit {status}\n", encoding="utf-8")
    (hooks / "post-checkout").chmod(0o755)
    if folder is not None:
        subprocess.run(["git", "-C", str(repo), "config", "core.hooksPath", str(folder)], check=True)


@pytest.mark.rule("REL-28", "REL-03")
@pytest.mark.parametrize(
    ("hook", "status"),
    [
        pytest.param(None, 0, id="no-hook"),
        pytest.param("git-hooks-folder", 1, id="git-hooks-folder"),
        pytest.param("core-hooks-path", 3, id="core-hooks-path"),
    ],
)
def test_a_release_is_tagged_when_only_the_post_checkout_hook_fails(tmp_path, ready_lane, recording_shims, hook, status):
    log = tmp_path / "hook.log"
    if hook:
        _post_checkout_hook(ready_lane.repo, log, status, tmp_path / "hooks" if hook == "core-hooks-path" else None)
    real = shlex.quote(real_command("git"))
    git = recording_shims.add("git", body=f'exec {real} "$@"')
    env = build_scrubbed_env(
        home_dir=tmp_path,
        extra_path_dirs=[recording_shims.bin_dir],
        extra_env={
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(ready_lane.root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp"),
        },
    )

    result = run_bash(tmp_path, f"bash scripts/cm/release.sh --project {LANE_PROJECT}", base_env=env)

    assert result.returncode == 0, result.stdout + result.stderr
    assert _tag(ready_lane) == LANE_VERSION
    named = [line for line in result.stderr.splitlines() if "post-checkout" in line and "exited 1" in line]
    probes = [call for call in git.calls if "--porcelain=v2" in call]
    branch_checkouts = [call for call in git.calls if "checkout" in call and "--" not in call]
    if hook:
        assert len(log.read_text(encoding="utf-8").splitlines()) >= len(branch_checkouts) >= 2
        assert len(named) == len(probes) == len(branch_checkouts)
    else:
        # Without a hook the release starts no git beyond the commands it ran before.
        assert (named, probes) == ([], [])


@pytest.mark.rule("REL-28", "REL-04")
def test_a_modify_delete_squash_takes_the_rcs_side_with_the_post_checkout_hook_failing(lane):
    """The RC changed a file main deleted: the RC's copy is taken with ``checkout --theirs``, which runs the hook."""
    repo = lane.repo
    repo.commit("kept.txt", "as it was\n", "a file both sides start with")
    repo.git("branch", "-f", RC_BRANCH, "ai_main")
    repo.git("checkout", "-q", RC_BRANCH)
    repo.commit("kept.txt", "the RC's text\n", "change a file")
    repo.git("checkout", "-q", "ai_main")
    repo.git("rm", "-q", "--", "kept.txt")
    repo.git("commit", "-q", "-m", "delete a file")
    log = lane.base / "hook.log"
    repo.post_checkout_hook(log, 1)

    result = lane.run("cm_release_squash_to_main")

    assert result.returncode == 0, result.stderr
    assert "auto-resolved modify/delete: kept.txt (took ai_rc/v1.1.0's version)" in result.stdout
    assert (repo.tree / "kept.txt").read_text(encoding="utf-8") == "the RC's text\n"
    assert repo.git("status", "--porcelain") == ""
    assert not lane.halt_file.exists()
    # The file checkout ran the hook too (its third argument is 0 for a file checkout).
    assert any(line.endswith(" 0") for line in log.read_text(encoding="utf-8").splitlines())
