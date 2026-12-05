"""
test_wake_cm_scripted.py
========================
The scripted-CM stage (team/scripts/lib/wake_cm_scripted.sh): the
kanban.cfg [release] scripted_cm key reader and the mark wd_prepare_task
(team/scripts/lib/wake_driver_prep.sh) sets on a scripted operation.

Coverage:
  - Key true: a CM task naming cm_operation open-rc or release with
    ## Workflow Type release or absent is marked with its operation;
    cancel-rc, open-doc, finalize, no operation line, a CM task of another
    workflow type and a non-CM task are not.
  - A HALT-AFTER file at project scope or at the kanban root keeps a
    scripted operation unmarked, and everything wd_prepare_task hands the
    dispatch (subagent, model, effort, reminder, README line) and the task
    files are byte-identical to the key-off run.
  - scripted_cm set only in project.cfg marks nothing; false, absent and
    empty mark nothing and say nothing; any other value marks nothing and
    logs exactly one warning per batch naming the key, the value and the
    accepted set, whose remedy is runnable and fixes the file.
  - The mark never outlives its task: a scripted task followed by an
    unscripted one in the same batch leaves the second unmarked, and a
    task that exits wd_prepare_task early carries no mark.
  - With the real prerequisite gate and the key true or false, a release
    task whose human-approval gate is WONT-DO (rejected) or BLOCKED is set
    WAITING, unmarked and undispatched; once the gate is DONE it prepares
    for dispatch (marked when the key is true).
  - The scripted run (wd_cm_scripted_run, the real wd_invoke_task's
    dispatch body for a marked task, with stub open-rc.sh / release.sh
    under the sandbox root and a failing claude stub on PATH): exits 0, 4,
    5, 6 and 7 leave the outcome table's state and never start the
    provider; the script gets its absolute path and the documented
    argument order from a working directory outside the root, and finds
    the chain's repo lock held, PGAI_TASK_ID, PGAI_AGENT_WAKE_ACTIVE=1 and
    the CM git boundary; with the watchdog armed or not it leaves
    logs/<op>.log, the dispatch ledger pair with the script's exit code,
    ## Model 'none (scripted)', the progress lines in order and the
    tokens.json script record; a script past the budget is stopped and
    the real wd_finalize_task blocks it per_task_timeout with no provider;
    with the key off or invalid the dispatch is the provider dispatch.
  - Finalize (the real wd_finalize_task): an exit-7 HALT block with a
    transient provider error in the batch log tail stays agent_unclassified
    owner CM, Needs Human yes, with no retry, while the same block and tail
    on an unmarked task is reclassified as before; a scripted task's
    ## Model 'none (scripted)' never draws the model-mismatch warning, from a
    script-only tokens.json or one an earlier agent dispatch wrote, and its
    finalize record matches an agent-run task's with the same final state.
  - The diagnosis dispatch: exits 1, 2 and 8 and a missing script start
    the provider exactly once, in the same body, with PGAI_CM_DIAGNOSIS=1
    in its environment (and not left exported after it), ## Model the
    resolved model, a prompt from the real _wd_build_task_prompt carrying
    the CM diagnosis reminder (no operation script is run; done once the
    state CM.md gives the exit is written with its cause, never the shared
    "script you invoked" sentence) plus one paragraph naming the command,
    exit code and log, and tokens.json holding the script entry
    then the provider's (provider claude, invocations 2); a diagnosis past
    the remaining budget takes the timeout path, per_task_timeout.
"""

from __future__ import annotations

import json
import pathlib
import subprocess
import textwrap

import pytest

from pgai_agent_kanban import task_status as ts
from pgai_agent_kanban.overwatch.block_record import load_block_record
from tests.fixtures.claude_provider_stub import (
    call_count,
    call_env,
    call_prompt,
    install_claude_provider_stub,
    set_stub_hang_seconds,
    set_stub_mode,
)
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env

# This file lives at team/tests/unit/; team/ is three parents up.
_TEAM_DIR = pathlib.Path(__file__).resolve().parent.parent.parent
_LIB = _TEAM_DIR / "scripts" / "lib"
# provenance-allowlist: synthetic fixture task IDs (test DATA the wake reads).
_CM_TASK_ID = "CM-20260101-001-scripted"
_CODER_TASK_ID = "CODER-20260101-002-scripted"
_PROJECT = "demo"


def _root(tmp_path: pathlib.Path, kanban_line: str | None = None, project_line: str | None = None) -> pathlib.Path:
    """A sandbox kanban root: kanban.cfg carries *kanban_line* under [release]
    and the project's project.cfg *project_line* (None: no such line)."""
    root = tmp_path / "root"
    project = root / "projects" / _PROJECT
    project.mkdir(parents=True, exist_ok=True)
    release = "" if kanban_line is None else f"[release]\n{kanban_line}\n"
    (root / "kanban.cfg").write_text(f"[providers]\nactive = claude\n{release}", encoding="utf-8")
    if project_line is not None:
        (project / "project.cfg").write_text(f"[project]\nname = {_PROJECT}\n[release]\n{project_line}\n")
    return root


def _task(root: pathlib.Path, task_id: str, role: str, readme_tail: str) -> pathlib.Path:
    task_dir = root / "projects" / _PROJECT / "tasks" / task_id
    task_dir.mkdir(parents=True, exist_ok=True)
    (task_dir / "README.md").write_text(
        f"# Task\n\n## Task ID\n{task_id}\n\n## Role\n{role}\n" + readme_tail, encoding="utf-8"
    )
    (task_dir / "status.md").write_text("# Status\n\n## State\nBACKLOG\n", encoding="utf-8")
    return task_dir


def _readme_tail(operation_line: str | None, workflow_type: str | None = None) -> str:
    tail = ""
    if workflow_type is not None:
        tail += f"\n## Workflow Type\n{workflow_type}\n"
    if operation_line is not None:
        tail += f"\n## Constraints\n- Keep it short.\n{operation_line}\n"
    return tail + "\n## Acceptance Criteria\n- [ ] cm_operation: release\n"


def _prepare_call(root: pathlib.Path, task_dir: pathlib.Path, agent: str) -> str:
    """Bash that runs wd_prepare_task for *task_dir* as the *agent* queue would,
    then prints every value the dispatch reads from it."""
    return textwrap.dedent(f"""\
        task_id='{task_dir.name}' task_readme='{task_dir / "README.md"}' task_status='{task_dir / "status.md"}'
        AGENT={agent} ACTIVE_PROVIDER=claude _CURRENT_PROJECT={_PROJECT} KANBAN_ROOT='{root}' _debug_gate=false
        TEAM_ROOT='{root}' PGAI_PROJECT_ROOT='{root / "projects" / _PROJECT}'
        role='' SUBAGENT='' selected_model='' model_source='' selected_effort='' effort_source=''
        task_debug_log='' LAST_TASK_FINAL_STATE='' role_reminder='' project_readme_line=''
        wd_prepare_task
        echo "mark=[$WD_CM_SCRIPTED_OPERATION]"
        if wd_cm_scripted_task_marked; then echo "asked=marked"; else echo "asked=unmarked"; fi
        echo "dispatch subagent=$SUBAGENT role=$role final=[$LAST_TASK_FINAL_STATE] model=[$selected_model]"
        echo "dispatch source=[$model_source] effort=[$selected_effort|$effort_source] log=[$task_debug_log]"
        echo "dispatch readme_line=[$project_readme_line]"
        printf 'dispatch reminder=%s\\n' "$role_reminder"
        """)


def _batch(root: pathlib.Path, *calls: str) -> subprocess.CompletedProcess:
    """One process -- one wake batch -- that loads root's kanban.cfg and runs *calls*."""
    home = root.parent / "home"
    home.mkdir(exist_ok=True)
    script = (
        textwrap.dedent(f"""\
        set -euo pipefail
        cd '{_TEAM_DIR}'
        log() {{ echo "[test] wake: $*" >&2; }}
        source '{_LIB}/config_loader.sh'
        load_config '{root / "kanban.cfg"}'
        source '{_LIB}/wake_readme_meta.sh'
        source '{_LIB}/wake_driver_prep.sh'
        get_state() {{ echo BACKLOG; }}
        transition_task_state() {{ :; }}
        resolve_role_effort() {{ echo '|none'; }}
        check_prerequisites() {{ return 0; }}
        mark_backlog() {{ :; }}
        """)
        + "\n".join(calls)
    )
    env = build_scrubbed_env(
        home_dir=home,
        extra_env={
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(root.parent / "temp"),
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(root),
        },
    )
    result = subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=60, env=env)
    assert result.returncode == 0, f"rc={result.returncode}\nstdout={result.stdout}\nstderr={result.stderr}"
    return result


def _marks(result: subprocess.CompletedProcess) -> list[str]:
    return [line for line in result.stdout.splitlines() if line.startswith("mark=")]


def _dispatch(result: subprocess.CompletedProcess) -> list[str]:
    return [line for line in result.stdout.splitlines() if line.startswith("dispatch ")]


def _key_warnings(stderr: str) -> list[str]:
    return [line for line in stderr.splitlines() if "WARNING" in line and "scripted_cm" in line]


def _prepare_one(
    tmp_path: pathlib.Path,
    kanban_line: str | None,
    readme_tail: str,
    *,
    role: str = "CM",
    agent: str = "cm",
    project_line: str | None = None,
) -> subprocess.CompletedProcess:
    root = _root(tmp_path, kanban_line, project_line)
    task_id = _CM_TASK_ID if role == "CM" else _CODER_TASK_ID
    task_dir = _task(root, task_id, role, readme_tail)
    return _batch(root, _prepare_call(root, task_dir, agent))


# ---------------------------------------------------------------------------
# Key true: what is a scripted operation
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "operation_line, workflow_type, expected",
    [
        ("- cm_operation: open-rc", None, "open-rc"),
        ("- cm_operation: release", None, "release"),
        ("- `cm_operation: release`", "release", "release"),
        ("* CM_Operation : open_rc", "Release", "open-rc"),
        ("- cm_operation: cancel-rc", None, ""),
        ("- cm_operation: open_doc", None, ""),
        ("- cm_operation: finalize", None, ""),
        (None, None, ""),
        ("- cm_operation: open-rc", "feature", ""),
        ("- cm_operation: release", "document", ""),
    ],
    ids=[
        "open-rc",
        "release",
        "release-workflow-release",
        "liberal-spelling",
        "cancel-rc",
        "open-doc",
        "finalize",
        "no-operation",
        "open-rc-feature-workflow",
        "release-document-workflow",
    ],
)
def test_key_true_marks_exactly_the_scripted_operations(
    tmp_path: pathlib.Path, operation_line: str | None, workflow_type: str | None, expected: str
) -> None:
    result = _prepare_one(tmp_path, "scripted_cm = true", _readme_tail(operation_line, workflow_type))

    assert _marks(result) == [f"mark=[{expected}]"], result.stdout
    assert ("asked=marked" if expected else "asked=unmarked") in result.stdout, result.stdout
    assert "dispatch subagent=cm role=CM final=[]" in result.stdout, result.stdout
    assert ("marked as scripted operation" in result.stderr) == bool(expected), result.stderr


def test_key_true_never_marks_a_non_cm_task(tmp_path: pathlib.Path) -> None:
    result = _prepare_one(
        tmp_path, "scripted_cm = true", _readme_tail("- cm_operation: release"), role="CODER", agent="coder"
    )

    assert _marks(result) == ["mark=[]"], result.stdout
    assert "dispatch subagent=coder role=CODER final=[]" in result.stdout, result.stdout


def test_a_task_that_exits_prepare_early_carries_no_mark(tmp_path: pathlib.Path) -> None:
    root = _root(tmp_path, "scripted_cm = true")
    task_dir = _task(root, _CM_TASK_ID, "CM", _readme_tail("- cm_operation: release"))

    result = _batch(
        root,
        _prepare_call(root, task_dir, "cm"),
        "get_state() { echo WAITING; }",
        _prepare_call(root, task_dir, "cm"),
    )

    assert _marks(result) == ["mark=[release]", "mark=[]"], result.stdout
    assert "final=[WAITING]" in result.stdout, result.stdout


def test_the_mark_does_not_outlive_its_task_in_one_batch(tmp_path: pathlib.Path) -> None:
    root = _root(tmp_path, "scripted_cm = true")
    scripted = _task(root, _CM_TASK_ID, "CM", _readme_tail("- cm_operation: open-rc"))
    agent_run = _task(root, "CM-20260101-003-finalize", "CM", _readme_tail("- cm_operation: finalize"))

    result = _batch(root, _prepare_call(root, scripted, "cm"), _prepare_call(root, agent_run, "cm"))

    assert _marks(result) == ["mark=[open-rc]", "mark=[]"], result.stdout


# ---------------------------------------------------------------------------
# A human-approval gate prerequisite, read by the real gate
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("kanban_line", ["scripted_cm = true", "scripted_cm = false"], ids=["scripted", "agent-run"])
@pytest.mark.parametrize("gate_state", ["WONT-DO", "BLOCKED", "DONE"], ids=["rejected", "blocked", "approved"])
def test_a_release_behind_an_approval_gate_waits_until_the_gate_is_done(
    tmp_path: pathlib.Path, kanban_line: str, gate_state: str
) -> None:
    root = _root(tmp_path, kanban_line)
    tasks = root / "projects" / _PROJECT / "tasks"
    gate_id = "HUMAN-APPROVE-v1.0.0-003"
    (tasks / gate_id).mkdir(parents=True)
    (tasks / gate_id / "status.md").write_text(f"# Status\n\n## State\n{gate_state}\n", encoding="utf-8")
    task_dir = _task(
        root, _CM_TASK_ID, "CM", f"\n## Prerequisites\n- {gate_id}\n" + _readme_tail("- cm_operation: release")
    )
    real_gate = textwrap.dedent(f"""\
        TASKS_ROOT='{tasks}'
        source '{_LIB}/wake_task_id_gate.sh'
        set_state() {{ echo "set_state=$2"; }}
        set_block() {{ :; }}
        normalize_status_file() {{ :; }}
        """)

    result = _batch(root, real_gate + _prepare_call(root, task_dir, "cm"))

    if gate_state == "DONE":
        assert "set_state=" not in result.stdout, result.stdout
        assert "final=[]" in result.stdout, result.stdout
        assert _marks(result) == [f"mark=[{'release' if kanban_line.endswith('true') else ''}]"], result.stdout
    else:
        assert "set_state=WAITING" in result.stdout, result.stdout
        assert "final=[WAITING]" in result.stdout, result.stdout
        assert _marks(result) == ["mark=[]"], result.stdout
        assert f"{gate_id}:{gate_state}" in result.stderr, result.stderr


# ---------------------------------------------------------------------------
# HALT-AFTER pending: dispatched to the agent exactly as with the key off
# ---------------------------------------------------------------------------


def _task_files(task_dir: pathlib.Path) -> dict[str, bytes]:
    return {path.name: path.read_bytes() for path in sorted(task_dir.iterdir()) if path.is_file()}


@pytest.mark.parametrize("scope", ["project", "root"])
@pytest.mark.parametrize("operation", ["open-rc", "release"])
def test_halt_after_pending_leaves_a_scripted_operation_to_the_agent(
    tmp_path: pathlib.Path, scope: str, operation: str
) -> None:
    tail = _readme_tail(f"- cm_operation: {operation}")

    off_root = _root(tmp_path / "off")
    off_task = _task(off_root, _CM_TASK_ID, "CM", tail)
    key_off = _batch(off_root, _prepare_call(off_root, off_task, "cm"))

    on_root = _root(tmp_path / "on", "scripted_cm = true")
    on_task = _task(on_root, _CM_TASK_ID, "CM", tail)
    halt_after = (on_root / "projects" / _PROJECT if scope == "project" else on_root) / "HALT-AFTER"
    halt_after.write_text("drain: rc\n", encoding="utf-8")
    halted = _batch(on_root, _prepare_call(on_root, on_task, "cm"))

    assert _marks(halted) == ["mark=[]"], halted.stdout
    assert [line.replace(str(on_root), "<ROOT>") for line in _dispatch(halted)] == [
        line.replace(str(off_root), "<ROOT>") for line in _dispatch(key_off)
    ]
    assert _task_files(on_task) == _task_files(off_task)
    assert f"not marked: a HALT-AFTER is pending at {halt_after}" in halted.stderr, halted.stderr


# ---------------------------------------------------------------------------
# The key: kanban-wide only, strict true|false, one warning per batch
# ---------------------------------------------------------------------------


def test_scripted_cm_in_project_cfg_alone_marks_nothing(tmp_path: pathlib.Path) -> None:
    result = _prepare_one(
        tmp_path, None, _readme_tail("- cm_operation: release"), project_line="scripted_cm = true"
    )

    assert _marks(result) == ["mark=[]"], result.stdout
    assert not _key_warnings(result.stderr), result.stderr


@pytest.mark.parametrize(
    "kanban_line",
    [None, "scripted_cm =", "scripted_cm = false"],
    ids=["absent", "empty", "false"],
)
def test_key_off_marks_nothing_silently(tmp_path: pathlib.Path, kanban_line: str | None) -> None:
    result = _prepare_one(tmp_path, kanban_line, _readme_tail("- cm_operation: release"))

    assert _marks(result) == ["mark=[]"], result.stdout
    assert "scripted" not in result.stderr, result.stderr


def _invalid_key_batch(tmp_path: pathlib.Path, value: str) -> tuple[pathlib.Path, subprocess.CompletedProcess]:
    root = _root(tmp_path, f"scripted_cm = {value}")
    first = _task(root, _CM_TASK_ID, "CM", _readme_tail("- cm_operation: open-rc"))
    second = _task(root, "CM-20260101-004-release", "CM", _readme_tail("- cm_operation: release"))
    return root, _batch(root, _prepare_call(root, first, "cm"), _prepare_call(root, second, "cm"))


@pytest.mark.parametrize("value", ["yes", "True", "on"])
def test_invalid_key_marks_nothing_and_warns_once_per_batch(tmp_path: pathlib.Path, value: str) -> None:
    root, result = _invalid_key_batch(tmp_path, value)

    assert _marks(result) == ["mark=[]", "mark=[]"], result.stdout
    warnings = _key_warnings(result.stderr)
    assert len(warnings) == 1, result.stderr
    assert f"[release] scripted_cm = '{value}'" in warnings[0], warnings
    assert "accepted: true|false" in warnings[0] and str(root / "kanban.cfg") in warnings[0], warnings


def test_invalid_key_remedy_is_runnable_and_fixes_the_file(tmp_path: pathlib.Path) -> None:
    root, result = _invalid_key_batch(tmp_path, "yes")
    remedy = _key_warnings(result.stderr)[0].split("Set it with: ", 1)[1]

    fixed = subprocess.run(["bash", "-c", remedy], capture_output=True, text=True, timeout=20)
    task_dir = root / "projects" / _PROJECT / "tasks" / _CM_TASK_ID
    reloaded = _batch(root, _prepare_call(root, task_dir, "cm"))

    assert fixed.returncode == 0, fixed.stderr
    assert "scripted_cm = false" in (root / "kanban.cfg").read_text(encoding="utf-8")
    assert _marks(reloaded) == ["mark=[]"] and not _key_warnings(reloaded.stderr), reloaded.stderr


# ---------------------------------------------------------------------------
# The scripted run: wd_invoke_task's dispatch body for a marked task
# ---------------------------------------------------------------------------

_VERSION = "v1.2.0"
_RUN_MODEL = "claude-sonnet-4-6"
# The wake's git-boundary shim directory (wd_install_git_boundary_guard), never on a CM script's PATH.
_GUARD_DIR = _TEAM_DIR / "scripts" / "wake" / "git-guard"
# A probe line the stub scripts write: the repo lock, task id, wake flag, role and git boundary.
_PROBE = (
    'if flock -n "$LOCK_FILE" true 2>/dev/null; then lock=free; else lock=held; fi\n'
    'echo "lock=${lock} task=${PGAI_TASK_ID:-} wake=${PGAI_AGENT_WAKE_ACTIVE:-} role=${PGAI_AGENT_ROLE:-}'
    f' guard=$([[ ":$PATH:" == *":{_GUARD_DIR}:"* ]] && echo on || echo off)'
    ' local_only=${PGAI_GIT_LOCAL_ONLY:-unset} cwd=$PWD" >> "$PROBE_FILE"\n'
)


def _stub_script(root: pathlib.Path, task_dir: pathlib.Path, exit_code: int, *, sleep: int = 0) -> str:
    """A stand-in open-rc.sh / release.sh: records its argv and the probe,
    leaves what the real script leaves for *exit_code*, then exits with it."""
    status = task_dir / "status.md"
    halt = root / "projects" / _PROJECT / "HALT"
    effects = {
        4: f"sed -i '/^## State$/{{n;s/.*/WAITING/}}' '{status}'\n",
        5: f"sed -i '/^## State$/{{n;s/.*/WONT-DO/}}' '{status}'\n",
        6: "echo 'tag already on the remote; operator inbox entry INBOX-12 written'\n",
        7: (
            "echo '[cm-release] HALT'\n"
            f"printf '# error:   release.fixture_halt\\n# message: the fixture stopped the release\\n"
            f"# remedy:  rm {halt}\\n' > '{halt}'\n"
        ),
    }
    return (
        "#!/usr/bin/env bash\n"
        f"LOCK_FILE='{root / 'repo.lock'}' PROBE_FILE='{task_dir.parent / 'probe.txt'}'\n"
        f"printf '%s\\n' \"$0\" \"$@\" > '{task_dir.parent / 'argv.txt'}'\n"
        + _PROBE
        + "echo \"$(basename \"$0\") ran\"\n"
        + (f"sleep {sleep}\n" if sleep else "")
        + effects.get(exit_code, "")
        + f"exit {exit_code}\n"
    )


class _Scripted:
    """A sandbox root with a scripted-operation CM task, stub CM scripts, a
    claude stub on PATH and a runner for the real wd_invoke_task."""

    def __init__(self, tmp_path: pathlib.Path, operation: str, exit_code: int, *, key: str = "true", sleep: int = 0):
        self.root = _root(tmp_path, f"scripted_cm = {key}")
        self.operation = operation
        tail = f"\n## Release Version\n{_VERSION}\n" + _readme_tail(f"- cm_operation: {operation}")
        self.task_dir = _task(self.root, _CM_TASK_ID, "CM", tail)
        (self.task_dir / "status.md").write_text(
            f"# Status\n\n## Task\n{_CM_TASK_ID}\n\n## Role\nCM\n\n## State\nBACKLOG\n\n## Summary\nnone\n\n"
            "## Artifacts\nnone\n\n## Blockers\nnone\n\n## Needs Human\nno\n\n## Next Recommended Step\nnone\n",
            encoding="utf-8",
        )
        for sub in ("logs", "artifacts"):
            (self.task_dir / sub).mkdir()
        cm = self.root / "scripts" / "cm"
        cm.mkdir(parents=True)
        for name in ("open-rc.sh", "release.sh"):
            (cm / name).write_text(_stub_script(self.root, self.task_dir, exit_code, sleep=sleep), encoding="utf-8")
            (cm / name).chmod(0o755)
        self.control = tmp_path / "stub-control"
        self.stub_env = install_claude_provider_stub(tmp_path / "stub-bin", self.control)
        set_stub_mode(self.control, "fail")
        self.outside = tmp_path / "elsewhere"
        self.outside.mkdir()
        self.log = tmp_path / "wake.log"
        self.log.write_text("", encoding="utf-8")

    @property
    def status(self) -> str:
        return (self.task_dir / "status.md").read_text(encoding="utf-8")

    def section(self, heading: str) -> str:
        return (ts.read_section(self.status, heading) or "").strip()

    def ledger(self) -> list[dict]:
        text = (self.task_dir / "logs" / "dispatch.jsonl").read_text(encoding="utf-8")
        return [json.loads(line) for line in text.splitlines()]

    @property
    def tokens(self) -> dict:
        return json.loads((self.task_dir / "artifacts" / "tokens.json").read_text(encoding="utf-8"))

    def probe(self) -> str:
        return (self.task_dir.parent / "probe.txt").read_text(encoding="utf-8")

    def argv(self) -> list[str]:
        return (self.task_dir.parent / "argv.txt").read_text(encoding="utf-8").splitlines()

    def run(self, *, budget: int = 60, finalize: bool = False, before_finalize: str = "") -> str:
        """Prepare-free dispatch: mark the task and set its reminder as
        wd_prepare_task would, hold the chain's repo lock, cd outside the root
        and run wd_invoke_task, whose prompt the real _wd_build_task_prompt
        builds (then, with *finalize*, the bash *before_finalize* and the real
        wd_finalize_task, its model-mismatch narration included). Returns the
        harness stdout."""
        status = self.task_dir / "status.md"
        finalize_call = textwrap.dedent(f"""\
            source '{_LIB}/wake_lifecycle.sh'
            source '{_LIB}/wake_provider_pause.sh'
            source '{_LIB}/wake_reconcile_sweeps.sh'
            source '{_LIB}/wake_driver_finalize.sh'
            metrics_rollup_refresh_for_task() {{ :; }}
            pgai_lock_reverify_or_narrate() {{ return 0; }}
            wake_bracket_post_session() {{ :; }}
            teardown_task_worktree() {{ :; }}
            role=CM; _debug_gate=false; _task_worktree_path=''; _task_feature_branch=''; _task_source_branch=''
            _canonical_dev_tree_path=''; _park_resting_branch=''; task_debug_log=''
            {before_finalize}
            wd_finalize_task
            echo "FINAL=$LAST_TASK_FINAL_STATE"
            """) if finalize else ""
        script = textwrap.dedent(f"""\
            set -uo pipefail
            export SCRIPT_DIR='{_TEAM_DIR}/scripts/wake' AGENT=cm ACTIVE_PROVIDER=claude
            source '{_LIB}/ini_parser.sh'
            source '{_LIB}/config_loader.sh'
            load_config '{self.root / "kanban.cfg"}'
            source '{_LIB}/temp.sh'
            source '{_LIB}/wake_task_budget.sh'
            source '{_LIB}/provider_claude.sh'
            source '{_LIB}/overwatch_protocol.sh'
            source '{_LIB}/wake_task_state.sh'
            source '{_LIB}/wake_guard_wiring.sh'
            source '{_LIB}/read_order.sh'
            source '{_LIB}/wake_driver_prep.sh'
            source '{_LIB}/wake_driver_invoke.sh'
            log() {{ printf '[%s] wake(%s): %s\\n' "$(date -Iseconds)" "$AGENT" "$*" >> "$LOG_FILE"; }}
            get_release_state_field() {{ return 1; }}
            mark_backlog() {{ :; }}
            task_finalize_record_clear() {{ :; }}
            wake_bracket_pre_dispatch() {{ :; }}
            provider_dispatch_refused() {{ return 1; }}
            pp_project_root() {{ echo '{self.root / "projects" / _PROJECT}'; }}
            pp_tasks_dir() {{ echo '{self.task_dir.parent}'; }}
            pp_integration_tests() {{ echo off; }}
            wake_bracket_compute_temp_subtree() {{ echo '{self.root.parent / "temp"}'; }}
            _resolve_training_gate() {{ echo false; }}
            _debug_gate=false; project_readme_line=''; _task_worktree_path=''; _task_feature_branch=''
            role_reminder="$(wd_role_reminder cm {self.operation})"
            KANBAN_ROOT='{self.root}'; TEAM_ROOT='{self.root}'; _CURRENT_PROJECT={_PROJECT}; LOG_FILE='{self.log}'
            task_id={_CM_TASK_ID}; task_dir='{self.task_dir}'; task_readme='{self.task_dir / "README.md"}'
            task_status='{status}'; task_log_dir='{self.task_dir}/logs'; task_artifact_dir='{self.task_dir}/artifacts'
            role=CM; SUBAGENT=cm; selected_model={_RUN_MODEL}; model_source=test; selected_effort=''; effort_source=''
            _sweep_canonical_tree=''; LAST_TASK_FINAL_STATE=''
            _task_timeout_budget_seconds={budget}; MAX_TASK_SECONDS={budget}; KILL_GRACE_SECONDS=5
            exec {{_project_lock_fd}}>'{self.root / "repo.lock"}'; flock -x "$_project_lock_fd"
            _project_lock_file='{self.root / "repo.lock"}'
            wd_cm_scripted_mark_task CM cm {self.operation} "$task_readme" '{self.root / "projects" / _PROJECT}' \\
              "$KANBAN_ROOT" "$task_id"
            cd '{self.outside}'
            wd_invoke_task
            echo "AGENT_EXIT=$agent_exit KILLED=$_task_killed DIAGNOSIS=${{PGAI_CM_DIAGNOSIS:-unset}}"
            {finalize_call}
            """)
        env = build_scrubbed_env(
            home_dir=self.root.parent / "home",
            extra_env={
                **self.stub_env,
                "PGAI_AGENT_KANBAN_TEMP_DIR": str(self.root.parent / "temp"),
                "PGAI_AGENT_KANBAN_ROOT_PATH": str(self.root),
                "CLAUDE_CONFIG_DIR": str(self.root.parent / "claude-home"),
            },
        )
        (self.root.parent / "home").mkdir(exist_ok=True)
        result = subprocess.run(
            ["bash", "-c", script], capture_output=True, text=True, timeout=120, env=env, cwd=_TEAM_DIR
        )
        assert result.returncode == 0, f"rc={result.returncode}\nstdout={result.stdout}\nstderr={result.stderr}"
        return result.stdout


_OUTCOMES = [(0, "DONE"), (4, "WAITING"), (5, "WONT-DO"), (6, "DONE"), (7, "BLOCKED")]


@pytest.mark.parametrize("operation", ["open-rc", "release"])
@pytest.mark.parametrize(("exit_code", "state"), _OUTCOMES, ids=[str(code) for code, _ in _OUTCOMES])
def test_each_recorded_exit_leaves_the_outcome_tables_state_and_never_starts_the_provider(
    tmp_path: pathlib.Path, operation: str, exit_code: int, state: str
) -> None:
    run = _Scripted(tmp_path, operation, exit_code)

    out = run.run()

    assert f"AGENT_EXIT={exit_code} KILLED=false" in out, out
    assert run.section("State") == state, run.status
    assert call_count(run.control) == 0, "the failing provider shim was started"
    assert run.section("Model") == "none (scripted)", run.status
    assert run.section("Summary").startswith("Agent: CM (scripted by the wake), Model: none."), run.status
    if exit_code == 7:
        assert run.section("Needs Human") == "yes" and run.section("Blocked By Agent") == "HUMAN", run.status
        assert "release.fixture_halt" in run.section("Blockers"), run.status
        record = load_block_record(run.task_dir / "status.md")
        assert record is not None and (record.reason_code, record.owner_role) == ("agent_unclassified", "CM")
    if exit_code == 6:
        assert "INBOX-12" in run.section("Summary"), run.status


@pytest.mark.parametrize("operation", ["open-rc", "release"])
def test_the_script_gets_its_absolute_path_the_documented_arguments_and_the_task_environment(
    tmp_path: pathlib.Path, operation: str
) -> None:
    run = _Scripted(tmp_path, operation, 0)

    run.run()

    script = str(run.root / "scripts" / "cm" / f"{operation}.sh")
    if operation == "open-rc":
        assert run.argv() == [script, "--project", _PROJECT, "--detailed-exit", _VERSION, _CM_TASK_ID]
    else:
        assert run.argv() == [script, "--project", _PROJECT, "--detailed-exit"]
    assert run.probe().split() == [
        "lock=held",
        f"task={_CM_TASK_ID}",
        "wake=1",
        "role=cm",
        "guard=off",
        "local_only=unset",
        f"cwd={run.outside}",
    ]


@pytest.mark.parametrize("budget", [60, 0], ids=["watchdog", "no-timeout"])
def test_the_run_leaves_its_log_ledger_model_progress_and_tokens_records(tmp_path: pathlib.Path, budget: int) -> None:
    run = _Scripted(tmp_path, "release", 6)

    run.run(budget=budget)

    log = (run.task_dir / "logs" / "release.log").read_text(encoding="utf-8")
    assert "release.sh ran" in log and "[scripted-run] release exit=6" in log, log
    ledger = run.ledger()
    assert [record["event"] for record in ledger] == ["dispatched", "returned"], ledger
    assert ledger[1]["exit_code"] == 6 and ledger[1]["session_ids"] == [], ledger
    assert ledger[0].get("session_id") is None, ledger
    progress = (run.task_dir / "logs" / "progress.log").read_text(encoding="utf-8").splitlines()
    kinds = [line.split(" ", 2)[1] for line in progress]
    assert kinds == ["scripted", "command:", "exit:", "outcome:"], progress
    tokens = run.tokens
    assert tokens["provider"] == "script" and tokens["agent"] == "cm" and tokens["invocations"] == 1, tokens
    assert tokens["total_cost_usd"] == 0.0 and isinstance(tokens["total_cost_usd"], float), tokens
    assert [(d["provider"], d["session_id"], d["exit_code"]) for d in tokens["dispatches"]] == [("script", None, 6)]


def test_a_run_past_the_budget_is_stopped_and_blocks_per_task_timeout_with_no_provider(
    tmp_path: pathlib.Path,
) -> None:
    run = _Scripted(tmp_path, "open-rc", 0, sleep=60)

    out = run.run(budget=2, finalize=True)

    assert "AGENT_EXIT=124 KILLED=true" in out and "FINAL=BLOCKED" in out, out
    assert run.section("State") == "BLOCKED", run.status
    record = load_block_record(run.task_dir / "status.md")
    assert record is not None and record.reason_code == "per_task_timeout", run.status
    assert call_count(run.control) == 0, "the provider was started after the timeout"
    assert run.section("Model") == "none (scripted)", run.status
    progress = (run.task_dir / "logs" / "progress.log").read_text(encoding="utf-8")
    assert "exit: open-rc exited 124" in progress and "outcome: timeout" in progress, progress
    assert run.tokens["dispatches"][0]["killed"] is True, run.tokens
    assert run.ledger()[-1]["exit_code"] == 124, run.ledger()


# A provider error line the agent-block transient check reads as transient (wake_agent_block_scan.sh).
_TRANSIENT_TAIL = "API Error: 529 overloaded_error"


@pytest.mark.parametrize("marked", [True, False], ids=["scripted", "agent-run"])
def test_a_scripted_halt_block_is_not_reclassified_by_a_transient_log_tail(
    tmp_path: pathlib.Path, marked: bool
) -> None:
    run = _Scripted(tmp_path, "release", 7)
    # Unmarked stands in for an agent-run CM task left in the same BLOCKED state with the same log tail.
    unmark = "" if marked else "WD_CM_SCRIPTED_OPERATION=''; "
    tail = f"{unmark}printf '%s\\n' '{_TRANSIENT_TAIL}' >> \"$LOG_FILE\""

    out = run.run(finalize=True, before_finalize=tail)

    assert "AGENT_EXIT=7 KILLED=false" in out and "FINAL=BLOCKED" in out, out
    assert call_count(run.control) == 0, "a provider was started for the HALT block"
    record = load_block_record(run.task_dir / "status.md")
    assert record is not None, run.status
    if not marked:
        assert record.reason_code == "transient_api_error", run.status
        return
    assert (record.reason_code, record.owner_role) == ("agent_unclassified", "CM"), run.status
    assert run.section("State") == "BLOCKED", run.status
    assert run.section("Needs Human") == "yes" and run.section("Blocked By Agent") == "HUMAN", run.status
    assert "release.fixture_halt" in run.section("Blockers"), run.status
    assert run.section("Transient Retry") in ("", "none"), run.status
    assert "reclassified transient_api_error" not in run.log.read_text(encoding="utf-8")


# An earlier agent dispatch's usage, merged into tokens.json before the scripted run.
_AGENT_USAGE = {
    "provider": "claude",
    "agent": "cm",
    "invocations": 1,
    "total_cost_usd": 0.5,
    "model_usage": {_RUN_MODEL: {"input_tokens": 10, "output_tokens": 900, "cost_usd": 0.5}},
}


@pytest.mark.parametrize("earlier_usage", [False, True], ids=["script-only", "after-an-agent-dispatch"])
def test_a_scripted_model_stamp_finalizes_without_a_mismatch_warning_like_an_agent_run_task(
    tmp_path: pathlib.Path, earlier_usage: bool
) -> None:
    scripted = _Scripted(tmp_path / "scripted", "release", 0)
    if earlier_usage:
        (scripted.task_dir / "artifacts" / "tokens.json").write_text(json.dumps(_AGENT_USAGE), encoding="utf-8")
    agent = _Scripted(tmp_path / "agent", "release", 0)
    # The agent-run baseline: unmarked, its model stamped and a tokens.json naming another model, so the
    # narration it runs is seen to warn.
    agent_tokens = agent.task_dir / "artifacts" / "tokens.json"
    other = tmp_path / "other-model-tokens.json"
    other.write_text(json.dumps({**_AGENT_USAGE, "model_usage": {"other-model": {"output_tokens": 5}}}))
    restamp = f"WD_CM_SCRIPTED_OPERATION=''; stamp_model_field \"$task_status\" {_RUN_MODEL}; "
    restamp += f"cp '{other}' '{agent_tokens}'"

    scripted_out = scripted.run(finalize=True)
    agent_out = agent.run(finalize=True, before_finalize=restamp)

    assert "FINAL=DONE" in scripted_out and "FINAL=DONE" in agent_out, scripted_out + agent_out
    assert scripted.section("Model") == "none (scripted)", scripted.status
    assert "model mismatch" not in scripted.log.read_text(encoding="utf-8")
    assert "model mismatch for task" in agent.log.read_text(encoding="utf-8"), "the narration did not run"
    records = []
    for run in (scripted, agent):
        text = (run.task_dir / "logs" / "finalize.record").read_text(encoding="utf-8")
        records.append({key: value for key, _, value in (line.partition("=") for line in text.splitlines())})
    assert records[0].keys() == records[1].keys() and records[0]["final_state"] == records[1]["final_state"] == "DONE"


# The sentence the agent-run CM reminders open with; a diagnosis dispatch's prompt never carries it.
_CM_DONE_RULE = "DONE means the script you invoked exited 0 and the intended state change happened."
# The whole reminder a diagnosis dispatch carries (wd_role_reminder cm diagnosis).
_CM_DIAGNOSIS_RULE = (
    "A diagnosis runs no operation script: the wake already ran it and recorded its exit. A diagnosis is done when"
    " the state CM.md gives that exit is written to status.md with its cause in ## Summary, without running an"
    " operation script."
)
# (operation, the script's exit -- None: no script at the path -- and the budget: 0 runs the body unwatched).
_DIAGNOSED = [("release", 1, 60), ("release", 2, 60), ("release", 8, 0), ("release", None, 60), ("open-rc", 1, 0)]


@pytest.mark.parametrize(
    ("operation", "exit_code", "budget"),
    _DIAGNOSED,
    ids=[f"{op}-{code or 'missing'}-{'watchdog' if budget else 'no-timeout'}" for op, code, budget in _DIAGNOSED],
)
def test_an_exit_the_wake_does_not_record_starts_one_diagnosis_dispatch(
    tmp_path: pathlib.Path, operation: str, exit_code: int | None, budget: int
) -> None:
    run = _Scripted(tmp_path, operation, exit_code or 0)
    script = run.root / "scripts" / "cm" / f"{operation}.sh"
    if exit_code is None:
        script.unlink()
    code = 127 if exit_code is None else exit_code

    out = run.run(budget=budget)

    assert call_count(run.control) == 1, out
    assert call_env(run.control, 1).get("PGAI_CM_DIAGNOSIS") == "1"
    assert "AGENT_EXIT=1 KILLED=false DIAGNOSIS=unset" in out, out
    prompt = call_prompt(run.control, 1)
    assert "Default to ship" not in prompt and "Before running open-rc.sh" not in prompt, prompt
    assert _CM_DONE_RULE not in prompt and "script you invoked" not in prompt, prompt
    # The reminder is the diagnosis reminder, then the one paragraph, which ends the prompt.
    assert _CM_DIAGNOSIS_RULE + "\n\n" in prompt, prompt
    paragraph = prompt.split(_CM_DIAGNOSIS_RULE + "\n\n", 1)[1].rstrip("\n")
    assert paragraph.startswith("Diagnosis dispatch: ") and "\n" not in paragraph, prompt
    log = run.task_dir / "logs" / f"{operation}.log"
    for named in (f"Command: {script} --project {_PROJECT} --detailed-exit", f"Exit code: {code}.", f"Log: {log}."):
        assert named in paragraph, paragraph
    assert "record the task's state" in paragraph and "Do not run open-rc.sh or release.sh" in paragraph, paragraph
    assert run.section("Model") == _RUN_MODEL, run.status
    assert "outcome: diagnose" in (run.task_dir / "logs" / "progress.log").read_text(encoding="utf-8")
    tokens = run.tokens
    assert tokens["invocations"] == 2 and tokens["provider"] == "claude", tokens
    assert [(d["provider"], d["exit_code"]) for d in tokens["dispatches"]] == [("script", code), ("claude", 1)], tokens
    ledger = run.ledger()
    assert ledger[-1]["exit_code"] == 1 and len(ledger[-1]["session_ids"]) == 1, ledger
    assert ledger[0]["session_id"] == ledger[-1]["session_ids"][0], ledger


def test_a_diagnosis_past_the_remaining_budget_takes_the_timeout_path(tmp_path: pathlib.Path) -> None:
    run = _Scripted(tmp_path, "release", 1)
    set_stub_mode(run.control, "hang")
    set_stub_hang_seconds(run.control, 60)

    out = run.run(budget=10, finalize=True)

    assert call_count(run.control) == 1, out
    assert "AGENT_EXIT=124 KILLED=true" in out and "FINAL=BLOCKED" in out, out
    record = load_block_record(run.task_dir / "status.md")
    assert record is not None and record.reason_code == "per_task_timeout", run.status
    assert run.section("Model") == _RUN_MODEL, run.status
    assert "exit: release exited 1" in (run.task_dir / "logs" / "progress.log").read_text(encoding="utf-8")
    assert [(d["provider"], d["killed"]) for d in run.tokens["dispatches"]] == [("script", False), ("claude", True)]


@pytest.mark.parametrize("key", ["false", "yes"])
def test_with_the_key_off_or_invalid_the_dispatch_is_the_provider_dispatch(tmp_path: pathlib.Path, key: str) -> None:
    run = _Scripted(tmp_path, "release", 0, key=key)

    run.run()

    assert call_count(run.control) == 1
    assert run.section("Model") == _RUN_MODEL, run.status
    assert not (run.task_dir / "logs" / "release.log").exists()
    assert not (run.task_dir.parent / "argv.txt").exists()
