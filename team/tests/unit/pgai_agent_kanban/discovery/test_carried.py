"""Tests of pgai_agent_kanban/discovery/carried.py: items a closed bundle left unfixed become a question."""

from __future__ import annotations

import io
import pathlib

import pytest

from pgai_agent_kanban.discovery.carried import convert_carried
from pgai_agent_kanban.ops import write as ops_write
from pgai_agent_kanban.ops.context import OpsContext
from pgai_agent_kanban.ops.errors import OpsError
from pgai_agent_kanban.overwatch.inbox import InboxEntry, answer_entry, read_inbox
from tests.fixtures.discovery_lane import section

pytestmark = pytest.mark.rule("DISC-12")

_PROJECT = "project-a"


class Intake:
    """One project's intake items, the bundles that list them, and its operator inbox."""

    def __init__(self, root: pathlib.Path) -> None:
        self.ctx = OpsContext(kanban_root=root)
        self.project = root / "projects" / _PROJECT
        for folder in ("bugs", "priority", "requirements"):
            (self.project / folder).mkdir(exist_ok=True)

    def item(self, name: str, *, status: str = "running") -> pathlib.Path:
        path = self.project / ("bugs" if name.startswith("BUG-") else "priority") / name
        path.write_text(f"# Item\n\n## Status\n{status}\n\n## Summary\nText.\n", encoding="utf-8")
        return path

    def bundle(self, name: str, *items: pathlib.Path, status: str = "done", pm_task: str = "none") -> pathlib.Path:
        path = self.project / "requirements" / name
        lines = "\n".join(f"- {item.name} (`{item}`)" for item in items)
        path.write_text(
            f"# Bundle\n\n## Status\n{status}\n\n## PM Task\n{pm_task}\n\n## Bundled Items\n{lines}\n",
            encoding="utf-8",
        )
        return path

    def convert(self, folder: str = "bugs") -> None:
        convert_carried(self.project / folder, err=io.StringIO())

    def questions(self) -> list[InboxEntry]:
        """Every inbox entry, open or done."""
        inbox = read_inbox(self.ctx, _PROJECT)
        return [*inbox.open, *inbox.done]


@pytest.fixture
def intake(two_project_root: pathlib.Path) -> Intake:
    return Intake(two_project_root)


@pytest.mark.parametrize(
    ("item_name", "bundle_name", "bundle_status"),
    [
        ("BUG-0001-lock-leak.md", "v1.2.1-bugfix-bundle-20260101.md", "done"),
        ("BUG-0001-lock-leak.md", "v1.2.1-bugfix-bundle-20260101.md", "wont-do"),
        (
            "BUG-0001-lock-leak.md",
            "v1.2.1-bugfix-bundle-20260101.SUPERSEDED-on-cancel-20260102T000000Z.md",
            "running",
        ),
        ("PRIORITY-0001-new-wish.md", "v1.2.1-priority-bundle-20260101.md", "done"),
    ],
    ids=["shipped", "dropped", "superseded", "priority item"],
)
def test_a_running_item_of_a_closed_bundle_is_parked_on_one_question(intake, item_name, bundle_name, bundle_status):
    item = intake.item(item_name)
    bundle = intake.bundle(bundle_name, item, status=bundle_status)

    for _pass in range(2):
        intake.convert(item.parent.name)

    assert section(item, "Status") == "needs-operator"
    (question,) = intake.questions()
    assert question.source == item.stem
    assert bundle.name in question.question


def test_each_item_of_a_closed_bundle_gets_its_own_question_and_recorded_reason(intake):
    reasons = {
        "BUG-0001-lock-leak.md": "BUG-0001 needs a new host.",
        "BUG-0002-pane-blank.md": "BUG-0002 could not be reproduced.",
    }
    items = [intake.item(name) for name in reasons]
    intake.bundle("v1.2.1-bugfix-bundle-20260101.md", *items, pm_task="PM-001-decompose")
    task = intake.project / "tasks/PM-001-decompose"
    task.mkdir(parents=True)
    (task / "status.md").write_text(
        f"# Status\n\n## State\nDONE\n\n## Summary\n{' '.join(reasons.values())}\n", encoding="utf-8"
    )

    intake.convert()

    asked = {f"{entry.source}.md": entry.question for entry in intake.questions()}
    assert asked.keys() == reasons.keys()
    for name, question in asked.items():
        assert [reason in question for reason in reasons.values()] == [name == other for other in reasons]


@pytest.mark.parametrize(
    ("item_status", "bundle_statuses"),
    [("running", ["done", "running"]), ("running", []), ("open", ["done"])],
    ids=["a later bundle is live", "no bundle lists it", "not running"],
)
def test_an_item_that_is_not_carried_is_left_alone(intake, item_status, bundle_statuses):
    item = intake.item("BUG-0001-lock-leak.md", status=item_status)
    for patch, status in enumerate(bundle_statuses, start=1):
        intake.bundle(f"v1.2.{patch}-bugfix-bundle-20260101.md", item, status=status)

    intake.convert()

    assert section(item, "Status") == item_status
    assert intake.questions() == []


def test_an_item_that_cannot_be_parked_keeps_no_other_item_from_its_question(intake, monkeypatch):
    refused, parked = intake.item("BUG-0001-lock-leak.md"), intake.item("BUG-0002-pane-blank.md")
    intake.bundle("v1.2.1-bugfix-bundle-20260101.md", refused, parked)
    park = ops_write.set_needs_operator

    def park_all_but_the_first(ctx, project, item, question):
        if item == refused.stem:
            raise OpsError("the inbox is locked")
        return park(ctx, project, item, question)

    with monkeypatch.context() as patch:
        patch.setattr(ops_write, "set_needs_operator", park_all_but_the_first)
        intake.convert()

    assert (section(refused, "Status"), section(parked, "Status")) == ("running", "needs-operator")
    assert [question.source for question in intake.questions()] == [parked.stem]

    # The next pass parks the one left over.
    intake.convert()
    assert section(refused, "Status") == "needs-operator"


def test_an_answered_question_is_not_asked_again(intake):
    item = intake.item("BUG-0001-lock-leak.md")
    intake.bundle("v1.2.1-bugfix-bundle-20260101.md", item)
    intake.convert()
    (question,) = intake.questions()
    answer_entry(intake.ctx, _PROJECT, question.entry_id, "Take it again.")

    intake.convert()

    assert section(item, "Status") == "open"
    assert [entry.answer for entry in intake.questions()] == ["Take it again."]

    # The next bundle takes it: the closed one that carried it asks nothing more.
    item.write_text(item.read_text(encoding="utf-8").replace("## Status\nopen", "## Status\nrunning"), encoding="utf-8")
    intake.bundle("v1.2.2-bugfix-bundle-20260102.md", item, status="open")
    intake.convert()

    assert section(item, "Status") == "running"
    assert len(intake.questions()) == 1
