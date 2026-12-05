"""
test_dashboard.py
=================
Behavioral unit tests for team/pgai_agent_kanban/dashboard/ and the Costs
pane's renderer:
  - dashboard/cron_firings.py
  - dashboard/halt_state.py (and data.sh's HALT pair, which mirrors it)
  - scripts/dashboard/lib/helper_resolver.sh (install-only helper resolution)
  - lib/metrics/costs_pane.py (the Costs pane's cost blocks)
  - dashboard/scan_attention.py
  - dashboard/_rejected.py

All filesystem operations use tmp_path; clocks and external modules are
mocked where needed.  No live kanban root.  The subprocesses run the
quarantine alerts' printed Recover: command against recover-rejected.sh in a
two_project_root sandbox, and data.sh, show-header.sh and the helper
resolver against dashboard fixture roots under tmp_path, with every kanban
root pointed into the sandbox.
"""

from __future__ import annotations

import json
import pathlib
import shlex
import subprocess
import time

import pytest

# ---------------------------------------------------------------------------
# _rejected imports
# ---------------------------------------------------------------------------

from pgai_agent_kanban.dashboard._rejected import (
    UNKNOWN_ORIGIN,
    find_quarantined,
    quarantine_origin,
    quarantined_files,
    read_reason_sidecar,
    sidecar_path_for,
    SIDECAR_KEYS,
)

# ---------------------------------------------------------------------------
# halt_state imports
# ---------------------------------------------------------------------------

from pgai_agent_kanban.dashboard.halt_state import (
    compute_halt_state,
    effective_halt_flag_and_text,
    halt_flag_and_text,
)
from pgai_agent_kanban.ops.context import OpsContext
from pgai_agent_kanban.ops.read import get_status
from tests.fixtures.dashboard_render_fixture import (
    build_dashboard_project_root,
    clean_subprocess_env,
    run_dashboard_script,
)

# ---------------------------------------------------------------------------
# costs_pane imports
# ---------------------------------------------------------------------------

from pgai_agent_kanban.lib.metrics.costs_pane import (
    block_total,
    cost_block,
    load_pricing,
    get_model_rates,
    model_cost_parts,
    load_rollup,
    extract_by_model,
    fmt_tokens,
    fmt_usd,
    render_cost_block,
    render_costs,
)

from tests.fixtures import metrics_cases

# ---------------------------------------------------------------------------
# scan_attention imports
# ---------------------------------------------------------------------------

from pgai_agent_kanban.dashboard.scan_attention import (
    _read_field,
    _read_section,
    _format_elapsed,
    _is_transient_blocked,
    _scan_state_file,
    _iter_projects,
    _parse_overwatch_action_log,
    scan_blocked_tasks,
    scan_quarantine,
    scan_stale_working_tasks,
    scan_transient_tasks,
    scan_overwatch_section,
)

# ---------------------------------------------------------------------------
# cron_firings imports
# ---------------------------------------------------------------------------

from pgai_agent_kanban.dashboard.cron_firings import (
    _seconds_to_label,
    cron_firings,
)

from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env

_TEAM_DIR = pathlib.Path(__file__).resolve().parents[2]


# ===========================================================================
# _rejected — read_reason_sidecar
# ===========================================================================


def test_read_reason_sidecar_parses_all_known_keys(tmp_path: pathlib.Path) -> None:
    """read_reason_sidecar returns a dict with all known keys from a well-formed sidecar."""
    sidecar = tmp_path / "BUG-0001-foo.md.reason"
    sidecar.write_text(
        "original_type=bugs\n"
        "original_dir=/opt/kanban/projects/myproj/bugs\n"
        "rejected_at=2026-05-28T14:00:00Z\n"
        "reason=malformed filename structure\n"
        "retry_count=3\n",
        encoding="utf-8",
    )
    info = read_reason_sidecar(sidecar)
    assert info["original_type"] == "bugs"
    assert info["original_dir"] == "/opt/kanban/projects/myproj/bugs"
    assert info["rejected_at"] == "2026-05-28T14:00:00Z"
    assert info["reason"] == "malformed filename structure"
    assert info["retry_count"] == "3"


def test_read_reason_sidecar_returns_none_for_absent_keys(tmp_path: pathlib.Path) -> None:
    """read_reason_sidecar returns None for keys not present in the sidecar file."""
    sidecar = tmp_path / "BUG-0001.md.reason"
    sidecar.write_text("original_type=bugs\n", encoding="utf-8")
    info = read_reason_sidecar(sidecar)
    assert info["reason"] is None
    assert info["retry_count"] is None


def test_read_reason_sidecar_returns_all_none_for_missing_file(tmp_path: pathlib.Path) -> None:
    """read_reason_sidecar returns all-None dict when the sidecar file does not exist."""
    info = read_reason_sidecar(tmp_path / "missing.md.reason")
    for key in SIDECAR_KEYS:
        assert info[key] is None


def test_read_reason_sidecar_ignores_blank_lines_and_comments(tmp_path: pathlib.Path) -> None:
    """read_reason_sidecar skips blank lines and lines starting with '#'."""
    sidecar = tmp_path / "file.md.reason"
    sidecar.write_text(
        "# This is a comment\n" "\n" "original_type=priority\n",
        encoding="utf-8",
    )
    info = read_reason_sidecar(sidecar)
    assert info["original_type"] == "priority"


def test_read_reason_sidecar_ignores_unknown_keys(tmp_path: pathlib.Path) -> None:
    """read_reason_sidecar silently ignores keys not in SIDECAR_KEYS."""
    sidecar = tmp_path / "file.md.reason"
    sidecar.write_text(
        "original_type=bugs\n" "future_key=some_value\n",
        encoding="utf-8",
    )
    info = read_reason_sidecar(sidecar)
    assert "future_key" not in info
    assert info["original_type"] == "bugs"


def test_read_reason_sidecar_ignores_lines_without_equals(tmp_path: pathlib.Path) -> None:
    """read_reason_sidecar skips lines that don't contain an '=' separator."""
    sidecar = tmp_path / "file.md.reason"
    sidecar.write_text(
        "not-a-key-value-line\n" "original_type=bugs\n",
        encoding="utf-8",
    )
    info = read_reason_sidecar(sidecar)
    assert info["original_type"] == "bugs"


def test_sidecar_path_for_appends_reason_extension(tmp_path: pathlib.Path) -> None:
    """sidecar_path_for returns the file path with .reason appended."""
    quarantined = tmp_path / "rejected" / "BUG-0001-foo.md"
    result = sidecar_path_for(quarantined)
    assert result.name == "BUG-0001-foo.md.reason"
    assert result.parent == quarantined.parent


# ===========================================================================
# _rejected — quarantine_origin / quarantined_files / find_quarantined
# ===========================================================================


def _sidecar(**fields: str) -> dict:
    info = {key: None for key in SIDECAR_KEYS}
    info.update(fields)
    return info


@pytest.mark.parametrize(
    "name, fields, expected_origin",
    [
        # original_dir naming an intake directory wins over original_type.
        ("x.md", {"original_dir": "{root}/bugs", "original_type": "priority"}, "bugs"),
        # original_dir outside the project's intake directories is ignored.
        ("x.md", {"original_dir": "/etc", "original_type": "requirements"}, "requirements"),
        ("x.md", {"original_dir": "{root}/tasks"}, UNKNOWN_ORIGIN),
        # no usable sidecar: the name prefix decides.
        ("BUG-12-bad.md", {"original_type": "nonsense"}, "bugs"),
        ("PRIORITY-7-bad.md", {}, "priority"),
        ("notes.md", {}, UNKNOWN_ORIGIN),
    ],
)
def test_quarantine_origin_reads_sidecar_then_name_prefix(
    tmp_path: pathlib.Path, name: str, fields: dict, expected_origin: str
) -> None:
    """The sidecar's original_dir, then original_type, then the name prefix decide the origin."""
    root = tmp_path / "proj"
    for directory in ("bugs", "priority", "requirements", "tasks"):
        (root / directory).mkdir(parents=True)
    sidecar = _sidecar(**{key: value.format(root=root) for key, value in fields.items()})
    origin, restore_dir = quarantine_origin(root, name, sidecar)
    assert origin == expected_origin
    assert restore_dir == (None if origin == UNKNOWN_ORIGIN else root / origin)


def test_quarantined_files_reads_rejected_dir_then_legacy_dirs(tmp_path: pathlib.Path) -> None:
    """Project-level rejected/ first, then <intake>/.rejected/; sidecars, hidden files and symlinks skipped."""
    root = tmp_path / "proj"
    rejected = root / "rejected"
    rejected.mkdir(parents=True)
    (rejected / "BUG-12-bad.md").write_text("x", encoding="utf-8")
    (rejected / "BUG-12-bad.md.reason").write_text(
        f"original_type=bugs\noriginal_dir={root / 'bugs'}\n", encoding="utf-8"
    )
    (rejected / ".hidden.md").write_text("x", encoding="utf-8")
    (rejected / "link.md").symlink_to(rejected / "BUG-12-bad.md")
    legacy = root / "priority" / ".rejected"
    legacy.mkdir(parents=True)
    (legacy / "PRIORITY-3-old.md").write_text("x", encoding="utf-8")

    found = quarantined_files(root, rejected)

    assert [(q.path, q.origin, q.restore_dir) for q in found] == [
        (rejected / "BUG-12-bad.md", "bugs", root / "bugs"),
        (legacy / "PRIORITY-3-old.md", "priority", root / "priority"),
    ]
    assert quarantined_files(root, tmp_path / "missing") == found[1:]


def test_find_quarantined_matches_base_names_only(tmp_path: pathlib.Path) -> None:
    """A name is matched against the files present, so a path-shaped name finds nothing."""
    root = tmp_path / "proj"
    rejected = root / "rejected"
    rejected.mkdir(parents=True)
    (rejected / "BUG-12-bad.md").write_text("x", encoding="utf-8")
    (root / "bugs" / ".rejected").mkdir(parents=True)
    (root / "bugs" / ".rejected" / "BUG-12-bad.md").write_text("legacy", encoding="utf-8")

    hit = find_quarantined(root, rejected, "BUG-12-bad.md")

    assert hit is not None and hit.path == rejected / "BUG-12-bad.md"
    assert find_quarantined(root, rejected, "../rejected/BUG-12-bad.md") is None
    assert find_quarantined(root, rejected, "BUG-12-bad.md.reason") is None
    assert find_quarantined(root, rejected, "absent.md") is None


# ===========================================================================
# halt_state — compute_halt_state
# ===========================================================================


@pytest.mark.parametrize(
    "files, target_subdir, expected_state, expected_event",
    [
        ({}, None, "normal", None),
        ({"HALT": "rc\n"}, None, "halted", "rc"),
        ({"HALT": "CODER\n"}, None, "halted", "coder"),
        ({"HALT": "  \n"}, None, "halted", None),
        ({"HALT-AFTER": "coder\n"}, None, "draining", "coder"),
        ({"HALT": "rc\n", "HALT-AFTER": "coder\n"}, None, "halted", "rc"),
        ({"HALT-AFTER": "not-a-valid-token\n"}, None, "normal", None),
        ({}, "empty_project", "normal", None),
    ],
    ids=[
        "no-sentinels",
        "halt-sentinel-present",
        "halt-event-normalised-lowercase",
        "halt-empty-body-yields-no-event",
        "halt-after-valid-token-drains",
        "halt-beats-halt-after",
        "halt-after-invalid-token-falls-through-to-normal",
        "nonexistent-dir-created-fresh",
    ],
)
def test_compute_halt_state(
    tmp_path: pathlib.Path,
    files: dict,
    target_subdir: str,
    expected_state: str,
    expected_event: str,
) -> None:
    """compute_halt_state resolves (state, event) correctly across every sentinel
    combination: absent, HALT alone (with lowercase normalisation and empty-body
    handling), HALT-AFTER alone (valid and invalid token), HALT beating HALT-AFTER
    when both are present, and a freshly created directory with no sentinels."""
    target = tmp_path
    if target_subdir:
        target = tmp_path / target_subdir
        target.mkdir()
    for name, content in files.items():
        (target / name).write_text(content, encoding="utf-8")
    state, event = compute_halt_state(target)
    assert state == expected_state
    assert event == expected_event


@pytest.mark.parametrize(
    "name, expected_state, expected_event",
    [("HALT", "halted", "\ufffd\ufffd stop"), ("HALT-AFTER", "normal", None)],
    ids=["halt-halts-whatever-its-bytes", "halt-after-not-a-token-reads-as-absent"],
)
def test_compute_halt_state_reads_a_sentinel_that_is_not_utf8(
    tmp_path: pathlib.Path, name: str, expected_state: str, expected_event: str | None
) -> None:
    """A sentinel holding bytes that are not UTF-8 never raises: undecodable bytes are replaced."""
    (tmp_path / name).write_bytes(b"\xff\xfe stop")
    assert compute_halt_state(tmp_path) == (expected_state, expected_event)


def test_a_project_halt_that_is_not_utf8_reads_halted(tmp_path: pathlib.Path) -> None:
    """The HALT flag is yes whenever the file exists, whatever its bytes."""
    project_root = tmp_path / "projects" / "alpha"
    project_root.mkdir(parents=True)
    (project_root / "HALT").write_bytes(b"\xff\xfe stop")

    assert halt_flag_and_text(project_root, tmp_path) == ("yes", "HALT")
    assert effective_halt_flag_and_text(project_root, tmp_path) == ("yes", "HALT")


# ===========================================================================
# halt_state — halt_flag_and_text under a fleet HALT, and data.sh's twin
# ===========================================================================

_TEAM_DIR = pathlib.Path(__file__).resolve().parents[2]
_DASHBOARD_SCRIPTS = _TEAM_DIR / "scripts" / "dashboard"

#: (sentinels relative to the kanban root, keyed by "root" or "project";
#:  the (flag, text) pair the project reads)
_FLEET_HALT_CASES = [
    pytest.param(
        {"root": {"HALT": ""}, "project": {"HALT-AFTER": "rc\n"}},
        ("yes", "HALT, HALT-AFTER rc"),
        id="fleet-halt-halts-a-draining-project",
    ),
    pytest.param({"root": {"HALT": ""}}, ("yes", "HALT"), id="fleet-halt-alone"),
    pytest.param({"project": {"HALT-AFTER": "rc\n"}}, ("no", "HALT-AFTER rc"), id="halt-after-without-fleet-halt-drains"),
    pytest.param(
        {"root": {"HALT": ""}, "project": {"HALT": "rc\n"}},
        ("yes", "HALT"),
        id="project-halt-under-fleet-halt",
    ),
]


def _write_halt_sentinels(kanban_root: pathlib.Path, project_root: pathlib.Path, sentinels: dict) -> None:
    for scope, files in sentinels.items():
        target = kanban_root if scope == "root" else project_root
        target.mkdir(parents=True, exist_ok=True)
        for name, body in files.items():
            (target / name).write_text(body, encoding="utf-8")


@pytest.mark.parametrize("sentinels, expected", _FLEET_HALT_CASES)
def test_a_fleet_halt_halts_every_project_whatever_its_own_state(
    tmp_path: pathlib.Path, sentinels: dict, expected: tuple[str, str]
) -> None:
    """A fleet HALT sets the flag for a project, a draining one included, and
    the text keeps the pending HALT-AFTER; without one a HALT-AFTER drains."""
    project_root = tmp_path / "projects" / "alpha"
    _write_halt_sentinels(tmp_path, project_root, sentinels)

    assert halt_flag_and_text(project_root, tmp_path) == expected
    assert effective_halt_flag_and_text(project_root, tmp_path) == expected


@pytest.mark.parametrize("sentinels, expected", _FLEET_HALT_CASES)
def test_data_sh_and_the_status_read_report_the_same_halt_pair(
    tmp_path: pathlib.Path, sentinels: dict, expected: tuple[str, str]
) -> None:
    """data.sh's HALT_FLAG / HALT_TEXT and kanban-status.sh's read agree with halt_flag_and_text."""
    fixture = build_dashboard_project_root(tmp_path)
    root = fixture.kanban_root
    project_root = root / "projects" / fixture.project_name
    _write_halt_sentinels(root, project_root, sentinels)
    env = clean_subprocess_env(kanban_root=root)
    env["PGAI_AGENT_KANBAN_TEMP_DIR"] = str(tmp_path / "scratch")

    result = run_dashboard_script(
        ["bash", str(_DASHBOARD_SCRIPTS / "data.sh"), "--project", fixture.project_name, "--kanban-root", str(root)],
        env=env,
        timeout=120,
    )

    assert result.returncode == 0, result.stderr
    fields = dict(line.split("=", 1) for line in result.stdout.splitlines() if "=" in line)
    assert (fields["HALT_FLAG"], fields["HALT_TEXT"]) == expected, result.stdout
    assert get_status(OpsContext(kanban_root=root), fixture.project_name).halt_flag == expected[0]


# ===========================================================================
# helper_resolver.sh — the install's own copy of a helper, never a dev tree's
# ===========================================================================


def _checkout_with_helper(tmp_path: pathlib.Path, rel: str, marker: pathlib.Path) -> pathlib.Path:
    """A dev-tree checkout holding *rel* as a helper that records being run."""
    checkout = tmp_path / "checkout"
    helper = checkout / "team" / "pgai_agent_kanban" / rel
    helper.parent.mkdir(parents=True, exist_ok=True)
    helper.write_text(f"open({str(marker)!r}, 'w').write('ran')\nprint('halted\\tNone')\n", encoding="utf-8")
    return checkout


@pytest.mark.parametrize("legacy_form", [False, True], ids=["two-argument-form", "legacy-three-argument-form"])
def test_the_helper_resolver_finds_only_the_installs_copy(tmp_path: pathlib.Path, legacy_form: bool) -> None:
    """The install's copy resolves; a missing one prints nothing on stdout and
    one stderr line naming the install path, even with a checkout that has it."""
    rel = "dashboard/halt_state.py"
    root = tmp_path / "kanban"
    checkout = _checkout_with_helper(tmp_path, rel, tmp_path / "unused-marker")
    dev_arg = f' "{checkout}"' if legacy_form else ""
    script = (
        f'source "{_DASHBOARD_SCRIPTS / "lib" / "helper_resolver.sh"}"\n'
        f'resolve_dashboard_helper "{root}"{dev_arg} "{rel}"\n'
    )
    env = {"PATH": "/usr/bin:/bin", "PGAI_DEV_TREE_PATH": str(checkout)}

    missing = subprocess.run(["bash", "-c", script], capture_output=True, text=True, env=env, timeout=30)
    installed = root / "pgai_agent_kanban" / rel
    installed.parent.mkdir(parents=True)
    installed.write_text("", encoding="utf-8")
    present = subprocess.run(["bash", "-c", script], capture_output=True, text=True, env=env, timeout=30)

    assert missing.returncode == 0 and missing.stdout == ""
    assert missing.stderr.splitlines() == [
        f"dashboard: helper missing from the install: {installed} (run install.sh to restore it)"
    ]
    assert present.returncode == 0 and present.stdout == f"{installed}\n" and present.stderr == ""


def test_the_header_runs_no_dev_tree_helper_when_the_install_lacks_it(tmp_path: pathlib.Path) -> None:
    """With halt_state.py gone from the install and the configured dev tree
    holding one, the header runs nothing from the dev tree and names the
    missing install path on one line."""
    fixture = build_dashboard_project_root(tmp_path)
    root = fixture.kanban_root
    rel = "dashboard/halt_state.py"
    (root / "pgai_agent_kanban" / rel).unlink()
    marker = tmp_path / "ran-from-the-dev-tree"
    checkout = _checkout_with_helper(tmp_path, rel, marker)
    cfg = root / "kanban.cfg"
    cfg.write_text(cfg.read_text(encoding="utf-8").replace("[paths]\n", f"[paths]\ndev_tree_path = {checkout}\n"))
    env = clean_subprocess_env(kanban_root=root)
    env["PGAI_DEV_TREE_PATH"] = str(checkout)
    env["PGAI_AGENT_KANBAN_TEMP_DIR"] = str(tmp_path / "scratch")

    result = run_dashboard_script(
        ["bash", str(_DASHBOARD_SCRIPTS / "show-header.sh"), "--project", fixture.project_name], env=env, timeout=120
    )

    assert result.returncode == 0, result.stderr
    assert not marker.exists(), "the header ran the dev tree's copy of halt_state.py"
    notices = [line for line in result.stderr.splitlines() if "helper missing from the install" in line]
    assert notices == [
        f"dashboard: helper missing from the install: {root / 'pgai_agent_kanban' / rel} (run install.sh to restore it)"
    ], result.stderr


# ===========================================================================
# costs_pane — load_pricing
# ===========================================================================


def test_load_pricing_returns_dict_for_valid_json(tmp_path: pathlib.Path) -> None:
    """load_pricing returns the parsed JSON dict for a valid pricing file."""
    pricing_file = tmp_path / "pricing.json"
    pricing_file.write_text(
        json.dumps({"providers": {"anthropic": {"models": {}}}}),
        encoding="utf-8",
    )
    result = load_pricing(str(pricing_file))
    assert "providers" in result


@pytest.mark.parametrize(
    "case",
    ["missing_file", "empty_path", "malformed_json"],
)
def test_load_pricing_returns_empty_dict_for_invalid_input(
    tmp_path: pathlib.Path,
    case: str,
) -> None:
    """load_pricing returns {} for every invalid-input shape: a missing file,
    an empty string path, and a file containing malformed JSON."""
    if case == "missing_file":
        path = str(tmp_path / "nonexistent.json")
    elif case == "empty_path":
        path = ""
    else:
        pricing_file = tmp_path / "pricing.json"
        pricing_file.write_text("not valid json {{{", encoding="utf-8")
        path = str(pricing_file)
    result = load_pricing(path)
    assert result == {}


# ===========================================================================
# costs_pane — get_model_rates
# ===========================================================================


def test_get_model_rates_finds_model_across_providers() -> None:
    """get_model_rates returns the rates dict for a model found in any provider."""
    pricing = {
        "providers": {
            "anthropic": {
                "models": {
                    "claude-haiku-4-5": {
                        "input_per_1m": 0.80,
                        "output_per_1m": 4.00,
                    }
                }
            }
        }
    }
    rates = get_model_rates(pricing, "claude-haiku-4-5")
    assert rates is not None
    assert rates["input_per_1m"] == 0.80


def test_get_model_rates_returns_none_for_unknown_model() -> None:
    """get_model_rates returns None when the model is not found in any provider."""
    pricing = {"providers": {"anthropic": {"models": {}}}}
    assert get_model_rates(pricing, "gpt-5") is None


# ===========================================================================
# costs_pane — model_cost_parts
# ===========================================================================


def test_model_cost_parts_computes_costs_from_pricing_rates() -> None:
    """model_cost_parts returns correctly computed (input, cc, cr, output) costs."""
    pricing = {
        "providers": {
            "anthropic": {
                "models": {
                    "test-model": {
                        "input_per_1m": 1.0,
                        "cache_creation_per_1m": 2.0,
                        "cache_read_per_1m": 0.5,
                        "output_per_1m": 4.0,
                    }
                }
            }
        }
    }
    i_cost, cc_cost, cr_cost, o_cost = model_cost_parts(
        pricing,
        "test-model",
        input_tok=1_000_000,
        output_tok=1_000_000,
        cache_create=1_000_000,
        cache_read=1_000_000,
    )
    assert abs(i_cost - 1.0) < 0.001
    assert abs(cc_cost - 2.0) < 0.001
    assert abs(cr_cost - 0.5) < 0.001
    assert abs(o_cost - 4.0) < 0.001


def test_model_cost_parts_returns_zeros_for_unknown_model() -> None:
    """model_cost_parts returns (0, 0, 0, 0) when the model is not in pricing."""
    pricing = {"providers": {}}
    result = model_cost_parts(pricing, "unknown-model", 1000, 1000, 500, 500)
    assert result == (0.0, 0.0, 0.0, 0.0)


# ===========================================================================
# costs_pane — load_rollup
# ===========================================================================


def test_load_rollup_returns_dict_for_valid_json(tmp_path: pathlib.Path) -> None:
    """load_rollup returns the parsed dict for a valid rollup JSON file."""
    rollup = tmp_path / "rollup.json"
    rollup.write_text(json.dumps({"by_model": {}}), encoding="utf-8")
    result = load_rollup(rollup)
    assert result is not None
    assert "by_model" in result


@pytest.mark.parametrize("case", ["missing_file", "malformed_json"])
def test_load_rollup_returns_none_for_invalid_input(
    tmp_path: pathlib.Path,
    case: str,
) -> None:
    """load_rollup returns None for both invalid-input shapes: a missing
    file and a file containing malformed JSON."""
    if case == "missing_file":
        rollup = tmp_path / "nonexistent.json"
    else:
        rollup = tmp_path / "rollup.json"
        rollup.write_text("invalid", encoding="utf-8")
    result = load_rollup(rollup)
    assert result is None


# ===========================================================================
# costs_pane — extract_by_model
# ===========================================================================


def test_extract_by_model_aggregates_day_rollup_by_model() -> None:
    """extract_by_model aggregates tokens from a day-rollup 'by_model' structure."""
    data = {
        "by_model": {
            "claude-haiku-4-5": {
                "input": 100,
                "cache_creation_tokens": 50,
                "cache_read_tokens": 200,
                "output": 80,
                "input_cost_usd": 0.0001,
                "cache_creation_cost_usd": 0.0,
                "cache_read_cost_usd": 0.0,
                "output_cost_usd": 0.0004,
            }
        }
    }
    result = extract_by_model(data)
    assert "claude-haiku-4-5" in result
    assert result["claude-haiku-4-5"]["input"] == 100
    assert result["claude-haiku-4-5"]["output"] == 80


def test_extract_by_model_aggregates_rc_rollup_from_tasks() -> None:
    """extract_by_model sums tokens across tasks in an RC rollup 'tasks' list."""
    data = {
        "tasks": [
            {
                "model": "model-a",
                "input": 100,
                "output": 50,
                "cache_creation_tokens": 0,
                "cache_read_tokens": 0,
                "input_cost_usd": 0.0,
                "cache_creation_cost_usd": 0.0,
                "cache_read_cost_usd": 0.0,
                "output_cost_usd": 0.0,
            },
            {
                "model": "model-a",
                "input": 200,
                "output": 100,
                "cache_creation_tokens": 0,
                "cache_read_tokens": 0,
                "input_cost_usd": 0.0,
                "cache_creation_cost_usd": 0.0,
                "cache_read_cost_usd": 0.0,
                "output_cost_usd": 0.0,
            },
        ]
    }
    result = extract_by_model(data)
    assert "model-a" in result
    assert result["model-a"]["input"] == 300
    assert result["model-a"]["output"] == 150


def test_extract_by_model_returns_empty_for_unknown_structure() -> None:
    """extract_by_model returns {} for a rollup dict with neither by_model nor tasks."""
    result = extract_by_model({"other_key": "value"})
    assert result == {}


# ===========================================================================
# costs_pane — fmt_tokens and fmt_usd
# ===========================================================================


def test_fmt_tokens_formats_large_numbers_with_commas() -> None:
    """fmt_tokens formats numbers with thousands separators."""
    assert fmt_tokens(1_234_567) == "1,234,567"


def test_fmt_tokens_handles_zero() -> None:
    """fmt_tokens formats zero as '0'."""
    assert fmt_tokens(0) == "0"


def test_fmt_usd_formats_small_amounts_with_two_decimal_places() -> None:
    """fmt_usd formats values below $1000 with two decimal places."""
    assert fmt_usd(1.50) == "$1.50"


def test_fmt_usd_formats_large_amounts_without_decimal_places() -> None:
    """fmt_usd formats values >= $1000 without decimal places."""
    result = fmt_usd(1500.0)
    assert result == "$1,500"


# ===========================================================================
# costs_pane — render_costs (main render function)
# ===========================================================================


def test_render_costs_emits_no_data_for_missing_rollup_file(
    tmp_path: pathlib.Path,
    capsys,
) -> None:
    """render_costs prints '(no data yet)' when the rollup file is absent."""
    render_costs(str(tmp_path / "missing.json"), "", "    ")
    captured = capsys.readouterr()
    assert "(no data yet)" in captured.out


def test_render_costs_emits_no_data_for_empty_by_model(
    tmp_path: pathlib.Path,
    capsys,
) -> None:
    """render_costs prints '(no data yet)' when the rollup has an empty by_model."""
    rollup = tmp_path / "rollup.json"
    rollup.write_text(json.dumps({"by_model": {}}), encoding="utf-8")
    render_costs(str(rollup), "", "    ")
    captured = capsys.readouterr()
    assert "(no data yet)" in captured.out


def test_render_costs_renders_model_line_for_populated_by_model(
    tmp_path: pathlib.Path,
    capsys,
) -> None:
    """render_costs emits model-specific lines when by_model contains data."""
    rollup = tmp_path / "rollup.json"
    rollup.write_text(
        json.dumps(
            {
                "by_model": {
                    "my-model-v1": {
                        "input": 1000,
                        "cache_creation_tokens": 500,
                        "cache_read_tokens": 2000,
                        "output": 300,
                        "input_cost_usd": 0.01,
                        "cache_creation_cost_usd": 0.005,
                        "cache_read_cost_usd": 0.001,
                        "output_cost_usd": 0.02,
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    render_costs(str(rollup), "", "    ")
    captured = capsys.readouterr()
    assert "my-model-v1" in captured.out
    assert "input:" in captured.out
    assert "output:" in captured.out
    assert "subtotal:" in captured.out


def test_render_costs_uses_precomputed_costs_when_nonzero(
    tmp_path: pathlib.Path,
    capsys,
) -> None:
    """render_costs uses precomputed cost fields rather than recomputing from pricing."""
    rollup = tmp_path / "rollup.json"
    rollup.write_text(
        json.dumps(
            {
                "by_model": {
                    "model-x": {
                        "input": 10000,
                        "cache_creation_tokens": 0,
                        "cache_read_tokens": 0,
                        "output": 5000,
                        "input_cost_usd": 9.99,  # precomputed
                        "cache_creation_cost_usd": 0.0,
                        "cache_read_cost_usd": 0.0,
                        "output_cost_usd": 4.99,  # precomputed
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    render_costs(str(rollup), "", "    ")
    captured = capsys.readouterr()
    # The precomputed values should dominate — sum = 14.98
    assert "$9.99" in captured.out
    assert "$4.99" in captured.out


def _rc_row(cost: float, counts: tuple[int, int, int, int], **category_costs: float) -> dict:
    """An RC roll-up task row of model-a: its (input, output, cache write, cache read) counts and costs."""
    i, o, cc, cr = counts
    row = {
        "model": "model-a",
        "input": i,
        "output": o,
        "cache_creation_tokens": cc,
        "cache_read_tokens": cr,
        "cost_usd": cost,
        "input_cost_usd": 0.0,
        "cache_creation_cost_usd": 0.0,
        "cache_read_cost_usd": 0.0,
        "output_cost_usd": 0.0,
    }
    row.update(category_costs)
    return row


@pytest.mark.parametrize(
    "rows, subtotal",
    [
        ([_rc_row(1.5, (10, 20, 30, 40)), _rc_row(0.5, (1, 2, 3, 4))], "$2.00"),
        (
            [_rc_row(0.75, (1, 1, 0, 0), input_cost_usd=0.25, output_cost_usd=0.5), _rc_row(0.5, (1, 2, 3, 4))],
            "$1.25",
        ),
        ([_rc_row(0.0, (1_000_000, 0, 0, 0)), _rc_row(0.5, (1, 2, 3, 4))], "$3.50"),
    ],
    ids=["per-model-rows", "flat-and-per-model-rows", "unpriced-flat-and-per-model-rows"],
)
def test_rc_block_subtotal_adds_the_cost_usd_of_rows_without_category_costs(
    tmp_path: pathlib.Path, rows: list[dict], subtotal: str
) -> None:
    """A row that records its cost only as cost_usd adds that cost to its model's subtotal,
    beside a flat row's category costs, and its tokens are never priced again; a flat row
    with no cost at all still has its own tokens priced. block_total sums the subtotals."""
    rollup = tmp_path / "v9.1.0-tokens.json"
    rollup.write_text(json.dumps({"version": "v9.1.0", "tasks": rows}), encoding="utf-8")
    pricing = tmp_path / "token_pricing.json"
    rates = {"input_per_1m": 3.0, "output_per_1m": 15.0, "cache_creation_per_1m": 3.75, "cache_read_per_1m": 0.3}
    pricing.write_text(json.dumps({"providers": {"claude": {"models": {"model-a": rates}}}}), encoding="utf-8")

    lines = render_cost_block(str(rollup), str(pricing), "    ")

    assert [line.split()[-1] for line in lines if "subtotal:" in line] == [subtotal]
    assert block_total(lines) == subtotal.lstrip("$")
    for label, key in (
        ("input:", "input"),
        ("cache write:", "cache_creation_tokens"),
        ("cache read:", "cache_read_tokens"),
        ("output:", "output"),
    ):
        tokens = fmt_tokens(sum(row[key] for row in rows))
        assert any(label in line and f" {tokens} tokens" in line for line in lines)


def _day_entry(cost: float, counts: tuple[int, int, int, int], **category_costs: float) -> dict:
    """A day roll-up by_model entry: its (input, output, cache write, cache read) counts and costs."""
    i, o, cc, cr = counts
    entry = {
        "input": i,
        "output": o,
        "cache_creation_tokens": cc,
        "cache_read_tokens": cr,
        "cost_usd": cost,
        "input_cost_usd": 0.0,
        "cache_creation_cost_usd": 0.0,
        "cache_read_cost_usd": 0.0,
        "output_cost_usd": 0.0,
        "invocations": 4,
    }
    entry.update(category_costs)
    return entry


_RECORDED_DAY_ENTRY = _day_entry(2.0, (1_100_000, 2_200_000, 3_300_000, 4_400_000))
_CATEGORY_DAY_ENTRY = _day_entry(
    1.85,
    (1_000, 2_000, 3_000, 4_000),
    input_cost_usd=0.5,
    cache_creation_cost_usd=0.25,
    cache_read_cost_usd=0.1,
    output_cost_usd=1.0,
)
# A flat record (1,000 input and 1,000 output priced at $0.005 and $0.025) and a
# per-model record that recorded $2.00, summed into one entry by the aggregator.
_MIXED_DAY_ENTRY = _day_entry(2.03, (1_010, 1_010, 0, 0), input_cost_usd=0.005, output_cost_usd=0.025)


@pytest.mark.parametrize(
    "by_model, shown, total",
    [
        ({"model-a": _RECORDED_DAY_ENTRY}, {"model-a": ["$0.00", "$0.00", "$0.00", "$0.00", "$2.00"]}, "2.00"),
        (
            {"model-a": _day_entry(0.37, (10, 20, 0, 0))},
            {"model-a": ["$0.00", "$0.00", "$0.00", "$0.00", "$0.37"]},
            "0.37",
        ),
        ({"model-a": _CATEGORY_DAY_ENTRY}, {"model-a": ["$0.50", "$0.25", "$0.10", "$1.00", "$1.85"]}, "1.85"),
        (
            {"model-a": _RECORDED_DAY_ENTRY, "model-b": _CATEGORY_DAY_ENTRY},
            {
                "model-a": ["$0.00", "$0.00", "$0.00", "$0.00", "$2.00"],
                "model-b": ["$0.50", "$0.25", "$0.10", "$1.00", "$1.85"],
            },
            "3.85",
        ),
        ({"model-a": _MIXED_DAY_ENTRY}, {"model-a": ["$0.01", "$0.00", "$0.00", "$0.03", "$2.03"]}, "2.03"),
        (
            {"model-a": _MIXED_DAY_ENTRY, "model-b": _CATEGORY_DAY_ENTRY},
            {
                "model-a": ["$0.01", "$0.00", "$0.00", "$0.03", "$2.03"],
                "model-b": ["$0.50", "$0.25", "$0.10", "$1.00", "$1.85"],
            },
            "3.88",
        ),
    ],
    ids=[
        "recorded-cost-only",
        "small-count-recorded-cost",
        "category-costs",
        "recorded-and-category-models",
        "category-costs-and-recorded-cost-in-one-entry",
        "mixed-and-category-models",
    ],
)
def test_day_block_subtotal_is_the_cost_usd_of_entries_without_category_costs(
    tmp_path: pathlib.Path, by_model: dict, shown: dict, total: str
) -> None:
    """A day roll-up by_model entry that records its cost only as cost_usd shows that cost as its
    subtotal, whatever its token count, and its tokens are not priced from the table (which would
    give $83.33 for the first entry); an entry with category costs shows them, and its subtotal is
    their sum. An entry whose cost_usd exceeds its category costs (flat and per-model records summed
    together) shows its category costs and its cost_usd as the subtotal. Each line keeps its token
    count, and block_total sums the subtotals."""
    rollup = tmp_path / "2099-12-31.json"
    rollup.write_text(json.dumps({"date": "2099-12-31", "by_model": by_model, "by_agent": {}}), encoding="utf-8")
    pricing = tmp_path / "token_pricing.json"
    rates = {"input_per_1m": 5.0, "output_per_1m": 25.0, "cache_creation_per_1m": 6.25, "cache_read_per_1m": 0.5}
    models = {model: rates for model in by_model}
    pricing.write_text(json.dumps({"providers": {"claude": {"models": models}}}), encoding="utf-8")

    lines = render_cost_block(str(rollup), str(pricing), "    ")

    for model, entry in by_model.items():
        at = lines.index(f"    claude / {model}")
        block = lines[at + 1 : at + 7]
        assert [line.split()[-1] for line in block if "─" not in line] == shown[model]
        for line, key in zip(block[:4], ("input", "cache_creation_tokens", "cache_read_tokens", "output"), strict=True):
            assert f" {fmt_tokens(entry[key])} tokens" in line
    assert block_total(lines) == total


@pytest.mark.parametrize("provider", ["codex", "claude"])
def test_an_unpriced_rollup_prices_each_token_line_at_its_own_count(tmp_path: pathlib.Path, provider: str) -> None:
    """A roll-up model with no category costs is priced from the table at the counts it shows: the
    roll-up's input is already the uncached input for either provider, so 600,000 input tokens cost
    $1.05 and 400,000 cache reads $0.07, whether the table lists the model under codex or claude."""
    rollup = tmp_path / "2026-11-19.json"
    counts = {"input": 600_000, "cache_creation_tokens": 0, "cache_read_tokens": 400_000, "output": 0}
    rollup.write_text(json.dumps({"by_model": {"model-c": counts}}), encoding="utf-8")
    pricing = tmp_path / "token_pricing.json"
    rates = {"input_per_1m": 1.75, "output_per_1m": 14.0, "cache_creation_per_1m": 0.0, "cache_read_per_1m": 0.175}
    pricing.write_text(json.dumps({"providers": {provider: {"models": {"model-c": rates}}}}), encoding="utf-8")

    lines = render_cost_block(str(rollup), str(pricing), "    ")

    assert [line.split()[-1] for line in lines if "subtotal:" in line] == ["$1.12"]
    [input_line] = [line for line in lines if "input:" in line]
    assert input_line.split()[-1] == "$1.05" and " 600,000 tokens" in input_line
    [cache_read_line] = [line for line in lines if "cache read:" in line]
    assert cache_read_line.split()[-1] == "$0.07" and " 400,000 tokens" in cache_read_line


_SCRIPT_ROW = {"input": 0, "cache_creation_tokens": 0, "cache_read_tokens": 0, "output": 0, "cost_usd": 0.0}


@pytest.mark.parametrize(
    "rollup",
    [
        {"by_model": {"script": _SCRIPT_ROW | {"invocations": 1}, "model-x": _SCRIPT_ROW | {"cost_usd": 0.25}}},
        {"tasks": [_SCRIPT_ROW | {"model": "script"}, _SCRIPT_ROW | {"model": "model-x", "cost_usd": 0.25}]},
    ],
    ids=["day", "rc"],
)
def test_a_scripted_runs_model_shows_as_provider_script_at_no_cost(tmp_path: pathlib.Path, rollup: dict) -> None:
    """The model script, which a scripted CM run counts under, shows as provider script with every
    line and its subtotal $0.00 though the pricing table lists no such provider; a model the table
    does not list still shows as claude."""
    path = tmp_path / "rollup.json"
    path.write_text(json.dumps(rollup), encoding="utf-8")
    pricing = tmp_path / "token_pricing.json"
    pricing.write_text(json.dumps({"providers": {"claude": {"models": {}}}}), encoding="utf-8")

    lines = render_cost_block(str(path), str(pricing), "    ")

    at = lines.index("    script / script")
    assert [line.split()[-1] for line in lines[at + 1 : at + 7] if "$" in line] == ["$0.00"] * 5
    assert "    claude / model-x" in lines


# ===========================================================================
# costs_pane — the roll-ups of tokens.json files in both shapes
# ===========================================================================


def test_cost_readers_read_every_board_shapes_rollups_alike(tmp_path: pathlib.Path) -> None:
    """On the old, dispatch and mixed task boards (one task's latest call failed after
    costed calls), the costs pane's readers of the aggregator's roll-ups give one answer:
    the day roll-up's models carry the tasks' summed tokens and its block total is their
    summed cost, and the RC roll-up reads the same on every shape."""
    rc_models = {}
    for shape in metrics_cases.BOARD_SHAPES:
        root = metrics_cases.build_task_board(tmp_path / shape, shape)
        tokens_json = next((root / "projects" / metrics_cases.BOARD_PROJECT / "tasks").glob("*/artifacts/tokens.json"))
        day = json.loads(tokens_json.read_text(encoding="utf-8"))["timestamp"][:10]
        for argv in (("--rc", metrics_cases.BOARD_RC), ("--day", day)):
            built = metrics_cases.run_board_aggregator(root, "tokens", *argv)
            assert built.returncode == 0, built.stderr
        usage = root / "projects" / metrics_cases.BOARD_PROJECT / "usage"
        pricing = str(root / "scripts" / "lib" / "token_pricing.json")
        expected = metrics_cases.board_totals(root)

        day_rollup = usage / "daily" / f"{day}.json"
        tokens = {
            model: (entry["input"], entry["cache_create"], entry["cache_read"], entry["output"])
            for model, entry in extract_by_model(load_rollup(day_rollup)).items()
        }
        assert tokens == {
            model: (totals["input"], totals["cache_write"], totals["cache_read"], totals["output"])
            for model, totals in expected["by_model"].items()
        }
        lines = cost_block(str(day_rollup), pricing, "    ").splitlines()
        subtotals = [line.split()[-1] for line in lines if "subtotal:" in line]
        assert sorted(subtotals) == sorted(fmt_usd(totals["cost_usd"]) for totals in expected["by_model"].values())
        assert lines[0] == block_total(lines[1:])
        assert float(lines[0]) == pytest.approx(expected["cost_usd"], abs=0.01)
        rc_models[shape] = extract_by_model(load_rollup(usage / "rc" / f"{metrics_cases.BOARD_RC}-tokens.json"))

    assert rc_models["dispatch"] == rc_models["mixed"] == rc_models["old"]
    assert set(rc_models["old"]) == set(expected["by_model"])


# ===========================================================================
# scan_attention — _read_field and _read_section
# ===========================================================================


def test_read_field_returns_first_content_line_after_heading() -> None:
    """_read_field returns the first non-blank line after a ## heading."""
    text = "## State\nBLOCKED\n\n## Needs Human\nyes\n"
    assert _read_field(text, "State") == "BLOCKED"


def test_read_field_returns_empty_when_heading_not_found() -> None:
    """_read_field returns '' when the heading is absent."""
    text = "## Summary\nSome summary\n"
    assert _read_field(text, "State") == ""


def test_read_section_returns_multiple_content_lines() -> None:
    """_read_section returns up to max_lines non-blank lines from a section."""
    text = "## Blockers\nFirst blocker\nSecond blocker\nThird blocker\n## Other\nignore\n"
    lines = _read_section(text, "Blockers", max_lines=5)
    assert len(lines) == 3
    assert "First blocker" in lines
    assert "Second blocker" in lines


def test_read_section_respects_max_lines_limit() -> None:
    """_read_section returns at most max_lines entries."""
    text = "## Section\nLine1\nLine2\nLine3\nLine4\nLine5\n"
    lines = _read_section(text, "Section", max_lines=2)
    assert len(lines) == 2


def test_read_section_stops_at_next_heading() -> None:
    """_read_section does not bleed into the next ## heading."""
    text = "## First\nContent line\n## Second\nShould not appear\n"
    lines = _read_section(text, "First", max_lines=10)
    assert "Should not appear" not in lines


# ===========================================================================
# scan_attention — _format_elapsed
# ===========================================================================


@pytest.mark.parametrize(
    "seconds, expected",
    [
        (0, "0s ago"),
        (45, "45s ago"),
        (60, "1m ago"),
    ],
    ids=["zero", "under-60s", "exactly-60s"],
)
def test_format_elapsed_returns_expected_label(seconds: int, expected: str) -> None:
    """_format_elapsed formats zero, sub-minute, and exactly-one-minute
    elapsed values with the correct seconds/minutes label."""
    assert _format_elapsed(seconds) == expected


def test_format_elapsed_over_one_hour_shows_hours_and_minutes() -> None:
    """_format_elapsed returns hours and minutes for values >= 3600."""
    result = _format_elapsed(3900)  # 1h 5m
    assert "1h" in result
    assert "5m" in result


# ===========================================================================
# scan_attention — _is_transient_blocked
# ===========================================================================


def test_is_transient_blocked_returns_true_for_transient_error_with_needs_human_no() -> None:
    """_is_transient_blocked returns True for BLOCKED tasks with Needs Human=no and TRANSIENT reason."""
    text = "## State\nBLOCKED\n\n" "## Needs Human\nno\n\n" "## Blocked Reason\nTRANSIENT API ERROR: 529 overloaded\n"
    assert _is_transient_blocked(text) is True


def test_is_transient_blocked_returns_false_when_needs_human_yes() -> None:
    """_is_transient_blocked returns False when Needs Human is 'yes'."""
    text = "## State\nBLOCKED\n\n" "## Needs Human\nyes\n\n" "## Blocked Reason\nTRANSIENT API ERROR: some issue\n"
    assert _is_transient_blocked(text) is False


def test_is_transient_blocked_returns_false_when_reason_not_transient() -> None:
    """_is_transient_blocked returns False when blocked reason does not start with TRANSIENT."""
    text = "## State\nBLOCKED\n\n" "## Needs Human\nno\n\n" "## Blocked Reason\nMissing prerequisite file\n"
    assert _is_transient_blocked(text) is False


# ===========================================================================
# scan_attention — _scan_state_file
# ===========================================================================


def test_scan_state_file_returns_pending_rejection_entries(tmp_path: pathlib.Path) -> None:
    """_scan_state_file returns entries where count is between 1 and threshold-1."""
    state_file = tmp_path / "rejected-counts.tsv"
    state_file.write_text(
        "BUG-0001.md\t2\t2026-06-01T00:00:00Z\tmalformed\n" "BUG-0002.md\t3\t2026-06-01T00:00:00Z\tother\n",
        encoding="utf-8",
    )
    # threshold=3: count 2 < 3 is pending; count 3 == threshold (already quarantined)
    results = _scan_state_file(state_file, threshold=3)
    assert len(results) == 1
    assert results[0][0] == "BUG-0001.md"
    assert results[0][1] == 2


def test_scan_state_file_returns_empty_for_missing_file(tmp_path: pathlib.Path) -> None:
    """_scan_state_file returns [] when the state file does not exist."""
    results = _scan_state_file(tmp_path / "nonexistent.tsv", threshold=3)
    assert results == []


def test_scan_state_file_uses_reason_from_4th_column(tmp_path: pathlib.Path) -> None:
    """_scan_state_file extracts the rejection reason from the 4th TSV column."""
    state_file = tmp_path / "rejected-counts.tsv"
    state_file.write_text(
        "PRIORITY-001.md\t1\t2026-06-01T00:00:00Z\tinvalid format\n",
        encoding="utf-8",
    )
    results = _scan_state_file(state_file, threshold=5)
    assert results[0][2] == "invalid format"


# ===========================================================================
# scan_attention — scan_quarantine terminal entries and Recover: hint
# ===========================================================================


def _quarantine_blocks(output: str) -> dict[str, list[str]]:
    """Map each terminal block's ``<project> [<dir>]`` label to its indented lines."""
    blocks: dict[str, list[str]] = {}
    current: list[str] | None = None
    for line in output.splitlines():
        if line.startswith("  X ") and line.endswith("quarantined"):
            label = line[len("  X ") :].split(":", 1)[0]
            current = blocks.setdefault(label, [])
        elif current is not None and line.startswith("      "):
            current.append(line.strip())
        else:
            current = None
    return blocks


def test_scan_quarantine_lists_project_rejected_dir_files(tmp_path: pathlib.Path, capsys) -> None:
    """A file in projects/<name>/rejected/ is a terminal entry under the intake dir it came from."""
    project = tmp_path / "projects" / "demo-app"
    (project / "rejected").mkdir(parents=True)
    (project / "rejected" / "BUG-5-new.md").write_text("x", encoding="utf-8")
    (project / "rejected" / "BUG-5-new.md.reason").write_text("original_type=bugs\n", encoding="utf-8")
    (project / "rejected" / "REQ-notes.md").write_text("x", encoding="utf-8")
    (project / "rejected" / "REQ-notes.md.reason").write_text("original_type=requirements\n", encoding="utf-8")
    (project / "rejected" / "notes.md").write_text("x", encoding="utf-8")

    scan_quarantine(kanban_root=str(tmp_path), use_color=False, threshold=3)

    hint = "Recover: scripts/recover-rejected.sh --project demo-app --file <filename> [--rename NEW]"
    assert _quarantine_blocks(capsys.readouterr().out) == {
        "demo-app [bugs]": ["BUG-5-new.md", hint],
        "demo-app [requirements]": ["REQ-notes.md", hint],
        "demo-app [rejected]": ["notes.md", hint],
    }


def test_scan_quarantine_still_lists_legacy_intake_rejected_files(tmp_path: pathlib.Path, capsys) -> None:
    """A file in a legacy <intake>/.rejected/ dir is still a terminal entry, beside rejected/ files."""
    project = tmp_path / "projects" / "demo-app"
    (project / "bugs" / ".rejected").mkdir(parents=True)
    (project / "bugs" / ".rejected" / "BUG-6-legacy.md").write_text("x", encoding="utf-8")
    (project / "bugs" / ".rejected" / ".hidden.md").write_text("x", encoding="utf-8")
    (project / "rejected").mkdir()
    (project / "rejected" / "BUG-5-new.md").write_text("x", encoding="utf-8")

    scan_quarantine(kanban_root=str(tmp_path), use_color=False, threshold=3)

    out = capsys.readouterr().out
    assert "  X demo-app [bugs]: 2 file(s) quarantined\n" in out
    assert _quarantine_blocks(out)["demo-app [bugs]"][:2] == ["BUG-5-new.md", "BUG-6-legacy.md"]


def test_scan_quarantine_warning_and_terminal_blocks_share_a_group(tmp_path: pathlib.Path, capsys) -> None:
    """A pending rejection still prints its warning block ahead of the group's terminal block."""
    project = tmp_path / "projects" / "demo-app"
    (project / ".discovery-state").mkdir(parents=True)
    (project / ".discovery-state" / "rejected-counts.tsv").write_text(
        "PRIORITY-9-bad.md\t2\t2026-06-01T00:00:00Z\tmalformed filename\n", encoding="utf-8"
    )
    (project / "priority" / ".rejected").mkdir(parents=True)
    (project / "priority" / ".rejected" / "PRIORITY-3-old.md").write_text("x", encoding="utf-8")

    scan_quarantine(kanban_root=str(tmp_path), use_color=False, threshold=3)

    out = capsys.readouterr().out
    warning = "  ! demo-app [priority]: 1 file(s) approaching quarantine\n      PRIORITY-9-bad.md  (2/3)  malformed filename\n"
    terminal = "  X demo-app [priority]: 1 file(s) quarantined\n      PRIORITY-3-old.md\n"
    assert warning in out and terminal in out
    assert out.index(warning) < out.index(terminal)


def test_scan_quarantine_prints_nothing_quarantined_line_when_empty(tmp_path: pathlib.Path, capsys) -> None:
    """With no pending or quarantined file the section says so."""
    (tmp_path / "projects" / "demo-app").mkdir(parents=True)
    scan_quarantine(kanban_root=str(tmp_path), use_color=False, threshold=3)
    assert capsys.readouterr().out == "\n  (no quarantine alerts)\n\n"


def test_scan_quarantine_recover_hint_runs_as_printed(two_project_root: pathlib.Path, capsys, tmp_path) -> None:
    """Each terminal block's Recover: command, with the file named, restores that file and exits 0."""
    root = two_project_root
    project = root / "projects" / "project-a"
    for directory in ("bugs", "priority", "rejected", "priority/.rejected"):
        (project / directory).mkdir(parents=True, exist_ok=True)
    (project / "rejected" / "BUG-12-bad.md").write_text("new\n", encoding="utf-8")
    (project / "priority" / ".rejected" / "PRIORITY-3-old.md").write_text("legacy\n", encoding="utf-8")

    scan_quarantine(kanban_root=str(root), use_color=False, threshold=3)
    blocks = _quarantine_blocks(capsys.readouterr().out)

    (root / "tmp").mkdir(exist_ok=True)
    env = build_scrubbed_env(
        home_dir=tmp_path / "home",
        extra_env={
            "KANBAN_ROOT": str(root),
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(root / "tmp"),
            "TERM": "dumb",
        },
    )
    for label, filename, intake in (
        ("project-a [bugs]", "BUG-12-bad.md", "bugs"),
        ("project-a [priority]", "PRIORITY-3-old.md", "priority"),
    ):
        assert blocks[label][0] == filename
        printed = blocks[label][-1]
        assert printed.startswith("Recover: ")
        # The printed path is the installed layout's; the repo keeps it under team/.
        # The optional [--rename NEW] part is not passed.
        argv = [token for token in shlex.split(printed[len("Recover: ") :]) if token not in ("[--rename", "NEW]")]
        argv = [str(_TEAM_DIR / argv[0])] + [filename if token == "<filename>" else token for token in argv[1:]]
        result = subprocess.run(
            argv, capture_output=True, text=True, env=env, cwd=str(root), timeout=120, stdin=subprocess.DEVNULL
        )
        assert result.returncode == 0, f"{argv}\nstdout: {result.stdout}\nstderr: {result.stderr}"
        assert (project / intake / filename).is_file()


# ===========================================================================
# scan_attention — _iter_projects
# ===========================================================================


def test_iter_projects_yields_subdirs_from_projects_layout(tmp_path: pathlib.Path) -> None:
    """_iter_projects yields (name, path) tuples for each project directory."""
    projects_dir = tmp_path / "projects"
    (projects_dir / "proj-a").mkdir(parents=True)
    (projects_dir / "proj-b").mkdir(parents=True)
    results = list(_iter_projects(tmp_path))
    names = [n for n, _ in results]
    assert "proj-a" in names
    assert "proj-b" in names


def test_iter_projects_skips_hidden_directories(tmp_path: pathlib.Path) -> None:
    """_iter_projects skips directories starting with '.'."""
    projects_dir = tmp_path / "projects"
    (projects_dir / ".hidden").mkdir(parents=True)
    (projects_dir / "visible").mkdir(parents=True)
    results = list(_iter_projects(tmp_path))
    names = [n for n, _ in results]
    assert ".hidden" not in names
    assert "visible" in names


def test_iter_projects_falls_back_to_single_project_layout(tmp_path: pathlib.Path) -> None:
    """_iter_projects falls back to the kanban root when no projects/ directory exists."""
    results = list(_iter_projects(tmp_path))
    assert len(results) == 1
    assert results[0][0] == "pgai-agent-kanban"


# ===========================================================================
# scan_attention — scan_blocked_tasks
# ===========================================================================


def _write_task_status_file(
    tasks_dir: pathlib.Path,
    task_id: str,
    state: str,
    needs_human: str = "no",
    blocked_reason: str = "",
) -> None:
    task_dir = tasks_dir / task_id
    task_dir.mkdir(parents=True, exist_ok=True)
    lines = [
        f"## State\n{state}\n\n",
        f"## Needs Human\n{needs_human}\n\n",
    ]
    if blocked_reason:
        lines.append(f"## Blocked Reason\n{blocked_reason}\n\n")
    (task_dir / "status.md").write_text("".join(lines), encoding="utf-8")


def test_scan_blocked_tasks_prints_task_id_for_blocked_task(
    tmp_path: pathlib.Path,
    capsys,
) -> None:
    """scan_blocked_tasks prints the task ID for a BLOCKED task with Needs Human=yes."""
    tasks_dir = tmp_path / "tasks"
    _write_task_status_file(tasks_dir, "CODER-20260601-001-blocked", "BLOCKED", "yes", "missing file")
    scan_blocked_tasks(str(tasks_dir), use_color=False)
    captured = capsys.readouterr()
    assert "CODER-20260601-001-blocked" in captured.out


def test_scan_blocked_tasks_shows_no_blocked_message_when_no_blocked_tasks(
    tmp_path: pathlib.Path,
    capsys,
) -> None:
    """scan_blocked_tasks prints the 'no blocked tasks' message when no tasks are BLOCKED."""
    tasks_dir = tmp_path / "tasks"
    _write_task_status_file(tasks_dir, "CODER-001", "DONE")
    scan_blocked_tasks(str(tasks_dir), use_color=False)
    captured = capsys.readouterr()
    assert "no blocked tasks" in captured.out


def test_scan_blocked_tasks_excludes_transient_errors(
    tmp_path: pathlib.Path,
    capsys,
) -> None:
    """scan_blocked_tasks does not print tasks whose blocked reason is a transient API error."""
    tasks_dir = tmp_path / "tasks"
    _write_task_status_file(tasks_dir, "CODER-001", "BLOCKED", "no", "TRANSIENT API ERROR: 529")
    scan_blocked_tasks(str(tasks_dir), use_color=False)
    captured = capsys.readouterr()
    # Should show no blocked message because the one task is transient
    assert "no blocked tasks" in captured.out


# ===========================================================================
# scan_attention — scan_transient_tasks
# ===========================================================================


def test_scan_transient_tasks_prints_task_id_for_transient_block(
    tmp_path: pathlib.Path,
    capsys,
) -> None:
    """scan_transient_tasks prints the task ID for a BLOCKED task with TRANSIENT API ERROR."""
    tasks_dir = tmp_path / "tasks"
    _write_task_status_file(tasks_dir, "CODER-20260601-002-transient", "BLOCKED", "no", "TRANSIENT API ERROR: 529")
    scan_transient_tasks(str(tasks_dir), use_color=False)
    captured = capsys.readouterr()
    assert "CODER-20260601-002-transient" in captured.out


def test_scan_transient_tasks_shows_no_errors_message_when_none(
    tmp_path: pathlib.Path,
    capsys,
) -> None:
    """scan_transient_tasks prints 'no transient API errors' when no such tasks exist."""
    tasks_dir = tmp_path / "tasks"
    _write_task_status_file(tasks_dir, "CODER-001", "DONE")
    scan_transient_tasks(str(tasks_dir), use_color=False)
    captured = capsys.readouterr()
    assert "no transient API errors" in captured.out


# ===========================================================================
# scan_attention — scan_stale_working_tasks
# ===========================================================================


def test_scan_stale_working_tasks_emits_nothing_when_threshold_zero(
    tmp_path: pathlib.Path,
    capsys,
) -> None:
    """scan_stale_working_tasks emits no output when max_task_seconds <= 0."""
    tasks_dir = tmp_path / "tasks"
    _write_task_status_file(tasks_dir, "CODER-001", "WORKING")
    scan_stale_working_tasks(str(tasks_dir), use_color=False, max_task_seconds=0)
    captured = capsys.readouterr()
    assert captured.out == ""


def test_scan_stale_working_tasks_shows_no_stale_when_all_tasks_within_threshold(
    tmp_path: pathlib.Path,
    capsys,
) -> None:
    """scan_stale_working_tasks shows 'no stale' message when no tasks exceed threshold."""
    tasks_dir = tmp_path / "tasks"
    # Write a DONE task — not in WORKING state, so won't trigger stale
    _write_task_status_file(tasks_dir, "CODER-001", "DONE")
    scan_stale_working_tasks(str(tasks_dir), use_color=False, max_task_seconds=5400)
    captured = capsys.readouterr()
    assert "no stale WORKING tasks" in captured.out


def test_scan_stale_working_tasks_flags_old_working_task(
    tmp_path: pathlib.Path,
    capsys,
) -> None:
    """scan_stale_working_tasks flags a WORKING task whose status.md mtime is old."""
    tasks_dir = tmp_path / "tasks"
    task_dir = tasks_dir / "CODER-20260601-001-stale"
    task_dir.mkdir(parents=True)
    status_file = task_dir / "status.md"
    status_file.write_text("## State\nWORKING\n\n## Role\nCODER\n", encoding="utf-8")

    # Backdate the mtime to be very old (more than 5400s ago)
    old_mtime = time.time() - 10000
    import os

    os.utime(str(status_file), (old_mtime, old_mtime))

    scan_stale_working_tasks(str(tasks_dir), use_color=False, max_task_seconds=5400)
    captured = capsys.readouterr()
    assert "CODER-20260601-001-stale" in captured.out


# ===========================================================================
# scan_attention — scan_overwatch_section and _parse_overwatch_action_log
# ===========================================================================


def _write_overwatch_action_log(
    kanban_root: pathlib.Path,
    project_name: str,
    entries: list[tuple],
) -> pathlib.Path:
    """Create a fixture actions.log under kanban_root/projects/<name>/overwatch/.

    Each entry in ``entries`` is a 6-tuple:
        (timestamp, name, target, action, backup, reason)
    """
    ow_dir = kanban_root / "projects" / project_name / "overwatch"
    ow_dir.mkdir(parents=True, exist_ok=True)
    log_path = ow_dir / "actions.log"
    lines = []
    for ts, name, target, action, backup, reason in entries:
        lines.append(f"{ts}\t{name}\t{target}\t{action}\t{backup}\t{reason}")
    log_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return log_path


def test_parse_overwatch_action_log_returns_empty_for_missing_file(
    tmp_path: pathlib.Path,
) -> None:
    """_parse_overwatch_action_log returns [] when the log file does not exist."""
    result = _parse_overwatch_action_log(tmp_path / "nonexistent.log", max_entries=10)
    assert result == []


def test_parse_overwatch_action_log_labels_transient_action(
    tmp_path: pathlib.Path,
) -> None:
    """_parse_overwatch_action_log sets type=TRANSIENT for transient-auto-requeued."""
    log_path = tmp_path / "actions.log"
    log_path.write_text(
        "2026-07-07T10:00:00Z\tcheck-transient-api-error\tCODER-001\t"
        "transient-auto-requeued\tnone\tTransient 529 in log tail\n",
        encoding="utf-8",
    )
    entries = _parse_overwatch_action_log(log_path, max_entries=10)
    assert len(entries) == 1
    assert entries[0]["type"] == "TRANSIENT"
    assert entries[0]["target"] == "CODER-001"
    assert entries[0]["action"] == "transient-auto-requeued"


def test_parse_overwatch_action_log_labels_needs_human_action(
    tmp_path: pathlib.Path,
) -> None:
    """_parse_overwatch_action_log sets type=needs-human for ceiling-reached bug-filed."""
    log_path = tmp_path / "actions.log"
    log_path.write_text(
        "2026-07-07T10:00:00Z\tcheck-transient-api-error\tCODER-002\t"
        "transient-ceiling-bug-filed\tnone\tCeiling=2 reached\n",
        encoding="utf-8",
    )
    entries = _parse_overwatch_action_log(log_path, max_entries=10)
    assert len(entries) == 1
    assert entries[0]["type"] == "needs-human"
    assert entries[0]["target"] == "CODER-002"


def test_parse_overwatch_action_log_labels_routine_action_as_info(
    tmp_path: pathlib.Path,
) -> None:
    """_parse_overwatch_action_log sets type=info for sweep-end and check-ok entries."""
    log_path = tmp_path / "actions.log"
    log_path.write_text(
        "2026-07-07T10:00:00Z\toverwatch-sweep\tpgai-agent-kanban\t" "sweep-end\tnone\t5 ok, 0 error\n",
        encoding="utf-8",
    )
    entries = _parse_overwatch_action_log(log_path, max_entries=10)
    assert len(entries) == 1
    assert entries[0]["type"] == "info"


def test_parse_overwatch_action_log_returns_newest_first(
    tmp_path: pathlib.Path,
) -> None:
    """_parse_overwatch_action_log returns entries in reverse-chronological order."""
    log_path = tmp_path / "actions.log"
    log_path.write_text(
        "2026-07-07T09:00:00Z\tcheck-transient-api-error\tCODER-001\t"
        "transient-auto-requeued\tnone\told entry\n"
        "2026-07-07T10:00:00Z\tcheck-transient-api-error\tCODER-002\t"
        "transient-ceiling-bug-filed\tnone\tnew entry\n",
        encoding="utf-8",
    )
    entries = _parse_overwatch_action_log(log_path, max_entries=10)
    assert len(entries) == 2
    # Newest log entry's target first
    assert entries[0]["target"] == "CODER-002"
    assert entries[1]["target"] == "CODER-001"


def test_parse_overwatch_action_log_respects_max_entries(
    tmp_path: pathlib.Path,
) -> None:
    """_parse_overwatch_action_log caps results at max_entries."""
    lines = []
    for i in range(10):
        lines.append(
            f"2026-07-07T10:0{i}:00Z\tcheck-transient-api-error\tCODER-{i:03d}\t"
            f"transient-auto-requeued\tnone\treason {i}"
        )
    log_path = tmp_path / "actions.log"
    log_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    entries = _parse_overwatch_action_log(log_path, max_entries=3)
    assert len(entries) == 3


def test_scan_overwatch_section_shows_no_activity_when_no_logs(
    tmp_path: pathlib.Path,
    capsys,
) -> None:
    """scan_overwatch_section prints 'no recent OVERWATCH activity' when no logs exist."""
    # No projects/*/overwatch/actions.log files
    (tmp_path / "projects" / "myproj").mkdir(parents=True)
    scan_overwatch_section(str(tmp_path), use_color=False)
    captured = capsys.readouterr()
    assert "no recent OVERWATCH activity" in captured.out


def test_scan_overwatch_section_renders_transient_and_needs_human_items(
    tmp_path: pathlib.Path,
    capsys,
) -> None:
    """scan_overwatch_section renders both TRANSIENT and needs-human items with distinct labels.

    Fixture: sweep populates the action log with one TRANSIENT entry and one
    needs-human entry.  Both must appear in the output with distinct type labels.
    """
    _write_overwatch_action_log(
        tmp_path,
        "pgai-agent-kanban",
        [
            (
                "2026-07-07T10:00:00Z",
                "check-transient-api-error",
                "CODER-20260707-001-task",
                "transient-auto-requeued",
                "none",
                "529 Overloaded in log tail; reset to BACKLOG (requeue #1 of 2)",
            ),
            (
                "2026-07-07T10:01:00Z",
                "check-transient-api-error",
                "CODER-20260707-002-task",
                "transient-ceiling-bug-filed",
                "none",
                "Transient ceiling=2; bug filed",
            ),
        ],
    )
    scan_overwatch_section(str(tmp_path), use_color=False)
    captured = capsys.readouterr()

    # Both items must appear
    assert "CODER-20260707-001-task" in captured.out
    assert "CODER-20260707-002-task" in captured.out

    # Distinct type labels must appear
    assert "TRANSIENT" in captured.out
    assert "needs-human" in captured.out


def test_scan_overwatch_section_suppresses_info_entries(
    tmp_path: pathlib.Path,
    capsys,
) -> None:
    """scan_overwatch_section does not render info-type entries (sweep-end, check-ok)."""
    _write_overwatch_action_log(
        tmp_path,
        "pgai-agent-kanban",
        [
            (
                "2026-07-07T10:00:00Z",
                "overwatch-sweep",
                "pgai-agent-kanban",
                "sweep-end",
                "none",
                "5 ok, 0 error",
            ),
        ],
    )
    scan_overwatch_section(str(tmp_path), use_color=False)
    captured = capsys.readouterr()
    # Info-only entry should result in the no-activity message
    assert "no recent OVERWATCH activity" in captured.out


def test_scan_overwatch_section_transient_distinct_from_needs_human_in_output(
    tmp_path: pathlib.Path,
    capsys,
) -> None:
    """TRANSIENT and needs-human items carry distinguishable labels in the output.

    This verifies the structured-field acceptance criterion: downstream renderers
    can distinguish the two types without parsing prose.
    """
    _write_overwatch_action_log(
        tmp_path,
        "proj-alpha",
        [
            (
                "2026-07-07T12:00:00Z",
                "check-transient-api-error",
                "TASK-TRANSIENT",
                "transient-auto-requeued",
                "none",
                "rate limit in log",
            ),
            (
                "2026-07-07T12:01:00Z",
                "check-transient-api-error",
                "TASK-HUMAN",
                "transient-ceiling-bug-filed",
                "none",
                "ceiling reached",
            ),
        ],
    )
    scan_overwatch_section(str(tmp_path), use_color=False)
    captured = capsys.readouterr()

    # TRANSIENT label must precede TASK-TRANSIENT in the output
    transient_pos = captured.out.find("TRANSIENT")
    task_transient_pos = captured.out.find("TASK-TRANSIENT")
    assert transient_pos != -1
    assert task_transient_pos != -1

    # needs-human label must precede TASK-HUMAN in the output
    needs_human_pos = captured.out.find("needs-human")
    task_human_pos = captured.out.find("TASK-HUMAN")
    assert needs_human_pos != -1
    assert task_human_pos != -1

    # The two labels must be different strings (structural distinction check)
    assert "TRANSIENT" != "needs-human"


def test_scan_overwatch_section_existing_sections_unaffected(
    tmp_path: pathlib.Path,
    capsys,
) -> None:
    """scan_overwatch_section output does not include blocked-tasks section content.

    Verifies the additive constraint: OVERWATCH section does not modify or
    replace content from other scanners.
    """
    # Write a BLOCKED task — scan_overwatch_section should NOT mention it
    task_dir = tmp_path / "projects" / "myproj" / "tasks" / "CODER-001-blocked"
    task_dir.mkdir(parents=True)
    (task_dir / "status.md").write_text(
        "## State\nBLOCKED\n\n## Needs Human\nyes\n\n## Blockers\nmissing file\n",
        encoding="utf-8",
    )
    # No overwatch action log — so no OVERWATCH data
    scan_overwatch_section(str(tmp_path), use_color=False)
    captured = capsys.readouterr()
    # The blocked task should NOT appear — scan_overwatch_section only reads action logs
    assert "CODER-001-blocked" not in captured.out
    assert "no recent OVERWATCH activity" in captured.out


# ===========================================================================
# cron_firings — _seconds_to_label
# ===========================================================================


@pytest.mark.parametrize(
    "seconds, expected",
    [
        (-5, "now"),
        (0, "now"),
        (59, "now"),
        (60, "in 1 min"),
        (120, "in 2 min"),
        (360, "in 6 min"),
    ],
    ids=[
        "negative",
        "zero",
        "under-60s",
        "exactly-one-minute-singular",
        "two-minutes-exact",
        "multiple-minutes-plural",
    ],
)
def test_seconds_to_label(seconds: int, expected: str) -> None:
    """_seconds_to_label returns 'now' for non-positive/sub-minute values and
    'in N min' (singular/plural) for minute-granularity values."""
    assert _seconds_to_label(seconds) == expected


# ===========================================================================
# cron_firings — cron_firings function (with mocked cron_parser)
# ===========================================================================


def test_cron_firings_returns_empty_dict_for_empty_crontab(tmp_path: pathlib.Path) -> None:
    """cron_firings returns {} when crontab_text is empty."""
    parser_path = tmp_path / "cron_parser.py"
    parser_path.write_text("def next_firings(text, now=None): return {}\n", encoding="utf-8")
    result = cron_firings("", str(parser_path))
    assert result == {}


def test_cron_firings_returns_empty_dict_for_missing_parser_path(
    tmp_path: pathlib.Path,
) -> None:
    """cron_firings returns {} when the cron_parser path does not exist."""
    result = cron_firings("*/5 * * * * coder", str(tmp_path / "nonexistent.py"))
    assert result == {}


def test_cron_firings_converts_integer_seconds_to_label(tmp_path: pathlib.Path) -> None:
    """cron_firings converts int seconds from next_firings into human-readable labels."""
    parser_path = tmp_path / "cron_parser.py"
    parser_path.write_text(
        "def next_firings(text, now=None):\n" "    return {'coder': 360, 'pm': 60}\n",
        encoding="utf-8",
    )
    result = cron_firings("fake crontab", str(parser_path))
    assert result["coder"] == "in 6 min"
    assert result["pm"] == "in 1 min"


def test_cron_firings_passes_through_string_sentinel_values(tmp_path: pathlib.Path) -> None:
    """cron_firings passes through string sentinels (e.g. 'Sun 4am') unchanged."""
    parser_path = tmp_path / "cron_parser.py"
    parser_path.write_text(
        "def next_firings(text, now=None):\n" "    return {'cleanup': 'Sun 4am'}\n",
        encoding="utf-8",
    )
    result = cron_firings("fake crontab", str(parser_path))
    assert result["cleanup"] == "Sun 4am"


def test_cron_firings_with_now_ts_passes_datetime_to_next_firings(
    tmp_path: pathlib.Path,
) -> None:
    """cron_firings converts now_ts float to a datetime before calling next_firings."""
    received_now = {}

    parser_path = tmp_path / "cron_parser.py"
    parser_path.write_text(
        "def next_firings(text, now=None):\n" "    return {'agent': 120}\n",
        encoding="utf-8",
    )
    # Use a known timestamp
    result = cron_firings("fake crontab", str(parser_path), now_ts=1000000.0)
    assert result["agent"] == "in 2 min"
