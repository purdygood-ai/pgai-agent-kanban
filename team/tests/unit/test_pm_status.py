"""
test_pm_status.py
=================
Behavioral unit tests for team/pm-agent/pm_status.py.

Covers:
  - get_status_fields(): parse status.md into a heading -> body dict.
  - is_queue_entry(): identify lines that look like queue entries.
  - extract_task_id_from_queue_line(): extract (task_id, is_done) from a queue line.
  - scan_queue_files(): scan a directory of per-agent backlog files.
  - check_desync(): detect mismatches between queue markers and status.md states.
  - main() --project: read a registered project's tasks under projects/<name>/.
  - main()'s task listing: the archive, queues and plans folders are not tasks.

All filesystem interactions use tmp_path.  No subprocess calls, no live
kanban tree access, no bare /tmp paths.

Test function names describe the behavior under test (roles/TESTER.md anti-pattern 6).
"""

from __future__ import annotations

import pathlib

import pytest

# ---------------------------------------------------------------------------
# Import with installed-package / direct-checkout fallback
# ---------------------------------------------------------------------------
try:
    import pm_agent.pm_status as pm_status_mod
    from pm_agent.pm_status import (
        get_status_fields,
        is_queue_entry,
        extract_task_id_from_queue_line,
        scan_queue_files,
        check_desync,
        main,
    )
except ImportError:
    import sys

    sys.path.insert(0, str(pathlib.Path(__file__).parent.parent.parent / "pm-agent"))
    from pm_status import (  # type: ignore[no-redef]
        get_status_fields,
        is_queue_entry,
        extract_task_id_from_queue_line,
        scan_queue_files,
        check_desync,
        main,
    )


# ---------------------------------------------------------------------------
# Helpers: build fixture files
# ---------------------------------------------------------------------------


def _write_status(directory: pathlib.Path, content: str) -> pathlib.Path:
    """Write a status.md file into directory and return its path."""
    p = directory / "status.md"
    p.write_text(content, encoding="utf-8")
    return p


def _write_backlog(queues_dir: pathlib.Path, agent: str, content: str) -> pathlib.Path:
    """Write a <agent>_backlog.md file inside queues_dir and return its path."""
    queues_dir.mkdir(parents=True, exist_ok=True)
    p = queues_dir / f"{agent}_backlog.md"
    p.write_text(content, encoding="utf-8")
    return p


def _make_task_status(tasks_dir: pathlib.Path, task_id: str, state: str) -> pathlib.Path:
    """Create a tasks/<task_id>/status.md with the given State value."""
    task_dir = tasks_dir / task_id
    task_dir.mkdir(parents=True, exist_ok=True)
    content = f"# Status\n\n## State\n{state}\n"
    return _write_status(task_dir, content)


# ---------------------------------------------------------------------------
# get_status_fields() — parse heading -> body dict
# ---------------------------------------------------------------------------


def test_get_status_fields_parses_single_heading(tmp_path: pathlib.Path) -> None:
    """get_status_fields returns a dict with one key for a one-section file."""
    status_file = _write_status(
        tmp_path,
        "## State\nWORKING\n",
    )
    result = get_status_fields(status_file)
    assert result.get("State") == "WORKING"


def test_get_status_fields_parses_multiple_headings(tmp_path: pathlib.Path) -> None:
    """get_status_fields parses all ## sections into a single dict."""
    content = "## State\nDONE\n\n" "## Summary\nWork completed successfully.\n\n" "## Blockers\nnone\n"
    status_file = _write_status(tmp_path, content)
    result = get_status_fields(status_file)
    assert result.get("State") == "DONE"
    assert "Work completed successfully." in result.get("Summary", "")
    assert result.get("Blockers") == "none"


def test_get_status_fields_strips_trailing_whitespace_from_body(
    tmp_path: pathlib.Path,
) -> None:
    """get_status_fields strips leading/trailing whitespace from each section body."""
    content = "## State\n\n   WORKING   \n\n## Summary\n  Some text.  \n"
    status_file = _write_status(tmp_path, content)
    result = get_status_fields(status_file)
    # strip() is called on the joined body; internal leading/trailing is trimmed.
    assert result["State"] == "WORKING"


def test_get_status_fields_handles_multiline_body(tmp_path: pathlib.Path) -> None:
    """get_status_fields captures multi-line section bodies as a single string."""
    content = "## Summary\nLine one.\nLine two.\nLine three.\n"
    status_file = _write_status(tmp_path, content)
    result = get_status_fields(status_file)
    assert "Line one." in result["Summary"]
    assert "Line two." in result["Summary"]
    assert "Line three." in result["Summary"]


def test_get_status_fields_returns_empty_dict_for_empty_file(
    tmp_path: pathlib.Path,
) -> None:
    """get_status_fields returns {} for a file with no ## headings."""
    status_file = _write_status(tmp_path, "no headings here\n")
    result = get_status_fields(status_file)
    assert result == {}


def test_get_status_fields_returns_empty_dict_for_blank_file(
    tmp_path: pathlib.Path,
) -> None:
    """get_status_fields returns {} for a completely blank file."""
    status_file = _write_status(tmp_path, "")
    result = get_status_fields(status_file)
    assert result == {}


def test_get_status_fields_ignores_h1_headings(tmp_path: pathlib.Path) -> None:
    """get_status_fields ignores single-hash (h1) headings; only ## sections matter."""
    content = "# Title\n\n## State\nBACKLOG\n"
    status_file = _write_status(tmp_path, content)
    result = get_status_fields(status_file)
    assert "Title" not in result
    assert result.get("State") == "BACKLOG"


def test_get_status_fields_handles_typical_coder_status(tmp_path: pathlib.Path) -> None:
    """get_status_fields handles a realistic CODER status.md structure."""
    content = (
        "# Status\n\n"
        "## Task\nCODER-20260101-001-my-task\n\n"
        "## State\nDONE\n\n"
        "## Blockers\nnone\n\n"
        "## Needs Human\nno\n\n"
        "## Next Recommended Step\nWork merged to rc/v0.1.0.\n"
    )
    status_file = _write_status(tmp_path, content)
    result = get_status_fields(status_file)
    assert result.get("State") == "DONE"
    assert result.get("Needs Human") == "no"
    assert result.get("Blockers") == "none"
    assert "merged" in result.get("Next Recommended Step", "")


# ---------------------------------------------------------------------------
# is_queue_entry() — identify queue entry lines
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "line",
    [
        "- [ ] CODER-20260101-001-my-task",  # unchecked dash format
        "- [x] CODER-20260101-001-my-task",  # checked dash format
        "* [ ] WRITER-20260101-002-write-docs",  # asterisk prefix
        "  - [ ] PM-20260101-003-my-task",  # leading whitespace
        "- [ ] CODER-20260101-001-my-task  # optional note",  # trailing text
    ],
)
def test_is_queue_entry_recognizes_valid_forms(line: str) -> None:
    """is_queue_entry recognizes dash/asterisk-prefixed checkbox lines regardless of check state, indent, or trailing text."""
    assert is_queue_entry(line)


@pytest.mark.parametrize(
    "line",
    [
        "This is just a heading or note.",  # plain prose line
        "",  # blank line
        "## CODER queue",  # markdown ## heading
    ],
)
def test_is_queue_entry_rejects_non_entry_lines(line: str) -> None:
    """is_queue_entry returns False for prose, blank lines, and markdown headings."""
    assert not is_queue_entry(line)


# ---------------------------------------------------------------------------
# extract_task_id_from_queue_line() — parse (task_id, is_done)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "line, expected_task_id, expected_is_done",
    [
        ("- [ ] CODER-20260101-001-slug", "CODER-20260101-001-slug", False),  # unchecked
        ("- [x] CODER-20260101-001-slug", "CODER-20260101-001-slug", True),  # 'x' marker
        ("* [ ] PM-20260101-003-make-plan", "PM-20260101-003-make-plan", False),  # asterisk prefix
    ],
)
def test_extract_task_id(line: str, expected_task_id: str, expected_is_done: bool) -> None:
    """extract_task_id_from_queue_line parses (task_id, is_done) across dash/asterisk and check state."""
    result = extract_task_id_from_queue_line(line)
    assert result is not None
    task_id, is_done = result
    assert task_id == expected_task_id
    assert is_done is expected_is_done


def test_extract_task_id_is_case_insensitive_for_x_marker() -> None:
    """extract_task_id_from_queue_line treats '[X]' (uppercase) as done."""
    result = extract_task_id_from_queue_line("- [X] TESTER-20260101-002-verify")
    assert result is not None
    _, is_done = result
    assert is_done is True


def test_extract_task_id_returns_none_for_non_queue_line() -> None:
    """extract_task_id_from_queue_line returns None for a plain prose line."""
    result = extract_task_id_from_queue_line("Just a heading or note.")
    assert result is None


def test_extract_task_id_returns_none_for_blank_line() -> None:
    """extract_task_id_from_queue_line returns None for an empty string."""
    result = extract_task_id_from_queue_line("")
    assert result is None


def test_extract_task_id_handles_leading_whitespace() -> None:
    """extract_task_id_from_queue_line handles leading whitespace correctly."""
    result = extract_task_id_from_queue_line("  - [ ] CODER-20260101-001-slug")
    assert result is not None
    task_id, _ = result
    assert task_id == "CODER-20260101-001-slug"


def test_extract_task_id_ignores_trailing_text() -> None:
    """extract_task_id_from_queue_line returns only the task ID, ignoring trailing text."""
    result = extract_task_id_from_queue_line("- [ ] CODER-20260101-001-slug  extra text")
    assert result is not None
    task_id, _ = result
    assert task_id == "CODER-20260101-001-slug"


# ---------------------------------------------------------------------------
# scan_queue_files() — scan a queues/ directory
# ---------------------------------------------------------------------------


def test_scan_queue_files_returns_entries_from_backlog_file(
    tmp_path: pathlib.Path,
) -> None:
    """scan_queue_files returns a list with entries from a *_backlog.md file."""
    tasks_dir = tmp_path / "tasks"
    queues_dir = tasks_dir / "queues"
    _write_backlog(
        queues_dir,
        "coder",
        "# Coder Backlog\n- [ ] CODER-20260101-001-slug\n- [x] CODER-20260101-002-done\n",
    )

    results = scan_queue_files(tasks_dir)

    assert len(results) == 2
    task_lines = [r["task_line"] for r in results]
    assert any("CODER-20260101-001-slug" in tl for tl in task_lines)
    assert any("CODER-20260101-002-done" in tl for tl in task_lines)


def test_scan_queue_files_returns_queue_name_with_each_entry(
    tmp_path: pathlib.Path,
) -> None:
    """scan_queue_files includes the queue file stem in each result dict."""
    tasks_dir = tmp_path / "tasks"
    queues_dir = tasks_dir / "queues"
    _write_backlog(
        queues_dir,
        "writer",
        "- [ ] WRITER-20260101-001-docs\n",
    )

    results = scan_queue_files(tasks_dir)

    assert len(results) == 1
    assert results[0]["queue"] == "writer_backlog"


def test_scan_queue_files_returns_empty_list_when_no_queues_dir(
    tmp_path: pathlib.Path,
) -> None:
    """scan_queue_files returns [] when tasks/queues/ directory does not exist."""
    tasks_dir = tmp_path / "tasks"
    tasks_dir.mkdir()
    results = scan_queue_files(tasks_dir)
    assert results == []


def test_scan_queue_files_skips_non_queue_entry_lines(
    tmp_path: pathlib.Path,
) -> None:
    """scan_queue_files skips headings and prose lines in backlog files."""
    tasks_dir = tmp_path / "tasks"
    queues_dir = tasks_dir / "queues"
    _write_backlog(
        queues_dir,
        "coder",
        "# Coder Backlog\n\nSome intro text.\n\n- [ ] CODER-20260101-001-slug\n",
    )

    results = scan_queue_files(tasks_dir)

    assert len(results) == 1
    assert "CODER-20260101-001-slug" in results[0]["task_line"]


def test_scan_queue_files_handles_multiple_backlog_files(
    tmp_path: pathlib.Path,
) -> None:
    """scan_queue_files aggregates entries from all *_backlog.md files."""
    tasks_dir = tmp_path / "tasks"
    queues_dir = tasks_dir / "queues"
    _write_backlog(queues_dir, "coder", "- [ ] CODER-20260101-001-a\n")
    _write_backlog(queues_dir, "writer", "- [ ] WRITER-20260101-001-b\n")
    _write_backlog(queues_dir, "tester", "- [ ] TESTER-20260101-001-c\n")

    results = scan_queue_files(tasks_dir)

    assert len(results) == 3
    task_ids_found = {r["task_line"].split()[-1] for r in results}
    assert "CODER-20260101-001-a" in task_ids_found
    assert "WRITER-20260101-001-b" in task_ids_found
    assert "TESTER-20260101-001-c" in task_ids_found


def test_scan_queue_files_returns_empty_list_for_empty_backlog_file(
    tmp_path: pathlib.Path,
) -> None:
    """scan_queue_files returns [] when the backlog file exists but has no entries."""
    tasks_dir = tmp_path / "tasks"
    queues_dir = tasks_dir / "queues"
    _write_backlog(queues_dir, "coder", "# Coder Backlog\n\nNo tasks yet.\n")

    results = scan_queue_files(tasks_dir)

    assert results == []


# ---------------------------------------------------------------------------
# check_desync() — detect queue marker vs status.md state mismatches
# ---------------------------------------------------------------------------


def test_check_desync_returns_empty_when_all_in_sync(
    tmp_path: pathlib.Path,
) -> None:
    """check_desync returns [] when all queue markers match status.md states."""
    tasks_dir = tmp_path / "tasks"
    queues_dir = tasks_dir / "queues"
    team_root = str(tmp_path)

    _make_task_status(tasks_dir, "CODER-20260101-001-active", "WORKING")
    _make_task_status(tasks_dir, "CODER-20260101-002-done", "DONE")
    _write_backlog(
        queues_dir,
        "coder",
        "- [ ] CODER-20260101-001-active\n- [x] CODER-20260101-002-done\n",
    )

    desyncs = check_desync(tasks_dir, team_root)
    assert desyncs == []


def test_check_desync_detects_checked_marker_for_non_done_task(
    tmp_path: pathlib.Path,
) -> None:
    """check_desync flags a task marked [x] whose status.md state is not DONE."""
    tasks_dir = tmp_path / "tasks"
    queues_dir = tasks_dir / "queues"
    team_root = str(tmp_path)

    _make_task_status(tasks_dir, "CODER-20260101-001-working", "WORKING")
    _write_backlog(
        queues_dir,
        "coder",
        "- [x] CODER-20260101-001-working\n",
    )

    desyncs = check_desync(tasks_dir, team_root)
    assert len(desyncs) == 1
    queue_name, task_id, marker_str, state = desyncs[0]
    assert task_id == "CODER-20260101-001-working"
    assert marker_str == "[x]"
    assert state == "WORKING"


def test_check_desync_detects_unchecked_marker_for_done_task(
    tmp_path: pathlib.Path,
) -> None:
    """check_desync flags a task marked [ ] whose status.md state is DONE."""
    tasks_dir = tmp_path / "tasks"
    queues_dir = tasks_dir / "queues"
    team_root = str(tmp_path)

    _make_task_status(tasks_dir, "WRITER-20260101-001-docs", "DONE")
    _write_backlog(
        queues_dir,
        "writer",
        "- [ ] WRITER-20260101-001-docs\n",
    )

    desyncs = check_desync(tasks_dir, team_root)
    assert len(desyncs) == 1
    queue_name, task_id, marker_str, state = desyncs[0]
    assert task_id == "WRITER-20260101-001-docs"
    assert marker_str == "[ ]"
    assert state == "DONE"


def test_check_desync_treats_wont_do_as_done_state(
    tmp_path: pathlib.Path,
) -> None:
    """check_desync does not flag WONT-DO tasks when marker is [x]."""
    tasks_dir = tmp_path / "tasks"
    queues_dir = tasks_dir / "queues"
    team_root = str(tmp_path)

    _make_task_status(tasks_dir, "CODER-20260101-001-cancelled", "WONT-DO")
    _write_backlog(
        queues_dir,
        "coder",
        "- [x] CODER-20260101-001-cancelled\n",
    )

    desyncs = check_desync(tasks_dir, team_root)
    assert desyncs == []


def test_check_desync_skips_tasks_without_status_file(
    tmp_path: pathlib.Path,
) -> None:
    """check_desync silently skips queue entries that lack a status.md file."""
    tasks_dir = tmp_path / "tasks"
    queues_dir = tasks_dir / "queues"
    team_root = str(tmp_path)

    # Note: we do NOT create a status.md for this task
    tasks_dir.mkdir(parents=True, exist_ok=True)
    _write_backlog(
        queues_dir,
        "coder",
        "- [ ] CODER-20260101-001-missing-status\n",
    )

    desyncs = check_desync(tasks_dir, team_root)
    assert desyncs == []


def test_check_desync_returns_empty_when_no_queues_dir(
    tmp_path: pathlib.Path,
) -> None:
    """check_desync returns [] when the queues/ directory does not exist."""
    tasks_dir = tmp_path / "tasks"
    tasks_dir.mkdir()
    team_root = str(tmp_path)

    desyncs = check_desync(tasks_dir, team_root)
    assert desyncs == []


def test_check_desync_handles_multiple_desyncs_across_queues(
    tmp_path: pathlib.Path,
) -> None:
    """check_desync reports all desyncs found across multiple queue files."""
    tasks_dir = tmp_path / "tasks"
    queues_dir = tasks_dir / "queues"
    team_root = str(tmp_path)

    # Task 1: marked done but state is WORKING (desync)
    _make_task_status(tasks_dir, "CODER-20260101-001-active", "WORKING")
    _write_backlog(
        queues_dir,
        "coder",
        "- [x] CODER-20260101-001-active\n",
    )
    # Task 2: marked undone but state is DONE (desync)
    _make_task_status(tasks_dir, "WRITER-20260101-001-done", "DONE")
    _write_backlog(
        queues_dir,
        "writer",
        "- [ ] WRITER-20260101-001-done\n",
    )

    desyncs = check_desync(tasks_dir, team_root)
    assert len(desyncs) == 2
    task_ids = {d[1] for d in desyncs}
    assert "CODER-20260101-001-active" in task_ids
    assert "WRITER-20260101-001-done" in task_ids


def test_check_desync_reports_queue_name_in_each_desync(
    tmp_path: pathlib.Path,
) -> None:
    """check_desync includes the queue file name in each desync tuple."""
    tasks_dir = tmp_path / "tasks"
    queues_dir = tasks_dir / "queues"
    team_root = str(tmp_path)

    _make_task_status(tasks_dir, "CODER-20260101-001-bad", "WORKING")
    _write_backlog(
        queues_dir,
        "coder",
        "- [x] CODER-20260101-001-bad\n",
    )

    desyncs = check_desync(tasks_dir, team_root)
    assert len(desyncs) == 1
    queue_name = desyncs[0][0]
    assert queue_name == "coder_backlog"


def test_check_desync_ignores_blocked_and_waiting_as_not_done(
    tmp_path: pathlib.Path,
) -> None:
    """check_desync treats BLOCKED and WAITING as non-done states (marker [ ] is correct)."""
    tasks_dir = tmp_path / "tasks"
    queues_dir = tasks_dir / "queues"
    team_root = str(tmp_path)

    _make_task_status(tasks_dir, "CODER-20260101-001-blocked", "BLOCKED")
    _make_task_status(tasks_dir, "CODER-20260101-002-waiting", "WAITING")
    _write_backlog(
        queues_dir,
        "coder",
        "- [ ] CODER-20260101-001-blocked\n- [ ] CODER-20260101-002-waiting\n",
    )

    desyncs = check_desync(tasks_dir, team_root)
    assert desyncs == []


# ---------------------------------------------------------------------------
# main() --project — a project's own tasks
# ---------------------------------------------------------------------------


def _run_main(monkeypatch: pytest.MonkeyPatch, *argv: str) -> int:
    """Run main() with *argv*; return its exit status (0 when it returns)."""
    monkeypatch.setattr("sys.argv", ["pm_status.py", *argv])
    try:
        main()
    except SystemExit as exc:
        return int(exc.code or 0)
    return 0


def test_main_project_lists_that_projects_tasks(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """--project NAME reads <root>/projects/NAME/tasks, not <root>/tasks."""
    tasks_dir = tmp_path / "projects" / "my-project" / "tasks"
    _make_task_status(tasks_dir, "CODER-20260101-001-in-project", "WORKING")
    (tasks_dir / "queues").mkdir()
    _make_task_status(tmp_path / "projects" / "other" / "tasks", "CODER-20260101-002-elsewhere", "WORKING")

    status = _run_main(monkeypatch, "--team-root", str(tmp_path), "--project", "my-project", "-v")

    out = capsys.readouterr().out
    assert status == 0, out
    assert "CODER-20260101-001-in-project" in out
    assert "CODER-20260101-002-elsewhere" not in out


def test_main_project_reads_the_root_from_the_environment(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Without --team-root, --project takes the root from PGAI_AGENT_KANBAN_ROOT_PATH,
    whatever PGAI_PROJECT_ROOT a wake left exported."""
    _make_task_status(tmp_path / "projects" / "my-project" / "tasks", "CODER-20260101-001-in-project", "BACKLOG")
    monkeypatch.setenv("PGAI_AGENT_KANBAN_ROOT_PATH", str(tmp_path))
    monkeypatch.setenv("PGAI_PROJECT_ROOT", str(tmp_path / "projects" / "other"))
    monkeypatch.delenv("PGAI_TASKS_DIR", raising=False)

    status = _run_main(monkeypatch, "--project", "my-project")

    out = capsys.readouterr().out
    assert status == 0, out
    assert "CODER-20260101-001-in-project" in out


def test_main_project_with_an_empty_tasks_dir_exits_zero(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A just-created project (only tasks/queues/) prints that no task matched and exits 0."""
    (tmp_path / "projects" / "my-project" / "tasks" / "queues").mkdir(parents=True)

    status = _run_main(monkeypatch, "--team-root", str(tmp_path), "--project", "my-project", "-v")

    assert status == 0
    assert "No tasks found" in capsys.readouterr().out


def test_main_project_does_not_list_the_archive_folder_as_a_task(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """With only tasks/queues and the tasks/archive cleanup creates, no task is listed or counted."""
    tasks_dir = tmp_path / "projects" / "my-project" / "tasks"
    (tasks_dir / "queues").mkdir(parents=True)
    (tasks_dir / "archive" / "requirements").mkdir(parents=True)

    status = _run_main(monkeypatch, "--team-root", str(tmp_path), "--project", "my-project")

    out = capsys.readouterr().out
    assert status == 0, out
    assert "No tasks found" in out
    assert "archive" not in out
    assert "Total:" not in out


@pytest.mark.parametrize("folder", ["archive", "queues", "plans"])
def test_main_lists_a_real_task_without_status_beside_a_non_task_folder(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], folder: str
) -> None:
    """A real task folder with no status.md is still NO-STATUS; the kanban's own folder is not counted."""
    tasks_dir = tmp_path / "projects" / "my-project" / "tasks"
    (tasks_dir / folder).mkdir(parents=True)
    (tasks_dir / "CODER-20260101-001-no-status").mkdir()
    _make_task_status(tasks_dir, "CODER-20260101-002-working", "WORKING")

    status = _run_main(monkeypatch, "--team-root", str(tmp_path), "--project", "my-project", "-v")

    out = capsys.readouterr().out
    assert status == 0, out
    assert "Total: 2 " in out
    assert out.count("State: NO-STATUS") == 1
    assert "CODER-20260101-001-no-status" in out
    assert "CODER-20260101-002-working" in out
    assert f" {folder}\n" not in out


def test_main_project_names_the_create_command_for_a_missing_project(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """An unknown project exits 1 naming the tasks directory and create-project.sh."""
    status = _run_main(monkeypatch, "--team-root", str(tmp_path), "--project", "absent")

    err = capsys.readouterr().err
    assert status == 1
    assert str(tmp_path / "projects" / "absent" / "tasks") in err
    assert f"{tmp_path}/scripts/create-project.sh --project absent" in err


@pytest.mark.parametrize("name", ["My_App", "../escape", "-lead"])
def test_main_project_refuses_a_name_the_project_rule_rejects(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], name: str
) -> None:
    """A --project value that is not a project name is a usage error (exit 2)."""
    status = _run_main(monkeypatch, "--team-root", str(tmp_path), f"--project={name}")

    assert status == 2
    assert "is not a project name" in capsys.readouterr().err


@pytest.mark.parametrize("argv", [["--project", "demo"], [], ["--queues"], ["--check-desync"]])
def test_main_without_a_root_prints_one_line_naming_team_root(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], argv: list[str]
) -> None:
    """No --team-root and no root variable: one usage line naming --team-root, exit 2."""
    for name in ("PGAI_AGENT_KANBAN_ROOT_PATH", "KANBAN_ROOT", "PGAI_PROJECT_ROOT", "PGAI_TASKS_DIR"):
        monkeypatch.delenv(name, raising=False)

    status = _run_main(monkeypatch, *argv)

    captured = capsys.readouterr()
    assert status == 2
    assert captured.out == ""
    assert captured.err.count("\n") == 1, captured.err
    assert captured.err.startswith("pm_status.py: error: ")
    assert "--team-root PATH" in captured.err and "--kanban-root" not in captured.err


def test_main_project_root_names_the_root_without_project(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Without --project, a wake's PGAI_PROJECT_ROOT alone still names the tasks to list."""
    for name in ("PGAI_AGENT_KANBAN_ROOT_PATH", "KANBAN_ROOT", "PGAI_TASKS_DIR"):
        monkeypatch.delenv(name, raising=False)
    _make_task_status(tmp_path / "tasks", "CODER-20260101-001-in-root", "WORKING")
    monkeypatch.setenv("PGAI_PROJECT_ROOT", str(tmp_path))

    status = _run_main(monkeypatch)

    out = capsys.readouterr().out
    assert status == 0, out
    assert "CODER-20260101-001-in-root" in out
