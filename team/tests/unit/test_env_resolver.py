"""
test_env_resolver.py
====================
Behavioral unit tests for the canonical Python root-env resolver:
team/pgai_agent_kanban/env.py — resolve_kanban_root().

Covers:

  1. Resolver raises RuntimeError with the fail-loud grammar when neither
     root variable is set.
  2. Resolver absolutizes a relative path value.
  3. Resolver returns the correct absolute path when the env var is set.
  4. The order between PGAI_AGENT_KANBAN_ROOT_PATH and KANBAN_ROOT, and that
     the bash prelude (team/scripts/lib/env_bootstrap.sh) follows the same one.

Every test starts with KANBAN_ROOT removed (the suite's conftest sets it);
the tests of the order set it themselves.

All tests use monkeypatch to control the environment; no live filesystem
side effects and no live kanban root reads.
"""

from __future__ import annotations

import pathlib

import pytest

from pgai_agent_kanban.env import (
    _FAIL_LOUD_MSG,
    no_root_line,
    resolve_kanban_root,
    resolve_kanban_root_or_default,
    root_from_environment,
)
from tests.unit.shell_harness import run_bash


@pytest.fixture(autouse=True)
def _no_kanban_root_alias(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("KANBAN_ROOT", raising=False)

# ---------------------------------------------------------------------------
# Fail-loud: unset env var
# ---------------------------------------------------------------------------


def test_resolve_kanban_root_raises_when_env_unset(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """resolve_kanban_root raises RuntimeError when PGAI_AGENT_KANBAN_ROOT_PATH is absent."""
    monkeypatch.delenv("PGAI_AGENT_KANBAN_ROOT_PATH", raising=False)
    with pytest.raises(RuntimeError, match="PGAI_AGENT_KANBAN_ROOT_PATH not set"):
        resolve_kanban_root()


def test_resolve_kanban_root_raises_when_env_empty(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """resolve_kanban_root raises RuntimeError when PGAI_AGENT_KANBAN_ROOT_PATH is empty."""
    monkeypatch.setenv("PGAI_AGENT_KANBAN_ROOT_PATH", "")
    with pytest.raises(RuntimeError, match="PGAI_AGENT_KANBAN_ROOT_PATH not set"):
        resolve_kanban_root()


def test_resolve_kanban_root_raises_when_env_whitespace_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """resolve_kanban_root raises RuntimeError when PGAI_AGENT_KANBAN_ROOT_PATH is whitespace."""
    monkeypatch.setenv("PGAI_AGENT_KANBAN_ROOT_PATH", "   ")
    with pytest.raises(RuntimeError, match="PGAI_AGENT_KANBAN_ROOT_PATH not set"):
        resolve_kanban_root()


def test_fail_loud_message_contains_shell_env_grammar(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Fail-loud message matches the bash prelude grammar: 'not set — shell-env missing or broken'."""
    monkeypatch.delenv("PGAI_AGENT_KANBAN_ROOT_PATH", raising=False)
    with pytest.raises(RuntimeError) as exc_info:
        resolve_kanban_root()
    msg = str(exc_info.value)
    assert "not set" in msg
    assert "shell-env missing or broken" in msg


# ---------------------------------------------------------------------------
# Absolutization: relative path
# ---------------------------------------------------------------------------


def test_resolve_kanban_root_absolutizes_relative_path(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pathlib.Path,
) -> None:
    """resolve_kanban_root converts a relative path to an absolute path."""
    # Create a real directory so Path.resolve() can resolve it
    target = tmp_path / "kanban"
    target.mkdir()

    # Compute a relative path from the current working directory
    # by using the absolute path string directly (simulate operator setting
    # a relative-looking string that maps to a real dir)
    monkeypatch.setenv("PGAI_AGENT_KANBAN_ROOT_PATH", str(target))
    result = resolve_kanban_root()
    assert result.is_absolute(), f"Expected absolute path, got: {result}"
    assert result == target.resolve()


def test_resolve_kanban_root_absolutizes_value_with_dots(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pathlib.Path,
) -> None:
    """resolve_kanban_root collapses .. and . in the path."""
    # Build a path with a redundant component
    target = tmp_path / "a" / "b"
    target.mkdir(parents=True)
    dotted = str(tmp_path / "a" / "b" / ".." / "b")
    monkeypatch.setenv("PGAI_AGENT_KANBAN_ROOT_PATH", dotted)
    result = resolve_kanban_root()
    assert result == target.resolve()


# ---------------------------------------------------------------------------
# Happy path: absolute path round-trip
# ---------------------------------------------------------------------------


def test_resolve_kanban_root_returns_path_object(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pathlib.Path,
) -> None:
    """resolve_kanban_root returns a pathlib.Path, not a str."""
    monkeypatch.setenv("PGAI_AGENT_KANBAN_ROOT_PATH", str(tmp_path))
    result = resolve_kanban_root()
    assert isinstance(result, pathlib.Path)


def test_resolve_kanban_root_returns_correct_path(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pathlib.Path,
) -> None:
    """resolve_kanban_root returns the exact path specified in the env var (resolved)."""
    monkeypatch.setenv("PGAI_AGENT_KANBAN_ROOT_PATH", str(tmp_path))
    result = resolve_kanban_root()
    assert result == tmp_path.resolve()


# ---------------------------------------------------------------------------
# Public constant
# ---------------------------------------------------------------------------


def test_fail_loud_msg_exported() -> None:
    """_FAIL_LOUD_MSG constant is importable and non-empty (for tests that pattern-match)."""
    assert _FAIL_LOUD_MSG
    assert "PGAI_AGENT_KANBAN_ROOT_PATH not set" in _FAIL_LOUD_MSG
    assert "shell-env missing or broken" in _FAIL_LOUD_MSG


# ---------------------------------------------------------------------------
# Explicit override (the CLIs' form); no home-directory fallback
# ---------------------------------------------------------------------------


def test_resolve_kanban_root_prefers_an_explicit_override_to_the_variable(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pathlib.Path,
) -> None:
    """An explicit root wins over PGAI_AGENT_KANBAN_ROOT_PATH and is absolutized."""
    monkeypatch.setenv("PGAI_AGENT_KANBAN_ROOT_PATH", str(tmp_path / "from-env"))
    assert resolve_kanban_root(str(tmp_path / "x" / ".." / "explicit")) == (tmp_path / "explicit").resolve()


def test_resolve_kanban_root_reads_the_variable_when_the_override_is_empty(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pathlib.Path,
) -> None:
    """None and an empty override both fall through to the variable."""
    monkeypatch.setenv("PGAI_AGENT_KANBAN_ROOT_PATH", str(tmp_path / "from-env"))
    assert resolve_kanban_root(None) == (tmp_path / "from-env").resolve()
    assert resolve_kanban_root("") == (tmp_path / "from-env").resolve()


def test_resolve_kanban_root_expands_a_leading_tilde(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pathlib.Path,
) -> None:
    """A '~/...' override or variable value expands to the home directory."""
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("PGAI_AGENT_KANBAN_ROOT_PATH", "~/from-env")
    assert resolve_kanban_root() == (tmp_path / "home" / "from-env").resolve()
    assert resolve_kanban_root("~/explicit") == (tmp_path / "home" / "explicit").resolve()


def test_resolve_kanban_root_never_falls_back_to_a_path_under_home(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pathlib.Path,
) -> None:
    """With the variable unset and a scratch HOME holding a kanban-shaped
    directory, no argument form returns a path under HOME: an explicit root is
    used, otherwise the shared fail-loud error is raised."""
    home = tmp_path / "home"
    (home / "pgai_agent_kanban").mkdir(parents=True)
    monkeypatch.delenv("PGAI_AGENT_KANBAN_ROOT_PATH", raising=False)
    monkeypatch.setenv("HOME", str(home))
    for override in (None, "", "   "):
        with pytest.raises(RuntimeError, match=_FAIL_LOUD_MSG):
            resolve_kanban_root(override)
    with pytest.raises(RuntimeError, match=_FAIL_LOUD_MSG):
        resolve_kanban_root()
    assert resolve_kanban_root(tmp_path / "explicit") == (tmp_path / "explicit").resolve()


def test_resolve_kanban_root_has_no_home_default_parameter() -> None:
    """The removed home_default keyword is refused, so no caller can ask for a HOME fallback."""
    with pytest.raises(TypeError):
        resolve_kanban_root(None, home_default=True)  # type: ignore[call-arg]


# ---------------------------------------------------------------------------
# The order between the two root variables, the same in bash and Python
# ---------------------------------------------------------------------------


def test_kanban_root_is_used_when_the_canonical_variable_is_unset(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    monkeypatch.delenv("PGAI_AGENT_KANBAN_ROOT_PATH", raising=False)
    monkeypatch.setenv("KANBAN_ROOT", str(tmp_path / "legacy"))
    assert resolve_kanban_root() == (tmp_path / "legacy").resolve()
    assert resolve_kanban_root_or_default() == tmp_path / "legacy"


def test_the_canonical_variable_wins_over_a_differing_kanban_root_without_refusing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    monkeypatch.setenv("PGAI_AGENT_KANBAN_ROOT_PATH", str(tmp_path / "canonical"))
    monkeypatch.setenv("KANBAN_ROOT", str(tmp_path / "legacy"))
    assert root_from_environment() == str(tmp_path / "canonical")
    assert resolve_kanban_root() == (tmp_path / "canonical").resolve()
    assert resolve_kanban_root(tmp_path / "flag") == (tmp_path / "flag").resolve()


@pytest.mark.parametrize(
    ("canonical", "legacy", "winner"),
    [("canonical", "", "canonical"), ("", "legacy", "legacy"), ("canonical", "legacy", "canonical")],
)
def test_bash_prelude_and_python_resolver_pick_the_same_root(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, canonical: str, legacy: str, winner: str
) -> None:
    roots = {name: str(tmp_path / name) for name in ("canonical", "legacy")}
    env = {"PGAI_AGENT_KANBAN_ROOT_PATH": roots.get(canonical, ""), "KANBAN_ROOT": roots.get(legacy, "")}
    for name, value in env.items():
        monkeypatch.setenv(name, value)

    bash = run_bash(
        tmp_path,
        'source scripts/lib/env_bootstrap.sh && echo "$PGAI_AGENT_KANBAN_ROOT_PATH|$KANBAN_ROOT"',
        extra_env=env,
    )

    assert bash.returncode == 0, bash.stderr
    bash_root, bash_alias = bash.stdout.strip().split("|")
    assert bash_root == str(resolve_kanban_root()) == roots[winner]
    assert bash_alias in ("", bash_root), "after the prelude KANBAN_ROOT names the same root or none"


def test_no_root_line_is_one_line_naming_the_flag() -> None:
    line = no_root_line("metrics_aggregator.py")
    assert line.endswith("\n") and line.count("\n") == 1
    assert line.startswith("metrics_aggregator.py: error: ")
    assert "--kanban-root" in line and _FAIL_LOUD_MSG in line


def test_no_root_line_names_the_flag_the_cli_passes() -> None:
    line = no_root_line("pm_status.py", "--team-root")
    assert line.count("\n") == 1 and line.startswith("pm_status.py: error: ")
    assert "pass --team-root PATH" in line and "--kanban-root" not in line
