"""
test_container_build.py
=======================
scripts/container-build.sh builds kanban images through the checkout's
docker/build.sh, one call per flavor:

  * named flavors are built in the order given, each as
    ``docker/build.sh FLAVOR --tag FLAVOR``, so no build tags
    pgai-kanban:latest; --all builds the declared flavors in manifest order;
    an undeclared flavor folder is built only when named; --no-cache,
    --engine, --uid and --gid reach every docker/build.sh call;
  * --latest FLAVOR tags that flavor's image as pgai-kanban:latest; without
    it a present default tag is never named by any engine command, and an
    absent one is set to the first flavor built, which the output says;
  * a failing flavor does not stop the rest: the closing lines name each
    flavor as built or FAILED and the exit code is 0 only when all built;
  * before the first build (--dry-run included) it prints the checkout and
    its VERSION beside the installed root's VERSION, with one WARNING line
    when they differ, and still runs every build; --list prints no header;
  * --list builds nothing and reports each flavor's facts;
  * refusals (no checkout, unknown flavor, engine not on PATH, an empty
    --engine=, --uid= or --gid=) are dual-channel, start no engine command,
    and their remedies are the command with --dev-tree or --list, or --help;
  * inside an agent wake it prints one SKIPPED line and calls no engine.

No test reaches a real engine. The checkout is this tree (its docker/build.sh
runs against the fake engine, tests.fixtures.fake_container_engine, first on
PATH), and every subprocess runs with an environment built from an explicit
set (tests.fixtures.scrubbed_subprocess_env), a throwaway kanban root, HOME
and temp dir.
"""

from __future__ import annotations

import pathlib
import shlex
import subprocess
import sys

import pytest

from tests.fixtures.container_images import load_container_images
from tests.fixtures.fake_container_engine import FakeEngine
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env

_TEAM_DIR = pathlib.Path(__file__).resolve().parents[2]
_REPO_ROOT = _TEAM_DIR.parent
_BUILD_CMD_SH = _TEAM_DIR / "scripts" / "container-build.sh"
_DEFAULT_REF = "pgai-kanban:latest"
# The third flavor the manifest declares.
_THIRD = "claude-abliterated"
# A flavor folder a fixture checkout carries that the manifest leaves out:
# the repository itself ships none.
_UNDECLARED = "experimental"
_SKIP_KEY = "key=container_tier.operator_only"
_EXAMPLE_DEV_TREE = "/srv/develop/pgai-agent-kanban"


def _diagnostic(result: subprocess.CompletedProcess) -> str:
    return f"rc={result.returncode}\n--- stdout ---\n{result.stdout}\n--- stderr ---\n{result.stderr}"


def _contract(stderr: str) -> dict:
    """The error/message/remedy fields of the dual-channel block in *stderr*."""
    fields = {}
    for line in stderr.splitlines():
        for key in ("error", "message", "remedy"):
            prefix = f"{key}:"
            if line.startswith(prefix) and key not in fields:
                fields[key] = line[len(prefix) :].strip()
    return fields


class _Sandbox:
    """A throwaway kanban root, HOME and temp dir, and a fake docker first on PATH."""

    def __init__(self, tmp_path: pathlib.Path) -> None:
        self.tmp = tmp_path
        self.root = (tmp_path / "kanban_root").resolve()
        self.root.mkdir()
        self.home = (tmp_path / "home").resolve()
        self.home.mkdir()
        self.temp = tmp_path / "pgai_tmp"
        self.temp.mkdir()
        self.engine = FakeEngine(tmp_path / "engine", name="docker", scenario={"images": []})
        self.podman = FakeEngine(tmp_path / "podman_engine", name="podman", scenario={"images": []})
        # The interpreter running this test answers python3 inside the scripts.
        self.py_bin = tmp_path / "py_bin"
        self.py_bin.mkdir()
        (self.py_bin / "python3").symlink_to(pathlib.Path(sys.executable))

    def scenario(self, **changes) -> None:
        scenario = self.engine.scenario()
        scenario.update(changes)
        self.engine.set_scenario(scenario)

    def env(self, *, wake: bool = False, dev_tree: pathlib.Path | None = _REPO_ROOT) -> dict:
        extra = {
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(self.root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(self.temp),
        }
        if dev_tree is not None:
            extra["PGAI_DEV_TREE_PATH"] = str(dev_tree)
        if wake:
            extra["PGAI_AGENT_WAKE_ACTIVE"] = "1"
        env = build_scrubbed_env(
            home_dir=self.home,
            extra_path_dirs=(self.engine.bin_dir, self.podman.bin_dir, self.py_bin),
            extra_env=extra,
        )
        if not wake:
            assert "PGAI_AGENT_WAKE_ACTIVE" not in env
        if dev_tree is None:
            assert "PGAI_DEV_TREE_PATH" not in env
        return env

    def run(self, *args: str, **env_options) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["bash", str(_BUILD_CMD_SH), *args],
            capture_output=True,
            text=True,
            env=self.env(**env_options),
            cwd=str(self.tmp),
            timeout=120,
        )

    def run_printed(self, command: str, **env_options) -> subprocess.CompletedProcess:
        """Run a remedy exactly as printed."""
        return subprocess.run(
            ["bash", "-c", command],
            capture_output=True,
            text=True,
            env=self.env(**env_options),
            cwd=str(self.tmp),
            timeout=120,
        )

    def calls_named(self, command: str) -> list[list[str]]:
        return [r["argv"] for r in self.engine.records() if r["command"] == command]

    def image_id(self, ref: str) -> str:
        return self.engine.scenario()["image_meta"][ref]["id"]


@pytest.fixture
def sandbox(tmp_path: pathlib.Path) -> _Sandbox:
    return _Sandbox(tmp_path)


def _checkout_with_undeclared_flavor(tmp_path: pathlib.Path) -> pathlib.Path:
    """A checkout whose team/ and declared flavor folders are this tree's,
    plus docker/<_UNDECLARED>/Dockerfile, a folder the manifest leaves out."""
    tree = tmp_path / "checkout"
    docker = tree / "docker"
    docker.mkdir(parents=True)
    (tree / "team").symlink_to(_TEAM_DIR)
    for entry in (_REPO_ROOT / "docker").iterdir():
        (docker / entry.name).symlink_to(entry)
    (docker / _UNDECLARED).mkdir()
    (docker / _UNDECLARED / "Dockerfile").write_text("FROM scratch\n", encoding="utf-8")
    return tree


def _build_commands(result: subprocess.CompletedProcess) -> list[list[str]]:
    """The engine build commands a --dry-run printed, as argv lists."""
    commands = []
    for line in result.stdout.splitlines():
        words = shlex.split(line)
        if len(words) > 1 and words[1] == "build":
            commands.append(words)
    return commands


def _tags(argv: list[str]) -> list[str]:
    return [argv[i + 1] for i, arg in enumerate(argv[:-1]) if arg == "-t"]


def _built_flavor(argv: list[str]) -> str:
    """The flavor a build argv builds: the folder holding its -f Dockerfile."""
    return pathlib.Path(argv[argv.index("-f") + 1]).parent.name


# ---------------------------------------------------------------------------
# Which flavors are built, and with which tags
# ---------------------------------------------------------------------------


def test_dry_run_prints_one_build_per_named_flavor_none_tagging_latest(sandbox: _Sandbox) -> None:
    result = sandbox.run("debian", "rocky9", "--dry-run")
    detail = _diagnostic(result)

    assert result.returncode == 0, detail
    commands = _build_commands(result)
    assert [_built_flavor(c) for c in commands] == ["debian", "rocky9"], detail
    for command, flavor in zip(commands, ["debian", "rocky9"], strict=True):
        assert set(_tags(command)) == {f"pgai-kanban:{flavor}"}, detail
        assert _DEFAULT_REF not in command, detail
    assert sandbox.engine.calls() == [], "a dry run must start no engine command"


def test_all_dry_run_builds_every_declared_flavor_in_manifest_order(sandbox: _Sandbox) -> None:
    declared = load_container_images(_REPO_ROOT)
    assert declared and _UNDECLARED not in declared

    result = sandbox.run("--all", "--dry-run")
    detail = _diagnostic(result)

    assert result.returncode == 0, detail
    assert [_built_flavor(c) for c in _build_commands(result)] == declared, detail


def test_undeclared_flavor_is_built_only_when_named(sandbox: _Sandbox) -> None:
    checkout = _checkout_with_undeclared_flavor(sandbox.tmp)
    everything = sandbox.run("--all", "--dry-run", dev_tree=checkout)
    named = sandbox.run("--all", _UNDECLARED, "--dry-run", dev_tree=checkout)

    assert everything.returncode == 0, _diagnostic(everything)
    assert [_built_flavor(c) for c in _build_commands(everything)] == load_container_images(_REPO_ROOT)
    assert named.returncode == 0, _diagnostic(named)
    assert [_built_flavor(c) for c in _build_commands(named)] == [*load_container_images(_REPO_ROOT), _UNDECLARED]


def test_pass_through_options_reach_every_build(sandbox: _Sandbox) -> None:
    result = sandbox.run(
        "debian", "rocky9", "--no-cache", "--engine", "podman", "--uid", "1001", "--gid", "1002", "--dry-run"
    )
    detail = _diagnostic(result)

    assert result.returncode == 0, detail
    commands = _build_commands(result)
    assert len(commands) == 2, detail
    for command in commands:
        assert command[0] == "podman", detail
        assert "--no-cache" in command, detail
        assert "KANBAN_UID=1001" in command and "KANBAN_GID=1002" in command, detail


def test_real_builds_run_each_flavor_once_through_the_engine(sandbox: _Sandbox) -> None:
    sandbox.scenario(images=[_DEFAULT_REF])
    result = sandbox.run("rocky9", "debian")
    detail = _diagnostic(result)

    assert result.returncode == 0, detail
    builds = sandbox.calls_named("build")
    assert [_built_flavor(b) for b in builds] == ["rocky9", "debian"], detail
    assert "container-build.sh: rocky9: built (pgai-kanban:rocky9)" in result.stdout, detail
    assert "container-build.sh: debian: built (pgai-kanban:debian)" in result.stdout, detail
    lines = (sandbox.root / "logs" / "docker-use.log").read_text(encoding="utf-8").splitlines()
    starts = [line for line in lines if " START " in line]
    finishes = [line for line in lines if " FINISH " in line]
    assert len(starts) == 1 and "script=container-build.sh" in starts[0], lines
    assert len(finishes) == 1 and "exit=0" in finishes[0], lines


# ---------------------------------------------------------------------------
# The checkout and VERSION header
# ---------------------------------------------------------------------------


def _checkout_version() -> str:
    return (_REPO_ROOT / "VERSION").read_text(encoding="utf-8").strip()


def _warning_lines(text: str) -> list[str]:
    return [line for line in text.splitlines() if line.startswith("WARNING")]


@pytest.mark.parametrize("installed", ["same", "different"])
def test_build_prints_checkout_and_both_versions_before_the_first_build(sandbox: _Sandbox, installed: str) -> None:
    checkout_version = _checkout_version()
    installed_version = checkout_version if installed == "same" else "v0.0.1-installed"
    (sandbox.root / "VERSION").write_text(f"{installed_version}\n", encoding="utf-8")
    sandbox.scenario(images=[_DEFAULT_REF])
    result = sandbox.run("debian", "rocky9")
    detail = _diagnostic(result)

    assert result.returncode == 0, detail
    assert [_built_flavor(b) for b in sandbox.calls_named("build")] == ["debian", "rocky9"], detail
    lines = result.stdout.splitlines()
    header = [i for i, line in enumerate(lines) if line.startswith("container-build.sh: checkout ")]
    first_build = next(i for i, line in enumerate(lines) if line.startswith("container-build.sh: building "))
    assert len(header) == 1 and header[0] < first_build, detail
    assert lines[header[0]] == (
        f"container-build.sh: checkout {_REPO_ROOT} VERSION {checkout_version}; "
        f"installed root {sandbox.root} VERSION {installed_version}"
    ), detail
    warnings = _warning_lines(result.stdout) + _warning_lines(result.stderr)
    if installed == "same":
        assert warnings == [], detail
    else:
        assert len(warnings) == 1, detail
        assert checkout_version in warnings[0] and installed_version in warnings[0], detail
        assert header[0] < lines.index(warnings[0]) < first_build, detail


def test_dry_run_prints_the_version_header_and_one_warning_when_versions_differ(sandbox: _Sandbox) -> None:
    (sandbox.root / "VERSION").write_text("v0.0.1-installed\n", encoding="utf-8")
    result = sandbox.run("debian", "rocky9", "--dry-run")
    detail = _diagnostic(result)

    assert result.returncode == 0, detail
    assert len(_build_commands(result)) == 2, detail
    assert f"container-build.sh: checkout {_REPO_ROOT} VERSION {_checkout_version()};" in result.stderr, detail
    assert len(_warning_lines(result.stdout) + _warning_lines(result.stderr)) == 1, detail


def test_a_missing_installed_version_warns_once_and_still_builds(sandbox: _Sandbox) -> None:
    sandbox.scenario(images=[_DEFAULT_REF])
    result = sandbox.run("debian")
    detail = _diagnostic(result)

    assert result.returncode == 0, detail
    assert f"installed root {sandbox.root} VERSION unknown" in result.stdout, detail
    warnings = _warning_lines(result.stdout) + _warning_lines(result.stderr)
    assert len(warnings) == 1 and str(sandbox.root / "VERSION") in warnings[0], detail
    assert [_built_flavor(b) for b in sandbox.calls_named("build")] == ["debian"], detail


def test_list_prints_no_checkout_version_header(sandbox: _Sandbox) -> None:
    (sandbox.root / "VERSION").write_text("v0.0.1-installed\n", encoding="utf-8")
    result = sandbox.run("--list")
    detail = _diagnostic(result)

    assert result.returncode == 0, detail
    assert "VERSION" not in result.stdout and "VERSION" not in result.stderr, detail
    assert _warning_lines(result.stdout) + _warning_lines(result.stderr) == [], detail


# ---------------------------------------------------------------------------
# The default tag
# ---------------------------------------------------------------------------


def test_latest_moves_the_default_tag_to_that_flavor(sandbox: _Sandbox) -> None:
    sandbox.scenario(images=[_DEFAULT_REF])
    result = sandbox.run("debian", "rocky9", "--latest", "debian")
    detail = _diagnostic(result)

    assert result.returncode == 0, detail
    assert sandbox.calls_named("tag") == [["tag", "pgai-kanban:debian", _DEFAULT_REF]], detail
    assert sandbox.image_id(_DEFAULT_REF) == sandbox.image_id("pgai-kanban:debian"), detail
    assert f"{_DEFAULT_REF} set to debian" in result.stdout, detail


def test_without_latest_a_present_default_tag_is_never_named(sandbox: _Sandbox) -> None:
    sandbox.scenario(images=[_DEFAULT_REF], image_meta={_DEFAULT_REF: {"id": "sha256:before"}})
    result = sandbox.run("debian", "rocky9")
    detail = _diagnostic(result)

    assert result.returncode == 0, detail
    assert all(_DEFAULT_REF not in argv for argv in sandbox.engine.calls()), sandbox.engine.calls()
    assert sandbox.image_id(_DEFAULT_REF) == "sha256:before", detail
    assert f"{_DEFAULT_REF} left as it was" in result.stdout, detail


def test_absent_default_tag_is_set_to_the_first_flavor_built_and_said(sandbox: _Sandbox) -> None:
    result = sandbox.run("rocky9", "debian")
    detail = _diagnostic(result)

    assert result.returncode == 0, detail
    assert sandbox.calls_named("tag") == [["tag", "pgai-kanban:rocky9", _DEFAULT_REF]], detail
    assert sandbox.image_id(_DEFAULT_REF) == sandbox.image_id("pgai-kanban:rocky9"), detail
    assert f"{_DEFAULT_REF} was not in the image store; set it to rocky9" in result.stdout, detail


# ---------------------------------------------------------------------------
# A failing flavor
# ---------------------------------------------------------------------------


def test_one_failing_flavor_does_not_stop_the_others(sandbox: _Sandbox) -> None:
    sandbox.scenario(images=[_DEFAULT_REF], build_failures=["rocky9"])
    result = sandbox.run("debian", "rocky9", _THIRD)
    detail = _diagnostic(result)

    assert result.returncode != 0, detail
    assert [_built_flavor(b) for b in sandbox.calls_named("build")] == ["debian", "rocky9", _THIRD], detail
    images = sandbox.engine.scenario()["images"]
    assert "pgai-kanban:debian" in images and f"pgai-kanban:{_THIRD}" in images, detail
    assert "pgai-kanban:rocky9" not in images, detail
    closing = [line for line in result.stdout.splitlines() if ": built (" in line or ": FAILED (" in line]
    assert closing == [
        "container-build.sh: debian: built (pgai-kanban:debian)",
        "container-build.sh: rocky9: FAILED (docker/build.sh exit 1)",
        f"container-build.sh: {_THIRD}: built (pgai-kanban:{_THIRD})",
    ], detail
    contract = _contract(result.stderr)
    assert contract.get("error") == "container_build.build_failed", detail
    assert contract.get("remedy") == f"{_BUILD_CMD_SH} rocky9", detail


def test_a_failed_latest_flavor_leaves_the_default_tag_alone(sandbox: _Sandbox) -> None:
    sandbox.scenario(images=[_DEFAULT_REF], build_failures=["debian"])
    result = sandbox.run("debian", "--latest", "debian")
    detail = _diagnostic(result)

    assert result.returncode == 1, detail
    assert sandbox.calls_named("tag") == [], detail
    assert f"{_DEFAULT_REF} was not moved: debian failed to build" in result.stdout, detail


# ---------------------------------------------------------------------------
# --list
# ---------------------------------------------------------------------------


def test_list_reports_each_flavor_and_builds_nothing(sandbox: _Sandbox) -> None:
    created = "2026-11-30 09:15:00 +0000 UTC"
    sandbox.scenario(
        images=["pgai-kanban:debian", _DEFAULT_REF, "other:image"],
        image_meta={
            "pgai-kanban:debian": {"id": "sha256:deb", "created": created},
            _DEFAULT_REF: {"id": "sha256:deb", "created": created},
        },
    )
    result = sandbox.run("--list")
    detail = _diagnostic(result)

    assert result.returncode == 0, detail
    assert sandbox.engine.commands() == ["images"], detail
    rows = {line.split()[0]: line.split() for line in result.stdout.splitlines() if line.split()}
    assert rows["debian"][1:5] == ["yes", "present", "yes", "2026-11-30"], detail
    assert rows["rocky9"][1:5] == ["yes", "absent", "no", "-"], detail
    assert rows[_THIRD][1:5] == ["yes", "absent", "no", "-"], detail
    assert f"{_DEFAULT_REF} names: debian" in result.stdout, detail


def test_list_reports_an_undeclared_flavor_folder_as_not_declared(sandbox: _Sandbox) -> None:
    result = sandbox.run("--list", dev_tree=_checkout_with_undeclared_flavor(sandbox.tmp))
    detail = _diagnostic(result)

    assert result.returncode == 0, detail
    rows = {line.split()[0]: line.split() for line in result.stdout.splitlines() if line.split()}
    assert rows[_UNDECLARED][1:5] == ["no", "absent", "no", "-"], detail
    assert rows[_THIRD][1] == "yes", detail


# ---------------------------------------------------------------------------
# Refusals
# ---------------------------------------------------------------------------


def test_no_checkout_is_refused_with_a_dev_tree_remedy(sandbox: _Sandbox) -> None:
    result = sandbox.run("debian", "rocky9", dev_tree=None)
    detail = _diagnostic(result)

    assert result.returncode == 1, detail
    contract = _contract(result.stderr)
    assert contract.get("error") == "container_build.no_checkout", detail
    assert contract.get("remedy") == f"{_BUILD_CMD_SH} debian rocky9 --dev-tree {_EXAMPLE_DEV_TREE}", detail
    assert sandbox.engine.calls() == [], detail


def test_a_dev_tree_without_build_sh_is_refused(sandbox: _Sandbox) -> None:
    result = sandbox.run("debian", "--dev-tree", str(sandbox.home))
    detail = _diagnostic(result)

    assert result.returncode == 1, detail
    assert _contract(result.stderr).get("error") == "container_build.no_checkout", detail
    assert "holds no docker/build.sh" in result.stderr, detail
    assert sandbox.engine.calls() == [], detail


def test_unknown_flavor_is_refused_and_its_list_remedy_runs(sandbox: _Sandbox) -> None:
    result = sandbox.run("debian", "no-such-flavor")
    detail = _diagnostic(result)

    assert result.returncode == 2, detail
    contract = _contract(result.stderr)
    assert contract.get("error") == "container_build.unknown_flavor", detail
    assert "no-such-flavor" in contract.get("message", ""), detail
    assert contract.get("remedy") == f"{_BUILD_CMD_SH} --list", detail
    assert sandbox.engine.calls() == [], detail

    listed = sandbox.run_printed(contract["remedy"])
    assert listed.returncode == 0, _diagnostic(listed)
    assert "debian" in listed.stdout and sandbox.calls_named("build") == [], _diagnostic(listed)


def test_unknown_latest_flavor_is_refused(sandbox: _Sandbox) -> None:
    result = sandbox.run("debian", "--latest", "no-such-flavor")
    detail = _diagnostic(result)

    assert result.returncode == 2, detail
    assert _contract(result.stderr).get("error") == "container_build.unknown_flavor", detail
    assert sandbox.engine.calls() == [], detail


def test_engine_not_on_path_is_refused(sandbox: _Sandbox) -> None:
    (sandbox.root / "kanban.cfg").write_text(
        "[docker]\ndocker_exe = pgai-test-engine-that-does-not-exist\n", encoding="utf-8"
    )
    result = sandbox.run("debian")
    detail = _diagnostic(result)

    assert result.returncode == 1, detail
    assert _contract(result.stderr).get("error") == "container_build.engine_not_found", detail
    assert "pgai-test-engine-that-does-not-exist" in result.stderr, detail
    assert sandbox.engine.calls() == [] and sandbox.podman.calls() == [], detail


@pytest.mark.parametrize(
    "args",
    [
        [],
        ["--list", "debian"],
        ["--bogus"],
        ["debian", "--engine", "lxc"],
        ["debian", "--uid", "abc"],
        ["debian", "--engine=", "--dry-run"],
        ["debian", "--uid=", "--dry-run"],
        ["debian", "--gid=", "--dry-run"],
    ],
    ids=["nothing", "list-with-flavor", "unknown-option", "bad-engine", "bad-uid", "empty-engine", "empty-uid", "empty-gid"],
)
def test_usage_errors_refuse_with_exit_2(sandbox: _Sandbox, args: list[str]) -> None:
    result = sandbox.run(*args)
    detail = _diagnostic(result)

    assert result.returncode == 2, detail
    contract = _contract(result.stderr)
    assert contract.get("error") == "container_build.usage", detail
    assert contract.get("remedy") == f"{_BUILD_CMD_SH} --help", detail
    assert sandbox.engine.calls() == [], detail


# ---------------------------------------------------------------------------
# Operator-only, and --help
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("args", [["debian", "rocky9"], ["--list"]], ids=["build", "list"])
def test_inside_an_agent_wake_it_prints_skipped_and_calls_no_engine(sandbox: _Sandbox, args: list[str]) -> None:
    result = sandbox.run(*args, wake=True)
    detail = _diagnostic(result)

    assert result.returncode == 0, detail
    skipped = [line for line in result.stdout.splitlines() if "SKIPPED" in line]
    assert len(skipped) == 1 and skipped[0].startswith("container-build.sh: SKIPPED "), detail
    assert _SKIP_KEY in skipped[0], detail
    assert sandbox.engine.calls() == [], detail


def test_help_lists_every_option(sandbox: _Sandbox) -> None:
    result = sandbox.run("--help")
    detail = _diagnostic(result)

    assert result.returncode == 0, detail
    for option in (
        "FLAVOR",
        "--all",
        "--latest FLAVOR",
        "--list",
        "--dev-tree DIR",
        "--no-cache",
        "--engine",
        "--uid N",
        "--gid N",
        "--dry-run",
        "--help",
    ):
        assert option in result.stdout, f"{option} missing from --help\n{detail}"
    assert "tag pgai-kanban:FLAVOR pgai-kanban:latest" in result.stdout, detail
    assert sandbox.engine.calls() == [], detail
