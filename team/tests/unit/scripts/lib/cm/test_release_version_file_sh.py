"""Tests of team/scripts/lib/cm/release_version_file.sh: the VERSION file a release commits."""

from __future__ import annotations

import pathlib

import pytest

from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.fixtures.throwaway_repo import ThrowawayRepo
from tests.unit.shell_harness import run_bash

pytestmark = pytest.mark.rule("VER-07")

# release.sh defines git_step; here a git step only runs its command.
STEP = """
set -euo pipefail
source scripts/lib/project_paths.sh
source scripts/lib/cm/release_version_file.sh
git_step() { shift; "$@"; }
cm_release_write_version_file
"""


def _write_version(tmp_path: pathlib.Path, root: pathlib.Path, repo: ThrowawayRepo) -> None:
    """Run the release's VERSION step for ai_v1.4.0 in a project whose branch prefix is ai_."""
    cfg = root / "projects/project-a/project.cfg"
    cfg.write_text("[project]\nproject_name = project-a\nbranch_prefix = ai_\n", encoding="utf-8")
    env = build_scrubbed_env(
        home_dir=tmp_path,
        extra_env={
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp"),
            "PROJECT_NAME": "project-a",
            "REPO_ROOT": str(repo.tree),
            "ACTIVE_RC": "ai_v1.4.0",
        },
    )
    result = run_bash(tmp_path, STEP, base_env=env)
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("before", ["no-file", "older-version", "right-but-uncommitted", "ignored-by-git"])
def test_a_release_commits_the_bare_version(tmp_path, two_project_root, throwaway_repo, before):
    if before == "older-version":
        throwaway_repo.commit("VERSION", "v1.3.0\n")
    elif before == "right-but-uncommitted":
        (throwaway_repo.tree / "VERSION").write_text("v1.4.0\n", encoding="utf-8")
    elif before == "ignored-by-git":
        throwaway_repo.commit(".gitignore", "VERSION\n")

    _write_version(tmp_path, two_project_root, throwaway_repo)

    assert (throwaway_repo.tree / "VERSION").read_bytes() == b"v1.4.0\n"
    assert throwaway_repo.git("show", "HEAD:VERSION") == "v1.4.0"
    assert throwaway_repo.git("diff", "--name-only", "HEAD~1", "HEAD") == "VERSION"
    assert throwaway_repo.git("status", "--porcelain") == ""


def test_a_second_run_changes_nothing(tmp_path, two_project_root, throwaway_repo):
    head = throwaway_repo.commit("VERSION", "v1.4.0\n")

    _write_version(tmp_path, two_project_root, throwaway_repo)

    assert throwaway_repo.git("rev-parse", "HEAD") == head
    assert throwaway_repo.git("status", "--porcelain") == ""
    assert (throwaway_repo.tree / "VERSION").read_bytes() == b"v1.4.0\n"
