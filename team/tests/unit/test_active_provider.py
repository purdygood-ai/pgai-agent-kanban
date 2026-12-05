"""
test_active_provider.py
=======================
read_active_provider (scripts/lib/active_provider.sh) names the provider
kanban.cfg [providers] active selects, and says so on stderr whenever it
falls back to 'claude'.

What is locked in:
  - The answer and the stderr line for a missing kanban.cfg, an absent key,
    an empty value, a mixed-case value, a value with whitespace around it
    (or inside it: every space, tab and carriage return is dropped) and an
    unrecognized value; the status is 0 in every case.
  - The library works when it is the only file a script sources, by an
    absolute path or a relative one from another directory.
  - Counted under strace, sourcing the library and asking once starts one
    awk for kanban.cfg and no tr or dirname; asked inside a load scope
    already open on that kanban.cfg (as load_config holds one), it answers
    from the scope's copy and starts no program of its own.
"""

from __future__ import annotations

import os
import pathlib

import pytest

from pgai_agent_kanban.reports.process_starts import summarise
from tests.fixtures.binary_guard import require_binary
from tests.unit.shell_harness import BashResult, run_bash

_LIB_DIR = pathlib.Path(__file__).resolve().parents[2] / "scripts" / "lib"
_LIB = _LIB_DIR / "active_provider.sh"
_INI_LIB = _LIB_DIR / "ini_parser.sh"

_UNSET = "active_provider.sh: kanban.cfg [providers] active is unset or empty; defaulting to 'claude'\n"


def _unrecognized(value: str) -> str:
    return (
        f"active_provider.sh: unrecognized provider '{value}' in kanban.cfg [providers] active; "
        "valid values: claude codex; defaulting to 'claude'\n"
    )


def _ask(tmp_path: pathlib.Path, root: pathlib.Path, *, prelude: str = "", cwd: pathlib.Path | None = None) -> BashResult:
    """Source the library on its own, ask once for *root*, and echo the status."""
    script = (
        f'{prelude}source "$AP_LIB"\n'
        'read_active_provider "$AP_ROOT"\n'
        'printf "status=%s\\n" "$?"\n'
    )
    return run_bash(tmp_path, script, extra_env={"AP_LIB": str(_LIB), "AP_ROOT": str(root)}, cwd=cwd or tmp_path)


# (kanban.cfg text, or None for no file; expected stdout; expected stderr)
_CASES = [
    pytest.param(None, "claude", "<missing>", id="no-kanban-cfg"),
    pytest.param("[paths]\nx = 1\n", "claude", _UNSET, id="no-providers-section"),
    pytest.param("[providers]\nother = codex\n", "claude", _UNSET, id="absent-key"),
    pytest.param("[providers]\nactive =\n", "claude", _UNSET, id="empty-value"),
    pytest.param("[providers]\nactive = codex\n", "codex", "", id="codex"),
    pytest.param("[providers]\nactive = claude\n", "claude", "", id="claude"),
    pytest.param("[providers]\nactive = CoDeX\n", "codex", "", id="mixed-case"),
    pytest.param("[providers]\nactive = CLAUDE\n", "claude", "", id="upper-case"),
    pytest.param("[providers]\nactive = \t codex \t \n", "codex", "", id="surrounding-whitespace"),
    pytest.param("[providers]\r\nactive = Codex\r\n", "codex", "", id="crlf"),
    pytest.param("[providers]\nactive = co dex\n", "codex", "", id="inner-space-dropped"),
    pytest.param("[providers]\nactive = codex # the other one\n", "codex", "", id="inline-comment"),
    pytest.param("[providers]\nactive = Gemini\n", "claude", _unrecognized("gemini"), id="unrecognized"),
    pytest.param("[providers]\nactive = codex\nactive = claude\n", "codex", "", id="first-occurrence-wins"),
]


@pytest.mark.parametrize("cfg_text, answer, stderr", _CASES)
def test_read_active_provider_answers_and_narrates_as_kanban_cfg_says(
    tmp_path: pathlib.Path, cfg_text: str | None, answer: str, stderr: str
) -> None:
    root = tmp_path / "root"
    root.mkdir()
    cfg = root / "kanban.cfg"
    if cfg_text is not None:
        cfg.write_bytes(cfg_text.encode("utf-8"))
    else:
        stderr = f"active_provider.sh: kanban.cfg not found at '{cfg}'; defaulting to 'claude'\n"
    result = _ask(tmp_path, root)
    assert result.returncode == 0, result.stderr
    assert result.stdout == f"{answer}\nstatus=0\n"
    assert result.stderr == stderr


def test_a_missing_root_argument_answers_claude_naming_the_argument(tmp_path: pathlib.Path) -> None:
    result = run_bash(tmp_path, 'source "$AP_LIB"\nread_active_provider\n', extra_env={"AP_LIB": str(_LIB)})
    assert (result.returncode, result.stdout) == (0, "claude\n")
    assert result.stderr == "active_provider.sh: read_active_provider: kanban_root argument is required\n"


def test_the_library_sourced_by_a_relative_path_from_another_directory_reads_kanban_cfg(
    tmp_path: pathlib.Path,
) -> None:
    root = tmp_path / "root"
    root.mkdir()
    (root / "kanban.cfg").write_text("[providers]\nactive = codex\n", encoding="utf-8")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    relative = os.path.relpath(_LIB, elsewhere)
    script = f'source "{relative}"\ncd /\nread_active_provider "$AP_ROOT"\n'
    result = run_bash(tmp_path, script, extra_env={"AP_ROOT": str(root)}, cwd=elsewhere)
    assert (result.returncode, result.stdout, result.stderr) == (0, "codex\n", "")


def _trace(tmp_path: pathlib.Path, body: str, root: pathlib.Path) -> tuple[BashResult, str]:
    strace = require_binary("strace", label="active-provider")
    out = tmp_path / "trace.txt"
    command = f'"{strace.path}" -f -e trace=process -o "{out}" bash -c "$AP_BODY"'
    env = {"AP_LIB": str(_LIB), "AP_INI_LIB": str(_INI_LIB), "AP_ROOT": str(root), "AP_BODY": body}
    result = run_bash(tmp_path, command, extra_env=env, cwd=tmp_path)
    if not out.exists() and "ptrace" in result.stderr:
        print(f"\n[active-provider] SKIP — strace cannot trace on this host: {result.stderr.strip()}", flush=True)
        pytest.skip("strace cannot trace on this host")
    return result, out.read_text(encoding="utf-8")


def test_sourcing_and_asking_starts_one_awk_and_no_tr_or_dirname(tmp_path: pathlib.Path) -> None:
    root = tmp_path / "root"
    root.mkdir()
    (root / "kanban.cfg").write_text("[providers]\nactive = \t CoDeX \n", encoding="utf-8")
    body = 'source "$AP_LIB"\nv="$(read_active_provider "$AP_ROOT")"\nprintf %s "$v"'
    result, trace = _trace(tmp_path, body, root)
    assert (result.returncode, result.stdout) == (0, "codex"), result.stderr
    programs = dict(summarise(trace).programs)
    assert programs.get("awk") == 1, trace
    assert "tr" not in programs and "dirname" not in programs, programs


def test_asking_inside_a_load_scope_on_kanban_cfg_starts_no_program_of_its_own(tmp_path: pathlib.Path) -> None:
    root = tmp_path / "root"
    root.mkdir()
    (root / "kanban.cfg").write_text("[providers]\nactive = codex\n", encoding="utf-8")
    body = (
        'source "$AP_INI_LIB"\nsource "$AP_LIB"\nini_scope_open "$AP_ROOT/kanban.cfg"\n'
        'read_active_provider "$AP_ROOT"\nread_active_provider "$AP_ROOT"\nini_scope_close "$AP_ROOT/kanban.cfg"'
    )
    result, trace = _trace(tmp_path, body, root)
    assert (result.returncode, result.stdout) == (0, "codex\ncodex\n"), result.stderr
    assert dict(summarise(trace).programs) == {"bash": 1, "awk": 1}, trace
