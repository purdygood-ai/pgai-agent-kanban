"""
build_image_cleanup.py
======================
Removes the images a test's own container build leaves behind.

A build that is meant to fail still commits every layer before the step that
fails, and under podman (or docker's classic builder) each of those layers is
an untagged image that outlives the test. A test that builds an image wraps
the build in :func:`removing_images_built_within`, which removes, when the
block ends on a pass or a failure:

* each tag in *tags* the block created (the tag alone is removed, never with
  ``--force``, so an image another tag still names stays), then
* every dangling image whose ID was not on the machine when the block
  started -- repeated while removing one exposes its parent as dangling.

What was on the machine before the block is read once, as the full image
list including intermediate images (``images -a -q --no-trunc``), so an image
that existed before -- tagged, intermediate or dangling -- is never removed,
even when the block's own work leaves it dangling (a ``--pull`` that moves
a base image's tag, for example). When that listing fails, nothing is
removed, since nothing could be told apart from what was already there. A
removal the engine refuses (an image a container still uses) is narrated and
never fails the test. The before/after comparison cannot tell the block's
build from another build running on the same engine at the same time, so a
concurrent build's dangling layers are removed with the block's own.

Then it removes the engine build cache the block made, and only that. The
cold builds pass ``--no-cache``, so a later build never reads those records:
left alone they only grow. Under docker the records ``buildx du --format
json`` lists after the block that it did not list before are removed one by
one with ``buildx prune --force --filter id=ID``; never ``--all``, never a
filter wider than one record, never an image or a volume. Under podman a
build's cache is the untagged layer images it committed, which the dangling
image removal above already takes. When the cache cannot be listed (a docker
whose buildx has no ``du --format json``) or the engine is neither, one line
says the build cache was left and names the size the engine reports for it.
As with images, a concurrent build's records cannot be told from the block's.

The same commands work under docker and podman: the engine is whichever
binary the test already builds with.

HOW TO USE
----------
    from tests.fixtures.build_image_cleanup import removing_images_built_within

    with removing_images_built_within(engine, tags=[tag], label="cold-build"):
        result = subprocess.run([engine, "build", "--tag", tag, ...])
        assert result.returncode != 0
"""

from __future__ import annotations

import contextlib
import json
import subprocess
from collections.abc import Iterable, Iterator

# Commands that only list or remove images answer in seconds; this bounds a
# hung engine without cutting off a slow one.
_ENGINE_TIMEOUT_SECONDS = 120

# Upper bound on removal passes: each pass removes the current dangling
# leaves, which can expose their parents, so a chain of N layers needs at
# most N passes. A failed build leaves one image per completed step.
_MAX_REMOVAL_PASSES = 50


def _engine(engine: str, *args: str) -> subprocess.CompletedProcess[str] | None:
    """Run ``<engine> <args>``; None when the engine cannot be run at all."""
    try:
        return subprocess.run(
            [engine, *args],
            capture_output=True,
            text=True,
            timeout=_ENGINE_TIMEOUT_SECONDS,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None


def _normalize_id(image_id: str) -> str:
    """An image ID in one comparable form: lowercase, without ``sha256:``."""
    return image_id.strip().lower().removeprefix("sha256:")


def _listed_ids(engine: str, *args: str) -> dict[str, str] | None:
    """The image IDs ``<engine> images <args>`` lists, keyed by their
    normalized form, each mapped to the ID as the engine printed it; None
    when the listing fails."""
    result = _engine(engine, "images", *args)
    if result is None or result.returncode != 0:
        return None
    listed: dict[str, str] = {}
    for line in result.stdout.splitlines():
        if line.strip():
            listed.setdefault(_normalize_id(line), line.strip())
    return listed


def image_ids_on_machine(engine: str) -> frozenset[str] | None:
    """Every image ID *engine* holds, intermediate images included, in
    normalized form; None when the engine cannot list them."""
    listed = _listed_ids(engine, "-a", "-q", "--no-trunc")
    return None if listed is None else frozenset(listed)


def _tag_exists(engine: str, tag: str) -> bool:
    result = _engine(engine, "image", "inspect", tag)
    return result is not None and result.returncode == 0


def remove_images_built_since(
    engine: str,
    before: frozenset[str],
    *,
    new_tags: Iterable[str] = (),
    label: str = "build-image-cleanup",
) -> list[str]:
    """Remove *new_tags*, then every dangling image of *engine* whose ID is
    not in *before*; return what was removed (tags, then image IDs).

    *before* is :func:`image_ids_on_machine` taken before the build started.
    *new_tags* are tags the build created that did not exist before it.
    Refusals are narrated under ``[label]`` and never raised.
    """
    removed: list[str] = []
    for tag in new_tags:
        if not _tag_exists(engine, tag):
            continue
        result = _engine(engine, "image", "rm", tag)
        if result is not None and result.returncode == 0:
            removed.append(tag)
        else:
            detail = (result.stderr.strip() if result is not None else "") or "the engine could not be run"
            print(f"[{label}] [{engine}] could not remove the build's tag {tag}: {detail}", flush=True)

    refused: dict[str, str] = {}
    for _ in range(_MAX_REMOVAL_PASSES):
        dangling = _listed_ids(engine, "-q", "--no-trunc", "--filter", "dangling=true")
        if dangling is None:
            print(f"[{label}] [{engine}] could not list dangling images; the build's untagged images stay", flush=True)
            break
        candidates = [raw for key, raw in dangling.items() if key not in before and key not in refused]
        if not candidates:
            break
        progressed = False
        for raw in candidates:
            result = _engine(engine, "image", "rm", raw)
            if result is not None and result.returncode == 0:
                removed.append(raw)
                progressed = True
            else:
                refused[_normalize_id(raw)] = (
                    result.stderr.strip() if result is not None else ""
                ) or "the engine could not be run"
        if not progressed:
            break
    for key, detail in refused.items():
        print(f"[{label}] [{engine}] could not remove untagged image {key} the build left: {detail}", flush=True)
    if removed:
        print(f"[{label}] [{engine}] removed {len(removed)} image(s) the build left: {' '.join(removed)}", flush=True)
    return removed


#: The engines whose build cache is a store of its own, listed and pruned by record ID.
_BUILD_CACHE_BY_RECORD = ("docker",)

#: The engines whose build cache is the untagged layer images a build commits.
_BUILD_CACHE_AS_IMAGES = ("podman",)


def build_cache_ids_on_machine(engine: str) -> frozenset[str] | None:
    """The build cache record IDs *engine* holds; None when they cannot be
    listed. An engine whose cache is its layer images has no records."""
    if engine in _BUILD_CACHE_AS_IMAGES:
        return frozenset()
    if engine not in _BUILD_CACHE_BY_RECORD:
        return None
    result = _engine(engine, "buildx", "du", "--format", "json")
    if result is None or result.returncode != 0:
        return None
    ids = set()
    for line in result.stdout.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            record = json.loads(line)
        except ValueError:
            return None
        record_id = (record.get("ID") or record.get("Id") or record.get("id")) if isinstance(record, dict) else None
        if not record_id:
            return None
        ids.add(str(record_id).strip())
    return frozenset(ids)


def _build_cache_size(engine: str) -> str:
    """The build cache size ``<engine> system df`` reports, or a phrase saying it is unknown."""
    result = _engine(engine, "system", "df", "--format", "{{.Type}}\t{{.Size}}")
    if result is not None and result.returncode == 0:
        for line in result.stdout.splitlines():
            kind, _, size = line.partition("\t")
            if kind.strip().lower() == "build cache" and size.strip():
                return size.strip()
    return "an unknown size"


def remove_build_cache_since(
    engine: str, before: frozenset[str] | None, *, label: str = "build-image-cleanup"
) -> list[str]:
    """Remove the build cache records *engine* holds now that are not in
    *before* (:func:`build_cache_ids_on_machine` taken before the build);
    return the IDs removed.

    Each record goes by its own ID, so nothing the operator built earlier is
    touched. An engine whose cache is its layer images has nothing left to
    remove here. When the records cannot be told apart -- either listing
    failed, or the engine keeps no listable cache -- nothing is removed and
    one line names the size of the build cache left.
    """
    if engine in _BUILD_CACHE_AS_IMAGES:
        return []
    after = build_cache_ids_on_machine(engine) if before is not None else None
    if before is None or after is None:
        print(
            f"[{label}] [{engine}] cannot remove the build cache this build made: {engine} cannot list its "
            f"build cache records; the build cache left holds {_build_cache_size(engine)}",
            flush=True,
        )
        return []
    removed: list[str] = []
    for record_id in sorted(after - before):
        result = _engine(engine, "buildx", "prune", "--force", "--filter", f"id={record_id}")
        if result is not None and result.returncode == 0:
            removed.append(record_id)
        else:
            detail = (result.stderr.strip() if result is not None else "") or "the engine could not be run"
            print(f"[{label}] [{engine}] could not remove build cache record {record_id}: {detail}", flush=True)
    if removed:
        print(f"[{label}] [{engine}] removed {len(removed)} build cache record(s) the build made", flush=True)
    return removed


@contextlib.contextmanager
def removing_images_built_within(
    engine: str,
    *,
    tags: Iterable[str] = (),
    label: str = "build-image-cleanup",
) -> Iterator[None]:
    """Run the block, then remove the images it built under *engine*, on a
    pass, a failure or an interrupt: each of *tags* the block created, every
    dangling image that was not on the machine when the block started, and
    then the build cache records the block made."""
    tags = list(tags)
    cache_before = build_cache_ids_on_machine(engine)
    before = image_ids_on_machine(engine)
    tags_before = {tag for tag in tags if _tag_exists(engine, tag)} if before is not None else set()
    try:
        yield
    finally:
        if before is None:
            print(
                f"[{label}] [{engine}] could not list images before the build; removing none, "
                "since none could be told apart from images already on the machine",
                flush=True,
            )
        else:
            remove_images_built_since(
                engine,
                before,
                new_tags=[tag for tag in tags if tag not in tags_before],
                label=label,
            )
        remove_build_cache_since(engine, cache_before, label=label)
