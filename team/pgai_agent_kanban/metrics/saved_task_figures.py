"""
saved_task_figures.py — the per-task figures a saved token roll-up holds, so a
rebuild keeps a purged task's cost instead of dropping it.

A roll-up holds a task's own figures when it records them task by task:

  * an RC roll-up (``usage/rc/<version>-tokens.json``): each entry of its
    ``tasks`` list is one task's figures, with, when it has any, the models
    of that task the price table had no rates for in its own
    ``unpriced_models`` list;
  * a day roll-up (``usage/daily/<day>.json``): each entry of its
    ``task_figures`` object, keyed by task ID, is one task's contribution to
    the day -- its figures under the agent-entry keys (``input``,
    ``output``, ``cache_creation_tokens``, ``cache_read_tokens``,
    ``cost_usd``, the four category costs, ``invocations``), plus
    ``agent``, ``rc_version``, ``captured``, ``by_model``, and, when they
    apply, ``unpriced_models`` and ``codegraph_queries``.

When a task such a roll-up counts has no ``tokens.json`` anywhere in the
project any more (its folder was purged), a rebuild carries those saved
figures into the new roll-up and recomputes every other task from its
``tokens.json``. A carried entry's unpriced models go into the new
roll-up's ``unpriced_models``, so its report goes on naming them. A day
roll-up with no ``task_figures`` (or no entry for the purged task) cannot
be split that way, so :mod:`pgai_agent_kanban.metrics.rollup_freshness`
keeps it as saved.

Public API:
    held_task_ids(data) -> frozenset[str]
    carried_day_figures(rollup, live_task_ids) -> dict[str, dict]
    carried_rc_entries(rollup, live_task_ids) -> tuple[list[dict], set[str]]
    merge_query_counts(blocks) -> dict | None
"""

from __future__ import annotations

import json
import pathlib
from collections.abc import Iterable
from typing import Any

__all__ = [
    "FIGURES_KEY",
    "carried_day_figures",
    "carried_rc_entries",
    "held_task_ids",
    "merge_query_counts",
]

#: The day roll-up key holding each task's own contribution, by task ID.
FIGURES_KEY = "task_figures"


def _load(rollup: pathlib.Path) -> dict[str, Any]:
    """The roll-up's JSON object; ``{}`` when it is missing, unreadable or not an object."""
    try:
        data = json.loads(pathlib.Path(rollup).read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def held_task_ids(data: Any) -> frozenset[str]:
    """The task IDs whose own figures the roll-up *data* holds (see the module docstring)."""
    if not isinstance(data, dict):
        return frozenset()
    figures = data.get(FIGURES_KEY)
    if isinstance(figures, dict):
        return frozenset(str(task_id) for task_id, entry in figures.items() if isinstance(entry, dict))
    tasks = data.get("tasks")
    if isinstance(tasks, list):
        return frozenset(str(t["task_id"]) for t in tasks if isinstance(t, dict) and "task_id" in t)
    return frozenset()


def carried_day_figures(rollup: pathlib.Path, live_task_ids: Iterable[str]) -> dict[str, dict[str, Any]]:
    """The saved day-roll-up contributions of the tasks not among *live_task_ids*, by task ID.

    Args:
        rollup:        The day roll-up a rebuild is about to replace.
        live_task_ids: Every task with a ``tokens.json`` in the project now,
                       whatever day it falls on.
    """
    figures = _load(rollup).get(FIGURES_KEY)
    if not isinstance(figures, dict):
        return {}
    live = set(live_task_ids)
    return {
        str(task_id): entry
        for task_id, entry in sorted(figures.items())
        if isinstance(entry, dict) and str(task_id) not in live
    }


def carried_rc_entries(rollup: pathlib.Path, live_task_ids: Iterable[str]) -> tuple[list[dict[str, Any]], set[str]]:
    """The saved RC-roll-up ``tasks`` entries of the tasks not among *live_task_ids*.

    Returns:
        The entries, in their saved order and as saved, and their unpriced
        models: each entry's own ``unpriced_models`` list, or, for an entry
        saved without one, its ``model`` when the saved roll-up's
        ``unpriced_models`` names it.
    """
    data = _load(rollup)
    tasks = data.get("tasks")
    if not isinstance(tasks, list):
        return [], set()
    live = set(live_task_ids)
    entries = [t for t in tasks if isinstance(t, dict) and "task_id" in t and str(t["task_id"]) not in live]
    saved_unpriced = data.get("unpriced_models")
    rollup_unpriced = {str(m) for m in saved_unpriced} if isinstance(saved_unpriced, list) else set()
    unpriced: set[str] = set()
    for entry in entries:
        own = entry.get("unpriced_models")
        if isinstance(own, list):
            unpriced.update(str(m) for m in own)
        elif str(entry.get("model", "unknown")) in rollup_unpriced:
            unpriced.add(str(entry.get("model", "unknown")))
    return entries, unpriced


def merge_query_counts(blocks: Iterable[dict[str, Any] | None]) -> dict[str, Any] | None:
    """Sum ``codegraph_queries`` blocks; None when they hold no run.

    Each block has the shape
    :func:`pgai_agent_kanban.metrics.codegraph_queries.rollup_query_counts`
    returns; the sum has the same shape, ``by_agent`` sorted by agent.
    """
    by_subcommand: dict[str, int] = {}
    by_agent: dict[str, int] = {}
    total = 0
    for block in blocks:
        if not isinstance(block, dict):
            continue
        total += int(block.get("total", 0) or 0)
        for name, value in (block.get("by_subcommand") or {}).items():
            by_subcommand[name] = by_subcommand.get(name, 0) + int(value or 0)
        for agent, value in (block.get("by_agent") or {}).items():
            by_agent[agent] = by_agent.get(agent, 0) + int(value or 0)
    if total == 0:
        return None
    return {"total": total, "by_subcommand": by_subcommand, "by_agent": dict(sorted(by_agent.items()))}
