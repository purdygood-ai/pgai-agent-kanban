"""Tests of scripts/provider-status.sh: what it reports about each provider, and what it never does or prints."""

from __future__ import annotations

import json
import os
import pathlib
import re
import sys

import pytest

from tests.fixtures.deadline_wait import wait_until
from tests.fixtures.process_holder import ProcessHolder
from tests.fixtures.recording_shims import RecordingShims
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.fixtures.served_root import serve
from tests.fixtures.tree_snapshot import snapshot
from tests.unit.shell_harness import BashResult, run_bash

SCRIPTS = pathlib.Path(__file__).resolve().parents[3] / "scripts"
TASK = "CODER-20260110-001-add-login"
PAUSED_UNTIL = "2999-01-01T00:00:00+00:00"
CONFIG = """[providers]
active = claude
available = claude codex
llm_effort = high

[models.claude]
default = claude-main
tester = claude-tester

[models.codex]
default = codex-main
"""

# What the tools' own status commands print, account details included; none of these three may come out again.
EMAIL = "owner@example.com"
KEY = "sk-planted-key-0001"
TOKEN = "planted-token-0002"
LOGIN = {"loggedIn": True, "authMethod": "oauth_token", "email": EMAIL, "apiKey": KEY, "orgName": f"{EMAIL}'s Org"}
LOGGED_IN = json.dumps(LOGIN)
LOGGED_OUT = json.dumps({**LOGIN, "loggedIn": False})

# The questions the two tools are documented to be asked, neither of which reaches a model.
QUESTIONS = {
    "claude": [["--version"], ["auth", "status", "--json"]],
    "codex": [["--version"], ["login", "status"]],
}

# A Codex configuration file whose model_provider is a key-based provider, and the key its variable holds.
KEY_PROVIDER_CONFIG = """model = "local-model"
model_provider = "inhouse"

[model_providers.inhouse]
name = "In-house server"
base_url = "http://127.0.0.1:9/v1"
wire_api = "responses"
env_key = "PROBE_KEY"
"""
PROBE_KEY_VALUE = "planted-probe-key-0003"

# The model and effort overrides a wake exports; a report made in this process reads them.
WAKE_OVERRIDES = re.compile(r"PGAI_[A-Z]+_(MODEL|EFFORT)|CLAUDE_EFFORT")


class Install:
    """A kanban root with both providers' stand-in tools, its scheduler's crontab, and the verb run on it."""

    def __init__(self, root: pathlib.Path, tmp_path: pathlib.Path, shims: RecordingShims) -> None:
        self.root = root
        self.tmp_path = tmp_path
        self.shims = shims
        (root / "kanban.cfg").write_text(CONFIG, encoding="utf-8")
        (root / "shell-env").write_text(f"export CLAUDE_CODE_OAUTH_TOKEN={TOKEN}\n", encoding="utf-8")
        self.claude(LOGGED_IN)
        self.codex(f"Logged in using an API key - {KEY}")
        self.schedule("")

    def claude(self, login: str, exit_code: int = 0) -> None:
        self._tool("claude", "2.1.276 (Claude Code)", login, exit_code)

    def codex(self, login: str, exit_code: int = 0) -> None:
        self._tool("codex", "codex-cli 0.98.0", login, exit_code)

    def _tool(self, name: str, version: str, login: str, exit_code: int) -> None:
        answers = self.tmp_path / f"{name}-login"
        answers.write_text(login + "\n", encoding="utf-8")
        body = f'[[ "$1" == --version ]] && {{ echo "{version}"; exit 0; }}\ncat "{answers}"\nexit {exit_code}'
        self.shims.add(name, body=body)

    def make_codex_active(self) -> None:
        """Point ``[providers] active`` at codex, its stand-in answering ``Not logged in`` with exit 1."""
        (self.root / "kanban.cfg").write_text(CONFIG.replace("active = claude", "active = codex"), encoding="utf-8")
        self.codex("Not logged in", exit_code=1)

    def codex_config(self, text: str | None, *, under: str = "CODEX_HOME") -> pathlib.Path:
        """Write the Codex configuration file a wake reads: under a CODEX_HOME that claude-env exports, or
        (``under="HOME"``) in the scratch HOME's ``.codex``. ``None`` writes no file."""
        if under == "CODEX_HOME":
            home = self.tmp_path / "codex-home"
            with (self.root / "claude-env").open("a", encoding="utf-8") as handle:
                handle.write(f"export CODEX_HOME={home}\n")
        else:
            home = self.tmp_path / "home" / ".codex"
        config = home / "config.toml"
        if text is not None:
            home.mkdir(parents=True, exist_ok=True)
            config.write_text(text, encoding="utf-8")
        return config

    def secrets(self, text: str) -> None:
        """Give the root this secrets file, readable by its owner only."""
        secrets = self.root / "secrets"
        secrets.write_text(text, encoding="utf-8")
        secrets.chmod(0o600)

    def schedule(self, crontab: str) -> None:
        """Give the host this crontab text."""
        self.shims.add("host-crontab", stdout=crontab)

    def schedule_without_the_tools(self) -> None:
        """A crontab that runs this root's wakes on a PATH that holds neither tool."""
        job = f"5 * * * * {self.root}/scripts/wake-batch.sh --agent=coder\n"
        self.schedule(f"PATH={self.tmp_path}/no-tools\n{job}")

    def pause(self) -> None:
        marker = self.root / "provider-pause" / "claude.pause"
        marker.parent.mkdir()
        marker.write_text(f"resumes_at={PAUSED_UNTIL}\nsource=stated\nsignature=usage limit\n", encoding="utf-8")

    def session(self, holder: ProcessHolder) -> int:
        """Record a running Claude session of TASK; return its pid."""
        agent = holder.start(["bash", "-c", "read -r _", TASK])
        record = self.root / "locks" / "task-liveness" / f"{TASK}.record"
        record.parent.mkdir()
        record.write_text(f"holder=claude\npid={agent.pid}\nop=dispatch\ntask={TASK}\n", encoding="utf-8")
        return agent.pid

    @property
    def variables(self) -> dict[str, str]:
        return {
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(self.root),
            "KANBAN_ROOT": str(self.root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(self.tmp_path / "temp"),
            "PGAI_PROVIDER_TOOL_PATH": str(self.shims.bin_dir),
            "PGAI_CRONTAB_CMD": str(self.shims.bin_dir / "host-crontab"),
        }

    def run(self, command: str) -> BashResult:
        env = build_scrubbed_env(home_dir=self.tmp_path / "home", extra_env=self.variables)
        return run_bash(self.tmp_path, f"bash scripts/{command}", base_env=env)

    def report(self) -> dict:
        """The ``--json`` report."""
        return json.loads(self.run("provider-status.sh --json").stdout)


@pytest.fixture
def install(two_project_root: pathlib.Path, tmp_path: pathlib.Path, recording_shims: RecordingShims) -> Install:
    return Install(two_project_root, tmp_path, recording_shims)


@pytest.mark.rule("PROV-12")
def test_every_surface_shows_the_same_facts_of_each_provider_and_no_account_or_credential(
    install: Install, process_holder: ProcessHolder, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in [name for name in os.environ if WAKE_OVERRIDES.fullmatch(name)]:
        monkeypatch.delenv(name)
    pid = install.session(process_holder)
    install.pause()

    as_json = install.run("provider-status.sh --json")
    report = json.loads(as_json.stdout)
    claude, codex = report["providers"]

    assert report["active"] == "claude"
    assert (claude["name"], claude["active"], claude["path"]) == ("claude", True, str(install.shims.bin_dir / "claude"))
    assert (claude["version"], codex["version"]) == ("2.1.276", "0.98.0")
    assert claude["login"] == {"state": "logged-in", "method": "oauth_token"}
    assert codex["login"] == {"state": "logged-in", "method": "api-key"}
    assert (claude["paused_until"], codex["paused_until"]) == (PAUSED_UNTIL, None)
    assert (claude["model"]["value"], codex["model"]["value"]) == ("claude-main", "codex-main")
    assert {role: model["value"] for role, model in claude["model"]["roles"].items()} == {"tester": "claude-tester"}
    assert (claude["effort"]["value"], codex["effort"]["value"]) == ("high", "high")
    assert (claude["sessions"]["count"], codex["sessions"]["count"]) == (1, 0)
    (session,) = claude["sessions"]["running"]
    assert (session["role"].lower(), session["task_id"], session["pid"]) == ("coder", TASK, pid)

    text = install.run("provider-status.sh")
    details = install.run("why.sh --project project-a --details")
    client = serve(install.root, monkeypatch)
    for name, value in install.variables.items():
        monkeypatch.setenv(name, value)
    route = client.get("/providers")

    assert route.json() == report
    everywhere = ["claude", "2.1.276", "oauth_token", PAUSED_UNTIL, "claude-main", "high"]
    everywhere += ["codex", "0.98.0", "api-key", "codex-main"]
    in_text = [*everywhere, claude["path"], codex["path"], "claude-tester", TASK]
    assert [fact for fact in in_text if fact not in text.stdout] == []
    providers = details.stdout.partition("== providers ==")[2]
    assert [fact for fact in everywhere if fact not in providers] == []
    printed = "".join(r.stdout + r.stderr for r in (as_json, text, details)) + route.text
    assert [secret for secret in (EMAIL, KEY, TOKEN) if secret in printed] == []


@pytest.mark.rule("PROV-12")
def test_the_report_writes_nothing_and_asks_the_tools_only_for_their_version_and_login(install: Install) -> None:
    install.pause()
    before = snapshot(install.root)

    install.run("provider-status.sh")

    assert snapshot(install.root) == before
    calls = {name: [args for called, args in install.shims.calls if called == name] for name in QUESTIONS}
    assert calls == QUESTIONS


@pytest.mark.rule("PROV-12")
@pytest.mark.parametrize(
    ("state", "exit_code"),
    [
        ("ready", 0),
        ("other-provider-logged-out", 0),
        ("logged-out", 3),
        ("login-unknown", 3),
        ("not-installed", 3),
        ("paused", 3),
    ],
)
def test_the_exit_status_says_whether_the_active_provider_is_ready(
    install: Install, state: str, exit_code: int
) -> None:
    if state == "other-provider-logged-out":
        install.codex("Not logged in")
    elif state == "logged-out":
        install.claude(LOGGED_OUT, exit_code=1)
    elif state == "login-unknown":
        install.claude("no answer", exit_code=2)
    elif state == "not-installed":
        (install.shims.bin_dir / "claude").unlink()
    elif state == "paused":
        install.pause()

    assert install.run("provider-status.sh").returncode == exit_code


@pytest.mark.rule("PROV-12")
def test_a_tool_missing_from_the_schedulers_path_gets_the_line_that_repairs_it(install: Install) -> None:
    install.schedule_without_the_tools()

    result = install.run("provider-status.sh")

    assert result.returncode == 3
    remedy = f'export PATH="{install.shims.bin_dir}:$PATH"'
    shell_env = install.root / "shell-env"
    assert [line for line in result.stdout.splitlines() if remedy in line and str(shell_env) in line]

    with shell_env.open("a", encoding="utf-8") as handle:
        handle.write(remedy + "\n")

    assert install.run("provider-status.sh").returncode == 0


@pytest.mark.rule("PROV-12")
def test_a_bundled_scheduler_started_with_only_the_short_root_name_set_reads_as_running(
    install: Install, process_holder: ProcessHolder
) -> None:
    (install.root / "pseudocron.cfg").write_text("# no jobs\n", encoding="utf-8")
    env = build_scrubbed_env(home_dir=install.tmp_path / "home", extra_env={"KANBAN_ROOT": str(install.root)})
    scheduler = process_holder.start([sys.executable, str(SCRIPTS / "pseudocron.py")], env=env)
    lock = install.root / "locks" / "scheduler" / "pseudocron.lock"
    wait_until(lambda: lock.exists() and f"pid={scheduler.pid}" in lock.read_text("utf-8"), what="the scheduler's lock")

    state = install.report()["scheduler"]

    assert (state["kind"], state["running"], state["pid"]) == ("bundled scheduler", True, scheduler.pid)


def _login_line(text: str, provider: str) -> str:
    """The ``login:`` line of *provider*'s block in the text report."""
    block = text.partition(f" {provider}  (active)")[2] or text.partition(f"  {provider}\n")[2]
    return next(line for line in block.splitlines() if line.strip().startswith("login:"))


@pytest.mark.rule("PROV-15")
@pytest.mark.parametrize("under", ["CODEX_HOME", "HOME"])
def test_a_key_based_codex_provider_is_ready_when_its_key_variable_is_set_and_its_value_is_never_shown(
    install: Install, under: str
) -> None:
    install.make_codex_active()
    install.codex_config(KEY_PROVIDER_CONFIG, under=under)
    install.secrets(f"export PROBE_KEY={PROBE_KEY_VALUE}\n")

    text = install.run("provider-status.sh")
    as_json = install.run("provider-status.sh --json")
    details = install.run("why.sh --project project-a --details")

    assert text.returncode == 0, text.stdout + text.stderr
    assert _login_line(text.stdout, "codex").split(None, 1)[1] == "key provider (PROBE_KEY set)"
    codex = json.loads(as_json.stdout)["providers"][1]
    assert (codex["name"], codex["ready"], codex["login"]) == ("codex", True, {"state": "key-provider", "method": None})
    providers = details.stdout.partition("== providers ==")[2]
    assert [line for line in providers.splitlines() if "codex (active)" in line and "key provider (PROBE_KEY set)" in line]
    printed = "".join(r.stdout + r.stderr for r in (text, as_json, details))
    assert PROBE_KEY_VALUE not in printed
    codex_calls = [args for called, args in install.shims.calls if called == "codex"]
    assert ["login", "status"] not in codex_calls


@pytest.mark.rule("PROV-15")
@pytest.mark.parametrize("secrets", ["", "export PROBE_KEY=\n"], ids=["unset", "empty"])
def test_a_key_based_codex_provider_whose_key_variable_is_missing_names_it_and_where_to_set_it(
    install: Install, secrets: str
) -> None:
    install.make_codex_active()
    install.codex_config(KEY_PROVIDER_CONFIG)
    install.secrets(secrets)

    text = install.run("provider-status.sh")
    report = install.report()

    assert text.returncode == 3
    assert text.stdout.startswith("active provider: codex  (NOT READY)")
    login = _login_line(text.stdout, "codex")
    assert "PROBE_KEY" in login
    assert str(install.root / "secrets") in login and str(install.root / "claude-env") in login
    codex = report["providers"][1]
    assert (codex["ready"], codex["login"]["state"]) == (False, "key-provider")


@pytest.mark.rule("PROV-15")
@pytest.mark.parametrize(
    "config",
    [
        'model = "gpt-5.3-codex"\n',
        'model_provider = "inhouse"\n\n[model_providers.inhouse]\nbase_url = "http://127.0.0.1:9/v1"\n',
        'profile = "fast"\n' + KEY_PROVIDER_CONFIG,
        None,
    ],
    ids=["no-model-provider", "no-env-key", "profile", "no-file"],
)
def test_every_other_codex_setup_keeps_the_codex_login_check(install: Install, config: str | None) -> None:
    install.make_codex_active()
    install.codex_config(config)
    install.secrets(f"export PROBE_KEY={PROBE_KEY_VALUE}\n")

    text = install.run("provider-status.sh")
    report = install.report()

    assert text.returncode == 3
    assert _login_line(text.stdout, "codex").split(None, 1)[1] == "not logged in"
    assert report["providers"][1]["login"] == {"state": "logged-out", "method": None}
    assert report["warnings"] == []


@pytest.mark.rule("PROV-15")
def test_a_codex_configuration_file_that_is_not_toml_keeps_the_login_check_with_one_warning(install: Install) -> None:
    install.make_codex_active()
    config = install.codex_config('model_provider = "inhouse\n[model_providers.inhouse]\nenv_key = "PROBE_KEY"\n')
    install.secrets(f"export PROBE_KEY={PROBE_KEY_VALUE}\n")

    text = install.run("provider-status.sh")

    assert text.returncode == 3
    assert _login_line(text.stdout, "codex").split(None, 1)[1] == "not logged in"
    warnings = [line for line in text.stdout.splitlines() if line.lower().startswith("warning:")]
    assert len(warnings) == 1 and str(config) in warnings[0]


@pytest.mark.rule("PROV-15")
def test_a_codex_logged_in_with_chatgpt_and_no_model_provider_is_ready_as_before(install: Install) -> None:
    install.make_codex_active()
    install.codex("Logged in using ChatGPT")
    install.codex_config('model = "gpt-5.3-codex"\n')

    result = install.run("provider-status.sh")

    assert result.returncode == 0
    assert _login_line(result.stdout, "codex").split(None, 1)[1] == "logged in (method: chatgpt)"


# The words a tool that was not looked for reads as, and a secrets line that may never be printed.
TOOL_UNKNOWN = "unknown (the wake environment could not be loaded)"
SECRETS_LINE = "export PLANTED_SECRET=planted-secret-0004"


def _field_types(provider: dict) -> dict[str, type]:
    """Each top-level field of one provider of the ``--json`` report and the type of its value."""
    return {name: type(value) for name, value in provider.items()}


@pytest.mark.rule("PROV-17")
def test_a_wake_environment_that_cannot_be_loaded_leaves_each_tool_unknown_and_says_why_once(
    install: Install, monkeypatch: pytest.MonkeyPatch
) -> None:
    loaded = install.report()
    install.secrets(f"{SECRETS_LINE}\nBROKEN=(\n")

    text = install.run("provider-status.sh")
    as_json = install.run("provider-status.sh --json")
    details = install.run("why.sh --project project-a --details")
    client = serve(install.root, monkeypatch)
    for name, value in install.variables.items():
        monkeypatch.setenv(name, value)
    route = client.get("/providers")

    assert text.returncode == 3
    assert text.stdout.startswith("active provider: claude  (NOT READY)")
    assert "not installed" not in text.stdout
    tools = [line.split(None, 1)[1] for line in text.stdout.splitlines() if line.strip().startswith("tool:")]
    assert tools == [TOOL_UNKNOWN, TOOL_UNKNOWN]
    assert [_login_line(text.stdout, name).split(None, 1)[1] for name in ("claude", "codex")] == ["unknown"] * 2
    assert [line for line in text.stdout.splitlines() if line.strip().startswith("model:")]
    (warning,) = [line for line in text.stdout.splitlines() if line.startswith("warning:")]
    assert "wake_secrets.syntax_error" in warning and "has a bash syntax error" in warning
    assert "; remedy: " in warning and "bash -n" in warning

    report = json.loads(as_json.stdout)
    assert as_json.returncode == 3
    assert [(p["installed"], p["tool_state"], p["login"]["state"]) for p in report["providers"]] == [
        (False, "unknown", "unknown")
    ] * 2
    for before, after in zip(loaded["providers"], report["providers"], strict=True):
        assert set(after) == set(before)
        both_set = [name for name in after if after[name] is not None and before[name] is not None]
        assert {name: _field_types(after)[name] for name in both_set} == {
            name: _field_types(before)[name] for name in both_set
        }
    assert route.json() == report

    providers = details.stdout.partition("== providers ==")[2]
    assert len([line for line in providers.splitlines() if f"tool {TOOL_UNKNOWN}, login unknown" in line]) == 2
    printed = "".join(r.stdout + r.stderr for r in (text, as_json, details)) + route.text
    assert "planted-secret-0004" not in printed and "BROKEN" not in printed


@pytest.mark.rule("PROV-17")
def test_a_tool_missing_from_a_wake_environment_that_loaded_reads_not_installed(install: Install) -> None:
    (install.shims.bin_dir / "claude").unlink()

    text = install.run("provider-status.sh")
    report = install.report()

    assert text.returncode == 3
    block = text.stdout.partition("claude  (active)")[2].partition("\n\n")[0]
    assert [line.strip() for line in block.splitlines() if line.strip()][:2] == ["tool:      not installed", "login:     -"]
    claude, codex = report["providers"]
    assert (claude["installed"], claude["tool_state"], claude["login"]["state"]) == (False, "missing", "not-installed")
    assert (codex["installed"], codex["tool_state"]) == (True, "found")
    assert report["warnings"] == []


@pytest.mark.rule("PROV-18")
def test_a_setting_every_wake_refuses_adds_one_warning_and_leaves_the_providers_answer(install: Install) -> None:
    cfg = install.root / "kanban.cfg"
    cfg.write_text(CONFIG + "\n[dashboard]\nredraw_on_change = on\n", encoding="utf-8")

    text = install.run("provider-status.sh")
    report = install.report()

    assert text.returncode == 0
    assert text.stdout.startswith("active provider: claude  (ready)\n")
    (warning,) = [line for line in text.stdout.splitlines() if line.startswith("warning:")]
    assert warning.startswith("warning: every wake refuses to start (config_loader.dashboard.not_a_boolean: ")
    assert f"[dashboard] redraw_on_change in {cfg} is 'on'" in warning
    assert "; remedy: sed -i " in warning and "redraw_on_change = true" in warning
    assert report["ok"] is True and report["warnings"] == [warning.removeprefix("warning: ")]
