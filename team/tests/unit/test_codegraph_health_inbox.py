"""
test_codegraph_health_inbox.py
==============================
Unit tests for pgai_agent_kanban.codegraph.health_inbox — the operator-inbox
step of the code-graph health check:

  - A ``degraded`` record opens one entry with source ``code-graph-health``
    naming the project, the failing probe and its reason, the repairs tried,
    a fixing command runnable as printed, and the ``enabled = false`` way out.
  - The same probe failing again while its entry is open opens nothing (even
    with a different reason); a different failing probe opens its own entry.
  - ``healthy``, ``repaired`` and ``not applicable`` close every open
    ``code-graph-health`` entry, answering an unanswered one
    ``healthy again at <checked_at>`` and keeping an operator's answer; an
    entry of any other source stays open, and no intake file changes.
  - With no open entry, those verdicts leave the inbox untouched: a missing
    file stays missing. ``build in progress`` and a ``degraded`` record
    written with repairs off change nothing.
  - The command line prints what changed and exits 0, or prints
    ``inbox not updated: <why>`` and exits 1 for a missing record, an
    unknown verdict or an inbox it cannot read.

Every record is built here as the health module writes it; the kanban root
is a throwaway directory under tmp_path. Nothing builds a graph.
"""

from __future__ import annotations

import json
import pathlib
import re
import shlex

import pytest

from pgai_agent_kanban.codegraph import health, health_inbox
from pgai_agent_kanban.ops.context import OpsContext
from pgai_agent_kanban.overwatch import inbox

_PROJECT = "demo"
_CHECKED_AT = "2026-11-11T03:00:00+00:00"


@pytest.fixture
def kanban(tmp_path, monkeypatch) -> pathlib.Path:
    root = tmp_path / "kanban"
    (root / "projects" / _PROJECT).mkdir(parents=True)
    monkeypatch.setenv("KANBAN_ROOT", str(root))
    monkeypatch.setenv("PGAI_AGENT_KANBAN_ROOT_PATH", str(root))
    monkeypatch.delenv("PGAI_PROJECT_ROOT", raising=False)
    return root


def _ctx(kanban: pathlib.Path) -> OpsContext:
    return OpsContext(kanban_root=kanban)


def _inbox_file(kanban: pathlib.Path) -> pathlib.Path:
    return kanban / "projects" / _PROJECT / inbox.INBOX_FILENAME


def _record(verdict: str, probe: str | None = None, reason: str = "", **rest) -> dict:
    """A health record in the shape health.HealthRecord.to_dict writes."""
    probes = []
    for name in health.PROBES:
        if probe is None:
            probes.append({"probe": name, "result": health.RESULT_OK, "reason": ""})
        elif name == probe:
            probes.append({"probe": name, "result": health.RESULT_FAILED, "reason": reason})
        else:
            probes.append({"probe": name, "result": health.RESULT_NOT_RUN, "reason": ""})
    record = {
        "project": _PROJECT,
        "root": "/srv/demo",
        "verdict": verdict,
        "failing_probe": probe,
        "reason": f"{probe}: {reason}" if probe else reason,
        "probes": probes,
        "repairs": [],
        "repair_allowed": True,
        "cold_build_seconds": 1.5,
        "box_seconds": 60,
        "orphans_swept": 0,
        "checked_at": _CHECKED_AT,
    }
    record.update(rest)
    return record


_REFRESH_FAILED = [
    {"repair": "refresh", "probe": "current", "outcome": "failed", "reason": "the build step exited 1", "seconds": 0.4}
]


def _degraded(probe: str = "current", reason: str = "the graph is at aaa and the dev tree at bbb", **rest) -> dict:
    return _record(health.VERDICT_DEGRADED, probe, reason, **rest)


def _ours(kanban: pathlib.Path) -> list[inbox.InboxEntry]:
    return [entry for entry in inbox.list_open(_ctx(kanban), _PROJECT) if entry.source == health_inbox.SOURCE]


# -- opening -------------------------------------------------------------------


def test_a_degraded_record_opens_one_entry_naming_the_probe_the_repairs_and_both_ways_out(kanban):
    change = health_inbox.reconcile(_PROJECT, _degraded(repairs=_REFRESH_FAILED))

    assert change == health_inbox.InboxChange(opened="INBOX-0001")
    assert change.line() == "inbox: opened INBOX-0001"
    (entry,) = inbox.list_open(_ctx(kanban), _PROJECT)
    assert entry.source == "code-graph-health"
    assert "project demo" in entry.question and "current probe" in entry.question
    assert "the graph is at aaa and the dev tree at bbb" in entry.meanwhile
    assert "refresh for current failed (the build step exited 1)" in entry.meanwhile
    verb = f"{kanban / 'scripts' / 'code-graph.sh'} --project demo"
    assert f"run {verb} refresh." in entry.how_to_answer
    project_cfg = kanban / "projects" / "demo" / "project.cfg"
    assert f"enabled = false under [codegraph] in {project_cfg}" in entry.how_to_answer


@pytest.mark.parametrize(
    ("probe", "rest", "expected"),
    [
        pytest.param("built", {}, "run {verb} rebuild.", id="built"),
        pytest.param("current", {}, "run {verb} refresh.", id="current"),
        pytest.param("answers", {}, "run {verb} rebuild.", id="answers"),
        pytest.param(
            "plugins", {}, "fix the project extractor plugin named above, then run {verb} rebuild.", id="plugins"
        ),
        pytest.param(
            "headroom",
            {},
            "raise [codegraph] dispatch_build_seconds in {kanban}/kanban.cfg (now 60), then run {verb} health.",
            id="headroom",
        ),
        pytest.param(
            "built",
            {"root": ""},
            "correct [project] dev_tree_path in {kanban}/projects/demo/project.cfg, then run {verb} health.",
            id="root-refused",
        ),
    ],
)
def test_the_fixing_command_suits_the_probe_and_is_runnable_as_printed(kanban, probe, rest, expected):
    fields = health_inbox.entry_fields(_PROJECT, _degraded(probe, "it fails", **rest))

    verb = f"{kanban}/scripts/code-graph.sh --project demo"
    assert expected.format(verb=verb, kanban=kanban) in fields["how_to_answer"]
    assert not re.search(r"<[A-Za-z_ -]+>", fields["how_to_answer"]), fields["how_to_answer"]
    command = re.search(r"run (.+?)\. Or turn", fields["how_to_answer"]).group(1)
    words = shlex.split(command)
    assert words[:3] == [str(kanban / "scripts" / "code-graph.sh"), "--project", "demo"], words


@pytest.mark.parametrize(
    ("failures", "named"),
    [
        pytest.param(
            "bar_raises (extract): RuntimeError: not finished (reading data/b.bar; 2 files left uncovered)",
            "plugin bar_raises ({plugins}/bar_raises.py)",
            id="one-plugin",
        ),
        pytest.param(
            "bad_import (import): ImportError: no module x; bar_raises (extract): RuntimeError: not finished",
            "plugins bad_import ({plugins}/bad_import.py) and bar_raises ({plugins}/bar_raises.py)",
            id="two-plugins",
        ),
    ],
)
def test_the_plugins_way_out_names_each_failing_plugin_and_its_file_then_the_rebuild(kanban, failures, named):
    reason = f"project extractor plugin failed: {failures}; so the graph is not built: the main language is unread"

    fields = health_inbox.entry_fields(_PROJECT, _degraded("plugins", reason))

    verb = f"{kanban}/scripts/code-graph.sh --project demo"
    named = named.format(plugins=kanban / "projects" / "demo" / "codegraph" / "extractors")
    expected = f"Either fix it: fix the project extractor {named}, then run {verb} rebuild."
    assert expected in fields["how_to_answer"], fields["how_to_answer"]
    project_cfg = kanban / "projects" / "demo" / "project.cfg"
    assert f"Or turn the graph off for this project: set enabled = false under [codegraph] in {project_cfg}." in (
        fields["how_to_answer"]
    )
    command = re.search(r"then run (.+?)\. Or turn", fields["how_to_answer"]).group(1)
    assert shlex.split(command) == [str(kanban / "scripts" / "code-graph.sh"), "--project", "demo", "rebuild"]


def test_a_record_with_no_repairs_says_none_were_tried(kanban):
    fields = health_inbox.entry_fields(_PROJECT, _degraded("headroom", "the last cold build took 48 s"))

    assert "The headroom probe found: the last cold build took 48 s. Repairs tried: none." in fields["meanwhile"]


def test_the_same_probe_failing_again_opens_no_second_entry_even_with_another_reason(kanban):
    health_inbox.reconcile(_PROJECT, _degraded(reason="the graph is at aaa and the dev tree at bbb"))
    before = _inbox_file(kanban).read_bytes()

    change = health_inbox.reconcile(_PROJECT, _degraded(reason="the graph is at aaa and the dev tree at ccc"))

    assert change == health_inbox.InboxChange(kept="INBOX-0001")
    assert change.line() == "inbox: INBOX-0001 still open"
    assert _inbox_file(kanban).read_bytes() == before


def test_a_different_failing_probe_opens_its_own_entry(kanban):
    health_inbox.reconcile(_PROJECT, _degraded("current"))

    change = health_inbox.reconcile(_PROJECT, _degraded("headroom", "the last cold build took 48 s"))

    assert change.opened == "INBOX-0002"
    assert [entry.entry_id for entry in _ours(kanban)] == ["INBOX-0001", "INBOX-0002"]


def test_a_degraded_record_written_with_repairs_off_opens_nothing(kanban):
    change = health_inbox.reconcile(_PROJECT, _degraded(repair_allowed=False))

    assert change == health_inbox.InboxChange() and change.line() == "-"
    assert not _inbox_file(kanban).exists()


# -- closing ---------------------------------------------------------------------


@pytest.mark.parametrize(
    "verdict", [health.VERDICT_HEALTHY, health.VERDICT_REPAIRED, health.VERDICT_NOT_APPLICABLE]
)
def test_a_healthy_again_verdict_answers_and_closes_every_open_entry_of_the_check(kanban, verdict):
    health_inbox.reconcile(_PROJECT, _degraded("current"))
    health_inbox.reconcile(_PROJECT, _degraded("headroom", "slow"))
    other = inbox.write_entry(
        _ctx(kanban), _PROJECT, source="rc:v1.2.3", question="Keep the RC?", meanwhile="Kept it.", how_to_answer="yes"
    )

    change = health_inbox.reconcile(_PROJECT, _record(verdict))

    assert change == health_inbox.InboxChange(closed=("INBOX-0001", "INBOX-0002"))
    assert change.line() == "inbox: closed INBOX-0001, INBOX-0002 (healthy again)"
    state = inbox.read_inbox(_ctx(kanban), _PROJECT)
    assert [entry.entry_id for entry in state.open] == [other.entry_id]
    assert [entry.entry_id for entry in state.done] == ["INBOX-0001", "INBOX-0002"]
    for entry in state.done:
        assert entry.answer == f"healthy again at {_CHECKED_AT}", entry
        assert entry.answered_at and entry.closed_at


def test_an_entry_the_operator_already_answered_keeps_that_answer_when_closed(kanban):
    opened = health_inbox.reconcile(_PROJECT, _degraded()).opened
    inbox.answer_entry(_ctx(kanban), _PROJECT, opened, "looking into the build step")

    health_inbox.reconcile(_PROJECT, _record(health.VERDICT_HEALTHY))

    (closed,) = inbox.read_inbox(_ctx(kanban), _PROJECT).done
    assert closed.answer == "looking into the build step"


def test_closing_changes_no_intake_file(kanban):
    bugs = kanban / "projects" / _PROJECT / "bugs"
    bugs.mkdir()
    bug = bugs / "BUG-0001-graph.md"
    bug.write_text("# BUG-0001\n\n## Status\nneeds-operator\n", encoding="utf-8")
    health_inbox.reconcile(_PROJECT, _degraded())

    health_inbox.reconcile(_PROJECT, _record(health.VERDICT_HEALTHY))

    assert bug.read_text(encoding="utf-8") == "# BUG-0001\n\n## Status\nneeds-operator\n"


@pytest.mark.parametrize(
    "verdict", [health.VERDICT_HEALTHY, health.VERDICT_REPAIRED, health.VERDICT_NOT_APPLICABLE]
)
def test_with_no_open_entry_a_healthy_verdict_creates_no_inbox_file(kanban, verdict):
    change = health_inbox.reconcile(_PROJECT, _record(verdict))

    assert change.line() == "-"
    assert not _inbox_file(kanban).exists()


def test_build_in_progress_leaves_an_open_entry_open(kanban):
    health_inbox.reconcile(_PROJECT, _degraded())
    before = _inbox_file(kanban).read_bytes()

    change = health_inbox.reconcile(_PROJECT, _record(health.VERDICT_BUILD_IN_PROGRESS))

    assert change.line() == "-"
    assert _inbox_file(kanban).read_bytes() == before


# -- command line ----------------------------------------------------------------


def _write_record(kanban: pathlib.Path, record: dict) -> None:
    path = health.record_path(_PROJECT, kanban_root=kanban)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(record), encoding="utf-8")


def test_the_command_line_reads_the_record_and_prints_what_changed(kanban, capsys):
    _write_record(kanban, _degraded())

    assert health_inbox.main(["--project", _PROJECT]) == 0
    assert capsys.readouterr().out == "inbox: opened INBOX-0001\n"

    _write_record(kanban, _record(health.VERDICT_HEALTHY))
    assert health_inbox.main(["--project", _PROJECT]) == 0
    assert capsys.readouterr().out == "inbox: closed INBOX-0001 (healthy again)\n"


@pytest.mark.parametrize(
    ("setup", "expected"),
    [
        pytest.param(lambda kanban: None, "inbox not updated: no health record at ", id="no-record"),
        pytest.param(
            lambda kanban: _write_record(kanban, _record("sideways")),
            "inbox not updated: the health record of project demo holds the verdict 'sideways'",
            id="unknown-verdict",
        ),
        pytest.param(
            lambda kanban: (_write_record(kanban, _degraded()), _inbox_file(kanban).mkdir()),
            "inbox not updated: inbox.",
            id="unreadable-inbox",
        ),
    ],
)
def test_the_command_line_names_why_the_inbox_was_not_updated_and_exits_1(kanban, capsys, setup, expected):
    setup(kanban)

    assert health_inbox.main(["--project", _PROJECT]) == 1
    out = capsys.readouterr().out
    assert out.startswith(expected) and out.count("\n") == 1, out
