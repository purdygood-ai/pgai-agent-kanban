"""Tests of scripts/run-integration-tests.sh, run in a small checkout with stand-ins for its lints and its suite."""

from __future__ import annotations

import json
import os
import socket
import time
from pathlib import Path

import pytest

from tests.fixtures.deadline_wait import wait_until
from tests.fixtures.runner_checkout import (
    CertifiedCheckout,
    RunnerCheckout,
    build_certified_checkout,
    build_runner_checkout,
    sample_test,
)
from tests.fixtures.scrubbed_subprocess_env import WAKE_TUNABLE_ENV_NAMES

TEAM = Path(__file__).resolve().parents[3]
FATAL_GATES = ("check_breakage_class.py", "lint_container_engine_free.py")


@pytest.fixture
def checkout(tmp_path: Path) -> RunnerCheckout:
    """A checkout with no sample test yet."""
    return build_runner_checkout(tmp_path / "c", tmp_path / "c/repo", "integration")


# --- the evidence of an earlier run ---

INTEGRATION_EVIDENCE = (
    "lint/findings-integration.json",
    "lint/findings-integration.json.runid",
    "lint/style_integration.json",
    "lint/durations-integration.json",
    "lint/durations-files-integration.json",
    "coverage/integration.json",
    "coverage/integration-data/.coverage.host.1",
)
UNIT_EVIDENCE = tuple(name.replace("integration", "unit") for name in INTEGRATION_EVIDENCE)


def _leave_evidence(checkout: RunnerCheckout) -> None:
    for name in (*INTEGRATION_EVIDENCE, *UNIT_EVIDENCE):
        path = checkout.live_temp / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("old", encoding="utf-8")


def _old_evidence(checkout: RunnerCheckout) -> set[str]:
    """The evidence files that still say what the earlier run wrote."""
    names = (*INTEGRATION_EVIDENCE, *UNIT_EVIDENCE)
    paths = {name: checkout.live_temp / name for name in names}
    return {name for name, path in paths.items() if path.exists() and path.read_text(encoding="utf-8") == "old"}


@pytest.mark.rule("TEST-04")
@pytest.mark.parametrize(
    ("env", "exit_code"),
    [
        pytest.param({"SUITE": "exit 0"}, 0, id="whole-run"),
        pytest.param({"GATE_FAILS": FATAL_GATES[0]}, 1, id="stopped-at-its-first-gate"),
    ],
)
def test_a_certification_run_first_removes_the_evidence_of_the_last_integration_run(checkout, env, exit_code):
    _leave_evidence(checkout)
    assert checkout.run(**env).returncode == exit_code
    assert _old_evidence(checkout) == set(UNIT_EVIDENCE)


@pytest.mark.rule("TEST-04")
@pytest.mark.parametrize("kind", ["--files", "--count"])
def test_a_run_that_certifies_nothing_removes_no_evidence(checkout, kind):
    _leave_evidence(checkout)
    args = [kind, checkout.sample("a", sample_test("a"))] if kind == "--files" else [kind]
    assert checkout.run(*args, SUITE='echo "1 test collected"').returncode == 0
    assert _old_evidence(checkout) == {*INTEGRATION_EVIDENCE, *UNIT_EVIDENCE}


# --- what a run leaves behind, on each way it can end ---

OWN_TEMP_FILES = (
    "pytest/integration-*",
    "tmp_cleanliness_snapshot.*",
    "listener_presuite_snapshot.*",
    "sentinel_presuite_snapshot.*",
)
# The stand-in suite notes the run's own temp files, by pattern, while it runs.
_NOTE_TEMP_FILES = "".join(
    f'compgen -G "$LIVE_TEMP/{pattern}" >/dev/null && echo "{pattern}" >> "$SAMPLE_OUT/during"\n'
    for pattern in OWN_TEMP_FILES
)
# The runner is hung up while its suite runs; the suite then waits on a pipe nobody writes to.
_HANG_UP = 'mkfifo "$SAMPLE_OUT/hold"\nkill -HUP "$PPID"\nread -r _ <> "$SAMPLE_OUT/hold"\n'


@pytest.mark.rule("TEST-10")
@pytest.mark.parametrize(
    ("args", "env", "exit_code"),
    [
        pytest.param([], {"SUITE": "exit 0"}, 0, id="green"),
        pytest.param([], {"SUITE": "exit 1"}, 1, id="red"),
        pytest.param(["--files", "tests/integration/test_a.py"], {"SUITE": "exit 1"}, 1, id="named-files"),
        pytest.param([], {"SUITE": _HANG_UP}, 129, id="stopped-while-pytest-runs"),
        pytest.param([], {"GATE_FAILS": FATAL_GATES[1]}, 1, id="stopped-by-a-fatal-gate"),
        pytest.param(["--pre-merge", "--base", "no-such-ref"], {}, 2, id="pre-merge-that-cannot-start"),
    ],
)
def test_every_exit_removes_the_runs_own_temp_files_and_a_dead_runs_tmux_socket(
    checkout, process_holder, short_tmux_tmpdir, args, env, exit_code
):
    checkout.sample("a", sample_test("a"))
    sockets = short_tmux_tmpdir / f"tmux-{os.getuid()}"
    sockets.mkdir(mode=0o700)
    stale = sockets / f"pgai-test-{process_holder.dead_pid()}-ab12"
    with socket.socket(socket.AF_UNIX) as closed:
        closed.bind(str(stale))
    os.utime(stale, (time.time() - 3600,) * 2)
    if "SUITE" in env:
        env = {"SUITE": _NOTE_TEMP_FILES + env["SUITE"]}

    done = checkout.run(*args, TMUX_TMPDIR=str(short_tmux_tmpdir), **env)

    assert done.returncode == exit_code, done.stderr
    if "SUITE" in env:
        assert (checkout.out / "during").read_text(encoding="utf-8").splitlines() == list(OWN_TEMP_FILES)
    assert [path for pattern in OWN_TEMP_FILES for path in checkout.live_temp.glob(pattern)] == []
    assert not stale.exists()


@pytest.mark.rule("TEST-10")
@pytest.mark.parametrize(
    ("suite", "exit_code"),
    [
        pytest.param("exit 0", 0, id="green"),
        pytest.param("exit 1", 1, id="red"),
        pytest.param("exit 5", 5, id="no-test-collected"),
        pytest.param(_HANG_UP, 129, id="stopped-while-pytest-runs"),
    ],
)
def test_a_live_halt_file_the_suite_left_is_a_finding_whatever_the_exit_code(checkout, suite, exit_code):
    done = checkout.run(SUITE=f'touch "$LIVE_ROOT/HALT"\n{suite}')
    assert (checkout.root / "HALT").exists()
    found = [finding["path"] for finding in checkout.findings if finding.get("kind") == "sentinel-added"]
    assert (done.returncode, found) == (exit_code, [str(checkout.root / "HALT")])


# A shell loop the suite starts from a script in the run's pytest basetemp and leaves behind; it ends by
# itself once the test's pipe is gone.
_LEAVES_A_LOOP = """
basetemp="${PYTEST_ADDOPTS##*--basetemp=}"
basetemp="${basetemp%% *}"
mkfifo "$SAMPLE_OUT/idle"
echo 'while [[ -p "$1" ]]; do read -r -t 0.2 _ <> "$1"; done' > "$basetemp/loop.sh"
bash "$basetemp/loop.sh" "$SAMPLE_OUT/idle" >/dev/null 2>&1 &
echo $! > "$SAMPLE_OUT/loop"
"""


@pytest.mark.rule("TEST-10")
def test_a_shell_loop_a_test_started_does_not_outlive_its_run(checkout):
    done = checkout.run("--files", checkout.sample("a", sample_test("a")), SUITE=_LEAVES_A_LOOP)
    pid = (checkout.out / "loop").read_text(encoding="utf-8").strip()
    loop = Path("/proc", pid)
    try:
        wait_until(lambda: not loop.exists(), limit=1, what="the end of the loop")
    finally:
        (checkout.out / "idle").unlink()
    assert done.returncode == 0
    ended = [line for line in done.stdout.splitlines() if "left_process_stop: ended" in line]
    assert len(ended) == 1 and f"pid={pid} " in ended[0] and "/loop.sh" in ended[0]


# --- the gates before pytest ---


@pytest.mark.rule("TEST-03")
@pytest.mark.parametrize("gate", FATAL_GATES)
def test_a_failed_fatal_gate_stops_the_run_before_pytest(checkout, gate):
    done = checkout.run(GATE_FAILS=gate, SUITE="exit 0")
    assert done.returncode == 1
    assert gate in checkout.gates_run
    assert checkout.suite_calls == []


@pytest.mark.rule("TEST-03")
def test_every_other_failed_lint_is_a_finding_and_the_run_goes_on(checkout):
    done = checkout.run(GATE_FAILS=f"!({'|'.join(FATAL_GATES)})", SUITE="exit 0")
    assert done.returncode == 0
    assert len(checkout.suite_calls) == 1
    others = [name for name in checkout.gates_run if name not in FATAL_GATES]
    recorded = [json.dumps(finding) for finding in checkout.findings]
    assert "lint_hygiene.py" in others
    assert [name for name in others if not any(f"{name} failed" in text for text in recorded)] == []


@pytest.mark.rule("LINT-01")
def test_what_each_lint_writes_to_its_own_findings_file_is_in_the_findings_of_a_green_run(checkout):
    done = checkout.run(GATE_FINDS="*", SUITE="exit 0")
    assert done.returncode == 0, done.stderr
    wrote = [args for _, args in checkout.shims.calls if "--findings-file" in args]
    assert len(wrote) > 1
    assert checkout.findings.count({}) == len(wrote)  # each stand-in writes one empty finding


@pytest.mark.rule("LINT-01")
@pytest.mark.parametrize(
    ("finds", "exit_code"),
    [
        pytest.param("lint_test_anti_patterns.py", 1, id="anti-pattern"),
        pytest.param("lint_skip_bug_gate.sh", 1, id="skip-without-a-bug"),
        pytest.param("!(lint_test_anti_patterns.py|lint_skip_bug_gate.sh)", 0, id="any-other-lint"),
    ],
)
def test_a_files_run_fails_on_a_finding_of_a_per_file_lint_and_of_no_other(checkout, finds, exit_code):
    done = checkout.run("--files", checkout.sample("a", sample_test("a")), GATE_FINDS=finds, SUITE="exit 0")
    assert done.returncode == exit_code, done.stderr
    assert len(checkout.suite_calls) == 1


# --- what the suite inherits ---


@pytest.mark.rule("CFG-03")
def test_the_tests_of_a_run_started_in_a_wake_inherit_none_of_the_wakes_settings(checkout):
    # The stop file a wake exports is its own root's, which the shared prelude checks against the root.
    wake_exports = dict.fromkeys(WAKE_TUNABLE_ENV_NAMES, "7") | {
        "STOP_FILE": str(checkout.root / "STOP"),
        "STOP_FILE_SOURCE": "default",
    }
    name = checkout.sample("a", sample_test("a"))
    assert checkout.run("--files", name, SUITE='compgen -e > "$SAMPLE_OUT/exported"', **wake_exports).returncode == 0
    exported = (checkout.out / "exported").read_text(encoding="utf-8").split()
    assert "SAMPLE_OUT" in exported
    assert set(exported) & set(wake_exports) == set()


# --- reusing a green result ---


@pytest.fixture(scope="module")
def _certified(throwaway_repo_template, tmp_path_factory) -> CertifiedCheckout:
    return build_certified_checkout(throwaway_repo_template, tmp_path_factory.mktemp("certified"), "integration")


@pytest.fixture
def certified(_certified) -> CertifiedCheckout:
    """A checkout after one green run, with nothing a test before this one added."""
    _certified.restore()
    return _certified


@pytest.mark.rule("TEST-07")
@pytest.mark.parametrize(
    ("another_commit", "started"),
    [pytest.param(False, 0, id="same-commit"), pytest.param(True, 1, id="another-commit")],
)
def test_pytest_starts_only_when_no_green_run_can_be_reused(certified, another_commit, started):
    if another_commit:
        certified.repo.commit("next.txt", "next\n")
    before = len(certified.checkout.suite_calls)
    assert certified.checkout.run("--reuse-if-green", SUITE="exit 0").returncode == 0
    assert len(certified.checkout.suite_calls) - before == started


@pytest.mark.rule("TEST-07")
def test_a_red_run_enters_the_ledger_as_red_so_no_later_run_reuses_it(certified):
    assert certified.checkout.run(SUITE="exit 1").returncode == 1
    records = certified.ledger.read_text(encoding="utf-8").splitlines()
    assert [json.loads(record)["exit"] for record in records] == [0, 1]


@pytest.mark.rule("TEST-07")
def test_a_green_run_without_the_slow_tier_is_not_reused_for_a_full_one(certified):
    before = len(certified.checkout.suite_calls)
    assert certified.checkout.run("--full", "--reuse-if-green", SUITE="exit 0").returncode == 0
    assert len(certified.checkout.suite_calls) == before + 1


# --- the slow tier ---


@pytest.fixture
def tiers(checkout) -> RunnerCheckout:
    """A checkout whose suite is one plain test, two slow ones and one that is slow and quarantined.

    Its conftest is the real one, which counts the tests a run leaves out.
    """
    for name in ("__init__.py", "conftest.py", "fixtures"):
        (checkout.repo / "team/tests" / name).symlink_to(TEAM / "tests" / name)
    slow, quarantined = "@pytest.mark.slow", '@pytest.mark.quarantine(reason="order")'
    checkout.sample("a", sample_test("plain"), sample_test("slow", mark=slow))
    checkout.sample("b", sample_test("slower", mark=slow), sample_test("flaky", mark=f"{slow}\n{quarantined}"))
    return checkout


@pytest.mark.rule("TEST-21")
@pytest.mark.parametrize(
    ("flags", "ran", "left_out"),
    [
        pytest.param([], {"plain"}, "2\n", id="default"),
        pytest.param(["--full"], {"plain", "slow", "slower"}, "0\n", id="full"),
    ],
)
def test_the_slow_tier_runs_only_with_full_and_the_number_left_out_is_written(tiers, flags, ran, left_out):
    count_file = tiers.base / "left-out"
    assert tiers.run(*flags, PGAI_SLOW_TIER_DESELECTED_FILE=str(count_file)).returncode == 0
    assert tiers.ran == ran
    assert count_file.read_text(encoding="utf-8") == left_out


@pytest.mark.rule("TEST-21")
@pytest.mark.parametrize(("flags", "count"), [([], "1\n"), (["--full"], "3\n")], ids=["default", "full"])
def test_count_prints_the_number_of_selected_tests_and_runs_none(tiers, flags, count):
    done = tiers.run("--count", *flags)
    assert (done.returncode, done.stdout) == (0, count)
    assert tiers.ran == set()


# --- the dev tree ---


@pytest.mark.rule("GIT-02")
@pytest.mark.parametrize("source", ["kanban.cfg", "PGAI_DEV_TREE_PATH"])
def test_a_missing_dev_tree_is_refused_naming_where_the_value_came_from(checkout, source):
    missing = str(checkout.base / "gone")
    if source == "kanban.cfg":
        done = checkout.run(testing=f"workers = 1\n[paths]\ndev_tree_path = {missing}", SUITE="exit 0")
    else:
        done = checkout.run(SUITE="exit 0", PGAI_DEV_TREE_PATH=missing)
    assert done.returncode == 1
    assert checkout.suite_calls == []
    refusal = done.stderr.splitlines()[0]
    assert missing in refusal
    assert source in refusal


@pytest.mark.rule("CFG-03", "GIT-02")
def test_an_exported_dev_tree_path_wins_over_the_one_in_the_kanban_config(checkout):
    setting = f"workers = 1\n[paths]\ndev_tree_path = {checkout.base / 'gone'}"
    name = checkout.sample("a", sample_test("a"))
    done = checkout.run("--files", name, testing=setting, SUITE="exit 0", PGAI_DEV_TREE_PATH=str(checkout.repo))
    assert done.returncode == 0, done.stderr
    assert len(checkout.suite_calls) == 1
