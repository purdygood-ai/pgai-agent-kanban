"""
test_subagent_prompt_canary.py
==============================
``pgai_agent_kanban.lib.subagent_prompt_canary`` makes one ``claude -p`` run
with ``--append-subagent-system-prompt-file`` and judges it from the
session's own records: PASS (exit 0) when the subagent's answer holds the
nonce and the wrapper's one subagent call is the only tool call, FAIL
(exit 1) otherwise, exit 2 when it could not run.

No case reaches a real CLI. The run cases put a PATH-shadowing ``claude``
stub first on PATH (or alone on it); the stub answers ``--version``, records
its argv and writes the session records the way the CLI lays them out
(``tests.fixtures.claude_session_records``) under a ``CLAUDE_CONFIG_DIR`` in
``tmp_path``. The kanban root and the temp root are ``tmp_path`` folders.
"""

from __future__ import annotations

import datetime
import json
import os
import pathlib
import subprocess
import sys

import pytest

from pgai_agent_kanban.lib import subagent_prompt_canary as canary
from tests.fixtures.claude_session_records import (
    Subagent,
    assistant_line,
    text_block,
    tool_use_block,
    write_session,
)
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env

_TEAM_DIR = pathlib.Path(__file__).resolve().parents[2]
_SCRIPT = _TEAM_DIR / "scripts" / "canary-subagent-prompt.sh"
_SECRETS_TEMPLATE = _TEAM_DIR.parent / "secrets_example"

_STUB_VERSION = "2.1.322 (Claude Code)"
_SESSION = "11111111-2222-4333-8444-555555555555"
_REFUSED_REASON = "the CLI refused --append-subagent-system-prompt-file as an unknown option"
_NOT_LOGGED_IN = "Not logged in \u00b7 Please run /login"

# A stub secrets file: it exports a dummy login variable and, like a real
# one may, prints a line while it is sourced.
_LOGIN_NAME = "PGAI_CANARY_TEST_LOGIN"
_LOGIN_VALUE = "dummy-login-value"
_SECRETS = f'echo "secrets loaded"\nexport {_LOGIN_NAME}={_LOGIN_VALUE}\n'

# A stub secrets file that branches on the auth mode, as the template does:
# its variable is exported only in the apikey branch.
_MODE_VAR = "PGAI_CANARY_TEST_APIKEY_BRANCH"
_MODE_SECRETS = (
    f'if [[ "${{AI_AUTH_MODE:-oauth}}" == "apikey" ]]; then export {_MODE_VAR}=placeholder; '
    f"else unset {_MODE_VAR}; fi\n"
)
_PLACEHOLDER_KEY = "placeholder-not-a-key"

# The stub, run as ``claude``. Its mode file picks how the one model call
# behaves; every call's argv is appended to calls.jsonl, the model call's
# environment is written to env-seen.json, and the stack file it was given
# is copied to stack-seen.txt (the canary removes the original).
_STUB = """\
#!{python}
import json, os, pathlib, sys

sys.path.insert(0, {team!r})
from tests.fixtures.claude_session_records import (
    Subagent, assistant_line, text_block, tool_use_block, write_session,
)

control = pathlib.Path({control!r})
args = sys.argv[1:]
with (control / "calls.jsonl").open("a", encoding="utf-8") as handle:
    handle.write(json.dumps(args) + "\\n")
if args == ["--version"]:
    print({version!r})
    sys.exit(0)
(control / "env-seen.json").write_text(json.dumps(dict(os.environ)), encoding="utf-8")


def value(flag):
    return args[args.index(flag) + 1] if flag in args else ""


mode = (control / "mode").read_text(encoding="utf-8").strip()
if mode == "refuse-flag":
    print("error: unknown option '--append-subagent-system-prompt-file'", file=sys.stderr)
    sys.exit(1)
if mode == "refuse-unknown-flag":
    print("error: unknown flag '--append-subagent-system-prompt-file'", file=sys.stderr)
    sys.exit(1)
if mode == "exit-error":
    print("API Error: 500 the service is unavailable", file=sys.stderr)
    sys.exit(1)
if mode == "not-logged-in":
    print("Not logged in \u00b7 Please run /login")
    for rule in ("Edit ~/.claude/settings.json", "Write ~/.claude/settings.json"):
        print(f"Permission deny rule {{rule!r}} matches no known tool \u2014 check for typos.", file=sys.stderr)
    sys.exit(1)

stack = pathlib.Path(value("--append-subagent-system-prompt-file"))
stack_text = stack.read_text(encoding="utf-8") if stack.is_file() else ""
(control / "stack-seen.txt").write_text(stack_text, encoding="utf-8")
nonce_line = next((line for line in stack_text.splitlines() if line.startswith("PGAI-CANARY-NONCE")), "NONE")
agent = next(iter(json.loads(value("--agents") or "{{}}")), "")
if mode == "no-records":
    print(nonce_line)
    sys.exit(0)

answer = "NONE" if mode == "no-nonce" else nonce_line
call = tool_use_block("toolu_wrap_1", "Agent", {{"subagent_type": agent, "prompt": "Repeat the line."}})
wrapper = [assistant_line("msg_w1", output=5, content=[text_block("Starting the subagent.")])]
wrapper.append(assistant_line("msg_w1", output=5, content=[call]))
# The CLI can write one turn's block on more than one line: the call counts once.
wrapper.append(assistant_line("msg_w1", output=5, content=[call]))
if mode == "wrapper-extra-tool":
    wrapper.append(assistant_line("msg_w1", content=[tool_use_block("toolu_wrap_2", "Bash", {{"command": "ls"}})]))
wrapper.append({{"type": "user", "message": {{"role": "user", "content": [
    {{"type": "tool_result", "tool_use_id": "toolu_wrap_1", "content": answer}}]}}}})
wrapper.append(assistant_line("msg_w2", output=3, content=[text_block(answer)]))

lines = [{{"type": "user", "message": {{"role": "user", "content": "Repeat the line."}}}}]
if mode == "reads-file":
    lines.append(assistant_line("msg_s1", content=[tool_use_block("toolu_sub_1", "Read", {{"file_path": str(stack)}})]))
    lines.append({{"type": "user", "message": {{"role": "user", "content": [
        {{"type": "tool_result", "tool_use_id": "toolu_sub_1", "content": stack_text}}]}}}})
lines.append(assistant_line("msg_s2", output=4, content=[text_block(answer)]))
subagents = [Subagent("a1b2c3d4", agent, lines)]
if mode == "no-subagent":
    wrapper = [assistant_line("msg_w1", output=3, content=[text_block("I answered without a subagent.")])]
    subagents = []
write_session(pathlib.Path(os.environ["CLAUDE_CONFIG_DIR"]), value("--session-id"), wrapper, subagents)
print(answer)
"""


class _Rig:
    """A sandbox: stub bin, control folder, CLI config dir, kanban root and temp root under *tmp_path*."""

    def __init__(self, tmp_path: pathlib.Path, mode: str) -> None:
        self.bin = tmp_path / "stub-bin"
        self.control = tmp_path / "stub-control"
        self.config = tmp_path / "claude-config"
        self.root = tmp_path / "kanban-root"
        self.temp = tmp_path / "temp-root"
        for folder in (self.bin, self.control, self.config, self.root / "logs", self.temp):
            folder.mkdir(parents=True)
        (self.control / "mode").write_text(mode, encoding="utf-8")
        stub = self.bin / "claude"
        stub.write_text(
            _STUB.format(
                python=sys.executable,
                team=str(_TEAM_DIR),
                control=str(self.control),
                version=_STUB_VERSION,
            ),
            encoding="utf-8",
        )
        stub.chmod(0o755)

    @property
    def secrets(self) -> pathlib.Path:
        return self.root / "secrets"

    def env_seen(self) -> dict[str, str]:
        """The environment the stub's model call ran in."""
        return json.loads((self.control / "env-seen.json").read_text(encoding="utf-8"))

    @property
    def memo(self) -> pathlib.Path:
        return self.root / "logs" / "canary-subagent-prompt.json"

    def calls(self) -> list[list[str]]:
        path = self.control / "calls.jsonl"
        if not path.exists():
            return []
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]

    def env(self) -> dict[str, str]:
        return {
            "CLAUDE_CONFIG_DIR": str(self.config),
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(self.root),
            "KANBAN_ROOT": str(self.root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(self.temp),
        }


def _run_main(rig: _Rig, monkeypatch: pytest.MonkeyPatch, path: str | None = None) -> int:
    """Run the module's main() with the stub alone on PATH (or *path*)."""
    monkeypatch.setenv("PATH", str(rig.bin) if path is None else path)
    for name, value in rig.env().items():
        monkeypatch.setenv(name, value)
    monkeypatch.delenv("PGAI_TASKS_DIR", raising=False)
    monkeypatch.delenv("PGAI_PROJECT_ROOT", raising=False)
    return canary.main(["--kanban-root", str(rig.root), "--timeout", "60"])


# ---------------------------------------------------------------------------
# Reading the session records
# ---------------------------------------------------------------------------


def _wrapper_with_one_call(*extra: dict) -> list[dict]:
    call = tool_use_block("toolu_1", "Task", {"subagent_type": canary.AGENT_NAME})
    return [
        assistant_line("m1", content=[call]),
        assistant_line("m1", content=[call]),
        *extra,
        assistant_line("m2", content=[text_block("PGAI-CANARY-NONCE abc123")]),
    ]


def test_read_session_reads_the_wrapper_calls_and_the_subagent_answer(tmp_path: pathlib.Path) -> None:
    """A tool_use block repeated on two lines counts once; the answer is the subagent's text, not the wrapper's."""
    records = write_session(
        tmp_path,
        _SESSION,
        _wrapper_with_one_call(),
        [Subagent("s1", canary.AGENT_NAME, [assistant_line("x1", content=[text_block("the subagent says hi")])])],
    )
    reading = canary.read_session(records, _SESSION)
    assert reading is not None
    assert [call.name for call in reading.wrapper_calls] == ["Task"]
    assert reading.subagent_calls == ()
    assert reading.answer == "the subagent says hi"
    assert [p.name for p in reading.subagent_files] == ["agent-s1.jsonl"]


def test_read_session_counts_every_subagent_record_and_its_tool_calls(tmp_path: pathlib.Path) -> None:
    """A record with no .meta.json is still the session's subagent; its tool calls and text are read."""
    lines = [
        assistant_line("y1", content=[tool_use_block("toolu_r", "Read", {"file_path": "/x"})]),
        "not json",
        assistant_line("y2", content=[text_block("first")]),
        {"type": "assistant", "message": {"id": "y3", "content": "second"}},
    ]
    records = write_session(tmp_path, _SESSION, _wrapper_with_one_call(), [Subagent("s2", None, lines)])
    reading = canary.read_session(records, _SESSION)
    assert reading is not None
    assert [call.name for call in reading.subagent_calls] == ["Read"]
    assert reading.answer == "first\nsecond"


def test_read_session_without_a_wrapper_record_is_none(tmp_path: pathlib.Path) -> None:
    records = write_session(tmp_path, _SESSION, None, [Subagent("s1", canary.AGENT_NAME, [])])
    assert canary.read_session(records, _SESSION) is None


def _reading(wrapper_calls: tuple[str, ...], subagent_calls: tuple[str, ...], answer: str, subagents: int = 1):
    record = pathlib.Path("r.jsonl")
    return canary.SessionReading(
        wrapper_files=(record,),
        subagent_files=(record,) * subagents,
        wrapper_calls=tuple(canary.ToolCall(name, record) for name in wrapper_calls),
        subagent_calls=tuple(canary.ToolCall(name, record) for name in subagent_calls),
        answer=answer,
    )


@pytest.mark.parametrize(
    "reading, reason",
    [
        (_reading(("Agent",), (), "PGAI-CANARY-NONCE n0nce"), None),
        (_reading(("Task",), (), "n0nce"), None),
        (_reading(("Agent",), (), "NONE"), "the nonce is not in the subagent's answer"),
        (_reading(("Agent",), ("Read",), "n0nce"), "the subagent made 1 tool call(s) (Read); expected none"),
        (_reading(("Agent", "Bash"), (), "n0nce"), "the wrapper made 2 tool call(s) (Agent, Bash)"),
        (_reading((), (), "n0nce"), "the wrapper made 0 tool call(s); expected exactly one subagent call"),
        (_reading(("Bash",), (), "n0nce"), "the wrapper made 1 tool call(s) (Bash)"),
        (_reading(("Agent",), (), "", subagents=0), "the session has no subagent record"),
    ],
)
def test_judge_names_each_failed_check(reading: canary.SessionReading, reason: str | None) -> None:
    verdict, reasons = canary.judge(reading, "n0nce")
    if reason is None:
        assert (verdict, reasons) == ("PASS", [])
    else:
        assert verdict == "FAIL"
        assert any(reason in text for text in reasons), reasons


@pytest.mark.parametrize(
    "output, refused",
    [
        ("error: unknown option '--append-subagent-system-prompt-file'", True),
        ("error: unknown flag '--append-subagent-system-prompt-file'", True),
        ("error: unrecognised option '--append-subagent-system-prompt-file'", True),
        ("error: Unknown argument: --append-subagent-system-prompt-file", True),
        ("Error: Unrecognized argument --append-subagent-system-prompt-file", True),
        ("{\"result\":\"error: unknown option '--append-subagent-system-prompt-file'\"}", False),
        ("error: unknown option '--some-other-flag'", False),
        ("API Error: 500 --append-subagent-system-prompt-file", False),
        ("error: unknown option '--some-other-flag'\n--append-subagent-system-prompt-file was read", False),
    ],
)
def test_refuses_flag_reads_an_unknown_option_naming_the_flag(output: str, refused: bool) -> None:
    assert canary.refuses_flag(output) is refused


# ---------------------------------------------------------------------------
# One run against the stub
# ---------------------------------------------------------------------------


def test_pass_prints_version_and_verdict_and_writes_the_memo(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    rig = _Rig(tmp_path, "pass")
    before = datetime.datetime.now(datetime.UTC).replace(microsecond=0)
    assert _run_main(rig, monkeypatch) == 0
    out = capsys.readouterr().out
    assert f"CLI version: {_STUB_VERSION}" in out
    assert "Verdict: PASS" in out
    memo = json.loads(rig.memo.read_text(encoding="utf-8"))
    assert memo["cli_version"] == _STUB_VERSION
    assert memo["verdict"] == "PASS"
    assert memo["reasons"] == []
    stamped = datetime.datetime.strptime(memo["time"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=datetime.UTC)
    assert before <= stamped <= datetime.datetime.now(datetime.UTC)
    # The records the verdict was read from are the stub's, for the memo's session id.
    assert (rig.config / "projects" / "-home-operator-project" / f"{memo['session_id']}.jsonl").is_file()
    # The scratch folder holding the stack-like file is gone.
    assert not list(rig.temp.glob(f"{canary.SCRATCH_PREFIX}*"))


def test_the_one_model_call_carries_the_flag_session_id_and_inline_agent(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig = _Rig(tmp_path, "pass")
    assert _run_main(rig, monkeypatch) == 0
    calls = [argv for argv in rig.calls() if argv != ["--version"]]
    assert len(calls) == 1, rig.calls()
    argv = calls[0]
    assert "-p" in argv
    session_id = argv[argv.index("--session-id") + 1]
    assert session_id == json.loads(rig.memo.read_text(encoding="utf-8"))["session_id"]
    stack_file = argv[argv.index(canary.FLAG) + 1]
    assert pathlib.Path(stack_file).name == "stack.md"
    nonce_lines = [
        line
        for line in (rig.control / "stack-seen.txt").read_text(encoding="utf-8").splitlines()
        if line.startswith(canary.NONCE_PREFIX)
    ]
    assert len(nonce_lines) == 1 and len(nonce_lines[0].split()[1]) == 16
    # The nonce reaches the agent only through the file, never through a prompt.
    assert not any(nonce_lines[0].split()[1] in arg for arg in argv)
    agents = json.loads(argv[argv.index("--agents") + 1])
    assert list(agents) == [canary.AGENT_NAME]
    assert canary.NONCE_PREFIX in agents[canary.AGENT_NAME]["prompt"]


@pytest.mark.parametrize(
    "mode, reason",
    [
        ("no-nonce", "the nonce is not in the subagent's answer"),
        ("reads-file", "the subagent made 1 tool call(s) (Read); expected none"),
        ("wrapper-extra-tool", "the wrapper made 2 tool call(s) (Agent, Bash)"),
        ("no-subagent", "the session has no subagent record"),
        ("refuse-flag", "the CLI refused --append-subagent-system-prompt-file as an unknown option"),
        ("refuse-unknown-flag", _REFUSED_REASON),
    ],
)
def test_fail_prints_the_verdict_and_writes_it_to_the_memo(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    mode: str,
    reason: str,
) -> None:
    rig = _Rig(tmp_path, mode)
    assert _run_main(rig, monkeypatch) == 1
    out = capsys.readouterr().out
    assert f"CLI version: {_STUB_VERSION}" in out
    assert "Verdict: FAIL" in out
    assert reason in out
    memo = json.loads(rig.memo.read_text(encoding="utf-8"))
    assert memo["verdict"] == "FAIL"
    assert memo["cli_version"] == _STUB_VERSION
    assert any(reason in text for text in memo["reasons"])


def test_no_claude_on_path_could_not_run_and_leaves_the_memo(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    rig = _Rig(tmp_path, "pass")
    empty = tmp_path / "empty-path"
    empty.mkdir()
    assert _run_main(rig, monkeypatch, path=str(empty)) == 2
    captured = capsys.readouterr()
    lines = (captured.out + captured.err).splitlines()
    assert lines == ["canary-subagent-prompt: could not run: no claude CLI on PATH"]
    assert not rig.memo.exists()
    assert rig.calls() == []


def test_no_kanban_root_could_not_run_and_writes_no_memo_under_home(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    rig = _Rig(tmp_path, "pass")
    home = tmp_path / "home"
    (home / "pgai_agent_kanban").mkdir(parents=True)
    monkeypatch.setenv("PATH", str(rig.bin))
    monkeypatch.setenv("HOME", str(home))
    for name in ("PGAI_AGENT_KANBAN_ROOT_PATH", "KANBAN_ROOT", "PGAI_TASKS_DIR", "PGAI_PROJECT_ROOT"):
        monkeypatch.delenv(name, raising=False)

    assert canary.main(["--timeout", "60"]) == canary.EXIT_NOT_RUN

    captured = capsys.readouterr()
    assert "canary-subagent-prompt: could not run: PGAI_AGENT_KANBAN_ROOT_PATH not set" in captured.err
    assert list((home / "pgai_agent_kanban").iterdir()) == []
    assert rig.calls() == []


@pytest.mark.parametrize(
    "mode, detail",
    [
        ("exit-error", "'claude -p' exited 1: API Error: 500 the service is unavailable"),
        ("not-logged-in", f"'claude -p' exited 1: {_NOT_LOGGED_IN}"),
        ("no-records", "no session records for"),
    ],
)
def test_a_run_that_cannot_be_judged_could_not_run_and_leaves_the_memo(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    mode: str,
    detail: str,
) -> None:
    rig = _Rig(tmp_path, mode)
    earlier = '{"verdict": "PASS"}\n'
    rig.memo.write_text(earlier, encoding="utf-8")
    assert _run_main(rig, monkeypatch) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert len(captured.err.splitlines()) == 1
    assert captured.err.startswith("canary-subagent-prompt: could not run: ")
    assert detail in captured.err
    assert rig.memo.read_text(encoding="utf-8") == earlier


@pytest.mark.parametrize(
    "mode, reason, not_said",
    [
        ("not-logged-in", f"'claude -p' exited 1: {_NOT_LOGGED_IN}; the CLI is not logged in", "Permission deny rule"),
        ("exit-error", "'claude -p' exited 1: API Error: 500 the service is unavailable", "not logged in"),
    ],
)
def test_a_failed_call_reports_the_clis_own_reason(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    mode: str,
    reason: str,
    not_said: str,
) -> None:
    """Stdout's last line is the reason when there is one (stderr's otherwise); a missing login names the remedy."""
    rig = _Rig(tmp_path, mode)
    assert _run_main(rig, monkeypatch) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert len(captured.err.splitlines()) == 1
    assert reason in captured.err
    assert not_said not in captured.err
    if mode == "not-logged-in":
        assert f"log in (claude, then /login), or put the login in {rig.secrets}" in captured.err


def test_a_secrets_file_that_fails_to_source_could_not_run_and_shows_none_of_it(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    rig = _Rig(tmp_path, "pass")
    rig.secrets.write_text(_SECRETS + f"echo {_LOGIN_VALUE} >&2\nfalse\n", encoding="utf-8")
    assert _run_main(rig, monkeypatch) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.splitlines() == [
        f"canary-subagent-prompt: could not run: cannot load the login from {rig.secrets}: sourcing it exited 1 "
        f"(its output is not shown, as it may hold a credential); check the file with: bash -n {rig.secrets}"
    ]
    assert _LOGIN_VALUE not in captured.err
    assert rig.calls() == []
    assert not rig.memo.exists()


# ---------------------------------------------------------------------------
# The script
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "mode, code, verdict, reason",
    [
        ("pass", 0, "PASS", None),
        ("refuse-unknown-flag", 1, "FAIL", _REFUSED_REASON),
    ],
)
def test_script_runs_the_canary_end_to_end(
    tmp_path: pathlib.Path, mode: str, code: int, verdict: str, reason: str | None
) -> None:
    """The bash entry hands its arguments to the module: PASS exits 0, a refused flag FAIL exits 1; memo written."""
    rig = _Rig(tmp_path, mode)
    home = tmp_path / "home"
    home.mkdir()
    env = build_scrubbed_env(home_dir=home, extra_path_dirs=[rig.bin], extra_env=rig.env())
    result = subprocess.run(
        ["bash", str(_SCRIPT), "--kanban-root", str(rig.root), "--timeout", "60"],
        capture_output=True,
        text=True,
        timeout=120,
        env=env,
        stdin=subprocess.DEVNULL,
    )
    assert result.returncode == code, result.stdout + result.stderr
    assert f"Verdict: {verdict}" in result.stdout
    memo = json.loads(rig.memo.read_text(encoding="utf-8"))
    assert memo["verdict"] == verdict
    if reason is not None:
        assert reason in result.stdout
        assert any(reason in text for text in memo["reasons"])


@pytest.mark.parametrize("with_secrets", [True, False])
def test_script_runs_the_cli_with_the_kanban_roots_secrets_loaded(tmp_path: pathlib.Path, with_secrets: bool) -> None:
    """The kanban root's secrets file is in the model call's environment; without one the run is as before."""
    rig = _Rig(tmp_path, "pass")
    if with_secrets:
        rig.secrets.write_text(_SECRETS, encoding="utf-8")
    home = tmp_path / "home"
    home.mkdir()
    env = build_scrubbed_env(home_dir=home, extra_path_dirs=[rig.bin], extra_env=rig.env())
    env.pop(_LOGIN_NAME, None)
    result = subprocess.run(
        ["bash", str(_SCRIPT), "--kanban-root", str(rig.root), "--timeout", "60"],
        capture_output=True,
        text=True,
        timeout=120,
        env=env,
        stdin=subprocess.DEVNULL,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Verdict: PASS" in result.stdout
    seen = rig.env_seen()
    assert seen.get(_LOGIN_NAME) == (_LOGIN_VALUE if with_secrets else None)
    assert seen["CLAUDE_CONFIG_DIR"] == str(rig.config)
    assert _LOGIN_VALUE not in result.stdout + result.stderr
    assert "secrets loaded" not in result.stdout + result.stderr
    assert json.loads(rig.memo.read_text(encoding="utf-8"))["verdict"] == "PASS"


def _run_script(rig: _Rig, tmp_path: pathlib.Path, caller_env: dict[str, str]) -> subprocess.CompletedProcess:
    """Run the bash entry against *rig* with *caller_env* layered on the scrubbed environment."""
    home = tmp_path / "home"
    home.mkdir()
    env = build_scrubbed_env(home_dir=home, extra_path_dirs=[rig.bin], extra_env={**rig.env(), **caller_env})
    return subprocess.run(
        ["bash", str(_SCRIPT), "--kanban-root", str(rig.root), "--timeout", "60"],
        capture_output=True,
        text=True,
        timeout=120,
        env=env,
        stdin=subprocess.DEVNULL,
    )


@pytest.mark.parametrize(
    "kanban_cfg, caller_env, with_secrets, mode, branch_taken",
    [
        ("[providers]\nai_auth_mode = apikey\n", {}, True, "apikey", True),
        ("[providers]\nai_auth_mode = apikey\n", {"AI_AUTH_MODE": ""}, True, "apikey", True),
        ("[providers]\nai_auth_mode = apikey\n", {"AI_AUTH_MODE": "oauth"}, True, "oauth", False),
        ("[providers]\nai_auth_mode = oauth\n", {"AI_AUTH_MODE": "apikey"}, True, "apikey", True),
        ("[providers]\nactive = claude\n", {}, True, "oauth", False),
        (None, {}, True, "oauth", False),
        ("[providers]\nai_auth_mode = apikey\n", {}, False, "apikey", False),
    ],
)
def test_script_exports_the_wakes_auth_mode_before_sourcing_the_secrets_file(
    tmp_path: pathlib.Path,
    kanban_cfg: str | None,
    caller_env: dict[str, str],
    with_secrets: bool,
    mode: str,
    branch_taken: bool,
) -> None:
    """A set caller AI_AUTH_MODE wins, else kanban.cfg [providers] ai_auth_mode, else oauth; secrets sees it."""
    rig = _Rig(tmp_path, "pass")
    if kanban_cfg is not None:
        (rig.root / "kanban.cfg").write_text(kanban_cfg, encoding="utf-8")
    if with_secrets:
        rig.secrets.write_text(_MODE_SECRETS, encoding="utf-8")
    result = _run_script(rig, tmp_path, caller_env)
    assert result.returncode == 0, result.stdout + result.stderr
    seen = rig.env_seen()
    assert seen["AI_AUTH_MODE"] == mode
    assert (_MODE_VAR in seen) is branch_taken


@pytest.mark.parametrize("cfg_mode, key_kept", [("apikey", True), ("oauth", False)])
def test_a_key_in_the_callers_environment_meets_the_template_secrets_branch_for_the_configured_mode(
    tmp_path: pathlib.Path, cfg_mode: str, key_kept: bool
) -> None:
    """With the shipped template as secrets, apikey mode keeps the caller's key and oauth mode unsets it."""
    rig = _Rig(tmp_path, "pass")
    (rig.root / "kanban.cfg").write_text(f"[providers]\nai_auth_mode = {cfg_mode}\n", encoding="utf-8")
    rig.secrets.write_text(_SECRETS_TEMPLATE.read_text(encoding="utf-8"), encoding="utf-8")
    result = _run_script(rig, tmp_path, {"ANTHROPIC_API_KEY": _PLACEHOLDER_KEY})
    assert result.returncode == 0, result.stdout + result.stderr
    seen = rig.env_seen()
    assert seen.get("ANTHROPIC_API_KEY") == (_PLACEHOLDER_KEY if key_kept else None)
    assert _PLACEHOLDER_KEY not in result.stdout + result.stderr


@pytest.mark.parametrize(
    "kanban_cfg, environ, mode",
    [
        ("[providers]\nai_auth_mode = apikey  # billed\n", {}, "apikey"),
        ("[providers]\nai_auth_mode = apikey\n", {"AI_AUTH_MODE": "oauth"}, "oauth"),
        ("[providers]\nai_auth_mode = apikey\n", {"AI_AUTH_MODE": ""}, "apikey"),
        ("[providers]\nai_auth_mode =\n", {}, ""),
        ("[other]\nai_auth_mode = apikey\n", {}, "oauth"),
        (None, {}, "oauth"),
    ],
)
def test_resolve_auth_mode_reads_the_environment_then_kanban_cfg_then_defaults_to_oauth(
    tmp_path: pathlib.Path, kanban_cfg: str | None, environ: dict[str, str], mode: str
) -> None:
    """The wake's order: a set, non-empty variable wins; a present key keeps its value, an empty one included."""
    if kanban_cfg is not None:
        (tmp_path / "kanban.cfg").write_text(kanban_cfg, encoding="utf-8")
    assert canary.resolve_auth_mode(tmp_path, environ) == mode


@pytest.mark.parametrize("flag", ["--help", "-h"])
def test_script_help_exits_zero_against_an_empty_install_root(tmp_path: pathlib.Path, flag: str) -> None:
    root = tmp_path / "empty-root"
    root.mkdir()
    home = tmp_path / "home"
    home.mkdir()
    env = build_scrubbed_env(
        home_dir=home,
        extra_env={"PGAI_AGENT_KANBAN_ROOT_PATH": str(root), "KANBAN_ROOT": str(root)},
    )
    result = subprocess.run(
        ["bash", str(_SCRIPT), flag], capture_output=True, text=True, timeout=30, env=env, stdin=subprocess.DEVNULL
    )
    assert result.returncode == 0, result.stderr
    assert "USAGE:" in result.stdout
    assert "--timeout SECONDS" in result.stdout
    assert "set -euo pipefail" not in result.stdout
    assert list(root.iterdir()) == []


def test_script_is_executable() -> None:
    assert os.access(_SCRIPT, os.X_OK)
