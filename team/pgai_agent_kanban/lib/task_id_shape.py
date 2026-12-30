"""
task_id_shape.py — the canonical task-ID shape, for Python readers.

A task ID reads ``<AGENT>-YYYYMMDD-NNN-slug`` (an optional legacy
``CLAUDE-`` prefix in front). The sequence field ``NNN`` is the number
written as ``f"{n:03d}"``: exactly three zero-padded digits below 1000,
four to six digits with no leading zero from 1000 to 999999.

``kanban_task_id_pattern`` in ``team/scripts/lib/task_ids.sh`` prints the
same shape for bash; :data:`TASK_ID_PATTERN` here is that literal, so a bash
and a Python reader accept exactly the same IDs.

Public API
----------
    TASK_SEQUENCE_FIELD      the sequence-field regex (no group)
    TASK_SEQUENCE_MAX        the highest sequence the field holds
    TASK_ID_PATTERN          the anchored canonical shape, as bash prints it
    TASK_ID_RE               TASK_ID_PATTERN compiled
    task_id_order_key(id)    a key that orders IDs by date, then sequence number
"""

from __future__ import annotations

import re

#: The task-ID sequence field: three zero-padded digits below 1000, four to
#: six digits with no leading zero from 1000 to 999999. Non-capturing.
TASK_SEQUENCE_FIELD = r"(?:[0-9]{3}|[1-9][0-9]{3,5})"

#: The highest sequence :data:`TASK_SEQUENCE_FIELD` holds.
TASK_SEQUENCE_MAX = 999999

#: The canonical task-ID shape, byte-identical to what
#: ``kanban_task_id_pattern`` prints (a POSIX ERE Python reads the same way).
TASK_ID_PATTERN = r"^(CLAUDE-)?[A-Z]+-[0-9]{8}-([0-9]{3}|[1-9][0-9]{3,5})-[a-z0-9-]+$"

#: :data:`TASK_ID_PATTERN` compiled.
TASK_ID_RE = re.compile(TASK_ID_PATTERN)

# The date and sequence of a task ID, read liberally for ordering.
_ORDER_RE = re.compile(r"^(?:CLAUDE-)?[A-Za-z]+-([0-9]{8})-([0-9]+)(?:-|$)")


def task_id_order_key(task_id: str) -> tuple:
    """Return a key that orders task IDs by date, then by sequence number.

    E.g. ``TESTER-20261218-1000-x`` sorts after ``TESTER-20261218-999-x``, and a
    later date after an earlier one whatever the sequence. Ties fall back to
    the whole ID. An ID with no readable date and sequence sorts before
    every ID that has them, by name.

    Args:
        task_id: A task ID or task folder name.

    Returns:
        A tuple safe to compare with any other tuple this function returns.
    """
    m = _ORDER_RE.match(task_id)
    if m:
        return (1, m.group(1), int(m.group(2)), task_id)
    return (0, "", 0, task_id)
