"""
test_dashboard_smoke_container.py
==================================
In-container dashboard smoke harness — parametrized over every image flavor.

Runs scripts/dashboard/create.sh --no-tmux inside each built flavor image,
through the image's own entrypoint, and asserts that the command really ran
and exited 0 and that no "command not found" errors appear in its output.
This exercises every pane's external commands through their real execution
paths, confirming the dependency audit in each Dockerfile is complete.

This module is NOT collected by run-unit-tests.sh or run-integration-tests.sh
-- it lives under team/tests/cold/, a directory neither gated runner's pytest
argv reaches. It builds real images and runs real containers, so it runs
only via team/scripts/run-cold-build-tests.sh (invoked on demand through
team/scripts/deep-verify.sh), never in the fast loop every CODER runs on
every ticket.

Parametrization
---------------
The smoke tests are parametrized over the flavors that
team/config/container-images.txt selects.  A single set of test functions
exercises all flavors — no duplication.

Docker-availability gate
------------------------
These tests are gated behind the operator's container-tier authorization and
a docker-available check.  When either is missing the tests emit a narrated
skip — never a silent pass.  This ensures:

  - On docker-capable runners: the test is a real gate (build + smoke run).
  - On docker-absent runners: the narrated skip confirms the fixture was
    encountered and consciously skipped, not accidentally excluded.

How the smoke works
-------------------
create.sh --no-tmux produces one-shot output by running each dashboard
section's sub-scripts directly (show-multi.sh, attention.sh, column-render.sh,
etc.) and printing their output to stdout under one banner per section.  The
smoke harness:

  1. Builds the flavor image from docker/<flavor>/Dockerfile.
  2. Builds a scratch kanban root (below) and runs the image with it mounted
     writable at /pgai_agent_kanban.  The image's entrypoint checks the root
     and then execs a login shell, ignoring any command arguments, so the
     smoke command is fed to that shell on stdin; an entrypoint refusal
     therefore surfaces as a failed smoke, never as a silent pass.
  3. Checks (_assert_smoke_passed) that the output holds no
     "command not found" (how bash reports a missing external command),
     that the run exited 0, and that create.sh's own first and last section
     banners are in the captured text — proof the command ran to its end.

A second test takes one tool create.sh calls (_HIDDEN_TOOL) off the
container's PATH and asserts the same check fails, so the check is proven to
catch a missing dependency.

Scratch kanban root
-------------------
The entrypoint accepts only a root its user can read, write and search, laid
out the way install.sh lays one out (scripts/pseudocron.py present).  The
smoke_kanban_root fixture copies the items install.sh installs from team/
onto a fresh directory under the kanban temp root (resolve_temp_root, never
bare /tmp), seeds kanban.cfg from kanban.cfg_example, and makes an empty home
directory beside it.  The container runs as the host user's uid and gid
('docker run --user', which each Dockerfile names as the alternative to
rebuilding with --uid), so it can write the mount.  The fixture removes the
scratch directory when the test ends.

Test naming convention (roles/TESTER.md anti-pattern 6):
Names describe behavior, never bug IDs, scaffolding labels, or version strings.
"""

from __future__ import annotations

import os
import pathlib
import re
import shutil
import subprocess
import tempfile
from collections.abc import Iterator
from typing import NamedTuple

import pytest

from pgai_agent_kanban.lib.temp_root import resolve_temp_root
from tests.fixtures.base_image_probe import environmental_build_gap
from tests.fixtures.binary_guard import require_docker_daemon
from tests.fixtures.container_images import load_selected_container_images
from tests.fixtures.docker_cli_pins import cli_pins_build_args

# ---------------------------------------------------------------------------
# Path resolution — anchored to the test file location.
# test file:  team/tests/cold/test_dashboard_smoke_container.py
# team/:      team/tests/cold/../../ = team/
# repo root:  team/../                = repo root
# ---------------------------------------------------------------------------
_THIS_FILE = pathlib.Path(__file__).resolve()
_TEAM_DIR = _THIS_FILE.parent.parent.parent  # team/
_REPO_ROOT = _TEAM_DIR.parent  # repo root
_CREATE_SH = _TEAM_DIR / "scripts" / "dashboard" / "create.sh"

# What install.sh copies from team/ onto the kanban root (its install loop).
_INSTALL_ITEMS = (
    "README.md",
    "DIRECTIVES.md",
    "OVERVIEW.md",
    "SOP-core.md",
    "roles",
    "scripts",
    "pm-agent",
    "workflows",
    "pgai_agent_kanban",
    "halt_after",
    "templates",
    "demos",
    "config",
    "read-order",
)

# Where the scratch root and home are mounted inside the container.
_CONTAINER_ROOT = "/pgai_agent_kanban"
_CONTAINER_HOME = "/home/dashboard-smoke"

# create.sh --no-tmux's first and last section banners: both in the output
# means the command ran from its start to its final section.
_FIRST_BANNER = "  HEADER"
_LAST_BANNER = "  HUMAN-REVIEW (AUTO-RESOLUTIONS)"

# A tool create.sh calls by name (env_bootstrap.sh, which it sources, calls it
# too) before its first section; the teeth test takes it off the container's
# PATH.
_HIDDEN_TOOL = "realpath"


# ---------------------------------------------------------------------------
# Flavor configuration (mirrors test_docker_build_fixture.py)
# ---------------------------------------------------------------------------


class _FlavorConfig(NamedTuple):
    """Smoke parameters for one image flavor."""

    name: str
    dockerfile: pathlib.Path
    image_tag: str


# One entry per flavor declared in team/config/container-images.txt.
_FLAVORS: list[_FlavorConfig] = [
    _FlavorConfig(
        name=name,
        dockerfile=_REPO_ROOT / "docker" / name / "Dockerfile",
        image_tag=f"pgai-kanban-smoke-fixture-{name}:test",
    )
    for name in load_selected_container_images(_REPO_ROOT)
]

_FLAVOR_IDS = [f.name for f in _FLAVORS]


# ---------------------------------------------------------------------------
# Docker availability helpers
# ---------------------------------------------------------------------------


def _narrate_skip(reason: str) -> None:
    """Print a visible skip notice to stdout before calling pytest.skip."""
    print(
        f"\n[dashboard-smoke-fixture] SKIP — {reason}",
        flush=True,
    )
    pytest.skip(reason)


# ---------------------------------------------------------------------------
# Module-scoped parametrized fixture: build each flavor once, clean up after
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module", params=_FLAVORS, ids=_FLAVOR_IDS)
def smoke_image_tag(request: pytest.FixtureRequest, operator_container_tier: None) -> str:
    """
    Build docker/<flavor>/Dockerfile and return the image tag for use in smoke tests.

    Parametrized over all flavor configurations in _FLAVORS.
    Skips (with narration) without the operator's container-tier
    authorization (operator_container_tier, tests/cold/conftest.py) -- checked
    before any docker command -- or when Docker is unavailable. A failed
    build skips only when a base image it names cannot be pulled
    (tests/fixtures/base_image_probe.py); otherwise it fails.
    Builds once per flavor per module; tears down in finally.
    """
    flavor: _FlavorConfig = request.param

    require_docker_daemon(label="dashboard-smoke-fixture")

    if not flavor.dockerfile.exists():
        pytest.fail(
            f"docker/{flavor.name}/Dockerfile not found at {flavor.dockerfile}; "
            "ensure the file was committed to the repository"
        )

    print(
        f"\n[dashboard-smoke-fixture] [{flavor.name}] Building image from {flavor.dockerfile} ...",
        flush=True,
    )
    build_result = subprocess.run(
        [
            "docker",
            "build",
            "--tag",
            flavor.image_tag,
            "--file",
            str(flavor.dockerfile),
            *cli_pins_build_args(),
            str(_REPO_ROOT),
        ],
        capture_output=True,
        text=True,
        timeout=600,  # 10 minutes — package downloads on first run (rocky9 EPEL)
    )

    if build_result.returncode != 0:
        print(
            f"\n[dashboard-smoke-fixture] [{flavor.name}] BUILD STDOUT:\n" + build_result.stdout,
            flush=True,
        )
        print(
            f"\n[dashboard-smoke-fixture] [{flavor.name}] BUILD STDERR:\n" + build_result.stderr,
            flush=True,
        )
        # A base image that cannot be pulled is an environmental gap for every
        # flavor alike; with every base image reachable, the failure is the
        # Dockerfile's.
        gap_reason = environmental_build_gap("docker", flavor)
        if gap_reason is not None:
            _narrate_skip(gap_reason)
        pytest.fail(
            f"docker build [{flavor.name}] exited {build_result.returncode} and every base image it names "
            f"pulled, so the Dockerfile is at fault; see output above"
        )

    print(
        f"[dashboard-smoke-fixture] [{flavor.name}] Image built: {flavor.image_tag}",
        flush=True,
    )

    try:
        yield flavor.image_tag
    finally:
        subprocess.run(
            ["docker", "image", "rm", "--force", flavor.image_tag],
            capture_output=True,
        )
        print(
            f"[dashboard-smoke-fixture] [{flavor.name}] Removed image tag: {flavor.image_tag}",
            flush=True,
        )


# ---------------------------------------------------------------------------
# Scratch kanban root: an install-layout copy of the tree the container writes
# ---------------------------------------------------------------------------


class _ScratchRoot(NamedTuple):
    """Host paths the smoke run mounts: the kanban root and the user's home."""

    root: pathlib.Path
    home: pathlib.Path


def _build_scratch_root(parent: pathlib.Path) -> _ScratchRoot:
    """Lay out an install-layout kanban root and an empty home under *parent*.

    The root holds the items install.sh copies from team/ (so
    scripts/pseudocron.py exists, which the entrypoint requires) and a
    kanban.cfg seeded from kanban.cfg_example, as a fresh install has.
    """
    root = parent / "kanban-root"
    home = parent / "home"
    root.mkdir()
    home.mkdir()
    ignore = shutil.ignore_patterns("__pycache__", "*.pyc")
    for item in _INSTALL_ITEMS:
        src = _TEAM_DIR / item
        if src.is_dir():
            shutil.copytree(src, root / item, ignore=ignore, symlinks=True)
        elif src.is_file():
            shutil.copy2(src, root / item)
    cfg_example = _REPO_ROOT / "kanban.cfg_example"
    if cfg_example.is_file():
        shutil.copy2(cfg_example, root / "kanban.cfg")
    (root / "logs").mkdir(exist_ok=True)
    return _ScratchRoot(root=root, home=home)


@pytest.fixture
def smoke_kanban_root() -> Iterator[_ScratchRoot]:
    """A fresh scratch kanban root under the kanban temp root, removed afterwards.

    Request it after smoke_image_tag so a skipped image build copies nothing.
    """
    temp_root = pathlib.Path(resolve_temp_root())
    temp_root.mkdir(parents=True, exist_ok=True)
    parent = pathlib.Path(tempfile.mkdtemp(prefix="dashboard-smoke-", dir=temp_root))
    try:
        yield _build_scratch_root(parent)
    finally:
        shutil.rmtree(parent, ignore_errors=True)
        if parent.exists():
            # Files the container wrote under another uid (a rootless engine
            # maps ids) can outlive the host user's rmtree; say so, never fail.
            print(
                f"\n[dashboard-smoke-fixture] scratch root left behind (not removable by this user): {parent}",
                flush=True,
            )


# ---------------------------------------------------------------------------
# Helpers: the smoke command, the container run, and the smoke check
# ---------------------------------------------------------------------------


def _smoke_script(hidden_tool: str | None = None) -> str:
    """The shell text fed to the entrypoint's login shell on stdin.

    With *hidden_tool*, PATH is first replaced by a directory of links to
    every command on the current PATH except that one, so a call to it fails
    as bash reports a missing command.  The login shell has already read its
    start-up files, so nothing puts the tool back.
    """
    lines: list[str] = []
    if hidden_tool:
        lines += [
            # anti-pattern-allowlist: 2 (justification: this line runs inside the container, whose /tmp is its own
            # and is discarded with it; the host temp root is not mounted there)
            '_smoke_path="$(mktemp -d)"',
            'IFS=: read -r -a _smoke_dirs <<< "$PATH"',
            'for _smoke_dir in "${_smoke_dirs[@]}"; do',
            '  for _smoke_cmd in "$_smoke_dir"/*; do',
            '    [[ -e "$_smoke_cmd" ]] || continue',
            '    _smoke_name="${_smoke_cmd##*/}"',
            f'    [[ "$_smoke_name" == {hidden_tool} ]] && continue',
            '    [[ -e "$_smoke_path/$_smoke_name" || -L "$_smoke_path/$_smoke_name" ]] && continue',
            '    ln -s "$_smoke_cmd" "$_smoke_path/$_smoke_name"',
            "  done",
            "done",
            'export PATH="$_smoke_path"',
        ]
    lines.append(
        f"exec bash {_CONTAINER_ROOT}/scripts/dashboard/create.sh --no-tmux --kanban-root {_CONTAINER_ROOT} </dev/null"
    )
    return "\n".join(lines) + "\n"


def _run_create_sh_no_tmux(
    image_tag: str, scratch: _ScratchRoot, hidden_tool: str | None = None
) -> subprocess.CompletedProcess:
    """
    Run create.sh --no-tmux inside a container built from the given image tag.

    The scratch root is bind-mounted writable at /pgai_agent_kanban and the
    scratch home at _CONTAINER_HOME; the container runs as the host user's
    uid:gid so the entrypoint's read/write check on the root passes.  The
    image's entrypoint runs first and execs a login shell that reads the
    smoke command (_smoke_script) from stdin, so the exit code is
    create.sh's own, or the entrypoint's when it refuses.

    Returns the CompletedProcess (stdout + stderr captured as text).
    """
    return subprocess.run(
        [
            "docker",
            "run",
            "--rm",
            "--interactive",
            "--user",
            f"{os.getuid()}:{os.getgid()}",
            "--volume",
            f"{scratch.root}:{_CONTAINER_ROOT}",
            "--volume",
            f"{scratch.home}:{_CONTAINER_HOME}",
            "--env",
            f"PGAI_AGENT_KANBAN_ROOT_PATH={_CONTAINER_ROOT}",
            "--env",
            f"HOME={_CONTAINER_HOME}",
            # Provide a known TERM so tput does not fail.
            "--env",
            "TERM=xterm-256color",
            image_tag,
        ],
        input=_smoke_script(hidden_tool),
        capture_output=True,
        text=True,
        timeout=120,  # 2 minutes — enough for all pane commands to run
    )


def _assert_smoke_passed(result: subprocess.CompletedProcess) -> None:
    """The smoke check: no missing command, exit 0, and create.sh ran to its end."""
    combined = result.stdout + result.stderr
    print(
        f"\n[dashboard-smoke-fixture] create.sh --no-tmux exit code: {result.returncode}",
        flush=True,
    )
    assert "command not found" not in combined, (
        "create.sh --no-tmux produced 'command not found' output inside the "
        "container — the Dockerfile dependency audit is incomplete.\n\n"
        "Relevant lines from combined output:\n"
        + "\n".join(line for line in combined.splitlines() if "command not found" in line)
    )
    assert result.returncode == 0, (
        f"create.sh --no-tmux exited {result.returncode} inside the container (an entrypoint "
        "refusal names its error key, e.g. entrypoint.kanban_root_access_denied).\n\n"
        f"Combined output:\n{combined}"
    )
    for banner in (_FIRST_BANNER, _LAST_BANNER):
        assert banner in result.stdout, (
            f"create.sh --no-tmux's section banner {banner.strip()!r} is not in the output, so the "
            f"command did not run to its end.\n\nCombined output:\n{combined}"
        )


# ---------------------------------------------------------------------------
# Non-parametrized file-existence tests (run once per flavor via direct param)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("flavor", _FLAVORS, ids=_FLAVOR_IDS)
def test_dockerfile_exists(flavor: _FlavorConfig) -> None:
    """Each flavor's Dockerfile must exist in the shipped tree."""
    assert flavor.dockerfile.exists(), (
        f"docker/{flavor.name}/Dockerfile not found at {flavor.dockerfile}; "
        "this file must be committed to the repository"
    )


# ---------------------------------------------------------------------------
# Docker-gated smoke tests — parametrized via smoke_image_tag fixture
# ---------------------------------------------------------------------------


def test_create_sh_no_tmux_produces_no_command_not_found(
    smoke_image_tag: str,
    smoke_kanban_root: _ScratchRoot,
) -> None:
    """
    create.sh --no-tmux runs to its end inside the built flavor image with no 'command not found' output.

    This is the in-container dashboard smoke: it confirms that every external
    command invoked by the dashboard scripts (tmux, tput, git, python3,
    awk, jq, etc.) is present and resolvable inside the image.  A single
    'command not found' line means the dependency audit in that flavor's
    Dockerfile is incomplete; a non-zero exit or a missing section banner
    means the command did not really run (an entrypoint refusal included).
    """
    _assert_smoke_passed(_run_create_sh_no_tmux(smoke_image_tag, smoke_kanban_root))


def test_smoke_check_fails_when_a_tool_create_sh_needs_is_off_path(
    smoke_image_tag: str,
    smoke_kanban_root: _ScratchRoot,
) -> None:
    """With a tool create.sh calls taken off the container's PATH, the smoke check fails."""
    assert re.search(
        rf"\b{re.escape(_HIDDEN_TOOL)}\b", _CREATE_SH.read_text(encoding="utf-8")
    ), f"create.sh no longer calls {_HIDDEN_TOOL}; pick another tool it calls for _HIDDEN_TOOL"
    result = _run_create_sh_no_tmux(smoke_image_tag, smoke_kanban_root, hidden_tool=_HIDDEN_TOOL)
    with pytest.raises(AssertionError):
        _assert_smoke_passed(result)
    combined = result.stdout + result.stderr
    assert (
        f"{_HIDDEN_TOOL}: command not found" in combined
    ), f"the smoke run failed, but not because {_HIDDEN_TOOL} was missing.\n\nCombined output:\n{combined}"


def test_create_sh_script_exists_in_repo() -> None:
    """team/scripts/dashboard/create.sh must exist in the shipped tree."""
    assert _CREATE_SH.exists(), (
        f"team/scripts/dashboard/create.sh not found at {_CREATE_SH}; " "this file must be committed to the repository"
    )
