"""Tests of scripts/lib/gated_runner_lanes.py: which pytest runs a gated run starts, and whether they measure coverage."""

from __future__ import annotations

import pytest
from _pytest.mark.expression import Expression

from scripts.lib import gated_runner_lanes as lanes

DEFAULT_SELECTION = "not quarantine and not slow"
ARGV = ["-p", "no:randomly", "tests/unit/", "-m", DEFAULT_SELECTION]


def _plan(argv=ARGV, **options) -> lanes.LanePlan:
    return lanes.plan_lanes(argv, **{"suite": "unit", "workers": 3, "xdist_available": True, **options})


def _workers(argv: list[str]) -> int:
    """The pytest-xdist workers *argv* asks for; 0 for a single process."""
    return int(argv[argv.index("-n") + 1]) if "-n" in argv else 0


def _selects(argv: list[str], *marks: str) -> bool:
    """Whether pytest, given *argv*, runs a test carrying *marks*."""
    return Expression.compile(argv[argv.index("-m") + 1]).evaluate(lambda name, /, **_: name in marks)


@pytest.mark.rule("TEST-05")
@pytest.mark.parametrize(
    ("configured", "requested", "budget"),
    [
        pytest.param(3, None, 3, id="configured"),
        pytest.param(3, 2, 2, id="lowered"),
        pytest.param(3, 8, 3, id="never-raised"),
    ],
)
def test_the_parallel_lane_uses_the_budget_and_the_serial_lane_one_process(configured, requested, budget):
    plan = _plan(workers=configured, requested_workers=requested)
    assert [_workers(lane.argv) for lane in plan.lanes] == [budget, 0]


@pytest.mark.rule("TEST-05")
@pytest.mark.parametrize(
    ("marks", "runs_in"),
    [
        pytest.param((), [True, False], id="unmarked-in-the-parallel-lane"),
        pytest.param(("serial",), [False, True], id="serial-afterwards"),
        pytest.param(("quarantine",), [False, False], id="quarantined-in-neither"),
    ],
)
def test_each_test_runs_in_the_lane_its_marks_say(marks, runs_in):
    assert [_selects(lane.argv, *marks) for lane in _plan().lanes] == runs_in


@pytest.mark.rule("TEST-05")
@pytest.mark.parametrize(
    "options",
    [
        pytest.param({"workers": 1}, id="one-worker"),
        pytest.param({"targeted": True}, id="files"),
    ],
)
def test_a_run_with_nothing_to_share_out_is_one_process_with_the_selection_unchanged(options):
    (lane,) = _plan(**options).lanes
    assert _workers(lane.argv) == 0
    assert lane.argv == ARGV


@pytest.mark.rule("TEST-05")
def test_a_missing_pytest_xdist_gives_one_process_and_one_line_saying_so():
    plan = _plan(xdist_available=False)
    (lane,) = plan.lanes
    assert lane.argv == ARGV
    assert len([line for line in [*plan.say, *plan.warn] if "pytest-xdist" in line]) == 1


@pytest.mark.rule("TEST-08")
@pytest.mark.parametrize(
    ("flags", "environ", "measured"),
    [
        pytest.param(["--coverage-config", "true"], {}, True, id="config"),
        pytest.param([], {"PGAI_TESTING_COVERAGE": "1"}, True, id="operator-switch"),
        pytest.param([], {"PGAI_TESTING_COVERAGE": "1", "PGAI_AGENT_WAKE_ACTIVE": "1"}, False, id="switch-in-a-wake"),
        pytest.param([], {}, False, id="neither"),
    ],
)
def test_coverage_is_measured_only_when_config_or_the_operator_allows_it(monkeypatch, capsys, flags, environ, measured):
    for name in ("PGAI_TESTING_COVERAGE", "PGAI_AGENT_WAKE_ACTIVE"):
        monkeypatch.delenv(name, raising=False)
    for name, value in environ.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(lanes, "module_importable", lambda name: True)
    options = ["--suite", "unit", "--coverage-requested", "--coverage-dir", "cov", *flags]
    assert lanes.main(["plan", *options, "--", *ARGV]) == 0
    records = capsys.readouterr().out.split("\0")
    assert any(record.startswith("--cov") for record in records) is measured


@pytest.mark.rule("TEST-08")
def test_config_alone_measures_no_coverage(capsys):
    assert lanes.main(["plan", "--suite", "unit", "--coverage-config", "true", "--", *ARGV]) == 0
    assert "--cov" not in capsys.readouterr().out


@pytest.mark.rule("TEST-08")
def test_a_missing_pytest_cov_leaves_the_run_without_coverage():
    allowed = lanes.CoverageDecision(enabled=True)
    plan = _plan(coverage=allowed, coverage_dir="cov", pytest_cov_available=False)
    assert [arg for lane in plan.lanes for arg in lane.argv if arg.startswith("--cov")] == []
    assert plan.coverage_dir is None
