#!/usr/bin/env python3
"""
integration_level.py — a project's integration test level and the one rule for reading it.

A project's ``project.cfg [testing] integration_tests`` sets how much of the
integration suite its gated run includes:

    off       unit tests only; the integration suite is not run
    standard  the integration suite without the slow tier (the default)
    full      everything, slow tier included -- the level for the
              verification before a public release

:data:`LEVELS` and :data:`DEFAULT_LEVEL` are the single home of the accepted
set and the default. Every reader classifies a value here: the bash accessor
``pp_integration_tests`` in team/scripts/lib/project_paths.sh (through this
module's CLI) and any Python reader, so a value always reads the same way.

A value reads one of four ways, and never refuses:

- **absent** -- no key, a blank value, or no project.cfg at all: the default
  ``standard``, silently.
- **accepted** -- ``off``, ``standard`` or ``full``, matched after trimming
  blanks and one pair of matching surrounding quotes, case-insensitively.
- **invalid** -- any other value: ``standard``, with one warning line.
- **unreadable** -- a config file that exists but cannot be read:
  ``standard``, with one warning line.

The level is reported, never enforced: nothing that decides a release, a
merge, a ship or a dispatch reads it.

Public API:
    SECTION, KEY, LEVELS, DEFAULT_LEVEL
    IntegrationLevel                       -- one resolved level
    classify(raw, source="")               -> IntegrationLevel
    read_level(project_cfg)                -> IntegrationLevel
    read_project_level(project_root)       -> IntegrationLevel

CLI (used by the bash accessor through ``pp_run_ops``):
    python3 -m pgai_agent_kanban.lib.integration_level read PROJECT_ROOT
        Print the level for the project whose directory is PROJECT_ROOT
        (its project.cfg, else a legacy PROJECT.cfg) and exit 0. An invalid
        value or an unreadable file prints one warning line on stderr; the
        level printed is then ``standard``. A wrong argument list prints the
        usage line on stderr and exits 2.
    python3 -m pgai_agent_kanban.lib.integration_level --help
"""

from __future__ import annotations

import dataclasses
import pathlib
import sys

# Run by file path (``python3 .../integration_level.py``), this module has no
# parent package and the interpreter puts only its own directory on
# sys.path, so the package import below would not resolve. Put this file's
# own package root -- the directory holding the pgai_agent_kanban/ this file
# sits in -- at the front of sys.path so the import resolves from the same
# tree, never another. Imported as a package member, sys.path is untouched.
if not __package__:
    _OWN_PACKAGE_ROOT = str(pathlib.Path(__file__).resolve().parents[2])
    if _OWN_PACKAGE_ROOT not in sys.path:
        sys.path.insert(0, _OWN_PACKAGE_ROOT)

from pgai_agent_kanban.lib.project_cfg import project_cfg_file, read_cfg_key  # noqa: E402

__all__ = [
    "DEFAULT_LEVEL",
    "FORM_ACCEPTED",
    "FORM_DEFAULT",
    "FORM_INVALID",
    "FORM_UNREADABLE",
    "KEY",
    "LEVELS",
    "SECTION",
    "IntegrationLevel",
    "classify",
    "read_level",
    "read_project_level",
]

#: The project.cfg section and key the level lives in.
SECTION = "testing"
KEY = "integration_tests"

#: The accepted levels, cheapest first.
LEVELS: tuple[str, ...] = ("off", "standard", "full")

#: The level an absent, blank, invalid or unreadable value reads as.
DEFAULT_LEVEL = "standard"

#: How a value was read (:attr:`IntegrationLevel.form`).
FORM_ACCEPTED = "accepted"
FORM_DEFAULT = "default"
FORM_INVALID = "invalid"
FORM_UNREADABLE = "unreadable"

_QUOTES = "\"'"


@dataclasses.dataclass(frozen=True)
class IntegrationLevel:
    """One resolved integration test level.

    Attributes:
        level:  One of :data:`LEVELS`.
        form:   How it was read: ``accepted``, ``default`` (absent or blank),
                ``invalid`` or ``unreadable``.
        raw:    The value as written, blanks and quotes stripped; ``""`` when
                absent or unreadable.
        source: The config file read, or ``""`` when there was none.
    """

    level: str
    form: str
    raw: str = ""
    source: str = ""

    @property
    def display(self) -> str:
        """The level as a ``--show`` prints it: ``off``, ``standard``, ``full``,
        ``standard (default)``, ``standard (invalid value 'fast')`` or
        ``standard (unreadable file)``."""
        if self.form == FORM_DEFAULT:
            return f"{self.level} (default)"
        if self.form == FORM_INVALID:
            return f"{self.level} (invalid value '{self.raw}')"
        if self.form == FORM_UNREADABLE:
            return f"{self.level} (unreadable file)"
        return self.level

    @property
    def warning(self) -> str:
        """The one warning line for an invalid value or an unreadable file; ``""`` otherwise."""
        where = f"{self.source} " if self.source else ""
        if self.form == FORM_INVALID:
            return (
                f"integration test level: {where}[{SECTION}] {KEY} = '{self.raw}' is not one of "
                f"{', '.join(LEVELS)}; reading {self.level} -- write one of those, or delete the "
                f"line for the default {DEFAULT_LEVEL}"
            )
        if self.form == FORM_UNREADABLE:
            return (
                f"integration test level: cannot read {where.strip() or 'the project config'}; "
                f"reading {self.level} -- make the file readable to apply its [{SECTION}] {KEY}"
            )
        return ""


def classify(raw: str | None, source: str = "") -> IntegrationLevel:
    """Classify one ``integration_tests`` value by the rules in the module docstring.

    Args:
        raw:    The value as read; None or blank means absent.
        source: The file it was read from, named in the warning line.

    Returns:
        The resolved :class:`IntegrationLevel`; never raises for any value.
    """
    value = (raw or "").strip()
    if len(value) >= 2 and value[0] in _QUOTES and value[-1] == value[0]:
        value = value[1:-1].strip()  # one pair of matching surrounding quotes
    if not value:
        return IntegrationLevel(DEFAULT_LEVEL, FORM_DEFAULT, "", source)
    if value.lower() in LEVELS:
        return IntegrationLevel(value.lower(), FORM_ACCEPTED, value, source)
    return IntegrationLevel(DEFAULT_LEVEL, FORM_INVALID, value, source)


def read_level(project_cfg: pathlib.Path | None) -> IntegrationLevel:
    """Read the level from *project_cfg*; None (no config file) reads the default.

    The value is read by the ``_pp_read_cfg_key`` rules
    (:func:`pgai_agent_kanban.lib.project_cfg.read_cfg_key`), so a legacy
    sectionless PROJECT.cfg answers its bare ``integration_tests = ...`` line.
    """
    if project_cfg is None:
        return classify(None)
    project_cfg = pathlib.Path(project_cfg)
    # read_cfg_key reads an unreadable file as absent; tell the two apart first.
    try:
        with project_cfg.open("rb"):
            pass
    except OSError:
        return IntegrationLevel(DEFAULT_LEVEL, FORM_UNREADABLE, "", str(project_cfg))
    return classify(read_cfg_key(project_cfg, SECTION, KEY), source=str(project_cfg))


def read_project_level(project_root: pathlib.Path | str) -> IntegrationLevel:
    """Read the level for the project at *project_root* (project.cfg, else PROJECT.cfg).

    A folder that cannot be searched for its config file reads as an
    unreadable one: the default level, with one warning naming the folder.
    """
    try:
        project_cfg = project_cfg_file(pathlib.Path(project_root))
    except OSError:
        return IntegrationLevel(DEFAULT_LEVEL, FORM_UNREADABLE, "", str(project_root))
    return read_level(project_cfg)


_USAGE = "usage: python3 -m pgai_agent_kanban.lib.integration_level read PROJECT_ROOT"


def main(argv: list | None = None) -> int:
    """Command-line entry point; see the module docstring."""
    args = list(sys.argv[1:] if argv is None else argv)
    if args and args[0] in ("-h", "--help"):
        print(__doc__.strip())
        return 0
    if len(args) != 2 or args[0] != "read":
        print(_USAGE, file=sys.stderr)
        return 2
    resolved = read_project_level(args[1])
    if resolved.warning:
        print(resolved.warning, file=sys.stderr)
    print(resolved.level)
    return 0


if __name__ == "__main__":
    sys.exit(main())
