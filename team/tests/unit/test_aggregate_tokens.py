"""
test_aggregate_tokens.py
========================
Behavioral unit tests for team/pm-agent/aggregate_tokens.py.

Covers:
  - is_new_schema(): distinguish new-schema from legacy-schema token records.
  - is_captured(): detect uncaptured token records -- an old-shape
    captured: false, or a dispatch-shape file none of whose calls captured
    usage.
  - read_field_from_markdown(): extract a named section value from markdown text.
  - normalise_version(): ensure version strings start with 'v'.
  - compute_cost(): per-category cost calculation from pricing table (legacy schema);
    a codex record's cache reads, part of its input count, priced once, and a
    codex call's dispatches entry, compute_cost and both roll-ups agreeing on its cost.
  - CategoryCosts.total_cost_usd: property adds the four cost categories.
  - The shipped token_pricing.json prices every model kanban.cfg_example
    names as a value, shipped value or example, each entry naming a source
    and a date; a flat codex record for the shipped default is priced from it,
    and one for a model it does not list is named in the roll-ups'
    "unpriced_models".
  - all_rc_versions() / all_days(): helper extractors for --all mode.
  - build_rc_rollup(): per-RC roll-up JSON structure and token accumulation.
  - build_day_rollup(): per-day roll-up JSON structure and agent/model breakdowns.
  - model_usage_token_counts(): a per-model file's token counts, summed across
    its model_usage entries, in the RC task rows and both roll-ups' totals.
  - load_tokens_json(): graceful handling of absent and malformed tokens.json.
  - read_rc_version() / read_agent(): task metadata extractors.
  - scan_tasks(): task directory walk with schema detection and captured flag.
  - codegraph_queries: the RC and daily roll-ups total their tasks'
    artifacts/codegraph_queries.json counts, and carry no key when none counted.
  - Purged tasks: a rebuild carries the saved figures (and query counts) of
    a task the existing roll-up counted whose tokens.json is gone from the
    project -- a day roll-up's task_figures entry, an RC roll-up's tasks
    entry -- and recomputes every other task; a task that moved to another
    day is not carried.
  - load_pricing() / pricing_table_path(): the kanban-side pricing table, read
    from the aggregator's own tree in both the install and source layouts,
    never from a project's dev tree, through the resolver the cost report
    shares (pgai_agent_kanban.lib.token_pricing).
  - main(): a repeated --day rebuilds each named day in one run, and a
    rebuilt RC roll-up keeps the shipped_at its first build wrote.

Edge cases covered:
  - Empty input (no tasks, no records).
  - Malformed tokens.json (JSON parse error, wrong top-level type).
  - Missing tokens.json (task with no artifacts/tokens.json).
  - Uncaptured records (captured: false) excluded from token/cost totals.
  - A task whose calls ran on claude and codex, in either order: both
    roll-ups and the cost report for its day carry the summed cost and
    every model's tokens.
  - Dispatch-shape files (a dispatches list beside the totals, written by the
    real writer): one whose latest call failed after captured ones is counted
    from its top-level totals exactly as the same totals in the old shape,
    never adding the entries on top; one counts as uncaptured only when no
    call captured usage.
  - Legacy-schema records with zero cache fields.
  - New-schema records with model_usage block.
  - Mixed new + legacy records in a single rollup.
  - Version normalisation (with and without leading 'v').
  - Invalid day format in build_day_rollup (sys.exit path not tested directly;
    the parser logic is tested via ts_in_day helper indirectly via build_day_rollup).

All filesystem interactions use tmp_path, except reads of this checkout's own
team/scripts/lib/token_pricing.json and kanban.cfg_example.  No subprocess calls,
no live kanban tree.
No bare /tmp paths.

Test function names describe the behavior under test (roles/TESTER.md anti-pattern 6).
"""

from __future__ import annotations

import datetime
import json
import pathlib
import re
import sys

import pytest

from pgai_agent_kanban.lib.metrics.costs import cost_report
from pgai_agent_kanban.lib.provider_usage import SCRIPT_PROVIDER, parse_codex_jsonl
from pgai_agent_kanban.lib.token_capture import write_tokens_record
from tests.fixtures import metrics_cases
from tests.fixtures.tokens_json_shapes import (
    DEFAULT_NOW,
    FAILED_CALL,
    flat_call,
    old_shape,
    per_model_call,
    write_dispatch_shape,
    write_record,
    write_scripted_shape,
    write_scripted_then_diagnosed_shape,
)

# ---------------------------------------------------------------------------
# Import with installed-package / direct-checkout fallback
# ---------------------------------------------------------------------------
try:
    import pm_agent.aggregate_tokens as agg
    from pm_agent.aggregate_tokens import (
        is_new_schema,
        is_captured,
        read_field_from_markdown,
        normalise_version,
        compute_cost,
        CategoryCosts,
        all_rc_versions,
        all_days,
        build_rc_rollup,
        build_day_rollup,
        load_tokens_json,
        read_rc_version,
        read_agent,
        scan_tasks,
        _zero_agent_entry,
    )
except ImportError:
    sys.path.insert(0, str(pathlib.Path(__file__).parent.parent.parent / "pm-agent"))
    import aggregate_tokens as agg  # type: ignore[no-redef]
    from aggregate_tokens import (  # type: ignore[no-redef]
        is_new_schema,
        is_captured,
        read_field_from_markdown,
        normalise_version,
        compute_cost,
        CategoryCosts,
        all_rc_versions,
        all_days,
        build_rc_rollup,
        build_day_rollup,
        load_tokens_json,
        read_rc_version,
        read_agent,
        scan_tasks,
    )


# ---------------------------------------------------------------------------
# Helpers: build fixture data
# ---------------------------------------------------------------------------


def _make_tokens_dir(task_dir: pathlib.Path) -> pathlib.Path:
    """Ensure artifacts/ exists inside task_dir and return its path."""
    artifacts = task_dir / "artifacts"
    artifacts.mkdir(parents=True, exist_ok=True)
    return artifacts


def _write_tokens_json(task_dir: pathlib.Path, data: dict) -> pathlib.Path:
    """Write data as JSON to task_dir/artifacts/tokens.json and return the path."""
    artifacts = _make_tokens_dir(task_dir)
    p = artifacts / "tokens.json"
    p.write_text(json.dumps(data), encoding="utf-8")
    return p


def _write_readme(task_dir: pathlib.Path, release_version: str | None = None, role: str = "CODER") -> pathlib.Path:
    """Write a minimal README.md with an optional Release Version section."""
    lines = ["# Task: My Task\n\n"]
    lines.append(f"## Role\n{role}\n\n")
    if release_version is not None:
        lines.append(f"## Release Version\n{release_version}\n\n")
    p = task_dir / "README.md"
    p.write_text("".join(lines), encoding="utf-8")
    return p


def _minimal_legacy_token(
    model: str = "claude-sonnet-4-6",
    provider: str = "claude",
    agent: str = "coder",
    input_tokens: int = 100,
    output_tokens: int = 50,
    cache_creation_input_tokens: int = 0,
    cache_read_input_tokens: int = 0,
    invocations: int = 1,
    timestamp: str = "2026-05-17T03:24:46Z",
) -> dict:
    """Return a minimal legacy-schema tokens.json dict."""
    return {
        "model": model,
        "provider": provider,
        "agent": agent,
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "cache_creation_input_tokens": cache_creation_input_tokens,
        "cache_read_input_tokens": cache_read_input_tokens,
        "invocations": invocations,
        "elapsed_seconds": 60,
        "timestamp": timestamp,
    }


def _minimal_new_schema_token(
    agent: str = "coder",
    total_cost_usd: float = 0.027,
    invocations: int = 2,
    timestamp: str = "2026-05-17T03:24:46Z",
    model_name: str = "claude-opus-4-7",
    model_cost_usd: float = 0.026,
) -> dict:
    """Return a minimal new-schema tokens.json dict."""
    return {
        "provider": "claude",
        "agent": agent,
        "invocations": invocations,
        "elapsed_seconds": 90,
        "timestamp": timestamp,
        "total_cost_usd": total_cost_usd,
        "model_usage": {
            model_name: {
                "input_tokens": 12,
                "output_tokens": 14,
                "cache_creation_input_tokens": 0,
                "cache_read_input_tokens": 52366,
                "cost_usd": model_cost_usd,
            }
        },
    }


def _minimal_pricing() -> dict:
    """Return a minimal token_pricing.json dict for claude-sonnet-4-6."""
    return {
        "providers": {
            "claude": {
                "models": {
                    "claude-sonnet-4-6": {
                        "input_per_1m": 3.0,
                        "cache_creation_per_1m": 3.75,
                        "cache_read_per_1m": 0.30,
                        "output_per_1m": 15.0,
                    }
                }
            }
        }
    }


# ---------------------------------------------------------------------------
# is_new_schema()
# ---------------------------------------------------------------------------


def test_is_new_schema_returns_true_for_valid_new_schema_record() -> None:
    """is_new_schema returns True when total_cost_usd and model_usage are present."""
    tok = _minimal_new_schema_token()
    assert is_new_schema(tok) is True


def test_is_new_schema_returns_false_for_legacy_record() -> None:
    """is_new_schema returns False for a record with no total_cost_usd."""
    tok = _minimal_legacy_token()
    assert is_new_schema(tok) is False


def test_is_new_schema_returns_false_when_model_usage_is_empty_dict() -> None:
    """is_new_schema returns False when model_usage is present but empty."""
    tok = {"total_cost_usd": 0.01, "model_usage": {}}
    assert is_new_schema(tok) is False


def test_is_new_schema_returns_false_when_total_cost_is_missing() -> None:
    """is_new_schema returns False when total_cost_usd is absent."""
    tok = {"model_usage": {"some-model": {"cost_usd": 0.01}}}
    assert is_new_schema(tok) is False


def test_is_new_schema_returns_false_for_empty_dict() -> None:
    """is_new_schema returns False for an empty dict."""
    assert is_new_schema({}) is False


def test_is_scripted_names_only_the_record_of_a_scripted_run_with_no_call_since(tmp_path: pathlib.Path) -> None:
    """is_scripted is True for the record the wake's scripted run writes (provider script, its
    constant the writer's own), and False once a diagnosis call merged after it and for an
    agent-run record; scan_tasks reads the scripted record as the new schema."""
    from pgai_agent_kanban.cm import scripted_run
    from pgai_agent_kanban.metrics.task_tokens import is_scripted

    scripted = write_scripted_shape(tmp_path / "scripted" / "tokens.json")
    diagnosed = write_scripted_then_diagnosed_shape(tmp_path / "diagnosed" / "tokens.json")
    agent_run = write_dispatch_shape(tmp_path / "agent" / "tokens.json", [per_model_call()])

    assert SCRIPT_PROVIDER == scripted_run.SCRIPT_PROVIDER
    assert (is_scripted(scripted), is_scripted(diagnosed), is_scripted(agent_run)) == (True, False, False)
    assert (is_new_schema(scripted), is_new_schema(diagnosed)) == (False, True)
    [record] = _scan_one(tmp_path, "scan", lambda path: write_record(path, scripted))
    assert record["new_schema"] is True and record["captured"] is True


def test_is_new_schema_accepts_integer_zero_as_total_cost() -> None:
    """is_new_schema returns True when total_cost_usd is 0 (int) with non-empty model_usage."""
    tok = {"total_cost_usd": 0, "model_usage": {"model-x": {"cost_usd": 0}}}
    assert is_new_schema(tok) is True


# ---------------------------------------------------------------------------
# is_captured()
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "record, expected",
    [
        ({}, True),  # field absent -> default assumption
        ({"captured": True}, True),  # explicitly True
        ({"captured": False}, False),  # only explicit False means not captured
        ({"captured": 0}, True),  # falsy but not False
        ({"captured": None}, True),  # None is not explicitly False
        ({"captured": False, "total_cost_usd": 0.5}, False),  # old shape: explicit False whatever the totals
        # Dispatch shape: captured: false is the latest call's alone.
        ({"dispatches": [{"cost_source": "none"}]}, True),  # the latest call captured
        ({"captured": False, "dispatches": [{"cost_source": "cli"}, {"cost_source": "none"}]}, True),
        ({"captured": False, "dispatches": [{"cost_source": "session-record"}]}, True),  # recovered
        ({"captured": False, "dispatches": [{"cost_source": "none"}], "output_tokens": 5}, True),  # counts, no cost
        (
            {"captured": False, "dispatches": [{"cost_source": "none"}], "model_usage": {"m": {"output_tokens": 5}}},
            True,
        ),
        (
            {"captured": False, "dispatches": [{"cost_source": "none"}], "total_cost_usd": 0, "model_usage": {}},
            False,
        ),  # no call captured anything
        ({"captured": False, "dispatches": []}, False),
        ({"captured": False, "dispatches": ["not an entry"]}, False),
    ],
)
def test_is_captured(record: dict, expected: bool) -> None:
    """is_captured returns False for an explicit 'captured: false', unless the
    record is the dispatch shape and an earlier call captured usage."""
    assert is_captured(record) is expected


# ---------------------------------------------------------------------------
# read_field_from_markdown()
# ---------------------------------------------------------------------------


def test_read_field_from_markdown_extracts_simple_value() -> None:
    """read_field_from_markdown returns the first non-blank line after the heading."""
    text = "# Title\n\n## Release Version\nv0.23.22\n"
    assert read_field_from_markdown(text, "Release Version") == "v0.23.22"


def test_read_field_from_markdown_returns_none_for_missing_heading() -> None:
    """read_field_from_markdown returns None when the heading does not exist."""
    text = "## Other Section\nsome value\n"
    assert read_field_from_markdown(text, "Release Version") is None


def test_read_field_from_markdown_skips_blank_lines_after_heading() -> None:
    """read_field_from_markdown skips blank lines to find the value."""
    text = "## Role\n\n\nCODER\n"
    assert read_field_from_markdown(text, "Role") == "CODER"


def test_read_field_from_markdown_returns_none_when_no_value_follows() -> None:
    """read_field_from_markdown returns None when the heading has no body."""
    text = "## Release Version\n"
    assert read_field_from_markdown(text, "Release Version") is None


def test_read_field_from_markdown_never_reads_the_next_section_as_the_value() -> None:
    """read_field_from_markdown returns None for an empty section, not the next section's value."""
    # '## Another Heading' ends the empty section; its 'v0.1.0' is not the value.
    text = "## Release Version\n## Another Heading\nv0.1.0\n"
    result = read_field_from_markdown(text, "Release Version")
    assert result is None


def test_read_field_from_markdown_handles_empty_text() -> None:
    """read_field_from_markdown returns None for empty input."""
    assert read_field_from_markdown("", "Release Version") is None


# ---------------------------------------------------------------------------
# normalise_version()
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "raw, expected",
    [
        ("0.23.22", "v0.23.22"),  # prepends 'v' to a bare version number
        ("v0.23.22", "v0.23.22"),  # does not double-prefix
        ("  v0.1.0  ", "v0.1.0"),  # strips surrounding whitespace
        ("", ""),  # empty input stays empty
    ],
)
def test_normalise_version(raw: str, expected: str) -> None:
    """normalise_version normalizes a version string to a 'v'-prefixed, trimmed form."""
    assert normalise_version(raw) == expected


# ---------------------------------------------------------------------------
# CategoryCosts.total_cost_usd
# ---------------------------------------------------------------------------


def test_category_costs_total_sums_four_components() -> None:
    """CategoryCosts.total_cost_usd is the sum of all four cost components."""
    costs = CategoryCosts(
        input_cost_usd=0.003,
        cache_creation_cost_usd=0.001,
        cache_read_cost_usd=0.0005,
        output_cost_usd=0.015,
    )
    expected = 0.003 + 0.001 + 0.0005 + 0.015
    assert abs(costs.total_cost_usd - expected) < 1e-9


def test_category_costs_all_zeros_sums_to_zero() -> None:
    """CategoryCosts(0, 0, 0, 0).total_cost_usd is 0.0."""
    costs = CategoryCosts(0.0, 0.0, 0.0, 0.0)
    assert costs.total_cost_usd == 0.0


# ---------------------------------------------------------------------------
# compute_cost() — legacy schema cost computation
# ---------------------------------------------------------------------------


def test_compute_cost_returns_zero_when_pricing_is_empty() -> None:
    """compute_cost returns all-zero costs when pricing dict is empty."""
    tok = _minimal_legacy_token(input_tokens=1000, output_tokens=500)
    result = compute_cost({}, tok)
    assert result == CategoryCosts(0.0, 0.0, 0.0, 0.0)


def test_compute_cost_computes_input_tokens_correctly() -> None:
    """compute_cost correctly prices input tokens at the per-1M rate."""
    pricing = _minimal_pricing()
    # 1,000,000 input tokens at $3.00/1M => $3.00
    tok = _minimal_legacy_token(input_tokens=1_000_000, output_tokens=0)
    result = compute_cost(pricing, tok)
    assert abs(result.input_cost_usd - 3.0) < 1e-6


def test_compute_cost_computes_output_tokens_correctly() -> None:
    """compute_cost correctly prices output tokens at the per-1M rate."""
    pricing = _minimal_pricing()
    # 1,000,000 output tokens at $15.00/1M => $15.00
    tok = _minimal_legacy_token(input_tokens=0, output_tokens=1_000_000)
    result = compute_cost(pricing, tok)
    assert abs(result.output_cost_usd - 15.0) < 1e-6


def test_compute_cost_computes_cache_creation_tokens_correctly() -> None:
    """compute_cost correctly prices cache_creation tokens."""
    pricing = _minimal_pricing()
    # 1,000,000 cache_creation tokens at $3.75/1M => $3.75
    tok = _minimal_legacy_token(input_tokens=0, output_tokens=0, cache_creation_input_tokens=1_000_000)
    result = compute_cost(pricing, tok)
    assert abs(result.cache_creation_cost_usd - 3.75) < 1e-6


def test_compute_cost_computes_cache_read_tokens_correctly() -> None:
    """compute_cost correctly prices cache_read tokens."""
    pricing = _minimal_pricing()
    # 1,000,000 cache_read tokens at $0.30/1M => $0.30
    tok = _minimal_legacy_token(input_tokens=0, output_tokens=0, cache_read_input_tokens=1_000_000)
    result = compute_cost(pricing, tok)
    assert abs(result.cache_read_cost_usd - 0.30) < 1e-6


def test_compute_cost_returns_zero_for_unknown_model(capsys) -> None:
    """compute_cost returns all-zero costs and emits a warning for an unknown model."""
    # Reset the per-run model-warning set so this test is independent.
    import aggregate_tokens as _agg_mod  # direct import for internal state

    _agg_mod._MODEL_WARNED.clear()

    pricing = _minimal_pricing()
    tok = _minimal_legacy_token(model="unknown-model-xyz", input_tokens=1000)
    result = compute_cost(pricing, tok)
    assert result == CategoryCosts(0.0, 0.0, 0.0, 0.0)
    captured = capsys.readouterr()
    assert "WARNING" in captured.err


def test_compute_cost_handles_null_token_fields_as_zero() -> None:
    """compute_cost treats None/missing token count fields as 0."""
    pricing = _minimal_pricing()
    # Provide a record with None for token counts (edge case from shell capture)
    tok = {
        "model": "claude-sonnet-4-6",
        "provider": "claude",
        "input_tokens": None,
        "output_tokens": None,
        "cache_creation_input_tokens": None,
        "cache_read_input_tokens": None,
    }
    result = compute_cost(pricing, tok)
    assert result.total_cost_usd == 0.0


def test_compute_cost_prices_a_claude_records_input_and_cache_reads_in_full() -> None:
    """A claude record's input_tokens excludes its cache reads: both are priced in full."""
    tok = _minimal_legacy_token(input_tokens=1_000_000, output_tokens=0, cache_read_input_tokens=1_000_000)
    result = compute_cost(_minimal_pricing(), tok)
    assert result.input_cost_usd == pytest.approx(3.0)
    assert result.cache_read_cost_usd == pytest.approx(0.30)


_CODEX_MODEL = "gpt-5.3-codex"

#: A table pricing _CODEX_MODEL at $1.75 input, $0.175 cache read and $14.00 output per 1M.
_CODEX_PRICING = {
    "providers": {
        "codex": {
            "models": {
                _CODEX_MODEL: {
                    "input_per_1m": 1.75,
                    "cache_creation_per_1m": 0.0,
                    "cache_read_per_1m": 0.175,
                    "output_per_1m": 14.0,
                }
            }
        }
    }
}


@pytest.mark.parametrize(
    ("input_tokens", "input_cost"),
    [(100, 60 * 1.75 / 1e6), (30, 0.0), (40, 0.0)],
    ids=["cache-reads-inside-input", "cache-reads-above-input", "all-input-cached"],
)
def test_compute_cost_prices_a_codex_records_cache_reads_once(input_tokens: int, input_cost: float) -> None:
    """A codex record's input_tokens includes its 40 cache reads: only the rest is priced at the
    input rate, never below 0, and the cache reads at the cache-read rate."""
    tok = _minimal_legacy_token(
        model=_CODEX_MODEL,
        provider="codex",
        input_tokens=input_tokens,
        output_tokens=7,
        cache_read_input_tokens=40,
    )
    result = compute_cost(_CODEX_PRICING, tok)
    assert result.input_cost_usd == pytest.approx(input_cost)
    assert result.cache_read_cost_usd == pytest.approx(40 * 0.175 / 1e6)
    assert result.output_cost_usd == pytest.approx(7 * 14.0 / 1e6)


@pytest.mark.parametrize("count, expected_lines", [(0, 0), (2, 1)])
def test_table_priced_warning_counts_the_files_and_names_the_price_table(capsys, count, expected_lines) -> None:
    """The run's one warning about token files with no cost of their own gives their count
    and names token_pricing.json, without calling them historical or legacy; none for zero."""
    agg._emit_legacy_fallback_warning(count)
    lines = capsys.readouterr().err.splitlines()
    assert len(lines) == expected_lines
    if expected_lines:
        assert lines[0] == (
            "WARNING: 2 token file(s) carry no cost of their own (no total_cost_usd / model_usage fields); "
            "their cost was computed from the token_pricing.json price table. "
            "This is normal for Codex records and older Claude records."
        )
        assert "historical" not in lines[0].lower() and "legacy" not in lines[0].lower()


# ---------------------------------------------------------------------------
# The shipped price table prices every model the shipped settings name
# ---------------------------------------------------------------------------

_KANBAN_CFG_EXAMPLE = pathlib.Path(__file__).resolve().parents[3] / "kanban.cfg_example"
_SHIPPED_PRICING = pathlib.Path(__file__).resolve().parents[2] / "scripts" / "lib" / "token_pricing.json"

_MODELS_SECTION = re.compile(r"^\s*\[models\.([\w-]+)\]\s*$")
_ANY_SECTION = re.compile(r"^\s*\[")
_MODEL_NAME = r"([A-Za-z0-9][\w.-]*[\w-])"
_MODEL_VALUE = re.compile(r"^\s*[\w-]+\s*=\s*" + _MODEL_NAME + r"\s*$")
_MODEL_IN_COMMENT = re.compile(
    r"^\s*#.*?(?:Shipped\s+value:\s*|Example[^:]*:\s*[\w-]+\s*=\s*)" + _MODEL_NAME, re.IGNORECASE
)


def _cfg_models(cfg_text: str) -> dict[str, set[str]]:
    """{provider: model names} a kanban.cfg's [models.<provider>] sections state as a value, a shipped value
    or an example."""
    found: dict[str, set[str]] = {}
    provider = None
    for line in cfg_text.splitlines():
        section = _MODELS_SECTION.match(line)
        if section:
            provider = section.group(1)
            found.setdefault(provider, set())
            continue
        if _ANY_SECTION.match(line):
            provider = None
        if provider is None:
            continue
        named = _MODEL_VALUE.match(line) or _MODEL_IN_COMMENT.match(line)
        if named:
            found[provider].add(named.group(1))
    return found


def _unpriced_cfg_models(cfg_text: str, pricing: dict) -> list[str]:
    """"provider/model" for each model *cfg_text* names that *pricing* has no entry for under that provider."""
    return sorted(
        f"{provider}/{model}"
        for provider, models in _cfg_models(cfg_text).items()
        for model in models
        if model not in pricing.get("providers", {}).get(provider, {}).get("models", {})
    )


def test_every_model_kanban_cfg_example_names_has_a_sourced_dated_price_entry() -> None:
    cfg_text = _KANBAN_CFG_EXAMPLE.read_text(encoding="utf-8")
    pricing = json.loads(_SHIPPED_PRICING.read_text(encoding="utf-8"))
    named = _cfg_models(cfg_text)
    assert named and all(named.values()), f"no [models.<provider>] model names read from {_KANBAN_CFG_EXAMPLE}"

    assert _unpriced_cfg_models(cfg_text, pricing) == [], f"add these models' rates to {_SHIPPED_PRICING}"
    for provider, models in named.items():
        for model in models:
            comment = pricing["providers"][provider]["models"][model].get("_comment", "")
            assert re.search(r"Source:\s*https?://\S+", comment), f"{provider}/{model} names no source"
            assert re.search(r"\d{4}-\d{2}-\d{2}", comment), f"{provider}/{model} names no date"


def test_a_model_kanban_cfg_names_without_a_price_entry_is_reported() -> None:
    cfg_text = (
        "[models.claude]\n# Example (per role): coder = claude-unlisted-9\ndefault = claude-sonnet-4-6\n"
        "[models.codex]\n#   Shipped value: gpt-unlisted-2.5.\ndefault =\n[cleanup]\nkeep = 3\n"
    )

    assert _unpriced_cfg_models(cfg_text, _minimal_pricing()) == ["claude/claude-unlisted-9", "codex/gpt-unlisted-2.5"]


@pytest.mark.parametrize("scope", ["rc", "day"])
def test_a_flat_codex_record_is_priced_from_the_shipped_table_or_its_model_named_unpriced(
    tmp_path: pathlib.Path, scope: str
) -> None:
    """A flat Codex record for the shipped Codex default costs its tokens at the table's rates; one for a
    model the table does not list costs 0 and the roll-up names that model in "unpriced_models"."""
    pricing = json.loads(_SHIPPED_PRICING.read_text(encoding="utf-8"))
    tokens = {"provider": "codex", "input_tokens": 1000, "output_tokens": 100, "cache_read_input_tokens": 400}
    priced = _make_day_record("CODER-20260517-001-a", tok=_minimal_legacy_token(model="gpt-6.1-sol", **tokens))
    unpriced = _make_day_record("CODER-20260517-002-b", tok=_minimal_legacy_token(model="gpt-unlisted-1", **tokens))
    build = build_rc_rollup if scope == "rc" else build_day_rollup
    target = "v0.1.0" if scope == "rc" else "2026-05-17"

    alone = json.loads(build("p", target, [priced], pricing, tmp_path / "alone").read_text(encoding="utf-8"))
    both = json.loads(build("p", target, [priced, unpriced], pricing, tmp_path / "both").read_text(encoding="utf-8"))

    # 600 fresh input at $2.00, 400 cache reads at $0.10 and 100 output at $10.00 per 1M.
    assert alone["totals"]["cost_usd"] == pytest.approx(0.00224)
    assert "unpriced_models" not in alone
    assert both["totals"]["cost_usd"] == pytest.approx(0.00224)
    assert both["unpriced_models"] == ["gpt-unlisted-1"]


# ---------------------------------------------------------------------------
# load_tokens_json()
# ---------------------------------------------------------------------------


def test_load_tokens_json_returns_dict_for_valid_file(tmp_path: pathlib.Path) -> None:
    """load_tokens_json returns the parsed dict for a valid tokens.json."""
    task_dir = tmp_path / "CODER-20260101-001-slug"
    task_dir.mkdir()
    tok = _minimal_legacy_token()
    _write_tokens_json(task_dir, tok)

    result = load_tokens_json(task_dir)
    assert isinstance(result, dict)
    assert result.get("model") == "claude-sonnet-4-6"


def test_load_tokens_json_returns_none_when_file_absent(tmp_path: pathlib.Path) -> None:
    """load_tokens_json returns None when artifacts/tokens.json does not exist."""
    task_dir = tmp_path / "CODER-20260101-001-no-tokens"
    task_dir.mkdir()

    result = load_tokens_json(task_dir)
    assert result is None


def test_load_tokens_json_returns_none_for_malformed_json(tmp_path: pathlib.Path, capsys) -> None:
    """load_tokens_json returns None (and emits a warning) for malformed JSON."""
    task_dir = tmp_path / "CODER-20260101-001-bad-json"
    task_dir.mkdir()
    artifacts = task_dir / "artifacts"
    artifacts.mkdir()
    (artifacts / "tokens.json").write_text("{not valid json", encoding="utf-8")

    result = load_tokens_json(task_dir)
    assert result is None
    captured = capsys.readouterr()
    assert "WARNING" in captured.err


def test_load_tokens_json_returns_none_for_json_array_at_top_level(tmp_path: pathlib.Path, capsys) -> None:
    """load_tokens_json returns None when tokens.json top-level value is a list."""
    task_dir = tmp_path / "CODER-20260101-001-list-json"
    task_dir.mkdir()
    artifacts = task_dir / "artifacts"
    artifacts.mkdir()
    (artifacts / "tokens.json").write_text("[1, 2, 3]", encoding="utf-8")

    result = load_tokens_json(task_dir)
    assert result is None
    captured = capsys.readouterr()
    assert "WARNING" in captured.err


# ---------------------------------------------------------------------------
# read_rc_version()
# ---------------------------------------------------------------------------


def test_read_rc_version_extracts_version_from_readme(tmp_path: pathlib.Path) -> None:
    """read_rc_version returns the Release Version field from README.md."""
    task_dir = tmp_path / "CODER-20260101-001-slug"
    task_dir.mkdir()
    _write_readme(task_dir, release_version="v0.23.22")

    result = read_rc_version(task_dir)
    assert result == "v0.23.22"


def test_read_rc_version_returns_none_when_readme_absent(
    tmp_path: pathlib.Path,
) -> None:
    """read_rc_version returns None when README.md does not exist."""
    task_dir = tmp_path / "CODER-20260101-001-no-readme"
    task_dir.mkdir()

    result = read_rc_version(task_dir)
    assert result is None


def test_read_rc_version_returns_none_when_field_absent(
    tmp_path: pathlib.Path,
) -> None:
    """read_rc_version returns None when README.md has no Release Version section."""
    task_dir = tmp_path / "CODER-20260101-001-no-version"
    task_dir.mkdir()
    _write_readme(task_dir, release_version=None)

    result = read_rc_version(task_dir)
    assert result is None


# ---------------------------------------------------------------------------
# read_agent()
# ---------------------------------------------------------------------------


def test_read_agent_reads_from_readme_role_field(tmp_path: pathlib.Path) -> None:
    """read_agent returns the lowercased Role value from README.md."""
    task_dir = tmp_path / "CODER-20260101-001-slug"
    task_dir.mkdir()
    _write_readme(task_dir, role="WRITER")

    result = read_agent(task_dir)
    assert result == "writer"


def test_read_agent_derives_role_from_task_id_when_no_readme(
    tmp_path: pathlib.Path,
) -> None:
    """read_agent falls back to the task-ID prefix when README.md is absent."""
    task_dir = tmp_path / "TESTER-20260101-001-verify"
    task_dir.mkdir()

    result = read_agent(task_dir)
    assert result == "tester"


def test_read_agent_reads_status_md_agent_field_first(
    tmp_path: pathlib.Path,
) -> None:
    """read_agent prefers the status.md Agent field over README.md Role."""
    task_dir = tmp_path / "CODER-20260101-001-slug"
    task_dir.mkdir()
    _write_readme(task_dir, role="CODER")
    status = task_dir / "status.md"
    status.write_text("## Agent\nwriter (claude-sonnet-4-6)\n", encoding="utf-8")

    result = read_agent(task_dir)
    assert result == "writer"


def test_read_agent_strips_model_suffix_from_agent_field(
    tmp_path: pathlib.Path,
) -> None:
    """read_agent strips the '(model-name)' suffix from the status.md Agent field."""
    task_dir = tmp_path / "CODER-20260101-001-slug"
    task_dir.mkdir()
    status = task_dir / "status.md"
    status.write_text("## Agent\ncoder (claude-opus-4-7)\n", encoding="utf-8")

    result = read_agent(task_dir)
    assert result == "coder"


# ---------------------------------------------------------------------------
# all_rc_versions() / all_days()
# ---------------------------------------------------------------------------


def test_all_rc_versions_collects_distinct_versions() -> None:
    """all_rc_versions returns a sorted list of unique normalised version strings."""
    records = [
        {"rc_version": "v0.1.0", "tokens": {}},
        {"rc_version": "v0.2.0", "tokens": {}},
        {"rc_version": "v0.1.0", "tokens": {}},  # duplicate
        {"rc_version": None, "tokens": {}},  # no version — skipped
    ]
    result = all_rc_versions(records)
    assert result == ["v0.1.0", "v0.2.0"]


def test_all_rc_versions_returns_empty_for_no_records() -> None:
    """all_rc_versions returns [] when records list is empty."""
    assert all_rc_versions([]) == []


def test_all_days_collects_distinct_utc_days() -> None:
    """all_days returns a sorted list of unique UTC date strings."""
    records = [
        {"tokens": {"timestamp": "2026-05-17T03:24:46Z"}},
        {"tokens": {"timestamp": "2026-05-18T10:00:00Z"}},
        {"tokens": {"timestamp": "2026-05-17T23:59:59Z"}},  # same day as first
        {"tokens": {}},  # no timestamp — skipped
    ]
    result = all_days(records)
    assert result == ["2026-05-17", "2026-05-18"]


def test_all_days_returns_empty_for_no_records() -> None:
    """all_days returns [] when records list is empty."""
    assert all_days([]) == []


def test_all_days_returns_empty_when_all_timestamps_malformed() -> None:
    """all_days skips records with malformed timestamps."""
    records = [
        {"tokens": {"timestamp": "not-a-date"}},
        {"tokens": {"timestamp": ""}},
    ]
    assert all_days(records) == []


# ---------------------------------------------------------------------------
# scan_tasks()
# ---------------------------------------------------------------------------


def test_scan_tasks_returns_empty_when_tasks_dir_absent(
    tmp_path: pathlib.Path,
) -> None:
    """scan_tasks returns [] when the tasks directory does not exist."""
    result = scan_tasks(tmp_path / "tasks")
    assert result == []


def test_scan_tasks_skips_tasks_without_tokens_json(
    tmp_path: pathlib.Path,
) -> None:
    """scan_tasks skips task directories that have no artifacts/tokens.json."""
    tasks_dir = tmp_path / "tasks"
    task_dir = tasks_dir / "CODER-20260101-001-no-tokens"
    task_dir.mkdir(parents=True)
    # No tokens.json written

    result = scan_tasks(tasks_dir)
    assert result == []


def test_scan_tasks_includes_task_with_valid_tokens_json(
    tmp_path: pathlib.Path,
) -> None:
    """scan_tasks returns one record for a task with a valid tokens.json."""
    tasks_dir = tmp_path / "tasks"
    task_dir = tasks_dir / "CODER-20260101-001-slug"
    task_dir.mkdir(parents=True)
    _write_tokens_json(task_dir, _minimal_legacy_token())
    _write_readme(task_dir, release_version="v0.1.0")

    result = scan_tasks(tasks_dir)
    assert len(result) == 1
    assert result[0]["task_id"] == "CODER-20260101-001-slug"
    assert result[0]["rc_version"] == "v0.1.0"
    assert result[0]["new_schema"] is False


def test_scan_tasks_detects_new_schema_record(tmp_path: pathlib.Path) -> None:
    """scan_tasks sets new_schema=True for a new-schema tokens.json."""
    tasks_dir = tmp_path / "tasks"
    task_dir = tasks_dir / "CODER-20260101-001-slug"
    task_dir.mkdir(parents=True)
    _write_tokens_json(task_dir, _minimal_new_schema_token())
    _write_readme(task_dir)

    result = scan_tasks(tasks_dir)
    assert len(result) == 1
    assert result[0]["new_schema"] is True


def test_scan_tasks_skips_queues_subdirectory(tmp_path: pathlib.Path) -> None:
    """scan_tasks does not descend into the 'queues' subdirectory."""
    tasks_dir = tmp_path / "tasks"
    queues_dir = tasks_dir / "queues"
    queues_dir.mkdir(parents=True)
    # Write a tokens.json inside queues — it must not be picked up
    (queues_dir / "artifacts").mkdir()
    (queues_dir / "artifacts" / "tokens.json").write_text("{}", encoding="utf-8")

    result = scan_tasks(tasks_dir)
    assert result == []


def test_scan_tasks_captures_flag_on_uncaptured_record(
    tmp_path: pathlib.Path,
) -> None:
    """scan_tasks sets captured=False for a record with captured: false."""
    tasks_dir = tmp_path / "tasks"
    task_dir = tasks_dir / "CODER-20260101-001-killed"
    task_dir.mkdir(parents=True)
    tok = _minimal_legacy_token()
    tok["captured"] = False
    _write_tokens_json(task_dir, tok)
    _write_readme(task_dir)

    result = scan_tasks(tasks_dir)
    assert len(result) == 1
    assert result[0]["captured"] is False


# ---------------------------------------------------------------------------
# build_rc_rollup() — per-RC roll-up
# ---------------------------------------------------------------------------


def _make_rc_record(
    task_id: str = "CODER-20260101-001-slug",
    rc_version: str = "v0.1.0",
    tok: dict | None = None,
    new_schema: bool = False,
    captured: bool = True,
) -> dict:
    """Build a synthetic scan record for build_rc_rollup / build_day_rollup."""
    if tok is None:
        tok = _minimal_legacy_token()
    return {
        "task_id": task_id,
        "task_dir": pathlib.Path("/synthetic") / task_id,
        "rc_version": rc_version,
        "tokens": tok,
        "agent": task_id.split("-")[0].lower(),
        "new_schema": new_schema,
        "captured": captured,
    }


def test_build_rc_rollup_produces_valid_json_output(
    tmp_path: pathlib.Path,
) -> None:
    """build_rc_rollup writes a JSON file that can be parsed back."""
    usage_rc_dir = tmp_path / "usage" / "rc"
    records = [_make_rc_record()]

    out_path = build_rc_rollup(
        project="test-project",
        rc_version="v0.1.0",
        records=records,
        pricing={},
        usage_rc_dir=usage_rc_dir,
    )

    assert out_path.exists()
    data = json.loads(out_path.read_text(encoding="utf-8"))
    assert isinstance(data, dict)


def test_build_rc_rollup_sets_version_field(tmp_path: pathlib.Path) -> None:
    """build_rc_rollup normalises and stores the RC version in the output."""
    usage_rc_dir = tmp_path / "usage" / "rc"
    records = [_make_rc_record(rc_version="v0.1.0")]

    out_path = build_rc_rollup(
        project="test-project",
        rc_version="0.1.0",  # bare version — should be normalised
        records=records,
        pricing={},
        usage_rc_dir=usage_rc_dir,
    )

    data = json.loads(out_path.read_text(encoding="utf-8"))
    assert data["version"] == "v0.1.0"


def test_build_rc_rollup_includes_task_in_tasks_array(
    tmp_path: pathlib.Path,
) -> None:
    """build_rc_rollup includes each matching task in the 'tasks' array."""
    usage_rc_dir = tmp_path / "usage" / "rc"
    records = [_make_rc_record(task_id="CODER-20260101-001-slug", rc_version="v0.1.0")]

    out_path = build_rc_rollup("p", "v0.1.0", records, {}, usage_rc_dir)

    data = json.loads(out_path.read_text(encoding="utf-8"))
    assert len(data["tasks"]) == 1
    assert data["tasks"][0]["task_id"] == "CODER-20260101-001-slug"


def test_build_rc_rollup_excludes_tasks_from_other_versions(
    tmp_path: pathlib.Path,
) -> None:
    """build_rc_rollup only includes tasks whose rc_version matches the target version."""
    usage_rc_dir = tmp_path / "usage" / "rc"
    records = [
        _make_rc_record(task_id="CODER-20260101-001-a", rc_version="v0.1.0"),
        _make_rc_record(task_id="CODER-20260101-002-b", rc_version="v0.2.0"),
    ]

    out_path = build_rc_rollup("p", "v0.1.0", records, {}, usage_rc_dir)

    data = json.loads(out_path.read_text(encoding="utf-8"))
    assert len(data["tasks"]) == 1
    assert data["tasks"][0]["task_id"] == "CODER-20260101-001-a"


def test_build_rc_rollup_sums_invocations_in_totals(tmp_path: pathlib.Path) -> None:
    """build_rc_rollup totals.invocations is the sum across all matching tasks."""
    usage_rc_dir = tmp_path / "usage" / "rc"
    tok1 = _minimal_legacy_token(invocations=3)
    tok2 = _minimal_legacy_token(invocations=5)
    records = [
        _make_rc_record("CODER-20260101-001-a", "v0.1.0", tok1),
        _make_rc_record("CODER-20260101-002-b", "v0.1.0", tok2),
    ]

    out_path = build_rc_rollup("p", "v0.1.0", records, {}, usage_rc_dir)

    data = json.loads(out_path.read_text(encoding="utf-8"))
    assert data["totals"]["invocations"] == 8


def test_build_rc_rollup_handles_empty_records(tmp_path: pathlib.Path) -> None:
    """build_rc_rollup produces a valid output with zero tasks when records is empty."""
    usage_rc_dir = tmp_path / "usage" / "rc"

    out_path = build_rc_rollup("p", "v0.1.0", [], {}, usage_rc_dir)

    data = json.loads(out_path.read_text(encoding="utf-8"))
    assert data["tasks"] == []
    assert data["totals"]["invocations"] == 0
    assert data["totals"]["cost_usd"] == 0.0


def test_build_rc_rollup_marks_uncaptured_tasks(tmp_path: pathlib.Path) -> None:
    """build_rc_rollup marks uncaptured tasks and counts them in totals.uncaptured_tasks."""
    usage_rc_dir = tmp_path / "usage" / "rc"
    tok = _minimal_legacy_token()
    tok["captured"] = False
    records = [_make_rc_record("CODER-20260101-001-killed", "v0.1.0", tok, captured=False)]

    out_path = build_rc_rollup("p", "v0.1.0", records, {}, usage_rc_dir)

    data = json.loads(out_path.read_text(encoding="utf-8"))
    assert data["totals"]["uncaptured_tasks"] == 1
    assert data["tasks"][0].get("captured") is False


def test_build_rc_rollup_uses_new_schema_total_cost(tmp_path: pathlib.Path) -> None:
    """build_rc_rollup uses total_cost_usd (not pricing table) for new-schema records."""
    usage_rc_dir = tmp_path / "usage" / "rc"
    tok = _minimal_new_schema_token(total_cost_usd=0.05)
    records = [_make_rc_record("CODER-20260101-001-slug", "v0.1.0", tok, new_schema=True)]

    out_path = build_rc_rollup("p", "v0.1.0", records, {}, usage_rc_dir)

    data = json.loads(out_path.read_text(encoding="utf-8"))
    assert abs(data["totals"]["cost_usd"] - 0.05) < 1e-6


def test_build_rc_rollup_creates_output_directory(tmp_path: pathlib.Path) -> None:
    """build_rc_rollup creates usage/rc/ if it does not exist."""
    usage_rc_dir = tmp_path / "does" / "not" / "exist"
    records = [_make_rc_record()]

    out_path = build_rc_rollup("p", "v0.1.0", records, {}, usage_rc_dir)

    assert out_path.exists()


def test_build_rc_rollup_totals_contain_required_schema_keys(
    tmp_path: pathlib.Path,
) -> None:
    """build_rc_rollup totals block contains all documented output schema keys."""
    usage_rc_dir = tmp_path / "usage" / "rc"
    records = [_make_rc_record()]
    required_keys = {
        "input_tokens",
        "output_tokens",
        "cache_creation_tokens",
        "cache_read_tokens",
        "cost_usd",
        "input_cost_usd",
        "cache_creation_cost_usd",
        "cache_read_cost_usd",
        "output_cost_usd",
        "invocations",
        "uncaptured_tasks",
    }

    out_path = build_rc_rollup("p", "v0.1.0", records, {}, usage_rc_dir)

    data = json.loads(out_path.read_text(encoding="utf-8"))
    for key in required_keys:
        assert key in data["totals"], f"Missing totals key: {key}"


# ---------------------------------------------------------------------------
# build_day_rollup() — per-day roll-up
# ---------------------------------------------------------------------------


def _make_day_record(
    task_id: str = "CODER-20260101-001-slug",
    rc_version: str = "v0.1.0",
    timestamp: str = "2026-05-17T03:24:46Z",
    tok: dict | None = None,
    new_schema: bool = False,
    captured: bool = True,
) -> dict:
    """Build a synthetic scan record with an explicit timestamp for day rollup tests."""
    if tok is None:
        tok = _minimal_legacy_token(timestamp=timestamp)
    rec = _make_rc_record(task_id, rc_version, tok, new_schema, captured)
    rec["tokens"] = dict(tok)
    rec["tokens"]["timestamp"] = timestamp
    return rec


def test_build_day_rollup_produces_valid_json_output(tmp_path: pathlib.Path) -> None:
    """build_day_rollup writes a JSON file that can be parsed back."""
    usage_daily_dir = tmp_path / "usage" / "daily"
    records = [_make_day_record(timestamp="2026-05-17T03:24:46Z")]

    out_path = build_day_rollup("p", "2026-05-17", records, {}, usage_daily_dir)

    assert out_path.exists()
    data = json.loads(out_path.read_text(encoding="utf-8"))
    assert isinstance(data, dict)


def test_build_day_rollup_filters_records_by_day(tmp_path: pathlib.Path) -> None:
    """build_day_rollup includes only records whose timestamp falls on the target day."""
    usage_daily_dir = tmp_path / "usage" / "daily"
    records = [
        _make_day_record("CODER-20260101-001-a", timestamp="2026-05-17T03:24:46Z"),
        _make_day_record("CODER-20260101-002-b", timestamp="2026-05-18T10:00:00Z"),
    ]

    out_path = build_day_rollup("p", "2026-05-17", records, {}, usage_daily_dir)

    data = json.loads(out_path.read_text(encoding="utf-8"))
    # Only one task falls on 2026-05-17
    assert data["totals"]["invocations"] == 1


def test_build_day_rollup_empty_records_produces_zero_totals(
    tmp_path: pathlib.Path,
) -> None:
    """build_day_rollup with no matching records produces a valid zero-totals output."""
    usage_daily_dir = tmp_path / "usage" / "daily"

    out_path = build_day_rollup("p", "2026-05-17", [], {}, usage_daily_dir)

    data = json.loads(out_path.read_text(encoding="utf-8"))
    assert data["totals"]["invocations"] == 0
    assert data["totals"]["cost_usd"] == 0.0
    assert data["by_agent"] == {}
    assert data["by_model"] == {}


def test_build_day_rollup_collects_rc_versions(tmp_path: pathlib.Path) -> None:
    """build_day_rollup lists distinct RC versions seen on the day in rcs_shipped."""
    usage_daily_dir = tmp_path / "usage" / "daily"
    records = [
        _make_day_record("CODER-20260101-001-a", rc_version="v0.1.0", timestamp="2026-05-17T01:00:00Z"),
        _make_day_record("CODER-20260101-002-b", rc_version="v0.2.0", timestamp="2026-05-17T02:00:00Z"),
        _make_day_record("CODER-20260101-003-c", rc_version="v0.1.0", timestamp="2026-05-17T03:00:00Z"),  # duplicate RC
    ]

    out_path = build_day_rollup("p", "2026-05-17", records, {}, usage_daily_dir)

    data = json.loads(out_path.read_text(encoding="utf-8"))
    assert sorted(data["rcs_shipped"]) == ["v0.1.0", "v0.2.0"]


def test_build_day_rollup_accumulates_by_agent(tmp_path: pathlib.Path) -> None:
    """build_day_rollup groups invocations by agent name in by_agent."""
    usage_daily_dir = tmp_path / "usage" / "daily"
    tok1 = _minimal_legacy_token(agent="coder", invocations=2, timestamp="2026-05-17T01:00:00Z")
    tok2 = _minimal_legacy_token(agent="writer", invocations=3, timestamp="2026-05-17T02:00:00Z")
    records = [
        _make_day_record("CODER-20260101-001-a", tok=tok1, timestamp="2026-05-17T01:00:00Z"),
        _make_day_record("WRITER-20260101-001-b", tok=tok2, timestamp="2026-05-17T02:00:00Z"),
    ]
    # Override agent keys
    records[0]["agent"] = "coder"
    records[1]["agent"] = "writer"

    out_path = build_day_rollup("p", "2026-05-17", records, {}, usage_daily_dir)

    data = json.loads(out_path.read_text(encoding="utf-8"))
    assert "coder" in data["by_agent"]
    assert "writer" in data["by_agent"]
    assert data["by_agent"]["coder"]["invocations"] == 2
    assert data["by_agent"]["writer"]["invocations"] == 3


def test_build_day_rollup_accumulates_by_model_for_new_schema(
    tmp_path: pathlib.Path,
) -> None:
    """build_day_rollup populates by_model using model_usage from new-schema records."""
    usage_daily_dir = tmp_path / "usage" / "daily"
    tok = _minimal_new_schema_token(
        model_name="claude-opus-4-7",
        model_cost_usd=0.026,
        timestamp="2026-05-17T03:24:46Z",
    )
    records = [_make_day_record("CODER-20260101-001-slug", tok=tok, new_schema=True, timestamp="2026-05-17T03:24:46Z")]
    records[0]["new_schema"] = True

    out_path = build_day_rollup("p", "2026-05-17", records, {}, usage_daily_dir)

    data = json.loads(out_path.read_text(encoding="utf-8"))
    assert "claude-opus-4-7" in data["by_model"]


def test_build_day_rollup_excludes_uncaptured_from_totals(
    tmp_path: pathlib.Path,
) -> None:
    """build_day_rollup does not add token/cost totals for uncaptured records."""
    usage_daily_dir = tmp_path / "usage" / "daily"
    tok = _minimal_legacy_token(input_tokens=1000, timestamp="2026-05-17T01:00:00Z")
    tok["captured"] = False
    records = [_make_day_record("CODER-20260101-001-killed", tok=tok, captured=False, timestamp="2026-05-17T01:00:00Z")]
    records[0]["captured"] = False

    out_path = build_day_rollup("p", "2026-05-17", records, {}, usage_daily_dir)

    data = json.loads(out_path.read_text(encoding="utf-8"))
    # Cost and tokens should be 0 since the one record is uncaptured
    assert data["totals"]["input_tokens"] == 0
    assert data["totals"]["uncaptured_tasks"] == 1


def test_build_day_rollup_output_has_required_schema_keys(
    tmp_path: pathlib.Path,
) -> None:
    """build_day_rollup output contains all required top-level and totals keys."""
    usage_daily_dir = tmp_path / "usage" / "daily"
    records = [_make_day_record(timestamp="2026-05-17T01:00:00Z")]
    required_top_level = {"date", "project", "rcs_shipped", "totals", "by_agent", "by_model"}
    required_totals = {
        "input_tokens",
        "output_tokens",
        "cache_creation_tokens",
        "cache_read_tokens",
        "cost_usd",
        "input_cost_usd",
        "cache_creation_cost_usd",
        "cache_read_cost_usd",
        "output_cost_usd",
        "invocations",
        "uncaptured_tasks",
    }

    out_path = build_day_rollup("p", "2026-05-17", records, {}, usage_daily_dir)

    data = json.loads(out_path.read_text(encoding="utf-8"))
    for key in required_top_level:
        assert key in data, f"Missing top-level key: {key}"
    for key in required_totals:
        assert key in data["totals"], f"Missing totals key: {key}"


def test_build_day_rollup_creates_output_directory(tmp_path: pathlib.Path) -> None:
    """build_day_rollup creates usage/daily/ if it does not exist."""
    usage_daily_dir = tmp_path / "does" / "not" / "exist"
    records = []

    out_path = build_day_rollup("p", "2026-05-17", records, {}, usage_daily_dir)

    assert out_path.exists()


def test_build_day_rollup_sets_date_and_project_fields(
    tmp_path: pathlib.Path,
) -> None:
    """build_day_rollup sets 'date' and 'project' fields correctly in the output."""
    usage_daily_dir = tmp_path / "usage" / "daily"

    out_path = build_day_rollup("my-project", "2026-05-17", [], {}, usage_daily_dir)

    data = json.loads(out_path.read_text(encoding="utf-8"))
    assert data["date"] == "2026-05-17"
    assert data["project"] == "my-project"


# ---------------------------------------------------------------------------
# Per-model token counts — summed from each file's model_usage entries
# ---------------------------------------------------------------------------


#: The per-category cost fields of a roll-up task row and totals block.
_CATEGORY_COSTS = ("input_cost_usd", "cache_creation_cost_usd", "cache_read_cost_usd", "output_cost_usd")


def _per_model_tokens(cost: float, counts: tuple[int, int, int, int], model: str = "claude-opus-4-8") -> dict:
    """A per-model tokens.json dict whose one model_usage entry carries *counts* and *cost*."""
    i, o, cc, cr = counts
    return {
        "provider": "claude",
        "agent": "coder",
        "rc_version": "v9.1.0",
        "invocations": 2,
        "elapsed_seconds": 30,
        "timestamp": "2099-12-31T10:00:00Z",
        "total_cost_usd": cost,
        "model_usage": {
            model: {
                "input_tokens": i,
                "output_tokens": o,
                "cache_creation_input_tokens": cc,
                "cache_read_input_tokens": cr,
                "cost_usd": cost,
            }
        },
    }


def test_model_usage_token_counts_sums_every_entry_and_skips_non_objects() -> None:
    """Each count is summed across the model_usage entries; a non-object entry and an
    absent or null count add nothing, and a record without model_usage reads all zero."""
    tok = {
        "model_usage": {
            "claude-opus-4-8": {"input_tokens": 10, "output_tokens": 20, "cache_creation_input_tokens": 30},
            "claude-haiku-4-5": {"input_tokens": 1, "output_tokens": None, "cache_read_input_tokens": 4},
            "broken": "not an object",
        }
    }

    assert agg.model_usage_token_counts(tok) == (11, 20, 30, 4)
    assert agg.model_usage_token_counts(_minimal_legacy_token()) == (0, 0, 0, 0)


def test_per_model_task_rows_and_both_totals_carry_the_model_usage_token_counts(tmp_path: pathlib.Path) -> None:
    """On a board of two DONE per-model tasks of one model, each RC task row carries its
    file's model_usage counts, and the RC and day totals read the summed counts -- the
    same the day by_model and by_agent carry -- beside the unchanged summed cost."""
    tasks_dir = tmp_path / "tasks"
    files = {
        "CODER-20991231-001-first": _per_model_tokens(1.5, (10, 20, 30, 40)),
        "CODER-20991231-002-second": _per_model_tokens(0.5, (1, 2, 3, 4)),
    }
    for task_id, tok in files.items():
        task_dir = tasks_dir / task_id
        task_dir.mkdir(parents=True)
        _write_readme(task_dir, release_version="v9.1.0")
        (task_dir / "status.md").write_text("# Status\n\n## State\nDONE\n", encoding="utf-8")
        _write_tokens_json(task_dir, tok)
    records = scan_tasks(tasks_dir)

    rc_path = build_rc_rollup("p", "v9.1.0", records, _minimal_pricing(), tmp_path / "rc")
    day_path = build_day_rollup("p", "2099-12-31", records, _minimal_pricing(), tmp_path / "daily")
    rc = json.loads(rc_path.read_text(encoding="utf-8"))
    day = json.loads(day_path.read_text(encoding="utf-8"))

    rows = {row["task_id"]: row for row in rc["tasks"]}
    assert {task_id: (row["model"], row["cost_usd"]) for task_id, row in rows.items()} == {
        "CODER-20991231-001-first": ("claude-opus-4-8", 1.5),
        "CODER-20991231-002-second": ("claude-opus-4-8", 0.5),
    }
    row_counts = ("input", "output", "cache_creation_tokens", "cache_read_tokens")
    assert tuple(rows["CODER-20991231-001-first"][key] for key in row_counts) == (10, 20, 30, 40)
    assert tuple(rows["CODER-20991231-002-second"][key] for key in row_counts) == (1, 2, 3, 4)
    for row in rows.values():
        assert [row[key] for key in _CATEGORY_COSTS] == [0.0, 0.0, 0.0, 0.0]

    total_counts = ("input_tokens", "output_tokens", "cache_creation_tokens", "cache_read_tokens")
    for totals in (rc["totals"], day["totals"]):
        assert tuple(totals[key] for key in total_counts) == (11, 22, 33, 44)
        assert totals["cost_usd"] == pytest.approx(2.0)
        assert [totals[key] for key in _CATEGORY_COSTS] == [0.0, 0.0, 0.0, 0.0]
    for breakdown in (day["by_model"]["claude-opus-4-8"], day["by_agent"]["coder"]):
        assert tuple(breakdown[key] for key in row_counts) == (11, 22, 33, 44)
        assert breakdown["cost_usd"] == pytest.approx(2.0)


# ---------------------------------------------------------------------------
# Both tokens.json shapes — the roll-ups read the dispatch shape's top-level
# totals exactly as they read the old shape's
# ---------------------------------------------------------------------------

_SHAPE_RC = "v1.0.0"
_SHAPE_DAY = "2026-05-17"


def _scan_one(tmp_path: pathlib.Path, folder: str, write) -> list[dict]:
    """scan_tasks over one CODER task under tmp_path/<folder>/tasks whose tokens.json *write* writes."""
    task_dir = tmp_path / folder / "tasks" / "CODER-20260517-001-shape"
    task_dir.mkdir(parents=True)
    _write_readme(task_dir, release_version=_SHAPE_RC)
    write(task_dir / "artifacts" / "tokens.json")
    return scan_tasks(tmp_path / folder / "tasks")


def _rollups(
    tmp_path: pathlib.Path, folder: str, records: list[dict], pricing: dict | None = None
) -> tuple[dict, dict]:
    """The RC roll-up (its wall-clock shipped_at dropped) and the day roll-up built from *records*,
    priced at *pricing* (default _minimal_pricing())."""
    pricing = _minimal_pricing() if pricing is None else pricing
    out = tmp_path / folder / "usage"
    rc = json.loads(build_rc_rollup("p", _SHAPE_RC, records, pricing, out / "rc").read_text("utf-8"))
    rc.pop("shipped_at")
    day = json.loads(build_day_rollup("p", _SHAPE_DAY, records, pricing, out / "daily").read_text("utf-8"))
    return rc, day


@pytest.mark.parametrize(
    "calls",
    [
        [per_model_call(cost_usd=0.4), per_model_call(cost_usd=0.1, output_tokens=5), FAILED_CALL],
        [flat_call(), flat_call(input_tokens=10), FAILED_CALL],
    ],
    ids=["per-model", "flat"],
)
def test_a_dispatch_shape_file_whose_latest_call_failed_counts_its_top_level_totals(
    tmp_path: pathlib.Path, calls: list[dict]
) -> None:
    """The latest call's captured: false drops nothing: both roll-ups equal those of
    the same totals in the old shape, and those totals are the file's own, so no
    dispatches entry is counted on top of them."""
    written: dict = {}

    def dispatch_shape(path: pathlib.Path) -> None:
        written.update(write_dispatch_shape(path, calls))

    records = _scan_one(tmp_path, "dispatch", dispatch_shape)
    old_records = _scan_one(tmp_path, "old", lambda path: write_record(path, old_shape(written)))
    rc, day = _rollups(tmp_path, "dispatch", records)

    assert written["captured"] is False and len(written["dispatches"]) == 3
    assert records[0]["captured"] is True
    assert (rc, day) == _rollups(tmp_path, "old", old_records)
    if "model_usage" in written:
        expected_cost = written["total_cost_usd"]
        assert (
            day["by_model"]["claude-sonnet-4-6"]["output"]
            == written["model_usage"]["claude-sonnet-4-6"]["output_tokens"]
        )
    else:
        expected_cost = compute_cost(_minimal_pricing(), written).total_cost_usd
        assert rc["totals"]["input_tokens"] == written["input_tokens"] == 1010
    for totals in (rc["totals"], day["totals"]):
        assert totals["cost_usd"] == pytest.approx(expected_cost) and expected_cost > 0
        assert (totals["invocations"], totals["uncaptured_tasks"]) == (3, 0)


def test_a_codex_calls_dispatches_entry_compute_cost_and_rollups_agree_on_its_cost(tmp_path: pathlib.Path) -> None:
    """The stream's 100 input tokens include its 40 cached ones: the entry, compute_cost on the
    flat record and both roll-ups all price 60 fresh, 40 cached and 7 output tokens, once each, and
    the roll-ups count the 60 uncached tokens as input while the tokens.json keeps the 100."""
    stream = tmp_path / "stream.jsonl"
    stream.write_text(
        '{"type":"thread.started","thread_id":"th-123"}\n'
        '{"type":"turn.completed","usage":{"input_tokens":100,"cached_input_tokens":40,"output_tokens":7}}\n',
        encoding="utf-8",
    )
    usage = parse_codex_jsonl(stream, tmp_path / "result.txt", warn=lambda line: None)
    written: dict = {}

    def codex_call(path: pathlib.Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        record = write_tokens_record(
            usage,
            path,
            _CODEX_MODEL,
            "codex",
            "coder",
            5,
            _SHAPE_RC,
            now=DEFAULT_NOW,
            session_id="th-123",
            exit_code=0,
            pricing=_CODEX_PRICING,
        )
        written.update(record)

    rc, day = _rollups(tmp_path, "codex", _scan_one(tmp_path, "codex", codex_call), _CODEX_PRICING)

    entry_cost = written["dispatches"][0]["role_agent"]["cost_usd"]
    assert entry_cost == pytest.approx(0.00021)  # (60 * 1.75 + 40 * 0.175 + 7 * 14.0) / 1e6, not 0.00028
    assert compute_cost(_CODEX_PRICING, written).total_cost_usd == pytest.approx(entry_cost)
    for totals in (rc["totals"], day["totals"]):
        assert totals["cost_usd"] == pytest.approx(entry_cost)
        assert (totals["input_tokens"], totals["cache_read_tokens"]) == (60, 40)
        assert totals["input_cost_usd"] == pytest.approx(60 * 1.75 / 1e6)
    assert written["input_tokens"] == 100


@pytest.mark.parametrize(
    "order", [("claude", "codex"), ("codex", "claude")], ids=["claude-then-codex", "codex-then-claude"]
)
def test_a_task_run_on_both_providers_rolls_up_and_reports_the_summed_cost(tmp_path: pathlib.Path, order) -> None:
    """A claude call (its own 1.25) and a codex call (table price 0.287) in one task, in either order:
    both roll-ups and the cost report for that day carry 1.537 and every model's tokens."""
    codex_usage = {
        "input_tokens": 100_000,
        "output_tokens": 12_500,
        "cache_read_input_tokens": 40_000,
        "cache_creation_input_tokens": 0,
    }
    calls = {
        "claude": (per_model_call(model="claude-opus-4-8", cost_usd=1.25), "claude-opus-4-8"),
        "codex": (codex_usage, _CODEX_MODEL),
    }
    root = tmp_path / "kanban"

    def both_providers(path: pathlib.Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        for provider in order:
            usage, model = calls[provider]
            write_tokens_record(
                usage, path, model, provider, "coder", 5, _SHAPE_RC, now=DEFAULT_NOW, pricing=_CODEX_PRICING
            )

    records = _scan_one(root, "projects/demo", both_providers)
    rc, day = _rollups(root, "projects/demo", records, _CODEX_PRICING)

    for totals in (rc["totals"], day["totals"]):
        assert totals["cost_usd"] == pytest.approx(1.537)
        assert totals["output_tokens"] == 20 + 12_500 and totals["invocations"] == 2
    assert set(day["by_model"]) == {"claude-opus-4-8", _CODEX_MODEL}
    assert day["by_model"][_CODEX_MODEL]["cost_usd"] == pytest.approx(0.287)
    assert day["by_model"][_CODEX_MODEL]["input"] == 60_000, "the codex input less its cache reads"
    report = cost_report(
        ["--project", "demo", "--day", _SHAPE_DAY, "--csv"], default_kanban_root=str(root), aggregate=None
    )
    assert report.exit_code == 0, report.stderr
    assert "WARNING" not in report.stderr, "the day roll-up was fresh"
    assert ",1.537" in report.stdout


@pytest.mark.parametrize(
    "calls, start_old_shape, uncaptured",
    [
        ([FAILED_CALL], False, 1),
        ([FAILED_CALL, FAILED_CALL], False, 1),
        ([FAILED_CALL, per_model_call()], False, 0),
        ([per_model_call(), FAILED_CALL], False, 0),
        ([flat_call(), FAILED_CALL], False, 0),
        ([FAILED_CALL], True, 0),
    ],
    ids=[
        "one-failed",
        "all-failed",
        "failed-then-captured",
        "captured-then-failed",
        "flat-then-failed",
        "old-then-failed",
    ],
)
def test_a_dispatch_shape_file_is_uncaptured_only_when_no_call_captured_usage(
    tmp_path: pathlib.Path, calls: list[dict], start_old_shape: bool, uncaptured: int
) -> None:
    """uncaptured_tasks counts a dispatch-shape file only when none of its calls
    captured usage; totals an old-shape file carried into the list count as captured."""

    def write(path: pathlib.Path) -> None:
        if start_old_shape:
            write_record(path, _minimal_legacy_token(timestamp="2026-05-17T03:00:00Z"))
        write_dispatch_shape(path, calls)

    records = _scan_one(tmp_path, "tasks-root", write)
    rc, day = _rollups(tmp_path, "tasks-root", records)

    assert "dispatches" in records[0]["tokens"]
    assert records[0]["captured"] is (uncaptured == 0)
    assert rc["totals"]["uncaptured_tasks"] == day["totals"]["uncaptured_tasks"] == uncaptured
    assert rc["tasks"][0].get("captured", True) is (uncaptured == 0)
    if uncaptured:
        assert rc["totals"]["cost_usd"] == day["totals"]["cost_usd"] == 0.0


# ---------------------------------------------------------------------------
# Scripted CM tasks — a run the wake made itself counts under cm at cost 0.0;
# a diagnosis call merged after it adds only that call's cost
# ---------------------------------------------------------------------------

_SCRIPTED_ID, _DIAGNOSED_ID = metrics_cases.SCRIPTED_TASKS


def _board_rollups(root: pathlib.Path, today: datetime.date) -> tuple[dict, dict, list[str]]:
    """Run the aggregator CLI for the board's RC and *today*; return both roll-ups and its WARNING lines."""
    warnings = []
    for argv in (("--rc", metrics_cases.BOARD_RC), ("--day", today.isoformat())):
        run = metrics_cases.run_board_aggregator(root, "tokens", *argv)
        assert run.returncode == 0, run.stderr
        warnings += [line for line in run.stderr.splitlines() if line.startswith("WARNING")]
    usage = root / "projects" / metrics_cases.BOARD_PROJECT / "usage"
    rc = json.loads((usage / "rc" / f"{metrics_cases.BOARD_RC}-tokens.json").read_text(encoding="utf-8"))
    day = json.loads((usage / "daily" / f"{today.isoformat()}.json").read_text(encoding="utf-8"))
    return rc, day, warnings


def test_scripted_cm_tasks_add_only_the_diagnosis_calls_cost_under_cm(tmp_path: pathlib.Path) -> None:
    """Adding a scripted CM task and a scripted-then-diagnosed one to a board of agent-run tasks
    leaves every agent-run row, agent and model as it was. The scripted task adds 0.0 and one
    invocation under cm and model script; the diagnosed one adds its diagnosis call's cost and
    tokens and two invocations under cm and the call's model; neither draws a warning (no
    unpriced model, no further legacy-schema file)."""
    today = datetime.date.today()
    root = metrics_cases.build_task_board(tmp_path, "dispatch", today)
    rc_before, day_before, warnings_before = _board_rollups(root, today)
    written = {task_id: metrics_cases.write_scripted_board_task(root, task_id, today) for task_id in [_SCRIPTED_ID, _DIAGNOSED_ID]}
    rc, day, warnings = _board_rollups(root, today)

    diagnosis = written[_DIAGNOSED_ID]
    (diag_model, diag_usage), = diagnosis["model_usage"].items()
    assert (written[_SCRIPTED_ID]["provider"], written[_SCRIPTED_ID]["total_cost_usd"]) == (SCRIPT_PROVIDER, 0.0)
    assert warnings == warnings_before
    rows = {row["task_id"]: row for row in rc["tasks"]}
    assert [rows[row["task_id"]] for row in rc_before["tasks"]] == rc_before["tasks"]
    assert {key: rows[_SCRIPTED_ID][key] for key in ("agent", "model", "cost_usd", "invocations", "input")} == {
        "agent": "cm", "model": SCRIPT_PROVIDER, "cost_usd": 0.0, "invocations": 1, "input": 0
    }
    assert {key: rows[_DIAGNOSED_ID][key] for key in ("agent", "model", "cost_usd", "invocations", "output")} == {
        "agent": "cm", "model": diag_model, "cost_usd": diagnosis["total_cost_usd"], "invocations": 2,
        "output": diag_usage["output_tokens"],
    }
    for after, before in ((rc["totals"], rc_before["totals"]), (day["totals"], day_before["totals"])):
        assert after["cost_usd"] == pytest.approx(before["cost_usd"] + diagnosis["total_cost_usd"])
        assert (after["invocations"], after["uncaptured_tasks"]) == (before["invocations"] + 3, 0)
    cm, cm_before = day["by_agent"]["cm"], day_before["by_agent"]["cm"]
    assert cm["cost_usd"] == pytest.approx(cm_before["cost_usd"] + diagnosis["total_cost_usd"])
    assert cm["invocations"] == cm_before["invocations"] + 3
    assert {agent: entry for agent, entry in day["by_agent"].items() if agent != "cm"} == {
        agent: entry for agent, entry in day_before["by_agent"].items() if agent != "cm"
    }
    assert day["by_model"][SCRIPT_PROVIDER] == agg._zero_agent_entry() | {"invocations": 1}
    assert day["by_model"][diag_model]["invocations"] == day_before["by_model"].get(diag_model, {}).get("invocations", 0) + 2


# ---------------------------------------------------------------------------
# codegraph_queries — the code-graph verb runs the roll-ups' tasks counted
# ---------------------------------------------------------------------------


def _write_query_counts(task_dir: pathlib.Path, **counts: int) -> None:
    """Write task_dir/artifacts/codegraph_queries.json; keyword names use _ for the - in tests-for."""
    by_subcommand = {name.replace("_", "-"): value for name, value in counts.items()}
    _make_tokens_dir(task_dir).joinpath("codegraph_queries.json").write_text(
        json.dumps({"by_subcommand": by_subcommand}), encoding="utf-8"
    )


def _counted_record(tmp_path: pathlib.Path, task_id: str, rc_version: str, timestamp: str, **counts: int) -> dict:
    """A scan record whose task folder exists under tmp_path and holds *counts* (none written when empty)."""
    rec = _make_day_record(task_id, rc_version, timestamp=timestamp)
    rec["task_dir"] = tmp_path / "tasks" / task_id
    rec["task_dir"].mkdir(parents=True, exist_ok=True)
    if counts:
        _write_query_counts(rec["task_dir"], **counts)
    return rec


def _query_records(tmp_path: pathlib.Path) -> list[dict]:
    """Three tasks: two of v0.1.0 on 2026-05-17 (one counted, one not) and one of v0.2.0 on 2026-05-18."""
    return [
        _counted_record(tmp_path, "CODER-20260517-001-a", "v0.1.0", "2026-05-17T03:00:00Z", where=2, callers=1),
        _counted_record(tmp_path, "CODER-20260517-002-b", "v0.1.0", "2026-05-17T04:00:00Z"),
        _counted_record(tmp_path, "CODER-20260518-003-c", "v0.2.0", "2026-05-18T05:00:00Z", tests_for=4),
    ]


def test_rc_and_day_rollups_total_the_query_counts_of_their_own_tasks(tmp_path: pathlib.Path) -> None:
    """Each roll-up totals only the tasks it reads, and names all fourteen subcommands."""
    records = _query_records(tmp_path)

    rc = json.loads(build_rc_rollup("p", "v0.1.0", records, {}, tmp_path / "rc").read_text(encoding="utf-8"))
    day = json.loads(build_day_rollup("p", "2026-05-18", records, {}, tmp_path / "daily").read_text(encoding="utf-8"))

    assert rc["codegraph_queries"]["total"] == 3
    assert rc["codegraph_queries"]["by_subcommand"]["where"] == 2
    assert rc["codegraph_queries"]["by_subcommand"]["callers"] == 1
    assert rc["codegraph_queries"]["by_subcommand"]["tests-for"] == 0
    assert len(rc["codegraph_queries"]["by_subcommand"]) == 14
    assert rc["codegraph_queries"]["by_subcommand"]["impact"] == 0
    assert day["codegraph_queries"]["total"] == 4
    assert day["codegraph_queries"]["by_subcommand"]["tests-for"] == 4


def test_rollups_whose_tasks_counted_no_query_carry_no_codegraph_queries_key(tmp_path: pathlib.Path) -> None:
    """A roll-up with no counted run carries no codegraph_queries key, at the roll-up or the task level."""
    records = [_counted_record(tmp_path, "CODER-20260517-001-a", "v0.1.0", "2026-05-17T03:00:00Z")]
    _write_query_counts(tmp_path / "tasks" / "CODER-20260517-001-a", where=0)

    rc = json.loads(build_rc_rollup("p", "v0.1.0", records, {}, tmp_path / "rc").read_text(encoding="utf-8"))
    day = json.loads(build_day_rollup("p", "2026-05-17", records, {}, tmp_path / "daily").read_text(encoding="utf-8"))

    assert list(rc) == ["version", "shipped_at", "tasks", "totals"]
    assert list(day) == [
        "date", "project", "rcs_shipped", "task_ids", "totals", "by_agent", "by_model", "task_figures"
    ]  # fmt: skip
    assert day["task_ids"] == ["CODER-20260517-001-a"]
    assert "codegraph_queries" not in rc["tasks"][0]
    assert "codegraph_queries" not in day["task_figures"]["CODER-20260517-001-a"]


def test_a_rebuild_carries_a_purged_tasks_saved_figures_and_recomputes_the_rest(tmp_path: pathlib.Path) -> None:
    kept, purged, moved = "CODER-20260517-001-a", "CODER-20260517-002-b", "CODER-20260517-003-c"
    records = [
        _counted_record(tmp_path, kept, "v0.1.0", "2026-05-17T03:00:00Z"),
        _counted_record(tmp_path, purged, "v0.1.0", "2026-05-17T04:00:00Z", where=2),
        _counted_record(tmp_path, moved, "v0.1.0", "2026-05-17T05:00:00Z"),
    ]
    pricing = _minimal_pricing()
    first_day = json.loads(build_day_rollup("p", "2026-05-17", records, pricing, tmp_path / "daily").read_text())
    first_rc = json.loads(build_rc_rollup("p", "v0.1.0", records, pricing, tmp_path / "rc").read_text())
    # The purged task's folder is gone; the moved task was dispatched again on a later day.
    later = [records[0], {**records[2], "tokens": {**records[2]["tokens"], "timestamp": "2026-05-19T01:00:00Z"}}]
    later[1]["timestamp"] = "2026-05-19T01:00:00Z"

    day = json.loads(build_day_rollup("p", "2026-05-17", later, pricing, tmp_path / "daily").read_text())
    rc = json.loads(build_rc_rollup("p", "v0.1.0", later, pricing, tmp_path / "rc").read_text())

    saved = first_day["task_figures"]
    assert saved[purged]["cost_usd"] > 0
    assert day["task_ids"] == [kept, purged]
    assert day["task_figures"] == {kept: saved[kept], purged: saved[purged]}
    assert day["totals"]["cost_usd"] == round(saved[kept]["cost_usd"] + saved[purged]["cost_usd"], 6)
    assert day["totals"]["invocations"] == 2 and day["codegraph_queries"]["total"] == 2
    assert [t["task_id"] for t in rc["tasks"]] == [kept, moved, purged]
    assert rc["tasks"][2] == next(t for t in first_rc["tasks"] if t["task_id"] == purged)
    assert rc["totals"] == first_rc["totals"]
    assert rc["codegraph_queries"] == first_rc["codegraph_queries"]


# ---------------------------------------------------------------------------
# load_pricing() / pricing_table_path(): the kanban-side pricing table
# ---------------------------------------------------------------------------

_AGGREGATOR_SOURCE = pathlib.Path(agg.__file__).resolve()


def _install_layout_aggregator(root: pathlib.Path, monkeypatch) -> object:
    """Lay out root as an installed kanban (pm-agent/ beside scripts/lib/, no
    team/) holding a copy of the aggregator, and return that copy loaded as a
    module, so its own-tree resolution runs exactly as it does in an install.

    sys.path is restored after the test: the copy prepends its tree on import.
    """
    import importlib.util

    pm_agent = root / "pm-agent"
    pm_agent.mkdir(parents=True)
    copy = pm_agent / "aggregate_tokens.py"
    copy.write_text(_AGGREGATOR_SOURCE.read_text(encoding="utf-8"), encoding="utf-8")
    monkeypatch.setattr(sys, "path", list(sys.path))
    spec = importlib.util.spec_from_file_location(f"aggregate_tokens_install_{id(root)}", copy)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _write_install_pricing(root: pathlib.Path, pricing: dict) -> pathlib.Path:
    """Write pricing as root/scripts/lib/token_pricing.json (the install layout)."""
    path = root / "scripts" / "lib" / "token_pricing.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(pricing), encoding="utf-8")
    return path


def test_load_pricing_reads_the_install_layout_table_without_warning(
    tmp_path: pathlib.Path, monkeypatch, capsys
) -> None:
    """An installed kanban (scripts/lib/token_pricing.json, no team/) loads its table silently."""
    root = tmp_path / "kanban"
    module = _install_layout_aggregator(root, monkeypatch)
    _write_install_pricing(root, _minimal_pricing())

    pricing = module.load_pricing()

    assert pricing == _minimal_pricing()
    assert not (root / "team").exists()
    assert "token_pricing.json" not in capsys.readouterr().err


def test_project_dev_tree_without_pricing_is_priced_from_the_kanban_table(
    tmp_path: pathlib.Path, monkeypatch, capsys
) -> None:
    """A project whose dev tree carries no pricing table is priced from the
    kanban's table, and no message names a path inside the project's tree."""
    root = tmp_path / "kanban"
    module = _install_layout_aggregator(root, monkeypatch)
    _write_install_pricing(root, _minimal_pricing())

    dev_tree = tmp_path / "other-project-repo"
    (dev_tree / "team" / "scripts" / "lib").mkdir(parents=True)
    project_dir = root / "projects" / "demo"
    project_dir.mkdir(parents=True)
    (project_dir / "project.cfg").write_text(
        f"[project]\nproject_name = demo\ndev_tree_path = {dev_tree}\n", encoding="utf-8"
    )
    task_dir = project_dir / "tasks" / "CODER-20260101-001-slug"
    task_dir.mkdir(parents=True)
    _write_tokens_json(task_dir, _minimal_legacy_token(input_tokens=100, output_tokens=50))
    _write_readme(task_dir, release_version="v1.0.0")

    monkeypatch.setattr(
        sys,
        "argv",
        ["aggregate_tokens.py", "--project", "demo", "--rc", "v1.0.0", "--kanban-root", str(root)],
    )
    with pytest.raises(SystemExit) as exit_info:
        module.main()

    assert exit_info.value.code == 0
    rollup = json.loads((project_dir / "usage" / "rc" / "v1.0.0-tokens.json").read_text(encoding="utf-8"))
    # 100 input * $3/1M + 50 output * $15/1M from the kanban table.
    assert rollup["totals"]["cost_usd"] == pytest.approx(0.00105)
    captured = capsys.readouterr()
    assert "token_pricing.json not found" not in captured.err
    assert str(dev_tree) not in captured.err + captured.out


def test_load_pricing_reads_the_source_checkout_table() -> None:
    """Run from a source checkout, the aggregator loads team/scripts/lib/token_pricing.json."""
    source_table = _AGGREGATOR_SOURCE.parent.parent / "scripts" / "lib" / "token_pricing.json"
    assert source_table.is_file(), f"source checkout has no pricing table at {source_table}"

    assert agg.pricing_table_path() == source_table
    assert agg.load_pricing() == json.loads(source_table.read_text(encoding="utf-8"))


def test_missing_pricing_table_warning_names_the_kanban_side_path(tmp_path: pathlib.Path, monkeypatch, capsys) -> None:
    """With no table installed, the warning names <kanban root>/scripts/lib/token_pricing.json
    and never the project's dev tree."""
    root = tmp_path / "kanban"
    module = _install_layout_aggregator(root, monkeypatch)
    dev_tree = tmp_path / "other-project-repo"
    dev_tree.mkdir()
    project_dir = root / "projects" / "demo"
    project_dir.mkdir(parents=True)
    (project_dir / "project.cfg").write_text(f"[project]\ndev_tree_path = {dev_tree}\n", encoding="utf-8")

    pricing = module.load_pricing()

    assert pricing == {}
    err = capsys.readouterr().err
    expected = root / "scripts" / "lib" / "token_pricing.json"
    assert "token_pricing.json not found" in err
    assert f"Expected at: {expected}" in err
    assert str(dev_tree) not in err


def test_load_pricing_install_root_override_reads_that_tree(tmp_path: pathlib.Path, monkeypatch, capsys) -> None:
    """An explicit install_root reads that tree's scripts/lib table; a malformed
    table yields {} and one warning naming the file."""
    monkeypatch.setattr(agg, "_PRICING_WARNED", False)
    root = tmp_path / "kanban"
    table = _write_install_pricing(root, _minimal_pricing())

    assert agg.load_pricing(root) == _minimal_pricing()

    table.write_text("{not json", encoding="utf-8")
    assert agg.load_pricing(root) == {}
    err = capsys.readouterr().err
    assert f"token_pricing.json is malformed ({table})" in err


def test_pricing_table_path_follows_the_shared_resolver(tmp_path: pathlib.Path, monkeypatch) -> None:
    """The aggregator names the table through pgai_agent_kanban.lib.token_pricing, the
    resolver the cost report also uses: moving the table there moves it here too."""
    from pgai_agent_kanban.lib import token_pricing

    moved = pathlib.Path("elsewhere") / "pricing.json"
    monkeypatch.setattr(token_pricing, "PRICING_REL_PATH", moved)

    assert agg.pricing_table_path(tmp_path) == tmp_path / moved


def _two_day_project(root: pathlib.Path) -> pathlib.Path:
    """A project with one new-schema task on each of 2026-05-17 and 2026-05-18, both of v1.0.0."""
    project_dir = root / "projects" / "demo"
    tasks = (("CODER-20260517-001-a", "2026-05-17", 1.0), ("CODER-20260518-002-b", "2026-05-18", 2.0))
    for task_id, day, cost in tasks:
        task_dir = project_dir / "tasks" / task_id
        _write_tokens_json(
            task_dir, _minimal_new_schema_token(total_cost_usd=cost, timestamp=f"{day}T10:00:00Z", model_cost_usd=cost)
        )
        _write_readme(task_dir, release_version="v1.0.0")
    return project_dir


def _run_main(monkeypatch, root: pathlib.Path, *args: str) -> None:
    monkeypatch.setattr(sys, "argv", ["aggregate_tokens.py", "--project", "demo", "--kanban-root", str(root), *args])
    with pytest.raises(SystemExit) as exit_info:
        agg.main()
    assert exit_info.value.code == 0


def test_a_repeated_day_flag_rebuilds_each_named_day(tmp_path: pathlib.Path, monkeypatch) -> None:
    project_dir = _two_day_project(tmp_path / "kanban")

    _run_main(monkeypatch, tmp_path / "kanban", "--day", "2026-05-17", "--day", "2026-05-18")

    daily = project_dir / "usage" / "daily"
    costs = {p.stem: json.loads(p.read_text(encoding="utf-8"))["totals"]["cost_usd"] for p in daily.glob("*.json")}
    assert costs == {"2026-05-17": 1.0, "2026-05-18": 2.0}


def test_a_rebuilt_rc_roll_up_keeps_its_first_shipped_at(tmp_path: pathlib.Path, monkeypatch) -> None:
    project_dir = _two_day_project(tmp_path / "kanban")
    rollup = project_dir / "usage" / "rc" / "v1.0.0-tokens.json"
    rollup.parent.mkdir(parents=True)
    rollup.write_text(json.dumps({"version": "v1.0.0", "shipped_at": "2026-05-18T12:00:00Z"}), encoding="utf-8")

    _run_main(monkeypatch, tmp_path / "kanban", "--rc", "v1.0.0")

    rebuilt = json.loads(rollup.read_text(encoding="utf-8"))
    assert rebuilt["shipped_at"] == "2026-05-18T12:00:00Z"
    assert rebuilt["totals"]["cost_usd"] == 3.0
