"""
base_image_probe.py
===================
Tell an unreachable base image apart from a Dockerfile defect.

Every image test that builds a docker/<flavor>/Dockerfile uses this one
discriminator, for every flavor alike: each external image the
Dockerfile's FROM lines name is pulled standalone with
``<engine> pull <image_ref>``. A pull that fails is an environmental gap
(no network, no registry) and the caller skips, naming the image; when
every pull succeeds, a build that failed is a defect of the Dockerfile and
the caller fails. A flavor's name or a bare non-zero build exit is never
read as a network fault.

The cold-build lane probes before it builds; the shipped-image, build and
smoke fixtures probe only after a build has failed, so a passing build
pulls nothing extra.
"""

from __future__ import annotations

import pathlib
import re
import subprocess
from typing import Protocol

_FROM_LINE = re.compile(r"^\s*FROM\s+(\S+)(?:\s+AS\s+(\S+))?\s*$", re.IGNORECASE)


class _Flavor(Protocol):
    """What the probe needs of a flavor: its name and its Dockerfile."""

    name: str
    dockerfile: pathlib.Path


def extract_base_images(dockerfile: pathlib.Path) -> list[str]:
    """
    Return the external image references named by dockerfile's FROM lines.

    Handles multi-stage builds: a later `FROM <alias>` that refers to an
    earlier stage's `AS <alias>` name resolves to a local build stage, not
    an external registry pull, and is excluded from the result.
    """
    stage_aliases: set[str] = set()
    images: list[str] = []
    for line in dockerfile.read_text().splitlines():
        match = _FROM_LINE.match(line)
        if not match:
            continue
        image_ref, alias = match.group(1), match.group(2)
        if image_ref not in stage_aliases:
            images.append(image_ref)
        if alias:
            stage_aliases.add(alias)
    return images


def probe_base_image_reachable(engine: str, image_ref: str) -> tuple[bool, str]:
    """
    Probe registry reachability for image_ref via a standalone
    `<engine> pull`, independent of any build step. A pull of an image
    already present locally at the current digest returns 0 without a full
    re-download, so re-running this probe against a cached image is cheap.

    Returns (True, "") on success. Returns (False, detail) on failure,
    where detail is the last non-empty output line -- the skip-reason tail
    naming what the probe actually observed.
    """
    result = subprocess.run(
        [engine, "pull", image_ref],
        capture_output=True,
        text=True,
        timeout=180,
    )
    if result.returncode == 0:
        return True, ""
    lines = [ln.strip() for ln in (result.stderr or result.stdout).splitlines() if ln.strip()]
    detail = lines[-1] if lines else f"{engine} pull exited {result.returncode}"
    return False, detail


def environmental_build_gap(engine: str, flavor: _Flavor) -> str | None:
    """
    Return a narrate-skip reason when one of flavor's base images is
    unreachable under engine, or None when the build should proceed (or,
    after a failed build, when the failure is the Dockerfile's).

    Every external FROM image in the Dockerfile is probed for reachability
    with a standalone pull. A probe failure names the specific engine,
    flavor, and image reference, rather than inferring a network cause from
    a bare non-zero build exit.
    """
    for image_ref in extract_base_images(flavor.dockerfile):
        reachable, detail = probe_base_image_reachable(engine, image_ref)
        if not reachable:
            return (
                f"{flavor.name} base-image reachability probe failed under {engine}: "
                f"`{engine} pull {image_ref}` did not succeed ({detail}); treating this "
                "as an environmental network gap rather than a Dockerfile defect"
            )
    return None
