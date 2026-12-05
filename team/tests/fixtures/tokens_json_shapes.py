"""
tokens_json_shapes.py
=====================
A task's tokens.json in both shapes, built from the same provider calls, for
the tests of the readers that must read both alike.

* **Dispatch shape** -- ``write_dispatch_shape`` writes the file through the
  real writer, ``pgai_agent_kanban.lib.token_capture.write_tokens_record``,
  one call per usage record: top-level totals that sum every call, one
  ``dispatches`` entry per call, and ``captured``/``reason`` when the latest
  call failed.
* **Old shape** -- ``old_shape`` is that record without the keys only the
  dispatch shape carries (``dispatches``, ``captured``, ``reason``): the same
  top-level totals as a file written before the list existed.
* **Scripted shape** -- ``write_scripted_shape`` writes the record of a CM
  operation the wake ran itself, through the real scripted path
  (``pgai_agent_kanban.cm.scripted_run.write_scripted_tokens_record``):
  provider ``script``, cost 0.0, an empty ``model_usage`` and one
  ``dispatches`` entry.
* **Scripted-then-diagnosed shape** -- ``write_scripted_then_diagnosed_shape``
  is that record with a diagnosis call merged after it the way the wake
  merges any provider call: two ``dispatches`` entries, the script's first,
  the real provider on top and ``invocations`` 2.

The usage records are what the provider parse prints: ``per_model_call`` (a
claude response with a cost and a per-model map), ``flat_call`` (token counts
and no cost) and ``FAILED_CALL`` (a call that left no usage).
"""

from __future__ import annotations

import json
import pathlib

from pgai_agent_kanban.cm.scripted_run import write_scripted_tokens_record
from pgai_agent_kanban.lib.token_capture import write_tokens_record

#: The usage record of a call that left no usage (a kill or a failed parse).
FAILED_CALL = {"captured": False, "reason": "killed by the per-task timeout before its own capture ran"}

#: The keys only a dispatch-shape tokens.json carries.
DISPATCH_ONLY_KEYS = ("dispatches", "captured", "reason")

#: The timestamp every call is written with.
DEFAULT_NOW = "2026-05-17T12:00:00Z"


def per_model_call(
    model: str = "claude-sonnet-4-6",
    cost_usd: float = 0.25,
    input_tokens: int = 10,
    output_tokens: int = 20,
    cache_creation_input_tokens: int = 3,
    cache_read_input_tokens: int = 400,
) -> dict:
    """The usage record of one captured call with a CLI cost, all of it under *model*."""
    counts = {
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "cache_creation_input_tokens": cache_creation_input_tokens,
        "cache_read_input_tokens": cache_read_input_tokens,
    }
    return {
        **counts,
        "canonical_model_id": model,
        "total_cost_usd": float(cost_usd),
        "model_usage": {model: {**counts, "cost_usd": float(cost_usd)}},
    }


def flat_call(
    input_tokens: int = 1000,
    output_tokens: int = 200,
    cache_creation_input_tokens: int = 0,
    cache_read_input_tokens: int = 50,
) -> dict:
    """The usage record of one captured call with token counts and no cost (the flat schema)."""
    return {
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "cache_creation_input_tokens": cache_creation_input_tokens,
        "cache_read_input_tokens": cache_read_input_tokens,
        "canonical_model_id": "",
        "total_cost_usd": None,
        "model_usage": None,
    }


def write_dispatch_shape(
    tokens_json: pathlib.Path,
    calls: list[dict],
    *,
    model: str = "claude-sonnet-4-6",
    agent: str = "coder",
    rc_version: str = "v1.0.0",
    elapsed_seconds: int = 30,
    now: str = DEFAULT_NOW,
) -> dict:
    """Write *calls* into *tokens_json* through the real writer, one call each, and return the file, parsed.

    Each call gets the session id ``session-<n>`` (n from 1), exit status 0
    when captured and 1 when failed, and *elapsed_seconds*; the parent
    folder is created when absent.
    """
    tokens_json.parent.mkdir(parents=True, exist_ok=True)
    for number, usage in enumerate(calls, start=1):
        failed = usage.get("captured") is False
        write_tokens_record(
            usage,
            tokens_json,
            model,
            "claude",
            agent,
            elapsed_seconds,
            rc_version,
            "",
            now=now,
            session_id=f"session-{number}",
            exit_code=1 if failed else 0,
            warn=lambda line: None,
        )
    return json.loads(tokens_json.read_text(encoding="utf-8"))


def write_scripted_shape(
    tokens_json: pathlib.Path,
    *,
    rc_version: str = "v1.0.0",
    elapsed_seconds: int = 30,
    exit_code: int = 0,
    now: str = DEFAULT_NOW,
) -> dict:
    """Write a scripted run's record into *tokens_json* through the real scripted path and return the file, parsed.

    The operation script exited *exit_code* after *elapsed_seconds*; the
    parent folder is created when absent.
    """
    write_scripted_tokens_record(tokens_json, rc_version, elapsed_seconds, exit_code, now=now)
    return json.loads(tokens_json.read_text(encoding="utf-8"))


def write_scripted_then_diagnosed_shape(
    tokens_json: pathlib.Path,
    diagnosis: dict | None = None,
    *,
    provider: str = "claude",
    model: str = "claude-sonnet-4-6",
    rc_version: str = "v1.0.0",
    script_exit_code: int = 1,
    elapsed_seconds: int = 30,
    now: str = DEFAULT_NOW,
) -> dict:
    """Write a scripted run that exited *script_exit_code*, then merge the diagnosis call *diagnosis*; return the file.

    *diagnosis* is the call's usage record (default ``per_model_call(model)``),
    merged through ``write_tokens_record`` as the wake merges a provider
    call: *provider*, agent ``cm``, session id ``diagnosis-session``, exit
    status 0 when captured and 1 when failed, and *elapsed_seconds*.
    """
    usage = per_model_call(model) if diagnosis is None else diagnosis
    write_scripted_shape(
        tokens_json, rc_version=rc_version, elapsed_seconds=elapsed_seconds, exit_code=script_exit_code, now=now
    )
    write_tokens_record(
        usage,
        tokens_json,
        model,
        provider,
        "cm",
        elapsed_seconds,
        rc_version,
        "",
        now=now,
        session_id="diagnosis-session",
        exit_code=1 if usage.get("captured") is False else 0,
        pricing={},
        warn=lambda line: None,
    )
    return json.loads(tokens_json.read_text(encoding="utf-8"))


def old_shape(record: dict) -> dict:
    """*record* without the dispatch-only keys: the same top-level totals in the old shape."""
    return {key: value for key, value in record.items() if key not in DISPATCH_ONLY_KEYS}


def write_record(tokens_json: pathlib.Path, record: dict) -> pathlib.Path:
    """Write *record* to *tokens_json* as the writer formats it, creating the parent folder; return the path."""
    tokens_json.parent.mkdir(parents=True, exist_ok=True)
    tokens_json.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    return tokens_json
