"""
test_overwatch_code_graph_health_bash.py
========================================
``scripts/lib/overwatch-checks/check-code-graph-health.sh`` -- the OVERWATCH
check that runs the code-graph health module for every project, sweeps the
caches whose root is gone, and logs only what was repaired or is degraded.

Covered, each against a throwaway kanban root under pytest's tmp_path:

  1. ``overwatch-sweep.sh --only code-graph-health`` over one healthy, one
     repairable (a commit after the build) and one degraded (a cold build
     recorded at 80% of the box) project: one sweep line per project naming
     its verdict, and check action-log rows for the repaired and the degraded
     project only.
  2. The operator inbox, over the same three projects: exactly one
     ``code-graph-health`` entry opens, for the degraded project, naming the
     project, the failing probe and reason, the repairs tried, a fixing
     command that runs as printed and the ``enabled = false`` way out; the
     healthy and repaired projects get no inbox file. A second sweep opens no
     second entry; once the fault is removed the next sweep answers the
     entry ``healthy again at <UTC time>`` and closes it, and an entry the
     operator already answered keeps that answer. An inbox the step cannot
     write is one clause on the sweep line and one
     ``code-graph-health-inbox-error`` row, and the sweep goes on.
  3. A cache whose root was deleted by hand is removed by the check's sweep
     and counted in that project's health.json; the dev tree's own cache stays.
  4. A running code-graph build holding the root's ``graph.sqlite.building-<pid>`` scratch
     file: no second build, the cache is unchanged, the line reads
     ``build in progress`` and nothing is logged.
  5. A module call that raises (the health record's path is a directory) or
     fails: one stderr line and one ``code-graph-health-error`` row, the cache
     byte-identical, status 0 under ``set -euo pipefail``, and the sweep goes
     on to the next project.
  6. Under a project HALT, the fleet-wide HALT or HALT_OVERWATCH the check
     builds and sweeps nothing, writes no inbox entry, and narrates the
     deferred repair as the other auto-fix checks do; the HALT file is left
     byte-identical.
  7. The module declares no kanban-only scope and is executable.

The dev trees are git checkouts of the ``pybash`` fixture under
team/tests/fixtures/codegraph/. No test touches the live install, and no
fault is produced with host load: the headroom fault is a recorded cold-build
time.
"""

from __future__ import annotations

import os
import pathlib
import re
import shlex
import shutil
import subprocess
import sys

import pytest

from pgai_agent_kanban.codegraph import builder, dispatch, health
from pgai_agent_kanban.codegraph.store import GraphStore
from pgai_agent_kanban.ops.context import OpsContext
from pgai_agent_kanban.overwatch import inbox
from tests.fixtures.binary_guard import require_binary
from tests.unit.shell_harness import run_bash

_TEAM_DIR = pathlib.Path(__file__).resolve().parents[2]
_SWEEP = "scripts/overwatch-sweep.sh"
_CHECK = _TEAM_DIR / "scripts" / "lib" / "overwatch-checks" / "check-code-graph-health.sh"
_LIB = _TEAM_DIR / "scripts" / "lib"
_FIXTURE = _TEAM_DIR / "tests" / "fixtures" / "codegraph" / "pybash"
_NAME = "check-code-graph-health"
_GIT_IDENTITY = ("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "-c", "commit.gpgsign=false")


@pytest.fixture(autouse=True)
def _require_git() -> None:
    """Every dev tree here is a real git checkout."""
    require_binary("git", label="overwatch-code-graph-health")


def _git(root: pathlib.Path, *args: str) -> str:
    proc = subprocess.run(["git", "-C", str(root), *_GIT_IDENTITY, *args], capture_output=True, text=True, check=True)
    return proc.stdout


class _Fleet:
    """A throwaway kanban root whose registered projects each have a fixture dev tree."""

    def __init__(self, tmp_path: pathlib.Path) -> None:
        self.tmp_path = tmp_path
        self.root = tmp_path / "kanban"
        self.projects: list[str] = []
        for sub in ("locks", "logs", "tmp"):
            (self.root / sub).mkdir(parents=True)
        (self.root / "kanban.cfg").write_text("[wake]\n", encoding="utf-8")

    def add(self, name: str, *, build: bool = True) -> pathlib.Path:
        """Register *name* with a committed copy of the fixture as its dev tree; build its graph unless told not to."""
        proj = self.root / "projects" / name
        (proj / "overwatch" / "backups").mkdir(parents=True)
        (proj / "overwatch" / "actions.log").write_text("", encoding="utf-8")
        dev = (self.tmp_path / "repos" / name).resolve()
        shutil.copytree(_FIXTURE, dev)
        _git(dev, "init", "-q", "-b", "main")
        _git(dev, "add", "-A")
        _git(dev, "commit", "-q", "-m", "fixture")
        (proj / "project.cfg").write_text(
            f"[project]\nproject_name = {name}\nbranch_prefix =\npush_to_remote = false\ndev_tree_path = {dev}\n",
            encoding="utf-8",
        )
        self.projects.append(name)
        (self.root / "projects.cfg").write_text(
            "".join(f"[project:{p}]\npriority = {i + 1}\n\n" for i, p in enumerate(self.projects)), encoding="utf-8"
        )
        if build:
            assert builder.cold_build(name, kanban_root=self.root).built
        return dev

    def env(self, **extra: str) -> dict[str, str]:
        return {
            "KANBAN_ROOT": str(self.root),
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(self.root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(self.root / "tmp"),
            "GIT_CEILING_DIRECTORIES": str(self.tmp_path),
            "HALT_OVERWATCH": "",
            **extra,
        }

    def location(self, name: str) -> builder.CacheLocation:
        return builder.locate(name, kanban_root=self.root)

    def cache(self, name: str) -> dict[str, bytes]:
        """Every file under the project's code-graph roots, with its bytes."""
        roots = self.location(name).roots_dir
        return {str(p.relative_to(roots)): p.read_bytes() for p in sorted(roots.rglob("*")) if p.is_file()}

    def rows(self, name: str, check: str = _NAME) -> list[tuple[str, ...]]:
        """The project's action-log rows written by *check*, as (name, target, action, backup, reason)."""
        text = (self.root / "projects" / name / "overwatch" / "actions.log").read_text(encoding="utf-8")
        rows = [tuple(line.split("\t")[1:6]) for line in text.splitlines() if line.strip()]
        return [row for row in rows if row[0] == check]

    def record(self, name: str) -> dict:
        return health.read_record(name, kanban_root=self.root) or {}

    def inbox_file(self, name: str) -> pathlib.Path:
        return self.root / "projects" / name / inbox.INBOX_FILENAME

    def inbox(self, name: str) -> inbox.Inbox:
        return inbox.read_inbox(OpsContext(kanban_root=self.root), name)

    def sweep(self, **extra: str):
        return run_bash(self.tmp_path, f"bash {_SWEEP} --only code-graph-health", extra_env=self.env(**extra), timeout=300)

    def call_check(self, project: str, prelude: str = "", **extra: str):
        """Source the libraries the sweep loads and the check, under strict mode, call it, then print a marker."""
        libs = " ".join(
            f"source {_LIB / lib}" + " &&"
            for lib in ("temp.sh", "project_paths.sh", "projects.sh", "overwatch_lib.sh", "overwatch_protocol.sh")
        )
        script = (
            "set -euo pipefail\n"
            f"{libs} true\n"
            f"{prelude}\n"
            f"export OVERWATCH_PROJECT={project}\n"
            f"source {_CHECK}\n"
            "overwatch_check_code_graph_health\n"
            'echo "check returned $?; next check runs"\n'
        )
        return run_bash(self.tmp_path, script, extra_env=self.env(**extra), timeout=300)


def _lines(stderr: str, project: str) -> list[str]:
    return [line for line in stderr.splitlines() if line.startswith(f"{_NAME}: [{project}]")]


def _add_commit(dev: pathlib.Path) -> None:
    geometry = dev / "shapes" / "geometry.py"
    geometry.write_text(geometry.read_text(encoding="utf-8") + "\n\ndef volume(w, h, d):\n    return w * h * d\n")
    _git(dev, "commit", "-q", "-am", "add volume")


def _record_slow_cold_build(fleet: _Fleet, name: str, fraction: float = health.HEADROOM_FRACTION) -> None:
    seconds = fraction * dispatch.DISPATCH_BUILD_SECONDS_DEFAULT
    with GraphStore(fleet.location(name).graph_path) as store:
        store.set_meta(builder.META_COLD_BUILD_SECONDS, f"{seconds:.3f}")


def _orphan_cache(fleet: _Fleet, name: str) -> pathlib.Path:
    """Build a cache for a second checkout of *name*'s dev tree, then delete that checkout; its cache directory."""
    other = (fleet.tmp_path / "gone" / name).resolve()
    shutil.copytree(fleet.location(name).root, other)
    result = builder.cold_build(name, other, kanban_root=fleet.root)
    assert result.built
    graph_dir = builder.locate(name, other, kanban_root=fleet.root).graph_dir
    shutil.rmtree(other)
    assert graph_dir.is_dir()
    return graph_dir


# -- 1. one line per project, rows for repaired and degraded only ---------------


def test_a_sweep_prints_one_line_per_project_and_logs_the_repaired_and_degraded_only(tmp_path):
    fleet = _Fleet(tmp_path)
    fleet.add("healthy-proj")
    _add_commit(fleet.add("repairable-proj"))
    fleet.add("degraded-proj")
    _record_slow_cold_build(fleet, "degraded-proj")

    result = fleet.sweep()

    assert result.returncode == 0, result.stderr
    expected = {"healthy-proj": "healthy", "repairable-proj": "repaired", "degraded-proj": "degraded"}
    for name, verdict in expected.items():
        lines = _lines(result.stderr, name)
        assert len(lines) == 1, (name, result.stderr)
        assert lines[0].startswith(f"{_NAME}: [{name}] {verdict}"), lines
        tail = "; inbox: opened INBOX-0001" if verdict == "degraded" else ""
        assert lines[0].endswith(f"orphan caches swept: 0{tail}"), lines
        assert fleet.record(name)["verdict"] == verdict
    assert fleet.rows("healthy-proj") == []
    repaired = fleet.rows("repairable-proj")
    assert [row[2] for row in repaired] == ["code-graph-health-repaired"], repaired
    assert "refresh for current ok" in repaired[0][4]
    degraded = fleet.rows("degraded-proj")
    assert [row[2] for row in degraded] == ["code-graph-health-degraded"], degraded
    assert "headroom:" in degraded[0][4] and "repairs tried: none" in degraded[0][4]
    assert "3 project(s) swept, 0 error(s)" in result.stderr


# -- 2. the operator inbox -----------------------------------------------------


def _three_projects(fleet: _Fleet) -> None:
    fleet.add("healthy-proj")
    _add_commit(fleet.add("repairable-proj"))
    fleet.add("degraded-proj")
    _record_slow_cold_build(fleet, "degraded-proj")


def test_a_sweep_opens_one_inbox_entry_for_the_degraded_project_only(tmp_path):
    fleet = _Fleet(tmp_path)
    _three_projects(fleet)

    result = fleet.sweep()

    assert result.returncode == 0, result.stderr
    assert not fleet.inbox_file("healthy-proj").exists()
    assert not fleet.inbox_file("repairable-proj").exists()
    (entry,) = fleet.inbox("degraded-proj").open
    assert entry.source == "code-graph-health"
    assert "project degraded-proj" in entry.question and "headroom probe" in entry.question
    assert "The headroom probe found: the last cold build took 48 s" in entry.meanwhile
    assert "Repairs tried: none." in entry.meanwhile
    cfg = fleet.root / "projects" / "degraded-proj" / "project.cfg"
    assert f"enabled = false under [codegraph] in {cfg}" in entry.how_to_answer
    assert f"dispatch_build_seconds in {fleet.root / 'kanban.cfg'} (now 60)" in entry.how_to_answer

    # The fixing command runs as printed: here, the health check it names, after the fault is removed.
    _record_slow_cold_build(fleet, "degraded-proj", fraction=0.1)
    (fleet.root / "scripts").symlink_to(_TEAM_DIR / "scripts", target_is_directory=True)
    command = re.search(r"then run (.+?)\. Or turn", entry.how_to_answer).group(1)
    assert shlex.split(command)[0] == str(fleet.root / "scripts" / "code-graph.sh")
    fixed = run_bash(tmp_path, command, extra_env=fleet.env(), timeout=300)
    assert fixed.returncode == 0 and "healthy" in fixed.stdout, fixed.stdout + fixed.stderr


@pytest.mark.parametrize("operator_answer", [None, "raising the box tonight"], ids=["unanswered", "answered"])
def test_a_second_sweep_opens_no_second_entry_and_a_healthy_sweep_closes_it(tmp_path, operator_answer):
    fleet = _Fleet(tmp_path)
    _three_projects(fleet)
    assert fleet.sweep().returncode == 0
    (entry,) = fleet.inbox("degraded-proj").open

    again = fleet.sweep()

    assert again.returncode == 0, again.stderr
    (line,) = _lines(again.stderr, "degraded-proj")
    assert line.endswith(f"; inbox: {entry.entry_id} still open"), line
    assert [e.entry_id for e in fleet.inbox("degraded-proj").open] == [entry.entry_id]
    if operator_answer:
        inbox.answer_entry(OpsContext(kanban_root=fleet.root), "degraded-proj", entry.entry_id, operator_answer)

    _record_slow_cold_build(fleet, "degraded-proj", fraction=0.1)
    healed = fleet.sweep()

    assert healed.returncode == 0, healed.stderr
    (line,) = _lines(healed.stderr, "degraded-proj")
    assert line.startswith(f"{_NAME}: [degraded-proj] healthy"), line
    assert line.endswith(f"; inbox: closed {entry.entry_id} (healthy again)"), line
    state = fleet.inbox("degraded-proj")
    assert state.open == () and [e.entry_id for e in state.done] == [entry.entry_id]
    checked = fleet.record("degraded-proj")["checked_at"]
    assert state.done[0].answer == (operator_answer or f"healthy again at {checked}")
    assert fleet.rows("degraded-proj")[-1][2] == "code-graph-health-degraded", "a healthy sweep logged a row"
    assert not fleet.inbox_file("healthy-proj").exists()


def test_an_inbox_the_step_cannot_write_is_one_logged_clause_and_the_sweep_goes_on(tmp_path):
    fleet = _Fleet(tmp_path)
    fleet.add("degraded-proj")
    _record_slow_cold_build(fleet, "degraded-proj")
    fleet.add("next-proj")
    fleet.inbox_file("degraded-proj").mkdir()

    result = fleet.sweep()

    assert result.returncode == 0, result.stderr
    (line,) = _lines(result.stderr, "degraded-proj")
    assert line.startswith(f"{_NAME}: [degraded-proj] degraded: headroom: "), line
    assert "; inbox not updated: inbox." in line, line
    actions = [row[2] for row in fleet.rows("degraded-proj")]
    assert actions == ["code-graph-health-degraded", "code-graph-health-inbox-error"], actions
    assert "inbox not updated: inbox." in fleet.rows("degraded-proj")[1][4]
    assert fleet.inbox_file("degraded-proj").is_dir()
    (next_line,) = _lines(result.stderr, "next-proj")
    assert next_line.startswith(f"{_NAME}: [next-proj] healthy"), result.stderr
    assert "2 project(s) swept, 0 error(s)" in result.stderr


def test_a_project_with_the_graph_turned_off_prints_not_applicable_and_logs_nothing(tmp_path):
    fleet = _Fleet(tmp_path)
    fleet.add("off-proj", build=False)
    cfg = fleet.root / "projects" / "off-proj" / "project.cfg"
    cfg.write_text(cfg.read_text(encoding="utf-8") + "\n[codegraph]\nenabled = false\n", encoding="utf-8")

    result = fleet.sweep()

    assert result.returncode == 0, result.stderr
    lines = _lines(result.stderr, "off-proj")
    assert len(lines) == 1 and lines[0].startswith(f"{_NAME}: [off-proj] not applicable: "), result.stderr
    assert fleet.rows("off-proj") == []
    assert not fleet.inbox_file("off-proj").exists()
    assert not fleet.location("off-proj").roots_dir.exists()


# -- 3. the orphan-cache sweep -------------------------------------------------


def test_a_cache_whose_root_was_deleted_is_swept_and_counted_in_the_record(tmp_path):
    fleet = _Fleet(tmp_path)
    fleet.add("demo")
    orphan = _orphan_cache(fleet, "demo")
    own = fleet.location("demo").graph_dir

    result = fleet.sweep()

    assert result.returncode == 0, result.stderr
    assert not orphan.exists(), "the cache of a deleted root was not swept"
    assert own.is_dir() and fleet.location("demo").graph_path.is_file()
    assert fleet.record("demo")["orphans_swept"] == 1
    assert fleet.record("demo")["verdict"] == "healthy"
    (line,) = _lines(result.stderr, "demo")
    assert line.endswith("orphan caches swept: 1"), line
    assert fleet.rows("demo") == []


# -- 4. a build in progress ----------------------------------------------------


def test_a_live_build_of_the_root_starts_no_second_build_and_reports_build_in_progress(tmp_path):
    fleet = _Fleet(tmp_path)
    fleet.add("demo")
    fleet.location("demo").graph_path.unlink()
    # The holder's command line names the code graph, as a running build's does.
    holder = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(120)", "-m", "pgai_agent_kanban.codegraph.dispatch"]
    )
    try:
        scratch = fleet.location("demo").graph_dir / f"{builder.GRAPH_FILE}.building-{holder.pid}"
        scratch.write_bytes(b"")
        before = fleet.cache("demo")

        result = fleet.sweep()

        assert result.returncode == 0, result.stderr
        assert fleet.cache("demo") == before, "a run during a live build changed the cache"
        (line,) = _lines(result.stderr, "demo")
        assert line.startswith(f"{_NAME}: [demo] build in progress: ") and scratch.name in line, line
        assert fleet.rows("demo") == []
        assert fleet.record("demo")["repairs"] == []
    finally:
        holder.kill()
        holder.wait()


# -- 5. a failing module call ----------------------------------------------------


def _break_the_record(fleet: _Fleet, name: str) -> None:
    """Make health.json a directory, so the module raises when it writes the record."""
    (fleet.root / "projects" / name / "codegraph" / health.HEALTH_FILE).mkdir()


def test_a_module_that_raises_is_one_logged_line_and_the_sweep_goes_on_to_the_next_project(tmp_path):
    fleet = _Fleet(tmp_path)
    fleet.add("broken-proj")
    fleet.add("next-proj")
    _break_the_record(fleet, "broken-proj")
    before = fleet.cache("broken-proj")

    result = fleet.sweep()

    assert result.returncode == 0, result.stderr
    (line,) = _lines(result.stderr, "broken-proj")
    assert "health check failed: pgai_agent_kanban.codegraph.health exited 1" in line, line
    assert "Traceback" not in result.stderr, "the module's traceback reached the sweep output"
    assert [row[2] for row in fleet.rows("broken-proj")] == ["code-graph-health-error"]
    assert fleet.cache("broken-proj") == before, "a failed module call changed the cache"
    sweep_log = (fleet.root / "projects" / "broken-proj" / "logs" / "overwatch" / "sweep.log").read_text()
    assert "\tcheck-ok\tnone\tcode-graph-health" in sweep_log and "\tcheck-error\t" not in sweep_log
    (next_line,) = _lines(result.stderr, "next-proj")
    assert next_line.startswith(f"{_NAME}: [next-proj] healthy"), result.stderr


@pytest.mark.parametrize(
    ("prelude", "exit_text"),
    [
        pytest.param("", "exited 1", id="module-raises"),
        pytest.param("pp_run_ops() { echo 'refused: no such graph' >&2; return 2; }", "exited 2: refused", id="fails"),
    ],
)
def test_a_failing_module_call_returns_a_status_that_halts_nothing_under_strict_mode(tmp_path, prelude, exit_text):
    fleet = _Fleet(tmp_path)
    fleet.add("demo")
    _break_the_record(fleet, "demo")
    before = fleet.cache("demo")

    result = fleet.call_check("demo", prelude)

    assert result.returncode == 0, result.stderr
    assert "check returned 0; next check runs" in result.stdout, result.stderr
    (line,) = _lines(result.stderr, "demo")
    assert exit_text in line, line
    assert [row[2] for row in fleet.rows("demo")] == ["code-graph-health-error"]
    assert fleet.cache("demo") == before


# -- 6. HALT and HALT_OVERWATCH ------------------------------------------------


def test_under_a_project_halt_the_sweep_repairs_and_sweeps_nothing_and_defers_the_fix(tmp_path):
    fleet = _Fleet(tmp_path)
    _add_commit(fleet.add("demo"))
    orphan = _orphan_cache(fleet, "demo")
    halt = fleet.root / "projects" / "demo" / "HALT"
    halt.write_text("operator halt: hand patch in progress\n", encoding="utf-8")
    before = fleet.cache("demo")

    result = fleet.sweep()

    assert result.returncode == 0, result.stderr
    assert fleet.cache("demo") == before, "a halted project's graph was rebuilt or swept"
    assert orphan.is_dir()
    assert halt.read_text(encoding="utf-8") == "operator halt: hand patch in progress\n"
    (line,) = _lines(result.stderr, "demo")
    assert line.startswith(f"{_NAME}: [demo] degraded: current: "), line
    assert f"(HALT present at {halt}: checked read-only, nothing repaired or swept)" in line
    assert "error:   overwatch.fix_deferred_halt_present" in result.stderr
    assert "OVERWATCH left the code-graph refresh unrun" in result.stderr
    deferred = fleet.rows("demo", "overwatch-halt-first-fix")
    assert [(row[1], row[2]) for row in deferred] == [("the code-graph refresh", "fix-deferred")], deferred
    assert [row[2] for row in fleet.rows("demo")] == ["code-graph-health-degraded"]
    assert fleet.record("demo")["repair_allowed"] is False
    assert not fleet.inbox_file("demo").exists(), "a halted check wrote to the operator inbox"


@pytest.mark.parametrize(
    ("flag", "env", "narration"),
    [
        pytest.param("HALT", {}, "fix deferred: HALT present at", id="fleet-halt"),
        pytest.param("HALT_OVERWATCH", {}, "HALT_OVERWATCH guard tripped; the code-graph refresh not run", id="flag"),
        pytest.param(None, {"HALT_OVERWATCH": "1"}, "HALT_OVERWATCH guard tripped", id="env-var"),
    ],
)
def test_under_the_fleet_halt_or_halt_overwatch_the_check_builds_nothing(tmp_path, flag, env, narration):
    fleet = _Fleet(tmp_path)
    _add_commit(fleet.add("demo"))
    orphan = _orphan_cache(fleet, "demo")
    if flag:
        (fleet.root / flag).write_text("operator stop\n", encoding="utf-8")
    before = fleet.cache("demo")

    result = fleet.call_check("demo", **env)

    assert result.returncode == 0 and "check returned 0" in result.stdout, result.stderr
    assert fleet.cache("demo") == before and orphan.is_dir()
    assert narration in result.stderr, result.stderr
    assert fleet.record("demo")["verdict"] == "degraded"
    assert not fleet.inbox_file("demo").exists(), "a halted check wrote to the operator inbox"
    if flag:
        assert (fleet.root / flag).read_text(encoding="utf-8") == "operator stop\n"
    assert not (fleet.root / "projects" / "demo" / "HALT").exists()


def test_under_a_halt_a_healthy_graph_narrates_no_deferral(tmp_path):
    fleet = _Fleet(tmp_path)
    fleet.add("demo")
    (fleet.root / "projects" / "demo" / "HALT").write_text("stop\n", encoding="utf-8")

    result = fleet.sweep()

    assert result.returncode == 0, result.stderr
    (line,) = _lines(result.stderr, "demo")
    assert line.startswith(f"{_NAME}: [demo] healthy"), line
    assert "overwatch.fix_deferred_halt_present" not in result.stderr
    assert fleet.rows("demo") == [] and fleet.rows("demo", "overwatch-halt-first-fix") == []


# -- 7. the module itself ------------------------------------------------------


def test_the_check_runs_for_every_project_and_is_executable():
    # The sweep's own scope reader (_sweep_check_scope): a declaration is a comment line naming the key.
    declared = re.findall(r"^#\s*OVERWATCH-CHECK-SCOPE\s*:.*$", _CHECK.read_text(encoding="utf-8"), flags=re.M)
    assert declared == [], declared
    assert os.access(_CHECK, os.X_OK), f"{_CHECK} is not executable"
