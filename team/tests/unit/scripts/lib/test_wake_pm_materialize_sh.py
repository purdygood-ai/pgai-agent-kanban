"""Tests of scripts/lib/wake_pm_materialize.sh: a PM task stays DONE only when its plan became tickets."""

from __future__ import annotations

import json
import pathlib
import re
import sys

import pytest

from pgai_agent_kanban.lib.error_contract import parse_error_contract
from pgai_agent_kanban.lib.md_sections import read_section, section_value
from pgai_agent_kanban.ops.context import OpsContext
from pgai_agent_kanban.overwatch import block_record, inbox
from tests.fixtures.log_stub import make_log_stub_fragment
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.fixtures.plan_lane import (
    Lane,
    lane as lane,  # the fixture
    release_plan,
    work,
)
from tests.unit.shell_harness import run_bash

VERSION = "v1.2.0"
PM_TASK = "PM-20260115-900-plan"
BUG = "BUG-0001-login-hangs"
# The stage as the wake's finalize step calls it, on a task that reads DONE.
_STAGE = """\
set -euo pipefail
{log}
source scripts/lib/wake_task_state.sh
source scripts/lib/wake_pm_materialize.sh
wd_pm_materialize_or_block "$TASK_ID" "$TASK_DIR" "$TASK_DIR/artifacts" "$TASK_DIR/status.md" || echo "stage: blocked"
"""


class PmTask:
    """A PM task that reads DONE, its requirement, and the stage the wake then runs."""

    def __init__(self, lane: Lane, work_dir: pathlib.Path) -> None:
        self.lane, self.work_dir = lane, work_dir
        self.folder = lane.tasks / PM_TASK
        self.artifacts = self.folder / "artifacts"
        self.artifacts.mkdir(parents=True)
        self.log = work_dir / "wake.log"
        (self.folder / "status.md").write_text(
            f"# Status\n\n## Task\n{PM_TASK}\n\n## State\nDONE\n\n## Summary\nPlanned.\n\n"
            "## Blockers\nnone\n\n## Needs Human\nno\n",
            encoding="utf-8",
        )
        self.env = build_scrubbed_env(
            home_dir=work_dir,
            extra_path_dirs=[pathlib.Path(sys.executable).parent],
            extra_env={
                "PGAI_AGENT_KANBAN_ROOT_PATH": str(lane.root),
                "KANBAN_ROOT": str(lane.root),
                "PGAI_PROJECT_ROOT": str(lane.project),
                "TASKS_ROOT": str(lane.tasks),
                "PGAI_AGENT_KANBAN_TEMP_DIR": str(work_dir / "temp"),
                "PGAI_DEV_TREE_PATH": str(work_dir / "dev-tree"),
                "LOG_FILE": str(self.log),
                "TASK_ID": PM_TASK,
                "TASK_DIR": str(self.folder),
            },
        )

    def plans(self, requirement: pathlib.Path) -> pathlib.Path:
        """Name *requirement* as the document this task plans."""
        self.requirement = requirement
        (self.folder / "README.md").write_text(
            f"# {PM_TASK}\n\n## Role\nPM\n\n## Inputs\n- {requirement}\n",
            encoding="utf-8",
        )
        return requirement

    def leave(self, plan: dict, name: str = "plan.json") -> None:
        (self.artifacts / name).write_text(json.dumps(plan), encoding="utf-8")

    def materialize(self) -> None:
        """Run the materializer on the plan, as PM's own session does before it ends."""
        script = (
            'python3 pm-agent/pm_materialize.py "$TASK_DIR/artifacts/plan.json" '
            '--team-root "$PGAI_PROJECT_ROOT" --requirements-path "$REQUIREMENT"'
        )
        result = run_bash(
            self.work_dir,
            script,
            base_env=self.env,
            extra_env={"REQUIREMENT": str(self.requirement)},
        )
        assert result.returncode == 0, result.stderr

    def finish(self) -> None:
        """Run the stage; what it did is read from the task's files."""
        result = run_bash(
            self.work_dir,
            _STAGE.format(log=make_log_stub_fragment(self.log)),
            base_env=self.env,
        )
        assert result.returncode == 0, result.stderr
        assert ("stage: blocked" in result.stdout) == (self.state == "BLOCKED")

    def _status(self, heading: str) -> str:
        return (read_section((self.folder / "status.md").read_text(encoding="utf-8"), heading) or "").strip()

    @property
    def state(self) -> str:
        return self._status("State")

    @property
    def blockers(self) -> str:
        return self._status("Blockers")

    @property
    def created(self) -> set[str]:
        """The slugs of the tickets that exist beside the PM task."""
        return set(self.lane.tickets()) - {"plan"}


@pytest.fixture
def pm_task(lane: Lane, tmp_path: pathlib.Path) -> PmTask:
    task = PmTask(lane, tmp_path)
    task.plans(lane.requirement(Status="running", Target_Version=VERSION))
    return task


def bundle_of_one_bug(lane: Lane) -> pathlib.Path:
    path = lane.bug(BUG)
    return lane.requirement(
        Status="running",
        Target_Version=VERSION,
        Bundled_Items=f"- {path.name} (`{path}`)",
    )


@pytest.mark.rule("PM-11")
def test_a_plan_that_became_tickets_leaves_the_task_done(pm_task: PmTask):
    pm_task.leave(release_plan(work(1, "add-login")))
    pm_task.finish()
    assert pm_task.state == "DONE"
    assert "add-login" in pm_task.created


@pytest.mark.rule("PM-11")
def test_a_refused_plan_blocks_the_task_with_the_materializers_message(pm_task: PmTask, lane: Lane):
    pm_task.plans(bundle_of_one_bug(lane))
    pm_task.leave(release_plan(work(1, "add-login")))
    pm_task.finish()
    assert pm_task.state == "BLOCKED"
    refusal = parse_error_contract(pm_task.log.read_text(encoding="utf-8"))
    assert BUG in refusal["message"]
    assert refusal["message"] in pm_task.blockers
    assert pm_task.created == set()


@pytest.mark.rule("PM-11")
def test_a_requirement_path_that_holds_a_space_is_read_whole(pm_task: PmTask, lane: Lane):
    spaced = lane.project / "requirements" / f"{VERSION}-release notes.md"
    pm_task.plans(bundle_of_one_bug(lane).rename(spaced))
    pm_task.leave(release_plan(work(1, "add-login")))
    pm_task.finish()
    assert pm_task.state == "BLOCKED"
    assert BUG in pm_task.blockers


@pytest.mark.rule("PM-11")
@pytest.mark.parametrize(
    "plan",
    [{"workflow_type": "release", "tasks": []}, None],
    ids=["empty plan", "no plan"],
)
def test_no_task_created_for_an_open_requirement_blocks_the_task(pm_task: PmTask, plan: dict | None):
    if plan is not None:
        pm_task.leave(plan)
    pm_task.finish()
    assert pm_task.state == "BLOCKED"
    assert str(pm_task.requirement) in pm_task.blockers


@pytest.mark.rule("BLOCK-02")
def test_a_plan_that_became_no_task_leaves_one_block_record_with_a_listed_code(
    pm_task: PmTask,
):
    pm_task.leave({"workflow_type": "release", "tasks": []})
    pm_task.finish()
    status = pm_task.folder / "status.md"
    assert status.read_text(encoding="utf-8").count("## Block Record") == 1
    # No agent and no guard gave a code of its own for this block.
    assert block_record.load_block_record(status).reason_code == "agent_unclassified"


@pytest.mark.rule("PM-11")
def test_a_plan_the_session_materialized_itself_leaves_the_task_done(pm_task: PmTask, lane: Lane):
    pm_task.leave(release_plan(work(1, "add-login")))
    pm_task.materialize()
    made = {ticket.id for ticket in lane.tickets().values()}
    pm_task.finish()
    assert pm_task.state == "DONE"
    assert {ticket.id for ticket in lane.tickets().values()} == made


@pytest.mark.rule("PM-11")
def test_tickets_that_exist_leave_the_task_done_though_its_plan_file_is_gone(pm_task: PmTask):
    pm_task.leave(release_plan(work(1, "add-login")))
    pm_task.materialize()
    (pm_task.artifacts / "plan.json").unlink()
    pm_task.finish()
    assert pm_task.state == "DONE"


@pytest.mark.rule("PM-11")
def test_tickets_of_a_canceled_release_do_not_count_for_a_task_that_left_no_plan(pm_task: PmTask, lane: Lane):
    pm_task.leave(release_plan(work(1, "add-login"), work(2, "add-logout")))
    pm_task.materialize()
    (pm_task.artifacts / "plan.json").unlink()
    for slug in pm_task.created:  # one ticket was finished before the cancel closed the others
        state = "DONE" if slug == "add-login" else "WONT-DO"
        (lane.tickets()[slug].folder / "status.md").write_text(f"# Status\n\n## State\n{state}\n", encoding="utf-8")
    pm_task.finish()
    assert pm_task.state == "BLOCKED"
    assert str(pm_task.requirement) in pm_task.blockers


@pytest.mark.rule("PM-11")
def test_a_closed_requirement_leaves_the_task_done_without_a_plan(pm_task: PmTask, lane: Lane):
    pm_task.plans(lane.requirement(Status="done", Target_Version=VERSION))
    pm_task.finish()
    assert pm_task.state == "DONE"


@pytest.mark.rule("PM-11", "PM-18")
def test_a_misspelled_workflow_type_blocks_the_task_until_the_word_is_corrected(pm_task: PmTask, lane: Lane):
    pm_task.plans(lane.requirement(Status="running", Target_Version=VERSION, Workflow_Type="relese"))
    pm_task.leave(release_plan(work(1, "add-login")))
    pm_task.finish()
    assert pm_task.state == "BLOCKED"
    assert "'relese'" in pm_task.blockers
    assert pm_task.created == set()
    pm_task.plans(lane.requirement(Status="running", Target_Version=VERSION, Workflow_Type="release"))
    status = pm_task.folder / "status.md"
    status.write_text(re.sub(r"## State\n\S+", "## State\nDONE", status.read_text(encoding="utf-8")), encoding="utf-8")
    pm_task.finish()
    assert pm_task.state == "DONE"
    assert "add-login" in pm_task.created


@pytest.mark.rule("PM-11")
def test_the_block_quotes_a_refusal_the_materializer_wrote_as_a_plain_error(pm_task: PmTask):
    pm_task.leave(release_plan(work(1, "add-login", source_branch="topic/elsewhere")))
    pm_task.finish()
    assert pm_task.state == "BLOCKED"
    assert "topic/elsewhere" in pm_task.blockers


@pytest.mark.rule("PM-11")
def test_the_plan_file_wins_over_a_draft_written_before_it(pm_task: PmTask):
    pm_task.leave(release_plan(work(1, "draft-login")), name="draft-plan.json")
    pm_task.leave(release_plan(work(1, "add-login")))
    pm_task.finish()
    assert pm_task.state == "DONE"
    assert "add-login" in pm_task.created
    assert "draft-login" not in pm_task.created


@pytest.mark.rule("PM-11")
def test_a_closed_requirement_leaves_the_task_done_without_tickets(pm_task: PmTask, lane: Lane):
    pm_task.plans(lane.requirement(Status="done", Target_Version=VERSION))
    pm_task.leave(release_plan(work(1, "add-login")))
    pm_task.finish()
    assert pm_task.state == "DONE"
    assert pm_task.created == set()


@pytest.mark.rule("PM-11")
def test_a_plan_of_questions_only_closes_its_bundle_and_leaves_the_task_done(pm_task: PmTask, lane: Lane):
    requirement = pm_task.plans(bundle_of_one_bug(lane))
    pm_task.leave(release_plan() | {"tasks": [], "needs_operator": [{"item": BUG, "question": "Which page?"}]})
    pm_task.finish()
    assert pm_task.state == "DONE"
    assert section_value(requirement.read_text(encoding="utf-8"), "Status") == "wont-do"
    questions = inbox.list_open(OpsContext(kanban_root=lane.root), lane.project.name)
    assert [entry.question for entry in questions] == ["Which page?"]
