"""Tests of team/pgai_agent_kanban/cm/ship.py: what ship-rc leaves in release-state.md."""

from __future__ import annotations

import json
import os
import re
import shlex

import pytest

from pgai_agent_kanban.cm.ignored_files import KEPT_FOLDER
from pgai_agent_kanban.cm.read_state_field import read_state_field
from pgai_agent_kanban.cm.release_lock import release_lock_path
from pgai_agent_kanban.cm.ship import ShipOutcome, ShipRcError, ship_rc
from pgai_agent_kanban.lib.filename_contract import name_for_version
from pgai_agent_kanban.ops.context import OpsContext
from tests.fixtures.archive_sandbox import ArchiveSandbox
from tests.fixtures.configured_rc import configured_rc, record_remote_contacts
from tests.fixtures.repo_wake_lock import hold_lock
from tests.fixtures.route_cli_parity import forbid_subprocess
from tests.fixtures.throwaway_repo import ThrowawayRepo
from tests.unit.shell_harness import run_bash

VERSION = "v1.4.0"
RC_BRANCH = f"ai_rc/{VERSION}"
TAG = f"ai_{VERSION}"
GATE = f"HUMAN-APPROVE-{VERSION}-002"


@pytest.mark.rule("REL-12")
def test_a_shipped_rc_leaves_last_released_at_its_version(tmp_path, throwaway_repo):
    sandbox = ArchiveSandbox(tmp_path, active_rc="v1.4.0", last_released="v1.3.0")
    (sandbox.root / "projects.cfg").write_text(f"[project:{sandbox.project}]\npriority=1\n", encoding="utf-8")
    (sandbox.project_root / "project.cfg").write_text(
        f"[project]\ndev_tree_path = {throwaway_repo.tree}\nbranch_prefix = ai_\npush_to_remote = false\n",
        encoding="utf-8",
    )
    throwaway_repo.git("checkout", "-q", "-b", "ai_rc/v1.4.0")
    throwaway_repo.commit("feature.txt", "feature\n")
    narration: list[str] = []

    outcome = ship_rc(OpsContext(sandbox.root), sandbox.project, "v1.4.0", out=narration.append, err=narration.append)

    assert outcome.outcome == "shipped"
    state = str(sandbox.project_root / "release-state.md")
    assert read_state_field(state, "Active RC") == "none"
    assert read_state_field(state, "Last Released") == "v1.4.0"


def _refs(repo: ThrowawayRepo) -> tuple[str, str, str]:
    """The branch checked out, and every ref here and on the remote with its commit."""
    listing = ("for-each-ref", "--format=%(refname) %(objectname)")
    return repo.git("symbolic-ref", "HEAD"), repo.git(*listing), repo.remote_git(*listing)


def _ship(sandbox: ArchiveSandbox, **options) -> ShipOutcome:
    narration: list[str] = []
    return ship_rc(
        OpsContext(sandbox.root), sandbox.project, VERSION, out=narration.append, err=narration.append, **options
    )


@pytest.mark.rule("REL-11")
@pytest.mark.parametrize("staged", [False, True], ids=["unstaged", "staged"])
def test_a_dirty_tree_is_refused_and_keeps_its_change(tmp_path, throwaway_repo, staged):
    sandbox = configured_rc(tmp_path, throwaway_repo, f"dev_tree_path = {throwaway_repo.tree}")
    changed = throwaway_repo.tree / "base.txt"
    changed.write_text("not committed\n", encoding="utf-8")
    if staged:
        throwaway_repo.git("add", "base.txt")
    before = _refs(throwaway_repo)

    with pytest.raises(ShipRcError) as refusal:
        _ship(sandbox)

    assert refusal.value.exit_code == 1
    assert _refs(throwaway_repo) == before
    assert changed.read_text(encoding="utf-8") == "not committed\n"


@pytest.mark.rule("REL-11")
@pytest.mark.parametrize("where", ["here", "on-the-remote-only"])
def test_an_existing_tag_is_refused_and_neither_it_nor_main_moves(tmp_path, throwaway_repo, where):
    sandbox = configured_rc(tmp_path, throwaway_repo, f"dev_tree_path = {throwaway_repo.tree}")
    main = throwaway_repo.git("rev-parse", "ai_main")
    throwaway_repo.git("tag", TAG, "ai_main")
    if where == "on-the-remote-only":
        throwaway_repo.git("push", "-q", "origin", f"refs/tags/{TAG}")
        throwaway_repo.git("tag", "-d", TAG)
    _head, _local, remote_before = _refs(throwaway_repo)

    with pytest.raises(ShipRcError) as refusal:
        _ship(sandbox)

    assert refusal.value.exit_code == 1
    assert throwaway_repo.git("rev-parse", f"refs/tags/{TAG}", "ai_main").split() == [main, main]
    assert _refs(throwaway_repo)[2] == remote_before


@pytest.mark.rule("REL-11")
def test_a_ship_pushes_main_and_only_its_own_tag(tmp_path, throwaway_repo):
    throwaway_repo.git("tag", "ai_v1.9.0")  # another release lane's tag, not published yet
    sandbox = configured_rc(tmp_path, throwaway_repo, f"dev_tree_path = {throwaway_repo.tree}")

    _ship(sandbox)

    assert throwaway_repo.remote_git("tag", "--list") == TAG
    shipped = throwaway_repo.git("rev-parse", TAG)
    assert throwaway_repo.remote_git("rev-parse", TAG, "ai_main").split() == [shipped, shipped]


@pytest.mark.rule("REL-33")
@pytest.mark.parametrize("rc", ["equal-to-main", "changes-a-file"])
def test_an_rc_ships_on_a_release_commit_of_its_own_also_when_its_files_equal_main(tmp_path, throwaway_repo, rc):
    sandbox = configured_rc(tmp_path, throwaway_repo, f"dev_tree_path = {throwaway_repo.tree}")
    main = throwaway_repo.git("rev-parse", "ai_main")
    if rc == "equal-to-main":
        throwaway_repo.git("reset", "-q", "--hard", "ai_main")
        throwaway_repo.git("push", "-q", "-f", "origin", RC_BRANCH)
    files = throwaway_repo.git("ls-tree", "-r", "--name-only", RC_BRANCH)

    assert _ship(sandbox).outcome == "shipped"

    assert throwaway_repo.git("log", "-1", "--format=%s%n%P", TAG).split("\n") == [f"Release {VERSION}", main]
    assert throwaway_repo.git("rev-parse", "ai_main") == throwaway_repo.git("rev-parse", TAG)
    assert throwaway_repo.git("ls-tree", "-r", "--name-only", "ai_main") == files


@pytest.mark.rule("REL-33", "REL-23")
@pytest.mark.parametrize("remote_main", ["none-yet", "one-commit-ahead"])
def test_a_ship_takes_in_the_remotes_main_and_skips_the_merge_in_one_line_when_it_has_none_yet(
    tmp_path, throwaway_repo, remote_main
):
    sandbox = configured_rc(tmp_path, throwaway_repo, f"dev_tree_path = {throwaway_repo.tree}")
    theirs = None
    if remote_main == "none-yet":
        throwaway_repo.remote_git("symbolic-ref", "HEAD", "refs/heads/other")
        throwaway_repo.remote_git("update-ref", "-d", "refs/heads/ai_main")
        throwaway_repo.git("update-ref", "-d", "refs/remotes/origin/ai_main")
    else:
        theirs = throwaway_repo.commit_on_remote("theirs.txt", "hello\n", "colleague: theirs")
        throwaway_repo.git("checkout", "-q", RC_BRANCH)
        throwaway_repo.git("merge", "-q", "--no-edit", "origin/ai_main")
        throwaway_repo.git("push", "-q", "origin", RC_BRANCH)
    narration: list[str] = []

    outcome = ship_rc(OpsContext(sandbox.root), sandbox.project, VERSION, out=narration.append, err=narration.append)

    assert outcome.outcome == "shipped"
    skipped = [line for line in "".join(narration).splitlines() if "skipping the merge" in line]
    assert skipped == (
        ["[Step 3] origin has no ai_main yet — skipping the merge of origin/ai_main."] if theirs is None else []
    )
    released = throwaway_repo.git("rev-parse", TAG)
    assert throwaway_repo.remote_git("rev-parse", "ai_main", TAG).split() == [released, released]
    if theirs is not None:
        assert throwaway_repo.git("merge-base", "--is-ancestor", theirs, TAG) == ""


@pytest.mark.rule("REL-33", "REL-11")
@pytest.mark.parametrize("change", ["time-only", "content"])
def test_only_a_changed_tracked_file_makes_the_tree_dirty(tmp_path, throwaway_repo, change):
    sandbox = configured_rc(tmp_path, throwaway_repo, f"dev_tree_path = {throwaway_repo.tree}")
    touched = throwaway_repo.tree / "feature.txt"
    if change == "content":
        touched.write_text("feature\nnot committed\n", encoding="utf-8")
    os.utime(touched, (978307200, 978307200))
    narration: list[str] = []

    def ship() -> ShipOutcome:
        return ship_rc(OpsContext(sandbox.root), sandbox.project, VERSION, out=narration.append, err=narration.append)

    if change == "time-only":
        assert ship().outcome == "shipped"
        return
    with pytest.raises(ShipRcError):
        ship()
    said = "".join(narration)
    assert "working tree is dirty" in said
    assert " M feature.txt" in said.splitlines()
    assert touched.read_text(encoding="utf-8") == "feature\nnot committed\n"


@pytest.mark.rule("REL-23", "REL-05")
def test_a_remote_main_that_moved_while_the_rc_was_open_is_merged_and_stops_the_ship_with_main_pushable(
    tmp_path, throwaway_repo
):
    ours = throwaway_repo.commit("unpushed.txt", "ours\n", "a commit the remote refused")
    sandbox = configured_rc(tmp_path, throwaway_repo, f"dev_tree_path = {throwaway_repo.tree}")
    theirs = throwaway_repo.commit_on_remote("theirs.txt", "hello\n", "colleague: theirs")

    with pytest.raises(ShipRcError) as refusal:
        _ship(sandbox)

    assert refusal.value.error == "ship_rc.fidelity_divergence"
    head = throwaway_repo.git("log", "-1", "--format=%s%n%P", "ai_main").split("\n")
    assert head == ["Merge origin/ai_main into ai_main", f"{ours} {theirs}"]
    assert throwaway_repo.remote_git("tag", "--list") == ""
    throwaway_repo.git("push", "-q", "origin", "ai_main")
    assert throwaway_repo.remote_git("rev-parse", "ai_main") == throwaway_repo.git("rev-parse", "ai_main")


@pytest.mark.rule("REL-18")
def test_a_ship_that_tagged_but_could_not_push_is_finished_by_running_it_again(tmp_path, throwaway_repo):
    sandbox = configured_rc(tmp_path, throwaway_repo, f"dev_tree_path = {throwaway_repo.tree}")
    refuse = throwaway_repo.remote / "hooks" / "pre-receive"
    refuse.parent.mkdir(exist_ok=True)
    refuse.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    refuse.chmod(0o755)
    with pytest.raises(ShipRcError):
        _ship(sandbox)
    tagged = throwaway_repo.git("rev-parse", TAG)
    assert throwaway_repo.remote_git("tag", "--list") == ""
    refuse.unlink()

    outcome = _ship(sandbox)

    assert outcome.outcome == "shipped"
    released = throwaway_repo.git("rev-parse", TAG, "ai_main").split()
    assert released == [tagged, tagged]
    assert throwaway_repo.remote_git("rev-parse", TAG, "ai_main").split() == released
    _head, local, remote = _refs(throwaway_repo)
    assert RC_BRANCH not in local + remote
    state = str(sandbox.project_root / "release-state.md")
    assert read_state_field(state, "Active RC") == "none"
    assert read_state_field(state, "Last Released") == VERSION


@pytest.mark.rule("REL-10")
@pytest.mark.parametrize(
    ("project", "contacts"),
    [
        pytest.param("resolved", True, id="resolved-project-pushes"),
        pytest.param("opted-out", False, id="opted-out"),
        pytest.param("no-dev-tree-repo-root-given", False, id="unresolved-with-a-repository-given"),
        pytest.param("no-dev-tree-variable-inherited", False, id="unresolved-with-an-inherited-dev-tree"),
    ],
)
def test_only_a_resolved_project_that_did_not_opt_out_contacts_the_remote_to_ship(
    tmp_path, throwaway_repo, recording_shims, monkeypatch, project, contacts
):
    lines = [] if project.startswith("no-dev-tree") else [f"dev_tree_path = {throwaway_repo.tree}"]
    if project == "opted-out":
        lines.append("push_to_remote = false")
    if project == "no-dev-tree-variable-inherited":
        monkeypatch.setenv("PGAI_DEV_TREE_PATH", str(throwaway_repo.tree))
    options = {"repo_root": str(throwaway_repo.tree)} if project == "no-dev-tree-repo-root-given" else {}
    sandbox = configured_rc(tmp_path, throwaway_repo, *lines)
    record_remote_contacts(recording_shims, throwaway_repo)

    outcome = _ship(sandbox, **options)

    assert outcome.outcome == "shipped"
    assert throwaway_repo.git("tag", "--list") == TAG
    assert bool(recording_shims.calls) == contacts


@pytest.mark.rule("INTAKE-08")
def test_a_ship_closes_the_requirements_file_that_was_renamed_to_its_version(tmp_path, throwaway_repo):
    sandbox = configured_rc(
        tmp_path, throwaway_repo, f"dev_tree_path = {throwaway_repo.tree}", "push_to_remote = false"
    )
    written = sandbox.add_requirement("v1.9.0", "running", slug="big-feature", target_version=VERSION)
    renamed = written.rename(written.with_name(name_for_version(written.name, VERSION)))
    unrelated = sandbox.add_requirement("v1.9.0", "running", slug="other-feature")

    _ship(sandbox)

    assert [read_state_field(str(path), "Status") for path in (renamed, unrelated)] == ["done", "running"]


def _changed_files(before: dict, after: dict) -> set[str]:
    return {name for name in before.keys() | after.keys() if before.get(name) != after.get(name)}


@pytest.mark.rule("SHIP-13")
@pytest.mark.parametrize(
    ("state", "key"),
    [
        pytest.param("WAITING", "cm-release.approval-gate-not-done", id="undecided"),
        pytest.param("WONT-DO", "cm-release.approval-gate-not-done", id="rejected"),
        pytest.param(
            "DONE",
            "cm-release.approval-gate-unreadable",
            id="unreadable",
            marks=pytest.mark.skipif(os.geteuid() == 0, reason="root can read a folder whatever its mode"),
        ),
    ],
)
def test_an_rc_whose_gate_is_not_done_or_not_readable_is_refused_before_any_change(
    tmp_path, throwaway_repo, state, key
):
    sandbox = configured_rc(tmp_path, throwaway_repo, f"dev_tree_path = {throwaway_repo.tree}")
    tasks = sandbox.add_task(GATE, state, release_version=VERSION).parent
    if key.endswith("unreadable"):
        tasks.chmod(0)
    refs, files = _refs(throwaway_repo), sandbox.snapshot()

    try:
        with pytest.raises(ShipRcError) as refusal:
            _ship(sandbox)
        after = sandbox.snapshot()
    finally:
        tasks.chmod(0o755)

    assert (refusal.value.error, refusal.value.exit_code) == (key, 1)
    assert _refs(throwaway_repo) == refs
    # Only the record of the refusal itself is written.
    assert _changed_files(files, after) <= {f"projects/{sandbox.project}/refusal-ledger.md"}


@pytest.mark.rule("SHIP-13")
def test_an_rc_whose_gate_is_done_ships(tmp_path, throwaway_repo):
    sandbox = configured_rc(
        tmp_path, throwaway_repo, f"dev_tree_path = {throwaway_repo.tree}", "push_to_remote = false"
    )
    sandbox.add_task(GATE, "DONE", release_version=VERSION)

    assert _ship(sandbox).outcome == "shipped"
    assert throwaway_repo.git("tag", "--list") == TAG


@pytest.mark.rule("REL-12")
def test_a_ship_never_lowers_a_higher_last_released(tmp_path, throwaway_repo):
    sandbox = configured_rc(
        tmp_path, throwaway_repo, f"dev_tree_path = {throwaway_repo.tree}", "push_to_remote = false"
    )
    sandbox.set_release_state(VERSION, "v1.10.0")

    _ship(sandbox)

    state = str(sandbox.project_root / "release-state.md")
    assert read_state_field(state, "Active RC") == "none"
    assert read_state_field(state, "Last Released") == "v1.10.0"


@pytest.mark.rule("REL-12")
def test_a_ship_closes_the_record_of_the_rc(tmp_path, throwaway_repo):
    sandbox = configured_rc(
        tmp_path, throwaway_repo, f"dev_tree_path = {throwaway_repo.tree}", "push_to_remote = false"
    )
    path = sandbox.project_root / "release-state" / f"{VERSION}.json"
    path.parent.mkdir()
    opened = {"rc": VERSION, "attempt": 2, "closed_at": None, "outcome": "in_progress"}
    path.write_text(json.dumps(opened), encoding="utf-8")

    _ship(sandbox)

    record = json.loads(path.read_text(encoding="utf-8"))
    assert (record["rc"], record["attempt"], record["outcome"]) == (VERSION, 2, "shipped")
    assert record["closed_at"]


def _ship_stopped_before_the_release_state(sandbox: ArchiveSandbox) -> None:
    """Ship, then put back the release-state.md of before: what a kill just ahead of that write leaves."""
    state = sandbox.project_root / "release-state.md"
    before = state.read_text(encoding="utf-8")
    _ship(sandbox)
    state.write_text(before, encoding="utf-8")


@pytest.mark.rule("REL-18")
def test_a_ship_stopped_after_its_rc_branch_was_deleted_is_finished_by_running_it_again(tmp_path, throwaway_repo):
    sandbox = configured_rc(tmp_path, throwaway_repo, f"dev_tree_path = {throwaway_repo.tree}")
    _ship_stopped_before_the_release_state(sandbox)
    refs = _refs(throwaway_repo)
    assert RC_BRANCH not in refs[1] + refs[2]

    outcome = _ship(sandbox)

    assert outcome.outcome == "shipped"
    assert _refs(throwaway_repo) == refs
    state = str(sandbox.project_root / "release-state.md")
    assert read_state_field(state, "Active RC") == "none"
    assert read_state_field(state, "Last Released") == VERSION


@pytest.mark.rule("REL-10", "REL-18")
def test_finishing_a_ship_of_a_project_that_opted_out_contacts_no_remote(tmp_path, throwaway_repo, recording_shims):
    sandbox = configured_rc(
        tmp_path, throwaway_repo, f"dev_tree_path = {throwaway_repo.tree}", "push_to_remote = false"
    )
    throwaway_repo.git("push", "-q", "origin", "--delete", RC_BRANCH)
    _ship_stopped_before_the_release_state(sandbox)
    record_remote_contacts(recording_shims, throwaway_repo)

    outcome = _ship(sandbox)

    assert outcome.outcome == "shipped"
    assert recording_shims.calls == []


@pytest.mark.rule("REL-24")
@pytest.mark.parametrize("dry_run", [False, True], ids=["ship", "dry-run"])
def test_a_ship_beside_a_release_lock_held_after_the_wait_refuses_with_nothing_changed_and_a_dry_run_goes_on(
    tmp_path, throwaway_repo, monkeypatch, process_holder, dry_run
):
    monkeypatch.setenv("LOCK_WAIT_SECONDS", "0")
    sandbox = configured_rc(tmp_path, throwaway_repo, f"dev_tree_path = {throwaway_repo.tree}")
    owner = hold_lock(process_holder, tmp_path, release_lock_path(sandbox.root, sandbox.project), op="release:demo")
    before = (_refs(throwaway_repo), sandbox.snapshot())

    if dry_run:
        assert _ship(sandbox, dry_run=True).outcome == "planned"
    else:
        with pytest.raises(ShipRcError) as refusal:
            _ship(sandbox)
        assert refusal.value.error == "ship_rc.release_lock_busy"
        assert f"pid={owner.pid}" in refusal.value.text

    assert (_refs(throwaway_repo), sandbox.snapshot()) == before


@pytest.mark.rule("REL-28")
@pytest.mark.parametrize(
    ("in_hooks_path", "status"),
    [pytest.param(False, 1, id="git-hooks-folder"), pytest.param(True, 3, id="core-hooks-path")],
)
def test_a_ship_goes_on_when_only_the_post_checkout_hook_fails(tmp_path, throwaway_repo, in_hooks_path, status):
    sandbox = configured_rc(tmp_path, throwaway_repo, f"dev_tree_path = {throwaway_repo.tree}")
    log = tmp_path / "hook.log"
    throwaway_repo.post_checkout_hook(log, status, tmp_path / "hooks" if in_hooks_path else None)
    narration: list[str] = []

    outcome = ship_rc(OpsContext(sandbox.root), sandbox.project, VERSION, out=narration.append, err=narration.append)

    assert outcome.outcome == "shipped", "".join(narration)
    shipped = throwaway_repo.git("rev-parse", TAG)
    assert throwaway_repo.remote_git("rev-parse", TAG, "ai_main").split() == [shipped, shipped]
    assert throwaway_repo.git("symbolic-ref", "--short", "HEAD") == "ai_main"
    assert log.read_text(encoding="utf-8").strip()
    assert any("post-checkout" in line and "exited 1" in line for line in "".join(narration).splitlines())


@pytest.mark.rule("REL-09")
@pytest.mark.parametrize("phase", ["pre-squash", "pre-tag"])
def test_a_failed_in_repo_hook_names_its_repository_path_and_the_commit_on_the_rc_and_the_fix_ships(
    tmp_path, throwaway_repo, phase
):
    sandbox = configured_rc(
        tmp_path, throwaway_repo, f"dev_tree_path = {throwaway_repo.tree}", "[hooks]", "allow_in_repo_hooks = true"
    )
    in_repo = f".pgai/hooks/cm-release-{phase}.sh"
    hook = throwaway_repo.tree / in_repo
    hook.parent.mkdir(parents=True)
    hook.write_text("#!/bin/bash\nexit 3\n", encoding="utf-8")
    hook.chmod(0o755)
    throwaway_repo.git("add", "--", in_repo)
    throwaway_repo.git("commit", "-q", "-m", "add the hook")
    throwaway_repo.git("push", "-q", "origin", RC_BRANCH)

    with pytest.raises(ShipRcError) as stop:
        _ship(sandbox)

    assert stop.value.error == ("ship-rc.pre-squash-hook-failed" if phase == "pre-squash" else "ship_rc.hook_failed")
    (remedy,) = [line.partition("remedy:")[2] for line in stop.value.text.splitlines() if "remedy:" in line]
    for name in (in_repo, RC_BRANCH, str(throwaway_repo.tree), "commit"):
        assert name in remedy, remedy
    assert "cm-release-hook" not in remedy and "<" not in remedy, remedy

    # The printed checkout and commit, run as printed around a fix, land it where the next ship reads it.
    assert run_bash(tmp_path, re.search(r"git -C \S+ checkout \S+", remedy).group(0)).returncode == 0
    hook.write_text("#!/bin/bash\nexit 0\n", encoding="utf-8")
    assert run_bash(tmp_path, re.search(r"git -C \S+ commit -m '[^']*' -- \S+", remedy).group(0)).returncode == 0
    throwaway_repo.git("push", "-q", "origin", RC_BRANCH)
    assert _ship(sandbox).outcome == "shipped"


def _rc_shipping_a_local_cfg(tmp_path, throwaway_repo, *cfg_lines: str) -> ArchiveSandbox:
    """VERSION open on a local-only project, its RC tracking a local.cfg where main has the operator's ignored one."""
    throwaway_repo.commit(".gitignore", "local.cfg\n", "each machine keeps its own local.cfg")
    sandbox = configured_rc(
        tmp_path, throwaway_repo, f"dev_tree_path = {throwaway_repo.tree}", "push_to_remote = false", *cfg_lines
    )
    throwaway_repo.commit(".gitignore", "", "ship a default local.cfg")
    throwaway_repo.commit("local.cfg", "shipped\n", "ship a default local.cfg")
    throwaway_repo.git("checkout", "-q", "ai_main")
    (throwaway_repo.tree / "local.cfg").write_text("host=my-own-machine\n", encoding="utf-8")
    return sandbox


@pytest.mark.rule("REL-35")
def test_a_ship_keeps_and_names_an_ignored_file_the_rc_ships_a_file_in_the_place_of(tmp_path, throwaway_repo):
    sandbox = _rc_shipping_a_local_cfg(tmp_path, throwaway_repo)
    narration: list[str] = []

    ship_rc(OpsContext(sandbox.root), sandbox.project, VERSION, out=narration.append, err=narration.append)

    (copy,) = [path for path in (throwaway_repo.tree / ".git" / KEPT_FOLDER).rglob("*") if path.is_file()]
    assert copy.read_text(encoding="utf-8") == "host=my-own-machine\n"
    assert shlex.quote(str(copy)) in "".join(narration)


@pytest.mark.rule("REL-35")
@pytest.mark.parametrize(
    ("version", "cfg_lines", "error", "says"),
    [
        pytest.param("v9.9.9", (), "ship_rc.active_rc_mismatch", f"names {VERSION} as the Active RC", id="not-the-rc"),
        pytest.param(
            VERSION, ("git_remote_name = -bad",), "git_remote_name.invalid", "-bad", id="invalid-remote-name"
        ),
    ],
)
def test_a_ship_refused_before_its_first_git_command_starts_no_process_and_copies_no_ignored_file(
    tmp_path, throwaway_repo, version, cfg_lines, error, says
):
    sandbox = _rc_shipping_a_local_cfg(tmp_path, throwaway_repo, *cfg_lines)
    narration: list[str] = []

    with forbid_subprocess() as started, pytest.raises(ShipRcError) as refusal:
        ship_rc(OpsContext(sandbox.root), sandbox.project, version, out=narration.append, err=narration.append)

    assert started == []
    assert refusal.value.error == error
    assert says in refusal.value.text
    assert not (throwaway_repo.tree / ".git" / KEPT_FOLDER).exists()


@pytest.mark.rule("REL-37")
def test_a_ship_with_a_pre_squash_hook_detaches_a_worktree_on_the_rc_branch_first(tmp_path, throwaway_repo):
    sandbox = configured_rc(tmp_path, throwaway_repo, f"dev_tree_path = {throwaway_repo.tree}")
    hook = sandbox.project_root / "hooks" / "cm-release-pre-squash.sh"
    hook.parent.mkdir(parents=True, exist_ok=True)
    hook.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    hook.chmod(0o755)
    throwaway_repo.git("checkout", "-q", "ai_main")
    worktree = tmp_path / "look"
    throwaway_repo.git("worktree", "add", "-q", str(worktree), RC_BRANCH)
    (worktree / "unsaved.txt").write_text("note\n", encoding="utf-8")
    narration: list[str] = []

    outcome = ship_rc(OpsContext(sandbox.root), sandbox.project, VERSION, out=narration.append, err=narration.append)

    said = "".join(narration)
    assert outcome.outcome == "shipped", said
    assert throwaway_repo.remote_git("tag", "--list") == TAG
    assert said.count(f"[Step 3b] Detached the worktree at {worktree} from {RC_BRANCH}") == 1, said
    assert throwaway_repo.git("-C", str(worktree), "branch", "--show-current") == ""
    assert (worktree / "unsaved.txt").read_text(encoding="utf-8") == "note\n"
