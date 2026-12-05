#!/usr/bin/env python3
"""
lint_env_bootstrap.py
=====================
Class-closer lint that asserts the env-bootstrap unification contract on
both runtimes: bash entry points and Python entry points.

BASH-SIDE CHECK
---------------
Every executable non-lib ``.sh`` file under the swept script directories
(``scripts/``, ``scripts/cm/``, ``scripts/dashboard/``) that contains a
non-comment reference to ``PGAI_AGENT_KANBAN_ROOT_PATH`` must source either
``env_bootstrap.sh`` (the canonical prelude) or ``wake_common.sh`` (the
accepted equivalent for wake-family entry points).

A file that references the root env var without sourcing one of the two
approved preludes is a violation — it means the script may fail silently
on unsourced shells.

An entry point named in ``_BASH_ROOT_ENTRY_POINTS`` (``task-status.sh``)
must source a prelude even though it never names the variable: the
Python it runs reads the root.

A file that sources ``env_bootstrap.sh`` and then sources a ``shell-env``
itself is a violation too: the prelude has already sourced the root's
shell-env once, with nounset lifted, and a second source under the
script's own strict mode stops on a shell-env that tests an unset variable.

A top-level source of ``env_bootstrap.sh`` that would let the script run
on after the prelude returns non-zero is a violation as well: the prelude's
refusals ``return 1`` and rely on the caller to stop. A source line counts
as stopping when it carries an ``||`` branch that exits or returns
(``|| exit 1``, ``|| return 1``, ``|| { ...; exit 2; }``), or when a
top-level ``set`` line before it turns errexit on (``set -e``,
``set -euo pipefail``, ``set -o errexit``) and no later top-level
``set +e`` turns it off again. "Top-level" means the line starts in
column 0; an indented source or ``set`` (inside a function or a block) is
not judged. A source behind ``if ! source ...; then`` is not a bare source
line and is not reported.

PYTHON-SIDE CHECK
-----------------
Every Python file outside ``pgai_agent_kanban/env.py`` (the canonical
resolver) and outside test files must NOT access
``PGAI_AGENT_KANBAN_ROOT_PATH`` directly via ``os.environ``.  Python entry
points must import ``resolve_kanban_root`` from ``pgai_agent_kanban.env``
and call it; bypassing the resolver is a violation.

Comment lines (lines whose first non-whitespace character is ``#``) are
excluded from both checks — documentation references do not imply a runtime
dependency.

SCOPE
-----
Bash directories scanned (non-recursive in each, then recursive into
``cm/`` and ``dashboard/`` subdirectories):

  scripts/                  top-level entry points
  scripts/cm/               CM scripts
  scripts/dashboard/        dashboard pane scripts

Directories NOT in scope (cleanup/, harness/) are not scanned. In cleanup/,
cleanup.sh, cleanup_logs.sh and purge-old-files.sh source env_bootstrap.sh
on every run, and test-stale-artifact-branches.sh sources it when neither
--kanban-root nor PGAI_AGENT_KANBAN_ROOT_PATH names a root.

Python scope:

  scripts/*.py              Python CLI entry points
  pgai_agent_kanban/**/*.py package modules (excluding env.py and tests)

FINDINGS
--------
CONVERT (quality class, team/SOP-core.md "Gates and Refusals"): a script
that reads the kanban root without the canonical resolver is a contract
gap, not a failure of the run that finds it.  Each violation is printed
and recorded as one finding (``kind`` is ``bash-missing-prelude``,
``bash-prelude-order``, ``bash-second-shell-env``,
``bash-unguarded-prelude`` or ``python-direct-env-read``); with
--findings-file the findings are written as a JSON array (the shape
pgai_agent_kanban.lint.findings defines), which the gated runners merge
per instance with gated_runner_merge_findings_file.  The pre-merge
engine's env-bootstrap guard (pgai_agent_kanban.testing.pre_merge) reads
the same findings file and fails on any entry.

EXIT CODES
----------
  0   Scan ran, whatever it found (violations are findings, not failures).
  2   Usage error or the specified directory was not found.

USAGE
-----
  python3 scripts/lint_env_bootstrap.py [OPTIONS]

  --team-dir PATH         Root of the team/ directory (default: parent of
                          this script's directory, i.e. team/ when the
                          script lives at team/scripts/).
  --bash-only             Run only the bash-side check.
  --python-only           Run only the Python-side check.
  --findings-file PATH    Write the findings as a JSON array to PATH
                          (parent directories created; written even when
                          empty).
  --verbose, -v           Print each file as it is checked.

EXAMPLES
--------
  # From repo root:
  python3 team/scripts/lint_env_bootstrap.py

  # With explicit team dir:
  python3 team/scripts/lint_env_bootstrap.py --team-dir /path/to/team

  # Bash side only:
  python3 team/scripts/lint_env_bootstrap.py --bash-only

  # Python side only:
  python3 team/scripts/lint_env_bootstrap.py --python-only

  # Record findings for a downstream merge:
  python3 team/scripts/lint_env_bootstrap.py \\
      --findings-file "${PGAI_AGENT_KANBAN_TEMP_DIR}/lint/env_bootstrap.json"
"""

from __future__ import annotations

import argparse
import os
import re
import sys
from pathlib import Path
from typing import NamedTuple

# The finding shape and the error-contract emitter live in the team package
# beside scripts/; this script is run directly as well as imported, so the
# package root is put on sys.path from this file's own location.
_TEAM_DIR = Path(__file__).resolve().parent.parent  # team/
if str(_TEAM_DIR) not in sys.path:
    sys.path.insert(0, str(_TEAM_DIR))
from pgai_agent_kanban.lib.error_contract import emit_error_contract  # noqa: E402
from pgai_agent_kanban.lint.findings import (  # noqa: E402
    display_path,
    quality_finding,
    write_findings_file,
)

_LINT_NAME = "env_bootstrap"

# Violation kinds, carried on each finding as its ``kind`` key.
_KIND_BASH_MISSING_PRELUDE = "bash-missing-prelude"
_KIND_BASH_PRELUDE_ORDER = "bash-prelude-order"
_KIND_BASH_SECOND_SHELL_ENV = "bash-second-shell-env"
_KIND_BASH_UNGUARDED_PRELUDE = "bash-unguarded-prelude"
_KIND_PYTHON_DIRECT_READ = "python-direct-env-read"

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

# The root env var that entry points must NOT access directly.
_ROOT_VAR = "PGAI_AGENT_KANBAN_ROOT_PATH"

# Approved bash prelude source lines (structural check — presence of the
# filename is sufficient; the full path form may vary).
_BASH_APPROVED_PRELUDES: tuple[str, ...] = (
    "env_bootstrap.sh",
    "wake_common.sh",
)

# Entry points, relative to team/scripts/, that need the root through the
# Python they run without naming the root variable themselves; each must
# source an approved prelude all the same.
_BASH_ROOT_ENTRY_POINTS: tuple[str, ...] = ("task-status.sh",)

# A line that sources a shell-env file as a command of its own, optionally
# behind a `[[ -f ... ]] &&` test. A shell-env named inside a string (an
# echoed hint, a line typed into a pane) is not a source.
_BASH_SHELL_ENV_SOURCE_RE = re.compile(
    r"""^\s*(?:\[\[[^]]*\]\]\s*&&\s*)?(?:source|\.)\s+["']?[^"'\s]*shell-env["']?\s*(?:\|\|.*)?$"""
)

# A top-level (column 0) command that sources env_bootstrap.sh, and the
# `|| exit` / `|| return` branch that makes such a source stop on failure.
_BASH_TOP_PRELUDE_SOURCE_RE = re.compile(r"^(?:source|\.)\s+.*env_bootstrap\.sh")
_BASH_PRELUDE_STOP_RE = re.compile(r"env_bootstrap\.sh.*\|\|.*\b(?:exit|return)\b")

# A top-level `set` command; its arguments stop at a command separator or
# a comment.
_BASH_TOP_SET_RE = re.compile(r"^set\s+(?P<args>[^;#&|]*)")

# Bash script directories to sweep, relative to team/scripts/.
# Each tuple is (base_dir_relative_to_scripts, recursive).
_BASH_SCRIPT_SUBDIRS: tuple[str, ...] = (
    "",  # scripts/ itself (non-recursive, only direct children)
    "cm",  # scripts/cm/
    "dashboard",  # scripts/dashboard/
)

# Python module directories to scan, relative to team/.
# The canonical resolver itself is excluded.
_PYTHON_SCAN_DIRS: tuple[str, ...] = (
    "scripts",
    "pgai_agent_kanban",
)

# The canonical resolver file — excluded from the Python check so it can
# define the access pattern it owns.
_CANONICAL_RESOLVER_NAME = "env.py"
_CANONICAL_RESOLVER_PACKAGE = "pgai_agent_kanban"

# Pattern: a non-comment line in a Python file that reads the root env var
# directly via os.environ (both dict-style and .get() form).
_PY_DIRECT_ENV_READ_RE = re.compile(r'os\.environ\s*(?:\[|\.get\s*\()\s*["\']' + re.escape(_ROOT_VAR) + r'["\']')


# ---------------------------------------------------------------------------
# Result type
# ---------------------------------------------------------------------------


class Violation(NamedTuple):
    """A single lint violation.

    ``line`` is the 1-indexed line the violation points at (the direct read,
    or the first use a late prelude follows), ``None`` when it names the
    whole file; ``kind`` is one of the ``_KIND_*`` values above, and
    ``prelude_line`` the late prelude's line for a ``bash-prelude-order``
    violation.
    """

    path: Path
    message: str
    line: int | None = None
    kind: str = ""
    prelude_line: int | None = None


# ---------------------------------------------------------------------------
# Bash-side check helpers
# ---------------------------------------------------------------------------


def _line_is_comment(line: str) -> bool:
    """Return True when the line is a shell comment (first non-ws char is ``#``)."""
    return line.lstrip().startswith("#")


def _heredoc_body_line_numbers(lines: list[str]) -> set[int]:
    """Return the set of 1-based line numbers that fall inside a heredoc body.

    A heredoc body is the content between a ``<<TOKEN`` (or ``<<'TOKEN'``,
    ``<<"TOKEN"``, ``<<-TOKEN``, etc.) opener and its matching close-tag line.
    Body lines are documentation, not executable code, so references to env
    vars inside them must not be treated as runtime usage.

    The opener is detected on any non-comment line that contains the pattern
    ``<<[-]?(['"]?)WORD\\1`` (with optional ``-`` for tab-stripping and optional
    quoting around the delimiter).  The close-tag is a line whose stripped
    content equals the unquoted WORD (bash ignores leading tabs when ``<<-``
    was used; this implementation strips leading whitespace from close-tag
    candidates conservatively).

    Lines that ARE the opener or close-tag themselves are not included in the
    returned set — only the body lines between them.
    """
    # Regex to detect a heredoc opener embedded anywhere in a non-comment line.
    # Captures: optional '-' (tab-strip flag), optional quote char, the TOKEN.
    _HEREDOC_OPEN_RE = re.compile(r'<<(-?)([\'"]?)([A-Za-z_][A-Za-z0-9_]*)\2')

    body_lines: set[int] = set()
    # Stack of active heredoc delimiters (unquoted TOKEN strings).
    # Multiple heredocs can be opened on the same command line (rare but valid).
    active_delimiters: list[tuple[str, bool]] = []  # (token, tab_strip)

    for lineno, line in enumerate(lines, start=1):
        stripped = line.lstrip()

        if active_delimiters:
            # We are inside one or more heredoc bodies.
            # Check if this line closes the innermost heredoc.
            token, tab_strip = active_delimiters[-1]
            # Close-tag: line stripped of leading whitespace (tabs when <<-) equals TOKEN.
            close_candidate = line.strip() if tab_strip else line.rstrip("\n").rstrip("\r")
            if close_candidate == token:
                # This line is the close-tag; pop the delimiter but do NOT add it to body.
                active_delimiters.pop()
            else:
                # This line is a body line — mark it.
                body_lines.add(lineno)
            # Even inside a heredoc body, bash does NOT allow nested heredoc openers
            # to be parsed (they are literal text).  Skip opener detection for body lines.
            continue

        # Not currently inside a heredoc body.  Skip comment lines for opener detection.
        if stripped.startswith("#"):
            continue

        # Detect all heredoc openers on this (non-comment) line.
        for m in _HEREDOC_OPEN_RE.finditer(line):
            tab_flag = m.group(1) == "-"
            token = m.group(3)
            active_delimiters.append((token, tab_flag))
        # Opener line itself is NOT added to body_lines.

    return body_lines


def _file_references_root_var(text: str) -> bool:
    """Return True when the file contains a non-comment, non-heredoc-body line
    referencing the root env var.
    """
    lines = text.splitlines()
    heredoc_body = _heredoc_body_line_numbers(lines)
    for lineno, line in enumerate(lines, start=1):
        if lineno in heredoc_body:
            continue
        if not _line_is_comment(line) and _ROOT_VAR in line:
            return True
    return False


def _file_sources_approved_prelude(text: str) -> bool:
    """Return True when the file contains a source/. call for an approved prelude.

    Checks for both ``source <name>`` and ``. <name>`` forms anywhere in the
    file content (including the shellcheck-source comment directive is not
    sufficient; the actual runtime source call must be present).
    """
    for line in text.splitlines():
        stripped = line.strip()
        for prelude in _BASH_APPROVED_PRELUDES:
            # Match: source "...env_bootstrap.sh" or . "...env_bootstrap.sh"
            # or source '...' or the bare form: source lib/env_bootstrap.sh
            if re.search(
                r"\b(source|\.)\b.*" + re.escape(prelude),
                stripped,
            ) and not stripped.startswith("#"):
                return True
    return False


def _source_precedes_first_usage(text: str) -> tuple[bool, int, int]:
    """Return whether the approved prelude source appears BEFORE the first usage.

    The predicate gap this lint targets: a script can source an approved
    prelude anywhere in the file and pass the old presence-only check — even
    when the source appears AFTER the first non-comment runtime use of
    PGAI_AGENT_KANBAN_ROOT_PATH.  Such a script fails from a fresh shell because
    the env var is read before the bootstrap has a chance to set it.

    This function closes that hole by checking LINE ORDER, not just presence.

    Heredoc body lines are excluded from the usage scan.  A reference to
    PGAI_AGENT_KANBAN_ROOT_PATH inside a ``<<HELPTEXT ... HELPTEXT`` block is
    documentation (for example, a ``--help`` output block), not executable code.
    Including heredoc body text in the first-use scan produces false ordering
    violations when ``--help`` heredocs that describe the env var appear above
    the ``source env_bootstrap.sh`` line.

    Parameters
    ----------
    text:
        Full file content as a string.

    Returns
    -------
    tuple[bool, int, int]
        (ordering_ok, first_source_line, first_usage_line)
        ``ordering_ok`` is True when the source appears before the first usage
        (or when the file has a source but no runtime usage — exempt).
        Line numbers are 1-based; 0 means "not found".
        When ``ordering_ok`` is False, the caller should report both line numbers
        in the violation message so the operator knows exactly what to move.
    """
    lines = text.splitlines()
    heredoc_body = _heredoc_body_line_numbers(lines)
    first_source_line: int = 0
    first_usage_line: int = 0

    for lineno, line in enumerate(lines, start=1):
        # Skip heredoc body lines — they are documentation, not executable code.
        if lineno in heredoc_body:
            continue

        stripped = line.lstrip()
        if stripped.startswith("#"):
            continue

        # Detect the first approved-prelude source call.
        if first_source_line == 0:
            for prelude in _BASH_APPROVED_PRELUDES:
                if re.search(r"\b(source|\.)\b.*" + re.escape(prelude), stripped):
                    first_source_line = lineno
                    break

        # Detect the first non-comment, non-heredoc-body runtime use of the root env var.
        if first_usage_line == 0 and _ROOT_VAR in line:
            first_usage_line = lineno

    # Ordering is correct when:
    #  - There is a source AND it precedes the first usage.
    #  - There is a source but no usage (the bootstrap call itself may not
    #    count, and pure-bootstrap helpers don't use the var directly).
    if first_source_line == 0:
        # No source found — not an ordering issue, handled by _file_sources_approved_prelude.
        return True, 0, first_usage_line
    if first_usage_line == 0:
        # Source present, no runtime usage detected — ordering is fine.
        return True, first_source_line, 0
    return first_source_line < first_usage_line, first_source_line, first_usage_line


def _second_shell_env_source_lines(text: str) -> list[int]:
    """1-based lines that source a shell-env in a file that sources env_bootstrap.sh.

    Empty when the file does not source env_bootstrap.sh (wake_common.sh
    sources shell-env on its own terms) or sources no shell-env itself.
    Comment lines and heredoc bodies are not code and are skipped.
    """
    lines = text.splitlines()
    heredoc_body = _heredoc_body_line_numbers(lines)
    code = [
        (lineno, line)
        for lineno, line in enumerate(lines, start=1)
        if lineno not in heredoc_body and not _line_is_comment(line)
    ]
    if not any(re.search(r"\b(source|\.)\b.*env_bootstrap\.sh", line) for _, line in code):
        return []
    return [lineno for lineno, line in code if _BASH_SHELL_ENV_SOURCE_RE.match(line)]


def _set_line_errexit(line: str) -> bool | None:
    """The errexit state a top-level ``set`` line leaves, or None when it does not touch it.

    ``-e`` in an option cluster (``-e``, ``-eu``, ``-euo pipefail``) or
    ``-o errexit`` turns errexit on; the ``+`` forms turn it off. The last
    such option on the line wins, as it does in bash.
    """
    m = _BASH_TOP_SET_RE.match(line)
    if not m:
        return None
    tokens = m.group("args").split()
    state: bool | None = None
    for i, tok in enumerate(tokens):
        if not re.fullmatch(r"[-+][A-Za-z]+", tok):
            continue
        letters = tok[1:]
        if "e" in letters or (letters.endswith("o") and i + 1 < len(tokens) and tokens[i + 1] == "errexit"):
            state = tok[0] == "-"
    return state


def _unguarded_prelude_source_lines(text: str) -> list[int]:
    """1-based lines of top-level env_bootstrap.sh sources that do not stop on failure.

    A source stops on failure when its own line carries an ``||`` branch
    that exits or returns, or when errexit is on at that point from the
    top-level ``set`` lines above it. Only column-0 lines are judged;
    comment lines and heredoc bodies are skipped. A source line continued
    with a trailing backslash is read together with its continuation.
    """
    lines = text.splitlines()
    heredoc_body = _heredoc_body_line_numbers(lines)
    errexit = False
    unguarded: list[int] = []
    for idx, line in enumerate(lines):
        lineno = idx + 1
        if lineno in heredoc_body or _line_is_comment(line):
            continue
        state = _set_line_errexit(line)
        if state is not None:
            errexit = state
            continue
        if not _BASH_TOP_PRELUDE_SOURCE_RE.match(line):
            continue
        command = line
        follow = idx
        while command.rstrip().endswith("\\") and follow + 1 < len(lines):
            follow += 1
            command = command.rstrip()[:-1] + " " + lines[follow]
        if not errexit and not _BASH_PRELUDE_STOP_RE.search(command):
            unguarded.append(lineno)
    return unguarded


def check_bash_side(
    scripts_dir: Path,
    *,
    verbose: bool = False,
) -> list[Violation]:
    """Check all bash entry points in the swept directories.

    For each executable ``.sh`` file in ``scripts/``, ``scripts/cm/``, and
    ``scripts/dashboard/`` (non-recursive within each), if the file contains
    a non-comment reference to ``PGAI_AGENT_KANBAN_ROOT_PATH``, assert that
    it sources ``env_bootstrap.sh`` or ``wake_common.sh``. Every such file,
    whether or not it names the root, is also checked for a second
    shell-env source and for a top-level ``env_bootstrap.sh`` source that
    does not stop on the prelude's failure.

    Parameters
    ----------
    scripts_dir:
        Path to the ``scripts/`` directory (i.e. ``team/scripts/``).
    verbose:
        When True, print each file checked to stdout.

    Returns
    -------
    list[Violation]
        Violations found; empty list means green.
    """
    violations: list[Violation] = []

    for subdir in _BASH_SCRIPT_SUBDIRS:
        if subdir:
            target_dir = scripts_dir / subdir
        else:
            target_dir = scripts_dir

        if not target_dir.is_dir():
            if verbose:
                print(f"  [bash] directory not found, skipping: {target_dir}")
            continue

        # Non-recursive glob: only direct children of this directory.
        candidates = sorted(target_dir.glob("*.sh"))

        for sh_path in candidates:
            # Skip lib/ directory and non-executable files.
            if sh_path.parent.name == "lib":
                continue

            if not sh_path.is_file():
                continue

            is_exec = os.access(sh_path, os.X_OK)
            if verbose:
                exec_marker = "x" if is_exec else "-"
                print(f"  [bash] [{exec_marker}] {sh_path}")

            if not is_exec:
                # Only executable entry-point scripts are in scope.
                continue

            text = sh_path.read_text(encoding="utf-8", errors="replace")

            for lineno in _second_shell_env_source_lines(text):
                violations.append(
                    Violation(
                        path=sh_path,
                        message=(
                            f"sources a shell-env at line {lineno} after env_bootstrap.sh, which "
                            f"already sourced the root's shell-env once; remove the second source"
                        ),
                        line=lineno,
                        kind=_KIND_BASH_SECOND_SHELL_ENV,
                    )
                )

            for lineno in _unguarded_prelude_source_lines(text):
                violations.append(
                    Violation(
                        path=sh_path,
                        message=(
                            f"sources env_bootstrap.sh at line {lineno} without stopping on its "
                            f"failure (no '|| exit 1' on the line and no 'set -e' above it), so a "
                            f"prelude refusal lets the script run on"
                        ),
                        line=lineno,
                        kind=_KIND_BASH_UNGUARDED_PRELUDE,
                    )
                )

            rel_name = sh_path.relative_to(scripts_dir).as_posix()
            if not _file_references_root_var(text) and rel_name not in _BASH_ROOT_ENTRY_POINTS:
                # Script does not use the root env var — exempt.
                continue

            if not _file_sources_approved_prelude(text):
                violations.append(
                    Violation(
                        path=sh_path,
                        message=(
                            f"references {_ROOT_VAR} (or runs Python that reads it) but does not "
                            f"source an approved prelude (env_bootstrap.sh or wake_common.sh)"
                        ),
                        kind=_KIND_BASH_MISSING_PRELUDE,
                    )
                )
                continue

            # Ordering check: the approved prelude source must appear BEFORE
            # the first non-comment runtime use of the root env var.
            # A source present but placed AFTER the first usage is the predicate
            # hole this lint closes: the script still fails from a fresh shell
            # even though the old presence-only predicate reported it as clean.
            ordering_ok, src_line, use_line = _source_precedes_first_usage(text)
            if not ordering_ok:
                violations.append(
                    Violation(
                        path=sh_path,
                        message=(
                            f"sources approved prelude at line {src_line} but "
                            f"{_ROOT_VAR} is first used at line {use_line} — "
                            f"the source must appear before the first usage so "
                            f"the script bootstraps correctly from a fresh shell"
                        ),
                        line=use_line,
                        kind=_KIND_BASH_PRELUDE_ORDER,
                        prelude_line=src_line,
                    )
                )

    return violations


# ---------------------------------------------------------------------------
# Python-side check helpers
# ---------------------------------------------------------------------------


def _py_line_is_comment(line: str) -> bool:
    """Return True when the Python line is a comment (first non-ws char is ``#``)."""
    return line.lstrip().startswith("#")


def _py_is_string_literal_context(line: str, match_start: int) -> bool:
    """Return True when the match appears to be inside a docstring or string literal.

    Heuristic: the line content before the match starts with triple-quote
    or is part of a multi-line string.  This is a lightweight filter; the
    check is conservative (errs toward reporting rather than suppressing).
    """
    # If the line has a triple-quote before the match, consider it a string context.
    prefix = line[:match_start]
    return '"""' in prefix or "'''" in prefix


def check_python_file_for_direct_env_reads(
    py_path: Path,
    *,
    verbose: bool = False,
) -> list[tuple[int, str]]:
    """Scan a Python file for non-comment direct ``os.environ`` reads of the root var.

    Parameters
    ----------
    py_path:
        Path to the Python file to check.
    verbose:
        When True, print the file path being checked.

    Returns
    -------
    list[tuple[int, str]]
        List of (line_number, line_content) for each violation line.
    """
    if verbose:
        print(f"  [python] {py_path}")

    hits: list[tuple[int, str]] = []
    text = py_path.read_text(encoding="utf-8", errors="replace")

    for lineno, line in enumerate(text.splitlines(), start=1):
        if _py_line_is_comment(line):
            continue
        m = _PY_DIRECT_ENV_READ_RE.search(line)
        if m and not _py_is_string_literal_context(line, m.start()):
            hits.append((lineno, line.rstrip()))

    return hits


def _should_exclude_python_file(
    py_path: Path,
    *,
    team_dir: Path,
) -> bool:
    """Return True when the Python file should be excluded from the Python-side check.

    Excluded files:
      - ``pgai_agent_kanban/env.py``  — the canonical resolver itself owns
                                        the env-var access pattern
      - Any ``test_*.py`` or ``conftest.py`` file under team_dir — test
        files legitimately monkeypatch the env var
      - Any file whose path RELATIVE TO team_dir has a ``tests`` component
        (i.e. files under team/tests/, team/pgai_agent_kanban/api/tests/, etc.)

    The relative-path check avoids false exclusions when the team_dir itself
    is located under a directory named ``tests`` (which can happen when pytest
    places tmp_path under /tmp/.../tests/...).
    """
    name = py_path.name

    # The canonical resolver owns the env-var access pattern.
    if name == _CANONICAL_RESOLVER_NAME and _CANONICAL_RESOLVER_PACKAGE in str(py_path):
        return True

    # Test files and conftest files may monkeypatch the env var.
    if name.startswith("test_") or name == "conftest.py":
        return True

    # Files under any directory named "tests" RELATIVE to team_dir are excluded.
    # Use relative_to() so we check the path within the scanned tree only,
    # not ancestor directories outside the scan root.
    try:
        relative = py_path.relative_to(team_dir)
    except ValueError:
        # py_path is not under team_dir — leave it to the caller to handle.
        return False

    if "tests" in relative.parts:
        return True

    return False


def check_python_side(
    team_dir: Path,
    *,
    verbose: bool = False,
) -> list[Violation]:
    """Check Python entry points and package modules for direct env-var reads.

    Scans ``team/scripts/*.py`` and ``team/pgai_agent_kanban/**/*.py``
    (excluding the canonical resolver and test files) for lines that access
    ``PGAI_AGENT_KANBAN_ROOT_PATH`` directly via ``os.environ``.

    Parameters
    ----------
    team_dir:
        Path to the ``team/`` directory.
    verbose:
        When True, print each file checked.

    Returns
    -------
    list[Violation]
        Violations found; empty list means green.
    """
    violations: list[Violation] = []

    for scan_subdir in _PYTHON_SCAN_DIRS:
        scan_dir = team_dir / scan_subdir
        if not scan_dir.is_dir():
            if verbose:
                print(f"  [python] directory not found, skipping: {scan_dir}")
            continue

        if scan_subdir == "scripts":
            # Only direct .py files in scripts/ — not subdirectories.
            candidates = sorted(scan_dir.glob("*.py"))
        else:
            # Recursive scan of pgai_agent_kanban/ package.
            candidates = sorted(scan_dir.rglob("*.py"))

        for py_path in candidates:
            if _should_exclude_python_file(py_path, team_dir=team_dir):
                if verbose:
                    print(f"  [python] [excluded] {py_path}")
                continue

            hits = check_python_file_for_direct_env_reads(py_path, verbose=verbose)
            for lineno, line_content in hits:
                violations.append(
                    Violation(
                        path=py_path,
                        message=(
                            f"line {lineno}: direct os.environ read of {_ROOT_VAR} "
                            f"outside the canonical resolver — "
                            f"import resolve_kanban_root from pgai_agent_kanban.env instead: "
                            f"{line_content!r}"
                        ),
                        line=lineno,
                        kind=_KIND_PYTHON_DIRECT_READ,
                    )
                )

    return violations


# ---------------------------------------------------------------------------
# Reporting
# ---------------------------------------------------------------------------


def _report_violations(violations: list[Violation], side: str) -> None:
    """Print violation messages to stdout, one per line."""
    for v in violations:
        print(f"[{side}] {v.path}: {v.message}")


def _remedy(v: Violation, *, scripts_dir: Path, relint: str) -> str:
    """A runnable remedy for one violation, ending with the re-check.

    A bash script with no prelude gets the ``sed`` that inserts the
    canonical ``source ... || exit 1`` line, with the prelude path relative
    to the script's own directory, after its first line (the shebang). An
    unguarded prelude source gets the ``sed`` that appends ``|| exit 1``
    after the prelude path on its line. A late prelude, a second shell-env
    source or a direct Python read needs an edit no command can make
    safely, so the remedy names the exact file and lines, then re-checks.
    """
    if v.kind == _KIND_BASH_MISSING_PRELUDE:
        prelude = os.path.relpath(scripts_dir / "lib" / "env_bootstrap.sh", v.path.parent)
        source_line = f'source "$(dirname "$(readlink -f "${{BASH_SOURCE[0]}}")")/{prelude}" || exit 1'
        return f"sed -i '1a {source_line}' \"{v.path}\" && {relint}"
    if v.kind == _KIND_BASH_UNGUARDED_PRELUDE:
        return f"sed -i '{v.line}s/\\(env_bootstrap\\.sh\"\\?\\)/\\1 || exit 1/' \"{v.path}\" && {relint}"
    if v.kind == _KIND_BASH_PRELUDE_ORDER:
        return (
            f"in {v.path}, move the prelude source on line {v.prelude_line} above line "
            f"{v.line} (the first use of {_ROOT_VAR}), then re-check: {relint}"
        )
    if v.kind == _KIND_BASH_SECOND_SHELL_ENV:
        return (
            f"in {v.path}, remove the shell-env source on line {v.line} (and any if-block "
            f"around it); env_bootstrap.sh has already sourced it. Then re-check: {relint}"
        )
    return (
        f"in {v.path}, replace the os.environ read of {_ROOT_VAR} on line {v.line} with "
        f"resolve_kanban_root() imported from pgai_agent_kanban.env, then re-check: {relint}"
    )


def _findings(violations: list[Violation], *, team_dir: Path, scripts_dir: Path) -> list[dict]:
    """One quality finding per violation, each with its own runnable remedy."""
    repo_root = team_dir.parent
    relint = f'python3 "{Path(__file__).resolve()}" --team-dir "{team_dir}"'
    return [
        quality_finding(
            _LINT_NAME,
            f"{display_path(v.path, repo_root)}: {v.message}",
            _remedy(v, scripts_dir=scripts_dir, relint=relint),
            file=display_path(v.path, repo_root),
            line=v.line,
            kind=v.kind,
        )
        for v in violations
    ]


# ---------------------------------------------------------------------------
# CLI entry point
# ---------------------------------------------------------------------------


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="lint_env_bootstrap",
        description=(
            "Class-closer lint: assert the env-bootstrap contract on bash entry points "
            "(must source env_bootstrap.sh or wake_common.sh, and that source must stop "
            "the script when the prelude fails: '|| exit 1' on the source line or "
            "'set -e' above it) and Python entry points "
            "(must not read PGAI_AGENT_KANBAN_ROOT_PATH via os.environ directly).  "
            "Quality class: each violation is a finding, and the lint exits 0 "
            "whatever it finds."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Exit codes:\n"
            "  0  Scan ran, whatever it found (violations are findings).\n"
            "  2  Usage error or directory not found.\n"
        ),
    )
    parser.add_argument(
        "--team-dir",
        metavar="PATH",
        default=None,
        help=(
            "Root of the team/ directory (default: parent of this script's directory, "
            "i.e. team/ when the script lives at team/scripts/)."
        ),
    )
    parser.add_argument(
        "--bash-only",
        action="store_true",
        default=False,
        help="Run only the bash-side check.",
    )
    parser.add_argument(
        "--python-only",
        action="store_true",
        default=False,
        help="Run only the Python-side check.",
    )
    parser.add_argument(
        "--findings-file",
        metavar="PATH",
        default=None,
        help=(
            "Write the findings as a JSON array to PATH (parent directories "
            "created; written even when empty).  Findings are printed either way."
        ),
    )
    parser.add_argument(
        "--verbose",
        "-v",
        action="store_true",
        default=False,
        help="Print each file as it is checked.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    """Run the env-bootstrap lint over the selected sides.

    Exit codes: 0 whatever was found (each violation is a quality finding,
    printed and written to --findings-file); 2 usage error, or the team/ or
    scripts/ directory not found.
    """
    parser = _build_parser()
    args = parser.parse_args(argv)

    # Resolve team_dir from --team-dir or from this script's own location.
    if args.team_dir:
        team_dir = Path(args.team_dir).resolve()
    else:
        # Default: team/ is the parent of the directory that contains this script.
        # This script lives at team/scripts/lint_env_bootstrap.py.
        team_dir = Path(__file__).resolve().parent.parent

    scripts_dir = team_dir / "scripts"

    if not team_dir.is_dir():
        print(f"ERROR: team directory not found: {team_dir}", file=sys.stderr)
        return 2

    if not scripts_dir.is_dir():
        print(f"ERROR: scripts directory not found: {scripts_dir}", file=sys.stderr)
        return 2

    run_bash = not args.python_only
    run_python = not args.bash_only

    all_violations: list[Violation] = []

    if run_bash:
        if args.verbose:
            print(f"[bash] Scanning entry points under {scripts_dir} ...")
        bash_violations = check_bash_side(scripts_dir, verbose=args.verbose)
        _report_violations(bash_violations, side="bash")
        all_violations.extend(bash_violations)

    if run_python:
        if args.verbose:
            print(f"[python] Scanning Python files under {team_dir} ...")
        python_violations = check_python_side(team_dir, verbose=args.verbose)
        _report_violations(python_violations, side="python")
        all_violations.extend(python_violations)

    findings = _findings(all_violations, team_dir=team_dir, scripts_dir=scripts_dir)
    write_findings_file(args.findings_file, findings, lint="lint_env_bootstrap")

    sides = []
    if run_bash:
        sides.append("bash")
    if run_python:
        sides.append("python")

    if all_violations:
        print(f"\nlint_env_bootstrap: {len(all_violations)} violation(s) found " f"(sides checked: {', '.join(sides)})")
        # CENSUS-ANCHOR: env-bootstrap-01
        # CONVERT: a kanban-root read outside the canonical resolver is a
        # contract gap with zero runtime-failure risk to this run -- recorded
        # as findings; returns 0.
        emit_error_contract(
            "lint.env-bootstrap",
            f"{len(findings)} kanban-root access(es) under {team_dir} break the env-bootstrap "
            "contract (env_bootstrap.sh / resolve_kanban_root, sourced first and stopped on "
            "failure); each is listed above.",
            findings[0]["remedy"],
        )
        return 0

    print(f"lint_env_bootstrap: OK (sides checked: {', '.join(sides)})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
