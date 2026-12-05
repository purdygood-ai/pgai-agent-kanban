"""
test_env_bootstrap_bash.py
==========================
Behavioral unit tests for team/scripts/lib/env_bootstrap.sh.

Tests exercise the four acceptance criteria for the source-then-fail-loud
prelude contract:

  1. Unset env + shell-env present → PGAI_AGENT_KANBAN_ROOT_PATH is set,
     absolutized, and no output is written to stdout.
  2. Unset env + shell-env absent → exits 1 with the exact missing-or-broken
     error message on stderr.
  3. Pre-set PGAI_AGENT_KANBAN_ROOT_PATH → prelude leaves the value unchanged;
     shell-env's value (if any) is not substituted.
  4. Sourcing the prelude twice → idempotent; no duplicate exports, no errors.
  5. A root preset in either variable → that root's shell-env is sourced
     (once per shell, nounset lifted, a syntax error reported by bash) and
     the caller's root is kept over the one shell-env exports.

Each test builds a synthetic kanban root layout inside pytest's tmp_path and
writes a small "caller" shell script at the correct entry-point depth.  This
gives BASH_SOURCE[1] a real path so the walk-upward derivation can function.

The caller scripts mirror real entry-point patterns:
  - scripts/caller.sh          (top-level operator command, depth 1)
  - scripts/cm/caller.sh       (CM command, depth 2)
  - scripts/dashboard/caller.sh (dashboard pane, depth 2)
  - scripts/cleanup/caller.sh  (cleanup job, depth 2)
  - scripts/migrations/caller.sh (upgrade migration, depth 2)
  - scripts/migrate/caller.sh  (one-time migrate script, depth 2)

ENV HYGIENE
-----------
Tests use extra_env to pass only what the subprocess needs.  The parent
conftest's _block_live_kanban_writes fixture points both root variables at
a throwaway root, and the prelude reads KANBAN_ROOT when
PGAI_AGENT_KANBAN_ROOT_PATH is unset, so a test of the derive-from-location
path blanks both (``_NO_ROOT_ENV``).
"""

from __future__ import annotations

import pathlib
import stat

import pytest

from tests.unit.shell_harness import run_bash

# Path to the script under test, relative to the team/ directory where pytest runs.
_PRELUDE = pathlib.Path("scripts/lib/env_bootstrap.sh")
# The helpers the prelude sources from its own directory.
_PATH_BUILTINS = pathlib.Path("scripts/lib/path_builtins.sh")
_ERROR_CONTRACT = pathlib.Path("scripts/lib/error_contract.sh")
_KANBAN_ROOT_OPTION = pathlib.Path("scripts/lib/kanban_root_option.sh")

# Neither root variable set: the prelude derives the root from the caller.
_NO_ROOT_ENV = {"PGAI_AGENT_KANBAN_ROOT_PATH": "", "KANBAN_ROOT": ""}


# ---------------------------------------------------------------------------
# Shared helper: build a synthetic kanban root layout
# ---------------------------------------------------------------------------


def _make_root(
    tmp_path: pathlib.Path,
    *,
    with_shell_env: bool = True,
    shell_env_exports_root: bool = True,
) -> pathlib.Path:
    """Build a minimal synthetic root directory for prelude tests.

    Layout created:
        tmp_path/
            shell-env          (optional)
            scripts/
                lib/
                    env_bootstrap.sh  → symlink or copy pointing to _PRELUDE
                    path_builtins.sh  → copy of the helpers it sources
                    error_contract.sh, kanban_root_option.sh → copies likewise
                cm/
                dashboard/
                cleanup/
                migrations/
                migrate/

    Parameters
    ----------
    tmp_path:
        The pytest tmp_path fixture value.  All directories are created here.
    with_shell_env:
        When True (default), creates a shell-env file that exports
        PGAI_AGENT_KANBAN_ROOT_PATH to the candidate root value.
    shell_env_exports_root:
        When True (default), the shell-env file exports the canonical env var.
        Set to False to test a "broken" shell-env scenario.

    Returns
    -------
    pathlib.Path
        The synthetic root directory (tmp_path itself).
    """
    root = tmp_path
    lib_dir = root / "scripts" / "lib"
    lib_dir.mkdir(parents=True, exist_ok=True)
    (root / "scripts" / "cm").mkdir(parents=True, exist_ok=True)
    (root / "scripts" / "dashboard").mkdir(parents=True, exist_ok=True)
    (root / "scripts" / "cleanup").mkdir(parents=True, exist_ok=True)
    (root / "scripts" / "migrations").mkdir(parents=True, exist_ok=True)
    (root / "scripts" / "migrate").mkdir(parents=True, exist_ok=True)

    # Copy the prelude script into the synthetic root's lib dir so the caller
    # can source it via a relative path from its own location.
    prelude_text = _PRELUDE.read_text(encoding="utf-8")
    prelude_dest = lib_dir / "env_bootstrap.sh"
    prelude_dest.write_text(prelude_text, encoding="utf-8")
    prelude_dest.chmod(stat.S_IRWXU | stat.S_IRGRP | stat.S_IXGRP | stat.S_IROTH | stat.S_IXOTH)
    (lib_dir / "path_builtins.sh").write_text(_PATH_BUILTINS.read_text(encoding="utf-8"), encoding="utf-8")
    (lib_dir / "error_contract.sh").write_text(_ERROR_CONTRACT.read_text(encoding="utf-8"), encoding="utf-8")
    (lib_dir / "kanban_root_option.sh").write_text(_KANBAN_ROOT_OPTION.read_text(encoding="utf-8"), encoding="utf-8")

    if with_shell_env:
        if shell_env_exports_root:
            # shell-env uses $_eb_candidate (the prelude's internal variable
            # that holds the derived root) to export the canonical env var.
            shell_env_text = 'export PGAI_AGENT_KANBAN_ROOT_PATH="${_eb_candidate}"\n'
        else:
            # A broken shell-env that does NOT set the env var.
            shell_env_text = "# shell-env present but does not export root\n"
        (root / "shell-env").write_text(shell_env_text, encoding="utf-8")

    return root


def _write_caller(
    root: pathlib.Path,
    *,
    subdir: str = "",
    extra_lines: str = "",
) -> pathlib.Path:
    """Write a minimal caller script at the correct entry-point depth.

    Parameters
    ----------
    root:
        The synthetic kanban root (tmp_path).
    subdir:
        Optional sub-directory under scripts/ (e.g. "cm", "dashboard").
        When empty, the caller is placed directly under scripts/.
    extra_lines:
        Optional bash lines appended after the source call (e.g. to echo
        the env var value).

    Returns
    -------
    pathlib.Path
        Absolute path to the created caller script.
    """
    script_dir = root / "scripts" / subdir if subdir else root / "scripts"

    # Path from caller's directory to env_bootstrap.sh in lib/.
    # From scripts/:           ./lib/env_bootstrap.sh
    # From scripts/cm/:        ../lib/env_bootstrap.sh
    # From scripts/dashboard/: ../lib/env_bootstrap.sh
    lib_rel = "lib/env_bootstrap.sh" if not subdir else "../lib/env_bootstrap.sh"

    caller_text = (
        "#!/usr/bin/env bash\n"
        "set -euo pipefail\n"
        f"# shellcheck source={lib_rel}\n"
        f'source "$(dirname "${{BASH_SOURCE[0]}}")/{lib_rel}"\n'
    )
    if extra_lines:
        caller_text += extra_lines + "\n"

    caller_path = script_dir / "caller.sh"
    caller_path.write_text(caller_text, encoding="utf-8")
    caller_path.chmod(stat.S_IRWXU | stat.S_IRGRP | stat.S_IXGRP | stat.S_IROTH | stat.S_IXOTH)
    return caller_path


# ---------------------------------------------------------------------------
# Criterion 1: unset env + shell-env present → env set, absolutized, no stdout
# ---------------------------------------------------------------------------


def test_root_derived_and_exported_when_shell_env_present(
    tmp_path: pathlib.Path,
) -> None:
    """Prelude sets PGAI_AGENT_KANBAN_ROOT_PATH from shell-env when env is unset.

    Verifies: no stdout output; exit code 0; env var is set to the absolutized
    candidate root derived from the caller's location.
    """
    root = _make_root(tmp_path, with_shell_env=True)
    caller = _write_caller(root, extra_lines='echo "ROOT=${PGAI_AGENT_KANBAN_ROOT_PATH}"')

    result = run_bash(
        tmp_path,
        f"bash {caller!s}",
        extra_env=_NO_ROOT_ENV,
    )

    assert result.returncode == 0, f"unexpected failure:\n{result.stderr}"
    # stdout must contain the ROOT= line with the absolutized path
    assert "ROOT=" in result.stdout
    # The exported value must be the absolutized synthetic root
    exported_root = result.stdout.strip().removeprefix("ROOT=")
    assert pathlib.Path(exported_root).is_absolute(), f"exported root is not absolute: {exported_root!r}"
    # No stray output beyond the echo we added
    assert result.stdout.count("\n") <= 1, f"unexpected extra stdout lines:\n{result.stdout!r}"


def test_root_is_absolutized_on_success(tmp_path: pathlib.Path) -> None:
    """The exported root path is an absolutized (realpath) value.

    Verifies that the prelude calls realpath (or equivalent) before exporting
    so downstream scripts receive a fully-resolved path.
    """
    root = _make_root(tmp_path, with_shell_env=True)
    caller = _write_caller(root, extra_lines='echo "ROOT=${PGAI_AGENT_KANBAN_ROOT_PATH}"')

    result = run_bash(
        tmp_path,
        f"bash {caller!s}",
        extra_env=_NO_ROOT_ENV,
    )

    assert result.returncode == 0
    exported = result.stdout.strip().removeprefix("ROOT=")
    assert exported == str(pathlib.Path(exported).resolve()), f"path is not absolutized: {exported!r}"


def test_no_stdout_on_success(tmp_path: pathlib.Path) -> None:
    """Prelude produces zero bytes on stdout when it succeeds.

    The contract requires silent success: zero output on stdout.
    """
    root = _make_root(tmp_path, with_shell_env=True)
    # Caller does NOT echo anything — tests that the prelude itself is silent.
    caller = _write_caller(root)

    result = run_bash(
        tmp_path,
        f"bash {caller!s}",
        extra_env=_NO_ROOT_ENV,
    )

    assert result.returncode == 0
    assert result.stdout == "", f"prelude emitted unexpected stdout:\n{result.stdout!r}"


# ---------------------------------------------------------------------------
# Criterion 2: unset env + shell-env absent → exit 1 with error message
# ---------------------------------------------------------------------------


def test_exits_one_with_error_when_shell_env_absent(tmp_path: pathlib.Path) -> None:
    """Prelude exits 1 with the exact missing-or-broken message when shell-env is absent.

    Verifies the fail-loud contract: the error is written to stderr, the exit
    code is 1, and the message text matches the exact string specified in the
    task constraints.
    """
    root = _make_root(tmp_path, with_shell_env=False)
    caller = _write_caller(root, extra_lines='echo "should not reach here"')

    result = run_bash(
        tmp_path,
        f"bash {caller!s}",
        extra_env=_NO_ROOT_ENV,
    )

    assert result.returncode == 1, (
        f"expected exit 1, got {result.returncode};\nstdout: {result.stdout!r}\n" f"stderr: {result.stderr!r}"
    )
    expected_fragment = "PGAI_AGENT_KANBAN_ROOT_PATH not set — shell-env missing or broken at"
    assert expected_fragment in result.stderr, (
        f"error message missing expected fragment.\nExpected fragment: {expected_fragment!r}\n"
        f"Actual stderr: {result.stderr!r}"
    )
    # The message must name the candidate shell-env path
    assert "shell-env" in result.stderr
    assert "should not reach here" not in result.stdout, "caller continued execution after prelude returned 1"


def test_error_message_names_candidate_path(tmp_path: pathlib.Path) -> None:
    """The fail-loud message includes the full path to the candidate shell-env.

    Verifies the human-readable diagnostic: the operator must be able to see
    which shell-env file is missing or broken without re-reading the source.
    """
    root = _make_root(tmp_path, with_shell_env=False)
    caller = _write_caller(root)

    result = run_bash(
        tmp_path,
        f"bash {caller!s}",
        extra_env=_NO_ROOT_ENV,
    )

    assert result.returncode == 1
    # The candidate path should appear in the error message
    candidate_shell_env = str(root / "shell-env")
    assert candidate_shell_env in result.stderr, (
        f"candidate shell-env path not in error message.\n"
        f"Expected path: {candidate_shell_env!r}\n"
        f"Actual stderr: {result.stderr!r}"
    )


# ---------------------------------------------------------------------------
# Criterion 3: pre-set PGAI_AGENT_KANBAN_ROOT_PATH → prelude leaves it unchanged
# ---------------------------------------------------------------------------


def test_preset_env_wins_over_shell_env(tmp_path: pathlib.Path) -> None:
    """A pre-set PGAI_AGENT_KANBAN_ROOT_PATH is not overridden by shell-env.

    Verifies the operator-env-wins contract: when the caller's environment
    already has PGAI_AGENT_KANBAN_ROOT_PATH set (e.g. from the operator's
    shell or from --kanban-root processing), the prelude never replaces it
    with the shell-env value.
    """
    root = _make_root(tmp_path, with_shell_env=True)
    # shell-env would export the candidate root if given the chance
    caller = _write_caller(root, extra_lines='echo "ROOT=${PGAI_AGENT_KANBAN_ROOT_PATH}"')

    # Operator-set value: a path that does NOT match the candidate root
    operator_root = "/operator/custom/root"

    result = run_bash(
        tmp_path,
        f"bash {caller!s}",
        extra_env={"PGAI_AGENT_KANBAN_ROOT_PATH": operator_root, "KANBAN_ROOT": ""},
    )

    assert result.returncode == 0, f"unexpected failure:\n{result.stderr}"
    exported_root = result.stdout.strip().removeprefix("ROOT=")
    # The prelude uses realpath -m (resolves without requiring the path to exist),
    # so /operator/custom/root → /operator/custom/root (already absolute, no symlinks).
    assert str(root) not in exported_root, (
        f"shell-env candidate root leaked into result.\n" f"Exported: {exported_root!r}\n" f"Root dir: {root!s}"
    )
    # The operator-specified path should be returned as-is (it is already absolute).
    assert (
        exported_root == operator_root
    ), f"operator root was not preserved (absolutized with realpath -m): {exported_root!r}"


def test_preset_env_unchanged_when_shell_env_absent(tmp_path: pathlib.Path) -> None:
    """Pre-set env var is kept even when shell-env is absent.

    The idempotency guard fires before any walk derivation, so a pre-set
    value means neither shell-env sourcing nor the fail-loud path is reached.
    """
    root = _make_root(tmp_path, with_shell_env=False)
    caller = _write_caller(root, extra_lines='echo "ROOT=${PGAI_AGENT_KANBAN_ROOT_PATH}"')

    operator_root = str(root)  # use the real root so realpath works
    result = run_bash(
        tmp_path,
        f"bash {caller!s}",
        extra_env={"PGAI_AGENT_KANBAN_ROOT_PATH": operator_root, "KANBAN_ROOT": ""},
    )

    assert result.returncode == 0, f"unexpected failure with pre-set env and absent shell-env:\n{result.stderr}"
    exported = result.stdout.strip().removeprefix("ROOT=")
    assert exported == str(pathlib.Path(operator_root).resolve()), f"pre-set value not preserved: {exported!r}"


# ---------------------------------------------------------------------------
# Criterion 4: sourcing the prelude twice is a no-op
# ---------------------------------------------------------------------------


def test_double_source_is_idempotent(tmp_path: pathlib.Path) -> None:
    """Sourcing env_bootstrap.sh twice produces no errors and no extra output.

    Verifies the idempotency contract: the second source call sees the env
    var already set, skips all derivation, and returns 0 without side effects.
    """
    root = _make_root(tmp_path, with_shell_env=True)
    lib_rel = "lib/env_bootstrap.sh"

    double_source_lines = (
        f'source "$(dirname "${{BASH_SOURCE[0]}}")/{lib_rel}"\n'
        f'echo "ROOT_AFTER_SECOND_SOURCE=${{PGAI_AGENT_KANBAN_ROOT_PATH}}"\n'
    )
    caller = _write_caller(root, extra_lines=double_source_lines)

    result = run_bash(
        tmp_path,
        f"bash {caller!s}",
        extra_env=_NO_ROOT_ENV,
    )

    assert result.returncode == 0, f"double-source failed:\n{result.stderr}"
    assert result.stderr == "", f"unexpected stderr on double-source:\n{result.stderr!r}"
    assert "ROOT_AFTER_SECOND_SOURCE=" in result.stdout
    # Both reads of the env var should yield the same absolutized root
    lines = [ln for ln in result.stdout.splitlines() if ln.startswith("ROOT")]
    values = [ln.split("=", 1)[1] for ln in lines]
    assert len(set(values)) == 1, f"env var value changed between first and second source:\n{values}"


def test_double_source_no_extra_stdout(tmp_path: pathlib.Path) -> None:
    """Double-sourcing produces exactly the lines the caller explicitly echoes.

    The prelude itself must be silent (zero stdout output), so sourcing it
    twice must not produce extra stdout lines beyond what the caller writes.
    """
    root = _make_root(tmp_path, with_shell_env=True)
    lib_rel = "lib/env_bootstrap.sh"

    # Caller sources twice, echoes one sentinel line
    double_source_lines = f'source "$(dirname "${{BASH_SOURCE[0]}}")/{lib_rel}"\n' 'echo "SENTINEL"\n'
    caller = _write_caller(root, extra_lines=double_source_lines)

    result = run_bash(
        tmp_path,
        f"bash {caller!s}",
        extra_env=_NO_ROOT_ENV,
    )

    assert result.returncode == 0
    # Exactly one stdout line from the first source (nothing) + the sentinel
    assert result.stdout.strip() == "SENTINEL", f"unexpected stdout on double-source:\n{result.stdout!r}"


# ---------------------------------------------------------------------------
# Criterion 1 extended: depth-2 entry points (scripts/cm/, scripts/dashboard/)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("subdir", ["cm", "dashboard", "cleanup", "migrations", "migrate"])
def test_root_derived_from_depth_two_entry_point(
    tmp_path: pathlib.Path,
    subdir: str,
) -> None:
    """Prelude correctly walks up two directory levels for every scripts/ sub-directory caller.

    Entry points under scripts/cm/, scripts/dashboard/, scripts/cleanup/,
    scripts/migrations/ and scripts/migrate/ are at depth 2
    below the kanban root.  The walk-upward algorithm must traverse both
    the sub-directory and the scripts/ layer to reach the root.
    """
    root = _make_root(tmp_path, with_shell_env=True)
    caller = _write_caller(
        root,
        subdir=subdir,
        extra_lines='echo "ROOT=${PGAI_AGENT_KANBAN_ROOT_PATH}"',
    )

    result = run_bash(
        tmp_path,
        f"bash {caller!s}",
        extra_env=_NO_ROOT_ENV,
    )

    assert result.returncode == 0, f"depth-2 ({subdir}/) derivation failed:\n{result.stderr}"
    exported_root = result.stdout.strip().removeprefix("ROOT=")
    assert pathlib.Path(exported_root).is_absolute()
    # The derived root must be the synthetic root, not scripts/ or scripts/<subdir>/
    assert exported_root == str(root.resolve()), (
        f"wrong root derived for {subdir}/ entry point.\n"
        f"Expected: {root.resolve()!s}\n"
        f"Got:      {exported_root!r}"
    )


@pytest.mark.parametrize("root_name", ["cleanup", "scripts", "cm", "migrations", "migrate"])
@pytest.mark.parametrize("subdir", ["", "cleanup", "migrations", "migrate"])
def test_a_root_named_like_a_scripts_layer_is_not_walked_past(
    tmp_path: pathlib.Path,
    root_name: str,
    subdir: str,
) -> None:
    """An install whose own directory is named like a scripts/ layer is still the derived root."""
    root = _make_root(tmp_path / root_name, with_shell_env=True)
    caller = _write_caller(root, subdir=subdir, extra_lines='echo "ROOT=${PGAI_AGENT_KANBAN_ROOT_PATH}"')

    result = run_bash(tmp_path, f"bash {caller!s}", extra_env=_NO_ROOT_ENV)

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip().removeprefix("ROOT=") == str(root.resolve()), result.stdout


@pytest.mark.parametrize("subdir", ["migrations", "migrate", "cleanup"])
def test_a_layer_named_directory_outside_scripts_is_not_walked_past(
    tmp_path: pathlib.Path,
    subdir: str,
) -> None:
    """A caller in <root>/<subdir>/, not under scripts/, derives <root>/<subdir> as its candidate.

    The walk steps past a migrations, migrate or cleanup directory only when
    its parent is scripts/, so the root's shell-env one level up is never
    reached and the prelude fails loud naming <root>/<subdir>/shell-env.
    """
    root = _make_root(tmp_path, with_shell_env=True)
    caller_dir = root / subdir
    caller_dir.mkdir()
    caller = caller_dir / "caller.sh"
    caller.write_text(
        "#!/usr/bin/env bash\n"
        "set -euo pipefail\n"
        'source "$(dirname "${BASH_SOURCE[0]}")/../scripts/lib/env_bootstrap.sh"\n'
        'echo "ROOT=${PGAI_AGENT_KANBAN_ROOT_PATH}"\n',
        encoding="utf-8",
    )
    caller.chmod(stat.S_IRWXU | stat.S_IRGRP | stat.S_IXGRP | stat.S_IROTH | stat.S_IXOTH)

    result = run_bash(tmp_path, f"bash {caller!s}", extra_env=_NO_ROOT_ENV)

    assert result.returncode == 1, f"stdout: {result.stdout!r}\nstderr: {result.stderr!r}"
    assert f"shell-env missing or broken at {caller_dir.resolve()}/shell-env" in result.stderr, result.stderr
    assert "ROOT=" not in result.stdout


# ---------------------------------------------------------------------------
# The migration runner, run directly from an installed root
# ---------------------------------------------------------------------------

_TEAM_DIR = pathlib.Path(__file__).resolve().parents[2]


def _installed_root(tmp_path: pathlib.Path, *, with_shell_env: bool) -> pathlib.Path:
    """An install-shaped root outside HOME with the repo's scripts/, config/ and package linked in."""
    root = tmp_path / "installed_elsewhere"
    (root / "projects").mkdir(parents=True)
    for name in ("scripts", "config", "pgai_agent_kanban"):
        (root / name).symlink_to(_TEAM_DIR / name, target_is_directory=True)
    if with_shell_env:
        (root / "shell-env").write_text(f'export PGAI_AGENT_KANBAN_ROOT_PATH="{root}"\n', encoding="utf-8")
    return root


def _run_migrations_unrooted(tmp_path: pathlib.Path, root: pathlib.Path, *args: str):
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    return run_bash(
        tmp_path,
        "unset KANBAN_ROOT PGAI_AGENT_KANBAN_ROOT_PATH PGAI_TASKS_DIR PGAI_PROJECT_ROOT PGAI_PROJECT_NAME\n"
        f"bash '{root}/scripts/migrations/run-migrations.sh' {' '.join(args)}\n",
        timeout=60,
        extra_env={"HOME": str(home), "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "tmp")},
    )


def test_migration_runner_run_directly_resolves_its_installed_root(tmp_path: pathlib.Path) -> None:
    """run-migrations.sh under scripts/migrations/ finds <root>/shell-env and hands <root> to the migrations."""
    root = _installed_root(tmp_path, with_shell_env=True)

    result = _run_migrations_unrooted(tmp_path, root, "--from", "v3.5.6", "--to", "v3.5.7", "--dry-run")

    assert result.returncode == 0, f"stdout: {result.stdout!r}\nstderr: {result.stderr!r}"
    assert "shell-env missing or broken" not in result.stderr
    assert f"{root}/kanban.cfg" in result.stdout, result.stdout
    assert list((tmp_path / "home").iterdir()) == [], "the run wrote under HOME"


def test_migration_runner_without_a_root_stops_loud_but_still_answers_help(tmp_path: pathlib.Path) -> None:
    """With no shell-env a real run fails with the shared error; --help prints and exits 0."""
    root = _installed_root(tmp_path, with_shell_env=False)

    result = _run_migrations_unrooted(tmp_path, root, "--from", "v3.5.6", "--to", "v3.5.7", "--dry-run")
    assert result.returncode == 1, f"stdout: {result.stdout!r}\nstderr: {result.stderr!r}"
    assert f"shell-env missing or broken at {root}/shell-env" in result.stderr, result.stderr

    help_result = _run_migrations_unrooted(tmp_path, root, "--help")
    assert help_result.returncode == 0, f"stdout: {help_result.stdout!r}\nstderr: {help_result.stderr!r}"
    assert "Usage: run-migrations.sh" in help_result.stderr


# ---------------------------------------------------------------------------
# The caller's own arguments: --kanban-root wins, --help needs no root
# ---------------------------------------------------------------------------

_PRINT_ROOTS = 'echo "ROOT=${PGAI_AGENT_KANBAN_ROOT_PATH:-}"; echo "KR=${KANBAN_ROOT:-}"'


def _roots(stdout: str) -> dict[str, str]:
    """The ROOT= and KR= values a caller printed with ``_PRINT_ROOTS``."""
    return dict(line.split("=", 1) for line in stdout.splitlines() if "=" in line)


@pytest.mark.parametrize("form", ["separate", "joined"])
def test_kanban_root_flag_wins_over_both_variables_and_shell_env(tmp_path: pathlib.Path, form: str) -> None:
    root = _make_root(tmp_path / "install", with_shell_env=True)
    flag_root = tmp_path / "flag_root"
    flag_root.mkdir()
    caller = _write_caller(root, extra_lines=_PRINT_ROOTS)
    args = f"--kanban-root {flag_root}" if form == "separate" else f"--kanban-root={flag_root}"

    result = run_bash(
        tmp_path,
        f"bash {caller!s} --other {args}",
        extra_env={"PGAI_AGENT_KANBAN_ROOT_PATH": str(tmp_path / "env_root"), "KANBAN_ROOT": str(tmp_path / "kr")},
    )

    assert result.returncode == 0, result.stderr
    assert _roots(result.stdout) == {"ROOT": str(flag_root.resolve()), "KR": str(flag_root.resolve())}
    assert result.stderr == "", "an explicit --kanban-root is not a difference worth naming"


def test_kanban_root_flag_alone_sources_that_roots_shell_env(tmp_path: pathlib.Path) -> None:
    root = _make_root(tmp_path / "install", with_shell_env=False)
    flag_root = tmp_path / "flag_root"
    flag_root.mkdir()
    (flag_root / "shell-env").write_text("export FLAG_ROOT_SHELL_ENV=read\n", encoding="utf-8")
    caller = _write_caller(root, extra_lines=_PRINT_ROOTS + '; echo "SE=${FLAG_ROOT_SHELL_ENV:-}"')

    result = run_bash(tmp_path, f"bash {caller!s} --kanban-root {flag_root}", extra_env=_NO_ROOT_ENV)

    assert result.returncode == 0, result.stderr
    assert _roots(result.stdout) == {"ROOT": str(flag_root.resolve()), "KR": "", "SE": "read"}


def test_kanban_root_after_a_double_dash_is_not_read(tmp_path: pathlib.Path) -> None:
    root = _make_root(tmp_path / "install", with_shell_env=True)
    caller = _write_caller(root, extra_lines=_PRINT_ROOTS)

    result = run_bash(tmp_path, f"bash {caller!s} -- --kanban-root {tmp_path / 'other'}", extra_env=_NO_ROOT_ENV)

    assert result.returncode == 0, result.stderr
    assert _roots(result.stdout)["ROOT"] == str(root.resolve())


_PRINT_ARGS = "printf '[%s]' \"$@\"; echo"


@pytest.mark.parametrize(
    "argv, expected",
    [
        pytest.param("--kanban-root {r} --a b", "[--a][b]", id="separate-first"),
        pytest.param("--a --kanban-root {r} b", "[--a][b]", id="separate-middle"),
        pytest.param("--a b --kanban-root={r}", "[--a][b]", id="joined-last"),
        pytest.param("--a -- --kanban-root {r}", "[--a][--][--kanban-root][{r}]", id="after-double-dash-kept"),
    ],
)
def test_kanban_root_option_is_removed_from_the_callers_arguments(
    tmp_path: pathlib.Path, argv: str, expected: str
) -> None:
    root = _make_root(tmp_path / "install", with_shell_env=True)
    flag_root = tmp_path / "flag_root"
    caller = _write_caller(root, extra_lines=_PRINT_ARGS)

    result = run_bash(tmp_path, f"bash {caller!s} {argv.format(r=flag_root)}", extra_env=_NO_ROOT_ENV)

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == expected.format(r=flag_root)


_NEEDS_DIRECTORY = "error:   kanban_root.needs_directory"


@pytest.mark.parametrize("keep", [False, True], ids=["consumed", "kept-by-script"])
@pytest.mark.parametrize(
    "argv, got, fixed",
    [
        pytest.param("--a --kanban-root", None, "--a --kanban-root {d}", id="nothing-after"),
        pytest.param("--a --kanban-root=", "", "--a --kanban-root {d}", id="empty-joined"),
        pytest.param("--kanban-root '' --a", "", "--kanban-root {d} --a", id="empty-word"),
        pytest.param("--kanban-root --details", "--details", "--kanban-root {d} --details", id="option-separate"),
        pytest.param("--kanban-root=-x b", "-x", "--kanban-root {d} -x b", id="option-joined"),
        pytest.param("--kanban-root -- b", "--", "--kanban-root {d} -- b", id="double-dash"),
    ],
)
def test_kanban_root_with_no_directory_after_it_is_refused_before_anything_runs(
    tmp_path: pathlib.Path, argv: str, got: str | None, fixed: str, keep: bool
) -> None:
    """Refused dual-channel before any root source is read: the install's shell-env is never sourced, the
    caller's own lines never run, no raw realpath text, and the remedy runs as printed."""
    root = _make_root(tmp_path / "install", with_shell_env=True)
    marker = tmp_path / "shell-env-was-sourced"
    with (root / "shell-env").open("a", encoding="utf-8") as shell_env:
        shell_env.write(f"touch {marker}\n")
    caller = _write_caller(root, extra_lines=_PRINT_ROOTS)
    if keep:
        text = caller.read_text(encoding="utf-8")
        keep_line = "set -euo pipefail\nENV_BOOTSTRAP_KEEP_KANBAN_ROOT=1\n"
        caller.write_text(text.replace("set -euo pipefail\n", keep_line), encoding="utf-8")
    home = tmp_path / "home"
    default_root = home / "pgai_agent_kanban"
    env = {**_NO_ROOT_ENV, "HOME": str(home)}

    result = run_bash(tmp_path, f"bash {caller!s} {argv}", extra_env=env)

    assert result.returncode == 1, result.stderr
    assert result.stdout == "", "the caller's own lines ran after the refusal"
    assert not marker.exists(), "a root's shell-env was sourced before the refusal"
    assert _NEEDS_DIRECTORY in result.stderr, result.stderr
    assert "realpath" not in result.stderr, result.stderr
    message = next(line for line in result.stderr.splitlines() if line.startswith("message:"))
    assert "--kanban-root needs a directory" in message, message
    if got is None:
        assert "nothing followed it" in message, message
    elif got == "":
        assert "empty value" in message, message
    else:
        assert f"got '{got}'" in message, message
    remedy = next(line for line in result.stderr.splitlines() if line.startswith("remedy:"))
    assert remedy == f"remedy:  {caller} {fixed.format(d=default_root)}", remedy
    assert "<" not in remedy, remedy

    # Runnable as printed: with the default root in place the remedy resolves it.
    default_root.mkdir(parents=True)
    rerun = run_bash(tmp_path, remedy.removeprefix("remedy:").strip(), extra_env=env)
    assert rerun.returncode == 0, rerun.stderr
    assert _roots(rerun.stdout)["ROOT"] == str(default_root)


def test_a_script_that_keeps_the_option_gets_its_arguments_unchanged(tmp_path: pathlib.Path) -> None:
    root = _make_root(tmp_path / "install", with_shell_env=True)
    flag_root = tmp_path / "flag_root"
    flag_root.mkdir()
    extra = f"{_PRINT_ROOTS}; {_PRINT_ARGS}; env_bootstrap_kanban_root_help || echo NOLINE"
    caller = _write_caller(root, extra_lines=extra)
    text = caller.read_text(encoding="utf-8")
    keep = "set -euo pipefail\nENV_BOOTSTRAP_KEEP_KANBAN_ROOT=1\n"
    caller.write_text(text.replace("set -euo pipefail\n", keep), encoding="utf-8")

    result = run_bash(tmp_path, f"bash {caller!s} --a --kanban-root {flag_root}", extra_env=_NO_ROOT_ENV)

    assert result.returncode == 0, result.stderr
    lines = result.stdout.splitlines()
    assert lines[0] == f"ROOT={flag_root.resolve()}"
    assert f"[--a][--kanban-root][{flag_root}]" in lines
    assert lines[-1] == "NOLINE"


def test_shared_help_line_names_the_option_when_the_prelude_consumes_it(tmp_path: pathlib.Path) -> None:
    root = _make_root(tmp_path / "install", with_shell_env=False)
    caller = _write_caller(root, extra_lines="env_bootstrap_kanban_root_help")

    result = run_bash(tmp_path, f"bash {caller!s} --help", extra_env=_NO_ROOT_ENV)

    assert result.returncode == 0, result.stderr
    assert result.stdout.startswith("  --kanban-root DIR  ")
    assert len(result.stdout.splitlines()) == 1


def test_kanban_root_alone_is_used_when_the_canonical_variable_is_unset(tmp_path: pathlib.Path) -> None:
    root = _make_root(tmp_path / "install", with_shell_env=True)
    other = tmp_path / "kr_root"
    caller = _write_caller(root, extra_lines=_PRINT_ROOTS)

    result = run_bash(
        tmp_path, f"bash {caller!s}", extra_env={"PGAI_AGENT_KANBAN_ROOT_PATH": "", "KANBAN_ROOT": str(other)}
    )

    assert result.returncode == 0, result.stderr
    assert _roots(result.stdout) == {"ROOT": str(other), "KR": str(other)}
    assert result.stderr == ""


def test_the_canonical_variable_wins_over_a_differing_kanban_root_and_says_so(tmp_path: pathlib.Path) -> None:
    """Never refused: the stated order decides, one stderr line names both, and both end equal."""
    root = _make_root(tmp_path / "install", with_shell_env=False)
    canonical, legacy = tmp_path / "canonical", tmp_path / "legacy"
    caller = _write_caller(root, extra_lines=_PRINT_ROOTS)

    result = run_bash(
        tmp_path,
        f"bash {caller!s}",
        extra_env={"PGAI_AGENT_KANBAN_ROOT_PATH": str(canonical), "KANBAN_ROOT": str(legacy)},
    )

    assert result.returncode == 0, result.stderr
    assert _roots(result.stdout) == {"ROOT": str(canonical), "KR": str(canonical)}
    assert result.stderr.count("\n") == 1, result.stderr
    assert str(legacy) in result.stderr and str(canonical) in result.stderr


@pytest.mark.parametrize("flag", ["--help", "-h"])
def test_help_with_no_root_returns_zero_and_leaves_the_root_unset(tmp_path: pathlib.Path, flag: str) -> None:
    root = _make_root(tmp_path, with_shell_env=False)
    caller = _write_caller(root, extra_lines='echo "ROOT=${PGAI_AGENT_KANBAN_ROOT_PATH:-unset}"')

    result = run_bash(tmp_path, f"bash {caller!s} {flag}", extra_env=_NO_ROOT_ENV)

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "ROOT=unset"
    assert result.stderr == ""


def test_missing_root_is_one_dual_channel_refusal_with_a_rerun_remedy(tmp_path: pathlib.Path) -> None:
    """An installed tree (kanban.cfg and VERSION) without shell-env is offered as the root."""
    from pgai_agent_kanban.lib.error_contract import parse_error_contract

    root = _make_root(tmp_path, with_shell_env=False)
    (root / "kanban.cfg").write_text("[providers]\nactive = claude\n", encoding="utf-8")
    (root / "VERSION").write_text("v0.0.1\n", encoding="utf-8")
    caller = _write_caller(root)

    result = run_bash(tmp_path, f"bash {caller!s} --project demo", extra_env=_NO_ROOT_ENV)

    assert result.returncode == 1
    contract = parse_error_contract(result.stderr)
    assert contract is not None, result.stderr
    assert contract["error"] == "env_bootstrap.kanban_root_unset"
    assert f"shell-env missing or broken at {root.resolve()}/shell-env" in contract["message"]
    assert "is not a kanban install" not in contract["message"]
    assert contract["remedy"] == f"env PGAI_AGENT_KANBAN_ROOT_PATH={root.resolve()} {caller} --project demo"


@pytest.mark.parametrize(
    "args,rerun_args",
    [
        ("--project demo", "--project demo --kanban-root {default}"),
        ("--project demo -- extra", "--project demo --kanban-root {default} -- extra"),
    ],
    ids=["plain", "before-double-dash"],
)
def test_missing_root_from_a_checkout_never_offers_its_team_folder_as_the_root(
    tmp_path: pathlib.Path, args: str, rerun_args: str
) -> None:
    """Run from <checkout>/team/scripts/ (no kanban.cfg, no VERSION), the remedy names the
    default install with --kanban-root, and run as printed it reaches that root."""
    from pgai_agent_kanban.lib.error_contract import parse_error_contract

    team = _make_root(tmp_path / "checkout" / "team", with_shell_env=False)
    caller = _write_caller(team, extra_lines='echo "ROOT=${PGAI_AGENT_KANBAN_ROOT_PATH}"')
    home = tmp_path / "home"
    default = home / "pgai_agent_kanban"
    default.mkdir(parents=True)
    env = {**_NO_ROOT_ENV, "HOME": str(home)}

    result = run_bash(tmp_path, f"bash {caller!s} {args}", extra_env=env)

    assert result.returncode == 1, result.stderr
    contract = parse_error_contract(result.stderr)
    assert contract is not None, result.stderr
    assert contract["error"] == "env_bootstrap.kanban_root_unset"
    assert f"{team.resolve()} is not a kanban install" in contract["message"], contract
    assert "--kanban-root" in contract["message"], contract
    assert "PGAI_AGENT_KANBAN_ROOT_PATH=" not in contract["remedy"], contract
    assert contract["remedy"] == f"{caller} {rerun_args.format(default=default)}", contract

    rerun = run_bash(tmp_path, contract["remedy"], extra_env=env)
    assert rerun.returncode == 0, rerun.stderr
    assert f"ROOT={default}" in rerun.stdout, rerun.stdout


# ---------------------------------------------------------------------------
# A root already in the environment: its shell-env is sourced, its root kept
# ---------------------------------------------------------------------------


def _exported_root(tmp_path: pathlib.Path, shell_env_text: str) -> pathlib.Path:
    """A scratch root, apart from the caller's install, holding *shell_env_text* as its shell-env."""
    root = tmp_path / "exported_root"
    root.mkdir()
    (root / "shell-env").write_text(shell_env_text, encoding="utf-8")
    return root


_PRINT_PATH_HEAD = 'echo "HEAD=${PATH%%:*}"'


@pytest.mark.parametrize("variable", ["PGAI_AGENT_KANBAN_ROOT_PATH", "KANBAN_ROOT"])
def test_exported_root_sources_its_shell_env_and_keeps_the_callers_root(tmp_path: pathlib.Path, variable: str) -> None:
    marker = tmp_path / "marker-bin"
    marker.mkdir()
    exported = _exported_root(
        tmp_path,
        f'export PATH="{marker}:$PATH"\n'
        f'export PGAI_AGENT_KANBAN_ROOT_PATH="{tmp_path}/shell-env-root"\n'
        f'export KANBAN_ROOT="{tmp_path}/shell-env-root"\n',
    )
    install = _make_root(tmp_path / "install", with_shell_env=True)
    caller = _write_caller(install, extra_lines=f"{_PRINT_ROOTS}; {_PRINT_PATH_HEAD}")
    env = {**_NO_ROOT_ENV, variable: str(exported)}

    result = run_bash(tmp_path, f"bash {caller!s}", extra_env=env)

    assert result.returncode == 0, result.stderr
    expected_kr = str(exported) if variable == "KANBAN_ROOT" else ""
    assert _roots(result.stdout) == {"ROOT": str(exported), "KR": expected_kr, "HEAD": str(marker)}
    assert result.stderr == "", "the caller's root is kept without naming the root shell-env exports"


def test_exported_root_shell_env_is_sourced_once_per_shell(tmp_path: pathlib.Path) -> None:
    count = tmp_path / "sourced.log"
    exported = _exported_root(tmp_path, f'echo sourced >> "{count}"\n')
    install = _make_root(tmp_path / "install", with_shell_env=False)
    second = 'source "$(dirname "${BASH_SOURCE[0]}")/lib/env_bootstrap.sh"'
    caller = _write_caller(install, extra_lines=f"{second}\n{second}\nbash -c 'echo child'")

    result = run_bash(
        tmp_path, f"bash {caller!s}", extra_env={"PGAI_AGENT_KANBAN_ROOT_PATH": str(exported), "KANBAN_ROOT": ""}
    )

    assert result.returncode == 0, result.stderr
    assert count.read_text(encoding="utf-8").splitlines() == ["sourced"]


def test_exported_root_shell_env_with_a_syntax_error_is_reported_by_bash(tmp_path: pathlib.Path) -> None:
    exported = _exported_root(tmp_path, "export BEFORE_THE_ERROR=1\nif then fi (\n")
    install = _make_root(tmp_path / "install", with_shell_env=False)
    caller = _write_caller(install, extra_lines=_PRINT_ROOTS)

    result = run_bash(
        tmp_path, f"bash {caller!s}", extra_env={"PGAI_AGENT_KANBAN_ROOT_PATH": str(exported), "KANBAN_ROOT": ""}
    )

    assert result.returncode == 0, result.stderr
    assert f"{exported}/shell-env: line" in result.stderr and "syntax error" in result.stderr, result.stderr
    assert _roots(result.stdout)["ROOT"] == str(exported)


def test_shell_env_is_sourced_without_nounset_and_the_callers_mode_is_restored(tmp_path: pathlib.Path) -> None:
    exported = _exported_root(tmp_path, 'export READ_AN_UNSET="${NEVER_SET_ANYWHERE}after"\n')
    install = _make_root(tmp_path / "install", with_shell_env=False)
    caller = _write_caller(install, extra_lines='echo "SE=${READ_AN_UNSET}"; [[ $- == *u* ]] && echo "NOUNSET=on"')

    result = run_bash(
        tmp_path, f"bash {caller!s}", extra_env={"PGAI_AGENT_KANBAN_ROOT_PATH": str(exported), "KANBAN_ROOT": ""}
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == ["SE=after", "NOUNSET=on"]
