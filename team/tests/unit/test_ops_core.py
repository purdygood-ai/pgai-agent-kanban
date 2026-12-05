"""
test_ops_core.py
================
Behavioral unit tests for the pgai_agent_kanban.ops package.

Covers:
  - ops/errors.py  — exception hierarchy and Ambiguous attributes
  - ops/context.py — OpsContext path-resolution helpers and from_env()
  - ops/resolve.py — resolve_item: exact match, prefix-glob, NotFound,
                     Ambiguous, task-without-status.md, intake-state fallback
  - ops/write.py   — halt/unhalt idempotency, halt_after sentinel content,
                     halt_global/unhalt_global, deposit_intake routing,
                     close_item task/intake paths, wontdo_item refusal on
                     non-task, delete_item terminal-state guard,
                     reset_item WORKING-state refusal
  - ops/__init__.py — every facade and submodule name resolves on first use,
                     star-import yields __all__, any other name is an
                     AttributeError, and importing the package loads no
                     submodule
  - ops/__main__.py — the verb table equals every module's CLI_VERBS, and a
                     verb imports only the module the table names for it

All tests use tmp_path.  No live filesystem paths, no process-env leakage.
"""

from __future__ import annotations

import inspect
import os
import pathlib
import re
import shutil
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

import pgai_agent_kanban.ops as ops
from pgai_agent_kanban.lib import queue_scan
from pgai_agent_kanban.ops import __main__ as ops_main
from pgai_agent_kanban.ops import locks, project_readme, projects, rc_state, read, seeded_templates, verdict
from pgai_agent_kanban.ops import write as ops_write
from pgai_agent_kanban.ops.errors import (
    Ambiguous,
    IoError,
    NotFound,
    OpsError,
    Refused,
    cli_exit_code,
)
from pgai_agent_kanban.lib.error_contract import parse_error_contract
from pgai_agent_kanban.ops.context import OpsContext
from pgai_agent_kanban.ops.resolve import (
    ResolveResult,
    _collect_prefix_matches,
    _read_intake_state,
    _read_task_state,
    resolve_item,
)
from pgai_agent_kanban.lib.terminal_states import CLOSED_STATES, canonical_state, is_terminal, normalize
from pgai_agent_kanban.ops.write import (
    halt,
    halt_after,
    halt_global,
    unhalt,
    unhalt_global,
    deposit_intake,
    close_item,
    delete_item,
    wontdo_item,
    reset_item,
    _cli_main as _write_cli_main,
)
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env

_TEAM_DIR = Path(__file__).resolve().parents[2]

# ---------------------------------------------------------------------------
# Helpers / mini fixture builders
# ---------------------------------------------------------------------------


def _make_project_tree(
    tmp_path: Path,
    project: str = "my-project",
) -> tuple[Path, OpsContext]:
    """Create a minimal project tree and return (project_root, ctx)."""
    kanban_root = tmp_path / "kanban"
    project_root = kanban_root / "projects" / project
    (project_root / "tasks" / "queues").mkdir(parents=True)
    (project_root / "bugs").mkdir(parents=True)
    (project_root / "priority").mkdir(parents=True)
    (project_root / "requirements").mkdir(parents=True)
    return project_root, OpsContext(kanban_root=kanban_root)


def _write_status_md(task_dir: Path, state: str, role: str = "CODER") -> None:
    """Write a minimal status.md into task_dir."""
    task_dir.mkdir(parents=True, exist_ok=True)
    (task_dir / "status.md").write_text(
        f"# Status\n\n## Task\n{task_dir.name}\n\n## Role\n{role}\n\n"
        f"## State\n{state}\n\n## Blockers\nnone\n\n## Needs Human\nno\n",
        encoding="utf-8",
    )


def _write_intake_file(intake_dir: Path, name: str, status: str = "open") -> Path:
    """Write a minimal intake .md file and return its path."""
    intake_dir.mkdir(parents=True, exist_ok=True)
    p = intake_dir / f"{name}.md"
    p.write_text(
        f"# {name}\n\n## Status\n{status}\n",
        encoding="utf-8",
    )
    return p


# ---------------------------------------------------------------------------
# ops/errors — exception hierarchy
# ---------------------------------------------------------------------------


def test_notfound_is_ops_error() -> None:
    """NotFound inherits from OpsError."""
    err = NotFound("missing item")
    assert isinstance(err, OpsError)


def test_ambiguous_is_ops_error() -> None:
    """Ambiguous inherits from OpsError."""
    err = Ambiguous("ambiguous match")
    assert isinstance(err, OpsError)


def test_refused_is_ops_error() -> None:
    """Refused inherits from OpsError."""
    err = Refused("operation not allowed")
    assert isinstance(err, OpsError)


def test_ioerror_is_ops_error() -> None:
    """IoError inherits from OpsError."""
    err = IoError("disk failure")
    assert isinstance(err, OpsError)


def test_ambiguous_carries_candidates_attribute() -> None:
    """Ambiguous exception stores the list of candidate paths in .candidates."""
    candidates = [pathlib.Path("/a"), pathlib.Path("/b")]
    err = Ambiguous("two matches", candidates=candidates)
    assert err.candidates == candidates


def test_ambiguous_stores_result_attribute() -> None:
    """Ambiguous exception stores the first-match result in .result."""
    fake_result = ResolveResult(item_type="task", path=pathlib.Path("/a"), state="DONE")
    err = Ambiguous("two matches", result=fake_result)
    assert err.result is fake_result


def test_ambiguous_defaults_candidates_to_empty_list() -> None:
    """Ambiguous defaults to an empty candidates list when none is supplied."""
    err = Ambiguous("no candidates given")
    assert err.candidates == []


def test_ambiguous_defaults_result_to_none() -> None:
    """Ambiguous defaults result to None when not supplied."""
    err = Ambiguous("no result given")
    assert err.result is None


def test_ioerror_preserves_cause_chain() -> None:
    """IoError can be chained from an OSError and preserves __cause__."""
    original = OSError("disk full")
    err = IoError("write failed")
    try:
        raise err from original
    except IoError as caught:
        assert caught.__cause__ is original


# ---------------------------------------------------------------------------
# ops/context — OpsContext path helpers
# ---------------------------------------------------------------------------


def test_ops_context_project_root_returns_projects_subdir(tmp_path: Path) -> None:
    """OpsContext.project_root returns kanban_root/projects/<project>."""
    ctx = OpsContext(kanban_root=tmp_path)
    assert ctx.project_root("alpha") == tmp_path / "projects" / "alpha"


def test_ops_context_tasks_dir_returns_tasks_subdir(tmp_path: Path) -> None:
    """OpsContext.tasks_dir returns kanban_root/projects/<project>/tasks."""
    ctx = OpsContext(kanban_root=tmp_path)
    assert ctx.tasks_dir("alpha") == tmp_path / "projects" / "alpha" / "tasks"


def test_ops_context_release_state_path(tmp_path: Path) -> None:
    """OpsContext.release_state_path returns the release-state.md path."""
    ctx = OpsContext(kanban_root=tmp_path)
    expected = tmp_path / "projects" / "alpha" / "release-state.md"
    assert ctx.release_state_path("alpha") == expected


def test_ops_context_queue_path(tmp_path: Path) -> None:
    """OpsContext.queue_path returns the <agent>_backlog.md path."""
    ctx = OpsContext(kanban_root=tmp_path)
    expected = tmp_path / "projects" / "alpha" / "tasks" / "queues" / "coder_backlog.md"
    assert ctx.queue_path("alpha", "coder") == expected


def test_ops_context_normalizes_kanban_root(tmp_path: Path) -> None:
    """OpsContext normalizes a string kanban_root to an absolute Path."""
    ctx = OpsContext(kanban_root=str(tmp_path))
    assert isinstance(ctx.kanban_root, pathlib.Path)
    assert ctx.kanban_root.is_absolute()


def test_ops_context_from_env_reads_kanban_root_env_var(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """OpsContext.from_env reads KANBAN_ROOT when PGAI_AGENT_KANBAN_ROOT_PATH is absent."""
    monkeypatch.delenv("PGAI_AGENT_KANBAN_ROOT_PATH", raising=False)
    monkeypatch.setenv("KANBAN_ROOT", str(tmp_path))
    ctx = OpsContext.from_env()
    assert ctx.kanban_root == tmp_path.resolve()


def test_ops_context_from_env_prefers_pgai_root_path_to_kanban_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The order env_bootstrap.sh states: PGAI_AGENT_KANBAN_ROOT_PATH, then KANBAN_ROOT."""
    monkeypatch.setenv("PGAI_AGENT_KANBAN_ROOT_PATH", str(tmp_path / "canonical"))
    monkeypatch.setenv("KANBAN_ROOT", str(tmp_path / "legacy"))
    assert OpsContext.from_env().kanban_root == (tmp_path / "canonical").resolve()


def test_ops_context_from_env_falls_back_to_pgai_root_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """OpsContext.from_env falls back to PGAI_AGENT_KANBAN_ROOT_PATH when KANBAN_ROOT is absent."""
    monkeypatch.delenv("KANBAN_ROOT", raising=False)
    monkeypatch.setenv("PGAI_AGENT_KANBAN_ROOT_PATH", str(tmp_path))
    ctx = OpsContext.from_env()
    assert ctx.kanban_root == tmp_path.resolve()


# ---------------------------------------------------------------------------
# ops/resolve — _collect_prefix_matches helper
# ---------------------------------------------------------------------------


def test_collect_prefix_matches_returns_empty_when_directory_absent(
    tmp_path: Path,
) -> None:
    """_collect_prefix_matches returns [] when the base directory does not exist."""
    result = _collect_prefix_matches(tmp_path / "nonexistent", "KEY", suffix="", is_dir=True)
    assert result == []


def test_collect_prefix_matches_finds_exact_directory_match(tmp_path: Path) -> None:
    """_collect_prefix_matches returns the exact directory when it exists."""
    d = tmp_path / "CODER-20260101-001-slug"
    d.mkdir()
    result = _collect_prefix_matches(tmp_path, "CODER-20260101-001-slug", suffix="", is_dir=True)
    assert result == [d]


def test_collect_prefix_matches_finds_prefix_directory_match(tmp_path: Path) -> None:
    """_collect_prefix_matches finds directories where name starts with key + '-'."""
    d = tmp_path / "CODER-20260101-001-myfunc"
    d.mkdir()
    result = _collect_prefix_matches(tmp_path, "CODER-20260101-001", suffix="", is_dir=True)
    assert result == [d]


def test_collect_prefix_matches_enforces_hyphen_boundary_on_prefix(
    tmp_path: Path,
) -> None:
    """_collect_prefix_matches does not match CODER-001-0020 for prefix 'CODER-001-002'."""
    # CODER-001-0020 should NOT match prefix CODER-001-002 (no hyphen after 002)
    d_wrong = tmp_path / "CODER-001-0020-slug"
    d_match = tmp_path / "CODER-001-002-slug"
    d_wrong.mkdir()
    d_match.mkdir()
    result = _collect_prefix_matches(tmp_path, "CODER-001-002", suffix="", is_dir=True)
    assert d_match in result
    assert d_wrong not in result


def test_collect_prefix_matches_finds_exact_file_match(tmp_path: Path) -> None:
    """_collect_prefix_matches returns the exact .md file when it exists."""
    f = tmp_path / "BUG-0001.md"
    f.write_text("# Bug", encoding="utf-8")
    result = _collect_prefix_matches(tmp_path, "BUG-0001", suffix=".md", is_dir=False)
    assert result == [f]


@pytest.mark.parametrize("is_dir", [False, True], ids=["file", "directory"])
def test_collect_prefix_matches_an_exact_match_is_the_only_match(tmp_path: Path, is_dir: bool) -> None:
    """An exact name is the whole answer: the longer names it prefixes are not pooled with it."""
    suffix = "" if is_dir else ".md"
    for name in ("v2.0.0-api", "v2.0.0-api-docs"):
        path = tmp_path / f"{name}{suffix}"
        if is_dir:
            path.mkdir()
        else:
            path.write_text("# Requirement", encoding="utf-8")
    assert _collect_prefix_matches(tmp_path, "v2.0.0-api", suffix=suffix, is_dir=is_dir) == [
        tmp_path / f"v2.0.0-api{suffix}"
    ]
    assert set(_collect_prefix_matches(tmp_path, "v2.0.0", suffix=suffix, is_dir=is_dir)) == {
        tmp_path / f"v2.0.0-api-docs{suffix}",
        tmp_path / f"v2.0.0-api{suffix}",
    }


# ---------------------------------------------------------------------------
# ops/resolve — _read_task_state and _read_intake_state
# ---------------------------------------------------------------------------


def test_read_task_state_returns_state_value(tmp_path: Path) -> None:
    """_read_task_state extracts the ## State value from status.md."""
    status = tmp_path / "status.md"
    status.write_text("## State\nWORKING\n", encoding="utf-8")
    assert _read_task_state(status) == "WORKING"


def test_read_task_state_returns_empty_string_when_heading_absent(
    tmp_path: Path,
) -> None:
    """_read_task_state returns '' when ## State is not in the file."""
    status = tmp_path / "status.md"
    status.write_text("## Role\nCODER\n", encoding="utf-8")
    assert _read_task_state(status) == ""


@pytest.mark.parametrize(
    "body, expected",
    [
        ("## Status\nrunning\n", "running"),  # reads ## Status directly
        ("## State\ndone\n", "done"),  # falls back to ## State when ## Status absent
        ("# Title\n\n## Notes\nsome notes\n", ""),  # neither heading present
    ],
)
def test_read_intake_state(tmp_path: Path, body: str, expected: str) -> None:
    """_read_intake_state reads ## Status, falls back to ## State, else returns ''."""
    f = tmp_path / "BUG-0001.md"
    f.write_text(body, encoding="utf-8")
    assert _read_intake_state(f) == expected


# ---------------------------------------------------------------------------
# ops/resolve — resolve_item
# ---------------------------------------------------------------------------


def test_resolve_item_raises_ops_error_when_project_root_absent(
    tmp_path: Path,
) -> None:
    """resolve_item raises OpsError when the project root directory does not exist."""
    ctx = OpsContext(kanban_root=tmp_path)
    with pytest.raises(OpsError, match="does not exist"):
        resolve_item(ctx, "nonexistent-project", "any-key")


def test_resolve_item_raises_not_found_when_key_matches_nothing(
    tmp_path: Path,
) -> None:
    """resolve_item raises NotFound when the key matches no task or intake item."""
    project_root, ctx = _make_project_tree(tmp_path)
    with pytest.raises(NotFound):
        resolve_item(ctx, "my-project", "CODER-99999999-999-ghost")


def test_resolve_item_resolves_task_exact_match(tmp_path: Path) -> None:
    """resolve_item returns a task ResolveResult for an exact task directory match."""
    project_root, ctx = _make_project_tree(tmp_path)
    task_dir = project_root / "tasks" / "CODER-20260101-001-myfunc"
    _write_status_md(task_dir, "BACKLOG")
    result = resolve_item(ctx, "my-project", "CODER-20260101-001-myfunc")
    assert result.item_type == "task"
    assert result.path == task_dir
    assert result.state == "BACKLOG"


def test_resolve_item_resolves_task_by_prefix(tmp_path: Path) -> None:
    """resolve_item resolves a task when a prefix uniquely matches one directory."""
    project_root, ctx = _make_project_tree(tmp_path)
    task_dir = project_root / "tasks" / "CODER-20260101-001-myfunc"
    _write_status_md(task_dir, "DONE")
    result = resolve_item(ctx, "my-project", "CODER-20260101-001")
    assert result.item_type == "task"
    assert result.state == "DONE"


def test_resolve_item_raises_ambiguous_when_prefix_matches_multiple_tasks(
    tmp_path: Path,
) -> None:
    """resolve_item raises Ambiguous when a prefix matches more than one task directory."""
    project_root, ctx = _make_project_tree(tmp_path)
    _write_status_md(project_root / "tasks" / "CODER-20260101-001-alpha", "DONE")
    _write_status_md(project_root / "tasks" / "CODER-20260101-001-beta", "DONE")
    with pytest.raises(Ambiguous) as exc_info:
        resolve_item(ctx, "my-project", "CODER-20260101-001")
    assert len(exc_info.value.candidates) == 2


def test_resolve_item_ambiguous_provides_first_candidate_as_result(
    tmp_path: Path,
) -> None:
    """resolve_item's Ambiguous exception includes a .result pointing to the first match."""
    project_root, ctx = _make_project_tree(tmp_path)
    _write_status_md(project_root / "tasks" / "CODER-20260101-001-alpha", "DONE")
    _write_status_md(project_root / "tasks" / "CODER-20260101-001-beta", "DONE")
    with pytest.raises(Ambiguous) as exc_info:
        resolve_item(ctx, "my-project", "CODER-20260101-001")
    assert exc_info.value.result is not None
    assert exc_info.value.result.item_type == "task"


def test_resolve_item_raises_ops_error_when_task_dir_missing_status_md(
    tmp_path: Path,
) -> None:
    """resolve_item raises OpsError when the task directory exists but lacks status.md."""
    project_root, ctx = _make_project_tree(tmp_path)
    task_dir = project_root / "tasks" / "CODER-20260101-002-broken"
    task_dir.mkdir(parents=True)
    # No status.md written
    with pytest.raises(OpsError, match="status.md is missing"):
        resolve_item(ctx, "my-project", "CODER-20260101-002-broken")


def test_resolve_item_resolves_bug_intake_file(tmp_path: Path) -> None:
    """resolve_item resolves a bug intake file in bugs/."""
    project_root, ctx = _make_project_tree(tmp_path)
    _write_intake_file(project_root / "bugs", "BUG-0001", status="open")
    result = resolve_item(ctx, "my-project", "BUG-0001")
    assert result.item_type == "bug"
    assert result.state == "open"


def test_resolve_item_resolves_priority_intake_file(tmp_path: Path) -> None:
    """resolve_item resolves a priority intake file in priority/."""
    project_root, ctx = _make_project_tree(tmp_path)
    _write_intake_file(project_root / "priority", "PRIORITY-0001", status="open")
    result = resolve_item(ctx, "my-project", "PRIORITY-0001")
    assert result.item_type == "priority"


def test_resolve_item_resolves_requirement_intake_file(tmp_path: Path) -> None:
    """resolve_item resolves a requirement intake file in requirements/."""
    project_root, ctx = _make_project_tree(tmp_path)
    _write_intake_file(project_root / "requirements", "v0.5.0-my-feature", status="running")
    result = resolve_item(ctx, "my-project", "v0.5.0-my-feature")
    assert result.item_type == "requirement"
    assert result.state == "running"


def test_resolve_item_resolves_an_exact_requirement_name_that_prefixes_another(tmp_path: Path) -> None:
    """A key naming one requirement whole resolves it; a shorter shared prefix stays ambiguous."""
    project_root, ctx = _make_project_tree(tmp_path)
    shorter = _write_intake_file(project_root / "requirements", "v2.0.0-api")
    _write_intake_file(project_root / "requirements", "v2.0.0-api-docs")
    result = resolve_item(ctx, "my-project", "v2.0.0-api")
    assert (result.item_type, result.path) == ("requirement", shorter)
    with pytest.raises(Ambiguous) as exc_info:
        resolve_item(ctx, "my-project", "v2.0.0")
    assert len(exc_info.value.candidates) == 2


def test_resolve_item_searches_tasks_before_bugs(tmp_path: Path) -> None:
    """resolve_item resolves as task when the key matches both a task and a bug."""
    project_root, ctx = _make_project_tree(tmp_path)
    # Create a task AND a bug with similar names (task wins by resolution order)
    _write_status_md(project_root / "tasks" / "SHARED-001-foo", "DONE")
    _write_intake_file(project_root / "bugs", "SHARED-001", status="open")
    result = resolve_item(ctx, "my-project", "SHARED-001-foo")
    assert result.item_type == "task"


# ---------------------------------------------------------------------------
# ops/write — halt / unhalt
# ---------------------------------------------------------------------------


def test_halt_creates_halt_sentinel(tmp_path: Path) -> None:
    """halt creates PROJECT_ROOT/HALT when it does not yet exist."""
    project_root, ctx = _make_project_tree(tmp_path)
    halt(ctx, "my-project")
    assert (project_root / "HALT").exists()


def test_halt_is_idempotent(tmp_path: Path) -> None:
    """halt does not raise when PROJECT_ROOT/HALT already exists."""
    project_root, ctx = _make_project_tree(tmp_path)
    (project_root / "HALT").touch()
    halt(ctx, "my-project")  # second call must not raise
    assert (project_root / "HALT").exists()


def test_halt_raises_ops_error_when_project_root_absent(tmp_path: Path) -> None:
    """halt raises OpsError when the project root does not exist."""
    ctx = OpsContext(kanban_root=tmp_path)
    with pytest.raises(OpsError):
        halt(ctx, "nonexistent-project")


def test_unhalt_removes_halt_sentinel(tmp_path: Path) -> None:
    """unhalt removes PROJECT_ROOT/HALT when it is present."""
    project_root, ctx = _make_project_tree(tmp_path)
    (project_root / "HALT").touch()
    unhalt(ctx, "my-project")
    assert not (project_root / "HALT").exists()


def test_unhalt_is_idempotent_when_halt_absent(tmp_path: Path) -> None:
    """unhalt does not raise when PROJECT_ROOT/HALT does not exist."""
    project_root, ctx = _make_project_tree(tmp_path)
    before = sorted(p.relative_to(project_root) for p in project_root.rglob("*"))
    unhalt(ctx, "my-project")  # no HALT file present — should be silent
    assert not (project_root / "HALT").exists()
    assert sorted(p.relative_to(project_root) for p in project_root.rglob("*")) == before


def test_unhalt_raises_ops_error_when_project_root_absent(tmp_path: Path) -> None:
    """unhalt raises OpsError when the project root does not exist."""
    ctx = OpsContext(kanban_root=tmp_path)
    with pytest.raises(OpsError):
        unhalt(ctx, "nonexistent-project")


# ---------------------------------------------------------------------------
# ops/write — halt_after sentinel content
# ---------------------------------------------------------------------------


def test_halt_after_writes_token_to_halt_after_file(tmp_path: Path) -> None:
    """halt_after writes the token followed by a newline to HALT-AFTER."""
    project_root, ctx = _make_project_tree(tmp_path)
    halt_after(ctx, "my-project", token="coder")
    content = (project_root / "HALT-AFTER").read_text(encoding="utf-8")
    assert content == "coder\n"


def test_halt_after_default_token_is_rc(tmp_path: Path) -> None:
    """halt_after defaults to the 'rc' token when none is specified."""
    project_root, ctx = _make_project_tree(tmp_path)
    halt_after(ctx, "my-project")
    content = (project_root / "HALT-AFTER").read_text(encoding="utf-8")
    assert content.strip() == "rc"


def test_halt_after_overwrites_existing_sentinel(tmp_path: Path) -> None:
    """halt_after overwrites any existing HALT-AFTER file."""
    project_root, ctx = _make_project_tree(tmp_path)
    (project_root / "HALT-AFTER").write_text("pm\n", encoding="utf-8")
    halt_after(ctx, "my-project", token="coder")
    content = (project_root / "HALT-AFTER").read_text(encoding="utf-8")
    assert content.strip() == "coder"


@pytest.mark.parametrize(
    "token",
    ["rc", "pm", "coder", "writer", "tester", "cm", "rc:v1.2.3"]
    + ["RC", "PM", "CODER", "WRITER", "TESTER", "CM", "RC:v1.2.3"],
)
def test_halt_after_arms_every_supported_token_in_either_case_as_given(tmp_path: Path, token: str) -> None:
    """Every token the wake's reader accepts, in upper or lower case, is written as given."""
    project_root, ctx = _make_project_tree(tmp_path)
    halt_after(ctx, "my-project", token=token)
    assert (project_root / "HALT-AFTER").read_text(encoding="utf-8") == f"{token}\n"


@pytest.mark.parametrize("existing", [None, b"coder\n"], ids=["no-sentinel", "armed-sentinel"])
def test_halt_after_refuses_an_unsupported_token_and_writes_nothing(tmp_path: Path, existing: bytes | None) -> None:
    """An unsupported token is refused dual-channel (exit 2) naming it and the supported
    set; an existing sentinel keeps its bytes and none is created."""
    project_root, ctx = _make_project_tree(tmp_path)
    sentinel = project_root / "HALT-AFTER"
    if existing is not None:
        sentinel.write_bytes(existing)
    with pytest.raises(Refused) as exc_info:
        halt_after(ctx, "my-project", token="rcc")
    contract = parse_error_contract(str(exc_info.value))
    assert contract is not None and contract["error"] == "halt-after.token_invalid"
    assert "'rcc'" in contract["message"]
    for supported in ("rc", "pm", "coder", "writer", "tester", "cm", "rc:vX.Y.Z"):
        assert supported in contract["message"]
    assert "--project my-project --key rc" in contract["remedy"]
    assert cli_exit_code(exc_info.value) == 2
    if existing is None:
        assert not sentinel.exists()
    else:
        assert sentinel.read_bytes() == existing
    assert sorted(p.name for p in project_root.iterdir() if p.name.startswith((".halt", "HALT"))) == (
        [] if existing is None else ["HALT-AFTER"]
    )


def test_halt_after_raises_ops_error_when_project_root_absent(tmp_path: Path) -> None:
    """halt_after raises OpsError when the project root does not exist."""
    ctx = OpsContext(kanban_root=tmp_path)
    with pytest.raises(OpsError):
        halt_after(ctx, "nonexistent-project")


# ---------------------------------------------------------------------------
# ops/write — halt_global / unhalt_global
# ---------------------------------------------------------------------------


def test_halt_global_creates_kanban_root_halt(tmp_path: Path) -> None:
    """halt_global creates KANBAN_ROOT/HALT."""
    kanban_root = tmp_path / "kanban"
    kanban_root.mkdir()
    ctx = OpsContext(kanban_root=kanban_root)
    halt_global(ctx)
    assert (kanban_root / "HALT").exists()


def test_halt_global_is_idempotent(tmp_path: Path) -> None:
    """halt_global does not raise when KANBAN_ROOT/HALT already exists."""
    kanban_root = tmp_path / "kanban"
    kanban_root.mkdir()
    (kanban_root / "HALT").touch()
    ctx = OpsContext(kanban_root=kanban_root)
    halt_global(ctx)  # second call should be silent
    assert (kanban_root / "HALT").is_file()


def test_unhalt_global_removes_kanban_root_halt(tmp_path: Path) -> None:
    """unhalt_global removes KANBAN_ROOT/HALT."""
    kanban_root = tmp_path / "kanban"
    kanban_root.mkdir()
    (kanban_root / "HALT").touch()
    ctx = OpsContext(kanban_root=kanban_root)
    unhalt_global(ctx)
    assert not (kanban_root / "HALT").exists()


def test_unhalt_global_is_idempotent_when_halt_absent(tmp_path: Path) -> None:
    """unhalt_global does not raise when KANBAN_ROOT/HALT is already absent."""
    kanban_root = tmp_path / "kanban"
    kanban_root.mkdir()
    ctx = OpsContext(kanban_root=kanban_root)
    unhalt_global(ctx)  # no HALT sentinel — must be silent
    assert not (kanban_root / "HALT").exists()
    assert list(kanban_root.iterdir()) == []


# ---------------------------------------------------------------------------
# ops/write — deposit_intake routing
# ---------------------------------------------------------------------------


def test_deposit_intake_routes_bug_prefix_to_bugs_directory(tmp_path: Path) -> None:
    """deposit_intake copies BUG-* files into the bugs/ subdirectory."""
    project_root, ctx = _make_project_tree(tmp_path)
    src = tmp_path / "BUG-0042-routed.md"
    src.write_text("# Bug report\n", encoding="utf-8")
    dest = deposit_intake(ctx, "my-project", src)
    assert dest == project_root / "bugs" / "BUG-0042-routed.md"
    assert dest.exists()


def test_deposit_intake_routes_priority_prefix_to_priority_directory(
    tmp_path: Path,
) -> None:
    """deposit_intake copies PRIORITY-* files into the priority/ subdirectory."""
    project_root, ctx = _make_project_tree(tmp_path)
    src = tmp_path / "PRIORITY-0001.md"
    src.write_text("# Priority item\n", encoding="utf-8")
    dest = deposit_intake(ctx, "my-project", src)
    assert dest == project_root / "priority" / "PRIORITY-0001.md"


def test_deposit_intake_routes_versioned_md_to_requirements_directory(
    tmp_path: Path,
) -> None:
    """deposit_intake copies v[0-9]*.md files into the requirements/ subdirectory."""
    project_root, ctx = _make_project_tree(tmp_path)
    src = tmp_path / "v1.2.3-my-feature.md"
    src.write_text("# Requirements\n", encoding="utf-8")
    dest = deposit_intake(ctx, "my-project", src)
    assert dest == project_root / "requirements" / "v1.2.3-my-feature.md"


def test_deposit_intake_raises_refused_for_unrecognized_filename(
    tmp_path: Path,
) -> None:
    """deposit_intake raises Refused when the filename does not match any routing pattern."""
    project_root, ctx = _make_project_tree(tmp_path)
    src = tmp_path / "random-file.md"
    src.write_text("content\n", encoding="utf-8")
    with pytest.raises(Refused):
        deposit_intake(ctx, "my-project", src)


def test_deposit_intake_raises_ops_error_when_source_absent(tmp_path: Path) -> None:
    """deposit_intake raises OpsError when the source file does not exist."""
    project_root, ctx = _make_project_tree(tmp_path)
    with pytest.raises(OpsError, match="does not exist"):
        deposit_intake(ctx, "my-project", tmp_path / "nonexistent.md")


def test_deposit_intake_raises_ops_error_when_target_already_exists(
    tmp_path: Path,
) -> None:
    """deposit_intake raises OpsError (no clobber) when a PRIORITY-* target already exists."""
    project_root, ctx = _make_project_tree(tmp_path)
    src = tmp_path / "PRIORITY-0042.md"
    src.write_text("content\n", encoding="utf-8")
    # Pre-create the destination
    (project_root / "priority" / "PRIORITY-0042.md").write_text("existing\n", encoding="utf-8")
    with pytest.raises(OpsError, match="no clobber"):
        deposit_intake(ctx, "my-project", src)


def test_deposit_intake_returns_deposited_path(tmp_path: Path) -> None:
    """deposit_intake returns the Path of the deposited file on success."""
    project_root, ctx = _make_project_tree(tmp_path)
    src = tmp_path / "BUG-0099-returned-path.md"
    src.write_text("# Bug\n", encoding="utf-8")
    result = deposit_intake(ctx, "my-project", src)
    assert isinstance(result, pathlib.Path)
    assert result.is_file()


def test_deposit_intake_preserves_file_content(tmp_path: Path) -> None:
    """deposit_intake copies the source content verbatim to the destination."""
    project_root, ctx = _make_project_tree(tmp_path)
    src = tmp_path / "BUG-0050-preserved-content.md"
    content = "# Bug Title\n\n## Details\nsome detail\n"
    src.write_text(content, encoding="utf-8")
    dest = deposit_intake(ctx, "my-project", src)
    assert dest.read_text(encoding="utf-8") == content


# ---------------------------------------------------------------------------
# ops/write — deposit_intake no-clobber at placement time
#
# deposit_intake pre-checks the target, copies the source to a temp file in
# the destination directory, then places it.  A target that appears between
# the pre-check and the placement must be refused by the placement itself.
# The tests below force that interleaving deterministically by hooking the
# copy step (the point between pre-check and placement) rather than by
# racing two threads or processes and hoping the scheduler cooperates.
# ---------------------------------------------------------------------------


_INTAKE_TEMP_PREFIX = ".deposit_intake_tmp_"


def _temp_files_in(directory: Path) -> list[str]:
    """Return the names of deposit temp files left in ``directory``."""
    return sorted(n for n in os.listdir(directory) if n.startswith(_INTAKE_TEMP_PREFIX))


def _copy2_then(callback):
    """Build a shutil.copy2 stand-in that runs ``callback`` once, after the first copy.

    The first call performs the real copy and then invokes ``callback()``;
    every later call (including one made from inside the callback) is a plain
    real copy.  Patching shutil.copy2 with the result injects work at the
    exact point between deposit_intake's pre-check and its placement.
    """
    real_copy2 = shutil.copy2
    fired = {"done": False}

    def hooked(src, dst, *args, **kwargs):
        result = real_copy2(src, dst, *args, **kwargs)
        if not fired["done"]:
            fired["done"] = True
            callback()
        return result

    return hooked


def test_deposit_intake_refuses_target_that_appears_after_precheck(tmp_path: Path) -> None:
    """A PRIORITY-* target created after the pre-check passes is refused at placement, not overwritten.

    The pre-existing content survives byte-for-byte and the refusal is the
    same no-clobber OpsError the pre-check raises.
    """
    project_root, ctx = _make_project_tree(tmp_path)
    src = tmp_path / "PRIORITY-0060.md"
    src.write_text("late depositor\n", encoding="utf-8")
    target = project_root / "priority" / "PRIORITY-0060.md"
    winner_bytes = b"# already landed\n\nbinary-ish \x00 payload\n"

    def land_first() -> None:
        target.write_bytes(winner_bytes)

    with patch("shutil.copy2", new=_copy2_then(land_first)):
        with pytest.raises(OpsError, match="no clobber"):
            deposit_intake(ctx, "my-project", src)

    assert target.read_bytes() == winner_bytes, "placement must not replace a target that appeared after the pre-check"


def test_deposit_intake_leaves_no_temp_file_after_placement_refusal(tmp_path: Path) -> None:
    """The temp file is removed from the destination directory when placement is refused."""
    project_root, ctx = _make_project_tree(tmp_path)
    src = tmp_path / "PRIORITY-0061.md"
    src.write_text("late depositor\n", encoding="utf-8")
    priority_dir = project_root / "priority"

    def land_first() -> None:
        (priority_dir / "PRIORITY-0061.md").write_text("first\n", encoding="utf-8")

    with patch("shutil.copy2", new=_copy2_then(land_first)):
        with pytest.raises(OpsError, match="no clobber"):
            deposit_intake(ctx, "my-project", src)

    assert _temp_files_in(priority_dir) == []
    assert sorted(os.listdir(priority_dir)) == ["PRIORITY-0061.md"]


def test_deposit_intake_leaves_no_temp_file_after_success(tmp_path: Path) -> None:
    """Only the deposited file and the claim record remain in bugs/ after a successful deposit."""
    project_root, ctx = _make_project_tree(tmp_path)
    src = tmp_path / "BUG-0062-no-temp-left.md"
    src.write_text("content\n", encoding="utf-8")
    bugs_dir = project_root / "bugs"

    dest = deposit_intake(ctx, "my-project", src)

    assert _temp_files_in(bugs_dir) == []
    assert sorted(os.listdir(bugs_dir)) == [".bug-claims.log", "BUG-0062-no-temp-left.md"]
    assert dest.stat().st_nlink == 1, "the temp name must be unlinked after placement"
    assert dest.stat().st_mode & 0o777 == 0o644


def test_deposit_intake_interleaved_depositors_first_placement_wins(tmp_path: Path) -> None:
    """Two PRIORITY-* depositors of one basename yield one exit 0 and one exit 3 via the CLI path.

    Depositor A passes the pre-check first but is held before placement;
    depositor B runs to completion in that window and places its file.
    When A resumes, its placement is refused (exit 3) and B's content is
    what survives -- the first file to land is the one kept.  Driving
    ``_cli_main`` exercises the same exit-code mapping intake.sh relies on.
    """
    project_root, ctx = _make_project_tree(tmp_path)
    src_a = tmp_path / "a" / "PRIORITY-0063-same-name.md"
    src_b = tmp_path / "b" / "PRIORITY-0063-same-name.md"
    src_a.parent.mkdir()
    src_b.parent.mkdir()
    src_a.write_text("depositor A\n", encoding="utf-8")
    src_b.write_text("depositor B\n", encoding="utf-8")
    priority_dir = project_root / "priority"
    exit_codes: list[int] = []

    def depositor_b_runs_to_completion() -> None:
        exit_codes.append(_write_cli_main(["deposit_intake", str(project_root), str(src_b)]))

    with patch("shutil.copy2", new=_copy2_then(depositor_b_runs_to_completion)):
        exit_codes.append(_write_cli_main(["deposit_intake", str(project_root), str(src_a)]))

    assert sorted(exit_codes) == [0, 3], f"expected one success and one no-clobber refusal, got {exit_codes}"
    assert exit_codes == [0, 3], "B (first to place) succeeds; A (held past the pre-check) is refused"
    target = priority_dir / "PRIORITY-0063-same-name.md"
    assert target.read_text(encoding="utf-8") == "depositor B\n"
    assert _temp_files_in(priority_dir) == []
    assert sorted(os.listdir(priority_dir)) == ["PRIORITY-0063-same-name.md"]


# ---------------------------------------------------------------------------
# ops/write — close_item on agent task
# ---------------------------------------------------------------------------


def _setup_task_with_queue(tmp_path: Path, task_id: str, state: str) -> tuple[Path, OpsContext]:
    """Build a project tree with a task and a queue entry, return (project_root, ctx)."""
    project_root, ctx = _make_project_tree(tmp_path)
    agent = task_id.split("-")[0].lower()
    task_dir = project_root / "tasks" / task_id
    _write_status_md(task_dir, state)
    queue_file = project_root / "tasks" / "queues" / f"{agent}_backlog.md"
    queue_file.write_text(f"- [ ] {task_id}\n", encoding="utf-8")
    return project_root, ctx


def test_close_item_sets_task_state_to_done(tmp_path: Path) -> None:
    """close_item writes DONE to ## State in the task's status.md."""
    task_id = "CODER-20260101-001-myfunc"
    project_root, ctx = _setup_task_with_queue(tmp_path, task_id, "WORKING")
    close_item(ctx, "my-project", task_id)
    text = (project_root / "tasks" / task_id / "status.md").read_text(encoding="utf-8")
    assert "## State\nDONE" in text


def test_close_item_clears_blockers_to_none(tmp_path: Path) -> None:
    """close_item sets ## Blockers to 'none' in the task's status.md."""
    task_id = "CODER-20260101-001-myfunc"
    project_root, ctx = _setup_task_with_queue(tmp_path, task_id, "WORKING")
    # Add a blocker
    status_path = project_root / "tasks" / task_id / "status.md"
    content = status_path.read_text(encoding="utf-8").replace(
        "## Blockers\nnone\n", "## Blockers\nsomething blocking\n"
    )
    status_path.write_text(content, encoding="utf-8")
    close_item(ctx, "my-project", task_id)
    text = status_path.read_text(encoding="utf-8")
    assert "## Blockers\nnone" in text


def test_close_item_raises_not_found_for_missing_task(tmp_path: Path) -> None:
    """close_item raises NotFound when the task key does not exist."""
    project_root, ctx = _make_project_tree(tmp_path)
    with pytest.raises(NotFound):
        close_item(ctx, "my-project", "CODER-99999999-001-ghost")


def test_close_item_raises_ops_error_for_invalid_intake_state(
    tmp_path: Path,
) -> None:
    """close_item raises OpsError when an invalid state is supplied for an intake item."""
    project_root, ctx = _make_project_tree(tmp_path)
    _write_intake_file(project_root / "bugs", "BUG-0001", status="open")
    with pytest.raises(OpsError, match="close.invalid_state"):
        close_item(ctx, "my-project", "BUG-0001", state="invalid-state")


def test_close_item_refuses_retired_superseded_state_with_wont_do_remedy(tmp_path: Path) -> None:
    """``superseded`` is not a close state: close_item refuses it dual-channel,
    naming --state wont-do with the real project and key, and writes nothing."""
    project_root, ctx = _make_project_tree(tmp_path)
    bug = _write_intake_file(project_root / "bugs", "BUG-0001", status="open")
    before = bug.read_text(encoding="utf-8")
    with pytest.raises(OpsError) as excinfo:
        close_item(ctx, "my-project", "BUG-0001", state="superseded")
    text = str(excinfo.value)
    assert cli_exit_code(excinfo.value) == 1
    assert "error:   close.invalid_state" in text
    assert "message: " in text
    remedy = next(line for line in text.splitlines() if line.startswith("remedy:"))
    assert "--state wont-do" in remedy
    assert "--project my-project" in remedy and "--key BUG-0001" in remedy
    assert "<" not in remedy
    assert bug.read_text(encoding="utf-8") == before


@pytest.mark.parametrize("state", CLOSED_STATES)
def test_close_item_closes_an_intake_item_to_each_closed_state(tmp_path: Path, state: str) -> None:
    """done, wont-do and duplicate -- the closed states -- close an intake item
    (duplicate with a note naming the surviving item)."""
    project_root, ctx = _make_project_tree(tmp_path)
    bug = _write_intake_file(project_root / "bugs", "BUG-0001", status="open")
    _write_intake_file(project_root / "bugs", "BUG-0002", status="open")
    note = "duplicate of BUG-0002" if state == "duplicate" else ""
    close_item(ctx, "my-project", "BUG-0001", state=state, note=note)
    assert f"## Status\n{state}\n" in bug.read_text(encoding="utf-8")


def test_closed_states_and_the_retired_alias() -> None:
    """The closed states are done, wont-do and duplicate; superseded reads as wont-do."""
    assert CLOSED_STATES == ("done", "wont-do", "duplicate")
    assert canonical_state("superseded") == "wont-do"
    assert canonical_state(" Superseded ") == "wont-do"
    assert canonical_state("WONT-DO") == "wont-do"
    assert canonical_state("open") == "open"


@pytest.mark.parametrize(
    ("state", "written"),
    [("wont-do", "WONT-DO"), ("done", "DONE"), ("duplicate", "DONE")],
)
def test_close_item_on_a_task_writes_the_state_it_names_and_the_note(
    tmp_path: Path, state: str, written: str
) -> None:
    """--state wont-do retires a task as wontdo_item does; any other closed state writes DONE.
    The note is stored either way, and the returned state is the one written."""
    task_id = "CODER-20260101-004-retire"
    project_root, ctx = _setup_task_with_queue(tmp_path, task_id, "BACKLOG")
    assert close_item(ctx, "my-project", task_id, state=state, note="why") == written
    text = (project_root / "tasks" / task_id / "status.md").read_text(encoding="utf-8")
    assert f"## State\n{written}\n" in text
    assert "## Close Note\nwhy\n" in text
    queue = (project_root / "tasks" / "queues" / "coder_backlog.md").read_text(encoding="utf-8")
    assert queue == f"- [x] {task_id}\n"


def test_close_item_wont_do_on_a_task_is_the_wontdo_write(tmp_path: Path) -> None:
    """close --state wont-do on a task leaves the bytes wontdo_item leaves."""
    task_id = "CODER-20260101-004-retire"
    closed_root, closed_ctx = _setup_task_with_queue(tmp_path / "closed", task_id, "BACKLOG")
    retired_root, retired_ctx = _setup_task_with_queue(tmp_path / "retired", task_id, "BACKLOG")
    close_item(closed_ctx, "my-project", task_id, state="wont-do", note="not planned")
    wontdo_item(retired_ctx, "my-project", task_id, note="not planned")
    for rel in (f"tasks/{task_id}/status.md", "tasks/queues/coder_backlog.md"):
        assert (closed_root / rel).read_bytes() == (retired_root / rel).read_bytes(), rel


def test_close_item_dry_run_on_a_task_names_the_state_and_writes_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    task_id = "CODER-20260101-004-retire"
    project_root, ctx = _setup_task_with_queue(tmp_path, task_id, "BACKLOG")
    status = project_root / "tasks" / task_id / "status.md"
    before = status.read_bytes()
    assert close_item(ctx, "my-project", task_id, state="wont-do", note="why", dry_run=True) == "WONT-DO"
    assert "BACKLOG -> WONT-DO" in capsys.readouterr().out
    assert status.read_bytes() == before


def _write_statusless_requirement(project_root: Path, text: str) -> Path:
    path = project_root / "requirements" / "v0.3.0-new-thing.md"
    path.write_text(text, encoding="utf-8")
    return path


@pytest.mark.parametrize(
    ("before", "after"),
    [
        (
            "# Requirements: v0.3.0 — new thing\n\n## Target Version\nv0.3.0\n",
            "# Requirements: v0.3.0 — new thing\n\n## Status\nwont-do\n\n## Close Note\nnot now\n"
            "\n## Target Version\nv0.3.0\n",
        ),
        (
            "# Req\n\n## Title\nNew thing\n\n## Target Version\nv0.3.0\n",
            "# Req\n\n## Title\nNew thing\n\n## Status\nwont-do\n\n## Close Note\nnot now\n"
            "\n## Target Version\nv0.3.0\n",
        ),
    ],
    ids=["after-the-first-heading", "after-title"],
)
def test_close_item_creates_a_missing_status_section(tmp_path: Path, before: str, after: str) -> None:
    """A requirement filed without ## Status is closed: the section is created
    (after ## Title, else after the first heading) and the state and note written."""
    project_root, ctx = _make_project_tree(tmp_path)
    req = _write_statusless_requirement(project_root, before)
    assert close_item(ctx, "my-project", "v0.3.0", state="wont-do", note="not now") == "wont-do"
    assert req.read_text(encoding="utf-8") == after


def test_a_closed_statusless_requirement_is_no_longer_eligible(tmp_path: Path) -> None:
    """Discovery reads an absent ## Status as open; once closed the file is not queued."""
    import io

    from pgai_agent_kanban.discovery.eligibility import list_eligible_requirements

    project_root, ctx = _make_project_tree(tmp_path)
    template = _TEAM_DIR / "templates" / "project" / "release" / "REQUIREMENTS-TEMPLATE.md"
    text = template.read_text(encoding="utf-8").replace("## Status\nopen\n\n", "")
    _write_statusless_requirement(project_root, text.replace("vX.Y.Z", "v0.3.0"))

    def eligible() -> list:
        return list(list_eligible_requirements(project_root / "requirements", "v0.2.0", err=io.StringIO()))

    assert eligible(), "a requirement with no ## Status is read as open"
    close_item(ctx, "my-project", "v0.3.0", state="wont-do", note="not now")
    assert eligible() == []


@pytest.mark.parametrize("flavour", ["release", "document"])
def test_requirements_templates_carry_status_open(flavour: str) -> None:
    from pgai_agent_kanban.lib.md_fields import field_value

    template = _TEAM_DIR / "templates" / "project" / flavour / "REQUIREMENTS-TEMPLATE.md"
    assert field_value(template.read_text(encoding="utf-8"), "Status") == "open"


def test_close_item_dry_run_does_not_modify_status_md(tmp_path: Path) -> None:
    """close_item with dry_run=True prints the intended change without writing."""
    task_id = "CODER-20260101-001-myfunc"
    project_root, ctx = _setup_task_with_queue(tmp_path, task_id, "WORKING")
    original = (project_root / "tasks" / task_id / "status.md").read_text(encoding="utf-8")
    close_item(ctx, "my-project", task_id, dry_run=True)
    after = (project_root / "tasks" / task_id / "status.md").read_text(encoding="utf-8")
    assert after == original


# ---------------------------------------------------------------------------
# ops/write — wontdo_item
# ---------------------------------------------------------------------------


def test_wontdo_item_sets_task_state_to_wont_do(tmp_path: Path) -> None:
    """wontdo_item writes WONT-DO to ## State in the task's status.md."""
    task_id = "CODER-20260101-002-wont"
    project_root, ctx = _setup_task_with_queue(tmp_path, task_id, "BACKLOG")
    wontdo_item(ctx, "my-project", task_id)
    text = (project_root / "tasks" / task_id / "status.md").read_text(encoding="utf-8")
    assert "## State\nWONT-DO" in text


def test_wontdo_item_without_note_writes_the_state_change_alone(tmp_path: Path) -> None:
    """With no note, status.md is the old file with only the state changed."""
    task_id = "CODER-20260101-002-wont"
    project_root, ctx = _setup_task_with_queue(tmp_path, task_id, "BACKLOG")
    status_path = project_root / "tasks" / task_id / "status.md"
    expected = status_path.read_text(encoding="utf-8").replace("## State\nBACKLOG\n", "## State\nWONT-DO\n")
    wontdo_item(ctx, "my-project", task_id)
    assert status_path.read_text(encoding="utf-8") == expected


def test_wontdo_item_records_the_note_in_close_note_after_state(tmp_path: Path) -> None:
    """A note is written to ## Close Note, created directly after ## State."""
    task_id = "CODER-20260101-002-wont"
    project_root, ctx = _setup_task_with_queue(tmp_path, task_id, "BACKLOG")
    status_path = project_root / "tasks" / task_id / "status.md"
    wontdo_item(ctx, "my-project", task_id, note="superseded by the next ticket")
    text = status_path.read_text(encoding="utf-8")
    assert "## State\nWONT-DO\n\n## Close Note\nsuperseded by the next ticket\n\n## Blockers\nnone" in text
    assert text.count("## Close Note") == 1


def test_wontdo_item_replaces_an_existing_close_note(tmp_path: Path) -> None:
    """A second retirement with a note replaces the earlier reason in place."""
    task_id = "CODER-20260101-002-wont"
    project_root, ctx = _setup_task_with_queue(tmp_path, task_id, "BACKLOG")
    status_path = project_root / "tasks" / task_id / "status.md"
    wontdo_item(ctx, "my-project", task_id, note="first reason")
    wontdo_item(ctx, "my-project", task_id, note="second reason")
    text = status_path.read_text(encoding="utf-8")
    assert "## Close Note\nsecond reason\n" in text
    assert "first reason" not in text
    assert text.count("## Close Note") == 1


@pytest.mark.parametrize(
    ("note", "remedy_note"), [("dup of BUG-0002", "'dup of BUG-0002'"), ("", "'not planned'")], ids=["note", "no-note"]
)
def test_wontdo_item_refuses_a_bug_naming_the_close_command(tmp_path: Path, note: str, remedy_note: str) -> None:
    """A bug key is refused dual-channel (wontdo.not_a_task), the remedy the
    installed close.sh --state wont-do command for that bug; nothing is written."""
    project_root, ctx = _make_project_tree(tmp_path)
    bug = _write_intake_file(project_root / "bugs", "BUG-0001-crash", status="open")
    before = bug.read_text(encoding="utf-8")
    with pytest.raises(OpsError) as caught:
        wontdo_item(ctx, "my-project", "BUG-0001", note=note)
    text = str(caught.value)
    assert text.startswith("error:   wontdo.not_a_task\n"), text
    assert "message: wontdo.sh: BUG-0001-crash is a bug, not a task" in text
    assert text.endswith(
        f"remedy:  {ctx.kanban_root}/scripts/close.sh --project my-project --key BUG-0001-crash "
        f"--state wont-do --note {remedy_note}"
    ), text
    assert bug.read_text(encoding="utf-8") == before


# ---------------------------------------------------------------------------
# ops/write — delete_item terminal-state guard
# ---------------------------------------------------------------------------


def test_delete_item_raises_refused_for_non_terminal_task(tmp_path: Path) -> None:
    """delete_item raises Refused when the task is in a non-terminal state."""
    task_id = "CODER-20260101-003-active"
    project_root, ctx = _setup_task_with_queue(tmp_path, task_id, "WORKING")
    with pytest.raises(Refused, match="not a terminal state"):
        delete_item(ctx, "my-project", task_id)


def test_delete_item_removes_terminal_task_directory(tmp_path: Path) -> None:
    """delete_item removes the task directory when the task is in a terminal state."""
    task_id = "CODER-20260101-004-done"
    project_root, ctx = _setup_task_with_queue(tmp_path, task_id, "DONE")
    task_dir = project_root / "tasks" / task_id
    delete_item(ctx, "my-project", task_id)
    assert not task_dir.exists()


def test_delete_item_force_bypasses_terminal_state_guard(tmp_path: Path) -> None:
    """delete_item with force=True deletes regardless of state."""
    task_id = "CODER-20260101-005-forced"
    project_root, ctx = _setup_task_with_queue(tmp_path, task_id, "WORKING")
    task_dir = project_root / "tasks" / task_id
    delete_item(ctx, "my-project", task_id, force=True)
    assert not task_dir.exists()


def test_delete_item_dry_run_refuses_a_non_terminal_task_as_the_real_run_does(tmp_path: Path) -> None:
    """dry_run applies the guard: the same Refused text, and nothing is removed."""
    task_id = "CODER-20260101-006-active"
    project_root, ctx = _setup_task_with_queue(tmp_path, task_id, "WORKING")
    with pytest.raises(Refused) as dry:
        delete_item(ctx, "my-project", task_id, dry_run=True)
    with pytest.raises(Refused) as real:
        delete_item(ctx, "my-project", task_id)
    assert str(dry.value) == str(real.value)
    assert (project_root / "tasks" / task_id / "status.md").is_file()


@pytest.mark.parametrize(
    "state, force", [("DONE", False), ("WORKING", True)], ids=["terminal-state", "forced-non-terminal"]
)
def test_delete_item_dry_run_returns_what_would_be_deleted_and_removes_nothing(
    tmp_path: Path, state: str, force: bool
) -> None:
    """dry_run returns the item a real run would delete and leaves it and its queue line in place."""
    task_id = "CODER-20260101-007-preview"
    project_root, ctx = _setup_task_with_queue(tmp_path, task_id, state)
    queue_file = project_root / "tasks" / "queues" / "coder_backlog.md"
    queue_before = queue_file.read_bytes()
    found = delete_item(ctx, "my-project", task_id, force=force, dry_run=True)
    assert (found.item_type, found.path, found.state) == ("task", project_root / "tasks" / task_id, state)
    assert (project_root / "tasks" / task_id).is_dir()
    assert queue_file.read_bytes() == queue_before


@pytest.mark.parametrize("dry_run", [True, False], ids=["dry-run", "real"])
@pytest.mark.parametrize("kind", ["task", "requirement"])
def test_delete_item_dry_run_refuses_an_ambiguous_key(tmp_path: Path, kind: str, dry_run: bool) -> None:
    """An ambiguous prefix is refused (exit 2), real run and dry run alike, deleting nothing.

    The refusal says nothing was deleted because the key is ambiguous and
    lists every candidate; no line claims the key resolved to a first match.
    """
    project_root, ctx = _make_project_tree(tmp_path)
    if kind == "task":
        key = "CODER-20260101-008"
        candidates = [project_root / "tasks" / f"{key}-alpha", project_root / "tasks" / f"{key}-beta"]
        for task_dir in candidates:
            _write_status_md(task_dir, "DONE")
    else:
        key = "v2.0.0"
        candidates = [
            _write_intake_file(project_root / "requirements", name, status="done")
            for name in ("v2.0.0-api-docs", "v2.0.0-api")
        ]
    with pytest.raises(Ambiguous) as exc_info:
        delete_item(ctx, "my-project", key, force=True, dry_run=dry_run)
    message = str(exc_info.value)
    assert cli_exit_code(exc_info.value) == 2
    assert message.splitlines()[0].startswith(
        f"delete_item: refused to delete {key!r} — the key is ambiguous, so nothing was deleted"
    )
    for candidate in candidates:
        assert f"delete_item:   {candidate}" in message.splitlines()
        assert candidate.exists()
    assert "resolving to first match" not in message
    assert "resolved" not in message
    assert sorted(exc_info.value.candidates) == sorted(candidates)


@pytest.mark.parametrize(
    ("op", "verb"), [("close_item", "close"), ("reset_item", "reset"), ("wontdo_item", "retire")]
)
@pytest.mark.parametrize("kind", ["task", "requirement"])
def test_close_reset_and_wontdo_refuse_an_ambiguous_key_changing_nothing(
    tmp_path: Path, kind: str, op: str, verb: str
) -> None:
    """An ambiguous prefix given to close_item, reset_item or wontdo_item is refused (exit 2), changing nothing.

    The refusal stays an Ambiguous, says nothing was changed because the key
    is ambiguous and lists every candidate; no line claims the key resolved
    to a first match.
    """
    project_root, ctx = _make_project_tree(tmp_path)
    if kind == "task":
        key = "CODER-20260101-009"
        candidates = [project_root / "tasks" / f"{key}-alpha", project_root / "tasks" / f"{key}-beta"]
        for task_dir in candidates:
            _write_status_md(task_dir, "DONE")
        documents = [task_dir / "status.md" for task_dir in candidates]
    else:
        key = "v2.0.0"
        candidates = [
            _write_intake_file(project_root / "requirements", name, status="open")
            for name in ("v2.0.0-api-docs", "v2.0.0-api")
        ]
        documents = list(candidates)
    before = [document.read_bytes() for document in documents]
    with pytest.raises(Ambiguous) as exc_info:
        {"close_item": close_item, "reset_item": reset_item, "wontdo_item": wontdo_item}[op](ctx, "my-project", key)
    message = str(exc_info.value)
    assert cli_exit_code(exc_info.value) == 2
    assert message.splitlines()[0].startswith(
        f"{op}: refused to {verb} {key!r} — the key is ambiguous, so nothing was changed"
    )
    for candidate in candidates:
        assert f"{op}:   {candidate}" in message.splitlines()
    assert "resolving to first match" not in message
    assert "resolved" not in message
    assert sorted(exc_info.value.candidates) == sorted(candidates)
    assert [document.read_bytes() for document in documents] == before


def test_delete_item_raises_not_found_for_missing_key(tmp_path: Path) -> None:
    """delete_item raises NotFound when the key matches no task or intake item."""
    project_root, ctx = _make_project_tree(tmp_path)
    with pytest.raises(NotFound):
        delete_item(ctx, "my-project", "CODER-ghost-key")


# ---------------------------------------------------------------------------
# ops/write — reset_item WORKING state refusal
# ---------------------------------------------------------------------------


def test_reset_item_raises_refused_when_task_is_working(tmp_path: Path) -> None:
    """reset_item raises Refused and leaves the task untouched when state is WORKING."""
    task_id = "CODER-20260101-006-running"
    project_root, ctx = _setup_task_with_queue(tmp_path, task_id, "WORKING")
    status_path = project_root / "tasks" / task_id / "status.md"
    original = status_path.read_text(encoding="utf-8")
    with pytest.raises(Refused, match="WORKING"):
        reset_item(ctx, "my-project", task_id)
    # Status must remain unmodified
    assert status_path.read_text(encoding="utf-8") == original


def test_reset_item_regenerates_status_md_for_done_task(tmp_path: Path) -> None:
    """reset_item rewrites status.md to BACKLOG state for a DONE task."""
    task_id = "CODER-20260101-007-done"
    project_root, ctx = _setup_task_with_queue(tmp_path, task_id, "DONE")
    reset_item(ctx, "my-project", task_id)
    text = (project_root / "tasks" / task_id / "status.md").read_text(encoding="utf-8")
    assert "## State\nBACKLOG" in text


def test_reset_item_raises_not_found_for_missing_task(tmp_path: Path) -> None:
    """reset_item raises NotFound when the key matches nothing."""
    project_root, ctx = _make_project_tree(tmp_path)
    with pytest.raises(NotFound):
        reset_item(ctx, "my-project", "CODER-ghost-task")


# ---------------------------------------------------------------------------
# ops/write — reset_item requirement intake (fresh-decompose recipe, an earlier defect)
# ---------------------------------------------------------------------------


def _write_requirement_file(
    project_root: Path,
    stem: str,
    status: str = "running",
    pm_task_id: str = "PM-20260101-001-decompose-v0-5-0",
) -> Path:
    """Write a requirement intake .md file with ## Status and ## PM Task fields."""
    req_dir = project_root / "requirements"
    req_dir.mkdir(parents=True, exist_ok=True)
    p = req_dir / f"{stem}.md"
    p.write_text(
        f"# {stem}\n\n" f"## Status\n{status}\n\n" f"## PM Task\n{pm_task_id}\n",
        encoding="utf-8",
    )
    return p


def test_reset_item_requirement_sets_status_to_open(tmp_path: Path) -> None:
    """reset_item sets ## Status to 'open' in a requirement file."""
    project_root, ctx = _make_project_tree(tmp_path)
    req_path = _write_requirement_file(project_root, "v0.5.0-my-feature", status="running")
    reset_item(ctx, "my-project", "v0.5.0-my-feature")
    text = req_path.read_text(encoding="utf-8")
    assert "## Status\nopen" in text


@pytest.mark.parametrize("kind", ["requirements", "bugs"])
def test_reset_item_creates_a_missing_status_section_holding_open(tmp_path: Path, kind: str) -> None:
    """reset on an intake file with no ## Status creates the section after the title, holding open."""
    project_root, ctx = _make_project_tree(tmp_path)
    stem = "v0.3.0-new-thing" if kind == "requirements" else "BUG-0007-no-status"
    path = project_root / kind / f"{stem}.md"
    path.write_text(f"# {stem}\n\n## Category\nmisc\n", encoding="utf-8")
    reset_item(ctx, "my-project", stem)
    assert path.read_text(encoding="utf-8") == f"# {stem}\n\n## Status\nopen\n\n## Category\nmisc\n"


def test_reset_item_requirement_clears_pm_task_to_none(tmp_path: Path) -> None:
    """reset_item clears ## PM Task to 'none' in a requirement file (fresh-decompose recipe)."""
    project_root, ctx = _make_project_tree(tmp_path)
    req_path = _write_requirement_file(
        project_root,
        "v0.5.0-my-feature",
        status="running",
        pm_task_id="PM-20260101-001-decompose-v0-5-0",
    )
    reset_item(ctx, "my-project", "v0.5.0-my-feature")
    text = req_path.read_text(encoding="utf-8")
    assert "## PM Task\nnone" in text


def test_reset_item_requirement_leaves_pm_backlog_untouched(tmp_path: Path) -> None:
    """reset_item does NOT flip pm_backlog.md marker for requirement resets (an earlier defect).

    The fresh-decompose recipe leaves pm_backlog.md byte-identical so GUARD 4
    does not see a dangling non-[x] entry and defer all project selection.
    """
    project_root, ctx = _make_project_tree(tmp_path)
    pm_task_id = "PM-20260101-001-decompose-v0-5-0"
    _write_requirement_file(project_root, "v0.5.0-my-feature", status="running", pm_task_id=pm_task_id)
    # Pre-populate pm_backlog with the PM task marked done ([x]).
    pm_backlog = project_root / "tasks" / "queues" / "pm_backlog.md"
    original_backlog = f"- [x] {pm_task_id}\n"
    pm_backlog.write_text(original_backlog, encoding="utf-8")

    reset_item(ctx, "my-project", "v0.5.0-my-feature")

    # pm_backlog.md must be byte-identical after the reset.
    assert (
        pm_backlog.read_text(encoding="utf-8") == original_backlog
    ), "reset_item must not modify pm_backlog.md for requirement resets"


# ---------------------------------------------------------------------------
# lib.terminal_states — normalize and is_terminal
# ---------------------------------------------------------------------------


def test_normalize_lowercases_and_strips() -> None:
    """normalize returns a lowercased, stripped string."""
    assert normalize("DONE") == "done"
    assert normalize("  WONT-DO  ") == "wont-do"
    assert normalize("wont-do") == "wont-do"
    assert normalize("WORKING") == "working"


@pytest.mark.parametrize(
    "state, expected",
    [
        ("done", True),  # lowercase 'done'
        ("DONE", True),  # uppercase 'DONE' (task form)
        ("wont-do", True),  # lowercase 'wont-do' (intake form written by close.sh)
        ("WONT-DO", True),  # uppercase 'WONT-DO' (task form)
        ("running", False),  # non-terminal intake state
        ("open", False),  # non-terminal intake state
        ("WORKING", False),  # non-terminal task state
        ("blocked", False),  # non-terminal state
        ("superseded", True),  # retired value in an existing file: reads as wont-do
        ("duplicate", True),  # closed in favour of the item it duplicates
        ("needs-operator", False),  # active intake state: waiting on an answer
    ],
)
def test_is_terminal(state: str, expected: bool) -> None:
    """is_terminal recognizes done/wont-do (either case, and the retired
    "superseded" read as wont-do) as terminal, everything else as not."""
    assert is_terminal(state) is expected


# ---------------------------------------------------------------------------
# delete_item — an earlier defect regression: wont-do intake item
# ---------------------------------------------------------------------------


def test_delete_item_accepts_wont_do_intake_item(tmp_path: Path) -> None:
    """delete_item deletes an intake item with state 'wont-do' without --force (an earlier defect)."""
    project_root, ctx = _make_project_tree(tmp_path)
    bug_path = _write_intake_file(project_root / "bugs", "BUG-0029", status="wont-do")
    delete_item(ctx, "my-project", "BUG-0029")
    assert not bug_path.exists()


def test_delete_item_accepts_done_intake_item(tmp_path: Path) -> None:
    """delete_item deletes an intake item with state 'done' without --force."""
    project_root, ctx = _make_project_tree(tmp_path)
    bug_path = _write_intake_file(project_root / "bugs", "BUG-0099", status="done")
    delete_item(ctx, "my-project", "BUG-0099")
    assert not bug_path.exists()


def test_delete_item_refuses_running_intake_item(tmp_path: Path) -> None:
    """delete_item raises Refused for a 'running' intake item (negative preserved)."""
    project_root, ctx = _make_project_tree(tmp_path)
    bug_path = _write_intake_file(project_root / "bugs", "BUG-0100", status="running")
    with pytest.raises(Refused, match="not a terminal state"):
        delete_item(ctx, "my-project", "BUG-0100")
    assert bug_path.exists()


def test_delete_item_accepts_wont_do_task(tmp_path: Path) -> None:
    """delete_item deletes a task in WONT-DO state without --force."""
    task_id = "CODER-20260101-010-wontdo"
    project_root, ctx = _setup_task_with_queue(tmp_path, task_id, "WONT-DO")
    task_dir = project_root / "tasks" / task_id
    delete_item(ctx, "my-project", task_id)
    assert not task_dir.exists()


def test_delete_item_refusal_message_uses_lowercase_canonical_form(
    tmp_path: Path,
) -> None:
    """delete_item's refusal message names terminal states in canonical lowercase form."""
    project_root, ctx = _make_project_tree(tmp_path)
    bug_path = _write_intake_file(project_root / "bugs", "BUG-0101", status="running")
    with pytest.raises(Refused) as exc_info:
        delete_item(ctx, "my-project", "BUG-0101")
    message = str(exc_info.value)
    # The remedy text must mention the canonical lowercase names.
    assert "done" in message
    assert "wont-do" in message
    assert "duplicate" in message


# ---------------------------------------------------------------------------
# ops/__init__.py — names resolve lazily
# ---------------------------------------------------------------------------

_SUBMODULE_NAMES = (
    "write",
    "read",
    "locks",
    "projects",
    "verdict",
    "rc_state",
    "seeded_templates",
    "resolve",
    "errors",
    "context",
)


def _python(tmp_path: Path, *argv: str) -> subprocess.CompletedProcess:
    """Run the suite's interpreter on this tree's package, from a scratch directory."""
    env = build_scrubbed_env(home_dir=tmp_path / "home", extra_env={"PYTHONPATH": str(_TEAM_DIR)})
    return subprocess.run(
        [sys.executable, *argv], capture_output=True, text=True, env=env, cwd=str(tmp_path), timeout=60, check=False
    )


def _imported_package_modules(stderr: str) -> list[str]:
    """The package modules a ``-X importtime`` run's stderr reports, in import order."""
    names = [line.rsplit("|", 1)[-1].strip() for line in stderr.splitlines() if line.startswith("import time:")]
    return [name for name in names if name.split(".")[0] == "pgai_agent_kanban"]


@pytest.mark.parametrize("name", [*ops.__all__, *_SUBMODULE_NAMES])
def test_every_facade_and_submodule_name_imports_from_the_package(name: str) -> None:
    namespace: dict[str, object] = {}
    exec(f"from pgai_agent_kanban.ops import {name}", namespace)
    assert namespace[name] is getattr(ops, name)
    if name in _SUBMODULE_NAMES:
        assert namespace[name] is sys.modules[f"pgai_agent_kanban.ops.{name}"]
    else:
        assert getattr(sys.modules[ops._FACADE[name]], name) is namespace[name]


def test_the_facade_table_names_exactly_all() -> None:
    assert sorted(ops._FACADE) == sorted(ops.__all__)
    assert len(ops.__all__) == len(set(ops.__all__))


def test_star_import_yields_all() -> None:
    namespace: dict[str, object] = {}
    exec("from pgai_agent_kanban.ops import *", namespace)
    assert sorted(name for name in namespace if name != "__builtins__") == sorted(ops.__all__)


def test_an_unknown_name_raises_attribute_error() -> None:
    with pytest.raises(AttributeError, match="'pgai_agent_kanban.ops' has no attribute 'no_such_name'"):
        ops.no_such_name  # noqa: B018 -- the attribute read is the behaviour under test
    with pytest.raises(ImportError):
        exec("from pgai_agent_kanban.ops import no_such_name", {})


def test_importing_the_package_loads_no_submodule(tmp_path: Path) -> None:
    code = "import sys, pgai_agent_kanban.ops; print(sorted(m for m in sys.modules if m.startswith('pgai_agent_kanban')))"
    result = _python(tmp_path, "-c", code)
    assert (result.returncode, result.stdout) == (0, "['pgai_agent_kanban', 'pgai_agent_kanban.ops']\n"), result.stderr


# ---------------------------------------------------------------------------
# ops/__main__.py — the verb table
# ---------------------------------------------------------------------------

_CLI_MODULES = (read, projects, seeded_templates, project_readme, locks, verdict, rc_state, ops_write)


def test_the_verb_table_equals_every_module_cli_verbs() -> None:
    served = [verb for module in _CLI_MODULES for verb in module.CLI_VERBS]
    assert len(served) == len(set(served)), "a verb is in two modules' CLI_VERBS"
    assert sorted(ops_main.VERB_MODULES) == sorted(served)
    for verb, module_name in ops_main.VERB_MODULES.items():
        if verb == "scan_queue":
            # lib/queue_scan owns the scan; ops.write still serves the verb too.
            assert module_name == queue_scan.__name__
            assert verb in ops_write.CLI_VERBS
        else:
            assert verb in sys.modules[module_name].CLI_VERBS, (verb, module_name)


def test_write_cli_verbs_are_the_verbs_its_cli_main_dispatches() -> None:
    source = inspect.getsource(ops_write._cli_main)
    dispatched = set(re.findall(r'verb\s*==\s*"(\w+)"', source))
    for group in re.findall(r"verb\s+in\s+\(([^)]*)\)", source):
        dispatched.update(re.findall(r'"(\w+)"', group))
    assert dispatched == set(ops_write.CLI_VERBS)


@pytest.mark.parametrize(
    "argv",
    [
        ["scan_queue", "{queue}", "{tasks}", "", "0", "W=*"],
        ["scan_queue", "{queue}", "{tasks}", "", "0", "Q-not-a-rule"],
        ["scan_queue", "{tasks}/absent.md", "{tasks}", "", "0", "W=*"],
        ["scan_queue", "{queue}", "{tasks}", "", "x", "W=*"],
        ["scan_queue"],
    ],
    ids=["selects", "bad-rule", "absent-queue", "bad-limit", "no-arguments"],
)
def test_scan_queue_through_queue_scan_matches_ops_write(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], argv: list[str]
) -> None:
    queue, tasks = tmp_path / "coder_backlog.md", tmp_path / "tasks"
    tasks.mkdir()
    queue.write_text("- [W] CODER-20260101-001-a\n- [ ] CODER-20260101-002-b\n", encoding="utf-8")
    args = [arg.format(queue=queue, tasks=tasks) for arg in argv]
    via_write = (_write_cli_main(args), capsys.readouterr())
    via_queue_scan = (queue_scan.ops_cli_main(args), capsys.readouterr())
    assert via_queue_scan == via_write


@pytest.mark.parametrize(
    "verb", sorted({module: verb for verb, module in ops_main.VERB_MODULES.items()}.values())
)
def test_a_verb_imports_only_what_its_table_module_imports(tmp_path: Path, verb: str) -> None:
    module_name = ops_main.VERB_MODULES[verb]
    entry = ops_main._ENTRY_POINTS.get(module_name, "_cli_main")
    # Both run the verb with no arguments (its usage refusal) and list the ops
    # submodules loaded: directly through the module's own CLI function, and
    # through the package entry point.
    report = "\nprint(sorted(n for n in sys.modules if n.startswith('pgai_agent_kanban.ops.')))"
    run = "\ntry:\n    {call}\nexcept SystemExit:\n    pass"
    head = f"import sys; sys.argv = ['ops', {verb!r}]; import pgai_agent_kanban.ops"
    direct = head + run.format(call=f"import {module_name} as m; m.{entry}()") + report
    via_main = head + run.format(call="import runpy; runpy.run_module('pgai_agent_kanban.ops', run_name='__main__')")
    via_main += report
    expected, dispatched = _python(tmp_path, "-c", direct), _python(tmp_path, "-c", via_main)
    loaded = dispatched.stdout.splitlines()[-1]
    assert loaded == expected.stdout.splitlines()[-1], (dispatched.stderr, expected.stderr)
    if module_name.startswith("pgai_agent_kanban.ops."):
        assert repr(module_name) in loaded


def test_scan_queue_verb_imports_at_most_eight_package_modules(tmp_path: Path) -> None:
    queue, tasks = tmp_path / "coder_backlog.md", tmp_path / "tasks"
    tasks.mkdir()
    queue.write_text("- [W] CODER-20260101-001-a\n", encoding="utf-8")
    pattern = "^[A-Z]+-[0-9]{8}-[0-9]{3}-[a-z0-9-]+$"
    argv = ["-X", "importtime", "-m", "pgai_agent_kanban.ops", "scan_queue", str(queue), str(tasks), pattern, "0", "W=*"]
    result = _python(tmp_path, *argv)
    assert (result.returncode, result.stdout) == (0, "CODER-20260101-001-a\n"), result.stderr
    modules = _imported_package_modules(result.stderr)
    assert "pgai_agent_kanban.lib.queue_scan" in modules
    assert not [name for name in modules if name.startswith("pgai_agent_kanban.ops.")], modules
    assert len(modules) <= 8, modules
