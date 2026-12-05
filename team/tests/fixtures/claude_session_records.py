"""
claude_session_records.py -- fake Claude CLI session records for tests.

Builds the on-disk layout ``pgai_agent_kanban.lib.claude_session_usage``
reads, under a config directory the test owns (point ``CLAUDE_CONFIG_DIR``
at it; never the operator's own):

    <config dir>/projects/<project dir>/<session id>.jsonl
    <config dir>/projects/<project dir>/<session id>/subagents/agent-<id>.jsonl
    <config dir>/projects/<project dir>/<session id>/subagents/agent-<id>.meta.json

Lines carry only the fields the readers use, shaped as the CLI writes them:
an assistant line's ``message.content`` holds its content blocks (one block
per line, a turn's lines sharing one ``message.id``).

Public API:
    assistant_line(msg_id, model=..., input=0, output=0, cache_read=0,
                   write_5m=0, write_1h=0, split=True, content=None) -> dict
    text_block(text) -> dict
    tool_use_block(block_id, name, tool_input=None) -> dict
    cost_state_line(total_cost_usd) -> dict
    Subagent(agent_id, agent_type, lines)
    write_session(config_dir, session_id, wrapper_lines, subagents=(),
                  project_dir=...) -> pathlib.Path
"""

from __future__ import annotations

import dataclasses
import json
import pathlib
from collections.abc import Sequence
from typing import Any

#: The project directory name the records sit under (the CLI names it after the working directory).
DEFAULT_PROJECT_DIR = "-home-operator-project"


def assistant_line(
    msg_id: str | None,
    *,
    model: str = "claude-sonnet-4-6",
    input: int = 0,  # noqa: A002 - the usage field's own name
    output: int = 0,
    cache_read: int = 0,
    write_5m: int = 0,
    write_1h: int = 0,
    split: bool = True,
    content: Sequence[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """One assistant transcript line. *split* False leaves out ``usage.cache_creation``.

    *content* None writes no ``message.content``; else its blocks
    (:func:`text_block`, :func:`tool_use_block`).
    """
    usage: dict[str, Any] = {
        "input_tokens": input,
        "output_tokens": output,
        "cache_read_input_tokens": cache_read,
        "cache_creation_input_tokens": write_5m + write_1h,
    }
    if split:
        usage["cache_creation"] = {"ephemeral_5m_input_tokens": write_5m, "ephemeral_1h_input_tokens": write_1h}
    message: dict[str, Any] = {"model": model, "role": "assistant", "type": "message", "usage": usage}
    if msg_id is not None:
        message["id"] = msg_id
    if content is not None:
        message["content"] = list(content)
    return {"type": "assistant", "message": message}


def text_block(text: str) -> dict[str, Any]:
    """One ``text`` content block."""
    return {"type": "text", "text": text}


def tool_use_block(block_id: str, name: str, tool_input: dict[str, Any] | None = None) -> dict[str, Any]:
    """One ``tool_use`` content block: a call of tool *name* with *tool_input*."""
    return {"type": "tool_use", "id": block_id, "name": name, "input": dict(tool_input or {})}


def cost_state_line(total_cost_usd: float) -> dict[str, Any]:
    """One ``cost-state`` line carrying *total_cost_usd*."""
    return {"type": "cost-state", "totalCostUSD": total_cost_usd, "modelUsage": {}}


@dataclasses.dataclass(frozen=True)
class Subagent:
    """One subagent record: *agent_type* None writes no ``.meta.json``."""

    agent_id: str
    agent_type: str | None
    lines: Sequence[dict[str, Any] | str]


def _write_lines(path: pathlib.Path, lines: Sequence[dict[str, Any] | str]) -> None:
    """Write *lines* as JSONL; a str line is written verbatim (a malformed line)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    text = "".join((line if isinstance(line, str) else json.dumps(line)) + "\n" for line in lines)
    path.write_text(text, encoding="utf-8")


def write_session(
    config_dir: pathlib.Path,
    session_id: str,
    wrapper_lines: Sequence[dict[str, Any] | str] | None,
    subagents: Sequence[Subagent] = (),
    project_dir: str = DEFAULT_PROJECT_DIR,
) -> pathlib.Path:
    """Write one session's records under *config_dir*; return its ``projects`` directory.

    *wrapper_lines* None writes no wrapper record (subagent records only).
    """
    project = config_dir / "projects" / project_dir
    if wrapper_lines is not None:
        _write_lines(project / f"{session_id}.jsonl", wrapper_lines)
    subagent_dir = project / session_id / "subagents"
    for agent in subagents:
        _write_lines(subagent_dir / f"agent-{agent.agent_id}.jsonl", agent.lines)
        if agent.agent_type is not None:
            meta = {"agentType": agent.agent_type, "description": "fixture", "spawnDepth": 1}
            (subagent_dir / f"agent-{agent.agent_id}.meta.json").write_text(json.dumps(meta), encoding="utf-8")
    return config_dir / "projects"
