"""
section_reader_modules.py
=========================
Copy the section reader into a sandbox install root's package directory.

A sandbox that lays out only ``pgai_agent_kanban/cm/*.py`` under a throwaway
kanban root runs the CM field readers from there, as the CM scripts do on a
live install. ``cm/read_state_field.py`` reads every section through
``pgai_agent_kanban.task_status.read_section``, so such a sandbox also needs
``task_status.py`` and the modules it imports at load or when reading
(``lib/md_sections.py``, ``lib/atomic_write.py``, ``lib/error_contract.py``,
``lib/markdown_fence.py``). ``lib/semver.py`` comes too: the release's
release-state write (``cm/write_rc_state.py release-state
--raise-last-released``) compares versions through it. So do
``overwatch/ledger.py`` and the ``lib/dataclass_records.py`` it imports:
``cm/write_rc_state.py`` imports the ledger at load. A sandbox that copies
or links the whole package needs none of this.

This list is the one copy: the flow harnesses
(``scripts/harness/engine-behavior-baseline.sh`` and
``scripts/harness/helloworld-flow-check.sh``) seed their throwaway roots by
running this file, so a module added here reaches every sandbox at once.

Usage:

    from tests.fixtures.section_reader_modules import copy_section_reader_modules

    copy_section_reader_modules(root / "pgai_agent_kanban")

Usage (by file path, from bash):

    python3 team/tests/fixtures/section_reader_modules.py <root>/pgai_agent_kanban

No ``__init__.py`` is added: a sandbox package directory stays exactly as
regular or namespace as its own layout made it.
"""

from __future__ import annotations

import pathlib
import shutil
import sys

_PACKAGE_DIR = pathlib.Path(__file__).resolve().parents[2] / "pgai_agent_kanban"

# Package-relative paths of the section reader and the modules it imports,
# plus the version comparison and the outcome ledger (with its record helper)
# the release-state write imports.
SECTION_READER_MODULES = (
    "task_status.py",
    "lib/md_sections.py",
    "lib/atomic_write.py",
    "lib/error_contract.py",
    "lib/markdown_fence.py",
    "lib/semver.py",
    "overwatch/ledger.py",
    "lib/dataclass_records.py",
)


def copy_section_reader_modules(package_dir: pathlib.Path) -> None:
    """Copy :data:`SECTION_READER_MODULES` from this tree into *package_dir*.

    Args:
        package_dir: The sandbox's ``pgai_agent_kanban`` directory; created,
            with any ``lib/`` below it, when absent.
    """
    for rel in SECTION_READER_MODULES:
        dest = package_dir / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(_PACKAGE_DIR / rel, dest)


def main(argv: list[str] | None = None) -> int:
    """Copy the modules into the package directory named on the command line.

    Args:
        argv: ``[package_dir]``; defaults to ``sys.argv[1:]``.

    Returns:
        0 on success, 2 on a usage error, 1 when a module cannot be copied.
    """
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 1:
        sys.stderr.write("usage: section_reader_modules.py <sandbox-root>/pgai_agent_kanban\n")
        return 2
    try:
        copy_section_reader_modules(pathlib.Path(args[0]))
    except OSError as exc:
        sys.stderr.write(f"section_reader_modules.py: could not copy the section reader modules: {exc}\n")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
