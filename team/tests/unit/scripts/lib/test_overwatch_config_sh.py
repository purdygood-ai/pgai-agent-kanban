"""Tests of ``scripts/lib/overwatch_config.sh``: how an OVERWATCH check files a bug."""

from __future__ import annotations

import datetime
import pathlib
import re

import pytest

from pgai_agent_kanban.discovery.items import bug_ages, bug_filed_date, bug_severity
from pgai_agent_kanban.lib.defer_posture import severity_rank
from pgai_agent_kanban.task_status import read_section
from tests.fixtures.recording_shims import RecordingShims
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import run_bash

PROJECT = "project-a"
_TEAM = pathlib.Path(__file__).resolve().parents[4]


def _files(folder: pathlib.Path) -> dict[pathlib.Path, bytes]:
    """Every file under *folder* and its bytes."""
    return {path: path.read_bytes() for path in folder.rglob("*") if path.is_file()}


@pytest.mark.rule("OVW-08")
@pytest.mark.parametrize("intake_exit", [0, 1], ids=["intake takes it", "intake fails"])
def test_a_check_hands_its_bug_to_intake_and_writes_no_bug_file_itself(
    two_project_root: pathlib.Path, tmp_path: pathlib.Path, recording_shims: RecordingShims, intake_exit: int
) -> None:
    bugs = two_project_root / "projects" / PROJECT / "bugs"
    bugs.mkdir(exist_ok=True)
    # The library finds intake.sh beside its own folder, so that folder is a link in a tree of the test's own.
    scripts = tmp_path / "team/scripts"
    scripts.mkdir(parents=True)
    (scripts / "lib").symlink_to(_TEAM / "scripts/lib")
    (scripts.parent / "pgai_agent_kanban").symlink_to(_TEAM / "pgai_agent_kanban")
    # The stand-in keeps what it was handed, because the draft is gone when the call returns.
    handed_over = tmp_path / "handed-over.md"
    deposited = bugs / "BUG-0007-litter-detected.md"
    intake = recording_shims.add(
        "intake.sh",
        at=scripts / "intake.sh",
        body=f"cp \"${{@: -1}}\" '{handed_over}'\necho 'intake: deposited {deposited}'\nexit {intake_exit}",
    )
    before = _files(two_project_root)

    result = run_bash(
        tmp_path,
        f"source '{scripts}/lib/overwatch_config.sh'\n"
        f"overwatch_deposit_bug check-litter {PROJECT} litter-detected 'Litter detected'",
        stdin="## Status\nopen\n\n## Evidence\nthree stray files\n",
        base_env=build_scrubbed_env(
            home_dir=tmp_path,
            extra_env={
                "PGAI_AGENT_KANBAN_ROOT_PATH": str(two_project_root),
                "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp"),
            },
        ),
    )

    [[*options, draft]] = intake.calls
    assert options == ["--project", PROJECT]
    assert not pathlib.Path(draft).is_relative_to(two_project_root)
    report = handed_over.read_text(encoding="utf-8")
    assert "Litter detected" in report.splitlines()[0]
    assert report.endswith("## Status\nopen\n\n## Evidence\nthree stray files\n")
    # The stand-in wrote nothing either, so any new file would be the function's own.
    assert _files(two_project_root) == before
    assert (result.returncode == 0, result.stdout.strip()) == (
        (True, str(deposited)) if intake_exit == 0 else (False, "")
    ), result.stderr


# ---------------------------------------------------------------------------
# The text a filed bug carries: its severity line and its date line.
# ---------------------------------------------------------------------------

_TASK = "CODER-20260101-001-example"
_DEPOSIT_CALL = re.compile(r"\boverwatch_deposit_bug\s")
_FUNCTION_START = re.compile(r"^\s*([A-Za-z_][\w-]*)\s*\(\)\s*\{")


@pytest.fixture
def filing_tree(tmp_path: pathlib.Path, recording_shims: RecordingShims) -> pathlib.Path:
    """A team/ tree of the test's own over the real scripts/lib; its intake.sh keeps each draft in $DRAFTS and refuses it."""
    team = tmp_path / "team"
    scripts = team / "scripts"
    scripts.mkdir(parents=True)
    (scripts / "lib").symlink_to(_TEAM / "scripts/lib")
    (team / "pgai_agent_kanban").symlink_to(_TEAM / "pgai_agent_kanban")
    recording_shims.add("intake.sh", at=scripts / "intake.sh", body='cp "${@: -1}" "$DRAFTS/"\nexit 1')
    return team


def _drafts_of(
    tmp_path: pathlib.Path, team: pathlib.Path, root: pathlib.Path, name: str, script: str, stdin: str | None = None
) -> list[pathlib.Path]:
    """Run *script* in *team* against kanban root *root*; the drafts intake was handed, in name order."""
    drafts = tmp_path / "drafts" / name
    drafts.mkdir(parents=True)
    run_bash(
        tmp_path,
        script,
        stdin=stdin,
        cwd=team,
        base_env=build_scrubbed_env(
            home_dir=tmp_path,
            extra_env={
                "KANBAN_ROOT": str(root),
                "PGAI_AGENT_KANBAN_ROOT_PATH": str(root),
                "OVERWATCH_PROJECT": PROJECT,
                "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp"),
                "DRAFTS": str(drafts),
            },
        ),
    )
    return sorted(drafts.iterdir())


def _deposit_callers() -> set[tuple[str, str]]:
    """Every (script, function) under scripts/ that calls overwatch_deposit_bug, read from the tree."""
    callers: set[tuple[str, str]] = set()
    for path in sorted((_TEAM / "scripts").rglob("*.sh")):
        function = ""
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            if started := _FUNCTION_START.match(line):
                function = started.group(1)
            if line.lstrip().startswith("#") or function == "overwatch_deposit_bug":
                continue
            if _DEPOSIT_CALL.search(line):
                callers.add((str(path.relative_to(_TEAM)), function))
    return callers


def _caller_cases(root: pathlib.Path, tmp_path: pathlib.Path) -> dict[tuple[str, str], tuple[str, str]]:
    """Each caller of overwatch_deposit_bug: a script that makes it file its bug, and the rating that bug carries."""
    project = root / "projects" / PROJECT
    checks = "scripts/lib/overwatch-checks"
    protocol = "source scripts/lib/overwatch_protocol.sh"
    pm_task = project / "tasks" / "PM-20260101-001-decompose-readme"
    pm_task.mkdir(parents=True)
    (pm_task / "status.md").write_text("# Status\n\n## State\nBACKLOG\n", encoding="utf-8")
    priority = project / "priority"
    priority.mkdir(exist_ok=True)
    report = priority / "v1.2.3-lost-report.md"
    report.write_text("# Lost report\n\n## Symptom\nIt broke.\n\n## Root Cause\nA typo.\n", encoding="utf-8")
    note = priority / "v1.2.3-note.md"
    note.write_text("A note.\n", encoding="utf-8")
    return {
        (f"{checks}/check-empty-files.sh", "_cef_file_bug"): (
            f"source {checks}/check-empty-files.sh\n"
            f"_cef_file_bug {PROJECT} {project}/bugs {project}/bugs/BUG-0001-left-empty.md",
            "low",
        ),
        (f"{checks}/check-readme-bundled.sh", "_crb_do_remediate"): (
            f"{protocol}; source {checks}/check-readme-bundled.sh\n"
            f"_CRB_TASK_ID={pm_task.name} _CRB_TASK_DIR={pm_task} _CRB_BAD_INPUT=requirements/README.md "
            f"_CRB_PROJECT={PROJECT} _crb_do_remediate",
            "medium",
        ),
        (f"{checks}/check-stale-worktrees.sh", "_csw_file_bug"): (
            f"source {checks}/check-stale-worktrees.sh\n"
            f"_csw_file_bug {PROJECT} {_TASK} {tmp_path}/worktree 'unmerged commits'",
            "medium",
        ),
        (f"{checks}/check-tester-orphan-files.sh", "_ctof_do_handle_bug_shaped"): (
            f"{protocol}; source {checks}/check-tester-orphan-files.sh\n"
            f"_CTOF_SRC_FILE={report} _CTOF_PROJECT={PROJECT} _CTOF_SLUG=lost-report _ctof_do_handle_bug_shaped",
            "medium",
        ),
        (f"{checks}/check-tester-orphan-files.sh", "_ctof_do_handle_not_bug_shaped"): (
            f"{protocol}; source {checks}/check-tester-orphan-files.sh\n"
            f"_CTOF_SRC_FILE={note} _CTOF_PROJECT={PROJECT} _ctof_do_handle_not_bug_shaped",
            "low",
        ),
        (f"{checks}/check-transient-api-error.sh", "_ctae_file_bug"): (
            f"source {checks}/check-transient-api-error.sh\n"
            f"_ctae_file_bug {PROJECT} ceiling {_TASK} 'retry ceiling reached'\n"
            f"_ctae_file_bug {PROJECT} worktree {_TASK} 'worktree carries commits'",
            "medium",
        ),
        (f"{checks}/check-orphan-rc-branches.sh", "_corb_report_unresolved"): (
            f"source {checks}/check-orphan-rc-branches.sh\n"
            f"_corb_report_unresolved {project} {tmp_path}/no-tree ai_rc/v1.2.3 ai_v1.2.3 'the tag lacks the work'",
            "low",
        ),
        ("scripts/lib/cm/release_verification_retry.sh", "_cm_verification_inbox_failure_bug"): (
            "source scripts/lib/cm/release_verification_retry.sh\n"
            f"PROJECT_NAME={PROJECT} ACTIVE_RC=v1.2.3 _TESTER_TASK_ID=TESTER-20260101-002-verify "
            "_cm_verification_inbox_failure_bug 'the disk is full' 'echo by hand'",
            "medium",
        ),
    }


@pytest.mark.rule("OVW-27")
def test_every_caller_files_its_bug_with_a_known_severity_and_a_date(
    two_project_root: pathlib.Path, tmp_path: pathlib.Path, filing_tree: pathlib.Path
) -> None:
    (two_project_root / "projects" / PROJECT / "bugs").mkdir(exist_ok=True)
    cases = _caller_cases(two_project_root, tmp_path)
    assert _deposit_callers() == set(cases), "a caller of overwatch_deposit_bug with no case here files an unrated bug"

    failures = []
    for (script_path, function), (script, rating) in cases.items():
        drafts = _drafts_of(tmp_path, filing_tree, two_project_root, function, script)
        if not drafts:
            failures.append(f"{script_path}::{function} handed intake no draft")
        for draft in drafts:
            found = bug_severity(str(draft))
            if found != rating or severity_rank(found) is None or bug_filed_date(str(draft))[0] is None:
                failures.append(f"{script_path}::{function} filed severity {found!r}, date {bug_filed_date(str(draft))}")
            text = draft.read_text(encoding="utf-8")
            if text.find("**Severity:**") > text.find("## Status") >= 0:
                failures.append(f"{script_path}::{function} wrote its severity line below ## Status")
            if function == "_crb_do_remediate" and (read_section(text, "Severity") or not read_section(text, "Impact")):
                failures.append(f"{script_path}::{function} kept its reasoning outside ## Impact")
    assert failures == []


_REPORT_BODY = "# Lost report\n\n## Symptom\nIt broke.\n\n## Root Cause\nA typo.\n"


@pytest.mark.rule("OVW-27")
@pytest.mark.parametrize(
    ("rating_text", "filed", "own_line"),
    [
        pytest.param("", "medium", False, id="no-rating"),
        pytest.param("\n## Severity\n\nhigh — loses data\n", "high", False, id="severity-section"),
        pytest.param("**Severity:** (critical / high / medium / low)\n\n", "medium", False, id="placeholder-header"),
        pytest.param("**Severity:** low\n\n", "low", True, id="own-header"),
    ],
)
def test_a_misplaced_bug_report_is_filed_with_its_own_rating_else_medium(
    two_project_root: pathlib.Path, tmp_path: pathlib.Path, filing_tree: pathlib.Path, rating_text, filed, own_line
) -> None:
    priority = two_project_root / "projects" / PROJECT / "priority"
    priority.mkdir(exist_ok=True)
    original = rating_text + _REPORT_BODY if rating_text.startswith("**") else _REPORT_BODY + rating_text
    report = priority / "v1.2.3-lost-report.md"
    report.write_text(original, encoding="utf-8")

    [draft] = _drafts_of(
        tmp_path,
        filing_tree,
        two_project_root,
        "orphan",
        "source scripts/lib/overwatch_protocol.sh; source scripts/lib/overwatch-checks/check-tester-orphan-files.sh\n"
        f"_CTOF_SRC_FILE={report} _CTOF_PROJECT={PROJECT} _CTOF_SLUG=lost-report _ctof_do_handle_bug_shaped",
    )

    text = draft.read_text(encoding="utf-8")
    assert bug_severity(str(draft)) == filed
    assert original.rstrip("\n") in text
    if own_line:
        assert text.count("**Severity:**") == 1


@pytest.mark.rule("OVW-27")
@pytest.mark.parametrize("own_date", ["", "**Date:** 2026-01-02\n"], ids=["no-date", "own-date"])
def test_a_filed_text_carries_one_date_line_today_s_when_it_has_none(
    two_project_root: pathlib.Path, tmp_path: pathlib.Path, filing_tree: pathlib.Path, own_date: str
) -> None:
    before = datetime.datetime.now(datetime.UTC).date()

    [draft] = _drafts_of(
        tmp_path,
        filing_tree,
        two_project_root,
        "dated",
        f"source scripts/lib/overwatch_config.sh\noverwatch_deposit_bug check-litter {PROJECT} litter-detected 'Litter'",
        stdin=f"{own_date}**Severity:** low\n\n## Status\nopen\n",
    )

    after = datetime.datetime.now(datetime.UTC).date()
    text = draft.read_text(encoding="utf-8")
    filed, _ = bug_filed_date(str(draft))
    assert text.count("**Date:**") == 1
    assert text.endswith(f"{own_date}**Severity:** low\n\n## Status\nopen\n")
    if own_date:
        assert filed == datetime.date(2026, 1, 2)
    else:
        assert before <= filed <= after
        # Four days on, the bug is older than a deferred_max_age_days of 3.
        [(_, age, _)] = bug_ages([str(draft)], today=filed + datetime.timedelta(days=4))
        assert age == 4 > 3
