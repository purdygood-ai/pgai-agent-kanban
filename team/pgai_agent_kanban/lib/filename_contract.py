"""
filename_contract.py — Single-source requirements filename patterns.

Both intake routing (ops/write.py) and discovery eligibility
(_disc_list_all_eligible_requirements in scripts/lib/discovery.sh) import
from this module.  The contract is:

  INTAKE_REQUIREMENTS_RE
      Accepts any requirements filename that intake routes to requirements/.
      Covers both semver-shaped filenames (v1.20.10-slug.md) and
      label-shaped filenames (v20260712-my-app-fieldtest.md).  The
      pattern is r'^v[0-9].*\\.md$'; the intake routing table
      (INTAKE_ROUTES, below) routes every matching name to requirements/.

  SEMVER_REQUIREMENTS_RE
      Accepts only dotted-semver-shaped filenames: vX.Y.Z-slug.md.
      Used by the discovery eligibility helper to confirm a file's name
      satisfies the semver project filename shape before admitting it
      to the semver processing path.

  is_intake_filename(name)
      Return True when ``name`` matches the intake requirements pattern.

  is_semver_filename(name)
      Return True when ``name`` matches the dotted-semver shape.

  filename_semantics_eligible(name, version_semantics)
      Return (eligible: bool, skip_reason: str | None).
      eligible=True  → the file should enter the eligibility pass for
                        the given version_semantics.
      eligible=False → skip; skip_reason names the reason for the
                        caller's log line.

  skip_log_line(name, reason)
      Format the standard skip log line consumed by discovery callers.
      Shape: "discovery: skipping {name}: {reason}"

  INTAKE_ROUTES
      The intake routing table: (pattern, project sub-directory) pairs,
      matched in order against a bare filename.

  requirements_target(name, section)
      The version a requirements file is planned as, from its file name and
      the value of its ``## Target Version`` section: the section's dotted
      version, else the name's (absent, empty, the template placeholder or
      any other non-version value), the next free patch only for the
      literal ``auto`` / ``next-patch``, and a mismatch when the section
      names a dotted version other than the name's.

  Command line (bash callers, through pp_run_ops):
      python3 -m pgai_agent_kanban.lib.filename_contract target NAME SECTION
      prints requirements_target(NAME, SECTION) as lines: the kind, the
      chosen version, the file name's version, and -- for a mismatch only --
      target_mismatch_message's reason. Exit 0; a wrong argument list prints
      the usage on stderr and exits 2; ``--help`` prints this text.

  intake_destination(name)
      The one intake filename check.  Returns the project sub-directory a
      bare intake filename routes to, or raises IntakeFilenameRefused when
      the name is not a bare file name (path separator, ``..``, absolute,
      encoded separator, NUL) or matches no routing prefix.  Both the REST
      intake route (``POST /operations/intake``) and the CLI path
      (``intake.sh`` -> ``ops.write.deposit_intake``) import it, so the two
      refuse exactly the same names.

Structural guarantee: the filename pattern literals appear in exactly one
place — this module.  Both consumers import; neither duplicates a local
definition.
"""

from __future__ import annotations

import dataclasses
import pathlib
import re
import sys

# Run by file path, this module has no parent package and only its own
# directory is on sys.path; put this file's own package root -- the directory
# holding the pgai_agent_kanban/ it sits in -- first so the package imports
# below resolve from the same tree. Imported as a package member, sys.path
# is left untouched.
if not __package__:
    _OWN_PACKAGE_ROOT = str(pathlib.Path(__file__).resolve().parents[2])
    if _OWN_PACKAGE_ROOT not in sys.path:
        sys.path.insert(0, _OWN_PACKAGE_ROOT)

# The path-confinement check has one owner (docs/coding-standards.md,
# directive 13); the intake filename check below reuses it rather than
# carrying a second copy.  api.validation imports nothing beyond the
# standard library, so this adds no web-framework dependency here.
from pgai_agent_kanban.api.validation import has_traversal  # noqa: E402
from pgai_agent_kanban.lib import semver  # noqa: E402

# ---------------------------------------------------------------------------
# Intake requirements filename pattern (the looser rule).
#
# Matches: v20260712-my-app-fieldtest.md, v1.20.10-slug.md, v0.0.1-foo.md
# Does NOT match: BUG-*, PRIORITY-*, plain README.md, etc.
#
# This is the authoritative intake routing pattern.  intake.sh routes
# requirements files on this rule; any file that passes intake's front
# door must be shaped like this.
# ---------------------------------------------------------------------------
INTAKE_REQUIREMENTS_RE: re.Pattern[str] = re.compile(r"^v[0-9].*\.md$")

# ---------------------------------------------------------------------------
# Semver requirements filename pattern (the stricter rule).
#
# Matches: v1.20.10-slug.md, v0.0.1-foo-bar.md
# Does NOT match: v20260712-my-app-fieldtest.md (no dots), v1.md (no slug)
#
# Used by discovery's semver path to assert the file has a dotted-version
# name before attempting to parse a semver Target Version from the header.
# The pattern requires the full dotted vX.Y.Z prefix plus a slug, so every
# name it admits carries a version the semver path can parse.
# ---------------------------------------------------------------------------
SEMVER_REQUIREMENTS_RE: re.Pattern[str] = re.compile(
    r"^v[0-9]+\.[0-9]+\.[0-9]+-.+\.md$",
    re.IGNORECASE,
)

# ---------------------------------------------------------------------------
# Intake routing table.
#
# Matched in order against a bare filename (case-sensitive):
#   BUG-*       -> bugs/
#   PRIORITY-*  -> priority/
#   v[0-9]*.md  -> requirements/   (INTAKE_REQUIREMENTS_RE)
# ops/write.py's deposit_intake routes on this table; the operator API's
# intake route checks names against it before writing anything.
# ---------------------------------------------------------------------------
INTAKE_ROUTES: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"^BUG-"), "bugs"),
    (re.compile(r"^PRIORITY-"), "priority"),
    (INTAKE_REQUIREMENTS_RE, "requirements"),
)

#: Machine key: the intake filename is a path, not a bare file name.
INTAKE_FILENAME_NOT_BARE = "intake.filename_not_bare"

#: Machine key: the intake filename is bare but matches no routing prefix.
INTAKE_FILENAME_UNROUTABLE = "intake.filename_unroutable"


class IntakeFilenameRefused(ValueError):
    """Raised by ``intake_destination`` for a name intake must not accept.

    Attributes:
        error:   Stable machine key -- ``INTAKE_FILENAME_NOT_BARE`` or
                 ``INTAKE_FILENAME_UNROUTABLE``.
        message: Plain-language reason.  For ``INTAKE_FILENAME_NOT_BARE``
                 the message never repeats the refused value, so a caller
                 can return it without echoing a caller-supplied path.

    Each caller supplies its own runnable remedy: the right next command
    differs between the REST route (a corrected request) and the CLI
    (a renamed staged file).
    """

    def __init__(self, error: str, message: str) -> None:
        super().__init__(message)
        self.error = error
        self.message = message


# ---------------------------------------------------------------------------
# Skip reason constants — named strings so callers and tests can use the
# same literals without repeating them.
# ---------------------------------------------------------------------------

#: Emitted when a file passes intake routing but fails the semver filename
#: shape on a semver project.  This must be a named (non-silent) skip so the
#: reason surfaces in the discovery log instead of the file silently
#: disappearing from processing.
SKIP_REASON_SEMVER_SHAPE_REQUIRED = "semver-shape-required"


# ---------------------------------------------------------------------------
# Helper functions
# ---------------------------------------------------------------------------


def is_intake_filename(name: str) -> bool:
    """Return True when *name* matches the intake requirements filename pattern.

    Args:
        name: Bare filename (not a full path).

    Returns:
        True when the filename is acceptable to intake as a requirements file.
    """
    return bool(INTAKE_REQUIREMENTS_RE.match(name))


def is_semver_filename(name: str) -> bool:
    """Return True when *name* has the dotted-semver shape vX.Y.Z-slug.md.

    Args:
        name: Bare filename (not a full path).

    Returns:
        True when the filename satisfies the semver project filename contract.
    """
    return bool(SEMVER_REQUIREMENTS_RE.match(name))


def filename_semantics_eligible(
    name: str,
    version_semantics: str,
) -> tuple[bool, str | None]:
    """Check whether *name* is eligible for the given *version_semantics*.

    The check is applied AFTER common prefix filtering (i.e. the file has
    already passed the common ``BUNDLE_RE``/BUG-/PRIORITY- gate for
    non-requirements entries; for requirements entries this is the first
    gate).

    Rules:
      - ``semver``: file must match SEMVER_REQUIREMENTS_RE.  If not,
        eligible=False and skip_reason=SKIP_REASON_SEMVER_SHAPE_REQUIRED.
      - ``label`` / ``none`` / any other value: any file that passes
        INTAKE_REQUIREMENTS_RE is eligible (no shape restriction).

    Args:
        name:               Bare filename (not a full path).
        version_semantics:  The project's declared version semantics
                            (``"semver"``, ``"label"``, ``"none"``, etc.).

    Returns:
        A ``(eligible, skip_reason)`` tuple.  When ``eligible`` is True,
        ``skip_reason`` is None.  When ``eligible`` is False, ``skip_reason``
        is a non-empty string suitable for embedding in a skip log line.
    """
    semantics = version_semantics.strip().lower()
    if semantics == "semver":
        if not is_semver_filename(name):
            return False, SKIP_REASON_SEMVER_SHAPE_REQUIRED
    # label / none / anything else: accept any intake-shaped filename
    return True, None


def skip_log_line(name: str, reason: str) -> str:
    """Format the canonical discovery skip log line.

    Shape matches the discovery logging contract:
        ``discovery: skipping {name}: {reason}``

    Args:
        name:   Bare filename or path-relative name of the skipped file.
        reason: Terse reason code or phrase (e.g.
                ``SKIP_REASON_SEMVER_SHAPE_REQUIRED``).

    Returns:
        The formatted log line (without trailing newline).
    """
    return f"discovery: skipping {name}: {reason}"


def intake_destination(name: str) -> str:
    """Return the project sub-directory a bare intake filename routes to.

    The one intake filename check, shared by the REST intake route and the
    CLI path (``deposit_intake``) so both accept and refuse the same names.
    It inspects the string only -- it never touches the filesystem -- so a
    caller runs it before creating, writing or naming any path.

    A name is accepted only when it is a bare file name (``has_traversal``
    finds no ``..``, no ``/`` or ``\\`` -- which also rules out every
    absolute path -- no URL-encoded separator or dot, and no NUL) AND it
    matches one of ``INTAKE_ROUTES`` (``BUG-*``, ``PRIORITY-*``,
    ``v[0-9]*.md``).

    Args:
        name: The intake filename exactly as supplied.

    Returns:
        ``"bugs"``, ``"priority"`` or ``"requirements"``.

    Raises:
        IntakeFilenameRefused: ``error`` is ``INTAKE_FILENAME_NOT_BARE`` when
            the name is a path, checked first; ``INTAKE_FILENAME_UNROUTABLE``
            when a bare name matches no routing prefix.
    """
    if has_traversal(name):
        raise IntakeFilenameRefused(
            INTAKE_FILENAME_NOT_BARE,
            "the intake filename must be a bare file name such as "
            "BUG-0001-example.md: no path separator ('/' or '\\'), no '..', "
            "no absolute path, and no URL-encoded separator or NUL byte.",
        )
    for pattern, subdir in INTAKE_ROUTES:
        if pattern.match(name):
            return subdir
    raise IntakeFilenameRefused(
        INTAKE_FILENAME_UNROUTABLE,
        f"cannot route '{name}': filename does not match " "BUG-*, PRIORITY-*, or vX.Y.Z-* intake patterns",
    )


# ---------------------------------------------------------------------------
# A requirements file's target version: its file name and its
# ``## Target Version`` section, read together.
# ---------------------------------------------------------------------------

#: The ``## Target Version`` values that ask for the next free patch slot.
NEXT_PATCH_TARGETS: frozenset[str] = frozenset({"auto", "next-patch"})

#: Machine key: a requirements file's ``## Target Version`` names a version
#: other than the one its file name carries.
TARGET_VERSION_MISMATCH = "requirements.target_version_mismatch"

#: ``RequirementsTarget.kind`` values.
TARGET_EXPLICIT = "explicit"
TARGET_FROM_NAME = "from-name"
TARGET_NEXT_PATCH = "next-patch"
TARGET_MISMATCH = "mismatch"

_DOTTED_TARGET_RE = re.compile(r"^v?[0-9]+\.[0-9]+\.[0-9]+$", re.IGNORECASE)


@dataclasses.dataclass(frozen=True)
class RequirementsTarget:
    """What ``requirements_target`` decided for one requirements file.

    Attributes:
        kind:         ``TARGET_EXPLICIT`` (the section names the version),
                      ``TARGET_FROM_NAME`` (the section names none; the file
                      name's version is the target), ``TARGET_NEXT_PATCH``
                      (``auto`` / ``next-patch``, or no version anywhere) or
                      ``TARGET_MISMATCH`` (the section and the name disagree).
        version:      The chosen ``vX.Y.Z`` -- the section's for explicit and
                      mismatch, the name's for from-name; ``""`` for next-patch.
        name_version: The ``vX.Y.Z`` the file name starts with, ``""`` when
                      it carries none.
    """

    kind: str
    version: str
    name_version: str


def name_version(name: str) -> str:
    """Return the ``vX.Y.Z`` a ``vX.Y.Z-<slug>.md`` name starts with, or ``""``.

    Only a name of the semver requirements shape (``SEMVER_REQUIREMENTS_RE``)
    carries a version; the result is always lower-case ``v``-prefixed.
    """
    if not SEMVER_REQUIREMENTS_RE.match(name):
        return ""
    major, minor, patch = semver.parse(name.split("-", 1)[0])
    return f"v{major}.{minor}.{patch}"


def requirements_target(name: str, section: str) -> RequirementsTarget:
    """Decide the version requirements file *name* is planned as.

    *section* is the value of the file's ``## Target Version`` section (its
    first token is read, case-insensitively; ``""`` when the section is
    absent or empty).

    - ``auto`` / ``next-patch``: the next free patch slot (``TARGET_NEXT_PATCH``).
    - A dotted version (``v`` optional): that version (``TARGET_EXPLICIT``),
      unless the name carries a different one (``TARGET_MISMATCH``).
    - Anything else -- absent, empty, the template's ``vX.Y.Z`` placeholder:
      the name's version (``TARGET_FROM_NAME``); a name that carries none
      (a ``BUG-``/``PRIORITY-`` bundle, say) gets the next free patch slot.

    Versions are compared with ``lib.semver``, never as text.
    """
    tokens = section.split()
    value = tokens[0].lower() if tokens else ""
    from_name = name_version(name)
    if value in NEXT_PATCH_TARGETS:
        return RequirementsTarget(TARGET_NEXT_PATCH, "", from_name)
    if _DOTTED_TARGET_RE.match(value):
        major, minor, patch = semver.parse(value)
        version = f"v{major}.{minor}.{patch}"
        if from_name and not semver.eq(version, from_name):
            return RequirementsTarget(TARGET_MISMATCH, version, from_name)
        return RequirementsTarget(TARGET_EXPLICIT, version, from_name)
    if from_name:
        return RequirementsTarget(TARGET_FROM_NAME, from_name, from_name)
    return RequirementsTarget(TARGET_NEXT_PATCH, "", "")


def target_mismatch_message(name: str, target: RequirementsTarget) -> str:
    """The reason half of a ``TARGET_VERSION_MISMATCH`` refusal of file *name*, naming both versions.

    The caller names the file ahead of it (``refusing <name>: <reason>``).
    """
    return (
        f"it asks for two versions: its ## Target Version is {target.version} "
        f"but its file name carries {target.name_version}. The version in the file name is the "
        f"target version; set ## Target Version to {target.name_version} (or leave it empty, or "
        f"write auto for the next patch), or rename the file to {renamed_for_target(name, target)}"
    )


def renamed_for_target(name: str, target: RequirementsTarget) -> str:
    """*name* with its leading version replaced by the section's (``v0.4.0-x.md`` for ``v0.3.0-x.md``)."""
    return f"{target.version}-{name.split('-', 1)[1]}"


_USAGE = "usage: python3 -m pgai_agent_kanban.lib.filename_contract target NAME SECTION"


def main(argv: list | None = None) -> int:
    """Command-line entry point; see the module docstring."""
    args = list(sys.argv[1:] if argv is None else argv)
    if args and args[0] in ("-h", "--help"):
        print(__doc__.strip())
        return 0
    if len(args) != 3 or args[0] != "target":
        print(_USAGE, file=sys.stderr)
        return 2
    name, section = args[1], args[2]
    target = requirements_target(name, section)
    print(target.kind)
    print(target.version)
    print(target.name_version)
    if target.kind == TARGET_MISMATCH:
        print(target_mismatch_message(name, target))
    return 0


if __name__ == "__main__":
    sys.exit(main())
