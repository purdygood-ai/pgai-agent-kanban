"""
test_gated_runner_lint.py
==========================
Behavioral tests for team/scripts/lib/gated_runner_lint.sh — the shared
warn-file-continue wrapper that implements the CONVERT class of
docs/blocking-site-census.md: a quality-class finding must warn
(dual-channel: printed in full to the console, then filed into the
GATED_RUNNER_FINDINGS accumulator / findings-file), and MUST NOT abort the
calling gated runner regardless of the wrapped command's own exit code.

WHY THIS FILE EXISTS
---------------------
team/tests/unit/test_check_breakage_class.py's own module docstring already
references "test_gated_runner_lint.py" as the sibling suite covering the
non-fatal half of the breakage/quality split -- that file never existed
before the CONVERT-class conversion this file belongs to. Converting every
CONVERT-class census site to warn+file+continue closes that gap: this file
is both the regression test for the wrapper's pre-existing behavior AND the
fixture proof required by the v2.3.6 requirements ("Fixture: a previously-fatal
CONVERT-class site now warns, files, and continues (one representative per
converted family)").

FAMILIES COVERED
-----------------
Every CONVERT row in docs/blocking-site-census.md funnels through one of a
small number of underlying mechanisms ("families").  Rather than one
fixture per row (23 rows), this suite proves one representative per
mechanism, per the census Notes ("if a family is large the fixture uses one
representative per family"):

  1. Coarse pass/fail lint wrapper (rows 31-43, 45) -- a lint script/command
     that returns a bare exit code.  Representative: a synthetic failing
     command run through gated_runner_run_quality_lint.
     -> test_failing_command_is_recorded_and_wrapper_continues,
        test_passing_command_produces_no_finding

  2. Dashboard network-git gate (row 39) -- previously a standalone script
     with NO call site in either gated runner (verified by grep across the
     tree before this task; see docs/blocking-site-census.md row 39 and
     this task's status.md).  This task wires it into both runners' quality
     lint fleets. The lint now exits 0 on a finding and writes it per
     instance with --findings-file, which the runners merge with
     gated_runner_merge_findings_file (the wrapper still catches a crash);
     this suite proves that wiring shape against a synthetic violation.
     -> test_dashboard_network_gate_violation_warns_files_and_continues

  3. Post-suite cleanliness assertions (rows 52-53) -- previously a hard
     `exit 1` in run-unit-tests.sh / run-integration-tests.sh when residue
     or a leaked listener was detected after a passing pytest run.  This
     task converts both call sites to the same wrapper.  The real
     pgai_tmp_cleanliness_check / pgai_listener_cleanliness_check functions
     scan actual bare /tmp and real /proc listener state, which a unit test
     must not perturb (roles/TESTER.md "Test Authoring Guidelines" -- no bare-/tmp
     writes from tests); this suite instead exercises a synthetic stand-in
     function with the identical zero/non-zero contract, invoked through
     gated_runner_run_quality_lint exactly as run-unit-tests.sh and
     run-integration-tests.sh now do it.
     -> test_post_suite_cleanliness_style_check_warns_files_and_continues

  4. Per-instance lints that exit 0 on findings (hygiene, dual-channel pair,
     gate-census compliance, block-record sites) -- each writes its own
     findings with --findings-file, which the runner merges, and runs
     through the wrapper too, so a crash or a usage exit is one coarse
     finding naming the lint and its exit code instead of the end of the
     run. Representative: a stand-in script per lint name, run in the
     runners' own remove / wrap / merge sequence.
     -> test_crashing_per_instance_lint_is_one_finding_and_the_caller_continues,
        test_crashing_per_instance_lint_still_merges_the_file_it_wrote,
        test_clean_per_instance_lint_merges_only_its_own_findings

Also covered: a non-empty finding detail
(_gated_runner_build_finding previously always produced an empty "detail"
field because its heredoc-fed `python3 -` invocation consumed stdin for the
script source, leaving nothing for the script's own sys.stdin.read() to
read the piped detail text) and the findings-file schema.
"""

from __future__ import annotations

import json
import pathlib

import pytest

from tests.unit.shell_harness import run_bash

_LIB = "scripts/lib/gated_runner_lint.sh"
_ERROR_CONTRACT_LIB = "scripts/lib/error_contract.sh"


def _source(snippet: str) -> str:
    """Return a bash snippet that sources gated_runner_lint.sh then runs *snippet*."""
    return f"set -uo pipefail\nsource {_LIB}\n{snippet}"


def _source_with_error_contract(snippet: str) -> str:
    """Same as _source, but also sources error_contract.sh first -- required
    by gated_runner_assert_findings_claim, which calls pgai_emit_error_contract
    (both real gated runners source error_contract.sh before gated_runner_lint.sh
    for exactly this reason)."""
    return f"set -uo pipefail\nsource {_ERROR_CONTRACT_LIB}\nsource {_LIB}\n{snippet}"


# ---------------------------------------------------------------------------
# Family 1: coarse pass/fail lint wrapper (rows 31-43, 45)
# ---------------------------------------------------------------------------


def test_failing_command_is_recorded_and_wrapper_continues(tmp_path: pathlib.Path) -> None:
    """A failing quality-class command does not abort the caller.

    Proves the CONVERT contract end to end: the command's own output is
    printed (user-facing channel), a non-blocking notice is printed to
    stderr (log channel), a finding is appended to GATED_RUNNER_FINDINGS
    with a non-empty detail, and the wrapper itself returns 0 so a caller
    under `set -e` keeps running -- this is the exact previously-fatal ->
    warn+file+continue transition the v2.3.6 requirements ask for.
    """
    script = _source("""
synthetic_failing_lint() {
  echo "synthetic_failing_lint: 1 violation(s) found" >&2
  return 1
}
gated_runner_run_quality_lint "synthetic_failing_lint" -- synthetic_failing_lint
echo "WRAPPER_RETURNED=$?"
echo "FINDINGS_COUNT=${#GATED_RUNNER_FINDINGS[@]}"
echo "FINDING_JSON=${GATED_RUNNER_FINDINGS[0]}"
""")
    result = run_bash(tmp_path, script)
    assert result.returncode == 0, (
        f"expected the wrapper script to exit 0 (continue past the failing "
        f"lint); got {result.returncode}. stderr={result.stderr!r}"
    )
    assert "synthetic_failing_lint: 1 violation(s) found" in result.stdout, (
        "the failing command's own output must be printed in full " "(user-facing channel)"
    )
    assert "WRAPPER_RETURNED=0" in result.stdout, (
        "gated_runner_run_quality_lint must always return 0, regardless of " "the wrapped command's exit code"
    )
    assert "FINDINGS_COUNT=1" in result.stdout, (
        "a failing command must append exactly one finding to " "GATED_RUNNER_FINDINGS"
    )
    finding_line = next(line for line in result.stdout.splitlines() if line.startswith("FINDING_JSON="))
    finding = json.loads(finding_line.removeprefix("FINDING_JSON="))
    assert finding["lint"] == "synthetic_failing_lint"
    assert finding["severity"] == "quality"
    assert finding["exit_code"] == 1
    assert finding["detail"].strip() == "synthetic_failing_lint: 1 violation(s) found", (
        "regression guard: _gated_runner_build_finding must capture the "
        "command's real output as 'detail', not an empty string"
    )


def test_passing_command_produces_no_finding(tmp_path: pathlib.Path) -> None:
    """A clean quality-class command records nothing and prints OK."""
    script = _source("""
gated_runner_run_quality_lint "synthetic_clean_lint" -- true
echo "WRAPPER_RETURNED=$?"
echo "FINDINGS_COUNT=${#GATED_RUNNER_FINDINGS[@]}"
""")
    result = run_bash(tmp_path, script)
    assert result.returncode == 0
    assert "[gated-runner] synthetic_clean_lint: OK" in result.stdout
    assert "WRAPPER_RETURNED=0" in result.stdout
    assert "FINDINGS_COUNT=0" in result.stdout


# ---------------------------------------------------------------------------
# Family 2: dashboard network-git gate (row 39) -- newly wired into the
# quality lint fleet by this task.
# ---------------------------------------------------------------------------


def test_dashboard_network_gate_violation_warns_files_and_continues(
    tmp_path: pathlib.Path,
) -> None:
    """The dashboard network-git gate, run through the wrapper, does not block.

    Before this task, lint_dashboard_network_git_gate.py had no call site in
    either gated runner (confirmed by grepping run-unit-tests.sh,
    run-integration-tests.sh, run-gated-tests.sh, and ship-rc.sh) -- a
    regression here would never have surfaced anywhere in the loop. This
    test invokes it exactly as run-unit-tests.sh / run-integration-tests.sh
    now do, against a synthetic dashboard/ directory carrying one violation,
    and proves the finding is recorded rather than the process aborting.
    """
    team_dir = tmp_path / "team"
    dashboard_dir = team_dir / "scripts" / "dashboard"
    dashboard_dir.mkdir(parents=True)
    (dashboard_dir / "git-status.sh").write_text(
        "#!/usr/bin/env bash\n" 'git -C "$dev_tree" fetch origin --tags\n',
        encoding="utf-8",
    )

    findings_file = tmp_path / "dashboard_network_git_gate.json"
    script = _source(f"""
gated_runner_run_quality_lint "dashboard_network_git_gate" -- \\
  python3 scripts/lint_dashboard_network_git_gate.py --team-dir {team_dir} \\
  --findings-file {findings_file}
echo "WRAPPER_RETURNED=$?"
gated_runner_merge_findings_file {findings_file}
echo "FINDINGS_COUNT=${{#GATED_RUNNER_FINDINGS[@]}}"
printf '%s\\n' "${{GATED_RUNNER_FINDINGS[@]}}"
""")
    result = run_bash(tmp_path, script)
    assert result.returncode == 0, (
        "a real network-git violation must not abort the runner once wired "
        f"through the wrapper; got exit {result.returncode}"
    )
    assert "WRAPPER_RETURNED=0" in result.stdout
    assert "FINDINGS_COUNT=1" in result.stdout, result.stdout
    assert '"lint": "dashboard_network_git_gate"' in result.stdout, (
        "the merged finding must be the lint's own per-instance record, not a "
        f"coarse exit-code entry:\n{result.stdout}"
    )
    assert '"exit_code"' not in result.stdout, result.stdout
    assert "git-status.sh" in result.stdout, (
        "the violation's file name must appear in the printed (user-facing) " "output"
    )


# ---------------------------------------------------------------------------
# Family 4: per-instance lints that exit 0 on findings
# ---------------------------------------------------------------------------

# The finding names both runners give the per-instance lints they merge.
_PER_INSTANCE_LINTS = ("hygiene", "dual_channel_pair", "gate_census_compliance", "block_record_sites")


def _write_per_instance_lint_stub(path: pathlib.Path, *, exit_code: int, writes: bool) -> None:
    """A stand-in for a per-instance lint: optionally writes one finding to
    its --findings-file, prints a diagnostic on stderr, and exits *exit_code*."""
    path.write_text(
        "import json\n"
        "import sys\n"
        "out = sys.argv[sys.argv.index('--findings-file') + 1]\n"
        f"if {writes!r}:\n"
        "    with open(out, 'w', encoding='utf-8') as handle:\n"
        "        json.dump([{'lint': 'stub', 'severity': 'quality', 'summary': 'one instance', 'file': 'a.py'}], handle)\n"
        f"print('stub lint stopped with exit {exit_code}', file=sys.stderr)\n"
        f"sys.exit({exit_code})\n",
        encoding="utf-8",
    )


def _run_per_instance_lint(tmp_path: pathlib.Path, lint_name: str, stub: pathlib.Path) -> tuple[str, list[dict]]:
    """Run *stub* the way both runners run a per-instance lint -- under
    `set -e`, with an earlier run's findings file left at the path -- and
    return the snippet's stdout and the accumulated findings."""
    findings_file = tmp_path / "lint" / f"{lint_name}_unit.json"
    findings_file.parent.mkdir(parents=True, exist_ok=True)
    findings_file.write_text(
        '[{"lint": "left_by_an_earlier_run", "severity": "quality", "summary": "stale"}]', encoding="utf-8"
    )
    script = _source(f"""
set -e
rm -f "{findings_file}"
gated_runner_run_quality_lint "{lint_name}" -- \\
  python3 {stub} --findings-file "{findings_file}"
gated_runner_merge_findings_file "{findings_file}"
echo "RUNNER_STILL_RUNNING=yes"
""" + _PRINT_FINDINGS)
    result = run_bash(tmp_path, script)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "RUNNER_STILL_RUNNING=yes" in result.stdout, result.stdout + result.stderr
    findings = _findings_from(result.stdout)
    assert "left_by_an_earlier_run" not in [f["lint"] for f in findings], findings
    return result.stdout, findings


@pytest.mark.parametrize("exit_code", [1, 2])
@pytest.mark.parametrize("lint_name", _PER_INSTANCE_LINTS)
def test_crashing_per_instance_lint_is_one_finding_and_the_caller_continues(
    lint_name: str, exit_code: int, tmp_path: pathlib.Path
) -> None:
    """A per-instance lint that exits non-zero without writing its findings
    file (a traceback, an unreadable input, a usage exit) leaves exactly one
    quality finding naming the lint and its exit code, and the caller runs
    on -- never an earlier run's findings file, never the end of the run."""
    stub = tmp_path / "stub_lint.py"
    _write_per_instance_lint_stub(stub, exit_code=exit_code, writes=False)
    stdout, findings = _run_per_instance_lint(tmp_path, lint_name, stub)
    assert len(findings) == 1, findings
    (finding,) = findings
    assert (finding["lint"], finding["severity"], finding["exit_code"]) == (lint_name, "quality", exit_code)
    assert f"stub lint stopped with exit {exit_code}" in finding["detail"], finding
    assert f"stub lint stopped with exit {exit_code}" in stdout, "the lint's own output still prints in full"


@pytest.mark.parametrize("exit_code", [1, 2])
def test_crashing_per_instance_lint_still_merges_the_file_it_wrote(exit_code: int, tmp_path: pathlib.Path) -> None:
    """A lint that wrote its findings file before exiting non-zero yields the
    coarse exit-code finding and, after it, every per-instance finding it wrote."""
    stub = tmp_path / "stub_lint.py"
    _write_per_instance_lint_stub(stub, exit_code=exit_code, writes=True)
    _, findings = _run_per_instance_lint(tmp_path, "hygiene", stub)
    assert [(f["lint"], f.get("exit_code")) for f in findings] == [("hygiene", exit_code), ("stub", None)], findings
    assert findings[1]["file"] == "a.py"


def test_clean_per_instance_lint_merges_only_its_own_findings(tmp_path: pathlib.Path) -> None:
    """A clean exit adds no coarse finding: the merged per-instance findings
    are exactly what the lint wrote."""
    stub = tmp_path / "stub_lint.py"
    _write_per_instance_lint_stub(stub, exit_code=0, writes=True)
    stdout, findings = _run_per_instance_lint(tmp_path, "dual_channel_pair", stub)
    assert findings == [{"lint": "stub", "severity": "quality", "summary": "one instance", "file": "a.py"}], findings
    assert "[gated-runner] dual_channel_pair: OK" in stdout


# ---------------------------------------------------------------------------
# Family 3: post-suite cleanliness assertions (rows 52-53)
# ---------------------------------------------------------------------------


def test_post_suite_cleanliness_style_check_warns_files_and_continues(
    tmp_path: pathlib.Path,
) -> None:
    """A post-suite cleanliness-style check no longer aborts the runner.

    Before this task, run-unit-tests.sh and run-integration-tests.sh each
    called pgai_tmp_cleanliness_check / pgai_listener_cleanliness_check
    directly and `exit 1`ed on a non-zero return. This task replaces that
    with the same gated_runner_run_quality_lint wrapper used by every other
    quality-class check.

    pgai_tmp_cleanliness_check itself scans real bare /tmp and must not be
    exercised from a unit test (roles/TESTER.md "Test Authoring Guidelines" bans
    bare-/tmp writes from tests); this fixture uses a synthetic stand-in
    function with the identical contract (0 = clean, 1 = residue found,
    diagnostic printed to stderr) invoked through the exact wrapper call
    shape now used in both runner scripts, proving the conversion's actual
    code path rather than re-testing the underlying scanner.
    """
    # The /tmp/pgai_orphan_test_residue below is diagnostic sample text this
    # synthetic stand-in echoes to stderr -- it names no real path and is
    # never created, opened, or deleted; it only proves the wrapper surfaces
    # the underlying check's diagnostic line unchanged.
    script = _source("""
_synthetic_bare_tmp_cleanliness_check() {
  echo "[pgai-cleanliness] FAIL: kanban suite left residue in bare /tmp." >&2
  echo "[pgai-cleanliness]   /tmp/pgai_orphan_test_residue" >&2
  return 1
}
echo "Checking for bare-/tmp residue..."
gated_runner_run_quality_lint "bare_tmp_cleanliness" -- _synthetic_bare_tmp_cleanliness_check
echo "RUNNER_STILL_RUNNING=yes"
echo "FINDINGS_COUNT=${#GATED_RUNNER_FINDINGS[@]}"
exit 0
""")
    result = run_bash(tmp_path, script)
    assert result.returncode == 0, (
        "the previously-fatal cleanliness `exit 1` must be gone -- a residue "
        f"finding must not abort the runner; got exit {result.returncode}"
    )
    assert "[pgai-cleanliness] FAIL" in result.stdout, "the check's own diagnostic must still print in full"
    assert "RUNNER_STILL_RUNNING=yes" in result.stdout, (
        "script execution must continue past the check (this line would " "never print under the old `exit 1` behavior)"
    )
    assert "FINDINGS_COUNT=1" in result.stdout


# ---------------------------------------------------------------------------
# gated_runner_write_findings_file schema
# ---------------------------------------------------------------------------


def test_write_findings_file_schema(tmp_path: pathlib.Path) -> None:
    """The findings file always exists and matches the documented schema."""
    out_path = tmp_path / "findings.json"
    script = _source(f"""
synthetic_failing_lint() {{ echo "boom" >&2; return 1; }}
gated_runner_run_quality_lint "synthetic_failing_lint" -- synthetic_failing_lint
gated_runner_write_findings_file "{out_path}" "test-runner.sh"
""")
    result = run_bash(tmp_path, script)
    assert result.returncode == 0
    assert out_path.is_file(), "findings file must be written unconditionally"

    doc = json.loads(out_path.read_text(encoding="utf-8"))
    assert doc["schema_version"] == 1
    assert doc["runner"] == "test-runner.sh"
    assert "generated_at" in doc
    assert isinstance(doc["findings"], list)
    assert len(doc["findings"]) == 1
    finding = doc["findings"][0]
    assert finding["lint"] == "synthetic_failing_lint"
    assert finding["severity"] == "quality"
    assert finding["detail"].strip() == "boom"


def test_write_findings_file_written_even_when_empty(tmp_path: pathlib.Path) -> None:
    """The findings file is written even when nothing was ever recorded."""
    out_path = tmp_path / "findings-empty.json"
    script = _source(f'gated_runner_write_findings_file "{out_path}" "test-runner.sh"')
    result = run_bash(tmp_path, script)
    assert result.returncode == 0
    doc = json.loads(out_path.read_text(encoding="utf-8"))
    assert doc["findings"] == []


# ---------------------------------------------------------------------------
# gated_runner_record_finding
# ---------------------------------------------------------------------------


def test_record_finding_appends_a_hand_authored_quality_finding(tmp_path: pathlib.Path) -> None:
    """A caller with no command output to summarize (a fatal pre-flight
    gate noting it aborted the run) can still add a well-shaped finding."""
    script = _source("""
gated_runner_record_finding "runner_incomplete" "aborted before pytest ran"
echo "FINDINGS_COUNT=${#GATED_RUNNER_FINDINGS[@]}"
echo "FINDING_JSON=${GATED_RUNNER_FINDINGS[0]}"
""")
    result = run_bash(tmp_path, script)
    assert result.returncode == 0
    assert "FINDINGS_COUNT=1" in result.stdout
    finding_line = next(line for line in result.stdout.splitlines() if line.startswith("FINDING_JSON="))
    finding = json.loads(finding_line.removeprefix("FINDING_JSON="))
    assert finding == {
        "lint": "runner_incomplete",
        "severity": "quality",
        "summary": "aborted before pytest ran",
    }


# ---------------------------------------------------------------------------
# gated_runner_claim_findings_file / gated_runner_assert_findings_claim --
# the "clear or claim" mechanism and its consumer-side refusal.
# ---------------------------------------------------------------------------


def test_claim_writes_empty_findings_document_and_a_matching_sidecar_token(
    tmp_path: pathlib.Path,
) -> None:
    """Claiming a path resets it to an empty, THIS-run findings document
    (proving the "clear" half of clear-then-gate) and records the same
    token in the sidecar it echoes -- the token round-trips."""
    out_path = tmp_path / "findings.json"
    script = _source(f"""
echo "PRE-EXISTING CONTENT" > "{out_path}"
TOKEN="$(gated_runner_claim_findings_file "{out_path}" "test-runner.sh")"
echo "TOKEN=$TOKEN"
""")
    result = run_bash(tmp_path, script)
    assert result.returncode == 0
    token_line = next(line for line in result.stdout.splitlines() if line.startswith("TOKEN="))
    token = token_line.removeprefix("TOKEN=")
    assert token, "the claim must echo a non-empty run-identity token"

    doc = json.loads(out_path.read_text(encoding="utf-8"))
    assert doc["findings"] == [], (
        "claiming must overwrite whatever was on disk with a fresh, empty "
        "findings document -- this is the 'clear' half of clear-then-gate"
    )
    assert doc["runner"] == "test-runner.sh"

    sidecar = pathlib.Path(f"{out_path}.runid")
    assert sidecar.read_text(encoding="utf-8") == token, (
        "the sidecar '<path>.runid' file must hold exactly the token the "
        "claim echoed -- gated_runner_assert_findings_claim reads it back "
        "to verify no other invocation reclaimed the path"
    )


def test_assert_findings_claim_succeeds_when_uncontested(tmp_path: pathlib.Path) -> None:
    """The common case: nothing else touched the path between claim and
    assert, so the token still matches and the assert is silent (returns 0,
    prints nothing)."""
    out_path = tmp_path / "findings.json"
    script = _source_with_error_contract(f"""
TOKEN="$(gated_runner_claim_findings_file "{out_path}" "test-runner.sh")"
gated_runner_assert_findings_claim "{out_path}" "$TOKEN"
echo "ASSERT_RETURNED=$?"
""")
    result = run_bash(tmp_path, script)
    assert result.returncode == 0
    assert "ASSERT_RETURNED=0" in result.stdout
    assert (
        "error:   gated_runner.stale_findings_claim" not in result.stderr
    ), "an uncontested claim must not print the stale-claim refusal"


def test_assert_findings_claim_refuses_with_dual_channel_contract_when_reclaimed(
    tmp_path: pathlib.Path,
) -> None:
    """The consumer-side refusal: when the sidecar token
    has moved (simulating a concurrent invocation of a gated runner
    reclaiming the same host-wide path), the assert refuses rather than
    letting the caller trust content that may belong to a different run --
    and the refusal carries the full dual-channel contract (error key,
    message, remedy) plus a census anchor comment at the refusal site."""
    out_path = tmp_path / "findings.json"
    script = _source_with_error_contract(f"""
TOKEN="$(gated_runner_claim_findings_file "{out_path}" "test-runner.sh")"
echo "a-different-invocations-token" > "{out_path}.runid"
gated_runner_assert_findings_claim "{out_path}" "$TOKEN"
echo "ASSERT_RETURNED=$?"
""")
    result = run_bash(tmp_path, script)
    assert result.returncode == 0, "the wrapping script must still complete (assert never exits)"
    assert "ASSERT_RETURNED=1" in result.stdout, (
        "a moved token must make the assert return 1 so the caller can "
        "skip trusting the file (e.g. skip handing it to the bug filer)"
    )
    assert (
        "error:   gated_runner.stale_findings_claim" in result.stderr
    ), "the refusal's machine key must be stable and grep-able"
    assert (
        "no longer carries this invocation's run-identity claim" in result.stderr
    ), "the refusal's plain-language message must explain what happened"
    assert (
        "Re-run the gated runner that owns" in result.stderr
    ), "the refusal's remedy must be runnable, naming the concrete next step"
    assert str(out_path) in result.stderr, "the remedy must name the actual file at issue"


def test_assert_findings_claim_refuses_when_sidecar_absent(tmp_path: pathlib.Path) -> None:
    """A findings file with no sidecar at all (never claimed by this
    mechanism -- e.g. a stale file written before any claim) is refused exactly
    like a mismatched token, never silently trusted."""
    out_path = tmp_path / "findings.json"
    out_path.write_text('{"schema_version": 1, "findings": []}\n', encoding="utf-8")
    script = _source_with_error_contract(
        f'gated_runner_assert_findings_claim "{out_path}" "some-token"\n' 'echo "ASSERT_RETURNED=$?"\n'
    )
    result = run_bash(tmp_path, script)
    assert "ASSERT_RETURNED=1" in result.stdout
    assert "error:   gated_runner.stale_findings_claim" in result.stderr
    assert "<absent>" in result.stderr, "the message must say the sidecar was absent, not just print an " "empty token"


def test_reclaiming_after_a_refused_assert_succeeds(tmp_path: pathlib.Path) -> None:
    """The refusal's own remedy, demonstrated: re-running the claim step
    produces a fresh token that the sidecar now agrees with, so a
    subsequent assert against the NEW token succeeds."""
    out_path = tmp_path / "findings.json"
    script = _source_with_error_contract(f"""
TOKEN="$(gated_runner_claim_findings_file "{out_path}" "test-runner.sh")"
echo "a-different-invocations-token" > "{out_path}.runid"
gated_runner_assert_findings_claim "{out_path}" "$TOKEN" 2>/dev/null
echo "FIRST_ASSERT_RETURNED=$?"

NEW_TOKEN="$(gated_runner_claim_findings_file "{out_path}" "test-runner.sh")"
gated_runner_assert_findings_claim "{out_path}" "$NEW_TOKEN"
echo "SECOND_ASSERT_RETURNED=$?"
""")
    result = run_bash(tmp_path, script)
    assert result.returncode == 0
    assert "FIRST_ASSERT_RETURNED=1" in result.stdout
    assert "SECOND_ASSERT_RETURNED=0" in result.stdout, (
        "re-claiming (the refusal's own remedy) must make the very next "
        "assert against the freshly-claimed token succeed"
    )


# ---------------------------------------------------------------------------
# Per-instance post-suite checks: gated_runner_run_instance_check
# ---------------------------------------------------------------------------


def _findings_from(stdout: str) -> list[dict]:
    return [json.loads(line.removeprefix("FINDING=")) for line in stdout.splitlines() if line.startswith("FINDING=")]


_PRINT_FINDINGS = 'for f in "${GATED_RUNNER_FINDINGS[@]}"; do printf \'FINDING=%s\\n\' "$f"; done\n'


def test_instance_check_records_one_finding_per_named_instance(tmp_path: pathlib.Path) -> None:
    """A check that fills its array with two instances and returns 1 yields
    two per-instance findings (through the formatter), no coarse exit-code
    entry, a non-blocking narration, and a caller that keeps running."""
    script = _source("""
_synthetic_listener_check() {
  echo "[pgai-listener] FAIL: two listeners survived." >&2
  SYNTHETIC_FOUND+=($'101\\tpython3 -m http.server' $'202\\tnc -l 9000')
  return 1
}
SYNTHETIC_FOUND=(left-over-from-an-earlier-call)
gated_runner_run_instance_check "listener_cleanliness" SYNTHETIC_FOUND \\
  gated_runner_listener_finding -- _synthetic_listener_check
echo "RUNNER_STILL_RUNNING=yes"
""" + _PRINT_FINDINGS)
    result = run_bash(tmp_path, script)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "RUNNER_STILL_RUNNING=yes" in result.stdout
    assert "[pgai-listener] FAIL" in result.stdout, "the check's own output prints in full"
    assert "listener_cleanliness: quality-class finding(s) (2 per-instance)" in result.stderr
    findings = _findings_from(result.stdout)
    assert [(f["pid"], f["cmdline"]) for f in findings] == [
        (101, "python3 -m http.server"),
        (202, "nc -l 9000"),
    ], findings
    for finding in findings:
        assert finding["lint"] == "listener_cleanliness"
        assert finding["severity"] == "quality"
        assert finding["kind"] == "surviving-listener"
        assert finding["remedy"] == f"ps -o pid,ppid,etime,args -p {finding['pid']}"
        assert "exit_code" not in finding and "detail" not in finding


def test_instance_check_that_names_no_instance_records_one_finding(tmp_path: pathlib.Path) -> None:
    script = _source("""
_synthetic_failing_check() { echo "snapshot file missing" >&2; return 1; }
gated_runner_run_instance_check "bare_tmp_cleanliness" SYNTHETIC_FOUND \\
  gated_runner_tmp_residue_finding -- _synthetic_failing_check
""" + _PRINT_FINDINGS)
    result = run_bash(tmp_path, script)
    assert result.returncode == 0, result.stdout + result.stderr
    findings = _findings_from(result.stdout)
    assert len(findings) == 1, findings
    assert findings[0]["lint"] == "bare_tmp_cleanliness"
    assert "without naming an instance" in findings[0]["summary"]
    assert "no instance named" in result.stderr


def test_instance_check_passing_records_nothing(tmp_path: pathlib.Path) -> None:
    script = _source("""
gated_runner_run_instance_check "sentinel_leak" SYNTHETIC_FOUND \\
  gated_runner_sentinel_finding -- true
echo "FINDINGS_COUNT=${#GATED_RUNNER_FINDINGS[@]}"
""")
    result = run_bash(tmp_path, script)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "[gated-runner] sentinel_leak: OK" in result.stdout
    assert "FINDINGS_COUNT=0" in result.stdout


def test_residue_and_sentinel_formatters_name_the_path_and_an_inspection(
    tmp_path: pathlib.Path,
) -> None:
    """The formatters for the residue and sentinel checks: each finding names
    its path, and its remedy inspects -- never repairs -- that path."""
    residue = "/" + "tmp/pgai_tmp.SEED01"  # never created; a name the check would report
    halt = tmp_path / "live" / "HALT"
    script = _source(f"""
REPO_ROOT={tmp_path}
gated_runner_tmp_residue_finding bare_tmp_cleanliness '{residue}'
gated_runner_sentinel_finding sentinel_leak $'removed\\t{halt}\\t'
gated_runner_sentinel_finding sentinel_leak $'added\\t{halt}\\tWritten by halt under test t::x.'
""" + _PRINT_FINDINGS)
    result = run_bash(tmp_path, script)
    assert result.returncode == 0, result.stdout + result.stderr
    tmp_finding, removed, added = _findings_from(result.stdout)
    assert (tmp_finding["kind"], tmp_finding["path"]) == ("bare-tmp-residue", residue)
    assert tmp_finding["remedy"] == (f"ls -ld -- {residue} && grep -rnF -- pgai_tmp {tmp_path}/team/tests"), tmp_finding
    assert (removed["kind"], removed["path"]) == ("sentinel-removed", str(halt))
    assert removed["remedy"] == f"ls -la -- {halt.parent}"
    assert (added["kind"], added["remedy"]) == ("sentinel-added", f"cat -- {halt}")
    assert added["cause"].endswith("Written by halt under test t::x."), added
    for finding in (removed, added):
        assert "not repaired" in finding["cause"], finding


# ---------------------------------------------------------------------------
# Pre-suite snapshot removal: the runners' exit hooks delete their three
# snapshot files, and a failed removal never fails the caller
# ---------------------------------------------------------------------------

_TEMP_LIB = "scripts/lib/temp.sh"
_SNAPSHOT_PREFIXES = ("tmp_cleanliness_snapshot", "listener_presuite_snapshot", "sentinel_presuite_snapshot")


def _source_temp_and_lib(snippet: str) -> str:
    """Source temp.sh then gated_runner_lint.sh, as both runners do, and run
    *snippet* under the runners' own strict mode."""
    return f"set -euo pipefail\nsource {_TEMP_LIB}\nsource {_LIB}\n{snippet}"


def _private_temp_root(tmp_path: pathlib.Path) -> dict[str, str]:
    root = tmp_path / "framework_tmp"
    root.mkdir()
    return {"PGAI_AGENT_KANBAN_TEMP_DIR": str(root)}


def test_presuite_snapshot_cleanup_removes_each_snapshot_and_skips_empty_and_absent_paths(
    tmp_path: pathlib.Path,
) -> None:
    env = _private_temp_root(tmp_path)
    takes = "\n".join(f'{p}="$(pgai_mktemp {p})"; echo data > "${p}"' for p in _SNAPSHOT_PREFIXES)
    names = " ".join(f'"${p}"' for p in _SNAPSHOT_PREFIXES)
    script = _source_temp_and_lib(
        f"{takes}\n"
        f'gated_runner_presuite_snapshot_cleanup {names} "" "$PGAI_AGENT_KANBAN_TEMP_DIR/never-taken"\n'
        'echo "rc=$?"\n'
    )
    result = run_bash(tmp_path, script, extra_env=env)
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.strip() == "rc=0", result.stdout + result.stderr
    assert result.stderr == "", "a clean removal and the no-op paths print nothing"
    assert list(pathlib.Path(env["PGAI_AGENT_KANBAN_TEMP_DIR"]).iterdir()) == []


def test_presuite_snapshot_cleanup_narrates_a_failed_removal_and_returns_zero(tmp_path: pathlib.Path) -> None:
    """A snapshot whose directory cannot be written is left in place, named on
    stderr with a removal command, and the strict-mode caller keeps going."""
    env = _private_temp_root(tmp_path)
    locked = pathlib.Path(env["PGAI_AGENT_KANBAN_TEMP_DIR"]) / "locked"
    locked.mkdir()
    snapshot = locked / "sentinel_presuite_snapshot.AbC123"
    snapshot.write_text("data\n", encoding="utf-8")
    locked.chmod(0o555)
    try:
        result = run_bash(
            tmp_path,
            _source_temp_and_lib(f'gated_runner_presuite_snapshot_cleanup "{snapshot}"\necho "rc=$?"\n'),
            extra_env=env,
        )
    finally:
        locked.chmod(0o755)
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.strip() == "rc=0", result.stdout + result.stderr
    assert snapshot.exists()
    assert f"[gated-runner] presuite_snapshot_cleanup: could not remove {snapshot}" in result.stderr, result.stderr
    assert f"rm -f -- '{snapshot}'" in result.stderr, result.stderr


def test_presuite_snapshot_cleanup_leaves_a_path_outside_the_temp_root_and_returns_zero(
    tmp_path: pathlib.Path,
) -> None:
    env = _private_temp_root(tmp_path)
    outside = tmp_path / "tmp_cleanliness_snapshot.Out123"
    outside.write_text("keep\n", encoding="utf-8")
    result = run_bash(
        tmp_path,
        _source_temp_and_lib(f'gated_runner_presuite_snapshot_cleanup "{outside}"\necho "rc=$?"\n'),
        extra_env=env,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.strip() == "rc=0", result.stdout + result.stderr
    assert outside.read_text(encoding="utf-8") == "keep\n"
    assert "refusing to remove" in result.stderr, result.stderr
