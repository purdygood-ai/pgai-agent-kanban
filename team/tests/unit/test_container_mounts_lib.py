"""
test_container_mounts_lib.py
============================
Pins the workspace container's standard mounts and environment, assembled
by team/scripts/lib/container_mounts.sh and shared by every script that
starts the kanban container.

Two layers (team/TESTING.md, "Interface testing"):

  * Interface -- source the library and call container_mounts_assemble
    directly: the exact argument list it builds (HOME, the kanban root and
    the kanban's temp root realpath'd and mounted at matching paths, all
    three exported, extra mounts after them), its return status for a
    missing path (1), a malformed extra mount (2) and a temp root that
    cannot be made a directory (1, dual-channel, with a remedy that clears
    the refusal when run as printed -- or, when no home candidate and no
    TMPDIR is usable, one that names no path as creatable), and the order
    those checks run in. The temp root is the one lib/temp.sh resolves --
    PGAI_AGENT_KANBAN_TEMP_DIR, else the root's kanban.cfg [paths], else the
    default root (rebased under PGAI_TEST_TEMP_PARENT, so the live one is
    never touched) -- created with mode 700 when absent and used as found
    when present. With kanban.cfg [docker] docker_exe naming podman the list
    starts with the user-namespace mapping (--userns=keep-id); with docker
    it is unchanged.
  * Adapter -- run the real container-shell.sh under its own strict mode
    with a fake engine first on a test-controlled PATH and assert the
    calls the engine receives -- the managed container's state query, which
    the stub's empty answer reads as absent, the image presence probe, which
    its exit 0 reads as present, then the one run argv, byte for byte --
    plus the launcher's exit
    codes for a malformed --mount (2, before engine resolution) and a
    missing kanban root (1, engine never called). --new runs carry the temp
    root mount and variable for the default root and a kanban.cfg [paths]
    root holding a space.

No test builds an image, pulls one, or starts a container: the "engine" is
a bash stub that records its argv and exits 0, and every subprocess
environment is built from an explicit set (build_scrubbed_env) with a
throwaway kanban root, so neither the invoking shell's agent-wake signal
nor the operator's live install can reach the script under test.
"""

from __future__ import annotations

import os
import pathlib
import shlex
import stat
import subprocess

import pytest

from pgai_agent_kanban.lib.error_contract import parse_error_contract
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import BashResult, run_bash

_TEAM_DIR = pathlib.Path(__file__).resolve().parents[2]
_LIB = _TEAM_DIR / "scripts" / "lib" / "container_mounts.sh"
_LAUNCHER = _TEAM_DIR / "scripts" / "container-shell.sh"

# container-shell.sh with no --image-tag and no kanban.cfg [docker] image.
_DEFAULT_IMAGE_TAG = "pgai-kanban:latest"
# The managed container's state query container-shell.sh makes before it
# starts a temporary container (default name: no kanban.cfg [docker]
# container_name).
_STATE_QUERY = ["container", "inspect", "pgai-kanban"]


def _image_probe(image: str) -> list[str]:
    """The image presence check container-shell.sh makes before a temporary run."""
    return ["image", "inspect", image]


_CALL_END = "--end-of-call--"

# Records each invocation as one argv element per line, closed by a marker
# line, then exits 0 -- enough to recover every call's exact argv.
_FAKE_ENGINE = f"""#!/usr/bin/env bash
{{ printf '%s\\n' "$@"; printf '%s\\n' '{_CALL_END}'; }} >> "${{FAKE_ENGINE_LOG:?}}"
exit 0
"""


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


class _Sandbox:
    """A throwaway kanban root, home, temp dir and fake-engine bin dir.

    ``root`` and ``home`` are reached through symlinks (``root_link``,
    ``home_link``) so a test can prove the library resolves them with
    realpath before mounting.
    """

    def __init__(self, tmp_path: pathlib.Path) -> None:
        real = tmp_path / "real"
        self.root = real / "kanban_root"
        self.home = real / "home"
        self.temp = tmp_path / "tmp"
        self.bin_dir = tmp_path / "bin"
        links = tmp_path / "links"
        for directory in (self.root, self.home, self.temp, self.bin_dir, links):
            directory.mkdir(parents=True)
        self.root_link = links / "kanban_root"
        self.root_link.symlink_to(self.root)
        self.home_link = links / "home"
        self.home_link.symlink_to(self.home)
        self.engine_log = tmp_path / "engine-calls.log"
        engine = self.bin_dir / "docker"
        engine.write_text(_FAKE_ENGINE, encoding="utf-8")
        engine.chmod(0o755)
        # The temp root the scripts resolve: PGAI_AGENT_KANBAN_TEMP_DIR names
        # self.temp until a test calls without_temp_dir_override().
        self.temp_root = self.temp.resolve()
        self.temp_override: str | None = str(self.temp)
        self.scratch_parent = tmp_path / "scratch"

    def without_temp_dir_override(self) -> None:
        """Leave PGAI_AGENT_KANBAN_TEMP_DIR unset, so the root's kanban.cfg
        [paths] decides, else the default root -- which the resolver rebases
        under PGAI_TEST_TEMP_PARENT (set here to ``scratch_parent``)."""
        self.temp_override = None
        self.temp_root = self.scratch_parent / "pgai_kanban_tmp"

    def configure_temp_root(self, tmp_root: pathlib.Path, tmp_subdir: str) -> None:
        """Name a temp root in the kanban root's kanban.cfg [paths]."""
        self.without_temp_dir_override()
        (self.root / "kanban.cfg").write_text(
            f"[paths]\ntmp_root = {tmp_root}\ntmp_subdir = {tmp_subdir}\n", encoding="utf-8"
        )
        self.temp_root = tmp_root / tmp_subdir

    def env(self) -> dict[str, str]:
        """Subprocess env: fake engine first on PATH, no inherited wake signal."""
        extra_env = {
            "KANBAN_ROOT": str(self.root_link),
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(self.root_link),
            "PGAI_CONTAINER_TIER": "1",
            "PGAI_TEST_TEMP_PARENT": str(self.scratch_parent),
            "FAKE_ENGINE_LOG": str(self.engine_log),
        }
        if self.temp_override is not None:
            extra_env["PGAI_AGENT_KANBAN_TEMP_DIR"] = self.temp_override
        return build_scrubbed_env(home_dir=self.home_link, extra_path_dirs=[self.bin_dir], extra_env=extra_env)

    def engine_calls(self) -> list[list[str]]:
        """Every argv the fake engine received, in call order."""
        if not self.engine_log.exists():
            return []
        calls: list[list[str]] = []
        current: list[str] = []
        for line in self.engine_log.read_text(encoding="utf-8").splitlines():
            if line == _CALL_END:
                calls.append(current)
                current = []
            else:
                current.append(line)
        return calls

    def standard_args(self) -> list[str]:
        """The standard mount/env arguments, with all three paths realpath'd."""
        home, root, temp = str(self.home), str(self.root), str(self.temp_root)
        return [
            "-v",
            f"{home}:{home}",
            "-v",
            f"{root}:{root}",
            "-v",
            f"{temp}:{temp}",
            "-e",
            f"HOME={home}",
            "-e",
            f"PGAI_AGENT_KANBAN_ROOT_PATH={root}",
            "-e",
            f"PGAI_AGENT_KANBAN_TEMP_DIR={temp}",
        ]


def _assemble(
    tmp_path: pathlib.Path, box: _Sandbox, root: str, home: str, *mounts: str, before: str = ""
) -> BashResult:
    """Source the library, call container_mounts_assemble, print its results.

    stdout carries the four result variables (root, home, temp root, then
    one argument per line) and a final ``status=N`` line with the function's
    return status. ``before`` is shell text run verbatim in the same shell
    just ahead of the call -- a printed remedy, run as printed.
    """
    words = " ".join(shlex.quote(word) for word in ("test-caller", root, home, *mounts))
    script = (
        "set -euo pipefail\n"
        f"source {shlex.quote(str(_LIB))}\n"
        f"{before}\n"
        "status=0\n"
        f"container_mounts_assemble {words} || status=$?\n"
        'printf "root=%s\\n" "${CONTAINER_MOUNTS_KANBAN_ROOT}"\n'
        'printf "home=%s\\n" "${CONTAINER_MOUNTS_HOME}"\n'
        'printf "temp=%s\\n" "${CONTAINER_MOUNTS_TEMP_ROOT}"\n'
        'printf "arg=%s\\n" "${CONTAINER_MOUNTS_ARGS[@]}"\n'
        'printf "status=%s\\n" "${status}"\n'
    )
    return run_bash(tmp_path, script, base_env=box.env())


def _parsed(result: BashResult) -> dict[str, object]:
    lines = result.stdout.splitlines()
    return {
        "root": next(line[len("root=") :] for line in lines if line.startswith("root=")),
        "home": next(line[len("home=") :] for line in lines if line.startswith("home=")),
        "temp": next(line[len("temp=") :] for line in lines if line.startswith("temp=")),
        # printf with an empty array still prints one bare "arg=" line.
        "args": [line[len("arg=") :] for line in lines if line.startswith("arg=") and line != "arg="],
        "status": int(next(line[len("status=") :] for line in lines if line.startswith("status="))),
    }


def _launch(tmp_path: pathlib.Path, box: _Sandbox, *args: str) -> BashResult:
    command = " ".join(shlex.quote(word) for word in ("bash", str(_LAUNCHER), *args))
    return run_bash(tmp_path, command, base_env=box.env(), timeout=60)


# ---------------------------------------------------------------------------
# Interface: container_mounts_assemble
# ---------------------------------------------------------------------------


def test_assemble_mounts_resolved_home_and_root_at_matching_paths_then_extras(tmp_path: pathlib.Path) -> None:
    box = _Sandbox(tmp_path)
    result = _assemble(tmp_path, box, str(box.root_link), str(box.home_link), "/srv/a:/a", "/srv/b:/b:ro")
    got = _parsed(result)

    assert got["status"] == 0, result.stderr
    assert got["root"] == str(box.root), "kanban root was not resolved through its symlink"
    assert got["home"] == str(box.home), "home was not resolved through its symlink"
    assert got["args"] == box.standard_args() + ["-v", "/srv/a:/a", "-v", "/srv/b:/b:ro"], got["args"]


def test_assemble_without_extra_mounts_yields_only_the_standard_arguments(tmp_path: pathlib.Path) -> None:
    box = _Sandbox(tmp_path)
    result = _assemble(tmp_path, box, str(box.root), str(box.home))
    got = _parsed(result)

    assert got["status"] == 0, result.stderr
    assert got["args"] == box.standard_args(), got["args"]


def test_assemble_refuses_an_extra_mount_without_a_colon_with_status_two(tmp_path: pathlib.Path) -> None:
    box = _Sandbox(tmp_path)
    result = _assemble(tmp_path, box, str(box.root), str(box.home), "/srv/a:/a", "no-separator")
    got = _parsed(result)

    assert got["status"] == 2, result.stdout + result.stderr
    assert "test-caller: --mount value must be '<host-path>:<container-path>': 'no-separator'" in result.stderr
    assert got["args"] == [] and got["root"] == "" and got["home"] == "", got


def test_assemble_refuses_a_missing_or_empty_kanban_root_with_status_one(tmp_path: pathlib.Path) -> None:
    box = _Sandbox(tmp_path)
    missing = tmp_path / "no-such-root"
    for root in (str(missing), ""):
        result = _assemble(tmp_path, box, root, str(box.home))
        got = _parsed(result)
        assert got["status"] == 1, (root, result.stdout + result.stderr)
        assert (
            f"test-caller: PGAI_AGENT_KANBAN_ROOT_PATH is not set to an existing directory: '{root}'" in result.stderr
        ), result.stderr
        assert got["args"] == [], got


def test_assemble_refuses_a_missing_home_with_status_one(tmp_path: pathlib.Path) -> None:
    box = _Sandbox(tmp_path)
    missing = tmp_path / "no-such-home"
    result = _assemble(tmp_path, box, str(box.root), str(missing))
    got = _parsed(result)

    assert got["status"] == 1, result.stdout + result.stderr
    assert f"test-caller: $HOME is not set to an existing directory: '{missing}'" in result.stderr
    assert got["args"] == [], got


def test_assemble_checks_the_standard_paths_before_the_extra_mounts(tmp_path: pathlib.Path) -> None:
    """A missing kanban root wins over a malformed extra mount: status 1, not 2."""
    box = _Sandbox(tmp_path)
    result = _assemble(tmp_path, box, str(tmp_path / "no-such-root"), str(box.home), "no-separator")

    assert _parsed(result)["status"] == 1, result.stdout + result.stderr
    assert "--mount" not in result.stderr, result.stderr


@pytest.mark.parametrize("engine", ["podman", "/usr/bin/podman"])
def test_assemble_maps_the_operator_user_when_the_engine_is_podman(tmp_path: pathlib.Path, engine: str) -> None:
    box = _Sandbox(tmp_path)
    (box.root / "kanban.cfg").write_text(f"[docker]\ndocker_exe = {engine}\n", encoding="utf-8")
    result = _assemble(tmp_path, box, str(box.root), str(box.home), "/srv/a:/a")
    got = _parsed(result)

    assert got["status"] == 0, result.stderr
    assert got["args"] == ["--userns=keep-id", *box.standard_args(), "-v", "/srv/a:/a"], got["args"]


@pytest.mark.parametrize("cfg", [None, "[docker]\ndocker_exe = docker\n", "[docker]\ndocker_exe =\n"])
def test_assemble_adds_no_user_mapping_when_the_engine_is_docker(tmp_path: pathlib.Path, cfg: str | None) -> None:
    box = _Sandbox(tmp_path)
    if cfg is not None:
        (box.root / "kanban.cfg").write_text(cfg, encoding="utf-8")
    result = _assemble(tmp_path, box, str(box.root), str(box.home))
    got = _parsed(result)

    assert got["status"] == 0, result.stderr
    assert got["args"] == box.standard_args(), got["args"]


def _mode(path: pathlib.Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


def _use_default_temp_root(box: _Sandbox, tmp_path: pathlib.Path) -> None:
    box.without_temp_dir_override()


def _use_configured_temp_root(box: _Sandbox, tmp_path: pathlib.Path) -> None:
    box.configure_temp_root(tmp_path / "configured parent", "kanban temp")


_TEMP_ROOT_SOURCES = pytest.mark.parametrize(
    "use_temp_root",
    [_use_default_temp_root, _use_configured_temp_root],
    ids=["default-root", "kanban-cfg-paths-with-a-space"],
)


@_TEMP_ROOT_SOURCES
def test_assemble_mounts_and_exports_the_resolved_temp_root_creating_it_mode_700(
    tmp_path: pathlib.Path, use_temp_root
) -> None:
    box = _Sandbox(tmp_path)
    use_temp_root(box, tmp_path)
    assert not box.temp_root.exists()
    result = _assemble(tmp_path, box, str(box.root), str(box.home), "/srv/a:/a")
    got = _parsed(result)

    assert got["status"] == 0, result.stderr
    assert got["temp"] == str(box.temp_root), got
    # Each path is one array element: a space inside it splits nothing.
    assert got["args"] == box.standard_args() + ["-v", "/srv/a:/a"], got["args"]
    assert box.temp_root.is_dir() and _mode(box.temp_root) == 0o700, oct(_mode(box.temp_root))


def test_assemble_uses_an_existing_temp_root_as_found(tmp_path: pathlib.Path) -> None:
    box = _Sandbox(tmp_path)
    box.temp.chmod(0o755)
    marker = box.temp / "kept"
    marker.write_text("x", encoding="utf-8")
    result = _assemble(tmp_path, box, str(box.root), str(box.home))
    got = _parsed(result)

    assert got["status"] == 0, result.stderr
    assert got["args"] == box.standard_args(), got["args"]
    assert _mode(box.temp) == 0o755 and marker.read_text(encoding="utf-8") == "x"


def _file_in_the_way(box: _Sandbox, tmp_path: pathlib.Path) -> pathlib.Path:
    blocker = tmp_path / "not-a-dir"
    blocker.write_text("a file in the way", encoding="utf-8")
    return blocker


def _under_an_unwritable_parent(box: _Sandbox, tmp_path: pathlib.Path) -> pathlib.Path:
    parent = tmp_path / "read-only"
    parent.mkdir(mode=0o500)
    return parent / "sub"


def _file_at_the_first_candidate(box: _Sandbox, tmp_path: pathlib.Path) -> pathlib.Path:
    """A file where the remedy's first choice (~/.cache/pgai_kanban_tmp) would go."""
    blocker = box.home / ".cache" / "pgai_kanban_tmp"
    blocker.parent.mkdir()
    blocker.write_text("a file in the way", encoding="utf-8")
    return blocker


@pytest.mark.parametrize(
    ("make_unusable_temp_root", "remedy_dir"),
    [
        (_file_in_the_way, ".cache/pgai_kanban_tmp"),
        pytest.param(
            _under_an_unwritable_parent,
            ".cache/pgai_kanban_tmp",
            marks=pytest.mark.skipif(
                os.geteuid() == 0, reason="root writes through a mode-500 parent, so the refusal cannot be provoked"
            ),
        ),
        (_file_at_the_first_candidate, "pgai_kanban_tmp"),
    ],
    ids=["file-in-the-way", "unwritable-parent", "file-at-the-first-remedy-candidate"],
)
def test_assemble_refuses_a_temp_root_that_cannot_be_a_directory_dual_channel(
    tmp_path: pathlib.Path, make_unusable_temp_root, remedy_dir: str
) -> None:
    """The refusal's remedy, run as printed in the caller's shell, clears it."""
    box = _Sandbox(tmp_path)
    unusable = make_unusable_temp_root(box, tmp_path)
    box.temp_override = str(unusable)
    try:
        result = _assemble(tmp_path, box, str(box.root), str(box.home))
        got = _parsed(result)

        assert got["status"] == 1, result.stdout + result.stderr
        contract = parse_error_contract(result.stderr)
        assert contract is not None, result.stderr
        assert contract["error"] == "container_mounts.temp_root_unavailable", contract
        assert f"test-caller refused: the kanban temp root '{unusable}'" in contract["message"], contract
        assert got["args"] == [] and got["temp"] == "", got
        # The remedy points the override at a creatable directory inside this
        # test's own home, and names the command to rerun.
        alternative = box.home / remedy_dir
        assert contract["remedy"] == (
            f"export PGAI_AGENT_KANBAN_TEMP_DIR={shlex.quote(str(alternative))}"
            "  # a temp root this user can create; then run test-caller again from this shell"
        ), contract

        retried = _assemble(tmp_path, box, str(box.root), str(box.home), before=contract["remedy"])
        again = _parsed(retried)

        assert again["status"] == 0, retried.stderr
        assert again["temp"] == str(alternative), again
        assert alternative.is_dir() and _mode(alternative) == 0o700, oct(_mode(alternative))
    finally:
        if unusable.parent.name == "read-only":
            unusable.parent.chmod(0o700)


def _bash_quoted(text: str) -> str:
    """*text* as bash's printf %q renders it -- the quoting the remedy uses."""
    return subprocess.run(["bash", "-c", 'printf %q "$1"', "_", text], capture_output=True, text=True, check=True).stdout


@pytest.mark.skipif(
    os.geteuid() == 0, reason="root writes through a mode-500 home, so no home candidate can be made unusable"
)
@pytest.mark.parametrize("scratch_writable", [True, False], ids=["tmpdir-writable", "tmpdir-unwritable"])
def test_assemble_refusal_under_an_unwritable_home_names_no_uncreatable_path(
    tmp_path: pathlib.Path, scratch_writable: bool
) -> None:
    """With the home mode 500 and a file at the temp root, no home candidate is
    usable. A writable TMPDIR gets a mktemp -d remedy that clears the refusal
    when run as printed; with none, the remedy names no path as creatable and
    says what the operator must provide."""
    box = _Sandbox(tmp_path)
    unusable = _file_in_the_way(box, tmp_path)
    box.temp_override = str(unusable)
    scratch = tmp_path / "scratch dir"
    scratch.mkdir(mode=0o700 if scratch_writable else 0o500)
    set_tmpdir = f"export TMPDIR={shlex.quote(str(scratch))}"
    box.home.chmod(0o500)
    try:
        result = _assemble(tmp_path, box, str(box.root), str(box.home), before=set_tmpdir)
        got = _parsed(result)

        assert got["status"] == 1, result.stdout + result.stderr
        contract = parse_error_contract(result.stderr)
        assert contract is not None, result.stderr
        assert contract["error"] == "container_mounts.temp_root_unavailable", contract
        assert "a temp root this user can create" not in contract["remedy"], contract
        assert str(box.home / ".cache" / "pgai_kanban_tmp") not in contract["remedy"], contract

        retried = _assemble(
            tmp_path, box, str(box.root), str(box.home), before=f"{set_tmpdir}\n{contract['remedy']}"
        )
        again = _parsed(retried)

        if scratch_writable:
            template = _bash_quoted(str(scratch / "pgai_kanban_tmp.XXXXXX"))
            # anti-pattern-allowlist: 2 (justification: expected remedy text; mktemp gets a sandbox path template)
            assert contract["remedy"] == (
                f'export PGAI_AGENT_KANBAN_TEMP_DIR="$(mktemp -d {template})"'
                f"  # no temp root under {_bash_quoted(str(box.home))} is usable, so this creates a new private one"
                f" in {_bash_quoted(str(scratch))}; then run test-caller again from this shell"
            ), contract
            assert again["status"] == 0, retried.stderr
            created = pathlib.Path(str(again["temp"]))
            assert created.parent == scratch and created.name.startswith("pgai_kanban_tmp."), again
            assert created.is_dir() and _mode(created) == 0o700, oct(_mode(created))
        else:
            assert contract["remedy"] == (
                f"ls -ld -- {_bash_quoted(str(box.home))} {_bash_quoted(str(scratch))}"
                "  # no temp root this user can create was found under either; provide a directory this user"
                " can write, export PGAI_AGENT_KANBAN_TEMP_DIR naming it, then run test-caller again from this shell"
            ), contract
            # Run as printed it only lists the two locations; it claims no fix.
            assert again["status"] == 1, retried.stdout + retried.stderr
            assert list(scratch.iterdir()) == [] and not (box.home / ".cache").exists()
    finally:
        box.home.chmod(0o700)
        scratch.chmod(0o700)


def test_assemble_checks_the_extra_mounts_before_creating_the_temp_root(tmp_path: pathlib.Path) -> None:
    """A malformed extra mount returns 2 and leaves an absent temp root uncreated."""
    box = _Sandbox(tmp_path)
    box.without_temp_dir_override()
    result = _assemble(tmp_path, box, str(box.root), str(box.home), "no-separator")

    assert _parsed(result)["status"] == 2, result.stdout + result.stderr
    assert not box.temp_root.exists(), "the temp root was created before the --mount check refused"


# ---------------------------------------------------------------------------
# Adapter: container-shell.sh with a fake engine
# ---------------------------------------------------------------------------


def test_container_shell_issues_the_standard_run_argv_with_the_default_image(tmp_path: pathlib.Path) -> None:
    box = _Sandbox(tmp_path)
    result = _launch(tmp_path, box)

    assert result.returncode == 0, result.stderr
    assert box.engine_calls() == [
        _STATE_QUERY,
        _image_probe(_DEFAULT_IMAGE_TAG),
        ["run", "--rm", "-it", "--init", *box.standard_args(), _DEFAULT_IMAGE_TAG],
    ]
    assert (
        f"engine=docker image={_DEFAULT_IMAGE_TAG} " f"kanban_root={box.root} home={box.home}"
    ) in result.stderr, result.stderr


def test_container_shell_appends_each_mount_flag_after_the_standard_arguments(tmp_path: pathlib.Path) -> None:
    box = _Sandbox(tmp_path)
    result = _launch(
        tmp_path,
        box,
        "--mount",
        "/srv/a:/a",
        "--mount=/srv/b:/b",
        "--kanban-root",
        str(box.root_link),
        "-t",
        "custom:v9",
    )

    assert result.returncode == 0, result.stderr
    assert box.engine_calls() == [
        _STATE_QUERY,
        _image_probe("custom:v9"),
        ["run", "--rm", "-it", "--init", *box.standard_args(), "-v", "/srv/a:/a", "-v", "/srv/b:/b", "custom:v9"],
    ]


def test_container_shell_malformed_mount_exits_two_before_engine_resolution(tmp_path: pathlib.Path) -> None:
    """The configured engine cannot resolve (it would exit 1), so exit 2 proves
    the --mount shape is checked first, on any host."""
    box = _Sandbox(tmp_path)
    (box.root / "kanban.cfg").write_text("[docker]\ndocker_exe = no-such-container-engine\n", encoding="utf-8")
    result = _launch(tmp_path, box, "--mount", "no-separator")

    assert result.returncode == 2, result.stdout + result.stderr
    assert "--mount value must be '<host-path>:<container-path>': 'no-separator'" in result.stderr
    assert "docker_exe" not in result.stderr, "engine resolution ran before the --mount usage check"
    assert box.engine_calls() == []


def test_container_shell_missing_kanban_root_exits_one_without_calling_the_engine(tmp_path: pathlib.Path) -> None:
    box = _Sandbox(tmp_path)
    missing = tmp_path / "no-such-root"
    result = _launch(tmp_path, box, "--kanban-root", str(missing))

    assert result.returncode == 1, result.stdout + result.stderr
    assert f"PGAI_AGENT_KANBAN_ROOT_PATH is not set to an existing directory: '{missing}'" in result.stderr
    assert box.engine_calls() == []


def test_container_shell_under_podman_runs_with_the_user_mapping(tmp_path: pathlib.Path) -> None:
    box = _Sandbox(tmp_path)
    podman = box.bin_dir / "podman"
    podman.write_text(_FAKE_ENGINE, encoding="utf-8")
    podman.chmod(0o755)
    (box.root / "kanban.cfg").write_text("[docker]\ndocker_exe = podman\n", encoding="utf-8")
    result = _launch(tmp_path, box)

    assert result.returncode == 0, result.stderr
    assert box.engine_calls() == [
        _STATE_QUERY,
        _image_probe(_DEFAULT_IMAGE_TAG),
        ["run", "--rm", "-it", "--init", "--userns=keep-id", *box.standard_args(), _DEFAULT_IMAGE_TAG],
    ]


@_TEMP_ROOT_SOURCES
def test_container_shell_new_mounts_and_exports_the_resolved_temp_root(tmp_path: pathlib.Path, use_temp_root) -> None:
    box = _Sandbox(tmp_path)
    use_temp_root(box, tmp_path)
    result = _launch(tmp_path, box, "--new")

    assert result.returncode == 0, result.stderr
    temp = str(box.temp_root)
    assert box.engine_calls() == [
        _image_probe(_DEFAULT_IMAGE_TAG),
        ["run", "--rm", "-it", "--init", *box.standard_args(), _DEFAULT_IMAGE_TAG],
    ]
    run = box.engine_calls()[-1]
    assert run[run.index(f"{temp}:{temp}") - 1] == "-v", run
    assert run[run.index(f"PGAI_AGENT_KANBAN_TEMP_DIR={temp}") - 1] == "-e", run
    assert _mode(box.temp_root) == 0o700, oct(_mode(box.temp_root))
