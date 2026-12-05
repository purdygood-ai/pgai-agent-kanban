"""
test_provider_status.py
=======================
Interface tests for pgai_agent_kanban.ops.provider_status and
scripts/provider-status.sh: the per-provider report of tool, version, login,
model, effort and running sessions, as a wake on the root sees it.

Coverage:
  - One block per provider in [providers] available, the active one marked,
    with version, login state and method, model and effort, and sessions --
    text and --json carry the same fields.
  - The login is asked in the wake's environment: a stub that is logged in
    only with the token the root's secrets file exports reads as logged in,
    and as not logged in (exit 3) when secrets does not export it.
  - A provider whose tool is not on the wake PATH is reported as not
    installed, never as an error of the command; the active one not being
    installed exits 3.
  - Status output carrying an email address, an account name and a token
    never reaches any output line, text or JSON.
  - A running agent session (a liveness record whose process runs) is
    counted under its provider with role and task ID.
  - The readers: claude's authMethod vocabulary, codex's methods, version
    numbers, an unknown argument.
  - The module's own command line with no --kanban-root and neither root
    variable set refuses dual-channel and exits 2, with no traceback.
  - The one-line summary why.sh --details prints: one line per provider,
    exit 0 whatever the providers' state.
  - PGAI_PROVIDER_TOOL_PATH replaces the wake PATH for the tool lookup.
  - The scheduler's PATH: a tool on the caller's PATH but not on the PATH
    the scheduled wakes run with (a stand-in crontab's managed-block PATH
    line with shell-env sourced over it, or the bundled scheduler's
    pseudocron.env) leaves the provider not ready with the shell-env
    remedy, exit 3; on that PATH it is ready; with neither scheduler the
    report says the PATH could not be read and judges as before.

No test calls a real provider tool: every provider CLI is a stub in a
private bin directory that the sandbox root's shell-env puts on PATH (the
suite-wide tool-lookup override passed blank), and that PATH holds nothing
else but links to the system tools the scripts use.
Every kanban root is a sandbox under tmp_path.
"""

from __future__ import annotations

import dataclasses
import json
import pathlib
import shutil
import subprocess
import sys
import textwrap

import pytest

from pgai_agent_kanban.container.lifecycle import AgentSession, Process
from pgai_agent_kanban.lib.error_contract import parse_error_contract
from pgai_agent_kanban.ops import provider_status as ps
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env

_TEAM_DIR = pathlib.Path(__file__).resolve().parents[2]
_SCRIPT = _TEAM_DIR / "scripts" / "provider-status.sh"

_EMAIL = "alice.operator@example.com"
_ACCOUNT = "Alice Example Holdings"
_TOKEN = "sk-ant-oat01-Zq9SECRETtokenVALUE77"
_CODEX_KEY = "sk-proj-Xy7CODEXsecretKEY42"

# System tools the scripts and the stubs need once shell-env has replaced PATH.
_SYSTEM_TOOLS = (
    "awk", "bash", "cat", "date", "dirname", "env", "grep", "head", "mktemp",
    "readlink", "realpath", "rm", "sed", "sleep", "stat", "tr",
)  # fmt: skip

_CLAUDE_STUB = f"""#!/bin/bash
# Stub claude: logged in only when the wake's secrets export the token.
case "$1 $2" in
  "--version "*) echo "9.8.7 (Claude Code)" ;;
  "auth status")
    if [[ -n "${{STUB_CLAUDE_TOKEN:-}}" ]]; then
      printf '{{"loggedIn": true, "authMethod": "%s", "email": "{_EMAIL}", ' "${{STUB_CLAUDE_METHOD:-oauth_token}}"
      printf '"orgName": "{_ACCOUNT}", "token": "%s"}}\\n' "$STUB_CLAUDE_TOKEN"
      exit 0
    fi
    echo '{{"loggedIn": false, "authMethod": "none", "email": "{_EMAIL}"}}'
    exit 1 ;;
  "hold "*) read -r -t 60 _ ;;
  *) echo "stub claude: unexpected $*" >&2; exit 64 ;;
esac
"""

_CODEX_STUB = f"""#!/bin/bash
# Stub codex: the login status text carries the account and part of the key.
case "$1 $2" in
  "--version "*) echo "codex-cli 1.23.4" ;;
  "login status")
    echo "Logged in using an API key - {_CODEX_KEY[:10]}***{_CODEX_KEY[-4:]} ({_EMAIL}, {_ACCOUNT})" >&2 ;;
  *) echo "stub codex: unexpected $*" >&2; exit 64 ;;
esac
"""

_KANBAN_CFG = """\
[providers]
active = {active}
available = claude codex
llm_effort = medium

[models.claude]
default = stub-claude-model
coder = stub-claude-big

[models.codex]
default = stub-codex-model
"""


def _sandbox(
    tmp_path: pathlib.Path,
    *,
    active: str = "claude",
    stubs: tuple[str, ...] = ("claude", "codex"),
    secrets: bool = True,
) -> pathlib.Path:
    """A kanban root whose shell-env sets PATH to stubs plus system-tool links."""
    root = tmp_path / "kanban_root"
    root.mkdir()
    (root / "kanban.cfg").write_text(_KANBAN_CFG.format(active=active), encoding="utf-8")
    stub_bin = tmp_path / "stub-bin"
    stub_bin.mkdir()
    for name in stubs:
        path = stub_bin / name
        path.write_text(_CLAUDE_STUB if name == "claude" else _CODEX_STUB, encoding="utf-8")
        path.chmod(0o755)
    tools = tmp_path / "system-tools"
    tools.mkdir()
    for tool in _SYSTEM_TOOLS:
        found = shutil.which(tool)
        if found:
            (tools / tool).symlink_to(found)
    # provider-status.sh itself sources shell-env too, so the suite's own
    # interpreter must stay reachable as python3.
    (tools / "python3").symlink_to(sys.executable)
    (root / "shell-env").write_text(f'export PATH="{stub_bin}:{tools}"\n', encoding="utf-8")
    if secrets:
        (root / "secrets").write_text(f'export STUB_CLAUDE_TOKEN="{_TOKEN}"\n', encoding="utf-8")
        (root / "secrets").chmod(0o600)
    return root


def _run(root: pathlib.Path, *args: str, extra_env: dict | None = None) -> subprocess.CompletedProcess:
    home = root.parent / "home"
    home.mkdir(exist_ok=True)
    # The tool-lookup override is passed blank: the stubs are found on the
    # PATH the sandbox root's shell-env sets, as a wake would find them.
    env = build_scrubbed_env(
        home_dir=home,
        extra_env={"PGAI_AGENT_KANBAN_ROOT_PATH": str(root), ps.TOOL_PATH_ENV: "", **(extra_env or {})},
    )
    return subprocess.run(
        ["bash", str(_SCRIPT), *args], capture_output=True, text=True, env=env, timeout=120, check=False
    )


def _blocks(text: str) -> dict[str, str]:
    """Each provider block of the text report, by provider name."""
    blocks = {}
    for chunk in text.split("\n\n")[1:]:
        head = chunk.splitlines()[0]
        if head.startswith(("* ", "  ")):
            blocks[head[2:].split()[0]] = chunk
    return blocks


# ---------------------------------------------------------------------------
# The report through the command
# ---------------------------------------------------------------------------


def test_one_block_per_available_provider_with_every_field(tmp_path: pathlib.Path) -> None:
    root = _sandbox(tmp_path)
    result = _run(root)
    assert result.returncode == 0, result.stdout + result.stderr
    blocks = _blocks(result.stdout)
    assert list(blocks) == ["claude", "codex"]
    claude, codex = blocks["claude"], blocks["codex"]
    assert claude.startswith("* claude  (active)")
    assert codex.startswith("  codex\n")
    assert f"tool:      {tmp_path / 'stub-bin' / 'claude'}" in claude
    assert "version:   9.8.7" in claude
    assert "login:     logged in (method: oauth_token)" in claude
    assert "stub-claude-model ([models.claude] default); coder: stub-claude-big ([models.claude] <role>)" in claude
    assert "effort:    medium ([providers] llm_effort)" in claude
    assert "sessions:  0 running" in claude
    assert "version:   1.23.4" in codex
    assert "login:     logged in (method: api-key)" in codex
    assert "stub-codex-model ([models.codex] default)" in codex


def test_json_prints_the_same_fields_as_one_object(tmp_path: pathlib.Path) -> None:
    root = _sandbox(tmp_path)
    result = _run(root, "--json")
    assert result.returncode == 0, result.stdout + result.stderr
    report = json.loads(result.stdout)
    assert report["active"] == "claude" and report["ok"] is True
    assert report["available"] == ["claude", "codex"]
    claude, codex = report["providers"]
    assert (claude["name"], claude["active"], codex["name"], codex["active"]) == ("claude", True, "codex", False)
    assert claude["version"] == "9.8.7" and claude["installed"] is True
    assert claude["login"] == {"state": "logged-in", "method": "oauth_token"}
    assert claude["model"]["value"] == "stub-claude-model"
    assert claude["model"]["roles"] == {"coder": {"value": "stub-claude-big", "source": "[models.claude] coder"}}
    assert claude["effort"] == {"value": "medium", "source": "[providers] llm_effort", "roles": {}}
    assert claude["sessions"] == {"count": 0, "running": []}
    assert codex["login"] == {"state": "logged-in", "method": "api-key"}
    # The text report is a rendering of this object, field for field.
    text = _run(root).stdout
    for provider in report["providers"]:
        block = _blocks(text)[provider["name"]]
        assert provider["version"] in block and provider["model"]["value"] in block


def test_login_is_read_in_the_wake_environment(tmp_path: pathlib.Path) -> None:
    """The stub is logged in only with the token secrets exports; the
    command's own environment never carries it."""
    root = _sandbox(tmp_path, secrets=False)
    result = _run(root, "--json")
    assert result.returncode == ps.EXIT_NOT_READY, result.stdout + result.stderr
    claude = json.loads(result.stdout)["providers"][0]
    assert claude["login"] == {"state": "logged-out", "method": None}
    assert "login:     not logged in" in _run(root).stdout


def test_a_tool_not_on_the_wake_path_is_not_installed(tmp_path: pathlib.Path) -> None:
    root = _sandbox(tmp_path, stubs=("claude",))
    result = _run(root)
    assert result.returncode == 0, result.stdout + result.stderr
    codex = _blocks(result.stdout)["codex"]
    assert "tool:      not installed" in codex and "login:     -" in codex
    assert result.stderr == ""


def test_the_active_provider_not_installed_exits_non_zero(tmp_path: pathlib.Path) -> None:
    root = _sandbox(tmp_path, active="codex", stubs=("claude",))
    result = _run(root, "--json")
    assert result.returncode == ps.EXIT_NOT_READY
    report = json.loads(result.stdout)
    assert report["ok"] is False
    assert [(p["name"], p["active"], p["installed"]) for p in report["providers"]] == [
        ("claude", False, True),
        ("codex", True, False),
    ]


def test_no_account_email_or_credential_reaches_any_output(tmp_path: pathlib.Path) -> None:
    root = _sandbox(tmp_path)
    secrets = [_EMAIL, "example.com", _ACCOUNT, "Alice", _TOKEN, _TOKEN[:12], _TOKEN[-8:], _CODEX_KEY[:10]]
    secrets.append(_CODEX_KEY[-4:])
    for args in ((), ("--json",)):
        result = _run(root, *args)
        assert result.returncode == 0, result.stdout + result.stderr
        for line in (result.stdout + result.stderr).splitlines():
            for secret in secrets:
                assert secret not in line, f"{secret!r} printed by provider-status.sh {' '.join(args)}: {line!r}"


def test_a_running_session_is_counted_under_its_provider(tmp_path: pathlib.Path) -> None:
    root = _sandbox(tmp_path)
    task = "CODER-20260101-001-demo"
    holder = subprocess.Popen([str(tmp_path / "stub-bin" / "claude"), "hold"], stdin=subprocess.PIPE)
    try:
        records = root / "locks" / "task-liveness"
        records.mkdir(parents=True)
        (records / f"{task}.record").write_text(
            f"holder=claude\npid={holder.pid}\nop=dispatch\ntask={task}\n", encoding="utf-8"
        )
        result = _run(root, "--json")
        text = _run(root).stdout
    finally:
        holder.communicate(b"\n", timeout=30)
    claude, codex = json.loads(result.stdout)["providers"]
    assert claude["sessions"] == {"count": 1, "running": [{"role": "CODER", "task_id": task, "pid": holder.pid}]}
    assert codex["sessions"]["count"] == 0
    assert f"CODER  {task}  (pid {holder.pid})" in _blocks(text)["claude"]


def test_unknown_argument_is_a_usage_error(tmp_path: pathlib.Path) -> None:
    result = _run(_sandbox(tmp_path), "--frobnicate")
    assert result.returncode == 2
    assert "provider-status.sh: unknown argument: --frobnicate" in result.stderr


@pytest.mark.parametrize("verb", ["status", "summary"])
@pytest.mark.parametrize("by_path", [False, True], ids=["module", "by-path"])
def test_module_with_no_root_refuses_dual_channel_and_exits_2(tmp_path: pathlib.Path, verb: str, by_path: bool) -> None:
    home = tmp_path / "home"
    home.mkdir()
    env = build_scrubbed_env(home_dir=home)
    assert "PGAI_AGENT_KANBAN_ROOT_PATH" not in env and "KANBAN_ROOT" not in env
    entry = [ps.__file__] if by_path else ["-m", "pgai_agent_kanban.ops.provider_status"]
    result = subprocess.run(
        [sys.executable, *entry, verb],
        capture_output=True,
        text=True,
        env={**env, "PYTHONPATH": str(_TEAM_DIR)},
        cwd=str(tmp_path),
        timeout=120,
        check=False,
    )
    assert result.returncode == ps.EXIT_USAGE, result.stdout + result.stderr
    assert "Traceback" not in result.stderr, result.stderr
    assert result.stdout == ""
    contract = parse_error_contract(result.stderr)
    assert contract is not None and contract["error"] == "provider_status.kanban_root_unset", result.stderr
    assert f" {verb} --kanban-root " in contract["remedy"], contract["remedy"]


# ---------------------------------------------------------------------------
# The function, in process
# ---------------------------------------------------------------------------


class _FakeRunner:
    """Answers tool questions from a table; records what was asked."""

    def __init__(self, path: str, answers: dict[tuple[str, ...], ps.ProbeResult | None], env=None) -> None:
        self.path = path
        self.answers = answers
        self.env = env or {}
        self.asked: list[tuple[str, ...]] = []

    def env_vars(self, names):
        return {name: (self.path if name == "PATH" else self.env.get(name, "")) for name in names}

    def run(self, argv, timeout):
        key = (pathlib.Path(argv[0]).name, *argv[1:])
        self.asked.append(key)
        return self.answers.get(key)


def _bin_with(tmp_path: pathlib.Path, *names: str) -> str:
    directory = tmp_path / "fake-bin"
    directory.mkdir(exist_ok=True)
    for name in names:
        (directory / name).write_text("#!/bin/sh\nexit 99\n", encoding="utf-8")
        (directory / name).chmod(0o755)
    return str(directory)


def _cfg_root(tmp_path: pathlib.Path, active: str = "claude") -> pathlib.Path:
    root = tmp_path / "root"
    root.mkdir()
    (root / "kanban.cfg").write_text(_KANBAN_CFG.format(active=active), encoding="utf-8")
    return root


def test_function_reports_sessions_from_the_given_process_table(tmp_path: pathlib.Path) -> None:
    root = _cfg_root(tmp_path)
    records = root / "locks" / "task-liveness"
    records.mkdir(parents=True)
    (records / "WRITER-20260101-002-x.record").write_text(
        "holder=codex\npid=4242\nop=dispatch\ntask=WRITER-20260101-002-x\n", encoding="utf-8"
    )
    (records / "TESTER-20260101-003-y.record").write_text(
        "holder=codex\npid=4343\nop=dispatch\ntask=TESTER-20260101-003-y\n", encoding="utf-8"
    )
    runner = _FakeRunner(_bin_with(tmp_path, "claude", "codex"), {})
    table = [Process(4242, "codex exec --model m"), Process(4343, "vim notes.txt")]
    report = ps.provider_status(root, runner=runner, processes=table)
    codex = report.providers[1]
    assert [(s.role, s.task_id, s.pid) for s in codex.sessions] == [("WRITER", "WRITER-20260101-002-x", 4242)]
    assert report.providers[0].sessions == ()


def test_overrides_exported_to_the_wake_count_for_the_active_provider_only(tmp_path: pathlib.Path) -> None:
    root = _cfg_root(tmp_path)
    env = {"PGAI_TESTER_MODEL": "env-model", "PGAI_PM_EFFORT": "high"}
    runner = _FakeRunner(_bin_with(tmp_path, "claude", "codex"), {}, env=env)
    claude, codex = ps.provider_status(root, runner=runner, processes=[]).providers
    assert claude.role_models["tester"] == ps.Resolved("env-model", "PGAI_TESTER_MODEL env")
    assert claude.role_efforts == {"pm": ps.Resolved("high", "PGAI_PM_EFFORT env")}
    assert codex.role_models == {} and codex.role_efforts == {}


def test_unanswered_status_reads_as_unknown_and_not_ready(tmp_path: pathlib.Path) -> None:
    root = _cfg_root(tmp_path)
    runner = _FakeRunner(_bin_with(tmp_path, "claude"), {("claude", "--version"): ps.ProbeResult(0, "1.2.3\n", "")})
    report = ps.provider_status(root, runner=runner, processes=[])
    claude = report.providers[0]
    assert (claude.version, claude.login_state, claude.login_method) == ("1.2.3", ps.LOGIN_UNKNOWN, None)
    assert report.exit_code == ps.EXIT_NOT_READY
    assert ("claude", "auth", "status", "--json") in runner.asked


def test_missing_kanban_cfg_uses_the_defaults_and_says_so(tmp_path: pathlib.Path) -> None:
    root = tmp_path / "bare"
    root.mkdir()
    report = ps.provider_status(root, runner=_FakeRunner(_bin_with(tmp_path), {}), processes=[])
    assert (report.active, report.available) == ("claude", ("claude", "codex"))
    assert [p.login_state for p in report.providers] == [ps.LOGIN_NOT_INSTALLED, ps.LOGIN_NOT_INSTALLED]
    assert any("kanban.cfg not found" in w for w in report.warnings)


# ---------------------------------------------------------------------------
# The readers
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("stdout", "expected"),
    [
        ('{"loggedIn": true, "authMethod": "claude.ai"}', (ps.LOGIN_LOGGED_IN, "claude.ai")),
        ('{"loggedIn": true, "authMethod": "API_KEY"}', (ps.LOGIN_LOGGED_IN, "api_key")),
        (f'{{"loggedIn": true, "authMethod": "{_EMAIL}"}}', (ps.LOGIN_LOGGED_IN, "other")),
        (f'{{"loggedIn": true, "authMethod": "{_TOKEN}"}}', (ps.LOGIN_LOGGED_IN, "other")),
        ('{"loggedIn": false, "authMethod": "none"}', (ps.LOGIN_LOGGED_OUT, None)),
        ('{"authMethod": "oauth"}', (ps.LOGIN_UNKNOWN, None)),
        ("Not JSON at all", (ps.LOGIN_UNKNOWN, None)),
    ],
)
def test_claude_login_reader(stdout: str, expected: tuple) -> None:
    assert ps._claude_login(ps.ProbeResult(0, stdout, "")) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Logged in using ChatGPT", (ps.LOGIN_LOGGED_IN, "chatgpt")),
        ("Logged in using an API key - sk-proj-***abcd", (ps.LOGIN_LOGGED_IN, "api-key")),
        ("Logged in using an access token", (ps.LOGIN_LOGGED_IN, "access-token")),
        (f"Logged in using {_ACCOUNT}", (ps.LOGIN_LOGGED_IN, "other")),
        ("Not logged in", (ps.LOGIN_LOGGED_OUT, None)),
        ("error: something broke", (ps.LOGIN_UNKNOWN, None)),
    ],
)
def test_codex_login_reader(text: str, expected: tuple) -> None:
    assert ps._codex_login(ps.ProbeResult(1, "", text)) == expected


@pytest.mark.parametrize(
    ("output", "expected"),
    [
        ("2.1.322 (Claude Code)\n", "2.1.322"),
        ("codex-cli 0.172.0\n", "0.172.0"),
        ("tool v3.4.5-rc.1\n", "3.4.5-rc.1"),
        ("no number here\n", None),
    ],
)
def test_version_reader(output: str, expected: str | None) -> None:
    assert ps._version_of(ps.ProbeResult(0, output, "")) == expected


def test_render_text_marks_only_the_active_provider() -> None:
    report = ps.ProvidersReport(
        active="codex",
        available=("claude", "codex"),
        providers=tuple(
            ps.ProviderStatus(
                name=name,
                active=name == "codex",
                installed=False,
                path=None,
                version=None,
                login_state=ps.LOGIN_NOT_INSTALLED,
                login_method=None,
                model=ps.Resolved("", "codex CLI default"),
                role_models={},
                effort=ps.Resolved("", "provider default"),
                role_efforts={},
                sessions=(),
            )
            for name in ("claude", "codex")
        ),
    )
    text = ps.render_text(report)
    assert text.splitlines()[0] == "active provider: codex  (NOT READY)"
    assert "\n  claude\n" in text and "\n* codex  (active)\n" in text
    assert textwrap.dedent(text).count("not installed") == 2


# ---------------------------------------------------------------------------
# The one-line summary (why.sh --details' providers section)
# ---------------------------------------------------------------------------


def test_summary_prints_one_line_per_provider_and_exits_0_when_not_ready(tmp_path: pathlib.Path) -> None:
    root = _sandbox(tmp_path, active="codex", stubs=("claude",), secrets=False)
    home = root.parent / "home"
    home.mkdir()
    # The crontab command answers no crontab, so the host's own is never read.
    env = build_scrubbed_env(
        home_dir=home,
        extra_env={"PGAI_AGENT_KANBAN_ROOT_PATH": str(root), ps.TOOL_PATH_ENV: "", "PGAI_CRONTAB_CMD": "false"},
    )
    result = subprocess.run(
        [sys.executable, "-m", "pgai_agent_kanban.ops.provider_status", "summary", "--kanban-root", str(root)],
        capture_output=True,
        text=True,
        env={**env, "PYTHONPATH": str(_TEAM_DIR)},
        cwd=str(_TEAM_DIR),
        timeout=120,
        check=False,
    )
    assert result.returncode == ps.EXIT_OK, result.stdout + result.stderr
    lines = result.stdout.splitlines()
    assert lines[:2] == [
        "  claude: 9.8.7, not logged in, model stub-claude-model, effort medium, 0 sessions running",
        "* codex (active): not installed",
    ]
    assert len(lines) == 3 and lines[2].startswith("warning: the scheduler's PATH could not be read ("), lines


def test_summary_line_names_the_login_method_and_counts_sessions() -> None:
    session = AgentSession(role="CODER", task_id="CODER-20260101-001-x", pid=7, provider="claude")
    provider = ps.ProviderStatus(
        name="claude",
        active=True,
        installed=True,
        path="/stub/claude",
        version="2.0.1",
        login_state=ps.LOGIN_LOGGED_IN,
        login_method="oauth_token",
        model=ps.Resolved("m-1", "[models.claude] default"),
        role_models={},
        effort=ps.Resolved("", "provider default"),
        role_efforts={},
        sessions=(session,),
    )
    report = ps.ProvidersReport(active="claude", available=("claude",), providers=(provider,), warnings=("w1",))
    assert ps.render_summary(report).splitlines() == [
        "* claude (active): 2.0.1, logged in (oauth_token), model m-1, effort provider default, 1 session running",
        "warning: w1",
    ]
    unreachable = dataclasses.replace(provider, on_scheduler_path=False, scheduler_source="crontab")
    assert not unreachable.ready and unreachable.scheduler_remedy == 'export PATH="/stub:$PATH"'
    assert ps.render_summary(dataclasses.replace(report, providers=(unreachable,))).splitlines()[0] == (
        "* claude (active): 2.0.1, not on the scheduler's PATH, logged in (oauth_token), model m-1, "
        "effort provider default, 1 session running"
    )


def test_tool_path_override_replaces_the_wake_path_for_the_lookup(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With the override set, the tools are found there, not on the PATH
    shell-env gives the wake; they still answer in the wake's environment."""
    root = _sandbox(tmp_path, stubs=())
    other = tmp_path / "other-bin"
    other.mkdir()
    (other / "claude").write_text(_CLAUDE_STUB, encoding="utf-8")
    (other / "claude").chmod(0o755)
    monkeypatch.setenv(ps.TOOL_PATH_ENV, str(other))
    report = ps.provider_status(root, processes=[])
    claude, codex = report.providers
    assert (claude.path, claude.version, claude.login_state) == (str(other / "claude"), "9.8.7", ps.LOGIN_LOGGED_IN)
    assert codex.installed is False
    monkeypatch.setenv(ps.TOOL_PATH_ENV, "")
    assert [p.installed for p in ps.provider_status(root, processes=[]).providers] == [False, False]


# ---------------------------------------------------------------------------
# The scheduler's PATH
# ---------------------------------------------------------------------------


def _scheduler_sandbox(
    tmp_path: pathlib.Path, *, cron_path: str | None, shell_env_has_stubs: bool = False
) -> tuple[pathlib.Path, dict]:
    """A root whose claude (active) is found on the caller's PATH only, and its command environment.

    The caller's PATH is the tool-lookup override (the stub folder);
    shell-env puts the stub folder on PATH only when *shell_env_has_stubs*.
    *cron_path* is the PATH= line of a stand-in crontab's managed block for
    the root (no kanban job line at all when None).
    """
    root = _sandbox(tmp_path)
    stub_bin = tmp_path / "stub-bin"
    tools = tmp_path / "system-tools"
    lead = f"{stub_bin}:" if shell_env_has_stubs else ""
    (root / "shell-env").write_text(f'export PATH="{lead}{tools}:$PATH"\n', encoding="utf-8")
    tab = tmp_path / "crontab.txt"
    if cron_path is None:
        tab.write_text("# no kanban jobs\n", encoding="utf-8")
    else:
        real = root.resolve()
        tab.write_text(
            f"# BEGIN pgai-agent-kanban managed block: {real}\nPATH={cron_path}\n"
            f"*/5 * * * * {real}/scripts/wake-batch.sh --agent=pm\n"
            f"# END pgai-agent-kanban managed block: {real}\n",
            encoding="utf-8",
        )
    stand_in = tmp_path / "crontab-stand-in"
    stand_in.write_text(f"#!/bin/bash\n[[ $1 == -l ]] && cat '{tab}'\n", encoding="utf-8")
    stand_in.chmod(0o755)
    return root, {"PGAI_CRONTAB_CMD": str(stand_in), ps.TOOL_PATH_ENV: str(stub_bin)}


def test_a_tool_missing_from_the_crontab_path_leaves_the_active_provider_not_ready(tmp_path: pathlib.Path) -> None:
    root, env = _scheduler_sandbox(tmp_path, cron_path=str(tmp_path / "no-tools-here"))
    stub_bin = tmp_path / "stub-bin"

    result = _run(root, extra_env=env)

    assert result.returncode == ps.EXIT_NOT_READY, result.stdout + result.stderr
    assert result.stdout.startswith("active provider: claude  (NOT READY)\n")
    claude = _blocks(result.stdout)["claude"]
    assert f"    tool:      {stub_bin}/claude (not on the scheduler's PATH)\n" in claude
    assert f'    remedy:    add to {root}/shell-env: export PATH="{stub_bin}:$PATH"\n' in claude
    assert "logged in" in claude

    data = json.loads(_run(root, "--json", extra_env=env).stdout)
    by_name = {p["name"]: p for p in data["providers"]}
    assert by_name["claude"]["scheduler_path"] == {
        "found": False,
        "source": "crontab",
        "remedy": f'export PATH="{stub_bin}:$PATH"',
    }
    assert (by_name["claude"]["ready"], data["ok"]) == (False, False)


@pytest.mark.parametrize(
    ("cron_path", "shell_env_has_stubs"),
    [("{stub_bin}:/usr/bin:/bin", False), ("{missing}", True)],
    ids=["on-the-crontab-path-line", "added-in-shell-env"],
)
def test_a_tool_on_the_scheduler_path_is_ready(
    tmp_path: pathlib.Path, cron_path: str, shell_env_has_stubs: bool
) -> None:
    path_line = cron_path.format(stub_bin=tmp_path / "stub-bin", missing=tmp_path / "no-tools-here")
    root, env = _scheduler_sandbox(tmp_path, cron_path=path_line, shell_env_has_stubs=shell_env_has_stubs)

    result = _run(root, extra_env=env)

    assert result.returncode == ps.EXIT_OK, result.stdout + result.stderr
    assert result.stdout.startswith("active provider: claude  (ready)\n")
    assert "not on the scheduler's PATH" not in result.stdout
    data = json.loads(_run(root, "--json", extra_env=env).stdout)
    assert data["providers"][0]["scheduler_path"] == {"found": True, "source": "crontab", "remedy": None}


def test_with_no_scheduler_the_path_is_not_read_and_the_caller_path_decides(tmp_path: pathlib.Path) -> None:
    root, env = _scheduler_sandbox(tmp_path, cron_path=None)

    result = _run(root, extra_env=env)

    assert result.returncode == ps.EXIT_OK, result.stdout + result.stderr
    assert "not on the scheduler's PATH" not in result.stdout
    assert "warning: the scheduler's PATH could not be read (no crontab job runs " in result.stdout
    assert "each tool is judged on the caller's PATH only" in result.stdout
    data = json.loads(_run(root, "--json", extra_env=env).stdout)
    assert data["providers"][0]["scheduler_path"] == {"found": None, "source": None, "remedy": None}


@pytest.mark.parametrize(("env_path_has_stubs", "exit_code"), [(False, ps.EXIT_NOT_READY), (True, ps.EXIT_OK)])
def test_the_bundled_scheduler_environment_is_judged_the_same_way(
    tmp_path: pathlib.Path, env_path_has_stubs: bool, exit_code: int
) -> None:
    root, env = _scheduler_sandbox(tmp_path, cron_path=None)
    (root / "pseudocron.cfg").write_text("0 scripts/wake-batch.sh --agent=pm\n", encoding="utf-8")
    lead = f"{tmp_path / 'stub-bin'}:" if env_path_has_stubs else ""
    (root / "pseudocron.env").write_text(f"PATH={lead}{tmp_path / 'no-tools-here'}\n", encoding="utf-8")

    result = _run(root, "--json", extra_env=env)

    assert result.returncode == exit_code, result.stdout + result.stderr
    reach = json.loads(result.stdout)["providers"][0]["scheduler_path"]
    assert (reach["found"], reach["source"]) == (env_path_has_stubs, "bundled scheduler")
