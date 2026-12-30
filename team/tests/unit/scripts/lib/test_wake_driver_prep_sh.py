"""Tests of scripts/lib/wake_driver_prep.sh: what stops a dispatch before the agent starts, and what is set.

Each test runs the wake's own dispatch of one task, loaded the way a wake entry
script loads it. The provider's CLI is a recording shim.
"""

from __future__ import annotations

import pathlib
import re

import pytest

from tests.fixtures.dispatch_root import Dispatch
from tests.fixtures.recording_shims import RecordingShims, Shim
from tests.fixtures.status_sections import field, section
from tests.unit.shell_harness import run_bash

TASK = "CODER-20260115-001-add-login"

# For a test of what comes before or during the agent's run: the dispatch ends when the agent has.
UP_TO_AGENT_EXIT = "pgai_lock_reverify_or_narrate() { return 0; }\nwd_finalize_task() { :; }"


@pytest.fixture
def dispatch(two_project_root: pathlib.Path, tmp_path: pathlib.Path, recording_shims: RecordingShims) -> Dispatch:
    return Dispatch(two_project_root, tmp_path, recording_shims)


@pytest.fixture
def claude(recording_shims: RecordingShims) -> Shim:
    """The provider's CLI: it answers, and its agent leaves the task as it is."""
    return recording_shims.add("claude", stdout="{}\n")


@pytest.mark.rule("DISP-01")
@pytest.mark.parametrize(
    ("readme", "effort", "reason_code"),
    [
        pytest.param({"Role": ""}, "", "invalid_assignment", id="empty role"),
        pytest.param({"Role": "JANITOR"}, "", "invalid_assignment", id="unknown role"),
        pytest.param({"Assigned Agent": "WRITER"}, "", "invalid_assignment", id="agent of another queue"),
        pytest.param({}, "minimal", "invalid_effort_config", id="effort only another provider accepts"),
    ],
)
def test_a_task_the_wake_cannot_assign_is_blocked_before_any_provider_call(
    dispatch, claude, readme, effort, reason_code
):
    status = dispatch.add_task(TASK, readme=readme)

    dispatch.run(f'export PGAI_CODER_EFFORT="{effort}"\nprocess_one_task')

    assert (section(status, "State"), dispatch.marker(TASK)) == ("BLOCKED", "B")
    assert field(status, "Block Record", "reason_code") == reason_code
    assert claude.calls == []
    assert section(status, "Zero Progress") is None


@pytest.mark.rule("DISP-01")
def test_an_unreadable_readme_is_blocked_as_unreadable_and_not_as_an_unknown_role(dispatch, claude):
    status = dispatch.add_task(TASK)
    readme = status.with_name("README.md")
    readme.write_bytes(b"# Task\n\n## Role\nCODER\n\n## Goal\n\xff\xfe\n")

    dispatch.run("process_one_task")

    assert (section(status, "State"), dispatch.marker(TASK)) == ("BLOCKED", "B")
    assert str(readme) in section(status, "Blockers")
    assert "recognized role" not in section(status, "Blockers")
    assert claude.calls == []
    assert section(status, "Zero Progress") is None


@pytest.mark.rule("DISP-02")
def test_the_agent_starts_on_a_task_that_reads_working_with_its_marker_and_model_set(dispatch, recording_shims):
    status = dispatch.add_task(TASK, status={"Model": "what an earlier agent wrote"})
    seen = dispatch.work / "seen"
    seen.mkdir()
    claude = recording_shims.add(
        "claude",
        body=f'cp "{status}" "{dispatch.queue("coder")}" "{seen}"\nsed -i "s/^WORKING$/DONE/" "{status}"\necho "{{}}"',
    )

    dispatch.run(f"export PGAI_CODER_MODEL=model-of-the-wake\n{UP_TO_AGENT_EXIT}\nprocess_one_task")

    assert len(claude.calls) == 1
    assert section(seen / "status.md", "State") == "WORKING"
    assert section(seen / "status.md", "Model") == "model-of-the-wake"
    assert (seen / "coder_backlog.md").read_text(encoding="utf-8").endswith(f"- [A] {TASK}\n")


@pytest.mark.rule("DISP-02")
def test_a_task_found_working_is_not_started_again_and_the_stale_sweep_returns_it_to_backlog(dispatch, claude):
    status = dispatch.add_task(TASK, state="WORKING")

    result = dispatch.run(
        # The state changed after the task was selected: selection itself serves only a BACKLOG task.
        f"get_first_pending_task() {{ echo {TASK}; }}\n"
        "process_one_task\n"
        f'printf "%s " "$(get_state "{status}")" "$(grep -c "^- \\[A\\] {TASK}" "$BACKLOG")"\n'
        "reconcile_stale_active >&2"
    )

    assert result.stdout.splitlines()[-1].split() == ["WORKING", "1"]
    assert claude.calls == []
    assert (section(status, "State"), dispatch.marker(TASK)) == ("BACKLOG", " ")


@pytest.mark.rule("DISP-02", "TASK-06")
def test_a_status_with_no_state_heading_is_blocked_and_no_agent_starts(dispatch, claude):
    status = dispatch.add_task(TASK, state=None)

    dispatch.run("process_one_task")

    assert (section(status, "State"), dispatch.marker(TASK)) == ("BLOCKED", "B")
    assert claude.calls == []


# --- a served task that cannot be prepared: blocked, with a record ---


def _record_codes(status: pathlib.Path) -> list[str | None]:
    """The reason code of each Block Record in *status*: one item per record heading."""
    found = re.findall(r"^## Block Record$", status.read_text(encoding="utf-8"), re.MULTILINE)
    return [field(status, "Block Record", "reason_code")] * len(found)


@pytest.mark.rule("TASK-06", "BLOCK-02")
@pytest.mark.parametrize(
    "content",
    [None, "", "# Status\n\n## State\n\n## Summary\nnone\n", "# Status\n\n## State\nPAUSED\n\n## Summary\nnone\n"],
    ids=["no-status-file", "empty-status-file", "empty-state", "unknown-state"],
)
def test_a_task_without_a_usable_state_is_blocked_with_a_record_and_no_agent_starts(dispatch, claude, content):
    status = dispatch.add_task(TASK)
    if content is None:
        status.unlink()
    else:
        status.write_text(content, encoding="utf-8")

    dispatch.run("process_one_task")

    assert (section(status, "State"), dispatch.marker(TASK)) == ("BLOCKED", "B")
    assert section(status, "Needs Human") == "yes"
    assert _record_codes(status) == ["invalid_state"]
    assert claude.calls == []


@pytest.mark.rule("BLOCK-02")
@pytest.mark.parametrize(
    ("task", "readme", "effort", "reason_code"),
    [
        pytest.param(TASK, {"Role": "JANITOR"}, "", "invalid_assignment", id="unknown-role"),
        pytest.param(TASK, {}, "minimal", "invalid_effort_config", id="invalid-effort"),
        pytest.param(
            "PO-20260115-001-brief",
            {"Assigned Agent": "WRITER"},
            "",
            "invalid_assignment",
            id="task-of-the-po-role",
        ),
    ],
)
def test_a_task_that_cannot_be_prepared_is_blocked_with_one_record_of_the_reason(
    dispatch, claude, task, readme, effort, reason_code
):
    status = dispatch.add_task(task, readme=readme)
    role = task.split("-", 1)[0]

    dispatch.run(f'export PGAI_{role}_EFFORT="{effort}"\nprocess_one_task', agent=role.lower())

    assert section(status, "State") == "BLOCKED"
    assert _record_codes(status) == [reason_code]


# --- a task whose state changed before it was prepared ---


@pytest.mark.rule("TASK-05")
@pytest.mark.parametrize(
    ("state", "found_as", "marker"),
    [("DONE", "B", "x"), ("WONT-DO", " ", "x"), ("BLOCKED", "A", "B"), ("WAITING", "A", "W")],
    ids=["done", "wont-do", "blocked-marked-active", "waiting-marked-active"],
)
def test_a_task_found_off_backlog_gets_the_marker_of_its_state_and_no_agent(dispatch, claude, state, found_as, marker):
    status = dispatch.add_task(TASK, state=state, marker=found_as)

    # The state changed after the task was selected: selection itself serves only a BACKLOG task.
    dispatch.run(f"get_first_pending_task() {{ echo {TASK}; }}\nprocess_one_task")

    assert (section(status, "State"), dispatch.marker(TASK)) == (state, marker)
    assert claude.calls == []


@pytest.mark.rule("TASK-07")
def test_a_backlog_task_with_an_unmet_prerequisite_becomes_waiting_and_no_agent_starts(dispatch, claude):
    needed = "CODER-20260114-001-schema"
    dispatch.add_task(needed, state="WORKING", marker="A")
    status = dispatch.add_task(TASK, readme={"Prerequisites": f"- {needed}"})

    dispatch.run("process_one_task")

    assert (section(status, "State"), dispatch.marker(TASK)) == ("WAITING", "W")
    assert section(status, "Needs Human") == "no"
    assert claude.calls == []


@pytest.mark.rule("DISP-24")
def test_the_po_reminder_names_a_requirements_file_with_a_slug(tmp_path):
    result = run_bash(tmp_path, "source scripts/lib/wake_driver_prep.sh; wd_role_reminder po")

    assert result.returncode == 0, result.stderr
    assert "requirements/<target-version>-<slug>.md" in result.stdout
    assert "requirements/<target-version>.md" not in result.stdout
