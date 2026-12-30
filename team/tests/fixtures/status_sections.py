"""Read one ``## <heading>`` section, or one ``<key>: <value>`` line of it, out of a task's status.md or README.md."""

from __future__ import annotations

import pathlib
import re


def section(path: pathlib.Path, name: str) -> str | None:
    """The body of ``## <name>`` in *path*; ``None`` when it has no such heading."""
    parts = re.split(rf"^## {re.escape(name)}[ \t]*$", path.read_text(encoding="utf-8"), maxsplit=1, flags=re.MULTILINE)
    return re.split(r"^## ", parts[1], maxsplit=1, flags=re.MULTILINE)[0].strip() if len(parts) == 2 else None


def field(path: pathlib.Path, name: str, key: str) -> str | None:
    """The value of the ``<key>: <value>`` line in the section *name* of *path*."""
    found = re.search(rf"^{re.escape(key)}: (.*)$", section(path, name) or "", re.MULTILINE)
    return found[1] if found else None


def block_record(resume: str) -> str:
    """A Block Record of the documented shape whose resume field is *resume*."""
    return (
        "reason_code: transient_api_error\nowner_role: CODER\nattempts: 0\n"
        "first_blocked_at: 2026-01-15T10:00:00+00:00\nlast_blocked_at: 2026-01-15T10:00:00+00:00\n"
        f"cooldown_until: none\nevidence: none\nresume: {resume}\nrequeues: 0\nrequeue_reasons: none"
    )
