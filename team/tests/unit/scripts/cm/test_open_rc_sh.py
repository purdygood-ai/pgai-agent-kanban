"""Tests of team/scripts/cm/open-rc.sh: when an RC opens, and what a refused or failed open leaves behind."""

from __future__ import annotations

import json
import pathlib
import shlex
import subprocess
import sys
import time

import pytest

from pgai_agent_kanban.cm.read_state_field import read_state_field
from pgai_agent_kanban.codegraph import builder
from pgai_agent_kanban.ops.context import OpsContext
from pgai_agent_kanban.overwatch.inbox import list_open
from tests.fixtures.codegraph_checkout import set_codegraph, write_tree
from tests.fixtures.git_network_stub import NETWORK_CAPABLE_VERBS
from tests.fixtures.open_lane import STEPS, OpenLane
from tests.fixtures.open_lane import lane as lane  # the fixture
from tests.fixtures.process_holder import ProcessHolder
from tests.fixtures.recording_shims import RecordingShims
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import run_bash

VERSION = "v1.4.0"
RC_BRANCH = f"ai_rc/{VERSION}"
CM_TASK = "CM-20260115-001-open-rc"
#: A block another writer appended to release-state.md, with and without the file's final newline.
HALT_EVENT = "\n## HALT Event\nTimestamp: 2026-01-14T09:00:00Z\nerror: an earlier stop"


@pytest.mark.rule("REL-12")
def test_a_failed_write_of_the_per_rc_record_is_removed_by_the_rollback(
    two_project_root, tmp_path, throwaway_repo, recording_shims: RecordingShims
):
    project = two_project_root / "projects" / "project-a"
    (project / "project.cfg").write_text(
        f"[project]\ndev_tree_path = {throwaway_repo.tree}\nbranch_prefix = ai_\npush_to_remote = false\n",
        encoding="utf-8",
    )
    record_writer = recording_shims.add(
        "python3",
        body=f'[[ " $* " == *" open-with-attempt "* ]] && {{ printf "{{"; exit 1; }}\nexec "{sys.executable}" "$@"',
    )
    env = build_scrubbed_env(
        home_dir=tmp_path,
        extra_path_dirs=[recording_shims.bin_dir],
        extra_env={
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(two_project_root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp"),
        },
    )

    result = run_bash(tmp_path, "bash scripts/cm/open-rc.sh --project project-a v1.4.0", base_env=env)

    assert any("open-with-attempt" in call for call in record_writer.calls), result.stderr
    assert result.returncode != 0
    assert list((project / "release-state").glob("*.json")) == []
    assert read_state_field(str(project / "release-state.md"), "Active RC") == "none"


def _set_active_rc(lane: OpenLane, version: str, task: str) -> None:
    text = lane.state.read_text(encoding="utf-8")
    text = text.replace("## Active RC\nnone", f"## Active RC\n{version}")
    text = text.replace("## RC Opened At\nnone", "## RC Opened At\n2026-01-14T08:00:00+00:00")
    lane.state.write_text(
        text.replace("## RC Opened By Task\nnone", f"## RC Opened By Task\n{task}"),
        encoding="utf-8",
    )


@pytest.mark.rule("REL-01")
def test_an_open_cuts_the_prefixed_branch_from_the_tip_of_main_and_records_the_rc(lane):
    # Main's newest commit is on the remote only, and the dev tree stands on another branch.
    tip = lane.repo.commit("newer.txt", "newer\n", "the newest commit of main")
    lane.repo.git("push", "-q", "origin", "ai_main")
    lane.repo.git("reset", "-q", "--hard", "HEAD~1")
    lane.repo.git("checkout", "-q", "-b", "elsewhere")

    result = lane.run(VERSION, CM_TASK)

    assert result.returncode == 0, result.stderr
    assert lane.repo.git("rev-parse", RC_BRANCH) == tip
    assert lane.repo.remote_git("rev-parse", RC_BRANCH) == tip
    assert (lane.field("Active RC"), lane.field("RC Opened By Task")) == (
        VERSION,
        CM_TASK,
    )
    assert lane.field("RC Opened At") != "none"
    assert json.loads(lane.record.read_text(encoding="utf-8"))["outcome"] == "in_progress"


@pytest.mark.rule("REL-23")
def test_an_open_merges_a_remote_main_that_moved_while_main_held_commits_of_its_own(lane):
    ours = lane.repo.commit("unpushed.txt", "ours\n", "Release v1.3.0")
    theirs = lane.repo.commit_on_remote("theirs.txt", "hello\n", "colleague: theirs")

    result = lane.run(VERSION)

    assert result.returncode == 0, result.stderr
    head = lane.repo.git("log", "-1", "--format=%s%n%P", RC_BRANCH).split("\n")
    assert head == ["Merge origin/ai_main into ai_main", f"{ours} {theirs}"]


@pytest.mark.rule("REL-23", "REL-02")
def test_an_open_whose_merge_conflicts_exits_1_changes_nothing_and_writes_one_inbox_entry_once(lane):
    lane.repo.commit("README.md", "# Ours\n", "Release v1.3.0")
    lane.repo.commit_on_remote("README.md", "# Theirs\n", "colleague: theirs")
    before = lane.everything()

    results = [lane.run(VERSION) for _try in range(2)]

    assert [result.returncode for result in results] == [1, 1], results[0].stderr
    assert all("remote_main.conflict" in result.stderr for result in results)
    after = lane.everything()
    assert after.pop("operator-inbox.md", None) is not None
    assert after == before
    (entry,) = list_open(OpsContext(lane.root), "demo")
    assert "README.md" in entry.question


@pytest.mark.rule("REL-12")
def test_an_open_keeps_the_last_released_version(lane):
    with lane.state.open("a", encoding="utf-8") as state:
        state.write("\n## Last Released\nv1.3.0\n")

    result = lane.run(VERSION)

    assert result.returncode == 0, result.stderr
    assert (lane.field("Active RC"), lane.field("Last Released")) == (VERSION, "v1.3.0")


@pytest.mark.rule("REL-01")
@pytest.mark.parametrize(
    ("case", "version", "named"),
    [
        ("malformed version", "1.4.0", "'1.4.0'"),
        ("malformed version", "v1.4.0-rc1", "'v1.4.0-rc1'"),
        ("another RC is active", VERSION, "v1.3.0"),
        ("already tagged", VERSION, f"ai_{VERSION}"),
        ("branch exists locally", VERSION, RC_BRANCH),
        ("branch exists on the remote", VERSION, RC_BRANCH),
    ],
)
def test_an_open_that_must_not_happen_is_refused_and_changes_nothing(lane, case, version, named):
    if case == "another RC is active":
        _set_active_rc(lane, "v1.3.0", CM_TASK)
    elif case == "already tagged":
        lane.repo.git("tag", f"ai_{VERSION}")
    elif case == "branch exists locally":
        lane.repo.git("branch", RC_BRANCH)
    elif case == "branch exists on the remote":
        lane.repo.git("push", "-q", "origin", f"ai_main:refs/heads/{RC_BRANCH}")
    before = lane.everything()

    result = lane.run(version)

    assert result.returncode == 1, result.stdout
    assert named in result.stderr
    assert lane.everything() == before


def _without_main(lane: OpenLane) -> None:
    """The dev tree on a branch of its own, and ai_main neither here, nor fetched, nor on the remote."""
    lane.repo.git("checkout", "-q", "-b", "work")
    lane.repo.git("branch", "-q", "-D", "ai_main")
    lane.repo.git("update-ref", "-d", "refs/remotes/origin/ai_main")
    lane.repo.remote_git("symbolic-ref", "HEAD", "refs/heads/work")
    lane.repo.remote_git("update-ref", "-d", "refs/heads/ai_main")


def _remedy(stderr: str) -> str:
    (line,) = [line for line in stderr.splitlines() if line.startswith("remedy:")]
    return line.removeprefix("remedy:").strip()


@pytest.mark.rule("REL-01")
@pytest.mark.parametrize("role", ["", "coder"], ids=["operator-shell", "fetch-skipped"])
def test_a_pushing_project_with_no_main_branch_is_refused_with_the_command_that_creates_it(lane, role):
    _without_main(lane)
    before = lane.everything()

    result = lane.run(VERSION, **({"PGAI_AGENT_ROLE": role} if role else {}))

    assert result.returncode == 1, result.stderr
    assert "error:   cm-open-rc.main-branch-missing" in result.stderr
    assert _remedy(result.stderr) == f"{lane.root}/scripts/init-project-git-repo.sh --project demo"
    assert ("among the branches fetched from the remote" in result.stderr) == (role == "")
    assert ("the remote 'origin' was not asked" in result.stderr) == (role == "coder")
    assert lane.everything() == before
    assert lane.field("Active RC") == "none"


@pytest.mark.rule("REL-01")
def test_after_the_printed_remedy_the_same_open_opens_on_a_pushing_project(lane):
    _without_main(lane)
    remedy = _remedy(lane.run(VERSION).stderr)
    (lane.root / "scripts").symlink_to(pathlib.Path(__file__).resolve().parents[4] / "scripts")
    env = build_scrubbed_env(
        home_dir=lane.base,
        extra_env={
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(lane.root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(lane.base / "temp"),
        },
    )
    created = run_bash(lane.base, remedy, base_env=env)
    assert created.returncode == 0, created.stderr
    (lane.root / "scripts").unlink()

    result = lane.run(VERSION)

    assert result.returncode == 0, result.stderr
    assert lane.field("Active RC") == VERSION
    assert lane.repo.remote_git("rev-parse", RC_BRANCH) == lane.repo.remote_git("rev-parse", "ai_main")


@pytest.mark.rule("REL-10")
@pytest.mark.parametrize("project", ["opted-out", "unresolved"])
def test_an_open_for_a_project_that_does_not_push_contacts_no_remote(lane, project):
    cfg = lane.project / "project.cfg"
    text = cfg.read_text(encoding="utf-8")
    dev_tree = f"dev_tree_path = {lane.repo.tree}\n"
    assert dev_tree in text
    if project == "opted-out":
        cfg.write_text(
            text.replace(dev_tree, f"{dev_tree}push_to_remote = false\n"),
            encoding="utf-8",
        )
    else:
        cfg.write_text(text.replace(dev_tree, "push_to_remote = true\n"), encoding="utf-8")
    git = lane.shims.add("git", passthrough=True)
    remote = lane.repo.remote_git("for-each-ref")

    # The repository of the environment lets an unresolved project open; it never makes it push.
    result = lane.run(VERSION, REPO_ROOT=str(lane.repo.tree), PGAI_DEV_TREE_PATH=str(lane.repo.tree))

    assert result.returncode == 0, result.stderr
    assert lane.field("Active RC") == VERSION
    assert any(RC_BRANCH in call for call in git.calls), "the open's git calls were not recorded"
    assert [call for call in git.calls if set(NETWORK_CAPABLE_VERBS) & set(call)] == []
    assert lane.repo.remote_git("for-each-ref") == remote


@pytest.mark.rule("REL-01")
@pytest.mark.parametrize("step", ["measured-pace refresh", "code-graph prebuild"])
def test_a_quality_step_that_fails_does_not_stop_the_open(lane, step):
    match = "codegraph.dispatch"
    if step == "measured-pace refresh":
        match = "generate_measured_pace_docs.py"
        block = "<!-- MEASURED-PACE-GENERATED:BEGIN -->\n<!-- MEASURED-PACE-GENERATED:END -->\n"
        for doc in ("README.md", "HOW_TO.md"):
            lane.repo.commit(doc, block, doc)
        lane.repo.git("push", "-q", "origin", "ai_main")
    python = lane.wrap("python3", match, "echo 'the step broke' >&2; exit 3")

    result = lane.run(VERSION)

    assert any(match in " ".join(call) for call in python.calls), "the step never ran"
    assert result.returncode == 0, result.stderr
    assert lane.field("Active RC") == VERSION
    assert lane.repo.remote_git("rev-parse", RC_BRANCH) == lane.repo.git("rev-parse", "ai_main")
    assert lane.repo.git("status", "--porcelain") == ""


@pytest.mark.rule("REL-01", "REL-02")
@pytest.mark.parametrize(("signal", "status"), [("TERM", 143), ("HUP", 129)])
def test_a_signal_after_the_rc_is_recorded_rolls_the_open_back(lane, signal, status):
    before = lane.everything()
    command, match = STEPS["the push"]
    lane.wrap(command, match, f"{lane.signal(signal)}; exit 0")

    result = lane.run(VERSION)

    assert result.returncode == status, result.stderr
    assert lane.everything() == before


@pytest.mark.rule("REL-02")
@pytest.mark.parametrize(
    ("step", "signal", "status"),
    [
        ("the release-state write", "TERM", 143),
        ("the branch cut", "TERM", 143),
        ("the branch cut", "HUP", 129),
        ("the per-RC record write", "TERM", 143),
        ("the push", "TERM", 143),
    ],
)
def test_a_signal_while_a_step_creates_something_undoes_that_too(lane, step, signal, status):
    before = lane.everything()
    command, match = STEPS[step]
    lane.wrap(command, match, f'"$real" "$@"; rc=$?; {lane.signal(signal)}; exit $rc')

    result = lane.run(VERSION)

    assert result.returncode == status, result.stderr
    assert lane.everything() == before


@pytest.mark.rule("REL-02")
@pytest.mark.parametrize("ending", ["\n", ""], ids=["final-newline", "no-final-newline"])
def test_a_failed_push_undoes_the_open_and_restores_release_state_byte_for_byte(lane, ending):
    with lane.state.open("a", encoding="utf-8") as state:
        state.write(HALT_EVENT + ending)
    before = lane.everything()
    push = lane.wrap("git", STEPS["the push"][1], "exit 128")

    result = lane.run(VERSION)

    assert any("push" in call for call in push.calls), "the open failed before its push"
    assert result.returncode == 1, result.stderr
    assert lane.everything() == before


@pytest.mark.rule("REL-02")
def test_a_failure_after_the_push_takes_the_rc_branch_off_the_remote_again(lane):
    before = lane.everything()
    pushed = f'"$real" -C {shlex.quote(str(lane.repo.remote))} show-ref --verify -q refs/heads/{RC_BRANCH}'
    lane.wrap("git", " checkout ai_main ", f'{pushed} && {{ echo "the return to main failed" >&2; exit 1; }}')

    result = lane.run(VERSION)

    assert "the return to main failed" in result.stderr
    assert result.returncode == 1, result.stderr
    assert lane.everything() == before


@pytest.mark.rule("REL-02")
def test_a_failed_archive_of_a_cancelled_record_keeps_the_record(lane):
    lane.record.parent.mkdir()
    lane.record.write_text(
        f'{{"rc": "{VERSION}", "outcome": "cancelled", "attempt": 1}}\n',
        encoding="utf-8",
    )
    (lane.record.parent / "history").write_text("a file where the folder belongs\n", encoding="utf-8")
    before = lane.everything()

    result = lane.run(VERSION)

    assert result.returncode == 1, result.stderr
    assert "cm-open-rc.cancelled-record-not-archived" in result.stderr
    assert lane.everything() == before


@pytest.mark.rule("REL-02")
@pytest.mark.parametrize(("stopped", "status"), [(False, 1), (True, 143)], ids=["refused-push", "signal-during-push"])
def test_a_failed_resume_keeps_what_the_interrupted_open_had_made(lane, stopped, status):
    _set_active_rc(lane, VERSION, CM_TASK)
    lane.repo.git("branch", RC_BRANCH)
    lane.record.parent.mkdir()
    lane.record.write_text(
        f'{{"rc": "{VERSION}", "outcome": "in_progress", "attempt": 1}}\n',
        encoding="utf-8",
    )
    before = lane.everything()
    body = f'"$real" "$@"; rc=$?; {lane.signal("TERM")}; exit $rc' if stopped else "exit 128"
    push = lane.wrap("git", STEPS["the push"][1], body)

    result = lane.run(VERSION, CM_TASK)

    assert any("push" in call for call in push.calls), "the open failed before its push"
    assert result.returncode == status, result.stderr
    assert lane.everything() == before


#: A git argument no script passes: a wrap on it records every git call and changes none.
NEVER_GIVEN = " --never-given-to-git "


def _hook_runs(log: pathlib.Path) -> int:
    return len(log.read_text(encoding="utf-8").splitlines()) if log.exists() else 0


def _hook_lines(stderr: str) -> list[str]:
    """The lines that name the post-checkout hook and git's exit status (1 for a checkout)."""
    return [line for line in stderr.splitlines() if "post-checkout" in line and "exited 1" in line]


def _checkouts_and_probes(calls: list[list[str]]) -> tuple[int, int]:
    """How many git calls were checkouts, and how many were the status probe after a checkout that failed."""
    return sum("checkout" in call for call in calls), sum("--porcelain=v2" in call for call in calls)


@pytest.mark.rule("REL-28", "REL-01")
@pytest.mark.parametrize(
    ("in_hooks_path", "status"),
    [pytest.param(False, 1, id="git-hooks-folder"), pytest.param(True, 3, id="core-hooks-path")],
)
def test_an_open_goes_on_when_only_the_post_checkout_hook_fails(lane, in_hooks_path, status):
    log = lane.base / "hook.log"
    lane.repo.post_checkout_hook(log, status, lane.base / "hooks" if in_hooks_path else None)
    git = lane.wrap("git", NEVER_GIVEN, "exit 1")

    result = lane.run(VERSION, CM_TASK)

    assert result.returncode == 0, result.stderr
    assert lane.field("Active RC") == VERSION
    assert lane.repo.git("rev-parse", RC_BRANCH) == lane.repo.remote_git("rev-parse", RC_BRANCH)
    assert lane.repo.git("symbolic-ref", "--short", "HEAD") == "ai_main"
    checkouts, probes = _checkouts_and_probes(git.calls)
    # Main, the RC branch cut, main again: the hook runs once each, as before.
    assert checkouts == _hook_runs(log) == 3
    assert probes == len(_hook_lines(result.stderr)) == checkouts


@pytest.mark.rule("REL-28")
def test_an_open_without_a_hook_starts_no_git_more_than_its_checkouts(lane):
    git = lane.wrap("git", NEVER_GIVEN, "exit 1")

    result = lane.run(VERSION, CM_TASK)

    assert result.returncode == 0, result.stderr
    assert _checkouts_and_probes(git.calls) == (3, 0)
    assert _hook_lines(result.stderr) == []


@pytest.mark.rule("REL-28", "REL-02")
@pytest.mark.parametrize(
    ("case", "reason"),
    [
        pytest.param("changed-file", "would be overwritten", id="changed-file"),
        pytest.param("locked-index", "index.lock", id="locked-index"),
        pytest.param("unmerged-paths", "resolve your current index", id="unmerged-paths-on-main"),
    ],
)
def test_an_open_still_stops_on_a_checkout_git_refuses_with_the_hook_in_place(lane, case, reason):
    repo = lane.repo
    if case == "unmerged-paths":
        repo.git("checkout", "-q", "-b", "other")
        repo.commit("base.txt", "other\n")
        repo.git("checkout", "-q", "ai_main")
        repo.commit("base.txt", "main\n")
        repo.git("push", "-q", "origin", "ai_main")
        merge = subprocess.run(["git", "-C", str(repo.tree), "merge", "-q", "other"], capture_output=True)
        assert merge.returncode != 0
    else:
        repo.git("checkout", "-q", "-b", "elsewhere")
        repo.commit("base.txt", "elsewhere\n")
        if case == "changed-file":
            (repo.tree / "base.txt").write_text("not committed\n", encoding="utf-8")
        else:
            (repo.tree / ".git" / "index.lock").write_text("", encoding="utf-8")
    repo.post_checkout_hook(lane.base / "hook.log", 1)
    before = lane.everything()

    result = lane.run(VERSION, CM_TASK)

    assert result.returncode == 1, result.stderr
    assert reason in result.stderr
    assert _hook_lines(result.stderr) == []
    assert lane.everything() == before


@pytest.mark.rule("REL-28", "REL-02")
def test_a_failed_open_rolls_back_when_only_the_post_checkout_hook_fails(lane):
    lane.repo.post_checkout_hook(lane.base / "hook.log", 1)
    before = lane.everything()
    push = lane.wrap("git", STEPS["the push"][1], "exit 128")

    result = lane.run(VERSION)

    assert any("push" in call for call in push.calls), "the open failed before its push"
    assert result.returncode == 1, result.stderr
    assert "Rolled back: local branch" in result.stderr
    assert lane.everything() == before


def _hold_the_lock(lane: OpenLane, holder: ProcessHolder, task: str = "CODER-20260115-002-other") -> int:
    """Take the project's repo lock in another process, through the lock library; that process's pid."""
    script = (
        'source scripts/lib/lock_provenance.sh; pgai_lock_acquire "$1" wake "$$" wake-chain:demo "$2" fd || exit 9; '
        "echo held; read -r _"
    )
    owner = holder.start(
        ["bash", "-c", script, "holder", str(lane.lock), task],
        cwd=pathlib.Path(__file__).resolve().parents[4],
        env=build_scrubbed_env(
            home_dir=lane.base,
            extra_env={"PGAI_AGENT_KANBAN_ROOT_PATH": str(lane.root)},
        ),
        stdout=subprocess.PIPE,
        text=True,
    )
    assert owner.stdout.readline() == "held\n"
    return owner.pid


@pytest.mark.rule("REL-21")
@pytest.mark.parametrize("wait", [2, 0], ids=["waits-out-the-limit", "zero-is-one-attempt"])
def test_an_open_by_hand_refuses_a_lock_that_stays_held_and_changes_nothing(lane, process_holder, wait):
    _hold_the_lock(lane, process_holder)
    lane.set_lock_wait(wait)
    pauses = lane.shims.add("sleep", passthrough=True)
    before = lane.everything()
    started = time.monotonic()

    result = lane.run(VERSION)

    assert result.returncode == 1, result.stdout
    assert "cm-open-rc.repo-lock-busy" in result.stderr
    assert lane.everything() == before
    if wait:
        assert time.monotonic() - started > wait - 1  # the lock library counts whole seconds
        assert pauses.calls
    else:
        assert pauses.calls == []


@pytest.mark.rule("REL-21")
def test_an_open_by_hand_goes_on_once_the_other_process_lets_the_lock_go(lane, process_holder):
    owner = _hold_the_lock(lane, process_holder)
    lane.set_lock_wait(20)
    pauses = lane.shims.add("sleep", body=f"kill {owner} 2>/dev/null; exec /usr/bin/sleep 0.05")

    result = lane.run(VERSION)

    assert result.returncode == 0, result.stderr
    assert pauses.calls, "the open never waited"
    assert lane.field("Active RC") == VERSION


@pytest.mark.rule("REL-21")
@pytest.mark.parametrize("chain", ["the open is its child", "it dispatched the open's task"])
def test_an_open_run_by_the_wake_chain_works_under_the_chains_hold_without_waiting(lane, process_holder, chain):
    before = ""
    if chain == "the open is its child":
        before = (
            "source scripts/lib/lock_provenance.sh\n"
            f"pgai_lock_acquire {shlex.quote(str(lane.lock))} wake $$ wake-chain:demo none fd || exit 9"
        )
    else:
        _hold_the_lock(lane, process_holder, CM_TASK)
    pauses = lane.shims.add("sleep", passthrough=True)
    # The hold as the open leaves it, read while the chain still has it.
    seen = lane.base / "lock-after"
    lane.wrap(
        "git",
        " push -u ",
        f'cp {shlex.quote(str(lane.lock))} {shlex.quote(str(seen))}; exec "$real" "$@"',
    )

    result = lane.run(VERSION, CM_TASK, before=before)

    assert result.returncode == 0, result.stderr
    assert lane.field("Active RC") == VERSION
    assert pauses.calls == []
    assert "op=wake-chain:demo" in seen.read_text(encoding="utf-8")


@pytest.mark.rule("REL-19")
@pytest.mark.parametrize(("flags", "status"), [(["--detailed-exit"], 8), ([], 1)], ids=["detailed", "plain"])
def test_an_active_rc_refusal_exits_8_only_with_detailed_exit(lane, flags, status):
    _set_active_rc(lane, "v1.3.0", CM_TASK)
    before = lane.everything()

    result = lane.run(*flags, VERSION)

    assert result.returncode == status, result.stdout
    assert "cm-open-rc.active-rc-exists" in result.stderr
    assert lane.everything() == before


@pytest.mark.rule("REL-19")
def test_another_refusal_keeps_status_1_with_detailed_exit(lane):
    lane.repo.git("tag", f"ai_{VERSION}")
    before = lane.everything()

    result = lane.run("--detailed-exit", VERSION)

    assert result.returncode == 1, result.stdout
    assert "cm-open-rc.tag-exists" in result.stderr
    assert f"ai_{VERSION}" in result.stderr
    assert lane.everything() == before


@pytest.mark.rule("REL-19")
def test_an_open_in_a_diagnosis_session_is_refused_before_it_touches_anything(lane):
    git = lane.shims.add("git", passthrough=True)
    before = {path: path.read_bytes() for path in lane.root.rglob("*") if path.is_file()}

    result = lane.run("--detailed-exit", VERSION, PGAI_CM_DIAGNOSIS="1")

    assert result.returncode == 1, result.stdout
    assert "cm-open-rc.diagnosis-session-refused" in result.stderr
    assert git.calls == []
    assert {path: path.read_bytes() for path in lane.root.rglob("*") if path.is_file()} == before


#: A project extractor that ends the running open-rc.sh, then never ends itself, once the file it reads says so.
SIGNALLING_EXTRACTOR = """
import os
import pathlib
import signal


class Slow(Extractor):
    name = "slow"
    language = "slow"
    extensions = (".slow",)

    def extract(self, path, data):
        if b"never ends" in data:
            os.kill(int(pathlib.Path(PID_FILE).read_text()), signal.SIGTERM)
            signal.pause()
        return ExtractResult([Node(NodeKind.FILE, path, path, path, 1, line_count(data), self.language)], [])


EXTRACTOR = Slow()
"""


@pytest.mark.rule("CG-06")
def test_a_signal_while_the_code_graph_is_built_keeps_the_open_rc_and_the_previous_graph(
    lane,
):
    extractor = SIGNALLING_EXTRACTOR.replace("PID_FILE", repr(str(lane.pid_file)))
    write_tree(lane.project / "codegraph" / "extractors", {"slow.py": extractor})
    lane.repo.commit("data.slow", "short\n")
    graph = pathlib.Path(builder.cold_build("demo", lane.repo.tree, kanban_root=lane.root).graph)
    previous = graph.read_bytes()
    tip = lane.repo.commit("data.slow", "never ends\n")
    lane.repo.git("push", "-q", "origin", "ai_main")
    set_codegraph(lane.root / "kanban.cfg", dispatch_build_seconds=3)

    result = lane.run(VERSION, CM_TASK)

    assert result.returncode == 143, result.stderr
    assert (lane.field("Active RC"), lane.field("RC Opened By Task")) == (
        VERSION,
        CM_TASK,
    )
    assert json.loads(lane.record.read_text(encoding="utf-8"))["outcome"] == "in_progress"
    assert lane.repo.git("rev-parse", RC_BRANCH) == lane.repo.remote_git("rev-parse", RC_BRANCH) == tip
    assert graph.read_bytes() == previous
