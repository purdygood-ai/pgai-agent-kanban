#!/usr/bin/env python3
"""
status_priority_cap.py — Status-priority-aware row selection for dashboard column rendering.

The multi-project board column pane
(``pgai_agent_kanban.dashboard.column_render.multi``, driven by
``team/scripts/dashboard/column-render.sh``) narrows each project's items
to its ``max_rows`` through this helper, and picks through it again the
rows a block shows above its "... and N more" row when items are hidden.
One project's own role column
(``pgai_agent_kanban.dashboard.column_render.single``) picks its tasks to
do through it when the pane cannot show every task.

Public API
----------
``status_priority_cap(items, cap)``
    Select up to *cap* items from *items*, keeping rows that need attention
    before settled ones, so a naive head-of-sorted-list truncation never
    hides a running, blocked, needs-operator or open row behind newer
    closed ones.

Item schema
-----------
Each element of *items* is a dict with at minimum:

    ``status``       str — a display status (``display_status`` in
                     ``column_render.cells``): ``'running'``, ``'blocked'``,
                     ``'needs-operator'``, ``'open'``, ``'carried'``,
                     ``'done'``, ``'wont-do'``, ``'duplicate'``; any other
                     string counts as unsettled.
    ``id_sort_key``  numeric — sort key used to restore visual DESC order in
                     the returned list (higher value = rendered first).

Any additional keys are passed through unchanged.

Algorithm
---------
The cap is filled group by group, in this order:

1. every ``running`` row (always, even past the cap);
2. ``blocked`` rows;
3. ``needs-operator`` rows;
4. the other unsettled rows (``open``, ``carried`` and any unknown status);
5. settled rows (``done``, ``wont-do``, ``duplicate``).

Within each group the newest rows (highest ``id_sort_key``) are taken first.
The selected set is then re-sorted by ``id_sort_key`` DESC to restore the
visual order.

Under-cap path (``len(items) <= cap``):
    Returns ``items[:]`` — an unchanged copy of the input, in input order.

More running rows than cap:
    Returns every running row and nothing else; the returned list then
    exceeds *cap*. This is intentional: WORKING rows are never dropped.
"""

from __future__ import annotations

from typing import Any


def status_priority_cap(
    items: list[dict[str, Any]],
    cap: int,
) -> list[dict[str, Any]]:
    """Select up to *cap* items, attention rows before settled ones.

    Args:
        items: List of entry dicts, each containing at minimum ``'status'``
               (str) and ``'id_sort_key'`` (numeric).
        cap:   Maximum number of items to return.  The under-cap fast path
               returns exactly ``len(items)`` items (a copy); the over-cap
               path returns every running row, so more than *cap* items
               when running items alone exceed *cap* (see module docstring).

    Returns:
        A new list (never a mutation of *items*) of selected entries, sorted
        DESC by ``id_sort_key`` to preserve the visual column order.

    Examples:
        >>> items = [
        ...     {"status": "open",    "id_sort_key": 10},
        ...     {"status": "running", "id_sort_key": 5},
        ...     {"status": "open",    "id_sort_key": 3},
        ... ]
        >>> result = status_priority_cap(items, cap=2)
        >>> len(result) == 2
        True
        >>> [e["status"] for e in result]  # running kept, then the newest open row
        ['open', 'running']
    """
    if len(items) <= cap:
        return items[:]  # under-cap: an unchanged copy, nothing to evict

    groups: list[list[dict[str, Any]]] = [[] for _ in range(_GROUP_COUNT)]
    for entry in items:
        groups[_group_of(entry["status"])].append(entry)

    # Running rows are never evicted, even when they alone exceed cap.
    selected = list(groups[0])
    for group in groups[1:]:
        free = cap - len(selected)
        if free <= 0:
            break
        group.sort(key=lambda e: e["id_sort_key"], reverse=True)
        selected.extend(group[:free])

    # Re-sort by id_sort_key DESC to restore visual sort order within the selected set.
    selected.sort(key=lambda e: e["id_sort_key"], reverse=True)
    return selected


#: Groups in the order the cap fills them; an unlisted status is group 3.
_GROUP_RANK = {
    "running": 0,
    "blocked": 1,
    "needs-operator": 2,
    "done": 4,
    "wont-do": 4,
    "duplicate": 4,
}
_UNSETTLED_GROUP = 3
_GROUP_COUNT = 5


def _group_of(status: str) -> int:
    """Return the fill group (0 first) of one display status."""
    return _GROUP_RANK.get((status or "").strip().lower(), _UNSETTLED_GROUP)
