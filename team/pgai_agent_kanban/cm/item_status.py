"""
item_status.py -- find a bug or priority item's own ``## Status: running``.

The release close (team/scripts/cm/promote_bundled_items.py) and the recovery
migration (pgai_agent_kanban.cm.shipped_bundle_items) both promote a claimed
item from ``running`` to ``done`` by rewriting the value in place. Both must
rewrite the item's own ``## Status`` section -- the one the closed-fence
reading (``read_section(..., closed_fences=True)``) reports -- and never a
``## Status`` sample shown inside a closed fenced code block in the item's
text. A fence that is never closed hides nothing.

Public API
----------
    STATUS_RUNNING_RE
        The ``## Status`` heading and a lone ``running`` value below it;
        group 1 is everything before the value, group 2 the whitespace after.
    own_status_running_match(content) -> re.Match | None
        The match over the item's own ``## Status`` section when its value is
        ``running``; its spans index *content* directly.

Usage (import):
    from pgai_agent_kanban.cm.item_status import own_status_running_match
    m = own_status_running_match(content)
    if m:
        content = content[: m.end(1)] + "done" + content[m.start(2) :]
"""

from __future__ import annotations

import re

from pgai_agent_kanban.lib.md_sections import mask_closed_fences
from pgai_agent_kanban.task_status import section_regex

__all__ = ["STATUS_RUNNING_RE", "own_status_running_match"]

# The ## Status heading and a "running" value below it. Matched only at the
# start of the file's own Status section (see own_status_running_match), so
# the value rewritten to "done" is always the one the closed-fence reading
# reports.
STATUS_RUNNING_RE = re.compile(
    r"^(##\s+Status\s*\n\s*)running(\s*)$",
    re.MULTILINE | re.IGNORECASE,
)


def own_status_running_match(content: str) -> re.Match[str] | None:
    """Match the file's own ``## Status`` section when its value is ``running``.

    The section is the first ``## Status`` heading under the closed-fence
    reading, so a ``## Status`` sample inside a closed fenced code block is
    skipped and a fence never closed hides nothing. The match runs over the
    masked text, whose offsets equal *content*'s, so its spans index
    *content* directly. Returns None when there is no ``## Status`` section
    or its value is not a lone ``running``.
    """
    searched = mask_closed_fences(content)
    section = section_regex("Status", end_at_subheading=True).search(searched)
    if section is None:
        return None
    return STATUS_RUNNING_RE.match(searched, section.start())
