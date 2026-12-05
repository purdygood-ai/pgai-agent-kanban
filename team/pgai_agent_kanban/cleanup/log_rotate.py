#!/usr/bin/env python3
"""
log_rotate.py -- bound the cron logs and the batch-log count under a kanban root.

Two bounds, both run by ``cleanup_logs.sh`` on every (daily) run:

Cron-log rotation
    Every regular file ``<kanban root>/logs/cron-*.log`` larger than
    *cron_log_max_bytes* is renamed to ``cron-*.log.1``; an existing ``.1``
    moves to ``.2`` and so on, and at most *cron_log_keep* rotated copies
    are kept (``.1`` the newest). The live log is only ever renamed --
    never copied, truncated or compressed -- so a writer holding it open
    keeps writing to the renamed file, the next cron firing (``>>``) opens a
    new ``cron-*.log``, and ``tail -F`` on that name follows to the new
    file. A rotated copy numbered above *cron_log_keep* (left by a larger
    keep) is deleted on every run, whether or not its log rotates.
    *cron_log_max_bytes* ``0`` turns rotation off.

    ``<kanban root>/logs/pseudocron.log`` is bounded by the same size and
    keep values and the same ``.1`` ... ``.N`` shift, with one difference:
    the pseudocron scheduler holds that log open (``>>``) for as long as it
    runs and never reopens it, and its heartbeat is read from that name, so
    the live log is copied to ``.1`` and then emptied in place rather than
    renamed. The scheduler's next line lands at the start of the emptied
    file; a line written between the copy and the emptying is lost.

Batch-log cap
    Of the regular ``*.log`` files directly in ``<kanban root>/logs/agents/``
    at most the *batch_log_keep* newest by modification time are kept; the
    rest are deleted, oldest first. It runs after, and in addition to, the
    age and trivial-size prunes (``cleanup_logs.sh``'s own prune and
    ``cleanup.sh`` Steps 0 and 1). *batch_log_keep* ``0`` turns the cap off.

No root, no ``logrotate`` and no compression are needed: everything is a
rename or an unlink inside the kanban root, as the user running cleanup.

The three values are resolved by ``cleanup_logs.sh`` from kanban.cfg
``[cleanup] cron_log_max_bytes``, ``cron_log_keep`` and ``batch_log_keep``,
the environment (``PGAI_CLEANUP_CRON_LOG_MAX_BYTES``,
``PGAI_CLEANUP_CRON_LOG_KEEP``, ``PGAI_CLEANUP_BATCH_LOG_KEEP``) winning over
the cfg (``config_cleanup_tunables``, ``team/scripts/lib/config_loader.sh``),
and passed here as options. A value that is not a whole number -- or a
*cron_log_keep* below 1, which would delete the rotated log outright -- is
narrated as a WARNING and its default used.

Output: one line per rename, copy and deletion (``[DRY-RUN] would ...``
under ``--dry-run``, which changes nothing), then one summary line per
bound. A file that cannot be renamed, copied, emptied or deleted is narrated
as a WARNING and the run carries on; the exit status is then 1. With
``--tally FILE`` the number of logs rotated and files deleted (or that would
be, under ``--dry-run``) is appended to FILE as one line -- the count
``cleanup_logs.sh`` adds to its closing result line
(``team/scripts/lib/cleanup_result.sh``).

Usage
-----
    python3 -m pgai_agent_kanban.cleanup.log_rotate --kanban-root ROOT [--dry-run]
        [--cron-log-max-bytes N] [--cron-log-keep N] [--batch-log-keep N] [--tally FILE]

The module also runs by file path
(``python3 team/pgai_agent_kanban/cleanup/log_rotate.py --help``).

Exit codes: 0 -- done (including nothing to do and a missing logs
directory); 1 -- at least one rename, copy or deletion failed; 2 -- bad
arguments.

Public API:
    DEFAULT_CRON_LOG_MAX_BYTES, DEFAULT_CRON_LOG_KEEP, DEFAULT_BATCH_LOG_KEEP
    RotationResult
    rotate_cron_logs(logs_dir, max_bytes, keep, *, dry_run=False) -> RotationResult
    cap_batch_logs(agents_dir, keep, *, dry_run=False) -> RotationResult
    resolve_setting(name, raw, default, minimum) -> tuple[int, str]
    main(argv=None) -> int
"""

import argparse
import dataclasses
import os
import pathlib
import re
import shutil
import sys
from typing import Self

# Run by file path (``python3 .../log_rotate.py``) or loaded from a file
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

from pgai_agent_kanban.lib.stdio import write_stdout  # noqa: E402

__all__ = [
    "DEFAULT_BATCH_LOG_KEEP",
    "DEFAULT_CRON_LOG_KEEP",
    "DEFAULT_CRON_LOG_MAX_BYTES",
    "RotationResult",
    "cap_batch_logs",
    "main",
    "resolve_setting",
    "rotate_cron_logs",
]

#: ``[cleanup] cron_log_max_bytes``: a cron log larger than this is rotated (50 MiB).
DEFAULT_CRON_LOG_MAX_BYTES = 52428800
#: ``[cleanup] cron_log_keep``: rotated copies kept per cron log.
DEFAULT_CRON_LOG_KEEP = 4
#: ``[cleanup] batch_log_keep``: newest batch logs kept in ``logs/agents/``.
DEFAULT_BATCH_LOG_KEEP = 20000

_CRON_LOG_GLOB = "cron-*.log"
#: The pseudocron scheduler's own log: rotated by copy-then-empty, since its writer never reopens it.
_SCHEDULER_LOG_NAME = "pseudocron.log"
_PREFIX = "log_rotate:"


@dataclasses.dataclass
class RotationResult:
    """What one bound did: narration lines, the logs rotated, files renamed and deleted, failures."""

    lines: list[str] = dataclasses.field(default_factory=list)
    rotated: int = 0
    renamed: int = 0
    deleted: int = 0
    failed: int = 0

    def merge(self, other: Self) -> None:
        """Add *other*'s lines and counts to this result."""
        self.lines.extend(other.lines)
        self.rotated += other.rotated
        self.renamed += other.renamed
        self.deleted += other.deleted
        self.failed += other.failed


def resolve_setting(name: str, raw: str | None, default: int, minimum: int) -> tuple[int, str]:
    """The whole number *raw* names, or *default* with a WARNING line when it names none.

    Surrounding whitespace is ignored; an empty or absent *raw* is the
    default with no warning. A value below *minimum* is refused the same
    way as a non-number. Returns ``(value, warning)``, ``warning`` empty
    when the value was used as given.
    """
    text = (raw or "").strip()
    if not text:
        return default, ""
    if re.fullmatch(r"\+?\d+", text) and int(text) >= minimum:
        return int(text), ""
    return default, (
        f"{_PREFIX} WARNING: [cleanup] {name} = {text!r} is not a whole number of at least {minimum}; "
        f"using the default {default}"
    )


# ---------------------------------------------------------------------------
# Cron-log rotation
# ---------------------------------------------------------------------------


def _rotated_copies(log: pathlib.Path) -> dict[int, pathlib.Path]:
    """Every ``<log>.N`` beside *log* (N a whole number), by N."""
    copies: dict[int, pathlib.Path] = {}
    pattern = re.compile(re.escape(log.name) + r"\.(\d+)")
    try:
        entries = list(os.scandir(log.parent))
    except OSError:
        return copies
    for entry in entries:
        match = pattern.fullmatch(entry.name)
        if match and int(match.group(1)) >= 1:
            copies[int(match.group(1))] = pathlib.Path(entry.path)
    return copies


def _delete(path: pathlib.Path, why: str, result: RotationResult, dry_run: bool) -> bool:
    """Delete *path* (or say it would be); narrate a failure. True when it went or would go."""
    if dry_run:
        result.lines.append(f"{_PREFIX} [DRY-RUN] would delete {path} ({why})")
        result.deleted += 1
        return True
    try:
        path.unlink()
    except FileNotFoundError:
        return True
    except OSError as exc:
        result.lines.append(f"{_PREFIX} WARNING: could not delete {path} ({exc}); ls -l {path}")
        result.failed += 1
        return False
    result.lines.append(f"{_PREFIX} deleted {path} ({why})")
    result.deleted += 1
    return True


def _rename(source: pathlib.Path, target: pathlib.Path, result: RotationResult, dry_run: bool) -> bool:
    """Rename *source* to *target* (or say it would be); narrate a failure. True on success."""
    if dry_run:
        result.lines.append(f"{_PREFIX} [DRY-RUN] would rename {source} -> {target}")
        result.renamed += 1
        return True
    try:
        os.rename(source, target)
    except OSError as exc:
        result.lines.append(f"{_PREFIX} WARNING: could not rename {source} -> {target} ({exc}); ls -l {source.parent}")
        result.failed += 1
        return False
    result.lines.append(f"{_PREFIX} renamed {source} -> {target}")
    result.renamed += 1
    return True


def _copy_and_empty(source: pathlib.Path, target: pathlib.Path, result: RotationResult, dry_run: bool) -> bool:
    """Copy *source* to *target*, then empty *source* in place (or say it would). True on success.

    A failed copy removes the partial *target* and leaves *source* whole; a
    failed emptying leaves both, so the content is kept twice, never lost.
    """
    if dry_run:
        result.lines.append(f"{_PREFIX} [DRY-RUN] would copy {source} -> {target} and empty {source}")
        result.renamed += 1
        return True
    try:
        shutil.copy2(source, target)
    except OSError as exc:
        target.unlink(missing_ok=True)
        result.lines.append(f"{_PREFIX} WARNING: could not copy {source} -> {target} ({exc}); ls -l {source.parent}")
        result.failed += 1
        return False
    try:
        os.truncate(source, 0)
    except OSError as exc:
        result.lines.append(f"{_PREFIX} WARNING: copied {source} -> {target} but could not empty {source} ({exc})")
        result.failed += 1
        return False
    result.lines.append(f"{_PREFIX} copied {source} -> {target} and emptied {source} (its writer keeps it open)")
    result.renamed += 1
    return True


def _rotate_one(log: pathlib.Path, size: int, max_bytes: int, keep: int, dry_run: bool) -> RotationResult:
    """Trim *log*'s rotated copies to *keep* and, when *size* is over *max_bytes*, rotate it.

    The pseudocron log is copied to ``.1`` and emptied; every other log is renamed.
    """
    result = RotationResult()
    copies = _rotated_copies(log)
    for number in sorted(n for n in copies if n > keep):
        _delete(copies.pop(number), f"rotated copy beyond cron_log_keep={keep}", result, dry_run)
    if max_bytes <= 0 or size <= max_bytes:
        return result
    oldest = copies.pop(keep, None)
    if oldest is not None and not _delete(oldest, f"oldest of cron_log_keep={keep} rotated copies", result, dry_run):
        return result
    # Shift newest-last so no rename lands on a copy that has not moved yet.
    for number in range(keep - 1, 0, -1):
        source = copies.get(number)
        if source is None:
            continue
        if not _rename(source, log.with_name(f"{log.name}.{number + 1}"), result, dry_run):
            return result
    newest = log.with_name(f"{log.name}.1")
    if log.name == _SCHEDULER_LOG_NAME:
        rotated = _copy_and_empty(log, newest, result, dry_run)
    else:
        rotated = _rename(log, newest, result, dry_run)
    if rotated:
        result.rotated += 1
    return result


def rotate_cron_logs(
    logs_dir: os.PathLike | str, max_bytes: int, keep: int, *, dry_run: bool = False
) -> RotationResult:
    """Rotate every ``cron-*.log`` and ``pseudocron.log`` in *logs_dir* larger than *max_bytes*.

    *keep* rotated copies are kept per log. A symlink, or anything but a
    regular file, is left alone. *max_bytes* ``0`` rotates nothing but still
    trims copies beyond *keep*.
    """
    directory = pathlib.Path(logs_dir)
    result = RotationResult()
    for log in [*sorted(directory.glob(_CRON_LOG_GLOB)), directory / _SCHEDULER_LOG_NAME]:
        try:
            if log.is_symlink() or not log.is_file():
                continue
            size = log.stat().st_size
        except OSError:
            continue
        result.merge(_rotate_one(log, size, max_bytes, keep, dry_run))
    limit = f"over {max_bytes} bytes" if max_bytes > 0 else "rotation off (cron_log_max_bytes=0)"
    verb = "would rotate" if dry_run else "rotated"
    result.lines.append(f"{_PREFIX} cron logs: {verb} {result.rotated} ({limit}, cron_log_keep={keep}) in {directory}")
    return result


# ---------------------------------------------------------------------------
# Batch-log cap
# ---------------------------------------------------------------------------


def cap_batch_logs(agents_dir: os.PathLike | str, keep: int, *, dry_run: bool = False) -> RotationResult:
    """Delete all but the *keep* newest regular ``*.log`` files directly in *agents_dir*.

    Newest is by modification time, the file name breaking a tie (the
    later name is the newer), so the choice is the same on every run.
    *keep* ``0`` deletes nothing.
    """
    directory = pathlib.Path(agents_dir)
    result = RotationResult()
    logs: list[tuple[float, str, pathlib.Path]] = []
    try:
        entries = list(os.scandir(directory))
    except OSError:
        entries = []
    for entry in entries:
        if not entry.name.endswith(".log"):
            continue
        try:
            if not entry.is_file(follow_symlinks=False):
                continue
            logs.append((entry.stat(follow_symlinks=False).st_mtime, entry.name, pathlib.Path(entry.path)))
        except OSError:
            continue
    excess: list[pathlib.Path] = []
    if keep > 0 and len(logs) > keep:
        logs.sort()
        excess = [path for _, _, path in logs[: len(logs) - keep]]
    for path in excess:
        _delete(path, f"beyond the newest batch_log_keep={keep}", result, dry_run)
    if keep <= 0:
        cap = "cap off (batch_log_keep=0)"
    else:
        cap = f"batch_log_keep={keep}"
    verb = "would delete" if dry_run else "deleted"
    result.lines.append(f"{_PREFIX} batch logs: {len(logs)} found, {verb} {result.deleted} ({cap}) in {directory}")
    return result


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="python3 -m pgai_agent_kanban.cleanup.log_rotate",
        description=(
            "Rename each <kanban root>/logs/cron-*.log over --cron-log-max-bytes to .1 (older copies shift, "
            "at most --cron-log-keep kept); logs/pseudocron.log, which the running scheduler keeps open, is "
            "bounded the same way but copied to .1 and emptied in place. Keep only the --batch-log-keep newest "
            "*.log files in <kanban root>/logs/agents/. Renames, copies and deletions only: no root, no "
            "logrotate, no compression."
        ),
        epilog=(
            "cleanup_logs.sh resolves the three values from kanban.cfg [cleanup] (cron_log_max_bytes, "
            "cron_log_keep, batch_log_keep), the PGAI_CLEANUP_* environment variables winning. Exit 0 when "
            "done, 1 when a rename or deletion failed, 2 on bad arguments."
        ),
    )
    parser.add_argument("--kanban-root", required=True, metavar="DIR", help="The kanban root (required).")
    parser.add_argument(
        "--cron-log-max-bytes",
        metavar="N",
        default="",
        help=(
            f"Rotate a cron log or pseudocron.log larger than N bytes; 0 turns rotation off "
            f"(default {DEFAULT_CRON_LOG_MAX_BYTES})."
        ),
    )
    parser.add_argument(
        "--cron-log-keep",
        metavar="N",
        default="",
        help=f"Rotated copies kept per cron log and pseudocron.log, at least 1 (default {DEFAULT_CRON_LOG_KEEP}).",
    )
    parser.add_argument(
        "--batch-log-keep",
        metavar="N",
        default="",
        help=f"Newest batch logs kept in logs/agents/; 0 turns the cap off (default {DEFAULT_BATCH_LOG_KEEP}).",
    )
    parser.add_argument(
        "--dry-run", action="store_true", help="List every rename, copy and deletion; change nothing."
    )
    parser.add_argument(
        "--tally",
        metavar="FILE",
        default="",
        help="Append the number of logs rotated and files deleted to FILE as one line.",
    )
    return parser.parse_args(argv)


def _append_tally(path: str, count: int) -> None:
    """Append *count* to the tally file *path* as one line; a write that fails is skipped."""
    try:
        with open(path, "a", encoding="utf-8") as tally:
            tally.write(f"{count}\n")
    except OSError:
        pass


def main(argv: list[str] | None = None) -> int:
    """Entry point for CLI invocation: run both bounds, print the narration, exit 0 or 1."""
    args = _parse_args(argv)
    root = pathlib.Path(args.kanban_root)
    max_bytes, w1 = resolve_setting("cron_log_max_bytes", args.cron_log_max_bytes, DEFAULT_CRON_LOG_MAX_BYTES, 0)
    keep, w2 = resolve_setting("cron_log_keep", args.cron_log_keep, DEFAULT_CRON_LOG_KEEP, 1)
    batch_keep, w3 = resolve_setting("batch_log_keep", args.batch_log_keep, DEFAULT_BATCH_LOG_KEEP, 0)
    result = RotationResult(lines=[w for w in (w1, w2, w3) if w])
    logs_dir = root / "logs"
    if logs_dir.is_dir():
        result.merge(rotate_cron_logs(logs_dir, max_bytes, keep, dry_run=args.dry_run))
    else:
        result.lines.append(f"{_PREFIX} cron logs: {logs_dir} does not exist; nothing to rotate")
    agents_dir = logs_dir / "agents"
    if agents_dir.is_dir():
        result.merge(cap_batch_logs(agents_dir, batch_keep, dry_run=args.dry_run))
    else:
        result.lines.append(f"{_PREFIX} batch logs: {agents_dir} does not exist; nothing to cap")
    write_stdout("".join(f"{line}\n" for line in result.lines))
    if args.tally:
        _append_tally(args.tally, result.rotated + result.deleted)
    return 1 if result.failed else 0


if __name__ == "__main__":
    sys.exit(main())
