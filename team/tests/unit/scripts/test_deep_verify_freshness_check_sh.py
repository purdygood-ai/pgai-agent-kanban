"""Tests of scripts/deep-verify-freshness-check.sh: the exit status and the channel of its answer."""

from __future__ import annotations

import pytest

from pgai_agent_kanban.deep_verify.ledger import DeepVerifyRecord, append_record
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import run_bash


# The fixed clock stands at 2026-01-15T12:00:00Z.
@pytest.mark.rule("TEST-25")
@pytest.mark.parametrize(
    ("timestamp", "fresh"),
    [
        pytest.param("2026-01-09T12:00:00+00:00", True, id="six-days-old"),
        pytest.param("2026-01-07T12:00:00+00:00", False, id="eight-days-old"),
    ],
)
def test_the_check_accepts_a_recent_pass_of_the_version_and_refuses_an_old_one(
    tmp_path, two_project_root, fixed_clock, timestamp, fresh
):
    ledger = two_project_root / "projects/project-a/deep-verify-ledger.md"
    append_record(str(ledger), DeepVerifyRecord(timestamp, "project-a", "v1.2.3", "0123abc", "passed"))
    env = build_scrubbed_env(
        home_dir=tmp_path,
        extra_env={
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(two_project_root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp"),
            "PGAI_DEEP_VERIFY_FRESHNESS_NOW": fixed_clock.iso,
        },
    )

    done = run_bash(
        tmp_path, "bash scripts/deep-verify-freshness-check.sh --project project-a --version v1.2.3", base_env=env
    )

    if fresh:
        assert done.returncode == 0, done.stderr
        assert "v1.2.3" in done.stdout
    else:
        assert (done.returncode, done.stdout) == (1, "")
        assert "freshness_gate.stale_record" in done.stderr
