"""Tests of scripts/lib/green_ledger.sh: which recorded run a later run may reuse."""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import run_bash

# One certification run at a time, as a gated runner makes it: its lint
# findings, then the ledger. "run" records an exit; "reuse" asks for one.
PRELUDE = """set -euo pipefail
source scripts/lib/green_ledger.sh
SUITE=unit SELECTION="not quarantine and not slow"
GATED_RUNNER_FINDINGS=('{"lint": "a", "summary": "job.sh is long"}')
run() { green_ledger_prepare "$SUITE" "$REPO" "$SELECTION"; green_ledger_record_exit "$1"; }
reuse() {
  green_ledger_prepare "$SUITE" "$REPO" "$SELECTION"
  if green_ledger_try_reuse; then echo "decision=reuse"; else echo "decision=run-the-suite"; fi
  green_ledger_record_exit 0
}
"""


@pytest.fixture
def decide(tmp_path: Path, throwaway_repo):
    """Run bash lines after PRELUDE; answers the decision and the records the ledger holds after it."""
    temp_root = tmp_path / "temp"
    temp_root.mkdir()
    env = build_scrubbed_env(
        home_dir=tmp_path,
        extra_env={"PGAI_AGENT_KANBAN_TEMP_DIR": str(temp_root), "REPO": str(throwaway_repo.tree)},
    )

    def run(script: str) -> tuple[str, int]:
        done = run_bash(tmp_path, PRELUDE + script, base_env=env)
        assert done.returncode == 0, done.stderr
        [decision] = [line for line in done.stdout.splitlines() if line.startswith("decision=")]
        [ledger] = temp_root.rglob("ledger.jsonl")
        return decision.removeprefix("decision="), len(ledger.read_text(encoding="utf-8").splitlines())

    return run


@pytest.mark.rule("TEST-07")
def test_a_green_run_of_the_same_suite_is_reused_and_not_recorded_again(decide):
    assert decide("run 0\nreuse\n") == ("reuse", 1)


@pytest.mark.rule("TEST-07")
@pytest.mark.parametrize(
    "script",
    [
        pytest.param('run 0\ngit -C "$REPO" commit -q --allow-empty -m next\nreuse\n', id="another-commit"),
        pytest.param('run 0\necho edit >> "$REPO/base.txt"\nreuse\n', id="tree-changed-now"),
        pytest.param('run 0\necho new > "$REPO/new.txt"\nreuse\n', id="untracked-file-now"),
        pytest.param('run 0\necho broken > "$REPO/.git/index"\nreuse\n', id="tree-state-unknown-now"),
        pytest.param(
            'echo new > "$REPO/new.txt"\nrun 0\nrm "$REPO/new.txt"\nreuse\n',
            id="tree-changed-when-recorded",
        ),
        pytest.param('run 0\nSELECTION="not quarantine"\nreuse\n', id="another-marker-selection"),
        pytest.param("run 0\nSUITE=integration\nreuse\n", id="another-suite"),
        pytest.param("run 0\nGATED_RUNNER_FINDINGS=()\nreuse\n", id="other-lint-findings"),
        pytest.param("run 0\nrun 1\nreuse\n", id="last-run-red"),
        pytest.param('run 0\necho "not a record" >> "$GREEN_LEDGER_FILE"\nreuse\n', id="ledger-unreadable"),
    ],
)
def test_any_mismatch_runs_the_suite(decide, script):
    assert decide(script)[0] == "run-the-suite"
