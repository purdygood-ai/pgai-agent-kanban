"""Tests of team/pgai_agent_kanban/metrics/saved_task_figures.py."""

from __future__ import annotations

import json
import pathlib

import pytest

from pgai_agent_kanban.metrics.saved_task_figures import carried_day_figures, carried_rc_entries

pytestmark = pytest.mark.rule("TOK-11")

LIVE, PURGED, PURGED_EARLIER = "CODER-20260517-001-a", "TESTER-20260517-002-b", "PM-20260517-003-c"


def save(path: pathlib.Path, rollup: dict) -> pathlib.Path:
    """Write *rollup* to *path*; return the path."""
    path.write_text(json.dumps(rollup), encoding="utf-8")
    return path


def test_a_day_rollup_carries_the_saved_figures_of_its_purged_tasks_only(tmp_path: pathlib.Path):
    purged = {"agent": "tester", "input": 7, "cost_usd": 1.5, "unpriced_models": ["model-x"]}
    figures = {LIVE: {"agent": "coder", "input": 5, "cost_usd": 0.5}, PURGED: purged}
    path = save(tmp_path / "2026-05-17.json", {"task_ids": [LIVE, PURGED], "task_figures": figures})
    assert carried_day_figures(path, [LIVE]) == {PURGED: purged}


def test_a_release_rollup_carries_its_purged_tasks_and_the_models_they_had_no_price_for(tmp_path: pathlib.Path):
    live = {"task_id": LIVE, "model": "model-live", "cost_usd": 0.0, "unpriced_models": ["model-live"]}
    purged = {"task_id": PURGED, "model": "model-a", "cost_usd": 1.5, "unpriced_models": ["model-x"]}
    # Saved before an entry named its own models: only the roll-up's list does.
    earlier = {"task_id": PURGED_EARLIER, "model": "model-y", "cost_usd": 0.0}
    rollup = {"tasks": [live, purged, earlier], "unpriced_models": ["model-live", "model-x", "model-y"]}
    path = save(tmp_path / "v1.2.3-tokens.json", rollup)
    assert carried_rc_entries(path, [LIVE]) == ([purged, earlier], {"model-x", "model-y"})
