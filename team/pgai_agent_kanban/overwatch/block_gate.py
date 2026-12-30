"""
block_gate.py — what OVERWATCH's block triage reads and saves for a task the
CODER/WRITER completion gate refused.

The completion gate (``coder_writer_completion_gate`` in
``team/scripts/lib/wake_lifecycle.sh``) refuses a done-claim with one of
three Block Record reason codes; the triage executor
(:mod:`pgai_agent_kanban.overwatch.block_triage`) acts on each through the
pieces here:

``gate_merge_not_found``
    :func:`gate_merge_facts` supplies the classifier's two preconditions:
    ``branch_ancestor_of_source`` (the feature branch is already an ancestor
    of the source branch) and, only when it is not, ``merge_tree_clean``
    (``merge-tree --write-tree`` of the source branch and the feature branch
    finds no conflict). An ancestor is closed by :func:`recompute_gate`, which runs
    the gate's checks again, read-only, and passes only when they all pass
    and a merge commit on the source branch brings the branch tip in (the
    ``--no-ff`` merge that records the task's work landing). A clean
    merge-tree is the owner's to merge; a conflict stays with a human.
``gate_dirty_worktree``
    :func:`snapshot_dirty_worktree` saves the worktree's uncommitted changes
    to ``artifacts/block-evidence/dirty.patch`` (tracked changes against
    HEAD, plus every untracked file as a new-file diff, binary-safe and
    whatever the diff settings, so ``git apply`` restores them) and lists the untracked files in
    ``untracked.txt``; ``dirty.patch.sha256`` records the patch hash in
    ``sha256sum`` format. Nothing is committed, staged or cleaned. Its
    reading and writing (:func:`read_uncommitted_changes`,
    :func:`write_uncommitted_changes`) take a worktree path, so a forced
    reset saves a worktree it is about to remove the same way, and so does
    the wake before it removes the worktree of a closed task (the
    ``save-uncommitted`` command below). A patch with the same content as
    one already in the folder is not written again.
``gate_empty_commit``
    :func:`empty_commit_shas` names the empty non-merge commits the gate
    found, recomputed with the gate's own ``find_empty_commits``, else read
    from the refusal text in ``## Blockers``.

Recomputing the gate
--------------------
:func:`recompute_gate` runs the completion gate's three checks with
read-only git and changes nothing: no ref moves and no reflog grows.

1. Merge: the feature branch is an ancestor of the source branch; when the
   branch ref is gone, the gate's fallbacks (the worktree is on the source
   branch, a recent source-branch subject names the branch, or the
   worktree's HEAD commit is an ancestor of the source branch).
2. Cleanliness: ``git status --porcelain`` in the task worktree is empty.
3. Empty commits: when the source branch's tip is this task's own merge
   (its second parent is the branch tip), ``<source>^..<branch>`` holds no
   empty non-merge commit (``lint_rc_empty_commits.find_empty_commits``,
   the function the gate itself runs).

Where the gate passes without looking — the worktree directory is gone —
the recompute still runs the merge and empty-commit checks against the dev
tree, whose refs every worktree shares, and skips only the cleanliness
check. Before a task is closed it also requires the ``--no-ff`` merge
commit; a branch that is an ancestor only by a fast-forward, or because it
never moved, is not evidence the work landed and stays with a human.

Every git call goes through :mod:`readonly_git`. A read that fails is never
taken as a pass: facts come back False (the classifier then escalates) and
the actions raise :class:`GateTriageError` (the executor then escalates).

Usage (import):
    from pgai_agent_kanban.overwatch.block_gate import (
        gate_merge_facts, recompute_gate, snapshot_dirty_worktree,
        empty_commit_shas, GateTriageError,
    )

Usage (command line; the wake's sweep of closed tasks' worktrees runs it):
    python3 -m pgai_agent_kanban.overwatch.block_gate save-uncommitted \
        --worktree WORKTREE --evidence-dir TASK_DIR/artifacts/block-evidence

    Saves WORKTREE's uncommitted changes as the three evidence files and
    prints one line naming the patch (nothing when there is nothing to
    save). Exit 0 when the worktree holds nothing that would be lost by
    removing it; exit 1, with the reason on stdout, when it must stay: git
    cannot read it, an untracked file is over UNTRACKED_FILE_LIMIT or
    unreadable, a folder is a git repository of its own, or the files cannot
    be written.
"""

from __future__ import annotations

import argparse
import dataclasses
import datetime
import hashlib
import importlib.util
import os
import pathlib
import re
import sys
from pathlib import Path
from collections.abc import Callable

# Run by file path, this module has no parent package; put its own package
# root first on sys.path so the imports below resolve from the same tree.
if not __package__:
    _OWN_PACKAGE_ROOT = str(pathlib.Path(__file__).resolve().parents[2])
    if _OWN_PACKAGE_ROOT not in sys.path:
        sys.path.insert(0, _OWN_PACKAGE_ROOT)

from pgai_agent_kanban.lib.atomic_write import atomic_write  # noqa: E402
from pgai_agent_kanban.lib.timeutil import format_iso  # noqa: E402
from pgai_agent_kanban.overwatch.block_record import BlockRecord  # noqa: E402
from pgai_agent_kanban.overwatch.block_requeue import GitTarget, GitTargetError, resolve_git_target  # noqa: E402
from pgai_agent_kanban.overwatch.readonly_git import run_readonly_git  # noqa: E402
from pgai_agent_kanban.task_status import read_section  # noqa: E402

#: Evidence file names a dirty-worktree snapshot writes (a name already taken
#: gets a -2, -3... suffix before its extension).
DIRTY_PATCH_NAME = "dirty.patch"
UNTRACKED_LIST_NAME = "untracked.txt"

#: Bytes an untracked file may hold and still be saved into dirty.patch; a
#: larger one is listed in untracked.txt as not saved.
UNTRACKED_FILE_LIMIT = 5_000_000

#: Source-branch subjects the gate searches for a merge naming the branch.
GATE_MERGE_LOG_DEPTH = 50

#: The recomputed gate's check labels (GateVerdict.check).
CHECK_MERGE = "merge-into-source"
CHECK_CLEAN = "cleanliness"
CHECK_EMPTY = "empty-commit"
CHECK_ALL = "all"

_ATOMIC_PREFIX = ".block_gate_tmp_"
_SHA_RE = re.compile(r"\b[0-9a-f]{40}\b")

#: The gate's own empty-commit finder, beside this package in every tree
#: (team/scripts/ in the dev tree, scripts/ in the install).
_EMPTY_COMMIT_LINT = Path(__file__).resolve().parents[2] / "scripts" / "lint_rc_empty_commits.py"


class GateTriageError(Exception):
    """A gate-class action cannot be taken; the message says why."""


# ---------------------------------------------------------------------------
# Git reads
# ---------------------------------------------------------------------------


def _ok(repo: Path, *args: str) -> bool | None:
    """True / False for a git call's exit 0 / 1; None when it could not run."""
    result = run_readonly_git(repo, *args)
    if result is None or result.returncode not in (0, 1):
        return None
    return result.ok


def _rev(repo: Path, rev: str) -> str:
    result = run_readonly_git(repo, "rev-parse", "--verify", "--quiet", rev)
    return result.stdout.strip() if result is not None and result.ok else ""


def is_ancestor(repo: Path, ancestor: str, descendant: str) -> bool | None:
    """Whether *ancestor* is an ancestor of *descendant* (None: unreadable)."""
    return _ok(repo, "merge-base", "--is-ancestor", ancestor, descendant)


def _target(task_dir: Path, record: BlockRecord) -> GitTarget:
    try:
        return resolve_git_target(task_dir, record)
    except GitTargetError as exc:
        raise GateTriageError(str(exc)) from exc


# ---------------------------------------------------------------------------
# gate_merge_not_found: facts and the read-only gate recompute
# ---------------------------------------------------------------------------


def merge_tree_conflicts(target: GitTarget) -> list[str] | None:
    """The paths ``merge-tree --write-tree`` of the source branch and the
    feature branch reports in conflict: ``[]`` for a clean merge, None when it could not be computed."""
    if not target.branch_present or target.source is None:
        return None
    result = run_readonly_git(
        target.repo,
        "merge-tree",
        "--write-tree",
        "--name-only",
        "--no-messages",
        f"refs/heads/{target.source}",
        f"refs/heads/{target.branch}",
    )
    if result is None or result.returncode not in (0, 1):
        return None
    if result.ok:
        return []
    # Exit 1: the first line is the tree, the conflicted paths follow.
    return [line for line in result.stdout.splitlines()[1:] if line.strip()]


def gate_merge_facts(task_dir: Path, record: BlockRecord | None) -> dict:
    """The classifier facts for a ``gate_merge_not_found`` block.

    ``branch_ancestor_of_source`` is always supplied (False when unreadable,
    so the record's block-time ``merged=`` evidence never stands in for a
    fresh read); ``merge_tree_clean`` only when the branch is not an
    ancestor. ``conflicts`` names the conflicted paths for the diagnosis.
    """
    facts: dict = {"branch_ancestor_of_source": False}
    if record is None:
        return facts
    try:
        target = resolve_git_target(task_dir, record)
    except GitTargetError:
        return facts
    if not target.branch_present or target.source is None:
        return facts
    ancestor = is_ancestor(target.repo, f"refs/heads/{target.branch}", f"refs/heads/{target.source}")
    facts["branch_ancestor_of_source"] = ancestor is True
    if ancestor is not True:
        conflicts = merge_tree_conflicts(target)
        facts["merge_tree_clean"] = conflicts == []
        if conflicts:
            facts["conflicts"] = ", ".join(conflicts)
    return facts


@dataclasses.dataclass(frozen=True)
class GateVerdict:
    """The recomputed gate: passed, or the check that refused and why."""

    passed: bool
    check: str
    detail: str


def _load_empty_commit_finder() -> Callable:
    spec = importlib.util.spec_from_file_location("lint_rc_empty_commits", _EMPTY_COMMIT_LINT)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {_EMPTY_COMMIT_LINT}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.find_empty_commits


def _own_merge_range(target: GitTarget) -> str | None:
    """``<source>^..<branch>`` when the source tip is this branch's own merge
    (second parent == branch tip), the gate's precondition for its
    empty-commit check; None otherwise."""
    if not target.branch_present or target.source is None:
        return None
    tip = _rev(target.repo, f"refs/heads/{target.branch}")
    second_parent = _rev(target.repo, f"refs/heads/{target.source}^2")
    if tip and second_parent and tip == second_parent:
        return f"refs/heads/{target.source}^..refs/heads/{target.branch}"
    return None


def gate_empty_commits(target: GitTarget) -> list[str] | None:
    """The empty non-merge commits the gate's empty-commit check finds:
    ``[]`` when none (or the check does not apply), None when it cannot run."""
    span = _own_merge_range(target)
    if span is None:
        return []
    try:
        finder = _load_empty_commit_finder()
        return [found.sha for found in finder(target.repo, span)]
    except (ImportError, OSError, ValueError, AttributeError):
        return None


def _merge_check(target: GitTarget) -> GateVerdict:
    """The gate's merge check (see the module docstring), read-only."""
    repo, branch, source = target.git_dir, target.branch, target.source
    if source is None:
        return GateVerdict(False, CHECK_MERGE, f"the source branch {target.source_written} does not exist")
    if target.branch_present:
        ancestor = is_ancestor(repo, f"refs/heads/{branch}", f"refs/heads/{source}")
        if ancestor is None:
            return GateVerdict(False, CHECK_MERGE, f"git could not tell whether {branch} is merged into {source}")
        if ancestor:
            return GateVerdict(True, CHECK_MERGE, f"{branch} is an ancestor of {source}")
        return GateVerdict(False, CHECK_MERGE, f"{branch} is not merged into {source}")
    if target.worktree is not None:
        head = run_readonly_git(target.worktree, "rev-parse", "--abbrev-ref", "HEAD")
        if head is not None and head.ok and head.stdout.strip() == source:
            return GateVerdict(True, CHECK_MERGE, f"the worktree is on {source}")
    subjects = run_readonly_git(repo, "log", "--format=%s", f"-{GATE_MERGE_LOG_DEPTH}", f"refs/heads/{source}")
    if subjects is not None and subjects.ok and branch in subjects.stdout:
        return GateVerdict(True, CHECK_MERGE, f"a merge commit naming {branch} is in {source}'s recent history")
    if target.worktree is not None:
        head_commit = _rev(target.worktree, "HEAD")
        if head_commit and is_ancestor(repo, head_commit, f"refs/heads/{source}") is True:
            return GateVerdict(True, CHECK_MERGE, f"the worktree's commit {head_commit} is an ancestor of {source}")
    return GateVerdict(
        False, CHECK_MERGE, f"{branch} no longer exists and no evidence of its merge into {source} was found"
    )


def recompute_gate(target: GitTarget) -> GateVerdict:
    """Run the completion gate's three checks again, read-only (module docstring)."""
    merge = _merge_check(target)
    if not merge.passed:
        return merge
    details = [merge.detail]
    if target.worktree is not None:
        dirty = run_readonly_git(target.worktree, "status", "--porcelain")
        if dirty is None or not dirty.ok:
            return GateVerdict(False, CHECK_CLEAN, f"git could not read the status of {target.worktree}")
        if dirty.stdout.strip():
            paths = "; ".join(line.strip() for line in dirty.stdout.splitlines() if line.strip())
            return GateVerdict(False, CHECK_CLEAN, f"the worktree {target.worktree} has uncommitted changes ({paths})")
        details.append("the worktree is clean")
    else:
        details.append("the worktree is gone, so there is nothing uncommitted to check")
    empty = gate_empty_commits(target)
    if empty is None:
        return GateVerdict(False, CHECK_EMPTY, "the empty-commit check could not run")
    if empty:
        return GateVerdict(False, CHECK_EMPTY, f"{target.branch} carries empty commit(s) {', '.join(empty)}")
    details.append("no empty commit")
    return GateVerdict(True, CHECK_ALL, "; ".join(details))


def landing_merge(target: GitTarget) -> str | None:
    """The merge commit on the source branch's first-parent history that
    brings the branch tip in as a non-first parent, or None."""
    if not target.branch_present or target.source is None:
        return None
    tip = _rev(target.repo, f"refs/heads/{target.branch}")
    if not tip:
        return None
    merges = run_readonly_git(
        target.repo,
        "rev-list",
        "--first-parent",
        "--merges",
        "--parents",
        f"{tip}..refs/heads/{target.source}",
    )
    if merges is None or not merges.ok:
        return None
    for line in merges.stdout.splitlines():
        shas = line.split()
        if len(shas) >= 3 and tip in shas[2:]:
            return shas[0]
    return None


def recompute_gate_for_task(task_dir: Path, record: BlockRecord) -> str:
    """Close-out check for an already-merged branch: the recomputed gate must
    pass and a merge commit must bring the branch in.

    Returns:
        A one-line account of what passed, for the Triage Note.

    Raises:
        GateTriageError: the branch is not (or no longer) an ancestor, no
            merge commit brings it in, or a recomputed check refuses.
    """
    target = _target(task_dir, record)
    if not target.branch_present:
        raise GateTriageError(f"the feature branch {target.branch} no longer exists, so its merge cannot be recomputed")
    verdict = recompute_gate(target)
    if not verdict.passed:
        raise GateTriageError(
            f"the recomputed completion gate still refuses at its {verdict.check} check: {verdict.detail}"
        )
    merge = landing_merge(target)
    if merge is None:
        raise GateTriageError(
            f"{target.branch} is an ancestor of {target.source}, but no merge commit on {target.source} brings it in "
            "(a fast-forward, or a branch that never moved), so the task's work is not shown to have landed"
        )
    return (
        f"completion gate recomputed read-only and passes ({verdict.detail}); merge commit {merge} on {target.source}"
    )


# ---------------------------------------------------------------------------
# gate_dirty_worktree: the uncommitted-changes snapshot
# ---------------------------------------------------------------------------


@dataclasses.dataclass(frozen=True)
class DirtySnapshot:
    """The written dirty-worktree evidence."""

    patch: Path
    untracked: Path
    checksum: Path
    sha256: str
    tracked_changes: bool
    untracked_saved: int
    untracked_skipped: int
    #: True when a patch with the same content was already in the folder and nothing was written.
    already_saved: bool = False


def _unique(directory: Path, name: str) -> Path:
    stem, dot, ext = name.partition(".")
    target = directory / name
    n = 2
    while target.exists():
        target = directory / f"{stem}-{n}{dot}{ext}"
        n += 1
    return target


def _exact(text: str) -> bytes:
    return text.encode("utf-8", "surrogateescape")


def _write_bytes(path: Path, data: bytes) -> None:
    # latin-1 maps every byte to one code point and back, so the bytes land unchanged.
    atomic_write(path, data.decode("latin-1"), prefix=_ATOMIC_PREFIX, encoding="latin-1")


#: The file ``python3 -m venv`` and virtualenv write at the top of an
#: environment; a folder holding it that git tracks no file in is not work and
#: is not saved (the completion gate leaves it out of what it counts as
#: uncommitted too). In a folder git tracks a file in, only the installed
#: packages (``VENV_PACKAGES``, below the folder) are left out.
VENV_MARKER = "pyvenv.cfg"
VENV_PACKAGES = "lib/python3."

#: Flags both ``git diff`` calls of the save run with, so neither the user's
#: nor the repository's diff settings (an external diff program, colour, a
#: textconv or command driver, no prefix, less context, the submodule format
#: or which submodules are shown) change the patch ``git apply`` must take
#: back. ``--ignore-submodules=untracked`` is what ``git diff`` does when
#: nothing is set.
PATCH_DIFF_FLAGS = (
    "--no-color",
    "--no-ext-diff",
    "--no-textconv",
    "--submodule=short",
    "--ignore-submodules=untracked",
    "--src-prefix=a/",
    "--dst-prefix=b/",
    "-U3",
)

#: The mode git gives a new link, and the one it gives a repository staged inside another.
_LINK_MODE = "120000"
_REPOSITORY_MODE = "160000"

#: Why a path git prints no diff of is left out of the patch.
_NO_DIFF_REASON = "a git repository of its own"

#: How git quotes a path byte in a patch header: these by name, every other
#: byte below a space, from 0x7f up, or a quote or backslash, in octal.
_C_ESCAPES = {7: b"\\a", 8: b"\\b", 9: b"\\t", 10: b"\\n", 11: b"\\v", 12: b"\\f", 13: b"\\r", 34: b'\\"', 92: b"\\\\"}


class NotAWorktree(GateTriageError):
    """git cannot read the folder as a worktree of its own (its registration is gone)."""


@dataclasses.dataclass(frozen=True)
class UncommittedChanges:
    """A worktree's uncommitted changes, read and not yet written."""

    worktree: Path
    patch: bytes
    untracked_lines: tuple[str, ...]
    tracked_paths: int
    tracked_changes: bool
    untracked_saved: int
    skipped: tuple[str, ...]

    @property
    def paths(self) -> int:
        """Every uncommitted path: changed tracked files plus untracked files, saved or not."""
        return self.tracked_paths + self.untracked_saved + len(self.skipped)


def _git_quoted(path: bytes) -> bytes:
    """*path* as git writes it in a patch header: as it is, or C-quoted when a byte needs it."""
    if not any(byte < 0x20 or byte >= 0x7F or byte in (34, 92) for byte in path):
        return path
    quoted = b"".join(
        _C_ESCAPES.get(byte, b"\\%03o" % byte if byte < 0x20 or byte >= 0x7F else bytes((byte,))) for byte in path
    )
    return b'"' + quoted + b'"'


def _link_diff(worktree: Path, rel: str, target: bytes) -> bytes:
    """The new-file diff git writes for an untracked link *rel* to *target* (git writes none for a link to a folder)."""
    fmt = run_readonly_git(worktree, "rev-parse", "--show-object-format")
    algorithm = fmt.stdout.strip() if fmt is not None and fmt.ok else ""
    if algorithm not in ("sha1", "sha256"):
        algorithm = "sha1"
    blob = hashlib.new(algorithm, b"blob %d\0" % len(target) + target).hexdigest()[:7].encode()
    name = os.fsencode(rel)
    new = _git_quoted(b"b/" + name)
    return b"".join(
        (
            b"diff --git " + _git_quoted(b"a/" + name) + b" " + new + b"\n",
            b"new file mode " + _LINK_MODE.encode() + b"\n",
            b"index 0000000.." + blob + b"\n",
            b"--- /dev/null\n",
            b"+++ " + new + (b"\t" if b" " in name else b"") + b"\n",
            b"@@ -0,0 +1 @@\n+" + target + b"\n\\ No newline at end of file\n",
        )
    )


def _new_repositories(raw: str) -> list[str]:
    """The paths ``git diff --raw -z`` shows going to a repository (mode 160000) from anything else."""
    fields = raw.split("\0")
    found = []
    for meta, rel in zip(fields[0::2], fields[1::2]):
        modes = meta.lstrip(":").split()
        if len(modes) >= 2 and modes[1] == _REPOSITORY_MODE and modes[0] != _REPOSITORY_MODE:
            found.append(rel)
    return found


def _left_out_prefixes(worktree: Path, untracked: list[str]) -> list[str]:
    """The path prefixes of the virtual environments among *untracked* that are not saved.

    A folder holding an untracked ``pyvenv.cfg`` is left out whole when git
    tracks no file below it, else only its installed packages are. One
    ``git ls-files`` asks for every such folder at once.
    """
    venvs = sorted({rel.rpartition("/")[0] + "/" for rel in untracked if rel.endswith("/" + VENV_MARKER)})
    if not venvs:
        return []
    known = run_readonly_git(worktree, "ls-files", "-z", "--", *(f":(literal){v}" for v in venvs), exact_bytes=True)
    if known is None or not known.ok:
        raise GateTriageError(f"git could not read the tracked files in {worktree}")
    tracked = [rel for rel in known.stdout.split("\0") if rel]
    return [v + VENV_PACKAGES if any(rel.startswith(v) for rel in tracked) else v for v in venvs]


def read_uncommitted_changes(worktree: Path) -> UncommittedChanges | None:
    """Read *worktree*'s uncommitted changes; None when there is nothing to save.

    Reads ``git diff --binary HEAD`` (tracked changes, staged or not),
    ``git ls-files --others --exclude-standard`` (untracked files) and
    ``git diff --no-index --binary /dev/null <file>`` per untracked file,
    every diff with ``PATCH_DIFF_FLAGS`` so the patch is the same whatever
    the diff settings. Ignored files are not uncommitted work, and neither
    is a virtual environment: a folder holding an untracked ``pyvenv.cfg``
    is not read when git tracks no file below it, and only its installed
    packages are not read when it does. A worktree with no index file
    (``git worktree add`` stopped half way) reports every file as deleted
    but holds no work, so it reads as None. A link git writes no diff of (a
    link to a folder) is written as git writes a link to a file. A path the
    patch cannot hold is listed in ``skipped`` and left out of the patch: an
    untracked file over ``UNTRACKED_FILE_LIMIT`` bytes or unreadable, and a
    git repository of its own, untracked or newly staged. Changes nothing.

    Raises:
        NotAWorktree: git does not read *worktree* as the top of a worktree
            (a folder below another repository is not read as part of it).
        GateTriageError: a git read fails.
    """
    top = run_readonly_git(worktree, "rev-parse", "--show-toplevel")
    if top is None or not top.ok or Path(top.stdout.strip()).resolve() != worktree.resolve():
        raise NotAWorktree(f"git cannot read {worktree} as a worktree (its registration is gone)")
    index = run_readonly_git(worktree, "rev-parse", "--git-path", "index")
    if index is None or not index.ok:
        raise GateTriageError(f"git could not read the uncommitted changes in {worktree}")
    if not (worktree / index.stdout.strip()).is_file():
        return None
    tracked = run_readonly_git(worktree, "diff", *PATCH_DIFF_FLAGS, "--binary", "HEAD", exact_bytes=True)
    raw = run_readonly_git(
        worktree, "diff", "--raw", "-z", "--no-renames", "--ignore-submodules=dirty", "HEAD", exact_bytes=True
    )
    listed = run_readonly_git(worktree, "ls-files", "--others", "--exclude-standard", "-z")
    if any(result is None or not result.ok for result in (tracked, raw, listed)):
        raise GateTriageError(f"git could not read the uncommitted changes in {worktree}")
    untracked = [p for p in listed.stdout.split("\0") if p]
    left_out = _left_out_prefixes(worktree, untracked)
    tracked_bytes = _exact(tracked.stdout)
    patch = bytearray(tracked_bytes)
    nested = _new_repositories(raw.stdout)
    untracked_lines = [f"{rel}\t(not saved in {DIRTY_PATCH_NAME}: {_NO_DIFF_REASON})" for rel in nested]
    skipped = list(nested)
    saved = 0
    for rel in untracked:
        if any(rel.startswith(prefix) for prefix in left_out):
            continue
        try:
            size = (worktree / rel).lstat().st_size
        except OSError:
            size = -1
        if size < 0 or size > UNTRACKED_FILE_LIMIT:
            untracked_lines.append(
                f"{rel}\t(not saved in {DIRTY_PATCH_NAME}: "
                + (f"{size} bytes, over the {UNTRACKED_FILE_LIMIT}-byte limit)" if size >= 0 else "unreadable)")
            )
            skipped.append(rel)
            continue
        added = run_readonly_git(
            worktree, "diff", *PATCH_DIFF_FLAGS, "--no-index", "--binary", "--", "/dev/null", rel, exact_bytes=True
        )
        if added is None or added.returncode not in (0, 1):
            raise GateTriageError(f"git could not read the untracked file {rel} in {worktree}")
        diff = _exact(added.stdout)
        if not diff and (worktree / rel).is_symlink():
            diff = _link_diff(worktree, rel, os.readlink(os.fsencode(worktree / rel)))
        if not diff:
            untracked_lines.append(f"{rel}\t(not saved in {DIRTY_PATCH_NAME}: {_NO_DIFF_REASON})")
            skipped.append(rel)
            continue
        patch += diff
        untracked_lines.append(rel)
        saved += 1
    if not patch and not untracked_lines:
        return None
    return UncommittedChanges(
        worktree=worktree,
        patch=bytes(patch),
        untracked_lines=tuple(untracked_lines),
        tracked_paths=sum(1 for line in tracked_bytes.split(b"\n") if line.startswith(b"diff --git ")) - len(nested),
        tracked_changes=bool(tracked_bytes),
        untracked_saved=saved,
        skipped=tuple(skipped),
    )


def _saved_with_digest(evidence_dir: Path, digest: str) -> Path | None:
    """The checksum file in *evidence_dir* that records *digest* for a saved patch, or None."""
    stem, _dot, ext = DIRTY_PATCH_NAME.partition(".")
    for checksum in sorted(evidence_dir.glob(f"{stem}*.{ext}.sha256")):
        try:
            recorded = checksum.read_text(encoding="utf-8").split(maxsplit=1)
        except (OSError, UnicodeDecodeError):
            continue
        patch = checksum.with_name(checksum.name[: -len(".sha256")])
        if recorded and recorded[0] == digest and patch.is_file():
            return checksum
    return None


def write_uncommitted_changes(
    changes: UncommittedChanges, evidence_dir: Path, *, now: datetime.datetime
) -> DirtySnapshot:
    """Write *changes* as ``dirty.patch``, ``untracked.txt`` and ``dirty.patch.sha256`` in *evidence_dir*.

    A name already taken gets a ``-2``, ``-3``... suffix, so an earlier save
    is never overwritten. A patch whose content a checksum file in the
    folder already records is not written again: the snapshot names the
    saved files and has ``already_saved`` set.

    Raises:
        OSError: the folder or a file cannot be written.
    """
    digest = hashlib.sha256(changes.patch).hexdigest()
    saved = _saved_with_digest(evidence_dir, digest) if evidence_dir.is_dir() else None
    if saved is not None:
        patch = saved.with_name(saved.name[: -len(".sha256")])
        suffix = patch.name[len(DIRTY_PATCH_NAME.partition(".")[0]) : -len(".patch")]
        stem, _dot, ext = UNTRACKED_LIST_NAME.partition(".")
        return DirtySnapshot(
            patch=patch,
            untracked=evidence_dir / f"{stem}{suffix}.{ext}",
            checksum=saved,
            sha256=digest,
            tracked_changes=changes.tracked_changes,
            untracked_saved=changes.untracked_saved,
            untracked_skipped=len(changes.skipped),
            already_saved=True,
        )
    evidence_dir.mkdir(parents=True, exist_ok=True)
    patch_path = _unique(evidence_dir, DIRTY_PATCH_NAME)
    untracked_path = _unique(evidence_dir, UNTRACKED_LIST_NAME)
    checksum_path = patch_path.with_name(patch_path.name + ".sha256")
    _write_bytes(patch_path, changes.patch)
    header = (
        f"# Untracked files in {changes.worktree} at {format_iso(now)}; each one saved is a new-file diff in "
        f"{patch_path.name}\n"
    )
    lines = "".join(f"{line}\n" for line in changes.untracked_lines)
    atomic_write(untracked_path, header + lines, prefix=_ATOMIC_PREFIX)
    atomic_write(checksum_path, f"{digest}  {patch_path.name}\n", prefix=_ATOMIC_PREFIX)
    return DirtySnapshot(
        patch=patch_path,
        untracked=untracked_path,
        checksum=checksum_path,
        sha256=digest,
        tracked_changes=changes.tracked_changes,
        untracked_saved=changes.untracked_saved,
        untracked_skipped=len(changes.skipped),
    )


def snapshot_dirty_worktree(
    task_dir: Path, evidence_dir: Path, record: BlockRecord, *, now: datetime.datetime
) -> DirtySnapshot:
    """Save the task worktree's uncommitted changes under *evidence_dir*.

    Resolves the worktree from the Block Record, reads it with
    :func:`read_uncommitted_changes` and writes ``dirty.patch``,
    ``untracked.txt`` and ``dirty.patch.sha256`` with
    :func:`write_uncommitted_changes`. Changes nothing in the worktree or
    the repository.

    Raises:
        GateTriageError: the worktree is gone or unreadable, it has no
            uncommitted change left to save, or a git read fails.
    """
    target = _target(task_dir, record)
    worktree = target.worktree
    if worktree is None:
        raise GateTriageError("the task worktree named in the Block Record evidence no longer exists")
    changes = read_uncommitted_changes(worktree)
    if changes is None:
        raise GateTriageError(
            f"the worktree {worktree} has no uncommitted change left to save, so the refusal no longer describes it"
        )
    return write_uncommitted_changes(changes, evidence_dir, now=now)


# ---------------------------------------------------------------------------
# gate_empty_commit: the commits to quote
# ---------------------------------------------------------------------------


def empty_commit_shas(task_dir: Path, record: BlockRecord | None, status_text: str) -> list[str]:
    """The empty commits behind a ``gate_empty_commit`` block, oldest reading first.

    Recomputed with the gate's own finder when the source tip is still the
    task's merge; otherwise the full shas the refusal text in ``## Blockers``
    quotes. Empty when neither names one.
    """
    if record is not None:
        try:
            found = gate_empty_commits(resolve_git_target(task_dir, record))
        except GitTargetError:
            found = None
        if found:
            return found
    blockers = read_section(status_text, "Blockers") or ""
    return list(dict.fromkeys(_SHA_RE.findall(blockers)))


def gate_empty_commit_facts(task_dir: Path, record: BlockRecord | None, status_text: str) -> dict:
    """The note value ``shas`` for a ``gate_empty_commit`` block (absent when none is known)."""
    shas = empty_commit_shas(task_dir, record, status_text)
    return {"shas": ", ".join(shas)} if shas else {}


# ---------------------------------------------------------------------------
# Command line: save a worktree's uncommitted changes before it is removed
# ---------------------------------------------------------------------------


def _paths_phrase(count: int) -> str:
    return f"{count} uncommitted path" if count == 1 else f"{count} uncommitted paths"


def save_before_removal(worktree: Path, evidence_dir: Path, *, now: datetime.datetime) -> tuple[bool, str]:
    """Save *worktree*'s uncommitted changes in *evidence_dir* before the worktree is removed.

    Returns ``(True, line)`` when removing the worktree loses nothing: there
    was nothing to save (``line`` is empty), or the changes are now in a
    patch (``line`` names it). Returns ``(False, reason)`` when the worktree
    must stay: git cannot read it, a path could not be put in the patch (an
    untracked file over ``UNTRACKED_FILE_LIMIT`` or unreadable, or a git
    repository of its own), or the files cannot be written. Changes nothing
    in the worktree or the repository.
    """
    try:
        changes = read_uncommitted_changes(worktree)
    except GateTriageError as exc:
        return False, str(exc)
    if changes is None:
        return True, ""
    if changes.skipped:
        files = ", ".join(str(worktree / rel) for rel in changes.skipped)
        return False, (
            f"{files} cannot be saved (over the {UNTRACKED_FILE_LIMIT}-byte limit, unreadable, or a git "
            f"repository of its own); "
            f"move it out of the worktree and the next wake saves the rest and removes it"
        )
    try:
        snap = write_uncommitted_changes(changes, evidence_dir, now=now)
    except OSError as exc:
        return False, f"its {_paths_phrase(changes.paths)} cannot be written to {evidence_dir}: {exc}"
    if snap.already_saved:
        return True, f"the {_paths_phrase(changes.paths)} in {worktree} are already saved in {snap.patch}"
    return True, f"saved {_paths_phrase(changes.paths)} from {worktree} to {snap.patch}"


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python3 -m pgai_agent_kanban.overwatch.block_gate",
        description="Save a task worktree's uncommitted changes as a patch before the worktree is removed.",
    )
    sub = parser.add_subparsers(dest="command")
    save = sub.add_parser(
        "save-uncommitted",
        help="save WORKTREE's uncommitted changes in EVIDENCE_DIR; exit 1 (reason on stdout) when it must stay",
    )
    save.add_argument("--worktree", required=True, type=Path, help="the worktree about to be removed")
    save.add_argument(
        "--evidence-dir", required=True, type=Path, help="the task's artifacts/block-evidence folder"
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    """CLI entry point; returns the exit code."""
    parser = _parser()
    args = parser.parse_args(argv)
    if args.command != "save-uncommitted":
        parser.print_help()
        return 0
    ok, line = save_before_removal(args.worktree, args.evidence_dir, now=datetime.datetime.now(datetime.UTC))
    if line:
        print(line)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
