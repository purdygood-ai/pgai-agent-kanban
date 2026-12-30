#!/usr/bin/env python3
"""
bundle_family.py — Compute an RC's bundle-family identity and retry-attempt
number from the sorted set of items ("cargo") its requirements bundle
carries.

Computes `attempt: N` in release-state/<version>.json, carried across
cancel -> rebundle by BUNDLE FAMILY (keyed on the sorted cargo set -- the
same bugs rebundling under a new patch number is attempt N+1, not a fresh
attempt 1; a different cargo set starts a fresh family at attempt 1).

Family identity is the sorted, de-duplicated set of bundled-item basenames
(e.g. "BUG-0042-foo.md") read from a requirements bundle's
`## Bundled Items` section -- the same section and backtick-paren path
convention CM.md documents for the bundled-item promotion in
scripts/cm/release.sh Step 16b and the release-notes generator (team/scripts/cm/
release.sh). Two bundles carrying the identical cargo set (same bugs, any
order, any patch number) produce the identical family_key.

An operator-authored requirements file is its own family: its key comes
from its own file name, less the leading version discovery may rewrite, so a
second RC from the same file is attempt 2 and the retry ceiling stops it as
it stops a bundle. Such a file has no `## Bundled Items` section, or has one
only for the ride-along bugs the PM listed in it (a line ending in the
ride-along marker, lib/bundle_items.lists_ride_along); its cargo list names
those bugs and is empty otherwise, but its key never depends on them. Only a
version with no requirements file located at all has no family to track and
is always attempt 1.

Usage (CLI):
    python3 bundle_family.py compute <requirements_dir> <version> <state_dir>
        Prints the compute_bundle_family() result as JSON to stdout.
    python3 bundle_family.py --help
        Prints the usage line and exits 0.

Usage (import):
    from pgai_agent_kanban.cm.bundle_family import compute_bundle_family
    record = compute_bundle_family(requirements_dir, "v2.0.1", state_dir)
    # record == {"family_key": ..., "attempt": N, "cargo": [...],
    #            "bundle_file": ..., "history": [...]}
"""

from __future__ import annotations

import glob
import hashlib
import json
import os
import pathlib
import re
import sys

# Run by file path (``python3 .../bundle_family.py``, as cm/open-rc.sh does)
# or loaded from a file outside its package, this module has no parent
# package and the interpreter puts only its own directory on sys.path, so the
# package import below would not resolve. Put this file's own package root --
# the directory holding the pgai_agent_kanban/ this file sits in -- at the
# front of sys.path so the import resolves from the same tree, never another.
# Imported as a package member, sys.path is left untouched.
if not __package__:
    _OWN_PACKAGE_ROOT = str(pathlib.Path(__file__).resolve().parents[2])
    if _OWN_PACKAGE_ROOT not in sys.path:
        sys.path.insert(0, _OWN_PACKAGE_ROOT)

from pgai_agent_kanban.lib.bundle_items import is_superseded_name, lists_ride_along  # noqa: E402
from pgai_agent_kanban.lib.timeutil import try_parse_iso  # noqa: E402
from pgai_agent_kanban.task_status import read_section  # noqa: E402

# The "## Bundled Items" section CM.md documents, read the way
# lib/bundle_items.parse_bundled_item_paths reads it (a "###" line ends the
# list), and the backtick-paren absolute-path convention of its item lines.
_BUNDLED_ITEMS_HEADING = "Bundled Items"
_ITEM_PATH_RE = re.compile(r"\(`([^`]+)`\)")

# The leading "vX.Y.Z-" of a requirements file name, which discovery rewrites
# when it re-targets the file to another version.
_LEADING_VERSION_RE = re.compile(r"^v?[0-9]+\.[0-9]+\.[0-9]+-", re.IGNORECASE)


def find_bundle_file(requirements_dir: str, version: str) -> str | None:
    """Locate the requirements bundle file for *version*.

    Mirrors the glob convention CM.md documents ("The RC's bundle file...
    located by glob: <active-rc>-*bundle*.md") and that cm/release.sh's
    Step 16b and release-notes generation already use: "<version>-*.md"
    directly under requirements_dir, non-recursive. A file an unwind renamed
    ``.SUPERSEDED-on-cancel-`` is withdrawn and never matches. When more
    than one live file matches (should not normally happen), the
    lexically-first match is returned for determinism.

    Returns None when requirements_dir does not exist or no live file
    matches -- the caller treats this as "no bundle, no family to track".
    """
    if not requirements_dir or not os.path.isdir(requirements_dir):
        return None
    pattern = os.path.join(requirements_dir, f"{version}-*.md")
    matches = sorted(m for m in glob.glob(pattern) if not is_superseded_name(os.path.basename(m)))
    return matches[0] if matches else None


def parse_bundled_item_basenames(bundle_path: str) -> list:
    """Return the basenames of every item referenced in *bundle_path*'s
    `## Bundled Items` section, in file order (not sorted or de-duplicated).

    The section is read by ``task_status.read_section`` with
    ``end_at_subheading`` and ``closed_fences``, the reading lib/bundle_items
    uses, so a sample of the section inside a closed code block is skipped.
    A byte that is not UTF-8 reads as U+FFFD. Returns an empty list when the
    file is missing, unreadable, or carries no `## Bundled Items` section --
    an operator-authored requirements file carries no cargo beyond the
    ride-along bugs listed in it.
    """
    try:
        with open(bundle_path, encoding="utf-8", errors="replace") as handle:
            text = handle.read()
    except OSError:
        return []

    body = read_section(text, _BUNDLED_ITEMS_HEADING, end_at_subheading=True, closed_fences=True) or ""
    basenames: list = []
    for line in body.splitlines():
        match = _ITEM_PATH_RE.search(line)
        if match:
            basenames.append(os.path.basename(match.group(1).strip()))
    return basenames


def is_generated_bundle(requirements_path: str) -> bool:
    """Whether *requirements_path* is a generated bundle, not an operator's file.

    A generated bundle (discovery's bug or priority bundle) always has a
    `## Bundled Items` section, and none of its lines ends in the ride-along
    marker. An operator-authored requirements file has no such section, or
    has one listing the ride-along bugs the PM added to it
    (lib/bundle_items.lists_ride_along), and is not a bundle. False when the
    file is missing or unreadable; a byte that is not UTF-8 reads as U+FFFD,
    and a section sample inside a closed code block is not the section.
    """
    try:
        with open(requirements_path, encoding="utf-8", errors="replace") as handle:
            text = handle.read()
    except OSError:
        return False
    if read_section(text, _BUNDLED_ITEMS_HEADING, end_at_subheading=True, closed_fences=True) is None:
        return False
    return not lists_ride_along(text)


def requirements_family_name(requirements_path: str) -> str:
    """The name an operator-authored requirements file is tracked under.

    Its basename without the leading ``vX.Y.Z-`` (``v1.0.1-add-widget.md``
    -> ``add-widget.md``): discovery renames such a file when it re-targets
    it to another version, and the retries of the same file still count.
    A name with no leading version is returned whole.
    """
    return _LEADING_VERSION_RE.sub("", os.path.basename(requirements_path), count=1)


def compute_family_key(basenames: list) -> str | None:
    """Compute a deterministic family key from a cargo set.

    The key is "family-" + the first 16 hex characters of the sha256 digest
    of the sorted, de-duplicated basenames joined by newlines -- item order
    and duplicates in the source list never affect the key, only the SET of
    bugs bundled does. Returns None for an empty set: there is no family to
    track. compute_bundle_family passes an operator-authored requirements
    file's own name (requirements_family_name) here, so such a file has a
    key of its own.
    """
    cargo = sorted(set(basenames))
    if not cargo:
        return None
    digest = hashlib.sha256("\n".join(cargo).encode("utf-8")).hexdigest()
    return f"family-{digest[:16]}"


def _iter_state_records(state_dir: str, exclude_path: str | None = None):
    """Yield (path, record) for every readable JSON file directly under
    state_dir and state_dir/history, skipping exclude_path.

    exclude_path is normally the JSON path for the version currently being
    opened, so a record never counts as its own prior attempt (relevant on
    recovery re-runs where the active slot may already hold a stale
    in_progress record for the same version).
    """
    if not state_dir or not os.path.isdir(state_dir):
        return
    exclude_norm = os.path.normpath(exclude_path) if exclude_path else None
    for directory in (state_dir, os.path.join(state_dir, "history")):
        if not os.path.isdir(directory):
            continue
        for name in sorted(os.listdir(directory)):
            if not name.endswith(".json"):
                continue
            path = os.path.join(directory, name)
            if exclude_norm and os.path.normpath(path) == exclude_norm:
                continue
            try:
                record = json.loads(open(path, encoding="utf-8").read())
            except (OSError, json.JSONDecodeError):
                continue
            if isinstance(record, dict):
                yield path, record


def _closed_at(record: dict):
    """*record*'s ``closed_at`` as an aware datetime, or None when absent or unparseable."""
    value = record.get("closed_at")
    return try_parse_iso(value) if isinstance(value, str) and value.strip() else None


def counted_cancellations(history: list) -> list:
    """The cancelled records of one family that still count toward its attempt number.

    A shipped release ends the count: when the family has a ``shipped``
    record carrying a ``closed_at``, only the ``cancelled`` records closed
    after the newest such ship count. With no shipped record, or none that
    carries a ``closed_at``, every ``cancelled`` record counts. Order is
    *history*'s own.
    """
    cancelled = [record for record in history if record.get("outcome") == "cancelled"]
    ship_times = [
        moment for moment in (_closed_at(r) for r in history if r.get("outcome") == "shipped") if moment is not None
    ]
    if not ship_times:
        return cancelled
    last_ship = max(ship_times)
    return [record for record in cancelled if (moment := _closed_at(record)) is not None and moment > last_ship]


def compute_next_attempt(
    family_key: str | None,
    state_dir: str,
    *,
    exclude_path: str | None = None,
):
    """Compute the next attempt number and prior-attempt history for a family.

    Scans every JSON record directly under state_dir (active per-RC slots)
    and state_dir/history (archived cancellations, written by
    write_rc_state.archive_cancelled) for records whose 'family_key' matches
    *family_key*. Only records with outcome == 'cancelled' advance the
    attempt count -- "the same bugs rebundling under a new patch number"
    means a prior attempt was CANCELLED and this cargo set came back; a
    'shipped' record closes that family's story rather than continuing it:
    it does not bump the count, and the cancellations closed before the
    family's newest ship no longer count (counted_cancellations), so the
    next RC after a ship is attempt 1 again.

    Returns (next_attempt, history):
      - next_attempt is 1 when family_key is None (no requirements file
        located for the version) or when no counted cancelled record
        exists (first attempt for this family, or first since a ship).
      - history is the list of every matching record (any outcome, counted
        or not), sorted by 'attempt' ascending, for narrating the retry
        history (e.g. "attempt 3/3; prior attempts cancelled for: v2.0.0,
        v2.0.1").
    """
    if not family_key:
        return 1, []

    matches = []
    for _path, record in _iter_state_records(state_dir, exclude_path=exclude_path):
        if record.get("family_key") == family_key:
            matches.append(record)

    cancelled_attempts = [
        int(record["attempt"])
        for record in counted_cancellations(matches)
        if isinstance(record.get("attempt"), int)
    ]
    next_attempt = (max(cancelled_attempts) + 1) if cancelled_attempts else 1

    history = sorted(matches, key=lambda record: record.get("attempt", 0))
    return next_attempt, history


def compute_bundle_family(requirements_dir: str, version: str, state_dir: str) -> dict:
    """Compute the complete family record for opening *version*.

    Locates the bundle file for *version*, derives its cargo set and family
    key, and looks up the next attempt number against prior records in
    *state_dir*. This is the one call open-rc.sh needs to make; the result
    feeds directly into write_rc_state.write_open_with_attempt.

    An operator-authored requirements file -- no `## Bundled Items` section,
    or one that lists ride-along bugs (is_generated_bundle) -- takes its
    family key from its own basename, less its leading version; its cargo
    list still names its ride-along bugs, which the cancel drill resets. A
    generated bundle keys on its cargo set, and no file at all gives no key.

    Returns a dict:
        {
          "family_key": str | None,
          "attempt": int,
          "cargo": list[str],       # sorted, de-duplicated bundled basenames
          "bundle_file": str | None,
          "history": list[dict],
        }
    """
    bundle_file = find_bundle_file(requirements_dir, version)
    basenames = parse_bundled_item_basenames(bundle_file) if bundle_file else []
    if bundle_file and not is_generated_bundle(bundle_file):
        family_key = compute_family_key([requirements_family_name(bundle_file)])
    else:
        family_key = compute_family_key(basenames)
    exclude_path = os.path.join(state_dir, f"{version}.json") if state_dir else None
    attempt, history = compute_next_attempt(family_key, state_dir, exclude_path=exclude_path)
    return {
        "family_key": family_key,
        "attempt": attempt,
        "cargo": sorted(set(basenames)),
        "bundle_file": bundle_file,
        "history": history,
    }


def main() -> None:
    """CLI entry point: dispatch the 'compute' subcommand.

    Usage: bundle_family.py compute <requirements_dir> <version> <state_dir>
    Prints compute_bundle_family()'s result as JSON to stdout. ``-h`` or
    ``--help`` prints the usage on stdout and exits 0; any other argument
    list prints it on stderr and exits 2.
    """
    if len(sys.argv) == 2 and sys.argv[1] in ("-h", "--help"):
        print("Usage: bundle_family.py compute <requirements_dir> <version> <state_dir>")
        sys.exit(0)
    if len(sys.argv) != 5 or sys.argv[1] != "compute":
        print(
            "Usage: bundle_family.py compute <requirements_dir> <version> <state_dir>",
            file=sys.stderr,
        )
        sys.exit(2)
    _, _, requirements_dir, version, state_dir = sys.argv
    result = compute_bundle_family(requirements_dir, version, state_dir)
    sys.stdout.write(json.dumps(result, indent=2, sort_keys=True) + "\n")


if __name__ == "__main__":
    main()
