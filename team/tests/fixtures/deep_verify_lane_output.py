"""
deep_verify_lane_output.py
==========================
Captured run-cold-build-tests.sh output fixtures for the deep-verify
classifier, bug filer and deep-verify.sh tests.

Each constant is the combined stdout+stderr shape the cold lane prints:
pytest's progress lines, its FAILURES block, its short test summary and
final counts, then the lane's own closing narration.

The lane runs pytest with --capture=no (COLD_LANE_PYTEST_ARGS in
team/scripts/lib/cold_lane_pytest_args.sh), so whatever a test prints
appears inline among the progress characters, whatever the test's outcome,
and pytest prints no percentage column. The ENGINE_UNAVAILABLE_* fixtures
for runs that collect tests follow that layout;
tests/unit/test_cold_lane_output_evidence.py checks the lines the
classifier reads from them against real pytest output. The other fixtures
carry pytest's progress characters, failure and summary lines only, not
the lines passing tests print.
"""

from __future__ import annotations

NON_BUILD_TEST_FILE = "tests/cold/test_strangers_path_check_harness.py"
NON_BUILD_TEST_ID = "test_seeded_break_in_install_step_fails_and_cites_doc_and_line"
NON_BUILD_TEST_NODEID = f"{NON_BUILD_TEST_FILE}::{NON_BUILD_TEST_ID}"

_SESSION_HEADER = """\
Running cold-build lane in /repo/team/tests/cold/
============================= test session starts ==============================
platform linux -- Python 3.9.21, pytest-8.4.2, pluggy-1.6.0
rootdir: /repo/team
configfile: pyproject.toml
collected 104 items

"""

_LANE_FAILED_TRAILER = """\
Cold-build lane wall-clock runtime: 813s
Cold-build lane FAILED (exit code: 1)
Next diagnostic step: scroll up to the pytest output directly above —
its short-test-summary 'FAILED <file>::<test>' lines, and the
'[cold-build] BUILD STDOUT/STDERR' blocks above them, name the specific
flavor, engine, and failing Dockerfile step. There is no command that
fixes a real Dockerfile defect.
"""

# Exit 1: every image-build test passed (debian and rocky9, docker and
# podman) and one non-build cold test failed.
NON_BUILD_TEST_FAILURE_OUTPUT = (
    _SESSION_HEADER + "tests/cold/test_container_shell_launcher.py ........                    [  7%]\n"
    "tests/cold/test_dashboard_operator_window.py ........                   [ 15%]\n"
    "tests/cold/test_dashboard_smoke_container.py ....                       [ 19%]\n"
    "tests/cold/test_docker_build_fixture.py ..                              [ 21%]\n"
    "tests/cold/test_docker_cold_build.py .................................. [ 53%]\n"
    "............................................                            [ 98%]\n"
    f"{NON_BUILD_TEST_FILE} F.                      [100%]\n"
    "\n"
    "=================================== FAILURES ===================================\n"
    f"_______ {NON_BUILD_TEST_ID} _______\n"
    "\n"
    "E       AssertionError: expected exit 1 with a broken Step 5 command; got 0.\n"
    "E       stdout:\n"
    "E       strangers-path-check: no container image selected -- nothing was built\n"
    "\n"
    f"{NON_BUILD_TEST_FILE}:132: AssertionError\n"
    "=========================== short test summary info ============================\n"
    f"FAILED {NON_BUILD_TEST_NODEID} - AssertionError: expected exit 1 with a brok...\n"
    "======================== 1 failed, 103 passed in 812.34s =======================\n" + _LANE_FAILED_TRAILER
)

# Exit 1: a real Dockerfile failure (structured engine/flavor/step line in
# the build test's failure) alongside the same non-build test failure.
DOCKERFILE_FAILURE_WITH_NON_BUILD_FAILURE_OUTPUT = (
    _SESSION_HEADER + "tests/cold/test_docker_cold_build.py ....F............................ [ 53%]\n"
    f"{NON_BUILD_TEST_FILE} F.                      [100%]\n"
    "\n"
    "=================================== FAILURES ===================================\n"
    "_______ test_image_builds_without_error[docker-debian] _______\n"
    "E       Failed: docker build of docker/debian/Dockerfile failed (exit 1) at "
    "step: RUN apt-get install -y tmux; base-image reachability was confirmed for "
    "every FROM in this Dockerfile before the build started, so this is a "
    "Dockerfile defect, not an environmental gap — see build output above\n"
    "=========================== short test summary info ============================\n"
    "FAILED tests/cold/test_docker_cold_build.py::test_image_builds_without_error[docker-debian]"
    " - Failed: docker build of docker/debian/Dockerfile failed (exit 1) at step: RUN...\n"
    f"FAILED {NON_BUILD_TEST_NODEID} - AssertionError: expected exit 1 with a brok...\n"
    "======================== 2 failed, 102 passed in 790.02s =======================\n" + _LANE_FAILED_TRAILER
)

# Exit 1: an image-build test failed without the structured step line.
BUILD_TEST_FAILURE_WITHOUT_STEP_OUTPUT = (
    _SESSION_HEADER + "tests/cold/test_docker_cold_build.py ......F.......................... [ 53%]\n"
    "\n"
    "=========================== short test summary info ============================\n"
    "FAILED tests/cold/test_docker_cold_build.py::test_tmux_version_meets_floor_in_built_image[podman-rocky9]"
    " - AssertionError: tmux 3.1 is below the floor 3.2\n"
    "======================== 1 failed, 103 passed in 801.10s =======================\n" + _LANE_FAILED_TRAILER
)

# Exit 0: no engine on the host, so no (engine, flavor) pair was collected,
# pytest exited 5, and the lane printed its all-skipped narration.
ENGINE_UNAVAILABLE_ALL_SKIPPED_OUTPUT = (
    _SESSION_HEADER.replace("collected 104 items", "collected 0 items")
    + "[cold-build] SKIP — engine 'docker' is not available on this host "
    "(binary not on PATH); every docker pair is skipped\n"
    "[cold-build] SKIP — engine 'podman' is not available on this host "
    "(binary not on PATH); every podman pair is skipped\n"
    "============================ no tests ran in 0.31s =============================\n"
    "Cold-build lane wall-clock runtime: 4s\n"
    "Cold-build lane: all (engine, flavor) pairs skipped (see narration above) — exit 0\n"
)

# Engine-less runs in which the lane collects every module under
# tests/cold/: the image-build tests narrate-skip every (engine, flavor)
# pair, while the engine-free cold modules still run. pytest does not exit
# 5, so the lane prints no all-skipped marker and no pair prints
# "Image built successfully". Each narration line sits on its own line
# among the progress characters, as pytest prints it with capture off.
ENGINE_UNAVAILABLE_FAILING_TEST_FILE = "tests/cold/test_dashboard_operator_window.py"
ENGINE_UNAVAILABLE_FAILING_TEST_ID = "test_create_sh_exists"
ENGINE_UNAVAILABLE_FAILING_TEST_NODEID = f"{ENGINE_UNAVAILABLE_FAILING_TEST_FILE}::{ENGINE_UNAVAILABLE_FAILING_TEST_ID}"
ENGINE_UNAVAILABLE_SKIP_REASON = (
    "docker binary not found or docker unreachable; cold-build lane requires "
    "a working docker installation to exercise the debian flavor under docker"
)


def _engine_unavailable_progress(operator_window_progress: str) -> str:
    """Progress lines and skip narration for an engine-less run;
    *operator_window_progress* is the dashboard-operator-window module's
    result characters (its first test is the one the failing shape fails).

    The image-build module's module-scoped (engine, flavor) fixture
    narrates once per pair and skips that pair's three tests; its
    engine-free tests pass and print nothing."""
    pair_narration = "".join(
        f"\n[cold-build] SKIP — {engine} binary not found or {engine} unreachable; "
        f"cold-build lane requires a working {engine} installation to exercise "
        f"the {flavor} flavor under {engine}\nsss"
        for engine in ("docker", "podman")
        for flavor in ("debian", "rocky9")
    )
    smoke_narration = (
        "\n[dashboard-smoke-fixture] SKIP — docker binary not found on PATH; " "this test requires docker\ns"
    )
    return (
        _SESSION_HEADER.replace("collected 104 items", "collected 40 items")
        + "tests/cold/test_container_shell_launcher.py sss\n"
        f"{ENGINE_UNAVAILABLE_FAILING_TEST_FILE} {operator_window_progress}\n"
        "tests/cold/test_dashboard_smoke_container.py "
        + smoke_narration * 2
        + "\ntests/cold/test_docker_build_fixture.py ..\n"
        "tests/cold/test_docker_cold_build.py .........."
        + pair_narration
        + "\ntests/cold/test_strangers_path_check_harness.py ...\n"
        "\n"
    )


# Exit 1: every pair narrate-skipped, nothing built, and one engine-free
# cold test failed.
ENGINE_UNAVAILABLE_NON_BUILD_FAILURE_OUTPUT = (
    _engine_unavailable_progress("F.......")
    + "=================================== FAILURES ===================================\n"
    f"_______ {ENGINE_UNAVAILABLE_FAILING_TEST_ID} _______\n"
    "\n"
    "E       AssertionError: team/scripts/dashboard/create.sh not found at "
    "/repo/team/scripts/dashboard/create.sh; this file must be committed to the "
    "repository\n"
    "\n"
    f"{ENGINE_UNAVAILABLE_FAILING_TEST_FILE}:438: AssertionError\n"
    "=========================== short test summary info ============================\n"
    f"FAILED {ENGINE_UNAVAILABLE_FAILING_TEST_NODEID} - ...\n"
    "================== 1 failed, 22 passed, 17 skipped in 3.10s ===================\n"
    + _LANE_FAILED_TRAILER.replace("813s", "4s")
)

def _closing_line(skipped: int) -> str:
    """The lane's last line on a pytest exit of 0 with at least one pair built and *skipped* pairs skipped."""
    if skipped:
        return f"Cold-build lane PARTIAL: {skipped} (engine, flavor) pair(s) skipped (see narration above) — exit 0\n"
    return "Cold-build lane PASSED\n"


# Exit 0: every pair narrate-skipped, nothing built, and every engine-free
# cold test passed.
ENGINE_UNAVAILABLE_OTHER_TESTS_PASSED_OUTPUT = (
    _engine_unavailable_progress("........")
    + "======================= 23 passed, 17 skipped in 3.10s ========================\n"
    "Cold-build lane wall-clock runtime: 4s\n"
    "Cold-build lane: all (engine, flavor) pairs skipped (see narration above) — exit 0\n"
)

# Exit 0: every (engine, flavor) pair built and every other cold test passed.
ALL_PAIRS_BUILT_PAIRS = ("docker/debian", "podman/debian", "docker/rocky9", "podman/rocky9")
ALL_PAIRS_BUILT_OUTPUT = (
    _SESSION_HEADER
    + "tests/cold/test_docker_cold_build.py "
    + "".join(
        f"\n[cold-build] [{pair.split('/')[0]}] [{pair.split('/')[1]}] Image built successfully: "
        f"pgai-kanban-cold:{pair.replace('/', '-')}\n..."
        for pair in ALL_PAIRS_BUILT_PAIRS
    )
    + "\n======================== 104 passed in 790.40s =========================\n"
    "Cold-build lane wall-clock runtime: 791s\n"
    "Cold-build lane PASSED\n"
)

# Exit 1: rocky9 failed to build under podman (the structured step line in
# the build test's failure); every other pair built and no other test failed.
ONE_PAIR_FAILED_ENGINE = "podman"
ONE_PAIR_FAILED_FLAVOR = "rocky9"
ONE_PAIR_FAILED_STEP = "RUN dnf install -y tmux"
ONE_PAIR_FAILED_OUTPUT = (
    _SESSION_HEADER + "tests/cold/test_docker_cold_build.py "
    "\n[cold-build] [docker] [debian] Image built successfully: pgai-kanban-cold:docker-debian\n..."
    "\n[cold-build] [podman] [debian] Image built successfully: pgai-kanban-cold:podman-debian\n..."
    "\n[cold-build] [docker] [rocky9] Image built successfully: pgai-kanban-cold:docker-rocky9\n..."
    "\n[cold-build] [podman] [rocky9] Building (--no-cache --pull) from /repo/docker/rocky9/Dockerfile ...\nFEE\n"
    "=================================== FAILURES ===================================\n"
    "_______ test_image_builds_without_error[podman-rocky9] _______\n"
    f"E       Failed: podman build of docker/rocky9/Dockerfile failed (exit 1) at step: {ONE_PAIR_FAILED_STEP}; "
    "base-image reachability was confirmed for every FROM in this Dockerfile before the build started, so "
    "this is a Dockerfile defect, not an environmental gap — see build output above\n"
    "=========================== short test summary info ============================\n"
    "FAILED tests/cold/test_docker_cold_build.py::test_image_builds_without_error[podman-rocky9]"
    " - Failed: podman build of docker/rocky9/Dockerfile failed (exit 1) at step: RUN...\n"
    "ERROR tests/cold/test_docker_cold_build.py::test_tmux_version_meets_floor_in_built_image[podman-rocky9]"
    " - Failed: podman build of docker/rocky9/Dockerfile failed (exit 1) at step: RUN...\n"
    "ERROR tests/cold/test_docker_cold_build.py::test_entrypoint_present_in_built_image[podman-rocky9]"
    " - Failed: podman build of docker/rocky9/Dockerfile failed (exit 1) at step: RUN...\n"
    "=================== 1 failed, 101 passed, 2 errors in 802.66s ==================\n" + _LANE_FAILED_TRAILER
)

# Exit 0: docker/debian built; rocky9's base-image registry was unreachable
# under docker, so that pair narrate-skipped; every other cold test passed.
REGISTRY_UNREACHABLE_SKIP_REASON = (
    "rocky9 base-image reachability probe failed under docker: `docker pull rockylinux:9` did not "
    "succeed (Error response from daemon: Get \"https://registry-1.docker.io/v2/\": dial tcp: lookup "
    "registry-1.docker.io: no such host); treating this as an environmental network gap rather than a "
    "Dockerfile defect"
)
REGISTRY_UNREACHABLE_OUTPUT = (
    _SESSION_HEADER.replace("collected 104 items", "collected 52 items")
    + "tests/cold/test_docker_cold_build.py "
    "\n[cold-build] [docker] [debian] Image built successfully: pgai-kanban-cold:docker-debian\n..."
    f"\n[cold-build] SKIP — {REGISTRY_UNREACHABLE_SKIP_REASON}\nsss\n"
    "================== 49 passed, 3 skipped in 402.17s ===================\n"
    "Cold-build lane wall-clock runtime: 403s\n"
    + _closing_line(1)
)

# The cold-build module's own check that an unreachable base image skips
# (test_unreachable_base_image_skips_naming_the_probe, flavor
# "synthetic-unreachable-base"), run once under docker and once under
# podman. It captures its narrated "[cold-build] SKIP" line, so all it
# leaves in the lane's output is one passing progress character per engine;
# tests/unit/test_cold_lane_output_evidence.py checks that on real pytest
# output from the real test's source.
SELF_TEST_UNREACHABLE_BASE_PROGRESS = ".."


def _declared_pairs_with_self_test(built_pairs: tuple, skip_reasons: tuple, passed: int, skipped: int) -> str:
    """Lane output for a run in which every pair in *built_pairs* built, a
    declared pair was narrate-skipped for each of *skip_reasons*, and the
    unreachable-base self-test ran under both engines; exit 0."""
    built = "".join(
        f"\n[cold-build] [{pair.split('/')[0]}] [{pair.split('/')[1]}] Image built successfully: "
        f"pgai-kanban-cold:{pair.replace('/', '-')}\n..."
        for pair in built_pairs
    )
    skips = "".join(f"\n[cold-build] SKIP — {reason}\nsss" for reason in skip_reasons)
    counts = f"{passed} passed" + (f", {skipped} skipped" if skipped else "")
    return (
        _SESSION_HEADER
        + "tests/cold/test_docker_cold_build.py "
        + built
        + skips
        + "\n"
        + SELF_TEST_UNREACHABLE_BASE_PROGRESS
        + f"\n======================== {counts} in 795.12s =========================\n"
        "Cold-build lane wall-clock runtime: 796s\n" + _closing_line(len(skip_reasons))
    )


# Exit 0: every declared (engine, flavor) pair built, and the
# unreachable-base self-test passed under docker and podman.
ALL_PAIRS_BUILT_WITH_SELF_TEST_OUTPUT = _declared_pairs_with_self_test(ALL_PAIRS_BUILT_PAIRS, (), 104, 0)

# Exit 0: the same run, except rocky9's base-image registry was unreachable
# under docker, so that declared pair narrate-skipped.
ONE_DECLARED_PAIR_SKIPPED_WITH_SELF_TEST_OUTPUT = _declared_pairs_with_self_test(
    tuple(pair for pair in ALL_PAIRS_BUILT_PAIRS if pair != "docker/rocky9"),
    (REGISTRY_UNREACHABLE_SKIP_REASON,),
    101,
    3,
)
