"""
test_dockerfile_entrypoint_emitter.py
=====================================
Engine-free checks that every shipped image leaves the entrypoint's emitter
readable by the user the container runs as.

docker/entrypoint.sh sources /team/scripts/lib/error_contract.sh before it
does anything else, as the image's non-root user. A directory that COPY
creates on the way to its destination takes the COPY's --chmod mode, so a
``COPY --chmod=644`` into a directory that does not exist yet leaves that
directory without the execute bit and the file unreachable. Each Dockerfile
therefore:

  - creates /team/scripts/lib with its own RUN before the COPY, and
  - after its last USER instruction, runs ``test -r`` on the copied file, so
    an unreadable emitter fails the build instead of every container start.

The same holds for the two files beside it that the entrypoint gives a shell
on a terminal -- container_prompt.sh, which sets the container prompt, and
the ini_parser.sh it reads kanban.cfg with -- and every image exports
PGAI_KANBAN_CONTAINER=1, the marker every process in the container sees.

The container tier is operator-only, so nothing here builds an image; the
cold-build lane runs the entrypoint itself.
"""

from __future__ import annotations

import pathlib

import pytest

_REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent.parent.parent
_DOCKERFILES = sorted((_REPO_ROOT / "docker").glob("*/Dockerfile"))
_EMITTER = "/team/scripts/lib/error_contract.sh"
_EMITTER_DIR = "/team/scripts/lib"
_PROMPT_FILES = ("/team/scripts/lib/container_prompt.sh", "/team/scripts/lib/ini_parser.sh")


def _instructions(dockerfile: pathlib.Path) -> list[tuple[str, str]]:
    """(KEYWORD, arguments) per logical instruction, continuations joined, comments dropped."""
    out: list[tuple[str, str]] = []
    pending = ""
    for raw in dockerfile.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.endswith("\\"):
            pending += line[:-1] + " "
            continue
        keyword, _, args = (pending + line).strip().partition(" ")
        pending = ""
        out.append((keyword.upper(), args.strip()))
    return out


def test_every_flavor_is_checked() -> None:
    assert {"debian", "rocky9"} <= {p.parent.name for p in _DOCKERFILES}


@pytest.mark.parametrize("dockerfile", _DOCKERFILES, ids=lambda p: p.parent.name)
def test_the_emitter_directory_is_created_before_the_copy(dockerfile: pathlib.Path) -> None:
    instructions = _instructions(dockerfile)
    copies = [i for i, (k, a) in enumerate(instructions) if k == "COPY" and a.split()[-1] == _EMITTER]
    assert len(copies) == 1, f"{dockerfile}: expected one COPY to {_EMITTER}, found {len(copies)}"
    made = [
        i
        for i, (k, a) in enumerate(instructions)
        if k == "RUN" and "mkdir -p" in a and _EMITTER_DIR in a.split()
    ]
    assert made and made[0] < copies[0], (
        f"{dockerfile}: no 'RUN mkdir -p {_EMITTER_DIR}' before the COPY; the COPY would create the "
        "directory with its own --chmod mode"
    )


@pytest.mark.parametrize("dockerfile", _DOCKERFILES, ids=lambda p: p.parent.name)
def test_the_build_reads_the_emitter_as_the_container_user(dockerfile: pathlib.Path) -> None:
    instructions = _instructions(dockerfile)
    users = [i for i, (k, _a) in enumerate(instructions) if k == "USER"]
    assert users, f"{dockerfile} has no USER instruction"
    last_user = users[-1]
    assert instructions[last_user][1] not in ("root", "0"), f"{dockerfile}: the image's final user is root"
    checks = [
        i for i, (k, a) in enumerate(instructions) if k == "RUN" and a.split() == ["test", "-r", _EMITTER]
    ]
    assert checks and checks[-1] > last_user, (
        f"{dockerfile}: no 'RUN test -r {_EMITTER}' after the last USER instruction"
    )


@pytest.mark.parametrize("dockerfile", _DOCKERFILES, ids=lambda p: p.parent.name)
def test_the_prompt_files_are_copied_beside_the_emitter_and_read_as_the_container_user(
    dockerfile: pathlib.Path,
) -> None:
    instructions = _instructions(dockerfile)
    made = min(
        i for i, (k, a) in enumerate(instructions) if k == "RUN" and "mkdir -p" in a and _EMITTER_DIR in a.split()
    )
    last_user = max(i for i, (k, _a) in enumerate(instructions) if k == "USER")
    for target in _PROMPT_FILES:
        source = "team/scripts/lib/" + target.rsplit("/", 1)[1]
        copies = [i for i, (k, a) in enumerate(instructions) if k == "COPY" and a.split()[-2:] == [source, target]]
        assert len(copies) == 1 and copies[0] > made, f"{dockerfile}: expected one COPY {source} {target} after the mkdir"
        checks = [i for i, (k, a) in enumerate(instructions) if k == "RUN" and f"test -r {target}" in a]
        assert checks and checks[-1] > last_user, f"{dockerfile}: no 'test -r {target}' after the last USER instruction"


@pytest.mark.parametrize("dockerfile", _DOCKERFILES, ids=lambda p: p.parent.name)
def test_the_image_exports_the_container_marker(dockerfile: pathlib.Path) -> None:
    envs = [a for k, a in _instructions(dockerfile) if k == "ENV"]
    assert any("PGAI_KANBAN_CONTAINER=1" in a.split() for a in envs), f"{dockerfile}: no ENV PGAI_KANBAN_CONTAINER=1"
