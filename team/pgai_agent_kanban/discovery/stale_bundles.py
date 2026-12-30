#!/usr/bin/env python3
"""
stale_bundles.py — retire bundles left open at a version already released.

A bug or priority bundle (``*-bugfix-bundle-*.md`` / ``*-priority-bundle-*.md``)
whose ``## Status`` is ``open`` (or absent) and whose version is at or below
the project's last release is stale: discovery's requirements scan never
plans a file at or below the last release, so the bundle would sit in
``requirements/`` forever. It never holds the bundling slot
(``lib.bundle_items.pending_bundle`` reports it as stale), and the discovery
pass retires it before it scans for items:

  1. every item the bundle lists whose own ``## Status`` is ``running`` is
     returned to ``open`` through the shared intake reset
     (``ops.write.reset_item``);
  2. only when every one of those resets succeeded, the bundle is closed
     ``wont-do`` through ``ops.write.close_item``, with a close note naming
     its version and the last release.

Resetting before closing is what keeps the items out of the carried path: a
``running`` item whose every listing bundle is closed would otherwise be
parked on an operator question instead of being bundled again. The items
returned are then bundled by the same pass, at the next free patch version.

The last release is ``lib.released_version.last_released_version`` -- the
resolver discovery's requirements scan reads -- unless one is given.

Commands (``python3 -m pgai_agent_kanban.discovery.stale_bundles <command> ...``):

  list REQUIREMENTS_DIR TYPE_SLUG [LAST_RELEASED]
      Print one ``<bundle path>\\t<version>\\t<last released>`` line per stale
      bundle of TYPE_SLUG (``bugfix`` or ``priority``), in file-name order.
      Reads only.
  retire REQUIREMENTS_DIR TYPE_SLUG [LAST_RELEASED]
      Retire every stale bundle of TYPE_SLUG as described above. Each
      retirement prints one ``retired <bundle> ...`` line on stderr naming
      the bundle and the items returned; nothing is printed on stdout. A
      bundle whose retirement is refused or fails is left open (its items as
      far as they got) and named in one ``WARNING:`` stderr line; the next
      pass tries again. A second pass finds nothing stale and writes nothing.

REQUIREMENTS_DIR is a project's ``requirements/`` directory, which must sit
in ``<kanban root>/projects/<project>/``. An empty LAST_RELEASED takes the
default. Both commands exit 0; a wrong argument list prints the usage on
stderr and exits 2. ``--help`` prints this text and exits 0.
"""

from __future__ import annotations

import contextlib
import dataclasses
import io
import pathlib
import sys
from typing import TextIO

# Run by file path (``python3 .../stale_bundles.py``) or loaded from a file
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

from pgai_agent_kanban.lib import bundle_items  # noqa: E402
from pgai_agent_kanban.lib.released_version import last_released_version  # noqa: E402
from pgai_agent_kanban.ops.context import context_for_project  # noqa: E402
from pgai_agent_kanban.ops.errors import OpsError  # noqa: E402

__all__ = ["RetiredBundle", "close_note", "retire_stale_bundles", "stale_bundles"]

#: The bundle types discovery mints, by the infix in their file names.
TYPE_SLUGS = ("bugfix", "priority")

#: The closed state a stale bundle is retired to.
WONT_DO_STATE = "wont-do"


@dataclasses.dataclass(frozen=True)
class RetiredBundle:
    """A stale bundle closed ``wont-do``.

    Attributes:
        stale:    What :func:`stale_bundles` reported for it.
        returned: The file names of the items set back to ``open``, in
                  listed order.
    """

    stale: bundle_items.StaleBundle
    returned: tuple[str, ...]


def _last_released(requirements_dir: pathlib.Path, last_released: str | None) -> str:
    """*last_released*, else the project's own by the resolver discovery reads.

    A *requirements_dir* outside the kanban layout falls back to the
    ``## Last Released`` of the release-state.md beside it (``""`` asks
    :func:`bundle_items.pending_bundle` to read it).
    """
    if last_released:
        return last_released
    try:
        ctx, project = context_for_project(requirements_dir, intake_dir=True)
    except OpsError:
        return ""
    return last_released_version(ctx.kanban_root, project)


def stale_bundles(
    requirements_dir: pathlib.Path, type_slug: str, last_released: str | None = None
) -> tuple[bundle_items.StaleBundle, ...]:
    """The stale bundles of *type_slug* in *requirements_dir*, in file-name order. Reads only."""
    requirements_dir = pathlib.Path(requirements_dir)
    released = _last_released(requirements_dir, last_released)
    return bundle_items.pending_bundle(requirements_dir, type_slug, last_released=released or None).stale


def close_note(stale: bundle_items.StaleBundle, returned: tuple[str, ...]) -> str:
    """The ``## Close Note`` a retired *stale* bundle is closed with."""
    items = ", ".join(returned) if returned else "none"
    return (
        f"Retired by discovery: its version {stale.version} is at or below the last release "
        f"{stale.last_released}, so no pass would ever plan it. Items returned to open for the "
        f"next bundle: {items}."
    )


def retire_stale_bundles(
    requirements_dir: pathlib.Path,
    type_slug: str,
    last_released: str | None = None,
    *,
    err: TextIO = sys.stderr,
) -> list[RetiredBundle]:
    """Retire every stale bundle of *type_slug*; see the module docstring.

    Every write goes through the intake verbs (``reset_item``,
    ``close_item``). Returns the bundles closed. A retirement that is
    refused or fails leaves its bundle open and is narrated on *err*; the
    rest still run.
    """
    requirements_dir = pathlib.Path(requirements_dir)
    found = stale_bundles(requirements_dir, type_slug, last_released)
    if not found:
        return []
    # Imported here: ops.write is large and only a pass with work needs it.
    from pgai_agent_kanban.ops.write import close_item, reset_item

    try:
        ctx, project = context_for_project(requirements_dir, intake_dir=True)
    except OpsError:
        # CONVERT: the stale bundles stay open and never hold the slot;
        # nothing is written and the pass carries on.
        names = ", ".join(stale.path.name for stale in found)
        print(
            f"WARNING: cannot retire stale bundle(s) {names}: {requirements_dir.resolve().parent} is not a "
            "<kanban root>/projects/<project>/ directory",
            file=err,
        )
        return []
    retired: list[RetiredBundle] = []
    for stale in found:
        returned: list[str] = []
        try:
            for name in bundle_items.running_items(stale.path):
                # The reset's own "bundle may be in flight" warning does not
                # apply: the bundle is stale and is closed right after.
                with contextlib.redirect_stderr(io.StringIO()):
                    reset_item(ctx, project, name.removesuffix(".md"))
                returned.append(name)
            note = close_note(stale, tuple(returned))
            close_item(ctx, project, stale.path.stem, state=WONT_DO_STATE, note=note)
        except OpsError as exc:
            # CONVERT: the bundle stays open (and out of the slot); the items
            # reset so far are open and bundled as usual; the next pass retries.
            print(
                f"WARNING: could not retire stale bundle {stale.path.name}; it stays open and the next "
                f"pass retries (items returned to open so far: {', '.join(returned) or 'none'}): {exc}",
                file=err,
            )
            continue
        print(
            f"retired {stale.path.name} as {WONT_DO_STATE}: its version {stale.version} is at or below the "
            f"last release {stale.last_released}; items returned to open: {', '.join(returned) or 'none'}",
            file=err,
        )
        retired.append(RetiredBundle(stale, tuple(returned)))
    return retired


_USAGE = {
    "list": "list REQUIREMENTS_DIR TYPE_SLUG [LAST_RELEASED]",
    "retire": "retire REQUIREMENTS_DIR TYPE_SLUG [LAST_RELEASED]",
}


def main(argv: list | None = None) -> int:
    """Command-line entry point; see the module docstring."""
    args = list(sys.argv[1:] if argv is None else argv)
    if not args or args[0] in ("-h", "--help"):
        print(__doc__.strip())
        return 0
    command, rest = args[0], args[1:]
    if command not in _USAGE or not 2 <= len(rest) <= 3 or rest[1] not in TYPE_SLUGS:
        print(
            "usage: python3 -m pgai_agent_kanban.discovery.stale_bundles "
            + (_USAGE.get(command) or "{" + ",".join(_USAGE) + "} ..."),
            file=sys.stderr,
        )
        return 2
    requirements_dir = pathlib.Path(rest[0])
    last_released = rest[2] if len(rest) > 2 and rest[2] else None
    if command == "list":
        for stale in stale_bundles(requirements_dir, rest[1], last_released):
            print(f"{stale.path}\t{stale.version}\t{stale.last_released}")
    else:
        retire_stale_bundles(requirements_dir, rest[1], last_released)
    return 0


if __name__ == "__main__":
    sys.exit(main())
