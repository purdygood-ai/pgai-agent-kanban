"""
test_pp_run_ops_sweep.py
========================
Enforces the sweep invariant: no bare ``python3 -m pgai_agent_kanban`` invocation
exists in team/scripts/ outside the documented exemption list.

WHY THIS EXISTS
---------------
Every bare ``python3 -m pgai_agent_kanban.*`` invocation is cwd-dependent: it
resolves the package only when the working directory happens to be the kanban
root or team/ directory.  The shared pp_run_ops helper (team/scripts/lib/pp_run_ops.sh)
sets PYTHONPATH correctly from its own location so callers are cwd-independent.

The sweep invariant is the mechanically-verifiable completeness signal: if a
future edit re-introduces a bare invocation outside the exemption list, this test
fails before the change reaches the RC.

EXEMPTIONS
----------
Two call sites are permanently exempt and appear in the exemption list below with
rationale:

  team/scripts/lib/pp_run_ops.sh
      The shared helper itself.  It MUST contain the literal ``python3 -m``
      invocation — that is the implementation of the cwd-independent wrapper.
      Excluding it from the scan is correct by definition.

  team/scripts/generate-icd.sh
      The ICD wrapper invokes ``python3 -P -m pgai_agent_kanban.api.generate_icd``
      directly with ``PYTHONPATH`` pre-set to the dev-tree ``team/`` directory.
      Routing through pp_run_ops would allow KANBAN_ROOT to override the
      caller-set PYTHONPATH entry (pp_run_ops prepends its own-tree root, which
      in a wake-script environment equals the live install, not the dev tree).
      Keeping the direct invocation preserves the correct import precedence for
      a script that explicitly requires the dev-tree package.

  team/scripts/lib/md_field.sh
      The section readers (read_md_field, read_md_fields) start python3
      straight from the calling shell, so a call starts one process and
      re-sources nothing. They compose the same cwd-independent PYTHONPATH
      pp_run_ops composes, from the tree root md_field.sh resolves once at
      load.

HOW THE GATE WORKS
------------------
Pattern: ``python3 [options] -m pgai_agent_kanban``

A second check covers every file, the exempt ones included: each
``python3 -m`` start of a kanban module carries ``-P``, so the working
directory never supplies the package, and a verb run from a directory
holding a decoy package still runs its own tree's.

Scope: all files under team/scripts/, recursively.
Exemptions: the three files named above are excluded from the scan.

Negative proof: a temp file containing a synthetic bare invocation is confirmed
to match the pattern, showing the gate can catch new violations if they appear.

TEST NAMING CONVENTION (roles/TESTER.md Anti-pattern 6)
-----------------------------------------------
All test function names describe behavior, not the bug ID or task ID that
prompted them.
"""

from __future__ import annotations

import pathlib
import re
import subprocess

import pytest
from tests.fixtures.binary_guard import require_binary


@pytest.fixture(autouse=True)
def _require_git() -> None:
    """Skip every test in this module when git is not on PATH.

    Every test here builds, inspects, or drives a real git repository; a
    module-wide autouse guard keeps that requirement in one place instead
    of repeating a per-test check at each git-dependent call site.
    """
    require_binary("git", label="pp-run-ops-sweep")


# ---------------------------------------------------------------------------
# Exemption list (one entry per file; includes rationale as a comment above).
# The paths are relative to the repo root and matched as exact file-relative
# suffixes of each scanned file's repo-relative path.
# ---------------------------------------------------------------------------

# team/scripts/lib/pp_run_ops.sh — the shared helper itself: MUST contain
# the bare invocation because it IS the cwd-independent wrapper implementation.
#
# team/scripts/generate-icd.sh — ICD wrapper: routes directly to avoid
# KANBAN_ROOT overriding the pre-set dev-tree PYTHONPATH.
#
# team/scripts/lib/md_field.sh — the section readers start python3 straight
# from the calling shell, one process per call, with the cwd-independent
# PYTHONPATH composed by pp_run_ops' own precedence contract from the tree
# root md_field.sh resolves once at load (_md_field_pythonpath_into).
_EXEMPT_SUFFIXES: tuple[str, ...] = (
    "team/scripts/lib/pp_run_ops.sh",
    "team/scripts/generate-icd.sh",
    "team/scripts/lib/md_field.sh",
)

# Interpreter options between ``python3`` and ``-m`` (``-P`` in particular)
# do not make an invocation any less bare: it still bypasses the helper.
_BARE_INVOCATION_PATTERN = re.compile(r"python3(?:\s+-[A-Za-z]+)*\s+-m\s+pgai_agent_kanban")

# A python3 -m start of a kanban module, named literally or through a quoted
# variable (``"${_module}"``), that lacks -P (safe path). Without -P,
# ``python3 -m`` puts the working directory first on sys.path, so a
# pgai_agent_kanban/ folder in the caller's directory shadows the package
# PYTHONPATH names.
_UNSAFE_PATH_PATTERN = re.compile(r"python3\s+-m\s+(?:pgai_agent_kanban|\"\$)")

_SCRIPTS_LIB = pathlib.Path(__file__).resolve().parents[2] / "scripts" / "lib"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _repo_root() -> pathlib.Path:
    """Return the absolute path to the repository root.

    Resolved via git so the result is correct regardless of the working
    directory the test runner uses.
    """
    result = subprocess.run(
        ["git", "rev-parse", "--show-toplevel"],
        capture_output=True,
        text=True,
        check=True,
    )
    return pathlib.Path(result.stdout.strip())


def _find_violations() -> list[str]:
    """Return a list of '<file>:<line>:<content>' strings for each violation.

    Scans all files under team/scripts/ recursively for the bare invocation
    pattern, then filters out any file whose repo-relative path ends with an
    exempt suffix.  Returns an empty list when the invariant holds.
    """
    root = _repo_root()
    scripts_dir = root / "team" / "scripts"

    if not scripts_dir.is_dir():
        raise FileNotFoundError(
            f"team/scripts/ directory not found at {scripts_dir}; " "repo root resolution may be wrong."
        )

    violations: list[str] = []

    for candidate in scripts_dir.rglob("*"):
        if not candidate.is_file():
            continue

        try:
            rel_path = candidate.relative_to(root)
        except ValueError:
            rel_path = candidate

        rel_str = str(rel_path).replace("\\", "/")

        # Skip files on the exemption list.
        if any(rel_str.endswith(suffix) for suffix in _EXEMPT_SUFFIXES):
            continue

        try:
            lines = candidate.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue

        for lineno, line in enumerate(lines, start=1):
            if _BARE_INVOCATION_PATTERN.search(line):
                violations.append(f"{rel_str}:{lineno}:{line.rstrip()}")

    return violations


# ---------------------------------------------------------------------------
# Gate test
# ---------------------------------------------------------------------------


def test_no_bare_python3_module_invocations_outside_exemptions() -> None:
    """No bare python3 -m pgai_agent_kanban invocations exist outside the exemption list.

    Every invocation of the pgai_agent_kanban package via python3 -m must go
    through the pp_run_ops shared helper (or be listed in the exemption list
    above with rationale).  Bare invocations are cwd-dependent and fail in any
    environment where team/ is not on sys.path.

    Exempted files:
      - team/scripts/lib/pp_run_ops.sh   (the helper itself — must contain the form)
      - team/scripts/generate-icd.sh     (uses direct invocation with explicit PYTHONPATH
                                          to keep dev-tree precedence)
    """
    violations = _find_violations()
    assert not violations, (
        f"Sweep invariant violated — {len(violations)} bare 'python3 -m pgai_agent_kanban' "
        f"invocation(s) found outside the exemption list:\n"
        + "\n".join(f"  {v}" for v in violations)
        + "\n\nRoute all invocations through the pp_run_ops shared helper "
        "(team/scripts/lib/pp_run_ops.sh) for cwd-independent package resolution.  "
        "If the invocation is legitimately exempt, add it to _EXEMPT_SUFFIXES in this "
        "file with a rationale comment."
    )


# ---------------------------------------------------------------------------
# Negative proof: the pattern DOES catch a synthetic bare invocation
# ---------------------------------------------------------------------------


def test_bare_invocation_pattern_detects_synthetic_violation(
    tmp_path: pathlib.Path,
) -> None:
    """The bare-invocation pattern matches a known-bad python3 -m call.

    This is the negative proof: it confirms the scan mechanism can detect a
    violation, not merely that the real files happen to be clean.  Without
    this, a bug in _find_violations() would make the gate always green.
    """
    bad_script = tmp_path / "bad_wrapper.sh"
    bad_script.write_text(
        "#!/usr/bin/env bash\n"
        "# Synthetic bare invocation — should be caught by the sweep gate.\n"
        'python3 -m pgai_agent_kanban.ops close_item "$project_root" "$key" done\n',
        encoding="utf-8",
    )

    matching_lines = [
        line for line in bad_script.read_text(encoding="utf-8").splitlines() if _BARE_INVOCATION_PATTERN.search(line)
    ]

    assert len(matching_lines) >= 1, (
        f"Expected the bare-invocation pattern to match at least 1 line in the synthetic "
        f"bad script; got {len(matching_lines)}: {matching_lines!r}.  "
        "The pattern may be wrong — check _BARE_INVOCATION_PATTERN."
    )


def test_bare_invocation_pattern_does_not_match_pp_run_ops_call(
    tmp_path: pathlib.Path,
) -> None:
    """The pattern does not match the correct pp_run_ops form.

    A line like ``pp_run_ops pgai_agent_kanban.ops close_item ...`` must not
    trigger the gate.  Only the bare ``python3 -m`` prefix is disallowed.
    """
    clean_script = tmp_path / "clean_wrapper.sh"
    clean_script.write_text(
        "#!/usr/bin/env bash\n"
        "source lib/pp_run_ops.sh\n"
        'pp_run_ops pgai_agent_kanban.ops close_item "$project_root" "$key" done\n',
        encoding="utf-8",
    )

    matching_lines = [
        line for line in clean_script.read_text(encoding="utf-8").splitlines() if _BARE_INVOCATION_PATTERN.search(line)
    ]

    assert not matching_lines, (
        f"Pattern incorrectly matched pp_run_ops call: {matching_lines!r}.  "
        "The scan must only flag 'python3 -m pgai_agent_kanban', not the helper form."
    )


def test_exempt_suffixes_cover_expected_files() -> None:
    """The exemption list names exactly the three expected files.

    Verifies the exemption list has not silently grown or shrunk.  If a new
    exemption is added without rationale, or an existing exemption is
    accidentally removed, this test fails and forces an explicit acknowledgment.
    """
    expected = frozenset(
        {
            "team/scripts/lib/pp_run_ops.sh",
            "team/scripts/generate-icd.sh",
            "team/scripts/lib/md_field.sh",
        }
    )
    actual = frozenset(_EXEMPT_SUFFIXES)
    assert actual == expected, (
        f"Exemption list mismatch.\n"
        f"  Expected: {sorted(expected)}\n"
        f"  Actual:   {sorted(actual)}\n"
        "If a new exemption is legitimately needed, add it to _EXEMPT_SUFFIXES "
        "in this file with a rationale comment.  Removing an exemption requires "
        "confirming that the file no longer contains bare invocations."
    )


# ---------------------------------------------------------------------------
# Safe path: the working directory never supplies the package
# ---------------------------------------------------------------------------


def _scripts_files() -> list[pathlib.Path]:
    """Every file under team/scripts/ outside team/scripts/harness/."""
    scripts_dir = _repo_root() / "team" / "scripts"
    harness = scripts_dir / "harness"
    return [p for p in scripts_dir.rglob("*") if p.is_file() and harness not in p.parents]


def test_every_kanban_module_start_under_scripts_uses_the_safe_path_option() -> None:
    """Every python3 -m start of a kanban module under team/scripts runs with -P.

    The exempt files are included: they are the call sites the exemption
    list exists for, and each must keep the working directory off sys.path.
    """
    unsafe: list[str] = []
    for path in _scripts_files():
        try:
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        for lineno, line in enumerate(lines, start=1):
            if _UNSAFE_PATH_PATTERN.search(line):
                unsafe.append(f"{path}:{lineno}:{line.strip()}")
    assert not unsafe, "python3 -m without -P puts the working directory first on sys.path; add -P:\n" + "\n".join(
        unsafe
    )


@pytest.fixture()
def decoy_cwd(tmp_path: pathlib.Path) -> pathlib.Path:
    """A working directory holding a pgai_agent_kanban package that raises on import."""
    decoy = tmp_path / "decoy"
    (decoy / "pgai_agent_kanban").mkdir(parents=True)
    (decoy / "pgai_agent_kanban" / "__init__.py").write_text(
        'raise RuntimeError("decoy pgai_agent_kanban imported from the working directory")\n', encoding="utf-8"
    )
    (decoy / "status.md").write_text("# Status\n\n## State\nBACKLOG\n", encoding="utf-8")
    return decoy


@pytest.mark.parametrize(
    "command",
    [
        pytest.param(
            ["bash", str(_SCRIPTS_LIB / "pp_run_ops.sh"), "pgai_agent_kanban.task_status", "--read-state", "status.md"],
            id="exec-style",
        ),
        pytest.param(
            [
                "bash",
                "-c",
                f'source "{_SCRIPTS_LIB / "pp_run_ops.sh"}" && '
                "pp_run_ops pgai_agent_kanban.task_status --read-state status.md",
            ],
            id="sourced",
        ),
        pytest.param(
            ["bash", "-c", f'source "{_SCRIPTS_LIB / "md_field.sh"}" && read_md_field status.md State'],
            id="md-field-reader",
        ),
    ],
)
def test_verb_runs_its_own_package_from_a_working_directory_holding_a_decoy(
    decoy_cwd: pathlib.Path, command: list[str]
) -> None:
    """A verb started from a directory holding a decoy package runs its own tree's package."""
    result = subprocess.run(command, cwd=decoy_cwd, capture_output=True, text=True, timeout=60)
    assert "decoy" not in result.stderr, result.stderr
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "BACKLOG"
