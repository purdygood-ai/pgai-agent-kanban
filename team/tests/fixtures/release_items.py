"""
release_items.py
================
The bugs and priorities a release closes and stamps: a sandbox project to hold
them (archive_sandbox.py), the task that fixes one, and the two sections a
release writes in them, ``## Status`` and ``## Fixed In``.

    from tests.fixtures.release_items import add_fix_task, status_of
    from tests.fixtures.release_items import sandbox as sandbox  # the fixture

    def test_a_fixed_bug_is_closed(sandbox):
        bug = sandbox.add_bug(1, "running")
        add_fix_task(sandbox, 1, bug, "DONE", "v1.4.0")
        ...
        assert status_of(bug) == "done"

``sandbox`` is a pytest fixture: import it by name into the test file that uses it.
"""

from __future__ import annotations

import pathlib

import pytest

from pgai_agent_kanban.task_status import read_section
from tests.fixtures.archive_sandbox import ArchiveSandbox


@pytest.fixture
def sandbox(tmp_path: pathlib.Path) -> ArchiveSandbox:
    return ArchiveSandbox(tmp_path)


def add_fix_task(sandbox: ArchiveSandbox, number: int, item: pathlib.Path, state: str, version: str) -> None:
    """A CODER task of *version* at *state* whose README lists *item* as its input."""
    readme = sandbox.add_task(sandbox.task_id("coder", number), state, release_version=version) / "README.md"
    with readme.open("a", encoding="utf-8") as handle:
        handle.write(f"\n## Inputs\n- {item}\n")


def status_of(path: pathlib.Path) -> str | None:
    """The value of the item's own Status section, "" when empty, None when absent."""
    return read_section(path.read_text(encoding="utf-8"), "Status", closed_fences=True)


def fixed_in(bug: pathlib.Path) -> str | None:
    """The value of the bug's own Fixed In section, "" when empty, None when absent."""
    return read_section(bug.read_text(encoding="utf-8"), "Fixed In", closed_fences=True)


def set_fixed_in(bug: pathlib.Path, value: str) -> None:
    """End the bug's file with a Fixed In section holding *value*."""
    with bug.open("a", encoding="utf-8") as handle:
        handle.write(f"\n## Fixed In\n{value}\n")
