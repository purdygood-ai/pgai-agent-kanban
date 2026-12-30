#!/usr/bin/env python3
"""
shipped_bundle_items.py -- promote the items a shipped requirements bundle
fixed from ``running`` to ``done``.

The recovery migration team/scripts/migrate/bug-status-done.sh closes
bug/priority items left at ``running`` although the release that fixed them
has shipped. The script finds each project's requirements directory, its
tasks directory, and the versions whose release tag exists in the project's
dev tree (the tag carries the project's ``branch_prefix``, which the script
strips, so the versions arrive here as ``vX.Y.Z``); this module does the
per-directory work.

What ``promote_shipped_bundle_items`` does for one requirements directory:

- Reads every ``*.md`` file whose name contains ``bundle`` (case-insensitive;
  ``README.md`` excluded), in name order. A file that cannot be read is
  warned about and skipped; every other one counts as processed.
- Takes the bundle's version from the start of its ``## Target Version``
  section (``v`` followed by digits and dots, case-insensitive). A bundle
  with none is reported as skipped.
- A bundle whose version is not in the shipped-tag set is passed over
  silently. An EMPTY set -- a dev tree with no release tag yet -- ships
  nothing: no bundle is promoted, and one line says so before the bundles
  are read. Only ``shipped_tags=None`` (the CLI's ``--treat-all-shipped``,
  which the script passes when the project has no dev tree to read tags
  from) treats every bundle as shipped.
- For a shipped bundle, reads each ``(`<path>`)`` reference in its
  ``## Bundled Items`` section (the section ends at the next ``##`` or
  ``###`` heading). A referenced file that exists and whose own ``## Status``
  value line reads ``running`` (case-insensitive) is promoted only when a
  ``DONE`` task of the bundle's version claims it -- the rule the release
  close applies (``claimed_items.derive_shipped_item_ids_from_tasks``),
  reading the live task folders under ``tasks_dir`` and the ones archived
  from it. Promoting rewrites the value to ``done`` in place, keeping the
  heading, the whitespace around the value and every other byte (a byte
  that is not UTF-8 included), through ``lib/atomic_write``, so a write that
  fails or is killed leaves the item's old text, its mode and its link. A
  ``running`` item no such task claims was carried, not fixed: it keeps its
  status and is reported as ``carried (no DONE task claims it)``, also under
  ``--treat-all-shipped``; with no ``tasks_dir`` no task can claim anything,
  so every ``running`` item is carried. Any other status is reported and
  left as it is; a missing or unreadable item is warned about and counted.
- An item's own ``## Status`` is its first ``## Status`` section under the
  closed-fence reading (``read_section(..., closed_fences=True)``, matched by
  ``pgai_agent_kanban.cm.item_status.own_status_running_match``): a
  ``## Status`` sample inside a closed fenced code block is never rewritten
  and never decides whether the item is ``running``; a fence never closed
  hides nothing.
- With ``dry_run`` it writes nothing and reports the same decisions, a
  promotion as what it would promote.

Every ``##`` section is read by ``pgai_agent_kanban.task_status.read_section``
with ``closed_fences=True``: the bundle's ``## Target Version`` and
``## Bundled Items`` and the item's ``## Status`` alike, so a sample inside a
closed fenced code block never decides what shipped.
Output is one line per event, then a six-line count summary, all on the
given stream and flushed line by line. Running it again over promoted items
changes nothing.

Usage (CLI):
    python3 -m pgai_agent_kanban.cm.shipped_bundle_items [--dry-run] \\
        --tasks-dir <tasks_dir> <requirements_dir> [<shipped_tag> ...]
    python3 -m pgai_agent_kanban.cm.shipped_bundle_items [--dry-run] \\
        --tasks-dir <tasks_dir> --treat-all-shipped <requirements_dir>
    With no SHIPPED_TAG and no --treat-all-shipped nothing is promoted;
    with no --tasks-dir every running item is carried.
    Exits 0 after processing; 2 is a usage error (--treat-all-shipped
    given with tags). A failed item write is not caught: it ends the run
    with a traceback and exit 1.

Usage (import):
    from pgai_agent_kanban.cm.shipped_bundle_items import promote_shipped_bundle_items
    counts = promote_shipped_bundle_items(requirements_dir, {"v1.2.3"}, dry_run=True, tasks_dir=tasks_dir)
    counts = promote_shipped_bundle_items(requirements_dir, None, dry_run=True, tasks_dir=tasks_dir)  # every bundle
"""

from __future__ import annotations

import argparse
import dataclasses
import pathlib
import re
import sys
from typing import TextIO
from collections.abc import Iterable

# Run by file path (``python3 .../shipped_bundle_items.py``) this module has no
# parent package and the interpreter puts only its own directory on sys.path,
# so the package import below would not resolve. Put this file's own package
# root -- the directory holding the pgai_agent_kanban/ this file sits in -- at
# the front of sys.path so the import resolves from the same tree, never
# another. Imported as a package member, sys.path is left untouched.
if not __package__:
    _OWN_PACKAGE_ROOT = str(pathlib.Path(__file__).resolve().parents[2])
    if _OWN_PACKAGE_ROOT not in sys.path:
        sys.path.insert(0, _OWN_PACKAGE_ROOT)

from pgai_agent_kanban.cm.claimed_items import derive_shipped_item_ids_from_tasks, item_id_from_filename  # noqa: E402
from pgai_agent_kanban.cm.item_status import own_status_running_match  # noqa: E402
from pgai_agent_kanban.lib.atomic_write import atomic_write  # noqa: E402
from pgai_agent_kanban.task_status import read_section  # noqa: E402

__all__ = ["PromotionCounts", "promote_shipped_bundle_items", "main"]

# A version at the start of the ## Target Version body.
_TARGET_VERSION_RE = re.compile(r"v[\d.]+", re.IGNORECASE)

# An item path in backtick-paren notation on a ## Bundled Items line.
_ITEM_PATH_RE = re.compile(r"\(\`([^`]+)\`\)")

@dataclasses.dataclass
class PromotionCounts:
    """The counts the summary prints. ``promoted`` counts items promoted,
    or that would be under ``dry_run``; ``carried`` counts ``running`` items
    no DONE task of the bundle's version claims, left as they are."""

    bundles_processed: int = 0
    bundles_shipped: int = 0
    promoted: int = 0
    skipped_not_running: int = 0
    skipped_missing: int = 0
    carried: int = 0


def promote_shipped_bundle_items(
    requirements_dir,
    shipped_tags: Iterable[str] | None,
    dry_run: bool,
    out: TextIO | None = None,
    tasks_dir: pathlib.Path | str | None = None,
) -> PromotionCounts:
    """Promote the ``running`` items of every shipped bundle under
    *requirements_dir* that a DONE task of the bundle's version claims to
    ``done`` (module docstring). *shipped_tags* is the set of shipped
    ``vX.Y.Z`` versions: empty promotes nothing and says so; ``None`` treats
    every bundle as shipped. *tasks_dir* is the project's live ``tasks/``
    directory; its archived task folders are read with it. ``None`` reads no
    task, so every ``running`` item is carried. Writes nothing under
    *dry_run*. Reports on *out* (default stdout) and returns the counts it
    summarised."""
    stream = out if out is not None else sys.stdout

    def say(line: str) -> None:
        print(line, file=stream, flush=True)

    requirements_dir = pathlib.Path(requirements_dir)
    every_bundle_shipped = shipped_tags is None
    shipped = set() if every_bundle_shipped else set(shipped_tags)
    counts = PromotionCounts()
    # The identifiers the DONE tasks of each version claim, read once per version.
    claimed_by_version: dict[str, set[str]] = {}

    def claimed_by(version: str) -> set[str]:
        if version not in claimed_by_version:
            claimed_by_version[version] = (
                derive_shipped_item_ids_from_tasks(pathlib.Path(tasks_dir), version)
                if tasks_dir is not None
                else set()
            )
        return claimed_by_version[version]

    if not every_bundle_shipped and not shipped:
        say("  no shipped release tag given: no bundle is treated as shipped, nothing is promoted")

    for bundle_file in sorted(requirements_dir.glob("*.md")):
        if bundle_file.name.lower() in ("readme.md",):
            continue
        if "bundle" not in bundle_file.name.lower():
            continue

        try:
            text = bundle_file.read_text(encoding="utf-8", errors="replace")
        except OSError as e:
            say(f"  WARN: cannot read {bundle_file.name}: {e}")
            continue

        counts.bundles_processed += 1

        tv_body = read_section(text, "Target Version", closed_fences=True)
        tv_m = _TARGET_VERSION_RE.match(tv_body) if tv_body else None
        if not tv_m:
            say(f"  skip (no ## Target Version): {bundle_file.name}")
            continue
        target_version = tv_m.group(0)

        if not every_bundle_shipped and target_version not in shipped:
            continue

        counts.bundles_shipped += 1
        say(f"  bundle: {bundle_file.name} (version={target_version}, SHIPPED)")

        items_body = read_section(text, "Bundled Items", end_at_subheading=True, closed_fences=True) or ""
        item_paths = []
        for line in items_body.splitlines():
            m = _ITEM_PATH_RE.search(line)
            if m:
                item_paths.append(m.group(1).strip())

        if not item_paths:
            say("    no bundled item paths found")
            continue

        for path_str in item_paths:
            p = pathlib.Path(path_str)
            if not p.exists():
                say(f"    WARN: item not found (skipped): {path_str}")
                counts.skipped_missing += 1
                continue

            try:
                content = p.read_text(encoding="utf-8", errors="surrogateescape")
            except OSError as e:
                say(f"    WARN: cannot read {p.name}: {e}")
                counts.skipped_missing += 1
                continue

            # The item's own ## Status under the closed-fence reading: a
            # sample inside a closed fenced code block is never matched.
            status_m = own_status_running_match(content)
            if not status_m:
                cur_body = read_section(content, "Status", closed_fences=True)
                cur_val = cur_body.split()[0] if cur_body else "no-status-field"
                say(f"    skip (status={cur_val}): {p.name}")
                counts.skipped_not_running += 1
                continue

            item_id = item_id_from_filename(p.name)
            if not item_id or item_id not in claimed_by(target_version):
                # The release carried this item without fixing it: closing it
                # would record a fix that never shipped.
                say(f"    carried (no DONE task claims it): {p.name}")
                counts.carried += 1
                continue

            if dry_run:
                say(f"    [DRY RUN] would promote (running -> done): {p.name}")
            else:
                new_content = content[: status_m.end(1)] + "done" + content[status_m.start(2) :]
                atomic_write(p, new_content, prefix=".shipped_bundle_items_tmp_", errors="surrogateescape")
                say(f"    promoted (running -> done): {p.name}")
            counts.promoted += 1

    say("")
    say(f"  Bundles processed: {counts.bundles_processed}")
    say(f"  Bundles shipped:   {counts.bundles_shipped}")
    say(f"  Items promoted:    {counts.promoted}")
    say(f"  Items skipped (not running): {counts.skipped_not_running}")
    say(f"  Items missing:     {counts.skipped_missing}")
    say(f"  Items carried (no DONE task claims them): {counts.carried}")
    return counts


def main(argv: list | None = None) -> int:
    """CLI entry point -- see the module docstring's "Usage (CLI)"."""
    parser = argparse.ArgumentParser(
        prog="python3 -m pgai_agent_kanban.cm.shipped_bundle_items",
        description=(
            "Promote the bug/priority items of every shipped requirements bundle "
            "in REQUIREMENTS_DIR from 'running' to 'done' when a DONE task of the "
            "bundle's version under TASKS_DIR (or archived from it) claims them; "
            "any other running item was carried and is left as it is. A bundle is "
            "shipped when its Target Version is one of the SHIPPED_TAG values; with "
            "no tags given, nothing is promoted. --treat-all-shipped treats every "
            "bundle as shipped, for a project with no dev tree to read tags from."
        ),
    )
    parser.add_argument("--dry-run", action="store_true", help="Report what would change; write nothing.")
    parser.add_argument(
        "--tasks-dir",
        metavar="TASKS_DIR",
        help="The project's tasks/ directory; its DONE tasks, and the ones archived from it, "
        "say which items a release fixed. Without it every running item is carried.",
    )
    parser.add_argument(
        "--treat-all-shipped",
        action="store_true",
        help="Treat every bundle as shipped (no dev tree to read tags from). Takes no SHIPPED_TAG.",
    )
    parser.add_argument("requirements_dir", help="The project's requirements/ directory.")
    parser.add_argument(
        "shipped_tags",
        nargs="*",
        metavar="SHIPPED_TAG",
        help="A shipped version, branch_prefix removed (vX.Y.Z).",
    )
    args = parser.parse_args(argv)
    if args.treat_all_shipped and args.shipped_tags:
        parser.error(
            "--treat-all-shipped takes no SHIPPED_TAG; pass the shipped versions " "or --treat-all-shipped, not both"
        )
    shipped_tags = None if args.treat_all_shipped else args.shipped_tags
    promote_shipped_bundle_items(args.requirements_dir, shipped_tags, args.dry_run, tasks_dir=args.tasks_dir)
    return 0


if __name__ == "__main__":
    sys.exit(main())
