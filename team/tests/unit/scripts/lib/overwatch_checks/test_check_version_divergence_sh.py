"""Tests of team/scripts/lib/overwatch-checks/check-version-divergence.sh: it only reports a divergence."""

from __future__ import annotations

import pathlib

import pytest

from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.fixtures.two_project import add_registered_project
from tests.unit.shell_harness import run_bash

_PROJECT = "demo"
_TASK = "CODER-20260101-001-example"


@pytest.fixture
def project(two_project_root, throwaway_repo) -> pathlib.Path:
    """A project with a task and an open bug, on an install one release behind the dev tree."""
    throwaway_repo.git("tag", "v1.1.0")
    (two_project_root / "VERSION").write_text("v1.0.0\n", encoding="utf-8")
    folder = add_registered_project(two_project_root, _PROJECT)
    cfg = (folder / "project.cfg").read_text(encoding="utf-8")
    (folder / "project.cfg").write_text(
        cfg.replace("dev_tree_path = /dev/null", f"dev_tree_path = {throwaway_repo.tree}"), encoding="utf-8"
    )
    (folder / "bugs").mkdir()
    (folder / "bugs/BUG-0001-example.md").write_text("# BUG-0001: example\n\n## Status\nopen\n", encoding="utf-8")
    (folder / "tasks" / _TASK).mkdir()
    (folder / "tasks" / _TASK / "status.md").write_text("# Status\n\n## State\nBACKLOG\n", encoding="utf-8")
    with (folder / "tasks/queues/coder_backlog.md").open("a", encoding="utf-8") as queue:
        queue.write(f"- [ ] {_TASK}\n")
    return folder


def _files(root: pathlib.Path) -> dict[str, bytes]:
    """Every file under *root* but the check's own action log, by relative path."""
    log = f"projects/{_PROJECT}/overwatch/actions.log"
    found = {str(path.relative_to(root)): path.read_bytes() for path in root.rglob("*") if path.is_file()}
    return {name: content for name, content in found.items() if name != log}


@pytest.mark.rule("OVW-16")
def test_a_divergence_is_reported_with_both_versions_and_nothing_else_is_changed(tmp_path, project, throwaway_repo):
    root = project.parents[1]
    env = build_scrubbed_env(
        home_dir=tmp_path,
        extra_env={
            "KANBAN_ROOT": str(root),
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(root),
            "OVERWATCH_PROJECT": _PROJECT,
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp"),
        },
    )
    before = _files(root)
    head = throwaway_repo.git("rev-parse", "HEAD")

    result = run_bash(tmp_path, "bash scripts/lib/overwatch-checks/check-version-divergence.sh", base_env=env)

    assert result.returncode == 0, result.stderr
    (row,) = (project / "overwatch/actions.log").read_text(encoding="utf-8").splitlines()
    _, check, target, action, _, reason = row.split("\t")
    assert (check, target, action) == ("check-version-divergence", _PROJECT, "report:version-divergence")
    assert "v1.0.0" in reason and "v1.1.0" in reason
    assert _files(root) == before
    assert (throwaway_repo.git("rev-parse", "HEAD"), throwaway_repo.git("status", "--porcelain")) == (head, "")
