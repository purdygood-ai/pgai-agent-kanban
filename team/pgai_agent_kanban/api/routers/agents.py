"""
agents.py — GET /agents for the pgai-agent-kanban operator API.

Lists the installed version's provider agent files, staged by install.sh and
upgrade.sh in ``<kanban_root>/subagents/`` (one ``<name>.md`` per agent and
the ``MANIFEST.txt`` naming them): for each provider, its agent home and every
staged agent file with its state against that home (``new``, ``same`` or
``changed``).

Everything comes from ``pgai_agent_kanban.lib.agents_install``, the module the
install-agents verb lists through, called in process: ``list_agents`` reads
the staging directory and compares each file with its provider home, and
``to_dict`` is the object ``render_list_json`` prints for the verb's
``--list --json``. Each home resolves from this server process's environment
through ``provider_agents_home``: claude ``$CLAUDE_CONFIG_DIR/agents`` (default
``$HOME/.claude/agents``), codex ``$CODEX_HOME/agents`` (default
``$HOME/.codex/agents``).

A staging path, manifest or provider home the module refuses — ``subagents``
existing but not a directory, lying beneath a path that is not a directory or
beneath a directory that cannot be searched, a ``MANIFEST.txt`` that cannot be
read, a staged agent's home copy beneath a directory that cannot be
searched, or any other path the listing cannot read (a staged or home agent
file that cannot be read, say) — answers 422 with the module's own ``error``, ``message`` and
``remedy`` plus ``warnings``, as the verb prints the same refusal and exits 2.

The route only reads. It never writes, creates or removes anything under the
staging directory or any provider home, and it does not skip a provider whose
CLI binary is missing from the server's PATH. Deploying is the CLI verb's.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from pgai_agent_kanban.lib import agents_install

from ..adapter import HTTP_UNPROCESSABLE_ENTITY
from ..dependencies import route_kanban_root, warn_unknown_query_params

__all__ = ["AgentsRefusal", "AgentsResponse", "router"]

router = APIRouter(tags=["agents"])


class AgentListEntry(BaseModel):
    """One staged agent file compared with its provider home."""

    name: str
    state: str


class AgentProviderListing(BaseModel):
    """One provider: its agent home and the staged agent files for it."""

    agents: list[AgentListEntry]
    home: str
    provider: str


class AgentsResponse(BaseModel):
    """GET /agents body: the agents module's list plus ``warnings``."""

    providers: list[AgentProviderListing]
    source: str
    warnings: list[str]


class AgentsRefusal(BaseModel):
    """GET /agents refusal: the agents module's own dual-channel triple."""

    error: str
    message: str
    remedy: str
    warnings: list[str]


@router.get(
    "/agents",
    summary="The installed version's provider agent files, with their state in each provider home",
    response_model=AgentsResponse,
    responses={
        HTTP_UNPROCESSABLE_ENTITY: {
            "model": AgentsRefusal,
            "description": (
                "The agents module refused the staging path, its manifest or a provider home: "
                "agents_install.source_not_directory (the path is not a directory), "
                "agents_install.source_beneath_file (it lies beneath a path that is not a directory), "
                "agents_install.source_unsearchable (it lies beneath a directory that cannot be searched), "
                "agents_install.manifest_unreadable (MANIFEST.txt cannot be read), "
                "agents_install.home_unsearchable (a staged agent's provider home copy lies beneath a "
                "directory that cannot be searched) or agents_install.path_unreadable (any other path "
                "the listing reads, such as a staged or home agent file, cannot be read; the message "
                "names that path)."
            ),
        }
    },
    response_description="JSON body with source, providers (each with agents, home and provider) and warnings.",
)
def get_agents(
    request: Request,
    warnings: list[str] = Depends(warn_unknown_query_params),
) -> JSONResponse:
    """List every staged provider agent file, per provider.

    The REST twin of ``install-agents.sh --list --json``. Both list through
    ``pgai_agent_kanban.lib.agents_install.list_agents`` and the body carries
    the same keys and values that verb prints, plus ``warnings``. Read-only:
    nothing is created or written in the staging directory or any provider
    home. The route takes no query parameters.

    The staging directory is ``<kanban_root>/subagents``; its agents are the
    names ``MANIFEST.txt`` lists whose ``<name>.md`` is staged, in manifest
    order. Each provider home is resolved from the server's environment.

    Response body (200)::

        {"source": str,                 # absolute staging directory path
         "providers": [                 # claude, then codex
           {"provider": str,
            "home": str,                # absolute provider agent home
            "agents": [                 # manifest order
              {"name": str,
               "state": "new"|"same"|"changed"}]}],
         "warnings": [str, ...]}

    With no staging directory or manifest under the root, every provider is
    listed with ``"agents": []`` and the status is 200.

    Response body on refusal (422)::

        {"error": str, "message": str, "remedy": str, "warnings": [str, ...]}

    The agents module's own triple: ``agents_install.source_not_directory``
    when ``subagents`` exists but is not a directory,
    ``agents_install.source_beneath_file`` when it lies beneath an existing
    path that is not a directory, ``agents_install.source_unsearchable`` when
    a directory above it cannot be searched, so it cannot be checked,
    ``agents_install.manifest_unreadable`` when ``MANIFEST.txt`` exists but
    cannot be read, ``agents_install.home_unsearchable`` when a staged
    agent's copy in a provider home cannot be checked because a directory
    above it cannot be searched, and ``agents_install.path_unreadable`` when
    any other path the listing reads -- a staged or home agent file, say --
    cannot be read; its message names the path the operating system
    reported.
    """
    kanban_root = route_kanban_root(request)
    try:
        listing = agents_install.list_agents(kanban_root / agents_install.STAGING_DIR)
    except agents_install.AgentsUsageError as exc:
        # BLOCK-WORTHY: relays the agents module's own usage refusal (censused
        # at the CLI's shared usage emitter, provider-install-usage-01). A
        # staging path that is not a directory, lies beneath a non-directory
        # or an unsearchable directory, or whose manifest cannot be read, or
        # a provider home that cannot be searched, has no listing to return.
        return JSONResponse(
            content={
                "error": exc.error,
                "message": exc.message,
                "remedy": exc.remedy,
                "warnings": warnings,
            },
            status_code=HTTP_UNPROCESSABLE_ENTITY,
        )

    body = listing.to_dict()
    return JSONResponse(
        content={
            "providers": body["providers"],
            "source": body["source"],
            "warnings": warnings,
        },
        status_code=200,
    )
