"""Tests of pm-agent/lib/acceptance_policy.py: which tests a worker ticket is told to run."""

from __future__ import annotations

import pytest
from tests.fixtures.plan_lane import (
    Lane,
    Ticket,
    lane as lane,  # the fixture
    pm_materialize,
    release_plan,
    work,
)

UNIT = "bash team/scripts/run-unit-tests.sh"
INTEGRATION = "bash team/scripts/run-integration-tests.sh"
RUNNERS = (
    "[testing]",
    f"targeted_test_command = {UNIT} --files {{files}} && {INTEGRATION} --files {{files}}",
    f"pre_merge_command = {UNIT} --pre-merge",
)
# The texts pm-agent/README.md gives for these two commands.
TARGETED = (
    f"`{UNIT} --files <the test files this ticket adds or changes>` "
    "(and the integration runner the same way, if integration tests were touched) exits 0."
)
PRE_MERGE = f"`{UNIT} --pre-merge` exits 0 before merging."
TARGETED_CONSTRAINT = (
    "Run only the tests for the files you changed using `--files`. "
    "The full gated suites run once per RC in the TESTER task."
)


def listed(ticket: Ticket, heading: str) -> list[str]:
    """The entries of one of the ticket's lists, without bullet and checkbox."""
    lines = ticket.section(heading).splitlines()
    return [line.removeprefix("- ").removeprefix("[ ] ") for line in lines if line.startswith("- ")]


def apply_policy(
    criteria: list[str],
    constraints: list[str] | None = None,
    *,
    targeted: str = "",
    pre_merge: str = "",
):
    """One CODER ticket's lists after the policy of a project that names these commands."""
    config = pm_materialize.RunnerConfig(targeted_command=targeted, pre_merge_command=pre_merge)
    return pm_materialize.apply_acceptance_policy("CODER", criteria, constraints or [], runner_config=config)


@pytest.mark.rule("PM-08")
@pytest.mark.parametrize("role", ["CODER", "WRITER"])
def test_a_worker_ticket_asks_for_its_own_tests_and_the_pre_merge_check(lane: Lane, role: str):
    lane.configure(*RUNNERS)
    asked = f"`{UNIT}` exits 0."
    ticket = lane.materialize(
        release_plan(
            work(
                1,
                "add-login",
                role=role,
                acceptance_criteria=["It works.", asked],
                constraints=["Keep the old page."],
                notes="See the sketch.",
            )
        )
    )["add-login"]
    assert listed(ticket, "Acceptance Criteria") == ["It works.", TARGETED, PRE_MERGE]
    assert listed(ticket, "Constraints") == ["Keep the old page.", TARGETED_CONSTRAINT]
    notes = ticket.section("Notes")
    assert "See the sketch." in notes
    assert asked in notes


@pytest.mark.rule("PM-08")
def test_a_project_that_names_no_command_gets_its_criteria_as_written(lane: Lane):
    criteria = ["It works.", f"`{UNIT}` exits 0."]
    task = work(
        1,
        "add-login",
        acceptance_criteria=criteria,
        constraints=["Keep the old page."],
        notes="A note.",
    )
    ticket = lane.materialize(release_plan(task))["add-login"]
    assert listed(ticket, "Acceptance Criteria") == criteria
    assert listed(ticket, "Constraints") == ["Keep the old page."]
    assert ticket.section("Notes") == "A note."


@pytest.mark.rule("PM-08")
def test_the_tickets_the_materializer_adds_carry_no_policy_text(lane: Lane):
    lane.configure(
        "[testing]",
        "targeted_test_command = ./quick {files}",
        "pre_merge_command = ./whole-tree",
    )
    tickets = lane.materialize(release_plan(work(1, "add-login")))
    assert "./quick" in tickets.pop("add-login").readme
    assert len(tickets) >= 3
    assert [slug for slug, ticket in tickets.items() if "./quick" in ticket.readme or "./whole" in ticket.readme] == []


@pytest.mark.rule("PM-08")
@pytest.mark.parametrize(
    ("criteria", "expected"),
    [
        pytest.param(
            [
                f"{UNIT} --pre-merge passes before the merge.",
                "It works.",
                f"`{UNIT} --pre-merge` exits 0.",
            ],
            ["It works.", PRE_MERGE],
            id="the pre-merge check appears once, last",
        ),
        pytest.param(
            [f"`{UNIT} --pre-merge --base=x` exits 0."],
            [
                f"`{UNIT} --files <the test files this ticket adds or changes>` exits 0.",
                PRE_MERGE,
            ],
            id="a further option makes it another run",
        ),
        pytest.param(
            [f"`{UNIT} --pre-merge --base x` exits 0."],
            [f"`{UNIT} --pre-merge --base x` exits 0.", PRE_MERGE],
            id="a further option with its value apart is left as written",
        ),
        pytest.param(
            [f"`{UNIT} --files tests/unit/test_login.py` exits 0."],
            [f"`{UNIT} --files tests/unit/test_login.py` exits 0.", PRE_MERGE],
            id="a targeted run stays as written",
        ),
        pytest.param(
            [f"`{UNIT}` exits 0.", f"Run `{UNIT}`; it passes."],
            [
                f"`{UNIT} --files <the test files this ticket adds or changes>` exits 0.",
                PRE_MERGE,
            ],
            id="two full runs become one line",
        ),
    ],
)
def test_the_runner_criteria_of_a_ticket(criteria: list[str], expected: list[str]):
    result = apply_policy(criteria, targeted=f"{UNIT} --files {{files}}", pre_merge=f"{UNIT} --pre-merge")
    assert result.acceptance_criteria == expected


@pytest.mark.rule("PM-08")
def test_a_command_ending_in_the_word_test_replaces_only_the_criterion_that_runs_it():
    prose = ["A test covers the new field.", "Every test names its file."]
    result = apply_policy([*prose, "`npm test` exits 0."], targeted="npm test {files}")
    assert result.acceptance_criteria == [
        *prose,
        "`npm test <the test files this ticket adds or changes>` exits 0.",
    ]


@pytest.mark.rule("PM-08")
def test_the_test_files_stand_where_the_command_marks_them():
    result = apply_policy(["`bin/check.sh` exits 0."], targeted="bin/check.sh --only {files} --fast")
    assert result.acceptance_criteria == [
        "`bin/check.sh --only <the test files this ticket adds or changes> --fast` exits 0."
    ]


@pytest.mark.rule("PM-08")
def test_a_constraint_that_asks_for_a_full_run_becomes_the_targeted_one_and_a_ban_stays():
    ban = f"Do not run `{UNIT}`."
    result = apply_policy([], [ban, f"Run `{UNIT}`."], targeted=f"{UNIT} --files {{files}}")
    assert result.constraints == [ban, TARGETED_CONSTRAINT]
