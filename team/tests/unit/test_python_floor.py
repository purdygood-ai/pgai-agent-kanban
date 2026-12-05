"""
test_python_floor.py -- the Python-side 3.12+ check a script runs before its imports.

  1. python_too_old compares major.minor against the floor: 3.11.x is too
     old, 3.12.0 and later are not.
  2. The floor is the one the shell guard (scripts/lib/python_version_guard.sh)
     enforces, and both print the same error key.
  3. require_python returns silently on a current interpreter, and on an old
     one prints the dual-channel refusal (naming the version found, the floor
     and the program) and exits 1, with a remedy that re-runs the same
     command line under a newer interpreter.
"""

from __future__ import annotations

import pathlib
import re
import shlex
import sys

import pytest

from pgai_agent_kanban.lib import python_floor
from pgai_agent_kanban.lib.error_contract import parse_error_contract

_GUARD_SH = pathlib.Path(__file__).resolve().parents[2] / "scripts" / "lib" / "python_version_guard.sh"


@pytest.mark.parametrize(
    ("version", "too_old"),
    [((3, 9, 25), True), ((3, 11, 9), True), ((3, 12, 0), False), ((3, 13, 1), False), ((4, 0, 0), False)],
)
def test_python_too_old_compares_major_and_minor_against_the_floor(version: tuple, too_old: bool) -> None:
    assert python_floor.python_too_old(version) is too_old


def test_the_floor_and_error_key_match_the_shell_guard() -> None:
    guard = _GUARD_SH.read_text(encoding="utf-8")
    assert "10#$min >= 12" in guard
    assert python_floor.MIN_PYTHON == (3, 12)
    assert re.search(rf"\b{re.escape(python_floor.PYTHON_TOO_OLD)}\b", guard)


def test_require_python_returns_silently_on_a_current_interpreter(capsys: pytest.CaptureFixture[str]) -> None:
    python_floor.require_python("x.py", ["x.py"])
    assert capsys.readouterr() == ("", "")


def test_require_python_refuses_an_old_interpreter_and_exits_1(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: pathlib.Path
) -> None:
    monkeypatch.setattr(sys, "version_info", (3, 10, 4, "final", 0))
    monkeypatch.setattr(python_floor, "_modern_interpreter", lambda: "/opt/py/bin/python3.12")
    script = tmp_path / "tool dir" / "run.py"

    with pytest.raises(SystemExit) as caught:
        python_floor.require_python("run.py", [str(script), "--plan", "a b.json"])

    assert caught.value.code == 1
    triple = parse_error_contract(capsys.readouterr().err)
    assert triple is not None
    assert triple["error"] == "python_version_guard.too_old"
    assert "is 3.10.4" in triple["message"] and "Python 3.12 or newer" in triple["message"]
    assert "run.py stopped before its imports" in triple["message"]
    assert shlex.split(triple["remedy"]) == ["/opt/py/bin/python3.12", str(script), "--plan", "a b.json"]
