"""Tests of team/pgai_agent_kanban/cm/unwind.py: when an RC may be unwound, and what the unwind leaves."""

from __future__ import annotations

import pathlib
import re
import shlex
import subprocess

import pytest

from pgai_agent_kanban.cm.read_state_field import read_state_field
from pgai_agent_kanban.cm.release_lock import release_lock_path
from pgai_agent_kanban.cm import unwind as unwind_module
from pgai_agent_kanban.cm.ignored_files import KEPT_FOLDER
from pgai_agent_kanban.cm.unwind import UnwindOutcome, UnwindRcError, unwind_rc
from pgai_agent_kanban.lib.filename_contract import name_for_version
from pgai_agent_kanban.ops.context import OpsContext
from tests.fixtures.archive_sandbox import ArchiveSandbox
from tests.fixtures.configured_rc import configured_rc, record_remote_contacts
from tests.fixtures.repo_wake_lock import hold_lock
from tests.fixtures.route_cli_parity import forbid_subprocess
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.fixtures.throwaway_repo import ThrowawayRepo
from tests.unit.shell_harness import run_bash

VERSION = "v1.4.0"
RC_BRANCH = f"ai_rc/{VERSION}"
TAG = f"ai_{VERSION}"
RC_TASK = ArchiveSandbox.task_id("CODER", 1)


@pytest.fixture(autouse=True)
def no_role(monkeypatch: pytest.MonkeyPatch) -> None:
    """The operator runs the unwind: no agent role is set."""
    monkeypatch.delenv("PGAI_AGENT_ROLE", raising=False)


@pytest.fixture
def rc(tmp_path: pathlib.Path, throwaway_repo: ThrowawayRepo) -> ArchiveSandbox:
    """VERSION open in a halted project, with one task not started yet and main checked out."""
    sandbox = configured_rc(tmp_path, throwaway_repo, f"dev_tree_path = {throwaway_repo.tree}")
    throwaway_repo.git("checkout", "-q", "ai_main")
    sandbox.add_task(RC_TASK, "BACKLOG", release_version=VERSION)
    sandbox.add_queue_line("coder", RC_TASK, marker=" ")
    (sandbox.project_root / "HALT").write_text("halted\n", encoding="utf-8")
    return sandbox


def _unwind(sandbox: ArchiveSandbox, **options) -> tuple[UnwindOutcome, str]:
    """Unwind VERSION; the outcome and everything printed. Backups go beside the kanban root."""
    printed: list[str] = []
    options = {"confirm": True, "temp_root": str(sandbox.root.parent / "backups")} | options
    outcome = unwind_rc(
        OpsContext(sandbox.root), sandbox.project, VERSION, out=printed.append, err=printed.append, **options
    )
    return outcome, "".join(printed)


def _everything(sandbox: ArchiveSandbox, repo: ThrowawayRepo) -> tuple:
    """Every file of the kanban root, the backups made, and every ref here and on the remote."""
    listing = ("for-each-ref", "--format=%(refname) %(objectname)")
    backups = sorted(sandbox.root.parent.glob("backups/*"))
    return sandbox.snapshot(), backups, repo.git(*listing), repo.remote_git(*listing)


def _state(sandbox: ArchiveSandbox, task: str) -> str:
    return read_state_field(str(sandbox.project_root / "tasks" / task / "status.md"), "State", errors="replace")


def _marker(sandbox: ArchiveSandbox, agent: str, item: str) -> str:
    """The marker of *item*'s one line in *agent*'s queue."""
    text = sandbox.queue_file(agent).read_text("utf-8", errors="replace")
    (marker,) = re.findall(rf"^- \[(.)\] {re.escape(item)}\b", text, re.M)
    return marker


@pytest.mark.rule("REL-17")
@pytest.mark.parametrize("case", ["no-halt", "shipped-tag"])
def test_an_rc_that_is_not_halted_or_already_shipped_is_not_unwound_even_with_force(rc, throwaway_repo, case):
    if case == "no-halt":
        (rc.project_root / "HALT").unlink()
    else:
        throwaway_repo.git("tag", TAG, "ai_main")
    before = _everything(rc, throwaway_repo)

    with pytest.raises(UnwindRcError) as refusal:
        _unwind(rc, force=True)

    assert refusal.value.exit_code == 1
    assert _everything(rc, throwaway_repo) == before


@pytest.mark.rule("REL-17")
def test_a_dry_run_lists_the_open_queue_line_of_a_task_not_started_and_writes_nothing(rc, throwaway_repo):
    (rc.project_root / "HALT").rename(rc.root / "HALT")  # a global HALT serves as well as the project's
    before = _everything(rc, throwaway_repo)

    _outcome, plan = _unwind(rc, dry_run=True, confirm=False)

    assert f"- [ ] {RC_TASK}" in plan
    assert _everything(rc, throwaway_repo) == before


@pytest.mark.rule("REL-17")
def test_the_unwind_plan_names_every_task_the_run_changes_and_the_ones_it_leaves(rc, throwaway_repo):
    finished, dropped, cancelled, no_state, no_status = (ArchiveSandbox.task_id("CODER", n) for n in range(2, 7))
    rc.add_task(finished, "DONE", release_version=VERSION)
    rc.add_task(dropped, "WONT-DO", release_version=VERSION)
    status = rc.add_task(cancelled, "BACKLOG", release_version=VERSION) / "status.md"
    status.write_text(status.read_text("utf-8") + "\n## Cancellation Note (2026-01-01T00:00:00+00:00)\nearlier\n", "utf-8")
    rc.add_task(no_state, None, release_version=VERSION)
    (rc.add_task(no_status, "BACKLOG", release_version=VERSION) / "status.md").unlink()
    before = _everything(rc, throwaway_repo)

    _outcome, plan = _unwind(rc, dry_run=True, confirm=False)
    assert _everything(rc, throwaway_repo) == before
    _outcome, run = _unwind(rc)

    section = plan.split("  d. Task folders -> WONT-DO\n")[1].split("\n\n")[0]
    assert section.splitlines() == [
        "     1 active task(s) will be marked WONT-DO:",
        f"     - {RC_TASK}",
        "     2 finished task(s) will be marked WONT-DO:",
        f"     - {finished}  (now DONE)",
        f"     - {dropped}  (now WONT-DO)",
        "     (1 task(s) already cancelled — no change)",
        "     2 task(s) skipped, left as they are:",
        f"     - {no_state}  (no ## State heading)",
        f"     - {no_status}  (no status.md)",
    ]
    assert set(re.findall(r"^  (\S+) -> WONT-DO", run, re.M)) == {RC_TASK, finished, dropped}
    assert [_state(rc, task) for task in (RC_TASK, finished, dropped, cancelled)] == ["WONT-DO"] * 3 + ["BACKLOG"]
    assert not (rc.project_root / "tasks" / no_status / "status.md").exists()
    assert "## State" not in (rc.project_root / "tasks" / no_state / "status.md").read_text("utf-8")


@pytest.mark.rule("REL-17")
def test_an_unwind_returns_the_running_items_of_its_rc_to_open(rc):
    bug, priority = rc.add_bug(1, "running"), rc.add_priority(1, "running")
    elsewhere = rc.add_bug(2, "running")
    rc.add_requirement(VERSION, "running", bundled=[bug, priority])
    for agent, item in (("bug", bug), ("priority", priority), ("bug", elsewhere)):
        rc.add_queue_line(agent, item.stem, marker="x")

    _unwind(rc)

    assert [read_state_field(str(item), "Status") for item in (bug, priority, elsewhere)] == ["open", "open", "running"]
    assert _marker(rc, "bug", bug.stem) == " "
    assert _marker(rc, "priority", priority.stem) == " "
    assert _marker(rc, "bug", elsewhere.stem) == "x"


@pytest.mark.rule("OVW-25")
def test_an_unwind_keeps_bytes_that_are_not_utf8_in_every_file_it_rewrites(rc):
    not_utf8 = b"It\x92s slow \xff here.\n"
    bug = rc.add_bug(1, "running")
    rc.add_requirement(VERSION, "running", bundled=[bug])
    rc.add_queue_line("bug", bug.stem, marker="x")
    task = rc.project_root / "tasks" / RC_TASK
    files = [bug, *rc.project_root.glob("requirements/*.md"), task / "README.md", task / "status.md"]
    files.append(rc.queue_file("bug"))
    for path in files:
        path.write_bytes(path.read_bytes() + b"\n" + not_utf8)

    _unwind(rc)

    (superseded,) = rc.project_root.glob("requirements/*SUPERSEDED-on-cancel-*.md")
    assert read_state_field(str(bug), "Status", errors="replace") == "open"
    assert read_state_field(str(superseded), "Status", errors="replace") == "wont-do"
    assert (_state(rc, RC_TASK), _marker(rc, "bug", bug.stem)) == ("WONT-DO", " ")
    for path in [bug, superseded, *files[2:]]:
        assert b"\n" + not_utf8 in path.read_bytes(), path


@pytest.mark.rule("INTAKE-08")
def test_an_unwind_withdraws_a_requirements_file_that_was_renamed_to_its_version_and_reopens_its_items(rc):
    bug = rc.add_bug(1, "running")
    rc.add_queue_line("bug", bug.stem, marker="x")
    written = rc.add_requirement("v1.9.0", "running", slug="big-feature", target_version=VERSION, bundled=[bug])
    renamed = written.rename(written.with_name(name_for_version(written.name, VERSION)))

    _unwind(rc)

    assert not renamed.exists()  # withdrawn: it carries another name now
    assert read_state_field(str(bug), "Status") == "open"


@pytest.mark.rule("REL-17")
def test_an_unwind_closes_only_the_tasks_of_its_own_release(rc):
    other = ArchiveSandbox.task_id("CODER", 2)
    readme = rc.add_task(other, "BACKLOG", release_version="v1.5.0", prerequisites=[RC_TASK]) / "README.md"
    readme.write_text(readme.read_text("utf-8") + f"\nFollows the work of {VERSION}.\n", encoding="utf-8")
    rc.add_queue_line("coder", other, marker=" ", description=f"after {VERSION} and {RC_TASK}")

    _unwind(rc)

    assert (_state(rc, RC_TASK), _marker(rc, "coder", RC_TASK)) == ("WONT-DO", "x")
    assert (_state(rc, other), _marker(rc, "coder", other)) == ("BACKLOG", " ")


@pytest.mark.rule("REL-17")
def test_an_unwind_removes_a_linked_worktree_that_holds_the_rc_branch_and_no_other(rc, throwaway_repo, tmp_path):
    holding, other = tmp_path / "holding", tmp_path / "other"
    throwaway_repo.git("worktree", "add", "-q", str(holding), RC_BRANCH)
    throwaway_repo.git("worktree", "add", "-q", "-b", "other-work", str(other))

    _unwind(rc)

    assert not holding.exists()
    assert other.is_dir()
    assert throwaway_repo.git("branch", "--list", RC_BRANCH) == ""
    assert throwaway_repo.remote_git("branch", "--list", RC_BRANCH) == ""
    assert read_state_field(str(rc.project_root / "release-state.md"), "Active RC") == "none"


@pytest.mark.rule("REL-29")
def test_an_unwind_takes_the_uncommitted_squash_of_a_killed_release_off_main(rc, throwaway_repo):
    """The RC's squash is staged on main with git's squash message, as a release killed in its commit leaves it."""
    throwaway_repo.git("merge", "-q", "--ff", "--squash", RC_BRANCH)

    outcome, printed = _unwind(rc)

    assert outcome.outcome == "unwound", printed
    assert f"Took the uncommitted squash of {RC_BRANCH} off ai_main: feature.txt." in printed
    assert throwaway_repo.git("status", "--short") == ""
    assert not (throwaway_repo.tree / "feature.txt").exists()


@pytest.mark.rule("REL-17")
def test_the_restore_command_an_unwind_prints_puts_the_state_back_in_the_project_folder(rc, tmp_path):
    kept = [
        rc.project_root / "release-state.md",
        rc.queue_file("coder"),
        rc.project_root / "tasks" / RC_TASK / "status.md",
        rc.add_requirement(VERSION, "running"),
    ]
    before = [path.read_text("utf-8") for path in kept]

    _outcome, printed = _unwind(rc)
    command = re.findall(r"cp -a [^()\n]+", printed)[-1]  # the closing summary's
    assert not kept[-1].exists()
    restored = run_bash(tmp_path, command, base_env=build_scrubbed_env(home_dir=tmp_path))

    assert restored.returncode == 0, restored.stderr
    assert [path.read_text("utf-8") for path in kept] == before


@pytest.mark.rule("REL-10")
@pytest.mark.parametrize(
    ("project", "contacts"),
    [
        pytest.param("resolved", True, id="resolved-project-pushes"),
        pytest.param("opted-out", False, id="opted-out"),
        pytest.param("no-dev-tree", False, id="unresolved-with-a-repository-given"),
    ],
)
def test_only_a_resolved_project_that_did_not_opt_out_contacts_the_remote_to_unwind(
    rc, throwaway_repo, recording_shims, project, contacts
):
    cfg = rc.project_root / "project.cfg"
    if project == "opted-out":
        cfg.write_text(cfg.read_text("utf-8") + "push_to_remote = false\n", encoding="utf-8")
    if project == "no-dev-tree":
        cfg.write_text("[project]\nbranch_prefix = ai_\n", encoding="utf-8")
    options = {"repo_root": str(throwaway_repo.tree)} if project == "no-dev-tree" else {}
    record_remote_contacts(recording_shims, throwaway_repo)

    _unwind(rc, dry_run=True, **options)
    planned = bool(recording_shims.calls)
    _unwind(rc, **options)

    assert throwaway_repo.git("branch", "--list", RC_BRANCH) == ""
    assert (planned, bool(recording_shims.calls)) == (contacts, contacts)
    assert bool(throwaway_repo.remote_git("branch", "--list", RC_BRANCH)) != contacts


@pytest.mark.rule("REL-10")
def test_an_inherited_dev_tree_does_not_make_an_unresolved_project_contact_the_remote(
    rc, throwaway_repo, recording_shims, monkeypatch: pytest.MonkeyPatch
):
    (rc.project_root / "project.cfg").write_text("[project]\nbranch_prefix = ai_\n", encoding="utf-8")
    monkeypatch.setenv("PGAI_DEV_TREE_PATH", str(throwaway_repo.tree))
    record_remote_contacts(recording_shims, throwaway_repo)

    _unwind(rc)

    assert throwaway_repo.git("branch", "--list", RC_BRANCH) == ""  # the unwind ran in the inherited tree
    assert recording_shims.calls == []
    assert throwaway_repo.remote_git("branch", "--list", RC_BRANCH) != ""


@pytest.mark.rule("REL-17")
@pytest.mark.parametrize("dry_run", [False, True], ids=["unwind", "dry-run"])
def test_an_unwind_whose_remote_does_not_answer_changes_nothing_and_a_run_once_it_answers_finishes(
    rc, throwaway_repo, tmp_path, dry_run
):
    before = _everything(rc, throwaway_repo)
    away = tmp_path / "remote-away.git"
    throwaway_repo.remote.rename(away)

    with pytest.raises(UnwindRcError) as refusal:
        _unwind(rc, dry_run=dry_run)

    away.rename(throwaway_repo.remote)
    assert (refusal.value.error, refusal.value.exit_code) == ("unwind_rc.remote_unanswered", 1)
    assert refusal.value.text.startswith(f"ERROR: origin did not answer whether it has {RC_BRANCH}")
    assert _everything(rc, throwaway_repo) == before
    outcome, _printed = _unwind(rc, dry_run=dry_run)
    assert outcome.outcome == ("planned" if dry_run else "unwound")
    left = [throwaway_repo.git("branch", "--list", RC_BRANCH), throwaway_repo.remote_git("branch", "--list", RC_BRANCH)]
    assert all(left) if dry_run else not any(left)


@pytest.mark.rule("REL-17")
def test_an_unwind_whose_remote_stops_answering_after_the_plan_keeps_both_branches_and_a_run_again_finishes(
    rc, throwaway_repo, monkeypatch
):
    asked = []
    run_git = unwind_module._git

    def answers_once(repo: str, *args: str, **options) -> subprocess.CompletedProcess:
        if args[0] == "ls-remote":
            asked.append(args)
            if len(asked) > 1:
                return subprocess.CompletedProcess(["git", *args], 128, "", "fatal: the remote end hung up\n")
        return run_git(repo, *args, **options)

    monkeypatch.setattr(unwind_module, "_git", answers_once)
    with pytest.raises(UnwindRcError) as refusal:
        _unwind(rc)

    assert (refusal.value.error, refusal.value.exit_code) == ("unwind_rc.remote_unanswered", 2)
    assert throwaway_repo.git("branch", "--list", RC_BRANCH) != ""
    assert throwaway_repo.remote_git("branch", "--list", RC_BRANCH) != ""
    assert read_state_field(str(rc.project_root / "release-state.md"), "Active RC") == VERSION
    monkeypatch.setattr(unwind_module, "_git", run_git)
    assert _unwind(rc)[0].outcome == "unwound"
    assert throwaway_repo.remote_git("branch", "--list", RC_BRANCH) == ""


@pytest.mark.rule("REL-17")
@pytest.mark.parametrize("remote", ["answers-without-the-branch", "not-in-the-dev-tree"])
def test_an_unwind_goes_on_when_the_remote_has_no_rc_branch_or_the_dev_tree_has_no_such_remote(
    rc, throwaway_repo, remote
):
    if remote == "answers-without-the-branch":
        throwaway_repo.remote_git("branch", "-D", RC_BRANCH)
    else:
        throwaway_repo.git("remote", "remove", "origin")

    outcome, printed = _unwind(rc)

    assert outcome.outcome == "unwound"
    assert f"Remote branch origin/{RC_BRANCH} not found — skipping." in printed
    assert throwaway_repo.git("branch", "--list", RC_BRANCH) == ""


@pytest.mark.rule("REL-12")
def test_an_unwind_clears_the_active_rc_and_keeps_last_released(rc):
    state = str(rc.project_root / "release-state.md")
    before = read_state_field(state, "Last Released")

    _unwind(rc)

    assert read_state_field(state, "Active RC") == "none"
    assert before == "v1.3.0"
    assert read_state_field(state, "Last Released") == before


@pytest.mark.rule("REL-24")
@pytest.mark.parametrize("dry_run", [False, True], ids=["unwind", "dry-run"])
def test_an_unwind_beside_a_release_lock_held_after_the_wait_refuses_with_nothing_changed_and_a_dry_run_goes_on(
    rc, throwaway_repo, tmp_path, monkeypatch, process_holder, dry_run
):
    monkeypatch.setenv("LOCK_WAIT_SECONDS", "0")
    owner = hold_lock(process_holder, tmp_path, release_lock_path(rc.root, rc.project), op="release:demo")
    before = _everything(rc, throwaway_repo)

    if dry_run:
        assert _unwind(rc, dry_run=True, confirm=False)[0].outcome == "planned"
    else:
        with pytest.raises(UnwindRcError) as refusal:
            _unwind(rc)
        assert (refusal.value.error, refusal.value.exit_code) == ("unwind_rc.release_lock_busy", 1)
        assert f"pid={owner.pid}" in refusal.value.text

    assert _everything(rc, throwaway_repo) == before


@pytest.mark.rule("REL-24")
def test_an_unwind_asks_without_the_release_lock_and_unwinds_once_it_has_it(rc, monkeypatch):
    monkeypatch.delenv("LOCK_WAIT_SECONDS", raising=False)
    lock = release_lock_path(rc.root, rc.project)
    lock_while_asked = []

    def answer(question: str) -> str:
        lock_while_asked.append(lock.exists())
        return "yes"

    outcome, _printed = _unwind(rc, confirm=False, prompt=answer)

    assert lock_while_asked == [False]
    assert outcome.outcome == "unwound"
    assert read_state_field(str(rc.project_root / "release-state.md"), "Active RC") == "none"
    assert not lock.exists()


@pytest.mark.rule("REL-28", "REL-17")
def test_an_unwind_goes_on_when_only_the_post_checkout_hook_fails(rc, throwaway_repo, tmp_path):
    log = tmp_path / "hook.log"
    throwaway_repo.post_checkout_hook(log, 3, tmp_path / "hooks")

    outcome, printed = _unwind(rc)

    assert outcome.outcome == "unwound", printed
    assert throwaway_repo.git("symbolic-ref", "--short", "HEAD") == "ai_main"
    assert throwaway_repo.git("branch", "--list", RC_BRANCH) == ""
    assert read_state_field(str(rc.project_root / "release-state.md"), "Active RC") == "none"
    assert log.read_text(encoding="utf-8").strip()
    assert any("post-checkout" in line and "exited 1" in line for line in printed.splitlines())


def _ignored_local_cfg_rc(tmp_path, throwaway_repo, *, halted: bool = True) -> ArchiveSandbox:
    """VERSION open, with an ignored local.cfg of the operator's where main tracks one."""
    throwaway_repo.commit("local.cfg", "shipped\n", "ship a default local.cfg")
    sandbox = configured_rc(tmp_path, throwaway_repo, f"dev_tree_path = {throwaway_repo.tree}")
    if halted:
        (sandbox.project_root / "HALT").write_text("halted\n", encoding="utf-8")
    throwaway_repo.git("rm", "-q", "--cached", "local.cfg")
    throwaway_repo.commit(".gitignore", "local.cfg\n", "each machine keeps its own local.cfg")
    (throwaway_repo.tree / "local.cfg").write_text("host=my-own-machine\n", encoding="utf-8")
    return sandbox


@pytest.mark.rule("REL-35")
def test_an_unwind_keeps_and_names_an_ignored_file_main_tracks_a_file_in_the_place_of(tmp_path, throwaway_repo):
    sandbox = _ignored_local_cfg_rc(tmp_path, throwaway_repo)

    _outcome, printed = _unwind(sandbox)

    (copy,) = [path for path in (throwaway_repo.tree / ".git" / KEPT_FOLDER).rglob("*") if path.is_file()]
    assert copy.read_text(encoding="utf-8") == "host=my-own-machine\n"
    assert shlex.quote(str(copy)) in printed


@pytest.mark.rule("REL-35")
@pytest.mark.parametrize(
    ("version", "halted", "says"),
    [
        pytest.param("0.4", True, "invalid version format: '0.4'", id="malformed-version"),
        pytest.param(VERSION, False, "no HALT file found", id="no-halt"),
    ],
)
def test_an_unwind_refused_before_its_first_git_command_starts_no_process_and_copies_no_ignored_file(
    tmp_path, throwaway_repo, version, halted, says
):
    sandbox = _ignored_local_cfg_rc(tmp_path, throwaway_repo, halted=halted)
    printed: list[str] = []

    with forbid_subprocess() as started, pytest.raises(UnwindRcError) as refusal:
        unwind_rc(
            OpsContext(sandbox.root),
            sandbox.project,
            version,
            confirm=True,
            temp_root=str(sandbox.root.parent / "backups"),
            out=printed.append,
            err=printed.append,
        )

    assert started == []
    assert refusal.value.error == "unwind_rc.refused"
    assert says in refusal.value.text
    assert not (throwaway_repo.tree / ".git" / KEPT_FOLDER).exists()
