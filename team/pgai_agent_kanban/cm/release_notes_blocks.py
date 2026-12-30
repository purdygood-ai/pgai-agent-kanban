#!/usr/bin/env python3
"""
release_notes_blocks.py — the known-issue ship's release-notes renderers and stamps.

The CM known-issue-ship stage (team/scripts/lib/cm/release_known_issue.sh)
calls these four commands through ``pp_run_ops``; each prints exactly what
that stage used to print and writes only the files named on its command
line.

Commands (``python3 -m pgai_agent_kanban.cm.release_notes_blocks <command> ...``):

  known-issues BUG_FILE [BUG_FILE ...]
      Print the "## Known Issues" block: one bullet per readable bug file,
      ``- **<Public ID>** — <substance> — No workaround available.`` when the
      bug carries a ``KI-`` public ID, otherwise ``- <substance>
      (internal-only, not yet disclosed) — No workaround available.``. The
      substance is the first sentence of the bug's ``## Symptom`` (HTML
      comments removed) with every internal ID scrubbed out.

  bugs-skipped BUG_FILE RATIONALE [BUG_FILE RATIONALE ...]
      Print one ``| substance | public ID | SEVERITY | rationale |`` table row
      per readable bug file. Every cell is flattened to one line with ``|``
      escaped; the public ID reads ``internal-only`` when absent, the
      severity is the first word of ``## Severity``, else of the
      ``**Severity:**`` header field, upper-cased (``UNSPECIFIED`` when
      neither is present), and the rationale is scrubbed. An odd argument
      count is refused with exit 1.

  stamp-status NOTES_FILE TARGET_STATUS [KNOWN_ISSUE_BLOCK] [BUGS_SKIPPED_BLOCK] [replace-concrete|keep-status]
      Replace the ``## Status`` PENDING-RELEASE placeholder with
      TARGET_STATUS (pgai_agent_kanban.cm.notes_status_section), and in the
      same write replace the ``## Known Issues`` body with KNOWN_ISSUE_BLOCK
      (only for KNOWN-ISSUE or NON-FUNCTIONAL with a non-empty block) and the
      ``## Bugs Skipped`` body with a non-empty BUGS_SKIPPED_BLOCK; a missing
      section is appended. With ``replace-concrete`` as the fifth argument a
      Status that holds a concrete value other than TARGET_STATUS (no
      placeholder) is replaced the same way, with the same blocks
      (notes_status_section.restamp_status_value). Prints one ``Stamped
      ...`` line per record, the first naming any value replaced. Exits 1
      with a WARNING on stderr, writing nothing, when there is nothing to
      stamp: no placeholder (and, under ``replace-concrete``, no differing
      value). With ``keep-status`` as the fifth argument the Status is left
      as written and only the blocks are written, the same way; it prints
      one line per section it changed (none when the blocks already read as
      given, the file then untouched) and exits 0.

  carry-forward ACTIVE_RC BUG_FILE [BUG_FILE ...]
      Write ACTIVE_RC under each bug file's ``## Known Issue Carry Forward``
      heading, adding the section when absent and never replacing a value
      already there (an HTML comment in the section is kept and the value
      goes after it). Prints one ``[Step 4e]`` summary line.

Every file is rewritten whole through ``lib/atomic_write``: a write that
fails or is killed leaves the file's old text, its mode and its link. A
byte in a bug file that is not UTF-8 reads as U+FFFD in what is printed,
and a carry-forward write keeps it as it was.

The internal-ID scrub is the one ``internal_id_scrub.py`` shared with the
release-notes generator, loaded the way that generator loads it
(PGAI_CM_INTERNAL_ID_SCRUB_DIR, else this tree's scripts/lib/cm/).

A wrong argument count prints the usage on stderr and exits 2; ``--help``
prints this text and exits 0.
"""

from __future__ import annotations

import pathlib
import re
import sys
from collections.abc import Sequence

# Run by file path (``python3 .../release_notes_blocks.py``) this module has
# no parent package and only its own directory is on sys.path, so the
# package imports below would not resolve. Put this file's own package root
# -- the directory holding the pgai_agent_kanban/ this file sits in -- at the
# front of sys.path so they resolve from the same tree, never another.
# Imported as a package member, sys.path is left untouched.
if not __package__:
    _OWN_PACKAGE_ROOT = str(pathlib.Path(__file__).resolve().parents[2])
    if _OWN_PACKAGE_ROOT not in sys.path:
        sys.path.insert(0, _OWN_PACKAGE_ROOT)

from pgai_agent_kanban.cm.notes_status_section import restamp_status_value, stamp_status_placeholder  # noqa: E402
from pgai_agent_kanban.cm.release_notes_generator import (  # noqa: E402
    _first_sentence,
    _parse_section,
    _strip_internal_ids,
)
from pgai_agent_kanban.lib.atomic_write import atomic_write  # noqa: E402

__all__ = [
    "bugs_skipped_rows",
    "known_issues_block",
    "stamp_carry_forward",
    "stamp_release_notes",
]

_NO_SYMPTOM = "An unresolved defect (no Symptom text recorded in the bug report)."
_COMMENT_RE = re.compile(r"<!--.*?-->", re.DOTALL)
_BLOCK_STATUSES = ("KNOWN-ISSUE", "NON-FUNCTIONAL")
_CARRY_FORWARD_RE = re.compile(r"(^##\s+Known Issue Carry Forward\s*$)([\s\S]*?)(?=^##\s+|\Z)", re.MULTILINE)
# The ``**Severity:** medium`` header line a filed bug carries, read as
# discovery reads it: the first such line in the file.
_SEVERITY_FIELD_RE = re.compile(r"^[ \t]*\*\*Severity:\*\*[ \t]*(.*)$", re.IGNORECASE | re.MULTILINE)


def _substance(text: str) -> str:
    """The first sentence of a bug's ``## Symptom``, comments removed and IDs scrubbed."""
    raw = _COMMENT_RE.sub("", _parse_section(text, "Symptom"))
    return _strip_internal_ids(_first_sentence(raw)) or _NO_SYMPTOM


def _public_id(text: str) -> str:
    """A bug's ``## Public ID`` value, backticks trimmed and IDs scrubbed."""
    return _strip_internal_ids(_parse_section(text, "Public ID").strip("` \n"))


def _first_token(text: str) -> str:
    """The first whitespace-delimited word of *text*, or ``""``."""
    stripped = text.strip()
    return stripped.split()[0] if stripped else ""


def _severity(text: str) -> str:
    """A bug's severity word: ``## Severity``'s first word, else the
    ``**Severity:**`` header field's (one trailing period dropped), else
    ``unspecified``; IDs scrubbed."""
    word = _first_token(_parse_section(text, "Severity"))
    if not word:
        field = _SEVERITY_FIELD_RE.search(text)
        word = _first_token(field.group(1)).rstrip(".") if field else ""
    return _strip_internal_ids(word) or "unspecified"


def _table_cell(value: str) -> str:
    """*value* as one table cell: whitespace collapsed to single spaces, ``|`` escaped."""
    return " ".join(value.split()).replace("|", "\\|")


def _read(path: str) -> str | None:
    """*path*'s text, a byte that is not UTF-8 read as U+FFFD; None when it cannot be read."""
    try:
        return pathlib.Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None


def known_issues_block(bug_files: Sequence[str]) -> str:
    """The "## Known Issues" bullets for *bug_files*, one per readable file, newline-joined."""
    lines = []
    for path in bug_files:
        text = _read(path)
        if text is None:
            continue
        desc = _substance(text)
        public_id = _public_id(text)
        if public_id and re.match(r"^KI-", public_id, re.IGNORECASE):
            lines.append(f"- **{public_id}** — {desc} — No workaround available.")
        else:
            lines.append(f"- {desc} (internal-only, not yet disclosed) — No workaround available.")
    return "\n".join(lines)


def bugs_skipped_rows(pairs: Sequence[str]) -> str:
    """The "## Bugs Skipped" table rows for flat ``bug_file, rationale`` *pairs*, newline-joined.

    Raises:
        ValueError: when *pairs* has an odd length.
    """
    if len(pairs) % 2:
        raise ValueError("bug_file/rationale pairs expected (got an odd number of arguments)")
    rows = []
    for index in range(0, len(pairs), 2):
        text = _read(pairs[index])
        if text is None:
            continue
        public_id = _public_id(text)
        severity = _severity(text)
        rows.append(
            f"| {_table_cell(_substance(text))} | {_table_cell(public_id or 'internal-only')} | "
            f"{_table_cell(severity.upper())} | {_table_cell(_strip_internal_ids(pairs[index + 1]))} |"
        )
    return "\n".join(rows)


def _replace_or_append(text: str, heading: str, block: str) -> str:
    """*text* with the body of ``## <heading>`` replaced by *block*, or the section appended.

    The heading match stops at the end of its own line, and a body that
    already reads *block* (blank lines around it aside) is left as it is, so
    writing the same block again gives the same text back.
    """
    pattern = re.compile(rf"(^##\s+{re.escape(heading)}[ \t]*$)([\s\S]*?)(?=^##\s+|\Z)", re.MULTILINE)
    match = pattern.search(text)
    if match and match.group(2).strip("\n") == block.strip("\n"):
        return text
    if match:
        return text[: match.start(2)] + "\n\n" + block + "\n\n" + text[match.end(2) :]
    if not text.endswith("\n"):
        text += "\n"
    return text + f"\n## {heading}\n\n{block}\n"


def stamp_release_notes(
    notes_file: str,
    target_status: str,
    known_issue_block: str = "",
    bugs_skipped_block: str = "",
    replace_concrete: bool = False,
    keep_status: bool = False,
) -> list[str] | None:
    """Stamp *notes_file* in one write; return the narration lines, or None when there is nothing to stamp.

    See the ``stamp-status`` command for what is replaced; *replace_concrete*
    and *keep_status* are its ``replace-concrete`` and ``keep-status``
    arguments. Nothing is written when None is returned, nor under
    *keep_status* when the blocks already read as given.
    """
    notes_path = pathlib.Path(notes_file)
    text = notes_path.read_text(encoding="utf-8")
    stamped = text if keep_status else stamp_status_placeholder(text, target_status)
    replaced = ""
    if stamped is None and replace_concrete:
        restamped = restamp_status_value(text, target_status)
        if restamped is not None:
            stamped, old_value = restamped
            replaced = f" (replaced {old_value!r})" if old_value else " (filled an empty section)"
    if stamped is None:
        return None
    lines = []
    if not keep_status:
        lines.append(f"  Stamped ## Status: {target_status}{replaced} in release-notes/{notes_path.name}")
    blocks = [("Bugs Skipped", bugs_skipped_block)]
    if target_status in _BLOCK_STATUSES:
        blocks.insert(0, ("Known Issues", known_issue_block))
    for heading, block in blocks:
        if not block:
            continue
        updated = _replace_or_append(stamped, heading, block)
        if not keep_status or updated != stamped:
            lines.append(f"  Stamped ## {heading} in release-notes/{notes_path.name}")
        stamped = updated
    if stamped != text:
        atomic_write(notes_path, stamped, prefix=".release_notes_blocks_tmp_")
    return lines


def stamp_carry_forward(active_rc: str, bug_files: Sequence[str]) -> str:
    """Write *active_rc* as each bug file's carry-forward marker; return the summary line."""
    stamped = already_set = 0
    for bug_file in bug_files:
        bug_path = pathlib.Path(bug_file)
        text = bug_path.read_text(encoding="utf-8", errors="surrogateescape")
        match = _CARRY_FORWARD_RE.search(text)
        if match is None:
            new_text = text.rstrip("\n") + f"\n\n## Known Issue Carry Forward\n{active_rc}\n"
        else:
            body = match.group(2)
            if re.sub(r"<!--[\s\S]*?-->", "", body).strip():
                already_set += 1
                continue
            comment = re.search(r"<!--[\s\S]*?-->", body)
            if comment:
                at = match.start(2) + comment.end()
                new_text = text[:at] + f"\n{active_rc}\n" + text[at:]
            else:
                at = match.start(2)
                new_text = text[:at] + f"\n{active_rc}\n" + text[at:].lstrip("\n")
        atomic_write(bug_path, new_text, prefix=".release_notes_blocks_tmp_", errors="surrogateescape")
        stamped += 1
    if stamped == 0 and already_set > 0:
        return (
            "[Step 4e] step 4e: already complete, continuing — known-issue carry-forward marker "
            f"already set on {already_set} bug(s)."
        )
    if stamped == 0:
        return "[Step 4e] Known-issue carry-forward marker: nothing stamped (no bug files resolved)."
    return f"[Step 4e] Known-issue carry-forward marker: {stamped} stamped, {already_set} already set."


_USAGE = (
    "usage: python3 -m pgai_agent_kanban.cm.release_notes_blocks\n"
    "         known-issues BUG_FILE [BUG_FILE ...]\n"
    "       | bugs-skipped BUG_FILE RATIONALE [BUG_FILE RATIONALE ...]\n"
    "       | stamp-status NOTES_FILE TARGET_STATUS [KNOWN_ISSUE_BLOCK] [BUGS_SKIPPED_BLOCK]"
    " [replace-concrete|keep-status]\n"
    "       | carry-forward ACTIVE_RC BUG_FILE [BUG_FILE ...]"
)


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entry point; see the module docstring. Returns the exit code."""
    args = list(sys.argv[1:] if argv is None else argv)
    if args and args[0] in ("-h", "--help"):
        print(__doc__)
        return 0
    command, rest = (args[0], args[1:]) if args else ("", [])
    if command == "known-issues":
        print(known_issues_block(rest))
        return 0
    if command == "bugs-skipped":
        try:
            print(bugs_skipped_rows(rest))
        except ValueError as exc:
            print(
                f"ERROR: build_bugs_skipped_notes_block requires <bug_file> <rationale> pairs ({exc}).", file=sys.stderr
            )
            return 1
        return 0
    mode = rest[4:]
    if command == "stamp-status" and 2 <= len(rest) <= 5 and mode in ([], [""], ["replace-concrete"], ["keep-status"]):
        replace_concrete = mode == ["replace-concrete"]
        lines = stamp_release_notes(*rest[:4], replace_concrete=replace_concrete, keep_status=mode == ["keep-status"])
        if lines is None:
            missing = "PENDING-RELEASE placeholder not found"
            if replace_concrete:
                missing = f"neither the PENDING-RELEASE placeholder nor a status value other than {rest[1]} found"
            print(f"WARNING: {missing} under ## Status heading.", file=sys.stderr)
            return 1
        if lines:
            print("\n".join(lines), flush=True)
        return 0
    if command == "carry-forward" and rest:
        print(stamp_carry_forward(rest[0], rest[1:]), flush=True)
        return 0
    print(_USAGE, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
