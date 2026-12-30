"""
providers.py — GET /providers for the pgai-agent-kanban operator API.

The read-only twin of ``provider-status.sh --json``: each agent provider named
in ``kanban.cfg [providers] available``, the active one marked, with its CLI
path and version, its login state and method, the model and effort a dispatch
would use, whether its CLI is on the PATH the scheduled wakes run with, any
usage-limit pause in force, and the agent sessions of it running now; and, for the root, which scheduler
drives it and in what state.

Everything comes from ``pgai_agent_kanban.ops.provider_status.provider_status``,
the function the verb reports through, called in process; the body is the
object ``provider-status.sh --json`` prints. The tools are asked in the
environment a wake on the server's kanban root gives them (its ``shell-env``,
``claude-env`` and ``secrets`` loaded first). Only the login state and a
method from a fixed vocabulary are reported -- never an account name, an
email address or any part of a credential. No model is called and nothing is
written.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from pgai_agent_kanban.ops import provider_status as ps

from ..dependencies import route_kanban_root, warn_unknown_query_params

__all__ = ["ProvidersResponse", "router"]

router = APIRouter(tags=["providers"])


class ResolvedSetting(BaseModel):
    """A model or effort value (``null``: none set) and where it came from."""

    value: str | None
    source: str


class ResolvedWithRoles(ResolvedSetting):
    """The section default plus each role whose value differs from it."""

    roles: dict[str, ResolvedSetting]


class ProviderLogin(BaseModel):
    """Login state and method; the method is ``null`` unless logged in."""

    state: str
    method: str | None


class ProviderSession(BaseModel):
    """One running agent session of the provider."""

    role: str
    task_id: str
    pid: int


class ProviderSessions(BaseModel):
    """How many agent sessions of the provider run now, and which."""

    count: int
    running: list[ProviderSession]


class ProviderSchedulerPath(BaseModel):
    """Whether the provider's CLI is on the PATH the scheduled wakes run with."""

    found: bool | None
    source: str | None
    remedy: str | None


class ProvidersScheduler(BaseModel):
    """Which scheduler drives the root and its state (the ``scheduler:`` line of the text report)."""

    kind: str
    running: bool | None
    pid: int | None
    last_fired_at: str | None
    last_fired_age_seconds: int | None
    path_read: bool
    reason: str | None


class ProviderEntry(BaseModel):
    """One provider as a wake sees it."""

    name: str
    active: bool
    installed: bool
    #: ``found``, ``missing``, or ``unknown`` when the wake environment could not be loaded.
    tool_state: str
    path: str | None
    version: str | None
    ready: bool
    paused_until: str | None
    scheduler_path: ProviderSchedulerPath
    login: ProviderLogin
    model: ResolvedWithRoles
    effort: ResolvedWithRoles
    sessions: ProviderSessions


class ProvidersResponse(BaseModel):
    """GET /providers body: the ``provider-status.sh --json`` object."""

    active: str
    available: list[str]
    ok: bool
    providers: list[ProviderEntry]
    scheduler: ProvidersScheduler
    warnings: list[str]


@router.get(
    "/providers",
    summary="Each agent provider as a wake sees it: CLI, login, model, effort, running sessions",
    response_model=ProvidersResponse,
    response_description="JSON body with active, available, ok, providers, scheduler and warnings.",
)
def get_providers(
    request: Request,
    warnings: list[str] = Depends(warn_unknown_query_params),
) -> JSONResponse:
    """Report every available agent provider as a wake on the server's root sees it.

    The REST twin of ``provider-status.sh --json``. Both report through
    ``pgai_agent_kanban.ops.provider_status.provider_status`` and the body
    carries the same keys and values that verb prints; ``warnings`` is the
    report's own warnings followed by one per unknown query parameter.
    Read-only, and no model is called. The route takes no query parameters.

    Where the CLI exits 3 because the active provider is not installed,
    not logged in (for a key-based Codex provider: its key variable unset
    or empty), its CLI is not on the scheduler's PATH, or it is paused at
    its usage limit, the route still answers 200: ``ok`` is ``false``.
    ``paused_until`` is the ``resumes_at`` of a provider's usage-limit
    pause while it is in force (``provider-pause/<provider>.pause``, read
    and left in place), the provider then not ``ready``; ``null`` with no
    pause in force. A provider whose CLI is not on
    the wake's PATH is reported with ``installed: false``, ``tool_state``
    ``missing`` and login state ``not-installed``. When the wake
    environment could not be loaded (a syntax error in ``claude-env`` or
    ``secrets``, or the script that loads it not finishing in time) no CLI
    is looked for: ``installed`` is ``false``, ``tool_state`` and the login
    state are ``unknown``, and one ``warnings`` entry says why (for a
    refusal its error key, message and remedy, never a line of the file).
    ``tool_state`` is ``found`` exactly when ``installed`` is ``true``.

    A key-based Codex provider -- the Codex configuration file a wake
    reads (``$CODEX_HOME/config.toml``, else ``~/.codex/config.toml``)
    has a top-level ``model_provider`` naming a
    ``[model_providers.<id>]`` table with a non-empty ``env_key`` -- has
    no Codex login: its login state is ``key-provider`` with ``method``
    ``null``, and it counts as signed in, so can be ``ready``, when the
    variable ``env_key`` names is set and non-empty in the wake
    environment. Only whether that variable is set is asked, never its
    value, and no server is contacted.

    ``scheduler_path`` says whether the CLI is also on the PATH the
    scheduled wakes run with (the crontab job line's ``PATH=`` with the
    root's ``shell-env`` sourced over it, or the bundled scheduler's
    environment): ``found`` is ``null`` when that PATH could not be read
    (``scheduler.reason`` says why), ``source`` is ``crontab`` or
    ``bundled scheduler``, and ``remedy`` is the ``shell-env`` line
    (``export PATH="<folder>:$PATH"``) when the CLI is installed but not
    found there -- the provider is then not ``ready``.

    ``scheduler`` states which scheduler drives the root: ``kind`` is
    ``crontab``, ``bundled scheduler`` or ``none``; for the bundled
    scheduler ``running`` and ``pid`` say whether its ``pseudocron.py``
    runs (both ``null`` for the other kinds), and ``last_fired_at`` /
    ``last_fired_age_seconds`` date the last ``fired`` line of
    ``logs/pseudocron.log`` (``null`` when there is none). ``path_read``
    is whether the scheduled wakes' PATH was read and ``reason`` why it
    was not. No scheduler set up, or a bundled scheduler set up and not
    running, is a state stated here, never a ``warnings`` entry; only a
    PATH that cannot be read for a fault (the root's ``shell-env``
    failing to apply) is also a warning.

    Response body (200)::

        {"active": str,                  # [providers] active
         "available": [str, ...],        # [providers] available
         "ok": bool,                     # the active provider is ready
         "providers": [
           {"name": str, "active": bool, "installed": bool,
            "tool_state": "found"|"missing"|"unknown",
            "path": str|null, "version": str|null, "ready": bool,
            "paused_until": str|null,
            "scheduler_path": {"found": bool|null, "source": str|null,
                               "remedy": str|null},
            "login": {"state": "logged-in"|"logged-out"|"unknown"|"not-installed"
                               |"key-provider",
                      "method": str|null},
            "model": {"value": str|null, "source": str,
                      "roles": {role: {"value": str|null, "source": str}}},
            "effort": {"value": str|null, "source": str,
                       "roles": {role: {"value": str|null, "source": str}}},
            "sessions": {"count": int,
                         "running": [{"role": str, "task_id": str, "pid": int}]}}],
         "scheduler": {"kind": "crontab"|"bundled scheduler"|"none",
                       "running": bool|null, "pid": int|null,
                       "last_fired_at": str|null,
                       "last_fired_age_seconds": int|null,
                       "path_read": bool, "reason": str|null},
         "warnings": [str, ...]}
    """
    body = ps.provider_status(route_kanban_root(request)).to_dict()
    body["warnings"] = [*body["warnings"], *warnings]
    return JSONResponse(content=body, status_code=200)
