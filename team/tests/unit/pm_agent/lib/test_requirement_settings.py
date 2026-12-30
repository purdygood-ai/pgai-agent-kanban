"""Tests of pm-agent/lib/requirement_settings.py: which side decides a setting a plan and its requirement state."""

from __future__ import annotations

import pytest
from tests.fixtures.plan_lane import (
    Lane,
    lane as lane,  # the fixture
    pm_materialize,
    release_plan,
)


def requirement(**sections: str) -> str:
    """A requirement's text (``Target_Version`` names ``## Target Version``)."""
    body = [f"## {heading.replace('_', ' ')}\n{value}\n" for heading, value in sections.items()]
    return "# Release notes\n\n" + "\n".join(body)


@pytest.fixture
def resolve(capsys):
    """``resolve(plan, text)`` -> each setting's value, and the log lines that name a field the plan states."""

    def run(plan: dict, text: str | None) -> tuple[dict[str, object], list[str]]:
        capsys.readouterr()
        resolved = pm_materialize._settings.resolve_settings(plan, text)
        lines = [line for line in capsys.readouterr().err.splitlines() if any(field in line for field in plan)]
        return {field: setting.value for field, setting in resolved.items()}, lines

    return run


@pytest.mark.rule("PM-10")
@pytest.mark.parametrize(
    ("heading", "stated", "field", "planned", "applied"),
    [
        ("Target_Version", "v1.2.0", "target_version", "v1.1.0", "v1.2.0"),
        ("Workflow_Type", "testing-only", "workflow_type", "release", "testing-only"),
        ("Test_Required", "false", "test_required", True, False),
        ("Parent_Branch", "develop", "parent_branch", "main", "develop"),
    ],
    ids=["target version", "workflow type", "test required", "parent branch"],
)
def test_the_requirement_decides_and_one_line_names_a_plan_value_that_differs(
    resolve, heading: str, stated: str, field: str, planned: object, applied: object
):
    values, differences = resolve({field: planned}, requirement(**{heading: stated}))
    assert values[field] == applied
    assert len(differences) == 1
    assert all(part in differences[0] for part in (field, stated, str(planned).lower())), differences[0]


@pytest.mark.rule("PM-10")
def test_values_that_agree_but_for_letter_case_are_no_difference(resolve):
    plan = {
        "workflow_type": "Release",
        "test_required": True,
        "parent_branch": "Main",
        "target_version": "V1.2.0",
    }
    text = requirement(
        Workflow_Type="release",
        Test_Required="True",
        Parent_Branch="main",
        Target_Version="v1.2.0",
    )
    values, differences = resolve(plan, text)
    assert differences == []
    assert values["workflow_type"] == "release"
    assert values["test_required"] is True
    assert values["parent_branch"] == "main"
    assert values["target_version"] == "v1.2.0"


@pytest.mark.rule("PM-10")
@pytest.mark.parametrize("placeholder", ["auto", "next-patch", "vX.Y.Z", "none"])
def test_a_placeholder_states_no_version_so_the_plan_decides(resolve, placeholder: str):
    values, differences = resolve({"target_version": "v1.1.0"}, requirement(Target_Version=placeholder))
    assert values["target_version"] == "v1.1.0"
    assert differences == []


@pytest.mark.rule("PM-10")
def test_a_heading_inside_a_closed_code_block_states_nothing(resolve):
    sample = requirement(
        Target_Version="v9.9.9",
        Test_Required="false",
        Human_Approval_Required="required",
    )
    text = f"# Release notes\n\n## Overview\nA sample:\n\n```markdown\n{sample}```\n"
    values, differences = resolve({"target_version": "v1.1.0", "test_required": True}, text)
    assert values["target_version"] == "v1.1.0"
    assert values["test_required"] is True
    assert values["human_approval_required"] == "auto"
    assert differences == []


@pytest.mark.rule("PM-10")
@pytest.mark.parametrize(
    ("stated", "planned"),
    [("required", "auto"), ("auto", "required")],
    ids=["only the requirement asks", "only the plan asks"],
)
def test_an_approval_required_on_either_side_wins(resolve, stated: str, planned: str):
    values, _ = resolve(
        {"human_approval_required": planned},
        requirement(Human_Approval_Required=stated),
    )
    assert values["human_approval_required"] == "required"


@pytest.mark.rule("PM-10")
def test_with_no_readable_requirement_the_plan_decides_alone(resolve):
    plan = {
        "target_version": "v1.1.0",
        "workflow_type": "document",
        "test_required": False,
        "parent_branch": "develop",
        "human_approval_required": "required",
    }
    values, differences = resolve(plan, None)
    assert {field: values[field] for field in plan} == plan
    assert differences == []


@pytest.mark.rule("PM-10")
def test_the_tickets_carry_the_version_the_resolver_applied(lane: Lane):
    text = lane.requirement(Status="running", Target_Version="v1.2.0")
    code, stderr = lane.run(release_plan(target_version="v1.1.0"), requirement=text)
    assert code == 0, stderr
    assert {ticket.section("Release Version") for ticket in lane.tickets().values()} == {"v1.2.0"}
    assert sum("v1.2.0" in line and "v1.1.0" in line for line in stderr.splitlines()) == 1, stderr


@pytest.mark.rule("PM-10")
def test_a_requirement_that_cannot_be_read_leaves_the_version_to_the_plan(lane: Lane):
    missing = lane.project / "requirements" / "gone.md"
    code, stderr = lane.run(release_plan(target_version="v1.1.0"), requirement=missing)
    assert code == 0, stderr
    assert {ticket.section("Release Version") for ticket in lane.tickets().values()} == {"v1.1.0"}


@pytest.mark.rule("PM-10")
def test_the_tickets_follow_the_requirements_approval_and_test_settings(lane: Lane):
    text = lane.requirement(
        Status="running",
        Target_Version="v1.2.0",
        Test_Required="false",
        Human_Approval_Required="required",
    )
    plan = release_plan(test_required=True, human_approval_required="auto")
    code, stderr = lane.run(plan, requirement=text)
    assert code == 0, stderr
    roles = [ticket.section("Role") for ticket in lane.tickets().values()]
    assert (roles.count("HUMAN"), roles.count("TESTER")) == (1, 0)
