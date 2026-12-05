#!/usr/bin/env python3
"""
regenerate_changelog.py — rebuild a project's CHANGELOG.md from its release notes.

The renderer behind scripts/regenerate-changelog.sh, which picks the notes
root (the folder holding release-notes/: the project's dev tree, else its
kanban-side project folder), the project's bug ledger and the output path,
and calls this module.

What it writes is the release's own CHANGELOG.md: the render the release's
changelog step makes through pgai_agent_kanban.cm.changelog_writer, from the
same inputs —
  - every NOTES_ROOT/release-notes/v*.md file, newest version first
    (ordered by pgai_agent_kanban.lib.semver, the shared version helper);
  - the PUBLISHED manifest at NOTES_ROOT/release-notes/PUBLISHED;
  - the bug ledger BUGS_DIR, with the bugs archived from it;
  - the published NOTES_ROOT/CHANGELOG.md, whose Public IDs are spent.
Given the same inputs the output is byte-identical to the release's. Like the
release render, a Public ID the writer assigns is written back to its bug
file. Each release's date follows the one rule in
pgai_agent_kanban.cm.release_notes_date: **Release Date:**, else **Date:**,
else "unknown" with one stderr warning naming the file.

Usage (CLI):
    python3 -m pgai_agent_kanban.cm.regenerate_changelog NOTES_ROOT BUGS_DIR OUTPUT_PATH

Prints the output path and the number of releases included, and exits 0.
"""

from __future__ import annotations

import argparse
import pathlib
import sys

if not __package__:
    _OWN_PACKAGE_ROOT = str(pathlib.Path(__file__).resolve().parents[2])
    if _OWN_PACKAGE_ROOT not in sys.path:
        sys.path.insert(0, _OWN_PACKAGE_ROOT)

from pgai_agent_kanban.cm.changelog_writer import load_published_manifest, regenerate  # noqa: E402
from pgai_agent_kanban.lib.semver import version_sort_key  # noqa: E402


def release_versions(notes_root: pathlib.Path) -> list[str]:
    """Return the version of every release-notes/v*.md file under *notes_root*, newest first.

    The same selection and order the release's changelog step renders.
    """
    found = sorted(
        (notes_root / "release-notes").glob("v*.md"),
        key=lambda p: version_sort_key(p.stem),
        reverse=True,
    )
    return [p.stem for p in found]


def render_changelog(notes_root: pathlib.Path, bugs_dir: pathlib.Path) -> tuple[str, int]:
    """Return the CHANGELOG.md text for *notes_root* and the number of releases in it.

    Warns on stdout when no release-notes/v*.md file is found; the text is
    then the writer's header alone.
    """
    versions = release_versions(notes_root)
    if not versions:
        print(
            f"WARNING: no versioned release notes files found in {notes_root / 'release-notes'}",
            flush=True,
        )
    content = regenerate(notes_root, versions, load_published_manifest(notes_root), bugs_dir)
    return content, len(versions)


def main(argv: list[str] | None = None) -> int:
    """Parse NOTES_ROOT, BUGS_DIR and OUTPUT_PATH, write the rendered CHANGELOG
    to OUTPUT_PATH, print where it went and how many releases it holds, and
    return 0."""
    parser = argparse.ArgumentParser(
        prog="python3 -m pgai_agent_kanban.cm.regenerate_changelog",
        description="Rebuild CHANGELOG.md from a project's release notes, as the release renders it.",
    )
    parser.add_argument(
        "notes_root",
        type=pathlib.Path,
        help="folder holding release-notes/ (and the published CHANGELOG.md): the dev tree or the project folder",
    )
    parser.add_argument("bugs_dir", type=pathlib.Path, help="the project's bug ledger (projects/<name>/bugs)")
    parser.add_argument("output_path", type=pathlib.Path, help="path the CHANGELOG is written to")
    args = parser.parse_args(argv)

    content, count = render_changelog(args.notes_root, args.bugs_dir)
    args.output_path.write_text(content, encoding="utf-8")
    print(f"CHANGELOG.md written to: {args.output_path}", flush=True)
    print(f"Releases included: {count}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
