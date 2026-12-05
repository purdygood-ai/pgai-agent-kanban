"""
test_dockerfile_requirements_install.py
=======================================
Engine-free checks that both shipped images take their Python packages from
the repository's requirements files rather than a list of their own:

  - Each Dockerfile COPYs requirements.txt and requirements-test.txt from
    the build context (the repo root) into one directory and installs with
    ``python3 -m pip install --no-cache-dir -r requirements-test.txt`` run
    from that directory, so the nested ``-r requirements.txt`` resolves.
  - No RUN instruction names a pip package directly, and none carries an
    unquoted ``>`` — in a shell RUN line that is a redirection, so a
    version limit written that way never reaches pip.
  - Each Dockerfile also COPYs requirements-codegraph-languages.txt into
    that directory and installs it with ``--only-binary=:all:``.
  - requirements-test.txt includes requirements.txt and declares
    pytest-xdist at 3.8 or later.
  - docker/claude-abliterated/Dockerfile, whose base ships a packed bash and
    coreutils, reinstalls ``bash coreutils-single`` from the distribution in
    one RUN step, as root and before the kanban user is created, and that
    step fails the build when /usr/bin/bash or /usr/bin/coreutils still
    holds the ``UPX!`` packer marker.
  - Every base image a FROM line names carries its registry host
    (``docker.io/library/python:3.12-bookworm``, not ``python:3.12-bookworm``),
    so podman under ``short-name-mode = "enforcing"`` resolves it with no
    terminal and no alias list, exactly as docker does. A FROM naming an
    earlier build stage's alias, and ``scratch``, name no registry image.

The container tier is operator-only, so nothing here builds an image. The
Dockerfiles are parsed into logical instructions (continuation lines
joined, comments dropped) and checked as text.
"""

from __future__ import annotations

import pathlib
import re
import shlex

import pytest

_REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent.parent.parent
_DOCKERFILES = sorted((_REPO_ROOT / "docker").glob("*/Dockerfile"))
_REQUIREMENTS_TEST = _REPO_ROOT / "requirements-test.txt"
_INSTALL_COMMAND = "python3 -m pip install --no-cache-dir -r requirements-test.txt"
_LANGUAGE_PACK = "requirements-codegraph-languages.txt"
_LANGUAGE_PACK_INSTALL = f"python3 -m pip install --no-cache-dir --only-binary=:all: -r {_LANGUAGE_PACK}"
_PACKED_BASE_DOCKERFILE = _REPO_ROOT / "docker" / "claude-abliterated" / "Dockerfile"
_UNPACKED_FILES = ("/usr/bin/bash", "/usr/bin/coreutils")
_DOCKER_DIR = _REPO_ROOT / "docker"


def _instructions(dockerfile: pathlib.Path) -> list[tuple[str, str]]:
    """(KEYWORD, arguments) per logical instruction, continuations joined."""
    out: list[tuple[str, str]] = []
    pending = ""
    for raw in dockerfile.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not pending and (not line or line.startswith("#")):
            continue
        if pending and line.startswith("#"):
            continue
        if line.endswith("\\"):
            pending += line[:-1] + " "
            continue
        logical = (pending + line).strip()
        pending = ""
        keyword, _, args = logical.partition(" ")
        out.append((keyword.upper(), args.strip()))
    assert not pending, f"{dockerfile} ends inside a continuation line"
    return out


def _unquoted(text: str) -> str:
    """*text* with single- and double-quoted spans removed."""
    return re.sub(r"'[^']*'|\"[^\"]*\"", "", text)


def test_both_flavors_are_present() -> None:
    names = {p.parent.name for p in _DOCKERFILES}
    assert {"debian", "rocky9"} <= names, names


@pytest.mark.parametrize("dockerfile", _DOCKERFILES, ids=lambda p: p.parent.name)
def test_dockerfile_installs_from_the_requirements_files(dockerfile: pathlib.Path) -> None:
    instructions = _instructions(dockerfile)
    workdir = None
    copied_into: dict[str, str] = {}
    install_dir = None
    for keyword, args in instructions:
        if keyword == "WORKDIR":
            workdir = args
        elif keyword == "COPY" and not args.startswith("--from"):
            parts = [p for p in shlex.split(args) if not p.startswith("--")]
            for src in parts[:-1]:
                copied_into[src] = parts[-1] if parts[-1] not in ("./", ".") else (workdir or "")
        elif keyword == "RUN" and _INSTALL_COMMAND in args:
            install_dir = workdir
    for name in ("requirements.txt", "requirements-test.txt"):
        assert name in copied_into, f"{dockerfile} does not COPY {name} from the build context"
        assert (_REPO_ROOT / name).is_file(), f"build context is missing {name}"
    assert install_dir is not None, f"{dockerfile} has no RUN '{_INSTALL_COMMAND}'"
    assert copied_into["requirements.txt"] == copied_into["requirements-test.txt"] == install_dir, (
        f"{dockerfile}: both requirements files must land in the directory the install runs from "
        f"(copied to {copied_into}, install runs in {install_dir!r})"
    )


@pytest.mark.parametrize("dockerfile", _DOCKERFILES, ids=lambda p: p.parent.name)
def test_dockerfile_installs_the_code_graph_language_pack_from_binaries(dockerfile: pathlib.Path) -> None:
    workdir = None
    copied_to = None
    install_dir = None
    for keyword, args in _instructions(dockerfile):
        if keyword == "WORKDIR":
            workdir = args
        elif keyword == "COPY" and not args.startswith("--from"):
            parts = [p for p in shlex.split(args) if not p.startswith("--")]
            if _LANGUAGE_PACK in parts[:-1]:
                copied_to = parts[-1] if parts[-1] not in ("./", ".") else (workdir or "")
        elif keyword == "RUN" and _LANGUAGE_PACK_INSTALL in args:
            install_dir = workdir
    assert (_REPO_ROOT / _LANGUAGE_PACK).is_file(), f"build context is missing {_LANGUAGE_PACK}"
    assert copied_to is not None, f"{dockerfile} does not COPY {_LANGUAGE_PACK} from the build context"
    assert install_dir is not None, f"{dockerfile} has no RUN '{_LANGUAGE_PACK_INSTALL}'"
    assert copied_to == install_dir, f"{dockerfile}: {_LANGUAGE_PACK} is copied to {copied_to!r}, installed from {install_dir!r}"


@pytest.mark.parametrize("dockerfile", _DOCKERFILES, ids=lambda p: p.parent.name)
def test_no_run_line_names_a_pip_package_or_redirects(dockerfile: pathlib.Path) -> None:
    for keyword, args in _instructions(dockerfile):
        if keyword != "RUN":
            continue
        assert ">" not in _unquoted(args), f"{dockerfile}: unquoted '>' in RUN {args!r}"
        if "pip install" in args:
            words = shlex.split(args.split("pip install", 1)[1])
            named = [w for i, w in enumerate(words) if not w.startswith("-") and (i == 0 or words[i - 1] != "-r")]
            assert not named, f"{dockerfile}: RUN pip install names packages directly: {named}"


def _reinstalls_shell_packages(args: str) -> bool:
    """True when a RUN's arguments reinstall bash and coreutils-single with dnf."""
    words = args.split()
    return any(
        words[i] == "dnf" and words[i + 1] == "reinstall" and {"bash", "coreutils-single"} <= set(words[i + 2 :])
        for i in range(len(words) - 1)
    )


def _checks_packer_marker(args: str) -> bool:
    """True when a RUN's arguments grep both unpacked files for the UPX! marker and exit non-zero on a hit."""
    return (
        re.search(r"grep\s+(?:-\w+\s+)*\S?UPX!", args) is not None
        and all(path in args for path in _UNPACKED_FILES)
        and "exit 1" in args
    )


def _assert_reinstalls_and_checks_the_marker(dockerfile: pathlib.Path) -> None:
    """Fail unless *dockerfile* reinstalls bash and coreutils-single, checks UPX!, as root, before the user exists."""
    instructions = _instructions(dockerfile)
    user = None
    step = None
    for index, (keyword, args) in enumerate(instructions):
        if keyword == "USER":
            user = args
        elif keyword == "RUN" and _reinstalls_shell_packages(args):
            step = index
            break
    assert step is not None, f"{dockerfile}: no RUN 'dnf reinstall -y bash coreutils-single'"
    args = instructions[step][1]
    assert _checks_packer_marker(args), (
        f"{dockerfile}: the reinstall step does not fail the build when "
        f"{' or '.join(_UNPACKED_FILES)} still holds the UPX! marker: RUN {args!r}"
    )
    assert user in ("root", "0"), f"{dockerfile}: the reinstall step runs as {user!r}, not root"
    creates_user = [i for i, (k, a) in enumerate(instructions) if k == "RUN" and ("useradd" in a or "usermod" in a)]
    assert creates_user and step < creates_user[0], (
        f"{dockerfile}: the reinstall step must come before the kanban user is created"
    )


def test_packed_base_flavor_reinstalls_bash_and_coreutils_and_checks_the_marker() -> None:
    _assert_reinstalls_and_checks_the_marker(_PACKED_BASE_DOCKERFILE)


@pytest.mark.parametrize(
    "dropped, expected",
    [
        pytest.param("dnf reinstall -y bash coreutils-single", "no RUN 'dnf reinstall", id="reinstall"),
        pytest.param("grep -q 'UPX!'", "UPX! marker", id="marker-check"),
        pytest.param("USER root", "runs as None, not root", id="root"),
    ],
)
def test_packed_base_check_fails_when_a_part_of_the_step_is_removed(
    tmp_path: pathlib.Path, dropped: str, expected: str
) -> None:
    text = _PACKED_BASE_DOCKERFILE.read_text(encoding="utf-8")
    assert dropped in text, f"{_PACKED_BASE_DOCKERFILE} no longer contains {dropped!r}; update this test"
    stripped = tmp_path / "Dockerfile"
    replacement = "LABEL removed=1" if dropped.startswith("USER") else "true"
    stripped.write_text(text.replace(dropped, replacement), encoding="utf-8")
    with pytest.raises(AssertionError, match=expected):
        _assert_reinstalls_and_checks_the_marker(stripped)


def _has_registry_host(image: str) -> bool:
    """True when *image*'s first path part names a registry: it holds a dot or a port, or is localhost."""
    first, slash, _ = image.partition("/")
    return bool(slash) and ("." in first or ":" in first or first == "localhost")


def _unqualified_base_images(docker_dir: pathlib.Path) -> list[str]:
    """``<file>:<line>: FROM <image>`` for each base image in *docker_dir*/*/Dockerfile with no registry host."""
    found: list[str] = []
    for dockerfile in sorted(docker_dir.glob("*/Dockerfile")):
        stages: set[str] = set()
        for number, raw in enumerate(dockerfile.read_text(encoding="utf-8").splitlines(), start=1):
            words = raw.split()
            if not words or words[0].upper() != "FROM":
                continue
            args = [w for w in words[1:] if not w.startswith("--")]
            if not args:
                continue
            image = args[0]
            if image.lower() not in stages and image.lower() != "scratch" and not _has_registry_host(image):
                found.append(f"{dockerfile}:{number}: FROM {image}")
            if len(args) >= 3 and args[1].upper() == "AS":
                stages.add(args[2].lower())
    return found


def test_every_shipped_base_image_names_its_registry_host() -> None:
    assert _DOCKERFILES, f"no Dockerfile under {_DOCKER_DIR}"
    unqualified = _unqualified_base_images(_DOCKER_DIR)
    assert not unqualified, (
        "base images with no registry host (podman cannot resolve a short name without a terminal); "
        "prefix docker.io/ for a Docker Hub user image, docker.io/library/ for an official one:\n"
        + "\n".join(unqualified)
    )


@pytest.mark.parametrize(
    "text, expected",
    [
        pytest.param("FROM node:20-bookworm\n", ["2: FROM node:20-bookworm"], id="official-short-name"),
        pytest.param("FROM t2fn/claude-abliterated:latest-amd64\n", ["2: FROM t2fn/"], id="hub-user-short-name"),
        pytest.param("from --platform=linux/amd64 python:3.12\n", ["2: FROM python:3.12"], id="flag-and-lowercase"),
        pytest.param(
            "FROM docker.io/library/node:20-bookworm AS nodejs\nFROM nodejs\nFROM NodeJS AS again\n", [], id="stage-alias"
        ),
        pytest.param("FROM scratch\n", [], id="scratch"),
        pytest.param("FROM quay.io/rockylinux/rockylinux:9\nFROM localhost:5000/base\nFROM localhost/base\n", [], id="hosts"),
    ],
)
def test_base_image_check_names_the_file_line_and_image(tmp_path: pathlib.Path, text: str, expected: list[str]) -> None:
    dockerfile = tmp_path / "docker" / "flavor" / "Dockerfile"
    dockerfile.parent.mkdir(parents=True)
    dockerfile.write_text("# a scratch flavor\n" + text, encoding="utf-8")
    found = _unqualified_base_images(tmp_path / "docker")
    assert len(found) == len(expected), found
    for line, fragment in zip(found, expected):
        assert line.startswith(f"{dockerfile}:{fragment}"), found


def test_requirements_test_includes_runtime_and_xdist() -> None:
    lines = [l.split("#", 1)[0].strip() for l in _REQUIREMENTS_TEST.read_text(encoding="utf-8").splitlines()]
    lines = [l for l in lines if l]
    assert "-r requirements.txt" in lines
    assert lines.count("pytest-xdist>=3.8") == 1, lines
