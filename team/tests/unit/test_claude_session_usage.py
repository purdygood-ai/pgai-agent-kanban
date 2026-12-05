"""
test_claude_session_usage.py
============================
``pgai_agent_kanban.lib.claude_session_usage`` reads one Claude CLI session's
own records and reports turns, tokens, the five-minute/one-hour cache-write
split and cost for the wrapper, the role agent and other subagents, plus a
session total.

Every case writes fake records (``tests.fixtures.claude_session_records``)
under ``tmp_path`` and points ``CLAUDE_CONFIG_DIR`` there, so the operator's
own session records are never read. Expected figures are hand counts of the
fixture written out below, not values computed by the module.
"""

from __future__ import annotations

import json
import pathlib
import subprocess
import sys

import pytest

from pgai_agent_kanban.lib import claude_session_usage as csu
from tests.fixtures.claude_session_records import (
    Subagent,
    assistant_line,
    cost_state_line,
    write_session,
)
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env

_TEAM_DIR = pathlib.Path(__file__).resolve().parents[2]
_MODULE_PATH = _TEAM_DIR / "pgai_agent_kanban" / "lib" / "claude_session_usage.py"
_PRICING_TABLE = _TEAM_DIR / "scripts" / "lib" / "token_pricing.json"

_SESSION = "11111111-2222-4333-8444-555555555555"

# Sonnet carries its own one-hour price; haiku has none, so its one-hour
# writes are priced at 1.6 x 1.25 = 2.00 per 1M.
_PRICING = {
    "providers": {
        "claude": {
            "models": {
                "claude-sonnet-4-6": {
                    "input_per_1m": 3.00,
                    "output_per_1m": 15.00,
                    "cache_creation_per_1m": 3.75,
                    "cache_creation_1h_per_1m": 6.00,
                    "cache_read_per_1m": 0.30,
                },
                "claude-haiku-4-5": {
                    "input_per_1m": 1.00,
                    "output_per_1m": 5.00,
                    "cache_creation_per_1m": 1.25,
                    "cache_read_per_1m": 0.10,
                },
            }
        }
    }
}

_SONNET = "claude-sonnet-4-6"
_HAIKU = "claude-haiku-4-5"


def _r1(output: int) -> dict:
    return assistant_line("msg_r1", input=3, output=output, cache_read=400, write_5m=100)


def _r2() -> dict:
    return assistant_line("msg_r2", input=2, output=20, cache_read=800, write_1h=300)


def _write_dispatch(config_dir: pathlib.Path, *, with_cost_state: bool) -> pathlib.Path:
    """A wrapper, a role agent restarted once (two coder records) and one Explore helper.

    Hand counts per part:
      wrapper       msg_w1 (3 lines, output 5 -> 50 -> 120) and msg_w2; the
                    copy of msg_r2 in the wrapper stays with the role agent.
                    turns 2, input 14, output 150, cache_read 3000, 5m 200, 1h 500.
      role_agent    msg_r1 (2 lines in the first record, replayed in the
                    second), msg_r2, msg_r3 (2 identical lines).
                    turns 3, input 10, output 130, cache_read 1800, 5m 150, 1h 300.
      other_agents  msg_o1 (2 lines, output 9 -> 90), haiku.
                    turns 1, input 1, output 90, cache_read 100, 5m 10, 1h 20.
    """
    w1 = {"input": 10, "cache_read": 1000, "write_5m": 200}
    wrapper = [
        {"type": "user", "message": {"role": "user", "content": "hand-over"}},
        assistant_line("msg_w1", output=5, **w1),
        assistant_line("msg_w1", output=50, **w1),
        assistant_line("msg_w1", output=120, **w1),
        "this line is not JSON",
        _r2(),
        assistant_line("msg_w2", input=4, output=30, cache_read=2000, write_1h=500),
    ]
    if with_cost_state:
        wrapper[4:4] = [cost_state_line(0.5)]
        wrapper.append(cost_state_line(2.0))
    first_run = [_r1(7), _r1(70), _r2()]
    r3 = assistant_line("msg_r3", input=5, output=40, cache_read=600, write_5m=50)
    restart = [_r1(70), r3, r3]
    o1 = {"model": _HAIKU, "input": 1, "cache_read": 100, "write_5m": 10, "write_1h": 20}
    helper = [assistant_line("msg_o1", output=9, **o1), assistant_line("msg_o1", output=90, **o1)]
    return write_session(
        config_dir,
        _SESSION,
        wrapper,
        [Subagent("a01", "coder", first_run), Subagent("a02", "coder", restart), Subagent("a03", "Explore", helper)],
    )


# Hand-priced costs (tokens x per-1M rate / 1M):
# Each part is reported rounded to 6 places, so costs compare at 1e-6.
#   wrapper  14*3 + 150*15 + 3000*0.30 + 200*3.75 + 500*6.00 = 6942.0   -> 0.006942
#   role     10*3 + 130*15 + 1800*0.30 + 150*3.75 + 300*6.00 = 4882.5   -> 0.0048825
#   other     1*1 +  90*5  +  100*0.10 +  10*1.25 +  20*2.00 =  513.5   -> 0.0005135
_EXPECTED_PARTS = {
    "wrapper": {
        "turns": 2,
        "input": 14,
        "output": 150,
        "cache_read": 3000,
        "cache_write_5m": 200,
        "cache_write_1h": 500,
        "cost_usd": 0.006942,
    },
    "role_agent": {
        "turns": 3,
        "input": 10,
        "output": 130,
        "cache_read": 1800,
        "cache_write_5m": 150,
        "cache_write_1h": 300,
        "cost_usd": 0.0048825,
    },
    "other_agents": {
        "turns": 1,
        "input": 1,
        "output": 90,
        "cache_read": 100,
        "cache_write_5m": 10,
        "cache_write_1h": 20,
        "cost_usd": 0.0005135,
    },
}
_EXPECTED_TOKENS_TOTAL = {
    "turns": 6,
    "input": 25,
    "output": 370,
    "cache_read": 4900,
    "cache_write_5m": 360,
    "cache_write_1h": 820,
}


def _parts_cost(report: dict) -> float:
    return sum(report[part]["cost_usd"] for part in csu.PARTS)


def _diagnostic(result: subprocess.CompletedProcess) -> str:
    return f"--- stdout ---\n{result.stdout}\n--- stderr ---\n{result.stderr}"


def _run_cli(
    tmp_path: pathlib.Path, config_dir: pathlib.Path, *args: str, root_set: bool = True
) -> subprocess.CompletedProcess:
    """Run the module by file path from a directory outside the tree, under a rebuilt environment.

    *root_set* False leaves PGAI_AGENT_KANBAN_ROOT_PATH out of that environment."""
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    sandbox = tmp_path / "kanban-root"
    sandbox.mkdir(exist_ok=True)
    extra_env = {"CLAUDE_CONFIG_DIR": str(config_dir)}
    if root_set:
        extra_env["PGAI_AGENT_KANBAN_ROOT_PATH"] = str(sandbox)
    env = build_scrubbed_env(home_dir=home, extra_env=extra_env)
    return subprocess.run(
        [sys.executable, str(_MODULE_PATH), *args],
        capture_output=True,
        text=True,
        timeout=60,
        cwd=str(tmp_path),
        env=env,
    )


# ---------------------------------------------------------------------------
# Per-part counts and costs
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("with_cost_state", [True, False], ids=["cost-state", "no-cost-state"])
def test_each_part_matches_the_hand_counts(tmp_path, with_cost_state):
    records = _write_dispatch(tmp_path / "config", with_cost_state=with_cost_state)

    report = csu.session_usage(_SESSION, "coder", records, _PRICING)

    assert report is not None
    for part, expected in _EXPECTED_PARTS.items():
        assert report[part] == pytest.approx(expected, abs=1e-6), part
    assert report["record_files"] == {"wrapper": 1, "role_agent": 2, "other_agents": 1}


def test_with_a_cost_state_line_the_total_is_the_last_cost_state_and_the_source_is_cli(tmp_path):
    records = _write_dispatch(tmp_path / "config", with_cost_state=True)

    report = csu.session_usage(_SESSION, "coder", records, _PRICING)

    assert report["cost_source"] == "cli"
    assert report["total"]["cost_usd"] == 2.0
    assert {k: v for k, v in report["total"].items() if k != "cost_usd"} == _EXPECTED_TOKENS_TOTAL
    assert report["priced_cost_usd"] == pytest.approx(0.012338, abs=2e-6)
    assert _parts_cost(report) <= report["total"]["cost_usd"]


def test_without_a_cost_state_line_the_total_is_priced_and_the_source_is_estimated(tmp_path):
    records = _write_dispatch(tmp_path / "config", with_cost_state=False)

    report = csu.session_usage(_SESSION, "coder", records, _PRICING)

    assert report["cost_source"] == "estimated"
    assert report["total"]["cost_usd"] == pytest.approx(0.012338, abs=2e-6)
    assert report["total"]["cost_usd"] == report["priced_cost_usd"]
    assert {k: v for k, v in report["total"].items() if k != "cost_usd"} == _EXPECTED_TOKENS_TOTAL
    assert _parts_cost(report) <= report["total"]["cost_usd"] + 1e-9


def test_the_role_is_matched_to_agent_type_in_any_case(tmp_path):
    records = _write_dispatch(tmp_path / "config", with_cost_state=False)

    report = csu.session_usage(_SESSION, "CODER", records, _PRICING)

    assert report["role_agent"]["turns"] == 3
    assert report["other_agents"]["turns"] == 1


def test_with_another_role_every_subagent_is_in_other_agents(tmp_path):
    records = _write_dispatch(tmp_path / "config", with_cost_state=False)

    report = csu.session_usage(_SESSION, "tester", records, _PRICING)

    assert report["role_agent"]["turns"] == 0
    assert report["other_agents"]["turns"] == 4
    assert report["record_files"] == {"wrapper": 1, "role_agent": 0, "other_agents": 3}


def test_a_subagent_without_meta_json_is_in_other_agents(tmp_path):
    records = write_session(
        tmp_path / "config",
        _SESSION,
        None,
        [Subagent("a01", None, [assistant_line("msg_x", input=1, output=2)])],
    )

    report = csu.session_usage(_SESSION, "coder", records, _PRICING)

    assert report["other_agents"]["turns"] == 1
    assert report["role_agent"]["turns"] == 0
    assert report["cost_source"] == "estimated"


# ---------------------------------------------------------------------------
# Pricing
# ---------------------------------------------------------------------------


def test_a_model_without_a_one_hour_price_is_priced_at_1_6_times_its_five_minute_price(tmp_path):
    records = write_session(
        tmp_path / "config", _SESSION, [assistant_line("msg_h", model=_HAIKU, write_1h=1_000_000)]
    )

    report = csu.session_usage(_SESSION, "coder", records, _PRICING)

    assert report["wrapper"]["cost_usd"] == pytest.approx(1.6 * 1.25)


def test_a_model_with_a_one_hour_price_is_priced_at_it(tmp_path):
    records = write_session(
        tmp_path / "config", _SESSION, [assistant_line("msg_s", model=_SONNET, write_1h=1_000_000)]
    )

    report = csu.session_usage(_SESSION, "coder", records, _PRICING)

    assert report["wrapper"]["cost_usd"] == pytest.approx(6.00)


def test_a_line_without_the_cache_creation_split_counts_its_writes_as_five_minute(tmp_path):
    line = assistant_line("msg_s", write_5m=700, write_1h=300, split=False)
    records = write_session(tmp_path / "config", _SESSION, [line])

    report = csu.session_usage(_SESSION, "coder", records, _PRICING)

    assert report["wrapper"]["cache_write_5m"] == 1000
    assert report["wrapper"]["cache_write_1h"] == 0


def test_an_unknown_model_is_priced_at_zero_and_named(tmp_path):
    records = write_session(
        tmp_path / "config", _SESSION, [assistant_line("msg_u", model="claude-unlisted-9", input=1000, output=1000)]
    )

    report = csu.session_usage(_SESSION, "coder", records, _PRICING)

    assert report["wrapper"]["cost_usd"] == 0.0
    assert report["wrapper"]["turns"] == 1
    assert report["unpriced_models"] == ["claude-unlisted-9"]


def test_every_model_in_the_pricing_table_carries_a_one_hour_write_price():
    table = json.loads(_PRICING_TABLE.read_text(encoding="utf-8"))

    missing = [
        f"{provider}/{model}"
        for provider, block in table["providers"].items()
        for model, rates in block["models"].items()
        if not isinstance(rates.get("cache_creation_1h_per_1m"), (int, float))
    ]

    assert missing == []


# ---------------------------------------------------------------------------
# Record location
# ---------------------------------------------------------------------------


def test_the_records_dir_follows_claude_config_dir(tmp_path):
    env = {"HOME": str(tmp_path / "home"), "CLAUDE_CONFIG_DIR": str(tmp_path / "config")}

    assert csu.session_records_dir(env) == tmp_path / "config" / "projects"


def test_the_records_dir_falls_back_to_home_dot_claude(tmp_path):
    assert csu.session_records_dir({"HOME": str(tmp_path)}) == tmp_path / ".claude" / "projects"


def test_a_session_with_no_records_reports_none(tmp_path):
    records = _write_dispatch(tmp_path / "config", with_cost_state=True)

    assert csu.session_usage("99999999-0000-4000-8000-000000000000", "coder", records, _PRICING) is None


# ---------------------------------------------------------------------------
# Command line
# ---------------------------------------------------------------------------


def test_cli_prints_one_json_object_priced_from_the_named_table(tmp_path):
    config = tmp_path / "config"
    _write_dispatch(config, with_cost_state=True)
    table = tmp_path / "pricing.json"
    table.write_text(json.dumps(_PRICING), encoding="utf-8")

    result = _run_cli(tmp_path, config, _SESSION, "--role", "coder", "--pricing-table", str(table))

    assert result.returncode == 0, _diagnostic(result)
    assert len(result.stdout.splitlines()) == 1, _diagnostic(result)
    report = json.loads(result.stdout)
    assert report["role_agent"] == pytest.approx(_EXPECTED_PARTS["role_agent"], abs=1e-6), _diagnostic(result)
    assert report["cost_source"] == "cli"
    assert report["pricing_table"] == str(table)
    assert report["records_dir"] == str(config / "projects")


def test_cli_with_no_records_prints_exactly_one_line_and_exits_1(tmp_path):
    config = tmp_path / "config"
    _write_dispatch(config, with_cost_state=True)

    result = _run_cli(tmp_path, config, "99999999-0000-4000-8000-000000000000", "--role", "coder")

    assert result.returncode == 1, _diagnostic(result)
    assert result.stdout == "", _diagnostic(result)
    assert len(result.stderr.splitlines()) == 1, _diagnostic(result)
    assert "no session records" in result.stderr


def test_cli_with_no_kanban_root_and_no_table_refuses_rather_than_read_home(tmp_path):
    config = tmp_path / "config"
    _write_dispatch(config, with_cost_state=True)
    decoy = tmp_path / "home" / "pgai_agent_kanban" / "scripts" / "lib" / "token_pricing.json"
    decoy.parent.mkdir(parents=True)
    decoy.write_text(json.dumps(_PRICING), encoding="utf-8")

    result = _run_cli(tmp_path, config, _SESSION, "--role", "coder", root_set=False)

    assert result.returncode == 2, _diagnostic(result)
    assert result.stdout == "", _diagnostic(result)
    assert "PGAI_AGENT_KANBAN_ROOT_PATH not set" in result.stderr, _diagnostic(result)

    table = tmp_path / "pricing.json"
    table.write_text(json.dumps(_PRICING), encoding="utf-8")
    named = _run_cli(tmp_path, config, _SESSION, "--role", "coder", "--pricing-table", str(table), root_set=False)
    assert named.returncode == 0, _diagnostic(named)
    assert json.loads(named.stdout)["pricing_table"] == str(table)


def test_cli_refuses_a_session_id_that_is_not_a_plain_name(tmp_path):
    result = _run_cli(tmp_path, tmp_path / "config", "../escape", "--role", "coder")

    assert result.returncode == 2, _diagnostic(result)
    assert result.stdout == "", _diagnostic(result)


@pytest.mark.parametrize("form", ["by-path", "module"])
def test_help_prints_usage_inputs_output_fields_and_exit_codes(tmp_path, form):
    env = build_scrubbed_env(home_dir=tmp_path)
    if form == "by-path":
        argv, cwd = [sys.executable, str(_MODULE_PATH), "--help"], tmp_path
    else:
        argv, cwd = [sys.executable, "-m", "pgai_agent_kanban.lib.claude_session_usage", "--help"], _TEAM_DIR

    result = subprocess.run(argv, capture_output=True, text=True, timeout=60, cwd=str(cwd), env=env)

    assert result.returncode == 0, _diagnostic(result)
    for needle in ("usage:", "Inputs:", "Output:", "cache_write_1h", "cost_source", "Exit codes:"):
        assert needle in result.stdout, _diagnostic(result)
