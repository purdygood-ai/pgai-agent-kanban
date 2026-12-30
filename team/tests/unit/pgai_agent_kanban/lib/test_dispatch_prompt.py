"""Tests of ``pgai_agent_kanban/lib/dispatch_prompt.py``: the files that carry a dispatch's prompt."""

from __future__ import annotations

import hashlib
import io
import pathlib
import types

import pytest

from pgai_agent_kanban.lib import dispatch_prompt

# The most one part holds, by docs/OPERATIONS.md "How a dispatch delivers its prompt".
_MOST_BYTES = 40_000
_MOST_LINES = 1_500


@pytest.mark.rule("DISP-13")
@pytest.mark.parametrize(
    "body",
    [
        "a short prompt\n",
        "no line end",
        "".join(f"line {number}\n" for number in range(_MOST_LINES * 2 + 1)),
        "x" * 99 + "\n" + ("y" * 99 + "\n") * 1_000,
        "\u6f22" * _MOST_BYTES,
        "first\r\nsecond\rthird\x0cfourth\u2028fifth\n\n",
    ],
    ids=[
        "short",
        "no final newline",
        "many lines",
        "many bytes",
        "one long multibyte line",
        "other line ends",
    ],
)
def test_the_parts_joined_in_order_are_the_prompt_byte_for_byte(tmp_path, body):
    raw = body.encode()

    files = dispatch_prompt.write_prompt_files(tmp_path, raw)

    parts = [pathlib.Path(path).read_bytes() for path in files.paths]
    assert b"".join(parts) == raw
    assert (files.byte_count, files.sha256) == (
        len(raw),
        hashlib.sha256(raw).hexdigest(),
    )
    assert all(len(part) <= _MOST_BYTES and part.count(b"\n") <= _MOST_LINES for part in parts)
    assert all(part.decode() for part in parts)  # no character is cut in two
    if raw.count(b"\n") > 100:
        assert all(part.endswith(b"\n") for part in parts)


@pytest.mark.rule("DISP-13")
def test_a_later_call_s_files_replace_every_file_of_the_call_before(tmp_path):
    logs = tmp_path / "logs"
    logs.mkdir()
    dispatch_prompt.write_prompt_files(logs, b"old\n" * (_MOST_LINES * 3))
    assert len(list(logs.iterdir())) == 3

    dispatch_prompt.write_prompt_files(logs, b"new\n")

    assert {path.name: path.read_bytes() for path in logs.iterdir()} == {"dispatch-prompt.md": b"new\n"}


@pytest.mark.rule("DISP-13")
def test_the_hand_over_names_every_part_in_order_and_asks_for_the_prompt_unchanged(
    tmp_path,
):
    files = dispatch_prompt.write_prompt_files(tmp_path, b"line\n" * (_MOST_LINES * 3))
    status = tmp_path / "status.md"

    text = dispatch_prompt.handover_text("coder", "CODER-20260115-001-task", str(status), files.paths)

    names = [
        str(tmp_path / name)
        for name in (
            "dispatch-prompt.md",
            "dispatch-prompt.2.md",
            "dispatch-prompt.3.md",
        )
    ]
    places = [text.index(name) for name in names]
    assert places == sorted(places)
    assert len(text.splitlines()) == 1
    assert "Use the coder subagent for kanban task CODER-20260115-001-task." in text
    assert "exactly this prompt and nothing else" in text
    assert str(status) in text


@pytest.mark.rule("DISP-13")
def test_the_write_command_keeps_the_prompts_blank_edges_and_prints_its_size_and_checksum(
    tmp_path, monkeypatch, capsys
):
    raw = b"\n  the prompt\r\n\n"
    monkeypatch.setattr("sys.stdin", types.SimpleNamespace(buffer=io.BytesIO(raw)))

    assert dispatch_prompt.main(["write", str(tmp_path)]) == 0

    assert (tmp_path / "dispatch-prompt.md").read_bytes() == raw
    printed = capsys.readouterr().out.splitlines()
    assert f"bytes {len(raw)}" in printed
    assert f"sha256 {hashlib.sha256(raw).hexdigest()}" in printed


@pytest.mark.rule("DISP-13")
def test_a_failed_write_exits_nonzero_and_leaves_no_prompt_file_to_read_by_mistake(tmp_path, monkeypatch, capsys):
    logs = tmp_path / "logs"
    logs.mkdir()
    dispatch_prompt.write_prompt_files(logs, b"old\n" * (_MOST_LINES * 3))
    # A folder in the way of the second part.
    (logs / "dispatch-prompt.2.md").unlink()
    (logs / "dispatch-prompt.2.md/in-the-way").mkdir(parents=True)
    body = io.BytesIO(b"new\n" * (_MOST_LINES * 2))
    monkeypatch.setattr("sys.stdin", types.SimpleNamespace(buffer=body))

    assert dispatch_prompt.main(["write", str(logs)]) != 0

    assert str(logs) in capsys.readouterr().err
    assert [path.name for path in logs.iterdir() if path.is_file()] == []
