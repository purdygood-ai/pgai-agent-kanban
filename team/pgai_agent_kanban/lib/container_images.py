r"""
container_images.py — the declared container-image manifest and the image
selection vocabulary the container tier accepts.

Python counterpart of ``container_tier_manifest_images``,
``container_tier_buildable_images`` and the name check inside
``container_tier_select_images`` in ``team/scripts/lib/container_tier.sh``:
the same manifest file, the same parse rule and the same request
vocabulary, so a surface that checks an image selection before handing it
to a container-tier harness (the REST deep-verify and cold-build-now
routes) accepts and refuses exactly the names the harness itself would.

Two kinds of flavor are accepted. *Declared* flavors are the ones the
manifest lists; ``all`` means these and only these. *Buildable* flavors are
the other ``docker/<flavor>/`` directories of the tree being built that
hold a ``Dockerfile`` (``pgai_agent_kanban.container.image_build.
dockerfile_flavors`` is the one reader of that rule); one is accepted only
when a request names it. Any other name is refused.

"Exactly" includes the split of one ``--image`` entry into names, which
follows bash's ``IFS=$', \t' read -r -a`` field splitting rather than a
plain regex split: an empty slot between two commas, or before a leading
comma, is an empty name the harness refuses; a single trailing comma adds
nothing; a whitespace-only entry names nothing at all (the harness then
lists the images and builds nothing when no other entry names one); and
only the entry's first line is read. An entry that is the empty string is
one empty name, refused, as the harness's own ``-z`` check keeps it.

    declared = declared_container_images(manifest_path(root))
    buildable = buildable_container_images(repo_root, declared)
    unknown = unknown_image_names(["debian", "all"], declared, buildable)

The manifest lives at ``config/container-images.txt`` relative to the
directory that also holds ``scripts/`` -- ``team/`` in a dev tree, the
kanban root in an installed copy -- which is the same file
``container_tier.sh`` resolves from its own location
(``scripts/lib/../../config``).
"""

from __future__ import annotations

import pathlib
import re
from collections.abc import Iterable, Sequence

from pgai_agent_kanban.container.image_build import dockerfile_flavors

__all__ = [
    "MANIFEST_RELATIVE_PATH",
    "SELECT_ALL",
    "buildable_container_images",
    "declared_container_images",
    "manifest_path",
    "selected_image_names",
    "split_image_entry",
    "split_image_request",
    "undeclared_image_names",
    "unknown_image_names",
]

#: The manifest's path relative to the directory holding ``scripts/``.
MANIFEST_RELATIVE_PATH = pathlib.PurePosixPath("config") / "container-images.txt"

#: The request word that selects every declared image.
SELECT_ALL = "all"

# The IFS container_tier.sh splits one request entry with (IFS=$', \t'):
# space and tab are IFS whitespace, the comma is the one non-whitespace
# separator. A field delimiter is either a comma together with any IFS
# whitespace around it, or a run of IFS whitespace alone.
_IFS_WHITESPACE = " \t"
_FIELD_DELIMITER = re.compile(r"[ \t]*,[ \t]*|[ \t]+")


def manifest_path(root: pathlib.Path | str) -> pathlib.Path:
    """Return the manifest path under *root*, the directory holding ``scripts/``."""
    return pathlib.Path(root) / MANIFEST_RELATIVE_PATH


def declared_container_images(manifest: pathlib.Path | str) -> list[str]:
    """Return the image names *manifest* declares, in file order.

    Surrounding whitespace is stripped; blank lines and lines starting with
    ``#`` are skipped; a name listed twice is returned once. A manifest that
    does not exist declares nothing and yields ``[]`` -- the harness then
    refuses every requested name, naming "(none declared)", and so does a
    caller of :func:`undeclared_image_names`.
    """
    path = pathlib.Path(manifest)
    if not path.is_file():
        return []
    names: list[str] = []
    for raw in path.read_text(encoding="utf-8").splitlines():
        name = raw.strip()
        if not name or name.startswith("#"):
            continue
        if name not in names:
            names.append(name)
    return names


def split_image_entry(entry: str) -> list[str]:
    r"""Return the names one ``--image`` value holds, split as the harness does.

    Mirrors ``container_tier_select_images``: the empty string is kept as one
    empty name (refused downstream as undeclared); any other entry is split
    the way ``IFS=$', \t' read -r -a parts <<< "$entry"`` splits it --

    * only the text before the first newline is read;
    * leading and trailing spaces and tabs are trimmed;
    * each comma ends a field, so ``"a,,b"`` is ``["a", "", "b"]`` and
      ``",a"`` is ``["", "a"]``;
    * spaces and tabs around a comma belong to that one delimiter, and a
      run of them alone also separates fields (``"a , b"`` and ``"a\tb"``
      are both ``["a", "b"]``);
    * a delimiter at the very end opens no extra field, so ``"a,"`` is
      ``["a"]`` while ``"a,,"`` is ``["a", ""]``;
    * an entry of only spaces and tabs is ``[]`` -- it names nothing.
    """
    if entry == "":
        return [""]
    line = entry.split("\n", 1)[0].strip(_IFS_WHITESPACE)
    if not line:
        return []
    fields = _FIELD_DELIMITER.split(line)
    # Leading/trailing whitespace is already trimmed, so an empty last field
    # can only follow a trailing comma, which read -a does not turn into a
    # field of its own.
    if fields and fields[-1] == "":
        fields.pop()
    return fields


def split_image_request(entries: Iterable[str]) -> list[str]:
    """Return the image names a list of request entries asks for, in order.

    Each entry is one ``--image`` value: a single name, a comma- or
    space-separated list of names, or ``all``; :func:`split_image_entry`
    splits it exactly as the harness does. An empty slot (``"a,,b"``,
    ``",a"``) and an empty entry (``""``) are kept as ``""`` so they are
    refused as undeclared names, as the harness refuses them; an entry of
    only spaces and tabs contributes no name, as in the harness.
    """
    names: list[str] = []
    for entry in entries:
        names.extend(split_image_entry(entry))
    return names


def undeclared_image_names(entries: Iterable[str], declared: Sequence[str]) -> list[str]:
    """Return the requested names that are neither ``all`` nor in *declared*.

    *entries* are request entries as :func:`split_image_request` reads them.
    The result keeps request order; an empty list means every requested
    name is acceptable.
    """
    return [name for name in split_image_request(entries) if name != SELECT_ALL and name not in declared]


def buildable_container_images(repo_root: pathlib.Path | str | None, declared: Sequence[str]) -> list[str]:
    """Return the flavors under *repo_root*'s ``docker/`` the manifest does not declare, by name.

    A flavor is a ``docker/<flavor>/`` directory holding a ``Dockerfile``
    (:func:`pgai_agent_kanban.container.image_build.dockerfile_flavors`).
    *repo_root* ``None``, or a tree with no ``docker/``, yields ``[]`` -- no
    undeclared flavor is then accepted, as in the harness.
    """
    if repo_root is None:
        return []
    return [name for name in dockerfile_flavors(repo_root) if name not in declared]


def unknown_image_names(entries: Iterable[str], declared: Sequence[str], buildable: Sequence[str]) -> list[str]:
    """Return the requested names that are neither ``all``, declared nor buildable.

    The names a harness refuses with ``container_tier.unknown_image``; an
    empty list means it accepts the request. Request order is kept.
    """
    return [name for name in undeclared_image_names(entries, declared) if name not in buildable]


def selected_image_names(entries: Iterable[str], declared: Sequence[str], buildable: Sequence[str]) -> list[str]:
    """Return the images an accepted request selects, in the harness's order.

    Declared flavors come first in manifest order, then buildable ones in
    *buildable* order; ``all`` adds every declared flavor and no buildable
    one. Names neither kind holds are left out -- check
    :func:`unknown_image_names` first.
    """
    names = split_image_request(entries)
    wanted = set(names)
    if SELECT_ALL in wanted:
        wanted.update(declared)
    return [name for name in [*declared, *buildable] if name in wanted]
