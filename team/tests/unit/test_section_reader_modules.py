"""
test_section_reader_modules.py
==============================
Tests for ``tests/fixtures/section_reader_modules.py``, the one module list a
sandbox kanban root holding only ``pgai_agent_kanban/cm/*.py`` is seeded from.

Contract under test:
  - The list covers every package module outside ``cm/`` that the CM field
    reader (``cm/read_state_field.py``) and the release-state writer
    (``cm/write_rc_state.py``) import, at module level or inside a function,
    and every package module those modules import at module level. A new
    import in either CM module that the list misses fails here instead of in
    the flow harnesses' simulated release.
  - Run by file path, the fixture copies the list into the package directory
    it is given and refuses a wrong argument count with exit 2.
"""

from __future__ import annotations

import ast
import pathlib
import subprocess
import sys

from tests.fixtures.section_reader_modules import SECTION_READER_MODULES

_TEAM_DIR = pathlib.Path(__file__).resolve().parents[2]
_PACKAGE_DIR = _TEAM_DIR / "pgai_agent_kanban"
_FIXTURE = _TEAM_DIR / "tests" / "fixtures" / "section_reader_modules.py"

# The CM modules a cm/-only sandbox runs the release-state reads and writes
# through; every import they make, at any depth, must resolve in the sandbox.
_CM_ENTRY_MODULES = ("cm/read_state_field.py", "cm/write_rc_state.py")


def _package_imports(path: pathlib.Path, *, module_level_only: bool) -> set[str]:
    """Return package-relative ``.py`` paths of the package modules *path* imports.

    ``from pgai_agent_kanban.lib import semver`` and
    ``from pgai_agent_kanban.lib.semver import ge`` both name ``lib/semver.py``;
    a name that is not a module file (a function, a class) resolves to the
    module it is imported from.
    """
    tree = ast.parse(path.read_text(encoding="utf-8"))
    nodes = tree.body if module_level_only else list(ast.walk(tree))
    found: set[str] = set()
    for node in nodes:
        dotted: list[str] = []
        if isinstance(node, ast.Import):
            dotted = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            dotted = [f"{node.module}.{alias.name}" for alias in node.names]
            dotted.append(node.module)
        for name in dotted:
            parts = name.split(".")
            if parts[0] != "pgai_agent_kanban" or len(parts) < 2:
                continue
            rel = pathlib.Path(*parts[1:]).with_suffix(".py")
            if (_PACKAGE_DIR / rel).is_file():
                found.add(rel.as_posix())
    return found


def _required_modules() -> set[str]:
    """Every non-``cm/`` module the CM entry modules need, closed over module-level imports."""
    pending: set[str] = set()
    for entry in _CM_ENTRY_MODULES:
        pending |= _package_imports(_PACKAGE_DIR / entry, module_level_only=False)
    required: set[str] = set()
    while pending:
        rel = pending.pop()
        if rel.startswith("cm/") or rel in required:
            continue
        required.add(rel)
        pending |= _package_imports(_PACKAGE_DIR / rel, module_level_only=True)
    return required


def test_list_covers_every_module_the_cm_state_modules_import() -> None:
    missing = sorted(_required_modules() - set(SECTION_READER_MODULES))
    assert not missing, (
        f"SECTION_READER_MODULES in {_FIXTURE} misses {missing}; a sandbox holding only cm/ "
        "would fail to import them. Add each path to the tuple."
    )


def test_import_scan_sees_the_function_level_semver_import() -> None:
    imports = _package_imports(_PACKAGE_DIR / "cm/write_rc_state.py", module_level_only=False)
    assert "lib/semver.py" in imports


def test_run_by_path_copies_every_listed_module(tmp_path: pathlib.Path) -> None:
    package_dir = tmp_path / "pgai_agent_kanban"
    result = subprocess.run(
        [sys.executable, str(_FIXTURE), str(package_dir)],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    for rel in SECTION_READER_MODULES:
        assert (package_dir / rel).read_bytes() == (_PACKAGE_DIR / rel).read_bytes(), rel
    assert not (package_dir / "__init__.py").exists()


def test_run_by_path_refuses_a_missing_argument(tmp_path: pathlib.Path) -> None:
    result = subprocess.run(
        [sys.executable, str(_FIXTURE)],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
        cwd=tmp_path,
    )
    assert result.returncode == 2
    assert "usage:" in result.stderr
