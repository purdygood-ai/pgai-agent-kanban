"""
config_loader_sandbox.py
========================
Runs one call of team/scripts/lib/config_loader.sh -- load_config,
config_startup_prelude or config_export_tunables -- in a throwaway kanban
root and turns it into a comparable record, and names the cases whose
records are checked in under config_loader_goldens/.

WHAT A CASE IS
--------------
A ``Case`` names the call, the kanban.cfg text the root carries (written
with CRLF line ends when ``crlf`` is set), the environment values layered
on the explicit base, and whether the root has a project directory, a user
config ($HOME/.config/pgai-kanban.cfg) or a failing ``python3`` ahead of the
real one on PATH. ``CASES`` holds them all:

  cfg-example           the shipped kanban.cfg_example, verbatim
  edge-lf / edge-crlf   duplicate sections, duplicate keys, keys above the
                        first header, inline comments, quoted values, tabs,
                        a value starting with '#', an unknown section and
                        key and a retired key -- once LF, once CRLF
  env-wins              edge-lf with every environment-first name preset
  warning-*, refusal-*, every message load_config prints: each refusal
  missing-*             stops the load, so each has its own case

WHAT A RECORD HOLDS
-------------------
``run_case`` returns the call's exit status, its stdout and stderr lines
and every exported variable at the end of the call (but PATH, HOME, LANG,
TZ and the shell's own PWD, OLDPWD, SHLVL and _), sorted by name. The
sandbox directory and this tree's team/ directory are masked as <SANDBOX>
and <TEAM>; nothing else is changed.

Every case runs with an environment built from an explicit set
(build_scrubbed_env), never the invoking shell's, and writes only under
the sandbox it is given (and the [paths] temp root kanban.cfg_example
names).

RECAPTURING THE GOLDENS
-----------------------
The checked-in goldens describe this tree's loader; a change that must not
alter what the loader exports or says is compared against them unchanged. Rewrite them only for a change that
deliberately alters that:

    cd team && python3 -m tests.fixtures.config_loader_sandbox --write-goldens DIR
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import os
import pathlib
import subprocess
import sys
import tempfile

from tests.fixtures.scrubbed_subprocess_env import TEST_RUN_ENV_NAMES, build_scrubbed_env

TEAM_DIR = pathlib.Path(__file__).resolve().parents[2]
REPO_ROOT = TEAM_DIR.parent
LOADER = TEAM_DIR / "scripts" / "lib" / "config_loader.sh"
CFG_EXAMPLE = REPO_ROOT / "kanban.cfg_example"
GOLDENS_DIR = pathlib.Path(__file__).resolve().parent / "config_loader_goldens"
GOLDENS_FILE = GOLDENS_DIR / "config-loader-calls.json"

PROJECT = "demo"
SANDBOX_TOKEN = "<SANDBOX>"
TEAM_TOKEN = "<TEAM>"
_HARNESS_NAMES = frozenset({"PATH", "HOME", "LANG", "TZ", "PWD", "OLDPWD", "SHLVL", "_"})
CALL_TIMEOUT_S = 60

# The call each case makes, as a bash body. $1 is the loader, $2 the export
# dump file, $3 the argument (the kanban.cfg path, the root, or empty).
_CALLS = {
    "load": 'load_config "$3"',
    "prelude": 'config_startup_prelude "$3"',
    "tunables": 'config_export_tunables "$3"',
    "tunables-recorded": "config_export_tunables",
}

_SCRIPT = r"""
source "$1"
{call}
_golden_status=$?
while IFS= read -r _golden_name; do
    case "$_golden_name" in PATH|HOME|LANG|TZ|PWD|OLDPWD|SHLVL|_) continue ;; esac
    printf '%s=%s\0' "$_golden_name" "${{!_golden_name}}"
done < <(compgen -e) > "$2"
exit "$_golden_status"
"""

# Every edge the one-pass reader must keep: keys above the first header,
# a header with blanks inside its brackets, duplicate sections and keys,
# inline comments after # and ;, quoted values, tabs around '=', a value
# that starts with '#', a value holding '=', an unknown section and key and
# a retired key. {sandbox} is the case's sandbox directory.
EDGE_CFG = """\
stray_above = 1
; a comment above the first header
[ paths ]
dev_tree_path = "/opt/example/dev tree"
tmp_root = {sandbox}/tmproot
tmp_subdir = kanban_tmp   # inline comment
[providers]
ai_auth_mode = "api_key"
active = claude
llm_effort = high ; inline semicolon comment
[wake]
max_tasks_per_wake = 7
max_tasks_per_wake = 9
pause_between_tasks =
stop_on_blocked = true
stop_file = {sandbox}/stop=file
systemic_block_reasons = 'storm_a storm_b'
kill_grace_seconds\t=\t45\t# tabs around
[dashboard]
dashboard_status_glyph = #
status_max_width = 200
rows_per_column = 30
[wake]
max_runtime_seconds = 7200
max_tasks_per_wake = 11
lock_wait_seconds = 60
[models.claude]
default = "claude-default-model"
coder = claude-coder-model
[models.claude]
tester = second-occurrence-tester
coder = ignored-second-coder
[discovery]
settle_seconds = 15
[cleanup]
retention_days = 14
[release]
deep_verify_freshness_window_days = 3
[providers]
initial = claude
[mystery]
x = 1
[wake]
max_task_secs = 10
"""

# Every name load_config resolves environment-first (an X="${X:-...}" read,
# or an [wake] key's env-over-cfg), with a value the cfg above does not hold.
ENV_WINS = {
    "PGAI_DEV_TREE_PATH": "/env/dev-tree",
    "PGAI_AGENT_KANBAN_TEMP_DIR": "{sandbox}/env-temp",
    "AI_AUTH_MODE": "env-auth",
    "PGAI_KANBAN_PM_MODE": "env-pm-mode",
    "PGAI_DISCOVERY_SETTLE_SECONDS": "61",
    "PGAI_DISCOVERY_REJECT_THRESHOLD": "62",
    "PGAI_DASHBOARD_STATUS_MAX_WIDTH": "63",
    "PGAI_DASHBOARD_ARM_TIMEOUT_SECONDS": "64",
    "PGAI_DASHBOARD_REDRAW_ON_CHANGE": "false",
    "PGAI_DASHBOARD_SLOW_REFRESH_SECONDS": "65",
    "PGAI_DASHBOARD_FULL_REPAINT_SECONDS": "66",
    "PGAI_DEEP_VERIFY_FRESHNESS_WINDOW_DAYS": "67",
    "DASHBOARD_ROWS_PER_COLUMN": "68",
    "DASHBOARD_STATUS_GLYPH": "%",
    "MAX_TASKS_PER_WAKE": "101",
    "MAX_RUNTIME_SECONDS": "102",
    "PAUSE_BETWEEN_TASKS": "103",
    "STOP_ON_BLOCKED": "false",
    "STOP_FILE": "{sandbox}/env-stop",
    "PM_MAX_TASKS": "104",
    "MAX_TASK_SECONDS": "105",
    "MAX_PROJECT_SECONDS": "106",
    "KILL_GRACE_SECONDS": "107",
    "TRANSIENT_RETRY_CAP": "108",
    "ZERO_PROGRESS_CAP": "109",
    "BLOCK_STORM_WINDOW": "110",
    "BLOCK_HOLD_CAP": "111",
    "USAGE_LIMIT_PAUSE_SECONDS": "112",
    "SYSTEMIC_BLOCK_REASONS": "env_reason",
    "LOCK_WAIT_SECONDS": "113",
    "LOCK_STARVATION_FIRINGS": "114",
    "MODEL_PREFLIGHT_TTL_SECONDS": "115",
    "MODEL_PREFLIGHT_TIMEOUT_SECONDS": "116",
    "IDLE_FULL_PASS_MINUTES": "117",
    "REMOTE_TIMEOUT_SECONDS": "118",
    "FETCH_EVERY_PASS": "true",
    "PGAI_CLEANUP_RETENTION_DAYS": "119",
    "PGAI_CLEANUP_TRIVIAL_LOG_BYTES": "120",
    "PGAI_CLEANUP_TRIVIAL_LOG_HOURS": "121",
    **{f"PGAI_{role}_MODEL": f"env-{role.lower()}-model" for role in ("PM", "CODER", "WRITER", "TESTER", "CM", "PO")},
    **{f"PGAI_{role}_EFFORT": "max" for role in ("PM", "CODER", "WRITER", "TESTER", "CM", "PO")},
}

_PROVIDERS = "[providers]\nactive = claude\n"


@dataclasses.dataclass(frozen=True)
class Case:
    call: str
    cfg: str | None
    env: tuple[tuple[str, str], ...] = ()
    crlf: bool = False
    project: bool = True
    user_config: str | None = None
    failing_python: bool = False
    argument: str = "cfg"  # "cfg", "root", "missing" or "none"


def _case(call: str, cfg: str | None, env: dict[str, str] | None = None, **kwargs) -> Case:
    return Case(call=call, cfg=cfg, env=tuple(sorted((env or {}).items())), **kwargs)


def _example_text() -> str:
    return CFG_EXAMPLE.read_text(encoding="utf-8")


CASES: dict[str, Case] = {
    "cfg-example": _case("load", "<example>"),
    "edge-lf": _case("load", EDGE_CFG),
    "edge-crlf": _case("load", EDGE_CFG, crlf=True),
    "env-wins": _case("load", EDGE_CFG, ENV_WINS),
    "warning-effort-unvalidated": _case("load", "[providers]\nactive = nolib\nllm_effort = whatever\n"),
    "warning-no-python-dev-tree-and-default": _case(
        "load", _PROVIDERS + '[paths]\ndev_tree_path = "/opt/example/tree"\n', failing_python=True
    ),
    "refusal-glyph-two-characters": _case("load", _PROVIDERS + "[dashboard]\ndashboard_status_glyph = ■■\n"),
    "refusal-glyph-two-ascii-c-locale": _case(
        "load", _PROVIDERS + "[dashboard]\ndashboard_status_glyph = ab\n", {"LC_ALL": "C"}
    ),
    "refusal-glyph-one-multibyte-c-locale": _case(
        "load", _PROVIDERS + "[dashboard]\ndashboard_status_glyph = ●\n", {"LC_ALL": "C"}
    ),
    "refusal-wake-integer-cfg": _case("load", _PROVIDERS + "[wake]\nmax_runtime_seconds = 300s\n"),
    "refusal-wake-integer-cfg-default-fn": _case("load", _PROVIDERS + "[wake]\nmax_task_seconds = abc\n"),
    "refusal-wake-integer-env": _case("load", _PROVIDERS, {"MAX_TASKS_PER_WAKE": "abc"}),
    "refusal-wake-boolean-cfg": _case("load", _PROVIDERS + "[wake]\nfetch_every_pass = yes\n"),
    "refusal-wake-boolean-env": _case("load", _PROVIDERS, {"FETCH_EVERY_PASS": "on"}),
    "refusal-deferred-bugs": _case("load", _PROVIDERS + "[release]\ndeferred_bugs = on\n"),
    "refusal-deferred-bug-level": _case("load", _PROVIDERS + "[release]\ndeferred_bug_level = critical\n"),
    "refusal-defer-piggyback": _case("load", _PROVIDERS + "[release]\ndefer_piggyback = maybe\n"),
    "refusal-deep-verify": _case("load", _PROVIDERS + "[release]\ndeep_verify = daily\n"),
    "refusal-providers-thinking": _case("load", _PROVIDERS + "llm_thinking_enabled = flase\n"),
    "refusal-providers-prompt-files": _case("load", _PROVIDERS + "prompt_files = maybe\n"),
    "refusal-providers-stack-in-system-prompt": _case(
        "load", _PROVIDERS + "stack_in_system_prompt = yes\n", project=False
    ),
    "refusal-dashboard-redraw-cfg": _case("load", _PROVIDERS + "[dashboard]\nredraw_on_change = on\n"),
    "refusal-dashboard-redraw-env": _case("load", _PROVIDERS, {"PGAI_DASHBOARD_REDRAW_ON_CHANGE": "env-redraw"}),
    "refusal-runaway-threshold": _case("load", _PROVIDERS + "[overwatch]\nrunaway_reason_repeats = 3x\n"),
    "refusal-effort-cfg": _case("load", _PROVIDERS + "llm_effort = extreme\n"),
    "refusal-effort-env": _case("load", _PROVIDERS, {"PGAI_CODER_EFFORT": "bogus"}),
    "missing-path": _case("load", _PROVIDERS, argument="none"),
    "missing-file": _case("load", _PROVIDERS, argument="missing"),
    "prelude": _case(
        "prelude", "[chain]\npm_mode = manual\n", argument="root",
        user_config="export PGAI_OPERATOR_NOTE=from-user-config\n",
    ),
    "prelude-user-config-wins": _case(
        "prelude", "[chain]\npm_mode = manual\n", argument="root", user_config="PGAI_KANBAN_PM_MODE=assisted\n"
    ),
    "prelude-rereads-an-inherited-cfg-value": _case(
        "prelude", "[chain]\npm_mode = manual\n",
        {"PGAI_KANBAN_PM_MODE": "automatic", "_PGAI_KANBAN_PM_MODE_FROM_CFG": "automatic"}, argument="root",
    ),
    "prelude-env-wins": _case("prelude", "[chain]\npm_mode = manual\n", {"PGAI_KANBAN_PM_MODE": "env"},
                              argument="root"),
    "tunables": _case("tunables", EDGE_CFG),
    "tunables-env-wins": _case("tunables", EDGE_CFG, ENV_WINS),
    "tunables-missing-file": _case("tunables", EDGE_CFG, argument="missing"),
    "tunables-recorded-root": _case("tunables-recorded", EDGE_CFG, argument="root"),
}


@dataclasses.dataclass
class Sandbox:
    base: pathlib.Path
    root: pathlib.Path
    home: pathlib.Path
    cfg: pathlib.Path
    stub_bin: pathlib.Path


def build_sandbox(base: pathlib.Path, case: Case) -> Sandbox:
    """A throwaway root for *case*: kanban.cfg, a project directory, HOME and
    (when asked) a user config and a failing python3."""
    root = base / "root"
    home = base / "home"
    stub_bin = base / "bin"
    for path in (root, home, stub_bin):
        path.mkdir(parents=True, exist_ok=True)
    if case.project:
        (root / "projects" / PROJECT).mkdir(parents=True, exist_ok=True)
    cfg = root / "kanban.cfg"
    if case.cfg is not None:
        text = _example_text() if case.cfg == "<example>" else case.cfg.replace("{sandbox}", str(base))
        if case.crlf:
            text = text.replace("\n", "\r\n")
        cfg.write_bytes(text.encode("utf-8"))
    if case.user_config is not None:
        (home / ".config").mkdir(parents=True, exist_ok=True)
        (home / ".config" / "pgai-kanban.cfg").write_text(case.user_config, encoding="utf-8")
    if case.failing_python:
        stub = stub_bin / "python3"
        stub.write_text("#!/bin/sh\necho 'python3: unavailable in this sandbox' >&2\nexit 1\n", encoding="utf-8")
        stub.chmod(0o755)
    return Sandbox(base=base, root=root, home=home, cfg=cfg, stub_bin=stub_bin)


def case_env(box: Sandbox, case: Case) -> dict[str, str]:
    """The call's environment: an explicit set plus the case's own values."""
    extra = {"TZ": "UTC"}
    if case.call == "tunables-recorded":
        extra["KANBAN_ROOT"] = str(box.root)
    extra.update({name: value.replace("{sandbox}", str(box.base)) for name, value in case.env})
    env = build_scrubbed_env(home_dir=box.home, extra_path_dirs=[box.stub_bin], extra_env=extra)
    # The goldens record every export of the loader alone, so the names
    # build_scrubbed_env carries from the test run (TEST_RUN_ENV_NAMES:
    # PGAI_TEST_TEMP_PARENT, PGAI_PROVIDER_TOOL_PATH) are dropped unless the
    # case sets one itself. Left in, each shows up as an export of its own,
    # and the scratch root would also rebase the default temp root under it.
    for name in TEST_RUN_ENV_NAMES:
        if name not in extra:
            env.pop(name, None)
    return env


def _argument(box: Sandbox, case: Case) -> str:
    return {
        "cfg": str(box.cfg),
        "root": str(box.root),
        "missing": str(box.root / "absent.cfg"),
        "none": "",
    }[case.argument]


def mask(text: str, box: Sandbox) -> str:
    return text.replace(str(TEAM_DIR), TEAM_TOKEN).replace(str(box.base), SANDBOX_TOKEN)


def run_call(box: Sandbox, case: Case, *, loader: pathlib.Path = LOADER, script: str | None = None,
             env: dict[str, str] | None = None) -> tuple[subprocess.CompletedProcess, dict[str, str]]:
    """Run the case's call (or *script* in its place) and return the process
    and the exported variables it left, unmasked."""
    dump = box.base / "exports.dump"
    body = _SCRIPT.format(call=script if script is not None else _CALLS[case.call])
    result = subprocess.run(
        ["bash", "-c", body, "config-loader-call", str(loader), str(dump), _argument(box, case)],
        capture_output=True,
        text=True,
        cwd=box.base,
        env=env if env is not None else case_env(box, case),
        timeout=CALL_TIMEOUT_S,
    )
    exports: dict[str, str] = {}
    if dump.exists():
        for item in dump.read_text(encoding="utf-8").split("\0"):
            if item:
                name, _, value = item.partition("=")
                exports[name] = value
    return result, exports


def run_case(base: pathlib.Path, name: str) -> dict:
    """The masked record of case *name*, run in a sandbox under *base*."""
    case = CASES[name]
    box = build_sandbox(base, case)
    result, exports = run_call(box, case)
    return {
        "exit_status": result.returncode,
        "stdout": mask(result.stdout, box).splitlines(),
        "stderr": mask(result.stderr, box).splitlines(),
        "exports": {key: mask(exports[key], box) for key in sorted(exports) if key not in _HARNESS_NAMES},
    }


def load_goldens() -> dict:
    return json.loads(GOLDENS_FILE.read_text(encoding="utf-8"))


def describe_mismatch(expected: dict, actual: dict) -> str:
    """One line per field that differs, naming the field and both values;
    empty when the records match."""
    lines = []
    for field in ("exit_status", "stdout", "stderr"):
        if expected.get(field) != actual.get(field):
            lines.append(f"{field}: expected {expected.get(field)!r}, got {actual.get(field)!r}")
    want, got = expected.get("exports", {}), actual.get("exports", {})
    for key in sorted(set(want) | set(got)):
        if want.get(key) != got.get(key):
            lines.append(f"export {key}: expected {want.get(key)!r}, got {got.get(key)!r}")
    return "\n".join(lines)


def write_goldens(dest: pathlib.Path, scratch: pathlib.Path) -> None:
    """Capture every case of this tree's loader into *dest*."""
    dest.mkdir(parents=True, exist_ok=True)
    records = {}
    for name in CASES:
        records[name] = run_case(pathlib.Path(tempfile.mkdtemp(prefix=f"{name}-", dir=scratch)), name)
    (dest / GOLDENS_FILE.name).write_text(json.dumps(records, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Recapture the config_loader.sh call goldens of this tree.")
    parser.add_argument("--write-goldens", metavar="DIR", required=True, type=pathlib.Path,
                        help=f"directory to write the goldens into (the checked-in ones are in "
                             f"{GOLDENS_DIR.relative_to(TEAM_DIR)})")
    args = parser.parse_args(argv)
    scratch_root = os.environ.get("PGAI_AGENT_KANBAN_TEMP_DIR") or None
    with tempfile.TemporaryDirectory(prefix="config-loader-goldens-", dir=scratch_root) as scratch:
        write_goldens(args.write_goldens, pathlib.Path(scratch))
    return 0


if __name__ == "__main__":
    sys.exit(main())
