"""Tests of scripts/lib/cm/release_ship_policy.sh: the pattern stop of the ship-policy stage."""

from __future__ import annotations

import pathlib

import pytest
from pgai_agent_kanban.cm.verification_retry import CASE_TESTER_BLOCKED, record_requeue
from pgai_agent_kanban.ops.context import OpsContext
from pgai_agent_kanban.overwatch.inbox import list_open
from pgai_agent_kanban.task_status import read_section
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.fixtures.ship_policy_sandbox import (
    KEY_T8,
    PROJECT,
    RC_BRANCH,
    TESTER_TASK,
    VERSION,
    WRITER_NOTES,
    ShipPolicyLane,
    build_lane,
    run_ship_policy,
    section,
)
from tests.fixtures.throwaway_repo import ThrowawayRepo
from tests.unit.shell_harness import run_bash


@pytest.mark.rule("SHIP-09")
def test_a_cleared_pattern_halt_does_not_come_back_until_a_newer_failure(
    tmp_path: pathlib.Path,
):
    lane = build_lane(tmp_path, "trigger-8", "matrix")

    halted = run_ship_policy(tmp_path, lane)
    assert halted.returncode == 1
    assert f"# halt-reason: {KEY_T8}" in lane.halt_file.read_text(encoding="utf-8").splitlines()

    lane.halt_file.unlink()
    assert run_ship_policy(tmp_path, lane).returncode == 0
    assert not lane.halt_file.exists()

    (lane.repo / "release-notes" / "v1.3.1.md").write_text("# Notes\n\n## Status\nNON-FUNCTIONAL\n", encoding="utf-8")
    assert run_ship_policy(tmp_path, lane).returncode == 1
    assert lane.halt_file.exists()


_PRINT_STATUS = 'printf "\\nnotes-status=%s\\n" "$_RELEASE_NOTES_STATUS"'


# One module command fails or does nothing; every other one runs for real.
_REPLACED_COMMAND = """
eval "real_$(declare -f pp_run_ops)"
pp_run_ops() {{ if [[ "$*" == *{command}* ]]; then {body}; else real_pp_run_ops "$@"; fi; }}
"""


def _outcomes(tmp_path: pathlib.Path, rows: dict[str, str]) -> dict[str, str]:
    """What the matrix says of each row's arguments: the notes Status of a ship, else the decision's name.

    The arguments are, in order: TESTER state, systemic risk, recommendation, any large fix, TESTER task found,
    regression, integrity, report found, verification requeue.
    """
    calls = "\n".join(
        f'd="$(cm_ship_policy {row})"; s="$(cm_ship_policy_notes_status "$d")"; echo "${{s:-$d}}"' for row in rows
    )
    result = run_bash(
        tmp_path,
        f"set -euo pipefail\nsource scripts/lib/cm/release_ship_policy.sh\n{calls}",
        base_env=build_scrubbed_env(home_dir=tmp_path),
    )
    assert result.returncode == 0, result.stderr
    return dict(zip(rows, result.stdout.splitlines(), strict=True))


def _report_path(lane: ShipPolicyLane) -> pathlib.Path:
    return lane.project_root / "tasks" / TESTER_TASK / "artifacts" / "report.md"


def _write_report(
    lane: ShipPolicyLane,
    recommendation: str | None,
    risk: str,
    findings: str = "No findings.",
) -> None:
    """Replace the lane's report; *recommendation* None leaves its section out."""
    asked = f"## Recommendation\n\n{recommendation}\n\n" if recommendation is not None else ""
    _report_path(lane).write_text(
        f"# Verification Report\n\n{asked}## Systemic Risk\n\n{risk}\n\n## Findings\n\n{findings}\n",
        encoding="utf-8",
    )


def _shipped_as(result, lane: ShipPolicyLane) -> str:
    """The notes Status the stage decided, once it is sure the stage ran to its end without a HALT."""
    assert result.returncode == 0, result.stderr
    assert not lane.halt_file.exists()
    return result.stdout.rsplit("notes-status=", 1)[1].strip()


@pytest.mark.rule("SHIP-02")
def test_the_first_matching_row_of_the_matrix_decides(tmp_path):
    expected = {
        # Verification that did not run comes before every report value.
        "BLOCKED high pass yes yes yes breakage yes available": "REQUEUE-VERIFICATION",
        "DONE low pass no yes unknown unknown no available": "REQUEUE-VERIFICATION",
        # A high risk comes before the recommendation.
        "DONE high ship-with-serious-concerns no yes no none": "KNOWN-ISSUE",
        "DONE high pass yes yes no none": "HALT",
        "DONE high pass no yes yes none": "HALT",
        # The risk is not high: the recommendation decides.
        "DONE unparseable pass no yes unknown unknown": "KNOWN-BUGS",
        "DONE low pass no yes unknown unknown": "FUNCTIONAL",
        "DONE medium pass yes yes yes breakage": "FUNCTIONAL",
        "DONE low ship-with-concerns yes yes unknown unknown": "KNOWN-BUGS",
        "DONE medium ship-with-serious-concerns no yes yes breakage": "NON-FUNCTIONAL",
        "DONE medium ship-with-serious-concerns yes yes no none": "HALT",
        "DONE low none no yes unknown unknown": "KNOWN-BUGS",
        "DONE low unparseable yes yes unknown unknown": "KNOWN-BUGS",
    }
    assert _outcomes(tmp_path, expected) == expected


@pytest.mark.rule("SHIP-02")
def test_decorated_report_values_reach_their_own_row(tmp_path):
    lane = build_lane(tmp_path, "pass", "matrix")
    _write_report(
        lane,
        "<!-- one of the three values -->\n**Recommendation:** `ship-with-concerns` (two small bugs)",
        "High — dashboard breaks",
        "### Finding 1: Legend\n\n**Systemic Risk:** `HIGH` (seen daily)\n**Fix Effort:** *Small*, one line\n"
        "**Regression:** No (predates the RC)\n**Integrity:** `None` - cosmetic\n",
    )
    # A high risk, no regression, no integrity damage, no large fix: the known-issue row, whatever is recommended.
    assert _shipped_as(run_ship_policy(tmp_path, lane, _PRINT_STATUS), lane) == "KNOWN-ISSUE"


@pytest.mark.rule("SHIP-03")
@pytest.mark.parametrize(
    ("recommendation", "risk", "status", "quoted"),
    [
        pytest.param(
            "SHIPP-WITH-CONCERNZ",
            "low",
            "KNOWN-BUGS",
            "SHIPP-WITH-CONCERNZ",
            id="misspelled",
        ),
        pytest.param(
            "**Decision: PASS | SHIP-WITH-CONCERNS | SHIP-WITH-SERIOUS-CONCERNS**",
            "low",
            "KNOWN-BUGS",
            "PASS | SHIP-WITH-CONCERNS | SHIP-WITH-SERIOUS-CONCERNS",
            id="unedited-template-placeholder",
        ),
        pytest.param(None, "low", "KNOWN-BUGS", "Recommendation", id="no-recommendation-section"),
        pytest.param("PASS", "hihg", "KNOWN-BUGS", "hihg", id="unreadable-risk-beside-a-pass"),
        pytest.param(
            "SHIP-WITH-SERIOUS-CONCERNS",
            "hihg",
            "NON-FUNCTIONAL",
            "hihg",
            id="unreadable-risk-beside-a-stricter-recommendation",
        ),
    ],
)
def test_a_value_that_cannot_be_read_ships_with_one_bug_that_quotes_it(tmp_path, recommendation, risk, status, quoted):
    lane = build_lane(tmp_path, "pass", "matrix")
    _write_report(lane, recommendation, risk)
    assert _shipped_as(run_ship_policy(tmp_path, lane, _PRINT_STATUS), lane) == status
    (bug,) = (lane.project_root / "bugs").glob("BUG-*.md")
    text = bug.read_text(encoding="utf-8")
    assert quoted in text
    assert str(_report_path(lane)) in text


@pytest.mark.rule("SHIP-03")
@pytest.mark.parametrize(
    "body",
    [pytest.param("return 1", id="it-fails"), pytest.param(":", id="it-files-nothing")],
)
def test_a_bug_filer_that_files_no_bug_never_stops_the_release(tmp_path, body):
    lane = build_lane(tmp_path, "pass", "matrix")
    _write_report(lane, "SHIPP-WITH-CONCERNZ", "low")
    stub = _REPLACED_COMMAND.format(command="ship_policy_bug_filer", body=body)
    assert _shipped_as(run_ship_policy(tmp_path, lane, _PRINT_STATUS, before=stub), lane) == "KNOWN-BUGS"
    assert not list((lane.project_root / "bugs").glob("*"))


@pytest.mark.rule("SHIP-04")
def test_a_high_risk_ships_as_a_known_issue_only_when_nothing_speaks_against_it(
    tmp_path,
):
    expected = {
        "DONE high ship-with-concerns no yes no none": "KNOWN-ISSUE",
        "DONE high ship-with-concerns no yes yes none": "HALT",
        "DONE high ship-with-concerns no yes unknown none": "HALT",
        "DONE high ship-with-concerns no yes no breakage": "HALT",
        "DONE high ship-with-concerns no yes no destructive": "HALT",
        "DONE high ship-with-concerns no yes no unknown": "HALT",
        "DONE high ship-with-concerns yes yes no none": "HALT",
    }
    assert _outcomes(tmp_path, expected) == expected


@pytest.mark.rule("SHIP-04")
def test_a_known_issue_ship_writes_the_notes_and_the_marker(tmp_path):
    lane = build_lane(tmp_path, "known-issue", "matrix", writer_notes=True)
    assert _shipped_as(run_ship_policy(tmp_path, lane, _PRINT_STATUS), lane) == "KNOWN-ISSUE"
    notes = lane.notes_file.read_text(encoding="utf-8")
    assert section(notes, "Status") == "KNOWN-ISSUE"
    assert "The dashboard legend is misaligned on narrow terminals" in section(notes, "Known Issues")
    assert "BUG-0090" not in notes
    bug = (lane.project_root / "bugs" / "BUG-0090-fixture.md").read_text(encoding="utf-8")
    assert read_section(bug, "Known Issue Carry Forward").strip() == VERSION
    assert read_section(bug, "Status").strip() == "open"


@pytest.mark.rule("SHIP-04")
def test_a_marker_that_cannot_be_written_never_stops_the_release(tmp_path):
    lane = build_lane(tmp_path, "known-issue", "matrix", writer_notes=True)
    stub = _REPLACED_COMMAND.format(command="carry-forward", body="return 1")
    assert _shipped_as(run_ship_policy(tmp_path, lane, _PRINT_STATUS, before=stub), lane) == "KNOWN-ISSUE"
    assert section(lane.notes_file.read_text(encoding="utf-8"), "Status") == "KNOWN-ISSUE"
    bug = (lane.project_root / "bugs" / "BUG-0090-fixture.md").read_text(encoding="utf-8")
    assert "Carry Forward" not in bug


@pytest.mark.rule("SHIP-06")
def test_the_tester_task_and_its_state_decide_when_there_is_no_finished_report(
    tmp_path,
):
    expected = {
        # No TESTER task: verification was not ordered.
        "none none none no no unknown unknown": "FUNCTIONAL",
        # A state without a row, before the requeue is spent.
        "BACKLOG none none no yes unknown unknown yes available": "KNOWN-BUGS",
        "WORKING none none no yes unknown unknown yes available": "KNOWN-BUGS",
        "WONT-DO none none no yes unknown unknown yes available": "KNOWN-BUGS",
        "none none none no yes unknown unknown yes available": "KNOWN-BUGS",
        # Once it is spent: not finished yet keeps waiting, anything else is unverified.
        "BACKLOG none none no yes unknown unknown yes spent": "VERIFICATION-PENDING",
        "WORKING none none no yes unknown unknown yes spent": "VERIFICATION-PENDING",
        "WAITING none none no yes unknown unknown yes spent": "VERIFICATION-PENDING",
        "BLOCKED none none no yes unknown unknown yes spent": "NON-FUNCTIONAL",
        "DONE none none no yes unknown unknown no spent": "NON-FUNCTIONAL",
        "WONT-DO none none no yes unknown unknown yes spent": "NON-FUNCTIONAL",
        "DOEN none none no yes unknown unknown yes spent": "NON-FUNCTIONAL",
        "none none none no yes unknown unknown yes spent": "NON-FUNCTIONAL",
    }
    assert _outcomes(tmp_path, expected) == expected


def _git(lane: ShipPolicyLane, *args: str) -> str:
    return ThrowawayRepo(lane.repo, lane.repo).git(*args)


@pytest.mark.rule("REL-07")
@pytest.mark.parametrize("written", ["PENDING-RELEASE", "FUNCTIONAL"], ids=["placeholder", "another-value"])
def test_the_decided_status_is_committed_to_the_notes_on_the_rc_before_the_squash(tmp_path, written):
    lane = build_lane(tmp_path, "concerns", "matrix", writer_notes=True)
    if written != "PENDING-RELEASE":
        lane.notes_file.write_text(WRITER_NOTES.replace("PENDING-RELEASE", written), encoding="utf-8")
        _git(lane, "commit", "-q", "-a", "-m", "docs: a status set by hand")
    main = _git(lane, "rev-parse", "main")

    result = run_ship_policy(tmp_path, lane)

    assert result.returncode == 0, result.stderr
    shipped = _git(lane, "show", f"{RC_BRANCH}:release-notes/{VERSION}.md")
    assert shipped == WRITER_NOTES.replace("PENDING-RELEASE", "KNOWN-BUGS").strip()
    assert _git(lane, "status", "--porcelain") == ""
    assert _git(lane, "rev-parse", "main") == main


@pytest.mark.rule("REL-07")
def test_a_rerun_over_stamped_notes_changes_nothing(tmp_path):
    lane = build_lane(tmp_path, "known-issue", "matrix", writer_notes=True)
    assert run_ship_policy(tmp_path, lane).returncode == 0
    notes = lane.notes_file.read_bytes()
    refs = _git(lane, "for-each-ref")
    assert b"PENDING-RELEASE" not in notes

    rerun = run_ship_policy(tmp_path, lane)

    assert rerun.returncode == 0, rerun.stderr
    assert lane.notes_file.read_bytes() == notes
    assert _git(lane, "for-each-ref") == refs
    assert _git(lane, "status", "--porcelain") == ""


# What the stamp command does in place of its work; its third argument is the notes file.
_STAMP_FAULTS = {
    "the-stamp-fails": "return 3",
    "the-placeholder-survives": ":",
    "the-stamp-loses-the-heading": 'sed -i "/^## Status/,+1d" "$3"',
}


@pytest.mark.rule("REL-07", "SHIP-11")
@pytest.mark.parametrize("fault", [*_STAMP_FAULTS, "the-notes-have-no-status-heading"])
def test_notes_that_cannot_be_stamped_halt_the_release_before_any_branch_changes(tmp_path, fault):
    lane = build_lane(tmp_path, "concerns", "matrix", writer_notes=True)
    stub = ""
    if fault in _STAMP_FAULTS:
        stub = _REPLACED_COMMAND.format(command="stamp-status", body=_STAMP_FAULTS[fault])
    else:
        lane.notes_file.write_text(WRITER_NOTES.replace("## Status\nPENDING-RELEASE\n\n", ""), encoding="utf-8")
        _git(lane, "commit", "-q", "-a", "-m", "docs: notes without a status")
    refs = _git(lane, "for-each-ref")

    result = run_ship_policy(tmp_path, lane, before=stub)

    assert result.returncode == 1, result.stdout
    halt = lane.halt_file.read_text(encoding="utf-8").splitlines()
    assert "# halt-trigger: 9" in halt
    (reason,) = [line for line in halt if line.startswith("# halt-reason: ")]
    key = reason.removeprefix("# halt-reason: ")
    assert key in result.stderr
    state = (lane.project_root / "release-state.md").read_text(encoding="utf-8")
    assert key in state.partition("## HALT Event")[2]
    (entry,) = list_open(OpsContext(lane.root), PROJECT)
    assert key in entry.question
    assert _git(lane, "for-each-ref") == refs


@pytest.mark.rule("REL-07")
def test_the_stamped_notes_list_a_known_issue_bug_once_and_the_other_unfixed_bug_as_skipped(
    tmp_path,
):
    lane = build_lane(tmp_path, "known-issue", "matrix", writer_notes=True)
    (lane.project_root / "bugs" / "BUG-0091-fixture.md").write_text(
        "# BUG-0091-fixture\n\n## Status\nopen\n\n## Symptom\nThe clock is an hour slow.\n\n## Severity\nlow\n",
        encoding="utf-8",
    )
    report = _report_path(lane)
    report.write_text(
        report.read_text(encoding="utf-8")
        + "\n### Finding 2: Clock\n\n**Category:** bug\n**Fix Effort:** small\n**Systemic Risk:** low\n"
        "**Regression:** no\n**Integrity:** none\n**Filed As:** BUG-0091\n",
        encoding="utf-8",
    )

    result = run_ship_policy(tmp_path, lane, _PRINT_STATUS)

    assert _shipped_as(result, lane) == "KNOWN-ISSUE"
    notes = lane.notes_file.read_text(encoding="utf-8")
    known, skipped = section(notes, "Known Issues"), section(notes, "Bugs Skipped")
    assert "legend is misaligned" in known
    assert "legend is misaligned" not in skipped
    assert "clock is an hour slow" in skipped


@pytest.mark.rule("SHIP-04", "REL-07")
def test_a_known_issue_is_written_into_notes_that_already_carry_the_decided_status(tmp_path):
    lane = build_lane(tmp_path, "known-issue", "matrix", writer_notes=True)
    lane.notes_file.write_text(WRITER_NOTES.replace("PENDING-RELEASE", "KNOWN-ISSUE"), encoding="utf-8")
    _git(lane, "commit", "-q", "-a", "-m", "docs: a status set by hand")

    assert _shipped_as(run_ship_policy(tmp_path, lane, _PRINT_STATUS), lane) == "KNOWN-ISSUE"

    shipped = _git(lane, "show", f"{RC_BRANCH}:release-notes/{VERSION}.md")
    assert section(shipped, "Status") == "KNOWN-ISSUE"
    assert "legend is misaligned" in section(shipped, "Known Issues")


@pytest.mark.rule("SHIP-05")
def test_a_rerun_while_the_requeued_verification_is_open_ships_nothing(tmp_path):
    lane = build_lane(tmp_path, "pass", "matrix", writer_notes=True)
    status = lane.project_root / "tasks" / TESTER_TASK / "status.md"
    status.write_text("# Status\n\n## State\nWORKING\n", encoding="utf-8")
    record_requeue(
        lane.project_root,
        VERSION,
        TESTER_TASK,
        case=CASE_TESTER_BLOCKED,
        cause="the suite runner could not start",
        requeued_by="cm-release",
        now="2026-01-15T12:00:00Z",
    )
    notes, refs = lane.notes_file.read_bytes(), _git(lane, "for-each-ref")

    result = run_ship_policy(tmp_path, lane, _PRINT_STATUS)

    assert _shipped_as(result, lane) == ""
    assert lane.notes_file.read_bytes() == notes
    assert _git(lane, "for-each-ref") == refs


@pytest.mark.rule("REL-04", "SHIP-11")
@pytest.mark.parametrize("strict", [False, True], ids=["default-warns", "strict-halts"])
def test_a_stray_path_on_the_rc_is_named_and_halts_only_in_strict_mode(tmp_path, strict):
    lane = build_lane(tmp_path, "pass", "matrix")
    stray = "artifacts/left-behind.txt"
    ThrowawayRepo(lane.repo, lane.repo).commit(stray, "scratch output\n", "a stray file")
    before = "export CM_SQUASH_STRICT_POLLUTION_GUARD=true" if strict else ""

    result = run_ship_policy(tmp_path, lane, before=before)

    assert stray in result.stderr
    assert result.returncode == (1 if strict else 0), result.stderr
    assert lane.halt_file.exists() == strict
    assert len(list_open(OpsContext(lane.root), PROJECT)) == (1 if strict else 0)


@pytest.mark.rule("REL-04")
def test_the_releases_own_notes_are_no_stray_path_in_strict_mode(tmp_path):
    lane = build_lane(tmp_path, "pass", "matrix", writer_notes=True)
    ThrowawayRepo(lane.repo, lane.repo).commit("release-notes/v1.0.0.md", "# Notes\n\nCorrected.\n", "older notes")

    result = run_ship_policy(tmp_path, lane, before="export CM_SQUASH_STRICT_POLLUTION_GUARD=true")

    assert result.returncode == 0, result.stderr
    assert "no stray paths detected" in result.stdout
    assert not lane.halt_file.exists()


@pytest.mark.rule("REL-04")
def test_a_version_named_requirements_file_at_the_repo_root_is_still_stray_beside_the_notes(tmp_path):
    lane = build_lane(tmp_path, "pass", "matrix", writer_notes=True)
    stray = "v1.5.0-next-step.md"
    ThrowawayRepo(lane.repo, lane.repo).commit(stray, "# Next step\n", "a misplaced requirements file")

    result = run_ship_policy(tmp_path, lane, before="export CM_SQUASH_STRICT_POLLUTION_GUARD=true")

    named = [line for line in result.stderr.splitlines() if "POLLUTION-GUARD WARN:" in line]
    assert len(named) == 1 and stray in named[0], result.stderr
    assert result.returncode == 1, result.stderr
    assert lane.halt_file.exists()
