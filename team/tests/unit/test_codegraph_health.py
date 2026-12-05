"""
test_codegraph_health.py
========================
Unit tests for pgai_agent_kanban.codegraph.health — the five probes of a
project's dev-tree code graph, the bounded repairs, and the health record:

  - A built fixture graph is ``healthy`` with every probe ``ok``, and
    projects/<name>/codegraph/health.json holds the verdict, no failing
    probe, no repair, the cold build seconds the graph records, an orphan
    count of 0 and the UTC time checked; a second run changes only that time
    and builds nothing.
  - Each repairable fault, one at a time (the cache file removed; the cache
    stamped with another schema version; a commit added to the dev tree after
    the build), is ``repaired`` through one refresh, and a following run with
    repairs off is ``healthy``. With repairs off the same fault is
    ``degraded`` and the cache is left exactly as it was. When the refresh
    fails, the module's own rebuild step builds the graph.
  - Each unrepairable fault, one at a time (a project extractor plugin that
    raises; a recorded cold build at 80% of the box or more; a build step that
    sleeps past ``dispatch_build_seconds = 1``), is ``degraded`` naming the
    failing probe. Just under 80% passes headroom. A rebuild repair stopped
    at the box leaves the previous graph in place, and where answers from it
    afterwards. A plugin that raises on
    the main language is ``degraded`` on ``plugins`` naming it, with no
    rebuild, no repair on the next run and none deferred.
  - ``enabled = false`` and a dev tree whose main language no extractor reads
    are ``not applicable`` with nothing built.
  - A running code-graph build holding the root's
    ``graph.sqlite.building-<pid>`` scratch file means ``build in progress``
    and no build. A scratch file whose process has exited, or whose live
    process is not a code-graph build by its command line, is removed before
    the check decides, with repairs on or off, and the real state is
    reported.
  - A dev tree the builder refuses is ``degraded`` on ``built`` with no
    repair; the command line prints the record, exits 3 for ``degraded`` and
    2 with the error contract for a missing project.
  - ``--sweep`` removes the caches of roots that no longer exist, keeps the
    dev tree's own, and records the count; a run without it records 0.
    ``--line`` prints the verdict, the repairs a run with repairs off left
    undone, and a one-line description, tab-separated.

The dev tree is a git checkout of a fixture under team/tests/fixtures/codegraph/
in tmp_path, named by the project's [project] dev_tree_path; the kanban root is
a throwaway directory under tmp_path set through KANBAN_ROOT and
PGAI_AGENT_KANBAN_ROOT_PATH. The time box is proven with a build shim that
sleeps, never with host load.
"""

from __future__ import annotations

import datetime
import json
import os
import pathlib
import shutil
import sqlite3
import subprocess
import sys
import textwrap
import time

import pytest

from pgai_agent_kanban.codegraph import builder, dispatch, health, query
from pgai_agent_kanban.codegraph.store import SCHEMA_VERSION, GraphStore

_FIXTURES = pathlib.Path(__file__).resolve().parents[1] / "fixtures" / "codegraph"
_SCRIPTS = pathlib.Path(__file__).resolve().parents[2] / "scripts"
_PROJECT = "sample"
_GIT_IDENTITY = ("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "-c", "commit.gpgsign=false")
# The box is one second; a stopped group gets KILL_GRACE_SECONDS after SIGTERM, and the rest is slack for a busy host.
_BOX_MARGIN_SECONDS = dispatch.KILL_GRACE_SECONDS + 3.0


def _git(root: pathlib.Path, *args: str) -> str:
    proc = subprocess.run(["git", "-C", str(root), *_GIT_IDENTITY, *args], capture_output=True, text=True, check=True)
    return proc.stdout


@pytest.fixture(autouse=True)
def _sandbox(monkeypatch, tmp_path):
    """A throwaway kanban root with the scripts installed, and git kept from finding a repository above tmp_path."""
    kanban = tmp_path / "kanban"
    (kanban / "projects" / _PROJECT).mkdir(parents=True)
    (kanban / "scripts").symlink_to(_SCRIPTS, target_is_directory=True)
    monkeypatch.setenv("KANBAN_ROOT", str(kanban))
    monkeypatch.setenv("PGAI_AGENT_KANBAN_ROOT_PATH", str(kanban))
    monkeypatch.delenv("PGAI_PROJECT_ROOT", raising=False)
    monkeypatch.delenv("PGAI_TASKS_DIR", raising=False)
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))


@pytest.fixture
def kanban(tmp_path) -> pathlib.Path:
    return tmp_path / "kanban"


def _project_cfg(kanban: pathlib.Path, dev: pathlib.Path, extra: str = "") -> None:
    text = f"[project]\ndev_tree_path = {dev}\n" + extra
    (kanban / "projects" / _PROJECT / "project.cfg").write_text(text, encoding="utf-8")


def _dev_tree(
    tmp_path: pathlib.Path, kanban: pathlib.Path, fixture: str = "pybash", extra_cfg: str = ""
) -> pathlib.Path:
    """*fixture* as a git checkout with one commit, named as the project's dev tree."""
    dev = (tmp_path / "dev").resolve()
    shutil.copytree(_FIXTURES / fixture, dev)
    return _commit_tree(kanban, dev, extra_cfg)


def _commit_tree(kanban: pathlib.Path, dev: pathlib.Path, extra_cfg: str = "") -> pathlib.Path:
    _git(dev, "init", "-q", "-b", "main")
    _git(dev, "add", "-A")
    _git(dev, "commit", "-q", "-m", "fixture")
    _project_cfg(kanban, dev, extra_cfg)
    return dev


@pytest.fixture
def dev(tmp_path, kanban) -> pathlib.Path:
    """The Python-plus-bash fixture as the project's dev tree, its graph built."""
    root = _dev_tree(tmp_path, kanban)
    assert builder.cold_build(_PROJECT, kanban_root=kanban).built
    return root


def _location(kanban: pathlib.Path) -> builder.CacheLocation:
    return builder.locate(_PROJECT, kanban_root=kanban)


def _record_file(kanban: pathlib.Path) -> pathlib.Path:
    return kanban / "projects" / _PROJECT / "codegraph" / "health.json"


def _cache_snapshot(kanban: pathlib.Path) -> dict[str, bytes]:
    """Every file under the project's code-graph roots, with its bytes."""
    roots = _location(kanban).roots_dir
    return {str(path.relative_to(roots)): path.read_bytes() for path in sorted(roots.rglob("*")) if path.is_file()}


def _results(record: health.HealthRecord) -> dict[str, str]:
    return {probe.probe: probe.result for probe in record.probes}


def _shim(tmp_path: pathlib.Path, name: str, body: str) -> list[str]:
    """A build step: a Python script under tmp_path, run with the arguments the repair appends."""
    script = tmp_path / f"{name}.py"
    script.write_text(textwrap.dedent(body), encoding="utf-8")
    return [sys.executable, str(script)]


# -- healthy -------------------------------------------------------------------


def test_a_built_graph_is_healthy_and_the_record_holds_every_field(dev, kanban):
    record = health.check(_PROJECT, kanban_root=kanban)

    assert record.verdict == health.VERDICT_HEALTHY
    assert _results(record) == dict.fromkeys(health.PROBES, health.RESULT_OK)
    written = json.loads(_record_file(kanban).read_text(encoding="utf-8"))
    assert written == record.to_dict()
    with GraphStore(_location(kanban).graph_path) as store:
        recorded_seconds = float(store.get_meta(builder.META_COLD_BUILD_SECONDS))
    assert written["project"] == _PROJECT and written["root"] == str(dev)
    assert (written["failing_probe"], written["reason"], written["repairs"]) == (None, "", [])
    assert written["cold_build_seconds"] == recorded_seconds
    assert (written["orphans_swept"], written["box_seconds"], written["repair_allowed"]) == (0, 60, True)
    checked = datetime.datetime.fromisoformat(written["checked_at"])
    assert checked.utcoffset() == datetime.timedelta(0)
    assert abs(datetime.datetime.now(datetime.UTC) - checked) < datetime.timedelta(minutes=5)


def test_a_second_healthy_run_changes_only_the_checked_time_and_builds_nothing(dev, kanban, monkeypatch):
    first = health.check(_PROJECT, kanban_root=kanban).to_dict()
    cache = _cache_snapshot(kanban)
    monkeypatch.setattr(health, "utc_now_iso", lambda: "2099-01-01T00:00:00+00:00")

    second = health.check(_PROJECT, kanban_root=kanban).to_dict()

    assert second["checked_at"] == "2099-01-01T00:00:00+00:00" != first["checked_at"]
    assert {**second, "checked_at": first["checked_at"]} == first
    assert _cache_snapshot(kanban) == cache


def test_a_graph_with_no_recorded_cold_build_passes_headroom_and_records_none(dev, kanban):
    conn = sqlite3.connect(_location(kanban).graph_path)
    conn.execute("DELETE FROM meta WHERE key = ?", (builder.META_COLD_BUILD_SECONDS,))
    conn.commit()
    conn.close()

    record = health.check(_PROJECT, kanban_root=kanban)

    assert record.verdict == health.VERDICT_HEALTHY
    assert record.to_dict()["cold_build_seconds"] is None


# -- repairable faults ---------------------------------------------------------


def _remove_cache_file(kanban: pathlib.Path, dev: pathlib.Path) -> None:
    _location(kanban).graph_path.unlink()


def _stamp_other_schema(kanban: pathlib.Path, dev: pathlib.Path) -> None:
    conn = sqlite3.connect(_location(kanban).graph_path)
    conn.execute("UPDATE meta SET value = ? WHERE key = 'schema_version'", (str(SCHEMA_VERSION - 1),))
    conn.commit()
    conn.close()


def _add_commit(kanban: pathlib.Path, dev: pathlib.Path) -> None:
    geometry = dev / "shapes" / "geometry.py"
    geometry.write_text(geometry.read_text(encoding="utf-8") + "\n\ndef volume(w, h, d):\n    return w * h * d\n")
    _git(dev, "commit", "-q", "-am", "add volume")


_REPAIRABLE = [
    pytest.param(_remove_cache_file, "built", id="cache-file-removed"),
    pytest.param(_stamp_other_schema, "built", id="other-schema-version"),
    pytest.param(_add_commit, "current", id="commit-after-build"),
]


@pytest.mark.parametrize(("fault", "probe"), _REPAIRABLE)
def test_a_repairable_fault_is_repaired_by_one_refresh_and_then_reads_healthy(dev, kanban, fault, probe):
    fault(kanban, dev)

    record = health.check(_PROJECT, kanban_root=kanban)

    assert record.verdict == health.VERDICT_REPAIRED, record.to_dict()
    assert _results(record)[probe] == health.RESULT_REPAIRED
    assert [result for name, result in _results(record).items() if name != probe] == [health.RESULT_OK] * 4
    assert [(r.repair, r.probe, r.outcome) for r in record.repairs] == [("refresh", probe, health.OUTCOME_OK)]
    assert record.repairs[0].reason in ("cold build: the graph is available", "refresh: the graph is available")
    assert record.failing_probe is None
    status = query.status(_PROJECT, kanban_root=kanban)
    assert status["commit"] == _git(dev, "rev-parse", "HEAD").strip()
    assert health.check(_PROJECT, kanban_root=kanban, repair=False).verdict == health.VERDICT_HEALTHY


@pytest.mark.parametrize(("fault", "probe"), _REPAIRABLE)
def test_with_repairs_off_a_repairable_fault_is_degraded_and_nothing_is_built(dev, kanban, fault, probe):
    fault(kanban, dev)
    cache = _cache_snapshot(kanban)

    record = health.check(_PROJECT, kanban_root=kanban, repair=False)

    assert record.verdict == health.VERDICT_DEGRADED
    assert record.failing_probe == probe and record.reason.startswith(f"{probe}: ")
    assert record.repairs == () and record.to_dict()["repair_allowed"] is False
    assert _cache_snapshot(kanban) == cache, "a run with repairs off changed the cache"


def test_when_the_refresh_fails_the_rebuild_step_builds_the_graph_under_the_box(dev, kanban, tmp_path):
    failing = _shim(tmp_path, "failing", "import sys\nprint('refresh shim fails', file=sys.stderr)\nsys.exit(1)\n")
    _remove_cache_file(kanban, dev)

    record = health.check(_PROJECT, kanban_root=kanban, build_commands={"refresh": failing})

    assert record.verdict == health.VERDICT_REPAIRED, record.to_dict()
    assert [(r.repair, r.outcome) for r in record.repairs] == [
        ("refresh", health.OUTCOME_FAILED),
        ("rebuild", health.OUTCOME_OK),
    ]
    assert "refresh shim fails" in record.repairs[0].reason
    assert record.repairs[1].reason == "rebuild: the graph is available"
    assert _results(record)["built"] == health.RESULT_REPAIRED
    assert record.cold_build_seconds is not None


def test_the_rebuild_step_started_from_a_folder_holding_a_decoy_package_imports_the_install(
    dev, kanban, tmp_path, monkeypatch
):
    failing = _shim(tmp_path, "failing", "import sys\nprint('refresh shim fails', file=sys.stderr)\nsys.exit(1)\n")
    decoy = tmp_path / "decoy"
    (decoy / "pgai_agent_kanban").mkdir(parents=True)
    (decoy / "pgai_agent_kanban" / "__init__.py").write_text(
        'raise ImportError("decoy pgai_agent_kanban imported from the working directory")\n', encoding="utf-8"
    )
    _remove_cache_file(kanban, dev)
    monkeypatch.chdir(decoy)

    record = health.check(_PROJECT, kanban_root=kanban, build_commands={"refresh": failing})

    assert record.verdict == health.VERDICT_REPAIRED, record.to_dict()
    assert [(r.repair, r.outcome) for r in record.repairs] == [
        ("refresh", health.OUTCOME_FAILED),
        ("rebuild", health.OUTCOME_OK),
    ]
    assert record.repairs[1].reason == "rebuild: the graph is available"


# -- unrepairable faults -------------------------------------------------------


def test_a_project_plugin_that_raises_is_degraded_on_the_plugins_probe(tmp_path, kanban):
    dev = (tmp_path / "dev").resolve()
    shutil.copytree(_FIXTURES / "pybash", dev)
    (dev / "data").mkdir()
    (dev / "data" / "rows.bar").write_text("row 1\nrow 2\n", encoding="utf-8")
    _commit_tree(kanban, dev, "[codegraph]\nmin_coverage_pct = 0\n")
    extractors = kanban / "projects" / _PROJECT / "codegraph" / "extractors"
    extractors.mkdir(parents=True)
    shutil.copy(_FIXTURES / "plugins" / "extractors" / "bar_raises.py", extractors)
    assert builder.cold_build(_PROJECT, kanban_root=kanban).built

    record = health.check(_PROJECT, kanban_root=kanban)

    assert record.verdict == health.VERDICT_DEGRADED
    assert record.failing_probe == "plugins"
    assert "bar_raises (extract)" in record.reason and "the bar reader is not finished" in record.reason
    assert record.repairs == ()
    assert list(_results(record).values()) == ["ok", "ok", "ok", "failed", "not run"]


def test_a_project_plugin_that_raises_on_the_main_language_is_blamed_and_no_rebuild_is_spent(tmp_path, kanban, capsys):
    dev = (tmp_path / "dev").resolve()
    (dev / "data").mkdir(parents=True)
    (dev / "data" / "b.bar").write_text("x\ny\n", encoding="utf-8")
    (dev / "data" / "c.bar").write_text("z\n", encoding="utf-8")
    _commit_tree(kanban, dev)
    extractors = kanban / "projects" / _PROJECT / "codegraph" / "extractors"
    extractors.mkdir(parents=True)
    shutil.copy(_FIXTURES / "plugins" / "extractors" / "bar_raises.py", extractors)

    first = health.check(_PROJECT, kanban_root=kanban)
    second = health.check(_PROJECT, kanban_root=kanban)

    # The first run's refresh is the build that finds the plugin failing; nothing is rebuilt after it.
    assert [r.repair for r in first.repairs] in ([], ["refresh"]), first.to_dict()
    assert second.repairs == (), "a later run spent a repair on a plugin failure"
    for record in (first, second):
        assert record.verdict == health.VERDICT_DEGRADED and record.failing_probe == "plugins", record.to_dict()
        assert record.reason.startswith("plugins: project extractor plugin failed: bar_raises (extract): ")
        assert "the bar reader is not finished" in record.reason and "main language" in record.reason
        assert list(_results(record).values()) == ["failed", "not run", "not run", "failed", "not run"]
    assert json.loads(_record_file(kanban).read_text(encoding="utf-8")) == second.to_dict()
    assert health.main(["--project", _PROJECT, "--kanban-root", str(kanban), "--no-repair", "--line"]) == 3
    verdict, deferred, description = capsys.readouterr().out.rstrip("\n").split("\t")
    assert (verdict, deferred) == (health.VERDICT_DEGRADED, "-")
    assert "bar_raises (extract)" in description


def _set_cold_seconds(kanban: pathlib.Path, seconds: float) -> None:
    with GraphStore(_location(kanban).graph_path) as store:
        store.set_meta(builder.META_COLD_BUILD_SECONDS, f"{seconds:.3f}")


def test_a_cold_build_recorded_at_80_percent_of_the_box_is_degraded_on_headroom(dev, kanban):
    _set_cold_seconds(kanban, health.HEADROOM_FRACTION * dispatch.DISPATCH_BUILD_SECONDS_DEFAULT)

    record = health.check(_PROJECT, kanban_root=kanban)

    assert record.verdict == health.VERDICT_DEGRADED
    assert record.failing_probe == "headroom" and "48 s" in record.reason
    assert record.repairs == ()
    assert record.cold_build_seconds == 48.0


def test_a_cold_build_just_under_80_percent_of_the_box_passes_headroom(dev, kanban):
    _set_cold_seconds(kanban, health.HEADROOM_FRACTION * dispatch.DISPATCH_BUILD_SECONDS_DEFAULT - 0.1)

    assert health.check(_PROJECT, kanban_root=kanban).verdict == health.VERDICT_HEALTHY


def test_a_build_that_exceeds_the_box_is_stopped_and_the_graph_is_degraded(dev, kanban, tmp_path):
    (kanban / "kanban.cfg").write_text("[codegraph]\ndispatch_build_seconds = 1\n", encoding="utf-8")
    sleeper = _shim(tmp_path, "sleeper", "import time\ntime.sleep(60)\n")
    _remove_cache_file(kanban, dev)

    started = time.monotonic()
    record = health.check(_PROJECT, kanban_root=kanban, build_commands={"refresh": sleeper, "rebuild": sleeper})
    elapsed = time.monotonic() - started

    assert elapsed < 2 * (1 + _BOX_MARGIN_SECONDS), f"two boxed repairs took {elapsed:.1f} s"
    assert record.verdict == health.VERDICT_DEGRADED and record.failing_probe == "built"
    assert [(r.repair, r.outcome, r.reason) for r in record.repairs] == [
        ("refresh", health.OUTCOME_FAILED, "build exceeded 1 s"),
        ("rebuild", health.OUTCOME_FAILED, "build exceeded 1 s"),
    ]
    assert record.box_seconds == 1
    assert not _location(kanban).graph_path.exists()


def test_a_rebuild_stopped_at_the_box_leaves_the_previous_graph_answering_where(dev, kanban, tmp_path, monkeypatch):
    (kanban / "kanban.cfg").write_text("[codegraph]\ndispatch_build_seconds = 1\n", encoding="utf-8")
    # The module's own rebuild step, its extraction slowed past the box: the real rebuild path, stopped part-way.
    slow_rebuild = _shim(
        tmp_path,
        "slow_rebuild",
        """
        import sys
        import time
        from pgai_agent_kanban.codegraph import builder, health
        def slow_update(*_args, **_kwargs):
            time.sleep(60)
        builder._update = slow_update
        sys.exit(health.main(["--rebuild-step", *sys.argv[1:]]))
        """,
    )
    real_map = health.repomap.repo_map

    def misplaced_map(*args, **kwargs):
        mapped = real_map(*args, **kwargs)
        mapped["entries"] = [{**mapped["entries"][0], "line": 9999}]
        return mapped

    monkeypatch.setattr(health.repomap, "repo_map", misplaced_map)
    graph_before = _location(kanban).graph_path.read_bytes()

    record = health.check(_PROJECT, kanban_root=kanban, build_commands={"rebuild": slow_rebuild})

    assert record.verdict == health.VERDICT_DEGRADED and record.failing_probe == "answers", record.to_dict()
    assert [(r.repair, r.outcome, r.reason) for r in record.repairs] == [
        ("rebuild", health.OUTCOME_FAILED, "build exceeded 1 s")
    ]
    assert _location(kanban).graph_path.read_bytes() == graph_before, "the stopped rebuild changed the graph"
    assert not list(_location(kanban).graph_dir.glob(f"{builder.BUILDING_PREFIX}*"))
    found = query.where(_PROJECT, "shapes.geometry.area", kanban_root=kanban)
    assert found["outcome"] == query.Outcome.ANSWERED.value, found
    assert [(hit["file"], hit["line"]) for hit in found["hits"]] == [("shapes/geometry.py", 4)]


# -- not applicable ------------------------------------------------------------


def test_a_project_with_the_graph_turned_off_is_not_applicable_and_nothing_is_built(tmp_path, kanban):
    _dev_tree(tmp_path, kanban, extra_cfg="[codegraph]\nenabled = false\n")

    record = health.check(_PROJECT, kanban_root=kanban)

    assert record.verdict == health.VERDICT_NOT_APPLICABLE
    assert "enabled = false" in record.reason
    assert record.repairs == () and set(_results(record).values()) == {health.RESULT_NOT_RUN}
    assert not _location(kanban).roots_dir.exists()


def test_a_dev_tree_whose_main_language_is_uncovered_is_not_applicable_and_nothing_is_built(tmp_path, kanban):
    _dev_tree(tmp_path, kanban, fixture="main_uncovered")

    record = health.check(_PROJECT, kanban_root=kanban)

    assert record.verdict == health.VERDICT_NOT_APPLICABLE, record.to_dict()
    assert "main language" in record.reason
    assert record.repairs == ()
    assert not _location(kanban).roots_dir.exists()


# -- a build in progress -------------------------------------------------------


def _sleeper(*command_tail: str) -> subprocess.Popen:
    """A sleeping process whose command line ends with *command_tail*."""
    return subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)", *command_tail])


# The command line tail of a process that looks, by its command line, like a dispatch build.
_BUILD_COMMAND_TAIL = ("-m", "pgai_agent_kanban.codegraph.dispatch", "--build-step")


def test_a_live_build_of_the_root_means_build_in_progress_and_no_second_build(dev, kanban):
    _remove_cache_file(kanban, dev)
    holder = _sleeper(*_BUILD_COMMAND_TAIL)
    try:
        scratch = _location(kanban).graph_dir / f"{builder.GRAPH_FILE}.building-{holder.pid}"
        scratch.write_bytes(b"")
        cache = _cache_snapshot(kanban)

        record = health.check(_PROJECT, kanban_root=kanban)

        assert record.verdict == health.VERDICT_BUILD_IN_PROGRESS
        assert scratch.name in record.reason
        assert record.repairs == ()
        assert _cache_snapshot(kanban) == cache, "a run during a live build changed the cache"
    finally:
        holder.kill()
        holder.wait()


def test_a_scratch_file_whose_process_has_exited_does_not_hold_the_repair_back(dev, kanban):
    _remove_cache_file(kanban, dev)
    done = subprocess.Popen([sys.executable, "-c", "pass"])
    done.wait()
    (_location(kanban).graph_dir / f"{builder.GRAPH_FILE}.building-{done.pid}").write_bytes(b"")

    record = health.check(_PROJECT, kanban_root=kanban)

    assert record.verdict == health.VERDICT_REPAIRED, record.to_dict()


@pytest.mark.parametrize(("repair", "verdict"), [(True, health.VERDICT_REPAIRED), (False, health.VERDICT_DEGRADED)])
def test_a_scratch_file_of_a_live_process_that_is_no_build_is_removed_and_the_real_state_reported(
    dev, kanban, repair, verdict
):
    _remove_cache_file(kanban, dev)
    unrelated = _sleeper()
    try:
        scratch = _location(kanban).graph_dir / f"{builder.BUILDING_PREFIX}{unrelated.pid}"
        scratch.write_bytes(b"")

        record = health.check(_PROJECT, kanban_root=kanban, repair=repair)

        assert record.verdict == verdict, record.to_dict()
        assert record.verdict != health.VERDICT_BUILD_IN_PROGRESS
        assert _results(record)["built"] in (health.RESULT_REPAIRED, health.RESULT_FAILED)
        assert not scratch.exists(), "a scratch file no running build writes was kept"
    finally:
        unrelated.kill()
        unrelated.wait()


# -- refusals and the command line ---------------------------------------------


def test_a_dev_tree_the_builder_refuses_is_degraded_on_built_with_no_repair(tmp_path, kanban):
    _project_cfg(kanban, tmp_path / "no-such-tree")

    record = health.check(_PROJECT, kanban_root=kanban)

    assert record.verdict == health.VERDICT_DEGRADED and record.failing_probe == "built"
    assert "is not a directory" in record.reason
    assert record.repairs == ()
    assert json.loads(_record_file(kanban).read_text(encoding="utf-8")) == record.to_dict()


def test_the_command_line_prints_the_record_and_exits_by_verdict(dev, kanban, capsys):
    assert health.main(["--project", _PROJECT, "--kanban-root", str(kanban)]) == 0
    printed = json.loads(capsys.readouterr().out)
    assert printed == json.loads(_record_file(kanban).read_text(encoding="utf-8"))
    assert printed["verdict"] == health.VERDICT_HEALTHY

    _remove_cache_file(kanban, dev)
    assert health.main(["--project", _PROJECT, "--kanban-root", str(kanban), "--no-repair"]) == 3
    assert json.loads(capsys.readouterr().out)["verdict"] == health.VERDICT_DEGRADED


def test_the_command_line_refuses_a_missing_project_with_the_error_contract(kanban, capsys):
    code = health.main(["--project", "no-such-project", "--kanban-root", str(kanban)])

    out, err = capsys.readouterr()
    assert code == 2 and out == ""
    assert "codegraph_build.project_missing" in err and "remedy:" in err
    assert not (kanban / "projects" / "no-such-project").exists()


def test_the_rebuild_step_rebuilds_the_root_and_prints_the_builder_result(dev, kanban, capsys):
    code = health.main(["--rebuild-step", "--project", _PROJECT, "--root", str(dev), "--kanban-root", str(kanban)])

    result = json.loads(capsys.readouterr().out)
    assert code == 0 and result["mode"] == "rebuild" and result["root"] == str(dev)
    assert os.path.isfile(result["graph"])


# -- the orphan sweep and the summary line -------------------------------------


def _orphan_cache(tmp_path: pathlib.Path, kanban: pathlib.Path, dev: pathlib.Path) -> pathlib.Path:
    """A cache built for a second checkout of the dev tree whose checkout was then deleted; its directory."""
    other = (tmp_path / "gone").resolve()
    shutil.copytree(dev, other)
    assert builder.cold_build(_PROJECT, other, kanban_root=kanban).built
    graph_dir = builder.locate(_PROJECT, other, kanban_root=kanban).graph_dir
    shutil.rmtree(other)
    return graph_dir


def test_the_sweep_removes_a_cache_whose_root_is_gone_records_the_count_and_keeps_the_dev_tree(
    dev, kanban, tmp_path, capsys
):
    orphan = _orphan_cache(tmp_path, kanban, dev)

    code = health.main(["--project", _PROJECT, "--kanban-root", str(kanban), "--sweep"])

    record = json.loads(capsys.readouterr().out)
    assert code == 0 and record["verdict"] == health.VERDICT_HEALTHY
    assert record["orphans_swept"] == 1
    assert not orphan.exists()
    assert _location(kanban).graph_path.is_file()
    assert json.loads(_record_file(kanban).read_text(encoding="utf-8"))["orphans_swept"] == 1


def test_a_run_without_the_sweep_removes_nothing_and_records_none_swept(dev, kanban, tmp_path, capsys):
    orphan = _orphan_cache(tmp_path, kanban, dev)

    assert health.main(["--project", _PROJECT, "--kanban-root", str(kanban)]) == 0

    assert json.loads(capsys.readouterr().out)["orphans_swept"] == 0
    assert orphan.is_dir()


def test_a_cache_the_sweep_cannot_remove_is_not_counted_and_is_named(dev, kanban, tmp_path, monkeypatch):
    _orphan_cache(tmp_path, kanban, dev)

    def refuse(roots_dir, digest):
        raise PermissionError(f"cannot remove {digest}")

    monkeypatch.setattr(builder, "_remove_cache_dir", refuse)

    swept, kept = health.sweep_orphans(_PROJECT, kanban_root=kanban)

    assert swept == 0
    assert len(kept) == 1 and "cannot remove" in kept[0]


def test_the_summary_line_of_a_healthy_graph_names_the_verdict_and_the_orphans(dev, kanban, capsys):
    assert health.main(["--project", _PROJECT, "--kanban-root", str(kanban), "--sweep", "--line"]) == 0

    out = capsys.readouterr().out
    assert out == "healthy\t-\thealthy; orphan caches swept: 0\n"


def test_the_summary_line_of_a_degraded_run_with_repairs_off_names_the_repair_left_undone(dev, kanban, capsys):
    _add_commit(kanban, dev)

    assert health.main(["--project", _PROJECT, "--kanban-root", str(kanban), "--no-repair", "--line"]) == 3

    verdict, deferred, description = capsys.readouterr().out.rstrip("\n").split("\t")
    assert (verdict, deferred) == (health.VERDICT_DEGRADED, "refresh")
    assert description.startswith("degraded: current: the graph is at ")
    assert description.endswith("; repairs tried: none; orphan caches swept: 0")


def test_the_summary_line_of_a_repaired_graph_names_the_repair_made(dev, kanban):
    _add_commit(kanban, dev)

    line = health.summary_line(health.check(_PROJECT, kanban_root=kanban), not_removed=("/x (project sample): busy",))

    verdict, deferred, description = line.split("\t")
    assert (verdict, deferred) == (health.VERDICT_REPAIRED, "-")
    assert description.startswith("repaired: refresh for current ok (")
    assert description.endswith("; orphan caches swept: 0; orphan caches not removed: 1 (/x (project sample): busy)")


def test_an_unrepairable_degraded_run_with_repairs_off_defers_no_repair(tmp_path, kanban, capsys):
    _project_cfg(kanban, tmp_path / "no-such-tree")

    assert health.main(["--project", _PROJECT, "--kanban-root", str(kanban), "--no-repair", "--line"]) == 3

    verdict, deferred, _description = capsys.readouterr().out.split("\t")
    assert (verdict, deferred) == (health.VERDICT_DEGRADED, "-")
