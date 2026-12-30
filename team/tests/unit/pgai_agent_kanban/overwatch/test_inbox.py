"""Tests of the operator inbox: its IDs, its writes, its answers and how it reads and rewrites the file."""

from __future__ import annotations

import os
import pathlib
import types

import pytest

from pgai_agent_kanban.ops.context import OpsContext
from pgai_agent_kanban.ops.locks import acquire_lock
from pgai_agent_kanban.overwatch import inbox

PROJECT = "project-a"

_REQUIRED_FIELDS = (
    "- **Date:** 2026-01-01T10:00:00+00:00\n"
    "- **Source:** {source}\n"
    "- **Question:** Keep it?\n"
    "- **Meanwhile:** Left it.\n"
    "- **How to answer:** Answer keep or cancel.\n"
)


def _entry(number: int, source: str = "rc:v1.2.3") -> str:
    """One inbox entry in the shape docs/overwatch.md shows."""
    return f"### INBOX-{number:04d}\n{_REQUIRED_FIELDS.format(source=source)}"


def _inbox_text(open_entries: str = "", done_entries: str = "") -> str:
    return f"# Operator inbox\n\n## Open\n\n{open_entries}\n## Done\n\n{done_entries}"


def _write(ctx: OpsContext, project: str = PROJECT, **changes: object) -> inbox.InboxEntry:
    """Write one entry with every required value, *changes* replacing any of them."""
    values: dict = {
        "source": "rc:v1.2.3",
        "question": "Keep it?",
        "meanwhile": "Left it.",
        "how_to_answer": "Answer keep or cancel.",
    }
    return inbox.write_entry(ctx, project, **(values | changes))


def _files(root: pathlib.Path) -> dict[str, bytes]:
    return {str(path.relative_to(root)): path.read_bytes() for path in root.rglob("*") if path.is_file()}


def _ids(entries: tuple[inbox.InboxEntry, ...]) -> list[str]:
    return [entry.entry_id for entry in entries]


@pytest.fixture
def ctx(two_project_root: pathlib.Path) -> OpsContext:
    return OpsContext(kanban_root=two_project_root)


@pytest.fixture
def inbox_file(ctx: OpsContext) -> pathlib.Path:
    """Where project-a's inbox lives; nothing is there until a test writes it."""
    return ctx.kanban_root / "projects" / PROJECT / "operator-inbox.md"


# ---------------------------------------------------------------------------
# One file per project, atomic writes under the lock, entry IDs
# ---------------------------------------------------------------------------


@pytest.mark.rule("INBOX-01")
def test_a_missing_file_is_an_empty_inbox(ctx: OpsContext, inbox_file: pathlib.Path) -> None:
    assert inbox.read_inbox(ctx, PROJECT) == inbox.Inbox(open=(), done=())
    assert not inbox_file.exists()


@pytest.mark.rule("INBOX-01")
def test_each_project_has_its_own_file_and_counts_its_own_ids(ctx: OpsContext) -> None:
    written = [_write(ctx, "project-a"), _write(ctx, "project-a"), _write(ctx, "project-b")]

    assert _ids(tuple(written)) == ["INBOX-0001", "INBOX-0002", "INBOX-0001"]
    for project, count in (("project-a", 2), ("project-b", 1)):
        text = (ctx.kanban_root / "projects" / project / "operator-inbox.md").read_text(encoding="utf-8")
        assert text.count("### INBOX-") == count


@pytest.mark.rule("INBOX-01")
@pytest.mark.parametrize(
    ("open_number", "done_number", "expected"),
    [pytest.param(9, 2, "INBOX-0010", id="highest-is-open"), pytest.param(2, 9, "INBOX-0010", id="highest-is-done")],
)
def test_a_new_id_follows_the_highest_in_either_section(
    ctx: OpsContext, inbox_file: pathlib.Path, open_number: int, done_number: int, expected: str
) -> None:
    inbox_file.write_text(_inbox_text(_entry(open_number), _entry(done_number)), encoding="utf-8")

    assert _write(ctx).entry_id == expected


@pytest.mark.rule("INBOX-01")
@pytest.mark.parametrize("spelling", ["INBOX-0007", "inbox_7", "7"])
def test_every_spelling_of_an_id_names_the_same_entry(ctx: OpsContext, inbox_file: pathlib.Path, spelling: str) -> None:
    inbox_file.write_text(_inbox_text(_entry(6) + "\n" + _entry(7)), encoding="utf-8")

    inbox.answer_entry(ctx, PROJECT, spelling, "keep")

    assert {entry.entry_id: entry.answer for entry in inbox.list_open(ctx, PROJECT)} == {
        "INBOX-0006": "",
        "INBOX-0007": "keep",
    }


@pytest.mark.rule("INBOX-01")
def test_two_writers_at_once_both_keep_their_entry(
    ctx: OpsContext, inbox_file: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The first writer holds the lock and writes its entry only once the second one is waiting."""
    first = acquire_lock(
        inbox.inbox_lock_path(ctx, PROJECT), holder="first-writer", pid=os.getpid(), op="inbox write", task="none"
    )

    def first_writer_finishes(_seconds: float) -> None:
        inbox_file.write_text(_inbox_text(_entry(1, source="first-writer")), encoding="utf-8")
        first.release()

    monkeypatch.setattr(inbox, "time", types.SimpleNamespace(monotonic=lambda: 0.0, sleep=first_writer_finishes))

    _write(ctx, source="second-writer")

    assert [(entry.entry_id, entry.source) for entry in inbox.list_open(ctx, PROJECT)] == [
        ("INBOX-0001", "first-writer"),
        ("INBOX-0002", "second-writer"),
    ]


@pytest.mark.rule("INBOX-01")
@pytest.mark.parametrize(
    "change",
    [
        pytest.param(lambda ctx: _write(ctx), id="write"),
        pytest.param(lambda ctx: inbox.answer_entry(ctx, PROJECT, "1", "keep"), id="answer"),
        pytest.param(lambda ctx: inbox.close_entry(ctx, PROJECT, "1"), id="close"),
    ],
)
def test_no_change_is_written_while_another_writer_holds_the_lock(
    ctx: OpsContext, inbox_file: pathlib.Path, monkeypatch: pytest.MonkeyPatch, change
) -> None:
    inbox_file.write_text(_inbox_text(_entry(1)), encoding="utf-8")
    before = inbox_file.read_bytes()
    monkeypatch.setattr(inbox, "LOCK_WAIT_SECONDS", 0.0)
    lock_file = inbox_file.parent / "locks" / f"operator-inbox-{PROJECT}.lock"

    with acquire_lock(lock_file, holder="other-writer", pid=os.getpid(), op="inbox write", task="none"):
        with pytest.raises(inbox.InboxError):
            change(ctx)

    assert inbox_file.read_bytes() == before


@pytest.mark.rule("INBOX-01")
def test_a_reader_with_the_file_open_sees_a_whole_inbox_across_a_write(
    ctx: OpsContext, inbox_file: pathlib.Path
) -> None:
    before = _inbox_text(_entry(1))
    inbox_file.write_text(before, encoding="utf-8")

    with inbox_file.open(encoding="utf-8") as reader:
        _write(ctx)
        assert reader.read() == before

    assert _ids(inbox.list_open(ctx, PROJECT)) == ["INBOX-0001", "INBOX-0002"]


@pytest.mark.rule("INBOX-01")
def test_a_write_that_fails_leaves_the_previous_file_whole(
    ctx: OpsContext, inbox_file: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    inbox_file.write_text(_inbox_text(_entry(1)), encoding="utf-8")
    before = _files(inbox_file.parent)

    def disk_full(*_args: object, **_kwargs: object) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(os, "replace", disk_full)
    with pytest.raises(inbox.InboxIoError):
        _write(ctx)

    assert _files(inbox_file.parent) == before


# ---------------------------------------------------------------------------
# Answering and closing
# ---------------------------------------------------------------------------


def _item(ctx: OpsContext, folder: str, name: str, status: str) -> pathlib.Path:
    """A bug or priority file of project-a at *status*."""
    path = ctx.kanban_root / "projects" / PROJECT / folder / f"{name}.md"
    path.parent.mkdir(exist_ok=True)
    path.write_text(f"# {name}\n\n## Status\n{status}\n\n## Description\nThe mirror is down.\n", encoding="utf-8")
    return path


def _section(path: pathlib.Path, heading: str) -> str:
    """The body of ``## <heading>`` in *path*."""
    _before, _heading, rest = path.read_text(encoding="utf-8").partition(f"## {heading}\n")
    return rest.split("\n## ", 1)[0].strip()


@pytest.mark.rule("INBOX-02")
@pytest.mark.parametrize(
    ("folder", "name", "status", "status_after"),
    [
        pytest.param("bugs", "BUG-0001-slow-mirror", "needs-operator", "open", id="parked-bug"),
        pytest.param("priority", "PRIORITY-0001-slow-mirror", "needs-operator", "open", id="parked-priority"),
        pytest.param("bugs", "BUG-0001-slow-mirror", "running", "running", id="bug-not-parked"),
    ],
)
def test_an_answer_about_an_item_is_added_to_it_and_reopens_a_parked_one(
    ctx: OpsContext, inbox_file: pathlib.Path, fixed_clock, folder: str, name: str, status: str, status_after: str
) -> None:
    item = _item(ctx, folder, name, status)
    inbox_file.write_text(_inbox_text(_entry(3, source=name)), encoding="utf-8")

    inbox.answer_entry(ctx, PROJECT, "INBOX-0003", "mirror fixed", now=fixed_clock.now)

    assert _section(item, "Status") == status_after
    recorded = _section(item, "Operator Answers")
    assert "mirror fixed" in recorded
    assert "INBOX-0003" in recorded
    assert "2026-01-15T12:00:00" in recorded
    assert _section(item, "Description") == "The mirror is down."


@pytest.mark.rule("INBOX-02")
@pytest.mark.parametrize("source", ["rc:v1.2.3", "CODER-20260101-001-fix-mirror"])
def test_an_answer_about_anything_else_changes_only_the_inbox(
    ctx: OpsContext, inbox_file: pathlib.Path, source: str
) -> None:
    _item(ctx, "bugs", "BUG-0001-slow-mirror", "needs-operator")
    task = inbox_file.parent / "tasks" / "CODER-20260101-001-fix-mirror"
    task.mkdir()
    (task / "status.md").write_text("# Status\n\n## State\nBLOCKED\n\n## Needs Human\nyes\n", encoding="utf-8")
    inbox_file.write_text(_inbox_text(_entry(1, source=source)), encoding="utf-8")
    before = _files(ctx.kanban_root)

    inbox.answer_entry(ctx, PROJECT, "INBOX-0001", "keep")

    after = _files(ctx.kanban_root)
    assert {name for name in before | after if before.get(name) != after.get(name)} == {
        f"projects/{PROJECT}/operator-inbox.md"
    }


@pytest.mark.rule("INBOX-02")
def test_a_second_answer_replaces_the_first_and_the_entry_stays_open(ctx: OpsContext, inbox_file: pathlib.Path) -> None:
    inbox_file.write_text(_inbox_text(_entry(1)), encoding="utf-8")

    inbox.answer_entry(ctx, PROJECT, "INBOX-0001", "keep")
    inbox.answer_entry(ctx, PROJECT, "INBOX-0001", "cancel")

    assert [entry.answer for entry in inbox.list_open(ctx, PROJECT)] == ["cancel"]
    assert "- **Answer:** keep" not in inbox_file.read_text(encoding="utf-8")


@pytest.mark.rule("INBOX-02")
def test_closing_moves_the_entry_to_done_with_its_answer(ctx: OpsContext, inbox_file: pathlib.Path) -> None:
    inbox_file.write_text(_inbox_text(_entry(1) + "\n" + _entry(2)), encoding="utf-8")
    inbox.answer_entry(ctx, PROJECT, "INBOX-0001", "keep")

    inbox.close_entry(ctx, PROJECT, "INBOX-0001")

    after = inbox.read_inbox(ctx, PROJECT)
    assert _ids(after.open) == ["INBOX-0002"]
    assert [(entry.entry_id, entry.answer) for entry in after.done] == [("INBOX-0001", "keep")]


# ---------------------------------------------------------------------------
# Refusals: three parts on stderr, the documented exit code, nothing written
# ---------------------------------------------------------------------------


@pytest.mark.rule("INBOX-03")
@pytest.mark.parametrize(
    ("arguments", "exit_code"),
    [
        pytest.param(["answer", "--id", "INBOX-0001", "--answer", " "], 2, id="empty-answer"),
        pytest.param(["close", "--id", "first"], 2, id="malformed-id"),
        pytest.param(["answer", "--id", "INBOX-0002", "--answer", "keep"], 2, id="answer-already-closed"),
        pytest.param(["close", "--id", "INBOX-0002"], 2, id="close-already-closed"),
        pytest.param(["close", "--id", "INBOX-0009"], 3, id="no-such-entry"),
    ],
)
def test_a_refused_change_says_why_and_writes_nothing(
    ctx: OpsContext, inbox_file: pathlib.Path, capsys: pytest.CaptureFixture[str], arguments: list[str], exit_code: int
) -> None:
    inbox_file.write_text(_inbox_text(_entry(1), _entry(2)), encoding="utf-8")
    before = inbox_file.read_bytes()

    code = inbox.main([*arguments, "--project", PROJECT, "--kanban-root", str(ctx.kanban_root)])

    assert code == exit_code
    _assert_three_part_refusal(capsys)
    assert inbox_file.read_bytes() == before


@pytest.mark.rule("INBOX-03")
@pytest.mark.parametrize("broken", ["inbox-file", "lock-folder"])
def test_a_file_or_lock_that_cannot_be_used_exits_four_and_writes_nothing(
    ctx: OpsContext, inbox_file: pathlib.Path, capsys: pytest.CaptureFixture[str], broken: str
) -> None:
    inbox_file.write_text(_inbox_text(_entry(1)), encoding="utf-8")
    if broken == "inbox-file":
        inbox_file.write_bytes(b"## Open\n\n\xff\xfe not text\n")
    else:
        (inbox_file.parent / "locks").write_text("a file where the lock folder belongs\n", encoding="utf-8")
    before = inbox_file.read_bytes()

    code = inbox.main(["close", "--id", "INBOX-0001", "--project", PROJECT, "--kanban-root", str(ctx.kanban_root)])

    assert code == 4
    _assert_three_part_refusal(capsys)
    assert inbox_file.read_bytes() == before


def _assert_three_part_refusal(capsys: pytest.CaptureFixture[str]) -> None:
    captured = capsys.readouterr()
    assert captured.out == ""
    parts = dict(line.split(":", 1) for line in captured.err.splitlines() if ":" in line)
    assert [name for name in ("error", "message", "remedy") if not parts.get(name, "").strip()] == []


# ---------------------------------------------------------------------------
# The same notice again
# ---------------------------------------------------------------------------


@pytest.mark.rule("INBOX-04")
def test_a_repeated_notice_reuses_only_the_open_entry_with_its_source_and_question(ctx: OpsContext) -> None:
    notices = [
        {"source": "rc:v1.2.3", "question": "Push it?"},
        {"source": "rc:v1.2.3", "question": "Push it?", "meanwhile": "Tried again."},
        {"source": "rc:v1.2.3", "question": "Tag it?"},
        {"source": "rc:v1.2.4", "question": "Push it?"},
    ]

    written = [_write(ctx, once=True, **notice).entry_id for notice in notices]

    assert written == ["INBOX-0001", "INBOX-0001", "INBOX-0002", "INBOX-0003"]
    assert _ids(inbox.list_open(ctx, PROJECT)) == ["INBOX-0001", "INBOX-0002", "INBOX-0003"]


@pytest.mark.rule("INBOX-04")
def test_a_notice_whose_entry_was_closed_is_open_again_when_it_is_repeated(ctx: OpsContext) -> None:
    _write(ctx, once=True)
    inbox.close_entry(ctx, PROJECT, "INBOX-0001")

    _write(ctx, once=True)

    assert _ids(inbox.list_open(ctx, PROJECT)) == ["INBOX-0002"]


@pytest.mark.rule("INBOX-01", "INBOX-04")
def test_two_writers_of_one_notice_at_once_leave_one_entry(
    ctx: OpsContext, inbox_file: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The first writer holds the lock and writes the notice only once the second one is waiting."""
    first = acquire_lock(
        inbox.inbox_lock_path(ctx, PROJECT), holder="first-writer", pid=os.getpid(), op="inbox write", task="none"
    )

    def first_writer_finishes(_seconds: float) -> None:
        inbox_file.write_text(_inbox_text(_entry(1)), encoding="utf-8")
        first.release()

    monkeypatch.setattr(inbox, "time", types.SimpleNamespace(monotonic=lambda: 0.0, sleep=first_writer_finishes))

    _write(ctx, once=True)

    assert _ids(inbox.list_open(ctx, PROJECT)) == ["INBOX-0001"]


# ---------------------------------------------------------------------------
# Reading liberally, rewriting only what is the inbox's own
# ---------------------------------------------------------------------------


@pytest.mark.rule("INBOX-05")
def test_text_outside_the_two_sections_survives_every_change_byte_for_byte(
    ctx: OpsContext, inbox_file: pathlib.Path
) -> None:
    title = "#  My own title  \n\nA note\twith odd   spacing. \n\n\n"
    between = "## House rules\n\n* rule one  \n\n\n   indented\n\n"
    end = "## Links\n\n+ a link \n\n\n"
    inbox_file.write_text(
        f"{title}## Open\n\n{_entry(1)}\n{between}## Done\n\n{_entry(2)}\n{end}", encoding="utf-8", newline=""
    )

    _write(ctx)
    inbox.answer_entry(ctx, PROJECT, "INBOX-0001", "keep")
    inbox.close_entry(ctx, PROJECT, "INBOX-0001")

    text = inbox_file.read_bytes().decode("utf-8")
    assert text.startswith(title + "## Open\n")
    assert between + "## Done\n" in text
    assert text.endswith("\n" + end)


@pytest.mark.rule("INBOX-05")
def test_unknown_text_inside_the_sections_survives_a_change(ctx: OpsContext, inbox_file: pathlib.Path) -> None:
    unknown = {
        "open note": "Ask the platform team first.",
        "open bullet": "- **Ticket:** OPS-12 (keep `this`)",
        "done note": "Closed ones stay for the audit.",
        "done paragraph": "See the runbook, page 4.",
    }
    inbox_file.write_text(
        _inbox_text(
            f"{unknown['open note']}\n\n{_entry(1)}{unknown['open bullet']}\n",
            f"{unknown['done note']}\n\n{_entry(2)}\n{unknown['done paragraph']}\n",
        ),
        encoding="utf-8",
    )

    _write(ctx)

    lines = inbox_file.read_text(encoding="utf-8").splitlines()
    assert {name: lines.count(line) for name, line in unknown.items()} == dict.fromkeys(unknown, 1)
    assert lines.index(unknown["open note"]) < lines.index("### INBOX-0001") < lines.index(unknown["open bullet"])
    assert lines.index(unknown["open bullet"]) < lines.index("## Done") < lines.index(unknown["done note"])
    assert lines.index("### INBOX-0002") < lines.index(unknown["done paragraph"])


def _entry_lines(text: str, entry_id: str) -> list[str]:
    """The lines of entry *entry_id* in inbox *text*, from its heading to the next heading."""
    lines = text.splitlines()
    start = lines.index(f"### {entry_id}") + 1
    end = next((at for at in range(start, len(lines)) if lines[at].startswith(("### ", "## "))), len(lines))
    return lines[start:end]


@pytest.mark.rule("INBOX-05")
@pytest.mark.parametrize(
    "block",
    [
        pytest.param(
            "- **Source:** rc:v1.2.3\n- **Ticket:** OPS-12\n- **Question:** Keep it?\n",
            id="bullet-between-fields",
        ),
        pytest.param("\nFirst paragraph.\n\nSecond paragraph.\n", id="paragraphs-in-an-entry"),
    ],
)
def test_the_words_of_unknown_text_in_an_entry_survive_a_rewrite_inside_that_entry(
    ctx: OpsContext, inbox_file: pathlib.Path, block: str
) -> None:
    fields = _entry(1)
    if "Ticket" in block:
        fields = fields.replace("- **Source:** rc:v1.2.3\n- **Question:** Keep it?\n", block)
    else:
        fields += block
    inbox_file.write_text(_inbox_text(fields), encoding="utf-8")

    _write(ctx)

    entry = _entry_lines(inbox_file.read_text(encoding="utf-8"), "INBOX-0001")
    written = [line for line in block.splitlines() if line.strip()]
    assert {line: entry.count(line) for line in written} == dict.fromkeys(written, 1)


_LABELS = ("Date", "Source", "Question", "Meanwhile", "How to answer", "Answer")
_VALUES = ("2026-01-01T10:00:00+00:00", "rc:v1.2.3", "Keep it?", "Left it.", "Say keep.", "keep")


def _spelled(form: str, labels: tuple[str, ...] = _LABELS) -> str:
    return "".join(form.format(label=label, value=value) + "\n" for label, value in zip(labels, _VALUES, strict=True))


@pytest.mark.rule("INBOX-05")
@pytest.mark.parametrize(
    "fields",
    [
        pytest.param(_spelled("- {label}: {value}"), id="plain-labels"),
        pytest.param(_spelled("* **{label}:** {value}", tuple(label.upper() for label in _LABELS)), id="upper-case"),
        pytest.param(
            _spelled(
                "+ {label}: {value}",
                ("date", "source task or RC", "question", "what OVERWATCH did meanwhile", "how to answer", "answer"),
            ),
            id="longer-names",
        ),
        pytest.param(_spelled("- **{label}:** {value}").replace("\n", "\r\n"), id="crlf"),
    ],
)
def test_every_accepted_spelling_of_the_fields_reads_the_same(
    ctx: OpsContext, inbox_file: pathlib.Path, fields: str
) -> None:
    newline = "\r\n" if "\r\n" in fields else "\n"
    text = _inbox_text("### INBOX-0001\n").replace("\n", newline)
    heading = f"### INBOX-0001{newline}"
    inbox_file.write_bytes(text.replace(heading, heading + fields).encode("utf-8"))

    (entry,) = inbox.list_open(ctx, PROJECT)

    read = (entry.date, entry.source, entry.question, entry.meanwhile, entry.how_to_answer, entry.answer)
    assert read == _VALUES
    assert entry.extra == ()
