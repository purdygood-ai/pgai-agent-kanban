"""Tests of team/scripts/lib/metrics_aggregator.py."""

from __future__ import annotations

import json
import pathlib
import shutil

import pytest

from scripts.lib import metrics_aggregator
from tests.fixtures.tokens_json_shapes import flat_call, old_shape, per_model_call, write_dispatch_shape, write_record

pytestmark = pytest.mark.rule("TOK-06")

PROJECT = "demo"
RC = "v1.2.3"
SONNET = "claude-sonnet-5-5"


@pytest.fixture
def kanban_root(tmp_path: pathlib.Path) -> pathlib.Path:
    """A kanban root holding one project with no tasks."""
    (tmp_path / "root" / "projects" / PROJECT / "tasks").mkdir(parents=True)
    return tmp_path / "root"


def add_task(
    kanban_root: pathlib.Path,
    task_id: str,
    usage: dict,
    *,
    model: str = SONNET,
    rc: str | None = RC,
    timestamp: str = "2026-05-17T12:00:00Z",
    legacy: bool = False,
) -> pathlib.Path:
    """Add one task whose README names *rc* and whose tokens.json holds one call; return its folder.

    *legacy* drops the keys a file written long ago lacks: ``rc_version`` and the ``dispatches`` list.
    """
    task_dir = kanban_root / "projects" / PROJECT / "tasks" / task_id
    role = task_id.split("-")[0]
    tokens_json = task_dir / "artifacts" / "tokens.json"
    record = write_dispatch_shape(tokens_json, [usage], model=model, agent=role.lower(), now=timestamp)
    if legacy:
        write_record(tokens_json, {key: value for key, value in old_shape(record).items() if key != "rc_version"})
    release = f"\n## Release Version\n{rc}\n" if rc else ""
    (task_dir / "README.md").write_text(f"# {task_id}\n\n## Role\n{role}\n{release}", encoding="utf-8")
    return task_dir


def build(kanban_root: pathlib.Path, scope: str, value: str) -> dict:
    """Build the roll-up of one RC (*scope* ``rc``) or one day (``day``) and return it, parsed."""
    make = {"rc": metrics_aggregator.aggregate_rc, "day": metrics_aggregator.aggregate_day}[scope]
    return json.loads(make(PROJECT, value, kanban_root=kanban_root).read_text(encoding="utf-8"))


def test_a_rollup_sums_the_task_files_by_agent_and_by_model(kanban_root: pathlib.Path):
    add_task(kanban_root, "CODER-20260517-001-a", per_model_call(SONNET, 0.25, 10, 20, 3, 400))
    add_task(kanban_root, "CODER-20260517-002-b", per_model_call("claude-opus-5-5", 0.5, 1, 2, 4, 100))
    add_task(kanban_root, "TESTER-20260517-003-c", per_model_call(SONNET, 0.5, 5, 6, 7, 8))
    add_task(kanban_root, "CODER-20260517-004-other-rc", per_model_call(SONNET), rc="v9.0.0")
    rollup = build(kanban_root, "rc", RC)
    assert rollup["tasks"] == {"total": 3, "by_agent": {"coder": 2, "tester": 1}}
    sonnet = {"input": 15, "output": 26, "cache_read": 408, "cache_write": 10, "invocations": 2}
    opus = {"input": 1, "output": 2, "cache_read": 100, "cache_write": 4, "invocations": 1}
    coder = {"input": 11, "output": 22, "cache_read": 500, "cache_write": 7, "invocations": 2}
    tester = {"input": 5, "output": 6, "cache_read": 8, "cache_write": 7, "invocations": 1}
    assert rollup["tokens"] == {
        "total": {"input": 16, "output": 28, "cache_read": 508, "cache_write": 14, "invocations": 3},
        "by_model": {SONNET: sonnet, "claude-opus-5-5": opus},
        "by_agent": {"coder": coder, "tester": tester},
    }


@pytest.mark.parametrize(("scope", "value"), [("rc", RC), ("day", "2026-05-17")])
def test_a_rollup_built_again_has_the_same_bytes(kanban_root: pathlib.Path, scope: str, value: str):
    add_task(kanban_root, "CODER-20260517-001-a", per_model_call(SONNET))
    add_task(kanban_root, "TESTER-20260517-002-b", per_model_call("claude-opus-5-5"))
    build(kanban_root, scope, value)
    path = kanban_root / "projects" / PROJECT / "metrics" / scope / f"{value}.json"
    first = path.read_bytes()
    path.unlink()
    build(kanban_root, scope, value)
    assert path.read_bytes() == first
    # Figures edited into the saved roll-up by hand are not an input.
    path.write_bytes(first.replace(b'"total": 2', b'"total": 99'))
    build(kanban_root, scope, value)
    assert path.read_bytes() == first


def test_an_rc_that_straddles_midnight_utc_is_split_by_day_and_whole_by_rc(kanban_root: pathlib.Path):
    late, offset, early = "CODER-20260517-001-late", "CODER-20260517-002-offset", "CODER-20260518-001-early"
    add_task(kanban_root, late, per_model_call(SONNET), timestamp="2026-05-17T23:59:59Z")
    # 01:30 on the 18th at +02:00 is 23:30 on the 17th in UTC.
    add_task(kanban_root, offset, per_model_call(SONNET), timestamp="2026-05-18T01:30:00+02:00")
    add_task(kanban_root, early, per_model_call(SONNET), timestamp="2026-05-18T00:00:00Z")
    assert build(kanban_root, "rc", RC)["tasks"]["total"] == 3
    assert build(kanban_root, "day", "2026-05-17")["task_ids"] == [late, offset]
    second_day = build(kanban_root, "day", "2026-05-18")
    assert (second_day["task_ids"], second_day["rcs_included"]) == ([early], [RC])


def test_a_release_is_listed_as_shipped_on_the_utc_day_it_closed(kanban_root: pathlib.Path):
    states = kanban_root / "projects" / PROJECT / "release-state"
    states.mkdir()
    # 01:30 on the 18th at +02:00 is 23:30 on the 17th in UTC.
    closed = {"v1.0.0": "2026-05-17T00:00:00Z", "v1.1.0": "2026-05-18T01:30:00+02:00", "v1.2.0": "2026-05-18T00:00:00Z"}
    for rc, closed_at in closed.items():
        state = {"rc": rc, "outcome": "shipped", "closed_at": closed_at}
        (states / f"{rc}.json").write_text(json.dumps(state), encoding="utf-8")
    assert build(kanban_root, "day", "2026-05-17")["rcs_shipped"] == ["v1.0.0", "v1.1.0"]
    assert build(kanban_root, "day", "2026-05-18")["rcs_shipped"] == ["v1.2.0"]


def test_a_legacy_file_counts_under_its_readme_rc_and_its_canonical_model(kanban_root: pathlib.Path):
    add_task(kanban_root, "CODER-20260517-001-a", flat_call(100, 20), model="opus", legacy=True)
    add_task(kanban_root, "CODER-20260517-002-b", flat_call(7, 5), model="claude-opus-4-8")
    no_rc = add_task(kanban_root, "CODER-20260517-003-c", flat_call(), model="haiku", rc=None, legacy=True)
    rollup = build(kanban_root, "rc", RC)
    assert rollup["tasks"]["total"] == 2
    assert {model: entry["input"] for model, entry in rollup["tokens"]["by_model"].items()} == {"claude-opus-4-8": 107}
    day = build(kanban_root, "day", "2026-05-17")
    assert day["tasks"]["total"] == 3
    assert no_rc.name in day["task_ids"]
    assert set(day["tokens"]["by_model"]) == {"claude-opus-4-8", "claude-haiku-4-5-20251001"}


def test_an_unknown_shortname_is_counted_as_written_with_one_warning(
    kanban_root: pathlib.Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    monkeypatch.setattr(metrics_aggregator, "_SHORTNAME_WARNED", set())
    add_task(kanban_root, "CODER-20260517-001-a", flat_call(100), model="nosuchname")
    add_task(kanban_root, "CODER-20260517-002-b", flat_call(7), model="nosuchname")
    assert build(kanban_root, "rc", RC)["tokens"]["by_model"]["nosuchname"]["invocations"] == 2
    assert len([line for line in capsys.readouterr().err.splitlines() if "nosuchname" in line]) == 1


def test_building_rollups_leaves_every_source_file_as_it_was(kanban_root: pathlib.Path):
    add_task(kanban_root, "CODER-20260517-001-a", flat_call(), model="opus", legacy=True)
    add_task(kanban_root, "CODER-20260517-002-b", per_model_call(SONNET))
    project_dir = kanban_root / "projects" / PROJECT

    def sources() -> dict[pathlib.Path, tuple[bytes, int]]:
        files = [path for path in project_dir.rglob("*") if path.is_file() and "metrics" not in path.parts]
        return {path: (path.read_bytes(), path.stat().st_mtime_ns) for path in files}

    before = sources()
    assert len(before) == 4
    build(kanban_root, "rc", RC)
    build(kanban_root, "day", "2026-05-17")
    assert sources() == before


def test_asking_for_a_release_that_does_not_exist_saves_no_record_of_it(
    kanban_root: pathlib.Path, capsys: pytest.CaptureFixture[str]
):
    add_task(kanban_root, "CODER-20260517-001-a", per_model_call(SONNET))
    with pytest.raises(SystemExit) as refused:
        metrics_aggregator.aggregate_rc(PROJECT, "v9.9.9", kanban_root=kanban_root)
    assert refused.value.code != 0
    assert "v9.9.9" in capsys.readouterr().err
    assert not list((kanban_root / "projects" / PROJECT).rglob("v9.9.9*"))


def rc_path(kanban_root: pathlib.Path, version: str = RC) -> pathlib.Path:
    return kanban_root / "projects" / PROJECT / "metrics" / "rc" / f"{version}.json"


def test_a_rewrite_keeps_counting_the_tasks_purged_since_and_gives_the_same_bytes_twice(kanban_root: pathlib.Path):
    add_task(kanban_root, "CODER-20260517-001-a", per_model_call(SONNET, 0.25, 10))
    purged = [
        add_task(kanban_root, "CODER-20260517-002-b", per_model_call(SONNET, 0.25, 200)),
        add_task(kanban_root, "CODER-20260517-003-c", per_model_call("claude-opus-5-5", 0.25, 5)),
    ]
    (purged[0] / "artifacts" / "codegraph_queries.json").write_text('{"by_subcommand": {"where": 2}}\n')
    build(kanban_root, "rc", RC)
    for task_dir in purged:
        shutil.rmtree(task_dir)
    add_task(kanban_root, "TESTER-20260517-004-late", per_model_call(SONNET, 0.25, 3000))

    rollup = build(kanban_root, "rc", RC)
    first = rc_path(kanban_root).read_bytes()
    build(kanban_root, "rc", RC)

    assert rollup["tasks"] == {"total": 4, "by_agent": {"coder": 3, "tester": 1}}
    assert rollup["tokens"]["total"]["input"] == 3215
    assert {model: entry["input"] for model, entry in rollup["tokens"]["by_model"].items()} == {
        SONNET: 3210,
        "claude-opus-5-5": 5,
    }
    assert rollup["wall"]["by_agent"]["coder"] == {"seconds": 90, "task_count": 3}
    assert (rollup["codegraph_queries"]["total"], rollup["codegraph_queries"]["by_agent"]) == (2, {"coder": 2})
    assert rc_path(kanban_root).read_bytes() == first


def test_a_task_still_on_disk_is_counted_from_its_file_and_a_moved_one_only_in_its_new_release(
    kanban_root: pathlib.Path,
):
    add_task(kanban_root, "CODER-20260517-001-grows", per_model_call(SONNET, 0.25, 10))
    moved = add_task(kanban_root, "CODER-20260517-002-moved", per_model_call(SONNET, 0.25, 7))
    build(kanban_root, "rc", RC)
    shutil.rmtree(kanban_root / "projects" / PROJECT / "tasks" / "CODER-20260517-001-grows")
    add_task(kanban_root, "CODER-20260517-001-grows", per_model_call(SONNET, 0.25, 50))
    readme = moved / "README.md"
    readme.write_text(readme.read_text(encoding="utf-8").replace(RC, "v2.0.0"), encoding="utf-8")

    assert build(kanban_root, "rc", RC)["tokens"]["total"]["input"] == 50
    assert build(kanban_root, "rc", "v2.0.0")["tokens"]["total"]["input"] == 7


def test_a_saved_rollup_that_does_not_record_each_task_is_kept_when_tasks_are_gone(
    kanban_root: pathlib.Path, capsys: pytest.CaptureFixture[str]
):
    tasks = [add_task(kanban_root, f"CODER-20260517-00{n}-a", per_model_call(SONNET)) for n in (1, 2, 3)]
    rollup = build(kanban_root, "rc", RC)
    del rollup["task_figures"]
    rc_path(kanban_root).write_text(json.dumps(rollup, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    saved = rc_path(kanban_root).read_bytes()
    shutil.rmtree(tasks[0])
    capsys.readouterr()

    metrics_aggregator.aggregate_rc(PROJECT, RC, kanban_root=kanban_root)

    assert rc_path(kanban_root).read_bytes() == saved
    warnings = [line for line in capsys.readouterr().err.splitlines() if "WARNING" in line]
    assert len(warnings) == 1 and str(rc_path(kanban_root)) in warnings[0]


def test_a_release_with_a_state_file_and_no_task_gets_its_rollup(kanban_root: pathlib.Path):
    states = kanban_root / "projects" / PROJECT / "release-state"
    states.mkdir()
    (states / "v2.0.0.json").write_text('{"rc": "v2.0.0", "outcome": "shipped"}', encoding="utf-8")
    assert build(kanban_root, "rc", "v2.0.0")["tasks"]["total"] == 0


def test_the_saved_rollup_of_a_release_whose_tasks_were_all_purged_is_left_as_it_is(kanban_root: pathlib.Path):
    task_dir = add_task(kanban_root, "CODER-20260517-001-a", per_model_call(SONNET))
    build(kanban_root, "rc", RC)
    saved = rc_path(kanban_root).read_bytes()
    shutil.rmtree(task_dir)

    metrics_aggregator.aggregate_rc(PROJECT, RC, kanban_root=kanban_root)

    assert rc_path(kanban_root).read_bytes() == saved
