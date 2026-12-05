"""
test_lib_metrics.py — Unit tests for pgai_agent_kanban.lib.metrics: the one
implementation behind cost-report.sh, metrics-report.sh,
dashboard/show-metrics.sh, dashboard/costs.sh, dashboard/agent-metrics.sh
and GET /metrics, GET /costs and GET /agent-metrics.

Coverage:

  1. Behaviour against the committed golden
     (tests/fixtures/golden/metrics_costs_cli.json, recorded from the scripts
     and routes before the logic moved into the package) on the fixture
     usage tree in tests/fixtures/metrics_cases.py: every CLI case's exit
     code, stdout and stderr and every REST case's status and body are
     unchanged, except the outcomes recorded beside the old ones with their
     reason.
  2. The text routes print what the scripts print: GET /costs' stdout equals
     cost-report.sh's for the same scope, byte for byte, and GET /metrics'
     equals show-metrics.sh's.
  3. Route/CLI parity (tests/fixtures/route_cli_parity.py): GET /metrics,
     GET /costs and GET /agent-metrics call show_metrics, cost_report and
     compute_agent_averages with no subprocess, and show-metrics.sh,
     cost-report.sh, agent-metrics.sh, metrics-report.sh and costs.sh reach
     the package's functions through pp_run_ops.
  4. The pieces: the range scopes against a pinned "today", a --month that
     is not YYYY-MM with a month 01-12 refused as a usage error (exit 1, no
     traceback, cost-report.sh included), the aggregator
     hand-off for a missing roll-up, the colour decision, the costs pane's
     block total and day total, and that no script keeps inline Python.
  5. The pricing table and the aggregator are the kanban's: an
     install-shaped root's scripts/lib/token_pricing.json gives a project
     whose dev tree has none the subscription comparison with no warning and
     no message naming the project's tree; a source checkout finds its own
     team/scripts/lib/ table; with no table the warning names the kanban-side
     path. A report over flat Codex records (no cost of their own) shows
     their table-priced cost under a banner naming the table file, and names
     each model the table has no price for.
  6. The code-graph query count: a scope whose roll-ups carry a
     codegraph_queries block gets one codegraph_queries line in the text
     report (GET /costs printing the same bytes) and the field in its
     ?format=json row; a scope without one is unchanged, and the CSV columns
     are the same either way. cost-report.sh shows the total the aggregator
     rolls up from task folders.
  7. Both tokens.json shapes, on the task boards of
     tests/fixtures/metrics_cases.py (old, dispatch and mixed, one task whose
     latest call failed after costed calls): cost-report.sh's RC and day CSV
     carry the sum of the tasks' top-level totals; its text report, and GET
     /costs printing the same bytes, is one report on every shape; and
     dashboard/costs.sh prints one pane on every shape, its Today block
     showing each model's summed tokens and cost. A flat Codex record's
     cached tokens are counted once: the report's Input (new), the costs
     pane's input line and the metrics pane's token total leave them out,
     each token line's count times its rate is its cost, and a Claude
     record's counts show as recorded.
  8. Stale roll-ups are rebuilt: a cost recorded after an earlier report
     reaches the next --month, --day and range report (the aggregator run
     for real), a range rebuilds a day it had no roll-up for, an --rc
     roll-up older than a task's tokens.json is rebuilt, and a scope whose
     roll-ups are all fresh runs no aggregator. A task dispatched again on a
     later day is counted on that day only, a day left with no task reads
     no data, and a task whose release version changes is counted in one
     RC roll-up. GET /costs, which rebuilds nothing, warns about a stale day
     roll-up in its warnings and a stale RC roll-up in an X-Kanban-Warning
     header, naming the roll-up and the cost-report.sh command that
     rebuilds it, until it is rebuilt; the costs pane reads the UTC day's
     roll-up and prints the same warning.
"""

from __future__ import annotations

import csv
import datetime
import io
import json
import pathlib
import re
import os
import subprocess
import sys
import time
import types

import pytest

_TEAM_DIR = pathlib.Path(__file__).resolve().parents[2]
if str(_TEAM_DIR) not in sys.path:
    sys.path.insert(0, str(_TEAM_DIR))

from pgai_agent_kanban.lib import metrics  # noqa: E402
from pgai_agent_kanban.lib import token_pricing  # noqa: E402
from pgai_agent_kanban.lib.metrics import costs as cost_report_module  # noqa: E402
from pgai_agent_kanban.lib.metrics import costs_pane  # noqa: E402
from pgai_agent_kanban.lib.metrics import metrics_pane as metrics_pane_module  # noqa: E402
from pgai_agent_kanban.lib.metrics.common import color_enabled  # noqa: E402
from tests.fixtures import metrics_cases as cases  # noqa: E402
from tests.fixtures.route_cli_parity import (  # noqa: E402
    assert_cli_reaches_function,
    assert_route_cli_parity,
    assert_route_reaches_function,
    build_api_client,
)


def _golden() -> dict:
    return json.loads(cases.GOLDEN_FILE.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def tree(tmp_path_factory) -> tuple[pathlib.Path, pathlib.Path, datetime.date]:
    """(kanban root, work dir, build day) of one fixture usage tree for the module."""
    work = tmp_path_factory.mktemp("metrics-cases")
    today = datetime.datetime.now(datetime.UTC).date()
    return cases.build_usage_tree(work / "kanban", today), work, today


@pytest.fixture(scope="module")
def client(tree):
    return cases.build_client(tree[0])


def _cli_case(label: str) -> tuple:
    return next(c for c in cases.CLI_CASES if c[0] == label)


def _rest_case(label: str) -> tuple:
    return next(c for c in cases.REST_CASES if c[0] == label)


# ---------------------------------------------------------------------------
# 1. Behaviour equals the recorded behaviour
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("label", [c[0] for c in cases.CLI_CASES])
def test_cli_case_matches_the_recorded_outcome(tree, label):
    root, work, today = tree
    golden = _golden()
    expected = golden["deliberate_changes"].get("cli", {}).get(label, {}).get("outcome", golden["cli"][label])
    assert cases.run_cli_case(_cli_case(label), root, work, today) == expected


@pytest.mark.parametrize("label", [c[0] for c in cases.REST_CASES])
def test_rest_case_matches_the_recorded_outcome(tree, client, label):
    root, _work, today = tree
    golden = _golden()
    expected = golden["deliberate_changes"].get("rest", {}).get(label, {}).get("outcome", golden["rest"][label])
    assert cases.run_rest_case(_rest_case(label), client, root, today) == expected


def test_every_case_is_recorded():
    golden = _golden()
    assert set(golden["cli"]) == {c[0] for c in cases.CLI_CASES}
    assert set(golden["rest"]) == {c[0] for c in cases.REST_CASES}


def test_each_deliberate_change_names_its_reason_and_differs_from_the_record():
    golden = _golden()
    assert golden["deliberate_changes"], "the recorded deliberate changes are part of the contract"
    for surface, labels in golden["deliberate_changes"].items():
        for label, change in labels.items():
            assert change["reason"].strip()
            assert change["outcome"] != golden[surface][label]


def test_the_per_agent_query_renders_the_per_agent_view():
    change = _golden()["deliberate_changes"]["rest"]["GET /metrics per agent"]["outcome"]
    assert change["status"] == 200
    assert "per-agent (v1.10.0)" in change["body"]["stdout"]
    assert change["body"]["stdout"] == _golden()["cli"]["show per agent color"]["stdout"]


# ---------------------------------------------------------------------------
# 2. The text routes print what the scripts print
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "cli_label, rest_label",
    [
        ("cost month", "GET /costs month"),
        ("cost day", "GET /costs day"),
        ("cost rc", "GET /costs rc"),
        ("cost month no dev tree", "GET /costs no dev tree"),
        ("show project color", "GET /metrics"),
        ("show all projects color", "GET /metrics all projects"),
    ],
)
def test_text_route_stdout_equals_the_script_stdout(tree, client, cli_label, rest_label):
    root, work, today = tree
    cli = cases.run_cli_case(_cli_case(cli_label), root, work, today)
    rest = cases.run_rest_case(_rest_case(rest_label), client, root, today)
    assert rest["status"] == 200
    assert rest["body"]["stdout"] == cli["stdout"]
    assert rest["body"]["stderr"] == cli["stderr"]
    assert rest["body"]["exit_code"] == cli["exit_code"] == 0


def test_costs_route_reports_a_missing_roll_up_without_aggregating(tree, client):
    root, _work, _today = tree
    with cases.rest_environment(root):
        response = assert_route_reaches_function(client, _costs_row(), params={"project": "demo", "day": "2026-06-30"})
    assert response.json()["stdout"] == "no data for day=2026-06-30\n"
    assert not (root / "projects" / "demo" / "usage" / "daily" / "2026-06-30.json").exists()


# ---------------------------------------------------------------------------
# 3. Route/CLI parity
# ---------------------------------------------------------------------------


def _costs_row():
    """GET /costs and cost-report.sh have no manifest row; this one names their shared function."""
    return types.SimpleNamespace(
        name="cost-report",
        impl="module:pgai_agent_kanban.lib.metrics.cost_report",
        rest_method="GET",
        rest_route="/costs",
        script="scripts/cost-report.sh",
    )


def _cli_only_row(function: str, script: str):
    return types.SimpleNamespace(
        name=pathlib.Path(script).stem,
        impl=f"module:pgai_agent_kanban.lib.metrics.{function}",
        rest_method="GET",
        rest_route="/",
        script=script,
    )


def _parity_env(tree, tmp_path: pathlib.Path, **extra: str) -> dict:
    root, _work, _today = tree
    return cases.cli_env(root, tmp_path / "home", tmp_path / "scratch", extra)


def test_manifest_rows_name_the_package_functions():
    from pgai_agent_kanban.lib import operator_verb_manifest as ovm

    assert ovm.get_verb("rc-metrics").impl == "module:pgai_agent_kanban.lib.metrics.show_metrics"
    assert ovm.get_verb("agent-metrics").impl == "module:pgai_agent_kanban.lib.metrics.compute_agent_averages"


def test_metrics_route_and_show_metrics_reach_show_metrics(tree, tmp_path):
    root, _work, _today = tree
    (tmp_path / "scratch").mkdir()
    with cases.rest_environment(root):
        result = assert_route_cli_parity(
            "rc-metrics",
            build_api_client(root),
            params={"project": "demo"},
            cli_args=["--project", "demo"],
            env=_parity_env(tree, tmp_path, TERM="xterm"),
            scratch_dir=tmp_path / "scratch",
        )
    assert result.cli.completed.returncode == 0
    assert result.response.json()["stdout"] == result.cli.completed.stdout


def test_agent_metrics_route_and_script_reach_compute_agent_averages(tree, tmp_path):
    root, _work, _today = tree
    (tmp_path / "scratch").mkdir()
    with cases.rest_environment(root):
        result = assert_route_cli_parity(
            "agent-metrics",
            build_api_client(root),
            params={"project": "demo"},
            cli_args=["--project", "demo", "--no-color"],
            env=_parity_env(tree, tmp_path),
            scratch_dir=tmp_path / "scratch",
        )
    assert result.response.status_code == 200
    assert "coder" in result.cli.completed.stdout


def test_costs_route_and_cost_report_reach_cost_report(tree, tmp_path):
    root, _work, _today = tree
    (tmp_path / "scratch").mkdir()
    with cases.rest_environment(root):
        result = assert_route_cli_parity(
            _costs_row(),
            build_api_client(root),
            params={"project": "demo", "rc": "v1.2.0"},
            cli_args=["--project", "demo", "--rc", "v1.2.0"],
            env=_parity_env(tree, tmp_path),
            scratch_dir=tmp_path / "scratch",
        )
    assert result.response.json()["stdout"] == result.cli.completed.stdout


@pytest.mark.parametrize(
    "function, script, cli_args, extra",
    [
        ("history_csv", "scripts/metrics-report.sh", ["--csv", "--project", "demo"], {}),
        ("rc_rollups_jsonl", "scripts/metrics-report.sh", ["--format", "jsonl", "--project", "demo"], {}),
        ("cost_block", "scripts/dashboard/costs.sh", ["--no-color"], {"TERM": "xterm"}),
        ("rc_label", "scripts/dashboard/costs.sh", ["--no-color"], {"TERM": "xterm"}),
        ("sum_amounts", "scripts/dashboard/costs.sh", ["--no-color"], {"TERM": "xterm"}),
    ],
)
def test_scripts_without_a_route_reach_the_package(tree, tmp_path, function, script, cli_args, extra):
    (tmp_path / "scratch").mkdir()
    run = assert_cli_reaches_function(
        _cli_only_row(function, script),
        cli_args=cli_args,
        env=_parity_env(tree, tmp_path, **extra),
        scratch_dir=tmp_path / "scratch",
    )
    assert run.completed.returncode == 0, run.completed.stderr


def test_no_listed_script_keeps_inline_python():
    heredoc = re.compile(r"python3?\b[^#]*<<")
    for rel in ("cost-report.sh", "metrics-report.sh", "dashboard/show-metrics.sh", "dashboard/costs.sh"):
        text = (_TEAM_DIR / "scripts" / rel).read_text(encoding="utf-8")
        assert not heredoc.search(text), rel
        assert "python3 -c" not in text, rel


# ---------------------------------------------------------------------------
# 4. The pieces
# ---------------------------------------------------------------------------

_PINNED_TODAY = datetime.date(2026, 5, 14)  # a Thursday


@pytest.mark.parametrize(
    "argv, value",
    [
        (["--week"], "2026-05-11|2026-05-14|Week 2026-W20 (2026-05-11 through 2026-05-14)"),
        (["--week", "current"], "2026-05-11|2026-05-14|Week 2026-W20 (2026-05-11 through 2026-05-14)"),
        (["--week", "2026-W09"], "2026-02-23|2026-03-01|Week 2026-W09 (2026-02-23 through 2026-03-01)"),
        (["--week", "2026-W20"], "2026-05-11|2026-05-14|Week 2026-W20 (2026-05-11 through 2026-05-14)"),
        (["--year"], "2026-01-01|2026-05-14|Year 2026 YTD (2026-01-01 through 2026-05-14)"),
        (["--year", "2026"], "2026-01-01|2026-05-14|Year 2026 (2026-01-01 through 2026-05-14)"),
        (["--last", "1"], "2026-05-14|2026-05-14|Last 1 days (2026-05-14 through 2026-05-14)"),
        (["--last-N-days", "7"], "2026-05-08|2026-05-14|Last 7 days (2026-05-08 through 2026-05-14)"),
        (["--since", "2026-05-01"], "2026-05-01|2026-05-14|Since 2026-05-01 through 2026-05-14"),
        (["--until", "2026-05-03"], "earliest|2026-05-03|Through 2026-05-03"),
    ],
)
def test_range_scopes_resolve_against_today(argv, value):
    run = cost_report_module._Run()
    args = cost_report_module.parse_cost_report_args(argv, run)
    assert cost_report_module.resolve_range(args, _PINNED_TODAY, run) == value


def test_csv_rows_carry_the_resolved_range_value(tree):
    root, _work, _today = tree
    result = metrics.cost_report(
        ["--project", "demo", "--last", "3", "--csv"],
        default_kanban_root=str(root),
        today=datetime.date(2026, 5, 3),
    )
    assert result.exit_code == 0
    rows = result.stdout.splitlines()[1:]
    assert rows and all(
        r.startswith("range,2026-05-01|2026-05-03|Last 3 days (2026-05-01 through 2026-05-03),demo,") for r in rows
    )


def test_default_scope_is_the_current_month(tree):
    root, _work, _today = tree
    result = metrics.cost_report(["--project", "demo"], default_kanban_root=str(root), today=datetime.date(2026, 5, 14))
    assert result.stdout.startswith("=== Token Usage: May 2026 — demo ===\nDays with activity: 3 / 14\n")


@pytest.mark.parametrize("month", ["2026-13", "2026-00", "2026-5", "May-2026", "2026-05-01"])
def test_a_month_that_is_not_yyyy_mm_is_a_usage_error(tree, month):
    root, _work, _today = tree
    result = metrics.cost_report(["--project", "demo", "--month", month], default_kanban_root=str(root))
    assert result.exit_code == 1
    assert result.stdout == ""
    assert result.stderr == (
        f"ERROR: --month requires YYYY-MM with a month 01-12 (got '{month}')\nRun with --help for usage.\n"
    )


def test_cost_report_script_refuses_month_13_with_the_usage_error_and_no_traceback(tmp_path):
    from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env

    root = tmp_path / "kanban"
    (root / "projects" / "demo").mkdir(parents=True)
    env = build_scrubbed_env(
        home_dir=tmp_path / "home",
        extra_env={
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(root),
            "KANBAN_ROOT": str(root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp"),
        },
    )
    result = subprocess.run(
        ["bash", str(_TEAM_DIR / "scripts" / "cost-report.sh"), "--project", "demo", "--month", "2026-13"],
        capture_output=True,
        text=True,
        env=env,
        timeout=60,
        check=False,
    )
    assert result.returncode == 1, result.stderr
    assert result.stderr.splitlines() == [
        "ERROR: --month requires YYYY-MM with a month 01-12 (got '2026-13')",
        "Run with --help for usage.",
    ]
    assert "Traceback" not in result.stderr


def test_a_missing_roll_up_is_handed_to_the_aggregator(tree):
    root, _work, _today = tree
    calls: list[tuple[str, list[str]]] = []
    result = metrics.cost_report(
        ["--project", "demo", "--rc", "v9.9.9"],
        default_kanban_root=str(root),
        aggregator=str(root / "aggregate_tokens.py"),
        aggregate=lambda path, args: calls.append((path, args)),
    )
    assert result.stdout == "no data for rc=v9.9.9\n"
    # The named aggregator does not exist and the kanban root has no pm-agent/:
    # the copy in this package's own tree runs, never a project's dev tree copy.
    own_tree_aggregator = str(token_pricing.aggregator_path(token_pricing.OWN_TREE_ROOT))
    assert calls == [(own_tree_aggregator, ["--project", "demo", "--rc", "v9.9.9"])]
    calls.clear()

    stub = root / "aggregate_tokens.py"
    stub.write_text("", encoding="utf-8")
    try:
        metrics.cost_report(
            ["--project", "demo", "--rc", "v9.9.9", "--kanban-root", str(root)],
            default_kanban_root="",
            aggregator=str(stub),
            aggregate=lambda path, args: calls.append((path, args)),
        )
    finally:
        stub.unlink()
    assert calls == [(str(stub), ["--project", "demo", "--rc", "v9.9.9", "--kanban-root", str(root)])]


@pytest.mark.parametrize(
    "flag, environ, expected",
    [
        (False, {"TERM": "xterm"}, True),
        (True, {"TERM": "xterm"}, False),
        (False, {"TERM": "xterm", "NO_COLOR": "1"}, False),
        (False, {"TERM": "xterm", "NO_COLOR": ""}, True),
        (False, {"TERM": "dumb"}, False),
        (False, {}, False),
        (False, {"TERM": ""}, True),
    ],
)
def test_colour_follows_the_flag_no_color_and_term(flag, environ, expected):
    assert color_enabled(flag, environ) is expected


def test_block_total_sums_the_printed_subtotals():
    lines = ["    subtotal:" + " " * 35 + "$1,235", "    subtotal:" + " " * 35 + "$0.03", "    claude / x"]
    assert costs_pane.block_total(lines) == "1235.03"
    assert costs_pane.block_total(["    (no data yet)"]) == "0.00"


def test_day_total_rounds_each_running_sum_and_is_zero_without_roll_ups():
    assert costs_pane.sum_amounts([]) == "0"
    assert costs_pane.sum_amounts(["1235.03", "0.00"]) == "1235.03"
    assert costs_pane.sum_amounts(["0.10", "0.20"]) == "0.30"


def test_rc_label_names_the_start_and_task_count(tmp_path):
    rollup = tmp_path / "v1.0.0-tokens.json"
    rollup.write_text(json.dumps({"shipped_at": "", "started_at": "2026-05-01", "tasks": [{}, {}]}), encoding="utf-8")
    assert costs_pane.rc_label(str(rollup)) == "started 2026-05-01, 2 tasks"
    rollup.write_text(json.dumps({"tasks": [{}]}), encoding="utf-8")
    assert costs_pane.rc_label(str(rollup)) == "1 tasks"
    rollup.write_text("{", encoding="utf-8")
    assert costs_pane.rc_label(str(rollup)) == ""


def test_show_metrics_needs_an_integer_last(tree):
    root, _work, _today = tree
    result = metrics.show_metrics(root, project="demo", last="ten")
    assert result.exit_code == 1
    assert result.stderr == "ERROR: --last must be an integer (got: ten)\n"


def test_json_rows_and_text_read_one_history(tree):
    root, _work, _today = tree
    rows = metrics.metrics_rows_for_project(root / "projects" / "demo")
    text = metrics.show_metrics(root, project="demo").stdout
    assert [r["version"] for r in rows] == re.findall(r"^(v\S+)\s", text, flags=re.MULTILINE)


def test_the_per_agent_table_prints_one_row_for_a_role_recorded_under_two_spellings():
    rollup = {
        "rc": "v1.0.0",
        "tokens": {
            "by_agent": {
                "tester": {"input": 100, "output": 10, "cache_read": 0, "cache_write": 0, "invocations": 1},
                "- agent: tester": {"input": 50, "output": 5, "cache_read": 0, "cache_write": 0, "invocations": 1},
            }
        },
    }
    colors = metrics.history.colors_for(False)
    rows = [line.split() for line in metrics.history.render_per_agent(rollup, "demo", colors)[3:]]
    assert rows == [["tester", "150", "15", "0", "0", "2"]]


# ---------------------------------------------------------------------------
# --help on the module and on a positional verb
# ---------------------------------------------------------------------------


def _metrics_cli(tmp_path: pathlib.Path, *args: str) -> subprocess.CompletedProcess:
    import subprocess

    from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env

    team_dir = pathlib.Path(__file__).resolve().parents[2]
    env = build_scrubbed_env(home_dir=tmp_path / "home", extra_env={"PYTHONPATH": str(team_dir)})
    return subprocess.run(
        [sys.executable, "-m", "pgai_agent_kanban.lib.metrics", *args],
        capture_output=True,
        text=True,
        env=env,
        cwd=str(tmp_path),
        timeout=60,
        check=False,
    )


def test_module_help_prints_the_verb_list_and_exits_zero(tmp_path: pathlib.Path) -> None:
    result = _metrics_cli(tmp_path, "--help")
    assert result.returncode == 0, result.stderr
    assert "command-line entry point" in result.stdout
    for verb in ("show_metrics", "metrics_pane", "cost_block", "compute_agent_averages"):
        assert verb in result.stdout


def test_metrics_pane_help_prints_its_usage_and_exits_zero(tmp_path: pathlib.Path) -> None:
    result = _metrics_cli(tmp_path, "metrics_pane", "--help")
    assert result.returncode == 0, result.stderr
    assert result.stdout.startswith(
        "usage: metrics_pane USE_COLOR TODAY PROJECTS_JSON RESET BOLD DIM CYAN GREEN YELLOW"
    )
    assert "Metrics pane" in result.stdout


@pytest.mark.parametrize("verb", ["history_csv", "rc_rollups_jsonl", "cost_block", "rc_label", "sum_amounts"])
def test_every_positional_verb_answers_help(verb: str, tmp_path: pathlib.Path) -> None:
    result = _metrics_cli(tmp_path, verb, "-h")
    assert result.returncode == 0, result.stderr
    assert result.stdout.startswith(f"usage: {verb} ")


# ---------------------------------------------------------------------------
# 5. The pricing table and the aggregator are the kanban's, never a project's
# ---------------------------------------------------------------------------

#: A subscription price no shipped table carries, so the report shows which table it read.
_SANDBOX_PRO_CREDIT = 37.0


def _install_shaped_root(tmp_path: pathlib.Path, *, with_pricing: bool) -> tuple[pathlib.Path, pathlib.Path]:
    """(kanban root, project dev tree) for one project ``alpha`` with one daily roll-up.

    The root is laid out as installed -- ``scripts/lib/`` at its top, no
    ``team/`` -- and carries the pricing table when *with_pricing*. Alpha's
    ``dev_tree_path`` names a repository that carries no pricing table and no
    aggregator.
    """
    root = tmp_path / "kanban"
    if with_pricing:
        table = token_pricing.pricing_table_path(root)
        table.parent.mkdir(parents=True)
        table.write_text(
            json.dumps({"subscriptions": {"claude_pro_programmatic_credit": _SANDBOX_PRO_CREDIT}}),
            encoding="utf-8",
        )
    dev_tree = tmp_path / "alpha-repo"
    dev_tree.mkdir()
    project = root / "projects" / "alpha"
    (project / "usage" / "daily").mkdir(parents=True)
    (project / "project.cfg").write_text(
        f"[project]\nproject_name = alpha\ndev_tree_path = {dev_tree}\n", encoding="utf-8"
    )
    (project / "usage" / "daily" / "2026-05-02.json").write_text(
        json.dumps(
            {
                "totals": {"input_tokens": 500, "output_tokens": 100, "cost_usd": 0.05, "invocations": 1},
                "by_agent": {"pm": {"input": 500, "output": 100, "cost_usd": 0.05, "invocations": 1}},
                "by_model": {"claude-sonnet-4-6": {"input": 500, "output": 100, "cost_usd": 0.05, "invocations": 1}},
                "rcs_shipped": [],
            }
        ),
        encoding="utf-8",
    )
    return root, dev_tree


def test_install_layout_pricing_gives_a_project_without_one_the_subscription_comparison(tmp_path):
    root, dev_tree = _install_shaped_root(tmp_path, with_pricing=True)

    result = metrics.cost_report(["--project", "alpha", "--day", "2026-05-02"], default_kanban_root=str(root))

    assert result.exit_code == 0, result.stderr
    assert "Subscription comparison:" in result.stdout, result.stdout
    assert f"(${_SANDBOX_PRO_CREDIT:.2f})" in result.stdout, "the comparison is priced from <root>/scripts/lib"
    assert "token_pricing.json not found" not in result.stderr
    assert str(dev_tree) not in result.stdout + result.stderr


def test_the_pricing_table_and_aggregator_resolve_from_the_root_before_the_own_tree(tmp_path):
    root, dev_tree = _install_shaped_root(tmp_path, with_pricing=True)
    aggregator = token_pricing.aggregator_path(root)
    aggregator.parent.mkdir(parents=True)
    aggregator.write_text("", encoding="utf-8")

    assert token_pricing.find_pricing_table(root) == root / "scripts" / "lib" / "token_pricing.json"
    assert token_pricing.find_aggregator(root) == root / "pm-agent" / "aggregate_tokens.py"
    assert dev_tree not in token_pricing.kanban_tree_candidates(root)


def test_a_source_checkout_finds_its_own_team_scripts_lib_pricing_table(tmp_path):
    root, _dev_tree = _install_shaped_root(tmp_path, with_pricing=False)
    source_table = _TEAM_DIR / "scripts" / "lib" / "token_pricing.json"
    assert source_table.is_file(), f"source checkout has no pricing table at {source_table}"

    assert token_pricing.OWN_TREE_ROOT == _TEAM_DIR
    assert token_pricing.find_pricing_table(root) == source_table
    assert token_pricing.find_aggregator(root) == _TEAM_DIR / "pm-agent" / "aggregate_tokens.py"

    result = metrics.cost_report(["--project", "alpha", "--day", "2026-05-02"], default_kanban_root=str(root))
    assert "Subscription comparison:" in result.stdout, result.stdout
    assert "token_pricing.json not found" not in result.stderr


def test_with_no_pricing_table_the_warning_names_the_kanban_side_path_only(tmp_path, monkeypatch):
    root, dev_tree = _install_shaped_root(tmp_path, with_pricing=False)
    monkeypatch.setattr(token_pricing, "OWN_TREE_ROOT", tmp_path / "no-such-tree")

    result = metrics.cost_report(["--project", "alpha", "--day", "2026-05-02"], default_kanban_root=str(root))

    assert result.exit_code == 0, result.stderr
    assert "Subscription comparison:" not in result.stdout
    expected = root / "scripts" / "lib" / "token_pricing.json"
    assert (
        "WARNING: token_pricing.json not found; subscription comparison unavailable. " f"Expected at: {expected}"
    ) in result.stderr
    assert str(dev_tree) not in result.stdout + result.stderr


def _flat_codex_task(root: pathlib.Path, task_id: str, model: str) -> None:
    """A v2.0.0 task whose flat Codex tokens.json (no cost of its own) records 1M input, 400k of it cache
    reads, and 100k output under *model* on 2026-06-01."""
    task = root / "projects" / "demo" / "tasks" / task_id
    (task / "artifacts").mkdir(parents=True)
    (task / "README.md").write_text("# Task\n\n## Role\nCODER\n\n## Release Version\nv2.0.0\n", encoding="utf-8")
    tokens = {
        "provider": "codex",
        "model": model,
        "agent": "coder",
        "invocations": 1,
        "timestamp": "2026-06-01T10:00:00Z",
        "input_tokens": 1_000_000,
        "output_tokens": 100_000,
        "cache_creation_input_tokens": 0,
        "cache_read_input_tokens": 400_000,
    }
    (task / "artifacts" / "tokens.json").write_text(json.dumps(tokens), encoding="utf-8")


@pytest.mark.parametrize("scope", [("--day", "2026-06-01"), ("--rc", "v2.0.0")])
@pytest.mark.parametrize("with_unpriced", [False, True], ids=["priced", "with-unpriced"])
def test_a_table_priced_report_names_the_table_and_each_model_it_has_no_price_for(tmp_path, scope, with_unpriced):
    root = tmp_path / "kanban"
    _flat_codex_task(root, "CODER-20260601-001-sol", "gpt-6.1-sol")
    if with_unpriced:
        _flat_codex_task(root, "CODER-20260601-002-unlisted", "gpt-unlisted-1")

    result = metrics.cost_report(
        ["--project", "demo", "--kanban-root", str(root), *scope],
        default_kanban_root=str(root),
        aggregate=_run_aggregator_quietly,
        today=datetime.date(2026, 6, 15),
    )

    assert result.exit_code == 0, result.stderr
    lines = result.stdout.splitlines()
    # 600k fresh input at $2.00, 400k cache reads at $0.10 and 100k output at $10.00 per 1M.
    assert "Total cost:         $2.24" in lines
    table = _TEAM_DIR / "scripts" / "lib" / "token_pricing.json"
    assert lines[:2] == [
        "*** WARNING: some or all costs in this report were computed from the price table",
        f"*** {table} -- keep its per-model rates current.",
    ]
    unpriced_line = "*** No price in that table for: gpt-unlisted-1 -- counted at $0.00."
    assert (unpriced_line in lines) is with_unpriced
    assert "token_capture" not in result.stdout


# ---------------------------------------------------------------------------
# 6. The code-graph query count
# ---------------------------------------------------------------------------

#: The query total the counted fixture RC carries, and the line the report prints for it.
_COUNTED_TOTAL = 1234
_COUNTED_LINE = "codegraph_queries:  1,234"


def _query_block(total: int) -> dict:
    return {"total": total, "by_subcommand": {"where": total}}


@pytest.fixture(scope="module")
def query_tree(tmp_path_factory) -> tuple[pathlib.Path, pathlib.Path, datetime.date]:
    """The fixture usage tree plus roll-ups that count code-graph queries.

    RC v1.4.0 is RC v1.2.0's roll-up carrying a codegraph_queries block and
    v1.5.0 the same roll-up without one; daily roll-ups for 2026-06-01 and
    2026-06-02 count 2 and 3 queries, and 2026-06-03 counts none.
    """
    work = tmp_path_factory.mktemp("metrics-queries")
    today = datetime.datetime.now(datetime.UTC).date()
    root = cases.build_usage_tree(work / "kanban", today)
    usage = root / "projects" / "demo" / "usage"
    base = json.loads((usage / "rc" / "v1.2.0-tokens.json").read_text(encoding="utf-8"))
    for version, block in (("v1.4.0", _query_block(_COUNTED_TOTAL)), ("v1.5.0", None)):
        rollup = dict(base, version=version, shipped_at="2026-05-20T10:00:00Z")
        if block is not None:
            rollup["codegraph_queries"] = block
        (usage / "rc" / f"{version}-tokens.json").write_text(json.dumps(rollup), encoding="utf-8")
    for day, total in (("2026-06-01", 2), ("2026-06-02", 3), ("2026-06-03", 0)):
        rollup = {
            "date": day,
            "totals": {"input_tokens": 100, "output_tokens": 10, "cost_usd": 0.5, "invocations": 1},
            "by_agent": {"coder": {"input": 100, "output": 10, "cost_usd": 0.5, "invocations": 1}},
            "by_model": {"claude-opus-4-8": {"input": 100, "output": 10, "cost_usd": 0.5, "invocations": 1}},
            "rcs_shipped": [],
        }
        if total:
            rollup["codegraph_queries"] = _query_block(total)
        (usage / "daily" / f"{day}.json").write_text(json.dumps(rollup), encoding="utf-8")
    return root, work, today


@pytest.fixture(scope="module")
def query_client(query_tree):
    return cases.build_client(query_tree[0])


def _cost(root: pathlib.Path, *argv: str) -> str:
    result = metrics.cost_report(
        ["--project", "demo", *argv], default_kanban_root=str(root), today=datetime.date(2026, 6, 3)
    )
    assert result.exit_code == 0, result.stderr
    return result.stdout


def test_an_rc_with_counted_queries_adds_one_line_under_total_invocations(query_tree):
    root, _work, _today = query_tree
    counted = _cost(root, "--rc", "v1.4.0").splitlines()
    twin = _cost(root, "--rc", "v1.5.0").replace("v1.5.0", "v1.4.0").splitlines()

    at = twin.index("Total invocations:  55") + 1
    assert counted == twin[:at] + [_COUNTED_LINE] + twin[at:]


def test_an_rc_without_counted_queries_prints_the_recorded_report(query_tree):
    root, work, today = query_tree
    golden = _golden()
    expected = golden["deliberate_changes"].get("cli", {}).get("cost rc", {}).get("outcome", golden["cli"]["cost rc"])

    outcome = cases.run_cli_case(_cli_case("cost rc"), root, work, today)

    assert outcome == expected
    assert "codegraph_queries" not in outcome["stdout"]


@pytest.mark.parametrize("scope", [("--rc", "v1.4.0"), ("--month", "2026-06"), ("--day", "2026-06-01")])
def test_csv_columns_do_not_change_for_a_scope_with_counted_queries(query_tree, scope):
    root, _work, _today = query_tree
    rows = _cost(root, *scope, "--csv").splitlines()

    assert rows[0] == ",".join(cost_report_module._CSV_HEADER)
    assert all(len(row.split(",")) == len(cost_report_module._CSV_HEADER) for row in rows)
    assert "codegraph" not in "\n".join(rows)
    if scope[0] == "--rc":
        assert rows == _cost(root, "--rc", "v1.5.0", "--csv").replace("v1.5.0", "v1.4.0").splitlines()


@pytest.mark.parametrize(
    "argv, line",
    [
        (("--month", "2026-06"), "codegraph_queries:  5"),
        (("--last", "3"), "codegraph_queries:  5"),
        (("--day", "2026-06-02"), "codegraph_queries:  3"),
        (("--day", "2026-06-03"), None),
    ],
)
def test_day_month_and_range_scopes_sum_their_daily_rollups_counts(query_tree, argv, line):
    root, _work, _today = query_tree
    lines = _cost(root, *argv).splitlines()

    counted = [entry for entry in lines if entry.startswith("codegraph_queries:")]
    assert counted == ([line] if line else [])
    if line:
        assert lines[lines.index(line) - 1].startswith("Total invocations:")


@pytest.mark.parametrize("version", ["v1.4.0", "v1.2.0"])
def test_costs_route_prints_the_script_bytes_with_and_without_counted_queries(query_tree, query_client, version):
    root, work, today = query_tree
    cli = cases.run_cli_case(("rc", "cost-report", ("--project", "demo", "--rc", version), {}), root, work, today)
    rest = cases.run_rest_case(("rc", "/costs", {"project": "demo", "rc": version}), query_client, root, today)

    assert rest["status"] == 200
    assert rest["body"]["stdout"] == cli["stdout"]
    assert rest["body"]["stderr"] == cli["stderr"]
    assert (_COUNTED_LINE in cli["stdout"]) is (version == "v1.4.0")


def test_json_cost_rows_carry_codegraph_queries_only_for_an_rc_that_counted_them(query_tree, query_client):
    root, _work, _today = query_tree

    def _rows(**params: str) -> list[dict]:
        with cases.rest_environment(root):
            response = query_client.get("/costs", params={"project": "demo", "format": "json", **params})
        assert response.status_code == 200
        return response.json()

    [counted] = _rows(rc="v1.4.0")
    [twin] = _rows(rc="v1.5.0")
    assert counted["codegraph_queries"] == _COUNTED_TOTAL
    assert "codegraph_queries" not in twin
    assert {k: v for k, v in counted.items() if k != "codegraph_queries"} == dict(twin, version="v1.4.0")
    month = {row["version"]: row.get("codegraph_queries") for row in _rows(month="2026-05")}
    assert month == {"v1.2.0": None, "v1.4.0": _COUNTED_TOTAL, "v1.5.0": None}
    assert metrics.costs_rows_for_scope(root / "projects" / "demo", "rc", "v1.4.0") == [counted]


def _counted_task(tasks: pathlib.Path, task_id: str, version: str, counts: dict[str, int] | None) -> None:
    """A task folder of *version* with a new-schema tokens.json and, when given, its query counts."""
    task = tasks / task_id
    (task / "artifacts").mkdir(parents=True)
    (task / "README.md").write_text(f"# Task\n\n## Role\nCODER\n\n## Release Version\n{version}\n", encoding="utf-8")
    tokens = {
        "provider": "claude",
        "agent": "coder",
        "invocations": 2,
        "timestamp": "2026-06-01T10:00:00Z",
        "total_cost_usd": 0.5,
        "model_usage": {"claude-opus-4-8": {"input_tokens": 10, "output_tokens": 5, "cost_usd": 0.5}},
    }
    (task / "artifacts" / "tokens.json").write_text(json.dumps(tokens), encoding="utf-8")
    if counts is not None:
        record = json.dumps({"by_subcommand": counts})
        (task / "artifacts" / "codegraph_queries.json").write_text(record, encoding="utf-8")


def test_cost_report_shows_the_total_the_aggregator_rolls_up_from_task_folders(tmp_path):
    today = datetime.datetime.now(datetime.UTC).date()
    root = cases.build_usage_tree(tmp_path / "kanban", today)
    tasks = root / "projects" / "demo" / "tasks"
    _counted_task(tasks, "CODER-20260601-001-counted", "v2.0.0", {"where": 2, "callers": 1})
    _counted_task(tasks, "CODER-20260601-002-uncounted", "v2.1.0", None)

    def _report(version: str) -> str:
        case = ("rc", "cost-report", ("--project", "demo", "--rc", version), {})
        outcome = cases.run_cli_case(case, root, tmp_path, today)
        assert outcome["exit_code"] == 0, outcome["stderr"]
        return outcome["stdout"]

    counted, uncounted = _report("v2.0.0"), _report("v2.1.0")

    assert "Total invocations:  2\ncodegraph_queries:  3\n" in counted
    assert uncounted.startswith("=== Token Usage: RC v2.1.0 — demo ===\n")
    assert "codegraph_queries" not in uncounted
    assert counted.replace("v2.0.0", "v2.1.0").replace("codegraph_queries:  3\n", "") == uncounted


# ---------------------------------------------------------------------------
# 7. Both tokens.json shapes
# ---------------------------------------------------------------------------

#: The costs pane's RC header stamp, the roll-up's own shipped_at (the time it was built).
_STARTED_RE = re.compile(r"\(started [^,]+,")


def _boards(tmp_path: pathlib.Path) -> dict[str, tuple[pathlib.Path, datetime.date]]:
    """One task board per shape under *tmp_path*, each with no roll-up yet: shape -> (root, build day)."""
    today = datetime.datetime.now(datetime.UTC).date()
    return {shape: (cases.build_task_board(tmp_path / shape, shape, today), today) for shape in cases.BOARD_SHAPES}


def _board_cli(root: pathlib.Path, today: datetime.date, work: pathlib.Path, script: str, *argv: str) -> dict:
    """One CLI run on the board under *root*; the case must exit 0."""
    extra = {"TERM": "xterm"} if script == "costs" else {}
    outcome = cases.run_cli_case(("board", script, argv, extra), root, work / script, today)
    assert outcome["exit_code"] == 0, outcome["stderr"]
    return outcome


def _csv_rows(stdout: str) -> list[dict[str, str]]:
    return list(csv.DictReader(io.StringIO(stdout)))


@pytest.mark.parametrize("scope", ["rc", "day"])
@pytest.mark.parametrize("shape", cases.BOARD_SHAPES)
def test_cost_report_csv_totals_each_boards_tasks_top_level_totals(tmp_path, shape, scope):
    """cost-report.sh builds the missing roll-up from the task folders and its CSV carries
    the sum of the tasks' top-level totals: the cost, the invocations, the token counts, and
    each agent's and each model's cost and invocations -- whichever shape the files are in,
    the latest-call-failed file included -- and each model's token counts."""
    root, today = _boards(tmp_path)[shape]
    expected = cases.board_totals(root)
    value = cases.BOARD_RC if scope == "rc" else today.isoformat()

    rows = _csv_rows(
        _board_cli(root, today, tmp_path, "cost-report", "--project", "board", f"--{scope}", value, "--csv")["stdout"]
    )

    every = next(row for row in rows if row["agent"] == "ALL")
    assert float(every["total_cost_usd"]) == pytest.approx(expected["cost_usd"], abs=1e-6)
    assert int(every["total_invocations"]) == expected["invocations"] == 8
    assert [int(every[f"total_{key}_tokens"]) for key in ("input", "output", "cache_create", "cache_read")] == [
        expected["input"],
        expected["output"],
        expected["cache_write"],
        expected["cache_read"],
    ]
    agents = {row["agent"]: row for row in rows if row["agent"] not in ("", "ALL")}
    assert set(agents) == set(expected["by_agent"])
    for role, totals in expected["by_agent"].items():
        assert float(agents[role]["agent_cost_usd"]) == pytest.approx(totals["cost_usd"], abs=1e-6)
        assert int(agents[role]["agent_invocations"]) == totals["invocations"]
    models = {row["model"]: row for row in rows if row["model"] not in ("", "ALL")}
    assert set(models) == set(expected["by_model"])
    for model, totals in expected["by_model"].items():
        assert float(models[model]["model_cost_usd"]) == pytest.approx(totals["cost_usd"], abs=1e-6)
        assert int(models[model]["model_invocations"]) == totals["invocations"]
        assert (int(models[model]["model_input_tokens"]), int(models[model]["model_output_tokens"])) == (
            totals["input"],
            totals["output"],
        )


@pytest.mark.parametrize("scope", ["rc", "day"])
def test_cost_report_and_costs_route_print_one_report_for_every_board_shape(tmp_path, scope):
    """The text report is the same bytes on the old, dispatch and mixed boards, its total
    cost and invocations are the tasks' top-level sums, and GET /costs prints those bytes."""
    reports = {}
    for shape, (root, today) in _boards(tmp_path).items():
        value = cases.BOARD_RC if scope == "rc" else today.isoformat()
        cli = _board_cli(root, today, tmp_path / shape, "cost-report", "--project", "board", f"--{scope}", value)
        rest = cases.run_rest_case(
            ("board", "/costs", {"project": "board", scope: value}), cases.build_client(root), root, today
        )
        assert rest["status"] == 200
        assert (rest["body"]["stdout"], rest["body"]["exit_code"]) == (cli["stdout"], 0)
        reports[shape] = cli["stdout"]
        expected = cases.board_totals(root)

    assert reports["dispatch"] == reports["mixed"] == reports["old"]
    lines = reports["old"].splitlines()
    assert f"Total cost:         ${expected['cost_usd']:.2f}" in lines
    assert f"Total invocations:  {expected['invocations']}" in lines


def _pane_block(stdout: str, heading: str) -> list[str]:
    """The lines of the costs pane's *heading* section, up to the next section."""
    lines = stdout.splitlines()
    start = next(i for i, line in enumerate(lines) if line.startswith(f"=== Costs — {heading}"))
    end = next((i for i in range(start + 1, len(lines)) if lines[i].startswith("=== ")), len(lines))
    return lines[start:end]


def test_costs_pane_shows_one_breakdown_for_every_board_shape(tmp_path):
    """dashboard/costs.sh, run after the aggregator built the day and RC roll-ups, prints the
    same blocks on the old, dispatch and mixed boards; its Today block shows each model's
    token counts and cost and a day total that are the tasks' top-level sums."""
    panes = {}
    for shape, (root, today) in _boards(tmp_path).items():
        for argv in (("--rc", cases.BOARD_RC), ("--day", today.isoformat())):
            built = cases.run_board_aggregator(root, "tokens", *argv)
            assert built.returncode == 0, built.stderr
        stdout = _board_cli(root, today, tmp_path / shape, "costs", "--no-color")["stdout"]
        panes[shape] = _STARTED_RE.sub("(started <BUILT>,", stdout)
        expected = cases.board_totals(root)

    assert panes["dispatch"] == panes["mixed"] == panes["old"]
    today_block = _pane_block(panes["old"], "today")
    subtotals = []
    for model, totals in expected["by_model"].items():
        at = today_block.index(f"    claude / {model}")
        shown = today_block[at + 1 : at + 7]
        for label, key in (("input:", "input"), ("cache write:", "cache_write"), ("cache read:", "cache_read")):
            assert any(label in line and f" {costs_pane.fmt_tokens(totals[key])} tokens" in line for line in shown)
        assert any("output:" in line and f" {costs_pane.fmt_tokens(totals['output'])} tokens" in line for line in shown)
        assert shown[-1].endswith(costs_pane.fmt_usd(totals["cost_usd"]))
        subtotals.append(costs_pane.fmt_usd(totals["cost_usd"]).lstrip("$"))
    assert f"  Day total: ${costs_pane.sum_amounts(subtotals)}" in today_block
    assert f"{cases.BOARD_PROJECT} {cases.BOARD_RC} (started <BUILT>, 4 tasks)" in "\n".join(
        _pane_block(panes["old"], "current RC")
    )


def _flat_record_board(tmp_path: pathlib.Path, provider: str, model: str) -> tuple[pathlib.Path, datetime.date]:
    """A board holding one task with a flat tokens.json of *provider* and *model*, its day and RC roll-ups
    built by both aggregators: (root, build day)."""
    today = datetime.datetime.now(datetime.UTC).date()
    root = cases.build_task_board(tmp_path / "board", "old", today, skip=tuple(cases.BOARD_TASKS))
    task = root / "projects" / cases.BOARD_PROJECT / "tasks" / "CODER-20260601-001-flat"
    (task / "artifacts").mkdir(parents=True)
    readme = f"# Task\n\n## Role\nCODER\n\n## Release Version\n{cases.BOARD_RC}\n"
    (task / "README.md").write_text(readme, encoding="utf-8")
    tokens = {
        "model": model,
        "provider": provider,
        "agent": "coder",
        "rc_version": cases.BOARD_RC,
        "input_tokens": 541_474,
        "output_tokens": 4_848,
        "cache_creation_input_tokens": 0,
        "cache_read_input_tokens": 502_016,
        "invocations": 1,
        "elapsed_seconds": 60,
        "timestamp": f"{today.isoformat()}T12:00:00Z",
    }
    (task / "artifacts" / "tokens.json").write_text(json.dumps(tokens), encoding="utf-8")
    for which in ("tokens", "metrics"):
        for argv in (("--rc", cases.BOARD_RC), ("--day", today.isoformat())):
            built = cases.run_board_aggregator(root, which, *argv)
            assert built.returncode == 0, built.stderr
    return root, today


@pytest.mark.parametrize(
    ("provider", "model", "shown_input"),
    [("codex", "gpt-6.1-sol", 39_458), ("claude", "claude-sonnet-4-6", 541_474)],
    ids=["codex-input-includes-cache-reads", "claude-input-as-recorded"],
)
def test_every_cost_surface_counts_a_flat_records_cached_tokens_once(tmp_path, provider, model, shown_input):
    """A flat record of 541,474 input tokens, 502,016 of them cache reads for codex: cost-report.sh's
    Input (new) and the costs pane's input line show the uncached count, each token line's count times
    its rate is its cost, Cache reads shows 502,016, and the metrics pane's token total counts each
    token once; a claude record's input_tokens already leave out its cache reads and show as recorded."""
    root, today = _flat_record_board(tmp_path, provider, model)
    pricing = json.loads((root / "scripts" / "lib" / "token_pricing.json").read_text(encoding="utf-8"))
    rates = pricing["providers"][provider]["models"][model]
    counts = {"input": shown_input, "cache write": 0, "cache read": 502_016, "output": 4_848}
    rate_keys = {"input": "input_per_1m", "cache write": "cache_creation_per_1m", "cache read": "cache_read_per_1m"}
    cost = {
        name: costs_pane.fmt_usd(count * float(rates[rate_keys.get(name, "output_per_1m")]) / 1_000_000)
        for name, count in counts.items()
    }

    report = _board_cli(root, today, tmp_path / "report", "cost-report", "--project", "board", "--rc", cases.BOARD_RC)
    report_lines = report["stdout"].splitlines()
    for label, name in (("Input (new):", "input"), ("Cache writes:", "cache write"), ("Cache reads:", "cache read")):
        expected = f"  {label:<16} {costs_pane.fmt_tokens(counts[name]):>15} tokens    {cost[name]}"
        assert expected in report_lines, report["stdout"]
    assert f"  {'Output:':<16} {costs_pane.fmt_tokens(4_848):>15} tokens    {cost['output']}" in report_lines

    pane = _board_cli(root, today, tmp_path / "pane", "costs", "--no-color")["stdout"]
    for heading in ("today", "current RC"):
        block = _pane_block(pane, heading)
        at = block.index(f"    {provider} / {model}")
        for line, name in zip(block[at + 1 : at + 5], counts, strict=True):
            assert line.split() == [*f"{name}:".split(), costs_pane.fmt_tokens(counts[name]), "tokens", cost[name]]

    home, scratch = tmp_path / "metrics" / "home", tmp_path / "metrics" / "scratch"
    home.mkdir(parents=True)
    scratch.mkdir(parents=True)
    metrics_pane = subprocess.run(
        ["bash", str(_TEAM_DIR / "scripts" / "dashboard" / "metrics.sh")],
        cwd=str(scratch),
        env=cases.cli_env(root, home, scratch, {"NO_COLOR": "1"}),
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert metrics_pane.returncode == 0, metrics_pane.stderr
    shown_totals = re.findall(r"Tokens:\s+(\S+)", metrics_pane.stdout)
    assert shown_totals == [metrics_pane_module.fmt_tokens(sum(counts.values()))] * 2, metrics_pane.stdout


# ---------------------------------------------------------------------------
# 8. Scripted CM tasks
# ---------------------------------------------------------------------------


def _scripted_board(tmp_path: pathlib.Path) -> tuple[pathlib.Path, datetime.date]:
    """The dispatch-shape board plus its scripted CM tasks, with no roll-up yet: (root, build day)."""
    today = datetime.datetime.now(datetime.UTC).date()
    root = cases.build_task_board(tmp_path / "board", "dispatch", today)
    for task_id in cases.SCRIPTED_TASKS:
        cases.write_scripted_board_task(root, task_id, today)
    return root, today


@pytest.mark.parametrize("scope", ["rc", "day"])
def test_cost_report_counts_scripted_cm_tasks_under_cm_at_the_diagnosis_calls_cost(tmp_path, scope):
    """cost-report.sh, building the missing roll-up itself, reports the board with a scripted and a
    scripted-then-diagnosed CM task as the tasks' top-level sums: cm carries both tasks' invocations
    and the diagnosis call's cost alone, the model script one invocation at $0, and the only warning
    is the agent-run flat CM file's legacy-schema note."""
    root, today = _scripted_board(tmp_path)
    expected = cases.board_totals(root)
    value = cases.BOARD_RC if scope == "rc" else today.isoformat()

    outcome = _board_cli(root, today, tmp_path, "cost-report", "--project", "board", f"--{scope}", value, "--csv")
    rows = _csv_rows(outcome["stdout"])

    warnings = [line for line in outcome["stderr"].splitlines() if "WARNING" in line]
    assert len(warnings) == 1 and warnings[0].startswith("WARNING: 1 token file(s) carry no cost of their own")
    every = next(row for row in rows if row["agent"] == "ALL")
    assert float(every["total_cost_usd"]) == pytest.approx(expected["cost_usd"], abs=1e-6)
    assert int(every["total_invocations"]) == expected["invocations"] == 8 + 1 + 2
    cm = next(row for row in rows if row["agent"] == "cm")
    assert float(cm["agent_cost_usd"]) == pytest.approx(expected["by_agent"]["cm"]["cost_usd"], abs=1e-6)
    assert int(cm["agent_invocations"]) == expected["by_agent"]["cm"]["invocations"]
    script = next(row for row in rows if row["model"] == "script")
    assert (float(script["model_cost_usd"]), int(script["model_invocations"]), int(script["model_input_tokens"])) == (
        0.0,
        1,
        0,
    )
    assert {row["model"] for row in rows if row["model"] not in ("", "ALL")} == set(expected["by_model"])


def test_costs_pane_shows_a_scripted_task_as_provider_script_at_no_cost(tmp_path):
    """dashboard/costs.sh, after the aggregator built the day and RC roll-ups of the board with its
    scripted CM tasks, shows the scripted run as provider script at $0.00 in both blocks, with no
    unknown model and no warning; the RC header counts both scripted tasks."""
    root, today = _scripted_board(tmp_path)
    for argv in (("--rc", cases.BOARD_RC), ("--day", today.isoformat())):
        built = cases.run_board_aggregator(root, "tokens", *argv)
        assert built.returncode == 0, built.stderr

    outcome = _board_cli(root, today, tmp_path, "costs", "--no-color")
    pane = _STARTED_RE.sub("(started <BUILT>,", outcome["stdout"])

    assert "WARNING" not in outcome["stderr"]
    assert "unknown" not in pane
    for heading in ("today", "current RC"):
        block = _pane_block(pane, heading)
        at = block.index("    script / script")
        assert [line.split()[-1] for line in block[at + 1 : at + 5]] == ["$0.00"] * 4
        assert block[at + 6].endswith("$0.00") and "subtotal:" in block[at + 6]
    assert f"{cases.BOARD_PROJECT} {cases.BOARD_RC} (started <BUILT>, 6 tasks)" in "\n".join(
        _pane_block(pane, "current RC")
    )


@pytest.mark.parametrize("diagnosed", [False, True], ids=["scripted", "scripted-then-diagnosed"])
def test_cost_rows_read_a_scripted_rc_from_its_rollup(tmp_path, diagnosed):
    """GET /costs' per-RC rows read an RC whose only task the wake scripted: the scripted run's
    RC has no est_cost (it cost 0.0, as any zero-cost RC reads), and the diagnosed run's RC has
    the diagnosis call's cost alone."""
    today = datetime.datetime.now(datetime.UTC).date()
    root = cases.build_task_board(tmp_path / "board", "dispatch", today, skip=tuple(cases.BOARD_TASKS))
    scripted_id, diagnosed_id = cases.SCRIPTED_TASKS
    record = cases.write_scripted_board_task(root, diagnosed_id if diagnosed else scripted_id, today)
    built = cases.run_board_aggregator(root, "tokens", "--rc", cases.BOARD_RC)
    assert built.returncode == 0, built.stderr

    [row] = metrics.costs_rows_for_scope(root / "projects" / cases.BOARD_PROJECT, "rc", cases.BOARD_RC)

    assert row["version"] == cases.BOARD_RC
    if diagnosed:
        assert row["est_cost"] == pytest.approx(record["total_cost_usd"]) and record["total_cost_usd"] > 0
    else:
        assert "est_cost" not in row and record["total_cost_usd"] == 0.0


# ---------------------------------------------------------------------------
# 8. Stale roll-ups are rebuilt
# ---------------------------------------------------------------------------

_STALE_TODAY = datetime.date(2026, 6, 15)
_DAY_ONE, _DAY_TWO = "2026-06-01", "2026-06-02"


def _priced_task(root: pathlib.Path, task_id: str, day: str, cost: float, version: str = "v2.0.0") -> pathlib.Path:
    """A task of *version* whose new-schema tokens.json costs *cost* on *day*; written now."""
    task = root / "projects" / "demo" / "tasks" / task_id
    (task / "artifacts").mkdir(parents=True)
    (task / "README.md").write_text(f"# Task\n\n## Role\nCODER\n\n## Release Version\n{version}\n", encoding="utf-8")
    tokens = {
        "provider": "claude",
        "agent": "coder",
        "invocations": 1,
        "timestamp": f"{day}T10:00:00Z",
        "total_cost_usd": cost,
        "model_usage": {"claude-opus-4-8": {"input_tokens": 10, "output_tokens": 5, "cost_usd": cost}},
    }
    path = task / "artifacts" / "tokens.json"
    path.write_text(json.dumps(tokens), encoding="utf-8")
    return path


def _settle(root: pathlib.Path) -> None:
    """Date every file so far into the past: tokens.json first, then the roll-ups built from them.

    A tokens.json written after this is newer than every roll-up, without
    depending on the filesystem's timestamp resolution.
    """
    now = time.time()
    project = root / "projects" / "demo"
    for path in project.glob("tasks/*/artifacts/tokens.json"):
        os.utime(path, (now - 2000, now - 2000))
    for path in project.glob("usage/*/*.json"):
        os.utime(path, (now - 1000, now - 1000))


def _run_aggregator_quietly(aggregator: str, args: list[str]) -> None:
    subprocess.run([sys.executable, aggregator, *args], check=True, capture_output=True, timeout=60)


def _total_cost(root: pathlib.Path, *scope: str, aggregate=_run_aggregator_quietly) -> str:
    result = metrics.cost_report(
        ["--project", "demo", "--kanban-root", str(root), *scope],
        default_kanban_root=str(root),
        aggregate=aggregate,
        today=_STALE_TODAY,
    )
    assert result.exit_code == 0, result.stderr
    _settle(root)
    [line] = [line for line in result.stdout.splitlines() if line.startswith("Total cost:")]
    return line.split()[-1]


def test_costs_recorded_after_a_report_reach_the_next_report(tmp_path):
    root = tmp_path / "kanban"
    (root / "projects" / "demo" / "tasks").mkdir(parents=True)
    month = ("--month", "2026-06")

    _priced_task(root, "CODER-20260601-001-first", _DAY_ONE, 1.0)
    assert _total_cost(root, *month) == "$1.00"
    _priced_task(root, "CODER-20260602-002-second", _DAY_TWO, 5.0)
    assert _total_cost(root, *month) == "$6.00"
    assert _total_cost(root, "--day", _DAY_TWO) == "$5.00"
    _priced_task(root, "CODER-20260602-003-third", _DAY_TWO, 7.0)
    assert _total_cost(root, "--day", _DAY_TWO) == "$12.00"
    _priced_task(root, "CODER-20260601-004-fourth", _DAY_ONE, 2.0)
    assert _total_cost(root, *month) == "$15.00"


@pytest.mark.parametrize("scope", [("--since", _DAY_ONE), ("--last", "30")])
def test_a_range_rebuilds_a_day_it_had_no_roll_up_for(tmp_path, scope):
    root = tmp_path / "kanban"
    (root / "projects" / "demo" / "tasks").mkdir(parents=True)
    _priced_task(root, "CODER-20260601-001-first", _DAY_ONE, 1.0)
    assert _total_cost(root, "--month", "2026-06") == "$1.00"
    _priced_task(root, "CODER-20260602-002-second", _DAY_TWO, 5.0)
    assert not (root / "projects" / "demo" / "usage" / "daily" / f"{_DAY_TWO}.json").exists()

    assert _total_cost(root, *scope) == "$6.00"


def test_an_rc_roll_up_older_than_a_tasks_tokens_json_is_rebuilt(tmp_path):
    root = tmp_path / "kanban"
    (root / "projects" / "demo" / "tasks").mkdir(parents=True)
    _priced_task(root, "CODER-20260601-001-first", _DAY_ONE, 1.0)
    assert _total_cost(root, "--rc", "v2.0.0") == "$1.00"
    shipped_at = json.loads((root / "projects/demo/usage/rc/v2.0.0-tokens.json").read_text())["shipped_at"]
    _priced_task(root, "CM-20260602-002-release", _DAY_TWO, 4.0)

    assert _total_cost(root, "--rc", "2.0.0") == "$5.00"
    rebuilt = json.loads((root / "projects/demo/usage/rc/v2.0.0-tokens.json").read_text())
    assert rebuilt["shipped_at"] == shipped_at, "a rebuild keeps the time the roll-up was first written"


@pytest.mark.parametrize("scope", [("--month", "2026-06"), ("--day", _DAY_TWO), ("--rc", "v2.0.0"), ("--last", "30")])
def test_a_scope_whose_roll_ups_are_fresh_runs_no_aggregator(tmp_path, scope):
    root = tmp_path / "kanban"
    (root / "projects" / "demo" / "tasks").mkdir(parents=True)
    _priced_task(root, "CODER-20260601-001-first", _DAY_ONE, 1.0)
    _priced_task(root, "CODER-20260602-002-second", _DAY_TWO, 5.0)
    _total_cost(root, "--month", "2026-06")
    _total_cost(root, "--rc", "v2.0.0")
    calls: list[list[str]] = []

    _total_cost(root, *scope, aggregate=lambda path, args: calls.append(args))

    assert calls == []


def _re_record(tokens_json: pathlib.Path, day: str, cost: float) -> None:
    """Dispatch the task again on *day*: its record re-stamped, its cumulative cost now *cost*."""
    tokens = json.loads(tokens_json.read_text(encoding="utf-8"))
    tokens["timestamp"] = f"{day}T11:00:00Z"
    tokens["total_cost_usd"] = cost
    tokens["model_usage"]["claude-opus-4-8"]["cost_usd"] = cost
    tokens_json.write_text(json.dumps(tokens), encoding="utf-8")


def _report(root: pathlib.Path, *scope: str) -> str:
    """The cost report's stdout for *scope*, its stale roll-ups rebuilt by the real aggregator."""
    result = metrics.cost_report(
        ["--project", "demo", "--kanban-root", str(root), *scope],
        default_kanban_root=str(root),
        aggregate=_run_aggregator_quietly,
        today=_STALE_TODAY,
    )
    assert result.exit_code == 0, result.stderr
    _settle(root)
    return result.stdout


def test_a_task_dispatched_again_on_a_later_day_is_counted_on_that_day_only(tmp_path):
    root = tmp_path / "kanban"
    (root / "projects" / "demo" / "tasks").mkdir(parents=True)
    first = _priced_task(root, "CODER-20260601-001-first", _DAY_ONE, 1.0)
    _priced_task(root, "CODER-20260601-002-second", _DAY_ONE, 2.0)
    assert _total_cost(root, "--month", "2026-06") == "$3.00"

    _re_record(first, _DAY_TWO, 4.0)

    assert _total_cost(root, "--month", "2026-06") == "$6.00"
    day_one = _report(root, "--day", _DAY_ONE).splitlines()
    assert "Total cost:         $2.00" in day_one and "Total invocations:  1" in day_one
    assert _total_cost(root, "--day", _DAY_TWO) == "$4.00"


def test_a_day_whose_every_task_moved_to_a_later_day_reads_no_data(tmp_path):
    root = tmp_path / "kanban"
    (root / "projects" / "demo" / "tasks").mkdir(parents=True)
    only = _priced_task(root, "CODER-20260601-001-only", _DAY_ONE, 1.0)
    assert _total_cost(root, "--month", "2026-06") == "$1.00"

    _re_record(only, _DAY_TWO, 3.0)

    assert _total_cost(root, "--last", "30") == "$3.00"
    assert _report(root, "--day", _DAY_ONE) == f"no data for day={_DAY_ONE}\n"
    emptied = json.loads((root / "projects/demo/usage/daily" / f"{_DAY_ONE}.json").read_text())
    assert (emptied["task_ids"], emptied["totals"]["cost_usd"]) == ([], 0)
    assert _total_cost(root, "--month", "2026-06") == "$3.00"


def test_a_task_whose_release_version_changes_is_counted_in_one_rc_roll_up(tmp_path):
    root = tmp_path / "kanban"
    (root / "projects" / "demo" / "tasks").mkdir(parents=True)
    moved = _priced_task(root, "CODER-20260601-001-moved", _DAY_ONE, 1.0)
    _priced_task(root, "CODER-20260601-002-stays", _DAY_ONE, 2.0)
    assert _total_cost(root, "--rc", "v2.0.0") == "$3.00"

    readme = moved.parent.parent / "README.md"
    readme.write_text(readme.read_text(encoding="utf-8").replace("v2.0.0", "v2.1.0"), encoding="utf-8")

    assert _total_cost(root, "--rc", "v2.0.0") == "$2.00"
    assert _total_cost(root, "--rc", "v2.1.0") == "$1.00"


def _get_costs(root: pathlib.Path, **params: str):
    with cases.rest_environment(root):
        return cases.build_client(root).get("/costs", params={"project": "demo", **params})


def test_costs_route_warns_about_a_stale_day_roll_up_until_it_is_rebuilt(tmp_path):
    root = tmp_path / "kanban"
    (root / "projects" / "demo" / "tasks").mkdir(parents=True)
    _priced_task(root, "CODER-20260601-001-first", _DAY_ONE, 1.0)
    assert _total_cost(root, "--day", _DAY_ONE) == "$1.00"
    _priced_task(root, "CODER-20260601-002-later", _DAY_ONE, 5.0)

    body = _get_costs(root, day=_DAY_ONE).json()

    assert "Total cost:         $1.00" in body["stdout"].splitlines()
    assert body["stderr"] == ""
    [warning] = body["warnings"]
    assert f"{root}/projects/demo/usage/daily/{_DAY_ONE}.json" in warning
    assert f"{root}/scripts/cost-report.sh --project demo --day {_DAY_ONE}" in warning

    assert _total_cost(root, "--day", _DAY_ONE) == "$6.00"
    body = _get_costs(root, day=_DAY_ONE).json()
    assert ("Total cost:         $6.00" in body["stdout"].splitlines(), body["warnings"]) == (True, [])


def test_costs_route_json_rows_warn_about_a_stale_rc_roll_up_in_a_header(tmp_path):
    root = tmp_path / "kanban"
    (root / "projects" / "demo" / "tasks").mkdir(parents=True)
    _priced_task(root, "CODER-20260601-001-first", _DAY_ONE, 1.0)
    assert _total_cost(root, "--rc", "v2.0.0") == "$1.00"
    _priced_task(root, "CODER-20260601-002-later", _DAY_ONE, 5.0)

    response = _get_costs(root, rc="v2.0.0", format="json")

    assert [row["est_cost"] for row in response.json()] == [1.0]
    [warning] = response.headers.get_list("X-Kanban-Warning")
    assert f"{root}/projects/demo/usage/rc/v2.0.0-tokens.json" in warning
    assert "cost-report.sh --project demo --rc v2.0.0" in warning

    assert _total_cost(root, "--rc", "v2.0.0") == "$6.00"
    response = _get_costs(root, rc="v2.0.0", format="json")
    assert ([row["est_cost"] for row in response.json()], response.headers.get_list("X-Kanban-Warning")) == (
        [6.0],
        [],
    )


def test_costs_pane_reads_the_utc_day_and_warns_about_its_stale_roll_up(tmp_path):
    root = tmp_path / "kanban"
    (root / "projects" / "demo" / "tasks").mkdir(parents=True)
    (root / "projects.cfg").write_text("[project:demo]\npriority=1\nenabled=true\n", encoding="utf-8")
    today = datetime.datetime.now(datetime.UTC).date()
    _priced_task(root, "CODER-20260601-001-first", today.isoformat(), 1.0)
    _report(root, "--day", today.isoformat())
    _priced_task(root, "CODER-20260601-002-later", today.isoformat(), 5.0)
    pane = ("pane", "costs", ["--no-color"], {"TERM": "xterm"})

    stale = cases.run_cli_case(pane, root, tmp_path / "stale", today)

    assert stale["exit_code"] == 0, stale["stderr"]
    assert "=== Costs — today (<TODAY>)" in stale["stdout"]
    [warning] = [line for line in stale["stdout"].splitlines() if "WARNING:" in line]
    assert "<ROOT>/projects/demo/usage/daily/<TODAY>.json" in warning
    assert "<ROOT>/scripts/cost-report.sh --project demo --day <TODAY>" in warning

    _report(root, "--day", today.isoformat())
    fresh = cases.run_cli_case(pane, root, tmp_path / "fresh", today)
    assert fresh["exit_code"] == 0 and "WARNING:" not in fresh["stdout"]
