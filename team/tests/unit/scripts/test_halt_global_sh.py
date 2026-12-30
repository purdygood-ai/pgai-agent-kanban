"""Tests of ``scripts/halt-global.sh``: the HALT at the kanban root."""

from __future__ import annotations

import pytest

from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import run_bash


@pytest.mark.rule("HALT-02")
@pytest.mark.parametrize("project_halts", [[], ["project-a"]], ids=["no project HALT", "a project HALT too"])
def test_the_global_halt_goes_to_the_root_and_leaves_each_project_halt_as_it_was(
    tmp_path, two_project_root, project_halts
):
    for name in project_halts:
        (two_project_root / "projects" / name / "HALT").write_text("# set for one project\n", encoding="utf-8")
    env = build_scrubbed_env(
        home_dir=tmp_path,
        extra_env={
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(two_project_root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp"),
        },
    )

    result = run_bash(tmp_path, "bash scripts/halt-global.sh", base_env=env)

    assert result.returncode == 0, result.stderr
    assert (two_project_root / "HALT").is_file()
    halts = {path.parent.name: path.read_text(encoding="utf-8") for path in two_project_root.glob("projects/*/HALT")}
    assert halts == dict.fromkeys(project_halts, "# set for one project\n")
