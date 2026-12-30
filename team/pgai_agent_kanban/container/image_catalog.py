"""
image_catalog.py — which flavors scripts/container-build.sh builds, and what
the engine's image store holds for them.

``container-build.sh`` is a thin front for a checkout's ``docker/build.sh``.
This module holds what it decides, so the script itself only parses flags,
gates, runs the engine and reports:

* :func:`flavor_catalog` — every flavor of a checkout, with whether it is
  declared: the declared flavors (the checkout's
  ``team/config/container-images.txt``) in manifest order, then the other
  ``docker/<flavor>/`` directories holding a ``Dockerfile`` in name order.
* :func:`select_flavors` — the flavors one run builds: the named ones in the
  order given (each once), or with ``--all`` every declared flavor in
  manifest order followed by any undeclared flavor named beside it. A name
  that is neither declared nor buildable raises :class:`UnknownFlavorsError`.
* :func:`parse_image_listing` — the engine's ``images --no-trunc --format
  '{{.Repository}}|{{.Tag}}|{{.ID}}|{{.CreatedAt}}'`` output, reduced to the
  ``pgai-kanban`` tags (a ``localhost/`` prefix, as podman prints it, is
  dropped).
* :func:`default_tag_flavor` — which flavor ``pgai-kanban:latest`` names: the
  flavor whose ``pgai-kanban:<flavor>`` image has the same image ID.
* :func:`list_lines` — the ``--list`` report: one line per flavor with
  whether it is declared, whether its image is in the store, whether the
  default tag names it, and when the image was created; then one line naming
  the flavor the default tag names.
* :func:`configured_entrypoint` and :func:`entrypoint_lines` — whether an
  image (or a container started from one) is a kanban image: the engine's
  ``image inspect`` / ``container inspect`` output configures the entrypoint
  every flavor's Dockerfile sets, ``["/entrypoint.sh"]``. For one that is
  not, :func:`base_image_flavor` names the flavor whose Dockerfile builds on
  it (its last ``FROM`` line), so the caller's remedy builds that flavor.

The module depends only on its own package and the standard library, so an
installed copy answers for any checkout named with ``--repo-root``.

Command line (container-build.sh calls it through pp_run_ops; it also runs by
file path, ``python3 team/pgai_agent_kanban/container/image_catalog.py ...``)::

    python3 -m pgai_agent_kanban.container.image_catalog select --repo-root DIR [--all] [FLAVOR ...]
    python3 -m pgai_agent_kanban.container.image_catalog list --repo-root DIR --images FILE
    python3 -m pgai_agent_kanban.container.image_catalog default-tag --repo-root DIR --images FILE
    python3 -m pgai_agent_kanban.container.image_catalog entrypoint --inspect FILE [--image REF] [--repo-root DIR]

``select`` prints the flavors to build, one per line. ``list`` prints the
report. ``default-tag`` prints ``absent`` when no image holds the default
tag, else ``present FLAVOR`` (``present -`` when no flavor tag shares its
image). ``entrypoint`` prints three ``key=value`` lines: ``kanban=yes|no|unknown``
(``unknown`` when the inspect output carries no readable ``Config``),
``entrypoint=`` the configured entrypoint as JSON (``null`` for none), and
``flavor=`` the flavor whose Dockerfile builds on ``--image`` (empty when
none does or no ``--repo-root`` is given). Exit codes: 0 success; 2 usage
error (nothing selected); 3 a named flavor is unknown (the unknown names and
the known flavors are on stderr).
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import pathlib
import sys
from collections.abc import Iterable, Sequence

# Run by file path or loaded from a file outside its package, this module
# has no parent package and the interpreter puts only its own directory on
# sys.path, so the package import below would not resolve. Put this file's
# own package root -- the directory holding the pgai_agent_kanban/ this file
# sits in -- at the front of sys.path so it resolves from the same tree,
# never another. Imported as a package member, sys.path is left untouched.
if not __package__:
    _OWN_PACKAGE_ROOT = str(pathlib.Path(__file__).resolve().parents[2])
    if _OWN_PACKAGE_ROOT not in sys.path:
        sys.path.insert(0, _OWN_PACKAGE_ROOT)

from pgai_agent_kanban.container.image_build import IMAGE_REPOSITORY, docker_dir, dockerfile_flavors  # noqa: E402
from pgai_agent_kanban.lib.container_images import declared_container_images, manifest_path  # noqa: E402

#: The tag container-up.sh runs when kanban.cfg [docker] image is unchanged.
DEFAULT_TAG = "latest"

#: The registry prefix podman puts in front of a locally built image's name.
_LOCAL_REGISTRY_PREFIX = "localhost/"

#: The field separator of the engine listing format container-build.sh asks for.
LISTING_SEPARATOR = "|"

#: The entrypoint every flavor's Dockerfile configures; an image without it is not a kanban image.
KANBAN_ENTRYPOINT = ["/entrypoint.sh"]

#: Registry prefixes an engine may print in front of a Docker Hub image name.
_HUB_PREFIXES = ("docker.io/library/", "index.docker.io/library/", "docker.io/", "index.docker.io/")

EXIT_OK = 0
EXIT_USAGE = 2
EXIT_UNKNOWN_FLAVOR = 3


class UnknownFlavorsError(ValueError):
    """One or more requested names are neither declared nor buildable.

    ``unknown`` keeps request order; ``known`` is the catalog's flavor list.
    """

    def __init__(self, unknown: Sequence[str], known: Sequence[str]):
        self.unknown = list(unknown)
        self.known = list(known)
        listed = ", ".join(self.known) if self.known else "(none found)"
        super().__init__(f"unknown flavor(s): {', '.join(self.unknown)}; flavors of this checkout: {listed}")


@dataclasses.dataclass(frozen=True)
class Flavor:
    """One flavor of a checkout and whether its manifest declares it."""

    name: str
    declared: bool


@dataclasses.dataclass(frozen=True)
class StoredImage:
    """One ``pgai-kanban:<tag>`` image in the engine's store."""

    tag: str
    image_id: str
    created: str


def declared_flavors(repo_root: pathlib.Path | str) -> list[str]:
    """Return the flavors *repo_root*'s ``config/container-images.txt`` declares, in file order.

    In a checkout the manifest is ``team/config/container-images.txt``; an
    installed root, which has no ``team/`` directory, holds ``config/`` directly.
    """
    root = pathlib.Path(repo_root)
    team = root / "team"
    return declared_container_images(manifest_path(team if team.is_dir() else root))


def flavor_catalog(repo_root: pathlib.Path | str) -> list[Flavor]:
    """Return every flavor of *repo_root*: declared ones in manifest order, then the rest by name."""
    declared = declared_flavors(repo_root)
    buildable = dockerfile_flavors(repo_root)
    return [Flavor(name, True) for name in declared] + [
        Flavor(name, False) for name in buildable if name not in declared
    ]


def select_flavors(repo_root: pathlib.Path | str, names: Iterable[str], *, build_all: bool = False) -> list[str]:
    """Return the flavors one run builds, in build order, each once.

    With *build_all* the declared flavors come first in manifest order, then
    any other flavor in *names* in the order given. Raises
    :class:`UnknownFlavorsError` naming every requested name the catalog
    does not hold.
    """
    catalog = flavor_catalog(repo_root)
    known = [flavor.name for flavor in catalog]
    requested = list(names)
    unknown = [name for name in requested if name not in known]
    if unknown:
        raise UnknownFlavorsError(list(dict.fromkeys(unknown)), known)
    ordered = [flavor.name for flavor in catalog if flavor.declared] if build_all else []
    for name in requested:
        if name not in ordered:
            ordered.append(name)
    return ordered


def _kanban_tag(repository: str, tag: str) -> str | None:
    """The tag of a ``pgai-kanban`` image, or None for any other repository."""
    if repository.startswith(_LOCAL_REGISTRY_PREFIX):
        repository = repository[len(_LOCAL_REGISTRY_PREFIX) :]
    if repository != IMAGE_REPOSITORY or not tag or tag == "<none>":
        return None
    return tag


def parse_image_listing(text: str) -> dict[str, StoredImage]:
    """Return the ``pgai-kanban`` images of an engine listing, keyed by tag.

    Each line is ``REPOSITORY|TAG|ID|CREATED``; CREATED is everything after
    the third separator (docker prints it with spaces). Blank lines, lines
    with fewer fields and images of other repositories are skipped.
    """
    images: dict[str, StoredImage] = {}
    for raw in text.splitlines():
        fields = raw.strip().split(LISTING_SEPARATOR, 3)
        if len(fields) < 3:
            continue
        repository, tag, image_id = (field.strip() for field in fields[:3])
        created = fields[3].strip() if len(fields) > 3 else ""
        kanban_tag = _kanban_tag(repository, tag)
        if kanban_tag is not None and kanban_tag not in images:
            images[kanban_tag] = StoredImage(kanban_tag, image_id, created)
    return images


def default_tag_flavor(images: dict[str, StoredImage], flavor_order: Sequence[str] = ()) -> str | None:
    """Return the flavor the default tag names, or None when none does.

    A flavor is named when its ``pgai-kanban:<flavor>`` image has the default
    tag's image ID. Flavors in *flavor_order* are preferred in that order;
    otherwise the first other matching tag by name. Call only when the
    default tag is present.
    """
    default = images.get(DEFAULT_TAG)
    if default is None:
        return None
    matches = sorted(tag for tag, image in images.items() if tag != DEFAULT_TAG and image.image_id == default.image_id)
    for name in flavor_order:
        if name in matches:
            return name
    return matches[0] if matches else None


def default_tag_answer(images: dict[str, StoredImage], flavor_order: Sequence[str] = ()) -> str:
    """The ``default-tag`` verb's one line: ``absent``, or ``present FLAVOR`` (``-`` for none)."""
    if DEFAULT_TAG not in images:
        return "absent"
    return f"present {default_tag_flavor(images, flavor_order) or '-'}"


def list_lines(catalog: Sequence[Flavor], images: dict[str, StoredImage]) -> list[str]:
    """Return the ``--list`` report: a header, one line per flavor, and the default-tag line."""
    names = [flavor.name for flavor in catalog]
    default_flavor = default_tag_flavor(images, names)
    width = max([len("FLAVOR"), *(len(name) for name in names)])
    lines = [f"{'FLAVOR':<{width}}  DECLARED  IMAGE    DEFAULT  CREATED"]
    for flavor in catalog:
        image = images.get(flavor.name)
        declared = "yes" if flavor.declared else "no"
        present = "present" if image else "absent"
        default = "yes" if image and flavor.name == default_flavor else "no"
        created = (image.created or "unknown") if image else "-"
        lines.append(f"{flavor.name:<{width}}  {declared:<8}  {present:<7}  {default:<7}  {created}")
    default_ref = f"{IMAGE_REPOSITORY}:{DEFAULT_TAG}"
    if DEFAULT_TAG not in images:
        lines.append(f"{default_ref}: not in the image store")
    elif default_flavor:
        lines.append(f"{default_ref} names: {default_flavor}")
    else:
        lines.append(f"{default_ref} names: no flavor (its image carries no pgai-kanban:<flavor> tag)")
    return lines


class _Unreadable(ValueError):
    """The inspect output carries no ``Config`` to read an entrypoint from."""


def configured_entrypoint(inspect_text: str) -> list[str] | None:
    """Return the entrypoint an engine's inspect output configures (None for none).

    *inspect_text* is ``image inspect`` or ``container inspect`` JSON: a list
    of objects (the first is read) or one object. ``Config.Entrypoint`` may be
    a list, a string (podman's container inspect prints one) or null. Raises
    :class:`_Unreadable` when the text is not JSON or carries no ``Config``.
    """
    try:
        data = json.loads(inspect_text)
    except ValueError as exc:
        raise _Unreadable("the inspect output is not JSON") from exc
    if isinstance(data, list):
        data = data[0] if data else None
    config = data.get("Config") if isinstance(data, dict) else None
    if not isinstance(config, dict):
        raise _Unreadable("the inspect output carries no Config")
    entrypoint = config.get("Entrypoint")
    if entrypoint is None or entrypoint == "":
        return None
    if isinstance(entrypoint, str):
        return entrypoint.split()
    return [str(part) for part in entrypoint]


def is_kanban_entrypoint(entrypoint: list[str] | None) -> bool:
    """True when *entrypoint* is the one every flavor's Dockerfile configures."""
    return entrypoint == KANBAN_ENTRYPOINT


def normalize_image_ref(ref: str) -> str:
    """*ref* in one comparable form: Docker Hub prefixes dropped, ``:latest`` when untagged."""
    ref = ref.strip()
    for prefix in _HUB_PREFIXES:
        if ref.startswith(prefix):
            ref = ref[len(prefix) :]
            break
    if "@" not in ref and ":" not in ref.rsplit("/", 1)[-1]:
        ref += ":latest"
    return ref


def dockerfile_base_image(dockerfile: pathlib.Path) -> str | None:
    """The image the last ``FROM`` line of *dockerfile* names (its runtime base), or None.

    ``--platform=...`` and ``AS name`` are skipped; a name built from an
    ``ARG`` (``$`` in it) cannot be compared and yields None.
    """
    try:
        lines = dockerfile.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return None
    base = None
    for line in lines:
        words = line.split()
        if len(words) < 2 or words[0].upper() != "FROM":
            continue
        names = [word for word in words[1:] if not word.startswith("--")]
        base = names[0] if names and "$" not in names[0] else None
    return base


def base_image_flavor(repo_root: pathlib.Path | str, image: str) -> str | None:
    """The flavor of *repo_root* whose Dockerfile builds on *image*, in catalog order, or None."""
    wanted = normalize_image_ref(image)
    base = docker_dir(repo_root)
    for flavor in flavor_catalog(repo_root):
        named = dockerfile_base_image(base / flavor.name / "Dockerfile")
        if named and normalize_image_ref(named) == wanted:
            return flavor.name
    return None


def entrypoint_lines(inspect_text: str, image: str = "", repo_root: pathlib.Path | str | None = None) -> list[str]:
    """The ``entrypoint`` verb's three ``key=value`` lines (see the module docstring)."""
    try:
        entrypoint = configured_entrypoint(inspect_text)
    except _Unreadable:
        return ["kanban=unknown", "entrypoint=", "flavor="]
    kanban = is_kanban_entrypoint(entrypoint)
    flavor = ""
    if not kanban and image and repo_root is not None:
        flavor = base_image_flavor(repo_root, image) or ""
    return [f"kanban={'yes' if kanban else 'no'}", f"entrypoint={json.dumps(entrypoint)}", f"flavor={flavor}"]


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python3 -m pgai_agent_kanban.container.image_catalog",
        description=(
            "Answer scripts/container-build.sh: which flavors a run builds, and what the engine's image store "
            "holds for them. Exit 0 ok, 2 usage error, 3 unknown flavor."
        ),
    )
    sub = parser.add_subparsers(dest="command", metavar="VERB")

    p = sub.add_parser(
        "select",
        help="print the flavors one run builds, in build order",
        description="Print the named flavors in the order given, or with --all every declared flavor first.",
    )
    p.add_argument("--repo-root", metavar="DIR", required=True, help="the checkout the flavors are read from")
    p.add_argument("--all", action="store_true", help="every declared flavor, in manifest order")
    p.add_argument("flavors", nargs="*", metavar="FLAVOR", help="a flavor to build, e.g. rocky9")

    for verb, text in (
        ("list", "print the --list report"),
        ("default-tag", "print which flavor pgai-kanban:latest names ('absent', or 'present FLAVOR')"),
    ):
        p = sub.add_parser(verb, help=text, description=text[0].upper() + text[1:] + ".")
        p.add_argument("--repo-root", metavar="DIR", required=True, help="the checkout the flavors are read from")
        p.add_argument(
            "--images",
            metavar="FILE",
            required=True,
            help="the engine's 'images --no-trunc --format {{.Repository}}|{{.Tag}}|{{.ID}}|{{.CreatedAt}}' output",
        )

    p = sub.add_parser(
        "entrypoint",
        help="print whether an inspected image or container is a kanban image (kanban=, entrypoint=, flavor=)",
        description=(
            "Print kanban=yes|no|unknown, entrypoint=JSON and flavor=NAME: whether the inspect output configures "
            'the entrypoint ["/entrypoint.sh"], and the flavor whose Dockerfile builds on --image.'
        ),
    )
    p.add_argument("--inspect", metavar="FILE", required=True, help="the engine's image or container inspect output")
    p.add_argument("--image", metavar="REF", default="", help="the image's name, matched against each FROM line")
    p.add_argument("--repo-root", metavar="DIR", help="the checkout whose docker/<flavor>/Dockerfile files are read")
    return parser


def main(argv: list[str] | None = None) -> int:
    """CLI entry point; returns the exit code (see the module docstring)."""
    parser = _parser()
    args = parser.parse_args(argv)

    if args.command == "select":
        if not args.all and not args.flavors:
            print("image_catalog: name a FLAVOR or pass --all", file=sys.stderr)
            return EXIT_USAGE
        try:
            selected = select_flavors(args.repo_root, args.flavors, build_all=args.all)
        except UnknownFlavorsError as exc:
            print(f"image_catalog: {exc}", file=sys.stderr)
            return EXIT_UNKNOWN_FLAVOR
        for name in selected:
            print(name)
        return EXIT_OK

    if args.command in ("list", "default-tag"):
        images = parse_image_listing(pathlib.Path(args.images).read_text(encoding="utf-8", errors="replace"))
        catalog = flavor_catalog(args.repo_root)
        if args.command == "list":
            print("\n".join(list_lines(catalog, images)))
        else:
            print(default_tag_answer(images, [flavor.name for flavor in catalog]))
        return EXIT_OK

    if args.command == "entrypoint":
        text = pathlib.Path(args.inspect).read_text(encoding="utf-8", errors="replace")
        print("\n".join(entrypoint_lines(text, args.image, args.repo_root)))
        return EXIT_OK

    parser.print_help()
    return EXIT_USAGE


if __name__ == "__main__":
    sys.exit(main())
