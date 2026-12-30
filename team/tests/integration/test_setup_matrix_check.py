"""
test_setup_matrix_check.py
==========================
Integration tests for team/scripts/harness/setup-matrix-check.sh, run as a
subprocess from a foreign cwd with an environment built by
``build_scrubbed_env``: a stand-in HOME and a stand-in temp root of the
test's own.

Covered:
  * ``--help`` exits 0; an unknown option, an unknown ``--cell`` name and a
    ``--cell`` with no name exit 2 with the dual-channel error contract on
    stderr and create nothing under the temp root;
  * the plain cell, run in full: one ``PASS plain`` line and the summary,
    exit 0; the cell log names every probe of the probe list, in order,
    each with the exit code it expects and the one it gave; why.sh reports
    HALTED after halt.sh and no longer after unhalt.sh; each cell's HOME,
    crontab table, kanban root, temp root and tmux folder lie inside the
    cell's scratch folder; the claude stub's log holds exactly one dispatch
    call (from the PM wake) and nothing but version and login-status
    queries besides, the codex stub was only queried, and no engine stub
    was called; the run's own TMUX and TMUX_TMPDIR point into the test's
    tmp_path and nothing appears there, the cell's tmux server is not left
    running and no process carrying the cell's tmux folder outlives the run;
    the scratch folder is gone afterwards and the stand-in home and temp
    root are unchanged;
  * a probe that exits with a code other than its expected one (a claude
    stub that reports logged out, so provider-status.sh exits 3, not 0)
    fails the cell naming that probe, and no later probe runs;
  * a probe whose exit code matches but whose output holds a scanned
    pattern (seeded through a ``git`` stub) fails the cell: one FAIL line,
    with ``--deep-verify`` exactly one ``DEEP-VERIFY-FAIL setup-matrix/plain``
    line, the cell log written under ``PGAI_DEEP_VERIFY_LOG_DIR``; with
    ``--keep`` the scratch folder remains and its path is printed; without
    either the scratch folder is removed and the log the FAIL line names is
    kept;
  * the space-in-root cell, run in full: its HOME and kanban root hold a
    space, and so does the dev tree create-project.sh is given; every extra
    assertion passes (the job lines of the cell's crontab and of the
    install's scripts/cron-suggested.txt, and every dashboard pane armed);
  * the two-installs cell with ``--keep``: every extra assertion passes
    (each root's state unchanged by the other's cleanup.sh, the second's
    kill.sh refused for the first's session and leaving it, why.sh run from
    each root's folder reporting that install's project alone), and the kept
    scratch folder holds two kanban roots whose project temp subtrees both
    exist;
  * a scratch copy of the tree whose cron-suggested template has one job
    line with an unquoted root (``tests.fixtures.setup_matrix_tree``) fails
    the space-in-root cell naming that line, with exactly one
    ``DEEP-VERIFY-FAIL setup-matrix/space-in-root`` line;
  * the root-option, foreign-cwd and no-terminal cells, run together: one
    cell line each, in order, and the summary; with no root exported and the
    shell-env removed, every probe of root-option that runs a script of the
    install is given ``--kanban-root <root>`` right after the script; the
    foreign-cwd decoy raises on import; no-terminal passes, its first probe
    finding no controlling terminal and standard input closed, then the
    install (whose log names no /dev/tty) and the whole probe list;
  * seeded through a ``git`` stub at the scratch-repo probe: an
    unknown-option refusal fails root-option naming that probe, and an import
    of ``pgai_agent_kanban`` from the working directory reaches the decoy and
    fails foreign-cwd, whose kept decoy raises on import;
  * a scratch copy of the tree whose install.sh reads /dev/tty unguarded
    (``tests.fixtures.setup_matrix_tree``) fails no-terminal at its install;
  * the cron-path, old-python and commented-settings cells, run together, each
    pass: cron-path's crontab PATH line no longer names the stub folder while
    the shell PATH leads with it, and provider-status.sh exits 3 without
    saying ready; old-python's log lists every verb the operator verb
    manifest's reader returns, then the wake, the OVERWATCH sweep and both
    cleanup scripts, each refusing with python_version_guard.too_old and no
    Traceback; commented-settings annotates every key line of the shipped
    kanban.cfg_example and lists each of its keys with equal bash and Python
    values;
  * seeded: a crontab stub that puts its own folder back on the PATH line it
    lists makes provider-status.sh ready, failing cron-path at that probe; a
    tree copy whose halt.sh exits 0 first fails old-python naming verb:halt
    while still listing every verb; a tree copy whose halt-global.sh prints
    python_version_guard.too_old and then another error contract, and whose
    show.sh prints the refusal twice, fails old-python naming
    verb:halt-global, each verb's result line naming the extra key or the
    repeated refusal while halt.sh's single refusal stays ok; a tree copy whose
    kanban.cfg_example holds a key the two readers read apart fails
    commented-settings naming that key;
  * the project-variants and container-commands cells, run together, each
    pass: for each of the three projects (push_to_remote = false, an empty
    branch_prefix, a remote named upstream) open-rc.sh and cancel-rc.sh
    succeed and the RC branch is cut and removed where its settings put it;
    container-up.sh makes exactly one build and one run call through the stub
    engine, the run mounting the cell's home, kanban root and temp root, and
    the status, shell, down and foreign-image steps all pass; the podman stub
    is never called;
  * seeded: a ``git`` stub that names origin when it pushes for the upstream
    project fails project-variants naming that project; a tree copy whose
    image step builds twice fails container-commands as
    engine-calls:container-up.sh;
  * with PGAI_AGENT_WAKE_ACTIVE=1 the container-commands cell prints one
    SKIPPED line and, with ``--deep-verify``, one DEEP-VERIFY-PARTIAL line
    and no fail line; the run exits 0 and its summary counts the cell as
    skipped.
  * the upgrade-from-public cell, run on a scratch repository of the
    checkout that holds the checkout's tag for the last public version
    (``tests.fixtures.setup_matrix_tree``): it passes; the public version is
    installed, given a project and a crontab PATH line leading with the
    old-python stub, and upgraded with the four agent and skill flags; the
    log records VERSION, the crontab diff (the PATH line alone changed) and
    the ship posture before and after; then the probe list passes; the
    repository's HEAD, refs, worktrees and working tree are unchanged;
  * on a scratch repository that holds no tag for the last public version,
    upgrade-from-public fails as ``public-tag:<version>`` naming the missing
    tag, with exactly one ``DEEP-VERIFY-FAIL`` line, and installs nothing.
  * the cell stop meeting a process that has already exited (a ``ps`` stub
    listing a pid no kernel hands out, its command line naming the cell
    folder): setup_matrix_stop_cell_processes, called from an EXIT trap
    under ``set -euo pipefail`` after ``exit 0``, leaves the exit at 0 while
    still sending SIGTERM to a live process naming the folder and sparing
    the calling shell; a plain run whose cell passes exits 0, and one whose
    cell fails exits 1 with its FAIL line.

The full plain-cell run is the one representative install-and-probe case in
the default run (about 35 seconds); the seeded exit-code case stops at its
ninth probe (about 20 seconds); the seeded scan cases fail at their first
probe and take a few seconds. The space-in-root and two-installs cells each
run the probe list and their extra assertions (about a minute and two
minutes); the seeded space-in-root case stops after its install. The three
invocation cells run in one call (about a minute and a half at most); their
seeded cases stop at their second or third probe. The three interpreter
cells run in one call (about a minute and a half); their seeded cases take
about twenty to forty seconds each. The two project cells run in one call
(about a minute and a half); their seeded cases take about a minute each, and
the skipped cell a second. The upgrade cell runs in about a minute; its
missing-tag case stops before any install. The exited-process cases add one
plain run and one seeded exit-code run; the direct stop case takes under a
second. Nothing here is container-tier: no image is built
and no container started (container-commands drives a stub engine); the
dashboard runs on a tmux server inside the cell.
"""

from __future__ import annotations

import os
import pathlib
import re
import shlex
import shutil
import signal
import subprocess

import pytest

from pgai_agent_kanban.lib import semver
from pgai_agent_kanban.lib.operator_verb_manifest import verb_names
from tests.fixtures.binary_guard import require_binary
from tests.fixtures.process_progress import processes_carrying_env, reap_processes_carrying_env
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.fixtures.setup_matrix_tree import (
    SEEDED_SETTING_KEY,
    SEEDED_SETTING_PROBE,
    SEEDED_SETTING_SECTION,
    copy_tree_with_disagreeing_setting,
    copy_tree_with_doubled_image_build,
    copy_tree_with_install_tty_read,
    copy_tree_with_printed_contracts,
    copy_tree_with_unguarded_verb,
    copy_tree_with_unquoted_cron_root,
    checkout_version,
    last_public_version,
    scratch_repository_of_checkout,
)

_TEAM_DIR = pathlib.Path(__file__).resolve().parents[2]
_HARNESS = _TEAM_DIR / "scripts" / "harness" / "setup-matrix-check.sh"
_TIMEOUT_SECONDS = 600
# Where the seeded git stub finds the host's git (build_scrubbed_env's toolchain folders).
_TOOLCHAIN_DIRS = ("/usr/local/bin", "/usr/bin", "/bin")

_SUMMARY_RE = re.compile(r"^setup-matrix-check: (\d+) cell\(s\), (\d+) passed, (\d+) failed$")
_PROBE_RE = re.compile(r"^=== probe (\S+) \(expects exit (\d+)\)$")
_ASSERT_RE = re.compile(r"^=== assert (\S+(?: [^ (]\S*)?)(?: \(.*\))?$")

# Every probe of the probe list, in order, with the exit code it expects.
_PROBE_LIST = [
    ("install", 0),
    ("scratch-repo", 0),
    ("create-project", 0),
    ("init-project-git-repo", 0),
    ("intake", 0),
    ("wake-pm", 0),
    ("why", 2),
    ("kanban-status", 0),
    ("provider-status", 0),
    ("install-agents-list", 0),
    ("install-skills-list", 0),
    ("code-graph-status", 0),
    ("cost-report", 0),
    ("overwatch-sweep", 0),
    ("cleanup-dry-run", 0),
    ("cleanup", 0),
    ("halt", 0),
    ("why-halted", 5),
    ("unhalt", 0),
    ("why-unhalted", 2),
    ("dashboard-create", 0),
    ("dashboard-kill", 0),
]

# The space-in-root cell's extra assertions, in order.
_SPACE_IN_ROOT_ASSERTIONS = [
    "cron-job-lines crontab",
    "cron-job-lines scripts/cron-suggested.txt",
    "dashboard-panes-armed",
]

# The two-installs cell's extra assertions, in order.
_TWO_INSTALLS_ASSERTIONS = [
    "second-state-recorded",
    "second-unchanged-by-first-cleanup",
    "first-state-recorded",
    "first-unchanged-by-second-cleanup",
    "kill-refusal-names-other-install",
    "first-session-survives-refused-kill",
    "second-session-gone",
    "first-session-survives-second-kill",
    "first-session-gone",
    "second-folder-acts-on-second-install",
    "first-folder-acts-on-first-install",
]

# The invocation cells, in registry order.
_INVOCATION_CELLS = ["root-option", "foreign-cwd", "no-terminal"]

# The interpreter cells, in registry order.
_INTERPRETER_CELLS = ["cron-path", "old-python", "commented-settings"]

# What old-python runs after the manifest's verbs, in order.
_OLD_PYTHON_ENTRY_POINTS = ["wake", "overwatch-sweep", "cleanup", "cleanup-logs"]

# commented-settings' line for one key of kanban.cfg: section, key, the three values (shell-quoted, so a
# space in one is escaped), verdict.
_SETTING_RE = re.compile(
    r"^setting kanban\.cfg \[([^\]]*)\] (\S+) bash=(.*) python-line=(.*) python-parsed=(.*) (ok|FAIL)$", re.M
)

# The project cells, in registry order.
_PROJECT_CELLS = ["project-variants", "container-commands"]

# project-variants' projects, in order, and the steps each runs.
_VARIANT_PROJECTS = ["matrix-local", "matrix-unprefixed", "matrix-upstream"]
_VARIANT_PROBES = ["scratch-repo", "create-project", "init-project-git-repo", "open-rc", "cancel-rc"]
_VARIANT_ASSERTIONS = [
    "rc-opened",
    "rc-branch-cut",
    "rc-branch-remote",
    "rc-cancelled",
    "rc-branch-removed",
    "rc-branch-remote-removed",
]

# container-commands' probes after the probe list, with their expected exits, and its assertions.
_CONTAINER_PROBES = [
    ("crontab-without-wake-lines", 0),
    ("container-up", 0),
    ("container-status", 0),
    ("container-shell", 0),
    ("container-down", 0),
    ("container-status-down", 3),
    ("container-up-foreign-image", 1),
]
_CONTAINER_ASSERTIONS = [
    "first-declared-flavor",
    "engine-store-empty",
    "engine-calls:container-up.sh",
    "container-status-reports-it",
    "container-shell-attached",
    "container-shell-exec",
    "container-down-removed",
    "foreign-image-refused",
    "foreign-image-not-run",
]

_WAKE_SKIP_REASON = (
    "inside an agent wake (PGAI_AGENT_WAKE_ACTIVE=1) the container commands skip by design;"
    " nothing was installed or run"
)

# upgrade-from-public's steps before the probe list, with their expected exits, and its assertions
# ({public} is the last public version).
_UPGRADE_PROBES = [
    ("install-public", 0),
    ("scratch-repo-public", 0),
    ("create-project-public", 0),
    ("install-crontab-public", 0),
    ("kanban-status-public", 0),
    ("upgrade", 0),
    ("kanban-status-upgraded", 0),
]
_UPGRADE_ASSERTIONS = [
    "public-tag:{public}",
    "public-tree",
    "crontab-path-old-python",
    "ship-posture-before",
    "tree-under-test",
    "version-is-new",
    "crontab-path-new-python",
    "crontab-other-lines-kept",
    "ship-posture-unchanged",
]
_UPGRADE_FLAGS = ["--add-claude-agents", "--add-claude-skills", "--add-codex-agents", "--add-codex-skills"]

_OLD_PYTHON_RESULT_RE = re.compile(
    r"^old-python (\S+) exit (\d+) too_old (yes|no) traceback (yes|no) (ok|FAIL .*)$", re.M
)


@pytest.fixture(autouse=True)
def _require_git() -> None:
    """Every cell builds a scratch repository and bare remote with git."""
    require_binary("git", label="setup-matrix-check")


def _paths(tmp_path: pathlib.Path) -> dict[str, pathlib.Path]:
    names = ("home", "temp", "elsewhere", "dv-logs", "extra-stubs", "operator-tmux")
    paths = {name: tmp_path / name for name in names}
    for name in ("home", "temp", "elsewhere", "operator-tmux"):
        paths[name].mkdir(exist_ok=True)
    return paths


def _run(
    paths: dict[str, pathlib.Path],
    args: list[str],
    env_extra: dict[str, str] | None = None,
    harness: pathlib.Path = _HARNESS,
    path_dirs: tuple[pathlib.Path, ...] = (),
) -> subprocess.CompletedProcess:
    env = build_scrubbed_env(
        home_dir=paths["home"],
        extra_path_dirs=path_dirs,
        extra_env={"PGAI_AGENT_KANBAN_TEMP_DIR": str(paths["temp"]), **(env_extra or {})},
    )
    proc = subprocess.Popen(
        ["bash", str(harness), *args],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
        cwd=str(paths["elsewhere"]),
        start_new_session=True,
    )
    try:
        out, err = proc.communicate(timeout=_TIMEOUT_SECONDS)
    except subprocess.TimeoutExpired:
        os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
        proc.communicate()
        raise
    return subprocess.CompletedProcess(proc.args, proc.returncode, out, err)


def _diag(result: subprocess.CompletedProcess) -> str:
    return f"exit={result.returncode}\n--- stdout ---\n{result.stdout}\n--- stderr ---\n{result.stderr}"


def _listing(root: pathlib.Path) -> list[tuple[str, int]]:
    """Every path under *root* with its size (0 for a directory), sorted."""
    return sorted(
        (str(p.relative_to(root)), 0 if p.is_dir() else p.stat().st_size) for p in root.rglob("*")
    )


def _seed_scanned_output(paths: dict[str, pathlib.Path]) -> dict[str, str]:
    """A git stub that works but prints a scanned pattern, for every cell."""
    return _seed_git_stub(paths, 'echo "line 1: frobnicate: command not found" >&2\n')


def _seed_git_stub(paths: dict[str, pathlib.Path], prelude: str) -> dict[str, str]:
    """A git stub that runs *prelude*, then the real git, for every cell.

    It runs the host's git by its absolute path, found on the standard
    toolchain folders the scrubbed environment ends with, so neither the stub
    nor a git wrapper a cell's command puts ahead of it (the wake's git-guard)
    is ever reached again.
    """
    real_git = shutil.which("git", path=os.pathsep.join(_TOOLCHAIN_DIRS))
    assert real_git, f"no git on {_TOOLCHAIN_DIRS}"
    stubs = paths["extra-stubs"]
    stubs.mkdir(exist_ok=True)
    stub = stubs / "git"
    stub.write_text(f"#!/bin/bash\n{prelude}exec {shlex.quote(real_git)} \"$@\"\n", encoding="utf-8")
    stub.chmod(0o755)
    return {"PGAI_SETUP_MATRIX_EXTRA_STUBS": str(stubs)}


def _probe_runs(log_text: str) -> list[tuple[str, int, int, list[str]]]:
    """(probe, expected exit, exit, output lines) for each probe in a cell log."""
    runs: list[tuple[str, int, int, list[str]]] = []
    current: tuple[str, int, list[str]] | None = None
    for line in log_text.splitlines():
        match = _PROBE_RE.match(line)
        if match:
            current = (match.group(1), int(match.group(2)), [])
            continue
        if current is None:
            continue
        exit_match = re.match(r"^--- exit (\d+)$", line)
        if exit_match:
            runs.append((current[0], current[1], int(exit_match.group(1)), current[2]))
            current = None
        else:
            current[2].append(line)
    return runs


def _assertion_results(log_text: str) -> list[tuple[str, str]]:
    """(assertion, its ``--- ok`` or ``--- FAIL`` line) for each extra assertion in a cell log."""
    results: list[tuple[str, str]] = []
    current: str | None = None
    for line in log_text.splitlines():
        match = _ASSERT_RE.match(line)
        if match:
            current = match.group(1)
            continue
        if current is not None and line.startswith(("--- ok", "--- FAIL")):
            results.append((current, line))
            current = None
    return results


def _operator_tmux_env(paths: dict[str, pathlib.Path]) -> dict[str, str]:
    """TMUX and TMUX_TMPDIR as an operator's shell inside tmux would have them,
    pointed into the test's own tmp_path."""
    folder = paths["operator-tmux"]
    return {"TMUX_TMPDIR": str(folder), "TMUX": f"{folder}/default,1,0"}


# A claude stub whose login lapses once it has dispatched: logged in for the
# wake's login preflight, so the wake dispatches as usual, and logged out for
# every query after that dispatch, so provider-status.sh reports it not ready.
_LOGIN_LAPSES_AFTER_DISPATCH_CLAUDE = r"""#!/usr/bin/env bash
log="${SETUP_MATRIX_STUB_LOG_DIR}/claude.log"
logged_in=true
grep -q '^dispatch ' "$log" 2>/dev/null && logged_in=false
kind=query
for arg in "$@"; do case "$arg" in -p | --print) kind=dispatch ;; esac; done
printf '%s %s\n' "$kind" "$*" >>"$log"
case "${1:-}" in
    --version) echo "0.0.0 (seeded)"; exit 0 ;;
    auth) echo "{\"loggedIn\": ${logged_in}}"; exit 0 ;;
esac
if [[ "$kind" == dispatch ]]; then
    printf '%s%s\n' '{"type":"result","subtype":"success","is_error":false,"result":"seeded",' \
        '"usage":{"input_tokens":0,"output_tokens":0}}'
fi
exit 0
"""


def _seed_claude_logged_out_after_its_dispatch(paths: dict[str, pathlib.Path]) -> dict[str, str]:
    """A claude stub that dispatches like the harness's own, then reports logged out."""
    stubs = paths["extra-stubs"]
    stubs.mkdir(exist_ok=True)
    stub = stubs / "claude"
    stub.write_text(_LOGIN_LAPSES_AFTER_DISPATCH_CLAUDE, encoding="utf-8")
    stub.chmod(0o755)
    return {"PGAI_SETUP_MATRIX_EXTRA_STUBS": str(stubs)}


# A prelude for _seed_git_stub that acts at the scratch-repo probe's
# "git init -q --bare" alone.
_AT_SCRATCH_REPO = 'if [[ "${1:-}" == init && " $* " == *" --bare "* ]]; then\n    %s\nfi\n'


def _last_cell_env(log_text: str) -> dict[str, str]:
    """The last block of ``cell-env`` lines in a cell log (a block starts at PATH)."""
    blocks: list[dict[str, str]] = []
    for name, value in re.findall(r"^cell-env ([A-Z_]+)=(.*)$", log_text, re.M):
        if name == "PATH" or not blocks:
            blocks.append({})
        blocks[-1][name] = value
    return blocks[-1]


def _probe_commands(log_text: str) -> list[list[str]]:
    """The words of each probe's ``$ <command>`` line in a cell log."""
    return [shlex.split(line[2:]) for line in log_text.splitlines() if line.startswith("$ ")]


def _log_section(log_text: str, header: str) -> list[str]:
    """The non-blank lines after ``=== <header>`` up to the next ``=== `` line."""
    lines: list[str] = []
    inside = False
    for line in log_text.splitlines():
        if line.startswith("=== "):
            inside = line == f"=== {header}"
            continue
        if inside and line.strip():
            lines.append(line)
    return lines


def test_help_exits_zero(tmp_path: pathlib.Path) -> None:
    paths = _paths(tmp_path)

    result = _run(paths, ["--help"])

    assert result.returncode == 0, _diag(result)
    assert "--cell NAME" in result.stdout
    assert "--deep-verify" in result.stdout
    assert list(paths["temp"].iterdir()) == [], "--help creates nothing under the temp root"


@pytest.mark.parametrize(
    "args",
    [["--bogus"], ["--cell", "no-such-cell"], ["--cell"]],
    ids=["unknown-option", "unknown-cell", "cell-without-name"],
)
def test_usage_error_exits_2_with_the_error_contract(tmp_path: pathlib.Path, args: list[str]) -> None:
    paths = _paths(tmp_path)

    result = _run(paths, args)

    assert result.returncode == 2, _diag(result)
    assert "error:   setup_matrix_check.usage" in result.stderr, _diag(result)
    assert "message: " in result.stderr
    assert f"remedy:  bash {_HARNESS} --cell plain" in result.stderr, _diag(result)
    assert result.stdout == ""
    assert list(paths["temp"].iterdir()) == [], "a refused run creates nothing under the temp root"


def test_plain_cell_passes_inside_its_own_scratch_folder_and_leaves_nothing(tmp_path: pathlib.Path) -> None:
    require_binary("tmux", label="setup-matrix-check dashboard probes")
    require_binary("script", label="setup-matrix-check dashboard probes")
    paths = _paths(tmp_path)
    (paths["home"] / ".profile").write_text("# stand-in home\n", encoding="utf-8")
    home_before = _listing(paths["home"])
    temp_before = _listing(paths["temp"])

    result = _run(
        paths,
        ["--cell", "plain", "--deep-verify"],
        {"PGAI_DEEP_VERIFY_LOG_DIR": str(paths["dv-logs"]), **_operator_tmux_env(paths)},
    )

    assert result.returncode == 0, _diag(result)
    lines = result.stdout.splitlines()
    assert lines[0] == "PASS plain", _diag(result)
    assert _SUMMARY_RE.match(lines[-1]).groups() == ("1", "1", "0"), _diag(result)
    assert "DEEP-VERIFY-FAIL" not in result.stdout

    log_text = (paths["dv-logs"] / "setup-matrix-plain.log").read_text(encoding="utf-8")
    scratch = pathlib.Path(re.search(r"^cell-scratch (.+)$", log_text, re.M).group(1))
    cell_tmux = scratch / "tmux"
    try:
        runs = _probe_runs(log_text)
        assert [(name, want) for name, want, _rc, _out in runs] == _PROBE_LIST, runs
        assert all(rc == want for _name, want, rc, _out in runs), [(n, w, rc) for n, w, rc, _o in runs]
        why = {name: out for name, _want, _rc, out in runs if name.startswith("why")}
        assert any(": HALTED " in line for line in why["why-halted"]), why["why-halted"]
        assert not any("HALTED" in line for line in why["why-unhalted"]), why["why-unhalted"]
        assert not any("HALTED" in line for line in why["why"]), why["why"]

        cell_env = dict(re.findall(r"^cell-env ([A-Z_]+)=(.*)$", log_text, re.M))
        inside = ("HOME", "PGAI_AGENT_KANBAN_ROOT_PATH", "KANBAN_ROOT", "PGAI_AGENT_KANBAN_TEMP_DIR", "TMPDIR")
        for name in (*inside, "TMUX_TMPDIR", "SETUP_MATRIX_TMUX_DIR"):
            assert pathlib.Path(cell_env[name]).is_relative_to(scratch), f"{name}={cell_env.get(name)} outside"
        assert pathlib.Path(cell_env["SETUP_MATRIX_CRONTAB_TABLE"]).is_relative_to(scratch), "crontab table"
        assert pathlib.Path(cell_env["PGAI_CRONTAB_CMD"]).is_relative_to(scratch), "crontab command"
        for name in ("PGAI_TASKS_DIR", "PGAI_PROJECT_ROOT", "PGAI_PROJECT_NAME", "CLAUDE_CONFIG_DIR", "TMUX"):
            assert name not in cell_env, f"{name} reached the cell"

        claude_calls = _log_section(log_text, "stub log claude")
        dispatches = [line for line in claude_calls if line.startswith("dispatch ")]
        assert len(dispatches) == 1, claude_calls
        assert " -p " in dispatches[0] and "pm" in dispatches[0], dispatches
        queries = ("query --version", "query auth status")
        assert all(line.startswith(queries) for line in claude_calls if line not in dispatches), claude_calls
        codex_calls = _log_section(log_text, "stub log codex")
        assert all(line.startswith(("query --version", "query login status")) for line in codex_calls), codex_calls
        for engine in ("docker", "podman"):
            assert _log_section(log_text, f"stub log {engine}") == [], f"the {engine} stub was called"

        teardown = _log_section(log_text, "cell teardown")
        assert teardown in (["cell-tmux: no server"], ["cell-tmux: server stopped"]), teardown
        survivors = processes_carrying_env("SETUP_MATRIX_TMUX_DIR", str(cell_tmux))
        assert survivors == [], f"a cell process outlived the run: {survivors}"
        assert list(paths["operator-tmux"].iterdir()) == [], "the run addressed the invoking TMUX_TMPDIR"
    finally:
        reap_processes_carrying_env("SETUP_MATRIX_TMUX_DIR", str(cell_tmux))

    assert not scratch.exists(), "the scratch folder is removed without --keep"
    assert _listing(paths["home"]) == home_before, "the stand-in home changed"
    assert _listing(paths["temp"]) == temp_before, "the stand-in temp root changed"


def test_a_probe_with_an_unexpected_exit_code_fails_the_cell_naming_it(tmp_path: pathlib.Path) -> None:
    paths = _paths(tmp_path)

    result = _run(
        paths,
        ["--cell", "plain", "--deep-verify"],
        {"PGAI_DEEP_VERIFY_LOG_DIR": str(paths["dv-logs"]), **_seed_claude_logged_out_after_its_dispatch(paths)},
    )

    assert result.returncode == 1, _diag(result)
    log = paths["dv-logs"] / "setup-matrix-plain.log"
    fail_line = rf"^FAIL plain :: provider-status exit 3 :: {re.escape(str(log))}$"
    assert re.search(fail_line, result.stdout, re.M), _diag(result)
    dv = [line for line in result.stdout.splitlines() if line.startswith("DEEP-VERIFY-FAIL")]
    assert dv == [f"DEEP-VERIFY-FAIL setup-matrix/plain :: provider-status exit 3 :: {log}"], _diag(result)
    log_text = log.read_text(encoding="utf-8")
    assert "--- FAIL provider-status: exit 3, expected 0" in log_text
    runs = _probe_runs(log_text)
    assert [name for name, *_rest in runs] == [name for name, _want in _PROBE_LIST[:9]], runs
    assert all(rc == want for name, want, rc, _out in runs if name != "provider-status"), runs


def test_scanned_output_fails_the_probe_and_keep_leaves_the_scratch(tmp_path: pathlib.Path) -> None:
    paths = _paths(tmp_path)

    result = _run(
        paths,
        ["--cell", "plain", "--keep", "--deep-verify"],
        {"PGAI_DEEP_VERIFY_LOG_DIR": str(paths["dv-logs"]), **_seed_scanned_output(paths)},
    )

    assert result.returncode == 1, _diag(result)
    log = paths["dv-logs"] / "setup-matrix-plain.log"
    fail_lines = [line for line in result.stdout.splitlines() if line.startswith("DEEP-VERIFY-FAIL")]
    assert len(fail_lines) == 1, _diag(result)
    assert re.fullmatch(rf"DEEP-VERIFY-FAIL setup-matrix/plain :: \S+ exit 0 :: {re.escape(str(log))}", fail_lines[0])
    assert re.search(rf"^FAIL plain :: \S+ exit 0 :: {re.escape(str(log))}$", result.stdout, re.M), _diag(result)
    assert _SUMMARY_RE.search(result.stdout.splitlines()[-1]).groups() == ("1", "0", "1")
    assert "matches 'command not found'" in log.read_text(encoding="utf-8")

    kept = re.search(r"^KEPT plain (.+)$", result.stdout, re.M)
    assert kept, _diag(result)
    assert (pathlib.Path(kept.group(1)) / "home").is_dir(), "--keep leaves the scratch folder in place"


def test_a_failing_run_without_keep_removes_the_scratch_and_keeps_the_log(tmp_path: pathlib.Path) -> None:
    paths = _paths(tmp_path)

    result = _run(paths, ["--cell", "plain"], _seed_scanned_output(paths))

    assert result.returncode == 1, _diag(result)
    assert "DEEP-VERIFY-FAIL" not in result.stdout
    fail = re.search(r"^FAIL plain :: \S+ exit 0 :: (.+)$", result.stdout, re.M)
    assert fail, _diag(result)
    log = pathlib.Path(fail.group(1))
    assert log.is_file() and log.is_relative_to(paths["temp"]), _diag(result)
    assert not list(paths["temp"].rglob("cells/plain")), "the scratch folder is removed without --keep"


# A pid above the largest pid_max the kernel allows (2**22), so no process
# ever holds it: kill on it fails as it does on a process that has exited.
_EXITED_PID = 99_999_999

_EXITED_PID_PS = r"""#!/bin/bash
# The host's ps, plus one line per cell folder under $SETUP_MATRIX_TEST_CELLS_GLOB
# naming a process that has already exited. Only the harness side carries the
# variable (a cell runs under env -i), and only its "ps -eo pid=,args=" listing
# gains the lines.
{real_ps} "$@" || exit $?
if [[ -n "${{SETUP_MATRIX_TEST_CELLS_GLOB:-}}" && "$*" == "-eo pid=,args=" ]]; then
    for cell in $SETUP_MATRIX_TEST_CELLS_GLOB; do
        [[ -d "$cell" ]] || continue
        echo "{pid} sleep 5 $cell/gone"
        echo "$cell" >>"$SETUP_MATRIX_TEST_PS_LOG"
    done
fi
exit 0
"""


def _seed_exited_pid_ps(folder: pathlib.Path, cells_glob: str) -> tuple[pathlib.Path, dict[str, str], pathlib.Path]:
    """A ps stub in *folder* listing an exited pid for each cell folder *cells_glob* matches.

    Returns the stub folder (for the front of PATH), the variables that arm it
    and the log naming each cell folder it listed.
    """
    real_ps = shutil.which("ps", path=os.pathsep.join(_TOOLCHAIN_DIRS))
    assert real_ps, f"no ps on {_TOOLCHAIN_DIRS}"
    folder.mkdir(parents=True, exist_ok=True)
    stub = folder / "ps"
    stub.write_text(_EXITED_PID_PS.format(real_ps=shlex.quote(real_ps), pid=_EXITED_PID), encoding="utf-8")
    stub.chmod(0o755)
    log = folder / "ps-listed.log"
    return folder, {"SETUP_MATRIX_TEST_CELLS_GLOB": cells_glob, "SETUP_MATRIX_TEST_PS_LOG": str(log)}, log


def test_the_cell_stop_leaves_the_exit_code_alone_when_a_listed_process_has_exited(tmp_path: pathlib.Path) -> None:
    cell = tmp_path / "cells" / "c1"
    cell.mkdir(parents=True)
    stubs, ps_env, ps_log = _seed_exited_pid_ps(tmp_path / "bin", f"{tmp_path}/cells/*")
    demo = tmp_path / "demo.sh"
    demo.write_text(
        "set -euo pipefail\n"
        f"source {shlex.quote(str(_HARNESS.parent / 'lib' / 'setup-matrix-cell.sh'))}\n"
        f'cleanup() {{ for cell in {shlex.quote(str(tmp_path / "cells"))}/*; do '
        '[[ -d "$cell" ]] && setup_matrix_stop_cell_processes "$cell"; done; }\n'
        "trap cleanup EXIT\n"
        'echo "PASS demo"; exit 0\n',
        encoding="utf-8",
    )
    # A live process whose command line names the cell folder, blocked on a
    # read of its own stdin rather than a timer.
    live = subprocess.Popen(
        ["bash", "-c", "read -r _", str(cell / "live")], stdin=subprocess.PIPE, start_new_session=True
    )
    try:
        env = build_scrubbed_env(home_dir=tmp_path, extra_path_dirs=[stubs], extra_env=ps_env)
        # The demo's own command line names the cell folder too: the stop spares it.
        result = subprocess.run(
            ["bash", str(demo), str(cell / "self")],
            capture_output=True,
            text=True,
            env=env,
            cwd=str(tmp_path),
            timeout=_TIMEOUT_SECONDS,
        )

        assert ps_log.read_text(encoding="utf-8").split() == [str(cell)], "the stub listed no exited pid"
        assert result.returncode == 0, _diag(result)
        assert result.stdout == "PASS demo\n", _diag(result)
        assert live.wait(timeout=_TIMEOUT_SECONDS) == -signal.SIGTERM, "the live cell process was not sent SIGTERM"
    finally:
        if live.poll() is None:
            live.kill()
            live.wait()


def test_a_passing_run_exits_0_when_the_cleanup_meets_an_exited_cell_process(tmp_path: pathlib.Path) -> None:
    require_binary("tmux", label="setup-matrix-check dashboard probes")
    require_binary("script", label="setup-matrix-check dashboard probes")
    paths = _paths(tmp_path)
    stubs, ps_env, ps_log = _seed_exited_pid_ps(tmp_path / "ps-stub", f"{paths['temp']}/harness/*/*/cells/*")

    result = _run(paths, ["--cell", "plain"], ps_env, path_dirs=(stubs,))

    assert ps_log.is_file() and ps_log.read_text(encoding="utf-8").strip(), "the stub listed no exited pid"
    assert result.returncode == 0, _diag(result)
    lines = result.stdout.splitlines()
    assert lines[0] == "PASS plain", _diag(result)
    assert _SUMMARY_RE.match(lines[-1]).groups() == ("1", "1", "0"), _diag(result)
    assert result.stderr == "", _diag(result)


def test_a_failing_run_exits_1_with_its_fail_line_when_the_cleanup_meets_an_exited_cell_process(
    tmp_path: pathlib.Path,
) -> None:
    paths = _paths(tmp_path)
    stubs, ps_env, ps_log = _seed_exited_pid_ps(tmp_path / "ps-stub", f"{paths['temp']}/harness/*/*/cells/*")

    claude_env = _seed_claude_logged_out_after_its_dispatch(paths)

    result = _run(paths, ["--cell", "plain"], {**ps_env, **claude_env}, path_dirs=(stubs,))

    assert ps_log.is_file() and ps_log.read_text(encoding="utf-8").strip(), "the stub listed no exited pid"
    assert result.returncode == 1, _diag(result)
    assert re.search(r"^FAIL plain :: provider-status exit 3 :: \S+$", result.stdout, re.M), _diag(result)
    assert _SUMMARY_RE.search(result.stdout.splitlines()[-1]).groups() == ("1", "0", "1"), _diag(result)


def test_space_in_root_cell_passes_with_a_space_in_every_path(tmp_path: pathlib.Path) -> None:
    require_binary("tmux", label="setup-matrix-check dashboard probes")
    require_binary("script", label="setup-matrix-check dashboard probes")
    paths = _paths(tmp_path)

    result = _run(
        paths,
        ["--cell", "space-in-root", "--deep-verify"],
        {"PGAI_DEEP_VERIFY_LOG_DIR": str(paths["dv-logs"])},
    )

    log_text = (paths["dv-logs"] / "setup-matrix-space-in-root.log").read_text(encoding="utf-8")
    scratch = pathlib.Path(re.search(r"^cell-scratch (.+)$", log_text, re.M).group(1))
    try:
        assert result.returncode == 0, _diag(result)
        assert result.stdout.splitlines()[0] == "PASS space-in-root", _diag(result)
        assert _SUMMARY_RE.match(result.stdout.splitlines()[-1]).groups() == ("1", "1", "0"), _diag(result)
        assert "DEEP-VERIFY-FAIL" not in result.stdout

        cell_env = dict(re.findall(r"^cell-env ([A-Z_]+)=(.*)$", log_text, re.M))
        home = pathlib.Path(cell_env["HOME"])
        root = pathlib.Path(cell_env["PGAI_AGENT_KANBAN_ROOT_PATH"])
        assert " " in home.name and " " in root.name, (home, root)
        assert root.parent == home and home.is_relative_to(scratch), (home, root)
        create = re.search(r"^\$ .*create-project\.sh .*--dev-tree ((?:\\ |\S)+) ", log_text, re.M).group(1)
        assert "\\ " in create, f"the dev tree path holds no space: {create}"

        runs = _probe_runs(log_text)
        names = [name for name, _want, _rc, _out in runs]
        assert names[:2] == ["install", "install-crontab"], names
        assert [name for name in names if name in dict(_PROBE_LIST)] == [name for name, _want in _PROBE_LIST], names
        assert all(rc == want for _name, want, rc, _out in runs), [(n, w, rc) for n, w, rc, _o in runs]

        results = _assertion_results(log_text)
        extra = [(name, line) for name, line in results if name in _SPACE_IN_ROOT_ASSERTIONS]
        assert [name for name, _line in extra] == _SPACE_IN_ROOT_ASSERTIONS, results
        assert all(line.startswith("--- ok") for _name, line in extra), extra
        assert re.search(r"^--- ok \(([1-9]\d*) job lines\)$", log_text, re.M), "the crontab checks counted no job"
        runs_line = re.search(r"^line \d+: ok, runs (.+)$", log_text, re.M).group(1)
        assert pathlib.Path(runs_line).is_relative_to(root), runs_line
        armed = re.search(r"^(\d+) pane\(s\) in \S+, \d+ armed marker\(s\), 0 pane\(s\) unarmed$", log_text, re.M)
        assert armed and int(armed.group(1)) > 0, "the dashboard-panes-armed line is missing"
    finally:
        reap_processes_carrying_env("SETUP_MATRIX_TMUX_DIR", str(scratch / "tmux"))

    assert not scratch.exists(), "the scratch folder is removed without --keep"


def test_two_installs_cell_keeps_two_roots_and_each_leaves_the_other_alone(tmp_path: pathlib.Path) -> None:
    require_binary("tmux", label="setup-matrix-check dashboard probes")
    require_binary("script", label="setup-matrix-check dashboard probes")
    paths = _paths(tmp_path)

    result = _run(
        paths,
        ["--cell", "two-installs", "--keep", "--deep-verify"],
        {"PGAI_DEEP_VERIFY_LOG_DIR": str(paths["dv-logs"])},
    )

    kept = re.search(r"^KEPT two-installs (.+)$", result.stdout, re.M)
    assert kept, _diag(result)
    scratch = pathlib.Path(kept.group(1))
    try:
        assert result.returncode == 0, _diag(result)
        assert result.stdout.splitlines()[0] == "PASS two-installs", _diag(result)
        assert _SUMMARY_RE.match(result.stdout.splitlines()[-1]).groups() == ("1", "1", "0"), _diag(result)

        log_text = (paths["dv-logs"] / "setup-matrix-two-installs.log").read_text(encoding="utf-8")
        runs = _probe_runs(log_text)
        assert all(rc == want for _name, want, rc, _out in runs), [(n, w, rc) for n, w, rc, _o in runs]
        names = [name for name, _want, _rc, _out in runs]
        assert names[:2] == ["install", "install-second"], names
        assert [name for name in names if name in dict(_PROBE_LIST)] == [name for name, _want in _PROBE_LIST], names
        install_second = next(out for name, _want, _rc, out in runs if name == "install-second")
        assert any("--no-system-cron" in line for line in install_second), install_second[:3]
        assert dict((name, want) for name, want, _rc, _out in runs)["dashboard-kill-refused"] == 1

        results = _assertion_results(log_text)
        extra = [(name, line) for name, line in results if name in _TWO_INSTALLS_ASSERTIONS]
        assert [name for name, _line in extra] == _TWO_INSTALLS_ASSERTIONS, results
        assert all(line == "--- ok" for _name, line in extra), extra

        home = scratch / "home"
        for root, project in (("pgai_agent_kanban", "matrix-app"), ("pgai_agent_kanban_second", "matrix-second")):
            assert (home / root / "VERSION").is_file(), f"{root} is not an install"
            assert (home / root / "projects" / project / "tasks").is_dir(), f"{project} has no task folder"
            subtree = scratch / "tmp" / "projects" / project
            assert subtree.is_dir(), f"the project temp subtree {subtree} is gone"
            owner = (subtree / ".kanban-root").read_text(encoding="utf-8").splitlines()[0].strip()
            assert pathlib.Path(owner).resolve() == (home / root).resolve(), (project, owner)
    finally:
        reap_processes_carrying_env("SETUP_MATRIX_TMUX_DIR", str(scratch / "tmux"))


def test_an_unquoted_root_in_a_cron_template_line_fails_space_in_root_naming_it(tmp_path: pathlib.Path) -> None:
    paths = _paths(tmp_path)
    seeded = copy_tree_with_unquoted_cron_root(tmp_path / "tree")

    result = _run(
        paths,
        ["--cell", "space-in-root", "--deep-verify"],
        {"PGAI_DEEP_VERIFY_LOG_DIR": str(paths["dv-logs"])},
        harness=seeded.harness,
    )

    assert result.returncode == 1, _diag(result)
    log = paths["dv-logs"] / "setup-matrix-space-in-root.log"
    assert f"FAIL space-in-root :: {seeded.fail_probe} exit 1 :: {log}" in result.stdout.splitlines(), _diag(result)
    dv = [line for line in result.stdout.splitlines() if line.startswith("DEEP-VERIFY-FAIL")]
    assert dv == [f"DEEP-VERIFY-FAIL setup-matrix/space-in-root :: {seeded.fail_probe} exit 1 :: {log}"], _diag(result)
    log_text = log.read_text(encoding="utf-8")
    assert f"--- FAIL {seeded.fail_probe}: line {seeded.line_number}'s first word " in log_text, log_text[-2000:]
    first_name, first_result = _assertion_results(log_text)[0]
    assert first_name == "cron-job-lines crontab" and first_result.startswith("--- ok"), (first_name, first_result)


def test_invocation_cells_each_print_one_line_and_the_summary(tmp_path: pathlib.Path) -> None:
    require_binary("tmux", label="setup-matrix-check dashboard probes")
    require_binary("script", label="setup-matrix-check dashboard probes")
    require_binary("setsid", label="setup-matrix-check no-terminal cell")
    paths = _paths(tmp_path)
    args = [word for cell in _INVOCATION_CELLS for word in ("--cell", cell)]

    result = _run(paths, [*args, "--deep-verify"], {"PGAI_DEEP_VERIFY_LOG_DIR": str(paths["dv-logs"])})

    logs = {
        cell: (paths["dv-logs"] / f"setup-matrix-{cell}.log").read_text(encoding="utf-8")
        for cell in _INVOCATION_CELLS
    }
    scratches = [pathlib.Path(re.search(r"^cell-scratch (.+)$", text, re.M).group(1)) for text in logs.values()]
    try:
        lines = result.stdout.splitlines()
        cell_lines = [line for line in lines if re.match(r"^(PASS|FAIL) ", line)]
        assert [line.split()[1] for line in cell_lines] == _INVOCATION_CELLS, _diag(result)
        failed = [line for line in cell_lines if line.startswith("FAIL ")]
        summary = ("3", str(3 - len(failed)), str(len(failed)))
        assert _SUMMARY_RE.match(lines[-1]).groups() == summary, _diag(result)
        assert result.returncode == (1 if failed else 0), _diag(result)
        assert len([line for line in lines if line.startswith("DEEP-VERIFY-FAIL ")]) == len(failed), _diag(result)

        # root-option: no root exported, no shell-env, --kanban-root after every install script.
        text = logs["root-option"]
        cell_env = _last_cell_env(text)
        assert "PGAI_AGENT_KANBAN_ROOT_PATH" not in cell_env and "KANBAN_ROOT" not in cell_env, cell_env
        assert ("no-shell-env", "--- ok") in _assertion_results(text), _assertion_results(text)
        root = f"{cell_env['HOME']}/pgai_agent_kanban"
        given = 0
        for words in _probe_commands(text):
            at = next((i for i, word in enumerate(words) if word.startswith(f"{root}/")), None)
            if at is not None:
                assert words[at + 1 : at + 3] == ["--kanban-root", root], words
                given += 1
        assert given > 0, "no root-option probe ran a script of the install"

        # foreign-cwd: the decoy in the working directory raises on import.
        assert ("decoy-raises", "--- ok") in _assertion_results(logs["foreign-cwd"])

        # no-terminal passes: detached, stdin closed, a clean install log, the whole probe list.
        text = logs["no-terminal"]
        assert "PASS no-terminal" in cell_lines, _diag(result)
        assert re.search(r"^cell-exec-wrapper setsid --wait ", text, re.M), "the no-terminal wrapper is not logged"
        runs = _probe_runs(text)
        name, want, rc, out = runs[0]
        assert (name, want, rc) == ("no-controlling-terminal", 0, 0), runs[0]
        assert "no controlling terminal; standard input closed" in out, out
        assert [(n, w) for n, w, _rc, _out in runs[1:]] == _PROBE_LIST, runs
        assert all(rc == want for _name, want, rc, _out in runs), [(n, w, rc) for n, w, rc, _o in runs]
        assert ("install-log-names-no-tty", "--- ok") in _assertion_results(text), _assertion_results(text)
    finally:
        for scratch in scratches:
            reap_processes_carrying_env("SETUP_MATRIX_TMUX_DIR", str(scratch / "tmux"))


def test_an_argument_refusal_fails_root_option_naming_the_probe(tmp_path: pathlib.Path) -> None:
    paths = _paths(tmp_path)
    seed = _seed_git_stub(paths, _AT_SCRATCH_REPO % 'echo "git: unknown option: --kanban-root" >&2')

    result = _run(
        paths, ["--cell", "root-option", "--deep-verify"], {"PGAI_DEEP_VERIFY_LOG_DIR": str(paths["dv-logs"]), **seed}
    )

    assert result.returncode == 1, _diag(result)
    log = paths["dv-logs"] / "setup-matrix-root-option.log"
    assert f"FAIL root-option :: scratch-repo exit 0 :: {log}" in result.stdout.splitlines(), _diag(result)
    dv = [line for line in result.stdout.splitlines() if line.startswith("DEEP-VERIFY-FAIL")]
    assert dv == [f"DEEP-VERIFY-FAIL setup-matrix/root-option :: scratch-repo exit 0 :: {log}"], _diag(result)
    log_text = log.read_text(encoding="utf-8")
    assert re.search(
        r"^--- FAIL scratch-repo: output line \d+ matches '.+': git: unknown option: --kanban-root$", log_text, re.M
    ), log_text[-2000:]


def test_a_probe_importing_from_its_working_directory_fails_foreign_cwd(tmp_path: pathlib.Path) -> None:
    paths = _paths(tmp_path)
    seed = _seed_git_stub(
        paths,
        _AT_SCRATCH_REPO
        % (
            'if [[ -f pgai_agent_kanban/__init__.py ]]; then '
            'echo "seeded: importing pgai_agent_kanban from ${PWD}"; '
            "python3 -c 'import pgai_agent_kanban' 2>&1; fi"
        ),
    )

    result = _run(
        paths,
        ["--cell", "foreign-cwd", "--keep", "--deep-verify"],
        {"PGAI_DEEP_VERIFY_LOG_DIR": str(paths["dv-logs"]), **seed},
    )

    assert result.returncode == 1, _diag(result)
    log = paths["dv-logs"] / "setup-matrix-foreign-cwd.log"
    assert f"FAIL foreign-cwd :: scratch-repo exit 0 :: {log}" in result.stdout.splitlines(), _diag(result)
    dv = [line for line in result.stdout.splitlines() if line.startswith("DEEP-VERIFY-FAIL")]
    assert dv == [f"DEEP-VERIFY-FAIL setup-matrix/foreign-cwd :: scratch-repo exit 0 :: {log}"], _diag(result)
    kept = pathlib.Path(re.search(r"^KEPT foreign-cwd (.+)$", result.stdout, re.M).group(1))
    decoy_dir = kept / "foreign-cwd"
    log_text = log.read_text(encoding="utf-8")
    assert f"seeded: importing pgai_agent_kanban from {decoy_dir}" in log_text, log_text[-2000:]
    assert re.search(r"^--- FAIL scratch-repo: output line \d+ matches 'setup-matrix decoy': ", log_text, re.M)

    imported = subprocess.run(
        ["python3", "-c", "import pgai_agent_kanban"], cwd=decoy_dir, capture_output=True, text=True, timeout=60
    )
    assert imported.returncode != 0, "the kept decoy did not raise on import"
    assert "ImportError: setup-matrix decoy: pgai_agent_kanban was imported from the working directory" in (
        imported.stderr
    ), imported.stderr


def test_a_terminal_read_in_install_fails_no_terminal(tmp_path: pathlib.Path) -> None:
    require_binary("setsid", label="setup-matrix-check no-terminal cell")
    paths = _paths(tmp_path)
    harness = copy_tree_with_install_tty_read(tmp_path / "tree")

    result = _run(
        paths,
        ["--cell", "no-terminal", "--deep-verify"],
        {"PGAI_DEEP_VERIFY_LOG_DIR": str(paths["dv-logs"])},
        harness=harness,
    )

    assert result.returncode == 1, _diag(result)
    log = paths["dv-logs"] / "setup-matrix-no-terminal.log"
    assert f"FAIL no-terminal :: install exit 0 :: {log}" in result.stdout.splitlines(), _diag(result)
    dv = [line for line in result.stdout.splitlines() if line.startswith("DEEP-VERIFY-FAIL")]
    assert dv == [f"DEEP-VERIFY-FAIL setup-matrix/no-terminal :: install exit 0 :: {log}"], _diag(result)
    log_text = log.read_text(encoding="utf-8")
    assert [name for name, *_rest in _probe_runs(log_text)] == ["no-controlling-terminal", "install"]
    assert re.search(r"^--- FAIL install: output line \d+ matches '/dev/tty': .*/dev/tty", log_text, re.M), (
        log_text[-2000:]
    )


def _example_keys(path: pathlib.Path) -> list[tuple[str, str]]:
    """The (section, key) of every key line of an INI file, by read_ini's line rules, first occurrence kept."""
    keys: list[tuple[str, str]] = []
    section = ""
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.startswith("["):
            section = line[1:].split("]", 1)[0].strip()
            continue
        if not line.strip() or line.lstrip().startswith(("#", ";")) or "=" not in line:
            continue
        key = (section, line.split("=", 1)[0].strip())
        if key not in keys:
            keys.append(key)
    return keys


def _is_key_line(line: str) -> bool:
    """A line read_ini resolves as a key: not blank, not a comment or header, holding '='."""
    stripped = line.lstrip()
    return bool(stripped) and not stripped.startswith(("#", ";", "[")) and "=" in line


def _old_python_results(log_text: str) -> dict[str, tuple[int, str, str, str]]:
    """command -> (exit, too_old, traceback, verdict) from old-python's result lines."""
    return {m[0]: (int(m[1]), m[2], m[3], m[4]) for m in _OLD_PYTHON_RESULT_RE.findall(log_text)}


def _write_crontab_stub_listing_its_own_folder(paths: dict[str, pathlib.Path]) -> dict[str, str]:
    """A crontab stub that lists its table with its own folder first on the PATH= line."""
    stubs = paths["extra-stubs"]
    stubs.mkdir(exist_ok=True)
    stub = stubs / "crontab"
    stub.write_text(
        "#!/usr/bin/env bash\n"
        'printf \'call %s\\n\' "$*" >>"${SETUP_MATRIX_STUB_LOG_DIR}/crontab.log"\n'
        'table="${SETUP_MATRIX_CRONTAB_TABLE:?}"\n'
        'own="$(cd "$(dirname "$0")" && pwd)"\n'
        '[[ "${1:-}" == "-u" ]] && shift 2\n'
        'case "${1:-}" in\n'
        '    -l) [[ -f "$table" ]] || { echo "no crontab for ${USER:-user}" >&2; exit 1; }\n'
        '        sed "s|^PATH=|PATH=${own}:|" "$table" ;;\n'
        '    -r) rm -f "$table" ;;\n'
        '    "" | -) cat >"$table" ;;\n'
        '    *) cat -- "$1" >"$table" ;;\n'
        "esac\n",
        encoding="utf-8",
    )
    stub.chmod(0o755)
    return {"PGAI_SETUP_MATRIX_EXTRA_STUBS": str(stubs)}


def test_interpreter_cells_each_print_one_line_and_the_summary(tmp_path: pathlib.Path) -> None:
    require_binary("tmux", label="setup-matrix-check dashboard probes")
    require_binary("script", label="setup-matrix-check dashboard probes")
    paths = _paths(tmp_path)
    args = [word for cell in _INTERPRETER_CELLS for word in ("--cell", cell)]

    result = _run(paths, [*args, "--deep-verify"], {"PGAI_DEEP_VERIFY_LOG_DIR": str(paths["dv-logs"])})

    logs = {
        cell: (paths["dv-logs"] / f"setup-matrix-{cell}.log").read_text(encoding="utf-8")
        for cell in _INTERPRETER_CELLS
    }
    scratches = [pathlib.Path(re.search(r"^cell-scratch (.+)$", text, re.M).group(1)) for text in logs.values()]
    try:
        lines = result.stdout.splitlines()
        assert lines[:3] == [f"PASS {cell}" for cell in _INTERPRETER_CELLS], _diag(result)
        assert _SUMMARY_RE.match(lines[-1]).groups() == ("3", "3", "0"), _diag(result)
        assert result.returncode == 0, _diag(result)
        assert "DEEP-VERIFY-FAIL" not in result.stdout

        # cron-path: the stub folder leads the shell PATH and is off the crontab's.
        text = logs["cron-path"]
        stubs = str(scratches[0] / "stubs")
        after = re.search(r"^crontab after:  PATH=(.*)$", text, re.M).group(1)
        assert stubs not in after.split(":"), after
        assert re.search(rf"^shell PATH: {re.escape(stubs)}:", text, re.M), "the stub folder does not lead the PATH"
        runs = _probe_runs(text)
        assert [n for n, *_rest in runs if n in dict(_PROBE_LIST)] == [n for n, _w in _PROBE_LIST], runs
        status = next(run for run in runs if run[0] == "provider-status")
        assert status[1:3] == (3, 3), status[:3]
        assert any("(not on the scheduler's PATH)" in line for line in status[3]), status[3]
        assert not any("(ready)" in line for line in status[3]), status[3]
        results = _assertion_results(text)
        assert ("crontab-path-without-stubs", "--- ok") in results, results
        assert ("provider-status-not-ready", "--- ok") in results, results

        # old-python: every manifest verb, then the cron entry points, each refusing.
        text = logs["old-python"]
        assert ("python3-is-old", "--- ok") in _assertion_results(text)
        refused = _old_python_results(text)
        expected = [f"verb:{verb}" for verb in verb_names()] + _OLD_PYTHON_ENTRY_POINTS
        assert list(refused) == expected, list(refused)
        for command, (rc, too_old, traceback, verdict) in refused.items():
            assert (too_old, traceback, verdict) == ("yes", "no", "ok") and rc != 0, (command, refused[command])

        # commented-settings: every key of the shipped kanban.cfg_example, annotated and agreeing.
        text = logs["commented-settings"]
        example = _TEAM_DIR.parent / "kanban.cfg_example"
        key_lines = sum(1 for line in example.read_text(encoding="utf-8").splitlines() if _is_key_line(line))
        assert re.search(rf"^annotated {key_lines} key line\(s\) of \S+/kanban\.cfg, saved with CRLF", text, re.M)
        listed = _SETTING_RE.findall(text)
        assert [(section, key) for section, key, *_rest in listed] == _example_keys(example), listed[:5]
        assert all(b == line == parsed and v == "ok" for _s, _k, b, line, parsed, v in listed), listed
        for label in ("config/project.cfg_example", "projects/matrix-app/project.cfg"):
            assert (f"settings-agree {label}", "--- ok") in _assertion_results(text), label
    finally:
        for scratch in scratches:
            reap_processes_carrying_env("SETUP_MATRIX_TMUX_DIR", str(scratch / "tmux"))


def test_a_provider_on_the_crontab_path_fails_cron_path_at_provider_status(tmp_path: pathlib.Path) -> None:
    paths = _paths(tmp_path)

    result = _run(
        paths,
        ["--cell", "cron-path", "--deep-verify"],
        {"PGAI_DEEP_VERIFY_LOG_DIR": str(paths["dv-logs"]), **_write_crontab_stub_listing_its_own_folder(paths)},
    )

    assert result.returncode == 1, _diag(result)
    log = paths["dv-logs"] / "setup-matrix-cron-path.log"
    assert f"FAIL cron-path :: provider-status exit 0 :: {log}" in result.stdout.splitlines(), _diag(result)
    dv = [line for line in result.stdout.splitlines() if line.startswith("DEEP-VERIFY-FAIL")]
    assert dv == [f"DEEP-VERIFY-FAIL setup-matrix/cron-path :: provider-status exit 0 :: {log}"], _diag(result)
    log_text = log.read_text(encoding="utf-8")
    assert "--- FAIL provider-status: exit 0, expected 3" in log_text, log_text[-2000:]
    assert "provider-status.sh" in log_text.split("=== probe provider-status ", 1)[1].splitlines()[1]


def test_a_verb_that_runs_nothing_fails_old_python_naming_it(tmp_path: pathlib.Path) -> None:
    # Seed the manifest's first verb, so the cell's first failure is the seeded one whatever a later verb does.
    paths = _paths(tmp_path)
    harness = copy_tree_with_unguarded_verb(tmp_path / "tree", "scripts/halt.sh")

    result = _run(
        paths,
        ["--cell", "old-python", "--deep-verify"],
        {"PGAI_DEEP_VERIFY_LOG_DIR": str(paths["dv-logs"])},
        harness=harness,
    )

    assert result.returncode == 1, _diag(result)
    log = paths["dv-logs"] / "setup-matrix-old-python.log"
    assert f"FAIL old-python :: verb:halt exit 0 :: {log}" in result.stdout.splitlines(), _diag(result)
    dv = [line for line in result.stdout.splitlines() if line.startswith("DEEP-VERIFY-FAIL")]
    assert dv == [f"DEEP-VERIFY-FAIL setup-matrix/old-python :: verb:halt exit 0 :: {log}"], _diag(result)
    refused = _old_python_results(log.read_text(encoding="utf-8"))
    assert list(refused) == [f"verb:{verb}" for verb in verb_names()] + _OLD_PYTHON_ENTRY_POINTS, list(refused)
    assert refused["verb:halt"] == (0, "no", "no", "FAIL (exit 0)"), refused["verb:halt"]


def test_a_second_error_contract_or_a_repeated_refusal_fails_old_python_naming_the_verb(
    tmp_path: pathlib.Path,
) -> None:
    paths = _paths(tmp_path)
    too_old = "python_version_guard.too_old"
    harness = copy_tree_with_printed_contracts(
        tmp_path / "tree",
        {
            "scripts/halt-global.sh": (too_old, "halt_global.sentinel_create_failed"),
            "scripts/show.sh": (too_old, too_old),
        },
    )

    result = _run(
        paths,
        ["--cell", "old-python", "--deep-verify"],
        {"PGAI_DEEP_VERIFY_LOG_DIR": str(paths["dv-logs"])},
        harness=harness,
    )

    assert result.returncode == 1, _diag(result)
    log = paths["dv-logs"] / "setup-matrix-old-python.log"
    assert f"FAIL old-python :: verb:halt-global exit 1 :: {log}" in result.stdout.splitlines(), _diag(result)
    dv = [line for line in result.stdout.splitlines() if line.startswith("DEEP-VERIFY-FAIL")]
    assert dv == [f"DEEP-VERIFY-FAIL setup-matrix/old-python :: verb:halt-global exit 1 :: {log}"], _diag(result)
    refused = _old_python_results(log.read_text(encoding="utf-8"))
    assert list(refused) == [f"verb:{verb}" for verb in verb_names()] + _OLD_PYTHON_ENTRY_POINTS, list(refused)
    assert refused["verb:halt-global"] == (
        1,
        "yes",
        "no",
        f"FAIL (another error contract besides {too_old}: halt_global.sentinel_create_failed)",
    ), refused["verb:halt-global"]
    assert refused["verb:show"] == (1, "yes", "no", f"FAIL ({too_old} printed 2 times, more than once)")
    # One refusal and nothing else is still a refusal.
    rc, *rest = refused["verb:halt"]
    assert rc != 0 and rest == ["yes", "no", "ok"], refused["verb:halt"]


def test_a_key_the_readers_read_apart_fails_commented_settings_naming_it(tmp_path: pathlib.Path) -> None:
    require_binary("tmux", label="setup-matrix-check dashboard probes")
    require_binary("script", label="setup-matrix-check dashboard probes")
    paths = _paths(tmp_path)
    harness = copy_tree_with_disagreeing_setting(tmp_path / "tree")

    result = _run(
        paths,
        ["--cell", "commented-settings", "--deep-verify"],
        {"PGAI_DEEP_VERIFY_LOG_DIR": str(paths["dv-logs"])},
        harness=harness,
    )

    log = paths["dv-logs"] / "setup-matrix-commented-settings.log"
    log_text = log.read_text(encoding="utf-8")
    scratch = pathlib.Path(re.search(r"^cell-scratch (.+)$", log_text, re.M).group(1))
    try:
        assert result.returncode == 1, _diag(result)
        assert f"FAIL commented-settings :: {SEEDED_SETTING_PROBE} exit 1 :: {log}" in result.stdout.splitlines(), (
            _diag(result)
        )
        dv = [line for line in result.stdout.splitlines() if line.startswith("DEEP-VERIFY-FAIL")]
        assert dv == [f"DEEP-VERIFY-FAIL setup-matrix/commented-settings :: {SEEDED_SETTING_PROBE} exit 1 :: {log}"]
        seeded = f"setting kanban.cfg [{SEEDED_SETTING_SECTION}] {SEEDED_SETTING_KEY} bash=1 python-line=1"
        assert re.search(rf"^{re.escape(seeded)} python-parsed=\\\(absent\\\) FAIL$", log_text, re.M), log_text[-3000:]
        assert all(rc == want for _name, want, rc, _out in _probe_runs(log_text)), "a probe of the list failed"
    finally:
        reap_processes_carrying_env("SETUP_MATRIX_TMUX_DIR", str(scratch / "tmux"))


def _first_declared_flavor() -> str:
    """The first flavor team/config/container-images.txt declares."""
    manifest = _TEAM_DIR / "config" / "container-images.txt"
    return next(
        line.strip()
        for line in manifest.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.strip().startswith("#")
    )


def test_project_cells_each_print_one_line_and_the_summary(tmp_path: pathlib.Path) -> None:
    require_binary("tmux", label="setup-matrix-check dashboard probes")
    require_binary("script", label="setup-matrix-check dashboard probes")
    paths = _paths(tmp_path)
    args = [word for cell in _PROJECT_CELLS for word in ("--cell", cell)]

    result = _run(paths, [*args, "--deep-verify"], {"PGAI_DEEP_VERIFY_LOG_DIR": str(paths["dv-logs"])})

    logs = {
        cell: (paths["dv-logs"] / f"setup-matrix-{cell}.log").read_text(encoding="utf-8") for cell in _PROJECT_CELLS
    }
    scratches = [pathlib.Path(re.search(r"^cell-scratch (.+)$", text, re.M).group(1)) for text in logs.values()]
    try:
        lines = result.stdout.splitlines()
        assert lines[:2] == [f"PASS {cell}" for cell in _PROJECT_CELLS], _diag(result)
        assert _SUMMARY_RE.match(lines[-1]).groups() == ("2", "2", "0"), _diag(result)
        assert result.returncode == 0, _diag(result)
        assert "DEEP-VERIFY" not in result.stdout

        # project-variants: the probe list, then each project's steps, all as expected.
        text = logs["project-variants"]
        runs = _probe_runs(text)
        assert [(n, w) for n, w, _rc, _out in runs[: len(_PROBE_LIST)]] == _PROBE_LIST, runs
        expected = [f"{step}:{project}" for project in _VARIANT_PROJECTS for step in _VARIANT_PROBES]
        assert [n for n, *_rest in runs[len(_PROBE_LIST) :]] == expected, runs
        assert all(rc == want for _name, want, rc, _out in runs), [(n, w, rc) for n, w, rc, _o in runs]
        results = dict(_assertion_results(text))
        for project in _VARIANT_PROJECTS:
            for name in _VARIANT_ASSERTIONS:
                assert results.get(f"{name}:{project}") == "--- ok", (name, project, results)
        assert results.get("configure:matrix-local") == "--- ok", results
        assert results.get("configure:matrix-unprefixed") == "--- ok", results
        upstream = text.split("=== probe scratch-repo:matrix-upstream ", 1)[1].split("=== stub log ", 1)[0]
        assert not re.search(r"(^|[^A-Za-z0-9_])origin([^A-Za-z0-9_]|$)", upstream, re.M), upstream[-2000:]
        assert re.search(r"^branch rc/v0\.1\.0 in \S+/matrix-unprefixed-src: present$", text, re.M), "no-prefix branch"
        assert re.search(r"^branch ai_rc/v0\.1\.0 in \S+/matrix-local-remote\.git: absent$", text, re.M)

        # container-commands: one build and one run through the stub engine, then each step.
        text = logs["container-commands"]
        scratch = scratches[1]
        runs = _probe_runs(text)
        assert [(n, w) for n, w, _rc, _out in runs[len(_PROBE_LIST) :]] == _CONTAINER_PROBES, runs
        assert all(rc == want for _name, want, rc, _out in runs), [(n, w, rc) for n, w, rc, _o in runs]
        up = next(run for run in runs if run[0] == "container-up")
        command = text.split("=== probe container-up ", 1)[1].splitlines()[1]
        assert command.endswith(f"/container-up.sh --flavor {_first_declared_flavor()} --build "), command
        assert any("heartbeat confirmed" in line for line in up[3]), up[3]
        results = _assertion_results(text)
        assert [name for name, _verdict in results][-len(_CONTAINER_ASSERTIONS) :] == _CONTAINER_ASSERTIONS, results
        assert all(verdict == "--- ok" for _name, verdict in results), results
        engine = _log_section(text, "stub log docker")
        assert sum(line.startswith("call build ") for line in engine) == 1, engine
        runs_called = [line for line in engine if line.startswith("call run ")]
        assert len(runs_called) == 1, engine
        for folder in ("home", "home/pgai_agent_kanban", "tmp"):
            mounted = (scratch / folder).resolve()
            assert f" -v {shlex.quote(f'{mounted}:{mounted}')} " in f"{runs_called[0]} ", (folder, runs_called[0])
        assert not any("not-a-kanban-image" in line for line in runs_called), runs_called
        assert _log_section(text, "stub log podman") == [], "the podman stub was called"
    finally:
        for scratch in scratches:
            reap_processes_carrying_env("SETUP_MATRIX_TMUX_DIR", str(scratch / "tmux"))


def test_output_naming_origin_for_the_upstream_project_fails_project_variants_naming_it(
    tmp_path: pathlib.Path,
) -> None:
    require_binary("tmux", label="setup-matrix-check dashboard probes")
    require_binary("script", label="setup-matrix-check dashboard probes")
    paths = _paths(tmp_path)
    prelude = (
        'if [[ " $* " == *" push "* && "$PWD $*" == *matrix-upstream* ]]; then\n'
        '    echo "hint: the seeded git pushed to origin" >&2\n'
        "fi\n"
    )

    result = _run(
        paths,
        ["--cell", "project-variants", "--deep-verify"],
        {"PGAI_DEEP_VERIFY_LOG_DIR": str(paths["dv-logs"]), **_seed_git_stub(paths, prelude)},
    )

    log = paths["dv-logs"] / "setup-matrix-project-variants.log"
    log_text = log.read_text(encoding="utf-8")
    scratch = pathlib.Path(re.search(r"^cell-scratch (.+)$", log_text, re.M).group(1))
    try:
        assert result.returncode == 1, _diag(result)
        fail = re.compile(rf"^FAIL project-variants :: (\S+):matrix-upstream exit (\d+) :: {re.escape(str(log))}$")
        fails = [line for line in result.stdout.splitlines() if line.startswith("FAIL ")]
        assert len(fails) == 1 and fail.match(fails[0]), _diag(result)
        dv = [line for line in result.stdout.splitlines() if line.startswith("DEEP-VERIFY-FAIL")]
        assert dv == [fails[0].replace("FAIL project-variants", "DEEP-VERIFY-FAIL setup-matrix/project-variants")]
        assert re.search(r"^--- FAIL \S+:matrix-upstream: output line \d+ matches .*origin", log_text, re.M)
        results = dict(_assertion_results(log_text))
        assert results.get("rc-branch-remote-removed:matrix-unprefixed") == "--- ok", results
    finally:
        reap_processes_carrying_env("SETUP_MATRIX_TMUX_DIR", str(scratch / "tmux"))


def test_a_second_engine_build_fails_container_commands_naming_container_up(tmp_path: pathlib.Path) -> None:
    require_binary("tmux", label="setup-matrix-check dashboard probes")
    require_binary("script", label="setup-matrix-check dashboard probes")
    paths = _paths(tmp_path)
    harness = copy_tree_with_doubled_image_build(tmp_path / "tree")

    result = _run(
        paths,
        ["--cell", "container-commands", "--deep-verify"],
        {"PGAI_DEEP_VERIFY_LOG_DIR": str(paths["dv-logs"])},
        harness=harness,
    )

    log = paths["dv-logs"] / "setup-matrix-container-commands.log"
    log_text = log.read_text(encoding="utf-8")
    scratch = pathlib.Path(re.search(r"^cell-scratch (.+)$", log_text, re.M).group(1))
    try:
        assert result.returncode == 1, _diag(result)
        expected = f"FAIL container-commands :: engine-calls:container-up.sh exit 1 :: {log}"
        assert expected in result.stdout.splitlines(), _diag(result)
        dv = [line for line in result.stdout.splitlines() if line.startswith("DEEP-VERIFY-FAIL")]
        assert dv == [expected.replace("FAIL container-commands", "DEEP-VERIFY-FAIL setup-matrix/container-commands")]
        assert "container-up.sh: 2 build call(s), 1 run call(s)" in log_text, log_text[-3000:]
        assert "=== probe container-status " not in log_text, "a probe ran after the failing assertion"
    finally:
        reap_processes_carrying_env("SETUP_MATRIX_TMUX_DIR", str(scratch / "tmux"))


def test_inside_an_agent_wake_container_commands_is_skipped_and_the_exit_is_unchanged(tmp_path: pathlib.Path) -> None:
    paths = _paths(tmp_path)

    result = _run(
        paths,
        ["--cell", "container-commands", "--deep-verify"],
        {"PGAI_DEEP_VERIFY_LOG_DIR": str(paths["dv-logs"]), "PGAI_AGENT_WAKE_ACTIVE": "1"},
    )

    log = paths["dv-logs"] / "setup-matrix-container-commands.log"
    assert result.returncode == 0, _diag(result)
    assert result.stdout.splitlines() == [
        f"SKIPPED container-commands :: {_WAKE_SKIP_REASON} :: {log}",
        f"DEEP-VERIFY-PARTIAL setup-matrix/container-commands skipped: {_WAKE_SKIP_REASON}",
        "setup-matrix-check: 1 cell(s), 0 passed, 0 failed, 1 skipped",
    ], _diag(result)
    log_text = log.read_text(encoding="utf-8")
    assert f"--- SKIPPED: {_WAKE_SKIP_REASON}" in log_text
    assert "=== probe " not in log_text, "a skipped cell ran a probe"
    assert _log_section(log_text, "stub log docker") == [], "the engine stub was called"


def _upgrade_skip_reason() -> str | None:
    """The reason upgrade-from-public skips on this checkout, or None when it runs."""
    public, under_test = last_public_version(), checkout_version()
    if semver.gt(under_test, public):
        return None
    return (
        f"the version under test {under_test} is not newer than the last public version {public};"
        " there is nothing to upgrade from"
    )


def _assert_upgrade_skipped(result: subprocess.CompletedProcess, log: pathlib.Path, reason: str) -> None:
    assert result.returncode == 0, _diag(result)
    assert result.stdout.splitlines()[0] == f"SKIPPED upgrade-from-public :: {reason} :: {log}", _diag(result)


def _git_state(repo: pathlib.Path) -> dict[str, str]:
    """HEAD, every ref, the worktree list and the working tree's status of *repo*."""
    commands = {
        "head": ["symbolic-ref", "HEAD"],
        "head-commit": ["rev-parse", "HEAD"],
        "refs": ["for-each-ref", "--format=%(refname) %(objectname)"],
        "worktrees": ["worktree", "list", "--porcelain"],
        "status": ["status", "--porcelain=v1", "--untracked-files=all", "--ignored"],
    }
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    return {
        name: subprocess.run(
            ["git", "-C", str(repo), *args], capture_output=True, text=True, check=True, env=env
        ).stdout
        for name, args in commands.items()
    }


def test_upgrade_from_public_cell_upgrades_in_place_and_leaves_the_checkout_unchanged(
    tmp_path: pathlib.Path,
) -> None:
    require_binary("tmux", label="setup-matrix-check dashboard probes")
    require_binary("script", label="setup-matrix-check dashboard probes")
    paths = _paths(tmp_path)
    repo = scratch_repository_of_checkout(tmp_path / "repo", with_public_tag=True)
    before = _git_state(repo.root)

    result = _run(
        paths,
        ["--cell", "upgrade-from-public", "--deep-verify"],
        {"PGAI_DEEP_VERIFY_LOG_DIR": str(paths["dv-logs"])},
        harness=repo.harness,
    )

    log = paths["dv-logs"] / "setup-matrix-upgrade-from-public.log"
    log_text = log.read_text(encoding="utf-8")
    skip = _upgrade_skip_reason()
    if skip is not None:
        _assert_upgrade_skipped(result, log, skip)
        assert _git_state(repo.root) == before, "a skipped run changed the checkout"
        return
    scratch = pathlib.Path(re.search(r"^cell-scratch (.+)$", log_text, re.M).group(1))
    try:
        lines = result.stdout.splitlines()
        assert lines[0] == "PASS upgrade-from-public", _diag(result)
        assert _SUMMARY_RE.match(lines[-1]).groups() == ("1", "1", "0"), _diag(result)
        assert result.returncode == 0, _diag(result)
        assert "DEEP-VERIFY" not in result.stdout

        runs = _probe_runs(log_text)
        assert [(n, w) for n, w, _rc, _out in runs] == _UPGRADE_PROBES + _PROBE_LIST[1:], runs
        assert all(rc == want for _name, want, rc, _out in runs), [(n, w, rc) for n, w, rc, _o in runs]
        expected = [name.format(public=repo.public_version) for name in _UPGRADE_ASSERTIONS]
        results = _assertion_results(log_text)
        assert [name for name, _verdict in results][: len(expected)] == expected, results
        assert all(verdict == "--- ok" for _name, verdict in results), results

        version = checkout_version()
        upgrade = next(words for words in _probe_commands(log_text) if words[0].endswith("/scripts/upgrade.sh"))
        assert upgrade[1:4] == [version, "--force", "--dev-tree"], upgrade
        assert upgrade[5:] == _UPGRADE_FLAGS, upgrade
        assert f"VERSION after the upgrade: {version} (version under test: {version})" in log_text
        diff = log_text.split("crontab diff (before the upgrade, after it):\n", 1)[1].split("\n---", 1)[0]
        changed = [line for line in diff.splitlines() if line[:1] in "+-" and line[:3] not in ("---", "+++")]
        assert [line[:6] for line in changed] == ["-PATH=", "+PATH="], diff
        posture_re = r"^ship posture of matrix-public before the upgrade: (\S+); after it: (\S+)$"
        posture = re.search(posture_re, log_text, re.M)
        assert posture and posture.group(1) == posture.group(2), log_text[-3000:]
        assert f"last public version {repo.public_version}: tag {repo.public_tag} " in log_text
    finally:
        reap_processes_carrying_env("SETUP_MATRIX_TMUX_DIR", str(scratch / "tmux"))

    assert _git_state(repo.root) == before, "the cell changed the checkout's HEAD, refs, worktrees or working tree"


def test_a_checkout_with_no_tag_for_the_last_public_version_fails_upgrade_from_public_naming_it(
    tmp_path: pathlib.Path,
) -> None:
    paths = _paths(tmp_path)
    repo = scratch_repository_of_checkout(tmp_path / "repo", with_public_tag=False)
    public = repo.public_version

    result = _run(
        paths,
        ["--cell", "upgrade-from-public", "--deep-verify"],
        {"PGAI_DEEP_VERIFY_LOG_DIR": str(paths["dv-logs"])},
        harness=repo.harness,
    )

    log = paths["dv-logs"] / "setup-matrix-upgrade-from-public.log"
    log_text = log.read_text(encoding="utf-8")
    skip = _upgrade_skip_reason()
    if skip is not None:
        _assert_upgrade_skipped(result, log, skip)
        return
    assert result.returncode == 1, _diag(result)
    expected = f"FAIL upgrade-from-public :: public-tag:{public} exit 1 :: {log}"
    assert result.stdout.splitlines()[0] == expected, _diag(result)
    dv = [line for line in result.stdout.splitlines() if line.startswith("DEEP-VERIFY-FAIL")]
    assert dv == [expected.replace("FAIL upgrade-from-public", "DEEP-VERIFY-FAIL setup-matrix/upgrade-from-public")]
    assert f"the checkout {repo.root} holds no tag {public} or *_{public}" in log_text, log_text
    assert f"--- FAIL public-tag:{public}: the checkout holds no tag {public} or *_{public}" in log_text, log_text
    assert "=== probe " not in log_text, "a probe ran after the missing tag"
