"""Tests of team/pgai_agent_kanban/cm/shipped_bundle_items.py: which left-over items the recovery script closes."""

from __future__ import annotations

import io

import pytest

from pgai_agent_kanban.cm.shipped_bundle_items import PromotionCounts, main, promote_shipped_bundle_items
from tests.fixtures.archive_sandbox import ArchiveSandbox
from tests.fixtures.release_items import add_fix_task, status_of
from tests.fixtures.release_items import sandbox as sandbox  # the fixture

pytestmark = pytest.mark.rule("REL-13")

SHIPPED = "v1.4.0"


def recover(sandbox: ArchiveSandbox, shipped: set[str] | None) -> tuple[PromotionCounts, str]:
    """Run the recovery over the project; return its counts and what it printed."""
    project, out = sandbox.project_root, io.StringIO()
    counts = promote_shipped_bundle_items(
        project / "requirements", shipped, dry_run=False, out=out, tasks_dir=project / "tasks"
    )
    return counts, out.getvalue()


@pytest.mark.parametrize("shipped", [{SHIPPED}, None], ids=["release-tag-found", "no-dev-tree-to-read-tags-from"])
def test_only_the_items_the_shipped_release_fixed_are_closed(sandbox, shipped):
    fixed, fixed_priority = sandbox.add_bug(1, "running"), sandbox.add_priority(1, "running")
    unnamed, withdrawn, unfinished, elsewhere = (sandbox.add_bug(number, "running") for number in (2, 3, 4, 5))
    add_fix_task(sandbox, 1, fixed, "DONE", SHIPPED)
    add_fix_task(sandbox, 2, fixed_priority, "DONE", SHIPPED)
    add_fix_task(sandbox, 3, withdrawn, "WONT-DO", SHIPPED)
    add_fix_task(sandbox, 4, unfinished, "BACKLOG", SHIPPED)
    add_fix_task(sandbox, 5, elsewhere, "DONE", "v1.3.0")
    carried = [unnamed, withdrawn, unfinished, elsewhere]
    sandbox.add_requirement(SHIPPED, "done", slug="bug-bundle", bundled=[fixed, fixed_priority, *carried])

    counts, said = recover(sandbox, shipped)

    assert [status_of(item) for item in (fixed, fixed_priority)] == ["done", "done"]
    assert [status_of(item) for item in carried] == ["running"] * 4
    assert (counts.promoted, counts.carried) == (2, 4)
    assert [item.name for item in carried if item.name not in said] == []


@pytest.mark.parametrize("shipped", [{"v1.3.0"}, set()], ids=["another-version-shipped", "nothing-shipped-yet"])
def test_an_item_of_a_bundle_that_has_not_shipped_stays_running(sandbox, shipped):
    item = sandbox.add_bug(1, "running")
    add_fix_task(sandbox, 1, item, "DONE", SHIPPED)
    sandbox.add_requirement(SHIPPED, "running", slug="bug-bundle", bundled=[item])

    counts, _ = recover(sandbox, shipped)

    assert status_of(item) == "running"
    assert counts.promoted == 0


def test_a_missing_item_file_is_reported_and_the_next_item_is_still_closed(sandbox):
    missing, item = sandbox.add_bug(1, "running"), sandbox.add_bug(2, "running")
    add_fix_task(sandbox, 1, item, "DONE", SHIPPED)
    sandbox.add_requirement(SHIPPED, "done", slug="bug-bundle", bundled=[missing, item])
    missing.unlink()

    counts, said = recover(sandbox, {SHIPPED})

    assert str(missing) in said
    assert not missing.exists()
    assert (status_of(item), counts.skipped_missing) == ("done", 1)


@pytest.mark.parametrize(("own", "after"), [("running", "done"), ("open", "open")])
def test_a_status_heading_in_a_code_block_is_never_the_one_rewritten(sandbox, own, after):
    item = sandbox.add_bug(1, own)
    sample = "```markdown\n## Status\nrunning\n```\n\n"
    text = item.read_text(encoding="utf-8")
    item.write_text(sample + text, encoding="utf-8")
    add_fix_task(sandbox, 1, item, "DONE", SHIPPED)
    sandbox.add_requirement(SHIPPED, "done", slug="bug-bundle", bundled=[item])

    recover(sandbox, {SHIPPED})

    assert item.read_text(encoding="utf-8") == sample + text.replace(f"## Status\n{own}\n", f"## Status\n{after}\n")


def test_the_command_line_given_no_shipped_version_closes_no_item(sandbox):
    item = sandbox.add_bug(1, "running")
    add_fix_task(sandbox, 1, item, "DONE", SHIPPED)
    sandbox.add_requirement(SHIPPED, "running", slug="bug-bundle", bundled=[item])
    argv = ["--tasks-dir", str(sandbox.project_root / "tasks"), str(sandbox.project_root / "requirements")]

    assert main(argv) == 0
    assert status_of(item) == "running"

    # With the version named, the same call closes it.
    assert main([*argv, SHIPPED]) == 0
    assert status_of(item) == "done"
