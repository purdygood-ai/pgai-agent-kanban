"""
test_deep_verify_scheduled_dispatch.py
========================================
End-to-end integration tests for team/scripts/deep-verify.sh --scheduled --
the DEEP-VERIFY tier's weekly, off-hours dispatch mode.

These tests invoke the real script via subprocess against a temporary
kanban root (PGAI_AGENT_KANBAN_ROOT_PATH redirected to tmp_path). Every
fixture project has a kanban-side deep-verify hook that passes, so a due
run writes a passed record, and names its own empty dev tree under
tmp_path, so no run reads the checkout's in-repo hook; no test builds an
image or starts a container engine. The clock is injected via PGAI_DEEP_VERIFY_NOW (also documented in the
script's own header) rather than depending on the wall-clock date of the
test run.

Coverage:
  - A fixture project configured deep_verify = weekly whose ledger records
    a run eight days ago: the scheduled invocation runs the hook and
    writes a new record.
  - The same fixture with a record from two days ago: the scheduled
    invocation exits 0, runs no hook, writes no new record, and logs
    one line naming the project and when it is next due.
  - A fixture project configured deep_verify = off never runs the hook on
    the scheduled path regardless of ledger age, and a fixture with an
    unrecognized value refuses dual-channel and runs nothing.
  - A fixture project that has never been deep-verified is treated as due
    on its first scheduled invocation.
  - A record stamped when last week's run ended (after the scheduled
    minute) is due at the same minute a week on: age counts in slots.
  - A ledger whose latest record is malformed prints one line naming the
    ledger as unreadable with the reason and is read as never verified:
    the hook runs inside the window and its record becomes the latest;
    outside the window nothing runs; deep_verify = off prints only the
    skipped line.
  - --scheduled with no --project fans out over every active registered
    project from a single invocation.
  - A project with no hook is skipped with one line before its due-check
    and writes nothing; the fan-out still runs the others.
  - A due run passes the hook [hooks] deep_verify_scheduled_args, split as
    shell words, ahead of the words after --; a value that is not shell
    words refuses dual-channel; a run that is not due never reads it.

Test names describe behaviour under test, never bug/task IDs (team/roles/TESTER.md,
Test Authoring Guidelines, anti-pattern 6).
"""

from __future__ import annotations

import os
import pathlib
import subprocess


from tests.fixtures.scrubbed_subprocess_env import scrub_agent_scoped_env

# ---------------------------------------------------------------------------
# Path resolution -- anchored to this file's own location.
# test file:  team/tests/integration/test_deep_verify_scheduled_dispatch.py
# team/:      .../team
# ---------------------------------------------------------------------------
_TEAM_DIR = pathlib.Path(__file__).parent.parent.parent
_SCRIPTS_DIR = _TEAM_DIR / "scripts"
_DEEP_VERIFY_SCRIPT = _SCRIPTS_DIR / "deep-verify.sh"

_HOOK_PASS = "#!/usr/bin/env bash\nexit 0\n"

# A fixed "now" that always falls inside the shipped default off-hours
# window (03:00-03:59 UTC) -- every test below injects this (or an offset
# of it) so no assertion depends on the wall-clock date the suite runs on.
_NOW_IN_WINDOW = "2026-09-10T03:15:00+00:00"


# ---------------------------------------------------------------------------
# Fixture helpers
# ---------------------------------------------------------------------------


def _make_kanban_root(tmp_path: pathlib.Path, *, projects: dict) -> pathlib.Path:
    """projects: {name: {"deep_verify": "weekly"|"off"|None|<raw>, "priority": int,
    "ledger_last_run": iso, "ledger_verdict": word (default built), "hook": text|None (None: no hook),
    "scheduled_args": raw}}

    Each project's project.cfg names an empty dev tree under *tmp_path*, which holds
    no in-repo hook, so hook resolution never reaches the checkout this script ships from."""
    root = tmp_path / "kanban_root"
    (root / "projects").mkdir(parents=True, exist_ok=True)

    cfg_lines = []
    for name, opts in projects.items():
        proj_dir = root / "projects" / name
        proj_dir.mkdir(parents=True, exist_ok=True)
        dev_tree = tmp_path / "dev_trees" / name
        dev_tree.mkdir(parents=True, exist_ok=True)
        hook_text = opts.get("hook", _HOOK_PASS)
        if hook_text is not None:
            hook = proj_dir / "hooks" / "deep-verify.sh"
            hook.parent.mkdir(parents=True, exist_ok=True)
            hook.write_text(hook_text, encoding="utf-8")
            hook.chmod(0o755)
        cfg_lines.append(f"[project:{name}]")
        cfg_lines.append(f"priority = {opts.get('priority', 1)}")
        cfg_lines.append("")

        deep_verify = opts.get("deep_verify")
        scheduled_args = opts.get("scheduled_args")
        project_cfg = f"[project]\nproject_name = {name}\ndev_tree_path = {dev_tree}\n"
        if deep_verify is not None:
            project_cfg += f"\n[release]\ndeep_verify = {deep_verify}\n"
        if scheduled_args is not None:
            project_cfg += f"\n[hooks]\ndeep_verify_scheduled_args = {scheduled_args}\n"
        (proj_dir / "project.cfg").write_text(project_cfg, encoding="utf-8")

        ledger_last_run = opts.get("ledger_last_run")
        if ledger_last_run is not None:
            (proj_dir / "deep-verify-ledger.md").write_text(
                f"# Deep-Verify Ledger — {name}\n\n"
                f"## Deep-Verify Run: {ledger_last_run} — {name} — v1.0.0\n"
                "- Commit: abc1234\n"
                f"- Verdict: {opts.get('ledger_verdict', 'built')}\n"
                "- Detail: docker/claude-code: built\n",
                encoding="utf-8",
            )

    (root / "projects.cfg").write_text("\n".join(cfg_lines), encoding="utf-8")
    return root


def _run_scheduled(
    kanban_root: pathlib.Path,
    *,
    project: str | None = None,
    now: str = _NOW_IN_WINDOW,
    hook_args: list | None = None,
) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    env["PGAI_AGENT_KANBAN_ROOT_PATH"] = str(kanban_root)
    scrub_agent_scoped_env(env)
    env["PGAI_DEEP_VERIFY_NOW"] = now
    env.pop("PGAI_PROJECT_NAME", None)
    # The commit under test is each project's own dev_tree_path, never one
    # inherited from the caller's environment.
    env.pop("PGAI_DEV_TREE_PATH", None)

    args = ["bash", str(_DEEP_VERIFY_SCRIPT), "--scheduled"]
    if project is not None:
        args += ["--project", project]
    if hook_args is not None:
        args += ["--", *hook_args]

    return subprocess.run(args, capture_output=True, text=True, env=env, timeout=60)


def _ledger_path(kanban_root: pathlib.Path, project: str) -> pathlib.Path:
    return kanban_root / "projects" / project / "deep-verify-ledger.md"


def _record_count(kanban_root: pathlib.Path, project: str) -> int:
    ledger = _ledger_path(kanban_root, project)
    if not ledger.exists():
        return 0
    return ledger.read_text(encoding="utf-8").count("## Deep-Verify Run:")


# ---------------------------------------------------------------------------
# Due: ledger record eight days old
# ---------------------------------------------------------------------------


def test_ledger_eight_days_old_is_due_and_writes_a_new_record(
    tmp_path: pathlib.Path,
) -> None:
    root = _make_kanban_root(
        tmp_path,
        projects={
            "demo": {
                "deep_verify": "weekly",
                "ledger_last_run": "2026-09-02T03:15:00+00:00",  # 8 days before _NOW_IN_WINDOW
            }
        },
    )

    assert _record_count(root, "demo") == 1
    result = _run_scheduled(root, project="demo")

    assert result.returncode == 0, result.stderr
    assert "running now" in result.stdout
    assert _record_count(root, "demo") == 2
    ledger_text = _ledger_path(root, "demo").read_text(encoding="utf-8")
    assert "- Verdict: passed" in ledger_text


# ---------------------------------------------------------------------------
# Not due: ledger record two days old
# ---------------------------------------------------------------------------


def test_ledger_two_days_old_is_not_due_and_costs_nothing(
    tmp_path: pathlib.Path,
) -> None:
    root = _make_kanban_root(
        tmp_path,
        projects={
            "demo": {
                "deep_verify": "weekly",
                "ledger_last_run": "2026-09-08T03:15:00+00:00",  # 2 days before _NOW_IN_WINDOW
            }
        },
    )

    result = _run_scheduled(root, project="demo")

    assert result.returncode == 0, result.stderr
    assert _record_count(root, "demo") == 1  # unchanged -- no new record
    # Exactly one narration line naming the project and when it next comes due.
    narration_lines = [line for line in result.stdout.splitlines() if line.strip()]
    assert len(narration_lines) == 1
    assert "demo" in narration_lines[0]
    assert "next due" in narration_lines[0]


def test_a_record_stamped_after_last_weeks_scheduled_minute_is_due_a_week_on(tmp_path: pathlib.Path) -> None:
    # The run started at 03:15 and its record was stamped when it ended, at
    # 03:40: a week on, the 03:15 check of the next slot runs it again.
    root = _make_kanban_root(
        tmp_path, projects={"demo": {"deep_verify": "weekly", "ledger_last_run": "2026-09-03T03:40:00+00:00"}}
    )

    result = _run_scheduled(root, project="demo")

    assert result.returncode == 0, result.stderr
    assert "running now" in result.stdout
    assert _record_count(root, "demo") == 2


# ---------------------------------------------------------------------------
# A malformed latest record: read as never deep-verified, said once
# ---------------------------------------------------------------------------


def _malformed_ledger_root(tmp_path: pathlib.Path, deep_verify: str = "weekly") -> pathlib.Path:
    return _make_kanban_root(
        tmp_path,
        projects={
            "demo": {
                "deep_verify": deep_verify,
                "ledger_last_run": "2026-08-27T03:15:00+00:00",
                "ledger_verdict": "pased",
            }
        },
    )


def _unreadable_lines(result: subprocess.CompletedProcess) -> list[str]:
    return [line for line in result.stdout.splitlines() if "unreadable" in line]


def test_a_malformed_ledger_inside_the_window_is_read_as_never_verified_and_runs_the_hook(
    tmp_path: pathlib.Path,
) -> None:
    root = _malformed_ledger_root(tmp_path)

    result = _run_scheduled(root, project="demo")

    assert result.returncode == 0, result.stderr
    (line,) = _unreadable_lines(result)
    assert f"project=demo ledger {_ledger_path(root, 'demo')} unreadable (" in line
    assert "Verdict='pased'" in line
    assert line.endswith("treating the project as never deep-verified")
    assert _record_count(root, "demo") == 2
    text = _ledger_path(root, "demo").read_text(encoding="utf-8")
    # The malformed block stays untouched; the new record follows it.
    assert text.index("- Verdict: pased") < text.index("- Verdict: passed")

    # The appended record is now the latest: the next check reads it and is not due.
    again = _run_scheduled(root, project="demo", now="2026-09-10T03:20:00+00:00")
    assert again.returncode == 0, again.stderr
    assert not _unreadable_lines(again)
    assert "scheduled run not due" in again.stdout and "next due" in again.stdout
    assert _record_count(root, "demo") == 2


def test_a_malformed_ledger_outside_the_window_says_so_and_runs_nothing(tmp_path: pathlib.Path) -> None:
    root = _malformed_ledger_root(tmp_path)

    result = _run_scheduled(root, project="demo", now="2026-09-10T12:00:00+00:00")

    assert result.returncode == 0, result.stderr
    assert len(_unreadable_lines(result)) == 1
    assert "outside off-hours window" in result.stdout
    assert _record_count(root, "demo") == 1


def test_a_malformed_ledger_with_deep_verify_off_prints_only_the_skipped_line(tmp_path: pathlib.Path) -> None:
    root = _malformed_ledger_root(tmp_path, deep_verify="off")

    result = _run_scheduled(root, project="demo")

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "deep-verify: project=demo scheduled run skipped (deep_verify=off)"
    assert _record_count(root, "demo") == 1


# ---------------------------------------------------------------------------
# Never run before: due on first scheduled invocation
# ---------------------------------------------------------------------------


def test_never_verified_project_is_due_on_first_scheduled_invocation(
    tmp_path: pathlib.Path,
) -> None:
    root = _make_kanban_root(tmp_path, projects={"demo": {"deep_verify": "weekly"}})

    assert not _ledger_path(root, "demo").exists()
    result = _run_scheduled(root, project="demo")

    assert result.returncode == 0, result.stderr
    assert "never deep-verified before" in result.stdout
    assert _record_count(root, "demo") == 1


# ---------------------------------------------------------------------------
# Legacy boolean aliases: 'true' reaches the due-evaluation path exactly
# like 'weekly', 'false' skips exactly like 'off' -- no
# deep_verify.invalid_schedule_mode refusal for either.
# ---------------------------------------------------------------------------


def test_true_alias_reaches_due_evaluation_like_weekly(tmp_path: pathlib.Path) -> None:
    root = _make_kanban_root(tmp_path, projects={"demo": {"deep_verify": "true"}})

    assert not _ledger_path(root, "demo").exists()
    result = _run_scheduled(root, project="demo")

    assert result.returncode == 0, result.stderr
    assert "deep_verify.invalid_schedule_mode" not in result.stderr
    assert "never deep-verified before" in result.stdout
    assert _record_count(root, "demo") == 1


def test_false_alias_skips_the_run_like_off(tmp_path: pathlib.Path) -> None:
    root = _make_kanban_root(
        tmp_path,
        projects={
            "demo": {
                "deep_verify": "false",
                "ledger_last_run": "2020-01-01T00:00:00+00:00",  # ancient
            }
        },
    )

    result = _run_scheduled(root, project="demo")

    assert result.returncode == 0, result.stderr
    assert "deep_verify.invalid_schedule_mode" not in result.stderr
    assert "deep_verify=off" in result.stdout
    assert _record_count(root, "demo") == 1  # unchanged


# ---------------------------------------------------------------------------
# deep_verify = off: never runs regardless of ledger age
# ---------------------------------------------------------------------------


def test_off_mode_never_runs_regardless_of_stale_ledger(tmp_path: pathlib.Path) -> None:
    root = _make_kanban_root(
        tmp_path,
        projects={
            "demo": {
                "deep_verify": "off",
                "ledger_last_run": "2020-01-01T00:00:00+00:00",  # ancient
            }
        },
    )

    result = _run_scheduled(root, project="demo")

    assert result.returncode == 0, result.stderr
    assert "deep_verify=off" in result.stdout
    assert _record_count(root, "demo") == 1  # unchanged


# ---------------------------------------------------------------------------
# Unrecognized deep_verify value: dual-channel refusal, runs nothing
# ---------------------------------------------------------------------------


def test_unrecognized_deep_verify_value_refuses_dual_channel_and_runs_nothing(
    tmp_path: pathlib.Path,
) -> None:
    root = _make_kanban_root(
        tmp_path,
        projects={
            "demo": {
                "deep_verify": "sometimes",
                "ledger_last_run": "2020-01-01T00:00:00+00:00",
            }
        },
    )

    result = _run_scheduled(root, project="demo")

    assert result.returncode == 1
    assert "error:" in result.stderr
    assert "message:" in result.stderr
    assert "remedy:" in result.stderr
    assert "sometimes" in result.stderr
    assert _record_count(root, "demo") == 1  # unchanged -- no new record written


# ---------------------------------------------------------------------------
# Fan-out: --scheduled with no --project covers every active project
# ---------------------------------------------------------------------------


def test_fanout_with_no_project_evaluates_every_active_project(
    tmp_path: pathlib.Path,
) -> None:
    root = _make_kanban_root(
        tmp_path,
        projects={
            "alpha": {"deep_verify": "weekly"},  # never run -> due
            "beta": {"deep_verify": "off", "ledger_last_run": "2020-01-01T00:00:00+00:00"},
        },
    )

    result = _run_scheduled(root, project=None)

    assert result.returncode == 0, result.stderr
    assert _record_count(root, "alpha") == 1  # never run before -> ran, one new record
    assert _record_count(root, "beta") == 1  # pre-seeded record, off -> unchanged (no new record)
    assert "alpha" in result.stdout
    assert "beta" in result.stdout


def test_fanout_continues_past_one_projects_invalid_config(
    tmp_path: pathlib.Path,
) -> None:
    """A bad config in one project must not hide the fan-out's other projects --
    exit code reflects the failure, but every project is still evaluated."""
    root = _make_kanban_root(
        tmp_path,
        projects={
            "good": {"deep_verify": "weekly"},  # never run -> due
            "bad": {"deep_verify": "not-a-real-mode"},
        },
    )

    result = _run_scheduled(root, project=None)

    assert result.returncode == 1  # non-zero: at least one project failed
    assert _record_count(root, "good") == 1  # still ran despite bad's refusal


# ---------------------------------------------------------------------------
# No hook: skipped with one line before the due-check, at no cost
# ---------------------------------------------------------------------------


def test_project_with_no_hook_is_skipped_with_one_line_and_writes_nothing(tmp_path: pathlib.Path) -> None:
    root = _make_kanban_root(tmp_path, projects={"demo": {"deep_verify": "weekly", "hook": None}})

    result = _run_scheduled(root, project="demo")

    assert result.returncode == 0, result.stderr
    assert [line for line in result.stdout.splitlines() if line.strip()] == ["deep-verify hook: none configured"]
    assert not _ledger_path(root, "demo").exists()
    assert not (root / "projects" / "demo" / "logs").exists()


def test_fanout_skips_the_hookless_project_and_runs_the_other(tmp_path: pathlib.Path) -> None:
    root = _make_kanban_root(
        tmp_path,
        projects={"hookless": {"deep_verify": "weekly", "hook": None}, "hooked": {"deep_verify": "weekly"}},
    )

    result = _run_scheduled(root, project=None)

    assert result.returncode == 0, result.stderr
    assert "deep-verify hook: none configured" in result.stdout
    assert _record_count(root, "hookless") == 0
    assert _record_count(root, "hooked") == 1


# ---------------------------------------------------------------------------
# [hooks] deep_verify_scheduled_args: the words a due scheduled run passes
# ---------------------------------------------------------------------------

_ARGV_HOOK = "#!/usr/bin/env bash\nprintf '%s\\n' \"$@\" > '{capture}'\n"


def test_due_scheduled_run_passes_the_configured_scheduled_args_as_shell_words(tmp_path: pathlib.Path) -> None:
    capture = tmp_path / "hook-argv.txt"
    root = _make_kanban_root(
        tmp_path,
        projects={
            "demo": {
                "deep_verify": "weekly",
                "hook": _ARGV_HOOK.format(capture=capture),
                "scheduled_args": "--image all 'two words'",
            }
        },
    )

    result = _run_scheduled(root, project="demo", hook_args=["extra"])

    assert result.returncode == 0, result.stdout + result.stderr
    assert capture.read_text(encoding="utf-8").splitlines() == ["--image", "all", "two words", "extra"]
    assert '- Hook Arguments: ["--image", "all", "two words", "extra"]' in _ledger_path(root, "demo").read_text(
        encoding="utf-8"
    )


def test_due_scheduled_run_with_no_scheduled_args_passes_the_hook_nothing(tmp_path: pathlib.Path) -> None:
    capture = tmp_path / "hook-argv.txt"
    root = _make_kanban_root(
        tmp_path, projects={"demo": {"deep_verify": "weekly", "hook": _ARGV_HOOK.format(capture=capture)}}
    )

    result = _run_scheduled(root, project="demo")

    assert result.returncode == 0, result.stdout + result.stderr
    assert capture.read_text(encoding="utf-8") == "\n"  # printf with no arguments prints one empty line


def test_not_due_scheduled_run_never_reaches_the_hook_or_its_scheduled_args(tmp_path: pathlib.Path) -> None:
    capture = tmp_path / "hook-argv.txt"
    root = _make_kanban_root(
        tmp_path,
        projects={
            "demo": {
                "deep_verify": "weekly",
                "ledger_last_run": "2026-09-08T03:15:00+00:00",  # 2 days before _NOW_IN_WINDOW
                "hook": _ARGV_HOOK.format(capture=capture),
                "scheduled_args": "--image 'unclosed",
            }
        },
    )

    result = _run_scheduled(root, project="demo")

    assert result.returncode == 0, result.stdout + result.stderr
    assert len([line for line in result.stdout.splitlines() if line.strip()]) == 1
    assert not capture.exists()


def test_scheduled_args_that_are_not_shell_words_refuse_dual_channel_and_run_nothing(tmp_path: pathlib.Path) -> None:
    capture = tmp_path / "hook-argv.txt"
    root = _make_kanban_root(
        tmp_path,
        projects={
            "demo": {
                "deep_verify": "weekly",
                "hook": _ARGV_HOOK.format(capture=capture),
                "scheduled_args": "--image 'unclosed",
            }
        },
    )

    result = _run_scheduled(root, project="demo")

    assert result.returncode == 1
    assert "error:   deep_verify.scheduled_args_unreadable" in result.stderr
    assert "message:" in result.stderr and "remedy:" in result.stderr
    assert not capture.exists()
    assert not _ledger_path(root, "demo").exists()
