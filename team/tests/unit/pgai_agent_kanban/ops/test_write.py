"""pgai_agent_kanban/ops/write.py: what an intake deposit files, renames and refuses."""

from __future__ import annotations

import os
import pathlib
import shutil
import stat
import subprocess
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from pgai_agent_kanban.lib.bug_filing import import_bug_scanner
from pgai_agent_kanban.lib.error_contract import parse_error_contract
from pgai_agent_kanban.metrics import blocked_ledger
from pgai_agent_kanban.ops import write
from pgai_agent_kanban.ops.context import OpsContext
from pgai_agent_kanban.ops.errors import OpsError, Refused
from pgai_agent_kanban.overwatch import block_record, inbox
from pgai_agent_kanban.task_status import read_section
from tests.fixtures.archive_sandbox import ArchiveSandbox
from tests.fixtures.hand_filed_bug import write_hand_filed_bug

PROJECT = "project-a"


@pytest.fixture
def root(two_project_root: pathlib.Path) -> pathlib.Path:
    """A kanban root whose project-a has its three intake folders."""
    for name in ("bugs", "priority", "requirements"):
        (two_project_root / "projects" / PROJECT / name).mkdir()
    return two_project_root


def _stage(root: pathlib.Path, name: str, text: str = "# a draft\n") -> pathlib.Path:
    """Write *text* to *name* in a staging folder beside the kanban root."""
    staged = root.parent / "staged" / name
    staged.parent.mkdir(exist_ok=True)
    staged.write_text(text, encoding="utf-8")
    return staged


def _deposit(root: pathlib.Path, staged: pathlib.Path) -> pathlib.Path:
    return write.deposit_intake(OpsContext(kanban_root=root), PROJECT, staged)


def _files(root: pathlib.Path) -> dict[pathlib.Path, bytes]:
    """Every file beside and under the kanban root, with its content."""
    return {path: path.read_bytes() for path in root.parent.rglob("*") if path.is_file()}


# --- routing by name --------------------------------------------------------


@pytest.mark.rule("INTAKE-01")
@pytest.mark.parametrize(
    ("name", "folder"),
    [
        ("BUG-0400-widget-crash.md", "bugs"),
        ("PRIORITY-0007-faster-boot.md", "priority"),
        ("v0.89.0-new-dashboard.md", "requirements"),
    ],
)
def test_a_file_is_copied_unchanged_into_the_folder_its_name_routes_to(root, name, folder):
    staged = _stage(root, name, f"# {name.removesuffix('.md')}\n\nThe body.\n")

    deposited = _deposit(root, staged)

    assert deposited == root / "projects" / PROJECT / folder / name
    assert deposited.read_bytes() == staged.read_bytes()


@pytest.mark.rule("INTAKE-01")
@pytest.mark.parametrize(
    "name",
    [
        pytest.param("notes.md", id="no-prefix"),
        pytest.param("bug-0001-widget-crash.md", id="lower-case-prefix"),
        pytest.param("BUG-0001-widget crash.md", id="bug-with-a-space"),
        pytest.param("BUG-0001-Widget-crash.md", id="bug-with-an-upper-case-slug"),
        pytest.param("PRIORITY-0001-faster boot.md", id="priority-with-a-space"),
        pytest.param("PRIORITY-001-faster-boot.md", id="priority-with-a-short-number"),
        pytest.param("v1.2-bad.md", id="requirements-with-a-two-part-version"),
        pytest.param("v1.2.3.md", id="requirements-without-a-slug"),
    ],
)
def test_any_other_name_is_refused_with_nothing_copied(root, name):
    staged = _stage(root, name)
    before = _files(root)

    with pytest.raises(Refused):
        _deposit(root, staged)

    assert _files(root) == before


@pytest.mark.rule("INTAKE-01")
def test_a_label_versioned_project_takes_a_requirements_name_without_three_numbers(
    root,
):
    project_cfg = root / "projects" / PROJECT / "project.cfg"
    project_cfg.write_text("[project]\nworkflow_type = labels\n", encoding="utf-8")
    (root / "workflows" / "labels").mkdir()
    (root / "workflows" / "labels" / "workflow.cfg").write_text(
        "[capabilities]\nversion_semantics = label\n", encoding="utf-8"
    )

    deposited = _deposit(root, _stage(root, "v1.2-bad.md"))

    assert deposited == root / "projects" / PROJECT / "requirements" / "v1.2-bad.md"
    assert deposited.is_file()


# --- names that are paths ---------------------------------------------------


@pytest.mark.rule("INTAKE-02")
@pytest.mark.parametrize(
    "name",
    [
        pytest.param("BUG-0001-..\\..\\escape.md", id="backslash"),
        pytest.param("PRIORITY-0050-a%2Fb.md", id="encoded-slash"),
        pytest.param("v1.2.3-a%2fb.md", id="encoded-slash-in-lower-case"),
        pytest.param("BUG-0001-a%5Cb.md", id="encoded-backslash"),
        pytest.param("v1.2.3-a%00b.md", id="encoded-nul"),
    ],
)
def test_a_staged_name_that_holds_a_separator_is_refused_with_nothing_written(root, name):
    staged = _stage(root, name)
    before = _files(root)

    with pytest.raises(Refused) as refusal:
        _deposit(root, staged)

    assert parse_error_contract(str(refusal.value))["error"] == "intake.filename_not_bare"
    assert _files(root) == before


@pytest.mark.rule("INTAKE-02")
def test_a_name_with_a_nul_byte_routes_nowhere(root):
    # No file system holds such a name, so the name check the callers share is asked directly.
    with pytest.raises(Refused) as refusal:
        write.route_intake_name(PROJECT, "v1.2.3-a\0b.md", root)

    assert parse_error_contract(str(refusal.value))["error"] == "intake.filename_not_bare"


# --- existing files ---------------------------------------------------------


@pytest.mark.rule("INTAKE-03")
@pytest.mark.parametrize(
    ("folder", "name"),
    [
        ("priority", "PRIORITY-0007-faster-boot.md"),
        ("requirements", "v0.89.0-new-dashboard.md"),
    ],
)
def test_an_existing_file_of_the_same_name_is_never_overwritten(root, folder, name):
    (root / "projects" / PROJECT / folder / name).write_text("the first one\n", encoding="utf-8")
    staged = _stage(root, name, "the second one\n")
    before = _files(root)

    with pytest.raises(OpsError):
        _deposit(root, staged)

    assert _files(root) == before


@pytest.mark.rule("INTAKE-03")
def test_a_file_that_appears_while_the_deposit_copies_is_not_overwritten(root, monkeypatch):
    target = root / "projects" / PROJECT / "requirements" / "v0.89.0-new-dashboard.md"
    staged = _stage(root, target.name, "the second one\n")
    real_copy = shutil.copy2

    def copy_while_another_deposit_lands(src, dst, **kwargs):
        target.write_text("the first one\n", encoding="utf-8")
        return real_copy(src, dst, **kwargs)

    monkeypatch.setattr(write.shutil, "copy2", copy_while_another_deposit_lands)

    with pytest.raises(OpsError):
        _deposit(root, staged)

    assert [path.name for path in target.parent.iterdir()] == [target.name]
    assert target.read_text(encoding="utf-8") == "the first one\n"


# --- bug numbers ------------------------------------------------------------


@pytest.mark.rule("INTAKE-04")
@pytest.mark.parametrize(
    "holder_folder",
    ["projects/project-a/bugs", "archive/project-a/bugs"],
    ids=["live", "archived"],
)
def test_a_taken_number_moves_to_the_next_free_one_with_its_id_lines_rewritten(root, holder_folder):
    write_hand_filed_bug(root / holder_folder, "BUG-0007", "slow-boot")
    body = "\n## Symptom\nSeen beside BUG-0007 in the log.\n"
    staged = _stage(
        root,
        "BUG-0007-widget-crash.md",
        f"# BUG-0007-widget-crash\n\n**Bug ID:** BUG-0007-widget-crash\n{body}",
    )

    deposited = _deposit(root, staged)

    assert deposited == root / "projects" / PROJECT / "bugs" / "BUG-0008-widget-crash.md"
    assert deposited.read_text(encoding="utf-8") == (
        f"# BUG-0008-widget-crash\n\n**Bug ID:** BUG-0008-widget-crash\n{body}"
    )


@pytest.mark.rule("INTAKE-04")
def test_a_number_another_filer_holds_but_has_not_filed_yet_is_not_given_out(root):
    claim, release = import_bug_scanner()
    bugs = root / "projects" / PROJECT / "bugs"
    held, _path, lock = claim(str(bugs), "clock-drifts", preferred_num=1)

    deposited = _deposit(root, _stage(root, "BUG-0001-boot-hangs.md"))

    release(lock)
    assert held == "BUG-0001"
    assert deposited.name.endswith("-boot-hangs.md")
    assert not deposited.name.startswith(held)


@pytest.mark.rule("INTAKE-04")
def test_drafts_filed_at_the_same_moment_under_one_number_get_different_numbers(root):
    slugs = [
        "boot-hangs",
        "clock-drifts",
        "disk-fills",
        "menu-flickers",
        "pane-vanishes",
        "queue-stalls",
    ]
    drafts = [_stage(root, f"BUG-0001-{slug}.md", f"# BUG-0001-{slug}\n") for slug in slugs]
    together = threading.Barrier(len(drafts))

    def file_one(draft: pathlib.Path) -> pathlib.Path:
        together.wait(timeout=5)
        return _deposit(root, draft)

    with ThreadPoolExecutor(len(drafts)) as filers:
        deposited = list(filers.map(file_one, drafts))

    numbers = [path.name[:8] for path in deposited]
    assert len(set(numbers)) == len(slugs), numbers
    for path, slug in zip(deposited, slugs):
        assert path.read_text(encoding="utf-8") == f"# {path.stem}\n"
        assert path.name.endswith(f"-{slug}.md")


@pytest.mark.rule("INTAKE-04")
def test_a_bug_filed_without_a_claim_during_the_deposit_keeps_its_file_and_its_number(root, monkeypatch):
    unclaimed = root / "projects" / PROJECT / "bugs" / "BUG-0001-boot-hangs.md"
    staged = _stage(root, unclaimed.name, "# BUG-0001-boot-hangs\n")
    real_copy = shutil.copy2

    def copy_while_another_writer_files(src, dst, **kwargs):
        unclaimed.write_text("the first one\n", encoding="utf-8")
        return real_copy(src, dst, **kwargs)

    monkeypatch.setattr(write.shutil, "copy2", copy_while_another_writer_files)

    deposited = _deposit(root, staged)

    assert unclaimed.read_text(encoding="utf-8") == "the first one\n"
    assert deposited.name == "BUG-0002-boot-hangs.md"
    assert deposited.read_text(encoding="utf-8") == "# BUG-0002-boot-hangs\n"


# --- the same defect twice --------------------------------------------------


@pytest.mark.rule("INTAKE-05")
def test_a_draft_of_a_live_bugs_defect_is_refused_by_name_with_nothing_written(root):
    write_hand_filed_bug(root / "projects" / PROJECT / "bugs", "BUG-0003", "lock-leak")
    staged = _stage(
        root,
        "BUG-0009-boot-hangs.md",
        "# BUG-0009-boot-hangs\n\nSame defect as BUG-0003.\n",
    )
    before = _files(root)

    with pytest.raises(Refused, match="BUG-0003"):
        _deposit(root, staged)

    assert _files(root) == before


@pytest.mark.rule("INBOX-02")
@pytest.mark.parametrize(
    "end",
    [
        pytest.param(
            lambda ctx, key: write.close_item(ctx, "project-a", key, state="wont-do", note="Not ours."), id="wont-do"
        ),
        pytest.param(
            lambda ctx, key: write.close_item(ctx, "project-a", key, state="duplicate", note="duplicate of BUG-0002"),
            id="duplicate",
        ),
        pytest.param(lambda ctx, key: write.reset_item(ctx, "project-a", key), id="reset"),
    ],
)
def test_closing_a_parked_item_closes_its_open_inbox_entries_and_no_other(two_project_root: pathlib.Path, end) -> None:
    ctx = OpsContext(kanban_root=two_project_root)
    bugs = two_project_root / "projects/project-a/bugs"
    bugs.mkdir()
    for name in ("BUG-0001-slow-mirror", "BUG-0002-slow-proxy"):
        (bugs / f"{name}.md").write_text(f"# {name}\n\n## Status\nneeds-operator\n", encoding="utf-8")
    for source in (
        "BUG-0001-slow-mirror",
        "BUG-0002-slow-proxy",
        "BUG-0001-slow-mirror",
        "rc:v1.2.3",
    ):
        inbox.write_entry(
            ctx,
            "project-a",
            source=source,
            question="Which one?",
            meanwhile="Waited.",
            how_to_answer="Name it.",
        )

    end(ctx, "BUG-0001-slow-mirror")

    after = inbox.read_inbox(ctx, "project-a")
    assert [entry.source for entry in after.done] == [
        "BUG-0001-slow-mirror",
        "BUG-0001-slow-mirror",
    ]
    assert [entry.source for entry in after.open] == [
        "BUG-0002-slow-proxy",
        "rc:v1.2.3",
    ]


@pytest.mark.rule("INBOX-02")
def test_a_later_answer_about_an_item_is_added_below_the_earlier_one(two_project_root: pathlib.Path) -> None:
    ctx = OpsContext(kanban_root=two_project_root)
    item = two_project_root / "projects/project-a/bugs/BUG-0001-slow-mirror.md"
    item.parent.mkdir()
    item.write_text("# BUG-0001-slow-mirror\n\n## Status\nopen\n\n## Symptom\nIt is slow.\n", encoding="utf-8")

    for entry_id, answer in (("INBOX-0001", "use the second mirror"), ("INBOX-0004", "keep the cache")):
        write.record_operator_answer(ctx, "project-a", item.stem, entry_id, answer, "2026-01-15T12:00:00Z")

    text = item.read_text(encoding="utf-8")
    first, second = (read_section(text, "Operator Answers") or "").strip().splitlines()
    assert "INBOX-0001" in first and "use the second mirror" in first
    assert "INBOX-0004" in second and "keep the cache" in second
    assert (read_section(text, "Symptom") or "").strip() == "It is slow."


# --- the target version a requirement names ---------------------------------


@pytest.mark.rule("INTAKE-08")
def test_a_requirement_that_names_two_versions_is_refused_with_nothing_written(root):
    staged = _stage(
        root,
        "v0.89.0-new-dashboard.md",
        "# v0.89.0-new-dashboard\n\n## Target Version\nv0.90.0\n\n## Goal\nA board.\n",
    )
    before = _files(root)

    with pytest.raises(Refused) as refusal:
        _deposit(root, staged)

    assert parse_error_contract(str(refusal.value))["error"] == "requirements.target_version_mismatch"
    assert _files(root) == before


@pytest.mark.rule("INTAKE-08")
@pytest.mark.parametrize(
    ("name", "section", "fix"),
    [
        pytest.param("v0.89.0-new-dashboard.md", "v0.4", "v0.89.0", id="two-numbers"),
        pytest.param("v0.89.0-new-dashboard.md", "1.2.3.4", "v0.89.0", id="four-numbers"),
        pytest.param("v0.89.0-new-dashboard.md", "v0.89", "v0.89.0", id="the-names-version-cut-short"),
    ],
)
def test_a_requirement_whose_section_is_a_version_without_three_numbers_is_refused_naming_it(
    root, name, section, fix
):
    staged = _stage(root, name, f"# A board\n\n## Target Version\n{section}\n\n## Goal\nA board.\n")
    before = _files(root)

    with pytest.raises(Refused) as refusal:
        _deposit(root, staged)

    contract = parse_error_contract(str(refusal.value))
    assert contract["error"] == "requirements.target_version_mismatch"
    assert section in contract["message"]
    assert f"{section}-new-dashboard.md" not in contract["message"] + contract["remedy"]
    assert _files(root) == before
    # The remedy runs as printed: it sets the section to the name's version and the intake then takes the file.
    sed_step = contract["remedy"].split(": ", 1)[1].split(" && ", 1)[0]
    subprocess.run(sed_step, shell=True, check=True)
    assert read_section(staged.read_text(encoding="utf-8"), "Target Version").strip() == fix
    assert _deposit(root, staged) == root / "projects" / PROJECT / "requirements" / name


@pytest.mark.rule("INTAKE-08")
def test_a_label_versioned_project_takes_a_section_without_three_numbers_as_its_label(root):
    project_cfg = root / "projects" / PROJECT / "project.cfg"
    project_cfg.write_text("[project]\nworkflow_type = labels\n", encoding="utf-8")
    (root / "workflows" / "labels").mkdir()
    (root / "workflows" / "labels" / "workflow.cfg").write_text(
        "[capabilities]\nversion_semantics = label\n", encoding="utf-8"
    )
    text = "# A board\n\n## Target Version\n2026.04\n"

    deposited = _deposit(root, _stage(root, "v2026.04-board.md", text))

    assert deposited.read_text(encoding="utf-8") == text


@pytest.mark.rule("INTAKE-08")
@pytest.mark.parametrize(
    "section", ["auto", "next-patch", "vX.Y.Z", "", "v0.89.0", "0.89.0", "v0.89.0 (moved)", "the next one"]
)
def test_a_requirement_that_names_no_other_version_is_filed_as_written(root, section):
    text = f"# v0.89.0-new-dashboard\n\n## Target Version\n{section}\n\n## Goal\nA board.\n"

    deposited = _deposit(root, _stage(root, "v0.89.0-new-dashboard.md", text))

    assert deposited == root / "projects" / PROJECT / "requirements" / "v0.89.0-new-dashboard.md"
    assert deposited.read_text(encoding="utf-8") == text


@pytest.mark.rule("INTAKE-08")
@pytest.mark.parametrize("section", ["auto", "next-patch"])
def test_a_requirement_that_asks_for_the_next_free_patch_is_filed_though_its_names_version_is_held(root, section):
    requirements = root / "projects" / PROJECT / "requirements"
    (requirements / "v0.89.0-old-board.md").write_text("# v0.89.0-old-board\n", encoding="utf-8")
    staged = _stage(root, "v0.89.0-new-dashboard.md", f"# A board\n\n## Target Version\n{section}\n")

    assert _deposit(root, staged) == requirements / staged.name


# --- ending and resetting a blocked task ------------------------------------

TASK = "CODER-20260115-001-first"


@pytest.fixture
def blocked_task(two_project_root: pathlib.Path) -> pathlib.Path:
    """The status.md of project-a's one task: BLOCKED with a Block Record, its queue marker at [B]."""
    project = two_project_root / "projects" / PROJECT
    status = project / "tasks" / TASK / "status.md"
    status.parent.mkdir()
    status.write_text(
        f"# Status\n\n## Task\n{TASK}\n\n## State\nBLOCKED\n\n## Blockers\nStuck.\n",
        encoding="utf-8",
    )
    block_record.write_block_record(status, "per_task_timeout", "CODER")
    with _queue(two_project_root).open("a", encoding="utf-8") as queue:
        queue.write(f"\n- [B] {TASK}\n- [ ] CODER-20260115-002-second\n")
    return status


def _queue(root: pathlib.Path) -> pathlib.Path:
    return root / "projects" / PROJECT / "tasks" / "queues" / "coder_backlog.md"


def _state(status: pathlib.Path) -> str:
    return (read_section(status.read_text(encoding="utf-8"), "State") or "").strip()


@pytest.mark.rule("BLOCK-03")
@pytest.mark.parametrize(("end", "state"), [(write.close_item, "DONE"), (write.wontdo_item, "WONT-DO")])
def test_ending_a_blocked_task_removes_its_block_record(two_project_root, blocked_task, end, state):
    before = blocked_task.read_text(encoding="utf-8")

    end(OpsContext(kanban_root=two_project_root), PROJECT, TASK)

    assert block_record.load_block_record(blocked_task) is None
    expected = block_record.strip_block_record(before)
    expected = expected.replace("## State\nBLOCKED\n", f"## State\n{state}\n").replace("Stuck.", "none")
    assert blocked_task.read_text(encoding="utf-8") == expected


@pytest.mark.rule("BLOCK-03")
def test_a_reset_of_a_blocked_task_removes_its_block_record(two_project_root, blocked_task):
    write.reset_item(OpsContext(kanban_root=two_project_root), PROJECT, TASK)

    assert _state(blocked_task) == "BACKLOG"
    assert "## Block Record" not in blocked_task.read_text(encoding="utf-8")


@pytest.mark.rule("TASK-17")
@pytest.mark.parametrize("patch", [False, True], ids=["no saved patch", "a saved patch"])
def test_a_reset_keeps_the_journal_of_a_plan_run_that_never_finished_and_clears_the_rest(
    two_project_root, blocked_task, patch
):
    artifacts = blocked_task.parent / "artifacts"
    artifacts.mkdir()
    files = {
        ".materializing.stopped": "CODER-20260115-003-page\n",
        ".materializing.finished": "CODER-20260115-004-guide\n",
        ".materialized.finished": "task_ids:\n  CODER-20260115-004-guide\n",
        ".materialized.other": "task_ids:\n",
        ".materializing.writing.tmp": "",
        "plan.json": "{}\n",
    }
    if patch:
        files["block-evidence/dirty.patch"] = "diff\n"
    for name, text in files.items():
        (artifacts / name).parent.mkdir(exist_ok=True)
        (artifacts / name).write_text(text, encoding="utf-8")

    write.reset_item(OpsContext(kanban_root=two_project_root), PROJECT, TASK)

    left = sorted(str(path.relative_to(artifacts)) for path in artifacts.rglob("*") if path.is_file())
    assert left == sorted([".materializing.stopped"] + (["block-evidence/dirty.patch"] if patch else []))
    assert (artifacts / ".materializing.stopped").read_text(encoding="utf-8") == "CODER-20260115-003-page\n"


@pytest.mark.rule("TASK-17")
def test_a_reset_that_keeps_artifacts_keeps_every_file(two_project_root, blocked_task):
    artifacts = blocked_task.parent / "artifacts"
    artifacts.mkdir()
    for name in (".materializing.finished", ".materialized.finished", "plan.json"):
        (artifacts / name).write_text("x\n", encoding="utf-8")

    write.reset_item(OpsContext(kanban_root=two_project_root), PROJECT, TASK, keep_artifacts=True)

    assert sorted(path.name for path in artifacts.iterdir()) == [
        ".materialized.finished",
        ".materializing.finished",
        "plan.json",
    ]


@pytest.mark.rule("TASK-05")
@pytest.mark.parametrize(
    ("end", "state_before", "state_after"),
    [
        pytest.param(write.close_item, "BLOCKED", "DONE", id="close"),
        pytest.param(write.wontdo_item, "BLOCKED", "WONT-DO", id="wontdo"),
        pytest.param(write.close_item, "DONE", "DONE", id="close-after-status-only-done"),
    ],
)
def test_ending_a_task_brings_its_queue_marker_and_no_other_to_x(
    two_project_root, blocked_task, end, state_before, state_after
):
    text = blocked_task.read_text(encoding="utf-8")
    blocked_task.write_text(text.replace("\nBLOCKED\n", f"\n{state_before}\n"), encoding="utf-8")
    queue = _queue(two_project_root).read_text(encoding="utf-8")

    end(OpsContext(kanban_root=two_project_root), PROJECT, TASK)

    assert _state(blocked_task) == state_after
    assert _queue(two_project_root).read_text(encoding="utf-8") == queue.replace(f"- [B] {TASK}", f"- [x] {TASK}")


@pytest.mark.rule("TASK-05")
def test_closing_a_task_as_wont_do_brings_its_queue_marker_to_x(two_project_root, blocked_task):
    write.close_item(OpsContext(kanban_root=two_project_root), PROJECT, TASK, state="wont-do")

    assert _state(blocked_task) == "WONT-DO"
    assert f"- [x] {TASK}\n" in _queue(two_project_root).read_text(encoding="utf-8")


# Bytes that are not UTF-8: a curly quote pasted from a Windows program (0x92) and a stray 0xFF.
_NOT_UTF8 = b"It\x92s slow \xff here.\n"


@pytest.mark.rule("TASK-18")
@pytest.mark.parametrize(("end", "state_after"), [(write.close_item, "DONE"), (write.wontdo_item, "WONT-DO")])
def test_ending_a_task_whose_status_holds_bytes_that_are_not_utf8_keeps_them(
    two_project_root, blocked_task, end, state_after
):
    blocked_task.write_bytes(blocked_task.read_bytes() + b"\n## Notes\n" + _NOT_UTF8)

    end(OpsContext(kanban_root=two_project_root), PROJECT, TASK)

    data = blocked_task.read_bytes()
    assert data.endswith(b"\n## Notes\n" + _NOT_UTF8)
    assert (read_section(data.decode("utf-8", "replace"), "State") or "").strip() == state_after
    assert f"- [x] {TASK}\n" in _queue(two_project_root).read_text(encoding="utf-8")


@pytest.mark.rule("TASK-18")
@pytest.mark.rule("TASK-12")
@pytest.mark.parametrize(("end", "state_after"), [(write.close_item, "DONE"), (write.wontdo_item, "WONT-DO")])
@pytest.mark.parametrize(
    "notes",
    [
        pytest.param(b"## Notes\r\nkeep me\r\n", id="crlf"),
        pytest.param(b"## Notes\r\nkeep me\n" + _NOT_UTF8.replace(b"\n", b"\r\n"), id="mixed-and-not-utf8"),
    ],
)
def test_ending_a_task_whose_status_has_windows_line_ends_changes_only_its_state(
    two_project_root, blocked_task, end, state_after, notes
):
    head = f"# Status\r\n\r\n## Task\r\n{TASK}\r\n\r\n## State\r\n".encode()
    blocked_task.write_bytes(head + b"BLOCKED\r\n\r\n" + notes)

    end(OpsContext(kanban_root=two_project_root), PROJECT, TASK)
    after = blocked_task.stat()
    end(OpsContext(kanban_root=two_project_root), PROJECT, TASK)

    assert blocked_task.read_bytes() == head + state_after.encode() + b"\r\n\r\n" + notes
    again = blocked_task.stat()
    assert (again.st_ino, again.st_mtime_ns) == (after.st_ino, after.st_mtime_ns)


@pytest.mark.rule("TASK-18")
def test_a_marker_write_keeps_a_byte_that_is_not_utf8_in_the_queue_reading_it_twice_and_starting_nothing(
    blocked_task, two_project_root, monkeypatch
):
    queue = _queue(two_project_root)
    queue.write_bytes(queue.read_bytes() + b"note: it\x92s\n")
    before = queue.read_bytes()
    reads = []
    read_text = pathlib.Path.read_text

    def counted_read(path, *args, **kwargs):
        if path == queue:
            reads.append(path)
        return read_text(path, *args, **kwargs)

    def no_process(*args, **kwargs):
        raise AssertionError(f"a marker write started a process: {args}")

    monkeypatch.setattr(pathlib.Path, "read_text", counted_read)
    monkeypatch.setattr(subprocess, "Popen", no_process)

    assert write.set_marker(queue, TASK, "W", keep_mode=True)

    assert queue.read_bytes() == before.replace(f"- [B] {TASK}".encode(), f"- [W] {TASK}".encode())
    # The unlocked read that finds the line and the read under the queue lock, as for a valid file.
    assert len(reads) == 2


# --- deleting a task, and finishing a delete that stopped -------------------


def _archived(root: pathlib.Path, key: str = TASK) -> pathlib.Path:
    return root / "archive" / PROJECT / "tasks" / key


def _interrupted_delete(root: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A forced delete of TASK that stops after the folder moved, before its queue line is removed."""

    def stop(*_args, **_kwargs):
        raise write.IoError("remove_marker: the disk is full")

    with monkeypatch.context() as patch:
        patch.setattr(write, "remove_marker", stop)
        with pytest.raises(write.IoError):
            write.delete_item(OpsContext(kanban_root=root), PROJECT, TASK, force=True)


@pytest.mark.rule("TASK-14")
@pytest.mark.parametrize("state", ["BACKLOG", "BLOCKED", "DONE"])
def test_a_delete_that_stopped_after_the_move_is_finished_by_the_same_delete(
    two_project_root, blocked_task, monkeypatch, state
):
    blocked_task.write_text(blocked_task.read_text(encoding="utf-8").replace("\nBLOCKED\n", f"\n{state}\n"))
    _interrupted_delete(two_project_root, monkeypatch)
    assert f"- [B] {TASK}" in _queue(two_project_root).read_text(encoding="utf-8")
    ctx = OpsContext(kanban_root=two_project_root)

    finished = write.delete_item(ctx, PROJECT, TASK, force=True)

    assert finished.path == _archived(two_project_root)
    queue = _queue(two_project_root).read_text(encoding="utf-8")
    assert TASK not in queue and "- [ ] CODER-20260115-002-second" in queue
    with pytest.raises(write.NotFound):
        write.delete_item(ctx, PROJECT, TASK, force=True)


@pytest.mark.rule("TASK-14")
def test_a_dry_run_on_a_delete_that_stopped_names_the_archived_folder_and_writes_nothing(
    two_project_root, blocked_task, monkeypatch
):
    _interrupted_delete(two_project_root, monkeypatch)
    before = _queue(two_project_root).read_bytes()

    found = write.delete_item(OpsContext(kanban_root=two_project_root), PROJECT, TASK, force=True, dry_run=True)

    assert found.path == _archived(two_project_root)
    assert _queue(two_project_root).read_bytes() == before


@pytest.mark.rule("TASK-14")
def test_a_key_that_names_nothing_live_or_archived_is_still_not_found(two_project_root, blocked_task):
    with pytest.raises(write.NotFound):
        write.delete_item(OpsContext(kanban_root=two_project_root), PROJECT, "CODER-20260115-009-never", force=True)


@pytest.mark.rule("CLEAN-15")
@pytest.mark.parametrize("state", ["BLOCKED", "DONE"])
def test_a_deleted_task_restored_and_reset_is_back_in_its_queue_at_open(two_project_root, blocked_task, state):
    from pgai_agent_kanban.archive.apply import restore

    blocked_task.write_text(blocked_task.read_text(encoding="utf-8").replace("\nBLOCKED\n", f"\n{state}\n"))
    ctx = OpsContext(kanban_root=two_project_root)

    write.delete_item(ctx, PROJECT, TASK, force=True)
    assert TASK not in _queue(two_project_root).read_text(encoding="utf-8")
    restore(PROJECT, TASK, kanban_root=two_project_root, log=lambda _line: None)
    assert _state(blocked_task) in ("DONE", "WONT-DO")
    assert write.queue_markers(_queue(two_project_root), TASK) == ["x"]
    write.reset_item(ctx, PROJECT, TASK)

    assert _state(blocked_task) == "BACKLOG"
    assert write.queue_markers(_queue(two_project_root), TASK) == [" "]


@pytest.mark.rule("CLEAN-15")
@pytest.mark.skipif(os.geteuid() == 0, reason="root ignores file modes")
@pytest.mark.parametrize("unwritable", ["archive", "queues"])
def test_a_delete_the_archive_cannot_take_changes_nothing(two_project_root, blocked_task, unwritable):
    archive = two_project_root / "archive" / PROJECT
    locked = archive if unwritable == "archive" else archive / "tasks" / "queues"
    locked.mkdir(parents=True)
    locked.chmod(0o555)
    status_before, queue_before = blocked_task.read_bytes(), _queue(two_project_root).read_bytes()
    try:
        with pytest.raises(write.IoError):
            write.delete_item(OpsContext(kanban_root=two_project_root), PROJECT, TASK, force=True)
    finally:
        locked.chmod(0o755)

    assert blocked_task.read_bytes() == status_before
    assert _queue(two_project_root).read_bytes() == queue_before


# --- resetting a closed bug or priority -------------------------------------

_CLOSED_BUG = (
    "# BUG-0001-login-fails\n\n## Status\ndone\n\n## Public ID\nKI-0.1.0.1\n\n## Affects\nv0.1.0\n\n"
    "{fixed_in}## Close Note\nShipped.\n"
)


@pytest.mark.rule("INTAKE-09")
@pytest.mark.parametrize(
    ("folder", "fixed_in"),
    [
        pytest.param("bugs", "## Fixed In\nv0.2.0\n\n", id="bug"),
        pytest.param("priority", "## Fixed In\nv0.2.0\n\n", id="priority"),
        pytest.param("bugs", "## Fixed In: v0.2.0\n\n", id="value-on-the-heading-line"),
    ],
)
def test_a_reset_empties_the_version_that_fixed_a_closed_item_and_keeps_every_other_section(root, folder, fixed_in):
    name = "BUG-0001-login-fails" if folder == "bugs" else "PRIORITY-0001-login-fails"
    item = root / "projects" / PROJECT / folder / f"{name}.md"
    item.write_text(_CLOSED_BUG.format(fixed_in=fixed_in), encoding="utf-8")

    write.reset_item(OpsContext(kanban_root=root), PROJECT, name)

    text = item.read_text(encoding="utf-8")
    assert (read_section(text, "Status") or "").strip() == "open"
    assert read_section(text, "Fixed In") is not None
    assert (read_section(text, "Fixed In") or "").strip() == ""
    for heading, body in (("Public ID", "KI-0.1.0.1"), ("Affects", "v0.1.0"), ("Close Note", "Shipped.")):
        assert (read_section(text, heading) or "").strip() == body


@pytest.mark.rule("INTAKE-09")
@pytest.mark.parametrize(
    "fixed_in",
    [
        pytest.param("", id="no-section"),
        pytest.param("## Fixed In\n\n", id="empty-section"),
        pytest.param("```\n## Fixed In\nv0.2.0\n```\n\n", id="sample-in-a-code-fence"),
    ],
)
def test_a_reset_of_an_item_with_no_fixed_in_version_changes_only_its_status(root, fixed_in):
    item = root / "projects" / PROJECT / "bugs" / "BUG-0001-login-fails.md"
    before = _CLOSED_BUG.format(fixed_in=fixed_in)
    item.write_text(before, encoding="utf-8")

    write.reset_item(OpsContext(kanban_root=root), PROJECT, "BUG-0001-login-fails")

    assert item.read_text(encoding="utf-8") == before.replace("## Status\ndone\n", "## Status\nopen\n")


@pytest.mark.rule("TASK-19")
@pytest.mark.parametrize(
    ("active_rc", "bundle_version", "told"),
    [
        pytest.param("v1.1.0", "v1.1.0", True, id="bundled-in-the-open-release"),
        pytest.param("none", "v1.1.0", False, id="no-open-release"),
        pytest.param("v1.1.0", "v1.2.0", False, id="bundled-in-another-version"),
    ],
)
def test_a_reset_of_a_running_bug_the_open_release_bundles_says_the_release_goes_on(
    tmp_path, capsys, active_rc, bundle_version, told
):
    sandbox = ArchiveSandbox(tmp_path, active_rc=active_rc)
    bug = sandbox.add_bug(1, "running")
    sandbox.add_requirement(bundle_version, "running", slug="bugfix-bundle-20260301", bundled=[bug])
    sandbox.add_queue_line("bug", bug.stem, marker="x")

    write.reset_item(OpsContext(kanban_root=sandbox.root), sandbox.project, bug.stem)

    err = capsys.readouterr().err
    told_line = f"  The open release v1.1.0 bundles this item and goes on; when v1.1.0 ships, {bug.stem} stays open."
    assert "WARNING: intake item has ## Status: running" in err
    assert (told_line in err.splitlines()) is told
    assert ("v1.1.0" in err) is told
    assert read_section(bug.read_text(encoding="utf-8"), "Status").strip() == "open"


@pytest.mark.rule("TASK-20")
def test_a_forced_delete_of_a_bundle_names_the_items_it_leaves_at_running(tmp_path, capsys):
    sandbox = ArchiveSandbox(tmp_path, active_rc="v1.1.0")
    login, logout, done = sandbox.add_bug(1, "running"), sandbox.add_bug(2, "running"), sandbox.add_bug(3, "done")
    bundle = sandbox.add_requirement("v1.1.0", "running", slug="bugfix-bundle", bundled=[login, logout, done])
    plain = sandbox.add_requirement("v1.2.0", "open", slug="feature")
    ctx = OpsContext(kanban_root=sandbox.root)

    write.delete_item(ctx, sandbox.project, plain.stem, force=True)
    assert capsys.readouterr().err == ""
    write.delete_item(ctx, sandbox.project, bundle.stem, force=True)

    assert capsys.readouterr().err.splitlines() == [
        f"delete_item: {bundle.name} lists 2 item(s) it leaves at running with no bundle: {login.stem}, {logout.stem}"
    ]
    assert not bundle.exists() and not plain.exists()
    assert [read_section(b.read_text(encoding="utf-8"), "Status").strip() for b in (login, logout)] == ["running"] * 2


@pytest.mark.rule("INTAKE-10")
@pytest.mark.parametrize(
    ("folder", "name"),
    [
        pytest.param("bugs", "BUG-0001-login-fails", id="bug"),
        pytest.param("requirements", "v0.2.0-login", id="requirements"),
    ],
)
def test_a_reset_of_an_intake_file_holding_bytes_that_are_not_utf8_reopens_it_and_keeps_every_other_byte(
    root, folder, name
):
    item = root / "projects" / PROJECT / folder / f"{name}.md"
    before = f"# {name}\n\n## Status\nrunning\n\n## Symptom\n".encode() + _NOT_UTF8
    item.write_bytes(before)

    write.reset_item(OpsContext(kanban_root=root), PROJECT, name)

    assert item.read_bytes() == before.replace(b"## Status\nrunning\n", b"## Status\nopen\n")


@pytest.mark.rule("INTAKE-10")
@pytest.mark.parametrize(
    ("change", "status_before", "status_after"),
    [
        pytest.param(lambda ctx, key: write.close_item(ctx, PROJECT, key, state="done"), "open", "done", id="close"),
        pytest.param(lambda ctx, key: write.reset_item(ctx, PROJECT, key), "running", "open", id="reset"),
    ],
)
def test_a_status_write_of_an_intake_file_with_windows_line_ends_keeps_them(root, change, status_before, status_after):
    item = root / "projects" / PROJECT / "bugs" / "BUG-0001-login-fails.md"
    before = f"# BUG-0001-login-fails\r\n\r\n## Status\r\n{status_before}\r\n\r\n## Symptom\r\nIt is slow.\r\n"
    item.write_bytes(before.encode())

    change(OpsContext(kanban_root=root), "BUG-0001-login-fails")

    assert item.read_bytes() == before.replace(f"\n{status_before}\r", f"\n{status_after}\r").encode()


@pytest.mark.rule("INTAKE-10")
def test_a_reset_of_a_file_with_no_status_heading_and_bytes_that_are_not_utf8_adds_the_heading_and_keeps_them(root):
    item = root / "projects" / PROJECT / "bugs" / "BUG-0001-login-fails.md"
    before = b"# BUG-0001-login-fails\n\n## Symptom\n" + _NOT_UTF8
    item.write_bytes(before)

    write.reset_item(OpsContext(kanban_root=root), PROJECT, "BUG-0001-login-fails")

    after = item.read_bytes()
    assert (read_section(after.decode("utf-8", "replace"), "Status") or "").strip() == "open"
    assert after.replace(b"\n## Status\nopen\n", b"", 1) == before


@pytest.mark.rule("INTAKE-10")
def test_a_close_note_carrying_a_byte_that_is_not_utf8_is_written_as_a_replacement_character(root):
    item = root / "projects" / PROJECT / "bugs" / "BUG-0001-login-fails.md"
    item.write_bytes(b"# BUG-0001-login-fails\n\n## Status\nopen\n\n## Symptom\n" + _NOT_UTF8)
    # A command-line argument reaches Python with such a byte as a lone surrogate.
    note = b"It\x92s fixed.".decode("utf-8", "surrogateescape")

    write.close_item(OpsContext(kanban_root=root), PROJECT, "BUG-0001-login-fails", state="done", note=note)

    after = item.read_bytes()
    assert after.endswith(b"## Symptom\n" + _NOT_UTF8)
    text = after.decode("utf-8", "replace")
    assert (read_section(text, "Status") or "").strip() == "done"
    assert (read_section(text, "Close Note") or "").strip() == "It\ufffds fixed."
    assert "It\ufffds fixed.".encode() in after


@pytest.mark.rule("DISP-04")
def test_a_reset_of_a_blocked_task_keeps_its_branch_and_marks_it_for_resume(
    two_project_root, blocked_task, throwaway_repo
):
    project_cfg = two_project_root / "projects" / PROJECT / "project.cfg"
    project_cfg.write_text(f"[project]\ndev_tree_path = {throwaway_repo.tree}\n", encoding="utf-8")
    branch = f"feature/{TASK}"
    throwaway_repo.git("checkout", "-q", "-b", branch)
    throwaway_repo.commit("a.txt", "one\n")
    tip = throwaway_repo.commit("a.txt", "two\n")
    throwaway_repo.git("checkout", "-q", "ai_main")

    write.reset_item(OpsContext(kanban_root=two_project_root), PROJECT, TASK)

    status = blocked_task.read_text(encoding="utf-8")
    assert _state(blocked_task) == "BACKLOG"
    assert throwaway_repo.git("rev-parse", f"refs/heads/{branch}") == tip
    assert (read_section(status, "Resume Mode") or "").strip() == "branch"


@pytest.mark.rule("DISP-04")
def test_a_reset_marks_the_prefixed_branch_of_a_project_for_resume(two_project_root, blocked_task, throwaway_repo):
    project_cfg = two_project_root / "projects" / PROJECT / "project.cfg"
    project_cfg.write_text(f"[project]\ndev_tree_path = {throwaway_repo.tree}\nbranch_prefix = ai_\n", encoding="utf-8")
    branch = f"ai_feature/{TASK}"
    throwaway_repo.git("checkout", "-q", "-b", branch)
    tip = throwaway_repo.commit("a.txt", "one\n")
    throwaway_repo.git("checkout", "-q", "ai_main")

    write.reset_item(OpsContext(kanban_root=two_project_root), PROJECT, TASK)

    assert throwaway_repo.git("rev-parse", f"refs/heads/{branch}") == tip
    assert (read_section(blocked_task.read_text(encoding="utf-8"), "Resume Mode") or "").strip() == "branch"


@pytest.mark.rule("DISP-04")
def test_a_forced_reset_puts_the_commits_of_a_detached_worktree_on_the_branch_it_resumes(
    two_project_root, blocked_task, throwaway_repo, tmp_path, monkeypatch
):
    monkeypatch.setenv("PGAI_WORKTREE_BASE", str(tmp_path / "worktrees"))
    project_cfg = two_project_root / "projects" / PROJECT / "project.cfg"
    project_cfg.write_text(f"[project]\ndev_tree_path = {throwaway_repo.tree}\n", encoding="utf-8")
    branch, worktree = f"feature/{TASK}", tmp_path / "worktrees" / PROJECT / TASK
    throwaway_repo.git("branch", branch)
    throwaway_repo.git("worktree", "add", "-q", "--detach", str(worktree), branch)
    throwaway_repo.git("-C", str(worktree), "commit", "-q", "--allow-empty", "-m", "work on no branch")
    tip = throwaway_repo.git("-C", str(worktree), "rev-parse", "HEAD")

    write.reset_item(OpsContext(kanban_root=two_project_root), PROJECT, TASK, force=True)

    assert not worktree.exists()
    assert throwaway_repo.git("rev-parse", f"refs/heads/{branch}") == tip
    assert (read_section(blocked_task.read_text(encoding="utf-8"), "Resume Mode") or "").strip() == "branch"


# --- a forced reset of a worktree that cannot be deleted in one step -----------

_not_as_root = pytest.mark.skipif(os.geteuid() == 0, reason="root ignores file modes")


class _Stopped(BaseException):
    """The reset was killed here (a restart of the host, a closed terminal)."""


@pytest.fixture
def stale_worktree(two_project_root, blocked_task, throwaway_repo, tmp_path, monkeypatch) -> pathlib.Path:
    """The path of TASK's worktree under the worktree base, which project-a's dev tree knows; nothing there yet."""
    monkeypatch.setenv("PGAI_WORKTREE_BASE", str(tmp_path / "worktrees"))
    project_cfg = two_project_root / "projects" / PROJECT / "project.cfg"
    project_cfg.write_text(f"[project]\ndev_tree_path = {throwaway_repo.tree}\n", encoding="utf-8")
    worktree = tmp_path / "worktrees" / PROJECT / TASK
    worktree.parent.mkdir(parents=True)
    yield worktree
    for top, folders, _files in os.walk(tmp_path):
        for name in [*folders, ""]:
            folder = os.path.join(top, name)
            if not os.path.islink(folder):
                os.chmod(folder, 0o755)


def _read_only_cache(worktree: pathlib.Path) -> None:
    """A package cache in *worktree* made read-only on purpose, two folders deep."""
    cache = worktree / ".cache" / "pkg"
    cache.mkdir(parents=True)
    (cache / "x.go").write_text("package x\n", encoding="utf-8")
    cache.chmod(0o555)
    cache.parent.chmod(0o555)


def _evidence(root: pathlib.Path) -> list[str]:
    folder = root / "projects" / PROJECT / "tasks" / TASK / "artifacts" / "block-evidence"
    return sorted(path.name for path in folder.glob("dirty*.patch"))


@_not_as_root
@pytest.mark.rule("TASK-16")
def test_a_forced_reset_moves_a_folder_git_does_not_read_as_a_worktree_aside_with_nothing_deleted(
    two_project_root, blocked_task, stale_worktree, capsys
):
    stale_worktree.mkdir()
    (stale_worktree / "wanted.txt").write_text("the operator wants this\n", encoding="utf-8")
    _read_only_cache(stale_worktree)

    write.reset_item(OpsContext(kanban_root=two_project_root), PROJECT, TASK, force=True)

    [aside] = stale_worktree.parent.glob(f"{TASK}.leftover-*")
    assert (aside / "wanted.txt").read_text(encoding="utf-8") == "the operator wants this\n"
    assert (aside / ".cache/pkg/x.go").is_file()
    assert not stale_worktree.exists()
    assert str(aside) in capsys.readouterr().err
    assert _state(blocked_task) == "BACKLOG"


@_not_as_root
@pytest.mark.rule("TASK-16")
def test_a_forced_reset_deletes_a_worktree_holding_a_folder_without_write_permission(
    two_project_root, blocked_task, stale_worktree, throwaway_repo
):
    throwaway_repo.git("worktree", "add", "-q", "-b", f"feature/{TASK}", str(stale_worktree))
    _read_only_cache(stale_worktree)
    ctx = OpsContext(kanban_root=two_project_root)

    write.reset_item(ctx, PROJECT, TASK, force=True)
    write.reset_item(ctx, PROJECT, TASK, force=True)

    assert sorted(path.name for path in stale_worktree.parent.iterdir()) == []
    assert str(stale_worktree) not in throwaway_repo.git("worktree", "list")
    assert _state(blocked_task) == "BACKLOG"


@pytest.mark.rule("TASK-16", "OVW-21")
@pytest.mark.parametrize("stop", ["before-the-rename", "while-the-renamed-folder-is-deleted"])
def test_a_forced_reset_run_again_after_a_stop_saves_nothing_twice_and_leaves_nothing_behind(
    two_project_root, blocked_task, stale_worktree, throwaway_repo, monkeypatch, stop
):
    throwaway_repo.git("worktree", "add", "-q", "-b", f"feature/{TASK}", str(stale_worktree))
    for number in range(5):
        throwaway_repo.git("-C", str(stale_worktree), "commit", "-q", "--allow-empty", "-m", f"work {number}")
    (stale_worktree / "base.txt").unlink()
    (stale_worktree / "new.txt").write_text("not committed\n", encoding="utf-8")
    ctx = OpsContext(kanban_root=two_project_root)

    def killed(*_args, **_kwargs):
        raise _Stopped

    with monkeypatch.context() as patch:
        if stop == "before-the-rename":
            patch.setattr(write.os, "rename", killed)
        else:
            patch.setattr(write, "_delete_folder_tree", killed)
        with pytest.raises(_Stopped):
            write.reset_item(ctx, PROJECT, TASK, force=True)
    write.reset_item(ctx, PROJECT, TASK, force=True)

    assert _evidence(two_project_root) == ["dirty.patch"]
    patch_text = (blocked_task.parent / "artifacts/block-evidence/dirty.patch").read_text(encoding="utf-8")
    assert "deleted file mode" in patch_text and "base.txt" in patch_text and "new.txt" in patch_text
    assert sorted(path.name for path in stale_worktree.parent.iterdir()) == []
    assert str(stale_worktree) not in throwaway_repo.git("worktree", "list")
    next_step = read_section(blocked_task.read_text(encoding="utf-8"), "Next Recommended Step") or ""
    assert "dirty.patch" in next_step and "dirty-2" not in next_step
    assert _state(blocked_task) == "BACKLOG"


@_not_as_root
@pytest.mark.rule("TASK-16")
def test_a_forced_reset_whose_worktree_cannot_be_renamed_ends_as_before(
    two_project_root, blocked_task, stale_worktree, throwaway_repo
):
    throwaway_repo.git("worktree", "add", "-q", "-b", f"feature/{TASK}", str(stale_worktree))
    stale_worktree.parent.chmod(0o555)
    status_before = blocked_task.read_bytes()

    with pytest.raises(OpsError):
        write.reset_item(OpsContext(kanban_root=two_project_root), PROJECT, TASK, force=True)

    assert stale_worktree.is_dir()
    assert blocked_task.read_bytes() == status_before


# --- the interval of a task's block -----------------------------------------


@pytest.mark.rule("BLOCK-11")
@pytest.mark.parametrize("verb", [write.close_item, write.wontdo_item, write.reset_item])
def test_an_operator_verb_that_ends_a_block_closes_the_tasks_interval_and_no_other(
    two_project_root, blocked_task, verb
):
    ledger = blocked_ledger.ledger_path_for_project(str(two_project_root), PROJECT)
    for source in (f"task:{TASK}", "halt:project"):
        blocked_ledger.append_block_start(ledger, "v1.2.3", source, "2026-01-15T10:00:00+00:00")

    verb(OpsContext(kanban_root=two_project_root), PROJECT, TASK)

    ended = {interval["source"]: interval["end"] is not None for interval in blocked_ledger.block_intervals(ledger)}
    assert ended == {f"task:{TASK}": True, "halt:project": False}


# --- the interval of a HALT -------------------------------------------------


@pytest.mark.rule("BLOCK-11")
@pytest.mark.parametrize(
    ("by_operator", "versions"),
    [
        pytest.param(False, ["v1.2.3"], id="chain-halt-that-outlived-its-rc"),
        pytest.param(True, ["v1.2.3"], id="operator-halt"),
        pytest.param(False, ["no-rc", "v1.2.3"], id="halt-that-spans-an-rc-opening"),
    ],
)
def test_lifting_a_halt_closes_every_interval_of_it_and_no_other(two_project_root, by_operator, versions):
    ctx = OpsContext(kanban_root=two_project_root)
    halt = two_project_root / "projects" / PROJECT / "HALT"
    if by_operator:
        write.halt(ctx, PROJECT)
    else:
        halt.write_text("the release stopped\n", encoding="utf-8")
    ledger = blocked_ledger.ledger_path_for_project(str(two_project_root), PROJECT)
    for version, source in [
        *((version, "halt:project") for version in versions),
        ("v1.2.3", f"task:{TASK}"),
    ]:
        blocked_ledger.append_block_start(ledger, version, source, "2026-01-15T10:00:00+00:00")

    write.unhalt(ctx, PROJECT)

    assert not halt.exists()
    *halts, task = blocked_ledger.block_intervals(ledger)
    assert [(interval["version"], interval["resolution_reason_code"]) for interval in halts] == [
        (version, "unhalt") for version in versions
    ]
    assert None not in [interval["end"] for interval in halts]
    assert task["end"] is None


@pytest.mark.rule("HALT-16")
@pytest.mark.parametrize(
    ("halted", "marker", "read_only"),
    [
        pytest.param(True, True, False, id="marker-goes-with-the-halt"),
        pytest.param(True, False, False, id="no-overwatch-folder-is-made"),
        pytest.param(True, True, True, id="a-marker-that-cannot-go-leaves-the-halt-removed"),
        pytest.param(False, True, False, id="no-halt-keeps-the-marker"),
    ],
)
def test_lifting_a_halt_removes_the_recovery_marker_that_describes_it(two_project_root, halted, marker, read_only):
    ctx = OpsContext(kanban_root=two_project_root)
    project_root = two_project_root / "projects" / PROJECT
    halt = project_root / "HALT"
    resolving = project_root / "overwatch" / "resolving.md"
    if halted:
        halt.write_text("the release stopped\n", encoding="utf-8")
    shutil.rmtree(resolving.parent, ignore_errors=True)  # the fixture root may carry one
    if marker:
        resolving.parent.mkdir()
        resolving.write_text("lane: A\nattempt: 1\nversion: v1.0.1\nstarted_at: 2026-01-15T10:00:00Z\n")
    if read_only:
        resolving.parent.chmod(0o555)

    try:
        write.unhalt(ctx, PROJECT)
        kept = resolving.exists()
    finally:
        if read_only:
            resolving.parent.chmod(0o755)

    assert not halt.exists()
    assert kept == (marker and (read_only or not halted))
    assert resolving.parent.exists() == marker


# --- the integration test level ---------------------------------------------

LEVEL_CFG = """\
# the project's own notes
[project]
project_name = project-a
integration_tests = not this one

[testing]
# how much to run
integration_tests = off
other_key   =  kept as typed

[versioning]
max_patch = 99
"""


def _set_level(root: pathlib.Path, before: bytes, level: str) -> pathlib.Path:
    """Set *level* in a project.cfg that holds *before*; the file."""
    project_cfg = root / "projects" / PROJECT / "project.cfg"
    project_cfg.write_bytes(before)
    project_cfg.chmod(0o640)
    write.set_integration_tests(OpsContext(kanban_root=root), PROJECT, level=level)
    assert stat.S_IMODE(project_cfg.stat().st_mode) == 0o640
    return project_cfg


@pytest.mark.rule("TEST-20")
@pytest.mark.parametrize(
    ("before", "added_at_the_end"),
    [
        pytest.param(LEVEL_CFG, "", id="plain"),
        pytest.param(
            LEVEL_CFG.replace("= off", "= off  # for this week"),
            "",
            id="comment-behind-the-value",
        ),
        pytest.param(
            LEVEL_CFG.replace("\n", "\r\n"),
            "",
            id="crlf-line-ends",
        ),
        pytest.param(
            "[testing]\nintegration_tests = off\n[versioning]\nmax_patch = 99",
            "\n",
            id="no-newline-at-the-end",
        ),
    ],
)
def test_a_new_level_replaces_the_old_one_in_place_and_changes_no_other_byte(
    two_project_root, before, added_at_the_end
):
    project_cfg = _set_level(two_project_root, before.encode(), "full")

    expected = before.replace("integration_tests = off", "integration_tests = full") + added_at_the_end
    assert project_cfg.read_bytes().decode() == expected


@pytest.mark.rule("TEST-20")
def test_a_level_without_a_testing_section_is_appended_with_the_section(
    two_project_root,
):
    before = b"# notes\n[project]\nproject_name = project-a\n"

    project_cfg = _set_level(two_project_root, before, "full")

    after = project_cfg.read_bytes()
    assert after.startswith(before)
    assert after.removeprefix(before).split(b"\n") == [
        b"",
        b"[testing]",
        b"integration_tests = full",
        b"",
    ]
