"""
test_config_loader_key_validation.py
====================================
Unit tests for the whole-file validation team/scripts/lib/config_loader.sh's
load_config() performs before it reads a single value:

  - Every [wake] integer key must be decimal digits only. A unit suffix
    ("300s"), stray text, or a non-numeric environment override refuses
    dual-channel (stable error key, message naming the key and value,
    runnable remedy) so no wake reaches bash arithmetic with a non-number.
    A blank value reads as absent and takes the key's default.
  - Every [overwatch] runaway_* threshold present in the file must be a
    whole number (0 turns the counter off); anything else refuses
    dual-channel naming the key, in a kanban.cfg or a project.cfg alike.
  - A key the Key Registry does not list under a known section, or a
    section it does not list at all, produces one WARNING naming the
    nearest known key or section — and never refuses.
  - [providers] llm_thinking_enabled is checked once at load: a value other
    than true or false draws one WARNING naming the key, the value and the
    accepted values, and one operator inbox entry that a second load does
    not repeat, and the load still succeeds.
  - [providers] prompt_files reads through config_prompt_files_enabled:
    absent, empty and true print true, false prints false. Any other value
    draws one WARNING per process (one wake batch) naming the key and the
    value, leaves no operator inbox entry, and reads as true.
  - [wake] fetch_every_pass must be true or false; any other value, in the
    file or in a FETCH_EVERY_PASS environment override, refuses
    dual-channel under its own stable error key.
  - [dashboard] redraw_on_change, slow_refresh_seconds and
    full_repaint_seconds are known keys; a wrong-type value of one loads
    with no warning and is exported as written, as status_max_width is.
  - [dashboard] pane_debug_log_max_bytes is a known key.
  - [docker] shell_prompt is a known key.
  - [wake] stop_file resolves as the wake reads it (config_wake_stop_file):
    the environment, then the file, then <kanban root>/STOP, and
    STOP_FILE_SOURCE records which of the three gave it; a STOP_FILE a
    previous load_config exported keeps that load's source.
  - Every load_config, config_startup_prelude and config_export_tunables
    case of tests/fixtures/config_loader_sandbox.py -- kanban.cfg_example,
    a CRLF file with duplicate sections and keys, keys above the first
    header, inline comments and quoted values, and every message the load
    prints -- exports, prints and exits exactly as its checked-in golden
    says; a name set in the environment is the one exported; the call
    leaves no load scope open, so a later read sees a config edit; and,
    counted under strace, the call starts one awk for the file it reads and
    no tr or dirname.
  - The shipped kanban.cfg_example loads with no such warning, and the
    human-readable Key Registry comment agrees with its machine-readable
    twin _CONFIG_LOADER_KNOWN_KEYS, so neither can drift from the other
    unnoticed.

Tests invoke config_loader.sh via subprocess (bash -c "source ... && ..."),
matching test_config_loader_release_posture_keys.py, so the fixtures
exercise the real production shell code rather than a reimplementation.
"""

from __future__ import annotations

import os
import pathlib
import re
import subprocess

import pytest

from pgai_agent_kanban.reports.process_starts import summarise
from tests.fixtures.binary_guard import require_binary
from tests.fixtures.config_loader_sandbox import (
    CASES,
    ENV_WINS,
    build_sandbox,
    case_env,
    describe_mismatch,
    load_goldens,
    run_call,
    run_case,
)

_TEAM_DIR = pathlib.Path(__file__).parent.parent.parent  # team/
_REPO_ROOT = _TEAM_DIR.parent
_CONFIG_LOADER = _TEAM_DIR / "scripts" / "lib" / "config_loader.sh"
_CFG_EXAMPLE = _REPO_ROOT / "kanban.cfg_example"

_ERROR_KEY = "config_loader.wake.not_an_integer"


def _run_bash(script: str, env: dict[str, str], timeout: int = 20) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["bash", "-c", script],
        capture_output=True,
        text=True,
        env=env,
        timeout=timeout,
    )


def _base_env(**overrides: str) -> dict[str, str]:
    """The real environment (PATH, temp dir) with any [wake] env overrides
    cleared so a test's own values are the only ones the loader sees."""
    env = dict(os.environ)
    for name in (
        "MAX_TASKS_PER_WAKE",
        "MAX_RUNTIME_SECONDS",
        "PAUSE_BETWEEN_TASKS",
        "PM_MAX_TASKS",
        "MAX_TASK_SECONDS",
        "MAX_PROJECT_SECONDS",
        "KILL_GRACE_SECONDS",
        "DONE_LINGER_SECONDS",
        "TRANSIENT_RETRY_CAP",
        "ZERO_PROGRESS_CAP",
        "BLOCK_STORM_WINDOW",
        "BLOCK_HOLD_CAP",
        "SYSTEMIC_BLOCK_REASONS",
        "LOCK_WAIT_SECONDS",
        "LOCK_STARVATION_FIRINGS",
        "USAGE_LIMIT_PAUSE_SECONDS",
        "IDLE_FULL_PASS_MINUTES",
        "REMOTE_TIMEOUT_SECONDS",
        "FETCH_EVERY_PASS",
        "STOP_FILE",
        "STOP_FILE_SOURCE",
        "DASHBOARD_STATUS_GLYPH",
        "PGAI_DASHBOARD_STATUS_MAX_WIDTH",
        "PGAI_DASHBOARD_REDRAW_ON_CHANGE",
        "PGAI_DASHBOARD_SLOW_REFRESH_SECONDS",
        "PGAI_DASHBOARD_FULL_REPAINT_SECONDS",
    ):
        env.pop(name, None)
    env.update(overrides)
    return env


def _write_cfg(path: pathlib.Path, text: str) -> pathlib.Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _load_config(
    cfg_file: pathlib.Path, *export_vars: str, env: dict[str, str] | None = None
) -> subprocess.CompletedProcess:
    """Run load_config against cfg_file, echoing each named exported variable
    as NAME=[value] on success so a test can assert the resolved value."""
    script = f"source {str(_CONFIG_LOADER)!r} && load_config {str(cfg_file)!r}"
    for var in export_vars:
        script += f' && echo "{var}=[${{{var}:-}}]"'
    return _run_bash(script, env or _base_env())


def _contract(stderr: str) -> dict[str, str]:
    """The three dual-channel fields from a refusal's stderr."""
    fields: dict[str, str] = {}
    for line in stderr.splitlines():
        m = re.match(r"^(error|message|remedy):\s+(.*)$", line)
        if m:
            fields[m.group(1)] = m.group(2)
    return fields


# ---------------------------------------------------------------------------
# [wake] integer keys refuse anything but digits
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "key, value",
    [
        ("max_runtime_seconds", "300s"),
        ("max_tasks_per_wake", "five"),
        ("pause_between_tasks", "-5"),
        ("pm_max_tasks", "1.5"),
        ("max_task_seconds", "90m"),
        ("max_project_seconds", "4h"),
        ("kill_grace_seconds", "30 seconds"),
        ("done_linger_seconds", "2m"),
        ("transient_retry_cap", "3x"),
        ("zero_progress_cap", "three"),
        ("block_storm_window", "1h"),
        ("block_hold_cap", "60m"),
        ("usage_limit_pause_seconds", "1h"),
        ("lock_wait_seconds", "90m"),
        ("lock_starvation_firings", "three"),
        ("idle_full_pass_minutes", "10m"),
        ("remote_timeout_seconds", "1.5"),
    ],
)
def test_non_numeric_wake_key_refuses_dual_channel(tmp_path: pathlib.Path, key: str, value: str) -> None:
    """Every [wake] integer key refuses a non-digit value with the stable
    error key, a message naming key and value, and a remedy naming the file."""
    cfg = _write_cfg(tmp_path / "kanban.cfg", f"[wake]\n{key} = {value}\n")
    result = _load_config(cfg)
    assert result.returncode != 0, result.stderr
    fields = _contract(result.stderr)
    assert fields.get("error") == _ERROR_KEY, result.stderr
    assert key in fields["message"] and f"'{value}'" in fields["message"], fields["message"]
    assert str(cfg) in fields["remedy"] and key in fields["remedy"], fields["remedy"]
    assert "<" not in fields["remedy"], "remedy must be runnable as printed"


@pytest.mark.parametrize(
    "key, value, default",
    [
        ("max_runtime_seconds", "300s", "14400"),
        ("max_runtime_seconds", "six-hours", "14400"),
        ("max_task_seconds", "90m", "5400"),
        ("lock_wait_seconds", "90m", "120"),
    ],
)
def test_refusal_remedy_writes_the_keys_default_never_the_digits_it_found(
    tmp_path: pathlib.Path, key: str, value: str, default: str
) -> None:
    """'90m' is not 90 seconds: the remedy writes the key's default whatever
    digits the value starts with."""
    cfg = _write_cfg(tmp_path / "kanban.cfg", f"[wake]\n{key} = {value}\n")
    fields = _contract(_load_config(cfg).stderr)
    assert f"{key} = {default}/" in fields["remedy"], fields["remedy"]


def test_refusal_remedy_is_runnable_and_leaves_the_key_at_its_default(tmp_path: pathlib.Path) -> None:
    """Pasting the printed remedy into a shell makes the same config load,
    with the key holding its default."""
    cfg = _write_cfg(tmp_path / "kanban.cfg", "[wake]\n  max_task_seconds   =  90m\n")
    fields = _contract(_load_config(cfg).stderr)
    fixed = _run_bash(fields["remedy"], _base_env())
    assert fixed.returncode == 0, fixed.stderr
    result = _load_config(cfg, "MAX_TASK_SECONDS")
    assert result.returncode == 0, result.stderr
    assert "MAX_TASK_SECONDS=[5400]" in result.stdout
    assert "max_task_seconds = 5400" in cfg.read_text(encoding="utf-8")


def test_non_numeric_environment_override_refuses(tmp_path: pathlib.Path) -> None:
    """An env override wins over the cfg value and is validated the same way;
    the remedy re-exports the variable rather than editing the file."""
    cfg = _write_cfg(tmp_path / "kanban.cfg", "[wake]\nmax_tasks_per_wake = 5\n")
    result = _load_config(cfg, env=_base_env(MAX_TASKS_PER_WAKE="abc"))
    assert result.returncode != 0
    fields = _contract(result.stderr)
    assert fields.get("error") == _ERROR_KEY
    assert "MAX_TASKS_PER_WAKE" in fields["message"] and "'abc'" in fields["message"]
    assert fields["remedy"] == "export MAX_TASKS_PER_WAKE=5", fields["remedy"]


def test_inline_comment_and_crlf_no_longer_reach_the_integer_check(tmp_path: pathlib.Path) -> None:
    """The bug's reproduction ('300 # five min') and a CRLF file both load
    with the numeric value alone."""
    cfg = _write_cfg(tmp_path / "kanban.cfg", "[wake]\nmax_runtime_seconds = 300 # five min\n")
    result = _load_config(cfg, "MAX_RUNTIME_SECONDS")
    assert result.returncode == 0, result.stderr
    assert "MAX_RUNTIME_SECONDS=[300]" in result.stdout

    crlf = tmp_path / "crlf.cfg"
    crlf.write_bytes(b"[wake]\r\nmax_runtime_seconds = 21600\r\nmax_tasks_per_wake = 2\r\n")
    result = _load_config(crlf, "MAX_RUNTIME_SECONDS", "MAX_TASKS_PER_WAKE", "MAX_PROJECT_SECONDS")
    assert result.returncode == 0, result.stderr
    assert "MAX_RUNTIME_SECONDS=[21600]" in result.stdout
    assert "MAX_TASKS_PER_WAKE=[2]" in result.stdout
    assert "MAX_PROJECT_SECONDS=[21600]" in result.stdout, "project cap defaults to the batch cap"


def test_blank_integer_value_takes_the_default(tmp_path: pathlib.Path) -> None:
    """'max_tasks_per_wake =' with nothing after it reads as absent."""
    cfg = _write_cfg(tmp_path / "kanban.cfg", "[wake]\nmax_tasks_per_wake =\n")
    result = _load_config(cfg, "MAX_TASKS_PER_WAKE")
    assert result.returncode == 0, result.stderr
    assert "MAX_TASKS_PER_WAKE=[5]" in result.stdout


def test_block_storm_window_absent_exports_the_default(tmp_path: pathlib.Path) -> None:
    """With [wake] block_storm_window absent, BLOCK_STORM_WINDOW is 3600."""
    cfg = _write_cfg(tmp_path / "kanban.cfg", "[wake]\nzero_progress_cap = 3\n")
    result = _load_config(cfg, "BLOCK_STORM_WINDOW")
    assert result.returncode == 0, result.stderr
    assert "BLOCK_STORM_WINDOW=[3600]" in result.stdout


def test_block_storm_window_set_value_is_honoured(tmp_path: pathlib.Path) -> None:
    """A configured whole-seconds value is exported as given."""
    cfg = _write_cfg(tmp_path / "kanban.cfg", "[wake]\nblock_storm_window = 900\n")
    result = _load_config(cfg, "BLOCK_STORM_WINDOW")
    assert result.returncode == 0, result.stderr
    assert "BLOCK_STORM_WINDOW=[900]" in result.stdout


def test_block_hold_cap_absent_exports_the_default(tmp_path: pathlib.Path) -> None:
    """With [wake] block_hold_cap absent, BLOCK_HOLD_CAP is 3600."""
    cfg = _write_cfg(tmp_path / "kanban.cfg", "[wake]\nzero_progress_cap = 3\n")
    result = _load_config(cfg, "BLOCK_HOLD_CAP")
    assert result.returncode == 0, result.stderr
    assert "BLOCK_HOLD_CAP=[3600]" in result.stdout


def test_block_hold_cap_set_value_is_honoured(tmp_path: pathlib.Path) -> None:
    """A configured whole-seconds cap is exported as given."""
    cfg = _write_cfg(tmp_path / "kanban.cfg", "[wake]\nblock_hold_cap = 1800\n")
    result = _load_config(cfg, "BLOCK_HOLD_CAP")
    assert result.returncode == 0, result.stderr
    assert "BLOCK_HOLD_CAP=[1800]" in result.stdout


def test_usage_limit_pause_seconds_absent_exports_the_default(tmp_path: pathlib.Path) -> None:
    """With [wake] usage_limit_pause_seconds absent, USAGE_LIMIT_PAUSE_SECONDS is 3600."""
    cfg = _write_cfg(tmp_path / "kanban.cfg", "[wake]\nzero_progress_cap = 3\n")
    result = _load_config(cfg, "USAGE_LIMIT_PAUSE_SECONDS")
    assert result.returncode == 0, result.stderr
    assert "USAGE_LIMIT_PAUSE_SECONDS=[3600]" in result.stdout


def test_usage_limit_pause_seconds_set_value_is_honoured(tmp_path: pathlib.Path) -> None:
    cfg = _write_cfg(tmp_path / "kanban.cfg", "[wake]\nusage_limit_pause_seconds = 900\n")
    result = _load_config(cfg, "USAGE_LIMIT_PAUSE_SECONDS")
    assert result.returncode == 0, result.stderr
    assert "USAGE_LIMIT_PAUSE_SECONDS=[900]" in result.stdout


def test_block_storm_window_environment_override_wins(tmp_path: pathlib.Path) -> None:
    """An already-exported BLOCK_STORM_WINDOW outranks the cfg value, the
    same precedence every other [wake] integer follows."""
    cfg = _write_cfg(tmp_path / "kanban.cfg", "[wake]\nblock_storm_window = 900\n")
    result = _load_config(cfg, "BLOCK_STORM_WINDOW", env=_base_env(BLOCK_STORM_WINDOW="120"))
    assert result.returncode == 0, result.stderr
    assert "BLOCK_STORM_WINDOW=[120]" in result.stdout


@pytest.mark.parametrize(
    "key, env_name, default",
    [
        ("lock_wait_seconds", "LOCK_WAIT_SECONDS", "120"),
        ("lock_starvation_firings", "LOCK_STARVATION_FIRINGS", "3"),
        ("done_linger_seconds", "DONE_LINGER_SECONDS", "120"),
    ],
)
def test_lock_wait_keys_absent_or_empty_take_their_defaults(
    tmp_path: pathlib.Path, key: str, env_name: str, default: str
) -> None:
    """An absent key and an empty value both resolve to the key's default."""
    absent = _write_cfg(tmp_path / "absent.cfg", "[wake]\nmax_tasks_per_wake = 5\n")
    result = _load_config(absent, env_name)
    assert result.returncode == 0, result.stderr
    assert f"{env_name}=[{default}]" in result.stdout

    empty = _write_cfg(tmp_path / "empty.cfg", f"[wake]\n{key} =\n")
    result = _load_config(empty, env_name)
    assert result.returncode == 0, result.stderr
    assert f"{env_name}=[{default}]" in result.stdout
    assert "WARNING" not in result.stderr, result.stderr


def test_lock_wait_keys_set_values_are_honoured(tmp_path: pathlib.Path) -> None:
    """Configured whole numbers, 0 included, are exported as given."""
    cfg = _write_cfg(tmp_path / "kanban.cfg", "[wake]\nlock_wait_seconds = 0\nlock_starvation_firings = 5\n")
    result = _load_config(cfg, "LOCK_WAIT_SECONDS", "LOCK_STARVATION_FIRINGS")
    assert result.returncode == 0, result.stderr
    assert "LOCK_WAIT_SECONDS=[0]" in result.stdout
    assert "LOCK_STARVATION_FIRINGS=[5]" in result.stdout


def test_lock_wait_keys_environment_override_wins(tmp_path: pathlib.Path) -> None:
    """An already-exported LOCK_WAIT_SECONDS / LOCK_STARVATION_FIRINGS
    outranks the cfg value -- the operator override
    (`LOCK_WAIT_SECONDS=45 wake-batch.sh ...`) -- even over a cfg that pins
    lock_wait_seconds = 0."""
    cfg = _write_cfg(tmp_path / "kanban.cfg", "[wake]\nlock_wait_seconds = 0\nlock_starvation_firings = 5\n")
    env = _base_env(LOCK_WAIT_SECONDS="45", LOCK_STARVATION_FIRINGS="7")
    result = _load_config(cfg, "LOCK_WAIT_SECONDS", "LOCK_STARVATION_FIRINGS", env=env)
    assert result.returncode == 0, result.stderr
    assert "LOCK_WAIT_SECONDS=[45]" in result.stdout
    assert "LOCK_STARVATION_FIRINGS=[7]" in result.stdout


def test_done_linger_seconds_set_value_and_environment_override(tmp_path: pathlib.Path) -> None:
    """[wake] done_linger_seconds is exported as given, 0 (the rule off)
    included, and an exported DONE_LINGER_SECONDS outranks it."""
    cfg = _write_cfg(tmp_path / "kanban.cfg", "[wake]\ndone_linger_seconds = 0\n")
    result = _load_config(cfg, "DONE_LINGER_SECONDS")
    assert result.returncode == 0, result.stderr
    assert "DONE_LINGER_SECONDS=[0]" in result.stdout
    result = _load_config(cfg, "DONE_LINGER_SECONDS", env=_base_env(DONE_LINGER_SECONDS="45"))
    assert result.returncode == 0, result.stderr
    assert "DONE_LINGER_SECONDS=[45]" in result.stdout


# ---------------------------------------------------------------------------
# [wake] idle skip and remote-contact keys
# ---------------------------------------------------------------------------

_IDLE_REMOTE_KEYS = [
    ("idle_full_pass_minutes", "IDLE_FULL_PASS_MINUTES", "10"),
    ("remote_timeout_seconds", "REMOTE_TIMEOUT_SECONDS", "30"),
    ("fetch_every_pass", "FETCH_EVERY_PASS", "false"),
]
_IDLE_REMOTE_ENV_NAMES = [env_name for _, env_name, _ in _IDLE_REMOTE_KEYS]


@pytest.mark.parametrize(
    "cfg_text",
    [
        "[wake]\nmax_tasks_per_wake = 5\n",
        "[wake]\nidle_full_pass_minutes =\nremote_timeout_seconds =\nfetch_every_pass =\n",
    ],
    ids=["absent", "blank"],
)
def test_idle_and_remote_keys_absent_or_blank_take_their_defaults(tmp_path: pathlib.Path, cfg_text: str) -> None:
    """idle_full_pass_minutes 10, remote_timeout_seconds 30, fetch_every_pass false."""
    cfg = _write_cfg(tmp_path / "kanban.cfg", cfg_text)
    result = _load_config(cfg, *_IDLE_REMOTE_ENV_NAMES)
    assert result.returncode == 0, result.stderr
    for _, env_name, default in _IDLE_REMOTE_KEYS:
        assert f"{env_name}=[{default}]" in result.stdout, result.stdout
    assert "WARNING" not in result.stderr, result.stderr


def test_idle_and_remote_keys_set_values_are_honoured(tmp_path: pathlib.Path) -> None:
    """Configured values, 0 for idle_full_pass_minutes included, are exported as given."""
    cfg = _write_cfg(
        tmp_path / "kanban.cfg",
        "[wake]\nidle_full_pass_minutes = 0\nremote_timeout_seconds = 5\nfetch_every_pass = true\n",
    )
    result = _load_config(cfg, *_IDLE_REMOTE_ENV_NAMES)
    assert result.returncode == 0, result.stderr
    assert "IDLE_FULL_PASS_MINUTES=[0]" in result.stdout
    assert "REMOTE_TIMEOUT_SECONDS=[5]" in result.stdout
    assert "FETCH_EVERY_PASS=[true]" in result.stdout


def test_idle_and_remote_keys_environment_override_wins(tmp_path: pathlib.Path) -> None:
    """An already-exported value outranks the cfg value, as for every [wake] key."""
    cfg = _write_cfg(
        tmp_path / "kanban.cfg",
        "[wake]\nidle_full_pass_minutes = 0\nremote_timeout_seconds = 5\nfetch_every_pass = true\n",
    )
    env = _base_env(IDLE_FULL_PASS_MINUTES="25", REMOTE_TIMEOUT_SECONDS="90", FETCH_EVERY_PASS="false")
    result = _load_config(cfg, *_IDLE_REMOTE_ENV_NAMES, env=env)
    assert result.returncode == 0, result.stderr
    assert "IDLE_FULL_PASS_MINUTES=[25]" in result.stdout
    assert "REMOTE_TIMEOUT_SECONDS=[90]" in result.stdout
    assert "FETCH_EVERY_PASS=[false]" in result.stdout


@pytest.mark.parametrize("value", ["yes", "on", "True", "1"])
def test_fetch_every_pass_other_than_true_or_false_refuses_dual_channel(tmp_path: pathlib.Path, value: str) -> None:
    """A value other than true|false refuses with a runnable remedy that
    makes the same file load, and exports nothing."""
    cfg = _write_cfg(tmp_path / "kanban.cfg", f"[wake]\nfetch_every_pass = {value}\n")
    result = _load_config(cfg, "FETCH_EVERY_PASS")
    assert result.returncode != 0, result.stderr
    assert "FETCH_EVERY_PASS=" not in result.stdout
    fields = _contract(result.stderr)
    assert fields.get("error") == "config_loader.wake.not_a_boolean", result.stderr
    assert "fetch_every_pass" in fields["message"] and f"'{value}'" in fields["message"], fields["message"]
    assert "<" not in fields["remedy"], "remedy must be runnable as printed"

    fixed = _run_bash(fields["remedy"], _base_env())
    assert fixed.returncode == 0, fixed.stderr
    result = _load_config(cfg, "FETCH_EVERY_PASS")
    assert result.returncode == 0, result.stderr
    assert "FETCH_EVERY_PASS=[false]" in result.stdout


def test_fetch_every_pass_environment_override_is_validated(tmp_path: pathlib.Path) -> None:
    """A bad FETCH_EVERY_PASS override refuses; the remedy re-exports it."""
    cfg = _write_cfg(tmp_path / "kanban.cfg", "[wake]\nfetch_every_pass = false\n")
    result = _load_config(cfg, env=_base_env(FETCH_EVERY_PASS="on"))
    assert result.returncode != 0
    fields = _contract(result.stderr)
    assert fields.get("error") == "config_loader.wake.not_a_boolean", result.stderr
    assert "FETCH_EVERY_PASS" in fields["message"] and "'on'" in fields["message"], fields["message"]
    assert fields["remedy"] == "export FETCH_EVERY_PASS=false", fields["remedy"]


def test_lock_wait_seconds_unit_suffix_refuses_with_the_default_as_remedy(tmp_path: pathlib.Path) -> None:
    """'90m' refuses at load and the remedy rewrites the line to the default, 120."""
    cfg = _write_cfg(tmp_path / "kanban.cfg", "[wake]\nlock_wait_seconds = 90m\n")
    result = _load_config(cfg, "LOCK_WAIT_SECONDS")
    assert result.returncode != 0
    assert "LOCK_WAIT_SECONDS=" not in result.stdout
    fields = _contract(result.stderr)
    assert fields.get("error") == _ERROR_KEY, result.stderr
    assert "lock_wait_seconds = 120/" in fields["remedy"], fields["remedy"]


def test_systemic_block_reasons_absent_exports_blank_for_the_reader_default(tmp_path: pathlib.Path) -> None:
    """With [wake] systemic_block_reasons absent, SYSTEMIC_BLOCK_REASONS is
    exported blank: the reader (pgai_agent_kanban.overwatch.block_storm)
    owns the default list, so the loader never carries a second copy."""
    cfg = _write_cfg(tmp_path / "kanban.cfg", "[wake]\nblock_storm_window = 3600\n")
    result = _load_config(cfg, "SYSTEMIC_BLOCK_REASONS")
    assert result.returncode == 0, result.stderr
    assert "SYSTEMIC_BLOCK_REASONS=[]" in result.stdout
    assert "systemic_block_reasons" not in result.stderr


def test_systemic_block_reasons_set_value_is_exported_as_written(tmp_path: pathlib.Path) -> None:
    """A configured list, unknown members included, is exported as written
    and never refused: the reader warns about and drops what it does not
    know, so a typo cannot stop a wake."""
    cfg = _write_cfg(tmp_path / "kanban.cfg", "[wake]\nsystemic_block_reasons = plugin_load_failed, not_a_code\n")
    result = _load_config(cfg, "SYSTEMIC_BLOCK_REASONS")
    assert result.returncode == 0, result.stderr
    assert "SYSTEMIC_BLOCK_REASONS=[plugin_load_failed, not_a_code]" in result.stdout


def test_systemic_block_reasons_environment_override_wins(tmp_path: pathlib.Path) -> None:
    """An already-exported SYSTEMIC_BLOCK_REASONS outranks the cfg value."""
    cfg = _write_cfg(tmp_path / "kanban.cfg", "[wake]\nsystemic_block_reasons = plugin_load_failed\n")
    result = _load_config(cfg, "SYSTEMIC_BLOCK_REASONS", env=_base_env(SYSTEMIC_BLOCK_REASONS="none"))
    assert result.returncode == 0, result.stderr
    assert "SYSTEMIC_BLOCK_REASONS=[none]" in result.stdout


# ---------------------------------------------------------------------------
# [overwatch] runaway_* thresholds refuse anything but a whole number
# ---------------------------------------------------------------------------

_RUNAWAY_ERROR_KEY = "config_loader.overwatch.invalid_runaway_threshold"

#: Each runaway threshold key and its default (runaway.py's CounterSpec).
_RUNAWAY_KEYS = {
    "runaway_releases_per_hour": "5",
    "runaway_rc_cycles_per_day": "2",
    "runaway_reason_repeats": "3",
    "runaway_inbox_entries_per_day": "20",
}

#: A kanban.cfg and a project.cfg, each as the text ahead of its [overwatch]
#: section, so both files a threshold can live in are validated.
_RUNAWAY_CFG_FILES = {
    "kanban.cfg": "[wake]\nmax_tasks_per_wake = 3\n\n",
    "project.cfg": "[project]\nproject_name = alpha\nbranch_prefix = ai_\n\n",
}


@pytest.mark.parametrize("cfg_name", sorted(_RUNAWAY_CFG_FILES))
@pytest.mark.parametrize("key", sorted(_RUNAWAY_KEYS))
def test_runaway_threshold_that_is_not_a_whole_number_refuses_naming_the_key(
    tmp_path: pathlib.Path, cfg_name: str, key: str
) -> None:
    """'abc' refuses with the stable error key, a message naming the key, the
    value and the file, and a runnable remedy naming the key and the file."""
    cfg = _write_cfg(tmp_path / cfg_name, f"{_RUNAWAY_CFG_FILES[cfg_name]}[overwatch]\n{key} = abc\n")
    result = _load_config(cfg)
    assert result.returncode != 0, result.stderr
    fields = _contract(result.stderr)
    assert fields.get("error") == _RUNAWAY_ERROR_KEY, result.stderr
    assert f"[overwatch] {key}='abc'" in fields["message"] and str(cfg) in fields["message"], fields["message"]
    assert f"{key} = {_RUNAWAY_KEYS[key]}/" in fields["remedy"] and str(cfg) in fields["remedy"], fields["remedy"]
    assert "<" not in fields["remedy"], "remedy must be runnable as printed"


@pytest.mark.parametrize("cfg_name", sorted(_RUNAWAY_CFG_FILES))
@pytest.mark.parametrize("value", ["0", "7", ""])
def test_runaway_thresholds_accept_zero_a_whole_number_and_blank(
    tmp_path: pathlib.Path, cfg_name: str, value: str
) -> None:
    """0 (counter off), a positive whole number and a blank value all load."""
    body = "".join(f"{key} = {value}\n" for key in sorted(_RUNAWAY_KEYS))
    cfg = _write_cfg(tmp_path / cfg_name, f"{_RUNAWAY_CFG_FILES[cfg_name]}[overwatch]\n{body}")
    result = _load_config(cfg)
    assert result.returncode == 0, result.stderr
    assert _RUNAWAY_ERROR_KEY not in result.stderr, result.stderr


@pytest.mark.parametrize("value", ["-5", "1.5", "5 per hour", "five"])
def test_runaway_threshold_signs_fractions_and_text_refuse(tmp_path: pathlib.Path, value: str) -> None:
    """Only decimal digits are a whole number: runaway.py refuses the same values."""
    cfg = _write_cfg(tmp_path / "kanban.cfg", f"[overwatch]\nrunaway_reason_repeats = {value}\n")
    result = _load_config(cfg)
    assert result.returncode != 0, result.stderr
    assert _contract(result.stderr).get("error") == _RUNAWAY_ERROR_KEY, result.stderr


def test_runaway_threshold_remedy_is_runnable_and_edits_overwatch_alone(tmp_path: pathlib.Path) -> None:
    """Pasting the remedy keeps the leading digits ('7x' -> 7), leaves a
    same-named key in another section as it was, and the file then loads."""
    cfg = _write_cfg(
        tmp_path / "kanban.cfg",
        "[overwatch]\nrunaway_releases_per_hour = 7x\n\n[testing]\nrunaway_releases_per_hour = 7x\n",
    )
    fields = _contract(_load_config(cfg).stderr)
    fixed = _run_bash(fields["remedy"], _base_env())
    assert fixed.returncode == 0, fixed.stderr
    assert cfg.read_text(encoding="utf-8") == (
        "[overwatch]\nrunaway_releases_per_hour = 7\n\n[testing]\nrunaway_releases_per_hour = 7x\n"
    )
    result = _load_config(cfg)
    assert result.returncode == 0, result.stderr


def test_overwatch_block_triage_is_a_known_key(tmp_path: pathlib.Path) -> None:
    """[overwatch] block_triage loads with no unknown-section or
    unknown-key warning; a misspelling of it warns naming the real key."""
    cfg = _write_cfg(tmp_path / "kanban.cfg", "[overwatch]\nblock_triage = false\n")
    result = _load_config(cfg)
    assert result.returncode == 0, result.stderr
    assert "WARNING" not in result.stderr, result.stderr

    cfg = _write_cfg(tmp_path / "kanban2.cfg", "[overwatch]\nblock_triag = false\n")
    result = _load_config(cfg)
    assert result.returncode == 0, result.stderr
    assert "Nearest known key: block_triage" in result.stderr, result.stderr


def test_overwatch_requeue_budget_is_a_known_key(tmp_path: pathlib.Path) -> None:
    """[overwatch] requeue_budget loads with no unknown-section or
    unknown-key warning; a misspelling of it warns naming the real key."""
    cfg = _write_cfg(tmp_path / "kanban.cfg", "[overwatch]\nrequeue_budget = 3\n")
    result = _load_config(cfg)
    assert result.returncode == 0, result.stderr
    assert "WARNING" not in result.stderr, result.stderr

    cfg = _write_cfg(tmp_path / "kanban2.cfg", "[overwatch]\nrequeue_budgt = 3\n")
    result = _load_config(cfg)
    assert result.returncode == 0, result.stderr
    assert "Nearest known key: requeue_budget" in result.stderr, result.stderr


def test_archive_count_is_a_known_key(tmp_path: pathlib.Path) -> None:
    """[archive] archive_count loads with no unknown-section or unknown-key
    warning; a misspelling of it warns naming the real key."""
    cfg = _write_cfg(tmp_path / "kanban.cfg", "[archive]\narchive_count = 55\n")
    result = _load_config(cfg)
    assert result.returncode == 0, result.stderr
    assert "WARNING" not in result.stderr, result.stderr

    cfg = _write_cfg(tmp_path / "kanban2.cfg", "[archive]\narchive_cnt = 55\n")
    result = _load_config(cfg)
    assert result.returncode == 0, result.stderr
    assert "Nearest known key: archive_count" in result.stderr, result.stderr


def test_docker_shell_prompt_is_a_known_key(tmp_path: pathlib.Path) -> None:
    """[docker] shell_prompt loads with no unknown-key warning, quoted
    prompt escapes and the value none alike; a misspelling of it warns
    naming the real key."""
    for index, value in enumerate(('"[\\u \\W]\\$ "', "none")):
        cfg = _write_cfg(tmp_path / f"kanban{index}.cfg", f"[docker]\nshell_prompt = {value}\n")
        result = _load_config(cfg)
        assert result.returncode == 0, result.stderr
        assert "WARNING" not in result.stderr, result.stderr

    cfg = _write_cfg(tmp_path / "kanban-typo.cfg", "[docker]\nshell_promt = none\n")
    result = _load_config(cfg)
    assert result.returncode == 0, result.stderr
    assert "Nearest known key: shell_prompt" in result.stderr, result.stderr


def test_codegraph_keys_are_known_keys(tmp_path: pathlib.Path) -> None:
    """[codegraph] enabled, min_coverage_pct, dispatch_build_seconds,
    map_budget_lines, pack_budget_lines, doc_list_budget_lines, doc_links,
    doc_paths and doc_exclude load with no unknown-section or unknown-key
    warning; a misspelling of one warns naming the real key."""
    cfg = _write_cfg(
        tmp_path / "kanban.cfg",
        "[codegraph]\nenabled = auto\nmin_coverage_pct = 80\ndispatch_build_seconds = 60\n"
        "map_budget_lines = 200\npack_budget_lines = 150\ndoc_list_budget_lines = 60\n"
        "doc_links = true\ndoc_paths = *.md\ndoc_exclude = CHANGELOG.md, release-notes/*\n",
    )
    result = _load_config(cfg)
    assert result.returncode == 0, result.stderr
    assert "WARNING" not in result.stderr, result.stderr

    for misspelt, real in (
        ("min_coverage", "min_coverage_pct"),
        ("map_budget_line", "map_budget_lines"),
        ("doc_list_budget", "doc_list_budget_lines"),
        ("doc_link", "doc_links"),
        ("doc_path", "doc_paths"),
        ("doc_excludes", "doc_exclude"),
    ):
        cfg = _write_cfg(tmp_path / "kanban2.cfg", f"[codegraph]\n{misspelt} = 80\n")
        result = _load_config(cfg)
        assert result.returncode == 0, result.stderr
        assert f"Nearest known key: {real}" in result.stderr, result.stderr


def test_dashboard_redraw_keys_are_known_keys(tmp_path: pathlib.Path) -> None:
    """[dashboard] redraw_on_change, slow_refresh_seconds and
    full_repaint_seconds load with no unknown-key warning; a misspelling of
    one warns naming the real key."""
    cfg = _write_cfg(
        tmp_path / "kanban.cfg",
        "[dashboard]\nredraw_on_change = false\nslow_refresh_seconds = 5\nfull_repaint_seconds = 120\n",
    )
    result = _load_config(
        cfg,
        "PGAI_DASHBOARD_REDRAW_ON_CHANGE",
        "PGAI_DASHBOARD_SLOW_REFRESH_SECONDS",
        "PGAI_DASHBOARD_FULL_REPAINT_SECONDS",
    )
    assert result.returncode == 0, result.stderr
    assert "WARNING" not in result.stderr, result.stderr
    assert "PGAI_DASHBOARD_REDRAW_ON_CHANGE=[false]" in result.stdout, result.stdout
    assert "PGAI_DASHBOARD_SLOW_REFRESH_SECONDS=[5]" in result.stdout, result.stdout
    assert "PGAI_DASHBOARD_FULL_REPAINT_SECONDS=[120]" in result.stdout, result.stdout

    for misspelt, real in (
        ("redraw_on_changes", "redraw_on_change"),
        ("slow_refresh_second", "slow_refresh_seconds"),
        ("full_repaint_secs", "full_repaint_seconds"),
    ):
        cfg = _write_cfg(tmp_path / "kanban2.cfg", f"[dashboard]\n{misspelt} = 30\n")
        result = _load_config(cfg)
        assert result.returncode == 0, result.stderr
        assert f"Nearest known key: {real}" in result.stderr, result.stderr


def test_dashboard_pane_debug_log_max_bytes_is_a_known_key(tmp_path: pathlib.Path) -> None:
    """[dashboard] pane_debug_log_max_bytes loads with no unknown-key
    warning; a misspelling of it warns naming the real key."""
    cfg = _write_cfg(tmp_path / "kanban.cfg", "[dashboard]\npane_debug_log_max_bytes = 1048576\n")
    result = _load_config(cfg)
    assert result.returncode == 0, result.stderr
    assert "WARNING" not in result.stderr, result.stderr

    cfg = _write_cfg(tmp_path / "kanban2.cfg", "[dashboard]\npane_debug_log_max_byte = 1048576\n")
    result = _load_config(cfg)
    assert result.returncode == 0, result.stderr
    assert "Nearest known key: pane_debug_log_max_bytes" in result.stderr, result.stderr


def test_malformed_dashboard_redraw_values_load_like_status_max_width(tmp_path: pathlib.Path) -> None:
    """A wrong-type value of a [dashboard] key config_export_tunables exports
    neither refuses nor warns at load: it is exported as written, for the
    redraw keys exactly as for status_max_width, and the consumer validates."""
    cfg = _write_cfg(
        tmp_path / "kanban.cfg",
        "[dashboard]\nstatus_max_width = wide\nredraw_on_change = on\n"
        "slow_refresh_seconds = 30s\nfull_repaint_seconds = -1\n",
    )
    result = _load_config(
        cfg,
        "PGAI_DASHBOARD_STATUS_MAX_WIDTH",
        "PGAI_DASHBOARD_REDRAW_ON_CHANGE",
        "PGAI_DASHBOARD_SLOW_REFRESH_SECONDS",
        "PGAI_DASHBOARD_FULL_REPAINT_SECONDS",
    )
    assert result.returncode == 0, result.stderr
    assert "WARNING" not in result.stderr and "error:" not in result.stderr, result.stderr
    assert "PGAI_DASHBOARD_STATUS_MAX_WIDTH=[wide]" in result.stdout, result.stdout
    assert "PGAI_DASHBOARD_REDRAW_ON_CHANGE=[on]" in result.stdout, result.stdout
    assert "PGAI_DASHBOARD_SLOW_REFRESH_SECONDS=[30s]" in result.stdout, result.stdout
    assert "PGAI_DASHBOARD_FULL_REPAINT_SECONDS=[-1]" in result.stdout, result.stdout


def test_release_ship_posture_is_a_known_key(tmp_path: pathlib.Path) -> None:
    """[release] ship_posture loads with no unknown-key warning; a
    misspelling of it warns naming the real key."""
    cfg = _write_cfg(tmp_path / "kanban.cfg", "[release]\nship_posture = always\n")
    result = _load_config(cfg)
    assert result.returncode == 0, result.stderr
    assert "WARNING" not in result.stderr, result.stderr

    cfg = _write_cfg(tmp_path / "kanban2.cfg", "[release]\nship_postur = always\n")
    result = _load_config(cfg)
    assert result.returncode == 0, result.stderr
    assert "Nearest known key: ship_posture" in result.stderr, result.stderr


def test_retired_ship_posture_confirm_key_draws_one_note_and_loads(tmp_path: pathlib.Path) -> None:
    """A kanban.cfg still carrying [release] ship_posture_confirm_remote
    loads with exit 0 and one NOTE naming the file and the key as retired,
    never the unknown-key warning."""
    cfg = _write_cfg(
        tmp_path / "kanban.cfg",
        "[release]\nship_posture = always\nship_posture_confirm_remote = true\n",
    )
    result = _load_config(cfg)
    assert result.returncode == 0, result.stderr
    assert "WARNING" not in result.stderr, result.stderr
    notes = [line for line in result.stderr.splitlines() if "NOTE" in line]
    assert len(notes) == 1, result.stderr
    assert "ship_posture_confirm_remote" in notes[0] and str(cfg) in notes[0] and "retired" in notes[0], notes


# ---------------------------------------------------------------------------
# Unknown keys and sections warn, never refuse
# ---------------------------------------------------------------------------


def test_misspelled_key_warns_with_nearest_known_key_and_loads(tmp_path: pathlib.Path) -> None:
    cfg = _write_cfg(tmp_path / "kanban.cfg", "[wake]\nmax_task_per_wake = 3\n")
    result = _load_config(cfg, "MAX_TASKS_PER_WAKE")
    assert result.returncode == 0, result.stderr
    warnings = [l for l in result.stderr.splitlines() if "WARNING" in l]
    assert len(warnings) == 1, result.stderr
    assert "[wake] max_task_per_wake" in warnings[0]
    assert "Nearest known key: max_tasks_per_wake" in warnings[0]
    assert "MAX_TASKS_PER_WAKE=[5]" in result.stdout, "the misspelled key is ignored, default applies"


def test_unknown_section_warns_once_with_nearest_known_section(tmp_path: pathlib.Path) -> None:
    cfg = _write_cfg(tmp_path / "kanban.cfg", "[wak]\nmax_tasks_per_wake = 3\nzero_progress_cap = 1\n")
    result = _load_config(cfg)
    assert result.returncode == 0, result.stderr
    warnings = [l for l in result.stderr.splitlines() if "WARNING" in l]
    assert len(warnings) == 1, "keys under an unknown section are covered by the section warning"
    assert "section [wak]" in warnings[0] and "Nearest known section: [wake]" in warnings[0]


def test_key_above_first_section_warns(tmp_path: pathlib.Path) -> None:
    cfg = _write_cfg(tmp_path / "kanban.cfg", "max_tasks_per_wake = 3\n[wake]\n")
    result = _load_config(cfg)
    assert result.returncode == 0, result.stderr
    assert any("above the first section header" in l for l in result.stderr.splitlines()), result.stderr


def test_known_keys_produce_no_warning(tmp_path: pathlib.Path) -> None:
    cfg = _write_cfg(
        tmp_path / "kanban.cfg",
        "[paths]\ndev_tree_path = /x\n[wake]\nmax_tasks_per_wake = 3\n[models.claude]\ncoder = m\n[release]\ndeep_verify = off\n",
    )
    result = _load_config(cfg)
    assert result.returncode == 0, result.stderr
    assert "WARNING" not in result.stderr, result.stderr


def test_keys_nothing_reads_are_narrated_not_silently_accepted(tmp_path: pathlib.Path) -> None:
    """[chain] cron_stagger_minutes and the [models.gemini] section have no
    reader, so a cfg still carrying them draws a warning for each and still
    loads; the provider sections that are read stay known."""
    cfg = _write_cfg(
        tmp_path / "kanban.cfg",
        "[chain]\npm_mode = automatic\ncron_stagger_minutes = 2\n"
        "[models.claude]\ncoder = m\n[models.gemini]\ndefault = g\ncoder = g\n",
    )
    result = _load_config(cfg)
    assert result.returncode == 0, result.stderr
    warnings = [l for l in result.stderr.splitlines() if "WARNING" in l]
    assert len(warnings) == 2, result.stderr
    assert any("[chain] cron_stagger_minutes" in w and "is not a known kanban.cfg key" in w for w in warnings), warnings
    assert any("section [models.gemini]" in w and "is not a known kanban.cfg section" in w for w in warnings), warnings


# ---------------------------------------------------------------------------
# Registry drift guards
# ---------------------------------------------------------------------------


def test_shipped_cfg_example_loads_without_unknown_entry_warning(tmp_path: pathlib.Path) -> None:
    """Every section and key in kanban.cfg_example is in the Key Registry."""
    assert _CFG_EXAMPLE.is_file(), _CFG_EXAMPLE
    result = _load_config(_CFG_EXAMPLE, env=_base_env(PGAI_AGENT_KANBAN_TEMP_DIR=str(tmp_path / "tmp")))
    assert result.returncode == 0, result.stderr
    assert "WARNING" not in result.stderr, result.stderr


# ---------------------------------------------------------------------------
# [providers] llm_thinking_enabled is checked once, at load
# ---------------------------------------------------------------------------


def _thinking_root(tmp_path: pathlib.Path, value: str | None, *, project: bool = True) -> pathlib.Path:
    """A sandbox kanban root whose kanban.cfg sets llm_thinking_enabled (None: key absent)."""
    root = tmp_path / "root"
    if project:
        (root / "projects" / "alpha").mkdir(parents=True)
    line = "" if value is None else f"llm_thinking_enabled = {value}\n"
    _write_cfg(root / "kanban.cfg", f"[providers]\nactive = claude\n{line}")
    return root


def _thinking_env(tmp_path: pathlib.Path) -> dict[str, str]:
    env = _base_env(PGAI_AGENT_KANBAN_TEMP_DIR=str(tmp_path / "temp"))
    for name in ("PGAI_PROJECT_NAME", "PGAI_WAKE_BATCH_PROJECT"):
        env.pop(name, None)
    return env


def _warning_lines(stderr: str) -> list[str]:
    return [line for line in stderr.splitlines() if "WARNING" in line and "llm_thinking_enabled" in line]


def _inbox_entries(root: pathlib.Path) -> list[str]:
    inbox = root / "projects" / "alpha" / "operator-inbox.md"
    if not inbox.exists():
        return []
    return re.findall(r"^### (INBOX-\d+)", inbox.read_text(encoding="utf-8"), re.M)


def test_invalid_thinking_flag_warns_and_parks_one_inbox_entry_across_loads(tmp_path: pathlib.Path) -> None:
    root = _thinking_root(tmp_path, "flase")
    env = _thinking_env(tmp_path)

    first = _load_config(root / "kanban.cfg", env=env)
    second = _load_config(root / "kanban.cfg", env=env)

    assert first.returncode == 0 and second.returncode == 0, first.stderr + second.stderr
    warnings = _warning_lines(first.stderr)
    assert len(warnings) == 1, first.stderr
    assert "'flase'" in warnings[0] and "true|false" in warnings[0], warnings
    assert len(_warning_lines(second.stderr)) == 1, second.stderr
    assert _inbox_entries(root) == ["INBOX-0001"]
    inbox = (root / "projects" / "alpha" / "operator-inbox.md").read_text(encoding="utf-8")
    assert "**Source:** kanban.cfg" in inbox and "llm_thinking_enabled is 'flase'" in inbox, inbox


@pytest.mark.parametrize("value", ["true", "false", None], ids=["true", "false", "absent"])
def test_accepted_thinking_flag_loads_silently(tmp_path: pathlib.Path, value: str | None) -> None:
    root = _thinking_root(tmp_path, value)

    result = _load_config(root / "kanban.cfg", env=_thinking_env(tmp_path))

    assert result.returncode == 0, result.stderr
    assert "llm_thinking_enabled" not in result.stderr, result.stderr
    assert _inbox_entries(root) == []


def test_invalid_thinking_flag_without_a_project_directory_still_loads(tmp_path: pathlib.Path) -> None:
    root = _thinking_root(tmp_path, "yes", project=False)

    result = _load_config(root / "kanban.cfg", env=_thinking_env(tmp_path))

    assert result.returncode == 0, result.stderr
    assert len(_warning_lines(result.stderr)) == 1, result.stderr
    assert "no project directory" in result.stderr, result.stderr
    assert not (root / "projects").exists()


# ---------------------------------------------------------------------------
# [providers] prompt_files: accessor and once-per-process invalid-value warning
# ---------------------------------------------------------------------------


def _prompt_files_root(tmp_path: pathlib.Path, value: str | None) -> pathlib.Path:
    """A sandbox kanban root with one project whose kanban.cfg sets prompt_files (None: key absent)."""
    root = tmp_path / "root"
    (root / "projects" / "alpha").mkdir(parents=True)
    line = "" if value is None else f"prompt_files = {value}\n"
    _write_cfg(root / "kanban.cfg", f"[providers]\nactive = claude\n{line}")
    return root


def _prompt_files_batch(cfg: pathlib.Path, env: dict[str, str]) -> subprocess.CompletedProcess:
    """One process loading cfg twice, as a wake batch may, then asking the accessor."""
    script = (
        f"source {str(_CONFIG_LOADER)!r} && load_config {str(cfg)!r} && load_config {str(cfg)!r}"
        " && echo ACCESSOR=[$(config_prompt_files_enabled)]"
    )
    return _run_bash(script, env)


def _prompt_files_warnings(stderr: str) -> list[str]:
    return [line for line in stderr.splitlines() if "WARNING" in line and "prompt_files" in line]


@pytest.mark.parametrize(
    "value, expected",
    [(None, "true"), ("", "true"), ("true", "true"), ("false", "false")],
    ids=["absent", "empty", "true", "false"],
)
def test_prompt_files_accepted_values_read_silently(tmp_path: pathlib.Path, value: str | None, expected: str) -> None:
    root = _prompt_files_root(tmp_path, value)

    result = _prompt_files_batch(root / "kanban.cfg", _thinking_env(tmp_path))

    assert result.returncode == 0, result.stderr
    assert f"ACCESSOR=[{expected}]" in result.stdout, result.stdout
    assert "prompt_files" not in result.stderr, result.stderr


def test_invalid_prompt_files_warns_once_per_batch_and_reads_true(tmp_path: pathlib.Path) -> None:
    root = _prompt_files_root(tmp_path, "yes")

    result = _prompt_files_batch(root / "kanban.cfg", _thinking_env(tmp_path))

    assert result.returncode == 0, result.stderr
    assert "ACCESSOR=[true]" in result.stdout, result.stdout
    warnings = _prompt_files_warnings(result.stderr)
    assert len(warnings) == 1, result.stderr
    assert "[providers] prompt_files = 'yes'" in warnings[0] and "true|false" in warnings[0], warnings
    assert not (root / "projects" / "alpha" / "operator-inbox.md").exists()


def test_invalid_prompt_files_remedy_is_runnable_and_fixes_the_file(tmp_path: pathlib.Path) -> None:
    root = _prompt_files_root(tmp_path, "yes")
    env = _thinking_env(tmp_path)
    warning = _prompt_files_warnings(_prompt_files_batch(root / "kanban.cfg", env).stderr)[0]

    remedy = warning.split("Set it with: ", 1)[1]
    fixed = _run_bash(remedy, env)
    reloaded = _prompt_files_batch(root / "kanban.cfg", env)

    assert fixed.returncode == 0, fixed.stderr
    assert "prompt_files = true" in (root / "kanban.cfg").read_text(encoding="utf-8")
    assert "ACCESSOR=[true]" in reloaded.stdout and not _prompt_files_warnings(reloaded.stderr), reloaded.stderr


# ---------------------------------------------------------------------------
# [providers] stack_in_system_prompt: accessor and once-per-process invalid-value warning
# ---------------------------------------------------------------------------


def _stack_key_root(tmp_path: pathlib.Path, value: str | None) -> pathlib.Path:
    """A sandbox kanban root whose kanban.cfg sets stack_in_system_prompt (None: key absent)."""
    root = tmp_path / "root"
    (root / "projects" / "alpha").mkdir(parents=True)
    line = "" if value is None else f"stack_in_system_prompt = {value}\n"
    _write_cfg(root / "kanban.cfg", f"[providers]\nactive = claude\n{line}")
    return root


def _stack_key_batch(cfg: pathlib.Path, env: dict[str, str]) -> subprocess.CompletedProcess:
    """One process loading cfg twice, as a wake batch may, then asking the accessor."""
    script = (
        f"source {str(_CONFIG_LOADER)!r} && load_config {str(cfg)!r} && load_config {str(cfg)!r}"
        " && echo ACCESSOR=[$(config_stack_in_system_prompt_enabled)]"
    )
    return _run_bash(script, env)


def _stack_key_warnings(stderr: str) -> list[str]:
    return [line for line in stderr.splitlines() if "WARNING" in line and "stack_in_system_prompt" in line]


@pytest.mark.parametrize(
    "value, expected",
    [(None, "false"), ("", "false"), ("false", "false"), ("true", "true")],
    ids=["absent", "empty", "false", "true"],
)
def test_stack_in_system_prompt_accepted_values_read_silently(
    tmp_path: pathlib.Path, value: str | None, expected: str
) -> None:
    root = _stack_key_root(tmp_path, value)

    result = _stack_key_batch(root / "kanban.cfg", _thinking_env(tmp_path))

    assert result.returncode == 0, result.stderr
    assert f"ACCESSOR=[{expected}]" in result.stdout, result.stdout
    assert "stack_in_system_prompt" not in result.stderr, result.stderr


def test_invalid_stack_in_system_prompt_warns_once_per_batch_and_reads_false(tmp_path: pathlib.Path) -> None:
    root = _stack_key_root(tmp_path, "yes")

    result = _stack_key_batch(root / "kanban.cfg", _thinking_env(tmp_path))

    assert result.returncode == 0, result.stderr
    assert "ACCESSOR=[false]" in result.stdout, result.stdout
    warnings = _stack_key_warnings(result.stderr)
    assert len(warnings) == 1, result.stderr
    assert "[providers] stack_in_system_prompt = 'yes'" in warnings[0], warnings
    assert "true|false" in warnings[0] and "Set it with: sed -i " in warnings[0], warnings
    assert not (root / "projects" / "alpha" / "operator-inbox.md").exists()


def test_invalid_stack_in_system_prompt_remedy_is_runnable_and_fixes_the_file(tmp_path: pathlib.Path) -> None:
    root = _stack_key_root(tmp_path, "yes")
    env = _thinking_env(tmp_path)
    warning = _stack_key_warnings(_stack_key_batch(root / "kanban.cfg", env).stderr)[0]

    remedy = warning.split("Set it with: ", 1)[1]
    fixed = _run_bash(remedy, env)
    reloaded = _stack_key_batch(root / "kanban.cfg", env)

    assert fixed.returncode == 0, fixed.stderr
    assert "stack_in_system_prompt = false" in (root / "kanban.cfg").read_text(encoding="utf-8")
    assert "ACCESSOR=[false]" in reloaded.stdout and not _stack_key_warnings(reloaded.stderr), reloaded.stderr


# ---------------------------------------------------------------------------
# [wake] stop_file resolves environment, then file, then <kanban root>/STOP
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "cfg_line, env_value, expected, source",
    [
        ("", None, "{root}/STOP", "default"),
        ("stop_file = {tmp}/scratch/stop\n", None, "{tmp}/scratch/stop", "key"),
        ("stop_file = {tmp}/scratch/stop\n", "{tmp}/env-stop", "{tmp}/env-stop", "environment"),
        ("", "{tmp}/env-stop", "{tmp}/env-stop", "environment"),
        ("stop_file =\n", None, "", "key"),
    ],
    ids=["default", "file", "environment-over-file", "environment", "blank"],
)
def test_stop_file_resolves_environment_then_file_then_kanban_root_default(
    tmp_path: pathlib.Path, cfg_line: str, env_value: str | None, expected: str, source: str
) -> None:
    root = tmp_path / "root"
    cfg = _write_cfg(root / "kanban.cfg", "[wake]\n" + cfg_line.format(tmp=tmp_path))
    env = _base_env(PGAI_AGENT_KANBAN_TEMP_DIR=str(tmp_path / "temp"))
    if env_value is not None:
        env["STOP_FILE"] = env_value.format(tmp=tmp_path)

    result = _load_config(cfg, "STOP_FILE", "STOP_FILE_SOURCE", env=env)

    assert result.returncode == 0, result.stderr
    assert f"STOP_FILE=[{expected.format(root=root, tmp=tmp_path)}]" in result.stdout, result.stdout
    assert f"STOP_FILE_SOURCE=[{source}]" in result.stdout, result.stdout


@pytest.mark.parametrize(
    "cfg_line, inherited, inherited_source, expected_source",
    [
        ("", "{root}/STOP", "default", "default"),
        ("stop_file = {tmp}/scratch/stop\n", "{tmp}/scratch/stop", "key", "key"),
        ("", "{tmp}/elsewhere", "default", "environment"),
        ("", "{root}/STOP", "", "environment"),
    ],
    ids=["inherited-default", "inherited-key", "changed-value-is-an-override", "no-recorded-source"],
)
def test_stop_file_inherited_from_an_earlier_load_keeps_its_source(
    tmp_path: pathlib.Path, cfg_line: str, inherited: str, inherited_source: str, expected_source: str
) -> None:
    """A wake exports STOP_FILE and STOP_FILE_SOURCE into every process it
    starts; a load_config there keeps the recorded source while STOP_FILE
    still names what the cfg resolves to, and reads anything else as an
    operator override."""
    root = tmp_path / "root"
    cfg = _write_cfg(root / "kanban.cfg", "[wake]\n" + cfg_line.format(tmp=tmp_path))
    value = inherited.format(root=root, tmp=tmp_path)
    env = _base_env(STOP_FILE=value, STOP_FILE_SOURCE=inherited_source)

    result = _load_config(cfg, "STOP_FILE", "STOP_FILE_SOURCE", env=env)

    assert result.returncode == 0, result.stderr
    assert f"STOP_FILE=[{value}]" in result.stdout, result.stdout
    assert f"STOP_FILE_SOURCE=[{expected_source}]" in result.stdout, result.stdout


def _known_keys_from_array(source: str) -> set[str]:
    m = re.search(r"^_CONFIG_LOADER_KNOWN_KEYS=\(\n(.*?)^\)", source, re.S | re.M)
    assert m, "_CONFIG_LOADER_KNOWN_KEYS array not found"
    return set(m.group(1).split())


def _known_keys_from_registry_comment(source: str) -> set[str]:
    """'section:key' for every '#   key  REQUIRED|OPTIONAL' line under a
    '# [section]' heading in the Key Registry comment block."""
    block = source.split("# Key Registry", 1)[1].split("# Bootstrap:", 1)[0]
    found: set[str] = set()
    section = ""
    for line in block.splitlines():
        head = re.match(r"^# \[([a-z][a-z0-9_.]*)\]", line)
        if head:
            section = head.group(1)
            continue
        key = re.match(r"^#   ([a-z][a-z0-9_]*)\s+(?:REQUIRED|OPTIONAL)\b", line)
        if key and section:
            found.add(f"{section}:{key.group(1)}")
    return found


def test_registry_comment_and_known_keys_array_agree() -> None:
    """A key added to the comment block but not the array (or vice versa)
    is a drift the loader would warn about, or silently accept, wrongly."""
    source = _CONFIG_LOADER.read_text(encoding="utf-8")
    array_keys = _known_keys_from_array(source)
    comment_keys = _known_keys_from_registry_comment(source)
    assert comment_keys, "registry comment parsed to nothing; its format changed"
    missing_from_array = sorted(comment_keys - array_keys)
    assert (
        not missing_from_array
    ), f"in the Key Registry comment but not _CONFIG_LOADER_KNOWN_KEYS: {missing_from_array}"
    # The models.* sections list their roles in prose, not one per line, so
    # only keys the comment states one-per-line are checked in this direction.
    unexplained = sorted(k for k in array_keys - comment_keys if not k.startswith("models."))
    assert not unexplained, f"in _CONFIG_LOADER_KNOWN_KEYS but not the Key Registry comment: {unexplained}"


# ---------------------------------------------------------------------------
# Every call matches the goldens of the loader before the one-pass read
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("case", sorted(CASES))
def test_a_call_matches_its_golden(tmp_path: pathlib.Path, case: str) -> None:
    """Exports, stdout, stderr and exit status of each load_config,
    config_startup_prelude and config_export_tunables case are the ones the
    loader gave before it read each file in one pass."""
    expected = load_goldens()[case]
    mismatch = describe_mismatch(expected, run_case(tmp_path, case))
    assert not mismatch, f"{case} no longer matches its golden:\n{mismatch}"


def test_the_goldens_cover_every_case() -> None:
    assert sorted(load_goldens()) == sorted(CASES)


@pytest.mark.parametrize("case", ["env-wins", "tunables-env-wins"])
def test_every_environment_first_name_set_in_the_environment_is_the_one_exported(
    tmp_path: pathlib.Path, case: str
) -> None:
    box = build_sandbox(tmp_path, CASES[case])
    result, exports = run_call(box, CASES[case])
    assert result.returncode == 0, result.stderr
    wrong = {
        name: (value.replace("{sandbox}", str(tmp_path)), exports.get(name))
        for name, value in ENV_WINS.items()
        if exports.get(name) != value.replace("{sandbox}", str(tmp_path))
    }
    assert not wrong, f"names whose environment value was not the one exported (want, got): {wrong}"


# A call, then an edit of the file it read, then a read outside any scope.
_READ_AFTER_EDIT = r"""
{call}
_status=$?
printf 'status=%s open=%s\n' "$_status" "${{#_INI_SCOPE_STATE[@]}}"
printf '[wake]\nmax_tasks_per_wake = 42\n[chain]\npm_mode = edited\n' > "$_CFG"
printf 'read_ini=%s,%s\n' "$(read_ini "$_CFG" wake max_tasks_per_wake)" "$(read_ini "$_CFG" chain pm_mode)"
read_ini_into _v "$_CFG" wake max_tasks_per_wake
printf 'read_ini_into=%s\n' "$_v"
"""


@pytest.mark.parametrize(
    "case, call, status",
    [
        ("edge-lf", 'load_config "$_CFG"', 0),
        ("refusal-wake-integer-cfg", 'load_config "$_CFG"', 1),
        ("refusal-deep-verify", 'load_config "$_CFG"', 1),
        ("refusal-glyph-two-characters", 'load_config "$_CFG"', 1),
        ("prelude", 'config_startup_prelude "${_CFG%/*}"', 0),
        ("tunables", 'config_export_tunables "$_CFG"', 0),
    ],
)
def test_the_call_leaves_no_scope_open_and_a_later_read_sees_a_config_edit(
    tmp_path: pathlib.Path, case: str, call: str, status: int
) -> None:
    box = build_sandbox(tmp_path, CASES[case])
    script = f'_CFG={str(box.cfg)!r}\n' + _READ_AFTER_EDIT.format(call=call)
    result, _ = run_call(box, CASES[case], script=script)
    assert result.stdout.splitlines()[-3:] == [
        f"status={status} open=0",
        "read_ini=42,edited",
        "read_ini_into=42",
    ], result.stdout + result.stderr


def _traced_programs(tmp_path: pathlib.Path, case: str, call: str) -> dict[str, int]:
    strace = require_binary("strace", label="config-loader")
    box = build_sandbox(tmp_path, CASES[case])
    trace = tmp_path / "trace.txt"
    body = f'source "$1"\n{call}\n'
    result = subprocess.run(
        [strace.path, "-f", "-e", "trace=process", "-o", str(trace), "bash", "-c", body, "traced",
         str(_CONFIG_LOADER), str(box.cfg)],
        capture_output=True, text=True, cwd=box.base, env=case_env(box, CASES[case]), timeout=120,
    )
    if not trace.exists() and "ptrace" in result.stderr:
        pytest.skip("strace cannot trace on this host")
    return dict(summarise(trace.read_text(encoding="utf-8")).programs)


@pytest.mark.parametrize(
    "case, call",
    [
        ("cfg-example", 'load_config "$2"'),
        ("edge-crlf", 'config_export_tunables "$2"'),
        ("prelude", 'config_startup_prelude "${2%/*}"'),
    ],
)
def test_the_call_starts_one_awk_per_config_file_and_no_tr_or_dirname(
    tmp_path: pathlib.Path, case: str, call: str
) -> None:
    """Counted under strace against the same script with the call left out."""
    baseline = _traced_programs(tmp_path / "baseline", case, ":")
    traced = _traced_programs(tmp_path / "call", case, call)
    added = {name: traced.get(name, 0) - baseline.get(name, 0) for name in ("awk", "tr", "dirname")}
    assert added == {"awk": 1, "tr": 0, "dirname": 0}, (baseline, traced)


def test_sourcing_the_loader_starts_no_dirname_or_tr_of_its_own(tmp_path: pathlib.Path) -> None:
    """With the libraries it sources already loaded, sourcing config_loader.sh starts no program."""
    lib = _CONFIG_LOADER.parent
    preload = "".join(
        f'source "{lib}/{name}"\n'
        for name in ("path_builtins.sh", "ini_parser.sh", "error_contract.sh", "temp.sh", "operator_inbox_notice.sh")
    )
    strace = require_binary("strace", label="config-loader")
    box = build_sandbox(tmp_path, CASES["edge-lf"])
    counts = []
    for body in (preload, preload + 'source "$1"\n'):
        trace = tmp_path / f"trace-{len(counts)}.txt"
        subprocess.run(
            [strace.path, "-f", "-e", "trace=process", "-o", str(trace), "bash", "-c", body, "traced",
             str(_CONFIG_LOADER)],
            capture_output=True, text=True, cwd=box.base, env=case_env(box, CASES["edge-lf"]), timeout=60,
        )
        if not trace.exists():
            pytest.skip("strace cannot trace on this host")
        counts.append(dict(summarise(trace.read_text(encoding="utf-8")).programs))
    assert counts[1] == counts[0], counts
