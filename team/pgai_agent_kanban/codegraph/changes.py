"""
changes.py — the files a checkout changed since a base, and the lines changed in each, read from git.

:func:`changed_since` is what :func:`.impact.impact` and
:func:`.docs_for.docs_for_changes` read when they are given no explicit
list of changed files: every file ``git diff`` in the checkout
root reports against a base, each with the line ranges its hunks change in
the file as it is now, and the base the diff ran against.

The base
--------
``base`` given  the commit that ref names (a branch, a tag, a commit, ``HEAD~3``:
                anything ``git rev-parse`` resolves), diffed against as is.
otherwise       the merge base of ``HEAD`` with the project's RC branch,
                ``<prefix>rc/<Active RC>``, while an RC is active; with ``Active RC``
                ``none`` (or no ``release-state.md``), the merge base with
                ``<prefix>main``. Active RC is read through the release-state loader
                (:func:`~pgai_agent_kanban.cm.read_state_field.read_release_state_field`),
                the prefix through :func:`~pgai_agent_kanban.lib.branch_prefix.branch_prefix_for_project_root`.

So a task worktree cut from the RC branch reports the task's own commits and
any uncommitted work in it: never the RC's own commits, and never only the
last commit's diff.

What counts as changed
----------------------
Every path ``git diff --name-status <base>`` reports for the working tree,
relative to the root (``--relative``, so a root below the repository's top
level sees only its own files), and every untracked file git does not
ignore. A rename reads as a deletion and an addition.

``added``     absent at the base, or untracked: the whole file changed.
``deleted``   absent from the working tree: the whole file, marked deleted.
``modified``  the new-side line ranges of its ``-U0`` hunks. A hunk that only
              removes lines touches the line before the removal and the line after
              it. A file with no hunk (a mode change, a binary file) changes no line.

Git runs read-only in the root (``rev-parse``, ``merge-base``, ``diff`` and
``ls-files``) through :func:`.builder._git`, which clears the variables that
would point git at another repository, sets ``GIT_OPTIONAL_LOCKS=0`` and
bounds each run with a timeout. Nothing is fetched, and nothing under the
root is written, its ``.git`` included: a ``git diff`` refreshes the stat
cache of the index it reads and rewrites that index, so the diffs and the
untracked-file listing read a copy of the root's index
(``git rev-parse --git-path index``) made for the one read in a
``git-index-*`` directory of the root's cache directory
(:attr:`~.builder.CacheLocation.graph_dir`), or of the framework temp root
when the cache cannot be written, and removed when the read ends. The copy
keeps the index's modification time, so git re-reads by content exactly the
racily clean entries it would re-read from the root's own index, and a
same-size edit made in the tick that wrote the index still reads as modified.

Refusals
--------
Each raises :class:`~.builder.BuildRefused` (exit 2 at the verb, a 422 on the
REST route) through :func:`_refuse`, with a remedy that reruns the subcommand
that asked (*asking*: ``impact`` unless the caller names another, such as
``docs-for --for-changes``) with a base or a changed-file list that does
resolve. A message that names the reader names that subcommand:

``codegraph_changes.not_a_checkout``         the root is not inside a git work tree.
``codegraph_changes.base_unresolved``        the given base names no commit; or the default
                                             base cannot be found (no such RC or main branch,
                                             no commit on ``HEAD``, or no shared history).
``codegraph_changes.release_state_invalid``  ``release-state.md``'s ``Active RC`` fails the loader.
``codegraph_changes.diff_failed``            ``git diff`` or ``git ls-files`` failed in the root.

Public API
----------
``changed_since(location, base=None, *, asking=IMPACT) -> GitChanges``  the changed paths and the base.
``resolve_base(location, base=None, *, asking=IMPACT) -> Base``          the base alone.
``Base``, ``BaseSource``, ``ChangedPath``, ``GitChanges``, ``Status``, ``IMPACT``

*location* is the :class:`~.builder.CacheLocation` of the project's root
(:func:`.builder.locate`), which names the project, its directory, the root
and the kanban root. *asking* is the subcommand reading the change and the
flags that pick its form, as a remedy reruns it: :data:`IMPACT` (``("impact",)``)
by default, ``("docs-for", "--for-changes")`` for docs-for's change form.
"""

from __future__ import annotations

import contextlib
import dataclasses
import enum
import os
import pathlib
import re
import shlex
import shutil
import tempfile
from collections.abc import Iterator
from typing import NoReturn

from pgai_agent_kanban.cm.read_state_field import ReleaseStateValidationError, read_release_state_field
from pgai_agent_kanban.codegraph import builder
from pgai_agent_kanban.lib.branch_prefix import branch_prefix_for_project_root
from pgai_agent_kanban.lib.temp_root import resolve_temp_root

__all__ = ["IMPACT", "Base", "BaseSource", "ChangedPath", "GitChanges", "Status", "changed_since", "resolve_base"]

# The subcommand a refusal names and its remedy reruns when the caller names none: impact, with no form flag.
IMPACT: tuple[str, ...] = ("impact",)

_RELEASE_STATE = "release-state.md"
_ACTIVE_RC = "Active RC"
_NO_RC = "none"
# The changed file a remedy names when the root offers no file to name.
_EXAMPLE_CHANGED = "README.md"
# Flags every diff runs with, so the operator's git config cannot reshape the output this module parses.
# ``--inter-hunk-context=0`` overrides ``diff.interHunkContext``, which would otherwise join nearby hunks and
# carry the unchanged lines between them into one hunk, even under ``-U0``.
_DIFF_FLAGS = ("--no-color", "--no-ext-diff", "--no-textconv", "--no-renames", "--relative", "--inter-hunk-context=0")
# The directory a read's copy of the root's index is made in, inside the cache directory.
_INDEX_COPY_PREFIX = "git-index-"
_INDEX_FILE = "index"
# ``@@ -old[,count] +new[,count] @@``: a missing count is 1.
_HUNK_RE = re.compile(rb"^@@\s+-(\d+)(?:,(\d+))?\s+\+(\d+)(?:,(\d+))?\s+@@")
_NEW_FILE_PREFIX = b"+++ "
_DST_PREFIX = b"b/"
# Git's C-style quoting of a path with special characters: one-letter escapes and three octal digits.
_ESCAPES = {b"a": 7, b"b": 8, b"t": 9, b"n": 10, b"v": 11, b"f": 12, b"r": 13, b'"': 34, b"\\": 92}
_OCTAL = frozenset(b"01234567")


class Status(enum.StrEnum):
    """How a path changed since the base."""

    ADDED = "added"
    MODIFIED = "modified"
    DELETED = "deleted"


class BaseSource(enum.StrEnum):
    """Where the base came from: given, or the merge base with the RC or the main branch."""

    GIVEN = "given"
    RC_MERGE_BASE = "rc_merge_base"
    MAIN_MERGE_BASE = "main_merge_base"


@dataclasses.dataclass(frozen=True)
class Base:
    """The commit a diff ran against: *ref* as given or the branch merged with, its *commit*, and its *source*."""

    ref: str
    commit: str
    source: BaseSource

    def to_dict(self) -> dict[str, str]:
        """``{"ref": ..., "commit": ..., "source": ...}``."""
        return {"ref": self.ref, "commit": self.commit, "source": self.source.value}


@dataclasses.dataclass(frozen=True)
class ChangedPath:
    """One changed path relative to the root, how it changed, and its changed new-side line *ranges*.

    ``ranges`` holds ``(start, end)`` pairs of 1-based inclusive line numbers,
    ``None`` for a whole-file change (added or deleted), an empty tuple when no line changed.
    """

    path: str
    status: Status
    ranges: tuple[tuple[int, int], ...] | None


@dataclasses.dataclass(frozen=True)
class GitChanges:
    """The base and every path changed since it, sorted by path."""

    base: Base
    paths: tuple[ChangedPath, ...]


# -- refusals ----------------------------------------------------------------


def _refuse(error: str, message: str, remedy: str) -> NoReturn:
    """Raise :class:`~.builder.BuildRefused`; the one site every changed-file refusal goes through."""
    # BLOCK-WORTHY: impact or docs-for answers nothing when it cannot say what changed. A root that
    # is not a git checkout, a base that names no commit, or an unreadable Active RC
    # would otherwise answer from a guessed base; each remedy names a base or a list that resolves.
    # CENSUS-ANCHOR: codegraph-changes-01
    raise builder.BuildRefused(error, message, remedy)


def _rerun(location: builder.CacheLocation, asking: tuple[str, ...], *words: str) -> str:
    """The installed verb's *asking* subcommand and form flags on *location*'s project and root, then *words*."""
    command = [
        builder.verb_command(location.kanban_root),
        "--project",
        shlex.quote(location.project),
        "--root",
        shlex.quote(str(location.root)),
    ]
    return " ".join(command + [shlex.quote(word) for word in (*asking, *words)])


def _example_file(root: pathlib.Path) -> str:
    """A file at the top of *root* a ``--changed`` remedy can name, else :data:`_EXAMPLE_CHANGED`."""
    try:
        names = sorted(entry.name for entry in os.scandir(root) if entry.is_file() and not entry.name.startswith("."))
    except OSError:
        names = []
    return names[0] if names else _EXAMPLE_CHANGED


def _fallback_remedy(location: builder.CacheLocation, asking: tuple[str, ...]) -> str:
    """A rerun that resolves: the merge base with the main branch, else ``HEAD``, else an explicit file."""
    root = location.root
    main = f"{branch_prefix_for_project_root(location.project_root)}main"
    for commit in (_merge_base(root, main), _commit(root, "HEAD")):
        if commit:
            return _rerun(location, asking, "--base", commit)
    return _rerun(location, asking, "--changed", _example_file(root))


# -- git ---------------------------------------------------------------------


def _text(output: bytes | None) -> str:
    return output.decode("ascii", errors="replace").strip() if output else ""


def _commit(root: pathlib.Path, ref: str) -> str:
    """The full commit id *ref* names in *root*, or ``""``; a ref starting with ``-`` names nothing."""
    if not ref or ref.startswith("-"):
        return ""
    return _text(builder._git(root, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}"))


def _merge_base(root: pathlib.Path, branch: str) -> str:
    """The merge base of ``HEAD`` with local *branch* in *root*, or ``""`` when either is missing or unrelated."""
    tip = _commit(root, f"refs/heads/{branch}")
    if not tip or not _commit(root, "HEAD"):
        return ""
    return _text(builder._git(root, "merge-base", "HEAD", tip))


def _require_checkout(location: builder.CacheLocation, asking: tuple[str, ...]) -> None:
    root = location.root
    if builder._git(root, "rev-parse", "--is-inside-work-tree") != b"true\n":
        _refuse(
            "codegraph_changes.not_a_checkout",
            f"{root} is not inside a git work tree, so {asking[0]} cannot read what changed there; "
            "name the changed files instead",
            _rerun(location, asking, "--changed", _example_file(root)),
        )


def _active_rc(location: builder.CacheLocation, asking: tuple[str, ...]) -> str:
    """The project's ``Active RC``: ``none`` or ``vX.Y.Z``; refused when the loader refuses the field."""
    path = location.project_root / _RELEASE_STATE
    try:
        return read_release_state_field(str(path), _ACTIVE_RC)
    except ReleaseStateValidationError as exc:
        _refuse(
            "codegraph_changes.release_state_invalid",
            f"the default base needs {path}'s Active RC, which the release-state loader refused: "
            + " ".join(str(exc).split()),
            _fallback_remedy(location, asking),
        )


def resolve_base(
    location: builder.CacheLocation, base: str | None = None, *, asking: tuple[str, ...] = IMPACT
) -> Base:
    """The commit *location*'s root is diffed against, as the module docstring describes.

    Raises:
        BuildRefused: the root is not a git checkout, *base* names no commit,
            the default base cannot be found, or Active RC is unreadable;
            each remedy reruns *asking*.
    """
    _require_checkout(location, asking)
    root = location.root
    given = base.strip() if base is not None else ""
    if given:
        commit = _commit(root, given)
        if not commit:
            _refuse(
                "codegraph_changes.base_unresolved",
                f"--base {given!r} names no commit in {root}",
                _fallback_remedy(location, asking),
            )
        return Base(given, commit, BaseSource.GIVEN)
    prefix = branch_prefix_for_project_root(location.project_root)
    active = _active_rc(location, asking)
    if active == _NO_RC:
        branch, source = f"{prefix}main", BaseSource.MAIN_MERGE_BASE
        why = "no RC is active, so the default base is the merge base with the main branch"
    else:
        branch, source = f"{prefix}rc/{active}", BaseSource.RC_MERGE_BASE
        why = f"RC {active} is active, so the default base is the merge base with its branch"
    commit = _merge_base(root, branch)
    if not commit:
        _refuse(
            "codegraph_changes.base_unresolved",
            f"{why}, but HEAD in {root} has no merge base with a local branch {branch} "
            "(the branch is missing, HEAD has no commit, or they share no history)",
            _fallback_remedy(location, asking),
        )
    return Base(branch, commit, source)


def _unquote(raw: bytes) -> bytes:
    """A path as git printed it, without git's C-style quotes when it has them."""
    if len(raw) < 2 or not (raw.startswith(b'"') and raw.endswith(b'"')):
        return raw
    body, out, at = raw[1:-1], bytearray(), 0
    while at < len(body):
        if body[at : at + 1] == b"\\":
            digits, escape = body[at + 1 : at + 4], body[at + 1 : at + 2]
            if len(digits) == 3 and set(digits) <= _OCTAL:
                out.append(int(digits, 8) & 0xFF)
                at += 4
                continue
            if escape in _ESCAPES:
                out.append(_ESCAPES[escape])
                at += 2
                continue
        out += body[at : at + 1]
        at += 1
    return bytes(out)


def _new_path(line: bytes) -> str | None:
    """The new-side path of a ``+++`` header line, relative to the root; ``None`` for ``/dev/null``."""
    raw = _unquote(line[len(_NEW_FILE_PREFIX) :].rstrip(b"\r\n").rstrip(b"\t"))
    if not raw.startswith(_DST_PREFIX):
        return None
    return os.fsdecode(raw[len(_DST_PREFIX) :])


def _hunk_ranges(diff: bytes) -> dict[str, list[tuple[int, int]]]:
    """The new-side line ranges of every hunk in a ``-U0`` *diff*, by new-side path.

    Each hunk's own lines are skipped by its counts, so a changed line that
    itself starts with ``+++ `` or ``@@`` is never read as a header.
    """
    ranges: dict[str, list[tuple[int, int]]] = {}
    current: str | None = None
    pending = 0
    for line in diff.split(b"\n"):
        if pending:
            if not line.startswith(b"\\"):
                pending -= 1
            continue
        if line.startswith(_NEW_FILE_PREFIX):
            current = _new_path(line)
            continue
        match = _HUNK_RE.match(line)
        if match is None or current is None:
            continue
        old_count = int(match.group(2) or 1)
        start, count = int(match.group(3)), int(match.group(4) or 1)
        pending = old_count + count
        if count:
            ranges.setdefault(current, []).append((start, start + count - 1))
        else:
            # Lines removed after new-side line *start*: touch both lines around the removal.
            ranges.setdefault(current, []).append((max(start, 1), start + 1))
    return ranges


@contextlib.contextmanager
def _index_copy(location: builder.CacheLocation) -> Iterator[pathlib.Path]:
    """A copy of the root's git index, for git to read and refresh in place of the root's own; removed after.

    The copy keeps the index's own modification time. Git compares a file whose cached stat still matches by
    content only when the entry is racily clean, its mtime no older than the index file's, so a copy stamped
    later would hide a same-size rewrite made within the timestamp tick that wrote the index.

    The copy sits in a new directory of the root's cache directory, else of the framework temp root. A root
    with no index yet (no file ever staged) gets a path that does not exist, which git reads the same way.
    """
    source_text = builder._git(location.root, "rev-parse", "--git-path", _INDEX_FILE)
    source = location.root / os.fsdecode(source_text).strip() if source_text else None
    try:
        location.graph_dir.mkdir(parents=True, exist_ok=True)
        directory = pathlib.Path(tempfile.mkdtemp(prefix=_INDEX_COPY_PREFIX, dir=location.graph_dir))
    except OSError:
        scratch = pathlib.Path(resolve_temp_root(location.kanban_root))
        scratch.mkdir(parents=True, exist_ok=True)
        directory = pathlib.Path(tempfile.mkdtemp(prefix=_INDEX_COPY_PREFIX, dir=scratch))
    copy = directory / _INDEX_FILE
    try:
        if source is not None and source.is_file():
            shutil.copy2(source, copy)
        yield copy
    finally:
        shutil.rmtree(directory, ignore_errors=True)


def _git_or_refuse(
    location: builder.CacheLocation, asking: tuple[str, ...], *args: str, index_file: pathlib.Path | None = None
) -> bytes:
    output = builder._git(location.root, *args, index_file=index_file)
    if output is None:
        _refuse(
            "codegraph_changes.diff_failed",
            f"git {' '.join(args[:2])} failed in {location.root}, so {asking[0]} cannot read what changed",
            _rerun(location, asking, "--changed", _example_file(location.root)),
        )
    return output


def _statuses(
    location: builder.CacheLocation, commit: str, asking: tuple[str, ...], index_file: pathlib.Path
) -> dict[str, Status]:
    """Every path the working tree changed since *commit*, plus untracked files git does not ignore.

    *index_file* is the copy of the root's index git reads (:func:`_index_copy`).
    """
    listed = _git_or_refuse(
        location, asking, "diff", *_DIFF_FLAGS, "--name-status", "-z", commit, "--", index_file=index_file
    )
    fields = [os.fsdecode(field) for field in listed.split(b"\0")]
    found: dict[str, Status] = {}
    at = 0
    while at + 1 < len(fields):
        letter = fields[at][:1]
        if letter in ("R", "C") and at + 2 < len(fields):
            # Not produced under --no-renames; a rename reads as its old path deleted and its new one added.
            if letter == "R":
                found[fields[at + 1]] = Status.DELETED
            found[fields[at + 2]] = Status.ADDED
            at += 3
            continue
        if fields[at + 1]:
            found[fields[at + 1]] = {"A": Status.ADDED, "D": Status.DELETED}.get(letter, Status.MODIFIED)
        at += 2
    untracked = _git_or_refuse(location, asking, "ls-files", "-z", "-o", "--exclude-standard", index_file=index_file)
    for raw in untracked.split(b"\0"):
        path = os.fsdecode(raw)
        if path and not path.endswith("/"):
            found.setdefault(path, Status.ADDED)
    return found


def changed_since(
    location: builder.CacheLocation, base: str | None = None, *, asking: tuple[str, ...] = IMPACT
) -> GitChanges:
    """Every path *location*'s root changed since the base, with its line ranges, as the module docstring says.

    Raises:
        BuildRefused: as :func:`resolve_base`, or git cannot list the changes; each remedy reruns *asking*.
    """
    resolved = resolve_base(location, base, asking=asking)
    with _index_copy(location) as index_file:
        statuses = _statuses(location, resolved.commit, asking, index_file)
        modified = [path for path, status in statuses.items() if status is Status.MODIFIED]
        hunks: dict[str, list[tuple[int, int]]] = {}
        if modified:
            diff = _git_or_refuse(
                location,
                asking,
                "diff",
                *_DIFF_FLAGS,
                "-U0",
                "--src-prefix=a/",
                "--dst-prefix=b/",
                resolved.commit,
                "--",
                index_file=index_file,
            )
            hunks = _hunk_ranges(diff)
    paths = []
    for path in sorted(statuses):
        status = statuses[path]
        ranges = tuple(hunks.get(path, ())) if status is Status.MODIFIED else None
        paths.append(ChangedPath(path, status, ranges))
    return GitChanges(resolved, tuple(paths))
