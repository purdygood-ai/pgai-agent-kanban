"""
test_gated_runner_findings_on_failure.py
==========================================
Regression guard: run-unit-tests.sh and run-integration-tests.sh must write
their aggregate quality-class findings file
(${PGAI_AGENT_KANBAN_TEMP_DIR}/lint/findings-{unit,integration}.json) on
EVERY invocation that reached the quality-class lints, including one whose
pytest phase fails.

THE FAILURE MODE THIS GUARDS AGAINST
-------------------------------------
A runner that writes the findings file only near the bottom of the script,
after the pytest-failure `exit 1` (unit) / `exit "$PYTEST_EXIT"` (integration)
early-exit, leaves whatever a PRIOR invocation had written in place on a red
suite -- and since ${PGAI_AGENT_KANBAN_TEMP_DIR} is shared across every
worktree and project on the host, a downstream consumer (TESTER's lint
findings review) could attribute a different branch's lint findings to the
run under verification.

THE MECHANISM
-------------
Both runners register the write as a CLEANUP_ON_EXIT_PRE_HOOK on their own
EXIT trap (see team/scripts/lib/script_common.sh's cleanup_on_exit for the
unit runner; run-integration-tests.sh's own pytest_cleanup_on_exit for the
integration runner), set immediately after the last quality-class lint
runs -- so the hook fires on every exit path from that point forward.

WHY A FIXTURE TREE INSTEAD OF THE REAL REPO
--------------------------------------------
Actually letting a runner reach its own real `python3 -m pytest ...` line
against the real, large team/tests/ tree from inside THIS pytest process
would recursively re-collect and re-run the whole suite (including this
file) -- test_runner_preflight_remedies.py's module docstring documents the
same hazard and deliberately never lets a runner reach real pytest for that
reason. This suite avoids the hazard differently: it builds a small,
throwaway REPO_ROOT-shaped tree (a "fixture repo") with its own tiny
team/tests/unit (or team/tests/integration) directory holding exactly one
synthetic test, and invokes the runner as a real bash subprocess against
THAT tree. No recursion is possible because the fixture tree never contains
this test file.

The runner script itself and the whole scripts/lib/ directory are copied
byte-for-byte from the real checkout, so this suite always exercises the
actual shipped mechanism -- never a reimplementation that could drift from
it. Every OTHER script the runner shells out to (the breakage-class gate,
the Dockerfile static lint, and the ~17 quality-class lints) is replaced
with a trivial always-exit-0 stand-in: this suite is not about any of those
lints' own correctness (each already has its own test elsewhere); it is
about whether the findings file the runner writes describes the run that
just happened.

THE POST-SUITE BRACKET ON A RED RUN
-----------------------------------
The same fixture tree also proves the runners' post-suite live-root
sentinel check (team/scripts/lib/sentinel_leak_check.sh) runs on a
FAILING pytest phase, not only a passing one. A runner that acts on the
pytest verdict before the post-suite checks skips them exactly when a
stray fixture is most likely -- so a HALT the suite removed from (or
left on) the live root goes unreported. PGAI_AGENT_KANBAN_ROOT_PATH is
pointed at a throwaway directory for every case here, so the "live root"
the fixture copy of the runner guards is never the operator's install.

PER-INSTANCE POST-SUITE FINDINGS
--------------------------------
Each post-suite check records one finding per thing it found. The
bare-/tmp case never touches /tmp: the fixture copy of temp.sh ends with a
redefinition of pgai_tmp_snapshot (the one function that lists /tmp) that
prints a listing file instead, and a synthetic test appends residue names
to that file during the pytest session -- the same shape as an entry
appearing in /tmp while the suite runs.

A CRASHING PER-INSTANCE LINT
----------------------------
The per-instance lints each runner merges (hygiene, dual-channel pair, and
in the unit runner gate-census compliance and block-record sites) exit 0
on findings. A fixture stand-in for one of them exits 1 or 2 instead --
the shape of a traceback or a usage error -- and the run must still reach
pytest, record one quality finding naming the lint and its exit code, and
exit with pytest's own verdict.

PRE-SUITE SNAPSHOTS ARE REMOVED
-------------------------------
The three snapshot files a runner takes before pytest
(tmp_cleanliness_snapshot.*, listener_presuite_snapshot.*,
sentinel_presuite_snapshot.*) are deleted by its exit hook once the
post-suite checks have read them. A synthetic test lists the temp root
while the pytest session is live, which proves the run made all three;
after the runner exits, on a green and a red run, none remains, the three
checks have still printed their verdicts and the exit code is pytest's.

THE UNIT RUNNER'S SCRATCH ROOT
------------------------------
The unit runner starts pytest with PGAI_AGENT_KANBAN_TEMP_DIR, TMPDIR and
PGAI_TEST_TEMP_PARENT naming a scratch root of its own, made in the folder
PGAI_TEST_TEMP_PARENT names (here a tmp_path folder, so nothing lands in
/tmp). Synthetic tests load a fixture kanban root with no [paths] and one
with tmp_root = /tmp through config_loader.sh's load_config (the call every
wake makes), call pgai_temp_dir as inherited, and run a bare mktemp; each
records where it wrote. Every one of those lands in the scratch root, none
in the runner's temp root, whose exit files and findings file are where
they always were. The scratch root is gone after a green run and kept,
and named, after a red one.

THE UNIT RUNNER'S LIVE TEMP CHECK
---------------------------------
A synthetic test writes the runner's temp root by literal path: one
unlisted name, one unregistered and one registered project folder, one
provider session folder. With the real package on PYTHONPATH (the fixture
tree has none of its own) the check reports exactly the unlisted name and
the unregistered project, by path, under each [testing] live_temp_check
value: warn records the findings and keeps pytest's exit, fail exits 1,
off takes no listing, and a value it does not accept warns once and acts
as warn.
"""

from __future__ import annotations

import json
import os
import pathlib
import shutil
import signal
import subprocess
import sys
import uuid

import pytest

from tests.fixtures.binary_guard import binary_available, narrate_binary_skip

_TEAM_DIR = pathlib.Path(__file__).parent.parent.parent
_SCRIPTS_DIR = _TEAM_DIR / "scripts"

# Every script either gated runner shells out to, other than the runner
# itself and scripts/lib/*.sh (which are copied real, not stubbed).
_STUB_PY_SCRIPTS = [
    "check_breakage_class.py",
    "lint_dockerfile_static.py",
    "lint_container_engine_free.py",
    "lint_test_anti_patterns.py",
    "lint_orphan_tests.py",
    "lint_api_parity.py",
    "lint_operator_verb_manifest.py",
    "lint_upgrade_no_temp_copy_guard.py",
    "lint_icd_freshness.py",
    "lint_icd_compat.py",
    "lint_changelog_freshness.py",
    "lint_doc_command_truth.py",
    "lint_engine_size_dupe.py",
    "lint_env_bootstrap.py",
    "lint_help_presence.py",
    "lint_temp_names.py",
    "lint_hygiene.py",
    "lint_python_import_completeness.py",
    "lint_dashboard_network_git_gate.py",
    "lint_dashboard_hardcode_colors.py",
    "lint_halt_scope_writers.py",
    "lint_raw_marker_read.py",
    "lint_status_writer_bypass.py",
    "lint_tester_report_census.py",
    "lint_docstring_coverage.py",
    "lint_dual_channel_pair.py",
    "lint_runnable_remedy.py",
    "lint_gate_census_compliance.py",
    "lint_block_record_sites.py",
    "lint_inline_python.py",
    "lint_section_parsers.py",
    "lint_docker_helper_path.py",
    "lint_python_duplicates.py",
    "lint_api_route_impl.py",
    "lint_api_route_docs.py",
    "lint_echo_pipe_grep_q.py",
    "lint_config_key_coverage.py",
    "lint_rc_empty_commits.py",
    "dashboard/generate_window_docs.py",
    "dashboard/lint_tmux_format_jobs.py",
    "generate_operator_verb_docs.py",
    "generate_measured_pace_docs.py",
    "check_docs_citations.py",
]
_STUB_SH_SCRIPTS = ["lint_skip_bug_gate.sh", "lint_governance_byte_budgets.sh"]

_RUNNER_CONFIG = {
    "run-unit-tests.sh": {
        "findings_name": "findings-unit.json",
        "pytest_dirs": ["tests/unit", "pgai_agent_kanban/api/tests"],
        "failing_dir": "tests/unit",
    },
    "run-integration-tests.sh": {
        "findings_name": "findings-integration.json",
        "pytest_dirs": ["tests/integration"],
        "failing_dir": "tests/integration",
    },
}
_RUNNER_NAMES = list(_RUNNER_CONFIG)

# (runner, lint script, finding name) for every per-instance lint a runner
# merges from its own --findings-file.
_PER_INSTANCE_LINT_SITES = [
    ("run-unit-tests.sh", "lint_hygiene.py", "hygiene"),
    ("run-unit-tests.sh", "lint_dual_channel_pair.py", "dual_channel_pair"),
    ("run-unit-tests.sh", "lint_gate_census_compliance.py", "gate_census_compliance"),
    ("run-unit-tests.sh", "lint_block_record_sites.py", "block_record_sites"),
    ("run-integration-tests.sh", "lint_hygiene.py", "hygiene"),
    ("run-integration-tests.sh", "lint_dual_channel_pair.py", "dual_channel_pair"),
]

# Kanban-shaped residue names the hygiene fixture reports as appearing in
# /tmp during the suite (never created anywhere; see the module docstring).
_SEEDED_RESIDUE = ("pgai_tmp.SEEDA1", "tmp.SEEDB2")

# The synthetic tests *scratch_probe* adds (see _build_fixture_repo): each
# writes one marker where a fixture would write and records that folder.
# Two load a fixture kanban root through load_config with the live temp root
# override removed, as a test driving a wake against its own root does.
_SCRATCH_PROBE_TEST = '''\
import os
import pathlib
import subprocess

LIB = pathlib.Path(__file__).resolve().parents[2] / "scripts" / "lib"


def _record(case, folder):
    (pathlib.Path(folder) / f"scratch-probe-{case}").write_text(case, encoding="utf-8")
    with pathlib.Path(os.environ["FIXTURE_SCRATCH_RECORD"]).open("a", encoding="utf-8") as handle:
        handle.write(f"{case}\\t{folder}\\n")


def _bash(script, env):
    done = subprocess.run(["bash", "-c", script, "_", str(LIB)], env=env, capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    return done.stdout.strip()


def _load_config_against(tmp_path, cfg_text):
    root = tmp_path / "fixture_kanban"
    root.mkdir()
    (root / "kanban.cfg").write_text(cfg_text, encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if k not in ("PGAI_AGENT_KANBAN_TEMP_DIR", "TMPDIR")}
    env["PGAI_AGENT_KANBAN_ROOT_PATH"] = str(root)
    return _bash(
        'source "$1/config_loader.sh" >/dev/null 2>&1; '
        'load_config "$PGAI_AGENT_KANBAN_ROOT_PATH/kanban.cfg" >/dev/null 2>&1; '
        'printf "%s" "$PGAI_AGENT_KANBAN_TEMP_DIR"',
        env,
    )


def test_probe_fixture_root_with_no_paths(tmp_path):
    _record("no-paths", _load_config_against(tmp_path, "[testing]\\nworkers = 1\\n"))


def test_probe_fixture_root_with_tmp_root_tmp(tmp_path):
    _record("tmp-root", _load_config_against(tmp_path, "[paths]\\ntmp_root = /tmp\\n"))


def test_probe_pgai_temp_dir_as_inherited():
    _record("pgai-temp-dir", _bash('source "$1/temp.sh"; pgai_temp_dir', dict(os.environ)))


def test_probe_bare_mktemp():
    _record("mktemp", str(pathlib.Path(_bash("mktemp -d", dict(os.environ))).parent))
'''

# What *writes_live_temp_root* makes under the runner's temp root, and which
# of those the live temp check reports: an unlisted name and a project no
# projects.cfg registers. "projects/demo" is registered by the tests that
# use it, and claude-* is a provider session folder.
_LIVE_TEMP_WRITES = ("written-by-literal-path", "projects/unregistered-demo", "projects/demo", "claude-session-x")
_LIVE_TEMP_REPORTED = ("projects/unregistered-demo", "written-by-literal-path")

# The synthetic test *starts_listener* adds (see _build_fixture_repo): it
# starts one loopback TCP listener in $FIXTURE_LISTENER_CWD, in a session of
# its own so it outlives the pytest session, and returns once the listener
# has written its pid to $FIXTURE_LISTENER_PIDFILE. The listener exits by
# itself after two minutes; the test that ran the fixture stops it sooner.
# Neither path appears on the listener's command line, so only its cwd can
# tie it to a temp root.
_LISTENER_STARTER_TEST = '''\
import os
import pathlib
import subprocess
import sys
import time

LISTENER = (
    "import os, socket, time\\n"
    "s = socket.socket()\\n"
    "s.bind(('127.0.0.1', 0))\\n"
    "s.listen()\\n"
    "pidfile = os.environ['FIXTURE_LISTENER_PIDFILE']\\n"
    "with open(pidfile + '.part', 'w', encoding='utf-8') as handle:\\n"
    "    handle.write(str(os.getpid()))\\n"
    "os.replace(pidfile + '.part', pidfile)\\n"
    "time.sleep(120)\\n"
)


def test_fixture_starts_a_listener_it_does_not_stop():
    pidfile = pathlib.Path(os.environ["FIXTURE_LISTENER_PIDFILE"])
    subprocess.Popen(
        [sys.executable, "-I", "-c", LISTENER],
        cwd=os.environ["FIXTURE_LISTENER_CWD"],
        start_new_session=True,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    deadline = time.monotonic() + 30
    while not pidfile.is_file():
        assert time.monotonic() < deadline, "the listener never wrote its pid file"
        time.sleep(0.05)
'''

# Name prefixes of the three pre-suite snapshot files each runner takes.
_SNAPSHOT_PREFIXES = ("tmp_cleanliness_snapshot.", "listener_presuite_snapshot.", "sentinel_presuite_snapshot.")


# ---------------------------------------------------------------------------
# Fixture-tree construction
# ---------------------------------------------------------------------------


def _write_stub_py(path: pathlib.Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/usr/bin/env python3\nimport sys\nsys.exit(0)\n", encoding="utf-8")
    path.chmod(0o755)


def _write_stub_sh(path: pathlib.Path) -> None:
    path.write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
    path.chmod(0o755)


def _write_crashing_lint_stub(path: pathlib.Path, exit_code: int, *, writes_findings: bool) -> None:
    """A per-instance lint stand-in that exits *exit_code*, after writing one
    finding to its --findings-file when *writes_findings*."""
    path.write_text(
        "#!/usr/bin/env python3\n"
        "import json\n"
        "import sys\n"
        f"if {writes_findings!r}:\n"
        "    out = sys.argv[sys.argv.index('--findings-file') + 1]\n"
        "    with open(out, 'w', encoding='utf-8') as handle:\n"
        "        json.dump([{'lint': 'written_before_the_crash', 'severity': 'quality', 'summary': 'x'}], handle)\n"
        "print('synthetic lint crash', file=sys.stderr)\n"
        f"sys.exit({exit_code})\n",
        encoding="utf-8",
    )
    path.chmod(0o755)


def _write_breakage_gate_stub(path: pathlib.Path, *, fails: bool) -> None:
    """check_breakage_class.py stand-in: exit 0 normally, or exit 1 with a
    diagnostic line when *fails* -- used to force the breakage-class abort
    path without needing a real syntax error anywhere in the fixture tree."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if fails:
        body = (
            "#!/usr/bin/env python3\n"
            "import sys\n"
            "print('synthetic breakage-class failure', file=sys.stderr)\n"
            "sys.exit(1)\n"
        )
    else:
        body = "#!/usr/bin/env python3\nimport sys\nsys.exit(0)\n"
    path.write_text(body, encoding="utf-8")
    path.chmod(0o755)


def _build_fixture_repo(
    tmp_path: pathlib.Path,
    runner_name: str,
    *,
    deliberately_fail: bool,
    breakage_class_fails: bool = False,
    removes_root_sentinel: bool = False,
    seeds_hygiene_findings: bool = False,
    crashing_lint: tuple[str, int, bool] | None = None,
    records_temp_root_listing: bool = False,
    scratch_probe: bool = False,
    writes_live_temp_root: bool = False,
    starts_listener: bool = False,
) -> pathlib.Path:
    """Build a throwaway REPO_ROOT-shaped tree under *tmp_path* and return it.

    Layout mirrors the real dev tree closely enough for the runner's own
    self-locate fallback (env_bootstrap.sh / dev_tree.sh) to resolve cleanly:
        <fixture_root>/team/scripts/<runner_name>   (real, copied verbatim)
        <fixture_root>/team/scripts/lib/            (real, copied verbatim)
        <fixture_root>/team/scripts/<stub-lint>.py  (synthetic, exit 0)
        <fixture_root>/team/<pytest_dir>/           (one synthetic test each)

    *breakage_class_fails* controls check_breakage_class.py specifically
    (see _write_breakage_gate_stub) -- forcing the fatal breakage-class
    pre-flight gate to abort the runner before pytest ever runs.

    *removes_root_sentinel* adds a second synthetic test that deletes the
    fleet HALT under $PGAI_AGENT_KANBAN_ROOT_PATH -- the throwaway root
    _run_runner_script points the runner at -- from inside the pytest
    session, simulating a fixture that resolved the live root instead of
    its own synthetic board. Arm the HALT with _arm_fleet_halt first.

    *seeds_hygiene_findings* makes the fixture copy of temp.sh list /tmp
    from the file named by $FIXTURE_TMP_LISTING (see the module docstring)
    and adds a synthetic test that appends _SEEDED_RESIDUE to that file and
    adds a HALT-AFTER under $PGAI_AGENT_KANBAN_ROOT_PATH/projects/demo/.

    *crashing_lint* is (script name, exit code, writes findings): that
    stand-in exits with the code instead of 0 (see _write_crashing_lint_stub).

    *records_temp_root_listing* adds a synthetic test that writes the names
    in the runner's own temp root, $FIXTURE_LIVE_TEMP_ROOT, as they stand
    while the pytest session is live, to the file named by
    $FIXTURE_TEMP_ROOT_LISTING. The path is passed explicitly because the
    unit runner hands pytest a scratch root of its own as
    PGAI_AGENT_KANBAN_TEMP_DIR.

    *scratch_probe* adds _SCRATCH_PROBE_TEST: four synthetic tests that each
    write a marker where a fixture would and record that folder, tab
    separated after the case name, in $FIXTURE_SCRATCH_RECORD.

    *writes_live_temp_root* adds a synthetic test that makes
    _LIVE_TEMP_WRITES under $FIXTURE_LIVE_TEMP_ROOT, the runner's own temp
    root, by literal path.

    *starts_listener* adds _LISTENER_STARTER_TEST: a synthetic test that
    starts a loopback TCP listener in $FIXTURE_LISTENER_CWD and leaves it
    running past the pytest session, its pid in $FIXTURE_LISTENER_PIDFILE.
    """
    fixture_root = tmp_path / "fixture_repo"
    scripts_dir = fixture_root / "team" / "scripts"
    scripts_dir.mkdir(parents=True)

    shutil.copy2(_SCRIPTS_DIR / runner_name, scripts_dir / runner_name)
    shutil.copytree(_SCRIPTS_DIR / "lib", scripts_dir / "lib")

    for name in _STUB_PY_SCRIPTS:
        if name == "check_breakage_class.py":
            _write_breakage_gate_stub(scripts_dir / name, fails=breakage_class_fails)
        else:
            _write_stub_py(scripts_dir / name)
    for name in _STUB_SH_SCRIPTS:
        _write_stub_sh(scripts_dir / name)
    if crashing_lint is not None:
        crash_script, crash_exit, writes_findings = crashing_lint
        _write_crashing_lint_stub(scripts_dir / crash_script, crash_exit, writes_findings=writes_findings)

    config = _RUNNER_CONFIG[runner_name]
    for rel_dir in config["pytest_dirs"]:
        (fixture_root / "team" / rel_dir).mkdir(parents=True, exist_ok=True)

    failing_dir = fixture_root / "team" / config["failing_dir"]
    test_body = (
        "def test_fixture_marker():\n    assert False, 'deliberate fixture failure'\n"
        if deliberately_fail
        else "def test_fixture_marker():\n    assert True\n"
    )
    (failing_dir / "test_fixture_marker.py").write_text(test_body, encoding="utf-8")

    if seeds_hygiene_findings:
        with (scripts_dir / "lib" / "temp.sh").open("a", encoding="utf-8") as handle:
            handle.write(
                "\n# Fixture override: list the file named by FIXTURE_TMP_LISTING.\n"
                'pgai_tmp_snapshot() { sort -- "${FIXTURE_TMP_LISTING}"; }\n'
            )
        residue = ", ".join(repr(name) for name in _SEEDED_RESIDUE)
        (failing_dir / "test_fixture_hygiene_residue.py").write_text(
            "import os\n"
            "import pathlib\n"
            "\n"
            "\n"
            "def test_fixture_hygiene_residue():\n"
            "    listing = pathlib.Path(os.environ['FIXTURE_TMP_LISTING'])\n"
            "    with listing.open('a', encoding='utf-8') as handle:\n"
            f"        for name in ({residue},):\n"
            "            handle.write(name + '\\n')\n"
            "    root = pathlib.Path(os.environ['PGAI_AGENT_KANBAN_ROOT_PATH'])\n"
            "    (root / 'projects' / 'demo' / 'HALT-AFTER').write_text('rc\\n', encoding='utf-8')\n",
            encoding="utf-8",
        )

    if records_temp_root_listing:
        (failing_dir / "test_fixture_temp_root_listing.py").write_text(
            "import os\n"
            "import pathlib\n"
            "\n"
            "\n"
            "def test_fixture_temp_root_listing():\n"
            "    root = pathlib.Path(os.environ['FIXTURE_LIVE_TEMP_ROOT'])\n"
            "    names = sorted(p.name for p in root.iterdir())\n"
            "    pathlib.Path(os.environ['FIXTURE_TEMP_ROOT_LISTING']).write_text('\\n'.join(names), encoding='utf-8')\n",
            encoding="utf-8",
        )

    if scratch_probe:
        (failing_dir / "test_fixture_scratch_probe.py").write_text(_SCRATCH_PROBE_TEST, encoding="utf-8")

    if starts_listener:
        (failing_dir / "test_fixture_starts_listener.py").write_text(_LISTENER_STARTER_TEST, encoding="utf-8")

    if writes_live_temp_root:
        writes = ", ".join(repr(name) for name in _LIVE_TEMP_WRITES)
        (failing_dir / "test_fixture_live_temp_writes.py").write_text(
            "import os\n"
            "import pathlib\n"
            "\n"
            "\n"
            "def test_fixture_writes_the_live_temp_root_by_literal_path():\n"
            "    root = pathlib.Path(os.environ['FIXTURE_LIVE_TEMP_ROOT'])\n"
            f"    for name in ({writes},):\n"
            "        (root / name).mkdir(parents=True)\n",
            encoding="utf-8",
        )

    if removes_root_sentinel:
        (failing_dir / "test_fixture_sentinel_mutation.py").write_text(
            "import os\n"
            "import pathlib\n"
            "\n"
            "\n"
            "def test_fixture_sentinel_mutation():\n"
            "    halt = pathlib.Path(os.environ['PGAI_AGENT_KANBAN_ROOT_PATH']) / 'HALT'\n"
            "    assert halt.is_file(), f'fixture precondition: {halt} must be armed'\n"
            "    halt.unlink()\n",
            encoding="utf-8",
        )

    return fixture_root


def _run_runner_script(
    fixture_root: pathlib.Path,
    runner_name: str,
    kanban_root: pathlib.Path,
    temp_dir: pathlib.Path,
    extra_env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess:
    """Invoke the fixture copy of *runner_name* as a real bash subprocess.

    PGAI_AGENT_KANBAN_ROOT_PATH points at a fresh directory whose only
    file is a kanban.cfg stating [testing] workers = 1 (no [paths]
    dev_tree_path), matching test_runner_preflight_remedies.py's _run_runner
    helper -- the runner's self-locate fallback then resolves the dev tree
    to the fixture repo via its own on-disk location, never the live
    install or this real checkout. The stated budget keeps the fixture run
    single-process: the default would start pytest-xdist workers inside the
    suite running this test.
    """
    cfg = kanban_root / "kanban.cfg"
    if not cfg.exists():
        cfg.write_text("[testing]\nworkers = 1\n", encoding="utf-8")
    env = dict(os.environ)
    # PYTEST_ADDOPTS must NOT leak in from an enclosing pytest run (this test
    # itself may be running under run-unit-tests.sh, which exports its own
    # --basetemp=... into PYTEST_ADDOPTS). The fixture script appends its own
    # --basetemp rather than overwriting, so an inherited value here would
    # leave two --basetemp flags in effect; the first (the enclosing run's,
    # an ancestor of this fixture's own cwd) wins and pytest refuses to use a
    # basetemp that is an ancestor of the current working directory. The
    # fixture script builds a complete, self-contained pytest invocation of
    # its own, so no PYTEST_ADDOPTS should be inherited at all.
    env.pop("PYTEST_ADDOPTS", None)
    env["PGAI_AGENT_KANBAN_ROOT_PATH"] = str(kanban_root)
    env["PGAI_AGENT_KANBAN_TEMP_DIR"] = str(temp_dir)
    env.update(extra_env or {})
    script = fixture_root / "team" / "scripts" / runner_name
    return subprocess.run(
        ["bash", str(script)],
        capture_output=True,
        text=True,
        timeout=60,
        env=env,
    )


def _run_runner_script_without_pytest(
    fixture_root: pathlib.Path,
    runner_name: str,
    kanban_root: pathlib.Path,
    temp_dir: pathlib.Path,
    tmp_path: pathlib.Path,
) -> subprocess.CompletedProcess:
    """Invoke the fixture copy of *runner_name* in an environment where
    pytest is unavailable -- forcing the "pytest is not installed" fatal
    pre-flight gate rather than a real assertion failure.

    Builds a tiny PATH-prepended shim directory holding a `python3` wrapper
    that delegates to the real interpreter for every invocation EXCEPT
    `-m pytest ...` (which it fails, simulating pytest being unimportable),
    and omits a `pytest` executable entirely so `command -v pytest` also
    fails -- both halves of the runner's own pytest-availability check
    (see run-unit-tests.sh / run-integration-tests.sh "Check pytest is
    available"). PATH itself is narrowed to this shim directory plus
    /usr/bin and /bin (git, coreutils, bash) so the real interpreter's own
    bin directory -- where a real `pytest` console script would also
    live -- is never reachable.
    """
    real_python3 = sys.executable
    fakebin = tmp_path / "fakebin"
    fakebin.mkdir(exist_ok=True)
    wrapper = fakebin / "python3"
    wrapper.write_text(
        "#!/usr/bin/env bash\n"
        'if [[ "$1" == "-m" && "$2" == "pytest" ]]; then\n'
        '  echo "fake python3: pytest not importable in this simulated environment" >&2\n'
        "  exit 1\n"
        "fi\n"
        f'exec "{real_python3}" "$@"\n',
        encoding="utf-8",
    )
    wrapper.chmod(0o755)

    env = {
        "PATH": f"{fakebin}:/usr/bin:/bin",
        "HOME": os.environ.get("HOME", ""),
        "PGAI_AGENT_KANBAN_ROOT_PATH": str(kanban_root),
        "PGAI_AGENT_KANBAN_TEMP_DIR": str(temp_dir),
    }
    script = fixture_root / "team" / "scripts" / runner_name
    return subprocess.run(
        ["bash", str(script)],
        capture_output=True,
        text=True,
        timeout=60,
        env=env,
    )


def _arm_fleet_halt(kanban_root: pathlib.Path) -> pathlib.Path:
    """Arm a fleet-scoped HALT on the throwaway *kanban_root* and return its
    path -- the sentinel the pre-suite snapshot will record and the
    synthetic mutation test (see _build_fixture_repo) will remove."""
    halt = kanban_root / "HALT"
    halt.write_text("armed by the sentinel-bracket fixture\n", encoding="utf-8")
    return halt


def _fixture_temp_root(tmp_path: pathlib.Path) -> pathlib.Path:
    """Make and return a fixture runner's temp root under *tmp_path*.

    The fixture repo does not sit under <temp root>/projects/, so the runner
    resolves no project subtree and its listener check falls back to matching
    any TCP listener whose cwd or cmdline contains the temp root's basename.
    A basename unique to this call confines that match to listeners rooted in
    this temp root; a generic one such as "temp" would also match unrelated
    listeners on the host whose paths merely contain the word.
    """
    temp_dir = tmp_path / f"fixture-kanban-tmp-{uuid.uuid4().hex}"
    temp_dir.mkdir()
    return temp_dir


def _seed_stale_findings_file(temp_dir: pathlib.Path, findings_name: str) -> pathlib.Path:
    """Pre-seed a findings file that looks like it was left behind by a
    different worktree's invocation on a different branch -- the exact
    shape a consumer could find on disk during verification if the write
    were skipped on a failing run."""
    findings_path = temp_dir / "lint" / findings_name
    findings_path.parent.mkdir(parents=True, exist_ok=True)
    stale_doc = {
        "schema_version": 1,
        "generated_at": "2020-01-01T00:00:00+00:00",
        "runner": findings_name,
        "findings": [
            {
                "lint": "stale_finding_from_another_worktree",
                "severity": "quality",
                "summary": "left behind by a prior invocation on a different branch",
            }
        ],
    }
    findings_path.write_text(json.dumps(stale_doc), encoding="utf-8")
    return findings_path


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("runner_name", _RUNNER_NAMES)
def test_findings_file_replaced_on_pytest_failure(runner_name: str, tmp_path: pathlib.Path) -> None:
    """Regression guard for the acceptance-criteria case.

    Seeds a stale findings file, forces this run's own pytest phase to
    fail, and asserts the file was replaced by THIS run rather than left
    untouched. Against a runner whose pytest-failure exit skips the write,
    this test fails: the seeded stale content survives byte-for-byte.
    Against a runner that always writes the findings file before exiting,
    it passes.
    """
    fixture_root = _build_fixture_repo(tmp_path, runner_name, deliberately_fail=True)
    kanban_root = tmp_path / "safe_kanban_root"
    kanban_root.mkdir()
    temp_dir = _fixture_temp_root(tmp_path)

    config = _RUNNER_CONFIG[runner_name]
    findings_path = _seed_stale_findings_file(temp_dir, config["findings_name"])

    result = _run_runner_script(fixture_root, runner_name, kanban_root, temp_dir)

    assert result.returncode == 1, (
        f"a failing pytest phase must still exit 1 (the findings-file claim "
        f"leaves the exit status unchanged); got {result.returncode}\n"
        f"stdout: {result.stdout!r}\nstderr: {result.stderr!r}"
    )
    assert findings_path.is_file(), "the findings file must still exist after a failing run"

    doc = json.loads(findings_path.read_text(encoding="utf-8"))
    assert doc["generated_at"] != "2020-01-01T00:00:00+00:00", (
        "generated_at must reflect THIS invocation, not the pre-seeded stale "
        "one -- an unchanged timestamp means the write never happened"
    )
    finding_lints = [f.get("lint") for f in doc["findings"]]
    assert "stale_finding_from_another_worktree" not in finding_lints, (
        "the stale finding from the pre-seeded file must be gone -- the file "
        "must describe THIS run's findings (none, since every lint in this "
        "fixture is a no-op stub), not a prior invocation's"
    )
    assert doc["findings"] == [], (
        "every quality-class lint in this fixture is a no-op stub, so a " "correctly-generated findings array is empty"
    )
    assert doc["runner"] == runner_name

    assert "findings file written:" in result.stdout, (
        "the '[gated-runner] findings file written: ...' narration line must "
        "print on the failure path exactly as it does on the success path"
    )
    assert str(findings_path) in result.stdout, "the narration line must name the file that was actually written"
    assert "set unchanged by the suite" in result.stdout, (
        "the post-suite sentinel check must still run and print its "
        "'[pgai-sentinel] ... set unchanged by the suite' verdict on a "
        "failing pytest phase -- a runner that exits on the pytest failure "
        "before the check skips it exactly when a stray fixture is most likely"
    )


@pytest.mark.parametrize("runner_name", _RUNNER_NAMES)
def test_findings_file_still_written_on_pytest_success(runner_name: str, tmp_path: pathlib.Path) -> None:
    """Regression guard: moving the write from an unconditional bottom-of-
    script call to a CLEANUP_ON_EXIT_PRE_HOOK must not break the pre-existing
    success-path write."""
    fixture_root = _build_fixture_repo(tmp_path, runner_name, deliberately_fail=False)
    kanban_root = tmp_path / "safe_kanban_root"
    kanban_root.mkdir()
    temp_dir = _fixture_temp_root(tmp_path)

    config = _RUNNER_CONFIG[runner_name]
    findings_path = _seed_stale_findings_file(temp_dir, config["findings_name"])

    result = _run_runner_script(fixture_root, runner_name, kanban_root, temp_dir)

    assert result.returncode == 0, (
        f"a passing pytest phase must still exit 0; got {result.returncode}\n"
        f"stdout: {result.stdout!r}\nstderr: {result.stderr!r}"
    )
    doc = json.loads(findings_path.read_text(encoding="utf-8"))
    assert doc["generated_at"] != "2020-01-01T00:00:00+00:00"
    assert doc["findings"] == []
    assert "findings file written:" in result.stdout
    assert "set unchanged by the suite" in result.stdout, (
        "a green run with an untouched sentinel set still prints the "
        "'[pgai-sentinel] ... set unchanged by the suite' verdict line"
    )


@pytest.mark.parametrize("runner_name", _RUNNER_NAMES)
def test_sentinel_removal_reported_on_pytest_failure(runner_name: str, tmp_path: pathlib.Path) -> None:
    """A failing suite that also removed the live root's fleet HALT must
    still print the '[pgai-sentinel] REMOVED: <path>' narration, record a
    sentinel_leak finding in the findings file, and exit with pytest's own
    failure code.

    Against a runner that exits on the pytest failure before its post-suite
    checks, this test fails: no sentinel line prints and the findings array
    is empty even though the HALT is gone. The check is report-only, so the
    removed HALT is asserted to stay removed -- the runner narrates the
    mutation and never repairs it.
    """
    fixture_root = _build_fixture_repo(tmp_path, runner_name, deliberately_fail=True, removes_root_sentinel=True)
    kanban_root = tmp_path / "safe_kanban_root"
    kanban_root.mkdir()
    temp_dir = _fixture_temp_root(tmp_path)
    halt = _arm_fleet_halt(kanban_root)

    config = _RUNNER_CONFIG[runner_name]
    findings_path = _seed_stale_findings_file(temp_dir, config["findings_name"])

    result = _run_runner_script(fixture_root, runner_name, kanban_root, temp_dir)

    assert result.returncode == 1, (
        f"a failing pytest phase must still exit 1 -- the sentinel check is "
        f"report-only and never changes the runner's exit code; got "
        f"{result.returncode}\nstdout: {result.stdout!r}\nstderr: {result.stderr!r}"
    )
    assert not halt.exists(), (
        "the synthetic mutation test must have removed the HALT, and the "
        "runner must not have restored it -- the check reports, never repairs"
    )
    assert f"[pgai-sentinel] REMOVED: {halt}" in result.stdout, (
        "the post-suite sentinel check must run on a failing suite and name "
        f"the removed path\nstdout: {result.stdout!r}\nstderr: {result.stderr!r}"
    )
    assert "sentinel_leak: quality-class finding(s)" in result.stderr, (
        "the gated-runner wrapper must narrate the sentinel finding as " "non-blocking rather than aborting on it"
    )

    doc = json.loads(findings_path.read_text(encoding="utf-8"))
    assert doc["generated_at"] != "2020-01-01T00:00:00+00:00"
    sentinel_findings = [f for f in doc["findings"] if f.get("lint") == "sentinel_leak"]
    assert len(sentinel_findings) == 1, (
        "exactly one sentinel_leak finding must land in the findings file on "
        f"a failing suite that mutated the sentinel set; got {doc['findings']!r}"
    )
    assert sentinel_findings[0]["severity"] == "quality"
    assert sentinel_findings[0]["path"] == str(halt), "the per-instance finding must name the removed sentinel's path"
    assert sentinel_findings[0]["kind"] == "sentinel-removed", sentinel_findings[0]
    assert str(halt) in sentinel_findings[0]["cause"], sentinel_findings[0]
    assert (
        "exit_code" not in sentinel_findings[0]
    ), "a sentinel difference is recorded per instance, not as a coarse exit-code entry"


# ---------------------------------------------------------------------------
# The two fatal pre-flight gates that sit BEFORE the quality-class lint
# block (breakage-class, pytest-missing) -- the exit paths the findings-
# file write previously never reached at all, because the exit-time write
# hook used to be registered only after every quality-class lint had
# already run.
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("runner_name", _RUNNER_NAMES)
def test_findings_file_replaced_on_forced_breakage_class_abort(runner_name: str, tmp_path: pathlib.Path) -> None:
    """Guards against a breakage-class abort leaving a stale findings file.

    Seeds a stale findings file, then forces the breakage-class pre-flight
    gate itself to fail (rather than a pytest assertion) -- a fatal exit
    that a runner can reach before the findings-file write is ever
    registered. Against a runner that registers the findings-file write
    after the breakage gate, this test fails: the seeded stale content
    survives byte-for-byte, because the script exits before
    CLEANUP_ON_EXIT_PRE_HOOK is even assigned. Against a runner that
    installs the claim before either fatal gate it passes: the claim means
    the file is cleared for this run before the abort can happen, and the
    exit-time hook then records a "runner_incomplete" finding describing
    why this run has no quality-class findings -- distinguishing an
    honestly-aborted run from a clean pass that also produced zero
    findings.
    """
    fixture_root = _build_fixture_repo(tmp_path, runner_name, deliberately_fail=False, breakage_class_fails=True)
    kanban_root = tmp_path / "safe_kanban_root"
    kanban_root.mkdir()
    temp_dir = _fixture_temp_root(tmp_path)

    config = _RUNNER_CONFIG[runner_name]
    findings_path = _seed_stale_findings_file(temp_dir, config["findings_name"])

    result = _run_runner_script(fixture_root, runner_name, kanban_root, temp_dir)

    assert result.returncode == 1, (
        f"a forced breakage-class abort must still exit 1 (the findings-file "
        f"claim leaves the exit status unchanged); got {result.returncode}\n"
        f"stdout: {result.stdout!r}\nstderr: {result.stderr!r}"
    )
    assert "synthetic breakage-class failure" in result.stderr, (
        "the breakage-class gate's own diagnostic must still print exactly, " "unaltered by the findings-file claim"
    )
    assert "error:   run-" in result.stderr and "breakage-class-gate" in result.stderr, (
        "the dual-channel error contract's machine key must still print " "unchanged"
    )

    assert findings_path.is_file(), "the findings file must exist after a forced abort"
    doc = json.loads(findings_path.read_text(encoding="utf-8"))
    assert doc["generated_at"] != "2020-01-01T00:00:00+00:00", (
        "generated_at must reflect THIS invocation -- an unchanged timestamp "
        "means the findings-file write was skipped on this abort path"
    )
    finding_lints = [f.get("lint") for f in doc["findings"]]
    assert (
        "stale_finding_from_another_worktree" not in finding_lints
    ), "the stale finding from the pre-seeded file must be gone"
    assert finding_lints == ["runner_incomplete"], (
        "a run aborted at the breakage-class gate must carry exactly one "
        "runner_incomplete finding recording why -- this is what makes the "
        "file distinguishable from a clean pass with zero findings, which "
        "would otherwise be byte-identical in the findings array"
    )
    assert "breakage-class pre-flight gate" in doc["findings"][0]["summary"]


@pytest.mark.parametrize("runner_name", _RUNNER_NAMES)
def test_findings_file_replaced_on_forced_pytest_missing_abort(runner_name: str, tmp_path: pathlib.Path) -> None:
    """Same regression guard as the breakage-class case above, for the
    OTHER fatal pre-flight gate that sits before the quality-class lint
    block: pytest itself being unavailable."""
    fixture_root = _build_fixture_repo(tmp_path, runner_name, deliberately_fail=False)
    kanban_root = tmp_path / "safe_kanban_root"
    kanban_root.mkdir()
    temp_dir = _fixture_temp_root(tmp_path)

    config = _RUNNER_CONFIG[runner_name]
    findings_path = _seed_stale_findings_file(temp_dir, config["findings_name"])

    result = _run_runner_script_without_pytest(fixture_root, runner_name, kanban_root, temp_dir, tmp_path)

    assert result.returncode == 2, (
        f"a forced pytest-missing abort must still exit 2 (the findings-file "
        f"claim leaves the exit status unchanged); got {result.returncode}\n"
        f"stdout: {result.stdout!r}\nstderr: {result.stderr!r}"
    )
    assert "pytest is not installed" in result.stderr, (
        "the pytest-missing gate's own diagnostic must still print exactly, " "unaltered by the findings-file claim"
    )

    assert findings_path.is_file(), "the findings file must exist after a forced abort"
    doc = json.loads(findings_path.read_text(encoding="utf-8"))
    assert doc["generated_at"] != "2020-01-01T00:00:00+00:00", (
        "generated_at must reflect THIS invocation -- an unchanged timestamp "
        "means the findings-file write was skipped on this abort path"
    )
    finding_lints = [f.get("lint") for f in doc["findings"]]
    assert "stale_finding_from_another_worktree" not in finding_lints
    assert finding_lints == ["runner_incomplete"], (
        "a run aborted because pytest is missing must carry exactly one " "runner_incomplete finding recording why"
    )
    assert "pytest is not installed" in doc["findings"][0]["summary"]


# ---------------------------------------------------------------------------
# Post-suite hygiene checks record one finding per instance
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("runner_name", _RUNNER_NAMES)
def test_post_suite_residue_and_sentinel_changes_are_each_their_own_finding(
    runner_name: str, tmp_path: pathlib.Path
) -> None:
    """Two seeded bare-/tmp residue entries and two sentinel changes (the
    fleet HALT removed, a project HALT-AFTER added) reach the findings file
    as four per-instance findings, none of them a coarse exit-code entry,
    and the green suite still exits 0."""
    fixture_root = _build_fixture_repo(
        tmp_path,
        runner_name,
        deliberately_fail=False,
        removes_root_sentinel=True,
        seeds_hygiene_findings=True,
    )
    kanban_root = tmp_path / "safe_kanban_root"
    (kanban_root / "projects" / "demo").mkdir(parents=True)
    temp_dir = _fixture_temp_root(tmp_path)
    halt = _arm_fleet_halt(kanban_root)
    added = kanban_root / "projects" / "demo" / "HALT-AFTER"
    listing = tmp_path / "tmp_listing"
    listing.write_text("baseline-entry\n", encoding="utf-8")
    findings_path = temp_dir / "lint" / _RUNNER_CONFIG[runner_name]["findings_name"]

    result = _run_runner_script(
        fixture_root,
        runner_name,
        kanban_root,
        temp_dir,
        extra_env={"FIXTURE_TMP_LISTING": str(listing)},
    )

    assert result.returncode == 0, (
        "post-suite hygiene findings must never change a green run's exit code; "
        f"got {result.returncode}\nstdout: {result.stdout!r}\nstderr: {result.stderr!r}"
    )
    assert not halt.exists() and added.is_file(), "the check reports and never repairs"
    doc = json.loads(findings_path.read_text(encoding="utf-8"))
    residue = [f for f in doc["findings"] if f.get("lint") == "bare_tmp_cleanliness"]
    sentinels = [f for f in doc["findings"] if f.get("lint") == "sentinel_leak"]
    assert sorted(pathlib.Path(f["path"]).name for f in residue) == sorted(_SEEDED_RESIDUE), doc["findings"]
    assert {(f["kind"], f["path"]) for f in sentinels} == {
        ("sentinel-removed", str(halt)),
        ("sentinel-added", str(added)),
    }, doc["findings"]
    for finding in residue + sentinels:
        assert finding["severity"] == "quality"
        assert finding["path"] in finding["cause"], finding
        assert finding["remedy"], finding
        assert "exit_code" not in finding, f"a coarse exit-code entry was recorded: {finding}"
    assert "bare_tmp_cleanliness: quality-class finding(s) (2 per-instance)" in result.stderr
    assert "sentinel_leak: quality-class finding(s) (2 per-instance)" in result.stderr


# ---------------------------------------------------------------------------
# A crashing per-instance lint is one finding, never the end of the run
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("exit_code", [1, 2])
@pytest.mark.parametrize(("runner_name", "lint_script", "lint_name"), _PER_INSTANCE_LINT_SITES)
def test_crashing_per_instance_lint_is_recorded_and_the_run_reaches_pytest(
    runner_name: str, lint_script: str, lint_name: str, exit_code: int, tmp_path: pathlib.Path
) -> None:
    """A per-instance lint exiting 1 or 2 without writing its findings file
    leaves the run going: pytest runs, the findings file holds exactly one
    quality finding naming the lint and its exit code, and the run exits 0
    because pytest passed."""
    fixture_root = _build_fixture_repo(
        tmp_path, runner_name, deliberately_fail=False, crashing_lint=(lint_script, exit_code, False)
    )
    kanban_root = tmp_path / "safe_kanban_root"
    kanban_root.mkdir()
    temp_dir = _fixture_temp_root(tmp_path)
    findings_path = temp_dir / "lint" / _RUNNER_CONFIG[runner_name]["findings_name"]

    result = _run_runner_script(fixture_root, runner_name, kanban_root, temp_dir)

    assert result.returncode == 0, (
        f"the run's exit must be pytest's (green) alone; got {result.returncode}\n"
        f"stdout: {result.stdout!r}\nstderr: {result.stderr!r}"
    )
    assert "1 passed" in result.stdout, f"the run must reach pytest:\n{result.stdout}"
    assert "synthetic lint crash" in result.stdout, "the lint's own output prints in full"
    doc = json.loads(findings_path.read_text(encoding="utf-8"))
    assert [(f["lint"], f["severity"], f.get("exit_code")) for f in doc["findings"]] == [
        (lint_name, "quality", exit_code)
    ], doc["findings"]


def _stop_listener(pidfile: pathlib.Path) -> None:
    """Stop the listener whose pid *pidfile* names, if it wrote one and is
    still running."""
    if not pidfile.is_file():
        return
    try:
        os.kill(int(pidfile.read_text(encoding="utf-8")), signal.SIGTERM)
    except ProcessLookupError:
        pass


@pytest.mark.parametrize(
    ("runner_name", "inside_temp_root"),
    [("run-unit-tests.sh", False), ("run-integration-tests.sh", False), ("run-unit-tests.sh", True)],
)
def test_listener_check_reports_only_listeners_rooted_in_the_fixture_temp_root(
    runner_name: str, inside_temp_root: bool, tmp_path: pathlib.Path
) -> None:
    """A loopback listener started during the suite and alive at the
    post-suite check, whose cwd contains the word "temp" but lies outside
    the runner's temp root, is no finding of the run: the crashing-lint run
    records exactly its one crash finding and exits with pytest's verdict.
    The same listener started inside the temp root is reported, so the
    check did look."""
    if not (binary_available("ss") or binary_available("lsof")):
        narrate_binary_skip("lsof", label="listener-scope")
    fixture_root = _build_fixture_repo(
        tmp_path,
        runner_name,
        deliberately_fail=False,
        crashing_lint=("lint_hygiene.py", 1, False),
        starts_listener=True,
    )
    kanban_root = tmp_path / "safe_kanban_root"
    kanban_root.mkdir()
    temp_dir = _fixture_temp_root(tmp_path)
    listener_cwd = (temp_dir if inside_temp_root else tmp_path) / "test_live_temp_case0"
    listener_cwd.mkdir()
    pidfile = tmp_path / "listener.pid"
    findings_path = temp_dir / "lint" / _RUNNER_CONFIG[runner_name]["findings_name"]

    try:
        result = _run_runner_script(
            fixture_root,
            runner_name,
            kanban_root,
            temp_dir,
            extra_env={"FIXTURE_LISTENER_CWD": str(listener_cwd), "FIXTURE_LISTENER_PIDFILE": str(pidfile)},
        )
        diagnostic = f"stdout: {result.stdout!r}\nstderr: {result.stderr!r}"
        assert pidfile.is_file(), f"the fixture must have started its listener\n{diagnostic}"
        listener_pid = int(pidfile.read_text(encoding="utf-8"))
        os.kill(listener_pid, 0)  # still running when the post-suite check looked
    finally:
        _stop_listener(pidfile)

    assert result.returncode == 0, f"the run's exit must be pytest's (green) alone\n{diagnostic}"
    assert "2 passed" in result.stdout, f"the run must reach pytest:\n{result.stdout}"
    doc = json.loads(findings_path.read_text(encoding="utf-8"))
    expected = [("hygiene", "quality", 1)]
    if inside_temp_root:
        expected.append(("listener_cleanliness", "quality", None))
    assert [(f["lint"], f["severity"], f.get("exit_code")) for f in doc["findings"]] == expected, doc["findings"]
    listener_pids = [f.get("pid") for f in doc["findings"] if f["lint"] == "listener_cleanliness"]
    assert listener_pids == ([listener_pid] if inside_temp_root else []), doc["findings"]


@pytest.mark.parametrize("runner_name", _RUNNER_NAMES)
def test_crashing_lint_findings_file_is_merged_and_a_red_suite_still_exits_one(
    runner_name: str, tmp_path: pathlib.Path
) -> None:
    """A lint that wrote its findings file and then exited non-zero has both
    the crash and what it wrote recorded; the run's exit is a failing
    pytest's 1, not the lint's exit code."""
    fixture_root = _build_fixture_repo(
        tmp_path, runner_name, deliberately_fail=True, crashing_lint=("lint_hygiene.py", 2, True)
    )
    kanban_root = tmp_path / "safe_kanban_root"
    kanban_root.mkdir()
    temp_dir = _fixture_temp_root(tmp_path)
    findings_path = temp_dir / "lint" / _RUNNER_CONFIG[runner_name]["findings_name"]

    result = _run_runner_script(fixture_root, runner_name, kanban_root, temp_dir)

    assert result.returncode == 1, (
        f"a failing pytest phase exits 1 whatever the lint returned; got {result.returncode}\n"
        f"stdout: {result.stdout!r}\nstderr: {result.stderr!r}"
    )
    assert "1 failed" in result.stdout, f"the run must reach pytest:\n{result.stdout}"
    doc = json.loads(findings_path.read_text(encoding="utf-8"))
    assert [(f["lint"], f.get("exit_code")) for f in doc["findings"]] == [
        ("hygiene", 2),
        ("written_before_the_crash", None),
    ], doc["findings"]


# ---------------------------------------------------------------------------
# Pre-suite snapshots are removed once the post-suite checks have read them
# ---------------------------------------------------------------------------


def _snapshot_names(names) -> list[str]:
    return sorted(name for name in names if name.startswith(_SNAPSHOT_PREFIXES))


@pytest.mark.parametrize("deliberately_fail", [False, True], ids=["green", "red"])
@pytest.mark.parametrize("runner_name", _RUNNER_NAMES)
def test_presuite_snapshots_are_gone_after_the_run_and_the_checks_still_report(
    runner_name: str, deliberately_fail: bool, tmp_path: pathlib.Path
) -> None:
    fixture_root = _build_fixture_repo(
        tmp_path, runner_name, deliberately_fail=deliberately_fail, records_temp_root_listing=True
    )
    kanban_root = tmp_path / "safe_kanban_root"
    kanban_root.mkdir()
    temp_dir = _fixture_temp_root(tmp_path)
    listing = tmp_path / "temp_root_during_pytest"

    result = _run_runner_script(
        fixture_root,
        runner_name,
        kanban_root,
        temp_dir,
        extra_env={"FIXTURE_TEMP_ROOT_LISTING": str(listing), "FIXTURE_LIVE_TEMP_ROOT": str(temp_dir)},
    )
    diagnostic = f"exit {result.returncode}\nstdout: {result.stdout!r}\nstderr: {result.stderr!r}"

    assert result.returncode == (1 if deliberately_fail else 0), diagnostic
    during = _snapshot_names(listing.read_text(encoding="utf-8").split())
    assert [name.split(".")[0] + "." for name in during] == sorted(_SNAPSHOT_PREFIXES), (
        f"the run must have taken all three snapshots before pytest; the temp root held {during}\n{diagnostic}"
    )
    left = _snapshot_names(str(p.relative_to(temp_dir)) for p in temp_dir.rglob("*"))
    assert left == [], f"pre-suite snapshots left behind: {left}\n{diagnostic}"
    for verdict in (
        "[gated-runner] bare_tmp_cleanliness: OK",
        "[gated-runner] listener_cleanliness: OK",
        "set unchanged by the suite",
        "[gated-runner] sentinel_leak: OK",
    ):
        assert verdict in result.stdout, f"post-suite check verdict missing: {verdict!r}\n{diagnostic}"
    assert "presuite_snapshot_cleanup" not in result.stderr, diagnostic


# ---------------------------------------------------------------------------
# The unit runner's scratch root
# ---------------------------------------------------------------------------


def _scratch_root_named(stdout: str) -> pathlib.Path:
    prefix = "Scratch root for this run: "
    lines = [line for line in stdout.splitlines() if line.startswith(prefix)]
    assert len(lines) == 1, f"the run must name its scratch root once:\n{stdout}"
    return pathlib.Path(lines[0][len(prefix) :].split(" (", 1)[0])


@pytest.mark.parametrize("deliberately_fail", [False, True], ids=["green", "red"])
def test_unit_runner_keeps_fixture_writes_in_its_scratch_root_and_releases_it_by_verdict(
    deliberately_fail: bool, tmp_path: pathlib.Path
) -> None:
    runner_name = "run-unit-tests.sh"
    fixture_root = _build_fixture_repo(tmp_path, runner_name, deliberately_fail=deliberately_fail, scratch_probe=True)
    kanban_root = tmp_path / "safe_kanban_root"
    kanban_root.mkdir()
    temp_dir = _fixture_temp_root(tmp_path)
    scratch_parent = tmp_path / "scratch_parent"
    scratch_parent.mkdir()
    record = tmp_path / "scratch_record"

    result = _run_runner_script(
        fixture_root,
        runner_name,
        kanban_root,
        temp_dir,
        extra_env={"FIXTURE_SCRATCH_RECORD": str(record), "PGAI_TEST_TEMP_PARENT": str(scratch_parent)},
    )
    diagnostic = f"exit {result.returncode}\nstdout: {result.stdout!r}\nstderr: {result.stderr!r}"

    assert result.returncode == (1 if deliberately_fail else 0), diagnostic
    scratch = _scratch_root_named(result.stdout)
    assert scratch.parent == scratch_parent and scratch.name.startswith("pgai-test-run."), diagnostic
    written = dict(line.split("\t", 1) for line in record.read_text(encoding="utf-8").splitlines())
    assert sorted(written) == ["mktemp", "no-paths", "pgai-temp-dir", "tmp-root"], diagnostic
    for case, folder in written.items():
        assert pathlib.Path(folder).is_relative_to(scratch), f"{case} wrote {folder}, outside {scratch}\n{diagnostic}"
    assert not list(temp_dir.rglob("scratch-probe-*")), f"a fixture write reached the runner's temp root\n{diagnostic}"
    assert (temp_dir / "lint" / "findings-unit.json").is_file(), "the findings file must stay at the temp root"
    if deliberately_fail:
        assert scratch.is_dir(), f"a red run must keep its scratch root\n{diagnostic}"
        assert f"scratch root kept for inspection (exit 1): {scratch}" in result.stderr, diagnostic
        assert [p.name.split("-")[0] for p in (scratch / "pytest").iterdir()] == ["unit"], diagnostic
    else:
        assert not scratch.exists(), f"a green run must remove its scratch root\n{diagnostic}"
        assert list(scratch_parent.iterdir()) == [], diagnostic


def test_unit_runner_targeted_run_writes_its_exit_file_at_the_temp_root_and_removes_its_scratch_root(
    tmp_path: pathlib.Path,
) -> None:
    runner_name = "run-unit-tests.sh"
    fixture_root = _build_fixture_repo(tmp_path, runner_name, deliberately_fail=False)
    kanban_root = tmp_path / "safe_kanban_root"
    kanban_root.mkdir()
    (kanban_root / "kanban.cfg").write_text("[testing]\nworkers = 1\n", encoding="utf-8")
    temp_dir = _fixture_temp_root(tmp_path)
    scratch_parent = tmp_path / "scratch_parent"
    scratch_parent.mkdir()
    env = dict(os.environ)
    env.pop("PYTEST_ADDOPTS", None)
    env.update(
        {
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(kanban_root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(temp_dir),
            "PGAI_TEST_TEMP_PARENT": str(scratch_parent),
        }
    )
    script = fixture_root / "team" / "scripts" / runner_name

    result = subprocess.run(
        ["bash", str(script), "--files", "tests/unit/test_fixture_marker.py"],
        capture_output=True,
        text=True,
        timeout=60,
        env=env,
        cwd=str(fixture_root),
    )

    assert result.returncode == 0, f"stdout: {result.stdout!r}\nstderr: {result.stderr!r}"
    assert (temp_dir / "targeted-unit.exit").read_text(encoding="utf-8") == "0\n"
    assert list(scratch_parent.iterdir()) == [], "the green targeted run must remove its scratch root"


# ---------------------------------------------------------------------------
# The unit runner's live temp check
# ---------------------------------------------------------------------------


def _run_live_temp_case(tmp_path: pathlib.Path, setting: str | None, *, deliberately_fail: bool = False):
    """Run the unit runner over the *writes_live_temp_root* fixture with
    [testing] live_temp_check = *setting* (absent when None); return the
    result, the paths of its live_temp findings and the runner's temp root."""
    runner_name = "run-unit-tests.sh"
    fixture_root = _build_fixture_repo(
        tmp_path, runner_name, deliberately_fail=deliberately_fail, writes_live_temp_root=True
    )
    kanban_root = tmp_path / "safe_kanban_root"
    kanban_root.mkdir()
    (kanban_root / "projects.cfg").write_text("[project:demo]\npriority = 1\n", encoding="utf-8")
    cfg = "[testing]\nworkers = 1\n" + (f"live_temp_check = {setting}\n" if setting is not None else "")
    (kanban_root / "kanban.cfg").write_text(cfg, encoding="utf-8")
    temp_dir = _fixture_temp_root(tmp_path)
    scratch_parent = tmp_path / "scratch_parent"
    scratch_parent.mkdir()
    result = _run_runner_script(
        fixture_root,
        runner_name,
        kanban_root,
        temp_dir,
        extra_env={
            "FIXTURE_LIVE_TEMP_ROOT": str(temp_dir),
            "PGAI_TEST_TEMP_PARENT": str(scratch_parent),
            # The fixture tree carries scripts/ only; the lister is the package's.
            "PYTHONPATH": str(_TEAM_DIR),
        },
    )
    doc = json.loads((temp_dir / "lint" / "findings-unit.json").read_text(encoding="utf-8"))
    live = sorted(f["path"] for f in doc["findings"] if f.get("lint") == "live_temp")
    return result, live, temp_dir


@pytest.mark.parametrize(
    ("setting", "deliberately_fail", "expected_exit"),
    [
        pytest.param(None, False, 0, id="default-is-warn-green"),
        pytest.param("warn", True, 1, id="warn-red-keeps-pytests-exit"),
        pytest.param("WARN", False, 0, id="warn-any-case"),
    ],
)
def test_live_temp_check_under_warn_records_each_entry_and_keeps_pytests_exit(
    setting: str | None, deliberately_fail: bool, expected_exit: int, tmp_path: pathlib.Path
) -> None:
    result, live, temp_dir = _run_live_temp_case(tmp_path, setting, deliberately_fail=deliberately_fail)
    diagnostic = f"exit {result.returncode}\nstdout: {result.stdout!r}\nstderr: {result.stderr!r}"

    assert result.returncode == expected_exit, diagnostic
    assert live == [str(temp_dir / name) for name in _LIVE_TEMP_REPORTED], diagnostic
    for name in _LIVE_TEMP_REPORTED:
        assert f"[pgai-live-temp]   {temp_dir / name}" in result.stdout, diagnostic
    assert "live_temp: quality-class finding(s) (2 per-instance)" in result.stderr, diagnostic
    assert "run-unit-tests.live-temp-entries" not in result.stderr, diagnostic


def test_live_temp_check_under_fail_fails_a_green_run(tmp_path: pathlib.Path) -> None:
    result, live, temp_dir = _run_live_temp_case(tmp_path, "fail")
    diagnostic = f"exit {result.returncode}\nstdout: {result.stdout!r}\nstderr: {result.stderr!r}"

    assert result.returncode == 1, diagnostic
    assert "2 passed" in result.stdout, diagnostic
    assert live == [str(temp_dir / name) for name in _LIVE_TEMP_REPORTED], diagnostic
    assert "run-unit-tests.live-temp-entries" in result.stderr, diagnostic
    assert "Unit tests PASSED" not in result.stdout, diagnostic


def test_live_temp_check_off_takes_no_listing(tmp_path: pathlib.Path) -> None:
    result, live, _ = _run_live_temp_case(tmp_path, "off")
    diagnostic = f"exit {result.returncode}\nstdout: {result.stdout!r}\nstderr: {result.stderr!r}"

    assert result.returncode == 0, diagnostic
    assert live == [], diagnostic
    assert "Live temp check: off" in result.stdout, diagnostic
    assert "Checking the live temp root" not in result.stdout, diagnostic
    assert "[pgai-live-temp]" not in result.stdout + result.stderr, diagnostic


def test_live_temp_check_with_an_unaccepted_value_warns_once_and_acts_as_warn(tmp_path: pathlib.Path) -> None:
    result, live, temp_dir = _run_live_temp_case(tmp_path, "loud")
    diagnostic = f"exit {result.returncode}\nstdout: {result.stdout!r}\nstderr: {result.stderr!r}"

    assert result.returncode == 0, diagnostic
    warnings = [line for line in result.stderr.splitlines() if "live_temp_check='loud'" in line]
    assert len(warnings) == 1 and "warn|fail|off" in warnings[0], diagnostic
    assert live == [str(temp_dir / name) for name in _LIVE_TEMP_REPORTED], diagnostic
