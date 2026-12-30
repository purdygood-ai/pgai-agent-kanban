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
          When the wake environment could not be loaded the tool is not
          looked for and reads as ``unknown (the wake environment could
          not be loaded)``. JSON: ``tool_state`` is ``found``, ``missing``
          or ``unknown``; ``installed`` is True for ``found`` alone.
scheduler Whether the tool is also on the PATH the scheduled wakes run
          with (:mod:`pgai_agent_kanban.ops.scheduler_path`: the crontab
          job line's ``PATH=`` with ``shell-env`` sourced over it, or the
          bundled scheduler's environment). A tool found on the caller's
          PATH and not on the scheduler's leaves the provider not ready,
          with the ``shell-env`` line that fixes it as the remedy. When
          the scheduler's PATH cannot be read the tool is judged on the
          caller's PATH alone, and a ``note:`` line says so.

For the root
------------
scheduler One ``scheduler:`` line (``report.scheduler``): which scheduler
          drives the root -- ``crontab``, ``bundled scheduler`` or ``none
          configured`` -- and, for the bundled scheduler, ``running (pid
          N)`` or ``not running``, with the age of the last ``fired`` line
          of ``logs/pseudocron.log`` when there is one. No scheduler set up,
          a bundled scheduler set up and not running, or a bundled scheduler
          running (its lock held) in a process whose environment this host
          cannot read -- the last two with no ``PATH`` in
          ``pseudocron.env`` -- is a state of the root, printed as a
          ``note:`` line and never a warning; only a scheduler PATH that
          cannot be read for a fault (``shell-env`` failing to apply) is a
          ``warning:``.
          JSON: the ``scheduler`` object
          (:meth:`~pgai_agent_kanban.ops.scheduler_path.SchedulerPath.to_dict`).
login     ``logged-in``, ``logged-out`` or ``unknown`` (``not-installed``
          when there is no tool, ``unknown`` when the tool was not looked
          for), and the method, asked through the tool's
          own status command: ``claude auth status --json`` (its
          ``loggedIn`` and ``authMethod`` fields), ``codex login status``
          (its ``Logged in using ...`` / ``Not logged in`` line). A
          provider with no known status command, a command that fails
          without saying, or one that does not answer within
          :data:`PROBE_TIMEOUT_SECONDS`, reads as ``unknown``.
          ``key-provider`` for a key-based Codex provider: the Codex
          configuration file a wake reads (``$CODEX_HOME/config.toml``,
          ``CODEX_HOME`` as the wake environment sets it, else
          ``~/.codex/config.toml``) has a top-level ``model_provider``
          naming a ``[model_providers.<id>]`` table with a non-empty
          ``env_key``
          (:func:`pgai_agent_kanban.lib.codex_provider.key_provider_variable`
          decides it). Such a provider has no Codex login, so ``codex login
          status`` is not asked; it is ready when the variable ``env_key``
          names is set and non-empty in the wake environment, which is
          asked without its value ever being read back. The text reads
          ``key provider (<VARIABLE> set)``, or names the variable and the
          root's ``secrets`` and ``claude-env`` as the files to set it in;
          the JSON login is ``{"state": "key-provider", "method": null}``.
          Every other setup -- no ``model_provider``, no such table or no
          ``env_key`` in it, a file that selects a ``profile``, no file --
          is checked with ``codex login status`` as above; a file that is
          not valid TOML is too, with one ``warnings`` entry naming it.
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
pause     The provider's usage-limit pause, read as the lane verdict reads
          it (:func:`pgai_agent_kanban.lib.provider_pause.peek`: read
          only, the marker ``<root>/provider-pause/<provider>.pause`` left
          in place). While its ``resumes_at`` is ahead the text report
          and the summary (``why.sh --details``) print a ``paused: at its
          usage limit until <resumes_at> (<signature>); dispatch resumes
          by itself then`` line under the provider, the JSON carries
          ``paused_until`` (the ``resumes_at`` text, else ``null``) and the
          provider is not ready. An ended or absent marker changes nothing.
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
that environment, with ``HOME`` and ``CODEX_HOME`` to find the Codex
configuration file; of a key-based Codex provider's key variable only
whether it is set is asked (``wake_env_exec.sh --is-set``), never its
value. When that environment cannot be loaded -- a ``claude-env``
or ``secrets`` file with a syntax error, which the script refuses with exit
125 -- ``warnings`` says so, naming the refusal's error key, message and
remedy (the file and line, never its text); when the script does not finish
within :data:`PROBE_TIMEOUT_SECONDS`, cannot be started or exits otherwise,
the one warning names that instead. Either way no tool is looked for: each
reads as unknown, its login too. When every wake refuses to start on a
``kanban.cfg`` setting -- ``load_config`` asked once by
:func:`~pgai_agent_kanban.lib.wake_start_refusal.read_wake_start_refusal`,
the check ``why.sh`` makes -- one more warning names the refused setting,
its value and the file with the refusal's remedy; the providers' state and
the exit code still answer for the providers alone. When ``PGAI_PROVIDER_TOOL_PATH`` is set and not blank,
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
key or token are therefore never printed. No model is called and no
server is contacted: a key-based provider that is ready is configured, not
proven to answer.

Command line
------------
``python3 -m pgai_agent_kanban.ops.provider_status status [--json]
[--kanban-root DIR]`` prints the report. Exit codes: 0 when the active
provider is ready (installed, logged in -- or, for a key-based Codex
provider, its key variable set --, on the scheduler's PATH when that PATH
can be read, and not paused), 3 when it is not (not installed, its tool
unknown because the wake environment could not be loaded, logged out,
its login unknown, its key variable unset or empty, its tool not on the
scheduler's PATH, or paused at its usage limit), 2 on a usage
error -- including no ``--kanban-root`` with neither
``PGAI_AGENT_KANBAN_ROOT_PATH`` nor ``KANBAN_ROOT`` set
(``provider_status.kanban_root_unset``, error / message / remedy on
stderr).

``python3 -m pgai_agent_kanban.ops.provider_status summary [--kanban-root
DIR]`` prints :func:`render_summary` -- one line per provider and the
``scheduler:`` line, the ``== providers ==`` section of ``why.sh
--details`` -- and exits 0 whatever
the providers' state (2 on a usage error).

``python3 -m pgai_agent_kanban.ops.provider_status login-state --provider
NAME [--tool PATH] [--timeout SECONDS]`` asks one provider's tool for its
login with the same status command and reader the report uses
(:func:`login_state`), in this process's own environment -- a wake's, when
the wake's model preflight calls it -- and prints the state alone:
``logged-in``, ``logged-out``, ``unknown``, ``not-installed`` (no
``--tool`` and the tool not on ``PATH``) or, for codex in a key-based
setup, ``key-provider`` (the status command is then not asked; whether the
key variable is set is not part of the state). A status command that exits
non-zero still has its output read, as the report reads it: the Claude CLI
answers a logged-out ``auth status --json`` with exit 1 and
``"loggedIn": false``. Exits 0 whatever the state, 2 on a usage error.

Public API
----------
    provider_status(kanban_root, *, runner=None, processes=None, scheduler=None) -> ProvidersReport
    render_text(report) -> str
    render_summary(report) -> str
    login_state(name, path, runner, timeout=PROBE_TIMEOUT_SECONDS) -> (state, method)
    codex_key_variable(env) -> (variable, warning)
    host_processes(proc_root="/proc") -> list[Process]
    WakeEnvRunner(kanban_root, script=None)
    LocalRunner()
"""

from __future__ import annotations

import argparse
import dataclasses
import datetime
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
from pgai_agent_kanban.lib import ini, provider_pause  # noqa: E402
from pgai_agent_kanban.lib.codex_provider import ConfigFileError, codex_config_path, key_provider_variable  # noqa: E402
from pgai_agent_kanban.lib.active_provider import read_active_provider  # noqa: E402
from pgai_agent_kanban.lib.error_contract import emit_error_contract, module_file_command  # noqa: E402
from pgai_agent_kanban.lib.subcommand_cli import subcommand_main  # noqa: E402
from pgai_agent_kanban.lib.wake_start_refusal import STAGE_ENVIRONMENT, read_wake_start_refusal  # noqa: E402
from pgai_agent_kanban.ops.scheduler_path import SchedulerPath, read_scheduler_path, shell_env_remedy  # noqa: E402

__all__ = [
    "CLAUDE_AUTH_METHODS",
    "DEFAULT_AVAILABLE",
    "EXIT_NOT_READY",
    "EXIT_OK",
    "EXIT_USAGE",
    "LocalRunner",
    "LOGIN_KEY_PROVIDER",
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
    "codex_key_variable",
    "login_state",
    "main",
    "TOOL_FOUND",
    "TOOL_MISSING",
    "TOOL_PATH_ENV",
    "TOOL_UNKNOWN",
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
#: A key-based Codex provider: no Codex login, a key variable instead.
LOGIN_KEY_PROVIDER = "key-provider"

#: ``tool_state``: the tool was looked for on the wake's PATH and found there.
TOOL_FOUND = "found"
#: ``tool_state``: the tool was looked for on the wake's PATH and is not there.
TOOL_MISSING = "missing"
#: ``tool_state``: the wake environment could not be loaded, so the tool was not looked for.
TOOL_UNKNOWN = "unknown"

#: The provider whose configuration file can make it key-based.
_KEY_PROVIDER_CLI = "codex"
#: The wake-environment variables that locate the Codex configuration file.
_CODEX_HOME_NAMES = ("HOME", "CODEX_HOME")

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
#: The ``error:``, ``message:`` and ``remedy:`` lines of an error contract on stderr.
_CONTRACT_FIELD_RE = re.compile(r"^\s*(error|message|remedy):\s*(.*?)\s*$", re.MULTILINE)
#: wake_env_exec.sh's exit status when the wake environment could not be loaded.
_ENV_UNLOADABLE_EXIT = 125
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
    #: The ``resumes_at`` of the usage-limit pause in force, or None.
    paused_until: str | None = None
    #: The signature that pause records (``usage limit`` when it names none).
    pause_signature: str = ""
    #: A key-based provider's key variable (its ``env_key``), else "".
    key_variable: str = ""
    #: Whether that variable is set and non-empty in the wake environment.
    key_set: bool = False
    #: True when the wake environment could not be loaded, so the tool was
    #: not looked for (``installed`` is then False and the login unknown).
    tool_unknown: bool = False

    @property
    def tool_state(self) -> str:
        """:data:`TOOL_FOUND`, :data:`TOOL_MISSING`, or :data:`TOOL_UNKNOWN` when the tool was not looked for."""
        if self.tool_unknown:
            return TOOL_UNKNOWN
        return TOOL_FOUND if self.installed else TOOL_MISSING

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
    def signed_in(self) -> bool:
        """True when logged in, or a key-based provider whose key variable is set."""
        if self.login_state == LOGIN_KEY_PROVIDER:
            return self.key_set
        return self.login_state == LOGIN_LOGGED_IN

    @property
    def ready(self) -> bool:
        """True when the tool is installed, signed in (:attr:`signed_in`), not missing from the scheduler's
        PATH, and not paused."""
        return (
            self.installed
            and self.signed_in
            and not self.missing_from_scheduler
            and self.paused_until is None
        )

    @property
    def pause_line(self) -> str | None:
        """The ``paused:`` line's text while a usage-limit pause is in force, else None."""
        if self.paused_until is None:
            return None
        return (
            f"at its usage limit until {self.paused_until} ({self.pause_signature or 'usage limit'}); "
            "dispatch resumes by itself then"
        )

    def to_dict(self) -> dict:
        """The provider as a JSON-ready dict (keys sorted by ``json.dumps``)."""
        return {
            "name": self.name,
            "active": self.active,
            "installed": self.installed,
            "tool_state": self.tool_state,
            "path": self.path,
            "version": self.version,
            "ready": self.ready,
            "paused_until": self.paused_until,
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
    #: Which scheduler drives the root and its state; None leaves the
    #: ``scheduler:`` line out (a report built by hand).
    scheduler: SchedulerPath | None = None

    @property
    def scheduler_note(self) -> str | None:
        """The plain note that each tool was judged on the caller's PATH only, when the
        scheduler's PATH was not read for a scheduler state rather than a fault."""
        if self.scheduler is None or self.scheduler.readable or self.scheduler.fault:
            return None
        return f"each tool is judged on the caller's PATH only ({self.scheduler.reason})"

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
            "scheduler": self.scheduler.to_dict() if self.scheduler is not None else None,
            "warnings": list(self.warnings),
        }


# ---------------------------------------------------------------------------
# Asking the tools, in the wake's environment
# ---------------------------------------------------------------------------


class ProbeRunner(Protocol):
    """How :func:`provider_status` reaches the wake environment."""

    def env_vars(self, names: Sequence[str]) -> dict[str, str]:
        """The named variables of the wake environment (``""`` when unset)."""

    def vars_set(self, names: Sequence[str]) -> dict[str, bool]:
        """Whether each named variable of the wake environment is set and non-empty; never its value."""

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
        #: Why the wake environment could not be loaded, after :meth:`env_vars`; "" when it loaded.
        self.env_error = ""
        #: The remedy of the refusal :attr:`env_error` quotes; "" when there is none.
        self.env_remedy = ""
        #: Why the last :meth:`_call` gave no answer; "" when it finished.
        self._call_failure = ""

    def _call(self, args: Sequence[str], timeout: float) -> ProbeResult | None:
        self._call_failure = ""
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
        except subprocess.TimeoutExpired:
            self._call_failure = f"did not finish within {timeout:g} seconds"
            return None
        except OSError as exc:
            self._call_failure = f"could not be started ({exc.strerror or type(exc).__name__})"
            return None
        return ProbeResult(done.returncode, done.stdout, done.stderr)

    def env_vars(self, names: Sequence[str]) -> dict[str, str]:
        """The named variables as a wake on :attr:`kanban_root` sees them.

        Every name in *names* is a key; a variable that is unset, or every
        variable when the script cannot answer, reads as ``""``. ``PATH``
        reads as :data:`TOOL_PATH_ENV` when that is set and not blank.
        When the script gives no answer, :attr:`env_error` says why and
        :attr:`env_remedy` holds the remedy of the refusal it quotes, if any.
        """
        result = self._call(["--vars", self.kanban_root, *names], PROBE_TIMEOUT_SECONDS)
        values = {name: "" for name in names}
        self.env_error, self.env_remedy = _env_load_error(result, self._call_failure)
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

    def vars_set(self, names: Sequence[str]) -> dict[str, bool]:
        """Whether each of *names* is set and non-empty as a wake on :attr:`kanban_root` sees it.

        Asked with ``wake_env_exec.sh --is-set``, which prints ``yes`` or
        ``no`` and never the value, so a credential's variable can be asked
        about. A name the script cannot answer for reads as ``False``.
        """
        result = self._call(["--is-set", self.kanban_root, *names], PROBE_TIMEOUT_SECONDS)
        answers = {name: False for name in names}
        if result is None or result.returncode != 0:
            return answers
        for line in result.stdout.splitlines():
            name, sep, value = line.partition("=")
            if sep and name in answers:
                answers[name] = value.strip() == "yes"
        return answers

    def run(self, argv: Sequence[str], timeout: float) -> ProbeResult | None:
        """Run *argv* in the wake environment of :attr:`kanban_root`.

        Returns its exit status and output, or ``None`` when it could not be
        started or did not finish within *timeout* seconds.
        """
        return self._call(["--exec", self.kanban_root, *argv], timeout)


class LocalRunner:
    """Run tool questions in this process's own environment.

    For a caller that already runs in a wake's environment -- the wake's
    model preflight -- so the question is asked as a dispatch would be,
    without loading ``shell-env`` and ``secrets`` a second time.
    """

    def env_vars(self, names: Sequence[str]) -> dict[str, str]:
        """The named variables of this process's environment (``""`` when unset)."""
        return {name: os.environ.get(name, "") for name in names}

    def vars_set(self, names: Sequence[str]) -> dict[str, bool]:
        """Whether each named variable of this process's environment is set and non-empty."""
        return {name: bool(os.environ.get(name)) for name in names}

    def run(self, argv: Sequence[str], timeout: float) -> ProbeResult | None:
        """Run *argv*; ``None`` when it could not be started or did not finish within *timeout* seconds."""
        try:
            done = subprocess.run(
                list(argv),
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


def _env_load_error(result: ProbeResult | None, failure: str = "") -> tuple[str, str]:
    """``(reason, remedy)`` when wake_env_exec.sh gave no wake environment, else ``("", "")``.

    *result* is its answer to ``--vars`` (``None``: it gave none, *failure*
    saying why -- it did not finish in time or could not be started). A
    refusal (exit 125 with an error contract) reads as ``<error key>:
    <message>`` with its ``remedy:`` line as the remedy; any other non-zero
    exit as the script and its exit status, with no remedy. Only the
    refusal's own ``error:``, ``message:`` and ``remedy:`` lines are read,
    so no text a sourced file printed reaches the report.
    """
    script = _WAKE_ENV_SCRIPT.name
    if result is None:
        return f"{script} {failure or 'gave no answer'}", ""
    if result.returncode == 0:
        return "", ""
    fields = dict(reversed(_CONTRACT_FIELD_RE.findall(result.stderr)))
    if result.returncode == _ENV_UNLOADABLE_EXIT and fields.get("error"):
        message = fields.get("message", "").rstrip(".")
        return f"{fields['error']}: {message}".rstrip(": "), fields.get("remedy", "")
    return f"{script} exited with status {result.returncode}", ""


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


def login_state(
    name: str, path: str, runner: ProbeRunner, timeout: float = PROBE_TIMEOUT_SECONDS
) -> tuple[str, str | None]:
    """Ask provider *name*'s tool at *path* for its login: ``(state, method)``.

    The one place a provider's status command is put and its answer read,
    for the report and for the wake's model preflight alike. A provider with
    no known status command, and a command that cannot be read, is
    ``unknown``; the method is ``None`` unless the state is ``logged-in``.
    """
    probe = _LOGIN_PROBES.get(name)
    if probe is None:
        return LOGIN_UNKNOWN, None
    args, reader = probe
    return reader(runner.run([path, *args], timeout))


def codex_key_variable(env: Mapping[str, str]) -> tuple[str, str]:
    """``(variable, warning)`` for the Codex configuration file a wake with *env* reads.

    *variable* is the key variable of a key-based provider
    (:func:`~pgai_agent_kanban.lib.codex_provider.key_provider_variable`),
    else ""; *warning* names the file when it is not valid TOML (the login
    is then checked as for any other setup), else "". *env* needs only
    ``HOME`` and ``CODEX_HOME``.
    """
    try:
        return key_provider_variable(codex_config_path(env)), ""
    except ConfigFileError as exc:
        return "", f"the Codex configuration file {exc}; the codex login is checked with codex login status"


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
    names = ["PATH", *_CODEX_HOME_NAMES]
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
    root: pathlib.Path | None = None,
    now: datetime.datetime | None = None,
    key_variable: str = "",
    env_error: str = "",
) -> ProviderStatus:
    """One provider's status; a non-empty *key_variable* makes it key-based (no login asked).

    A non-empty *env_error* -- the wake environment could not be loaded --
    leaves the tool not looked for: its state is unknown, and so is its login.
    """
    tool_unknown = bool(env_error)
    path = None if tool_unknown else shutil.which(name, path=env.get("PATH") or os.defpath)
    version = None
    state, method = (LOGIN_UNKNOWN if tool_unknown else LOGIN_NOT_INSTALLED), None
    key_set = False
    if path:
        version = _version_of(runner.run([path, "--version"], PROBE_TIMEOUT_SECONDS))
        if key_variable:
            state = LOGIN_KEY_PROVIDER
            key_set = runner.vars_set([key_variable]).get(key_variable, False)
        else:
            state, method = login_state(name, path, runner)
    overrides = env if active else {}
    model, role_models = _resolve_models(cfg, name, overrides)
    effort, role_efforts = _resolve_efforts(cfg, overrides)
    paused_until, signature = _pause_in_force(root if root is not None else cfg.parent, name, now)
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
        paused_until=paused_until,
        pause_signature=signature,
        key_variable=key_variable if path else "",
        key_set=key_set,
        tool_unknown=tool_unknown,
    )


def _pause_in_force(root: pathlib.Path, name: str, now: datetime.datetime | None) -> tuple[str | None, str]:
    """``(resumes_at, signature)`` while *name*'s usage-limit pause is in force, else ``(None, "")``.

    Read with :func:`provider_pause.peek`, which never removes the marker.
    """
    state = provider_pause.peek(root, name, now or datetime.datetime.now(datetime.UTC))
    if state.state != "paused":
        return None, ""
    return state.fields.get("resumes_at", "") or None, state.fields.get("signature", "") or "usage limit"


def provider_status(
    kanban_root: os.PathLike | str,
    *,
    runner: ProbeRunner | None = None,
    processes: Iterable[Process] | None = None,
    scheduler: SchedulerPath | None = None,
    now: datetime.datetime | None = None,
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
            on *kanban_root*. When it could not be read each tool is judged
            on the wake environment's PATH alone; ``warnings`` says why only
            when the reason is a fault, not a scheduler state.
        now: The time each provider's usage-limit pause is judged at;
            default the current time.

    Returns:
        The :class:`ProvidersReport`: one :class:`ProviderStatus` per
        provider in ``[providers] available`` order, the active provider
        added at the end when the list leaves it out. Never raises for a
        missing tool, a failed status command or a missing kanban.cfg --
        each is a fact of the report (a missing kanban.cfg is also named in
        ``warnings``, as is a refusal every wake stops on before it starts).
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
    env_error = getattr(runner, "env_error", "")
    if env_error:
        remedy = getattr(runner, "env_remedy", "")
        warnings.append(
            f"the wake environment could not be loaded ({env_error}); no tool could be asked in it"
            + (f"; remedy: {remedy}" if remedy else "")
        )
    refusal = read_wake_start_refusal(root)
    # A refusal of the wake environment is the one env_error already names.
    if refusal is not None and not (env_error and refusal.stage == STAGE_ENVIRONMENT):
        warnings.append(
            f"{refusal.cause}, so no wake runs for any role or project"
            + (f"; remedy: {refusal.remedy}" if refusal.remedy else "")
        )
    key_variable = ""
    if _KEY_PROVIDER_CLI in names and not env_error:
        key_variable, warning = codex_key_variable(env)
        if warning:
            warnings.append(warning)
    sessions = list_agent_sessions(root, processes if processes is not None else host_processes())
    scheduler = scheduler if scheduler is not None else read_scheduler_path(root)
    if scheduler.fault:
        warnings.append(
            f"the scheduler's PATH could not be read ({scheduler.reason}); "
            "each tool is judged on the caller's PATH only"
        )
    providers = tuple(
        _one_provider(
            name,
            active=name == active,
            cfg=cfg,
            env=env,
            runner=runner,
            sessions=sessions,
            scheduler=scheduler,
            root=root,
            now=now,
            key_variable=key_variable if name == _KEY_PROVIDER_CLI else "",
            env_error=env_error,
        )
        for name in names
    )
    return ProvidersReport(
        active=active,
        available=available,
        providers=providers,
        warnings=tuple(warnings),
        shell_env=str(root / "shell-env"),
        scheduler=scheduler,
    )


# ---------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------

#: The ``tool:`` text of a tool that was not looked for.
_TOOL_UNKNOWN_TEXT = "unknown (the wake environment could not be loaded)"

_LOGIN_TEXT = {
    LOGIN_LOGGED_IN: "logged in",
    LOGIN_LOGGED_OUT: "not logged in",
    LOGIN_UNKNOWN: "unknown",
    LOGIN_NOT_INSTALLED: "-",
    LOGIN_KEY_PROVIDER: "key provider",
}


def _key_provider_text(provider: ProviderStatus, report: ProvidersReport) -> str:
    """``key provider (<VARIABLE> set)``, or the variable and the files to set it in when it is unset or empty."""
    if provider.key_set:
        return f"key provider ({provider.key_variable} set)"
    root = pathlib.Path(report.shell_env).parent if report.shell_env else None
    files = f"{root / 'secrets'} or {root / 'claude-env'}" if root else "secrets or claude-env"
    return f"key provider ({provider.key_variable} not set or empty: export it in {files})"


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
        elif provider.tool_unknown:
            lines.append(f"    tool:      {_TOOL_UNKNOWN_TEXT}")
        else:
            lines.append("    tool:      not installed")
        login = _LOGIN_TEXT.get(provider.login_state, provider.login_state)
        if provider.login_state == LOGIN_KEY_PROVIDER and provider.key_variable:
            login = _key_provider_text(provider, report)
        if provider.login_method:
            login += f" (method: {provider.login_method})"
        lines.append(f"    login:     {login}")
        if provider.pause_line:
            lines.append(f"    paused:    {provider.pause_line}")
        lines.append(f"    model:     {_resolved_text(provider.model, provider.role_models, 'provider CLI default')}")
        lines.append(f"    effort:    {_resolved_text(provider.effort, provider.role_efforts, 'provider default')}")
        lines.append(f"    sessions:  {len(provider.sessions)} running")
        for session in provider.sessions:
            lines.append(f"               {session.role or '-'}  {session.task_id}  (pid {session.pid})")
    lines += [""] if report.scheduler is not None else []
    lines += _scheduler_lines(report)
    for warning in report.warnings:
        lines.append("")
        lines.append(f"warning: {warning}")
    return "\n".join(lines)


def _scheduler_lines(report: ProvidersReport) -> list[str]:
    """The ``scheduler:`` line and, when the PATH was not read for a state, the ``note:`` line."""
    if report.scheduler is None:
        return []
    lines = [report.scheduler.status_line()]
    if report.scheduler_note:
        lines.append(f"note: {report.scheduler_note}")
    return lines


def _summary_line(provider: ProviderStatus, report: ProvidersReport) -> str:
    """One provider as one line -- tool, login, model, effort, sessions -- then its ``paused:`` line while a
    usage-limit pause is in force."""
    head = f"{'*' if provider.active else ' '} {provider.name}{' (active)' if provider.active else ''}:"
    pause = f"\n    paused: {provider.pause_line}" if provider.pause_line else ""
    if provider.tool_unknown:
        return f"{head} tool {_TOOL_UNKNOWN_TEXT}, login unknown{pause}"
    if not provider.installed:
        return f"{head} not installed{pause}"
    if provider.login_state == LOGIN_UNKNOWN:
        login = "login unknown"
    elif provider.login_state == LOGIN_KEY_PROVIDER and provider.key_variable:
        login = _key_provider_text(provider, report)
    else:
        login = _LOGIN_TEXT.get(provider.login_state, provider.login_state)
    if provider.login_method:
        login += f" ({provider.login_method})"
    reach = "not on the scheduler's PATH, " if provider.missing_from_scheduler else ""
    return (
        f"{head} {provider.version or 'version unknown'}, {reach}{login}, "
        f"model {provider.model.value or 'provider CLI default'}, "
        f"effort {provider.effort.value or 'provider default'}, "
        f"{len(provider.sessions)} session{'' if len(provider.sessions) == 1 else 's'} running{pause}"
    )


def render_summary(report: ProvidersReport) -> str:
    """One line per provider, the ``scheduler:`` line (and its ``note:``), then one
    ``warning:`` line per warning (no trailing newline).

    The model and effort shown are the section defaults; :func:`render_text`
    names each role that differs.
    """
    lines = [_summary_line(provider, report) for provider in report.providers]
    lines += _scheduler_lines(report)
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


def _cmd_login_state(args: argparse.Namespace) -> int:
    path = args.tool or shutil.which(args.provider)
    if not path:
        print(LOGIN_NOT_INSTALLED)
        return EXIT_OK
    if args.provider == _KEY_PROVIDER_CLI and codex_key_variable(os.environ)[0]:
        print(LOGIN_KEY_PROVIDER)
        return EXIT_OK
    state, _method = login_state(args.provider, path, LocalRunner(), args.timeout)
    print(state)
    return EXIT_OK


def _provider_name(text: str) -> str:
    """argparse type: a provider name (lower-case letters, digits, ``_``, ``-``)."""
    if not _PROVIDER_NAME_RE.match(text):
        raise argparse.ArgumentTypeError(f"'{text}' is not a provider name (example: claude)")
    return text


def _positive_seconds(text: str) -> float:
    """argparse type: a number of seconds above zero."""
    try:
        value = float(text)
    except ValueError:
        value = 0.0
    if value <= 0:
        raise argparse.ArgumentTypeError(f"'{text}' is not a number of seconds above zero (example: 30)")
    return value


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="provider_status",
        description="Report each available agent provider as a wake sees it: tool and version, whether the "
        "tool is on the scheduler's PATH, login state and method (key-provider for a Codex provider set up with "
        "env_key, ready when its key variable is set), any usage-limit pause, model and effort, running sessions. "
        "Exit codes: 0 the active provider is installed, logged in (or its key variable set), on the scheduler's "
        "PATH and not paused, 3 it is not (a usage-limit pause in force included), 2 usage error.",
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
    p_login = sub.add_parser(
        "login-state",
        help="Ask one provider's tool for its login in this environment and print logged-in, logged-out, "
        "unknown, not-installed or (codex set up with env_key) key-provider; exit 0 whatever the state.",
    )
    p_login.add_argument("--provider", required=True, type=_provider_name, help="The provider (claude, codex).")
    p_login.add_argument(
        "--tool", metavar="PATH", default=None, help="The provider's tool (default: its name looked up on PATH)."
    )
    p_login.add_argument(
        "--timeout",
        metavar="SECONDS",
        type=_positive_seconds,
        default=float(PROBE_TIMEOUT_SECONDS),
        help=f"Seconds the status command may take before its answer reads as unknown "
        f"(default {PROBE_TIMEOUT_SECONDS}).",
    )
    p_login.set_defaults(func=_cmd_login_state)
    return parser


#: Command-line entry point: ``main(argv=None)`` returns the exit code;
#: ``--help`` and a usage error exit through argparse (0 and 2).
main = subcommand_main(_build_parser)


if __name__ == "__main__":
    sys.exit(main())
