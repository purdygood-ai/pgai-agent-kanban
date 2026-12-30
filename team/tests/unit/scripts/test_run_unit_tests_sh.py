"""Tests of scripts/run-unit-tests.sh, run in a small checkout with stand-ins for its lints."""

from __future__ import annotations

import json
import os
import shlex
import socket
import time
from pathlib import Path

import pytest

from tests.fixtures.deadline_wait import wait_until
from tests.fixtures.runner_checkout import (
    RUNNER_PYTHON,
    CertifiedCheckout,
    RunnerCheckout,
    build_certified_checkout,
    build_runner_checkout,
    sample_test,
)
from tests.fixtures.scrubbed_subprocess_env import WAKE_TUNABLE_ENV_NAMES
from tests.unit.shell_harness import BashResult

FATAL_GATES = (
    "check_breakage_class.py",
    "lint_dockerfile_static.py",
    "lint_container_engine_free.py",
    "lint_api_parity.py",
)
EVERY_OTHER_LINT = f"!({'|'.join(FATAL_GATES)})"


@pytest.fixture
def checkout(tmp_path: Path) -> RunnerCheckout:
    """A checkout with no sample test yet."""
    return build_runner_checkout(tmp_path / "c", tmp_path / "c/repo", "unit")


def _reported_live_entries(done: BashResult) -> set[Path]:
    lines = (done.stdout + done.stderr).splitlines()
    named = [line.removeprefix("[pgai-live-temp]").strip() for line in lines if line.startswith("[pgai-live-temp]")]
    return {Path(text) for text in named if text.startswith("/")}


# Notes the temp root it runs with and its own folder.
_NOTES_ITS_FOLDERS = """
def test_a(tmp_path):
    (OUT / "folders").write_text(f"{os.environ['PGAI_AGENT_KANBAN_TEMP_DIR']}\\n{tmp_path}")
    BODY
"""


@pytest.mark.rule("TEST-02", "TEST-10")
@pytest.mark.parametrize(
    ("body", "exit_code", "kept"),
    [pytest.param("pass", 0, False, id="green"), pytest.param("assert 0", 1, True, id="red")],
)
def test_the_runs_scratch_root_goes_after_a_green_run_and_stays_after_a_red_one(checkout, body, exit_code, kept):
    name = checkout.sample("a", _NOTES_ITS_FOLDERS.replace("BODY", body))
    assert checkout.run("--files", name).returncode == exit_code
    noted = (checkout.out / "folders").read_text(encoding="utf-8").splitlines()
    scratch, own_folder = (Path(line) for line in noted)
    assert scratch != checkout.live_temp
    assert scratch.is_relative_to(checkout.live_temp)
    assert own_folder.is_relative_to(scratch)
    assert (scratch.is_dir(), own_folder.is_dir()) == (kept, kept)


@pytest.mark.rule("TEST-02")
@pytest.mark.parametrize(("exit_code", "kept"), [(0, False), (1, True)], ids=["green", "red"])
@pytest.mark.parametrize("kind", ["full", "pre-merge"])
def test_a_full_or_a_pre_merge_run_has_a_scratch_root_that_only_a_red_one_keeps(checkout, kind, exit_code, kept):
    suite = f'echo "$PGAI_AGENT_KANBAN_TEMP_DIR" > "$SAMPLE_OUT/root"; exit {exit_code}'
    done = checkout.run(SUITE=suite) if kind == "full" else _run_pre_merge(checkout, suite)
    assert done.returncode == exit_code
    scratch = Path((checkout.out / "root").read_text(encoding="utf-8").strip())
    assert scratch != checkout.live_temp
    assert scratch.is_relative_to(checkout.live_temp)
    assert scratch.is_dir() is kept


@pytest.mark.rule("TEST-02")
def test_a_fixture_root_that_names_the_default_temp_root_resolves_under_the_scratch_root(checkout):
    # Asked of both resolvers without creating anything: a wrong answer must not touch the default root.
    body = """
@pytest.mark.parametrize("paths", ["", "[paths]\\ntmp_root = /tmp\\n"])
def test_resolve(tmp_path, paths):
    from pgai_agent_kanban.lib.temp_root import resolve_temp_root
    (tmp_path / "kanban.cfg").write_text(paths)
    ask = f'source scripts/lib/temp.sh && pgai_configured_temp_root "{tmp_path}/kanban.cfg"'
    answers = [subprocess.run(["bash", "-c", ask], capture_output=True, text=True).stdout.strip()]
    answers.append(resolve_temp_root(tmp_path, honour_override=False))
    with (OUT / "answers").open("a") as out:
        out.write("\\n".join([os.environ["PGAI_AGENT_KANBAN_TEMP_DIR"], *answers]) + "\\n")
"""
    assert checkout.run("--files", checkout.sample("a", body)).returncode == 0
    lines = (checkout.out / "answers").read_text(encoding="utf-8").splitlines()
    assert len(lines) == 6
    for scratch, from_bash, from_python in (lines[:3], lines[3:]):
        assert from_bash == from_python
        assert Path(from_bash).is_relative_to(scratch)


# What the stand-in suite adds to the live temp root: two names a wake or an agent makes, a registered project, two strays.
_WRITES_LIVE_TEMP = 'mkdir -p "$LIVE_TEMP"/{claude-1f2e,sandbox-Ab12Cd,stray,projects/project-a,projects/leftover}'


@pytest.mark.rule("TEST-02", "TEST-06")
@pytest.mark.parametrize(
    ("setting", "exit_code", "reported"),
    [
        pytest.param("", 0, True, id="not-set"),
        pytest.param("live_temp_check = fail", 1, True, id="fail"),
        pytest.param("live_temp_check = off", 0, False, id="off"),
        pytest.param("live_temp_check = strict", 0, True, id="invalid-reads-as-warn"),
    ],
)
def test_a_new_live_temp_entry_is_reported_by_path_and_fails_the_run_only_when_told_to(
    checkout, setting, exit_code, reported
):
    (checkout.base / "root/projects.cfg").write_text(
        "[project:project-a]\npriority=1\nenabled=true\n", encoding="utf-8"
    )
    done = checkout.run("--files", checkout.sample("a", sample_test("a")), testing=setting, SUITE=_WRITES_LIVE_TEMP)
    assert done.returncode == exit_code
    strays = {checkout.live_temp / "stray", checkout.live_temp / "projects/leftover"}
    assert _reported_live_entries(done) == (strays if reported else set())


@pytest.mark.rule("TEST-03", "TEST-06")
@pytest.mark.parametrize("gate", FATAL_GATES)
def test_a_failed_fatal_gate_stops_the_run_before_pytest(checkout, gate):
    done = checkout.run("--files", checkout.sample("a", sample_test("a")), GATE_FAILS=gate, SUITE="exit 0")
    assert done.returncode == 1
    assert gate in checkout.gates_run
    assert checkout.suite_calls == []


# The stand-in suite of the full run: it writes the live temp root, and only its parallel lane leaves a timing report.
_FULL_SUITE = """
mkdir -p "$LIVE_TEMP/stray"
compgen -e > "$SAMPLE_OUT/exported"
for arg; do
  [[ "$arg" == --junitxml=*/*-parallel.xml ]] && echo '<testsuite tests="1" time="2.5"><testcase
    classname="tests.unit.test_a" name="test_a" time="2.0"/></testsuite>' > "${arg#*=}"
done
exit 0
"""


# Every setting a wake exports, as a run started inside one inherits it.
_WAKE_EXPORTS = dict.fromkeys(WAKE_TUNABLE_ENV_NAMES, "7")


@pytest.fixture(scope="module")
def certification_run(tmp_path_factory) -> tuple[RunnerCheckout, BashResult]:
    """One full run in which every lint but the fatal gates fails and the slowest-tests record cannot be written.

    It asks for coverage as an agent in a wake would, with the operator's one-off switch and the wake's exports set.
    """
    base = tmp_path_factory.mktemp("certification")
    checkout = build_runner_checkout(base, base / "repo", "unit")
    # A folder where the slowest-tests record goes, so that it cannot be written.
    (checkout.live_temp / "lint/durations-unit.json").mkdir(parents=True)
    done = checkout.run(
        "--coverage",
        testing="workers = 2",
        GATE_FAILS=EVERY_OTHER_LINT,
        SUITE=_FULL_SUITE,
        PGAI_TESTING_COVERAGE="1",
        PGAI_AGENT_WAKE_ACTIVE="1",
        # The stop file a wake exports is its own root's, which the shared prelude checks against the root.
        **(_WAKE_EXPORTS | {"STOP_FILE": str(checkout.root / "STOP"), "STOP_FILE_SOURCE": "default"}),
    )
    return checkout, done


@pytest.mark.rule("TEST-03")
def test_every_other_failed_lint_is_a_finding_and_the_run_goes_on(certification_run):
    checkout, done = certification_run
    assert done.returncode == 0
    assert checkout.suite_calls
    others = [name for name in checkout.gates_run if name not in FATAL_GATES]
    recorded = [json.dumps(finding) for finding in checkout.findings]
    assert "lint_hygiene.py" in others
    assert [name for name in others if not any(f"{name} failed" in text for text in recorded)] == []


@pytest.mark.rule("TEST-02")
def test_a_new_live_temp_entry_is_a_finding_of_the_run(certification_run):
    checkout, done = certification_run
    assert done.returncode == 0
    found = [finding["path"] for finding in checkout.findings if finding["lint"] == "live_temp"]
    assert found == [str(checkout.live_temp / "stray")]


@pytest.mark.rule("TEST-05")
def test_a_full_run_starts_the_parallel_lane_with_the_configured_workers_and_then_the_serial_one(certification_run):
    checkout, _ = certification_run
    parallel, serial = checkout.suite_calls
    assert parallel[parallel.index("-n") + 1] == "2"
    assert "-n" not in serial


@pytest.mark.rule("CFG-03")
def test_the_tests_of_a_run_started_in_a_wake_inherit_none_of_the_wakes_settings(certification_run):
    checkout, _ = certification_run
    exported = (checkout.out / "exported").read_text(encoding="utf-8").split()
    assert "SAMPLE_OUT" in exported
    assert set(exported) & set(_WAKE_EXPORTS) == set()


@pytest.mark.rule("CFG-03")
def test_an_exported_dev_tree_path_wins_over_the_one_in_the_kanban_config(checkout):
    setting = f"workers = 1\n[paths]\ndev_tree_path = {checkout.base / 'gone'}"
    name = checkout.sample("a", sample_test("a"))
    done = checkout.run("--files", name, testing=setting, SUITE="exit 0", PGAI_DEV_TREE_PATH=str(checkout.repo))
    assert done.returncode == 0, done.stderr
    assert len(checkout.suite_calls) == 1


@pytest.mark.rule("TEST-08")
def test_coverage_asked_for_inside_a_wake_is_not_measured_and_the_run_still_passes(certification_run):
    checkout, done = certification_run
    assert done.returncode == 0
    assert [arg for call in checkout.suite_calls for arg in call if arg.startswith("--cov")] == []
    assert not (checkout.live_temp / "coverage").exists()


@pytest.mark.rule("TEST-08")
def test_a_slowest_tests_record_that_cannot_be_written_leaves_the_exit_status_alone(certification_run):
    checkout, done = certification_run
    assert done.returncode == 0
    assert (checkout.live_temp / "lint/durations-unit.json").is_dir()


@pytest.mark.rule("TEST-08")
def test_a_lane_that_left_no_timing_report_is_skipped(certification_run):
    checkout, done = certification_run
    assert done.returncode == 0
    summary = json.loads((checkout.live_temp / "lint/durations-files-unit.json").read_text(encoding="utf-8"))
    assert {lane["name"]: lane["missing"] for lane in summary["lanes"]} == {"parallel": False, "serial": True}
    assert summary["files"] == [{"file": "tests/unit/test_a.py", "tests": 1, "seconds": 2.0}]


@pytest.mark.rule("TEST-05")
def test_a_certification_run_that_collects_no_test_exits_1(checkout):
    # pytest's own exit status when it collected nothing.
    done = checkout.run(SUITE="exit 5")
    assert len(checkout.suite_calls) == 1
    assert done.returncode == 1


@pytest.mark.rule("TEST-05")
@pytest.mark.parametrize(
    ("tests", "flags", "ran"),
    [
        pytest.param(("plain", "quarantine"), [], {"plain"}, id="quarantined-left-out"),
        pytest.param(("plain", "quarantine"), ["--quarantined"], {"quarantine"}, id="only-the-quarantined"),
        pytest.param(("quarantine",), [], set(), id="nothing-to-run"),
    ],
)
def test_quarantined_tests_run_only_when_asked_for_and_an_empty_selection_passes(checkout, tests, flags, ran):
    marks = {"plain": "", "quarantine": '@pytest.mark.quarantine(reason="order")'}
    name = checkout.sample("a", *(sample_test(test, mark=marks[test]) for test in tests))
    assert checkout.run("--files", name, *flags).returncode == 0
    assert checkout.ran == ran


@pytest.mark.rule("TEST-06")
def test_a_files_run_runs_exactly_the_named_files(checkout):
    names = [checkout.sample(name, sample_test(name)) for name in ("a", "b", "c")]
    assert checkout.run("--files", names[0], names[2]).returncode == 0
    assert checkout.ran == {"a", "c"}


@pytest.mark.rule("TEST-06")
def test_a_files_run_leaves_the_green_ledger_and_the_findings_file_alone(tmp_path, throwaway_repo):
    # In a git repository, where a certification run would add its record to the ledger.
    checkout = build_runner_checkout(tmp_path / "c", throwaway_repo.tree, "unit")
    ledger = "projects/pgai-agent-kanban/green-ledger/no-active-rc/ledger.jsonl"
    kept = {name: f"{name}\n" for name in ("lint/findings-unit.json", "lint/findings-unit.json.runid", ledger)}
    for name, text in kept.items():
        (checkout.live_temp / name).parent.mkdir(parents=True, exist_ok=True)
        (checkout.live_temp / name).write_text(text, encoding="utf-8")
    done = checkout.run(
        "--files", checkout.sample("a", sample_test("a")), PGAI_PROJECT_NAME="pgai-agent-kanban", SUITE="exit 0"
    )
    assert done.returncode == 0
    for name, text in kept.items():
        assert (checkout.live_temp / name).read_text(encoding="utf-8") == text
    assert [path for path in checkout.live_temp.rglob("ledger.jsonl") if path != checkout.live_temp / ledger] == []


@pytest.mark.rule("TEST-06", "LINT-01")
@pytest.mark.parametrize(
    ("finds", "suite", "exit_code"),
    [
        pytest.param("", "exit 1", 1, id="failed-test"),
        pytest.param("lint_test_anti_patterns.py", "exit 0", 1, id="anti-pattern"),
        pytest.param("lint_skip_bug_gate.sh", "exit 0", 1, id="skip-without-a-bug"),
        pytest.param("!(lint_test_anti_patterns.py|lint_skip_bug_gate.sh)", "exit 0", 0, id="any-other-lint"),
    ],
)
def test_a_files_run_fails_on_a_failed_test_or_a_per_file_lint_and_on_no_other_lint(checkout, finds, suite, exit_code):
    done = checkout.run("--files", checkout.sample("a", sample_test("a")), GATE_FINDS=finds, SUITE=suite)
    assert done.returncode == exit_code
    assert (checkout.live_temp / "targeted-unit.exit").read_text(encoding="utf-8") == f"{exit_code}\n"
    assert len(checkout.suite_calls) == 1


@pytest.mark.rule("TEST-06")
def test_files_with_coverage_is_refused_before_any_test_starts(checkout):
    done = checkout.run("--files", checkout.sample("a", sample_test("a")), "--coverage", SUITE="exit 0")
    assert done.returncode == 1
    for part in ("error:", "message:", "remedy:"):
        assert part in done.stderr
    assert checkout.suite_calls == []


# A bash test of python3's arguments: is this the call that starts the pre-merge engine?
_IS_ENGINE = '[[ " $* " == *" -m pgai_agent_kanban.testing.pre_merge "* ]]'


def _run_pre_merge(checkout: RunnerCheckout, engine: str, *args: str, **options: str) -> BashResult:
    """Run ``--pre-merge`` with the bash *engine* in place of the pre-merge engine."""
    checkout.shims.add("python3", body=f"if {_IS_ENGINE}; then {engine}; exit; fi\n{RUNNER_PYTHON}")
    return checkout.run("--pre-merge", *args, **options)


@pytest.mark.rule("LINT-01")
def test_what_each_lint_writes_to_its_own_findings_file_is_in_the_findings_of_a_green_run(checkout):
    done = checkout.run(GATE_FINDS="*", SUITE="exit 0")
    assert done.returncode == 0
    wrote = [args for _, args in checkout.shims.calls if "--findings-file" in args]
    assert len(wrote) > 1
    assert checkout.findings.count({}) == len(wrote)  # each stand-in writes one empty finding


@pytest.mark.rule("LINT-01")
def test_a_finding_of_its_own_lints_is_the_exit_status_of_a_pre_merge_run(checkout):
    done = _run_pre_merge(checkout, "exit 1")  # the engine's own answer to a lint finding
    assert done.returncode == 1
    assert (checkout.live_temp / "pre-merge.exit").read_text(encoding="utf-8") == "1\n"


@pytest.mark.rule("TEST-09")
@pytest.mark.parametrize(
    ("setting", "cap"),
    [pytest.param("pre_merge_affected_cap = 7", "7", id="configured"), pytest.param("", "60", id="default")],
)
def test_a_pre_merge_run_takes_its_cap_from_the_kanban_config(checkout, setting, cap):
    assert _run_pre_merge(checkout, "exit 0", testing=setting).returncode == 0
    (engine,) = [args for _, args in checkout.shims.calls if "pgai_agent_kanban.testing.pre_merge" in args]
    assert engine[engine.index("--cap") + 1] == cap


@pytest.mark.rule("TEST-09")
def test_a_pre_merge_run_writes_its_exit_file_and_no_certification_evidence(tmp_path, throwaway_repo):
    # In a git repository, where a certification run would add its record to the ledger.
    checkout = build_runner_checkout(tmp_path / "c", throwaway_repo.tree, "unit")
    evidence = {
        "lint/findings-unit.json": "findings\n",
        "lint/findings-unit.json.runid": "run\n",
        "lint/durations-unit.json": "durations\n",
        "projects/pgai-agent-kanban/green-ledger/no-active-rc/ledger.jsonl": "ledger\n",
        "targeted-unit.exit": "3\n",
    }
    for name, text in evidence.items():
        (checkout.live_temp / name).parent.mkdir(parents=True, exist_ok=True)
        (checkout.live_temp / name).write_text(text, encoding="utf-8")
    assert _run_pre_merge(checkout, "exit 0").returncode == 0
    left = [path for path in checkout.live_temp.rglob("*") if path.is_file()]
    found = {str(path.relative_to(checkout.live_temp)): path.read_text(encoding="utf-8") for path in left}
    assert found == {**evidence, "pre-merge.exit": "0\n"}


@pytest.mark.rule("TEST-04")
def test_a_certification_run_removes_its_suites_old_evidence_before_its_first_gate(checkout):
    names = (
        "lint/findings-{}.json",
        "lint/findings-{}.json.runid",
        "lint/hygiene_{}.json",
        "lint/durations-{}.json",
        "lint/durations-files-{}.json",
        "coverage/{}.json",
        "coverage/{}-data/.coverage.host.1",
    )
    for path in [checkout.live_temp / name.format(suite) for name in names for suite in ("unit", "integration")]:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("old", encoding="utf-8")
    assert checkout.run(GATE_FAILS="check_breakage_class.py").returncode == 1
    files = [path for path in checkout.live_temp.rglob("*") if path.is_file()]
    old = {str(path.relative_to(checkout.live_temp)) for path in files if path.read_text(encoding="utf-8") == "old"}
    assert old == {name.format("integration") for name in names}


@pytest.fixture
def stale_socket(short_tmux_tmpdir: Path, process_holder) -> Path:
    """An hour-old tmux socket of a test run that is gone; its folder's parent is the TMUX_TMPDIR to run with."""
    path = short_tmux_tmpdir / f"tmux-{os.getuid()}" / f"pgai-test-{process_holder.dead_pid()}-ab12"
    path.parent.mkdir(mode=0o700)
    with socket.socket(socket.AF_UNIX) as closed:
        closed.bind(str(path))
    os.utime(path, (time.time() - 3600,) * 2)
    return path


def _ends_with(exit_code: int) -> str:
    """The end of a stand-in suite; from 129 on, a signal stops the runner while the suite still runs."""
    return f"exit {exit_code}" if exit_code < 129 else f'kill -{exit_code - 128} "$PPID"; exit 0'


# Notes the live temp root's entries as they are while the suite runs.
_NOTES_LIVE_TEMP = 'ls "$LIVE_TEMP" > "$SAMPLE_OUT/during"'


@pytest.mark.rule("TEST-10")
@pytest.mark.parametrize(
    ("kind", "gate", "exit_code"),
    [
        pytest.param("files", "check_breakage_class.py", 1, id="stopped-by-a-gate"),
        pytest.param("files", "", 1, id="red-files-run"),
        pytest.param("full", "", 0, id="green-full-run"),
        pytest.param("full", "", 143, id="stopped-by-TERM-while-pytest-runs"),
        pytest.param("full", "", 130, id="stopped-by-INT-while-pytest-runs"),
        pytest.param("full", "", 129, id="stopped-by-HUP-while-pytest-runs"),
        pytest.param("pre-merge", "", 1, id="red-pre-merge-run"),
    ],
)
def test_every_exit_removes_dead_runs_tmux_sockets_and_the_snapshot_files(
    checkout, stale_socket, kind, gate, exit_code
):
    suite = f"{_NOTES_LIVE_TEMP}; {_ends_with(exit_code)}"
    env = {"TMUX_TMPDIR": str(stale_socket.parents[1]), "GATE_FAILS": gate}
    if kind == "pre-merge":
        done = _run_pre_merge(checkout, suite, **env)
    else:
        args = ["--files", checkout.sample("a", sample_test("a"))] if kind == "files" else []
        done = checkout.run(*args, SUITE=suite, **env)
    assert done.returncode == exit_code
    during = checkout.out / "during"
    if not gate:  # the snapshots were there to remove
        assert "sentinel_presuite_snapshot." in during.read_text(encoding="utf-8")
    assert not stale_socket.exists()
    assert list(checkout.live_temp.rglob("*_snapshot.*")) == []


@pytest.mark.rule("TEST-10")
@pytest.mark.parametrize(
    ("kind", "exit_code"),
    [
        pytest.param("files", 0, id="green-files-run"),
        pytest.param("full", 1, id="red-full-run"),
        pytest.param("full", 143, id="stopped-while-pytest-runs"),
        pytest.param("pre-merge", 1, id="red-pre-merge-run"),
    ],
)
def test_a_halt_file_the_tests_left_in_the_live_root_is_reported_whatever_the_exit_code(checkout, kind, exit_code):
    halt = checkout.base / "root/HALT"
    suite = f"touch {shlex.quote(str(halt))}; {_ends_with(exit_code)}"
    if kind == "pre-merge":
        done = _run_pre_merge(checkout, suite)
    else:
        args = ["--files", checkout.sample("a", sample_test("a"))] if kind == "files" else []
        done = checkout.run(*args, SUITE=suite)
    assert done.returncode == exit_code
    assert halt.exists()
    reported = [line for line in (done.stdout + done.stderr).splitlines() if line.startswith("[pgai-sentinel]")]
    assert len([line for line in reported if str(halt) in line.split()]) == 1


# A shell loop the suite starts from a script in the run's scratch root and leaves behind; it ends by
# itself once the test's pipe is gone.
_LEAVES_A_LOOP = """
mkfifo "$SAMPLE_OUT/idle"
echo 'while [[ -p "$1" ]]; do read -r -t 0.2 _ <> "$1"; done' > "$TMPDIR/loop.sh"
bash "$TMPDIR/loop.sh" "$SAMPLE_OUT/idle" >/dev/null 2>&1 &
echo $! > "$SAMPLE_OUT/loop"
echo "$TMPDIR" > "$SAMPLE_OUT/scratch"
"""


@pytest.mark.rule("TEST-10")
@pytest.mark.parametrize("exit_code", [0, 1], ids=["green", "red"])
def test_a_shell_loop_a_test_started_does_not_outlive_its_run(checkout, exit_code):
    done = checkout.run("--files", checkout.sample("a", sample_test("a")), SUITE=f"{_LEAVES_A_LOOP}exit {exit_code}")
    pid = (checkout.out / "loop").read_text(encoding="utf-8").strip()
    loop = Path("/proc", pid)
    try:
        wait_until(lambda: not loop.exists(), limit=1, what="the end of the loop")
    finally:
        (checkout.out / "idle").unlink()
    assert done.returncode == exit_code
    ended = [line for line in done.stdout.splitlines() if "left_process_stop: ended" in line]
    scratch = Path((checkout.out / "scratch").read_text(encoding="utf-8").strip())
    assert len(ended) == 1 and f"pid={pid} " in ended[0] and f"{scratch}/loop.sh" in ended[0]
    assert scratch.is_dir() == (exit_code != 0)


@pytest.fixture(scope="module")
def _certified(throwaway_repo_template, tmp_path_factory) -> CertifiedCheckout:
    return build_certified_checkout(throwaway_repo_template, tmp_path_factory.mktemp("certified"), "unit")


@pytest.fixture
def certified(_certified) -> RunnerCheckout:
    """A checkout whose ledger holds one green full run and nothing a test before this one added."""
    _certified.restore()
    return _certified.checkout


@pytest.mark.rule("TEST-07")
def test_a_reused_green_result_passes_without_starting_pytest(certified):
    before = len(certified.suite_calls)
    done = certified.run("--reuse-if-green", SUITE="exit 1")
    assert done.returncode == 0
    assert len(certified.suite_calls) == before


@pytest.mark.rule("TEST-07")
@pytest.mark.parametrize(
    ("args", "failing_lint"),
    [
        pytest.param([], "", id="not-asked-to-reuse"),
        pytest.param(["--reuse-if-green"], "lint_hygiene.py", id="other-lint-findings"),
        pytest.param(["--reuse-if-green", "--quarantined"], "", id="another-marker-selection"),
    ],
)
def test_a_run_with_no_result_to_reuse_starts_pytest_and_exits_as_it_does(certified, args, failing_lint):
    before = len(certified.suite_calls)
    done = certified.run(*args, GATE_FAILS=failing_lint, SUITE="exit 1")
    assert done.returncode == 1
    assert len(certified.suite_calls) == before + 1


@pytest.mark.rule("TEST-07")
def test_a_red_run_enters_the_ledger_as_red_so_no_later_run_reuses_it(certified):
    assert certified.run(SUITE="exit 1").returncode == 1
    (ledger,) = certified.live_temp.rglob("ledger.jsonl")
    records = ledger.read_text(encoding="utf-8").splitlines()
    assert [json.loads(record)["exit"] for record in records] == [0, 1]
