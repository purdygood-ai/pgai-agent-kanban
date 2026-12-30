"""
test_rc_lifecycle.py
====================
Integration tests for the RC lifecycle: cm-open-rc → coder merge → tester verify
→ cm-release.

These tests exercise the real CM scripts end-to-end against temporary kanban trees
and temporary git repositories.  No seam is mocked — each test stands up a real
tree, runs real scripts, and asserts on the resulting on-disk state (branches, tags,
release-state.md, main contents).

Coverage:
  - Full open-rc → coder merge → cm-release path produces correct tag/branch state
  - Branch-prefix isolation: branch_prefix= in project.cfg is applied to all
    git branches (rc/<v>, main → prefix_rc/prefix_v, prefix_main, etc.)
  - Idempotent release re-run: a second cm-release.sh invocation does not corrupt
    the already-shipped state
  - Local-only vs push behavior: push_to_remote=false keeps the RC branch local
    (not pushed to origin); push_to_remote=true pushes to a local bare remote
  - Fidelity gate: post-squash diff between RC and main halts the release when
    main received a commit mid-RC; passes cleanly when no divergence exists;
    either way out the stop's HALT file prints, run as printed, ships the
    next release
  - Resuming an interrupted close: a release killed after its tag (the RC
    branch gone, the close marker left) is finished by the next run from the
    marker's saved state, matching an uninterrupted run; another version named
    as Active RC refuses with one inbox entry and no other write; a tag that
    is absent, no marker, or --decide-only stops at Step 2 as before; a tag
    main has moved past writes one inbox entry naming the steps not done,
    once per marker, then stops at Step 2
  - The release kill matrix: release.sh SIGKILLed (its whole process group,
    by PATH shims for git and python3) after the squash commit, the notes
    commit, the tag, each post-tag step's close-marker entry, and the own
    command of Steps 11, 12, 13c and 15, on a local-only lane and on one
    pushing to a local bare remote; each re-run exits 0, leaves no marker and
    matches an uninterrupted release of the same lane, remote refs included.
    Killed after each Step 12 post-write or the Push Lag Event but before its
    step is listed, the re-run appends no second record or inbox entry
  - Resuming an interrupted open: open-rc.sh killed after each of its steps is
    finished by a re-run with the same task id, matching an uninterrupted open;
    another task id, no task id, or another version refuses as before; the tag
    and version guards still refuse; a resumed run that fails rolls back only
    what it created itself
  - The exit table: release.sh's ship (0), plain failure (1), HALT (1, or 7
    with --detailed-exit, writing the HALT file, HALT Event and inbox entry
    either way) and requeue (4), and open-rc.sh's open (0), refusals (1) and
    second open RC (1, or 8 with --detailed-exit), each with and without the
    flag; under PGAI_CM_DIAGNOSIS=1 both scripts refuse with 1, naming the
    task's own operation log and writing nothing, while --help still runs and lists
    every exit code and the flag

Design notes:
  - All tests use pytest's tmp_path for scratch.  No bare /tmp paths.
  - Each test is self-contained and produces no state visible to other tests.
  - Test names describe the behavior under test; no bug IDs, version numbers,
    or gate tokens appear in function names (roles/TESTER.md Anti-pattern 6).
  - The "dev tree" in every test is a local temp git repo, never the live repo.
  - Push tests use a local bare git repo as the remote — no real network access.
  - Because cm-open-rc.sh unconditionally fetches and pulls from origin (even
    with push_to_remote=false), all tests use a local bare repo as origin.
    The push_to_remote=false tests verify the RC branch is NOT pushed to origin;
    the push_to_remote=true tests verify that it IS.
"""

from __future__ import annotations

import hashlib
import json
import os
import pathlib
import re
import shutil
import subprocess

import pytest
from pgai_agent_kanban.ops.context import OpsContext
from pgai_agent_kanban.overwatch import inbox as operator_inbox
from tests.fixtures.binary_guard import require_binary
from tests.fixtures.real_command import real_command
from tests.fixtures.section_reader_modules import copy_section_reader_modules


@pytest.fixture(autouse=True)
def _require_git() -> None:
    """Skip every test in this module when git is not on PATH.

    Every test here builds, inspects, or drives a real git repository; a
    module-wide autouse guard keeps that requirement in one place instead
    of repeating a per-test check at each git-dependent call site.
    """
    require_binary("git", label="rc-lifecycle")


# ---------------------------------------------------------------------------
# Path helpers — resolve from this file's own location.
#
# File structure:
#   team/tests/integration/test_rc_lifecycle.py
#                    └── team/tests/integration/    (this file)
#                        └── team/tests/
#                            └── team/
#                                └── <dev-tree-root>
# ---------------------------------------------------------------------------
_TEAM_DIR = pathlib.Path(__file__).parent.parent.parent  # team/
_SCRIPTS_DIR = _TEAM_DIR / "scripts"
_CM_SCRIPTS_DIR = _SCRIPTS_DIR / "cm"
_KANBAN_PY_DIR = _TEAM_DIR / "pgai_agent_kanban"

_OPEN_RC_SCRIPT = _CM_SCRIPTS_DIR / "open-rc.sh"
_RELEASE_SCRIPT = _CM_SCRIPTS_DIR / "release.sh"


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


def _init_git_repo_with_remote(
    repo_path: pathlib.Path,
    bare_remote: pathlib.Path,
    *,
    main_branch: str = "main",
) -> None:
    """Initialise a local git repo with a single trunk branch and a local bare remote.

    Creates:
      - A bare git repo at *bare_remote* acting as 'origin'
      - A non-bare git repo at *repo_path* with an initial commit on *main_branch*,
        pushed to *bare_remote*

    All git config is repo-local (--local) so no ~/.gitconfig is touched.

    Args:
        repo_path:    Directory to initialise as a non-bare git repo.
        bare_remote:  Directory to initialise as a bare repo ('origin').
        main_branch:  Name for the main/trunk branch (default: 'main').
    """
    bare_remote.mkdir(parents=True, exist_ok=True)
    repo_path.mkdir(parents=True, exist_ok=True)

    # Initialise the bare remote first.
    subprocess.run(
        ["git", "init", "--bare", str(bare_remote)],
        capture_output=True,
        check=True,
    )

    # Initialise the non-bare repo.
    subprocess.run(
        ["git", "-C", str(repo_path), "init", f"--initial-branch={main_branch}"],
        capture_output=True,
        check=True,
    )
    subprocess.run(
        ["git", "-C", str(repo_path), "config", "--local", "user.email", "test@pgai.local"],
        capture_output=True,
        check=True,
    )
    subprocess.run(
        ["git", "-C", str(repo_path), "config", "--local", "user.name", "PGAI Test"],
        capture_output=True,
        check=True,
    )

    # Create an initial commit on main_branch.
    (repo_path / "README.md").write_text("# Test repo\n", encoding="utf-8")
    # release-notes/PUBLISHED: required by the changelog writer (load_published_manifest).
    # An empty file is valid — it means no versions have been publicly released yet.
    (repo_path / "release-notes").mkdir(parents=True, exist_ok=True)
    (repo_path / "release-notes" / "PUBLISHED").write_text("", encoding="utf-8")
    subprocess.run(
        ["git", "-C", str(repo_path), "add", "README.md", "release-notes/PUBLISHED"],
        capture_output=True,
        check=True,
    )
    subprocess.run(
        ["git", "-C", str(repo_path), "commit", "-m", "Initial commit"],
        capture_output=True,
        check=True,
    )

    # Add the bare remote and push main_branch.
    subprocess.run(
        ["git", "-C", str(repo_path), "remote", "add", "origin", str(bare_remote)],
        capture_output=True,
        check=True,
    )
    subprocess.run(
        ["git", "-C", str(repo_path), "push", "origin", main_branch],
        capture_output=True,
        check=True,
    )


def _build_kanban_root_for_rc(
    parent: pathlib.Path,
    project_name: str,
    repo_path: pathlib.Path,
    *,
    push_to_remote: str = "false",
    branch_prefix: str = "",
) -> pathlib.Path:
    """Build a minimal kanban root configured for RC lifecycle testing.

    Creates the directories and config files that cm-open-rc.sh and cm-release.sh
    need: kanban.cfg, projects.cfg, project.cfg, and release-state.md (idle).

    The project.cfg points to *repo_path* as the dev_tree_path, so the CM scripts
    operate against the caller's temp git repo.

    Args:
        parent:         Parent directory for the kanban root.
        project_name:   Name of the project (used in projects.cfg and project.cfg).
        repo_path:      Path to the temp git repo (used as dev_tree_path in project.cfg).
        push_to_remote: 'true' or 'false' for [project] push_to_remote.
        branch_prefix:  Optional branch prefix (e.g. 'ai_') for hybrid installs.

    Returns:
        pathlib.Path — the kanban root.
    """
    root = parent / "kanban_root"
    root.mkdir(parents=True, exist_ok=True)

    # --- kanban.cfg ---
    (root / "kanban.cfg").write_text(
        "[paths]\n"
        "\n"
        "[chain]\n"
        "pm_mode = automatic\n"
        "\n"
        "[wake]\n"
        "max_tasks_per_wake = 1\n"
        "max_runtime_seconds = 600\n",
        encoding="utf-8",
    )

    # --- projects.cfg ---
    (root / "projects.cfg").write_text(
        f"[project:{project_name}]\n" "priority=1\n" f"description=RC lifecycle test project\n" "enabled=true\n",
        encoding="utf-8",
    )

    # --- Project directory ---
    proj = root / "projects" / project_name
    proj.mkdir(parents=True, exist_ok=True)

    # project.cfg points at the temp git repo
    prefix_line = f"branch_prefix = {branch_prefix}\n" if branch_prefix else ""
    (proj / "project.cfg").write_text(
        f"[project]\n"
        f"project_name = {project_name}\n"
        f"dev_tree_path = {repo_path}\n"
        f"git_repo_url = git@example.com:{project_name}.git\n"
        f"git_remote_name = origin\n"
        f"workflow_type = release\n"
        f"is_self_build = false\n"
        f"push_to_remote = {push_to_remote}\n"
        f"{prefix_line}"
        f"\n"
        f"[versioning]\n"
        f"max_patch = 99\n"
        f"max_minor = 9\n"
        f"max_major = 0\n",
        encoding="utf-8",
    )

    # release-state.md — idle (no active RC)
    (proj / "release-state.md").write_text(
        "# Release State\n\n"
        "## Active RC\n"
        "none\n\n"
        "## RC Opened At\n"
        "none\n\n"
        "## RC Opened By Task\n"
        "none\n",
        encoding="utf-8",
    )

    # release-state/ dir (for per-RC JSON)
    (proj / "release-state").mkdir(parents=True, exist_ok=True)

    # tasks/ and queues/ directories (release.sh scans them for TESTER tasks)
    (proj / "tasks" / "queues").mkdir(parents=True, exist_ok=True)

    # Runtime dirs expected by the scripts
    (root / "logs").mkdir(parents=True, exist_ok=True)
    (root / "locks").mkdir(parents=True, exist_ok=True)

    # Copy the Python helper modules CM scripts need via $KANBAN_ROOT/pgai_agent_kanban/cm/
    cm_py_dir = root / "pgai_agent_kanban" / "cm"
    cm_py_dir.mkdir(parents=True, exist_ok=True)

    src_cm_dir = _KANBAN_PY_DIR / "cm"
    for py_file in src_cm_dir.glob("*.py"):
        (cm_py_dir / py_file.name).write_text(py_file.read_text(encoding="utf-8"), encoding="utf-8")
    copy_section_reader_modules(cm_py_dir.parent)

    return root


def _run_cm_script(
    script_path: pathlib.Path,
    args: list[str],
    kanban_root: pathlib.Path,
    project_name: str,
    *,
    repo_root: pathlib.Path | None = None,
    extra_env: dict | None = None,
    timeout: int = 90,
    start_new_session: bool = False,
) -> subprocess.CompletedProcess:
    """Run a CM script against a temporary kanban root.

    Sets PGAI_AGENT_KANBAN_ROOT_PATH, KANBAN_ROOT, TEAM_ROOT, and PGAI_PROJECT_NAME
    so the script operates against the caller's temp tree, not the live install.
    REPO_ROOT is also set when provided (overrides project.cfg dev_tree_path lookup).

    Args:
        script_path:  Absolute path to the CM script to run.
        args:         Additional arguments to pass to the script.
        kanban_root:  The temp kanban root.
        project_name: Project to operate on.
        repo_root:    Optional path to the git repo (sets REPO_ROOT env var).
        extra_env:    Additional env overrides (caller wins).
        timeout:      Subprocess timeout in seconds.
        start_new_session: Run the script as the leader of its own process
                      group, so a shim may SIGKILL that group alone.

    Returns:
        subprocess.CompletedProcess with returncode, stdout, stderr.
    """
    base_env = dict(os.environ)
    base_env["PGAI_AGENT_KANBAN_ROOT_PATH"] = str(kanban_root)
    base_env["KANBAN_ROOT"] = str(kanban_root)
    base_env["TEAM_ROOT"] = str(kanban_root)
    base_env["PGAI_PROJECT_NAME"] = project_name
    if repo_root is not None:
        base_env["REPO_ROOT"] = str(repo_root)
    # Prevent live install configuration from leaking into the subprocess.
    base_env.pop("PGAI_DEV_TREE_PATH", None)
    # The scripts run as CM or an operator would: an inherited non-CM role
    # (the wake that launched pytest) would skip their remote checks.
    base_env.pop("PGAI_AGENT_ROLE", None)
    if extra_env:
        base_env.update(extra_env)

    return subprocess.run(
        ["bash", str(script_path)] + args,
        capture_output=True,
        text=True,
        env=base_env,
        cwd=str(kanban_root),
        timeout=timeout,
        start_new_session=start_new_session,
    )


def _git_local(repo_path: pathlib.Path, *args: str) -> str:
    """Run a git command in *repo_path* and return stripped stdout."""
    result = subprocess.run(
        ["git", "-C", str(repo_path)] + list(args),
        capture_output=True,
        text=True,
        check=True,
    )
    return result.stdout.strip()


def _git_branch_exists_local(repo_path: pathlib.Path, branch: str) -> bool:
    """Return True when *branch* exists as a local branch in *repo_path*."""
    result = subprocess.run(
        ["git", "-C", str(repo_path), "rev-parse", "--verify", f"refs/heads/{branch}"],
        capture_output=True,
        text=True,
    )
    return result.returncode == 0


def _git_tag_exists(repo_path: pathlib.Path, tag: str) -> bool:
    """Return True when *tag* exists in *repo_path*."""
    result = subprocess.run(
        ["git", "-C", str(repo_path), "rev-parse", "--verify", f"refs/tags/{tag}"],
        capture_output=True,
        text=True,
    )
    return result.returncode == 0


def _git_branch_exists_on_bare_remote(bare_remote: pathlib.Path, branch: str) -> bool:
    """Return True when *branch* exists in the bare remote repo."""
    result = subprocess.run(
        ["git", "-C", str(bare_remote), "branch", "--list", branch],
        capture_output=True,
        text=True,
    )
    return branch in result.stdout


def _git_tag_exists_on_bare_remote(bare_remote: pathlib.Path, tag: str) -> bool:
    """Return True when *tag* exists in the bare remote repo."""
    result = subprocess.run(
        ["git", "-C", str(bare_remote), "tag", "--list", tag],
        capture_output=True,
        text=True,
    )
    return tag in result.stdout


def _simulate_coder_work(
    repo_path: pathlib.Path,
    rc_branch: str,
    return_branch: str = "main",
    commit_message: str = "feat: add feature for release",
) -> None:
    """Simulate a CODER task: add a commit on the RC branch.

    Checks out *rc_branch*, adds a new file, commits, and returns to
    *return_branch* (main by default — single-lane flow has no develop).

    Args:
        repo_path:      Path to the temp git repo.
        rc_branch:      Name of the RC branch to commit on.
        return_branch:  Branch to return to after the commit (default: 'main').
        commit_message: Commit message for the simulated coder work.
    """
    _git_local(repo_path, "checkout", rc_branch)
    (repo_path / "feature.txt").write_text("feature content\n", encoding="utf-8")
    _git_local(repo_path, "add", "feature.txt")
    _git_local(repo_path, "commit", "-m", commit_message)
    _git_local(repo_path, "checkout", return_branch)


def _add_tester_task(
    kanban_root: pathlib.Path,
    project_name: str,
    version: str,
    state: str = "DONE",
    recommendation: str = "PASS",
    systemic_risk: str = "low",
    task_id_suffix: str = "001",
    blockers: str | None = None,
) -> pathlib.Path:
    """Add a synthetic TESTER task folder to the project's tasks directory.

    Creates a minimal TESTER task folder with README.md and status.md that
    cm-release.sh will discover when looking for a TESTER task for this version.
    An artifacts/report.md is also created so cm-release.sh can read the
    Recommendation and Systemic Risk fields.

    Args:
        kanban_root:    The temp kanban root.
        project_name:   Project the task belongs to.
        version:        Release version this task covers (e.g. "v0.1.0").
        state:          Task state (e.g. "DONE", "BLOCKED").
        recommendation: TESTER recommendation (e.g. "PASS").
        systemic_risk:  Systemic risk level (e.g. "low", "high").
        task_id_suffix: The zero-padded sequence segment of the task ID (e.g.
                         "005", "011"). Lets a test create more than one TESTER
                         task for the same Release Version with a controlled
                         lexicographic/creation order — this is how RCs that
                         are cancelled and re-cut end up with multiple TESTER
                         attempts (roles/PM.md "RC immutability").
        blockers:       When given, status.md carries it as ``## Blockers``
                         (a BLOCKED task's block cause); omitted otherwise.

    Returns:
        pathlib.Path — the created task directory.
    """
    version_slug = version.replace(".", "-")
    task_id = f"TESTER-20260101-{task_id_suffix}-verify-{version_slug}"
    tasks_dir = kanban_root / "projects" / project_name / "tasks"
    task_dir = tasks_dir / task_id
    (task_dir / "artifacts").mkdir(parents=True, exist_ok=True)

    (task_dir / "README.md").write_text(
        f"# {task_id}\n\n" f"## Role\nTESTER\n\n" f"## Release Version\n{version}\n",
        encoding="utf-8",
    )

    blockers_section = f"\n## Blockers\n{blockers}\n" if blockers is not None else ""
    (task_dir / "status.md").write_text(
        f"# Status\n\n"
        f"## State\n{state}\n\n"
        f"## Summary\nIntegration test synthetic TESTER task.\n"
        f"{blockers_section}",
        encoding="utf-8",
    )

    (task_dir / "artifacts" / "report.md").write_text(
        f"# TESTER Report for {version}\n\n"
        f"## Recommendation\n{recommendation}\n\n"
        f"## Systemic Risk\n{systemic_risk}\n\n"
        f"## Summary\nAll checks passed.\n",
        encoding="utf-8",
    )

    return task_dir


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


class TestFullRCLifecycleLocalOnly:
    """Full RC lifecycle with push_to_remote=false — local git state, no remote push."""

    def test_full_lifecycle_produces_release_tag_on_main(self, tmp_path: pathlib.Path) -> None:
        """open-rc → coder merge → cm-release produces a version tag on main.

        Running cm-open-rc.sh followed by a simulated coder commit and then
        cm-release.sh must result in a git tag (the release version) applied to
        the main branch.  This is the end-to-end RC lifecycle's central assertion:
        the tag on main is the canonical record that a version was shipped.

        push_to_remote=false: a local bare repo satisfies the origin fetch/pull
        requirements of cm-open-rc.sh, but the RC branch itself is NOT pushed there.
        """
        version = "v0.1.0"
        project_name = "lifecycle-test"

        bare_remote = tmp_path / "bare_remote.git"
        repo_path = tmp_path / "dev_repo"
        _init_git_repo_with_remote(repo_path, bare_remote)

        kanban_root = _build_kanban_root_for_rc(tmp_path, project_name, repo_path, push_to_remote="false")

        # Step 1: Open the RC.
        result = _run_cm_script(
            _OPEN_RC_SCRIPT,
            [version],
            kanban_root,
            project_name,
            repo_root=repo_path,
        )
        assert result.returncode == 0, f"cm-open-rc.sh failed.\nstdout: {result.stdout}\nstderr: {result.stderr}"

        rc_branch = f"rc/{version}"
        assert _git_branch_exists_local(repo_path, rc_branch), (
            f"RC branch '{rc_branch}' was not created after cm-open-rc.sh.\n"
            f"stdout: {result.stdout}\nstderr: {result.stderr}"
        )

        # Step 2: Simulate coder work — add a commit on the RC branch.
        _simulate_coder_work(repo_path, rc_branch)

        # Step 3: Run cm-release.sh to close the RC.
        result = _run_cm_script(
            _RELEASE_SCRIPT,
            [],
            kanban_root,
            project_name,
            repo_root=repo_path,
        )
        assert result.returncode == 0, f"cm-release.sh failed.\nstdout: {result.stdout}\nstderr: {result.stderr}"

        # Assert: the release tag exists locally.
        assert _git_tag_exists(repo_path, version), (
            f"Release tag '{version}' not found after cm-release.sh.\n"
            f"stdout: {result.stdout}\nstderr: {result.stderr}"
        )

        # Assert: the RC branch was deleted locally.
        assert not _git_branch_exists_local(repo_path, rc_branch), (
            f"RC branch '{rc_branch}' still exists after cm-release.sh (should be deleted).\n"
            f"stdout: {result.stdout}\nstderr: {result.stderr}"
        )

    def test_full_lifecycle_clears_active_rc_in_release_state(self, tmp_path: pathlib.Path) -> None:
        """After cm-release.sh, release-state.md Active RC field is cleared to 'none'.

        The Active RC field in the project-scoped release-state.md is the gate that
        prevents the discovery pipeline from bundling new requirements while an RC is
        in flight.  Clearing it to 'none' is what re-enables the pipeline after ship.
        """
        import re as _re

        version = "v0.2.0"
        project_name = "state-clear-test"

        bare_remote = tmp_path / "bare_remote.git"
        repo_path = tmp_path / "dev_repo"
        _init_git_repo_with_remote(repo_path, bare_remote)

        kanban_root = _build_kanban_root_for_rc(tmp_path, project_name, repo_path, push_to_remote="false")

        _run_cm_script(
            _OPEN_RC_SCRIPT,
            [version],
            kanban_root,
            project_name,
            repo_root=repo_path,
        )
        _simulate_coder_work(repo_path, f"rc/{version}")

        result = _run_cm_script(
            _RELEASE_SCRIPT,
            [],
            kanban_root,
            project_name,
            repo_root=repo_path,
        )
        assert result.returncode == 0, f"cm-release.sh failed.\nstdout: {result.stdout}\nstderr: {result.stderr}"

        # Assert: release-state.md Active RC is cleared to 'none'.
        release_state_path = kanban_root / "projects" / project_name / "release-state.md"
        state_text = release_state_path.read_text(encoding="utf-8")
        match = _re.search(r"##\s*Active RC\s*\n(.+?)(?=\n##|\Z)", state_text, _re.DOTALL)
        assert match is not None, (
            f"Could not find '## Active RC' section in release-state.md.\n" f"Content:\n{state_text}"
        )
        active_rc_value = match.group(1).strip()
        assert active_rc_value == "none", (
            f"Expected Active RC = 'none' after cm-release.sh, got '{active_rc_value}'.\n"
            f"release-state.md content:\n{state_text}\n"
            f"stdout: {result.stdout}"
        )

    def test_open_rc_preserves_last_released_field(self, tmp_path: pathlib.Path) -> None:
        """cm-open-rc.sh carries forward a pre-existing ## Last Released value.

        Reproduces the precondition: release-state.md starts with ## Active RC: none
        and a populated ## Last Released field from a prior ship. Opening a
        new RC must rewrite the three RC-tracking fields (Active RC, RC
        Opened At, RC Opened By Task) while preserving the existing
        Last Released value verbatim -- it is monotonic and latching per
        roles/CM.md ("Release state") and must never be dropped or altered by open-rc.
        """
        import re as _re

        version = "v0.2.0"
        prior_last_released = "v0.1.0"
        project_name = "last-released-preserve-test"

        bare_remote = tmp_path / "bare_remote.git"
        repo_path = tmp_path / "dev_repo"
        _init_git_repo_with_remote(repo_path, bare_remote)

        kanban_root = _build_kanban_root_for_rc(tmp_path, project_name, repo_path, push_to_remote="false")

        # Overwrite the idle release-state.md fixture with one carrying a
        # populated Last Released field, matching the reproduction's precondition.
        release_state_path = kanban_root / "projects" / project_name / "release-state.md"
        release_state_path.write_text(
            "# Release State\n\n"
            "## Active RC\n"
            "none\n\n"
            "## RC Opened At\n"
            "none\n\n"
            "## RC Opened By Task\n"
            "none\n\n"
            "## Last Released\n"
            f"{prior_last_released}\n",
            encoding="utf-8",
        )

        result = _run_cm_script(
            _OPEN_RC_SCRIPT,
            [version],
            kanban_root,
            project_name,
            repo_root=repo_path,
        )
        assert result.returncode == 0, f"cm-open-rc.sh failed.\nstdout: {result.stdout}\nstderr: {result.stderr}"

        state_text = release_state_path.read_text(encoding="utf-8")

        # Assert: exactly the four canonical fields are present, in SOP order.
        headings = _re.findall(r"^## (.+)$", state_text, _re.MULTILINE)
        assert headings == ["Active RC", "RC Opened At", "RC Opened By Task", "Last Released"], (
            f"release-state.md must contain exactly the four canonical SOP "
            f"fields in order; got {headings}.\nContent:\n{state_text}"
        )

        # Assert: Last Released still reads the pre-existing value, unchanged.
        match = _re.search(r"##\s*Last Released\s*\n(.+?)(?=\n##|\Z)", state_text, _re.DOTALL)
        assert match is not None, f"'## Last Released' heading missing after cm-open-rc.sh.\n" f"Content:\n{state_text}"
        assert match.group(1).strip() == prior_last_released, (
            f"Expected Last Released = '{prior_last_released}' preserved after "
            f"cm-open-rc.sh, got '{match.group(1).strip()}'.\n"
            f"release-state.md content:\n{state_text}\n"
            f"stdout: {result.stdout}"
        )

    def test_open_rc_writes_none_for_last_released_on_fresh_project(self, tmp_path: pathlib.Path) -> None:
        """cm-open-rc.sh writes 'none' (not a fabricated version) when the
        overwritten release-state.md had no pre-existing ## Last Released field.

        A project that has never shipped has no Last Released value to carry
        forward. open-rc must not invent one -- the rewritten file must still
        be schema-valid with the field present and set to the 'none' sentinel,
        consistent with how the other three fields represent "not set".
        """
        import re as _re

        version = "v0.1.0"
        project_name = "last-released-fresh-test"

        bare_remote = tmp_path / "bare_remote.git"
        repo_path = tmp_path / "dev_repo"
        _init_git_repo_with_remote(repo_path, bare_remote)

        # _build_kanban_root_for_rc's fixture release-state.md has no
        # ## Last Released field at all -- the fresh-project case.
        kanban_root = _build_kanban_root_for_rc(tmp_path, project_name, repo_path, push_to_remote="false")

        result = _run_cm_script(
            _OPEN_RC_SCRIPT,
            [version],
            kanban_root,
            project_name,
            repo_root=repo_path,
        )
        assert result.returncode == 0, f"cm-open-rc.sh failed.\nstdout: {result.stdout}\nstderr: {result.stderr}"

        release_state_path = kanban_root / "projects" / project_name / "release-state.md"
        state_text = release_state_path.read_text(encoding="utf-8")

        match = _re.search(r"##\s*Last Released\s*\n(.+?)(?=\n##|\Z)", state_text, _re.DOTALL)
        assert match is not None, (
            f"'## Last Released' heading missing on fresh-project open-rc run.\n" f"Content:\n{state_text}"
        )
        assert match.group(1).strip() == "none", (
            f"Expected Last Released = 'none' (no fabricated version) on a "
            f"fresh project, got '{match.group(1).strip()}'.\n"
            f"release-state.md content:\n{state_text}"
        )

    def test_coder_commit_on_rc_branch_is_reachable_from_main_after_release(self, tmp_path: pathlib.Path) -> None:
        """After cm-release.sh, the coder's commit content is present on main.

        The single-lane RC lifecycle squashes the RC branch directly into main.
        A file committed on the RC branch by a simulated coder task must be
        present on main's working tree after cm-release.sh completes.
        """
        version = "v0.3.0"
        project_name = "coder-reachable-test"

        bare_remote = tmp_path / "bare_remote.git"
        repo_path = tmp_path / "dev_repo"
        _init_git_repo_with_remote(repo_path, bare_remote)

        kanban_root = _build_kanban_root_for_rc(tmp_path, project_name, repo_path, push_to_remote="false")

        _run_cm_script(
            _OPEN_RC_SCRIPT,
            [version],
            kanban_root,
            project_name,
            repo_root=repo_path,
        )

        rc_branch = f"rc/{version}"
        _simulate_coder_work(repo_path, rc_branch, commit_message="feat: coder work for v0.3.0")

        result = _run_cm_script(
            _RELEASE_SCRIPT,
            [],
            kanban_root,
            project_name,
            repo_root=repo_path,
        )
        assert result.returncode == 0, f"cm-release.sh failed.\nstdout: {result.stdout}\nstderr: {result.stderr}"

        # Assert: feature.txt is present on main after the single-lane squash.
        _git_local(repo_path, "checkout", "main")
        assert (repo_path / "feature.txt").exists(), (
            "feature.txt (added by simulated coder work on RC branch) must be "
            "present on main after cm-release.sh single-lane squash.\n"
            f"stdout: {result.stdout}\nstderr: {result.stderr}"
        )

    def test_open_rc_refused_when_rc_already_active(self, tmp_path: pathlib.Path) -> None:
        """cm-open-rc.sh refuses to open a second RC when one is already in flight.

        The Active RC gate in cm-open-rc.sh prevents two simultaneous RCs on the
        same project.  This is the safety belt that prevents version collisions.
        """
        version_a = "v0.4.0"
        version_b = "v0.5.0"
        project_name = "double-open-test"

        bare_remote = tmp_path / "bare_remote.git"
        repo_path = tmp_path / "dev_repo"
        _init_git_repo_with_remote(repo_path, bare_remote)

        kanban_root = _build_kanban_root_for_rc(tmp_path, project_name, repo_path, push_to_remote="false")

        # Open the first RC — must succeed.
        result_a = _run_cm_script(
            _OPEN_RC_SCRIPT,
            [version_a],
            kanban_root,
            project_name,
            repo_root=repo_path,
        )
        assert result_a.returncode == 0, f"First open-rc failed.\nstdout: {result_a.stdout}\nstderr: {result_a.stderr}"

        # Attempt to open a second RC — must be refused.
        result_b = _run_cm_script(
            _OPEN_RC_SCRIPT,
            [version_b],
            kanban_root,
            project_name,
            repo_root=repo_path,
        )
        assert result_b.returncode != 0, (
            "cm-open-rc.sh must refuse to open a second RC while one is already active.\n"
            f"stdout: {result_b.stdout}\nstderr: {result_b.stderr}"
        )
        combined_error = result_b.stderr + result_b.stdout
        assert "active rc" in combined_error.lower() or "already exists" in combined_error.lower(), (
            "Expected an error message referencing an active RC or existing branch.\n"
            f"stderr: {result_b.stderr}\nstdout: {result_b.stdout}"
        )


    @pytest.mark.parametrize(
        ("in_hooks_path", "status"),
        [pytest.param(False, 1, id="git-hooks-folder"), pytest.param(True, 3, id="core-hooks-path")],
    )
    def test_open_then_release_tag_the_release_when_only_the_post_checkout_hook_fails(
        self, tmp_path: pathlib.Path, in_hooks_path: bool, status: int
    ) -> None:
        """A repository whose post-checkout hook fails: the open and the release go on, and the hook still runs."""
        version = "v0.1.0"
        project_name = "hook-test"
        repo_path = tmp_path / "dev_repo"
        _init_git_repo_with_remote(repo_path, tmp_path / "bare_remote.git")
        kanban_root = _build_kanban_root_for_rc(tmp_path, project_name, repo_path, push_to_remote="false")
        log = tmp_path / "hook.log"
        hooks = tmp_path / "hooks" if in_hooks_path else repo_path / ".git" / "hooks"
        hooks.mkdir(parents=True, exist_ok=True)
        (hooks / "post-checkout").write_text(f'#!/bin/sh\necho "$*" >> "{log}"\nexit {status}\n', encoding="utf-8")
        (hooks / "post-checkout").chmod(0o755)
        if in_hooks_path:
            _git_local(repo_path, "config", "core.hooksPath", str(hooks))

        opened = _run_cm_script(_OPEN_RC_SCRIPT, [version], kanban_root, project_name, repo_root=repo_path)
        assert opened.returncode == 0, f"stdout: {opened.stdout}\nstderr: {opened.stderr}"
        runs_after_open = len(log.read_text(encoding="utf-8").splitlines())
        # The coder's own checkouts are not under test: they run with no hook.
        no_hooks = f"core.hooksPath={tmp_path / 'no-hooks'}"
        _git_local(repo_path, "-c", no_hooks, "checkout", f"rc/{version}")
        (repo_path / "feature.txt").write_text("feature content\n", encoding="utf-8")
        _git_local(repo_path, "add", "feature.txt")
        _git_local(repo_path, "commit", "-m", "feat: add feature for release")
        _git_local(repo_path, "-c", no_hooks, "checkout", "main")
        released = _run_cm_script(_RELEASE_SCRIPT, [], kanban_root, project_name, repo_root=repo_path)

        assert released.returncode == 0, f"stdout: {released.stdout}\nstderr: {released.stderr}"
        assert _git_tag_exists(repo_path, version)
        assert runs_after_open >= 3
        assert len(log.read_text(encoding="utf-8").splitlines()) > runs_after_open
        for result in (opened, released):
            assert any("post-checkout" in line and "exited 1" in line for line in result.stderr.splitlines())


class TestBranchPrefixIsolation:
    """Branch-prefix isolation: all git branches observe the configured prefix."""

    def test_branch_prefix_applied_to_rc_branch_name(self, tmp_path: pathlib.Path) -> None:
        """When branch_prefix=ai_, cm-open-rc.sh creates ai_rc/<version> instead of rc/<version>.

        Projects with a branch_prefix configured in project.cfg must have that prefix
        applied to every branch name the CM scripts touch.  The RC branch itself must
        carry the prefix.
        """
        version = "v0.1.0"
        project_name = "prefix-test"
        prefix = "ai_"

        bare_remote = tmp_path / "bare_remote.git"
        repo_path = tmp_path / "dev_repo"
        _init_git_repo_with_remote(
            repo_path,
            bare_remote,
            main_branch="ai_main",
        )

        kanban_root = _build_kanban_root_for_rc(
            tmp_path,
            project_name,
            repo_path,
            push_to_remote="false",
            branch_prefix=prefix,
        )

        result = _run_cm_script(
            _OPEN_RC_SCRIPT,
            [version],
            kanban_root,
            project_name,
            repo_root=repo_path,
        )
        assert result.returncode == 0, (
            f"cm-open-rc.sh with branch_prefix failed.\n" f"stdout: {result.stdout}\nstderr: {result.stderr}"
        )

        # The RC branch must carry the prefix (ai_rc/v0.1.0).
        prefixed_rc_branch = f"{prefix}rc/{version}"
        bare_rc_branch = f"rc/{version}"

        assert _git_branch_exists_local(repo_path, prefixed_rc_branch), (
            f"Expected prefixed RC branch '{prefixed_rc_branch}' to be created, but it is absent.\n"
            f"stdout: {result.stdout}\nstderr: {result.stderr}"
        )
        assert not _git_branch_exists_local(repo_path, bare_rc_branch), (
            f"Bare RC branch '{bare_rc_branch}' must NOT exist when branch_prefix='{prefix}'.\n"
            f"stdout: {result.stdout}\nstderr: {result.stderr}"
        )

    def test_branch_prefix_preserved_through_full_release(self, tmp_path: pathlib.Path) -> None:
        """With branch_prefix=ai_, the full lifecycle creates the tag and removes ai_rc/<v>.

        The tag and squash operations must also observe the prefix.  After cm-release.sh
        the prefixed RC branch must be gone and the release tag must exist.
        """
        version = "v0.2.0"
        project_name = "prefix-release-test"
        prefix = "ai_"

        bare_remote = tmp_path / "bare_remote.git"
        repo_path = tmp_path / "dev_repo"
        _init_git_repo_with_remote(
            repo_path,
            bare_remote,
            main_branch="ai_main",
        )

        kanban_root = _build_kanban_root_for_rc(
            tmp_path,
            project_name,
            repo_path,
            push_to_remote="false",
            branch_prefix=prefix,
        )

        # Open RC.
        open_result = _run_cm_script(
            _OPEN_RC_SCRIPT,
            [version],
            kanban_root,
            project_name,
            repo_root=repo_path,
        )
        assert open_result.returncode == 0, (
            f"cm-open-rc.sh with branch_prefix failed.\n" f"stdout: {open_result.stdout}\nstderr: {open_result.stderr}"
        )

        # Simulate coder work on the prefixed RC branch.
        prefixed_rc_branch = f"{prefix}rc/{version}"
        _simulate_coder_work(
            repo_path,
            prefixed_rc_branch,
            return_branch="ai_main",
        )

        # Run cm-release.sh.
        result = _run_cm_script(
            _RELEASE_SCRIPT,
            [],
            kanban_root,
            project_name,
            repo_root=repo_path,
        )
        assert result.returncode == 0, (
            f"cm-release.sh with prefix failed.\n" f"stdout: {result.stdout}\nstderr: {result.stderr}"
        )

        # Assert the prefixed RC branch is gone after release.
        assert not _git_branch_exists_local(repo_path, prefixed_rc_branch), (
            f"Prefixed RC branch '{prefixed_rc_branch}' should be deleted after release.\n"
            f"stdout: {result.stdout}\nstderr: {result.stderr}"
        )

        # Assert the release tag exists.  When a branch_prefix is set (e.g. 'ai_'),
        # cm-release.sh creates the tag with the prefix applied (e.g. 'ai_v0.2.0').
        prefixed_tag = f"{prefix}{version}"
        assert _git_tag_exists(repo_path, prefixed_tag) or _git_tag_exists(repo_path, version), (
            f"Release tag ('{prefixed_tag}' or '{version}') not found after cm-release.sh with prefix.\n"
            f"stdout: {result.stdout}\nstderr: {result.stderr}"
        )

    def test_open_rc_refuses_a_local_only_project_without_its_main_branch(self, tmp_path: pathlib.Path) -> None:
        """push_to_remote=false with no ai_main: open-rc refuses before any checkout.

        The refusal carries a stable error key and a remedy that is the
        `git branch` command creating ai_main from the checked-out branch;
        running that remedy lets the same open succeed.
        """
        version = "v0.1.0"
        project_name = "missing-main-test"
        bare_remote = tmp_path / "bare_remote.git"
        repo_path = tmp_path / "dev_repo"
        _init_git_repo_with_remote(repo_path, bare_remote, main_branch="main")
        kanban_root = _build_kanban_root_for_rc(
            tmp_path, project_name, repo_path, push_to_remote="false", branch_prefix="ai_"
        )
        state_path = kanban_root / "projects" / project_name / "release-state.md"
        state_before = state_path.read_bytes()

        result = _run_cm_script(_OPEN_RC_SCRIPT, [version], kanban_root, project_name, repo_root=repo_path)

        assert result.returncode == 1, f"stdout: {result.stdout}\nstderr: {result.stderr}"
        assert "cm-open-rc.main-branch-missing" in result.stderr
        remedy = f"git -C '{repo_path}' branch 'ai_main' 'main'"
        assert remedy in result.stderr, result.stderr
        assert "Checking out" not in result.stdout
        assert _git_local(repo_path, "symbolic-ref", "--short", "HEAD") == "main"
        assert not _git_branch_exists_local(repo_path, f"ai_rc/{version}")
        assert state_path.read_bytes() == state_before

        subprocess.run(["bash", "-c", remedy], check=True, capture_output=True)
        retry = _run_cm_script(_OPEN_RC_SCRIPT, [version], kanban_root, project_name, repo_root=repo_path)
        assert retry.returncode == 0, f"stdout: {retry.stdout}\nstderr: {retry.stderr}"
        assert f"Creating branch ai_rc/{version} from ai_main" in retry.stdout

    @pytest.mark.parametrize("demo", ["helloworld", "chomp-man"])
    def test_open_rc_opens_on_a_repo_built_by_the_demo_setup_steps(self, tmp_path: pathlib.Path, demo: str) -> None:
        """A repo made by a demo README's own Setup step 1 has ai_main, and the
        first open-rc on it (push_to_remote=false, branch_prefix=ai_) cuts the
        RC from it."""
        version = "v0.1.0"
        project_name = f"pgai-{demo}"
        repo_path = tmp_path / "scratch" / f"pgai-{demo}-src"
        readme = _TEAM_DIR / "demos" / f"{demo}-demo" / "README.md"
        build = subprocess.run(
            [
                "bash",
                "-c",
                f'set -euo pipefail; source "{_SCRIPTS_DIR}/harness/lib/throwaway-root.sh"; '
                f'harness_init_scratch_repo "{repo_path}" ai_main "{readme}"',
            ],
            capture_output=True,
            text=True,
        )
        assert build.returncode == 0, f"stdout: {build.stdout}\nstderr: {build.stderr}"
        kanban_root = _build_kanban_root_for_rc(
            tmp_path, project_name, repo_path, push_to_remote="false", branch_prefix="ai_"
        )

        result = _run_cm_script(_OPEN_RC_SCRIPT, [version], kanban_root, project_name, repo_root=repo_path)

        assert result.returncode == 0, f"stdout: {result.stdout}\nstderr: {result.stderr}"
        assert f"Creating branch ai_rc/{version} from ai_main" in result.stdout
        assert _git_branch_exists_local(repo_path, f"ai_rc/{version}")


class TestIdempotentRelease:
    """A second cm-release.sh invocation after a completed release does not corrupt state."""

    def test_release_tag_unchanged_after_second_release_invocation(self, tmp_path: pathlib.Path) -> None:
        """After a successful release, re-running cm-release.sh does not corrupt the tag.

        The idempotency property protects against double-invocation in automation:
        a retry after a partial failure must not corrupt the already-shipped state.
        The tag SHA must be unchanged after the second invocation, and main must
        still exist.

        The second invocation exits non-zero (no active RC to close) — this is
        acceptable and expected.  What must NOT happen is the tag being changed or
        main being deleted.
        """
        version = "v0.1.0"
        project_name = "idempotent-test"

        bare_remote = tmp_path / "bare_remote.git"
        repo_path = tmp_path / "dev_repo"
        _init_git_repo_with_remote(repo_path, bare_remote)

        kanban_root = _build_kanban_root_for_rc(tmp_path, project_name, repo_path, push_to_remote="false")

        # First run: full lifecycle.
        _run_cm_script(
            _OPEN_RC_SCRIPT,
            [version],
            kanban_root,
            project_name,
            repo_root=repo_path,
        )
        _simulate_coder_work(repo_path, f"rc/{version}")
        result_first = _run_cm_script(
            _RELEASE_SCRIPT,
            [],
            kanban_root,
            project_name,
            repo_root=repo_path,
        )
        assert (
            result_first.returncode == 0
        ), f"First cm-release.sh failed.\nstdout: {result_first.stdout}\nstderr: {result_first.stderr}"

        # Capture the tag SHA after the first run.
        tag_sha_after_first = _git_local(repo_path, "rev-parse", f"refs/tags/{version}")

        # Second run: no active RC, no rc/* branch — expected to exit non-zero.
        result_second = _run_cm_script(
            _RELEASE_SCRIPT,
            [],
            kanban_root,
            project_name,
            repo_root=repo_path,
        )

        # The tag SHA must be unchanged (idempotent: second run did not re-tag).
        tag_sha_after_second = _git_local(repo_path, "rev-parse", f"refs/tags/{version}")
        assert tag_sha_after_first == tag_sha_after_second, (
            f"Release tag SHA changed between first and second cm-release.sh invocation.\n"
            f"First SHA: {tag_sha_after_first}\n"
            f"Second SHA: {tag_sha_after_second}\n"
            f"Second run stdout: {result_second.stdout}\nstderr: {result_second.stderr}"
        )

        # main must still exist (second run did not destroy it).
        assert _git_branch_exists_local(repo_path, "main"), (
            f"'main' branch was deleted or corrupted by second cm-release.sh invocation.\n"
            f"stdout: {result_second.stdout}\nstderr: {result_second.stderr}"
        )


class TestLocalOnlyVsPushBehavior:
    """push_to_remote=false keeps the RC branch local; push_to_remote=true uses a local bare remote."""

    def test_rc_branch_not_pushed_to_remote_when_push_disabled(self, tmp_path: pathlib.Path) -> None:
        """With push_to_remote=false, the RC branch is created locally but not on the remote.

        cm-open-rc.sh must skip the 'git push origin rc/<version>' step when
        push_to_remote=false.  The RC branch must exist in the local repo but
        must NOT appear on the bare remote.
        """
        version = "v0.1.0"
        project_name = "local-only-test"

        bare_remote = tmp_path / "bare_remote.git"
        repo_path = tmp_path / "dev_repo"
        _init_git_repo_with_remote(repo_path, bare_remote)

        kanban_root = _build_kanban_root_for_rc(tmp_path, project_name, repo_path, push_to_remote="false")

        result_open = _run_cm_script(
            _OPEN_RC_SCRIPT,
            [version],
            kanban_root,
            project_name,
            repo_root=repo_path,
        )
        assert result_open.returncode == 0, (
            f"cm-open-rc.sh (push_to_remote=false) failed.\n"
            f"stdout: {result_open.stdout}\nstderr: {result_open.stderr}"
        )

        rc_branch = f"rc/{version}"

        # The RC branch must exist locally.
        assert _git_branch_exists_local(repo_path, rc_branch), (
            f"RC branch '{rc_branch}' must exist locally after cm-open-rc.sh.\n"
            f"stdout: {result_open.stdout}\nstderr: {result_open.stderr}"
        )

        # The RC branch must NOT be on the bare remote.
        assert not _git_branch_exists_on_bare_remote(bare_remote, rc_branch), (
            f"RC branch '{rc_branch}' must NOT be pushed to the remote when push_to_remote=false.\n"
            f"Remote branches: {_git_local(bare_remote, 'branch', '--list')}"
        )

    def test_full_lifecycle_completes_locally_when_push_disabled(self, tmp_path: pathlib.Path) -> None:
        """With push_to_remote=false, the full lifecycle ships the tag locally.

        The tag created by cm-release.sh must exist in the local repo.  The tag
        does not need to be (and must not be attempted to be) pushed to the remote.
        """
        version = "v0.2.0"
        project_name = "local-only-release-test"

        bare_remote = tmp_path / "bare_remote.git"
        repo_path = tmp_path / "dev_repo"
        _init_git_repo_with_remote(repo_path, bare_remote)

        kanban_root = _build_kanban_root_for_rc(tmp_path, project_name, repo_path, push_to_remote="false")

        _run_cm_script(
            _OPEN_RC_SCRIPT,
            [version],
            kanban_root,
            project_name,
            repo_root=repo_path,
        )
        _simulate_coder_work(repo_path, f"rc/{version}")

        result_release = _run_cm_script(
            _RELEASE_SCRIPT,
            [],
            kanban_root,
            project_name,
            repo_root=repo_path,
        )
        assert result_release.returncode == 0, (
            f"cm-release.sh (push_to_remote=false) failed.\n"
            f"stdout: {result_release.stdout}\nstderr: {result_release.stderr}"
        )

        # The tag must exist locally.
        assert _git_tag_exists(repo_path, version), (
            f"Tag '{version}' not found locally after push_to_remote=false lifecycle.\n"
            f"stdout: {result_release.stdout}\nstderr: {result_release.stderr}"
        )

        # Confirm the push-skipped log message appears.
        combined_output = result_release.stdout + result_release.stderr
        assert "push_to_remote=false" in combined_output, (
            "Expected 'push_to_remote=false' in output to confirm no-push path was taken.\n"
            f"output: {combined_output}"
        )

    def test_rc_branch_pushed_to_remote_when_push_enabled(self, tmp_path: pathlib.Path) -> None:
        """With push_to_remote=true, cm-open-rc.sh pushes the RC branch to the local bare remote.

        Uses a local bare git repo as 'origin' to simulate the push path without
        touching any real network destination.  The RC branch must appear on the
        bare remote after cm-open-rc.sh completes.
        """
        version = "v0.1.0"
        project_name = "push-test"

        bare_remote = tmp_path / "bare_remote.git"
        repo_path = tmp_path / "dev_repo"
        _init_git_repo_with_remote(repo_path, bare_remote)

        kanban_root = _build_kanban_root_for_rc(tmp_path, project_name, repo_path, push_to_remote="true")

        result = _run_cm_script(
            _OPEN_RC_SCRIPT,
            [version],
            kanban_root,
            project_name,
            repo_root=repo_path,
        )
        assert result.returncode == 0, (
            f"cm-open-rc.sh (push_to_remote=true) failed.\n" f"stdout: {result.stdout}\nstderr: {result.stderr}"
        )

        rc_branch = f"rc/{version}"
        # The RC branch must be present on the bare remote.
        assert _git_branch_exists_on_bare_remote(bare_remote, rc_branch), (
            f"RC branch '{rc_branch}' was not found on the bare remote after push.\n"
            f"Remote branches: {_git_local(bare_remote, 'branch', '--list')}\n"
            f"stdout: {result.stdout}\nstderr: {result.stderr}"
        )

    def test_release_tag_pushed_to_remote_when_push_enabled(self, tmp_path: pathlib.Path) -> None:
        """With push_to_remote=true, cm-release.sh pushes the tag to the local bare remote.

        The release tag created by cm-release.sh must be present on the bare remote
        after the release.  This validates the push path end-to-end without any
        real network access.
        """
        version = "v0.1.0"
        project_name = "push-release-test"

        bare_remote = tmp_path / "bare_remote.git"
        repo_path = tmp_path / "dev_repo"
        _init_git_repo_with_remote(repo_path, bare_remote)

        kanban_root = _build_kanban_root_for_rc(tmp_path, project_name, repo_path, push_to_remote="true")

        # Open the RC.
        result_open = _run_cm_script(
            _OPEN_RC_SCRIPT,
            [version],
            kanban_root,
            project_name,
            repo_root=repo_path,
        )
        assert (
            result_open.returncode == 0
        ), f"cm-open-rc.sh failed.\nstdout: {result_open.stdout}\nstderr: {result_open.stderr}"

        # Simulate coder work on the RC branch.
        rc_branch = f"rc/{version}"
        _simulate_coder_work(repo_path, rc_branch)

        # Push the coder commit to the bare remote so cm-release.sh can validate it
        # (cm-release.sh validates the RC branch exists on origin when push_to_remote=true).
        _git_local(repo_path, "checkout", rc_branch)
        subprocess.run(
            ["git", "-C", str(repo_path), "push", "origin", rc_branch],
            capture_output=True,
            check=True,
        )
        _git_local(repo_path, "checkout", "main")

        # Run cm-release.sh.
        result_release = _run_cm_script(
            _RELEASE_SCRIPT,
            [],
            kanban_root,
            project_name,
            repo_root=repo_path,
        )
        assert result_release.returncode == 0, (
            f"cm-release.sh (push_to_remote=true) failed.\n"
            f"stdout: {result_release.stdout}\nstderr: {result_release.stderr}"
        )

        # Assert: tag exists on the bare remote.
        assert _git_tag_exists_on_bare_remote(bare_remote, version), (
            f"Tag '{version}' was not found on the bare remote after release.\n"
            f"Remote tags: {_git_local(bare_remote, 'tag', '--list')}\n"
            f"stdout: {result_release.stdout}\nstderr: {result_release.stderr}"
        )


class TestTesterVerificationGate:
    """TESTER task state influences the ship-policy decision in cm-release.sh."""

    def test_release_ships_when_tester_reports_pass(self, tmp_path: pathlib.Path) -> None:
        """When TESTER state is DONE with Recommendation=PASS, cm-release.sh ships normally.

        A TESTER task with State=DONE and Recommendation=PASS must result in a
        SHIP-FUNCTIONAL decision and a successful release.  This is the green-path
        verification gate.
        """
        version = "v0.1.0"
        project_name = "tester-pass-test"

        bare_remote = tmp_path / "bare_remote.git"
        repo_path = tmp_path / "dev_repo"
        _init_git_repo_with_remote(repo_path, bare_remote)

        kanban_root = _build_kanban_root_for_rc(tmp_path, project_name, repo_path, push_to_remote="false")

        _run_cm_script(
            _OPEN_RC_SCRIPT,
            [version],
            kanban_root,
            project_name,
            repo_root=repo_path,
        )
        _simulate_coder_work(repo_path, f"rc/{version}")

        # Add a TESTER task with PASS recommendation.
        _add_tester_task(kanban_root, project_name, version, state="DONE", recommendation="PASS")

        result = _run_cm_script(
            _RELEASE_SCRIPT,
            [],
            kanban_root,
            project_name,
            repo_root=repo_path,
        )
        assert result.returncode == 0, (
            f"cm-release.sh failed when TESTER recommendation=PASS.\n"
            f"stdout: {result.stdout}\nstderr: {result.stderr}"
        )

        assert _git_tag_exists(repo_path, version), (
            f"Release tag '{version}' not found despite TESTER PASS.\n" f"stdout: {result.stdout}"
        )

    def test_release_requeues_verification_when_tester_is_blocked(self, tmp_path: pathlib.Path) -> None:
        """When TESTER state is BLOCKED, cm-release.sh requeues verification
        once and ships nothing, without a HALT.

        A BLOCKED TESTER task means verification could not complete. The
        release returns the task to BACKLOG with its block cause, records the
        RC's one verification retry, cuts no tag and exits 4 -- the release
        waits on that task rather than stopping the project.
        """
        version = "v0.1.0"
        project_name = "tester-blocked-test"
        block_cause = "The suite runner could not start: no python3 venv."

        bare_remote = tmp_path / "bare_remote.git"
        repo_path = tmp_path / "dev_repo"
        _init_git_repo_with_remote(repo_path, bare_remote)

        kanban_root = _build_kanban_root_for_rc(tmp_path, project_name, repo_path, push_to_remote="false")

        _run_cm_script(
            _OPEN_RC_SCRIPT,
            [version],
            kanban_root,
            project_name,
            repo_root=repo_path,
        )
        _simulate_coder_work(repo_path, f"rc/{version}")

        # Add a TESTER task with BLOCKED state and a recorded block cause.
        task_dir = _add_tester_task(
            kanban_root,
            project_name,
            version,
            state="BLOCKED",
            blockers=block_cause,
        )

        result = _run_cm_script(
            _RELEASE_SCRIPT,
            [],
            kanban_root,
            project_name,
            repo_root=repo_path,
        )
        out = f"stdout: {result.stdout}\nstderr: {result.stderr}"
        assert (
            result.returncode == 4
        ), f"cm-release.sh must exit 4 (waiting on requeued verification) when TESTER is BLOCKED.\n{out}"
        assert "REQUEUE-VERIFICATION" in result.stdout, out

        # The release tag must NOT have been created.
        assert not _git_tag_exists(
            repo_path, version
        ), f"Release tag '{version}' was created despite TESTER being BLOCKED.\n{out}"

        # No HALT is written at either scope: a BLOCKED TESTER is retried, never a stop.
        assert not (
            kanban_root / "projects" / project_name / "HALT"
        ).exists(), f"A project HALT file was written for a BLOCKED TESTER task.\n{out}"
        assert not (kanban_root / "HALT").exists(), out

        # The TESTER task is back in BACKLOG carrying its block cause.
        status = (task_dir / "status.md").read_text(encoding="utf-8")
        assert "## State\nBACKLOG" in status, status
        assert block_cause in status, status
        readme = (task_dir / "README.md").read_text(encoding="utf-8")
        assert "## Triage Note" in readme and block_cause in readme, readme

        record = kanban_root / "projects" / project_name / "release-state" / f"verification-retry-{version}"
        assert record.is_file(), f"the RC's one verification retry is recorded\n{out}"
        assert f"tester_task={task_dir.name}" in record.read_text(encoding="utf-8")

    def test_release_halts_when_tester_reports_high_systemic_risk(self, tmp_path: pathlib.Path) -> None:
        """When TESTER reports Systemic Risk=high, cm-release.sh must halt.

        High systemic risk indicates a broader framework regression.  Under
        ship_posture = matrix, which this project sets (a local-only lane
        otherwise defaults to always and ships it NON-FUNCTIONAL), the CM
        script must refuse to auto-ship, leaving the RC state intact (no tag,
        no state change).
        """
        version = "v0.1.0"
        project_name = "tester-high-risk-test"

        bare_remote = tmp_path / "bare_remote.git"
        repo_path = tmp_path / "dev_repo"
        _init_git_repo_with_remote(repo_path, bare_remote)

        kanban_root = _build_kanban_root_for_rc(tmp_path, project_name, repo_path, push_to_remote="false")
        project_cfg = kanban_root / "projects" / project_name / "project.cfg"
        project_cfg.write_text(
            project_cfg.read_text(encoding="utf-8") + "\n[release]\nship_posture = matrix\n",
            encoding="utf-8",
        )

        _run_cm_script(
            _OPEN_RC_SCRIPT,
            [version],
            kanban_root,
            project_name,
            repo_root=repo_path,
        )
        _simulate_coder_work(repo_path, f"rc/{version}")

        # Add a TESTER task with DONE state but high systemic risk.
        _add_tester_task(
            kanban_root,
            project_name,
            version,
            state="DONE",
            recommendation="SHIP-WITH-CONCERNS",
            systemic_risk="high",
        )

        result = _run_cm_script(
            _RELEASE_SCRIPT,
            [],
            kanban_root,
            project_name,
            repo_root=repo_path,
        )
        assert result.returncode != 0, (
            "cm-release.sh must exit non-zero when TESTER Systemic Risk is high.\n"
            f"stdout: {result.stdout}\nstderr: {result.stderr}"
        )

        assert not _git_tag_exists(repo_path, version), (
            f"Release tag '{version}' was created despite high Systemic Risk.\n"
            f"stdout: {result.stdout}\nstderr: {result.stderr}"
        )

    def test_release_selects_current_tester_task_over_stale_lexicographically_earlier_one(
        self, tmp_path: pathlib.Path
    ) -> None:
        """When two TESTER tasks exist for the same Release Version, the task
        reflecting the RC's CURRENT state must be selected — not merely the one
        whose task ID sorts first lexicographically.

        Regression test: an RC that is cancelled and re-cut can
        leave a stale, superseded TESTER task (ended WONT-DO, high risk) behind
        a task ID that sorts BEFORE the current, correct verification (ended
        DONE, low risk). cm-release.sh must pick the DONE task and ship
        KNOWN-BUGS, not silently default-ship FUNCTIONAL off the stale task.
        """
        version = "v0.1.0"
        project_name = "tester-selection-test"

        bare_remote = tmp_path / "bare_remote.git"
        repo_path = tmp_path / "dev_repo"
        _init_git_repo_with_remote(repo_path, bare_remote)

        kanban_root = _build_kanban_root_for_rc(tmp_path, project_name, repo_path, push_to_remote="false")

        _run_cm_script(
            _OPEN_RC_SCRIPT,
            [version],
            kanban_root,
            project_name,
            repo_root=repo_path,
        )
        _simulate_coder_work(repo_path, f"rc/{version}")

        # Stale, superseded TESTER task — task ID sorts BEFORE the current one.
        _add_tester_task(
            kanban_root,
            project_name,
            version,
            state="WONT-DO",
            recommendation="SHIP-WITH-SERIOUS-CONCERNS",
            systemic_risk="high",
            task_id_suffix="005",
        )
        # Current, correct TESTER task for the re-cut RC — task ID sorts AFTER.
        _add_tester_task(
            kanban_root,
            project_name,
            version,
            state="DONE",
            recommendation="SHIP-WITH-CONCERNS",
            systemic_risk="low",
            task_id_suffix="011",
        )

        result = _run_cm_script(
            _RELEASE_SCRIPT,
            [],
            kanban_root,
            project_name,
            repo_root=repo_path,
        )
        assert result.returncode == 0, (
            f"cm-release.sh failed when the CURRENT (DONE) TESTER task should have won.\n"
            f"stdout: {result.stdout}\nstderr: {result.stderr}"
        )
        _tester_task_lines = [line for line in result.stdout.splitlines() if "TESTER task:" in line]
        assert _tester_task_lines and "TESTER-20260101-011" in _tester_task_lines[0], (
            f"Step 4d did not select the current TESTER task (...-011); "
            f"the stale (...-005) task may have won instead.\nstdout: {result.stdout}"
        )

        assert _git_tag_exists(repo_path, version), (
            f"Release tag '{version}' not found despite the current TESTER task being DONE.\n"
            f"stdout: {result.stdout}"
        )

        notes_path = repo_path / "release-notes" / f"{version}.md"
        assert notes_path.exists(), f"release-notes/{version}.md was not created.\nstdout: {result.stdout}"
        notes_text = notes_path.read_text(encoding="utf-8")
        assert "KNOWN-BUGS" in notes_text, (
            "release-notes Status must be KNOWN-BUGS (from the current DONE task's "
            "SHIP-WITH-CONCERNS recommendation), not FUNCTIONAL from the stale task.\n"
            f"release-notes contents:\n{notes_text}"
        )
        assert "## Status\nFUNCTIONAL" not in notes_text, (
            "release-notes Status must not be FUNCTIONAL — the stale WONT-DO/high-risk "
            "task must not have been silently treated as if it did not exist.\n"
            f"release-notes contents:\n{notes_text}"
        )

    def test_release_ships_known_bugs_and_files_a_bug_on_unrecognized_tester_state(
        self, tmp_path: pathlib.Path
    ) -> None:
        """A TESTER task that was FOUND but whose State is neither BLOCKED nor
        DONE (e.g. WONT-DO) ships KNOWN-BUGS and files one bug quoting the
        state -- never a silent FUNCTIONAL ship, and never a HALT.

        A WONT-DO task carrying a high-risk report must not ship as if no
        report existed at all: the ship-policy matrix has no row for the
        state, so the release takes the SHIP-WITH-CONCERNS floor.
        """
        version = "v0.1.0"
        project_name = "tester-unrecognized-state-test"

        bare_remote = tmp_path / "bare_remote.git"
        repo_path = tmp_path / "dev_repo"
        _init_git_repo_with_remote(repo_path, bare_remote)

        kanban_root = _build_kanban_root_for_rc(tmp_path, project_name, repo_path, push_to_remote="false")

        _run_cm_script(
            _OPEN_RC_SCRIPT,
            [version],
            kanban_root,
            project_name,
            repo_root=repo_path,
        )
        _simulate_coder_work(repo_path, f"rc/{version}")

        # Only one TESTER task exists, and its state is neither BLOCKED nor DONE.
        _add_tester_task(
            kanban_root,
            project_name,
            version,
            state="WONT-DO",
            recommendation="SHIP-WITH-SERIOUS-CONCERNS",
            systemic_risk="high",
        )

        result = _run_cm_script(
            _RELEASE_SCRIPT,
            [],
            kanban_root,
            project_name,
            repo_root=repo_path,
        )
        out = f"stdout: {result.stdout}\nstderr: {result.stderr}"
        assert (
            result.returncode == 0
        ), f"cm-release.sh must ship (exit 0) when the found TESTER task's state is unrecognized.\n{out}"

        assert _git_tag_exists(
            repo_path, version
        ), f"Release tag '{version}' was not created for an unrecognized TESTER state.\n{out}"

        notes_path = repo_path / "release-notes" / f"{version}.md"
        assert notes_path.exists(), f"release-notes/{version}.md was not created.\n{out}"
        notes_text = notes_path.read_text(encoding="utf-8")
        assert (
            "## Status\nKNOWN-BUGS" in notes_text
        ), f"release-notes Status must be KNOWN-BUGS.\nrelease-notes contents:\n{notes_text}"
        assert "## Status\nFUNCTIONAL" not in notes_text, (
            "An unrecognized TESTER state must never ship FUNCTIONAL.\n" f"release-notes contents:\n{notes_text}"
        )

        # No HALT at either scope -- see the BLOCKED sibling test above.
        assert not (
            kanban_root / "projects" / project_name / "HALT"
        ).exists(), f"A project HALT file was written for an unrecognized TESTER state.\n{out}"
        assert not (kanban_root / "HALT").exists(), out

        bugs = sorted((kanban_root / "projects" / project_name / "bugs").glob("BUG-*.md"))
        assert len(bugs) == 1, f"expected exactly one filed bug; got {bugs}\n{out}"
        assert "`WONT-DO`" in bugs[0].read_text(encoding="utf-8"), (
            "The filed bug must quote the unrecognized TESTER state ('WONT-DO') verbatim.\n"
            f"{bugs[0].read_text(encoding='utf-8')}"
        )


def _commit_release_notes_on_rc(repo_path: pathlib.Path, rc_branch: str, version: str) -> None:
    """Commit release-notes/<version>.md on the RC branch, as WRITER does, and return to main."""
    _git_local(repo_path, "checkout", rc_branch)
    notes = repo_path / "release-notes" / f"{version}.md"
    notes.parent.mkdir(parents=True, exist_ok=True)
    notes.write_text(
        f"# Release Notes: {version}\n\n## Status\nPENDING-RELEASE\n\n## Summary\nWRITER notes.\n\n"
        "## Features\n- A feature\n\n## Bug Fixes\nNone\n\n## Known Issues\nNone\n",
        encoding="utf-8",
    )
    _git_local(repo_path, "add", "release-notes")
    _git_local(repo_path, "commit", "-m", f"docs: release notes for {version}")
    _git_local(repo_path, "checkout", "main")


class TestFidelityGate:
    """Post-squash fidelity gate: git diff --quiet rc/<v> main halts when trees diverge.

    Each case runs with and without WRITER release notes committed on the RC
    branch: the squash then brings the notes to main on the first run, and the
    gate must still compare the trees.
    """

    @pytest.mark.parametrize("notes_on_rc", [False, True], ids=["notes_generated", "notes_on_rc"])
    def test_fidelity_gate_passes_on_clean_release(self, tmp_path: pathlib.Path, notes_on_rc: bool) -> None:
        """When no commit lands on main mid-RC, the fidelity gate passes and the tag is created.

        The single-lane squash makes main identical to the RC branch.  The fidelity
        gate (git diff --quiet rc/<v> main) must produce zero output and the release
        must complete normally with a local tag; the closing summary says it passed.
        """
        version = "v0.1.0"
        project_name = "gate-pass-test"

        bare_remote = tmp_path / "bare_remote.git"
        repo_path = tmp_path / "dev_repo"
        _init_git_repo_with_remote(repo_path, bare_remote)

        kanban_root = _build_kanban_root_for_rc(tmp_path, project_name, repo_path, push_to_remote="false")

        # Open the RC and add coder work.
        _run_cm_script(
            _OPEN_RC_SCRIPT,
            [version],
            kanban_root,
            project_name,
            repo_root=repo_path,
        )
        rc_branch = f"rc/{version}"
        _simulate_coder_work(repo_path, rc_branch, commit_message="feat: clean feature")
        if notes_on_rc:
            _commit_release_notes_on_rc(repo_path, rc_branch, version)

        # Run cm-release.sh — no mid-RC commit on main, gate should pass.
        result = _run_cm_script(
            _RELEASE_SCRIPT,
            [],
            kanban_root,
            project_name,
            repo_root=repo_path,
        )
        assert result.returncode == 0, (
            f"cm-release.sh failed when fidelity gate should have passed.\n"
            f"stdout: {result.stdout}\nstderr: {result.stderr}"
        )

        # Tag must exist.
        assert _git_tag_exists(repo_path, version), (
            f"Release tag '{version}' not found after clean release (gate should have passed).\n"
            f"stdout: {result.stdout}\nstderr: {result.stderr}"
        )

        # The gate OK line must appear in stdout.
        combined_output = result.stdout + result.stderr
        assert "Fidelity gate" in combined_output and "OK" in combined_output, (
            "Expected 'Fidelity gate' and 'OK' in release output.\n" f"output: {combined_output}"
        )
        assert "Fidelity gate: OK" in result.stdout, f"stdout: {result.stdout}"
        assert "Post-squash fidelity gate passed" in result.stdout, f"stdout: {result.stdout}"

    @pytest.mark.parametrize("notes_on_rc", [False, True], ids=["notes_generated", "notes_on_rc"])
    def test_fidelity_gate_halts_when_main_diverges_mid_rc(self, tmp_path: pathlib.Path, notes_on_rc: bool) -> None:
        """When a commit lands on main mid-RC, the fidelity gate fires before the tag.

        After the RC is opened and coder work is committed, an additional commit
        lands directly on main (simulating an out-of-band change).  The post-squash
        fidelity gate must detect the divergence, print the diff stat to stderr,
        and exit non-zero before creating a tag.  No HALT file is required (the
        gate exits 1 directly); the RC branch must still exist after the failure.
        """
        version = "v0.2.0"
        project_name = "gate-fail-test"

        bare_remote = tmp_path / "bare_remote.git"
        repo_path = tmp_path / "dev_repo"
        _init_git_repo_with_remote(repo_path, bare_remote)

        kanban_root = _build_kanban_root_for_rc(tmp_path, project_name, repo_path, push_to_remote="false")

        # Open the RC and add coder work.
        _run_cm_script(
            _OPEN_RC_SCRIPT,
            [version],
            kanban_root,
            project_name,
            repo_root=repo_path,
        )
        rc_branch = f"rc/{version}"
        _simulate_coder_work(repo_path, rc_branch, commit_message="feat: coder work")
        if notes_on_rc:
            _commit_release_notes_on_rc(repo_path, rc_branch, version)

        # Inject a divergent commit directly on main AFTER the RC was opened.
        # This simulates an out-of-band change (e.g. a hotfix committed to main
        # while the RC was in flight).
        _git_local(repo_path, "checkout", "main")
        (repo_path / "hotfix.txt").write_text("hotfix content\n", encoding="utf-8")
        _git_local(repo_path, "add", "hotfix.txt")
        _git_local(repo_path, "commit", "-m", "hotfix: emergency fix landed mid-RC")

        # Run cm-release.sh — gate must fire.
        result = _run_cm_script(
            _RELEASE_SCRIPT,
            [],
            kanban_root,
            project_name,
            repo_root=repo_path,
        )
        assert result.returncode != 0, (
            "cm-release.sh must exit non-zero when fidelity gate detects divergence.\n"
            f"stdout: {result.stdout}\nstderr: {result.stderr}"
        )

        # The release tag must NOT have been created.
        assert not _git_tag_exists(repo_path, version), (
            f"Release tag '{version}' was created despite fidelity gate divergence.\n"
            f"stdout: {result.stdout}\nstderr: {result.stderr}"
        )

        # The fidelity-gate divergence message must appear in output.
        combined_output = result.stdout + result.stderr
        assert "DIVERGENCE" in combined_output or "fidelity gate" in combined_output.lower(), (
            "Expected divergence or fidelity gate error in output.\n" f"output: {combined_output}"
        )
        assert "cm-release.trigger-11.fidelity-gate-divergence" in result.stderr, f"stderr: {result.stderr}"


    @pytest.mark.parametrize("way_out", ["keep", "drop"])
    def test_either_printed_way_out_of_the_fidelity_stop_ships_the_next_release(
        self, tmp_path: pathlib.Path, way_out: str
    ) -> None:
        """The fidelity stop's remedy, read from the HALT file alone, gets the release out.

        After the stop main is still at the commit that landed on it. Running
        the keep command (merge main into the RC branch) or the drop command
        (revert the commit on main) as printed, clearing the HALT and running
        the release again tags a release with both changes or with only the
        RC's work.
        """
        version = "v0.2.1"
        project_name = "gate-way-out-test"
        repo_path = tmp_path / "dev_repo"
        _init_git_repo_with_remote(repo_path, tmp_path / "bare_remote.git")
        kanban_root = _build_kanban_root_for_rc(tmp_path, project_name, repo_path, push_to_remote="false")
        _run_cm_script(_OPEN_RC_SCRIPT, [version], kanban_root, project_name, repo_root=repo_path)
        _simulate_coder_work(repo_path, f"rc/{version}", commit_message="feat: coder work")
        _git_local(repo_path, "checkout", "main")
        (repo_path / "hotfix.txt").write_text("hotfix content\n", encoding="utf-8")
        _git_local(repo_path, "add", "hotfix.txt")
        _git_local(repo_path, "commit", "-m", "hotfix: landed on main mid-RC")
        hotfix = _git_local(repo_path, "rev-parse", "HEAD")

        stopped = _run_cm_script(_RELEASE_SCRIPT, [], kanban_root, project_name, repo_root=repo_path)

        assert stopped.returncode != 0, f"stdout: {stopped.stdout}\nstderr: {stopped.stderr}"
        assert not _git_tag_exists(repo_path, version)
        assert _git_local(repo_path, "rev-parse", "main") == hotfix
        halt_file = kanban_root / "projects" / project_name / "HALT"
        remedy = re.search(r"^# remedy:\s+(.*)$", halt_file.read_text(encoding="utf-8"), re.MULTILINE)
        assert remedy, halt_file.read_text(encoding="utf-8")
        word = " merge --no-edit " if way_out == "keep" else " revert --no-edit "
        (command,) = [c for c in re.findall(r"`([^`]+)`", remedy.group(1)) if word in c]
        done = subprocess.run(["bash", "-c", command], capture_output=True, text=True)
        assert done.returncode == 0, f"{command}\n{done.stdout}\n{done.stderr}"
        halt_file.unlink()

        shipped = _run_cm_script(_RELEASE_SCRIPT, [], kanban_root, project_name, repo_root=repo_path)

        assert shipped.returncode == 0, f"stdout: {shipped.stdout}\nstderr: {shipped.stderr}"
        assert _git_tag_exists(repo_path, version)
        files = _git_local(repo_path, "ls-tree", "-r", "--name-only", version).splitlines()
        assert ("hotfix.txt" in files) == (way_out == "keep"), files


# ---------------------------------------------------------------------------
# Resuming an interrupted close
# ---------------------------------------------------------------------------

_RESUME_VERSION = "v0.3.0"
_RESUME_PREFIX = "ai_"
_RESUME_MAIN = "ai_main"
_RESUME_TAG = f"{_RESUME_PREFIX}{_RESUME_VERSION}"
_RESUME_RC_BRANCH = f"{_RESUME_PREFIX}rc/{_RESUME_VERSION}"
_NO_RC_BRANCH_STOP = f"ERROR: no local {_RESUME_PREFIX}rc/* branch found.\nThere is no active release candidate to close.\n"

# Where each kill lands: the command and argument text the shim kills the
# release on, and whether the command runs first (its effect applied, its
# step not yet on the close marker's finished list).
# RC branch gone, Active RC the version
_KILL_AT_STEP_12 = ("python3", "pgai_agent_kanban.cm.write_rc_state release-state", "before")
_KILL_AFTER_CAMPAIGN_REMOVED = ("rm", "DEFER-LOW-BUGS", "after")  # campaign file gone, no Spend Event yet
_KILL_AFTER_PROMOTION = ("python3", "promote_bundled_items.py", "after")  # bug done, Fixed In not stamped


class _ClosingLane:
    """A release lane with a bundle, one bundled bug, a fixing task, a PASS
    TESTER report and a DEFER-LOW-BUGS campaign the release spends.

    *ship_posture* adds [release] ship_posture to project.cfg; *tester*
    overrides _add_tester_task's report values; *squash_auto_resolve* deletes
    a file on the RC branch that main modifies mid-RC, so Step 6 auto-resolves
    one modify/delete conflict (main's tree then matches the RC's again)."""

    def __init__(
        self,
        parent: pathlib.Path,
        project_name: str,
        *,
        push_to_remote: str = "false",
        ship_posture: str | None = None,
        tester: dict | None = None,
        squash_auto_resolve: bool = False,
    ) -> None:
        self.project_name = project_name
        self.bare_remote = parent / "bare_remote.git"
        self.repo = parent / "dev_repo"
        self.shims = parent / "kill-shims"
        _init_git_repo_with_remote(self.repo, self.bare_remote, main_branch=_RESUME_MAIN)
        self.kanban_root = _build_kanban_root_for_rc(
            parent, project_name, self.repo, push_to_remote=push_to_remote, branch_prefix=_RESUME_PREFIX
        )
        self.proj = self.kanban_root / "projects" / project_name
        if ship_posture is not None:
            cfg = self.proj / "project.cfg"
            cfg.write_text(cfg.read_text(encoding="utf-8") + f"\n[release]\nship_posture = {ship_posture}\n", "utf-8")
        # Step 15's writers, linked so they find their own package in this tree.
        scripts_lib = self.kanban_root / "scripts" / "lib"
        scripts_lib.mkdir(parents=True, exist_ok=True)
        for name in ("metrics_aggregator.py", "metrics_csv_writer.py"):
            (scripts_lib / name).symlink_to(_SCRIPTS_DIR / "lib" / name)
        if squash_auto_resolve:
            (self.repo / "retired.txt").write_text("retired by the RC\n", encoding="utf-8")
            _git_local(self.repo, "add", "retired.txt")
            _git_local(self.repo, "commit", "-m", "A file the RC retires")
            _git_local(self.repo, "push", "origin", _RESUME_MAIN)

        opened = self.run(_OPEN_RC_SCRIPT, [_RESUME_VERSION])
        assert opened.returncode == 0, opened.stdout + opened.stderr
        _simulate_coder_work(self.repo, _RESUME_RC_BRANCH, return_branch=_RESUME_MAIN)
        if squash_auto_resolve:
            _git_local(self.repo, "checkout", _RESUME_RC_BRANCH)
            _git_local(self.repo, "rm", "-q", "retired.txt")
            _git_local(self.repo, "commit", "-m", "Retire retired.txt")
            _git_local(self.repo, "checkout", _RESUME_MAIN)
            (self.repo / "retired.txt").write_text("edited on main mid-RC\n", encoding="utf-8")
            _git_local(self.repo, "commit", "-am", "Edit retired.txt on main")
        self.tester_task = _add_tester_task(self.kanban_root, project_name, _RESUME_VERSION, **(tester or {}))

        self.bug = self.proj / "bugs" / "BUG-0001-closed-by-this-release.md"
        self.bug.parent.mkdir(parents=True, exist_ok=True)
        self.bug.write_text(
            f"# {self.bug.stem}\n\n## Status\nrunning\n\n## Symptom\nSomething misbehaves.\n\n"
            "## Fixed In\n<!-- Written by the release engine at the fixing release. -->\n",
            encoding="utf-8",
        )
        self.bundle = self.proj / "requirements" / f"{_RESUME_VERSION}-bugfix-bundle.md"
        self.bundle.parent.mkdir(parents=True, exist_ok=True)
        self.bundle.write_text(
            f"# {_RESUME_VERSION} bugfix bundle\n\n## Status\nrunning\n\n"
            f"## Bundled Items\n\n- {self.bug.name} (`{self.bug}`)\n",
            encoding="utf-8",
        )
        fixer = self.proj / "tasks" / "CODER-20990101-001-fix-bundled-defect"
        fixer.mkdir(parents=True)
        (fixer / "README.md").write_text(
            f"# Task\n\n## Inputs\n- {self.bug.name}\n\n## Release Version\n{_RESUME_VERSION}\n", encoding="utf-8"
        )
        (fixer / "status.md").write_text("# Status\n\n## State\nDONE\n", encoding="utf-8")
        (self.proj / "DEFER-LOW-BUGS").write_text(f"until={_RESUME_VERSION}\n", encoding="utf-8")
        self.marker = self.proj / "release-state" / f"{_RESUME_VERSION}.closing"

    def run(
        self,
        script: pathlib.Path,
        args: list[str],
        *,
        kill_on: tuple[str, str, str] | None = None,
        env: dict | None = None,
    ) -> subprocess.CompletedProcess:
        """Run a CM script as the leader of its own process group, with *env*
        layered over the inherited environment. With *kill_on* (command, text,
        before|after), a PATH shim for that command SIGKILLs the whole group
        when the script runs it with arguments containing that text: before
        the command runs, or as soon as it returns. No hook in the scripts."""
        extra_env = dict(env or {})
        if kill_on is not None:
            command, needle, when = kill_on
            # For git, git's own binary: a git wrapper earlier on PATH would look git up again and find this shim.
            real = real_command(command)
            assert real and os.access(real, os.X_OK), command
            self.shims.mkdir(exist_ok=True)
            act = "kill -KILL 0" if when == "before" else f'"{real}" "$@"; kill -KILL 0'
            shim = self.shims / command
            shim.write_text(
                f'#!/usr/bin/env bash\ncase " $* " in *"{needle}"*) {act} ;; esac\nexec "{real}" "$@"\n',
                encoding="utf-8",
            )
            shim.chmod(0o755)
            extra_env["PATH"] = f"{self.shims}:{os.environ['PATH']}"
        try:
            return _run_cm_script(
                script,
                args,
                self.kanban_root,
                self.project_name,
                repo_root=self.repo,
                extra_env=extra_env or None,
                timeout=180,
                start_new_session=True,
            )
        finally:
            if kill_on is not None:
                (self.shims / kill_on[0]).unlink()

    def release(
        self, *args: str, kill_on: tuple[str, str, str] | None = None, env: dict | None = None
    ) -> subprocess.CompletedProcess:
        return self.run(_RELEASE_SCRIPT, list(args), kill_on=kill_on, env=env)

    def interrupt(self, kill_on: tuple[str, str, str]) -> None:
        """Run the release until the shim kills it, after the tag."""
        killed = self.release(kill_on=kill_on)
        assert killed.returncode == -9, killed.stdout + killed.stderr
        assert self.marker.is_file(), killed.stdout + killed.stderr
        assert not _git_branch_exists_local(self.repo, _RESUME_RC_BRANCH)
        assert _git_local(self.repo, "rev-parse", f"{_RESUME_TAG}^{{commit}}") == _git_local(
            self.repo, "rev-parse", _RESUME_MAIN
        )

    def set_active_rc(self, value: str) -> None:
        state = self.proj / "release-state.md"
        text = state.read_text(encoding="utf-8")
        state.write_text(re.sub(r"(## Active RC\n)[^\n]*", lambda m: m.group(1) + value, text, count=1), "utf-8")

    def snapshot(self) -> dict:
        """Every file under the project root and the dev tree's working tree, plus every git ref."""
        files = {}
        for base in (self.proj, self.repo):
            for path in sorted(base.rglob("*")):
                if path.is_file() and ".git" not in path.relative_to(base).parts:
                    files[str(path)] = hashlib.sha256(path.read_bytes()).hexdigest()
        refs = _git_local(self.repo, "for-each-ref", "--format=%(refname) %(objectname)")
        return {"files": files, "refs": refs, "head": _git_local(self.repo, "symbolic-ref", "-q", "HEAD")}

    def outcome(self) -> dict:
        """What a finished close leaves, with run-specific timestamps, paths and
        the squashed commit id normalised."""

        def norm(text: str) -> str:
            text = text.replace(str(self.kanban_root.parent), "<lane>")
            # Each lane is its own repository with unpinned commit dates, so the
            # commit the release squashed (a Push Lag Event's RC Tip) differs by construction.
            text = re.sub(r"(RC Tip:[ \t]*)[0-9a-f]{7,64}", r"\1<commit>", text)
            return re.sub(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})?", "<ts>", text)

        rc_json = json.loads((self.proj / "release-state" / f"{_RESUME_VERSION}.json").read_text(encoding="utf-8"))
        history = self.proj / "metrics" / "history.csv"
        archive = self.kanban_root / "archive" / self.project_name
        inbox = self.proj / "operator-inbox.md"
        return {
            "release_state": norm((self.proj / "release-state.md").read_text(encoding="utf-8")),
            "bug": norm(self.bug.read_text(encoding="utf-8")),
            "bundle": norm(self.bundle.read_text(encoding="utf-8")),
            "rc_json": {k: (v if not k.endswith("_at") else v is not None) for k, v in rc_json.items()},
            "history_rows": [line.split(",")[:2] for line in history.read_text(encoding="utf-8").splitlines()[1:]],
            "archive": sorted(str(p.relative_to(archive)) for p in archive.rglob("*")) if archive.exists() else [],
            "campaign_file": (self.proj / "DEFER-LOW-BUGS").exists(),
            "marker": self.marker.exists(),
            "tag_at_main": _git_local(self.repo, "rev-parse", f"{_RESUME_TAG}^{{commit}}")
            == _git_local(self.repo, "rev-parse", _RESUME_MAIN),
            "rc_branch": _git_branch_exists_local(self.repo, _RESUME_RC_BRANCH),
            "remote_refs": sorted(
                line.split()[1]
                for line in _git_local(self.bare_remote, "for-each-ref", "--format=%(objectname) %(refname)").splitlines()
            ),
            # Main's history and tree, the records appended to release-state.md and the operator inbox.
            "main_subjects": _git_local(self.repo, "log", "--format=%s", _RESUME_MAIN).splitlines(),
            "main_files": {
                path: re.sub(r"\d{4}-\d{2}-\d{2}", "<date>", norm(text)) for path, text in self.main_files()
            },
            "records": self.records(),
            "inbox": norm(inbox.read_text(encoding="utf-8")) if inbox.exists() else None,
            "inbox_entries": self.inbox_entries(),
            "halt": (self.proj / "HALT").exists(),
            "release_state_dir": sorted(p.name for p in (self.proj / "release-state").iterdir()),
            "remote_at_local": {
                ref: (
                    _git_local(self.repo, "rev-parse", f"{ref}^{{commit}}")
                    == _git_local(self.bare_remote, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}")
                    if _git_local(self.bare_remote, "for-each-ref", ref)
                    else None
                )
                for ref in (f"refs/heads/{_RESUME_MAIN}", f"refs/tags/{_RESUME_TAG}")
            },
        }

    def main_files(self) -> list[tuple[str, str]]:
        """(path, content) of every file in main's tree."""
        paths = _git_local(self.repo, "ls-tree", "-r", "--name-only", _RESUME_MAIN).splitlines()
        return [(path, _git_local(self.repo, "show", f"{_RESUME_MAIN}:{path}")) for path in paths]

    def records(self) -> dict[str, int]:
        """How many times each "## " section heading appears in release-state.md."""
        text = (self.proj / "release-state.md").read_text(encoding="utf-8")
        headings = re.findall(r"^## (.+?)\s*$", text, re.MULTILINE)
        return {heading: headings.count(heading) for heading in headings}

    def inbox_entries(self) -> int:
        inbox = self.proj / "operator-inbox.md"
        return inbox.read_text(encoding="utf-8").count("### INBOX-") if inbox.exists() else 0


class TestResumeInterruptedClose:
    """A release killed after its tag is finished by the next run of cm-release.sh."""

    @pytest.mark.parametrize(
        ("kill_on", "push_to_remote", "active_rc_at_resume"),
        [
            (_KILL_AT_STEP_12, "false", _RESUME_VERSION),
            (_KILL_AT_STEP_12, "true", _RESUME_VERSION),
            (_KILL_AFTER_CAMPAIGN_REMOVED, "false", "none"),
            (_KILL_AFTER_PROMOTION, "false", "none"),
        ],
        ids=["killed-at-step-12", "killed-at-step-12-pushing", "killed-after-campaign-removed", "killed-after-promotion"],
    )
    def test_resumed_close_matches_an_uninterrupted_release(
        self, tmp_path: pathlib.Path, kill_on: tuple[str, str, str], push_to_remote: str, active_rc_at_resume: str
    ) -> None:
        """The re-run says it resumes, runs only the unfinished post-tag steps
        from the marker's saved state, removes the marker and exits 0, leaving
        what an uninterrupted release of the same lane leaves: release-state
        fields and one record of each event, bundle and bug statuses, Fixed In,
        the per-RC JSON, one metrics row, the archive and the remote refs."""
        whole = _ClosingLane(tmp_path / "whole", "resume-lane", push_to_remote=push_to_remote)
        shipped = whole.release()
        assert shipped.returncode == 0, shipped.stdout + shipped.stderr

        lane = _ClosingLane(tmp_path / "resumed", "resume-lane", push_to_remote=push_to_remote)
        lane.interrupt(kill_on)
        finished = json.loads(lane.marker.read_text(encoding="utf-8"))["finished_steps"]
        assert "tag-narration" in finished and "summary" not in finished, finished
        state = (lane.proj / "release-state.md").read_text(encoding="utf-8")
        assert re.search(rf"## Active RC\n{re.escape(active_rc_at_resume)}\n", state), state
        if kill_on == _KILL_AFTER_CAMPAIGN_REMOVED:
            assert not (lane.proj / "DEFER-LOW-BUGS").exists() and "## Campaign Spend Event" not in state
        if kill_on == _KILL_AFTER_PROMOTION:
            assert "## Status\ndone" in lane.bug.read_text(encoding="utf-8") and "bundle-promotion" not in finished

        resumed = lane.release()
        output = resumed.stdout + resumed.stderr
        assert resumed.returncode == 0, output
        assert f"[cm-release] resuming the close of {_RESUME_VERSION}\n" in resumed.stdout, output
        # Steps on the finished list do not run again.
        for step_line in ("[Step 13a]", "[Step 10]", "[Step 11]"):
            assert step_line not in resumed.stdout, output
        assert "[Step 16c]" in resumed.stdout and "The release is complete locally." in resumed.stdout, output
        restored = "[cm-release] Campaign spend: restored " in resumed.stdout
        assert restored is (kill_on == _KILL_AFTER_CAMPAIGN_REMOVED), output

        assert lane.outcome() == whole.outcome()
        outcome = lane.outcome()
        assert outcome["marker"] is False and outcome["campaign_file"] is False
        assert outcome["release_state"].count("## Campaign Spend Event") == 1, outcome["release_state"]
        assert f"## Last Released\n{_RESUME_VERSION}\n" in outcome["release_state"], outcome["release_state"]
        assert "## Status\ndone" in outcome["bug"] and f"-->\n{_RESUME_VERSION}\n" in outcome["bug"], outcome["bug"]
        assert [row for row in outcome["history_rows"] if _RESUME_VERSION in row] != [], outcome["history_rows"]
        assert len([row for row in outcome["history_rows"] if _RESUME_VERSION in row]) == 1, outcome["history_rows"]
        if push_to_remote == "true":
            assert f"refs/tags/{_RESUME_TAG}" in outcome["remote_refs"], outcome["remote_refs"]
            assert f"refs/heads/{_RESUME_RC_BRANCH}" not in outcome["remote_refs"], outcome["remote_refs"]

    @pytest.mark.parametrize("other_version", ["v0.1.0", "v9.0.0"], ids=["older-marker", "newer-marker"])
    def test_a_marker_of_another_version_does_not_stop_the_resume(
        self, tmp_path: pathlib.Path, other_version: str
    ) -> None:
        """A second close marker, for a version whose tag is not at main's
        head, sorted before or after the killed release's: the re-run resumes
        the marker whose tag is at main's head, names the other in a NOTE,
        exits 0 with an uninterrupted release's outcome, and leaves the other
        marker byte for byte as it was."""
        whole = _ClosingLane(tmp_path / "whole", "resume-lane")
        (whole.proj / "release-state").mkdir(exist_ok=True)
        (whole.proj / "release-state" / f"{other_version}.closing").write_text("{}\n", encoding="utf-8")
        shipped = whole.release()
        assert shipped.returncode == 0, shipped.stdout + shipped.stderr

        lane = _ClosingLane(tmp_path / "resumed", "resume-lane")
        lane.interrupt(_KILL_AT_STEP_12)
        other = lane.marker.with_name(f"{other_version}.closing")
        shutil.copyfile(lane.marker, other)
        other_bytes = other.read_bytes()

        resumed = lane.release()
        output = resumed.stdout + resumed.stderr
        assert resumed.returncode == 0, output
        assert f"[cm-release] resuming the close of {_RESUME_VERSION}\n" in resumed.stdout, output
        assert "[Step 16c]" in resumed.stdout and "The release is complete locally." in resumed.stdout, output
        note = next(line for line in resumed.stderr.splitlines() if "other close marker" in line)
        assert str(other) in note and str(lane.marker) not in note, note
        assert other.read_bytes() == other_bytes
        assert lane.outcome() == whole.outcome()
        assert lane.outcome()["release_state_dir"] == sorted([f"{other_version}.closing", f"{_RESUME_VERSION}.json"])

    def test_another_active_rc_refuses_and_writes_only_one_inbox_entry(self, tmp_path: pathlib.Path) -> None:
        """Active RC naming another version: exit 1 with the dual-channel
        refusal, every file and ref unchanged but one new operator-inbox entry
        naming the marker (refusal-ledger.md is not written); a second run adds
        no entry, and the remedy's write lets the next run finish the close."""
        lane = _ClosingLane(tmp_path, "resume-refusal-lane")
        lane.interrupt(_KILL_AT_STEP_12)
        lane.set_active_rc("v0.9.0")
        inbox = lane.proj / "operator-inbox.md"
        entries_before = inbox.read_text(encoding="utf-8") if inbox.exists() else ""
        before = lane.snapshot()

        refused = lane.release()
        output = refused.stdout + refused.stderr
        assert refused.returncode == 1, output
        assert "resuming the close" not in output, output
        assert "error:   cm-release.close-active-rc-mismatch" in refused.stderr, output
        assert "message: " in refused.stderr and "v0.9.0" in refused.stderr, output
        assert "\nremedy:  " in refused.stderr, output
        after = lane.snapshot()
        changed = {k for k in set(after["files"]) | set(before["files"]) if after["files"].get(k) != before["files"].get(k)}
        assert changed == {str(inbox)}, changed  # refusal-ledger.md included: untouched
        assert (after["refs"], after["head"]) == (before["refs"], before["head"])
        entries = inbox.read_text(encoding="utf-8")
        assert entries.count("### INBOX-") == entries_before.count("### INBOX-") + 1, entries
        assert str(lane.marker) not in entries_before and entries.count(str(lane.marker)) >= 1, entries

        again = lane.release()
        assert again.returncode == 1, again.stdout + again.stderr
        assert inbox.read_text(encoding="utf-8") == entries

        remedy = next(line for line in refused.stderr.splitlines() if line.startswith("remedy:"))
        clear_field = remedy[len("remedy:") :].strip().split(" && ")[0]
        subprocess.run(["bash", "-c", clear_field], check=True, capture_output=True)
        finished = lane.release()
        assert finished.returncode == 0, finished.stdout + finished.stderr
        assert f"[cm-release] resuming the close of {_RESUME_VERSION}" in finished.stdout
        assert not lane.marker.exists()

    @pytest.mark.parametrize("break_it", ["tag-absent", "no-marker", "only-other-versions-marker"])
    def test_an_unresumable_lane_stops_at_step_2_as_before(self, tmp_path: pathlib.Path, break_it: str) -> None:
        """Tag absent, no close marker, or only a marker of a version with no
        tag: the Step 2 'no RC branch' stop, its output and exit unchanged,
        and nothing written."""
        lane = _ClosingLane(tmp_path, "resume-stop-lane")
        lane.interrupt(_KILL_AT_STEP_12)
        if break_it == "tag-absent":
            _git_local(lane.repo, "tag", "-d", _RESUME_TAG)
        elif break_it == "only-other-versions-marker":
            lane.marker.rename(lane.marker.with_name("v0.1.0.closing"))
        else:
            lane.marker.unlink()
        before = lane.snapshot()

        stopped = lane.release()
        assert stopped.returncode == 1, stopped.stdout + stopped.stderr
        assert stopped.stderr.endswith(_NO_RC_BRANCH_STOP), stopped.stderr
        assert "resuming" not in stopped.stdout + stopped.stderr
        assert stopped.stdout.endswith("[Step 2] Finding active RC branch...\n"), stopped.stdout
        assert lane.snapshot() == before

    def test_a_release_task_of_the_version_resumes_the_close_first_then_ends_as_a_leftover_task(
        self, tmp_path: pathlib.Path
    ) -> None:
        """A CM release task for the killed release's version, Active RC none:
        the run resumes the close and finishes it (exit 0). Run again for the
        same task with nothing left to close, it is a leftover release task:
        one Leftover line naming the version and its tag, exit 6, and no ref,
        dev tree file or release-state.md line changed."""
        lane = _ClosingLane(tmp_path, "resume-leftover-lane")
        lane.interrupt(_KILL_AT_STEP_12)
        lane.set_active_rc("none")
        task = "CM-20990101-002-release-0-3-0"
        folder = lane.proj / "tasks" / task
        folder.mkdir(parents=True)
        (folder / "README.md").write_text(f"# {task}\n\n## Release Version\n{_RESUME_VERSION}\n", encoding="utf-8")
        (folder / "status.md").write_text(f"# Status\n\n## Task\n{task}\n\n## State\nWORKING\n", encoding="utf-8")
        env = {"PGAI_TASK_ID": task, "PGAI_CM_SCRIPTED_RELEASE_TASK": ""}

        resumed = lane.release(env=env)
        output = resumed.stdout + resumed.stderr
        assert resumed.returncode == 0, output
        assert f"[cm-release] resuming the close of {_RESUME_VERSION}" in resumed.stdout, output
        assert "Leftover release task:" not in output
        assert not lane.marker.exists()

        before = lane.snapshot()
        state_before = (lane.proj / "release-state.md").read_text(encoding="utf-8")
        again = lane.release(env=env)
        output = again.stdout + again.stderr
        assert again.returncode == 6, output
        lines = [line for line in again.stdout.splitlines() if line.startswith("[cm-release] Leftover release task:")]
        assert len(lines) == 1 and _RESUME_VERSION in lines[0] and _RESUME_TAG in lines[0], output
        assert "cm-release.leftover-release-task" in again.stderr
        after = lane.snapshot()
        assert (after["refs"], after["head"]) == (before["refs"], before["head"])
        repo_files = {path: digest for path, digest in after["files"].items() if path.startswith(str(lane.repo))}
        assert repo_files == {path: digest for path, digest in before["files"].items() if path in repo_files}
        assert (lane.proj / "release-state.md").read_text(encoding="utf-8") == state_before

    @pytest.mark.parametrize("active_rc", [_RESUME_VERSION, "none"])
    def test_a_marker_main_moved_past_is_reported_once_and_the_stop_follows(
        self, tmp_path: pathlib.Path, active_rc: str
    ) -> None:
        """The tag no longer at main's head (a later commit on main): the close
        is not resumed; one operator-inbox entry names the version and the
        steps not done, the marker records it, and the Step 2 stop follows
        unchanged. A later run, even after the entry is closed, writes
        nothing more; nothing else is written."""
        lane = _ClosingLane(tmp_path, "resume-stranded-lane")
        lane.interrupt(_KILL_AT_STEP_12)
        lane.set_active_rc(active_rc)
        _git_local(lane.repo, "checkout", _RESUME_MAIN)
        (lane.repo / "later.txt").write_text("later\n", encoding="utf-8")
        _git_local(lane.repo, "add", "later.txt")
        _git_local(lane.repo, "commit", "-m", "later work on main")
        finished = json.loads(lane.marker.read_text(encoding="utf-8"))["finished_steps"]
        inbox = lane.proj / "operator-inbox.md"
        entries_before = lane.inbox_entries()
        before = lane.snapshot()

        stopped = lane.release()
        output = stopped.stdout + stopped.stderr
        assert stopped.returncode == 1, output
        assert stopped.stderr.endswith(_NO_RC_BRANCH_STOP), output
        assert "resuming" not in stopped.stdout, output
        assert f"[cm-release] NOTE: the close of {_RESUME_VERSION} cannot be resumed" in stopped.stderr, output
        after = lane.snapshot()
        changed = {
            k for k in set(after["files"]) | set(before["files"]) if after["files"].get(k) != before["files"].get(k)
        }
        assert changed == {str(inbox), str(lane.marker)}, changed
        assert (after["refs"], after["head"]) == (before["refs"], before["head"])
        assert lane.inbox_entries() == entries_before + 1, inbox.read_text(encoding="utf-8")
        data = json.loads(lane.marker.read_text(encoding="utf-8"))
        assert data["finished_steps"] == finished
        entry_id = data["stranded_report"]["entry_id"]
        entry = inbox.read_text(encoding="utf-8").split(f"### {entry_id}\n", 1)[1].split("\n### ", 1)[0]
        assert f"rc:{_RESUME_VERSION}" in entry and str(lane.marker) in entry, entry
        not_done = data["stranded_report"]["not_done"]
        assert not_done[-1] == "summary" and "release-state-write" in not_done, not_done
        assert not set(not_done) & set(finished), (not_done, finished)
        assert " ".join(not_done) in entry, entry

        operator_inbox.close_entry(OpsContext(kanban_root=lane.kanban_root), lane.project_name, entry_id)
        closed = inbox.read_text(encoding="utf-8")
        again = lane.release()
        assert again.returncode == 1, again.stdout + again.stderr
        assert "already names the steps not done" in again.stderr, again.stderr
        assert inbox.read_text(encoding="utf-8") == closed

    def test_decide_only_does_not_resume(self, tmp_path: pathlib.Path) -> None:
        """--decide-only on a resumable lane writes nothing and stops at Step 2."""
        lane = _ClosingLane(tmp_path, "resume-decide-lane")
        lane.interrupt(_KILL_AT_STEP_12)
        before = lane.snapshot()

        decided = lane.release("--decide-only")
        output = decided.stdout + decided.stderr
        assert decided.returncode == 1, output
        assert "resuming" not in output, output
        assert decided.stderr.endswith(_NO_RC_BRANCH_STOP), output
        assert lane.snapshot() == before


# ---------------------------------------------------------------------------
# Kill matrix: a release SIGKILLed at every boundary, then run again
# ---------------------------------------------------------------------------

# The post-tag steps in run order, read from the one place that order is written.
_CLOSE_STEPS = re.findall(
    r"^\s*_cm_release_close_run ([a-z-]+) _",
    (_SCRIPTS_DIR / "lib" / "cm" / "release_close.sh").read_text(encoding="utf-8"),
    re.MULTILINE,
)


def _step_done(step: str, when: str) -> tuple[str, str, str]:
    """Kill on the close marker's record that *step* finished: "before" leaves
    the step's effect applied and the step off the finished list, "after"
    leaves both."""
    return ("python3", f"{_RESUME_VERSION}.closing {step} ", when)


# Kill point -> (command, argument text, before|after). Every boundary the
# release crosses: the squash commit, the notes commit, the tag, the end of each
# post-tag step (the summary ends the run itself), and the commands of the steps
# whose own effect lands before their list entry.
_KILL_MATRIX = {
    "after-squash-commit": ("git", f"commit -m Release {_RESUME_VERSION} ", "after"),
    "after-notes-commit": ("git", f"commit -m Add release notes for {_RESUME_VERSION} ", "after"),
    "after-tag": ("git", f"tag --no-sign {_RESUME_TAG} ", "after"),
    **{f"after-step-{step}": _step_done(step, "after") for step in _CLOSE_STEPS if step != "summary"},
    "after-rc-branch-delete-command": ("git", f"branch -D {_RESUME_RC_BRANCH} ", "after"),
    "after-release-state-field-write": ("python3", "pgai_agent_kanban.cm.write_rc_state release-state", "after"),
    "after-bundle-promotion-command": ("python3", "promote_bundled_items.py", "after"),
    "after-metrics-rollup": ("python3", "metrics_aggregator.py", "after"),
    "after-metrics-history-append": ("python3", "metrics_csv_writer.py", "after"),
}
_PRE_TAG_KILLS = ("after-squash-commit", "after-notes-commit")

_FORCE_ARGS = ("--force", "--reason", "operator ships through the systemic-risk stop")
_HIGH_RISK_REPORT = {"recommendation": "SHIP-WITH-CONCERNS", "systemic_risk": "high"}


def _refuse_pushes(lane: _ClosingLane) -> None:
    """The remote turns down every push from now on (reads still work)."""
    hook = lane.bare_remote / "hooks" / "pre-receive"
    hook.write_text("#!/bin/sh\necho 'refused: the remote is read-only' >&2\nexit 1\n", encoding="utf-8")
    hook.chmod(0o755)


def _spend_the_verification_retry(lane: _ClosingLane) -> None:
    """The first release requeues the BLOCKED TESTER task (exit 4); it blocks
    again, so the next release ships unverified with one operator inbox entry."""
    requeued = lane.release()
    assert requeued.returncode == 4, requeued.stdout + requeued.stderr
    (lane.tester_task / "status.md").write_text(
        "# Status\n\n## State\nBLOCKED\n\n## Blockers\nThe gated suites could not start.\n", encoding="utf-8"
    )


# Lane shape -> (_ClosingLane keyword arguments, release.sh arguments, environment, preparation).
_LANE_SHAPES = {
    "local": ({}, (), None, None),
    "pushing": ({"push_to_remote": "true"}, (), None, None),
    # Ships through a trigger-2 stop under ship_posture=always (an Auto-Ship Event), after Step 6
    # auto-resolves a modify/delete conflict (an Auto-Resolve Event), spending the campaign; the
    # remote refuses the RC branch delete and both pushes (a Push Lag Event).
    "always-refused-remote": (
        {
            "push_to_remote": "true",
            "ship_posture": "always",
            "tester": _HIGH_RISK_REPORT,
            "squash_auto_resolve": True,
        },
        (),
        None,
        _refuse_pushes,
    ),
    # The operator forces the same stop under ship_posture=matrix (an Operator Override event).
    "operator-override": (
        {"ship_posture": "matrix", "tester": _HIGH_RISK_REPORT},
        _FORCE_ARGS,
        {"PGAI_AGENT_WAKE_ACTIVE": "0"},
        None,
    ),
    # Verification did not run twice: the release ships with the unverified-ship inbox entry.
    "unverified": (
        {"tester": {"state": "BLOCKED", "blockers": "The gated suites could not start."}},
        (),
        None,
        _spend_the_verification_retry,
    ),
}


# The slow tier (@pytest.mark.slow: deselected by default, run by
# run-integration-tests.sh --full) holds every kill-matrix re-run case except
# these three, which run on every release candidate:
#   - local x after-notes-commit: the pre-tag re-run from scratch, with no
#     close marker;
#   - local x after-tag: the full-path re-run with a marker while the RC
#     branch still exists;
#   - local x after-step-archive: the latest resume, through metrics, Fixed In
#     and the archive.
# The middle of the resume path and a resume that pushes stay covered on every
# release candidate by TestResumeInterruptedClose, which kills at Step 12 in
# `local` and `pushing`, after the campaign file is removed and after promotion.
_RERUN_SHAPES = ("local", "pushing")
_RERUN_KEPT = {("after-notes-commit", "local"), ("after-tag", "local"), ("after-step-archive", "local")}
_RERUN_CASES = [
    pytest.param(
        kill_point,
        shape,
        id=f"{kill_point}-{shape}",
        marks=() if (kill_point, shape) in _RERUN_KEPT else (pytest.mark.slow,),
    )
    for kill_point in _KILL_MATRIX
    for shape in _RERUN_SHAPES
]

# Every write-killed case but auto-ship-event is in the slow tier; that one runs
# on every release candidate as the write-killed representative.
_WRITE_KILLED_KEPT = "auto-ship-event"
_WRITE_KILLED_CASES = [
    pytest.param(
        shape,
        step,
        record,
        id=case_id,
        marks=() if case_id == _WRITE_KILLED_KEPT else (pytest.mark.slow,),
    )
    for shape, step, record, case_id in (
        ("always-refused-remote", "auto-resolve-event", "Auto-Resolve Event", "auto-resolve-event"),
        ("operator-override", "operator-override-event", "Operator Override", "operator-override-event"),
        ("always-refused-remote", "auto-ship-events", "Auto-Ship Event", "auto-ship-event"),
        ("unverified", "auto-ship-events", "operator inbox entry", "unverified-ship-inbox-entry"),
        ("always-refused-remote", "campaign-spend", "Campaign Spend Event", "campaign-spend"),
        ("always-refused-remote", "auto-push", "Push Lag Event", "push-lag-event"),
    )
]


def _lane(parent: pathlib.Path, shape: str) -> _ClosingLane:
    kwargs, _args, _env, prepare = _LANE_SHAPES[shape]
    lane = _ClosingLane(parent, "kill-matrix-lane", **kwargs)
    if prepare is not None:
        prepare(lane)
    return lane


def _ship(lane: _ClosingLane, shape: str, kill_on: tuple[str, str, str] | None = None) -> subprocess.CompletedProcess:
    _kwargs, args, env, _prepare = _LANE_SHAPES[shape]
    return lane.release(*args, kill_on=kill_on, env=env)


@pytest.fixture(scope="module")
def uninterrupted_outcome(tmp_path_factory: pytest.TempPathFactory):
    """The outcome of one uninterrupted release of each lane shape, built once per module."""
    outcomes: dict[str, dict] = {}

    def outcome(shape: str) -> dict:
        if shape not in outcomes:
            lane = _lane(tmp_path_factory.mktemp(f"uninterrupted-{shape}"), shape)
            shipped = _ship(lane, shape)
            assert shipped.returncode == 0, shipped.stdout + shipped.stderr
            outcomes[shape] = lane.outcome()
        return outcomes[shape]

    return outcome


class TestReleaseKillMatrix:
    """release.sh SIGKILLed at each boundary, by PATH shims for git and python3
    that kill its process group on the step's own command; the next run must
    leave what an uninterrupted release of the same lane leaves."""

    def test_every_kept_case_is_a_kill_matrix_case(self) -> None:
        """The cases kept out of the slow tier name real kill points and
        shapes, so the kept and slow cases together are every point in both
        shapes."""
        assert _RERUN_KEPT <= {(point, shape) for point in _KILL_MATRIX for shape in _RERUN_SHAPES}, _RERUN_KEPT
        assert any(case.id == _WRITE_KILLED_KEPT for case in _WRITE_KILLED_CASES), _WRITE_KILLED_KEPT

    @pytest.mark.parametrize(("kill_point", "shape"), _RERUN_CASES)
    def test_the_rerun_after_a_kill_matches_an_uninterrupted_release(
        self, tmp_path: pathlib.Path, uninterrupted_outcome, kill_point: str, shape: str
    ) -> None:
        """The killed run leaves the close marker from the tag on (none before
        it); the re-run exits 0, removes it, and leaves the uninterrupted run's
        tag, main, release-state.md fields and records, campaign spend, bundle
        and bug statuses, Fixed In, per-RC JSON, metrics row, archive, inbox
        and remote refs."""
        lane = _lane(tmp_path, shape)
        killed = _ship(lane, shape, kill_on=_KILL_MATRIX[kill_point])
        assert killed.returncode == -9, killed.stdout + killed.stderr
        assert lane.marker.exists() is (kill_point not in _PRE_TAG_KILLS), killed.stdout + killed.stderr
        if kill_point.startswith("after-step-"):
            finished = json.loads(lane.marker.read_text(encoding="utf-8"))["finished_steps"]
            assert finished[-1] == kill_point.removeprefix("after-step-"), finished

        rerun = _ship(lane, shape)
        output = rerun.stdout + rerun.stderr
        assert rerun.returncode == 0, output
        assert "The release is complete locally." in rerun.stdout, output

        outcome = lane.outcome()
        assert outcome == uninterrupted_outcome(shape)
        assert outcome["marker"] is False and outcome["halt"] is False, output
        assert outcome["records"]["Campaign Spend Event"] == 1, outcome["records"]
        assert "Push Lag Event" not in outcome["records"], outcome["records"]
        assert sum(_RESUME_VERSION in row for row in outcome["history_rows"]) == 1, outcome["history_rows"]
        if shape == "pushing":
            assert outcome["remote_at_local"] == {
                f"refs/heads/{_RESUME_MAIN}": True,
                f"refs/tags/{_RESUME_TAG}": True,
            }, outcome["remote_refs"]
            assert f"refs/heads/{_RESUME_RC_BRANCH}" not in outcome["remote_refs"], outcome["remote_refs"]

    @pytest.mark.parametrize(("shape", "step", "record"), _WRITE_KILLED_CASES)
    def test_a_write_killed_before_its_list_entry_is_not_applied_again(
        self, tmp_path: pathlib.Path, uninterrupted_outcome, shape: str, step: str, record: str
    ) -> None:
        """Killed after a post-write's effect and before the close marker lists
        its step, the release has written the record once; the re-run runs the
        step again and appends nothing, so every record and inbox entry is
        counted as often as in an uninterrupted release."""
        whole = uninterrupted_outcome(shape)
        lane = _lane(tmp_path, shape)
        killed = _ship(lane, shape, kill_on=_step_done(step, "before"))
        assert killed.returncode == -9, killed.stdout + killed.stderr
        finished = json.loads(lane.marker.read_text(encoding="utf-8"))["finished_steps"]
        assert step not in finished, finished
        if record == "operator inbox entry":
            # The requeue that spent the retry wrote one entry already; the ship writes the other.
            assert lane.inbox_entries() == whole["inbox_entries"] == 2, killed.stdout + killed.stderr
        else:
            assert whole["records"][record] == 1 and lane.records()[record] == 1, killed.stdout + killed.stderr

        rerun = _ship(lane, shape)
        output = rerun.stdout + rerun.stderr
        assert rerun.returncode == 0, output
        assert f"[cm-release] resuming the close of {_RESUME_VERSION}\n" in rerun.stdout, output
        outcome = lane.outcome()
        assert (outcome["records"], outcome["inbox_entries"]) == (whole["records"], whole["inbox_entries"]), output
        assert outcome == whole


# ---------------------------------------------------------------------------
# Resuming an interrupted open
# ---------------------------------------------------------------------------

_OPEN_VERSION = "v0.3.0"
_OPEN_PREFIX = "ai_"
_OPEN_MAIN = "ai_main"
_OPEN_RC_BRANCH = f"{_OPEN_PREFIX}rc/{_OPEN_VERSION}"
_OPEN_TASK = "CM-20990101-001-open-rc"
_PACE_BEGIN = "<!-- MEASURED-PACE-GENERATED:BEGIN -->"
_PACE_END = "<!-- MEASURED-PACE-GENERATED:END -->"
_PACE_TRAILER = "Kanban-Script-Commit: measured-pace-refresh"

# Where each kill lands: the command and argument text open-rc's step runs,
# killed right after that command has run (its effect applied).
_KILL_AFTER_STATE_WRITE = ("python3", "pgai_agent_kanban.cm.write_rc_state release-state", "after")
_KILL_AFTER_BRANCH_CUT = ("git", "checkout -b", "after")
_KILL_AFTER_PACE_COMMIT = ("git", _PACE_TRAILER, "after")
_KILL_AFTER_RECORD_WRITE = ("python3", "open-with-attempt", "after")
_KILL_AFTER_PUSH = ("git", "push -u", "after")


class _OpeningLane:
    """A prefixed lane whose README.md and HOW_TO.md carry measured-pace blocks
    older than its one shipped rollup, so an open commits one refresh."""

    def __init__(self, parent: pathlib.Path, project_name: str, *, push_to_remote: str = "false") -> None:
        self.project_name = project_name
        self.parent = parent
        self.bare_remote = parent / "bare_remote.git"
        self.repo = parent / "dev_repo"
        _init_git_repo_with_remote(self.repo, self.bare_remote, main_branch=_OPEN_MAIN)
        for name in ("README.md", "HOW_TO.md"):
            (self.repo / name).write_text(
                f"# {name}\n\n{_PACE_BEGIN}\nplaceholder\n{_PACE_END}\n", encoding="utf-8"
            )
        _git_local(self.repo, "add", "README.md", "HOW_TO.md")
        _git_local(self.repo, "commit", "-m", "Docs with measured-pace blocks")
        _git_local(self.repo, "push", "origin", _OPEN_MAIN)
        self.kanban_root = _build_kanban_root_for_rc(
            parent, project_name, self.repo, push_to_remote=push_to_remote, branch_prefix=_OPEN_PREFIX
        )
        self.proj = self.kanban_root / "projects" / project_name
        rc_dir = self.proj / "metrics" / "rc"
        rc_dir.mkdir(parents=True)
        (rc_dir / "v0.2.0.json").write_text(
            json.dumps(
                {
                    "rc": "v0.2.0",
                    "outcome": "shipped",
                    "wall_time_minutes": 90.0,
                    "tasks": {"total": 4, "by_agent": {"pm": 1, "coder": 2, "cm": 1}},
                    "tokens": {"by_agent": {"pm": {}, "coder": {}, "cm": {}}},
                }
            ),
            encoding="utf-8",
        )
        self.state = self.proj / "release-state.md"
        self.record = self.proj / "release-state" / f"{_OPEN_VERSION}.json"
        self.shims = parent / "shims"

    def shim(self, command: str, needle: str, act: str) -> dict:
        """A PATH shim for *command*: arguments containing *needle* run the
        shell snippet *act* (where "$REAL" is the real command); others exec it.
        git's real binary is taken from git's own exec path: a git wrapper
        earlier on PATH would look git up on PATH again and find this shim."""
        real = real_command(command)
        assert real and os.access(real, os.X_OK), command
        self.shims.mkdir(exist_ok=True)
        shim = self.shims / command
        shim.write_text(
            f'#!/usr/bin/env bash\nREAL="{real}"\ncase " $* " in *"{needle}"*) {act} ;; esac\nexec "$REAL" "$@"\n',
            encoding="utf-8",
        )
        shim.chmod(0o755)
        return {"PATH": f"{self.shims}:{os.environ['PATH']}"}

    def open(self, *args: str, extra_env: dict | None = None) -> subprocess.CompletedProcess:
        """Run open-rc.sh in its own process group, so a shim's kill takes only it."""
        return _run_cm_script(
            _OPEN_RC_SCRIPT,
            list(args),
            self.kanban_root,
            self.project_name,
            repo_root=self.repo,
            extra_env=extra_env,
            timeout=180,
            start_new_session=True,
        )

    def interrupt(self, kill_on: tuple[str, str, str], *args: str) -> None:
        """Run the open until the shim SIGKILLs its process group just after the step's command."""
        command, needle, _when = kill_on
        env = self.shim(command, needle, '"$REAL" "$@"; kill -KILL 0')
        killed = self.open(*args, extra_env=env)
        assert killed.returncode == -9, killed.stdout + killed.stderr
        (self.shims / command).unlink()

    def fields(self) -> dict[str, str]:
        return dict(re.findall(r"## ([^\n]+)\n([^\n]*)\n", self.state.read_text(encoding="utf-8")))

    def snapshot(self) -> dict:
        """Every file under the project root and the dev tree's working tree, the
        dev tree's refs and HEAD, and the remote's refs."""
        files = {}
        for base in (self.proj, self.repo):
            for path in sorted(base.rglob("*")):
                if path.is_file() and ".git" not in path.relative_to(base).parts:
                    files[str(path)] = path.read_bytes()
        return {
            "files": files,
            "refs": _git_local(self.repo, "for-each-ref", "--format=%(refname) %(objectname)"),
            "head": _git_local(self.repo, "symbolic-ref", "-q", "HEAD"),
            "remote_refs": _git_local(self.bare_remote, "for-each-ref", "--format=%(refname) %(objectname)"),
        }

    def outcome(self) -> dict:
        """What a finished open leaves, run-specific timestamps aside."""
        fields = self.fields()
        record = json.loads(self.record.read_text(encoding="utf-8"))
        remote = _git_local(self.bare_remote, "for-each-ref", "--format=%(refname)")
        return {
            "fields": {k: v for k, v in fields.items() if k != "RC Opened At"},
            "opened_at_set": fields.get("RC Opened At", "none") != "none",
            "record": {k: v for k, v in record.items() if not k.endswith("_at")},
            "head": _git_local(self.repo, "symbolic-ref", "-q", "HEAD"),
            "rc_tree": _git_local(self.repo, "rev-parse", f"{_OPEN_RC_BRANCH}^{{tree}}"),
            "rc_commits": _git_local(self.repo, "rev-list", "--count", f"{_OPEN_MAIN}..{_OPEN_RC_BRANCH}"),
            "pace_commits": len(
                _git_local(
                    self.repo, "log", "--format=%H", "--fixed-strings", f"--grep={_PACE_TRAILER}", _OPEN_RC_BRANCH
                ).split()
            ),
            "rc_branches": _git_local(self.repo, "branch", "--list", f"{_OPEN_PREFIX}rc/*", "--format=%(refname)"),
            "remote_rc_branches": [ref for ref in remote.splitlines() if "/rc/" in ref],
            "remote_at_local": (
                _git_local(self.bare_remote, "rev-parse", f"refs/heads/{_OPEN_RC_BRANCH}")
                == _git_local(self.repo, "rev-parse", _OPEN_RC_BRANCH)
                if f"refs/heads/{_OPEN_RC_BRANCH}" in remote
                else None
            ),
        }


class TestResumeInterruptedOpen:
    """An open-rc.sh killed part way is finished by a re-run with the same task id."""

    @pytest.mark.parametrize(
        ("kill_on", "push_to_remote"),
        [
            (_KILL_AFTER_STATE_WRITE, "true"),
            (_KILL_AFTER_BRANCH_CUT, "true"),
            (_KILL_AFTER_PACE_COMMIT, "true"),
            (_KILL_AFTER_RECORD_WRITE, "true"),
            (_KILL_AFTER_PUSH, "true"),
            (_KILL_AFTER_BRANCH_CUT, "false"),
            (_KILL_AFTER_RECORD_WRITE, "false"),
        ],
        ids=[
            "after-state-write",
            "after-branch-cut",
            "after-pace-commit",
            "after-record-write",
            "after-push",
            "after-branch-cut-local-only",
            "after-record-write-local-only",
        ],
    )
    def test_resumed_open_matches_an_uninterrupted_open(
        self, tmp_path: pathlib.Path, kill_on: tuple[str, str, str], push_to_remote: str
    ) -> None:
        """The re-run says it resumes and exits 0, leaving what an uninterrupted
        open leaves: one RC branch with one measured-pace commit, the remote
        branch at that commit, the per-RC record with the same attempt, and the
        same release-state fields; what the killed run made is kept as it was."""
        whole = _OpeningLane(tmp_path / "whole", "open-lane", push_to_remote=push_to_remote)
        opened = whole.open(_OPEN_VERSION, _OPEN_TASK)
        assert opened.returncode == 0, opened.stdout + opened.stderr
        expected = whole.outcome()
        assert expected["pace_commits"] == 1 and expected["rc_commits"] == "1", expected
        assert expected["remote_at_local"] is (True if push_to_remote == "true" else None), expected

        lane = _OpeningLane(tmp_path / "resumed", "open-lane", push_to_remote=push_to_remote)
        lane.interrupt(kill_on, _OPEN_VERSION, _OPEN_TASK)
        killed_fields = lane.fields()
        assert killed_fields["Active RC"] == _OPEN_VERSION and killed_fields["RC Opened By Task"] == _OPEN_TASK
        killed_record = lane.record.read_bytes() if lane.record.exists() else None
        assert (killed_record is not None) is (kill_on in (_KILL_AFTER_RECORD_WRITE, _KILL_AFTER_PUSH))
        killed_rc_sha = (
            _git_local(lane.repo, "rev-parse", _OPEN_RC_BRANCH)
            if _git_branch_exists_local(lane.repo, _OPEN_RC_BRANCH)
            else None
        )

        resumed = lane.open(_OPEN_VERSION, _OPEN_TASK)
        output = resumed.stdout + resumed.stderr
        assert resumed.returncode == 0, output
        assert f"[cm-open-rc] resuming the open of {_OPEN_VERSION} (RC Opened By Task: {_OPEN_TASK})\n" in resumed.stdout
        assert "RC branch opened successfully." in resumed.stdout, output
        assert "ERROR" not in output and "rollback" not in output.lower(), output

        assert lane.outcome() == expected
        # The interrupted open's own values are kept, not recomputed.
        assert lane.fields() == killed_fields
        if killed_record is not None:
            assert lane.record.read_bytes() == killed_record
            assert "Per-RC release-state JSON kept:" in resumed.stdout, output
        if kill_on in (_KILL_AFTER_PACE_COMMIT, _KILL_AFTER_RECORD_WRITE, _KILL_AFTER_PUSH):
            assert _git_local(lane.repo, "rev-parse", _OPEN_RC_BRANCH) == killed_rc_sha
            assert "the refresh is not run again" in resumed.stdout, output
        if kill_on == _KILL_AFTER_PUSH:
            assert "Pushing " not in resumed.stdout and "not pushed again" in resumed.stdout, output

    @pytest.mark.parametrize(
        ("rerun_args", "active_rc"),
        [
            ((_OPEN_VERSION, "CM-20990101-002-another-task"), _OPEN_VERSION),
            ((_OPEN_VERSION,), _OPEN_VERSION),
            (("v0.4.0", _OPEN_TASK), _OPEN_VERSION),
            ((_OPEN_VERSION, _OPEN_TASK), "v0.2.5"),
        ],
        ids=["another-task-id", "no-task-id", "another-version", "active-rc-names-another-version"],
    )
    def test_an_open_that_is_not_resumable_refuses_as_before(
        self, tmp_path: pathlib.Path, rerun_args: tuple[str, ...], active_rc: str
    ) -> None:
        """Active RC naming the version with another task id or none, or naming
        another version: cm-open-rc.active-rc-exists, exit 1, no resume, and
        nothing changed but the shared emitter's refusal ledger."""
        lane = _OpeningLane(tmp_path, "open-refusal-lane", push_to_remote="true")
        lane.interrupt(_KILL_AFTER_BRANCH_CUT, _OPEN_VERSION, _OPEN_TASK)
        if active_rc != _OPEN_VERSION:
            text = lane.state.read_text(encoding="utf-8")
            lane.state.write_text(text.replace(f"## Active RC\n{_OPEN_VERSION}\n", f"## Active RC\n{active_rc}\n"))
        before = lane.snapshot()

        refused = lane.open(*rerun_args)
        output = refused.stdout + refused.stderr
        assert refused.returncode == 1, output
        assert "resuming" not in output, output
        assert f"ERROR: an active RC already exists: {active_rc}\n" in refused.stderr, output
        assert "error:   cm-open-rc.active-rc-exists" in refused.stderr, output
        after = lane.snapshot()
        ledger = str(lane.proj / "refusal-ledger.md")
        changed = {k for k in set(after["files"]) | set(before["files"]) if after["files"].get(k) != before["files"].get(k)}
        assert changed <= {ledger}, changed
        assert {k: v for k, v in after.items() if k != "files"} == {k: v for k, v in before.items() if k != "files"}

    @pytest.mark.parametrize("guard", ["tag-exists", "version-not-greater"])
    def test_tag_and_version_guards_still_refuse_a_resumable_open(self, tmp_path: pathlib.Path, guard: str) -> None:
        """A resumable open whose version is tagged, or not above the last
        release, refuses with that guard's key and exit 1, changing nothing."""
        lane = _OpeningLane(tmp_path, "open-guard-lane")
        lane.interrupt(_KILL_AFTER_STATE_WRITE, _OPEN_VERSION, _OPEN_TASK)
        tag = f"{_OPEN_PREFIX}{_OPEN_VERSION}" if guard == "tag-exists" else f"{_OPEN_PREFIX}v0.4.0"
        _git_local(lane.repo, "tag", tag, _OPEN_MAIN)
        before = lane.snapshot()

        refused = lane.open(_OPEN_VERSION, _OPEN_TASK)
        output = refused.stdout + refused.stderr
        assert refused.returncode == 1, output
        assert f"[cm-open-rc] resuming the open of {_OPEN_VERSION}" in refused.stdout, output
        assert f"error:   cm-open-rc.{guard}" in refused.stderr, output
        after = lane.snapshot()
        ledger = str(lane.proj / "refusal-ledger.md")
        changed = {k for k in set(after["files"]) | set(before["files"]) if after["files"].get(k) != before["files"].get(k)}
        assert changed <= {ledger}, changed
        assert {k: v for k, v in after.items() if k != "files"} == {k: v for k, v in before.items() if k != "files"}

    @pytest.mark.parametrize("kill_on", [_KILL_AFTER_STATE_WRITE, _KILL_AFTER_PUSH], ids=["nothing-kept", "all-kept"])
    def test_a_failed_resumed_open_rolls_back_only_its_own_work(
        self, tmp_path: pathlib.Path, kill_on: tuple[str, str, str]
    ) -> None:
        """A resumed open that fails at its last step (the switch back to main)
        removes the branch, remote branch and record it created, keeps every
        one that existed at run start -- the remote branch too, even when this
        run pushed to it -- restores release-state.md to its run-start bytes
        and leaves the dev tree on main."""
        lane = _OpeningLane(tmp_path, "open-rollback-lane", push_to_remote="true")
        lane.interrupt(kill_on, _OPEN_VERSION, _OPEN_TASK)
        if kill_on == _KILL_AFTER_PUSH:
            # A commit the remote does not hold yet, so the resumed run pushes.
            _simulate_coder_work(lane.repo, _OPEN_RC_BRANCH, return_branch=_OPEN_RC_BRANCH)
        _git_local(lane.repo, "checkout", _OPEN_MAIN)
        before = lane.snapshot()
        local_before = _git_branch_exists_local(lane.repo, _OPEN_RC_BRANCH)
        remote_before = _git_branch_exists_on_bare_remote(lane.bare_remote, _OPEN_RC_BRANCH)

        counter = lane.shims / "switch-back-count"
        fail_second = f'n=$(( $(cat "{counter}" 2>/dev/null || echo 0) + 1 )); echo "$n" > "{counter}"; [ "$n" -eq 2 ] && exit 1'
        failed = lane.open(_OPEN_VERSION, _OPEN_TASK, extra_env=lane.shim("git", f" checkout {_OPEN_MAIN} ", fail_second))
        output = failed.stdout + failed.stderr
        assert failed.returncode == 1, output
        assert f"[cm-open-rc] resuming the open of {_OPEN_VERSION}" in failed.stdout, output
        assert "attempting rollback" in failed.stderr and "WARNING" not in failed.stderr, output

        after = lane.snapshot()
        assert after["head"] == f"refs/heads/{_OPEN_MAIN}"
        assert lane.state.read_bytes() == before["files"][str(lane.state)]
        assert _git_branch_exists_local(lane.repo, _OPEN_RC_BRANCH) is local_before
        assert _git_branch_exists_on_bare_remote(lane.bare_remote, _OPEN_RC_BRANCH) is remote_before
        assert lane.record.exists() is (str(lane.record) in before["files"])
        if kill_on == _KILL_AFTER_PUSH:
            # The run's own push moved only the remote branch and its tracking ref.
            own = [line for line in before["refs"].splitlines() if not line.startswith("refs/remotes/")]
            assert [line for line in after["refs"].splitlines() if not line.startswith("refs/remotes/")] == own
            assert after["files"] == before["files"]
            assert "Kept, because they existed at run start: local branch " in failed.stderr, output
        else:
            assert not local_before and not remote_before and not lane.record.exists()


# ---------------------------------------------------------------------------
# The exit table, with and without --detailed-exit, and a diagnosis session
# ---------------------------------------------------------------------------

_EXIT_VERSION = "v0.1.0"
_DETAILED_FLAGS = {"plain": [], "detailed_exit": ["--detailed-exit"]}


def _exit_table_lane(tmp_path: pathlib.Path, project_name: str, scenario: str) -> tuple:
    """A local-only lane set up for one exit-table *scenario*: the RC is
    opened and carries work unless the scenario is ``no_active_rc``."""
    bare_remote = tmp_path / "bare_remote.git"
    repo_path = tmp_path / "dev_repo"
    _init_git_repo_with_remote(repo_path, bare_remote)
    kanban_root = _build_kanban_root_for_rc(tmp_path, project_name, repo_path, push_to_remote="false")
    if scenario == "halt":
        project_cfg = kanban_root / "projects" / project_name / "project.cfg"
        project_cfg.write_text(
            project_cfg.read_text(encoding="utf-8") + "\n[release]\nship_posture = matrix\n", encoding="utf-8"
        )
    if scenario != "no_active_rc":
        opened = _run_cm_script(_OPEN_RC_SCRIPT, [_EXIT_VERSION], kanban_root, project_name, repo_root=repo_path)
        assert opened.returncode == 0, f"stdout: {opened.stdout}\nstderr: {opened.stderr}"
        _simulate_coder_work(repo_path, f"rc/{_EXIT_VERSION}")
    if scenario == "ship":
        _add_tester_task(kanban_root, project_name, _EXIT_VERSION)
    elif scenario == "halt":
        _add_tester_task(
            kanban_root, project_name, _EXIT_VERSION, recommendation="SHIP-WITH-CONCERNS", systemic_risk="high"
        )
    elif scenario == "requeue":
        _add_tester_task(kanban_root, project_name, _EXIT_VERSION, state="BLOCKED", blockers="no venv")
    return repo_path, kanban_root


def _tree_snapshot(repo_path: pathlib.Path, kanban_root: pathlib.Path) -> dict:
    """Every file under the kanban root (path -> sha256) and the dev tree's
    HEAD, refs and working-tree status."""
    return {
        "files": {
            str(path.relative_to(kanban_root)): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in sorted(kanban_root.rglob("*"))
            if path.is_file()
        },
        "head": _git_local(repo_path, "rev-parse", "--symbolic-full-name", "HEAD"),
        "refs": _git_local(repo_path, "for-each-ref", "--format=%(refname) %(objectname)"),
        "status": _git_local(repo_path, "status", "--porcelain", "--untracked-files=all"),
    }


class TestDetailedExitTable:
    """Every exit-table row of release.sh and open-rc.sh with and without
    --detailed-exit, and both scripts in a diagnosis session."""

    @pytest.mark.parametrize("flag_id", sorted(_DETAILED_FLAGS))
    @pytest.mark.parametrize(
        "scenario, plain_status, detailed_status",
        [("ship", 0, 0), ("no_active_rc", 1, 1), ("halt", 1, 7), ("requeue", 4, 4)],
        ids=["ship", "no_active_rc", "halt", "requeue"],
    )
    def test_release_exit_status(
        self, tmp_path: pathlib.Path, flag_id: str, scenario: str, plain_status: int, detailed_status: int
    ) -> None:
        """Only a HALT changes its status under --detailed-exit (1 becomes
        7), and it still writes the HALT file, the HALT Event and the
        operator inbox entry a plain run writes."""
        project_name = "exit-table-release"
        repo_path, kanban_root = _exit_table_lane(tmp_path, project_name, scenario)
        flags = _DETAILED_FLAGS[flag_id]

        result = _run_cm_script(_RELEASE_SCRIPT, flags, kanban_root, project_name, repo_root=repo_path)

        out = f"stdout: {result.stdout}\nstderr: {result.stderr}"
        expected = detailed_status if flags else plain_status
        assert result.returncode == expected, out
        proj = kanban_root / "projects" / project_name
        assert (proj / "HALT").is_file() is (scenario == "halt"), out
        assert _git_tag_exists(repo_path, _EXIT_VERSION) is (scenario == "ship"), out
        if scenario == "halt":
            assert "cm-release.trigger-2.systemic-risk-high" in (proj / "HALT").read_text(encoding="utf-8")
            assert "## HALT Event" in (proj / "release-state.md").read_text(encoding="utf-8"), out
            inbox = proj / "operator-inbox.md"
            assert inbox.is_file() and "cm-release.trigger-2.systemic-risk-high" in inbox.read_text(
                encoding="utf-8"
            ), out

    @pytest.mark.parametrize("flag_id", sorted(_DETAILED_FLAGS))
    @pytest.mark.parametrize(
        "scenario, plain_status, detailed_status",
        [("open", 0, 0), ("version_format", 1, 1), ("branch_exists", 1, 1), ("active_rc_exists", 1, 8)],
        ids=["open", "version_format", "branch_exists", "active_rc_exists"],
    )
    def test_open_rc_exit_status(
        self, tmp_path: pathlib.Path, flag_id: str, scenario: str, plain_status: int, detailed_status: int
    ) -> None:
        """Only the second-open-RC refusal changes its status under
        --detailed-exit (1 becomes 8); either way it changes no release
        state and no branch."""
        project_name = "exit-table-open"
        bare_remote = tmp_path / "bare_remote.git"
        repo_path = tmp_path / "dev_repo"
        _init_git_repo_with_remote(repo_path, bare_remote)
        kanban_root = _build_kanban_root_for_rc(tmp_path, project_name, repo_path, push_to_remote="false")
        version = "v0.2.0"
        if scenario == "version_format":
            version = "0.2"
        elif scenario == "branch_exists":
            _git_local(repo_path, "branch", f"rc/{version}")
        elif scenario == "active_rc_exists":
            first = _run_cm_script(_OPEN_RC_SCRIPT, ["v0.1.0"], kanban_root, project_name, repo_root=repo_path)
            assert first.returncode == 0, f"stdout: {first.stdout}\nstderr: {first.stderr}"
        before = _tree_snapshot(repo_path, kanban_root)

        result = _run_cm_script(
            _OPEN_RC_SCRIPT, [*_DETAILED_FLAGS[flag_id], version], kanban_root, project_name, repo_root=repo_path
        )

        out = f"stdout: {result.stdout}\nstderr: {result.stderr}"
        assert result.returncode == (detailed_status if _DETAILED_FLAGS[flag_id] else plain_status), out
        if scenario == "open":
            assert _git_branch_exists_local(repo_path, f"rc/{version}"), out
        else:
            # A refusal through the shared emitter records itself in the
            # refusal ledger; the release state and the dev tree are unchanged.
            after = _tree_snapshot(repo_path, kanban_root)
            for key in ("head", "refs", "status"):
                assert after[key] == before[key], out
            state_files = {k: v for k, v in before["files"].items() if "release-state" in k}
            assert {k: v for k, v in after["files"].items() if "release-state" in k} == state_files, out
        if scenario == "active_rc_exists":
            assert "cm-open-rc.active-rc-exists" in result.stderr, out

    @pytest.mark.parametrize("flag_id", sorted(_DETAILED_FLAGS))
    def test_open_rc_failing_git_step_exits_1_after_the_rollback(self, tmp_path: pathlib.Path, flag_id: str) -> None:
        """A git command that fails mid-sequence (here the checkout of main in
        a dev_tree_path that does not exist, git's status 128) ends the run
        with 1 after the rollback, with or without --detailed-exit; the
        rollback line names both statuses and release-state.md is restored."""
        project_name = "exit-table-git-step"
        missing_tree = tmp_path / "does-not-exist"
        kanban_root = _build_kanban_root_for_rc(tmp_path, project_name, missing_tree, push_to_remote="false")
        state_file = kanban_root / "projects" / project_name / "release-state.md"
        state_before = state_file.read_bytes()

        result = _run_cm_script(
            _OPEN_RC_SCRIPT,
            [*_DETAILED_FLAGS[flag_id], "v0.4.0"],
            kanban_root,
            project_name,
            extra_env={"REPO_ROOT": ""},
        )

        out = f"stdout: {result.stdout}\nstderr: {result.stderr}"
        assert result.returncode == 1, out
        assert re.search(r"FAILED \(exit 1; a step exited \d+\) — attempting rollback", result.stderr), out
        assert "--- Rollback complete." in result.stderr, out
        assert state_file.read_bytes() == state_before, out
        assert not missing_tree.exists(), out

    @pytest.mark.parametrize("task_id", ["CM-20990101-001-release-demo", ""], ids=["task_id_set", "task_id_unset"])
    @pytest.mark.parametrize("flag_id", sorted(_DETAILED_FLAGS))
    @pytest.mark.parametrize("script", [_RELEASE_SCRIPT, _OPEN_RC_SCRIPT], ids=["release", "open_rc"])
    def test_diagnosis_session_refuses_and_writes_nothing(
        self, tmp_path: pathlib.Path, script: pathlib.Path, flag_id: str, task_id: str
    ) -> None:
        """Under PGAI_CM_DIAGNOSIS=1 a run that would release (or open) is
        refused with 1 before it reads or writes anything: no HALT file,
        release-state.md change, branch, tag, marker or inbox entry. The
        message and remedy name the task's own operation log, where the
        wake's scripted run wrote its output, and the remedy run in a shell
        prints that log. With PGAI_TASK_ID unset the remedy shows the newest
        operation log of the project's tasks and carries no placeholder."""
        project_name = "diagnosis-lane"
        repo_path, kanban_root = _exit_table_lane(tmp_path, project_name, "halt")
        op = "release" if script == _RELEASE_SCRIPT else "open-rc"
        log_task = task_id or "CM-20990101-002-scripted-run"
        task_log = kanban_root / "projects" / project_name / "tasks" / log_task / "logs" / f"{op}.log"
        task_log.parent.mkdir(parents=True)
        task_log.write_text(f"--- the wake's scripted {op} run ---\n", encoding="utf-8")
        args = ["--project", project_name, *_DETAILED_FLAGS[flag_id]] + (
            ["v1.0.0"] if script == _OPEN_RC_SCRIPT else []
        )
        before = _tree_snapshot(repo_path, kanban_root)

        result = _run_cm_script(
            script,
            args,
            kanban_root,
            project_name,
            repo_root=repo_path,
            extra_env={"PGAI_CM_DIAGNOSIS": "1", "PGAI_TASK_ID": task_id},
        )

        out = f"stdout: {result.stdout}\nstderr: {result.stderr}"
        assert result.returncode == 1, out
        assert result.stdout == "", out
        key = "cm-release" if script == _RELEASE_SCRIPT else "cm-open-rc"
        assert re.search(rf"^error:\s+{key}\.diagnosis-session-refused$", result.stderr, re.MULTILINE), out
        message = re.search(r"^message:\s+(.*)$", result.stderr, re.MULTILINE).group(1)
        remedy = re.search(r"^remedy:\s+(.*)$", result.stderr, re.MULTILINE).group(1)
        for field in (message, remedy):
            assert "cm-batch-" not in field and "logs/agents" not in field, out
        if task_id:
            assert str(task_log) in message and str(task_log) in remedy, out
        else:
            tasks_dir = f"{kanban_root}/projects/{project_name}/tasks/"
            assert tasks_dir in message and f"logs/{op}.log" in message, out
            assert tasks_dir in remedy and f"logs/{op}.log" in remedy, out
        assert "<" not in remedy, out
        shown = subprocess.run(["bash", "-c", remedy], capture_output=True, text=True, timeout=30)
        assert shown.returncode == 0 and shown.stdout == task_log.read_text(encoding="utf-8"), shown.stderr
        assert _tree_snapshot(repo_path, kanban_root) == before, out

    @pytest.mark.parametrize(
        "script, codes",
        [(_RELEASE_SCRIPT, (0, 1, 3, 4, 5, 6, 7, 9)), (_OPEN_RC_SCRIPT, (0, 1, 8))],
        ids=["release", "open_rc"],
    )
    def test_help_lists_every_exit_code_and_runs_in_a_diagnosis_session(
        self, script: pathlib.Path, codes: tuple
    ) -> None:
        env = dict(os.environ, PGAI_CM_DIAGNOSIS="1")
        result = subprocess.run(["bash", str(script), "--help"], capture_output=True, text=True, env=env)
        assert result.returncode == 0, result.stderr
        assert "--detailed-exit" in result.stdout.splitlines()[0], result.stdout
        assert "PGAI_CM_DIAGNOSIS" in result.stdout, result.stdout
        exit_block = result.stdout.split("Exit codes:\n", 1)[1]
        listed = {int(match) for match in re.findall(r"^  (\d)  ", exit_block, re.MULTILINE)}
        assert listed == set(codes), exit_block
