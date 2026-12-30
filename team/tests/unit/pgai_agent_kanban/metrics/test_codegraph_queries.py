"""Tests of pgai_agent_kanban/metrics/codegraph_queries.py: a task's own counts of its code-graph queries."""

from __future__ import annotations

import json
import pathlib

import pytest

from pgai_agent_kanban.metrics.codegraph_queries import RECORD, record_query


@pytest.mark.rule("CG-03")
def test_a_recorded_query_keeps_the_counts_another_version_of_the_verb_wrote(tmp_path: pathlib.Path) -> None:
    record = tmp_path / "CODER-20260115-001-a" / RECORD
    record.parent.mkdir(parents=True)
    # "lineage" stands for a subcommand only the other version has.
    record.write_text(json.dumps({"by_subcommand": {"lineage": 4, "callers": 1, "where": 2}}), encoding="utf-8")
    env = {"PGAI_TASKS_DIR": str(tmp_path), "PGAI_TASK_ID": "CODER-20260115-001-a"}

    for subcommand in ("where", "search"):
        assert record_query(subcommand, env)

    counts = json.loads(record.read_text(encoding="utf-8"))["by_subcommand"]
    assert counts == {"lineage": 4, "callers": 1, "where": 3, "search": 1}


@pytest.mark.rule("CG-03")
def test_a_record_in_the_shape_of_another_version_is_left_as_it_was(tmp_path: pathlib.Path) -> None:
    record = tmp_path / "CODER-20260115-001-a" / RECORD
    record.parent.mkdir(parents=True)
    record.write_text(json.dumps({"counts": {"callers": 1, "where": 2}}), encoding="utf-8")
    before = record.read_bytes()

    record_query("where", {"PGAI_TASKS_DIR": str(tmp_path), "PGAI_TASK_ID": "CODER-20260115-001-a"})

    assert record.read_bytes() == before
