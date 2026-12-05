"""
test_metrics_aggregator.py
==========================
Behavioral unit tests for team/scripts/lib/metrics_aggregator.py.

All filesystem seams are constructed in tmp_path (pytest-managed).  No real
kanban root, git repo, or live disk state is accessed.

Functions / behaviors under test:
  - canonicalize_model: shortname -> canonical model ID mapping
  - read_field_from_markdown: extract heading-based field from text
  - normalise_version: strip/add 'v' prefix
  - _zero_token_entry / _add_tokens: token accumulator helpers
  - _extract_token_counts: handle legacy and new-schema tokens.json
  - load_tokens_json: load from disk, handle absent/malformed files
  - read_rc_version: read ## Release Version from README.md
  - read_agent: resolution priority chain
  - scan_tasks: walk tasks directory, return records
  - aggregate_rc: full RC rollup written to metrics/rc/<v>.json, carrying
    codegraph_queries only for an RC whose tasks counted a code-graph run
  - aggregate_day: per-day rollup written to metrics/day/<day>.json
  - day_rollup and --day DAY --print: the same payload, with the day's task
    count, computed without writing any file
  - day parity: aggregate_day and pm-agent/aggregate_tokens.build_day_rollup
    put a record on the same UTC day (Z, +HH:MM, -HH:MM, padded, no offset)
  - both tokens.json shapes: the RC and day rollups of dispatch-shape files
    whose latest call failed (written by the real writer) equal those of the
    same totals in the old shape, and count each file's top-level totals once
"""

from __future__ import annotations

import importlib.util
import json
import pathlib
import subprocess
import sys
from typing import Any

import pytest

# ---------------------------------------------------------------------------
# Ensure the metrics_aggregator module is importable from the dev tree.
# ---------------------------------------------------------------------------
_REPO_ROOT = pathlib.Path(__file__).parent.parent.parent.parent  # team/../..
_LIB_PATH = _REPO_ROOT / "team" / "scripts" / "lib"
if str(_LIB_PATH) not in sys.path:
    sys.path.insert(0, str(_LIB_PATH))

import metrics_aggregator as ma  # noqa: E402
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env  # noqa: E402
from tests.fixtures.tokens_json_shapes import (  # noqa: E402
    FAILED_CALL,
    flat_call,
    old_shape,
    per_model_call,
    write_dispatch_shape,
    write_record,
    write_scripted_shape,
    write_scripted_then_diagnosed_shape,
)

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_tokens_json(
    tmp_path: pathlib.Path,
    task_name: str,
    model: str = "claude-sonnet-4-6",
    input_tokens: int = 100,
    output_tokens: int = 50,
    cache_read: int = 0,
    cache_write: int = 0,
    invocations: int = 1,
    timestamp: str | None = "2026-05-17T12:00:00",
    rc_version: str | None = "v0.24.7",
    role: str = "coder",
    elapsed_seconds: Any = "__unset__",
) -> pathlib.Path:
    """Create a minimal task directory with tokens.json and README.md.

    elapsed_seconds is omitted from tokens.json entirely when left at its
    "__unset__" sentinel (matching the many pre-existing tokens.json files
    that predate the field); pass None explicitly to write a JSON null, or
    any other value (numeric or not) to write it as-is.
    """
    task_dir = tmp_path / "tasks" / task_name
    (task_dir / "artifacts").mkdir(parents=True, exist_ok=True)

    tokens: dict[str, Any] = {
        "model": model,
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "cache_read_input_tokens": cache_read,
        "cache_creation_input_tokens": cache_write,
        "invocations": invocations,
    }
    if timestamp:
        tokens["timestamp"] = timestamp
    if elapsed_seconds != "__unset__":
        tokens["elapsed_seconds"] = elapsed_seconds

    (task_dir / "artifacts" / "tokens.json").write_text(json.dumps(tokens), encoding="utf-8")

    if rc_version is not None:
        (task_dir / "README.md").write_text(
            f"# Task\n\n## Release Version\n{rc_version}\n\n## Role\n{role}\n",
            encoding="utf-8",
        )
    return task_dir


def _make_project_dir(tmp_path: pathlib.Path, project_name: str) -> pathlib.Path:
    """Create projects/<name>/ directory under tmp_path."""
    proj = tmp_path / "projects" / project_name
    proj.mkdir(parents=True, exist_ok=True)
    return proj


# ---------------------------------------------------------------------------
# canonicalize_model
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "raw, expected",
    [
        ("opus", "claude-opus-4-8"),  # shortname maps to canonical
        ("sonnet", "claude-sonnet-4-6"),
        ("haiku", "claude-haiku-4-5-20251001"),
        ("claude-sonnet-4-6", "claude-sonnet-4-6"),  # already canonical, unchanged
        ("", ""),  # empty input
        ("some-vendor-model-1", "some-vendor-model-1"),  # unknown dashed id, assumed canonical
    ],
)
def test_canonicalize_model(raw: str, expected: str) -> None:
    """canonicalize_model maps known shortnames to canonical ids and passes through the rest."""
    assert ma.canonicalize_model(raw) == expected


# ---------------------------------------------------------------------------
# read_field_from_markdown
# ---------------------------------------------------------------------------


def test_read_field_extracts_value_after_heading() -> None:
    """read_field_from_markdown returns the first non-blank line after '## Heading'."""
    text = "# Task\n\n## Release Version\nv0.24.7\n\n## Other\nignored\n"
    assert ma.read_field_from_markdown(text, "Release Version") == "v0.24.7"


def test_read_field_returns_none_when_heading_absent() -> None:
    """read_field_from_markdown returns None when the heading is not found."""
    text = "# Task\n\n## Other Field\nvalue\n"
    assert ma.read_field_from_markdown(text, "Release Version") is None


def test_read_field_returns_none_when_heading_has_no_value() -> None:
    """read_field_from_markdown returns None when no value follows the heading."""
    text = "# Task\n\n## Release Version\n"
    assert ma.read_field_from_markdown(text, "Release Version") is None


def test_read_field_skips_blank_lines_before_value() -> None:
    """read_field_from_markdown skips blank lines between the heading and value."""
    text = "## Release Version\n\n\nv0.25.0\n"
    assert ma.read_field_from_markdown(text, "Release Version") == "v0.25.0"


# ---------------------------------------------------------------------------
# normalise_version
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "raw, expected",
    [
        ("0.24.7", "v0.24.7"),  # prepends 'v' when absent
        ("v0.24.7", "v0.24.7"),  # unchanged when already present
        ("  v0.24.7  ", "v0.24.7"),  # strips surrounding whitespace
    ],
)
def test_normalise_version(raw: str, expected: str) -> None:
    """normalise_version normalizes a version string to a 'v'-prefixed, trimmed form."""
    assert ma.normalise_version(raw) == expected


# ---------------------------------------------------------------------------
# _zero_token_entry / _add_tokens
# ---------------------------------------------------------------------------


def test_zero_token_entry_returns_all_zeros() -> None:
    """_zero_token_entry returns a dict with all fields set to zero."""
    entry = ma._zero_token_entry()
    assert entry["input"] == 0
    assert entry["output"] == 0
    assert entry["cache_read"] == 0
    assert entry["cache_write"] == 0
    assert entry["invocations"] == 0


def test_add_tokens_accumulates_into_target() -> None:
    """_add_tokens accumulates token counts into the target dict in place."""
    target = ma._zero_token_entry()
    ma._add_tokens(target, 100, 50, 10, 5, 1)
    ma._add_tokens(target, 200, 100, 20, 10, 2)
    assert target["input"] == 300
    assert target["output"] == 150
    assert target["cache_read"] == 30
    assert target["cache_write"] == 15
    assert target["invocations"] == 3


# ---------------------------------------------------------------------------
# _extract_token_counts — legacy vs new schema
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("provider", "expected_input"),
    [({}, 500), ({"provider": "claude"}, 500), ({"provider": "codex"}, 450)],
    ids=["no-provider", "claude", "codex-input-includes-cache-reads"],
)
def test_extract_token_counts_handles_legacy_schema(provider: dict[str, str], expected_input: int) -> None:
    """_extract_token_counts reads top-level token fields in legacy schema; the input count is the
    part not served from cache, so a codex record's 50 cache reads leave its input."""
    tok = {
        "model": "sonnet",
        "input_tokens": 500,
        "output_tokens": 200,
        "cache_read_input_tokens": 50,
        "cache_creation_input_tokens": 10,
        "invocations": 2,
        **provider,
    }
    canonical_model, inp, out, cr, cw, inv = ma._extract_token_counts(tok)
    assert canonical_model == "claude-sonnet-4-6"  # shortname mapped
    assert inp == expected_input
    assert ma._extract_model_usage_entries(tok, 2)[0][1] == expected_input
    assert out == 200
    assert cr == 50
    assert cw == 10
    assert inv == 2


def test_extract_token_counts_handles_new_schema_with_model_usage() -> None:
    """_extract_token_counts sums across model_usage entries in new schema."""
    tok = {
        "invocations": 1,
        "model_usage": {
            "claude-sonnet-4-6": {
                "input_tokens": 300,
                "output_tokens": 150,
                "cache_read_input_tokens": 20,
                "cache_creation_input_tokens": 5,
            },
            "claude-opus-4-8": {
                "input_tokens": 100,
                "output_tokens": 50,
                "cache_read_input_tokens": 10,
                "cache_creation_input_tokens": 2,
            },
        },
    }
    _, inp, out, cr, cw, inv = ma._extract_token_counts(tok)
    assert inp == 400
    assert out == 200
    assert cr == 30
    assert cw == 7
    assert inv == 1


# ---------------------------------------------------------------------------
# _extract_elapsed_seconds
# ---------------------------------------------------------------------------


def test_extract_elapsed_seconds_returns_int_value() -> None:
    """A well-formed integer elapsed_seconds is returned as-is."""
    assert ma._extract_elapsed_seconds({"elapsed_seconds": 245}) == 245


def test_extract_elapsed_seconds_returns_float_value() -> None:
    """A well-formed float elapsed_seconds is returned as-is."""
    assert ma._extract_elapsed_seconds({"elapsed_seconds": 12.5}) == 12.5


def test_extract_elapsed_seconds_returns_none_when_absent() -> None:
    """A tokens.json with no elapsed_seconds field yields None, not zero."""
    assert ma._extract_elapsed_seconds({}) is None


def test_extract_elapsed_seconds_returns_none_for_non_numeric_string() -> None:
    """A non-numeric elapsed_seconds (e.g. a stray string) yields None."""
    assert ma._extract_elapsed_seconds({"elapsed_seconds": "unknown"}) is None


def test_extract_elapsed_seconds_returns_none_for_null() -> None:
    """A JSON null elapsed_seconds yields None."""
    assert ma._extract_elapsed_seconds({"elapsed_seconds": None}) is None


def test_extract_elapsed_seconds_returns_none_for_bool() -> None:
    """A bool elapsed_seconds is rejected even though bool is an int subclass."""
    assert ma._extract_elapsed_seconds({"elapsed_seconds": True}) is None
    assert ma._extract_elapsed_seconds({"elapsed_seconds": False}) is None


# ---------------------------------------------------------------------------
# load_tokens_json
# ---------------------------------------------------------------------------


def test_load_tokens_json_returns_dict_for_valid_file(tmp_path: pathlib.Path) -> None:
    """load_tokens_json returns a dict for a well-formed tokens.json."""
    task_dir = tmp_path / "my-task"
    (task_dir / "artifacts").mkdir(parents=True)
    (task_dir / "artifacts" / "tokens.json").write_text(
        '{"model": "claude-sonnet-4-6", "input_tokens": 100}', encoding="utf-8"
    )
    result = ma.load_tokens_json(task_dir)
    assert isinstance(result, dict)
    assert result["model"] == "claude-sonnet-4-6"


def test_load_tokens_json_returns_none_when_file_absent(tmp_path: pathlib.Path) -> None:
    """load_tokens_json returns None silently when tokens.json does not exist."""
    task_dir = tmp_path / "no-tokens-task"
    task_dir.mkdir()
    assert ma.load_tokens_json(task_dir) is None


def test_load_tokens_json_returns_none_for_malformed_json(
    tmp_path: pathlib.Path, capsys: pytest.CaptureFixture
) -> None:
    """load_tokens_json returns None and writes a warning for malformed JSON."""
    task_dir = tmp_path / "bad-task"
    (task_dir / "artifacts").mkdir(parents=True)
    (task_dir / "artifacts" / "tokens.json").write_text("not valid json", encoding="utf-8")
    result = ma.load_tokens_json(task_dir)
    assert result is None
    captured = capsys.readouterr()
    assert "WARNING" in captured.err or "skipping" in captured.err.lower()


# ---------------------------------------------------------------------------
# read_rc_version
# ---------------------------------------------------------------------------


def test_read_rc_version_extracts_version_from_readme(tmp_path: pathlib.Path) -> None:
    """read_rc_version returns the '## Release Version' value from README.md."""
    task_dir = tmp_path / "my-task"
    task_dir.mkdir()
    (task_dir / "README.md").write_text("# Task\n\n## Release Version\nv0.24.7\n", encoding="utf-8")
    assert ma.read_rc_version(task_dir) == "v0.24.7"


def test_read_rc_version_returns_none_when_readme_absent(tmp_path: pathlib.Path) -> None:
    """read_rc_version returns None when README.md does not exist."""
    task_dir = tmp_path / "no-readme"
    task_dir.mkdir()
    assert ma.read_rc_version(task_dir) is None


def test_read_rc_version_returns_none_when_field_absent(tmp_path: pathlib.Path) -> None:
    """read_rc_version returns None when the ## Release Version heading is missing."""
    task_dir = tmp_path / "my-task"
    task_dir.mkdir()
    (task_dir / "README.md").write_text("# Task\n\n## Owner\ncoder\n", encoding="utf-8")
    assert ma.read_rc_version(task_dir) is None


# ---------------------------------------------------------------------------
# read_agent
# ---------------------------------------------------------------------------


def test_read_agent_uses_readme_role_field(tmp_path: pathlib.Path) -> None:
    """read_agent falls back to README.md ## Role when status.md is absent."""
    task_dir = tmp_path / "CODER-20260101-001-task"
    task_dir.mkdir()
    (task_dir / "README.md").write_text("# Task\n\n## Role\nCODER\n", encoding="utf-8")
    assert ma.read_agent(task_dir) == "coder"


def test_read_agent_falls_back_to_task_name_when_no_files(tmp_path: pathlib.Path) -> None:
    """read_agent falls back to parsing the task folder name when no files exist."""
    task_dir = tmp_path / "PM-20260101-001-task"
    task_dir.mkdir()
    # No README.md or status.md
    result = ma.read_agent(task_dir)
    # The function always returns a non-empty string in this case
    assert isinstance(result, str)
    assert len(result) > 0


@pytest.mark.parametrize(
    "task_name, role",
    [
        ("PM-20260101-001-task", "pm"),
        ("TESTER-20260101-002-verify", "tester"),
        ("CLAUDE-WRITER-20260101-003-docs", "writer"),
    ],
)
def test_read_agent_reads_the_role_from_the_task_name_in_either_id_form(
    tmp_path: pathlib.Path, task_name: str, role: str
) -> None:
    """The task-name fallback reads ROLE-DATE-SEQ-slug and the legacy CLAUDE-ROLE-DATE-SEQ-slug."""
    task_dir = tmp_path / task_name
    task_dir.mkdir()
    assert ma.read_agent(task_dir) == role


def test_read_agent_returns_unknown_for_unrecognisable_name(tmp_path: pathlib.Path) -> None:
    """read_agent returns 'unknown' when no recognisable source is available."""
    task_dir = tmp_path / "unknown"
    task_dir.mkdir()
    assert ma.read_agent(task_dir) == "unknown"


@pytest.mark.parametrize(
    ("status_agent", "readme_role", "expected"),
    [
        ("- agent: tester", "", "tester"),
        ("  - agent: Coder (claude-sonnet-4-6)", "", "coder"),
        ("", "- agent: WRITER", "writer"),
    ],
)
def test_read_agent_drops_list_and_key_markup_from_the_recorded_agent(
    tmp_path: pathlib.Path, status_agent: str, readme_role: str, expected: str
) -> None:
    """A recorded agent field carrying a list marker and an agent: label reads as the bare role name."""
    task_dir = tmp_path / "TASK-20260101-001-task"
    task_dir.mkdir()
    if status_agent:
        (task_dir / "status.md").write_text(f"# Status\n\n## Agent\n{status_agent}\n", encoding="utf-8")
    if readme_role:
        (task_dir / "README.md").write_text(f"# Task\n\n## Role\n{readme_role}\n", encoding="utf-8")
    assert ma.read_agent(task_dir) == expected


# ---------------------------------------------------------------------------
# scan_tasks
# ---------------------------------------------------------------------------


def test_scan_tasks_returns_empty_when_dir_absent(tmp_path: pathlib.Path) -> None:
    """scan_tasks returns an empty list when the tasks directory does not exist."""
    result = ma.scan_tasks(tmp_path / "nonexistent_tasks")
    assert result == []


def test_scan_tasks_skips_task_without_tokens_json(tmp_path: pathlib.Path) -> None:
    """scan_tasks skips directories that lack artifacts/tokens.json."""
    tasks_dir = tmp_path / "tasks"
    (tasks_dir / "CODER-001-task").mkdir(parents=True)
    result = ma.scan_tasks(tasks_dir)
    assert result == []


def test_scan_tasks_returns_record_for_task_with_tokens_json(
    tmp_path: pathlib.Path,
) -> None:
    """scan_tasks returns one record per task that has a tokens.json."""
    _make_tokens_json(tmp_path, "CODER-20260101-001-task", rc_version="v0.24.7")
    records = ma.scan_tasks(tmp_path / "tasks")
    assert len(records) == 1
    assert records[0]["task_id"] == "CODER-20260101-001-task"
    assert records[0]["rc_version"] == "v0.24.7"


def test_scan_tasks_skips_queues_subdirectory(tmp_path: pathlib.Path) -> None:
    """scan_tasks ignores the queues/ subdirectory inside tasks/."""
    tasks_dir = tmp_path / "tasks"
    queues = tasks_dir / "queues"
    queues.mkdir(parents=True)
    # Even if there's something inside queues that looks like a task, skip it.
    _make_tokens_json(tmp_path, "CODER-20260101-001-legit", rc_version="v0.24.7")
    records = ma.scan_tasks(tasks_dir)
    task_ids = [r["task_id"] for r in records]
    assert "queues" not in task_ids


def test_scan_tasks_returns_multiple_records(tmp_path: pathlib.Path) -> None:
    """scan_tasks returns one record per task with tokens.json."""
    _make_tokens_json(tmp_path, "CODER-001", rc_version="v0.24.7")
    _make_tokens_json(tmp_path, "PM-002", rc_version="v0.24.7")
    records = ma.scan_tasks(tmp_path / "tasks")
    assert len(records) == 2


# ---------------------------------------------------------------------------
# aggregate_rc
# ---------------------------------------------------------------------------


def test_aggregate_rc_writes_json_file(tmp_path: pathlib.Path) -> None:
    """aggregate_rc creates metrics/rc/<version>.json under the project directory."""
    proj = _make_project_dir(tmp_path, "myproject")
    _make_tokens_json(
        proj.parent.parent,  # kanban root = tmp_path
        "CODER-001",
        rc_version="v0.24.7",
        input_tokens=1000,
        output_tokens=500,
    )
    # Symlink tasks/ into the project directory for scan
    (proj / "tasks").symlink_to(tmp_path / "tasks")

    out_path = ma.aggregate_rc("myproject", "v0.24.7", kanban_root=tmp_path)
    assert out_path.exists()
    assert out_path.suffix == ".json"


def test_aggregate_rc_payload_contains_expected_fields(tmp_path: pathlib.Path) -> None:
    """aggregate_rc writes a payload with rc, project, tokens, and tasks fields."""
    proj = _make_project_dir(tmp_path, "myproject")
    tasks_dir = proj / "tasks"
    _make_tokens_json(
        tmp_path,  # kanban root
        "CODER-001",
        rc_version="v0.24.7",
        input_tokens=200,
        output_tokens=100,
        role="coder",
    )
    # Wire up the tasks dir inside the project
    tasks_dir.mkdir(parents=True, exist_ok=True)
    for task_dir in (tmp_path / "tasks").iterdir():
        dest = tasks_dir / task_dir.name
        if not dest.exists():
            import shutil

            shutil.copytree(task_dir, dest)

    out_path = ma.aggregate_rc("myproject", "v0.24.7", kanban_root=tmp_path)
    payload = json.loads(out_path.read_text(encoding="utf-8"))
    assert payload["rc"] == "v0.24.7"
    assert payload["project"] == "myproject"
    assert "tokens" in payload
    assert "tasks" in payload
    assert payload["tasks"]["total"] == 1
    assert payload["tokens"]["total"]["input"] == 200
    assert payload["tokens"]["total"]["output"] == 100


def test_aggregate_rc_filters_to_matching_rc_version(tmp_path: pathlib.Path) -> None:
    """aggregate_rc only counts tasks attributed to the specified RC version."""
    proj = _make_project_dir(tmp_path, "proj")
    tasks_dir = proj / "tasks"
    tasks_dir.mkdir(parents=True, exist_ok=True)

    # Task for v0.24.7
    t1 = tasks_dir / "CODER-001"
    (t1 / "artifacts").mkdir(parents=True)
    (t1 / "artifacts" / "tokens.json").write_text(
        json.dumps(
            {
                "model": "claude-sonnet-4-6",
                "input_tokens": 100,
                "output_tokens": 50,
                "cache_read_input_tokens": 0,
                "cache_creation_input_tokens": 0,
                "invocations": 1,
                "timestamp": "2026-05-17T10:00:00",
            }
        ),
        encoding="utf-8",
    )
    (t1 / "README.md").write_text("## Release Version\nv0.24.7\n## Role\ncoder\n", encoding="utf-8")

    # Task for a different version
    t2 = tasks_dir / "CODER-002"
    (t2 / "artifacts").mkdir(parents=True)
    (t2 / "artifacts" / "tokens.json").write_text(
        json.dumps(
            {
                "model": "claude-sonnet-4-6",
                "input_tokens": 999,
                "output_tokens": 999,
                "cache_read_input_tokens": 0,
                "cache_creation_input_tokens": 0,
                "invocations": 1,
                "timestamp": "2026-05-17T11:00:00",
            }
        ),
        encoding="utf-8",
    )
    (t2 / "README.md").write_text("## Release Version\nv0.99.0\n## Role\ncoder\n", encoding="utf-8")

    out_path = ma.aggregate_rc("proj", "v0.24.7", kanban_root=tmp_path)
    payload = json.loads(out_path.read_text(encoding="utf-8"))
    assert payload["tasks"]["total"] == 1
    assert payload["tokens"]["total"]["input"] == 100


def test_aggregate_rc_is_idempotent(tmp_path: pathlib.Path) -> None:
    """aggregate_rc produces byte-identical output when called twice on the same input."""
    proj = _make_project_dir(tmp_path, "proj")
    tasks_dir = proj / "tasks"
    tasks_dir.mkdir(parents=True, exist_ok=True)

    t1 = tasks_dir / "CODER-001"
    (t1 / "artifacts").mkdir(parents=True)
    (t1 / "artifacts" / "tokens.json").write_text(
        json.dumps(
            {
                "model": "claude-sonnet-4-6",
                "input_tokens": 50,
                "output_tokens": 25,
                "cache_read_input_tokens": 0,
                "cache_creation_input_tokens": 0,
                "invocations": 1,
                "timestamp": "2026-05-17T10:00:00",
            }
        ),
        encoding="utf-8",
    )
    (t1 / "README.md").write_text("## Release Version\nv0.24.7\n## Role\ncoder\n", encoding="utf-8")

    path1 = ma.aggregate_rc("proj", "v0.24.7", kanban_root=tmp_path)
    content1 = path1.read_text(encoding="utf-8")
    path2 = ma.aggregate_rc("proj", "v0.24.7", kanban_root=tmp_path)
    content2 = path2.read_text(encoding="utf-8")
    assert content1 == content2


def _seed_one_rc_task(tmp_path: pathlib.Path) -> None:
    proj = _make_project_dir(tmp_path, "proj")
    task = proj / "tasks" / "CODER-001"
    (task / "artifacts").mkdir(parents=True)
    (task / "artifacts" / "tokens.json").write_text(
        json.dumps(
            {
                "model": "claude-sonnet-4-6",
                "input_tokens": 50,
                "output_tokens": 25,
                "cache_read_input_tokens": 0,
                "cache_creation_input_tokens": 0,
                "invocations": 1,
                "timestamp": "2026-05-17T10:00:00",
            }
        ),
        encoding="utf-8",
    )
    (task / "README.md").write_text("## Release Version\nv0.24.7\n## Role\ncoder\n", encoding="utf-8")


def test_aggregate_rc_output_is_sorted_two_space_json_with_one_trailing_newline(
    tmp_path: pathlib.Path,
) -> None:
    """The rollup's on-disk form is exactly json.dumps(indent=2, sort_keys=True) plus a newline."""
    _seed_one_rc_task(tmp_path)
    out_path = ma.aggregate_rc("proj", "v0.24.7", kanban_root=tmp_path)
    text = out_path.read_text(encoding="utf-8")
    assert text == json.dumps(json.loads(text), indent=2, sort_keys=True) + "\n"


def test_failed_rollup_write_keeps_the_previous_rollup_and_leaves_no_scratch_file(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A write that fails at the rename leaves the previous rollup byte-for-byte and no temp file."""
    from pgai_agent_kanban.lib import atomic_write as shared_writer

    _seed_one_rc_task(tmp_path)
    out_path = ma.aggregate_rc("proj", "v0.24.7", kanban_root=tmp_path)
    previous = out_path.read_bytes()

    def _refuse_rename(src: str, dst: str) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(shared_writer.os, "replace", _refuse_rename)
    with pytest.raises(OSError):
        ma.aggregate_rc("proj", "v0.24.7", kanban_root=tmp_path)

    assert out_path.read_bytes() == previous
    leftovers = [p.name for p in out_path.parent.iterdir() if p.name != out_path.name]
    assert leftovers == [], f"scratch file(s) left behind: {leftovers}"


# ---------------------------------------------------------------------------
# aggregate_rc — per-agent wall time (wall.by_agent)
# ---------------------------------------------------------------------------


def test_aggregate_rc_computes_per_agent_wall_seconds_and_task_count(
    tmp_path: pathlib.Path,
) -> None:
    """wall.by_agent sums elapsed_seconds and counts tasks, per agent.

    Two coder tasks (200s, 400s) and one tester task (90s) -- hand-computed:
      coder:  seconds=600, task_count=2
      tester: seconds=90,  task_count=1
    The two agents' figures must differ (no shared RC-level number).
    """
    proj = _make_project_dir(tmp_path, "proj")
    _make_tokens_json(tmp_path, "CODER-001", rc_version="v0.24.7", role="coder", elapsed_seconds=200)
    _make_tokens_json(tmp_path, "CODER-002", rc_version="v0.24.7", role="coder", elapsed_seconds=400)
    _make_tokens_json(tmp_path, "TESTER-001", rc_version="v0.24.7", role="tester", elapsed_seconds=90)
    (proj / "tasks").symlink_to(tmp_path / "tasks")

    out_path = ma.aggregate_rc("proj", "v0.24.7", kanban_root=tmp_path)
    payload = json.loads(out_path.read_text(encoding="utf-8"))

    wall_by_agent = payload["wall"]["by_agent"]
    assert wall_by_agent["coder"] == {"seconds": 600, "task_count": 2}
    assert wall_by_agent["tester"] == {"seconds": 90, "task_count": 1}
    assert wall_by_agent["coder"] != wall_by_agent["tester"]


def test_aggregate_rc_writes_the_bare_role_name_for_an_agent_recorded_with_markup(tmp_path: pathlib.Path) -> None:
    """A task whose recorded agent is '- agent: tester' counts under 'tester' in every per-agent block."""
    proj = _make_project_dir(tmp_path, "proj")
    _make_tokens_json(tmp_path, "TESTER-001", rc_version="v0.24.7", role="tester", elapsed_seconds=60)
    marked = _make_tokens_json(tmp_path, "TESTER-002", rc_version="v0.24.7", role="tester", elapsed_seconds=30)
    (marked / "status.md").write_text("# Status\n\n## Agent\n- agent: tester\n", encoding="utf-8")
    _write_query_counts(marked, {"where": 2})
    (proj / "tasks").symlink_to(tmp_path / "tasks")

    payload = json.loads(ma.aggregate_rc("proj", "v0.24.7", kanban_root=tmp_path).read_text(encoding="utf-8"))
    assert payload["tasks"]["by_agent"] == {"tester": 2}
    assert list(payload["tokens"]["by_agent"]) == ["tester"]
    assert payload["tokens"]["by_agent"]["tester"]["input"] == 200
    assert payload["wall"]["by_agent"] == {"tester": {"seconds": 90, "task_count": 2}}
    assert payload["codegraph_queries"]["by_agent"] == {"tester": 2}


def test_aggregate_rc_skips_tasks_with_missing_or_non_numeric_elapsed_seconds(
    tmp_path: pathlib.Path,
) -> None:
    """A task with no/non-numeric elapsed_seconds contributes to neither the
    sum nor the task_count -- no exception, no zero entry for that task."""
    proj = _make_project_dir(tmp_path, "proj")
    # Valid: contributes 300s.
    _make_tokens_json(tmp_path, "CODER-001", rc_version="v0.24.7", role="coder", elapsed_seconds=300)
    # Missing elapsed_seconds entirely.
    _make_tokens_json(tmp_path, "CODER-002", rc_version="v0.24.7", role="coder")
    # Non-numeric elapsed_seconds.
    _make_tokens_json(tmp_path, "CODER-003", rc_version="v0.24.7", role="coder", elapsed_seconds="not-a-number")
    # Agent with ONLY a missing/non-numeric value -- must not appear at all.
    _make_tokens_json(tmp_path, "PM-001", rc_version="v0.24.7", role="pm", elapsed_seconds=None)
    (proj / "tasks").symlink_to(tmp_path / "tasks")

    out_path = ma.aggregate_rc("proj", "v0.24.7", kanban_root=tmp_path)
    payload = json.loads(out_path.read_text(encoding="utf-8"))

    wall_by_agent = payload["wall"]["by_agent"]
    assert wall_by_agent["coder"] == {"seconds": 300, "task_count": 1}
    assert "pm" not in wall_by_agent  # zero usable tasks -> absent, not a zero entry
    # All four tasks still counted normally elsewhere -- wall aggregation is
    # the only thing skipping the malformed/absent records.
    assert payload["tasks"]["by_agent"]["coder"] == 3
    assert payload["tasks"]["by_agent"]["pm"] == 1


def test_aggregate_rc_wall_field_does_not_change_existing_fields(
    tmp_path: pathlib.Path,
) -> None:
    """Adding wall.by_agent leaves wall_time_minutes, tasks.by_agent, and
    tokens.by_agent exactly as they were computed before this field existed."""
    proj = _make_project_dir(tmp_path, "proj")
    _make_tokens_json(
        tmp_path,
        "CODER-001",
        rc_version="v0.24.7",
        role="coder",
        input_tokens=111,
        output_tokens=22,
        elapsed_seconds=500,
    )
    (proj / "tasks").symlink_to(tmp_path / "tasks")

    out_path = ma.aggregate_rc("proj", "v0.24.7", kanban_root=tmp_path)
    payload = json.loads(out_path.read_text(encoding="utf-8"))

    assert payload["wall_time_minutes"] is None  # no release-state.json -> unchanged behavior
    assert payload["tasks"]["by_agent"] == {"coder": 1}
    assert payload["tasks"]["total"] == 1
    assert payload["tokens"]["by_agent"]["coder"]["input"] == 111
    assert payload["tokens"]["by_agent"]["coder"]["output"] == 22


def test_aggregate_rc_overwrites_pre_existing_rollup_missing_wall_field(
    tmp_path: pathlib.Path,
) -> None:
    """A rollup file written before this change (no 'wall' key) is safely
    overwritten by a fresh aggregate_rc() call -- it is not read or merged,
    only replaced, since aggregate_rc always recomputes from source."""
    proj = _make_project_dir(tmp_path, "proj")
    out_dir = proj / "metrics" / "rc"
    out_dir.mkdir(parents=True)
    old_payload = {
        "rc": "v0.24.7",
        "project": "proj",
        "workflow_type": "release",
        "opened_at": None,
        "closed_at": None,
        "wall_time_minutes": None,
        "outcome": "unknown",
        "tasks": {"total": 0, "by_agent": {}},
        "tokens": {"total": ma._zero_token_entry(), "by_model": {}, "by_agent": {}},
        "bugs_filed_during_verification": [],
        "operator_interventions": [],
        "input_files": {},
    }
    old_path = out_dir / "v0.24.7.json"
    old_path.write_text(json.dumps(old_payload), encoding="utf-8")

    # This file, lacking 'wall' entirely, must still be loadable by any
    # reader before aggregate_rc runs again.
    reloaded = json.loads(old_path.read_text(encoding="utf-8"))
    assert "wall" not in reloaded

    _make_tokens_json(tmp_path, "CODER-001", rc_version="v0.24.7", role="coder", elapsed_seconds=42)
    (proj / "tasks").symlink_to(tmp_path / "tasks")

    out_path = ma.aggregate_rc("proj", "v0.24.7", kanban_root=tmp_path)
    payload = json.loads(out_path.read_text(encoding="utf-8"))
    assert payload["wall"]["by_agent"]["coder"] == {"seconds": 42, "task_count": 1}


# ---------------------------------------------------------------------------
# aggregate_rc — code-graph query counts (codegraph_queries)
# ---------------------------------------------------------------------------


def _write_query_counts(task_dir: pathlib.Path, counts: dict[str, int]) -> None:
    (task_dir / "artifacts" / "codegraph_queries.json").write_text(
        json.dumps({"by_subcommand": counts}), encoding="utf-8"
    )


def test_aggregate_rc_carries_the_codegraph_query_total_and_per_subcommand_counts(tmp_path: pathlib.Path) -> None:
    """The RC's tasks' counts are summed, by subcommand and by the agent tasks.by_agent counts each task under;
    another RC's task does not enter them."""
    proj = _make_project_dir(tmp_path, "proj")
    coder = _make_tokens_json(tmp_path, "CODER-001", rc_version="v0.24.7", role="coder")
    tester = _make_tokens_json(tmp_path, "TESTER-002", rc_version="v0.24.7", role="tester")
    other = _make_tokens_json(tmp_path, "CODER-003", rc_version="v0.99.0", role="coder")
    _write_query_counts(coder, {"where": 2, "callers": 1})
    _write_query_counts(tester, {"tests-for": 4, "where": 1})
    _write_query_counts(other, {"where": 50})
    (proj / "tasks").symlink_to(tmp_path / "tasks")

    payload = json.loads(ma.aggregate_rc("proj", "v0.24.7", kanban_root=tmp_path).read_text(encoding="utf-8"))
    assert payload["codegraph_queries"] == {
        "total": 8,
        "by_subcommand": {
            "search": 0,
            "where": 3,
            "callers": 1,
            "callees": 0,
            "file": 0,
            "tests-for": 4,
            "impact": 0,
            "map": 0,
            "pack": 0,
            "docs-for": 0,
            "status": 0,
            "extractors": 0,
            "refresh": 0,
            "rebuild": 0,
        },
        "by_agent": {"coder": 3, "tester": 5},
    }
    assert payload["tasks"]["total"] == 2


def test_aggregate_rc_without_codegraph_query_counts_is_byte_identical(tmp_path: pathlib.Path) -> None:
    """An RC whose tasks counted nothing has no codegraph_queries key, and its bytes match a tree with no records."""
    proj = _make_project_dir(tmp_path, "proj")
    zero = _make_tokens_json(tmp_path, "CODER-001", rc_version="v0.24.7", role="coder", elapsed_seconds=30)
    _make_tokens_json(tmp_path, "TESTER-002", rc_version="v0.24.7", role="tester")
    other = _make_tokens_json(tmp_path, "CODER-003", rc_version="v0.99.0", role="coder")
    _write_query_counts(zero, {"where": 0})
    _write_query_counts(other, {"where": 5})
    (proj / "tasks").symlink_to(tmp_path / "tasks")

    with_records = ma.aggregate_rc("proj", "v0.24.7", kanban_root=tmp_path).read_bytes()
    for record in (tmp_path / "tasks").glob("*/artifacts/codegraph_queries.json"):
        record.unlink()
    without_records = ma.aggregate_rc("proj", "v0.24.7", kanban_root=tmp_path).read_bytes()

    assert with_records == without_records
    assert "codegraph_queries" not in json.loads(with_records)


# ---------------------------------------------------------------------------
# Both tokens.json shapes
# ---------------------------------------------------------------------------

# Two tasks of v0.24.7 on 2026-05-17, each ending on a failed call: a coder
# task of two costed calls and a tester task of one flat (cost-free) call.
_SHAPE_TASKS = {
    "CODER-20260517-001-costed": (
        "coder",
        [per_model_call(cost_usd=0.4), per_model_call(cost_usd=0.1, output_tokens=5), FAILED_CALL],
    ),
    "TESTER-20260517-002-flat": ("tester", [flat_call(), FAILED_CALL]),
}


def _shape_project(tmp_path: pathlib.Path, shape: str) -> None:
    """projects/proj/ holding _SHAPE_TASKS, each tokens.json written in *shape* ("dispatch" or "old")."""
    proj = _make_project_dir(tmp_path, "proj")
    for name, (role, calls) in _SHAPE_TASKS.items():
        task_dir = proj / "tasks" / name
        record = write_dispatch_shape(task_dir / "artifacts" / "tokens.json", calls, agent=role, rc_version="v0.24.7")
        if shape == "old":
            write_record(task_dir / "artifacts" / "tokens.json", old_shape(record))
        (task_dir / "README.md").write_text(f"# Task\n\n## Release Version\nv0.24.7\n\n## Role\n{role}\n", "utf-8")


@pytest.mark.parametrize("shape", ["old", "dispatch"])
def test_rc_and_day_rollups_count_each_shapes_top_level_totals_once(tmp_path: pathlib.Path, shape: str) -> None:
    """A dispatch-shape file whose latest call failed is counted from its top-level
    totals, exactly as the same totals in the old shape: the expected figures are
    the two files' totals summed, never their dispatches entries added on top."""
    _shape_project(tmp_path, shape)

    rc = json.loads(ma.aggregate_rc("proj", "v0.24.7", kanban_root=tmp_path).read_text(encoding="utf-8"))
    day = ma.day_rollup("proj", "2026-05-17", kanban_root=tmp_path)

    coder = {"input": 20, "output": 25, "cache_read": 800, "cache_write": 6, "invocations": 3}
    tester = {"input": 1000, "output": 200, "cache_read": 50, "cache_write": 0, "invocations": 2}
    total = {key: coder[key] + tester[key] for key in coder}
    for payload in (rc, day):
        assert payload["tasks"] == {"total": 2, "by_agent": {"coder": 1, "tester": 1}}
        assert payload["tokens"] == {
            "total": total,
            "by_model": {"claude-sonnet-4-6": total},
            "by_agent": {"coder": coder, "tester": tester},
        }
    assert rc["wall"]["by_agent"] == {
        "coder": {"seconds": 90, "task_count": 1},
        "tester": {"seconds": 60, "task_count": 1},
    }


# ---------------------------------------------------------------------------
# CM bookends the wake scripted
# ---------------------------------------------------------------------------

# v0.24.7's CM bookends and the per-RC record the operation scripts write.
_OPEN_RC, _RELEASE = "CM-20260517-003-open-rc", "CM-20260517-009-release"
_RC_RECORD = {"rc": "v0.24.7", "opened_at": "2026-05-17T08:00:00Z", "closed_at": "2026-05-17T11:30:00Z"}


def _bookend_project(tmp_path: pathlib.Path, scripted: bool) -> None:
    """projects/proj/ holding v0.24.7's per-RC record and its two CM bookends, each agent-run (one
    captured call) or scripted: open-rc run by the wake, release run and then diagnosed."""
    proj = _make_project_dir(tmp_path, "proj")
    (proj / "release-state").mkdir()
    (proj / "release-state" / "v0.24.7.json").write_text(json.dumps(_RC_RECORD | {"outcome": "shipped"}), "utf-8")
    for name in (_OPEN_RC, _RELEASE):
        tokens_json = proj / "tasks" / name / "artifacts" / "tokens.json"
        if not scripted:
            write_dispatch_shape(tokens_json, [per_model_call()], agent="cm", rc_version="v0.24.7")
        elif name == _OPEN_RC:
            write_scripted_shape(tokens_json, rc_version="v0.24.7")
        else:
            write_scripted_then_diagnosed_shape(tokens_json, rc_version="v0.24.7")
        (proj / "tasks" / name / "README.md").write_text("# Task\n\n## Release Version\nv0.24.7\n\n## Role\nCM\n", "utf-8")


def test_scripted_cm_bookends_count_under_cm_and_time_the_rc_from_its_record(
    tmp_path: pathlib.Path, monkeypatch, capsys
) -> None:
    """With both CM bookends scripted, the RC duration is the agent-run RC's on the same per-RC
    record; both tasks count under cm, the scripted run as one invocation of model script with
    no tokens and no shortname warning, the diagnosed one as its diagnosis call's tokens and two
    invocations, and each task's run time reaches cm's wall; the day rollup (the metrics pane's
    Today block) counts the same tasks and tokens."""
    monkeypatch.setattr(ma, "_SHORTNAME_WARNED", set())
    rollups = {}
    for scripted in (False, True):
        _bookend_project(tmp_path / str(scripted), scripted)
        rollups[scripted] = json.loads(
            ma.aggregate_rc("proj", "v0.24.7", kanban_root=tmp_path / str(scripted)).read_text(encoding="utf-8")
        )
    agent_run, scripted = rollups[False], rollups[True]

    assert "WARNING" not in capsys.readouterr().err
    assert (scripted["opened_at"], scripted["closed_at"], scripted["wall_time_minutes"]) == (
        agent_run["opened_at"],
        agent_run["closed_at"],
        agent_run["wall_time_minutes"],
    ) == (_RC_RECORD["opened_at"], _RC_RECORD["closed_at"], 210.0)
    assert scripted["outcome"] == agent_run["outcome"] == "shipped"
    assert scripted["tasks"] == agent_run["tasks"] == {"total": 2, "by_agent": {"cm": 2}}
    diagnosis = {"input": 10, "output": 20, "cache_read": 400, "cache_write": 3}
    assert scripted["tokens"] == {
        "total": diagnosis | {"invocations": 3},
        "by_agent": {"cm": diagnosis | {"invocations": 3}},
        "by_model": {
            "claude-sonnet-4-6": diagnosis | {"invocations": 2},
            "script": dict.fromkeys(diagnosis, 0) | {"invocations": 1},
        },
    }
    assert scripted["wall"]["by_agent"] == {"cm": {"seconds": 30 + 60, "task_count": 2}}
    day = ma.day_rollup("proj", "2026-05-17", kanban_root=tmp_path / "True")
    assert (day["tasks"], day["tokens"]) == (scripted["tasks"], scripted["tokens"])
    assert "WARNING" not in capsys.readouterr().err


# ---------------------------------------------------------------------------
# aggregate_day
# ---------------------------------------------------------------------------


def test_aggregate_day_writes_json_file(tmp_path: pathlib.Path) -> None:
    """aggregate_day creates metrics/day/<day>.json under the project directory."""
    proj = _make_project_dir(tmp_path, "proj")
    tasks_dir = proj / "tasks"
    tasks_dir.mkdir(parents=True, exist_ok=True)

    t1 = tasks_dir / "CODER-001"
    (t1 / "artifacts").mkdir(parents=True)
    (t1 / "artifacts" / "tokens.json").write_text(
        json.dumps(
            {
                "model": "claude-sonnet-4-6",
                "input_tokens": 100,
                "output_tokens": 50,
                "cache_read_input_tokens": 0,
                "cache_creation_input_tokens": 0,
                "invocations": 1,
                "timestamp": "2026-05-17T12:00:00",
            }
        ),
        encoding="utf-8",
    )

    out_path = ma.aggregate_day("proj", "2026-05-17", kanban_root=tmp_path)
    assert out_path.exists()
    assert out_path.name == "2026-05-17.json"


def test_aggregate_day_payload_contains_expected_fields(tmp_path: pathlib.Path) -> None:
    """aggregate_day writes a payload with date, project, rcs_included, tokens."""
    proj = _make_project_dir(tmp_path, "proj")
    tasks_dir = proj / "tasks"
    tasks_dir.mkdir(parents=True, exist_ok=True)

    t1 = tasks_dir / "CODER-001"
    (t1 / "artifacts").mkdir(parents=True)
    (t1 / "artifacts" / "tokens.json").write_text(
        json.dumps(
            {
                "model": "claude-sonnet-4-6",
                "input_tokens": 300,
                "output_tokens": 150,
                "cache_read_input_tokens": 0,
                "cache_creation_input_tokens": 0,
                "invocations": 1,
                "timestamp": "2026-05-17T09:30:00",
            }
        ),
        encoding="utf-8",
    )
    (t1 / "README.md").write_text("## Release Version\nv0.24.7\n## Role\ncoder\n", encoding="utf-8")

    out_path = ma.aggregate_day("proj", "2026-05-17", kanban_root=tmp_path)
    payload = json.loads(out_path.read_text(encoding="utf-8"))
    assert payload["date"] == "2026-05-17"
    assert payload["project"] == "proj"
    assert "rcs_included" in payload
    assert "tokens" in payload
    assert payload["tokens"]["total"]["input"] == 300


def test_aggregate_day_only_includes_matching_day_tasks(tmp_path: pathlib.Path) -> None:
    """aggregate_day excludes tasks whose timestamp falls outside the requested day."""
    proj = _make_project_dir(tmp_path, "proj")
    tasks_dir = proj / "tasks"
    tasks_dir.mkdir(parents=True, exist_ok=True)

    # Task on the correct day
    t1 = tasks_dir / "CODER-001"
    (t1 / "artifacts").mkdir(parents=True)
    (t1 / "artifacts" / "tokens.json").write_text(
        json.dumps(
            {
                "model": "claude-sonnet-4-6",
                "input_tokens": 100,
                "output_tokens": 50,
                "cache_read_input_tokens": 0,
                "cache_creation_input_tokens": 0,
                "invocations": 1,
                "timestamp": "2026-05-17T10:00:00",
            }
        ),
        encoding="utf-8",
    )

    # Task on a different day — must be excluded
    t2 = tasks_dir / "CODER-002"
    (t2 / "artifacts").mkdir(parents=True)
    (t2 / "artifacts" / "tokens.json").write_text(
        json.dumps(
            {
                "model": "claude-sonnet-4-6",
                "input_tokens": 999,
                "output_tokens": 999,
                "cache_read_input_tokens": 0,
                "cache_creation_input_tokens": 0,
                "invocations": 1,
                "timestamp": "2026-05-18T10:00:00",
            }
        ),
        encoding="utf-8",
    )

    out_path = ma.aggregate_day("proj", "2026-05-17", kanban_root=tmp_path)
    payload = json.loads(out_path.read_text(encoding="utf-8"))
    assert payload["tokens"]["total"]["input"] == 100


def test_aggregate_day_empty_when_no_tasks_on_day(tmp_path: pathlib.Path) -> None:
    """aggregate_day produces zero token totals when no tasks match the day."""
    proj = _make_project_dir(tmp_path, "proj")
    tasks_dir = proj / "tasks"
    tasks_dir.mkdir(parents=True, exist_ok=True)

    out_path = ma.aggregate_day("proj", "2099-01-01", kanban_root=tmp_path)
    payload = json.loads(out_path.read_text(encoding="utf-8"))
    assert payload["tokens"]["total"]["input"] == 0
    assert payload["tokens"]["total"]["output"] == 0
    assert payload["rcs_included"] == []
    assert payload["rcs_shipped"] == []


def test_day_rollup_counts_the_days_tasks_and_writes_nothing(tmp_path: pathlib.Path) -> None:
    """day_rollup returns the payload aggregate_day writes, task count included, and creates no file."""
    proj = _make_project_dir(tmp_path, "proj")
    _make_tokens_json(proj, "CODER-001", input_tokens=100, timestamp="2026-05-17T10:00:00Z", role="coder")
    _make_tokens_json(proj, "TESTER-002", input_tokens=40, timestamp="2026-05-17T23:59:00Z", role="tester")
    _make_tokens_json(proj, "CODER-003", input_tokens=999, timestamp="2026-05-18T00:01:00Z", role="coder")
    before = sorted(p for p in tmp_path.rglob("*"))

    payload = ma.day_rollup("proj", "2026-05-17", kanban_root=tmp_path)

    assert sorted(p for p in tmp_path.rglob("*")) == before
    assert payload["tasks"] == {"total": 2, "by_agent": {"coder": 1, "tester": 1}}
    assert payload["tokens"]["total"]["input"] == 140
    assert payload["rcs_included"] == ["v0.24.7"]
    written = ma.aggregate_day("proj", "2026-05-17", kanban_root=tmp_path)
    assert json.loads(written.read_text(encoding="utf-8")) == payload


def test_day_rollup_sums_the_days_task_wall_time_from_elapsed_seconds(tmp_path: pathlib.Path) -> None:
    """wall sums the day's tasks' elapsed_seconds and counts the tasks that carried one; a day whose
    tasks carry none reads a zero count."""
    proj = _make_project_dir(tmp_path, "proj")
    _make_tokens_json(proj, "CODER-001", timestamp="2026-05-17T10:00:00Z", elapsed_seconds=600)
    _make_tokens_json(proj, "CODER-002", timestamp="2026-05-17T11:00:00Z", elapsed_seconds=90.5)
    _make_tokens_json(proj, "CODER-003", timestamp="2026-05-17T12:00:00Z")
    _make_tokens_json(proj, "CODER-004", timestamp="2026-05-17T13:00:00Z", elapsed_seconds="soon")
    _make_tokens_json(proj, "CODER-005", timestamp="2026-05-18T10:00:00Z", elapsed_seconds=999)

    assert ma.day_rollup("proj", "2026-05-17", kanban_root=tmp_path)["wall"] == {"seconds": 690.5, "task_count": 2}
    assert ma.day_rollup("proj", "2026-05-19", kanban_root=tmp_path)["wall"] == {"seconds": 0, "task_count": 0}


def test_day_rollup_lists_only_the_rcs_that_shipped_that_day(tmp_path: pathlib.Path) -> None:
    """rcs_shipped names an RC whose release-state record reads shipped with a closed_at on the UTC
    day; an RC still open, cancelled, or shipped another day is only in rcs_included."""
    proj = _make_project_dir(tmp_path, "proj")
    _make_tokens_json(proj, "CODER-001", timestamp="2026-05-17T10:00:00Z", rc_version="v0.24.7")
    state_dir = proj / "release-state"
    state_dir.mkdir(parents=True)
    records = {
        "v0.24.6": {"outcome": "shipped", "closed_at": "2026-05-17T23:30:00+00:00"},
        "v0.24.5": {"outcome": "shipped", "closed_at": "2026-05-16T23:30:00Z"},
        "v0.24.4": {"outcome": "cancelled", "closed_at": "2026-05-17T09:00:00Z"},
    }
    for version, record in records.items():
        (state_dir / f"{version}.json").write_text(json.dumps({"rc": version, **record}), encoding="utf-8")
    (state_dir / "v0.24.3.json").write_text("not json", encoding="utf-8")

    payload = ma.day_rollup("proj", "2026-05-17", kanban_root=tmp_path)
    assert payload["rcs_included"] == ["v0.24.7"]
    assert payload["rcs_shipped"] == ["v0.24.6"]

    (state_dir / "v0.24.7.json").write_text(
        json.dumps({"rc": "v0.24.7", "outcome": "shipped", "closed_at": "2026-05-17T12:00:00Z"}), encoding="utf-8"
    )
    assert ma.day_rollup("proj", "2026-05-17", kanban_root=tmp_path)["rcs_shipped"] == ["v0.24.6", "v0.24.7"]


def test_day_print_cli_prints_the_rollup_as_one_line_and_writes_nothing(tmp_path: pathlib.Path) -> None:
    """--day DAY --print prints day_rollup's payload as one JSON line; no metrics/day/ file appears."""
    proj = _make_project_dir(tmp_path, "proj")
    _make_tokens_json(proj, "CODER-001", input_tokens=100, timestamp="2026-05-17T10:00:00Z")
    script = _LIB_PATH / "metrics_aggregator.py"
    cmd = [sys.executable, str(script), "--project", "proj", "--day", "2026-05-17", "--kanban-root", str(tmp_path)]

    env = build_scrubbed_env(home_dir=tmp_path / "home")
    result = subprocess.run([*cmd, "--print"], capture_output=True, text=True, env=env, timeout=60, check=False)

    assert result.returncode == 0, result.stderr
    assert result.stdout.count("\n") == 1
    assert json.loads(result.stdout) == ma.day_rollup("proj", "2026-05-17", kanban_root=tmp_path)
    assert not (proj / "metrics").exists()


@pytest.mark.parametrize("other", [["--rc", "v0.24.7"], ["--all"]])
def test_day_print_cli_refuses_to_combine_with_rc_or_all(tmp_path: pathlib.Path, other: list[str]) -> None:
    """--print prints one day rollup; combined with --rc or --all it is a usage error and writes nothing."""
    proj = _make_project_dir(tmp_path, "proj")
    _make_tokens_json(proj, "CODER-001", timestamp="2026-05-17T10:00:00Z")
    script = _LIB_PATH / "metrics_aggregator.py"
    cmd = [sys.executable, str(script), "--project", "proj", "--day", "2026-05-17", "--print", *other]

    env = build_scrubbed_env(home_dir=tmp_path / "home")
    result = subprocess.run(
        [*cmd, "--kanban-root", str(tmp_path)], capture_output=True, text=True, env=env, timeout=60, check=False
    )

    assert result.returncode == 2, result.stderr
    assert "--print goes with --day alone" in result.stderr
    assert not (proj / "metrics").exists()


# ---------------------------------------------------------------------------
# day parity with pm-agent/aggregate_tokens.py
# ---------------------------------------------------------------------------

_AGGREGATE_TOKENS_PATH = _REPO_ROOT / "team" / "pm-agent" / "aggregate_tokens.py"


def _load_aggregate_tokens() -> Any:
    """Load team/pm-agent/aggregate_tokens.py by path (pm-agent/ is not a package)."""
    spec = importlib.util.spec_from_file_location("aggregate_tokens_day_parity", _AGGREGATE_TOKENS_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize(
    "timestamp, utc_day, other_day",
    [
        ("2026-05-17T23:30:00Z", "2026-05-17", "2026-05-18"),
        ("2026-05-18T01:30:00+02:00", "2026-05-17", "2026-05-18"),  # wall-clock date is the next day
        ("2026-05-17T20:30:00-05:00", "2026-05-18", "2026-05-17"),  # wall-clock date is the previous day
        (" 2026-05-17T10:00:00Z\n", "2026-05-17", "2026-05-18"),
        ("2026-05-17T10:00:00", "2026-05-17", "2026-05-18"),  # no offset reads as UTC
    ],
)
def test_both_aggregators_bucket_a_record_on_the_same_utc_day(
    tmp_path: pathlib.Path, timestamp: str, utc_day: str, other_day: str
) -> None:
    """Fed the same task records, both reports list the same days and put the record on the same UTC day."""
    agg = _load_aggregate_tokens()
    proj = _make_project_dir(tmp_path, "proj")
    task_dir = proj / "tasks" / "CODER-001"
    (task_dir / "artifacts").mkdir(parents=True)
    (task_dir / "artifacts" / "tokens.json").write_text(
        json.dumps({"model": "claude-sonnet-4-6", "input_tokens": 100, "invocations": 1, "timestamp": timestamp}),
        encoding="utf-8",
    )
    records = ma.scan_tasks(proj / "tasks")
    # aggregate_tokens' own record shape carries the timestamp only inside the tokens.json dict.
    token_only_records = [{"tokens": r["tokens"]} for r in records]

    assert ma.all_days(records) == agg.all_days(records) == agg.all_days(token_only_records) == [utc_day]
    for day, expected_agents in ((utc_day, ["coder"]), (other_day, [])):
        ma_payload = json.loads(ma.aggregate_day("proj", day, kanban_root=tmp_path).read_text(encoding="utf-8"))
        agg_path = agg.build_day_rollup("proj", day, records, {}, tmp_path / "usage" / "daily")
        agg_payload = json.loads(agg_path.read_text(encoding="utf-8"))
        assert sorted(ma_payload["tokens"]["by_agent"]) == sorted(agg_payload["by_agent"]) == expected_agents
