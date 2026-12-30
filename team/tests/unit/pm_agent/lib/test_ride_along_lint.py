"""Tests of pm-agent/lib/ride_along_lint.py, and of what a plan that parks or carries bugs leaves on disk."""

from __future__ import annotations

import pathlib

import pytest
from pgai_agent_kanban.lib.error_contract import parse_error_contract
from pgai_agent_kanban.lib.md_sections import read_section, section_value
from pgai_agent_kanban.ops.context import OpsContext
from pgai_agent_kanban.overwatch import inbox
from tests.fixtures.plan_lane import (
    Lane,
    lane as lane,  # the fixture
    pm_materialize,
    release_plan,
    work,
)

VERSION = "v1.2.0"
TYPO, GLYPH, HELP, COLOR = (
    "BUG-0001-typo",
    "BUG-0002-glyph",
    "BUG-0003-help",
    "BUG-0004-color",
)
RIDE_ALONG = "bundle_mixing = ride-along"
QUESTION = "Which mirror should the installer use?"


def add_bug(
    lane: Lane,
    name: str,
    *,
    severity: str | None = "low",
    text: str = "It looks wrong.",
) -> pathlib.Path:
    """An open bug; *severity* None leaves its severity line out."""
    path = lane.project / "bugs" / f"{name}.md"
    path.parent.mkdir(exist_ok=True)
    line = f"**Severity:** {severity}\n\n" if severity else ""
    path.write_text(f"# {name}\n\n{line}## Status\nopen\n\n## Summary\n{text}\n", encoding="utf-8")
    return path


def add_requirement(lane: Lane, **sections: str) -> pathlib.Path:
    """The requirement under way; its deliverable is ``team/scripts/close.sh`` unless *sections* says otherwise."""
    fields = {
        "Status": "running",
        "Target_Version": VERSION,
        "Deliverables": "- `team/scripts/close.sh`",
    }
    return lane.requirement(**fields | sections)


def release_settings(lane: Lane, *settings: str) -> None:
    lane.configure("[release]", *settings)


def lint(lane: Lane, *names: str, requirement: pathlib.Path):
    """Run the plan lint on a ``ride_along`` list of *names*."""
    return pm_materialize.lint_ride_along(
        list(names),
        kanban_root=lane.root,
        project=lane.project.name,
        requirements_path=requirement,
    )


def status_of(path: pathlib.Path) -> str:
    return section_value(path.read_text(encoding="utf-8"), "Status")


def open_questions(lane: Lane) -> list[tuple[str, str]]:
    """``(source, question)`` of every open entry in the project's operator inbox."""
    entries = inbox.list_open(OpsContext(kanban_root=lane.root), lane.project.name)
    return [(entry.source, entry.question) for entry in entries]


@pytest.mark.rule("PM-07")
@pytest.mark.parametrize(
    ("settings", "severity", "text", "rule"),
    [
        pytest.param([], "low", "", "mixing", id="bugs kept apart by default"),
        pytest.param([RIDE_ALONG, "ride_along_max = 0"], "low", "", "count", id="over the cap"),
        pytest.param([RIDE_ALONG], "high", "", "severity", id="high"),
        pytest.param([RIDE_ALONG], "critical", "", "severity", id="critical"),
        pytest.param([RIDE_ALONG], "urgent", "", "severity", id="unknown severity"),
        pytest.param([RIDE_ALONG], None, "", "severity", id="no severity"),
        pytest.param(
            [RIDE_ALONG],
            "low",
            "See close.sh.",
            "file-overlap",
            id="names a deliverable",
        ),
    ],
)
def test_a_bug_that_breaks_one_rule_may_not_ride(
    lane: Lane, settings: list[str], severity: str | None, text: str, rule: str
):
    release_settings(lane, *settings)
    add_bug(lane, TYPO, severity=severity, text=text)
    result = lint(lane, TYPO, requirement=add_requirement(lane))
    assert {finding.rule for finding in result.findings} == {rule}
    assert result.accepted == ()


@pytest.mark.rule("PM-07")
def test_three_low_or_medium_bugs_ride_when_no_other_cap_is_set_and_a_fourth_does_not(
    lane: Lane,
):
    release_settings(lane, RIDE_ALONG)
    add_bug(lane, TYPO, text="See docs/README.md.")
    add_bug(lane, GLYPH, severity="medium")
    add_bug(lane, HELP)
    add_bug(lane, COLOR)
    requirement = add_requirement(lane, Deliverables="- `team/README.md`")
    allowed = lint(lane, TYPO, GLYPH, HELP, requirement=requirement)
    assert [bug.path.stem for bug in allowed.accepted] == [TYPO, GLYPH, HELP]
    assert allowed.findings == ()
    over = lint(lane, TYPO, GLYPH, HELP, COLOR, requirement=requirement)
    assert {finding.rule for finding in over.findings} == {"count"}


@pytest.mark.rule("PM-07")
def test_one_bug_that_may_not_ride_refuses_the_whole_plan(lane: Lane):
    release_settings(lane, RIDE_ALONG)
    add_bug(lane, TYPO)
    add_bug(lane, GLYPH, severity="high")
    add_bug(lane, HELP, text="Edit team/scripts/close.sh.")
    add_bug(lane, COLOR)
    plan = release_plan(
        ride_along=[TYPO, GLYPH, HELP],
        needs_operator=[{"item": COLOR, "question": QUESTION}],
    )
    requirement = add_requirement(lane)
    before = lane.snapshot()
    code, stderr = lane.run(plan, requirement=requirement)
    assert code == 1
    refusal = parse_error_contract(stderr)
    assert refusal["error"] == "ride_along_lint.severity"
    assert GLYPH in refusal["message"] and HELP in refusal["message"]
    assert lane.snapshot() == before


@pytest.mark.rule("PM-07")
def test_a_parked_item_waits_for_the_operator_and_a_ride_along_joins_the_release(
    lane: Lane,
):
    release_settings(lane, RIDE_ALONG)
    parked, riding = add_bug(lane, TYPO), add_bug(lane, GLYPH)
    requirement = add_requirement(lane)
    plan = release_plan(
        work(1, "fix-glyph", goal="Fix BUG-0002."),
        ride_along=[GLYPH],
        needs_operator=[{"item": TYPO, "question": QUESTION}],
    )
    assert "fix-glyph" in lane.materialize(plan, requirement=requirement)
    assert status_of(parked) == "needs-operator"
    assert open_questions(lane) == [(TYPO, QUESTION)]
    assert status_of(riding) == "running"
    bundled = read_section(requirement.read_text(encoding="utf-8"), "Bundled Items")
    assert bundled.strip() == f"- {riding.name} (`{riding}`) \u2014 ride-along"


@pytest.mark.rule("PM-07")
def test_recording_the_same_plan_again_repeats_nothing(lane: Lane):
    release_settings(lane, RIDE_ALONG)
    add_bug(lane, TYPO)
    add_bug(lane, GLYPH)
    requirement = add_requirement(lane)
    plan = {
        "ride_along": [GLYPH],
        "needs_operator": [{"item": TYPO, "question": QUESTION}],
    }

    def record() -> dict[str, bytes | None]:
        intake = pm_materialize.check_plan_intake_fields(plan, str(lane.project), str(requirement))
        pm_materialize.apply_plan_intake_fields(intake)
        return lane.snapshot()

    first = record()
    assert open_questions(lane) == [(TYPO, QUESTION)]
    assert record() == first


@pytest.mark.rule("PM-07")
@pytest.mark.parametrize(
    "bundled",
    [
        pytest.param(True, id="the item is bundled"),
        pytest.param(False, id="the requirement bundles nothing"),
    ],
)
def test_a_plan_that_only_asks_questions_puts_them_in_the_inbox_once(lane: Lane, bundled: bool):
    path = add_bug(lane, TYPO)
    listing = {"Bundled_Items": f"- {path.name} (`{path}`)"} if bundled else {}
    requirement = add_requirement(lane, **listing)
    plan = release_plan() | {
        "tasks": [],
        "needs_operator": [{"item": TYPO, "question": QUESTION}],
    }
    for _ in range(2):
        assert lane.materialize(plan, requirement=requirement) == {}
        assert open_questions(lane) == [(TYPO, QUESTION)]
        assert status_of(path) == "needs-operator"


@pytest.mark.rule("PM-07")
def test_a_plan_that_only_asks_questions_for_a_requirement_bundling_nothing_leaves_it_as_it_is(lane: Lane):
    paths = [add_bug(lane, TYPO), add_bug(lane, GLYPH)]
    requirement = add_requirement(lane)
    before = requirement.read_bytes()
    questions = [(TYPO, QUESTION), (GLYPH, "Which glyph set?")]
    plan = release_plan() | {"tasks": [], "needs_operator": [{"item": i, "question": q} for i, q in questions]}

    code, stderr = lane.run(plan, requirement=requirement)

    assert code == 0, stderr
    assert sorted(open_questions(lane)) == sorted(questions)
    assert [status_of(path) for path in paths] == ["needs-operator", "needs-operator"]
    assert requirement.read_bytes() == before
    assert lane.tickets() == {}
    assert "questions were recorded" in stderr and "Nothing to do" not in stderr


@pytest.mark.rule("PM-07")
def test_a_dry_run_of_a_plan_that_only_asks_questions_names_them_and_changes_nothing(lane: Lane):
    add_bug(lane, TYPO)
    requirement = add_requirement(lane)
    plan = release_plan() | {"tasks": [], "needs_operator": [{"item": TYPO, "question": QUESTION}]}
    before = lane.snapshot()

    code, stderr = lane.run(plan, requirement=requirement, dry_run=True)

    assert code == 0, stderr
    assert QUESTION in stderr
    assert lane.snapshot() == before


@pytest.mark.rule("PM-07")
def test_a_plan_with_no_ticket_and_no_question_has_nothing_to_do(lane: Lane):
    requirement = add_requirement(lane)
    before = lane.snapshot()

    code, stderr = lane.run(release_plan() | {"tasks": []}, requirement=requirement)

    assert code == 0, stderr
    assert "Nothing to do" in stderr
    assert lane.snapshot() == before


@pytest.mark.rule("PM-07")
def test_a_document_plan_that_asks_a_question_still_gets_its_tasks_and_asks_once(lane: Lane):
    add_bug(lane, TYPO)
    requirement = add_requirement(lane)
    plan = {"workflow_type": "document", "target_version": VERSION, "tasks": []}
    plan |= {"needs_operator": [{"item": TYPO, "question": QUESTION}]}

    tickets = lane.materialize(plan, requirement=requirement)

    assert tickets
    assert open_questions(lane) == [(TYPO, QUESTION)]
