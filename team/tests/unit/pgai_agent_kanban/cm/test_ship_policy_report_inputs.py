"""Tests of pgai_agent_kanban/cm/ship_policy_report_inputs.py: finding the TESTER task of the RC."""

from __future__ import annotations

import pathlib

import pytest
from pgai_agent_kanban.archive.apply import archive_deleted_task
from pgai_agent_kanban.cm import ship_policy_report_inputs as inputs
from pgai_agent_kanban.cm.ship_policy_report_inputs import (
    finding_dimensions,
    report_values,
)
from pgai_agent_kanban.reports.tester_report import parse_report_text

RC = "v1.4.0"


def _tester_task(
    tasks: pathlib.Path,
    task_id: str,
    *,
    state: str = "DONE",
    role: str = "TESTER",
    version: str = RC,
    extra: bytes = b"",
) -> pathlib.Path:
    """A task folder with its README, status and report; *extra* ends the README."""
    folder = tasks / task_id
    (folder / "artifacts").mkdir(parents=True)
    readme = f"# Task\n\n## Role\n{role}\n\n## Release Version\n{version}\n\n## Goal\n"
    (folder / "README.md").write_bytes(readme.encode() + extra)
    (folder / "status.md").write_text(f"# Status\n\n## State\n{state}\n", encoding="utf-8")
    if state == "DONE":
        (folder / "artifacts" / "report.md").write_text("# Report\n", encoding="utf-8")
    return folder


def _release_state(tmp_path: pathlib.Path, opened_at: str, opened_by: str) -> str:
    path = tmp_path / "release-state.md"
    path.write_text(
        f"# Release State\n\n## Active RC\n{RC}\n\n## RC Opened At\n{opened_at}\n\n## RC Opened By Task\n{opened_by}\n",
        encoding="utf-8",
    )
    return str(path)


@pytest.mark.rule("SHIP-07")
@pytest.mark.parametrize(
    ("role", "version"),
    [
        ("**TESTER**", RC),
        ("`tester`", RC),
        ("TESTER (verification)", RC),
        ("TESTER", "**v1.4.0**"),
        ("TESTER", "`V1.4.0` (this release)"),
        ("TESTER", "1.4.0"),
    ],
)
def test_a_decorated_role_or_version_still_finds_the_task(tmp_path: pathlib.Path, role: str, version: str):
    task = _tester_task(tmp_path / "tasks", "TESTER-20260110-002-verify", role=role, version=version)
    assert inputs.tester_task_lookup(str(tmp_path / "tasks"), RC).task_dir == str(task)


@pytest.mark.rule("SHIP-07")
def test_a_task_of_another_role_or_version_is_not_the_tester_task(
    tmp_path: pathlib.Path,
):
    tasks = tmp_path / "tasks"
    _tester_task(tasks, "CODER-20260110-002-build", role="CODER")
    _tester_task(tasks, "TESTER-20260110-003-verify", version="v1.4.1")
    _tester_task(tasks, "TESTER-20260110-004-verify", version="v1.4.10")
    assert not inputs.tester_task_lookup(str(tasks), RC).found


@pytest.mark.rule("SHIP-07")
@pytest.mark.parametrize(
    ("version", "found", "note"),
    [
        pytest.param("ai_v1.4.0", True, "'ai_v1.4.0' in {readme} matched v1.4.0 only after normalization", id="prefix"),
        pytest.param("ai_v1.4.1", False, None, id="prefix-of-another-version"),
        pytest.param("TBD", False, "'TBD' in {readme} is not version-shaped", id="no-version"),
        pytest.param("none", False, None, id="none"),
    ],
)
def test_a_release_version_is_read_with_its_branch_prefix_taken_off(tmp_path: pathlib.Path, version, found, note):
    task = _tester_task(tmp_path / "tasks", "TESTER-20260110-002-verify", version=version)

    lookup = inputs.tester_task_lookup(str(tmp_path / "tasks"), RC)

    assert lookup.task_dir == (str(task) if found else None)
    expected = [] if note is None else [f"Release Version {note.format(readme=task / 'README.md')}"]
    assert len(lookup.notes) == len(expected)
    assert all(part in written for part, written in zip(expected, lookup.notes))


@pytest.mark.rule("SHIP-07")
@pytest.mark.parametrize(
    "canceled",
    ["TESTER-20260108-002-verify", "TESTER-20260110-002-verify"],
    ids=["canceled on an earlier day", "canceled the same day"],
)
def test_the_report_of_a_canceled_cut_does_not_decide_for_the_current_one(tmp_path: pathlib.Path, canceled: str):
    tasks = tmp_path / "tasks"
    _tester_task(tasks, canceled, state="DONE")
    current = _tester_task(tasks, "TESTER-20260110-006-verify", state="BACKLOG")
    release_state = _release_state(tmp_path, "2026-01-10T09:00:00+00:00", "CM-20260110-005-open-rc")

    found = inputs.tester_task_lookup(str(tasks), RC, release_state)

    assert (found.task_dir, found.state) == (str(current), "BACKLOG")
    assert "tester_report_path=" in inputs.lookup_lines(found)


@pytest.mark.rule("SHIP-07")
@pytest.mark.parametrize("damaged", ["the task's own README", "another task's README"])
def test_a_bad_byte_in_a_readme_does_not_hide_the_task(tmp_path: pathlib.Path, damaged: str):
    tasks = tmp_path / "tasks"
    own = damaged == "the task's own README"
    _tester_task(
        tasks,
        "CODER-20260110-001-build",
        role="CODER",
        extra=b"" if own else b"caf\xe9 \xff\n",
    )
    task = _tester_task(tasks, "TESTER-20260110-002-verify", extra=b"caf\xe9 \xff\n" if own else b"")
    assert inputs.tester_task_lookup(str(tasks), RC).task_dir == str(task)


def _project_tasks(tmp_path: pathlib.Path) -> pathlib.Path:
    """A live tasks folder of the shape the archive sits beside: ``<root>/projects/<project>/tasks``."""
    tasks = tmp_path / "kanban" / "projects" / "demo" / "tasks"
    tasks.mkdir(parents=True)
    return tasks


def _delete(task: pathlib.Path) -> pathlib.Path:
    """Move *task* to its project's archive as ``delete.sh`` does; return the archived folder."""
    root = task.parents[3]
    archive_deleted_task("demo", task, kanban_root=root, log=lambda _line: None)
    return root / "archive" / "demo" / "tasks" / task.name


@pytest.mark.rule("SHIP-07")
@pytest.mark.parametrize("state", ["DONE", "WONT-DO"])
def test_a_deleted_tester_task_is_found_in_the_archive_with_its_report(tmp_path: pathlib.Path, state: str):
    tasks = _project_tasks(tmp_path)
    archived = _delete(_tester_task(tasks, "TESTER-20260110-002-verify", state=state))

    found = inputs.tester_task_lookup(str(tasks), RC)

    assert (found.task_dir, found.state) == (str(archived), state)
    report = archived / "artifacts" / "report.md"
    assert f"tester_report_path={report if state == 'DONE' else ''}" in inputs.lookup_lines(found)


@pytest.mark.rule("SHIP-07")
def test_a_version_with_no_tester_task_live_or_archived_has_none(tmp_path: pathlib.Path):
    tasks = _project_tasks(tmp_path)
    _delete(_tester_task(tasks, "TESTER-20260110-002-verify", version="v1.3.0"))
    _delete(_tester_task(tasks, "CODER-20260110-003-build", role="CODER"))

    assert not inputs.tester_task_lookup(str(tasks), RC).found


@pytest.mark.rule("SHIP-07")
def test_a_task_that_is_live_is_read_from_its_live_folder_when_the_archive_holds_one_of_its_id(tmp_path):
    tasks = _project_tasks(tmp_path)
    task_id = "TESTER-20260110-002-verify"
    _delete(_tester_task(tasks, task_id, state="DONE"))
    live = _tester_task(tasks, task_id, state="WORKING")  # restored and run again

    found = inputs.tester_task_lookup(str(tasks), RC)

    assert (found.task_dir, found.state) == (str(live), "WORKING")


@pytest.mark.rule("SHIP-07")
def test_the_deleted_tester_task_of_a_canceled_cut_decides_only_when_the_new_cut_has_none(tmp_path):
    tasks = _project_tasks(tmp_path)
    earlier = _delete(_tester_task(tasks, "TESTER-20260108-002-verify", state="DONE"))
    release_state = _release_state(tmp_path, "2026-01-10T09:00:00+00:00", "CM-20260110-005-open-rc")

    alone = inputs.tester_task_lookup(str(tasks), RC, release_state)
    assert alone.task_dir == str(earlier)
    assert any("choosing among the earlier one(s): TESTER-20260108-002-verify" in note for note in alone.notes)

    current = _tester_task(tasks, "TESTER-20260110-006-verify", state="BACKLOG")
    assert inputs.tester_task_lookup(str(tasks), RC, release_state).task_dir == str(current)


def _finding(number: int, *fields: str) -> str:
    return f"### Finding {number}: Something\n\n" + "\n".join(fields) + "\n\n"


@pytest.mark.rule("SHIP-02")
@pytest.mark.parametrize(
    ("text", "key", "token"),
    [
        pytest.param(
            "## Recommendation\n**SHIP-WITH-SERIOUS-CONCERNS**\n",
            "recommendation",
            "ship-with-serious-concerns",
            id="bold",
        ),
        pytest.param(
            "## Recommendation\n`SHIP-WITH-CONCERNS`\n",
            "recommendation",
            "ship-with-concerns",
            id="backticks",
        ),
        pytest.param(
            "## Recommendation\nDecision: PASS\n",
            "recommendation",
            "pass",
            id="label-prefix",
        ),
        pytest.param("## Recommendation\nPass\n", "recommendation", "pass", id="letter-case"),
        pytest.param(
            "## Recommendation\n\n<!-- Allowed values: PASS |\nSHIP-WITH-CONCERNS -->\n\nSHIP-WITH-CONCERNS\n",
            "recommendation",
            "ship-with-concerns",
            id="template-comment",
        ),
        pytest.param(
            "**Recommendation: pass**\n",
            "recommendation",
            "pass",
            id="written-as-a-field-line",
        ),
        pytest.param(
            "## Systemic Risk\nHigh — dashboard breaks\n",
            "systemic_risk",
            "high",
            id="trailing-annotation",
        ),
        pytest.param(
            _finding(1, "**Fix Effort:** `Large` (spans several releases)"),
            "has_large_fix_effort",
            "yes",
            id="fix-effort-of-a-finding",
        ),
    ],
)
def test_a_report_value_is_reduced_to_its_matrix_token(text, key, token):
    assert report_values(parse_report_text(f"# Report\n\n{text}"))[key] == token


@pytest.mark.rule("SHIP-04")
def test_a_high_risk_finding_that_does_not_say_reads_as_unknown_but_never_as_a_large_fix():
    report = parse_report_text(_finding(1, "**Systemic Risk:** high"))
    assert finding_dimensions(report) == ("unknown", "unknown")
    assert report_values(report)["has_large_fix_effort"] == "no"


@pytest.mark.rule("SHIP-04")
def test_only_high_risk_findings_say_what_the_release_did():
    text = _finding(1, "**Systemic Risk:** high", "**Regression:** no", "**Integrity:** none")
    text += _finding(2, "**Systemic Risk:** low", "**Regression:** yes", "**Integrity:** breakage")
    assert finding_dimensions(parse_report_text(text)) == ("no", "none")


@pytest.mark.rule("SHIP-04")
@pytest.mark.parametrize(
    ("second", "expected"),
    [
        pytest.param("**Integrity:** none", ("unknown", "none"), id="no-regression-value"),
        pytest.param("**Regression:** no", ("no", "unknown"), id="no-integrity-value"),
    ],
)
def test_a_cleared_finding_does_not_speak_for_a_high_risk_finding_that_does_not_say(second, expected):
    cleared = _finding(1, "**Systemic Risk:** high", "**Regression:** no", "**Integrity:** none")
    silent = _finding(2, "**Systemic Risk:** high", second)
    assert finding_dimensions(parse_report_text(cleared + silent)) == expected
    assert finding_dimensions(parse_report_text(silent + cleared)) == expected


@pytest.mark.rule("SHIP-04")
@pytest.mark.parametrize(
    ("findings", "expected"),
    [
        pytest.param(
            [("**Regression:** no", "**Integrity:** none")] * 3,
            ("no", "none"),
            id="every-finding-cleared",
        ),
        pytest.param(
            [("**Regression:** yes", "**Integrity:** breakage"), ()],
            ("yes", "breakage"),
            id="stated-worst-then-silent",
        ),
        pytest.param(
            [(), ("**Regression:** yes", "**Integrity:** destructive")],
            ("yes", "destructive"),
            id="silent-then-stated-worst",
        ),
        pytest.param(
            [("**Regression:** no", "**Integrity:** none"), ("**Regression:** maybe", "**Integrity:** none")],
            ("unknown", "none"),
            id="unrecognised-value-last",
        ),
        pytest.param(
            [("**Regression:** maybe", "**Integrity:** none"), ("**Regression:** no", "**Integrity:** none")],
            ("unknown", "none"),
            id="unrecognised-value-first",
        ),
    ],
)
def test_the_merge_over_high_risk_findings_ranks_an_unsaid_value_between_cleared_and_worst(findings, expected):
    text = "".join(_finding(n, "**Systemic Risk:** high", *fields) for n, fields in enumerate(findings, 1))
    assert finding_dimensions(parse_report_text(text)) == expected


@pytest.mark.rule("SHIP-04")
def test_a_low_risk_finding_that_does_not_say_leaves_a_cleared_high_risk_finding_cleared():
    text = _finding(1, "**Systemic Risk:** high", "**Regression:** no", "**Integrity:** none")
    text += _finding(2, "**Systemic Risk:** low", "**Integrity:** none")
    assert finding_dimensions(parse_report_text(text)) == ("no", "none")


@pytest.mark.rule("SHIP-07")
def test_the_task_of_a_canceled_cut_does_not_decide_for_a_cut_opened_by_hand(tmp_path: pathlib.Path):
    tasks = tmp_path / "tasks"
    _tester_task(tasks, "TESTER-20260108-002-verify", state="DONE")
    current = _tester_task(tasks, "TESTER-20260110-006-verify", state="BACKLOG")
    release_state = _release_state(tmp_path, "2026-01-10T09:00:00+00:00", "none")

    assert inputs.tester_task_lookup(str(tasks), RC, release_state).task_dir == str(current)


@pytest.mark.rule("SHIP-02")
@pytest.mark.parametrize("line", ["**None** — nothing found", "Rating: `none`"], ids=["annotation", "label-prefix"])
def test_a_decorated_none_is_read_as_no_systemic_risk(line: str):
    assert report_values(parse_report_text(f"# Report\n\n## Systemic Risk\n{line}\n"))["systemic_risk"] == "none"


@pytest.mark.rule("SHIP-04")
@pytest.mark.parametrize("worst_first", [True, False], ids=["worst-first", "worst-last"])
def test_the_worst_of_several_high_risk_findings_decides(worst_first: bool):
    worst = ("**Systemic Risk:** high", "**Regression:** yes", "**Integrity:** breakage")
    clear = ("**Systemic Risk:** high", "**Regression:** no", "**Integrity:** none")
    first, second = (worst, clear) if worst_first else (clear, worst)
    assert finding_dimensions(parse_report_text(_finding(1, *first) + _finding(2, *second))) == ("yes", "breakage")


@pytest.mark.rule("SHIP-04")
def test_a_finding_nested_in_another_is_read_with_its_own_values():
    text = (
        _finding(1, "**Systemic Risk:** low", "**Fix Effort:** small")
        + "#"
        + _finding(
            2, "**Systemic Risk:** high", "**Regression:** yes", "**Integrity:** breakage", "**Fix Effort:** large"
        )
    )
    report = parse_report_text(text)
    assert finding_dimensions(report) == ("yes", "breakage")
    assert report_values(report)["has_large_fix_effort"] == "yes"
