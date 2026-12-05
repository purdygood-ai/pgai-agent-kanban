"""
test_install_dependency_probes.py
=================================
Behavioral tests for install.sh's optional-dependency probes: the tree-sitter
bindings the code-graph bash extractor imports (``tree_sitter`` and
``tree_sitter_bash``) are probed through the module probe the pyyaml check
uses, and their absence is a warning, never a refusal; the optional language
pack (``tree_sitter_language_pack``) is probed the same way, and its absence
is one informational line.

WHAT IS TESTED
--------------
1. **Absent modules warn and the install continues.** With ``tree_sitter``
   and ``tree_sitter_bash`` (or only one of them) made unimportable, the
   install prints a warning naming exactly the missing module(s), says bash
   code-graph extraction falls back to patterns, prints a pip command that
   carries the requirements.txt pins, and exits with the same status as the
   same install with ``yaml`` made unimportable.

2. **Present modules print an ok line.** With both importable, the install
   prints the ok line and no tree-sitter warning.

3. **The optional language pack is informational only.** With
   ``tree_sitter_language_pack`` unimportable, the install prints exactly one
   line naming requirements-codegraph-languages.txt and exits with the same
   status as the same install with the pack importable, which prints its ok
   line and never names the file. Every line of install.sh that names the
   file is a comment or that one message, so install.sh runs no pip command
   against it, and the file itself declares only the pinned pack under a
   header stating the platform floor and the binary-only install command.

SANDBOX DESIGN
--------------
install.sh runs from this checkout against a throwaway root under pytest's
``tmp_path``: ``HOME``, ``KANBAN_ROOT``, ``PGAI_AGENT_KANBAN_ROOT_PATH`` and
``PGAI_AGENT_KANBAN_TEMP_DIR`` point into the sandbox, the environment is
built from an explicit minimal set (``build_scrubbed_env``) so
``CLAUDE_CONFIG_DIR``, ``PGAI_PROJECT_NAME``, ``PGAI_TASKS_DIR`` and
``PGAI_PROJECT_ROOT`` are absent, and ``--wake-tier none`` keeps the
per-user crontab untouched (a recording ``crontab`` stub is first on PATH
regardless). Nothing is installed or removed on the host: each module's
presence is decided by a shim package on ``PYTHONPATH``, which install.sh
keeps behind its own ``team/`` tree -- an "absent" shim raises ImportError
on import, a "present" shim imports cleanly -- so the verdict does not
depend on what the host Python happens to carry.
"""

from __future__ import annotations

import pathlib
import subprocess

import pytest

from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env

_TEAM_DIR = pathlib.Path(__file__).parent.parent.parent
_REPO_ROOT = _TEAM_DIR.parent
_REAL_INSTALL_SH = _REPO_ROOT / "install.sh"
_REQUIREMENTS = _REPO_ROOT / "requirements.txt"
_LANGUAGE_PACK_FILE_NAME = "requirements-codegraph-languages.txt"
_LANGUAGE_PACK_REQUIREMENTS = _REPO_ROOT / _LANGUAGE_PACK_FILE_NAME
_LANGUAGE_PACK_MODULE = "tree_sitter_language_pack"
_LANGUAGE_PACK_OK_LINE = "tree_sitter_language_pack found"
_LANGUAGE_PACK_INSTALL_COMMAND = f"pip install --only-binary=:all: -r {_LANGUAGE_PACK_FILE_NAME}"

_TIMEOUT = 180
_TREE_SITTER_MODULES = ("tree_sitter", "tree_sitter_bash")
_FALLBACK_PHRASE = "bash code-graph extraction falls back to patterns"
_OK_LINE = "tree_sitter and tree_sitter_bash found"

pytestmark = pytest.mark.skipif(
    not _REAL_INSTALL_SH.exists(),
    reason=f"Real install.sh not found at {_REAL_INSTALL_SH}; skipping.",
)


def _write_shims(shim_dir: pathlib.Path, absent: tuple[str, ...], present: tuple[str, ...]) -> None:
    """Write one shim package per module: *absent* ones raise ImportError, *present* ones import cleanly."""
    for name in absent:
        (shim_dir / name).mkdir(parents=True)
        (shim_dir / name / "__init__.py").write_text(
            f"raise ImportError('{name} made unimportable by a test shim')\n", encoding="utf-8"
        )
    for name in present:
        (shim_dir / name).mkdir(parents=True)
        (shim_dir / name / "__init__.py").write_text("", encoding="utf-8")


def _run_install(base: pathlib.Path, absent: tuple[str, ...], present: tuple[str, ...]) -> subprocess.CompletedProcess:
    """Run a real non-interactive install into a throwaway root under *base* with the given shims."""
    bin_dir = base / "stub_bin"
    bin_dir.mkdir(parents=True)
    stub = bin_dir / "crontab"
    calls_log = base / "crontab_calls.log"
    stub.write_text(f'#!/usr/bin/env bash\nprintf "%s\\n" "$*" >> "{calls_log}"\nexit 0\n', encoding="utf-8")
    stub.chmod(0o755)
    shim_dir = base / "shims"
    shim_dir.mkdir()
    _write_shims(shim_dir, absent, present)
    for name in ("home", "pgai_temp"):
        (base / name).mkdir()
    root = base / "kanban_root"
    env = build_scrubbed_env(
        home_dir=base / "home",
        extra_path_dirs=[bin_dir],
        extra_env={
            "KANBAN_ROOT": str(root),
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(root),
            "PGAI_AGENT_KANBAN_TEMP_DIR": str(base / "pgai_temp"),
            "PYTHONPATH": str(shim_dir),
        },
    )
    return subprocess.run(
        ["bash", str(_REAL_INSTALL_SH), "--force", "--wake-tier", "none", "--stamp-version", "v0.0.0-sandbox-test"],
        capture_output=True,
        text=True,
        timeout=_TIMEOUT,
        env=env,
        cwd=str(_REPO_ROOT),
        stdin=subprocess.DEVNULL,
    )


def _output(result: subprocess.CompletedProcess) -> str:
    return f"{result.stdout}\n{result.stderr}"


def _requirement_pins() -> list[str]:
    """The tree-sitter requirement lines exactly as requirements.txt declares them."""
    lines = _REQUIREMENTS.read_text(encoding="utf-8").splitlines()
    return [line.strip() for line in lines if line.strip().lower().startswith("tree-sitter")]


@pytest.fixture(scope="module")
def missing_yaml_install(tmp_path_factory: pytest.TempPathFactory) -> subprocess.CompletedProcess:
    """The same install with only ``yaml`` unimportable: the exit status a missing dependency yields."""
    return _run_install(tmp_path_factory.mktemp("missing_yaml"), absent=("yaml",), present=_TREE_SITTER_MODULES)


def test_requirements_declare_both_tree_sitter_pins() -> None:
    assert _requirement_pins() == ["tree-sitter>=0.25,<0.27", "tree-sitter-bash>=0.25,<0.26"]


@pytest.mark.parametrize("missing", [_TREE_SITTER_MODULES, ("tree_sitter_bash",)], ids=["both", "grammar-only"])
def test_absent_tree_sitter_modules_warn_and_exit_as_a_missing_pyyaml_does(
    tmp_path: pathlib.Path, missing: tuple[str, ...], missing_yaml_install: subprocess.CompletedProcess
) -> None:
    importable = tuple(name for name in _TREE_SITTER_MODULES if name not in missing)
    result = _run_install(tmp_path, absent=missing, present=("yaml", *importable))
    output = _output(result)

    warnings = [line for line in output.splitlines() if _FALLBACK_PHRASE in line]
    assert len(warnings) == 1, f"expected one fallback warning naming {missing}:\n{output}"
    named = {word for word in warnings[0].replace(",", " ").split() if word.startswith("tree_sitter")}
    assert named == set(missing), f"the warning must name exactly the missing module(s) {missing}:\n{warnings[0]}"
    pip_lines = [line for line in output.splitlines() if "pip install" in line and "tree-sitter" in line]
    assert pip_lines, f"no pip command for the tree-sitter wheels:\n{output}"
    for pin in _requirement_pins():
        assert (
            f"'{pin}'" in pip_lines[0]
        ), f"the pip command must carry the requirements.txt pin {pin!r}:\n{pip_lines[0]}"
    assert _OK_LINE not in output, output

    assert result.returncode == missing_yaml_install.returncode == 0, (
        f"a missing tree-sitter module must not change the exit status (got {result.returncode}, "
        f"missing-pyyaml install exits {missing_yaml_install.returncode}):\n{output}"
    )


def test_present_tree_sitter_modules_print_an_ok_line_and_no_warning(tmp_path: pathlib.Path) -> None:
    result = _run_install(tmp_path, absent=(), present=("yaml", *_TREE_SITTER_MODULES))
    output = _output(result)

    assert result.returncode == 0, f"install.sh failed:\n{output}"
    assert _OK_LINE in output, f"no ok line for the tree-sitter modules:\n{output}"
    assert _FALLBACK_PHRASE not in output, output


@pytest.fixture(scope="module")
def language_pack_present_install(tmp_path_factory: pytest.TempPathFactory) -> subprocess.CompletedProcess:
    """An install with every probed module importable, the language pack included."""
    return _run_install(
        tmp_path_factory.mktemp("language_pack_present"),
        absent=(),
        present=("yaml", *_TREE_SITTER_MODULES, _LANGUAGE_PACK_MODULE),
    )


def _lines_naming_language_pack_file(output: str) -> list[str]:
    return [line for line in output.splitlines() if _LANGUAGE_PACK_FILE_NAME in line]


def test_absent_language_pack_prints_one_line_and_keeps_the_exit_status(
    tmp_path: pathlib.Path, language_pack_present_install: subprocess.CompletedProcess
) -> None:
    result = _run_install(tmp_path, absent=(_LANGUAGE_PACK_MODULE,), present=("yaml", *_TREE_SITTER_MODULES))
    output = _output(result)

    named = _lines_naming_language_pack_file(output)
    assert len(named) == 1, f"expected exactly one line naming {_LANGUAGE_PACK_FILE_NAME}:\n{output}"
    assert "pip install" not in named[0], f"the informational line must not be an install command:\n{named[0]}"
    assert _LANGUAGE_PACK_OK_LINE not in output, output
    assert result.returncode == language_pack_present_install.returncode == 0, (
        f"a missing language pack must not change the exit status (got {result.returncode}, "
        f"with the pack importable {language_pack_present_install.returncode}):\n{output}"
    )


def test_present_language_pack_prints_an_ok_line_and_never_names_the_file(
    language_pack_present_install: subprocess.CompletedProcess,
) -> None:
    output = _output(language_pack_present_install)

    assert language_pack_present_install.returncode == 0, f"install.sh failed:\n{output}"
    ok_lines = [line for line in output.splitlines() if _LANGUAGE_PACK_OK_LINE in line]
    assert len(ok_lines) <= 1, f"at most one ok line for the language pack:\n{output}"
    assert ok_lines, f"no ok line for the language pack:\n{output}"
    assert _lines_naming_language_pack_file(output) == [], output


def test_install_sh_names_the_language_pack_file_only_in_comments_and_the_message() -> None:
    lines = _REAL_INSTALL_SH.read_text(encoding="utf-8").splitlines()
    naming = [line.strip() for line in lines if _LANGUAGE_PACK_FILE_NAME in line]
    code = [line for line in naming if not line.startswith("#")]

    assert naming, f"install.sh never names {_LANGUAGE_PACK_FILE_NAME}"
    assert len(code) == 1 and code[0].startswith("info "), (
        f"every non-comment line naming {_LANGUAGE_PACK_FILE_NAME} must be the one informational message:\n"
        + "\n".join(code)
    )
    assert "pip" not in code[0], f"install.sh must not install {_LANGUAGE_PACK_FILE_NAME}:\n{code[0]}"


def test_language_pack_requirements_file_declares_only_the_pinned_pack() -> None:
    text = _LANGUAGE_PACK_REQUIREMENTS.read_text(encoding="utf-8")
    lines = [line.strip() for line in text.splitlines()]
    requirements = [line for line in lines if line and not line.startswith("#")]
    header = " ".join(line.lstrip("#").strip() for line in lines if line.startswith("#"))

    assert requirements == ["tree-sitter-language-pack>=1.25,<2"], requirements
    assert _LANGUAGE_PACK_INSTALL_COMMAND in header, f"the header must carry {_LANGUAGE_PACK_INSTALL_COMMAND!r}"
    for floor in ("glibc 2.34", "macOS 15", "Windows", "musl"):
        assert floor in header, f"the header must state the platform floor ({floor!r} missing):\n{text}"
