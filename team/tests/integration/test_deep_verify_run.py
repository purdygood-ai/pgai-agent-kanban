"""
test_deep_verify_run.py
=========================
End-to-end integration tests for team/scripts/deep-verify.sh and
team/scripts/cold-build-now.sh -- the DEEP-VERIFY tier's on-demand runner
and its narrow operator alias.

These tests invoke the real scripts via subprocess against a temporary
kanban root (PGAI_AGENT_KANBAN_ROOT_PATH redirected to tmp_path) and a small
git repository standing in for the commit under test (PGAI_DEV_TREE_PATH).
The project's deep-verify hook is a short shell script the test writes at
the kanban-side tier, projects/<name>/hooks/deep-verify.sh. No test builds
an image or starts a container engine.

Coverage:
  - No hook at any tier: "deep-verify hook: none configured", exit 0, no
    ledger record, no bug, no log folder.
  - --dry-run with a hook: the resolution line and the command it would
    run; the hook does not run and nothing is written.
  - A hook that prints nothing and exits 0: verdict passed, one ledger
    record with its time, version, commit, hook path and source and hook
    arguments, no bug, exit 0. One partial line: verdict partial, no bug,
    exit 0.
  - Fail lines for alpha and beta with exit 1: verdict failed, two bugs
    each naming its check, reason and log path, exit 1; a repeat run cites
    both; after the alpha bug is done, a new alpha bug is filed.
  - Exit 3 with no fail line: one bug for the check "hook" naming exit 3
    and the last output line.
  - A 2-second limit: the hook's process group is gone afterwards, verdict
    timed-out, one bug for "hook". A limit that is not a positive whole
    number warns and the run uses 3600.
  - Hook arguments after a bare --, the working directory, the seven
    PGAI_* variables and the run's new log folder; the output is shown
    with the "[hook deep-verify] " prefix and saved in that folder.
  - This checkout's in-repo hook, .pgai/hooks/deep-verify.sh, resolves
    with source in-repo under --dry-run when allow_in_repo_hooks = true.
  - An unregistered --project refuses dual-channel and writes nothing.
  - A python3 older than 3.12 first on PATH, on demand or --scheduled and
    due: the guard's refusal is the one error printed, once; exit 1, no hook
    runs, no log folder, record or bug. On a supported python3 a scheduled
    run that is not due prints its one narration line and exits 0, and a
    run whose result cannot be classified still ends with
    deep_verify.result_unreadable.
  - --image or --operator-approved given to deep-verify.sh before the bare
    -- is refused dual-channel before anything runs; the remedy, run as
    printed, runs the hook with those words after --.
  - cold-build-now.sh runs the same hook and yields the same record shape;
    with --image all it yields the record deep-verify.sh -- --image all
    yields.
  - The kanban's own hook (harness/deep-verify-hook.sh) through a one-line
    kanban-side hook, which runs the setup matrix first: on a scratch copy
    of the tree with one unquoted-root cron job line
    (tests.fixtures.setup_matrix_tree), -- --cell space-in-root files one
    bug naming setup-matrix/space-in-root and ends failed, and a second run
    cites it; on this checkout -- --cell plain runs the real plain cell and
    ends partial with no fail line. With a stub matrix and a stub lane
    (the hook's PGAI_DEEP_VERIFY_SETUP_MATRIX_CMD and
    PGAI_DEEP_VERIFY_COLD_LANE_CMD seams): no arguments runs every cell and
    ends partial with no fail line; -- --image all, authorized, ends
    passed; -- --no-matrix --image all runs no cell. The full twelve-cell
    matrix is not run here (several minutes; TESTER runs it): the real
    matrix cases name their cells.

Test names describe behaviour under test, never bug/task IDs (team/roles/TESTER.md,
Test Authoring Guidelines, anti-pattern 6).
"""

from __future__ import annotations

import json
import os
import pathlib
import re
import shlex
import subprocess

import signal

import pytest
from tests.fixtures.binary_guard import require_binary
from tests.fixtures.fake_container_engine import FakeEngine
from tests.fixtures.process_progress import processes_carrying_env, reap_processes_carrying_env
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.fixtures.setup_matrix_tree import copy_tree_with_unquoted_cron_root


@pytest.fixture(autouse=True)
def _require_git() -> None:
    """Every test builds a small git repository as the commit under test."""
    require_binary("git", label="deep-verify-run")


# ---------------------------------------------------------------------------
# Path resolution -- anchored to this file's own location.
# test file:  team/tests/integration/test_deep_verify_run.py
# team/:      .../team
# ---------------------------------------------------------------------------
_TEAM_DIR = pathlib.Path(__file__).parent.parent.parent
_REPO_ROOT = _TEAM_DIR.parent
_SCRIPTS_DIR = _TEAM_DIR / "scripts"
_DEEP_VERIFY_SCRIPT = _SCRIPTS_DIR / "deep-verify.sh"
_COLD_BUILD_NOW_SCRIPT = _SCRIPTS_DIR / "cold-build-now.sh"

_PROJECT = "demo"
_VERSION = "v7.7.7"

_HOOK_PASS = "#!/usr/bin/env bash\nexit 0\n"
_HOOK_PARTIAL = "#!/usr/bin/env bash\necho 'DEEP-VERIFY-PARTIAL no image selected'\nexit 0\n"
_HOOK_ALPHA_BETA = """\
#!/usr/bin/env bash
echo "DEEP-VERIFY-FAIL alpha :: alpha output differs :: /srv/logs/alpha.log"
echo "DEEP-VERIFY-FAIL beta :: beta exited 2 :: /srv/logs/beta.log"
exit 1
"""
_HOOK_EXIT_3 = "#!/usr/bin/env bash\necho 'checking things'\necho 'the last thing it said'\nexit 3\n"


# ---------------------------------------------------------------------------
# Fixture helpers
# ---------------------------------------------------------------------------


def _make_kanban_root(tmp_path: pathlib.Path, *, register_project: str | None = _PROJECT) -> pathlib.Path:
    root = tmp_path / "kanban_root"
    (root / "projects").mkdir(parents=True, exist_ok=True)
    if register_project:
        (root / "projects.cfg").write_text(f"[project:{register_project}]\npriority = 1\n", encoding="utf-8")
        project_dir = root / "projects" / register_project
        project_dir.mkdir(parents=True, exist_ok=True)
        (project_dir / "project.cfg").write_text(f"[project]\nproject_name = {register_project}\n", encoding="utf-8")
    else:
        (root / "projects.cfg").write_text("", encoding="utf-8")
    return root


def _make_dev_tree(tmp_path: pathlib.Path) -> tuple[pathlib.Path, str]:
    """A one-commit git repository carrying a VERSION file; returns (path, short commit)."""
    dev_tree = tmp_path / "dev_tree"
    dev_tree.mkdir(parents=True, exist_ok=True)
    (dev_tree / "VERSION").write_text(f"{_VERSION}\n", encoding="utf-8")
    env = dict(os.environ)
    env.update(
        GIT_AUTHOR_NAME="Test Fixture",
        GIT_AUTHOR_EMAIL="fixture@example.invalid",
        GIT_COMMITTER_NAME="Test Fixture",
        GIT_COMMITTER_EMAIL="fixture@example.invalid",
    )
    for argv in (["git", "init", "--quiet"], ["git", "add", "VERSION"], ["git", "commit", "--quiet", "-m", "seed"]):
        subprocess.run(argv, cwd=str(dev_tree), env=env, check=True)
    commit = subprocess.run(
        ["git", "rev-parse", "--short", "HEAD"], cwd=str(dev_tree), capture_output=True, text=True, check=True
    ).stdout.strip()
    return dev_tree, commit


def _write_hook(kanban_root: pathlib.Path, contents: str, project: str = _PROJECT) -> pathlib.Path:
    hook = kanban_root / "projects" / project / "hooks" / "deep-verify.sh"
    hook.parent.mkdir(parents=True, exist_ok=True)
    hook.write_text(contents, encoding="utf-8")
    hook.chmod(0o755)
    return hook


def _set_hooks_cfg(kanban_root: pathlib.Path, lines: str, project: str = _PROJECT) -> None:
    (kanban_root / "projects" / project / "project.cfg").write_text(
        f"[project]\nproject_name = {project}\n[hooks]\n{lines}", encoding="utf-8"
    )


def _run(
    tmp_path: pathlib.Path,
    kanban_root: pathlib.Path,
    dev_tree: pathlib.Path | None,
    args: list,
    *,
    script: pathlib.Path = _DEEP_VERIFY_SCRIPT,
    path_dirs: tuple = (),
    extra_env: dict | None = None,
) -> subprocess.CompletedProcess:
    env = _env(tmp_path, kanban_root, dev_tree, path_dirs=path_dirs)
    env.update(extra_env or {})
    return subprocess.run(["bash", str(script), *args], capture_output=True, text=True, env=env, timeout=90)


def _env(
    tmp_path: pathlib.Path, kanban_root: pathlib.Path, dev_tree: pathlib.Path | None, *, path_dirs: tuple = ()
) -> dict:
    """The scrubbed environment a run gets; *path_dirs* go first on PATH (a stub python3)."""
    extra = {"PGAI_AGENT_KANBAN_ROOT_PATH": str(kanban_root)}
    if dev_tree is not None:
        extra["PGAI_DEV_TREE_PATH"] = str(dev_tree)
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    return build_scrubbed_env(home_dir=home, extra_path_dirs=path_dirs, extra_env=extra)


def _ledger_path(kanban_root: pathlib.Path, project: str = _PROJECT) -> pathlib.Path:
    return kanban_root / "projects" / project / "deep-verify-ledger.md"


def _bug_files(kanban_root: pathlib.Path, project: str = _PROJECT) -> list:
    bugs_dir = kanban_root / "projects" / project / "bugs"
    return sorted(bugs_dir.glob("BUG-*.md")) if bugs_dir.exists() else []


def _logs_root(kanban_root: pathlib.Path, project: str = _PROJECT) -> pathlib.Path:
    return kanban_root / "projects" / project / "logs" / "deep-verify"


def _bug_for_check(kanban_root: pathlib.Path, check: str) -> list:
    return [p for p in _bug_files(kanban_root) if f"- Check: `{check}`" in p.read_text(encoding="utf-8")]


# ---------------------------------------------------------------------------
# --help
# ---------------------------------------------------------------------------


def test_deep_verify_help_prints_usage_and_exits_zero(tmp_path: pathlib.Path) -> None:
    kanban_root = _make_kanban_root(tmp_path)
    result = _run(tmp_path, kanban_root, None, ["--help"])
    assert result.returncode == 0
    assert "Usage: deep-verify.sh" in result.stdout
    assert "--dry-run" in result.stdout


def test_cold_build_now_help_prints_usage_and_exits_zero(tmp_path: pathlib.Path) -> None:
    kanban_root = _make_kanban_root(tmp_path)
    result = _run(tmp_path, kanban_root, None, ["--help"], script=_COLD_BUILD_NOW_SCRIPT)
    assert result.returncode == 0
    assert "Usage: cold-build-now.sh" in result.stdout


# ---------------------------------------------------------------------------
# No hook, and --dry-run
# ---------------------------------------------------------------------------


def test_no_hook_at_any_tier_prints_none_configured_and_records_nothing(tmp_path: pathlib.Path) -> None:
    kanban_root = _make_kanban_root(tmp_path)
    dev_tree, _ = _make_dev_tree(tmp_path)

    result = _run(tmp_path, kanban_root, dev_tree, ["--project", _PROJECT])

    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.splitlines()[0] == "deep-verify hook: none configured"
    assert not _ledger_path(kanban_root).exists()
    assert _bug_files(kanban_root) == []
    assert not _logs_root(kanban_root).exists()


def test_dry_run_prints_resolution_and_command_and_runs_nothing(tmp_path: pathlib.Path) -> None:
    kanban_root = _make_kanban_root(tmp_path)
    dev_tree, _ = _make_dev_tree(tmp_path)
    marker = tmp_path / "hook-ran"
    hook = _write_hook(kanban_root, f"#!/usr/bin/env bash\ntouch '{marker}'\nexit 1\n")

    result = _run(tmp_path, kanban_root, dev_tree, ["--project", _PROJECT, "--dry-run", "--", "one", "two words"])

    assert result.returncode == 0, result.stdout + result.stderr
    lines = result.stdout.splitlines()
    assert lines[0] == f"deep-verify hook: {hook} (source: kanban-side)"
    assert f"would run {shlex.quote(str(hook))} one two\\ words in {dev_tree}" in lines[1]
    assert not marker.exists()
    assert not _ledger_path(kanban_root).exists()
    assert _bug_files(kanban_root) == []
    assert not _logs_root(kanban_root).exists()


def test_this_checkout_in_repo_hook_resolves_when_in_repo_hooks_are_allowed(tmp_path: pathlib.Path) -> None:
    kanban_root = _make_kanban_root(tmp_path)
    _set_hooks_cfg(kanban_root, "allow_in_repo_hooks = true\n")

    result = _run(tmp_path, kanban_root, _REPO_ROOT, ["--project", _PROJECT, "--dry-run"])

    assert result.returncode == 0, result.stdout + result.stderr
    resolution = result.stdout.splitlines()[0]
    assert resolution.startswith(f"deep-verify hook: {_REPO_ROOT / '.pgai' / 'hooks' / 'deep-verify.sh'} "), resolution
    assert "(source: in-repo" in resolution
    assert not _ledger_path(kanban_root).exists()


# ---------------------------------------------------------------------------
# passed and partial
# ---------------------------------------------------------------------------


def test_silent_passing_hook_records_one_passed_record_and_files_no_bug(tmp_path: pathlib.Path) -> None:
    kanban_root = _make_kanban_root(tmp_path)
    dev_tree, commit = _make_dev_tree(tmp_path)
    hook = _write_hook(kanban_root, _HOOK_PASS)

    result = _run(tmp_path, kanban_root, dev_tree, ["--project", _PROJECT, "--", "--quick"])

    assert result.returncode == 0, result.stdout + result.stderr
    ledger_text = _ledger_path(kanban_root).read_text(encoding="utf-8")
    assert len(re.findall(r"^## Deep-Verify Run: \S+ — demo — v7\.7\.7$", ledger_text, re.M)) == 1
    assert f"- Commit: {commit}" in ledger_text
    assert "- Verdict: passed" in ledger_text
    assert f"- Hook: {hook}" in ledger_text
    assert "- Hook Source: kanban-side" in ledger_text
    assert '- Hook Arguments: ["--quick"]' in ledger_text
    assert _bug_files(kanban_root) == []


def test_partial_line_yields_partial_verdict_no_bug_and_exit_zero(tmp_path: pathlib.Path) -> None:
    kanban_root = _make_kanban_root(tmp_path)
    dev_tree, _ = _make_dev_tree(tmp_path)
    _write_hook(kanban_root, _HOOK_PARTIAL)

    result = _run(tmp_path, kanban_root, dev_tree, ["--project", _PROJECT])

    assert result.returncode == 0, result.stdout + result.stderr
    ledger_text = _ledger_path(kanban_root).read_text(encoding="utf-8")
    assert "- Verdict: partial" in ledger_text
    assert "no image selected" in ledger_text
    assert _bug_files(kanban_root) == []


# ---------------------------------------------------------------------------
# failed: one bug per failed check, keyed on the check name
# ---------------------------------------------------------------------------


def test_two_fail_lines_file_two_bugs_each_naming_check_reason_and_log(tmp_path: pathlib.Path) -> None:
    kanban_root = _make_kanban_root(tmp_path)
    dev_tree, _ = _make_dev_tree(tmp_path)
    _write_hook(kanban_root, _HOOK_ALPHA_BETA)

    result = _run(tmp_path, kanban_root, dev_tree, ["--project", _PROJECT])

    assert result.returncode != 0, result.stdout + result.stderr
    assert "- Verdict: failed" in _ledger_path(kanban_root).read_text(encoding="utf-8")
    assert len(_bug_files(kanban_root)) == 2
    for check, reason, log in (
        ("alpha", "alpha output differs", "/srv/logs/alpha.log"),
        ("beta", "beta exited 2", "/srv/logs/beta.log"),
    ):
        [bug] = _bug_for_check(kanban_root, check)
        content = bug.read_text(encoding="utf-8")
        assert reason in content
        assert log in content
        assert bug.name.split("-deep-verify")[0] in result.stdout


def test_repeat_run_cites_open_bugs_and_a_done_bug_is_filed_again(tmp_path: pathlib.Path) -> None:
    kanban_root = _make_kanban_root(tmp_path)
    dev_tree, _ = _make_dev_tree(tmp_path)
    _write_hook(kanban_root, _HOOK_ALPHA_BETA)

    first = _run(tmp_path, kanban_root, dev_tree, ["--project", _PROJECT])
    assert first.returncode == 1, first.stdout + first.stderr
    filed = _bug_files(kanban_root)
    assert len(filed) == 2

    second = _run(tmp_path, kanban_root, dev_tree, ["--project", _PROJECT])
    assert second.returncode == 1, second.stdout + second.stderr
    assert _bug_files(kanban_root) == filed
    for bug in filed:
        assert f"citing existing {bug.name.split('-deep-verify')[0]}" in second.stdout

    [alpha] = _bug_for_check(kanban_root, "alpha")
    alpha.write_text(alpha.read_text(encoding="utf-8").replace("## Status\nopen", "## Status\ndone"), encoding="utf-8")

    third = _run(tmp_path, kanban_root, dev_tree, ["--project", _PROJECT])
    assert third.returncode == 1, third.stdout + third.stderr
    assert len(_bug_for_check(kanban_root, "alpha")) == 2
    assert len(_bug_for_check(kanban_root, "beta")) == 1


def test_non_zero_exit_without_fail_line_files_one_hook_bug_naming_exit_and_last_line(tmp_path: pathlib.Path) -> None:
    kanban_root = _make_kanban_root(tmp_path)
    dev_tree, _ = _make_dev_tree(tmp_path)
    _write_hook(kanban_root, _HOOK_EXIT_3)

    result = _run(tmp_path, kanban_root, dev_tree, ["--project", _PROJECT])

    assert result.returncode == 1, result.stdout + result.stderr
    [bug] = _bug_files(kanban_root)
    content = bug.read_text(encoding="utf-8")
    assert "- Check: `hook`" in content
    assert "exited 3" in content
    assert "the last thing it said" in content


# ---------------------------------------------------------------------------
# The time limit
# ---------------------------------------------------------------------------


def test_hook_past_its_time_limit_is_stopped_with_its_process_group(tmp_path: pathlib.Path) -> None:
    kanban_root = _make_kanban_root(tmp_path)
    dev_tree, _ = _make_dev_tree(tmp_path)
    _set_hooks_cfg(kanban_root, "deep_verify_hook_timeout_seconds = 2\n")
    pgid_file = tmp_path / "hook.pgid"
    _write_hook(
        kanban_root,
        f"#!/usr/bin/env bash\nps -o pgid= $$ | tr -d ' ' > '{pgid_file}'\nsleep 60 &\nsleep 60\n",
    )

    result = _run(tmp_path, kanban_root, dev_tree, ["--project", _PROJECT])

    assert result.returncode == 1, result.stdout + result.stderr
    pgid = int(pgid_file.read_text(encoding="utf-8").strip())
    with pytest.raises(ProcessLookupError):
        os.killpg(pgid, 0)
    assert "- Verdict: timed-out" in _ledger_path(kanban_root).read_text(encoding="utf-8")
    [bug] = _bug_files(kanban_root)
    assert "- Check: `hook`" in bug.read_text(encoding="utf-8")


def test_timeout_that_is_not_a_positive_whole_number_warns_and_uses_the_default(tmp_path: pathlib.Path) -> None:
    kanban_root = _make_kanban_root(tmp_path)
    dev_tree, _ = _make_dev_tree(tmp_path)
    _set_hooks_cfg(kanban_root, "deep_verify_hook_timeout_seconds = 5m\n")
    _write_hook(kanban_root, _HOOK_PASS)

    result = _run(tmp_path, kanban_root, dev_tree, ["--project", _PROJECT])

    assert result.returncode == 0, result.stdout + result.stderr
    assert "deep_verify_hook_timeout_seconds = '5m'" in result.stderr
    assert "using the default, 3600s" in result.stderr
    assert "time limit 3600s" in result.stdout


# ---------------------------------------------------------------------------
# What the hook receives, and where its output goes
# ---------------------------------------------------------------------------

_ENV_NAMES = (
    "PGAI_PROJECT_NAME",
    "PGAI_PROJECT_ROOT",
    "PGAI_DEV_TREE_PATH",
    "PGAI_KANBAN_ROOT",
    "PGAI_DEEP_VERIFY_VERSION",
    "PGAI_DEEP_VERIFY_COMMIT",
    "PGAI_DEEP_VERIFY_LOG_DIR",
)


def test_hook_gets_its_arguments_working_directory_variables_and_a_new_log_folder(tmp_path: pathlib.Path) -> None:
    kanban_root = _make_kanban_root(tmp_path)
    dev_tree, commit = _make_dev_tree(tmp_path)
    capture = tmp_path / "capture.json"
    names = " ".join(_ENV_NAMES)
    _write_hook(
        kanban_root,
        "#!/usr/bin/env bash\n"
        f'python3 -c \'import json, os, sys; json.dump({{"argv": sys.argv[1:], "cwd": os.getcwd(), '
        f'"env": {{n: os.environ.get(n) for n in "{names}".split()}}}}, open("{capture}", "w"))\' "$@"\n'
        "echo 'hello from the hook'\n",
    )

    result = _run(tmp_path, kanban_root, dev_tree, ["--project", _PROJECT, "--", "one", "two words"])

    assert result.returncode == 0, result.stdout + result.stderr
    seen = json.loads(capture.read_text(encoding="utf-8"))
    assert seen["argv"] == ["one", "two words"]
    assert pathlib.Path(seen["cwd"]).resolve() == dev_tree.resolve()
    env = seen["env"]
    assert all(env[name] for name in _ENV_NAMES), env
    project_root = kanban_root / "projects" / _PROJECT
    assert env["PGAI_PROJECT_NAME"] == _PROJECT
    assert pathlib.Path(env["PGAI_PROJECT_ROOT"]) == project_root
    assert pathlib.Path(env["PGAI_DEV_TREE_PATH"]).resolve() == dev_tree.resolve()
    assert pathlib.Path(env["PGAI_KANBAN_ROOT"]) == kanban_root
    assert env["PGAI_DEEP_VERIFY_VERSION"] == _VERSION
    assert env["PGAI_DEEP_VERIFY_COMMIT"] == commit
    log_dir = pathlib.Path(env["PGAI_DEEP_VERIFY_LOG_DIR"])
    assert log_dir.is_dir()
    assert log_dir.parent == _logs_root(kanban_root)
    assert log_dir.is_relative_to(project_root / "logs")

    assert "[hook deep-verify] hello from the hook" in result.stdout
    assert "hello from the hook" in (log_dir / "output.log").read_text(encoding="utf-8")


def test_each_run_gets_its_own_log_folder(tmp_path: pathlib.Path) -> None:
    kanban_root = _make_kanban_root(tmp_path)
    dev_tree, _ = _make_dev_tree(tmp_path)
    _write_hook(kanban_root, '#!/usr/bin/env bash\necho "$PGAI_DEEP_VERIFY_LOG_DIR"\n')

    first = _run(tmp_path, kanban_root, dev_tree, ["--project", _PROJECT])
    second = _run(tmp_path, kanban_root, dev_tree, ["--project", _PROJECT])

    assert first.returncode == 0 and second.returncode == 0, first.stderr + second.stderr
    assert len([p for p in _logs_root(kanban_root).iterdir() if p.is_dir()]) == 2


# ---------------------------------------------------------------------------
# Unregistered project refusal
# ---------------------------------------------------------------------------


def test_unregistered_project_refuses_dual_channel_and_writes_no_record(tmp_path: pathlib.Path) -> None:
    kanban_root = _make_kanban_root(tmp_path, register_project=None)
    dev_tree, _ = _make_dev_tree(tmp_path)

    result = _run(tmp_path, kanban_root, dev_tree, ["--project", "nonexistent-project"])

    assert result.returncode == 1
    assert "error:   project_resolve.not_found" in result.stderr
    assert "message:" in result.stderr
    assert "remedy:" in result.stderr
    assert not _ledger_path(kanban_root, "nonexistent-project").exists()


# ---------------------------------------------------------------------------
# One error contract: an older python3, and a result that cannot be classified
# ---------------------------------------------------------------------------

# A hook that takes write permission off its own log folder, so the classifier
# cannot write result.json there and the run cannot be classified.
_HOOK_LOCKS_ITS_LOG_DIR = '#!/usr/bin/env bash\nchmod a-w "$PGAI_DEEP_VERIFY_LOG_DIR"\nexit 0\n'


def _error_lines(result: subprocess.CompletedProcess) -> list:
    return [line for line in (result.stdout + result.stderr).splitlines() if line.startswith("error:")]


# A clock inside the default 03:00-03:59 UTC off-hours window, and one outside it.
_NOW_IN_WINDOW = "2026-09-10T03:15:00+00:00"
_NOW_OUTSIDE_WINDOW = "2026-09-10T12:00:00+00:00"


@pytest.mark.parametrize(
    "mode_args",
    [[], ["--scheduled"]],
    ids=["on-demand", "scheduled-and-due"],
)
def test_older_python3_prints_the_guard_refusal_once_and_runs_and_records_nothing(
    tmp_path: pathlib.Path, mode_args: list
) -> None:
    kanban_root = _make_kanban_root(tmp_path)
    dev_tree, _ = _make_dev_tree(tmp_path)
    marker = tmp_path / "hook-ran.txt"
    _write_hook(kanban_root, f"#!/usr/bin/env bash\ntouch '{marker}'\nexit 0\n")
    log = tmp_path / "python39.log"
    old_bin = tmp_path / "old-bin"
    old_bin.mkdir()
    stub = old_bin / "python3"
    stub.write_text(
        "#!/usr/bin/env bash\n"
        f'printf "%s\\n" "$*" >> "{log}"\n'
        'if [[ "${1:-}" == "--version" ]]; then echo "Python 3.9.18"; exit 0; fi\n'
        "exit 1\n",
        encoding="utf-8",
    )
    stub.chmod(0o755)

    result = _run(
        tmp_path,
        kanban_root,
        dev_tree,
        ["--project", _PROJECT, *mode_args],
        path_dirs=(old_bin,),
        extra_env={"PGAI_DEEP_VERIFY_NOW": _NOW_IN_WINDOW},
    )

    output = result.stdout + result.stderr
    assert result.returncode == 1, output
    assert _error_lines(result) == ["error:   python_version_guard.too_old"], output
    assert "deep_verify.result_unreadable" not in output and "[hook deep-verify]" not in output, output
    assert not marker.exists(), "the hook ran under an old python3"
    assert not _ledger_path(kanban_root).exists()
    assert not _logs_root(kanban_root).exists()
    assert _bug_files(kanban_root) == []
    assert log.read_text(encoding="utf-8").splitlines() == ["--version"], output


def test_scheduled_run_not_due_on_a_supported_python3_prints_its_narration_and_exits_zero(
    tmp_path: pathlib.Path,
) -> None:
    kanban_root = _make_kanban_root(tmp_path)
    dev_tree, _ = _make_dev_tree(tmp_path)
    marker = tmp_path / "hook-ran.txt"
    _write_hook(kanban_root, f"#!/usr/bin/env bash\ntouch '{marker}'\nexit 0\n")

    result = _run(
        tmp_path,
        kanban_root,
        dev_tree,
        ["--project", _PROJECT, "--scheduled"],
        extra_env={"PGAI_DEEP_VERIFY_NOW": _NOW_OUTSIDE_WINDOW},
    )

    output = result.stdout + result.stderr
    assert result.returncode == 0, output
    assert _error_lines(result) == [], output
    assert [line for line in result.stdout.splitlines() if line.strip()] == [
        f"deep-verify: project={_PROJECT} scheduled run not due "
        "(outside off-hours window 03:00-03:59 UTC; checked at 12:00 UTC)"
    ], output
    assert not marker.exists(), "a scheduled run that is not due ran the hook"
    assert not _ledger_path(kanban_root).exists()
    assert not _logs_root(kanban_root).exists()


def test_result_that_cannot_be_classified_on_a_supported_python3_keeps_its_own_error(tmp_path: pathlib.Path) -> None:
    kanban_root = _make_kanban_root(tmp_path)
    dev_tree, _ = _make_dev_tree(tmp_path)
    _write_hook(kanban_root, _HOOK_LOCKS_ITS_LOG_DIR)

    result = _run(tmp_path, kanban_root, dev_tree, ["--project", _PROJECT])
    for run_dir in _logs_root(kanban_root).iterdir():
        run_dir.chmod(0o755)

    output = result.stdout + result.stderr
    assert result.returncode == 1, output
    assert _error_lines(result) == ["error:   deep_verify.result_unreadable"], output
    assert not _ledger_path(kanban_root).exists()
    assert _bug_files(kanban_root) == []


# ---------------------------------------------------------------------------
# --image / --operator-approved given to deep-verify.sh directly
# ---------------------------------------------------------------------------

_ARGV_HOOK = "#!/usr/bin/env bash\nprintf '%s\\n' \"$@\" > '{capture}'\n"


@pytest.mark.parametrize(
    "hook_options",
    [["--image", "all"], ["--operator-approved"], ["--image=debian", "--operator-approved"]],
    ids=["image-all", "operator-approved", "both"],
)
def test_container_options_before_the_separator_are_refused_and_the_remedy_runs_the_hook_with_them(
    tmp_path: pathlib.Path, hook_options: list
) -> None:
    kanban_root = _make_kanban_root(tmp_path)
    dev_tree, _ = _make_dev_tree(tmp_path)
    capture = tmp_path / "hook-argv.txt"
    _write_hook(kanban_root, _ARGV_HOOK.format(capture=capture))

    result = _run(tmp_path, kanban_root, dev_tree, ["--project", _PROJECT, *hook_options, "--", "two words"])

    assert result.returncode == 1, result.stdout + result.stderr
    assert "error:   deep_verify.hook_option_before_separator" in result.stderr
    assert re.search(r"^message:\s+\S", result.stderr, re.MULTILINE), result.stderr
    # Refused before anything ran: no resolution line, no hook, nothing written.
    assert "deep-verify hook:" not in result.stdout
    assert not capture.exists()
    assert not _ledger_path(kanban_root).exists()
    assert not _logs_root(kanban_root).exists()
    assert _bug_files(kanban_root) == []

    remedy = re.search(r"^remedy:\s+(.*)$", result.stderr, re.MULTILINE).group(1)
    words = shlex.split(remedy)
    assert words[:2] == ["bash", str(_DEEP_VERIFY_SCRIPT)]
    assert words[2:] == ["--project", _PROJECT, "--", *hook_options, "two words"]

    rerun = subprocess.run(
        ["bash", "-c", remedy], capture_output=True, text=True, env=_env(tmp_path, kanban_root, dev_tree), timeout=90
    )
    assert rerun.returncode == 0, rerun.stdout + rerun.stderr
    assert capture.read_text(encoding="utf-8").splitlines() == [*hook_options, "two words"]
    assert "- Verdict: passed" in _ledger_path(kanban_root).read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# cold-build-now.sh delegation
# ---------------------------------------------------------------------------


def _record_body(kanban_root: pathlib.Path) -> list:
    """The ledger's one record, minus its header line (which carries the time)."""
    text = _ledger_path(kanban_root).read_text(encoding="utf-8")
    assert text.count("## Deep-Verify Run:") == 1, text
    record = text.split("## Deep-Verify Run:", 1)[1].splitlines()
    return [line for line in record[1:] if line.strip()]


def test_cold_build_now_hands_its_container_options_to_the_hook_after_the_separator(
    tmp_path: pathlib.Path,
) -> None:
    dev_tree, _ = _make_dev_tree(tmp_path)
    records = []
    for name, script, args in (
        ("alias", _COLD_BUILD_NOW_SCRIPT, ["--project", _PROJECT, "--image", "all"]),
        ("direct", _DEEP_VERIFY_SCRIPT, ["--project", _PROJECT, "--", "--image", "all"]),
    ):
        run_dir = tmp_path / name
        run_dir.mkdir()
        kanban_root = _make_kanban_root(run_dir)
        capture = run_dir / "hook-argv.txt"
        # Each root has its own hook path; it is masked before comparing.
        hook = _write_hook(kanban_root, _ARGV_HOOK.format(capture=capture))

        result = _run(run_dir, kanban_root, dev_tree, args, script=script)

        assert result.returncode == 0, result.stdout + result.stderr
        assert capture.read_text(encoding="utf-8").splitlines() == ["--image", "all"]
        records.append([line.replace(str(hook), "<hook>") for line in _record_body(kanban_root)])

    assert records[0] == records[1]
    assert '- Hook Arguments: ["--image", "all"]' in records[0]



def test_cold_build_now_runs_the_same_hook_and_yields_the_same_record_shape(tmp_path: pathlib.Path) -> None:
    kanban_root = _make_kanban_root(tmp_path)
    dev_tree, _ = _make_dev_tree(tmp_path)
    _write_hook(kanban_root, _HOOK_PASS)

    result = _run(tmp_path, kanban_root, dev_tree, ["--project", _PROJECT], script=_COLD_BUILD_NOW_SCRIPT)

    assert result.returncode == 0, result.stdout + result.stderr
    ledger_text = _ledger_path(kanban_root).read_text(encoding="utf-8")
    assert "- Verdict: passed" in ledger_text
    assert "- Hook Source: kanban-side" in ledger_text


def test_cold_build_now_missing_project_flag_refuses_without_delegating(tmp_path: pathlib.Path) -> None:
    kanban_root = _make_kanban_root(tmp_path)
    result = _run(tmp_path, kanban_root, None, [], script=_COLD_BUILD_NOW_SCRIPT)
    assert result.returncode == 1
    assert "--project is required" in result.stderr


# ---------------------------------------------------------------------------
# The kanban's own hook: the setup matrix, then the container tier
# ---------------------------------------------------------------------------

# A kanban-side hook that runs the kanban's own harness from the dev tree,
# so these tests exercise the kanban-side tier against the harness
# docs/OPERATIONS.md, "The kanban's own hook", describes.
_KANBAN_HOOK = '#!/usr/bin/env bash\nexec bash team/scripts/harness/deep-verify-hook.sh "$@"\n'
_MATRIX_TIMEOUT_SECONDS = 600

# A stand-in for setup-matrix-check.sh: records its arguments, every cell passes.
_STUB_MATRIX = """#!/usr/bin/env bash
printf '%s\\n' "$*" >> '{record}'
echo 'PASS plain'
echo 'setup-matrix-check: 1 cell(s), 1 passed, 0 failed'
"""
# A stand-in for the cold-build lane: every pair built.
_STUB_LANE = "#!/usr/bin/env bash\necho 'stub lane: nothing built'\nexit 0\n"


def _run_kanban_hook(
    tmp_path: pathlib.Path,
    kanban_root: pathlib.Path,
    dev_tree: pathlib.Path,
    args: list,
    extra_env: dict | None = None,
    extra_path_dirs: list | None = None,
) -> subprocess.CompletedProcess:
    """deep-verify.sh through the kanban's own hook, in its own session so a
    run stopped at the test's time limit is stopped whole."""
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    temp = tmp_path / "temp"
    temp.mkdir(exist_ok=True)
    env = build_scrubbed_env(
        home_dir=home,
        extra_path_dirs=extra_path_dirs or [],
        extra_env={
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(kanban_root),
            "PGAI_DEV_TREE_PATH": str(dev_tree),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(temp),
            **(extra_env or {}),
        },
    )
    proc = subprocess.Popen(
        ["bash", str(_DEEP_VERIFY_SCRIPT), *args],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
        cwd=str(tmp_path),
        start_new_session=True,
    )
    try:
        out, err = proc.communicate(timeout=_MATRIX_TIMEOUT_SECONDS)
    except subprocess.TimeoutExpired:
        os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
        proc.communicate()
        raise
    return subprocess.CompletedProcess(proc.args, proc.returncode, out, err)


def _hook_lines(result: subprocess.CompletedProcess, marker: str) -> list:
    """The hook's result lines, as deep-verify.sh showed them."""
    prefix = f"[hook deep-verify] {marker} "
    return [line.removeprefix("[hook deep-verify] ") for line in result.stdout.splitlines() if line.startswith(prefix)]


def test_a_seeded_space_in_root_defect_files_one_bug_and_a_second_run_cites_it(tmp_path: pathlib.Path) -> None:
    kanban_root = _make_kanban_root(tmp_path)
    seeded = copy_tree_with_unquoted_cron_root(tmp_path / "tree")
    _write_hook(kanban_root, _KANBAN_HOOK)
    args = ["--project", _PROJECT, "--", "--cell", "space-in-root"]

    first = _run_kanban_hook(tmp_path, kanban_root, seeded.root, args)

    assert first.returncode == 1, first.stdout + first.stderr
    [fail] = _hook_lines(first, "DEEP-VERIFY-FAIL")
    assert fail.startswith(f"DEEP-VERIFY-FAIL setup-matrix/space-in-root :: {seeded.fail_probe} exit 1 :: "), fail
    assert "- Verdict: failed" in _ledger_path(kanban_root).read_text(encoding="utf-8")
    [bug] = _bug_files(kanban_root)
    assert _bug_for_check(kanban_root, "setup-matrix/space-in-root") == [bug]
    assert seeded.fail_probe in bug.read_text(encoding="utf-8")

    second = _run_kanban_hook(tmp_path, kanban_root, seeded.root, args)

    assert second.returncode == 1, second.stdout + second.stderr
    assert _bug_files(kanban_root) == [bug]
    assert f"citing existing {bug.name.split('-deep-verify')[0]}" in second.stdout


def test_one_real_cell_on_this_checkout_ends_partial_with_no_fail_line(tmp_path: pathlib.Path) -> None:
    require_binary("tmux", label="setup-matrix-check dashboard probes")
    require_binary("script", label="setup-matrix-check dashboard probes")
    kanban_root = _make_kanban_root(tmp_path)
    _write_hook(kanban_root, _KANBAN_HOOK)

    result = _run_kanban_hook(tmp_path, kanban_root, _REPO_ROOT, ["--project", _PROJECT, "--", "--cell", "plain"])

    [cell_log] = _logs_root(kanban_root).glob("*/setup-matrix-plain.log")
    cell_tmux = pathlib.Path(re.search(r"^cell-scratch (.+)$", cell_log.read_text(encoding="utf-8"), re.M)[1]) / "tmux"
    try:
        assert processes_carrying_env("SETUP_MATRIX_TMUX_DIR", str(cell_tmux)) == []
    finally:
        reap_processes_carrying_env("SETUP_MATRIX_TMUX_DIR", str(cell_tmux))
    assert result.returncode == 0, result.stdout + result.stderr
    assert "[hook deep-verify] PASS plain" in result.stdout.splitlines()
    assert _hook_lines(result, "DEEP-VERIFY-FAIL") == []
    assert _hook_lines(result, "DEEP-VERIFY-PARTIAL") == [
        "DEEP-VERIFY-PARTIAL matrix: only plain ran (--cell)",
        "DEEP-VERIFY-PARTIAL container tier not authorized",
    ]
    assert "- Verdict: partial" in _ledger_path(kanban_root).read_text(encoding="utf-8")
    assert _bug_files(kanban_root) == []


@pytest.mark.parametrize(
    ("hook_args", "authorized", "verdict", "matrix_calls"),
    [
        ([], False, "partial", ["--deep-verify"]),
        (["--image", "all"], True, "passed", ["--deep-verify"]),
        (["--no-matrix", "--image", "all"], True, "partial", []),
    ],
    ids=["no-arguments", "image-all", "no-matrix"],
)
def test_the_kanban_hook_with_a_stub_matrix_and_lane_reaches_its_verdict(
    tmp_path: pathlib.Path, hook_args: list, authorized: bool, verdict: str, matrix_calls: list
) -> None:
    kanban_root = _make_kanban_root(tmp_path)
    dev_tree, _ = _make_dev_tree(tmp_path)
    # The dev tree carries the hook it runs: the one in this checkout.
    (dev_tree / "team").symlink_to(_TEAM_DIR, target_is_directory=True)
    _write_hook(kanban_root, _KANBAN_HOOK)
    record = tmp_path / "matrix-calls.log"
    matrix = tmp_path / "stub-matrix.sh"
    matrix.write_text(_STUB_MATRIX.format(record=record), encoding="utf-8")
    lane = tmp_path / "stub-lane.sh"
    lane.write_text(_STUB_LANE, encoding="utf-8")
    engines = [FakeEngine(tmp_path / name, name=name) for name in ("docker", "podman")]
    extra = {
        "PGAI_DEEP_VERIFY_SETUP_MATRIX_CMD": str(matrix),
        "PGAI_DEEP_VERIFY_COLD_LANE_CMD": str(lane),
        **({"PGAI_CONTAINER_TIER": "1"} if authorized else {}),
    }

    result = _run_kanban_hook(
        tmp_path,
        kanban_root,
        dev_tree,
        ["--project", _PROJECT, "--", *hook_args],
        extra_env=extra,
        extra_path_dirs=[engine.bin_dir for engine in engines],
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert (record.read_text(encoding="utf-8").splitlines() if record.exists() else []) == matrix_calls
    assert _hook_lines(result, "DEEP-VERIFY-FAIL") == []
    assert f"- Verdict: {verdict}" in _ledger_path(kanban_root).read_text(encoding="utf-8")
    assert _bug_files(kanban_root) == []
    assert [call for engine in engines for call in engine.calls()] == []
