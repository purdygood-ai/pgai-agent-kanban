"""Tests of scripts/lib/lint_bug_filer.sh: the function a gated runner calls to file lint findings."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import run_bash

KEY_HEADING = "## Hygiene Lint Class\n"


@pytest.fixture
def file_findings(tmp_path: Path, two_project_root: Path, throwaway_repo):
    """File one finding per named class for project-b; return the printed results, one dict per class."""
    throwaway_repo.commit("app.py", "".join(f"value_{n} = {n}\n" for n in range(1, 6)))
    extra_env = {
        "PGAI_AGENT_KANBAN_ROOT_PATH": str(two_project_root),
        "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp"),
        "PGAI_DEV_TREE_PATH": str(throwaway_repo.tree),
    }
    env = build_scrubbed_env(home_dir=tmp_path, extra_env=extra_env)

    def run(*classes: str) -> list[dict[str, str]]:
        findings = [
            {"lint": "hygiene", "class": cls, "file": "app.py", "line": n, "token": f"value_{n}", "cause": f"cause {n}"}
            for n, cls in enumerate(classes, start=1)
        ]
        findings_file = tmp_path / "findings.json"
        findings_file.write_text(json.dumps({"findings": findings}), encoding="utf-8")
        script = (
            f'set -euo pipefail; source scripts/lib/lint_bug_filer.sh; lint_bug_filer_file project-b "{findings_file}"'
        )
        done = run_bash(tmp_path, script, base_env=env)
        assert done.returncode == 0, done.stderr
        blocks = done.stdout.strip().split("\n\n")
        return [dict(line.split("=", 1) for line in block.splitlines()) for block in blocks]

    return run


def _keys(root: Path) -> dict[str, str]:
    """The class key of every bug filed in any project, by its path below the root."""
    bugs = root.glob("projects/*/bugs/BUG-*.md")
    return {
        str(bug.relative_to(root)): bug.read_text(encoding="utf-8").split(KEY_HEADING, 1)[1].split("\n", 1)[0]
        for bug in bugs
    }


@pytest.mark.rule("INTAKE-06")
def test_each_class_is_filed_once_in_the_named_project_under_its_own_key(two_project_root, file_findings):
    results = file_findings("provenance", "comment-drift", "provenance")

    assert {r["class"]: (r["outcome"], r["count"]) for r in results} == {
        "provenance": ("filed", "2"),
        "comment-drift": ("filed", "1"),
    }
    paths = {str(Path(r["bug_path"]).relative_to(two_project_root)): r["class"] for r in results}
    assert _keys(two_project_root) == paths
    assert len(paths) == 2
    assert all(path.startswith("projects/project-b/bugs/") for path in paths)
