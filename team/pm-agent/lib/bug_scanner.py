"""lib/bug_scanner.py — Scan bugs/ directory and sync bug_backlog.md cache.

The bugs/ directory is the source of truth for bug reports. bug_backlog.md is
a derived cache that PM updates to reflect directory contents. This module
provides the scanning and sync utilities.

Public API
----------
    scan_bugs_directory(bugs_dir)           -> list[dict]
    get_bundled_bug_ids(bug_backlog_path)   -> set[str]
    get_open_bug_ids(bug_backlog_path)      -> set[str]
    update_bug_backlog_cache(bugs_dir, bug_backlog_path) -> None
    get_unbundled_bugs(bugs_dir, bug_backlog_path)       -> list[dict]
    claim_next_bug_id(bugs_dir, slug, claimed_by=None, preferred_num=None)
                                            -> tuple[str, Path, Path]
    release_bug_id_claim(lock_path)         -> None
    detect_duplicate_bug_ids(bugs_dir)      -> list[int]
    BugNumbersExhausted                     the claim's refusal past BUG-NNNN 999999
"""

import os
import re
import shlex
import sys
import warnings
from datetime import datetime, UTC
from pathlib import Path

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

# Matches BUG-NNNN-slug filenames. Excludes BUG-TEMPLATE and README.
# This is intentionally the loose "looks like a bug file" pattern used to
# enumerate candidates for the backlog cache — it is NOT the filing-time
# numbering rule. See _BUG_TAKEN_RE below for the rule used by the
# high-water scan.
_BUG_FILE_RE = re.compile(r"^(BUG-\d{4,}-.+)\.md$", re.IGNORECASE)

# Matches only the numeric prefix of a BUG-NNNN-* file (4 or more digits).
_BUG_NUM_RE = re.compile(r"^BUG-(\d{4,})-", re.IGNORECASE)

# Lock file pattern written during atomic BUG-ID claims.
_CLAIM_LOCK_RE = re.compile(r"^\.claim-(\d{4,})\.lock$")

# ---------------------------------------------------------------------------
# Gate-valid BUG filename pattern, sourced from the single-source
# ledger_filename_contract module shared with discovery.sh's scan-and-select
# layer.  The strict contract governs discovery and backlog enumeration; it
# does NOT decide which numbers claim_next_bug_id treats as taken.
#
# The claim's "taken" rule is _BUG_TAKEN_RE below, imported from the same
# contract module (ledger_taken_re) so the claim and discovery's remedy text
# agree on the next free number: every entry in the bugs directory whose
# name starts with BUG- followed by a number field (four zero-padded digits,
# or five or six digits with no leading zero) occupies that number, whether
# or not the rest of the name passes the contract (a slug with dots,
# uppercase letters or no .md suffix still holds its number), so
# the claim never hands out a number a visible file already carries.  The
# entries that count are those of every directory ledger_taken_dirs names:
# the live bugs directory and, for <root>/projects/<project>/bugs, the
# project's archive bugs directory, so a number an archived bug holds is
# never handed out either.
# The number field keeps malformed shapes from poisoning the next-number
# arithmetic: a date-first name (e.g. BUG-20260803-001-slug.md) has eight
# digits, more than the field's six, and an under-padded name (e.g.
# BUG-37-slug.md, an example) has fewer than four, so neither contributes a number.
# _BUG_FILE_RE above stays loose on purpose: it drives backlog cache
# enumeration, a separate concern from filing-time numbering safety.
# ---------------------------------------------------------------------------


def _resolve_ledger_filename_re():
    """Return ``ledger_filename_re`` from the shared contract module, or ``None``.

    Tries the normal import first (works when the package is already on
    ``sys.path``, e.g. via an editable install).  Falls back to
    self-locating ``team/`` relative to this file's own path — "each tree
    finds itself" (never assume an external caller pre-populated sys.path).
    """
    try:
        from pgai_agent_kanban.lib.ledger_filename_contract import ledger_filename_re

        return ledger_filename_re
    except ImportError:
        pass
    try:
        _team_root = str(Path(__file__).resolve().parents[2])  # team/pm-agent/lib -> team/
        if _team_root not in sys.path:
            sys.path.insert(0, _team_root)
        from pgai_agent_kanban.lib.ledger_filename_contract import ledger_filename_re

        return ledger_filename_re
    except ImportError:
        return None


_ledger_filename_re = _resolve_ledger_filename_re()
if _ledger_filename_re is not None:
    _BUG_GATE_RE = _ledger_filename_re("BUG")
else:
    # Fallback definition when the package is not importable (e.g. a test
    # environment without a full install).  Kept byte-identical to
    # ledger_filename_contract.py's canonical BUG pattern.
    _BUG_GATE_RE = re.compile(
        r"^BUG-(?:[0-9]{4}|[1-9][0-9]{4,5})(?:-[0-9]{8})?-[a-z0-9][a-z0-9-]*\.md$", re.IGNORECASE
    )

# The closed states every reader shares (done, wont-do, duplicate; the
# retired "superseded" reads as wont-do) and the needs-operator state. The
# package root is on sys.path by now (see _resolve_ledger_filename_re above).
from pgai_agent_kanban.lib.terminal_states import (  # noqa: E402
    NEEDS_OPERATOR_STATE,
    TERMINAL_STATES,
    canonical_state,
)

# Which names occupy a BUG number — the shared ledger "taken" rule (see the
# block above _resolve_ledger_filename_re).  Group 1 is the number field.
from pgai_agent_kanban.lib.ledger_filename_contract import (  # noqa: E402
    NUMBER_MAX as _BUG_NUMBER_MAX,
    ledger_taken_dirs,
    ledger_taken_re,
)
from pgai_agent_kanban.ops.errors import ContractError  # noqa: E402

# The one markdown section reader, and the shared bug-file Status reader
# built on it (first token of the value, lowercased; "open" when absent).
from pgai_agent_kanban.task_status import read_section  # noqa: E402
from pgai_agent_kanban.env import resolve_kanban_root_or_default as _resolve_kanban_root  # noqa: E402
from pgai_agent_kanban.lib.bug_filing import read_status as _read_bug_status  # noqa: E402

_BUG_TAKEN_RE = ledger_taken_re("BUG")


# Excluded filenames (compared case-insensitively)
_EXCLUDED_NAMES = {"BUG-TEMPLATE.md", "README.md"}

# Maximum retry attempts for claim_next_bug_id before giving up.
_CLAIM_MAX_RETRIES = 256

#: Machine key of the claim's refusal when the next number would pass
#: BUG-NNNN 999999, the highest number the ledger filename contract accepts.
BUG_NUMBERS_EXHAUSTED = "bug_claim.numbers_exhausted"


class BugNumbersExhausted(ContractError, RuntimeError):
    """The claim refused: the next BUG number would pass ``NUMBER_MAX``.

    A ``ContractError``: ``str()`` of the exception is the three-line
    dual-channel block and ``error``, ``message`` and ``remedy`` hold its
    fields.  Also a ``RuntimeError``, so every caller that already handles a
    failed claim handles this one too.
    """

# Durable per-bugs-dir provenance ledger claim_next_bug_id appends to on every
# successful claim -- see _record_bug_claim below. A dotfile sitting beside
# the bug reports themselves, never a bug report's own content, so it needs
# no ledger-filename-gate handling and is invisible to the BUG-NNNN scans
# above.
_CLAIM_LOG_FILENAME = ".bug-claims.log"

# Env var an agent's own wake dispatch exports naming the task currently
# running in that session (team/scripts/lib/wake_driver_invoke.sh). Read as
# the default claimant identity when a caller does not name itself
# explicitly via claim_next_bug_id's own claimed_by argument.
_TASK_ID_ENV_VAR = "PGAI_TASK_ID"

# Extracts severity from **Severity:** field — liberal whitespace handling.
_SEVERITY_RE = re.compile(
    r"\*\*Severity:\*\*\s*(.+)",
    re.IGNORECASE,
)

# Matches a backlog entry line: "- [x] BUG-ID" or "- [ ] BUG-ID"
# Group 1: checkbox content (x or space), Group 2: bug ID
_BACKLOG_ENTRY_RE = re.compile(
    r"^\s*-\s+\[([x ])\]\s+(BUG-\S+)",
    re.IGNORECASE,
)


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


def _extract_summary(text: str) -> str:
    """Return the first non-empty content line under the ## Symptom heading.

    The section is read by task_status.read_section (any letter case); its
    first non-empty line that is not a '#' heading is returned. Returns an
    empty string when the heading is absent or the section has no such line.
    """
    body = read_section(text, "Symptom") or ""
    for line in body.splitlines():
        stripped = line.strip()
        if stripped and not stripped.startswith("#"):
            return stripped
    return ""


def _extract_severity(text: str) -> str:
    """Return the severity value from **Severity:** field, or empty string."""
    m = _SEVERITY_RE.search(text)
    if m:
        return m.group(1).strip()
    return ""


def _is_excluded(filename: str) -> bool:
    """Return True if the filename should be excluded from bug scanning."""
    return filename in _EXCLUDED_NAMES


# The normalized ## Status value of a bug file's text: the lowercase first
# token ('open', 'running', 'done', etc.), or 'open' when the heading is
# absent or carries no value.
_extract_status = _read_bug_status


def _extract_resolved_by(text: str) -> str:
    """Return the content of the ## Resolved By section, stripped of whitespace.

    Captures everything between the '## Resolved By' heading and the next
    line starting '##' (a ### subheading included) or the end of file, read
    through ``task_status.read_section``.  The heading matches in any letter
    case and with any run of blanks around its words.  Returns an empty
    string if the section is absent or contains only whitespace /
    placeholder-style lines.

    A non-empty return value means the field has been filled in with at least
    one substantive (non-blank, non-placeholder) token.  Callers should check
    ``bool(_extract_resolved_by(text))`` to decide whether the field is
    populated.
    """
    body = read_section(text, "Resolved By", free_spacing=True, end_at_subheading=True)
    return body or ""


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def resolve_bugs_dir(bugs_dir: str | None = None) -> str:
    """Resolve the bugs directory path.

    Parameters
    ----------
    bugs_dir:
        Explicit bugs directory path. If provided, returned as-is.
        If None, ``<root>/bugs`` where the root is PGAI_PROJECT_ROOT, else
        PGAI_AGENT_KANBAN_ROOT_PATH. There is no fixed fallback root.

    Returns
    -------
    str
        Path to the bugs directory.

    Raises
    ------
    RuntimeError
        When no directory is given and neither variable is set, with the
        shared ``pgai_agent_kanban.env`` fail-loud message; no path under
        ``HOME`` is ever returned.
    """
    if bugs_dir:
        return bugs_dir
    project_root = os.environ.get("PGAI_PROJECT_ROOT") or _resolve_kanban_root()
    return str(Path(project_root) / "bugs")


def scan_bugs_directory(bugs_dir: str) -> list:
    """Scan bugs/ directory for BUG-*.md files.

    Reads each BUG-NNNN-*.md file (excluding BUG-TEMPLATE.md and README.md)
    and extracts metadata from its contents.

    Parameters
    ----------
    bugs_dir:
        Path to the bugs/ directory to scan.

    Returns
    -------
    list[dict]
        Sorted (by bug ID) list of dicts with keys:
          - id       : bug ID slug, e.g. "BUG-0078-pm-bug-scanning"
          - file     : absolute path to the bug file (str)
          - summary  : first non-empty line from ## Symptom section
          - severity : value from **Severity:** field, or "" if absent
    """
    bugs_path = Path(bugs_dir)
    results = []

    for entry in bugs_path.iterdir():
        if not entry.is_file():
            continue
        filename = entry.name
        if _is_excluded(filename):
            continue
        m = _BUG_FILE_RE.match(filename)
        if not m:
            continue
        bug_id = m.group(1)
        text = entry.read_text(encoding="utf-8")
        results.append(
            {
                "id": bug_id,
                "file": str(entry.resolve()),
                "summary": _extract_summary(text),
                "severity": _extract_severity(text),
            }
        )

    results.sort(key=lambda d: d["id"])
    return results


def get_bundled_bug_ids(bug_backlog_path: str) -> set:
    """Read bug_backlog.md and return the set of bug IDs marked [x].

    Parameters
    ----------
    bug_backlog_path:
        Path to the bug_backlog.md file.

    Returns
    -------
    set[str]
        Bug IDs (e.g. "BUG-0078-pm-bug-scanning") whose checkbox is [x].
        Returns empty set if the file does not exist.
    """
    path = Path(bug_backlog_path)
    if not path.exists():
        return set()
    bundled = set()
    for line in path.read_text(encoding="utf-8").splitlines():
        m = _BACKLOG_ENTRY_RE.match(line)
        if m and m.group(1).lower() == "x":
            bundled.add(m.group(2))
    return bundled


def get_open_bug_ids(bug_backlog_path: str) -> set:
    """Read bug_backlog.md and return the set of bug IDs marked [ ] (open).

    Parameters
    ----------
    bug_backlog_path:
        Path to the bug_backlog.md file.

    Returns
    -------
    set[str]
        Bug IDs whose checkbox is [ ] (space). Returns empty set if the file
        does not exist.
    """
    path = Path(bug_backlog_path)
    if not path.exists():
        return set()
    open_ids = set()
    for line in path.read_text(encoding="utf-8").splitlines():
        m = _BACKLOG_ENTRY_RE.match(line)
        if m and m.group(1) == " ":
            open_ids.add(m.group(2))
    return open_ids


def update_bug_backlog_cache(bugs_dir: str, bug_backlog_path: str) -> None:
    """Sync bug_backlog.md to reflect the current bugs/ directory contents.

    The checkbox state is derived exclusively from each bug file's
    ## Status field:

    - ## Status: running  →  [x]  (bundled into an RC, in flight -- or
                                   carried: every bundle listing it closed
                                   with it unfixed, and the next discovery
                                   pass converts it to needs-operator
                                   rather than bundling it again)
    - ## Status: needs-operator → [x]  (waiting on an operator-inbox
                                   answer; answering sets it back to open)
    - ## Status: done     →  [x]  (already shipped; only when ## Resolved By
                                   is populated — see below)
    - ## Status: wont-do  →  [x]  (closed without a fix; any closed state
                                   other than done, from
                                   lib.terminal_states -- wont-do,
                                   duplicate -- with the retired
                                   "superseded" read as wont-do)
    - ## Status: open     →  [ ]  (needs bundling)
    - ## Status absent    →  [ ]  (treat missing as open)

    Resolution gate for ``done`` bugs
    ----------------------------------
    A bug with ``## Status: done`` MUST also have a populated ``## Resolved By``
    section to be treated as done-eligible.  If the section is absent or empty,
    the bug is excluded from the done path: a ``UserWarning`` is emitted (so the
    discovery pipeline can surface it as a log warning) and the bug is written as
    ``[ ]`` (open) so that the next cycle still sees it as unresolved.  The
    scanner does **not** raise an exception — ``done`` bugs without this field
    are written as ``[ ]`` (open) so the next cycle still sees them as unresolved.

    This overrides any prior cache marker state.  A file whose cache entry
    was [x] but whose Status has been reset to 'open' will be written back
    as [ ] so that discovery picks it up on the next run.

    - Bugs no longer present in bugs/ directory are removed from the cache.

    The file is created (with a header) if it does not already exist.

    Parameters
    ----------
    bugs_dir:
        Path to the bugs/ directory (source of truth).
    bug_backlog_path:
        Path to the bug_backlog.md cache file to update.
    """
    backlog_path = Path(bug_backlog_path)

    # Collect current bug IDs from directory (source of truth).
    # The file path is needed so we can read Status from the file content.
    dir_bugs = scan_bugs_directory(bugs_dir)
    bugs_path = Path(bugs_dir)

    # Build new entry list in sorted order, only for bugs in directory.
    # Derive checkbox from file Status — cache prior state is NOT consulted.
    lines = ["# Bug Backlog\n", "\n", "## Queue\n", "\n"]
    for bug in dir_bugs:
        bid = bug["id"]
        file_path = Path(bug["file"])
        try:
            text = file_path.read_text(encoding="utf-8")
        except OSError:
            # File vanished between scan and read — skip safely
            continue
        status = _extract_status(text)
        if status == "done":
            # Enforce resolution attribution: done bugs must have ## Resolved By
            # populated.  Emit a warning and skip to open treatment when absent.
            resolved_by = _extract_resolved_by(text)
            if not resolved_by:
                warnings.warn(
                    f"Bug {bid!r} has ## Status: done but ## Resolved By is "
                    f"absent or empty in {str(file_path)!r}. "
                    f"Populate ## Resolved By with the closing CODER task ID "
                    f"(e.g. CODER-YYYYMMDD-NNN-fix-bug-XXXX) or a manual "
                    f"hotfix note before treating this bug as closed. "
                    f"Skipping from done-eligible path.",
                    UserWarning,
                    stacklevel=2,
                )
                checkbox = " "
            else:
                checkbox = "x"
        elif status == "running" or canonical_state(status) == NEEDS_OPERATOR_STATE:
            # In flight, carried (discovery converts it), or waiting on an
            # operator answer: none of them is pending for a bundle.
            checkbox = "x"
        elif canonical_state(status) in TERMINAL_STATES:
            # Closed without a fix (wont-do, or the retired "superseded"):
            # never offered for bundling again.
            checkbox = "x"
        else:
            # 'open' or any unrecognised value → treat as open
            checkbox = " "
        lines.append(f"- [{checkbox}] {bid}\n")

    backlog_path.parent.mkdir(parents=True, exist_ok=True)
    backlog_path.write_text("".join(lines), encoding="utf-8")

    # Retain reference to silence F841 linters on older toolchains
    _ = bugs_path


def get_unbundled_bugs(bugs_dir: str, bug_backlog_path: str) -> list:
    """Return bugs from the directory whose ## Status is 'open' (or absent).

    'running' bugs (in flight, or carried and awaiting discovery's
    conversion), 'needs-operator' bugs and closed bugs are left out (see
    update_bug_backlog_cache).

    Calls update_bug_backlog_cache as a side effect so the cache is
    regenerated from file Status fields before being read.  A bug whose cache
    entry was previously [x] but whose file Status has since been reset to
    'open' will appear in the returned list after this call.

    Parameters
    ----------
    bugs_dir:
        Path to the bugs/ directory (source of truth).
    bug_backlog_path:
        Path to the bug_backlog.md cache file.

    Returns
    -------
    list[dict]
        Bugs from bugs_dir whose ## Status is 'open' (or absent). Each dict
        has keys: id, file, summary, severity.
    """
    update_bug_backlog_cache(bugs_dir, bug_backlog_path)
    bundled = get_bundled_bug_ids(bug_backlog_path)
    all_bugs = scan_bugs_directory(bugs_dir)
    return [b for b in all_bugs if b["id"] not in bundled]


# ---------------------------------------------------------------------------
# Atomic BUG-ID claim
# ---------------------------------------------------------------------------


def _archived_bug_dirs(bugs_dir: Path) -> list:
    """Return the archive directories whose bug files hold numbers for bugs_dir.

    For a live ``<root>/projects/<project>/bugs`` this is that root's
    ``archive/<project>/bugs`` when it exists (``ledger_taken_dirs``, the
    shared rule ``next_free_number`` also applies); for any other shape it is
    empty, so a single-project or bare bugs directory is scanned alone.  The
    archive is only read: claim locks and the claim log stay in bugs_dir.
    """
    return [d for d in ledger_taken_dirs(bugs_dir, "BUG")[1:] if d.is_dir()]


def _scan_highest_bug_num(bugs_dir: Path) -> int:
    """Scan bugs_dir for the highest BUG number already taken, counting both
    bug-file names and any active .claim-NNNN.lock files, plus the bug-file
    names in the project's archive (``_archived_bug_dirs``).  Returns 0 if
    no directory holds a name that takes a number.

    Both committed bug files and in-flight claim lock files are considered so
    that a concurrent claimer who has locked but not yet written the final file
    is still visible.  Archived bug files count because a number an archived
    bug holds is not free; the archive holds no claim locks.

    A name takes a number when it starts with ``BUG-`` followed by a number
    field (four zero-padded digits, or five or six digits with no leading
    zero) and then a non-digit (_BUG_TAKEN_RE, the shared
    ``ledger_taken_re`` rule from ledger_filename_contract).  The rest of the name
    does not matter: a name that fails the strict ledger filename contract,
    such as ``BUG-0002-v1.2.3-notes-count.md`` (e.g.), still occupies 0002,
    so the claim never returns a number a file in the directory already
    starts with.  Names without a valid number field contribute nothing: a
    date-first ``BUG-20260803-001-*.md`` (e.g.) must never poison the
    high-water mark with its 8-digit date, and an under-padded
    ``BUG-37-*.md`` (e.g.) carries no number field at all.  The number field
    is always parsed with ``int()`` (never compared as a string).
    """
    highest = 0
    for entry in bugs_dir.iterdir():
        # Names starting BUG-<number field> take their number.
        m = _BUG_TAKEN_RE.match(entry.name)
        if m:
            n = int(m.group(1))
            if n > highest:
                highest = n
            continue
        # Check .claim-NNNN.lock files (in-flight claims from concurrent callers)
        m2 = _CLAIM_LOCK_RE.match(entry.name)
        if m2:
            n = int(m2.group(1))
            if n > highest:
                highest = n
    for archived in _archived_bug_dirs(bugs_dir):
        for entry in archived.iterdir():
            m = _BUG_TAKEN_RE.match(entry.name)
            if m and int(m.group(1)) > highest:
                highest = int(m.group(1))
    return highest


def _bug_num_taken_by_name(bugs_dir: Path, num: int) -> bool:
    """Return True when an entry other than a claim lock in bugs_dir, or a
    bug file in the project's archive (``_archived_bug_dirs``), takes BUG
    number *num* (the shared ``ledger_taken_re`` rule, _BUG_TAKEN_RE).

    ``claim_next_bug_id`` asks this after it has created the lock for a
    number, so a file that landed between its scan and its lock is seen: a
    claimer that wrote its file and released the same lock in that window
    leaves no lock behind, only the file.
    """
    for directory in [bugs_dir, *_archived_bug_dirs(bugs_dir)]:
        for entry in directory.iterdir():
            m = _BUG_TAKEN_RE.match(entry.name)
            if m and int(m.group(1)) == num:
                return True
    return False


def _try_claim_num(bugs_path: Path, num: int) -> "Path | None":
    """Claim BUG number *num* in bugs_path, or return None when it is taken.

    Creates ``.claim-NNNN.lock`` with ``O_CREAT | O_EXCL`` (atomic on any
    POSIX filesystem), then checks that no entry already carries the
    number, live or archived (``_bug_num_taken_by_name``).  Returns the lock
    path on success; on failure leaves no lock of its own behind.
    """
    lock_path = bugs_path / f".claim-{num:04d}.lock"
    # os.open is used directly because pathlib.Path.open does not expose
    # O_EXCL.  FileExistsError means another caller holds this number.
    try:
        fd = os.open(str(lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
        os.close(fd)
    except FileExistsError:
        return None
    if _bug_num_taken_by_name(bugs_path, num):
        release_bug_id_claim(lock_path)
        return None
    return lock_path


def _record_bug_claim(bugs_path: Path, bug_id: str, claimed_by: str) -> None:
    """Append one durable provenance line to ``<bugs_dir>/.bug-claims.log`` for
    a successful ``claim_next_bug_id`` call: a UTC timestamp, the claimed
    ``bug_id``, and the claiming session's identity.

    This is the record a bug file's own ``Source Task`` header cannot be
    trusted to be on its own -- a header is whatever the filer chose to
    write into the content, while this line is written by the claiming
    function itself at the moment of creation, from the caller's own
    identity rather than from anything the filer's content composed later.
    A mismatch between the two is now detectable by comparing this ledger
    against a bug file's own header, rather than inferred from file mtimes
    and wake-log timing the way an earlier investigation had to.

    Best-effort: a write failure here (read-only filesystem, permissions)
    must never turn a successful bug-ID claim into a failed one, so any
    ``OSError`` is swallowed silently. The claim itself already succeeded
    by the time this is called; the provenance line is additive evidence,
    not a precondition for filing.
    """
    timestamp = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S+00:00")
    line = f"{timestamp}\t{bug_id}\t{claimed_by}\n"
    try:
        with open(bugs_path / _CLAIM_LOG_FILENAME, "a", encoding="utf-8") as handle:
            handle.write(line)
    except OSError:
        pass


def _refuse_numbers_exhausted(bugs_dir: str) -> None:
    """Raise :class:`BugNumbersExhausted` for *bugs_dir*; nothing is written."""
    message = (
        f"claim_next_bug_id: the highest BUG number taken in {bugs_dir} (live or archived) is "
        f"BUG-{_BUG_NUMBER_MAX}, the highest number the ledger filename contract accepts, so no "
        "next number can be handed out and nothing was claimed"
    )
    remedy = f"ls -1 -- {shlex.quote(str(bugs_dir))} | sort -V | tail -n 5"
    # BLOCK-WORTHY (docs/blocking-site-census.md): an invariant by design --
    # a number past BUG-NNNN 999999 fails the ledger filename contract, so filing
    # under it would quarantine or overwrite a bug.  Refused before any lock.
    # CENSUS-ANCHOR: bug-scanner-numbers-exhausted-01
    raise BugNumbersExhausted(BUG_NUMBERS_EXHAUSTED, message, remedy)


def claim_next_bug_id(bugs_dir: str, slug: str, claimed_by: str = None, preferred_num: int = None) -> tuple:
    """Atomically claim a free BUG-NNNN slot and return the claimed bug file
    path along with a lock path that the caller must release.

    By default the slot is the next one above the highest number taken.
    With ``preferred_num`` the claim tries that number first and takes it
    when it is free; when it is taken (a file carries it, or another caller
    holds its lock) the claim falls back to the next free number above the
    highest, exactly as without it.

    A number is taken when a file in ``bugs_dir`` carries it, when another
    caller holds its lock, or — for a live ``<root>/projects/<project>/bugs``
    — when a bug file in that root's ``archive/<project>/bugs`` carries it,
    so a claim never returns an archived bug's number.  The archive is only
    read; the lock and the claim log are written in ``bugs_dir`` alone.

    This function uses POSIX ``O_CREAT | O_EXCL`` semantics to create a
    ``.claim-NNNN.lock`` sentinel file, which is atomic on any POSIX filesystem.
    If two callers race, exactly one wins each numeric slot and the other
    automatically increments to the next slot.  After creating the lock the
    claim checks once more that no entry carries the number, so a file a
    racing caller wrote (and whose lock it already released) between this
    caller's scan and its lock is never handed out a second time.

    Workflow for the caller
    -----------------------
    1. Call ``claim_next_bug_id(bugs_dir, slug)`` → ``(bug_id, bug_path, lock_path)``
    2. Write bug file content to ``bug_path``.
    3. Call ``release_bug_id_claim(lock_path)`` to remove the sentinel.

    The caller **must** call ``release_bug_id_claim`` after writing the bug file
    (or on error).  Stale lock files left by crashed callers do not break future
    claims because they merely cause the claimer to skip that slot; however they
    do permanently consume a BUG number.  Always use a try/finally guard::

        bug_id, bug_path, lock_path = claim_next_bug_id(bugs_dir, "my-slug")
        try:
            bug_path.write_text(content, encoding="utf-8")
        finally:
            release_bug_id_claim(lock_path)

    Parameters
    ----------
    bugs_dir:
        Path to the bugs/ directory.  Must exist.
    slug:
        Kebab-case slug for the bug file name, e.g. ``"my-new-bug"``.
        Do not include the ``BUG-NNNN-`` prefix or the ``.md`` extension.
        Everything after ``BUG-NNNN-`` is kept as given, so a dated name's
        ``YYYYMMDD-my-new-bug`` passes through unchanged.
    claimed_by:
        Identity of the claiming session, recorded verbatim into the
        durable provenance ledger (see ``_record_bug_claim``). When omitted
        (the default, preserving every existing two-argument call site),
        falls back to the ``PGAI_TASK_ID`` environment variable an agent's
        own wake dispatch exports for the duration of its session, and
        finally to the literal string ``"unknown"`` when neither is
        available -- an automated filer invoked outside any task session
        (a gated-runner hook, a cron-triggered sweep) should pass its own
        fixed identity here explicitly rather than relying on the fallback.
    preferred_num:
        The number to claim when it is free, e.g. ``10`` for ``BUG-0010``
        (an integer from 1 to 999999).  ``None`` (the default) claims the
        next number above the highest taken, live or archived.

    Returns
    -------
    tuple[str, Path, Path]
        ``(bug_id, bug_path, lock_path)`` where:
        - ``bug_id``   — the claimed identifier, e.g. ``"BUG-0044"``
        - ``bug_path`` — the path where the caller should write the bug file,
                         e.g. ``bugs_dir/BUG-0044-my-new-bug.md``
        - ``lock_path`` — the lock sentinel path; caller passes to
                          ``release_bug_id_claim`` when done.

    Raises
    ------
    FileNotFoundError
        If ``bugs_dir`` does not exist.
    ValueError
        If ``preferred_num`` is not an integer from 1 to 999999.
    BugNumbersExhausted
        If the next number above the highest taken would pass BUG-NNNN 999999,
        the highest number the ledger filename contract accepts.  No lock
        is written.
    RuntimeError
        If no free slot is found within ``_CLAIM_MAX_RETRIES`` attempts
        (indicates a serious filesystem or concurrency anomaly).
    """
    bugs_path = Path(bugs_dir)
    if not bugs_path.is_dir():
        raise FileNotFoundError(f"claim_next_bug_id: bugs directory does not exist: {bugs_dir!r}")
    if preferred_num is not None and (
        isinstance(preferred_num, bool)
        or not isinstance(preferred_num, int)
        or not 1 <= preferred_num <= _BUG_NUMBER_MAX
    ):
        raise ValueError(
            f"claim_next_bug_id: preferred_num must be an integer from 1 to {_BUG_NUMBER_MAX} "
            f"(the NNNN of BUG-NNNN), got {preferred_num!r}"
        )

    claimed_num = None
    lock_path = None
    if preferred_num is not None:
        lock_path = _try_claim_num(bugs_path, preferred_num)
        if lock_path is not None:
            claimed_num = preferred_num

    if claimed_num is None:
        for _attempt in range(_CLAIM_MAX_RETRIES):
            # Compute the next candidate number from the current highest.
            # We re-scan on every attempt so that we see files written by
            # racing callers since the previous attempt.
            candidate_num = _scan_highest_bug_num(bugs_path) + 1
            if candidate_num > _BUG_NUMBER_MAX:
                _refuse_numbers_exhausted(bugs_dir)
            lock_path = _try_claim_num(bugs_path, candidate_num)
            if lock_path is not None:
                claimed_num = candidate_num
                break
            # Another caller beat us to this slot.  Re-scan and try again.

    if claimed_num is None:
        raise RuntimeError(
            f"claim_next_bug_id: could not claim a free BUG-NNNN slot after "
            f"{_CLAIM_MAX_RETRIES} attempts in {bugs_dir!r}. "
            f"Inspect the directory for stale .claim-*.lock files or excessive "
            f"concurrent writers."
        )

    bug_id = f"BUG-{claimed_num:04d}"
    bug_path = bugs_path / f"{bug_id}-{slug}.md"

    # Claim is ours. Record who claimed it before returning, so the
    # claim is durably attributable even if the caller never gets as
    # far as writing bug_path's content (see _record_bug_claim).
    _claimant = claimed_by or os.environ.get(_TASK_ID_ENV_VAR) or "unknown"
    _record_bug_claim(bugs_path, bug_id, _claimant)

    # Return immediately — do not write the bug file here.  The caller
    # writes the content and then calls release_bug_id_claim().
    return (bug_id, bug_path, lock_path)


def release_bug_id_claim(lock_path) -> None:
    """Remove the .claim-NNNN.lock sentinel created by ``claim_next_bug_id``.

    Safe to call even if the lock file has already been removed (e.g. after a
    crash recovery).  The caller is responsible for calling this after writing
    the bug file content (or in a finally block on error).

    Parameters
    ----------
    lock_path:
        ``pathlib.Path`` or str — the lock path returned by
        ``claim_next_bug_id``.
    """
    try:
        Path(lock_path).unlink()
    except FileNotFoundError:
        pass  # Already gone — that's fine.


# ---------------------------------------------------------------------------
# Collision detection
# ---------------------------------------------------------------------------


def detect_duplicate_bug_ids(bugs_dir: str) -> list:
    """Scan bugs_dir for files that share the same numeric BUG-NNNN prefix.

    A collision occurs when two or more ``BUG-NNNN-*.md`` files in the same
    directory share the same 4-digit (or longer) numeric prefix.  This should
    not happen if all bug files are created via ``claim_next_bug_id``, but may
    occur when files were created out-of-band or when a claim lock was not
    properly cleaned up.

    Emits a ``warnings.warn`` (category ``UserWarning``) for each colliding
    number found so that callers such as the discovery pipeline can surface
    these as log warnings without raising an exception.

    Parameters
    ----------
    bugs_dir:
        Path to the bugs/ directory to inspect.

    Returns
    -------
    list[int]
        Sorted list of numeric BUG IDs for which duplicates were detected.
        Empty list if no collisions exist.
    """
    bugs_path = Path(bugs_dir)
    if not bugs_path.is_dir():
        return []

    # Map numeric prefix -> list of filenames that claim it
    num_to_files: dict = {}
    for entry in bugs_path.iterdir():
        if not entry.is_file():
            continue
        m = _BUG_NUM_RE.match(entry.name)
        if not m:
            continue
        n = int(m.group(1))
        num_to_files.setdefault(n, []).append(entry.name)

    collisions = sorted(n for n, files in num_to_files.items() if len(files) > 1)

    for n in collisions:
        files_str = ", ".join(sorted(num_to_files[n]))
        warnings.warn(
            f"BUG-ID collision detected: numeric prefix {n:04d} is claimed by "
            f"multiple files in {bugs_dir!r}: {files_str}. "
            f"Use claim_next_bug_id() for all new bug file creation to prevent "
            f"future collisions. Existing collisions should be resolved manually.",
            UserWarning,
            stacklevel=2,
        )

    return collisions
