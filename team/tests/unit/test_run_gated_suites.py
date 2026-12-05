"""
test_run_gated_suites.py
========================
Behavioural tests for run-gated-suites.sh, the one-command entry point
that runs both gated suites (run-unit-tests.sh, run-integration-tests.sh)
inside one kanban.cfg ``[testing] workers`` budget, and for its planner,
team/scripts/lib/gated_suites.py.

WHAT THE ENTRY POINT PROMISES
-----------------------------
- With ``workers`` 2 or more, both suites start at the same time: unit with
  ``--workers <workers-1>``, integration with ``--workers 1``. Fed through
  the runners' own lane planner, that is ``-n <workers-1>`` for unit and a
  single-process integration run, and the workers alive at once never add
  up to more than ``workers``;
- with ``workers`` 0 or 1, unit runs and finishes before integration starts;
- each suite's runner writes its own findings file exactly as it does when
  run on its own, and the entry point adds a one-line ``<suite>.exit`` and a
  ``<suite>.log`` (the runner's stdout and stderr) per suite;
- ``--help`` and the run's own output name where each suite's findings and
  coverage files land and say that files an earlier run left there are
  never read (each runner removes them before it starts);
- the entry point's exit status is 0 only when both suites exit 0;
- a suite that exited before the entry point waited for it still has its
  real exit status recorded, whatever order the two suites finish in;
- ``--coverage`` passes through to each runner's own coverage gate and
  nothing else -- the entry point never sets PGAI_TESTING_COVERAGE;
- concurrent children skip their own scratch sweep and the entry point
  sweeps once, only after both pass;
- ``--help`` exits 0 and names every flag; a bad argument, a malformed
  budget or a missing runner is refused before any suite starts;
- the integration level comes from ``--integration``, then
  ``PGAI_INTEGRATION_TESTS``, then the project.cfg of ``PGAI_PROJECT_NAME``
  under the kanban root, then ``standard``, and an invalid value at any step
  is one warning and ``standard``; ``off`` starts only unit, with the whole
  budget, ``full`` passes ``--full`` to integration, and ``standard`` keeps
  the shares;
- every run writes the level record ``<level> <not-run count>`` to
  ``<out-dir>/integration.level`` (and to a task folder's
  ``artifacts/integration-level.txt``) and prints the level line before the
  closing ``Gated suites:`` line; no exit code depends on the level;
- the integration session's slow-tier deselection count (conftest.py) is
  the number of slow tests its ``-m`` selection left out;
- whenever both suites start, the quality-class pre-flight lints both
  runners carry run once, in unit: the integration child is handed their
  names and skips them, a shared lint that fails is a finding of the unit
  run, and each runner started on its own still runs its full list.

HOW
---
The argv split and the worker arithmetic are asserted on the planner
directly, then composed with the lane planner the runners use
(gated_runner_lanes.py), so the bound is checked on the pytest argv each
child would really run. The ordering promises are asserted by running the
REAL entry point from a throwaway scripts/ directory whose two runners are
stand-ins. The stand-ins record their argv and environment, and they
rendezvous on marker files, so "at the same time" and "one after the
other" are observed rather than inferred from timing. The evidence promises
(exit files, findings files, logs, a failing integration test) are asserted
by running the REAL entry point over the REAL runners against fixture
suites, built with test_runner_targeted_files.py's fixture builder.
"""

from __future__ import annotations

import collections
import importlib.util
import json
import os
import pathlib
import re
import shutil
import signal
import subprocess
import sys
import time
import uuid

import pytest

from tests.fixtures.process_progress import processes_carrying_env, reap_processes_carrying_env, require_procfs
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.test_runner_targeted_files import _build_fixture, _describe, _write_logging_stub

_TEAM_DIR = pathlib.Path(__file__).parent.parent.parent
_SCRIPTS_DIR = _TEAM_DIR / "scripts"
_LIB_DIR = _SCRIPTS_DIR / "lib"
_ENTRY_POINT = "run-gated-suites.sh"
_DETACHED_RUNNER = "run-detached.sh"
_SUITES = ("unit", "integration")
_RUNNERS = {"unit": "run-unit-tests.sh", "integration": "run-integration-tests.sh"}
_PYPROJECT = _TEAM_DIR / "pyproject.toml"


def _load(name: str, path: pathlib.Path):
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


suites = _load("gated_suites_under_test", _LIB_DIR / "gated_suites.py")
lanes = _load("gated_runner_lanes_for_suites_test", _LIB_DIR / "gated_runner_lanes.py")


def _value_after(argv: list[str], flag: str) -> str | None:
    for index in range(len(argv) - 1, -1, -1):
        if argv[index] == flag and index + 1 < len(argv):
            return argv[index + 1]
    return None


def _run_by_suite(plan) -> dict:
    return {run.suite: run for run in plan.runs}


# The environment the integration child of every two-suite plan carries.
_SKIP_SHARED = {suites.PREFLIGHT_SKIP_ENV: ",".join(suites.SHARED_PREFLIGHT_LINTS)}


# ---------------------------------------------------------------------------
# Planner: the split, the order, the bound
# ---------------------------------------------------------------------------


def test_workers_three_runs_both_suites_together_with_unit_two_and_integration_one() -> None:
    plan = suites.plan_suites(3)

    assert plan.mode == suites.CONCURRENT
    assert [run.suite for run in plan.runs] == ["unit", "integration"]
    runs = _run_by_suite(plan)
    assert runs["unit"].runner == "run-unit-tests.sh"
    assert runs["integration"].runner == "run-integration-tests.sh"
    assert _value_after(runs["unit"].argv, "--workers") == "2"
    assert _value_after(runs["integration"].argv, "--workers") == "1"
    for run in plan.runs:
        assert "--no-scratch-sweep" in run.argv, run.argv
    assert plan.sweep_after is True
    assert suites.peak_workers(plan) == 3


@pytest.mark.parametrize("workers", [0, 1])
def test_workers_below_two_runs_unit_then_integration_each_alone(workers: int) -> None:
    plan = suites.plan_suites(workers)

    assert plan.mode == suites.SEQUENTIAL
    assert [run.suite for run in plan.runs] == ["unit", "integration"]
    for run in plan.runs:
        assert run.argv == ["--workers", str(workers)]
    runs = _run_by_suite(plan)
    assert runs["unit"].env == {}
    assert runs["integration"].env == _SKIP_SHARED
    assert plan.sweep_after is False
    assert any("one after the other" in line for line in plan.say), plan.say


@pytest.mark.parametrize("workers", range(0, 10))
def test_peak_workers_never_exceed_the_budget_and_each_suite_gets_one(workers: int) -> None:
    plan = suites.plan_suites(workers)

    assert suites.peak_workers(plan) <= max(workers, 1)
    if workers >= 2:
        assert plan.mode == suites.CONCURRENT
        assert suites.peak_workers(plan) == workers
        assert all(suites.requested_workers(run) >= 1 for run in plan.runs)
    else:
        assert plan.mode == suites.SEQUENTIAL


@pytest.mark.parametrize("workers", range(2, 9))
def test_child_pytest_argv_from_the_lane_planner_stays_inside_the_budget(workers: int) -> None:
    """Feed each child's --workers through the lane planner the runners use
    and count the -n values in the pytest argv the two children would run
    side by side."""
    plan = suites.plan_suites(workers)
    total = 0
    pytest_argv = {}
    for run in plan.runs:
        lane_plan = lanes.plan_lanes(
            ["-p", "no:randomly", f"tests/{run.suite}/", "-m", "not quarantine"],
            suite=run.suite,
            workers=workers,
            requested_workers=suites.requested_workers(run),
            xdist_available=True,
            pytest_cov_available=True,
        )
        pytest_argv[run.suite] = [lane.argv for lane in lane_plan.lanes]
        # Lanes inside one runner run one after the other: its peak is its
        # largest -n (1 for a single-process lane).
        total += max(int(_value_after(argv, "-n") or 1) for argv in pytest_argv[run.suite])

    assert total <= workers, pytest_argv
    integration = pytest_argv["integration"]
    assert len(integration) == 1 and "-n" not in integration[0], integration
    if workers >= 3:
        assert _value_after(pytest_argv["unit"][0], "-n") == str(workers - 1), pytest_argv["unit"]


def test_workers_three_unit_pytest_argv_carries_n_two() -> None:
    unit = _run_by_suite(suites.plan_suites(3))["unit"]
    lane_plan = lanes.plan_lanes(
        ["tests/unit/", "-m", "not quarantine"],
        suite="unit",
        workers=3,
        requested_workers=suites.requested_workers(unit),
        xdist_available=True,
        pytest_cov_available=True,
    )

    assert [lane.name for lane in lane_plan.lanes] == ["parallel", "serial"]
    assert _value_after(lane_plan.lanes[0].argv, "-n") == "2"
    assert "-n" not in lane_plan.lanes[1].argv


@pytest.mark.parametrize(
    ("configured", "requested", "expected"),
    [(3, None, 3), (3, 2, 2), (3, 1, 1), (3, 0, 0), (1, 5, 1), (0, 3, 0), (2, 2, 2)],
)
def test_runner_workers_flag_lowers_the_budget_and_never_raises_it(
    configured: int, requested: int | None, expected: int
) -> None:
    workers, _source, narration = lanes.worker_budget(configured, requested)

    assert workers == expected
    if requested is None:
        assert narration is None
    elif requested > configured:
        assert f"above [testing] workers = {configured}" in (narration or ""), narration
    else:
        assert f"--workers {requested}" in (narration or ""), narration


def test_targeted_and_quarantined_runs_ignore_the_workers_flag() -> None:
    for flag in ("targeted", "quarantined"):
        plan = lanes.plan_lanes(
            ["tests/unit/"], suite="unit", workers=3, requested_workers=2, xdist_available=True, **{flag: True}
        )
        assert [lane.name for lane in plan.lanes] == ["single"]
        assert not any(line.startswith("Worker budget:") for line in plan.say), plan.say


def test_passthrough_flags_reach_both_children_unchanged() -> None:
    for workers in (1, 3):
        plan = suites.plan_suites(workers, coverage=True, verbose=True, reuse_if_green=True, coverage_root="/cov")
        for run in plan.runs:
            assert run.argv[-3:] == ["--coverage", "--verbose", "--reuse-if-green"], run.argv
            assert "PGAI_TESTING_COVERAGE" not in run.env


def test_concurrent_coverage_runs_keep_separate_coverage_data_files() -> None:
    plan = suites.plan_suites(3, coverage=True, coverage_root="/cov/")
    files = {run.suite: run.env.get("COVERAGE_FILE") for run in plan.runs}

    assert files == {"unit": "/cov/unit-data/.coverage", "integration": "/cov/integration-data/.coverage"}
    assert sorted(plan.dirs) == ["/cov/integration-data", "/cov/unit-data"]
    for workers, coverage in ((3, False), (1, True)):
        runs = _run_by_suite(suites.plan_suites(workers, coverage=coverage, coverage_root="/cov"))
        assert runs["unit"].env == {}
        assert runs["integration"].env == _SKIP_SHARED


@pytest.mark.parametrize(
    ("codes", "combined"),
    [([0, 0], 0), ([0, 1], 1), ([1, 0], 1), ([2, 1], 2), ([1, 2], 1), ([0, 2], 2)],
)
def test_suite_exit_codes_combine_first_failure_in_suite_order(codes: list[int], combined: int) -> None:
    assert suites.combine_exits(codes) == combined


def test_plan_records_round_trip_through_the_cli() -> None:
    result = subprocess.run(
        [
            sys.executable,
            str(_LIB_DIR / "gated_suites.py"),
            "plan",
            "--workers",
            "3",
            "--coverage",
            "--coverage-root",
            "/cov",
        ],
        capture_output=True,
        text=True,
        timeout=60,
        cwd=str(_TEAM_DIR),
    )

    assert result.returncode == 0, _describe(result)
    tokens = result.stdout.split("\0")
    assert tokens[:2] == ["mode", "concurrent"]
    unit_at = tokens.index("run")
    assert tokens[unit_at : unit_at + 10] == [
        "run",
        "unit",
        "run-unit-tests.sh",
        "1",
        "COVERAGE_FILE=/cov/unit-data/.coverage",
        "4",
        "--workers",
        "2",
        "--no-scratch-sweep",
        "--coverage",
    ]


@pytest.mark.parametrize("workers", [0, 1, 3, 5])
def test_level_off_plans_unit_alone_with_the_whole_budget(workers: int) -> None:
    plan = suites.plan_suites(workers, integration="off", coverage=True, coverage_root="/cov", deselected_file="/d")

    assert plan.mode == suites.SEQUENTIAL
    assert [(run.suite, run.runner) for run in plan.runs] == [("unit", "run-unit-tests.sh")]
    assert plan.runs[0].argv == ["--workers", str(workers), "--coverage"]
    assert plan.runs[0].env == {}
    assert plan.sweep_after is False and plan.dirs == []
    assert suites.peak_workers(plan) == workers
    assert any("integration suite is not run" in line for line in plan.say), plan.say


@pytest.mark.parametrize("workers", [1, 3])
def test_level_full_passes_full_to_integration_and_keeps_the_shares(workers: int) -> None:
    standard = _run_by_suite(suites.plan_suites(workers, reuse_if_green=True))
    full = _run_by_suite(suites.plan_suites(workers, integration="full", reuse_if_green=True, deselected_file="/d"))

    assert full["unit"].argv == standard["unit"].argv
    assert "--full" not in standard["integration"].argv
    assert full["integration"].argv == [*standard["integration"].argv[:-1], "--full", "--reuse-if-green"]
    assert suites.DESELECTED_FILE_ENV not in full["integration"].env


@pytest.mark.parametrize("workers", [1, 3])
def test_level_standard_points_only_integration_at_the_deselected_file(workers: int) -> None:
    plan = suites.plan_suites(workers, deselected_file="/out/integration.slow-deselected")
    runs = _run_by_suite(plan)

    assert runs["integration"].env == {**_SKIP_SHARED, suites.DESELECTED_FILE_ENV: "/out/integration.slow-deselected"}
    assert runs["unit"].env == {}
    assert suites.peak_workers(plan) <= max(workers, 1)


def test_planner_refuses_an_unknown_level() -> None:
    with pytest.raises(ValueError, match="integration must be one of"):
        suites.plan_suites(3, integration="fast")


# ---------------------------------------------------------------------------
# Shared pre-flight lints: run once, in unit
# ---------------------------------------------------------------------------

_QUALITY_LINT_CALL_RE = re.compile(r'^\s*gated_runner_run_quality_lint\s+"([^"]+)"', re.MULTILINE)


def _quality_lints(runner: str) -> list[str]:
    """The lint names *runner* passes to gated_runner_run_quality_lint, in order."""
    return _QUALITY_LINT_CALL_RE.findall((_SCRIPTS_DIR / runner).read_text(encoding="utf-8"))


@pytest.mark.parametrize(("workers", "integration"), [(1, "standard"), (3, "standard"), (1, "full"), (3, "full")])
def test_both_suite_plans_hand_integration_the_shared_lints_to_skip(workers: int, integration: str) -> None:
    plan = suites.plan_suites(workers, integration=integration)
    runs = _run_by_suite(plan)

    assert runs["integration"].env[suites.PREFLIGHT_SKIP_ENV] == ",".join(suites.SHARED_PREFLIGHT_LINTS)
    assert suites.PREFLIGHT_SKIP_ENV not in runs["unit"].env
    assert any("so each runs once" in line for line in plan.say), plan.say


def test_level_off_hands_no_runner_a_lint_to_skip() -> None:
    plan = suites.plan_suites(3, integration="off")

    assert all(suites.PREFLIGHT_SKIP_ENV not in run.env for run in plan.runs)
    assert not any("so each runs once" in line for line in plan.say), plan.say


def test_the_shared_lints_are_the_quality_lints_both_runners_run() -> None:
    """The planner's list matches the runners' own call sites: every lint
    both runners run, and only those, in the integration runner's order."""
    unit = set(_quality_lints("run-unit-tests.sh"))
    integration = _quality_lints("run-integration-tests.sh")

    assert list(suites.SHARED_PREFLIGHT_LINTS) == [name for name in integration if name in unit]
    assert any(name not in unit for name in integration), "integration should keep a lint of its own"


_SKIP_HARNESS = r"""
set -euo pipefail
source "$LIB_DIR/gated_runner_lint.sh"
gated_runner_take_preflight_skip_list
stub() { printf '%s\n' "$1" >> "$GATE_LOG"; return "${2:-0}"; }
gated_runner_run_quality_lint alpha -- stub alpha
gated_runner_run_quality_lint beta -- stub beta 3
gated_runner_run_quality_lint gamma -- stub gamma
printf 'inherited=%s\n' "$(env | grep -c '^PGAI_GATED_PREFLIGHT_SKIP=' || true)"
printf '%s\n' "${GATED_RUNNER_FINDINGS[@]}" > "$FINDINGS_OUT"
"""


@pytest.mark.parametrize(
    ("skip", "ran", "finding_lints"),
    [
        (None, ["alpha", "beta", "gamma"], ["beta"]),
        ("alpha,beta", ["gamma"], []),
        (" gamma , ,alpha ", ["beta"], ["beta"]),
    ],
    ids=["unset-runs-all", "listed-are-skipped", "spaces-and-empty-names"],
)
def test_a_lint_named_in_the_skip_variable_is_not_run_and_the_variable_is_not_inherited(
    tmp_path: pathlib.Path, skip: str | None, ran: list[str], finding_lints: list[str]
) -> None:
    """Stub lint commands through the shared runner library: a named lint
    prints one skipped line and records nothing; any other lint runs, and a
    failing one is a finding naming it, as before; nothing started after
    the list is taken inherits the variable."""
    gate_log = tmp_path / "gate.log"
    findings_out = tmp_path / "findings.jsonl"
    extra = {"LIB_DIR": str(_LIB_DIR), "GATE_LOG": str(gate_log), "FINDINGS_OUT": str(findings_out)}
    if skip is not None:
        extra[suites.PREFLIGHT_SKIP_ENV] = skip
    env = build_scrubbed_env(home_dir=tmp_path, extra_path_dirs=[pathlib.Path(sys.executable).parent], extra_env=extra)

    result = subprocess.run(
        ["bash", "-c", _SKIP_HARNESS], capture_output=True, text=True, env=env, cwd=str(tmp_path), timeout=60
    )

    assert result.returncode == 0, _describe(result)
    logged = gate_log.read_text(encoding="utf-8").split() if gate_log.exists() else []
    assert logged == ran, _describe(result)
    for name in ("alpha", "beta", "gamma"):
        assert (f"[gated-runner] {name}: skipped" in result.stdout) == (name not in ran), _describe(result)
    findings = [json.loads(line) for line in findings_out.read_text(encoding="utf-8").splitlines() if line]
    assert [finding["lint"] for finding in findings] == finding_lints, findings
    assert "inherited=0" in result.stdout, _describe(result)


@pytest.mark.parametrize(
    ("level", "not_run", "record", "line"),
    [
        ("full", None, "full 0", "Integration tests: level full; all run."),
        ("full", 5, "full 0", "Integration tests: level full; all run."),
        ("off", 412, "off 412", "Integration tests: level off; not run (412 tests)."),
        ("off", None, "off unknown", "Integration tests: level off; not run (count unknown)."),
        (
            "standard",
            69,
            "standard 69",
            "Integration tests: level standard; 69 slow-tier tests not run "
            "(run-gated-suites.sh --integration full runs them).",
        ),
        (
            "standard",
            None,
            "standard unknown",
            "Integration tests: level standard; slow-tier tests not run, count unknown "
            "(run-gated-suites.sh --integration full runs them).",
        ),
    ],
)
def test_level_report_gives_the_record_and_the_summary_line(
    level: str, not_run: int | None, record: str, line: str
) -> None:
    report = suites.level_report(level, not_run)

    assert (report.record, report.line) == (record, line)


@pytest.mark.parametrize(
    ("content", "expected"),
    [(None, None), ("", None), ("7\n", 7), ("60\n9\n", 69), ("0\n", 0), ("7\nx\n", None), ("-1\n", None)],
)
def test_deselected_count_sums_one_line_per_session(
    content: str | None, expected: int | None, tmp_path: pathlib.Path
) -> None:
    path = tmp_path / "integration.slow-deselected"
    if content is not None:
        path.write_text(content, encoding="utf-8")

    assert suites.read_deselected_count(path) == expected


@pytest.mark.parametrize(("text", "expected"), [("412\n", 412), ("note\n412\n", 412), ("", None), ("many\n", None)])
def test_count_text_is_the_last_line_number(text: str, expected: int | None) -> None:
    assert suites.parse_count_text(text) == expected


# ---------------------------------------------------------------------------
# The slow-tier deselection count (team/tests/conftest.py)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("markers", "markexpr", "counted"),
    [
        ({"slow"}, "not quarantine and not slow", True),
        ({"slow", "serial"}, "not quarantine and not slow and not serial", False),
        ({"slow", "serial"}, "not quarantine and not slow and serial", True),
        ({"slow", "quarantine"}, "not quarantine and not slow", False),
        (set(), "not quarantine and not slow", False),
        ({"quarantine"}, "not quarantine and not slow", False),
        ({"slow"}, "", False),
    ],
)
def test_a_test_counts_only_when_the_slow_mark_alone_left_it_out(
    markers: set[str], markexpr: str, counted: bool
) -> None:
    from tests.conftest import deselected_for_slow

    assert deselected_for_slow(markers, markexpr) is counted


def test_an_integration_session_appends_the_slow_tests_its_selection_left_out(tmp_path: pathlib.Path) -> None:
    """Collect two integration files that hold slow-tier tests the way the
    integration runner selects them, with the count file named; the line the
    session appends is the difference between the --full and the default
    selection."""
    files = ["tests/integration/test_wake_driver_codegraph_dispatch.py", "tests/integration/test_rc_lifecycle.py"]
    count_file = tmp_path / "integration.slow-deselected"
    (tmp_path / "temp").mkdir()

    def collect(expression: str, **extra: str) -> int:
        env = build_scrubbed_env(
            home_dir=tmp_path, extra_env={"PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp"), **extra}
        )
        result = subprocess.run(
            [sys.executable, "-m", "pytest", "-p", "no:randomly", "-p", "no:cacheprovider", "--collect-only", "-q"]
            + ["-m", expression, *files],
            capture_output=True,
            text=True,
            timeout=120,
            cwd=str(_TEAM_DIR),
            env=env,
        )
        assert result.returncode == 0, _describe(result)
        return len([line for line in result.stdout.splitlines() if "::" in line])

    full = collect("not quarantine")
    standard = collect("not quarantine and not slow", PGAI_SLOW_TIER_DESELECTED_FILE=str(count_file))

    assert full > standard, "the named files hold no slow-tier test"
    assert count_file.read_text(encoding="utf-8") == f"{full - standard}\n"


# ---------------------------------------------------------------------------
# The real entry point over stand-in runners: order, argv, files, refusals
# ---------------------------------------------------------------------------

# A stand-in runner. It records its argv and the two coverage variables it
# was started with, whether a stale exit file for its suite was present,
# and whether the other suite had started or finished when it started.
# With STUB_RENDEZVOUS=1 it waits (bounded) for the other suite to start,
# which only happens when the two run at the same time. Started with
# --count it records that argv and prints STUB_COUNT (no count, exit 1,
# when unset), as run-integration-tests.sh --count does. A run started with
# PGAI_SLOW_TIER_DESELECTED_FILE appends STUB_DESELECTED to it, as the
# integration session's conftest does. With STUB_EXIT_WHILE_STOPPED=1 both
# suites exit while the entry point is stopped (SIGSTOP), so neither has been
# waited for when it resumes: integration stops its parent, the entry point,
# unit exits once it is stopped, and a detached helper resumes the entry point
# only after both suites are zombies, touching both_exited_unwaited when they
# were. With STUB_HOLD_UNTIL set it waits (bounded) for that file to exist
# before it finishes, so a run outlives a wait for as long as a test needs.
_STUB_RUNNER = r"""#!/usr/bin/env bash
suite="__SUITE__"
other="__OTHER__"
d="$STUB_DIR"
if [[ "${1:-}" == "--count" ]]; then
  printf '%s\n' "$@" > "$d/$suite.count_argv"
  [[ -n "${STUB_COUNT:-}" ]] || { echo "stub: no count" >&2; exit 1; }
  echo "$STUB_COUNT"
  exit 0
fi
printf '%s\n' "$@" > "$d/$suite.argv"
printf '%s\n' "${PGAI_SLOW_TIER_DESELECTED_FILE-<unset>}" > "$d/$suite.deselected_file"
if [[ -n "${PGAI_SLOW_TIER_DESELECTED_FILE:-}" && -n "${STUB_DESELECTED:-}" ]]; then
  echo "$STUB_DESELECTED" >> "$PGAI_SLOW_TIER_DESELECTED_FILE"
fi
printf '%s\n' "${COVERAGE_FILE-<unset>}" > "$d/$suite.coverage_file"
printf '%s\n' "${PGAI_TESTING_COVERAGE-<unset>}" > "$d/$suite.coverage_env"
[[ -e "$STUB_OUT_DIR/$suite.exit" ]] && touch "$d/$suite.saw_stale_exit"
[[ -e "$d/$other.started" ]] && touch "$d/$suite.saw_other_started"
[[ -e "$d/$other.done" ]] && touch "$d/$suite.saw_other_done"
touch "$d/$suite.started"
if [[ "${STUB_RENDEZVOUS:-0}" == "1" ]]; then
  for _ in $(seq 1 200); do
    if [[ -e "$d/$other.started" ]]; then touch "$d/$suite.met_other"; break; fi
    sleep 0.05
  done
fi
if [[ "${STUB_HANG:-0}" == "1" ]]; then
  sleep 60 &
  echo "$!" > "$d/$suite.grandchild.pid"
  wait
fi
if [[ -n "${STUB_HOLD_UNTIL:-}" ]]; then
  for _ in $(seq 1 1200); do [[ -e "$STUB_HOLD_UNTIL" ]] && break; sleep 0.05; done
fi
echo "$suite stdout line"
echo "$suite stderr line" >&2
touch "$d/$suite.done"
_stub_zombie() {
  local stat
  stat="$(cat "/proc/$1/stat" 2>/dev/null)" || return 1
  stat="${stat##*) }"
  [[ "${stat%% *}" == "Z" ]]
}
if [[ "${STUB_EXIT_WHILE_STOPPED:-0}" == "1" ]]; then
  if [[ "$suite" == "unit" ]]; then
    echo "$$" > "$d/unit.pid.tmp" && mv "$d/unit.pid.tmp" "$d/unit.pid"
    for _ in $(seq 1 200); do [[ -e "$d/entry.stopped" ]] && break; sleep 0.05; done
  else
    for _ in $(seq 1 200); do [[ -e "$d/unit.pid" ]] && break; sleep 0.05; done
    entry="$PPID" me="$$" unit_pid="$(cat "$d/unit.pid" 2>/dev/null)"
    kill -STOP "$entry" && touch "$d/entry.stopped"
    for _ in $(seq 1 200); do _stub_zombie "$unit_pid" && break; sleep 0.05; done
    (
      for _ in $(seq 1 200); do _stub_zombie "$me" && break; sleep 0.05; done
      _stub_zombie "$unit_pid" && _stub_zombie "$me" && touch "$d/both_exited_unwaited"
      kill -CONT "$entry"
    ) </dev/null >/dev/null 2>&1 &
  fi
fi
exit_var="STUB_EXIT_$suite"
exit "${!exit_var:-0}"
"""


class _StubTree:
    """A throwaway scripts/ dir holding the real entry point, the real
    run-detached.sh and lib/ plus two stand-in runners, with its own kanban
    root, temp root and HOME. The real pgai_agent_kanban/ package is linked
    beside scripts/, where an install keeps it, so the level classifier and
    the detached runner's module resolve from this tree."""

    def __init__(self, tmp_path: pathlib.Path, workers: str | None) -> None:
        self.scripts = tmp_path / "fixture" / "scripts"
        self.scripts.mkdir(parents=True)
        (tmp_path / "fixture" / "pgai_agent_kanban").symlink_to(_TEAM_DIR / "pgai_agent_kanban")
        shutil.copy2(_SCRIPTS_DIR / _ENTRY_POINT, self.scripts / _ENTRY_POINT)
        shutil.copy2(_SCRIPTS_DIR / _DETACHED_RUNNER, self.scripts / _DETACHED_RUNNER)
        shutil.copytree(_LIB_DIR, self.scripts / "lib")
        for suite, other in (("unit", "integration"), ("integration", "unit")):
            runner = self.scripts / _RUNNERS[suite]
            runner.write_text(_STUB_RUNNER.replace("__SUITE__", suite).replace("__OTHER__", other), encoding="utf-8")
            runner.chmod(0o755)
        self.kanban_root = tmp_path / "kanban_root"
        self.temp_dir = tmp_path / "temp_root"
        self.home = tmp_path / "home"
        self.stub_dir = tmp_path / "stub"
        for d in (self.kanban_root, self.temp_dir, self.home, self.stub_dir):
            d.mkdir()
        if workers is not None:
            (self.kanban_root / "kanban.cfg").write_text(f"[testing]\nworkers = {workers}\n", encoding="utf-8")
        self.out_dir = self.temp_dir

    def env(self, **extra: str) -> dict:
        return build_scrubbed_env(
            home_dir=self.home,
            extra_path_dirs=[pathlib.Path(sys.executable).parent],
            extra_env={
                "PGAI_AGENT_KANBAN_ROOT_PATH": str(self.kanban_root),
                "KANBAN_ROOT": str(self.kanban_root),
                "PGAI_AGENT_KANBAN_TEMP_DIR": str(self.temp_dir),
                "STUB_DIR": str(self.stub_dir),
                "STUB_OUT_DIR": str(self.out_dir),
                **extra,
            },
        )

    def run(self, *args: str, timeout: int = 60, **extra: str) -> subprocess.CompletedProcess:
        return _run_owned(["bash", str(self.scripts / _ENTRY_POINT), *args], self.env(**extra), self.scripts, timeout)

    def run_under_bash_c(self, *args: str, timeout: int = 60, **extra: str) -> subprocess.CompletedProcess:
        """Run the entry point sourced from ``bash -c``. That shell drops a
        reaped background job from its job table at its next foreground
        wait, so a suite that exited before the entry point waited for it is
        no longer a job when ``wait -n`` runs."""
        argv = ["bash", "-c", '. "$0" "$@"', str(self.scripts / _ENTRY_POINT), *args]
        return _run_owned(argv, self.env(**extra), self.scripts, timeout)

    def marker(self, name: str) -> bool:
        return (self.stub_dir / name).exists()

    def argv(self, suite: str) -> list[str]:
        return (self.stub_dir / f"{suite}.argv").read_text(encoding="utf-8").splitlines()

    def recorded(self, suite: str, what: str) -> str:
        return (self.stub_dir / f"{suite}.{what}").read_text(encoding="utf-8").strip()

    def project_cfg(self, name: str, text: str) -> None:
        """Write a fixture install's projects/<name>/project.cfg."""
        project = self.kanban_root / "projects" / name
        project.mkdir(parents=True, exist_ok=True)
        (project / "project.cfg").write_text(text, encoding="utf-8")

    def level_record(self) -> str:
        return (self.out_dir / "integration.level").read_text(encoding="utf-8")


def _run_owned(argv: list[str], env: dict, cwd: pathlib.Path, timeout: int) -> subprocess.CompletedProcess:
    """Run *argv* in its own process group; on timeout kill the whole group
    (the entry point starts runners, which start their own children)."""
    proc = subprocess.Popen(
        argv,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
        cwd=str(cwd),
        start_new_session=True,
    )
    try:
        stdout, stderr = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
        proc.communicate()
        raise
    return subprocess.CompletedProcess(argv, proc.returncode, stdout, stderr)


def test_workers_three_starts_both_stub_runners_together_with_the_split_argv(tmp_path: pathlib.Path) -> None:
    tree = _StubTree(tmp_path, "3")

    result = tree.run(STUB_RENDEZVOUS="1")

    assert result.returncode == 0, _describe(result)
    assert tree.marker("unit.met_other") and tree.marker(
        "integration.met_other"
    ), "each suite must see the other start before it finishes\n" + _describe(result)
    assert tree.argv("unit") == ["--workers", "2", "--no-scratch-sweep"]
    assert tree.argv("integration") == ["--workers", "1", "--no-scratch-sweep"]
    assert "-- 3 workers in total" in result.stdout, _describe(result)


def test_workers_one_runs_unit_to_completion_before_integration_starts(tmp_path: pathlib.Path) -> None:
    tree = _StubTree(tmp_path, "1")

    result = tree.run()

    assert result.returncode == 0, _describe(result)
    assert not tree.marker("unit.saw_other_started"), "integration started before unit"
    assert tree.marker("integration.saw_other_done"), "integration started before unit finished"
    assert tree.argv("unit") == ["--workers", "1"]
    assert tree.argv("integration") == ["--workers", "1"]
    assert "one after the other" in result.stdout, _describe(result)


@pytest.mark.parametrize("workers", ["1", "3"])
def test_writes_one_line_exit_files_and_the_runner_output_as_logs(workers: str, tmp_path: pathlib.Path) -> None:
    tree = _StubTree(tmp_path, workers)
    for suite in _SUITES:
        (tree.out_dir / f"{suite}.exit").write_text("0\n", encoding="utf-8")

    result = tree.run(STUB_EXIT_integration="1")

    assert result.returncode == 1, _describe(result)
    assert (tree.out_dir / "unit.exit").read_text(encoding="utf-8") == "0\n"
    assert (tree.out_dir / "integration.exit").read_text(encoding="utf-8") == "1\n"
    for suite in _SUITES:
        assert not tree.marker(f"{suite}.saw_stale_exit"), f"the previous {suite}.exit was still in place"
        log = (tree.out_dir / f"{suite}.log").read_text(encoding="utf-8")
        assert f"{suite} stdout line" in log and f"{suite} stderr line" in log, log
    assert "Gated suites: unit exit 0, integration exit 1 -> exit 1" in result.stdout, _describe(result)
    assert "Last 20 lines of the integration log" in result.stdout, _describe(result)


@pytest.mark.parametrize(("unit_exit", "integration_exit", "expected"), [("2", "1", 2), ("0", "0", 0), ("1", "0", 1)])
def test_entry_point_exit_is_the_first_failing_suite(
    unit_exit: str, integration_exit: str, expected: int, tmp_path: pathlib.Path
) -> None:
    tree = _StubTree(tmp_path, "3")

    result = tree.run(STUB_EXIT_unit=unit_exit, STUB_EXIT_integration=integration_exit)

    assert result.returncode == expected, _describe(result)


@pytest.mark.parametrize("shell", ["file", "bash -c"])
@pytest.mark.parametrize(("unit_exit", "integration_exit", "expected"), [("0", "0", 0), ("0", "3", 3), ("2", "0", 2)])
def test_suites_that_exit_before_the_entry_point_waits_record_their_real_exit(
    unit_exit: str, integration_exit: str, expected: int, shell: str, tmp_path: pathlib.Path
) -> None:
    tree = _StubTree(tmp_path, "3")
    run = tree.run if shell == "file" else tree.run_under_bash_c

    result = run(STUB_EXIT_WHILE_STOPPED="1", STUB_EXIT_unit=unit_exit, STUB_EXIT_integration=integration_exit)

    assert tree.marker("both_exited_unwaited"), "both suites must exit before either is waited for\n" + _describe(
        result
    )
    assert result.returncode == expected, _describe(result)
    assert (tree.out_dir / "unit.exit").read_text(encoding="utf-8") == f"{unit_exit}\n", _describe(result)
    assert (tree.out_dir / "integration.exit").read_text(encoding="utf-8") == f"{integration_exit}\n", _describe(
        result
    )
    assert "unbound variable" not in result.stderr, _describe(result)


def test_out_dir_receives_the_exit_files_and_logs(tmp_path: pathlib.Path) -> None:
    tree = _StubTree(tmp_path, "2")
    tree.out_dir = tmp_path / "temp_root" / "tester"

    result = tree.run("--out-dir", str(tree.out_dir))

    assert result.returncode == 0, _describe(result)
    assert sorted(p.name for p in tree.out_dir.iterdir()) == [
        "integration.exit",
        "integration.level",
        "integration.log",
        "unit.exit",
        "unit.log",
    ]
    assert not (tree.temp_dir / "unit.exit").exists()


def test_coverage_passes_through_without_switching_the_gate(tmp_path: pathlib.Path) -> None:
    tree = _StubTree(tmp_path, "3")

    result = tree.run("--coverage")

    assert result.returncode == 0, _describe(result)
    for suite in _SUITES:
        assert "--coverage" in tree.argv(suite)
        assert tree.recorded(suite, "coverage_env") == "<unset>"
        assert tree.recorded(suite, "coverage_file") == str(tree.temp_dir / "coverage" / f"{suite}-data" / ".coverage")
        assert (tree.temp_dir / "coverage" / f"{suite}-data").is_dir()


def test_concurrent_green_run_sweeps_scratch_once_after_both_pass(tmp_path: pathlib.Path) -> None:
    tree = _StubTree(tmp_path, "3")
    scratch = tree.temp_dir / "tests" / "left-by-a-suite"
    scratch.mkdir(parents=True)

    result = tree.run()

    assert result.returncode == 0, _describe(result)
    assert not (tree.temp_dir / "tests").exists(), _describe(result)


@pytest.mark.parametrize(("workers", "fail"), [("3", "1"), ("1", "0")])
def test_scratch_is_kept_after_a_red_concurrent_run_and_left_to_the_runners_when_sequential(
    workers: str, fail: str, tmp_path: pathlib.Path
) -> None:
    tree = _StubTree(tmp_path, workers)
    scratch = tree.temp_dir / "tests" / "left-by-a-suite"
    scratch.mkdir(parents=True)

    result = tree.run(STUB_EXIT_integration=fail)

    assert result.returncode == int(fail), _describe(result)
    assert scratch.is_dir(), _describe(result)
    assert "Sweeping post-suite scratch" not in result.stdout, _describe(result)


def test_term_stops_both_runners_and_their_children(tmp_path: pathlib.Path) -> None:
    tree = _StubTree(tmp_path, "3")
    proc = subprocess.Popen(
        ["bash", str(tree.scripts / _ENTRY_POINT)],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=tree.env(STUB_HANG="1"),
        cwd=str(tree.scripts),
        start_new_session=True,
    )
    try:
        pid_files = [tree.stub_dir / f"{suite}.grandchild.pid" for suite in _SUITES]
        for _ in range(400):
            if all(p.exists() and p.read_text(encoding="utf-8").strip() for p in pid_files):
                break
            subprocess.run(["sleep", "0.05"], check=False)
        grandchildren = [int(p.read_text(encoding="utf-8")) for p in pid_files]
        proc.send_signal(signal.SIGTERM)
        stdout, stderr = proc.communicate(timeout=30)
    finally:
        if proc.poll() is None:
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
            proc.communicate()

    assert proc.returncode == 143, f"stdout:\n{stdout}\nstderr:\n{stderr}"
    for pid in grandchildren:
        for _ in range(100):
            if not pathlib.Path(f"/proc/{pid}").exists():
                break
            subprocess.run(["sleep", "0.05"], check=False)
        assert not pathlib.Path(f"/proc/{pid}").exists(), f"a runner's child (pid {pid}) outlived the entry point"


def test_planner_failure_falls_back_to_one_runner_after_the_other(tmp_path: pathlib.Path) -> None:
    tree = _StubTree(tmp_path, "3")
    (tree.scripts / "lib" / "gated_suites.py").write_text("import sys\nsys.exit(3)\n", encoding="utf-8")

    result = tree.run("--verbose")

    assert result.returncode == 0, _describe(result)
    assert "[gated-suites] the run planner" in result.stdout, _describe(result)
    assert tree.marker("integration.saw_other_done")
    assert tree.argv("unit") == ["--verbose"] and tree.argv("integration") == ["--verbose"]


def test_help_exits_zero_and_describes_every_flag(tmp_path: pathlib.Path) -> None:
    tree = _StubTree(tmp_path, "3")

    result = tree.run("--help")

    assert result.returncode == 0, _describe(result)
    for flag in (
        "--integration LEVEL",
        "off|standard|full",
        "PGAI_INTEGRATION_TESTS",
        "integration.level",
        "artifacts/integration-level.txt",
        "--coverage",
        "--verbose",
        "--reuse-if-green",
        "--out-dir DIR",
        "--help",
        "[testing] workers",
        "<suite>.exit",
        "<suite>.log",
        "--no-scratch-sweep",
        "COVERAGE_FILE",
        "PGAI_TESTING_COVERAGE=1",
    ):
        assert flag in result.stdout, f"--help does not mention {flag!r}\n" + _describe(result)
    assert not any(tree.stub_dir.iterdir()), "--help started a runner"


def test_help_names_each_suites_evidence_location_and_that_earlier_files_are_not_read(
    tmp_path: pathlib.Path,
) -> None:
    tree = _StubTree(tmp_path, "3")

    result = tree.run("--help")

    assert result.returncode == 0, _describe(result)
    help_text = " ".join(result.stdout.split())
    for text in (
        f"temp root (currently {tree.temp_dir})",
        "lint/findings-<suite>.json",
        "lint/*_<suite>.json",
        "coverage/<suite>.json",
        "files from earlier runs are never read",
    ):
        assert text in help_text, f"--help does not say {text!r}\n" + _describe(result)


@pytest.mark.parametrize("workers", ["1", "3"])
def test_run_prints_each_suites_evidence_location_before_and_after_it_runs(
    workers: str, tmp_path: pathlib.Path
) -> None:
    tree = _StubTree(tmp_path, workers)

    result = tree.run()

    assert result.returncode == 0, _describe(result)
    lines = result.stdout.splitlines()
    for suite in _SUITES:
        findings = f"{tree.temp_dir}/lint/findings-{suite}.json"
        coverage = f"{tree.temp_dir}/coverage/{suite}.json"
        announce = [i for i, ln in enumerate(lines) if ln.startswith(f"{suite}: this run's evidence:")]
        started = [i for i, ln in enumerate(lines) if ln.startswith(f"{suite}: started ")]
        assert (
            announce and started and announce[0] < started[0]
        ), f"the {suite} evidence location must print before the suite starts\n" + _describe(result)
        assert findings in lines[announce[0]] and coverage in lines[announce[0]], lines[announce[0]]
        assert "never read" in lines[announce[0]], lines[announce[0]]
        exited = [ln for ln in lines if ln.startswith(f"{suite}: exit 0;")]
        assert exited and findings in exited[0] and coverage in exited[0], _describe(result)


@pytest.mark.parametrize(
    ("args", "workers", "key"),
    [
        (["--files", "tests/unit/test_x.py"], "3", "run-gated-suites.unrecognized-argument"),
        (["--out-dir"], "3", "run-gated-suites.out-dir-missing"),
        ([], "3x", "config_loader.testing.invalid_workers"),
        (["--start", "--seconds", "5"], "3", "run-gated-suites.detached-usage"),
        (["--start", "--wait"], "3", "run-gated-suites.detached-usage"),
        (["--wait", "--coverage"], "3", "run-gated-suites.detached-usage"),
        (["--stop", "--out-dir", "/nowhere"], "3", "run-gated-suites.detached-usage"),
        (["--name", "gated-suites"], "3", "run-gated-suites.detached-usage"),
        (["--start", "--name"], "3", "run-gated-suites.detached-usage"),
        (["--start"], "3x", "config_loader.testing.invalid_workers"),
    ],
)
def test_refusals_start_no_suite(args: list[str], workers: str, key: str, tmp_path: pathlib.Path) -> None:
    tree = _StubTree(tmp_path, workers)

    result = tree.run(*args)

    assert result.returncode == 1, _describe(result)
    assert key in result.stderr, _describe(result)
    assert not any(tree.stub_dir.iterdir()), "a runner started despite the refusal"


def test_missing_runner_is_refused_before_either_suite_starts(tmp_path: pathlib.Path) -> None:
    tree = _StubTree(tmp_path, "3")
    (tree.scripts / "run-integration-tests.sh").unlink()

    result = tree.run()

    assert result.returncode == 1, _describe(result)
    assert "run-gated-suites.runner-missing" in result.stderr, _describe(result)
    assert not tree.marker("unit.started")


def _warnings(result: subprocess.CompletedProcess) -> list[str]:
    """The level warning lines a run printed (pp_integration_tests' and the
    entry point's own both say "is not one of" or "needs a level")."""
    return [
        line for line in result.stderr.splitlines() if "is not one of" in line or "needs a level after it" in line
    ]


@pytest.mark.parametrize(
    ("args", "env", "cfg", "level"),
    [
        ([], {"PGAI_INTEGRATION_TESTS": "full"}, "off", "full"),
        ([], {"PGAI_INTEGRATION_TESTS": "OFF"}, None, "off"),
        ([], {}, "off", "off"),
        ([], {}, "full", "full"),
        ([], {}, None, "standard"),
        (["--integration", "standard"], {"PGAI_INTEGRATION_TESTS": "off"}, "full", "standard"),
        (["--integration=off"], {"PGAI_INTEGRATION_TESTS": "full"}, "full", "off"),
        (["--integration", "full"], {}, "off", "full"),
    ],
)
def test_the_level_comes_from_the_flag_then_the_variable_then_the_project_cfg_then_standard(
    args: list[str], env: dict, cfg: str | None, level: str, tmp_path: pathlib.Path
) -> None:
    tree = _StubTree(tmp_path, "3")
    if cfg is not None:
        tree.project_cfg("demo", f"[testing]\nintegration_tests = {cfg}\n")

    result = tree.run(*args, PGAI_PROJECT_NAME="demo", STUB_COUNT="12", **env)

    assert result.returncode == 0, _describe(result)
    assert tree.level_record().split()[0] == level, _describe(result)
    assert f"Integration test level: {level} (from " in result.stdout, _describe(result)
    assert _warnings(result) == [], _describe(result)


def test_with_no_project_named_the_level_is_standard_and_silent(tmp_path: pathlib.Path) -> None:
    tree = _StubTree(tmp_path, "3")
    tree.project_cfg("demo", "[testing]\nintegration_tests = off\n")

    result = tree.run()

    assert result.returncode == 0, _describe(result)
    assert tree.level_record().split()[0] == "standard"
    assert "Integration test level: standard (from the default)." in result.stdout
    assert result.stderr == "", _describe(result)


@pytest.mark.parametrize(
    ("args", "env", "cfg"),
    [
        (["--integration", "fast"], {"PGAI_INTEGRATION_TESTS": "off"}, "off"),
        (["--integration"], {"PGAI_INTEGRATION_TESTS": "off"}, "off"),
        (["--integration", "--verbose"], {}, "off"),
        ([], {"PGAI_INTEGRATION_TESTS": "fast"}, "off"),
        ([], {}, "fast"),
    ],
)
def test_an_invalid_value_at_any_step_gives_one_warning_and_standard(
    args: list[str], env: dict, cfg: str, tmp_path: pathlib.Path
) -> None:
    tree = _StubTree(tmp_path, "3")
    tree.project_cfg("demo", f"[testing]\nintegration_tests = {cfg}\n")

    result = tree.run(*args, PGAI_PROJECT_NAME="demo", STUB_DESELECTED="4", **env)

    assert result.returncode == 0, _describe(result)
    assert len(_warnings(result)) == 1, _describe(result)
    assert tree.level_record() == "standard 4\n", _describe(result)
    if "--verbose" in args:
        assert "--verbose" in tree.argv("unit"), "the flag after a valueless --integration was swallowed"


def test_a_classifier_that_cannot_be_imported_gives_one_warning_and_standard(tmp_path: pathlib.Path) -> None:
    tree = _StubTree(tmp_path, "3")
    (tmp_path / "fixture" / "pgai_agent_kanban").unlink()

    result = tree.run("--integration", "off", STUB_DESELECTED="2")

    assert result.returncode == 0, _describe(result)
    warnings = [line for line in result.stderr.splitlines() if "integration test level" in line]
    assert len(warnings) == 1 and "reading standard" in warnings[0], _describe(result)
    assert tree.level_record() == "standard 2\n"


@pytest.mark.parametrize(("workers", "unit_exit"), [("3", "0"), ("3", "1"), ("1", "2")])
def test_level_off_starts_only_unit_with_the_whole_budget_and_records_the_full_count(
    workers: str, unit_exit: str, tmp_path: pathlib.Path
) -> None:
    tree = _StubTree(tmp_path, workers)
    (tree.out_dir / "integration.exit").write_text("1\n", encoding="utf-8")

    result = tree.run("--integration", "off", STUB_COUNT="412", STUB_EXIT_unit=unit_exit, STUB_EXIT_integration="1")

    assert result.returncode == int(unit_exit), _describe(result)
    assert tree.argv("unit") == ["--workers", workers]
    assert not tree.marker("integration.started"), "the integration suite started at level off"
    assert tree.recorded("integration", "count_argv").splitlines() == ["--count", "--full"]
    assert not (tree.out_dir / "integration.exit").exists(), "an integration.exit is left at level off"
    assert tree.level_record() == "off 412\n"
    assert "Integration tests: level off; not run (412 tests)." in result.stdout, _describe(result)
    assert f"Gated suites: unit exit {unit_exit} -> exit {unit_exit}" in result.stdout, _describe(result)


def test_level_off_with_no_count_records_unknown_and_keeps_the_exit(tmp_path: pathlib.Path) -> None:
    tree = _StubTree(tmp_path, "3")

    result = tree.run("--integration", "off")

    assert result.returncode == 0, _describe(result)
    assert tree.level_record() == "off unknown\n"
    assert "Integration tests: level off; not run (count unknown)." in result.stdout, _describe(result)
    assert "stub: no count" in (tree.out_dir / "integration.count.log").read_text(encoding="utf-8")


def test_level_standard_keeps_the_shares_and_records_the_deselected_count(tmp_path: pathlib.Path) -> None:
    tree = _StubTree(tmp_path, "3")

    result = tree.run(STUB_DESELECTED="69")

    assert result.returncode == 0, _describe(result)
    assert tree.argv("unit") == ["--workers", "2", "--no-scratch-sweep"]
    assert tree.argv("integration") == ["--workers", "1", "--no-scratch-sweep"]
    assert tree.recorded("integration", "deselected_file") == str(tree.out_dir / "integration.slow-deselected")
    assert tree.recorded("unit", "deselected_file") == "<unset>"
    assert tree.level_record() == "standard 69\n"
    assert (
        "Integration tests: level standard; 69 slow-tier tests not run "
        "(run-gated-suites.sh --integration full runs them)." in result.stdout
    ), _describe(result)


@pytest.mark.parametrize("workers", ["1", "3"])
def test_level_full_passes_full_and_records_zero(workers: str, tmp_path: pathlib.Path) -> None:
    tree = _StubTree(tmp_path, workers)

    result = tree.run("--integration", "full", STUB_DESELECTED="69", STUB_EXIT_integration="1")

    assert result.returncode == 1, _describe(result)
    assert tree.argv("integration")[-1] == "--full"
    assert "--full" not in tree.argv("unit")
    assert tree.recorded("integration", "deselected_file") == "<unset>"
    assert tree.level_record() == "full 0\n"
    assert "Integration tests: level full; all run." in result.stdout, _describe(result)


@pytest.mark.parametrize("level", ["off", "standard", "full"])
def test_the_level_line_prints_just_before_the_closing_summary_line(level: str, tmp_path: pathlib.Path) -> None:
    tree = _StubTree(tmp_path, "3")

    result = tree.run("--integration", level, STUB_COUNT="5", STUB_DESELECTED="5")

    lines = result.stdout.splitlines()
    assert lines[-1].startswith("Gated suites: unit exit 0"), _describe(result)
    assert lines[-2].startswith(f"Integration tests: level {level};"), _describe(result)


@pytest.mark.parametrize("level", ["off", "standard", "full"])
def test_the_record_also_lands_in_an_existing_task_folder(level: str, tmp_path: pathlib.Path) -> None:
    tree = _StubTree(tmp_path, "3")
    tasks = tmp_path / "tasks"
    (tasks / "TESTER-20990101-001-verify").mkdir(parents=True)

    result = tree.run(
        "--integration",
        level,
        PGAI_TASKS_DIR=str(tasks),
        PGAI_TASK_ID="TESTER-20990101-001-verify",
        STUB_COUNT="7",
        STUB_DESELECTED="7",
    )

    assert result.returncode == 0, _describe(result)
    task_record = tasks / "TESTER-20990101-001-verify" / "artifacts" / "integration-level.txt"
    assert task_record.read_text(encoding="utf-8") == tree.level_record() == f"{level} {0 if level == 'full' else 7}\n"


@pytest.mark.parametrize("task_id", ["TESTER-20990101-002-absent", "../escape", ""])
def test_no_task_record_is_written_without_an_existing_task_folder(task_id: str, tmp_path: pathlib.Path) -> None:
    tree = _StubTree(tmp_path, "3")
    tasks = tmp_path / "tasks"
    tasks.mkdir()

    result = tree.run(PGAI_TASKS_DIR=str(tasks), PGAI_TASK_ID=task_id)

    assert result.returncode == 0, _describe(result)
    assert (tree.out_dir / "integration.level").exists()
    assert not any(tmp_path.rglob("integration-level.txt")), _describe(result)


def test_planner_failure_at_level_off_still_runs_unit_alone(tmp_path: pathlib.Path) -> None:
    """The project.cfg level is read by pp_integration_tests, not the
    planner, so it survives a broken planner; the record falls back to an
    unknown count."""
    tree = _StubTree(tmp_path, "3")
    tree.project_cfg("demo", "[testing]\nintegration_tests = off\n")
    (tree.scripts / "lib" / "gated_suites.py").write_text("import sys\nsys.exit(3)\n", encoding="utf-8")

    result = tree.run(PGAI_PROJECT_NAME="demo", STUB_COUNT="9")

    assert result.returncode == 0, _describe(result)
    assert "running unit alone at integration level off" in result.stdout, _describe(result)
    assert tree.marker("unit.started") and not tree.marker("integration.started")
    assert tree.level_record() == "off unknown\n", _describe(result)


@pytest.mark.parametrize(
    ("level", "integration_argv"), [("full", ["--full", "--verbose"]), ("standard", ["--verbose"])]
)
def test_planner_failure_keeps_the_level_for_the_integration_child(
    level: str, integration_argv: list[str], tmp_path: pathlib.Path
) -> None:
    tree = _StubTree(tmp_path, "3")
    tree.project_cfg("demo", f"[testing]\nintegration_tests = {level}\n")
    (tree.scripts / "lib" / "gated_suites.py").write_text("import sys\nsys.exit(3)\n", encoding="utf-8")

    result = tree.run("--verbose", PGAI_PROJECT_NAME="demo", STUB_DESELECTED="3")

    assert result.returncode == 0, _describe(result)
    assert tree.argv("unit") == ["--verbose"]
    assert tree.argv("integration") == integration_argv
    deselected = tree.recorded("integration", "deselected_file")
    assert deselected == (str(tree.out_dir / "integration.slow-deselected") if level == "standard" else "<unset>")


# ---------------------------------------------------------------------------
# Start and wait: the real entry point and run-detached.sh over stand-in runners
# ---------------------------------------------------------------------------

_JOB = "gated-suites"
_DETACHED_MARK = "GATED_SUITES_DETACHED_TEST_MARK"
# Hang guard for the wait loop; no verdict depends on it.
_WAIT_LOOP_HANG_SECONDS = 120


@pytest.fixture
def detached_tree(tmp_path: pathlib.Path):
    """A _StubTree whose every process carries a marker unique to the test;
    teardown kills whatever still carries it."""
    require_procfs("run-gated-suites.sh --start")
    tree = _StubTree(tmp_path, "3")
    mark = uuid.uuid4().hex
    base_env = tree.env

    def _marked_env(**extra: str) -> dict:
        return base_env(**{_DETACHED_MARK: mark, **extra})

    tree.env = _marked_env
    tree.mark = mark
    yield tree
    reap_processes_carrying_env(_DETACHED_MARK, mark)


def _state_line(result: subprocess.CompletedProcess) -> str:
    """The first line of *result* that is the job's state line."""
    lines = [line for line in result.stdout.splitlines() if line.startswith(f"run {_JOB}: ")]
    assert lines, _describe(result)
    return lines[0]


def _exit_files(tree: _StubTree) -> list[str]:
    return sorted(p.name for p in tree.out_dir.glob("*.exit"))


def test_start_returns_while_the_run_goes_on_and_a_later_wait_reports_its_end(detached_tree: _StubTree) -> None:
    """The stand-in runners hold until a release file exists, so the run
    outlives the first bounded wait; stale exit files from an earlier run
    are gone as soon as --start returns."""
    tree = detached_tree
    release = tree.out_dir.parent / "release"
    for suite in _SUITES:
        (tree.out_dir / f"{suite}.exit").write_text("0\n", encoding="utf-8")

    started = tree.run("--start", "--coverage", STUB_HOLD_UNTIL=str(release), STUB_EXIT_integration="3")

    assert started.returncode == 0, _describe(started)
    assert _state_line(started).startswith(f"run {_JOB}: running "), _describe(started)
    assert "--wait -- repeat until the state line no longer reads running" in started.stdout, _describe(started)
    assert _exit_files(tree) == [], "--start left an earlier run's exit file in place"

    first = tree.run("--wait", "--seconds", "1")

    assert first.returncode == 0, _describe(first)
    assert _state_line(first).startswith(f"run {_JOB}: running "), _describe(first)
    assert _exit_files(tree) == [], "a wait that saw the run still going found an exit file"

    release.touch()
    deadline = time.monotonic() + _WAIT_LOOP_HANG_SECONDS
    final = tree.run("--wait", "--seconds", "30")
    while _state_line(final).startswith(f"run {_JOB}: running "):
        assert time.monotonic() < deadline, _describe(final)
        final = tree.run("--wait", "--seconds", "30")

    assert _state_line(final).startswith(f"run {_JOB}: finished exit=3 "), _describe(final)
    assert final.returncode == 3, _describe(final)
    assert (tree.out_dir / "unit.exit").read_text(encoding="utf-8") == "0\n"
    assert (tree.out_dir / "integration.exit").read_text(encoding="utf-8") == "3\n"
    for suite in _SUITES:
        assert "--coverage" in tree.argv(suite), tree.argv(suite)

    foreground = tree.run(STUB_EXIT_integration="3")

    assert foreground.returncode == 3, _describe(foreground)
    closing = foreground.stdout.splitlines()[-2:]
    assert closing[0].startswith("Integration tests: level standard"), _describe(foreground)
    assert closing[1] == "Gated suites: unit exit 0, integration exit 3 -> exit 3", _describe(foreground)
    assert final.stdout.splitlines()[-2:] == closing, _describe(final)


def test_start_passes_the_out_dir_and_a_named_job_is_waited_on_by_name(detached_tree: _StubTree) -> None:
    tree = detached_tree
    tree.out_dir = tree.temp_dir / "tester"

    started = tree.run("--start", "--name", "cert", "--out-dir", str(tree.out_dir))

    assert started.returncode == 0, _describe(started)
    assert "--wait --name cert" in started.stdout, _describe(started)
    deadline = time.monotonic() + _WAIT_LOOP_HANG_SECONDS
    final = tree.run("--wait", "--name", "cert", "--seconds", "30")
    while final.stdout.startswith("run cert: running "):
        assert time.monotonic() < deadline, _describe(final)
        final = tree.run("--wait", "--name", "cert", "--seconds", "30")

    assert final.stdout.startswith("run cert: finished exit=0 "), _describe(final)
    assert final.returncode == 0, _describe(final)
    assert _exit_files(tree) == ["integration.exit", "unit.exit"]
    assert not (tree.temp_dir / "unit.exit").exists()


def test_stop_leaves_no_runner_process(detached_tree: _StubTree) -> None:
    tree = detached_tree
    started = tree.run("--start", STUB_HANG="1")
    assert started.returncode == 0, _describe(started)
    pid_files = [tree.stub_dir / f"{suite}.grandchild.pid" for suite in _SUITES]
    for _ in range(400):
        if all(p.exists() and p.read_text(encoding="utf-8").strip() for p in pid_files):
            break
        subprocess.run(["sleep", "0.05"], check=False)
    grandchildren = [int(p.read_text(encoding="utf-8")) for p in pid_files]

    stopped = tree.run("--stop")

    assert stopped.returncode == 143, _describe(stopped)
    assert _state_line(stopped).startswith(f"run {_JOB}: stopped exit=143 "), _describe(stopped)
    for _ in range(200):
        if not processes_carrying_env(_DETACHED_MARK, tree.mark):
            break
        subprocess.run(["sleep", "0.05"], check=False)
    assert processes_carrying_env(_DETACHED_MARK, tree.mark) == [], "a process of the stopped run outlived --stop"
    for pid in grandchildren:
        assert not pathlib.Path(f"/proc/{pid}").exists(), f"a runner's child (pid {pid}) outlived --stop"
    assert _exit_files(tree) == [], "a stopped run wrote an exit file"


def test_a_second_start_of_a_running_name_is_refused_and_keeps_its_files(detached_tree: _StubTree) -> None:
    tree = detached_tree
    release = tree.out_dir.parent / "release"
    started = tree.run("--start", STUB_HOLD_UNTIL=str(release))
    assert started.returncode == 0, _describe(started)
    for _ in range(400):
        if (tree.out_dir / "unit.log").exists():
            break
        subprocess.run(["sleep", "0.05"], check=False)

    again = tree.run("--start")

    assert again.returncode == 65, _describe(again)
    assert (tree.out_dir / "unit.log").exists(), "a refused --start removed the running job's log"
    release.touch()


def test_start_without_the_detached_runner_is_refused_and_starts_nothing(detached_tree: _StubTree) -> None:
    tree = detached_tree
    (tree.scripts / _DETACHED_RUNNER).unlink()

    for form in ("--start", "--wait", "--stop"):
        result = tree.run(form)

        assert result.returncode == 1, _describe(result)
        assert "run-gated-suites.detached-runner-missing" in result.stderr, _describe(result)
    assert not any(tree.stub_dir.iterdir()), "a runner started without the detached runner"


def test_help_names_the_start_and_wait_form(tmp_path: pathlib.Path) -> None:
    tree = _StubTree(tmp_path, "3")

    result = tree.run("--help")

    assert result.returncode == 0, _describe(result)
    help_text = " ".join(result.stdout.split())
    for text in (
        "--start [--name N]",
        "--wait [--name N] [--seconds S]",
        "--stop [--name N]",
        "returns while the suites run",
        "no <suite>.exit early",
        "Repeat --wait until the state line no longer reads running",
        "detached_wait_seconds",
    ):
        assert text in help_text, f"--help does not say {text!r}\n" + _describe(result)


# ---------------------------------------------------------------------------
# The real entry point over the real runners, against fixture suites
# ---------------------------------------------------------------------------

_PASSING_TEST = "def test_fixture_passes():\n    assert True\n"
_FAILING_TEST = "def test_fixture_integration_fails():\n    assert False, 'integration fixture failure'\n"


def _both_runner_fixture(tmp_path: pathlib.Path, *, integration_fails: bool) -> pathlib.Path:
    """One fixture tree holding the real entry point, both real runners and
    the real lib/, plus a one-test suite per runner."""
    team = _build_fixture(tmp_path, "run-unit-tests.sh")
    scripts = team / "scripts"
    shutil.copy2(_SCRIPTS_DIR / "run-integration-tests.sh", scripts / "run-integration-tests.sh")
    shutil.copy2(_SCRIPTS_DIR / _ENTRY_POINT, scripts / _ENTRY_POINT)
    shutil.copy2(_PYPROJECT, team / "pyproject.toml")
    (team / "tests" / "unit" / "test_other.py").unlink()
    _write_logging_stub(scripts / "lint_echo_pipe_grep_q.py", "lint_echo_pipe_grep_q.py")
    integration = team / "tests" / "integration"
    integration.mkdir(parents=True)
    (integration / "test_fixture_integration.py").write_text(
        _FAILING_TEST if integration_fails else _PASSING_TEST, encoding="utf-8"
    )
    return team


class _RealSandbox:
    def __init__(self, tmp_path: pathlib.Path, name: str, workers: str) -> None:
        base = tmp_path / name
        self.kanban_root = base / "kanban_root"
        self.temp_dir = base / "temp_root"
        self.home = base / "home"
        self.gate_log = base / "gate.log"
        for d in (self.kanban_root, self.temp_dir, self.home):
            d.mkdir(parents=True)
        self.gate_log.touch()
        (self.kanban_root / "kanban.cfg").write_text(f"[testing]\nworkers = {workers}\n", encoding="utf-8")

    def run(self, team: pathlib.Path, script: str, *args: str) -> subprocess.CompletedProcess:
        env = build_scrubbed_env(
            home_dir=self.home,
            extra_path_dirs=[pathlib.Path(sys.executable).parent],
            extra_env={
                "PGAI_AGENT_KANBAN_ROOT_PATH": str(self.kanban_root),
                "KANBAN_ROOT": str(self.kanban_root),
                "PGAI_AGENT_KANBAN_TEMP_DIR": str(self.temp_dir),
                "GATE_LOG": str(self.gate_log),
            },
        )
        return _run_owned(["bash", str(team / "scripts" / script), *args], env, team.parent, 300)

    def findings(self, suite: str) -> dict:
        return json.loads((self.temp_dir / "lint" / f"findings-{suite}.json").read_text(encoding="utf-8"))

    def gates_run(self) -> list[str]:
        """Every pre-flight stand-in that ran, one name per run, in the order they logged."""
        return [line for line in self.gate_log.read_text(encoding="utf-8").splitlines() if line]


def _shape(document: dict) -> tuple:
    """What a findings file says, without the per-run values (timestamps,
    run tokens, paths under a sandbox)."""
    findings = document.get("findings") or []
    return (
        sorted(document),
        document.get("runner"),
        sorted((f.get("lint"), f.get("severity")) for f in findings if isinstance(f, dict)),
    )


@pytest.mark.serial
def test_real_runners_write_the_same_evidence_through_the_entry_point(tmp_path: pathlib.Path) -> None:
    """Runs both suites at once (workers = 2: one worker each, no xdist),
    hence the serial mark. The separate runners, run in a second sandbox
    against the same fixture tree, are the reference."""
    team = _both_runner_fixture(tmp_path, integration_fails=False)
    via_entry = _RealSandbox(tmp_path, "entry", "2")
    separate = _RealSandbox(tmp_path, "separate", "2")

    result = via_entry.run(team, _ENTRY_POINT)
    reference = {suite: separate.run(team, _RUNNERS[suite]) for suite in _SUITES}

    assert result.returncode == 0, _describe(result)
    assert "running unit (--workers 1) and integration (--workers 1) at the same time" in result.stdout
    for suite in _SUITES:
        assert reference[suite].returncode == 0, _describe(reference[suite])
        exit_file = via_entry.temp_dir / f"{suite}.exit"
        assert exit_file.read_text(encoding="utf-8") == "0\n"
        assert _shape(via_entry.findings(suite)) == _shape(separate.findings(suite))
        log = (via_entry.temp_dir / f"{suite}.log").read_text(encoding="utf-8")
        findings_line = f"[gated-runner] findings file written: {via_entry.temp_dir}/lint/findings-{suite}.json"
        assert findings_line in log, log
        assert "Replay this exact run:" in log, log
        assert "Worker budget: 1 for this run (--workers 1; [testing] workers = 2)." in log, log
        assert "left to the caller (--no-scratch-sweep)" in log, log
        # The separate run's own stdout carries the same runner lines.
        assert f"findings file written: {separate.temp_dir}/lint/findings-{suite}.json" in reference[suite].stdout

    # Each pre-flight command ran once through the entry point, but the two fatal gates both runners need
    # before their own pytest; the runners on their own ran their full lists, the shared lints in both.
    via_entry_ran = collections.Counter(via_entry.gates_run())
    separate_ran = collections.Counter(separate.gates_run())
    assert {name: n for name, n in via_entry_ran.items() if n > 1} == {
        "check_breakage_class.py": 2,
        "lint_container_engine_free.py": 2,
    }, via_entry_ran
    assert set(via_entry_ran) == set(separate_ran)
    assert not via_entry_ran - separate_ran, via_entry_ran
    run_once_instead_of_twice = separate_ran - via_entry_ran
    assert set(run_once_instead_of_twice.values()) == {1}, run_once_instead_of_twice
    assert len(run_once_instead_of_twice) == len(suites.SHARED_PREFLIGHT_LINTS), run_once_instead_of_twice
    integration_log = (via_entry.temp_dir / "integration.log").read_text(encoding="utf-8")
    assert integration_log.count(": skipped -- another runner of this gated run runs it") == len(
        suites.SHARED_PREFLIGHT_LINTS
    ), integration_log


@pytest.mark.serial
def test_a_failing_shared_lint_is_a_finding_of_the_unit_run_through_the_entry_point(tmp_path: pathlib.Path) -> None:
    """Runs both suites at once (workers = 2), hence the serial mark. The
    hygiene lint is shared, so through the entry point only unit runs it."""
    team = _both_runner_fixture(tmp_path, integration_fails=False)
    _write_logging_stub(team / "scripts" / "lint_hygiene.py", "lint_hygiene.py", exit_code=1)
    sandbox = _RealSandbox(tmp_path, "entry", "2")

    result = sandbox.run(team, _ENTRY_POINT)

    assert result.returncode == 0, _describe(result)
    assert sandbox.gates_run().count("lint_hygiene.py") == 1, sandbox.gates_run()
    unit_lints = [finding.get("lint") for finding in sandbox.findings("unit")["findings"]]
    integration_lints = [finding.get("lint") for finding in sandbox.findings("integration")["findings"]]
    assert "hygiene" in unit_lints, unit_lints
    assert "hygiene" not in integration_lints, integration_lints


@pytest.mark.serial
def test_one_failing_integration_test_gives_integration_one_unit_zero_and_a_nonzero_run(
    tmp_path: pathlib.Path,
) -> None:
    """Runs both suites at once (workers = 2), hence the serial mark."""
    team = _both_runner_fixture(tmp_path, integration_fails=True)
    sandbox = _RealSandbox(tmp_path, "entry", "2")

    result = sandbox.run(team, _ENTRY_POINT)

    assert result.returncode != 0, _describe(result)
    assert (sandbox.temp_dir / "unit.exit").read_text(encoding="utf-8") == "0\n"
    assert (sandbox.temp_dir / "integration.exit").read_text(encoding="utf-8") == "1\n"
    assert "Gated suites: unit exit 0, integration exit 1 -> exit 1" in result.stdout, _describe(result)
    integration_log = (sandbox.temp_dir / "integration.log").read_text(encoding="utf-8")
    assert "test_fixture_integration_fails" in integration_log, integration_log
    for suite in _SUITES:
        assert sandbox.findings(suite)["runner"] == _RUNNERS[suite]


def test_level_off_through_the_real_runners_runs_unit_and_counts_the_integration_suite(
    tmp_path: pathlib.Path,
) -> None:
    """workers = 1, so the unit run is single-process; the integration
    runner only collects, for its --count --full. The level classifier's
    package (pgai_agent_kanban/lib) is linked into the fixture tree."""
    team = _both_runner_fixture(tmp_path, integration_fails=True)
    (team / "pgai_agent_kanban" / "lib").symlink_to(_TEAM_DIR / "pgai_agent_kanban" / "lib")
    sandbox = _RealSandbox(tmp_path, "entry", "1")

    result = sandbox.run(team, _ENTRY_POINT, "--integration", "off")

    assert result.returncode == 0, _describe(result)
    assert (sandbox.temp_dir / "unit.exit").read_text(encoding="utf-8") == "0\n"
    assert not (sandbox.temp_dir / "integration.exit").exists()
    assert (sandbox.temp_dir / "integration.level").read_text(encoding="utf-8") == "off 1\n", _describe(result)
    assert "Integration tests: level off; not run (1 tests)." in result.stdout, _describe(result)


def test_real_runner_caps_a_workers_flag_above_the_configured_budget(tmp_path: pathlib.Path) -> None:
    """The guard: --workers can never raise the budget. workers = 1 is
    configured, --workers 5 is asked for, and the run stays single-process."""
    team = _both_runner_fixture(tmp_path, integration_fails=False)
    sandbox = _RealSandbox(tmp_path, "runner", "1")

    result = sandbox.run(team, "run-unit-tests.sh", "--workers", "5")

    assert result.returncode == 0, _describe(result)
    assert "--workers 5 is above [testing] workers = 1; this run uses 1" in result.stdout, _describe(result)
    replays = [line for line in result.stdout.splitlines() if line.startswith("Replay this exact run: ")]
    assert len(replays) == 1 and not re.search(r"\s-n\s", replays[0]), replays


@pytest.mark.parametrize("runner_name", ["run-unit-tests.sh", "run-integration-tests.sh"])
def test_real_runner_refuses_a_non_numeric_workers_flag(runner_name: str, tmp_path: pathlib.Path) -> None:
    team = _both_runner_fixture(tmp_path, integration_fails=False)
    sandbox = _RealSandbox(tmp_path, "runner", "3")

    result = sandbox.run(team, runner_name, "--workers", "two")

    assert result.returncode == 1, _describe(result)
    suite = runner_name.removeprefix("run-").removesuffix("-tests.sh")
    assert f"run-{suite}-tests.workers-flag-invalid" in result.stderr, _describe(result)
    assert "Replay this exact run:" not in result.stdout, "pytest must not start on a refused --workers"


@pytest.mark.parametrize("runner_name", ["run-unit-tests.sh", "run-integration-tests.sh"])
def test_real_runner_help_documents_the_workers_and_scratch_sweep_flags(
    runner_name: str, tmp_path: pathlib.Path
) -> None:
    team = _both_runner_fixture(tmp_path, integration_fails=False)
    sandbox = _RealSandbox(tmp_path, "runner", "3")

    result = sandbox.run(team, runner_name, "--help")

    assert result.returncode == 0, _describe(result)
    for text in ("--workers N", "never", "--no-scratch-sweep", "run-gated-suites.sh"):
        assert text in result.stdout, f"--help does not mention {text!r}\n" + _describe(result)
