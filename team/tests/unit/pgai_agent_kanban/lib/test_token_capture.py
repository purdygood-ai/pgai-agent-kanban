"""Tests of team/pgai_agent_kanban/lib/token_capture.py."""

from __future__ import annotations

import datetime
import json
import pathlib
import subprocess
import sys

import pytest

from pgai_agent_kanban.lib.claude_session_usage import session_usage
from pgai_agent_kanban.lib.token_capture import load_usage_record, unmerged_session_ids, write_tokens_record
from tests.fixtures.claude_session_records import Subagent, assistant_line, cost_state_line, write_session
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.fixtures.tokens_json_shapes import FAILED_CALL, old_shape, per_model_call, write_record

TEAM_DIR = pathlib.Path(__file__).resolve().parents[4]

SONNET = "claude-sonnet-5-5"
OPUS = "claude-opus-5-5"
CODEX_A = "gpt-1-alpha"
CODEX_B = "gpt-1-beta"
NO_PRICE = "gpt-1-unlisted"

#: Round prices of the tests' own, so every expected cost is a sum done by hand.
PRICING = {
    "providers": {
        "claude": {
            "models": {
                SONNET: {
                    "input_per_1m": 1.0,
                    "output_per_1m": 2.0,
                    "cache_read_per_1m": 0.5,
                    "cache_creation_per_1m": 4.0,
                    "cache_creation_1h_per_1m": 8.0,
                }
            }
        },
        "codex": {
            "models": {
                CODEX_A: {"input_per_1m": 2.0, "output_per_1m": 10.0, "cache_read_per_1m": 0.5},
                CODEX_B: {"input_per_1m": 4.0, "output_per_1m": 20.0, "cache_read_per_1m": 1.0},
            }
        },
    }
}


def codex_call(input_tokens: int, output_tokens: int, cached: int = 0) -> dict:
    """The usage record of one captured Codex call: counts alone, its input including the cached part."""
    return {
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "cache_read_input_tokens": cached,
        "cache_creation_input_tokens": 0,
    }


def merge(tokens_json: pathlib.Path, usage: dict, **call) -> dict:
    """Merge one call into *tokens_json* and return the file, parsed. *call* overrides the defaults."""
    values = {
        "model": SONNET,
        "provider": "claude",
        "agent": "coder",
        "elapsed_seconds": 30,
        "rc_version": "v1.2.3",
        "pricing": PRICING,
        "warn": lambda line: None,
        **call,
    }
    write_tokens_record(usage, tokens_json, **values)
    return json.loads(tokens_json.read_text(encoding="utf-8"))


@pytest.fixture
def tokens_json(tmp_path: pathlib.Path) -> pathlib.Path:
    """The path of a task's tokens.json, not written yet."""
    path = tmp_path / "artifacts" / "tokens.json"
    path.parent.mkdir()
    return path


# --- every call of a task is summed into its one file ---


@pytest.mark.rule("TOK-01")
def test_two_calls_with_a_cost_sum_into_one_file(tokens_json: pathlib.Path):
    merge(tokens_json, per_model_call(SONNET, 0.25, 10, 20, 3, 400), elapsed_seconds=30)
    record = merge(tokens_json, per_model_call(SONNET, 0.5, 1, 2, 4, 100), elapsed_seconds=12)
    assert (record["invocations"], record["elapsed_seconds"], record["total_cost_usd"]) == (2, 42, 0.75)
    assert record["model_usage"] == {
        SONNET: {
            "input_tokens": 11,
            "output_tokens": 22,
            "cache_creation_input_tokens": 7,
            "cache_read_input_tokens": 500,
            "cost_usd": 0.75,
        }
    }


@pytest.mark.rule("TOK-01")
def test_two_calls_without_a_cost_sum_into_one_file(tokens_json: pathlib.Path):
    merge(tokens_json, codex_call(1000, 200, 50), model=CODEX_A, provider="codex")
    record = merge(tokens_json, codex_call(300, 40, 5), model=CODEX_A, provider="codex")
    assert (record["invocations"], record["elapsed_seconds"], record["model"]) == (2, 60, CODEX_A)
    counts = [record[key] for key in ("input_tokens", "output_tokens", "cache_read_input_tokens")]
    assert counts == [1300, 240, 55]


@pytest.mark.rule("TOK-01")
@pytest.mark.parametrize("codex_first", [False, True], ids=["claude-then-codex", "codex-then-claude"])
def test_calls_on_two_providers_both_stay_in_the_totals(tokens_json: pathlib.Path, codex_first: bool):
    calls = [
        (per_model_call(SONNET, 0.25, 10, 20, 3, 400), {}),
        (codex_call(1_000_000, 100_000, 400_000), {"model": CODEX_A, "provider": "codex"}),
    ]
    for usage, call in reversed(calls) if codex_first else calls:
        record = merge(tokens_json, usage, **call)
    assert record["invocations"] == 2
    assert record["model_usage"][SONNET]["cost_usd"] == 0.25
    assert record["model_usage"][SONNET]["cache_read_input_tokens"] == 400
    # 600,000 uncached at 2.0, 400,000 cached at 0.5 and 100,000 output at 10.0 per million.
    assert record["model_usage"][CODEX_A]["cost_usd"] == pytest.approx(2.4)
    assert record["model_usage"][CODEX_A]["output_tokens"] == 100_000
    assert record["total_cost_usd"] == pytest.approx(2.65)


# --- the model and the RC a file names ---


@pytest.mark.rule("TOK-02")
def test_a_task_that_ran_on_two_codex_models_is_priced_per_model(tokens_json: pathlib.Path):
    merge(tokens_json, codex_call(1_000_000, 100_000, 400_000), model=CODEX_A, provider="codex")
    record = merge(tokens_json, codex_call(500_000, 50_000), model=CODEX_B, provider="codex")
    costs = {model: entry["cost_usd"] for model, entry in record["model_usage"].items()}
    assert costs == {CODEX_A: pytest.approx(2.4), CODEX_B: pytest.approx(3.0)}
    assert record["total_cost_usd"] == pytest.approx(5.4)


@pytest.mark.rule("TOK-02")
@pytest.mark.parametrize("order", [(CODEX_A, NO_PRICE), (NO_PRICE, CODEX_A)], ids=["priced-first", "unpriced-first"])
def test_a_model_with_no_price_is_marked_beside_a_priced_one(tokens_json: pathlib.Path, order: tuple[str, str]):
    for model in order:
        record = merge(tokens_json, codex_call(1_000_000, 0), model=model, provider="codex")
    # A later call on the same model keeps the mark.
    record = merge(tokens_json, codex_call(1_000_000, 0), model=NO_PRICE, provider="codex")
    usage = record["model_usage"]
    assert (usage[NO_PRICE]["unpriced"], usage[NO_PRICE]["cost_usd"]) == (True, 0.0)
    assert usage[NO_PRICE]["input_tokens"] == 2_000_000
    assert "unpriced" not in usage[CODEX_A]
    assert record["total_cost_usd"] == pytest.approx(2.0)


@pytest.mark.rule("TOK-02")
def test_the_file_names_the_rc_the_task_belongs_to(tokens_json: pathlib.Path):
    no_rc = merge(tokens_json, per_model_call(SONNET), rc_version="none")
    assert no_rc.get("rc_version", "none") == "none"
    assert merge(tokens_json, per_model_call(SONNET), rc_version="v1.2.3")["rc_version"] == "v1.2.3"
    # A call made while no RC is in scope does not take the task's RC away.
    assert merge(tokens_json, per_model_call(SONNET), rc_version="none")["rc_version"] == "v1.2.3"


# --- no cost is lost ---


@pytest.mark.rule("TOK-03")
def test_a_failed_parse_between_two_calls_loses_neither(tokens_json: pathlib.Path):
    first = merge(tokens_json, per_model_call(SONNET, 0.25, 10, 20, 3, 400))
    failed = merge(tokens_json, {"captured": False, "reason": "no JSON"}, exit_code=1)
    assert (failed["captured"], failed["reason"]) == (False, "no JSON")
    assert (failed["total_cost_usd"], failed["model_usage"]) == (0.25, first["model_usage"])
    last = merge(tokens_json, per_model_call(SONNET, 0.5, 1, 2, 4, 100))
    assert not {"captured", "reason"} & set(last)
    assert (last["invocations"], len(last["dispatches"]), last["total_cost_usd"]) == (3, 3, 0.75)
    assert last["model_usage"][SONNET]["output_tokens"] == 22


@pytest.mark.rule("TOK-03")
def test_a_call_whose_usage_could_not_be_read_at_all_keeps_the_earlier_cost(tokens_json: pathlib.Path):
    first = merge(tokens_json, per_model_call(SONNET, 0.25, 10, 20, 3, 400))
    record = merge(tokens_json, load_usage_record("no usage in this text"))
    assert (record["invocations"], record["total_cost_usd"]) == (2, 0.25)
    assert record["model_usage"] == first["model_usage"]


@pytest.mark.rule("TOK-03")
def test_a_failed_call_keeps_the_counts_of_a_file_with_no_cost(tokens_json: pathlib.Path):
    merge(tokens_json, codex_call(1000, 200, 50), model=CODEX_A, provider="codex")
    record = merge(tokens_json, FAILED_CALL, model=CODEX_B, provider="codex", exit_code=137, killed=True)
    assert (record["model"], record["input_tokens"], record["output_tokens"]) == (CODEX_A, 1000, 200)
    assert record["invocations"] == 2


@pytest.mark.rule("TOK-03")
@pytest.mark.parametrize(
    ("last_line", "cost", "cost_source"),
    [
        pytest.param([cost_state_line(3.5)], 3.5, "session-record", id="cli-total"),
        # 1,000,000 input at 1.0 and 1,000,000 five-minute cache writes at 4.0 per million.
        pytest.param([], 5.0, "estimated", id="priced"),
    ],
)
def test_a_killed_call_is_recovered_from_its_session_record(
    tmp_path: pathlib.Path, tokens_json: pathlib.Path, last_line: list, cost: float, cost_source: str
):
    records = write_session(
        tmp_path / "cli",
        "session-2",
        [assistant_line("w1", model=SONNET, input=1_000_000, write_5m=1_000_000), *last_line],
    )
    merge(tokens_json, per_model_call(SONNET, 0.25, 10, 20, 3, 400), session_id="session-1", exit_code=0)
    record = merge(
        tokens_json,
        FAILED_CALL,
        session_id="session-2",
        exit_code=137,
        killed=True,
        session_usage=session_usage("session-2", "coder", records, PRICING),
    )
    assert record["total_cost_usd"] == pytest.approx(0.25 + cost)
    assert record["model_usage"][SONNET]["input_tokens"] == 1_000_010
    assert record["model_usage"][SONNET]["cache_creation_input_tokens"] == 1_000_003
    assert record["captured"] is False
    assert record["reason"].endswith("; usage recovered from the session record")
    entry = record["dispatches"][1]
    assert (entry["killed"], entry["exit_code"], entry["cost_source"]) == (True, 137, cost_source)


@pytest.mark.rule("TOK-03")
def test_the_calls_a_kill_left_out_of_the_file_are_listed(
    tmp_path: pathlib.Path, tokens_json: pathlib.Path, fixed_clock
):
    merge(tokens_json, per_model_call(SONNET), session_id="merged")
    started = (fixed_clock.now - datetime.timedelta(seconds=90)).isoformat()
    sessions = tmp_path / "sessions"
    sessions.write_text("".join(f"{call}\t{started}\n" for call in ("merged", "killed", "")), encoding="utf-8")
    assert unmerged_session_ids(sessions, tokens_json, now=fixed_clock.now) == [("killed", 90)]
    # A call whose provider never named its session is found by counting the captures that ran.
    listed = unmerged_session_ids(sessions, tokens_json, now=fixed_clock.now, call_ids=["merged"])
    assert listed == [("killed", 90), ("", 90)]


@pytest.mark.rule("TOK-03")
def test_a_kill_between_write_and_rename_leaves_the_earlier_file_whole(
    tmp_path: pathlib.Path, tokens_json: pathlib.Path
):
    merge(tokens_json, per_model_call(SONNET, 0.25))
    before = tokens_json.read_bytes()
    killed_at_rename = (
        "import os, signal, sys\n"
        "from pgai_agent_kanban.lib import token_capture\n"
        "os.replace = os.rename = lambda *names, **options: os.kill(os.getpid(), signal.SIGKILL)\n"
        "token_capture.main(sys.argv[1:])\n"
    )
    arguments = [json.dumps(per_model_call(SONNET, 0.5)), str(tokens_json), SONNET, "claude", "coder", "30"]
    result = subprocess.run(
        [sys.executable, "-c", killed_at_rename, "write-tokens", "--", *arguments],
        cwd=TEAM_DIR,
        env=build_scrubbed_env(home_dir=tmp_path, extra_env={"PGAI_AGENT_KANBAN_ROOT_PATH": str(tmp_path)}),
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == -9, result.stderr
    assert tokens_json.read_bytes() == before
    assert merge(tokens_json, per_model_call(SONNET, 0.5))["total_cost_usd"] == 0.75


@pytest.mark.rule("TOK-03")
@pytest.mark.parametrize(
    "content",
    [b'{"total_cost_usd": 0.25, "model_us', b'[{"total_cost_usd": 0.25}]', b'{"agent": "\xff"}'],
    ids=["cut-short", "not-an-object", "not-utf-8"],
)
def test_an_unreadable_file_is_kept_under_a_new_name(tokens_json: pathlib.Path, content: bytes):
    earlier = tokens_json.with_name("tokens.json.unreadable-1")
    earlier.write_text("kept before", encoding="utf-8")
    tokens_json.write_bytes(content)
    warnings: list[str] = []
    record = merge(tokens_json, per_model_call(SONNET, 0.5), warn=warnings.append)
    kept = tokens_json.with_name("tokens.json.unreadable-2")
    assert kept.read_bytes() == content
    assert earlier.read_text(encoding="utf-8") == "kept before"
    assert (record["invocations"], record["total_cost_usd"]) == (1, 0.5)
    assert len(warnings) == 1 and str(kept) in warnings[0]


@pytest.mark.rule("TOK-03")
def test_a_response_with_a_split_but_no_total_cost_keeps_the_earlier_cost(tokens_json: pathlib.Path):
    first = merge(tokens_json, per_model_call(SONNET, 0.25))
    no_total = {**per_model_call(OPUS, 0.5), **codex_call(0, 0), "total_cost_usd": None}
    record = merge(tokens_json, no_total, model=OPUS)
    assert record.get("total_cost_usd", 0) >= 0.25
    assert record["model_usage"][SONNET] == first["model_usage"][SONNET]
    assert (record["invocations"], record["total_cost_usd"]) == (2, 0.75)
    assert record["model_usage"][OPUS]["cost_usd"] == 0.5


# --- one dispatches entry per call ---


@pytest.mark.rule("TOK-04")
def test_an_entry_splits_a_restarted_wrapper_the_role_agent_and_a_nested_helper(
    tmp_path: pathlib.Path, tokens_json: pathlib.Path
):
    million = 1_000_000
    role_turn = assistant_line("r1", model=SONNET, input=million, write_1h=million)
    records = write_session(
        tmp_path / "cli",
        "session-1",
        [assistant_line("w1", model=SONNET, output=million, write_5m=million)],
        [
            # The two lines of one turn count once; the restarted wrapper started a second role agent.
            Subagent("first", "coder", [role_turn, role_turn]),
            Subagent("again", "Coder", [assistant_line("r2", model=SONNET, input=million, write_5m=million)]),
            Subagent("helper", "Explore", [assistant_line("h1", model=SONNET, cache_read=million)]),
        ],
    )
    record = merge(
        tokens_json,
        per_model_call(SONNET, 23.5),
        session_id="session-1",
        exit_code=0,
        elapsed_seconds=77,
        session_usage=session_usage("session-1", "coder", records, PRICING),
    )
    none = {"input": 0, "output": 0, "cache_read": 0, "cache_write_5m": 0, "cache_write_1h": 0}
    assert record["dispatches"] == [
        {
            "session_id": "session-1",
            "provider": "claude",
            "exit_code": 0,
            "killed": False,
            "elapsed_seconds": 77,
            "cost_source": "cli",
            "wrapper": {**none, "turns": 1, "output": million, "cache_write_5m": million, "cost_usd": 6.0},
            "role_agent": {
                **none,
                "turns": 2,
                "input": 2 * million,
                "cache_write_5m": million,
                "cache_write_1h": million,
                "cost_usd": 14.0,
            },
            "other_agents": {**none, "turns": 1, "cache_read": million, "cost_usd": 0.5},
        }
    ]
    assert record["total_cost_usd"] == 23.5


@pytest.mark.rule("TOK-04")
def test_a_codex_entry_carries_its_thread_id_and_null_turns(tokens_json: pathlib.Path):
    usage = codex_call(1_000_000, 100_000, 400_000)
    record = merge(tokens_json, usage, model=CODEX_A, provider="codex", session_id="thread-1", exit_code=0)
    (entry,) = record["dispatches"]
    assert (entry["session_id"], entry["provider"], entry["cost_source"]) == ("thread-1", "codex", "estimated")
    not_known = {"turns": None, "cache_write_5m": None, "cache_write_1h": None}
    zeros = {**not_known, "input": 0, "output": 0, "cache_read": 0, "cost_usd": 0}
    assert entry["wrapper"] == entry["other_agents"] == zeros
    assert entry["role_agent"] == {
        **not_known,
        "input": 1_000_000,
        "output": 100_000,
        "cache_read": 400_000,
        "cost_usd": pytest.approx(2.4),
    }


@pytest.mark.rule("TOK-04")
def test_an_entry_of_a_call_that_left_nothing_has_no_cost_source_and_null_figures(tokens_json: pathlib.Path):
    record = merge(tokens_json, FAILED_CALL, exit_code=137, killed=True)
    (entry,) = record["dispatches"]
    assert (entry["session_id"], entry["cost_source"], entry["killed"]) == (None, "none", True)
    figures = [value for part in ("wrapper", "role_agent", "other_agents") for value in entry[part].values()]
    assert figures == [None] * 21


@pytest.mark.rule("TOK-04")
def test_entries_are_appended_and_a_file_older_than_the_list_keeps_its_totals(
    tmp_path: pathlib.Path, tokens_json: pathlib.Path
):
    first = merge(tokens_json, per_model_call(SONNET, 0.25), session_id="session-1", exit_code=0)
    second = merge(tokens_json, per_model_call(SONNET, 0.5), session_id="session-2", exit_code=1)
    assert second["dispatches"][:1] == first["dispatches"]
    assert [entry["session_id"] for entry in second["dispatches"]] == ["session-1", "session-2"]

    before_the_list = write_record(tmp_path / "old" / "tokens.json", old_shape(first))
    continued = merge(before_the_list, per_model_call(SONNET, 0.5), session_id="session-2", exit_code=1)
    assert [entry["session_id"] for entry in continued["dispatches"]] == ["session-2"]
    volatile = {"dispatches": None, "timestamp": None}
    assert {**continued, **volatile} == {**second, **volatile}
    assert set(old_shape(continued)) == set(old_shape(first))
