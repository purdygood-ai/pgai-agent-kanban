"""
test_codegraph_queries.py
=========================
Unit tests for pgai_agent_kanban.metrics.codegraph_queries — a task's counts
of code-graph verb runs, and their per-RC total:

  - The task folder is $PGAI_TASKS_DIR/$PGAI_TASK_ID only when both are set,
    the ID is one path component and the folder exists.
  - record_query adds one per call to artifacts/codegraph_queries.json and
    leaves no lock or scratch file behind; an unknown subcommand, a
    malformed record and a lock held past the wait each write nothing and
    return False without raising or printing. A lock another holder frees
    in time is waited for, and concurrent processes in one task never lose
    a count. A whole count under a name this version does not know is
    written back unchanged.
  - load_query_counts keeps only the fourteen subcommands' whole counts and
    reads a malformed record as None with one warning; rollup_query_counts
    totals task folders, names all fourteen subcommands, splits the total by
    each counting task's agent (status.md ## Agent, README.md ## Role, then
    the folder name -- never tokens.json, so a task's old-shape and
    dispatch-shape files give the same agent), leaves out names it does not
    know, and is None when nothing was counted.
  - After the post-session token merge (scripts/lib/token_capture.sh, with
    jq visible and hidden, including the captured:false record) the counts are
    intact, tokens.json reads exactly as it does for a task with no counts
    (captured unless no call captured usage), and a task with counts but no
    tokens.json is still not a token record.

Every task folder is under tmp_path; the merge runs the real
token_capture.sh in a bash subprocess.
"""

from __future__ import annotations

import json
import os
import pathlib
import subprocess
import sys
import threading

import pytest

from pgai_agent_kanban.metrics import codegraph_queries as cq
from pgai_agent_kanban.metrics import task_tokens
from pgai_agent_kanban.ops.locks import acquire_lock
from tests.fixtures.tokens_json_shapes import FAILED_CALL, old_shape, per_model_call, write_dispatch_shape, write_record

_TEAM_DIR = pathlib.Path(__file__).resolve().parents[2]
_TOKEN_CAPTURE = _TEAM_DIR / "scripts" / "lib" / "token_capture.sh"
_TASK = "CODER-20260101-001-sample-task"


def _task(tmp_path: pathlib.Path, name: str = _TASK) -> pathlib.Path:
    folder = tmp_path / "tasks" / name
    (folder / "artifacts").mkdir(parents=True)
    return folder


def _env(folder: pathlib.Path) -> dict[str, str]:
    return {"PGAI_TASK_ID": folder.name, "PGAI_TASKS_DIR": str(folder.parent)}


def _record(folder: pathlib.Path) -> pathlib.Path:
    return folder / cq.RECORD


# -- the task folder -----------------------------------------------------------------


@pytest.mark.parametrize(
    "env, found",
    [
        ({"PGAI_TASK_ID": _TASK, "PGAI_TASKS_DIR": "{tasks}"}, True),
        ({"PGAI_TASK_ID": f" {_TASK} ", "PGAI_TASKS_DIR": " {tasks} "}, True),
        ({"PGAI_TASKS_DIR": "{tasks}"}, False),
        ({"PGAI_TASK_ID": _TASK}, False),
        ({"PGAI_TASK_ID": "", "PGAI_TASKS_DIR": "{tasks}"}, False),
        ({"PGAI_TASK_ID": "CODER-20260101-002-no-folder", "PGAI_TASKS_DIR": "{tasks}"}, False),
        ({"PGAI_TASK_ID": "..", "PGAI_TASKS_DIR": "{tasks}/" + _TASK}, False),
        ({"PGAI_TASK_ID": f"../tasks/{_TASK}", "PGAI_TASKS_DIR": "{tasks}"}, False),
    ],
)
def test_the_task_folder_is_named_by_both_variables_and_must_exist(tmp_path, env, found):
    folder = _task(tmp_path)
    env = {key: value.format(tasks=folder.parent) for key, value in env.items()}
    assert cq.task_dir_from_env(env) == (folder if found else None)


def test_the_process_environment_is_read_when_no_mapping_is_given(tmp_path, monkeypatch):
    folder = _task(tmp_path)
    monkeypatch.setenv("PGAI_TASK_ID", folder.name)
    monkeypatch.setenv("PGAI_TASKS_DIR", str(folder.parent))
    assert cq.task_dir_from_env() == folder
    assert cq.record_query("where") is True
    assert cq.load_query_counts(folder) == {"where": 1}


# -- writing -------------------------------------------------------------------------


def test_each_call_adds_one_and_leaves_only_the_record(tmp_path):
    folder = _task(tmp_path)
    for name in ("where", "where", "callers", "tests-for", "impact"):
        assert cq.record_query(name, _env(folder)) is True
    assert _record(folder).read_text(encoding="utf-8") == (
        '{\n  "by_subcommand": {\n    "callers": 1,\n    "impact": 1,\n    "tests-for": 1,\n    "where": 2\n  }\n}\n'
    )
    assert sorted(path.name for path in (folder / "artifacts").iterdir()) == ["codegraph_queries.json"]
    assert _record(folder).stat().st_mode & 0o777 == 0o644


def test_an_unknown_subcommand_or_no_task_writes_nothing(tmp_path, capsys):
    folder = _task(tmp_path)
    assert cq.record_query("grep", _env(folder)) is False
    assert cq.record_query("where", {}) is False
    assert list((folder / "artifacts").iterdir()) == []
    assert capsys.readouterr() == ("", "")


@pytest.mark.parametrize("content", ["not json", "[1, 2]", '{"where": 3}', '{"by_subcommand": [1]}'])
def test_a_malformed_record_is_left_as_it_is(tmp_path, capsys, content):
    folder = _task(tmp_path)
    _record(folder).write_text(content, encoding="utf-8")
    assert cq.record_query("where", _env(folder)) is False
    assert _record(folder).read_text(encoding="utf-8") == content
    assert capsys.readouterr() == ("", "")


def test_a_count_under_a_name_this_version_does_not_know_is_kept(tmp_path):
    folder = _task(tmp_path)
    _record(folder).write_text('{"by_subcommand": {"future-cmd": 2, "later-cmd": -1}}', encoding="utf-8")
    assert cq.record_query("where", _env(folder)) is True
    assert json.loads(_record(folder).read_text(encoding="utf-8")) == {"by_subcommand": {"future-cmd": 2, "where": 1}}
    assert cq.record_query("where", _env(folder)) is True
    assert json.loads(_record(folder).read_text(encoding="utf-8")) == {"by_subcommand": {"future-cmd": 2, "where": 2}}
    assert cq.load_query_counts(folder) == {"where": 2}


def test_a_lock_held_past_the_wait_skips_the_count_and_one_freed_in_time_is_waited_for(tmp_path, monkeypatch):
    folder = _task(tmp_path)
    assert cq.record_query("where", _env(folder))
    lock_path = folder / "artifacts" / ".codegraph_queries.lock"
    monkeypatch.setattr(cq, "LOCK_WAIT_SECONDS", 0.2)

    held = acquire_lock(lock_path, holder="test", pid=os.getpid(), op="hold", task=_TASK)
    try:
        assert cq.record_query("where", _env(folder)) is False
        assert cq.load_query_counts(folder) == {"where": 1}

        monkeypatch.setattr(cq, "LOCK_WAIT_SECONDS", 30.0)
        results: list[bool] = []
        waiter = threading.Thread(target=lambda: results.append(cq.record_query("where", _env(folder))))
        waiter.start()
        waiter.join(timeout=0.3)
        assert waiter.is_alive(), "the increment should wait while the lock is held"
        assert cq.load_query_counts(folder) == {"where": 1}
    finally:
        held.release()
    waiter.join(timeout=30)
    assert results == [True]
    assert cq.load_query_counts(folder) == {"where": 2}


_INCREMENTER = """
import sys
from pgai_agent_kanban.metrics import codegraph_queries
env = {"PGAI_TASK_ID": sys.argv[1], "PGAI_TASKS_DIR": sys.argv[2]}
sys.exit(0 if all(codegraph_queries.record_query("where", env) for _ in range(int(sys.argv[3]))) else 1)
"""


def test_two_processes_counting_in_one_task_never_lose_a_count(tmp_path):
    folder = _task(tmp_path)
    env = {**os.environ, "PYTHONPATH": str(_TEAM_DIR)}
    argv = [sys.executable, "-c", _INCREMENTER, folder.name, str(folder.parent), "20"]
    runs = [subprocess.Popen(argv, env=env, cwd=tmp_path) for _ in range(2)]
    assert [run.wait(timeout=120) for run in runs] == [0, 0]
    assert cq.load_query_counts(folder) == {"where": 40}


# -- reading -------------------------------------------------------------------------


def test_only_the_subcommands_whole_counts_are_read(tmp_path):
    folder = _task(tmp_path)
    counts = {"where": 2, "grep": 5, "callers": -1, "file": 1.5, "status": True, "rebuild": 0, "refresh": 3}
    counts.update(impact=1, extractors=4)
    _record(folder).write_text(json.dumps({"by_subcommand": counts}), encoding="utf-8")
    assert cq.load_query_counts(folder) == {"where": 2, "rebuild": 0, "refresh": 3, "impact": 1, "extractors": 4}


def test_a_missing_record_reads_none_and_a_malformed_one_warns(tmp_path, capsys):
    folder = _task(tmp_path)
    assert cq.load_query_counts(folder) is None
    _record(folder).write_text("{", encoding="utf-8")
    assert cq.load_query_counts(folder) is None
    assert f"skipping malformed codegraph_queries.json for task {_TASK}" in capsys.readouterr().err


def test_the_rollup_totals_task_folders_and_names_every_subcommand(tmp_path):
    first, second, uncounted = (_task(tmp_path, f"CODER-20260101-00{n}-task") for n in (1, 2, 3))
    for name in ("where", "where", "callers"):
        cq.record_query(name, _env(first))
    for name in ("where", "refresh", "impact", "impact"):
        cq.record_query(name, _env(second))
    assert cq.rollup_query_counts([first, second, uncounted]) == {
        "total": 7,
        "by_subcommand": {
            "search": 0,
            "where": 3,
            "callers": 1,
            "callees": 0,
            "file": 0,
            "tests-for": 0,
            "impact": 2,
            "map": 0,
            "pack": 0,
            "docs-for": 0,
            "status": 0,
            "extractors": 0,
            "refresh": 1,
            "rebuild": 0,
        },
        "by_agent": {"coder": 7},
    }


def test_the_rollup_splits_the_total_by_each_counting_tasks_agent(tmp_path):
    """The agent is the one task_tokens.read_agent names; an agent whose tasks counted nothing is left out."""
    by_status = _task(tmp_path, "CODER-20260101-001-reassigned")
    (by_status / "status.md").write_text("# Status\n\n## Agent\nwriter (claude-sonnet-4-6)\n", encoding="utf-8")
    by_readme = _task(tmp_path, "CODER-20260101-002-readme-role")
    (by_readme / "README.md").write_text("# Task\n\n## Role\nTESTER\n", encoding="utf-8")
    by_name = _task(tmp_path, "PM-20260101-003-by-name")
    legacy = _task(tmp_path, "CLAUDE-PM-20260101-004-legacy")
    idle = _task(tmp_path, "CM-20260101-005-idle")
    for folder, runs in ((by_status, 2), (by_readme, 3), (by_name, 1), (legacy, 4)):
        for _ in range(runs):
            cq.record_query("where", _env(folder))
    _record(idle).write_text('{"by_subcommand": {"where": 0}}', encoding="utf-8")

    rollup = cq.rollup_query_counts([by_status, by_readme, by_name, legacy, idle])

    assert rollup["by_agent"] == {"pm": 5, "tester": 3, "writer": 2}
    assert list(rollup["by_agent"]) == sorted(rollup["by_agent"])
    assert sum(rollup["by_agent"].values()) == rollup["total"] == 10


@pytest.mark.parametrize("shape", ["old", "dispatch"])
def test_the_rollups_agent_is_the_same_for_either_tokens_json_shape(tmp_path, shape):
    """The agent comes from the task folder, never tokens.json: a task whose file
    names another agent, in either shape, is counted under its own role."""
    folder = _task(tmp_path, "CODER-20260101-001-shaped")
    tokens = folder / "artifacts" / "tokens.json"
    record = write_dispatch_shape(tokens, [per_model_call(), FAILED_CALL], agent="tester")
    if shape == "old":
        write_record(tokens, old_shape(record))
    for _ in range(3):
        cq.record_query("where", _env(folder))

    rollup = cq.rollup_query_counts([folder])

    assert ("dispatches" in json.loads(tokens.read_text(encoding="utf-8"))) is (shape == "dispatch")
    assert rollup["by_agent"] == {"coder": 3}
    assert rollup["total"] == 3


@pytest.mark.parametrize("subcommand", ["docs-for", "search"])
def test_a_run_is_recorded_and_rolled_up_under_its_own_subcommand(tmp_path, subcommand):
    folder = _task(tmp_path)
    assert cq.record_query(subcommand, _env(folder)) is True
    assert cq.record_query("where", _env(folder)) is True
    assert cq.load_query_counts(folder) == {subcommand: 1, "where": 1}
    rollup = cq.rollup_query_counts([folder])
    assert rollup["total"] == 2
    assert rollup["by_subcommand"] == {**dict.fromkeys(cq.SUBCOMMANDS, 0), subcommand: 1, "where": 1}
    assert len(cq.SUBCOMMANDS) == 14


def test_the_rollup_leaves_out_names_this_version_does_not_know(tmp_path):
    folder = _task(tmp_path)
    _record(folder).write_text('{"by_subcommand": {"future-cmd": 2}}', encoding="utf-8")
    for name in ("where", "callers"):
        cq.record_query(name, _env(folder))
    rollup = cq.rollup_query_counts([folder])
    assert rollup["total"] == 2
    assert rollup["by_subcommand"] == {**dict.fromkeys(cq.SUBCOMMANDS, 0), "where": 1, "callers": 1}

    only_unknown = _task(tmp_path, "CODER-20260101-002-only-unknown")
    _record(only_unknown).write_text('{"by_subcommand": {"future-cmd": 5}}', encoding="utf-8")
    assert cq.rollup_query_counts([only_unknown]) is None


def test_the_rollup_is_none_when_nothing_was_counted(tmp_path):
    zero = _task(tmp_path, "CODER-20260101-001-zero")
    _record(zero).write_text('{"by_subcommand": {"where": 0}}', encoding="utf-8")
    assert cq.rollup_query_counts([zero, _task(tmp_path, "CODER-20260101-002-none")]) is None
    assert cq.rollup_query_counts([]) is None


# -- the post-session token merge ----------------------------------------------------

_NEW_SCHEMA_USAGE = json.dumps(
    {
        "input_tokens": 10,
        "output_tokens": 5,
        "cache_creation_input_tokens": 0,
        "cache_read_input_tokens": 0,
        "canonical_model_id": "claude-sonnet-4-6",
        "total_cost_usd": 0.01,
        "model_usage": {
            "claude-sonnet-4-6": {
                "input_tokens": 10,
                "output_tokens": 5,
                "cache_creation_input_tokens": 0,
                "cache_read_input_tokens": 0,
                "cost_usd": 0.01,
            }
        },
    }
)
_LEGACY_USAGE = json.dumps({"input_tokens": 7, "output_tokens": 3, "total_cost_usd": None, "model_usage": None})
_FAILURE_USAGE = json.dumps({"captured": False, "reason": "agent exited without usage output"})


def _merge(folder: pathlib.Path, usage: str, *, python_path: bool) -> None:
    """Run token_capture_merge_into_task_artifacts on *folder*, with jq hidden when asked."""
    shim = 'command() { if [[ "$1" == "-v" && "$2" == "jq" ]]; then return 1; fi; builtin command "$@"; }\n'
    script = (
        f"source {str(_TOKEN_CAPTURE)!r}\n"
        + (shim if python_path else "")
        + f"token_capture_merge_into_task_artifacts {usage!r} {str(folder / 'artifacts')!r} "
        "claude-sonnet-4-6 claude coder 30 v2.1.0\n"
    )
    done = subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=60, check=False)
    assert done.returncode == 0, done.stderr
    assert "WARNING" not in done.stderr, done.stderr


def _tokens_without_timestamp(folder: pathlib.Path) -> dict:
    tokens = json.loads((folder / "artifacts" / "tokens.json").read_text(encoding="utf-8"))
    tokens.pop("timestamp", None)
    return tokens


def _python_path_param(python_path: bool) -> object:
    marks = [] if python_path else [pytest.mark.skipif(not _has_jq(), reason="jq is not installed")]
    return pytest.param(python_path, marks=marks, id="python3" if python_path else "jq")


def _has_jq() -> bool:
    return subprocess.run(["bash", "-c", "command -v jq"], capture_output=True, check=False).returncode == 0


@pytest.mark.parametrize("python_path", [_python_path_param(False), _python_path_param(True)])
@pytest.mark.parametrize(
    "usages",
    [
        [_NEW_SCHEMA_USAGE],
        [_NEW_SCHEMA_USAGE, _NEW_SCHEMA_USAGE],
        [_LEGACY_USAGE],
        [_NEW_SCHEMA_USAGE, _FAILURE_USAGE],
        [_FAILURE_USAGE],
    ],
    ids=["one-session", "two-sessions", "legacy-schema", "failed-capture", "failed-only"],
)
def test_counts_survive_the_token_merge_and_leave_the_token_figures_unchanged(tmp_path, python_path, usages):
    counted = _task(tmp_path, "CODER-20260101-001-counted")
    plain = _task(tmp_path, "CODER-20260101-002-plain")
    for name in ("where", "where", "callers"):
        cq.record_query(name, _env(counted))
    before = _record(counted).read_bytes()

    for usage in usages:
        _merge(counted, usage, python_path=python_path)
        _merge(plain, usage, python_path=python_path)

    assert _record(counted).read_bytes() == before
    assert _tokens_without_timestamp(counted) == _tokens_without_timestamp(plain)
    records = {record["task_id"]: record for record in task_tokens.scan_tasks(tmp_path / "tasks")}
    for field in ("captured", "new_schema"):
        assert records[counted.name][field] == records[plain.name][field], field
    # A failed latest call leaves the earlier calls' usage counted.
    assert records[counted.name]["captured"] is any(usage != _FAILURE_USAGE for usage in usages)


def test_a_task_with_counts_and_no_token_capture_is_not_a_token_record(tmp_path):
    folder = _task(tmp_path)
    cq.record_query("where", _env(folder))
    assert task_tokens.load_tokens_json(folder) is None
    assert task_tokens.scan_tasks(tmp_path / "tasks") == []
