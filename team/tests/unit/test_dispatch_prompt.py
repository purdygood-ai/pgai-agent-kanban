"""
test_dispatch_prompt.py
=======================
The dispatch prompt files, hand-over text, session ids and stack file:
``pgai_agent_kanban.lib.dispatch_prompt``.

Covered behaviour:

  * the body splits at line ends into parts of at most 40,000 bytes and
    1,500 lines whose in-order join is byte-identical to the body; a body of
    5,000 short lines gives parts of at most 1,500 lines; a line over
    40,000 bytes is cut at UTF-8 boundaries, so every part decodes;
  * part files are named dispatch-prompt.md, dispatch-prompt.2.md, ...;
  * ``write`` prints each part path, the byte count and the sha256, and a
    shorter write into the same folder removes the leftover parts;
  * a write that fails leaves no prompt file behind, and on the command
    line exits non-zero naming the folder and the OS error on stderr;
  * ``handover`` prints the hand-over text, matching the checked-in goldens
    for a one-part and a three-part case, and refuses empty or multi-line
    arguments;
  * ``session-id`` prints a fresh version 4 UUID;
  * a session ids file line reads as its id and start time, ``unknown``
    as an empty id; ``fill_session_id`` puts an id on the last line written
    with an empty id and the given start time, writes ``unknown`` for a
    blank or multi-line id, and changes nothing when no line matches;
  * ``stack`` writes each file's contents in argument order, each after a
    ``# File: <absolute path>`` line (a relative argument recorded as its
    absolute path), and prints the path, byte count and sha256; a file that
    cannot be read, or an OUT that cannot be written, exits 1 with one
    stderr line naming the path and leaves no OUT behind;
  * ``--help`` lists every verb, run as a module and by file path.

Every prompt folder is under pytest's tmp_path. Subprocesses run with an
environment built from an explicit set and a throwaway HOME.
"""

from __future__ import annotations

import hashlib
import os
import pathlib
import subprocess
import sys
import uuid

import pytest

from pgai_agent_kanban.lib import dispatch_prompt
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env

_TEAM_DIR = pathlib.Path(__file__).resolve().parents[2]
_MODULE = "pgai_agent_kanban.lib.dispatch_prompt"
_MODULE_FILE = _TEAM_DIR / "pgai_agent_kanban" / "lib" / "dispatch_prompt.py"
_GOLDEN_DIR = _TEAM_DIR / "tests" / "fixtures" / "golden"

_MAX_BYTES = 40_000
_MAX_LINES = 1_500


def _run(tmp_path: pathlib.Path, *args: str, stdin: bytes = b"", by_path: bool = False) -> subprocess.CompletedProcess:
    """Run the module's command line; by path with no PYTHONPATH when *by_path*."""
    extra_env = {} if by_path else {"PYTHONPATH": str(_TEAM_DIR)}
    env = build_scrubbed_env(home_dir=tmp_path / "home", extra_env=extra_env)
    command = [sys.executable, str(_MODULE_FILE)] if by_path else [sys.executable, "-m", _MODULE]
    return subprocess.run(
        [*command, *args],
        input=stdin,
        capture_output=True,
        env=env,
        cwd=str(tmp_path),
        timeout=60,
        check=False,
    )


def _logs_dir(tmp_path: pathlib.Path) -> pathlib.Path:
    """An empty prompt folder of its own (fixtures may put files in tmp_path)."""
    folder = tmp_path / "logs"
    folder.mkdir()
    return folder


def _prompt_files(folder: pathlib.Path) -> list[str]:
    return sorted(p.name for p in folder.iterdir() if p.name.startswith("dispatch-prompt"))


def _short_lines(count: int) -> bytes:
    return b"".join(f"line {i} of the body\n".encode() for i in range(count))


def _mixed_body() -> bytes:
    """About 140 KB: short lines, long lines, multi-byte text and a line over
    the part byte limit."""
    chunks = [_short_lines(2_000), ("é€😀 " * 3_000 + "\n").encode()]
    chunks += [("x" * 900 + "\n").encode() for _ in range(40)]
    chunks.append(("€" * 15_000 + "\n").encode())
    return b"".join(chunks)


# ---------------------------------------------------------------------------
# Splitting
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "body",
    [
        b"",
        b"one line, no newline",
        b"\n\n\n",
        _short_lines(5_000),
        _mixed_body(),
        _short_lines(10) + b"tail without a newline",
    ],
    ids=["empty", "no-newline", "blank-lines", "5000-short-lines", "mixed-140k", "unterminated-tail"],
)
def test_parts_join_to_the_body_within_the_limits(body: bytes) -> None:
    parts = dispatch_prompt.split_body(body)
    assert b"".join(parts) == body
    assert parts
    for part in parts:
        assert len(part) <= _MAX_BYTES
        assert part.count(b"\n") <= _MAX_LINES


def test_parts_end_at_line_ends() -> None:
    body = _short_lines(5_000) + ("y" * 1_000 + "\n").encode() * 100
    parts = dispatch_prompt.split_body(body)
    assert len(parts) > 1
    assert all(part.endswith(b"\n") for part in parts)


def test_five_thousand_short_lines_give_parts_of_at_most_1500_lines() -> None:
    parts = dispatch_prompt.split_body(_short_lines(5_000))
    assert [part.count(b"\n") for part in parts] == [1_500, 1_500, 1_500, 500]


def test_byte_limit_splits_before_the_line_limit() -> None:
    body = ("z" * 99 + "\n").encode() * 1_000
    parts = dispatch_prompt.split_body(body)
    assert [len(part) for part in parts] == [40_000, 40_000, 20_000]


def test_a_line_over_the_byte_limit_is_cut_at_utf8_boundaries() -> None:
    # 3-byte characters: 40,000 is not a multiple of 3, so a plain byte cut
    # would land inside a character.
    long_line = ("€" * 30_000 + "\n").encode()
    body = b"before\n" + long_line + b"after\n"
    parts = dispatch_prompt.split_body(body)
    assert b"".join(parts) == body
    assert parts[0] == b"before\n"
    for part in parts:
        assert len(part) <= _MAX_BYTES
        part.decode("utf-8")  # raises on a cut inside a character
    assert parts[1] == "€".encode() * 13_333


def test_empty_body_gives_one_empty_part() -> None:
    assert dispatch_prompt.split_body(b"") == [b""]


@pytest.mark.parametrize(
    ("index", "name"),
    [(1, "dispatch-prompt.md"), (2, "dispatch-prompt.2.md"), (12, "dispatch-prompt.12.md")],
)
def test_part_file_names(index: int, name: str) -> None:
    assert dispatch_prompt.part_file_name(index) == name


# ---------------------------------------------------------------------------
# Writing
# ---------------------------------------------------------------------------


def test_write_prints_paths_bytes_and_sha256_and_files_join_to_stdin(tmp_path: pathlib.Path) -> None:
    folder = tmp_path / "logs"
    folder.mkdir()
    body = _mixed_body()
    result = _run(tmp_path, "write", str(folder), stdin=body)
    assert result.returncode == 0, result.stderr.decode()
    lines = result.stdout.decode().splitlines()
    paths = [line.removeprefix("part ") for line in lines if line.startswith("part ")]
    expected_count = len(dispatch_prompt.split_body(body))
    assert paths == [str(folder / dispatch_prompt.part_file_name(i)) for i in range(1, expected_count + 1)]
    assert lines[len(paths):] == [f"bytes {len(body)}", f"sha256 {hashlib.sha256(body).hexdigest()}"]
    joined = b"".join(pathlib.Path(path).read_bytes() for path in paths)
    assert joined == body
    for path in paths:
        data = pathlib.Path(path).read_bytes()
        assert len(data) <= _MAX_BYTES and data.count(b"\n") <= _MAX_LINES
        data.decode("utf-8")


def test_a_shorter_write_removes_the_leftover_parts(tmp_path: pathlib.Path) -> None:
    folder = _logs_dir(tmp_path)
    body = _short_lines(4_000)
    first = dispatch_prompt.write_prompt_files(folder, body)
    assert len(first.paths) == 3
    assert _prompt_files(folder) == ["dispatch-prompt.2.md", "dispatch-prompt.3.md", "dispatch-prompt.md"]

    second = dispatch_prompt.write_prompt_files(folder, b"short body\n")
    assert second.paths == [str(folder / "dispatch-prompt.md")]
    assert sorted(p.name for p in folder.iterdir()) == ["dispatch-prompt.md"]
    assert (folder / "dispatch-prompt.md").read_bytes() == b"short body\n"


def test_write_leaves_other_files_alone(tmp_path: pathlib.Path) -> None:
    folder = _logs_dir(tmp_path)
    (folder / "dispatch.jsonl").write_text("{}\n", encoding="utf-8")
    (folder / "dispatch-prompt-notes.txt").write_text("keep\n", encoding="utf-8")
    dispatch_prompt.write_prompt_files(folder, _short_lines(3_100))
    dispatch_prompt.write_prompt_files(folder, b"x\n")
    assert sorted(p.name for p in folder.iterdir()) == [
        "dispatch-prompt-notes.txt",
        "dispatch-prompt.md",
        "dispatch.jsonl",
    ]


@pytest.mark.skipif(os.geteuid() == 0, reason="root ignores directory write permission")
def test_write_into_an_unwritable_folder_fails_naming_it(tmp_path: pathlib.Path) -> None:
    folder = tmp_path / "locked"
    folder.mkdir()
    folder.chmod(0o500)
    try:
        result = _run(tmp_path, "write", str(folder), stdin=_short_lines(3_100))
        names = _prompt_files(folder)
    finally:
        folder.chmod(0o700)
    assert result.returncode != 0
    assert result.stdout == b""
    stderr = result.stderr.decode()
    assert str(folder) in stderr
    assert "Permission denied" in stderr
    assert names == []


def test_write_into_a_missing_folder_fails_naming_it(tmp_path: pathlib.Path) -> None:
    folder = tmp_path / "absent"
    result = _run(tmp_path, "write", str(folder), stdin=b"body\n")
    assert result.returncode == 1
    assert str(folder) in result.stderr.decode()
    assert "No such file or directory" in result.stderr.decode()


def test_a_failure_part_way_leaves_no_prompt_file(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    folder = _logs_dir(tmp_path)
    dispatch_prompt.write_prompt_files(folder, _short_lines(4_000))
    real_write = dispatch_prompt.atomic_write
    calls = []

    def fail_on_second_part(target, content, **kwargs):
        calls.append(target)
        if len(calls) == 2:
            raise OSError(28, "No space left on device")
        real_write(target, content, **kwargs)

    monkeypatch.setattr(dispatch_prompt, "atomic_write", fail_on_second_part)
    with pytest.raises(OSError, match="No space left"):
        dispatch_prompt.write_prompt_files(folder, _short_lines(3_100))
    assert _prompt_files(folder) == []
    assert not [p for p in folder.iterdir() if p.name.startswith(".dispatch_prompt_tmp_")]


# ---------------------------------------------------------------------------
# Hand-over
# ---------------------------------------------------------------------------


def _example_paths(task_id: str, parts: int) -> tuple[str, list[str]]:
    task_dir = f"/kanban/projects/demo/tasks/{task_id}"
    files = [f"{task_dir}/logs/{dispatch_prompt.part_file_name(i)}" for i in range(1, parts + 1)]
    return f"{task_dir}/status.md", files


@pytest.mark.parametrize(
    ("role", "task_id", "parts", "golden"),
    [
        ("coder", "CODER-20260101-001-example", 1, "dispatch_handover_one_part.txt"),
        ("pm", "PM-20260101-002-example", 3, "dispatch_handover_three_parts.txt"),
    ],
)
def test_handover_matches_the_golden(tmp_path: pathlib.Path, role: str, task_id: str, parts: int, golden: str) -> None:
    status_file, files = _example_paths(task_id, parts)
    result = _run(tmp_path, "handover", role, task_id, status_file, *files)
    assert result.returncode == 0, result.stderr.decode()
    expected = (_GOLDEN_DIR / golden).read_text(encoding="utf-8")
    assert result.stdout.decode() == expected, f"hand-over differs from {_GOLDEN_DIR / golden}"
    assert dispatch_prompt.handover_text(role, task_id, status_file, files) + "\n" == expected


def test_handover_names_every_file_in_the_order_given() -> None:
    text = dispatch_prompt.handover_text("writer", "T", "/s.md", ["/c.md", "/a.md", "/b.md"])
    assert '"Read /c.md, then /a.md, then /b.md in full, in order, and follow it."' in text
    assert "before /s.md shows DONE, BLOCKED or WONT-DO" in text
    assert "\n" not in text


def test_handover_needs_a_file() -> None:
    with pytest.raises(ValueError):
        dispatch_prompt.handover_text("coder", "T", "/s.md", [])


@pytest.mark.parametrize(
    "args",
    [
        ["coder", "T", "/s.md"],
        ["", "T", "/s.md", "/a.md"],
        ["coder", "T", "/s.md", "/a.md\n/b.md"],
    ],
    ids=["no-file", "empty-role", "multi-line-file"],
)
def test_handover_refuses_bad_arguments(tmp_path: pathlib.Path, args: list[str]) -> None:
    result = _run(tmp_path, "handover", *args)
    assert result.returncode == 2
    assert result.stdout == b""


# ---------------------------------------------------------------------------
# Stack file
# ---------------------------------------------------------------------------


def _stack_inputs(tmp_path: pathlib.Path) -> list[pathlib.Path]:
    folder = tmp_path / "stack-inputs"
    folder.mkdir()
    contents = {"c.md": "third\nfile\n", "a.md": "first é€\n", "b.md": "no final newline"}
    for name, text in contents.items():
        (folder / name).write_text(text, encoding="utf-8")
    return [folder / "c.md", folder / "a.md", folder / "b.md"]


def test_stack_writes_each_file_after_its_header_in_argument_order(tmp_path: pathlib.Path) -> None:
    c_md, a_md, b_md = _stack_inputs(tmp_path)
    out = tmp_path / "governance-stack.md"
    result = _run(tmp_path, "stack", str(out), str(c_md), str(a_md), str(b_md))
    assert result.returncode == 0, result.stderr.decode()
    expected = (
        f"# File: {c_md}\nthird\nfile\n# File: {a_md}\nfirst é€\n# File: {b_md}\nno final newline\n"
    ).encode()
    assert out.read_bytes() == expected
    assert result.stdout.decode().splitlines() == [
        f"stack {out}",
        f"bytes {len(expected)}",
        f"sha256 {hashlib.sha256(expected).hexdigest()}",
    ]


def test_stack_records_a_relative_file_as_its_absolute_path(tmp_path: pathlib.Path) -> None:
    c_md, a_md, _ = _stack_inputs(tmp_path)
    result = _run(tmp_path, "stack", "out.md", "stack-inputs/a.md", "./stack-inputs/../stack-inputs/c.md")
    assert result.returncode == 0, result.stderr.decode()
    text = (tmp_path / "out.md").read_text(encoding="utf-8")
    assert text == f"# File: {a_md}\nfirst é€\n# File: {c_md}\nthird\nfile\n"
    assert result.stdout.decode().splitlines()[0] == f"stack {tmp_path / 'out.md'}"


def test_stack_api_returns_what_it_wrote(tmp_path: pathlib.Path) -> None:
    files = [str(path) for path in _stack_inputs(tmp_path)]
    out = tmp_path / "stack.md"
    written = dispatch_prompt.write_stack_file(out, files)
    data = out.read_bytes()
    assert data == dispatch_prompt.stack_text(files)
    assert written == dispatch_prompt.StackFile(
        path=str(out), files=files, byte_count=len(data), sha256=hashlib.sha256(data).hexdigest()
    )


@pytest.mark.parametrize("earlier_out", [False, True], ids=["no-earlier-out", "earlier-out-removed"])
def test_stack_refuses_an_unreadable_file_naming_it_and_leaves_no_out(
    tmp_path: pathlib.Path, earlier_out: bool
) -> None:
    c_md, a_md, _ = _stack_inputs(tmp_path)
    missing = tmp_path / "stack-inputs" / "missing.md"
    out = tmp_path / "governance-stack.md"
    if earlier_out:
        out.write_text("# File: /an/earlier/stack.md\nstale\n", encoding="utf-8")
    result = _run(tmp_path, "stack", str(out), str(c_md), str(missing), str(a_md))
    assert result.returncode == 1
    assert result.stdout == b""
    stderr = result.stderr.decode().splitlines()
    assert len(stderr) == 1
    assert stderr[0].startswith(f"dispatch_prompt stack: cannot read {missing}: ")
    assert "No such file or directory" in stderr[0]
    assert not out.exists()
    assert not [p for p in tmp_path.iterdir() if p.name.startswith(".dispatch_prompt_tmp_")]


def test_stack_refuses_an_out_it_cannot_write_naming_it(tmp_path: pathlib.Path) -> None:
    c_md, _, _ = _stack_inputs(tmp_path)
    out = tmp_path / "absent" / "governance-stack.md"
    result = _run(tmp_path, "stack", str(out), str(c_md))
    assert result.returncode == 1
    stderr = result.stderr.decode().splitlines()
    assert len(stderr) == 1
    assert stderr[0].startswith(f"dispatch_prompt stack: cannot write {out}: ")
    assert not out.exists()


def test_stack_a_failed_write_leaves_no_out(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    files = [str(path) for path in _stack_inputs(tmp_path)]
    out = tmp_path / "stack.md"
    dispatch_prompt.write_stack_file(out, files)

    def fail(*_args, **_kwargs):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(dispatch_prompt, "atomic_write", fail)
    with pytest.raises(dispatch_prompt.StackFileError, match="No space left") as caught:
        dispatch_prompt.write_stack_file(out, files)
    assert caught.value.action == "write" and caught.value.path == str(out)
    assert not out.exists()


@pytest.mark.parametrize(
    "args",
    [["out.md"], ["out.md", "a.md\nb.md"], ["", "a.md"]],
    ids=["no-file", "multi-line-file", "empty-out"],
)
def test_stack_refuses_bad_arguments(tmp_path: pathlib.Path, args: list[str]) -> None:
    result = _run(tmp_path, "stack", *args)
    assert result.returncode == 2
    assert result.stdout == b""
    assert not (tmp_path / "out.md").exists()


# ---------------------------------------------------------------------------
# Session ids and help
# ---------------------------------------------------------------------------


def test_session_id_prints_a_fresh_version_4_uuid(tmp_path: pathlib.Path) -> None:
    first = _run(tmp_path, "session-id")
    second = _run(tmp_path, "session-id")
    assert first.returncode == 0 and second.returncode == 0
    values = [first.stdout.decode().strip(), second.stdout.decode().strip()]
    for value in values:
        assert uuid.UUID(value).version == 4
        assert str(uuid.UUID(value)) == value
    assert values[0] != values[1]


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("abc\t2026-01-02T03:00:00+00:00\n", ("abc", "2026-01-02T03:00:00+00:00")),
        ("\t2026-01-02T03:00:00+00:00", ("", "2026-01-02T03:00:00+00:00")),
        ("unknown\t2026-01-02T03:00:00+00:00", ("", "2026-01-02T03:00:00+00:00")),
        ("  bare-id  ", ("bare-id", "")),
    ],
    ids=["named", "empty", "unknown", "id-alone"],
)
def test_parse_session_line(line: str, expected: tuple[str, str]) -> None:
    assert dispatch_prompt.parse_session_line(line) == expected


def test_fill_session_id_names_the_last_empty_line_with_that_start_time(tmp_path: pathlib.Path) -> None:
    sessions = tmp_path / "dispatch-sessions.txt"
    sessions.write_text(
        "claude-id\t2026-01-02T03:00:00+00:00\n"
        "\t2026-01-02T03:01:00+00:00\n"
        "\t2026-01-02T03:01:00+00:00\n"
        "\t2026-01-02T03:02:00+00:00\n",
        encoding="utf-8",
    )

    assert dispatch_prompt.fill_session_id(sessions, "2026-01-02T03:01:00+00:00", " thread-a ") is True

    assert sessions.read_text(encoding="utf-8") == (
        "claude-id\t2026-01-02T03:00:00+00:00\n"
        "\t2026-01-02T03:01:00+00:00\n"
        "thread-a\t2026-01-02T03:01:00+00:00\n"
        "\t2026-01-02T03:02:00+00:00\n"
    )


@pytest.mark.parametrize("session_id", ["", "  ", "a\tb", "a\nb"], ids=["empty", "blank", "tab", "newline"])
def test_fill_session_id_writes_unknown_for_an_id_a_line_cannot_hold(tmp_path: pathlib.Path, session_id: str) -> None:
    sessions = tmp_path / "dispatch-sessions.txt"
    sessions.write_text("\t2026-01-02T03:01:00+00:00\n", encoding="utf-8")

    assert dispatch_prompt.fill_session_id(sessions, "2026-01-02T03:01:00+00:00", session_id) is True

    assert sessions.read_text(encoding="utf-8") == f"{dispatch_prompt.UNKNOWN_SESSION_ID}\t2026-01-02T03:01:00+00:00\n"


def test_fill_session_id_changes_nothing_without_a_matching_line(tmp_path: pathlib.Path) -> None:
    sessions = tmp_path / "dispatch-sessions.txt"
    text = "named\t2026-01-02T03:01:00+00:00\n\t2026-01-02T03:02:00+00:00\n"
    sessions.write_text(text, encoding="utf-8")

    assert dispatch_prompt.fill_session_id(sessions, "2026-01-02T03:01:00+00:00", "thread-a") is False
    assert sessions.read_text(encoding="utf-8") == text
    with pytest.raises(OSError):
        dispatch_prompt.fill_session_id(tmp_path / "absent.txt", "2026-01-02T03:01:00+00:00", "thread-a")


@pytest.mark.parametrize("by_path", [False, True], ids=["module", "file-path"])
def test_help_lists_every_verb(tmp_path: pathlib.Path, by_path: bool) -> None:
    result = _run(tmp_path, "--help", by_path=by_path)
    assert result.returncode == 0, result.stderr.decode()
    text = result.stdout.decode()
    for verb in ("write", "handover", "session-id", "stack"):
        assert verb in text
