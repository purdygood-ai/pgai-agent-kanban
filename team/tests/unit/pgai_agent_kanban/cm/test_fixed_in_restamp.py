"""Tests of team/pgai_agent_kanban/cm/fixed_in_restamp.py: what the operator's back-fill of Fixed In may write."""

from __future__ import annotations

import pathlib

import pytest

from pgai_agent_kanban.cm.fixed_in_restamp import main
from tests.fixtures.archive_sandbox import ArchiveSandbox
from tests.fixtures.release_items import fixed_in, set_fixed_in
from tests.fixtures.release_items import sandbox as sandbox  # the fixture

pytestmark = pytest.mark.rule("REL-14")

SHIPPED = "v1.4.0"
WRONG = "v1.5.0"


def bug_with(sandbox: ArchiveSandbox, number: int, recorded: str, status: str = "done") -> pathlib.Path:
    bug = sandbox.add_bug(number, status)
    set_fixed_in(bug, recorded)
    return bug


def restamp(sandbox: ArchiveSandbox, *args: str) -> int:
    bugs_dir = sandbox.project_root / "bugs"
    return main(["--bugs-dir", str(bugs_dir), "--project", sandbox.project, "--version", SHIPPED, *args])


def test_a_correction_replaces_the_exact_value_of_the_named_bugs_only(sandbox):
    named, not_named = bug_with(sandbox, 1, WRONG), bug_with(sandbox, 2, WRONG)

    assert restamp(sandbox, "--replace-from", WRONG, "BUG-0001") == 0

    assert (fixed_in(named), fixed_in(not_named)) == (SHIPPED, WRONG)


def test_a_correction_with_one_value_that_does_not_match_writes_nothing(sandbox, capsys: pytest.CaptureFixture):
    longer = f"{WRONG}1"
    matching, other = bug_with(sandbox, 1, WRONG), bug_with(sandbox, 2, longer)

    assert restamp(sandbox, "--replace-from", WRONG, "BUG-0001", "BUG-0002") == 2

    assert (fixed_in(matching), fixed_in(other)) == (WRONG, longer)
    refusal = capsys.readouterr().err
    assert "fixed_in_restamp.replace_from_mismatch" in refusal
    assert other.name in refusal


def test_a_back_fill_stamps_an_empty_value_and_leaves_a_set_one(sandbox):
    empty, already_set = sandbox.add_bug(1, "done"), bug_with(sandbox, 2, WRONG)

    assert restamp(sandbox, "BUG-0001", "BUG-0002") == 0

    assert (fixed_in(empty), fixed_in(already_set)) == (SHIPPED, WRONG)


@pytest.mark.parametrize("mode", [(), ("--replace-from", WRONG)], ids=["back-fill", "correction"])
def test_a_bug_that_is_not_closed_is_not_stamped(sandbox, mode):
    running = sandbox.add_bug(1, "running")

    assert restamp(sandbox, *mode, "BUG-0001") == 0

    assert not fixed_in(running)


@pytest.mark.parametrize(
    ("recorded", "mode"), [("", ()), (WRONG, ("--replace-from", WRONG))], ids=["back-fill", "correction"]
)
def test_an_archived_bug_is_found_and_written_in_the_archive(sandbox, recorded, mode):
    live = bug_with(sandbox, 1, recorded)
    archived = sandbox.root / "archive" / sandbox.project / "bugs" / live.name
    archived.parent.mkdir(parents=True)
    live.rename(archived)

    assert restamp(sandbox, *mode, "BUG-0001") == 0

    assert fixed_in(archived) == SHIPPED
    assert not live.exists()


@pytest.mark.parametrize(
    ("sample", "recorded", "after"),
    [
        pytest.param(WRONG, "v1.3.0", "v1.3.0", id="only-the-sample-matches"),
        pytest.param("v1.3.0", WRONG, SHIPPED, id="only-the-own-value-matches"),
    ],
)
def test_a_correction_compares_the_own_value_and_never_a_code_block_sample(sandbox, sample, recorded, after):
    bug = bug_with(sandbox, 1, recorded)
    shown = f"```markdown\n## Fixed In\n{sample}\n\n## Category\nbugs\n```\n\n"
    text = bug.read_text(encoding="utf-8")
    bug.write_text(shown + text, encoding="utf-8")

    restamp(sandbox, "--replace-from", WRONG, "BUG-0001")

    own = f"## Fixed In\n{recorded}\n"
    assert bug.read_text(encoding="utf-8") == shown + text.replace(own, f"## Fixed In\n{after}\n")
