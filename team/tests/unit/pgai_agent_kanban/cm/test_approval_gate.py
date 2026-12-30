"""Tests of team/pgai_agent_kanban/cm/approval_gate.py: which approval gates hold an RC, and which a cancel retires."""

from __future__ import annotations

import json
import os
import pathlib
import sys

import pytest

from pgai_agent_kanban.archive.apply import archive_deleted_task
from pgai_agent_kanban.cm.approval_gate import (
    STANDING_COUNTED,
    STANDING_RETIRED,
    gate_retired,
    gate_standing,
    main,
    release_check,
    retire_gates,
)
from pgai_agent_kanban.lib.error_contract import parse_error_contract
from tests.fixtures.archive_sandbox import ArchiveSandbox

pytestmark = pytest.mark.rule("SHIP-13")

VERSION = "v1.4.0"
# The cut that is open now, and the one of the same version before it.
OPEN_TASK = "CM-20260301-010-open-rc"
GATE = f"HUMAN-APPROVE-{VERSION}-012"
EARLIER_OPEN_TASK = "CM-20260301-001-open-rc"
EARLIER_GATE = f"HUMAN-APPROVE-{VERSION}-003"


def _open_cut(sandbox: ArchiveSandbox, opened_by: str) -> None:
    sandbox.set_release_state(
        text=f"# Release State\n\n## Active RC\n{VERSION}\n\n## RC Opened At\n2026-03-01T12:00:00+00:00\n\n"
        f"## RC Opened By Task\n{opened_by}\n\n## Last Released\nv1.3.0\n"
    )


def _add_gate(sandbox: ArchiveSandbox, gate: str, state: str, open_task: str, created_at: str) -> pathlib.Path:
    folder = sandbox.add_task(gate, state, release_version=VERSION)
    with (folder / "README.md").open("a", encoding="utf-8") as readme:
        readme.write(f"\n## RC Open Task\n{open_task}\n\n## Created At\n{created_at}\n")
    return folder


def _record_the_cancel(sandbox: ArchiveSandbox) -> None:
    """The closed record a cancel at 11:00 leaves of the earlier cut."""
    history = sandbox.project_root / "release-state" / "history"
    history.mkdir(parents=True)
    record = {"rc": VERSION, "closed_at": "2026-03-01T11:00:00+00:00", "outcome": "cancelled"}
    (history / f"{VERSION}-20260301T110000Z.json").write_text(json.dumps(record), encoding="utf-8")


def _retire(sandbox: ArchiveSandbox) -> None:
    retire_gates(str(sandbox.project_root / "tasks"), VERSION, f"ai_rc/{VERSION}")


def _delete(sandbox: ArchiveSandbox, folder: pathlib.Path) -> pathlib.Path:
    """Move *folder* to the project's archive as ``delete.sh`` does; return the archived folder."""
    archive_deleted_task(sandbox.project, folder, kanban_root=sandbox.root, log=lambda _line: None)
    return sandbox.root / "archive" / sandbox.project / "tasks" / folder.name


# The file system events of the calls under test, recorded while a list is set.
_EVENTS: list[tuple[str, str]] | None = None
_HOOKED = False


def _record_event(event: str, args: tuple) -> None:
    if _EVENTS is not None and event in ("open", "os.listdir", "os.scandir") and args:
        _EVENTS.append((event, str(args[0])))


def _events_of(call) -> list[tuple[str, str]]:
    """The ``open`` and directory-listing events *call* causes."""
    global _EVENTS, _HOOKED
    if not _HOOKED:
        sys.addaudithook(_record_event)
        _HOOKED = True
    _EVENTS = []
    try:
        call()
        return _EVENTS
    finally:
        _EVENTS = None


def test_every_gate_of_the_canceled_version_is_retired_and_no_other(tmp_path):
    sandbox = ArchiveSandbox(tmp_path)
    states = {"003": "DONE", "006": "WAITING", "009": "WONT-DO", "012": "DONE"}
    canceled = [sandbox.add_task(f"HUMAN-APPROVE-{VERSION}-{seq}", state) for seq, state in states.items()]
    (canceled[-1] / "status.md").unlink()
    canceled.append(sandbox.add_task("HUMAN-APPROVE-1.4.0-015", "WAITING"))  # the "v" is optional
    other_versions = ("v1.4.1", "v1.4.01", "v11.4.0")
    others = [sandbox.add_task(f"HUMAN-APPROVE-{version}-003", "WAITING") for version in other_versions]
    statuses = {path: path.read_bytes() for path in (sandbox.project_root / "tasks").glob("*/status.md")}

    _retire(sandbox)

    assert [folder.name for folder in canceled if not gate_retired(str(folder))] == []
    assert [folder.name for folder in others if gate_retired(str(folder))] == []
    # Only a person approves or rejects a gate: no State changes.
    assert {path: path.read_bytes() for path in (sandbox.project_root / "tasks").glob("*/status.md")} == statuses


def test_a_gate_without_a_readme_is_retired_with_the_others(tmp_path):
    sandbox = ArchiveSandbox(tmp_path)
    folder = sandbox.add_task(EARLIER_GATE, "WONT-DO", readme=False)
    status = (folder / "status.md").read_bytes()

    _retire(sandbox)
    _retire(sandbox)

    standing = gate_standing(str(sandbox.project_root / "tasks"), [EARLIER_GATE])
    assert standing == {EARLIER_GATE: STANDING_RETIRED}
    assert (folder / "README.md").read_text(encoding="utf-8").count("## Retired") == 1
    assert (folder / "status.md").read_bytes() == status


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads a file whatever its mode")
def test_a_gate_whose_readme_cannot_be_read_is_named_among_the_retire_failures(tmp_path):
    sandbox = ArchiveSandbox(tmp_path)
    readme = sandbox.add_task(EARLIER_GATE, "WAITING", release_version=VERSION) / "README.md"
    readme.chmod(0)
    try:
        retired, failures = retire_gates(str(sandbox.project_root / "tasks"), VERSION, f"ai_rc/{VERSION}")
    finally:
        readme.chmod(0o644)

    assert retired == []
    assert len(failures) == 1 and EARLIER_GATE in failures[0] and str(readme) in failures[0]


@pytest.mark.parametrize("told_by", ["retirement", "open-task", "closed-record"])
@pytest.mark.parametrize(
    ("earlier", "current", "unmet"),
    [
        pytest.param("DONE", "WAITING", [(GATE, "WAITING")], id="approval-not-inherited"),
        pytest.param("WONT-DO", None, [], id="rejection-does-not-hold"),
    ],
)
def test_a_canceled_cuts_gate_neither_releases_nor_holds_the_next_cut(tmp_path, told_by, earlier, current, unmet):
    """A cut opened by hand names no open task; the retirement or the cancel's closed record tells the gates apart."""
    sandbox = ArchiveSandbox(tmp_path)
    _add_gate(sandbox, EARLIER_GATE, earlier, EARLIER_OPEN_TASK, "2026-03-01T09:00:00+00:00")
    if told_by == "retirement":
        _retire(sandbox)
    elif told_by == "closed-record":
        _record_the_cancel(sandbox)
    _open_cut(sandbox, OPEN_TASK if told_by == "open-task" else "none")
    if current is not None:
        _add_gate(sandbox, GATE, current, OPEN_TASK, "2026-03-01T11:30:00+00:00")

    check = release_check(sandbox.project_root, VERSION)

    assert check.unmet == unmet
    assert EARLIER_GATE not in dict(check.gates)


@pytest.mark.parametrize("readme", ["missing", "no-read-permission"])
@pytest.mark.parametrize("opened_by", [OPEN_TASK, "none"], ids=["opened-by-task", "opened-by-hand"])
def test_an_undecided_gate_whose_readme_cannot_be_read_still_holds_the_release(tmp_path, readme, opened_by):
    """Its number is not the open task's plus two, as when an earlier cut's gate already had that number."""
    if readme == "no-read-permission" and os.geteuid() == 0:
        pytest.skip("root reads a file whatever its mode")
    sandbox = ArchiveSandbox(tmp_path)
    if opened_by == "none":
        _record_the_cancel(sandbox)
    _open_cut(sandbox, opened_by)
    _add_gate(sandbox, EARLIER_GATE, "WAITING", EARLIER_OPEN_TASK, "2026-03-01T09:00:00+00:00")
    _add_gate(sandbox, GATE, "DONE", OPEN_TASK, "2026-03-01T12:30:00+00:00")
    gate = f"HUMAN-APPROVE-{VERSION}-013"
    folder = sandbox.add_task(gate, "WAITING", release_version=VERSION, readme=readme != "missing")
    if readme == "no-read-permission":
        (folder / "README.md").chmod(0)
    try:
        check = release_check(sandbox.project_root, VERSION)
    finally:
        if readme == "no-read-permission":
            (folder / "README.md").chmod(0o644)

    assert check.unmet == [(gate, "WAITING")]
    assert gate in check.uncertain
    assert any(gate in note and "cannot be told" in note for note in check.notes)


def test_a_gate_folder_without_a_status_file_holds_the_release(tmp_path):
    sandbox = ArchiveSandbox(tmp_path)
    _open_cut(sandbox, OPEN_TASK)
    (_add_gate(sandbox, GATE, "DONE", OPEN_TASK, "2026-03-01T11:30:00+00:00") / "status.md").unlink()

    assert [gate for gate, _state in release_check(sandbox.project_root, VERSION).unmet] == [GATE]


def test_an_undecided_gate_that_no_date_places_in_a_cut_opened_by_hand_holds_the_release(tmp_path):
    sandbox = ArchiveSandbox(tmp_path)
    _open_cut(sandbox, "none")
    sandbox.add_task(GATE, "WAITING", release_version=VERSION)

    assert release_check(sandbox.project_root, VERSION).unmet == [(GATE, "WAITING")]


def test_a_task_waiting_on_an_approved_gate_reads_it_as_retired_once_the_cut_is_canceled(tmp_path):
    sandbox = ArchiveSandbox(tmp_path)
    _add_gate(sandbox, EARLIER_GATE, "DONE", EARLIER_OPEN_TASK, "2026-03-01T09:00:00+00:00")
    _retire(sandbox)
    release_state = str(sandbox.project_root / "release-state.md")
    tasks = str(sandbox.project_root / "tasks")

    assert gate_standing(tasks, [EARLIER_GATE], release_state) == {EARLIER_GATE: STANDING_RETIRED}
    _open_cut(sandbox, OPEN_TASK)
    assert gate_standing(tasks, [EARLIER_GATE], release_state) == {EARLIER_GATE: STANDING_RETIRED}


@pytest.mark.parametrize(
    ("state", "unmet"),
    [pytest.param("WONT-DO", [(GATE, "WONT-DO")], id="rejected"), pytest.param("DONE", [], id="approved")],
)
def test_a_deleted_gate_decides_the_release_as_it_did_before_the_delete(tmp_path, state, unmet):
    sandbox = ArchiveSandbox(tmp_path)
    _open_cut(sandbox, OPEN_TASK)
    _delete(sandbox, _add_gate(sandbox, GATE, state, OPEN_TASK, "2026-03-01T11:30:00+00:00"))

    check = release_check(sandbox.project_root, VERSION)

    assert check.gates == [(GATE, state)]
    assert check.unmet == unmet


def test_a_live_gate_is_read_from_its_live_folder_when_the_archive_holds_one_of_its_id(tmp_path):
    sandbox = ArchiveSandbox(tmp_path)
    _open_cut(sandbox, OPEN_TASK)
    _delete(sandbox, _add_gate(sandbox, GATE, "WONT-DO", OPEN_TASK, "2026-03-01T11:30:00+00:00"))
    _add_gate(sandbox, GATE, "DONE", OPEN_TASK, "2026-03-01T11:30:00+00:00")  # restored and approved

    assert release_check(sandbox.project_root, VERSION).gates == [(GATE, "DONE")]


def test_the_deleted_gates_of_a_canceled_cut_neither_release_nor_hold_the_next_cut(tmp_path):
    sandbox = ArchiveSandbox(tmp_path)
    _delete(sandbox, _add_gate(sandbox, EARLIER_GATE, "WONT-DO", EARLIER_OPEN_TASK, "2026-03-01T09:00:00+00:00"))
    _open_cut(sandbox, OPEN_TASK)
    _add_gate(sandbox, GATE, "WAITING", OPEN_TASK, "2026-03-01T11:30:00+00:00")

    assert release_check(sandbox.project_root, VERSION).unmet == [(GATE, "WAITING")]


def test_a_cancel_retires_a_gate_already_deleted_and_the_next_cut_does_not_count_it(tmp_path):
    sandbox = ArchiveSandbox(tmp_path)
    archived = _delete(sandbox, sandbox.add_task(EARLIER_GATE, "WONT-DO", release_version=VERSION))

    _retire(sandbox)

    assert gate_retired(str(archived))
    _open_cut(sandbox, "none")
    assert release_check(sandbox.project_root, VERSION).gates == []


def test_a_task_waiting_on_a_deleted_gate_stays_held(tmp_path):
    sandbox = ArchiveSandbox(tmp_path)
    _open_cut(sandbox, OPEN_TASK)
    _delete(sandbox, _add_gate(sandbox, GATE, "DONE", OPEN_TASK, "2026-03-01T11:30:00+00:00"))
    release_state = str(sandbox.project_root / "release-state.md")

    assert gate_standing(str(sandbox.project_root / "tasks"), [GATE], release_state) == {GATE: STANDING_COUNTED}


def test_a_gate_check_lists_the_archive_once_and_opens_only_the_matching_gates_files(tmp_path):
    sandbox = ArchiveSandbox(tmp_path)
    _open_cut(sandbox, OPEN_TASK)
    archive_tasks = sandbox.root / "archive" / sandbox.project / "tasks"
    for sequence in range(1, 41):
        _delete(sandbox, sandbox.add_task(sandbox.task_id("CODER", sequence), "DONE"))
    _delete(sandbox, sandbox.add_task("HUMAN-APPROVE-v1.3.0-004", "DONE", release_version="v1.3.0"))
    matching = _delete(sandbox, _add_gate(sandbox, EARLIER_GATE, "DONE", EARLIER_OPEN_TASK, "2026-03-01T09:00:00Z"))
    _add_gate(sandbox, GATE, "WAITING", OPEN_TASK, "2026-03-01T11:30:00+00:00")
    tasks, release_state = str(sandbox.project_root / "tasks"), str(sandbox.project_root / "release-state.md")
    gate_standing(tasks, [GATE], release_state)  # loads the modules, whose files are no part of the bound

    events = _events_of(lambda: gate_standing(tasks, [GATE], release_state))

    assert [path for event, path in events if event != "open" and path.startswith(str(archive_tasks))] == [
        str(archive_tasks)
    ]
    opened = {pathlib.Path(path).parent for event, path in events if event == "open"}
    assert {folder for folder in opened if archive_tasks in folder.parents} == {matching}


@pytest.mark.skipif(os.geteuid() == 0, reason="root lists a folder whatever its mode")
def test_a_tasks_folder_that_cannot_be_listed_is_refused_not_read_as_holding_no_gate(tmp_path, capsys):
    sandbox = ArchiveSandbox(tmp_path)
    _open_cut(sandbox, OPEN_TASK)
    _add_gate(sandbox, GATE, "WAITING", OPEN_TASK, "2026-03-01T11:30:00+00:00")
    tasks = sandbox.project_root / "tasks"
    tasks.chmod(0)
    try:
        with pytest.raises(OSError):
            release_check(sandbox.project_root, VERSION)
        capsys.readouterr()
        code = main(["check", "--", str(tasks), VERSION])
        out, err = capsys.readouterr()
        retired, failures = retire_gates(str(tasks), VERSION, f"ai_rc/{VERSION}")
    finally:
        tasks.chmod(0o755)

    assert code == 1
    assert out == ""
    refusal = parse_error_contract(err)
    assert refusal["error"] == "approval-gate.tasks-unreadable"
    assert str(tasks) in refusal["message"]
    assert refusal["remedy"]
    assert retired == []
    assert len(failures) == 1 and str(tasks) in failures[0]


@pytest.mark.parametrize("archive", ["absent", "unreadable"])
def test_a_check_answers_from_the_live_folder_when_the_archive_cannot_be_listed(tmp_path, archive):
    if archive == "unreadable" and os.geteuid() == 0:
        pytest.skip("root lists a folder whatever its mode")
    sandbox = ArchiveSandbox(tmp_path)
    _open_cut(sandbox, OPEN_TASK)
    archive_tasks = sandbox.root / "archive" / sandbox.project / "tasks"
    if archive == "unreadable":
        _delete(sandbox, _add_gate(sandbox, EARLIER_GATE, "DONE", OPEN_TASK, "2026-03-01T11:30:00+00:00"))
        archive_tasks.chmod(0)
    _add_gate(sandbox, GATE, "WAITING", OPEN_TASK, "2026-03-01T11:30:00+00:00")
    try:
        check = release_check(sandbox.project_root, VERSION)
    finally:
        if archive_tasks.exists():
            archive_tasks.chmod(0o755)

    assert check.unmet == [(GATE, "WAITING")]
