"""
test_prerequisite_archive_fallback.py
=====================================
Prerequisite resolution falls back to the project's archive for a task that
is no longer live, and treats an archived task as DONE.

Covered, every fixture in a sandbox kanban root under pytest's tmp_path:

  * ``archive.layout.archive_layout_for_tasks_dir`` maps a live
    ``<root>/projects/<project>/tasks`` directory to
    ``<root>/archive/<project>/`` and answers ``None`` for any other shape.
  * ``archive.lookup.archived_task_ids`` returns only IDs that have no live
    folder and are archived; a live folder always wins, even one with no
    status.md; malformed IDs and missing archives contribute nothing.
  * The module CLI verb ``archived_tasks`` prints exactly those IDs.
  * The wake gate ``check_prerequisites`` (team/scripts/lib/
    wake_task_id_gate.sh, sourced for real) resolves an archived
    prerequisite as DONE, reads a live prerequisite from its live status.md
    first, still reports a prerequisite that is neither live nor archived
    as MISSING, and keeps MISSING when the archive lookup itself fails.
  * Sourcing the gate keeps a pp_run_ops the caller defined first (a
    wrapper or a test stub) as the active definition, and its archive
    lookup goes through that definition; with none defined first, the gate
    loads pp_run_ops.sh itself and an archived prerequisite still resolves.
  * A human-approval gate prerequisite (``HUMAN-APPROVE-vX.Y.Z-NNN``) is met
    only at DONE: WONT-DO (its reject command), BLOCKED or pending prints
    ``<id>:<STATE>`` and holds the waiter, a missing one stays MISSING even
    with an archived copy, and an ordinary WONT-DO prerequisite beside it
    is still met. Which gates count is release.sh's per-cut rule
    (approval_gate's ``standing``, given the project's release-state.md): a
    gate of an earlier cut of the open version that no cancel retired
    neither meets nor holds, and a gate a cancel retired prints
    ``<id>:RETIRED`` whatever its State and whatever cut is open, its own
    version opened again included.
  * The existing WAITING re-check (``recheck_waiting_tasks``,
    wake_task_state.sh) promotes a WAITING task whose prerequisite was
    archived to BACKLOG, keeps a release whose approval gate was rejected
    WAITING, and promotes one whose ordinary prerequisite is WONT-DO.
  * ``ops.rc_state`` check d does not report an archived prerequisite as a
    dangling reference, and still reports one that is neither live nor
    archived. It reads canonical task folders and ids (legacy ``CLAUDE-``
    prefix optional) and ``HUMAN-APPROVE`` gate ids; checks b and c read
    canonical task folders too.
  * ``ops.rc_state`` check f resolves a BUG-/PRIORITY- id a requirements
    bundle lists to its archived file when the live folder has none, names
    it as archived, reads a live file first even when an archived copy
    exists, and still reports an id in neither place as an ERROR naming
    both places; with no archive (or a tree outside the live-project shape)
    the ERROR reads as before.

Nothing here reads or writes the live install: every subprocess gets
KANBAN_ROOT and PGAI_AGENT_KANBAN_ROOT_PATH pointing at the sandbox, and
the archive the code consults is derived from the sandbox TASKS_ROOT.
"""

from __future__ import annotations

import os
import pathlib
import subprocess
import sys
import textwrap

import pytest

from pgai_agent_kanban.archive import archive_layout_for_tasks_dir, archived_task_ids
from pgai_agent_kanban.ops.rc_state import (
    _bundle_findings,
    _prerequisite_findings,
    _queue_folder_findings,
    _state_marker_findings,
)
from tests.fixtures import scripted_task_status

_TEAM_DIR = pathlib.Path(__file__).resolve().parents[2]
_LIB = _TEAM_DIR / "scripts" / "lib"
_TASK_ID_GATE = _LIB / "wake_task_id_gate.sh"
_WAKE_TASK_STATE = _LIB / "wake_task_state.sh"

_PROJECT = "demo-project"
_ARCHIVED_ID = "CM-20260101-001-open-rc"
_LIVE_ID = "CODER-20260101-002-live-work"
_GONE_ID = "CODER-20260101-003-never-existed"
_WAITER_ID = "CODER-20260101-005-waits-on-prereqs"


# ---------------------------------------------------------------------------
# Sandbox helpers
# ---------------------------------------------------------------------------


def _kanban(tmp_path: pathlib.Path) -> pathlib.Path:
    root = tmp_path / "kanban"
    (root / "projects" / _PROJECT / "tasks" / "queues").mkdir(parents=True)
    (root / "tmp").mkdir()
    return root


def _live_tasks(root: pathlib.Path) -> pathlib.Path:
    return root / "projects" / _PROJECT / "tasks"


def _archive_tasks(root: pathlib.Path) -> pathlib.Path:
    return root / "archive" / _PROJECT / "tasks"


def _write_status(task_dir: pathlib.Path, state: str) -> pathlib.Path:
    task_dir.mkdir(parents=True, exist_ok=True)
    status = task_dir / "status.md"
    status.write_text(f"# Status\n\n## State\n{state}\n\n## Summary\nfixture.\n\n## Blockers\nnone\n", encoding="utf-8")
    return status


def _write_readme(task_dir: pathlib.Path, prerequisites: list[str]) -> pathlib.Path:
    task_dir.mkdir(parents=True, exist_ok=True)
    body = "\n".join(f"- {p}" for p in prerequisites) if prerequisites else "none"
    readme = task_dir / "README.md"
    readme.write_text(f"# Task\n\n## Prerequisites\n{body}\n\n## Goal\nfixture\n", encoding="utf-8")
    return readme


def _archive_task(root: pathlib.Path, task_id: str, state: str = "DONE") -> pathlib.Path:
    return _write_status(_archive_tasks(root) / task_id, state).parent


def _bash_header(
    root: pathlib.Path, tasks_root: pathlib.Path, backlog: pathlib.Path | None = None, before_source: str = ""
) -> str:
    """Point every inherited root at the sandbox, then source the real gate.

    The two pre-resolved exports are cleared rather than repointed, per the
    live-install-safety rule; PGAI_PROJECT_NAME is cleared so a refusal has
    no project ledger to record into. *before_source* is bash run after the
    sandbox is set up and before the gate (or wake_task_state.sh) is
    sourced — where a caller's own pp_run_ops would already be defined.
    """
    source_lib = _WAKE_TASK_STATE if backlog is not None else _TASK_ID_GATE
    return textwrap.dedent(f"""\
        #!/usr/bin/env bash
        set -uo pipefail
        unset PGAI_TASKS_DIR PGAI_PROJECT_ROOT PGAI_PROJECT_NAME
        export KANBAN_ROOT="{root}"
        export PGAI_AGENT_KANBAN_ROOT_PATH="{root}"
        export PGAI_AGENT_KANBAN_TEMP_DIR="{root / 'tmp'}"
        TASKS_ROOT="{tasks_root}"
        BACKLOG="{backlog or ''}"
        log() {{ printf 'LOG: %s\\n' "$*"; }}
        get_release_state_field() {{ echo none; }}
    """) + before_source + f'source "{source_lib}"\n'


def _run(tmp_path: pathlib.Path, script: str) -> subprocess.CompletedProcess:
    script_path = tmp_path / "run_script.sh"
    script_path.write_text(script, encoding="utf-8")
    return subprocess.run(
        ["bash", str(script_path)],
        capture_output=True,
        text=True,
        timeout=60,
        cwd=str(tmp_path),
        stdin=subprocess.DEVNULL,
    )


def _check(
    tmp_path: pathlib.Path, root: pathlib.Path, readme: pathlib.Path, prelude: str = "", before_source: str = ""
) -> tuple[list[str], str]:
    """Run check_prerequisites on *readme*; return (stdout lines, stderr)."""
    script = _bash_header(root, _live_tasks(root), before_source=before_source) + prelude + textwrap.dedent(f"""\
        check_prerequisites "{readme}"
        echo "rc=$?"
    """)
    result = _run(tmp_path, script)
    return result.stdout.splitlines(), result.stderr


# ---------------------------------------------------------------------------
# layout / lookup
# ---------------------------------------------------------------------------


def test_live_tasks_directory_maps_to_its_own_kanban_roots_archive(tmp_path: pathlib.Path) -> None:
    layout = archive_layout_for_tasks_dir(tmp_path / "projects" / _PROJECT / "tasks")
    assert layout is not None
    assert layout.root == tmp_path / "archive" / _PROJECT
    assert layout.tasks == tmp_path / "archive" / _PROJECT / "tasks"


@pytest.mark.parametrize(
    "relative",
    [
        "tasks",
        "projects/tasks",
        f"elsewhere/{_PROJECT}/tasks",
        f"projects/{_PROJECT}/queues",
        "projects/Bad_Name/tasks",
    ],
    ids=["single-project-root", "no-project", "not-under-projects", "not-tasks", "unsafe-project-name"],
)
def test_tasks_directory_outside_the_live_project_shape_has_no_archive(tmp_path: pathlib.Path, relative: str) -> None:
    assert archive_layout_for_tasks_dir(tmp_path / relative) is None


def test_archived_task_ids_returns_only_archived_tasks_with_no_live_folder(tmp_path: pathlib.Path) -> None:
    root = _kanban(tmp_path)
    _archive_task(root, _ARCHIVED_ID)
    _write_status(_live_tasks(root) / _LIVE_ID, "WORKING")
    _archive_task(root, _LIVE_ID)  # an archived copy never shadows a live folder
    ids = [_GONE_ID, _ARCHIVED_ID, _LIVE_ID, _ARCHIVED_ID, "../x", ".."]
    assert archived_task_ids(_live_tasks(root), ids) == [_ARCHIVED_ID]


def test_live_folder_without_status_is_never_answered_from_the_archive(tmp_path: pathlib.Path) -> None:
    root = _kanban(tmp_path)
    (_live_tasks(root) / _ARCHIVED_ID).mkdir()
    _archive_task(root, _ARCHIVED_ID)
    assert (
        archived_task_ids(_live_tasks(root), [_ARCHIVED_ID]) == []
    ), "a live folder whose status.md is missing is unreadable live state; fail closed, not DONE"


def test_archived_task_ids_with_no_archive_directory_is_empty(tmp_path: pathlib.Path) -> None:
    root = _kanban(tmp_path)
    assert archived_task_ids(_live_tasks(root), [_ARCHIVED_ID, _GONE_ID]) == []


def test_archived_tasks_cli_prints_archived_ids_one_per_line(tmp_path: pathlib.Path) -> None:
    root = _kanban(tmp_path)
    _archive_task(root, _ARCHIVED_ID)
    env = {k: v for k, v in os.environ.items() if k not in ("PGAI_TASKS_DIR", "PGAI_PROJECT_ROOT")}
    env.update({"KANBAN_ROOT": str(root), "PGAI_AGENT_KANBAN_ROOT_PATH": str(root), "PYTHONPATH": str(_TEAM_DIR)})
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "pgai_agent_kanban.archive",
            "archived_tasks",
            "--tasks-root",
            str(_live_tasks(root)),
            _GONE_ID,
            _ARCHIVED_ID,
        ],
        capture_output=True,
        text=True,
        timeout=60,
        env=env,
        cwd=str(tmp_path),
        stdin=subprocess.DEVNULL,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == f"{_ARCHIVED_ID}\n"


# ---------------------------------------------------------------------------
# wake gate: check_prerequisites
# ---------------------------------------------------------------------------


def test_archived_prerequisite_resolves_as_done(tmp_path: pathlib.Path) -> None:
    root = _kanban(tmp_path)
    _archive_task(root, _ARCHIVED_ID)
    readme = _write_readme(_live_tasks(root) / _WAITER_ID, [_ARCHIVED_ID])
    lines, stderr = _check(tmp_path, root, readme)
    assert lines == ["rc=0"], f"an archived prerequisite must count as DONE\nstderr={stderr}"


def test_live_prerequisite_is_read_from_live_status_before_the_archive(tmp_path: pathlib.Path) -> None:
    root = _kanban(tmp_path)
    _write_status(_live_tasks(root) / _LIVE_ID, "WORKING")
    _archive_task(root, _LIVE_ID, "DONE")
    _archive_task(root, _ARCHIVED_ID)
    readme = _write_readme(_live_tasks(root) / _WAITER_ID, [_ARCHIVED_ID, _LIVE_ID])
    lines, stderr = _check(tmp_path, root, readme)
    assert lines == [
        f"{_LIVE_ID}:WORKING",
        "rc=1",
    ], f"the live WORKING state must win over an archived DONE copy\nstderr={stderr}"


def test_prerequisite_neither_live_nor_archived_is_still_missing(tmp_path: pathlib.Path) -> None:
    root = _kanban(tmp_path)
    _archive_task(root, _ARCHIVED_ID)
    readme = _write_readme(_live_tasks(root) / _WAITER_ID, [_ARCHIVED_ID, _GONE_ID])
    lines, stderr = _check(tmp_path, root, readme)
    assert lines == [f"{_GONE_ID}:MISSING", "rc=1"], stderr


def test_missing_prerequisite_with_no_archive_reads_as_before(tmp_path: pathlib.Path) -> None:
    root = _kanban(tmp_path)
    readme = _write_readme(_live_tasks(root) / _WAITER_ID, [_GONE_ID])
    lines, stderr = _check(tmp_path, root, readme)
    assert lines == [f"{_GONE_ID}:MISSING", "rc=1"], stderr


def test_failed_archive_lookup_keeps_the_prerequisite_unsatisfied(tmp_path: pathlib.Path) -> None:
    root = _kanban(tmp_path)
    _archive_task(root, _ARCHIVED_ID)
    readme = _write_readme(_live_tasks(root) / _WAITER_ID, [_ARCHIVED_ID])
    lines, stderr = _check(tmp_path, root, readme, prelude="pp_run_ops() { return 4; }\n")
    assert lines == [f"{_ARCHIVED_ID}:MISSING", "rc=1"], f"a lookup fault must fail closed\nstderr={stderr}"
    assert "archive lookup for missing prerequisites" in stderr and "exited 4" in stderr, stderr


def test_malformed_prerequisite_is_not_satisfied_by_the_archive(tmp_path: pathlib.Path) -> None:
    root = _kanban(tmp_path)
    _archive_task(root, _ARCHIVED_ID)
    readme = _write_readme(_live_tasks(root) / _WAITER_ID, [_ARCHIVED_ID, "../x"])
    lines, _stderr = _check(tmp_path, root, readme)
    assert lines == ["../x:MALFORMED", "rc=1"]


# ---------------------------------------------------------------------------
# wake gate: a human-approval gate prerequisite is met only at DONE
# ---------------------------------------------------------------------------

_GATE_ID = "HUMAN-APPROVE-v1.0.0-007"
_ABANDONED_ID = "CODER-20260101-004-abandoned"


@pytest.mark.parametrize(
    "gate_state, expected",
    [
        ("DONE", ["rc=0"]),
        ("WONT-DO", [f"{_GATE_ID}:WONT-DO", "rc=1"]),
        ("BLOCKED", [f"{_GATE_ID}:BLOCKED", "rc=1"]),
        ("WAITING", [f"{_GATE_ID}:WAITING", "rc=1"]),
        ("BACKLOG", [f"{_GATE_ID}:BACKLOG", "rc=1"]),
    ],
    ids=["approved", "rejected", "blocked", "waiting", "backlog"],
)
def test_approval_gate_prerequisite_is_met_only_when_done(
    tmp_path: pathlib.Path, gate_state: str, expected: list[str]
) -> None:
    root = _kanban(tmp_path)
    _write_status(_live_tasks(root) / _GATE_ID, gate_state)
    _write_status(_live_tasks(root) / _ABANDONED_ID, "WONT-DO")
    readme = _write_readme(_live_tasks(root) / _WAITER_ID, [_ABANDONED_ID, _GATE_ID])
    lines, stderr = _check(tmp_path, root, readme)
    assert lines == expected, f"only DONE meets an approval gate; WONT-DO still meets an ordinary task\nstderr={stderr}"
    assert "malformed-task-id" not in stderr, stderr


def test_ordinary_wont_do_prerequisite_is_still_met(tmp_path: pathlib.Path) -> None:
    root = _kanban(tmp_path)
    _write_status(_live_tasks(root) / _ABANDONED_ID, "WONT-DO")
    readme = _write_readme(_live_tasks(root) / _WAITER_ID, [_ABANDONED_ID])
    lines, stderr = _check(tmp_path, root, readme)
    assert lines == ["rc=0"], stderr


def test_missing_approval_gate_is_not_met_by_an_archived_copy(tmp_path: pathlib.Path) -> None:
    root = _kanban(tmp_path)
    _archive_task(root, _GATE_ID, "WONT-DO")
    readme = _write_readme(_live_tasks(root) / _WAITER_ID, [_GATE_ID])
    lines, stderr = _check(tmp_path, root, readme)
    assert lines == [f"{_GATE_ID}:MISSING", "rc=1"], stderr


def _gate_readme(root: pathlib.Path, *, open_task: str = "none", retired: bool = False) -> None:
    """The gate's README: the open task of its cut and, when *retired*, a ## Retired section."""
    text = f"# Task\n\n## Release Version\nv1.0.0\n\n## RC Open Task\n{open_task}\n"
    if retired:
        text += "\n## Retired\n2026-01-02T00:00:00+00:00 -- retired when rc/v1.0.0 was cancelled\n"
    (_live_tasks(root) / _GATE_ID / "README.md").write_text(text, encoding="utf-8")


def _release_state(root: pathlib.Path, active: str, opened_by: str = "CM-20260105-001-open-rc-1-0-0") -> None:
    (root / "projects" / _PROJECT / "release-state.md").write_text(
        f"# Release State\n\n## Active RC\n{active}\n\n## RC Opened At\n2026-01-05T00:00:00+00:00\n\n"
        f"## RC Opened By Task\n{opened_by}\n",
        encoding="utf-8",
    )


@pytest.mark.parametrize("gate_state", ["DONE", "WONT-DO", "WAITING"])
@pytest.mark.parametrize("active", ["none", "v2.0.0", None, "v1.0.0"])
def test_a_retired_gate_holds_its_cancelled_cuts_task_whatever_its_state(
    tmp_path: pathlib.Path, gate_state: str, active: str | None
) -> None:
    # Active RC v1.0.0 is the gate's own version opened again after the cancel.
    root = _kanban(tmp_path)
    _write_status(_live_tasks(root) / _GATE_ID, gate_state)
    _gate_readme(root, open_task="CM-20260101-001-open-rc-1-0-0", retired=True)
    if active is not None:
        _release_state(root, active)
    readme = _write_readme(_live_tasks(root) / _WAITER_ID, [_GATE_ID])
    lines, stderr = _check(tmp_path, root, readme)
    assert lines == [f"{_GATE_ID}:RETIRED", "rc=1"], stderr


@pytest.mark.parametrize("gate_state", ["DONE", "WONT-DO", "WAITING"])
def test_an_earlier_cuts_gate_neither_meets_nor_holds_a_later_open_cut(
    tmp_path: pathlib.Path, gate_state: str
) -> None:
    root = _kanban(tmp_path)
    _write_status(_live_tasks(root) / _GATE_ID, gate_state)
    _gate_readme(root, open_task="CM-20260101-001-open-rc-1-0-0")
    _release_state(root, "v1.0.0")
    _write_status(_live_tasks(root) / _ABANDONED_ID, "WAITING")
    readme = _write_readme(_live_tasks(root) / _WAITER_ID, [_GATE_ID, _ABANDONED_ID])
    lines, stderr = _check(tmp_path, root, readme)
    assert lines == [f"{_ABANDONED_ID}:WAITING", "rc=1"], stderr
    assert f"approval gate {_GATE_ID} is of an earlier cut than the open one" in stderr, stderr


@pytest.mark.parametrize(("gate_state", "expected"), [("DONE", ["rc=0"]), ("WONT-DO", [f"{_GATE_ID}:WONT-DO", "rc=1"])])
def test_the_open_cuts_own_gate_decides_as_before(tmp_path: pathlib.Path, gate_state: str, expected: list[str]) -> None:
    root = _kanban(tmp_path)
    _write_status(_live_tasks(root) / _GATE_ID, gate_state)
    _gate_readme(root, open_task="CM-20260105-001-open-rc-1-0-0")
    _release_state(root, "v1.0.0")
    readme = _write_readme(_live_tasks(root) / _WAITER_ID, [_GATE_ID])
    lines, stderr = _check(tmp_path, root, readme)
    assert lines == expected, stderr


def test_recheck_keeps_a_rejected_release_waiting_and_promotes_an_ordinary_wont_do_waiter(
    tmp_path: pathlib.Path,
) -> None:
    root = _kanban(tmp_path)
    tasks = _live_tasks(root)
    _write_status(tasks / _GATE_ID, "WONT-DO")
    _write_status(tasks / _ABANDONED_ID, "WONT-DO")
    release_id = "CM-20260101-009-release-1-0-0"
    release_status = _write_status(tasks / release_id, "WAITING")
    _write_readme(tasks / release_id, [_GATE_ID])
    waiter_status = _write_status(tasks / _WAITER_ID, "WAITING")
    _write_readme(tasks / _WAITER_ID, [_ABANDONED_ID])
    backlog = tasks / "queues" / "cm_backlog.md"
    backlog.write_text(
        f"# CM Backlog\n\n- [W] {release_id} — release v1.0.0\n- [W] {_WAITER_ID} — waits on an abandoned task\n",
        encoding="utf-8",
    )

    result = _run(tmp_path, _bash_header(root, tasks, backlog) + "recheck_waiting_tasks\n")

    assert result.returncode == 0, f"stdout={result.stdout}\nstderr={result.stderr}"
    assert "## State\nWAITING" in release_status.read_text(encoding="utf-8"), "a rejected gate must hold its release"
    assert "## State\nBACKLOG" in waiter_status.read_text(encoding="utf-8"), result.stdout + result.stderr
    queue = backlog.read_text(encoding="utf-8")
    assert f"- [W] {release_id}" in queue and f"- [ ] {_WAITER_ID}" in queue, queue


# ---------------------------------------------------------------------------
# wake gate: loading the gate keeps a caller's pp_run_ops
# ---------------------------------------------------------------------------

_STUB_MARKER = "STUB-PP-RUN-OPS"


def test_loading_the_gate_keeps_an_already_defined_pp_run_ops(tmp_path: pathlib.Path) -> None:
    root = _kanban(tmp_path)
    stub = f'pp_run_ops() {{ echo "{_STUB_MARKER} $*"; }}\n'
    script = _bash_header(root, _live_tasks(root), before_source=stub) + textwrap.dedent("""\
        pp_run_ops pgai_agent_kanban.archive archived_tasks
        declare -f pp_run_ops
    """)
    result = _run(tmp_path, script)
    assert result.returncode == 0, f"stdout={result.stdout}\nstderr={result.stderr}"
    lines = result.stdout.splitlines()
    assert (
        lines[0] == f"{_STUB_MARKER} pgai_agent_kanban.archive archived_tasks"
    ), f"sourcing the gate must leave the caller's pp_run_ops active\nstdout={result.stdout}\nstderr={result.stderr}"
    assert (
        _STUB_MARKER in result.stdout.split("pp_run_ops ()", 1)[1]
    ), f"the active pp_run_ops definition must still be the stub\nstdout={result.stdout}"


def test_archive_lookup_goes_through_a_pp_run_ops_defined_before_the_gate(tmp_path: pathlib.Path) -> None:
    # Nothing is archived on disk: only the caller's stub can answer that the
    # prerequisite is archived, so rc=0 proves the gate called the stub.
    root = _kanban(tmp_path)
    readme = _write_readme(_live_tasks(root) / _WAITER_ID, [_ARCHIVED_ID])
    stub = f'pp_run_ops() {{ echo "{_ARCHIVED_ID}"; }}\n'
    lines, stderr = _check(tmp_path, root, readme, before_source=stub)
    assert lines == ["rc=0"], f"the archive lookup must use the caller's pp_run_ops\nstderr={stderr}"


def test_archived_prerequisite_resolves_as_done_when_pp_run_ops_was_not_loaded_first(tmp_path: pathlib.Path) -> None:
    root = _kanban(tmp_path)
    _archive_task(root, _ARCHIVED_ID)
    readme = _write_readme(_live_tasks(root) / _WAITER_ID, [_ARCHIVED_ID])
    no_helper = textwrap.dedent("""\
        unset -f pp_run_ops pp_pythonpath 2>/dev/null
        if declare -F pp_run_ops >/dev/null; then echo "pp_run_ops defined before the gate"; exit 99; fi
    """)
    lines, stderr = _check(tmp_path, root, readme, before_source=no_helper)
    assert lines == ["rc=0"], f"the gate must load pp_run_ops itself when no caller defined it\nstderr={stderr}"


def test_waiting_task_with_archived_prerequisite_is_promoted_to_backlog(tmp_path: pathlib.Path) -> None:
    root = _kanban(tmp_path)
    tasks = _live_tasks(root)
    _archive_task(root, _ARCHIVED_ID)
    waiting_status = _write_status(tasks / _WAITER_ID, "WAITING")
    _write_readme(tasks / _WAITER_ID, [_ARCHIVED_ID])
    held_id = "CODER-20260101-006-waits-on-nothing-real"
    held_status = _write_status(tasks / held_id, "WAITING")
    _write_readme(tasks / held_id, [_GONE_ID])
    backlog = tasks / "queues" / "coder_backlog.md"
    backlog.write_text(
        f"# Coder Backlog\n\n- [W] {_WAITER_ID} — waits on an archived task\n"
        f"- [W] {held_id} — waits on a task that never existed\n",
        encoding="utf-8",
    )

    result = _run(tmp_path, _bash_header(root, tasks, backlog) + "recheck_waiting_tasks\n")

    assert result.returncode == 0, f"stdout={result.stdout}\nstderr={result.stderr}"
    assert "## State\nBACKLOG" in waiting_status.read_text(encoding="utf-8"), result.stdout + result.stderr
    assert "## State\nWAITING" in held_status.read_text(
        encoding="utf-8"
    ), "a prerequisite that is neither live nor archived must keep its task WAITING"
    queue = backlog.read_text(encoding="utf-8")
    assert f"- [ ] {_WAITER_ID}" in queue and f"- [W] {held_id}" in queue, queue
    assert "promoted 1 task(s)" in result.stdout


# ---------------------------------------------------------------------------
# A CM task the wake scripted, as waiter and as prerequisite
# ---------------------------------------------------------------------------

_WRITERS = {
    "agent-run": scripted_task_status.write_agent_run_task,
    "scripted": scripted_task_status.write_scripted_task,
}
_TESTER_ID = "TESTER-20260101-008-verify-1-0-0"
_RELEASE_ID = "CM-20260101-009-release-1-0-0"
_OPEN_RC_ID = "CM-20260101-001-open-rc-1-0-0"


def _scripted_kanban(tmp_path: pathlib.Path, monkeypatch) -> pathlib.Path:
    """The sandbox root with a project.cfg, the environment pointed at it for the recording run."""
    root = _kanban(tmp_path)
    (root / "projects" / _PROJECT / "project.cfg").write_text(
        "[project]\nbranch_prefix = ai_\npush_to_remote = false\n", encoding="utf-8"
    )
    monkeypatch.setenv("KANBAN_ROOT", str(root))
    monkeypatch.setenv("PGAI_AGENT_KANBAN_ROOT_PATH", str(root))
    return root


def _recheck(tmp_path: pathlib.Path, root: pathlib.Path, backlog: pathlib.Path) -> subprocess.CompletedProcess:
    result = _run(tmp_path, _bash_header(root, _live_tasks(root), backlog) + "recheck_waiting_tasks\n")
    assert result.returncode == 0, f"stdout={result.stdout}\nstderr={result.stderr}"
    return result


@pytest.mark.parametrize("ran", sorted(_WRITERS))
def test_a_release_left_waiting_by_exit_4_returns_to_backlog_once_its_requeued_tester_task_is_done(
    tmp_path: pathlib.Path, monkeypatch, ran: str
) -> None:
    """The TESTER hand-off: a release task the release script left WAITING (exit 4, verification
    requeued), scripted or agent-run, stays WAITING while its TESTER prerequisite is BACKLOG and
    the WAITING re-check returns it to BACKLOG, marker and all, once that task is DONE."""
    root = _scripted_kanban(tmp_path, monkeypatch)
    tasks = _live_tasks(root)
    tester_status = _write_status(tasks / _TESTER_ID, "BACKLOG")
    release_status = _WRITERS[ran](
        root, _PROJECT, _RELEASE_ID, 4, readme_extra=f"\n## Prerequisites\n- {_TESTER_ID}\n"
    )
    backlog = tasks / "queues" / "cm_backlog.md"
    backlog.write_text(f"# CM Backlog\n\n- [W] {_RELEASE_ID} — release v1.0.0\n", encoding="utf-8")

    _recheck(tmp_path, root, backlog)
    held = release_status.read_text(encoding="utf-8")
    tester_status.write_text(tester_status.read_text(encoding="utf-8").replace("BACKLOG", "DONE"), "utf-8")
    promoted = _recheck(tmp_path, root, backlog)

    assert "## State\nWAITING" in held
    assert "## State\nBACKLOG" in release_status.read_text(encoding="utf-8"), promoted.stdout
    assert f"- [ ] {_RELEASE_ID}" in backlog.read_text(encoding="utf-8")
    assert "promoted 1 task(s)" in promoted.stdout


@pytest.mark.parametrize("ran", sorted(_WRITERS))
@pytest.mark.parametrize("exit_code, satisfied", [(0, True), (5, True), (7, False)])
def test_a_scripted_cm_prerequisite_is_read_from_its_recorded_state(
    tmp_path: pathlib.Path, monkeypatch, ran: str, exit_code: int, satisfied: bool
) -> None:
    """check_prerequisites reads an open-rc prerequisite the wake scripted as it reads the agent-run
    one: DONE (exit 0) and WONT-DO (exit 5) satisfy a waiter, BLOCKED (exit 7) holds it."""
    root = _scripted_kanban(tmp_path, monkeypatch)
    _WRITERS[ran](root, _PROJECT, _OPEN_RC_ID, exit_code, operation="open-rc")
    readme = _write_readme(_live_tasks(root) / _WAITER_ID, [_OPEN_RC_ID])

    lines, stderr = _check(tmp_path, root, readme)

    assert (lines[-1] == "rc=0") is satisfied, f"{lines}\n{stderr}"


# ---------------------------------------------------------------------------
# ops.rc_state check d
# ---------------------------------------------------------------------------


def test_rc_state_does_not_report_an_archived_prerequisite_as_dangling(tmp_path: pathlib.Path) -> None:
    root = _kanban(tmp_path)
    tasks = _live_tasks(root)
    archived = "CLAUDE-CM-20260101-001-open-rc"
    gone = "CLAUDE-CODER-20260101-009-never-existed"
    _archive_task(root, archived)
    _write_status(tasks / "CLAUDE-CODER-20260101-004-dependant", "WAITING")
    _write_readme(tasks / "CLAUDE-CODER-20260101-004-dependant", [archived, gone])

    findings = list(_prerequisite_findings(tasks))

    errors = [message for severity, message in findings if severity == "ERROR"]
    assert len(errors) == 1 and gone in errors[0], findings
    assert not any(archived in message for message in errors), "an archived prerequisite is not dangling"
    assert ("OK", "Prerequisites: 1 reference(s) resolved to archived (finished) tasks") in findings


def test_rc_state_reports_a_dangling_canonical_prerequisite_beside_a_legacy_one(tmp_path: pathlib.Path) -> None:
    tasks = _live_tasks(_kanban(tmp_path))
    canonical_gone = "CODER-20261125-999-does-not-exist"
    legacy_gone = "CLAUDE-CODER-20261125-998-gone"
    _write_readme(tasks / "CODER-20261125-002-x", [canonical_gone])
    _write_readme(tasks / "CLAUDE-CODER-20261125-003-y", [legacy_gone])

    errors = [message for severity, message in _prerequisite_findings(tasks) if severity == "ERROR"]

    assert len(errors) == 2, errors
    assert [m for m in errors if f"in CODER-20261125-002-x README — '{canonical_gone}'" in m], errors
    assert [m for m in errors if f"in CLAUDE-CODER-20261125-003-y README — '{legacy_gone}'" in m], errors


def test_rc_state_resolves_a_live_canonical_prerequisite(tmp_path: pathlib.Path) -> None:
    tasks = _live_tasks(_kanban(tmp_path))
    _write_status(tasks / _LIVE_ID, "DONE")
    _write_readme(tasks / _WAITER_ID, [f"`{_LIVE_ID}` (the work it builds on)."])

    assert list(_prerequisite_findings(tasks)) == [("OK", "Prerequisites: 1 reference(s) resolved")]


@pytest.mark.parametrize("gate_folder", [True, False], ids=["gate-folder-live", "gate-folder-absent"])
def test_rc_state_reads_an_approval_gate_prerequisite(tmp_path: pathlib.Path, gate_folder: bool) -> None:
    tasks = _live_tasks(_kanban(tmp_path))
    gate = "HUMAN-APPROVE-v3.31.2-001"
    if gate_folder:
        _write_status(tasks / gate, "BACKLOG")
    _write_readme(tasks / _WAITER_ID, [gate])

    findings = list(_prerequisite_findings(tasks))

    errors = [message for severity, message in findings if severity == "ERROR"]
    if gate_folder:
        assert errors == [] and ("OK", "Prerequisites: 1 reference(s) resolved") in findings, findings
    else:
        assert len(errors) == 1 and f"'{gate}' has no task folder" in errors[0], findings


def test_rc_state_checks_b_and_c_read_canonical_task_folders(tmp_path: pathlib.Path) -> None:
    tasks = _live_tasks(_kanban(tmp_path))
    unqueued, queued = "CODER-20261125-002-x", "CODER-20261125-004-z"
    _write_status(tasks / unqueued, "WORKING")
    _write_status(tasks / queued, "WORKING")
    queue = tasks / "queues" / "coder_backlog.md"
    queue.write_text(f"- [ ] {queued}\n- [ ] BUG-1697-not-a-task-folder\n", encoding="utf-8")

    check_b = list(_queue_folder_findings(tasks, [queue]))
    check_c = list(_state_marker_findings(tasks, [queue]))

    assert ("WARN", (
        f"Task folder {unqueued} (state: WORKING) has no matching queue entry — tasks/queues may be out of sync"
    )) in check_b, check_b
    assert not any("BUG-1697" in message for _severity, message in check_b), "a BUG- id is not a task folder"
    assert [severity for severity, message in check_c if queued in message] == ["ERROR"], check_c


# ---------------------------------------------------------------------------
# ops.rc_state check f
# ---------------------------------------------------------------------------

_BUNDLE = "v1.0.1-bugfix-bundle-x.md"


def _bundle_tree(project_root: pathlib.Path, items: list[str]) -> pathlib.Path:
    """A done requirements bundle listing *items*, and empty live bugs/ and priority/ folders."""
    (project_root / "bugs").mkdir(parents=True, exist_ok=True)
    (project_root / "priority").mkdir(parents=True, exist_ok=True)
    req = project_root / "requirements" / _BUNDLE
    req.parent.mkdir(parents=True, exist_ok=True)
    listed = "\n".join(f"- {item}" for item in items)
    req.write_text(f"# Bundle\n\n## Status\ndone\n\n## Bundled Items\n{listed}\n", encoding="utf-8")
    return req


def _put(path: pathlib.Path) -> pathlib.Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("# item\n", encoding="utf-8")
    return path


def _check_f(project_root: pathlib.Path, req: pathlib.Path) -> list[tuple[str, str]]:
    queues = project_root / "tasks" / "queues"
    return list(
        _bundle_findings(
            project_root / "priority",
            project_root / "bugs",
            queues / "priority_backlog.md",
            queues / "bug_backlog.md",
            [req],
        )
    )


def test_check_f_resolves_an_archived_bug_and_still_errors_on_one_in_neither_place(tmp_path: pathlib.Path) -> None:
    root = _kanban(tmp_path)
    project_root = root / "projects" / _PROJECT
    req = _bundle_tree(project_root, ["BUG-0001-gone.md", "BUG-0002-nowhere.md"])
    archived = _put(root / "archive" / _PROJECT / "bugs" / "BUG-0001-gone.md")

    findings = _check_f(project_root, req)

    errors = [message for severity, message in findings if severity == "ERROR"]
    assert errors == [
        f"Bundle invariant: {_BUNDLE} references BUG-0002-nowhere but no matching file found in "
        f"{project_root / 'bugs'} or in the archive {root / 'archive' / _PROJECT / 'bugs'}"
    ], findings
    assert ("OK", f"Bundle ref archived: BUG-0001-gone -> {archived} (in {_BUNDLE})") in findings
    assert ("OK", "Bundle invariants: 1 reference(s) resolved to archived items") in findings


def test_check_f_resolves_an_archived_priority(tmp_path: pathlib.Path) -> None:
    root = _kanban(tmp_path)
    project_root = root / "projects" / _PROJECT
    req = _bundle_tree(project_root, ["PRIORITY-0007-shipped.md"])
    archived = _put(root / "archive" / _PROJECT / "priority" / "PRIORITY-0007-shipped.md")

    findings = _check_f(project_root, req)

    assert not [message for severity, message in findings if severity == "ERROR"], findings
    assert ("OK", f"Bundle ref archived: PRIORITY-0007-shipped -> {archived} (in {_BUNDLE})") in findings


def test_check_f_reads_a_live_file_before_an_archived_copy(tmp_path: pathlib.Path) -> None:
    root = _kanban(tmp_path)
    project_root = root / "projects" / _PROJECT
    req = _bundle_tree(project_root, ["BUG-0003-both.md"])
    live = _put(project_root / "bugs" / "BUG-0003-both.md")
    _put(root / "archive" / _PROJECT / "bugs" / "BUG-0003-both.md")

    findings = _check_f(project_root, req)

    assert findings == [
        ("OK", f"Bundle ref exists: BUG-0003-both -> {live} (in {_BUNDLE})"),
        ("OK", "Bundle invariants: 1 reference(s) validated"),
    ]


def test_check_f_with_no_archive_directory_errors_as_before(tmp_path: pathlib.Path) -> None:
    root = _kanban(tmp_path)
    project_root = root / "projects" / _PROJECT
    req = _bundle_tree(project_root, ["BUG-0002-gone.md"])

    findings = _check_f(project_root, req)

    assert [message for severity, message in findings if severity == "ERROR"] == [
        f"Bundle invariant: {_BUNDLE} references BUG-0002-gone but no matching file found in "
        f"{project_root / 'bugs'} or in the archive {root / 'archive' / _PROJECT / 'bugs'}"
    ], findings
    assert not (root / "archive").exists(), "check f is read-only: it creates no archive directory"


def test_check_f_outside_the_live_project_shape_keeps_the_live_only_error(tmp_path: pathlib.Path) -> None:
    project_root = tmp_path / "single-project"
    req = _bundle_tree(project_root, ["BUG-0002-gone.md"])
    _put(tmp_path / "archive" / "single-project" / "bugs" / "BUG-0002-gone.md")

    findings = _check_f(project_root, req)

    assert [message for severity, message in findings if severity == "ERROR"] == [
        f"Bundle invariant: {_BUNDLE} references BUG-0002-gone but no matching file found in {project_root / 'bugs'}"
    ], findings
