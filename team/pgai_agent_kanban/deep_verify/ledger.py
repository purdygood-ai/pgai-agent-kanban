"""
ledger.py — the append-only per-project deep-verify record.

Every run of team/scripts/deep-verify.sh that runs something writes exactly
one record here: the timestamp, the project, the tree state exercised
(version and commit), the verdict, and what the run was. A hook run records
the hook's path and source tier, the hook arguments, the failed check
names, each partial reason and each note line; a cold-build lane run (the
older record shape, which still parses and reads back as written) records
the images it covered and the per-pair engine/flavor detail. This is the
ledger that answers "when did this project last deep-verify, and what did
it find?" from this file alone, without re-running anything.

Record path convention: <kanban_root>/projects/<project_name>/
deep-verify-ledger.md -- a project-scoped kanban process-state file,
sibling to release-state.md and DEFER-LOW-BUGS. It is never committed into
the dev tree or the shipped repository ("Temporary File Hygiene" in
team/roles/CODER.md: verification provenance is kanban state,
not source).

Verdict vocabulary (VALID_VERDICTS): the four hook-run verdicts of
pgai_agent_kanban.deep_verify.hook_result (passed, failed, partial,
timed-out) and the three cold-build lane verdicts of
pgai_agent_kanban.deep_verify.classify (built, failed-to-build,
could-not-attempt). Both are imported, never repeated here; a record's
verdict word reads back exactly as it was written.

Record shape (markdown; one block per run):

  ## Deep-Verify Run: <timestamp> — <project> — <version>
  - Commit: <sha>
  - Verdict: <verdict>
  - Hook: <absolute path>                     (hook runs)
  - Hook Source: cfg|kanban-side|in-repo      (hook runs)
  - Hook Arguments: ["one", "two words"]      (hook runs; a JSON list)
  - Failed Check: <name>                      (one per failed check)
  - Partial: <reason>                         (one per partial reason)
  - Note: <text>                              (one per note line)
  - Images: <a,b>                             (cold-build runs that name them)
  - Detail: <text>                            (cold-build runs; any run with detail)

Two operations, both atomic (pgai_agent_kanban.lib.atomic_write: temp file
in the same directory + fsync + os.replace):

  - append_record(ledger_path, record) — writes a brand-new record. Nothing
    already in the file is touched; the write either lands the whole file
    (old content + new record) or does not happen at all. Appends are
    serialized by an exclusive flock on ``.deep-verify-ledger.md.lock`` beside
    the ledger (ledger_lock_path), so runs that finish together each keep
    their record.
  - No in-place mutation exists (unlike the OVERWATCH ledger's
    backfill_outcome) -- a deep-verify record is complete the moment it is
    written; there is no pending field that a later call fills in.

Read path -- the one reader every other consumer calls, never re-derived:

  - latest_record(ledger_path) — returns the most recent record as a dict,
    or None when the project has never been deep-verified ("never run").
    Raises LedgerError when the ledger file exists with non-whitespace
    content but that content does not parse into at least one well-formed
    record, or when the most recent record is missing a required field --
    a malformed ledger refuses rather than silently reporting "never run"
    or a fabricated verdict. Callers (the pre-release freshness gate, the
    scheduled dispatcher, TESTER's freshness line) all read through this
    one function so "which project state means what" never has a second
    implementation to drift out of sync with this one.

Every parsed record dict carries every RECORD_KEYS key: a field the record
does not state reads None, a list field (hook_args, failed_checks,
partial_reasons, notes) reads [].

Usage (CLI):
    python3 ledger.py append <ledger_path> <project> <version> <commit> <verdict> <detail> [--images a,b]
    python3 ledger.py append-hook-run <ledger_path> <project> <version> <commit>
        --hook PATH --hook-source SOURCE --result RESULT_JSON [--hook-arg=ARG ...]
    python3 ledger.py latest <ledger_path>
    python3 ledger.py latest-fields <ledger_path>
    python3 ledger.py list <ledger_path>

``append-hook-run`` takes the verdict, failed checks, partial reasons and
notes from the JSON hook_result.py ``--json`` wrote; pass each hook argument
as ``--hook-arg=VALUE`` (the ``=`` form, so a value that starts with ``-``
is still a value).

``latest-fields`` prints latest_record_fields(): the most recent record as
``key=value`` lines a bash loop reads (``found=true`` then one line per
LATEST_FIELD_KEYS entry, list fields as JSON lists, or ``found=false``); a
malformed ledger prints ``deep_verify_ledger: <reason>`` on stderr and
exits 1.

Usage (import):
    from pgai_agent_kanban.deep_verify.ledger import (
        DeepVerifyRecord, append_record, latest_record, ledger_path_for_project,
    )
    record = DeepVerifyRecord(
        timestamp="2026-01-03T09:15:00+00:00",
        project="pgai-agent-kanban",
        version="v1.2.3",
        commit="0123abc",
        verdict="failed",
        hook="/srv/kanban/projects/pgai-agent-kanban/hooks/deep-verify.sh",
        hook_source="kanban-side",
        hook_args=["--image", "all"],
        failed_checks=["cold-build/docker/debian"],
        notes=["docker/debian: failed at step: RUN npm ci"],
    )
    append_record(ledger_path, record)
    ...
    latest = latest_record(ledger_path)   # dict, or None if never run
"""

from __future__ import annotations

import contextlib
import json
import os
import pathlib
import re
import sys
import shlex
from dataclasses import dataclass, field, fields

# Run by file path (``python3 .../ledger.py``) or loaded from a file outside
# its package, this module has no parent package and the interpreter puts only
# its own directory on sys.path, so the package import below would not resolve.
# Put this file's own package root -- the directory holding the
# pgai_agent_kanban/ this file sits in -- at the front of sys.path so the
# import resolves from the same tree, never another. Imported as a package
# member, sys.path is left untouched.
if not __package__:
    _OWN_PACKAGE_ROOT = str(pathlib.Path(__file__).resolve().parents[2])
    if _OWN_PACKAGE_ROOT not in sys.path:
        sys.path.insert(0, _OWN_PACKAGE_ROOT)

from pgai_agent_kanban.lib.atomic_write import atomic_write, serialized_update  # noqa: E402
from pgai_agent_kanban.lib.text import lf_to_spaces  # noqa: E402
from pgai_agent_kanban.lib.timeutil import utc_now_iso  # noqa: E402
from pgai_agent_kanban.lib.dataclass_records import from_known_fields  # noqa: E402

# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------


class LedgerError(Exception):
    """Raised for structural problems with the ledger file: a record that
    fails to parse in a non-whitespace file, a most-recent record missing a
    required field, or an attempt to append a record with an out-of-
    vocabulary verdict."""


# ---------------------------------------------------------------------------
# Verdict vocabulary: the hook-run verdicts and the cold-build lane verdicts,
# each imported from the module that decides it -- never redefined here.
# ---------------------------------------------------------------------------
from pgai_agent_kanban.deep_verify.classify import VALID_VERDICTS as COLD_BUILD_VERDICTS  # noqa: E402
from pgai_agent_kanban.deep_verify.hook_result import HOOK_VERDICTS, HookResult  # noqa: E402

VALID_VERDICTS = HOOK_VERDICTS + COLD_BUILD_VERDICTS


# ---------------------------------------------------------------------------
# Record model
# ---------------------------------------------------------------------------

_RECORD_HEADER_RE = re.compile(
    r"^##\s+Deep-Verify Run:\s*(?P<timestamp>\S+)\s+—\s+(?P<project>\S+)\s+—\s+" r"(?P<version>\S+)\s*$"
)
_COMMIT_RE = re.compile(r"^-\s*Commit:\s*(?P<value>.*)$")
_VERDICT_RE = re.compile(r"^-\s*Verdict:\s*(?P<value>.*)$")
_DETAIL_RE = re.compile(r"^-\s*Detail:\s*(?P<value>.*)$")
_IMAGES_RE = re.compile(r"^-\s*Images:\s*(?P<value>.*)$")
_HOOK_RE = re.compile(r"^-\s*Hook:\s*(?P<value>.*)$")
_HOOK_SOURCE_RE = re.compile(r"^-\s*Hook[\s_-]+Source:\s*(?P<value>.*)$", re.IGNORECASE)
_HOOK_ARGS_RE = re.compile(r"^-\s*Hook[\s_-]+Arguments:\s*(?P<value>.*)$", re.IGNORECASE)
_FAILED_CHECK_RE = re.compile(r"^-\s*Failed[\s_-]+Check:\s*(?P<value>.*)$", re.IGNORECASE)
_PARTIAL_RE = re.compile(r"^-\s*Partial:\s*(?P<value>.*)$")
_NOTE_RE = re.compile(r"^-\s*Note:\s*(?P<value>.*)$")

# One-value lines and the record key each fills, tried in this order.
_SCALAR_LINES = (
    (_COMMIT_RE, "commit"),
    (_VERDICT_RE, "verdict"),
    (_DETAIL_RE, "detail"),
    (_IMAGES_RE, "images"),
    (_HOOK_RE, "hook"),
    (_HOOK_SOURCE_RE, "hook_source"),
)
# Repeated lines and the list key each appends to, in file order.
_LIST_LINES = (
    (_FAILED_CHECK_RE, "failed_checks"),
    (_PARTIAL_RE, "partial_reasons"),
    (_NOTE_RE, "notes"),
)

#: Every key a parsed record dict carries, in record order.
RECORD_KEYS = (
    "timestamp",
    "project",
    "version",
    "commit",
    "verdict",
    "detail",
    "images",
    "hook",
    "hook_source",
    "hook_args",
    "failed_checks",
    "partial_reasons",
    "notes",
)
_LIST_KEYS = ("hook_args", "failed_checks", "partial_reasons", "notes")


@dataclass
class DeepVerifyRecord:
    """One deep-verify run's outcome.

    Required fields: timestamp (ISO 8601 UTC), project, version, commit,
    verdict (one of VALID_VERDICTS).

    A hook run sets hook (the hook's absolute path), hook_source (the tier
    it resolved from: cfg, kanban-side or in-repo), hook_args (the
    arguments it was given, in order), failed_checks (the failed check
    names), partial_reasons and notes (the run's partial and note lines).

    A cold-build lane run sets detail (the per-pair engine/flavor detail
    behind the verdict) and images (the image flavors the run selected,
    comma-separated, ``debian,rocky9``; empty when not known, and then no
    ``- Images:`` line is written).
    """

    timestamp: str
    project: str
    version: str
    commit: str
    verdict: str
    detail: str = ""
    images: str = ""
    hook: str = ""
    hook_source: str = ""
    hook_args: list[str] = field(default_factory=list)
    failed_checks: list[str] = field(default_factory=list)
    partial_reasons: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    @classmethod
    def from_dict(cls, data: dict) -> DeepVerifyRecord:
        """Build a record from a plain dict (parsed JSON or a parsed ledger
        record, say), ignoring unknown keys; a None list field reads empty."""
        known = {key: value for key, value in data.items() if not (key in _LIST_KEYS and value is None)}
        return from_known_fields(cls, known)

    @classmethod
    def from_hook_result(
        cls,
        result: HookResult,
        *,
        timestamp: str,
        project: str,
        version: str,
        commit: str,
        hook: str,
        hook_source: str,
        hook_args: list[str],
    ) -> DeepVerifyRecord:
        """Build the record of one hook run from its classified *result*."""
        return cls(
            timestamp=timestamp,
            project=project,
            version=version,
            commit=commit,
            verdict=result.verdict,
            hook=hook,
            hook_source=hook_source,
            hook_args=list(hook_args),
            failed_checks=result.failed_check_names,
            partial_reasons=list(result.partial_reasons),
            notes=list(result.notes),
        )

    def to_dict(self) -> dict:
        """Return the record as a dict keyed by field name, in RECORD_KEYS order."""
        return {f.name: getattr(self, f.name) for f in fields(self)}


def format_hook_args(hook_args: list[str]) -> str:
    """Render *hook_args* as the one-line JSON list a ``- Hook Arguments:``
    line holds; an argument with spaces, quotes or a newline survives whole."""
    return json.dumps([str(arg) for arg in hook_args], ensure_ascii=False)


def parse_hook_args(value: str) -> list[str]:
    """Read a ``- Hook Arguments:`` value back into a list.

    The written form is a JSON list. A hand-edited value that is not one is
    read as shell words (``one 'two words'``), and one that does not split
    that way either is kept as a single argument.
    """
    value = value.strip()
    if not value:
        return []
    try:
        parsed = json.loads(value)
    except ValueError:
        parsed = None
    if isinstance(parsed, list):
        return [str(arg) for arg in parsed]
    try:
        return shlex.split(value)
    except ValueError:
        return [value]


def format_record(record: DeepVerifyRecord) -> str:
    """Render *record* as a self-contained markdown block (no leading/
    trailing blank lines -- the caller controls spacing between records).

    The hook lines are written only for a record that names its hook, the
    ``- Images:`` line only when *record* names its images, and the
    ``- Detail:`` line for every record that has detail or names no hook
    (the cold-build record shape always carries it)."""
    lines = [
        f"## Deep-Verify Run: {record.timestamp} — {record.project} — " f"{record.version}",
        f"- Commit: {lf_to_spaces(record.commit)}",
        f"- Verdict: {lf_to_spaces(record.verdict)}",
    ]
    if record.hook:
        lines.append(f"- Hook: {lf_to_spaces(record.hook)}")
        lines.append(f"- Hook Source: {lf_to_spaces(record.hook_source)}")
        lines.append(f"- Hook Arguments: {format_hook_args(record.hook_args or [])}")
    lines.extend(f"- Failed Check: {lf_to_spaces(name)}" for name in record.failed_checks or [])
    lines.extend(f"- Partial: {lf_to_spaces(reason)}" for reason in record.partial_reasons or [])
    lines.extend(f"- Note: {lf_to_spaces(note)}" for note in record.notes or [])
    if record.images:
        lines.append(f"- Images: {lf_to_spaces(record.images)}")
    if record.detail or not record.hook:
        lines.append(f"- Detail: {lf_to_spaces(record.detail)}")
    return "\n".join(lines)


def _ledger_header(ledger_path: str) -> str:
    """Standard file header written once, when the ledger does not yet
    exist. Project name is derived from the ledger path's parent directory
    basename (the standard projects/<name>/deep-verify-ledger.md
    convention); falls back to a generic title otherwise."""
    project_name = os.path.basename(os.path.dirname(os.path.abspath(ledger_path)))
    title = f"# Deep-Verify Ledger — {project_name}" if project_name else "# Deep-Verify Ledger"
    return (
        f"{title}\n\n"
        "Append-only. One record per deep-verify run (on demand, scheduled, "
        "or pre-release). Records are written atomically, immediately after "
        "the run completes. A hook run's verdict is `passed`, `failed`, "
        "`partial` or `timed-out`; an older cold-build record's verdict is "
        "`built`, `failed-to-build` or `could-not-attempt`. Read the most "
        "recent record with "
        "pgai_agent_kanban.deep_verify.ledger.latest_record() rather than "
        "re-deriving freshness from this file's raw text.\n"
    )


def _write_ledger_file(target: str, content: str) -> None:
    """Atomically replace *target* with *content* via the shared writer,
    creating its directory first. A write failure is a LedgerError.
    """
    os.makedirs(os.path.dirname(os.path.abspath(target)), exist_ok=True)
    try:
        atomic_write(target, content, prefix=".deep_verify_ledger_tmp_")
    except OSError as exc:
        raise LedgerError(f"deep_verify.ledger: failed writing {target}: {exc}") from exc


# ---------------------------------------------------------------------------
# append_record
# ---------------------------------------------------------------------------


def ledger_lock_path(ledger_path: str) -> str:
    """The lock file append_record() holds for *ledger_path*: a dot file
    named after the ledger, in the same folder
    (``.deep-verify-ledger.md.lock`` for the standard ledger)."""
    folder, name = os.path.split(os.path.abspath(ledger_path))
    return os.path.join(folder, f".{name}.lock")


def append_record(ledger_path: str, record: DeepVerifyRecord) -> None:
    """Append *record* to the ledger at *ledger_path*, creating the file
    (with its standard header) if it does not yet exist. The write is
    atomic: a temp file is written in the same directory and renamed over
    the target, so the ledger is never observed half-written. An exclusive
    flock on ledger_lock_path() is held, waiting for it, from before the
    ledger is read until after the rename, so concurrent appends each land.

    Raises LedgerError when record.verdict is not one of VALID_VERDICTS, or
    when a record naming a hook carries a verdict outside HOOK_VERDICTS --
    refusing here is cheaper than a downstream reader silently trusting a
    made-up verdict string.
    """
    if record.verdict not in VALID_VERDICTS:
        raise LedgerError(
            f"deep_verify.ledger: refusing to write verdict {record.verdict!r} -- " f"must be one of {VALID_VERDICTS}"
        )
    if record.hook and record.verdict not in HOOK_VERDICTS:
        raise LedgerError(
            f"deep_verify.ledger: refusing to write verdict {record.verdict!r} for a hook run -- "
            f"a hook run's verdict must be one of {HOOK_VERDICTS}"
        )

    block = format_record(record)
    lock_path = ledger_lock_path(ledger_path)
    with contextlib.ExitStack() as held:
        try:
            held.enter_context(
                serialized_update(
                    lock_path,
                    holder="deep_verify.ledger",
                    op="append_record",
                    task=os.environ.get("PGAI_TASK_ID") or "none",
                )
            )
        except OSError as exc:
            raise LedgerError(f"deep_verify.ledger: cannot lock {lock_path}: {exc}") from exc

        existing = ""
        if os.path.isfile(ledger_path):
            with open(ledger_path, encoding="utf-8") as handle:
                existing = handle.read()

        if existing.strip():
            new_content = existing.rstrip("\n") + "\n\n" + block + "\n"
        else:
            new_content = _ledger_header(ledger_path) + "\n" + block + "\n"

        _write_ledger_file(ledger_path, new_content)


# ---------------------------------------------------------------------------
# Parsing
# ---------------------------------------------------------------------------


def _split_record_blocks(text: str) -> list:
    """Split *text* into (start_line_index, block_text) pairs, one per
    '## Deep-Verify Run: ...' header. Returns [] when no header matches
    (the caller decides what an empty result means -- see parse_records)."""
    lines = text.splitlines()
    header_indices = [i for i, line in enumerate(lines) if _RECORD_HEADER_RE.match(line)]
    blocks = []
    for idx, start in enumerate(header_indices):
        end = header_indices[idx + 1] if idx + 1 < len(header_indices) else len(lines)
        blocks.append((start, "\n".join(lines[start:end])))
    return blocks


def _parse_block(block_text: str) -> dict:
    lines = block_text.splitlines()
    header_match = _RECORD_HEADER_RE.match(lines[0]) if lines else None
    result: dict = {key: ([] if key in _LIST_KEYS else None) for key in RECORD_KEYS}
    if header_match:
        result.update(header_match.groupdict())
    for line in lines[1:]:
        line = line.rstrip()
        args_match = _HOOK_ARGS_RE.match(line)
        if args_match:
            result["hook_args"] = parse_hook_args(args_match.group("value"))
            continue
        for pattern, key in _LIST_LINES:
            match = pattern.match(line)
            if match:
                result[key].append(match.group("value").strip())
                break
        else:
            for pattern, key in _SCALAR_LINES:
                match = pattern.match(line)
                if match:
                    result[key] = match.group("value").strip()
                    break
    return result


def parse_records(ledger_path: str) -> list:
    """Parse the ledger at *ledger_path* into a list of record dicts, in
    file (append) order.

    Returns [] when the file does not exist, or exists but is empty/
    whitespace-only (a fresh ledger that has never been written to reads
    the same as no file at all -- both mean "never run").

    Raises LedgerError when the file has non-whitespace content but that
    content contains no recognizable '## Deep-Verify Run: ...' header --
    this is the distinguishing signal between "never run" (no file, or an
    empty one) and "malformed" (a file whose content this parser cannot
    make sense of at all). A per-block missing FIELD (e.g. a Verdict line
    dropped) is NOT raised here -- it surfaces as a None value in the
    returned dict, and it is latest_record()'s job to decide that the most
    recent record is unusable; parse_records() itself never discards data
    a caller might still want to inspect (e.g. an audit tool listing every
    record, including a malformed one, for a human to fix by hand).
    """
    if not os.path.isfile(ledger_path):
        return []
    with open(ledger_path, encoding="utf-8") as handle:
        text = handle.read()
    if not text.strip():
        return []
    blocks = _split_record_blocks(text)
    if not blocks:
        raise LedgerError(
            f"deep_verify.ledger: {ledger_path} has content but no recognizable "
            "'## Deep-Verify Run: ...' record header -- the file is malformed"
        )
    return [_parse_block(block_text) for _start, block_text in blocks]


def latest_record(ledger_path: str) -> dict | None:
    """Return the most recent record at *ledger_path* as a dict, or None
    when the project has never been deep-verified ("never run" -- no file,
    or an empty one; see parse_records()).

    Raises LedgerError when:
      - the ledger has content that does not parse at all (propagated from
        parse_records()), or
      - the most recent record is missing its timestamp/header, or its
        Verdict value is in neither vocabulary of VALID_VERDICTS (absent,
        typo'd, or hand-edited into something else) -- a malformed most-
        recent record refuses rather than silently answering "never run"
        (which would let a promotion proceed on stale silence) or handing
        back a fabricated verdict (which would let a caller trust a value
        this module cannot vouch for).
    """
    records = parse_records(ledger_path)
    if not records:
        return None

    record = records[-1]
    if not record.get("timestamp"):
        raise LedgerError(
            f"deep_verify.ledger: most recent record in {ledger_path} has no "
            "parseable header (timestamp/project/version) -- ledger is malformed"
        )
    if record.get("verdict") not in VALID_VERDICTS:
        raise LedgerError(
            f"deep_verify.ledger: most recent record in {ledger_path} has "
            f"Verdict={record.get('verdict')!r}, not one of {VALID_VERDICTS} -- "
            "ledger is malformed"
        )
    return record


#: The fields latest_record_fields() prints after ``found=true``, in order.
LATEST_FIELD_KEYS = RECORD_KEYS


def latest_record_fields(ledger_path: str) -> list:
    """Return the most recent record as ``key=value`` lines.

    ``["found=false"]`` when the project has never been deep-verified;
    otherwise ``found=true`` followed by one line per LATEST_FIELD_KEYS
    entry: an absent field reads empty, a newline inside a value reads as a
    space, and a list field (hook_args, failed_checks, partial_reasons,
    notes) reads as a one-line JSON list. Raises LedgerError as
    latest_record() does.
    """
    record = latest_record(ledger_path)
    if record is None:
        return ["found=false"]
    lines = ["found=true"]
    for key in LATEST_FIELD_KEYS:
        value = record.get(key)
        if key in _LIST_KEYS:
            text = format_hook_args(value or [])
        else:
            text = str(value or "").replace(chr(10), " ")
        lines.append(f"{key}={text}")
    return lines


# ---------------------------------------------------------------------------
# Path convention helper
# ---------------------------------------------------------------------------


def ledger_path_for_project(kanban_root: str, project_name: str) -> str:
    """Return the standard ledger path:
    <kanban_root>/projects/<project_name>/deep-verify-ledger.md."""
    return os.path.join(kanban_root, "projects", project_name, "deep-verify-ledger.md")


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _read_hook_result(result_path: str) -> HookResult:
    """Load the JSON hook_result.py ``--json`` wrote; a missing or
    unreadable file is a LedgerError naming it."""
    try:
        with open(result_path, encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError) as exc:
        raise LedgerError(f"deep_verify.ledger: could not read the hook result {result_path}: {exc}") from exc
    if not isinstance(data, dict):
        raise LedgerError(f"deep_verify.ledger: the hook result {result_path} is not a JSON object")
    return HookResult.from_dict(data)


def main(argv: list | None = None) -> int:
    """Run the deep-verify ledger CLI.

    ``append LEDGER PROJECT VERSION COMMIT VERDICT DETAIL [--images A,B]`` writes
    a cold-build record and ``append-hook-run LEDGER PROJECT VERSION COMMIT --hook PATH
    --hook-source SOURCE --result RESULT_JSON [--hook-arg=ARG ...]`` a hook-run record;
    both print ``{"written": true}``. ``latest LEDGER`` prints the newest record as
    JSON (``{"found": false}`` when there is none); ``latest-fields LEDGER``
    prints it as ``key=value`` lines; ``list LEDGER`` prints every record as a
    JSON array. Exit codes: 0 done; 1 a ledger error (a malformed ledger, an
    unreadable hook result or a verdict outside the vocabulary, named on stderr);
    2 usage error (argparse).
    """
    import argparse

    parser = argparse.ArgumentParser(
        description=(
            "Append or read the append-only per-project deep-verify ledger. "
            "'append' writes a cold-build record and 'append-hook-run' a hook-run record. "
            "'latest' prints the most recent "
            'record as JSON, or {"found": false} when the project has '
            "never been deep-verified. 'list' prints every record as a JSON "
            "array."
        )
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    p_append = subparsers.add_parser("append", help="Append a new cold-build record.")
    p_append.add_argument(
        "ledger_path",
        help="path to the project's deep-verify-ledger.md (created on first write)",
    )
    p_append.add_argument("project", help="the project name the run verified")
    p_append.add_argument("version", help="the release version exercised, e.g. v1.2.3")
    p_append.add_argument("commit", help="the commit SHA exercised")
    p_append.add_argument(
        "verdict",
        help="the run's verdict: built, failed-to-build or could-not-attempt",
    )
    p_append.add_argument("detail", help="the per-pair engine/flavor detail behind the verdict")
    p_append.add_argument(
        "--images",
        default="",
        help="the image flavors the run covered, comma-separated, e.g. debian,rocky9",
    )

    p_hook = subparsers.add_parser("append-hook-run", help="Append a new hook-run record.")
    p_hook.add_argument(
        "ledger_path",
        help="path to the project's deep-verify-ledger.md (created on first write)",
    )
    p_hook.add_argument("project", help="the project name the run verified")
    p_hook.add_argument("version", help="the release version exercised, e.g. v1.2.3")
    p_hook.add_argument("commit", help="the commit SHA exercised")
    p_hook.add_argument("--hook", required=True, help="the hook's absolute path")
    p_hook.add_argument(
        "--hook-source", required=True, help="the tier the hook resolved from: cfg, kanban-side or in-repo"
    )
    p_hook.add_argument(
        "--result",
        required=True,
        help="the JSON hook_result.py --json wrote: verdict, failed checks, partial reasons and notes",
    )
    p_hook.add_argument(
        "--hook-arg",
        dest="hook_args",
        action="append",
        default=[],
        help="one hook argument, repeatable, in order; give it as --hook-arg=VALUE",
    )

    p_latest = subparsers.add_parser("latest", help="Print the most recent record as JSON.")
    p_latest.add_argument("ledger_path", help="path to the project's deep-verify-ledger.md")

    p_fields = subparsers.add_parser(
        "latest-fields", help="Print the most recent record as key=value lines (found=true|false first)."
    )
    p_fields.add_argument("ledger_path", help="path to the project's deep-verify-ledger.md")

    p_list = subparsers.add_parser("list", help="Print all records as JSON.")
    p_list.add_argument("ledger_path", help="path to the project's deep-verify-ledger.md")

    args = parser.parse_args(argv)

    if args.command == "latest-fields":
        try:
            lines = latest_record_fields(args.ledger_path)
        except LedgerError as exc:
            print(f"deep_verify_ledger: {exc}", file=sys.stderr)
            return 1
        sys.stdout.write("".join(f"{line}\n" for line in lines))
        return 0

    try:
        if args.command == "append":
            record = DeepVerifyRecord(
                timestamp=utc_now_iso(),
                project=args.project,
                version=args.version,
                commit=args.commit,
                verdict=args.verdict,
                detail=args.detail,
                images=args.images,
            )
            append_record(args.ledger_path, record)
            sys.stdout.write(json.dumps({"written": True}) + "\n")
        elif args.command == "append-hook-run":
            result = _read_hook_result(args.result)
            if result.verdict not in HOOK_VERDICTS:
                raise LedgerError(
                    f"deep_verify.ledger: the hook result {args.result} has verdict {result.verdict!r}, "
                    f"not one of {HOOK_VERDICTS}"
                )
            record = DeepVerifyRecord.from_hook_result(
                result,
                timestamp=utc_now_iso(),
                project=args.project,
                version=args.version,
                commit=args.commit,
                hook=args.hook,
                hook_source=args.hook_source,
                hook_args=args.hook_args,
            )
            append_record(args.ledger_path, record)
            sys.stdout.write(json.dumps({"written": True}) + "\n")
        elif args.command == "latest":
            record = latest_record(args.ledger_path)
            if record is None:
                sys.stdout.write(json.dumps({"found": False}) + "\n")
            else:
                payload = dict(record)
                payload["found"] = True
                sys.stdout.write(json.dumps(payload, sort_keys=True) + "\n")
        elif args.command == "list":
            records = parse_records(args.ledger_path)
            sys.stdout.write(json.dumps(records, indent=2, sort_keys=True) + "\n")
    except LedgerError as exc:
        print(f"deep_verify.ledger: {exc}", file=sys.stderr)
        return 1

    return 0


if __name__ == "__main__":
    sys.exit(main())
