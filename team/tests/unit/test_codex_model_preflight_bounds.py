"""
test_codex_model_preflight_bounds.py
====================================
The codex model preflight is a real model request made while the wake holds
the project's repo lock, so it is bounded three ways:

  (1) Only a firing with a dispatchable task runs it: a real
      ``scripts/wake/codex.sh`` firing against an empty queue never calls
      ``codex exec``.
  (2) A PASS is remembered per model for [wake] model_preflight_ttl_seconds:
      two preflights inside the window call the stub once; with the TTL at
      0 each calls it; a FAIL is not remembered.
  (3) The call is bounded by [wake] model_preflight_timeout_seconds: a stub
      that sleeps past it makes the preflight fail within the bound, and a
      real firing with a pending task finishes promptly, leaves the task
      BACKLOG and the repo lock free.
  (4) An error event reporting a usage or rate limit is reported as a limit,
      not as a rejected model with advice to change the model config; a
      codex that cannot run (exits non-zero printing nothing or only plain
      text, or reports it is not logged in) is reported as the CLI's
      problem, naming the install and login steps; a real model rejection,
      an error event or plain text naming the model, is still reported as
      one, naming [models.codex] in kanban.cfg. Each failure names its kind
      in PROVIDER_PREFLIGHT_FAILURE.
  (5) A real firing whose preflight is rejected (the stub prints an error
      event and exits non-zero) is refused dual-channel, naming the model
      and its config key; two such firings leave one operator-inbox entry
      and the task BACKLOG, and a later passing preflight dispatches it. A
      real firing whose codex exits 127 printing nothing, or exits 1
      printing only "Error: Not logged in.", is refused naming the install
      and login steps, and its log and inbox entry never ask for a model
      change.
  (6) [providers] llm_thinking_enabled = false puts
      ``-c model_reasoning_summary=none -c hide_agent_reasoning=true`` on
      the preflight's codex call, with one log line per batch naming the
      key and the mapping; true or absent leaves the call as it was.

Every ``codex`` is a PATH-shadowing bash stub that records each call; no
real provider is reached. The full-firing tests run against a throwaway
kanban root (a copy of this tree's scripts/, pgai_agent_kanban/, workflows/,
pm-agent/ and config/, as install.sh mirrors them) with a scrubbed
environment; the sleeping stub sleeps, it never spins.
"""

from __future__ import annotations

import fcntl
import pathlib
import shutil
import subprocess
import sys
import time

import pytest

from tests.fixtures.claude_provider_stub import call_argv
from tests.fixtures.codex_provider_stub import install_codex_provider_stub
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env

_TEAM_DIR = pathlib.Path(__file__).resolve().parents[2]
_SCRIPTS = _TEAM_DIR / "scripts"
_PROVIDER = _SCRIPTS / "lib" / "provider_codex.sh"
_MIRRORED_DIRS = ("scripts", "pgai_agent_kanban", "workflows", "pm-agent", "config")
_PROJECT = "preflight-probe"
_AGENTS = ("pm", "coder", "writer", "tester", "cm", "overwatch")
_PENDING = "CODER-20260101-001-pending-work"

_PASS_STREAM = '{"type":"thread.started","thread_id":"t"}\n{"type":"turn.completed","usage":{}}\n'
_RATE_LIMIT_STREAM = (
    '{"type":"error","message":"stream error: exceeded retry limit, last status: 429 Too Many Requests"}\n'
)
_USAGE_LIMIT_STREAM = '{"type":"error","message":"You\'ve hit your usage limit. Try again in 2h."}\n'
_REJECT_STREAM = '{"type":"error","message":"The model `gpt-nope` does not exist or you do not have access to it."}\n'
_NOT_LOGGED_IN_STREAM = '{"type":"error","message":"unexpected status 401 Unauthorized: Not logged in"}\n'
_OPENING = '{"type":"thread.started","thread_id":"t"}\n{"type":"turn.started"}\n'
_TURN_FAILED = '{"type":"turn.failed","error":{"message":"turn failed"}}\n'
_LATE_REJECT_STREAM = _OPENING + _REJECT_STREAM + _TURN_FAILED
_LATE_NOT_LOGGED_IN_STREAM = _OPENING + _NOT_LOGGED_IN_STREAM + _TURN_FAILED
_NO_OUTPUT = ""
_PLAIN_NOT_LOGGED_IN = "Error: Not logged in.\n"
_PLAIN_MODEL_REFUSED = "Error: the model gpt-test is not available on this account.\n"


def _write_stub(
    bin_dir: pathlib.Path, calls: pathlib.Path, *, stream: str = _PASS_STREAM, sleep_s: int = 0, exit_code: int = 0
) -> None:
    """A fake ``codex``: records each call's argv on one line, then answers.

    ``--version`` prints a version; any other call prints *stream* (after
    sleeping *sleep_s* seconds when set) and exits *exit_code*.
    """
    bin_dir.mkdir(parents=True, exist_ok=True)
    stub = bin_dir / "codex"
    stub.write_text(
        "#!/bin/bash\n"
        'if [[ "${1:-}" == "--version" ]]; then echo "codex-cli 0.0.0-stub"; exit 0; fi\n'
        f'printf "%s\\n" "$*" >> "{calls}"\n'
        + (f"sleep {sleep_s}\n" if sleep_s else "")
        + f"cat <<'JSONL'\n{stream}JSONL\n"
        f"exit {exit_code}\n",
        encoding="utf-8",
    )
    stub.chmod(0o755)


def _exec_calls(calls: pathlib.Path) -> list[str]:
    if not calls.exists():
        return []
    return [line for line in calls.read_text(encoding="utf-8").splitlines() if line.startswith("exec ")]


# ---------------------------------------------------------------------------
# Direct: the real provider_model_preflight, sourced
# ---------------------------------------------------------------------------


def _preflight(
    tmp_path: pathlib.Path,
    *,
    runs: int = 1,
    ttl: str = "3600",
    timeout: str = "60",
    model: str = "gpt-test",
    stack_key: str | None = None,
    thinking: str | None = None,
) -> tuple[list[int], str, float]:
    """Call provider_model_preflight *runs* times; return each status, the log and the wall time.

    With *stack_key* or *thinking* set, the process first loads a kanban.cfg
    whose [providers] stack_in_system_prompt or llm_thinking_enabled is that
    value, as a wake batch does.
    """
    log = tmp_path / "wake.log"
    script = tmp_path / "preflight.sh"
    load = ""
    if stack_key is not None or thinking is not None:
        cfg = tmp_path / "kanban.cfg"
        keys = [("stack_in_system_prompt", stack_key), ("llm_thinking_enabled", thinking)]
        lines = "".join(f"{key} = {value}\n" for key, value in keys if value is not None)
        cfg.write_text(f"[providers]\nactive = codex\n{lines}", encoding="utf-8")
        load = f'source "{_SCRIPTS / "lib" / "config_loader.sh"}"\nload_config "{cfg}"\n'
    script.write_text(
        "set -euo pipefail\n"
        f'export SCRIPT_DIR="{_SCRIPTS / "wake"}"\n'
        + load
        + f'source "{_PROVIDER}"\n'
        "AGENT=coder\n"
        f"for _ in $(seq {runs}); do\n"
        "  rc=0\n"
        f'  provider_model_preflight "{model}" "{log}" >/dev/null || rc=$?\n'
        '  echo "rc=$rc"\n'
        f'  echo "probe: failure kind=${{PROVIDER_PREFLIGHT_FAILURE:-}}" >> "{log}"\n'
        f'  echo "probe: remedy=${{PROVIDER_PREFLIGHT_REMEDY:-}}" >> "{log}"\n'
        "done\n",
        encoding="utf-8",
    )
    env = build_scrubbed_env(
        home_dir=tmp_path,
        extra_path_dirs=[tmp_path / "bin"],
        extra_env={
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp"),
            "MODEL_PREFLIGHT_TTL_SECONDS": ttl,
            "MODEL_PREFLIGHT_TIMEOUT_SECONDS": timeout,
        },
    )
    started = time.monotonic()
    result = subprocess.run(["bash", str(script)], capture_output=True, text=True, env=env, timeout=120)
    elapsed = time.monotonic() - started
    assert result.returncode == 0, result.stderr
    statuses = [int(line[3:]) for line in result.stdout.splitlines() if line.startswith("rc=")]
    return statuses, log.read_text(encoding="utf-8") if log.exists() else "", elapsed


def test_two_preflights_inside_the_ttl_call_codex_once(tmp_path: pathlib.Path) -> None:
    calls = tmp_path / "calls.log"
    _write_stub(tmp_path / "bin", calls)

    statuses, log, _ = _preflight(tmp_path, runs=2)

    assert statuses == [0, 0], log
    assert len(_exec_calls(calls)) == 1, log
    assert "remembered for 3600s; no codex call" in log, log


def test_a_zero_ttl_checks_on_every_preflight(tmp_path: pathlib.Path) -> None:
    calls = tmp_path / "calls.log"
    _write_stub(tmp_path / "bin", calls)

    statuses, log, _ = _preflight(tmp_path, runs=2, ttl="0")

    assert statuses == [0, 0], log
    assert len(_exec_calls(calls)) == 2, log


def test_a_failed_preflight_is_not_remembered(tmp_path: pathlib.Path) -> None:
    calls = tmp_path / "calls.log"
    _write_stub(tmp_path / "bin", calls, stream=_REJECT_STREAM)

    statuses, log, _ = _preflight(tmp_path, runs=2)

    assert statuses == [1, 1], log
    assert len(_exec_calls(calls)) == 2, log


def test_a_codex_call_that_outlives_the_timeout_fails_within_it(tmp_path: pathlib.Path) -> None:
    calls = tmp_path / "calls.log"
    _write_stub(tmp_path / "bin", calls, sleep_s=60)

    statuses, log, elapsed = _preflight(tmp_path, timeout="1")

    assert statuses == [1], log
    assert elapsed < 30, f"the preflight must stop the call near its 1s bound, took {elapsed:.1f}s"
    assert "did not answer within 1s" in log, log
    assert "rejected" not in log, log
    assert "probe: failure kind=timeout" in log, log


@pytest.mark.parametrize("stream", [_RATE_LIMIT_STREAM, _USAGE_LIMIT_STREAM])
def test_a_limit_error_event_is_not_reported_as_a_model_rejection(tmp_path: pathlib.Path, stream: str) -> None:
    _write_stub(tmp_path / "bin", tmp_path / "calls.log", stream=stream)

    statuses, log, _ = _preflight(tmp_path)

    assert statuses == [1], log
    assert "reported a usage or rate limit, not a model problem" in log, log
    assert "rejected by codex" not in log, log
    assert "fix the model" not in log, log
    assert "probe: failure kind=limit" in log, log


@pytest.mark.parametrize(
    ("stream", "exit_code"),
    [(_REJECT_STREAM, 0), (_PLAIN_MODEL_REFUSED, 1), (_LATE_REJECT_STREAM, 1)],
    ids=["error-event", "plain-text-naming-the-model", "error-event-after-the-opening-events"],
)
def test_a_model_rejection_is_still_reported_as_one(tmp_path: pathlib.Path, stream: str, exit_code: int) -> None:
    _write_stub(tmp_path / "bin", tmp_path / "calls.log", stream=stream, exit_code=exit_code)

    statuses, log, _ = _preflight(tmp_path)

    assert statuses == [1], log
    assert "model 'gpt-test' rejected by codex" in log, log
    assert "fix the model: set [models.codex] coder (or default) in kanban.cfg" in log, log
    assert "~/.codex/config.toml" not in log, log
    assert "probe: failure kind=rejected" in log, log
    assert "probe: remedy=\n" in log, log


@pytest.mark.parametrize(
    ("stream", "exit_code", "cause"),
    [
        (_NO_OUTPUT, 127, "codex exited 127 with no output"),
        (_NOT_LOGGED_IN_STREAM, 1, "unexpected status 401 Unauthorized: Not logged in"),
        (_LATE_NOT_LOGGED_IN_STREAM, 1, "unexpected status 401 Unauthorized: Not logged in"),
        (_PLAIN_NOT_LOGGED_IN, 1, 'codex exited 1 with no JSON output: "Error: Not logged in."'),
    ],
    ids=["exit-127-no-output", "not-logged-in", "not-logged-in-after-the-opening-events", "plain-text-exit-1"],
)
def test_a_codex_that_cannot_run_is_not_reported_as_a_model_problem(
    tmp_path: pathlib.Path, stream: str, exit_code: int, cause: str
) -> None:
    _write_stub(tmp_path / "bin", tmp_path / "calls.log", stream=stream, exit_code=exit_code)

    statuses, log, _ = _preflight(tmp_path)

    assert statuses == [1], log
    assert f"the codex CLI could not run, not a model problem: {cause}" in log, log
    assert "npm install -g @openai/codex" in log and "log in with 'codex login'" in log, log
    assert "fix the model" not in log and "rejected by codex" not in log, log
    assert "PASS" not in log, log
    assert "probe: failure kind=cli" in log, log
    assert "probe: remedy=codex login  # when 'command -v codex' prints nothing" in log, log


@pytest.mark.parametrize(
    ("message", "unavailable"),
    [
        ("codex exited 127 with no output; check CLI installation", True),
        ('codex exited 1 with no JSON output: "Error: Not logged in."; check CLI installation or log in', True),
        ("model 'm' rejected by codex: Not logged in. Run codex login", True),
        ("model 'm' rejected by codex: 401 Unauthorized", True),
        ("model 'm' rejected by codex: invalid API key", True),
        ("model 'm' rejected by codex: The model `m` does not exist or you do not have access to it.", False),
        ("model 'gpt-401' rejected by codex: model not found", False),
        ("model 'm' rejected by codex: unknown error", False),
    ],
)
def test_cli_unavailable_classifier_reads_only_the_cause(tmp_path: pathlib.Path, message: str, unavailable: bool) -> None:
    script = f'source "{_PROVIDER}"\nif codex_is_cli_unavailable_error "$1"; then echo yes; else echo no; fi\n'
    env = build_scrubbed_env(home_dir=tmp_path, extra_env={"PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp")})
    result = subprocess.run(
        ["bash", "-c", script, "probe", message], capture_output=True, text=True, env=env, timeout=60, check=False
    )

    assert result.stdout.strip() == ("yes" if unavailable else "no"), result.stdout + result.stderr


def test_a_passing_preflight_leaves_the_failure_kind_empty(tmp_path: pathlib.Path) -> None:
    calls = tmp_path / "calls.log"
    _write_stub(tmp_path / "bin", calls)

    statuses, log, _ = _preflight(tmp_path, runs=2, ttl="0")

    assert statuses == [0, 0], log
    assert log.count("probe: failure kind=\n") == 2, log
    assert log.count("probe: remedy=\n") == 2, log


def test_stack_in_system_prompt_true_is_noted_as_ignored_once_per_batch(tmp_path: pathlib.Path) -> None:
    # Two preflights in one process stand for a batch's two project chains.
    calls = tmp_path / "calls.log"
    _write_stub(tmp_path / "bin", calls)

    statuses, log, _ = _preflight(tmp_path, runs=2, ttl="0", stack_key="true")

    assert statuses == [0, 0], log
    noted = [line for line in log.splitlines() if "stack_in_system_prompt" in line]
    assert len(noted) == 1, log
    assert "ignored by the codex provider" in noted[0], noted
    assert [call.split() for call in _exec_calls(calls)] == [
        ["exec", "-m", "gpt-test", "--json", "--dangerously-bypass-approvals-and-sandbox", "ok"]
    ] * 2, calls.read_text(encoding="utf-8")


@pytest.mark.parametrize("stack_key", ["false", "", "yes"], ids=["false", "empty", "invalid"])
def test_stack_in_system_prompt_not_true_logs_nothing_at_preflight(tmp_path: pathlib.Path, stack_key: str) -> None:
    _write_stub(tmp_path / "bin", tmp_path / "calls.log")

    statuses, log, _ = _preflight(tmp_path, stack_key=stack_key)

    assert statuses == [0], log
    assert "stack_in_system_prompt" not in log, log


def test_thinking_disabled_maps_to_the_reasoning_hiding_options_on_the_preflight(tmp_path: pathlib.Path) -> None:
    control = tmp_path / "codex-control"
    install_codex_provider_stub(tmp_path / "bin", control)

    statuses, log, _ = _preflight(tmp_path, runs=2, ttl="0", thinking="false")

    assert statuses == [0, 0], log
    expected = ["exec", "-m", "gpt-test", "-c", "model_reasoning_summary=none", "-c", "hide_agent_reasoning=true"]
    expected += ["--json", "--dangerously-bypass-approvals-and-sandbox", "ok"]
    assert [call_argv(control, n) for n in (1, 2)] == [expected, expected], log
    mapped = [line for line in log.splitlines() if "llm_thinking_enabled" in line]
    assert len(mapped) == 1, log
    assert "llm_thinking_enabled = false maps on the codex provider to" in mapped[0], mapped
    assert "-c model_reasoning_summary=none -c hide_agent_reasoning=true" in mapped[0], mapped


@pytest.mark.parametrize("thinking", ["true", None], ids=["true", "absent"])
def test_thinking_true_or_absent_leaves_the_preflight_command_unchanged(
    tmp_path: pathlib.Path, thinking: str | None
) -> None:
    control = tmp_path / "codex-control"
    install_codex_provider_stub(tmp_path / "bin", control)

    statuses, log, _ = _preflight(tmp_path, stack_key="false", thinking=thinking)

    assert statuses == [0], log
    unchanged = ["exec", "-m", "gpt-test", "--json", "--dangerously-bypass-approvals-and-sandbox", "ok"]
    assert call_argv(control, 1) == unchanged, log
    assert "llm_thinking_enabled" not in log, log


# ---------------------------------------------------------------------------
# Full firing: the real scripts/wake/codex.sh against a sandbox root
# ---------------------------------------------------------------------------


class _Sandbox:
    """A throwaway kanban root with one document-workflow project and codex active."""

    def __init__(self, tmp_path: pathlib.Path, *, timeout_s: int = 60, model: str = "") -> None:
        self.tmp_path = tmp_path
        self.root = tmp_path / "kanban"
        self.project = self.root / "projects" / _PROJECT
        self.tasks = self.project / "tasks"
        self.queues = self.tasks / "queues"
        self.bin_dir = tmp_path / "stub-bin"
        self.calls = tmp_path / "codex-calls.log"
        scratch = tmp_path / "scratch"
        scratch.mkdir(parents=True)
        self.queues.mkdir(parents=True)
        (self.root / "logs").mkdir(parents=True)
        (self.root / "locks").mkdir(parents=True)
        (self.root / "kanban.cfg").write_text(
            f"[paths]\ntmp_root = {scratch}\ntmp_subdir = pgai_kanban_tmp\n\n"
            "[providers]\nactive = codex\n\n"
            "[chain]\npm_mode = manual\n\n"
            "[wake]\nmax_tasks_per_wake = 1\n"
            f"model_preflight_timeout_seconds = {timeout_s}\n"
            + (f"\n[models.codex]\ndefault = {model}\n" if model else ""),
            encoding="utf-8",
        )
        (self.root / "projects.cfg").write_text(f"[project:{_PROJECT}]\npriority=1\nenabled=true\n", encoding="utf-8")
        (self.project / "project.cfg").write_text(
            f"[project]\nproject_name = {_PROJECT}\nworkflow_type = document\n", encoding="utf-8"
        )
        for agent in _AGENTS:
            (self.queues / f"{agent}_backlog.md").write_text(f"# {agent} backlog\n\n", encoding="utf-8")
        for name in _MIRRORED_DIRS:
            shutil.copytree(_TEAM_DIR / name, self.root / name, ignore=shutil.ignore_patterns("__pycache__"))

    def add_pending_task(self, task_id: str) -> None:
        task_dir = self.tasks / task_id
        task_dir.mkdir(parents=True)
        (task_dir / "README.md").write_text(
            f"# Task: {task_id}\n\n## Task ID\n{task_id}\n\n## Role\nCODER\n\n"
            "## Workflow Type\ndocument\n\n## Git Repo\nnone\n\n## Working Directory\nnone\n\n"
            "## Source Branch\nnone\n\n## Prerequisites\nnone\n",
            encoding="utf-8",
        )
        (task_dir / "status.md").write_text(
            f"# Status\n\n## Task\n{task_id}\n\n## State\nBACKLOG\n\n## Summary\nnone\n\n"
            "## Blockers\nnone\n\n## Needs Human\nno\n",
            encoding="utf-8",
        )
        with (self.queues / "coder_backlog.md").open("a", encoding="utf-8") as handle:
            handle.write(f"- [ ] {task_id} — fixture task\n")

    def state(self, task_id: str) -> str:
        text = (self.tasks / task_id / "status.md").read_text(encoding="utf-8")
        return text.split("## State", 1)[1].strip().splitlines()[0].strip()

    def wake(self) -> subprocess.CompletedProcess:
        env = build_scrubbed_env(
            home_dir=self.tmp_path / "home",
            extra_path_dirs=[self.bin_dir, pathlib.Path(sys.executable).parent],
            extra_env={
                "KANBAN_ROOT": str(self.root),
                "PGAI_AGENT_KANBAN_ROOT_PATH": str(self.root),
                "PGAI_AGENT_KANBAN_TEMP_DIR": str(self.tmp_path / "scratch"),
                "PAUSE_BETWEEN_TASKS": "0",
            },
        )
        (self.tmp_path / "home").mkdir(exist_ok=True)
        cwd = self.tmp_path / "foreign_cwd"
        cwd.mkdir(exist_ok=True)
        return subprocess.run(
            ["bash", str(self.root / "scripts" / "wake" / "codex.sh"), "--agent=coder"],
            cwd=cwd,
            env=env,
            capture_output=True,
            text=True,
            timeout=240,
        )


def _output(result: subprocess.CompletedProcess) -> str:
    return f"exit={result.returncode}\n--- stdout ---\n{result.stdout}\n--- stderr ---\n{result.stderr}"


def test_a_firing_with_an_empty_queue_never_calls_codex_exec(tmp_path: pathlib.Path) -> None:
    box = _Sandbox(tmp_path)
    _write_stub(box.bin_dir, box.calls)

    result = box.wake()

    assert result.returncode == 0, _output(result)
    assert _exec_calls(box.calls) == [], _output(result)
    assert "model-preflight skipped" in result.stdout + result.stderr, _output(result)


def test_a_hung_preflight_ends_the_firing_promptly_and_frees_the_repo_lock(tmp_path: pathlib.Path) -> None:
    box = _Sandbox(tmp_path, timeout_s=2)
    box.add_pending_task(_PENDING)
    _write_stub(box.bin_dir, box.calls, sleep_s=120)

    started = time.monotonic()
    result = box.wake()
    elapsed = time.monotonic() - started

    out = result.stdout + result.stderr
    assert result.returncode == 0, _output(result)
    assert elapsed < 120, f"the firing waited on the hung preflight ({elapsed:.0f}s)\n{_output(result)}"
    assert "did not answer within 2s" in out, _output(result)
    assert len(_exec_calls(box.calls)) == 1, _output(result)
    assert box.state(_PENDING) == "BACKLOG", "a failed preflight leaves the queue untouched"
    for lock in (box.root / "locks").glob("*.lock"):
        with lock.open("a") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)  # raises if still held


def test_a_rejected_model_is_refused_once_to_the_inbox_and_a_later_pass_dispatches(tmp_path: pathlib.Path) -> None:
    box = _Sandbox(tmp_path, model="gpt-nope")
    box.add_pending_task(_PENDING)
    inbox = box.project / "operator-inbox.md"
    cfg = box.root / "kanban.cfg"
    _write_stub(box.bin_dir, box.calls, stream=_REJECT_STREAM, exit_code=1)

    for firing in (1, 2):
        result = box.wake()
        out = result.stdout + result.stderr
        assert result.returncode == 0, _output(result)
        assert out.count("error:   wake.model_preflight_failed") == 1, _output(result)
        remedy = next(line for line in out.splitlines() if line.startswith("remedy:") and "gpt-nope" in line)
        assert "[models.codex] coder" in remedy and str(cfg) in remedy, remedy
        assert box.state(_PENDING) == "BACKLOG", f"firing {firing}: a failed preflight leaves the queue untouched"
        assert len(_exec_calls(box.calls)) == firing, _output(result)
    assert inbox.read_text(encoding="utf-8").count("### INBOX-") == 1, inbox.read_text(encoding="utf-8")

    _write_stub(box.bin_dir, box.calls)
    result = box.wake()
    out = result.stdout + result.stderr

    assert result.returncode == 0, _output(result)
    assert "model-preflight: PASS — model 'gpt-nope' accepted" in out, _output(result)
    assert "wake.model_preflight_failed" not in out, _output(result)
    dispatches = [call for call in _exec_calls(box.calls)[2:] if not call.endswith(" ok")]
    assert dispatches, f"the passing firing dispatched nothing\n{_output(result)}"
    # The stub agent does no work, so the wake returns the task to BACKLOG after the run.
    assert f"finished task {_PENDING} with state" in out, _output(result)
    assert inbox.read_text(encoding="utf-8").count("### INBOX-") == 1, "a passing firing adds no entry"


@pytest.mark.parametrize(
    ("stream", "exit_code", "cause"),
    [
        (_NO_OUTPUT, 127, "codex exited 127 with no output"),
        (_PLAIN_NOT_LOGGED_IN, 1, 'codex exited 1 with no JSON output: "Error: Not logged in."'),
    ],
    ids=["exit-127-no-output", "plain-text-exit-1"],
)
def test_a_codex_that_cannot_run_is_refused_naming_install_and_login(
    tmp_path: pathlib.Path, stream: str, exit_code: int, cause: str
) -> None:
    box = _Sandbox(tmp_path, model="gpt-fine")
    box.add_pending_task(_PENDING)
    inbox = box.project / "operator-inbox.md"
    _write_stub(box.bin_dir, box.calls, stream=stream, exit_code=exit_code)

    result = box.wake()
    out = result.stdout + result.stderr

    assert result.returncode == 0, _output(result)
    assert f"the codex CLI could not run, not a model problem: {cause}" in out, _output(result)
    assert "model-preflight: PASS" not in out, _output(result)
    assert "tasks remain queued; install or log in to the codex CLI and retry" in out, _output(result)
    assert out.count("error:   wake.model_preflight_failed") == 1, _output(result)
    remedy = next(line for line in out.splitlines() if line.startswith("remedy:") and "codex login" in line)
    assert "npm install -g @openai/codex" in remedy and "kanban.cfg" not in remedy, remedy
    assert "fix the model" not in out and "fix model config" not in out, _output(result)
    assert box.state(_PENDING) == "BACKLOG", "a failed preflight leaves the queue untouched"
    entry = inbox.read_text(encoding="utf-8")
    assert entry.count("### INBOX-") == 1, entry
    assert "Change the model" not in entry and "kanban.cfg" not in entry, entry
    assert "Install it or log in?" in entry and "codex login" in entry, entry
