"""Tests of team/pgai_agent_kanban/overwatch/halt_first.py: the HALT a repair writes and removes."""

from __future__ import annotations

import os
import pathlib
from types import SimpleNamespace

import pytest

from pgai_agent_kanban.ops.locks import HeldLock, acquire_lock, flock_held, repo_lock_path
from pgai_agent_kanban.overwatch import halt_first
from pgai_agent_kanban.overwatch.decision_wake import run_project
from pgai_agent_kanban.overwatch.halt_first import backup_file, run_halt_first, write_repair_halt
from pgai_agent_kanban.overwatch.halt_provenance import provenance_lines
from tests.fixtures.two_project import add_registered_project


def _halts(root: pathlib.Path) -> list[str]:
    return [path.relative_to(root).as_posix() for path in root.rglob("HALT")]


@pytest.mark.rule("HALT-05")
def test_a_repair_halts_its_own_project_only_and_names_itself(two_project_root):
    halt = two_project_root / "projects" / "project-a" / "HALT"

    seen = run_halt_first(
        two_project_root,
        "project-a",
        lambda: (_halts(two_project_root), halt.read_text(encoding="utf-8").splitlines()),
        op="reset-to-backlog",
    )

    halts, header = seen.value
    assert halts == ["projects/project-a/HALT"]
    assert "# halt-writer: overwatch-repair" in header
    assert any(line.startswith("# halt-reason: ") and "reset-to-backlog" in line for line in header)
    assert _halts(two_project_root) == []


def _touch(halt: pathlib.Path) -> None:
    halt.touch()


def _edit(halt: pathlib.Path) -> None:
    with halt.open("a", encoding="utf-8") as handle:
        handle.write("# keep this project stopped\n")


@pytest.mark.rule("HALT-04")
@pytest.mark.parametrize("operator_act", [_touch, _edit])
def test_a_halt_the_operator_touched_or_edited_during_a_repair_is_kept(two_project_root, operator_act):
    halt = two_project_root / "projects" / "project-a" / "HALT"

    run_halt_first(two_project_root, "project-a", lambda: operator_act(halt), op="reset-to-backlog")
    after_the_repair = halt.exists()
    run_halt_first(two_project_root, "project-a", lambda: None, op="reset-to-backlog")

    assert after_the_repair
    assert halt.exists()


def _end_the_process_that_wrote(halt: pathlib.Path, dead_pid: int) -> None:
    """Make *halt*'s repair marker name a process that is gone, as it does once the sweep has ended."""
    size_and_time = halt.stat()
    text = halt.read_text(encoding="utf-8")
    assert f"pid={os.getpid()} " in text
    halt.write_text(text.replace(f"pid={os.getpid()} ", f"pid={dead_pid} "), encoding="utf-8")
    os.utime(halt, ns=(size_and_time.st_atime_ns, size_and_time.st_mtime_ns))


@pytest.mark.rule("HALT-04")
def test_a_halt_the_operator_touched_during_a_repair_outlives_the_sweep_that_wrote_it(two_project_root, process_holder):
    halt = two_project_root / "projects" / "project-a" / "HALT"
    run_halt_first(two_project_root, "project-a", lambda: _touch(halt), op="reset-to-backlog")
    _end_the_process_that_wrote(halt, process_holder.dead_pid())

    run_halt_first(two_project_root, "project-a", lambda: None, op="reset-to-backlog")

    assert halt.exists()


@pytest.mark.rule("HALT-04")
def test_a_repair_halt_left_by_a_stopped_sweep_is_gone_after_the_next_repair(two_project_root, process_holder):
    halt = two_project_root / "projects" / "project-a" / "HALT"
    write_repair_halt(halt, "reset-to-backlog")
    _end_the_process_that_wrote(halt, process_holder.dead_pid())
    written = halt.parent / "written"

    run_halt_first(two_project_root, "project-a", written.touch, op="reset-to-backlog")

    assert written.exists()
    assert _halts(two_project_root) == []


@pytest.mark.rule("HALT-04")
def test_a_repair_that_fails_leaves_no_repair_halt_behind(two_project_root):
    def fail() -> None:
        raise OSError("No space left on device")

    with pytest.raises(OSError):
        run_halt_first(two_project_root, "project-a", fail, op="reset-to-backlog")

    assert _halts(two_project_root) == []


@pytest.mark.rule("HALT-04")
def test_a_halt_that_appears_just_before_the_repair_halt_is_written_is_not_overwritten(two_project_root):
    halt = two_project_root / "projects" / "project-a" / "HALT"
    halt.write_text("stopped by hand\n", encoding="utf-8")

    assert write_repair_halt(halt, "reset-to-backlog") is False

    assert halt.read_text(encoding="utf-8") == "stopped by hand\n"


def _deferred_rows(root: pathlib.Path) -> list[str]:
    log = root / "projects" / "project-a" / "overwatch" / "actions.log"
    rows = log.read_text(encoding="utf-8").splitlines() if log.is_file() else []
    return [row.split("\t")[2] for row in rows if row.split("\t")[3] == "fix-deferred"]


@pytest.mark.rule("HALT-04")
def test_a_fix_deferred_again_under_the_same_halt_is_logged_once_and_said_each_time(two_project_root, capfd):
    halt = two_project_root / "projects" / "project-a" / "HALT"
    halt.write_text("stopped by hand\n", encoding="utf-8")
    ran = []

    for _ in range(3):
        run_halt_first(two_project_root, "project-a", lambda: ran.append(1), op="reset-to-backlog")
    run_halt_first(two_project_root, "project-a", lambda: ran.append(1), op="requeue")

    assert capfd.readouterr().err.count("overwatch.fix_deferred_halt_present") == 4
    assert _deferred_rows(two_project_root) == ["reset-to-backlog", "requeue"]
    assert (ran, halt.read_text(encoding="utf-8")) == ([], "stopped by hand\n")


@pytest.mark.rule("HALT-04")
def test_a_fix_deferred_under_a_new_halt_is_logged_again(two_project_root):
    halt = two_project_root / "projects" / "project-a" / "HALT"
    halt.write_text("stopped by hand\n", encoding="utf-8")
    run_halt_first(two_project_root, "project-a", lambda: None, op="reset-to-backlog")
    later = halt.stat().st_mtime + 5
    os.utime(halt, (later, later))  # the operator lifted the HALT and halted the project again

    run_halt_first(two_project_root, "project-a", lambda: None, op="reset-to-backlog")

    assert _deferred_rows(two_project_root) == ["reset-to-backlog", "reset-to-backlog"]


# ---------------------------------------------------------------------------
# The repo lock and the backups
# ---------------------------------------------------------------------------

_FIRING = "2026-01-15T12:00:00Z"
#: What a run that writes nothing still keeps: its log row and the runaway detector's own memory.
_RUN_RECORDS = {"overwatch/actions.log", "overwatch/runaway-counters.json"}


def _hold_the_repo_lock(root: pathlib.Path, project: str) -> HeldLock:
    """The project's repo lock, held as a wake chain holds it while it works the project."""
    return acquire_lock(repo_lock_path(root, project), holder="coder", pid=os.getpid(), op="wake", task="none")


def _ask_for_a_human(project: pathlib.Path, task_id: str) -> None:
    """A waiting task with Needs Human yes: the decision parks its question and clears the field."""
    status = project / "tasks" / task_id / "status.md"
    status.parent.mkdir()
    (status.parent / "README.md").write_text(f"# Task: {task_id}\n\n## Role\nCODER\n", encoding="utf-8")
    status.write_text(
        "# Status\n\n## State\nBACKLOG\n\n## Summary\nnone\n\n## Blockers\nnone\n\n## Needs Human\nyes\n",
        encoding="utf-8",
    )
    with (project / "tasks" / "queues" / "coder_backlog.md").open("a", encoding="utf-8") as queue:
        queue.write(f"- [ ] {task_id}\n")


def _stop_after_a_completed_drain(project: pathlib.Path) -> None:
    """A chain HALT the decision clears."""
    with (project / "project.cfg").open("a", encoding="utf-8") as config:
        config.write("\n[overwatch]\nhalt_after_auto_resume = true\n")
    lines = provenance_lines("halt-after-promotion", "HALT-AFTER rc:v0.1.0 auto-promotion: drained")
    (project / "HALT").write_text("\n".join(["# HALT created by HALT-AFTER promotion", *lines, ""]), encoding="utf-8")


def _files(project: pathlib.Path) -> dict[str, bytes]:
    return {path.relative_to(project).as_posix(): path.read_bytes() for path in project.rglob("*") if path.is_file()}


@pytest.mark.rule("OVW-04")
def test_a_write_holds_the_projects_repo_lock_and_lets_it_go_after(two_project_root):
    lock = repo_lock_path(two_project_root, "project-a")

    during = run_halt_first(two_project_root, "project-a", lambda: flock_held(lock), op="reset-to-backlog")

    assert during.value is True
    assert not flock_held(lock)


@pytest.mark.rule("OVW-04")
@pytest.mark.parametrize(("released_after", "runs"), [(2, True), (60, False)], ids=["within-the-wait", "past-the-wait"])
def test_a_held_repo_lock_is_waited_for_no_longer_than_the_wait(two_project_root, monkeypatch, released_after, runs):
    wake = _hold_the_repo_lock(two_project_root, "project-a")
    clock = SimpleNamespace(now=0.0)

    def sleep(seconds: float) -> None:
        clock.now += seconds
        if clock.now >= released_after:
            wake.release()

    monkeypatch.setattr(
        halt_first, "time", SimpleNamespace(monotonic=lambda: clock.now, sleep=sleep, time=lambda: 0, time_ns=lambda: 0)
    )
    written = two_project_root / "projects" / "project-a" / "written"

    run_halt_first(two_project_root, "project-a", written.touch, op="reset-to-backlog", lock_wait_seconds=5)
    wake.release()

    assert written.exists() is runs


@pytest.mark.rule("OVW-04")
def test_a_repo_lock_held_past_the_wait_leaves_every_stop_to_the_next_firing(two_project_root):
    project = add_registered_project(two_project_root, "demo")
    tasks = ["CODER-20260101-001-first", "CODER-20260101-002-second"]
    for task_id in tasks:
        _ask_for_a_human(project, task_id)
    before = _files(project)

    wake = _hold_the_repo_lock(two_project_root, "demo")
    run_project(two_project_root, "demo", lock_wait_seconds=0, env={})
    wake.release()
    while_held = _files(project)
    run_project(two_project_root, "demo", lock_wait_seconds=0, env={})
    after = _files(project)

    changed = {name for name in {*before, *while_held} if before.get(name) != while_held.get(name)}
    assert changed <= _RUN_RECORDS
    statuses = [f"tasks/{task_id}/status.md" for task_id in tasks]
    assert [name for name in statuses if after[name] != before[name]] == statuses


@pytest.mark.rule("OVW-04")
@pytest.mark.parametrize(
    ("stop", "changed"),
    [
        pytest.param(
            lambda project: _ask_for_a_human(project, "CODER-20260101-001-first"),
            "tasks/CODER-20260101-001-first/status.md",
            id="task-status",
        ),
        pytest.param(_stop_after_a_completed_drain, "HALT", id="cleared-halt"),
    ],
)
def test_a_decision_leaves_a_backup_of_what_it_changed_as_it_was(two_project_root, monkeypatch, stop, changed):
    monkeypatch.setenv("OVERWATCH_FIRING_TIMESTAMP", _FIRING)
    project = add_registered_project(two_project_root, "demo")
    stop(project)
    before = _files(project)[changed]

    run_project(two_project_root, "demo", env={})

    after = _files(project)
    assert after.get(changed) != before
    assert after[f"overwatch/backups/{_FIRING}/project-root/{changed}"] == before


@pytest.mark.rule("OVW-04")
def test_files_with_the_same_name_keep_a_backup_each(two_project_root, tmp_path):
    project = two_project_root / "projects" / "project-a"
    sources = [project / "tasks" / "one" / "status.md", project / "tasks" / "two" / "status.md", tmp_path / "status.md"]
    for source in sources:
        source.parent.mkdir(exist_ok=True)
        source.write_text(f"text of {source}\n", encoding="utf-8")

    copies = [pathlib.Path(backup_file(two_project_root, "project-a", source, _FIRING)) for source in sources]

    backups = project / "overwatch" / "backups" / _FIRING
    assert all(copy.is_relative_to(backups) for copy in copies)
    assert [copy.read_text(encoding="utf-8") for copy in copies] == [f"text of {source}\n" for source in sources]


@pytest.mark.rule("OVW-04")
def test_a_second_backup_in_one_firing_keeps_the_first_copy(two_project_root):
    source = two_project_root / "projects" / "project-a" / "release-state.md"
    source.write_text("before the firing\n", encoding="utf-8")
    backup_file(two_project_root, "project-a", source, _FIRING)
    source.write_text("changed by the firing\n", encoding="utf-8")

    copy = pathlib.Path(backup_file(two_project_root, "project-a", source, _FIRING))

    assert copy.read_text(encoding="utf-8") == "before the firing\n"
