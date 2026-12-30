"""Tests of team/pgai_agent_kanban/cm/cancel.py: what a canceled RC leaves in release-state.md, and when it waits."""

from __future__ import annotations

import json
import shlex
import subprocess
import threading

import pytest

from pgai_agent_kanban.cm import cancel as cancel_module
from pgai_agent_kanban.cm import release_lock
from pgai_agent_kanban.cm.approval_gate import gate_retired
from pgai_agent_kanban.cm.cancel import CancelRcError, cancel_rc
from pgai_agent_kanban.cm.ignored_files import KEPT_FOLDER
from pgai_agent_kanban.cm.read_state_field import read_state_field
from pgai_agent_kanban.cm.release_lock import release_lock_path
from pgai_agent_kanban.ops.context import OpsContext
from tests.fixtures.archive_sandbox import ArchiveSandbox
from tests.fixtures.configured_rc import configured_rc, record_remote_contacts
from tests.fixtures.repo_wake_lock import hold_lock
from tests.fixtures.route_cli_parity import forbid_subprocess

VERSION = "v1.4.0"
RC_BRANCH = f"ai_rc/{VERSION}"


@pytest.mark.rule("REL-12")
def test_a_cancel_clears_the_active_rc_and_never_last_released(tmp_path, throwaway_repo):
    sandbox = ArchiveSandbox(tmp_path, active_rc="v1.4.0", last_released="v1.3.0")
    (sandbox.project_root / "project.cfg").write_text(
        f"[project]\ndev_tree_path = {throwaway_repo.tree}\nbranch_prefix = ai_\npush_to_remote = false\n",
        encoding="utf-8",
    )
    throwaway_repo.git("branch", "ai_rc/v1.4.0")
    narration: list[str] = []

    outcome = cancel_rc(
        OpsContext(sandbox.root), sandbox.project, "v1.4.0", yes=True, out=narration.append, err=narration.append
    )

    assert outcome.outcome == "cancelled"
    state = str(sandbox.project_root / "release-state.md")
    assert read_state_field(state, "Active RC") == "none"
    assert read_state_field(state, "Last Released") == "v1.3.0"


@pytest.mark.rule("REL-10")
@pytest.mark.parametrize(
    ("project", "contacts"),
    [
        pytest.param("resolved", True, id="resolved-project-pushes"),
        pytest.param("opted-out", False, id="opted-out"),
        pytest.param("not-registered", False, id="unresolved-not-registered"),
        pytest.param("no-dev-tree", False, id="unresolved-with-a-repository-given"),
    ],
)
def test_only_a_resolved_project_that_did_not_opt_out_contacts_the_remote_to_cancel(
    tmp_path, throwaway_repo, recording_shims, monkeypatch, project, contacts
):
    monkeypatch.delenv("PGAI_AGENT_ROLE", raising=False)
    lines = [] if project == "no-dev-tree" else [f"dev_tree_path = {throwaway_repo.tree}"]
    if project == "opted-out":
        lines.append("push_to_remote = false")
    options = {"repo_root": str(throwaway_repo.tree)} if project == "no-dev-tree" else {}
    sandbox = configured_rc(tmp_path, throwaway_repo, *lines, registered=project != "not-registered")
    record_remote_contacts(recording_shims, throwaway_repo)
    narration: list[str] = []

    outcome = cancel_rc(
        OpsContext(sandbox.root),
        sandbox.project,
        VERSION,
        yes=True,
        out=narration.append,
        err=narration.append,
        **options,
    )

    assert outcome.outcome == "cancelled"
    assert throwaway_repo.git("branch", "--list", RC_BRANCH) == ""
    assert bool(recording_shims.calls) == contacts


@pytest.mark.rule("SHIP-13")
@pytest.mark.parametrize(
    ("active_rc", "branch_left"),
    [
        pytest.param(VERSION, True, id="the-active-rc"),
        pytest.param("none", True, id="fields-already-cleared"),
        pytest.param("v1.5.0", True, id="forced-beside-another-active-rc"),
        pytest.param("none", False, id="only-the-record-still-open"),
    ],
)
def test_a_cancel_retires_the_approval_gate_of_the_version_it_cancels(tmp_path, throwaway_repo, active_rc, branch_left):
    """The last three are a cancel run again after it stopped part-way, or forced."""
    sandbox = configured_rc(
        tmp_path, throwaway_repo, f"dev_tree_path = {throwaway_repo.tree}", "push_to_remote = false"
    )
    sandbox.set_release_state(active_rc, "v1.3.0")
    if not branch_left:
        throwaway_repo.git("checkout", "-q", "ai_main")
        throwaway_repo.git("branch", "-q", "-D", RC_BRANCH)
        record = sandbox.project_root / "release-state" / f"{VERSION}.json"
        record.parent.mkdir()
        record.write_text(f'{{"rc": "{VERSION}", "closed_at": null, "outcome": "in_progress"}}', encoding="utf-8")
    gate = sandbox.add_task(f"HUMAN-APPROVE-{VERSION}-002", "DONE", release_version=VERSION)
    status = (gate / "status.md").read_bytes()
    narration: list[str] = []

    outcome = cancel_rc(
        OpsContext(sandbox.root),
        sandbox.project,
        VERSION,
        yes=True,
        force=active_rc == "v1.5.0",
        out=narration.append,
        err=narration.append,
    )

    assert gate_retired(str(gate))
    assert outcome.retired_gates == (f"HUMAN-APPROVE-{VERSION}-002 (DONE)",)
    assert any("Retired approval gate" in line for line in narration)
    assert (gate / "status.md").read_bytes() == status
    if not branch_left:
        readme = (gate / "README.md").read_bytes()
        again: list[str] = []
        cancel_rc(OpsContext(sandbox.root), sandbox.project, VERSION, yes=True, out=again.append, err=again.append)
        assert any("Nothing to do." in line for line in again)
        assert (gate / "README.md").read_bytes() == readme


@pytest.mark.rule("REL-12")
def test_a_cancel_closes_the_record_of_the_rc(tmp_path, throwaway_repo):
    sandbox = configured_rc(
        tmp_path, throwaway_repo, f"dev_tree_path = {throwaway_repo.tree}", "push_to_remote = false"
    )
    records = sandbox.project_root / "release-state"
    records.mkdir()
    opened = {"rc": VERSION, "attempt": 2, "closed_at": None, "outcome": "in_progress"}
    (records / f"{VERSION}.json").write_text(json.dumps(opened), encoding="utf-8")
    narration: list[str] = []

    cancel_rc(OpsContext(sandbox.root), sandbox.project, VERSION, yes=True, out=narration.append, err=narration.append)

    (record,) = [json.loads(path.read_text(encoding="utf-8")) for path in records.rglob("*.json")]
    assert (record["rc"], record["attempt"], record["outcome"]) == (VERSION, 2, "cancelled")
    assert record["closed_at"]


_SHIPPED_RECORD = f'{{"rc": "{VERSION}", "closed_at": "2026-01-02T03:04:05Z", "outcome": "shipped"}}\n'
_OPEN_RECORD = f'{{"rc": "{VERSION}", "closed_at": null, "outcome": "in_progress"}}\n'


@pytest.mark.rule("REL-17")
@pytest.mark.parametrize(
    ("record_text", "branch_left", "active_rc", "kept"),
    [
        pytest.param(_SHIPPED_RECORD, False, "none", True, id="shipped-nothing-left-to-cancel"),
        pytest.param(_SHIPPED_RECORD, True, "none", True, id="shipped-with-the-branch-made-anew"),
        pytest.param(_SHIPPED_RECORD, True, "v1.5.0", True, id="shipped-forced-beside-another-active-rc"),
        pytest.param(_OPEN_RECORD, False, "none", False, id="left-open-by-an-earlier-cancel"),
        pytest.param("{not json", False, "none", False, id="not-valid-json"),
    ],
)
def test_a_cancel_closes_a_record_left_open_and_leaves_the_record_of_a_shipped_version_as_it_is(
    tmp_path, throwaway_repo, record_text, branch_left, active_rc, kept
):
    sandbox = configured_rc(
        tmp_path, throwaway_repo, f"dev_tree_path = {throwaway_repo.tree}", "push_to_remote = false"
    )
    sandbox.set_release_state(active_rc, VERSION)
    if not branch_left:
        throwaway_repo.git("checkout", "-q", "ai_main")
        throwaway_repo.git("branch", "-q", "-D", RC_BRANCH)
    records = sandbox.project_root / "release-state"
    records.mkdir()
    (records / f"{VERSION}.json").write_text(record_text, encoding="utf-8")
    gate = sandbox.add_task(f"HUMAN-APPROVE-{VERSION}-002", "DONE", release_version=VERSION)
    narration: list[str] = []

    outcome = cancel_rc(
        OpsContext(sandbox.root),
        sandbox.project,
        VERSION,
        yes=True,
        force=active_rc == "v1.5.0",
        out=narration.append,
        err=narration.append,
    )

    said = "".join(narration)
    assert outcome.outcome == ("cancelled" if branch_left else "already_cancelled")
    assert throwaway_repo.git("branch", "--list", RC_BRANCH) == ""
    if kept:
        assert [path.name for path in records.rglob("*.json")] == [f"{VERSION}.json"]
        assert (records / f"{VERSION}.json").read_text(encoding="utf-8") == record_text
        assert f"{VERSION} was shipped" in said
        assert "still open" not in said
        assert branch_left or not gate_retired(str(gate))
    else:
        (archived,) = records.rglob("*.json")
        assert archived.parent.name == "history"
        assert json.loads(archived.read_text(encoding="utf-8"))["outcome"] == "cancelled"
        assert "still open from an earlier run" in said


@pytest.mark.rule("REL-17")
@pytest.mark.parametrize("role", [None, "coder"], ids=["operator", "a-role-that-may-not-ask-the-remote"])
def test_a_cancel_whose_remote_does_not_answer_changes_nothing_unless_its_role_may_not_ask_the_remote(
    tmp_path, throwaway_repo, monkeypatch, role
):
    """The fetch succeeds and only the question whether the remote has the RC branch goes unanswered."""
    if role:
        monkeypatch.setenv("PGAI_AGENT_ROLE", role)
    else:
        monkeypatch.delenv("PGAI_AGENT_ROLE", raising=False)
    sandbox = configured_rc(tmp_path, throwaway_repo, f"dev_tree_path = {throwaway_repo.tree}")
    asked: list[list[str]] = []
    run_git = cancel_module._run_git

    def remote_that_does_not_answer(repo: str, args: list[str]) -> subprocess.CompletedProcess:
        if args[0] == "ls-remote":
            asked.append(args)
            return subprocess.CompletedProcess(["git", *args], 128, "", "fatal: Could not read from remote repository.\n")
        return run_git(repo, args)

    monkeypatch.setattr(cancel_module, "_run_git", remote_that_does_not_answer)
    listing = ("for-each-ref", "--format=%(refname) %(objectname)", "refs/heads")
    before = (sandbox.snapshot(), throwaway_repo.git(*listing), throwaway_repo.remote_git(*listing))
    narration: list[str] = []

    def cancel():
        return cancel_rc(
            OpsContext(sandbox.root), sandbox.project, VERSION, yes=True, out=narration.append, err=narration.append
        )

    if role is None:
        with pytest.raises(CancelRcError) as refusal:
            cancel()
        assert (refusal.value.error, refusal.value.exit_code) == ("cancel_rc.remote_unanswered", 1)
        assert refusal.value.text.startswith(f"ERROR: origin did not answer whether it has {RC_BRANCH}")
        assert "Could not read from remote repository" in refusal.value.text
        assert (sandbox.snapshot(), throwaway_repo.git(*listing), throwaway_repo.remote_git(*listing)) == before
        assert "complete" not in "".join(narration)
    else:
        assert cancel().outcome == "cancelled"
        assert asked == []
        assert throwaway_repo.git("branch", "--list", RC_BRANCH) == ""
        assert throwaway_repo.remote_git("branch", "--list", RC_BRANCH) != ""


@pytest.mark.rule("REL-23")
def test_a_cancel_merges_a_remote_main_that_moved_while_main_held_commits_of_its_own(
    tmp_path, throwaway_repo, monkeypatch
):
    monkeypatch.delenv("PGAI_AGENT_ROLE", raising=False)
    sandbox = configured_rc(tmp_path, throwaway_repo, f"dev_tree_path = {throwaway_repo.tree}")
    throwaway_repo.git("checkout", "-q", "ai_main")
    ours = throwaway_repo.commit("unpushed.txt", "ours\n", "a commit the remote refused")
    theirs = throwaway_repo.commit_on_remote("theirs.txt", "hello\n", "colleague: theirs")
    narration: list[str] = []

    outcome = cancel_rc(
        OpsContext(sandbox.root), sandbox.project, VERSION, yes=True, out=narration.append, err=narration.append
    )

    assert outcome.outcome == "cancelled"
    head = throwaway_repo.git("log", "-1", "--format=%s%n%P", "ai_main").split("\n")
    assert head == ["Merge origin/ai_main into ai_main", f"{ours} {theirs}"]


def _local_only_rc(tmp_path, throwaway_repo, monkeypatch) -> ArchiveSandbox:
    """VERSION open in a project that does not push, with no lock wait or task in the environment."""
    for name in ("LOCK_WAIT_SECONDS", "PGAI_TASK_ID", "PGAI_AGENT_ROLE"):
        monkeypatch.delenv(name, raising=False)
    return configured_rc(tmp_path, throwaway_repo, f"dev_tree_path = {throwaway_repo.tree}", "push_to_remote = false")


@pytest.mark.rule("REL-29")
@pytest.mark.parametrize("rc_changed", [False, True], ids=["rc-unchanged", "rc-took-its-feature-back"])
def test_a_cancel_takes_an_interrupted_release_off_main_also_after_the_rc_took_work_back(
    tmp_path, throwaway_repo, monkeypatch, rc_changed
):
    sandbox = _local_only_rc(tmp_path, throwaway_repo, monkeypatch)
    throwaway_repo.git("checkout", "-q", "ai_main")
    before = throwaway_repo.git("rev-parse", "ai_main")
    throwaway_repo.git("merge", "-q", "--squash", RC_BRANCH)
    throwaway_repo.git("commit", "-q", "-m", f"Release {VERSION}")
    throwaway_repo.commit(f"release-notes/{VERSION}.md", "# Notes\n", f"Add release notes for {VERSION}")
    interrupted = throwaway_repo.git("rev-parse", "ai_main")
    if rc_changed:
        throwaway_repo.git("checkout", "-q", RC_BRANCH)
        throwaway_repo.git("rm", "-q", "feature.txt")
        throwaway_repo.commit("fix.txt", "fix\n", "take the feature back")
        throwaway_repo.git("checkout", "-q", "ai_main")
    narration: list[str] = []

    outcome = cancel_rc(
        OpsContext(sandbox.root), sandbox.project, VERSION, yes=True, out=narration.append, err=narration.append
    )

    assert outcome.outcome == "cancelled"
    assert throwaway_repo.git("rev-parse", "ai_main") == before
    assert f"it was at {interrupted[:12]}, now at {before[:12]}" in "".join(narration)
    assert "WARNING" not in "".join(narration)


def stage_killed_squash(repo) -> None:
    """The RC changes base.txt and adds feature.txt; main holds its squash staged, as a killed release leaves it."""
    repo.git("checkout", "-q", RC_BRANCH)
    repo.commit("base.txt", "base\nrc\n", "the rc changes base.txt")
    repo.git("checkout", "-q", "ai_main")
    repo.git("merge", "-q", "--ff", "--squash", RC_BRANCH)


@pytest.mark.rule("REL-29")
@pytest.mark.parametrize("operator_work", [False, True], ids=["squash-alone", "operator-work-beside-it"])
def test_a_cancel_takes_the_uncommitted_squash_of_a_killed_release_off_main_and_keeps_the_operators_work(
    tmp_path, throwaway_repo, monkeypatch, operator_work
):
    sandbox = _local_only_rc(tmp_path, throwaway_repo, monkeypatch)
    throwaway_repo.git("checkout", "-q", "ai_main")
    throwaway_repo.commit("other.txt", "other\n", "an unrelated file")
    stage_killed_squash(throwaway_repo)
    tree = throwaway_repo.tree
    if operator_work:
        with (tree / "feature.txt").open("a", encoding="utf-8") as feature:
            feature.write("mine\n")
        (tree / "own.txt").write_text("own\n", encoding="utf-8")
        throwaway_repo.git("add", "own.txt")
        (tree / "other.txt").write_text("other, edited\n", encoding="utf-8")
    narration: list[str] = []

    outcome = cancel_rc(
        OpsContext(sandbox.root), sandbox.project, VERSION, yes=True, out=narration.append, err=narration.append
    )

    said = "".join(narration)
    assert outcome.outcome == "cancelled"
    assert throwaway_repo.git("branch", "--list", RC_BRANCH) == ""
    assert (tree / "base.txt").read_text(encoding="utf-8") == "base\n"
    if operator_work:
        assert f"Took the uncommitted squash of {RC_BRANCH} off ai_main: base.txt." in said
        assert throwaway_repo.git("status", "--short").splitlines() == ["AM feature.txt", " M other.txt", "A  own.txt"]
        assert (tree / "feature.txt").read_text(encoding="utf-8") == "feature\nmine\n"
        (warning,) = [line for line in said.splitlines() if line.startswith("WARNING")]
        assert "keeps feature.txt of the uncommitted squash" in warning
    else:
        assert f"Took the uncommitted squash of {RC_BRANCH} off ai_main: base.txt, feature.txt." in said
        assert throwaway_repo.git("status", "--short") == ""
        assert "WARNING" not in said


@pytest.mark.rule("REL-29")
def test_a_cancel_leaves_a_file_the_operator_staged_when_no_release_squashed_the_rc(
    tmp_path, throwaway_repo, monkeypatch
):
    sandbox = _local_only_rc(tmp_path, throwaway_repo, monkeypatch)
    throwaway_repo.git("checkout", "-q", "ai_main")
    (throwaway_repo.tree / "feature.txt").write_text("feature\n", encoding="utf-8")
    throwaway_repo.git("add", "feature.txt")

    cancel_rc(OpsContext(sandbox.root), sandbox.project, VERSION, yes=True, out=lambda _: None, err=lambda _: None)

    assert throwaway_repo.git("status", "--short") == "A  feature.txt"


@pytest.mark.rule("REL-29")
def test_the_plan_of_a_cancel_names_the_uncommitted_squash_and_a_no_changes_nothing(
    tmp_path, throwaway_repo, monkeypatch
):
    sandbox = _local_only_rc(tmp_path, throwaway_repo, monkeypatch)
    stage_killed_squash(throwaway_repo)
    before = throwaway_repo.git("status", "--short")
    narration: list[str] = []

    with pytest.raises(CancelRcError):
        cancel_rc(
            OpsContext(sandbox.root),
            sandbox.project,
            VERSION,
            prompt=lambda _: "n",
            out=narration.append,
            err=narration.append,
        )

    assert f"  - Take the uncommitted squash of {RC_BRANCH} off ai_main: base.txt, feature.txt" in "".join(narration)
    assert throwaway_repo.git("status", "--short") == before
    assert (throwaway_repo.tree / ".git" / "SQUASH_MSG").is_file()


def _branches(sandbox: ArchiveSandbox, repo) -> tuple[str, str, str]:
    """The RC branch here and on the remote, and Active RC."""
    active = read_state_field(str(sandbox.project_root / "release-state.md"), "Active RC")
    return repo.git("branch", "--list", RC_BRANCH), repo.remote_git("branch", "--list", RC_BRANCH), active


@pytest.mark.rule("REL-17")
@pytest.mark.parametrize("pushes", [True, False], ids=["pushes", "local-only"])
@pytest.mark.parametrize(("in_the_way", "status"), [("main-in-another-worktree", 128), ("uncommitted-change", 1)])
def test_a_cancel_whose_switch_to_main_git_refuses_deletes_nothing_and_a_run_once_it_is_cleared_finishes(
    tmp_path, throwaway_repo, monkeypatch, pushes, in_the_way, status
):
    for name in ("LOCK_WAIT_SECONDS", "PGAI_TASK_ID", "PGAI_AGENT_ROLE"):
        monkeypatch.delenv(name, raising=False)
    lines = [f"dev_tree_path = {throwaway_repo.tree}", *([] if pushes else ["push_to_remote = false"])]
    sandbox = configured_rc(tmp_path, throwaway_repo, *lines)
    holder = tmp_path / "holds-main"
    if in_the_way == "main-in-another-worktree":
        throwaway_repo.git("worktree", "add", "-q", str(holder), "ai_main")
    else:
        throwaway_repo.git("checkout", "-q", "ai_main")
        throwaway_repo.commit("feature.txt", "main\n", "main has its own feature.txt")
        throwaway_repo.git("checkout", "-q", RC_BRANCH)
        (throwaway_repo.tree / "feature.txt").write_text("mine\n", encoding="utf-8")
    before = _branches(sandbox, throwaway_repo)
    narration: list[str] = []

    def cancel():
        return cancel_rc(
            OpsContext(sandbox.root), sandbox.project, VERSION, yes=True, out=narration.append, err=narration.append
        )

    for _ in range(2):
        with pytest.raises(CancelRcError) as refusal:
            cancel()
        assert refusal.value.exit_code == status
        assert _branches(sandbox, throwaway_repo) == before
        assert throwaway_repo.git("symbolic-ref", "--short", "HEAD") == RC_BRANCH
    assert ("already used by worktree" if in_the_way.startswith("main") else "would be overwritten") in "".join(
        narration
    )
    if in_the_way == "main-in-another-worktree":
        throwaway_repo.git("worktree", "remove", str(holder))
        assert cancel().outcome == "cancelled"
        assert _branches(sandbox, throwaway_repo) == ("", "" if pushes else RC_BRANCH, "none")
        assert throwaway_repo.git("symbolic-ref", "--short", "HEAD") == "ai_main"
    else:
        assert (throwaway_repo.tree / "feature.txt").read_text(encoding="utf-8") == "mine\n"


@pytest.mark.rule("REL-17")
def test_a_cancel_from_the_rc_branch_answered_no_stays_on_it(tmp_path, throwaway_repo, monkeypatch):
    sandbox = _local_only_rc(tmp_path, throwaway_repo, monkeypatch)

    with pytest.raises(CancelRcError):
        cancel_rc(OpsContext(sandbox.root), sandbox.project, VERSION, prompt=lambda _: "n", out=lambda _: None)

    assert throwaway_repo.git("symbolic-ref", "--short", "HEAD") == RC_BRANCH
    assert _branches(sandbox, throwaway_repo)[0] != ""


@pytest.mark.rule("REL-24")
def test_two_cancels_at_once_in_one_process_take_turns_and_the_second_finds_nothing_to_do(
    tmp_path, throwaway_repo, monkeypatch
):
    sandbox = _local_only_rc(tmp_path, throwaway_repo, monkeypatch)
    first_inside, first_done, second_waiting = threading.Event(), threading.Event(), threading.Event()
    listed = cancel_module.pending_tasks

    def pending_tasks_held_open(*args):
        if threading.current_thread().name == "first":
            first_inside.set()
            assert second_waiting.wait(5)
        return listed(*args)

    monkeypatch.setattr(cancel_module, "pending_tasks", pending_tasks_held_open)
    monkeypatch.setattr(release_lock, "_pause", lambda seconds: first_done.wait(5))
    outcomes: dict[str, str] = {}

    def cancel(name: str) -> None:
        def said(text: str) -> None:
            if "waiting up to" in text:
                second_waiting.set()

        try:
            outcomes[name] = cancel_rc(
                OpsContext(sandbox.root), sandbox.project, VERSION, yes=True, out=said, err=said
            ).outcome
        finally:
            if name == "first":
                first_done.set()

    first = threading.Thread(target=cancel, args=("first",), name="first")
    first.start()
    assert first_inside.wait(5)
    second = threading.Thread(target=cancel, args=("second",), name="second")
    second.start()
    first.join(10)
    second.join(10)

    assert outcomes == {"first": "cancelled", "second": "already_cancelled"}


@pytest.mark.rule("REL-24")
def test_a_cancel_asks_without_the_release_lock_and_reads_its_plan_again_once_it_has_it(
    tmp_path, throwaway_repo, monkeypatch
):
    sandbox = _local_only_rc(tmp_path, throwaway_repo, monkeypatch)
    lock = release_lock_path(sandbox.root, sandbox.project)
    lock_while_asked = []

    def answer_while_a_release_finishes(question: str) -> str:
        lock_while_asked.append(lock.exists())
        throwaway_repo.git("checkout", "-q", "ai_main")
        throwaway_repo.git("branch", "-q", "-D", RC_BRANCH)
        sandbox.set_release_state("none", VERSION)
        return "y"

    narration: list[str] = []
    outcome = cancel_rc(
        OpsContext(sandbox.root),
        sandbox.project,
        VERSION,
        prompt=answer_while_a_release_finishes,
        out=narration.append,
        err=narration.append,
    )

    assert lock_while_asked == [False]
    assert outcome.outcome == "already_cancelled"
    assert read_state_field(str(sandbox.project_root / "release-state.md"), "Last Released") == VERSION
    assert not lock.exists()


@pytest.mark.rule("REL-24")
def test_a_cancel_beside_a_release_lock_held_after_the_wait_refuses_with_nothing_changed(
    tmp_path, throwaway_repo, monkeypatch, process_holder
):
    sandbox = _local_only_rc(tmp_path, throwaway_repo, monkeypatch)
    monkeypatch.setenv("LOCK_WAIT_SECONDS", "0")
    owner = hold_lock(process_holder, tmp_path, release_lock_path(sandbox.root, sandbox.project), op="release:demo")
    before = (sandbox.snapshot(), throwaway_repo.git("for-each-ref", "--format=%(refname) %(objectname)"))
    narration: list[str] = []

    with pytest.raises(CancelRcError) as refusal:
        cancel_rc(
            OpsContext(sandbox.root), sandbox.project, VERSION, yes=True, out=narration.append, err=narration.append
        )

    assert refusal.value.error == "cancel_rc.release_lock_busy"
    assert f"pid={owner.pid}" in refusal.value.text
    assert (sandbox.snapshot(), throwaway_repo.git("for-each-ref", "--format=%(refname) %(objectname)")) == before


def _hook_runs(log) -> int:
    return len(log.read_text(encoding="utf-8").splitlines()) if log.exists() else 0


def _names_the_hook(text: str, status: int) -> bool:
    return any("post-checkout" in line and f"exited {status}" in line for line in text.splitlines())


@pytest.fixture
def rc_branch_repo(throwaway_repo):
    """The throwaway repository with ``ai_rc/v1.4.0``, which changes base.txt, beside ``ai_main`` (checked out)."""
    throwaway_repo.git("checkout", "-q", "-b", RC_BRANCH)
    throwaway_repo.commit("base.txt", "rc\n")
    throwaway_repo.git("checkout", "-q", "ai_main")
    return throwaway_repo


@pytest.mark.rule("REL-28")
@pytest.mark.parametrize(
    ("in_hooks_path", "status"),
    [pytest.param(False, 1, id="git-hooks-folder"), pytest.param(True, 3, id="core-hooks-path")],
)
@pytest.mark.parametrize(
    ("args", "head"),
    [
        pytest.param(("checkout", RC_BRANCH), RC_BRANCH, id="another-branch"),
        pytest.param(("checkout", "--quiet", "ai_main"), "ai_main", id="the-branch-it-is-on"),
        pytest.param(("checkout", "-b", "ai_feature/T-1", RC_BRANCH), "ai_feature/T-1", id="new-branch"),
        pytest.param(("checkout", "--quiet", "--detach"), "HEAD", id="detach"),
    ],
)
def test_a_checkout_git_made_reads_as_made_when_only_the_hook_failed(
    tmp_path, rc_branch_repo, in_hooks_path, status, args, head
):
    log = tmp_path / "hook.log"
    rc_branch_repo.post_checkout_hook(log, status, tmp_path / "hooks" if in_hooks_path else None)

    done = cancel_module._run_git(str(rc_branch_repo.tree), list(args))

    assert done.returncode == 0, done.stderr
    assert rc_branch_repo.git("rev-parse", "--abbrev-ref", "HEAD") == head
    assert _hook_runs(log) == 1
    # git answers 1 for a checkout whatever the hook's own status was.
    assert _names_the_hook(done.stderr, 1)


@pytest.mark.rule("REL-28")
@pytest.mark.parametrize(
    ("case", "status", "reason"),
    [
        pytest.param("changed-file", 1, "would be overwritten", id="changed-file"),
        pytest.param("locked-index", 128, "index.lock", id="locked-index"),
        pytest.param("unmerged-paths", 1, "resolve your current index", id="unmerged-paths"),
    ],
)
def test_a_checkout_git_refused_keeps_gits_status_and_reason_with_the_hook_in_place(
    tmp_path, rc_branch_repo, case, status, reason
):
    repo, target = rc_branch_repo, RC_BRANCH
    if case == "changed-file":
        (repo.tree / "base.txt").write_text("not committed\n", encoding="utf-8")
    elif case == "locked-index":
        (repo.tree / ".git" / "index.lock").write_text("", encoding="utf-8")
    else:
        repo.commit("base.txt", "main\n")
        assert subprocess.run(["git", "-C", str(repo.tree), "merge", "-q", RC_BRANCH], capture_output=True).returncode
        target = "ai_main"
    log = tmp_path / "hook.log"
    repo.post_checkout_hook(log, 1)

    done = cancel_module._run_git(str(repo.tree), ["checkout", target])

    assert done.returncode == status
    assert reason in done.stderr
    assert not _names_the_hook(done.stderr, status)
    assert repo.git("rev-parse", "--abbrev-ref", "HEAD") == "ai_main"
    assert _hook_runs(log) == 0


@pytest.mark.rule("REL-28")
@pytest.mark.parametrize(
    ("hook_status", "args", "starts", "status"),
    [
        pytest.param(None, ("checkout", RC_BRANCH), 1, 0, id="no-hook"),
        pytest.param(None, ("rev-parse", "HEAD"), 1, 0, id="not-a-checkout"),
        pytest.param(1, ("checkout", RC_BRANCH), 2, 0, id="failing-hook"),
        pytest.param(1, ("checkout", RC_BRANCH, "--", "base.txt"), 1, 1, id="restoring-a-file"),
    ],
)
def test_only_a_checkout_that_did_not_answer_0_starts_one_git_more(
    tmp_path, rc_branch_repo, monkeypatch, hook_status, args, starts, status
):
    if hook_status is not None:
        rc_branch_repo.post_checkout_hook(tmp_path / "hook.log", hook_status)
    started: list[list[str]] = []
    run = subprocess.run

    def counted(command, *positional, **options):
        started.append(list(command))
        return run(command, *positional, **options)

    monkeypatch.setattr(cancel_module.subprocess, "run", counted)

    done = cancel_module._run_git(str(rc_branch_repo.tree), list(args))

    assert done.returncode == status, done.stderr
    assert len(started) == starts, started


@pytest.mark.rule("REL-28", "REL-17")
def test_a_cancel_goes_on_when_only_the_post_checkout_hook_fails(tmp_path, throwaway_repo, monkeypatch):
    sandbox = _local_only_rc(tmp_path, throwaway_repo, monkeypatch)
    log = tmp_path / "hook.log"
    throwaway_repo.post_checkout_hook(log, 1)
    narration: list[str] = []

    outcome = cancel_rc(
        OpsContext(sandbox.root), sandbox.project, VERSION, yes=True, out=narration.append, err=narration.append
    )

    assert outcome.outcome == "cancelled"
    assert throwaway_repo.git("symbolic-ref", "--short", "HEAD") == "ai_main"
    assert throwaway_repo.git("branch", "--list", RC_BRANCH) == ""
    assert _hook_runs(log) >= 1
    assert _names_the_hook("".join(narration), 1)


def _ignored_local_cfg_rc(tmp_path, throwaway_repo, *cfg_lines: str) -> ArchiveSandbox:
    """VERSION open on a local-only project, with an ignored local.cfg of the operator's where main tracks one."""
    throwaway_repo.commit("local.cfg", "shipped\n", "ship a default local.cfg")
    sandbox = configured_rc(
        tmp_path, throwaway_repo, f"dev_tree_path = {throwaway_repo.tree}", "push_to_remote = false", *cfg_lines
    )
    throwaway_repo.git("rm", "-q", "--cached", "local.cfg")
    throwaway_repo.commit(".gitignore", "local.cfg\n", "each machine keeps its own local.cfg")
    (throwaway_repo.tree / "local.cfg").write_text("host=my-own-machine\n", encoding="utf-8")
    return sandbox


@pytest.mark.rule("REL-35")
def test_a_cancel_keeps_and_names_an_ignored_file_main_tracks_a_file_in_the_place_of(tmp_path, throwaway_repo):
    sandbox = _ignored_local_cfg_rc(tmp_path, throwaway_repo)
    narration: list[str] = []

    cancel_rc(OpsContext(sandbox.root), sandbox.project, VERSION, yes=True, out=narration.append, err=narration.append)

    (copy,) = [path for path in (throwaway_repo.tree / ".git" / KEPT_FOLDER).rglob("*") if path.is_file()]
    assert copy.read_text(encoding="utf-8") == "host=my-own-machine\n"
    assert shlex.quote(str(copy)) in "".join(narration)


@pytest.mark.rule("REL-35")
@pytest.mark.parametrize(
    ("version", "cfg_lines", "error", "says"),
    [
        pytest.param("0.4", (), "cancel_rc.refused", "invalid version format: '0.4'", id="malformed-version"),
        pytest.param(
            VERSION, ("git_remote_name = -bad",), "git_remote_name.invalid", "-bad", id="invalid-remote-name"
        ),
    ],
)
def test_a_cancel_refused_before_its_first_git_command_starts_no_process_and_copies_no_ignored_file(
    tmp_path, throwaway_repo, version, cfg_lines, error, says
):
    sandbox = _ignored_local_cfg_rc(tmp_path, throwaway_repo, *cfg_lines)
    narration: list[str] = []

    with forbid_subprocess() as started, pytest.raises(CancelRcError) as refusal:
        cancel_rc(
            OpsContext(sandbox.root), sandbox.project, version, yes=True, out=narration.append, err=narration.append
        )

    assert started == []
    assert refusal.value.error == error
    assert says in refusal.value.text
    assert not (throwaway_repo.tree / ".git" / KEPT_FOLDER).exists()
