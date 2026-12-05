"""
test_metrics_rollup_refresh.py
==============================
Behavioral unit tests for team/scripts/lib/metrics_rollup_refresh.sh -- the
wake-finalize step that recomputes a per-RC metrics rollup when a task's
tokens.json lands after that rollup was already written.

The scenario under test is the release/finalize ordering: an RC has an
open-rc task and a release task; the rollup is written (the way release
finalize writes it, through the aggregator CLI) while only the open-rc task
has a tokens.json; the release task's tokens.json lands afterwards; the
refresh runs; the rollup now counts both tasks with the release task's
tokens and elapsed seconds included.

Every fixture is built under tmp_path (a synthetic kanban root with one
project). No live install, git repository, or ambient environment value is
read: the kanban root, project name, and task directory are passed to the
shell function explicitly, and the aggregator is the dev-tree copy the lib
locates beside itself. The shell function is exercised through bash via the
shared harness (docs/test-authoring-guidelines.md, "Prove an operator-facing
behaviour through the production entry point").

Coverage:
  - The ordering above: cm == 1 after the first aggregation, cm == 2 with
    the release task's tokens and wall seconds after the refresh.
  - Byte-identical output when the refresh runs twice (idempotency).
  - No rollup yet for the task's RC: nothing is written, nothing narrated.
  - A README without a Release Version: an unrelated rollup is untouched.
  - A version written without its "v" prefix, under a heading carrying
    trailing whitespace, still resolves to the rollup file.
  - A document-workflow rollup keeps workflow_type "document" through the
    refresh rather than being flipped to the aggregator's default.
  - A refresh whose aggregator run fails returns 0 under strict mode, says
    so with a WARNING that names the rollup, and leaves the rollup's bytes
    exactly as finalize wrote them.
  - That failure also leaves exactly one operator inbox entry naming the
    rollup and the command that re-runs the refresh, sourced as the task
    whose tokens.json landed; a refresh that succeeds leaves none.
  - Both tokens.json shapes: a late-landing release task whose latest call
    failed after a costed call is counted from its top-level totals, once,
    in the old shape and the dispatch shape alike.
  - The CM finalize metrics steps (the aggregate_tokens call in
    lib/cm/release_finalize.sh and the metrics_aggregator call in
    cm/finalize.sh, with the arguments they pass) roll a board mixing both
    shapes up to the same RC roll-ups as the all-old board, carrying the
    tasks' summed top-level totals.
  - The token-usage roll-up the cost report reads (usage/rc/, written by
    lib/cm/release_finalize.sh's aggregate_tokens step) is refreshed beside
    the metrics rollup, so after the release task's tokens.json lands
    cost-report.sh --rc and metrics-report.sh --rc count the same tasks and
    tokens, and the refresh keeps the roll-up's shipped_at.
  - An install whose aggregator is missing returns 0, keeps its stderr
    WARNING, and leaves exactly one operator inbox entry naming the missing
    aggregator path, the rollup and the by-hand command; a second run that
    meets the same missing aggregator adds no second entry.
"""

from __future__ import annotations

import csv
import io
import json
import os
import pathlib
import shutil
import subprocess
import sys
from typing import Any

import pytest

from tests.fixtures import metrics_cases
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.fixtures.tokens_json_shapes import (
    FAILED_CALL,
    old_shape,
    per_model_call,
    write_dispatch_shape,
    write_record,
    write_scripted_shape,
    write_scripted_then_diagnosed_shape,
)
from tests.unit.shell_harness import run_bash

# Paths relative to team/, the harness's own working directory.
_LIB = "scripts/lib/metrics_rollup_refresh.sh"
_AGGREGATOR = "scripts/lib/metrics_aggregator.py"

_PROJECT = "fixture-project"
_VERSION = "v1.4.2"


def _team_dir() -> pathlib.Path:
    """The team/ directory, self-located from this file (never inherited)."""
    return pathlib.Path(__file__).resolve().parents[2]


def _make_task(
    root: pathlib.Path,
    task_id: str,
    *,
    role: str = "cm",
    release_version: str | None = _VERSION,
    readme_text: str | None = None,
) -> pathlib.Path:
    """Create projects/<project>/tasks/<task_id>/ with a README naming the RC.

    readme_text, when given, replaces the generated README verbatim so a
    test can shape the heading and value exactly.
    """
    task_dir = root / "projects" / _PROJECT / "tasks" / task_id
    (task_dir / "artifacts").mkdir(parents=True, exist_ok=True)
    if readme_text is None:
        readme_text = f"# Task\n\n## Role\n{role}\n"
        if release_version is not None:
            readme_text += f"\n## Release Version\n{release_version}\n"
    (task_dir / "README.md").write_text(readme_text, encoding="utf-8")
    return task_dir


def _write_tokens(
    task_dir: pathlib.Path,
    *,
    input_tokens: int,
    output_tokens: int,
    elapsed_seconds: int,
    model: str = "claude-sonnet-4-6",
) -> None:
    """Write a new-schema tokens.json (model_usage form) for one task."""
    payload: dict[str, Any] = {
        "provider": "claude",
        "agent": "cm",
        "rc_version": _VERSION,
        "invocations": 1,
        "elapsed_seconds": elapsed_seconds,
        "timestamp": "2026-05-17T12:00:00Z",
        "total_cost_usd": 0.01,
        "model_usage": {
            model: {
                "input_tokens": input_tokens,
                "output_tokens": output_tokens,
                "cache_creation_input_tokens": 0,
                "cache_read_input_tokens": 0,
                "cost_usd": 0.01,
            }
        },
    }
    (task_dir / "artifacts" / "tokens.json").write_text(json.dumps(payload), encoding="utf-8")


def _aggregate_as_finalize_does(
    root: pathlib.Path, version: str = _VERSION, workflow_type: str | None = None
) -> subprocess.CompletedProcess[str]:
    """Run the aggregator CLI with the argument shape release finalize uses."""
    argv = [
        sys.executable,
        _AGGREGATOR,
        "--project",
        _PROJECT,
        "--rc",
        version,
        "--kanban-root",
        str(root),
    ]
    if workflow_type is not None:
        argv += ["--workflow-type", workflow_type]
    return subprocess.run(argv, cwd=str(_team_dir()), capture_output=True, text=True, timeout=60)


def _rollup_path(root: pathlib.Path, version: str = _VERSION) -> pathlib.Path:
    return root / "projects" / _PROJECT / "metrics" / "rc" / f"{version}.json"


def _read_rollup(root: pathlib.Path, version: str = _VERSION) -> dict[str, Any]:
    return json.loads(_rollup_path(root, version).read_text(encoding="utf-8"))


def _refresh(
    tmp_path: pathlib.Path,
    task_dir: pathlib.Path,
    root: pathlib.Path,
    *,
    extra_env: dict[str, str] | None = None,
):
    """Invoke metrics_rollup_refresh_for_task through bash under strict mode."""
    script = (
        "set -euo pipefail\n" f"source {_LIB}\n" f"metrics_rollup_refresh_for_task '{task_dir}' '{root}' '{_PROJECT}'\n"
    )
    return run_bash(tmp_path, script, extra_env=extra_env, timeout=60)


@pytest.fixture
def rc_with_release_task_pending(tmp_path: pathlib.Path):
    """An RC whose rollup was written before its release task's tokens.json.

    Yields (root, release_task_dir). The open-rc task has a tokens.json; the
    release task has only its README; the rollup already exists and counts
    exactly one CM task -- the state release finalize leaves behind.
    """
    root = tmp_path / "kanban"
    open_rc = _make_task(root, "CM-20260517-001-open-rc-1-4-2")
    _write_tokens(open_rc, input_tokens=1000, output_tokens=200, elapsed_seconds=90)
    release = _make_task(root, "CM-20260517-004-release-1-4-2")

    first = _aggregate_as_finalize_does(root)
    assert first.returncode == 0, first.stderr
    before = _read_rollup(root)
    assert before["tasks"]["by_agent"] == {
        "cm": 1
    }, "precondition: the finalize-time rollup counts only the open-rc task"
    return root, release


# ---------------------------------------------------------------------------
# The release/finalize ordering
# ---------------------------------------------------------------------------


def test_release_task_tokens_landing_after_rollup_reach_that_rollup(
    tmp_path: pathlib.Path, rc_with_release_task_pending
) -> None:
    """A release task's tokens.json written after the rollup is counted by it,
    tokens and wall seconds included."""
    root, release = rc_with_release_task_pending
    _write_tokens(release, input_tokens=5000, output_tokens=800, elapsed_seconds=300)

    result = _refresh(tmp_path, release, root)

    assert result.returncode == 0, result.stderr
    assert "rollup refresh" in result.stderr, (
        "the refresh should narrate that it recomputed the rollup; stderr was:\n" + result.stderr
    )
    after = _read_rollup(root)
    assert after["tasks"]["total"] == 2
    assert after["tasks"]["by_agent"] == {"cm": 2}, "the rollup must count both the open-rc task and the release task"
    assert after["tokens"]["by_agent"]["cm"]["input"] == 1000 + 5000
    assert after["tokens"]["by_agent"]["cm"]["output"] == 200 + 800
    assert after["tokens"]["by_agent"]["cm"]["invocations"] == 2
    assert after["wall"]["by_agent"]["cm"] == {"seconds": 90 + 300, "task_count": 2}


def test_refresh_is_byte_identical_when_run_twice(tmp_path: pathlib.Path, rc_with_release_task_pending) -> None:
    """Two refreshes over the same inputs produce the same bytes."""
    root, release = rc_with_release_task_pending
    _write_tokens(release, input_tokens=5000, output_tokens=800, elapsed_seconds=300)

    first = _refresh(tmp_path, release, root)
    assert first.returncode == 0, first.stderr
    bytes_after_first = _rollup_path(root).read_bytes()

    second = _refresh(tmp_path, release, root)
    assert second.returncode == 0, second.stderr
    assert _rollup_path(root).read_bytes() == bytes_after_first


# ---------------------------------------------------------------------------
# Both tokens.json shapes
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("shape", ["old", "dispatch"])
def test_late_landing_tokens_json_reaches_the_rollup_with_its_top_level_totals_in_either_shape(
    tmp_path: pathlib.Path, rc_with_release_task_pending, shape: str
) -> None:
    """A release task's tokens.json whose latest call failed after a costed call, landing
    after the rollup, is counted by the refresh from its top-level totals, once: its
    tokens, invocations and elapsed seconds, the same whichever shape the file is in."""
    root, release = rc_with_release_task_pending
    tokens_json = release / "artifacts" / "tokens.json"
    costed = per_model_call(
        cost_usd=0.4, input_tokens=5000, output_tokens=800, cache_creation_input_tokens=30, cache_read_input_tokens=9000
    )
    record = write_dispatch_shape(tokens_json, [costed, FAILED_CALL], agent="cm", rc_version=_VERSION)
    if shape == "old":
        record = old_shape(record)
        write_record(tokens_json, record)
    usage = record["model_usage"]["claude-sonnet-4-6"]

    result = _refresh(tmp_path, release, root)

    assert result.returncode == 0, result.stderr
    after = _read_rollup(root)
    assert after["tasks"]["by_agent"] == {"cm": 2}
    assert after["tokens"]["by_agent"]["cm"] == {
        "input": 1000 + usage["input_tokens"],
        "output": 200 + usage["output_tokens"],
        "cache_read": usage["cache_read_input_tokens"],
        "cache_write": usage["cache_creation_input_tokens"],
        "invocations": 1 + record["invocations"],
    }
    assert record["invocations"] == 2 and record["total_cost_usd"] == pytest.approx(0.4)
    assert after["wall"]["by_agent"]["cm"] == {"seconds": 90 + record["elapsed_seconds"], "task_count": 2}


@pytest.mark.parametrize(
    "writer", [write_scripted_shape, write_scripted_then_diagnosed_shape], ids=["scripted", "scripted-then-diagnosed"]
)
def test_a_scripted_release_tasks_late_landing_tokens_json_counts_under_cm(
    tmp_path: pathlib.Path, rc_with_release_task_pending, writer
) -> None:
    """A release task the wake scripted -- its run alone, or its run and then a diagnosis call --
    landing after the rollup is counted by the refresh under cm, with no warning: only the
    diagnosis call's tokens, every invocation and its elapsed seconds; a run alone counts under the
    model script, a diagnosed one under the diagnosis call's model."""
    root, release = rc_with_release_task_pending
    record = writer(release / "artifacts" / "tokens.json", rc_version=_VERSION)
    calls = record.get("model_usage") or {}
    usage = next(iter(calls.values()), dict.fromkeys(("input_tokens", "output_tokens"), 0))

    result = _refresh(tmp_path, release, root)

    assert result.returncode == 0, result.stderr
    assert "WARNING" not in result.stderr
    after = _read_rollup(root)
    assert after["tasks"]["by_agent"] == {"cm": 2}
    cm = after["tokens"]["by_agent"]["cm"]
    assert (cm["input"], cm["output"], cm["invocations"]) == (
        1000 + usage["input_tokens"],
        200 + usage["output_tokens"],
        1 + record["invocations"],
    )
    by_model = {model: entry["invocations"] for model, entry in after["tokens"]["by_model"].items()}
    assert by_model.get("script", 0) == (0 if calls else 1)
    assert all(by_model.get(model, 0) >= record["invocations"] for model in calls)
    assert after["wall"]["by_agent"]["cm"] == {"seconds": 90 + record["elapsed_seconds"], "task_count": 2}


def _one_line(script: pathlib.Path) -> str:
    """*script*'s text with its line continuations joined and its whitespace collapsed."""
    return " ".join(script.read_text(encoding="utf-8").replace("\\\n", " ").split())


def test_finalize_metrics_steps_roll_a_mixed_shape_board_up_to_the_tasks_summed_totals(
    tmp_path: pathlib.Path,
) -> None:
    """The RC roll-ups the CM finalize metrics steps write -- the token roll-up from
    lib/cm/release_finalize.sh's aggregate_tokens step and the metrics roll-up from
    cm/finalize.sh's metrics_aggregator step, run with the arguments those steps pass --
    are, on a board mixing both shapes, the roll-ups the aggregators write for the same
    tasks all in the old shape, and carry the sum of the tasks' top-level totals."""
    release_finalize = _one_line(_team_dir() / "scripts" / "lib" / "cm" / "release_finalize.sh")
    assert '_agg_script="$KANBAN_ROOT/pm-agent/aggregate_tokens.py"' in release_finalize
    assert 'python3 "$_agg_script" --project "$PROJECT_NAME" --rc "$ACTIVE_RC" --kanban-root' in release_finalize
    finalize = _one_line(_team_dir() / "scripts" / "cm" / "finalize.sh")
    assert '_fin_metrics_agg_script="$KANBAN_ROOT/scripts/lib/metrics_aggregator.py"' in finalize
    assert (
        'python3 "$_fin_metrics_agg_script" --project "$_pub_kanban_project" --rc "$TARGET_VERSION"'
        " --workflow-type document --kanban-root"
    ) in finalize

    rollups = {}
    for shape in ("old", "mixed"):
        root = metrics_cases.build_task_board(tmp_path / shape, shape)
        for which, argv in (
            ("tokens", ("--rc", metrics_cases.BOARD_RC)),
            ("metrics", ("--rc", metrics_cases.BOARD_RC, "--workflow-type", "document")),
        ):
            built = metrics_cases.run_board_aggregator(root, which, *argv)
            assert built.returncode == 0, built.stderr
        project = root / "projects" / metrics_cases.BOARD_PROJECT
        tokens = json.loads((project / "usage" / "rc" / f"{metrics_cases.BOARD_RC}-tokens.json").read_text("utf-8"))
        tokens.pop("shipped_at")
        metrics = json.loads((project / "metrics" / "rc" / f"{metrics_cases.BOARD_RC}.json").read_text("utf-8"))
        rollups[shape] = (tokens, metrics)
        expected = metrics_cases.board_totals(root)

    assert rollups["mixed"] == rollups["old"]
    tokens, metrics = rollups["mixed"]
    assert tokens["totals"]["cost_usd"] == pytest.approx(expected["cost_usd"], abs=1e-6)
    assert (tokens["totals"]["invocations"], tokens["totals"]["uncaptured_tasks"]) == (expected["invocations"], 0)
    by_agent = {role: totals["cost_usd"] for role, totals in expected["by_agent"].items()}
    assert {task["agent"]: task["cost_usd"] for task in tokens["tasks"]} == pytest.approx(by_agent, abs=1e-6)
    assert metrics["workflow_type"] == "document"
    assert metrics["tasks"]["total"] == expected["tasks"] == 4
    assert metrics["tokens"]["total"] == {
        key: expected[key] for key in ("input", "output", "cache_read", "cache_write", "invocations")
    }


def _usage_rollup_path(root: pathlib.Path) -> pathlib.Path:
    return root / "projects" / _PROJECT / "usage" / "rc" / f"{_VERSION}-tokens.json"


def _report(tmp_path: pathlib.Path, root: pathlib.Path, script: str, *args: str) -> str:
    """The stdout of team/scripts/<script> run against *root* from a foreign cwd."""
    cwd = tmp_path / "cwd"
    cwd.mkdir(exist_ok=True)
    (root / "tmp").mkdir(exist_ok=True)
    env = build_scrubbed_env(
        home_dir=tmp_path / "home",
        extra_path_dirs=[pathlib.Path(sys.executable).parent],
        extra_env={
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(root),
            "KANBAN_ROOT": str(root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(root / "tmp"),
            "NO_COLOR": "1",
        },
    )
    command = [str(_team_dir() / "scripts" / script), "--project", _PROJECT, "--kanban-root", str(root), *args]
    result = subprocess.run(command, capture_output=True, text=True, env=env, cwd=str(cwd), timeout=120)
    assert result.returncode == 0, result.stderr
    return result.stdout


def test_the_usage_rollup_is_refreshed_beside_the_metrics_rollup(
    tmp_path: pathlib.Path, rc_with_release_task_pending
) -> None:
    """With the token-usage roll-up written at finalize too, the refresh after the release
    task's tokens.json lands rebuilds it, keeping its shipped_at, and the two RC reports then
    count the same tasks and tokens."""
    root, release = rc_with_release_task_pending
    finalize = subprocess.run(
        [
            sys.executable,
            "pm-agent/aggregate_tokens.py",
            "--project",
            _PROJECT,
            "--rc",
            _VERSION,
            "--kanban-root",
            str(root),
        ],
        cwd=str(_team_dir()),
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert finalize.returncode == 0, finalize.stderr
    shipped_at = json.loads(_usage_rollup_path(root).read_text(encoding="utf-8"))["shipped_at"]
    _write_tokens(release, input_tokens=5000, output_tokens=800, elapsed_seconds=300)

    result = _refresh(tmp_path, release, root)

    assert result.returncode == 0, result.stderr
    assert "usage roll-up refresh" in result.stderr, result.stderr
    usage = json.loads(_usage_rollup_path(root).read_text(encoding="utf-8"))
    assert [task["task_id"] for task in usage["tasks"]] == ["CM-20260517-001-open-rc-1-4-2", release.name]
    assert usage["shipped_at"] == shipped_at
    cost_csv = _report(tmp_path, root, "cost-report.sh", "--rc", _VERSION, "--csv")
    [cost_row] = [row for row in csv.DictReader(io.StringIO(cost_csv)) if row["agent"] == "ALL"]
    metrics_rc = json.loads(_report(tmp_path, root, "metrics-report.sh", "--rc", _VERSION))
    assert int(cost_row["total_input_tokens"]) == metrics_rc["tokens"]["total"]["input"] == 1000 + 5000
    assert int(cost_row["total_output_tokens"]) == metrics_rc["tokens"]["total"]["output"] == 200 + 800
    assert int(cost_row["total_invocations"]) == metrics_rc["tokens"]["total"]["invocations"] == 2


# ---------------------------------------------------------------------------
# When there is nothing to refresh
# ---------------------------------------------------------------------------


def test_task_whose_rc_has_no_rollup_yet_writes_nothing(tmp_path: pathlib.Path) -> None:
    """Before finalize has written the rollup, the refresh is a silent no-op:
    finalize's own aggregation will already include this task."""
    root = tmp_path / "kanban"
    task = _make_task(root, "CODER-20260517-002-some-work", role="coder")
    _write_tokens(task, input_tokens=10, output_tokens=5, elapsed_seconds=1)

    result = _refresh(tmp_path, task, root)

    assert result.returncode == 0, result.stderr
    assert result.stderr.strip() == "", "no rollup exists, so nothing should be narrated; stderr was:\n" + result.stderr
    assert not _rollup_path(root).exists()
    assert not (root / "projects" / _PROJECT / "metrics").exists()


def test_task_without_release_version_leaves_other_rollups_untouched(
    tmp_path: pathlib.Path, rc_with_release_task_pending
) -> None:
    """A task that names no Release Version cannot be attributed to any RC,
    so an existing rollup is left byte-for-byte as it was."""
    root, _release = rc_with_release_task_pending
    unattributed = _make_task(root, "WRITER-20260517-003-unversioned", role="writer", release_version=None)
    _write_tokens(unattributed, input_tokens=10, output_tokens=5, elapsed_seconds=1)
    bytes_before = _rollup_path(root).read_bytes()

    result = _refresh(tmp_path, unattributed, root)

    assert result.returncode == 0, result.stderr
    assert result.stderr.strip() == ""
    assert _rollup_path(root).read_bytes() == bytes_before


# ---------------------------------------------------------------------------
# Liberal reading of the README field
# ---------------------------------------------------------------------------


def test_release_version_without_v_prefix_under_padded_heading_resolves(
    tmp_path: pathlib.Path, rc_with_release_task_pending
) -> None:
    """'1.4.2' under '## Release Version   ' (trailing spaces, blank line, padded
    value) still resolves to the v1.4.2 rollup."""
    root, release = rc_with_release_task_pending
    bare_version = _VERSION[1:]
    (release / "README.md").write_text(
        f"# Task\n\n## Role\ncm\n\n## Release Version   \n\n   {bare_version}  \n\n## Notes\nnone\n",
        encoding="utf-8",
    )
    _write_tokens(release, input_tokens=5000, output_tokens=800, elapsed_seconds=300)

    result = _refresh(tmp_path, release, root)

    assert result.returncode == 0, result.stderr
    assert _read_rollup(root)["tasks"]["by_agent"] == {"cm": 2}


# ---------------------------------------------------------------------------
# workflow_type survives the refresh
# ---------------------------------------------------------------------------


def test_document_workflow_rollup_keeps_its_workflow_type(tmp_path: pathlib.Path) -> None:
    """A rollup written with --workflow-type document is refreshed as document,
    not flipped to the aggregator's 'release' default."""
    root = tmp_path / "kanban"
    open_rc = _make_task(root, "CM-20260517-001-open-rc-1-4-2")
    _write_tokens(open_rc, input_tokens=1000, output_tokens=200, elapsed_seconds=90)
    release = _make_task(root, "CM-20260517-004-release-1-4-2")
    first = _aggregate_as_finalize_does(root, workflow_type="document")
    assert first.returncode == 0, first.stderr
    assert _read_rollup(root)["workflow_type"] == "document"
    _write_tokens(release, input_tokens=5000, output_tokens=800, elapsed_seconds=300)

    result = _refresh(tmp_path, release, root)

    assert result.returncode == 0, result.stderr
    after = _read_rollup(root)
    assert after["workflow_type"] == "document"
    assert after["tasks"]["by_agent"] == {"cm": 2}


# ---------------------------------------------------------------------------
# A failed refresh never fails the caller and never damages the rollup
# ---------------------------------------------------------------------------


def _failing_aggregator_path(tmp_path: pathlib.Path) -> str:
    """A PATH whose python3 fails only the aggregator run (exit 3): the
    script argument is the aggregator. Every other python3 call -- the
    Release Version read, the inbox write whose text names the aggregator
    -- runs the real interpreter."""
    shim_dir = tmp_path / "shim"
    shim_dir.mkdir(exist_ok=True)
    shim = shim_dir / "python3"
    shim.write_text(
        "#!/usr/bin/env bash\n"
        "case \"${1:-}\" in *metrics_aggregator.py) echo 'aggregator unavailable' >&2; exit 3 ;; esac\n"
        f'exec "{sys.executable}" "$@"\n'
    )
    shim.chmod(0o755)
    return f"{shim_dir}{os.pathsep}{os.environ.get('PATH', '')}"


def _open_inbox_entries(root: pathlib.Path) -> list[str]:
    inbox = root / "projects" / _PROJECT / "operator-inbox.md"
    if not inbox.exists():
        return []
    open_body = inbox.read_text(encoding="utf-8").split("## Open", 1)[1].split("\n## ", 1)[0]
    return open_body.split("### INBOX-")[1:]



def test_failed_aggregator_run_is_a_warning_and_rollup_is_unchanged(
    tmp_path: pathlib.Path, rc_with_release_task_pending
) -> None:
    """With the aggregator's python3 run failing, the refresh still returns 0
    under strict mode, narrates a WARNING naming the rollup, and leaves the
    rollup's bytes exactly as finalize wrote them. The shim fails only the
    aggregator; every other python3 call (the Release Version read) runs the
    real interpreter."""
    root, release = rc_with_release_task_pending
    _write_tokens(release, input_tokens=5000, output_tokens=800, elapsed_seconds=300)
    bytes_before = _rollup_path(root).read_bytes()

    result = _refresh(tmp_path, release, root, extra_env={"PATH": _failing_aggregator_path(tmp_path)})

    assert result.returncode == 0, "a failed refresh must not fail the caller; stderr was:\n" + result.stderr
    assert "WARNING" in result.stderr
    assert "exited with code 3" in result.stderr
    assert (
        str(_rollup_path(root)) in result.stderr
    ), "the warning should name the rollup that kept its finalize-time contents"
    assert _rollup_path(root).read_bytes() == bytes_before


def test_failed_refresh_leaves_one_inbox_entry_naming_the_rollup_and_the_rerun(
    tmp_path: pathlib.Path, rc_with_release_task_pending
) -> None:
    """A failed refresh writes one operator inbox entry, sourced as the task,
    naming the rollup and the aggregator command; stdout stays empty."""
    root, release = rc_with_release_task_pending
    _write_tokens(release, input_tokens=5000, output_tokens=800, elapsed_seconds=300)

    result = _refresh(tmp_path, release, root, extra_env={"PATH": _failing_aggregator_path(tmp_path)})

    assert result.returncode == 0, result.stderr
    assert result.stdout == "", "all narration goes to stderr"
    assert "Operator inbox: INBOX-0001" in result.stderr, result.stderr
    entries = _open_inbox_entries(root)
    assert len(entries) == 1, entries
    assert f"**Source:** {release.name}" in entries[0], entries[0]
    assert str(_rollup_path(root)) in entries[0], entries[0]
    assert f"metrics_aggregator.py --project {_PROJECT} --rc {_VERSION}" in entries[0], entries[0]


def test_successful_refresh_leaves_no_inbox_entry(tmp_path: pathlib.Path, rc_with_release_task_pending) -> None:
    root, release = rc_with_release_task_pending
    _write_tokens(release, input_tokens=5000, output_tokens=800, elapsed_seconds=300)

    result = _refresh(tmp_path, release, root)

    assert result.returncode == 0, result.stderr
    assert _read_rollup(root)["tasks"]["by_agent"] == {"cm": 2}
    assert not (root / "projects" / _PROJECT / "operator-inbox.md").exists(), result.stderr


def _lib_without_aggregator(tmp_path: pathlib.Path) -> pathlib.Path:
    """An installed-shape tree whose scripts/lib/ lacks metrics_aggregator.py.

    Returns the copied metrics_rollup_refresh.sh. The package is linked in
    beside scripts/ so pp_run_ops finds it from the copy's own location.
    """
    install = tmp_path / "broken_install"
    lib = install / "scripts" / "lib"
    shutil.copytree(
        _team_dir() / "scripts" / "lib",
        lib,
        ignore=shutil.ignore_patterns("metrics_aggregator.py", "__pycache__"),
    )
    (install / "pgai_agent_kanban").symlink_to(_team_dir() / "pgai_agent_kanban", target_is_directory=True)
    return lib / "metrics_rollup_refresh.sh"


def test_missing_aggregator_leaves_one_inbox_entry_naming_its_path_across_reruns(
    tmp_path: pathlib.Path, rc_with_release_task_pending
) -> None:
    """With the aggregator absent from beside the lib, the refresh returns 0
    under strict mode, keeps its WARNING, leaves the rollup untouched, and
    writes one inbox entry naming the missing path; a re-run adds none."""
    root, release = rc_with_release_task_pending
    _write_tokens(release, input_tokens=5000, output_tokens=800, elapsed_seconds=300)
    bytes_before = _rollup_path(root).read_bytes()
    lib = _lib_without_aggregator(tmp_path)
    missing = lib.parent / "metrics_aggregator.py"
    script = f"set -euo pipefail\nsource '{lib}'\nmetrics_rollup_refresh_for_task '{release}' '{root}' '{_PROJECT}'\n"

    first = run_bash(tmp_path, script, timeout=60)
    second = run_bash(tmp_path, script, timeout=60)

    for result in (first, second):
        assert result.returncode == 0, result.stderr
        assert result.stdout == "", "all narration goes to stderr"
        assert f"aggregator not found at {missing}" in result.stderr, result.stderr
        assert "Operator inbox: INBOX-0001" in result.stderr, result.stderr
    entries = _open_inbox_entries(root)
    assert len(entries) == 1, entries
    entry = entries[0]
    assert f"**Source:** {release.name}" in entry, entry
    assert f"the aggregator {missing} is missing" in entry, entry
    assert str(_rollup_path(root)) in entry, entry
    assert f"python3 {missing} --project {_PROJECT} --rc {_VERSION} --kanban-root {root}" in entry, entry
    assert "<" not in entry.split("**How to answer:**", 1)[-1], "the by-hand command carries no placeholder"
    assert _rollup_path(root).read_bytes() == bytes_before
