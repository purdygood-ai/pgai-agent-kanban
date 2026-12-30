#!/usr/bin/env python3
"""
write_rc_state.py — Write or update a per-RC release-state JSON file.

Two record writers carry the core JSON shape:

  - write_open:   write a fresh JSON record when an RC opens
  - write_cancel: merge cancelled state into an existing JSON record (or
    create a minimal one if the file is absent)

The JSON payload shape is a contract — do NOT change key names, sort_keys,
indent, or trailing-newline handling without filing a separate task.

write_ship and write_cancel replace an existing per-RC JSON through the
shared atomic writer (pgai_agent_kanban.lib.atomic_write): a dashboard or API
reader sees the old complete record or the new one, never a partial file.

write_open_with_attempt is a sibling of write_open, adding the
retry-counter tracking keys (attempt, family_key, cargo) computed by
pgai_agent_kanban.cm.bundle_family. It does not replace write_open — both
exist so any caller not opted into family tracking is unaffected.

The project-scoped release-state.md markdown file has one writer here too:
update_release_state_fields (CLI subcommand ``release-state``). It is the only
path open-rc.sh, release_close.sh and cancel-rc.sh use to change that file.
It edits the four schema fields — Active RC, RC Opened At, RC Opened By Task,
Last Released — in place and leaves every other line of the file byte-for-byte
as it was, so blocks appended after the fields (``## HALT Event``,
``## Operator Override``, ``## Campaign Spend Event``,
``## OVERWATCH Decision``, ``## Auto-Resolve Event``, ...) survive every RC
open, release and cancel. The write is atomic: the new content goes to a
temporary file in the same directory, which is then renamed over the target.
raise_last_released (the subcommand's ``--raise-last-released``) is the
release's form of that write: it sets ``## Last Released`` only when the
field holds no version or a lower one, so a release never moves it
backwards; ship.py applies the same rule through the same function.
restore_release_state_fields (CLI subcommand ``restore-fields``) is the
rollback of a field write: given the text the file held before, it puts the
field region (everything above the first appended block) back to that text
and keeps every block appended since, so a failed open-rc.sh undoes its own
fields without deleting a block another writer appended meanwhile.

append_auto_ship_event (CLI subcommand ``auto-ship-event``) appends one
``## Auto-Ship Event`` block to the end of release-state.md: the record of a
release that shipped under ``ship_posture = always`` where the ship-policy
matrix would have stopped. It carries the timestamp, the version, the trigger
number and error key of the stop that did not happen, the ship posture, the
TESTER task and, optionally, the bug filed for the pattern. Like
``## Operator Override`` it is a record only: nothing reads it back to
decide a later release. Every existing byte of the file is kept; each call
adds one more block, so earlier events are never overwritten. The append is
atomic in the same way as the field writer.

Usage (CLI):
    python3 write_rc_state.py open <rc> <opened_at>
    python3 write_rc_state.py open-with-attempt <rc> <opened_at> <attempt> <family_key> <cargo_json>
    python3 write_rc_state.py ship <path> <rc> <closed_at>
                                   [--integration-level LEVEL [--integration-not-run N|unknown]]
    python3 write_rc_state.py cancel <path> <rc> <closed_at>
    python3 write_rc_state.py archive-cancelled <path> <rc> <closed_at>
    python3 write_rc_state.py release-state <path> [--active-rc V] [--rc-opened-at V]
                                            [--rc-opened-by-task V]
                                            [--last-released V | --raise-last-released V]
    python3 write_rc_state.py restore-fields <path> --snapshot FILE   (FILE '-' reads stdin)
    python3 write_rc_state.py auto-ship-event <path> --version V --trigger N
                                              --error-key KEY --ship-posture P
                                              --tester-task ID [--filed-bug NAME]
                                              [--timestamp TS]

Usage (import):
    from pgai_agent_kanban.cm.write_rc_state import write_open, write_open_with_attempt, write_ship, write_cancel, archive_cancelled
    write_open("v1.8.0", "2026-07-07T12:00:00Z")
    write_open_with_attempt("v2.0.1", "2026-07-27T12:00:00Z", 2, "family-abc123", ["BUG-NNNN-foo.md"])
    write_ship("/path/to/v1.8.0.json", "v1.8.0", "2026-07-07T13:00:00Z")
    write_ship("/path/to/v1.8.0.json", "v1.8.0", "2026-07-07T13:00:00Z",
               integration_tests={"level": "standard", "not_run": 69})
    write_cancel("/path/to/v1.8.0.json", "v1.8.0", "2026-07-07T13:00:00Z")
    archive_cancelled("/path/to/v1.8.0.json", "v1.8.0", "2026-07-07T13:00:00Z")
    update_release_state_fields("/path/to/release-state.md",
                                {"Active RC": "none", "Last Released": "v1.8.0"})
    raise_last_released("/path/to/release-state.md", "v1.8.0", {"Active RC": "none"})
    append_auto_ship_event("/path/to/release-state.md", version="v1.8.0",
                           trigger=2, error_key="cm-release.trigger-2.systemic-risk-high",
                           ship_posture="always", tester_task="TESTER-example-verify")
"""

import argparse
import datetime
import json
import os
import re
import shutil
import sys
import tempfile

# Run by file path (``python3 .../cm/write_rc_state.py``, as the CM scripts
# do) the module has no parent package; put this tree's own package root
# first so the package import below resolves from the same tree. Imported as
# a package member, sys.path is left untouched.
if not __package__:
    _OWN_PACKAGE_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    if _OWN_PACKAGE_ROOT not in sys.path:
        sys.path.insert(0, _OWN_PACKAGE_ROOT)

from pgai_agent_kanban.lib.atomic_write import atomic_write  # noqa: E402
from pgai_agent_kanban.overwatch.ledger import LedgerError, backfill_family_outcome  # noqa: E402

#: Scratch-file prefix for the per-RC JSON writes, so a scratch file left by
#: a killed process names its writer.
_RC_JSON_TMP_PREFIX = ".rc_state_json_tmp_"


def write_open(rc: str, opened_at: str) -> None:
    """Write a fresh per-RC release-state JSON to stdout.

    Produces a JSON object with keys: closed_at, opened_at, outcome, rc
    (alphabetical order due to sort_keys=True), followed by a trailing newline.
    The caller is responsible for redirecting stdout to the target file, as
    open-rc.sh does.

    Do NOT change key names or output format.

    Args:
        rc:        The RC version string (e.g. "v1.8.0").
        opened_at: ISO8601 UTC timestamp string (e.g. "2026-07-07T12:00:00Z").
    """
    payload = {
        "rc": rc,
        "opened_at": opened_at,
        "closed_at": None,
        "outcome": "in_progress",
    }
    sys.stdout.write(json.dumps(payload, indent=2, sort_keys=True) + "\n")


def write_open_with_attempt(
    rc: str,
    opened_at: str,
    attempt: int,
    family_key,
    cargo,
) -> None:
    """Write a fresh per-RC release-state JSON, including the
    retry-counter fields, to stdout.

    Produces the same base shape as write_open() (rc, opened_at, closed_at,
    outcome) plus three additional keys carried forward by write_cancel /
    write_ship's setdefault-and-preserve merge (both functions only
    overwrite closed_at and outcome, so these three keys survive a later
    cancel or ship untouched):

      - attempt:     the retry attempt number within the bundle family (see
                     pgai_agent_kanban.cm.bundle_family.compute_bundle_family)
      - family_key:  the family identity string, or None when no requirements
                     file was located for the RC (an operator-authored file
                     without `## Bundled Items` keys on its own file name)
      - cargo:       the sorted, de-duplicated list of bundled-item
                     basenames that make up the family (empty list when
                     the requirements file bundles no items)

    write_open() itself is intentionally untouched — its docstring's
    "do NOT change key names or output format" contract still holds for
    existing callers. This is the function team/scripts/cm/open-rc.sh calls
    once it has computed the family/attempt facts via bundle_family.py.

    Args:
        rc:         The RC version string (e.g. "v2.0.1").
        opened_at:  ISO8601 UTC timestamp string.
        attempt:    The attempt number within the bundle family (>= 1).
        family_key: The family identity string, or None.
        cargo:      Sorted list of bundled-item basenames, or [].
    """
    payload = {
        "rc": rc,
        "opened_at": opened_at,
        "closed_at": None,
        "outcome": "in_progress",
        "attempt": attempt,
        "family_key": family_key,
        "cargo": cargo,
    }
    sys.stdout.write(json.dumps(payload, indent=2, sort_keys=True) + "\n")


def _write_rc_json(path: str, state: dict) -> None:
    """Replace the per-RC JSON at *path* with *state*, atomically.

    The payload is ``json.dumps(state, indent=2, sort_keys=True)`` plus a
    trailing newline. It goes through the shared atomic writer, so a reader
    sees the old complete file or the new one, never a partial write; an
    existing file keeps its permission bits. On failure the ``OSError``
    propagates and *path* is untouched.
    """
    atomic_write(
        path,
        json.dumps(state, indent=2, sort_keys=True) + "\n",
        prefix=_RC_JSON_TMP_PREFIX,
        preserve_mode=True,
    )


def write_ship(
    path: str,
    rc: str,
    closed_at: str,
    integration_tests: dict | None = None,
    say=None,
    warn=None,
) -> None:
    """Update an existing per-RC release-state JSON with shipped outcome.

    Reads the JSON file at *path* (or starts from an empty dict if the file is
    missing or corrupt), merges in the shipped state, and replaces the file
    with the result atomically.  Prints a status message to stdout on success,
    or hands it to *say* (one line, no trailing newline) when given.

    Key merging rules (mirrors write_cancel, differing only in outcome value):
      - state.setdefault('rc', rc) — rc is only set when not already present
      - opened_at is preserved when present; not added when absent
      - closed_at and outcome are always overwritten
      - outcome is set to 'shipped' (not 'cancelled')
      - integration_tests is set when given, and otherwise left as it is
        (kept when present, not added when absent)

    Then the project's auto-resolutions ledger (``auto-resolutions.md``
    beside ``release-state/``) records the ship: every pending entry whose
    work this release carried -- its family key, or bugs all in its cargo --
    reads ``SHIPPED attempt N``, N being the record's own attempt
    (:func:`close_shipped_ledger_entries`). No ledger, or no such entry,
    writes nothing; a ledger that cannot be read or written is one warning,
    and the record stays written.

    Args:
        path:      Path to the JSON state file to read and update in-place.
        rc:        The RC version string (e.g. "v1.8.0").
        closed_at: ISO8601 UTC timestamp string for the ship time.
        integration_tests: The integration test level the release was
                   verified at, recorded as given: ``{"level": "standard",
                   "not_run": 69}``. ``level`` is ``off``, ``standard``,
                   ``full`` or ``not reported``; ``not_run`` is the count of
                   integration tests that level left out, or None when it
                   could not be taken or no level was reported. A record
                   only: no release decision reads it.
        say:       Receives the status line instead of stdout (default: print).
        warn:      Receives the ledger warning, one line with no trailing
                   newline, instead of stderr.
    """
    try:
        state = json.loads(open(path).read()) if os.path.exists(path) else {}
    except (json.JSONDecodeError, OSError):
        state = {}
    state.setdefault("rc", rc)
    # opened_at is preserved when present; not added when absent (no error on missing key)
    state["closed_at"] = closed_at
    state["outcome"] = "shipped"
    if integration_tests is not None:
        state["integration_tests"] = integration_tests
    _write_rc_json(path, state)
    (say or print)("  Per-RC release-state JSON updated (shipped): " + path)
    close_shipped_ledger_entries(path, state, warn)


def close_shipped_ledger_entries(path: str, state: dict, warn=None) -> list:
    """Set the auto-resolutions ledger's entries a shipped release carried to ``SHIPPED attempt N``.

    The ledger is ``<project>/auto-resolutions.md``, *path* being
    ``<project>/release-state/<version>.json``. An entry is carried when it
    is pending and has the record's ``family_key``, or names at least one
    bug and every one of them is in the record's ``cargo``; N is the
    record's ``attempt``. An entry that already has an outcome is left as it
    is. A record without an attempt, or with neither a family key nor cargo,
    and a project with no ledger, write nothing.

    Args:
        path:  The per-RC JSON *state* was written to.
        state: The shipped record.
        warn:  Receives the one warning (no trailing newline) when the ledger
               cannot be read or written; default stderr.

    Returns:
        The entry ids set to shipped.
    """
    ledger = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(path))), "auto-resolutions.md")
    attempt = state.get("attempt")
    family_key = state.get("family_key") or None
    cargo = state.get("cargo") if isinstance(state.get("cargo"), list) else []
    if not os.path.isfile(ledger) or type(attempt) is not int or not (family_key or cargo):
        return []
    outcome = f"SHIPPED attempt {attempt}"
    try:
        return backfill_family_outcome(ledger, family_key, outcome, cargo=cargo)
    except (LedgerError, OSError, ValueError) as exc:
        line = (
            f"  WARNING: the auto-resolutions ledger {ledger} was not updated for this ship ({exc}); the release "
            f"record is written. Its pending entries for this release should read '{outcome}'."
        )
        if warn is not None:
            warn(line)
        else:
            sys.stderr.write(line + "\n")
        return []


def write_cancel(path: str, rc: str, closed_at: str, say=None) -> None:
    """Update an existing per-RC release-state JSON with cancelled outcome.

    Reads the JSON file at *path* (or starts from an empty dict if the file is
    missing or corrupt), merges in the cancelled state, and replaces the file
    with the result atomically.  Prints a status message to stdout on success, or hands it
    to *say* (one line, no trailing newline) when given.

    Key merging rules:
      - state.setdefault('rc', rc) — rc is only set when not already present
      - opened_at is preserved when present; not added when absent
      - closed_at and outcome are always overwritten

    Do NOT change key names, merge logic, or output format.

    Args:
        path:      Path to the JSON state file to read and update in-place.
        rc:        The RC version string (e.g. "v1.8.0").
        closed_at: ISO8601 UTC timestamp string for the cancellation time.
        say:       Receives the status line instead of stdout (default: print).
    """
    try:
        state = json.loads(open(path).read()) if os.path.exists(path) else {}
    except (json.JSONDecodeError, OSError):
        state = {}
    state.setdefault("rc", rc)
    # opened_at is preserved when present; not added when absent (no error on missing key)
    state["closed_at"] = closed_at
    state["outcome"] = "cancelled"
    _write_rc_json(path, state)
    (say or print)("  Per-RC release-state JSON updated (cancelled): " + path)


def archive_cancelled(path: str, rc: str, closed_at: str, say=None) -> str:
    """Archive a cancelled per-RC JSON to history/ and free the version slot.

    Moves a cancelled per-RC JSON file from *path* (e.g. release-state/vX.Y.Z.json)
    into a history/ subdirectory as release-state/history/vX.Y.Z-cancelled-TIMESTAMP.json,
    preserving the complete audit record.  The original slot (*path*) is then
    removed so that a subsequent open-rc on the same version number finds no
    blocking JSON.

    If the file at *path* does not exist or is already archived, the function is
    a no-op (idempotent).  If the file exists but has an outcome other than
    'cancelled', it is NOT moved — only cancelled records are archived by this
    function.

    Args:
        path:      Path to the active per-RC JSON file (e.g. .../release-state/v1.8.0.json).
        rc:        The RC version string (e.g. "v1.8.0").
        closed_at: ISO8601 UTC timestamp string for the cancellation time
                   (used to disambiguate multiple cancel/reopen cycles; derived
                   from the cancelled_at field in the JSON if present).
        say:       Receives the "archived" status line instead of stdout
                   (default: print).

    Returns:
        str: path to the archive file, or empty string if nothing was moved.
    """
    if not os.path.exists(path):
        return ""

    try:
        state = json.loads(open(path).read())
    except (json.JSONDecodeError, OSError):
        state = {}

    # Only archive records that are actually cancelled; skip all others.
    if state.get("outcome") != "cancelled":
        return ""

    # Build the archive path: history/vX.Y.Z-cancelled-TIMESTAMP.json
    # Timestamp is derived from closed_at (already set by write_cancel).
    state_dir = os.path.dirname(path)
    history_dir = os.path.join(state_dir, "history")
    os.makedirs(history_dir, exist_ok=True)

    # Sanitise the timestamp for use in a filename (replace colons).
    ts = closed_at.replace(":", "-").replace("T", "-")
    base_name = f"{rc}-cancelled-{ts}"
    archive_name = f"{base_name}.json"
    archive_path = os.path.join(history_dir, archive_name)

    # Handle collision: multiple cancel cycles in the same second produce the
    # same timestamp.  Append a counter suffix to disambiguate.
    counter = 1
    while os.path.exists(archive_path):
        archive_name = f"{base_name}-{counter}.json"
        archive_path = os.path.join(history_dir, archive_name)
        counter += 1

    shutil.copy2(path, archive_path)
    os.remove(path)
    (say or print)(f"  Per-RC history archived: {archive_path}")
    return archive_path


def promote_cancelled_to_history(path: str) -> str:
    """If an existing per-RC JSON at *path* is cancelled, archive it and return the archive path.

    Convenience wrapper used by open-rc.sh before writing a fresh record: if the
    slot is already cancelled (from a prior attempt), archive it first so the new
    open does not overwrite the audit trail.

    Returns the archive path if something was archived, or '' if nothing needed archiving.
    If the JSON has outcome != 'cancelled' the function does nothing and returns '' —
    the caller must decide whether to error out on a non-cancelled incumbent.
    """
    if not os.path.exists(path):
        return ""

    try:
        state = json.loads(open(path).read())
    except (json.JSONDecodeError, OSError):
        return ""

    if state.get("outcome") != "cancelled":
        return ""

    # Derive timestamp from closed_at in the record; fall back to rc value.
    closed_at = state.get("closed_at") or "unknown"
    rc = state.get("rc", os.path.splitext(os.path.basename(path))[0])

    state_dir = os.path.dirname(path)
    history_dir = os.path.join(state_dir, "history")
    os.makedirs(history_dir, exist_ok=True)

    ts = str(closed_at).replace(":", "-").replace("T", "-")
    base_name = f"{rc}-cancelled-{ts}"
    archive_name = f"{base_name}.json"
    archive_path = os.path.join(history_dir, archive_name)

    # Handle collision: multiple cancel cycles in the same second produce the
    # same timestamp.  Append a counter suffix to disambiguate.
    counter = 1
    while os.path.exists(archive_path):
        archive_name = f"{base_name}-{counter}.json"
        archive_path = os.path.join(history_dir, archive_name)
        counter += 1

    shutil.copy2(path, archive_path)
    os.remove(path)
    print(f"  Prior cancelled RC archived before re-open: {archive_path}")
    return archive_path


# ---------------------------------------------------------------------------
# release-state.md — in-place field writer
# ---------------------------------------------------------------------------

# The four schema fields, in the order a freshly written file lays them out.
# Kept in step with RELEASE_STATE_SCHEMA in read_state_field.py (the loader);
# this module stays importable as a bare script, so it names them itself.
RELEASE_STATE_FIELDS = (
    "Active RC",
    "RC Opened At",
    "RC Opened By Task",
    "Last Released",
)

# Retired field headings an older file may still carry among the schema
# fields. They count as part of the field region (never as an appended
# block) and are left untouched.
_RETIRED_RELEASE_STATE_FIELDS = (
    "Last Released At",
    "Last Released By Task",
)

# Title line written when the file is created from nothing.
_RELEASE_STATE_TITLE = "# Release State\n"

# Liberal on read: any run of whitespace after '##', trailing whitespace ok.
_LEVEL2_HEADING_RE = re.compile(r"^##\s+(.*?)\s*$")
# Any heading of level two or deeper ends a field's section.
_SECTION_BOUNDARY_RE = re.compile(r"^\s*##")
_HORIZONTAL_RULE_RE = re.compile(r"^\s*-{3,}\s*$")
_HTML_COMMENT_OPEN = "<!--"
_HTML_COMMENT_CLOSE = "-->"


def _heading_name(line: str):
    """Return the heading text of a '## ...' line, or None for any other line."""
    match = _LEVEL2_HEADING_RE.match(line.rstrip("\r\n"))
    return match.group(1) if match else None


def _field_region_end(lines: list) -> int:
    """Return the index where the field region ends: the first '##' heading
    that is neither a schema field nor a retired field (the start of the
    appended blocks), or len(lines) when there is none.

    Schema headings are only looked for inside this region, so a heading-
    shaped line inside an appended event (an override's free-text reason,
    say) is never mistaken for a field.
    """
    known = set(RELEASE_STATE_FIELDS) | set(_RETIRED_RELEASE_STATE_FIELDS)
    for idx, line in enumerate(lines):
        if _SECTION_BOUNDARY_RE.match(line) and _heading_name(line) not in known:
            return idx
    return len(lines)


def _heading_index(lines: list, heading: str, end: int):
    """Return the index of the first '## <heading>' line in lines[:end], or None.

    Matching is whitespace-tolerant ('##   Active RC  ' matches); the caller
    rewrites a matched line to the canonical '## <heading>' form so the
    loader, which compares the stripped line exactly, finds it afterwards.
    """
    for idx in range(min(end, len(lines))):
        if _heading_name(lines[idx]) == heading:
            return idx
    return None


def _value_index(lines: list, heading_idx: int):
    """Return the index of the value line under the heading at *heading_idx*.

    The value is the first line after the heading that is not blank, not a
    '#' comment, and not inside an HTML comment block — the same line the
    loader reads. Scanning stops at the next '##' heading or a horizontal
    rule, so a value is never taken from a neighbouring block. Returns None
    when the section holds no value line.
    """
    in_html_comment = False
    for idx in range(heading_idx + 1, len(lines)):
        text = lines[idx].strip()
        if in_html_comment:
            if _HTML_COMMENT_CLOSE in text:
                in_html_comment = False
            continue
        if _SECTION_BOUNDARY_RE.match(text) or _HORIZONTAL_RULE_RE.match(text):
            return None
        if not text or text.startswith("#"):
            continue
        if text.startswith(_HTML_COMMENT_OPEN):
            in_html_comment = _HTML_COMMENT_CLOSE not in text
            continue
        return idx
    return None


def _next_boundary_index(lines: list, start: int) -> int:
    """Return the index of the first '##' heading at or after *start*, else len(lines)."""
    for idx in range(start, len(lines)):
        if _SECTION_BOUNDARY_RE.match(lines[idx]):
            return idx
    return len(lines)


def render_release_state(text: str, updates: dict) -> str:
    """Return *text* with the named release-state fields set to new values.

    Only the four schema fields may be named. For each one named in
    *updates*:

      - heading present with a value line: that one line is replaced;
      - heading present with no value line: the value is inserted directly
        beneath the heading;
      - heading absent: a '## <heading>' section is inserted after the
        preceding schema field's section (or ahead of the first '##' block
        when no earlier schema field exists), so the fields stay grouped
        above any appended blocks.

    Schema headings are matched only in the field region above the first
    appended block, never inside an event's own text.

    Every other line — the title, blank lines, comments and every appended
    block — is carried over unchanged. Fields not named in *updates* are left
    exactly as they are. An empty *text* starts from the '# Release State'
    title.

    Raises:
        ValueError: when *updates* names a field outside the schema, or a
            value is empty or spans more than one line (either would leave
            a file the loader refuses).
    """
    unknown = sorted(set(updates) - set(RELEASE_STATE_FIELDS))
    if unknown:
        raise ValueError(
            f'not release-state fields: {", ".join(unknown)} ' f'(accepted: {", ".join(RELEASE_STATE_FIELDS)})'
        )
    for heading, value in updates.items():
        if not isinstance(value, str) or not value.strip() or "\n" in value or "\r" in value:
            raise ValueError(
                f"release-state field '{heading}' needs a single-line, non-empty "
                f"value (got {value!r}); use 'none' for an unset field"
            )

    if not text:
        text = _RELEASE_STATE_TITLE
    lines = text.splitlines(keepends=True)
    if not lines[-1].endswith("\n"):
        lines[-1] += "\n"

    # Index just past the most recent schema field's section content; a
    # missing field is inserted at the next '##' boundary from here.
    anchor = 0
    for heading in RELEASE_STATE_FIELDS:
        new_value = updates.get(heading)
        heading_idx = _heading_index(lines, heading, _field_region_end(lines))

        if heading_idx is None:
            if new_value is None:
                continue
            insert_at = _next_boundary_index(lines, anchor)
            if insert_at < len(lines):
                block = [f"## {heading}\n", f"{new_value.strip()}\n", "\n"]
            else:
                block = [] if lines[-1].strip() == "" else ["\n"]
                block += [f"## {heading}\n", f"{new_value.strip()}\n"]
            lines[insert_at:insert_at] = block
            anchor = insert_at + len(block)
            continue

        if new_value is not None:
            lines[heading_idx] = f"## {heading}\n"
        value_idx = _value_index(lines, heading_idx)
        if new_value is not None:
            if value_idx is None:
                lines.insert(heading_idx + 1, f"{new_value.strip()}\n")
                value_idx = heading_idx + 1
            else:
                lines[value_idx] = f"{new_value.strip()}\n"
        anchor = (value_idx if value_idx is not None else heading_idx) + 1

    return "".join(lines)


def update_release_state_fields(path: str, updates: dict) -> None:
    """Set release-state fields in the markdown file at *path*, in place, atomically.

    Reads the file (a missing file starts empty), applies
    render_release_state, writes the result to a temporary file in the same
    directory and renames it over *path*, so a reader sees either the old
    file or the new one, never a partial write. A symlinked *path* is
    resolved first so the link is kept and its target updated. The file's
    existing permission bits are kept; a new file gets 0644 less the umask.

    Args:
        path:    Path to release-state.md.
        updates: Mapping of field heading (one of RELEASE_STATE_FIELDS) to
                 its new value, e.g. {"Active RC": "none"}.
    """
    _rewrite_release_state(
        path,
        lambda original: render_release_state(original, updates),
        create_missing=True,
    )


def last_released_after_release(current: str, version: str) -> str:
    """The ``## Last Released`` value a release of *version* leaves: never lower than *current*.

    *current* is the field as written (``""`` when absent, ``none`` before
    any release). A value that is not a release version is replaced by
    *version*; a version at or above *version*, compared as semver, is kept.
    """
    # Imported here so the RC open and cancel writers load with nothing
    # beyond atomic_write, as a sandbox holding only cm/ and the section
    # reader modules lays the package out.
    from pgai_agent_kanban.lib import semver

    current = current.strip()
    if semver.parse_version(current) is None:
        return version
    return current if semver.ge(current, version) else version


def _field_value(text: str, heading: str) -> str:
    """The value line of schema field *heading* in *text*, stripped; ``""`` when absent or empty."""
    lines = text.splitlines(keepends=True)
    heading_idx = _heading_index(lines, heading, _field_region_end(lines))
    if heading_idx is None:
        return ""
    value_idx = _value_index(lines, heading_idx)
    return "" if value_idx is None else lines[value_idx].strip()


def raise_last_released(path: str, version: str, updates: dict | None = None) -> str:
    """Raise ``## Last Released`` to *version* unless it already holds that or a higher version.

    The field never moves backwards: :func:`last_released_after_release`
    decides its new value from the value the file holds when it is read,
    inside the same atomic rewrite as *updates* (the other fields to set, as
    :func:`update_release_state_fields` takes them). A missing file is
    created.

    Returns:
        The ``## Last Released`` value the file holds afterwards.
    """
    kept = {}

    def transform(original: str) -> str:
        current = _field_value(original, "Last Released")
        kept["value"] = last_released_after_release(current, version)
        merged = dict(updates or {})
        if kept["value"] != current:
            merged["Last Released"] = kept["value"]
        return render_release_state(original, merged)

    _rewrite_release_state(path, transform, create_missing=True)
    return kept["value"]


def _trailing_blank_count(lines: list) -> int:
    """How many whitespace-only lines end *lines*."""
    count = 0
    for line in reversed(lines):
        if line.strip():
            break
        count += 1
    return count


def render_restored_release_state(current: str, snapshot: str) -> str:
    """Return *current* with its field region put back to *snapshot*'s.

    The field region is everything above the first appended block (the
    title, the schema fields and the lines among them; see
    :func:`_field_region_end`). The result is *snapshot*'s field region
    followed by every line of *current* from its own first appended block
    on, so a block another writer appended after *snapshot* was taken --
    a ``## HALT Event``, an ``## OVERWATCH Decision`` -- is kept, and the
    fields read again as they did in *snapshot*.

    When nothing was appended since *snapshot*, the result is *snapshot*
    byte for byte (a final newline the field writer added to a file that
    lacked one included). When *snapshot* had no appended block, the blank
    lines that separated *current*'s first appended block from the fields
    are kept, so the block stays set apart. An empty *current* (the file
    has gone) returns *snapshot* whole.
    """
    if not current:
        return snapshot
    snap_lines = snapshot.splitlines(keepends=True)
    cur_lines = current.splitlines(keepends=True)
    snap_end = _field_region_end(snap_lines)
    cur_end = _field_region_end(cur_lines)
    region = snap_lines[:snap_end]
    snap_tail = "".join(snap_lines[snap_end:])
    tail = "".join(cur_lines[cur_end:])
    if not tail:
        return "".join(region)
    if not snapshot.endswith("\n") and tail == snap_tail + "\n":
        # Only the final newline the field writer adds differs.
        tail = snap_tail
    if region and not region[-1].endswith("\n"):
        region[-1] += "\n"
    if not snap_tail:
        gap = _trailing_blank_count(cur_lines[:cur_end]) - _trailing_blank_count(region)
        region += ["\n"] * max(gap, 0)
    return "".join(region) + tail


def restore_release_state_fields(path: str, snapshot: str) -> None:
    """Put the fields of release-state.md at *path* back to *snapshot*'s, atomically.

    The rollback form of :func:`update_release_state_fields`: a run that
    changed the fields and then failed hands back the text it read before
    its write, and every block appended to the file since is kept (see
    :func:`render_restored_release_state`). Same atomic replace, same kept
    permission bits; a missing file is recreated from *snapshot*.
    """
    _rewrite_release_state(
        path,
        lambda current: render_restored_release_state(current, snapshot),
        create_missing=True,
    )


def _rewrite_release_state(path: str, transform, create_missing: bool) -> None:
    """Replace release-state.md at *path* with ``transform(current_text)``, atomically.

    The one read-transform-replace path both release-state.md writers use.
    A symlinked *path* is resolved first so the link is kept and its target
    updated. The new content goes to a temporary file in the same directory,
    is fsynced, takes the old file's permission bits (0644 less the umask for
    a new file) and is renamed over the target, so a reader sees either the
    old file or the new one, never a partial write. When *transform* raises,
    nothing is written.

    Args:
        path:           Path to release-state.md.
        transform:      Callable taking the current text ('' for a missing
                        file) and returning the full new text.
        create_missing: When False, a missing file raises FileNotFoundError
                        instead of being created.
    """
    target = os.path.realpath(path)
    try:
        with open(target, encoding="utf-8") as fh:
            original = fh.read()
        mode = os.stat(target).st_mode & 0o7777
    except FileNotFoundError:
        if not create_missing:
            raise
        original = ""
        umask = os.umask(0)
        os.umask(umask)
        mode = 0o644 & ~umask

    rendered = transform(original)

    directory = os.path.dirname(target) or "."
    fd, tmp_path = tempfile.mkstemp(dir=directory, prefix=".release-state.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(rendered)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp_path, mode)
        os.replace(tmp_path, target)
    except BaseException:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)
        raise


# ---------------------------------------------------------------------------
# release-state.md — appended Auto-Ship Event record
# ---------------------------------------------------------------------------

AUTO_SHIP_EVENT_HEADING = "Auto-Ship Event"

# Timestamp shape written when the caller does not supply one; the same
# UTC form the shell helpers stamp on their own appended events.
_EVENT_TIMESTAMP_FORMAT = "%Y-%m-%dT%H:%M:%SZ"


def _event_value(label: str, value) -> str:
    """Return *value* as a stripped single-line string, or raise ValueError.

    An event line is ``<label>: <value>``. A value spanning lines could
    plant a '## <heading>' line in the file, which a reader of an absent
    optional field would then take for that field, so a multi-line or
    empty value is refused rather than written.
    """
    text = "" if value is None else str(value)
    if "\n" in text or "\r" in text or not text.strip():
        raise ValueError(f"Auto-Ship Event '{label}' needs a single-line, non-empty value " f"(got {value!r})")
    return text.strip()


def render_auto_ship_event(
    *,
    timestamp: str,
    version: str,
    trigger,
    error_key: str,
    ship_posture: str,
    tester_task: str,
    filed_bug=None,
) -> str:
    """Return one '## Auto-Ship Event' block, ending in a newline.

    The block lists, one 'Label: value' line each and in this order:
    Timestamp, Version, Trigger (the ship-policy trigger number that would
    have stopped the release), Error Key (that stop's machine key), Ship
    Posture, TESTER Task and — only when *filed_bug* is given — Filed Bug
    (the bug filed for a repeated-pattern stop).

    Raises:
        ValueError: when *trigger* is not a positive whole number, or any
            value is empty or spans more than one line.
    """
    trigger_text = _event_value("Trigger", trigger)
    if not re.fullmatch(r"[0-9]+", trigger_text) or int(trigger_text) < 1:
        raise ValueError(
            f"Auto-Ship Event 'Trigger' must be a positive whole number "
            f"naming the ship-policy trigger, e.g. 2 (got {trigger!r})"
        )
    fields = [
        ("Timestamp", timestamp),
        ("Version", version),
        ("Trigger", str(int(trigger_text))),
        ("Error Key", error_key),
        ("Ship Posture", ship_posture),
        ("TESTER Task", tester_task),
    ]
    if filed_bug is not None:
        fields.append(("Filed Bug", filed_bug))
    lines = [f"## {AUTO_SHIP_EVENT_HEADING}\n"]
    lines += [f"{label}: {_event_value(label, value)}\n" for label, value in fields]
    return "".join(lines)


def _append_block(text: str, block: str) -> str:
    """Return *text* with *block* appended after exactly one blank line.

    Every byte of *text* is kept. Only the separator is added: a newline
    to finish an unterminated last line, then a blank line unless *text*
    already ends in one. An empty *text* takes the block alone.
    """
    if not text or text.endswith("\n\n"):
        separator = ""
    elif text.endswith("\n"):
        separator = "\n"
    else:
        separator = "\n\n"
    return text + separator + block


def append_auto_ship_event(
    path: str,
    *,
    version: str,
    trigger,
    error_key: str,
    ship_posture: str,
    tester_task: str,
    filed_bug=None,
    timestamp=None,
) -> str:
    """Append one '## Auto-Ship Event' block to release-state.md, atomically.

    Records a release that shipped under a ship posture where the
    ship-policy matrix would have stopped it. The block goes after
    everything already in the file — the four schema fields and any
    earlier appended events, '## Operator Override' and '## Auto-Ship
    Event' included — and no existing byte changes, so a second call adds
    a second block and never overwrites the first. The event is a record
    only; no release decision reads it back.

    Args:
        path:         Path to release-state.md. It must already exist.
        version:      The version that shipped, e.g. "v1.8.0".
        trigger:      The ship-policy trigger number that would have
                      stopped the release, e.g. 2.
        error_key:    That stop's machine error key, e.g.
                      "cm-release.trigger-2.systemic-risk-high".
        ship_posture: The resolved ship posture the release shipped under,
                      e.g. "always".
        tester_task:  The TESTER task whose report drove the decision.
        filed_bug:    The bug filed for the pattern, when one was filed
                      (e.g. a repeated NON-FUNCTIONAL stop); omitted
                      from the block when None.
        timestamp:    When the event happened; defaults to the current
                      UTC time as YYYY-MM-DDThh:mm:ssZ.

    Returns:
        The block that was appended.

    Raises:
        FileNotFoundError: when *path* does not exist; an event is never
            the first thing written to a release-state.md.
        ValueError: when a value is empty, spans lines, or the trigger is
            not a positive whole number. Nothing is written.
    """
    if timestamp is None:
        timestamp = datetime.datetime.now(datetime.UTC).strftime(_EVENT_TIMESTAMP_FORMAT)
    block = render_auto_ship_event(
        timestamp=timestamp,
        version=version,
        trigger=trigger,
        error_key=error_key,
        ship_posture=ship_posture,
        tester_task=tester_task,
        filed_bug=filed_bug,
    )
    _rewrite_release_state(path, lambda original: _append_block(original, block), create_missing=False)
    return block


def main() -> None:
    """CLI entry point: dispatch each subcommand to its function.

    open, open-with-attempt, ship, cancel and archive-cancelled act on a
    per-RC JSON file; release-state and auto-ship-event act on the
    project-scoped release-state.md.
    """
    parser = argparse.ArgumentParser(
        description=(
            "Write or update a per-RC release-state JSON file. "
            "Use the 'open' subcommand to create a fresh record (stdout), "
            "the 'ship' subcommand to merge a shipped outcome in-place, "
            "the 'cancel' subcommand to merge a cancelled outcome in-place, "
            "or the 'archive-cancelled' subcommand to move a cancelled JSON "
            "to history/ and free the version slot. The 'release-state' "
            "subcommand sets release-state.md fields in place, the "
            "'restore-fields' subcommand puts them back to an earlier copy, and the "
            "'auto-ship-event' subcommand appends an '## Auto-Ship Event' "
            "block to it."
        ),
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    # open subcommand
    p_open = subparsers.add_parser(
        "open",
        help=(
            "Write a fresh per-RC release-state JSON to stdout. "
            "Redirect stdout to the target file (as open-rc.sh does)."
        ),
    )
    p_open.add_argument(
        "rc",
        help="The RC version string (e.g. 'v1.8.0').",
    )
    p_open.add_argument(
        "opened_at",
        help="ISO8601 UTC timestamp string (e.g. '2026-07-07T12:00:00Z').",
    )

    # open-with-attempt subcommand (adds the bundle-family retry counter)
    p_open_attempt = subparsers.add_parser(
        "open-with-attempt",
        help=(
            "Write a fresh per-RC release-state JSON to stdout, including "
            "the bundle-family attempt counter. Redirect stdout to the "
            "target file (as open-rc.sh does)."
        ),
    )
    p_open_attempt.add_argument(
        "rc",
        help="The RC version string (e.g. 'v2.0.1').",
    )
    p_open_attempt.add_argument(
        "opened_at",
        help="ISO8601 UTC timestamp string (e.g. '2026-07-07T12:00:00Z').",
    )
    p_open_attempt.add_argument(
        "attempt",
        type=int,
        help="Attempt number within the bundle family (>= 1).",
    )
    p_open_attempt.add_argument(
        "family_key",
        help="Family identity string, or the literal 'none' when the RC has no trackable cargo.",
    )
    p_open_attempt.add_argument(
        "cargo_json",
        help="JSON-encoded list of bundled-item basenames (e.g. '[\"BUG-0001-foo.md\"]').",
    )

    # ship subcommand
    p_ship = subparsers.add_parser(
        "ship",
        help=("Merge a shipped outcome into an existing per-RC release-state " "JSON file, updating it in-place."),
    )
    p_ship.add_argument(
        "path",
        help="Path to the JSON state file to read and update in-place.",
    )
    p_ship.add_argument(
        "rc",
        help="The RC version string (e.g. 'v1.8.0').",
    )
    p_ship.add_argument(
        "closed_at",
        help="ISO8601 UTC timestamp string for the ship time.",
    )
    p_ship.add_argument(
        "--integration-level",
        default=None,
        metavar="LEVEL",
        help=(
            "Record integration_tests {level, not_run} in the JSON: the integration test level the "
            "release was verified at (off, standard, full, or 'not reported'), stored as given. "
            "Omitted, an existing integration_tests is kept."
        ),
    )
    p_ship.add_argument(
        "--integration-not-run",
        default=None,
        metavar="N",
        help=(
            "With --integration-level: how many integration tests that level left out (e.g. 69). "
            "A value that is not a whole number ('unknown') records null."
        ),
    )

    # cancel subcommand
    p_cancel = subparsers.add_parser(
        "cancel",
        help=("Merge a cancelled outcome into an existing per-RC release-state " "JSON file, updating it in-place."),
    )
    p_cancel.add_argument(
        "path",
        help="Path to the JSON state file to read and update in-place.",
    )
    p_cancel.add_argument(
        "rc",
        help="The RC version string (e.g. 'v1.8.0').",
    )
    p_cancel.add_argument(
        "closed_at",
        help="ISO8601 UTC timestamp string for the cancellation time.",
    )

    # archive-cancelled subcommand
    p_archive = subparsers.add_parser(
        "archive-cancelled",
        help=(
            "Move a cancelled per-RC JSON from the active slot to history/, "
            "freeing the version number for re-use. Idempotent when the file "
            "is absent or not cancelled."
        ),
    )
    p_archive.add_argument(
        "path",
        help="Path to the active per-RC JSON file (e.g. release-state/v1.8.0.json).",
    )
    p_archive.add_argument(
        "rc",
        help="The RC version string (e.g. 'v1.8.0').",
    )
    p_archive.add_argument(
        "closed_at",
        help="ISO8601 UTC timestamp string used to name the archive file.",
    )

    # release-state subcommand (the release-state.md markdown field writer)
    p_state = subparsers.add_parser(
        "release-state",
        help=(
            "Set fields of the project-scoped release-state.md in place, "
            "atomically. Only the named fields change; every other line, "
            "including appended event blocks, is kept byte-for-byte."
        ),
        description=(
            "Set one or more of the four release-state.md fields in place. "
            "Name at least one field. Values are written as given; use the "
            "lowercase literal 'none' for an unset field. A missing file is "
            "created with a '# Release State' title."
        ),
    )
    p_state.add_argument(
        "path",
        help="Path to the release-state.md file to update.",
    )
    for heading in RELEASE_STATE_FIELDS:
        p_state.add_argument(
            "--" + heading.lower().replace(" ", "-"),
            dest=heading.lower().replace(" ", "_"),
            metavar="VALUE",
            default=None,
            help=f"New value for '## {heading}'.",
        )
    p_state.add_argument(
        "--raise-last-released",
        dest="raise_last_released",
        metavar="VERSION",
        default=None,
        help=(
            "Set '## Last Released' to VERSION only when the field holds no version or a lower one, "
            "compared as semver; it never moves backwards. Prints the value the field holds afterwards. "
            "Not combined with --last-released."
        ),
    )

    # restore-fields subcommand (the rollback of a release-state field write)
    p_restore = subparsers.add_parser(
        "restore-fields",
        help=(
            "Put the fields of release-state.md back to an earlier copy of the file, "
            "atomically, keeping every block appended since."
        ),
        description=(
            "Replace the field region of release-state.md (everything above the first "
            "appended '## ' block) with the field region of SNAPSHOT, an earlier copy of the "
            "file, and keep every line from the current file's first appended block on. "
            "With nothing appended since SNAPSHOT was taken, the file is SNAPSHOT byte for byte."
        ),
    )
    p_restore.add_argument(
        "path",
        help="Path to the release-state.md file to restore.",
    )
    p_restore.add_argument(
        "--snapshot",
        required=True,
        metavar="FILE",
        help="The earlier copy of the file to take the fields from; '-' reads it from stdin.",
    )

    # auto-ship-event subcommand (appends one ## Auto-Ship Event block)
    p_event = subparsers.add_parser(
        "auto-ship-event",
        help=(
            "Append one '## Auto-Ship Event' block to the end of an existing "
            "release-state.md, atomically. Every existing byte is kept; a "
            "second call adds a second block."
        ),
        description=(
            "Append one '## Auto-Ship Event' block recording a release that "
            "shipped under a ship posture where the ship-policy matrix would "
            "have stopped it. The block lists Timestamp, Version, Trigger, "
            "Error Key, Ship Posture, TESTER Task and, when given, Filed Bug, "
            "one 'Label: value' line each. Every value must be a single "
            "non-empty line. The file must already exist. The event is a "
            "record only; no release decision reads it back."
        ),
    )
    p_event.add_argument(
        "path",
        help="Path to the existing release-state.md to append to.",
    )
    p_event.add_argument(
        "--version",
        required=True,
        metavar="VERSION",
        help="The version that shipped (e.g. 'v1.8.0').",
    )
    p_event.add_argument(
        "--trigger",
        required=True,
        metavar="N",
        help="Ship-policy trigger number that would have stopped the release (e.g. 2).",
    )
    p_event.add_argument(
        "--error-key",
        required=True,
        metavar="KEY",
        help=("Machine error key of the stop that did not happen " "(e.g. 'cm-release.trigger-2.systemic-risk-high')."),
    )
    p_event.add_argument(
        "--ship-posture",
        required=True,
        metavar="POSTURE",
        help="Resolved ship posture the release shipped under (e.g. 'always').",
    )
    p_event.add_argument(
        "--tester-task",
        required=True,
        metavar="TASK_ID",
        help="TESTER task whose report drove the ship decision.",
    )
    p_event.add_argument(
        "--filed-bug",
        default=None,
        metavar="NAME",
        help=(
            "Bug filed for the pattern, when one was filed; adds a " "'Filed Bug:' line. Omit when no bug was filed."
        ),
    )
    p_event.add_argument(
        "--timestamp",
        default=None,
        metavar="TS",
        help=("When the event happened. Default: the current UTC time as " "YYYY-MM-DDThh:mm:ssZ."),
    )

    args = parser.parse_args()
    if args.command == "open":
        write_open(args.rc, args.opened_at)
    elif args.command == "open-with-attempt":
        family_key = None if args.family_key == "none" else args.family_key
        cargo = json.loads(args.cargo_json)
        write_open_with_attempt(args.rc, args.opened_at, args.attempt, family_key, cargo)
    elif args.command == "ship":
        integration_tests = None
        if args.integration_level is not None:
            not_run = (args.integration_not_run or "").strip()
            integration_tests = {
                "level": args.integration_level,
                "not_run": int(not_run) if not_run.isdigit() else None,
            }
        elif args.integration_not_run is not None:
            p_ship.error("--integration-not-run needs --integration-level, e.g. --integration-level standard")
        write_ship(args.path, args.rc, args.closed_at, integration_tests=integration_tests)
    elif args.command == "cancel":
        write_cancel(args.path, args.rc, args.closed_at)
    elif args.command == "archive-cancelled":
        archive_cancelled(args.path, args.rc, args.closed_at)
    elif args.command == "release-state":
        updates = {
            heading: getattr(args, heading.lower().replace(" ", "_"))
            for heading in RELEASE_STATE_FIELDS
            if getattr(args, heading.lower().replace(" ", "_")) is not None
        }
        if args.raise_last_released is not None and "Last Released" in updates:
            p_state.error("--raise-last-released and --last-released name the same field; pass one of them")
        if not updates and args.raise_last_released is None:
            p_state.error("name at least one field, e.g. --active-rc none")
        try:
            if args.raise_last_released is None:
                update_release_state_fields(args.path, updates)
            else:
                kept = raise_last_released(args.path, args.raise_last_released, updates)
                if kept == args.raise_last_released:
                    print(f"  Last Released -> {kept}")
                else:
                    print(f"  Last Released kept at {kept} (not lowered to {args.raise_last_released})")
        except ValueError as exc:
            p_state.error(str(exc))
    elif args.command == "restore-fields":
        try:
            if args.snapshot == "-":
                snapshot = sys.stdin.buffer.read().decode("utf-8")
            else:
                with open(args.snapshot, encoding="utf-8", newline="") as fh:
                    snapshot = fh.read()
        except (OSError, UnicodeDecodeError) as exc:
            p_restore.error(f"cannot read the snapshot {args.snapshot}: {exc}")
        restore_release_state_fields(args.path, snapshot)
    elif args.command == "auto-ship-event":
        try:
            append_auto_ship_event(
                args.path,
                version=args.version,
                trigger=args.trigger,
                error_key=args.error_key,
                ship_posture=args.ship_posture,
                tester_task=args.tester_task,
                filed_bug=args.filed_bug,
                timestamp=args.timestamp,
            )
        except FileNotFoundError:
            p_event.error(
                f"release-state.md not found: {args.path} — an Auto-Ship "
                f"Event is appended to an existing file; check the path"
            )
        except ValueError as exc:
            p_event.error(str(exc))


if __name__ == "__main__":
    main()
