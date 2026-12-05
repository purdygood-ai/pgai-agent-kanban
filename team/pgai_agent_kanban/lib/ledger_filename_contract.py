"""
ledger_filename_contract.py — Single-source filename gate for BUG-/PRIORITY- ledger entries.

Both the filing-time high-water scan (team/pm-agent/lib/bug_scanner.py) and the
discovery scan-and-select layer (_disc_find_unhandled_items in
scripts/lib/discovery.sh) import from this module.  BUG- and PRIORITY- are
sibling ledger namespaces: same canonical shape, same defect classes, same
high-water arithmetic.  This module is where that shared contract lives so
neither consumer can drift from the other.

The canon (exactly one shape per prefix, matching discovery's historical
``expected_pattern``):

    <PREFIX>-NNNN[-YYYYMMDD]-<slug>.md

  - ``NNNN``     — exactly 4 digits, zero-padded.  Not lexically compared;
                   every consumer of the numeric field must parse it with
                   ``int()``.
  - ``YYYYMMDD`` — optional 8-digit date segment, permitted ONLY immediately
                   after the number (historical compatibility with the
                   dated long form some ledger entries used).
  - ``<slug>``   — kebab-case: first character alphanumeric, remainder
                   alphanumeric or hyphen.

Two malformation classes are diagnosed explicitly because they are the ones
weak models actually produce:

  - **date-first**    — e.g. ``PRIORITY-20260803-001-<slug>.md``.  The
                         TASK-ID convention (e.g. ``TESTER-20260803-001``)
                         bleeding into the ledger namespace.
  - **under-padded**  — e.g. ``PRIORITY-036-<slug>.md``.  Visually plausible,
                         arithmetically poisonous: a lexical comparison of
                         "036" against "0036" sorts backwards.

A third class, **over-padded** (5+ digit numeric field), is diagnosed for
completeness but has not been observed in production.

Which numbers are *taken* is a separate, looser rule than the contract: any
entry whose name starts with the prefix, a hyphen and exactly four digits
followed by a non-digit holds that number, whether or not the rest of the
name passes the contract (see :func:`ledger_taken_re`).  A BUG number is
also taken when an archived bug holds it: the directories whose entries
count are :func:`ledger_taken_dirs` — the live directory, plus the
project's archive ``bugs/`` for a live BUG ledger.  Both numbering
consumers — :func:`next_free_number` here and the atomic BUG-ID claim in
team/pm-agent/lib/bug_scanner.py — use both rules, so the remedy text and
the claim never disagree about the next free number.

Public API
----------
    ledger_filename_re(prefix, ignore_case=True) -> re.Pattern[str]
    ledger_taken_re(prefix)                     -> re.Pattern[str]
    ledger_taken_dirs(dir_path, prefix)          -> list[Path]
    classify_defect(name, prefix)                -> str | None
    next_free_number(dir_path, prefix)           -> int
    build_remedy(name, prefix, dir_path)         -> str
    suggest_valid_name(name, prefix, dir_path)   -> str

Structural guarantee: the filename pattern literal and the "taken" pattern
for BUG-/PRIORITY- ledger entries each appear in exactly one place — this
module.  Consumers import; they do not duplicate a local definition (the
historical loose ``{4,}`` pattern this replaces is what let date-first names
slip through the discovery gate).
"""

from __future__ import annotations

import re
from pathlib import Path

# ---------------------------------------------------------------------------
# Canonical shape components
# ---------------------------------------------------------------------------

_NUMBER_FIELD = r"[0-9]{4}"
_DATE_FIELD = r"[0-9]{8}"
_SLUG_FIELD = r"[a-z0-9][a-z0-9-]*"

# ---------------------------------------------------------------------------
# Defect classification constants
# ---------------------------------------------------------------------------

DEFECT_DATE_FIRST = "date-first"
DEFECT_UNDER_PADDED = "under-padded"
DEFECT_OVER_PADDED = "over-padded"
DEFECT_MALFORMED = "malformed"


def _normalize_prefix(prefix: str) -> str:
    """Return *prefix* upper-cased with any trailing hyphen stripped.

    Accepts both "BUG-" and "BUG" style inputs so callers do not need to
    remember which form to pass.
    """
    return prefix.rstrip("-").upper()


def ledger_filename_re(prefix: str, *, ignore_case: bool = True) -> re.Pattern[str]:
    """Return the compiled canonical filename regex for a ledger prefix.

    Args:
        prefix:      "BUG", "BUG-", "PRIORITY", or "PRIORITY-" (case-insensitive).
        ignore_case: True (the default, what discovery and the backlog scan
                     use) accepts any letter case, so a file already in a
                     ledger with an uppercase slug still passes.  False
                     requires the upper-case prefix and a lower-case slug
                     exactly as the canon spells them; intake uses it to
                     refuse a new name before it is filed.

    Returns:
        A compiled regex matching exactly the canonical
        ``<PREFIX>-NNNN[-YYYYMMDD]-<slug>.md`` shape.
    """
    prefix_u = re.escape(_normalize_prefix(prefix))
    return re.compile(
        rf"^{prefix_u}-{_NUMBER_FIELD}(?:-{_DATE_FIELD})?-{_SLUG_FIELD}\.md$",
        re.IGNORECASE if ignore_case else 0,
    )


def ledger_taken_re(prefix: str) -> re.Pattern[str]:
    """Return the compiled "number taken" regex for a ledger prefix.

    A name takes a ledger number when it starts with the prefix, a hyphen,
    exactly four digits and then a non-digit (or the end of the name).  The
    rest of the name does not matter: ``BUG-0002-v1.2.3-notes-count.md`` (e.g.)
    fails :func:`ledger_filename_re` yet still holds 0002, so no numbering
    helper may hand that number out again.  Exactly four digits
    keeps malformed shapes from poisoning the high-water mark: a date-first
    name (``BUG-20260803-001-slug.md``, e.g.) has a fifth digit after the
    first four, and an under-padded name (``BUG-37-slug.md``, e.g.) has
    fewer than four, so neither takes a number.

    Args:
        prefix: "BUG", "BUG-", "PRIORITY", or "PRIORITY-" (case-insensitive).

    Returns:
        A compiled, case-insensitive regex for use with ``.match()``.  Group 1
        is the four-digit number; parse it with ``int()``.
    """
    prefix_u = re.escape(_normalize_prefix(prefix))
    return re.compile(
        rf"^{prefix_u}-({_NUMBER_FIELD})(?![0-9])",
        re.IGNORECASE,
    )


def ledger_taken_dirs(dir_path: str | Path, prefix: str) -> list[Path]:
    """Return the directories whose entries hold numbers for the ledger at *dir_path*.

    The first entry is always *dir_path* itself.  For the BUG ledger, when
    *dir_path* is shaped ``<kanban_root>/projects/<project>/bugs``, the
    project's archive ``<kanban_root>/archive/<project>/bugs`` follows it:
    a number an archived bug holds is not free.  The archive is derived from
    *dir_path* alone, the way
    :func:`pgai_agent_kanban.archive.layout.archive_layout_for_category_dir`
    derives it, so a sandbox ledger only ever consults that sandbox's
    archive.  Any other shape (a single-project ``bugs/`` directly under the
    kanban root, a bare directory) and every other prefix — PRIORITY
    included — yields *dir_path* alone.

    Nothing touches the filesystem: the archive directory is listed whether
    or not it exists, and callers skip one that does not.  Callers only read
    these directories; claim locks and claim records belong to *dir_path*.

    Args:
        dir_path: The live ledger directory (bugs/ or priority/).
        prefix:   Ledger prefix ("BUG" or "PRIORITY", with or without
                  trailing "-").

    Returns:
        ``[Path(dir_path)]`` or ``[Path(dir_path), <archive bugs dir>]``.
    """
    live = Path(dir_path)
    if _normalize_prefix(prefix) != "BUG":
        return [live]
    # Imported here, not at module level: the archive package imports far
    # more than this contract module needs at import time.
    from pgai_agent_kanban.archive.layout import CATEGORY_BUGS, archive_layout_for_category_dir

    layout = archive_layout_for_category_dir(live, CATEGORY_BUGS)
    if layout is None:
        return [live]
    return [live, layout.bugs]


def classify_defect(name: str, prefix: str) -> str | None:
    """Return the defect class for a filename that fails the ledger gate.

    Args:
        name:   Bare filename (not a full path).
        prefix: Ledger prefix ("BUG" or "PRIORITY", with or without trailing "-").

    Returns:
        ``None`` if *name* actually satisfies :func:`ledger_filename_re`
        (i.e. the caller should not have needed a diagnosis).  Otherwise one
        of ``DEFECT_DATE_FIRST``, ``DEFECT_UNDER_PADDED``,
        ``DEFECT_OVER_PADDED``, or ``DEFECT_MALFORMED``.
    """
    if ledger_filename_re(prefix).match(name):
        return None

    prefix_u = re.escape(_normalize_prefix(prefix))

    # date-first: an 8-digit segment immediately after the prefix, itself
    # followed by a further numeric field (the "sequence" the model tacked
    # on after the date) — e.g. PRIORITY-20260803-001-<slug>.md.
    if re.match(rf"^{prefix_u}-{_DATE_FIELD}-[0-9]+-.+\.md$", name, re.IGNORECASE):
        return DEFECT_DATE_FIRST

    # under-padded: 1-3 digit numeric field where 4 are required.
    if re.match(rf"^{prefix_u}-[0-9]{{1,3}}-.+\.md$", name, re.IGNORECASE):
        return DEFECT_UNDER_PADDED

    # over-padded: 5+ digit numeric field.
    if re.match(rf"^{prefix_u}-[0-9]{{5,}}(?:-{_DATE_FIELD})?-.+\.md$", name, re.IGNORECASE):
        return DEFECT_OVER_PADDED

    return DEFECT_MALFORMED


def next_free_number(dir_path: str | Path, prefix: str) -> int:
    """Scan the ledger at *dir_path* for taken ``<prefix>-NNNN`` numbers and
    return the next free sequence number.

    A number is taken by the :func:`ledger_taken_re` rule: any entry whose
    name starts with the prefix, a hyphen, exactly four digits and then a
    non-digit holds that number, whether or not the rest of the name passes
    :func:`ledger_filename_re`.  ``BUG-0002-v1.2.3-notes-count.md`` (e.g.)
    therefore holds 0002, so the remedy never suggests a number a file in
    the directory already carries.  Every directory :func:`ledger_taken_dirs`
    names is scanned, so for a live BUG ledger a number held only by an
    archived bug is taken too.  Date-first, under-padded and
    over-padded names have no exactly-four-digit field and contribute no
    number, so they cannot poison the high-water mark.  The atomic BUG-ID
    claim in team/pm-agent/lib/bug_scanner.py applies the same rules, so both
    return the same next number for the same directory.  The 4-digit field
    is always parsed with ``int()`` (never compared as a string), so "0009"
    and "0036" in the same directory correctly yield 37, not a lexical
    artifact.

    Args:
        dir_path: Directory to scan (bugs/ or priority/). Missing or
                   non-directory paths contribute no number, so a missing
                   ledger with no archived bugs yields 1 (an empty ledger's
                   first slot).
        prefix:    Ledger prefix ("BUG" or "PRIORITY", with or without
                   trailing "-").

    Returns:
        The next free 1-based sequence number (int, not zero-padded).
    """
    taken_re = ledger_taken_re(prefix)

    highest = 0
    for d in ledger_taken_dirs(dir_path, prefix):
        if not d.is_dir():
            continue
        for entry in d.iterdir():
            m = taken_re.match(entry.name)
            if not m:
                continue
            n = int(m.group(1))
            if n > highest:
                highest = n
    return highest + 1


def build_remedy(name: str, prefix: str, dir_path: str | Path) -> str:
    """Build the prescriptive refusal message for a rejected ledger filename.

    Names the specific defect (date-first vs under-padded vs other) and the
    next free number, so the filer can retry with the corrected name in a
    single round trip. Never suggests auto-renaming — filing agents retry
    cheaply; renaming a file another process may still be writing is its own
    hazard.

    Args:
        name:     Bare filename that failed the ledger gate.
        prefix:   Ledger prefix ("BUG" or "PRIORITY", with or without
                  trailing "-").
        dir_path: Directory *name* was found in, used to compute the next
                  free number from the numbers its entries already take
                  (see :func:`next_free_number`).

    Returns:
        A one-line, human-actionable remedy string. Does not repeat *name*
        (callers already embed it in the surrounding "rejecting <name>: ..."
        log line).
    """
    prefix_u = _normalize_prefix(prefix)
    defect = classify_defect(name, prefix)
    next_free = next_free_number(dir_path, prefix)
    next_id = f"{prefix_u}-{next_free:04d}"

    if defect == DEFECT_DATE_FIRST:
        return (
            f"ledger names are number-first; task keys use dates, ledger "
            f"records do not. Expected {prefix_u}-NNNN-<slug>; next free "
            f"number is {next_id}."
        )

    if defect == DEFECT_UNDER_PADDED:
        m = re.match(rf"^{re.escape(prefix_u)}-([0-9]{{1,3}})-.+\.md$", name, re.IGNORECASE)
        raw_num = m.group(1) if m else "?"
        try:
            padded_guess = f"{prefix_u}-{int(raw_num):04d}"
        except ValueError:
            padded_guess = f"{prefix_u}-????"
        return f"'{raw_num}' is under-padded; did you mean {padded_guess}? " f"Next free number is {next_id}."

    if defect == DEFECT_OVER_PADDED:
        return (
            f"numeric field is not exactly 4 digits (expected "
            f"{prefix_u}-NNNN-<slug>); next free number is {next_id}."
        )

    # DEFECT_MALFORMED or anything unclassified.
    return (
        f"malformed filename (expected pattern: {prefix_u}-NNNN-<slug>.md, "
        f"optionally {prefix_u}-NNNN-YYYYMMDD-<slug>.md); next free number "
        f"is {next_id}."
    )


def suggest_valid_name(name: str, prefix: str, dir_path: str | Path) -> str:
    """Return a contract-valid ``<PREFIX>-NNNN-<slug>.md`` name near *name*.

    Keeps the name's own four-digit number when it has one, otherwise uses
    :func:`next_free_number` for *dir_path*; the slug is the rest of the name
    (any leading numeric fields dropped) lower-cased, with every run of
    characters outside ``[a-z0-9]`` turned into one hyphen, or ``example``
    when nothing is left.  ``BUG-37-Under_Padded.md`` (e.g.) becomes
    ``BUG-<next free>-under-padded.md``.  Used to make a refusal's remedy or
    a quarantine's recovery hint name a file the ledger gate accepts; nothing
    is renamed here.

    Args:
        name:     Bare filename, valid or not.
        prefix:   Ledger prefix ("BUG" or "PRIORITY", with or without
                  trailing "-").
        dir_path: The ledger directory the next free number is read from.

    Returns:
        A name :func:`ledger_filename_re` matches, read case-sensitively.
    """
    prefix_u = _normalize_prefix(prefix)
    stem = name[:-3] if name.lower().endswith(".md") else name
    if stem.upper().startswith(prefix_u + "-"):
        stem = stem[len(prefix_u) + 1 :]
    m = re.match(r"([0-9]{4})(?:-|$)", stem)
    number = int(m.group(1)) if m else 0
    if number == 0:
        number = next_free_number(dir_path, prefix_u)
    words = re.sub(r"^(?:[0-9]+(?:-|$))+", "", stem)
    slug = re.sub(r"[^a-z0-9]+", "-", words.lower()).strip("-") or "example"
    return f"{prefix_u}-{number:04d}-{slug}.md"
