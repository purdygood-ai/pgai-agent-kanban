"""
test_codegraph_census.py
========================
Unit tests for pgai_agent_kanban.codegraph.census — the coverage census, the
graph state rules and the [codegraph] settings:

  - The census counts, per source language, covered and uncovered files and
    their sizes, lists the main language (most code lines) first, names how
    each language was read (ast, tree-sitter, patterns) and the bash mode,
    and counts test files, test lines and test functions. A language with
    uncovered files carries the reason it is given (language pack not
    installed); any other entry carries none.
  - The state rules, in order: an invalid setting, enabled = false, the main
    language uncovered, and coverage below min_coverage_pct each make the
    graph unavailable with a reason and a rule name; some uncovered files make
    it partial; full coverage makes it available. auto and true behave alike.
    A language's own reason follows it in the main-language and partial
    reasons; a language with none keeps the wording it had.
  - The settings resolve project.cfg > kanban.cfg > default; values are read
    liberally (case, a fraction, a trailing %); a bad value is refused naming
    the key, the value and the file, a lower tier never papers over it, and
    the refusal's remedy, run as printed, restores the default in the
    [codegraph] section alone.
  - The line budgets (map_budget_lines, pack_budget_lines,
    doc_list_budget_lines) resolve project.cfg > kanban.cfg > 200 / 150 / 60;
    0 is kept; a value that is not a whole number is the default with
    exactly one warning line naming the key and the file, the graph state is
    unaffected, and the warning's remedy, run as printed, writes the default.
  - The doc-link settings (doc_links, doc_paths, doc_exclude) resolve
    project.cfg > kanban.cfg > true / *.md / CHANGELOG.md, release-notes/*;
    doc_links ignores case; an invalid value (a word other than true or
    false, a blank entry, an unclosed '[') is the default with exactly one
    warning line naming the key and the file, the graph state is unaffected,
    and the warning's remedy, run as printed, writes the default.
  - Test data: a file under a test/tests directory whose language no file
    outside a test directory has is left out of every figure and counted on
    its own, so it neither adds a language nor changes the state; a language
    the project has outside its test directories keeps every file it has.
    The rule is census.without_test_data, the one function query uses too.
  - The fixture repositories: the mixed one is partial, the one whose main
    language is uncovered is unavailable, documentation and data files are
    never counted.

Every kanban root is a throwaway directory under tmp_path; nothing here
builds a graph (the builder's own tests cover what a build writes).
"""

from __future__ import annotations

import pathlib
import shutil
import subprocess

import pytest

from pgai_agent_kanban.codegraph import builder, census
from pgai_agent_kanban.codegraph.census import (
    CodegraphBudgets,
    CodegraphConfigError,
    CodegraphSettings,
    DocLinkSettings,
    Enabled,
    Rule,
)
from pgai_agent_kanban.codegraph.extractors.base import ExtractorRegistry
from pgai_agent_kanban.codegraph.extractors.bash_patterns import BashPatternExtractor
from pgai_agent_kanban.codegraph.extractors.python_ast import PythonAstExtractor
from pgai_agent_kanban.codegraph.model import FileRecord, GraphState, LanguageCoverage, LanguageSize, TestSize
from tests.fixtures.binary_guard import require_binary

_FIXTURES = pathlib.Path(__file__).resolve().parents[1] / "fixtures" / "codegraph"
_PROJECT = "sample"


def _record(path: str, language: str, extractor: str | None, lines: int = 10, code_lines: int = 8) -> FileRecord:
    return FileRecord(path, language, "0" * 64, lines, code_lines, path.startswith("tests/"), extractor)


def _census(*records: FileRecord) -> census.Census:
    return census.take_census(records, commit="abc123", bash_mode="tree-sitter")


@pytest.fixture(autouse=True)
def _git_stops_at_tmp(monkeypatch, tmp_path):
    """Keep git from finding a repository above tmp_path, so a fixture copy is walked, not listed by git."""
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))


@pytest.fixture
def kanban(tmp_path) -> pathlib.Path:
    root = tmp_path / "kanban"
    (root / "projects" / _PROJECT).mkdir(parents=True)
    return root


def _project_root(kanban: pathlib.Path) -> pathlib.Path:
    return kanban / "projects" / _PROJECT


def _write_cfg(path: pathlib.Path, text: str) -> pathlib.Path:
    path.write_text(text, encoding="utf-8")
    return path


def _fixture(tmp_path: pathlib.Path, name: str) -> pathlib.Path:
    root = tmp_path / name
    shutil.copytree(_FIXTURES / name, root)
    return root


# -- the census ----------------------------------------------------------------


def test_the_census_counts_covered_and_uncovered_files_and_sizes_per_language():
    result = _census(
        _record("app/main.py", "python", "python_ast", 30, 20),
        _record("app/util.py", "python", "python_ast", 12, 9),
        _record("tests/test_main.py", "python", "python_ast", 8, 6),
        _record("bin/run.sh", "bash", "bash_treesitter", 6, 4),
        _record("tools/check.rb", "ruby", None, 5, 3),
    )
    assert result.commit == "abc123"
    assert result.bash_mode == "tree-sitter"
    assert result.coverage == (
        LanguageCoverage("python", 3, 0, "ast"),
        LanguageCoverage("bash", 1, 0, "tree-sitter"),
        LanguageCoverage("ruby", 0, 1, ""),
    )
    assert result.sizes == (
        LanguageSize("python", 3, 50, 35),
        LanguageSize("bash", 1, 6, 4),
        LanguageSize("ruby", 1, 5, 3),
    )
    assert result.tests == TestSize(files=1, lines=8, functions=0)
    assert result.main_language() == "python"


def test_the_census_carries_the_test_function_count_it_is_given():
    result = census.take_census([_record("tests/test_a.py", "python", "python_ast")], commit="", test_functions=4)
    assert result.tests == TestSize(files=1, lines=10, functions=4)


def test_a_language_with_uncovered_files_carries_the_reason_it_is_given():
    reasons = {"c": "language pack not installed", "python": "never shown"}
    result = census.take_census(
        [
            _record("src/a.c", "c", None),
            _record("src/a.h", "c", None),
            _record("a.py", "python", "python_ast"),
            _record("b.rb", "ruby", None),
        ],
        commit="",
        uncovered_reasons=reasons,
    )
    assert result.coverage_for("c") == LanguageCoverage("c", 0, 2, "", "language pack not installed")
    assert result.coverage_for("python").reason == ""
    assert result.coverage_for("ruby").reason == ""


def test_a_language_read_in_two_modes_names_both():
    result = _census(_record("a.sh", "bash", "patterns"), _record("b.sh", "bash", "bash_treesitter"))
    assert result.coverage_for("bash").extractor == "patterns+tree-sitter"


@pytest.mark.parametrize(
    ("extractor", "mode"),
    [
        ("python_ast", "ast"),
        ("bash_treesitter", "tree-sitter"),
        ("generic_treesitter", "tree-sitter"),
        ("patterns", "patterns"),
        ("lua_x", "lua_x"),
        (None, ""),
    ],
)
def test_extraction_mode_names_how_an_extractor_reads(extractor, mode):
    assert census.extraction_mode(extractor) == mode


def test_the_registry_bash_mode_is_patterns_without_a_parser_backed_extractor():
    assert census.registry_bash_mode(ExtractorRegistry([PythonAstExtractor(), BashPatternExtractor()])) == "patterns"
    assert census.registry_bash_mode(ExtractorRegistry([PythonAstExtractor()])) == ""


def test_the_registry_bash_mode_is_tree_sitter_when_its_extractor_registers():
    pytest.importorskip("tree_sitter")
    pytest.importorskip("tree_sitter_bash")
    from pgai_agent_kanban.codegraph.extractors.bash_treesitter import BashTreeSitterExtractor

    registry = ExtractorRegistry([BashPatternExtractor(), BashTreeSitterExtractor()])
    assert census.registry_bash_mode(registry) == "tree-sitter"


# -- test data -----------------------------------------------------------------

def test_a_sample_under_a_test_directory_in_a_language_the_project_has_nowhere_else_is_left_out():
    result = _census(
        _record("src/app.py", "python", "python_ast", 30, 20),
        _record("tests/test_app.py", "python", "python_ast", 8, 6),
        _record("tests/fixtures/sample/Main.java", "java", None, 5, 4),
    )
    assert [entry.language for entry in result.coverage] == ["python"]
    assert [entry.language for entry in result.sizes] == ["python"]
    assert result.tests == TestSize(files=1, lines=8, functions=0)
    assert result.test_data_files == 1
    assert (result.covered_files, result.total_files) == (2, 2)
    assert census.decide_state(result, CodegraphSettings()).state is GraphState.AVAILABLE


def test_a_language_with_a_file_outside_every_test_directory_counts_its_test_directory_files_too():
    records = [_record(f"src/m{index}.py", "python", "python_ast") for index in range(9)]
    records += [_record("tools/Build.java", "java", None), _record("Tests/fixtures/Main.java", "java", None)]
    result = _census(*records)
    assert result.coverage_for("java") == LanguageCoverage("java", 0, 2, "")
    assert result.test_data_files == 0
    verdict = census.decide_state(result, CodegraphSettings())
    assert (verdict.state, verdict.rule) == (GraphState.PARTIAL, Rule.LANGUAGES_UNCOVERED)


def test_nothing_is_test_data_when_no_source_file_sits_outside_a_test_directory():
    result = _census(_record("tests/test_a.py", "python", "python_ast"), _record("test/run.rb", "ruby", None))
    assert [entry.language for entry in result.coverage] == ["python", "ruby"]
    assert result.test_data_files == 0


def test_a_file_named_as_a_test_outside_a_test_directory_is_never_test_data():
    result = _census(_record("src/app.py", "python", "python_ast"), _record("src/test_tool.rb", "ruby", None))
    assert result.coverage_for("ruby") == LanguageCoverage("ruby", 0, 1, "")
    assert result.test_data_files == 0


def test_the_test_data_rule_is_one_function_the_census_and_the_query_side_share():
    from pgai_agent_kanban.codegraph import query

    records = [
        _record("src/app.py", "python", "python_ast"),
        _record("tests/fixtures/sample.rb", "ruby", None),
        _record("tests/fixtures/app.js", "javascript", None),
        _record("tools/Build.java", "java", None),
    ]
    kept, left_out = census.without_test_data(records)
    assert ([record.path for record in kept], left_out) == (["src/app.py", "tools/Build.java"], 2)
    assert _census(*records).test_data_files == left_out
    assert query.without_test_data is census.without_test_data


def test_the_test_data_count_survives_the_census_record_and_an_older_record_reads_zero():
    result = _census(_record("src/app.py", "python", "python_ast"), _record("tests/data/x.go", "go", None))
    assert census.Census.from_dict(result.to_dict()) == result
    older = result.to_dict()
    del older["test_data_files"]
    assert census.Census.from_dict(older).test_data_files == 0


# -- the state rules -----------------------------------------------------------

_COVERED = (_record("a.py", "python", "python_ast", 40, 30), _record("b.sh", "bash", "patterns", 10, 8))
# Python stays the main language; ruby's one file is 1 of 5 (80% coverage).
_ONE_UNCOVERED = (
    *_COVERED,
    _record("c.py", "python", "python_ast"),
    _record("d.py", "python", "python_ast"),
    _record("e.rb", "ruby", None, 4, 2),
)
# Go has the most code lines and is not read; coverage stays 80%.
_MAIN_UNCOVERED = (
    _record("main.go", "go", None, 90, 80),
    *(_record(f"s{n}.py", "python", "python_ast", 5, 4) for n in range(4)),
)


@pytest.mark.parametrize(
    ("records", "settings", "state", "rule", "reason_part"),
    [
        (
            _COVERED,
            CodegraphSettings(),
            "available",
            Rule.ALL_COVERED,
            "every source language is indexed: python, bash",
        ),
        ((), CodegraphSettings(), "available", Rule.ALL_COVERED, "no source files"),
        (_ONE_UNCOVERED, CodegraphSettings(), "partial", Rule.LANGUAGES_UNCOVERED, "not indexed: ruby (1 file)"),
        (
            _COVERED,
            CodegraphSettings(enabled=Enabled.FALSE, enabled_source="/k/project.cfg"),
            "unavailable",
            Rule.DISABLED,
            "enabled = false in /k/project.cfg",
        ),
        (_MAIN_UNCOVERED, CodegraphSettings(), "unavailable", Rule.MAIN_LANGUAGE_UNCOVERED, "main language, go"),
        (
            _ONE_UNCOVERED,
            CodegraphSettings(min_coverage_pct=90.0, min_coverage_source="/k/kanban.cfg"),
            "unavailable",
            Rule.COVERAGE_BELOW_FLOOR,
            "coverage 80% (4 of 5 source files indexed) is below [codegraph] min_coverage_pct = 90 (/k/kanban.cfg)",
        ),
    ],
    ids=["all-covered", "no-source", "some-uncovered", "disabled", "main-uncovered", "below-floor"],
)
def test_each_state_rule_decides_the_state_and_names_itself(records, settings, state, rule, reason_part):
    verdict = census.decide_state(_census(*records), settings)
    assert (verdict.state, verdict.rule) == (GraphState(state), rule)
    assert reason_part in verdict.reason


_PACK_ABSENT = {"c": "language pack not installed"}


@pytest.mark.parametrize(
    ("records", "state", "rule", "reason_part"),
    [
        (
            (_record("src/main.c", "c", None, 90, 80), *_COVERED),
            "unavailable",
            Rule.MAIN_LANGUAGE_UNCOVERED,
            "the main language, c (80 of 118 code lines), is not indexed: no extractor reads c files "
            "(language pack not installed)",
        ),
        (
            (
                *_ONE_UNCOVERED,
                _record("x.c", "c", None, 2, 1),
                *(_record(f"p{n}.py", "python", "python_ast") for n in range(4)),
            ),
            "partial",
            Rule.LANGUAGES_UNCOVERED,
            "not indexed: ruby (1 file), c (1 file, language pack not installed); indexed: python, bash",
        ),
    ],
    ids=["main-uncovered", "some-uncovered"],
)
def test_a_language_reason_follows_the_language_in_the_state_reason(records, state, rule, reason_part):
    taken = census.take_census(records, commit="", uncovered_reasons=_PACK_ABSENT)
    verdict = census.decide_state(taken, CodegraphSettings())
    assert (verdict.state, verdict.rule) == (GraphState(state), rule)
    assert reason_part in verdict.reason


def test_coverage_equal_to_the_floor_is_not_below_it():
    verdict = census.decide_state(_census(*_ONE_UNCOVERED), CodegraphSettings(min_coverage_pct=80.0))
    assert verdict.state is GraphState.PARTIAL


def test_disabled_wins_over_every_other_rule():
    settings = CodegraphSettings(enabled=Enabled.FALSE, enabled_source="/k/project.cfg", min_coverage_pct=100.0)
    assert census.decide_state(_census(*_MAIN_UNCOVERED), settings).rule == Rule.DISABLED


def test_the_main_language_rule_applies_before_the_coverage_floor():
    verdict = census.decide_state(_census(*_MAIN_UNCOVERED), CodegraphSettings(min_coverage_pct=100.0))
    assert verdict.rule == Rule.MAIN_LANGUAGE_UNCOVERED


@pytest.mark.parametrize("enabled", [Enabled.AUTO, Enabled.TRUE])
def test_auto_and_true_apply_the_same_rules(enabled):
    for records in (_COVERED, _ONE_UNCOVERED, _MAIN_UNCOVERED):
        assert census.decide_state(_census(*records), CodegraphSettings(enabled=enabled)) == census.decide_state(
            _census(*records), CodegraphSettings()
        )


# -- settings ------------------------------------------------------------------


def test_absent_keys_take_their_defaults(kanban):
    settings = census.resolve_settings(kanban, _project_root(kanban))
    assert settings == CodegraphSettings(Enabled.AUTO, 80.0, "", "")


def test_project_cfg_wins_over_kanban_cfg_which_wins_over_the_default(kanban):
    kanban_cfg = _write_cfg(kanban / "kanban.cfg", "[codegraph]\nenabled = false\nmin_coverage_pct = 70\n")
    project_cfg = _write_cfg(_project_root(kanban) / "project.cfg", "[codegraph]\nenabled = true\n")
    settings = census.resolve_settings(kanban, _project_root(kanban))
    assert (settings.enabled, settings.enabled_source) == (Enabled.TRUE, str(project_cfg))
    assert (settings.min_coverage_pct, settings.min_coverage_source) == (70.0, str(kanban_cfg))

    project_cfg.write_text("[codegraph]\nenabled =\n", encoding="utf-8")
    assert census.resolve_settings(kanban, _project_root(kanban)).enabled is Enabled.FALSE


@pytest.mark.parametrize(
    ("enabled", "pct", "expected"),
    [
        ("FALSE", "75.5", (Enabled.FALSE, 75.5)),
        (" Auto ", "60%", (Enabled.AUTO, 60.0)),
        ("true", "0", (Enabled.TRUE, 0.0)),
        ("auto", "100", (Enabled.AUTO, 100.0)),
    ],
)
def test_values_are_read_liberally(kanban, enabled, pct, expected):
    _write_cfg(kanban / "kanban.cfg", f"[codegraph]\nenabled = {enabled}\nmin_coverage_pct = {pct}\n")
    settings = census.resolve_settings(kanban, _project_root(kanban))
    assert (settings.enabled, settings.min_coverage_pct) == expected


@pytest.mark.parametrize(
    ("key", "value", "error"),
    [
        ("enabled", "yes", "codegraph_config.invalid_enabled"),
        ("enabled", "off", "codegraph_config.invalid_enabled"),
        ("min_coverage_pct", "eighty", "codegraph_config.invalid_min_coverage_pct"),
        ("min_coverage_pct", "-5", "codegraph_config.invalid_min_coverage_pct"),
        ("min_coverage_pct", "120", "codegraph_config.invalid_min_coverage_pct"),
    ],
)
def test_a_bad_value_is_refused_naming_the_key_value_and_file(kanban, key, value, error):
    project_cfg = _write_cfg(_project_root(kanban) / "project.cfg", f"[codegraph]\n{key} = {value}\n")
    _write_cfg(kanban / "kanban.cfg", "[codegraph]\nenabled = auto\nmin_coverage_pct = 80\n")
    with pytest.raises(CodegraphConfigError) as caught:
        census.resolve_settings(kanban, _project_root(kanban))
    exc = caught.value
    assert exc.error == error
    assert f"[codegraph] {key} = '{value}' in {project_cfg}" in exc.message
    assert exc.file == str(project_cfg)
    assert str(exc).splitlines()[0].split() == ["error:", error]


def test_a_bad_value_makes_the_project_state_unavailable_with_the_refusal_as_reason(kanban):
    _write_cfg(_project_root(kanban) / "project.cfg", "[codegraph]\nenabled = maybe\n")
    verdict = census.project_state(_census(*_COVERED), kanban, _project_root(kanban))
    assert (verdict.state, verdict.rule) == (GraphState.UNAVAILABLE, Rule.CONFIG_INVALID)
    assert "enabled = 'maybe'" in verdict.reason
    assert "Remedy: sed -i" in verdict.reason


def test_the_refusal_remedy_runs_as_printed_and_edits_the_codegraph_section_alone(kanban):
    require_binary("sed", label="codegraph-config-remedy")
    text = "[other]\nenabled = keep\n\n[codegraph]\nenabled = yes\nmin_coverage_pct = lots\n\n[later]\nenabled = keep\n"
    project_cfg = _write_cfg(_project_root(kanban) / "project.cfg", text)
    for _attempt in range(2):
        with pytest.raises(CodegraphConfigError) as caught:
            census.resolve_settings(kanban, _project_root(kanban))
        subprocess.run(["bash", "-c", caught.value.remedy], check=True, capture_output=True, cwd=kanban)
    assert census.resolve_settings(kanban, _project_root(kanban)) == CodegraphSettings(
        Enabled.AUTO, 80.0, str(project_cfg), str(project_cfg)
    )
    edited = project_cfg.read_text(encoding="utf-8")
    assert edited.count("enabled = keep") == 2, edited


# -- line budgets --------------------------------------------------------------


def test_absent_budgets_take_their_defaults_with_no_warning(kanban):
    assert census.resolve_budgets(kanban, _project_root(kanban)) == CodegraphBudgets(200, 150, "", "", ())
    assert census.resolve_budgets(kanban, None) == CodegraphBudgets()


def test_a_project_cfg_budget_outranks_kanban_cfg_and_zero_is_kept(kanban):
    kanban_cfg = _write_cfg(kanban / "kanban.cfg", "[codegraph]\nmap_budget_lines = 120\npack_budget_lines = 90\n")
    project_cfg = _write_cfg(_project_root(kanban) / "project.cfg", "[codegraph]\nmap_budget_lines = 0\n")
    budgets = census.resolve_budgets(kanban, _project_root(kanban))
    assert budgets == CodegraphBudgets(0, 90, str(project_cfg), str(kanban_cfg), ())
    assert census.resolve_budgets(kanban, None) == CodegraphBudgets(120, 90, str(kanban_cfg), str(kanban_cfg), ())


def test_the_doc_list_budget_is_60_by_default_and_resolves_project_cfg_then_kanban_cfg(kanban):
    budgets = census.resolve_budgets(kanban, _project_root(kanban))
    assert (budgets.doc_list_budget_lines, budgets.doc_list_source, budgets.warnings) == (60, "", ())
    kanban_cfg = _write_cfg(kanban / "kanban.cfg", "[codegraph]\ndoc_list_budget_lines = 40\n")
    budgets = census.resolve_budgets(kanban, _project_root(kanban))
    assert (budgets.doc_list_budget_lines, budgets.doc_list_source) == (40, str(kanban_cfg))
    project_cfg = _write_cfg(_project_root(kanban) / "project.cfg", "[codegraph]\ndoc_list_budget_lines = 0\n")
    budgets = census.resolve_budgets(kanban, _project_root(kanban))
    assert (budgets.doc_list_budget_lines, budgets.doc_list_source, budgets.warnings) == (0, str(project_cfg), ())
    # The other two budgets are untouched by the doc-list key.
    assert (budgets.map_budget_lines, budgets.pack_budget_lines) == (200, 150)


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("map_budget_lines", "1.5"),
        ("map_budget_lines", "-1"),
        ("pack_budget_lines", "lots"),
        ("pack_budget_lines", "150 lines"),
        ("doc_list_budget_lines", "abc"),
        ("doc_list_budget_lines", "-1"),
    ],
)
def test_a_budget_that_is_not_a_whole_number_is_the_default_with_one_warning(kanban, key, value):
    _write_cfg(
        kanban / "kanban.cfg",
        "[codegraph]\nmap_budget_lines = 120\npack_budget_lines = 90\ndoc_list_budget_lines = 30\n",
    )
    project_cfg = _write_cfg(_project_root(kanban) / "project.cfg", f"[codegraph]\n{key} = {value}\n")
    budgets = census.resolve_budgets(kanban, _project_root(kanban))
    resolved = {
        "map_budget_lines": budgets.map_budget_lines,
        "pack_budget_lines": budgets.pack_budget_lines,
        "doc_list_budget_lines": budgets.doc_list_budget_lines,
    }
    assert resolved[key] == {"map_budget_lines": 200, "pack_budget_lines": 150, "doc_list_budget_lines": 60}[key]
    assert len(budgets.warnings) == 1, budgets.warnings
    (warning,) = budgets.warnings
    assert "\n" not in warning
    assert warning.startswith(f"WARNING: codegraph_config.invalid_{key}: ")
    assert f"[codegraph] {key} = '{value}' in {project_cfg}" in warning
    # The budget is a size, not a gate: the graph's state is untouched.
    census.resolve_settings(kanban, _project_root(kanban))
    assert census.project_state(_census(*_COVERED), kanban, _project_root(kanban)).state is GraphState.AVAILABLE


def test_a_budget_warning_remedy_runs_as_printed_and_edits_the_codegraph_section_alone(kanban):
    require_binary("sed", label="codegraph-budget-remedy")
    text = (
        "[other]\nmap_budget_lines = keep\n\n[codegraph]\nmap_budget_lines = big\n\n[later]\nmap_budget_lines = keep\n"
    )
    project_cfg = _write_cfg(_project_root(kanban) / "project.cfg", text)
    (warning,) = census.resolve_budgets(kanban, _project_root(kanban)).warnings
    remedy = warning.split(". Remedy: ", 1)[1]
    subprocess.run(["bash", "-c", remedy], check=True, capture_output=True, cwd=kanban)
    assert census.resolve_budgets(kanban, _project_root(kanban)) == CodegraphBudgets(200, 150, str(project_cfg), "", ())
    assert project_cfg.read_text(encoding="utf-8").count("map_budget_lines = keep") == 2


# -- doc-link settings ---------------------------------------------------------


def test_absent_doc_link_keys_take_their_defaults_with_no_warning(kanban):
    expected = DocLinkSettings(True, ("*.md",), ("CHANGELOG.md", "release-notes/*"), "", "", "", ())
    assert census.resolve_doc_links(kanban, _project_root(kanban)) == expected
    assert census.resolve_doc_links(kanban, None) == DocLinkSettings() == expected


def test_a_project_cfg_doc_link_value_outranks_kanban_cfg_which_outranks_the_default(kanban):
    kanban_cfg = _write_cfg(
        kanban / "kanban.cfg", "[codegraph]\ndoc_links = false\ndoc_paths = docs/*.md, *.rst\ndoc_exclude = a.md\n"
    )
    project_cfg = _write_cfg(
        _project_root(kanban) / "project.cfg", "[codegraph]\ndoc_links = true\ndoc_exclude = b/*\n"
    )
    assert census.resolve_doc_links(kanban, _project_root(kanban)) == DocLinkSettings(
        True, ("docs/*.md", "*.rst"), ("b/*",), str(project_cfg), str(kanban_cfg), str(project_cfg), ()
    )
    assert census.resolve_doc_links(kanban, None) == DocLinkSettings(
        False, ("docs/*.md", "*.rst"), ("a.md",), str(kanban_cfg), str(kanban_cfg), str(kanban_cfg), ()
    )


@pytest.mark.parametrize(
    ("value", "expected"), [("false", False), ("FALSE", False), (" False ", False), ("True", True)]
)
def test_doc_links_reads_true_and_false_with_case_ignored(kanban, value, expected):
    _write_cfg(kanban / "kanban.cfg", f"[codegraph]\ndoc_links = {value}\n")
    settings = census.resolve_doc_links(kanban, _project_root(kanban))
    assert (settings.doc_links, settings.warnings) == (expected, ())


@pytest.mark.parametrize(
    ("key", "value", "detail"),
    [
        ("doc_links", "yes", ""),
        ("doc_links", "off", ""),
        ("doc_paths", "docs/[ab.md", "('docs/[ab.md' has an unclosed '[')"),
        ("doc_paths", "*.md, [!]x", "('[!]x' has an unclosed '[')"),
        ("doc_paths", ",", "(an entry is blank)"),
        ("doc_exclude", "CHANGELOG.md, , x.md", "(an entry is blank)"),
        ("doc_exclude", "notes/[", "('notes/[' has an unclosed '[')"),
    ],
)
def test_an_invalid_doc_link_value_is_the_default_with_one_warning(kanban, key, value, detail):
    _write_cfg(kanban / "kanban.cfg", "[codegraph]\ndoc_links = false\ndoc_paths = a.md\ndoc_exclude = b.md\n")
    project_cfg = _write_cfg(_project_root(kanban) / "project.cfg", f"[codegraph]\n{key} = {value}\n")
    settings = census.resolve_doc_links(kanban, _project_root(kanban))
    defaults = DocLinkSettings()
    assert getattr(settings, key) == getattr(defaults, key)
    assert getattr(settings, f"{key}_source") == ""
    assert len(settings.warnings) == 1, settings.warnings
    (warning,) = settings.warnings
    assert "\n" not in warning
    assert warning.startswith(f"WARNING: codegraph_config.invalid_{key}: ")
    assert f"[codegraph] {key} = '{value}' in {project_cfg} is not " in warning
    assert detail in warning
    # A doc-link setting never changes the graph's state.
    assert census.project_state(_census(*_COVERED), kanban, _project_root(kanban)).state is GraphState.AVAILABLE


@pytest.mark.parametrize("value", ["CHANGELOG.md,release-notes/*", "  CHANGELOG.md ,\trelease-notes/*  "])
def test_pattern_entries_are_trimmed_so_blanks_around_commas_are_optional(kanban, value):
    _write_cfg(kanban / "kanban.cfg", f"[codegraph]\ndoc_exclude = {value}\n")
    settings = census.resolve_doc_links(kanban, None)
    assert (settings.doc_exclude, settings.warnings) == (("CHANGELOG.md", "release-notes/*"), ())


@pytest.mark.parametrize("pattern", ["[]]x.md", "[!]]x.md", "docs/[a-z]*.md", "a]b.md", "[[]x"])
def test_a_closed_bracket_class_is_a_valid_pattern(kanban, pattern):
    _write_cfg(kanban / "kanban.cfg", f"[codegraph]\ndoc_paths = {pattern}\n")
    settings = census.resolve_doc_links(kanban, None)
    assert (settings.doc_paths, settings.warnings) == ((pattern,), ())


def test_every_invalid_doc_link_key_warns_once_each(kanban):
    _write_cfg(kanban / "kanban.cfg", "[codegraph]\ndoc_links = maybe\ndoc_paths = [\ndoc_exclude = ,\n")
    settings = census.resolve_doc_links(kanban, None)
    assert settings == DocLinkSettings(warnings=settings.warnings)
    assert [warning.split(":")[1].strip() for warning in settings.warnings] == [
        "codegraph_config.invalid_doc_links",
        "codegraph_config.invalid_doc_paths",
        "codegraph_config.invalid_doc_exclude",
    ]


@pytest.mark.parametrize(
    ("key", "value", "written"),
    [
        ("doc_links", "maybe", "doc_links = true"),
        ("doc_paths", "[x", "doc_paths = *.md"),
        ("doc_exclude", "a.md,", "doc_exclude = CHANGELOG.md, release-notes/*"),
    ],
)
def test_a_doc_link_warning_remedy_runs_as_printed_and_edits_the_codegraph_section_alone(kanban, key, value, written):
    require_binary("sed", label="codegraph-doc-links-remedy")
    text = f"[other]\n{key} = keep\n\n[codegraph]\n{key} = {value}\n\n[later]\n{key} = keep\n"
    project_cfg = _write_cfg(_project_root(kanban) / "project.cfg", text)
    (warning,) = census.resolve_doc_links(kanban, _project_root(kanban)).warnings
    remedy = warning.split(". Remedy: ", 1)[1]
    subprocess.run(["bash", "-c", remedy], check=True, capture_output=True, cwd=kanban)
    settings = census.resolve_doc_links(kanban, _project_root(kanban))
    assert settings.warnings == ()
    assert getattr(settings, f"{key}_source") == str(project_cfg)
    edited = project_cfg.read_text(encoding="utf-8")
    assert f"\n{written}\n" in edited and edited.count(f"{key} = keep") == 2, edited


# -- the fixture repositories --------------------------------------------------


def test_the_mixed_fixture_is_partial_and_counts_no_documentation_or_data_file(tmp_path, kanban):
    root = _fixture(tmp_path, "mixed")
    assessment = builder.assess(_PROJECT, root, kanban_root=kanban)
    assert assessment.verdict.state is GraphState.PARTIAL
    assert assessment.verdict.rule == Rule.LANGUAGES_UNCOVERED
    assert [entry.language for entry in assessment.census.coverage] == ["python", "bash", "ruby"]
    assert assessment.census.coverage_for("ruby") == LanguageCoverage("ruby", 0, 1, "")
    assert assessment.census.total_files == 7
    assert sorted(path.suffix for path in root.rglob("*") if path.is_file()) == sorted(
        [".md", ".json", ".yaml", ".py", ".py", ".py", ".py", ".sh", ".sh", ".rb"]
    )


def test_the_main_language_uncovered_fixture_is_unavailable_naming_its_main_language(tmp_path, kanban):
    root = _fixture(tmp_path, "main_uncovered")
    assessment = builder.assess(_PROJECT, root, kanban_root=kanban)
    assert assessment.census.main_language() == "haskell"
    assert assessment.census.coverage_pct == 80.0
    assert assessment.verdict.state is GraphState.UNAVAILABLE
    assert assessment.verdict.rule == Rule.MAIN_LANGUAGE_UNCOVERED
    assert "the main language, haskell" in assessment.verdict.reason
