"""
provider_status.py -- what each agent provider looks like to a wake: its
command-line tool, its login, the model and effort a dispatch would use, and
the agent sessions of it running now.

One function, :func:`provider_status`, answers for every provider named in
``kanban.cfg [providers] available`` (the active one added when the list
leaves it out). ``scripts/provider-status.sh`` prints its report as text or
JSON through this module's command line; any other surface calls the
function in process and renders the same :class:`ProvidersReport`.

Per provider
------------
tool      The provider's CLI (``claude``, ``codex``; any other provider
          name is taken as its own binary) found on the PATH a wake has,
          and the version its ``--version`` prints. Not found on that PATH
          reads as not installed -- a fact of the report, never an error.
scheduler Whether the tool is also on the PATH the scheduled wakes run
          with (:mod:`pgai_agent_kanban.ops.scheduler_path`: the crontab
          job line's ``PATH=`` with ``shell-env`` sourced over it, or the
          bundled scheduler's environment). A tool found on the caller's
          PATH and not on the scheduler's leaves the provider not ready,
          with the ``shell-env`` line that fixes it as the remedy. When
          the scheduler's PATH cannot be read, a warning says why and the
          tool is judged on the caller's PATH alone.
login     ``logged-in``, ``logged-out`` or ``unknown`` (``not-installed``
          when there is no tool), and the method, asked through the tool's
          own status command: ``claude auth status --json`` (its
          ``loggedIn`` and ``authMethod`` fields), ``codex login status``
          (its ``Logged in using ...`` / ``Not logged in`` line). A
          provider with no known status command, a command that fails
          without saying, or one that does not answer within
          :data:`PROBE_TIMEOUT_SECONDS`, reads as ``unknown``.
model     The model each role's dispatch would run on: for the active
          provider ``PGAI_<ROLE>_MODEL`` when the wake environment exports
          it, else the role's key in ``[models.<provider>]``, else that
          section's ``default``, else the provider CLI's own default.
          Reported as the section default plus each role that differs from
          it. The exported overrides count for the active provider only:
          that is the provider a wake's dispatch uses them for, and a wake
          exports them from the active provider's own section.
effort    The reasoning effort, resolved the same way from
          ``PGAI_<ROLE>_EFFORT`` (active provider only) and
          ``[providers] llm_effort``; no value means the provider's own
          default.
sessions  The agent sessions of this provider running now, with role and
          task ID: the liveness records under ``locks/task-liveness/``
          judged against this host's process table by
          ``pgai_agent_kanban.container.lifecycle.list_agent_sessions``,
          the reader ``container-status.sh`` uses against the container's
          table.

The wake's environment
----------------------
Every question is put to the tool in the environment a wake gives it:
``scripts/lib/wake_env_exec.sh`` (beside this package in the same tree)
sources the root's ``shell-env``, ``claude-env`` and ``secrets`` the way the
wake bootstrap does before it runs the tool, so a token exported from
``secrets`` counts as it does for a dispatch. Only ``PATH`` and the
``PGAI_<ROLE>_MODEL`` / ``PGAI_<ROLE>_EFFORT`` overrides are read back from
that environment. When ``PGAI_PROVIDER_TOOL_PATH`` is set and not blank,
the tools are looked up on that colon-separated path instead of the wake
environment's ``PATH`` (the test suite points it at a directory of stubs, or
at an empty one, so no test reaches a real provider CLI); a tool found there
is still run in the wake's environment.

No credential is reported
-------------------------
Nothing a status command prints reaches the report as text: the login is
reduced to its state and to a method drawn from a fixed vocabulary
(:data:`CLAUDE_AUTH_METHODS`, the codex methods ``chatgpt``, ``api-key``,
``access-token``), anything else reading as ``other``; the version is the
version number alone. An account name, an email address and any part of a
key or token are therefore never printed. No model is called.

Command line
------------
``python3 -m pgai_agent_kanban.ops.provider_status status [--json]
[--kanban-root DIR]`` prints the report. Exit codes: 0 when the active
provider is ready (installed, logged in, and on the scheduler's PATH when
that PATH can be read), 3 when it is not (not installed, logged out, its
login unknown, or its tool not on the scheduler's PATH), 2 on a usage
error -- including no ``--kanban-root`` with neither
``PGAI_AGENT_KANBAN_ROOT_PATH`` nor ``KANBAN_ROOT`` set
(``provider_status.kanban_root_unset``, error / message / remedy on
stderr).

``python3 -m pgai_agent_kanban.ops.provider_status summary [--kanban-root
DIR]`` prints :func:`render_summary` -- one line per provider, the
``== providers ==`` section of ``why.sh --details`` -- and exits 0 whatever
the providers' state (2 on a usage error).

Public API
----------
    provider_status(kanban_root, *, runner=None, processes=None, scheduler=None) -> ProvidersReport
    render_text(report) -> str
    render_summary(report) -> str
    host_processes(proc_root="/proc") -> list[Process]
    WakeEnvRunner(kanban_root, script=None)
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
from collections.abc import Iterable, Mapping, Sequence
from typing import Protocol

# Started by file path (python3 .../ops/provider_status.py) there is no
# parent package: put the package root this file sits in -- the directory
# holding pgai_agent_kanban/ -- at the front of sys.path so the imports
# below resolve from the same tree, never another. Imported as a package
# member, sys.path is left untouched.
if not __package__:
    _OWN_PACKAGE_ROOT = str(pathlib.Path(__file__).resolve().parents[2])
    if _OWN_PACKAGE_ROOT not in sys.path:
        sys.path.insert(0, _OWN_PACKAGE_ROOT)

from pgai_agent_kanban.container.lifecycle import AgentSession, Process, list_agent_sessions  # noqa: E402
from pgai_agent_kanban.env import resolve_kanban_root  # noqa: E402
from pgai_agent_kanban.lib import ini  # noqa: E402
from pgai_agent_kanban.lib.active_provider import read_active_provider  # noqa: E402
from pgai_agent_kanban.lib.error_contract import emit_error_contract, module_file_command  # noqa: E402
from pgai_agent_kanban.lib.subcommand_cli import subcommand_main  # noqa: E402
from pgai_agent_kanban.ops.scheduler_path import SchedulerPath, read_scheduler_path, shell_env_remedy  # noqa: E402

__all__ = [
    "CLAUDE_AUTH_METHODS",
    "DEFAULT_AVAILABLE",
    "EXIT_NOT_READY",
    "EXIT_OK",
    "EXIT_USAGE",
    "LOGIN_LOGGED_IN",
    "LOGIN_LOGGED_OUT",
    "LOGIN_NOT_INSTALLED",
    "LOGIN_UNKNOWN",
    "PROBE_TIMEOUT_SECONDS",
    "ROLES",
    "ProbeResult",
    "ProviderStatus",
    "ProvidersReport",
    "Resolved",
    "WakeEnvRunner",
    "host_processes",
    "main",
    "TOOL_PATH_ENV",
    "provider_status",
    "render_summary",
    "render_text",
]

EXIT_OK = 0
EXIT_USAGE = 2
EXIT_NOT_READY = 3

LOGIN_LOGGED_IN = "logged-in"
LOGIN_LOGGED_OUT = "logged-out"
LOGIN_UNKNOWN = "unknown"
LOGIN_NOT_INSTALLED = "not-installed"

#: The roles a dispatch resolves a model and an effort for.
ROLES: tuple[str, ...] = ("pm", "coder", "writer", "tester", "cm", "po")

#: ``[providers] available`` when kanban.cfg does not set it.
DEFAULT_AVAILABLE: tuple[str, ...] = ("claude", "codex")

#: Seconds each tool question may take before its answer reads as unknown.
PROBE_TIMEOUT_SECONDS = 30

#: Set and not blank: the colon-separated path :class:`WakeEnvRunner` looks
#: the provider tools up on, in place of the wake environment's ``PATH``.
TOOL_PATH_ENV = "PGAI_PROVIDER_TOOL_PATH"

#: ``authMethod`` values of ``claude auth status`` reported as they are;
#: any other value is reported as ``other``, so a value the CLI fills with
#: account details is never printed.
CLAUDE_AUTH_METHODS = frozenset(
    {
        "oauth",
        "oauth_token",
        "claude.ai",
        "claudeai",
        "api_key",
        "apikey",
        "console",
        "bedrock",
        "vertex",
        "foundry",
    }
)

_METHOD_OTHER = "other"
_VERSION_RE = re.compile(r"(?<![\w.])v?(\d+(?:\.\d+)+(?:[-+][0-9A-Za-z.]+)?)(?![\w])")
_VERSION_MAX = 40
_CODEX_LOGGED_OUT_RE = re.compile(r"\bnot\s+logged\s+in\b", re.IGNORECASE)
_CODEX_LOGGED_IN_RE = re.compile(r"\blogged\s+in\b(?:\s+using\s+(?P<how>[^\n]*))?", re.IGNORECASE)
_PROVIDER_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]*$")
_WAKE_ENV_SCRIPT = pathlib.PurePosixPath("scripts") / "lib" / "wake_env_exec.sh"


# ---------------------------------------------------------------------------
# Data
# ---------------------------------------------------------------------------


@dataclasses.dataclass(frozen=True)
class ProbeResult:
    """One finished tool question: its exit status and its output."""

    returncode: int
    stdout: str
    stderr: str


@dataclasses.dataclass(frozen=True)
class Resolved:
    """A model or effort value and where it came from (``""`` value: none set)."""

    value: str
    source: str

    def to_dict(self) -> dict:
        """``{"value": str | None, "source": str}``; an empty value is ``None``."""
        return {"value": self.value or None, "source": self.source}


@dataclasses.dataclass(frozen=True)
class ProviderStatus:
    """Everything the report says about one provider."""

    name: str
    active: bool
    installed: bool
    path: str | None
    version: str | None
    login_state: str
    login_method: str | None
    model: Resolved
    role_models: Mapping[str, Resolved]
    effort: Resolved
    role_efforts: Mapping[str, Resolved]
    sessions: tuple[AgentSession, ...]
    #: The tool found on the scheduled wakes' PATH: True or False, None when
    #: that PATH could not be read.
    on_scheduler_path: bool | None = None
    #: Where that PATH was read from (``crontab``, ``bundled scheduler``), or "".
    scheduler_source: str = ""

    @property
    def missing_from_scheduler(self) -> bool:
        """True when the tool is on the caller's PATH and not on the scheduler's."""
        return self.installed and self.on_scheduler_path is False

    @property
    def scheduler_remedy(self) -> str | None:
        """The ``shell-env`` line that puts the tool on the scheduler's PATH, when it is missing there."""
        if self.missing_from_scheduler and self.path:
            return shell_env_remedy(self.path)
        return None

    @property
    def ready(self) -> bool:
        """True when the tool is installed, logged in, and not missing from the scheduler's PATH."""
        return self.installed and self.login_state == LOGIN_LOGGED_IN and not self.missing_from_scheduler

    def to_dict(self) -> dict:
        """The provider as a JSON-ready dict (keys sorted by ``json.dumps``)."""
        return {
            "name": self.name,
            "active": self.active,
            "installed": self.installed,
            "path": self.path,
            "version": self.version,
            "ready": self.ready,
            "scheduler_path": {
                "found": self.on_scheduler_path,
                "source": self.scheduler_source or None,
                "remedy": self.scheduler_remedy,
            },
            "login": {"state": self.login_state, "method": self.login_method},
            "model": {
                **self.model.to_dict(),
                "roles": {role: value.to_dict() for role, value in self.role_models.items()},
            },
            "effort": {
                **self.effort.to_dict(),
                "roles": {role: value.to_dict() for role, value in self.role_efforts.items()},
            },
            "sessions": {
                "count": len(self.sessions),
                "running": [{"role": s.role, "task_id": s.task_id, "pid": s.pid} for s in self.sessions],
            },
        }


@dataclasses.dataclass(frozen=True)
class ProvidersReport:
    """The report :func:`provider_status` returns."""

    active: str
    available: tuple[str, ...]
    providers: tuple[ProviderStatus, ...]
    warnings: tuple[str, ...] = ()
    #: The root's ``shell-env`` a scheduler remedy names (text output only).
    shell_env: str = ""

    @property
    def ok(self) -> bool:
        """True when the active provider is ready (:attr:`ProviderStatus.ready`)."""
        return any(p.active and p.ready for p in self.providers)

    @property
    def exit_code(self) -> int:
        """:data:`EXIT_OK` when :attr:`ok`, else :data:`EXIT_NOT_READY`."""
        return EXIT_OK if self.ok else EXIT_NOT_READY

    def to_dict(self) -> dict:
        """The report as one JSON-ready object."""
        return {
            "active": self.active,
            "available": list(self.available),
            "ok": self.ok,
            "providers": [p.to_dict() for p in self.providers],
            "warnings": list(self.warnings),
        }


# ---------------------------------------------------------------------------
# Asking the tools, in the wake's environment
# ---------------------------------------------------------------------------


class ProbeRunner(Protocol):
    """How :func:`provider_status` reaches the wake environment."""

    def env_vars(self, names: Sequence[str]) -> dict[str, str]:
        """The named variables of the wake environment (``""`` when unset)."""

    def run(self, argv: Sequence[str], timeout: float) -> ProbeResult | None:
        """Run *argv* in the wake environment; ``None`` when it could not finish."""


class WakeEnvRunner:
    """Run tool questions through ``scripts/lib/wake_env_exec.sh``.

    *script* defaults to the copy in this package's own tree (the install's
    ``scripts/lib/`` beside ``pgai_agent_kanban/``), never another tree's.
    ``PATH`` reads as :data:`TOOL_PATH_ENV` from this process's own
    environment when that is set and not blank.
    """

    def __init__(self, kanban_root: os.PathLike | str, script: os.PathLike | str | None = None) -> None:
        self.kanban_root = str(kanban_root)
        own_tree = pathlib.Path(__file__).resolve().parents[2]
        self.script = str(script) if script is not None else str(own_tree / _WAKE_ENV_SCRIPT)

    def _call(self, args: Sequence[str], timeout: float) -> ProbeResult | None:
        try:
            done = subprocess.run(
                ["bash", self.script, *args],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                errors="replace",
                timeout=timeout,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            return None
        return ProbeResult(done.returncode, done.stdout, done.stderr)

    def env_vars(self, names: Sequence[str]) -> dict[str, str]:
        """The named variables as a wake on :attr:`kanban_root` sees them.

        Every name in *names* is a key; a variable that is unset, or every
        variable when the script cannot answer, reads as ``""``. ``PATH``
        reads as :data:`TOOL_PATH_ENV` when that is set and not blank.
        """
        result = self._call(["--vars", self.kanban_root, *names], PROBE_TIMEOUT_SECONDS)
        values = {name: "" for name in names}
        if result is None or result.returncode != 0:
            return values
        for line in result.stdout.splitlines():
            name, sep, value = line.partition("=")
            if sep and name in values:
                values[name] = value.strip()
        tool_path = os.environ.get(TOOL_PATH_ENV, "").strip()
        if tool_path and "PATH" in values:
            values["PATH"] = tool_path
        return values

    def run(self, argv: Sequence[str], timeout: float) -> ProbeResult | None:
        """Run *argv* in the wake environment of :attr:`kanban_root`.

        Returns its exit status and output, or ``None`` when it could not be
        started or did not finish within *timeout* seconds.
        """
        return self._call(["--exec", self.kanban_root, *argv], timeout)


def host_processes(proc_root: os.PathLike | str = "/proc") -> list[Process]:
    """This host's process table read from ``/proc``: pid and command line.

    Kernel threads (an empty command line) and processes that exit while
    the table is read are left out; an unreadable *proc_root* reads as an
    empty table.
    """
    processes = []
    try:
        entries = list(os.scandir(proc_root))
    except OSError:
        return []
    for entry in entries:
        if not entry.name.isdigit():
            continue
        try:
            raw = pathlib.Path(entry.path, "cmdline").read_bytes()
        except OSError:
            continue
        args = " ".join(part.decode("utf-8", "replace") for part in raw.split(b"\0") if part)
        if args:
            processes.append(Process(pid=int(entry.name), args=args))
    return processes


# ---------------------------------------------------------------------------
# Reading the answers (state and method only -- never the text)
# ---------------------------------------------------------------------------


def _version_of(result: ProbeResult | None) -> str | None:
    """The first version number ``--version`` printed, or ``None``."""
    if result is None:
        return None
    for line in (result.stdout + "\n" + result.stderr).splitlines():
        match = _VERSION_RE.search(line)
        if match and len(match.group(1)) <= _VERSION_MAX:
            return match.group(1)
    return None


def _claude_login(result: ProbeResult | None) -> tuple[str, str | None]:
    """State and method from ``claude auth status --json``."""
    if result is None:
        return LOGIN_UNKNOWN, None
    try:
        data = json.loads(result.stdout)
    except ValueError:
        return LOGIN_UNKNOWN, None
    if not isinstance(data, dict) or not isinstance(data.get("loggedIn"), bool):
        return LOGIN_UNKNOWN, None
    if not data["loggedIn"]:
        return LOGIN_LOGGED_OUT, None
    method = data.get("authMethod")
    if isinstance(method, str) and method.strip().lower() in CLAUDE_AUTH_METHODS:
        return LOGIN_LOGGED_IN, method.strip().lower()
    return LOGIN_LOGGED_IN, _METHOD_OTHER


def _codex_method(how: str | None) -> str:
    text = (how or "").lower()
    if "chatgpt" in text:
        return "chatgpt"
    if "api key" in text or "api-key" in text or "apikey" in text:
        return "api-key"
    if "access token" in text or "access-token" in text:
        return "access-token"
    return _METHOD_OTHER


def _codex_login(result: ProbeResult | None) -> tuple[str, str | None]:
    """State and method from ``codex login status``."""
    if result is None:
        return LOGIN_UNKNOWN, None
    text = result.stdout + "\n" + result.stderr
    if _CODEX_LOGGED_OUT_RE.search(text):
        return LOGIN_LOGGED_OUT, None
    match = _CODEX_LOGGED_IN_RE.search(text)
    if match:
        return LOGIN_LOGGED_IN, _codex_method(match.group("how"))
    return LOGIN_UNKNOWN, None


#: Each known provider's status command (after the tool path) and its reader.
_LOGIN_PROBES = {
    "claude": (("auth", "status", "--json"), _claude_login),
    "codex": (("login", "status"), _codex_login),
}


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------


def _available(cfg: pathlib.Path) -> tuple[str, ...]:
    raw = ini.read_line_value(cfg, "providers", "available")
    if raw is None or not raw.strip():
        return DEFAULT_AVAILABLE
    names: list[str] = []
    for name in raw.lower().split():
        if _PROVIDER_NAME_RE.match(name) and name not in names:
            names.append(name)
    return tuple(names) or DEFAULT_AVAILABLE


def _resolve_models(cfg: pathlib.Path, provider: str, env: Mapping[str, str]) -> tuple[Resolved, dict[str, Resolved]]:
    """The section default and each role whose model differs from it (*env*: the overrides in force)."""
    section = f"models.{provider}"
    default_value = (ini.read_line_value(cfg, section, "default") or "").strip()
    default = (
        Resolved(default_value, f"[{section}] default")
        if default_value
        else Resolved("", f"{provider} CLI default ([{section}] default is empty)")
    )
    roles: dict[str, Resolved] = {}
    for role in ROLES:
        env_name = f"PGAI_{role.upper()}_MODEL"
        if env.get(env_name):
            resolved = Resolved(env[env_name], f"{env_name} env")
        else:
            role_value = (ini.read_line_value(cfg, section, role) or "").strip()
            resolved = Resolved(role_value, f"[{section}] {role}") if role_value else default
        if resolved.value != default.value:
            roles[role] = resolved
    return default, roles


def _resolve_efforts(cfg: pathlib.Path, env: Mapping[str, str]) -> tuple[Resolved, dict[str, Resolved]]:
    """``[providers] llm_effort`` and each role *env* sets another effort for."""
    cfg_value = (ini.read_line_value(cfg, "providers", "llm_effort") or "").strip()
    default = Resolved(cfg_value, "[providers] llm_effort") if cfg_value else Resolved("", "provider default")
    roles: dict[str, Resolved] = {}
    for role in ROLES:
        env_name = f"PGAI_{role.upper()}_EFFORT"
        if env.get(env_name) and env[env_name] != default.value:
            roles[role] = Resolved(env[env_name], f"{env_name} env")
    return default, roles


def _env_names() -> list[str]:
    names = ["PATH"]
    for role in ROLES:
        names += [f"PGAI_{role.upper()}_MODEL", f"PGAI_{role.upper()}_EFFORT"]
    return names


# ---------------------------------------------------------------------------
# The report
# ---------------------------------------------------------------------------


def _one_provider(
    name: str,
    *,
    active: bool,
    cfg: pathlib.Path,
    env: Mapping[str, str],
    runner: ProbeRunner,
    sessions: Iterable[AgentSession],
    scheduler: SchedulerPath,
) -> ProviderStatus:
    path = shutil.which(name, path=env.get("PATH") or os.defpath)
    version = None
    state, method = LOGIN_NOT_INSTALLED, None
    if path:
        version = _version_of(runner.run([path, "--version"], PROBE_TIMEOUT_SECONDS))
        probe = _LOGIN_PROBES.get(name)
        if probe is None:
            state = LOGIN_UNKNOWN
        else:
            args, reader = probe
            state, method = reader(runner.run([path, *args], PROBE_TIMEOUT_SECONDS))
    overrides = env if active else {}
    model, role_models = _resolve_models(cfg, name, overrides)
    effort, role_efforts = _resolve_efforts(cfg, overrides)
    return ProviderStatus(
        name=name,
        active=active,
        installed=bool(path),
        path=path,
        version=version,
        login_state=state,
        login_method=method,
        model=model,
        role_models=role_models,
        effort=effort,
        role_efforts=role_efforts,
        sessions=tuple(s for s in sessions if s.provider == name),
        on_scheduler_path=(scheduler.which(name) is not None) if scheduler.readable else None,
        scheduler_source=scheduler.source,
    )


def provider_status(
    kanban_root: os.PathLike | str,
    *,
    runner: ProbeRunner | None = None,
    processes: Iterable[Process] | None = None,
    scheduler: SchedulerPath | None = None,
) -> ProvidersReport:
    """Report every available provider as a wake on *kanban_root* sees it.

    Args:
        kanban_root: The kanban root (its kanban.cfg, shell-env, secrets and
            ``locks/task-liveness/`` are read).
        runner: How tool questions reach the wake environment; default
            :class:`WakeEnvRunner` on *kanban_root*.
        processes: The process table running sessions are judged against;
            default :func:`host_processes`.
        scheduler: The PATH the scheduled wakes run with; default
            :func:`~pgai_agent_kanban.ops.scheduler_path.read_scheduler_path`
            on *kanban_root*. When it could not be read, ``warnings`` says
            why and each tool is judged on the wake environment's PATH alone.

    Returns:
        The :class:`ProvidersReport`: one :class:`ProviderStatus` per
        provider in ``[providers] available`` order, the active provider
        added at the end when the list leaves it out. Never raises for a
        missing tool, a failed status command or a missing kanban.cfg --
        each is a fact of the report (a missing kanban.cfg is also named in
        ``warnings``).
    """
    root = pathlib.Path(kanban_root)
    cfg = root / "kanban.cfg"
    runner = runner if runner is not None else WakeEnvRunner(root)
    warnings: list[str] = []
    active, warning = read_active_provider(root)
    if warning:
        warnings.append(warning)
    available = _available(cfg)
    names = list(available)
    if active not in names:
        names.append(active)
        warnings.append(f"the active provider '{active}' is not in kanban.cfg [providers] available; reported anyway")
    env = runner.env_vars(_env_names())
    sessions = list_agent_sessions(root, processes if processes is not None else host_processes())
    scheduler = scheduler if scheduler is not None else read_scheduler_path(root)
    if not scheduler.readable:
        warnings.append(
            f"the scheduler's PATH could not be read ({scheduler.reason}); "
            "each tool is judged on the caller's PATH only"
        )
    providers = tuple(
        _one_provider(
            name, active=name == active, cfg=cfg, env=env, runner=runner, sessions=sessions, scheduler=scheduler
        )
        for name in names
    )
    return ProvidersReport(
        active=active,
        available=available,
        providers=providers,
        warnings=tuple(warnings),
        shell_env=str(root / "shell-env"),
    )


# ---------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------

_LOGIN_TEXT = {
    LOGIN_LOGGED_IN: "logged in",
    LOGIN_LOGGED_OUT: "not logged in",
    LOGIN_UNKNOWN: "unknown",
    LOGIN_NOT_INSTALLED: "-",
}


def _resolved_text(default: Resolved, roles: Mapping[str, Resolved], none_text: str) -> str:
    """``value (source)``, then the roles that differ, grouped by value and kind of source."""
    groups: dict[tuple[str, str], list[str]] = {}
    for role, value in roles.items():
        generic = value.source.replace(f"PGAI_{role.upper()}_", "PGAI_<ROLE>_").replace(f"] {role}", "] <role>")
        groups.setdefault((value.value, generic), []).append(role)
    parts = [f"{default.value or none_text} ({default.source})"]
    parts += [f"{', '.join(names)}: {value or none_text} ({source})" for (value, source), names in groups.items()]
    return "; ".join(parts)


def render_text(report: ProvidersReport) -> str:
    """The report as one block per provider (no trailing newline)."""
    lines = [f"active provider: {report.active}  ({'ready' if report.ok else 'NOT READY'})"]
    for provider in report.providers:
        lines.append("")
        lines.append(f"{'*' if provider.active else ' '} {provider.name}{'  (active)' if provider.active else ''}")
        if provider.installed:
            note = " (not on the scheduler's PATH)" if provider.missing_from_scheduler else ""
            lines.append(f"    tool:      {provider.path}{note}")
            if provider.scheduler_remedy:
                lines.append(
                    f"    remedy:    add to {report.shell_env or 'shell-env'}: {provider.scheduler_remedy}"
                )
            lines.append(f"    version:   {provider.version or 'unknown'}")
        else:
            lines.append("    tool:      not installed")
        login = _LOGIN_TEXT.get(provider.login_state, provider.login_state)
        if provider.login_method:
            login += f" (method: {provider.login_method})"
        lines.append(f"    login:     {login}")
        lines.append(f"    model:     {_resolved_text(provider.model, provider.role_models, 'provider CLI default')}")
        lines.append(f"    effort:    {_resolved_text(provider.effort, provider.role_efforts, 'provider default')}")
        lines.append(f"    sessions:  {len(provider.sessions)} running")
        for session in provider.sessions:
            lines.append(f"               {session.role or '-'}  {session.task_id}  (pid {session.pid})")
    for warning in report.warnings:
        lines.append("")
        lines.append(f"warning: {warning}")
    return "\n".join(lines)


def _summary_line(provider: ProviderStatus) -> str:
    """One provider as one line: tool, login, model, effort, sessions."""
    head = f"{'*' if provider.active else ' '} {provider.name}{' (active)' if provider.active else ''}:"
    if not provider.installed:
        return f"{head} not installed"
    login = "login unknown" if provider.login_state == LOGIN_UNKNOWN else _LOGIN_TEXT[provider.login_state]
    if provider.login_method:
        login += f" ({provider.login_method})"
    reach = "not on the scheduler's PATH, " if provider.missing_from_scheduler else ""
    return (
        f"{head} {provider.version or 'version unknown'}, {reach}{login}, "
        f"model {provider.model.value or 'provider CLI default'}, "
        f"effort {provider.effort.value or 'provider default'}, "
        f"{len(provider.sessions)} session{'' if len(provider.sessions) == 1 else 's'} running"
    )


def render_summary(report: ProvidersReport) -> str:
    """One line per provider, then one ``warning:`` line per warning (no trailing newline).

    The model and effort shown are the section defaults; :func:`render_text`
    names each role that differs.
    """
    lines = [_summary_line(provider) for provider in report.providers]
    lines += [f"warning: {warning}" for warning in report.warnings]
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Command line
# ---------------------------------------------------------------------------


def _kanban_root(args: argparse.Namespace) -> pathlib.Path | None:
    """The root ``--kanban-root`` or the environment names; ``None``, after
    the dual-channel refusal on stderr, when neither names one."""
    try:
        return resolve_kanban_root(args.kanban_root)
    except RuntimeError as exc:
        # BLOCK-WORTHY: with no kanban root there is no kanban.cfg naming the
        # providers and no shell-env to put their tools to; guessing a root
        # would report another install's providers.
        emit_error_contract(
            "provider_status.kanban_root_unset",
            f"No kanban root was given and none is set in the environment ({exc}). Pass --kanban-root, "
            "or set PGAI_AGENT_KANBAN_ROOT_PATH to the kanban root.",
            f'{module_file_command(__file__, args.verb)} --kanban-root "$HOME/pgai_agent_kanban"',
        )
        # CENSUS-ANCHOR: provider-status-root-unset-01
        return None


def _cmd_status(args: argparse.Namespace) -> int:
    kanban_root = _kanban_root(args)
    if kanban_root is None:
        return EXIT_USAGE
    report = provider_status(kanban_root)
    if args.json:
        print(json.dumps(report.to_dict(), indent=2, sort_keys=True))
    else:
        print(render_text(report))
    return report.exit_code


def _cmd_summary(args: argparse.Namespace) -> int:
    kanban_root = _kanban_root(args)
    if kanban_root is None:
        return EXIT_USAGE
    print(render_summary(provider_status(kanban_root)))
    return EXIT_OK


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="provider_status",
        description="Report each available agent provider as a wake sees it: tool and version, whether the "
        "tool is on the scheduler's PATH, login state and method, model and effort, running sessions. Exit codes: "
        "0 the active provider is installed, logged in and on the scheduler's PATH, 3 it is not, 2 usage error.",
    )
    sub = parser.add_subparsers(dest="verb", metavar="VERB", required=True)
    p_status = sub.add_parser("status", aliases=["provider_status"], help="Print the provider report.")
    p_status.add_argument("--json", action="store_true", help="Print the report as one JSON object.")
    p_status.add_argument(
        "--kanban-root", metavar="DIR", default=None, help="Kanban root (default: $PGAI_AGENT_KANBAN_ROOT_PATH)."
    )
    p_status.set_defaults(func=_cmd_status)
    p_summary = sub.add_parser("summary", help="Print one line per provider; exit 0 whatever their state.")
    p_summary.add_argument(
        "--kanban-root", metavar="DIR", default=None, help="Kanban root (default: $PGAI_AGENT_KANBAN_ROOT_PATH)."
    )
    p_summary.set_defaults(func=_cmd_summary)
    return parser


#: Command-line entry point: ``main(argv=None)`` returns the exit code;
#: ``--help`` and a usage error exit through argparse (0 and 2).
main = subcommand_main(_build_parser)


if __name__ == "__main__":
    sys.exit(main())
