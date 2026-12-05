"""
test_wake_batch_agent_parse.py
==============================
wake-batch.sh reads the agent from its arguments the way the provider wake
scripts read them (scripts/lib/wake_batch_guard.sh::wake_batch_guard_agent),
and refuses when it cannot. The guard and the wake entry
(scripts/lib/wake_entry.sh) read the agent through one reader,
wake_agent_from_args (scripts/lib/wake_agents.sh):

  1. Every form the provider wake scripts accept -- --agent=coder,
     --agent coder, -a coder, the legacy positional coder -- names coder,
     alone or after any value-taking option (-s 21, --sleep 21, --sleep=21,
     --max-tasks 3, --max-tasks=3): the option's value is never read as
     the agent.
  2. A firing from which no agent can be determined -- a name the wake
     entry does not run, such as a mistyped --agent=codr, included -- exits
     1, prints the dual-channel refusal (error key, message, runnable
     remedy), starts no provider wake script and writes nothing under
     locks/. The guard and the wake entry read one agent list
     (scripts/lib/wake_agents.sh), and wake_batch_guard_take writes nothing
     for a name outside it.
  3. --help keeps exiting 0, its Exit codes text names the refusal, and a
     --help after other arguments still prints the usage rather than
     refusing.
  4. One table of argument lists, each naming one agent or none: the guard
     and a real wake entry firing (scripts/wake/claude.sh, against a root
     whose active provider is another, so it exits right after reading its
     arguments) name the same agent, or both refuse. --agent=X, --agent X
     and -a X are read anywhere, the last one winning; else the one
     positional word, wherever it stands; two positional words are refused.
  5. In a throwaway kanban root with a stub provider CLI, `wake.sh coder`,
     `wake-batch.sh --max-tasks=1 coder` and `wake-batch.sh --sleep=0
     coder` dispatch the queued task as `--agent=coder` does, printing the
     deprecation warning; `wake.sh coder writer` exits 1 and dispatches
     nothing.

The firing tests copy wake-batch.sh, scripts/lib/ and
config/default_palette.txt into a throwaway install whose wake/claude.sh is
a stub, under a sandbox kanban root built from the five live-install names
(docs/test-authoring-guidelines.md "Live-install safety"). No real wake,
provider or project is touched.
"""

from __future__ import annotations

import pathlib
import shutil
import subprocess
import sys

import pytest

from pgai_agent_kanban.lib.error_contract import parse_error_contract
from tests.fixtures.claude_provider_stub import call_count
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.test_dispatch_hold_systemic_blocks import _WAKE_TIMEOUT_S, _output, _Sandbox

_TEAM_DIR = pathlib.Path(__file__).resolve().parents[2]
_SCRIPTS = _TEAM_DIR / "scripts"
_GUARD_LIB = _SCRIPTS / "lib" / "wake_batch_guard.sh"
_AGENTS_LIB = _SCRIPTS / "lib" / "wake_agents.sh"

# The stub provider wake: records that it ran and the project its batch is
# scoped to, then exits 0.
_STUB_WAKE = """#!/usr/bin/env bash
echo "ran pid=$$ args=$*" >> "$PGAI_AGENT_KANBAN_ROOT_PATH/stub-ran"
exit 0
"""

_AGENT_FORMS = (
    ("--agent=coder",),
    ("--agent", "coder"),
    ("-a", "coder"),
    ("coder",),
)

_VALUE_OPTIONS = (
    (),
    ("-s", "21"),
    ("--sleep", "21"),
    ("--sleep=21",),
    ("--max-tasks", "3"),
    ("--max-tasks=3",),
)


def _diagnostic(result: subprocess.CompletedProcess) -> str:
    return f"--- stdout ---\n{result.stdout}\n--- stderr ---\n{result.stderr}"


def _guard_agent(*args: str) -> subprocess.CompletedProcess:
    """Run wake_batch_guard_agent over *args* in a fresh bash."""
    return subprocess.run(
        [
            "bash",
            "-c",
            'set -euo pipefail; source "$1"; shift; wake_batch_guard_agent "$@"',
            "guard-agent",
            str(_GUARD_LIB),
            *args,
        ],
        capture_output=True,
        text=True,
        cwd=str(_TEAM_DIR),
        timeout=30,
        check=False,
    )


@pytest.mark.parametrize("form", _AGENT_FORMS, ids=lambda f: " ".join(f))
@pytest.mark.parametrize("options", _VALUE_OPTIONS, ids=lambda o: " ".join(o) or "no-option")
def test_every_accepted_form_names_the_agent_after_any_value_option(options, form) -> None:
    result = _guard_agent(*options, *form)
    assert result.returncode == 0, _diagnostic(result)
    assert result.stdout == "coder\n", f"arguments {[*options, *form]} must name coder\n" + _diagnostic(result)


def test_a_short_sleep_value_before_the_agent_is_not_read_as_the_agent() -> None:
    result = _guard_agent("-s", "21", "--agent=coder")
    assert result.stdout == "coder\n", _diagnostic(result)


def test_the_last_agent_option_wins_as_in_the_provider_wake_scripts() -> None:
    result = _guard_agent("coder", "--agent=pm")
    assert result.stdout == "pm\n", _diagnostic(result)


@pytest.mark.parametrize(
    "args",
    [
        (),
        ("--sleep=0",),
        ("-s", "21"),
        ("--max-tasks", "3"),
        ("--agent",),
        ("-a",),
        ("--agent=Not A Role",),
        ("--agent=codr",),
        ("-a", "coderx"),
        ("codr",),
    ],
    ids=lambda a: " ".join(a) or "no-arguments",
)
def test_an_argument_list_naming_no_known_agent_names_none(args) -> None:
    result = _guard_agent(*args)
    assert result.returncode == 0, _diagnostic(result)
    assert result.stdout == "", _diagnostic(result)


def _shared_agents() -> list[str]:
    result = subprocess.run(
        ["bash", "-c", 'source "$1"; echo "$WAKE_VALID_AGENTS"', "agents", str(_AGENTS_LIB)],
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    )
    return result.stdout.split()


def test_every_agent_the_wake_entry_runs_is_named() -> None:
    agents = _shared_agents()
    assert {"pm", "coder", "writer", "tester", "cm", "po", "overwatch"} <= set(agents), agents
    for agent in agents:
        result = _guard_agent(f"--agent={agent}")
        assert result.stdout == f"{agent}\n", _diagnostic(result)


def test_the_wake_entry_validates_against_the_same_agent_list(tmp_path) -> None:
    root = tmp_path / "sandbox"
    root.mkdir()
    env = build_scrubbed_env(
        home_dir=tmp_path,
        extra_env={
            "KANBAN_ROOT": str(root),
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "scratch"),
        },
    )
    result = subprocess.run(
        ["bash", str(_SCRIPTS / "wake" / "claude.sh"), "--agent=codr"],
        capture_output=True,
        text=True,
        env=env,
        cwd=str(tmp_path),
        timeout=60,
        check=False,
    )
    assert result.returncode == 1, _diagnostic(result)
    assert "unknown agent 'codr'" in result.stderr, _diagnostic(result)
    assert f"Valid agents: {' '.join(_shared_agents())}" in result.stderr, _diagnostic(result)


def test_the_guard_writes_nothing_for_an_agent_outside_the_list(tmp_path) -> None:
    root = tmp_path / "root"
    (root / "projects" / "demo").mkdir(parents=True)
    result = subprocess.run(
        [
            "bash",
            "-c",
            'source "$1"; rc=0; wake_batch_guard_take "$2" codr demo "$$" || rc=$?; echo "RC=$rc"',
            "guard-take",
            str(_GUARD_LIB),
            str(root),
        ],
        capture_output=True,
        text=True,
        cwd=str(_TEAM_DIR),
        timeout=30,
        check=False,
    )
    assert "RC=2" in result.stdout, _diagnostic(result)
    assert not (root / "locks").exists(), sorted(p.name for p in (root / "locks").iterdir())


@pytest.fixture
def install(tmp_path: pathlib.Path) -> dict:
    scripts = tmp_path / "install" / "scripts"
    scripts.mkdir(parents=True)
    shutil.copy(_SCRIPTS / "wake-batch.sh", scripts / "wake-batch.sh")
    shutil.copytree(_SCRIPTS / "lib", scripts / "lib", ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    (tmp_path / "install" / "config").mkdir()
    shutil.copy(_TEAM_DIR / "config" / "default_palette.txt", tmp_path / "install" / "config" / "default_palette.txt")
    (scripts / "wake").mkdir()
    stub = scripts / "wake" / "claude.sh"
    stub.write_text(_STUB_WAKE, encoding="utf-8")
    stub.chmod(0o755)
    root = tmp_path / "sandbox"
    (root / "tmp").mkdir(parents=True)
    (root / "projects" / "demo").mkdir(parents=True)
    (root / "projects.cfg").write_text("[project:demo]\npriority=1\nenabled=true\n", encoding="utf-8")
    return {"script": scripts / "wake-batch.sh", "root": root, "tmp": tmp_path}


def _fire(install: dict, *args: str) -> subprocess.CompletedProcess:
    root = install["root"]
    env = build_scrubbed_env(
        home_dir=install["tmp"] / "home",
        extra_env={
            "KANBAN_ROOT": str(root),
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(root / "tmp"),
        },
    )
    for name in ("PGAI_TASKS_DIR", "PGAI_PROJECT_ROOT", "PGAI_PROJECT_NAME"):
        env.pop(name, None)
    return subprocess.run(
        ["bash", str(install["script"]), *args],
        capture_output=True,
        text=True,
        env=env,
        cwd=str(install["tmp"]),
        timeout=60,
        check=False,
    )


@pytest.mark.parametrize(
    "args", [("--sleep=0",), ("-s", "21"), ("--agent=Not A Role",), ("--agent=codr",), ("codr",)], ids=" ".join
)
def test_a_firing_naming_no_agent_refuses_and_starts_nothing(install, args) -> None:
    result = _fire(install, *args)

    assert result.returncode == 1, _diagnostic(result)
    contract = parse_error_contract(result.stderr)
    assert contract is not None, "no dual-channel refusal on stderr\n" + _diagnostic(result)
    assert contract["error"] == "wake_batch.agent_undetermined", _diagnostic(result)
    assert "no agent could be determined" in contract["message"], _diagnostic(result)
    assert "<" not in contract["remedy"] and "--agent=" in contract["remedy"], _diagnostic(result)
    assert not (install["root"] / "stub-ran").exists(), "a provider wake script ran\n" + _diagnostic(result)
    locks = install["root"] / "locks"
    written = sorted(p.name for p in locks.iterdir()) if locks.exists() else []
    assert written == [], f"files were written under locks/: {written}\n" + _diagnostic(result)


def test_the_refusal_remedy_runs_as_printed(install) -> None:
    refused = _fire(install, "--sleep=0")
    remedy = parse_error_contract(refused.stderr)["remedy"]
    script = str(install["script"])
    assert remedy.startswith(script + " "), _diagnostic(refused)

    result = _fire(install, *remedy[len(script) + 1 :].split())

    assert result.returncode == 0, _diagnostic(result)
    assert (install["root"] / "stub-ran").exists(), "the remedy started no batch\n" + _diagnostic(result)


def test_a_short_sleep_before_the_agent_guards_that_agent(install) -> None:
    result = _fire(install, "-s", "0", "--agent=coder")

    assert result.returncode == 0, _diagnostic(result)
    locks = install["root"] / "locks"
    assert (locks / "wake-batch-coder-demo.record").is_file(), _diagnostic(result)
    assert not (locks / "wake-batch-0-demo.record").exists(), _diagnostic(result)


@pytest.mark.parametrize("args", [("--help",), ("-h",), ("--sleep=0", "--help"), ("-s", "21", "-h")], ids=" ".join)
def test_help_exits_0_and_names_the_refusal(install, args) -> None:
    result = _fire(install, *args)

    assert result.returncode == 0, _diagnostic(result)
    assert result.stdout.startswith("Usage: wake-batch.sh"), _diagnostic(result)
    exit_codes = " ".join(result.stdout.split("Exit codes:", 1)[1].split("Examples:", 1)[0].split())
    assert "no agent could be determined from the arguments" in exit_codes, _diagnostic(result)
    assert not (install["root"] / "stub-ran").exists(), "a provider wake script ran\n" + _diagnostic(result)


# --- one table for the guard and the wake entry --------------------------------

# (argument list, the agent it names, or None when it names none)
_SHARED_AGENT_TABLE = (
    (("--agent=coder",), "coder"),
    (("--agent", "coder"), "coder"),
    (("-a", "coder"), "coder"),
    (("coder",), "coder"),
    (("--max-tasks=1", "coder"), "coder"),
    (("--max-tasks=1", "coder", "--sleep=0"), "coder"),
    (("--sleep=0", "coder"), "coder"),
    (("-s", "0", "coder"), "coder"),
    (("--max-tasks", "3", "coder"), "coder"),
    (("coder", "--agent=pm"), "pm"),
    (("--agent=pm", "coder"), "pm"),
    (("--agent=pm", "-a", "writer"), "writer"),
    (("-a", "writer", "--sleep=0", "--agent", "pm"), "pm"),
    (("coder", "writer"), None),
    (("--max-tasks=1", "coder", "writer"), None),
    (("--agent=pm", "coder", "writer"), None),
    (("coder", "-a"), None),
    (("--agent",), None),
    (("--agent=",), None),
    (("--agent=", "coder"), None),
    (("--agent=codr",), None),
    (("codr",), None),
    ((), None),
    (("--sleep=0",), None),
    (("-s", "0"), None),
)


def _entry_agent(tmp_path: pathlib.Path, *args: str) -> str | None:
    """The agent a real wake entry firing reads from *args*, or None when it
    refuses them (exit 1). The root's active provider is codex, so the claude
    entry exits 0 right after reading and validating its arguments, naming the
    agent in its one line."""
    root = tmp_path / "entry-root"
    root.mkdir(exist_ok=True)
    (root / "kanban.cfg").write_text("[providers]\nactive = codex\n", encoding="utf-8")
    env = build_scrubbed_env(
        home_dir=tmp_path,
        extra_env={
            "KANBAN_ROOT": str(root),
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "scratch"),
        },
    )
    result = subprocess.run(
        ["bash", str(_SCRIPTS / "wake" / "claude.sh"), *args],
        capture_output=True,
        text=True,
        env=env,
        cwd=str(tmp_path),
        timeout=60,
        check=False,
    )
    if result.returncode == 1:
        return None
    assert result.returncode == 0, _diagnostic(result)
    marker = "): active-provider is 'codex'"
    line = next((ln for ln in result.stderr.splitlines() if marker in ln), "")
    assert line, "the entry did not reach its active-provider exit\n" + _diagnostic(result)
    return line.split("wake-claude(", 1)[1].split(marker, 1)[0]


@pytest.mark.parametrize(
    ("args", "agent"), _SHARED_AGENT_TABLE, ids=lambda v: " ".join(v) if isinstance(v, tuple) else str(v)
)
def test_the_guard_and_the_wake_entry_name_the_same_agent(tmp_path, args, agent) -> None:
    guard = _guard_agent(*args)
    assert guard.returncode == 0, _diagnostic(guard)
    assert guard.stdout == (f"{agent}\n" if agent else ""), f"guard on {list(args)}\n" + _diagnostic(guard)
    assert _entry_agent(tmp_path, *args) == agent, f"wake entry on {list(args)}"


def test_the_wake_entry_refuses_two_positional_words_naming_the_fault(tmp_path) -> None:
    root = tmp_path / "entry-root"
    root.mkdir()
    env = build_scrubbed_env(
        home_dir=tmp_path,
        extra_env={"KANBAN_ROOT": str(root), "PGAI_AGENT_KANBAN_ROOT_PATH": str(root)},
    )
    result = subprocess.run(
        ["bash", str(_SCRIPTS / "wake" / "claude.sh"), "--max-tasks=1", "coder", "writer"],
        capture_output=True,
        text=True,
        env=env,
        cwd=str(tmp_path),
        timeout=60,
        check=False,
    )
    assert result.returncode == 1, _diagnostic(result)
    assert "ERROR: more than one positional argument" in result.stderr, _diagnostic(result)
    contract = parse_error_contract(result.stderr)
    assert contract is not None and contract["error"] == "wake_entry.extra_positional_argument", _diagnostic(result)
    assert contract["remedy"].endswith(" --agent=coder") and "<" not in contract["remedy"], _diagnostic(result)


# --- the legacy positional form, end to end ----------------------------------

_POSITIONAL_TASK = "CODER-20260101-001-positional-form"
_DEPRECATION = "WARNING: positional agent argument is deprecated."


def _wake_entry_point(box: _Sandbox, script: str, *args: str) -> subprocess.CompletedProcess:
    env = build_scrubbed_env(
        home_dir=box.tmp_path / "home",
        extra_path_dirs=[box.bin_dir, pathlib.Path(sys.executable).parent],
        extra_env={
            "KANBAN_ROOT": str(box.root),
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(box.root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(box.tmp_path / "scratch"),
            "PAUSE_BETWEEN_TASKS": "0",
        },
    )
    for name in ("PGAI_TASKS_DIR", "PGAI_PROJECT_ROOT", "PGAI_PROJECT_NAME"):
        env.pop(name, None)
    (box.tmp_path / "home").mkdir(exist_ok=True)
    return subprocess.run(
        ["bash", str(box.root / "scripts" / script), *args],
        cwd=box.tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=_WAKE_TIMEOUT_S,
    )


@pytest.mark.parametrize(
    ("script", "args", "deprecated"),
    [
        ("wake.sh", ("--agent=coder",), False),
        ("wake.sh", ("coder",), True),
        ("wake-batch.sh", ("--max-tasks=1", "coder"), True),
        ("wake-batch.sh", ("--sleep=0", "coder"), True),
    ],
    ids=[
        "wake.sh --agent=coder",
        "wake.sh coder",
        "wake-batch.sh --max-tasks=1 coder",
        "wake-batch.sh --sleep=0 coder",
    ],
)
def test_the_positional_agent_dispatches_as_the_agent_option_does(tmp_path, script, args, deprecated) -> None:
    box = _Sandbox(tmp_path)
    box.add_task(_POSITIONAL_TASK, state="BACKLOG")

    result = _wake_entry_point(box, script, *args)

    assert result.returncode == 0, _output(result)
    assert call_count(box.control_dir) == 1, _output(result)
    assert box.state(_POSITIONAL_TASK) == "DONE", _output(result)
    assert (_DEPRECATION in result.stderr) is deprecated, _output(result)
    assert "unknown option" not in result.stderr, _output(result)


def test_two_positional_words_dispatch_nothing(tmp_path) -> None:
    box = _Sandbox(tmp_path)
    box.add_task(_POSITIONAL_TASK, state="BACKLOG")

    result = _wake_entry_point(box, "wake.sh", "coder", "writer")

    assert result.returncode == 1, _output(result)
    assert call_count(box.control_dir) == 0, _output(result)
    assert box.state(_POSITIONAL_TASK) == "BACKLOG", _output(result)
