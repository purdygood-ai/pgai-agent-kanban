"""
test_wake_driver_prompt_files.py
================================
Unit tests for the prompt-file delivery stage (team/scripts/lib/
wake_driver_prompt_files.sh) and the provider side of it in
team/scripts/lib/provider_claude.sh and team/scripts/lib/provider_codex.sh.

Each dispatch runs the real chain in one bash process: config_loader.sh
loads a throwaway kanban.cfg, wake_driver_invoke.sh (which sources the
prompt and prompt-file stages) and provider_claude.sh are sourced, the real
_wd_build_task_prompt composes the body, the body the builder left in
``prompt`` is written to a file right there (the capture the comparisons use),
and _wd_run_provider_with_telemetry_safeguard_retry runs provider_dispatch
against the ``claude`` stub (tests/fixtures/claude_provider_stub.py), which
records its argv, its stdin and every prompt file the hand-over names.

  - Key on: the joined prompt files are the captured body byte for byte;
    each part is at most 40,000 bytes and 1,500 lines and breaks at a line
    end; argv stays under 4,096 bytes; stdin is /dev/null; the -p text is
    the dispatch_prompt hand-over for the parts and the status file; each
    call carries a fresh --session-id that is a UUID and adds one line to
    dispatch-sessions.txt.
  - A safeguard retry writes files without the documentation-feedback
    block and leaves no part of the first call's files behind.
  - The batch log grows by the same amount for a 1 KB and a 140 KB body
    once paths and the prompt: line's figures are normalised; no
    200-byte run of the body reaches it (paths under tmp_path masked in
    both); the prompt: line does.
  - Key false: the argv and the batch log match goldens captured before
    prompt-file delivery existed, stdin is /dev/null, and no prompt file or
    session ids file is written.
  - Prompt folder unwritable: a body under 120,000 bytes goes in argv
    exactly as the key false sends it, a body of 120,000 bytes or more fails
    the call without starting the provider and the next task is still
    served; either way the batch log carries one error contract naming the
    folder and the OS error, and nothing marks a refusal or writes a HALT.
  - Codex (the ``codex`` stub, tests/fixtures/codex_provider_stub.py, which
    also records the bytes on its stdin): key on, the body arrives on stdin
    byte for byte, argv ends with ``-`` and stays under 4,096 bytes, no body
    text reaches the batch log and each call adds a line to
    dispatch-sessions.txt that names the call's stream thread id once it
    ends; a safeguard stop on its stderr with the task still
    WORKING gets one more call without the block, stop wording in the body or
    the argv dump gets none. Key false: the argv and the batch log match
    goldens captured from argv delivery, stdin is /dev/null.
  - The dispatched agent's environment, for either provider, carries none of
    the [wake] names only the wake's own pass reads (FETCH_EVERY_PASS,
    IDLE_FULL_PASS_MINUTES, REMOTE_TIMEOUT_SECONDS) and every other [wake]
    export; the wake shell still exports all of them after the call.
  - The provider CLI, either one, starts in the task's worktree although
    the wake runs from the dev tree, and in the task folder for a task with
    no worktree; the prompt files it is handed are absolute paths.
  - With no selected model and a provider output naming none, tokens.json
    records the model as ``unknown`` on one line and the batch log carries
    no "mapped model shortname" line.

The code-graph paragraph (carrying a synthetic pack), the temp-subtree
resolver and the training gate are stubbed: their own tests cover them.
Paths under tmp_path read as <TMP> and timestamps as <TS> in the goldens.
"""

from __future__ import annotations

import dataclasses
import json
import pathlib
import re
import uuid

import pytest

from pgai_agent_kanban.lib.dispatch_prompt import handover_text
from tests.fixtures.claude_provider_stub import (
    SAFEGUARD_STOP_LINES,
    call_count,
    call_prompt,
    install_claude_provider_stub,
    set_stub_mode,
    set_stub_stop,
)
from tests.fixtures.codex_provider_stub import install_codex_provider_stub, stub_thread_id
from tests.unit.shell_harness import run_bash

_TEAM_DIR = pathlib.Path(__file__).resolve().parents[2]
_LIB = _TEAM_DIR / "scripts" / "lib"
_GOLDEN_DIR = _TEAM_DIR / "tests" / "fixtures" / "golden"
_TASK = "CODER-20260101-001-prompt-body"
_PROJECT = "sample"
_FEEDBACK_HEADING = "## Documentation Feedback (documentation-feedback mode)"
_TS_RE = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:[+-]\d\d:\d\d|Z)")

# provider -> the model the harness pins, so no provider reads a host config
_MODELS = {"claude": "claude-opus-5-5", "codex": "gpt-5.3-codex"}

# case name -> (verbose block on, documentation-feedback block on)
_CASES = {
    "plain": (False, False),
    "verbose": (True, False),
    "feedback": (False, True),
    "verbose_feedback": (True, True),
}


@dataclasses.dataclass
class Dispatch:
    """What one harness run left behind."""

    tmp: pathlib.Path
    task_dir: pathlib.Path
    control: pathlib.Path
    log_text: str
    body: bytes
    stdout: str

    @property
    def logs(self) -> pathlib.Path:
        return self.task_dir / "logs"

    def argv(self, n: int) -> list[str]:
        """Call *n*'s argv, rebuilt from the stub's dump (an argument may span lines)."""
        args: list[str] = []
        for line in (self.control / f"call-{n}-argv.txt").read_text(encoding="utf-8").split("\n"):
            match = re.match(r"argv\[(\d+)\]=(.*)", line)
            if match and int(match.group(1)) == len(args):
                args.append(match.group(2))
            elif args:
                args[-1] += "\n" + line
        if args:
            args[-1] = args[-1].removesuffix("\n")
        return args

    def prompt_parts(self) -> list[pathlib.Path]:
        """The prompt files on disk, in part order."""
        parts = [self.logs / "dispatch-prompt.md"]
        n = 2
        while (self.logs / f"dispatch-prompt.{n}.md").exists():
            parts.append(self.logs / f"dispatch-prompt.{n}.md")
            n += 1
        return [p for p in parts if p.exists()]

    def normalised(self, text: str) -> str:
        return _TS_RE.sub("<TS>", text.replace(str(self.tmp), "<TMP>"))


def _pack(lines: int, width: int = 90) -> str:
    """A synthetic context pack: *lines* lines of about *width* bytes."""
    return "\n".join(f"pack: team/lib/module_{i:05d}.py:{i} " + "x" * (width - 32) for i in range(lines))


def _dispatch(
    tmp_path: pathlib.Path,
    *,
    prompt_files: str | None = None,
    verbose: bool = False,
    feedback: bool = False,
    pack: str = "Code graph: (fixed test paragraph)",
    mode: str = "success",
    stop_exit: int = 1,
    then: str = "",
    provider: str = "claude",
    selected_model: str | None = None,
    worktree: str | None = None,
) -> Dispatch:
    """Build the body with the real builder and dispatch it through the real
    safeguard-retry wrapper, *provider*'s provider_dispatch and its stub (a
    safeguard stop exits *stop_exit*); *then* is bash run in the same shell
    afterwards. *selected_model* defaults to the model pinned for *provider*;
    *worktree* is the task's worktree path (default ``<tmp>/worktree``, which
    does not exist unless the test makes it; empty for a task with none)."""
    kanban = tmp_path / "kanban"
    task_dir = kanban / "projects" / _PROJECT / "tasks" / _TASK
    (task_dir / "logs").mkdir(parents=True, exist_ok=True)
    (task_dir / "artifacts").mkdir(parents=True, exist_ok=True)
    (task_dir / "status.md").write_text("# Status\n\n## State\nWORKING\n", encoding="utf-8")
    cfg = kanban / "kanban.cfg"
    key_line = "" if prompt_files is None else f"prompt_files = {prompt_files}\n"
    cfg.write_text(f"[providers]\nactive = {provider}\n{key_line}", encoding="utf-8")
    claude_home = tmp_path / "claude-home"
    (claude_home / "agents").mkdir(parents=True, exist_ok=True)
    (claude_home / "agents" / "coder.md").write_text("coder agent\n", encoding="utf-8")
    pack_file = tmp_path / "pack.txt"
    pack_file.write_text(pack, encoding="utf-8")
    control = tmp_path / "stub-control"
    install_stub = install_codex_provider_stub if provider == "codex" else install_claude_provider_stub
    env = install_stub(tmp_path / "stub-bin", control)
    set_stub_mode(control, mode)
    set_stub_stop(control, exit_code=stop_exit)
    log_file = tmp_path / "wake.log"
    log_file.write_text("", encoding="utf-8")
    body_file = tmp_path / "body.captured"
    script = f"""
set -uo pipefail
export SCRIPT_DIR='{_TEAM_DIR}/scripts/wake' AGENT=coder
source scripts/lib/ini_parser.sh
source scripts/lib/config_loader.sh
load_config '{cfg}'
source scripts/lib/temp.sh
source scripts/lib/read_order.sh
source scripts/lib/provider_{provider}.sh
source scripts/lib/wake_driver_invoke.sh
log() {{ local _l="[$(date -Iseconds)] wake(${{AGENT}}): $*"; printf '%s\\n' "$_l" >&2; printf '%s\\n' "$_l" >> "$LOG_FILE"; }}
get_release_state_field() {{ return 1; }}
wd_codegraph_paragraph() {{ _prompt_working_dir_override+=$'\\n'"$(cat '{pack_file}')"; }}
wake_bracket_compute_temp_subtree() {{ printf '%s/scratch/%s' "$TEAM_ROOT" "$1"; }}
_resolve_training_gate() {{ echo {'true' if feedback else 'false'}; }}
SUBAGENT=coder; role=CODER; task_id={_TASK}; _CURRENT_PROJECT={_PROJECT}
TEAM_ROOT='{kanban}'; KANBAN_ROOT='{kanban}'; LOG_FILE='{log_file}'
task_dir='{task_dir}'; task_readme='{task_dir}/README.md'; task_status='{task_dir}/status.md'
task_log_dir='{task_dir}/logs'; task_artifact_dir='{task_dir}/artifacts'
_task_worktree_path='{tmp_path / "worktree" if worktree is None else worktree}'; _task_feature_branch=ai_feature/{_TASK}
project_readme_line=' and your project README at {kanban}/projects/{_PROJECT}/README.md'
role_reminder='Role reminder: you are CODER.'
_debug_gate={'true' if verbose else 'false'}
selected_model='{_MODELS[provider] if selected_model is None else selected_model}'; model_source='PGAI_CODER_MODEL env'; selected_effort=''; effort_source=''
prompt=''; _wd_prompt_sans_telemetry=''; _wd_telemetry_gate_active=false
unset PGAI_REASONING_TRACE
_wd_build_task_prompt
printf '%s' "$prompt" > '{body_file}'
_wd_run_provider_with_telemetry_safeguard_retry
echo "EXIT=${{PROVIDER_AGENT_EXIT_CODE}}"
{then}
"""
    result = run_bash(
        tmp_path,
        script,
        extra_env={
            **env,
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp"),
            "CLAUDE_CONFIG_DIR": str(claude_home),
        },
    )
    assert result.returncode == 0, f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"
    return Dispatch(
        tmp=tmp_path,
        task_dir=task_dir,
        control=control,
        log_text=log_file.read_text(encoding="utf-8"),
        body=body_file.read_bytes(),
        stdout=result.stdout,
    )


def _key_off_golden(case: str) -> pathlib.Path:
    return _GOLDEN_DIR / f"wake_dispatch_key_off_{case}.txt"


def _key_off_record(d: Dispatch) -> str:
    """The argv and batch log of a key-off dispatch, in the golden's form."""
    argv_dump = (d.control / "call-1-argv.txt").read_text(encoding="utf-8")
    return d.normalised(f"=== argv\n{argv_dump}=== batch log\n{d.log_text}")


@pytest.mark.parametrize("case", list(_CASES))
def test_key_false_argv_and_batch_log_match_the_argv_delivery_goldens(tmp_path: pathlib.Path, case: str) -> None:
    verbose, feedback = _CASES[case]

    d = _dispatch(tmp_path, prompt_files="false", verbose=verbose, feedback=feedback)

    assert "EXIT=0" in d.stdout
    assert _key_off_record(d) == _key_off_golden(case).read_text(encoding="utf-8")
    assert not list(d.logs.glob("dispatch-prompt*.md"))
    assert not (d.logs / "dispatch-sessions.txt").exists()


def _session_ids(d: Dispatch) -> list[str]:
    lines = (d.logs / "dispatch-sessions.txt").read_text(encoding="utf-8").splitlines()
    for line in lines:
        session_id, start = line.split("\t")
        assert _TS_RE.fullmatch(start), line
    return [line.split("\t")[0] for line in lines]


def _sans_block(body: bytes) -> bytes:
    return body[: body.index(b"\n\n" + _FEEDBACK_HEADING.encode())]


@pytest.mark.parametrize("case", ["plain", "verbose_feedback"])
def test_key_on_prompt_files_join_to_the_captured_body_within_part_limits(tmp_path: pathlib.Path, case: str) -> None:
    verbose, feedback = _CASES[case]

    d = _dispatch(tmp_path, verbose=verbose, feedback=feedback, pack=_pack(1500))

    assert "EXIT=0" in d.stdout
    assert len(d.body) > 140_000 and b"pack: team/lib/module_01499.py" in d.body
    parts = [p.read_bytes() for p in d.prompt_parts()]
    assert len(parts) > 1
    assert b"".join(parts) == d.body
    stub_copies = [(d.control / f"call-1-file-{k}.md").read_bytes() for k in range(1, len(parts) + 1)]
    assert stub_copies == parts and not (d.control / f"call-1-file-{len(parts) + 1}.md").exists()
    assert call_prompt(d.control, 1).encode() == d.body
    for part in parts:
        assert len(part) <= 40_000 and part.count(b"\n") <= 1_500
    assert all(part.endswith(b"\n") for part in parts[:-1]) and d.body.endswith(parts[-1])
    assert sum(len(arg.encode()) + 1 for arg in d.argv(1)) < 4_096
    assert (d.control / "call-1-stdin.txt").read_text(encoding="utf-8").strip() == "/dev/null"


def test_a_body_of_short_lines_splits_into_parts_of_at_most_1500_lines(tmp_path: pathlib.Path) -> None:
    d = _dispatch(tmp_path, pack="\n".join(f"line {i}" for i in range(5_000)))

    parts = [p.read_bytes() for p in d.prompt_parts()]
    assert b"".join(parts) == d.body and len(parts) == 4
    assert all(part.count(b"\n") <= 1_500 for part in parts)


def test_hand_over_names_every_part_and_the_status_file_under_a_fresh_session_id(tmp_path: pathlib.Path) -> None:
    d = _dispatch(tmp_path, pack=_pack(1500))

    files = [str(p) for p in d.prompt_parts()]
    argv = d.argv(1)
    session_id = argv[argv.index("--session-id") + 1]
    assert argv == [
        "--model",
        "claude-opus-5-5",
        "--dangerously-skip-permissions",
        "--session-id",
        session_id,
        "-p",
        handover_text("coder", _TASK, str(d.task_dir / "status.md"), files),
        "--output-format",
        "json",
    ]
    assert uuid.UUID(session_id).version == 4
    assert _session_ids(d) == [session_id]


def test_safeguard_retry_writes_files_without_the_block_and_leaves_no_first_call_part(tmp_path: pathlib.Path) -> None:
    # Sized by lines, which no path length changes: the body without the block
    # is under 1,500 lines (one part), the block takes it over (two parts).
    d = _dispatch(tmp_path, feedback=True, pack="\n".join(f"line {i}" for i in range(1_480)), mode="safeguard-then-success")

    assert "EXIT=0" in d.stdout and call_count(d.control) == 2
    first = (d.control / "call-1-file-1.md").read_bytes() + (d.control / "call-1-file-2.md").read_bytes()
    assert first == d.body and _FEEDBACK_HEADING.encode() in first
    assert (d.control / "call-2-file-1.md").read_bytes() == _sans_block(d.body)
    assert not (d.control / "call-2-file-2.md").exists()
    assert [p.name for p in d.prompt_parts()] == ["dispatch-prompt.md"]
    assert not (d.logs / "dispatch-prompt.2.md").exists()
    assert (d.logs / "dispatch-prompt.md").read_bytes() == _sans_block(d.body)
    ids = [d.argv(n)[d.argv(n).index("--session-id") + 1] for n in (1, 2)]
    assert _session_ids(d) == ids and ids[0] != ids[1]
    assert all(uuid.UUID(i).version == 4 for i in ids)


def _log_shape(d: Dispatch) -> str:
    """The batch log with timestamps, paths, session ids, the hand-over's part
    list and the prompt: line's figures folded to fixed tokens."""
    text = d.normalised(d.log_text)
    text = re.sub(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", "<ID>", text)
    text = re.sub(r"dispatch-prompt\.md(, then \S+/dispatch-prompt\.\d+\.md)*", "dispatch-prompt.md<PARTS>", text)
    return re.sub(r"\(\d+ bytes in \d+ parts, sha256 [0-9a-f]{64}\)", "(<N> bytes in <K> parts, sha256 <HEX>)", text)


def _contains_a_run_of(body: bytes, log: bytes, width: int = 200) -> bool:
    runs = {log[i : i + width] for i in range(len(log) - width + 1)}
    return any(body[i : i + width] in runs for i in range(len(body) - width + 1))


def _body_run_in_log(d: Dispatch, log_text: str | None = None) -> bool:
    """Whether a 200-byte run of *d*'s body appears in its batch log (or *log_text*).

    Both are compared with paths under tmp_path read as <TMP>: the body and the
    log both name the task's files, and under a long temp root one such path
    alone is 200 bytes, which is not body text reaching the log."""
    body = d.normalised(d.body.decode("utf-8")).encode()
    log = d.normalised(d.log_text if log_text is None else log_text).encode()
    return _contains_a_run_of(body, log)


def _body_text_free_of_paths(d: Dispatch, width: int = 200) -> str:
    """*width* bytes of *d*'s raw body that name no path under tmp_path."""
    segment = max(d.body.decode("utf-8").split(str(d.tmp)), key=len)
    assert len(segment.encode()) >= width, "the body holds no path-free stretch to plant"
    return segment.encode()[:width].decode("utf-8", errors="ignore")


def test_batch_log_grows_alike_for_a_small_and_a_large_body_and_holds_no_body_text(tmp_path: pathlib.Path) -> None:
    small = _dispatch(tmp_path / "small")
    large = _dispatch(tmp_path / "large", pack=_pack(1500))

    # Sized with paths under tmp_path normalised away, so the temp root's length does not move the bound.
    assert len(small.normalised(small.body.decode("utf-8"))) < 5_000 and len(large.body) > 140_000
    assert _log_shape(small).replace("<TMP>/small", "<TMP>") == _log_shape(large).replace("<TMP>/large", "<TMP>")
    for d in (small, large):
        assert re.search(r"wake\(coder\): prompt: \S+/logs/dispatch-prompt\.md \(\d+ bytes in \d+ parts", d.log_text)
        assert not _body_run_in_log(d)
        # The check still catches body text written into the log.
        assert _body_run_in_log(d, d.log_text + _body_text_free_of_paths(d) + "\n")


def test_key_false_dispatch_reads_stdin_from_dev_null_and_resets_no_session_record(tmp_path: pathlib.Path) -> None:
    # A body under the kernel's 131,072-byte limit on one argument: argv delivery cannot carry more.
    d = _dispatch(tmp_path, prompt_files="false", pack=_pack(500))

    assert (d.control / "call-1-stdin.txt").read_text(encoding="utf-8").strip() == "/dev/null"
    assert "--session-id" not in d.argv(1) and d.argv(1)[d.argv(1).index("-p") + 1].encode() == d.body
    assert "prompt: " not in d.log_text
    assert not list(d.logs.glob("dispatch-prompt*.md")) and not (d.logs / "dispatch-sessions.txt").exists()


_CONTRACT_KEY = "error:   wake-driver-prompt-files.unwritable"


def _unwritable_logs(tmp_path: pathlib.Path) -> pathlib.Path:
    logs = tmp_path / "kanban" / "projects" / _PROJECT / "tasks" / _TASK / "logs"
    logs.mkdir(parents=True)
    logs.chmod(0o555)
    return logs


def _assert_one_contract_naming(d: Dispatch, logs: pathlib.Path) -> str:
    """The batch log's one contract; its message names *logs* and the OS error."""
    assert d.log_text.count("error:   ") == 1 and d.log_text.count(_CONTRACT_KEY) == 1
    message = next(line for line in d.log_text.splitlines() if line.startswith("message: "))
    assert f"cannot write the prompt files in {logs}: [Errno 13] Permission denied" in message
    remedy = next(line for line in d.log_text.splitlines() if line.startswith("remedy:  "))
    assert f"df -h -- '{logs}' && test -w '{logs}'" in remedy and "<" not in remedy
    assert not list(logs.glob("dispatch-prompt*.md")) and not (logs / "dispatch-sessions.txt").exists()
    assert not list((d.tmp / "kanban").rglob("HALT"))
    return message


def test_unwritable_prompt_folder_delivers_a_small_body_in_argv_as_the_key_false_does(tmp_path: pathlib.Path) -> None:
    logs = _unwritable_logs(tmp_path / "on")
    try:
        d = _dispatch(tmp_path / "on", pack=_pack(65))
    finally:
        logs.chmod(0o755)
    off = _dispatch(tmp_path / "of", prompt_files="false", pack=_pack(65))

    # The body names absolute paths under tmp_path, so its raw size follows the
    # temp root: bound its size with those paths normalised away, between the
    # synthetic pack it carries and the 120,000-byte argv limit.
    assert 8_000 <= len(d.normalised(d.body.decode("utf-8"))) < 120_000
    assert "EXIT=0" in d.stdout and call_count(d.control) == 1
    message = _assert_one_contract_naming(d, logs)
    assert f"carries the {len(d.body)}-byte prompt in argv" in message
    assert "--session-id" not in d.argv(1)
    assert d.normalised(d.argv(1)[d.argv(1).index("-p") + 1]).replace("<TMP>/on", "<TMP>") == off.normalised(
        off.argv(1)[off.argv(1).index("-p") + 1]
    ).replace("<TMP>/of", "<TMP>")
    assert d.argv(1)[d.argv(1).index("-p") + 1].startswith("Use the coder subagent to process the kanban task at ")
    assert (d.control / "call-1-stdin.txt").read_text(encoding="utf-8").strip() == "/dev/null"
    assert "prompt: " not in d.log_text


_NEXT_TASK = "CODER-20260101-002-next-task"


def test_unwritable_prompt_folder_fails_a_large_body_and_the_next_task_is_served(tmp_path: pathlib.Path) -> None:
    logs = _unwritable_logs(tmp_path)
    next_dir = tmp_path / "kanban" / "projects" / _PROJECT / "tasks" / _NEXT_TASK
    then = f"""
provider_dispatch_refused "$task_id" && echo REFUSED=yes || echo REFUSED=no
echo "OFFSET=[${{PROVIDER_OUTPUT_LOG_OFFSET}}]"
task_id={_NEXT_TASK}; task_dir='{next_dir}'; task_log_dir='{next_dir}/logs'
task_status='{next_dir}/status.md'; task_artifact_dir='{next_dir}/artifacts'
mkdir -p "$task_log_dir" "$task_artifact_dir"; printf '# Status\\n\\n## State\\nWORKING\\n' > "$task_status"
_wd_build_task_prompt
_wd_run_provider_with_telemetry_safeguard_retry
echo "NEXT_EXIT=${{PROVIDER_AGENT_EXIT_CODE}}"
"""
    try:
        d = _dispatch(tmp_path, pack=_pack(1340), then=then)
    finally:
        logs.chmod(0o755)

    assert 125_000 <= len(d.body) < 135_000
    assert "EXIT=1" in d.stdout and "REFUSED=no" in d.stdout and "OFFSET=[]" in d.stdout
    message = _assert_one_contract_naming(d, logs)
    assert f"the {len(d.body)}-byte prompt is too large for argv" in message
    assert call_count(d.control) == 1 and "NEXT_EXIT=0" in d.stdout
    next_parts = dataclasses.replace(d, task_dir=next_dir).prompt_parts()
    assert call_prompt(d.control, 1).encode() == b"".join(part.read_bytes() for part in next_parts)
    assert _NEXT_TASK in call_prompt(d.control, 1)
    assert (next_dir / "logs" / "dispatch-sessions.txt").exists()


@pytest.mark.parametrize(("size", "delivered"), [(119_999, True), (120_000, False)])
def test_argv_fallback_takes_bodies_under_120000_bytes_only(tmp_path: pathlib.Path, size: int, delivered: bool) -> None:
    logs = tmp_path / "logs"
    logs.mkdir()
    logs.chmod(0o555)
    captured = tmp_path / "argv-prompt"
    log_file = tmp_path / "wake.log"
    script = f"""
set -uo pipefail
source scripts/lib/pp_run_ops.sh
source scripts/lib/wake_driver_prompt_files.sh
log() {{ printf '%s\\n' "$*" >> '{log_file}'; }}
provider_dispatch() {{ printf '%s' "$1" > '{captured}'; PROVIDER_AGENT_EXIT_CODE=0; }}
task_id=T; task_log_dir='{logs}'; SUBAGENT=coder; task_dir='{tmp_path}'
body="$(head -c {size} /dev/zero | tr '\\0' x)"
wd_provider_dispatch "$body" model src '' '' T '{log_file}' coder ''
echo "EXIT=${{PROVIDER_AGENT_EXIT_CODE}}"
"""
    try:
        result = run_bash(tmp_path, script)
    finally:
        logs.chmod(0o755)

    assert result.returncode == 0, result.stderr
    log_text = log_file.read_text(encoding="utf-8")
    assert log_text.count(_CONTRACT_KEY) == 1 and f"{size}-byte prompt" in log_text
    if delivered:
        assert "EXIT=0" in result.stdout and captured.read_bytes() == b"x" * size
    else:
        assert "EXIT=1" in result.stdout and not captured.exists()


@pytest.mark.parametrize("prompt_files", [None, "true", "false"], ids=["absent", "true", "false"])
def test_sessions_reset_removes_the_previous_dispatch_record(tmp_path: pathlib.Path, prompt_files: str | None) -> None:
    logs = tmp_path / "logs"
    logs.mkdir()
    (logs / "dispatch-sessions.txt").write_text("old\t2026-01-01T00:00:00+00:00\n", encoding="utf-8")
    cfg = tmp_path / "kanban.cfg"
    cfg.write_text("[providers]\n" + ("" if prompt_files is None else f"prompt_files = {prompt_files}\n"), encoding="utf-8")
    script = (
        f"source scripts/lib/ini_parser.sh\nsource scripts/lib/config_loader.sh\nload_config '{cfg}'\n"
        f"source scripts/lib/wake_driver_prompt_files.sh\ntask_log_dir='{logs}'\nwd_prompt_sessions_reset\n"
        "wd_prompt_files_enabled && echo ENABLED=yes || echo ENABLED=no\n"
    )
    result = run_bash(tmp_path, script)

    assert result.returncode == 0, result.stderr
    assert not (logs / "dispatch-sessions.txt").exists()
    assert f"ENABLED={'no' if prompt_files == 'false' else 'yes'}" in result.stdout


_CODEX_FLAGS = ["exec", "-m", _MODELS["codex"], "--json", "--dangerously-bypass-approvals-and-sandbox"]


def _codex_stdin(d: Dispatch, n: int) -> bytes:
    return (d.control / f"call-{n}-stdin.bin").read_bytes()


def test_codex_key_on_body_arrives_on_stdin_and_argv_ends_with_a_dash(tmp_path: pathlib.Path) -> None:
    d = _dispatch(tmp_path, provider="codex", pack=_pack(1500))

    assert "EXIT=0" in d.stdout and call_count(d.control) == 1
    assert len(d.body) > 140_000 and len(d.prompt_parts()) > 1
    assert _codex_stdin(d, 1) == d.body == b"".join(p.read_bytes() for p in d.prompt_parts())
    assert d.argv(1) == [*_CODEX_FLAGS, "-"]
    assert sum(len(arg.encode()) + 1 for arg in d.argv(1)) < 4_096
    assert d.log_text.count("wake(coder): prompt: ") == 1
    assert re.search(r"wake\(coder\): prompt: \S+/logs/dispatch-prompt\.md \(\d+ bytes in \d+ parts", d.log_text)
    assert not _body_run_in_log(d)
    assert _session_ids(d) == [stub_thread_id(1)]


@pytest.mark.parametrize("case", ["plain", "verbose_feedback"])
def test_codex_key_false_argv_and_batch_log_match_the_argv_delivery_goldens(tmp_path: pathlib.Path, case: str) -> None:
    verbose, feedback = _CASES[case]

    d = _dispatch(tmp_path, provider="codex", prompt_files="false", verbose=verbose, feedback=feedback)

    assert "EXIT=0" in d.stdout
    assert d.argv(1) == [*_CODEX_FLAGS, d.body.decode()]
    assert (d.control / "call-1-stdin.txt").read_text(encoding="utf-8").strip() == "/dev/null"
    assert _key_off_record(d) == _key_off_golden(f"codex_{case}").read_text(encoding="utf-8")
    assert not list(d.logs.glob("dispatch-prompt*.md")) and not (d.logs / "dispatch-sessions.txt").exists()


@pytest.mark.parametrize("stop_exit", [0, 1])
def test_codex_safeguard_stop_with_the_task_working_gets_one_more_call_without_the_block(
    tmp_path: pathlib.Path, stop_exit: int
) -> None:
    d = _dispatch(tmp_path, provider="codex", feedback=True, mode="safeguard-then-success", stop_exit=stop_exit)

    assert call_count(d.control) == 2 and "EXIT=0" in d.stdout
    assert call_prompt(d.control, 1).encode() == d.body and _FEEDBACK_HEADING.encode() in d.body
    assert _codex_stdin(d, 2) == _sans_block(d.body) == (d.logs / "dispatch-prompt.md").read_bytes()
    assert d.argv(2) == [*_CODEX_FLAGS, "-"]
    assert "skipping trace injection: provider safeguard" in d.log_text
    assert _session_ids(d) == [stub_thread_id(1), stub_thread_id(2)]


def test_codex_second_safeguard_stop_gets_no_third_call(tmp_path: pathlib.Path) -> None:
    d = _dispatch(tmp_path, provider="codex", feedback=True, mode="safeguard-always")

    assert call_count(d.control) == 2 and "EXIT=1" in d.stdout


@pytest.mark.parametrize("prompt_files", [None, "false"], ids=["in_the_prompt_files", "in_the_argv_dump"])
def test_codex_stop_wording_in_the_body_causes_no_retry(tmp_path: pathlib.Path, prompt_files: str | None) -> None:
    d = _dispatch(
        tmp_path, provider="codex", prompt_files=prompt_files, feedback=True, pack="\n".join(SAFEGUARD_STOP_LINES), mode="working"
    )

    assert all(line.encode() in d.body for line in SAFEGUARD_STOP_LINES)
    # Argv delivery dumps the body, stop wording included, into the batch log
    # ahead of the provider's own output; prompt-file delivery keeps it out.
    assert (SAFEGUARD_STOP_LINES[0] in d.log_text) == (prompt_files == "false")
    assert call_count(d.control) == 1 and "EXIT=0" in d.stdout
    assert "skipping trace injection" not in d.log_text


# ---------------------------------------------------------------------------
# What the dispatch passes on besides the prompt
# ---------------------------------------------------------------------------

_WAKE_PASS_ONLY = ("FETCH_EVERY_PASS", "IDLE_FULL_PASS_MINUTES", "REMOTE_TIMEOUT_SECONDS")


def _env_names(path: pathlib.Path) -> set[str]:
    return {line.split("=", 1)[0] for line in path.read_text(encoding="utf-8").splitlines() if "=" in line}


@pytest.mark.parametrize("provider", ["claude", "codex"])
def test_dispatched_agent_env_omits_the_wake_pass_only_names_and_the_wake_keeps_them(
    tmp_path: pathlib.Path, provider: str
) -> None:
    after = tmp_path / "wake-env-after.txt"

    d = _dispatch(tmp_path, provider=provider, then=f"env > '{after}'")

    agent_env = _env_names(d.control / "call-1-env.txt")
    assert agent_env.isdisjoint(_WAKE_PASS_ONLY), sorted(agent_env & set(_WAKE_PASS_ONLY))
    assert {"MAX_TASK_SECONDS", "LOCK_WAIT_SECONDS", "ZERO_PROGRESS_CAP"} <= agent_env
    assert set(_WAKE_PASS_ONLY) <= _env_names(after), "the wake shell must still export its own pass's names"


def test_no_selected_model_and_none_in_the_output_records_unknown_once(tmp_path: pathlib.Path) -> None:
    d = _dispatch(tmp_path, selected_model="")

    tokens = json.loads((d.task_dir / "artifacts" / "tokens.json").read_text(encoding="utf-8"))
    assert tokens["model"] == "unknown", tokens
    assert "mapped model shortname" not in d.log_text, d.log_text


@pytest.mark.parametrize("provider", ["claude", "codex"])
def test_provider_cli_starts_in_the_task_worktree_not_the_wakes_directory(
    tmp_path: pathlib.Path, provider: str
) -> None:
    worktree = tmp_path / "worktree"
    worktree.mkdir()

    d = _dispatch(tmp_path, provider=provider, prompt_files="true")

    assert pathlib.Path.cwd().resolve() != worktree.resolve(), "the harness must run the wake from elsewhere"
    assert (d.control / "call-1-cwd.txt").read_text(encoding="utf-8").strip() == str(worktree.resolve())
    if provider == "claude":  # codex reads the body on stdin; claude is handed the files' paths
        prompt_paths = re.findall(r"\S+dispatch-prompt[.\w]*\.md", d.argv(1)[-3])
        assert prompt_paths and all(pathlib.Path(p).is_absolute() for p in prompt_paths), d.argv(1)


@pytest.mark.parametrize("provider", ["claude", "codex"])
def test_provider_cli_starts_in_the_task_folder_when_the_task_has_no_worktree(
    tmp_path: pathlib.Path, provider: str
) -> None:
    d = _dispatch(tmp_path, provider=provider, worktree="")

    assert (d.control / "call-1-cwd.txt").read_text(encoding="utf-8").strip() == str(d.task_dir.resolve())
