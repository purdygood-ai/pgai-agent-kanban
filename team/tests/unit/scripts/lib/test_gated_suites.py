"""Tests of scripts/lib/gated_suites.py: how one worker budget is split between the two gated suites."""

from __future__ import annotations

import pytest

from scripts.lib import gated_suites


def _workers(plan) -> dict[str, int]:
    """The worker count each suite of *plan* is started with, in start order."""
    return {run.suite: int(run.argv[run.argv.index("--workers") + 1]) for run in plan.runs}


@pytest.mark.rule("TEST-05")
def test_two_suites_that_run_together_share_one_worker_budget():
    plan = gated_suites.plan_suites(5)

    assert plan.mode == gated_suites.CONCURRENT
    workers = _workers(plan)
    assert list(workers) == ["unit", "integration"]
    assert min(workers.values()) >= 1
    assert sum(workers.values()) == 5


@pytest.mark.rule("TEST-05")
def test_a_budget_of_one_worker_runs_the_suites_one_after_the_other():
    plan = gated_suites.plan_suites(1)

    assert plan.mode == gated_suites.SEQUENTIAL
    assert _workers(plan) == {"unit": 1, "integration": 1}
