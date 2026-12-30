"""Tests of pgai_agent_kanban/lib/provider_usage.py: what the Codex output stream parser keeps from a stream."""

from __future__ import annotations

import json
import pathlib

import pytest

from pgai_agent_kanban.lib.provider_usage import parse_codex_jsonl

LIMIT = '{"type":"error","message":"usage limit reached"}'
LIMIT_TEXT = LIMIT + "\nERROR: usage limit reached"


def _message(text: str) -> str:
    return json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": text}}, ensure_ascii=False)


def _parse(tmp_path: pathlib.Path, stream: bytes) -> tuple[dict, str]:
    """The usage record and the result text of parsing *stream*."""
    (tmp_path / "stream.jsonl").write_bytes(stream)
    record = parse_codex_jsonl(tmp_path / "stream.jsonl", tmp_path / "result.txt", warn=lambda _line: None)
    return record, (tmp_path / "result.txt").read_text(encoding="utf-8")


@pytest.mark.rule("TOK-12")
@pytest.mark.parametrize(
    ("stream", "text"),
    [
        pytest.param(f"null\n{LIMIT}\n".encode(), LIMIT_TEXT, id="first-line-null"),
        pytest.param(f'{LIMIT}\n{_message("caf")[:-3]}'.encode() + b"\xc3", LIMIT_TEXT, id="last-line-cut-in-a-character"),
        pytest.param((_message("one\u2028two") + "\n").encode(), "one\u2028two", id="separator-in-a-string"),
    ],
)
def test_an_odd_line_is_skipped_and_the_rest_of_the_text_is_kept(
    tmp_path: pathlib.Path, stream: bytes, text: str
) -> None:
    _record, result = _parse(tmp_path, stream)

    assert result == text


@pytest.mark.rule("TOK-12")
def test_a_line_that_is_no_object_between_a_message_and_the_usage_loses_neither(tmp_path: pathlib.Path) -> None:
    usage = '{"type":"turn.completed","usage":{"input_tokens":7,"output_tokens":3,"cached_input_tokens":2}}'
    stream = f"{_message('the answer')}\n[1]\n{usage}\n".encode()

    record, result = _parse(tmp_path, stream)

    assert result == "the answer"
    assert record == {
        "input_tokens": 7,
        "output_tokens": 3,
        "cache_read_input_tokens": 2,
        "cache_creation_input_tokens": 0,
    }


@pytest.mark.rule("TOK-12")
def test_a_stream_that_cannot_be_read_still_raises_with_the_result_text_emptied(tmp_path: pathlib.Path) -> None:
    result = tmp_path / "result.txt"
    result.write_text("a stale answer", encoding="utf-8")

    with pytest.raises(OSError):
        parse_codex_jsonl(tmp_path / "missing.jsonl", result, warn=lambda _line: None)

    assert result.read_text(encoding="utf-8") == ""


@pytest.mark.rule("TOK-12")
def test_a_usage_count_that_is_no_number_still_raises(tmp_path: pathlib.Path) -> None:
    with pytest.raises(ValueError):
        _parse(tmp_path, b'{"type":"turn.completed","usage":{"input_tokens":"x"}}\n')
