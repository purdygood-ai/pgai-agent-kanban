"""Tests of tests/fixtures/release_items.py."""

from __future__ import annotations

import pytest

from tests.fixtures.release_items import add_fix_task, fixed_in, set_fixed_in, status_of
from tests.fixtures.release_items import sandbox as sandbox  # the fixture

pytestmark = pytest.mark.rule("TEST-29")


def test_a_fix_task_names_its_item_its_state_and_its_release(sandbox):
    bug = sandbox.add_bug(1, "running")

    add_fix_task(sandbox, 7, bug, "DONE", "v1.4.0")

    task = sandbox.project_root / "tasks" / sandbox.task_id("coder", 7)
    readme = (task / "README.md").read_text(encoding="utf-8")
    assert f"\n## Inputs\n- {bug}\n" in readme
    assert "\n## Release Version\nv1.4.0\n" in readme
    assert "\n## State\nDONE\n" in (task / "status.md").read_text(encoding="utf-8")


def test_the_readers_tell_the_own_value_from_a_code_block_sample(sandbox):
    bug = sandbox.add_bug(1, "running")
    sample = "```markdown\n## Status\nopen\n\n## Fixed In\nv0.1.0\n```\n\n"
    bug.write_text(sample + bug.read_text(encoding="utf-8"), encoding="utf-8")
    assert (status_of(bug), fixed_in(bug)) == ("running", None)

    set_fixed_in(bug, "v1.4.0")

    assert (status_of(bug), fixed_in(bug)) == ("running", "v1.4.0")
