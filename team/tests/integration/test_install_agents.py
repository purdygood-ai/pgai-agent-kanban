"""
test_install_agents.py — scripts/install-agents.sh, the operator verb that
deploys the installed version's provider agent files (staged in the kanban
root's subagents/) into the provider CLI agent homes.

Coverage:
  - Into provider homes that hold no agent files, a deploy writes every
    staged file into both homes and records the names in
    .installed-subagents; --list then reports each file ``same``, and a
    second deploy writes nothing.
  - ``--dry-run`` writes nothing anywhere, and ``--list`` / ``--list --json``
    write nothing; the dry-run plan says each file would be installed and
    never that the command would prompt.
  - A hand-edited home copy is kept, with exit 3 and a runnable ``--force``
    remedy, which overwrites it; the plan says it would be left as is, and
    the count line leaves it out.
  - With PATH narrowed so one provider's CLI is absent, that provider is
    reported and skipped and the exit stays 0; the default homes are the
    sandbox HOME's. With every requested provider's CLI absent, nothing is
    written and the run exits 3 with a closing dual-channel block saying
    nothing was deployed.
  - A file the record names that the manifest no longer lists is removed;
    an unrecorded file in the home is kept. Deploying one provider and then
    the other removes it from both homes: the record keeps the name while
    a home still holds the file.
  - A root with no staged agent files is refused dual-channel, exit 1.
  - With a python3 older than 3.12 first on PATH, a deploy, a dry run and
    ``--list`` each print the python_version_guard.too_old refusal as their
    only error, write nothing and exit non-zero; on a supported python3, an
    agent home that cannot be created is install_agents.home_unwritable,
    exit 1.
  - Usage errors exit 2 with a dual-channel block and write nothing.
  - ``--help`` lists exactly the census row's flags.
  - The default homes the script lists equal the shared provider-home rule,
    with CLAUDE_CONFIG_DIR and CODEX_HOME unset, empty or set.
  - GET /agents calls agents_install.list_agents and the script reaches it
    through pp_run_ops.

Every run builds a throwaway kanban root and HOME under tmp_path, with no
CLAUDE_CONFIG_DIR, PGAI_TASKS_DIR or PGAI_PROJECT_ROOT inherited, and stub
``claude`` / ``codex`` executables on PATH where a provider must count as
installed; nothing reads or writes the real ~/.claude or ~/.codex.
"""

from __future__ import annotations

import json
import os
import pathlib
import shlex
import shutil
import subprocess
import sys

import pytest

from pgai_agent_kanban.lib import agents_install as ai
from pgai_agent_kanban.lib.error_contract import parse_error_contract
from pgai_agent_kanban.lib.operator_verb_manifest import load_manifest
from tests.fixtures.route_cli_parity import assert_route_cli_parity, build_api_client
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.fixtures.upgrade_sandbox import diagnostic

_TEAM_DIR = pathlib.Path(__file__).resolve().parents[2]
_REPO_ROOT = _TEAM_DIR.parent
_SCRIPT = _TEAM_DIR / "scripts" / "install-agents.sh"
_PROVIDERS = ("claude", "codex")
# System tool directories for a narrowed PATH: python3's own directory is
# added separately, and /usr/local/bin is left out so a host-wide provider
# CLI there cannot count as installed.
_SYSTEM_DIRS = ("/usr/bin", "/bin")


class Sandbox:
    """A throwaway kanban root whose staging directory holds the
    repository's agent files, a sandbox HOME, and a stub-binary directory
    with ``claude`` and ``codex``."""

    def __init__(self, tmp_path: pathlib.Path) -> None:
        self.tmp = tmp_path
        self.root = tmp_path / "root"
        self.home = tmp_path / "user-home"
        self.bin = tmp_path / "bin"
        for d in (self.root / "tmp", self.home, self.bin):
            d.mkdir(parents=True)
        self.staging = self.root / ai.STAGING_DIR
        shutil.copytree(_REPO_ROOT / "subagents", self.staging)
        self.names = ai.read_manifest_names(self.staging / ai.MANIFEST_FILE)
        self.record = self.root / ai.INSTALLED_RECORD
        for name in _PROVIDERS:
            self.add_stub(self.bin, name)

    @staticmethod
    def add_stub(bin_dir: pathlib.Path, name: str) -> None:
        stub = bin_dir / name
        stub.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        stub.chmod(0o755)

    def path(self, bin_dir: pathlib.Path | None = None) -> str:
        dirs = [str(bin_dir or self.bin), str(pathlib.Path(sys.executable).parent), *_SYSTEM_DIRS]
        return os.pathsep.join(dirs)

    def default_home(self, provider: str) -> pathlib.Path:
        return self.home / f".{provider}" / "agents"

    def run(
        self, *args: str, bin_dir: pathlib.Path | None = None, extra_env: dict | None = None
    ) -> subprocess.CompletedProcess:
        env = build_scrubbed_env(
            home_dir=self.home,
            extra_env={
                "PATH": self.path(bin_dir),
                "KANBAN_ROOT": str(self.root),
                "PGAI_AGENT_KANBAN_ROOT_PATH": str(self.root),
                "PGAI_AGENT_KANBAN_TEMP_DIR": str(self.root / "tmp"),
                **(extra_env or {}),
            },
        )
        return subprocess.run(
            [str(_SCRIPT), *args],
            cwd=self.tmp,
            env=env,
            capture_output=True,
            text=True,
            timeout=120,
            stdin=subprocess.DEVNULL,
        )


@pytest.fixture
def sandbox(tmp_path: pathlib.Path) -> Sandbox:
    return Sandbox(tmp_path)


def _snapshot(root: pathlib.Path) -> dict:
    """Every path under *root* with its bytes, mode and mtime, so a run that
    writes nothing leaves an equal snapshot."""
    out = {}
    for path in sorted(root.rglob("*")):
        st = path.lstat()
        out[path.relative_to(root).as_posix()] = (
            path.read_bytes() if path.is_file() else None,
            st.st_mode,
            st.st_mtime_ns,
        )
    return out


def _listed_states(stdout: str) -> dict[str, dict[str, str]]:
    return {p["provider"]: {a["name"]: a["state"] for a in p["agents"]} for p in json.loads(stdout)["providers"]}


# ---------------------------------------------------------------------------
# Deploy into empty homes, then same; dry run and list write nothing
# ---------------------------------------------------------------------------


def test_deploy_into_empty_homes_then_list_reports_every_file_same(sandbox: Sandbox) -> None:
    assert sandbox.names, "the repository's subagents/MANIFEST.txt lists no agents"
    first = sandbox.run()
    assert first.returncode == 0, diagnostic(first)
    for provider in _PROVIDERS:
        home = sandbox.default_home(provider)
        for name in sandbox.names:
            assert (home / f"{name}.md").read_bytes() == (sandbox.staging / f"{name}.md").read_bytes()
    assert ai.read_manifest_names(sandbox.record) == sandbox.names

    listed = sandbox.run("--list", "--json")
    assert listed.returncode == 0, diagnostic(listed)
    assert _listed_states(listed.stdout) == {p: dict.fromkeys(sandbox.names, "same") for p in _PROVIDERS}

    deployed = _snapshot(sandbox.tmp)
    again = sandbox.run()
    assert again.returncode == 0, diagnostic(again)
    assert _snapshot(sandbox.tmp) == deployed, "a repeat deploy wrote something"


@pytest.mark.parametrize(
    "args", [["--dry-run"], ["--list"], ["--list", "--json"]], ids=["dry-run", "list", "list-json"]
)
def test_dry_run_and_list_write_nothing(sandbox: Sandbox, args: list[str]) -> None:
    before = _snapshot(sandbox.tmp)
    result = sandbox.run(*args)
    assert result.returncode == 0, diagnostic(result)
    if "--dry-run" in args:
        assert result.stdout.count(f"  {sandbox.names[0]}: would install") == 2, diagnostic(result)
        # The command never prompts, so its plan never says it would.
        assert "prompt" not in result.stdout + result.stderr, diagnostic(result)
        for provider in _PROVIDERS:
            for name in sandbox.names:
                assert f"[dry-run] would install subagent: {provider}/{name}" in result.stdout, diagnostic(result)
    elif "--json" in args:
        assert _listed_states(result.stdout) == {p: dict.fromkeys(sandbox.names, "new") for p in _PROVIDERS}
    else:
        assert result.stdout.count(f"new      {sandbox.names[0]}") == 2, diagnostic(result)
    assert _snapshot(sandbox.tmp) == before, f"{' '.join(args)} wrote something"


# ---------------------------------------------------------------------------
# A hand-edited copy is kept unless --force
# ---------------------------------------------------------------------------


def test_hand_edited_file_is_kept_until_forced(sandbox: Sandbox) -> None:
    assert sandbox.run().returncode == 0
    edited = sandbox.default_home("claude") / f"{sandbox.names[0]}.md"
    edited.write_text("an operator edit\n", encoding="utf-8")

    total = len(sandbox.names)

    planned = sandbox.run("--dry-run")
    assert planned.returncode == 3, diagnostic(planned)
    assert edited.read_text(encoding="utf-8") == "an operator edit\n"
    assert "prompt" not in planned.stdout + planned.stderr, diagnostic(planned)
    assert f"would leave changed subagent as is (differs; --force overwrites it): claude/{sandbox.names[0]}" in (
        planned.stdout
    ), diagnostic(planned)

    left = sandbox.run()
    assert left.returncode == 3, diagnostic(left)
    assert edited.read_text(encoding="utf-8") == "an operator edit\n"
    assert f"WARN: Left as is (differs from the installed version's copy): {edited}" in left.stdout, diagnostic(left)
    # The count names only the files the home now holds the staged copy of.
    assert (
        f"OK: deployed {total - 1} of {total} wrapper(s) (0 written, {total - 1} already the same, 1 left as is)"
        in left.stdout
    ), diagnostic(left)
    assert f"OK: deployed {total} of {total} wrapper(s) (0 written, {total} already the same, 0 left as is)" in (
        left.stdout
    ), diagnostic(left)
    contract = parse_error_contract(left.stderr)
    assert contract is not None and contract["error"] == "agents_install.changed_left", diagnostic(left)
    assert f"claude/{sandbox.names[0]}" in contract["message"]

    # The remedy is this verb with --force, runnable as printed.
    remedy = shlex.split(contract["remedy"])
    assert remedy[0] == str(_SCRIPT) and remedy[-1] == "--force", contract["remedy"]
    forced = sandbox.run(*remedy[1:])
    assert forced.returncode == 0, diagnostic(forced)
    assert edited.read_bytes() == (sandbox.staging / f"{sandbox.names[0]}.md").read_bytes()


# ---------------------------------------------------------------------------
# Missing provider CLI, obsolete files, no staging
# ---------------------------------------------------------------------------


def test_provider_whose_cli_is_not_on_path_is_reported_and_skipped(sandbox: Sandbox) -> None:
    codex_only = sandbox.tmp / "codex-only-bin"
    codex_only.mkdir()
    Sandbox.add_stub(codex_only, "codex")
    assert (
        shutil.which("claude", path=sandbox.path(codex_only)) is None
    ), f"a claude binary is on the narrowed PATH {sandbox.path(codex_only)}; this test needs it absent"

    result = sandbox.run(bin_dir=codex_only)
    assert result.returncode == 0, diagnostic(result)
    assert "Skipping claude: CLI binary not found on PATH" in result.stdout, diagnostic(result)
    assert not (sandbox.home / ".claude").exists()
    assert (sandbox.default_home("codex") / f"{sandbox.names[0]}.md").is_file()


@pytest.mark.parametrize(
    "args,skipped",
    [([], "claude codex"), (["--provider", "codex"], "codex"), (["--dry-run"], "claude codex")],
    ids=["all", "one-provider", "dry-run"],
)
def test_every_requested_provider_skipped_exits_3_and_writes_nothing(
    sandbox: Sandbox, args: list[str], skipped: str
) -> None:
    no_cli = sandbox.tmp / "no-cli-bin"
    no_cli.mkdir()
    for name in _PROVIDERS:
        assert (
            shutil.which(name, path=sandbox.path(no_cli)) is None
        ), f"a {name} binary is on the narrowed PATH {sandbox.path(no_cli)}; this test needs it absent"
    before = _snapshot(sandbox.tmp)

    result = sandbox.run(*args, bin_dir=no_cli)
    assert result.returncode == 3, diagnostic(result)
    contract = parse_error_contract(result.stderr)
    assert contract is not None and contract["error"] == "install_agents.nothing_deployed", diagnostic(result)
    assert contract["message"].startswith("Nothing was deployed"), contract["message"]
    assert f"({skipped})" in contract["message"], contract["message"]
    assert "--dry-run" not in contract["remedy"] and contract["remedy"].startswith(shlex.quote(str(_SCRIPT)))
    assert result.stderr.rstrip().splitlines()[-1].startswith("remedy:"), diagnostic(result)
    assert _snapshot(sandbox.tmp) == before


def test_recorded_file_the_manifest_dropped_is_removed_and_an_unrecorded_one_kept(sandbox: Sandbox) -> None:
    home = sandbox.default_home("claude")
    home.mkdir(parents=True)
    (home / "retired-agent.md").write_text("# retired\n", encoding="utf-8")
    (home / "operator-agent.md").write_text("# mine\n", encoding="utf-8")
    sandbox.record.write_text("# fixture record\nretired-agent\n", encoding="utf-8")

    result = sandbox.run("--provider", "claude")
    assert result.returncode == 0, diagnostic(result)
    assert not (home / "retired-agent.md").exists(), diagnostic(result)
    assert (home / "operator-agent.md").is_file()
    assert ai.read_manifest_names(sandbox.record) == sandbox.names


def test_a_dropped_file_is_removed_from_both_homes_by_one_provider_deploy_after_the_other(sandbox: Sandbox) -> None:
    homes = {p: sandbox.default_home(p) for p in _PROVIDERS}
    for home in homes.values():
        home.mkdir(parents=True)
        (home / "retired-agent.md").write_text("# retired\n", encoding="utf-8")
    sandbox.record.write_text("# fixture record\nretired-agent\n", encoding="utf-8")

    first = sandbox.run("--provider", "codex")
    assert first.returncode == 0, diagnostic(first)
    assert not (homes["codex"] / "retired-agent.md").exists(), diagnostic(first)
    assert (homes["claude"] / "retired-agent.md").is_file()
    assert ai.read_manifest_names(sandbox.record) == [*sandbox.names, "retired-agent"]

    second = sandbox.run("--provider", "claude")
    assert second.returncode == 0, diagnostic(second)
    assert not (homes["claude"] / "retired-agent.md").exists(), diagnostic(second)
    assert ai.read_manifest_names(sandbox.record) == sandbox.names


def test_root_with_no_staged_agent_files_is_refused(sandbox: Sandbox) -> None:
    shutil.rmtree(sandbox.staging)
    before = _snapshot(sandbox.tmp)
    result = sandbox.run()
    assert result.returncode == 1, diagnostic(result)
    contract = parse_error_contract(result.stderr)
    assert contract is not None and contract["error"] == "install_agents.staging_missing", diagnostic(result)
    assert contract["remedy"].endswith(f"{sandbox.root}/scripts/upgrade.sh"), contract["remedy"]
    assert _snapshot(sandbox.tmp) == before


def _error_lines(result: subprocess.CompletedProcess) -> list[str]:
    """The error-contract ``error:`` lines in a run's combined output."""
    return [line for line in (result.stdout + result.stderr).splitlines() if line.startswith("error:")]


@pytest.mark.parametrize("args", [[], ["--list"], ["--dry-run"]], ids=["deploy", "list", "dry-run"])
def test_older_python3_prints_the_guard_refusal_as_the_only_error(sandbox: Sandbox, args: list[str]) -> None:
    log = sandbox.tmp / "python39.log"
    stub = sandbox.bin / "python3"
    stub.write_text(
        "#!/usr/bin/env bash\n"
        f'printf "%s\\n" "$*" >> "{log}"\n'
        'if [[ "${1:-}" == "--version" ]]; then echo "Python 3.9.18"; exit 0; fi\n'
        "exit 1\n",
        encoding="utf-8",
    )
    stub.chmod(0o755)
    before = _snapshot(sandbox.root)

    result = sandbox.run(*args)
    assert result.returncode != 0, diagnostic(result)
    assert _error_lines(result) == ["error:   python_version_guard.too_old"], diagnostic(result)
    assert "install_agents.home_unwritable" not in result.stdout + result.stderr, diagnostic(result)
    assert not (sandbox.home / ".claude").exists() and not (sandbox.home / ".codex").exists()
    assert _snapshot(sandbox.root) == before
    assert set(log.read_text(encoding="utf-8").splitlines()) == {"--version"}, diagnostic(result)


@pytest.mark.skipif(os.geteuid() == 0, reason="root can create directories under a read-only HOME")
def test_agent_home_that_cannot_be_created_on_a_supported_python3_is_home_unwritable(sandbox: Sandbox) -> None:
    sandbox.home.chmod(0o555)
    try:
        result = sandbox.run("--provider", "claude")
    finally:
        sandbox.home.chmod(0o755)
    assert result.returncode == 1, diagnostic(result)
    assert _error_lines(result) == ["error:   install_agents.home_unwritable"], diagnostic(result)
    contract = parse_error_contract(result.stderr)
    assert contract is not None, diagnostic(result)
    assert str(sandbox.default_home("claude")) in contract["message"], contract["message"]
    assert contract["remedy"] == f"ls -ld {shlex.quote(str(sandbox.home / '.claude'))}", contract["remedy"]


# ---------------------------------------------------------------------------
# Help and usage errors
# ---------------------------------------------------------------------------


def test_help_lists_exactly_the_declared_flags(sandbox: Sandbox) -> None:
    result = sandbox.run("--help")
    assert result.returncode == 0, diagnostic(result)
    exit_codes = " ".join(result.stdout.split("Exit codes:", 1)[1].split())
    assert "every requested provider was skipped for its missing CLI binary, so nothing was deployed" in exit_codes
    options = result.stdout.split("Options:\n", 1)[1].split("\n\n", 1)[0]
    listed = [line.split()[0].rstrip(",") for line in options.splitlines()]
    expected = [
        "--provider",
        "--claude-home",
        "--codex-home",
        "--list",
        "--json",
        "--dry-run",
        "--force",
        "--kanban-root",
        "--help",
    ]
    assert listed == expected, options
    # --kanban-root is the bootstrap flag every verb's help prints; the manifest declares the verb's own flags.
    declared = [flag for flag in expected if flag != "--kanban-root"]
    assert ["--" + f for f in load_manifest()["install-agents"].flags] == declared


@pytest.mark.parametrize(
    "args,error,wording",
    [
        (["--bogus"], "install_agents.unknown_argument", "install-agents.sh: unknown argument: --bogus"),
        (["stray"], "install_agents.unknown_argument", "install-agents.sh: unknown argument: stray"),
        (["--provider"], "install_agents.option_value_required", "--provider needs a value"),
        (["--provider", "gemini"], "install_agents.unknown_provider", "--provider gemini"),
        (["--json"], "install_agents.json_needs_list", "without --list"),
        (["--list", "--force"], "install_agents.list_is_read_only", "--list only reads"),
    ],
    ids=["unknown-flag", "positional", "missing-value", "unknown-provider", "json-without-list", "list-with-force"],
)
def test_usage_errors_exit_2_with_a_dual_channel_block(
    sandbox: Sandbox, args: list[str], error: str, wording: str
) -> None:
    before = _snapshot(sandbox.tmp)
    result = sandbox.run(*args)
    assert result.returncode == 2, diagnostic(result)
    contract = parse_error_contract(result.stderr)
    assert contract is not None and contract["error"] == error, diagnostic(result)
    assert wording in contract["message"], diagnostic(result)
    assert _snapshot(sandbox.tmp) == before


# ---------------------------------------------------------------------------
# Named and default homes, and the shared function
# ---------------------------------------------------------------------------


def test_named_homes_receive_the_files_and_nothing_else_is_written(sandbox: Sandbox) -> None:
    t1, t2 = sandbox.tmp / "T1", sandbox.tmp / "T2"
    result = sandbox.run("--claude-home", str(t1), "--codex-home", str(t2))
    assert result.returncode == 0, diagnostic(result)
    for home in (t1, t2):
        assert sorted(p.name for p in home.iterdir()) == sorted(f"{n}.md" for n in sandbox.names)
    assert not (sandbox.home / ".claude").exists() and not (sandbox.home / ".codex").exists()


@pytest.mark.parametrize("variable", ["CLAUDE_CONFIG_DIR", "CODEX_HOME"])
@pytest.mark.parametrize("config_dir", [None, "", "provider-config"], ids=["unset", "empty", "set"])
def test_default_homes_equal_the_python_resolver(sandbox: Sandbox, variable: str, config_dir: str | None) -> None:
    extra = {}
    if config_dir is not None:
        extra[variable] = str(sandbox.tmp / config_dir) if config_dir else ""
    result = sandbox.run("--list", "--json", extra_env=extra)
    assert result.returncode == 0, diagnostic(result)
    env = {"HOME": str(sandbox.home), **extra}
    listed = {p["provider"]: p["home"] for p in json.loads(result.stdout)["providers"]}
    assert listed == {p: str(ai.provider_agents_home(p, env)) for p in _PROVIDERS}


def test_route_and_script_reach_the_shared_list_function(sandbox: Sandbox, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(sandbox.home))
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    monkeypatch.delenv("CODEX_HOME", raising=False)
    result = assert_route_cli_parity("install-agents", build_api_client(sandbox.root))
    assert result.response.status_code == 200, result.response.text
