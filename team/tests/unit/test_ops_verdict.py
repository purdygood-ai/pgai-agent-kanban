"""
test_ops_verdict.py — Unit tests for pgai_agent_kanban.ops.verdict: the one
implementation behind team/scripts/why.sh, team/scripts/verdict-report.sh
and GET /verdicts.

Coverage:

  1. Route/CLI parity (tests/fixtures/route_cli_parity.py): GET /verdicts
     calls ops.verdict.resolve_verdicts with no subprocess, and why.sh (plain
     and --details) and verdict-report.sh reach the same function through
     pp_run_ops; the route's verdict line equals the CLI's on twin boards.
  2. Behaviour against the committed golden
     (tests/fixtures/golden/verdicts_cli.json, recorded from the scripts and
     the route before the verdict logic moved to Python): for every scenario
     in tests/fixtures/verdict_cases.py -- every verdict word and cause, the
     --details pane deferred and not deferred, an Active RC set and none, a
     posture that refuses, an empty registry, --help and usage errors --
     why.sh and verdict-report.sh stdout, stderr and exit code, and the
     GET /verdicts status and body, are unchanged. The outcomes that changed
     on purpose are recorded beside the old ones with their reason.
  3. The report: details per project only, a posture refusal carried rather
     than raised (and never printed over), the JSON and block shapes, the
     CLI's refusals, and that resolving reads without writing. Both HALTED
     remedies (a HALT file alone, and an OVERWATCH Decision recorded) name
     the unhalt.sh an installed kanban carries under its root, shell-quoted
     when the root contains a space; the STUCK-LOCK remedy and the
     --details lock violation line name the installed release-locks.sh and
     why.sh the same way, and every SOP-core.md and lock_provenance.sh
     citation names the installed file under the root. The operator stop
     file (where the wake looks for it, resolved as the shell resolves it)
     and the active provider's usage-limit pause halt queued work in why.sh
     and the route alike, and an OVERWATCH Decision is a HALT's cause only
     when it was written no earlier than the HALT file. The BLOCKED remedy
     is the task-status.sh command that returns the task to BACKLOG, and it
     runs as printed; intake a version ceiling holds is named with that
     ceiling, the refused version and the command that raises it; a
     requirements file whose ## Target Version names another version than
     its file name is named with both, and the rename its remedy prints
     returns it to waiting.
  4. The shell-faithful readers against the shell itself: the xargs-style
     state normaliser, the tab-separated read, the project lock matcher and
     the stale-lock threshold and its derivation.
"""

from __future__ import annotations

import datetime
import hashlib
import json
import os
import pathlib
import shlex
import subprocess
import sys

import pytest

_TEAM_DIR = pathlib.Path(__file__).resolve().parents[2]
if str(_TEAM_DIR) not in sys.path:
    sys.path.insert(0, str(_TEAM_DIR))

from pgai_agent_kanban.lib import defer_posture, provider_pause  # noqa: E402
from pgai_agent_kanban.lib import operator_verb_manifest as ovm  # noqa: E402
from pgai_agent_kanban.ops import locks as ops_locks  # noqa: E402
from pgai_agent_kanban.ops import verdict  # noqa: E402
from pgai_agent_kanban.ops.context import OpsContext  # noqa: E402
from pgai_agent_kanban.overwatch.halt_provenance import installed_script_command  # noqa: E402
from tests.fixtures import verdict_cases as cases  # noqa: E402
from tests.fixtures.golden_board import PROJECT_NAME, build_synthetic_board  # noqa: E402
from tests.fixtures.route_cli_parity import (  # noqa: E402
    assert_cli_reaches_function,
    assert_route_cli_parity,
    build_api_client,
)
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env  # noqa: E402

_LIB_DIR = _TEAM_DIR / "scripts" / "lib"


def _env(tmp_path: pathlib.Path, root: pathlib.Path) -> dict:
    return build_scrubbed_env(
        home_dir=tmp_path / "home",
        extra_env={
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(root),
            "KANBAN_ROOT": str(root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "scratch"),
        },
    )


def _board(tmp_path: pathlib.Path, name: str) -> pathlib.Path:
    board = tmp_path / name
    build_synthetic_board(board)
    return board


# ---------------------------------------------------------------------------
# 1. Route/CLI parity
# ---------------------------------------------------------------------------


def test_manifest_row_names_resolve_verdicts():
    verb = ovm.get_verb("why")
    assert verb.impl == "module:pgai_agent_kanban.ops.verdict.resolve_verdicts"
    assert (verb.rest_method, verb.rest_route, verb.script) == ("GET", "/verdicts", "scripts/why.sh")


def test_verdicts_route_and_why_reach_resolve_verdicts(tmp_path, monkeypatch):
    rest_board = _board(tmp_path, "rest-board")
    cli_board = _board(tmp_path, "cli-board")
    (tmp_path / "scratch").mkdir()
    client = build_api_client(rest_board)
    monkeypatch.setenv("PGAI_AGENT_KANBAN_ROOT_PATH", str(rest_board))
    monkeypatch.delenv("PGAI_PROJECT_NAME", raising=False)

    result = assert_route_cli_parity(
        "why",
        client,
        params={"project": PROJECT_NAME},
        cli_args=["--project", PROJECT_NAME],
        env=_env(tmp_path, cli_board),
        scratch_dir=tmp_path / "scratch",
    )

    assert result.target.dotted == "pgai_agent_kanban.ops.verdict.resolve_verdicts"
    assert result.response.status_code == 200, result.response.text
    (entry,) = result.response.json()["verdicts"]
    assert result.cli is not None
    assert result.cli.completed.returncode == entry["exit_code"], result.cli.completed.stderr
    assert result.cli.completed.stdout == entry["line"].replace(str(rest_board), str(cli_board)) + "\n"


def test_details_route_and_why_details_reach_resolve_verdicts(tmp_path, monkeypatch):
    rest_board = _board(tmp_path, "rest-board")
    cli_board = _board(tmp_path, "cli-board")
    (tmp_path / "scratch").mkdir()
    client = build_api_client(rest_board)
    monkeypatch.setenv("PGAI_AGENT_KANBAN_ROOT_PATH", str(rest_board))
    monkeypatch.delenv("PGAI_PROJECT_NAME", raising=False)

    result = assert_route_cli_parity(
        "why",
        client,
        params={"project": PROJECT_NAME, "details": "true"},
        cli_args=["--project", PROJECT_NAME, "--details"],
        env=_env(tmp_path, cli_board),
        scratch_dir=tmp_path / "scratch",
    )

    body = result.response.json()
    assert set(body) == {"verdicts", "posture", "release_locks", "queue_tails", "warnings"}
    out = result.cli.completed.stdout
    assert out.startswith(body["verdicts"][0]["line"].replace(str(rest_board), str(cli_board)) + "\n")
    assert "\n== posture ==\n" in out and "\n== docker use ==\n" in out


def test_verdict_report_reaches_resolve_verdicts(tmp_path):
    cli_board = _board(tmp_path, "cli-board")
    (tmp_path / "scratch").mkdir()
    row = ovm.get_verb("why")
    report_row = type(
        "Row",
        (),
        {
            "name": "why",
            "impl": row.impl,
            "rest_method": row.rest_method,
            "rest_route": row.rest_route,
            "script": "scripts/verdict-report.sh",
        },
    )()
    run = assert_cli_reaches_function(
        report_row,
        cli_args=["--project", PROJECT_NAME, "--details"],
        env=_env(tmp_path, cli_board),
        scratch_dir=tmp_path / "scratch",
    )
    assert run.completed.returncode == 0, run.completed.stderr
    assert run.completed.stdout.startswith(f"project={PROJECT_NAME}\nverdict=")


def test_no_shell_copy_of_the_verdict_remains():
    assert not (_LIB_DIR / "verdict.sh").exists()
    for script in ("why.sh", "verdict-report.sh"):
        text = (_TEAM_DIR / "scripts" / script).read_text(encoding="utf-8")
        assert "verdict_resolve_project" not in text and "lib/verdict.sh" not in text, script
    reads = (_TEAM_DIR / "pgai_agent_kanban" / "api" / "reads.py").read_text(encoding="utf-8")
    assert "_parse_verdict_report_blocks" not in reads
    assert 'verdict-report.sh"' not in reads


# ---------------------------------------------------------------------------
# 2. Behaviour equals the recorded behaviour
# ---------------------------------------------------------------------------



@pytest.fixture(autouse=True)
def _drop_held_lock_flocks():
    """Drop the flocks a board built here took for locks naming this process."""
    yield
    cases.release_held_locks()


def _golden() -> dict:
    return json.loads(cases.GOLDEN_FILE.read_text(encoding="utf-8"))


@pytest.mark.parametrize("name", sorted(cases.SCENARIOS))
def test_scenario_matches_the_recorded_behaviour(tmp_path, name):
    golden = _golden()
    deliberate = golden["deliberate_changes"].get(name, {})
    got = cases.run_scenario(tmp_path, name)
    expected = {
        label: deliberate[label]["outcome"] if label in deliberate else outcome
        for label, outcome in golden["scenarios"][name].items()
    }
    for label in expected:
        assert got[label] == expected[label], f"{name}: {label}"
    assert set(got) == set(expected)


def test_every_scenario_is_recorded():
    golden = _golden()
    assert set(golden["scenarios"]) == set(cases.SCENARIOS)
    for name, (_builder, commands) in cases.SCENARIOS.items():
        assert set(golden["scenarios"][name]) == {cases.command_label(c) for c in commands}, name


def test_each_deliberate_change_names_its_reason_and_differs_from_the_record():
    golden = _golden()
    assert golden["deliberate_changes"], "the recorded deliberate changes are part of the contract"
    for name, labels in golden["deliberate_changes"].items():
        for label, change in labels.items():
            assert change["reason"].strip()
            assert change["outcome"] != golden["scenarios"][name][label]


def test_the_cr_terminated_halt_reason_now_reaches_the_json_whole():
    walk = _golden()["deliberate_changes"]["walk"]["GET /verdicts"]["outcome"]
    zeta = [e for e in json.loads(walk["body"])["verdicts"] if e["project"] == "zeta"][0]
    assert zeta["cause"].endswith("regression in v1.0.0\r)")
    assert zeta["line"].endswith("--project zeta")


# ---------------------------------------------------------------------------
# 3. The report
# ---------------------------------------------------------------------------


def _small_root(tmp_path: pathlib.Path) -> pathlib.Path:
    root = tmp_path / "root"
    cases.projects_cfg(root, [("alpha", 1, True), ("beta", 2, True)])
    alpha = cases.project(root, "alpha")
    cases.task(alpha, "CODER-1", "WORKING", cases.NOW)
    cases.project(root, "beta")
    return root


@pytest.mark.parametrize("root_name", ["root", "kanban root"])
@pytest.mark.parametrize("with_decision", [False, True])
def test_a_halted_remedy_names_the_installed_unhalt_script(tmp_path, root_name, with_decision):
    root = tmp_path / root_name
    cases.projects_cfg(root, [("alpha", 1, True)])
    alpha = cases.project(root, "alpha")
    cases.write(alpha / "HALT", "# ship-policy\n", mtime=cases.HALT_BEFORE_DECISION)
    if with_decision:
        cases.release_state(alpha, "v1.0.0", cases.decision("C", "v1.0.0", "escalated to a human"))

    result = verdict.resolve_project_verdict(root, "alpha", now=cases.NOW)

    assert result.verdict == verdict.VERDICT_HALTED
    assert ("OVERWATCH Decision recorded" in result.cause) is with_decision
    assert "team/scripts/unhalt.sh" not in result.remedy
    prefix = "once the underlying issue is resolved, run: "
    assert prefix in result.remedy and result.line.endswith(result.remedy)
    printed = result.remedy.split(prefix, 1)[1]
    assert shlex.split(printed) == [f"{root}/scripts/unhalt.sh", "--project", "alpha"]
    if " " in root_name:
        assert printed.startswith(f"'{root}/scripts/unhalt.sh'")
    assert "team/SOP-core.md" not in result.remedy
    assert f"({root}/SOP-core.md, 'HALT Flags')" in result.remedy


def _queued_root(root: pathlib.Path) -> pathlib.Path:
    """One project, alpha, with one BACKLOG task: IDLE until something halts it."""
    cases.projects_cfg(root, [("alpha", 1, True)])
    cases.task(cases.project(root, "alpha"), "CODER-1", "BACKLOG", cases.NOW)
    return root


def test_a_fleet_halt_halts_every_lane_in_why_and_the_route(tmp_path, monkeypatch):
    rest_board = _queued_root(tmp_path / "rest-board")
    cli_board = _queued_root(tmp_path / "cli-board")
    for board in (rest_board, cli_board):
        cases.write(board / "HALT", "")
    (tmp_path / "scratch").mkdir()
    monkeypatch.setenv("PGAI_AGENT_KANBAN_ROOT_PATH", str(rest_board))
    monkeypatch.delenv("PGAI_PROJECT_NAME", raising=False)

    result = assert_route_cli_parity(
        "why",
        build_api_client(rest_board),
        params={"project": "alpha"},
        cli_args=["--project", "alpha"],
        env=_env(tmp_path, cli_board),
        scratch_dir=tmp_path / "scratch",
    )

    (entry,) = result.response.json()["verdicts"]
    assert (entry["verdict"], entry["exit_code"]) == (verdict.VERDICT_HALTED, verdict.EXIT_HALTED)
    assert result.cli.completed.returncode == verdict.EXIT_HALTED, result.cli.completed.stderr
    line = result.cli.completed.stdout
    assert line == entry["line"].replace(str(rest_board), str(cli_board)) + "\n"
    assert line.startswith("alpha: HALTED — ")
    assert f"{cli_board}/HALT is present" in line
    assert line.rstrip("\n").endswith(f"run: {cli_board}/scripts/unhalt-global.sh")
    assert "unhalt.sh" not in line


def test_a_project_halt_and_a_fleet_halt_together_name_both(tmp_path):
    root = _queued_root(tmp_path / "root")
    cases.write(root / "HALT", "# fleet stop for maintenance\n")
    cases.write(root / "projects" / "alpha" / "HALT", "# ship-policy\n")

    result = verdict.resolve_project_verdict(root, "alpha", now=cases.NOW)

    assert (result.verdict, result.exit_code) == (verdict.VERDICT_HALTED, verdict.EXIT_HALTED)
    assert f"{root}/projects/alpha/HALT is present (ship-policy)" in result.cause
    assert f"{root}/HALT is present (fleet stop for maintenance)" in result.cause
    assert f"run: {root}/scripts/unhalt.sh --project alpha;" in result.remedy
    assert result.remedy.endswith(f"run: {root}/scripts/unhalt-global.sh")


def test_a_disabled_project_stays_idle_under_a_fleet_halt(tmp_path):
    root = tmp_path / "root"
    cases.projects_cfg(root, [("alpha", 1, False)])
    cases.project(root, "alpha")
    cases.write(root / "HALT", "")

    assert verdict.resolve_project_verdict(root, "alpha", now=cases.NOW).verdict == verdict.VERDICT_IDLE


def _decision_wake_event(stamp: str, subject: str, outcome: str) -> str:
    """A decision-wake ``## OVERWATCH Decision`` event, as the decision executor writes it with no RC open."""
    return (
        "\n## OVERWATCH Decision\n"
        f"Timestamp: {stamp}\nVersion: none\nLane: decision-wake\nEvidence:\n"
        f"  - decision: kind=verb name=clear-chain-halt source={subject} result=done\n"
        f"  - why: the cause check passed\nVerbs Run:\n  - none\nOutcome: {outcome}\n"
    )


@pytest.mark.parametrize(
    "subject, written, named",
    [
        ("halt:alpha", cases.NOW - 600, False),  # cleared an earlier HALT; this one came later
        ("halt:alpha", cases.NOW + 60, True),  # about this HALT, written after it
        ("CODER-1", cases.NOW + 60, False),  # about a task, not a HALT
        ("halt:beta", cases.NOW + 60, False),  # about another project's HALT
    ],
)
def test_a_halted_cause_names_a_decision_only_when_it_is_about_this_halt(tmp_path, subject, written, named):
    root = _queued_root(tmp_path / "root")
    alpha = root / "projects" / "alpha"
    cases.release_state(alpha, "none", _decision_wake_event(cases.stamp(written), subject, "cleared the HALT"))
    cases.write(alpha / "HALT", "# operator pause for the migration\n", mtime=cases.NOW)

    result = verdict.resolve_project_verdict(root, "alpha", now=cases.NOW)

    assert result.verdict == verdict.VERDICT_HALTED
    assert ("OVERWATCH Decision recorded (lane decision-wake, none)" in result.cause) is named
    if not named:
        assert result.cause == f"{alpha}/HALT is present (operator pause for the migration)"


def _lane_event(written: int, lane: str, version: str, outcome: str) -> str:
    """A resolution-stage ``## OVERWATCH Decision`` event, as a lane writes it."""
    return (
        "\n## OVERWATCH Decision\n"
        f"Timestamp: {cases.stamp(written)}\nVersion: {version}\nLane: {lane}\nEvidence:\n  - HALT\n"
        f"Verbs Run:\n  - unhalt.sh\nOutcome: {outcome}\n"
    )


@pytest.mark.parametrize(
    "written, named",
    [
        (cases.NOW - 600, False),  # cleared an earlier ship-policy HALT; the operator halted later
        (cases.NOW, True),  # written the same second as the HALT
        (cases.NOW + 60, True),  # about this HALT, written after it
    ],
)
def test_a_lane_event_is_the_halt_cause_only_when_written_no_earlier_than_the_halt(tmp_path, written, named):
    root = _queued_root(tmp_path / "root")
    alpha = root / "projects" / "alpha"
    outcome = "EXECUTED -- cleared the ship-policy HALT and resumed the lane"
    cases.release_state(alpha, "v1.2.0", _lane_event(written, "A", "v1.2.0", outcome))
    cases.write(alpha / "HALT", "# operator stop for maintenance\n", mtime=cases.NOW)

    result = verdict.resolve_project_verdict(root, "alpha", now=cases.NOW)

    assert result.verdict == verdict.VERDICT_HALTED
    assert ("OVERWATCH Decision recorded (lane A, v1.2.0)" in result.cause) is named
    if not named:
        assert result.cause == f"{alpha}/HALT is present (operator stop for maintenance)"


#: The names the wake's config load exports for the stop file; an in-process
#: resolve must not inherit a caller's values for them.
_STOP_FILE_NAMES = ("STOP_FILE", "STOP_FILE_SOURCE")


@pytest.fixture
def unset_stop_file_env(monkeypatch, tmp_path):
    """Resolve the stop file from the board alone, whatever the caller's environment holds."""
    for name in _STOP_FILE_NAMES:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("PGAI_AGENT_KANBAN_TEMP_DIR", str(tmp_path / "temp-root"))


def test_the_stop_file_halts_queued_work_in_why_and_the_route(tmp_path, monkeypatch, unset_stop_file_env):
    rest_board = _queued_root(tmp_path / "rest-board")
    cli_board = _queued_root(tmp_path / "cli-board")
    for board in (rest_board, cli_board):
        cases.write(board / "STOP", "")
    (tmp_path / "scratch").mkdir()
    monkeypatch.setenv("PGAI_AGENT_KANBAN_ROOT_PATH", str(rest_board))
    monkeypatch.delenv("PGAI_PROJECT_NAME", raising=False)

    result = assert_route_cli_parity(
        "why",
        build_api_client(rest_board),
        params={"project": "alpha"},
        cli_args=["--project", "alpha"],
        env=_env(tmp_path, cli_board),
        scratch_dir=tmp_path / "scratch",
    )

    (entry,) = result.response.json()["verdicts"]
    assert (entry["verdict"], entry["exit_code"]) == (verdict.VERDICT_HALTED, verdict.EXIT_HALTED)
    assert result.cli.completed.returncode == verdict.EXIT_HALTED, result.cli.completed.stderr
    line = result.cli.completed.stdout
    assert line == entry["line"].replace(str(rest_board), str(cli_board)) + "\n"
    assert line.startswith(f"alpha: HALTED — the operator stop file {cli_board}/STOP is present")
    assert line.rstrip("\n").endswith(f"rm -f {cli_board}/STOP")
    assert "IDLE" not in line and "will pick up queued work" not in line


@pytest.mark.parametrize(
    "cfg, env, stop_at",
    [
        ("[wake]\nstop_file = {root}/custom-stop  # moved\n", {}, "{root}/custom-stop"),
        ("[wake]\nstop_file =\n", {}, None),  # a blank key: no stop file at all, not even <root>/STOP
        ("", {"STOP_FILE": "{root}/env-stop"}, "{root}/env-stop"),
        # Exported by an earlier config load, equal to what the cfg gives: not an override.
        ("", {"STOP_FILE": "{root}/STOP", "STOP_FILE_SOURCE": "default"}, "{root}/STOP"),
    ],
)
def test_the_stop_file_is_where_the_wake_looks(tmp_path, monkeypatch, unset_stop_file_env, cfg, env, stop_at):
    root = _queued_root(tmp_path / "root")
    cases.write(root / "kanban.cfg", cfg.format(root=root))
    for path in ("STOP", "custom-stop", "env-stop"):
        cases.write(root / path, "")
    for name, value in env.items():
        monkeypatch.setenv(name, value.format(root=root))

    result = verdict.resolve_project_verdict(root, "alpha", now=cases.NOW)

    if stop_at is None:
        assert result.verdict == verdict.VERDICT_IDLE
        return
    stop_at = stop_at.format(root=root)
    assert (result.verdict, result.exit_code) == (verdict.VERDICT_HALTED, verdict.EXIT_HALTED)
    assert result.cause.startswith(f"the operator stop file {stop_at} is present,")
    assert result.remedy.endswith(f"rm -f {stop_at}")


@pytest.mark.parametrize(
    "cfg, env",
    [
        ("", {}),
        ("[wake]\nstop_file = /srv/stop  # moved\n", {}),
        ("[wake]\nstop_file =\n", {}),
        ("", {"STOP_FILE": "/srv/env-stop"}),
        ("[wake]\nstop_file = /srv/stop\n", {"STOP_FILE": "/srv/stop", "STOP_FILE_SOURCE": "key"}),
        ("", {"STOP_FILE": "/srv/stale", "STOP_FILE_SOURCE": "default"}),
    ],
)
def test_the_stop_file_resolves_as_the_shell_resolves_it(tmp_path, monkeypatch, unset_stop_file_env, cfg, env):
    root = tmp_path / "root"
    cases.write(root / "kanban.cfg", cfg)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    script = (
        f'source "{_LIB_DIR}/config_loader.sh"; '
        'printf "%s\n%s" "$(config_wake_stop_file "$1")" "$(config_wake_stop_file_source "$1")"'
    )
    shell_env = build_scrubbed_env(home_dir=root, extra_env={"KANBAN_ROOT": str(root), **env})
    path, source = _bash(script, str(root / "kanban.cfg"), env=shell_env).split("\n", 1)
    assert verdict._wake_stop_file(str(root)) == (path, source)


def _with_project_cfg(root: pathlib.Path, text: str) -> pathlib.Path:
    cases.write(root / "projects" / "alpha" / "project.cfg", text)
    return root


@pytest.mark.parametrize(
    "project_cfg, held, cause, remedy",
    [
        (
            "[project]\ndev_tree_path =\ngit_repo_url =\n",
            True,
            "{cfg} sets no dev_tree_path, so no wake runs its tasks",
            "${{EDITOR:-vi}} {cfg} -- the next firing runs the project",
        ),
        (
            "[project]\ndev_tree_path = {root}/gone\ngit_repo_url = git@example.com:alpha.git\n",
            True,
            "the dev tree {root}/gone is not a directory, so no wake runs its tasks",
            "git clone git@example.com:alpha.git {root}/gone -- the next firing runs the project",
        ),
        ("[project]\ndev_tree_path = {root}\n", False, "", ""),
        ("[project]\nworkflow_type = document\ndev_tree_path =\n", False, "", ""),
        ("[project]\nname = alpha\n", False, "", ""),
    ],
    ids=["blank", "not-a-directory", "present", "no-git-workflow", "key-absent"],
)
def test_a_project_the_wake_skips_for_a_missing_dev_tree_is_held(
    tmp_path, unset_stop_file_env, project_cfg, held, cause, remedy
):
    root = _queued_root(tmp_path / "root")
    cases.write(root / "workflows" / "document" / "workflow.cfg", "[capabilities]\ngit_mode = none\n")
    _with_project_cfg(root, project_cfg.format(root=root))
    cfg = root / "projects" / "alpha" / "project.cfg"

    result = verdict.resolve_project_verdict(root, "alpha", now=cases.NOW)

    if not held:
        assert result.verdict == verdict.VERDICT_IDLE, result.line
        return
    assert (result.verdict, result.exit_code) == (verdict.VERDICT_HALTED, verdict.EXIT_HALTED)
    assert result.cause == "the project is held for a missing dev tree: " + cause.format(cfg=cfg, root=root)
    assert result.remedy.endswith(remedy.format(cfg=cfg, root=root)), result.remedy


def test_why_names_a_project_held_for_a_missing_dev_tree(tmp_path, monkeypatch, unset_stop_file_env):
    rest_board = _with_project_cfg(_queued_root(tmp_path / "rest-board"), "[project]\ndev_tree_path =\n")
    cli_board = _with_project_cfg(_queued_root(tmp_path / "cli-board"), "[project]\ndev_tree_path =\n")
    (tmp_path / "scratch").mkdir()
    monkeypatch.setenv("PGAI_AGENT_KANBAN_ROOT_PATH", str(rest_board))
    monkeypatch.delenv("PGAI_PROJECT_NAME", raising=False)

    result = assert_route_cli_parity(
        "why",
        build_api_client(rest_board),
        params={"project": "alpha"},
        cli_args=["--project", "alpha"],
        env=_env(tmp_path, cli_board),
        scratch_dir=tmp_path / "scratch",
    )

    assert result.cli.completed.returncode == verdict.EXIT_HALTED, result.cli.completed.stderr
    assert result.cli.completed.stdout.startswith("alpha: HALTED — the project is held for a missing dev tree: ")


def test_the_old_stop_file_place_counts_only_while_the_default_stands(tmp_path, monkeypatch, unset_stop_file_env):
    root = _queued_root(tmp_path / "root")
    old = cases.write(tmp_path / "temp-root" / "wakeup" / "stop", "")

    result = verdict.resolve_project_verdict(root, "alpha", now=cases.NOW)

    assert result.verdict == verdict.VERDICT_HALTED
    assert result.cause.startswith(f"the operator stop file {old} is present (old location; move it to {root}/STOP)")
    assert result.remedy.endswith(f"rm -f {old}")
    cases.write(root / "kanban.cfg", f"[wake]\nstop_file = {root}/custom-stop\n")
    assert verdict.resolve_project_verdict(root, "alpha", now=cases.NOW).verdict == verdict.VERDICT_IDLE


def test_a_project_halt_and_the_stop_file_together_name_both(tmp_path, unset_stop_file_env):
    root = _queued_root(tmp_path / "root")
    cases.write(root / "STOP", "")
    cases.write(root / "projects" / "alpha" / "HALT", "# ship-policy\n")

    result = verdict.resolve_project_verdict(root, "alpha", now=cases.NOW)

    assert result.cause.startswith(f"{root}/projects/alpha/HALT is present (ship-policy); and the operator stop file")
    assert f"run: {root}/scripts/unhalt.sh --project alpha; and for the stop file, " in result.remedy
    assert result.remedy.endswith(f"rm -f {root}/STOP")


def _pause(root: pathlib.Path, provider: str, now: int, seconds: int):
    """Record a usage-limit pause for *provider* at epoch *now* lasting *seconds*; its marker path."""
    at = datetime.datetime.fromtimestamp(now, datetime.UTC)
    limit = provider_pause.UsageLimit("Claude usage limit reached", at + datetime.timedelta(seconds=seconds), "stated")
    path, fields = provider_pause.record(root, provider, limit, at)
    return path, fields["resumes_at"]


def test_a_provider_pause_halts_queued_work_in_why_and_the_route(tmp_path, monkeypatch, unset_stop_file_env):
    import time

    boards = [_queued_root(tmp_path / name) for name in ("rest-board", "cli-board")]
    for board in boards:
        _marker, resumes_at = _pause(board, "claude", int(time.time()), 3600)
    rest_board, cli_board = boards
    (tmp_path / "scratch").mkdir()
    monkeypatch.setenv("PGAI_AGENT_KANBAN_ROOT_PATH", str(rest_board))
    monkeypatch.delenv("PGAI_PROJECT_NAME", raising=False)
    monkeypatch.delenv(verdict.NOW_EPOCH_ENV, raising=False)

    result = assert_route_cli_parity(
        "why",
        build_api_client(rest_board),
        params={"project": "alpha"},
        cli_args=["--project", "alpha"],
        env=_env(tmp_path, cli_board),
        scratch_dir=tmp_path / "scratch",
    )

    (entry,) = result.response.json()["verdicts"]
    assert (entry["verdict"], entry["exit_code"]) == (verdict.VERDICT_HALTED, verdict.EXIT_HALTED)
    assert result.cli.completed.returncode == verdict.EXIT_HALTED, result.cli.completed.stderr
    line = result.cli.completed.stdout
    assert line == entry["line"].replace(str(rest_board), str(cli_board)) + "\n"
    assert line.startswith(f"alpha: HALTED — provider claude is paused at its usage limit until {resumes_at} (")
    assert f"dispatch resumes by itself at {resumes_at}" in line
    assert line.rstrip("\n").endswith(f"rm -f {cli_board}/provider-pause/claude.pause")


def test_a_provider_pause_counts_only_for_the_active_provider_while_in_force(tmp_path, unset_stop_file_env):
    root = _queued_root(tmp_path / "root")
    marker, _resumes_at = _pause(root, "codex", cases.NOW, 3600)
    assert verdict.resolve_project_verdict(root, "alpha", now=cases.NOW).verdict == verdict.VERDICT_IDLE

    cases.write(root / "kanban.cfg", "[providers]\nactive = codex\n")
    paused = verdict.resolve_project_verdict(root, "alpha", now=cases.NOW)
    assert (paused.verdict, paused.exit_code) == (verdict.VERDICT_HALTED, verdict.EXIT_HALTED)
    assert paused.cause.startswith("provider codex is paused at its usage limit until ")

    ended = verdict.resolve_project_verdict(root, "alpha", now=cases.NOW + 3600)
    assert ended.verdict == verdict.VERDICT_IDLE
    assert marker.is_file(), "the verdict reads the pause; only the wake's gate removes an ended marker"


def _lingering_root(root: pathlib.Path, reached_at: int, stop_at: int, *, state: str = "DONE") -> pathlib.Path:
    """alpha with a queued task and a *state* task whose session the wake still waits on."""
    _queued_root(root)
    alpha = root / "projects" / "alpha"
    cases.task(alpha, "PM-1", state, reached_at)
    record = f"state={state}\nreached_at={reached_at}\nstop_at={stop_at}\n"
    cases.write(alpha / "tasks" / "PM-1" / verdict.DONE_LINGER_RECORD, record)
    return root


def test_a_lingering_session_is_named_in_why_and_the_route(tmp_path, monkeypatch, unset_stop_file_env):
    reached_at = cases.NOW - 150
    boards = [_lingering_root(tmp_path / name, reached_at, reached_at + 300) for name in ("rest-board", "cli-board")]
    rest_board, cli_board = boards
    (tmp_path / "scratch").mkdir()
    monkeypatch.setenv("PGAI_AGENT_KANBAN_ROOT_PATH", str(rest_board))
    monkeypatch.delenv("PGAI_PROJECT_NAME", raising=False)
    monkeypatch.setenv(verdict.NOW_EPOCH_ENV, str(cases.NOW))
    env = {**_env(tmp_path, cli_board), verdict.NOW_EPOCH_ENV: str(cases.NOW)}

    result = assert_route_cli_parity(
        "why",
        build_api_client(rest_board),
        params={"project": "alpha"},
        cli_args=["--project", "alpha"],
        env=env,
        scratch_dir=tmp_path / "scratch",
    )

    (entry,) = result.response.json()["verdicts"]
    assert (entry["verdict"], entry["exit_code"]) == (verdict.VERDICT_RUNNING, verdict.EXIT_RUNNING)
    assert (entry["task_id"], entry["task_state"], entry["minutes_in_state"]) == ("PM-1", "DONE", 2)
    assert result.cli.completed.returncode == verdict.EXIT_RUNNING, result.cli.completed.stderr
    line = result.cli.completed.stdout
    assert line == entry["line"] + "\n"
    assert line.startswith("alpha: RUNNING — task PM-1 is DONE but its agent session is still running; ")
    assert "the task reached DONE 2m ago" in line and "holds the lane" in line
    stop_text = datetime.datetime.fromtimestamp(reached_at + 300, datetime.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    assert f"the wake stops that session at {stop_text} (in 150s)" in line


@pytest.mark.parametrize(
    ("record", "state", "expected"),
    [
        pytest.param("state=WONT-DO\nreached_at={r}\nstop_at={s}\n", "WONT-DO", "running", id="wont-do"),
        pytest.param(" reached_at = {r} \n stop_at = {s} \n", "DONE", "running", id="blanks-around-fields"),
        pytest.param("state=DONE\nreached_at={r}\nstop_at=soon\n", "DONE", "idle", id="malformed-stop"),
        pytest.param("state=DONE\nreached_at={r}\nstop_at={s}\n", "BACKLOG", "idle", id="task-not-terminal"),
    ],
)
def test_a_linger_record_counts_only_well_formed_on_a_terminal_task(tmp_path, record, state, expected):
    root = _queued_root(tmp_path / "root")
    alpha = root / "projects" / "alpha"
    cases.task(alpha, "PM-1", state, cases.NOW - 60)
    reached, stop = cases.NOW - 60, cases.NOW + 60
    cases.write(alpha / "tasks" / "PM-1" / verdict.DONE_LINGER_RECORD, record.format(r=reached, s=stop))

    result = verdict.resolve_project_verdict(root, "alpha", now=cases.NOW)

    if expected == "running":
        assert (result.verdict, result.task_id, result.task_state) == (verdict.VERDICT_RUNNING, "PM-1", state)
    else:
        assert result.verdict == verdict.VERDICT_IDLE, result.line


def test_a_linger_past_its_stop_is_named_until_the_slack_ends(tmp_path):
    reached_at = cases.NOW - 600
    root = _lingering_root(tmp_path / "root", reached_at, cases.NOW - 30)

    overdue = verdict.resolve_project_verdict(root, "alpha", now=cases.NOW)
    assert (overdue.verdict, overdue.minutes_in_state) == (verdict.VERDICT_RUNNING, 10)
    assert "the wake is stopping that session now (due at " in overdue.remedy and ", 30s ago)" in overdue.remedy

    left_behind = cases.NOW - 30 + verdict.DONE_LINGER_RECORD_SLACK_SECONDS + 1
    assert verdict.resolve_project_verdict(root, "alpha", now=left_behind).verdict == verdict.VERDICT_IDLE


def test_a_working_task_outranks_a_lingering_session(tmp_path):
    root = _lingering_root(tmp_path / "root", cases.NOW - 60, cases.NOW + 60)
    cases.task(root / "projects" / "alpha", "CODER-2", "WORKING", cases.NOW - 30)

    result = verdict.resolve_project_verdict(root, "alpha", now=cases.NOW)

    assert (result.verdict, result.task_id, result.task_state) == (verdict.VERDICT_RUNNING, "CODER-2", "WORKING")


#: The [wake] budget overrides the stale-lock threshold reads before kanban.cfg;
#: an in-process resolve must not inherit a caller's values for them.
_WAKE_BUDGET_NAMES = ("MAX_RUNTIME_SECONDS", "MAX_TASK_SECONDS", "KILL_GRACE_SECONDS")


@pytest.fixture
def default_stale_threshold(monkeypatch):
    """Resolve the stale-lock threshold from its defaults, whatever the caller's environment holds."""
    for name in _WAKE_BUDGET_NAMES:
        monkeypatch.delenv(name, raising=False)


def _stuck_lock_root(tmp_path: pathlib.Path, root_name: str, holder_pid: str, record_text=None) -> pathlib.Path:
    """A board whose one project has queued work beside an aged-out lock held by *holder_pid*."""
    root = tmp_path / root_name
    cases.projects_cfg(root, [("alpha", 1, True)])
    alpha = cases.project(root, "alpha")
    cases.task(alpha, "PM-20260101-050-queued", "BACKLOG", cases.NOW - 9000)
    if record_text is None:
        record_text = cases.record("wake-coder", holder_pid, "wake-chain:alpha", "none", cases.stamp(cases.NOW - 40000))
    cases.lock(root, "repo-wake-alpha", record_text, cases.NOW - 30000)
    return root


@pytest.mark.parametrize("root_name", ["root", "kanban root"])
@pytest.mark.parametrize("holder", ["dead", "live"])
def test_a_stuck_lock_remedy_names_the_installed_scripts_quoted(tmp_path, default_stale_threshold, root_name, holder):
    pid = cases.DEAD_PID if holder == "dead" else str(os.getpid())
    root = _stuck_lock_root(tmp_path, root_name, pid)

    result = verdict.resolve_project_verdict(root, "alpha", now=cases.NOW)

    assert result.verdict == verdict.VERDICT_STUCK_LOCK
    assert "team/" not in result.remedy and result.line.endswith(result.remedy)
    release, rest = result.remedy.split("release it: ", 1)[1].split(" (", 1)
    why_details = rest.split(" lists every lock's full provenance", 1)[0]
    force = ["--force"] if holder == "live" else []
    assert shlex.split(release) == [f"{root}/scripts/release-locks.sh", "--release", "repo-wake-alpha", *force]
    assert shlex.split(why_details) == [f"{root}/scripts/why.sh", "--project", "alpha", "--details"]
    if " " in root_name:
        assert release.startswith(f"'{root}/scripts/release-locks.sh'")
        assert why_details.startswith(f"'{root}/scripts/why.sh'")


def test_a_lock_with_no_provenance_cites_the_installed_lock_library(tmp_path, default_stale_threshold):
    root = _stuck_lock_root(tmp_path, "kanban root", cases.DEAD_PID, record_text="")

    result = verdict.resolve_project_verdict(root, "alpha", now=cases.NOW)

    assert result.verdict == verdict.VERDICT_STUCK_LOCK
    assert "team/" not in result.cause
    assert f"({root}/scripts/lib/lock_provenance.sh, 'Truncate-free release')" in result.cause
    release = result.remedy.split("release it: ", 1)[1].split(" (", 1)[0]
    assert shlex.split(release) == [f"{root}/scripts/release-locks.sh", "--release", "repo-wake-alpha"]


def test_the_details_lock_violation_names_the_installed_release_script(tmp_path, default_stale_threshold):
    root = _stuck_lock_root(tmp_path, "kanban root", cases.DEAD_PID, record_text="")

    report = verdict.resolve_verdicts(root, ["alpha"], details=True, now=cases.NOW)
    text = verdict._render_locks_text(report.details)

    (violation,) = [line for line in text.splitlines() if "VIOLATION" in line]
    assert "team/" not in violation
    assert f'({root}/scripts/lib/lock_provenance.sh, "Truncate-free release")' in violation
    command = violation.split(" -- run ", 1)[1].rsplit(" to inspect or clear it.", 1)[0]
    assert shlex.split(command) == [f"{root}/scripts/release-locks.sh"]
    assert command == f"'{root}/scripts/release-locks.sh'"


@pytest.mark.parametrize("state", ["BLOCKED", "WORKING"])
def test_blocked_and_stalled_remedies_cite_the_installed_sop_core(tmp_path, state):
    root = tmp_path / "kanban root"
    cases.projects_cfg(root, [("alpha", 1, True)])
    alpha = cases.project(root, "alpha")
    cases.task(alpha, "CODER-1", state, cases.NOW - 3 * 3600)

    result = verdict.resolve_project_verdict(root, "alpha", now=cases.NOW)

    assert result.exit_code in (verdict.EXIT_BLOCKED, verdict.EXIT_RUNNING_STALLED)
    assert "team/SOP-core.md" not in result.remedy
    assert f"({root}/SOP-core.md, 'Standard Task States'" in result.remedy


def _requeue_argv(remedy: str) -> list[str]:
    """The command a BLOCKED remedy prints, split as the shell splits it."""
    return shlex.split(remedy.split("return the task to BACKLOG: ", 1)[1].split(" — ", 1)[0])


@pytest.mark.parametrize("root_name", ["root", "kanban root"])
def test_a_blocked_remedy_is_the_task_status_command_that_requeues_the_task(tmp_path, root_name):
    root = tmp_path / root_name
    cases.projects_cfg(root, [("alpha", 1, True)])
    cases.task(cases.project(root, "alpha"), "CODER-1", "BLOCKED", cases.NOW)

    result = verdict.resolve_project_verdict(root, "alpha", now=cases.NOW)

    assert result.verdict == verdict.VERDICT_BLOCKED and result.line.endswith(result.remedy)
    assert _requeue_argv(result.remedy) == [
        f"{root}/scripts/task-status.sh",
        *("--project", "alpha", "--key", "CODER-1", "--state", "BACKLOG", "--needs-human", "no"),
    ]
    assert "OVERWATCH's block triage may also requeue a block it classifies as recoverable" in result.remedy
    assert "only by HUMAN" not in result.line and "a human" not in result.remedy


def test_the_printed_requeue_command_returns_the_blocked_task_to_backlog(tmp_path):
    root = tmp_path / "root"
    cases.projects_cfg(root, [("alpha", 1, True)])
    alpha = cases.project(root, "alpha")
    status = "# Status\n\n## State\nBLOCKED\n\n## Summary\nfixture\n\n## Blockers\nx\n\n## Needs Human\nyes\n"
    cases.task(alpha, "CODER-1", "BLOCKED", cases.NOW, body=status)
    argv = _requeue_argv(verdict.resolve_project_verdict(root, "alpha", now=cases.NOW).remedy)

    run = subprocess.run(
        ["bash", str(_TEAM_DIR / "scripts" / "task-status.sh"), *argv[1:]],
        env=_env(tmp_path, root),
        capture_output=True,
        text=True,
        timeout=60,
    )

    assert run.returncode == 0, run.stdout + run.stderr
    assert verdict.task_state(alpha / "tasks" / "CODER-1" / "status.md") == "BACKLOG"
    assert verdict.resolve_project_verdict(root, "alpha", now=cases.NOW).verdict == verdict.VERDICT_IDLE


def _ceiling_root(tmp_path: pathlib.Path, versioning: str, files: dict[str, str]) -> pathlib.Path:
    """Project alpha, last released v0.1.3, no task, *versioning* as its ceilings and *files* in intake."""
    root = tmp_path / "kanban root"
    cases.projects_cfg(root, [("alpha", 1, True)])
    alpha = cases.project(root, "alpha")
    cases.write(alpha / "project.cfg", f"[versioning]\n{versioning}")
    cases.write(
        alpha / "release-state.md",
        "# Release State\n\n## Active RC\nnone\n\n## Last Released\nv0.1.3\n\n"
        "## RC Opened At\nnone\n\n## RC Opened By Task\nnone\n",
    )
    for relative, text in files.items():
        cases.write(alpha / relative, text)
    return root


_OPEN_BUG = "# BUG\n\n**Severity:** high\n\n## Status\nopen\n"


def _ceiling_command(remedy: str) -> list[str]:
    """The set-version-ceiling.sh command a ceiling remedy prints, split as the shell splits it."""
    return shlex.split(remedy.split(": ", 1)[1].split(";", 1)[0].removesuffix("."))


@pytest.mark.parametrize(
    ("versioning", "files", "key", "refused", "flag"),
    [
        ("max_minor = 0\n", {"bugs/BUG-0001-a.md": _OPEN_BUG}, "max_minor=0", "v0.1.4", ["--minor", "1"]),
        ("max_patch = 3\n", {"bugs/BUG-0001-a.md": _OPEN_BUG}, "max_patch=3", "v0.1.4", ["--patch", "4"]),
        ("max_patch = 03\n", {"bugs/BUG-0001-a.md": _OPEN_BUG}, "max_patch=3", "v0.1.4", ["--patch", "4"]),
        (
            "max_minor = none\n",
            {"requirements/v1.2.0-big.md": "# R\n\n## Target Version\nv1.2.0\n"},
            "max_major=0",
            "v1.2.0",
            ["--major", "1"],
        ),
        (
            "max_minor = 0\n",
            {"requirements/v0.2.0-auto.md": "# R\n\n## Target Version\nauto\n"},
            "max_minor=0",
            "v0.1.4",
            ["--minor", "1"],
        ),
    ],
    ids=["bug-next-patch", "bug-patch-ceiling", "bug-leading-zero-ceiling", "explicit-requirement", "auto-requirement"],
)
def test_intake_a_ceiling_holds_names_the_ceiling_and_the_command_that_raises_it(
    tmp_path, versioning, files, key, refused, flag
):
    root = _ceiling_root(tmp_path, versioning, files)
    (held,) = files

    result = verdict.resolve_project_verdict(root, "alpha", now=cases.NOW)

    assert result.verdict == verdict.VERDICT_IDLE and result.exit_code == verdict.EXIT_IDLE
    assert f"{held} is waiting in intake but held by the version ceiling {key} in " in result.cause
    assert f"discovery refuses {refused}," in result.cause and "next PM wake" not in result.line
    assert _ceiling_command(result.remedy) == [
        f"{root}/scripts/set-version-ceiling.sh",
        "--project",
        "alpha",
        *flag,
    ]
    entry = verdict.verdicts_json(verdict.resolve_verdicts(root, ["alpha"], now=cases.NOW))["verdicts"][0]
    assert (entry["cause"], entry["remedy"], entry["line"]) == (result.cause, result.remedy, result.line)


@pytest.mark.parametrize("versioning", ["max_minor = 0\n", "max_patch = 3\n"], ids=["max-minor", "max-patch"])
def test_the_printed_ceiling_command_admits_the_held_bug(tmp_path, versioning):
    root = _ceiling_root(tmp_path, versioning, {"bugs/BUG-0001-a.md": _OPEN_BUG})
    argv = _ceiling_command(verdict.resolve_project_verdict(root, "alpha", now=cases.NOW).remedy)

    run = subprocess.run(
        ["bash", str(_TEAM_DIR / "scripts" / "set-version-ceiling.sh"), *argv[1:]],
        env=_env(tmp_path, root),
        capture_output=True,
        text=True,
        timeout=60,
    )

    assert run.returncode == 0, run.stdout + run.stderr
    after = verdict.resolve_project_verdict(root, "alpha", now=cases.NOW)
    assert "held by the version ceiling" not in after.line
    assert after.remedy == "none needed — the next PM wake picks it up."


def test_a_reached_patch_ceiling_remedy_is_only_the_command_that_raises_it(tmp_path):
    root = _ceiling_root(tmp_path, "max_patch = 3\n", {"bugs/BUG-0001-a.md": _OPEN_BUG})
    cfg = f"{root}/projects/alpha/project.cfg"

    result = verdict.resolve_project_verdict(root, "alpha", now=cases.NOW)

    assert result.cause == (
        "no task exists yet, but bugs/BUG-0001-a.md is waiting in intake but held by the version ceiling "
        f"max_patch=3 in {cfg}: discovery refuses v0.1.4, the version it would give it, so no PM wake picks "
        "it up while that ceiling stands"
    )
    command = installed_script_command(root, "set-version-ceiling.sh", "--project", "alpha", "--patch", "4")
    assert result.remedy == f"raise max_patch to admit v0.1.4: {command}."


def test_an_unreadable_ceiling_holds_every_intake_file(tmp_path):
    root = _ceiling_root(
        tmp_path,
        "max_minor = O\n",
        {"bugs/BUG-0001-a.md": _OPEN_BUG, "requirements/v0.1.9-r.md": "# R\n\n## Target Version\nv0.1.9\n"},
    )

    result = verdict.resolve_project_verdict(root, "alpha", now=cases.NOW)

    assert "2 files (1 in bugs/, 1 in requirements/) are waiting in intake but held: version ceiling unreadable:" in (
        result.cause
    )
    assert "max_minor = 'O'" in result.cause
    assert result.remedy.startswith("correct the ceiling line it names; and this prints the ceiling lines: grep ")


def test_a_ceiling_holds_only_what_it_refuses_and_the_rest_waits_for_the_next_pm_wake(tmp_path):
    root = _ceiling_root(
        tmp_path,
        "max_patch = 3\n",
        {"bugs/BUG-0001-a.md": _OPEN_BUG, "requirements/v0.2.0-r.md": "# R\n\n## Target Version\nv0.2.0\n"},
    )

    result = verdict.resolve_project_verdict(root, "alpha", now=cases.NOW)

    assert result.cause.startswith(
        "no task exists yet, but requirements/v0.2.0-r.md is waiting in intake; and bugs/BUG-0001-a.md is waiting "
        "in intake but held by the version ceiling max_patch=3"
    )
    assert result.remedy.endswith("; and the next PM wake picks it up.")


def test_a_requirements_file_asking_for_two_versions_is_named_with_both_and_the_rename(tmp_path):
    root = _ceiling_root(
        tmp_path,
        "",
        {"requirements/v0.3.0-big.md": "# R\n\n## Target Version\nv0.4.0\n", "bugs/BUG-0001-a.md": _OPEN_BUG},
    )
    requirements = root / "projects" / "alpha" / "requirements"

    result = verdict.resolve_project_verdict(root, "alpha", now=cases.NOW)

    assert result.verdict == verdict.VERDICT_IDLE
    assert result.cause == (
        "no task exists yet, but bugs/BUG-0001-a.md is waiting in intake; and requirements/v0.3.0-big.md is "
        "waiting in intake but asks for two versions: its ## Target Version is v0.4.0 and its file name carries "
        "v0.3.0, so discovery refuses it (requirements.target_version_mismatch) and no PM wake picks it up"
    )
    rename = shlex.join(["mv", str(requirements / "v0.3.0-big.md"), str(requirements / "v0.4.0-big.md")])
    assert result.remedy == (
        f"set ## Target Version in requirements/v0.3.0-big.md to v0.3.0, or rename it to the version it names: "
        f"{rename}; and the next PM wake picks it up."
    )

    run = subprocess.run(["bash", "-c", rename], capture_output=True, text=True, timeout=60)

    assert run.returncode == 0, run.stderr
    after = verdict.resolve_project_verdict(root, "alpha", now=cases.NOW)
    assert "asks for two versions" not in after.line
    assert after.remedy == "none needed — the next PM wake picks them up."


def test_a_requirement_at_or_below_the_last_release_is_named_held_with_the_rename_that_files_it_again(tmp_path):
    root = _ceiling_root(tmp_path, "", {"requirements/v0.0.5-old.md": "# R\n\n## Status\nopen\n"})
    requirements = root / "projects" / "alpha" / "requirements"

    result = verdict.resolve_project_verdict(root, "alpha", now=cases.NOW)

    assert result.verdict == verdict.VERDICT_IDLE
    assert result.cause == (
        "no task exists yet, but requirements/v0.0.5-old.md is waiting in intake but held: its version v0.0.5 is "
        "at or below the last release v0.1.3, so discovery skips it and no PM wake picks it up"
    )
    rename = shlex.join(["mv", str(requirements / "v0.0.5-old.md"), str(requirements / "v0.1.4-old.md")])
    assert result.remedy == f"file requirements/v0.0.5-old.md again under a version above v0.1.3: rename it: {rename}."
    assert "next PM wake picks" not in result.line
    entry = verdict.verdicts_json(verdict.resolve_verdicts(root, ["alpha"], now=cases.NOW))["verdicts"][0]
    assert (entry["cause"], entry["remedy"], entry["line"]) == (result.cause, result.remedy, result.line)

    run = subprocess.run(["bash", "-c", rename], capture_output=True, text=True, timeout=60)

    assert run.returncode == 0, run.stderr
    after = verdict.resolve_project_verdict(root, "alpha", now=cases.NOW)
    assert after.cause == "no task exists yet, but requirements/v0.1.4-old.md is waiting in intake"
    assert after.remedy == "none needed — the next PM wake picks it up."


def test_a_stale_requirement_naming_its_version_is_told_to_change_it_too(tmp_path):
    root = _ceiling_root(
        tmp_path,
        "",
        {
            "requirements/v0.1.3-done.md": "# R\n\n## Target Version\nv0.1.3\n",
            "requirements/v0.2.0-next.md": "# R\n\n## Target Version\nv0.2.0\n",
        },
    )
    requirements = root / "projects" / "alpha" / "requirements"

    result = verdict.resolve_project_verdict(root, "alpha", now=cases.NOW)

    assert result.cause == (
        "no task exists yet, but requirements/v0.2.0-next.md is waiting in intake; and requirements/v0.1.3-done.md "
        "is waiting in intake but held: its version v0.1.3 is at or below the last release v0.1.3, so discovery "
        "skips it and no PM wake picks it up"
    )
    rename = shlex.join(["mv", str(requirements / "v0.1.3-done.md"), str(requirements / "v0.1.4-done.md")])
    assert result.remedy == (
        "file requirements/v0.1.3-done.md again under a version above v0.1.3: set ## Target Version in "
        f"requirements/v0.1.3-done.md to v0.1.4, then rename it: {rename}; and the next PM wake picks it up."
    )


@pytest.mark.parametrize("versioning", ["max_patch = 4\n", "max_patch = none\nmax_minor = none\n", ""])
def test_intake_within_every_ceiling_reads_as_before(tmp_path, versioning):
    root = _ceiling_root(tmp_path, versioning, {"bugs/BUG-0001-a.md": _OPEN_BUG})

    result = verdict.resolve_project_verdict(root, "alpha", now=cases.NOW)

    assert result.cause == "no task exists yet, but bugs/BUG-0001-a.md is waiting in intake"
    assert result.remedy == "none needed — the next PM wake picks it up."


def test_details_need_exactly_one_project(tmp_path):
    root = _small_root(tmp_path)
    with pytest.raises(ValueError):
        verdict.resolve_verdicts(root, ["alpha", "beta"], details=True)
    with pytest.raises(ValueError):
        verdict.resolve_verdicts(root, [], details=True)


def test_registry_walk_and_minutes_zero_are_reported(tmp_path):
    root = _small_root(tmp_path)
    report = verdict.resolve_verdicts(root, now=cases.NOW)
    assert [e.project for e in report.entries] == ["alpha", "beta"]
    body = verdict.verdicts_json(report)
    assert body["verdicts"][0]["minutes_in_state"] == 0
    assert "task_id" not in body["verdicts"][1] and "minutes_in_state" not in body["verdicts"][1]
    assert report.worst_exit_code == verdict.EXIT_IDLE


def test_missing_directory_is_unresolved_unless_asked_to_resolve(tmp_path):
    root = _small_root(tmp_path)
    cases.projects_cfg(root, [("alpha", 1, True), ("ghost", 2, True)])
    unresolved = verdict.resolve_verdicts(root, ["ghost"])
    assert isinstance(unresolved.entries[0], verdict.UnresolvedProject)
    assert verdict.render_report_blocks(unresolved) == (
        "project=ghost\nerror=project directory not found\n"
        f"cause=ghost is registered but has no directory at {root}/projects/ghost\n"
        "remedy=check the project name against projects.cfg, or restore the missing project "
        "directory if it was deleted in error\n"
    )
    resolved = verdict.resolve_verdicts(root, ["ghost"], unresolved_missing=False)
    assert resolved.entries[0].verdict == verdict.VERDICT_IDLE


def test_the_why_walk_prints_a_missing_project_unresolved_and_exits_one(tmp_path, capsys):
    root = _small_root(tmp_path)
    cases.projects_cfg(root, [("alpha", 1, True), ("ghost", 2, True), ("beta", 3, True)])
    why = ["resolve_verdicts", "--kanban-root", str(root), "--render", "why", "--"]
    assert verdict._cli_main([*why, "alpha", "beta"]) == verdict.EXIT_IDLE
    alpha_line, beta_line = capsys.readouterr().out.splitlines()

    assert verdict._cli_main([*why, "alpha", "ghost", "beta"]) == verdict.EXIT_REFUSED
    out = capsys.readouterr().out.splitlines()
    assert out[0] == alpha_line and out[2] == beta_line
    assert out[1].startswith("ghost: unresolved — project directory not found; ")
    assert f"no directory at {root}/projects/ghost;" in out[1]

    assert verdict._cli_main([*why[:-1], "--details", "--", "ghost"]) == verdict.EXIT_REFUSED
    captured = capsys.readouterr()
    assert captured.out == "" and captured.err.startswith("ghost: unresolved — ")


def test_a_refusing_posture_is_carried_and_never_printed_over(tmp_path):
    root = _small_root(tmp_path)
    cases.write(root / "projects" / "alpha" / "DEFER-LOW-BUGS", "no target\n")
    report = verdict.resolve_verdicts(root, ["alpha"], details=True, now=cases.NOW)
    assert report.details.posture is None
    assert isinstance(report.details.posture_error, defer_posture.DeferPostureError)
    assert report.details.posture_error.error == "defer_posture.campaign_unparseable"
    blocks = verdict.render_report_blocks(report)
    assert "kind=posture" not in blocks and blocks.endswith("none=true\n\n")
    assert set(verdict.verdicts_json(report)) == {"verdicts"}


def test_the_verdicts_route_refuses_a_posture_that_does_not_resolve(tmp_path, monkeypatch):
    root = _small_root(tmp_path)
    cases.write(root / "projects" / "alpha" / "project.cfg", "[release]\ndeferred_bugs = on\n")
    monkeypatch.setenv("PGAI_AGENT_KANBAN_ROOT_PATH", str(root))
    response = cases.api_client(root).get("/verdicts", params={"project": "alpha", "details": "true"})
    assert response.status_code == 500
    assert "defer_posture.invalid_deferred_bugs" in response.json()["detail"]


def test_resolving_reads_without_writing(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    cases._build_details_deferred(root, {"LIVE": str(os.getpid()), "AGO": cases.stamp(cases.NOW)})

    def tree() -> dict:
        return {
            str(p): (hashlib.sha256(p.read_bytes()).hexdigest(), p.stat().st_mtime_ns)
            for p in sorted(root.rglob("*"))
            if p.is_file()
        }

    before = tree()
    for _ in range(2):
        report = verdict.resolve_verdicts(root, ["alpha"], details=True, now=cases.NOW)
        verdict.render_report_blocks(report)
        verdict.verdicts_json(report)
    assert tree() == before


def test_cli_refusals_exit_one_never_a_verdict_code(tmp_path, capsys):
    root = _small_root(tmp_path)
    assert verdict._cli_main(["resolve_verdicts", "--kanban-root", str(root), "--render", "why", "--details"]) == 1
    assert verdict._cli_main(["resolve_verdicts", "--kanban-root", str(root), "--render", "nope"]) == 1
    assert verdict._cli_main(["resolve_verdicts", "--render", "why", "alpha"]) == 1
    assert verdict._cli_main(["other"]) == 1
    capsys.readouterr()
    assert (
        verdict._cli_main(["resolve_verdicts", "--kanban-root", str(root), "--render", "why", "--", "alpha", "beta"])
        == verdict.EXIT_IDLE
    )
    assert capsys.readouterr().out.count("\n") == 2


# ---------------------------------------------------------------------------
# 4. The shell-faithful readers against the shell
# ---------------------------------------------------------------------------


def _bash(script: str, *args: str, env: dict | None = None) -> str:
    run = subprocess.run(
        ["bash", "-c", script, "bash", *args],
        capture_output=True,
        env=env,
        timeout=60,
        check=False,
    )
    return run.stdout.decode("utf-8", "surrogateescape")


_STATE_LINES = [
    "WORKING",
    "  WORKING  ",
    "WORK\tING",
    "DONE's",
    'a "b c" d',
    "a\\ b",
    "x\\",
    'it\'s "q"',
    "-n",
    "-n x",
    "-nE x",
    "-x x",
    "-e a\\\\tb",
    "WORKING\r",
    "a\vb\fc",
    "",
]


@pytest.mark.parametrize("line", _STATE_LINES)
def test_state_normaliser_matches_xargs(line):
    expected = _bash('out="$(printf "%s\\n" "$1" | xargs 2>/dev/null || true)"; printf "%s" "$out"', line)
    assert verdict._xargs_echo(line) == expected


@pytest.mark.parametrize("line", ["a\tb\tc", "\ta\t\tb\tc\td\t", "a\t\tb", "a", "", "a b\tc d\te\tf g"])
def test_tab_fields_match_bash_read(line):
    expected = _bash('IFS=$\'\\t\' read -r a b c <<< "$1"; printf "%s|%s|%s" "$a" "$b" "$c"', line)
    assert "|".join(verdict._read_tab_fields(line, 3)) == expected


def test_task_state_reads_the_first_value_under_the_heading(tmp_path):
    def state(text: str) -> str:
        return verdict.task_state(cases.write(tmp_path / "status.md", text))

    assert state("## State\n\nBLOCKED\n") == "BLOCKED"
    assert state("## Summary\nWORKING\n## State\n  WORKING  \n") == "WORKING"
    assert state("## States\nWORKING\n") == "WORKING"
    assert state("## State\n## Summary\nWORKING\n") == ""
    assert state("## State\nDONE's\n") == ""
    assert verdict.task_state(tmp_path / "missing.md") == ""



@pytest.mark.parametrize(
    ("prerequisite", "where", "state", "met"),
    [
        ("TESTER-20260910-010-verify-1-0-0", "live", "DONE", True),
        ("TESTER-20260910-010-verify-1-0-0", "live", "WONT-DO", True),
        ("TESTER-20260910-010-verify-1-0-0", "live", "WORKING", False),
        ("TESTER-20260910-010-verify-1-0-0", "archive", "DONE", True),
        ("TESTER-20260910-010-verify-1-0-0", "nowhere", "", False),
        ("HUMAN-APPROVE-v0.9.0-001", "live", "WONT-DO", False),
        ("none", "nowhere", "", True),
    ],
)
def test_a_gate_waits_on_a_person_once_its_prerequisites_are_met_as_the_wake_decides(
    tmp_path, prerequisite, where, state, met
):
    alpha = cases.project(tmp_path, "alpha")
    cases.projects_cfg(tmp_path, [("alpha", 1, True)])
    gate = "HUMAN-APPROVE-v1.0.0-001"
    cases.task(alpha, gate, "WAITING")
    cases.write(alpha / "tasks" / gate / "README.md", f"# Gate\n\n## Prerequisites\n- {prerequisite}\n")
    if where == "live":
        cases.task(alpha, prerequisite, state)
    elif where == "archive":
        cases.write(tmp_path / "archive" / "alpha" / "tasks" / prerequisite / "status.md", f"## State\n{state}\n")

    pending = verdict._pending_approval_gate(str(alpha))

    assert (pending is not None) is met
    if met:
        assert (pending.gate, pending.version) == (gate, "v1.0.0")


def _lock_bash(root: pathlib.Path, body: str, *args: str) -> str:
    script = f'source "{_LIB_DIR}/project_paths.sh"; source "{_LIB_DIR}/lock_provenance.sh"; ' + body
    env = build_scrubbed_env(home_dir=root, extra_env={"KANBAN_ROOT": str(root)})
    return _bash(script, *args, env=env)


def test_project_lock_files_match_the_shell_matcher(tmp_path):
    root = tmp_path / "root"
    locks = root / "locks"
    for name in (
        "repo-wake-alpha.lock",
        "overwatch-alpha.lock",
        "x-alpha.lock",
        "repo-wake-alphabet.lock",
        ".hidden-alpha.lock",
        "alpha.lock",
        "repo-wake-beta.lock",
        "notes-alpha.txt",
    ):
        cases.write(locks / name, "")
    (locks / "dir-alpha.lock").mkdir()
    (locks / "dangling-alpha.lock").symlink_to(locks / "nowhere")
    expected = _lock_bash(root, 'pgai_lock_files_for_project "$1"', "alpha").splitlines()
    assert ops_locks.project_lock_files(str(locks), "alpha") == expected
    assert ops_locks.project_lock_files(str(root / "absent"), "alpha") == []


def test_project_lock_files_match_the_shell_matcher_in_the_projects_own_lock_folder(tmp_path):
    root = tmp_path / "root"
    locks = root / "locks"
    cases.write(locks / "repo-wake-alpha.lock", "")
    # Every *.lock in the project's own lock folder is the project's, listed after locks/.
    own = ops_locks.project_locks_dir(root, "alpha")
    for name in ("operator-inbox-alpha.lock", "a.lock", ".hidden.lock", "notes.txt"):
        cases.write(own / name, "")
    (own / "dangling.lock").symlink_to(own / "nowhere")
    cases.write(ops_locks.project_locks_dir(root, "beta") / "operator-inbox-beta.lock", "")
    expected = _lock_bash(root, 'pgai_lock_files_for_project "$1"', "alpha").splitlines()
    assert ops_locks.project_lock_files(str(locks), "alpha") == expected
    assert expected == [f"{locks}/repo-wake-alpha.lock", f"{own}/a.lock", f"{own}/operator-inbox-alpha.lock"]
    # With no locks/ folder at all, the project's own folder is still listed.
    (locks / "repo-wake-alpha.lock").unlink()
    locks.rmdir()
    expected = _lock_bash(root, 'pgai_lock_files_for_project "$1"', "alpha").splitlines()
    assert ops_locks.project_lock_files(str(locks), "alpha") == expected
    assert expected == [f"{own}/a.lock", f"{own}/operator-inbox-alpha.lock"]


def test_project_lock_files_match_the_shell_matcher_for_hyphenated_projects(tmp_path):
    root = tmp_path / "root"
    locks = root / "locks"
    for name in ("beta", "alpha-beta", "x", "coder-x"):
        (root / "projects" / name).mkdir(parents=True)
    for name in (
        "repo-wake-beta.lock",
        "repo-wake-alpha-beta.lock",
        "overwatch-alpha-beta.lock",
        "overwatch-runaway-beta.lock",
        "wake-batch-coder-alpha-beta.lock",
        "wake-batch-coder-beta.lock",
        "wake-batch-coder-x.lock",
        "x-beta.lock",
    ):
        cases.write(locks / name, "")
    cases.write(locks / "wake-batch-coder-x.record", "holder=wake-batch\npid=1\nop=wake-batch:coder:x\ntask=none\n")
    for project in ("beta", "alpha-beta", "x", "coder-x"):
        expected = _lock_bash(root, 'pgai_lock_files_for_project "$1"', project).splitlines()
        assert ops_locks.project_lock_files(str(locks), project) == expected, project
    assert [pathlib.Path(p).name for p in ops_locks.project_lock_files(str(locks), "beta")] == [
        "overwatch-runaway-beta.lock",
        "repo-wake-beta.lock",
        "wake-batch-coder-beta.lock",
        "x-beta.lock",
    ]


@pytest.mark.parametrize(
    "files, env",
    [
        ({}, {}),
        ({"projects/alpha/project.cfg": "[locks]\nstale_lock_reap_after_wake_periods = 400  # long\n"}, {}),
        ({"projects/alpha/PROJECT.cfg": "stale_lock_reap_after_wake_periods='300'\n"}, {}),
        (
            {
                "projects/alpha/project.cfg": "[locks]\nstale_lock_reap_after_wake_periods = 0\n",
                "kanban.cfg": "[locks]\nstale_lock_reap_after_wake_periods = 500\n",
            },
            {},
        ),
        ({"kanban.cfg": "[locks]\nstale_lock_reap_after_wake_periods = 500\n[wake]\nmax_task_seconds = 60\n"}, {}),
        ({}, {"MAX_RUNTIME_SECONDS": "10", "MAX_TASK_SECONDS": "20", "KILL_GRACE_SECONDS": "5"}),
    ],
)
def test_stale_threshold_and_derivation_match_the_shell(tmp_path, monkeypatch, files, env):
    root = tmp_path / "root"
    (root / "projects" / "alpha").mkdir(parents=True)
    for rel, text in files.items():
        cases.write(root / rel, text)
    for name in ("MAX_RUNTIME_SECONDS", "MAX_TASK_SECONDS", "KILL_GRACE_SECONDS"):
        monkeypatch.delenv(name, raising=False)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    script = (
        f'source "{_LIB_DIR}/project_paths.sh"; source "{_LIB_DIR}/lock_provenance.sh"; '
        'printf "%s\\n%s" "$(pgai_lock_stale_age_threshold_seconds "$1")" '
        '"$(pgai_lock_stale_age_threshold_derivation "$1")"'
    )
    shell_env = build_scrubbed_env(home_dir=root, extra_env={"KANBAN_ROOT": str(root), **env})
    seconds, derivation = _bash(script, "alpha", env=shell_env).split("\n", 1)
    threshold = ops_locks.project_stale_age_threshold(OpsContext(kanban_root=root), "alpha")
    assert (str(threshold.seconds), threshold.derivation) == (seconds, derivation)


@pytest.mark.parametrize(
    "seconds, text", [(-5, "0s"), (59, "59s"), (60, "1m 0s"), (3599, "59m 59s"), (3600, "1h 0m"), (90061, "25h 1m")]
)
def test_age_format(seconds, text):
    assert ops_locks.format_age_seconds(seconds) == text
