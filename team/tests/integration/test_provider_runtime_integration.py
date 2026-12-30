"""
test_provider_runtime_integration.py
=====================================
End-to-end integration evidence for the provider runtime's wake-pipeline
guarantees: three facts that a unit suite cannot establish because each
one is a claim about the ASSEMBLED wake pipeline, not about a single
function:

  1. The derived CLI background-wait ceiling (and an operator override of
     it) reaches the environment the AGENT PROCESS itself receives, under a
     genuinely cron-shaped environment -- no interactive shell, no
     inherited PGAI_* exports, no sourced profile.
  2. A provider-safeguard refusal on the first invocation of an optional
     telemetry block is recoverable: the wake retries once without the
     block, narrates the skip, and the task still reaches its normal
     terminal state.
  3. The per-firing identity header (provider CLI version + effective
     model) is present in the wake log for a firing that finds work AND
     for a firing that finds none.
  4. With [providers] stack_in_system_prompt true, the CLI is handed the
     governance stack file in --append-subagent-system-prompt-file and the
     prompt it acts on says the stack is already in its system prompt,
     with prompt files on and off; with the key false, neither. A CLI that
     refuses the flag gets one more call without it, and the rest of the
     batch dispatches with the key off; a canary memo that is missing,
     failed or for another CLI version draws one WARNING per batch.
  5. A secrets file with a syntax error stops the wake firing with exit 1
     and the wake_secrets.syntax_error refusal naming the file and line,
     before any of its lines runs and before any dispatch, printing none
     of its text; a valid secrets file lets the same firing dispatch.

Every fixture below drives the REAL production entry point -- a real
`bash scripts/wake/claude.sh --agent=writer` subprocess against a real,
throwaway kanban root -- rather than calling internal shell functions
directly, following the same "extraction and harness" convention as
test_wake_contention_retry.py and test_overwatch_wake_driven_fixtures.py.
The `claude` CLI itself is never invoked: a PATH-shadowing stub binary
(tests/fixtures/claude_provider_stub.py, built on the same interception
technique as git_network_stub.py) stands in for it, so every assertion
below is about the REAL provider_dispatch / wake_driver_invoke.sh code
path reaching a REAL child process -- just not the real `claude` CLI. No
network call, no token, no real provider invocation happens anywhere in
this file.

Every project registered here uses the document workflow (git_mode=none),
so no dev tree or git repository is required -- the "writer" agent
dispatches through the exact same provider_dispatch / wake_driver_invoke.sh
machinery a CODER/WRITER release-workflow task would, without needing a
git worktree lifecycle this file has no reason to exercise.

Two genuine production defects surfaced while building this suite (see
each test's docstring for detail) were fixed in the same task, not worked
around: (a) claude-env was dead code on the wake path -- env_bootstrap.sh's
idempotency guard always short-circuited before reaching it, because
wake_bootstrap_init always pre-exports PGAI_AGENT_KANBAN_ROOT_PATH before
sourcing env_bootstrap.sh; (b) provider_dispatch's own internal `set +e` /
`set -e` toggling (a process-global flag in bash, not function-scoped)
silently reactivated errexit on return, which aborted the background
watchdog subshell on any failed provider invocation before the safeguard
retry's own check ever ran -- meaning the retry could never fire for a
real refusal. Both fixes are minimal and additive to the files tickets
1-5 shipped (team/scripts/lib/wake_bootstrap.sh,
team/scripts/lib/wake_driver_invoke.sh); see the inline comments at each
fix site for the full mechanism.

Design notes
------------
- Every kanban root built here is a full, self-contained copy of this dev
  tree's scripts/, pgai_agent_kanban/, workflows/, pm-agent/, and config/
  directories (the same set install.sh mirrors into a live install), so
  the wake script invoked as a subprocess is byte-identical to production.
- This test SUITE ITSELF runs inside a live pgai-agent-kanban wake context
  (this dev tree doubles as a CODER worktree), so the pytest process's own
  environment carries PGAI_*/CLAUDE_*/KANBAN_ROOT*/wake-tunable variables
  from the surrounding live install. Every subprocess env built below
  strips those (see docs/test-authoring-guidelines.md, Anti-pattern 2)
  rather than inheriting them, so no live-install state leaks into the
  throwaway roots under test.
- The cron-context fixture (criteria 1-2) names its kanban root the way
  the shipped crontab does: one PGAI_AGENT_KANBAN_ROOT_PATH= line, and no
  other PGAI_* export. The root sits outside the throwaway HOME, so
  nothing can reach it through a home-directory path.
- All temp paths use pytest's tmp_path. No bare /tmp.
"""

from __future__ import annotations

import glob
import json
import os
import pathlib
import shutil
import subprocess

import pytest

from tests.fixtures.claude_provider_stub import (
    SAFEGUARD_STOP_LINES,
    call_argv,
    call_count,
    call_env,
    call_prompt,
    call_subagent_system_prompt,
    install_claude_provider_stub,
    set_stub_mode,
)

_TEAM_DIR = pathlib.Path(__file__).parent.parent.parent  # team/
_WAKE_CLAUDE_REL = pathlib.Path("scripts") / "wake" / "claude.sh"
_SUBPROCESS_TIMEOUT_SECONDS = 60

# Env vars this test SUITE's own process may have inherited from the live
# kanban wake context it runs inside -- stripped from every subprocess env
# built below so a host operator's PGAI_WRITER_MODEL, STOP_FILE, dev-tree
# path, etc. never leak into a throwaway root under test.
_LEAK_PREFIXES = (
    "PGAI_",
    "PP_",
    "KANBAN_ROOT",
    "CLAUDE_",
    "AI_AGENT",
    "STOP_FILE",
    "TMPDIR",
    "MAX_TASK_SECONDS",
    "MAX_RUNTIME_SECONDS",
    "MAX_TASKS_PER_WAKE",
    "MAX_PROJECT_SECONDS",
    "KILL_GRACE_SECONDS",
    "PAUSE_BETWEEN_TASKS",
    "STOP_ON_BLOCKED",
    "AI_AUTH_MODE",
    "BASH_MAX_TIMEOUT_MS",
    "DASHBOARD_",
    "PM_MAX_TASKS",
)


def _clean_base_env() -> dict[str, str]:
    """The host process env with every var this suite's own live-wake
    context may have exported stripped out. See module docstring."""
    return {k: v for k, v in os.environ.items() if not any(k == p or k.startswith(p) for p in _LEAK_PREFIXES)}


# ---------------------------------------------------------------------------
# Kanban root builder -- shared by every fixture below.
# ---------------------------------------------------------------------------


def _write_stub_task(tasks_dir: pathlib.Path, task_id: str) -> pathlib.Path:
    """A minimal WRITER/document-workflow task README + BACKLOG status.md.
    document workflow (git_mode=none) means no worktree is created for this
    dispatch -- the completion gate that would otherwise apply to a
    coder/writer task passes trivially with no branch to verify (see
    wake_lifecycle.sh's coder_writer_completion_gate), so a task can move
    BACKLOG -> WORKING -> DONE through nothing but the provider stub."""
    task_dir = tasks_dir / task_id
    task_dir.mkdir(parents=True, exist_ok=True)
    (task_dir / "README.md").write_text(
        f"# Task: {task_id}\n\n"
        f"## Task ID\n{task_id}\n\n"
        "## Role\nWRITER\n\n"
        "## Workflow Type\ndocument\n\n"
        "## Working Directory\nnone\n\n"
        "## Source Branch\nnone\n",
        encoding="utf-8",
    )
    (task_dir / "status.md").write_text(
        f"# Status\n\n## Task\n{task_id}\n\n## State\nBACKLOG\n\n## Blockers\nnone\n",
        encoding="utf-8",
    )
    return task_dir


def _build_kanban_root(
    root: pathlib.Path,
    project_name: str,
    *,
    tmp_scratch: pathlib.Path,
    queued_task_id: str | None = None,
    reasoning_trace: bool = False,
    training_agents: str = "",
    providers: str = "",
) -> pathlib.Path:
    """Build a full, self-contained kanban root at *root*, registering one
    document-workflow project (git_mode=none -- no dev tree or git repo
    required) named *project_name*. When *queued_task_id* is given, a
    single WRITER task is queued BACKLOG in the writer backlog; otherwise
    the writer backlog is empty. [paths] tmp_root is pinned to
    *tmp_scratch* so config_loader.sh's own temp-dir default never falls
    back to the shared system-wide framework temp root. *providers*, when
    given, is the body of a [providers] section in kanban.cfg.
    """
    root.mkdir(parents=True, exist_ok=True)
    (root / "kanban.cfg").write_text(
        "[paths]\n"
        f"tmp_root = {tmp_scratch}\n"
        "tmp_subdir = pgai_kanban_tmp\n\n"
        "[chain]\npm_mode = automatic\n\n"
        "[wake]\nmax_tasks_per_wake = 5\n" + (f"\n[providers]\n{providers}" if providers else ""),
        encoding="utf-8",
    )
    (root / "projects.cfg").write_text(f"[project:{project_name}]\npriority=1\nenabled=true\n\n", encoding="utf-8")

    proj = root / "projects" / project_name
    proj.mkdir(parents=True, exist_ok=True)
    (proj / "project.cfg").write_text(
        "[project]\n"
        f"project_name = {project_name}\n"
        "workflow_type = document\n\n"
        "[training]\n"
        f"reasoning_trace = {'true' if reasoning_trace else 'false'}\n"
        f"training_agents = {training_agents}\n",
        encoding="utf-8",
    )
    queues_dir = proj / "tasks" / "queues"
    queues_dir.mkdir(parents=True, exist_ok=True)
    for agent in ("pm", "tester", "cm"):
        (queues_dir / f"{agent}_backlog.md").write_text(
            f"# {agent} backlog\n\nNo tasks queued by this fixture.\n", encoding="utf-8"
        )
    if queued_task_id:
        _write_stub_task(proj / "tasks", queued_task_id)
        (queues_dir / "writer_backlog.md").write_text(
            f"# writer backlog\n\n- [ ] {queued_task_id} — stub task\n", encoding="utf-8"
        )
    else:
        (queues_dir / "writer_backlog.md").write_text(
            "# writer backlog\n\nNo tasks queued by this fixture.\n", encoding="utf-8"
        )

    (root / "logs").mkdir(parents=True, exist_ok=True)
    (root / "locks").mkdir(parents=True, exist_ok=True)

    # Full, real copies -- the same set install.sh mirrors into a live
    # install -- so the wake script invoked as a subprocess is
    # byte-identical to production.
    shutil.copytree(_TEAM_DIR / "scripts", root / "scripts")
    shutil.copytree(_TEAM_DIR / "pgai_agent_kanban", root / "pgai_agent_kanban")
    shutil.copytree(_TEAM_DIR / "workflows", root / "workflows")
    shutil.copytree(_TEAM_DIR / "pm-agent", root / "pm-agent")
    shutil.copytree(_TEAM_DIR / "config", root / "config")

    return root


def _run_wake(
    root: pathlib.Path, agent: str, env: dict[str, str], *, timeout: float = _SUBPROCESS_TIMEOUT_SECONDS
) -> subprocess.CompletedProcess:
    """Invoke the REAL production entry point: bash scripts/wake/claude.sh
    --agent=<agent>, against *root*, with *env* as the complete subprocess
    environment (never merged with the pytest process's own env implicitly
    -- callers build a deliberate env from scratch or from
    _clean_base_env())."""
    return subprocess.run(
        ["bash", str(root / _WAKE_CLAUDE_REL), f"--agent={agent}"],
        cwd=str(root),
        env=env,
        capture_output=True,
        text=True,
        timeout=timeout,
    )


def _latest_batch_log(root: pathlib.Path, agent: str = "writer") -> str:
    """The wake batch log file this firing wrote, read as text. This is
    where the safeguard-refusal narration and skip phrase land -- they are
    written via `tee -a "$LOG_FILE" >/dev/null`, so they never reach the
    subprocess's own captured stdout/stderr; only the on-disk log file
    carries them."""
    files = sorted(glob.glob(str(root / "logs" / "agents" / f"{agent}-batch-*.log")))
    assert files, f"no {agent} wake batch log found under {root}/logs/agents/"
    return pathlib.Path(files[-1]).read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# Cron-context environment builder (criteria 1-2).
# ---------------------------------------------------------------------------


def _cron_shaped_root(
    tmp_path: pathlib.Path, project_name: str, *, queued_task_id: str
) -> tuple[pathlib.Path, pathlib.Path]:
    """Build a kanban root with no shell-env, outside an empty throwaway
    HOME: the cron env below names the root itself, as the shipped
    crontab's PGAI_AGENT_KANBAN_ROOT_PATH= line does, so the root is
    reachable through that one export and nothing else.
    Returns (home_dir, root)."""
    home_dir = tmp_path / "homedir"
    home_dir.mkdir(parents=True, exist_ok=True)
    root = tmp_path / "kanban"
    tmp_scratch = tmp_path / "kanban_scratch"
    _build_kanban_root(root, project_name, tmp_scratch=tmp_scratch, queued_task_id=queued_task_id)
    return home_dir, root


def _cron_env(home_dir: pathlib.Path, root: pathlib.Path, stub_bin_dir: pathlib.Path) -> dict[str, str]:
    """A genuinely cron-shaped environment: stripped to the minimum a real
    cron firing gets. No interactive shell (this is a subprocess.run, not a
    pty). No inherited PGAI_* exports -- built from scratch, not from
    os.environ. No sourced profile -- HOME points at a throwaway directory
    with no .bashrc/.bash_profile, and nothing here reads /etc/profile or
    /etc/environment. The kanban root is the crontab's own
    PGAI_AGENT_KANBAN_ROOT_PATH= line, the one PGAI_* name present.

    LANG is set to a UTF-8 locale -- a real crontab virtually always
    inherits one from /etc/environment or the crond process's own
    defaults. Omitting it here would make `wc -m` (used by an unrelated
    dashboard-config validation outside this test's scope) count the
    multi-byte default status glyph as multiple bytes under the bare C/
    POSIX locale this stripped environment would otherwise default to,
    failing config load for a reason orthogonal to what this fixture
    tests.
    """
    real_python312 = shutil.which("python3.12") or shutil.which("python3")
    assert real_python312, "no python3.12 (or python3) binary found on the host PATH"
    py_shim = stub_bin_dir / "python3"
    if not py_shim.exists():
        py_shim.symlink_to(real_python312)
    cron_path = os.pathsep.join(
        [str(stub_bin_dir), "/usr/local/sbin", "/usr/local/bin", "/usr/sbin", "/usr/bin", "/sbin", "/bin"]
    )
    return {
        "PATH": cron_path,
        "HOME": str(home_dir),
        "PGAI_AGENT_KANBAN_ROOT_PATH": str(root),
        "LOGNAME": "cronuser",
        "SHELL": "/bin/sh",
        "LANG": "C.UTF-8",
    }


# ---------------------------------------------------------------------------
# Criteria 1-2: derived ceiling and operator override reach the agent
# process's own environment, under a cron-shaped environment.
# ---------------------------------------------------------------------------


def test_cron_wake_exports_derived_ceiling_to_the_agent_process(tmp_path: pathlib.Path) -> None:
    """A wake firing under a cron-shaped stripped environment (no
    interactive shell, no inherited PGAI_* exports, no sourced profile)
    derives BASH_MAX_TIMEOUT_MS from the kanban's own per-task budget
    (MAX_TASK_SECONDS=5400 default + KILL_GRACE_SECONDS=30 default -> the
    documented 5430000 the derivation predicts) and that value is present
    in the environment the AGENT PROCESS itself receives -- not merely
    assigned somewhere in the wake script. Asserted by having the stub
    `claude` binary (the literal agent process provider_dispatch execs)
    dump its own received environment to a file, then reading that file
    back -- never inferring the value from the wake script's own log
    output.
    """
    project_name = "cron-ceiling-default"
    task_id = "WRITER-20260101-001-cron-ceiling-default"
    home_dir, root = _cron_shaped_root(tmp_path, project_name, queued_task_id=task_id)

    bin_dir = tmp_path / "stub-bin"
    control_dir = tmp_path / "stub-control"
    install_claude_provider_stub(bin_dir, control_dir)

    result = _run_wake(root, "writer", _cron_env(home_dir, root, bin_dir))

    assert (
        result.returncode == 0
    ), f"wake firing exited {result.returncode}.\nstdout:\n{result.stdout}\nstderr:\n{result.stderr}"
    assert (
        call_count(control_dir) == 1
    ), "Expected exactly one stub invocation (one queued task, no safeguard retry configured)."

    agent_env = call_env(control_dir, 1)
    assert agent_env.get("BASH_MAX_TIMEOUT_MS") == "5430000", (
        "Expected the derived ceiling (MAX_TASK_SECONDS=5400 + KILL_GRACE_SECONDS=30, "
        "in ms) in the AGENT PROCESS's own environment; got "
        f"BASH_MAX_TIMEOUT_MS={agent_env.get('BASH_MAX_TIMEOUT_MS')!r}.\n"
        f"Full stub-received env: {agent_env}"
    )

    status_text = (root / "projects" / project_name / "tasks" / task_id / "status.md").read_text(encoding="utf-8")
    assert (
        "## State\nDONE" in status_text
    ), f"Expected the task to reach DONE via the stub agent turn.\nstatus.md:\n{status_text}"


def test_cron_wake_honours_claude_env_ceiling_override_in_the_agent_process(tmp_path: pathlib.Path) -> None:
    """Same cron-shaped environment and same wake firing as the derivation
    test above, except a claude-env file in the temporary kanban root sets
    BASH_MAX_TIMEOUT_MS to an operator-chosen value -- distinct from both
    the CLI's own 600000ms default and the 5430000ms derived default, so a
    match can only mean the override actually won. Asserts the OPERATOR
    OVERRIDE, not the derivation, is what reaches the agent process.

    This test caught a genuine defect while under construction:
    env_bootstrap.sh's own claude-env sourcing block was unreachable from
    the wake path -- wake_bootstrap_init always pre-exports
    PGAI_AGENT_KANBAN_ROOT_PATH before sourcing env_bootstrap.sh (necessary
    so the BASH_SOURCE-derivation walk does not land on scripts/lib/
    instead of the kanban root), which trips env_bootstrap.sh's own
    idempotency guard and returns before ever reaching its claude-env
    block -- dead code on every wake firing, cron or otherwise. Fixed by
    adding a direct claude-env re-source in wake_bootstrap.sh (mirroring
    the existing shell-env re-source immediately above it) with the same
    syntax-check-before-source contract; see team/scripts/lib/
    wake_bootstrap.sh and the CENSUS-ANCHOR wake-bootstrap-claude-env-01
    comment at the fix site for the full mechanism.
    """
    project_name = "cron-ceiling-override"
    task_id = "WRITER-20260101-002-cron-ceiling-override"
    home_dir, root = _cron_shaped_root(tmp_path, project_name, queued_task_id=task_id)

    override_ms = "777777"
    (root / "claude-env").write_text(f'export BASH_MAX_TIMEOUT_MS="{override_ms}"\n', encoding="utf-8")

    bin_dir = tmp_path / "stub-bin"
    control_dir = tmp_path / "stub-control"
    install_claude_provider_stub(bin_dir, control_dir)

    result = _run_wake(root, "writer", _cron_env(home_dir, root, bin_dir))

    assert (
        result.returncode == 0
    ), f"wake firing exited {result.returncode}.\nstdout:\n{result.stdout}\nstderr:\n{result.stderr}"
    assert call_count(control_dir) == 1

    agent_env = call_env(control_dir, 1)
    assert agent_env.get("BASH_MAX_TIMEOUT_MS") == override_ms, (
        f"Expected the claude-env operator override ({override_ms}) in the AGENT "
        f"PROCESS's own environment, not the derived default; got "
        f"BASH_MAX_TIMEOUT_MS={agent_env.get('BASH_MAX_TIMEOUT_MS')!r}.\n"
        f"Full stub-received env: {agent_env}"
    )
    assert (
        agent_env.get("BASH_MAX_TIMEOUT_MS") != "5430000"
    ), "The derived default leaked through despite the operator override being present."


_BROKEN_SECRETS = 'echo "SECRETS-LINE-1-RAN" >&2\nexport PGAI_REPRO_VAR=fake-value\nif then\n'


@pytest.mark.parametrize("broken", [True, False], ids=["syntax-error", "valid"])
def test_a_secrets_file_with_a_syntax_error_stops_the_wake_before_any_line_runs(
    tmp_path: pathlib.Path, broken: bool
) -> None:
    """The wake refuses a broken secrets file whole, as it refuses a broken
    claude-env: exit 1, the dual-channel refusal, no dispatch, and none of
    the file's text in its output. The same firing with the file fixed
    dispatches the queued task."""
    project_name = "secrets-syntax"
    task_id = "WRITER-20260101-003-secrets-syntax"
    home_dir, root = _cron_shaped_root(tmp_path, project_name, queued_task_id=task_id)
    secrets = root / "secrets"
    secrets.write_text(_BROKEN_SECRETS if broken else "export PGAI_REPRO_VAR=fake-value\n", encoding="utf-8")
    secrets.chmod(0o600)
    bin_dir = tmp_path / "stub-bin"
    control_dir = tmp_path / "stub-control"
    install_claude_provider_stub(bin_dir, control_dir)

    result = _run_wake(root, "writer", _cron_env(home_dir, root, bin_dir))

    output = result.stdout + result.stderr
    if not broken:
        assert result.returncode == 0, output
        assert call_count(control_dir) == 1, output
        return
    assert result.returncode == 1, output
    assert "error:   wake_secrets.syntax_error" in output, output
    assert f"secrets file {secrets} has a bash syntax error at line 3 and was not sourced." in output, output
    assert call_count(control_dir) == 0, "a task was dispatched past the refused secrets file"
    batch_logs = glob.glob(str(root / "logs" / "agents" / "*.log"))
    for text in ("SECRETS-LINE-1-RAN", "fake-value", "if then"):
        assert text not in output, f"{text!r} printed by the wake"
        for log in batch_logs:
            assert text not in pathlib.Path(log).read_text(encoding="utf-8"), f"{text!r} in {log}"


# ---------------------------------------------------------------------------
# Criterion 3: a provider-safeguard refusal on the optional telemetry block
# is retried once and narrated; the wake completes with the task reaching
# its normal terminal state.
# ---------------------------------------------------------------------------


def test_safeguard_refusal_retries_once_and_task_reaches_normal_terminal_state(
    tmp_path: pathlib.Path,
) -> None:
    """A wake firing dispatches a WRITER task with the documentation-
    feedback telemetry block active (project.cfg [training]
    reasoning_trace=true, training_agents=writer). The provider stub
    stops the FIRST invocation with the provider's safeguard stop, leaving
    the task WORKING, and succeeds on the SECOND. Asserts: the wake firing exits 0, the task
    reaches DONE (its normal terminal state -- not BLOCKED, not left in
    WORKING), the wake log carries the verbatim provider error text, and
    the wake log carries the exact narration phrase "skipping trace
    injection: provider safeguard". Exactly two stub invocations occur --
    the retry fires exactly once, never a third attempt.

    This test caught a second genuine defect while under construction:
    provider_dispatch (provider_claude.sh) brackets its own CLI invocation
    with its own internal `set +e` / `set -e` pair. Because `set -e`/
    `set +e` are process-global flags in bash with no function-call
    scoping, provider_dispatch's trailing `set -e` silently reactivated
    errexit for every command running after it returned -- including the
    very next line, a provider_parse_output call that fails on any refused
    invocation by design. Under the reactivated errexit, that expected
    failure aborted the whole background watchdog subshell immediately,
    before the retry wrapper's own safeguard check
    (_wd_is_safeguard_refusal) ever ran -- so the retry could never fire
    for any real refusal, only for the mocked-away scenario a
    function-level unit test exercises. Fixed with a defensive `set +e`
    re-assertion in _wd_run_provider_and_capture_tokens
    (wake_driver_invoke.sh) immediately after the provider_dispatch call;
    see the inline comment at the fix site for the full mechanism.
    """
    project_name = "safeguard-retry"
    task_id = "WRITER-20260101-003-safeguard-retry"
    tmp_scratch = tmp_path / "kanban_scratch"
    root = tmp_path / "kanban_root"
    _build_kanban_root(
        root,
        project_name,
        tmp_scratch=tmp_scratch,
        queued_task_id=task_id,
        reasoning_trace=True,
        training_agents="writer",
    )

    bin_dir = tmp_path / "stub-bin"
    control_dir = tmp_path / "stub-control"
    install_claude_provider_stub(bin_dir, control_dir)
    set_stub_mode(control_dir, "safeguard-then-success")

    env = _clean_base_env()
    env["PGAI_AGENT_KANBAN_ROOT_PATH"] = str(root)
    # Bound the per-task watchdog well under the subprocess timeout -- the
    # stub completes near-instantly either way, this only guards against a
    # genuine hang turning into a long wait.
    env["MAX_TASK_SECONDS"] = "20"
    env["KILL_GRACE_SECONDS"] = "5"
    env["PATH"] = f"{bin_dir}{os.pathsep}{env.get('PATH', '')}"

    result = _run_wake(root, "writer", env)

    assert (
        result.returncode == 0
    ), f"wake firing exited {result.returncode}.\nstdout:\n{result.stdout}\nstderr:\n{result.stderr}"

    status_text = (root / "projects" / project_name / "tasks" / task_id / "status.md").read_text(encoding="utf-8")
    assert "## State\nDONE" in status_text, (
        f"Expected the task to reach its normal terminal state (DONE) after the "
        f"safeguard refusal was retried away.\nstatus.md:\n{status_text}"
    )

    log_text = _latest_batch_log(root)
    assert (
        log_text.count(SAFEGUARD_STOP_LINES[0]) == 2
    ), f"Expected the provider's stop and its verbatim copy in the wake log.\nlog:\n{log_text}"
    assert (
        "skipping trace injection: provider safeguard" in log_text
    ), f"Expected the exact skip narration phrase in the wake log.\nlog:\n{log_text}"

    assert call_count(control_dir) == 2, (
        f"Expected exactly two stub invocations (the refused first attempt, then "
        f"exactly one retry) -- got {call_count(control_dir)}."
    )


# ---------------------------------------------------------------------------
# Criterion 4: the per-firing identity header (CLI version + model) is
# present in the wake log, for a firing that finds work AND for a firing
# that finds none.
# ---------------------------------------------------------------------------


def test_identity_header_present_for_firing_with_and_without_work(tmp_path: pathlib.Path) -> None:
    """The PROVIDER-IDENTITY-LOG block in wake/claude.sh runs once per
    firing, unconditionally, before wake_common_preflight/wake_common_run
    -- so it fires whether or not the firing goes on to find any queued
    work. Two independent firings against two independent throwaway roots
    (never sharing queue state -- see docs/test-authoring-guidelines.md,
    Anti-pattern 3) each assert both the "provider CLI version:" and
    "model:" lines are present, with the exact values this fixture
    controls (the stub's --version banner and an explicit
    PGAI_WRITER_MODEL), in that firing's own wake log.
    """
    stub_version = "9.9.9 (Integration Test Stub)"
    model_name = "stub-model-x"

    bin_dir = tmp_path / "stub-bin"
    control_dir = tmp_path / "stub-control"
    install_claude_provider_stub(bin_dir, control_dir, version=stub_version)

    def _env_for(root: pathlib.Path) -> dict[str, str]:
        env = _clean_base_env()
        env["PGAI_AGENT_KANBAN_ROOT_PATH"] = str(root)
        env["PGAI_WRITER_MODEL"] = model_name
        env["MAX_TASK_SECONDS"] = "20"
        env["KILL_GRACE_SECONDS"] = "5"
        env["PATH"] = f"{bin_dir}{os.pathsep}{env.get('PATH', '')}"
        return env

    # --- Firing 1: finds no work (empty writer backlog) ---
    no_work_root = tmp_path / "kanban_root_no_work"
    _build_kanban_root(
        no_work_root, "identity-no-work", tmp_scratch=tmp_path / "kanban_scratch_no_work", queued_task_id=None
    )
    no_work_result = _run_wake(no_work_root, "writer", _env_for(no_work_root))
    assert no_work_result.returncode == 0, (
        f"no-work firing exited {no_work_result.returncode}.\n"
        f"stdout:\n{no_work_result.stdout}\nstderr:\n{no_work_result.stderr}"
    )
    no_work_log = _latest_batch_log(no_work_root)
    assert (
        f"provider CLI version: {stub_version}" in no_work_log
    ), f"Expected the CLI version line in the no-work firing's log.\nlog:\n{no_work_log}"
    assert (
        f"model: {model_name}" in no_work_log
    ), f"Expected the model line in the no-work firing's log.\nlog:\n{no_work_log}"

    # --- Firing 2: finds work (one queued WRITER task) ---
    work_task_id = "WRITER-20260101-004-identity-log"
    work_root = tmp_path / "kanban_root_work"
    _build_kanban_root(
        work_root, "identity-work", tmp_scratch=tmp_path / "kanban_scratch_work", queued_task_id=work_task_id
    )
    work_result = _run_wake(work_root, "writer", _env_for(work_root))
    assert work_result.returncode == 0, (
        f"work-found firing exited {work_result.returncode}.\n"
        f"stdout:\n{work_result.stdout}\nstderr:\n{work_result.stderr}"
    )
    work_log = _latest_batch_log(work_root)
    assert (
        f"provider CLI version: {stub_version}" in work_log
    ), f"Expected the CLI version line in the work-found firing's log.\nlog:\n{work_log}"
    assert (
        f"model: {model_name}" in work_log
    ), f"Expected the model line in the work-found firing's log.\nlog:\n{work_log}"

    status_text = (work_root / "projects" / "identity-work" / "tasks" / work_task_id / "status.md").read_text(
        encoding="utf-8"
    )
    assert "## State\nDONE" in status_text, (
        f"Expected the work-found firing to actually complete the queued task.\n" f"status.md:\n{status_text}"
    )


# ---------------------------------------------------------------------------
# Criterion 4: [providers] stack_in_system_prompt delivers the governance
# stack in the subagent system prompt.
# ---------------------------------------------------------------------------

_STACK_OPEN = "Your governance stack — "
_STACK_CLOSE = " — is already in your system prompt; do not read those files. The role file is your procedure."


@pytest.mark.parametrize(
    "stack, prompt_files",
    [("true", "true"), ("true", "false"), ("false", "true")],
    ids=["key-true-prompt-files", "key-true-argv", "key-false"],
)
def test_stack_key_hands_the_cli_the_stack_file_and_the_already_loaded_sentence(
    tmp_path: pathlib.Path, stack: str, prompt_files: str
) -> None:
    """A real writer wake with the key true writes <task dir>/logs/
    governance-stack.md from the stack files (the fallback list, then the
    project README), and the stub CLI sees
    --append-subagent-system-prompt-file followed by that path -- with the
    prompt in files or in argv -- and a prompt whose governance sentence
    says the stack is already in its system prompt. The batch log carries
    none of the stack's contents. With the key false: no stack file, no
    flag, and the read sentence."""
    project_name = "stack-delivery"
    task_id = "WRITER-20260101-005-stack-delivery"
    root = tmp_path / "kanban_root"
    _build_kanban_root(
        root,
        project_name,
        tmp_scratch=tmp_path / "kanban_scratch",
        queued_task_id=task_id,
        providers=f"stack_in_system_prompt = {stack}\nprompt_files = {prompt_files}\n",
    )
    stack_files = [root / name for name in ("DIRECTIVES.md", "OVERVIEW.md", "SOP-core.md", "README.md")]
    stack_files += [root / "roles" / "WRITER.md", root / "projects" / project_name / "README.md"]
    for path in stack_files:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"stack contents of {path.relative_to(root)}\n", encoding="utf-8")

    bin_dir = tmp_path / "stub-bin"
    control_dir = tmp_path / "stub-control"
    install_claude_provider_stub(bin_dir, control_dir)
    env = _clean_base_env()
    env["PGAI_AGENT_KANBAN_ROOT_PATH"] = str(root)
    env["MAX_TASK_SECONDS"] = "20"
    env["KILL_GRACE_SECONDS"] = "5"
    env["PATH"] = f"{bin_dir}{os.pathsep}{env.get('PATH', '')}"

    result = _run_wake(root, "writer", env)

    assert (
        result.returncode == 0
    ), f"wake firing exited {result.returncode}.\nstdout:\n{result.stdout}\nstderr:\n{result.stderr}"
    assert call_count(control_dir) == 1
    task_dir = root / "projects" / project_name / "tasks" / task_id
    assert "## State\nDONE" in (task_dir / "status.md").read_text(encoding="utf-8")
    stack_file = task_dir / "logs" / "governance-stack.md"
    argv = call_argv(control_dir, 1)
    prompt = call_prompt(control_dir, 1)
    log_text = _latest_batch_log(root)
    assert "stack contents of" not in log_text, f"stack contents leaked into the batch log:\n{log_text}"

    if stack == "false":
        assert not stack_file.exists()
        assert "--append-subagent-system-prompt-file" not in argv
        assert call_subagent_system_prompt(control_dir, 1) is None
        assert "Before starting, read the governance stack: " in prompt
        return

    expected = "".join(f"# File: {path}\n{path.read_text(encoding='utf-8')}" for path in stack_files)
    assert stack_file.read_text(encoding="utf-8") == expected
    flag_at = argv.index("--append-subagent-system-prompt-file")
    assert argv[flag_at + 1] == str(stack_file)
    assert call_subagent_system_prompt(control_dir, 1) == expected
    assert ("-p" in argv and argv[argv.index("-p") + 1] == prompt) == (prompt_files == "false")
    assert "read the governance stack" not in prompt
    sentence = next(line for line in prompt.splitlines() if line.startswith(_STACK_OPEN))
    assert sentence.endswith(_STACK_CLOSE)
    assert sentence.endswith(f"then your project README at {stack_files[-1]}{_STACK_CLOSE}")


# ---------------------------------------------------------------------------
# Criterion 4 (continued): a CLI that refuses the stack flag is retried once
# without it, and the rest of the batch dispatches with the key off; the
# canary memo is checked once per batch, as a warning.
# ---------------------------------------------------------------------------

_READ_OPEN = "Before starting, read the governance stack: "
_FALLBACK_ERROR = "error:   wake-driver-stack-flag-refused"


def _stack_root(tmp_path: pathlib.Path, project_name: str, task_ids: list[str]) -> pathlib.Path:
    """A kanban root with the key true and *task_ids* queued for the writer, in order."""
    root = tmp_path / "kanban_root"
    _build_kanban_root(
        root,
        project_name,
        tmp_scratch=tmp_path / "kanban_scratch",
        queued_task_id=task_ids[0],
        providers="stack_in_system_prompt = true\n",
    )
    tasks_dir = root / "projects" / project_name / "tasks"
    for task_id in task_ids[1:]:
        _write_stub_task(tasks_dir, task_id)
    lines = "".join(f"- [ ] {task_id} — stub task\n" for task_id in task_ids)
    (tasks_dir / "queues" / "writer_backlog.md").write_text(f"# writer backlog\n\n{lines}", encoding="utf-8")
    for name in ("DIRECTIVES.md", "OVERVIEW.md", "SOP-core.md", "README.md", "roles/WRITER.md"):
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(f"stack contents of {name}\n", encoding="utf-8")
    (root / "projects" / project_name / "README.md").write_text("stack contents of the project\n", encoding="utf-8")
    return root


def _stack_env(root: pathlib.Path, bin_dir: pathlib.Path) -> dict[str, str]:
    env = _clean_base_env()
    env["PGAI_AGENT_KANBAN_ROOT_PATH"] = str(root)
    env["MAX_TASK_SECONDS"] = "20"
    env["KILL_GRACE_SECONDS"] = "5"
    env["PATH"] = f"{bin_dir}{os.pathsep}{env.get('PATH', '')}"
    return env


def _batch_logs(root: pathlib.Path) -> list[str]:
    files = sorted(glob.glob(str(root / "logs" / "agents" / "writer-batch-*.log")))
    return [pathlib.Path(path).read_text(encoding="utf-8") for path in files]


def test_a_refused_stack_flag_is_retried_once_without_it_and_the_batch_runs_with_the_key_off(
    tmp_path: pathlib.Path,
) -> None:
    """A stub CLI that refuses the flag as an unknown option gets two calls
    for the first task -- with the flag, then without it and with the read
    sentence -- and the batch log one error contract naming the key. The
    second task of the batch gets one call with no flag, no stack file and
    the read sentence. A new batch reads the key from config again: its
    task's first call carries the flag."""
    project_name = "stack-fallback"
    first, second, third = (f"WRITER-20260101-00{n}-stack-fallback" for n in (6, 7, 8))
    root = _stack_root(tmp_path, project_name, [first, second])
    bin_dir = tmp_path / "stub-bin"
    control_dir = tmp_path / "stub-control"
    install_claude_provider_stub(bin_dir, control_dir)
    set_stub_mode(control_dir, "reject-stack-flag")
    tasks_dir = root / "projects" / project_name / "tasks"

    result = _run_wake(root, "writer", _stack_env(root, bin_dir))

    assert result.returncode == 0, f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"
    assert call_count(control_dir) == 3
    flagged = ["--append-subagent-system-prompt-file" in call_argv(control_dir, n) for n in (1, 2, 3)]
    assert flagged == [True, False, False]
    assert "already in your system prompt" in call_prompt(control_dir, 1)
    for n in (2, 3):
        assert _READ_OPEN in call_prompt(control_dir, n) and "already in your system prompt" not in call_prompt(
            control_dir, n
        )
    assert f"tasks/{first}/" in call_prompt(control_dir, 2) and f"tasks/{second}/" in call_prompt(control_dir, 3)
    assert (tasks_dir / first / "logs" / "governance-stack.md").exists()
    assert not (tasks_dir / second / "logs" / "governance-stack.md").exists()
    for task_id in (first, second):
        assert "## State\nDONE" in (tasks_dir / task_id / "status.md").read_text(encoding="utf-8")
    log_text = _latest_batch_log(root)
    lines = log_text.splitlines()
    assert [line for line in lines if line.startswith("error:   ")] == [_FALLBACK_ERROR], log_text
    message = lines[lines.index(_FALLBACK_ERROR) + 1]
    assert message.startswith("message: ") and "[providers] stack_in_system_prompt" in message
    assert "reads false for this dispatch" in log_text

    # A new batch: the key reads true again, so its task's first call carries the flag.
    _write_stub_task(tasks_dir, third)
    (tasks_dir / "queues" / "writer_backlog.md").write_text(
        f"# writer backlog\n\n- [x] {first} — stub task\n- [x] {second} — stub task\n- [ ] {third} — stub task\n",
        encoding="utf-8",
    )
    result = _run_wake(root, "writer", _stack_env(root, bin_dir))

    assert result.returncode == 0, f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"
    assert call_count(control_dir) == 5
    assert "--append-subagent-system-prompt-file" in call_argv(control_dir, 4)
    assert "--append-subagent-system-prompt-file" not in call_argv(control_dir, 5)
    assert "## State\nDONE" in (tasks_dir / third / "status.md").read_text(encoding="utf-8")


_CANARY_WARNING = "WARNING: [providers] stack_in_system_prompt is true but the subagent-prompt canary memo"


@pytest.mark.parametrize(
    "memo",
    [
        None,
        {"verdict": "FAIL", "cli_version": "2.1.251 (Claude Code)"},
        {"verdict": "PASS", "cli_version": "2.1.250 (Claude Code)"},
        {"verdict": "PASS", "cli_version": "2.1.251 (Claude Code)"},
    ],
    ids=["missing", "fail", "other-version", "pass"],
)
def test_the_canary_memo_is_checked_once_per_batch_and_the_dispatch_goes_ahead(
    tmp_path: pathlib.Path, memo: dict | None
) -> None:
    """With the key true, a canary memo that is missing, holds FAIL or names
    another CLI version than `claude --version` (the stub's 2.1.251) logs
    exactly one WARNING naming the memo and scripts/canary-subagent-prompt.sh
    for a batch of two tasks, and both still dispatch with the flag; a PASS
    memo for the installed version logs none."""
    project_name = "stack-canary"
    task_ids = [f"WRITER-20260101-0{n}-stack-canary" for n in (10, 11)]
    root = _stack_root(tmp_path, project_name, task_ids)
    memo_path = root / "logs" / "canary-subagent-prompt.json"
    if memo is not None:
        memo_path.write_text(json.dumps({**memo, "time": "2026-01-01T00:00:00Z", "reasons": []}), encoding="utf-8")
    bin_dir = tmp_path / "stub-bin"
    control_dir = tmp_path / "stub-control"
    install_claude_provider_stub(bin_dir, control_dir)

    result = _run_wake(root, "writer", _stack_env(root, bin_dir))

    assert result.returncode == 0, f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"
    assert call_count(control_dir) == 2
    assert all("--append-subagent-system-prompt-file" in call_argv(control_dir, n) for n in (1, 2))
    warnings = [line for line in _latest_batch_log(root).splitlines() if _CANARY_WARNING in line]
    if memo == {"verdict": "PASS", "cli_version": "2.1.251 (Claude Code)"}:
        assert warnings == []
        return
    assert len(warnings) == 1, warnings
    assert str(memo_path) in warnings[0]
    assert f"bash {root}/scripts/canary-subagent-prompt.sh" in warnings[0]
