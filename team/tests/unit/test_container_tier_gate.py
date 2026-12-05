"""
test_container_tier_gate.py
===========================
The container tier (image builds, base-image pulls, containers) is
operator-invoked only, and the operator picks the images. Each of the three
container-tier harnesses (team/scripts/lib/container_tier.sh):

  * without operator authorization (PGAI_CONTAINER_TIER=1 or
    --operator-approved), or from inside an agent wake, prints one SKIPPED
    line and exits 0 -- nothing built, no verdict, no ledger record;
  * with authorization, builds only the images selected with --image NAME /
    --image all (or kanban.cfg [release] container_images), lists the
    images and builds nothing when none is selected, accepts a flavor the
    manifest leaves out when it is named explicitly and has its own
    docker/<flavor>/Dockerfile (a fixture dev tree supplies one: every
    flavor the repository ships is declared), and refuses a name of
    neither kind, listing both;
  * records each run in logs/docker-use.log (START/FINISH for an operator
    run, SKIPPED for an unauthorized call), and keeps working when that log
    cannot be written -- its warning names a kanban root to export only when
    the library runs from an install, never a checkout's team/ folder.

run-cold-build-tests.sh and run-three-host-matrix.sh also answer --help/-h
with the configured dev tree missing, while every other invocation is still
refused with require_dev_tree's error before the gate.

Every harness here runs as a real subprocess in an environment built from
an explicit minimal set of names (tests.fixtures.scrubbed_subprocess_env),
the shape a wake-scrubbed environment has. `docker` and `podman` resolve to
stubs that append every invocation to a log file and exit 0, so "started no
container" is checked as "the engine log is empty": zero builds, pulls,
creates or runs of any kind.

The authorized cases never reach a real engine either:
run-cold-build-tests.sh hands its pytest launch to a python3 stand-in that
records the launch (and the image selection it was given) and exits 0, and
run-three-host-matrix.sh is pointed at an engine name that does not exist,
which it reports as not-attempted.

The shipped-image test module (tests/unit/test_entrypoint_shipped_image.py,
run by the operator through run-gated-tests.sh) honours the same rule
through tests.fixtures.binary_guard.require_container_tier: it is run here
as a nested pytest against the same recording engine stubs, never a real
engine. So do the team/tests/cold modules, through the
operator_container_tier fixture in tests/cold/conftest.py: unauthorized,
the whole directory is collected; authorized, each module whose image
fixture probes the daemon is run on its own.
"""

from __future__ import annotations

import pathlib
import re
import subprocess
import sys
import xml.etree.ElementTree as ET

import pytest

from tests.fixtures.binary_guard import container_tier_authorized
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env

_TEAM_DIR = pathlib.Path(__file__).resolve().parents[2]
_REPO_ROOT = _TEAM_DIR.parent
_SCRIPTS = _TEAM_DIR / "scripts"
_LIB = _SCRIPTS / "lib" / "container_tier.sh"
_STRANGERS = _SCRIPTS / "harness" / "strangers-path-check.sh"
_COLD_RUNNER = _SCRIPTS / "run-cold-build-tests.sh"
_MATRIX = _SCRIPTS / "run-three-host-matrix.sh"

_SKIP_KEY = "key=container_tier.operator_only"
_UNKNOWN_IMAGE_KEY = "error:   container_tier.unknown_image"
_REFUSAL_EXIT = 3
_PROJECT = "demo"

# The flavors team/config/container-images.txt declares, in manifest order.
_DECLARED_FLAVORS = ("debian", "rocky9", "claude-abliterated")

# A flavor a fixture dev tree carries under docker/ and the manifest leaves
# out: the repository itself ships none.
_UNDECLARED_FLAVOR = "experimental"

# (id, script path, argv after the script)
_HARNESSES = [
    ("run-cold-build-tests", _COLD_RUNNER, ["--image", "all"]),
    ("run-three-host-matrix", _MATRIX, ["--image", "all"]),
    ("strangers-path-check", _SCRIPTS / "harness" / "strangers-path-check.sh", ["--image", "all"]),
]
_HARNESS_IDS = [h[0] for h in _HARNESSES]

_ENGINE_STUB = """#!/usr/bin/env bash
printf '%s %s\\n' "$(basename "$0")" "$*" >> "{log}"
exit 0
"""

# Intercepts only the cold runner's own `python3 -m pytest <args>` launch,
# recording the image selection it was handed; every other python3 call
# (including the `-m pytest --version` probe) is delegated to the
# interpreter running this test, by its unresolved path so a virtualenv's
# site-packages (where pytest lives) stay on its sys.path.
_PYTHON3_STAND_IN = """#!/usr/bin/env bash
if [[ "${{1:-}}" == "-m" && "${{2:-}}" == "pytest" && "${{3:-}}" != "--version" ]]; then
  printf 'pytest-launched %s images=%s\\n' "${{*:3}}" "${{PGAI_CONTAINER_IMAGES:-}}" >> "{record}"
  exit "${{STAND_IN_PYTEST_EXIT:-0}}"
fi
exec "{real}" "$@"
"""


class _Sandbox:
    """A throwaway kanban root, temp root, HOME, and stub bin directory."""

    def __init__(self, tmp_path: pathlib.Path) -> None:
        self.root = tmp_path / "kanban_root"
        (self.root / "projects" / _PROJECT).mkdir(parents=True)
        (self.root / "projects.cfg").write_text(f"[project:{_PROJECT}]\npriority = 1\n", encoding="utf-8")
        self.temp = tmp_path / "pgai_tmp"
        self.temp.mkdir()
        self.home = tmp_path / "home"
        self.home.mkdir()
        self.bin = tmp_path / "bin"
        self.bin.mkdir()
        self.engine_log = tmp_path / "engine.log"
        self.record = tmp_path / "record.log"
        for engine in ("docker", "podman"):
            self._write_exec(self.bin / engine, _ENGINE_STUB.format(log=self.engine_log))
        (self.bin / "python3").symlink_to(pathlib.Path(sys.executable).resolve())
        self.dev_tree: str | None = str(_REPO_ROOT)

    @staticmethod
    def _write_exec(path: pathlib.Path, text: str) -> None:
        path.write_text(text, encoding="utf-8")
        path.chmod(0o755)

    @property
    def docker_use_log(self) -> pathlib.Path:
        return self.root / "logs" / "docker-use.log"

    def use_python3_stand_in(self) -> None:
        link = self.bin / "python3"
        link.unlink()
        self._write_exec(
            link,
            _PYTHON3_STAND_IN.format(record=self.record, real=sys.executable),
        )

    def set_cfg_images(self, value: str) -> None:
        (self.root / "kanban.cfg").write_text(f"[release]\ncontainer_images = {value}\n", encoding="utf-8")

    def use_dev_tree_with_undeclared_flavor(self) -> pathlib.Path:
        """Point the dev tree at a fixture tree whose docker/ holds a
        Dockerfile for every declared flavor and for _UNDECLARED_FLAVOR,
        which the manifest leaves out. Returns the tree."""
        tree = self.root.parent / "dev-tree"
        for flavor in (*_DECLARED_FLAVORS, _UNDECLARED_FLAVOR):
            (tree / "docker" / flavor).mkdir(parents=True)
            (tree / "docker" / flavor / "Dockerfile").write_text("FROM scratch\n", encoding="utf-8")
        self.dev_tree = str(tree)
        return tree

    def missing_dev_tree(self) -> tuple[pathlib.Path, pathlib.Path]:
        """Point kanban.cfg [paths] dev_tree_path at a directory that does
        not exist and leave PGAI_DEV_TREE_PATH out of the environment.
        Returns (missing dev-tree path, kanban.cfg path)."""
        missing = self.root.parent / "nonexistent" / "checkout"
        cfg = self.root / "kanban.cfg"
        cfg.write_text(f"[paths]\ndev_tree_path = {missing}\n", encoding="utf-8")
        self.dev_tree = None
        return missing, cfg

    def env(self, **extra: str) -> dict:
        dev_tree = {"PGAI_DEV_TREE_PATH": self.dev_tree} if self.dev_tree is not None else {}
        return build_scrubbed_env(
            home_dir=self.home,
            extra_path_dirs=(self.bin,),
            extra_env={
                "PGAI_AGENT_KANBAN_ROOT_PATH": str(self.root),
                "PGAI_AGENT_KANBAN_TEMP_DIR": str(self.temp),
                **dev_tree,
                **extra,
            },
        )

    def run(self, script: pathlib.Path, args: list[str], **extra: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["bash", str(script), *args],
            capture_output=True,
            text=True,
            env=self.env(**extra),
            cwd=str(self.home),
            timeout=120,
        )

    def engine_calls(self) -> str:
        return self.engine_log.read_text(encoding="utf-8") if self.engine_log.exists() else ""

    def recorded(self) -> str:
        return self.record.read_text(encoding="utf-8") if self.record.exists() else ""

    def docker_use_lines(self) -> list[str]:
        if not self.docker_use_log.exists():
            return []
        return self.docker_use_log.read_text(encoding="utf-8").splitlines()


def _detail(result: subprocess.CompletedProcess) -> str:
    return f"rc={result.returncode}\nstdout:\n{result.stdout}\nstderr:\n{result.stderr}"


def _assert_skipped(result: subprocess.CompletedProcess, sandbox: _Sandbox, script: pathlib.Path) -> None:
    detail = _detail(result)
    assert result.returncode == 0, detail
    skipped = [line for line in result.stdout.splitlines() if "SKIPPED" in line]
    assert len(skipped) == 1, detail
    line = skipped[0]
    assert line.startswith(f"{script.name}: SKIPPED "), detail
    assert _SKIP_KEY in line, detail
    assert "container tier is operator-only" in line, detail
    assert f'operator_command="PGAI_CONTAINER_TIER=1 bash {script}' in line, detail
    assert (
        sandbox.engine_calls() == ""
    ), f"a skipped harness must start no container; engine stub saw:\n{sandbox.engine_calls()}"
    assert "container_tier.operator_only" not in result.stderr, detail


# ---------------------------------------------------------------------------
# Unauthorized: SKIPPED, exit 0, nothing built
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("name,script,args", _HARNESSES, ids=_HARNESS_IDS)
def test_harness_without_authorization_prints_one_skipped_line_and_exits_zero(
    tmp_path: pathlib.Path, name: str, script: pathlib.Path, args: list[str]
) -> None:
    sandbox = _Sandbox(tmp_path)
    result = sandbox.run(script, args)
    _assert_skipped(result, sandbox, script)
    assert "PGAI_CONTAINER_TIER=1 is not set" in result.stdout


@pytest.mark.parametrize("name,script,args", _HARNESSES, ids=_HARNESS_IDS)
def test_harness_inside_an_agent_wake_skips_even_with_authorization_set(
    tmp_path: pathlib.Path, name: str, script: pathlib.Path, args: list[str]
) -> None:
    sandbox = _Sandbox(tmp_path)
    result = sandbox.run(
        script,
        [*args, "--operator-approved"],
        PGAI_CONTAINER_TIER="1",
        PGAI_AGENT_WAKE_ACTIVE="1",
        PGAI_AGENT_ROLE="tester",
        PGAI_TASK_ID="TESTER-20990101-001-fixture",
    )
    _assert_skipped(result, sandbox, script)
    assert "inside an agent wake" in result.stdout
    lines = sandbox.docker_use_lines()
    assert len(lines) == 1, lines
    assert re.match(
        rf"^\d{{4}}-\d\d-\d\dT\d\d:\d\d:\d\dZ SKIPPED actor=tester "
        rf"task=TESTER-20990101-001-fixture script={re.escape(script.name)} images=-$",
        lines[0],
    ), lines


# ---------------------------------------------------------------------------
# Authorized: environment variable or --operator-approved
# ---------------------------------------------------------------------------


def test_operator_approved_flag_authorizes_like_the_environment_variable(tmp_path: pathlib.Path) -> None:
    sandbox = _Sandbox(tmp_path)
    sandbox.use_python3_stand_in()
    result = sandbox.run(_COLD_RUNNER, ["--operator-approved", "--image", "all"])
    assert result.returncode == 0, _detail(result)
    assert (
        sandbox.recorded().strip() == "pytest-launched tests/cold/ --capture=no images=debian rocky9 claude-abliterated"
    )
    assert "SKIPPED" not in result.stdout


# ---------------------------------------------------------------------------
# Image selection (run-cold-build-tests.sh reaching a stubbed pytest launch)
# ---------------------------------------------------------------------------


def test_image_debian_selects_only_debian(tmp_path: pathlib.Path) -> None:
    sandbox = _Sandbox(tmp_path)
    sandbox.use_python3_stand_in()
    result = sandbox.run(_COLD_RUNNER, ["--image", "debian"], PGAI_CONTAINER_TIER="1")
    assert result.returncode == 0, _detail(result)
    assert sandbox.recorded().strip() == "pytest-launched tests/cold/ --capture=no images=debian"
    assert sandbox.engine_calls() == ""


def test_image_all_selects_every_manifest_image(tmp_path: pathlib.Path) -> None:
    sandbox = _Sandbox(tmp_path)
    sandbox.use_python3_stand_in()
    result = sandbox.run(_COLD_RUNNER, ["--image", "all"], PGAI_CONTAINER_TIER="1")
    assert result.returncode == 0, _detail(result)
    recorded = sandbox.recorded().strip()
    assert recorded == "pytest-launched tests/cold/ --capture=no images=debian rocky9 claude-abliterated"


def test_repeated_image_flags_select_each_named_image_in_manifest_order(tmp_path: pathlib.Path) -> None:
    sandbox = _Sandbox(tmp_path)
    sandbox.use_python3_stand_in()
    result = sandbox.run(_COLD_RUNNER, ["--image", "rocky9", "--image=debian"], PGAI_CONTAINER_TIER="1")
    assert result.returncode == 0, _detail(result)
    assert sandbox.recorded().strip() == "pytest-launched tests/cold/ --capture=no images=debian rocky9"


def test_no_image_flag_and_no_cfg_default_lists_the_images_and_builds_nothing(tmp_path: pathlib.Path) -> None:
    sandbox = _Sandbox(tmp_path)
    sandbox.use_python3_stand_in()
    result = sandbox.run(_COLD_RUNNER, [], PGAI_CONTAINER_TIER="1")
    assert result.returncode == 0, _detail(result)
    assert "no container image selected -- nothing was built" in result.stdout
    assert "debian rocky9 claude-abliterated" in result.stdout
    assert "--image all" in result.stdout
    assert sandbox.recorded() == "", "nothing may be launched without an image selection"
    assert sandbox.engine_calls() == ""
    assert sandbox.docker_use_lines() == []


def test_cfg_default_selects_images_when_no_flag_is_given(tmp_path: pathlib.Path) -> None:
    sandbox = _Sandbox(tmp_path)
    sandbox.use_python3_stand_in()
    sandbox.set_cfg_images("rocky9")
    result = sandbox.run(_COLD_RUNNER, [], PGAI_CONTAINER_TIER="1")
    assert result.returncode == 0, _detail(result)
    assert sandbox.recorded().strip() == "pytest-launched tests/cold/ --capture=no images=rocky9"


def test_image_flag_overrides_the_cfg_default(tmp_path: pathlib.Path) -> None:
    sandbox = _Sandbox(tmp_path)
    sandbox.use_python3_stand_in()
    sandbox.set_cfg_images("rocky9")
    result = sandbox.run(_COLD_RUNNER, ["--image", "debian"], PGAI_CONTAINER_TIER="1")
    assert result.returncode == 0, _detail(result)
    assert sandbox.recorded().strip() == "pytest-launched tests/cold/ --capture=no images=debian"


def test_selection_inherited_from_a_parent_harness_applies_without_a_flag(tmp_path: pathlib.Path) -> None:
    """A harness run by another harness (e.g. under the cold lane) builds
    the images the outer run selected, carried in PGAI_CONTAINER_IMAGES,
    ahead of the kanban.cfg default."""
    sandbox = _Sandbox(tmp_path)
    sandbox.use_python3_stand_in()
    sandbox.set_cfg_images("debian")
    result = sandbox.run(_COLD_RUNNER, [], PGAI_CONTAINER_TIER="1", PGAI_CONTAINER_IMAGES="rocky9")
    assert result.returncode == 0, _detail(result)
    assert sandbox.recorded().strip() == "pytest-launched tests/cold/ --capture=no images=rocky9"


@pytest.mark.parametrize("name,script,args", _HARNESSES, ids=_HARNESS_IDS)
def test_unknown_image_name_refuses_naming_the_manifest_list(
    tmp_path: pathlib.Path, name: str, script: pathlib.Path, args: list[str]
) -> None:
    sandbox = _Sandbox(tmp_path)
    sandbox.use_python3_stand_in()
    bad_args = [a if a != "all" else "nope" for a in args]
    result = sandbox.run(script, bad_args, PGAI_CONTAINER_TIER="1")
    detail = _detail(result)
    assert result.returncode == _REFUSAL_EXIT, detail
    assert _UNKNOWN_IMAGE_KEY in result.stderr, detail
    assert "'nope'" in result.stderr and "Declared images: debian rocky9 claude-abliterated." in result.stderr, detail
    assert "Other buildable flavors (named explicitly only): (none)." in result.stderr, detail
    assert f"remedy:  PGAI_CONTAINER_TIER=1 bash {script}" in result.stderr, detail
    assert "--image all" in result.stderr.split("remedy:", 1)[1], detail
    assert sandbox.recorded() == "" and sandbox.engine_calls() == "", detail
    lines = sandbox.docker_use_lines()
    assert len(lines) == 1 and " REFUSED actor=operator " in lines[0], lines
    assert "images=nope" in lines[0] and "reason=unknown-image" in lines[0], lines


def test_unknown_image_in_cfg_default_is_refused_too(tmp_path: pathlib.Path) -> None:
    sandbox = _Sandbox(tmp_path)
    sandbox.use_python3_stand_in()
    sandbox.set_cfg_images("debian, ubuntu")
    result = sandbox.run(_COLD_RUNNER, [], PGAI_CONTAINER_TIER="1")
    assert result.returncode == _REFUSAL_EXIT, _detail(result)
    assert "kanban.cfg [release] container_images names 'ubuntu'" in result.stderr
    assert sandbox.recorded() == ""


# ---------------------------------------------------------------------------
# A buildable flavor the manifest does not declare, named explicitly
# ---------------------------------------------------------------------------


def test_manifest_declares_every_flavor_the_repository_ships() -> None:
    """Every docker/<flavor>/Dockerfile in the repository is declared, in
    the manifest's order, so --image all checks every shipped image."""
    manifest = (_TEAM_DIR / "config" / "container-images.txt").read_text(encoding="utf-8")
    names = [line.strip() for line in manifest.splitlines() if line.strip() and not line.startswith("#")]
    assert names == list(_DECLARED_FLAVORS)
    shipped = sorted(path.parent.name for path in (_REPO_ROOT / "docker").glob("*/Dockerfile"))
    assert shipped == sorted(_DECLARED_FLAVORS)


def test_three_host_matrix_accepts_an_undeclared_flavor_named_explicitly(tmp_path: pathlib.Path) -> None:
    sandbox = _Sandbox(tmp_path)
    sandbox.use_dev_tree_with_undeclared_flavor()
    result = sandbox.run(
        _MATRIX,
        ["--host", "gitless", "--image", _UNDECLARED_FLAVOR, "--engine", "pgai-no-such-engine"],
        PGAI_CONTAINER_TIER="1",
    )
    # Past the selection, a missing engine is the harness's own not-attempted verdict.
    assert result.returncode == 1, _detail(result)
    assert f"--- host: gitless@{_UNDECLARED_FLAVOR} ---" in result.stdout
    assert "gitless@debian" not in result.stdout
    assert sandbox.engine_calls() == ""


def test_strangers_path_check_runs_only_the_flavor_it_is_named(tmp_path: pathlib.Path) -> None:
    """An empty --doc-root makes every stage fail at its first documented
    step, so the run stops before any build, install or session -- what it
    shows is that the selection let the named flavor, and only it, through."""
    sandbox = _Sandbox(tmp_path)
    doc_root = tmp_path / "empty-doc-root"
    doc_root.mkdir()
    flavor = _DECLARED_FLAVORS[-1]
    result = sandbox.run(_STRANGERS, ["--image", flavor, "--doc-root", str(doc_root)], PGAI_CONTAINER_TIER="1")
    detail = _detail(result)
    assert _UNKNOWN_IMAGE_KEY not in result.stderr, detail
    assert f"[{flavor}]" in result.stdout and "[debian]" not in result.stdout, detail
    lines = sandbox.docker_use_lines()
    assert lines and f" START actor=operator task=- script=strangers-path-check.sh images={flavor}" in (lines[0]), lines
    calls = sandbox.engine_calls().splitlines()
    assert all(call.split()[1] == "version" for call in calls), calls


def test_listing_from_the_repository_names_no_other_buildable_flavor(tmp_path: pathlib.Path) -> None:
    sandbox = _Sandbox(tmp_path)
    sandbox.use_python3_stand_in()
    result = sandbox.run(_COLD_RUNNER, [], PGAI_CONTAINER_TIER="1")
    assert result.returncode == 0, _detail(result)
    assert "available images (team/config/container-images.txt): debian rocky9 claude-abliterated" in result.stdout
    assert "other buildable flavors (docker/<flavor>/Dockerfile, built only when named): (none)" in result.stdout
    assert sandbox.recorded() == ""


def test_three_host_matrix_builds_each_container_host_once_per_selected_image(tmp_path: pathlib.Path) -> None:
    sandbox = _Sandbox(tmp_path)
    result = sandbox.run(
        _MATRIX,
        ["--host", "gitless", "--image", "debian", "--engine", "pgai-no-such-engine"],
        PGAI_CONTAINER_TIER="1",
    )
    # Past the gate, a missing engine is the harness's own not-attempted verdict.
    assert result.returncode == 1, _detail(result)
    assert "--- host: gitless@debian ---" in result.stdout
    assert "gitless@rocky9" not in result.stdout
    assert "not-attempted" in result.stdout
    assert sandbox.engine_calls() == ""


# ---------------------------------------------------------------------------
# docker-use log
# ---------------------------------------------------------------------------


def test_operator_run_writes_start_then_finish_with_images_duration_and_exit(tmp_path: pathlib.Path) -> None:
    sandbox = _Sandbox(tmp_path)
    sandbox.use_python3_stand_in()
    result = sandbox.run(_COLD_RUNNER, ["--image", "all"], PGAI_CONTAINER_TIER="1")
    assert result.returncode == 0, _detail(result)
    lines = sandbox.docker_use_lines()
    assert len(lines) == 2, lines
    images = "debian,rocky9,claude-abliterated"
    script = r"run-cold-build-tests\.sh"
    assert re.match(rf"^\S+Z START actor=operator task=- script={script} images={images}$", lines[0]), lines
    assert re.match(
        rf"^\S+Z FINISH actor=operator task=- script={script} images={images} duration=\d+s exit=0$",
        lines[1],
    ), lines


def test_failing_run_records_its_exit_code_on_finish(tmp_path: pathlib.Path) -> None:
    sandbox = _Sandbox(tmp_path)
    sandbox.use_python3_stand_in()
    result = sandbox.run(_COLD_RUNNER, ["--image", "rocky9"], PGAI_CONTAINER_TIER="1", STAND_IN_PYTEST_EXIT="1")
    assert result.returncode == 1, _detail(result)
    lines = sandbox.docker_use_lines()
    assert [line.split()[1] for line in lines] == ["START", "FINISH"], lines
    assert "script=run-cold-build-tests.sh images=rocky9" in lines[1], lines
    assert lines[1].endswith(" exit=1"), lines


def test_argument_error_ends_the_run_before_any_docker_use_record(tmp_path: pathlib.Path) -> None:
    sandbox = _Sandbox(tmp_path)
    sandbox.use_python3_stand_in()
    result = sandbox.run(_COLD_RUNNER, ["--image", "debian", "--no-such-flag"], PGAI_CONTAINER_TIER="1")
    assert result.returncode == 1, _detail(result)
    assert sandbox.docker_use_lines() == []
    assert sandbox.recorded() == ""


@pytest.mark.parametrize("authorized", [False, True], ids=["skips", "runs"])
def test_unwritable_docker_use_log_never_changes_the_harness_outcome(tmp_path: pathlib.Path, authorized: bool) -> None:
    sandbox = _Sandbox(tmp_path)
    # A plain file where the logs/ directory should be: nothing can be
    # created or appended beneath it.
    (sandbox.root / "logs").write_text("not a directory\n", encoding="utf-8")
    sandbox.use_python3_stand_in()
    extra = {"PGAI_CONTAINER_TIER": "1"} if authorized else {}
    result = sandbox.run(_COLD_RUNNER, ["--image", "all"], **extra)
    assert result.returncode == 0, _detail(result)
    assert "docker-use log: WARNING: cannot append to" in result.stderr
    if authorized:
        assert sandbox.recorded().startswith("pytest-launched")
    else:
        _assert_skipped(result, sandbox, _COLD_RUNNER)
        assert sandbox.recorded() == ""


# ---------------------------------------------------------------------------
# Library functions
# ---------------------------------------------------------------------------


def test_harness_help_needs_no_authorization(tmp_path: pathlib.Path) -> None:
    sandbox = _Sandbox(tmp_path)
    result = sandbox.run(_COLD_RUNNER, ["--help"])
    assert result.returncode == 0, result.stderr
    assert "PGAI_CONTAINER_TIER=1" in result.stdout
    assert "--operator-approved" in result.stdout
    assert "--image NAME" in result.stdout
    assert sandbox.engine_calls() == ""


# ---------------------------------------------------------------------------
# Missing dev tree: --help/-h answers ahead of require_dev_tree; every other
# invocation is still refused before the gate
# ---------------------------------------------------------------------------

_DEV_TREE_HARNESSES = [h for h in _HARNESSES if h[1] in (_COLD_RUNNER, _MATRIX)]
_DEV_TREE_HARNESS_IDS = [h[0] for h in _DEV_TREE_HARNESSES]

# (id, script path, a non-help argv). The help-shaped values are consumed
# by a value-taking flag rather than answered, so they are not help either.
_NON_HELP_INVOCATIONS = [
    *_DEV_TREE_HARNESSES,
    ("run-cold-build-tests-image-value-h", _COLD_RUNNER, ["--image", "-h"]),
    ("run-three-host-matrix-image-value-help", _MATRIX, ["--image", "--help"]),
    ("run-three-host-matrix-engine-value-h", _MATRIX, ["--engine", "-h", "--image", "all"]),
]


@pytest.mark.parametrize("flag", ["--help", "-h"])
@pytest.mark.parametrize("name,script,args", _DEV_TREE_HARNESSES, ids=_DEV_TREE_HARNESS_IDS)
def test_harness_help_answers_when_the_dev_tree_is_missing(
    tmp_path: pathlib.Path, name: str, script: pathlib.Path, args: list[str], flag: str
) -> None:
    """With kanban.cfg naming a dev tree that does not exist and
    PGAI_DEV_TREE_PATH unset, --help/-h prints the usage and exits 0, with
    no authorization, no engine call and no docker-use record."""
    sandbox = _Sandbox(tmp_path)
    sandbox.missing_dev_tree()
    result = sandbox.run(script, [flag])
    detail = _detail(result)
    assert result.returncode == 0, detail
    assert "Usage:" in result.stdout, detail
    assert "PGAI_CONTAINER_TIER=1" in result.stdout, detail
    assert "--image NAME" in result.stdout, detail
    assert "does not exist (resolved from" not in result.stderr, detail
    assert _SKIP_KEY not in result.stdout, detail
    assert sandbox.engine_calls() == "", detail
    assert sandbox.docker_use_lines() == [], detail


@pytest.mark.parametrize("name,script,args", _NON_HELP_INVOCATIONS, ids=[h[0] for h in _NON_HELP_INVOCATIONS])
def test_harness_non_help_invocation_is_refused_when_the_dev_tree_is_missing(
    tmp_path: pathlib.Path, name: str, script: pathlib.Path, args: list[str]
) -> None:
    """Authorized, a non-help invocation still stops at require_dev_tree,
    naming the missing path and the kanban.cfg it was resolved from, before
    the gate: nothing launched, no engine call, no docker-use record. The
    python3 stand-in records a cold-lane pytest launch, so a harness that
    skipped the dev-tree check would show one here."""
    sandbox = _Sandbox(tmp_path)
    sandbox.use_python3_stand_in()
    missing, cfg = sandbox.missing_dev_tree()
    result = sandbox.run(script, args, PGAI_CONTAINER_TIER="1")
    detail = _detail(result)
    assert result.returncode == 1, detail
    assert f"ERROR: dev_tree_path '{missing}' does not exist (resolved from {cfg})." in result.stderr, detail
    assert "Usage:" not in result.stdout, detail
    assert sandbox.recorded() == "", detail
    assert sandbox.engine_calls() == "", detail
    assert sandbox.docker_use_lines() == [], detail


# (PGAI_CONTAINER_TIER, PGAI_AGENT_WAKE_ACTIVE, --operator-approved, exit status)
_AUTHORIZATION_CASES = [
    ("1", "", False, 0),
    ("1", "0", False, 0),
    ("", "", True, 0),
    ("", "", False, 1),
    ("yes", "", False, 1),
    ("true", "", False, 1),
    ("1", "1", False, 1),
    ("", "1", True, 1),
]


@pytest.mark.parametrize("value,wake,approved,expected", _AUTHORIZATION_CASES)
def test_authorized_requires_operator_approval_and_no_agent_wake(
    tmp_path: pathlib.Path, value: str, wake: str, approved: bool, expected: int
) -> None:
    extra = {"PGAI_CONTAINER_TIER": value}
    if wake:
        extra["PGAI_AGENT_WAKE_ACTIVE"] = wake
    take = "container_tier_take_args --operator-approved; " if approved else ""
    result = subprocess.run(
        ["bash", "-c", f'source "{_LIB}"; {take}container_tier_authorized'],
        capture_output=True,
        text=True,
        env=build_scrubbed_env(home_dir=tmp_path, extra_env=extra),
        timeout=30,
    )
    assert result.returncode == expected, result.stderr
    assert result.stdout == ""


def test_take_args_separates_container_tier_flags_from_harness_flags(tmp_path: pathlib.Path) -> None:
    script = (
        f'source "{_LIB}"; '
        "container_tier_take_args --project p --image debian --operator-approved --image=rocky9 -v; "
        'printf "rest=%s\\n" "${CONTAINER_TIER_REST_ARGS[*]}"; '
        'printf "images=%s\\n" "${CONTAINER_TIER_IMAGE_REQUEST[*]}"; '
        'printf "approved=%s\\n" "$CONTAINER_TIER_OPERATOR_APPROVED"; '
        'printf "pass=%s\\n" "${CONTAINER_TIER_PASSTHROUGH_ARGS[*]}"'
    )
    result = subprocess.run(
        ["bash", "-c", script],
        capture_output=True,
        text=True,
        env=build_scrubbed_env(home_dir=tmp_path),
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == [
        "rest=--project p -v",
        "images=debian rocky9",
        "approved=1",
        "pass=--operator-approved --image debian --image rocky9",
    ]


def test_scrub_removes_the_authorization_from_the_shell_and_its_children(
    tmp_path: pathlib.Path,
) -> None:
    result = subprocess.run(
        [
            "bash",
            "-c",
            f'source "{_LIB}"; container_tier_scrub_env; ' 'bash -c \'printf "%s" "${PGAI_CONTAINER_TIER-unset}"\'',
        ],
        capture_output=True,
        text=True,
        env=build_scrubbed_env(home_dir=tmp_path, extra_env={"PGAI_CONTAINER_TIER": "1"}),
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == "unset"


@pytest.mark.parametrize(
    "value,wake,expected",
    [(value, wake, expected) for value, wake, approved, expected in _AUTHORIZATION_CASES if not approved],
)
def test_python_twin_of_authorized_agrees_with_the_library(value: str, wake: str, expected: int) -> None:
    """tests.fixtures.binary_guard.container_tier_authorized applies the
    library's rule to an environment (pytest has no --operator-approved)."""
    env = {"PGAI_CONTAINER_TIER": value}
    if wake:
        env["PGAI_AGENT_WAKE_ACTIVE"] = wake
    assert container_tier_authorized(env) is (expected == 0)


def _decoy_home(tmp_path: pathlib.Path) -> tuple[pathlib.Path, pathlib.Path]:
    """A scratch HOME holding a decoy kanban at HOME/pgai_agent_kanban whose
    kanban.cfg selects an image and whose logs/ folder is empty: anything
    that falls back to the home path reads or writes there."""
    home = tmp_path / "home"
    decoy = home / "pgai_agent_kanban"
    (decoy / "logs").mkdir(parents=True)
    (decoy / "kanban.cfg").write_text("[release]\ncontainer_images = debian\n", encoding="utf-8")
    return home, decoy


def _run_unrooted(home: pathlib.Path, script: str) -> subprocess.CompletedProcess:
    """Run *script* with neither KANBAN_ROOT nor PGAI_AGENT_KANBAN_ROOT_PATH set."""
    return subprocess.run(
        ["bash", "-c", script],
        capture_output=True,
        text=True,
        env=build_scrubbed_env(home_dir=home),
        cwd=str(home),
        timeout=30,
    )


def test_cfg_default_with_no_kanban_root_names_the_variable_and_reads_no_home_kanban(
    tmp_path: pathlib.Path,
) -> None:
    home, _ = _decoy_home(tmp_path)
    result = _run_unrooted(home, f'source "{_LIB}"; printf "value=[%s]\\n" "$(_container_tier_cfg_default)"')
    assert result.returncode == 0, _detail(result)
    assert result.stdout == "value=[]\n", _detail(result)
    assert "PGAI_AGENT_KANBAN_ROOT_PATH is unset" in result.stderr, _detail(result)
    assert str(home) not in result.stderr, _detail(result)


def test_docker_use_log_with_no_kanban_root_warns_once_and_writes_nothing(tmp_path: pathlib.Path) -> None:
    home, decoy = _decoy_home(tmp_path)
    script = (
        f'source "{_SCRIPTS / "lib" / "docker_use.sh"}"; '
        'docker_use_log_path && echo "path-rc=0" || echo "path-rc=$?"; '
        "docker_use_record SKIPPED harness.sh - && echo record-rc=0; "
        "docker_use_record SKIPPED harness.sh - && echo record-rc=0; "
        'printf "last=[%s]\\n" "$(docker_use_last_line)"'
    )
    result = _run_unrooted(home, script)
    assert result.returncode == 0, _detail(result)
    assert result.stdout.splitlines() == ["path-rc=1", "record-rc=0", "record-rc=0", "last=[]"], _detail(result)
    assert result.stderr.count("PGAI_AGENT_KANBAN_ROOT_PATH is unset") == 2, _detail(result)
    assert result.stderr.count("docker-use log: WARNING:") == 1, _detail(result)
    assert list((decoy / "logs").iterdir()) == [], _detail(result)


def test_docker_use_warning_from_a_checkout_names_no_checkout_folder(tmp_path: pathlib.Path) -> None:
    home, _ = _decoy_home(tmp_path)
    result = _run_unrooted(home, f'source "{_SCRIPTS / "lib" / "docker_use.sh"}"; docker_use_record SKIPPED h.sh -')
    warning = [line for line in result.stderr.splitlines() if "docker-use log: WARNING:" in line]
    assert len(warning) == 1, _detail(result)
    assert str(_TEAM_DIR) not in warning[0], warning[0]
    assert "no kanban root is set" in warning[0], warning[0]
    assert "export PGAI_AGENT_KANBAN_ROOT_PATH=/path/to/kanban-root" in warning[0], warning[0]
    assert "--kanban-root /path/to/kanban-root" in warning[0], warning[0]


def test_docker_use_warning_from_an_install_names_that_install_root(tmp_path: pathlib.Path) -> None:
    import shutil

    home, _ = _decoy_home(tmp_path)
    install_root = tmp_path / "installed-kanban"
    shutil.copytree(_SCRIPTS / "lib", install_root / "scripts" / "lib")
    result = _run_unrooted(
        home, f'source "{install_root / "scripts" / "lib" / "docker_use.sh"}"; docker_use_record SKIPPED h.sh -'
    )
    warning = [line for line in result.stderr.splitlines() if "docker-use log: WARNING:" in line]
    assert len(warning) == 1, _detail(result)
    assert warning[0].endswith(f"Fix: export PGAI_AGENT_KANBAN_ROOT_PATH={install_root}"), warning[0]


def test_cfg_default_hint_from_a_checkout_names_no_checkout_folder(tmp_path: pathlib.Path) -> None:
    home, _ = _decoy_home(tmp_path)
    result = _run_unrooted(home, f'source "{_LIB}"; _container_tier_cfg_default')
    assert "--kanban-root /path/to/kanban-root" in result.stderr, _detail(result)
    assert str(_TEAM_DIR) not in result.stderr, _detail(result)


# ---------------------------------------------------------------------------
# The shipped-image test module honours the gate
# ---------------------------------------------------------------------------

_SHIPPED_IMAGE_MODULE = "tests/unit/test_entrypoint_shipped_image.py"
_SHIPPED_IMAGE_TESTS = (
    "test_missing_root_env_var_exits_one_naming_it",
    "test_unmounted_root_path_exits_one_naming_the_path",
    "test_mounted_root_lands_shell_in_that_directory",
)
_DOCKERFILE_TESTS = (
    "test_dockerfile_has_baked_entrypoint_declaration",
    "test_dockerfile_copies_entrypoint_with_exec_permission",
)
_SHIPPED_IMAGE_FLAVORS = ("debian", "rocky9")


def _run_test_modules(
    sandbox: _Sandbox, targets: tuple[str, ...], **extra: str
) -> tuple[subprocess.CompletedProcess, dict[str, tuple[str, str]]]:
    """Run *targets* (test files, as --files names them) as a nested pytest
    with the sandbox's recording docker/podman stubs first on PATH.

    Returns the completed process and, per test id (`<module>::name[param]`,
    module without its package path or .py), its outcome from the junit
    report: ("passed", ""), ("skipped", message) or ("failed", message).
    """
    junit = sandbox.bin.parent / "nested-junit.xml"
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            *targets,
            "-p",
            "no:randomly",
            "-p",
            "no:cacheprovider",
            f"--basetemp={sandbox.bin.parent / 'nested-basetemp'}",
            f"--junitxml={junit}",
            "-q",
            "-rs",
        ],
        capture_output=True,
        text=True,
        env=sandbox.env(PYTHONDONTWRITEBYTECODE="1", **extra),
        cwd=str(_TEAM_DIR),
        timeout=300,
    )
    outcomes: dict[str, tuple[str, str]] = {}
    if junit.exists():
        for case in ET.parse(junit).getroot().iter("testcase"):
            test_id = f"{case.get('classname', '').rsplit('.', 1)[-1]}::{case.get('name', '')}"
            skipped = case.find("skipped")
            failed = case.find("failure") if case.find("failure") is not None else case.find("error")
            if skipped is not None:
                outcomes[test_id] = ("skipped", skipped.get("message", ""))
            elif failed is not None:
                outcomes[test_id] = ("failed", failed.get("message", ""))
            else:
                outcomes[test_id] = ("passed", "")
    return result, outcomes


def _ids(names: tuple[str, ...]) -> list[str]:
    module = pathlib.Path(_SHIPPED_IMAGE_MODULE).stem
    return [f"{module}::{name}[{flavor}]" for name in names for flavor in _SHIPPED_IMAGE_FLAVORS]


@pytest.mark.parametrize(
    "extra,why",
    [
        ({}, "PGAI_CONTAINER_TIER=1 is not set"),
        ({"PGAI_CONTAINER_TIER": "yes"}, "PGAI_CONTAINER_TIER=1 is not set"),
        (
            {"PGAI_CONTAINER_TIER": "1", "PGAI_AGENT_WAKE_ACTIVE": "1"},
            "inside an agent wake, and agents never run the container tier",
        ),
    ],
    ids=["unset", "not-exactly-1", "inside-agent-wake"],
)
def test_shipped_image_module_without_authorization_builds_and_runs_nothing(
    tmp_path: pathlib.Path, extra: dict[str, str], why: str
) -> None:
    """Named explicitly (as --files names it, which bypasses the unit
    runner's --ignore), the module calls no engine command at all and every
    image test skips naming the operator-only gate; the Dockerfile
    structural tests still run and pass."""
    sandbox = _Sandbox(tmp_path)
    result, outcomes = _run_test_modules(sandbox, (_SHIPPED_IMAGE_MODULE,), **extra)
    detail = f"{_detail(result)}\noutcomes: {outcomes}"
    assert result.returncode == 0, detail
    assert (
        sandbox.engine_calls() == ""
    ), f"an unauthorized run must call no engine command; engine stub saw:\n{sandbox.engine_calls()}"
    for test_id in _ids(_SHIPPED_IMAGE_TESTS):
        status, message = outcomes.get(test_id, ("absent", ""))
        assert status == "skipped", f"{test_id}: {status}\n{detail}"
        assert "container tier is operator-only" in message, f"{test_id}: {message}"
        assert _SKIP_KEY in message, f"{test_id}: {message}"
        assert why in message, f"{test_id}: {message}"
        assert 'operator_command="PGAI_CONTAINER_TIER=1 bash ' in message, f"{test_id}: {message}"
        assert "run-gated-tests.sh" in message, f"{test_id}: {message}"
    for test_id in _ids(_DOCKERFILE_TESTS):
        assert outcomes.get(test_id) == ("passed", ""), f"{test_id}\n{detail}"
    summary = [line for line in result.stdout.splitlines() if line.startswith("SKIPPED ")]
    assert summary and all(f"container tier is operator-only ({_SKIP_KEY})" in line for line in summary), detail


def test_shipped_image_module_with_authorization_reaches_its_daemon_check_and_build(
    tmp_path: pathlib.Path,
) -> None:
    """With the operator's authorization the fixture proceeds exactly as
    before: the daemon probe, then one build per flavor, then the image
    tests' runs and the teardown's removal -- all answered by the recording
    stub, so the image tests' verdicts against it are not under test."""
    sandbox = _Sandbox(tmp_path)
    result, outcomes = _run_test_modules(sandbox, (_SHIPPED_IMAGE_MODULE,), PGAI_CONTAINER_TIER="1")
    detail = f"{_detail(result)}\noutcomes: {outcomes}\nengine:\n{sandbox.engine_calls()}"
    calls = sandbox.engine_calls().splitlines()
    assert calls and calls[0] == "docker info", detail
    for flavor in _SHIPPED_IMAGE_FLAVORS:
        tag = f"pgai-kanban-entrypoint-shipped-{flavor}:test"
        assert any(c.startswith(f"docker build --tag {tag} --file ") for c in calls), detail
        assert any(c.startswith("docker run ") and c.endswith(tag) for c in calls), detail
        assert f"docker image rm --force {tag}" in calls, detail
    for test_id in _ids(_SHIPPED_IMAGE_TESTS):
        status, message = outcomes.get(test_id, ("absent", ""))
        assert status != "absent", f"{test_id}\n{detail}"
        assert _SKIP_KEY not in message, f"{test_id}: {message}"
    for test_id in _ids(_DOCKERFILE_TESTS):
        assert outcomes.get(test_id) == ("passed", ""), f"{test_id}\n{detail}"


# ---------------------------------------------------------------------------
# The team/tests/cold modules honour the gate in-file
# ---------------------------------------------------------------------------

_COLD_DIR = "tests/cold"
# Every test that can reach a container engine, one per gate site: the
# tests behind each image-building fixture, and each test that calls the
# engine itself. Parametrized ids (`name[...]`) all count.
_COLD_GATED_TESTS = (
    ("test_dashboard_smoke_container", "test_create_sh_no_tmux_produces_no_command_not_found"),
    ("test_dashboard_operator_window", "test_window0_section_headers_match_fixture"),
    ("test_dashboard_operator_window", "test_kill_sh_destroys_entire_session"),
    ("test_docker_build_fixture", "test_image_builds_without_error"),
    ("test_docker_build_fixture", "test_build_without_pinned_versions_fails_naming_the_missing_arg"),
    ("test_docker_cold_build", "test_image_builds_without_error"),
    ("test_docker_cold_build", "test_broken_run_step_fails_loud_on_reachable_base_image"),
    ("test_docker_cold_build", "test_unreachable_base_image_skips_naming_the_probe"),
    ("test_docker_cold_build", "test_bad_codex_version_fails_the_smoke_check_layer_naming_codex"),
    ("test_docker_cold_build", "test_real_flavor_build_without_pins_fails_naming_the_unset_arg"),
    ("test_docker_cold_build", "test_real_flavor_bad_codex_version_fails_the_smoke_check_layer_naming_codex"),
    ("test_strangers_path_check_harness", "test_seeded_break_in_install_step_fails_and_cites_doc_and_line"),
)
# The cold modules whose image fixtures probe the daemon before building.
_COLD_DAEMON_CHECK_MODULES = (
    "tests/cold/test_dashboard_smoke_container.py",
    "tests/cold/test_dashboard_operator_window.py",
    "tests/cold/test_docker_build_fixture.py",
    "tests/cold/test_docker_cold_build.py",
)


@pytest.mark.parametrize(
    "extra,why",
    [
        ({}, "PGAI_CONTAINER_TIER=1 is not set"),
        (
            {"PGAI_CONTAINER_TIER": "1", "PGAI_AGENT_WAKE_ACTIVE": "1"},
            "inside an agent wake, and agents never run the container tier",
        ),
    ],
    ids=["unset", "inside-agent-wake"],
)
def test_cold_modules_without_authorization_call_no_engine_and_skip_naming_the_gate(
    tmp_path: pathlib.Path, extra: dict[str, str], why: str
) -> None:
    """Collected outside run-cold-build-tests.sh, every team/tests/cold
    module calls no engine command at all -- `docker info` included -- and
    every test that could reach an engine skips naming the operator-only
    gate; tests that only read files or drive a stub engine still pass."""
    sandbox = _Sandbox(tmp_path)
    result, outcomes = _run_test_modules(sandbox, (_COLD_DIR,), **extra)
    detail = f"{_detail(result)}\noutcomes: {outcomes}"
    assert result.returncode == 0, detail
    assert (
        sandbox.engine_calls() == ""
    ), f"an unauthorized run must call no engine command; engine stub saw:\n{sandbox.engine_calls()}"
    for module, name in _COLD_GATED_TESTS:
        ids = [test_id for test_id in outcomes if test_id.split("[", 1)[0] == f"{module}::{name}"]
        assert ids, f"{module}::{name} was not collected\n{detail}"
        for test_id in ids:
            status, message = outcomes[test_id]
            assert status == "skipped", f"{test_id}: {status}\n{detail}"
            assert _SKIP_KEY in message and why in message, f"{test_id}: {message}"
            assert "run-cold-build-tests.sh --image all" in message, f"{test_id}: {message}"
    for test_id, (status, message) in outcomes.items():
        assert status == "passed" or _SKIP_KEY in message, f"{test_id}: {status} {message}\n{detail}"


@pytest.mark.parametrize("module", _COLD_DAEMON_CHECK_MODULES, ids=lambda m: pathlib.Path(m).stem)
def test_cold_module_with_authorization_reaches_its_daemon_check(tmp_path: pathlib.Path, module: str) -> None:
    """With the operator's authorization the gate returns and the module
    proceeds exactly as before: its first engine command is the existing
    daemon probe. Every later engine command is answered by the recording
    stub, so the verdicts against it are not under test."""
    sandbox = _Sandbox(tmp_path)
    result, outcomes = _run_test_modules(sandbox, (module,), PGAI_CONTAINER_TIER="1")
    calls = sandbox.engine_calls().splitlines()
    detail = f"{_detail(result)}\noutcomes: {outcomes}\nengine:\n{sandbox.engine_calls()}"
    assert calls and calls[0] == "docker info", detail
    assert any(c.startswith("docker build ") for c in calls), detail
    assert outcomes, detail
    assert all(_SKIP_KEY not in message for _status, message in outcomes.values()), detail


def test_real_flavor_cold_tests_build_the_first_selected_flavor(tmp_path: pathlib.Path) -> None:
    """A run that selects one flavor other than debian collects and runs the
    two real-flavor tests under both engines: they build the first flavor of
    the selection, never ask for debian, and never report a flavor missing
    from the selection. The recording stub answers every build, so the
    tests' verdicts against it are not under test."""
    flavor = _DECLARED_FLAVORS[-1]
    sandbox = _Sandbox(tmp_path)
    result, outcomes = _run_test_modules(
        sandbox,
        ("tests/cold/test_docker_cold_build.py", "-k", "test_real_flavor"),
        PGAI_CONTAINER_TIER="1",
        PGAI_CONTAINER_IMAGES=flavor,
    )
    detail = f"{_detail(result)}\noutcomes: {outcomes}\nengine:\n{sandbox.engine_calls()}"
    real_flavor_ids = sorted(test_id for test_id in outcomes if "::test_real_flavor_" in test_id)
    assert len(real_flavor_ids) == 4, detail
    assert all("not in this run's image selection" not in message for _status, message in outcomes.values()), detail
    calls = sandbox.engine_calls().splitlines()
    for engine in ("docker", "podman"):
        unpinned = [c for c in calls if c.startswith(f"{engine} build ") and f"-{flavor}-unpinned-guard:" in c]
        assert len(unpinned) == 1, detail
        assert f" --file {_REPO_ROOT}/docker/{flavor}/Dockerfile " in unpinned[0], detail
    assert not any("/docker/debian/" in c or "-debian-" in c for c in calls), detail
