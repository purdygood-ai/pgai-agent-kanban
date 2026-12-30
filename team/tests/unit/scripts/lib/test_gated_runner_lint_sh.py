"""Tests of scripts/lib/gated_runner_lint.sh: its functions, called as a gated runner calls them."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import BashResult, run_bash

PRELUDE = """set -euo pipefail
source scripts/lib/temp.sh
source scripts/lib/error_contract.sh
source scripts/lib/sentinel_leak_check.sh
source scripts/lib/gated_runner_lint.sh
"""
# What a runner does last: write the findings file, then reach its own exit status.
FINISH = 'gated_runner_write_findings_file "$FINDINGS" run-unit-tests.sh\nexit 7\n'


@pytest.fixture
def runner(tmp_path: Path):
    """Run bash lines as a gated runner with its own temp root; FINDINGS names its findings file."""
    temp_root = tmp_path / "temp"
    temp_root.mkdir()

    def run(script: str, **extra_env: str) -> BashResult:
        extra = {
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(temp_root),
            "FINDINGS": str(temp_root / "lint/findings-unit.json"),
            **extra_env,
        }
        return run_bash(tmp_path, PRELUDE + script, base_env=build_scrubbed_env(home_dir=tmp_path, extra_env=extra))

    run.temp_root = temp_root
    return run


def _findings(run) -> list[dict]:
    return json.loads((run.temp_root / "lint/findings-unit.json").read_text(encoding="utf-8"))["findings"]


@pytest.mark.rule("LINT-01")
@pytest.mark.parametrize(
    "lint",
    [
        pytest.param("bash -c 'echo job.sh has a finding; exit 1'", id="reports-a-finding"),
        pytest.param("python3 -c 'print(\"x\" * 3_000_000); raise SystemExit(1)'", id="very-long-report"),
        pytest.param("bash -c 'printf \"job.sh: \\351\\n\"; exit 1'", id="report-not-utf-8"),
    ],
)
def test_a_failing_lint_is_recorded_and_leaves_the_exit_status_alone(runner, lint):
    # Strict UTF-8 input is what Python uses under an ordinary UTF-8 locale; not every host has one installed.
    script = f"gated_runner_run_quality_lint style -- {lint} >/dev/null 2>&1\n{FINISH}"
    done = runner(script, PYTHONIOENCODING="utf-8:strict")
    assert done.returncode == 7
    assert [(f["lint"], f["severity"]) for f in _findings(runner)] == [("style", "quality")]


@pytest.mark.rule("LINT-01")
def test_a_run_with_no_finding_still_writes_an_empty_findings_file(runner):
    assert runner(f"gated_runner_run_quality_lint style -- true\n{FINISH}").returncode == 7
    assert _findings(runner) == []


@pytest.mark.rule("LINT-01")
def test_the_findings_file_is_there_and_empty_from_the_start_of_the_run(runner):
    # The run ends before its last step, as a killed one does.
    done = runner('gated_runner_claim_findings_file "$FINDINGS" run-unit-tests.sh >/dev/null\nexit 7\n')
    assert done.returncode == 7
    assert _findings(runner) == []


@pytest.mark.rule("LINT-01")
def test_a_check_that_fails_without_naming_an_instance_is_still_recorded(runner):
    done = runner(f"gated_runner_run_instance_check litter LITTER_FOUND unused_formatter -- false\n{FINISH}")
    assert done.returncode == 7
    assert [(f["lint"], f["severity"]) for f in _findings(runner)] == [("litter", "quality")]


@pytest.mark.rule("LINT-01")
def test_each_finding_a_lint_wrote_itself_reaches_the_run_findings_file(runner):
    own = [{"lint": "style", "severity": "quality", "file": name} for name in ("a.sh", "b.sh")]
    per_lint = runner.temp_root / "style_unit.json"
    per_lint.write_text(json.dumps(own, indent=2), encoding="utf-8")
    assert runner(f'gated_runner_merge_findings_file "{per_lint}"\n{FINISH}').returncode == 7
    assert _findings(runner) == own


@pytest.mark.rule("LINT-01")
@pytest.mark.parametrize(
    ("anti_pattern", "skip_gate", "failed"),
    [
        pytest.param(("[]", 0), ("[]", 0), [], id="both-clean"),
        pytest.param(("[{}]", 0), ("[{}]", 0), ["test_anti_patterns", "skip_cites_real_bug"], id="both-report"),
        pytest.param(("[]", 3), ("[]", 0), ["test_anti_patterns"], id="lint-could-not-check"),
    ],
)
def test_a_files_run_is_told_which_of_its_own_lints_failed(runner, tmp_path, anti_pattern, skip_gate, failed):
    # Both stand-ins are called as: <lint> --findings-file <path> --files <file>...
    ap_lint, gate = tmp_path / "ap_lint.py", tmp_path / "skip_gate.sh"
    ap_lint.write_text(
        f"import sys\nopen(sys.argv[2], 'w').write({anti_pattern[0]!r})\nsys.exit({anti_pattern[1]})\n",
        encoding="utf-8",
    )
    gate.write_text(f"echo '{skip_gate[0]}' > \"$2\"\nexit {skip_gate[1]}\n", encoding="utf-8")
    done = runner(
        f'gated_runner_targeted_file_lints "{ap_lint}" "{gate}" tests/unit/test_a.py >/dev/null\n'
        'printf "%s\\n" "${GATED_RUNNER_TARGETED_LINT_FAILURES[@]}"\n'
    )
    assert done.returncode == 0
    assert done.stdout.split() == failed


UNIT_EVIDENCE = (
    "lint/findings-unit.json",
    "lint/findings-unit.json.runid",
    "lint/inline_python_unit.json",
    "lint/durations-unit.json",
    "lint/durations-files-unit.json",
    "coverage/unit.json",
    "coverage/unit-data/.coverage.host.1",
)


@pytest.mark.rule("TEST-04")
@pytest.mark.parametrize("suite", ["unit", "integration"])
def test_a_run_removes_its_own_suites_old_evidence_and_no_other(runner, suite):
    evidence = {name: [n.replace("unit", name) for n in UNIT_EVIDENCE] for name in ("unit", "integration")}
    for name in (*evidence["unit"], *evidence["integration"]):
        path = runner.temp_root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("old", encoding="utf-8")
    assert runner(f'gated_runner_clear_run_evidence "$PGAI_AGENT_KANBAN_TEMP_DIR" {suite}\n').returncode == 0
    left = {p.relative_to(runner.temp_root).as_posix() for p in runner.temp_root.rglob("*") if p.is_file()}
    other = "integration" if suite == "unit" else "unit"
    assert left == set(evidence[other])


@pytest.mark.rule("TEST-04")
def test_a_finding_an_earlier_run_left_is_not_in_this_runs_findings(runner):
    old = runner.temp_root / "lint/style_unit.json"
    old.parent.mkdir()
    old.write_text('[{"lint": "style", "severity": "quality"}]', encoding="utf-8")
    clear = 'gated_runner_clear_run_evidence "$PGAI_AGENT_KANBAN_TEMP_DIR" unit\n'
    assert runner(f'{clear}gated_runner_merge_findings_file "{old}"\n{FINISH}').returncode == 7
    assert _findings(runner) == []


@pytest.mark.rule("TEST-10")
def test_the_integration_basetemp_is_removed_even_with_read_only_leftovers(runner):
    done = runner(
        'base="$(gated_runner_pytest_basetemp integration)"\nmkdir "$base/case"\ntouch "$base/case/file"\n'
        'chmod 500 "$base/case"\necho "$base"\ngated_runner_pytest_basetemp_cleanup "$base"\nexit 7\n'
    )
    base = Path(done.stdout.strip())
    assert done.returncode == 7
    assert base.is_relative_to(runner.temp_root)
    assert not base.exists()


@pytest.mark.rule("TEST-10")
def test_only_the_tmux_server_of_a_dead_test_run_is_ended(runner, private_tmux, process_holder, tmp_path):
    private_tmux.new_session("live")
    socket_dir = Path(private_tmux.env["TMUX_TMPDIR"]) / f"tmux-{os.getuid()}"
    leftover, operators = f"pgai-test-{process_holder.dead_pid()}-ab12", "board"
    for name in (leftover, operators):
        started = private_tmux.run("-L", name, "new-session", "-d", "exec cat")
        assert started.returncode == 0, started.stderr

    done = runner("gated_runner_tmux_socket_sweep\nexit 7\n", PGAI_TEST_TMUX_ROOT=str(tmp_path), **private_tmux.env)
    assert done.returncode == 7
    assert {path.name for path in socket_dir.iterdir()} == {private_tmux.socket_name, operators}
    for name in (private_tmux.socket_name, operators):
        assert private_tmux.run("-L", name, "list-sessions").returncode == 0


@pytest.mark.rule("TEST-10")
def test_each_change_to_the_live_halt_files_is_a_finding_and_not_a_failure(runner, two_project_root):
    halt, defer = two_project_root / "projects/project-a/HALT", two_project_root / "DEFER-LOW-BUGS"
    halt_after = two_project_root / "HALT-AFTER"
    halt_after.write_text("rc\n", encoding="utf-8")
    done = runner(
        f'root="{two_project_root}"\npgai_sentinel_snapshot "$root" > "$PGAI_AGENT_KANBAN_TEMP_DIR/before"\n'
        f'touch "{halt}" "{defer}"\nrm "{halt_after}"\n'
        "gated_runner_run_instance_check sentinel_leak PGAI_SENTINEL_LEAKS_FOUND gated_runner_sentinel_finding -- "
        f'pgai_sentinel_leak_check "$root" "$PGAI_AGENT_KANBAN_TEMP_DIR/before"\n{FINISH}'
    )
    assert done.returncode == 7
    assert {(f["kind"], f["path"]) for f in _findings(runner)} == {
        ("sentinel-added", str(halt)),
        ("sentinel-added", str(defer)),
        ("sentinel-removed", str(halt_after)),
    }
