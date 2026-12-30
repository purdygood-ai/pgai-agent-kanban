"""Tests of team/pgai_agent_kanban/cm/fixed_in_writeback.py: which bugs a release stamps."""

from __future__ import annotations

import pathlib

import pytest

from pgai_agent_kanban.cm.fixed_in_writeback import (
    main,
    replace_fixed_in,
    running_bug_names,
    stamp_fixed_in,
)
from tests.fixtures.release_items import fixed_in, set_fixed_in
from tests.fixtures.release_items import sandbox as sandbox  # the fixture

SHIPPED = "v1.4.0"


def close(bug: pathlib.Path) -> None:
    """Move the bug from running to done, as the release's promotion does."""
    text = bug.read_text(encoding="utf-8")
    assert "\n## Status\nrunning\n" in text
    bug.write_text(text.replace("\n## Status\nrunning\n", "\n## Status\ndone\n"), encoding="utf-8")


@pytest.mark.rule("REL-14")
def test_only_the_bugs_this_release_closed_are_stamped(sandbox, capsys: pytest.CaptureFixture):
    closed_now, carried = sandbox.add_bug(1, "running"), sandbox.add_bug(2, "running")
    closed_earlier, still_open = sandbox.add_bug(3, "done"), sandbox.add_bug(4, "open")
    bugs_dir = str(sandbox.project_root / "bugs")
    assert main(["running", bugs_dir]) == 0
    running = capsys.readouterr().out.split()
    close(closed_now)

    assert main(["stamp", bugs_dir, SHIPPED, *running]) == 0

    assert fixed_in(closed_now) == SHIPPED
    assert [fixed_in(bug) for bug in (carried, closed_earlier, still_open)] == [None, None, None]


@pytest.mark.rule("REL-14")
def test_a_stamp_never_overwrites_an_existing_value(sandbox):
    bug = sandbox.add_bug(1, "done")
    set_fixed_in(bug, "v1.2.0")
    before = bug.read_bytes()

    result = stamp_fixed_in(bug.parent, SHIPPED, [bug.name])

    assert bug.read_bytes() == before
    assert (result.stamped, result.already_set) == (0, 1)


@pytest.mark.rule("REL-14")
def test_a_closed_bug_already_moved_to_the_archive_is_stamped_there(sandbox):
    bug = sandbox.add_bug(1, "done")
    archived = sandbox.root / "archive" / sandbox.project / "bugs" / bug.name
    archived.parent.mkdir(parents=True)
    bug.rename(archived)

    result = stamp_fixed_in(bug.parent, SHIPPED, [bug.name])

    assert (result.stamped, result.failed) == (1, 0)
    assert fixed_in(archived) == SHIPPED
    assert not bug.exists()


@pytest.mark.rule("REL-14")
@pytest.mark.parametrize(
    "sample",
    [
        pytest.param("## Status\nopen", id="status-sample"),
        pytest.param("## Fixed In\nv0.1.0", id="fixed-in-sample"),
    ],
)
def test_a_closed_bug_whose_text_shows_a_code_block_sample_is_still_stamped(sandbox, sample):
    bug = sandbox.add_bug(1, "running")
    shown = f"```markdown\n{sample}\n```\n\n"
    bug.write_text(shown + bug.read_text(encoding="utf-8"), encoding="utf-8")
    running = running_bug_names(bug.parent)
    close(bug)

    stamp_fixed_in(bug.parent, SHIPPED, running)

    assert fixed_in(bug) == SHIPPED
    assert bug.read_text(encoding="utf-8").startswith(shown)


@pytest.mark.rule("REL-14")
def test_a_sample_under_a_fence_that_is_never_closed_is_read_as_text(sandbox):
    bug = sandbox.add_bug(1, "running")
    bug.write_text("```markdown\n## Status\nopen\n\n" + bug.read_text(encoding="utf-8"), encoding="utf-8")

    assert running_bug_names(bug.parent) == []


@pytest.mark.rule("REL-14")
@pytest.mark.parametrize(
    ("recorded", "replaced"),
    [
        pytest.param("v1.5.0", True, id="exact-match"),
        pytest.param("v1.5.01", False, id="longer-value"),
        pytest.param("ai_v1.5.0", False, id="prefixed-value"),
        pytest.param("v1.3.0", False, id="another-version"),
    ],
)
def test_a_correction_replaces_only_an_exact_match(sandbox, recorded, replaced):
    bug = sandbox.add_bug(1, "done")
    set_fixed_in(bug, recorded)

    assert replace_fixed_in(bug, "v1.5.0", SHIPPED) is replaced

    assert fixed_in(bug) == (SHIPPED if replaced else recorded)
