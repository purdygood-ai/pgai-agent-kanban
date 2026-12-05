"""
test_close_marker.py
====================
pgai_agent_kanban.cm.close_marker keeps a release's close marker,
release-state/<version>.closing.

  - write starts a fresh marker holding the saved values, lists and the
    campaign file's text (null when there is none), with an empty finished
    list, replacing any earlier marker.
  - step-done adds a step once, in the order steps end, and merges values;
    save-bug-snapshot records Step 13c's snapshot.
  - shell prints bash assignments that restore every saved value, list and
    the snapshot exactly, newlines, tabs and quotes included.
  - campaign-content prints the saved campaign file text byte for byte, and
    nothing when the marker saved none.
  - Every write is atomic: a writer killed between writing its scratch file
    and renaming it leaves the previous complete marker, or none, and never
    a partial one; a write that fails leaves the previous marker unchanged.
  - The command line exits 3 for a missing marker, 1 for an unreadable one
    or a bad name (writing nothing), and remove is idempotent.
  - report-stranded writes one operator-inbox entry per marker naming the
    version and the steps not done, records it in the marker and writes
    nothing on a later call, even once the entry is closed; an entry it
    cannot write exits 1 with the marker unchanged.
"""

from __future__ import annotations

import json
import os
import pathlib
import signal
import subprocess
import sys

import pytest

from pgai_agent_kanban.cm import close_marker as cmk

_TEAM_DIR = pathlib.Path(__file__).resolve().parents[2]


def _marker(tmp_path: pathlib.Path) -> pathlib.Path:
    return cmk.marker_path(tmp_path / "project", "v1.4.0")


def _cli(*args: str) -> subprocess.CompletedProcess:
    env = dict(os.environ, PYTHONPATH=str(_TEAM_DIR))
    return subprocess.run(
        [sys.executable, "-m", "pgai_agent_kanban.cm.close_marker", *args],
        capture_output=True,
        text=True,
        env=env,
        cwd=_TEAM_DIR,
    )


def _write(marker: pathlib.Path, **kwargs) -> dict:
    return cmk.write_marker(marker, project="sample-lane", version="v1.4.0", release_tag="ai_v1.4.0", **kwargs)


def test_marker_path_is_the_versions_closing_file_in_release_state(tmp_path: pathlib.Path) -> None:
    assert _marker(tmp_path) == tmp_path / "project" / "release-state" / "v1.4.0.closing"
    assert not _marker(tmp_path).match("*.json")


def test_write_saves_values_lists_and_the_campaign_text(tmp_path: pathlib.Path) -> None:
    marker = _marker(tmp_path)
    campaign = tmp_path / "project" / "DEFER-LOW-BUGS"
    campaign.parent.mkdir(parents=True)
    campaign.write_text("until=v1.4.0\n", encoding="utf-8")
    _write(
        marker,
        values={"_SHIP_POSTURE": "always", "_TESTER_TASK_ID": "TESTER-1"},
        lists={"_CM_AUTO_SHIP_EVENTS": ["2026-01-01T00:00:00Z\t2\tkey\tBUG-0001"]},
        campaign_file=str(campaign),
    )
    data = json.loads(marker.read_text(encoding="utf-8"))
    assert data["format"] == cmk.FORMAT
    assert (data["project"], data["version"], data["release_tag"]) == ("sample-lane", "v1.4.0", "ai_v1.4.0")
    assert data["values"] == {"_SHIP_POSTURE": "always", "_TESTER_TASK_ID": "TESTER-1"}
    assert data["lists"] == {"_CM_AUTO_SHIP_EVENTS": ["2026-01-01T00:00:00Z\t2\tkey\tBUG-0001"]}
    assert data["campaign_spend"] == {"file": str(campaign), "content": "until=v1.4.0\n"}
    assert data["running_bug_snapshot"] is None
    assert data["finished_steps"] == []


def test_a_missing_campaign_file_is_saved_as_null(tmp_path: pathlib.Path) -> None:
    marker = _marker(tmp_path)
    _write(marker, campaign_file=str(tmp_path / "absent" / "DEFER-LOW-BUGS"))
    assert cmk.read_marker(marker)["campaign_spend"]["content"] is None


@pytest.mark.parametrize("text", ["until=v1.4.0\n", "until=v1.4.0\n\n# keep 'quotes' and\ttabs\n", ""])
def test_campaign_content_prints_the_saved_text_exactly(tmp_path: pathlib.Path, text: str) -> None:
    marker = _marker(tmp_path)
    campaign = tmp_path / "project" / "DEFER-LOW-BUGS"
    campaign.parent.mkdir(parents=True)
    campaign.write_text(text, encoding="utf-8")
    _write(marker, campaign_file=str(campaign))
    campaign.unlink()
    assert cmk.campaign_content(marker) == text
    result = _cli("campaign-content", str(marker))
    assert (result.returncode, result.stdout, result.stderr) == (0, text, "")


@pytest.mark.parametrize("campaign_file", [None, "absent"])
def test_campaign_content_prints_nothing_when_none_was_saved(tmp_path: pathlib.Path, campaign_file: str | None) -> None:
    marker = _marker(tmp_path)
    _write(marker, campaign_file=str(tmp_path / campaign_file / "DEFER-LOW-BUGS") if campaign_file else None)
    assert cmk.campaign_content(marker) is None
    result = _cli("campaign-content", str(marker))
    assert (result.returncode, result.stdout, result.stderr) == (0, "", "")


def test_write_replaces_an_earlier_marker_with_a_fresh_one(tmp_path: pathlib.Path) -> None:
    marker = _marker(tmp_path)
    _write(marker, values={"_SHIP_POSTURE": "matrix"})
    cmk.mark_step_done(marker, "tag-narration")
    cmk.save_bug_snapshot(marker, "/bugs", True, ["BUG-0001.md"])
    _write(marker, values={"_SHIP_POSTURE": "always"})
    data = cmk.read_marker(marker)
    assert data["finished_steps"] == [] and data["running_bug_snapshot"] is None
    assert data["values"] == {"_SHIP_POSTURE": "always"}


def test_steps_are_added_once_in_the_order_they_end_and_values_merge(tmp_path: pathlib.Path) -> None:
    marker = _marker(tmp_path)
    _write(marker, values={"_SHIP_POSTURE": "always"})
    cmk.mark_step_done(marker, "tag-narration", {"_CM_RC_ORIGIN_DELETE_OUTCOME": "not-run"})
    cmk.mark_step_done(marker, "rc-branch-remote-delete", {"_CM_RC_ORIGIN_DELETE_OUTCOME": "skipped"})
    cmk.mark_step_done(marker, "tag-narration")
    assert cmk.finished_steps(marker) == ["tag-narration", "rc-branch-remote-delete"]
    assert cmk.read_marker(marker)["values"] == {
        "_SHIP_POSTURE": "always",
        "_CM_RC_ORIGIN_DELETE_OUTCOME": "skipped",
    }


def test_the_bug_snapshot_is_saved(tmp_path: pathlib.Path) -> None:
    marker = _marker(tmp_path)
    _write(marker)
    cmk.save_bug_snapshot(marker, "/kanban/projects/p/bugs", False, [])
    assert cmk.read_marker(marker)["running_bug_snapshot"] == {
        "bugs_dir": "/kanban/projects/p/bugs",
        "ok": False,
        "bugs": [],
    }


def test_shell_assignments_restore_every_saved_value_exactly(tmp_path: pathlib.Path) -> None:
    marker = _marker(tmp_path)
    log = "Resolved Paths:\n  - it's a 'path' with $dollars\n  - `two`"
    event = "2026-01-01T00:00:00Z\t3\tcm-release.trigger-3.x\t"
    _write(
        marker,
        values={"_CM_AUTORESOLVE_LOG": log, "_TESTER_TASK_ID": "TESTER-1"},
        lists={"_CM_AUTO_SHIP_EVENTS": [event, "-leading dash"], "_EMPTY": []},
    )
    cmk.save_bug_snapshot(marker, "/b d/bugs", True, ["BUG-0001-a.md", "BUG-0002 b.md"])
    script = "\n".join(
        [
            "set -euo pipefail",
            'eval "$(cat)"',
            'printf "%s\\0" "$_CM_AUTORESOLVE_LOG" "$_TESTER_TASK_ID" "${#_EMPTY[@]}" "${_CM_AUTO_SHIP_EVENTS[@]}"',
            'printf "%s\\0" "$_cm_release_bugs_dir" "$_CM_RUNNING_BUGS_OK" "${_CM_RUNNING_BUGS[@]}"',
        ]
    )
    result = subprocess.run(
        ["bash", "-c", script],
        input="\n".join(cmk.shell_assignments(marker)) + "\n",
        capture_output=True,
        text=True,
        check=True,
    )
    assert result.stdout.split("\0")[:-1] == [
        log,
        "TESTER-1",
        "0",
        event,
        "-leading dash",
        "/b d/bugs",
        "1",
        "BUG-0001-a.md",
        "BUG-0002 b.md",
    ]


_KILLED_WRITER = """
import os, signal, sys
from pgai_agent_kanban.cm import close_marker
os.replace = lambda *args, **kwargs: os.kill(os.getpid(), signal.SIGKILL)
close_marker.mark_step_done(sys.argv[1], "post-tag-hook") if sys.argv[2] == "step" else close_marker.write_marker(
    sys.argv[1], project="sample-lane", version="v1.4.0", release_tag="ai_v1.4.0")
"""


def _killed_write(marker: pathlib.Path, kind: str) -> subprocess.CompletedProcess:
    env = dict(os.environ, PYTHONPATH=str(_TEAM_DIR))
    return subprocess.run(
        [sys.executable, "-c", _KILLED_WRITER, str(marker), kind], capture_output=True, text=True, env=env
    )


def test_a_writer_killed_partway_keeps_the_previous_complete_marker(tmp_path: pathlib.Path) -> None:
    marker = _marker(tmp_path)
    _write(marker, values={"_SHIP_POSTURE": "always"})
    cmk.mark_step_done(marker, "tag-narration")
    before = marker.read_bytes()
    result = _killed_write(marker, "step")
    assert result.returncode == -signal.SIGKILL, result.stderr
    assert marker.read_bytes() == before
    assert cmk.finished_steps(marker) == ["tag-narration"]
    # What a kill can leave is a dot-prefixed scratch file no reader matches.
    others = [p.name for p in marker.parent.iterdir() if p != marker]
    assert others and all(name.startswith(".") for name in others), others
    assert sorted(p.name for p in marker.parent.glob("*.closing")) == [marker.name]
    assert not list(marker.parent.glob("*.json"))


def test_a_writer_killed_partway_with_no_earlier_marker_leaves_none(tmp_path: pathlib.Path) -> None:
    marker = _marker(tmp_path)
    result = _killed_write(marker, "write")
    assert result.returncode == -signal.SIGKILL, result.stderr
    assert not marker.exists()
    assert not list(marker.parent.glob("*.closing"))


@pytest.mark.skipif(os.geteuid() == 0, reason="root ignores directory permissions")
def test_a_failed_write_leaves_the_previous_marker_and_exits_1(tmp_path: pathlib.Path) -> None:
    marker = _marker(tmp_path)
    _write(marker)
    before = marker.read_bytes()
    marker.parent.chmod(0o555)
    try:
        result = _cli("step-done", str(marker), "tag-narration")
    finally:
        marker.parent.chmod(0o755)
    assert result.returncode == cmk.EXIT_ERROR, result.stderr
    assert str(marker) in result.stderr
    assert marker.read_bytes() == before


def test_the_cli_writes_records_and_removes_a_marker(tmp_path: pathlib.Path) -> None:
    marker = _marker(tmp_path)
    written = _cli(
        "write",
        str(marker),
        "--project",
        "sample-lane",
        "--version",
        "v1.4.0",
        "--tag=ai_v1.4.0",
        f"--campaign-file={tmp_path / 'DEFER-LOW-BUGS'}",
        "--value=_CM_AUTORESOLVE_LOG=a\nb",
        "--value=_SHIP_HALT_KEY=",
        "--list=_CM_AUTO_SHIP_EVENTS",
    )
    assert (written.returncode, written.stdout, written.stderr) == (0, "", "")
    assert cmk.read_marker(marker)["values"] == {"_CM_AUTORESOLVE_LOG": "a\nb", "_SHIP_HALT_KEY": ""}
    assert cmk.read_marker(marker)["lists"] == {"_CM_AUTO_SHIP_EVENTS": []}
    assert _cli("step-done", str(marker), "tag-narration", "--value=_CM_PUSH_MAIN_OUTCOME=skipped").returncode == 0
    assert _cli("save-bug-snapshot", str(marker), "--bugs-dir=/b", "--ok", "1", "--bug=BUG-0001.md").returncode == 0
    listed = _cli("finished-steps", str(marker))
    assert (listed.returncode, listed.stdout) == (0, "tag-narration\n")
    assert "_CM_RUNNING_BUGS=(BUG-0001.md)" in _cli("shell", str(marker)).stdout.splitlines()
    assert _cli("remove", str(marker)).returncode == 0
    assert not marker.exists()
    again = _cli("remove", str(marker))
    assert (again.returncode, again.stderr) == (0, "")


@pytest.mark.parametrize(
    "command", [["step-done", "tag-narration"], ["finished-steps"], ["shell"], ["campaign-content"]]
)
def test_a_missing_marker_exits_3_naming_it(tmp_path: pathlib.Path, command: list[str]) -> None:
    marker = _marker(tmp_path)
    result = _cli(command[0], str(marker), *command[1:])
    assert result.returncode == cmk.EXIT_ABSENT
    assert str(marker) in result.stderr
    assert not marker.exists()


def test_an_unparseable_marker_exits_1_and_is_left_alone(tmp_path: pathlib.Path) -> None:
    marker = _marker(tmp_path)
    marker.parent.mkdir(parents=True)
    marker.write_text('{"finished_steps": [', encoding="utf-8")
    result = _cli("step-done", str(marker), "tag-narration")
    assert result.returncode == cmk.EXIT_ERROR
    assert "not valid JSON" in result.stderr
    assert marker.read_text(encoding="utf-8") == '{"finished_steps": ['


@pytest.mark.parametrize(
    "args",
    [
        ["--value=1BAD=x"],
        ["--value=no-equals-sign"],
        ["--list=has-dash"],
        ["--list-item=bad name=x"],
    ],
)
def test_a_bad_name_exits_1_and_writes_nothing(tmp_path: pathlib.Path, args: list[str]) -> None:
    marker = _marker(tmp_path)
    result = _cli("write", str(marker), "--project", "p", "--version", "v1.4.0", "--tag=t", *args)
    assert result.returncode == cmk.EXIT_ERROR, result.stderr
    assert not marker.exists()


def test_a_bad_step_name_exits_1_and_changes_nothing(tmp_path: pathlib.Path) -> None:
    marker = _marker(tmp_path)
    _write(marker)
    before = marker.read_bytes()
    result = _cli("step-done", str(marker), "Not A Step")
    assert result.returncode == cmk.EXIT_ERROR
    assert marker.read_bytes() == before


_STEPS = ["tag-narration", "post-tag-hook", "release-state-write", "archive", "summary"]


def _report(kanban_root: pathlib.Path, marker: pathlib.Path) -> subprocess.CompletedProcess:
    steps = [f"--step={step}" for step in _STEPS]
    return _cli(
        "report-stranded",
        str(marker),
        f"--kanban-root={kanban_root}",
        "--project=sample-lane",
        "--main-branch=ai_main",
        "--main-sha=1111",
        "--tag-sha=2222",
        *steps,
    )


def test_report_stranded_writes_one_inbox_entry_per_marker_naming_the_steps_not_done(tmp_path: pathlib.Path) -> None:
    from pgai_agent_kanban.ops.context import OpsContext
    from pgai_agent_kanban.overwatch import inbox

    kanban_root = tmp_path / "kanban"
    marker = cmk.marker_path(kanban_root / "projects" / "sample-lane", "v1.4.0")
    _write(marker)
    cmk.mark_step_done(marker, "tag-narration")
    cmk.mark_step_done(marker, "post-tag-hook")

    first = _report(kanban_root, marker)
    assert first.returncode == 0, first.stderr
    assert first.stdout.splitlines() == [
        "entry_id=INBOX-0001",
        "written=yes",
        "not_done=release-state-write archive summary",
    ]
    ctx = OpsContext(kanban_root=kanban_root)
    (entry,) = inbox.list_open(ctx, "sample-lane")
    assert entry.source == "rc:v1.4.0"
    assert "v1.4.0 is tagged ai_v1.4.0" in entry.question and "release-state-write archive summary" in entry.question
    assert str(marker) in entry.question and "tag-narration post-tag-hook" in entry.meanwhile
    assert cmk.read_marker(marker)["stranded_report"]["entry_id"] == "INBOX-0001"
    assert cmk.finished_steps(marker) == ["tag-narration", "post-tag-hook"]

    # Once per marker: the recorded entry is answered, closed or not, and nothing is written.
    inbox.close_entry(ctx, "sample-lane", "INBOX-0001")
    inbox_bytes = inbox.inbox_path(ctx, "sample-lane").read_bytes()
    again = _report(kanban_root, marker)
    assert again.returncode == 0, again.stderr
    assert again.stdout.splitlines()[:2] == ["entry_id=INBOX-0001", "written=no"]
    assert inbox.inbox_path(ctx, "sample-lane").read_bytes() == inbox_bytes


def test_report_stranded_that_cannot_write_the_entry_exits_1_and_leaves_the_marker(tmp_path: pathlib.Path) -> None:
    marker = _marker(tmp_path)
    _write(marker)
    before = marker.read_bytes()
    # The kanban root has no projects/sample-lane directory, so the inbox refuses.
    result = _report(tmp_path / "no-such-root", marker)
    assert result.returncode == cmk.EXIT_ERROR, result.stdout
    assert "operator inbox entry" in result.stderr and str(marker) in result.stderr
    assert marker.read_bytes() == before
