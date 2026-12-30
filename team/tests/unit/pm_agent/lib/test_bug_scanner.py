"""pm-agent/lib/bug_scanner.py: what the bug backlog cache shows for each bug file."""

from __future__ import annotations

import pathlib
import warnings

import pytest

from pgai_agent_kanban.lib.bug_filing import load_bug_scanner
from tests.fixtures.hand_filed_bug import write_hand_filed_bug

bug_scanner = load_bug_scanner()


def _sync(tmp_path: pathlib.Path) -> tuple[list[str], list[str]]:
    """Bring the cache up to date with ``bugs/``; its entry lines, and the warnings given."""
    cache = tmp_path / "queues" / "bug_backlog.md"
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        bug_scanner.update_bug_backlog_cache(str(tmp_path / "bugs"), str(cache))
    entries = [line for line in cache.read_text(encoding="utf-8").splitlines() if line.startswith("- [")]
    return entries, [str(warning.message) for warning in caught]


def _done_bug(tmp_path: pathlib.Path, number: int, slug: str, resolved_by: str | None) -> None:
    """File a done bug; *resolved_by* None leaves the ``## Resolved By`` section out."""
    path = write_hand_filed_bug(tmp_path / "bugs", f"BUG-{number:04d}", slug, status="done")
    if resolved_by is not None:
        with path.open("a", encoding="utf-8") as bug:
            bug.write(f"\n## Resolved By\n{resolved_by}\n\n## Close Note\nClosed.\n")


@pytest.mark.rule("DISC-05")
@pytest.mark.parametrize("resolved_by", [None, "", "  \n"], ids=["no section", "empty section", "blank lines"])
def test_a_done_bug_with_no_resolved_by_record_shows_as_open_with_a_warning(tmp_path, resolved_by):
    _done_bug(tmp_path, 1, "lock-leak", resolved_by)
    # docs/OPERATIONS.md, "Attribution requirement": the two accepted records.
    _done_bug(tmp_path, 2, "boot-hangs", "CODER-20260115-001-fix-bug-0002")
    _done_bug(tmp_path, 3, "disk-fills", "manual hotfix by operator on 0123abc")

    entries, warned = _sync(tmp_path)

    assert entries == ["- [ ] BUG-0001-lock-leak", "- [x] BUG-0002-boot-hangs", "- [x] BUG-0003-disk-fills"]
    (warning,) = warned
    assert "BUG-0001-lock-leak" in warning
    assert "Resolved By" in warning
