"""
scripted_task_status.py
=======================
A CM task folder whose status the wake's scripted run recorded, for the
tests of the readers of task state: ``why``/``show``, PM discovery's idle
gate, the WAITING re-check and the TESTER hand-off.

:func:`write_scripted_task` lays out the task's README (``cm_operation``
open-rc or release, Workflow Type release) and the WORKING status the wake
leaves before a run, sets the state the operation script itself set (exits
4 and 5 leave WAITING and WONT-DO), writes the run's log, and then records
the outcome through the real path,
``pgai_agent_kanban.cm.scripted_run.record_outcome``. Exit 7 reads its HALT
triple from :data:`HALT_LOG`, the log a release HALT leaves.

:func:`write_agent_run_task` writes the same task as the CM agent leaves it
for the same exit, for a reader case to compare against.
"""

from __future__ import annotations

import pathlib

from pgai_agent_kanban import task_status as ts
from pgai_agent_kanban.cm import scripted_run

#: The log a release HALT leaves: its error key, message and remedy.
HALT_LOG = (
    "[cm-release] HALT\nerror:   cm-release.trigger-4.pre-squash-hook\nmessage: The pre-squash hook failed.\n"
    "remedy:  cat /srv/hooks/pre-squash.log\n[cm-release] HALT file created: /x/HALT\n"
)

#: The state each recorded exit leaves (scripted_run's outcome table).
EXIT_STATES = {0: "DONE", 4: "WAITING", 5: "WONT-DO", 6: "DONE", 7: "BLOCKED"}

_README = """# Task: CM {operation}

## Task ID
{task_id}

## Role
CM

## Workflow Type
release

## Constraints
- cm_operation: {operation}

## Release Version
{version}
{extra}"""

_STATUS = """# Status

## Task
{task_id}

## Participant
Claude

## Role
CM

## Model
{model}

## State
{state}

## Summary
{summary}

## Artifacts
none

## Blockers
{blockers}

## Needs Human
{needs_human}

## Next Recommended Step
Claude should read task README.md and begin work.

## Instruction Conflicts
none
"""


def _layout(
    kanban_root: pathlib.Path, project: str, task_id: str, operation: str, version: str, readme_extra: str
) -> pathlib.Path:
    task_dir = kanban_root / "projects" / project / "tasks" / task_id
    (task_dir / "logs").mkdir(parents=True, exist_ok=True)
    (task_dir / "README.md").write_text(
        _README.format(operation=operation, task_id=task_id, version=version, extra=readme_extra), encoding="utf-8"
    )
    return task_dir


def write_scripted_task(
    kanban_root: pathlib.Path,
    project: str,
    task_id: str,
    exit_code: int,
    *,
    operation: str = "release",
    version: str = "v1.0.0",
    readme_extra: str = "",
) -> pathlib.Path:
    """Record a scripted *operation* run of *task_id* that exited *exit_code*; return its status.md.

    *exit_code* is one the run records (a key of :data:`EXIT_STATES`);
    *readme_extra* is appended to the README (a ``## Prerequisites``
    section, say). The project folder must already exist.
    """
    task_dir = _layout(kanban_root, project, task_id, operation, version, readme_extra)
    status = task_dir / "status.md"
    status.write_text(
        _STATUS.format(
            task_id=task_id,
            model="claude-test-model",
            state="WORKING",
            summary="Promoted from WAITING to BACKLOG by wake script: prerequisites satisfied.",
            blockers="none",
            needs_human="no",
        ),
        encoding="utf-8",
    )
    if exit_code in (4, 5):
        ts.write_task_status(status, state=EXIT_STATES[exit_code])
    task = scripted_run.load_task(kanban_root, project, task_id, operation, after_run=True)
    task.log_path.write_text(HALT_LOG if exit_code == 7 else f"[cm-{operation}] exit {exit_code}\n", encoding="utf-8")
    result = scripted_run.record_outcome(task, exit_code)
    assert result.state == EXIT_STATES[exit_code], result
    return status


def write_agent_run_task(
    kanban_root: pathlib.Path,
    project: str,
    task_id: str,
    exit_code: int,
    *,
    operation: str = "release",
    version: str = "v1.0.0",
    readme_extra: str = "",
) -> pathlib.Path:
    """Write *task_id* as the CM agent leaves it after its *operation* script exited *exit_code*; return status.md.

    Exit 7 carries the same HALT triple in ``## Blockers`` as the scripted
    run records, and ``Needs Human: yes``.
    """
    task_dir = _layout(kanban_root, project, task_id, operation, version, readme_extra)
    blocked = exit_code == 7
    blockers = (
        "error: cm-release.trigger-4.pre-squash-hook\nmessage: The pre-squash hook failed.\n"
        "remedy: cat /srv/hooks/pre-squash.log"
        if blocked
        else "none"
    )
    status = task_dir / "status.md"
    status.write_text(
        _STATUS.format(
            task_id=task_id,
            model="claude-test-model",
            state=EXIT_STATES[exit_code],
            summary=f"Agent: CM, Model: claude-test-model. {operation} exited {exit_code}.",
            blockers=blockers,
            needs_human="yes" if blocked else "no",
        ),
        encoding="utf-8",
    )
    return status
