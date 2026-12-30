"""Tests of pgai_agent_kanban/deep_verify/classify.py: what a cold-build lane run becomes in a deep-verify run."""

from __future__ import annotations

import pytest

from pgai_agent_kanban.deep_verify.classify import classify_cold_build_result, cold_lane_result_lines
from pgai_agent_kanban.deep_verify.hook_result import HookResult, classify_hook_run
from tests.fixtures import deep_verify_lane_output as lane

ONE_PAIR_BUILT = "[cold-build] [docker] [debian] Image built successfully: pgai-kanban-cold:docker-debian\n"
PYTEST_MISSING = "FAIL: pytest is not installed in this Python environment.\n"


def _deep_verify(lane_exit: int, lane_output: str) -> HookResult:
    """The deep-verify result of a hook that ran the lane and printed its result lines."""
    lines = cold_lane_result_lines(lane_exit, lane_output, "/logs/lane.log")
    return classify_hook_run(exit_code=0, timed_out=False, output="\n".join(lines))


@pytest.mark.rule("TEST-12")
@pytest.mark.parametrize(
    ("lane_exit", "lane_output"),
    [
        pytest.param(0, lane.ENGINE_UNAVAILABLE_ALL_SKIPPED_OUTPUT, id="every-pair-skipped"),
        pytest.param(2, PYTEST_MISSING, id="pytest-missing"),
    ],
)
def test_a_lane_that_built_nothing_is_no_build_failure(lane_exit, lane_output):
    result = _deep_verify(lane_exit, lane_output)
    assert (result.verdict, result.failed_checks) == ("partial", [])
    assert classify_cold_build_result(lane_exit, lane_output).verdict == "could-not-attempt"


@pytest.mark.rule("PROJ-12")
@pytest.mark.parametrize(
    ("lane_exit", "lane_output", "verdict", "failed_checks"),
    [
        pytest.param(0, lane.ENGINE_UNAVAILABLE_OTHER_TESTS_PASSED_OUTPUT, "partial", [], id="engine-stopped"),
        pytest.param(1, lane.ONE_PAIR_FAILED_OUTPUT, "failed", ["cold-build/podman/rocky9"], id="one-build-fails"),
        pytest.param(0, lane.REGISTRY_UNREACHABLE_OUTPUT, "partial", [], id="one-base-image-unreachable"),
    ],
)
def test_a_lane_that_did_not_build_every_flavor_is_not_passed(lane_exit, lane_output, verdict, failed_checks):
    result = _deep_verify(lane_exit, lane_output)
    assert (result.verdict, result.failed_check_names) == (verdict, failed_checks)


@pytest.mark.rule("PROJ-12")
@pytest.mark.parametrize(
    ("lane_exit", "lane_output"),
    [
        pytest.param(1, ONE_PAIR_BUILT + "Cold-build lane FAILED (exit code: 1)\n", id="failure-names-no-test"),
        pytest.param(137, ONE_PAIR_BUILT, id="lane-killed-after-one-build"),
    ],
)
def test_a_lane_that_stopped_without_naming_a_cause_is_not_passed(lane_exit, lane_output):
    assert _deep_verify(lane_exit, lane_output).verdict in ("failed", "partial")
