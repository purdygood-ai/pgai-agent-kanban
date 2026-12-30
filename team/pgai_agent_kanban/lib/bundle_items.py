#!/usr/bin/env python3
"""
bundle_items.py — read which intake items the bundles in requirements/ list,
which of those items a shipped bundle left behind, and which bundle still
holds discovery's bundling slot.

A bundle is a requirements file with a ``## Bundled Items`` section. Each
item line names the item file by absolute path in backticks:

    - BUG-0001-example.md (`/abs/projects/p/bugs/BUG-0001-example.md`)

Discovery sets an item's ``## Status`` to ``running`` when it bundles it, and
the release that ships the bundle (cm-release Step 16b) promotes the item to
``done`` only when a DONE task claims its fix. An item no DONE task claims is
left at ``running`` while the bundle itself becomes ``done``: the item was
carried. The next discovery pass converts a carried item to
``needs-operator`` with an operator-inbox question
(:mod:`pgai_agent_kanban.discovery.carried`) instead of bundling it again;
discovery's item scan never offers one. Both read the answer from
:func:`carried_item_names` / :func:`listing_bundles`.

What counts as carried
----------------------
An item file whose own ``## Status`` is ``running`` is carried when at least
one bundle lists it and every bundle that lists it is closed -- its own
``## Status`` is ``done`` or ``wont-do``. An item listed by a bundle that is
still open or running is in flight and is not carried.

What counts as orphaned
-----------------------
A ``running`` item that no bundle in requirements/ lists at all is orphaned:
the bundle that set it running was archived, purged or deleted while the
item was still unfinished, so nothing will ever close it. Discovery's item
scan re-offers an orphaned item with a WARNING (:func:`is_orphaned`), so an
install whose bundle was already moved heals on its next tick. The archive
plan and the shipped-bundle purge hold a bundle while any item it lists is
still ``running`` (:func:`running_items`), so a new orphan is not made.

Ride-along holds
----------------
An operator's requirement lists the bugs the PM chose to ride along with it
in its own ``## Bundled Items``. While it is ``open`` and above the last
release it holds those bugs: its plan must ticket them, so discovery's item
scan leaves an ``open`` bug it lists out of every bundle
(:func:`ride_along_holders`). A recovery that returns the requirement to
``open`` returns its bugs with it, and they wait for its plan.

Superseded bundles
------------------
An RC unwind renames the RC's bundle to
``<name>.SUPERSEDED-on-cancel-<timestamp>.md`` and sets its ``## Status`` to
``wont-do``. A bundle with that name is closed whatever its ``## Status``
says, so a file renamed before its status was written never holds the slot
or the items it lists.

The bundling slot
-----------------
:func:`pending_bundle` answers discovery's mint governor: the first bundle
of one type (``bugfix`` or ``priority``) that has not reached a closed
``## Status`` holds the slot, and no second bundle of that type is minted
while it does. A ``running`` bundle whose ``## PM Task`` is DONE or WONT-DO,
or no longer exists (no live task folder of that name: deleted, or moved to
the archive), and whose version is not the Active RC is stuck instead -- its
PM decomposed nothing that will ever ship it -- and is reported rather than
holding the slot. An ``open`` bundle (or one with no ``## Status``) whose version is at
or below the project's Last Released is stale instead: no pass will ever
plan it, so it never holds the slot, and discovery retires it
(:mod:`pgai_agent_kanban.discovery.stale_bundles`), returning the items it
left ``running`` to ``open``. Statuses are read through
``terminal_states.canonical_state``, so a legacy ``superseded`` status reads
as ``wont-do``.

Items are matched by file name, so a bundle written on another install root
still names the same item.

Public API:
    parse_bundled_item_paths(bundle_text) -> list[str]
    lists_ride_along(bundle_text) -> bool
    listing_bundles(requirements_dir) -> dict[str, list[ListingBundle]]
    bundle_listings(requirements_dir) -> dict[str, list[str]]
    bundle_pm_task(bundle_text) -> str
    carried_names_from(listings) -> frozenset[str]
    carried_item_names(requirements_dir) -> frozenset[str]
    is_carried(status, name, carried) -> bool
    is_orphaned(status, name, listed) -> bool
    is_superseded_name(name) -> bool
    ride_along_holders(requirements_dir, release_state=None) -> dict[str, str]
    running_items(bundle_path) -> list[str]
    open_items(bundle_path) -> list[pathlib.Path]
    pending_bundle(requirements_dir, type_slug, tasks_dir=None,
                   release_state=None, last_released=None) -> SlotAnswer
    stuck_requirements(requirements_dir, tasks_dir=None,
                       release_state=None) -> tuple[StuckBundle, ...]

Commands (``python3 -m pgai_agent_kanban.lib.bundle_items <command> ...``):

  pending REQUIREMENTS_DIR TYPE_SLUG [TASKS_DIR] [RELEASE_STATE] [LAST_RELEASED]
      Print one ``stuck<TAB>PATH<TAB>PM_TASK<TAB>PM_STATE<TAB>VERSION`` line
      per stuck bundle of TYPE_SLUG, then one
      ``stale<TAB>PATH<TAB>VERSION<TAB>LAST_RELEASED`` line per stale one,
      then ``pending<TAB>PATH`` for the bundle holding the slot when one
      does. TASKS_DIR defaults to the ``tasks`` directory beside
      REQUIREMENTS_DIR, RELEASE_STATE to the ``release-state.md`` beside it,
      and LAST_RELEASED to that file's ``## Last Released``; an empty
      argument takes its default.
  running-items BUNDLE
      Print the file name of each item BUNDLE lists whose own ``## Status``
      is ``running``, one per line, in listed order.
  open-items BUNDLE
      Print the absolute path of each item BUNDLE lists whose own
      ``## Status`` is ``open`` or absent, one per line, in listed order:
      the items a bundling pass wrote into BUNDLE but did not get to mark
      ``running`` before it was stopped.

Every command exits 0; a wrong argument count prints the usage on stderr and
exits 2. ``--help`` prints this text and exits 0.
"""

from __future__ import annotations

import dataclasses
import functools
import os
import pathlib
import re
import sys
from typing import Union
from collections.abc import Iterable, Mapping

# Run by file path (``python3 .../bundle_items.py``) or loaded from a file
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

from pgai_agent_kanban.cm.read_state_field import (  # noqa: E402
    ReleaseStateValidationError,
    read_release_state_field,
)
from pgai_agent_kanban.lib import md_fields, semver  # noqa: E402
from pgai_agent_kanban.lib.terminal_states import (  # noqa: E402
    CLOSED_STATES,
    TERMINAL_STATES,
    canonical_state,
)
from pgai_agent_kanban.task_status import read_section, read_state  # noqa: E402

__all__ = [
    "CLOSED_BUNDLE_STATUSES",
    "ListingBundle",
    "SUPERSEDED_ON_CANCEL_MARKER",
    "SlotAnswer",
    "StaleBundle",
    "StuckBundle",
    "bundle_listings",
    "bundle_pm_task",
    "carried_item_names",
    "carried_names_from",
    "has_bundled_items_section",
    "is_carried",
    "is_orphaned",
    "is_superseded_name",
    "listing_bundles",
    "lists_ride_along",
    "open_items",
    "parse_bundled_item_paths",
    "pending_bundle",
    "ride_along_holders",
    "running_items",
    "stuck_requirements",
]

PathLike = Union[str, "os.PathLike[str]"]

#: A bundle in one of these states has shipped or been abandoned; the items
#: it lists are no longer in flight because of it. The shared closed-state
#: list (lib.terminal_states.CLOSED_STATES); a bundle still carrying the
#: retired "superseded" reads as wont-do, so it is closed too.
CLOSED_BUNDLE_STATUSES = frozenset(CLOSED_STATES)

#: The infix an RC unwind puts in the name of the bundle it supersedes:
#: ``<name>.SUPERSEDED-on-cancel-<timestamp>.md``.
SUPERSEDED_ON_CANCEL_MARKER = ".SUPERSEDED-on-cancel-"

_RUNNING = "running"
_OPEN = "open"
_WONT_DO = "wont-do"
_NO_RC = "none"
#: ``StuckBundle.pm_state`` of a PM task that has no live task folder.
PM_TASK_DELETED = "deleted"
_INTAKE_DIRS = ("bugs", "priority")

#: The heading of a bundle's item list, read through task_status.read_section
#: with ``end_at_subheading``: a ``###`` line ends the list, as any later
#: heading does.
BUNDLED_ITEMS_HEADING = "Bundled Items"
_ITEM_PATH_RE = re.compile(r"\(`([^`]+)`\)")
# A ## PM Task value that can name a task folder: one path component.
_TASK_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


def parse_bundled_item_paths(bundle_text: str) -> list[str]:
    """Extract the item paths from the ``## Bundled Items`` section.

    Returns the paths in listed order; an empty list when the section is
    absent or holds no backtick-in-parentheses path. Each item line reads:

        - FILENAME.md (`/absolute/path/to/FILENAME.md`)

    The section is read by ``task_status.read_section`` with
    ``end_at_subheading`` and ``closed_fences`` (see
    :func:`has_bundled_items_section`): a ``## Bundled Items`` inside a code
    sample lists nothing.
    """
    body = read_section(bundle_text, BUNDLED_ITEMS_HEADING, end_at_subheading=True, closed_fences=True) or ""
    item_paths: list[str] = []
    for line in body.splitlines():
        m = _ITEM_PATH_RE.search(line)
        if m:
            item_paths.append(m.group(1).strip())
    return item_paths


def has_bundled_items_section(bundle_text: str) -> bool:
    """True when *bundle_text* carries a ``## Bundled Items`` heading.

    The same reading as :func:`parse_bundled_item_paths`, so a file this
    reports as a bundle is one whose item list that function reads.
    """
    return read_section(bundle_text, BUNDLED_ITEMS_HEADING, end_at_subheading=True, closed_fences=True) is not None


@functools.cache
def _ride_along_line_re() -> re.Pattern[str]:
    """The pattern of a ``## Bundled Items`` line that lists a ride-along bug.

    The line ends in a dash and the ride-along marker ops.write writes
    (``RIDE_ALONG_SUFFIX``), loose about the dash and the spacing. The marker
    is imported here, not at module level, so this light reader never loads
    the ops write layer unless a file it reads has an item list to test.
    """
    from pgai_agent_kanban.ops.write import RIDE_ALONG_SUFFIX

    return re.compile(rf"\s[-\u2013\u2014]+\s*{re.escape(RIDE_ALONG_SUFFIX)}\s*$", re.IGNORECASE)


def lists_ride_along(bundle_text: str) -> bool:
    """True when a line of *bundle_text*'s ``## Bundled Items`` lists a ride-along bug.

    ``ops.write.ride_along_item`` lists a deferred bug in an operator's own
    requirements file as ``- NAME (`PATH`) — ride-along``. A generated bug or
    priority bundle never ends a line that way -- its
    ``— hygiene ride-along (piggyback on ...)`` lines end in the parenthesis
    -- so a file with at least one such line is the operator's own
    requirements file, not a generated bundle, even though it has the
    section. The section is read as :func:`parse_bundled_item_paths` reads
    it; False when the section is absent or empty.
    """
    body = read_section(bundle_text, BUNDLED_ITEMS_HEADING, end_at_subheading=True, closed_fences=True)
    if not body or not body.strip():
        return False
    pattern = _ride_along_line_re()
    return any(pattern.search(line) for line in body.splitlines())


def is_superseded_name(name: str) -> bool:
    """True when *name* is a bundle an RC unwind renamed (superseded)."""
    return SUPERSEDED_ON_CANCEL_MARKER.lower() in name.lower()


def _status_of(text: str) -> str:
    """The lower-cased first token of the ``## Status`` value; ``open`` when
    the field is absent or empty (discovery's default for a bundle)."""
    tokens = md_fields.field_value(text, "Status").split()
    return tokens[0].lower() if tokens else "open"


def _bundle_status(name: str, text: str) -> str:
    """A bundle's status as written, or ``wont-do`` for a superseded name."""
    return _WONT_DO if is_superseded_name(name) else _status_of(text)


@dataclasses.dataclass(frozen=True)
class ListingBundle:
    """One bundle that lists an item.

    Attributes:
        path:   The bundle file in requirements/.
        status: Its ``## Status`` as :func:`bundle_listings` reads it
                (lower-cased first token; ``open`` when absent; ``wont-do``
                for a superseded name).
    """

    path: pathlib.Path
    status: str


def listing_bundles(requirements_dir: PathLike) -> dict[str, list[ListingBundle]]:
    """Map each item file name a bundle lists to the bundles that list it,
    in file-name order of the bundles.

    Reads every ``*.md`` file directly under *requirements_dir* that has a
    ``## Bundled Items`` section. A superseded bundle's status reads as
    ``wont-do`` whatever its file says. A missing directory or an unreadable
    file contributes nothing. A bundle that lists one item twice appears
    twice under its name.
    """
    listings: dict[str, list[ListingBundle]] = {}
    root = pathlib.Path(requirements_dir)
    if not root.is_dir():
        return listings
    for bundle in sorted(root.glob("*.md")):
        try:
            text = bundle.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        paths = parse_bundled_item_paths(text)
        if not paths:
            continue
        listing = ListingBundle(bundle, _bundle_status(bundle.name, text))
        for item_path in paths:
            listings.setdefault(pathlib.PurePath(item_path).name, []).append(listing)
    return listings


def bundle_listings(requirements_dir: PathLike) -> dict[str, list[str]]:
    """Map each item file name a bundle lists to the statuses of the bundles
    that list it, in file-name order of the bundles (see
    :func:`listing_bundles`, which also keeps each bundle's path)."""
    return {name: [bundle.status for bundle in bundles] for name, bundles in listing_bundles(requirements_dir).items()}


def carried_names_from(listings: Mapping[str, list[str]]) -> frozenset[str]:
    """The names in *listings* (from :func:`bundle_listings`) whose every
    listing bundle is closed."""
    return frozenset(
        name
        for name, statuses in listings.items()
        if statuses and all(canonical_state(status) in CLOSED_BUNDLE_STATUSES for status in statuses)
    )


def carried_item_names(requirements_dir: PathLike) -> frozenset[str]:
    """Return the file names of the items whose every listing bundle is closed.

    The caller applies the item's own ``## Status`` (see :func:`is_carried`):
    only a ``running`` item in this set is carried.
    """
    return carried_names_from(bundle_listings(requirements_dir))


def is_carried(status: str, name: str, carried: Iterable[str]) -> bool:
    """True when an item at *status* named *name* was carried: it is
    ``running`` and its name is in *carried* (from :func:`carried_item_names`)."""
    return status.strip().lower() == _RUNNING and name in carried


def is_orphaned(status: str, name: str, listed: Iterable[str]) -> bool:
    """True when an item at *status* named *name* is orphaned: it is
    ``running`` and no bundle lists it (*listed* is the key set of
    :func:`bundle_listings`)."""
    return status.strip().lower() == _RUNNING and name not in listed


def ride_along_holders(requirements_dir: PathLike, release_state: PathLike | None = None) -> dict[str, str]:
    """Map each item an open requirement above the last release lists to that
    requirement's file name (the first in file-name order).

    Such a requirement is a file in *requirements_dir* whose ``## Bundled
    Items`` has a ride-along line (:func:`lists_ride_along`) and whose
    canonical ``## Status`` is ``open`` or absent: its plan must ticket every
    item it lists, so a bug it lists waits for it rather than going into a
    bundle of its own. A superseded name or a closed status holds nothing,
    and nor does a requirement :func:`_stale` finds at or below the
    ``## Last Released`` of *release_state* (default: the release-state.md
    beside *requirements_dir*), which is never planned. An unknown last
    release or a version that does not parse keeps the hold, as it keeps a
    bundle from reading stale.

    *requirements_dir* is listed once, each open listing file read once
    more and the release state at most once, however many items there are.
    """
    root = pathlib.Path(requirements_dir)
    state_file = pathlib.Path(release_state) if release_state else root.parent / "release-state.md"
    names_by_file: dict[pathlib.Path, list[str]] = {}
    for name, bundles in listing_bundles(root).items():
        for bundle in bundles:
            if canonical_state(bundle.status) == _OPEN:
                names_by_file.setdefault(bundle.path, []).append(name)
    holders: dict[str, str] = {}
    released: str | None = None
    released_read = False
    for path in sorted(names_by_file):
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if not lists_ride_along(text):
            continue
        if not released_read:
            released, released_read = _read_last_released(state_file), True
        if _stale(path, text, released) is not None:
            continue
        for name in names_by_file[path]:
            holders.setdefault(name, path.name)
    return holders


def _item_status(path: pathlib.Path) -> str:
    """The canonical first token of an item file's ``## Status``; ``""`` if none."""
    tokens = md_fields.read_field(path, "Status").split()
    return canonical_state(tokens[0]) if tokens else ""


def _item_file(project_root: pathlib.Path, listed_path: str) -> pathlib.Path | None:
    """The live file of a listed item: by name in the intake directories
    beside the bundle, else the path as listed; ``None`` when neither exists."""
    name = pathlib.PurePath(listed_path).name
    for directory in _INTAKE_DIRS:
        candidate = project_root / directory / name
        if candidate.is_file():
            return candidate
    listed = pathlib.Path(listed_path)
    return listed if listed.is_file() else None


def running_items(bundle_path: PathLike) -> list[str]:
    """File names of the items *bundle_path* lists whose own ``## Status`` is
    ``running``, in listed order, repeats dropped.

    Each item is looked up by name in the ``bugs/`` and ``priority/``
    directories beside the bundle's ``requirements/`` directory, then at the
    path the bundle lists. An item whose file is gone is not running. An
    unreadable bundle lists nothing.
    """
    bundle = pathlib.Path(bundle_path)
    try:
        text = bundle.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    project_root = bundle.parent.parent
    found: list[str] = []
    for listed_path in parse_bundled_item_paths(text):
        item = _item_file(project_root, listed_path)
        if item is None or item.name in found:
            continue
        if _item_status(item) == _RUNNING:
            found.append(item.name)
    return found


def open_items(bundle_path: PathLike) -> list[pathlib.Path]:
    """The live files of the items *bundle_path* lists whose own ``## Status``
    is ``open`` or absent, in listed order, repeats dropped.

    Discovery writes a bundle and then marks each item it lists ``running``;
    a pass stopped between the two leaves these behind. Items are looked up
    as :func:`running_items` looks them up; an item whose file is gone, and
    every item of an unreadable bundle, is left out.
    """
    bundle = pathlib.Path(bundle_path)
    try:
        text = bundle.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    project_root = bundle.parent.parent
    found: list[pathlib.Path] = []
    for listed_path in parse_bundled_item_paths(text):
        item = _item_file(project_root, listed_path)
        if item is None:
            continue
        item = item.resolve()
        if item in found:
            continue
        if _item_status(item) in ("", _OPEN):
            found.append(item)
    return found


# ---------------------------------------------------------------------------
# The bundling slot
# ---------------------------------------------------------------------------


@dataclasses.dataclass(frozen=True)
class StuckBundle:
    """A ``running`` bundle or requirement nothing will ship.

    Its PM task ended (DONE or WONT-DO) or no longer exists, and its version
    is not the Active RC.

    Attributes:
        path:     The bundle or requirements file.
        pm_task:  Its ``## PM Task`` value.
        pm_state: That task's ``## State``, canonical (``done``/``wont-do``),
                  or :data:`PM_TASK_DELETED` when the project has no task
                  folder of that name.
        version:  The bundle's version (``## Target Version``, else the
                  version in its name).
    """

    path: pathlib.Path
    pm_task: str
    pm_state: str
    version: str


@dataclasses.dataclass(frozen=True)
class StaleBundle:
    """An ``open`` bundle whose version is at or below the last release.

    Attributes:
        path:          The bundle file.
        version:       The bundle's version (``## Target Version``, else the
                       version in its name).
        last_released: The last released version it was compared with.
    """

    path: pathlib.Path
    version: str
    last_released: str


@dataclasses.dataclass(frozen=True)
class SlotAnswer:
    """What :func:`pending_bundle` found for one bundle type.

    Attributes:
        pending: The first bundle holding the slot, or ``None``.
        stuck:   Every stuck bundle of the type, in file-name order.
        stale:   Every stale bundle of the type, in file-name order.
    """

    pending: pathlib.Path | None
    stuck: tuple[StuckBundle, ...] = ()
    stale: tuple[StaleBundle, ...] = ()


def _read_active_rc(release_state: pathlib.Path) -> str | None:
    """The validated ``## Active RC``; ``none`` when the file is absent;
    ``None`` (unknown) when it fails validation or cannot be read."""
    try:
        return read_release_state_field(str(release_state), "Active RC")
    except (ReleaseStateValidationError, OSError, UnicodeDecodeError):
        return None


def _read_last_released(release_state: pathlib.Path) -> str | None:
    """The validated ``## Last Released``; ``none`` when the file or the field
    is absent; ``None`` (unknown) when it fails validation or cannot be read."""
    try:
        return read_release_state_field(str(release_state), "Last Released")
    except (ReleaseStateValidationError, OSError, UnicodeDecodeError):
        return None


def _stale(path: pathlib.Path, text: str, last_released: str | None) -> StaleBundle | None:
    """The :class:`StaleBundle` for an ``open`` bundle at or below *last_released*,
    or ``None`` when it is above it (or when either version is unknown).
    ``none`` reads as ``v0.0.0``, so nothing is at or below it."""
    if last_released is None:
        return None
    released = semver.parse_version(last_released) if last_released != _NO_RC else (0, 0, 0)
    version = _bundle_version(path.name, text)
    ours = semver.parse_version(version) if version else None
    if ours is None or released is None or semver.gt(ours, released):
        return None
    return StaleBundle(path, version, last_released)


def _bundle_version(name: str, text: str) -> str:
    """``## Target Version``'s first token, else the version in *name*."""
    tokens = md_fields.field_value(text, "Target Version").split()
    if tokens and semver.parse_version(tokens[0]) is not None:
        return tokens[0]
    return semver.from_filename(name)


def bundle_pm_task(text: str) -> str:
    """The bundle *text*'s ``## PM Task`` first token when it can name a task
    folder (one path component, not ``none``), else ``""``."""
    tokens = md_fields.field_value(text, "PM Task").split()
    pm_task = tokens[0] if tokens else ""
    if not _TASK_ID_RE.match(pm_task) or pm_task.lower() == _NO_RC:
        return ""
    return pm_task


def _stuck(path: pathlib.Path, text: str, tasks_dir: pathlib.Path, active_rc: str | None) -> StuckBundle | None:
    """The :class:`StuckBundle` for a ``running`` bundle, or ``None`` when it
    may still ship (or when anything needed to tell is unknown).

    A PM task with no task folder under *tasks_dir* is planning nothing: it
    reads as :data:`PM_TASK_DELETED`. A folder without a ``status.md`` is
    unknown and may still ship."""
    pm_task = bundle_pm_task(text)
    if not pm_task:
        return None
    task_dir = tasks_dir / pm_task
    if not os.path.lexists(task_dir):
        pm_state = PM_TASK_DELETED
    else:
        status_file = task_dir / "status.md"
        if not status_file.is_file():
            return None
        pm_state = canonical_state(read_state(status_file))
        if pm_state not in TERMINAL_STATES:
            return None
    if active_rc is None:
        return None
    version = _bundle_version(path.name, text)
    if active_rc != _NO_RC:
        ours, active = semver.parse_version(version), semver.parse_version(active_rc)
        if ours is None or active is None or semver.eq(ours, active):
            return None
    return StuckBundle(path, pm_task, pm_state, version)


def pending_bundle(
    requirements_dir: PathLike,
    type_slug: str,
    tasks_dir: PathLike | None = None,
    release_state: PathLike | None = None,
    last_released: str | None = None,
) -> SlotAnswer:
    """Find the ``*-<type_slug>-bundle-*.md`` bundle holding discovery's slot.

    A bundle holds the slot unless its name is superseded, its canonical
    ``## Status`` is closed (``done``/``wont-do``; ``superseded`` reads as
    ``wont-do``), it is ``running`` and stuck -- its ``## PM Task`` reads
    DONE or WONT-DO or has no task folder, and its version is not the
    Active RC -- or it is
    ``open`` and stale: its version is at or below the last release, so no
    pass will ever plan it. A bundle with no ``## Status`` or an unreadable
    file reads as open. A stuck verdict needs every fact: an unknown PM
    task, a task folder without a status.md, a release-state.md that fails validation or
    a version that does not parse while an RC is active leave the bundle
    holding the slot. A stale verdict likewise needs a readable last release
    and a bundle version that parses.

    Args:
        requirements_dir: The project's ``requirements/`` directory.
        type_slug:        ``bugfix`` or ``priority``.
        tasks_dir:        The project's task folders; defaults to ``tasks``
                          beside *requirements_dir*.
        release_state:    The project's release-state.md; defaults to the
                          one beside *requirements_dir*.
        last_released:    The project's last released version; defaults to
                          *release_state*'s ``## Last Released`` (``none``
                          when absent).

    Returns:
        A :class:`SlotAnswer`: the first bundle holding the slot in
        file-name order, and every stuck and every stale bundle of the type.
    """
    root = pathlib.Path(requirements_dir)
    tasks = pathlib.Path(tasks_dir) if tasks_dir else root.parent / "tasks"
    state_file = pathlib.Path(release_state) if release_state else root.parent / "release-state.md"
    if not root.is_dir():
        return SlotAnswer(None)
    pending: pathlib.Path | None = None
    stuck: list[StuckBundle] = []
    stale: list[StaleBundle] = []
    active_rc: str | None = None
    active_rc_read = False
    released: str | None = last_released or None
    released_read = released is not None
    for bundle in sorted(root.glob(f"*-{type_slug}-bundle-*.md")):
        if is_superseded_name(bundle.name) or not bundle.is_file():
            continue
        try:
            text = bundle.read_text(encoding="utf-8", errors="replace")
        except OSError:
            text = ""
        status = canonical_state(_status_of(text))
        if status in CLOSED_BUNDLE_STATUSES:
            continue
        if status == _RUNNING:
            if not active_rc_read:
                active_rc, active_rc_read = _read_active_rc(state_file), True
            found = _stuck(bundle, text, tasks, active_rc)
            if found is not None:
                stuck.append(found)
                continue
        elif status == _OPEN:
            if not released_read:
                released, released_read = _read_last_released(state_file), True
            old = _stale(bundle, text, released)
            if old is not None:
                stale.append(old)
                continue
        if pending is None:
            pending = bundle
    return SlotAnswer(pending, tuple(stuck), tuple(stale))


def stuck_requirements(
    requirements_dir: PathLike,
    tasks_dir: PathLike | None = None,
    release_state: PathLike | None = None,
) -> tuple[StuckBundle, ...]:
    """Every ``running`` requirements file above the last release that nothing will ship.

    A file counts when its canonical ``## Status`` is ``running``, its
    version (``## Target Version``, else the one in its name) is above the
    ``## Last Released`` of *release_state* (``none`` reads as ``v0.0.0``),
    and :func:`_stuck` finds it stuck: its PM task ended DONE or WONT-DO or
    no longer exists, and its version is not the Active RC. Operator-written
    requirements and generated bundles are both read; a superseded name, a
    file whose version does not parse and an unreadable release-state.md
    count nothing.

    Args:
        requirements_dir: The project's ``requirements/`` directory.
        tasks_dir:        The project's task folders; defaults to ``tasks``
                          beside *requirements_dir*.
        release_state:    The project's release-state.md; defaults to the
                          one beside *requirements_dir*.

    Returns:
        The stuck files, in file-name order.
    """
    root = pathlib.Path(requirements_dir)
    tasks = pathlib.Path(tasks_dir) if tasks_dir else root.parent / "tasks"
    state_file = pathlib.Path(release_state) if release_state else root.parent / "release-state.md"
    if not root.is_dir():
        return ()
    released = _read_last_released(state_file)
    floor = (0, 0, 0) if released == _NO_RC else semver.parse_version(released or "")
    if floor is None:
        return ()
    active_rc = _read_active_rc(state_file)
    found: list[StuckBundle] = []
    for path in sorted(root.glob("*.md")):
        if is_superseded_name(path.name) or not path.is_file():
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if canonical_state(_status_of(text)) != _RUNNING:
            continue
        ours = semver.parse_version(_bundle_version(path.name, text))
        if ours is None or not semver.gt(ours, floor):
            continue
        stuck = _stuck(path, text, tasks, active_rc)
        if stuck is not None:
            found.append(stuck)
    return tuple(found)


_USAGE = {
    "pending": "pending REQUIREMENTS_DIR TYPE_SLUG [TASKS_DIR] [RELEASE_STATE] [LAST_RELEASED]",
    "running-items": "running-items BUNDLE",
    "open-items": "open-items BUNDLE",
}
_ARITY = {"pending": (2, 5), "running-items": (1, 1), "open-items": (1, 1)}


def main(argv: list | None = None) -> int:
    """Command-line entry point; see the module docstring."""
    args = list(sys.argv[1:] if argv is None else argv)
    if not args or args[0] in ("-h", "--help"):
        print(__doc__.strip())
        return 0
    command, rest = args[0], args[1:]
    arity = _ARITY.get(command)
    if arity is None or not arity[0] <= len(rest) <= arity[1]:
        print(
            "usage: python3 -m pgai_agent_kanban.lib.bundle_items "
            + (_USAGE.get(command) or "{" + ",".join(_USAGE) + "} ..."),
            file=sys.stderr,
        )
        return 2
    if command == "pending":
        answer = pending_bundle(
            rest[0],
            rest[1],
            rest[2] if len(rest) > 2 else None,
            rest[3] if len(rest) > 3 else None,
            rest[4] if len(rest) > 4 else None,
        )
        for found in answer.stuck:
            print("\t".join(("stuck", str(found.path), found.pm_task, found.pm_state, found.version)))
        for old in answer.stale:
            print("\t".join(("stale", str(old.path), old.version, old.last_released)))
        if answer.pending is not None:
            print(f"pending\t{answer.pending}")
    elif command == "open-items":
        for path in open_items(rest[0]):
            print(path)
    else:
        for name in running_items(rest[0]):
            print(name)
    return 0


if __name__ == "__main__":
    sys.exit(main())
