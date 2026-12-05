"""
provider_install.py — the helpers the provider-home installers share.

``agents_install`` (agent files) and ``skills_install`` (skill directories)
each list what a release staged, compare it with every provider's home, and
serve the same command-line shape. The pieces that do not depend on what is
being installed live here once and both modules import them:

* :func:`absolute_path` — a path made absolute without resolving symlinks,
  so listings and remedies read the same from any working directory;
* :func:`probe_path` — ``stat`` a staged or installed path, returning
  ``None`` when nothing is there and handing any other error (a directory
  above it that cannot be searched, above all) to the caller's refusal,
  where ``Path.exists()`` and ``Path.is_file()`` would raise it raw;
* :func:`unsearchable_ancestor` — the directory such a refusal names, and
  :func:`unsearchable_refusal` — the refusal itself, built from the
  installer's own usage-error class and key;
* :func:`oserror_refusal` — the boundary of a listing: any ``OSError``
  raised inside it leaves as the installer's usage error, naming the path
  the operating system reported and its reason, so no filesystem error a
  probe above did not anticipate reaches the caller as a traceback;
* :func:`providers_missing_cli` — the providers whose CLI binary is not on
  ``PATH``, which a deploy skips;
* :func:`render_list_json` — a listing as sorted, indented JSON, the bytes
  ``list --json`` prints and the REST surfaces return;
* :func:`emit_usage` — a usage refusal printed as the dual-channel block,
  returning exit code 2.

The module has no command line of its own.

Public API:
    EXIT_USAGE
    absolute_path(path) -> Path
    ABSENT_ERRNOS
    probe_path(path, refusal) -> os.stat_result | None
    unsearchable_ancestor(path) -> Path
    unsearchable_refusal(make, error, subject, outcome) -> refusal
    oserror_refusal(make, error, fallback, outcome) -> context manager
    providers_missing_cli(providers, path=None) -> list[str]
    render_list_json(listing) -> str
    emit_usage(exc) -> int
"""

from __future__ import annotations

import contextlib
import errno
import json
import os
import pathlib
import shutil
from collections.abc import Callable, Iterable, Iterator
from typing import Protocol

from pgai_agent_kanban.lib.error_contract import emit_error_contract, shell_quote

__all__ = [
    "ABSENT_ERRNOS",
    "EXIT_USAGE",
    "JsonListing",
    "UsageRefusal",
    "absolute_path",
    "emit_usage",
    "oserror_refusal",
    "probe_path",
    "providers_missing_cli",
    "render_list_json",
    "unsearchable_ancestor",
    "unsearchable_refusal",
]

EXIT_USAGE = 2


class JsonListing(Protocol):
    """A listing that renders itself as JSON-ready data."""

    def to_dict(self) -> dict:
        """Return the listing as JSON-ready data."""
        ...


class UsageRefusal(Protocol):
    """A usage error carrying the dual-channel ``error``, ``message`` and
    ``remedy`` (``AgentsUsageError``, ``SkillsUsageError``)."""

    error: str
    message: str
    remedy: str


def absolute_path(path: str | os.PathLike[str]) -> pathlib.Path:
    """*path* made absolute against the working directory, without
    resolving symlinks, so output and remedies read the same from anywhere."""
    return pathlib.Path(os.path.abspath(path))


# The stat errors that mean "nothing is there" -- the set Path.exists()
# swallows. Any other error (a permission denial above all) is refused.
ABSENT_ERRNOS = frozenset({errno.ENOENT, errno.ENOTDIR, errno.EBADF, errno.ELOOP})


def unsearchable_ancestor(path: pathlib.Path) -> pathlib.Path:
    """The deepest ancestor of *path* that can itself be stat'ed -- the
    directory whose search permission stopped the lookup below it -- or
    *path* when no ancestor can be."""
    for parent in path.parents:
        try:
            parent.stat()
        except OSError:
            continue
        return parent
    return path


def probe_path(path: pathlib.Path, refusal: Callable[[OSError, pathlib.Path], Exception]) -> os.stat_result | None:
    """``stat`` *path*: its result, or ``None`` when nothing is there (an
    error in :data:`ABSENT_ERRNOS`). Any other error -- most often a
    directory above *path* that cannot be searched -- raises
    ``refusal(exc, blocker)``, *blocker* being :func:`unsearchable_ancestor`
    of *path*, so each installer refuses with its own usage error instead of
    the traceback ``Path.exists()`` or ``Path.is_file()`` would give."""
    try:
        return path.stat()
    except OSError as exc:
        if exc.errno in ABSENT_ERRNOS:
            return None
        raise refusal(exc, unsearchable_ancestor(path)) from exc


def unsearchable_refusal(
    make: Callable[[str, str, str], Exception], error: str, subject: str, outcome: str
) -> Callable[[OSError, pathlib.Path], Exception]:
    """A *refusal* for :func:`probe_path`: ``make(error, message, remedy)``,
    the message reading "<subject> could not be checked (<reason>);
    <blocker> cannot be searched, so <outcome>." and the remedy
    ``ls -ld <blocker>``, quoted with :func:`shell_quote` so it runs as
    printed, a path that is not valid UTF-8 included."""

    def refusal(exc: OSError, blocker: pathlib.Path) -> Exception:
        return make(
            error,
            f"{subject} could not be checked ({exc.strerror or exc}); {blocker} cannot be searched, so {outcome}.",
            f"ls -ld {shell_quote(str(blocker))}",
        )

    return refusal


def _reported_path(exc: OSError, fallback: str | os.PathLike[str]) -> str:
    """The path *exc* names (``filename``), else *fallback* made absolute
    when the working directory allows it."""
    name = exc.filename
    if isinstance(name, (str, bytes, os.PathLike)) and os.fspath(name):
        return os.fsdecode(name)
    try:
        return str(absolute_path(fallback))
    except OSError:
        return os.fsdecode(fallback)


@contextlib.contextmanager
def oserror_refusal(
    make: Callable[[str, str, str], Exception], error: str, fallback: str | os.PathLike[str], outcome: str
) -> Iterator[None]:
    """Turn any ``OSError`` raised inside the block into ``make(error,
    message, remedy)``: the message reading "<path> could not be read
    (<reason>), so <outcome>." and the remedy ``ls -ld <path>``, quoted with
    :func:`shell_quote` so it runs as printed. *path* is the one the operating system reported
    (``exc.filename``), or *fallback* (the staging path) when it reports
    none. Only ``OSError`` is converted: a usage error raised inside the
    block passes through unchanged, keeping its own key."""
    try:
        yield
    except OSError as exc:
        path = _reported_path(exc, fallback)
        raise make(
            error,
            f"{path} could not be read ({exc.strerror or exc}), so {outcome}.",
            f"ls -ld {shell_quote(path)}",
        ) from exc


def providers_missing_cli(providers: Iterable[str], path: str | None = None) -> list[str]:
    """Return the providers in *providers* whose CLI binary (named for the
    provider) is not found on *path* (default ``$PATH``) -- the providers
    ``deploy_provider_wrappers`` skips."""
    return [p for p in providers if shutil.which(p, path=path) is None]


def render_list_json(listing: JsonListing) -> str:
    """The list as JSON: keys sorted, two-space indent, trailing newline."""
    return json.dumps(listing.to_dict(), indent=2, sort_keys=True) + "\n"


def emit_usage(exc: UsageRefusal) -> int:
    """Print *exc*'s dual-channel block on stderr and return ``EXIT_USAGE``."""
    # BLOCK-WORTHY: the request names no staging directory or provider the
    # installer can act on; acting anyway would report on, or install into,
    # the wrong home or nowhere.
    emit_error_contract(exc.error, exc.message, exc.remedy)
    # CENSUS-ANCHOR: provider-install-usage-01
    return EXIT_USAGE
