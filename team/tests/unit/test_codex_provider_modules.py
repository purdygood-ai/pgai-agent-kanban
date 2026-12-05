"""
test_codex_provider_modules.py
==============================
The Codex wake provider's Python half: ``pgai_agent_kanban.lib.codex_provider``
and the codex functions of ``pgai_agent_kanban.lib.provider_usage``.

Covered behaviour:

  * capture-stdin copies stdin byte for byte into a new temp file and
    prints its path;
  * the preflight scan reads the whole stream: an error or turn.failed
    event before a completed turn rejects with that event's message, a
    completed turn accepts, and the scan reads an empty, blank-only, missing or
    unreadable stream as "no output" (a failure only when the CLI exited
    non-zero) -- on provider_codex.sh's in-memory fallback path too, where
    a CLI that exits non-zero printing nothing fails the preflight;
  * the config model read returns double- and single-quoted values, and
    ``unknown`` for a missing key or a missing file;
  * the JSONL usage parse writes the agent text and returns the usage
    record, its session_id the first thread.started thread id (absent when
    the stream names none), reports a stream with no turn.completed event
    as captured:false keeping that session_id, empties the result file when
    the stream is unreadable, and refuses a malformed usage block, whose
    captured:false record on the command line still names the session;
  * canonical_model_id stamping;
  * record-session puts a finished call's thread id on its session ids
    file line, or ``unknown`` when the stream names none, and exits 1
    naming the file when no line matches or the file is missing;
  * provider_codex.sh, sourced, reaches the same functions through
    pp_run_ops, and hands on the parser's own captured:false record, its
    session_id included, when the parse fails.

Each function is exercised in-process; the command line and the bash
wiring run as subprocesses with an environment built from an explicit set
and a throwaway HOME under tmp_path.
"""

from __future__ import annotations

import io
import json
import pathlib
import subprocess
import sys
import tempfile

import pytest

from pgai_agent_kanban.lib import codex_provider, provider_usage
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env

_TEAM_DIR = pathlib.Path(__file__).resolve().parents[2]
_PROVIDER = _TEAM_DIR / "scripts" / "lib" / "provider_codex.sh"
_MODULE = "pgai_agent_kanban.lib.codex_provider"

_AGENT_MESSAGE = '{"type":"item.completed","item":{"type":"agent_message","text":"%s"}}'
_TURN_COMPLETED = '{"type":"turn.completed","usage":' '{"input_tokens":120,"cached_input_tokens":40,"output_tokens":7}}'
_THREAD_ID = "0199a213-81c0-7800-8aa1-bbab2a035a53"
_THREAD_STARTED = '{"type":"thread.started","thread_id":"%s"}' % _THREAD_ID


def _write_lines(path: pathlib.Path, *lines: str) -> pathlib.Path:
    path.write_text("".join(f"{line}\n" for line in lines), encoding="utf-8")
    return path


def _run_cli(tmp_path: pathlib.Path, *args: str, stdin: bytes = b"") -> subprocess.CompletedProcess:
    env = build_scrubbed_env(
        home_dir=tmp_path / "home",
        extra_env={"PYTHONPATH": str(_TEAM_DIR), "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path)},
    )
    return subprocess.run(
        [sys.executable, "-m", _MODULE, *args],
        input=stdin,
        capture_output=True,
        env=env,
        cwd=str(tmp_path),
        timeout=60,
        check=False,
    )


# ---------------------------------------------------------------------------
# (a) capture-stdin
# ---------------------------------------------------------------------------


def test_copy_stream_to_temp_file_keeps_every_byte(tmp_path: pathlib.Path, monkeypatch) -> None:
    monkeypatch.setenv("PGAI_AGENT_KANBAN_TEMP_DIR", str(tmp_path))
    data = b'{"type":"error","message":"x"}\n\xff raw bytes\n'

    path = pathlib.Path(codex_provider.copy_stream_to_temp_file(io.BytesIO(data)))

    assert path.parent == tmp_path
    assert path.name.startswith("pf_jsonl_")
    assert path.read_bytes() == data


def test_copy_stream_lands_under_the_resolved_temp_root_with_tmpdir_unset(tmp_path: pathlib.Path, monkeypatch) -> None:
    """With TMPDIR unset the capture still lands under resolve_temp_root(),
    which is created when missing -- never in the system temp directory."""
    root = tmp_path / "kanban-temp" / "not-yet-made"
    monkeypatch.delenv("TMPDIR", raising=False)
    monkeypatch.setattr(tempfile, "tempdir", None)
    monkeypatch.setenv("PGAI_AGENT_KANBAN_TEMP_DIR", str(root))

    path = pathlib.Path(codex_provider.copy_stream_to_temp_file(io.BytesIO(b"x")))

    assert path.parent == root
    assert root.is_dir()


def test_capture_stdin_prints_the_path_of_the_new_file(tmp_path: pathlib.Path) -> None:
    result = _run_cli(tmp_path, "capture-stdin", stdin=b"line one\nline two\n")

    assert result.returncode == 0, result.stderr
    path = pathlib.Path(result.stdout.decode().strip())
    assert path.parent == tmp_path
    assert path.read_bytes() == b"line one\nline two\n"


# ---------------------------------------------------------------------------
# (b) preflight error scan
# ---------------------------------------------------------------------------


def test_preflight_scan_reports_an_error_event(tmp_path: pathlib.Path) -> None:
    jsonl = _write_lines(tmp_path / "out.jsonl", "", "not json", '{"type":"error","message":"model not found"}')

    message = codex_provider.preflight_error_message("gpt-nope", 1, jsonl)

    assert message == "model 'gpt-nope' rejected by codex: model not found"


def test_preflight_scan_error_event_without_a_message(tmp_path: pathlib.Path) -> None:
    jsonl = _write_lines(tmp_path / "out.jsonl", '{"type":"error"}')

    assert codex_provider.preflight_error_message("m", 0, jsonl) == "model 'm' rejected by codex: unknown error"


def test_preflight_scan_rejects_an_error_event_after_the_opening_events(tmp_path: pathlib.Path) -> None:
    # Every stream opens with thread.started: the whole stream decides, not the first event.
    jsonl = _write_lines(
        tmp_path / "out.jsonl",
        _THREAD_STARTED,
        '{"type":"turn.started"}',
        '{"type":"error","message":"model is not supported"}',
        '{"type":"turn.failed","error":{"message":"turn failed"}}',
    )

    expected = "model 'gpt-nope' rejected by codex: model is not supported"
    assert codex_provider.preflight_error_message("gpt-nope", 1, jsonl) == expected
    assert codex_provider.preflight_error_message("gpt-nope", 0, jsonl) == expected


def test_preflight_scan_rejects_a_turn_failed_event_with_its_error_message(tmp_path: pathlib.Path) -> None:
    jsonl = _write_lines(
        tmp_path / "out.jsonl", _THREAD_STARTED, '{"type":"turn.failed","error":{"message":"model gone"}}'
    )

    assert codex_provider.preflight_error_message("m", 1, jsonl) == "model 'm' rejected by codex: model gone"


def test_preflight_scan_accepts_a_completed_turn(tmp_path: pathlib.Path) -> None:
    jsonl = _write_lines(
        tmp_path / "out.jsonl",
        _THREAD_STARTED,
        '{"type":"turn.started"}',
        _AGENT_MESSAGE % "ok",
        _TURN_COMPLETED,
        '{"type":"error","message":"after the turn"}',
    )

    assert codex_provider.preflight_error_message("gpt-ok", 0, jsonl) is None


def test_preflight_scan_with_progress_events_only_fails_a_non_zero_exit_as_the_cli(tmp_path: pathlib.Path) -> None:
    jsonl = _write_lines(tmp_path / "out.jsonl", _THREAD_STARTED, '{"type":"turn.started"}')

    assert codex_provider.preflight_error_message("gpt-ok", 0, jsonl) is None
    assert codex_provider.preflight_error_message("gpt-ok", 3, jsonl) == (
        "codex exited 3 with no output reporting an error; check CLI installation"
    )


def test_preflight_scan_reads_a_json_line_that_is_not_an_object_as_plain_text(tmp_path: pathlib.Path) -> None:
    jsonl = _write_lines(tmp_path / "out.jsonl", "429", '["x"]')

    assert codex_provider.preflight_error_message("m", 1, jsonl) == (
        'codex exited 1 with no JSON output: "429 ["x"]"; check CLI installation or log in'
    )


@pytest.mark.parametrize("source", ["empty", "missing", "directory", "no path"])
def test_preflight_scan_reads_empty_or_unreadable_output_as_no_output(tmp_path: pathlib.Path, source: str) -> None:
    jsonl = {
        "empty": tmp_path / "empty.jsonl",
        "missing": tmp_path / "missing.jsonl",
        "directory": tmp_path,
        "no path": "",
    }[source]
    if source == "empty":
        jsonl.write_text("", encoding="utf-8")

    assert codex_provider.preflight_error_message("m", 0, jsonl) is None
    assert codex_provider.preflight_error_message("m", 7, jsonl) == (
        "codex exited 7 with no output; check CLI installation"
    )


def test_preflight_scan_reads_a_newline_only_stream_as_no_output(tmp_path: pathlib.Path) -> None:
    jsonl = tmp_path / "newline.jsonl"
    jsonl.write_text("\n", encoding="utf-8")

    assert codex_provider.preflight_error_message("m1", 0, jsonl) is None
    assert codex_provider.preflight_error_message("m1", 3, jsonl) == (
        "codex exited 3 with no output; check CLI installation"
    )


@pytest.mark.parametrize(
    ("model", "lines", "expected"),
    [
        (
            "gpt-x",
            ("Error: Not logged in.", "Run codex login."),
            'codex exited 1 with no JSON output: "Error: Not logged in. Run codex login."; '
            "check CLI installation or log in",
        ),
        (
            "gpt-x",
            ("Error: model GPT-X does not exist.",),
            "model 'gpt-x' rejected by codex: Error: model GPT-X does not exist.",
        ),
        (
            "gpt-5",
            ("Error: gpt-5.3 is busy",),
            'codex exited 1 with no JSON output: "Error: gpt-5.3 is busy"; check CLI installation or log in',
        ),
        (
            "unknown",
            ("unknown failure",),
            'codex exited 1 with no JSON output: "unknown failure"; check CLI installation or log in',
        ),
    ],
    ids=["login-text", "names-the-model", "names-a-longer-model", "unknown-model"],
)
def test_preflight_scan_fails_plain_text_on_a_non_zero_exit(
    tmp_path: pathlib.Path, model: str, lines: tuple[str, ...], expected: str
) -> None:
    jsonl = _write_lines(tmp_path / "out.jsonl", *lines)

    assert codex_provider.preflight_error_message(model, 1, jsonl) == expected
    # A zero exit with no JSON event is still a pass for the scan.
    assert codex_provider.preflight_error_message(model, 0, jsonl) is None


def test_preflight_scan_cuts_long_plain_text(tmp_path: pathlib.Path) -> None:
    jsonl = _write_lines(tmp_path / "out.jsonl", "E" * 500)

    message = codex_provider.preflight_error_message("m", 2, jsonl)

    assert message == f'codex exited 2 with no JSON output: "{"E" * 200}"; check CLI installation or log in'


_SILENT_FAILING_CODEX = "#!/usr/bin/env bash\nexit 3\n"


def test_fallback_preflight_fails_a_cli_that_exits_non_zero_printing_nothing(tmp_path: pathlib.Path) -> None:
    """With the framework temp root unusable (a path under a regular file),
    mktemp fails and the preflight takes its in-memory fallback; a codex
    that exits 3 with no output still FAILs, naming the exit status."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    stub = bin_dir / "codex"
    stub.write_text(_SILENT_FAILING_CODEX, encoding="utf-8")
    stub.chmod(0o755)
    blocker = tmp_path / "not-a-directory"
    blocker.write_text("", encoding="utf-8")
    log = tmp_path / "wake.log"
    script = (
        f'export SCRIPT_DIR="{_TEAM_DIR / "scripts" / "wake"}"\n'
        f'source "{_PROVIDER}"\n'
        "rc=0\n"
        f'provider_model_preflight m1 "{log}" >/dev/null || rc=$?\n'
        'echo "rc=$rc"\n'
    )
    env = build_scrubbed_env(
        home_dir=tmp_path / "home",
        extra_path_dirs=[bin_dir],
        extra_env={
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(blocker / "temp"),
            "TMPDIR": str(tmp_path),
            "PROVIDER_CLI": "codex",
            "AGENT": "tester",
            "MODEL_PREFLIGHT_TTL_SECONDS": "0",
        },
    )

    result = subprocess.run(
        ["bash", "-c", script],
        capture_output=True,
        text=True,
        env=env,
        cwd=str(tmp_path),
        timeout=120,
        check=False,
    )

    assert "rc=1" in result.stdout, result.stdout + result.stderr
    log_text = log.read_text(encoding="utf-8")
    assert "codex exited 3 with no output; check CLI installation" in log_text, log_text
    assert "PASS" not in log_text, log_text


def test_preflight_error_cli_exit_status_says_whether_a_message_was_printed(tmp_path: pathlib.Path) -> None:
    rejected = _write_lines(tmp_path / "rejected.jsonl", '{"type":"error","message":"nope"}')
    accepted = _write_lines(tmp_path / "accepted.jsonl", '{"type":"turn.completed","usage":{}}')

    failed = _run_cli(tmp_path, "preflight-error", "gpt-x", "0", str(rejected))
    passed = _run_cli(tmp_path, "preflight-error", "gpt-x", "0", str(accepted))
    no_file = _run_cli(tmp_path, "preflight-error", "gpt-x", "2", "")

    assert (failed.returncode, failed.stdout.decode()) == (0, "model 'gpt-x' rejected by codex: nope\n")
    assert (passed.returncode, passed.stdout) == (1, b"")
    assert (no_file.returncode, no_file.stdout.decode()) == (
        0,
        "codex exited 2 with no output; check CLI installation\n",
    )


# ---------------------------------------------------------------------------
# (c) config model read
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("config_text", "expected"),
    [
        ('model = "gpt-5.3-codex"\n', "gpt-5.3-codex"),
        ("model_reasoning_effort = 'high'\n  model = 'gpt-single'  # pinned\n", "gpt-single"),
        ('approval_policy = "never"\nmodel_reasoning_effort = "high"\n', "unknown"),
    ],
    ids=["double-quoted", "single-quoted", "missing-key"],
)
def test_config_model_read(tmp_path: pathlib.Path, config_text: str, expected: str) -> None:
    config = tmp_path / "config.toml"
    config.write_text(config_text, encoding="utf-8")

    assert codex_provider.read_config_model(config) == expected


def test_config_model_read_missing_file_is_unknown(tmp_path: pathlib.Path) -> None:
    assert codex_provider.read_config_model(tmp_path / "no-such-config.toml") == "unknown"


def test_config_model_cli_prints_unknown_for_a_missing_file(tmp_path: pathlib.Path) -> None:
    result = _run_cli(tmp_path, "config-model", str(tmp_path / "absent.toml"))

    assert (result.returncode, result.stdout) == (0, b"unknown\n")


# ---------------------------------------------------------------------------
# (d) JSONL usage parse
# ---------------------------------------------------------------------------


def test_usage_parse_writes_agent_text_and_returns_usage(tmp_path: pathlib.Path) -> None:
    jsonl = _write_lines(
        tmp_path / "raw.jsonl",
        '{"type":"thread.started","thread_id":"t"}',
        _AGENT_MESSAGE % "first",
        "{truncated",
        '{"type":"item.completed","item":{"type":"command_execution","text":"ignored"}}',
        _AGENT_MESSAGE % "second",
        _TURN_COMPLETED,
    )
    result_text = tmp_path / "result.txt"
    warnings: list[str] = []

    record = provider_usage.parse_codex_jsonl(jsonl, result_text, warn=warnings.append)

    assert record == {
        "input_tokens": 120,
        "output_tokens": 7,
        "cache_read_input_tokens": 40,
        "cache_creation_input_tokens": 0,
        "session_id": "t",
    }
    assert result_text.read_text(encoding="utf-8") == "first\nsecond"
    assert warnings == []
    assert provider_usage.compact_json(record) == (
        '{"input_tokens":120,"output_tokens":7,"cache_read_input_tokens":40,"cache_creation_input_tokens":0,'
        '"session_id":"t"}'
    )


@pytest.mark.parametrize(
    ("thread_lines", "expected"),
    [
        ((), None),
        (('{"type":"thread.started","thread_id":"  "}', _THREAD_STARTED), _THREAD_ID),
        ((_THREAD_STARTED, '{"type":"thread.started","thread_id":"later"}'), _THREAD_ID),
        (('{"type":"thread.started","thread_id":7}',), None),
    ],
    ids=["no-thread", "blank-id-skipped", "first-thread-wins", "non-string-id"],
)
def test_usage_parse_session_id_is_the_first_thread_started_id(
    tmp_path: pathlib.Path, thread_lines: tuple[str, ...], expected: str | None
) -> None:
    jsonl = _write_lines(tmp_path / "raw.jsonl", *thread_lines, _TURN_COMPLETED)

    record = provider_usage.parse_codex_jsonl(jsonl, tmp_path / "result.txt")

    assert record.get("session_id") == expected
    assert provider_usage.codex_thread_id(jsonl) == expected
    assert record["output_tokens"] == 7


def test_usage_parse_without_turn_completed_reports_no_usage_and_keeps_the_session(tmp_path: pathlib.Path) -> None:
    jsonl = _write_lines(tmp_path / "raw.jsonl", _THREAD_STARTED, _AGENT_MESSAGE % "only text")
    result_text = tmp_path / "result.txt"
    warnings: list[str] = []

    record = provider_usage.parse_codex_jsonl(jsonl, result_text, warn=warnings.append)

    assert record == {"captured": False, "reason": provider_usage.CODEX_NO_USAGE_REASON, "session_id": _THREAD_ID}
    assert result_text.read_text(encoding="utf-8") == "only text"
    assert warnings == ["provider_codex: WARNING: no turn.completed event found in JSONL — no usage captured"]


def test_codex_thread_id_reads_past_what_the_parse_refuses(tmp_path: pathlib.Path) -> None:
    jsonl = tmp_path / "raw.jsonl"
    jsonl.write_bytes(b"[1]\n\xff\xfe not utf-8\n" + _THREAD_STARTED.encode() + b"\n")

    assert provider_usage.codex_thread_id(jsonl) == _THREAD_ID
    assert provider_usage.codex_thread_id(tmp_path / "missing.jsonl") is None


def test_usage_parse_unreadable_stream_empties_the_result_file(tmp_path: pathlib.Path) -> None:
    result_text = tmp_path / "result.txt"
    result_text.write_text("stale answer", encoding="utf-8")

    with pytest.raises(OSError):
        provider_usage.parse_codex_jsonl(tmp_path / "missing.jsonl", result_text)

    assert result_text.read_text(encoding="utf-8") == ""


def test_usage_parse_malformed_usage_is_refused_before_writing(tmp_path: pathlib.Path) -> None:
    jsonl = _write_lines(tmp_path / "raw.jsonl", '{"type":"turn.completed","usage":{"input_tokens":"lots"}}')
    result_text = tmp_path / "result.txt"

    with pytest.raises(ValueError):
        provider_usage.parse_codex_jsonl(jsonl, result_text)

    assert not result_text.exists()


def test_parse_jsonl_cli_success_and_failures(tmp_path: pathlib.Path) -> None:
    good = _write_lines(tmp_path / "good.jsonl", _THREAD_STARTED, _AGENT_MESSAGE % "hi", _TURN_COMPLETED)
    bad = _write_lines(
        tmp_path / "bad.jsonl", _THREAD_STARTED, '{"type":"turn.completed","usage":{"output_tokens":null}}'
    )
    cut_short = _write_lines(tmp_path / "cut.jsonl", _THREAD_STARTED)
    bad_no_thread = _write_lines(tmp_path / "bad2.jsonl", '{"type":"turn.completed","usage":{"input_tokens":"x"}}')

    ok = _run_cli(tmp_path, "parse-jsonl", str(good), str(tmp_path / "good.txt"))
    unreadable = _run_cli(tmp_path, "parse-jsonl", str(tmp_path / "gone.jsonl"), str(tmp_path / "gone.txt"))
    malformed = _run_cli(tmp_path, "parse-jsonl", str(bad), str(tmp_path / "bad.txt"))
    no_usage = _run_cli(tmp_path, "parse-jsonl", str(cut_short), str(tmp_path / "cut.txt"))
    malformed_no_thread = _run_cli(tmp_path, "parse-jsonl", str(bad_no_thread), str(tmp_path / "bad2.txt"))

    assert ok.returncode == 0, ok.stderr
    assert json.loads(ok.stdout)["cache_read_input_tokens"] == 40
    assert json.loads(ok.stdout)["session_id"] == _THREAD_ID
    assert (tmp_path / "good.txt").read_text(encoding="utf-8") == "hi"

    assert unreadable.returncode == 1
    assert json.loads(unreadable.stdout)["captured"] is False
    assert b"cannot read jsonl_file" in unreadable.stderr

    assert malformed.returncode == 1
    refused = json.loads(malformed.stdout)
    assert (refused["captured"], refused["session_id"]) == (False, _THREAD_ID)
    assert refused["reason"].startswith("cannot parse the codex usage block: ")
    assert b"Traceback" not in malformed.stderr and b"cannot parse usage" in malformed.stderr
    assert "session_id" not in json.loads(malformed_no_thread.stdout)

    assert no_usage.returncode == 1
    assert json.loads(no_usage.stdout) == {
        "captured": False,
        "reason": provider_usage.CODEX_NO_USAGE_REASON,
        "session_id": _THREAD_ID,
    }


# ---------------------------------------------------------------------------
# (e) canonical_model_id stamping
# ---------------------------------------------------------------------------


def test_stamp_adds_canonical_model_id_last_and_leaves_the_input_alone() -> None:
    record = {"input_tokens": 1, "output_tokens": 2}

    stamped = provider_usage.stamp_canonical_model_id(record, "gpt-5.3-codex")

    assert list(stamped) == ["input_tokens", "output_tokens", "canonical_model_id"]
    assert stamped["canonical_model_id"] == "gpt-5.3-codex"
    assert "canonical_model_id" not in record


def test_stamp_model_cli_prints_compact_json(tmp_path: pathlib.Path) -> None:
    result = _run_cli(tmp_path, "stamp-model", '{"input_tokens": 1, "canonical_model_id": "old"}', "gpt-new")
    refused = _run_cli(tmp_path, "stamp-model", "[1]", "gpt-new")

    assert (result.returncode, result.stdout) == (0, b'{"input_tokens":1,"canonical_model_id":"gpt-new"}\n')
    assert (refused.returncode, refused.stdout) == (1, b"")


_STARTED = "2026-01-02T03:01:00+00:00"


@pytest.mark.parametrize(
    ("stream_lines", "expected"),
    [((_THREAD_STARTED, _TURN_COMPLETED), _THREAD_ID), ((_TURN_COMPLETED,), "unknown"), (None, "unknown")],
    ids=["thread-started", "no-thread-started", "no-stream"],
)
def test_record_session_cli_puts_the_stream_session_on_the_call_line(
    tmp_path: pathlib.Path, stream_lines: tuple[str, ...] | None, expected: str
) -> None:
    sessions = tmp_path / "dispatch-sessions.txt"
    sessions.write_text(f"claude-id\t2026-01-02T03:00:00+00:00\n\t{_STARTED}\n", encoding="utf-8")
    stream = [] if stream_lines is None else [str(_write_lines(tmp_path / "stream.jsonl", *stream_lines))]

    result = _run_cli(tmp_path, "record-session", str(sessions), _STARTED, *stream)

    assert (result.returncode, result.stdout, result.stderr) == (0, f"{expected}\n".encode(), b"")
    assert sessions.read_text(encoding="utf-8") == f"claude-id\t2026-01-02T03:00:00+00:00\n{expected}\t{_STARTED}\n"


def test_record_session_cli_refuses_a_file_without_the_call_line(tmp_path: pathlib.Path) -> None:
    sessions = tmp_path / "dispatch-sessions.txt"
    sessions.write_text(f"named\t{_STARTED}\n", encoding="utf-8")

    unmatched = _run_cli(tmp_path, "record-session", str(sessions), _STARTED)
    missing = _run_cli(tmp_path, "record-session", str(tmp_path / "absent.txt"), _STARTED)

    assert (unmatched.returncode, unmatched.stdout) == (1, b"")
    assert str(sessions).encode() in unmatched.stderr and b"no line with an empty id" in unmatched.stderr
    assert sessions.read_text(encoding="utf-8") == f"named\t{_STARTED}\n"
    assert (missing.returncode, missing.stdout) == (1, b"")
    assert b"absent.txt" in missing.stderr


# ---------------------------------------------------------------------------
# provider_codex.sh reaches the module through pp_run_ops
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("codex_home", [False, True], ids=["home-default", "codex-home-set"])
def test_provider_parse_output_stamps_the_configured_model(tmp_path: pathlib.Path, codex_home: bool) -> None:
    """The model is read from $CODEX_HOME/config.toml when CODEX_HOME is set, else $HOME/.codex/config.toml."""
    home = tmp_path / "home"
    home.mkdir()
    config_dir = tmp_path / "codex-config" if codex_home else home / ".codex"
    config_dir.mkdir(parents=True)
    (config_dir / "config.toml").write_text('model = "gpt-from-config"\n', encoding="utf-8")
    if codex_home:
        # A config under $HOME/.codex is ignored once CODEX_HOME moves the directory.
        (home / ".codex").mkdir()
        (home / ".codex" / "config.toml").write_text('model = "gpt-from-home"\n', encoding="utf-8")
    jsonl = _write_lines(tmp_path / "raw.jsonl", _AGENT_MESSAGE % "done", _TURN_COMPLETED)
    script = tmp_path / "parse.sh"
    script.write_text(
        "set -euo pipefail\n"
        f'export SCRIPT_DIR="{_TEAM_DIR / "scripts" / "wake"}"\n'
        f'source "{_PROVIDER}"\n'
        'echo "config=$(codex_read_model_from_config)"\n'
        f'provider_parse_output "{jsonl}" "{tmp_path / "result.txt"}" ""\n'
        f'provider_parse_output "{jsonl}" "{tmp_path / "pinned.txt"}" "gpt-pinned"\n',
        encoding="utf-8",
    )
    extra_env = {"PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp")}
    if codex_home:
        extra_env["CODEX_HOME"] = str(config_dir)
    env = build_scrubbed_env(home_dir=home, extra_env=extra_env)

    result = subprocess.run(
        ["bash", str(script)],
        capture_output=True,
        text=True,
        env=env,
        cwd=str(tmp_path),
        timeout=60,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    config_line, unpinned, pinned = result.stdout.splitlines()
    assert config_line == "config=gpt-from-config"
    assert json.loads(unpinned)["canonical_model_id"] == "gpt-from-config"
    assert "canonical_model_id" not in json.loads(pinned)
    assert (tmp_path / "result.txt").read_text(encoding="utf-8") == "done"


def test_provider_parse_output_hands_on_the_parsers_failure_record(tmp_path: pathlib.Path) -> None:
    malformed = _write_lines(
        tmp_path / "bad.jsonl", _THREAD_STARTED, '{"type":"turn.completed","usage":{"input_tokens":"lots"}}'
    )
    cut_short = _write_lines(tmp_path / "cut.jsonl", _THREAD_STARTED)
    script = tmp_path / "parse.sh"
    script.write_text(
        "set -uo pipefail\n"
        f'export SCRIPT_DIR="{_TEAM_DIR / "scripts" / "wake"}"\n'
        f'source "{_PROVIDER}"\n'
        f'provider_parse_output "{malformed}" "{tmp_path / "bad.txt"}" "gpt-pinned"; echo "exit=$?"\n'
        f'provider_parse_output "{cut_short}" "{tmp_path / "cut.txt"}" "gpt-pinned"; echo "exit=$?"\n',
        encoding="utf-8",
    )
    env = build_scrubbed_env(home_dir=tmp_path / "home", extra_env={"PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path)})

    result = subprocess.run(
        ["bash", str(script)], capture_output=True, text=True, env=env, cwd=str(tmp_path), timeout=60, check=False
    )

    refused, refused_exit, no_usage, no_usage_exit = result.stdout.splitlines()
    assert (refused_exit, no_usage_exit) == ("exit=1", "exit=1"), result.stderr
    assert json.loads(refused)["session_id"] == json.loads(no_usage)["session_id"] == _THREAD_ID
    assert json.loads(refused)["reason"].startswith("cannot parse the codex usage block")
    assert json.loads(no_usage)["reason"] == provider_usage.CODEX_NO_USAGE_REASON
