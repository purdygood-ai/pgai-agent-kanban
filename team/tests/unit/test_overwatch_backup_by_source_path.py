"""
test_overwatch_backup_by_source_path.py
=======================================
overwatch_backup_file (team/scripts/lib/overwatch_protocol.sh) keys every
backup on its source's own path, and overwatch-revert.sh restores each
backup to the file it was taken from.

Coverage:
  - Two tasks' status.md backed up in one firing land in two distinct
    backup files, each holding its own task's content; backing the same file
    up twice in a firing keeps the first (pre-firing) copy.
  - A source outside the project root is backed up under the absolute-path
    form and still never collides.
  - Reverting the firing restores each task's own status.md, and says
    which backup went where.
  - A firing in which two actions touched the same file reverts it to its
    pre-firing content (rows are undone newest first).
  - overwatch-revert.sh's own action-log writer appends one six-field line
    whatever tab, CR or LF any field holds.
  - Under a kanban root whose path holds a doubled space, a space at either
    end of a component, U+00A0 or a comma, a backup logged by either writer
    (overwatch_log_action, resolution_stage.log_action) is recorded with its
    target and backup path byte for byte, and the revert restores it.
  - A row whose backup column lists two backups, comma-separated, restores
    both files, under a plain root and under one whose path holds a comma.
  - A record resolution_stage.log_action writes with an empty name, target
    or action is shown field for field by --show (the empty field prints
    empty, nothing after it shifts), the revert restores its backup, and a
    second revert of the same firing is the idempotent no-op.
  - A row that references the firing but whose every backup is missing
    (the backup directory emptied, or still holding another file) is named
    as skipped and summarised with its Skipped count; a live revert appends
    one revert-completed row and a second revert is the idempotent no-op,
    and a dry run appends nothing.
  - A firing no row references is reported as unreferenced, exiting 0 when
    its backup directory is empty and 2 when it holds files, with no row
    appended.
  - A target (a task's status.md, a queue file) written after the firing
    refuses the revert dual-channel, naming the file and restoring nothing
    -- a dry run says it would refuse -- and --force restores it anyway.
  - A live revert takes the project's repo lock: while another holder has
    it the revert refuses and restores nothing.
  - Backups and restores keep the file's times, so a revert killed part-way
    is finished by running the same command again, without --force; a file
    written after the firing still refuses the re-run and is named alone.

Every path is a throwaway kanban root under pytest's tmp_path.
"""

from __future__ import annotations

import os
import pathlib
import shutil
import subprocess
import time

import pytest

from pgai_agent_kanban.ops.locks import acquire_lock, repo_lock_path
from pgai_agent_kanban.overwatch.resolution_stage import log_action
from tests.unit.shell_harness import run_bash

_PROJECT = "backup-proj"
_FIRING = "2026-03-03T03:03:03Z"


def _sandbox(tmp_path: pathlib.Path, root_name: str = "kanban") -> pathlib.Path:
    root = tmp_path / root_name
    project_root = root / "projects" / _PROJECT
    (project_root / "overwatch" / "backups").mkdir(parents=True)
    (project_root / "overwatch" / "actions.log").write_text("", encoding="utf-8")
    (root / "projects.cfg").write_text(f"[project:{_PROJECT}]\npriority = 1\n", encoding="utf-8")
    (project_root / "project.cfg").write_text(f"[project]\nproject_name = {_PROJECT}\n", encoding="utf-8")
    (root / "kanban.cfg").write_text("[wake]\n", encoding="utf-8")
    for task in ("TASK-A", "TASK-B"):
        (project_root / "tasks" / task).mkdir(parents=True)
        (project_root / "tasks" / task / "status.md").write_text(
            f"# Status\n\n## State\nBLOCKED\n\n{task}\n", encoding="utf-8"
        )
    return root


def _env(root: pathlib.Path) -> dict:
    (root / "tmp").mkdir(exist_ok=True)
    return {
        "KANBAN_ROOT": str(root),
        "PGAI_AGENT_KANBAN_ROOT_PATH": str(root),
        "PGAI_AGENT_KANBAN_TEMP_DIR": str(root / "tmp"),
        "OVERWATCH_PROJECT": _PROJECT,
        "OVERWATCH_FIRING_TIMESTAMP": _FIRING,
    }


def _backup_and_log(
    tmp_path: pathlib.Path, root: pathlib.Path, task: str, *, target: str | None = None, writer: str = "bash"
) -> str:
    """Back up *task*'s status.md, log the backup, then overwrite the file.

    The record's target is *target* (default: the task ID). *writer* picks the
    action-log writer: ``bash`` (overwatch_log_action), ``python``
    (resolution_stage.log_action), or ``none`` to log nothing and leave the
    record to the caller. Paths reach bash through the environment,
    so any byte a directory name holds arrives intact."""
    status = root / "projects" / _PROJECT / "tasks" / task / "status.md"
    target = task if target is None else target
    log_line = 'overwatch_log_action fixture-check "$TARGET" requeue "$bp" "fixture fix"\n' if writer == "bash" else ""
    script = (
        "set -euo pipefail\nsource scripts/lib/overwatch_protocol.sh\n"
        'bp="$(overwatch_backup_file "$STATUS")"\n'
        f"{log_line}"
        "printf 'new state\\n' > \"$STATUS\"\n"
        'echo "BACKUP=$bp"\n'
    )
    result = run_bash(tmp_path, script, extra_env=_env(root) | {"STATUS": str(status), "TARGET": target})
    assert result.returncode == 0, result.stderr
    backup = next(line.split("=", 1)[1] for line in result.stdout.splitlines() if line.startswith("BACKUP="))
    if writer == "python":
        log_action(str(root), _PROJECT, "fixture-check", target, "requeue", "fixture fix", backup_path=backup)
    return backup


def test_two_tasks_status_files_get_distinct_backups_in_one_firing(tmp_path):
    root = _sandbox(tmp_path)

    backup_a = _backup_and_log(tmp_path, root, "TASK-A")
    backup_b = _backup_and_log(tmp_path, root, "TASK-B")

    assert backup_a != backup_b
    assert pathlib.Path(backup_a).read_text(encoding="utf-8").endswith("TASK-A\n")
    assert pathlib.Path(backup_b).read_text(encoding="utf-8").endswith("TASK-B\n")
    assert backup_a.endswith(f"/backups/{_FIRING}/project-root/tasks/TASK-A/status.md")


def test_backing_up_the_same_file_twice_keeps_the_pre_firing_copy(tmp_path):
    root = _sandbox(tmp_path)
    first = _backup_and_log(tmp_path, root, "TASK-A")  # rewrites status to "new state"
    second = _backup_and_log(tmp_path, root, "TASK-A")

    assert first == second
    assert pathlib.Path(first).read_text(encoding="utf-8").endswith("TASK-A\n")


def test_a_source_outside_the_project_root_uses_the_absolute_form(tmp_path):
    root = _sandbox(tmp_path)
    outside = tmp_path / "elsewhere" / "status.md"
    outside.parent.mkdir()
    outside.write_text("outside\n", encoding="utf-8")
    script = f"source scripts/lib/overwatch_protocol.sh && overwatch_backup_file '{outside}'"

    result = run_bash(tmp_path, script, extra_env=_env(root))

    assert result.returncode == 0, result.stderr
    backup = result.stdout.strip()
    assert backup.endswith(f"/backups/{_FIRING}/absolute{outside}"), backup
    assert pathlib.Path(backup).read_text(encoding="utf-8") == "outside\n"


def test_reverting_the_firing_restores_each_tasks_own_status(tmp_path):
    root = _sandbox(tmp_path)
    tasks = root / "projects" / _PROJECT / "tasks"
    originals = {t: (tasks / t / "status.md").read_text(encoding="utf-8") for t in ("TASK-A", "TASK-B")}
    _backup_and_log(tmp_path, root, "TASK-A")
    _backup_and_log(tmp_path, root, "TASK-B")

    result = run_bash(
        tmp_path, f"bash scripts/overwatch-revert.sh --project {_PROJECT} {_FIRING}", extra_env=_env(root)
    )

    assert result.returncode == 0, result.stdout + result.stderr
    for task, text in originals.items():
        assert (tasks / task / "status.md").read_text(encoding="utf-8") == text, result.stdout
    assert f"-> {tasks / 'TASK-A' / 'status.md'}" in result.stdout
    assert f"-> {tasks / 'TASK-B' / 'status.md'}" in result.stdout
    assert "Files restored: 2" in result.stdout


def test_a_file_two_actions_touched_reverts_to_its_pre_firing_content(tmp_path):
    root = _sandbox(tmp_path)
    status = root / "projects" / _PROJECT / "tasks" / "TASK-A" / "status.md"
    original = status.read_text(encoding="utf-8")
    _backup_and_log(tmp_path, root, "TASK-A")
    _backup_and_log(tmp_path, root, "TASK-A")

    result = run_bash(
        tmp_path, f"bash scripts/overwatch-revert.sh --project {_PROJECT} {_FIRING}", extra_env=_env(root)
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert status.read_text(encoding="utf-8") == original


_REVERT_LOG_ARGS = {
    "name": "overwatch-revert",
    "target": _FIRING,
    "action": "revert-completed",
    "backup_path": "none",
    "reason": "one line",
}


@pytest.mark.parametrize("field", list(_REVERT_LOG_ARGS))
def test_the_revert_log_writer_appends_one_six_field_line_whatever_any_field_holds(tmp_path, field):
    root = _sandbox(tmp_path)
    args = dict(_REVERT_LOG_ARGS, **{field: "first\tpart\r\nsecond  part\n"})
    script = (
        "set -euo pipefail\nsource scripts/overwatch-revert.sh\n"
        '_or_append_log "$NAME" "$TARGET" "$ACTION" "$BACKUP_PATH" "$REASON"\n'
    )

    result = run_bash(tmp_path, script, extra_env=_env(root) | {key.upper(): value for key, value in args.items()})

    assert result.returncode == 0, result.stderr
    log = (root / "projects" / _PROJECT / "overwatch" / "actions.log").read_bytes().decode("utf-8")
    assert log.endswith("\n") and log.count("\n") == 1 and "\r" not in log, repr(log)
    fields = log[:-1].split("\t")
    assert len(fields) == 6, fields
    expected = dict(args, **{field: "first part second part"})
    assert fields[1:] == list(expected.values())


#: Kanban-root directory names holding whitespace the one_line rule would
#: collapse or trim, so a path through them must be stored verbatim.
_WHITESPACE_RUN_ROOTS = {
    "doubled-space": "k  root",
    "component-edge-spaces": " k root ",
    "no-break-space": "k\u00a0root",
}

#: Kanban-root paths holding a comma, the byte that also separates the
#: backups of a multi-file row: inside a component, before a slash, and
#: before a space.
_COMMA_ROOTS = {
    "comma": "k,root",
    "comma-before-slash": "k,/root",
    "comma-space": "k, root",
}


@pytest.mark.parametrize("writer", ["bash", "python"])
@pytest.mark.parametrize(
    "root_name",
    list(_WHITESPACE_RUN_ROOTS.values()) + list(_COMMA_ROOTS.values()),
    ids=list(_WHITESPACE_RUN_ROOTS) + list(_COMMA_ROOTS),
)
def test_a_backup_under_a_whitespace_run_root_is_logged_verbatim_and_restored(tmp_path, root_name, writer):
    root = _sandbox(tmp_path, root_name)
    status = root / "projects" / _PROJECT / "tasks" / "TASK-A" / "status.md"
    original = status.read_text(encoding="utf-8")

    backup = _backup_and_log(tmp_path, root, "TASK-A", target=str(status), writer=writer)

    log = (root / "projects" / _PROJECT / "overwatch" / "actions.log").read_bytes()
    assert log.endswith(b"\n") and log.count(b"\n") == 1, repr(log)
    fields = log[:-1].split(b"\t")
    assert len(fields) == 6, fields
    assert fields[2] == str(status).encode(), "target (field 3) is stored byte for byte"
    assert fields[4] == backup.encode(), "backup_path (field 5) is stored byte for byte"
    assert pathlib.Path(backup).is_file()

    result = run_bash(
        tmp_path,
        'bash scripts/overwatch-revert.sh --project "$PROJECT" --kanban-root "$ROOT" "$FIRING"',
        extra_env=_env(root) | {"PROJECT": _PROJECT, "ROOT": str(root), "FIRING": _FIRING},
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert status.read_text(encoding="utf-8") == original, result.stdout
    assert "Files restored: 1" in result.stdout, result.stdout


def _revert(tmp_path: pathlib.Path, root: pathlib.Path, *args: str):
    """Run overwatch-revert.sh against *root* with *args*; the root and every
    argument reach bash through the environment, so any byte they hold
    arrives intact."""
    argv = " ".join(f'"$ARG{i}"' for i in range(len(args)))
    return run_bash(
        tmp_path,
        f'bash scripts/overwatch-revert.sh --project "$PROJECT" --kanban-root "$ROOT" {argv}',
        extra_env=_env(root) | {"PROJECT": _PROJECT, "ROOT": str(root)} | {f"ARG{i}": a for i, a in enumerate(args)},
    )


@pytest.mark.parametrize("writer", ["bash", "python"])
@pytest.mark.parametrize("root_name", ["kanban", *_COMMA_ROOTS.values()], ids=["plain", *_COMMA_ROOTS])
def test_a_row_listing_two_comma_separated_backups_restores_both(tmp_path, root_name, writer):
    root = _sandbox(tmp_path, root_name)
    tasks = root / "projects" / _PROJECT / "tasks"
    originals = {t: (tasks / t / "status.md").read_text(encoding="utf-8") for t in ("TASK-A", "TASK-B")}
    backups = [_backup_and_log(tmp_path, root, t, writer="none") for t in ("TASK-A", "TASK-B")]
    column = ",".join(backups)
    if writer == "python":
        log_action(str(root), _PROJECT, "fixture-check", "TASK-A", "requeue", "two files", backup_path=column)
    else:
        script = 'source scripts/lib/overwatch_protocol.sh\noverwatch_log_action fixture-check TASK-A requeue "$BP" "two files"'
        logged = run_bash(tmp_path, script, extra_env=_env(root) | {"BP": column})
        assert logged.returncode == 0, logged.stderr

    result = _revert(tmp_path, root, _FIRING)

    assert result.returncode == 0, result.stdout + result.stderr
    for task, text in originals.items():
        assert (tasks / task / "status.md").read_text(encoding="utf-8") == text, result.stdout
    assert "Files restored: 2" in result.stdout, result.stdout


@pytest.mark.parametrize("empty_field", ["name", "target", "action"])
def test_a_record_with_an_empty_field_is_shown_field_for_field_and_restored(tmp_path, empty_field):
    root = _sandbox(tmp_path)
    status = root / "projects" / _PROJECT / "tasks" / "TASK-A" / "status.md"
    original = status.read_text(encoding="utf-8")
    backup = _backup_and_log(tmp_path, root, "TASK-A", writer="none")
    fields = dict({"name": "fixture-check", "target": "TASK-A", "action": "requeue"}, **{empty_field: ""})
    log_action(str(root), _PROJECT, fields["name"], fields["target"], fields["action"], "some reason", backup_path=backup)
    log = (root / "projects" / _PROJECT / "overwatch" / "actions.log").read_text(encoding="utf-8")
    stamp = log.split("\t", 1)[0]
    assert log.split("\t") == [stamp, fields["name"], fields["target"], fields["action"], backup, "some reason\n"]

    shown = _revert(tmp_path, root, "--show", _FIRING)

    assert shown.returncode == 0, shown.stdout + shown.stderr
    row = f"{stamp:<26}  {fields['name']:<30}  {fields['target']:<31}  {fields['action']:<22}  {backup}"
    assert row in shown.stdout.splitlines(), shown.stdout
    assert "Total matching entries: 1" in shown.stdout, shown.stdout

    result = _revert(tmp_path, root, _FIRING)

    assert result.returncode == 0, result.stdout + result.stderr
    assert status.read_text(encoding="utf-8") == original, result.stdout
    assert "Files restored: 1" in result.stdout, result.stdout

    again = _revert(tmp_path, root, _FIRING)

    assert again.returncode == 0, again.stdout + again.stderr
    assert "already completed (idempotent no-op)" in again.stdout, again.stdout


def _log_rows(root: pathlib.Path) -> list[list[str]]:
    """Return actions.log as one six-field list per line."""
    log = (root / "projects" / _PROJECT / "overwatch" / "actions.log").read_text(encoding="utf-8")
    return [line.split("\t") for line in log.splitlines()]


@pytest.mark.parametrize("dry_run", [False, True], ids=["live", "dry-run"])
@pytest.mark.parametrize("other_backup", [False, True], ids=["backup-dir-emptied", "backup-dir-holds-another-file"])
def test_a_row_whose_every_backup_is_missing_is_summarised_as_skipped(tmp_path, other_backup, dry_run):
    root = _sandbox(tmp_path)
    backup = _backup_and_log(tmp_path, root, "TASK-A")
    if other_backup:
        _backup_and_log(tmp_path, root, "TASK-B", writer="none")
    pathlib.Path(backup).unlink()
    rows_before = _log_rows(root)

    result = _revert(tmp_path, root, *(["--dry-run"] if dry_run else []), _FIRING)

    assert result.returncode == 0, result.stdout + result.stderr
    assert f"Backup file not found (skipping): {backup}" in result.stdout, result.stdout
    assert "No action-log entries reference timestamp" not in result.stdout + result.stderr, result.stdout
    assert f"Revert summary for timestamp: {_FIRING}" in result.stdout, result.stdout
    assert "Skipped:        1" in result.stdout, result.stdout
    new_rows = _log_rows(root)[len(rows_before) :]
    if dry_run:
        assert "[dry-run] No changes made." in result.stdout, result.stdout
        assert new_rows == [], new_rows
        return
    assert f"Nothing to restore for timestamp: {_FIRING}" in result.stdout, result.stdout
    assert [row[1:] for row in new_rows] == [
        [
            "overwatch-revert",
            _FIRING,
            "revert-completed",
            "none",
            f"Revert for {_FIRING}: no restorable files found (1 skipped)",
        ]
    ], new_rows

    again = _revert(tmp_path, root, _FIRING)

    assert again.returncode == 0, again.stdout + again.stderr
    assert "already completed (idempotent no-op)" in again.stdout, again.stdout


@pytest.mark.parametrize(
    ("backup_dir_holds_files", "exit_code"), [(False, 0), (True, 2)], ids=["empty-backup-dir", "backup-dir-holds-files"]
)
def test_a_timestamp_no_row_references_is_reported_as_unreferenced(tmp_path, backup_dir_holds_files, exit_code):
    root = _sandbox(tmp_path)
    if backup_dir_holds_files:
        _backup_and_log(tmp_path, root, "TASK-A", writer="none")
    else:
        (root / "projects" / _PROJECT / "overwatch" / "backups" / _FIRING).mkdir()
    rows_before = _log_rows(root)

    result = _revert(tmp_path, root, _FIRING)

    assert result.returncode == exit_code, result.stdout + result.stderr
    assert f"No action-log entries reference timestamp {_FIRING}." in result.stdout, result.stdout
    assert "Revert summary" not in result.stdout, result.stdout
    assert _log_rows(root) == rows_before


def _queue_backup_and_log(tmp_path: pathlib.Path, root: pathlib.Path) -> pathlib.Path:
    """Back up a queue file, log the backup, then rewrite the queue; return the queue's path."""
    queue = root / "projects" / _PROJECT / "tasks" / "queues" / "coder_backlog.md"
    queue.parent.mkdir(parents=True, exist_ok=True)
    queue.write_text("- [B] TASK-A — example\n", encoding="utf-8")
    script = (
        "set -euo pipefail\nsource scripts/lib/overwatch_protocol.sh\n"
        'bp="$(overwatch_backup_file "$QUEUE")"\n'
        "printf -- '- [ ] TASK-A — example\\n' > \"$QUEUE\"\n"
        'overwatch_log_action fixture-check TASK-A requeue "$bp" "fixture fix"\n'
    )
    result = run_bash(tmp_path, script, extra_env=_env(root) | {"QUEUE": str(queue)})
    assert result.returncode == 0, result.stderr
    return queue


def _written_later(path: pathlib.Path, text: str) -> None:
    """Rewrite *path* as a writer after the firing would: new bytes, a modification time well past the row."""
    path.write_text(text, encoding="utf-8")
    later = time.time() + 120
    os.utime(path, (later, later))


@pytest.mark.parametrize("target", ["status", "queue"])
def test_a_target_written_after_the_firing_refuses_the_revert_unless_forced(tmp_path, target):
    root = _sandbox(tmp_path)
    if target == "status":
        _backup_and_log(tmp_path, root, "TASK-A")
        path = root / "projects" / _PROJECT / "tasks" / "TASK-A" / "status.md"
    else:
        path = _queue_backup_and_log(tmp_path, root)
    _written_later(path, "written after the firing\n")

    dry = _revert(tmp_path, root, "--dry-run", _FIRING)
    assert dry.returncode == 0, dry.stdout + dry.stderr
    assert f"[dry-run] Would refuse: changed since the firing: {path}" in dry.stdout

    refused = _revert(tmp_path, root, _FIRING)
    assert refused.returncode == 2, refused.stdout + refused.stderr
    assert "error:   overwatch_revert.changed_since_firing" in refused.stderr
    assert str(path) in refused.stderr and "--force" in refused.stderr
    assert path.read_text(encoding="utf-8") == "written after the firing\n"
    log = (root / "projects" / _PROJECT / "overwatch" / "actions.log").read_text(encoding="utf-8")
    assert "\trevert-refused\t" in log and "\trevert-completed\t" not in log

    forced = _revert(tmp_path, root, "--force", _FIRING)
    assert forced.returncode == 0, forced.stdout + forced.stderr
    assert path.read_text(encoding="utf-8") != "written after the firing\n"
    assert "Files restored: 1" in forced.stdout


def test_the_revert_refuses_while_the_repo_lock_is_held(tmp_path):
    root = _sandbox(tmp_path)
    status = root / "projects" / _PROJECT / "tasks" / "TASK-A" / "status.md"
    _backup_and_log(tmp_path, root, "TASK-A")
    held = acquire_lock(repo_lock_path(root, _PROJECT), holder="wake", pid=os.getpid(), op="test", task="none")
    try:
        refused = _revert(tmp_path, root, _FIRING)
    finally:
        held.release()

    assert refused.returncode == 2, refused.stdout + refused.stderr
    assert "error:   overwatch_revert.repo_lock_busy" in refused.stderr
    assert status.read_text(encoding="utf-8") == "new state\n"

    result = _revert(tmp_path, root, _FIRING)
    assert result.returncode == 0, result.stdout + result.stderr
    assert status.read_text(encoding="utf-8").endswith("TASK-A\n")
    assert not repo_lock_path(root, _PROJECT).exists()


#: A copy wrapper put ahead of cp on PATH: after the first _KILL_AFTER
#: copies it SIGKILLs the revert that ran it, as an interrupted revert.
_KILLING_CP = """#!/usr/bin/env bash
count_file="$CP_COUNT_FILE"
n=$(( $(cat "$count_file" 2>/dev/null || echo 0) + 1 ))
echo "$n" > "$count_file"
if (( n > CP_KILL_AFTER )); then
    kill -KILL "$PPID"
    exit 1
fi
exec "$REAL_CP" "$@"
"""


def _firing_of_many(tmp_path: pathlib.Path, root: pathlib.Path, count: int) -> list[pathlib.Path]:
    """*count* status files written two hours ago, each backed up, logged and
    rewritten in one firing an hour ago; return the status files."""
    tasks = root / "projects" / _PROJECT / "tasks"
    long_ago = time.time() - 7200
    paths = []
    for n in range(count):
        status = tasks / f"TASK-{n:03d}" / "status.md"
        status.parent.mkdir(parents=True)
        status.write_text(f"# Status\n\n## State\nBLOCKED\n\nTASK-{n:03d}\n", encoding="utf-8")
        os.utime(status, (long_ago, long_ago))
        paths.append(status)
    script = (
        "set -euo pipefail\nsource scripts/lib/overwatch_protocol.sh\n"
        'for status in "$TASKS"/TASK-[0-9]*/status.md; do\n'
        '  bp="$(overwatch_backup_file "$status" 2>/dev/null)"\n'
        '  overwatch_log_action fixture-check "$status" requeue "$bp" "fixture fix" 2>/dev/null\n'
        "  printf 'new state\\n' > \"$status\"\n"
        "done\n"
    )
    result = run_bash(tmp_path, script, extra_env=_env(root) | {"TASKS": str(tasks)}, timeout=120)
    assert result.returncode == 0, result.stderr
    log = root / "projects" / _PROJECT / "overwatch" / "actions.log"
    firing_time = time.time() - 3600
    an_hour_ago = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(firing_time))
    for status in paths:
        os.utime(status, (firing_time, firing_time))
    log.write_text(
        "".join(an_hour_ago + line[line.index("\t") :] for line in log.read_text(encoding="utf-8").splitlines(True)),
        encoding="utf-8",
    )
    return paths


def _backup_of(root: pathlib.Path, status: pathlib.Path) -> pathlib.Path:
    project_root = root / "projects" / _PROJECT
    return project_root / "overwatch" / "backups" / _FIRING / "project-root" / status.relative_to(project_root)


@pytest.mark.parametrize("edited_later", [False, True], ids=["untouched", "one-edited-after-the-firing"])
def test_a_revert_killed_part_way_is_finished_by_running_it_again(tmp_path, edited_later):
    root = _sandbox(tmp_path)
    paths = _firing_of_many(tmp_path, root, 30)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "cp").write_text(_KILLING_CP, encoding="utf-8")
    (bin_dir / "cp").chmod(0o755)
    killing = {
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "REAL_CP": shutil.which("cp"),
        "CP_COUNT_FILE": str(tmp_path / "cp-count"),
        "CP_KILL_AFTER": "10",
    }
    argv = ["bash", "scripts/overwatch-revert.sh", "--project", _PROJECT, "--kanban-root", str(root), _FIRING]

    first = subprocess.run(
        argv,
        cwd=pathlib.Path(__file__).resolve().parents[2],
        env=os.environ | _env(root) | killing,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert first.returncode == -9, first.stdout + first.stderr
    restored = [p for p in paths if p.read_bytes() == _backup_of(root, p).read_bytes()]
    assert len(restored) == 10, first.stdout
    pending = [p for p in paths if p not in restored]
    edited = pending[0]
    if edited_later:
        _written_later(edited, "written after the firing\n")

    again = _revert(tmp_path, root, _FIRING)

    if edited_later:
        assert again.returncode == 2, again.stdout + again.stderr
        assert "overwatch_revert.changed_since_firing" in again.stderr
        named = again.stderr.split("work written after the firing: ", 1)[1].split(". Nothing was restored")[0]
        assert named == str(edited), again.stderr
        assert edited.read_text(encoding="utf-8") == "written after the firing\n"
        return
    assert again.returncode == 0, again.stdout + again.stderr
    for path in paths:
        assert path.read_bytes() == _backup_of(root, path).read_bytes(), path
