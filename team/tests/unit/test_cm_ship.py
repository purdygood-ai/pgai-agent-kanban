"""
test_cm_ship.py — Unit tests for pgai_agent_kanban.cm.ship: the one
implementation behind team/scripts/ship-rc.sh and POST /operations/ship-rc.

Coverage:

  1. Refusals decided before any process starts: a malformed version, an
     unregistered project, a branch prefix that cannot name a branch. Each
     names its machine key and exit code 1.
  2. A dry run prints the plan and runs no git command; it reports the
     approval gate's state (none, DONE, not DONE) and refuses nothing. The
     approval gate: an RC whose current open's HUMAN-APPROVE task is pending
     or WONT-DO is refused with cm/release.sh's key and message (and a
     remedy that re-runs ship-rc.sh, or only cancels a rejected RC) after
     the read-only repository probes and before any git step, recorded in
     the refusal ledger; once the gate is DONE the same ship goes ahead.
  3. ``push_to_remote = false`` keeps every git command away from origin
     (no ls-remote, fetch, fast-forward from origin or push), while the
     default sends each of them -- the same ship, two policies. A project
     the shared push resolver cannot resolve (no project.cfg, no
     projects.cfg registration, or a project.cfg without dev_tree_path
     while PGAI_DEV_TREE_PATH or a repository override names a repository)
     ships locally the same way, after one skipped-unresolved-project line
     naming the missing piece.
  4. A failing git step stops the ship at that step: nothing after it runs.
  5. The post-ship reset: only the RC headings release-state.md carries
     become ``none``; Last Released rises to the shipped version and never
     falls; every appended block is kept; a missing file or a failed write
     is a warning, never a failed ship. A HALT-AFTER the RC close satisfies
     is spent (promoted to HALT) at either scope, project scope first; an
     unsatisfied one is left armed. The release's bundle is then closed as
     cm/release.sh closes it (Steps 13c and 16b, run on the same fixture
     and compared): the bundle and each claimed bug read done, the bug
     with ## Fixed In set, an unclaimed bug stays running, and discovery's
     stuck-bundle reader no longer names the shipped bundle while it still
     names a stranded one; no requirements file is nothing to promote, and
     a failing helper is a warning.
  6. The hook phases: a hook's merged output is prefixed line by line (a
     last line without a newline stays without one), a hook with no
     interpreter line runs as a bash script, a failing post-tag hook is a
     warning, a failing pre-tag hook stops the ship, and a failing
     pre-squash hook is a HALT recorded in the refusal ledger.
  7. The CLI entry: a refusal's text and exit code reach stderr and the
     process status.
  8. The rollback before the tag, on real scratch repositories of a
     push_to_remote = false project (no remote at all): a fidelity
     divergence, a failing pre-tag hook, a content conflict in the squash,
     and a SIGTERM to the CLI while the pre-tag hook runs (sent once the
     hook has written its marker) each leave main at its pre-ship commit
     with a clean index, no merge in progress and no tag, and say so; a
     successful ship is not rolled back, and the stop-signal handlers in
     place before the ship are back after it either way.

Outside section 8, git is replaced in process (``cancel._run_git``, which ship_rc's git steps
call) and hook resolution with a stub, so no repository is needed and
nothing reaches a remote; the end-to-end runs on real sandbox repositories,
compared with the recorded pre-port behaviour, are
tests/integration/test_cm_ship_rc.py. Every kanban root is a throwaway
directory under tmp_path.
"""

from __future__ import annotations

import os
import pathlib
import signal
import subprocess
import sys
import time

import pytest

_TEAM_DIR = pathlib.Path(__file__).resolve().parents[2]
if str(_TEAM_DIR) not in sys.path:
    sys.path.insert(0, str(_TEAM_DIR))

from pgai_agent_kanban.cm import approval_gate, cancel, ship, write_rc_state  # noqa: E402
from pgai_agent_kanban.lib.error_contract import parse_error_contract  # noqa: E402
from pgai_agent_kanban.ops.context import OpsContext  # noqa: E402

_PROJECT = "ship-unit"
_VERSION = "v2.1.0"
_RC = f"rc/{_VERSION}"
_STATE = (
    "# Release State\n\n## Active RC\n{active}\n\n## RC Opened At\n2026-01-01T00:00:00+00:00\n\n"
    "{opened_by}## Last Released\nv2.0.3\n\n"
    "## Operator Override\n- kept as written\n"
)
_OPENED_BY = "## RC Opened By Task\nCM-20260101-000-open\n\n"
_MAIN_SHA = "0123456789abcdef0123456789abcdef01234567"


class FakeGit:
    """Stands in for ``cancel._run_git``: every call succeeds unless named in *fail*, and is recorded."""

    def __init__(self, fail: str | None = None) -> None:
        self.fail = fail
        self.calls: list[tuple[str, ...]] = []

    def __call__(self, repo, args):
        args = tuple(args)
        self.calls.append(args)
        if self.fail and args and args[0] == self.fail:
            return subprocess.CompletedProcess(args, 1, "", f"fatal: {self.fail} refused\n")
        if args[0] == "rev-parse" and f"refs/tags/{_VERSION}" in args:
            return subprocess.CompletedProcess(args, 1, "", "")
        if args == ("rev-parse", "--verify", "HEAD"):
            return subprocess.CompletedProcess(args, 0, f"{_MAIN_SHA}\n", "")
        if args[:2] == ("status", "--porcelain"):
            return subprocess.CompletedProcess(args, 0, "", "")
        return subprocess.CompletedProcess(args, 0, "", "")

    def origin_calls(self) -> list[tuple[str, ...]]:
        return [
            call
            for call in self.calls
            if call[0] in ("fetch", "push", "ls-remote") or any(arg.startswith("origin/") for arg in call)
        ]


@pytest.fixture
def fake_git(monkeypatch: pytest.MonkeyPatch) -> FakeGit:
    git = FakeGit()
    monkeypatch.setattr(cancel, "_run_git", git)
    return git


@pytest.fixture
def no_hooks(monkeypatch: pytest.MonkeyPatch) -> list:
    """Every phase resolves to "none configured"; the phases asked for are recorded."""
    phases: list = []

    def _none(release, phase, say_raw, warn_raw):
        phases.append(phase)
        say_raw(f"{phase} hook: none configured\n")
        return None, True

    monkeypatch.setattr(ship, "_resolve_hook", _none)
    return phases


def _seed(
    tmp_path: pathlib.Path,
    *,
    push: str | None = None,
    prefix: str = "",
    state: str | None = _STATE.format(active=_VERSION, opened_by=_OPENED_BY),
) -> OpsContext:
    """A kanban root with one project in the middle of RC _VERSION."""
    root = tmp_path / "root"
    proj = root / "projects" / _PROJECT
    proj.mkdir(parents=True)
    (root / "projects.cfg").write_text(f"[project:{_PROJECT}]\npriority=1\n", encoding="utf-8")
    cfg = f"[project]\nproject_name = {_PROJECT}\ndev_tree_path = {tmp_path / 'repo'}\nbranch_prefix = {prefix}\n"
    if push is not None:
        cfg += f"push_to_remote = {push}\n"
    (proj / "project.cfg").write_text(cfg, encoding="utf-8")
    if state is not None:
        (proj / "release-state.md").write_text(state, encoding="utf-8")
    (tmp_path / "repo").mkdir()
    return OpsContext(kanban_root=root)


def _ship(ctx: OpsContext, project: str = _PROJECT, version: str = _VERSION, **kwargs):
    out: list[str] = []
    err: list[str] = []
    try:
        outcome = ship.ship_rc(ctx, project, version, out=out.append, err=err.append, **kwargs)
    except ship.ShipRcError as exc:
        return exc, "".join(out), "".join(err)
    return outcome, "".join(out), "".join(err)


# ---------------------------------------------------------------------------
# 1. Refusals before any process
# ---------------------------------------------------------------------------


def test_malformed_version_refuses_before_any_process(tmp_path: pathlib.Path) -> None:
    ctx = _seed(tmp_path)
    with pytest.MonkeyPatch.context() as mp:

        def _forbidden(*args, **kwargs):
            raise AssertionError(f"no process may start: {args!r}")

        mp.setattr(subprocess, "run", _forbidden)
        mp.setattr(subprocess, "Popen", _forbidden)
        result, out, err = _ship(ctx, version="2.1")
    assert isinstance(result, ship.ShipRcError)
    assert (result.error, result.exit_code) == ("ship_rc.refused", 1)
    assert result.text == "ERROR: invalid version format: '2.1'\nExpected format: vX.Y.Z (e.g. v0.5.0)\n"
    assert out == err == ""


def test_unregistered_project_prints_the_resolver_block(tmp_path: pathlib.Path, fake_git: FakeGit) -> None:
    ctx = _seed(tmp_path)
    result, out, _err = _ship(ctx, project="no-such-project")
    assert isinstance(result, ship.ShipRcError)
    assert result.error == "project_resolve.not_found"
    assert parse_error_contract(result.text.split("\n\nERROR:")[0])["error"] == "project_resolve.not_found"
    assert result.text.endswith(
        "\n\nERROR: project context is required.\n"
        "  Pass --project <name>, or set PGAI_PROJECT_NAME=<name> in the environment.\n"
    )
    assert out == "" and fake_git.calls == []


def test_unusable_branch_prefix_refuses(tmp_path: pathlib.Path, fake_git: FakeGit) -> None:
    ctx = _seed(tmp_path, prefix="bad prefix")
    result, out, _err = _ship(ctx)
    assert isinstance(result, ship.ShipRcError)
    assert result.error == "ship_rc.refused"
    assert "invalid branch_prefix 'bad prefix'" in result.text
    assert out == "" and fake_git.calls == []


# ---------------------------------------------------------------------------
# 2. Dry run
# ---------------------------------------------------------------------------


def test_dry_run_prints_the_plan_and_runs_no_git(tmp_path: pathlib.Path, fake_git: FakeGit) -> None:
    ctx = _seed(tmp_path, prefix="ai_")
    outcome, out, err = _ship(ctx, project="ship", dry_run=True)
    assert outcome == ship.ShipOutcome(_PROJECT, _VERSION, f"ai_{_RC}", "ai_main", f"ai_{_VERSION}", "planned")
    assert out == (
        "ship-rc dry-run: no git operations will be performed.\n"
        f"  Project:   {_PROJECT}\n  Version:   {_VERSION}\n  RC branch: ai_{_RC}\n"
        f"  Main:      ai_main\n  Tag:       ai_{_VERSION}\n"
        f"  Approval gate: none holds {_VERSION} (its current open has none)\n"
        "  (dry-run: exiting before any git step)\n"
    )
    assert err == "" and fake_git.calls == []


# The approval gate of the seeded RC's current open (its RC Opened By Task).
_GATE_ID = f"HUMAN-APPROVE-{_VERSION}-002"
# The probes ship_rc makes before its approval-gate step; none changes anything.
_PROBES = [
    ("rev-parse", "--git-dir"),
    ("diff-index", "--quiet", "HEAD", "--"),
    ("rev-parse", "--verify", f"refs/tags/{_VERSION}"),
]


def _gate(ctx: OpsContext, state: str) -> pathlib.Path:
    folder = ctx.project_root(_PROJECT) / "tasks" / _GATE_ID
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "README.md").write_text(
        f"# Task\n\n## Task ID\n{_GATE_ID}\n\n## RC Open Task\nCM-20260101-000-open\n", encoding="utf-8"
    )
    (folder / "status.md").write_text(f"# Status\n\n## State\n{state}\n", encoding="utf-8")
    return folder


@pytest.mark.parametrize(
    ("state", "line"),
    [
        ("BACKLOG", f"not DONE ({_GATE_ID}:BACKLOG); a ship would be refused"),
        ("WONT-DO", f"not DONE ({_GATE_ID}:WONT-DO); a ship would be refused"),
        ("DONE", f"DONE ({_GATE_ID})"),
    ],
)
def test_dry_run_reports_the_approval_gate_and_refuses_nothing(
    tmp_path: pathlib.Path, fake_git: FakeGit, state: str, line: str
) -> None:
    ctx = _seed(tmp_path)
    _gate(ctx, state)
    outcome, out, _err = _ship(ctx, dry_run=True)
    assert isinstance(outcome, ship.ShipOutcome) and outcome.outcome == "planned"
    assert f"  Approval gate: {line}\n" in out
    assert fake_git.calls == []


@pytest.mark.parametrize("state", ["BACKLOG", "WONT-DO"])
def test_a_gate_not_done_refuses_with_the_release_refusal_before_any_git_step(
    tmp_path: pathlib.Path, fake_git: FakeGit, no_hooks: list, state: str
) -> None:
    ctx = _seed(tmp_path, push="false")
    _gate(ctx, state)
    result, out, _err = _ship(ctx)
    assert isinstance(result, ship.ShipRcError)
    assert (result.error, result.exit_code) == ("cm-release.approval-gate-not-done", 1)
    block = parse_error_contract(result.text)
    root = ctx.kanban_root
    expected = approval_gate.gate_refusal(
        approval_gate.ApprovalGateCheck(gates=[(_GATE_ID, state)]),
        _VERSION,
        _RC,
        "main",
        kanban_root=root,
        project=_PROJECT,
        after_approval=f"re-run {root}/scripts/ship-rc.sh --project {_PROJECT} --key {_VERSION}",
    )
    assert (block["error"], block["message"], block["remedy"]) == expected
    assert f"{_GATE_ID}:{state}" in block["message"]
    assert f"{root}/scripts/cm/cancel-rc.sh --project {_PROJECT} --key {_VERSION}" in block["remedy"]
    assert ("close.sh" in block["remedy"]) == (state != "WONT-DO")
    assert ("ship-rc.sh --project" in block["remedy"]) == (state != "WONT-DO")
    assert f"[Pre-flight] Checking {_VERSION}'s approval gate...\n" in out
    assert fake_git.calls == _PROBES
    assert no_hooks == []
    ledger = (ctx.project_root(_PROJECT) / "refusal-ledger.md").read_text(encoding="utf-8")
    assert "- Error: cm-release.approval-gate-not-done" in ledger


def test_a_done_gate_lets_the_same_ship_go_ahead(tmp_path: pathlib.Path, fake_git: FakeGit, no_hooks: list) -> None:
    ctx = _seed(tmp_path, push="false")
    gate = _gate(ctx, "BACKLOG")
    refused, _out, _err = _ship(ctx)
    assert isinstance(refused, ship.ShipRcError)
    (gate / "status.md").write_text("# Status\n\n## State\nDONE\n", encoding="utf-8")
    outcome, out, _err = _ship(ctx)
    assert isinstance(outcome, ship.ShipOutcome) and outcome.outcome == "shipped", outcome
    assert f"  Approval gate DONE: {_GATE_ID}\n" in out
    assert ("tag", _VERSION) in fake_git.calls


def test_an_rc_with_no_gate_ships_with_one_narrated_line(
    tmp_path: pathlib.Path, fake_git: FakeGit, no_hooks: list
) -> None:
    ctx = _seed(tmp_path, push="false")
    outcome, out, _err = _ship(ctx)
    assert isinstance(outcome, ship.ShipOutcome) and outcome.outcome == "shipped", outcome
    assert f"  No approval gate holds {_VERSION}: its current open has none.\n" in out


# ---------------------------------------------------------------------------
# 3. push_to_remote
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("push", ["false", '"false"'], ids=["bare", "quoted"])
def test_local_only_project_sends_nothing_to_origin(
    tmp_path: pathlib.Path, fake_git: FakeGit, no_hooks: list, push: str
) -> None:
    ctx = _seed(tmp_path, push=push)
    outcome, out, _err = _ship(ctx)
    assert isinstance(outcome, ship.ShipOutcome), outcome
    assert outcome.outcome == "shipped" and outcome.pushed is False
    assert fake_git.origin_calls() == [], "push_to_remote=false must keep every git command off origin"
    assert ("tag", _VERSION) in fake_git.calls and ("branch", "-D", _RC) in fake_git.calls
    assert "[ship-rc] Push policy: push_to_remote=false — skipping origin operations. Local ship only.\n" in out
    for kind, command in (
        ("check", f"git ls-remote --exit-code --heads origin {_RC}"),
        ("fetch", "git fetch origin --tags"),
        ("pull", "git merge --ff-only origin/main"),
        ("push", f"git push origin main refs/tags/{_VERSION}"),
        ("push", f"git push origin --delete {_RC}"),
    ):
        assert f"[push_to_remote=false] skipping origin {kind} for {_PROJECT}: {command}\n" in out
    assert no_hooks == ["pre-squash", "pre-tag", "post-tag"]


@pytest.mark.parametrize("push", [None, "true", "False", ""], ids=["absent", "true", "capitalised", "blank"])
def test_any_other_policy_ships_through_origin(
    tmp_path: pathlib.Path, fake_git: FakeGit, no_hooks: list, push: str | None
) -> None:
    ctx = _seed(tmp_path, push=push)
    outcome, out, _err = _ship(ctx)
    assert isinstance(outcome, ship.ShipOutcome), outcome
    assert outcome.pushed is True
    assert fake_git.origin_calls() == [
        ("ls-remote", "--exit-code", "--heads", "origin", _RC),
        ("fetch", "origin", "--tags"),
        ("merge", "--ff-only", "origin/main"),
        ("push", "origin", "main", f"refs/tags/{_VERSION}"),
        ("push", "origin", "--delete", _RC),
    ]
    assert "push_to_remote=false" not in out


_SKIP = "skipped-unresolved-project"


@pytest.mark.parametrize(
    ("shape", "token"),
    [
        ("no-project-cfg", "missing project-cfg"),
        ("no-registry", "missing registration"),
        ("no-dev-tree-path", "missing dev-tree-path"),
    ],
)
@pytest.mark.parametrize("via", ["environment", "repo-root"])
def test_an_unresolved_project_ships_locally_without_contacting_a_remote(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    fake_git: FakeGit,
    no_hooks: list,
    shape: str,
    token: str,
    via: str,
) -> None:
    """Neither PGAI_DEV_TREE_PATH nor a repository override makes a project pushable."""
    ctx = _seed(tmp_path, push="true")
    cfg = ctx.project_root(_PROJECT) / "project.cfg"
    if shape == "no-project-cfg":
        cfg.unlink()
    elif shape == "no-registry":
        (ctx.kanban_root / "projects.cfg").unlink()
    else:
        cfg.write_text(f"[project]\nproject_name = {_PROJECT}\nbranch_prefix =\n", encoding="utf-8")
    repo = str(tmp_path / "repo")
    kwargs = {}
    if via == "environment":
        monkeypatch.setenv("PGAI_DEV_TREE_PATH", repo)
    else:
        monkeypatch.delenv("PGAI_DEV_TREE_PATH", raising=False)
        kwargs["repo_root"] = repo

    outcome, out, _err = _ship(ctx, **kwargs)

    assert isinstance(outcome, ship.ShipOutcome), outcome
    assert outcome.outcome == "shipped" and outcome.pushed is False
    assert fake_git.origin_calls() == []
    assert ("tag", _VERSION) in fake_git.calls
    skips = [line for line in out.splitlines() if _SKIP in line]
    assert len(skips) == 1, out
    assert skips[0].startswith(f"[ship-rc] {_SKIP}: project '{_PROJECT}': {token}: "), skips[0]
    assert skips[0].endswith("; nothing pushed and no remote contacted"), skips[0]
    assert "Push policy" not in out
    assert (
        f"[push_to_remote=false] skipping origin push for {_PROJECT}: git push origin main refs/tags/{_VERSION}\n"
    ) in out


def test_a_registered_project_named_by_prefix_still_pushes(
    tmp_path: pathlib.Path, fake_git: FakeGit, no_hooks: list
) -> None:
    """The push decision reads the resolved name, never the prefix as typed."""
    ctx = _seed(tmp_path)
    outcome, out, _err = _ship(ctx, project="ship")
    assert isinstance(outcome, ship.ShipOutcome) and outcome.pushed is True, outcome
    assert ("push", "origin", "main", f"refs/tags/{_VERSION}") in fake_git.calls
    assert _SKIP not in out


# ---------------------------------------------------------------------------
# 4. A failing git step stops the ship
# ---------------------------------------------------------------------------


def test_failing_git_step_stops_before_the_next(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, no_hooks: list
) -> None:
    git = FakeGit(fail="tag")
    monkeypatch.setattr(cancel, "_run_git", git)
    ctx = _seed(tmp_path)
    result, out, err = _ship(ctx)
    assert isinstance(result, ship.ShipRcError)
    assert (result.error, result.exit_code) == ("ship_rc.git_failed", 1)
    assert result.text == (
        f"\nERROR: git operation failed at step: git tag {_VERSION}\n"
        "Halting before any further git operations.\n"
        "Recover manually by inspecting git state and re-running, or revert as needed.\n"
    )
    assert err.startswith("fatal: tag refused\n")
    assert "[ship-rc] Rollback complete: main restored to its pre-ship commit 0123456" in err
    tag_at = git.calls.index(("tag", _VERSION))
    assert git.calls[tag_at + 1 :] == [
        ("rev-parse", "--verify", "--quiet", f"refs/tags/{_VERSION}"),
        ("merge", "--abort"),
        ("reset", "--hard", _MAIN_SHA),
    ], "nothing but the rollback may run after the failed step"
    assert no_hooks == ["pre-squash", "pre-tag"]
    assert f"## Active RC\n{_VERSION}\n" in (ctx.release_state_path(_PROJECT)).read_text(encoding="utf-8")
    assert "[Post-ship]" not in out


# ---------------------------------------------------------------------------
# 5. The post-ship release-state.md reset
# ---------------------------------------------------------------------------


def test_reset_touches_only_the_rc_headings_the_file_carries(
    tmp_path: pathlib.Path, fake_git: FakeGit, no_hooks: list
) -> None:
    ctx = _seed(tmp_path, state=_STATE.format(active=_VERSION, opened_by=""))
    outcome, out, _err = _ship(ctx)
    assert isinstance(outcome, ship.ShipOutcome), outcome
    assert ctx.release_state_path(_PROJECT).read_text(encoding="utf-8") == (
        "# Release State\n\n## Active RC\nnone\n\n## RC Opened At\nnone\n\n"
        f"## Last Released\n{_VERSION}\n\n## Operator Override\n- kept as written\n"
    )
    assert (
        f"  Active RC         -> none  (was: {_VERSION})\n"
        "  RC Opened At      -> none  (was: 2026-01-01T00:00:00+00:00)\n"
        "  RC Opened By Task -> none  (was: )\n"
        f"  Last Released     -> {_VERSION}  (was: v2.0.3)\n"
    ) in out


def test_already_reset_file_is_left_as_written(tmp_path: pathlib.Path, fake_git: FakeGit, no_hooks: list) -> None:
    text = (
        "# Release State\n\n## Active RC\nnone\n\n## RC Opened At\nnone\n\n"
        f"## RC Opened By Task\nnone\n\n## Last Released\n{_VERSION}\n"
    )
    ctx = _seed(tmp_path, state=text)
    _outcome, out, _err = _ship(ctx)
    assert "  release-state.md: already reset — nothing to do.\n" in out
    assert ctx.release_state_path(_PROJECT).read_text(encoding="utf-8") == text


def _state(active: str, last_released: str | None) -> str:
    text = f"# Release State\n\n## Active RC\n{active}\n\n## RC Opened At\nnone\n\n## RC Opened By Task\nnone\n"
    if last_released is not None:
        text += f"\n## Last Released\n{last_released}\n"
    return text


@pytest.mark.parametrize("before", ["v1.0.0", "none", None, "v1.0.9"])
def test_reset_raises_last_released_to_the_shipped_version(tmp_path: pathlib.Path, before: str | None) -> None:
    path = tmp_path / "release-state.md"
    path.write_text(_state("v1.1.0", before), encoding="utf-8")
    out: list[str] = []

    ship._reset_release_state(path, "v1.1.0", out.append, out.append)

    assert ship._field_as_written(path, "Last Released") == "v1.1.0", path.read_text(encoding="utf-8")
    assert ship._field_as_written(path, "Active RC") == "none"


@pytest.mark.parametrize("higher", ["v1.2.0", "v1.10.0", "v2.0.0"])
def test_reset_keeps_a_last_released_higher_than_the_shipped_version(tmp_path: pathlib.Path, higher: str) -> None:
    path = tmp_path / "release-state.md"
    path.write_text(_state("v1.1.0", higher), encoding="utf-8")
    out: list[str] = []

    ship._reset_release_state(path, "v1.1.0", out.append, out.append)

    assert ship._field_as_written(path, "Last Released") == higher
    assert ship._field_as_written(path, "Active RC") == "none"
    assert f"  Last Released     kept at {higher} (not lower than v1.1.0)" in out


def test_version_pinned_halt_after_drains_after_the_reset(tmp_path: pathlib.Path) -> None:
    from pgai_agent_kanban.halt_after.drain import check_drain

    path = tmp_path / "release-state.md"
    path.write_text(_state("v1.1.0", "v1.0.0"), encoding="utf-8")
    assert check_drain("rc:v1.1.0", tmp_path) is False

    ship._reset_release_state(path, "v1.1.0", lambda line: None, lambda text: None)

    assert check_drain("rc:v1.1.0", tmp_path) is True


@pytest.mark.parametrize("scope", ["project", "root"])
def test_ship_spends_a_halt_after_the_release_satisfies(
    tmp_path: pathlib.Path, fake_git: FakeGit, no_hooks: list, scope: str
) -> None:
    ctx = _seed(tmp_path)
    scope_root = ctx.project_root(_PROJECT) if scope == "project" else ctx.kanban_root
    (scope_root / "HALT-AFTER").write_text(f"rc:{_VERSION}\n", encoding="utf-8")

    outcome, out, err = _ship(ctx)

    assert isinstance(outcome, ship.ShipOutcome) and outcome.outcome == "shipped", (out, err)
    assert not (scope_root / "HALT-AFTER").exists(), out
    assert (scope_root / "HALT").is_file(), out
    assert f"HALT-AFTER sentinel spent at RC close: until {_VERSION} (scope: {scope_root})" in out


def test_ship_leaves_an_unsatisfied_halt_after_armed(tmp_path: pathlib.Path, fake_git: FakeGit, no_hooks: list) -> None:
    ctx = _seed(tmp_path)
    sentinel = ctx.project_root(_PROJECT) / "HALT-AFTER"
    sentinel.write_text("rc:v9.0.0\n", encoding="utf-8")

    outcome, out, _err = _ship(ctx)

    assert isinstance(outcome, ship.ShipOutcome) and outcome.outcome == "shipped"
    assert sentinel.is_file()
    assert not (ctx.project_root(_PROJECT) / "HALT").exists()
    assert "HALT-AFTER until v9.0.0 is not yet satisfied" in out


def test_ship_without_a_halt_after_says_there_is_nothing_to_spend(
    tmp_path: pathlib.Path, fake_git: FakeGit, no_hooks: list
) -> None:
    ctx = _seed(tmp_path)

    _outcome, out, _err = _ship(ctx)

    assert "  no HALT-AFTER sentinel present at either scope; nothing to spend.\n" in out
    assert not (ctx.project_root(_PROJECT) / "HALT").exists()


# A bug bundle for _VERSION: the first bug is claimed by a DONE task of the
# release, the second by none (carried); the third was closed by an earlier
# release and lacks ## Fixed In (never this release's to stamp).
_BUNDLE = f"{_VERSION}-bugfix-bundle-20260101.md"
_PM_TASK = "PM-20260101-001-decompose-bundle"
_BUGS = ("BUG-9001-claimed.md", "BUG-9002-carried.md", "BUG-9003-earlier.md")


def _task(tasks: pathlib.Path, task_id: str, state: str, readme: str) -> None:
    (tasks / task_id).mkdir(parents=True)
    (tasks / task_id / "README.md").write_text(readme, encoding="utf-8")
    (tasks / task_id / "status.md").write_text(f"# Status\n\n## State\n{state}\n", encoding="utf-8")


def _bundle_fixture(project_root: pathlib.Path) -> None:
    """Seed *project_root* with _VERSION's bug bundle, its bugs and the tasks that shipped them."""
    req, bugs, tasks = (project_root / name for name in ("requirements", "bugs", "tasks"))
    for folder in (req, bugs, tasks):
        folder.mkdir(parents=True, exist_ok=True)
    for name, status in zip(_BUGS, ("running", "running", "done")):
        (bugs / name).write_text(
            f"# {name}\n\n**Severity:** low\n\n## Status\n{status}\n\n## Fixed In\n\n## Symptom\nx\n",
            encoding="utf-8",
        )
    listed = "".join(f"- {name} (`{bugs / name}`)\n" for name in _BUGS[:2])
    (req / _BUNDLE).write_text(
        f"# Requirements: {_VERSION} — BUG bundle\n\n## Status\nrunning\n\n## PM Task\n\n{_PM_TASK}\n\n"
        f"## Target Version\n\n{_VERSION}\n\n## Bundled Items\n\n{listed}",
        encoding="utf-8",
    )
    _task(tasks, _PM_TASK, "DONE", f"# Task\n\n## Release Version\n{_VERSION}\n")
    _task(
        tasks,
        "CODER-20260101-002-fix-claimed",
        "DONE",
        f"# Task\n\n## Release Version\n{_VERSION}\n\n## Inputs\n- {bugs / _BUGS[0]}\n",
    )


def _closed_states(project_root: pathlib.Path) -> dict[str, str]:
    """Every requirements and bug file under *project_root*, its root written as <ROOT>."""
    return {
        str(path.relative_to(project_root)): path.read_text(encoding="utf-8").replace(str(project_root), "<ROOT>")
        for folder in ("requirements", "bugs")
        for path in sorted((project_root / folder).glob("*.md"))
    }


def _section(path: pathlib.Path, heading: str) -> str:
    from pgai_agent_kanban.task_status import read_section

    return read_section(path.read_text(encoding="utf-8"), heading).strip()


def test_ship_closes_the_bundle_and_stamps_its_bugs(tmp_path: pathlib.Path, fake_git: FakeGit, no_hooks: list) -> None:
    ctx = _seed(tmp_path)
    project_root = ctx.project_root(_PROJECT)
    _bundle_fixture(project_root)

    outcome, out, err = _ship(ctx)

    assert isinstance(outcome, ship.ShipOutcome) and outcome.outcome == "shipped", (out, err)
    bugs = project_root / "bugs"
    assert _section(project_root / "requirements" / _BUNDLE, "Status") == "done"
    assert _section(bugs / _BUGS[0], "Status") == "done"
    assert _section(bugs / _BUGS[0], "Fixed In") == _VERSION
    assert _section(bugs / _BUGS[1], "Status") == "running", "an item no DONE task claims is carried, not closed"
    assert _section(bugs / _BUGS[1], "Fixed In") == ""
    assert _section(bugs / _BUGS[2], "Fixed In") == "", "a bug an earlier release closed is never stamped"
    assert "[Post-ship] Promoting bundled items and bundle file from 'running' to 'done'...\n" in out
    assert f"  Requirements file: {project_root / 'requirements' / _BUNDLE}\n" in out
    assert f"[Post-ship] Stamping ## Fixed In: {_VERSION} on bugs closed in this release...\n" in out
    assert "Fixed-In writeback: 1 stamped, 0 already set, 1 not done, 1 earlier done bug(s) left unstamped.\n" in out


def test_ship_with_no_requirements_file_has_nothing_to_promote(
    tmp_path: pathlib.Path, fake_git: FakeGit, no_hooks: list
) -> None:
    ctx = _seed(tmp_path)

    outcome, out, err = _ship(ctx)

    assert isinstance(outcome, ship.ShipOutcome) and outcome.outcome == "shipped"
    requirements = ctx.project_root(_PROJECT) / "requirements"
    assert f"  no requirements file for {_VERSION} in {requirements}; nothing to promote.\n" in out
    assert "Stamping ## Fixed In" not in out
    assert err == ""


def test_failing_promotion_is_a_warning_and_the_ship_completes(
    tmp_path: pathlib.Path, fake_git: FakeGit, no_hooks: list, monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx = _seed(tmp_path)
    _bundle_fixture(ctx.project_root(_PROJECT))
    monkeypatch.setattr(ship, "_run_close_helper", lambda argv, cwd, say_raw, warn_raw: 1)

    outcome, out, err = _ship(ctx)

    assert isinstance(outcome, ship.ShipOutcome) and outcome.outcome == "shipped"
    assert "  WARNING: promote_bundled_items.py exited 1; bundled item ## Status fields may NOT be promoted." in err
    assert "  WARNING: Fixed-In writeback exited 1;" in err
    assert "Release complete." in out


def test_ship_and_the_release_close_leave_the_bundle_and_bugs_alike(
    tmp_path: pathlib.Path, fake_git: FakeGit, no_hooks: list
) -> None:
    """The same fixture closed by cm/release.sh's Steps 13c and 16b and shipped by ship_rc."""
    from tests.unit.shell_harness import run_bash

    release_ctx = _seed(tmp_path / "release")
    release_root = release_ctx.project_root(_PROJECT)
    _bundle_fixture(release_root)
    script = f"""
set -euo pipefail
source scripts/lib/project_paths.sh
source scripts/lib/pp_run_ops.sh
source scripts/lib/error_contract.sh
source scripts/lib/cm/release_close.sh
KANBAN_ROOT={str(release_ctx.kanban_root)!r}
PROJECT_NAME={_PROJECT!r} ACTIVE_RC={_VERSION!r} _CM_PROJECT_ROOT={str(release_root)!r}
_cm_release_close_bundle_promotion
_cm_release_close_fixed_in_stamp
"""
    closed = run_bash(tmp_path, script, extra_env={"KANBAN_ROOT": str(release_ctx.kanban_root)})
    assert closed.returncode == 0, closed.stdout + closed.stderr
    assert "Fixed-In writeback: 1 stamped" in closed.stdout, closed.stdout + closed.stderr

    ship_ctx = _seed(tmp_path / "ship")
    ship_root = ship_ctx.project_root(_PROJECT)
    _bundle_fixture(ship_root)
    outcome, out, err = _ship(ship_ctx)
    assert isinstance(outcome, ship.ShipOutcome) and outcome.outcome == "shipped", (out, err)

    assert _closed_states(ship_root) == _closed_states(release_root)
    assert _section(ship_root / "requirements" / _BUNDLE, "Status") == "done"


def test_a_shipped_bundle_is_not_stuck_and_a_stranded_one_still_is(
    tmp_path: pathlib.Path, fake_git: FakeGit, no_hooks: list
) -> None:
    """Discovery's stuck-bundle reader after a ship: the tagged bundle is closed; an unshipped one is reported."""
    from pgai_agent_kanban.lib.bundle_items import pending_bundle

    ctx = _seed(tmp_path)
    project_root = ctx.project_root(_PROJECT)
    _bundle_fixture(project_root)
    stranded = project_root / "requirements" / "v2.0.9-bugfix-bundle-20251231.md"
    stranded.write_text(
        "# Requirements: v2.0.9\n\n## Status\nrunning\n\n## PM Task\nPM-20251231-001-decompose\n\n"
        "## Target Version\nv2.0.9\n",
        encoding="utf-8",
    )
    _task(project_root / "tasks", "PM-20251231-001-decompose", "WONT-DO", "# Task\n")

    outcome, out, err = _ship(ctx)
    assert isinstance(outcome, ship.ShipOutcome) and outcome.outcome == "shipped", (out, err)

    answer = pending_bundle(project_root / "requirements", "bugfix")
    assert [found.path for found in answer.stuck] == [stranded]
    assert answer.pending is None


def test_release_tag_is_the_prefixed_version(tmp_path: pathlib.Path, fake_git: FakeGit) -> None:
    ctx = _seed(tmp_path, prefix="ai_")

    outcome, _out, _err = _ship(ctx, dry_run=True)

    assert outcome.release_tag == f"ai_{_VERSION}"


def test_missing_release_state_is_a_warning(tmp_path: pathlib.Path, fake_git: FakeGit, no_hooks: list) -> None:
    ctx = _seed(tmp_path, state=None)
    outcome, out, err = _ship(ctx)
    assert isinstance(outcome, ship.ShipOutcome) and outcome.outcome == "shipped"
    path = ctx.release_state_path(_PROJECT)
    assert err == f"  WARNING: release-state.md not found: {path}\n  Skipping reconciliation.\n"
    assert not path.exists()
    assert out.endswith(f"  - {_RC} deleted from origin and locally\n")


def test_failed_reset_is_a_warning_and_the_ship_completes(
    tmp_path: pathlib.Path, fake_git: FakeGit, no_hooks: list, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _refuse(path, updates):
        raise OSError("read-only file system")

    monkeypatch.setattr(write_rc_state, "update_release_state_fields", _refuse)
    ctx = _seed(tmp_path)
    outcome, out, err = _ship(ctx)
    assert isinstance(outcome, ship.ShipOutcome) and outcome.outcome == "shipped"
    assert err.startswith("  WARNING: release-state.md reconciliation failed: read-only file system\n")
    assert "Release complete." in out


# ---------------------------------------------------------------------------
# 6. Hook phases
# ---------------------------------------------------------------------------


def _release(ctx: OpsContext, repo: pathlib.Path) -> ship._Release:
    return ship._Release(ctx, _PROJECT, _VERSION, str(repo), _RC, ctx.project_root(_PROJECT))


def _hook(path: pathlib.Path, body: str, shebang: bool = True) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(("#!/usr/bin/env bash\n" if shebang else "") + body, encoding="utf-8")
    path.chmod(0o755)
    return str(path)


def test_hook_output_is_prefixed_line_by_line_and_runs_in_the_repository(tmp_path: pathlib.Path) -> None:
    ctx = _seed(tmp_path)
    repo = tmp_path / "repo"
    hook = _hook(
        tmp_path / "hooks" / "h.sh",
        'echo "cwd=$(pwd) rc=$PGAI_RC_BRANCH v=$PGAI_TARGET_VERSION"\necho oops >&2\nprintf tail\n',
    )
    out: list[str] = []
    code = ship._run_hook(_release(ctx, repo), "cm-release-pre-tag", hook, out.append, out.append)
    assert code == 0
    assert "".join(out) == (
        "[ship-rc] running hook cm-release-pre-tag...\n"
        f"[hook cm-release-pre-tag] cwd={repo} rc={_RC} v={_VERSION}\n"
        "[hook cm-release-pre-tag] oops\n"
        "[hook cm-release-pre-tag] tail"
    )


def test_hook_without_an_interpreter_line_runs_as_a_bash_script(tmp_path: pathlib.Path) -> None:
    ctx = _seed(tmp_path)
    hook = _hook(tmp_path / "hooks" / "plain.sh", 'echo "bash=${BASH_VERSION:+yes}"\nexit 3\n', shebang=False)
    out: list[str] = []
    code = ship._run_hook(_release(ctx, tmp_path / "repo"), "cm-release-pre-tag", hook, out.append, out.append)
    assert code == 3
    assert out[-1] == "[hook cm-release-pre-tag] bash=yes\n"


def _phase(ctx: OpsContext, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, phase: str, code: int):
    hook = _hook(tmp_path / "hooks" / f"{phase}.sh", f"echo ran\nexit {code}\n")
    monkeypatch.setattr(ship, "_resolve_hook", lambda release, p, say_raw, warn_raw: (hook, True))
    out: list[str] = []
    err: list[str] = []
    try:
        ship._hook_phase(_release(ctx, tmp_path / "repo"), phase, out.append, err.append)
    except ship.ShipRcError as exc:
        return exc, "".join(out), "".join(err)
    return None, "".join(out), "".join(err)


def test_failing_post_tag_hook_is_a_warning(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    raised, out, err = _phase(_seed(tmp_path), tmp_path, monkeypatch, "post-tag", 5)
    assert raised is None
    assert err == "[ship-rc] WARNING: hook cm-release-post-tag failed (rc=5), continuing per --no-block\n"
    assert "completed successfully" not in out


def test_failing_pre_tag_hook_stops_the_ship(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    raised, _out, err = _phase(_seed(tmp_path), tmp_path, monkeypatch, "pre-tag", 4)
    assert isinstance(raised, ship.ShipRcError)
    assert (raised.error, raised.exit_code, raised.text) == ("ship_rc.hook_failed", 1, "")
    assert err == (
        "[ship-rc] ERROR: hook cm-release-pre-tag failed (rc=4), blocking release\n"
        "[ship-rc] ERROR: see [hook cm-release-pre-tag] lines above for the hook's output\n"
    )


def test_failing_pre_squash_hook_is_a_recorded_halt(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ctx = _seed(tmp_path)
    raised, out, _err = _phase(ctx, tmp_path, monkeypatch, "pre-squash", 9)
    assert isinstance(raised, ship.ShipRcError)
    assert raised.error == "ship-rc.pre-squash-hook-failed" and raised.exit_code == 1
    block = parse_error_contract(raised.text.split("\n\nHALT:")[0])
    assert block["error"] == "ship-rc.pre-squash-hook-failed"
    assert "(rc=1)" in block["message"] and _VERSION in block["message"]
    assert raised.text.startswith("\n[ship-rc] HALT\n")
    assert "[hook cm-release-pre-squash] ran\n" in out
    ledger = (ctx.project_root(_PROJECT) / "refusal-ledger.md").read_text(encoding="utf-8")
    assert "- Error: ship-rc.pre-squash-hook-failed" in ledger


# ---------------------------------------------------------------------------
# 7. CLI entry
# ---------------------------------------------------------------------------


def test_cli_refusal_reaches_stderr_and_the_exit_code(tmp_path: pathlib.Path, capsys: pytest.CaptureFixture) -> None:
    ctx = _seed(tmp_path)
    code = ship._cli_main(["ship_rc", "--kanban-root", str(ctx.kanban_root), "--project", _PROJECT, "--key", "v1"])
    captured = capsys.readouterr()
    assert code == 1
    assert captured.out == ""
    assert captured.err == "ERROR: invalid version format: 'v1'\nExpected format: vX.Y.Z (e.g. v0.5.0)\n"


def test_cli_rejects_an_unknown_verb(capsys: pytest.CaptureFixture) -> None:
    assert ship._cli_main(["unship_rc"]) == 1
    assert capsys.readouterr().err == "cm: VERB must be one of: ship_rc\n"


# ---------------------------------------------------------------------------
# 8. Rollback before the tag
# ---------------------------------------------------------------------------

_GIT_ENV = {
    "GIT_AUTHOR_NAME": "PGAI Test",
    "GIT_AUTHOR_EMAIL": "test@pgai.local",
    "GIT_COMMITTER_NAME": "PGAI Test",
    "GIT_COMMITTER_EMAIL": "test@pgai.local",
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_NOSYSTEM": "1",
}
_AMBIENT = ("PGAI_AGENT_ROLE", "PGAI_GIT_BOUNDARY_GUARD_EVIDENCE_FILE", "PGAI_DEV_TREE_PATH", "REPO_ROOT")


def _git(repo: pathlib.Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, check=True).stdout


def _commit(repo: pathlib.Path, name: str, text: str, message: str) -> None:
    (repo / name).write_text(text, encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", message)


@pytest.fixture
def scratch_repo(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch):
    """A local-only project mid-RC on a real repository: ``main`` plus ``rc/<V>`` carrying one feature."""
    for name, value in _GIT_ENV.items():
        monkeypatch.setenv(name, value)
    for name in _AMBIENT:
        monkeypatch.delenv(name, raising=False)
    ctx = _seed(tmp_path, push="false")
    repo = tmp_path / "repo"
    _git(repo, "init", "-q", "--initial-branch=main")
    _commit(repo, "a.txt", "alpha\n", "Initial commit")
    _git(repo, "checkout", "-q", "-b", _RC)
    _commit(repo, "feature.txt", "the release's feature\n", "Add the release's feature")
    _git(repo, "checkout", "-q", "main")
    return ctx, repo


def _assert_main_restored(repo: pathlib.Path, main_before: str, err: str) -> None:
    assert _git(repo, "rev-parse", "main").strip() == main_before
    assert _git(repo, "symbolic-ref", "--short", "HEAD").strip() == "main"
    assert _git(repo, "status", "--porcelain") == "", "a clean index"
    for leftover in ("MERGE_HEAD", "SQUASH_MSG"):
        assert not (repo / ".git" / leftover).exists(), f"no merge in progress ({leftover})"
    assert _git(repo, "tag", "--list") == ""
    assert (
        f"[ship-rc] Stopped before {_VERSION} was created — rolling back local main "
        f"to its pre-ship commit ({main_before[:7]}).\n"
    ) in err
    assert f"[ship-rc] Rollback complete: main restored to its pre-ship commit {main_before[:7]}" in err


def _stop_handlers() -> list:
    return [signal.getsignal(sig) for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)]


def test_fidelity_divergence_restores_main(scratch_repo, no_hooks: list) -> None:
    ctx, repo = scratch_repo
    _commit(repo, "hotfix.txt", "a fix that landed on main mid-RC\n", "Hotfix on main")
    main_before = _git(repo, "rev-parse", "main").strip()
    handlers = _stop_handlers()
    result, _out, err = _ship(ctx)
    assert isinstance(result, ship.ShipRcError) and result.error == "ship_rc.fidelity_divergence", result
    _assert_main_restored(repo, main_before, err)
    assert _stop_handlers() == handlers
    assert f"## Active RC\n{_VERSION}\n" in ctx.release_state_path(_PROJECT).read_text(encoding="utf-8")


def test_failing_pre_tag_hook_restores_main(
    scratch_repo, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx, repo = scratch_repo
    hook = _hook(tmp_path / "hooks" / "pre-tag.sh", "exit 4\n")
    monkeypatch.setattr(
        ship, "_resolve_hook", lambda release, phase, say_raw, warn_raw: (hook if phase == "pre-tag" else None, True)
    )
    main_before = _git(repo, "rev-parse", "main").strip()
    result, _out, err = _ship(ctx)
    assert isinstance(result, ship.ShipRcError) and result.error == "ship_rc.hook_failed", result
    _assert_main_restored(repo, main_before, err)


def test_squash_conflict_leaves_no_merge_in_progress(scratch_repo, no_hooks: list) -> None:
    ctx, repo = scratch_repo
    _git(repo, "checkout", "-q", _RC)
    _commit(repo, "a.txt", "alpha, as the RC has it\n", "Edit a.txt on the RC")
    _git(repo, "checkout", "-q", "main")
    _commit(repo, "a.txt", "alpha, as main has it\n", "Edit a.txt on main")
    main_before = _git(repo, "rev-parse", "main").strip()
    result, _out, err = _ship(ctx)
    assert isinstance(result, ship.ShipRcError) and result.error == "ship_rc.squash_conflict", result
    _assert_main_restored(repo, main_before, err)
    assert result.text.endswith(f"Local main was rolled back (above); resolve the conflict on {_RC}, then re-run.\n")


def test_successful_ship_is_not_rolled_back(scratch_repo, no_hooks: list) -> None:
    ctx, repo = scratch_repo
    handlers = _stop_handlers()
    outcome, _out, err = _ship(ctx)
    assert isinstance(outcome, ship.ShipOutcome) and outcome.outcome == "shipped", outcome
    assert "Rollback" not in err
    assert _git(repo, "log", "-1", "--format=%s", "main").strip() == f"Release {_VERSION}"
    assert _git(repo, "tag", "--list").split() == [_VERSION]
    assert _stop_handlers() == handlers


def test_sigterm_during_the_pre_tag_hook_restores_main(scratch_repo, tmp_path: pathlib.Path) -> None:
    """The CLI exits 143 after the rollback; the signal is sent once the hook's marker exists."""
    ctx, repo = scratch_repo
    root = ctx.kanban_root
    (root / "kanban.cfg").write_text("[paths]\n", encoding="utf-8")
    marker = tmp_path / "pre-tag-hook-started"
    _hook(ctx.project_root(_PROJECT) / "hooks" / "cm-release-pre-tag.sh", f": > {str(marker)!r}\nexec sleep 60\n")
    main_before = _git(repo, "rev-parse", "main").strip()
    env = {k: v for k, v in os.environ.items() if k not in ("PGAI_PROJECT_NAME", "PGAI_PROJECT_ROOT", "PGAI_TASKS_DIR")}
    env.update(
        PYTHONPATH=str(_TEAM_DIR),
        PGAI_AGENT_KANBAN_ROOT_PATH=str(root),
        KANBAN_ROOT=str(root),
        PGAI_AGENT_KANBAN_TEMP_DIR=str(tmp_path / "scratch"),
    )
    proc = subprocess.Popen(
        [sys.executable, "-m", "pgai_agent_kanban.cm", "ship_rc"]
        + ["--kanban-root", str(root), "--project", _PROJECT, "--key", _VERSION],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
        cwd=str(tmp_path),
    )
    try:
        deadline = time.monotonic() + 60
        while not marker.exists():
            assert proc.poll() is None, proc.communicate()
            assert time.monotonic() < deadline, "the pre-tag hook never started"
            time.sleep(0.05)
        proc.send_signal(signal.SIGTERM)
        out, err = proc.communicate(timeout=60)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.communicate()
    assert proc.returncode == 128 + signal.SIGTERM, out + err
    assert "[Step 5b] Running pre-tag hook" in out and "[Step 6]" not in out
    _assert_main_restored(repo, main_before, err)
