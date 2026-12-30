"""Tests of scripts/lint_lib_function_dedupe.py, run over small library folders the test makes."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from scripts import lint_lib_function_dedupe

HELPER = "read_state() {\n    true\n}\n"


def _duplicates(tmp_path: Path, files: dict[str, str]) -> dict[str, list[str]]:
    """Write *files* to a library folder, run the lint and return each reported name with the files it is in."""
    lib = tmp_path / "lib"
    for name, text in files.items():
        path = lib / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    findings = tmp_path / "out/lib_function_dedupe.json"
    assert lint_lib_function_dedupe.main(["--lib-dir", str(lib), "--findings-file", str(findings)]) == 0
    entries = json.loads(findings.read_text(encoding="utf-8"))
    return {entry["function"]: [Path(name).relative_to(lib).as_posix() for name in entry["files"]] for entry in entries}


@pytest.mark.rule("LINT-06")
def test_a_function_two_library_files_define_is_reported_with_both_files(tmp_path):
    files = {
        "a.sh": HELPER + "only_a() { true; }\n",
        "b.sh": "true\n" + HELPER,
        "c.sh": "only_c() { true; }\n",
    }
    assert _duplicates(tmp_path, files) == {"read_state": ["a.sh", "b.sh"]}


@pytest.mark.rule("LINT-06")
def test_a_function_defined_once_and_named_elsewhere_is_not_reported(tmp_path):
    files = {
        "a.sh": HELPER,
        "b.sh": "# read_state() { true; }\nshow_state() {\n    read_state\n}\n",
    }
    assert _duplicates(tmp_path, files) == {}


@pytest.mark.rule("LINT-06")
def test_the_interface_both_providers_implement_is_not_reported(tmp_path):
    assert _duplicates(tmp_path, {"provider_claude.sh": HELPER, "provider_codex.sh": HELPER}) == {}


@pytest.mark.rule("LINT-06")
def test_a_provider_function_a_third_library_defines_is_reported(tmp_path):
    files = {
        "provider_claude.sh": HELPER,
        "provider_codex.sh": HELPER,
        "wake.sh": HELPER,
    }
    assert _duplicates(tmp_path, files) == {"read_state": ["provider_claude.sh", "provider_codex.sh", "wake.sh"]}


@pytest.mark.rule("LINT-06")
@pytest.mark.parametrize("count", [2, 3])
def test_a_function_one_file_defines_twice_is_not_reported(tmp_path, count):
    text = f"if true; then\n:\nfi\n{HELPER * count}"
    assert _duplicates(tmp_path, {"a.sh": text, "b.sh": "true\n"}) == {}


@pytest.mark.rule("LINT-06")
def test_a_function_one_file_defines_twice_and_another_once_names_each_file_once(tmp_path):
    assert _duplicates(tmp_path, {"a.sh": HELPER * 2, "b.sh": HELPER}) == {"read_state": ["a.sh", "b.sh"]}
