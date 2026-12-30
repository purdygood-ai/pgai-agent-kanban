"""Tests of scripts/deep-verify-status.sh: what it does with a schedule value nobody knows."""

from __future__ import annotations

import pytest

from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import run_bash


@pytest.mark.rule("TEST-25")
@pytest.mark.parametrize(("schedule", "refused"), [("off", False), ("weeky", True)], ids=["known", "unrecognized"])
def test_the_status_refuses_only_a_schedule_value_it_does_not_recognize(tmp_path, two_project_root, schedule, refused):
    with (two_project_root / "projects/project-a/project.cfg").open("a", encoding="utf-8") as cfg:
        cfg.write(f"\n[release]\ndeep_verify = {schedule}\n")
    env = build_scrubbed_env(
        home_dir=tmp_path,
        extra_env={
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(two_project_root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp"),
        },
    )

    done = run_bash(tmp_path, "bash scripts/deep-verify-status.sh --project project-a", base_env=env)

    assert (done.returncode != 0, done.stdout == "", schedule in done.stderr) == (refused, refused, refused), (
        done.stderr
    )
