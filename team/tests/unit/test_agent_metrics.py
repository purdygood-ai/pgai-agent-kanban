"""
test_agent_metrics.py
======================
Behavioral unit tests for:
  - team/scripts/lib/number_format.py   (the shared thousands-separated
    integer and one-decimal formatters every dashboard metrics renderer
    imports) and the shared one-decimal rounding rule
    (pgai_agent_kanban.lib.agent_metrics.round_one_decimal)
  - team/scripts/lib/agent_metrics.py    (the per-agent, per-project
    averaging arithmetic and the standalone renderer's supporting helpers)
  - pgai_agent_kanban.lib.agent_metrics  (shipped-only span selection --
    newest N, all shipped, at-or-above a version -- the excluded count,
    and per-agent totals; seeded through tests/fixtures/rc_rollup_history.py)
  - team/scripts/dashboard/agent-metrics.sh (the standalone CLI, exercised
    end-to-end via subprocess against a synthetic fixture kanban root:
    one-decimal averages, total columns, the shipped/excluded footer, and
    the --window/--last/--all/--since span flags and their usage errors)
  - pgai_agent_kanban.lib.agent_metrics.code_graph_rows (one row per
    registered project, over a sandbox root with three fixture projects: a
    built dev-tree cache whose figures equal code-graph.sh status --json, an
    unavailable build read from its recorded verdict, and a project with no
    cache read as not built; the span's codegraph_queries total per project;
    each row's docs object -- indexed with status --json's doc counts, off
    under doc_links = false, not indexed with a reason for an unavailable,
    unbuilt or unlocatable graph; queries_by_role naming pm, coder, writer
    and tester, each the sum of that role's task query records over the
    span's shipped rollups as the real aggregator writes them, 0 for a role
    with none, and a rollup with no per-agent split counted in the total
    alone; each row's health read from the project's health record alone and
    rendered healthy/repaired with the check's age, degraded with its
    reason, n/a or not checked; and, with git and the checkout listing
    shimmed, that reading the rows starts no git process and lists no
    checkout root)
  - pgai_agent_kanban.lib.metrics.agents' CODE GRAPH block (both panes'
    blocks over the same sandbox root: the built row's figures, the
    unavailable reason, not built, each row's Health, each span's query
    total and the table width bound; a pane with git shimmed that runs no
    git and changes no file; the refresh-age and coverage formats; the
    narrowing and ellipsis that keep long cells, a long Health reason
    included, inside the width; and the second line under a row with a
    graph -- over projects whose docs are indexed, off and whose graph is
    unavailable, the doc figures equal status --json's and the per-role
    query totals equal each role's task query records over the span, no
    second line under the unavailable row, the docs formats, and a second
    line too long for the width cut with an ellipsis)
  - team/scripts/dashboard/metadata.sh's size lines and the
    pgai_agent_kanban.lib.metrics size_lines verb behind them (over the same
    sandbox root: the built project's code:, tests: and graph: figures equal
    code-graph.sh status --json, the unavailable project's census and
    reason, size: not built; the read runs no git and changes no file; the
    requirement's thousands-separated formats; --help names the lines)

Also covers the "converged onto the shared formatter without changing
output" acceptance criterion for the two pre-existing renderers
(show-metrics.sh, metrics.sh) by asserting their comma-formatted output
against a small fixture is unchanged from their pre-conversion behavior.

All filesystem seams are constructed in tmp_path (pytest-managed). No real
kanban root, git repo, or live disk state is accessed.
"""

from __future__ import annotations

import itertools
import json
import os
import pathlib
import re
import subprocess
import sys

import pytest

# ---------------------------------------------------------------------------
# Ensure number_format and agent_metrics are importable from the dev tree,
# matching the sys.path seam already used by test_metrics_aggregator.py and
# test_metrics_csv_writer.py.
# ---------------------------------------------------------------------------
_REPO_ROOT = pathlib.Path(__file__).parent.parent.parent.parent  # team/../..
_LIB_PATH = _REPO_ROOT / "team" / "scripts" / "lib"
if str(_LIB_PATH) not in sys.path:
    sys.path.insert(0, str(_LIB_PATH))

import agent_metrics as am  # noqa: E402
import metrics_aggregator  # noqa: E402
import number_format as nf  # noqa: E402
from pgai_agent_kanban.lib import agent_metrics as core  # noqa: E402
from tests.fixtures.rc_rollup_history import (  # noqa: E402
    AgentLoad,
    RcSeed,
    build_rc_history,
    write_rollups,
)
from tests.fixtures.tokens_json_shapes import (  # noqa: E402
    per_model_call,
    write_dispatch_shape,
    write_scripted_shape,
    write_scripted_then_diagnosed_shape,
)

_DASHBOARD_DIR = _REPO_ROOT / "team" / "scripts" / "dashboard"
_AGENT_METRICS_SH = _DASHBOARD_DIR / "agent-metrics.sh"
_SHOW_METRICS_SH = _DASHBOARD_DIR / "show-metrics.sh"
_METRICS_SH = _DASHBOARD_DIR / "metrics.sh"

_TIMEOUT_SECONDS = 30


# ---------------------------------------------------------------------------
# number_format.format_int
# ---------------------------------------------------------------------------


class TestFormatInt:
    def test_thousands_separated_integer(self):
        assert nf.format_int(5644879) == "5,644,879"

    def test_small_integer_no_separator_needed(self):
        assert nf.format_int(42) == "42"

    def test_none_renders_placeholder(self):
        assert nf.format_int(None) == "--"

    def test_empty_string_renders_placeholder(self):
        assert nf.format_int("") == "--"

    def test_whitespace_only_string_renders_placeholder(self):
        assert nf.format_int("   ") == "--"

    def test_numeric_string_is_formatted(self):
        assert nf.format_int("123456") == "123,456"

    def test_float_string_is_truncated_and_formatted(self):
        # history.csv round-trips ints with a trailing ".0" in some rows.
        assert nf.format_int("1234.0") == "1,234"

    def test_non_numeric_string_falls_back_to_raw_value(self):
        # Matches the pre-existing PY_HISTORY fmt_num() behavior this
        # module replaces: an unparseable value is returned unchanged,
        # not masked behind the placeholder.
        assert nf.format_int("N/A") == "N/A"

    def test_zero_is_not_the_placeholder(self):
        assert nf.format_int(0) == "0"

    def test_cli_formats_single_argument(self):
        result = subprocess.run(
            [sys.executable, str(_LIB_PATH / "number_format.py"), "5644879"],
            capture_output=True,
            text=True,
            timeout=_TIMEOUT_SECONDS,
        )
        assert result.returncode == 0
        assert result.stdout.strip() == "5,644,879"

    def test_cli_usage_error_on_wrong_arg_count(self):
        result = subprocess.run(
            [sys.executable, str(_LIB_PATH / "number_format.py")],
            capture_output=True,
            text=True,
            timeout=_TIMEOUT_SECONDS,
        )
        assert result.returncode == 1


# ---------------------------------------------------------------------------
# number_format.format_one_decimal and the shared one-decimal rounding rule
# ---------------------------------------------------------------------------


class TestFormatOneDecimal:
    @pytest.mark.parametrize(
        "value, expected",
        [
            (2, "2.0"),
            (2.0, "2.0"),
            (4.7, "4.7"),
            (41000, "41,000.0"),
            (41000.0, "41,000.0"),
            (1234567.8, "1,234,567.8"),
            (0, "0.0"),
            ("1250", "1,250.0"),
        ],
    )
    def test_exactly_one_decimal_with_thousands_separators(self, value, expected):
        assert nf.format_one_decimal(value) == expected

    @pytest.mark.parametrize("value", [None, "", "   "])
    def test_absent_value_renders_the_shared_placeholder(self, value):
        assert nf.format_one_decimal(value) == "--"
        assert nf.format_one_decimal(value) == nf.format_int(value)

    def test_non_numeric_string_falls_back_to_raw_value(self):
        assert nf.format_one_decimal("n/a") == "n/a"

    def test_cli_one_decimal_flag(self):
        result = subprocess.run(
            [sys.executable, str(_LIB_PATH / "number_format.py"), "--one-decimal", "41000"],
            capture_output=True,
            text=True,
            timeout=_TIMEOUT_SECONDS,
        )
        assert result.returncode == 0
        assert result.stdout == "41,000.0\n"


class TestRoundOneDecimal:
    @pytest.mark.parametrize(
        "value, expected",
        [
            (2.25, 2.3),  # half rounds away from zero, not to even
            (2.35, 2.4),
            (-2.25, -2.3),
            (4.66666, 4.7),
            (4.64, 4.6),
            (2, 2.0),
            (41000, 41000.0),
            (0.05, 0.1),
        ],
    )
    def test_rounds_half_away_from_zero_on_the_decimal_digits(self, value, expected):
        assert core.round_one_decimal(value) == expected

    def test_absent_average_passes_through(self):
        assert core.round_one_decimal(None) is None

    def test_rule_differs_from_builtin_half_to_even_where_it_matters(self):
        # The built-in rounds 2.25 to 2.2; the shared rule prints what a
        # person rounding by hand writes.
        assert f"{2.25:.1f}" == "2.2"
        assert nf.format_one_decimal(core.round_one_decimal(2.25)) == "2.3"

    def test_cli_renderer_uses_the_shared_rule(self):
        assert am.round_one_decimal is core.round_one_decimal


# ---------------------------------------------------------------------------
# agent_metrics.total_tokens
# ---------------------------------------------------------------------------


class TestTotalTokens:
    def test_sums_all_four_fields(self):
        entry = {"input": 100, "output": 50, "cache_read": 25, "cache_write": 10}
        assert am.total_tokens(entry) == 185

    def test_none_entry_is_zero(self):
        assert am.total_tokens(None) == 0

    def test_missing_fields_default_to_zero(self):
        assert am.total_tokens({"input": 10}) == 10


# ---------------------------------------------------------------------------
# agent_metrics.compute_agent_averages -- the averaging arithmetic
# ---------------------------------------------------------------------------


def _rc(tasks_by_agent, tokens_by_agent, wall_by_agent=None):
    """Build a synthetic RC rollup dict.

    `wall_by_agent` is the per-RC "wall"."by_agent" block optionally
    present in metrics_aggregator.py's aggregate_rc() output
    (`{"<agent>": {"seconds": <num>, "task_count": <int>}}`). Omitting it
    (the default) produces a rollup shaped like one written BEFORE that
    field existed -- the absent-data / legacy-rollup case avg_wall_minutes
    must render as `None` for, never an exception. The RC-level
    "wall_time_minutes" field is deliberately never written here:
    compute_agent_averages() must not read it (that RC-shared figure is
    exactly the join bug this module fixes).
    """
    rc: dict = {
        "tasks": {"by_agent": tasks_by_agent},
        "tokens": {"by_agent": tokens_by_agent},
    }
    if wall_by_agent is not None:
        rc["wall"] = {"by_agent": wall_by_agent}
    return rc


class TestComputeAgentAverages:
    def test_averaging_arithmetic_across_two_rcs(self):
        rollups = [
            _rc(
                {"coder": 2},
                {"coder": {"input": 1000, "output": 500, "cache_read": 0, "cache_write": 0}},
                wall_by_agent={"coder": {"seconds": 3000, "task_count": 2}},
            ),
            _rc(
                {"coder": 4},
                {"coder": {"input": 3000, "output": 500, "cache_read": 0, "cache_write": 0}},
                wall_by_agent={"coder": {"seconds": 900, "task_count": 4}},
            ),
        ]
        result = am.compute_agent_averages(rollups)
        assert result["coder"]["rc_count"] == 2
        assert result["coder"]["avg_tasks"] == pytest.approx(3.0)  # (2+4)/2 -- per RC
        assert result["coder"]["avg_tokens"] == pytest.approx(2500.0)  # (1500+3500)/2 -- per RC
        # avg_wall_minutes pools seconds and task_count across BOTH RCs
        # first, then divides -- (3000+900) seconds / (2+4) tasks / 60 --
        # never an average of each RC's own per-RC average.
        assert result["coder"]["avg_wall_minutes"] == pytest.approx((3000 + 900) / (2 + 4) / 60)

    def test_zero_invocations_agent_is_absent_never_a_zero_or_division_error(self):
        # "writer" never appears in any RC's tasks.by_agent in this window.
        rollups = [
            _rc(
                {"coder": 1},
                {"coder": {"input": 100, "output": 0, "cache_read": 0, "cache_write": 0}},
                wall_by_agent={"coder": {"seconds": 1800, "task_count": 1}},
            ),
        ]
        result = am.compute_agent_averages(rollups)
        assert "writer" not in result
        assert "coder" in result

    def test_agent_with_explicit_zero_task_count_does_not_count_as_an_invocation(self):
        rollups = [
            _rc({"coder": 0}, {}),
        ]
        result = am.compute_agent_averages(rollups)
        assert result == {}

    def test_wall_entry_for_a_non_invoked_agent_never_manufactures_a_row(self):
        # "coder" has a wall.by_agent entry but zero tasks in tasks.by_agent
        # in this RC (and no other RC in the window) -- the result is built
        # from the invocation set (tasks.by_agent), not from wall data, so
        # coder must stay absent rather than appear with only a wall figure.
        rollups = [
            _rc({"coder": 0}, {}, wall_by_agent={"coder": {"seconds": 1800, "task_count": 1}}),
        ]
        result = am.compute_agent_averages(rollups)
        assert result == {}

    def test_empty_window_produces_empty_result_without_error(self):
        assert am.compute_agent_averages([]) == {}

    def test_rc_lacking_a_wall_entry_for_the_agent_excludes_that_rc_from_wall_average_only(self):
        # coder is invoked in both RCs, but only the second carries a
        # wall.by_agent entry for coder. avg_wall must be derived from just
        # that one RC's seconds/task_count while avg_tokens/avg_tasks still
        # average over both invocation RCs.
        rollups = [
            _rc(
                {"coder": 1},
                {"coder": {"input": 100, "output": 0, "cache_read": 0, "cache_write": 0}},
                # no wall_by_agent -- this RC predates per-task capture
            ),
            _rc(
                {"coder": 3},
                {"coder": {"input": 300, "output": 0, "cache_read": 0, "cache_write": 0}},
                wall_by_agent={"coder": {"seconds": 2400, "task_count": 3}},
            ),
        ]
        result = am.compute_agent_averages(rollups)
        assert result["coder"]["rc_count"] == 2
        assert result["coder"]["avg_tasks"] == pytest.approx(2.0)  # (1+3)/2
        assert result["coder"]["avg_tokens"] == pytest.approx(200.0)  # (100+300)/2
        assert result["coder"]["avg_wall_minutes"] == pytest.approx(2400 / 3 / 60)  # only the second RC

    def test_all_invocation_rcs_missing_wall_data_renders_none(self):
        # Both RCs predate the "wall"."by_agent" field entirely -- the
        # legacy-rollup / absent-data contract: the wall column must
        # render the placeholder, never a wrong number and never an
        # exception.
        rollups = [
            _rc({"coder": 1}, {"coder": {"input": 100, "output": 0, "cache_read": 0, "cache_write": 0}}),
            _rc({"coder": 2}, {"coder": {"input": 200, "output": 0, "cache_read": 0, "cache_write": 0}}),
        ]
        result = am.compute_agent_averages(rollups)
        assert result["coder"]["avg_wall_minutes"] is None
        assert result["coder"]["avg_tasks"] == pytest.approx(1.5)

    def test_wall_entry_with_non_numeric_seconds_is_ignored(self):
        rollups = [
            _rc(
                {"coder": 2},
                {"coder": {"input": 100, "output": 0, "cache_read": 0, "cache_write": 0}},
                wall_by_agent={"coder": {"seconds": "not-a-number", "task_count": 2}},
            ),
        ]
        result = am.compute_agent_averages(rollups)
        assert result["coder"]["avg_wall_minutes"] is None

    def test_wall_entry_with_zero_task_count_is_ignored_not_a_division_by_zero(self):
        rollups = [
            _rc(
                {"coder": 2},
                {"coder": {"input": 100, "output": 0, "cache_read": 0, "cache_write": 0}},
                wall_by_agent={"coder": {"seconds": 500, "task_count": 0}},
            ),
        ]
        result = am.compute_agent_averages(rollups)
        assert result["coder"]["avg_wall_minutes"] is None

    def test_wall_entry_with_bool_task_count_is_ignored(self):
        # bool is an int subclass in Python; a stray `True`/`False` must
        # never silently count as 1/0 task -- mirrors metrics_aggregator.py's
        # own _extract_elapsed_seconds() guard against the same class of bug.
        rollups = [
            _rc(
                {"coder": 1},
                {"coder": {"input": 100, "output": 0, "cache_read": 0, "cache_write": 0}},
                wall_by_agent={"coder": {"seconds": 60, "task_count": True}},
            ),
        ]
        result = am.compute_agent_averages(rollups)
        assert result["coder"]["avg_wall_minutes"] is None


# ---------------------------------------------------------------------------
# agent_metrics.load_rc_window
# ---------------------------------------------------------------------------


class TestLoadRcWindow:
    def _write_rc(self, rc_dir: pathlib.Path, version: str, content: dict | None = None) -> None:
        rc_dir.mkdir(parents=True, exist_ok=True)
        payload = (
            content
            if content is not None
            else {"rc": version, "outcome": "shipped", "tasks": {"by_agent": {}}, "tokens": {"by_agent": {}}}
        )
        (rc_dir / f"{version}.json").write_text(json.dumps(payload), encoding="utf-8")

    def test_missing_directory_returns_empty_list(self, tmp_path):
        assert am.load_rc_window(tmp_path / "nonexistent", window=10) == []

    def test_window_limits_to_newest_n_by_version(self, tmp_path):
        rc_dir = tmp_path / "rc"
        for v in ["v0.1.0", "v0.2.0", "v0.3.0", "v0.4.0"]:
            self._write_rc(rc_dir, v)
        rollups = am.load_rc_window(rc_dir, window=2)
        versions = sorted(r["rc"] for r in rollups)
        assert versions == ["v0.3.0", "v0.4.0"]

    def test_malformed_file_is_skipped_and_does_not_consume_a_window_slot(self, tmp_path, capsys):
        rc_dir = tmp_path / "rc"
        rc_dir.mkdir(parents=True)
        (rc_dir / "v0.1.0.json").write_text("{not valid json", encoding="utf-8")
        self._write_rc(rc_dir, "v0.2.0")
        rollups = am.load_rc_window(rc_dir, window=5)
        assert len(rollups) == 1
        assert rollups[0]["rc"] == "v0.2.0"
        assert "malformed" in capsys.readouterr().err

    def test_non_object_json_is_skipped(self, tmp_path):
        rc_dir = tmp_path / "rc"
        rc_dir.mkdir(parents=True)
        (rc_dir / "v0.1.0.json").write_text("[1, 2, 3]", encoding="utf-8")
        assert am.load_rc_window(rc_dir, window=5) == []


# ---------------------------------------------------------------------------
# Shipped-only span selection and per-agent totals
# (pgai_agent_kanban.lib.agent_metrics, seeded through the shared
# tests/fixtures/rc_rollup_history.py builder)
# ---------------------------------------------------------------------------


def _cm_only(tasks: int) -> dict:
    return {"cm": AgentLoad(tasks=tasks, input=100 * tasks, output=10 * tasks)}


def _five_shipped_one_cancelled(rc_dir: pathlib.Path) -> list[RcSeed]:
    """Five shipped rollups with cm: 2 tasks and one cancelled rollup with
    cm: 7 tasks, the cancelled one in the middle of the newest-10 range."""
    seeds = [
        RcSeed("v1.0.0", "shipped", _cm_only(2)),
        RcSeed("v1.1.0", "shipped", _cm_only(2)),
        RcSeed("v1.2.0", "cancelled", _cm_only(7)),
        RcSeed("v1.3.0", "shipped", _cm_only(2)),
        RcSeed("v1.4.0", "shipped", _cm_only(2)),
        RcSeed("v1.5.0", "shipped", _cm_only(2)),
    ]
    write_rollups(rc_dir, seeds)
    return seeds


class TestShippedSpanSelection:
    def test_cancelled_rollup_in_range_is_excluded_from_every_cm_value_and_counted(self, tmp_path):
        rc_dir = tmp_path / "rc"
        _five_shipped_one_cancelled(rc_dir)

        selection = core.select_rc_span(rc_dir, core.RcSpan.last(10))
        cm = core.compute_agent_averages(selection.rollups)["cm"]

        assert selection.excluded_count == 1
        assert selection.shipped_count == 5
        assert cm["avg_tasks"] == 2.0
        assert cm["rc_count"] == 5
        assert cm["total_tasks"] == 10

    def test_removing_the_cancelled_rollup_changes_no_agent_value(self, tmp_path):
        rc_dir = tmp_path / "rc"
        _five_shipped_one_cancelled(rc_dir)
        before = core.select_rc_span(rc_dir, core.RcSpan.last(10))

        (rc_dir / "v1.2.0.json").unlink()
        after = core.select_rc_span(rc_dir, core.RcSpan.last(10))

        assert core.compute_agent_averages(after.rollups) == core.compute_agent_averages(before.rollups)
        assert after.excluded_count == 0
        assert after.shipped_count == 5

    def test_non_shipped_rollups_consume_no_window_slot(self, tmp_path):
        rc_dir = tmp_path / "rc"
        # 14 rollups oldest-first; the two cancelled ones are among the
        # newest by version (indices 11 and 13).
        seeds = build_rc_history(rc_dir, 14, cancelled={11, 13})

        selection = core.select_rc_span(rc_dir, core.RcSpan.last(10))

        shipped_newest_first = [s.version for s in reversed(seeds) if s.outcome == "shipped"]
        assert [r["rc"] for r in selection.rollups] == shipped_newest_first[:10]
        assert all(r["outcome"] == "shipped" for r in selection.rollups)
        assert selection.shipped_count == 10
        assert selection.excluded_count == 2

    def test_non_shipped_rollup_past_the_filled_window_is_not_counted(self, tmp_path):
        rc_dir = tmp_path / "rc"
        # oldest v0.9.0 is cancelled; the newest 3 shipped fill the window
        # before the scan reaches it.
        build_rc_history(rc_dir, 5, cancelled={0})
        selection = core.select_rc_span(rc_dir, core.RcSpan.last(3))
        assert selection.shipped_count == 3
        assert selection.excluded_count == 0

    @pytest.mark.parametrize(
        "outcome",
        ["cancelled", "failed", "in_progress", "unknown", "UNKNOWN", None, 1, ""],
    )
    def test_every_outcome_other_than_shipped_is_excluded(self, tmp_path, outcome):
        rc_dir = tmp_path / "rc"
        build_rc_history(rc_dir, 3, outcomes={1: outcome})
        selection = core.select_rc_span(rc_dir, core.RcSpan.all_shipped())
        assert selection.shipped_count == 2
        assert selection.excluded_count == 1
        assert "v0.9.1" not in [r["rc"] for r in selection.rollups]

    def test_shipped_outcome_tolerates_case_and_surrounding_whitespace(self):
        assert core.is_shipped({"outcome": " SHIPPED\n"})
        assert core.is_shipped({"outcome": "shipped"})
        assert not core.is_shipped({})

    def test_malformed_rollup_is_skipped_with_a_warning_and_is_not_counted_excluded(self, tmp_path, capsys):
        rc_dir = tmp_path / "rc"
        build_rc_history(rc_dir, 3)
        (rc_dir / "v9.0.0.json").write_text("{not valid json", encoding="utf-8")
        (rc_dir / "v9.0.1.json").write_text("[1, 2]", encoding="utf-8")

        selection = core.select_rc_span(rc_dir, core.RcSpan.last(10))

        assert selection.shipped_count == 3
        assert selection.excluded_count == 0
        err = capsys.readouterr().err
        assert "v9.0.0.json" in err and "v9.0.1.json" in err

    def test_missing_directory_is_an_empty_selection(self, tmp_path):
        selection = core.select_rc_span(tmp_path / "absent", core.RcSpan.all_shipped())
        assert selection.rollups == []
        assert selection.excluded_count == 0

    def test_load_rc_window_returns_only_the_newest_shipped_rollups(self, tmp_path):
        rc_dir = tmp_path / "rc"
        build_rc_history(rc_dir, 6, cancelled={5})
        rollups = core.load_rc_window(rc_dir, window=2)
        assert [r["rc"] for r in rollups] == ["v0.11.0", "v0.10.1"]

    def test_selection_reports_the_span_it_was_given(self, tmp_path):
        span = core.RcSpan.since_version("v0.10.0")
        assert core.select_rc_span(tmp_path, span).span == span


class TestFullHistorySpans:
    """A 40-rollup history, v0.9.0 .. v0.28.1, with cancelled rollups on
    both sides of v0.20.0."""

    _CANCELLED = {1, 15, 22, 38}

    @pytest.fixture
    def history(self, tmp_path):
        rc_dir = tmp_path / "rc"
        seeds = build_rc_history(rc_dir, 40, cancelled=self._CANCELLED)
        return rc_dir, seeds

    def test_all_shipped_span_returns_every_shipped_rollup(self, history):
        rc_dir, seeds = history
        selection = core.select_rc_span(rc_dir, core.RcSpan.all_shipped())
        expected = {s.version for s in seeds if s.outcome == "shipped"}
        assert {r["rc"] for r in selection.rollups} == expected
        assert selection.shipped_count == 36
        assert selection.excluded_count == 4

    def test_since_span_uses_semantic_version_order_not_string_order(self, history):
        rc_dir, seeds = history
        selection = core.select_rc_span(rc_dir, core.RcSpan.since_version("v0.20.0"))

        selected = {r["rc"] for r in selection.rollups}
        # Hand-listed from the series: v0.20.0 is index 22 (cancelled), so
        # the shipped versions at or above it are indices 23..39 minus 38.
        expected = {seeds[i].version for i in range(23, 40) if i != 38}
        assert selected == expected
        assert "v0.9.0" not in selected  # "v0.9.0" > "v0.20.0" as strings
        assert "v0.20.1" in selected
        assert selection.excluded_count == 2  # v0.20.0 and v0.28.0

    def test_single_digit_minor_bound_still_includes_every_double_digit_minor(self, history):
        rc_dir, seeds = history
        # "v0.28.1" < "v0.9.1" as strings; by semver every v0.1x/v0.2x
        # rollup is above the bound.
        selection = core.select_rc_span(rc_dir, core.RcSpan.since_version("v0.9.1"))
        expected = {s.version for s in seeds[1:] if s.outcome == "shipped"}
        assert {r["rc"] for r in selection.rollups} == expected
        assert selection.excluded_count == len(self._CANCELLED)  # v0.9.1 itself is cancelled

    def test_since_bound_accepts_a_version_without_the_v_prefix(self, history):
        rc_dir, _ = history
        with_prefix = core.select_rc_span(rc_dir, core.RcSpan.since_version("v0.20.0"))
        without_prefix = core.select_rc_span(rc_dir, core.RcSpan.since_version("0.20.0"))
        assert with_prefix.rollups == without_prefix.rollups

    def test_totals_equal_hand_sums_over_each_agents_invocation_rcs(self, history):
        rc_dir, seeds = history
        selection = core.select_rc_span(rc_dir, core.RcSpan.all_shipped())
        result = core.compute_agent_averages(selection.rollups)

        shipped = [s for s in seeds if s.outcome == "shipped"]
        for agent in ("cm", "coder", "writer"):
            loads = [s.agents[agent] for s in shipped if agent in s.agents and s.agents[agent].tasks > 0]
            hand_tokens = sum(ld.input + ld.output + ld.cache_read + ld.cache_write for ld in loads)
            hand_tasks = sum(ld.tasks for ld in loads)
            row = result[agent]
            assert row["rc_count"] == len(loads), agent
            assert row["total_tokens"] == hand_tokens, agent
            assert row["total_tasks"] == hand_tasks, agent
            assert row["avg_tokens"] * row["rc_count"] == pytest.approx(row["total_tokens"]), agent
            assert row["avg_tasks"] * row["rc_count"] == pytest.approx(row["total_tasks"]), agent

    def test_averages_are_unrounded_floats(self, history):
        rc_dir, _ = history
        selection = core.select_rc_span(rc_dir, core.RcSpan.all_shipped())
        coder = core.compute_agent_averages(selection.rollups)["coder"]
        assert isinstance(coder["avg_tasks"], float)
        assert coder["avg_tasks"] != round(coder["avg_tasks"])


def _bookend_rollup_dir(root: pathlib.Path, scripted: bool) -> pathlib.Path:
    """Build v1.0.0's metrics rollup with the real aggregator from its two CM bookends, agent-run
    (one call each) or scripted (open-rc run by the wake, release run then diagnosed), shipped per
    its per-RC record; return the project's metrics/rc directory."""
    project = root / "projects" / "proj"
    (project / "release-state").mkdir(parents=True)
    (project / "release-state" / "v1.0.0.json").write_text(
        json.dumps({"rc": "v1.0.0", "opened_at": "2026-05-17T08:00:00Z", "closed_at": "2026-05-17T09:00:00Z",
                    "outcome": "shipped"}),
        encoding="utf-8",
    )
    for name, writer in (("CM-001-open-rc", write_scripted_shape), ("CM-002-release", write_scripted_then_diagnosed_shape)):
        tokens_json = project / "tasks" / name / "artifacts" / "tokens.json"
        if scripted:
            writer(tokens_json, rc_version="v1.0.0", elapsed_seconds=120)
        else:
            write_dispatch_shape(tokens_json, [per_model_call()], agent="cm", rc_version="v1.0.0", elapsed_seconds=120)
        (project / "tasks" / name / "README.md").write_text(
            "# Task\n\n## Role\nCM\n\n## Release Version\nv1.0.0\n", encoding="utf-8"
        )
    metrics_aggregator.aggregate_rc("proj", "v1.0.0", kanban_root=root)
    return project / "metrics" / "rc"


class TestScriptedCmBookends:
    def test_scripted_bookends_count_as_cm_tasks_with_their_run_time_and_the_diagnosis_tokens(self, tmp_path):
        """A shipped RC whose CM bookends the wake scripted counts as the agent-run RC does in tasks
        and RCs (two tasks, one RC); its wall minutes are each task's own run time (the diagnosed
        release's run and its diagnosis call, 240 seconds) and its tokens the diagnosis call's alone."""
        rows = {}
        for scripted in (False, True):
            selection = core.select_rc_span(_bookend_rollup_dir(tmp_path / str(scripted), scripted), core.RcSpan.last(10))
            assert selection.shipped_count == 1
            rows[scripted] = core.compute_agent_averages(selection.rollups)["cm"]
        agent_run, scripted = rows[False], rows[True]
        diagnosis = per_model_call()
        diagnosis_tokens = sum(diagnosis[key] for key in ("input_tokens", "output_tokens",
                                                          "cache_creation_input_tokens", "cache_read_input_tokens"))

        for key in ("rc_count", "avg_tasks", "total_tasks"):
            assert scripted[key] == agent_run[key]
        assert (scripted["rc_count"], scripted["total_tasks"]) == (1, 2)
        assert agent_run["avg_wall_minutes"] == pytest.approx(120 / 60)
        assert scripted["avg_wall_minutes"] == pytest.approx((120 + 240) / 2 / 60)
        assert scripted["total_tokens"] == diagnosis_tokens == agent_run["total_tokens"] / 2


class TestSpanBoundValidation:
    @pytest.mark.parametrize("bad", ["notaversion", "v1.2", "v1.2.3.4", "", "vX.Y.Z", "v1.-2.0", None])
    def test_malformed_since_version_is_a_usage_error_not_an_empty_span(self, bad):
        with pytest.raises(ValueError, match="since"):
            core.RcSpan.since_version(bad)

    @pytest.mark.parametrize("bad", [0, -3, True, 2.5, "10"])
    def test_last_count_must_be_a_positive_integer(self, bad):
        with pytest.raises(ValueError, match="last"):
            core.RcSpan.last(bad)

    def test_unknown_span_kind_is_rejected(self):
        with pytest.raises(ValueError, match="unknown span kind"):
            core.RcSpan(kind="newest")


# ---------------------------------------------------------------------------
# End-to-end: team/scripts/dashboard/agent-metrics.sh via subprocess
# ---------------------------------------------------------------------------


def _write_rc_json(path: pathlib.Path, payload: dict) -> None:
    """Write a shipped RC rollup (outcome defaults to "shipped"; only
    shipped rollups enter the averaging span)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"outcome": "shipped", **payload}), encoding="utf-8")


def _clean_env(kanban_root: pathlib.Path) -> dict[str, str]:
    """A subprocess environment isolated from ambient project identity,
    pointed at the synthetic fixture kanban root, colorless and deterministic."""
    env = dict(os.environ)
    for key in (
        "PGAI_PROJECT_NAME",
        "PGAI_DEV_TREE_PATH",
        "PGAI_PROJECT_ROOT",
        "PGAI_AGENT_KANBAN_ROOT_PATH",
    ):
        env.pop(key, None)
    env["PGAI_AGENT_KANBAN_ROOT_PATH"] = str(kanban_root)
    env["NO_COLOR"] = "1"
    env["TERM"] = "dumb"
    return env


@pytest.fixture
def fixture_kanban_root(tmp_path: pathlib.Path) -> pathlib.Path:
    """A minimal kanban root with two registered projects:

    demo-project  -- two RC rollups: v0.1.0 carries a "wall"."by_agent"
                      block (the optional per-agent wall-time field) for both agents,
                      with DIFFERENT per-task figures for coder and
                      writer -- proving the two don't coincidentally
                      share a value the way the RC-level wall_time_minutes
                      join bug used to produce. v0.2.0 has no "wall" key
                      at all (a legacy rollup predating that field),
                      exercising the absent-data placeholder contract,
                      and also contributes a second invocation RC to
                      coder's avg_tokens/avg_tasks (but not avg_wall).
                      "writer" only appears in v0.1.0, exercising the
                      zero-invocation-elsewhere case.
    empty-project -- registered, but has no metrics/rc/ directory at all.
    """
    root = tmp_path / "kanban"
    root.mkdir()
    (root / "projects.cfg").write_text(
        "[project:demo-project]\npriority=1\nenabled=true\n\n" "[project:empty-project]\npriority=2\nenabled=true\n",
        encoding="utf-8",
    )

    rc_dir = root / "projects" / "demo-project" / "metrics" / "rc"
    _write_rc_json(
        rc_dir / "v0.1.0.json",
        {
            "rc": "v0.1.0",
            "wall_time_minutes": 30,
            "tasks": {"total": 3, "by_agent": {"coder": 2, "writer": 1}},
            "tokens": {
                "by_agent": {
                    "coder": {"input": 1000, "output": 500, "cache_read": 0, "cache_write": 0},
                    "writer": {"input": 2000, "output": 1000, "cache_read": 0, "cache_write": 0},
                }
            },
            "wall": {
                "by_agent": {
                    "coder": {"seconds": 1200, "task_count": 2},  # 10 min/task
                    "writer": {"seconds": 2700, "task_count": 1},  # 45 min/task
                }
            },
        },
    )
    _write_rc_json(
        rc_dir / "v0.2.0.json",
        {
            "rc": "v0.2.0",
            "wall_time_minutes": None,
            "tasks": {"total": 1, "by_agent": {"coder": 1}},
            "tokens": {
                "by_agent": {
                    "coder": {"input": 500, "output": 500, "cache_read": 0, "cache_write": 0},
                }
            },
            # No "wall" key -- a legacy rollup predating the per-agent wall-time field.
        },
    )

    (root / "projects" / "empty-project" / "metrics").mkdir(parents=True)

    return root


class TestAgentMetricsShEndToEnd:
    def test_golden_output_one_block_per_project_one_row_per_agent(self, fixture_kanban_root):
        result = subprocess.run(
            ["bash", str(_AGENT_METRICS_SH), "--kanban-root", str(fixture_kanban_root), "--no-color"],
            capture_output=True,
            text=True,
            timeout=_TIMEOUT_SECONDS,
            env=_clean_env(fixture_kanban_root),
        )
        assert result.returncode == 0, result.stderr

        # Hand-computed from the fixture: coder is invoked in v0.1.0 (2
        # tasks, 1,500 tokens, 1,200 s over 2 tasks) and v0.2.0 (1 task,
        # 1,000 tokens, no wall data) -> Avg Wall 10.0, Avg Tokens 1,250.0,
        # Avg Tasks 1.5, totals 2,500 / 3. writer only in v0.1.0 -> 45.0,
        # 3,000.0, 1.0, totals 3,000 / 1. Both rollups shipped.
        expected = (
            "=== Agent Metrics: demo-project (last 10 RCs) ===\n"
            "\n"
            "Agent         Avg Wall (min/task)  Avg Tokens (/RC)  Avg Tasks (/RC)   Total Tokens  Total Tasks\n"
            "coder                        10.0           1,250.0              1.5          2,500            3\n"
            "writer                       45.0           3,000.0              1.0          3,000            1\n"
            "window: 2 shipped RCs (0 cancelled excluded)\n"
            "\n"
            "=== Agent Metrics: empty-project (last 10 RCs) ===\n"
            "\n"
            "  (no metrics yet)\n"
            "\n"
            # Neither fixture project names a dev tree, so both code-graph rows read not built.
            "=== CODE GRAPH (last 10 RCs) ===\n"
            "\n"
            "demo-project  not built\n"
            "empty-project  not built\n"
            "\n"
        )
        assert result.stdout == expected
        # coder (10 min/task) and writer (45 min/task) are invoked in the
        # same set of RCs yet render DIFFERENT wall figures -- confirming
        # the reader no longer joins on the RC's own shared elapsed time
        # (which every agent touching that RC would report identically);
        # each is now that agent's own per-task mean.
        assert "coder                        10.0" in result.stdout
        assert "writer                       45.0" in result.stdout

    def test_project_with_no_metrics_files_still_exits_zero_with_placeholder(self, fixture_kanban_root):
        result = subprocess.run(
            [
                "bash",
                str(_AGENT_METRICS_SH),
                "--kanban-root",
                str(fixture_kanban_root),
                "--project",
                "empty-project",
                "--no-color",
            ],
            capture_output=True,
            text=True,
            timeout=_TIMEOUT_SECONDS,
            env=_clean_env(fixture_kanban_root),
        )
        assert result.returncode == 0, result.stderr
        assert "(no metrics yet)" in result.stdout

    def test_window_flag_narrows_the_averaging_horizon(self, fixture_kanban_root):
        result = subprocess.run(
            [
                "bash",
                str(_AGENT_METRICS_SH),
                "--kanban-root",
                str(fixture_kanban_root),
                "--project",
                "demo-project",
                "--window",
                "1",
                "--no-color",
            ],
            capture_output=True,
            text=True,
            timeout=_TIMEOUT_SECONDS,
            env=_clean_env(fixture_kanban_root),
        )
        assert result.returncode == 0, result.stderr
        assert "last 1 RCs" in result.stdout
        # Only v0.2.0 (the newest) is in a window of 1: writer had zero
        # invocations in that single RC, so it must not appear at all, and
        # coder's wall time must render '--' (v0.2.0 has no "wall" key at
        # all -- a legacy rollup predating per-task wall-time capture).
        assert "writer" not in result.stdout
        assert (
            "coder                          --           1,000.0              1.0          1,000            1"
            in result.stdout
        )
        assert "window: 1 shipped RCs (0 cancelled excluded)" in result.stdout

    def test_help_flag_prints_usage_and_exits_zero(self):
        result = subprocess.run(
            ["bash", str(_AGENT_METRICS_SH), "--help"],
            capture_output=True,
            text=True,
            timeout=_TIMEOUT_SECONDS,
        )
        assert result.returncode == 0
        for flag in ("--all", "--since", "--last", "--window", "--project", "--kanban-root", "--no-color"):
            assert flag in result.stdout, flag
        assert "mutually exclusive" in result.stdout

    def test_every_averaged_column_header_states_its_own_denominator(self, fixture_kanban_root):
        # A bare "Avg Tasks" label used to carry no denominator at all --
        # readable as a window total rather than a per-RC mean. Every
        # averaged column now names its own denominator, and Avg Wall's
        # ("per task") must read differently from the other two's
        # ("per RC") since they are pooled over different data.
        result = subprocess.run(
            ["bash", str(_AGENT_METRICS_SH), "--kanban-root", str(fixture_kanban_root), "--no-color"],
            capture_output=True,
            text=True,
            timeout=_TIMEOUT_SECONDS,
            env=_clean_env(fixture_kanban_root),
        )
        assert result.returncode == 0, result.stderr
        assert "Avg Wall (min/task)" in result.stdout
        assert "Avg Tokens (/RC)" in result.stdout
        assert "Avg Tasks (/RC)" in result.stdout

    def test_agents_sharing_invocation_rcs_no_longer_share_a_coincidental_wall_value(self, fixture_kanban_root):
        # coder and writer are both invoked only in v0.1.0. A reader that
        # joins on the RC's own shared wall_time_minutes would print the
        # SAME figure for both instead of either agent's own per-task
        # time -- they must render DIFFERENT values.
        result = subprocess.run(
            ["bash", str(_AGENT_METRICS_SH), "--kanban-root", str(fixture_kanban_root), "--no-color"],
            capture_output=True,
            text=True,
            timeout=_TIMEOUT_SECONDS,
            env=_clean_env(fixture_kanban_root),
        )
        assert result.returncode == 0, result.stderr
        lines = {ln.split()[0]: ln for ln in result.stdout.splitlines() if ln.startswith(("coder", "writer"))}
        coder_wall = lines["coder"].split()[1]
        writer_wall = lines["writer"].split()[1]
        assert coder_wall != writer_wall
        assert coder_wall == "10.0"
        assert writer_wall == "45.0"

    def test_rejects_non_positive_window(self, fixture_kanban_root):
        result = subprocess.run(
            ["bash", str(_AGENT_METRICS_SH), "--kanban-root", str(fixture_kanban_root), "--window", "0"],
            capture_output=True,
            text=True,
            timeout=_TIMEOUT_SECONDS,
            env=_clean_env(fixture_kanban_root),
        )
        assert result.returncode == 1
        assert "--window" in result.stderr


# ---------------------------------------------------------------------------
# Agent names: normalised on read, merged into one row
# ---------------------------------------------------------------------------


class TestAgentNames:
    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            ("tester", "tester"),
            ("- agent: tester", "tester"),
            ("  * Agent:Coder  ", "coder"),
            ("+ agent : WRITER", "writer"),
            ("1. agent: pm", "pm"),
            ("-\tcm", "cm"),
            ("- agent: Reviewer", "reviewer"),
            ("agentsmith", "agentsmith"),
            ("- agent:", "unknown"),
            ("", "unknown"),
        ],
    )
    def test_a_name_loses_blanks_a_list_marker_and_an_agent_label_and_is_case_folded(self, raw, expected):
        assert core.normalise_agent_name(raw) == expected

    def test_entries_whose_names_normalise_alike_merge_and_the_rollup_read_is_left_unchanged(self):
        rollup = {
            "rc": "v1.0.0",
            "tasks": {"total": 3, "by_agent": {"tester": 1, "- agent: tester": 2}},
            "tokens": {
                "by_agent": {
                    "tester": {"input": 10, "output": 1, "by_model": {"m": {"input": 10}}},
                    "- agent: tester": {"input": 5, "cache_read": 7, "by_model": {"m": {"input": 5}}},
                }
            },
            "wall": {"by_agent": {"Tester": {"seconds": 60, "task_count": 1}}},
            "codegraph_queries": {"total": 4, "by_agent": {"- agent: tester": 4}},
        }
        before = json.loads(json.dumps(rollup))
        merged = core.normalise_rollup_agents(rollup)
        assert rollup == before
        assert merged["tasks"] == {"total": 3, "by_agent": {"tester": 3}}
        assert merged["tokens"]["by_agent"] == {
            "tester": {"input": 15, "output": 1, "cache_read": 7, "by_model": {"m": {"input": 15}}}
        }
        assert merged["wall"]["by_agent"] == {"tester": {"seconds": 60, "task_count": 1}}
        assert merged["codegraph_queries"]["by_agent"] == {"tester": 4}

    def test_a_block_with_no_by_agent_object_is_kept_as_it_is(self):
        rollup = {"tasks": {"total": 0}, "tokens": "not an object"}
        assert core.normalise_rollup_agents(rollup) == rollup

    def test_agent_metrics_sh_prints_one_row_for_a_role_recorded_under_two_spellings(self, tmp_path):
        def seed(rc_dir: pathlib.Path) -> None:
            _write_rc_json(
                rc_dir / "v1.0.0.json",
                {
                    "rc": "v1.0.0",
                    "tasks": {"by_agent": {"tester": 1, "- agent: tester": 1, "- agent: Reviewer": 1}},
                    "tokens": {
                        "by_agent": {
                            "tester": {"input": 1000, "output": 0, "cache_read": 0, "cache_write": 0},
                            "- agent: tester": {"input": 500, "output": 0, "cache_read": 0, "cache_write": 0},
                            "- agent: Reviewer": {"input": 10, "output": 0, "cache_read": 0, "cache_write": 0},
                        }
                    },
                },
            )

        result = _run_agent_metrics(_span_kanban_root(tmp_path, seed))
        assert result.returncode == 0, result.stderr
        assert "agent:" not in result.stdout
        rows = _rows(result.stdout)
        assert set(rows) == {"tester", "reviewer"}
        assert rows["tester"][3:] == ("1,500", "2")
        assert rows["reviewer"][3:] == ("10", "1")


# ---------------------------------------------------------------------------
# End-to-end: decimals, totals, footer and the span flags
# ---------------------------------------------------------------------------


def _span_kanban_root(tmp_path: pathlib.Path, rc_seeder) -> pathlib.Path:
    """A kanban root with one registered project, "p", whose rollups are
    written by `rc_seeder(rc_dir)`."""
    root = tmp_path / "kanban"
    root.mkdir()
    (root / "projects.cfg").write_text("[project:p]\npriority=1\nenabled=true\n", encoding="utf-8")
    rc_seeder(root / "projects" / "p" / "metrics" / "rc")
    return root


def _run_agent_metrics(kanban_root: pathlib.Path, *extra: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [
            "bash",
            str(_AGENT_METRICS_SH),
            "--project",
            "p",
            "--kanban-root",
            str(kanban_root),
            "--no-color",
            *extra,
        ],
        capture_output=True,
        text=True,
        timeout=_TIMEOUT_SECONDS,
        env=_clean_env(kanban_root),
    )


# A rendered agent row: name, three one-decimal averages (or '--'), two
# integer totals -- the row shape render_project_block() documents.
_ROW_RE = re.compile(r"^(\S+)\s+(--|[\d,]+\.\d)\s+(--|[\d,]+\.\d)\s+(--|[\d,]+\.\d)\s+([\d,]+)\s+([\d,]+)\s*$")
_FOOTER_RE = re.compile(r"^(window|all|since \S+): ([\d,]+) shipped RCs \(([\d,]+) cancelled excluded\)$")


def _rows(stdout: str) -> dict[str, tuple[str, ...]]:
    rows = {}
    for line in stdout.splitlines():
        m = _ROW_RE.match(line)
        if m and m.group(1) != "Agent":
            rows[m.group(1)] = m.groups()[1:]
    return rows


def _footer(stdout: str) -> tuple[str, int, int]:
    matches = [_FOOTER_RE.match(line) for line in stdout.splitlines()]
    found = [m for m in matches if m]
    assert len(found) == 1, stdout
    label, shipped, excluded = found[0].groups()
    return label, int(shipped.replace(",", "")), int(excluded.replace(",", ""))


class TestAgentMetricsDecimalsTotalsAndFooter:
    def test_cancelled_rc_in_range_changes_no_cm_figure_and_is_narrated(self, tmp_path):
        root = _span_kanban_root(tmp_path, _five_shipped_one_cancelled)
        result = _run_agent_metrics(root)
        assert result.returncode == 0, result.stderr

        # Five shipped RCs, cm: 2 tasks and 220 tokens each (100*2 input +
        # 10*2 output); the cancelled RC's 7 tasks enter nothing.
        expected = (
            "=== Agent Metrics: p (last 10 RCs) ===\n"
            "\n"
            "Agent         Avg Wall (min/task)  Avg Tokens (/RC)  Avg Tasks (/RC)   Total Tokens  Total Tasks\n"
            "cm                             --             220.0              2.0          1,100           10\n"
            "window: 5 shipped RCs (1 cancelled excluded)\n"
            "\n"
            "=== CODE GRAPH (last 10 RCs) ===\n"
            "\n"
            "p  not built\n"
            "\n"
        )
        assert result.stdout == expected

    def test_large_totals_and_averages_carry_thousands_separators(self, tmp_path):
        def seed(rc_dir):
            write_rollups(
                rc_dir,
                [
                    RcSeed("v1.0.0", "shipped", {"coder": AgentLoad(tasks=3, input=1_000_000, output=234_567)}),
                    RcSeed("v1.1.0", "shipped", {"coder": AgentLoad(tasks=4, input=2_000_000)}),
                ],
            )

        result = _run_agent_metrics(_span_kanban_root(tmp_path, seed))
        assert result.returncode == 0, result.stderr
        # tokens 1,234,567 + 2,000,000 = 3,234,567 over 2 RCs; tasks 7.
        assert _rows(result.stdout)["coder"] == ("--", "1,617,283.5", "3.5", "3,234,567", "7")

    def test_footer_prints_when_nothing_was_excluded(self, tmp_path):
        root = _span_kanban_root(tmp_path, lambda d: build_rc_history(d, 3))
        result = _run_agent_metrics(root)
        assert result.returncode == 0, result.stderr
        assert _footer(result.stdout) == ("window", 3, 0)

    def test_no_shipped_rc_renders_the_placeholder_and_counts_the_excluded(self, tmp_path):
        root = _span_kanban_root(tmp_path, lambda d: build_rc_history(d, 2, cancelled={0, 1}))
        result = _run_agent_metrics(root)
        assert result.returncode == 0, result.stderr
        assert "(no metrics yet)" in result.stdout
        assert _footer(result.stdout) == ("window", 0, 2)


class TestAgentMetricsSpanFlags:
    """A 40-rollup history, v0.9.0 .. v0.28.1, with cancelled rollups at
    indices 1, 15, 22 (v0.20.0) and 38. Every expected figure is summed
    here from the seeds' literal loads, not by calling the library."""

    _CANCELLED = {1, 15, 22, 38}

    @pytest.fixture
    def history(self, tmp_path):
        seeds_box = {}

        def seed(rc_dir):
            seeds_box["seeds"] = build_rc_history(rc_dir, 40, cancelled=self._CANCELLED)

        root = _span_kanban_root(tmp_path, seed)
        return root, seeds_box["seeds"]

    @staticmethod
    def _assert_rows_match_hand_sums(stdout: str, selected: list) -> None:
        rows = _rows(stdout)
        agents = sorted({a for s in selected for a, ld in s.agents.items() if ld.tasks > 0})
        assert sorted(rows) == agents
        for agent in agents:
            loads = [s.agents[agent] for s in selected if agent in s.agents and s.agents[agent].tasks > 0]
            hand_tokens = sum(ld.token_total for ld in loads)
            hand_tasks = sum(ld.tasks for ld in loads)
            wall_s = sum(ld.wall_seconds for ld in loads)
            wall_n = sum(ld.wall_task_count for ld in loads)
            wall, avg_tokens, avg_tasks, total_tokens, total_tasks = rows[agent]
            assert total_tokens == f"{hand_tokens:,}", agent
            assert total_tasks == f"{hand_tasks:,}", agent
            # One-decimal cells sit within half a tenth of the exact mean.
            assert abs(float(avg_tokens.replace(",", "")) - hand_tokens / len(loads)) <= 0.05 + 1e-9, agent
            assert abs(float(avg_tasks) - hand_tasks / len(loads)) <= 0.05 + 1e-9, agent
            assert abs(float(wall) - wall_s / wall_n / 60) <= 0.05 + 1e-9, agent

    def test_all_covers_every_shipped_rc(self, history):
        root, seeds = history
        result = _run_agent_metrics(root, "--all")
        assert result.returncode == 0, result.stderr
        assert "=== Agent Metrics: p (all shipped RCs) ===" in result.stdout
        assert _footer(result.stdout) == ("all", 36, 4)
        self._assert_rows_match_hand_sums(result.stdout, [s for s in seeds if s.outcome == "shipped"])

    def test_since_uses_semantic_version_order(self, history):
        root, seeds = history
        result = _run_agent_metrics(root, "--since", "v0.20.0")
        assert result.returncode == 0, result.stderr
        assert "=== Agent Metrics: p (shipped RCs since v0.20.0) ===" in result.stdout
        # Indices 22..39 are at or above v0.20.0; 22 and 38 are cancelled.
        selected = [seeds[i] for i in range(23, 40) if i != 38]
        assert _footer(result.stdout) == ("since v0.20.0", 16, 2)
        self._assert_rows_match_hand_sums(result.stdout, selected)

    def test_last_takes_the_newest_shipped_rcs(self, history):
        root, seeds = history
        result = _run_agent_metrics(root, "--last", "3")
        assert result.returncode == 0, result.stderr
        assert "=== Agent Metrics: p (last 3 RCs) ===" in result.stdout
        # Newest first: 39, 38 (cancelled, takes no slot), 37, 36.
        assert _footer(result.stdout) == ("window", 3, 1)
        self._assert_rows_match_hand_sums(result.stdout, [seeds[39], seeds[37], seeds[36]])

    def test_window_and_last_select_the_same_rows(self, history):
        root, _ = history
        by_window = _run_agent_metrics(root, "--window", "3")
        by_last = _run_agent_metrics(root, "--last", "3")
        assert by_window.returncode == 0 and by_last.returncode == 0
        assert by_window.stdout == by_last.stdout

    def test_default_is_the_newest_ten_shipped_rcs(self, history):
        root, seeds = history
        result = _run_agent_metrics(root)
        assert result.returncode == 0, result.stderr
        assert "=== Agent Metrics: p (last 10 RCs) ===" in result.stdout
        newest_shipped = [s for s in reversed(seeds) if s.outcome == "shipped"][:10]
        assert _footer(result.stdout) == ("window", 10, 1)
        self._assert_rows_match_hand_sums(result.stdout, newest_shipped)

    @pytest.mark.parametrize(
        "flags, named",
        [
            (["--all", "--last", "3"], "--all"),
            (["--window", "3", "--all"], "--window"),
            (["--since", "v0.20.0", "--last", "2"], "--since"),
            (["--last", "0"], "--last"),
            (["--last", "three"], "--last"),
            (["--last"], "--last"),
            (["--since", "notaversion"], "--since"),
            (["--since", "v1.2"], "--since"),
            (["--window", "0"], "--window"),
        ],
    )
    def test_invalid_span_flags_are_usage_errors(self, history, flags, named):
        root, _ = history
        result = _run_agent_metrics(root, *flags)
        assert result.returncode == 1
        assert result.stdout == ""
        assert result.stderr.startswith("ERROR: ")
        assert named in result.stderr

    @pytest.mark.parametrize(
        "flags, named",
        [
            (["--all", "--last", "3"], "--all"),
            (["--last", "0"], "--last"),
            (["--since", "notaversion"], "--since"),
            (["--window", "0"], "--window"),
        ],
    )
    def test_python_entry_point_rejects_the_same_flags_with_exit_1(self, history, flags, named):
        root, _ = history
        result = subprocess.run(
            [sys.executable, str(_LIB_PATH / "agent_metrics.py"), "--kanban-root", str(root), *flags],
            capture_output=True,
            text=True,
            timeout=_TIMEOUT_SECONDS,
        )
        assert result.returncode == 1
        assert result.stderr.startswith("ERROR: ")
        assert named in result.stderr

    def test_python_entry_point_renders_the_same_block_as_the_script(self, history):
        root, _ = history
        via_script = _run_agent_metrics(root, "--since", "v0.20.0")
        via_python = subprocess.run(
            [
                sys.executable,
                str(_LIB_PATH / "agent_metrics.py"),
                "--kanban-root",
                str(root),
                "--project",
                "p",
                "--since",
                "v0.20.0",
            ],
            capture_output=True,
            text=True,
            timeout=_TIMEOUT_SECONDS,
        )
        assert via_python.returncode == 0, via_python.stderr
        assert via_python.stdout == via_script.stdout


# ---------------------------------------------------------------------------
# Regression: show-metrics.sh and metrics.sh still produce their
# pre-conversion output after converging onto the shared formatter.
# ---------------------------------------------------------------------------


class TestExistingRenderersUnchangedAfterConvergingOnSharedFormatter:
    def test_show_metrics_per_agent_view_unchanged(self, fixture_kanban_root):
        result = subprocess.run(
            [
                "bash",
                str(_SHOW_METRICS_SH),
                "--kanban-root",
                str(fixture_kanban_root),
                "--project",
                "demo-project",
                "--per-agent",
                "--no-color",
            ],
            capture_output=True,
            text=True,
            timeout=_TIMEOUT_SECONDS,
            env=_clean_env(fixture_kanban_root),
        )
        assert result.returncode == 0, result.stderr
        assert "=== RC Metrics: demo-project — per-agent (v0.2.0) ===" in result.stdout
        # v0.2.0 is the newest RC; only coder appears in it.
        assert "coder               500        500            0             0" in result.stdout

    def test_show_metrics_history_csv_comma_formatting_unchanged(self, fixture_kanban_root, tmp_path):
        history_csv = fixture_kanban_root / "projects" / "demo-project" / "metrics" / "history.csv"
        history_csv.write_text(
            "rc,wall_time_minutes,input_tokens,output_tokens,cache_read_tokens,cache_write_tokens,tasks_total\n"
            "v0.1.0,,5644879,123456,0,0,10\n"
            "v0.2.0,,500,500,0,0,\n",
            encoding="utf-8",
        )
        result = subprocess.run(
            [
                "bash",
                str(_SHOW_METRICS_SH),
                "--kanban-root",
                str(fixture_kanban_root),
                "--project",
                "demo-project",
                "--no-color",
            ],
            capture_output=True,
            text=True,
            timeout=_TIMEOUT_SECONDS,
            env=_clean_env(fixture_kanban_root),
        )
        assert result.returncode == 0, result.stderr
        assert "5,644,879" in result.stdout
        assert "123,456" in result.stdout
        # tasks_total is blank for v0.2.0 -- must render the placeholder, not "0".
        lines = [l for l in result.stdout.splitlines() if l.startswith("v0.2.0")]
        assert lines and lines[0].rstrip().endswith("--")

    def test_metrics_sh_task_count_now_comma_formatted(self, fixture_kanban_root):
        day_dir = fixture_kanban_root / "projects" / "demo-project" / "metrics" / "day"
        day_dir.mkdir(parents=True, exist_ok=True)
        (fixture_kanban_root / "projects" / "demo-project" / "release-state.md").write_text(
            "## Active RC\nnone\n", encoding="utf-8"
        )
        import datetime

        today = datetime.datetime.now().strftime("%Y-%m-%d")
        (day_dir / f"{today}.json").write_text(
            json.dumps(
                {
                    "date": today,
                    "project": "demo-project",
                    "rcs_included": ["v0.1.0"],
                    "tokens": {"total": {"input": 1000, "output": 500, "cache_read": 0, "cache_write": 0}},
                    "tasks": {"total": 12345, "by_agent": {}},
                }
            ),
            encoding="utf-8",
        )
        result = subprocess.run(
            ["bash", str(_METRICS_SH), "--kanban-root", str(fixture_kanban_root), "--no-color"],
            capture_output=True,
            text=True,
            timeout=_TIMEOUT_SECONDS,
            env=_clean_env(fixture_kanban_root),
        )
        assert result.returncode == 0, result.stderr
        assert "Tasks:        12,345" in result.stdout


# ---------------------------------------------------------------------------
# Code-graph rows: one per registered project, read from the cache alone
# ---------------------------------------------------------------------------

_CODEGRAPH_FIXTURES = _REPO_ROOT / "team" / "tests" / "fixtures" / "codegraph"
_CODE_GRAPH_SH = _REPO_ROOT / "team" / "scripts" / "code-graph.sh"
# Registered in this priority order; the rows come back in it.
_GRAPH_PROJECTS = (("built", "pybash"), ("off", "main_uncovered"), ("fresh", "pybash"))


def _register(kanban: pathlib.Path, names: list[str]) -> None:
    sections = "".join(f"[project:{name}]\npriority = {i}\nenabled = true\n\n" for i, name in enumerate(names, 1))
    (kanban / "projects.cfg").write_text(sections, encoding="utf-8")


def _graph_project(kanban: pathlib.Path, trees: pathlib.Path, name: str, fixture: str, cfg: str = "") -> pathlib.Path:
    """A project directory whose [project] dev_tree_path is a fresh copy of *fixture*; returns the tree."""
    import shutil

    tree = trees / name
    shutil.copytree(_CODEGRAPH_FIXTURES / fixture, tree)
    project_dir = kanban / "projects" / name
    project_dir.mkdir(parents=True)
    (project_dir / "project.cfg").write_text(f"[project]\ndev_tree_path = {tree}\n{cfg}", encoding="utf-8")
    return tree


def _write_health(kanban: pathlib.Path, project: str, verdict: str, reason: str = "", checked_at: str = "") -> dict:
    """Store *project*'s health record as the health module writes it; returns the record."""
    import datetime

    from pgai_agent_kanban.codegraph import health

    moment = checked_at or (datetime.datetime.now(datetime.UTC) - datetime.timedelta(hours=3, minutes=10)).isoformat()
    record = health.HealthRecord(
        project=project,
        root="",
        verdict=verdict,
        failing_probe=reason.split(":", 1)[0] if reason and verdict == health.VERDICT_DEGRADED else None,
        reason=reason,
        probes=(),
        repairs=(),
        repair_allowed=True,
        cold_build_seconds=None,
        box_seconds=60,
        orphans_swept=0,
        checked_at=moment,
    ).to_dict()
    path = health.record_path(project, kanban_root=kanban)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    return record


@pytest.fixture
def graph_kanban(tmp_path, monkeypatch) -> pathlib.Path:
    """A sandbox root with three registered projects: one built, one whose build was unavailable, one never built.

    The built project's health record says healthy (checked 3h10m ago) and the unavailable one's not
    applicable; the never-built one has no record.
    """
    from pgai_agent_kanban.codegraph import builder

    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    kanban = tmp_path / "kanban"
    for name, fixture in _GRAPH_PROJECTS:
        _graph_project(kanban, tmp_path / "trees", name, fixture)
    _register(kanban, [name for name, _ in _GRAPH_PROJECTS])
    assert builder.cold_build("built", kanban_root=kanban).built
    assert not builder.cold_build("off", kanban_root=kanban).built
    _write_health(kanban, "built", "healthy")
    _write_health(kanban, "off", "not applicable", "the main language, haskell, is not covered")
    return kanban


def _status_json(kanban: pathlib.Path, project: str, tmp_path: pathlib.Path) -> dict:
    """What ``code-graph.sh --project <project> status --json`` prints in the sandbox root."""
    from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env

    extra = {
        "KANBAN_ROOT": str(kanban),
        "PGAI_AGENT_KANBAN_ROOT_PATH": str(kanban),
        "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp"),
        "GIT_CEILING_DIRECTORIES": str(tmp_path),
    }
    proc = subprocess.run(
        ["bash", str(_CODE_GRAPH_SH), "--project", project, "status", "--json"],
        capture_output=True,
        text=True,
        timeout=_TIMEOUT_SECONDS,
        env=build_scrubbed_env(home_dir=tmp_path / "home", extra_env=extra),
    )
    assert proc.returncode in (0, 3), proc.stderr
    return json.loads(proc.stdout)


def _rollup(rc_dir: pathlib.Path, version: str, queries: int | None, outcome: str = "shipped") -> None:
    payload: dict = {"outcome": outcome, "tasks": {"by_agent": {"coder": 1}}}
    if queries is not None:
        payload["codegraph_queries"] = {"total": queries, "by_subcommand": {"where": queries}}
    rc_dir.mkdir(parents=True, exist_ok=True)
    (rc_dir / f"{version}.json").write_text(json.dumps(payload), encoding="utf-8")


def _role_task(project_dir: pathlib.Path, name: str, version: str, role: str, runs: int) -> None:
    """A task folder of *project_dir* in RC *version* for *role*, with a tokens.json and *runs* where queries."""
    task = project_dir / "tasks" / name
    (task / "artifacts").mkdir(parents=True)
    tokens = {"model": "claude-sonnet-4-6", "input_tokens": 100, "output_tokens": 50, "invocations": 1}
    (task / "artifacts" / "tokens.json").write_text(json.dumps(tokens), encoding="utf-8")
    readme = f"# Task\n\n## Role\n{role.upper()}\n\n## Release Version\n{version}\n"
    (task / "README.md").write_text(readme, encoding="utf-8")
    if runs:
        record = json.dumps({"by_subcommand": {"where": runs}})
        (task / "artifacts" / "codegraph_queries.json").write_text(record, encoding="utf-8")


class TestCodeGraphRows:
    def test_three_projects_read_built_unavailable_and_not_built(self, graph_kanban, tmp_path):
        rows = core.code_graph_rows(graph_kanban, core.RcSpan.last(10))
        assert [row["project"] for row in rows] == ["built", "off", "fresh"]
        built, off, fresh = rows

        status = _status_json(graph_kanban, "built", tmp_path)
        assert built["state"] == status["state"] == "available"
        assert built["reason"] == status["state_reason"]
        for field in ("root", "rule", "files", "nodes", "edges", "coverage", "sizes", "updated_at", "commit"):
            assert built[field] == status[field], field
        assert built["nodes"] > 0 and built["edges"] > 0 and built["census_source"] == "graph"

        assert off["state"] == "unavailable" and off["rule"] == "main_language_uncovered"
        assert "the main language, haskell" in off["reason"]
        assert off["census_source"] == "last_build" and off["updated_at"]
        assert {entry["language"] for entry in off["sizes"]["languages"]} >= {"haskell"}
        assert off["coverage"]["line"] == "coverage: haskell 0% bash 100% python 100% (1 file not indexed)"
        assert (off["nodes"], off["edges"]) == (0, 0)

        assert fresh["state"] == core.CODE_GRAPH_NOT_BUILT == "not built"
        assert (fresh["coverage"], fresh["sizes"], fresh["updated_at"]) == (None, None, "")
        assert "no code graph has been built" in fresh["reason"]
        assert json.loads(json.dumps(rows)) == rows

    def test_the_graph_turned_off_before_any_build_reads_unavailable_with_no_census(self, tmp_path, monkeypatch):
        monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
        kanban = tmp_path / "kanban"
        _graph_project(kanban, tmp_path / "trees", "quiet", "pybash", "[codegraph]\nenabled = false\n")
        _register(kanban, ["quiet"])
        (row,) = core.code_graph_rows(kanban, core.RcSpan.all_shipped())
        assert (row["state"], row["rule"], row["census_source"]) == ("unavailable", "disabled", "none")
        assert "enabled = false" in row["reason"]
        assert (row["coverage"], row["sizes"]) == (None, None)

    def test_a_project_without_a_dev_tree_reads_not_built_with_the_reason(self, tmp_path):
        kanban = tmp_path / "kanban"
        (kanban / "projects" / "bare").mkdir(parents=True)
        _register(kanban, ["bare", "ghost"])
        bare, ghost = core.code_graph_rows(kanban, core.RcSpan.last(10))
        assert (bare["state"], ghost["state"]) == ("not built", "not built")
        assert "dev_tree_path" in bare["reason"]
        assert "has no directory" in ghost["reason"]
        assert bare["files"] == {"indexed": 0, "seen": 0} and bare["sizes"] is None

    def test_explicit_projects_are_read_in_the_order_given_and_no_registry_means_no_rows(self, graph_kanban, tmp_path):
        rows = core.code_graph_rows(graph_kanban, core.RcSpan.last(10), projects=["fresh", "built"])
        assert [row["project"] for row in rows] == ["fresh", "built"]
        assert core.code_graph_rows(tmp_path / "empty", core.RcSpan.last(10)) == []

    def test_the_query_total_sums_the_spans_shipped_rollups_per_project(self, graph_kanban):
        built_rc = graph_kanban / "projects" / "built" / "metrics" / "rc"
        for minor in range(1, 13):  # v0.1.0 .. v0.12.0 shipped, carrying 1 .. 12 queries
            _rollup(built_rc, f"v0.{minor}.0", minor)
        _rollup(built_rc, "v0.13.0", 1000, outcome="cancelled")
        _rollup(built_rc, "v0.14.0", None)  # shipped, no codegraph_queries field
        off_rc = graph_kanban / "projects" / "off" / "metrics" / "rc"
        _rollup(off_rc, "v1.0.0", None)
        _rollup(off_rc, "v1.1.0", 5)

        newest = {
            row["project"]: row["codegraph_queries"] for row in core.code_graph_rows(graph_kanban, core.RcSpan.last(10))
        }
        every = {
            row["project"]: row["codegraph_queries"]
            for row in core.code_graph_rows(graph_kanban, core.RcSpan.all_shipped())
        }

        # The newest 10 shipped: v0.14.0 (no field) and v0.12.0 .. v0.4.0; the cancelled v0.13.0 takes no slot.
        assert newest == {"built": sum(range(4, 13)), "off": 5, "fresh": 0}
        assert every == {"built": sum(range(1, 13)), "off": 5, "fresh": 0}
        selection = core.select_rc_span(built_rc, core.RcSpan.last(10))
        assert core.span_codegraph_queries(built_rc, core.RcSpan.last(10)) == sum(
            r.get("codegraph_queries", {}).get("total", 0) for r in selection.rollups
        )

    def test_each_row_carries_the_docs_object_its_recorded_status_reports(self, tmp_path, monkeypatch):
        from pgai_agent_kanban.codegraph import builder

        monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
        kanban = tmp_path / "kanban"
        trees = tmp_path / "trees"
        _graph_project(kanban, trees, "docs", "pydocs")
        _graph_project(kanban, trees, "nodocs", "pybash", "[codegraph]\ndoc_links = false\n")
        _graph_project(kanban, trees, "off", "main_uncovered")
        _graph_project(kanban, trees, "fresh", "pybash")
        (kanban / "projects" / "bare").mkdir(parents=True)
        _register(kanban, ["docs", "nodocs", "off", "fresh", "bare"])
        assert builder.cold_build("docs", kanban_root=kanban).built
        assert builder.cold_build("nodocs", kanban_root=kanban).built
        assert not builder.cold_build("off", kanban_root=kanban).built

        rows = {row["project"]: row for row in core.code_graph_rows(kanban, core.RcSpan.last(10))}

        indexed, switched_off = rows["docs"]["docs"], rows["nodocs"]["docs"]
        assert indexed == _status_json(kanban, "docs", tmp_path)["docs"]
        assert indexed["state"] == "indexed" and indexed["files"] > 0 and indexed["mentions"] > 0
        assert indexed["unresolved"] > 0
        assert switched_off == _status_json(kanban, "nodocs", tmp_path)["docs"]
        assert switched_off == {"state": "off", "reason": "", "files": 0, "skipped": 0, "mentions": 0, "unresolved": 0}
        for name in ("off", "fresh", "bare"):
            docs = rows[name]["docs"]
            assert docs["state"] == "not indexed" and docs["reason"], name
            assert (docs["files"], docs["skipped"], docs["mentions"], docs["unresolved"]) == (0, 0, 0, 0), name
        assert rows["off"]["docs"]["reason"] == "the code graph is unavailable"
        assert "no code graph has been built" in rows["fresh"]["docs"]["reason"]
        assert rows["bare"]["docs"]["reason"] == rows["bare"]["reason"]

    def test_queries_by_role_sums_each_roles_task_query_records_over_the_span(self, graph_kanban):
        import metrics_aggregator as ma

        project_dir = graph_kanban / "projects" / "built"
        # version -> outcome and its task folders' (role, where runs); writer counts none anywhere.
        seeds = {
            "v0.1.0": ("shipped", [("pm", 2), ("coder", 5), ("tester", 1), ("cm", 4)]),
            "v0.2.0": ("shipped", [("coder", 3), ("coder", 4), ("writer", 0)]),
            "v0.3.0": ("shipped", [("pm", 1), ("tester", 6)]),
            "v0.4.0": ("cancelled", [("coder", 100), ("tester", 100)]),
            "v0.5.0": ("shipped", [("tester", 2), ("pm", 0)]),
        }
        for version, (outcome, tasks) in seeds.items():
            for n, (role, runs) in enumerate(tasks, 1):
                _role_task(project_dir, f"{role.upper()}-20261101-{version[3]}{n:02d}-seed", version, role, runs)
            state = project_dir / "release-state" / f"{version}.json"
            state.parent.mkdir(parents=True, exist_ok=True)
            state.write_text(json.dumps({"outcome": outcome}), encoding="utf-8")
            ma.aggregate_rc("built", version, kanban_root=graph_kanban)
        rc_dir = project_dir / "metrics" / "rc"
        # A shipped rollup whose block has no per-agent split: its runs reach the total and no role.
        _rollup(rc_dir, "v0.0.9", 9)

        def hand(versions: list[str]) -> tuple[int, dict[str, int]]:
            by_role = dict.fromkeys(("pm", "coder", "writer", "tester"), 0)
            total = 0
            for version in versions:
                for role, runs in seeds[version][1]:
                    total += runs
                    if role in by_role:
                        by_role[role] += runs
            return total, by_role

        newest = {row["project"]: row for row in core.code_graph_rows(graph_kanban, core.RcSpan.last(2))}
        every = {row["project"]: row for row in core.code_graph_rows(graph_kanban, core.RcSpan.all_shipped())}

        total, by_role = hand(["v0.5.0", "v0.3.0"])
        assert newest["built"]["queries_by_role"] == by_role == {"pm": 1, "coder": 0, "writer": 0, "tester": 8}
        assert newest["built"]["codegraph_queries"] == total
        total, by_role = hand(["v0.5.0", "v0.3.0", "v0.2.0", "v0.1.0"])
        assert every["built"]["queries_by_role"] == by_role == {"pm": 3, "coder": 12, "writer": 0, "tester": 9}
        assert every["built"]["codegraph_queries"] == total + 9
        assert core.span_codegraph_queries_by_role(rc_dir, core.RcSpan.all_shipped()) == by_role
        for row in every.values():
            assert list(row["queries_by_role"]) == list(core.CODE_GRAPH_ROLES)
            assert all(type(value) is int for value in row["queries_by_role"].values())
        no_runs = dict.fromkeys(core.CODE_GRAPH_ROLES, 0)
        assert every["off"]["queries_by_role"] == every["fresh"]["queries_by_role"] == no_runs

    def test_each_rows_health_is_read_from_its_health_record_alone(self, graph_kanban):
        _write_health(graph_kanban, "fresh", "degraded", "built: no code graph has been built for /srv/fresh")
        rows = {row["project"]: row["health"] for row in core.code_graph_rows(graph_kanban, core.RcSpan.last(10))}
        assert rows == {
            "built": "healthy 3h ago",
            "off": "n/a",
            "fresh": "degraded (built: no code graph has been built for /srv/fresh)",
        }

    def test_a_project_without_a_record_or_a_dev_tree_reads_not_checked_and_a_malformed_record_too(self, tmp_path):
        kanban = tmp_path / "kanban"
        (kanban / "projects" / "bare" / "codegraph").mkdir(parents=True)
        (kanban / "projects" / "bare" / "codegraph" / "health.json").write_text("[not an object]", encoding="utf-8")
        _register(kanban, ["bare", "ghost", "lost"])
        _write_health(kanban, "lost", "degraded", "built: no checkout root was given")
        bare, ghost, lost = core.code_graph_rows(kanban, core.RcSpan.last(10))
        assert (bare["health"], ghost["health"]) == (core.CODE_GRAPH_NOT_CHECKED, "not checked")
        # A project the builder refuses still shows the record its last check wrote.
        assert (lost["state"], lost["health"]) == ("not built", "degraded (built: no checkout root was given)")

    @pytest.mark.parametrize(
        "record, label",
        [
            ({"verdict": "healthy", "checked_at": "2026-11-09T11:46:00+00:00"}, "healthy 14m ago"),
            ({"verdict": "repaired", "checked_at": "2026-11-09T09:00:00Z"}, "repaired 3h ago"),
            ({"verdict": "degraded", "reason": "current: the graph is at\n abc, HEAD def"}, None),
            ({"verdict": "degraded", "reason": ""}, "degraded"),
            ({"verdict": "not applicable", "reason": "[codegraph] enabled = false"}, "n/a"),
            ({"verdict": "build in progress", "checked_at": "2026-11-09T11:59:00Z"}, "build in progress"),
            ({"verdict": "healthy", "checked_at": "not a time"}, "healthy"),
            ({}, "not checked"),
            (None, "not checked"),
        ],
    )
    def test_health_label_ages_healthy_and_repaired_and_names_a_degraded_reason(self, record, label):
        expected = "degraded (current: the graph is at abc, HEAD def)" if label is None else label
        assert core.health_label(record, now="2026-11-09T12:00:00+00:00") == expected

    @pytest.mark.parametrize(
        "row, label",
        [
            ({"state": "available", "reason": "every source language is indexed"}, "available"),
            ({"state": "partial", "reason": "not indexed: ruby (1 file)"}, "partial"),
            ({"state": "unavailable", "reason": "build exceeded 60 s"}, "unavailable (build exceeded 60 s)"),
            ({"state": "not built", "reason": "no code graph has been built for /srv/x"}, "not built"),
        ],
    )
    def test_state_label_names_an_unavailable_rows_reason_only(self, row, label):
        assert core.state_label(row) == label

    def test_reading_the_rows_starts_no_git_process_and_lists_no_checkout_root(
        self, graph_kanban, tmp_path, monkeypatch
    ):
        from pgai_agent_kanban.codegraph import builder, query

        shim_dir = tmp_path / "shim"
        shim_dir.mkdir()
        record = tmp_path / "git-calls.log"
        shim = shim_dir / "git"
        shim.write_text(f'#!/bin/sh\necho "$@" >> "{record}"\nexit 1\n', encoding="utf-8")
        shim.chmod(0o755)
        monkeypatch.setenv("PATH", f"{shim_dir}{os.pathsep}{os.environ.get('PATH', '')}")
        listed: list[str] = []
        real_list_files, real_walk = builder.list_files, builder._walk

        def list_files(root):
            listed.append(f"list_files {root}")
            return real_list_files(root)

        def walk(root):
            listed.append(f"walk {root}")
            return real_walk(root)

        monkeypatch.setattr(builder, "list_files", list_files)
        monkeypatch.setattr(builder, "_walk", walk)

        # The shims catch a reader that does list a root: status() of a root with no graph walks it.
        query.status("fresh", kanban_root=graph_kanban)
        assert record.is_file() and listed, "the git and listing shims must see status() list the root"
        record.unlink()
        listed.clear()

        rows = core.code_graph_rows(graph_kanban, core.RcSpan.last(10))

        assert [row["state"] for row in rows] == ["available", "unavailable", "not built"]
        assert not record.exists(), f"reading the rows ran git: {record.read_text() if record.exists() else ''}"
        assert listed == [], f"reading the rows listed a checkout root: {listed}"


# ---------------------------------------------------------------------------
# The CODE GRAPH block under each agent-metrics pane's table
# ---------------------------------------------------------------------------

from pgai_agent_kanban.lib.metrics import agents  # noqa: E402

_ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")


def _pane(kanban: pathlib.Path, *span: str, env: dict[str, str] | None = None) -> str:
    """agent-metrics.sh's output for every registered project of *kanban* over *span*."""
    result = subprocess.run(
        ["bash", str(_AGENT_METRICS_SH), "--kanban-root", str(kanban), "--no-color", *span],
        capture_output=True,
        text=True,
        timeout=_TIMEOUT_SECONDS,
        env=env or _clean_env(kanban),
    )
    assert result.returncode == 0, result.stderr
    return result.stdout


def _code_graph_sections(lines: list[str]) -> dict[str, list[str]]:
    """The CODE GRAPH block's projects by name, each the project's lines: a stacked project's name line and its
    labelled rows, or a one-line project's line and any continuation lines of its state."""
    sections: dict[str, list[str]] = {}
    current: list[str] | None = None
    for line in lines[1:]:
        if line and not line.startswith(" "):
            current = sections.setdefault(line.split()[0], [])
            current.append(line)
        elif line and current is not None:
            current.append(line)
    return sections


def _labelled_row(section: list[str], label: str) -> list[str] | None:
    """The value lines of *section*'s row labelled *label* (what follows the label column), None when absent."""
    lead, pad = f"  {label:<10}", " " * 12
    for i, line in enumerate(section):
        if line.startswith(lead):
            rest = itertools.takewhile(lambda following: following.startswith(pad), section[i + 1 :])
            return [line[len(lead) :] for line in (line, *rest)]
    return None


def _split_pane(stdout: str) -> tuple[list[str], list[str], dict[str, list[str]]]:
    """(the agent tables' lines, the CODE GRAPH block's lines, the block's projects by name) of one pane."""
    lines = stdout.splitlines()
    start = next(i for i, line in enumerate(lines) if line.startswith("=== CODE GRAPH ("))
    table = [line for line in lines[:start] if _ROW_RE.match(line) or line.startswith("Agent ")]
    block = lines[start:]
    return table, block, _code_graph_sections(block)


def _seed_queries(kanban: pathlib.Path) -> None:
    """built: v0.1.0 .. v0.12.0 shipped with 1 .. 12 queries, a cancelled RC and one with no field; off: 5."""
    built_rc = kanban / "projects" / "built" / "metrics" / "rc"
    for minor in range(1, 13):
        _rollup(built_rc, f"v0.{minor}.0", minor)
    _rollup(built_rc, "v0.13.0", 1000, outcome="cancelled")
    _rollup(built_rc, "v0.14.0", None)
    _rollup(kanban / "projects" / "off" / "metrics" / "rc", "v1.1.0", 5)


#: A row with every field the block prints, and the block it prints at the agent table's width.
_FULL_ROW = {
    "project": "pgai-agent-kanban",
    "state": "available",
    "census_source": "graph",
    "files": {"indexed": 1_862, "seen": 1_862},
    "nodes": 61_924,
    "edges": 306_578,
    "coverage": {"languages": [{"language": "python", "pct": 100.0}, {"language": "bash", "pct": 100.0}]},
    "updated_at": "2026-11-09T11:00:00+00:00",
    "codegraph_queries": 147,
    "health": "healthy 38m ago",
    "docs": {"state": "indexed", "reason": "", "files": 316, "mentions": 16_079, "unresolved": 369},
    "queries_by_role": {"pm": 50, "coder": 93, "writer": 2, "tester": 2},
}
_FULL_BLOCK = [
    "=== CODE GRAPH (last 10 RCs) ===",
    "",
    "pgai-agent-kanban",
    "  graph     state       nodes    edges     files         refreshed",
    "            available   61,924   306,578   1,862/1,862   1h ago",
    "  coverage  python 100% · bash 100%",
    "  health    healthy, checked 38m ago",
    "  docs      files   mentions   unresolved",
    "            316     16,079     369",
    "  queries   total   pm   coder   writer   tester",
    "            147     50   93      2        2",
    "",
]
_NOW = "2026-11-09T12:00:00Z"


class TestCodeGraphBlock:
    @pytest.mark.parametrize(
        "span, header, built_queries",
        [
            # The newest 10 shipped: v0.14.0 (no field) and v0.12.0 .. v0.4.0; the cancelled RC takes no slot.
            ((), "last 10 RCs", sum(range(4, 13))),
            (("--all",), "all shipped RCs", sum(range(1, 13))),
        ],
    )
    def test_each_pane_prints_built_unavailable_and_not_built_projects_under_its_table(
        self, graph_kanban, tmp_path, span, header, built_queries
    ):
        _seed_queries(graph_kanban)
        status = _status_json(graph_kanban, "built", tmp_path)

        table, block, sections = _split_pane(_pane(graph_kanban, *span))

        assert block[0] == f"=== CODE GRAPH ({header}) ==="
        assert list(sections) == ["built", "off", "fresh"]
        built = sections["built"]
        assert built[0] == "built"
        graph = _labelled_row(built, "graph")
        assert graph[0].split() == ["state", "nodes", "edges", "files", "refreshed"]
        files = f"{nf.format_int(status['files']['indexed'])}/{nf.format_int(status['files']['seen'])}"
        figures = re.fullmatch(r"available\s+(\S+)\s+(\S+)\s+(\S+)\s+\d+[smhd] ago", graph[1])
        assert figures, graph
        assert figures.groups() == (nf.format_int(status["nodes"]), nf.format_int(status["edges"]), files)
        assert status["coverage"]["line"] == "coverage: python 100% bash 100%"
        assert _labelled_row(built, "coverage") == ["python 100% · bash 100%"]
        assert _labelled_row(built, "health") == ["healthy, checked 3h ago"]
        queries = _labelled_row(built, "queries")
        assert queries[0].split()[0] == "total" and queries[1].split()[0] == nf.format_int(built_queries), queries
        # The projects with no graph print their one-line forms; a not-applicable health adds nothing.
        assert len(sections["off"]) >= 1 and sections["off"][0].startswith("off  unavailable (the main lang")
        assert "health" not in " ".join(sections["off"])
        assert sections["fresh"] == ["fresh  not built"]
        widest = max(len(line) for line in table)
        assert max(len(line) for line in block) <= widest, "\n".join(block)
        assert "…" not in "\n".join(block)

    def test_the_pane_runs_no_git_and_writes_nothing(self, graph_kanban, tmp_path):
        shim_dir = tmp_path / "shim"
        shim_dir.mkdir()
        record = tmp_path / "git-calls.log"
        (shim_dir / "git").write_text(f'#!/bin/sh\necho "$@" >> "{record}"\nexit 1\n', encoding="utf-8")
        (shim_dir / "git").chmod(0o755)
        env = _clean_env(graph_kanban)
        env["PATH"] = f"{shim_dir}{os.pathsep}{env.get('PATH', '')}"
        before = {p: p.stat().st_mtime_ns for p in sorted(graph_kanban.rglob("*"))}

        _table, _block, sections = _split_pane(_pane(graph_kanban, env=env))

        assert sections["fresh"] == ["fresh  not built"]
        assert not record.exists(), f"the pane ran git: {record.read_text() if record.exists() else ''}"
        assert {p: p.stat().st_mtime_ns for p in sorted(graph_kanban.rglob("*"))} == before

    def test_the_projects_json_form_without_a_kanban_root_prints_no_block(self, graph_kanban, capsys):
        descriptors = [{"name": "built", "rc_dir": str(graph_kanban / "projects" / "built" / "metrics" / "rc")}]
        assert agents.main(["--projects-json", json.dumps(descriptors)]) == 0
        assert "CODE GRAPH" not in capsys.readouterr().out
        assert agents.main(["--projects-json", json.dumps(descriptors), "--kanban-root", str(graph_kanban)]) == 0
        assert "=== CODE GRAPH (last 10 RCs) ===" in capsys.readouterr().out

    @pytest.mark.parametrize(
        "updated_at, age",
        [
            ("2026-11-09T11:59:15+00:00", "45s ago"),
            ("2026-11-09T11:48:00Z", "12m ago"),
            ("2026-11-09T08:30:00+00:00", "3h ago"),
            ("2026-11-07T12:00:00+00:00", "2d ago"),
            ("2026-11-09T12:05:00+00:00", "0s ago"),
            ("", "--"),
            ("not a time", "--"),
        ],
    )
    def test_refresh_age_names_the_largest_whole_unit(self, updated_at, age):
        assert agents.refresh_age(updated_at, now="2026-11-09T12:00:00+00:00") == age

    def test_coverage_text_keeps_a_fraction_and_reads_dashes_without_languages(self):
        coverage = {"languages": [{"language": "python", "pct": 100.0}, {"language": "ruby", "pct": 66.6}]}
        assert agents.coverage_text(coverage) == "python 100% · ruby 66.6%"
        assert agents.coverage_text(None) == agents.coverage_text({"languages": []}) == "--"

    def test_a_row_with_every_field_prints_the_stacked_rows_uncut_at_the_table_width(self):
        colors = {"reset": "<r>", "bold": "<b>", "dim": "<d>", "cyan": "<c>"}
        span = core.RcSpan.last(10)

        plain = agents.render_code_graph_block([_FULL_ROW], span, {}, now=_NOW)
        colored = agents.render_code_graph_block([_FULL_ROW], span, colors, now=_NOW)

        assert plain == _FULL_BLOCK
        assert max(len(line) for line in plain) <= agents.TABLE_WIDTH
        assert [re.sub(r"<[rbdc]>", "", line) for line in colored] == plain
        assert colored[2] == "<b>pgai-agent-kanban<r>"
        assert agents.render_code_graph_block([], span, {}) == []

    @staticmethod
    def _long_rows() -> list[dict]:
        """A partial row with big figures, a dozen languages and a long degraded health, and an unavailable row
        with a long reason."""
        return [
            {
                "project": "long-project-name",
                "state": "partial",
                "census_source": "graph",
                "files": {"indexed": 12_345, "seen": 12_399},
                "nodes": 9_876_543,
                "edges": 12_345_678,
                "coverage": {"languages": [{"language": f"language{i}", "pct": 50.0} for i in range(12)]},
                "updated_at": "2026-11-09T11:00:00+00:00",
                "codegraph_queries": 1_234,
                "health": "degraded (current: " + "the graph is behind the checked-out commit " * 4 + ")",
            },
            {"project": "off", "state": "unavailable", "reason": "x" * 200, "census_source": "none"},
        ]

    def test_long_coverage_health_and_reasons_wrap_onto_continuation_lines_instead_of_being_cut(self):
        partial_row, off_row = self._long_rows()

        lines = agents.render_code_graph_block(self._long_rows(), core.RcSpan.last(10), {}, now=_NOW)

        assert max(len(line) for line in lines) <= agents.TABLE_WIDTH, "\n".join(lines)
        assert "…" not in "\n".join(lines)
        sections = _code_graph_sections(lines)
        partial = sections["long-project-name"]
        assert _labelled_row(partial, "graph")[1].split() == [
            "partial", "9,876,543", "12,345,678", "12,345/12,399", "1h", "ago"
        ]  # fmt: skip
        coverage = _labelled_row(partial, "coverage")
        assert len(coverage) > 1, coverage
        assert " · ".join(coverage).split(" · ") == [f"language{i} 50%" for i in range(12)]
        health = _labelled_row(partial, "health")
        assert len(health) > 1 and " ".join(health) == " ".join(partial_row["health"].split()), health
        # The reason wraps under the start of the state, every x kept.
        off = sections["off"]
        assert off[0].startswith("off  unavailable (x") and len(off) > 1, off
        assert all(line.startswith(" " * len("off  ")) for line in off[1:]), off
        assert "".join(line.strip() for line in off).count("x") == 200
        assert off[-1].endswith("x)")

    def test_projects_without_a_graph_print_one_line_each_and_a_telling_health_after_the_state(self):
        rows = [
            {"project": "docs", "state": "unavailable", "reason": "no python files", "census_source": "none",
             "health": "n/a"},
            {"project": "game", "state": "not built", "census_source": "none", "health": "not checked"},
            {"project": "lost", "state": "not built", "census_source": "none",
             "health": "degraded (built: no checkout root was given)"},
            _FULL_ROW,
            {"project": "bare", "state": "not built", "census_source": "none"},
        ]  # fmt: skip
        colors = {"reset": "<r>", "bold": "<b>", "dim": "<d>", "cyan": "<c>"}

        lines = agents.render_code_graph_block(rows, core.RcSpan.last(10), {}, now=_NOW)
        colored = agents.render_code_graph_block(rows, core.RcSpan.last(10), colors, now=_NOW)

        # One-line projects follow each other directly; a stacked project stands apart from its neighbours.
        assert lines[:5] == [
            "=== CODE GRAPH (last 10 RCs) ===",
            "",
            "docs  unavailable (no python files)",
            "game  not built",
            "lost  not built · health degraded (built: no checkout root was given)",
        ]
        assert lines[5:15] == _FULL_BLOCK[1:11]
        assert lines[15:] == ["", "bare  not built", ""]
        # A never-built project is dimmed; an unavailable one is not.
        assert "<d>game  not built<r>" in colored and "docs  unavailable (no python files)" in colored

    def test_a_reader_without_health_docs_or_role_totals_prints_only_the_rows_it_has(self):
        bare = {key: value for key, value in _FULL_ROW.items() if key not in ("health", "docs", "queries_by_role")}
        rows = [
            bare,
            {**_FULL_ROW, "project": "off", "docs": {"state": "off", "reason": "", "files": 0}},
            {**_FULL_ROW, "project": "none", "docs": {"state": "not indexed"}, "queries_by_role": {"tester": 41}},
            {**_FULL_ROW, "project": "more", "queries_by_role": {"cm": 4, "coder": 1_204}},
        ]

        sections = _code_graph_sections(agents.render_code_graph_block(rows, core.RcSpan.last(10), {}, now=_NOW))

        first = sections["pgai-agent-kanban"]
        assert _labelled_row(first, "health") is None and _labelled_row(first, "docs") is None
        assert _labelled_row(first, "queries") == ["total", "147"]
        assert _labelled_row(sections["off"], "docs") == ["off"]
        assert _labelled_row(sections["none"], "docs") == ["not indexed"]
        assert [line.split() for line in _labelled_row(sections["none"], "queries")] == [
            ["total", "pm", "coder", "writer", "tester"], ["147", "0", "0", "0", "41"]
        ]  # fmt: skip
        # A role the row names beyond the four it always names follows them.
        assert [line.split() for line in _labelled_row(sections["more"], "queries")] == [
            ["total", "pm", "coder", "writer", "tester", "cm"], ["147", "0", "1,204", "0", "0", "4"]
        ]  # fmt: skip

    def test_a_width_too_narrow_for_the_figures_cuts_every_line_to_it(self):
        lines = agents.render_code_graph_block(self._long_rows(), core.RcSpan.all_shipped(), {}, width=40, now=_NOW)
        assert max(len(line) for line in lines) <= 40, "\n".join(lines)
        graph = _labelled_row(_code_graph_sections(lines)["long-project-name"], "graph")
        assert all(line.endswith("…") for line in graph), graph

    @pytest.mark.parametrize(
        "span, versions", [(("--last", "2"), ["v0.3.0", "v0.2.0"]), (("--all",), ["v0.3.0", "v0.2.0", "v0.1.0"])]
    )
    def test_the_pane_prints_docs_and_role_totals_under_indexed_and_docs_off_projects_and_none_under_unavailable(
        self, tmp_path, monkeypatch, span, versions
    ):
        import metrics_aggregator as ma
        from pgai_agent_kanban.codegraph import builder

        monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
        kanban, trees = tmp_path / "kanban", tmp_path / "trees"
        _graph_project(kanban, trees, "docs", "pydocs")
        _graph_project(kanban, trees, "nodocs", "pybash", "[codegraph]\ndoc_links = false\n")
        _graph_project(kanban, trees, "off", "main_uncovered")
        _register(kanban, ["docs", "nodocs", "off"])
        assert builder.cold_build("docs", kanban_root=kanban).built
        assert builder.cold_build("nodocs", kanban_root=kanban).built
        assert not builder.cold_build("off", kanban_root=kanban).built
        # The docs project's task query records by RC: (role, where runs); a cancelled RC counts in no figure.
        seeds = {
            "v0.1.0": ("shipped", [("pm", 2), ("coder", 1_500), ("tester", 1), ("cm", 4)]),
            "v0.2.0": ("shipped", [("coder", 3), ("writer", 7), ("writer", 0)]),
            "v0.3.0": ("shipped", [("pm", 1), ("tester", 6), ("coder", 1_200)]),
            "v0.4.0": ("cancelled", [("coder", 100), ("tester", 100)]),
        }
        project_dir = kanban / "projects" / "docs"
        for version, (outcome, tasks) in seeds.items():
            for n, (role, runs) in enumerate(tasks, 1):
                _role_task(project_dir, f"{role.upper()}-20261101-{version[3]}{n:02d}-seed", version, role, runs)
            state = project_dir / "release-state" / f"{version}.json"
            state.parent.mkdir(parents=True, exist_ok=True)
            state.write_text(json.dumps({"outcome": outcome}), encoding="utf-8")
            ma.aggregate_rc("docs", version, kanban_root=kanban)
        by_role = dict.fromkeys(core.CODE_GRAPH_ROLES, 0)
        for version in versions:
            for role, runs in seeds[version][1]:
                if role in by_role:
                    by_role[role] += runs
        docs = _status_json(kanban, "docs", tmp_path)["docs"]
        assert docs["state"] == "indexed" and docs["files"] and docs["mentions"] and docs["unresolved"]

        _table, block, sections = _split_pane(_pane(kanban, *span))

        assert list(sections) == ["docs", "nodocs", "off"]
        assert [line.split() for line in _labelled_row(sections["docs"], "docs")] == [
            ["files", "mentions", "unresolved"],
            [nf.format_int(docs[key]) for key in ("files", "mentions", "unresolved")],
        ]
        queries = [line.split() for line in _labelled_row(sections["docs"], "queries")]
        assert queries[0][: 1 + len(core.CODE_GRAPH_ROLES)] == ["total", *core.CODE_GRAPH_ROLES], queries
        assert queries[1][1 : 1 + len(core.CODE_GRAPH_ROLES)] == [
            nf.format_int(by_role[role]) for role in core.CODE_GRAPH_ROLES
        ]
        assert by_role["coder"] > 999 and f"{by_role['coder']:,}" in queries[1], queries
        assert _labelled_row(sections["nodocs"], "docs") == ["off"]
        assert [line.split() for line in _labelled_row(sections["nodocs"], "queries")][1][1:5] == ["0"] * 4
        assert sections["off"][0].startswith("off  unavailable (") and _labelled_row(sections["off"], "docs") is None
        assert max(len(line) for line in block) <= agents.TABLE_WIDTH, "\n".join(block)
        assert "…" not in "\n".join(block)


# ---------------------------------------------------------------------------
# The metadata pane's size rows in each project block
# ---------------------------------------------------------------------------

_METADATA_SH = _DASHBOARD_DIR / "metadata.sh"
# A ``label:  value`` row of a project block: ``workflow:        release``, ``size:            not built``.
_LABEL_ROW_RE = re.compile(r"^([A-Za-z][A-Za-z ]*:)\s+(.*)$")


def _metadata_blocks(kanban: pathlib.Path, env: dict[str, str] | None = None) -> dict[str, list[str]]:
    """metadata.sh's project blocks over *kanban*: each project's rows, without the block's two-space indent."""
    result = subprocess.run(
        ["bash", str(_METADATA_SH), "--no-color"],
        capture_output=True,
        text=True,
        timeout=_TIMEOUT_SECONDS,
        env=env or _clean_env(kanban),
    )
    assert result.returncode == 0, result.stderr
    blocks: dict[str, list[str]] = {}
    current: list[str] | None = None
    for line in result.stdout.split("=== Registered projects ===", 1)[1].splitlines():
        if line and not line.startswith(" ") and not line.startswith("updated "):
            current = blocks.setdefault(line, [])
        elif current is not None and line.startswith("  "):
            current.append(line[2:])
    return blocks


def _label_rows(lines: list[str]) -> dict[str, str]:
    """The ``label:`` rows of a project block's *lines*, by label."""
    return {m.group(1): m.group(2) for m in map(_LABEL_ROW_RE.match, lines) if m}


def _size_rows(lines: list[str]) -> list[str]:
    """A project block's size rows: everything after its ``max patch:`` row."""
    return lines[next(i for i, line in enumerate(lines) if line.startswith("max patch:")) + 1 :]


class TestMetadataWorkflowLine:
    def test_a_project_cfg_without_workflow_type_shows_release_and_every_later_project_renders(self, tmp_path):
        kanban = tmp_path / "kanban"
        cfgs = {
            "bare": "[project]\nproject_name = bare\n",
            "doc": "[project]\nproject_name = doc\nworkflow_type = document\n",
            "rel": "[project]\nproject_name = rel\nworkflow_type = release\n",
        }
        for name, text in cfgs.items():
            (kanban / "projects" / name).mkdir(parents=True)
            (kanban / "projects" / name / "project.cfg").write_text(text, encoding="utf-8")
        _register(kanban, list(cfgs))

        blocks = {name: _label_rows(lines) for name, lines in _metadata_blocks(kanban).items()}

        assert list(blocks) == ["bare", "doc", "rel"]
        assert {name: block["workflow:"] for name, block in blocks.items()} == {
            "bare": "release",
            "doc": "document",
            "rel": "release",
        }
        rows = ["workflow:", "active RC:", "last released:", "max minor:", "max major:", "max patch:"]
        for block in blocks.values():
            assert list(block)[: len(rows)] == rows


def _table_cells(lines: list[str], label: str) -> list[list[str]]:
    """The cells of the size table labelled *label* in *lines*: its header and each row, split on the column gaps."""
    start = next(i for i, line in enumerate(lines) if line.startswith(f"{label} "))
    table = [lines[start]] + list(itertools.takewhile(lambda line: line.startswith(" " * 9), lines[start + 1 :]))
    return [re.split(r"\s{2,}", line[9:].strip()) for line in table]


class TestMetadataSizeLines:
    def test_each_project_block_ends_with_size_tables_equal_to_status_json(self, graph_kanban, tmp_path):
        built_status = _status_json(graph_kanban, "built", tmp_path)
        off_status = _status_json(graph_kanban, "off", tmp_path)

        blocks = _metadata_blocks(graph_kanban)

        assert list(blocks) == ["built", "off", "fresh"]
        built = _size_rows(blocks["built"])
        assert [line.split()[0] for line in built if not line.startswith(" ")] == ["code", "tests", "graph"]
        coverage = {entry["language"]: entry["pct"] for entry in built_status["coverage"]["languages"]}
        assert _table_cells(built, "code") == [["language", "lines", "files", "in graph"]] + [
            [e["language"], nf.format_int(e["code_lines"]), nf.format_int(e["files"]), f"{coverage[e['language']]:g}%"]
            for e in built_status["sizes"]["languages"]
        ]
        tests = built_status["sizes"]["tests"]
        assert _table_cells(built, "tests") == [
            ["lines", "files", "functions"], [nf.format_int(tests[key]) for key in ("lines", "files", "functions")]
        ]  # fmt: skip
        files = built_status["files"]
        graph = _table_cells(built, "graph")
        assert graph[0] == ["state", "nodes", "edges", "files", "refreshed"]
        assert graph[1][:4] == [
            "available",
            nf.format_int(built_status["nodes"]),
            nf.format_int(built_status["edges"]),
            f"{nf.format_int(files['indexed'])}/{nf.format_int(files['seen'])}",
        ]
        assert re.fullmatch(r"\d+[smhd] ago", graph[1][4]), graph
        # The unavailable project shows the census its last build recorded, then the state and its reason.
        off = _size_rows(blocks["off"])
        off_pct = {entry["language"]: f"{entry['pct']:g}%" for entry in off_status["coverage"]["languages"]}
        assert _table_cells(off, "code")[1:] == [
            [e["language"], nf.format_int(e["code_lines"]), nf.format_int(e["files"]), off_pct[e["language"]]]
            for e in off_status["sizes"]["languages"]
        ]
        assert off[-1] == f"graph    unavailable ({off_status['reason']})"
        assert _size_rows(blocks["fresh"]) == ["size:            not built"]
        assert _label_rows(blocks["fresh"])["size:"] == "not built"

    def test_the_size_lines_read_runs_no_git_and_writes_nothing(self, graph_kanban, tmp_path):
        shim_dir = tmp_path / "shim"
        shim_dir.mkdir()
        record = tmp_path / "git-calls.log"
        (shim_dir / "git").write_text(f'#!/bin/sh\necho "$@" >> "{record}"\nexit 1\n', encoding="utf-8")
        (shim_dir / "git").chmod(0o755)
        env = _clean_env(graph_kanban)
        env["PATH"] = f"{shim_dir}{os.pathsep}{env.get('PATH', '')}"
        env["PYTHONPATH"] = str(_REPO_ROOT / "team")
        before = {p: p.stat().st_mtime_ns for p in sorted(graph_kanban.rglob("*"))}

        result = subprocess.run(
            [sys.executable, "-m", "pgai_agent_kanban.lib.metrics", "size_lines", "--kanban-root", str(graph_kanban)]
            + ["fresh", "built", "off"],
            capture_output=True,
            text=True,
            timeout=_TIMEOUT_SECONDS,
            env=env,
        )

        assert result.returncode == 0, result.stderr
        records = [line.split("\t") for line in result.stdout.splitlines()]
        assert all(len(fields) == 2 for fields in records), result.stdout
        assert [(p, line.split()[0]) for p, line in records if not line.startswith(" ")] == [
            ("fresh", "size:"),
            ("built", "code"),
            ("built", "tests"),
            ("built", "graph"),
            ("off", "code"),
            ("off", "tests"),
            ("off", "graph"),
        ]
        assert not record.exists(), f"the size lines ran git: {record.read_text() if record.exists() else ''}"
        assert {p: p.stat().st_mtime_ns for p in sorted(graph_kanban.rglob("*"))} == before

    def test_two_languages_print_aligned_thousands_separated_tables_with_coverage_beside_each(self):
        row = {
            "state": "available",
            "census_source": "graph",
            "files": {"indexed": 1_862, "seen": 1_862},
            "nodes": 61_924,
            "edges": 306_578,
            "coverage": {"languages": [{"language": "python", "pct": 100.0}, {"language": "bash", "pct": 66.6}]},
            "sizes": {
                "languages": [
                    {"language": "python", "files": 1_441, "lines": 600_000, "code_lines": 512_354},
                    {"language": "bash", "files": 421, "lines": 80_000, "code_lines": 68_917},
                ],
                "tests": {"files": 1_126, "lines": 460_244, "functions": 14_279},
            },
            "updated_at": "2026-11-09T11:00:00Z",
        }

        assert agents.size_lines(row, now=_NOW) == [
            "code     language   lines     files   in graph",
            "         python     512,354   1,441    100%",
            "         bash        68,917     421   66.6%",
            "tests    lines     files   functions",
            "         460,244   1,126   14,279",
            "graph    state       nodes    edges     files         refreshed",
            "         available   61,924   306,578   1,862/1,862   1h ago",
        ]
        partial = agents.size_lines(dict(row, state="partial"), now=_NOW)
        assert partial[-1].split()[0] == "partial" and partial[-2].split()[0] == "graph"

    @pytest.mark.parametrize(
        "row, lines",
        [
            (
                {"state": "unavailable", "reason": "build exceeded 60 s", "census_source": "none", "sizes": None},
                ["graph    unavailable (build exceeded 60 s)"],
            ),
            (
                {"state": "not built", "reason": "no code graph has been built for /srv/x", "sizes": None},
                ["size:            not built"],
            ),
            (
                {
                    "state": "available",
                    "census_source": "graph",
                    "sizes": {"languages": [], "tests": {"files": 0, "lines": 0, "functions": 0}},
                    "files": {"indexed": 0, "seen": 0},
                    "coverage": {"languages": []},
                    "updated_at": "",
                },
                [
                    "code     no source files",
                    "tests    lines   files   functions",
                    "         0       0       0",
                    "graph    state       nodes   edges   files   refreshed",
                    "         available   0       0       0/0     --",
                ],
            ),
        ],
        ids=["unavailable-without-a-census-shows-the-graph-row-alone", "not-built", "empty-graph"],
    )
    def test_rows_without_figures_print_the_state_alone_or_size_not_built(self, row, lines):
        assert agents.size_lines(row) == lines

    def test_help_names_the_three_tables_and_not_built(self):
        result = subprocess.run(
            ["bash", str(_METADATA_SH), "--help"], capture_output=True, text=True, timeout=_TIMEOUT_SECONDS
        )
        assert result.returncode == 0, result.stderr
        for text in ("code     language", "tests    lines", "graph    state", "in graph", "size: not built"):
            assert text in result.stdout, text
        for text in ("unavailable (<reason>)", "partial"):
            assert text in result.stdout, text
