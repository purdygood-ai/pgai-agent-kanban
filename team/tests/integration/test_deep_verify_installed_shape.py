"""
test_deep_verify_installed_shape.py
=====================================
Integration coverage for the installed-kanban-root tree-state resolution: a
deep-verify run invoked from an *installed* kanban root -- team/scripts/
deep-verify.sh copied to $KANBAN_ROOT/scripts/ with no repository checkout
above it, exactly the shape the shipped weekly cron entry (team/scripts/
cron-suggested.template.txt) runs against -- must record the version and
commit of the configured dev tree, never the literal string "unknown" when
a resolvable dev tree exists, and must run the project's hook there.

A resolution that derives the tree purely from the script's own directory
(team/scripts/../..) is right in a checkout but wrong from an install: there
../.. is the *parent* of the kanban root, which has neither a VERSION file
nor a git repository, and the ledger would record "unknown" for both fields.

This file builds an install-shaped sandbox -- a scripts/ directory (plus the
pgai_agent_kanban/ package and config/ it depends on) with no repository
above it -- points PGAI_DEV_TREE_PATH at a separate, real git repository the
fixture builds for itself, gives the project a kanban-side hook that passes,
and asserts the ledger record names that tree by version and commit and the
hook ran with it as its working directory.

No test builds an image or starts a container engine. Nothing here reads or
writes the live install or any real project's ledger.

Test names describe behaviour under test, never bug/task IDs (team/roles/TESTER.md,
Test Authoring Guidelines, anti-pattern 6).
"""

from __future__ import annotations

import os
import pathlib
import re
import shutil
import subprocess

import pytest
from tests.fixtures.binary_guard import require_binary
from tests.fixtures.scrubbed_subprocess_env import scrub_agent_scoped_env


@pytest.fixture(autouse=True)
def _require_git() -> None:
    """Skip every test in this module when git is not on PATH.

    Every test here builds, inspects, or drives a real git repository; a
    module-wide autouse guard keeps that requirement in one place instead
    of repeating a per-test check at each git-dependent call site.
    """
    require_binary("git", label="deep-verify-installed-shape")


# ---------------------------------------------------------------------------
# Path resolution -- anchored to this file's own location.
# test file:  team/tests/integration/test_deep_verify_installed_shape.py
# team/:      .../team
# ---------------------------------------------------------------------------
_TEAM_DIR = pathlib.Path(__file__).parent.parent.parent

# A passing hook that leaves its working directory where the test can read it.
_HOOK_PASS_RECORDING_CWD = """\
#!/usr/bin/env bash
pwd > "$PGAI_DEEP_VERIFY_LOG_DIR/cwd.txt"
exit 0
"""


# ---------------------------------------------------------------------------
# Fixture helpers
# ---------------------------------------------------------------------------


def _build_install_shaped_root(tmp_path: pathlib.Path) -> pathlib.Path:
    """Build a kanban root shaped like install.sh's output: a scripts/
    directory (plus the pgai_agent_kanban/ package and config/ it needs)
    with NO repository checkout above it -- the exact layout the shipped
    weekly cron entry runs deep-verify.sh against."""
    root = tmp_path / "kanban_installed"
    root.mkdir(parents=True, exist_ok=True)
    shutil.copytree(_TEAM_DIR / "scripts", root / "scripts")
    shutil.copytree(_TEAM_DIR / "pgai_agent_kanban", root / "pgai_agent_kanban")
    if (_TEAM_DIR / "config").is_dir():
        shutil.copytree(_TEAM_DIR / "config", root / "config")
    (root / "projects").mkdir(parents=True, exist_ok=True)
    return root


def _build_dev_tree(tmp_path: pathlib.Path, version: str) -> tuple[pathlib.Path, str]:
    """Build a small, real git repository under tmp_path carrying a VERSION
    file, standing in for the operator-configured dev-tree checkout a real
    install points PGAI_DEV_TREE_PATH / kanban.cfg's [paths] dev_tree_path
    at. Returns (path, short-commit-sha)."""
    dev_tree = tmp_path / "dev_tree_checkout"
    dev_tree.mkdir(parents=True, exist_ok=True)
    (dev_tree / "VERSION").write_text(f"{version}\n", encoding="utf-8")

    env = dict(os.environ)
    env["GIT_AUTHOR_NAME"] = "Test Fixture"
    env["GIT_AUTHOR_EMAIL"] = "fixture@example.invalid"
    env["GIT_COMMITTER_NAME"] = "Test Fixture"
    env["GIT_COMMITTER_EMAIL"] = "fixture@example.invalid"
    subprocess.run(["git", "init", "--quiet"], cwd=str(dev_tree), env=env, check=True)
    subprocess.run(["git", "add", "VERSION"], cwd=str(dev_tree), env=env, check=True)
    subprocess.run(
        ["git", "commit", "--quiet", "-m", "seed VERSION for installed-shape fixture"],
        cwd=str(dev_tree),
        env=env,
        check=True,
    )
    commit = subprocess.run(
        ["git", "rev-parse", "--short", "HEAD"],
        cwd=str(dev_tree),
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    return dev_tree, commit


def _write_hook(project_dir: pathlib.Path) -> pathlib.Path:
    hook = project_dir / "hooks" / "deep-verify.sh"
    hook.parent.mkdir(parents=True, exist_ok=True)
    hook.write_text(_HOOK_PASS_RECORDING_CWD, encoding="utf-8")
    hook.chmod(0o755)
    return hook


def _register_project(install_root: pathlib.Path, project: str) -> pathlib.Path:
    (install_root / "projects.cfg").write_text(f"[project:{project}]\npriority = 1\n", encoding="utf-8")
    project_dir = install_root / "projects" / project
    project_dir.mkdir(parents=True, exist_ok=True)
    (project_dir / "project.cfg").write_text(f"[project]\nproject_name = {project}\n", encoding="utf-8")
    return project_dir


# ---------------------------------------------------------------------------
# The test
# ---------------------------------------------------------------------------


def test_installed_shape_run_records_the_configured_dev_tree_and_runs_the_hook_there(
    tmp_path: pathlib.Path,
) -> None:
    install_root = _build_install_shaped_root(tmp_path)
    project = "demo-app"
    project_dir = _register_project(install_root, project)
    _write_hook(project_dir)

    dev_tree, expected_commit = _build_dev_tree(tmp_path, "v9.9.9")

    env = dict(os.environ)
    env["PGAI_AGENT_KANBAN_ROOT_PATH"] = str(install_root)
    env["PGAI_DEV_TREE_PATH"] = str(dev_tree)
    scrub_agent_scoped_env(env)
    env.pop("PGAI_PROJECT_NAME", None)

    # --- Run the verb the way an operator runs it on an installed root:
    # $KANBAN_ROOT/scripts/deep-verify.sh --project <name>, from a script
    # whose own directory has no repository above it. ---
    result = subprocess.run(
        ["bash", str(install_root / "scripts" / "deep-verify.sh"), "--project", project],
        capture_output=True,
        text=True,
        env=env,
        timeout=60,
    )
    assert result.returncode == 0, result.stdout + result.stderr

    ledger_text = (project_dir / "deep-verify-ledger.md").read_text(encoding="utf-8")

    # The ledger must never record the literal "unknown" sentinel when a
    # resolvable dev tree exists.
    assert "unknown" not in ledger_text

    header_match = re.search(r"## Deep-Verify Run: \S+ — demo-app — (\S+)", ledger_text)
    assert header_match, ledger_text
    assert header_match.group(1) == "v9.9.9"
    assert "- Verdict: passed" in ledger_text

    commit_match = re.search(r"- Commit: (\S+)", ledger_text)
    assert commit_match, ledger_text
    assert commit_match.group(1) == expected_commit

    # The hook ran with the configured dev tree as its working directory.
    [cwd_file] = list((project_dir / "logs" / "deep-verify").glob("*/cwd.txt"))
    assert pathlib.Path(cwd_file.read_text(encoding="utf-8").strip()).resolve() == dev_tree.resolve()
