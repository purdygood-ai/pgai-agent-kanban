"""Tests of ``scripts/lib/wake_governance_composer.sh``: which governance documents a prompt names, in what order."""

from __future__ import annotations

import pathlib

import pytest

from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import run_bash

_DEFAULT_LIST = ["DIRECTIVES.md", "OVERVIEW.md", "SOP-core.md", "README.md", "roles/CODER.md"]

_COMPOSE = """\
set -euo pipefail
source scripts/lib/read_order.sh
source scripts/lib/wake_governance_composer.sh
LOG_FILE="$ROOT/resolver.log"
log() { printf '%s\\n' "$*" >> "$ROOT/wake.log"; }
declare -a _wd_governance_stack_files=()
_wd_build_governance_line coder CODER "$ROOT" "$README_LINE"
printf '%s\\n' "$_wd_governance_line" "${_wd_governance_stack_files[@]}"
"""


@pytest.fixture
def root(tmp_path: pathlib.Path) -> pathlib.Path:
    """A kanban root with every document of the default list and no manifest."""
    root = tmp_path / "root"
    (root / "roles").mkdir(parents=True)
    (root / "read-order").mkdir()
    for name in [*_DEFAULT_LIST, "EXTRA.md"]:
        (root / name).write_text(f"# {name}\n", encoding="utf-8")
    (root / "wake.log").touch()
    return root


def _compose(root: pathlib.Path, readme_line: str = "") -> tuple[list[str], list[str]]:
    """The documents the sentence names, in its order, and the matching stack-file list."""
    env = build_scrubbed_env(home_dir=root, extra_env={"ROOT": str(root), "README_LINE": readme_line})
    result = run_bash(root, _COMPOSE, base_env=env)
    assert result.returncode == 0, result.stderr
    sentence, *stack_files = result.stdout.splitlines()
    named = [word.rstrip(",") for word in sentence.split() if word.startswith("/")]
    return named, stack_files


def _log(root: pathlib.Path) -> list[str]:
    return (root / "wake.log").read_text(encoding="utf-8").splitlines()


@pytest.mark.rule("DISP-11")
def test_the_prompt_names_the_documents_in_the_order_of_the_role_s_manifest(root):
    order = ["SOP-core.md", "EXTRA.md", "DIRECTIVES.md", "roles/CODER.md"]
    (root / "read-order/coder.txt").write_text("# The order.\n\n" + "\n".join(order) + "\n", encoding="utf-8")
    (root / "read-order/writer.txt").write_text("OVERVIEW.md\n", encoding="utf-8")

    named, stack_files = _compose(root)

    assert named == stack_files == [f"{root}/{name}" for name in order]
    assert _log(root) == []


@pytest.mark.rule("DISP-11")
def test_the_project_s_readme_is_named_after_the_manifest_s_last_document(root):
    (root / "read-order/coder.txt").write_text("OVERVIEW.md\nroles/CODER.md\n", encoding="utf-8")
    readme = f"{root}/projects/demo/README.md"

    named, stack_files = _compose(root, f" and your project README at {readme}")

    assert named == stack_files == [f"{root}/OVERVIEW.md", f"{root}/roles/CODER.md", readme]


@pytest.mark.rule("DISP-11")
@pytest.mark.parametrize(
    "manifest",
    [None, "", "# Only a comment.\n\n", "GONE.md\nroles/GONE.md\n"],
    ids=["missing", "empty", "only comments", "names no existing file"],
)
def test_a_manifest_that_names_nothing_falls_back_to_the_default_list_with_one_log_line(root, manifest):
    if manifest is not None:
        (root / "read-order/coder.txt").write_text(manifest, encoding="utf-8")

    named, stack_files = _compose(root)

    assert named == stack_files == [f"{root}/{name}" for name in _DEFAULT_LIST]
    (line,) = _log(root)
    assert line.startswith("read_order:")
