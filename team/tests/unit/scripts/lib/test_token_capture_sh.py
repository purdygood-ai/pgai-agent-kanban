"""Tests of team/scripts/lib/token_capture.sh."""

from __future__ import annotations

import json
import pathlib
import shlex

import pytest

from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import BashResult, run_bash

SONNET = "claude-sonnet-5-5"
FLAT_USAGE = '{"input_tokens": 7, "output_tokens": 5}'


def capture(tmp_path: pathlib.Path, script: str) -> BashResult:
    """Run *script* in strict bash with the library sourced; $ARTIFACTS is the task's artifacts folder."""
    env = build_scrubbed_env(
        home_dir=tmp_path,
        extra_env={"PGAI_AGENT_KANBAN_ROOT_PATH": str(tmp_path), "ARTIFACTS": str(tmp_path / "artifacts")},
    )
    return run_bash(tmp_path, f"set -euo pipefail; source scripts/lib/token_capture.sh\n{script}", base_env=env)


def tokens(tmp_path: pathlib.Path) -> dict:
    """The task's tokens.json, parsed."""
    return json.loads((tmp_path / "artifacts" / "tokens.json").read_text(encoding="utf-8"))


def claude_response(path: pathlib.Path, cost: float, output_tokens: int) -> str:
    """Write a CLI response with a cost and a per-model split; return its path, quoted for bash."""
    split = {"inputTokens": 10, "outputTokens": output_tokens, "costUSD": cost}
    usage = {"input_tokens": 10, "output_tokens": output_tokens}
    response = {"type": "result", "result": "done", "usage": usage, "total_cost_usd": cost}
    path.write_text(json.dumps({**response, "modelUsage": {SONNET: split}}), encoding="utf-8")
    return shlex.quote(str(path))


@pytest.mark.rule("TOK-01")
def test_two_responses_of_one_task_sum_into_its_tokens_json(tmp_path: pathlib.Path):
    first = claude_response(tmp_path / "1.json", 0.25, 20)
    second = claude_response(tmp_path / "2.json", 0.5, 7)
    result = capture(
        tmp_path,
        f"""for response in {first} {second}; do
            usage="$(token_capture_parse_result "$response" "$response.txt" {SONNET})"
            token_capture_merge_into_task_artifacts "$usage" "$ARTIFACTS" {SONNET} claude coder 30 v1.2.3
        done""",
    )
    assert result.returncode == 0, result.stderr
    record = tokens(tmp_path)
    assert (record["invocations"], record["elapsed_seconds"], record["total_cost_usd"]) == (2, 60, 0.75)
    assert record["model_usage"][SONNET]["output_tokens"] == 27


@pytest.mark.rule("TOK-02")
def test_a_model_shortname_is_recorded_as_its_canonical_id(tmp_path: pathlib.Path):
    result = capture(
        tmp_path,
        f"""for name in opus sonnet haiku; do
            model="$(token_record_model "$name")"
            token_capture_merge_into_task_artifacts '{FLAT_USAGE}' "$ARTIFACTS/$name" "$model" claude coder 30 v1.2.3
        done""",
    )
    assert (result.returncode, result.stderr) == (0, "")
    recorded = {
        name: json.loads((tmp_path / "artifacts" / name / "tokens.json").read_text(encoding="utf-8"))
        for name in ("opus", "sonnet", "haiku")
    }
    assert {name: record["model"] for name, record in recorded.items()} == {
        "opus": "claude-opus-4-8",
        "sonnet": "claude-sonnet-4-6",
        "haiku": "claude-haiku-4-5-20251001",
    }
    assert {record["rc_version"] for record in recorded.values()} == {"v1.2.3"}


@pytest.mark.rule("TOK-02")
def test_an_unmapped_shortname_is_warned_about_and_a_canonical_id_is_not(tmp_path: pathlib.Path):
    unmapped = capture(tmp_path, "token_record_model nosuchname")
    assert unmapped.returncode == 0
    assert "nosuchname" in unmapped.stderr
    canonical = capture(tmp_path, f"token_record_model {SONNET}")
    assert (canonical.stdout, canonical.stderr) == (f"{SONNET}\n", "")


@pytest.mark.rule("TOK-02")
def test_a_task_with_no_rc_is_recorded_without_one(tmp_path: pathlib.Path):
    script = f"token_capture_merge_into_task_artifacts '{FLAT_USAGE}' \"$ARTIFACTS\" {SONNET} claude coder 30"
    assert capture(tmp_path, script).returncode == 0
    assert tokens(tmp_path).get("rc_version", "none") == "none"


@pytest.mark.rule("TOK-03")
@pytest.mark.parametrize(
    "output", ["", "killed before the answer", "[1, 2]"], ids=["empty", "no-json", "not-an-object"]
)
def test_output_that_does_not_parse_keeps_the_earlier_call(tmp_path: pathlib.Path, output: str):
    good = claude_response(tmp_path / "good.json", 0.25, 20)
    (tmp_path / "bad.json").write_text(output, encoding="utf-8")
    result = capture(
        tmp_path,
        f"""for response in {good} {shlex.quote(str(tmp_path / "bad.json"))}; do
            status=0
            usage="$(token_capture_parse_result "$response" "$response.txt" {SONNET})" || status=$?
            echo "$status"
            token_capture_merge_into_task_artifacts "$usage" "$ARTIFACTS" {SONNET} claude coder 30 v1.2.3
        done""",
    )
    assert (result.returncode, result.stdout.split()) == (0, ["0", "1"]), result.stderr
    record = tokens(tmp_path)
    assert (record["captured"], record["invocations"], record["total_cost_usd"]) == (False, 2, 0.25)
    assert record["model_usage"][SONNET]["output_tokens"] == 20
    assert record["reason"]


@pytest.mark.rule("TOK-04")
def test_the_values_of_a_call_reach_its_dispatches_entry(tmp_path: pathlib.Path):
    part = {"turns": 3, "input": 1, "output": 2, "cache_read": 4, "cache_write_5m": 5, "cache_write_1h": 6}
    report = json.dumps({"role_agent": {**part, "cost_usd": 0.5}})
    result = capture(
        tmp_path,
        'token_capture_merge_into_task_artifacts \'{"captured": false}\' "$ARTIFACTS" '
        f"{SONNET} claude coder 42 v1.2.3 '' session-1 143 true {shlex.quote(report)} estimated",
    )
    assert result.returncode == 0, result.stderr
    (entry,) = tokens(tmp_path)["dispatches"]
    given = {key: entry[key] for key in ("session_id", "exit_code", "killed", "elapsed_seconds", "cost_source")}
    assert given == {
        "session_id": "session-1",
        "exit_code": 143,
        "killed": True,
        "elapsed_seconds": 42,
        "cost_source": "estimated",
    }
    assert entry["role_agent"] == {**part, "cost_usd": 0.5}
