"""Tests of pgai_agent_kanban/deep_verify/freshness.py: which latest record lets a version be promoted."""

from __future__ import annotations

import datetime

import pytest

from pgai_agent_kanban.deep_verify.freshness import FreshnessDecision, evaluate_freshness
from pgai_agent_kanban.deep_verify.ledger import VALID_VERDICTS

SEVEN_DAYS = datetime.timedelta(days=7)


@pytest.fixture
def decide(fixed_clock):
    """The decision on promoting v1.2.3 with a latest record of this verdict, age and version."""

    def decide(
        verdict: str = "passed", age: datetime.timedelta = SEVEN_DAYS, version: str = "v1.2.3"
    ) -> FreshnessDecision:
        record = {"timestamp": (fixed_clock.now - age).isoformat(), "version": version, "verdict": verdict}
        return evaluate_freshness(target_version="v1.2.3", record=record, now=fixed_clock.now)

    return decide


@pytest.mark.rule("TEST-25")
@pytest.mark.parametrize("verdict", ["passed", "built"])
def test_a_green_record_of_the_exact_version_seven_days_old_is_fresh(decide, verdict):
    assert decide(verdict).result == "fresh"


@pytest.mark.rule("TEST-25")
def test_no_other_verdict_is_fresh_however_recent_the_run(decide):
    others = set(VALID_VERDICTS) - {"passed", "built"}
    assert {"partial", "timed-out"} <= others
    # The policy names each refusal after its verdict.
    results = {verdict: decide(verdict, age=datetime.timedelta(0)).result for verdict in others}
    assert results == {verdict: verdict.replace("-", "_") for verdict in others}


@pytest.mark.rule("TEST-25")
@pytest.mark.parametrize(
    "record",
    [
        pytest.param({"age": datetime.timedelta(days=8)}, id="eight-days-old"),
        pytest.param({"age": SEVEN_DAYS + datetime.timedelta(seconds=1)}, id="just-over-seven-days-old"),
        pytest.param({"version": "v1.2.30"}, id="another-version"),
    ],
)
def test_a_passed_record_too_old_or_of_another_version_is_stale(decide, record):
    decision = decide(**record)
    assert decision.result == "stale"
    assert len(decision.reasons) == 1


@pytest.mark.rule("TEST-25")
def test_a_project_with_no_record_is_not_fresh(fixed_clock):
    assert evaluate_freshness(target_version="v1.2.3", record=None, now=fixed_clock.now).result == "never_run"
