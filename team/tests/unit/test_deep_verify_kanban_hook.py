"""
test_deep_verify_kanban_hook.py
===============================
team/scripts/harness/deep-verify-hook.sh, the kanban's own deep-verify hook:
it runs the setup matrix (setup-matrix-check.sh --deep-verify) first, then
the cold-build lane for the images selected with --image NAME, --image all or
kanban.cfg [release] container_images, and prints both outcomes as
deep-verify result lines that hook_result classifies.

  * Authorized, every pair built: one note per engine/flavor pair, no fail
    line, exit 0 -- verdict passed.
  * One pair failing to build: exactly one cold-build/<engine>/<flavor> fail
    line naming the run's lane log; a failing cold test: exactly one
    cold-test/<test id> fail line. Exit 1.
  * Without authorization, or inside an agent wake: the partial line
    "container tier not authorized", and neither the lane nor an engine runs.
  * The registry unreachable, an engine absent, pytest missing: one partial
    line naming the reason, no fail line.
  * No --image and no container_images: the partial line "no image
    selected" and no lane. --image all, a repeated --image and an undeclared
    name keep their container-tier meaning.
  * The setup matrix: with no arguments and no authorization it runs every
    cell (--deep-verify alone) before the container tier's partial line;
    --cell NAME (repeatable, either spelling) is forwarded and adds a
    "matrix:" partial line; --no-matrix runs no matrix and adds one too. The
    matrix's fail and partial lines pass through and a fail line makes the
    exit 1 even when the container part is skipped or passes; a matrix exit
    with no fail line of its own becomes one setup-matrix fail line; a cell
    name the matrix refuses (exit 2) ends the hook with exit 2 before the
    container tier.
  * The repository's in-repo hook, .pgai/hooks/deep-verify.sh: run with a
    checkout as working directory -- from its own place or as a copy kept
    outside the checkout -- it runs that checkout's harness with every
    argument unchanged, spaces and empty words included, and exits with the
    harness's exit code.

The matrix is a stub (PGAI_DEEP_VERIFY_SETUP_MATRIX_CMD) that records its
arguments and prints the output it is given; by default it prints nothing
and exits 0, so the container-tier cases see the hook's own lines alone. The
real matrix runs end to end in tests/integration/test_deep_verify_run.py.
The lane is a stub (PGAI_DEEP_VERIFY_COLD_LANE_CMD) that records its
arguments and prints a captured lane output from
tests.fixtures.deep_verify_lane_output; docker and podman on PATH are the
recording fake engine (tests.fixtures.fake_container_engine), so "no engine
call" is its empty call log. Nothing builds an image or starts a container.
Every run uses a throwaway kanban root, temp root and HOME.
"""

from __future__ import annotations

import pathlib
import subprocess

import pytest

from pgai_agent_kanban.deep_verify.hook_result import classify_hook_run
from tests.fixtures.deep_verify_lane_output import (
    ALL_PAIRS_BUILT_OUTPUT,
    ALL_PAIRS_BUILT_PAIRS,
    ENGINE_UNAVAILABLE_ALL_SKIPPED_OUTPUT,
    NON_BUILD_TEST_FAILURE_OUTPUT,
    ONE_PAIR_FAILED_ENGINE,
    ONE_PAIR_FAILED_FLAVOR,
    ONE_PAIR_FAILED_OUTPUT,
    REGISTRY_UNREACHABLE_OUTPUT,
    REGISTRY_UNREACHABLE_SKIP_REASON,
)
from tests.fixtures.fake_container_engine import FakeEngine
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env

_TEAM_DIR = pathlib.Path(__file__).resolve().parents[2]
_REPO_ROOT = _TEAM_DIR.parent
_HOOK = _TEAM_DIR / "scripts" / "harness" / "deep-verify-hook.sh"
_HARNESS_REL = "team/scripts/harness/deep-verify-hook.sh"
_IN_REPO_HOOK_REL = ".pgai/hooks/deep-verify.sh"
_IN_REPO_HOOK = _REPO_ROOT / _IN_REPO_HOOK_REL
_DECLARED = ("debian", "rocky9", "claude-abliterated")

_NOT_AUTHORIZED = "DEEP-VERIFY-PARTIAL container tier not authorized"
_NO_IMAGE = "DEEP-VERIFY-PARTIAL no image selected"

# The stub lane: records its arguments, prints the captured output it is
# given, and exits with the code it is given.
_STUB_LANE = """#!/usr/bin/env bash
printf '%s\\n' "$*" >> "{record}"
cat "{output}"
exit "$(cat "{exit_file}")"
"""

# The stub matrix: the same shape as the stub lane.
_STUB_MATRIX = _STUB_LANE

_MATRIX_FAIL_LINE = "DEEP-VERIFY-FAIL setup-matrix/plain :: probe why exit 1 :: /scratch/setup-matrix-plain.log"
_MATRIX_FAIL_OUTPUT = (
    "FAIL plain :: probe why exit 1 :: /scratch/setup-matrix-plain.log\n"
    f"{_MATRIX_FAIL_LINE}\n"
    "setup-matrix-check: 1 cell(s), 0 passed, 1 failed\n"
)


class _Sandbox:
    """A throwaway kanban root, run log folder, temp root, HOME, stub lane
    and recording fake engines."""

    def __init__(self, tmp_path: pathlib.Path) -> None:
        self.root = tmp_path / "kanban_root"
        self.root.mkdir()
        self.log_dir = self.root / "projects" / "demo" / "logs" / "deep-verify" / "run-1"
        self.temp = tmp_path / "pgai_tmp"
        self.temp.mkdir()
        self.home = tmp_path / "home"
        self.home.mkdir()
        self.lane_record = tmp_path / "lane-calls.log"
        self.lane_output = tmp_path / "lane-output.txt"
        self.lane_exit = tmp_path / "lane-exit.txt"
        self.lane = tmp_path / "stub-lane.sh"
        self.lane.write_text(
            _STUB_LANE.format(record=self.lane_record, output=self.lane_output, exit_file=self.lane_exit),
            encoding="utf-8",
        )
        self.set_lane(0, ALL_PAIRS_BUILT_OUTPUT)
        self.matrix_record = tmp_path / "matrix-calls.log"
        self.matrix_output = tmp_path / "matrix-output.txt"
        self.matrix_exit = tmp_path / "matrix-exit.txt"
        self.matrix = tmp_path / "stub-matrix.sh"
        self.matrix.write_text(
            _STUB_MATRIX.format(record=self.matrix_record, output=self.matrix_output, exit_file=self.matrix_exit),
            encoding="utf-8",
        )
        self.set_matrix(0, "")
        self.engines = [FakeEngine(tmp_path / name, name=name) for name in ("docker", "podman")]

    def set_lane(self, exit_code: int, output: str) -> None:
        self.lane_output.write_text(output, encoding="utf-8")
        self.lane_exit.write_text(f"{exit_code}\n", encoding="utf-8")

    def set_matrix(self, exit_code: int, output: str) -> None:
        self.matrix_output.write_text(output, encoding="utf-8")
        self.matrix_exit.write_text(f"{exit_code}\n", encoding="utf-8")

    def set_cfg_images(self, value: str) -> None:
        (self.root / "kanban.cfg").write_text(f"[release]\ncontainer_images = {value}\n", encoding="utf-8")

    def run(
        self, *args: str, authorized: bool = True, via: str = _HARNESS_REL, **extra: str
    ) -> subprocess.CompletedProcess:
        env = build_scrubbed_env(
            home_dir=self.home,
            extra_path_dirs=[engine.bin_dir for engine in self.engines],
            extra_env={
                "PGAI_KANBAN_ROOT": str(self.root),
                "PGAI_AGENT_KANBAN_TEMP_DIR": str(self.temp),
                "PGAI_DEEP_VERIFY_LOG_DIR": str(self.log_dir),
                "PGAI_DEEP_VERIFY_COLD_LANE_CMD": str(self.lane),
                "PGAI_DEEP_VERIFY_SETUP_MATRIX_CMD": str(self.matrix),
                **({"PGAI_CONTAINER_TIER": "1"} if authorized else {}),
                **extra,
            },
        )
        # deep-verify.sh runs a hook with the commit under test as working
        # directory; the in-repo hook names this script relative to it.
        return subprocess.run(
            ["bash", via, *args],
            capture_output=True,
            text=True,
            env=env,
            cwd=str(_REPO_ROOT),
            timeout=120,
        )

    def lane_calls(self) -> list[str]:
        return self.lane_record.read_text(encoding="utf-8").splitlines() if self.lane_record.exists() else []

    def matrix_calls(self) -> list[str]:
        return self.matrix_record.read_text(encoding="utf-8").splitlines() if self.matrix_record.exists() else []

    def engine_calls(self) -> list:
        return [call for engine in self.engines for call in engine.calls()]


def _result_lines(stdout: str, marker: str) -> list[str]:
    return [line for line in stdout.splitlines() if line.startswith(f"{marker} ")]


def _verdict(result: subprocess.CompletedProcess) -> str:
    return classify_hook_run(exit_code=result.returncode, timed_out=False, output=result.stdout).verdict


@pytest.fixture
def sandbox(tmp_path: pathlib.Path) -> _Sandbox:
    return _Sandbox(tmp_path)


@pytest.mark.parametrize("hook", [_HOOK, _IN_REPO_HOOK], ids=["harness", "in-repo-hook"])
def test_hook_is_committed_executable_and_parses(hook: pathlib.Path) -> None:
    assert hook.stat().st_mode & 0o111
    assert subprocess.run(["bash", "-n", str(hook)], capture_output=True).returncode == 0


def test_every_pair_built_prints_one_note_per_pair_and_passes(sandbox: _Sandbox) -> None:
    result = sandbox.run("--image", "all")

    assert result.returncode == 0, result.stderr
    assert _result_lines(result.stdout, "DEEP-VERIFY-NOTE") == [
        f"DEEP-VERIFY-NOTE {pair}: built" for pair in ALL_PAIRS_BUILT_PAIRS
    ]
    assert _result_lines(result.stdout, "DEEP-VERIFY-FAIL") == []
    assert _result_lines(result.stdout, "DEEP-VERIFY-PARTIAL") == []
    assert _verdict(result) == "passed"
    assert sandbox.engine_calls() == []


def test_one_pair_failing_to_build_prints_one_cold_build_fail_line_naming_the_lane_log(sandbox: _Sandbox) -> None:
    sandbox.set_lane(1, ONE_PAIR_FAILED_OUTPUT)

    result = sandbox.run("--image", "all")

    log = sandbox.log_dir / "cold-build-lane.log"
    fails = _result_lines(result.stdout, "DEEP-VERIFY-FAIL")
    assert len(fails) == 1, result.stdout
    check, reason, log_path = fails[0].removeprefix("DEEP-VERIFY-FAIL ").split(" :: ")
    assert check == f"cold-build/{ONE_PAIR_FAILED_ENGINE}/{ONE_PAIR_FAILED_FLAVOR}"
    assert reason.startswith("failed at step: ")
    assert log_path == str(log)
    assert log.read_text(encoding="utf-8").startswith(ONE_PAIR_FAILED_OUTPUT.splitlines()[0])
    assert result.returncode == 1
    assert _verdict(result) == "failed"


def test_a_failing_cold_test_prints_one_cold_test_fail_line(sandbox: _Sandbox) -> None:
    sandbox.set_lane(1, NON_BUILD_TEST_FAILURE_OUTPUT)

    result = sandbox.run("--image", "all")

    fails = _result_lines(result.stdout, "DEEP-VERIFY-FAIL")
    assert len(fails) == 1, result.stdout
    assert fails[0].startswith(
        "DEEP-VERIFY-FAIL cold-test/test_strangers_path_check_harness.py/"
        "test_seeded_break_in_install_step_fails_and_cites_doc_and_line :: "
    )
    assert result.returncode == 1


@pytest.mark.parametrize(
    ("args", "authorized", "extra"),
    [
        (("--image", "all"), False, {}),
        (("--image", "all", "--operator-approved"), True, {"PGAI_AGENT_WAKE_ACTIVE": "1"}),
    ],
    ids=["not-authorized", "agent-wake"],
)
def test_without_authorization_or_inside_a_wake_it_is_partial_and_runs_nothing(
    sandbox: _Sandbox, args: tuple, authorized: bool, extra: dict
) -> None:
    result = sandbox.run(*args, authorized=authorized, **extra)

    assert result.returncode == 0, result.stderr
    assert _result_lines(result.stdout, "DEEP-VERIFY-PARTIAL") == [_NOT_AUTHORIZED]
    assert "key=container_tier.operator_only" in result.stdout
    assert sandbox.lane_calls() == []
    assert sandbox.engine_calls() == []
    assert _verdict(result) == "partial"


def test_operator_approved_flag_authorizes_the_lane(sandbox: _Sandbox) -> None:
    result = sandbox.run("--operator-approved", "--image", "debian", authorized=False)

    assert result.returncode == 0, result.stderr
    assert sandbox.lane_calls() == ["--image debian"]


@pytest.mark.parametrize(
    ("exit_code", "output", "reason"),
    [
        (0, REGISTRY_UNREACHABLE_OUTPUT, REGISTRY_UNREACHABLE_SKIP_REASON),
        (0, ENGINE_UNAVAILABLE_ALL_SKIPPED_OUTPUT, "engine 'docker' is not available on this host"),
        (2, "Cold-build lane: pytest is not installed\n", "pytest is not installed on the verifying host"),
    ],
    ids=["registry-unreachable", "engine-absent", "pytest-missing"],
)
def test_a_reason_of_the_host_is_one_partial_line_and_no_fail_line(
    sandbox: _Sandbox, exit_code: int, output: str, reason: str
) -> None:
    sandbox.set_lane(exit_code, output)

    result = sandbox.run("--image", "all")

    partials = _result_lines(result.stdout, "DEEP-VERIFY-PARTIAL")
    assert len(partials) == 1 and reason in partials[0], result.stdout
    assert _result_lines(result.stdout, "DEEP-VERIFY-FAIL") == []
    assert result.returncode == 0
    assert _verdict(result) == "partial"


def test_no_image_and_no_configured_default_is_partial_and_runs_no_lane(sandbox: _Sandbox) -> None:
    sandbox.set_cfg_images("")

    result = sandbox.run()

    assert result.returncode == 0, result.stderr
    assert _result_lines(result.stdout, "DEEP-VERIFY-PARTIAL") == [_NO_IMAGE]
    assert "no container image selected" in result.stdout
    assert sandbox.lane_calls() == []
    assert _verdict(result) == "partial"


@pytest.mark.parametrize(
    ("args", "cfg", "lane_args"),
    [
        (("--image", "all"), None, " ".join(f"--image {name}" for name in _DECLARED)),
        (("--image", "rocky9", "--image", "debian"), None, "--image debian --image rocky9"),
        ((), "rocky9", "--image rocky9"),
    ],
    ids=["image-all", "repeated-image", "configured-default"],
)
def test_image_selection_reaches_the_lane(sandbox: _Sandbox, args: tuple, cfg: str | None, lane_args: str) -> None:
    if cfg is not None:
        sandbox.set_cfg_images(cfg)

    result = sandbox.run(*args)

    assert result.returncode == 0, result.stderr
    assert sandbox.lane_calls() == [lane_args]
    assert _NO_IMAGE not in result.stdout


def test_an_undeclared_image_is_refused_before_the_lane(sandbox: _Sandbox) -> None:
    result = sandbox.run("--image", "no-such-flavor")

    assert result.returncode == 3
    assert "container_tier.unknown_image" in result.stderr
    assert sandbox.lane_calls() == []
    assert sandbox.engine_calls() == []


def test_an_argument_the_hook_does_not_take_is_refused_with_a_runnable_remedy(sandbox: _Sandbox) -> None:
    result = sandbox.run("--bogus")

    assert result.returncode == 2
    assert "deep_verify_hook.unknown_argument" in result.stderr
    assert "--image all" in result.stderr
    assert sandbox.lane_calls() == []


# ---------------------------------------------------------------------------
# The setup matrix
# ---------------------------------------------------------------------------


def test_no_arguments_and_no_authorization_runs_every_cell_then_the_container_partial(sandbox: _Sandbox) -> None:
    sandbox.set_matrix(0, "PASS plain\nsetup-matrix-check: 1 cell(s), 1 passed, 0 failed\n")

    result = sandbox.run(authorized=False)

    assert result.returncode == 0, result.stderr
    assert sandbox.matrix_calls() == ["--deep-verify"]
    assert _result_lines(result.stdout, "DEEP-VERIFY-PARTIAL") == [_NOT_AUTHORIZED]
    lines = result.stdout.splitlines()
    assert lines.index("PASS plain") < lines.index(_NOT_AUTHORIZED)
    assert sandbox.lane_calls() == []
    assert _verdict(result) == "partial"


@pytest.mark.parametrize(
    ("args", "matrix_args", "cells"),
    [
        (("--cell", "plain"), "--deep-verify --cell plain", "plain"),
        (("--cell=plain", "--cell", "two-installs"), "--deep-verify --cell plain --cell two-installs", "plain two-installs"),
    ],
    ids=["one-cell", "two-cells"],
)
def test_cell_is_forwarded_to_the_matrix_and_makes_it_partial(
    sandbox: _Sandbox, args: tuple, matrix_args: str, cells: str
) -> None:
    result = sandbox.run(*args, authorized=False)

    assert result.returncode == 0, result.stderr
    assert sandbox.matrix_calls() == [matrix_args]
    assert _result_lines(result.stdout, "DEEP-VERIFY-PARTIAL") == [
        f"DEEP-VERIFY-PARTIAL matrix: only {cells} ran (--cell)",
        _NOT_AUTHORIZED,
    ]
    assert _verdict(result) == "partial"


def test_no_matrix_runs_no_cell_and_the_container_part_as_before(sandbox: _Sandbox) -> None:
    result = sandbox.run("--no-matrix", "--image", "all")

    assert result.returncode == 0, result.stderr
    assert sandbox.matrix_calls() == []
    assert sandbox.lane_calls() == [" ".join(f"--image {name}" for name in _DECLARED)]
    assert _result_lines(result.stdout, "DEEP-VERIFY-PARTIAL") == ["DEEP-VERIFY-PARTIAL matrix: not run (--no-matrix)"]
    assert _verdict(result) == "partial"


@pytest.mark.parametrize("authorized", [False, True], ids=["container-skipped", "container-passed"])
def test_a_matrix_fail_line_passes_through_and_the_exit_is_one(sandbox: _Sandbox, authorized: bool) -> None:
    sandbox.set_matrix(1, _MATRIX_FAIL_OUTPUT)

    result = sandbox.run("--image", "all", authorized=authorized)

    assert result.returncode == 1, result.stdout + result.stderr
    assert _result_lines(result.stdout, "DEEP-VERIFY-FAIL") == [_MATRIX_FAIL_LINE]
    assert sandbox.lane_calls() == ([" ".join(f"--image {name}" for name in _DECLARED)] if authorized else [])
    assert _verdict(result) == "failed"


def test_a_matrix_skipped_cell_partial_line_passes_through(sandbox: _Sandbox) -> None:
    skipped = "DEEP-VERIFY-PARTIAL setup-matrix/container-commands skipped: inside an agent wake"
    sandbox.set_matrix(0, f"SKIPPED container-commands :: inside an agent wake :: /x.log\n{skipped}\n")

    result = sandbox.run("--image", "all")

    assert result.returncode == 0, result.stderr
    assert _result_lines(result.stdout, "DEEP-VERIFY-PARTIAL") == [skipped]
    assert _verdict(result) == "partial"


def test_a_matrix_exit_without_a_fail_line_becomes_one_setup_matrix_fail_line(sandbox: _Sandbox) -> None:
    sandbox.set_matrix(130, "PASS plain\nthe last thing it said\n")

    result = sandbox.run("--image", "all")

    assert result.returncode == 1, result.stdout + result.stderr
    fails = _result_lines(result.stdout, "DEEP-VERIFY-FAIL")
    assert len(fails) == 1, result.stdout
    check, reason, log_path = fails[0].removeprefix("DEEP-VERIFY-FAIL ").split(" :: ")
    assert check == "setup-matrix"
    assert "exited 130" in reason and "the last thing it said" in reason
    assert log_path == str(sandbox.log_dir / "setup-matrix.log")
    assert "PASS plain" in pathlib.Path(log_path).read_text(encoding="utf-8")


def test_a_cell_the_matrix_refuses_ends_the_hook_with_exit_two_before_the_container_tier(sandbox: _Sandbox) -> None:
    sandbox.set_matrix(2, "")

    result = sandbox.run("--cell", "no-such-cell", "--image", "all")

    assert result.returncode == 2, result.stdout + result.stderr
    assert sandbox.matrix_calls() == ["--deep-verify --cell no-such-cell"]
    assert sandbox.lane_calls() == []
    assert _NOT_AUTHORIZED not in result.stdout


@pytest.mark.parametrize("args", [("--cell",), ("--cell=",), ("--bogus",)], ids=["cell-no-name", "cell-empty", "unknown"])
def test_a_refused_argument_names_the_matrix_options_and_runs_nothing(sandbox: _Sandbox, args: tuple) -> None:
    result = sandbox.run(*args)

    assert result.returncode == 2
    assert "deep_verify_hook.unknown_argument" in result.stderr
    assert "--cell NAME (repeatable), --no-matrix" in result.stderr
    assert sandbox.matrix_calls() == []
    assert sandbox.lane_calls() == []


# ---------------------------------------------------------------------------
# The repository's in-repo hook, .pgai/hooks/deep-verify.sh
# ---------------------------------------------------------------------------

# A stand-in harness: records every argument NUL-separated and exits with the
# code it is given.
_STUB_HARNESS = """#!/usr/bin/env bash
printf '%s\\0' "$@" > "{record}"
exit "$(cat "{exit_file}")"
"""

# Words a shell would split, glob or drop if the hook passed them on loosely.
_AWKWARD_ARGS = ("--cell", "two words", "", "--image", "a*b", "tab\there 'quoted' \"double\"", "--operator-approved")


@pytest.mark.parametrize("exit_code", [0, 1, 3], ids=["exit-0", "exit-1", "exit-3"])
@pytest.mark.parametrize("hook_copy", [False, True], ids=["in-the-checkout", "copy-outside-the-checkout"])
def test_the_in_repo_hook_runs_the_working_directory_checkout_harness_with_every_argument_and_its_exit(
    tmp_path: pathlib.Path, exit_code: int, hook_copy: bool
) -> None:
    checkout = tmp_path / "a checkout"
    harness = checkout / _HARNESS_REL
    harness.parent.mkdir(parents=True)
    record = tmp_path / "harness-args.bin"
    exit_file = tmp_path / "harness-exit.txt"
    exit_file.write_text(f"{exit_code}\n", encoding="utf-8")
    harness.write_text(_STUB_HARNESS.format(record=record, exit_file=exit_file), encoding="utf-8")
    hook = _IN_REPO_HOOK
    if hook_copy:
        # The resolver may run a copy read from a branch and kept elsewhere.
        hook = tmp_path / "materialized" / "deep-verify.sh"
        hook.parent.mkdir()
        hook.write_bytes(_IN_REPO_HOOK.read_bytes())
    home = tmp_path / "home"
    home.mkdir()

    result = subprocess.run(
        ["bash", str(hook), *_AWKWARD_ARGS],
        capture_output=True,
        text=True,
        env=build_scrubbed_env(home_dir=home),
        cwd=str(checkout),
        timeout=60,
    )

    assert result.returncode == exit_code, result.stderr
    assert record.read_bytes().split(b"\0")[:-1] == [arg.encode() for arg in _AWKWARD_ARGS]


def test_the_in_repo_hook_reaches_this_checkout_harness(sandbox: _Sandbox) -> None:
    result = sandbox.run("--cell", "plain", authorized=False, via=_IN_REPO_HOOK_REL)

    assert result.returncode == 0, result.stderr
    assert sandbox.matrix_calls() == ["--deep-verify --cell plain"]
    assert _result_lines(result.stdout, "DEEP-VERIFY-PARTIAL") == [
        "DEEP-VERIFY-PARTIAL matrix: only plain ran (--cell)",
        _NOT_AUTHORIZED,
    ]
    assert sandbox.lane_calls() == []
