#!/usr/bin/env python3
"""
eligibility.py — which requirements files are eligible for PM pickup.

The discovery pipeline's Step 3 (team/scripts/lib/discovery_eligibility.sh,
``_disc_list_all_eligible_requirements``) prints this module's answer and
applies its own per-file idempotency gate to it.

Usage:
    python3 -m pgai_agent_kanban.discovery.eligibility \\
        DIR LAST_RELEASED [MAX_MINOR] [MAX_MAJOR] [MAX_PATCH] [VERSION_SEMANTICS]

DIR is the project's requirements/ directory and LAST_RELEASED the last
shipped version (``v`` prefix optional; empty reads as 0.0.0). MAX_MINOR,
MAX_MAJOR and MAX_PATCH are the version ceilings, honoured on the semver
path only, read by pgai_agent_kanban.lib.version_ceiling's rule: a
non-negative whole number is that ceiling, ``none`` is no ceiling, and an
omitted or empty argument is the documented default (max_minor 13,
max_major 0, max_patch 21). Any other value prints the one narrated
version-ceiling line on stderr and exits 2. VERSION_SEMANTICS is ``semver``
(the default) or ``label`` / ``none``.

Candidates are the ``*.md`` files directly in DIR, other than README.md,
whose name matches the intake requirements pattern or a BUG-/PRIORITY- item
name. A candidate that cannot be read prints a stderr skip line naming it
and is passed over; a DIR that cannot be listed still fails. A candidate
whose ``## Status`` is a closed state -- ``done``, ``wont-do`` or
``duplicate`` (lib.terminal_states, which reads the first word up to a
``,`` or ``;``; the retired ``superseded`` reads as ``wont-do``) -- is never
eligible, and every closed state but ``done`` prints a stderr skip line.

semver:
    A requirements name lib.filename_contract's filename_semantics_eligible
    refuses (one without a dotted vX.Y.Z prefix and a slug) is skipped with
    a stderr line; intake refuses to deposit the same names. A file's version is read from its name and its
    ``## Target Version`` together (lib.filename_contract's
    ``requirements_target``): a section of ``auto`` or ``next-patch`` prints
    as ``<path>:auto``; a section that is absent, empty or not written as a
    version (the template's ``vX.Y.Z`` placeholder) takes the version in
    the file name and prints as ``<path>:from-name:<version>``, for
    discovery to write into the section; a dotted section written in the
    ``vX.Y.Z`` form prints the bare path, and one written any other way
    (``0.2.0``, ``V0.2.0``) prints as ``<path>:normalize:<version>``, for
    discovery to write back in the ``v`` form. A file not yet handed to PM (``## Status`` other than
    ``running``) whose dotted section differs from its name's version, or
    whose section is written as a version without exactly three numbers
    (``v0.4``), prints as
    ``<path>:version-mismatch:<section version>:<name version>`` (the last
    part empty when the name carries no version) and is never queued; a
    handed-to-PM file reads such a short section as naming no version. A
    file whose version is at or below LAST_RELEASED is not printed; one not yet handed to PM also prints a stderr line
    naming the file, its version and LAST_RELEASED, since no pass will ever
    queue it (:func:`stale_skip_line`). Of the rest, those within every ceiling print first in
    ascending version order, then those above a ceiling as
    ``<path>:ceiling-blocked:<version>:<component>:<value>:<ceiling>:<limit>``
    (also ascending), then the ``:version-mismatch`` files, then the
    ``:auto`` files.
label / none:
    Every candidate prints in file-name order, except that one whose Target
    Version is ``auto``, ``next-patch`` or absent prints afterwards as
    ``<path>:auto-invalid``. No version parse, no ceiling.

Paths are absolute. Exit 0; a wrong argument count prints the usage on
stderr and exits 2, as does a malformed ceiling. ``--help`` prints this
text and exits 0.
"""

from __future__ import annotations

import pathlib
import re
import sys
from typing import TextIO
from collections.abc import Iterator

# Run by file path (``python3 .../eligibility.py``) or loaded from a file
# outside its package, this module has no parent package and the interpreter
# puts only its own directory on sys.path, so the package import below would
# not resolve. Put this file's own package root -- the directory holding the
# pgai_agent_kanban/ this file sits in -- at the front of sys.path so the
# import resolves from the same tree, never another. Imported as a package
# member, sys.path is left untouched.
if not __package__:
    _OWN_PACKAGE_ROOT = str(pathlib.Path(__file__).resolve().parents[2])
    if _OWN_PACKAGE_ROOT not in sys.path:
        sys.path.insert(0, _OWN_PACKAGE_ROOT)

from pgai_agent_kanban.lib.terminal_states import RUNNING_STATE, TERMINAL_STATES, canonical_state  # noqa: E402
from pgai_agent_kanban.lib.version_ceiling import (  # noqa: E402
    CEILING_DEFAULTS,
    CeilingValueError,
    parse_ceiling,
)
from pgai_agent_kanban.task_status import section_value  # noqa: E402
from pgai_agent_kanban.lib.filename_contract import (  # noqa: E402
    INTAKE_REQUIREMENTS_RE as _INTAKE_RE,
    TARGET_FROM_NAME,
    TARGET_MISMATCH,
    TARGET_NEXT_PATCH,
    filename_semantics_eligible,
    is_three_part_version,
    requirements_target,
    skip_log_line as _skip_log_line,
)

__all__ = ["list_eligible_requirements", "stale_skip_line"]

# Target Version values a label project cannot honour: each asks for a
# computed semver patch slot (absent or empty included).
AUTO_SENTINELS = {"auto", "next-patch", ""}

# Non-requirements intake items (BUG- and PRIORITY- prefixes).
_NON_REQ_BUNDLE_RE = re.compile(r"^(PRIORITY-[0-9]{4,}-.+|BUG-[0-9]{4,}-.+)\.md$", re.IGNORECASE)


def _version_triple(value: str) -> tuple | None:
    """``vX.Y.Z`` (missing parts read 0) as an int triple, or None."""
    parts = value.lstrip("v").split(".")
    while len(parts) < 3:
        parts.append("0")
    try:
        return tuple(int(p) for p in parts[:3])
    except ValueError:
        return None


def _is_terminal(text: str, name: str, err: TextIO) -> bool:
    """True for an item in a closed state (lib.terminal_states: done,
    wont-do or duplicate -- the retired "superseded" reads as wont-do); a
    closed item that is not done is narrated on *err*. The state is the
    first word of ``## Status`` as canonical_state reads it, so
    ``wont-do, superseded`` and ``**wont-do** (x)`` are closed."""
    tokens = section_value(text, "Status", closed_fences=True).split()
    if tokens:
        item_status = tokens[0].lower()
        canonical = canonical_state(item_status)
        if canonical in TERMINAL_STATES:
            if canonical != "done":
                print(f"discovery: skipping {name}: terminal state '{item_status}'", file=err)
            return True
    return False


def _candidates(req_dir: pathlib.Path, err: TextIO) -> Iterator[tuple]:
    """Yield ``(entry, text)`` for every file passing the common filters, in
    file-name order.

    Only the files directly in *req_dir* are listed, so a ``templates/`` or
    ``rejected/`` folder below it is never read, whatever the folders above
    it are called. A file that cannot be read is named on *err* and passed
    over; a *req_dir* that cannot be listed raises as before.
    """
    for entry in sorted(req_dir.iterdir()):
        if not entry.is_file() or not entry.name.endswith(".md"):
            continue
        if entry.name == "README.md":
            continue
        if not (_INTAKE_RE.match(entry.name) or _NON_REQ_BUNDLE_RE.match(entry.name)):
            continue
        try:
            text = entry.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            print(f"discovery: skipping {entry.name}: cannot be read ({exc.strerror or exc})", file=err)
            continue
        yield entry, text


def _handed_to_pm(text: str) -> bool:
    """True when the file's ``## Status`` is ``running``: discovery queued PM for it."""
    tokens = section_value(text, "Status", closed_fences=True).split()
    return bool(tokens) and canonical_state(tokens[0]) == RUNNING_STATE


def stale_skip_line(name: str, version: str, last_released: str) -> str:
    """The stderr line for requirements file *name*, held because *version* is at or below *last_released*."""
    return (
        f"discovery: skipping {name}: its version {version} is at or below the last release {last_released}, "
        "so no pass will queue it; file it again under a higher version"
    )


def _target_token(text: str) -> str:
    """The first token of the ``## Target Version`` value as written, or ``""``."""
    tokens = section_value(text, "Target Version", closed_fences=True).split()
    return tokens[0] if tokens else ""


def _target_value(text: str) -> str:
    """The first token of the ``## Target Version`` value, lowercased, or ``""``."""
    return _target_token(text).lower()


def list_eligible_requirements(
    req_dir: pathlib.Path,
    last_released: str,
    max_minor: int | None = CEILING_DEFAULTS["max_minor"],
    max_major: int | None = CEILING_DEFAULTS["max_major"],
    max_patch: int | None = CEILING_DEFAULTS["max_patch"],
    version_semantics: str = "semver",
    *,
    err: TextIO = sys.stderr,
) -> list[str]:
    """Return the output lines described in the module docstring.

    A ceiling left out takes its documented default; ``None`` means no
    ceiling on that component (the ``none`` spelling).
    """
    lines: list[str] = []
    if version_semantics == "semver":
        last_tuple = _version_triple(last_released.lstrip("v") or "0.0.0") or (0, 0, 0)
        eligible = []
        blocked = []
        mismatched = []
        auto = []
        for entry, text in _candidates(req_dir, err):
            if _INTAKE_RE.match(entry.name):
                # The one requirements-name rule, shared with intake's refusal.
                eligible_name, skip_reason = filename_semantics_eligible(entry.name, version_semantics)
                if not eligible_name:
                    print(_skip_log_line(entry.name, skip_reason or ""), file=err)
                    continue
            if _is_terminal(text, entry.name, err):
                continue
            target = requirements_target(entry.name, _target_value(text))
            if target.kind == TARGET_MISMATCH and not is_three_part_version(target.version) and _handed_to_pm(text):
                # A file PM already has is never refused mid-release: a section
                # written as a short version is read as naming none.
                target = requirements_target(entry.name, "")
            if target.kind == TARGET_NEXT_PATCH:
                auto.append(entry.resolve())
                continue
            # A file PM already has keeps the version discovery wrote into it
            # (an auto file's resolved patch may differ from its name).
            if target.kind == TARGET_MISMATCH and not _handed_to_pm(text):
                mismatched.append(f"{entry.resolve()}:version-mismatch:{target.version}:{target.name_version}")
                continue
            if target.kind == TARGET_FROM_NAME:
                write_back = f":from-name:{target.version}"
            elif _target_token(text) != target.version:
                # A dotted section not in the vX.Y.Z form every later reader
                # (pm-agent.sh, open-rc) expects: discovery writes it back.
                write_back = f":normalize:{target.version}"
            else:
                write_back = ""
            tv = _version_triple(target.version) or (0, 0, 0)
            if tv <= last_tuple:
                if not _handed_to_pm(text):
                    released = "v" + ".".join(str(part) for part in last_tuple)
                    print(stale_skip_line(entry.name, target.version, released), file=err)
                continue
            major, minor, patch = tv
            violation = None
            if max_major is not None and major > max_major:
                violation = ("major", major, "max_major", max_major)
            elif max_minor is not None and minor > max_minor:
                violation = ("minor", minor, "max_minor", max_minor)
            elif max_patch is not None and patch > max_patch:
                violation = ("patch", patch, "max_patch", max_patch)
            if violation is not None:
                comp, val, cname, cval = violation
                blocked.append((tv, entry.resolve(), f":ceiling-blocked:{target.version}:{comp}:{val}:{cname}:{cval}"))
            else:
                eligible.append((tv, entry.resolve(), write_back))
        eligible.sort()
        blocked.sort()
        lines.extend(str(path) + suffix for _tv, path, suffix in eligible)
        lines.extend(str(path) + suffix for _tv, path, suffix in blocked)
        lines.extend(mismatched)
        lines.extend(str(path) + ":auto" for path in auto)
        return lines

    label_eligible = []
    auto_invalid = []
    for entry, text in _candidates(req_dir, err):
        if _is_terminal(text, entry.name, err):
            continue
        if _target_value(text) in AUTO_SENTINELS:
            auto_invalid.append(entry.resolve())
            continue
        label_eligible.append(entry.resolve())
    lines.extend(str(path) for path in label_eligible)
    lines.extend(str(path) + ":auto-invalid" for path in auto_invalid)
    return lines


def _ceiling_arg(key: str, value: str) -> int | None:
    """One ceiling argument: a number, ``none`` (None) or empty (the default)."""
    return parse_ceiling(key, value).limit


def main(argv: list | None = None) -> int:
    """Command-line entry point; see the module docstring."""
    args = list(sys.argv[1:] if argv is None else argv)
    if args and args[0] in ("-h", "--help"):
        print(__doc__.strip())
        return 0
    if not 2 <= len(args) <= 6:
        print(
            "usage: python3 -m pgai_agent_kanban.discovery.eligibility "
            "DIR LAST_RELEASED [MAX_MINOR] [MAX_MAJOR] [MAX_PATCH] [VERSION_SEMANTICS]",
            file=sys.stderr,
        )
        return 2
    padded = args + [""] * (6 - len(args))
    try:
        ceilings = {
            key: _ceiling_arg(key, padded[index])
            for index, key in ((2, "max_minor"), (3, "max_major"), (4, "max_patch"))
        }
    except CeilingValueError as exc:
        print(f"discovery: {exc}", file=sys.stderr)
        return 2
    for line in list_eligible_requirements(
        pathlib.Path(padded[0]),
        padded[1],
        **ceilings,
        version_semantics=padded[5].strip().lower() if len(args) > 5 else "semver",
    ):
        print(line)
    return 0


if __name__ == "__main__":
    sys.exit(main())
