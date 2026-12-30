"""Tests of team/scripts/lib/config_loader.sh: which kanban.cfg value is in force, and what a bad one does."""

from __future__ import annotations

import pathlib

import pytest

from pgai_agent_kanban.lib.error_contract import parse_error_contract
from tests.fixtures.file_tree import tree
from tests.fixtures.scrubbed_subprocess_env import (
    WAKE_TUNABLE_ENV_NAMES,
    build_scrubbed_env,
)
from tests.unit.shell_harness import BashResult, run_bash

REPO_ROOT = pathlib.Path(__file__).resolve().parents[5]
ROLES = ("PM", "CODER", "WRITER", "TESTER", "CM", "PO")
LOAD = 'load_config "$CFG"'
DUMP = 'env -0 > "$DUMP"'

# The [wake] variables that hold no whole number; every other one does.
WAKE_NOT_NUMBERS = {
    "STOP_ON_BLOCKED",
    "STOP_FILE",
    "STOP_FILE_SOURCE",
    "SYSTEMIC_BLOCK_REASONS",
    "FETCH_EVERY_PASS",
}

# The booleans outside [wake], by (section, key), with their documented defaults.
BOOLEAN_DEFAULTS = {
    ("providers", "llm_thinking_enabled"): "true",
    ("providers", "prompt_files"): "true",
    ("providers", "stack_in_system_prompt"): "false",
    ("dashboard", "redraw_on_change"): "true",
}
# What a child sees of each: the [providers] accessors print theirs, [dashboard] redraw_on_change is exported.
BOOLEAN_READS = (
    'SWITCHES="$(config_llm_thinking_enabled; config_prompt_files_enabled; config_stack_in_system_prompt_enabled)";'
    " export SWITCHES"
)

# Every other key a variable can also set: variable, section, key, a value for the file, a value for the variable.
ENV_KEYS = [
    ("AI_AUTH_MODE", "providers", "ai_auth_mode", "oauth", "api_key"),
    ("DASHBOARD_ROWS_PER_COLUMN", "dashboard", "rows_per_column", "14", "15"),
    ("DASHBOARD_STATUS_GLYPH", "dashboard", "dashboard_status_glyph", "x", "y"),
    ("PGAI_CLEANUP_BATCH_LOG_KEEP", "cleanup", "batch_log_keep", "14", "15"),
    ("PGAI_CLEANUP_CRON_LOG_KEEP", "cleanup", "cron_log_keep", "14", "15"),
    ("PGAI_CLEANUP_CRON_LOG_MAX_BYTES", "cleanup", "cron_log_max_bytes", "14", "15"),
    ("PGAI_CLEANUP_RETENTION_DAYS", "cleanup", "retention_days", "14", "15"),
    ("PGAI_CLEANUP_SCRATCH_MAX_DAYS", "cleanup", "scratch_max_days", "14", "15"),
    ("PGAI_CLEANUP_TASK_RETENTION_DAYS", "cleanup", "task_retention_days", "14", "15"),
    ("PGAI_CLEANUP_TRIVIAL_LOG_BYTES", "cleanup", "trivial_log_bytes", "14", "15"),
    ("PGAI_CLEANUP_TRIVIAL_LOG_HOURS", "cleanup", "trivial_log_hours", "14", "15"),
    (
        "PGAI_DASHBOARD_ARM_TIMEOUT_SECONDS",
        "dashboard",
        "arm_timeout_seconds",
        "14",
        "15",
    ),
    (
        "PGAI_DASHBOARD_FULL_REPAINT_SECONDS",
        "dashboard",
        "full_repaint_seconds",
        "14",
        "15",
    ),
    (
        "PGAI_DASHBOARD_REDRAW_ON_CHANGE",
        "dashboard",
        "redraw_on_change",
        "false",
        "true",
    ),
    (
        "PGAI_DASHBOARD_SLOW_REFRESH_SECONDS",
        "dashboard",
        "slow_refresh_seconds",
        "14",
        "15",
    ),
    ("PGAI_DASHBOARD_STATUS_MAX_WIDTH", "dashboard", "status_max_width", "14", "15"),
    (
        "PGAI_DEV_TREE_PATH",
        "paths",
        "dev_tree_path",
        "/srv/example/file",
        "/srv/example/variable",
    ),
    (
        "PGAI_DEEP_VERIFY_FRESHNESS_WINDOW_DAYS",
        "release",
        "deep_verify_freshness_window_days",
        "14",
        "15",
    ),
    ("PGAI_DISCOVERY_REJECT_THRESHOLD", "discovery", "reject_threshold", "14", "15"),
    ("PGAI_DISCOVERY_SETTLE_SECONDS", "discovery", "settle_seconds", "14", "15"),
    ("PGAI_KANBAN_PM_MODE", "chain", "pm_mode", "manual", "automatic"),
    *(
        (
            f"PGAI_{role}_MODEL",
            "models.claude",
            role.lower(),
            "model-of-file",
            "model-of-variable",
        )
        for role in ROLES
    ),
]


def wake_values(number: str, boolean: str, word: str) -> dict[str, str]:
    """One value per [wake] variable the loader exports, by variable name; the key is the name in lower case."""
    values = {name: number for name in WAKE_TUNABLE_ENV_NAMES if name not in WAKE_NOT_NUMBERS}
    return values | {
        "STOP_ON_BLOCKED": boolean,
        "FETCH_EVERY_PASS": boolean,
        "STOP_FILE": f"/srv/example/{word}",
        "SYSTEMIC_BLOCK_REASONS": word,
    }


def wake_cfg(values: dict[str, str]) -> str:
    return "[wake]\n" + "".join(f"{name.lower()} = {value}\n" for name, value in values.items())


def write_cfg(root: pathlib.Path, text: str, name: str = "kanban.cfg") -> pathlib.Path:
    root.mkdir(parents=True, exist_ok=True)
    cfg = root / name
    cfg.write_text(text, encoding="utf-8")
    return cfg


def with_loader(
    tmp_path: pathlib.Path,
    cfg: pathlib.Path,
    script: str,
    env: dict[str, str] | None = None,
    path_dirs: tuple = (),
    lang: str = "C.UTF-8",
) -> BashResult:
    """Run *script* after sourcing the loader: $CFG is the file, $DUMP a file to write to."""
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    names = {
        "CFG": str(cfg),
        "DUMP": str(tmp_path / "dump"),
        "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp"),
        **(env or {}),
    }
    child = build_scrubbed_env(home_dir=home, extra_path_dirs=path_dirs, lang=lang, extra_env=names)
    return run_bash(tmp_path, f"source scripts/lib/config_loader.sh\n{script}", base_env=child)


def exports(tmp_path: pathlib.Path) -> dict[str, str]:
    """What a child process of the loading shell found in its environment."""
    items = (tmp_path / "dump").read_bytes().decode("utf-8").split("\0")
    return dict(item.split("=", 1) for item in items if item)


def load(tmp_path: pathlib.Path, cfg_text: str, env: dict[str, str] | None = None) -> dict[str, str]:
    """The variables a child sees after a load of *cfg_text* and the cleanup keys' own resolver."""
    cfg = write_cfg(tmp_path / "root", cfg_text)
    result = with_loader(tmp_path, cfg, f"{LOAD} && config_cleanup_tunables && {DUMP}", env)
    assert result.returncode == 0, result.stderr
    return exports(tmp_path)


def refuse(
    tmp_path: pathlib.Path,
    cfg_text: str,
    call: str = LOAD,
    env: dict[str, str] | None = None,
) -> tuple[str, dict[str, str]]:
    """Run *call* on *cfg_text*, which it must refuse with nothing written.

    Returns what is wrong with the refusal ("" for nothing) and its error, message and remedy.
    """
    cfg = write_cfg(tmp_path / "root", cfg_text)
    before = tree(cfg.parent)
    result = with_loader(tmp_path, cfg, call, env)
    contract = parse_error_contract(result.stderr) or {}
    if result.returncode == 0:
        return "accepted", contract
    if result.stdout:
        return f"printed a value: {result.stdout}", contract
    if not all(contract.get(part) for part in ("error", "message", "remedy")):
        return f"no error, message and remedy: {result.stderr}", contract
    if tree(cfg.parent) != before:
        return "wrote into the kanban root", contract
    return "", contract


def remedy_clears(
    tmp_path: pathlib.Path,
    remedy: str,
    call: str = LOAD,
    env: dict[str, str] | None = None,
) -> bool:
    """True when *call* succeeds after its refusal's *remedy* is run in the same shell."""
    cfg = tmp_path / "root/kanban.cfg"
    result = with_loader(tmp_path, cfg, f'eval "$REMEDY"\n{call}', {**(env or {}), "REMEDY": remedy})
    return result.returncode == 0


# --- The environment over the file ---


@pytest.mark.rule("CFG-03")
@pytest.mark.parametrize("variable", ["set", "blank"])
def test_a_variable_wins_over_the_file_only_when_it_is_not_empty(tmp_path, variable):
    in_file = wake_values("7", "true", "of_file") | {row[0]: row[3] for row in ENV_KEYS}
    in_env = wake_values("8", "false", "of_variable") | {row[0]: row[4] for row in ENV_KEYS}
    if variable == "blank":
        in_env = dict.fromkeys(in_env, "")
    cfg = wake_cfg({name: in_file[name] for name in wake_values("", "", "")})
    cfg += "".join(f"[{section}]\n{key} = {value}\n" for _, section, key, value, _ in ENV_KEYS)

    got = load(tmp_path, cfg, in_env)

    want = in_env if variable == "set" else in_file
    assert {name: got.get(name) for name in want} == want


@pytest.mark.rule("CFG-03")
def test_a_roles_effort_variable_wins_over_the_file_for_that_role_only(tmp_path):
    cfg = "[providers]\nactive = claude\nllm_effort = low\n"

    got = load(tmp_path, cfg, {"PGAI_TESTER_EFFORT": "high", "PGAI_CODER_EFFORT": ""})

    want = dict.fromkeys(ROLES, "low") | {"TESTER": "high"}
    assert {role: got.get(f"PGAI_{role}_EFFORT") for role in ROLES} == want


@pytest.mark.rule("CFG-03")
@pytest.mark.parametrize(
    ("cfg", "want"),
    [
        pytest.param(
            "[release]\ndeferred_bugs = false\ndeferred_bug_level = medium\ndefer_piggyback = true\n",
            ("false", "medium", "true"),
            id="keys-in-the-file",
        ),
        pytest.param("", ("false", "low", "true"), id="keys-absent"),
    ],
)
def test_no_variable_changes_the_bug_deferral_keys(tmp_path, cfg, want):
    env = {
        "PGAI_DEFERRED_BUGS": "true",
        "PGAI_DEFERRED_BUG_LEVEL": "high",
        "PGAI_DEFER_PIGGYBACK": "false",
    }

    got = load(tmp_path, cfg, env)

    assert (
        got["PGAI_DEFERRED_BUGS"],
        got["PGAI_DEFERRED_BUG_LEVEL"],
        got["PGAI_DEFER_PIGGYBACK"],
    ) == want


@pytest.mark.rule("CFG-03")
def test_no_variable_changes_the_deep_verify_mode_of_the_file(tmp_path, two_project_root):
    cfg = write_cfg(two_project_root, "[release]\ndeep_verify = weekly\n")
    env = {
        "PGAI_AGENT_KANBAN_ROOT_PATH": str(two_project_root),
        "PGAI_DEEP_VERIFY": "off",
        "DEEP_VERIFY": "off",
    }
    script = f"source scripts/lib/project_paths.sh\n{LOAD} && pp_deep_verify_mode project-a"

    result = with_loader(tmp_path, cfg, script, env)

    assert (result.returncode, result.stdout) == (0, "weekly\n"), result.stderr


@pytest.mark.rule("CFG-03")
def test_running_the_startup_prelude_twice_reads_the_user_config_once_and_keeps_its_value(
    tmp_path,
):
    cfg = write_cfg(tmp_path / "root", "[chain]\npm_mode = automatic\n")
    write_cfg(
        tmp_path / "home/.config",
        "echo read\nPGAI_KANBAN_PM_MODE=manual\n",
        "pgai-kanban.cfg",
    )

    prelude = 'config_startup_prelude "${CFG%/*}"'
    result = with_loader(tmp_path, cfg, f"set -euo pipefail; {prelude}; {prelude}; {DUMP}")

    assert result.returncode == 0, result.stderr
    assert result.stdout == "read\n"
    assert exports(tmp_path)["PGAI_KANBAN_PM_MODE"] == "manual"


@pytest.mark.rule("CFG-03")
def test_a_process_that_drops_the_inherited_wake_exports_gets_its_own_files_wake_section(
    tmp_path,
):
    outer = write_cfg(tmp_path / "outer", wake_cfg(wake_values("7", "true", "outer")))
    inner_values = wake_values("8", "false", "inner")
    inner = write_cfg(tmp_path / "inner", wake_cfg(inner_values))
    child = (
        "source scripts/lib/config_loader.sh; "
        f'unset "${{CONFIG_LOADER_WAKE_ENV_NAMES[@]}}"; load_config "$INNER" && {DUMP}'
    )

    result = with_loader(
        tmp_path,
        outer,
        f'{LOAD} && bash -c "$CHILD"',
        {"INNER": str(inner), "CHILD": child},
    )

    assert result.returncode == 0, result.stderr
    got = exports(tmp_path)
    assert {name: got.get(name) for name in inner_values} == inner_values


# --- A value that is not accepted ---


@pytest.mark.rule("CFG-04")
def test_every_wake_number_key_refuses_a_number_with_a_unit(tmp_path, recording_shims):
    # Every other key is set, so no default is looked up: a python3 that fails at once saves its start for each key.
    recording_shims.add("python3", exit_code=1)
    script = """
    for entry in "${_CONFIG_LOADER_KNOWN_KEYS[@]}"; do
        case "$entry" in
            wake:stop_on_blocked|wake:stop_file|wake:systemic_block_reasons|wake:fetch_every_pass) continue ;;
            wake:*) key="${entry#wake:}" ;;
            *) continue ;;
        esac
        sed "s/^${key} = .*/${key} = 90m/" "$ALL_SET" > "$CFG"
        grep -q '= 90m' "$CFG" || printf '[wake]\\n%s = 90m\\n' "$key" > "$CFG"
        if (load_config "$CFG") 2> "$DUMP"; then echo "$key accepted"
        elif grep -q "^message:.*${key}.*'90m'" "$DUMP"; then echo "$key refused"
        else echo "$key refused without its name"; fi
    done
    """
    all_set = write_cfg(tmp_path / "all-set", wake_cfg(wake_values("7", "true", "word")))
    cfg = write_cfg(tmp_path / "root", "")

    result = with_loader(
        tmp_path,
        cfg,
        script,
        {"ALL_SET": str(all_set)},
        path_dirs=(recording_shims.bin_dir,),
    )

    answers = result.stdout.splitlines()
    assert answers
    assert [line for line in answers if not line.endswith(" refused")] == []


@pytest.mark.rule("CFG-04")
@pytest.mark.parametrize("value", ["-1", "+5"])
def test_a_wake_number_with_a_sign_is_refused(tmp_path, value):
    problem, contract = refuse(tmp_path, f"[wake]\nmax_task_seconds = {value}\n")

    assert problem == ""
    assert "max_task_seconds" in contract["message"] and f"'{value}'" in contract["message"]


@pytest.mark.rule("CFG-04")
@pytest.mark.parametrize(
    ("section", "values"),
    [
        pytest.param("wake", {"fetch_every_pass": "on"}, id="wake-boolean"),
        pytest.param("wake", {"stop_on_blocked": "on"}, id="wake-boolean-stop-on-blocked"),
        pytest.param(
            "release",
            {
                "deferred_bugs": "on",
                "deferred_bug_level": "critical",
                "defer_piggyback": "off",
                "deep_verify": "on",
            },
            id="release",
        ),
    ],
)
def test_a_load_refuses_a_value_that_is_not_accepted_before_anything_is_written(tmp_path, section, values):
    problems = {}
    for key, value in values.items():
        problem, contract = refuse(tmp_path, f"[{section}]\n{key} = {value}\n")
        if problem or key not in contract["message"] or value not in contract["message"]:
            problems[key] = problem or contract["message"]

    assert problems == {}


@pytest.mark.rule("CFG-04")
def test_a_wake_boolean_in_a_variable_that_is_not_accepted_is_refused_and_its_remedy_clears_it(tmp_path):
    env = {"FETCH_EVERY_PASS": "on"}

    problem, contract = refuse(tmp_path, "", env=env)

    assert problem == ""
    assert "FETCH_EVERY_PASS" in contract["message"] and "'on'" in contract["message"]
    assert remedy_clears(tmp_path, contract["remedy"], env=env)


@pytest.mark.rule("CFG-04")
@pytest.mark.parametrize(
    ("resolver", "key", "value"),
    [
        ("config_testing_workers", "workers", "three"),
        ("config_testing_coverage", "coverage", "on"),
        ("config_testing_pre_merge_affected_cap", "pre_merge_affected_cap", "-5"),
    ],
)
def test_a_testing_value_that_is_not_accepted_is_refused_and_its_remedy_clears_it(tmp_path, resolver, key, value):
    call = f'{resolver} "$CFG"'

    problem, contract = refuse(tmp_path, f"[testing]\n{key} = {value}\n", call)

    assert problem == ""
    assert key in contract["message"] and value in contract["message"]
    assert remedy_clears(tmp_path, contract["remedy"], call)


@pytest.mark.rule("CFG-04")
@pytest.mark.parametrize(
    ("cfg", "env"),
    [
        pytest.param(
            "[wake]\nmax_task_seconds = 90m\nfetch_every_pass = false\n",
            {},
            id="wake-number-in-the-file",
        ),
        pytest.param("", {"MAX_TASK_SECONDS": "90m"}, id="wake-number-in-a-variable"),
        pytest.param("[overwatch]\nrunaway_reason_repeats = many\n", {}, id="runaway-threshold"),
        pytest.param("[wake]\nstop_on_blocked = on\n", {}, id="wake-boolean-stop-on-blocked"),
        pytest.param("", {"STOP_ON_BLOCKED": "yes"}, id="wake-boolean-stop-on-blocked-in-a-variable"),
        pytest.param("", {"PGAI_DASHBOARD_REDRAW_ON_CHANGE": "on"}, id="dashboard-boolean-in-a-variable"),
        pytest.param(
            "[dashboard]\nredraw_on_change = on\n[training]\nredraw_on_change = keep-me\n", {}, id="boolean-other-section"
        ),
        pytest.param("[release]\ndeferred_bugs = on\n", {}, id="release"),
        pytest.param("[release]\ndeferred_bug_level = critical\n", {}, id="release-deferred-bug-level"),
        pytest.param("[release]\ndefer_piggyback = off\n", {}, id="release-defer-piggyback"),
        pytest.param("[release]\ndeep_verify = on\n", {}, id="release-deep-verify"),
        pytest.param(
            "[release]\ndeferred_bugs = maybe\n[training]\ndeferred_bugs = keep-me\n", {}, id="release-other-section"
        ),
    ],
)
def test_running_the_remedy_of_a_refused_load_lets_the_next_load_pass(tmp_path, cfg, env):
    problem, contract = refuse(tmp_path, cfg, env=env)

    assert problem == ""
    assert remedy_clears(tmp_path, contract["remedy"], env=env)


@pytest.mark.rule("CFG-04")
def test_a_bad_value_of_a_warning_only_key_warns_once_and_its_default_is_used(tmp_path):
    cfg = write_cfg(
        tmp_path / "root",
        "[testing]\ndetached_wait_seconds = 2m\nlive_temp_check = loud\n",
    )
    script = f"""
    {LOAD} || exit
    config_testing_detached_wait_seconds "$CFG"
    config_testing_live_temp_check "$CFG"
    """

    result = with_loader(tmp_path, cfg, script)

    assert result.returncode == 0, result.stderr
    assert result.stdout.split() == ["110", "warn"]
    warnings = [line for line in result.stderr.splitlines() if "WARNING" in line]
    keys = (
        "detached_wait_seconds",
        "live_temp_check",
    )
    assert [sum(key in line for line in warnings) for key in keys] == [1, 1]


@pytest.mark.rule("CFG-04", "PROV-06")
def test_a_boolean_outside_wake_spelled_otherwise_is_refused_and_its_remedy_lets_the_next_load_pass(tmp_path):
    problems = {}
    for (section, key), default in BOOLEAN_DEFAULTS.items():
        for value in ("on", "yes", "True"):
            problem, contract = refuse(tmp_path, f"[{section}]\n{key} = {value}\n")
            message = contract.get("message", "")
            if not problem and contract["error"] != f"config_loader.{section}.not_a_boolean":
                problem = f"error key {contract['error']}"
            if not problem and not all(part in message for part in (key, f"'{value}'", "root/kanban.cfg")):
                problem = f"message names not the key, the value and the file: {message}"
            if not problem and value == "on" and not remedy_clears(tmp_path, contract["remedy"]):
                problem = f"the remedy did not let the next load pass: {contract['remedy']}"
            if problem:
                problems[f"[{section}] {key} = {value}"] = problem

    assert problems == {}


@pytest.mark.rule("CFG-04", "PROV-06")
@pytest.mark.parametrize("value", ["true", "false", "", None], ids=["true", "false", "empty", "absent"])
def test_a_boolean_outside_wake_reads_true_or_false_and_an_absent_or_empty_one_its_default(tmp_path, value):
    text = "" if value is None else "".join(f"[{section}]\n{key} = {value}\n" for section, key in BOOLEAN_DEFAULTS)
    cfg = write_cfg(tmp_path / "root", text)

    result = with_loader(tmp_path, cfg, f"{LOAD} && {BOOLEAN_READS} && {DUMP}")

    assert result.returncode == 0, result.stderr
    got = exports(tmp_path)
    want = list(BOOLEAN_DEFAULTS.values()) if value in ("", None) else [value] * len(BOOLEAN_DEFAULTS)
    assert got["SWITCHES"].split() + [got["PGAI_DASHBOARD_REDRAW_ON_CHANGE"]] == want


@pytest.mark.rule("CFG-04")
def test_an_unknown_name_warns_with_the_nearest_known_one_and_a_retired_key_draws_a_note(
    tmp_path,
):
    cfg = write_cfg(
        tmp_path / "root",
        "[dashbord]\nmax_rows = 9\n[wake]\nmax_task_secnds = 9\n[providers]\ninitial = claude\n",
    )

    result = with_loader(tmp_path, cfg, f"set -euo pipefail; {LOAD}")

    assert result.returncode == 0, result.stderr
    lines = result.stderr.splitlines()
    section = [line for line in lines if "[dashbord]" in line]
    key = [line for line in lines if "max_task_secnds" in line]
    retired = [line for line in lines if "initial" in line]
    assert [len(section), len(key), len(retired)] == [1, 1, 1]
    assert "WARNING" in section[0] and "[dashboard]" in section[0]
    assert "WARNING" in key[0] and "max_task_seconds" in key[0]
    assert "NOTE" in retired[0] and "WARNING" not in retired[0]


@pytest.mark.rule("CFG-04")
def test_an_unknown_key_written_twice_draws_one_warning(tmp_path):
    cfg = write_cfg(tmp_path / "root", "[wake]\nmax_task_secnds = 9\nmax_task_secnds = 10\n")

    result = with_loader(tmp_path, cfg, LOAD)

    assert result.returncode == 0, result.stderr
    assert sum("WARNING" in line and "max_task_secnds" in line for line in result.stderr.splitlines()) == 1


@pytest.mark.rule("CFG-04")
def test_two_unknown_keys_and_one_unknown_key_in_two_sections_each_draw_their_own_warning(tmp_path):
    cfg = write_cfg(
        tmp_path / "root",
        "[wake]\nmax_task_secnds = 9\npause_betwen_tasks = 1\nshared_typo = 1\n[testing]\nshared_typo = 2\n",
    )

    result = with_loader(tmp_path, cfg, LOAD)

    assert result.returncode == 0, result.stderr
    warnings = [line for line in result.stderr.splitlines() if "WARNING" in line]
    names = ("max_task_secnds", "pause_betwen_tasks", "[wake] shared_typo", "[testing] shared_typo")
    assert [sum(name in line for line in warnings) for name in names] == [1, 1, 1, 1]


# --- One character is one character in every locale ---


@pytest.mark.rule("CFG-05")
@pytest.mark.parametrize("locale", ["C", "POSIX", "C.UTF-8", "unset"])
def test_a_status_glyph_of_one_character_loads_under_any_locale(tmp_path, locale):
    cfg = write_cfg(tmp_path / "root", "")
    script = """
    for glyph in x é ● 🚀 ●●; do
        printf '[dashboard]\\ndashboard_status_glyph = %s\\n' "$glyph" > "$CFG"
        (load_config "$CFG" 2>/dev/null; printf '%s %s\\n' "$?" "${DASHBOARD_STATUS_GLYPH:-}")
    done > "$DUMP"
    """

    with_loader(tmp_path, cfg, script, {} if locale == "unset" else {"LC_ALL": locale}, lang="")

    answers = (tmp_path / "dump").read_bytes().decode("utf-8").splitlines()
    assert answers == ["0 x", "0 é", "0 ●", "0 🚀", "1 "]


@pytest.mark.rule("CFG-05")
def test_a_wake_ends_with_the_same_status_in_every_locale(tmp_path, two_project_root, recording_shims):
    recording_shims.add("claude")
    env = {"PGAI_AGENT_KANBAN_ROOT_PATH": str(two_project_root)}
    statuses = {}
    for glyph in ("●", "●●"):
        cfg = write_cfg(two_project_root, f"[dashboard]\ndashboard_status_glyph = {glyph}\n")
        for locale in ("C.UTF-8", "C"):
            wake = with_loader(
                tmp_path,
                cfg,
                "bash scripts/wake.sh --agent=coder",
                env | {"LC_ALL": locale},
                path_dirs=(recording_shims.bin_dir,),
            )
            statuses[glyph, locale] = wake.returncode

    assert (statuses["●", "C.UTF-8"], statuses["●", "C"]) == (0, 0)
    assert statuses["●●", "C.UTF-8"] == statuses["●●", "C"] != 0


# --- One default per key, and the example shows it ---


@pytest.mark.rule("CFG-06")
def test_the_shipped_example_loads_to_the_same_settings_as_a_file_with_no_keys(
    tmp_path,
):
    testing = (
        'TESTING_KEYS="$(config_testing_workers; config_testing_coverage; config_testing_pre_merge_affected_cap;'
        ' config_testing_detached_wait_seconds; config_testing_live_temp_check)"; export TESTING_KEYS'
    )
    switches = BOOLEAN_READS
    settings = []
    for text in ("", (REPO_ROOT / "kanban.cfg_example").read_text(encoding="utf-8")):
        cfg = write_cfg(tmp_path / "root", text)
        result = with_loader(
            tmp_path,
            cfg,
            f"{LOAD} && config_cleanup_tunables && {testing} && {switches} && {DUMP}",
        )
        assert result.returncode == 0, result.stderr
        settings.append(exports(tmp_path))
    absent, example = settings

    # A model is shipped, not defaulted, and the block reasons' default is applied by their reader, not the loader.
    left_out = {f"PGAI_{role}_MODEL" for role in ROLES} | {"SYSTEMIC_BLOCK_REASONS"}
    names = (absent.keys() | example.keys()) - left_out
    assert {
        "MAX_TASKS_PER_WAKE",
        "PGAI_CLEANUP_RETENTION_DAYS",
        "TESTING_KEYS",
        "SWITCHES",
    } <= names
    assert {n: (absent.get(n), example.get(n)) for n in names if absent.get(n) != example.get(n)} == {}


@pytest.mark.rule("CFG-06")
def test_the_shipped_example_holds_only_registered_keys_and_sets_the_ship_posture(
    tmp_path,
):
    cfg = write_cfg(
        tmp_path / "root",
        (REPO_ROOT / "kanban.cfg_example").read_text(encoding="utf-8"),
    )

    result = with_loader(
        tmp_path,
        cfg,
        f'{LOAD} && config_cleanup_tunables && printf "%s\\n" "$(config_get release ship_posture)"',
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout == "always\n"
    assert [line for line in result.stderr.splitlines() if "WARNING" in line or "NOTE" in line] == []


# --- Reasoning effort and the thinking switch ---


@pytest.mark.rule("PROV-06")
@pytest.mark.parametrize("line", ["", "llm_effort =\n"], ids=["absent", "blank"])
def test_without_a_reasoning_effort_no_role_gets_one(tmp_path, line):
    got = load(tmp_path, f"[providers]\nactive = claude\n{line}")

    assert [name for name in got if name.endswith("_EFFORT")] == []


@pytest.mark.rule("PROV-06")
@pytest.mark.parametrize(
    ("provider", "effort"),
    [
        pytest.param("claude", "max", id="on-the-claude-list"),
        pytest.param("codex", "minimal", id="on-the-codex-list"),
        pytest.param("listless", "whatever", id="provider-with-no-list"),
    ],
)
def test_an_effort_the_provider_accepts_or_cannot_judge_reaches_every_role(tmp_path, provider, effort):
    got = load(tmp_path, f"[providers]\nactive = {provider}\nllm_effort = {effort}\n")

    assert {role: got.get(f"PGAI_{role}_EFFORT") for role in ROLES} == dict.fromkeys(ROLES, effort)


@pytest.mark.rule("PROV-06")
@pytest.mark.parametrize(
    ("provider", "effort", "variable"),
    [
        pytest.param("claude", "minimal", None, id="minimal-under-claude"),
        pytest.param("codex", "max", None, id="max-under-codex"),
        pytest.param("codex", "max", "PGAI_TESTER_EFFORT", id="one-roles-variable"),
    ],
)
def test_an_effort_not_on_the_providers_list_fails_the_load_before_any_cli_call(
    tmp_path, recording_shims, provider, effort, variable
):
    for name in ("claude", "codex"):
        recording_shims.add(name)
    providers = f"[providers]\nactive = {provider}\n"
    cfg = write_cfg(tmp_path / "root", providers + ("" if variable else f"llm_effort = {effort}\n"))

    result = with_loader(
        tmp_path,
        cfg,
        LOAD,
        {variable: effort} if variable else {},
        path_dirs=(recording_shims.bin_dir,),
    )

    contract = parse_error_contract(result.stderr)
    assert result.returncode != 0
    assert contract["error"] == "config_loader.providers.invalid_effort"
    assert contract["remedy"]
    assert all(part in contract["message"] for part in (variable or "llm_effort", effort, provider))
    assert recording_shims.calls == []


@pytest.mark.rule("CFG-04")
@pytest.mark.parametrize(
    ("line", "env"),
    [
        pytest.param("llm_effort = minimal\n", {}, id="in-the-file"),
        pytest.param("", {"PGAI_TESTER_EFFORT": "minimal"}, id="in-a-variable"),
    ],
)
def test_running_the_remedy_of_a_refused_effort_lets_the_next_load_pass(tmp_path, line, env):
    problem, contract = refuse(tmp_path, f"[providers]\nactive = claude\n{line}", env=env)

    assert problem == ""
    assert remedy_clears(tmp_path, contract["remedy"], env=env)


# --- The runaway detector's thresholds --------------------------------------------------------------------------


@pytest.mark.rule("CFG-04", "OVW-11")
def test_a_runaway_threshold_that_is_not_a_whole_number_stops_a_wake_at_its_config_load(
    tmp_path,
):
    bad = {
        "runaway_releases_per_hour": "five",
        "runaway_rc_cycles_per_day": "-2",
        "runaway_reason_repeats": "3.0",
        "runaway_inbox_entries_per_day": "20 a day",
    }
    problems = {}
    for key, value in bad.items():
        wake = f"set -euo pipefail; {LOAD}; echo started"
        problem, contract = refuse(tmp_path, f"[overwatch]\n{key} = {value}\n", wake)
        if problem or key not in contract["message"] or value not in contract["message"]:
            problems[key] = problem or contract["message"]

    assert problems == {}


@pytest.mark.rule("OVW-11")
@pytest.mark.parametrize("value", [pytest.param("0", id="off"), "40", pytest.param("", id="blank")])
def test_an_accepted_runaway_threshold_loads_and_is_not_called_an_unknown_key(tmp_path, value):
    keys = (
        "releases_per_hour",
        "rc_cycles_per_day",
        "reason_repeats",
        "inbox_entries_per_day",
    )
    cfg = write_cfg(
        tmp_path / "root",
        "[overwatch]\n" + "".join(f"runaway_{key} = {value}\n" for key in keys),
    )

    result = with_loader(tmp_path, cfg, f"set -euo pipefail; {LOAD}; echo started")

    assert result.returncode == 0, result.stderr
    assert result.stdout == "started\n"
    assert [line for line in result.stderr.splitlines() if "runaway" in line] == []
