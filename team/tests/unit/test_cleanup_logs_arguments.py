"""
test_cleanup_logs_arguments.py
==============================
Behavioral unit tests for team/scripts/cleanup/cleanup_logs.sh's command line.

The script prunes small (<1024 bytes), stale (2+ whole days old) ``*.log`` files from
``$KANBAN_ROOT/logs/agents``, then runs the temp purge (``cleanup.sh --temp-only``).
These tests lock its argument contract:

  1. ``--help`` (and ``-h``) prints usage naming every flag, exits 0, and
     deletes nothing.
  2. An unknown flag or a stray positional argument is refused with exit 2
     and the dual-channel error block, and deletes nothing.
  3. ``--dry-run`` lists the file that would be deleted without deleting it.
  4. A no-argument run deletes a stale small log, exactly as it always has,
     and ``DRY_RUN=1`` still previews instead of deleting.
  5. A root with no ``logs/agents`` directory is refused with exit 1 and the
     dual-channel error block, creating nothing; its remedy, run as printed,
     succeeds when the root is the one the script is installed in.
  6. After the prune the run sweeps the temp tree as cleanup.sh does: aged
     listed entries in a registered project's subtree and install-wide go;
     ``--dry-run`` is passed through and lists them, removing nothing;
     ``--help`` and a refused argument leave them and start no purge.
  7. Between the prune and the purge the run bounds the logs
     (pgai_agent_kanban.cleanup.log_rotate) with the kanban.cfg [cleanup]
     values, a PGAI_CLEANUP_* variable winning: an oversize cron log is
     renamed to ``.1`` and the batch logs beyond the newest
     ``batch_log_keep`` go; ``--dry-run`` lists both and changes nothing; a
     failed bound fails the job with the dual-channel error block after the
     purge ran.
  8. With neither root variable set the root comes from env_bootstrap.sh:
     run from an installed root whose shell-env exports it, the prune acts
     on that root; with no root resolvable the run stops with that file's
     error and deletes nothing. HOME is an empty scratch directory.
  9. A completed run ends with one timestamped ``cleanup_logs: result:``
     line counting the files pruned, logs rotated, batch logs deleted and
     temp items purged together ("would clean N" under ``--dry-run``), or
     naming the step that failed; the schedule window's status band shows
     it on the cleanup row.

Every invocation runs against a tmp_path sandbox root with
PGAI_AGENT_KANBAN_ROOT_PATH, KANBAN_ROOT and PGAI_AGENT_KANBAN_TEMP_DIR
repointed and the pre-resolved project exports cleared, so nothing reaches
the live install.
"""

from __future__ import annotations

import os
import pathlib
import re
import subprocess
import time

from pgai_agent_kanban.lib.error_contract import parse_error_contract
from tests.unit.shell_harness import run_bash

_SCRIPT = "scripts/cleanup/cleanup_logs.sh"
_TEAM_DIR = pathlib.Path(__file__).resolve().parents[2]


def _sandbox(tmp_path: pathlib.Path) -> tuple[pathlib.Path, pathlib.Path]:
    """Build a sandbox root holding one stale, small sentinel log file."""
    root = tmp_path / "kanban_root"
    log_dir = root / "logs" / "agents"
    log_dir.mkdir(parents=True)
    (root / "tmp").mkdir()
    sentinel = log_dir / "stale-small.log"
    sentinel.write_text("tiny\n")
    three_days_ago = time.time() - 3 * 86400
    os.utime(sentinel, (three_days_ago, three_days_ago))
    return root, sentinel


def _run(tmp_path: pathlib.Path, root: pathlib.Path, args: str, *, script_path: str = _SCRIPT, **env: str):
    extra = {
        "PGAI_AGENT_KANBAN_ROOT_PATH": str(root),
        "KANBAN_ROOT": str(root),
        "PGAI_AGENT_KANBAN_TEMP_DIR": str(root / "tmp"),
    }
    extra.update(env)
    script = (
        "unset PGAI_TASKS_DIR PGAI_PROJECT_ROOT PGAI_PROJECT_NAME DRY_RUN\n"
        "unset PGAI_CLEANUP_CRON_LOG_MAX_BYTES PGAI_CLEANUP_CRON_LOG_KEEP PGAI_CLEANUP_BATCH_LOG_KEEP\n"
        + "".join(f"export {k}={v!r}\n" for k, v in env.items())
        + f"bash {script_path} {args}"
    )
    return run_bash(tmp_path, script, extra_env=extra)


def _installed_root(tmp_path: pathlib.Path, *, with_log_dir: bool = True) -> pathlib.Path:
    """An install-shaped root outside HOME: the repo's scripts/ and package linked in, a shell-env exporting it."""
    root = tmp_path / "installed_elsewhere"
    (root / "tmp").mkdir(parents=True)
    if with_log_dir:
        (root / "logs" / "agents").mkdir(parents=True)
    (root / "scripts").symlink_to(_TEAM_DIR / "scripts", target_is_directory=True)
    (root / "pgai_agent_kanban").symlink_to(_TEAM_DIR / "pgai_agent_kanban", target_is_directory=True)
    (root / "shell-env").write_text(f'export PGAI_AGENT_KANBAN_ROOT_PATH="{root}"\n', encoding="utf-8")
    return root


_DAY = 86400


def _aged_temp_entries(root: pathlib.Path) -> list[pathlib.Path]:
    """Register project ``alpha`` and make one listed temp entry a day and a minute old in its
    subtree and one install-wide; the purge removes both."""
    (root / "projects" / "alpha" / "tasks").mkdir(parents=True)
    (root / "projects" / "alpha" / "project.cfg").write_text("[project]\nproject_name = alpha\n", encoding="utf-8")
    (root / "projects.cfg").write_text("[project:alpha]\npriority = 1\n", encoding="utf-8")
    entries = [root / "tmp" / "projects" / "alpha" / "pgai_tmp.alpha", root / "tmp" / "cm-release-hook.Ab12Cd"]
    old = time.time() - _DAY - 60
    for entry in entries:
        entry.parent.mkdir(parents=True, exist_ok=True)
        entry.write_text("x\n", encoding="utf-8")
        os.utime(entry, (old, old))
    return entries


def test_help_exits_zero_names_every_flag_and_deletes_nothing(tmp_path: pathlib.Path) -> None:
    root, sentinel = _sandbox(tmp_path)
    entries = _aged_temp_entries(root)
    result = _run(tmp_path, root, "--help")
    assert result.returncode == 0, result.stderr
    for flag in ("--dry-run", "--help"):
        assert flag in result.stdout, f"usage missing {flag!r}:\n{result.stdout}"
    assert "temp purge" in result.stdout, result.stdout
    assert sentinel.exists(), "--help ran the prune and deleted the sentinel log"
    assert all(entry.exists() for entry in entries), "--help ran the temp purge"


def test_short_help_behaves_like_long_help(tmp_path: pathlib.Path) -> None:
    root, sentinel = _sandbox(tmp_path)
    result = _run(tmp_path, root, "-h")
    assert result.returncode == 0, result.stderr
    assert "--dry-run" in result.stdout
    assert sentinel.exists()


def test_unknown_flag_exits_two_and_deletes_nothing(tmp_path: pathlib.Path) -> None:
    root, sentinel = _sandbox(tmp_path)
    entries = _aged_temp_entries(root)
    result = _run(tmp_path, root, "--bogus")
    assert result.returncode == 2, (result.stdout, result.stderr)
    assert "error:   cleanup_logs.unknown_argument" in result.stderr
    assert "--bogus" in result.stderr
    assert sentinel.exists(), "an unknown flag ran the prune and deleted the sentinel log"
    assert all(entry.exists() for entry in entries), "an unknown flag ran the temp purge"
    assert "temp purge" not in result.stdout, result.stdout


def test_stray_positional_exits_two_and_deletes_nothing(tmp_path: pathlib.Path) -> None:
    root, sentinel = _sandbox(tmp_path)
    result = _run(tmp_path, root, "now")
    assert result.returncode == 2, (result.stdout, result.stderr)
    assert sentinel.exists()


def test_dry_run_lists_the_file_without_deleting_it(tmp_path: pathlib.Path) -> None:
    root, sentinel = _sandbox(tmp_path)
    result = _run(tmp_path, root, "--dry-run")
    assert result.returncode == 0, result.stderr
    assert f"would delete: {sentinel}" in result.stdout
    assert sentinel.exists()


def test_dry_run_environment_variable_still_previews(tmp_path: pathlib.Path) -> None:
    root, sentinel = _sandbox(tmp_path)
    result = _run(tmp_path, root, "", DRY_RUN="1")
    assert result.returncode == 0, result.stderr
    assert f"would delete: {sentinel}" in result.stdout
    assert sentinel.exists()


def test_no_argument_run_deletes_the_stale_small_log(tmp_path: pathlib.Path) -> None:
    root, sentinel = _sandbox(tmp_path)
    fresh = sentinel.parent / "fresh-small.log"
    fresh.write_text("tiny\n")
    result = _run(tmp_path, root, "")
    assert result.returncode == 0, result.stderr
    assert not sentinel.exists(), "the no-argument run no longer prunes stale small logs"
    assert fresh.exists(), "a fresh log was pruned; only files older than a day qualify"
    assert "pruned 1 small log files" in result.stdout


_RESULT_LINE = re.compile(r"^\[[^]]+\] cleanup_logs: result: (?P<text>.+)$")


def _result_text(stdout: str) -> str:
    """The text of the run's last line when it is the closing result line, else the line itself."""
    last = stdout.rstrip().splitlines()[-1]
    match = _RESULT_LINE.match(last)
    return match["text"] if match else last


def test_a_completed_run_ends_with_its_result_line_and_the_cleanup_row_shows_it(tmp_path: pathlib.Path) -> None:
    root, _sentinel = _sandbox(tmp_path)
    result = _run(tmp_path, root, "")
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert _result_text(result.stdout) == "cleaned 1", result.stdout
    assert not list((root / "tmp").glob("cleanup-logs-result-tally.*")), "the run's tally is removed at exit"
    again = _run(tmp_path, root, "")
    assert _result_text(again.stdout) == "nothing to do", again.stdout

    # The crontab's logging in place: the job's output is its cron log, and
    # the schedule window's cleanup row reads the run's result from it.
    (root / "logs" / "cron-cleanup-logs.log").write_text(result.stdout, encoding="utf-8")
    crontab = (
        "0 4 * * 0 $KANBAN_ROOT/scripts/cleanup/cleanup.sh >> $KANBAN_ROOT/logs/cron-cleanup.log 2>&1\n"
        "30 4 * * * $KANBAN_ROOT/scripts/cleanup/cleanup_logs.sh >> $KANBAN_ROOT/logs/cron-cleanup-logs.log 2>&1\n"
    )
    installed = subprocess.run(["crontab", "-"], input=crontab, capture_output=True, text=True, timeout=10)
    assert installed.returncode == 0, installed.stderr
    band = subprocess.run(
        ["bash", str(_TEAM_DIR / "scripts" / "dashboard" / "status-band.sh"), "--kanban-root", str(root)],
        capture_output=True,
        text=True,
        timeout=30,
        env={**os.environ, "PGAI_AGENT_KANBAN_ROOT_PATH": str(root), "NO_COLOR": "1", "TERM": "dumb"},
    )
    assert band.returncode == 0, band.stderr
    row = next(line for line in band.stdout.splitlines() if line.startswith("CLEANUP"))
    assert "cleaned 1" in row and "no result yet" not in row, band.stdout


def _root_without_log_dir(home: pathlib.Path, name: str) -> pathlib.Path:
    """Build a sandbox root under *home* that has no logs/agents directory."""
    root = home / name
    (root / "tmp").mkdir(parents=True)
    return root


def test_missing_log_dir_is_refused_dual_channel_and_creates_nothing(tmp_path: pathlib.Path) -> None:
    home = tmp_path / "home"
    root = _root_without_log_dir(home, "elsewhere")
    result = _run(tmp_path, root, "", HOME=str(home))
    assert result.returncode == 1, (result.stdout, result.stderr)
    triple = parse_error_contract(result.stderr)
    assert triple is not None, result.stderr
    assert triple["error"] == "cleanup_logs.log_dir_not_found"
    assert str(root / "logs" / "agents") in triple["message"]
    # The remedy points at the root this script is installed in, here the repo's team/.
    assert f"KANBAN_ROOT={_TEAM_DIR}" in triple["remedy"], triple["remedy"]
    assert triple["remedy"].endswith("cleanup_logs.sh --dry-run"), triple["remedy"]
    assert "<" not in triple["remedy"], f"the remedy carries a placeholder: {triple['remedy']}"
    assert not (root / "logs").exists(), "the refused run created the log directory"


def test_missing_log_dir_remedy_at_the_install_root_runs_as_printed(tmp_path: pathlib.Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    root = _installed_root(tmp_path, with_log_dir=False)
    refused = _run(tmp_path, root, "", script_path=str(root / _SCRIPT), HOME=str(home))
    assert refused.returncode == 1, (refused.stdout, refused.stderr)
    triple = parse_error_contract(refused.stderr)
    assert triple is not None, refused.stderr
    command = triple["remedy"].split("preview the prune: ", 1)[1]
    assert command.startswith("mkdir -p "), triple["remedy"]

    rerun = run_bash(
        tmp_path,
        "unset PGAI_TASKS_DIR PGAI_PROJECT_ROOT PGAI_PROJECT_NAME DRY_RUN\n" + command,
        extra_env={
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(root),
            "KANBAN_ROOT": str(root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(root / "tmp"),
            "HOME": str(home),
        },
    )
    assert rerun.returncode == 0, (command, rerun.stdout, rerun.stderr)
    assert (root / "logs" / "agents").is_dir()
    assert "pruned 0 small log files" in rerun.stdout


def test_the_run_sweeps_the_temp_tree_after_the_prune(tmp_path: pathlib.Path) -> None:
    root, sentinel = _sandbox(tmp_path)
    entries = _aged_temp_entries(root)
    result = _run(tmp_path, root, "")
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert not sentinel.exists(), result.stdout
    assert not any(entry.exists() for entry in entries), result.stdout
    assert result.stdout.index("pruned 1 small log files") < result.stdout.index("temp purge"), result.stdout
    assert "project subtrees swept: alpha; skipped: none; install-wide entries: swept" in result.stdout


def test_dry_run_is_passed_to_the_temp_purge_and_removes_nothing(tmp_path: pathlib.Path) -> None:
    root, sentinel = _sandbox(tmp_path)
    entries = _aged_temp_entries(root)
    before = {str(p): p.stat().st_mtime for p in (root / "tmp").rglob("*")}
    result = _run(tmp_path, root, "--dry-run")
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert "cleanup.sh --temp-only --dry-run" in result.stdout, result.stdout
    for entry in entries:
        assert "[DRY-RUN] temp purge" in result.stdout and f"remove {entry} -- " in result.stdout, result.stdout
        assert entry.exists(), f"--dry-run removed {entry}"
    assert sentinel.exists()
    after = {str(p): p.stat().st_mtime for p in (root / "tmp").rglob("*") if "cleanup-temp-sweep." not in p.name}
    assert after == before, "--dry-run changed the temp tree"
    assert not (root / "logs" / "temp-purge-install-skip.streak").exists(), "a dry run counted the streak"


def test_a_failed_temp_purge_fails_the_job_after_the_prune_ran(tmp_path: pathlib.Path) -> None:
    root, sentinel = _sandbox(tmp_path)
    entries = _aged_temp_entries(root)
    elsewhere = tmp_path / "another_root"
    # A tasks directory outside the root: cleanup.sh refuses to guess, so the purge fails.
    result = _run(tmp_path, root, "", PGAI_TASKS_DIR=str(elsewhere / "tasks"))
    assert result.returncode == 1, (result.stdout, result.stderr)
    assert not sentinel.exists(), "the log prune did not run before the purge"
    assert "cleanup.tasks_dir_export_mismatch" in result.stderr, result.stderr
    assert _result_text(result.stdout) == "temp purge failed", result.stdout
    triple = parse_error_contract(result.stderr.split("cleanup.tasks_dir_export_mismatch", 1)[1])
    assert triple is not None and triple["error"] == "cleanup_logs.temp_purge_failed", result.stderr
    assert triple["remedy"].endswith("cleanup.sh --temp-only --dry-run"), triple["remedy"]
    assert all(entry.exists() for entry in entries), "a refused purge removed a temp entry"
    assert not elsewhere.exists()


def _log_bounds_tree(root: pathlib.Path) -> tuple[pathlib.Path, list[pathlib.Path]]:
    """An over-size cron log (300 bytes) and three fresh batch logs, the first the oldest."""
    cron_log = root / "logs" / "cron-pm.log"
    cron_log.write_text("x" * 300, encoding="utf-8")
    batch = []
    now = time.time()
    for index in range(3):
        path = root / "logs" / "agents" / f"coder-batch-{index}.log"
        path.touch()
        os.utime(path, (now - 300 + index, now - 300 + index))
        batch.append(path)
    return cron_log, batch


def test_the_run_bounds_the_logs_with_the_cfg_values_between_prune_and_purge(tmp_path: pathlib.Path) -> None:
    root, sentinel = _sandbox(tmp_path)
    cron_log, batch = _log_bounds_tree(root)
    (root / "kanban.cfg").write_text("[cleanup]\ncron_log_max_bytes = 100\nbatch_log_keep = 2\n", encoding="utf-8")
    result = _run(tmp_path, root, "")
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert not cron_log.exists() and (root / "logs" / "cron-pm.log.1").read_text(encoding="utf-8") == "x" * 300
    assert [p.exists() for p in batch] == [False, True, True], result.stdout
    out = result.stdout
    assert (
        out.index("pruned 1 small log files") < out.index("log_rotate: cron logs: rotated 1") < out.index("temp purge")
    ), out
    assert _result_text(out) == "cleaned 3", out


def test_an_environment_value_wins_over_the_cfg_for_the_log_bounds(tmp_path: pathlib.Path) -> None:
    root, _ = _sandbox(tmp_path)
    cron_log, batch = _log_bounds_tree(root)
    (root / "kanban.cfg").write_text("[cleanup]\ncron_log_max_bytes = 100\nbatch_log_keep = 1\n", encoding="utf-8")
    result = _run(tmp_path, root, "", PGAI_CLEANUP_CRON_LOG_MAX_BYTES="1000", PGAI_CLEANUP_BATCH_LOG_KEEP="0")
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert cron_log.exists(), "the cfg limit was used over the environment's"
    assert all(p.exists() for p in batch), "the cfg cap was used over the environment's"


def test_dry_run_lists_the_log_bounds_and_changes_nothing(tmp_path: pathlib.Path) -> None:
    root, sentinel = _sandbox(tmp_path)
    cron_log, batch = _log_bounds_tree(root)
    result = _run(tmp_path, root, "--dry-run", PGAI_CLEANUP_CRON_LOG_MAX_BYTES="100", PGAI_CLEANUP_BATCH_LOG_KEEP="2")
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert f"[DRY-RUN] would rename {cron_log} -> {cron_log}.1" in result.stdout, result.stdout
    assert f"[DRY-RUN] would delete {batch[0]}" in result.stdout, result.stdout
    assert cron_log.exists() and not (root / "logs" / "cron-pm.log.1").exists()
    assert all(p.exists() for p in batch) and sentinel.exists()
    # The preview prune leaves the stale log in place, so the batch-log cap previews it too.
    assert _result_text(result.stdout) == "would clean 4", result.stdout


def test_a_failed_log_bound_fails_the_job_after_the_temp_purge_ran(tmp_path: pathlib.Path) -> None:
    root, _ = _sandbox(tmp_path)
    entries = _aged_temp_entries(root)
    cron_log, _ = _log_bounds_tree(root)
    # A directory in the only copy's place cannot be unlinked, so the rotation fails.
    (root / "logs" / "cron-pm.log.1" / "inside").mkdir(parents=True)
    result = _run(tmp_path, root, "", PGAI_CLEANUP_CRON_LOG_MAX_BYTES="100", PGAI_CLEANUP_CRON_LOG_KEEP="1")
    assert result.returncode == 1, (result.stdout, result.stderr)
    assert "could not delete" in result.stdout, result.stdout
    assert _result_text(result.stdout) == "log bounds failed", result.stdout
    assert not any(entry.exists() for entry in entries), "the temp purge did not run after the failed bound"
    triple = parse_error_contract(result.stderr)
    assert triple is not None and triple["error"] == "cleanup_logs.log_bounds_failed", result.stderr
    assert triple["remedy"].endswith("cleanup_logs.sh --dry-run"), triple["remedy"]
    assert cron_log.exists()


def test_with_no_root_set_the_prune_acts_on_the_installed_root_it_was_run_from(tmp_path: pathlib.Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    root = _installed_root(tmp_path)
    stale = root / "logs" / "agents" / "stale-small.log"
    stale.write_text("tiny\n")
    three_days_ago = time.time() - 3 * 86400
    os.utime(stale, (three_days_ago, three_days_ago))
    result = run_bash(
        tmp_path,
        "unset KANBAN_ROOT PGAI_AGENT_KANBAN_ROOT_PATH PGAI_TASKS_DIR PGAI_PROJECT_ROOT PGAI_PROJECT_NAME DRY_RUN\n"
        f"bash {root / _SCRIPT} --dry-run",
        extra_env={"HOME": str(home), "PGAI_AGENT_KANBAN_TEMP_DIR": str(root / "tmp")},
        cwd=tmp_path,
    )
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert f"would delete: {stale}" in result.stdout, result.stdout
    assert f"from {root}/logs/agents" in result.stdout, result.stdout
    assert stale.exists()
    assert list(home.iterdir()) == [], "the run wrote under HOME"


def test_with_no_root_resolvable_the_run_stops_with_the_bootstrap_error_and_deletes_nothing(
    tmp_path: pathlib.Path,
) -> None:
    home = tmp_path / "home"
    decoy = home / "pgai_agent_kanban" / "logs" / "agents"
    decoy.mkdir(parents=True)
    sentinel = decoy / "stale-small.log"
    sentinel.write_text("tiny\n")
    three_days_ago = time.time() - 3 * 86400
    os.utime(sentinel, (three_days_ago, three_days_ago))
    result = run_bash(
        tmp_path,
        "unset KANBAN_ROOT PGAI_AGENT_KANBAN_ROOT_PATH PGAI_TASKS_DIR PGAI_PROJECT_ROOT PGAI_PROJECT_NAME DRY_RUN\n"
        f"bash {_SCRIPT}",
        extra_env={"HOME": str(home), "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp")},
    )
    assert result.returncode == 1, (result.stdout, result.stderr)
    assert "PGAI_AGENT_KANBAN_ROOT_PATH not set — shell-env missing or broken at" in result.stderr, result.stderr
    assert sentinel.exists(), "the run fell back to $HOME/pgai_agent_kanban"
    assert "pruned" not in result.stdout, result.stdout
