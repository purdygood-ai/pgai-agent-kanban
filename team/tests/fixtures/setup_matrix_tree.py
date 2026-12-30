"""
setup_matrix_tree.py
====================
A scratch copy of this checkout with one seeded defect, for tests that run
``team/scripts/harness/setup-matrix-check.sh`` (directly, or through the
kanban's own deep-verify hook) against a tree that must fail.

``copy_tree_with_unquoted_cron_root(dest)`` copies the checkout (without
``.git`` and bytecode caches) to *dest* and rewrites one job line of the
copy's ``team/scripts/cron-suggested.template.txt`` so its script path names
the kanban root unquoted. install.sh writes that template line for line to
``<root>/scripts/cron-suggested.txt``, so the seeded line keeps its line
number there, and the setup matrix's ``space-in-root`` cell fails on it as
``cron-job-line:scripts/cron-suggested.txt:<line number>``.

``copy_tree_with_install_tty_read(dest)`` copies the checkout the same way and
adds one line to the copy's ``install.sh`` that reads from ``/dev/tty`` with
no guard. Run with no controlling terminal, bash names ``/dev/tty`` in the
install log, so the setup matrix's ``no-terminal`` cell fails at its install.

``copy_tree_with_unguarded_verb(dest, script)`` copies the checkout the same
way and makes the copy's operator verb ``script`` (relative to ``team/``) exit
0 before it does anything, so under the ``old-python`` cell's 3.9 python3 it
refuses nothing and that cell fails naming the verb.

``copy_tree_with_printed_contracts(dest, seeds)`` copies the checkout the
same way and makes each seeded operator verb script print the error contracts
it is given, in order, to stderr and exit 1 before it does anything: a verb
printing ``python_version_guard.too_old`` followed by another key, or the
refusal twice, fails the ``old-python`` cell naming that verb.

``copy_tree_with_disagreeing_setting(dest)`` copies the checkout the same way
and appends to the copy's ``kanban.cfg_example`` a section whose one key line,
``seeded:key = 1``, the bash reader reads as key ``seeded:key`` and the Python
parsed reader as key ``seeded`` (``:`` is also its delimiter). The
``commented-settings`` cell fails naming that key.

``copy_tree_with_doubled_image_build(dest)`` copies the checkout the same way
and makes the copy's image step (``team/scripts/lib/container_image_ensure.sh``)
run its ``container-build.sh`` call twice, so ``container-up.sh --build``
makes two build calls and the ``container-commands`` cell fails as
``engine-calls:container-up.sh``.

``scratch_repository_of_checkout(dest, with_public_tag=...)`` copies the
checkout the same way into a new git repository at *dest* whose one commit is
that copy. With ``with_public_tag=True`` the repository also holds the tag
the checkout holds for the last public version (the last line of
``release-notes/PUBLISHED``), pointing at the same commit, whose objects it
reads from the checkout's object store (``objects/info/alternates``); with
``False`` it holds no tag, so the setup matrix's ``upgrade-from-public`` cell
fails naming the missing tag. ``last_public_version()`` and
``checkout_version()`` read the two versions that cell compares.

The checkout's own files are never edited, and its repository is only read.
"""

from __future__ import annotations

import dataclasses
import os
import pathlib
import re
import shlex
import shutil
import subprocess

_REPO_ROOT = pathlib.Path(__file__).resolve().parents[3]
_TEMPLATE = pathlib.Path("team") / "scripts" / "cron-suggested.template.txt"
_HARNESS = pathlib.Path("team") / "scripts" / "harness" / "setup-matrix-check.sh"
_INSTALL = pathlib.Path("install.sh")
_KANBAN_CFG_EXAMPLE = pathlib.Path("kanban.cfg_example")
_IMAGE_ENSURE = pathlib.Path("team") / "scripts" / "lib" / "container_image_ensure.sh"
_BUILD_CALL_LINE = '    bash "${builder}" "${build_args[@]}" || rc=$?\n'
_PUBLISHED = pathlib.Path("release-notes") / "PUBLISHED"
_VERSION = pathlib.Path("VERSION")

# The section and key line appended to kanban.cfg_example by
# copy_tree_with_disagreeing_setting, and the probe name the cell fails as.
SEEDED_SETTING_SECTION = "setup_matrix_seed"
SEEDED_SETTING_KEY = "seeded:key"
SEEDED_SETTING_PROBE = f"setting:kanban.cfg:[{SEEDED_SETTING_SECTION}]{SEEDED_SETTING_KEY}"

# The line added to install.sh after its strict-mode line: a read from the
# terminal device that, with no terminal, leaves bash's own error naming it.
_TTY_READ_LINE = ": </dev/tty || true  # seeded: reads the terminal with no guard\n"

# A job line whose command starts with the quoted root: five schedule fields,
# then "__KANBAN_ROOT__/<script path>".
_QUOTED_JOB_RE = re.compile(r'^(?P<when>(?:\S+\s+){5})"(?P<script>__KANBAN_ROOT__/[^"\s]+)"(?P<rest>.*)$')


@dataclasses.dataclass(frozen=True)
class SeededTree:
    """A checkout copy with one unquoted-root job line in its cron template."""

    root: pathlib.Path
    harness: pathlib.Path
    line_number: int
    line: str

    @property
    def fail_probe(self) -> str:
        """The probe name the space-in-root cell fails as on this tree."""
        return f"cron-job-line:scripts/cron-suggested.txt:{self.line_number}"


def copy_tree_with_unquoted_cron_root(dest: pathlib.Path) -> SeededTree:
    """Copy the checkout to *dest* and unquote the root in one cron job line.

    The first job line of the template whose script path is quoted is the one
    changed: ``"__KANBAN_ROOT__/scripts/x.sh" ...`` becomes
    ``__KANBAN_ROOT__/scripts/x.sh ...``.
    """
    _copy_checkout(dest)
    template = dest / _TEMPLATE
    lines = template.read_text(encoding="utf-8").splitlines(keepends=True)
    for index, line in enumerate(lines):
        match = _QUOTED_JOB_RE.match(line.rstrip("\n"))
        if match:
            seeded = f"{match['when']}{match['script']}{match['rest']}"
            lines[index] = seeded + "\n"
            template.write_text("".join(lines), encoding="utf-8")
            return SeededTree(root=dest, harness=dest / _HARNESS, line_number=index + 1, line=seeded)
    raise AssertionError(f"{template} holds no job line with a quoted __KANBAN_ROOT__ script path to unquote")


def copy_tree_with_install_tty_read(dest: pathlib.Path) -> pathlib.Path:
    """Copy the checkout to *dest* with an unguarded ``/dev/tty`` read in its install.sh.

    The read goes right after install.sh's ``set -euo pipefail`` line. Returns
    the copy's setup-matrix harness.
    """
    _copy_checkout(dest)
    install = dest / _INSTALL
    lines = install.read_text(encoding="utf-8").splitlines(keepends=True)
    for index, line in enumerate(lines):
        if line.startswith("set -euo pipefail"):
            lines.insert(index + 1, _TTY_READ_LINE)
            install.write_text("".join(lines), encoding="utf-8")
            return dest / _HARNESS
    raise AssertionError(f"{install} holds no 'set -euo pipefail' line to add the terminal read after")


def copy_tree_with_unguarded_verb(dest: pathlib.Path, script: str) -> pathlib.Path:
    """Copy the checkout to *dest* with *script* (relative to ``team/``) exiting 0 first.

    An ``exit 0`` line goes right after the script's ``#!`` line. Returns the
    copy's setup-matrix harness.
    """
    _copy_checkout(dest)
    path = dest / "team" / script
    lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
    if not lines or not lines[0].startswith("#!"):
        raise AssertionError(f"{path} does not start with a #! line to add the early exit after")
    lines.insert(1, "exit 0  # seeded: runs nothing, so it refuses nothing\n")
    path.write_text("".join(lines), encoding="utf-8")
    return dest / _HARNESS


def copy_tree_with_printed_contracts(dest: pathlib.Path, seeds: dict[str, tuple[str, ...]]) -> pathlib.Path:
    """Copy the checkout to *dest* with each seeded script printing error contracts and exiting 1 first.

    *seeds* maps a script path (relative to ``team/``) to the error keys it
    prints, each as a three-line ``error:`` / ``message:`` / ``remedy:``
    block on stderr, on a line right after the script's ``#!`` line. Returns
    the copy's setup-matrix harness.
    """
    _copy_checkout(dest)
    for script, keys in seeds.items():
        path = dest / "team" / script
        lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
        if not lines or not lines[0].startswith("#!"):
            raise AssertionError(f"{path} does not start with a #! line to add the printed contracts after")
        words = " ".join(shlex.quote(key) for key in keys)
        lines.insert(
            1,
            f"printf 'error:   %s\\nmessage: seeded\\nremedy:  seeded\\n' {words} >&2; exit 1"
            "  # seeded: prints these error contracts and stops\n",
        )
        path.write_text("".join(lines), encoding="utf-8")
    return dest / _HARNESS


def copy_tree_with_disagreeing_setting(dest: pathlib.Path) -> pathlib.Path:
    """Copy the checkout to *dest* with one key the bash and Python readers read apart.

    Appends ``[setup_matrix_seed]`` with the line ``seeded:key = 1`` to the
    copy's ``kanban.cfg_example``. Returns the copy's setup-matrix harness.
    """
    _copy_checkout(dest)
    example = dest / _KANBAN_CFG_EXAMPLE
    text = example.read_text(encoding="utf-8")
    example.write_text(
        f"{text.rstrip(chr(10))}\n\n[{SEEDED_SETTING_SECTION}]\n{SEEDED_SETTING_KEY} = 1\n", encoding="utf-8"
    )
    return dest / _HARNESS


def copy_tree_with_doubled_image_build(dest: pathlib.Path) -> pathlib.Path:
    """Copy the checkout to *dest* with the image step's build call made twice.

    The ``container-build.sh`` line of the copy's ``container_image_ensure.sh``
    is repeated. Returns the copy's setup-matrix harness.
    """
    _copy_checkout(dest)
    path = dest / _IMAGE_ENSURE
    text = path.read_text(encoding="utf-8")
    if text.count(_BUILD_CALL_LINE) != 1:
        raise AssertionError(f"{path} does not hold exactly one build call line {_BUILD_CALL_LINE.strip()!r}")
    path.write_text(text.replace(_BUILD_CALL_LINE, _BUILD_CALL_LINE * 2), encoding="utf-8")
    return dest / _HARNESS


def _copy_checkout(dest: pathlib.Path) -> None:
    """Copy the checkout to *dest*, without ``.git`` and bytecode caches."""
    shutil.copytree(
        _REPO_ROOT,
        dest,
        symlinks=True,
        ignore=shutil.ignore_patterns(".git", "__pycache__", ".pytest_cache", ".mypy_cache"),
    )


@dataclasses.dataclass(frozen=True)
class ScratchRepository:
    """A git repository holding a copy of the checkout, and the tag it holds for the last public version."""

    root: pathlib.Path
    harness: pathlib.Path
    public_version: str
    public_tag: str | None


def last_public_version() -> str:
    """The last non-blank line of the checkout's ``release-notes/PUBLISHED``."""
    lines = [line.strip() for line in (_REPO_ROOT / _PUBLISHED).read_text(encoding="utf-8").splitlines()]
    versions = [line for line in lines if line and not line.startswith("#")]
    if not versions:
        raise AssertionError(f"{_REPO_ROOT / _PUBLISHED} names no version")
    return versions[-1]


def checkout_version() -> str:
    """The checkout's ``VERSION`` file, whitespace removed."""
    return "".join((_REPO_ROOT / _VERSION).read_text(encoding="utf-8").split())


def scratch_repository_of_checkout(dest: pathlib.Path, *, with_public_tag: bool) -> ScratchRepository:
    """Copy the checkout to *dest* and make the copy a git repository of one commit.

    With *with_public_tag* the repository also holds the checkout's tag for
    the last public version (the bare ``vX.Y.Z`` when the checkout has it,
    else the first ``*_vX.Y.Z``) as a tag on the same commit, its objects read
    through ``objects/info/alternates`` from the checkout's object store.
    """
    public = last_public_version()
    _copy_checkout(dest)
    _git(dest, "init", "-q", "-b", "main")
    tag = None
    if with_public_tag:
        common = pathlib.Path(_git(_REPO_ROOT, "rev-parse", "--git-common-dir"))
        objects = (common if common.is_absolute() else _REPO_ROOT / common).resolve() / "objects"
        (dest / ".git" / "objects" / "info" / "alternates").write_text(f"{objects}\n", encoding="utf-8")
        tag = _checkout_tag_for(public)
        _git(dest, "update-ref", f"refs/tags/{tag}", _git(_REPO_ROOT, "rev-parse", f"refs/tags/{tag}^{{commit}}"))
    _git(dest, "add", "-A")
    _git(dest, "commit", "-q", "-m", "scratch copy of the checkout")
    return ScratchRepository(root=dest, harness=dest / _HARNESS, public_version=public, public_tag=tag)


def _checkout_tag_for(version: str) -> str:
    """The tag the checkout holds for *version*: the bare tag, else the first ``*_<version>``."""
    if _git(_REPO_ROOT, "tag", "--list", version):
        return version
    prefixed = _git(_REPO_ROOT, "for-each-ref", "--format=%(refname:strip=2)", f"refs/tags/*_{version}").splitlines()
    if not prefixed:
        raise AssertionError(f"the checkout {_REPO_ROOT} holds no tag {version} or *_{version}")
    return prefixed[0]


def _git(repo: pathlib.Path, *args: str) -> str:
    """One git command in *repo* with no user or system configuration and a fixed identity."""
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env.update(
        GIT_CONFIG_GLOBAL=os.devnull,
        GIT_CONFIG_NOSYSTEM="1",
        GIT_AUTHOR_NAME="Setup Matrix Test",
        GIT_AUTHOR_EMAIL="setup-matrix-test@pgai.local",
        GIT_COMMITTER_NAME="Setup Matrix Test",
        GIT_COMMITTER_EMAIL="setup-matrix-test@pgai.local",
    )
    result = subprocess.run(
        ["git", "-C", str(repo), *args], capture_output=True, text=True, env=env, check=False, timeout=300
    )
    if result.returncode != 0:
        raise AssertionError(f"git {' '.join(args)} in {repo} exited {result.returncode}: {result.stderr.strip()}")
    return result.stdout.strip()
