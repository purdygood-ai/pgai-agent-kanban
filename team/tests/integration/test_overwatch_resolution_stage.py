"""
test_overwatch_resolution_stage.py
====================================
Integration tests for the OVERWATCH resolution stage's execution
behavior — pgai_agent_kanban.overwatch.resolution_stage.

Coverage:
  - Golden path: a matched CANCEL-AND-REBUNDLE row executes the full drill
    through the REAL team/scripts/cm/cancel-rc.sh subprocess (not a mock)
    plus the real wontdo_item/close_item/reset_item ops functions, and
    writes exactly one ledger entry.
  - Only the ship-policy HALT is cleared; an operator-authored HALT present
    alongside blocks resolution and leaves BOTH files untouched.
  - A declined/unmatched block (no ship-policy HALT, Active RC none, an
    unmet fact) leaves all state untouched and narrates the reason to the
    OVERWATCH action log.
  - No HALT present at all is a silent no-op (the common case — most
    OVERWATCH firings are not evaluating a ship-policy block).
  - A squash conflict (resolve_squash_conflict, no HALT anywhere) runs the
    same drill -- one ledger entry with trigger squash-conflict, the real
    cancel-rc.sh, the task/bundle/cargo reverts -- and writes no HALT; an
    approval gate declines it with nothing touched. Only a generated bundle
    is closed wont-do; an operator's own requirements file goes back to
    open through the shared intake reset. Every cargo item, a priority
    bundle's PRIORITY items as a bug bundle's BUG items, goes back to open.
  - An RC built from an operator's requirements file counts its retries
    like a bundle: at the ceiling the stage declines with the history.
  - A hotfix pushed to the remote's RC branch is taken into the dev tree
    before the matrix reads it, so the cancel declines on it; remote
    commits that cannot be taken as a fast-forward decline naming the
    remote branch; a project that does not push contacts no remote.

Design:
  - All tests use pytest tmp_path for scratch — no bare /tmp paths.
  - The dev tree in every test is a local temp git repo (mirrors the
    pattern in test_retry_counter_bundle_family.py).
  - cm/cancel-rc.sh is invoked as a REAL subprocess against the temp kanban
    root; the whole pgai_agent_kanban package it runs under python3 -P is
    copied into the temp root (mirrors the live-install layout those
    scripts assume).
  - resolution_stage.run_resolution_stage() itself is called directly via
    Python import (this test process already has team/ on sys.path via
    conftest.py), not via the CLI/subprocess path — the CLI plumbing is
    covered separately by test_overwatch_resolution_stage_wiring.py.
"""

from __future__ import annotations

import json
import pathlib
import shutil
import subprocess

import pytest

from pgai_agent_kanban.cm.bundle_family import compute_bundle_family, compute_family_key, find_bundle_file
from pgai_agent_kanban.lib.filename_contract import name_for_version
from pgai_agent_kanban.overwatch.ledger import LedgerEntry, append_entry, ledger_path_for_project, parse_entries
from pgai_agent_kanban.overwatch.resolution_stage import (
    DECLINED,
    EXECUTED,
    NO_OP,
    REQUIREMENTS_CLOSED_WONT_DO,
    REQUIREMENTS_RETURNED_TO_OPEN,
    cancel_landed,
    classify_halt_file,
    resolve_squash_conflict,
    run_resolution_stage,
)
from tests.fixtures.binary_guard import require_binary


@pytest.fixture(autouse=True)
def _require_git() -> None:
    """Skip every test in this module when git is not on PATH.

    Every test here builds, inspects, or drives a real git repository; a
    module-wide autouse guard keeps that requirement in one place instead
    of repeating a per-test check at each git-dependent call site.
    """
    require_binary("git", label="overwatch-resolution-stage")


_TEAM_DIR = pathlib.Path(__file__).parent.parent.parent  # team/
_CANCEL_RC_SCRIPT = _TEAM_DIR / "scripts" / "cm" / "cancel-rc.sh"


# ---------------------------------------------------------------------------
# Fixture builders
# ---------------------------------------------------------------------------


def _init_git_repo(repo_path: pathlib.Path, main_branch: str, rc_branch: str) -> None:
    """Initialise a local git repo with one commit on *main_branch*, then
    branch *rc_branch* off it with no further commits (branch content ==
    main's content — deliberately clean lineage, no direct/no operator
    commits on the RC branch's first-parent chain)."""
    repo_path.mkdir(parents=True, exist_ok=True)
    run = lambda *args: subprocess.run(  # noqa: E731
        ["git", "-C", str(repo_path), *args], capture_output=True, text=True, check=True
    )
    subprocess.run(
        ["git", "init", f"--initial-branch={main_branch}", str(repo_path)],
        capture_output=True,
        check=True,
    )
    run("config", "--local", "user.email", "test@pgai.local")
    run("config", "--local", "user.name", "PGAI Test")
    (repo_path / "README.md").write_text("# Test repo\n", encoding="utf-8")
    run("add", "README.md")
    run("commit", "-m", "Initial commit")
    run("checkout", "-b", rc_branch)
    run("checkout", main_branch)


def _build_kanban_root(
    tmp_path: pathlib.Path,
    project_name: str,
    repo_path: pathlib.Path,
) -> pathlib.Path:
    """Build a minimal kanban root laid out like the live install, including
    the whole pgai_agent_kanban package cancel-rc.sh runs under python3 -P."""
    root = tmp_path / "kanban_root"
    proj = root / "projects" / project_name
    root.mkdir(parents=True, exist_ok=True)

    (root / "kanban.cfg").write_text(
        "[paths]\n\n[chain]\npm_mode = automatic\n\n[release]\nmax_rc_retries = 3\n",
        encoding="utf-8",
    )

    proj.mkdir(parents=True, exist_ok=True)
    (proj / "project.cfg").write_text(
        "[project]\n"
        f"project_name = {project_name}\n"
        f"dev_tree_path = {repo_path}\n"
        "branch_prefix = ai_\n"
        "push_to_remote = false\n"
        "\n[release]\nmax_rc_retries = 3\n",
        encoding="utf-8",
    )

    (proj / "requirements").mkdir(parents=True, exist_ok=True)
    (proj / "bugs").mkdir(parents=True, exist_ok=True)
    (proj / "tasks" / "queues").mkdir(parents=True, exist_ok=True)
    (proj / "release-state").mkdir(parents=True, exist_ok=True)
    (root / "logs").mkdir(parents=True, exist_ok=True)

    # Live-install-style layout: cancel-rc.sh runs the whole package at
    # $KANBAN_ROOT/pgai_agent_kanban under python3 -P (never team/pgai_agent_kanban),
    # so the sandbox carries all of it, as install.sh lays it down.
    shutil.copytree(
        _TEAM_DIR / "pgai_agent_kanban",
        root / "pgai_agent_kanban",
        ignore=shutil.ignore_patterns("__pycache__"),
    )

    # Live-install-style layout: resolution_stage.py resolves cm-cancel-rc.sh
    # at <kanban_root>/scripts/cm/cancel-rc.sh (mirrors install.sh's real
    # team/scripts/ -> $KANBAN_ROOT/scripts/ mirroring). Copy the real
    # scripts/ tree (script + its sourced libs) rather than hand-picking
    # individual files, so cancel-rc.sh's own `source ../lib/*.sh` calls
    # resolve exactly as they do in a real install.
    shutil.copytree(_TEAM_DIR / "scripts", root / "scripts")

    return root


def _write_release_state_md(proj: pathlib.Path, active_rc: str, last_released: str = "v0.0.0") -> None:
    (proj / "release-state.md").write_text(
        "# Release State\n\n"
        f"## Active RC\n{active_rc}\n\n"
        "## RC Opened At\n2026-07-27T00:00:00Z\n\n"
        "## RC Opened By Task\nCM-20260727-001-open\n\n"
        f"## Last Released\n{last_released}\n",
        encoding="utf-8",
    )


def _write_ship_policy_halt(path: pathlib.Path) -> None:
    path.write_text(
        "# HALT created by CM at 2026-07-27T00:00:00Z\n"
        "# Reason: TESTER systemic_risk=high in ai_rc/v2.0.1 (TESTER-20260727-001)\n"
        "# Resolution: Operator review required. See CM task status.md for full reason.\n",
        encoding="utf-8",
    )


def _write_operator_halt(path: pathlib.Path) -> None:
    path.write_text("# operator full-stop pending governance review\n", encoding="utf-8")


def _write_task(
    tasks_dir: pathlib.Path,
    task_id: str,
    version: str,
    state: str,
    role: str = "CODER",
) -> None:
    task_dir = tasks_dir / task_id
    task_dir.mkdir(parents=True, exist_ok=True)
    (task_dir / "README.md").write_text(
        f"# Task: {task_id}\n\n## Task ID\n{task_id}\n\n## Role\n{role}\n\n"
        f"## Source Branch\nai_rc/{version}\n\n## Release Version\n{version}\n",
        encoding="utf-8",
    )
    (task_dir / "status.md").write_text(
        f"# Status\n\n## Task\n{task_id}\n\n## State\n{state}\n\n## Blockers\nnone\n",
        encoding="utf-8",
    )


def _write_tester_report(tasks_dir: pathlib.Path, tester_task_id: str, version: str, bug_id: str) -> None:
    task_dir = tasks_dir / tester_task_id
    (task_dir / "artifacts").mkdir(parents=True, exist_ok=True)
    _write_task(tasks_dir, tester_task_id, version, "DONE", role="TESTER")
    (task_dir / "artifacts" / "report.md").write_text(
        "# TESTER Report\n\n" "### Finding 1: sample regression\n" f"**Filed As:** {bug_id}\n",
        encoding="utf-8",
    )


def _write_bug(bugs_dir: pathlib.Path, bug_id: str, status: str = "assigned") -> pathlib.Path:
    path = bugs_dir / f"{bug_id}.md"
    path.write_text(
        f"# Bug: {bug_id}\n\n## Status\n{status}\n\n## Symptom\nsample regression\n",
        encoding="utf-8",
    )
    return path


def _write_bundle(
    requirements_dir: pathlib.Path, version: str, bug_basenames: list, bugs_dir: pathlib.Path
) -> pathlib.Path:
    bundle_path = requirements_dir / f"{version}-bugfix-bundle-20260727.md"
    lines = [
        f"# Requirements: {version} — BUG bundle\n\n",
        "## Status\nrunning\n\n",
        f"## Target Version\n{version}\n\n",
        "## Bundled Items\n\n",
    ]
    for name in bug_basenames:
        lines.append(f"- {name} (`{bugs_dir / name}`)\n")
    bundle_path.write_text("".join(lines), encoding="utf-8")
    return bundle_path


def _build_golden_fixture(tmp_path: pathlib.Path, project_name: str = "golden_project"):
    """Build a complete fixture whose facts match the golden 2026-07-18 row:
    ship-policy HALT, all findings filed, nothing shipped, no approval gate,
    clean lineage, attempt 1 < ceiling 3.

    Returns (kanban_root, proj, repo_path, version, halt_path, task_id, bug_id).
    """
    version = "v2.0.1"
    repo_path = tmp_path / "dev_repo"
    _init_git_repo(repo_path, "ai_main", f"ai_rc/{version}")

    kanban_root = _build_kanban_root(tmp_path, project_name, repo_path)
    proj = kanban_root / "projects" / project_name
    _write_release_state_md(proj, version)

    halt_path = proj / "HALT"
    _write_ship_policy_halt(halt_path)

    (proj / "release-state" / f"{version}.json").write_text(
        json.dumps({"rc": version, "attempt": 1, "outcome": "in_progress", "family_key": None}),
        encoding="utf-8",
    )

    bug_id = "BUG-0001-foo"
    _write_bug(proj / "bugs", bug_id)
    (proj / "tasks" / "queues" / "bug_backlog.md").write_text(f"- [x] {bug_id}\n", encoding="utf-8")

    _write_bundle(proj / "requirements", version, [f"{bug_id}.md"], proj / "bugs")

    task_id = "CODER-20260727-100-fix-something"
    _write_task(proj / "tasks", task_id, version, "WORKING")

    cm_task_id = "CM-20260727-001-open"
    _write_task(proj / "tasks", cm_task_id, version, "BLOCKED", role="CM")

    _write_tester_report(proj / "tasks", "TESTER-20260727-001-verify", version, bug_id + ".md")

    return kanban_root, proj, repo_path, version, halt_path, task_id, cm_task_id, bug_id


# ---------------------------------------------------------------------------
# Golden path: matched row executes the full drill
# ---------------------------------------------------------------------------


class TestGoldenPathExecutesTheDrill:
    def test_matched_row_runs_cancel_rc_and_writes_one_ledger_entry(self, tmp_path: pathlib.Path) -> None:
        (
            kanban_root,
            proj,
            repo_path,
            version,
            halt_path,
            task_id,
            cm_task_id,
            bug_id,
        ) = _build_golden_fixture(tmp_path)

        outcome = run_resolution_stage("golden_project", str(kanban_root))

        assert outcome.status == EXECUTED, outcome.reason
        assert outcome.ledger_entry_id
        assert not outcome.action_errors, outcome.action_errors

        # Ledger: exactly one entry, matched row recorded.
        ledger_path = proj / "auto-resolutions.md"
        assert ledger_path.is_file()
        ledger_text = ledger_path.read_text(encoding="utf-8")
        assert ledger_text.count("## Entry:") == 1
        assert "CANCEL-AND-REBUNDLE" in ledger_text
        assert "attempt 1 → 2" in ledger_text or "attempt 1 -> 2" in ledger_text
        assert bug_id in ledger_text

        # HALT cleared.
        assert not halt_path.exists()

        # release-state.md: Active RC reset to none by the real cancel-rc.sh run.
        release_state_text = (proj / "release-state.md").read_text(encoding="utf-8")
        assert "## Active RC\nnone" in release_state_text

        # Local RC branch deleted by cancel-rc.sh.
        branches = subprocess.run(
            ["git", "-C", str(repo_path), "branch", "--list", f"ai_rc/{version}"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout
        assert branches.strip() == ""

        # Task set marked WONT-DO (the active CODER task and the blocked CM task).
        for tid in (task_id, cm_task_id):
            status_text = (proj / "tasks" / tid / "status.md").read_text(encoding="utf-8")
            assert "## State\nWONT-DO" in status_text

        # Bundle intake item closed wont-do.
        bundle_path = proj / "requirements" / f"{version}-bugfix-bundle-20260727.md"
        bundle_text = bundle_path.read_text(encoding="utf-8")
        assert "## Status\nwont-do" in bundle_text

        # Cargo bug reset to open.
        bug_text = (proj / "bugs" / f"{bug_id}.md").read_text(encoding="utf-8")
        assert "## Status\nopen" in bug_text
        backlog_text = (proj / "tasks" / "queues" / "bug_backlog.md").read_text(encoding="utf-8")
        assert f"[ ] {bug_id}" in backlog_text

    def test_second_call_after_execution_is_a_silent_no_op(self, tmp_path: pathlib.Path) -> None:
        """Once the HALT is cleared and Active RC reset, a second firing has
        nothing left to evaluate — proves the stage does not loop or re-fire
        on its own prior work."""
        kanban_root, proj, *_rest = _build_golden_fixture(tmp_path)
        first = run_resolution_stage("golden_project", str(kanban_root))
        assert first.status == EXECUTED, first.reason

        ledger_path = proj / "auto-resolutions.md"
        entry_count_after_first = ledger_path.read_text(encoding="utf-8").count("## Entry:")

        second = run_resolution_stage("golden_project", str(kanban_root))
        assert second.status == NO_OP

        entry_count_after_second = ledger_path.read_text(encoding="utf-8").count("## Entry:")
        assert entry_count_after_second == entry_count_after_first


# ---------------------------------------------------------------------------
# A squash conflict: the same drill, before any HALT exists
# ---------------------------------------------------------------------------


class TestSquashConflictRunsTheDrillWithoutAHalt:
    def test_squash_conflict_cancels_and_rebundles_and_writes_no_halt(self, tmp_path: pathlib.Path) -> None:
        (
            kanban_root,
            proj,
            repo_path,
            version,
            halt_path,
            task_id,
            cm_task_id,
            bug_id,
        ) = _build_golden_fixture(tmp_path)
        halt_path.unlink()

        outcome = resolve_squash_conflict("golden_project", str(kanban_root), version, repo_root=str(repo_path))

        assert outcome.status == EXECUTED, outcome.reason
        assert cancel_landed(outcome, "golden_project", version), outcome.actions_taken
        assert not outcome.action_errors, outcome.action_errors
        assert not halt_path.exists(), "no HALT is written or needed"
        assert not any("HALT" in step for step in outcome.actions_taken), outcome.actions_taken

        ledger_text = (proj / "auto-resolutions.md").read_text(encoding="utf-8")
        assert ledger_text.count("## Entry:") == 1
        assert "squash-conflict" in ledger_text and "CANCEL-AND-REBUNDLE" in ledger_text
        release_state_text = (proj / "release-state.md").read_text(encoding="utf-8")
        assert "## Active RC\nnone" in release_state_text
        assert "## OVERWATCH Decision" in release_state_text
        for tid in (task_id, cm_task_id):
            assert "## State\nWONT-DO" in (proj / "tasks" / tid / "status.md").read_text(encoding="utf-8")
        assert "## Status\nopen" in (proj / "bugs" / f"{bug_id}.md").read_text(encoding="utf-8")

    def test_a_byte_that_is_not_utf8_in_a_bundled_bug_and_the_cm_task_does_not_stop_the_drill(
        self, tmp_path: pathlib.Path
    ) -> None:
        kanban_root, proj, repo_path, version, halt_path, _task, cm_task_id, bug_id = _build_golden_fixture(tmp_path)
        halt_path.unlink()
        not_utf8 = b"\n## Notes\nIt\x92s slow \xff here.\n"
        bug = proj / "bugs" / f"{bug_id}.md"
        cm_status = proj / "tasks" / cm_task_id / "status.md"
        for path in (bug, cm_status):
            path.write_bytes(path.read_bytes() + not_utf8)

        outcome = resolve_squash_conflict("golden_project", str(kanban_root), version, repo_root=str(repo_path))

        assert outcome.status == EXECUTED, outcome.reason
        assert not outcome.action_errors, outcome.action_errors
        assert not halt_path.exists()
        assert b"## Status\nopen" in bug.read_bytes()
        assert b"## State\nWONT-DO" in cm_status.read_bytes()
        for path in (bug, cm_status):
            assert not_utf8 in path.read_bytes(), path

    @pytest.mark.parametrize(
        "operator_authored, first_name",
        [(False, ""), (True, ""), (True, "v2.9.0-add-widget.md")],
        ids=["bug-bundle", "operator-requirements", "operator-requirements-discovery-renamed"],
    )
    def test_drill_closes_only_a_bundle_and_returns_an_operator_requirements_file_to_open(
        self, tmp_path: pathlib.Path, operator_authored: bool, first_name: str
    ) -> None:
        kanban_root, proj, repo_path, version, halt_path, _task, _cm_task, bug_id = _build_golden_fixture(tmp_path)
        halt_path.unlink()
        requirements = proj / "requirements"
        if operator_authored:
            (requirements / f"{version}-bugfix-bundle-20260727.md").unlink()
            pm_task = "PM-20260727-001-decompose-v2-0-1-add-widget"
            marker = proj / "tasks" / pm_task / "artifacts" / ".materialized.abc123"
            marker.parent.mkdir(parents=True)
            marker.write_text("hash\n", encoding="utf-8")
            # A file filed at auto under another version's name is renamed by
            # discovery to the version it resolved, by the same rule.
            req_name = name_for_version(first_name, version) if first_name else f"{version}-add-widget.md"
            req_path = requirements / req_name
            req_path.write_text(
                f"# Requirements: {first_name or version} — add widget\n\n## Status\nrunning\n\n"
                f"## Target Version\n{version}\n\n"
                f"## PM Task\n{pm_task}\n\n## Goal\nAdd a widget.\n",
                encoding="utf-8",
            )
        else:
            req_path = requirements / f"{version}-bugfix-bundle-20260727.md"

        outcome = resolve_squash_conflict("golden_project", str(kanban_root), version, repo_root=str(repo_path))

        assert cancel_landed(outcome, "golden_project", version), outcome.actions_taken
        assert not outcome.action_errors, outcome.action_errors
        req_text = req_path.read_text(encoding="utf-8")
        decision = (proj / "release-state.md").read_text(encoding="utf-8").split("## OVERWATCH Decision", 1)[1]
        bug_text = (proj / "bugs" / f"{bug_id}.md").read_text(encoding="utf-8")
        if operator_authored:
            assert find_bundle_file(str(requirements), version) == str(req_path)
            assert outcome.requirements_action == REQUIREMENTS_RETURNED_TO_OPEN
            assert "## Status\nopen" in req_text and "## PM Task\nnone" in req_text, req_text
            assert not marker.exists(), "the shared intake reset clears the PM materializer's marker"
            assert f"requirements file {version}-add-widget returned to open" in decision, decision
            assert "wont-do" not in decision, decision
            assert "## Status\nassigned" in bug_text, "an operator file carries no cargo to reopen"
        else:
            assert outcome.requirements_action == REQUIREMENTS_CLOSED_WONT_DO
            assert "## Status\nwont-do" in req_text, req_text
            assert f"bundle {version}-bugfix-bundle-20260727 closed wont-do" in decision, decision
            assert "## Status\nopen" in bug_text

    def test_drill_returns_every_priority_and_bug_item_of_the_bundle_to_open(self, tmp_path: pathlib.Path) -> None:
        kanban_root, proj, repo_path, version, halt_path, _task, _cm_task, bug_id = _build_golden_fixture(tmp_path)
        halt_path.unlink()
        priority_id = "PRIORITY-0007-add-export"
        priority_dir = proj / "priority"
        priority_dir.mkdir()
        (priority_dir / f"{priority_id}.md").write_text(
            f"# {priority_id}\n\n## Status\nrunning\n\n## Goal\nAdd an export.\n", encoding="utf-8"
        )
        (proj / "tasks" / "queues" / "priority_backlog.md").write_text(
            f"# Priority Backlog\n\n- [x] {priority_id}\n", encoding="utf-8"
        )
        bundle = proj / "requirements" / f"{version}-bugfix-bundle-20260727.md"
        bundle.write_text(
            bundle.read_text(encoding="utf-8") + f"- {priority_id}.md (`{priority_dir / priority_id}.md`)\n",
            encoding="utf-8",
        )

        outcome = resolve_squash_conflict("golden_project", str(kanban_root), version, repo_root=str(repo_path))

        assert cancel_landed(outcome, "golden_project", version), outcome.actions_taken
        assert not outcome.action_errors, outcome.action_errors
        assert f"reset (open): {priority_id}" in outcome.actions_taken
        assert f"reset (open): {bug_id}" in outcome.actions_taken
        assert "## Status\nopen" in (priority_dir / f"{priority_id}.md").read_text(encoding="utf-8")
        priority_queue = (proj / "tasks" / "queues" / "priority_backlog.md").read_text(encoding="utf-8")
        assert f"- [ ] {priority_id}" in priority_queue
        assert "## Status\nopen" in (proj / "bugs" / f"{bug_id}.md").read_text(encoding="utf-8")
        assert "## Status\nwont-do" in bundle.read_text(encoding="utf-8")
        ledger_text = (proj / "auto-resolutions.md").read_text(encoding="utf-8")
        decision = (proj / "release-state.md").read_text(encoding="utf-8").split("## OVERWATCH Decision", 1)[1]
        assert f"reset (open): {priority_id}" in ledger_text
        assert f"reset (open): {priority_id}" in decision

    def test_squash_conflict_with_an_approval_gate_declines_and_touches_nothing(self, tmp_path: pathlib.Path) -> None:
        (
            kanban_root,
            proj,
            repo_path,
            version,
            halt_path,
            task_id,
            cm_task_id,
            bug_id,
        ) = _build_golden_fixture(tmp_path)
        halt_path.unlink()
        (proj / "tasks" / f"HUMAN-APPROVE-{version}-001").mkdir()

        outcome = resolve_squash_conflict("golden_project", str(kanban_root), version, repo_root=str(repo_path))

        assert outcome.status == DECLINED
        assert "approval_gate_present=True" in outcome.reason
        assert not cancel_landed(outcome, "golden_project", version)
        assert not (proj / "auto-resolutions.md").exists()
        assert f"## Active RC\n{version}" in (proj / "release-state.md").read_text(encoding="utf-8")
        assert "## State\nWORKING" in (proj / "tasks" / task_id / "status.md").read_text(encoding="utf-8")
        assert not halt_path.exists()


# ---------------------------------------------------------------------------
# Operator-HALT inviolability (Acceptance Criterion 6)
# ---------------------------------------------------------------------------


class TestOperatorHaltInviolability:
    def test_operator_halt_alongside_ship_policy_halt_declines_and_touches_nothing(
        self, tmp_path: pathlib.Path
    ) -> None:
        (
            kanban_root,
            proj,
            repo_path,
            version,
            halt_path,
            task_id,
            cm_task_id,
            bug_id,
        ) = _build_golden_fixture(tmp_path)

        # An operator-authored HALT sits at the GLOBAL scope alongside the
        # project-scoped ship-policy HALT.
        global_halt = kanban_root / "HALT"
        _write_operator_halt(global_halt)

        outcome = run_resolution_stage("golden_project", str(kanban_root))

        assert outcome.status == DECLINED
        assert "operator-authored HALT" in outcome.reason

        # Both HALT files untouched.
        assert halt_path.is_file()
        assert global_halt.is_file()

        # Nothing else touched: no ledger, Active RC still set, task untouched,
        # bug untouched.
        assert not (proj / "auto-resolutions.md").exists()
        release_state_text = (proj / "release-state.md").read_text(encoding="utf-8")
        assert f"## Active RC\n{version}" in release_state_text
        status_text = (proj / "tasks" / task_id / "status.md").read_text(encoding="utf-8")
        assert "## State\nWORKING" in status_text
        bug_text = (proj / "bugs" / f"{bug_id}.md").read_text(encoding="utf-8")
        assert "## Status\nassigned" in bug_text


# ---------------------------------------------------------------------------
# Fail-closed declines
# ---------------------------------------------------------------------------


class TestFailClosedDeclines:
    def test_no_halt_at_all_is_a_silent_no_op(self, tmp_path: pathlib.Path) -> None:
        kanban_root, proj, *_rest = _build_golden_fixture(tmp_path)
        (proj / "HALT").unlink()

        outcome = run_resolution_stage("golden_project", str(kanban_root))

        assert outcome.status == NO_OP
        assert not (proj / "overwatch" / "actions.log").exists()
        assert not (proj / "auto-resolutions.md").exists()

    def test_halt_present_but_not_cm_authored_declines(self, tmp_path: pathlib.Path) -> None:
        kanban_root, proj, *_rest = _build_golden_fixture(tmp_path)
        halt_path = proj / "HALT"
        _write_operator_halt(halt_path)

        outcome = run_resolution_stage("golden_project", str(kanban_root))

        assert outcome.status == DECLINED
        assert halt_path.is_file()
        assert not (proj / "auto-resolutions.md").exists()

    def test_active_rc_none_declines_and_leaves_halt_in_place(self, tmp_path: pathlib.Path) -> None:
        kanban_root, proj, repo_path, version, halt_path, *_rest = _build_golden_fixture(tmp_path)
        _write_release_state_md(proj, "none")

        outcome = run_resolution_stage("golden_project", str(kanban_root))

        assert outcome.status == DECLINED
        assert "Active RC is none" in outcome.reason
        assert halt_path.is_file()
        assert not (proj / "auto-resolutions.md").exists()

    def test_approval_gate_present_declines_and_leaves_halt_in_place(self, tmp_path: pathlib.Path) -> None:
        kanban_root, proj, repo_path, version, halt_path, *_rest = _build_golden_fixture(tmp_path)
        approve_task = proj / "tasks" / f"HUMAN-APPROVE-{version}-001"
        approve_task.mkdir(parents=True, exist_ok=True)
        (approve_task / "status.md").write_text("# Status\n\n## State\nBACKLOG\n", encoding="utf-8")

        outcome = run_resolution_stage("golden_project", str(kanban_root))

        assert outcome.status == DECLINED
        assert halt_path.is_file()
        assert not (proj / "auto-resolutions.md").exists()

    def test_unfiled_finding_declines_and_leaves_halt_in_place(self, tmp_path: pathlib.Path) -> None:
        kanban_root, proj, repo_path, version, halt_path, task_id, cm_task_id, bug_id = _build_golden_fixture(tmp_path)
        report_path = proj / "tasks" / "TESTER-20260727-001-verify" / "artifacts" / "report.md"
        report_path.write_text(
            "# TESTER Report\n\n### Finding 1: sample regression\n**Filed As:** none\n",
            encoding="utf-8",
        )

        outcome = run_resolution_stage("golden_project", str(kanban_root))

        assert outcome.status == DECLINED
        assert halt_path.is_file()
        assert not (proj / "auto-resolutions.md").exists()
        # The bug must NOT have been reset — the decline path never executes
        # any part of the drill.
        bug_text = (proj / "bugs" / f"{bug_id}.md").read_text(encoding="utf-8")
        assert "## Status\nassigned" in bug_text


# ---------------------------------------------------------------------------
# The ceiling — hard-block after repeated cancel-and-rebundle attempts
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# A commit only the remote's RC branch has counts like one in the dev tree
# ---------------------------------------------------------------------------

_REMOTE_PROJECT = "remote-lane"


def _git(repo: pathlib.Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, check=True).stdout.strip()


def _build_pushing_fixture(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, push: str = "true") -> tuple:
    """The golden fixture on a registered project whose dev tree has a bare
    remote holding its main and RC branches. Returns (kanban_root, proj,
    repo_path, origin, version, halt_path, bug_id)."""
    monkeypatch.delenv("PGAI_AGENT_ROLE", raising=False)
    kanban_root, proj, repo_path, version, halt_path, _task, _cm_task, bug_id = _build_golden_fixture(
        tmp_path, _REMOTE_PROJECT
    )
    origin = tmp_path / "origin.git"
    subprocess.run(["git", "init", "-q", "--bare", "--initial-branch=ai_main", str(origin)], check=True)
    _git(repo_path, "remote", "add", "origin", str(origin))
    _git(repo_path, "push", "-q", "origin", "ai_main", f"ai_rc/{version}")
    cfg = proj / "project.cfg"
    cfg.write_text(cfg.read_text(encoding="utf-8").replace("push_to_remote = false", f"push_to_remote = {push}"))
    (kanban_root / "projects.cfg").write_text(f"[project:{_REMOTE_PROJECT}]\npriority = 1\n", encoding="utf-8")
    return kanban_root, proj, repo_path, origin, version, halt_path, bug_id


def _push_hotfix(tmp_path: pathlib.Path, origin: pathlib.Path, version: str) -> str:
    """Commit a hotfix on the RC branch in another clone and push it; return its commit."""
    mine = tmp_path / "operator-clone"
    subprocess.run(["git", "clone", "-q", str(origin), str(mine)], check=True)
    _git(mine, "config", "user.email", "operator@pgai.local")
    _git(mine, "config", "user.name", "Operator")
    _git(mine, "checkout", "-q", f"ai_rc/{version}")
    (mine / "hotfix.txt").write_text("fix\n", encoding="utf-8")
    _git(mine, "add", "hotfix.txt")
    _git(mine, "commit", "-q", "-m", "operator hotfix")
    _git(mine, "push", "-q", "origin", f"ai_rc/{version}")
    return _git(mine, "rev-parse", "HEAD")


def _holds(repo: pathlib.Path, branch: str, commit: str) -> bool:
    return (
        subprocess.run(["git", "-C", str(repo), "merge-base", "--is-ancestor", commit, branch], capture_output=True)
        .returncode
        == 0
    )


class TestRemoteOnlyHotfixStopsTheCancel:
    def test_a_hotfix_pushed_to_the_remote_rc_branch_declines_and_both_branches_keep_it(
        self, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        kanban_root, proj, repo_path, origin, version, halt_path, _bug = _build_pushing_fixture(tmp_path, monkeypatch)
        hotfix = _push_hotfix(tmp_path, origin, version)

        outcome = run_resolution_stage(_REMOTE_PROJECT, str(kanban_root))

        assert outcome.status == DECLINED, outcome.reason
        assert "operator_commits_in_lineage=True" in outcome.reason
        assert halt_path.is_file()
        assert "## Active RC\nv2.0.1" in (proj / "release-state.md").read_text(encoding="utf-8")
        assert _holds(repo_path, f"ai_rc/{version}", hotfix)
        assert _holds(origin, f"ai_rc/{version}", hotfix)
        log = (proj / "overwatch" / "actions.log").read_text(encoding="utf-8")
        assert "operator_commits_in_lineage=True" in log

    def test_without_a_hotfix_the_release_is_cancelled_and_rebundled_as_before(
        self, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        kanban_root, proj, repo_path, origin, version, halt_path, bug_id = _build_pushing_fixture(tmp_path, monkeypatch)

        outcome = run_resolution_stage(_REMOTE_PROJECT, str(kanban_root))

        assert outcome.status == EXECUTED, outcome.reason
        assert not halt_path.exists()
        assert "## Status\nopen" in (proj / "bugs" / f"{bug_id}.md").read_text(encoding="utf-8")
        assert _git(origin, "branch", "--list", f"ai_rc/{version}") == ""

    def test_a_project_that_does_not_push_fetches_nothing(
        self, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        kanban_root, _proj, repo_path, origin, version, _halt, _bug = _build_pushing_fixture(
            tmp_path, monkeypatch, push="false"
        )
        hotfix = _push_hotfix(tmp_path, origin, version)

        run_resolution_stage(_REMOTE_PROJECT, str(kanban_root))

        assert subprocess.run(["git", "-C", str(repo_path), "cat-file", "-e", hotfix], capture_output=True).returncode
        assert _holds(origin, f"ai_rc/{version}", hotfix)

    def test_an_unreachable_remote_leaves_the_branch_and_the_items_as_they_were(
        self, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        kanban_root, proj, repo_path, _origin, version, halt_path, bug_id = _build_pushing_fixture(
            tmp_path, monkeypatch
        )
        _git(repo_path, "remote", "set-url", "origin", str(tmp_path / "no-such-remote.git"))

        outcome = run_resolution_stage(_REMOTE_PROJECT, str(kanban_root))

        assert outcome.status == DECLINED, outcome.reason
        assert "RC cancel FAILED" in outcome.reason
        assert _git(repo_path, "branch", "--list", f"ai_rc/{version}") != ""
        assert halt_path.is_file()
        assert "## Status\nassigned" in (proj / "bugs" / f"{bug_id}.md").read_text(encoding="utf-8")

    @pytest.mark.parametrize("local_shape", ["went-apart", "checked-out"])
    def test_remote_commits_that_cannot_be_taken_decline_naming_the_remote_branch(
        self, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, local_shape: str
    ) -> None:
        kanban_root, proj, repo_path, origin, version, halt_path, _bug = _build_pushing_fixture(tmp_path, monkeypatch)
        hotfix = _push_hotfix(tmp_path, origin, version)
        _git(repo_path, "checkout", "-q", f"ai_rc/{version}")
        if local_shape == "went-apart":
            (repo_path / "local.txt").write_text("local\n", encoding="utf-8")
            _git(repo_path, "add", "local.txt")
            _git(repo_path, "commit", "-q", "-m", "direct commit in the dev tree")
            _git(repo_path, "checkout", "-q", "ai_main")

        outcome = run_resolution_stage(_REMOTE_PROJECT, str(kanban_root))

        assert outcome.status == DECLINED, outcome.reason
        assert f"origin/ai_rc/{version}" in outcome.reason
        assert f"origin/ai_rc/{version}" in (proj / "overwatch" / "actions.log").read_text(encoding="utf-8")
        assert halt_path.is_file()
        assert _git(repo_path, "branch", "--list", f"ai_rc/{version}") != ""
        assert _holds(origin, f"ai_rc/{version}", hotfix)
        assert not _holds(repo_path, f"ai_rc/{version}", hotfix)

    @pytest.mark.parametrize("with_hotfix", [False, True], ids=["clean-remote-branch", "hotfix-on-remote"])
    def test_a_dev_tree_without_the_rc_branch_takes_the_remotes_and_judges_it(
        self, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, with_hotfix: bool
    ) -> None:
        kanban_root, _proj, repo_path, origin, version, halt_path, _bug = _build_pushing_fixture(tmp_path, monkeypatch)
        hotfix = _push_hotfix(tmp_path, origin, version) if with_hotfix else ""
        _git(repo_path, "branch", "-D", f"ai_rc/{version}")

        outcome = run_resolution_stage(_REMOTE_PROJECT, str(kanban_root))

        if with_hotfix:
            assert outcome.status == DECLINED, outcome.reason
            assert "operator_commits_in_lineage=True" in outcome.reason
            assert _holds(repo_path, f"ai_rc/{version}", hotfix) and _holds(origin, f"ai_rc/{version}", hotfix)
            assert halt_path.is_file()
        else:
            assert outcome.status == EXECUTED, outcome.reason
            assert not halt_path.exists()


def _build_ceiling_fixture(tmp_path: pathlib.Path, project_name: str = "ceiling_project"):
    """Build a fixture whose facts otherwise match the golden row EXCEPT the
    active RC's own attempt count equals the configured ceiling (3), and two
    earlier cancelled attempts for the same bundle family exist in
    release-state/history/ plus two still-pending ledger entries for that
    family — the shape "third consecutive failure of one bundle family"
    (requirements v2.0.0 Acceptance Criterion 3) that must HALT-hard with
    the full attempt history rather than execute a fourth cancel drill.
    """
    version = "v2.0.3"
    repo_path = tmp_path / "dev_repo"
    _init_git_repo(repo_path, "ai_main", f"ai_rc/{version}")

    kanban_root = _build_kanban_root(tmp_path, project_name, repo_path)
    proj = kanban_root / "projects" / project_name
    _write_release_state_md(proj, version)

    halt_path = proj / "HALT"
    _write_ship_policy_halt(halt_path)

    bug_id = "BUG-0001-foo"
    _write_bug(proj / "bugs", bug_id)
    (proj / "tasks" / "queues" / "bug_backlog.md").write_text(f"- [x] {bug_id}\n", encoding="utf-8")
    _write_bundle(proj / "requirements", version, [f"{bug_id}.md"], proj / "bugs")

    family_key = compute_family_key([f"{bug_id}.md"])

    state_dir = proj / "release-state"
    history_dir = state_dir / "history"
    history_dir.mkdir(parents=True, exist_ok=True)

    # Two prior attempts for this exact family, both cancelled — the retry
    # history a ceiling decline's block text must surface in full.
    (history_dir / "v2.0.1-cancelled-2026-07-25T00-00-00Z.json").write_text(
        json.dumps({"rc": "v2.0.1", "attempt": 1, "outcome": "cancelled", "family_key": family_key}),
        encoding="utf-8",
    )
    (history_dir / "v2.0.2-cancelled-2026-07-26T00-00-00Z.json").write_text(
        json.dumps({"rc": "v2.0.2", "attempt": 2, "outcome": "cancelled", "family_key": family_key}),
        encoding="utf-8",
    )

    # The active RC's own per-RC state: attempt 3, the configured ceiling
    # (_build_kanban_root writes [release] max_rc_retries = 3 in both
    # kanban.cfg and project.cfg).
    (state_dir / f"{version}.json").write_text(
        json.dumps({"rc": version, "attempt": 3, "outcome": "in_progress", "family_key": family_key}),
        encoding="utf-8",
    )

    task_id = "CODER-20260727-101-fix-something"
    _write_task(proj / "tasks", task_id, version, "WORKING")
    cm_task_id = "CM-20260727-002-open"
    _write_task(proj / "tasks", cm_task_id, version, "BLOCKED", role="CM")
    _write_tester_report(proj / "tasks", "TESTER-20260727-002-verify", version, bug_id + ".md")

    # Seed the ledger with the two prior resolution entries this family's
    # story already carries — both still "pending" (never backfilled), the
    # shape a real installation would be in after two cancel-and-rebundle
    # cycles that have not yet reached a terminal outcome.
    ledger_path = ledger_path_for_project(str(kanban_root), project_name)
    entry1_id = append_entry(
        ledger_path,
        LedgerEntry(
            timestamp="2026-07-25T00:00:00Z",
            rc="v2.0.1",
            attempt_from=1,
            attempt_to=2,
            trigger="ship-policy-halt",
            matrix_row="CANCEL-AND-REBUNDLE",
            findings=[bug_id],
            actions_taken=["cm-cancel-rc.sh --project ceiling_project --key v2.0.1 --yes"],
            evidence_paths=[],
            family_key=family_key,
        ),
    )
    entry2_id = append_entry(
        ledger_path,
        LedgerEntry(
            timestamp="2026-07-26T00:00:00Z",
            rc="v2.0.2",
            attempt_from=2,
            attempt_to=3,
            trigger="ship-policy-halt",
            matrix_row="CANCEL-AND-REBUNDLE",
            findings=[bug_id],
            actions_taken=["cm-cancel-rc.sh --project ceiling_project --key v2.0.2 --yes"],
            evidence_paths=[],
            family_key=family_key,
        ),
    )

    return (
        kanban_root,
        proj,
        repo_path,
        version,
        halt_path,
        task_id,
        cm_task_id,
        bug_id,
        ledger_path,
        entry1_id,
        entry2_id,
    )


class TestCeilingReached:
    def test_attempt_at_ceiling_declines_with_full_history_and_no_drill_action(self, tmp_path: pathlib.Path) -> None:
        (
            kanban_root,
            proj,
            repo_path,
            version,
            halt_path,
            task_id,
            cm_task_id,
            bug_id,
            ledger_path,
            entry1_id,
            entry2_id,
        ) = _build_ceiling_fixture(tmp_path)

        outcome = run_resolution_stage("ceiling_project", str(kanban_root))

        # AC1: attempts == ceiling yields HALT-hard with no cancel action.
        assert outcome.status == DECLINED, outcome.reason
        assert not outcome.ledger_entry_id
        assert not outcome.actions_taken

        # AC2: block text carries the full attempt history for the family —
        # requirements v2.0.0 Goal 4's own example shape.
        assert "attempt 3/3" in outcome.reason
        assert "v2.0.1" in outcome.reason
        assert "v2.0.2" in outcome.reason
        assert "prior attempts cancelled for" in outcome.reason

        # No cancel/reversible action taken — every piece of the drill left
        # exactly as the fixture set it up.
        assert halt_path.is_file()
        release_state_text = (proj / "release-state.md").read_text(encoding="utf-8")
        assert f"## Active RC\n{version}" in release_state_text
        status_text = (proj / "tasks" / task_id / "status.md").read_text(encoding="utf-8")
        assert "## State\nWORKING" in status_text
        cm_status_text = (proj / "tasks" / cm_task_id / "status.md").read_text(encoding="utf-8")
        assert "## State\nBLOCKED" in cm_status_text
        bug_text = (proj / "bugs" / f"{bug_id}.md").read_text(encoding="utf-8")
        assert "## Status\nassigned" in bug_text
        backlog_text = (proj / "tasks" / "queues" / "bug_backlog.md").read_text(encoding="utf-8")
        assert f"[x] {bug_id}" in backlog_text
        bundle_text = (proj / "requirements" / f"{version}-bugfix-bundle-20260727.md").read_text(encoding="utf-8")
        assert "## Status\nrunning" in bundle_text

        # No NEW ledger entry written; the family's two existing entries are
        # backfilled to CEILING-BLOCKED — closing that family's story.
        entries = parse_entries(str(ledger_path))
        assert len(entries) == 2
        for entry in entries:
            assert entry["outcome"] == "CEILING-BLOCKED"

        # Action log carries the same narrated reason (auditable decline).
        action_log = (proj / "overwatch" / "actions.log").read_text(encoding="utf-8")
        assert "attempt 3/3" in action_log

    def test_second_call_after_ceiling_decline_is_idempotent(self, tmp_path: pathlib.Path) -> None:
        """A repeat firing on the same still-blocked state must not error on
        the already-backfilled ledger entries (backfill_family_outcome is
        idempotent — see ledger.py)."""
        kanban_root, proj, *_rest = _build_ceiling_fixture(tmp_path)

        first = run_resolution_stage("ceiling_project", str(kanban_root))
        assert first.status == DECLINED

        second = run_resolution_stage("ceiling_project", str(kanban_root))
        assert second.status == DECLINED
        assert "attempt 3/3" in second.reason


class TestOperatorRequirementsFileCountsTowardTheCeiling:
    def test_a_third_rc_from_the_same_requirements_file_declines_at_the_ceiling(self, tmp_path: pathlib.Path) -> None:
        kanban_root, proj, repo_path, version, halt_path, task_id, _cm_task, _bug = _build_golden_fixture(
            tmp_path, project_name="operator_ceiling"
        )
        requirements = proj / "requirements"
        (requirements / f"{version}-bugfix-bundle-20260727.md").unlink()
        req_path = requirements / f"{version}-add-widget.md"
        req_path.write_text(
            f"# Requirements: {version} add widget\n\n## Status\nrunning\n\n## Target Version\n{version}\n",
            encoding="utf-8",
        )
        state_dir = proj / "release-state"
        (state_dir / f"{version}.json").unlink()
        (state_dir / "history").mkdir()
        # Two earlier RCs from this file, each opened as open-rc.sh opens one
        # and then cancelled.
        for round_number in (1, 2):
            family = compute_bundle_family(str(requirements), version, str(state_dir))
            assert family["attempt"] == round_number and family["cargo"] == []
            (state_dir / "history" / f"{version}-cancelled-{round_number}.json").write_text(
                json.dumps(
                    dict(rc=version, attempt=round_number, outcome="cancelled", family_key=family["family_key"])
                ),
                encoding="utf-8",
            )
        family = compute_bundle_family(str(requirements), version, str(state_dir))
        (state_dir / f"{version}.json").write_text(
            json.dumps(
                dict(rc=version, attempt=family["attempt"], outcome="in_progress", family_key=family["family_key"])
            ),
            encoding="utf-8",
        )

        outcome = run_resolution_stage("operator_ceiling", str(kanban_root))

        assert family["attempt"] == 3 and family["family_key"]
        assert outcome.status == DECLINED, outcome.reason
        assert "ceiling reached: attempt 3/3" in outcome.reason
        assert family["family_key"] in outcome.reason
        assert not outcome.actions_taken and halt_path.is_file()
        assert "## Status\nrunning" in req_path.read_text(encoding="utf-8")
        assert "## State\nWORKING" in (proj / "tasks" / task_id / "status.md").read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# Missing ceiling config fails loud
# ---------------------------------------------------------------------------


class TestMissingCeilingConfigFailsLoud:
    def test_missing_max_rc_retries_declines_loudly_with_no_action(self, tmp_path: pathlib.Path) -> None:
        (
            kanban_root,
            proj,
            repo_path,
            version,
            halt_path,
            task_id,
            cm_task_id,
            bug_id,
        ) = _build_golden_fixture(tmp_path, project_name="noceiling_project")

        # Strip [release] max_rc_retries from BOTH config sources — the one
        # fact resolution_matrix.py never silently defaults (requirements
        # Goal 4: "Fail-loud if the key is absent when the resolver needs it").
        (kanban_root / "kanban.cfg").write_text("[paths]\n\n[chain]\npm_mode = automatic\n", encoding="utf-8")
        (proj / "project.cfg").write_text(
            "[project]\n"
            "project_name = noceiling_project\n"
            f"dev_tree_path = {repo_path}\n"
            "branch_prefix = ai_\n"
            "push_to_remote = false\n",
            encoding="utf-8",
        )

        outcome = run_resolution_stage("noceiling_project", str(kanban_root))

        assert outcome.status == DECLINED
        assert "max_rc_retries is required but absent" in outcome.reason
        assert not outcome.actions_taken

        # No action taken: HALT, task state, and bug all untouched.
        assert halt_path.is_file()
        status_text = (proj / "tasks" / task_id / "status.md").read_text(encoding="utf-8")
        assert "## State\nWORKING" in status_text
        bug_text = (proj / "bugs" / f"{bug_id}.md").read_text(encoding="utf-8")
        assert "## Status\nassigned" in bug_text
        assert not (proj / "auto-resolutions.md").exists()

        # The failure is narrated (loud), not silent — the exact CeilingConfigError
        # text lands in the OVERWATCH action log for operator visibility.
        action_log = (proj / "overwatch" / "actions.log").read_text(encoding="utf-8")
        assert "max_rc_retries is required but absent" in action_log


# ---------------------------------------------------------------------------
# Sub-ceiling attempts remain eligible for the matched resolution
# ---------------------------------------------------------------------------


class TestSubCeilingRemainsEligible:
    def test_attempt_below_ceiling_still_executes_matched_resolution(self, tmp_path: pathlib.Path) -> None:
        (
            kanban_root,
            proj,
            repo_path,
            version,
            halt_path,
            task_id,
            cm_task_id,
            bug_id,
        ) = _build_golden_fixture(tmp_path, project_name="subceiling_project")

        # Second attempt of three (ceiling 3) — still below the ceiling, so
        # the golden row must still match and execute.
        (proj / "release-state" / f"{version}.json").write_text(
            json.dumps({"rc": version, "attempt": 2, "outcome": "in_progress", "family_key": None}),
            encoding="utf-8",
        )

        outcome = run_resolution_stage("subceiling_project", str(kanban_root))

        assert outcome.status == EXECUTED, outcome.reason
        ledger_text = (proj / "auto-resolutions.md").read_text(encoding="utf-8")
        assert "attempt 2 → 3" in ledger_text or "attempt 2 -> 3" in ledger_text
        assert not halt_path.exists()


# ---------------------------------------------------------------------------
# classify_halt_file unit coverage
# ---------------------------------------------------------------------------


def _project_halt_path(tmp_path: pathlib.Path) -> pathlib.Path:
    """A project-scoped HALT path; the kanban root's own HALT is always the operator's."""
    project_dir = tmp_path / "projects" / "demo"
    project_dir.mkdir(parents=True, exist_ok=True)
    return project_dir / "HALT"


class TestClassifyHaltFile:
    def test_absent_file(self, tmp_path: pathlib.Path) -> None:
        assert classify_halt_file(str(_project_halt_path(tmp_path))) == "absent"

    @pytest.mark.parametrize(
        "writer, expected",
        [
            pytest.param(_write_ship_policy_halt, "ship-policy", id="ship_policy_header"),
            pytest.param(_write_operator_halt, "operator", id="operator_content"),
        ],
    )
    def test_classify_by_content(self, tmp_path: pathlib.Path, writer, expected: str) -> None:
        path = _project_halt_path(tmp_path)
        writer(path)
        assert classify_halt_file(str(path)) == expected

    def test_empty_file_is_operator(self, tmp_path: pathlib.Path) -> None:
        path = _project_halt_path(tmp_path)
        path.write_text("", encoding="utf-8")
        assert classify_halt_file(str(path)) == "operator"

    def test_kanban_root_halt_with_a_cm_header_is_operator(self, tmp_path: pathlib.Path) -> None:
        path = tmp_path / "HALT"
        _write_ship_policy_halt(path)
        assert classify_halt_file(str(path)) == "operator"
