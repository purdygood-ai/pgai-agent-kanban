"""Tests of ``scripts/dashboard/lib/version.sh``: the framework version the dashboard shows."""

from __future__ import annotations

import pathlib

import pytest

from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.fixtures.throwaway_repo import ThrowawayRepo
from tests.unit.shell_harness import run_bash


@pytest.mark.rule("GIT-06")
@pytest.mark.parametrize(
    ("remote_line", "expected"),
    [
        pytest.param("git_remote_name = upstream\n", "v1.1.0", id="configured-remote"),
        pytest.param("", "v1.0.0", id="origin-by-default"),
    ],
)
def test_the_released_version_is_read_from_the_configured_remote(
    tmp_path: pathlib.Path, throwaway_repo: ThrowawayRepo, remote_line: str, expected: str
):
    # The newer release has reached the remote "upstream" only.
    throwaway_repo.git("tag", "ai_v1.0.0")
    throwaway_repo.commit("change.txt", "text\n")
    throwaway_repo.git("tag", "ai_v1.1.0")
    throwaway_repo.git("remote", "add", "upstream", str(throwaway_repo.remote))
    throwaway_repo.git("update-ref", "refs/remotes/upstream/ai_main", "HEAD")
    root = tmp_path / "kanban"
    project = root / "projects" / "pgai-agent-kanban"
    project.mkdir(parents=True)
    (project / "project.cfg").write_text(f"[project]\nbranch_prefix = ai_\n{remote_line}", encoding="utf-8")

    done = run_bash(
        tmp_path,
        "source scripts/lib/project_paths.sh && source scripts/dashboard/lib/version.sh"
        f" && get_kanban_version '{root}' '{throwaway_repo.tree}'",
        base_env=build_scrubbed_env(home_dir=tmp_path, extra_env={"PGAI_AGENT_KANBAN_ROOT_PATH": str(root)}),
    )

    assert done.stdout.strip() == expected, done.stderr
