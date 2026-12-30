"""Tests of scripts/lib/discovery_step_requirements.sh: which requirements file goes to PM."""

# ruff: noqa: F811 -- ``lane`` is a fixture imported by name

from __future__ import annotations

import os
import pathlib
import shutil
import subprocess

import pytest
from pgai_agent_kanban.ops import write
from pgai_agent_kanban.ops.context import OpsContext
from tests.fixtures.discovery_lane import (
    lane,  # noqa: F401 -- the fixture
    section,
)

_LIB = pathlib.Path(__file__).resolve().parents[4] / "scripts" / "lib"

# Exit status of Lane.run when the call found nothing to do.
NO_WORK = 9


@pytest.fixture
def handed_to_pm(lane, recording_shims):
    """The names of the files the step gave PM so far, oldest first."""
    lane.stub_pm(recording_shims)
    return lambda: [args[0].rsplit("/", 1)[1] for _name, args in recording_shims.calls]


@pytest.mark.rule("DISC-09")
@pytest.mark.parametrize(
    ("workflow", "expected"),
    [("release", "v0.9.0-late.md"), ("testing-only", "v0.10.0-early.md")],
    ids=["lowest version", "file-name order on a label project"],
)
def test_the_first_file_in_the_projects_order_goes_to_pm(lane, handed_to_pm, workflow, expected):
    if not (lane.root / "workflows" / workflow).exists():
        shutil.copytree(_LIB.parents[1] / "workflows" / workflow, lane.root / "workflows" / workflow)
    lane.configure(workflow=workflow)
    for name in ("v0.10.0-early.md", "v0.9.0-late.md"):
        lane.requirement(name, target=name.split("-")[0])

    result = lane.run("discovery_step_requirements demo")

    assert result.returncode == 0, result.stderr
    assert handed_to_pm() == [expected]
    assert section(lane.project / "requirements" / expected, "Status") == "running"


@pytest.mark.rule("DISC-09")
def test_a_second_pass_does_not_hand_the_same_file_to_pm_again(lane, handed_to_pm):
    lane.requirement("v0.2.0-feature.md", target="v0.2.0")

    result = lane.run("discovery_step_requirements demo && ! discovery_step_requirements demo")

    assert result.returncode == 0, result.stderr
    assert handed_to_pm() == ["v0.2.0-feature.md"]


@pytest.mark.rule("DISC-09")
@pytest.mark.parametrize("status", ["running", "running (PM queued)", "done"])
def test_a_file_already_planned_is_passed_over_for_the_next_one(lane, handed_to_pm, status):
    lane.pm_task("PM-000-decompose", state="DONE", marker="x")
    lane.requirement("v0.2.0-planned.md", target="v0.2.0", status=status, pm_task="PM-000-decompose")
    lane.requirement("v0.3.0-next.md", target="v0.3.0")

    result = lane.run("discovery_step_requirements demo")

    assert result.returncode == 0, result.stderr
    assert handed_to_pm() == ["v0.3.0-next.md"]


@pytest.mark.rule("DISC-09")
@pytest.mark.parametrize(
    ("sample", "own", "planned"),
    [("done", "open", True), ("open", "done", False)],
    ids=["a sample says done", "a sample says open"],
)
def test_a_status_inside_a_closed_code_block_is_not_the_files_own(lane, handed_to_pm, sample, own, planned):
    path = lane.requirement("v0.2.0-feature.md", target="v0.2.0", status=own)
    text = path.read_text(encoding="utf-8")
    block = f"```\n## Status\n{sample}\n```\n\n"
    path.write_text(text.replace("## Status\n", f"{block}## Status\n", 1), encoding="utf-8")

    result = lane.run("discovery_step_requirements demo")

    assert result.returncode == (0 if planned else NO_WORK), result.stderr
    assert handed_to_pm() == (["v0.2.0-feature.md"] if planned else [])
    assert block in path.read_text(encoding="utf-8")


@pytest.mark.rule("DISC-09")
def test_an_unreadable_file_does_not_keep_a_good_one_from_pm(lane, handed_to_pm):
    locked = lane.requirement("v0.2.0-locked.md", target="v0.2.0")
    lane.requirement("v0.3.0-good.md", target="v0.3.0")
    locked.chmod(0)

    result = lane.run("discovery_step_requirements demo")

    assert result.returncode == 0, result.stderr
    assert handed_to_pm() == ["v0.3.0-good.md"]


@pytest.mark.rule("DISC-09")
def test_a_target_version_matches_its_file_name_whatever_the_case(lane, handed_to_pm):
    lane.requirement("v0.2.0-feature.md", target="V0.2.0")

    result = lane.run("discovery_step_requirements demo")

    assert result.returncode == 0, result.stderr
    assert handed_to_pm() == ["v0.2.0-feature.md"]


@pytest.mark.rule("DISC-09")
def test_a_file_whose_pm_launch_failed_stays_open_for_the_next_pass(lane, recording_shims):
    recording_shims.add("pm-agent.sh", at=lane.root / "scripts/pm-agent.sh", exit_code=1)
    path = lane.requirement("v0.2.0-feature.md", target="v0.2.0")
    before = path.read_bytes()

    lane.run("discovery_step_requirements demo")

    assert recording_shims.calls == [("pm-agent.sh", [str(path)])]
    assert path.read_bytes() == before


@pytest.mark.rule("DISC-09")
def test_a_running_file_that_names_no_pm_task_is_not_handed_to_pm_again(lane, handed_to_pm):
    lane.pm_task("PM-000-other", state="DONE", marker="x")
    path = lane.requirement("v0.2.0-feature.md", target="v0.2.0", status="running", pm_task="none")

    result = lane.run("discovery_step_requirements demo")

    assert result.returncode == NO_WORK, result.stderr
    assert handed_to_pm() == []
    assert section(path, "Status") == "running"



# --- a running file and the queue line of its PM task -------------------------

_NOT_AS_ROOT = pytest.mark.skipif(os.geteuid() == 0, reason="root writes into a folder whatever its mode")


def _delete_stopped_half_way(lane, task_id: str) -> None:
    """A forced delete of *task_id* that cannot rewrite the PM queue: its folder is archived, its line stays."""
    queues = lane.project / "tasks" / "queues"
    queues.chmod(0o555)
    try:
        with pytest.raises(write.IoError):
            write.delete_item(OpsContext(kanban_root=lane.root), "demo", task_id, force=True)
    finally:
        queues.chmod(0o755)


@pytest.mark.rule("DISC-09")
@pytest.mark.parametrize("marker", [" ", "W", "A", "B"])
@pytest.mark.parametrize(
    "running", ["v0.2.0-planned.md", "v0.2.0-bugfix-bundle-20261220.md"], ids=["requirement", "generated bundle"]
)
def test_a_running_file_whose_pm_task_line_names_no_folder_is_passed_over_for_the_next_one(
    lane, handed_to_pm, marker, running
):
    lane.pm_task("PM-000-decompose", state="BACKLOG", marker=marker, folder=False)
    path = lane.requirement(running, target="v0.2.0", status="running", pm_task="PM-000-decompose")
    before = path.read_bytes()
    lane.requirement("v0.3.0-next.md", target="v0.3.0")

    result = lane.run("discovery_step_requirements demo")

    assert result.returncode == 0, result.stderr
    assert handed_to_pm() == ["v0.3.0-next.md"]
    (skipped,) = [line for line in result.stderr.splitlines() if "no longer exists" in line]
    assert "(its pm_backlog line names no task folder)" in skipped
    assert f"reset.sh --project demo --key {running.removesuffix('.md')}" in skipped
    reports = 0 if "-bundle-" in running else 1
    assert result.stderr.count("discovery.requirement-stuck") == reports
    assert result.stderr.count("PM-000-decompose is DELETED") == reports
    assert path.read_bytes() == before


def _finish(lane, task_id: str) -> None:
    """Close the PM task the stand-in launcher queued: DONE, its line [x]."""
    (lane.project / "tasks" / task_id / "status.md").write_text("# Status\n\n## State\nDONE\n", encoding="utf-8")
    queue = lane.project / "tasks/queues/pm_backlog.md"
    queue.write_text(queue.read_text(encoding="utf-8").replace(f"- [ ] {task_id}", f"- [x] {task_id}"), "utf-8")


@_NOT_AS_ROOT
@pytest.mark.rule("DISC-09")
def test_a_running_file_whose_pm_task_delete_stopped_half_way_is_planned_again_after_its_reset(lane, handed_to_pm):
    task_id = "PM-20261220-001-decompose-v0-2-0-planned"
    lane.pm_task(task_id, state="BACKLOG", marker=" ")
    path = lane.requirement("v0.2.0-planned.md", target="v0.2.0", status="running", pm_task=task_id)
    lane.requirement("v0.3.0-next.md", target="v0.3.0")
    _delete_stopped_half_way(lane, task_id)
    assert f"- [ ] {task_id}" in (lane.project / "tasks/queues/pm_backlog.md").read_text(encoding="utf-8")

    first = lane.run("discovery_step_requirements demo")
    assert (section(path, "Status"), section(path, "PM Task")) == ("running", task_id)
    _finish(lane, "PM-001-decompose")
    write.reset_item(OpsContext(kanban_root=lane.root), "demo", "v0.2.0-planned")
    second = lane.run("discovery_step_requirements demo")

    assert first.returncode == 0, first.stderr
    assert second.returncode == 0, second.stderr
    assert handed_to_pm() == ["v0.3.0-next.md", "v0.2.0-planned.md"]


@pytest.mark.rule("DISC-09")
def test_three_running_files_whose_pm_task_lines_name_no_folder_make_one_report(lane, handed_to_pm):
    for minor in (2, 3, 4):
        task_id = f"PM-00{minor}-decompose"
        lane.pm_task(task_id, state="BACKLOG", marker=" ", folder=False)
        lane.requirement(f"v0.{minor}.0-gone.md", target=f"v0.{minor}.0", status="running", pm_task=task_id)
    lane.requirement("v0.5.0-next.md", target="v0.5.0")

    result = lane.run("discovery_step_requirements demo")

    assert result.returncode == 0, result.stderr
    assert handed_to_pm() == ["v0.5.0-next.md"]
    assert result.stderr.count("discovery.requirement-stuck") == 1
    assert result.stderr.count("(its pm_backlog line names no task folder)") == 3


@pytest.mark.rule("DISC-09")
@pytest.mark.parametrize("state", ["BACKLOG", "DONE"])
def test_a_running_file_whose_pm_task_line_is_not_done_and_names_its_folder_holds_the_scan(lane, handed_to_pm, state):
    lane.pm_task("PM-000-decompose", state=state, marker=" ")
    lane.requirement("v0.2.0-planned.md", target="v0.2.0", status="running", pm_task="PM-000-decompose")
    lane.requirement("v0.3.0-next.md", target="v0.3.0")

    result = lane.run("discovery_step_requirements demo")

    assert result.returncode == NO_WORK, result.stderr
    assert handed_to_pm() == []
    assert "PM in flight" in result.stderr
    assert "discovery.requirement-stuck" not in result.stderr


@_NOT_AS_ROOT
@pytest.mark.rule("DISC-09")
@pytest.mark.parametrize("writable", [True, False], ids=["written", "folder read-only"])
def test_a_file_is_said_to_be_marked_running_only_when_the_write_worked(lane, handed_to_pm, writable):
    path = lane.requirement("v0.3.0-next.md", target="v0.3.0")
    if not writable:
        path.parent.chmod(0o555)
    try:
        result = lane.run("discovery_step_requirements demo")
    finally:
        path.parent.chmod(0o755)

    assert result.returncode == 0, result.stderr
    assert handed_to_pm() == ["v0.3.0-next.md"]
    assert "- [ ] PM-001-decompose" in (lane.project / "tasks/queues/pm_backlog.md").read_text(encoding="utf-8")
    assert ("bundle marked running (PM task: PM-001-decompose)" in result.stderr) is writable
    assert ("PM-001-decompose is queued, but" in result.stderr and "could not be marked running" in result.stderr) is (
        not writable
    )
    assert section(path, "Status") == ("running" if writable else "open")


# --- the version a file is planned as ---------------------------------------


@pytest.mark.rule("INTAKE-08")
@pytest.mark.parametrize(
    ("name", "target", "named", "renames"),
    [
        ("v0.2.0-feature.md", "v0.3.0", ("v0.2.0", "v0.3.0"), True),
        ("v0.2.0-feature.md", "v0.4", ("v0.2.0", "v0.4"), False),
        ("v0.2.0-feature.md", "1.2.3.4", ("v0.2.0", "1.2.3.4"), False),
    ],
    ids=["another version", "two numbers", "four numbers"],
)
def test_a_section_naming_another_version_than_the_name_is_refused(lane, handed_to_pm, name, target, named, renames):
    path = lane.requirement(name, target=target)
    before = path.read_bytes()

    result = lane.run("discovery_step_requirements demo")

    assert result.returncode == NO_WORK, result.stderr
    refusal = dict(
        line.split(":", 1) for line in result.stderr.splitlines() if line.startswith(("error:", "message:", "remedy:"))
    )
    assert refusal["error"].strip() == "requirements.target_version_mismatch"
    assert all(value in refusal["message"] for value in named)
    assert (f"{target}-feature.md" in refusal["remedy"]) == renames
    assert refusal["remedy"].strip()
    assert handed_to_pm() == []
    assert list(path.parent.iterdir()) == [path]
    assert path.read_bytes() == before


@pytest.mark.rule("INTAKE-08")
def test_the_remedy_for_a_section_without_three_numbers_sets_it_so_the_next_pass_plans_the_file(lane, handed_to_pm):
    path = lane.requirement("v0.2.0-feature.md", target="v0.4 (soon)")
    remedy = next(line for line in lane.run("discovery_step_requirements demo").stderr.splitlines() if "remedy:" in line)

    subprocess.run(remedy.split(": ", 2)[2], shell=True, check=True)
    result = lane.run("discovery_step_requirements demo")

    assert result.returncode == 0, result.stderr
    assert handed_to_pm() == ["v0.2.0-feature.md"]
    assert section(path, "Target Version") == "v0.2.0"


@pytest.mark.rule("INTAKE-08")
def test_a_running_file_whose_section_has_not_three_numbers_is_not_refused_mid_release(lane, handed_to_pm):
    lane.pm_task("PM-000-decompose", state="DONE", marker="x")
    lane.requirement("v0.2.0-planned.md", target="v0.4", status="running", pm_task="PM-000-decompose")
    lane.requirement("v0.3.0-next.md", target="v0.3.0")

    result = lane.run("discovery_step_requirements demo")

    assert result.returncode == 0, result.stderr
    assert "target_version_mismatch" not in result.stderr
    assert handed_to_pm() == ["v0.3.0-next.md"]


@pytest.mark.rule("INTAKE-08")
@pytest.mark.parametrize("target", ["", "vX.Y.Z", "0.2.0"], ids=["blank", "template placeholder", "without its v"])
def test_a_file_naming_no_other_version_is_planned_as_the_one_in_its_name(lane, handed_to_pm, target):
    path = lane.requirement("v0.2.0-feature.md", target=target)

    result = lane.run("discovery_step_requirements demo")

    assert result.returncode == 0, result.stderr
    assert handed_to_pm() == ["v0.2.0-feature.md"]
    assert section(path, "Target Version") == "v0.2.0"


@pytest.mark.rule("INTAKE-08")
@pytest.mark.parametrize(
    ("name", "target", "renamed"),
    [
        ("v0.3.0-feature.md", "auto", "v0.1.2-feature.md"),
        ("v0.1.2-feature.md", "auto", "v0.1.2-feature.md"),
        ("v0.3.0-feature.md", "next-patch", "v0.1.2-feature.md"),
        ("BUG-0005-Login.md", "auto", "v0.1.2-bug-0005-login.md"),
    ],
    ids=["auto", "already named for it", "next-patch", "a name with no version"],
)
def test_a_file_asking_for_the_next_patch_takes_it_into_its_name_and_section(
    lane,
    handed_to_pm,
    name,
    target,
    renamed,
):
    path = lane.requirement(name, target=target)

    result = lane.run("discovery_step_requirements demo")

    assert result.returncode == 0, result.stderr
    assert [file.name for file in path.parent.iterdir()] == [renamed]
    assert section(path.with_name(renamed), "Target Version") == "v0.1.2"
    assert handed_to_pm() == [renamed]
