"""
codegraph_queries.py — per-task counts of the code-graph verb's subcommands, and their per-RC total.

The record
----------
A task folder's ``artifacts/codegraph_queries.json`` holds one count per
subcommand of the code-graph verb run in that task::

    {
      "by_subcommand": {
        "callers": 1,
        "where": 2
      }
    }

A subcommand never run in the task is absent (a count of 0). The subcommands
are :data:`SUBCOMMANDS`. A record may also hold counts under names this
version does not know, written by another version of the verb in the same
task: recording keeps them, and the readers below leave them out. The record sits beside ``tokens.json``, never inside
it: the token capture rewrites ``tokens.json`` whole after every session, so a
count kept there would not survive the merge, and a ``tokens.json`` the verb
created would make a task whose capture never ran read as captured.

Writing
-------
:func:`record_query` is called by the agent-facing verb
(``python3 -m pgai_agent_kanban.codegraph``, which ``scripts/code-graph.sh``
runs) once per run, after the run has printed its answer. It writes only
inside a task: ``PGAI_TASK_ID`` and ``PGAI_TASKS_DIR`` (both exported by the
wake for an agent session) must be set and name a task folder that already
exists. Anywhere else it writes nothing. The wake's dispatch build and
``cm/open-rc.sh``'s prebuild run the builder through
:mod:`pgai_agent_kanban.codegraph.dispatch`, never the verb, so they never
count.

One increment reads the record, adds 1 and writes it back through
:func:`pgai_agent_kanban.lib.atomic_write.atomic_write` while holding the
advisory lock ``artifacts/.codegraph_queries.lock``
(:func:`pgai_agent_kanban.ops.locks.acquire_lock`, recording holder
``code-graph``, the pid, op ``count-query`` and the task). A run that finds
the lock held waits up to :data:`LOCK_WAIT_SECONDS` for it, so two runs in one
task never lose a count, and a reader sees the old record or the new one,
never part of one.

Never a gate: a folder that cannot be written, a lock not freed in time and
a record that is not a readable counts object each leave the record as it
was, print nothing and return False, so the verb's output and exit code are
the same as outside a task.

Reading
-------
:func:`load_query_counts` reads one task's counts; :func:`rollup_query_counts`
totals a set of task folders into the ``codegraph_queries`` block the per-RC
metrics rollup carries (``team/scripts/lib/metrics_aggregator.py``)::

    {"total": 3, "by_subcommand": {"callees": 0, "callers": 1, ..., "where": 2},
     "by_agent": {"coder": 2, "tester": 1}}

``by_subcommand`` always names all fourteen subcommands. ``by_agent`` holds
each agent whose tasks counted a run, with that agent's share of the total;
a task's agent is :func:`pgai_agent_kanban.metrics.task_tokens.read_agent`'s,
the same one the rollup's ``tasks.by_agent`` counts it under. No task with a
count gives None, and the rollup then carries no ``codegraph_queries`` key at
all.

Public API
----------
``RECORD``, ``SUBCOMMANDS``, ``LOCK_WAIT_SECONDS``
``task_dir_from_env(env=None) -> pathlib.Path | None``
``record_query(subcommand, env=None) -> bool``
``load_query_counts(task_dir) -> dict[str, int] | None``
``rollup_query_counts(task_dirs) -> dict | None``
"""

from __future__ import annotations

import json
import os
import pathlib
import sys
import time
from collections.abc import Iterable, Mapping
from typing import Any

from pgai_agent_kanban.lib.atomic_write import atomic_write
from pgai_agent_kanban.metrics.task_tokens import read_agent

__all__ = [
    "LOCK_WAIT_SECONDS",
    "RECORD",
    "SUBCOMMANDS",
    "load_query_counts",
    "record_query",
    "rollup_query_counts",
    "task_dir_from_env",
]

#: The record's path inside a task folder.
RECORD = "artifacts/codegraph_queries.json"

#: The verb's subcommands, the keys a record and the rollup count.
SUBCOMMANDS = (
    "search",
    "where",
    "callers",
    "callees",
    "file",
    "tests-for",
    "impact",
    "map",
    "pack",
    "docs-for",
    "status",
    "extractors",
    "refresh",
    "rebuild",
)

#: The longest one increment waits for another run's lock before giving up on its count.
LOCK_WAIT_SECONDS = 5.0

_LOCK_NAME = ".codegraph_queries.lock"
_LOCK_POLL_SECONDS = 0.02
_SCRATCH_PREFIX = ".codegraph_queries.tmp-"
_RECORD_MODE = 0o644
_COUNTS_KEY = "by_subcommand"


def task_dir_from_env(env: Mapping[str, str] | None = None) -> pathlib.Path | None:
    """The task folder ``$PGAI_TASKS_DIR/$PGAI_TASK_ID`` when both are set and the folder exists, else None.

    A task ID that is not one path component (empty, ``.``, ``..``, or holding
    a path separator) reads as no task.
    """
    env = os.environ if env is None else env
    task_id = (env.get("PGAI_TASK_ID") or "").strip()
    tasks_dir = (env.get("PGAI_TASKS_DIR") or "").strip()
    if not task_id or not tasks_dir or task_id in {".", ".."} or "/" in task_id or "\0" in task_id:
        return None
    task_dir = pathlib.Path(tasks_dir) / task_id
    return task_dir if task_dir.is_dir() else None


def _read_counts(path: pathlib.Path) -> dict[str, int]:
    """The counts in the record at *path*; ``{}`` when it does not exist.

    Every name with a whole, non-negative count is kept, including names not
    in :data:`SUBCOMMANDS` (another version of the verb may count those), so
    a read-modify-write never erases another writer's counts. A count that is
    not a whole, non-negative number is dropped.

    Raises:
        OSError: the record exists but cannot be read.
        ValueError: the record is not JSON, or not an object whose ``by_subcommand`` is an object.
    """
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    data = json.loads(text)
    counts = data.get(_COUNTS_KEY) if isinstance(data, dict) else None
    if not isinstance(counts, dict):
        raise ValueError(f"{path} is not an object with a {_COUNTS_KEY!r} object")
    return {
        name: value
        for name, value in counts.items()
        if isinstance(value, int) and not isinstance(value, bool) and value >= 0
    }


def _render(counts: Mapping[str, int]) -> str:
    return json.dumps({_COUNTS_KEY: dict(counts)}, indent=2, sort_keys=True) + "\n"


def _acquire(lock_path: pathlib.Path, task_id: str) -> Any:
    """The record's lock, waiting up to :data:`LOCK_WAIT_SECONDS`; None when it stays held."""
    from pgai_agent_kanban.ops.locks import LockContended, acquire_lock

    deadline = time.monotonic() + LOCK_WAIT_SECONDS
    while True:
        try:
            return acquire_lock(lock_path, holder="code-graph", pid=os.getpid(), op="count-query", task=task_id)
        except LockContended:
            if time.monotonic() >= deadline:
                return None
            time.sleep(_LOCK_POLL_SECONDS)


def record_query(subcommand: str, env: Mapping[str, str] | None = None) -> bool:
    """Add one run of *subcommand* to the task's record; True when the count was written.

    Writes nothing, and returns False, outside a task (:func:`task_dir_from_env`)
    or for a name not in :data:`SUBCOMMANDS`. Every other well-formed count in
    the record, under any name, is written back unchanged. Every failure is
    swallowed (see the module docstring): this never raises and never prints.
    """
    try:
        task_dir = task_dir_from_env(env)
        if task_dir is None or subcommand not in SUBCOMMANDS:
            return False
        record = task_dir / RECORD
        record.parent.mkdir(exist_ok=True)
        lock = _acquire(record.parent / _LOCK_NAME, task_dir.name)
        if lock is None:
            return False
        with lock:
            counts = _read_counts(record)
            counts[subcommand] = counts.get(subcommand, 0) + 1
            created = not record.exists()
            atomic_write(record, _render(counts), prefix=_SCRATCH_PREFIX, preserve_mode=True)
            if created:
                os.chmod(record, _RECORD_MODE)
        return True
    except Exception:  # noqa: BLE001 -- a count is never worth changing the verb's behaviour
        return False


def load_query_counts(task_dir: pathlib.Path) -> dict[str, int] | None:
    """The :data:`SUBCOMMANDS` counts in *task_dir*'s record, or None when it has none.

    Counts under names not in :data:`SUBCOMMANDS` are left out. A record that
    cannot be read or is malformed reads as None with one stderr warning
    naming the task, the way an unreadable ``tokens.json`` does.
    """
    path = pathlib.Path(task_dir) / RECORD
    if not path.exists():
        return None
    try:
        return {name: value for name, value in _read_counts(path).items() if name in SUBCOMMANDS}
    except (OSError, ValueError) as exc:
        name = pathlib.Path(task_dir).name
        print(f"WARNING: skipping malformed codegraph_queries.json for task {name}: {exc}", file=sys.stderr)
        return None


def rollup_query_counts(task_dirs: Iterable[pathlib.Path]) -> dict[str, Any] | None:
    """The ``codegraph_queries`` block for *task_dirs*: the total, every subcommand's count and each agent's.

    Only :data:`SUBCOMMANDS` are totalled; a count under any other name is not
    part of the total. ``by_agent`` names only the agents whose tasks counted a
    run, so its values sum to the total. None when no task folder among them
    has a count above zero.
    """
    totals = dict.fromkeys(SUBCOMMANDS, 0)
    by_agent: dict[str, int] = {}
    for task_dir in task_dirs:
        counts = load_query_counts(task_dir) or {}
        for name, value in counts.items():
            totals[name] += value
        task_total = sum(counts.values())
        if task_total:
            agent = read_agent(pathlib.Path(task_dir))
            by_agent[agent] = by_agent.get(agent, 0) + task_total
    total = sum(totals.values())
    if total == 0:
        return None
    return {"total": total, "by_subcommand": totals, "by_agent": dict(sorted(by_agent.items()))}
