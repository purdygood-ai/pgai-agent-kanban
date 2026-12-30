"""pgai_agent_kanban/lib/bug_filing.py: numbers for filed bugs, and what counts as the same defect."""

from __future__ import annotations

import pathlib

import pytest

from pgai_agent_kanban.lib import bug_filing
from tests.fixtures.hand_filed_bug import write_hand_filed_bug

KEY_HEADING = "Filer Class"


@pytest.fixture
def bugs_dir(tmp_path: pathlib.Path) -> pathlib.Path:
    """The live bugs/ folder of project ``demo`` in a kanban root."""
    folder = tmp_path / "root" / "projects" / "demo" / "bugs"
    folder.mkdir(parents=True)
    return folder


def _record(slug: str = "boot-hangs", key: str = "slow-start") -> bug_filing.BugRecord:
    return bug_filing.BugRecord(
        slug=slug,
        filed_by="filer (autonomous) -- a test.",
        filed_at="2026-01-15",
        severity="low",
        category="misc",
        symptom="The boot hangs.",
        expected="It boots.",
        actual="It hangs.",
        reproduction="1. Boot.",
        files_involved="- boot.sh",
        hypothesis="None.",
        key_heading=KEY_HEADING,
        key=key,
    )


def _file(bugs_dir: pathlib.Path, record: bug_filing.BugRecord) -> bug_filing.FiledRecord:
    return bug_filing.file_or_cite_record(str(bugs_dir), record, claimed_by="test")


def _names(folder: pathlib.Path) -> list[str]:
    return sorted(path.name for path in folder.glob("BUG-*"))


# --- numbers ----------------------------------------------------------------


@pytest.mark.rule("INTAKE-04")
def test_a_number_claimed_but_not_yet_filed_is_not_given_to_another_filer(bugs_dir):
    claim, release = bug_filing.import_bug_scanner()
    first_id, _path, first_lock = claim(str(bugs_dir), "clock-drifts", claimed_by="first")
    try:
        second = _file(bugs_dir, _record())
    finally:
        release(first_lock)

    assert (first_id, second.bug_id) == ("BUG-0001", "BUG-0002")


@pytest.mark.rule("INTAKE-04")
def test_a_number_an_archived_bug_holds_is_not_reused(tmp_path, bugs_dir):
    write_hand_filed_bug(bugs_dir, "BUG-0003", "clock-drifts")
    write_hand_filed_bug(tmp_path / "root" / "archive" / "demo" / "bugs", "BUG-0009", "disk-fills", status="done")

    filed = _file(bugs_dir, _record())

    assert filed.bug_id == "BUG-0010"
    assert _names(bugs_dir) == ["BUG-0003-clock-drifts.md", "BUG-0010-boot-hangs.md"]


@pytest.mark.rule("INTAKE-04")
def test_a_number_a_malformed_bug_name_holds_is_not_reused(bugs_dir):
    write_hand_filed_bug(bugs_dir, "BUG-0004", "v1.2.3 Notes")

    assert _file(bugs_dir, _record()).bug_id == "BUG-0005"


@pytest.mark.rule("INTAKE-04")
def test_a_number_stays_claimed_until_its_bug_file_is_written(bugs_dir, monkeypatch):
    claim, release = bug_filing.import_bug_scanner()
    render = bug_filing.render_bug_record
    claimed_meanwhile = []

    def render_while_another_filer_claims(bug_id: str, record: bug_filing.BugRecord) -> str:
        if bug_id != bug_filing.DRAFT_BUG_ID:
            other_id, _path, lock = claim(str(bugs_dir), "clock-drifts", claimed_by="other")
            release(lock)
            claimed_meanwhile.append(other_id)
        return render(bug_id, record)

    monkeypatch.setattr(bug_filing, "render_bug_record", render_while_another_filer_claims)

    filed = _file(bugs_dir, _record())

    assert (filed.bug_id, claimed_meanwhile) == ("BUG-0001", ["BUG-0002"])


# --- the same defect --------------------------------------------------------


@pytest.mark.rule("INTAKE-05")
@pytest.mark.parametrize(
    ("slug", "body"),
    [
        pytest.param("boot-hangs", "Same defect as BUG-0003.", id="cites-it"),
        pytest.param("lock-leak-again", "It leaks.", id="re-file-word"),
        pytest.param("second-lock-leak", "It leaks.", id="ordinal"),
        pytest.param("lock-leak-3", "It leaks.", id="trailing-counter"),
    ],
)
def test_a_draft_reports_the_same_defect_when_it_cites_a_live_bug_or_repeats_its_slug(bugs_dir, slug, body):
    write_hand_filed_bug(bugs_dir, "BUG-0002", "clock-drifts")
    write_hand_filed_bug(bugs_dir, "BUG-0003", "lock-leak")

    match = bug_filing.find_same_defect(str(bugs_dir), f"BUG-0009-{slug}.md", body)

    assert match is not None
    assert match.bug.bug_id == "BUG-0003"


@pytest.mark.rule("INTAKE-05")
@pytest.mark.parametrize("status", ["running", "needs-operator"])
def test_a_bug_that_is_being_worked_on_is_still_live(bugs_dir, status):
    write_hand_filed_bug(bugs_dir, "BUG-0003", "lock-leak", status=status)

    match = bug_filing.find_same_defect(str(bugs_dir), "BUG-0009-lock-leak-again.md", "It leaks.")

    assert match is not None
    assert match.bug.bug_id == "BUG-0003"


@pytest.mark.rule("INTAKE-05")
@pytest.mark.parametrize(
    ("live_slug", "status", "slug", "body"),
    [
        pytest.param("login-returns-404", "open", "login-returns-500", "It fails.", id="other-trailing-number"),
        pytest.param("pane-shows-3-columns", "open", "pane-shows-4-columns", "It fails.", id="other-inner-number"),
        pytest.param("lock-leak", "open", "boot-hangs", "Seen while testing BUG-0003.", id="passing-mention"),
        pytest.param("lock-leak", "open", "boot-hangs", "BUG-0003 is still open.", id="status-remark"),
        pytest.param("lock-leak", "done", "lock-leak-again", "Same defect as BUG-0003.", id="closed-bug"),
    ],
)
def test_a_draft_of_another_defect_matches_no_bug(bugs_dir, live_slug, status, slug, body):
    write_hand_filed_bug(bugs_dir, "BUG-0003", live_slug, status=status)

    assert bug_filing.find_same_defect(str(bugs_dir), f"BUG-0009-{slug}.md", body) is None


@pytest.mark.rule("INTAKE-05")
def test_a_key_heading_quoted_in_a_code_block_is_not_the_bugs_key(bugs_dir):
    quoted = f"The report it wrote:\n\n```\n## {KEY_HEADING}\nslow-start\n```\n"
    write_hand_filed_bug(bugs_dir, "BUG-0003", "report-is-cut", body=quoted)

    filed = _file(bugs_dir, _record(key="slow-start"))

    assert (filed.outcome, filed.bug_id) == ("filed", "BUG-0004")


# --- one bug per class ------------------------------------------------------


@pytest.mark.rule("INTAKE-06")
def test_a_record_whose_key_a_live_bug_holds_is_cited_and_not_filed(bugs_dir):
    first = _file(bugs_dir, _record(slug="boot-hangs", key="slow-start"))

    second = _file(bugs_dir, _record(slug="start-takes-a-minute", key="slow-start"))

    assert (second.outcome, second.bug_id, second.bug_path) == ("duplicate", first.bug_id, None)
    assert _names(bugs_dir) == ["BUG-0001-boot-hangs.md"]
