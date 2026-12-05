#!/usr/bin/env python3
"""
lint_python_import_completeness.py
===================================
Pre-flight lint that scans Python files for third-party imports and reports
each imported package not declared in any of the repository's requirements
files (requirements.txt, requirements-test.txt,
requirements-codegraph-languages.txt).

The lint prevents the class of failure where a new import is added to the
codebase but the corresponding pip package is not added to the requirements
files, causing ModuleNotFoundError inside a container or a fresh environment.

SCAN DIRECTORIES
----------------
By default, the lint walks three directory trees relative to the team/ root:

  team/scripts/                — Python entry-point scripts
  team/pgai_agent_kanban/      — the main Python package
  team/tests/                  — test suite

REQUIREMENTS FILES
------------------
The lint reads the union of three files, all located at the repository root
(two levels above team/):

  requirements.txt                      — runtime dependencies
  requirements-test.txt                 — test dependencies
  requirements-codegraph-languages.txt  — the optional code-graph language
                                          pack, installed by hand

A package declared in any one of them covers its import.  A file that is
absent contributes nothing.  The ``-r <file>`` include directives in
requirements-test.txt are resolved automatically.

STDLIB EXCLUSION
----------------
The standard-library module set is derived from ``sys.stdlib_module_names``
(available on Python 3.10+, targeting Python >= 3.12 per the project's
pyproject.toml).  No additional hard-coded list is used — the stdlib set is
always authoritative for the running interpreter.

LOCAL PACKAGE EXCLUSION
-----------------------
Imports whose top-level name resolves to a file or directory under the scan
trees (i.e. packages developed in this repo) are excluded from the check.
The exclusion is computed dynamically by walking team/ for ``__init__.py``
markers, top-level ``.py`` files, and known root package names
(``pgai_agent_kanban``, ``tests``, etc.).

PACKAGE NAME → IMPORT NAME MAPPING
------------------------------------
Pip package names do not always match the Python import name they provide
(e.g. ``PyYAML`` installs as ``yaml``).  The canonical mapping used by this
lint is declared in ``_PACKAGE_TO_IMPORT_NAMES`` below and should be updated
whenever a new package with a non-obvious import name is added to the
requirements files.

FINDINGS
--------
CONVERT (quality class, team/SOP-core.md "Gates and Refusals"): an
undeclared import is a packaging gap, not a failure of the run that finds
it.  Each uncovered (module, file) pair is printed and recorded as one
finding; with --findings-file the findings are written as a JSON array (the
shape pgai_agent_kanban.lint.findings defines), which the gated runners
merge per instance with gated_runner_merge_findings_file.

EXIT CODES
----------
  0   Scan ran, whatever it found (uncovered imports are findings).
  2   Usage error or the specified directory was not found.

USAGE
-----
  python3 scripts/lint_python_import_completeness.py [OPTIONS]

  --team-dir PATH         Root of the team/ directory (default: parent of
                          this script's directory, i.e. team/ when the
                          script lives at team/scripts/).
  --repo-root PATH        Repository root (default: two levels above team/).
                          Used to locate the requirements files.
  --findings-file PATH    Write the findings as a JSON array to PATH
                          (parent directories created; written even when
                          empty).
  --verbose, -v           Print each file as it is checked.

EXAMPLES
--------
  # From the repository root:
  python3 team/scripts/lint_python_import_completeness.py

  # With explicit paths:
  python3 team/scripts/lint_python_import_completeness.py \\
      --team-dir /path/to/team \\
      --repo-root /path/to/repo

  # Record findings for a downstream merge:
  python3 team/scripts/lint_python_import_completeness.py \\
      --findings-file "${PGAI_AGENT_KANBAN_TEMP_DIR}/lint/python_import_completeness.json"
"""

from __future__ import annotations

import argparse
import ast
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

_LINT_NAME = "python_import_completeness"

# ---------------------------------------------------------------------------
# Directories scanned relative to team/.
# ---------------------------------------------------------------------------

_SCAN_SUBDIRS: tuple[str, ...] = (
    "scripts",
    "pgai_agent_kanban",
    "tests",
)

# ---------------------------------------------------------------------------
# Directory names excluded from the scan.
#
# Files under directories whose name (not full path) matches one of these
# entries are skipped.  The exclusions prevent deliberate bad-example fixtures
# and virtual-environment artifacts from being evaluated.
#
# ``fixtures`` — the tests/fixtures/ subdirectory contains intentional
#    anti-pattern examples used by lint unit tests.  Scanning them would
#    produce false violations (the stray imports are planted deliberately).
# ``__pycache__`` — compiled bytecode; not source.
# ``.venv`` — virtualenv packages; third-party code, not project source.
# ---------------------------------------------------------------------------

_EXCLUDED_DIR_NAMES: frozenset[str] = frozenset(
    {
        "fixtures",
        "__pycache__",
        ".venv",
    }
)

# ---------------------------------------------------------------------------
# Requirements files, relative to the repository root.
#
# requirements-codegraph-languages.txt is optional (the code graph's language
# pack, kept apart for its higher platform floor); an import it declares is
# as covered as one requirements.txt declares.
# ---------------------------------------------------------------------------

_REQUIREMENTS_FILES: tuple[str, ...] = (
    "requirements.txt",
    "requirements-test.txt",
    "requirements-codegraph-languages.txt",
)

# ---------------------------------------------------------------------------
# Canonical pip-package-name → Python import name(s) mapping.
#
# Keys are normalised pip package names (lower-case, hyphens → underscores).
# Values are the set of top-level Python module names that package installs.
#
# Add an entry here when the pip package name differs from the import name, or
# when a single package installs multiple importable top-level names, or when
# a package (e.g. a pytest plugin) installs no importable top-level module at
# all (map to an empty set to mark it as "declared but not directly imported").
#
# Packages whose pip name matches the import name (e.g. ``pydantic``,
# ``fastapi``, ``pytest``) do not need an entry — the default normalisation
# (lower-case, hyphens → underscores) handles them automatically.
# ---------------------------------------------------------------------------

_PACKAGE_TO_IMPORT_NAMES: dict[str, frozenset[str]] = {
    # PyYAML installs as the 'yaml' module.
    "pyyaml": frozenset({"yaml"}),
    # pytest-cov is a pytest plugin — it does not expose a top-level import.
    "pytest_cov": frozenset(),
    # pytest-xdist installs as the 'xdist' module.
    "pytest_xdist": frozenset({"xdist"}),
}


# ---------------------------------------------------------------------------
# Result type
# ---------------------------------------------------------------------------


class ImportViolation(NamedTuple):
    """A single import-completeness violation."""

    source_file: Path  # Python file containing the import
    module_name: str  # Top-level import name that is not covered


# ---------------------------------------------------------------------------
# Requirements parsing
# ---------------------------------------------------------------------------


def _normalise_pkg_name(name: str) -> str:
    """Normalise a pip package name to the canonical comparison key.

    Pip normalises package names by lower-casing and replacing hyphens,
    underscores, and dots with a single canonical separator.  We use
    lower-case + hyphen-to-underscore as a lightweight approximation that
    covers every package in the current requirements files.
    """
    return name.lower().replace("-", "_").replace(".", "_")


def _strip_extras(name: str) -> str:
    """Remove the extras bracket from a package name, e.g. ``fastapi[standard]`` → ``fastapi``."""
    bracket = name.find("[")
    if bracket != -1:
        return name[:bracket]
    return name


def _strip_version(name: str) -> str:
    """Strip any version specifier from a requirement string.

    Examples:
        ``pydantic>=2.0``      → ``pydantic``
        ``pytest==7.4``        → ``pytest``
        ``PyYAML``             → ``PyYAML``
    """
    return re.split(r"[><=!~;]", name, maxsplit=1)[0].strip()


def parse_requirements_file(
    req_path: Path,
    *,
    repo_root: Path,
    _seen: set[Path] | None = None,
) -> set[str]:
    """Parse a requirements file and return the set of normalised package names.

    Handles:
      - Blank lines and comment lines (``#``).
      - ``-r <other-file>`` include directives (resolved relative to repo_root).
      - Version specifiers (``>=``, ``==``, ``~=``, etc.).
      - Extras (``fastapi[standard]``).

    Args:
        req_path:   Absolute path to the requirements file.
        repo_root:  Repository root, used to resolve ``-r`` includes.
        _seen:      Internal guard against circular includes.

    Returns:
        Set of normalised package names (e.g. ``{'fastapi', 'pydantic', 'pyyaml'}``).
    """
    if _seen is None:
        _seen = set()

    if req_path in _seen:
        return set()
    _seen.add(req_path)

    if not req_path.is_file():
        return set()

    packages: set[str] = set()
    for raw_line in req_path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw_line.strip()

        # Skip blank lines and comments.
        if not line or line.startswith("#"):
            continue

        # Handle -r includes.
        if line.startswith("-r ") or line.startswith("-r\t"):
            included = repo_root / line[2:].strip()
            packages |= parse_requirements_file(included, repo_root=repo_root, _seen=_seen)
            continue

        # Skip other option lines (-c, --index-url, etc.).
        if line.startswith("-"):
            continue

        # Strip extras, version specifier, and normalise.
        bare = _strip_extras(_strip_version(line))
        if bare:
            packages.add(_normalise_pkg_name(bare))

    return packages


def build_requirements_union(repo_root: Path) -> set[str]:
    """Return the union of all declared package names from all requirements files.

    Args:
        repo_root:  Repository root directory.

    Returns:
        Set of normalised package names.
    """
    union: set[str] = set()
    for filename in _REQUIREMENTS_FILES:
        req_path = repo_root / filename
        union |= parse_requirements_file(req_path, repo_root=repo_root)
    return union


# ---------------------------------------------------------------------------
# Import-name set derivation from declared packages
# ---------------------------------------------------------------------------


def _packages_to_import_names(packages: set[str]) -> set[str]:
    """Convert a set of normalised pip package names to Python import names.

    For each package:
      1. Check ``_PACKAGE_TO_IMPORT_NAMES`` for an explicit mapping.
         - If found and the value is non-empty, add all mapped import names.
         - If found and the value is empty (plugin), skip (no import expected).
      2. Otherwise, the import name is the package name itself (normalised).

    Args:
        packages:  Set of normalised pip package names.

    Returns:
        Set of Python module names that are covered by the declared packages.
    """
    covered: set[str] = set()
    for pkg in packages:
        if pkg in _PACKAGE_TO_IMPORT_NAMES:
            covered |= _PACKAGE_TO_IMPORT_NAMES[pkg]
        else:
            # Default: the import name is the normalised package name.
            covered.add(pkg)
    return covered


# ---------------------------------------------------------------------------
# Local package name discovery
# ---------------------------------------------------------------------------


def discover_local_names(team_dir: Path) -> set[str]:
    """Return the set of top-level Python names that are local to this repo.

    A name is "local" when it corresponds to a file or directory under team/
    that could be imported as a top-level module when team/ is on sys.path.

    This covers:
      - ``pgai_agent_kanban/`` (the main package)
      - ``scripts/*.py`` (lint scripts, pseudocron, etc.)
      - ``pm-agent/`` sub-directories and scripts
      - ``tests/`` package and its sub-packages

    Additionally, a fixed set of well-known local root names is always included
    to handle cases where the repo layout changes.

    Args:
        team_dir:  Absolute path to the team/ directory.

    Returns:
        Set of top-level module/package names that should NOT be treated as
        third-party.
    """
    # Seed with known root package names that are always local.
    local: set[str] = {"pgai_agent_kanban", "tests", "conftest", "pm_agent"}

    # Walk team/ for package directories (__init__.py present) and .py files.
    for path in team_dir.rglob("*"):
        if path.is_dir() and (path / "__init__.py").exists():
            local.add(path.name)
        elif path.is_file() and path.suffix == ".py" and path.name != "__init__.py":
            local.add(path.stem)

    return local


# ---------------------------------------------------------------------------
# AST-based import extraction
# ---------------------------------------------------------------------------


def extract_third_party_imports(
    py_file: Path,
    *,
    stdlib_names: frozenset[str],
    local_names: set[str],
) -> list[str]:
    """Return the list of third-party top-level import names in a Python file.

    Parses the file with ast.parse and walks Import and ImportFrom nodes.
    An import is "third-party" when its top-level name is:
      - Not in sys.stdlib_module_names
      - Not in local_names (in-repo modules/packages)
      - Not a relative import (level > 0)
      - Not a private name (starts with ``_``)

    SyntaxError is caught and reported as a warning on stderr; the file is
    then skipped (no imports collected from a file that cannot be parsed).

    Args:
        py_file:       Path to the Python source file.
        stdlib_names:  Frozen set of standard-library module names.
        local_names:   Set of local (in-repo) importable names to exclude.

    Returns:
        Sorted list of distinct third-party top-level import names.
    """
    try:
        source = py_file.read_text(encoding="utf-8", errors="replace")
        tree = ast.parse(source, filename=str(py_file))
    except SyntaxError as exc:
        print(
            f"WARNING: cannot parse {py_file}: {exc}",
            file=sys.stderr,
        )
        return []

    found: set[str] = set()

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                top = alias.name.split(".")[0]
                if _is_third_party(top, stdlib_names, local_names):
                    found.add(top)

        elif isinstance(node, ast.ImportFrom):
            # Relative imports (level > 0) are always local.
            if node.level and node.level > 0:
                continue
            if node.module:
                top = node.module.split(".")[0]
                if _is_third_party(top, stdlib_names, local_names):
                    found.add(top)

    return sorted(found)


def _is_third_party(
    name: str,
    stdlib_names: frozenset[str],
    local_names: set[str],
) -> bool:
    """Return True when name is a third-party top-level import."""
    if not name:
        return False
    if name.startswith("_"):
        return False
    if name in stdlib_names:
        return False
    if name in local_names:
        return False
    return True


# ---------------------------------------------------------------------------
# Core lint runner
# ---------------------------------------------------------------------------


def lint_import_completeness(
    team_dir: Path,
    repo_root: Path,
    *,
    verbose: bool = False,
) -> list[ImportViolation]:
    """Scan the declared directories for uncovered third-party imports.

    Args:
        team_dir:  Absolute path to the team/ directory.
        repo_root: Absolute path to the repository root (contains requirements files).
        verbose:   When True, print each file being checked.

    Returns:
        Sorted list of ImportViolation tuples (source_file, module_name).
        Empty list means the lint is green.
    """
    stdlib_names: frozenset[str] = frozenset(sys.stdlib_module_names)
    local_names = discover_local_names(team_dir)

    # Build the set of covered import names from the requirements union.
    req_packages = build_requirements_union(repo_root)
    covered_imports = _packages_to_import_names(req_packages)

    if verbose:
        print(f"lint_python_import_completeness: declared packages: {sorted(req_packages)}")
        print(f"lint_python_import_completeness: covered imports: {sorted(covered_imports)}")
        print(f"lint_python_import_completeness: local names (sample): " f"{sorted(local_names)[:10]} ...")

    violations: list[ImportViolation] = []

    for subdir in _SCAN_SUBDIRS:
        scan_dir = team_dir / subdir
        if not scan_dir.is_dir():
            if verbose:
                print(f"lint_python_import_completeness: directory not found, skipping: {scan_dir}")
            continue

        for py_file in sorted(scan_dir.rglob("*.py")):
            # Skip files under excluded directories (e.g. fixtures/, __pycache__).
            # Check only the parts RELATIVE TO scan_dir, not the full absolute path,
            # so that running the lint against a fixture tree that itself lives
            # under a 'fixtures/' directory does not accidentally exclude its files.
            try:
                relative_parts = py_file.relative_to(scan_dir).parts
            except ValueError:
                relative_parts = py_file.parts
            if any(part in _EXCLUDED_DIR_NAMES for part in relative_parts):
                if verbose:
                    print(f"lint_python_import_completeness: [excluded] {py_file}")
                continue

            if verbose:
                print(f"lint_python_import_completeness: checking {py_file}")

            third_party = extract_third_party_imports(
                py_file,
                stdlib_names=stdlib_names,
                local_names=local_names,
            )

            for mod_name in third_party:
                norm = _normalise_pkg_name(mod_name)
                if norm not in covered_imports and mod_name not in covered_imports:
                    violations.append(
                        ImportViolation(
                            source_file=py_file,
                            module_name=mod_name,
                        )
                    )

    # Sort violations for deterministic output: by module name, then by source file.
    violations.sort(key=lambda v: (v.module_name, str(v.source_file)))
    return violations


# ---------------------------------------------------------------------------
# Remedy block (docs/coding-standards.md "Gates prescribe, not just diagnose")
# ---------------------------------------------------------------------------


def _target_requirements_file(violations_for_module: list[ImportViolation], team_dir: Path) -> str:
    """Return the requirements file a missing module's declaration belongs in.

    ``requirements-test.txt`` when every source file importing this module
    lives under team/tests/ (a test-only dependency); ``requirements.txt``
    otherwise (covers the common case and any mix of production + test
    importers, since requirements-test.txt already includes requirements.txt
    via its ``-r`` directive — declaring in requirements.txt covers both).
    """
    for v in violations_for_module:
        try:
            rel_parts = v.source_file.relative_to(team_dir).parts
        except ValueError:
            rel_parts = v.source_file.parts
        if not rel_parts or rel_parts[0] != "tests":
            return "requirements.txt"
    return "requirements-test.txt"


def _build_causes(violations: list[ImportViolation]) -> list[str]:
    """Return one cause bullet per violation, naming the module and source file."""
    return [
        f"'{v.module_name}' imported in {v.source_file} is not declared in " "requirements.txt or requirements-test.txt"
        for v in violations
    ]


def _build_fix_commands(
    violations: list[ImportViolation],
    *,
    team_dir: Path,
    repo_root: Path,
    lint_script: Path,
) -> list[str]:
    """Return the numbered, verbatim-runnable fix commands for *violations*.

    One command per distinct missing module (not per module/file pair) —
    appends the import name itself, verbatim, as a declared package name to
    the requirements file its importer(s) belong in (see
    ``_target_requirements_file``). Because the lint's coverage check is
    purely textual/normalisation-based (it never verifies the literal
    installs under that name via pip), appending the import name as its own
    package name always clears this gate deterministically, regardless of
    whether the real PyPI package name happens to differ (the case
    ``_PACKAGE_TO_IMPORT_NAMES`` exists for).

    The final command re-runs this lint with the exact --team-dir/--repo-root
    used at detection time, proving the fix cleared the gate.
    """
    by_module: dict[str, list[ImportViolation]] = {}
    for v in violations:
        by_module.setdefault(v.module_name, []).append(v)

    commands: list[str] = []
    for module_name in sorted(by_module):
        target_file = _target_requirements_file(by_module[module_name], team_dir)
        commands.append(f'echo "{module_name}" >> "{repo_root / target_file}"')

    commands.append(f'python3 "{lint_script}" --team-dir "{team_dir}" --repo-root "{repo_root}"')
    return commands


def _format_remedy_block(
    violations: list[ImportViolation],
    *,
    team_dir: Path,
    repo_root: Path,
    lint_script: Path,
) -> str:
    """Assemble the full three-part remedy block required by
    docs/coding-standards.md ("Gates prescribe, not just diagnose"): cause(s)
    with concrete location, a numbered fix block of verbatim-runnable
    commands ending with the re-lint check, then the one-line rule the gate
    enforces.
    """
    causes = _build_causes(violations)
    commands = _build_fix_commands(violations, team_dir=team_dir, repo_root=repo_root, lint_script=lint_script)

    lines = [
        f"lint_python_import_completeness: {len(violations)} uncovered import(s)",
        "",
        "Cause(s):",
    ]
    for cause in causes:
        lines.append(f"  - {cause}")
    lines.append("")
    lines.append("To fix:")
    for i, command in enumerate(commands, start=1):
        lines.append(f"  {i}. {command}")
    lines.append("")
    lines.append(
        "Note: this appends the import name itself as the declared package "
        "name. If the real PyPI package name differs from the import name "
        "(the case _PACKAGE_TO_IMPORT_NAMES exists for), add a mapping there "
        "instead of, or in addition to, the literal above — e.g. for a "
        "package that installs as 'PyYAML' but imports as 'yaml': "
        '_PACKAGE_TO_IMPORT_NAMES["pyyaml"] = frozenset({"yaml"}).'
    )
    lines.append("")
    lines.append(
        "Rule: every third-party import in team/scripts/, "
        "team/pgai_agent_kanban/, and team/tests/ must be declared in "
        "requirements.txt or requirements-test.txt so a fresh environment "
        "installs every dependency the code actually imports."
    )
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="lint_python_import_completeness.py",
        description=(
            "Lint that every third-party Python import across team/scripts/, "
            "team/pgai_agent_kanban/, and team/tests/ is declared in "
            "requirements.txt, requirements-test.txt or "
            "requirements-codegraph-languages.txt.  Quality class: each "
            "uncovered import is a finding, and the lint exits 0 whatever it finds."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Exit codes:\n"
            "  0  Scan ran, whatever it found (uncovered imports are findings).\n"
            "  2  Usage error or directory not found.\n"
        ),
    )
    parser.add_argument(
        "--team-dir",
        metavar="PATH",
        default=None,
        help=(
            "Root of the team/ directory (default: parent of this script's "
            "directory, i.e. team/ when the script lives at team/scripts/)."
        ),
    )
    parser.add_argument(
        "--repo-root",
        metavar="PATH",
        default=None,
        help=(
            "Repository root that contains requirements.txt, "
            "requirements-test.txt and requirements-codegraph-languages.txt "
            "(default: two levels above team/)."
        ),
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
    return parser.parse_args(argv)


def _findings(violations: list[ImportViolation], *, team_dir: Path, repo_root: Path, lint_script: Path) -> list[dict]:
    """One quality finding per uncovered (module, file) pair, each with a
    runnable remedy: declare the module in the requirements file its
    importers belong in, then re-check."""
    by_module: dict[str, list[ImportViolation]] = {}
    for v in violations:
        by_module.setdefault(v.module_name, []).append(v)
    relint = f'python3 "{lint_script}" --team-dir "{team_dir}" --repo-root "{repo_root}"'
    findings = []
    for v in violations:
        target = repo_root / _target_requirements_file(by_module[v.module_name], team_dir)
        rel = display_path(v.source_file, repo_root)
        findings.append(
            quality_finding(
                _LINT_NAME,
                f"'{v.module_name}' imported in {rel} is not declared in " "requirements.txt or requirements-test.txt",
                f'echo "{v.module_name}" >> "{target}" && {relint}',
                file=rel,
                module=v.module_name,
            )
        )
    return findings


def main(argv: list[str] | None = None) -> int:
    """Run the import-completeness lint.

    Exit codes: 0 whatever was found (each uncovered import is a quality
    finding, printed and written to --findings-file); 2 usage error, or the
    team/ or repository root directory not found.
    """
    args = _parse_args(argv)

    # Resolve team_dir.
    if args.team_dir:
        team_dir = Path(args.team_dir).resolve()
    else:
        # Default: team/ is the parent of the directory containing this script.
        # This script lives at team/scripts/lint_python_import_completeness.py.
        team_dir = Path(__file__).resolve().parent.parent

    # Resolve repo_root.
    if args.repo_root:
        repo_root = Path(args.repo_root).resolve()
    else:
        # Default: two levels up from team/ (team/../).
        repo_root = team_dir.parent

    if not team_dir.is_dir():
        print(
            f"ERROR: team directory not found: {team_dir}\n" "Use --team-dir to specify the correct team/ root.",
            file=sys.stderr,
        )
        return 2

    if not repo_root.is_dir():
        print(
            f"ERROR: repository root not found: {repo_root}\n" "Use --repo-root to specify the repository root.",
            file=sys.stderr,
        )
        return 2

    print(
        f"lint_python_import_completeness: team dir: {team_dir}",
        flush=True,
    )
    print(
        f"lint_python_import_completeness: repo root: {repo_root}",
        flush=True,
    )

    violations = lint_import_completeness(team_dir, repo_root, verbose=args.verbose)
    lint_script = Path(__file__).resolve()
    findings = _findings(violations, team_dir=team_dir, repo_root=repo_root, lint_script=lint_script)
    write_findings_file(args.findings_file, findings, lint="lint_python_import_completeness")

    if violations:
        print(
            "\n"
            + _format_remedy_block(
                violations,
                team_dir=team_dir,
                repo_root=repo_root,
                lint_script=lint_script,
            ),
            flush=True,
        )
        # CENSUS-ANCHOR: python-import-completeness-01
        # CONVERT: an undeclared import is a packaging gap with zero
        # runtime-failure risk to this run -- recorded as findings; returns 0.
        emit_error_contract(
            "lint.python-import-completeness",
            f"{len(findings)} third-party import(s) under {team_dir} are not declared in "
            "requirements.txt or requirements-test.txt; each is listed above.",
            findings[0]["remedy"],
        )
        return 0

    print(
        "lint_python_import_completeness: ok — all third-party imports are covered.",
        flush=True,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
