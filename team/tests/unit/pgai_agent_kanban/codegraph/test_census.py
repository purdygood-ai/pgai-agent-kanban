"""Tests of pgai_agent_kanban/codegraph/census.py: which of the three states a checkout's graph gets, and why."""

from __future__ import annotations

import pathlib
import subprocess

import pytest

from pgai_agent_kanban.codegraph.census import Rule, project_state, resolve_doc_links, take_census
from pgai_agent_kanban.codegraph.model import FileRecord, GraphState, StateVerdict

UNAVAILABLE, PARTIAL, AVAILABLE = GraphState.UNAVAILABLE, GraphState.PARTIAL, GraphState.AVAILABLE


def source_files(language: str, count: int, *, code_lines: int = 10, read: bool = True) -> list[FileRecord]:
    """*count* source files of *language*, each with *code_lines* code lines, that an extractor read or did not."""
    return [
        FileRecord(
            f"{language}/{number}.src", language, "", 2 * code_lines, code_lines, False, language if read else None
        )
        for number in range(count)
    ]


def state_of(tmp_path: pathlib.Path, settings: str, files: list[FileRecord]) -> StateVerdict:
    """The state of a checkout holding *files*, in a project whose ``[codegraph]`` section holds *settings*."""
    project_root = tmp_path / "projects" / "demo"
    project_root.mkdir(parents=True)
    (project_root / "project.cfg").write_text(f"[codegraph]\n{settings}\n", encoding="utf-8")
    return project_state(take_census(files, commit=""), tmp_path, project_root)


READ = source_files("python", 4)
FOUR_OF_FIVE = READ + source_files("ruby", 1, code_lines=1, read=False)
THREE_OF_FOUR = source_files("python", 3) + source_files("ruby", 1, code_lines=1, read=False)
MAIN_UNREAD = READ + source_files("ruby", 1, code_lines=100, read=False)


@pytest.mark.rule("CG-02")
@pytest.mark.parametrize(
    ("settings", "files", "state"),
    [
        pytest.param("enabled = sometimes", READ, UNAVAILABLE, id="invalid enabled"),
        pytest.param("min_coverage_pct = 101", READ, UNAVAILABLE, id="invalid minimum"),
        pytest.param("enabled = false", READ, UNAVAILABLE, id="disabled"),
        pytest.param("min_coverage_pct = 0", MAIN_UNREAD, UNAVAILABLE, id="main language unread"),
        pytest.param("", THREE_OF_FOUR, UNAVAILABLE, id="below the default minimum of 80"),
        pytest.param("", FOUR_OF_FIVE, PARTIAL, id="at the default minimum with a file unread"),
        pytest.param("min_coverage_pct = 100", FOUR_OF_FIVE, UNAVAILABLE, id="a minimum of 100 with a file unread"),
        pytest.param("", READ, AVAILABLE, id="every file read"),
        pytest.param("", [], AVAILABLE, id="no source file"),
    ],
)
def test_the_first_matching_rule_decides_the_state(
    tmp_path: pathlib.Path, settings: str, files: list[FileRecord], state: GraphState
) -> None:
    assert state_of(tmp_path, settings, files).state is state


@pytest.mark.rule("CG-02")
@pytest.mark.parametrize(
    ("settings", "files", "rule"),
    [
        pytest.param(
            "enabled = false\nmin_coverage_pct = lots", MAIN_UNREAD, Rule.CONFIG_INVALID, id="invalid before disabled"
        ),
        pytest.param("enabled = false", MAIN_UNREAD, Rule.DISABLED, id="disabled before the main language"),
        pytest.param(
            "min_coverage_pct = 100", MAIN_UNREAD, Rule.MAIN_LANGUAGE_UNCOVERED, id="main language before the minimum"
        ),
        pytest.param("", THREE_OF_FOUR, Rule.COVERAGE_BELOW_FLOOR, id="the minimum before an unread file"),
    ],
)
def test_an_earlier_rule_wins_over_a_later_one_that_also_holds(
    tmp_path: pathlib.Path, settings: str, files: list[FileRecord], rule: Rule
) -> None:
    verdict = state_of(tmp_path, settings, files)

    assert (verdict.state, verdict.rule) == (UNAVAILABLE, rule)


@pytest.mark.rule("CG-02")
def test_the_main_language_is_the_one_with_the_most_code_lines_not_the_most_files(tmp_path: pathlib.Path) -> None:
    files = source_files("python", 1, code_lines=100) + source_files("ruby", 3, code_lines=5, read=False)

    assert state_of(tmp_path, "min_coverage_pct = 25", files).state is PARTIAL


def write_codegraph_settings(cfg: pathlib.Path, settings: str) -> pathlib.Path:
    """Write *settings* as the ``[codegraph]`` section of *cfg*, creating its folder; return *cfg*."""
    cfg.parent.mkdir(parents=True, exist_ok=True)
    cfg.write_text(f"[codegraph]\n{settings}\n", encoding="utf-8")
    return cfg


@pytest.mark.rule("CG-14")
@pytest.mark.parametrize(
    ("settings", "doc_links"),
    [("doc_links = true", True), ("doc_links = false", False), ("", True), ("doc_links =", True)],
    ids=["true", "false", "absent", "blank"],
)
def test_doc_links_true_false_absent_or_blank_is_read_without_a_warning(
    tmp_path: pathlib.Path, settings: str, doc_links: bool
) -> None:
    project_root = tmp_path / "projects" / "demo"
    write_codegraph_settings(project_root / "project.cfg", settings)

    links = resolve_doc_links(tmp_path, project_root)

    assert (links.doc_links, links.warnings) == (doc_links, ())


@pytest.mark.rule("CG-14")
@pytest.mark.parametrize("tier", ["kanban.cfg", "project.cfg"])
@pytest.mark.parametrize("value", ["on", "yes", "True", "FALSE"])
def test_a_doc_links_value_other_than_true_or_false_is_refused_and_the_default_is_used(
    tmp_path: pathlib.Path, tier: str, value: str
) -> None:
    project_root = tmp_path / "projects" / "demo"
    project_root.mkdir(parents=True)
    cfg = write_codegraph_settings((tmp_path if tier == "kanban.cfg" else project_root) / tier, f"doc_links = {value}")

    links = resolve_doc_links(tmp_path, project_root)

    assert links.doc_links is True
    [warning] = links.warnings
    assert "codegraph_config.invalid_doc_links" in warning
    assert repr(value) in warning and str(cfg) in warning
    subprocess.run(["bash", "-c", warning.split("Remedy:", 1)[1].strip()], check=True)
    assert resolve_doc_links(tmp_path, project_root).warnings == ()
