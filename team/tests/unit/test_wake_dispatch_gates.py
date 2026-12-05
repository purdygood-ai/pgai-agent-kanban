"""
test_wake_dispatch_gates.py
===========================
The checks a wake chain makes before a dispatch
(team/scripts/lib/wake_dispatch_gates.sh), sourced on their own against a
throwaway kanban root:

  - wd_model_preflight_or_refuse: a failing provider preflight logs the
    "model-preflight FAILED" line, refuses dual-channel with the key
    wake.model_preflight_failed -- message and remedy naming the model and
    its [models.<provider>] <role> key in kanban.cfg -- and keeps exactly
    one open operator-inbox entry across repeated failures, asking whether
    to change the model; a failure the provider reports as its CLI unable
    to run is refused and kept in the inbox the same way, but names
    installing or logging in to the CLI (the provider's own remedy when it
    gives one) and never the model; a failure the provider reports as a
    usage or rate limit writes neither; a failure the real claude provider
    reports as its CLI being too old for the model names `claude update`
    and never the model or kanban.cfg; a passing preflight writes nothing
    and returns 0.
  - wd_chain_budget_spent: a spent batch budget and a spent project budget
    each stop with STOP_REASON naming the budget; with time left in both it
    reports no stop.

The provider is a shell function stand-in, except in the CLI-too-old case,
which sources the real provider_claude.sh against a stub `claude` on PATH;
no real provider CLI runs.
"""

from __future__ import annotations

import pathlib
import time

import pytest

from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import run_bash

_TEAM_DIR = pathlib.Path(__file__).resolve().parents[2]
_LIB = _TEAM_DIR / "scripts" / "lib"
_PROJECT = "gate-probe"


def _root(tmp_path: pathlib.Path) -> pathlib.Path:
    root = tmp_path / "kanban"
    (root / "projects" / _PROJECT / "tasks" / "queues").mkdir(parents=True)
    (root / "locks").mkdir()
    (root / "projects.cfg").write_text(f"[project:{_PROJECT}]\nenabled=true\n", encoding="utf-8")
    (root / "projects" / _PROJECT / "project.cfg").write_text("[project]\nworkflow_type = document\n", encoding="utf-8")
    (root / "kanban.cfg").write_text("[providers]\nactive = codex\n", encoding="utf-8")
    return root


def _run(
    tmp_path: pathlib.Path, root: pathlib.Path, body: str, path_dirs: tuple[pathlib.Path, ...] = (), **extra: str
):
    script = (
        "set -euo pipefail\n"
        f"source {str(_LIB / 'project_paths.sh')!r}\n"
        f"source {str(_LIB / 'pp_run_ops.sh')!r}\n"
        f"source {str(_LIB / 'wake_task_budget.sh')!r}\n"
        f"source {str(_LIB / 'wake_dispatch_gates.sh')!r}\n"
        'log() { echo "LOG: $*"; }\n'
        "AGENT=coder PROVIDER_NAME=codex\n"
        # The provider stand-in: exit T_PREFLIGHT_EXIT, setting the failure kind.
        "provider_model_preflight() {\n"
        '  echo "PREFLIGHT model=${1:-}"\n'
        '  [[ "${T_PREFLIGHT_EXIT:-0}" == 0 ]] && return 0\n'
        '  PROVIDER_PREFLIGHT_FAILURE="${T_PREFLIGHT_KIND:-rejected}"\n'
        '  PROVIDER_PREFLIGHT_REMEDY="${T_PREFLIGHT_REMEDY:-}"\n'
        '  return "$T_PREFLIGHT_EXIT"\n'
        "}\n" + body
    )
    env = build_scrubbed_env(
        home_dir=tmp_path,
        extra_path_dirs=path_dirs,
        extra_env={
            "KANBAN_ROOT": str(root),
            "TEAM_ROOT": str(root),
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "scratch"),
            **extra,
        },
    )
    for name in ("PGAI_TASKS_DIR", "PGAI_PROJECT_ROOT", "PGAI_PROJECT_NAME"):
        env.pop(name, None)
    return run_bash(tmp_path, script, base_env=env, timeout=60)


def _inbox_entries(root: pathlib.Path) -> int:
    inbox = root / "projects" / _PROJECT / "operator-inbox.md"
    return inbox.read_text(encoding="utf-8").count("## INBOX-") if inbox.exists() else 0


_TWO_FAILURES = f"""
for _ in 1 2; do
  if wd_model_preflight_or_refuse {_PROJECT} "$T_MODEL"; then echo RC=0; else echo RC=1; fi
done
"""


# ---------------------------------------------------------------------------
# wd_model_preflight_or_refuse
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("model", ["gpt-nope", ""], ids=["configured-model", "provider-default"])
def test_a_failed_preflight_is_refused_dual_channel_with_one_inbox_entry(tmp_path: pathlib.Path, model: str) -> None:
    root = _root(tmp_path)
    cfg = root / "kanban.cfg"

    result = _run(tmp_path, root, _TWO_FAILURES, T_PREFLIGHT_EXIT="1", T_MODEL=model)
    out = result.stdout + result.stderr

    assert result.returncode == 0, out
    assert result.stdout.count("RC=1") == 2, out
    assert (
        result.stdout.count(
            f"LOG: project {_PROJECT}: model-preflight FAILED — skipping task processing for this wake "
            "(tasks remain queued; fix model config and retry)"
        )
        == 2
    ), out
    assert result.stderr.count("error:   wake.model_preflight_failed") == 2, out
    message = next(line for line in result.stderr.splitlines() if line.startswith("message:"))
    remedy = next(line for line in result.stderr.splitlines() if line.startswith("remedy:"))
    assert "[models.codex] coder" in message and str(cfg) in message, message
    assert str(cfg) in remedy and "[models.codex] coder" in remedy, remedy
    assert "<" not in remedy.partition("#")[0], f"the command part of the remedy carries a placeholder: {remedy}"
    if model:
        assert f"model '{model}'" in message and model in remedy, message + "\n" + remedy
        assert "PGAI_CODER_MODEL" in remedy, remedy
    else:
        assert "the codex CLI's own default model" in message, message
    assert _inbox_entries(root) == 1, (root / "projects" / _PROJECT / "operator-inbox.md").read_text(encoding="utf-8")
    entry = (root / "projects" / _PROJECT / "operator-inbox.md").read_text(encoding="utf-8")
    assert "Change the model?" in entry and "[models.codex] coder" in entry, entry
    assert result.stdout.count("operator inbox entry INBOX-0001 is open for the failed model preflight") == 2, out


@pytest.mark.parametrize(
    ("provider_remedy", "remedy_text"),
    [
        ("codex login  # install first when missing", "codex login  # install first when missing"),
        ("", "command -v codex  # prints nothing: install the codex CLI; prints a path: log in"),
    ],
    ids=["provider-remedy", "generic-remedy"],
)
def test_a_cli_that_cannot_run_is_refused_naming_install_and_login_not_the_model(
    tmp_path: pathlib.Path, provider_remedy: str, remedy_text: str
) -> None:
    root = _root(tmp_path)
    inbox = root / "projects" / _PROJECT / "operator-inbox.md"

    result = _run(
        tmp_path,
        root,
        _TWO_FAILURES,
        T_PREFLIGHT_EXIT="1",
        T_PREFLIGHT_KIND="cli",
        T_PREFLIGHT_REMEDY=provider_remedy,
        T_MODEL="gpt-fine",
        PROVIDER_CLI="codex",
    )
    out = result.stdout + result.stderr

    assert result.returncode == 0, out
    assert result.stdout.count("RC=1") == 2, out
    assert (
        result.stdout.count(
            f"LOG: project {_PROJECT}: model-preflight FAILED — skipping task processing for this wake "
            "(tasks remain queued; install or log in to the codex CLI and retry)"
        )
        == 2
    ), out
    assert "fix model config" not in out, out
    assert result.stderr.count("error:   wake.model_preflight_failed") == 2, out
    message = next(line for line in result.stderr.splitlines() if line.startswith("message:"))
    assert "the codex CLI could not run" in message and "the model is not the cause" in message, message
    remedy = next(line for line in result.stderr.splitlines() if line.startswith("remedy:"))
    assert remedy.removeprefix("remedy:").strip().startswith(remedy_text), remedy
    assert "kanban.cfg" not in remedy, remedy
    assert _inbox_entries(root) == 1, inbox.read_text(encoding="utf-8")
    entry = inbox.read_text(encoding="utf-8")
    assert "Install it or log in?" in entry and remedy_text in entry, entry
    assert "Change the model" not in entry and "kanban.cfg" not in entry, entry


def test_a_claude_cli_too_old_for_the_model_is_refused_naming_claude_update_not_the_model(
    tmp_path: pathlib.Path,
) -> None:
    root = _root(tmp_path)
    inbox = root / "projects" / _PROJECT / "operator-inbox.md"
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    stub = bin_dir / "claude"
    stub.write_text('#!/usr/bin/env bash\necho "1.0.0 (Claude Code)"\n', encoding="utf-8")
    stub.chmod(0o755)
    memo = tmp_path / "scratch" / "provider_claude" / "required_cli_version"
    memo.parent.mkdir(parents=True)
    memo.write_text("claude-opus-5-5\t9.0.0\n", encoding="utf-8")
    # The real claude provider replaces the stand-in provider_model_preflight.
    body = f"export SCRIPT_DIR={str(_LIB.parent / 'wake')!r}\nsource {str(_LIB / 'provider_claude.sh')!r}\n"
    body += _TWO_FAILURES

    result = _run(tmp_path, root, body, path_dirs=(bin_dir,), T_MODEL="claude-opus-5-5")
    out = result.stdout + result.stderr

    assert result.returncode == 0, out
    assert result.stdout.count("RC=1") == 2, out
    assert "error:   provider-claude-cli-too-old-for-model" in out, out
    failed = [line for line in result.stdout.splitlines() if "model-preflight FAILED" in line]
    assert len(failed) == 2 and all("claude update" in line for line in failed), out
    assert "fix model config" not in out, out
    assert result.stderr.count("error:   wake.model_preflight_failed") == 2, out
    # The wake's own contract: the message and remedy after its error line.
    lines = result.stderr.splitlines()
    gate = lines[lines.index("error:   wake.model_preflight_failed") :]
    message = next(line for line in gate if line.startswith("message:"))
    gate_remedy = next(line for line in gate if line.startswith("remedy:"))
    assert "claude CLI is older than" in message and "the model is not the cause" in message, message
    assert gate_remedy.removeprefix("remedy:").strip() == "claude update && claude --version", gate_remedy
    for text in (message, gate_remedy):
        assert "kanban.cfg" not in text and "Change the model" not in text, text
    assert _inbox_entries(root) == 1, inbox.read_text(encoding="utf-8")
    entry = inbox.read_text(encoding="utf-8")
    assert "Update the claude CLI?" in entry and "claude update" in entry, entry
    assert "Change the model" not in entry and "kanban.cfg" not in entry, entry
    assert memo.is_file(), "the refusal leaves the required-version memo for the next wake"


def test_a_preflight_failed_on_a_usage_limit_writes_no_contract_and_no_entry(tmp_path: pathlib.Path) -> None:
    root = _root(tmp_path)

    result = _run(tmp_path, root, _TWO_FAILURES, T_PREFLIGHT_EXIT="1", T_PREFLIGHT_KIND="limit", T_MODEL="gpt-x")
    out = result.stdout + result.stderr

    assert result.returncode == 0, out
    assert result.stdout.count("RC=1") == 2, out
    assert "model-preflight FAILED" in result.stdout, out
    assert "wake.model_preflight_failed" not in out, out
    assert "met a usage or rate limit, not a model problem: no operator-inbox entry; the next firing retries" in out
    assert _inbox_entries(root) == 0


def test_a_passing_preflight_returns_zero_and_writes_nothing(tmp_path: pathlib.Path) -> None:
    root = _root(tmp_path)

    result = _run(tmp_path, root, _TWO_FAILURES, T_PREFLIGHT_EXIT="0", T_MODEL="gpt-ok")
    out = result.stdout + result.stderr

    assert result.returncode == 0, out
    assert result.stdout.count("RC=0") == 2, out
    assert result.stdout.count("PREFLIGHT model=gpt-ok") == 2, out
    assert "FAILED" not in out and "wake.model_preflight_failed" not in out, out
    assert _inbox_entries(root) == 0


def test_a_pass_after_a_failure_is_not_held_by_the_open_entry(tmp_path: pathlib.Path) -> None:
    root = _root(tmp_path)
    body = f"""
T_PREFLIGHT_EXIT=1
wd_model_preflight_or_refuse {_PROJECT} gpt-nope || echo RC=1
T_PREFLIGHT_EXIT=0
wd_model_preflight_or_refuse {_PROJECT} gpt-nope && echo RC=0
"""
    result = _run(tmp_path, root, body)

    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.splitlines()[-1] == "RC=0", result.stdout
    assert "RC=1" in result.stdout, result.stdout


# ---------------------------------------------------------------------------
# wd_chain_budget_spent
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "batch_ago, project_ago, eff_project, stop",
    [
        (120, 10, 0, "reached MAX_RUNTIME_SECONDS (batch) (60s, batch_elapsed=12"),
        (10, 100, 30, "reached MAX_PROJECT_SECONDS (project) (30s, project_elapsed=10"),
        (10, 10, 30, None),
    ],
    ids=["batch-spent", "project-spent", "time-left"],
)
def test_the_budget_check_names_the_spent_budget(
    tmp_path: pathlib.Path, batch_ago: int, project_ago: int, eff_project: int, stop: str | None
) -> None:
    root = _root(tmp_path)
    now = int(time.time())
    body = f"""
WAKE_START_EPOCH={now - batch_ago} _project_start_epoch={now - project_ago} _eff_project={eff_project}
STOP_REASON=""
if wd_chain_budget_spent; then echo "SPENT=yes"; else echo "SPENT=no"; fi
echo "STOP=${{STOP_REASON}}"
"""
    result = _run(tmp_path, root, body, MAX_RUNTIME_SECONDS="60")

    assert result.returncode == 0, result.stdout + result.stderr
    if stop is None:
        assert "SPENT=no" in result.stdout and "STOP=" in result.stdout.splitlines(), result.stdout
    else:
        assert "SPENT=yes" in result.stdout, result.stdout
        assert f"STOP={stop}" in result.stdout, result.stdout
