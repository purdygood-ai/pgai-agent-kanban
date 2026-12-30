"""
rc_events.py — the bugs claimed and the operator overrides recorded during one RC.

The per-RC rollup (``team/scripts/lib/metrics_aggregator.py``) carries two
lists, read here from records the kanban already keeps; ``history.csv``
counts each list (``bugs_filed_during`` and ``operator_waivers``).

Bugs claimed during an RC
-------------------------
:func:`bugs_claimed_during` reads the project's ``bugs/.bug-claims.log``,
where every bug-number claim appends one line (``claim_next_bug_id`` in
``team/pm-agent/lib/bug_scanner.py``)::

    2026-12-18T02:00:00+00:00<TAB>BUG-NNNN<TAB><claiming task or session>

It returns the bug IDs whose claim timestamp falls between the RC's
``opened_at`` and ``closed_at``, both inclusive, in file order, each ID once.
With no ``closed_at`` the window has no upper bound; with no usable
``opened_at`` there is no window and the list is empty. A timestamp written
without an offset is read as UTC. A missing log, and any line that is not a
timestamp followed by a ``BUG-`` ID, contribute nothing.

Operator overrides of an RC
---------------------------
:func:`operator_overrides_for` reads the project's ``release-state.md``, where
``cm/release.sh --force`` appends one block per overridden ship-policy stop
(``_cm_record_operator_override_event`` in
``team/scripts/lib/cm/release_preflight.sh``)::

    ## Operator Override
    Timestamp: 2026-12-18T04:00:00Z
    Version: v1.0.1
    Stop Overridden: cm-release.trigger-2.systemic-risk-high
    Reason: accepted

It returns one ``{"timestamp", "stop_overridden", "reason"}`` object per block
whose ``Version:`` is the RC, in file order; a block naming another version is
left out. A multi-line reason is kept whole, its lines joined by ``\\n``. A
field the block does not carry reads ``""``. A missing file gives ``[]``.

Both readers only read; neither raises on a missing or unreadable file.
"""

from __future__ import annotations

import pathlib
import re
import sys
from datetime import datetime
from typing import Any

# Run by file path the module has no parent package; put this tree's own
# package root first so the package imports resolve from the same tree.
# Imported as a package member, sys.path is left untouched.
if not __package__:
    _OWN_PACKAGE_ROOT = str(pathlib.Path(__file__).resolve().parents[2])
    if _OWN_PACKAGE_ROOT not in sys.path:
        sys.path.insert(0, _OWN_PACKAGE_ROOT)

from pgai_agent_kanban.cm.release_state_records import record_blocks  # noqa: E402
from pgai_agent_kanban.lib.file_text import read_text_or_none  # noqa: E402
from pgai_agent_kanban.lib.timeutil import try_parse_iso  # noqa: E402

__all__ = [
    "CLAIMS_LOG_NAME",
    "OVERRIDE_HEADING",
    "bugs_claimed_during",
    "operator_overrides_for",
]

#: The claims log's file name inside the project's ``bugs/`` folder.
CLAIMS_LOG_NAME = ".bug-claims.log"
#: The heading of one operator override block in ``release-state.md``.
OVERRIDE_HEADING = "Operator Override"

_BUG_ID_RE = re.compile(r"^BUG-\d+$", re.IGNORECASE)
# "Key: value" with liberal spacing and an optional list bullet.
_FIELD_RE = re.compile(r"^\s*(?:[-*+]\s+)?(?P<key>[A-Za-z][A-Za-z ]*?)\s*:\s?(?P<value>.*)$")
_OVERRIDE_FIELDS = {
    "timestamp": "timestamp",
    "version": "version",
    "stop overridden": "stop_overridden",
    "reason": "reason",
}


def _parse_bound(value: str | None) -> datetime | None:
    """An aware datetime for an RC window bound, or None when absent or unparseable."""
    if not value:
        return None
    return try_parse_iso(str(value))


def bugs_claimed_during(claims_log: pathlib.Path, opened_at: str | None, closed_at: str | None) -> list[str]:
    """The bug IDs claimed in *claims_log* between *opened_at* and *closed_at*, both inclusive.

    See the module docstring for the line format and the window rules.
    """
    start = _parse_bound(opened_at)
    if start is None:
        return []
    end = _parse_bound(closed_at)
    text = read_text_or_none(claims_log)
    if text is None:
        return []
    found: list[str] = []
    seen: set[str] = set()
    for line in text.splitlines():
        parts = line.strip().split(None, 2)
        if len(parts) < 2 or not _BUG_ID_RE.match(parts[1]):
            continue
        claimed_at = try_parse_iso(parts[0])
        if claimed_at is None or claimed_at < start or (end is not None and claimed_at > end):
            continue
        bug_id = parts[1].upper()
        if bug_id in seen:
            continue
        seen.add(bug_id)
        found.append(bug_id)
    return found


def _same_version(left: str, right: str) -> bool:
    """True when two version strings name the same version, with or without a leading ``v``."""
    return left.strip().lower().lstrip("v") == right.strip().lower().lstrip("v")


def _override_fields(lines: list[str]) -> dict[str, str]:
    """The named fields of one override block; ``reason`` keeps every line after its own."""
    fields: dict[str, str] = {}
    reason_lines: list[str] | None = None
    for line in lines:
        if reason_lines is not None:
            reason_lines.append(line)
            continue
        match = _FIELD_RE.match(line)
        if match is None:
            continue
        name = _OVERRIDE_FIELDS.get(re.sub(r"\s+", " ", match.group("key")).strip().lower())
        if name is None or name in fields:
            continue
        if name == "reason":
            reason_lines = [match.group("value")]
        else:
            fields[name] = match.group("value").strip()
    if reason_lines is not None:
        fields["reason"] = "\n".join(reason_lines).strip()
    return fields


def operator_overrides_for(release_state: pathlib.Path, version: str) -> list[dict[str, Any]]:
    """One object per ``## Operator Override`` block in *release_state* naming *version*.

    See the module docstring for the block format and the object's keys.
    """
    text = read_text_or_none(release_state)
    if text is None:
        return []
    found: list[dict[str, Any]] = []
    for block in record_blocks(text, OVERRIDE_HEADING):
        fields = _override_fields(block)
        if not fields.get("version") or not _same_version(fields["version"], version):
            continue
        found.append(
            {
                "timestamp": fields.get("timestamp", ""),
                "stop_overridden": fields.get("stop_overridden", ""),
                "reason": fields.get("reason", ""),
            }
        )
    return found
