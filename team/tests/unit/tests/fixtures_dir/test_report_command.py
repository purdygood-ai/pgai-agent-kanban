"""Tests of tests/fixtures/report_command.py."""

from __future__ import annotations

import json
import pathlib

import pytest

from tests.fixtures.report_command import add_task, run_report, snapshot

pytestmark = pytest.mark.rule("TEST-29")

TASK = pathlib.Path("projects/demo/tasks/CODER-20260517-001-a")


def test_the_added_task_has_its_release_its_model_and_its_tokens(tmp_path: pathlib.Path):
    root = tmp_path / "root"
    add_task(root, model="a-model")

    files = snapshot(root)

    assert set(files) == {TASK / "README.md", TASK / "artifacts" / "tokens.json"}
    assert b"\n## Release Version\nv1.2.3\n" in files[TASK / "README.md"]
    tokens = json.loads(files[TASK / "artifacts" / "tokens.json"])
    assert (tokens["model"], tokens["input_tokens"]) == ("a-model", 1_000_000)


def test_a_snapshot_differs_after_any_change_but_that_of_the_bytecode_cache(tmp_path: pathlib.Path):
    root = tmp_path / "root"
    root.mkdir()
    (root / "kept.txt").write_text("one", encoding="utf-8")
    before = snapshot(root)
    (root / "__pycache__").mkdir()
    (root / "__pycache__" / "kept.pyc").write_bytes(b"code")
    assert snapshot(root) == before == {pathlib.Path("kept.txt"): b"one"}
    (root / "kept.txt").write_text("two", encoding="utf-8")
    assert snapshot(root) != before


def test_the_script_runs_for_the_given_root_with_its_arguments_outside_both_trees(tmp_path: pathlib.Path):
    script = tmp_path / "a script.sh"
    script.write_text('printf "%s\\n" "$PGAI_AGENT_KANBAN_ROOT_PATH" "$PWD" "$@"; exit 3\n', encoding="utf-8")

    result = run_report(tmp_path, tmp_path / "root", script, "--days 'two words'")

    assert result.returncode == 3, result.stderr
    assert result.stdout.splitlines() == [str(tmp_path / "root"), str(tmp_path), "--days", "two words"]
