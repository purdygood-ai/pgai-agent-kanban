"""
test_token_capture_modules.py
=============================
The wake's token-usage capture in Python: ``parse_claude_json`` in
``pgai_agent_kanban.lib.provider_usage`` and the tokens.json write and
dominant-model read in ``pgai_agent_kanban.lib.token_capture``.

Covered behaviour:

  * the claude usage parse writes the agent text and returns the usage
    record; empties the result file when the response is unreadable;
    keeps the raw text and refuses when no line is JSON; falls back to
    the last JSON line; prefers the requested model as canonical_model_id
    only when the response used it, otherwise the model with the most
    input+output tokens;
  * the tokens.json write creates a new file, merges into an existing one
    (per-model and flat schemas), writes an empty RC version as ``none``,
    reads a non-digit elapsed time as 0, and carries effort forward; a
    failed call merges without zeroing a total or removing an entry and
    its captured/reason are dropped by the next captured merge; each call
    appends one dispatches entry and leaves earlier ones byte for byte;
    an old-shape file keeps its totals and starts the list; the entry's
    part objects and cost_source come from the session reader's report;
    a captured codex usage record (token counts, no cost field) with no
    report fills role_agent with its input, output and cache-read counts
    and their cost priced from token_pricing.json (``estimated``; ``none``
    with null costs for a model the table lacks), a codex call's cache
    reads priced once (its input less them at the input rate, never below
    0) and a claude record's input in full, the other parts zero,
    turns and the cache-write split null, through the function and the
    write-tokens command, and a failed codex call after it keeps every
    figure null at cost_source none with earlier entries and totals intact;
    a task whose calls ran on claude and codex, in either order, sums both
    in the per-model shape (the codex counts as a model_usage entry at their
    table price, its input less the cache reads), keeps summing after
    later calls, adds an unpriced codex model at no cost, and a codex-only
    task (its first call failed or not) keeps the flat shape;
    a failed call with no usage of its own takes its tokens and cost from
    a session report's total (flat counts alone into a flat file) and says
    so in its reason; the unmerged-sessions read lists each session id
    file call that no entry names, once, with its seconds since start,
    and with the call ids list each empty-id call no listed capture
    accounts for;
    a write that fails before its rename leaves the previous file whole;
    an unreadable file is kept as tokens.json.unreadable-<n> (the next
    free n) with one warning line;
  * the dominant-model read names the single model, ranks several by
    output tokens alone with ties to the alphabetically first, gives the
    same answer for a file in the old shape and the dispatch shape (its
    latest call failed), and returns nothing for a missing, invalid or
    non-object file or an absent model_usage map;
  * each command-line verb's stdout and exit status;
  * token_capture.sh, sourced, reaches the parse and the write through
    pp_run_ops, passes the optional per-call inputs through, and writes a
    byte-identical tokens.json with jq on PATH and with jq hidden;
  * token_record_model, the model the wake records when the provider
    names none, is one line: ``unknown`` with no model selected, the
    canonical id for a known shortname or a dashed id, the name unchanged
    (with the error on stderr) for an unrecognised shortname, and
    token_canonicalize_model prints an unrecognised name once;
  * token_capture_parse_result leaves the result-text file empty when the
    provider printed nothing, so the wake driver's own log append adds no
    line, appends a valid response's text newline-ended, and answers an
    unparseable response with an empty record.

Each function is exercised in-process; the command line and the bash
wiring run as subprocesses with an environment built from an explicit set
and a throwaway HOME under tmp_path.
"""

from __future__ import annotations

import datetime
import json
import os
import pathlib
import re
import subprocess
import sys
import textwrap

import pytest

from pgai_agent_kanban.lib import provider_usage, token_capture
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.fixtures.tokens_json_shapes import FAILED_CALL, old_shape, per_model_call, write_dispatch_shape

_TEAM_DIR = pathlib.Path(__file__).resolve().parents[2]
_TOKEN_CAPTURE_SH = _TEAM_DIR / "scripts" / "lib" / "token_capture.sh"
_PRICING = json.loads((_TEAM_DIR / "scripts" / "lib" / "token_pricing.json").read_text(encoding="utf-8"))
_MODULE = "pgai_agent_kanban.lib.token_capture"
_NOW = "2026-01-02T03:04:05Z"

_CLAUDE_RESPONSE = {
    "type": "result",
    "result": "the agent's answer",
    "usage": {
        "input_tokens": 10,
        "output_tokens": 20,
        "cache_creation_input_tokens": 3,
        "cache_read_input_tokens": 4,
    },
    "total_cost_usd": 0.5,
    "modelUsage": {
        "claude-opus-4-8": {"inputTokens": 5, "outputTokens": 6, "costUSD": 0.4},
        "claude-haiku-4-5-20251001": {
            "inputTokens": 100,
            "outputTokens": 1,
            "cacheReadInputTokens": 7,
            "costUSD": 0.1,
        },
    },
}

_PER_MODEL_USAGE = {
    "input_tokens": 1,
    "output_tokens": 2,
    "cache_creation_input_tokens": 0,
    "cache_read_input_tokens": 0,
    "canonical_model_id": "m1",
    "total_cost_usd": 0.25,
    "model_usage": {
        "m1": {
            "input_tokens": 1,
            "output_tokens": 2,
            "cache_creation_input_tokens": 0,
            "cache_read_input_tokens": 0,
            "cost_usd": 0.25,
        }
    },
}

_FLAT_USAGE = {
    "input_tokens": 7,
    "output_tokens": 3,
    "cache_creation_input_tokens": 1,
    "cache_read_input_tokens": 2,
    "canonical_model_id": "",
    "total_cost_usd": None,
    "model_usage": None,
}


def _write_json(path: pathlib.Path, value: object) -> pathlib.Path:
    path.write_text(json.dumps(value), encoding="utf-8")
    return path


def _env(tmp_path: pathlib.Path, **extra: str) -> dict:
    return build_scrubbed_env(home_dir=tmp_path / "home", extra_env=extra)


def _run_cli(tmp_path: pathlib.Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-m", _MODULE, *args],
        capture_output=True,
        text=True,
        env=_env(tmp_path, PYTHONPATH=str(_TEAM_DIR)),
        cwd=str(tmp_path),
        timeout=60,
        check=False,
    )


def _write(tmp_path: pathlib.Path, usage: object, **kwargs) -> dict:
    """Write *usage* into tmp_path/tokens.json and return the file, parsed.

    The positional arguments default as below; any other keyword (the
    per-call inputs, ``warn``) is passed through to write_tokens_record.
    """
    tokens = tmp_path / "tokens.json"
    args = {
        "model": "mod",
        "provider": "claude",
        "agent": "coder",
        "elapsed_seconds": 30,
        "rc_version": "v1.2.3",
        "effort": "",
        "now": _NOW,
    }
    for key in list(args):
        if key in kwargs:
            args[key] = kwargs.pop(key)
    token_capture.write_tokens_record(
        usage,
        tokens,
        args["model"],
        args["provider"],
        args["agent"],
        args["elapsed_seconds"],
        args["rc_version"],
        args["effort"],
        now=args["now"],
        **kwargs,
    )
    return json.loads(tokens.read_text(encoding="utf-8"))


_NULL_PART = dict.fromkeys(token_capture.DISPATCH_PART_FIELDS)


def _entry(**fields: object) -> dict:
    """A dispatches entry with no per-call inputs given, *fields* replacing its values."""
    entry = {
        "session_id": None,
        "provider": "claude",
        "exit_code": None,
        "killed": False,
        "elapsed_seconds": 30,
        "cost_source": "cli",
        "wrapper": dict(_NULL_PART),
        "role_agent": dict(_NULL_PART),
        "other_agents": dict(_NULL_PART),
    }
    entry.update(fields)
    return entry


def _part(turns: int, base: int, cost: float) -> dict:
    return {
        "turns": turns,
        "input": base,
        "output": base + 1,
        "cache_read": base + 2,
        "cache_write_5m": base + 3,
        "cache_write_1h": base + 4,
        "cost_usd": cost,
    }


# The session reader's report shape (claude_session_usage.session_usage).
_SESSION_REPORT = {
    "session_id": "sess-from-report",
    "provider": "claude",
    "role": "coder",
    "wrapper": _part(2, 10, 0.01),
    "role_agent": _part(7, 100, 0.2),
    "other_agents": _part(1, 1000, 0.03),
    "total": _part(10, 1110, 0.24),
    "priced_cost_usd": 0.24,
    "cost_source": "cli",
}


# ---------------------------------------------------------------------------
# (a) the claude JSON usage parse
# ---------------------------------------------------------------------------


def test_claude_parse_writes_agent_text_and_returns_the_usage_record(tmp_path: pathlib.Path) -> None:
    response = _write_json(tmp_path / "raw.json", _CLAUDE_RESPONSE)
    result = tmp_path / "result.txt"

    record = provider_usage.parse_claude_json(response, result, "claude-opus-4-8")

    assert result.read_text(encoding="utf-8") == "the agent's answer"
    assert list(record) == [
        "input_tokens",
        "output_tokens",
        "cache_creation_input_tokens",
        "cache_read_input_tokens",
        "canonical_model_id",
        "total_cost_usd",
        "model_usage",
    ]
    assert record["input_tokens"] == 10
    assert record["output_tokens"] == 20
    assert record["cache_creation_input_tokens"] == 3
    assert record["cache_read_input_tokens"] == 4
    assert record["canonical_model_id"] == "claude-opus-4-8"
    assert record["total_cost_usd"] == 0.5
    assert record["model_usage"]["claude-haiku-4-5-20251001"] == {
        "input_tokens": 100,
        "output_tokens": 1,
        "cache_creation_input_tokens": 0,
        "cache_read_input_tokens": 7,
        "cost_usd": 0.1,
    }


def test_claude_parse_requested_model_absent_from_the_response_picks_the_busiest(
    tmp_path: pathlib.Path,
) -> None:
    response = _write_json(tmp_path / "raw.json", _CLAUDE_RESPONSE)

    record = provider_usage.parse_claude_json(response, tmp_path / "result.txt", "claude-sonnet-4-6")

    # haiku: 100 + 1 input+output tokens; opus: 5 + 6.
    assert record["canonical_model_id"] == "claude-haiku-4-5-20251001"


def test_claude_parse_without_model_usage_leaves_cost_and_breakdown_null(tmp_path: pathlib.Path) -> None:
    response = _write_json(tmp_path / "raw.json", {"result": "x", "usage": {"input_tokens": 9}})

    record = provider_usage.parse_claude_json(response, tmp_path / "result.txt", "claude-opus-4-8")

    assert record["canonical_model_id"] == ""
    assert record["total_cost_usd"] is None
    assert record["model_usage"] is None
    assert record["input_tokens"] == 9 and record["output_tokens"] == 0


def test_claude_parse_joins_text_content_blocks_from_the_last_json_line(tmp_path: pathlib.Path) -> None:
    blocks = {
        "result": [{"type": "text", "text": "a"}, {"type": "tool_use", "text": "x"}, {"type": "text", "text": "b"}],
        "usage": {},
    }
    response = tmp_path / "raw.json"
    response.write_text("not json\n" + json.dumps(blocks) + "\n", encoding="utf-8")
    result = tmp_path / "result.txt"

    provider_usage.parse_claude_json(response, result)

    assert result.read_text(encoding="utf-8") == "a\nb"


def test_claude_parse_unreadable_response_empties_the_result_file(tmp_path: pathlib.Path) -> None:
    unreadable = tmp_path / "a-directory"
    unreadable.mkdir()
    result = tmp_path / "result.txt"
    result.write_text("stale answer", encoding="utf-8")

    with pytest.raises(OSError):
        provider_usage.parse_claude_json(unreadable, result)

    assert result.read_text(encoding="utf-8") == ""


def test_claude_parse_malformed_json_keeps_the_raw_text_as_the_result(tmp_path: pathlib.Path) -> None:
    response = tmp_path / "raw.json"
    response.write_text("  not json\nstill not json  \n", encoding="utf-8")
    result = tmp_path / "result.txt"

    with pytest.raises(provider_usage.UnparseableOutputError):
        provider_usage.parse_claude_json(response, result)

    assert result.read_text(encoding="utf-8") == "not json\nstill not json"


def test_parse_claude_json_cli_success_and_failures(tmp_path: pathlib.Path) -> None:
    good = _write_json(tmp_path / "raw.json", _CLAUDE_RESPONSE)
    bad = tmp_path / "bad.json"
    bad.write_text("not json\n", encoding="utf-8")
    not_an_object = _write_json(tmp_path / "list.json", [1, 2])

    ok = _run_cli(tmp_path, "parse-claude-json", "--", str(good), str(tmp_path / "r1.txt"), "claude-opus-4-8")
    malformed = _run_cli(tmp_path, "parse-claude-json", str(bad), str(tmp_path / "r2.txt"))
    unreadable = _run_cli(tmp_path, "parse-claude-json", str(tmp_path), str(tmp_path / "r3.txt"))
    wrong_shape = _run_cli(tmp_path, "parse-claude-json", str(not_an_object), str(tmp_path / "r4.txt"))

    assert ok.returncode == 0, ok.stderr
    assert ok.stdout.startswith('{"input_tokens":10,"output_tokens":20,')
    assert json.loads(ok.stdout)["canonical_model_id"] == "claude-opus-4-8"
    assert malformed.returncode == 1
    assert json.loads(malformed.stdout) == {"captured": False, "reason": "cannot parse JSON from claude output"}
    assert malformed.stderr.strip() == "token_capture: cannot parse JSON from claude output"
    assert unreadable.returncode == 1
    assert json.loads(unreadable.stdout)["captured"] is False
    assert unreadable.stderr.startswith("token_capture: cannot read json_file:")
    assert wrong_shape.returncode == 1 and wrong_shape.stdout == ""
    assert "Traceback" not in wrong_shape.stderr and len(wrong_shape.stderr.splitlines()) == 1


# ---------------------------------------------------------------------------
# (b) the tokens.json record write
# ---------------------------------------------------------------------------


def test_write_creates_a_new_per_model_record(tmp_path: pathlib.Path) -> None:
    written = _write(tmp_path, _PER_MODEL_USAGE)

    assert written == {
        "provider": "claude",
        "agent": "coder",
        "rc_version": "v1.2.3",
        "invocations": 1,
        "elapsed_seconds": 30,
        "timestamp": _NOW,
        "total_cost_usd": 0.25,
        "model_usage": _PER_MODEL_USAGE["model_usage"],
        "dispatches": [_entry()],
    }
    assert (tmp_path / "tokens.json").read_text(encoding="utf-8").endswith("}\n")


def test_write_merges_into_an_existing_record(tmp_path: pathlib.Path) -> None:
    _write(tmp_path, _PER_MODEL_USAGE, effort="high")
    second = {
        "total_cost_usd": 0.5,
        "model_usage": {
            "m1": {"input_tokens": 3, "output_tokens": 4, "cost_usd": 0.5},
            "m2": {"output_tokens": 9},
        },
    }

    written = _write(tmp_path, second, elapsed_seconds=5, rc_version="none")

    assert written["invocations"] == 2
    assert written["elapsed_seconds"] == 35
    assert written["total_cost_usd"] == 0.75
    assert written["rc_version"] == "v1.2.3", "'none' keeps the existing RC version"
    assert written["effort"] == "high", "an omitted effort keeps the existing value"
    assert written["model_usage"]["m1"]["input_tokens"] == 4
    assert written["model_usage"]["m1"]["output_tokens"] == 6
    assert written["model_usage"]["m2"] == {
        "input_tokens": 0,
        "output_tokens": 9,
        "cache_creation_input_tokens": 0,
        "cache_read_input_tokens": 0,
        "cost_usd": 0,
    }


def test_write_flat_schema_sums_token_counts(tmp_path: pathlib.Path) -> None:
    _write(tmp_path, _FLAT_USAGE)

    written = _write(tmp_path, _FLAT_USAGE, model="other", elapsed_seconds=2)

    assert list(written)[:4] == ["model", "provider", "agent", "rc_version"]
    assert written["model"] == "other"
    assert written["input_tokens"] == 14 and written["cache_read_input_tokens"] == 4
    assert written["invocations"] == 2 and written["elapsed_seconds"] == 32
    assert "effort" not in written


def test_write_empty_rc_version_is_written_as_none(tmp_path: pathlib.Path) -> None:
    assert _write(tmp_path, _PER_MODEL_USAGE, rc_version="")["rc_version"] == "none"
    (tmp_path / "tokens.json").unlink()
    assert _write(tmp_path, {"captured": False}, rc_version="")["rc_version"] == "none"


@pytest.mark.parametrize("elapsed", ["abc", "-3", "1.5", ""])
def test_write_non_digit_elapsed_time_reads_as_zero(tmp_path: pathlib.Path, elapsed: str) -> None:
    assert _write(tmp_path, _FLAT_USAGE, elapsed_seconds=elapsed)["elapsed_seconds"] == 0


def test_write_failure_into_a_new_file_writes_zero_totals(tmp_path: pathlib.Path) -> None:
    written = _write(tmp_path, {"captured": False, "reason": "boom"}, effort="low", elapsed_seconds="7")

    assert written == {
        "captured": False,
        "reason": "boom",
        "provider": "claude",
        "agent": "coder",
        "rc_version": "v1.2.3",
        "invocations": 1,
        "elapsed_seconds": 7,
        "timestamp": _NOW,
        "total_cost_usd": 0,
        "model_usage": {},
        "effort": "low",
        "dispatches": [_entry(elapsed_seconds=7, cost_source="none")],
    }


def _token_files(folder: pathlib.Path) -> list[str]:
    """The names in *folder* the tokens.json write could have left: the file, kept copies, scratch files."""
    return sorted(path.name for path in folder.iterdir() if path.name.startswith(("tokens.json", ".tokens_json")))


def _entry_block(entry: dict) -> str:
    """*entry* as the file's indent=2 dump writes it inside the dispatches list."""
    return textwrap.indent(json.dumps(entry, indent=2), "    ")


@pytest.mark.parametrize(
    "failure_usage",
    [{}, {"total_cost_usd": 0.125, "model_usage": {"m1": {"output_tokens": 5, "cost_usd": 0.125}}}],
    ids=["no-usage", "usage-given"],
)
def test_success_failed_parse_success_keeps_every_entry_and_total(tmp_path: pathlib.Path, failure_usage) -> None:
    failure = {"captured": False, "reason": "parse failed", **failure_usage}
    failure_cost = failure_usage.get("total_cost_usd", 0)
    failure_output = 5 if failure_usage else 0

    first = _write(tmp_path, _PER_MODEL_USAGE, session_id="s1", exit_code=0)
    first_entry = first["dispatches"][0]
    second = _write(tmp_path, failure, elapsed_seconds=4, session_id="s2", exit_code=1)
    third = _write(tmp_path, _PER_MODEL_USAGE, elapsed_seconds=6, session_id="s3", exit_code=0)
    text = (tmp_path / "tokens.json").read_text(encoding="utf-8")

    assert (second["captured"], second["reason"]) == (False, "parse failed")
    assert second["total_cost_usd"] == pytest.approx(0.25 + failure_cost), "a failure never zeroes a total"
    assert "captured" not in third and "reason" not in third, "captured/reason describe the latest call only"
    assert [entry["session_id"] for entry in third["dispatches"]] == ["s1", "s2", "s3"]
    for earlier, later in ((first, second), (first, third), (second, third)):
        for index, entry in enumerate(earlier["dispatches"]):
            assert json.dumps(later["dispatches"][index]) == json.dumps(entry)
    assert _entry_block(first_entry) in text and _entry_block(second["dispatches"][1]) in text
    assert second["dispatches"][1] == _entry(
        session_id="s2",
        exit_code=1,
        elapsed_seconds=4,
        cost_source="estimated" if failure_usage else "none",
    )
    assert third["total_cost_usd"] == pytest.approx(0.25 + 0.25 + failure_cost)
    assert third["model_usage"]["m1"]["output_tokens"] == 2 + 2 + failure_output
    assert (third["invocations"], third["elapsed_seconds"]) == (3, 40)


def test_write_failure_after_a_flat_record_keeps_the_flat_totals(tmp_path: pathlib.Path) -> None:
    _write(tmp_path, _FLAT_USAGE)

    written = _write(tmp_path, {"captured": False})

    assert list(written)[:3] == ["captured", "reason", "model"]
    assert written["reason"] == "no usage emitted"
    assert (written["input_tokens"], written["output_tokens"], written["invocations"]) == (7, 3, 2)
    assert "model_usage" not in written and len(written["dispatches"]) == 2


@pytest.mark.parametrize(
    ("old_shape", "usage"),
    [
        (
            {
                "provider": "claude",
                "agent": "coder",
                "rc_version": "v0.1.0",
                "invocations": 2,
                "elapsed_seconds": 50,
                "timestamp": "2025-01-01T00:00:00Z",
                "total_cost_usd": 1.5,
                "model_usage": {"m1": {"input_tokens": 9, "output_tokens": 8, "cost_usd": 1.5}},
            },
            _PER_MODEL_USAGE,
        ),
        (
            {
                "captured": False,
                "reason": "agent exited without usage output",
                "provider": "claude",
                "agent": "coder",
                "rc_version": "v0.1.0",
                "invocations": 1,
                "elapsed_seconds": 50,
                "timestamp": "2025-01-01T00:00:00Z",
                "total_cost_usd": 0,
                "model_usage": {},
            },
            _PER_MODEL_USAGE,
        ),
        (
            {
                "model": "mod",
                "provider": "claude",
                "agent": "coder",
                "rc_version": "v0.1.0",
                "input_tokens": 3,
                "output_tokens": 4,
                "cache_creation_input_tokens": 0,
                "cache_read_input_tokens": 0,
                "invocations": 2,
                "elapsed_seconds": 50,
                "timestamp": "2025-01-01T00:00:00Z",
            },
            _FLAT_USAGE,
        ),
    ],
    ids=["per-model", "failure-record", "flat"],
)
def test_an_old_shape_file_keeps_its_totals_and_starts_the_list(tmp_path: pathlib.Path, old_shape, usage) -> None:
    _write_json(tmp_path / "tokens.json", old_shape)

    written = _write(tmp_path, usage)

    assert written["invocations"] == old_shape["invocations"] + 1
    assert written["elapsed_seconds"] == old_shape["elapsed_seconds"] + 30
    if "model_usage" in old_shape:
        assert written["total_cost_usd"] == pytest.approx(old_shape["total_cost_usd"] + 0.25)
        assert "captured" not in written
    else:
        assert written["input_tokens"] == old_shape["input_tokens"] + _FLAT_USAGE["input_tokens"]
    assert written["dispatches"] == [_entry(cost_source="cli" if usage is _PER_MODEL_USAGE else "none")]


@pytest.mark.parametrize(
    ("usage", "report", "cost_source"),
    [
        (_PER_MODEL_USAGE, _SESSION_REPORT, "cli"),
        ({"captured": False}, _SESSION_REPORT, "session-record"),
        ({"captured": False}, {**_SESSION_REPORT, "cost_source": "estimated"}, "estimated"),
        (_FLAT_USAGE, _SESSION_REPORT, "session-record"),
        (_FLAT_USAGE, None, "none"),
    ],
    ids=["captured", "failed-cost-state", "failed-priced", "flat-with-report", "flat-without-report"],
)
def test_dispatch_entry_takes_its_parts_and_cost_source_from_the_session_report(
    tmp_path: pathlib.Path, usage, report, cost_source
) -> None:
    written = _write(tmp_path, usage, exit_code=137, killed=True, session_usage=report)

    entry = written["dispatches"][-1]
    assert entry["cost_source"] == cost_source
    assert (entry["exit_code"], entry["killed"]) == (137, True)
    for part in token_capture.DISPATCH_PARTS:
        assert entry[part] == (report[part] if report else _NULL_PART)
    assert entry["session_id"] == (report["session_id"] if report else None)
    assert list(entry) == list(_entry())


# The usage record codex_provider's parse-jsonl prints for a stream whose
# turn.completed usage is input 100 (40 of them cached) and output 7.
_CODEX_USAGE = {
    "input_tokens": 100,
    "output_tokens": 7,
    "cache_read_input_tokens": 40,
    "cache_creation_input_tokens": 0,
    "session_id": "th-123",
}
_CODEX_MODEL = "gpt-5.3-codex"


def _codex_priced_cost(input_tokens: int, output_tokens: int, cache_read: int) -> float:
    """The kanban table's price of a codex call: its input less the cache reads inside it at the input rate."""
    rates = _PRICING["providers"]["codex"]["models"][_CODEX_MODEL]
    return (
        (input_tokens - cache_read) * rates["input_per_1m"]
        + output_tokens * rates["output_per_1m"]
        + cache_read * rates["cache_read_per_1m"]
    ) / 1_000_000


def _assert_codex_entry(entry: dict, cost: float | None, cost_source: str) -> None:
    """*entry* carries _CODEX_USAGE in role_agent at *cost*, zeros elsewhere, turns and the split null."""
    unsplit = {"turns": None, "cache_write_5m": None, "cache_write_1h": None}
    assert entry["cost_source"] == cost_source
    role_agent = dict(entry["role_agent"])
    role_cost = role_agent.pop("cost_usd")
    assert role_agent == {**unsplit, "input": 100, "output": 7, "cache_read": 40}
    assert role_cost is None if cost is None else role_cost == pytest.approx(cost)
    zero_cost = None if cost is None else 0.0
    for part in ("wrapper", "other_agents"):
        assert entry[part] == {**unsplit, "input": 0, "output": 0, "cache_read": 0, "cost_usd": zero_cost}, part
    assert list(entry) == list(_entry())


@pytest.mark.parametrize(
    ("pricing", "root_set", "cost", "cost_source"),
    [
        (_PRICING, True, _codex_priced_cost(100, 7, 40), "estimated"),
        (None, True, _codex_priced_cost(100, 7, 40), "estimated"),
        (None, False, _codex_priced_cost(100, 7, 40), "estimated"),
        ({}, True, None, "none"),
    ],
    ids=["given-table", "kanban-table", "no-root-own-tree-table", "model-not-listed"],
)
def test_a_captured_codex_call_without_a_report_carries_its_tokens_and_priced_cost(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, pricing, root_set, cost, cost_source
) -> None:
    # A kanban root with no table of its own: the default is this tree's table.
    # With no root set the call still succeeds on this tree's table, and a
    # HOME kanban's empty table is never read.
    decoy = tmp_path / "home" / "pgai_agent_kanban" / "scripts" / "lib" / "token_pricing.json"
    decoy.parent.mkdir(parents=True)
    decoy.write_text("{}", encoding="utf-8")
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    if root_set:
        monkeypatch.setenv("PGAI_AGENT_KANBAN_ROOT_PATH", str(tmp_path / "kanban"))
    else:
        monkeypatch.delenv("PGAI_AGENT_KANBAN_ROOT_PATH", raising=False)
    kwargs = {} if pricing is None else {"pricing": pricing}

    written = _write(tmp_path, _CODEX_USAGE, model=_CODEX_MODEL, provider="codex", session_id="th-123", **kwargs)

    [entry] = written["dispatches"]
    assert (entry["session_id"], entry["provider"]) == ("th-123", "codex")
    _assert_codex_entry(entry, cost, cost_source)
    assert cost is None or cost > 0
    assert [written[key] for key in ("input_tokens", "output_tokens", "cache_read_input_tokens")] == [100, 7, 40]
    assert "total_cost_usd" not in written and "captured" not in written


#: A table pricing _CODEX_MODEL at fixed rates: $1.75 input, $0.175 cache read, $14.00 output per 1M.
_FIXED_CODEX_PRICING = {
    "providers": {
        "codex": {"models": {_CODEX_MODEL: {"input_per_1m": 1.75, "cache_read_per_1m": 0.175, "output_per_1m": 14.0}}}
    }
}


@pytest.mark.parametrize(
    ("provider", "input_tokens", "cost"),
    [
        ("codex", 100, (60 * 1.75 + 40 * 0.175 + 7 * 14.0) / 1e6),
        ("codex", 30, (0 * 1.75 + 40 * 0.175 + 7 * 14.0) / 1e6),
        ("claude", 100, (100 * 1.75 + 40 * 0.175 + 7 * 14.0) / 1e6),
    ],
    ids=["codex-cache-reads-inside-input", "codex-cache-reads-above-input", "claude-input-in-full"],
)
def test_an_own_usage_entry_prices_each_codex_cache_read_once(
    tmp_path: pathlib.Path, provider: str, input_tokens: int, cost: float
) -> None:
    """A codex call's 40 cache reads are part of its input count, so only the rest is priced at the
    input rate, and never below 0; a claude record's input count excludes them and is priced in full."""
    usage = {**_CODEX_USAGE, "input_tokens": input_tokens}

    written = _write(tmp_path, usage, model=_CODEX_MODEL, provider=provider, pricing=_FIXED_CODEX_PRICING)

    role_agent = written["dispatches"][0]["role_agent"]
    assert (role_agent["input"], role_agent["cache_read"], role_agent["output"]) == (input_tokens, 40, 7)
    assert role_agent["cost_usd"] == pytest.approx(cost)
    assert written["input_tokens"] == input_tokens, "the record keeps the input count as reported"


def test_a_failed_codex_call_keeps_null_figures_and_the_earlier_entry_and_totals(tmp_path: pathlib.Path) -> None:
    first = _write(tmp_path, _CODEX_USAGE, model=_CODEX_MODEL, provider="codex", pricing=_PRICING)
    failure = {"captured": False, "reason": "no turn.completed event in the codex stream", "session_id": "th-124"}

    written = _write(tmp_path, failure, model=_CODEX_MODEL, provider="codex", killed=True, pricing=_PRICING)

    earlier, entry = written["dispatches"]
    assert earlier == first["dispatches"][0]
    assert written["captured"] is False and "total_cost_usd" not in written
    for key in ("input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"):
        assert written[key] == first[key], key
    assert (entry["killed"], entry["cost_source"]) == (True, "none")
    assert all(entry[part] == _NULL_PART for part in token_capture.DISPATCH_PARTS)


# A claude call costing 1.25 and a codex call the fixed table prices at 0.287:
# 60,000 fresh input at 1.75, 40,000 cache reads at 0.175, 12,500 output at 14.00 per 1M.
_CLAUDE_MODEL = "claude-opus-4-8"
_CLAUDE_CALL = per_model_call(model=_CLAUDE_MODEL, cost_usd=1.25)
_CODEX_CALL = {**_CODEX_USAGE, "input_tokens": 100_000, "output_tokens": 12_500, "cache_read_input_tokens": 40_000}
_CODEX_CALL_COST = 0.287
_CODEX_ENTRY = {
    "input_tokens": 60_000,
    "output_tokens": 12_500,
    "cache_creation_input_tokens": 0,
    "cache_read_input_tokens": 40_000,
}
_CALLS = {"claude": (_CLAUDE_CALL, _CLAUDE_MODEL), "codex": (_CODEX_CALL, _CODEX_MODEL)}


def _write_calls(tmp_path: pathlib.Path, providers: list[str]) -> dict:
    """Write one call per provider in *providers* (in order) into one file; return the last write."""
    written: dict = {}
    for provider in providers:
        usage, model = _CALLS[provider]
        written = _write(tmp_path, usage, model=model, provider=provider, pricing=_FIXED_CODEX_PRICING)
    return written


@pytest.mark.parametrize(
    "providers", [["claude", "codex"], ["codex", "claude"]], ids=["claude-then-codex", "codex-then-claude"]
)
def test_a_task_run_on_both_providers_sums_both_calls_in_the_per_model_shape(
    tmp_path: pathlib.Path, providers: list[str]
) -> None:
    """The flat codex side is converted to the per-model shape before summing: the total cost is
    the claude call's own 1.25 plus the codex call's table price, and every model keeps its counts."""
    written = _write_calls(tmp_path, providers)

    assert written["total_cost_usd"] == pytest.approx(1.25 + _CODEX_CALL_COST)
    assert set(written["model_usage"]) == {_CLAUDE_MODEL, _CODEX_MODEL}
    assert written["model_usage"][_CLAUDE_MODEL] == _CLAUDE_CALL["model_usage"][_CLAUDE_MODEL]
    codex_entry = dict(written["model_usage"][_CODEX_MODEL])
    assert codex_entry.pop("cost_usd") == pytest.approx(_CODEX_CALL_COST)
    assert codex_entry == _CODEX_ENTRY, "its input counted as the part not served from cache"
    assert (written["provider"], written["invocations"], written["elapsed_seconds"]) == (providers[-1], 2, 60)
    assert not any(key in written for key in ("model", "input_tokens", "output_tokens"))
    assert [entry["provider"] for entry in written["dispatches"]] == providers
    codex_dispatch = written["dispatches"][providers.index("codex")]
    assert codex_dispatch["role_agent"]["cost_usd"] == pytest.approx(_CODEX_CALL_COST)


def test_later_calls_after_a_provider_switch_keep_summing(tmp_path: pathlib.Path) -> None:
    written = _write_calls(tmp_path, ["claude", "codex", "codex", "claude"])

    assert written["total_cost_usd"] == pytest.approx(2 * 1.25 + 2 * _CODEX_CALL_COST)
    assert written["model_usage"][_CODEX_MODEL]["output_tokens"] == 2 * 12_500
    assert written["model_usage"][_CLAUDE_MODEL]["output_tokens"] == 2 * _CLAUDE_CALL["output_tokens"]
    assert written["invocations"] == 4


def test_a_codex_call_into_a_claude_record_the_table_cannot_price_adds_its_tokens_at_no_cost(
    tmp_path: pathlib.Path,
) -> None:
    _write(tmp_path, _CLAUDE_CALL, model=_CLAUDE_MODEL)
    written = _write(tmp_path, _CODEX_CALL, model="unlisted-model", provider="codex", pricing={})

    assert written["total_cost_usd"] == pytest.approx(1.25)
    assert written["model_usage"]["unlisted-model"] == {**_CODEX_ENTRY, "cost_usd": 0.0}
    assert written["dispatches"][-1]["cost_source"] == "none"


@pytest.mark.parametrize(
    "first",
    [None, {"captured": False, "reason": "boom"}],
    ids=["codex-then-codex", "failed-first-call-then-codex"],
)
def test_a_task_on_codex_alone_keeps_the_flat_shape(tmp_path: pathlib.Path, first: dict | None) -> None:
    """Empty per-model totals (a failed first call's) are not converted into: one provider, one shape."""
    _write(tmp_path, first or _CODEX_CALL, model=_CODEX_MODEL, provider="codex", pricing=_FIXED_CODEX_PRICING)
    written = _write(tmp_path, _CODEX_CALL, model=_CODEX_MODEL, provider="codex", pricing=_FIXED_CODEX_PRICING)

    assert "model_usage" not in written and "total_cost_usd" not in written
    assert written["model"] == _CODEX_MODEL
    assert written["output_tokens"] == (1 if first else 2) * 12_500


def test_write_tokens_cli_prices_a_codex_call_from_the_kanban_table(tmp_path: pathlib.Path) -> None:
    tokens = tmp_path / "tokens.json"

    result = _run_cli(
        tmp_path,
        "write-tokens",
        "--session-id=th-123",
        "--exit-code=0",
        "--",
        json.dumps(_CODEX_USAGE),
        str(tokens),
        _CODEX_MODEL,
        "codex",
        "coder",
        "30",
        "none",
        "",
    )

    assert (result.returncode, result.stdout, result.stderr) == (0, "", "")
    [entry] = json.loads(tokens.read_text(encoding="utf-8"))["dispatches"]
    assert (entry["session_id"], entry["exit_code"]) == ("th-123", 0)
    _assert_codex_entry(entry, _codex_priced_cost(100, 7, 40), "estimated")


def test_dispatch_entry_session_id_argument_wins_and_odd_figures_read_as_null(tmp_path: pathlib.Path) -> None:
    report = {"session_id": "from-report", "wrapper": {"turns": "3", "input": True, "output": 4.5}, "role_agent": []}

    entry = _write(tmp_path, _PER_MODEL_USAGE, session_id="given", session_usage=report)["dispatches"][0]

    assert entry["session_id"] == "given"
    assert entry["wrapper"] == {**_NULL_PART, "output": 4.5}
    assert entry["role_agent"] == _NULL_PART


def test_dispatch_entry_cost_source_argument_overrides_and_is_checked(tmp_path: pathlib.Path) -> None:
    assert _write(tmp_path, _PER_MODEL_USAGE, cost_source="session-record")["dispatches"][0]["cost_source"] == (
        "session-record"
    )
    before = (tmp_path / "tokens.json").read_bytes()

    with pytest.raises(ValueError, match="cost_source 'bogus'"):
        _write(tmp_path, _PER_MODEL_USAGE, cost_source="bogus")
    assert (tmp_path / "tokens.json").read_bytes() == before


@pytest.mark.parametrize("report_source", ["cli", "estimated"])
def test_a_failed_call_with_a_session_report_merges_the_reports_usage(tmp_path: pathlib.Path, report_source) -> None:
    _write(tmp_path, _PER_MODEL_USAGE, session_id="s1")
    report = {**_SESSION_REPORT, "cost_source": report_source}

    written = _write(tmp_path, {"captured": False, "reason": "parse failed"}, session_id="s2", session_usage=report)

    total = _SESSION_REPORT["total"]
    assert (written["captured"], written["reason"]) == (False, "parse failed" + token_capture.RECOVERED_REASON_SUFFIX)
    assert written["total_cost_usd"] == pytest.approx(0.25 + total["cost_usd"])
    assert written["model_usage"]["mod"] == {
        "input_tokens": total["input"],
        "output_tokens": total["output"],
        "cache_creation_input_tokens": total["cache_write_5m"] + total["cache_write_1h"],
        "cache_read_input_tokens": total["cache_read"],
        "cost_usd": total["cost_usd"],
    }
    assert written["model_usage"]["m1"] == _PER_MODEL_USAGE["model_usage"]["m1"]
    entry = written["dispatches"][1]
    assert entry["cost_source"] == ("session-record" if report_source == "cli" else "estimated")
    assert entry["role_agent"] == _SESSION_REPORT["role_agent"]


def test_a_recovered_call_into_a_flat_file_sums_flat_counts(tmp_path: pathlib.Path) -> None:
    _write(tmp_path, _FLAT_USAGE)

    written = _write(tmp_path, {"captured": False}, session_usage=_SESSION_REPORT)

    total = _SESSION_REPORT["total"]
    assert "model_usage" not in written and "total_cost_usd" not in written
    assert written["input_tokens"] == _FLAT_USAGE["input_tokens"] + total["input"]
    assert written["cache_creation_input_tokens"] == 1 + total["cache_write_5m"] + total["cache_write_1h"]
    assert written["reason"] == "no usage emitted" + token_capture.RECOVERED_REASON_SUFFIX


@pytest.mark.parametrize(
    ("usage", "report"),
    [
        ({"captured": False, "total_cost_usd": 0.125, "model_usage": {}}, _SESSION_REPORT),
        ({"captured": False, "input_tokens": 3}, _SESSION_REPORT),
        ({"captured": False}, {**_SESSION_REPORT, "total": {"cost_usd": "n/a"}}),
        ({"captured": False}, None),
        (_PER_MODEL_USAGE, _SESSION_REPORT),
    ],
    ids=["own-cost", "own-tokens", "no-total-cost", "no-report", "captured"],
)
def test_usage_is_taken_from_the_report_only_for_a_failed_call_without_its_own(
    tmp_path: pathlib.Path, usage, report
) -> None:
    written = _write(tmp_path, usage, session_usage=report)

    assert token_capture.RECOVERED_REASON_SUFFIX not in written.get("reason", "")
    assert written.get("total_cost_usd", 0) == pytest.approx(usage.get("total_cost_usd", 0))


def test_a_write_failing_before_its_rename_leaves_the_previous_file(tmp_path: pathlib.Path, monkeypatch) -> None:
    _write(tmp_path, _PER_MODEL_USAGE)
    tokens = tmp_path / "tokens.json"
    before = tokens.read_bytes()
    staged: list[dict] = []

    def refuse_rename(source: str, target: str) -> None:
        staged.append(json.loads(pathlib.Path(source).read_text(encoding="utf-8")))
        raise OSError("rename refused")

    monkeypatch.setattr(os, "replace", refuse_rename)
    with pytest.raises(OSError, match="rename refused"):
        _write(tmp_path, _PER_MODEL_USAGE)
    monkeypatch.undo()

    assert staged and staged[0]["invocations"] == 2, "the new record was written before the rename step"
    assert tokens.read_bytes() == before
    assert _token_files(tmp_path) == ["tokens.json"], "no scratch file is left behind"


@pytest.mark.parametrize(
    "content",
    [b"not json", b"[1, 2]", b'"text"', b"\xff\xfe{}", b'{"invocations": 2,'],
    ids=["not-json", "list", "string", "not-utf8", "truncated"],
)
def test_an_unreadable_file_is_kept_under_the_next_free_name(tmp_path: pathlib.Path, content: bytes) -> None:
    tokens = tmp_path / "tokens.json"
    (tmp_path / "tokens.json.unreadable-1").write_bytes(b"an earlier one")
    tokens.write_bytes(content)
    lines: list[str] = []

    written = _write(tmp_path, _PER_MODEL_USAGE, warn=lines.append)

    kept = tmp_path / "tokens.json.unreadable-2"
    assert kept.read_bytes() == content
    assert (tmp_path / "tokens.json.unreadable-1").read_bytes() == b"an earlier one"
    assert len(lines) == 1 and str(kept) in lines[0] and str(tokens) in lines[0]
    assert lines[0].startswith("token_capture: WARNING:")
    assert written["invocations"] == 1 and written["dispatches"] == [_entry()]
    assert written["total_cost_usd"] == 0.25


def test_an_empty_file_reads_as_no_record_and_is_not_kept(tmp_path: pathlib.Path) -> None:
    (tmp_path / "tokens.json").write_bytes(b"")
    lines: list[str] = []

    assert _write(tmp_path, _PER_MODEL_USAGE, warn=lines.append)["invocations"] == 1
    assert lines == [] and _token_files(tmp_path) == ["tokens.json"]


def test_load_usage_record_reads_empty_and_invalid_text_as_no_usage() -> None:
    assert token_capture.load_usage_record("") == {}
    assert token_capture.load_usage_record(" {} ") == {}
    assert token_capture.load_usage_record("not json") == {}
    assert token_capture.load_usage_record('{"input_tokens":1}') == {"input_tokens": 1}


def test_write_tokens_cli(tmp_path: pathlib.Path) -> None:
    tokens = tmp_path / "tokens.json"

    ok = _run_cli(
        tmp_path, "write-tokens", "--", json.dumps(_FLAT_USAGE), str(tokens), "mod", "claude", "coder", "-5", "", ""
    )
    refused = _run_cli(tmp_path, "write-tokens", "[1]", str(tokens), "mod", "claude", "coder", "1")
    unwritable = _run_cli(tmp_path, "write-tokens", "{}", str(tmp_path), "mod", "claude", "coder", "1")

    assert ok.returncode == 0 and ok.stdout == "", ok.stderr
    written = json.loads(tokens.read_text(encoding="utf-8"))
    assert written["elapsed_seconds"] == 0 and written["rc_version"] == "none"
    assert refused.returncode == 1 and len(refused.stderr.splitlines()) == 1
    assert unwritable.returncode == 1
    assert unwritable.stderr.startswith("token_capture: cannot write tokens.json:")


def test_write_tokens_cli_records_the_per_call_options(tmp_path: pathlib.Path) -> None:
    tokens = tmp_path / "tokens.json"
    common = (str(tokens), "mod", "claude", "coder", "9")

    given = _run_cli(
        tmp_path,
        "write-tokens",
        "--session-id=sess-9",
        "--exit-code=-9",
        "--killed",
        f"--session-usage={json.dumps(_SESSION_REPORT)}",
        "--cost-source=estimated",
        "--",
        json.dumps({"captured": False, "reason": "killed"}),
        *common,
    )
    defaults = _run_cli(tmp_path, "write-tokens", "--exit-code", "abc", "--session-usage", "not json", "{}", *common)
    refused = _run_cli(tmp_path, "write-tokens", "--cost-source", "bogus", "{}", *common)

    assert (given.returncode, given.stdout, given.stderr) == (0, "", "")
    assert defaults.returncode == 0, defaults.stderr
    assert refused.returncode == 2 and "--cost-source" in refused.stderr
    first, second = json.loads(tokens.read_text(encoding="utf-8"))["dispatches"]
    assert first == _entry(
        session_id="sess-9",
        exit_code=-9,
        killed=True,
        elapsed_seconds=9,
        cost_source="estimated",
        wrapper=_SESSION_REPORT["wrapper"],
        role_agent=_SESSION_REPORT["role_agent"],
        other_agents=_SESSION_REPORT["other_agents"],
    )
    assert second == _entry(elapsed_seconds=9, cost_source="none")


def test_unmerged_session_ids_lists_each_unrecorded_call_once_with_its_seconds(tmp_path: pathlib.Path) -> None:
    _write(tmp_path, _PER_MODEL_USAGE, session_id="merged")
    sessions = tmp_path / "dispatch-sessions.txt"
    sessions.write_text(
        "merged\t2026-01-02T03:00:00+00:00\n"
        "lost\t2026-01-02T03:00:00+00:00\n"
        "\t2026-01-02T03:00:30+00:00\n"
        "lost\t2026-01-02T03:01:00+00:00\n"
        "  bare-id  \n"
        "later\t2026-01-02T03:10:00+00:00\n",
        encoding="utf-8",
    )
    now = datetime.datetime(2026, 1, 2, 3, 2, 5, tzinfo=datetime.UTC)

    calls = token_capture.unmerged_session_ids(sessions, tmp_path / "tokens.json", now=now)

    assert calls == [("lost", 125), ("bare-id", 0), ("later", 0)]
    assert token_capture.unmerged_session_ids(tmp_path / "absent.txt", tmp_path / "tokens.json") == []
    (tmp_path / "tokens.json").write_text("{not json", encoding="utf-8")
    assert [call[0] for call in token_capture.unmerged_session_ids(sessions, tmp_path / "tokens.json", now=now)] == [
        "merged",
        "lost",
        "bare-id",
        "later",
    ]


def test_unmerged_sessions_cli_prints_tab_separated_calls(tmp_path: pathlib.Path) -> None:
    _write(tmp_path, _PER_MODEL_USAGE, session_id="merged")
    sessions = tmp_path / "dispatch-sessions.txt"
    sessions.write_text("merged\t2026-01-02T03:00:00+00:00\nlost\tnot-a-time\n", encoding="utf-8")

    listed = _run_cli(tmp_path, "unmerged-sessions", str(sessions), str(tmp_path / "tokens.json"))
    none = _run_cli(tmp_path, "unmerged-sessions", str(tmp_path / "absent.txt"), str(tmp_path / "tokens.json"))

    assert (listed.returncode, listed.stdout, listed.stderr) == (0, "lost\t0\n", "")
    assert (none.returncode, none.stdout) == (0, "")


@pytest.mark.parametrize(
    ("call_ids", "expected"),
    [
        (None, []),
        ([], [("", 120), ("", 60)]),
        (["thread-a"], [("", 60)]),
        (["thread-a", ""], []),
        (["named", "thread-a"], [("", 60)]),
    ],
    ids=["no-list-skips-them", "none-captured", "first-captured", "both-captured", "named-ids-account-for-none"],
)
@pytest.mark.parametrize("no_id", ["", "unknown"], ids=["empty-id", "unknown-id"])
def test_unmerged_session_ids_lists_empty_id_calls_the_call_ids_list_does_not_account_for(
    tmp_path: pathlib.Path, call_ids: list[str] | None, expected: list[tuple[str, int]], no_id: str
) -> None:
    sessions = tmp_path / "dispatch-sessions.txt"
    sessions.write_text(
        f"named\t2026-01-02T03:00:00+00:00\n{no_id}\t2026-01-02T03:00:00+00:00\n\n{no_id}\t2026-01-02T03:01:00+00:00\n",
        encoding="utf-8",
    )
    _write(tmp_path, _PER_MODEL_USAGE, session_id="named")
    now = datetime.datetime(2026, 1, 2, 3, 2, 0, tzinfo=datetime.UTC)

    calls = token_capture.unmerged_session_ids(sessions, tmp_path / "tokens.json", now=now, call_ids=call_ids)

    assert calls == expected


def test_unmerged_sessions_cli_reads_the_call_ids_list(tmp_path: pathlib.Path) -> None:
    sessions = tmp_path / "dispatch-sessions.txt"
    sessions.write_text("\tnot-a-time\n\tnot-a-time\n", encoding="utf-8")
    call_ids = tmp_path / "call-ids"
    call_ids.write_text("thread-a\n", encoding="utf-8")

    listed = _run_cli(
        tmp_path, "unmerged-sessions", "--call-ids", str(call_ids), str(sessions), str(tmp_path / "tokens.json")
    )
    unlisted = _run_cli(tmp_path, "unmerged-sessions", str(sessions), str(tmp_path / "tokens.json"))
    unreadable = _run_cli(
        tmp_path, "unmerged-sessions", "--call-ids", str(tmp_path / "gone"), str(sessions), str(tmp_path / "t.json")
    )

    assert (listed.returncode, listed.stdout, listed.stderr) == (0, "\t0\n", "")
    assert (unlisted.returncode, unlisted.stdout) == (0, "")
    assert (unreadable.returncode, unreadable.stdout) == (0, "")
    assert "cannot read the call ids list" in unreadable.stderr


# ---------------------------------------------------------------------------
# (c) the dominant-model read
# ---------------------------------------------------------------------------


def test_dominant_model_with_one_model(tmp_path: pathlib.Path) -> None:
    tokens = _write_json(tmp_path / "tokens.json", {"model_usage": {"only": {"output_tokens": 1}}})

    assert token_capture.dominant_output_token_model(tokens) == "only"


def test_dominant_model_ranks_several_by_output_tokens_with_alphabetical_ties(tmp_path: pathlib.Path) -> None:
    tokens = _write_json(
        tmp_path / "tokens.json",
        {
            "model_usage": {
                "busy-input": {"input_tokens": 10_000, "output_tokens": 2},
                "zeta": {"output_tokens": 50},
                "alpha": {"output_tokens": 50},
                "not-an-entry": "text",
                "bad-count": {"output_tokens": "many"},
            }
        },
    )

    assert token_capture.dominant_output_token_model(tokens) == "alpha"


@pytest.mark.parametrize("shape", ["old", "dispatch"])
def test_dominant_model_is_the_same_for_either_shape(tmp_path: pathlib.Path, shape: str) -> None:
    calls = [
        per_model_call(model="claude-opus-4-8", output_tokens=40, input_tokens=90_000),
        per_model_call(model="claude-haiku-4-5-20251001", output_tokens=900),
        per_model_call(model="claude-opus-4-8", output_tokens=40),
        FAILED_CALL,
    ]
    record = write_dispatch_shape(tmp_path / "tokens.json", calls)
    tokens = tmp_path / "tokens.json"
    if shape == "old":
        tokens = _write_json(tmp_path / "old-tokens.json", old_shape(record))

    assert ("dispatches" in json.loads(tokens.read_text(encoding="utf-8"))) is (shape == "dispatch")
    assert token_capture.dominant_output_token_model(tokens) == "claude-haiku-4-5-20251001"


@pytest.mark.parametrize(
    "content",
    [
        None,  # no file at all
        "not json",
        "[1, 2]",
        '{"model": "m", "input_tokens": 5}',
        '{"model_usage": null}',
        '{"model_usage": {}}',
        '{"model_usage": {"m": {"output_tokens": 0}}}',
    ],
)
def test_dominant_model_undeterminable_returns_none(tmp_path: pathlib.Path, content) -> None:
    tokens = tmp_path / "tokens.json"
    if content is not None:
        tokens.write_text(content, encoding="utf-8")

    assert token_capture.dominant_output_token_model(tokens) is None


def test_dominant_model_cli_exit_status(tmp_path: pathlib.Path) -> None:
    tokens = _write_json(tmp_path / "tokens.json", {"model_usage": {"m": {"output_tokens": 3}}})

    found = _run_cli(tmp_path, "dominant-model", str(tokens))
    missing = _run_cli(tmp_path, "dominant-model", str(tmp_path / "absent.json"))

    assert (found.returncode, found.stdout) == (0, "m\n")
    assert (missing.returncode, missing.stdout, missing.stderr) == (1, "", "")


# ---------------------------------------------------------------------------
# token_capture.sh reaches the module through pp_run_ops
# ---------------------------------------------------------------------------


def test_token_capture_sh_parses_and_writes_through_the_module(tmp_path: pathlib.Path) -> None:
    response = _write_json(tmp_path / "raw.json", _CLAUDE_RESPONSE)
    artifacts = tmp_path / "artifacts"
    script = tmp_path / "capture.sh"
    script.write_text(
        "set -euo pipefail\n" f'source "{_TOKEN_CAPTURE_SH}"\n'
        f'usage="$(token_capture_parse_result "{response}" "{tmp_path / "result.txt"}" claude-opus-4-8)"\n'
        'echo "$usage"\n'
        f'token_capture_merge_into_task_artifacts "$usage" "{artifacts}" mod claude coder 12 "" high\n',
        encoding="utf-8",
    )

    result = subprocess.run(
        ["bash", str(script)],
        capture_output=True,
        text=True,
        env=_env(tmp_path, PGAI_AGENT_KANBAN_TEMP_DIR=str(tmp_path / "temp")),
        cwd=str(tmp_path),
        timeout=60,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["canonical_model_id"] == "claude-opus-4-8"
    assert (tmp_path / "result.txt").read_text(encoding="utf-8") == "the agent's answer"
    written = json.loads((artifacts / "tokens.json").read_text(encoding="utf-8"))
    assert written["rc_version"] == "none"
    assert written["elapsed_seconds"] == 12
    assert written["effort"] == "high"
    assert set(written["model_usage"]) == {"claude-opus-4-8", "claude-haiku-4-5-20251001"}
    assert written["dispatches"] == [_entry(elapsed_seconds=12)]


# The jq a host may have is never called: a jq ahead of it on PATH records
# any call, and the hidden case shadows both the name and its lookup.
_RECORDING_JQ = '#!/usr/bin/env bash\necho "$@" >> "$JQ_CALLS"\nexit 0\n'
_HIDE_JQ = (
    'command() { if [[ "$1" == "-v" && "$2" == "jq" ]]; then return 1; fi; builtin command "$@"; }\n'
    "jq() { return 127; }\n"
)
_TIMESTAMP_RE = re.compile(rb'"timestamp": "[^"]*"')


def _merge_sequence(tmp_path: pathlib.Path, name: str, *, hide_jq: bool) -> tuple[bytes, pathlib.Path]:
    """Merge success, failed parse, success into tmp_path/name/artifacts via
    token_capture.sh; return the tokens.json bytes, timestamp blanked."""
    folder = tmp_path / name
    bin_dir = folder / "bin"
    bin_dir.mkdir(parents=True)
    jq_calls = folder / "jq-calls"
    (bin_dir / "jq").write_text(_RECORDING_JQ, encoding="utf-8")
    (bin_dir / "jq").chmod(0o755)
    usage = json.dumps(_PER_MODEL_USAGE)
    failure = json.dumps({"captured": False, "reason": "usage parse failed (exit 1)"})
    artifacts = folder / "artifacts"
    body = (
        f'export PATH="{bin_dir}:$PATH"\n'
        + (_HIDE_JQ if hide_jq else "")
        + f"token_capture_merge_into_task_artifacts '{usage}' '{artifacts}' mod claude coder 10 v1.2.3 high s1 0\n"
        + f"token_capture_merge_into_task_artifacts '{failure}' '{artifacts}' mod claude coder 3 v1.2.3 '' s2 1 false\n"
        + f"token_capture_merge_into_task_artifacts '{usage}' '{artifacts}' mod claude coder 5 v1.2.3 '' s3 0\n"
    )
    result = subprocess.run(
        ["bash", "-c", f'set -euo pipefail\nsource "{_TOKEN_CAPTURE_SH}"\n{body}'],
        capture_output=True,
        text=True,
        env=_env(tmp_path, PGAI_AGENT_KANBAN_TEMP_DIR=str(tmp_path / "temp"), JQ_CALLS=str(jq_calls)),
        cwd=str(tmp_path),
        timeout=60,
        check=False,
    )
    assert result.returncode == 0 and result.stderr == "", result.stderr
    assert not jq_calls.exists(), f"jq was called: {jq_calls.read_text(encoding='utf-8')}"
    return _TIMESTAMP_RE.sub(b'"timestamp": ""', (artifacts / "tokens.json").read_bytes()), artifacts


def test_token_capture_sh_writes_the_same_bytes_with_jq_on_path_and_hidden(tmp_path: pathlib.Path) -> None:
    with_jq, artifacts = _merge_sequence(tmp_path, "with-jq", hide_jq=False)
    without_jq, _ = _merge_sequence(tmp_path, "without-jq", hide_jq=True)

    assert with_jq == without_jq
    written = json.loads(with_jq)
    assert [entry["session_id"] for entry in written["dispatches"]] == ["s1", "s2", "s3"]
    assert [entry["exit_code"] for entry in written["dispatches"]] == [0, 1, 0]
    assert written["dispatches"][1]["cost_source"] == "none" and written["dispatches"][1]["killed"] is False
    assert written["total_cost_usd"] == pytest.approx(0.5) and written["invocations"] == 3
    assert sorted(path.name for path in artifacts.iterdir()) == ["tokens.json"]


def test_token_capture_sh_passes_the_per_call_inputs_through(tmp_path: pathlib.Path) -> None:
    artifacts = tmp_path / "artifacts"
    report = json.dumps(_SESSION_REPORT)
    result = _run_sourced(
        tmp_path,
        f"token_capture_merge_into_task_artifacts '{{}}' '{artifacts}' mod claude coder 8 '' '' "
        f"sess-1 -15 TRUE '{report}' session-record\n"
        f"token_capture_merge_into_task_artifacts '{{}}' '{artifacts}' mod claude coder 8 '' '' '' '' no '' ''\n",
    )

    assert result.returncode == 0 and result.stderr == "", result.stderr
    first, second = json.loads((artifacts / "tokens.json").read_text(encoding="utf-8"))["dispatches"]
    assert first == _entry(
        session_id="sess-1",
        exit_code=-15,
        killed=True,
        elapsed_seconds=8,
        cost_source="session-record",
        wrapper=_SESSION_REPORT["wrapper"],
        role_agent=_SESSION_REPORT["role_agent"],
        other_agents=_SESSION_REPORT["other_agents"],
    )
    assert second == _entry(elapsed_seconds=8, cost_source="none")


# ---------------------------------------------------------------------------
# the model recorded when the provider's output names none
# ---------------------------------------------------------------------------


def _run_sourced(tmp_path: pathlib.Path, body: str) -> subprocess.CompletedProcess:
    """Run *body* in bash with token_capture.sh sourced."""
    return subprocess.run(
        ["bash", "-c", f'source "{_TOKEN_CAPTURE_SH}"\n{body}'],
        capture_output=True,
        text=True,
        env=_env(tmp_path, PGAI_AGENT_KANBAN_TEMP_DIR=str(tmp_path / "temp")),
        cwd=str(tmp_path),
        timeout=60,
        check=False,
    )


@pytest.mark.parametrize(
    ("selected", "recorded", "warns"),
    [
        ("", "unknown", False),
        ("mystery", "mystery", True),
        ("unknown", "unknown", True),
        ("opus", "claude-opus-4-8", False),
        ("sonnet", "claude-sonnet-4-6", False),
        ("haiku", "claude-haiku-4-5-20251001", False),
        ("claude-opus-5-5", "claude-opus-5-5", False),
    ],
    ids=["none-selected", "unrecognised", "unrecognised-unknown", "opus", "sonnet", "haiku", "dashed-id"],
)
def test_record_model_prints_one_line(tmp_path: pathlib.Path, selected: str, recorded: str, warns: bool) -> None:
    run = _run_sourced(tmp_path, f'token_record_model "{selected}"; echo "EXIT=$?"')

    assert run.stdout == f"{recorded}\nEXIT=0\n", run.stdout
    assert ("unrecognised model shortname" in run.stderr) is warns, run.stderr


def test_record_model_with_no_argument_records_unknown(tmp_path: pathlib.Path) -> None:
    run = _run_sourced(tmp_path, "token_record_model")

    assert (run.returncode, run.stdout, run.stderr) == (0, "unknown\n", "")


def test_canonicalize_prints_an_unrecognised_shortname_once_and_returns_1(tmp_path: pathlib.Path) -> None:
    run = _run_sourced(tmp_path, 'm="$(token_canonicalize_model mystery)"; echo "EXIT=$? [$m]"')

    assert run.stdout == "EXIT=1 [mystery]\n", run.stdout
    assert "unrecognised model shortname 'mystery'" in run.stderr, run.stderr


# ---------------------------------------------------------------------------
# token_capture_parse_result's result-text file, as the wake log sees it
# ---------------------------------------------------------------------------

_DRIVER_INVOKE_SH = _TEAM_DIR / "scripts" / "lib" / "wake_driver_invoke.sh"


def _wake_log_append_line() -> str:
    """The wake driver's own line that appends the result-text file to the wake log."""
    lines = [
        line.strip()
        for line in _DRIVER_INVOKE_SH.read_text(encoding="utf-8").splitlines()
        if '>> "$LOG_FILE"' in line and "_tc_result_text" in line
    ]
    assert len(lines) == 1, lines
    return lines[0]


def _parse_and_append(tmp_path: pathlib.Path, raw: pathlib.Path) -> tuple[subprocess.CompletedProcess, str]:
    """Run token_capture_parse_result on *raw*, then the wake log append; return the run and the log."""
    result_text = tmp_path / "result.txt"
    result_text.write_text("", encoding="utf-8")
    wake_log = tmp_path / "wake.log"
    wake_log.write_text("before\n", encoding="utf-8")
    script = tmp_path / "parse.sh"
    script.write_text(
        f'source "{_TOKEN_CAPTURE_SH}"\n'
        f'_tc_result_text="{result_text}"\n'
        f'LOG_FILE="{wake_log}"\n'
        f'token_capture_parse_result "{raw}" "$_tc_result_text" claude-opus-4-8\n'
        'echo "PARSE_EXIT=$?"\n'
        f"{_wake_log_append_line()}\n",
        encoding="utf-8",
    )
    run = subprocess.run(
        ["bash", str(script)],
        capture_output=True,
        text=True,
        env=_env(tmp_path, PGAI_AGENT_KANBAN_TEMP_DIR=str(tmp_path / "temp")),
        cwd=str(tmp_path),
        timeout=60,
        check=False,
    )
    return run, wake_log.read_text(encoding="utf-8")


@pytest.mark.parametrize("present", [True, False], ids=["empty-file", "missing-file"])
def test_empty_provider_output_leaves_the_result_file_empty(tmp_path: pathlib.Path, present: bool) -> None:
    raw = tmp_path / "raw.json"
    if present:
        raw.write_text("", encoding="utf-8")

    run, wake_log = _parse_and_append(tmp_path, raw)

    assert run.stdout.splitlines() == [
        '{"captured":false,"reason":"agent exited without usage output (raw json missing or empty)"}',
        "PARSE_EXIT=1",
    ]
    assert "missing or empty" in run.stderr and "no usage captured" in run.stderr, run.stderr
    assert (tmp_path / "result.txt").read_text(encoding="utf-8") == ""
    assert wake_log == "before\n"


def test_valid_provider_output_appends_the_result_text_newline_ended(tmp_path: pathlib.Path) -> None:
    raw = _write_json(tmp_path / "raw.json", _CLAUDE_RESPONSE)

    run, wake_log = _parse_and_append(tmp_path, raw)

    assert run.stdout.splitlines()[-1] == "PARSE_EXIT=0", run.stdout
    assert wake_log == "before\nthe agent's answer\n"


@pytest.mark.parametrize(
    "raw_text", ["not json at all\n", '{"type":"result","usage":'], ids=["not-json", "truncated-json"]
)
def test_unparseable_provider_output_passes_the_module_failure_record_through(
    tmp_path: pathlib.Path, raw_text: str
) -> None:
    raw = tmp_path / "raw.json"
    raw.write_text(raw_text, encoding="utf-8")

    run, _ = _parse_and_append(tmp_path, raw)

    assert run.stdout.splitlines() == [
        '{"captured": false, "reason": "cannot parse JSON from claude output"}',
        "PARSE_EXIT=1",
    ]
    assert "parse_result failed" in run.stderr, run.stderr


def test_a_parse_that_prints_no_record_still_returns_a_failure_record(tmp_path: pathlib.Path) -> None:
    """A usage block of the wrong type makes the module exit 1 printing
    nothing: the shell side supplies the captured:false record itself."""
    raw = _write_json(tmp_path / "raw.json", {"type": "result", "result": "x", "usage": {"input_tokens": "many"}})

    run, _ = _parse_and_append(tmp_path, raw)

    assert run.stdout.splitlines() == [
        '{"captured":false,"reason":"usage parse failed (exit 1)"}',
        "PARSE_EXIT=1",
    ]
