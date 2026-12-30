"""Tests of scripts/install-agents.sh: which agent files it copies into a provider home, and what it leaves alone."""

from __future__ import annotations

import json
import pathlib
import shlex

import pytest

from tests.fixtures.recording_shims import RecordingShims
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.fixtures.served_root import serve
from tests.fixtures.tree_snapshot import snapshot
from tests.unit.shell_harness import BashResult, run_bash

SHIPPED = {"new": "A new agent.\n", "same": "An agent as it was.\n", "changed": "The shipped agent.\n"}
EDITED = "The operator's own agent.\n"


class Install:
    """A kanban root with staged agent files, both provider homes, and the verb run on them."""

    def __init__(self, tmp_path: pathlib.Path, shims: RecordingShims) -> None:
        self.tmp_path = tmp_path
        self.shims = shims
        self.root = tmp_path / "root"
        self.homes = {"claude": tmp_path / "home/.claude/agents", "codex": tmp_path / "home/.codex/agents"}
        self.root.mkdir()
        self.stage(SHIPPED)

    def stage(self, agents: dict[str, str]) -> None:
        """Stage *agents* as the installed version's, in place of what was staged."""
        folder = self.root / "subagents"
        folder.mkdir(exist_ok=True)
        (folder / "MANIFEST.txt").write_text("# the agents\n" + "\n".join(agents) + "\n", encoding="utf-8")
        for name, text in agents.items():
            (folder / f"{name}.md").write_text(text, encoding="utf-8")

    def put(self, provider: str, **agents: str) -> None:
        """Put *agents* in *provider*'s home."""
        self.homes[provider].mkdir(parents=True, exist_ok=True)
        for name, text in agents.items():
            (self.homes[provider] / f"{name}.md").write_text(text, encoding="utf-8")

    def agents(self, provider: str) -> dict[str, str]:
        """The agent files in *provider*'s home."""
        return {path.stem: path.read_text(encoding="utf-8") for path in self.homes[provider].glob("*")}

    def on_path(self, *providers: str) -> None:
        """Make the CLIs of *providers*, and of no other, the ones on PATH."""
        for name in self.homes:
            (self.shims.bin_dir / name).unlink(missing_ok=True)
        for name in providers:
            self.shims.add(name)

    @property
    def variables(self) -> dict[str, str]:
        return {
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(self.root),
            "KANBAN_ROOT": str(self.root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(self.tmp_path / "temp"),
        }

    def run(self, *options: str, stdin: str = "") -> BashResult:
        """Run the verb; what it leaves of *stdin* unread is the last line of the output."""
        env = build_scrubbed_env(
            home_dir=self.tmp_path / "home", extra_path_dirs=[self.shims.bin_dir], extra_env=self.variables
        )
        command = shlex.join(["bash", "scripts/install-agents.sh", *options])
        return run_bash(self.tmp_path, f"{command}; status=$?; cat; exit $status", base_env=env, stdin=stdin)


@pytest.fixture
def install(tmp_path: pathlib.Path, recording_shims: RecordingShims) -> Install:
    made = Install(tmp_path, recording_shims)
    made.on_path("claude", "codex")
    return made


@pytest.mark.rule("PROV-13")
def test_a_new_file_is_copied_and_an_edited_one_is_kept_and_reported_without_a_prompt(install: Install) -> None:
    install.put("claude", same=SHIPPED["same"], changed=EDITED)
    same = install.homes["claude"] / "same.md"
    before = same.stat()

    result = install.run(stdin="yes\n")

    assert install.agents("claude") == {**SHIPPED, "changed": EDITED}
    assert install.agents("codex") == SHIPPED
    after = same.stat()
    assert (after.st_ino, after.st_mtime_ns) == (before.st_ino, before.st_mtime_ns)
    assert result.returncode == 3
    assert "claude/changed" in result.stderr and "codex/changed" not in result.stderr
    assert result.stdout.endswith("\nyes\n")


@pytest.mark.rule("PROV-13")
def test_force_overwrites_an_edited_file(install: Install) -> None:
    install.put("claude", same=SHIPPED["same"], changed=EDITED)

    result = install.run("--force")

    assert result.returncode == 0, result.stderr
    assert install.agents("claude") == SHIPPED


@pytest.mark.rule("PROV-13")
@pytest.mark.parametrize(
    ("installed", "deployed", "exit_code"),
    [(["codex"], {"claude": False, "codex": True}, 0), ([], {"claude": False, "codex": False}, 3)],
    ids=["one-cli-missing", "both-clis-missing"],
)
def test_a_provider_whose_cli_is_not_on_path_is_skipped(
    install: Install, installed: list[str], deployed: dict[str, bool], exit_code: int
) -> None:
    install.on_path(*installed)

    result = install.run()

    assert {name: home.exists() for name, home in install.homes.items()} == deployed
    assert result.returncode == exit_code


@pytest.mark.rule("PROV-13")
@pytest.mark.parametrize("options", [["--list"], ["--list", "--json"], ["--dry-run"], ["--dry-run", "--force"]])
def test_a_list_and_a_dry_run_write_nothing(install: Install, options: list[str]) -> None:
    install.put("claude", same=SHIPPED["same"], changed=EDITED, dropped="An agent of an earlier version.\n")
    (install.root / ".installed-subagents").write_text("same\nchanged\ndropped\n", encoding="utf-8")
    before = snapshot(install.tmp_path)

    result = install.run(*options)

    assert snapshot(install.tmp_path) == before
    assert [name for name in SHIPPED if name not in result.stdout] == []


@pytest.mark.rule("PROV-13")
@pytest.mark.parametrize("deploys", [["claude codex"], ["claude", "codex"]], ids=["together", "one-after-the-other"])
def test_a_file_the_manifest_dropped_leaves_both_homes(install: Install, deploys: list[str]) -> None:
    install.run()
    for provider in install.homes:
        install.put(provider, own=EDITED)
    kept = {name: text for name, text in SHIPPED.items() if name != "same"}
    install.stage(kept)

    for providers in deploys:
        install.on_path(*providers.split())
        assert install.run().returncode == 0

    assert {name: install.agents(name) for name in install.homes} == dict.fromkeys(
        install.homes, {**kept, "own": EDITED}
    )


@pytest.mark.rule("PROV-13")
def test_the_json_list_is_the_one_the_agents_route_returns(install: Install, monkeypatch: pytest.MonkeyPatch) -> None:
    install.put("claude", same=SHIPPED["same"], changed=EDITED)

    listed = json.loads(install.run("--list", "--json").stdout)
    client = serve(install.root, monkeypatch)
    monkeypatch.setenv("HOME", str(install.tmp_path / "home"))
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    monkeypatch.delenv("CODEX_HOME", raising=False)
    route = client.get("/agents").json()

    assert route.pop("warnings") == []
    assert route == listed
    states = {p["provider"]: {agent["name"]: agent["state"] for agent in p["agents"]} for p in listed["providers"]}
    assert states == {"claude": {name: name for name in SHIPPED}, "codex": dict.fromkeys(SHIPPED, "new")}
