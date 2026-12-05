"""
pgai_agent_kanban.lib.metrics.costs_pane — the dashboard Costs pane's cost blocks.

``render_cost_block()`` turns one token roll-up -- a day roll-up
(``usage/daily/<date>.json``, read through its ``by_model`` table) or an RC
roll-up (``usage/rc/<version>-tokens.json``, read through its ``tasks``
list) -- into the pane's per-model breakdown: a ``<provider> / <model>``
line, input / cache write / cache read / output lines with token counts and
costs, a rule, and the model's subtotal. The provider is the pricing table's
for the model, ``script`` for the model ``script`` a scripted CM run counts
under (no tokens, cost 0), and ``claude`` otherwise. The aggregator's per-category
cost fields are used when any is non-zero; otherwise the costs are priced
from ``token_pricing.json`` (a model the table does not list costs 0). The
input line's count is the roll-up's, which the aggregator records as the
input not served from cache for every provider, so the count times the
input rate is the line's cost.
A day roll-up ``by_model`` entry or an RC roll-up task row that records
its cost only as ``cost_usd`` (every per-category cost 0, as the
aggregator writes for a per-model tokens.json) adds that recorded cost to
its model's subtotal as it stands: its tokens are shown but never priced,
and its cost is not split across the category lines. A day ``by_model``
entry that sums both kinds of record -- category costs from flat
tokens.json files and a larger ``cost_usd`` that also holds per-model
records' costs -- shows its category costs on the category lines and adds
the rest of its ``cost_usd`` to the subtotal, so every day entry's subtotal
is its ``cost_usd``.

``scripts/dashboard/costs.sh`` reaches these functions through
``pp_run_ops pgai_agent_kanban.lib.metrics``: ``cost_block`` prints a
block's total on its first line and the block after it, ``rc_label``
prints an RC's header detail, and ``sum_amounts`` adds the per-project
totals into the day total.

A block's total is the sum of its printed subtotals, read back from the
printed ``subtotal:`` lines, so a subtotal of $1,000 or more (printed
without cents) enters the total as printed.
"""

from __future__ import annotations

import json
import pathlib
import re
from typing import Any

from ..provider_usage import SCRIPT_PROVIDER

# ---------------------------------------------------------------------------
# Pricing helpers
# ---------------------------------------------------------------------------


def load_pricing(pricing_path: str) -> dict[str, Any]:
    """Load token_pricing.json.  Returns empty dict on any failure."""
    if not pricing_path:
        return {}
    p = pathlib.Path(pricing_path)
    if not p.is_file():
        return {}
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return {}


def get_model_rates(pricing: dict[str, Any], model: str) -> dict[str, float] | None:
    """Return pricing rates for the given model, searching across all providers."""
    for _provider, pb in pricing.get("providers", {}).items():
        rates = pb.get("models", {}).get(model)
        if rates is not None:
            return rates
    return None


def model_cost_parts(
    pricing: dict[str, Any],
    model: str,
    input_tok: int,
    output_tok: int,
    cache_create: int,
    cache_read: int,
) -> tuple[float, float, float, float]:
    """Return (input_cost, cache_create_cost, cache_read_cost, output_cost).
    Returns zeros when model not found or pricing unavailable."""
    rates = get_model_rates(pricing, model)
    if rates is None:
        return (0.0, 0.0, 0.0, 0.0)
    i_cost = input_tok * float(rates.get("input_per_1m", 0)) / 1_000_000
    cc_cost = cache_create * float(rates.get("cache_creation_per_1m", 0)) / 1_000_000
    cr_cost = cache_read * float(rates.get("cache_read_per_1m", 0)) / 1_000_000
    o_cost = output_tok * float(rates.get("output_per_1m", 0)) / 1_000_000
    return (round(i_cost, 6), round(cc_cost, 6), round(cr_cost, 6), round(o_cost, 6))


# ---------------------------------------------------------------------------
# Rollup loading
# ---------------------------------------------------------------------------


def load_rollup(rollup_path: pathlib.Path) -> dict[str, Any] | None:
    """Load a rollup JSON file.  Returns None on any failure."""
    if not rollup_path.is_file():
        return None
    try:
        data = json.loads(rollup_path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return None
        return data
    except (json.JSONDecodeError, OSError):
        return None


# ---------------------------------------------------------------------------
# Formatting helpers
# ---------------------------------------------------------------------------


def fmt_tokens(n: int) -> str:
    """Return a token count with thousands separators (``1,234,567``)."""
    return f"{n:,}"


def fmt_usd(v: float) -> str:
    """Return a dollar amount: whole dollars with separators from $1,000 up, else two decimals."""
    if abs(v) >= 1000:
        return f"${v:,.0f}"
    return f"${v:.2f}"


# ---------------------------------------------------------------------------
# Build per-model data from the rollup.
# Returns a dict: model_name -> {input, cache_create, cache_read, output, ...}
# Normalised: for day rollups reads by_model; for RC rollups reads tasks.
# Also reads pre-computed costs from aggregator fields when available, and
# the recorded cost of day by_model entries and RC task rows that carry
# no per-category cost, or (day entries only) more cost_usd than their
# per-category costs add up to.
# ---------------------------------------------------------------------------

_CATEGORY_COST_KEYS = ("input_cost_usd", "cache_creation_cost_usd", "cache_read_cost_usd", "output_cost_usd")

# The largest gap between a day entry's cost_usd and the sum of its category
# costs that is read as rounding (the aggregator rounds every running sum to
# six decimals) rather than as recorded per-model cost.
_ROUNDING_SLACK_USD = 0.001


def extract_by_model(data: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Aggregate token and cost data by model from a rollup dict.

    Each model's entry carries its summed token counts (``input``,
    ``cache_create``, ``cache_read``, ``output``) and per-category costs
    (``input_cost``, ``cc_cost``, ``cr_cost``, ``o_cost``). A day roll-up
    ``by_model`` entry or an RC roll-up task row whose per-category costs
    are all 0 but whose ``cost_usd`` is not adds that cost to
    ``recorded_cost`` and its token counts to ``recorded_tokens`` (input,
    cache_create, cache_read, output), so the renderer neither drops the
    cost nor prices those tokens again.

    A day roll-up ``by_model`` entry can also mix the two: the aggregator
    adds flat tokens.json records' category costs and per-model records'
    ``cost_usd`` into one entry, so its ``cost_usd`` exceeds its category
    costs by the per-model share. That share (``cost_usd`` less the category
    costs, when it is more than rounding) goes to ``recorded_cost`` while the
    category costs stay as recorded, so the entry's subtotal is its
    ``cost_usd``. Its token counts stay out of ``recorded_tokens``: the
    entry does not say which tokens the share paid for, and an entry with
    category costs is never priced from the table. RC task rows keep the
    all-or-nothing rule: each row is one record of one kind.
    """
    result: dict[str, dict[str, Any]] = {}

    def _add(
        model: str, i: int, cc: int, cr: int, o: int, i_cost: float, cc_cost: float, cr_cost: float, o_cost: float
    ) -> None:
        if model not in result:
            result[model] = {
                "input": 0,
                "cache_create": 0,
                "cache_read": 0,
                "output": 0,
                "input_cost": 0.0,
                "cc_cost": 0.0,
                "cr_cost": 0.0,
                "o_cost": 0.0,
                "recorded_cost": 0.0,
                "recorded_tokens": [0, 0, 0, 0],
            }
        result[model]["input"] += i
        result[model]["cache_create"] += cc
        result[model]["cache_read"] += cr
        result[model]["output"] += o
        result[model]["input_cost"] += i_cost
        result[model]["cc_cost"] += cc_cost
        result[model]["cr_cost"] += cr_cost
        result[model]["o_cost"] += o_cost

    def _add_recorded(model: str, row: dict[str, Any], counts: tuple[int, int, int, int]) -> None:
        # A row that records its cost only as cost_usd: keep that cost, and
        # mark its tokens (input, cache_create, cache_read, output) as already costed.
        row_cost = float(row.get("cost_usd", 0) or 0)
        if row_cost == 0.0 or any(float(row.get(key, 0) or 0) != 0.0 for key in _CATEGORY_COST_KEYS):
            return
        entry = result[model]
        entry["recorded_cost"] += row_cost
        entry["recorded_tokens"] = [
            total + count for total, count in zip(entry["recorded_tokens"], counts, strict=True)
        ]

    # Day rollup: by_model key
    if "by_model" in data:
        for model, mv in data["by_model"].items():
            i = int(mv.get("input", 0) or 0)
            cc = int(mv.get("cache_creation_tokens", 0) or 0)
            cr = int(mv.get("cache_read_tokens", 0) or 0)
            o = int(mv.get("output", 0) or 0)

            # Use aggregator-computed costs when present (avoid double-computing)
            i_cost = float(mv.get("input_cost_usd", 0) or 0)
            cc_cost = float(mv.get("cache_creation_cost_usd", 0) or 0)
            cr_cost = float(mv.get("cache_read_cost_usd", 0) or 0)
            o_cost = float(mv.get("output_cost_usd", 0) or 0)
            _add(model, i, cc, cr, o, i_cost, cc_cost, cr_cost, o_cost)
            _add_recorded(model, mv, (i, cc, cr, o))
            category_sum = i_cost + cc_cost + cr_cost + o_cost
            recorded_share = float(mv.get("cost_usd", 0) or 0) - category_sum
            if category_sum != 0.0 and recorded_share > _ROUNDING_SLACK_USD:
                # A mixed entry: the per-model records' cost the category costs leave out.
                result[model]["recorded_cost"] += recorded_share

    # RC rollup: tasks list (no by_model; aggregate from tasks)
    elif "tasks" in data:
        for task in data.get("tasks", []):
            model = str(task.get("model", "unknown"))
            i = int(task.get("input", 0) or 0)
            cc = int(task.get("cache_creation_tokens", 0) or 0)
            cr = int(task.get("cache_read_tokens", 0) or 0)
            o = int(task.get("output", 0) or 0)

            i_cost = float(task.get("input_cost_usd", 0) or 0)
            cc_cost = float(task.get("cache_creation_cost_usd", 0) or 0)
            cr_cost = float(task.get("cache_read_cost_usd", 0) or 0)
            o_cost = float(task.get("output_cost_usd", 0) or 0)
            _add(model, i, cc, cr, o, i_cost, cc_cost, cr_cost, o_cost)
            _add_recorded(model, task, (i, cc, cr, o))

    return result


# ---------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------

# The rule under each model's category lines.
_SEPARATOR = "─" * 37

# A printed subtotal line, as the block total reads it back.
_SUBTOTAL_RE = re.compile(r"subtotal:\s+\$([\d,]+\.?\d*)")


def render_cost_block(rollup_path: str, pricing_path: str, indent: str) -> list[str]:
    """The per-model cost breakdown lines for one roll-up file.

    Args:
        rollup_path:  Path to a day or RC roll-up JSON file.
        pricing_path: Path to token_pricing.json ("" for none).
        indent:       Prefix for every line (e.g. four spaces).

    Returns:
        The block's lines, each model followed by an empty line; a single
        ``(no data yet)`` line when the roll-up is missing, unreadable or
        has no models.
    """
    pricing = load_pricing(pricing_path)
    data = load_rollup(pathlib.Path(rollup_path))
    if data is None:
        return [f"{indent}(no data yet)"]
    by_model = extract_by_model(data)
    if not by_model:
        return [f"{indent}(no data yet)"]

    def _line(label: str, tokens: int, cost: float) -> str:
        return f"{indent}  {label:<14} {fmt_tokens(tokens):>15} tokens    {fmt_usd(cost)}"

    lines: list[str] = []
    for model in sorted(by_model):
        mv = by_model[model]
        provider_label = SCRIPT_PROVIDER if model == SCRIPT_PROVIDER else "claude"
        for pname, pb in pricing.get("providers", {}).items():
            if model in pb.get("models", {}):
                provider_label = pname
                break
        precomputed = (mv["input_cost"], mv["cc_cost"], mv["cr_cost"], mv["o_cost"])
        if sum(precomputed) != 0.0:
            i_cost, cc_cost, cr_cost, o_cost = precomputed
        else:
            # Price only the tokens whose cost the roll-up does not record; the
            # roll-up's input count is already the uncached input.
            rec_i, rec_cc, rec_cr, rec_o = mv["recorded_tokens"]
            i_cost, cc_cost, cr_cost, o_cost = model_cost_parts(
                pricing,
                model,
                mv["input"] - rec_i,
                mv["output"] - rec_o,
                mv["cache_create"] - rec_cc,
                mv["cache_read"] - rec_cr,
            )
        subtotal = i_cost + cc_cost + cr_cost + o_cost + mv["recorded_cost"]
        lines.append(f"{indent}{provider_label} / {model}")
        lines.append(_line("input:", mv["input"], i_cost))
        lines.append(_line("cache write:", mv["cache_create"], cc_cost))
        lines.append(_line("cache read:", mv["cache_read"], cr_cost))
        lines.append(_line("output:", mv["output"], o_cost))
        lines.append(f"{indent}  {_SEPARATOR}")
        lines.append(f"{indent}  subtotal:{' ' * 35}{fmt_usd(subtotal)}")
        lines.append("")
    return lines


def block_total(lines: list[str]) -> str:
    """The sum of a block's printed subtotals, as ``%.2f``."""
    total = 0.0
    for line in lines:
        match = _SUBTOTAL_RE.search(line)
        if match:
            total += float(match.group(1).replace(",", ""))
    return f"{total:.2f}"


def cost_block(rollup_path: str, pricing_path: str, indent: str) -> str:
    """The text ``costs.sh`` prints for one roll-up: its total, then the block.

    The first line is :func:`block_total`; the block's lines follow.
    """
    lines = render_cost_block(rollup_path, pricing_path, indent)
    return "\n".join([block_total(lines), *lines]) + "\n"


def rc_label(rc_rollup_path: str) -> str:
    """An RC header's detail: ``started <shipped_at>, <N> tasks`` or ``<N> tasks``.

    ``shipped_at`` (else ``started_at``) is used when non-empty; N counts the
    roll-up's ``tasks`` entries. An unreadable roll-up yields "".
    """
    try:
        with open(rc_rollup_path, encoding="utf-8") as fh:
            data = json.load(fh)
        started = data.get("shipped_at", "") or data.get("started_at", "")
        tasks = len(data.get("tasks", []))
    except Exception:  # noqa: BLE001 -- any unreadable roll-up leaves the header bare
        return ""
    return f"started {started}, {tasks} tasks" if started else f"{tasks} tasks"


def sum_amounts(amounts: list[str]) -> str:
    """Add dollar amounts one at a time, each running sum rounded to cents; "0" for none."""
    if not amounts:
        return "0"
    total = "0"
    for amount in amounts:
        total = f"{float(total) + float(amount):.2f}"
    return total


def render_costs(rollup_path: str, pricing_path: str, indent: str) -> None:
    """Print :func:`render_cost_block`'s lines for one roll-up."""
    for line in render_cost_block(rollup_path, pricing_path, indent):
        print(line)
