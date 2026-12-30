"""
claimed_items.py — which bundled items the DONE tasks of a release claim to fix.

A bundled bug or priority item counts as fixed by a release only when a
``DONE`` task of that release claims it in its README. Every reader that has
to tell a fixed item from a carried one applies this one rule:

  - the release close (team/scripts/cm/promote_bundled_items.py), which
    promotes a claimed item from ``running`` to ``done`` and carries the rest;
  - the recovery migration (pgai_agent_kanban.cm.shipped_bundle_items, run by
    team/scripts/migrate/bug-status-done.sh), which closes a claimed item a
    failed close left at ``running``;
  - the release-notes generator (pgai_agent_kanban.cm.release_notes_generator),
    which lists a bundled item only when it is claimed; and
  - the CHANGELOG writer (pgai_agent_kanban.cm.changelog_writer), which shows a
    claimed bug as fixed by the release being cut.

What a README claims: an identifier counts when at least one clause of the
README names it without saying it is outside the task. A clause that names
an item only to say it is not ticketed, out of scope, deferred, left unfixed,
excluded or skipped does not claim it. A bug-file path listed under
``## Inputs`` -- the line the task materializer writes for each item a fix
ticket owns -- always claims its item.

Which DONE tasks count: only a task whose status.md ``## State`` reads
``DONE``, whose README ``## Release Version`` names the version asked
about, and which belongs to the version's newest attempt
(newest_attempt_task_dirs). The field is read through
pgai_agent_kanban.cm.release_version, so "v1.2.3", "1.2.3" and a
branch-prefixed "ai_v1.2.3" all name v1.2.3. A DONE task of another release,
one with no Release Version, and one of an earlier attempt at the version --
a release candidate that was canceled and planned again -- claim nothing.

A version's attempts: every ticket the task materializer writes names the
task that opens its attempt under ``## Prerequisites``
(``CM-<date>-<number>-open-rc-<version>``). The newest attempt is the one
whose open task has the highest date and number, compared as numbers; a task
of the version that names an older open task belongs to an earlier attempt,
and one that names no open task of the version belongs to every attempt.

Public API
----------
    extract_item_ids_from_text(text) -> set[str]
        Every BUG-NNNN / PRIORITY-NNNN identifier in *text*, upper-cased.
    is_negative_mention(clause) -> bool
        True when *clause* names its items only to put them outside the task.
    extract_claimed_item_ids_from_text(text) -> set[str]
        The identifiers *text* claims to fix.
    item_id_from_filename(name) -> str | None
        The identifier an item file name starts with.
    newest_attempt_task_dirs(tasks_dir, version) -> list[pathlib.Path]
        The task folders of *version*'s newest attempt, live and archived,
        in any state, sorted by folder name.
    derive_shipped_item_ids_from_tasks(tasks_dir, version) -> set[str]
        The identifiers the DONE tasks of *version*'s newest attempt claim,
        live under *tasks_dir* or in the project's archive.

Usage (import):
    from pgai_agent_kanban.cm.claimed_items import derive_shipped_item_ids_from_tasks, item_id_from_filename
    claimed = derive_shipped_item_ids_from_tasks(pathlib.Path("projects/demo/tasks"), "v1.2.3")
    item_id_from_filename(item_path.name) in claimed  # e.g. a BUG-NNNN-slug.md item file
"""

from __future__ import annotations

import pathlib
import re

from pgai_agent_kanban.archive.lookup import task_dirs_with_archived
from pgai_agent_kanban.cm.release_version import release_version_of, task_release_version
from pgai_agent_kanban.lib.ledger_filename_contract import NUMBER_FIELD as _NUMBER_FIELD
from pgai_agent_kanban.task_status import read_section, read_state

__all__ = [
    "extract_item_ids_from_text",
    "is_negative_mention",
    "extract_claimed_item_ids_from_text",
    "item_id_from_filename",
    "newest_attempt_task_dirs",
    "derive_shipped_item_ids_from_tasks",
]

# The number is the ledger number field (four zero-padded digits, or five or
# six with no leading zero), so a five-digit number is read whole.
_ITEM_ID_PATTERN = re.compile(rf"\b(BUG|PRIORITY)-({_NUMBER_FIELD})\b", re.IGNORECASE)
_ITEM_ID_FILENAME_PATTERN = re.compile(rf"^(BUG|PRIORITY)-({_NUMBER_FIELD})\b", re.IGNORECASE)

# A whitespace-delimited token that carries an item identifier: a bare ID, a
# filename stem or filename (its slug may itself hold words such as
# "deferred"), or a whole path ending in one. Removed from a clause before
# the clause is read for negative wording, so a slug never reads as a
# statement about the item.
_ITEM_TOKEN_PATTERN = re.compile(rf"\S*\b(?:BUG|PRIORITY)-{_NUMBER_FIELD}\b\S*", re.IGNORECASE)

# Wording that says a clause names an item only to put it outside the task:
# not ticketed, out of scope, deferred, left unfixed, excluded, skipped.
# "Carries" is deliberately absent: a ride-along ticket "carries" the items
# it fixes. Matched case-insensitively with loose whitespace and hyphens.
_NEGATIVE_MENTION_PATTERN = re.compile(
    r"""
    \b(?:not|never|isn'?t|aren'?t|wasn'?t|no\s+longer)\s+
        (?:(?:been|being|yet|be|going\s+to\s+be)\s+)?
        (?:ticketed|fixed|addressed|covered|included|handled|planned|scheduled|
           tackled|implemented|in[\s-]+scope|part\s+of)\b
    | \bout[\s-]+of[\s-]+scope\b
    | \bun(?:ticketed|fixed|addressed|planned)\b
    | \bdefer(?:s|red|ring)?\b
    | \bpostpone[sd]?\b
    | \bwon'?t[\s-]+(?:be[\s-]+)?(?:fix(?:ed)?|do(?:ne)?|ticketed)\b
    | \bwont[\s-]do\b
    | \bleft\s+(?:open|running|unfixed|unticketed|alone|for\s+(?:a\s+)?(?:later|future|next))\b
    | \bexclude[sd]?\b
    | \bskip(?:s|ped)?\b
    | \b(?:no|without\s+a?)\s*(?:ticket|fix)\s+(?:for|in)\b
    """,
    re.IGNORECASE | re.VERBOSE,
)

# Clause boundaries inside one line: a sentence end (. ! ? ;) followed by
# whitespace, or a contrasting conjunction. A parenthetical is read as its
# own clause, apart from the sentence around it.
_CLAUSE_SPLIT_PATTERN = re.compile(
    r"(?<=[.!?;])\s+|,?\s+\b(?:but|whereas|while|however|although)\b\s+",
    re.IGNORECASE,
)
_PARENTHETICAL_PATTERN = re.compile(r"\(([^()]*)\)")

# The task that opens an attempt at a version, as the task materializer names
# it: CM-<date>-<number>-open-rc-<X-Y-Z>, the legacy CLAUDE- prefix allowed.
_OPEN_TASK_PATTERN = re.compile(r"\b(?:CLAUDE-)?CM-(\d{8})-(\d+)-open-rc-(\d+)-(\d+)-(\d+)\b", re.IGNORECASE)


def extract_item_ids_from_text(text: str) -> set[str]:
    """Return the set of BUG-NNNN / PRIORITY-NNNN identifiers found in text,
    normalised to an upper-case prefix (e.g. 'BUG-0001', 'PRIORITY-0004')."""
    return {f"{m.group(1).upper()}-{m.group(2)}" for m in _ITEM_ID_PATTERN.finditer(text)}


def _readme_clauses(text: str) -> list[str]:
    """Split README text into the clauses a mention is judged within: one
    per sentence of each line, with every parenthetical split out as a
    clause of its own."""
    clauses: list[str] = []
    for line in text.splitlines():
        for sentence in _CLAUSE_SPLIT_PATTERN.split(line):
            clauses.extend(_PARENTHETICAL_PATTERN.findall(sentence))
            remainder = _PARENTHETICAL_PATTERN.sub(" ", sentence)
            clauses.append(remainder)
    return [clause for clause in clauses if clause.strip()]


def is_negative_mention(clause: str) -> bool:
    """True when *clause* names its items only to put them outside the task
    (not ticketed, out of scope, deferred, left unfixed, skipped ...).

    The item tokens themselves -- IDs, filenames, paths -- are removed first,
    so wording inside a slug never counts.
    """
    return bool(_NEGATIVE_MENTION_PATTERN.search(_ITEM_TOKEN_PATTERN.sub(" ", clause)))


def extract_claimed_item_ids_from_text(text: str) -> set[str]:
    """Return the BUG-NNNN / PRIORITY-NNNN identifiers *text* claims to fix.

    An identifier counts when at least one clause naming it is not a
    negative mention (see is_negative_mention). A README that names an item
    only to say it is not ticketed, out of scope or deferred does not claim
    it. A bug-file path under ## Inputs -- the line the task
    materializer writes for every item a fix ticket owns -- is a clause with
    no other wording, so it always counts.
    """
    claimed: set[str] = set()
    for clause in _readme_clauses(text):
        ids = extract_item_ids_from_text(clause)
        if ids and not is_negative_mention(clause):
            claimed |= ids
    return claimed


def item_id_from_filename(name: str) -> str | None:
    """Return the normalised BUG-NNNN / PRIORITY-NNNN identifier a bundled
    item's filename starts with, or None when the name carries neither
    recognised prefix.

    An item whose filename cannot be resolved to an identifier is an item no
    DONE task can be shown to claim -- the caller treats it as unclaimed
    rather than assuming it shipped.
    """
    m = _ITEM_ID_FILENAME_PATTERN.match(name)
    if not m:
        return None
    return f"{m.group(1).upper()}-{m.group(2)}"


def _open_tasks_of(text: str, version: str) -> set[tuple[int, int]]:
    """The ``(date, number)`` of every open task of *version* that *text* names, as numbers."""
    return {
        (int(match.group(1)), int(match.group(2)))
        for match in _OPEN_TASK_PATTERN.finditer(text)
        if f"v{match.group(3)}.{match.group(4)}.{match.group(5)}" == version
    }


def newest_attempt_task_dirs(tasks_dir: pathlib.Path, version: str) -> list[pathlib.Path]:
    """The task folders of *version*'s newest attempt, live and archived, in any state.

    A folder counts when its README ``## Release Version`` names *version*
    (read through release_version_of, so "1.2.3" and "ai_v1.2.3" name
    v1.2.3) and its ``## Prerequisites`` names no open task of *version*
    older than the newest. The newest is the open task with the highest date
    and number among those the version's tasks name and the open tasks of
    the version that are folders themselves, so a ticket of a canceled
    attempt drops out once the version is planned again, whatever its state
    and whatever the newer tickets' states. A task that names no open task
    of the version counts as before. A version built once lists every one
    of its task folders. The order is task_dirs_with_archived's, by folder
    name; a *version* that names no release version lists nothing.
    """
    wanted = release_version_of(version)
    if not wanted:
        return []
    found: list[tuple[pathlib.Path, set[tuple[int, int]]]] = []
    opens: set[tuple[int, int]] = set()
    for task_dir in task_dirs_with_archived(pathlib.Path(tasks_dir)):
        readme_file = task_dir / "README.md"
        if not readme_file.is_file() or task_release_version(readme_file) != wanted:
            continue
        try:
            readme_text = readme_file.read_text(encoding="utf-8", errors="replace")
        except OSError:
            readme_text = ""
        named = _open_tasks_of(read_section(readme_text, "Prerequisites") or "", wanted)
        found.append((task_dir, named))
        opens |= named | _open_tasks_of(task_dir.name, wanted)
    newest = max(opens, default=None)
    return [task_dir for task_dir, named in found if not named or newest in named]


def derive_shipped_item_ids_from_tasks(tasks_dir: pathlib.Path, version: str) -> set[str]:
    """Scan tasks_dir for DONE tasks of *version* and extract the BUG-NNNN /
    PRIORITY-NNNN identifiers their READMEs claim
    (extract_claimed_item_ids_from_text()).

    A task is considered DONE when its status.md contains a ## State field whose
    value is 'DONE'. Only DONE tasks of *version*'s newest attempt
    (newest_attempt_task_dirs) contribute identifiers: their README
    ## Release Version names *version*, both sides read through
    release_version_of(), so "v1.2.3", "1.2.3" and "ai_v1.2.3" are the same
    release. A task with no Release Version, one naming another release, and
    one of an earlier, canceled attempt at the version contribute nothing,
    and a *version* that names no release version matches no task at all.

    The task folders archived from *tasks_dir*'s project
    (``<kanban_root>/archive/<project>/tasks``) are read as well
    (archive.lookup.task_dirs_with_archived), so a task still counts after an
    archive run or a ``delete`` moved its folder there. A *tasks_dir* outside
    the live-project shape has no archive.

    Returns a set of normalised identifier strings, e.g. {'BUG-0001', 'PRIORITY-0004'}.
    Returns an empty set if tasks_dir does not exist or is empty.

    An item is only included if a DONE task README claims it -- never
    inferred from the item file alone, and never from a README that names it
    only to say it is out of the task.
    """
    shipped: set[str] = set()
    # A DONE task from another release, or from an earlier attempt at this
    # one, is no evidence for this release.
    for task_dir in newest_attempt_task_dirs(pathlib.Path(tasks_dir), version):
        status_file = task_dir / "status.md"
        readme_file = task_dir / "README.md"

        if not status_file.is_file():
            continue

        # Only a DONE task counts; read_state is the one status.md reader.
        state_tokens = read_state(status_file).split()
        if not state_tokens or state_tokens[0] != "DONE":
            continue

        try:
            readme_text = readme_file.read_text(encoding="utf-8")
        except OSError:
            continue

        shipped |= extract_claimed_item_ids_from_text(readme_text)

    return shipped
