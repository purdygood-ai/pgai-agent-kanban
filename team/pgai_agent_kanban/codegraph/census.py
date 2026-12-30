"""
census.py — what a checkout's code graph covers, and whether the graph may be offered.

The census
----------
:func:`take_census` counts, per source language, the files an extractor read
(covered) and the files none could (uncovered), plus each language's size
(files, lines, code lines) and the test figures (test files, their lines, and
the ``test`` nodes the extractors produced). It reads the builder's file
records, so it costs no second pass over the checkout.

A *source language* is a programming language the extractor registry
recognises by extension or shebang (:data:`~.extractors.base.EXTENSION_LANGUAGES`,
:data:`~.extractors.base.INTERPRETER_LANGUAGES`). Documentation, markup and data
files (Markdown, JSON, YAML, INI/cfg, text, HTML) are not source and are not
counted. Each language is named by the registry's own word for it:
``python``, ``bash``, ``go``, ``ruby``, ``javascript``, and so on.

Each language's coverage entry names how its covered files were read
(:func:`extraction_mode`): ``ast`` for Python, ``tree-sitter`` or ``patterns``
for bash, ``tree-sitter`` for every language the generic tree-sitter extractor
reads, otherwise the extractor's own name. The census also carries the
bash extraction mode on its own (``Census.bash_mode``), read from the
registry, so it is known even for a root with no bash file.

A language whose uncovered files have a known cause carries it as the entry's
``reason``: the builder passes :func:`~.extractors.base.skipped_language_reasons`,
so with the language pack absent each language a shipped query covers reads
``language pack not installed``, and adds the reason an extractor gave for a
file it could not read at all (``go grammar could not be loaded: ...``). A
language with no shipped query has no reason.

Languages are listed main language first: most code lines, then most files,
then by name. The *main language* is the one listed first.

Test data
---------
A file under a ``test``/``tests`` directory (the directory rule the tests
figures use, :func:`~.model.in_test_directory`) whose language no file
outside every test directory has is *test data*: a sample a test reads, not
project code. Test data is left out of every figure (coverage, sizes and the
tests figures), so it never makes a language of the project and never
changes the state; ``Census.test_data_files`` counts what was left out. When
no source file sits outside a test directory, nothing is test data. The
files stay in the graph's file records, so a query about one of them still
answers as for any file the graph does or does not read. The rule is one
function, :func:`without_test_data`, which the query side applies too: a
test-data file the graph does not read never makes an answer incomplete.

The state
---------
:func:`decide_state` applies these rules in order; the first that holds wins:

``config_invalid``           a ``[codegraph]`` value is not one the key accepts: ``unavailable``.
``disabled``                 ``enabled = false``: ``unavailable``.
``main_language_uncovered``  no file of the main language was read: ``unavailable``; the reason
                             adds the language's own reason in parentheses when it has one.
``coverage_below_floor``     covered source files are below ``min_coverage_pct`` percent of
                             all source files: ``unavailable``.
``languages_uncovered``      some source file is uncovered: ``partial``; each language's count
                             is followed by its reason when it has one.
``all_covered``              every source file was read (or there is none): ``available``.

The rule's name is the verdict's ``rule``; its ``reason`` says the same in
words, with the figures that decided it. ``enabled = auto`` and
``enabled = true`` apply the same rules.

Configuration
-------------
Eight optional keys, each resolved project.cfg, then kanban.cfg, then the
default (the first non-blank value wins; see
:func:`pgai_agent_kanban.lib.project_cfg.resolve_tiered_cfg_value`)::

    [codegraph]
    enabled = auto            # auto | true | false; case is ignored
    min_coverage_pct = 80     # a number from 0 to 100; a trailing % is accepted
    map_budget_lines = 200    # a non-negative whole number; 0 turns the dispatched repo map off
    pack_budget_lines = 150   # a non-negative whole number; 0 turns the dispatched context pack off
    doc_list_budget_lines = 60   # a non-negative whole number; 0 turns the dispatched doc list off
    doc_links = true          # true | false, exactly; false skips the doc pass
    doc_paths = *.md          # comma-separated shell-style patterns naming the doc files
    doc_exclude = CHANGELOG.md, release-notes/*   # patterns removing doc files doc_paths named

:func:`resolve_settings` reads the first two. An invalid value is refused at
the tier that supplied it, never papered over from a lower tier: it raises
:class:`CodegraphConfigError`, and :func:`project_state` turns that into an
``unavailable`` verdict whose reason carries the refusal's message and remedy.
The graph is then not offered for that project; nothing else stops.

:func:`resolve_budgets` reads the three line budgets. A budget is a size, not a
gate: a value that is not a whole number resolves to the built-in default
with one warning line naming the key and the file
(:attr:`CodegraphBudgets.warnings`, for the caller to print on stderr), and
the graph's state is unaffected.

:func:`resolve_doc_links` reads the three doc-link keys the same way: a
value the key does not accept resolves to that key's default with one
warning line naming the key and the file (:attr:`DocLinkSettings.warnings`),
and the graph's state is unaffected. ``doc_paths`` and ``doc_exclude`` are
split on commas and each entry trimmed; an entry that is blank or holds a
``[`` with no closing ``]`` makes the whole value invalid. Patterns are
matched against the root-relative path with ``*`` matching across ``/``
(:func:`fnmatch.fnmatchcase`); this module parses and validates them only.

Public API
----------
``SECTION``, ``KEY_ENABLED``, ``KEY_MIN_COVERAGE_PCT``, ``ENABLED_DEFAULT``, ``MIN_COVERAGE_PCT_DEFAULT``
``KEY_MAP_BUDGET_LINES``, ``KEY_PACK_BUDGET_LINES``, ``KEY_DOC_LIST_BUDGET_LINES``, ``MAP_BUDGET_LINES_DEFAULT``,
``PACK_BUDGET_LINES_DEFAULT``, ``DOC_LIST_BUDGET_LINES_DEFAULT``
``KEY_DOC_LINKS``, ``KEY_DOC_PATHS``, ``KEY_DOC_EXCLUDE``, ``DOC_LINKS_DEFAULT``, ``DOC_PATHS_DEFAULT``,
``DOC_EXCLUDE_DEFAULT``
``Enabled``                                the three ``enabled`` values.
``Rule``                                   the rule names :func:`decide_state` records.
``CodegraphSettings``                      the two resolved values and where each came from.
``CodegraphBudgets``                       the three line budgets, where each came from, and any warnings.
``DocLinkSettings``                        the three doc-link values, where each came from, and any warnings.
``CodegraphConfigError``                   an invalid value, carrying ``error``, ``message``, ``remedy``, ``file``.
``resolve_settings(kanban_root, project_root) -> CodegraphSettings``
``resolve_budgets(kanban_root, project_root) -> CodegraphBudgets``
``resolve_doc_links(kanban_root, project_root) -> DocLinkSettings``
``take_census(records, *, commit, bash_mode="", test_functions=0, uncovered_reasons=None) -> Census``
``decide_state(census, settings) -> StateVerdict``
``project_state(census, kanban_root, project_root) -> StateVerdict``
``extraction_mode(extractor) -> str``      how an extractor reads its language.
``registry_bash_mode(registry) -> str``    ``tree-sitter``, ``patterns`` or ``""``.
``without_test_data(records) -> tuple[list[FileRecord], int]``  *records* less the test data, and its count.
"""

from __future__ import annotations

import dataclasses
import enum
import os
import re
import shlex
from collections.abc import Callable, Iterable, Mapping

from pgai_agent_kanban.codegraph.extractors.base import ExtractorRegistry
from pgai_agent_kanban.codegraph.model import (
    Census,
    FileRecord,
    GraphState,
    LanguageCoverage,
    LanguageSize,
    StateVerdict,
    TestSize,
    in_test_directory,
)
from pgai_agent_kanban.lib import project_cfg
from pgai_agent_kanban.lib.error_contract import format_error_contract

__all__ = [
    "DOC_EXCLUDE_DEFAULT",
    "DOC_LINKS_DEFAULT",
    "DOC_LIST_BUDGET_LINES_DEFAULT",
    "DOC_PATHS_DEFAULT",
    "ENABLED_DEFAULT",
    "KEY_DOC_EXCLUDE",
    "KEY_DOC_LINKS",
    "KEY_DOC_LIST_BUDGET_LINES",
    "KEY_DOC_PATHS",
    "KEY_ENABLED",
    "KEY_MAP_BUDGET_LINES",
    "KEY_MIN_COVERAGE_PCT",
    "KEY_PACK_BUDGET_LINES",
    "MAP_BUDGET_LINES_DEFAULT",
    "MIN_COVERAGE_PCT_DEFAULT",
    "PACK_BUDGET_LINES_DEFAULT",
    "SECTION",
    "CodegraphBudgets",
    "CodegraphConfigError",
    "CodegraphSettings",
    "DocLinkSettings",
    "Enabled",
    "Rule",
    "decide_state",
    "extraction_mode",
    "project_state",
    "registry_bash_mode",
    "resolve_budgets",
    "resolve_doc_links",
    "resolve_settings",
    "take_census",
    "without_test_data",
]

#: The config section every key lives in, in project.cfg and kanban.cfg alike.
SECTION = "codegraph"
KEY_ENABLED = "enabled"
KEY_MIN_COVERAGE_PCT = "min_coverage_pct"
KEY_MAP_BUDGET_LINES = "map_budget_lines"
KEY_PACK_BUDGET_LINES = "pack_budget_lines"
KEY_DOC_LIST_BUDGET_LINES = "doc_list_budget_lines"
KEY_DOC_LINKS = "doc_links"
KEY_DOC_PATHS = "doc_paths"
KEY_DOC_EXCLUDE = "doc_exclude"
#: Built-in defaults, the values kanban.cfg_example ships.
ENABLED_DEFAULT = "auto"
MIN_COVERAGE_PCT_DEFAULT = 80.0
MAP_BUDGET_LINES_DEFAULT = 200
PACK_BUDGET_LINES_DEFAULT = 150
DOC_LIST_BUDGET_LINES_DEFAULT = 60
DOC_LINKS_DEFAULT = True
DOC_PATHS_DEFAULT: tuple[str, ...] = ("*.md",)
DOC_EXCLUDE_DEFAULT: tuple[str, ...] = ("CHANGELOG.md", "release-notes/*")


class Enabled(enum.StrEnum):
    """``[codegraph] enabled``: ``auto`` and ``true`` apply the state rules; ``false`` turns the graph off."""

    AUTO = "auto"
    TRUE = "true"
    FALSE = "false"


class Rule(enum.StrEnum):
    """The rule that decided a state; see the module docstring for the order they apply in."""

    CONFIG_INVALID = "config_invalid"
    DISABLED = "disabled"
    MAIN_LANGUAGE_UNCOVERED = "main_language_uncovered"
    COVERAGE_BELOW_FLOOR = "coverage_below_floor"
    LANGUAGES_UNCOVERED = "languages_uncovered"
    ALL_COVERED = "all_covered"


# How an extractor reads its language, by the extractor's name; any other name is its own mode.
_EXTRACTION_MODES = {
    "python_ast": "ast",
    "bash_treesitter": "tree-sitter",
    "generic_treesitter": "tree-sitter",
    "patterns": "patterns",
}
_BASH_PROBE_PATH = "probe.sh"

# Liberal reading: surrounding blanks, an optional fraction and an optional trailing percent sign.
_PCT_RE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*%?\s*$")
_PCT_MAX = 100.0
# A line budget: a non-negative whole number, surrounding blanks allowed.
_WHOLE_NUMBER_RE = re.compile(r"^\s*(\d+)\s*$")


# -- configuration -------------------------------------------------------------


@dataclasses.dataclass(frozen=True)
class CodegraphSettings:
    """The ``[codegraph]`` values in force for one project.

    ``enabled_source`` and ``min_coverage_source`` name the file each value
    came from, or are empty when it is the built-in default.
    """

    enabled: Enabled = Enabled.AUTO
    min_coverage_pct: float = MIN_COVERAGE_PCT_DEFAULT
    enabled_source: str = ""
    min_coverage_source: str = ""


@dataclasses.dataclass(frozen=True)
class CodegraphBudgets:
    """The ``[codegraph]`` line budgets in force for one project.

    ``map_budget_lines`` caps the repo map, ``pack_budget_lines`` the
    context pack and ``doc_list_budget_lines`` the doc list; 0 switches that
    dispatched answer off. ``map_source``, ``pack_source`` and
    ``doc_list_source`` name the file each value came from, or are empty when
    it is the built-in default. ``warnings`` holds one line per value that was
    not a whole number and so was replaced by the default; the caller prints
    each on stderr. The doc-list fields follow ``warnings`` so the first five
    fields keep their positions.
    """

    map_budget_lines: int = MAP_BUDGET_LINES_DEFAULT
    pack_budget_lines: int = PACK_BUDGET_LINES_DEFAULT
    map_source: str = ""
    pack_source: str = ""
    warnings: tuple[str, ...] = ()
    doc_list_budget_lines: int = DOC_LIST_BUDGET_LINES_DEFAULT
    doc_list_source: str = ""


@dataclasses.dataclass(frozen=True)
class DocLinkSettings:
    """The ``[codegraph]`` doc-link values in force for one project.

    ``doc_links`` is whether the build reads the project's docs at all;
    ``doc_paths`` holds the patterns a doc file's root-relative path matches
    and ``doc_exclude`` the patterns that remove a matched file again. The
    ``*_source`` fields name the file each value came from, or are empty when
    it is the built-in default. ``warnings`` holds one line per value the key
    does not accept, which was replaced by its default; the caller prints
    each on stderr.
    """

    doc_links: bool = DOC_LINKS_DEFAULT
    doc_paths: tuple[str, ...] = DOC_PATHS_DEFAULT
    doc_exclude: tuple[str, ...] = DOC_EXCLUDE_DEFAULT
    doc_links_source: str = ""
    doc_paths_source: str = ""
    doc_exclude_source: str = ""
    warnings: tuple[str, ...] = ()


class CodegraphConfigError(ValueError):
    """A ``[codegraph]`` value the key does not accept.

    ``str(exc)`` is the three-line error contract.

    Attributes:
        error:   ``codegraph_config.invalid_enabled`` or ``codegraph_config.invalid_min_coverage_pct``.
        message: The key, the value, the file, and what happens instead.
        remedy:  A ``sed`` edit, scoped to the ``[codegraph]`` section, that writes the default.
        file:    The file holding the value.
    """

    def __init__(self, error: str, message: str, remedy: str, file: str) -> None:
        super().__init__(format_error_contract(error, message, remedy))
        self.error, self.message, self.remedy, self.file = error, message, remedy, file


def _default_edit(key: str, default: str, source: str) -> str:
    """A ``sed`` command that writes ``key = default`` over *key*'s line in *source*'s ``[codegraph]`` section.

    ``\\``, ``/`` and ``&`` in *default* are escaped, so a default such as
    ``release-notes/*`` is written as printed.
    """
    replacement = re.sub(r"([\\/&])", r"\\\1", f"{key} = {default}")
    edit = f"/^[[:space:]]*\\[{SECTION}\\]/,/^[[:space:]]*\\[/ s/^[[:space:]]*{key}[[:space:]]*=.*/{replacement}/"
    return f"sed -i {shlex.quote(edit)} {shlex.quote(source)}"


def _refusal(key: str, raw: str, source: str, accepted: str, default: str) -> CodegraphConfigError:
    """The refusal of *raw* for ``[codegraph]`` *key*, read from *source*."""
    return CodegraphConfigError(
        f"codegraph_config.invalid_{key}",
        f"[{SECTION}] {key} = {raw!r} in {source} is not {accepted}; "
        "the code graph is not offered for this project until it is fixed",
        _default_edit(key, default, source),
        source,
    )


def _format_pct(value: float) -> str:
    """*value* with at most one decimal and no trailing ``.0``: ``80``, ``85.7``."""
    return f"{value:.1f}".removesuffix(".0")


def resolve_settings(
    kanban_root: str | os.PathLike[str], project_root: str | os.PathLike[str] | None
) -> CodegraphSettings:
    """The ``[codegraph]`` settings in force for the project at *project_root*.

    Each key is read from ``<project_root>/project.cfg``, else
    ``<kanban_root>/kanban.cfg``, else its default. *project_root* ``None``
    reads kanban.cfg alone.

    Raises:
        CodegraphConfigError: the first non-blank value of a key is not one it accepts.
    """
    enabled = project_cfg.resolve_tiered_cfg_value(kanban_root, project_root, SECTION, KEY_ENABLED)
    floor = project_cfg.resolve_tiered_cfg_value(kanban_root, project_root, SECTION, KEY_MIN_COVERAGE_PCT)
    settings = CodegraphSettings(enabled_source=enabled.source, min_coverage_source=floor.source)
    if enabled.tier != project_cfg.TIER_DEFAULT:
        word = enabled.value.strip().lower()
        if word not in {member.value for member in Enabled}:
            # CONVERT (docs/blocking-site-census.md): an invalid value makes the graph
            # unavailable for this project alone; project_state() reports the refusal as
            # the state's reason, and no wake, release or other project is held by it.
            # CENSUS-ANCHOR: codegraph-config-01
            raise _refusal(KEY_ENABLED, enabled.value, enabled.source, "one of auto, true, false", ENABLED_DEFAULT)
        settings = dataclasses.replace(settings, enabled=Enabled(word))
    if floor.tier != project_cfg.TIER_DEFAULT:
        match = _PCT_RE.match(floor.value)
        pct = float(match.group(1)) if match else None
        if pct is None or pct > _PCT_MAX:
            # CONVERT: as above, for the coverage floor.
            # CENSUS-ANCHOR: codegraph-config-02
            raise _refusal(
                KEY_MIN_COVERAGE_PCT,
                floor.value,
                floor.source,
                "a number from 0 to 100",
                _format_pct(MIN_COVERAGE_PCT_DEFAULT),
            )
        settings = dataclasses.replace(settings, min_coverage_pct=pct)
    return settings


def _default_warning(key: str, raw: str, source: str, accepted: str, default: str) -> str:
    """The one warning line for a *key* value *raw* in *source* that is not *accepted*.

    The line carries both channels: the machine key, the message naming the
    key, the value and the file, and a runnable remedy that writes the default.
    """
    error = f"codegraph_config.invalid_{key}"
    message = f"[{SECTION}] {key} = {raw!r} in {source} is not {accepted}; using the default, {default}"
    return f"WARNING: {error}: {message}. Remedy: {_default_edit(key, default, source)}"


def _budget_warning(key: str, raw: str, source: str, default: int) -> str:
    """The one warning line for a *key* value *raw* in *source* that is not a whole number."""
    return _default_warning(key, raw, source, "a non-negative whole number", str(default))


def _budget(
    kanban_root: str | os.PathLike[str], project_root: str | os.PathLike[str] | None, key: str, default: int
) -> tuple[int, str, str | None]:
    """``[codegraph]`` *key* as a line budget: ``(lines, source, warning)``.

    *source* is the file the value came from, empty for the built-in default;
    *warning* is None unless the value was not a whole number.
    """
    tiered = project_cfg.resolve_tiered_cfg_value(kanban_root, project_root, SECTION, key)
    if tiered.tier == project_cfg.TIER_DEFAULT:
        return default, "", None
    match = _WHOLE_NUMBER_RE.match(tiered.value)
    if match:
        return int(match.group(1)), tiered.source, None
    # CONVERT (docs/blocking-site-census.md): a budget is a size, not a gate. The value
    # resolves to the built-in default with one warning line; the graph stays offered
    # and no dispatch, wake or release stops over it.
    # CENSUS-ANCHOR: codegraph-config-03
    return default, "", _budget_warning(key, tiered.value, tiered.source, default)


def resolve_budgets(
    kanban_root: str | os.PathLike[str], project_root: str | os.PathLike[str] | None
) -> CodegraphBudgets:
    """The ``[codegraph]`` line budgets in force for the project at *project_root*.

    ``map_budget_lines``, ``pack_budget_lines`` and ``doc_list_budget_lines``
    are each read from ``<project_root>/project.cfg``, else
    ``<kanban_root>/kanban.cfg``, else their defaults
    (:data:`MAP_BUDGET_LINES_DEFAULT`, :data:`PACK_BUDGET_LINES_DEFAULT`,
    :data:`DOC_LIST_BUDGET_LINES_DEFAULT`). *project_root* ``None`` reads
    kanban.cfg alone. Accepted: a non-negative whole number; 0 switches the
    dispatched answer off. Anything else is the default, with one line in
    :attr:`CodegraphBudgets.warnings` naming the key and the file. Never raises.
    """
    map_lines, map_source, map_warning = _budget(
        kanban_root, project_root, KEY_MAP_BUDGET_LINES, MAP_BUDGET_LINES_DEFAULT
    )
    pack_lines, pack_source, pack_warning = _budget(
        kanban_root, project_root, KEY_PACK_BUDGET_LINES, PACK_BUDGET_LINES_DEFAULT
    )
    doc_list_lines, doc_list_source, doc_list_warning = _budget(
        kanban_root, project_root, KEY_DOC_LIST_BUDGET_LINES, DOC_LIST_BUDGET_LINES_DEFAULT
    )
    return CodegraphBudgets(
        map_lines,
        pack_lines,
        map_source,
        pack_source,
        tuple(warning for warning in (map_warning, pack_warning, doc_list_warning) if warning is not None),
        doc_list_lines,
        doc_list_source,
    )


def _unclosed_bracket(pattern: str) -> bool:
    """Whether *pattern* opens a ``[`` character class it never closes.

    Scans as :func:`fnmatch.translate` does: a ``]`` straight after ``[`` or
    ``[!`` is a member of the class, not its end.
    """
    index, length = 0, len(pattern)
    while index < length:
        if pattern[index] == "[":
            end = index + 1
            if end < length and pattern[end] == "!":
                end += 1
            if end < length and pattern[end] == "]":
                end += 1
            while end < length and pattern[end] != "]":
                end += 1
            if end >= length:
                return True
            index = end
        index += 1
    return False


def _parse_doc_links(raw: str) -> tuple[bool | None, str]:
    """``doc_links`` *raw* as a boolean, or ``(None, problem)``: exactly ``true`` or ``false``.

    Another spelling -- ``True``, ``on``, ``yes`` -- is refused, never read as either.
    """
    word = raw.strip()
    if word in {"true", "false"}:
        return word == "true", ""
    return None, ""


def _parse_patterns(raw: str) -> tuple[tuple[str, ...] | None, str]:
    """*raw* split on commas into trimmed shell-style patterns, or ``(None, problem)``.

    *problem* names the first entry that is blank or has an unclosed ``[``.
    """
    patterns = tuple(entry.strip() for entry in raw.split(","))
    for pattern in patterns:
        if not pattern:
            return None, " (an entry is blank)"
        if _unclosed_bracket(pattern):
            return None, f" ({pattern!r} has an unclosed '[')"
    return patterns, ""


def _doc_setting[T](
    kanban_root: str | os.PathLike[str],
    project_root: str | os.PathLike[str] | None,
    key: str,
    parse: Callable[[str], tuple[T | None, str]],
    accepted: str,
    default: T,
    default_text: str,
) -> tuple[T, str, str | None]:
    """``[codegraph]`` *key* read through *parse*: ``(value, source, warning)``.

    *source* is the file the value came from, empty for the built-in default;
    *warning* is None unless *parse* refused the value, which then resolves
    to *default*.
    """
    tiered = project_cfg.resolve_tiered_cfg_value(kanban_root, project_root, SECTION, key)
    if tiered.tier == project_cfg.TIER_DEFAULT:
        return default, "", None
    value, problem = parse(tiered.value)
    if value is not None:
        return value, tiered.source, None
    # CONVERT (docs/blocking-site-census.md): a doc-link setting never changes the graph's
    # state. The value resolves to the built-in default with one warning line; the graph
    # stays offered and no build, dispatch, wake or release stops over it.
    # CENSUS-ANCHOR: codegraph-config-04
    return default, "", _default_warning(key, tiered.value, tiered.source, accepted + problem, default_text)


def resolve_doc_links(
    kanban_root: str | os.PathLike[str], project_root: str | os.PathLike[str] | None
) -> DocLinkSettings:
    """The ``[codegraph]`` doc-link settings in force for the project at *project_root*.

    ``doc_links``, ``doc_paths`` and ``doc_exclude`` are each read from
    ``<project_root>/project.cfg``, else ``<kanban_root>/kanban.cfg``, else
    their defaults (:data:`DOC_LINKS_DEFAULT`, :data:`DOC_PATHS_DEFAULT`,
    :data:`DOC_EXCLUDE_DEFAULT`). *project_root* ``None`` reads kanban.cfg
    alone. ``doc_links`` accepts exactly ``true`` or ``false``; the two
    pattern keys accept comma-separated shell-style patterns, none blank and
    none with an unclosed ``[``. Anything else is the default, with one line
    in :attr:`DocLinkSettings.warnings` naming the key and the file. Never
    raises.
    """
    links, links_source, links_warning = _doc_setting(
        kanban_root,
        project_root,
        KEY_DOC_LINKS,
        _parse_doc_links,
        "true or false ('True', 'on' and 'yes' are not accepted spellings)",
        DOC_LINKS_DEFAULT,
        str(DOC_LINKS_DEFAULT).lower(),
    )
    accepted = "a comma-separated list of shell-style patterns"
    paths, paths_source, paths_warning = _doc_setting(
        kanban_root,
        project_root,
        KEY_DOC_PATHS,
        _parse_patterns,
        accepted,
        DOC_PATHS_DEFAULT,
        ", ".join(DOC_PATHS_DEFAULT),
    )
    exclude, exclude_source, exclude_warning = _doc_setting(
        kanban_root,
        project_root,
        KEY_DOC_EXCLUDE,
        _parse_patterns,
        accepted,
        DOC_EXCLUDE_DEFAULT,
        ", ".join(DOC_EXCLUDE_DEFAULT),
    )
    return DocLinkSettings(
        links,
        paths,
        exclude,
        links_source,
        paths_source,
        exclude_source,
        tuple(warning for warning in (links_warning, paths_warning, exclude_warning) if warning is not None),
    )


# -- the census ----------------------------------------------------------------


def extraction_mode(extractor: str | None) -> str:
    """How the extractor named *extractor* reads its language; ``""`` for ``None``.

    ``python_ast`` reads by ``ast``, ``bash_treesitter`` and ``generic_treesitter``
    by ``tree-sitter``, ``patterns`` by ``patterns``; any other extractor's mode
    is its name.
    """
    if not extractor:
        return ""
    return _EXTRACTION_MODES.get(extractor, extractor)


def registry_bash_mode(registry: ExtractorRegistry) -> str:
    """The mode *registry* reads bash files in: ``tree-sitter``, ``patterns``, or ``""`` when nothing reads bash."""
    extractor = registry.lookup(_BASH_PROBE_PATH)
    return extraction_mode(extractor.name) if extractor is not None else ""


@dataclasses.dataclass
class _Tally:
    covered: int = 0
    uncovered: int = 0
    lines: int = 0
    code_lines: int = 0
    modes: set[str] = dataclasses.field(default_factory=set)


def take_census(
    records: Iterable[FileRecord],
    *,
    commit: str,
    bash_mode: str = "",
    test_functions: int = 0,
    uncovered_reasons: Mapping[str, str] | None = None,
) -> Census:
    """The census of the source files *records* describe, at *commit*.

    *records* are the builder's file records, covered and uncovered alike.
    *test_functions* is the number of ``test`` nodes in the graph (zero when
    nothing was extracted). A language whose covered files were read in more
    than one mode lists them joined by ``+``. *uncovered_reasons* maps a
    language to why its uncovered files have no extractor; a language with
    uncovered files records its reason, every other entry an empty one.
    Test data (see the module docstring) is counted in ``test_data_files``
    and in no other figure.
    """
    reasons = uncovered_reasons or {}
    kept, test_data = without_test_data(records)
    tallies: dict[str, _Tally] = {}
    test_files = test_lines = 0
    for record in kept:
        tally = tallies.setdefault(record.language, _Tally())
        if record.covered:
            tally.covered += 1
            tally.modes.add(extraction_mode(record.extractor))
        else:
            tally.uncovered += 1
        tally.lines += record.lines
        tally.code_lines += record.code_lines
        if record.is_test:
            test_files += 1
            test_lines += record.lines
    order = sorted(tallies, key=lambda language: (-tallies[language].code_lines, -_files(tallies[language]), language))
    return Census(
        commit=commit,
        coverage=tuple(
            LanguageCoverage(
                name,
                tallies[name].covered,
                tallies[name].uncovered,
                "+".join(sorted(tallies[name].modes)),
                reasons.get(name, "") if tallies[name].uncovered else "",
            )
            for name in order
        ),
        sizes=tuple(
            LanguageSize(name, _files(tallies[name]), tallies[name].lines, tallies[name].code_lines) for name in order
        ),
        tests=TestSize(test_files, test_lines, test_functions),
        bash_mode=bash_mode,
        test_data_files=test_data,
    )


def without_test_data(records: Iterable[FileRecord]) -> tuple[list[FileRecord], int]:
    """*records* without the test data among them, and how many test-data records were left out.

    The one statement of the test-data rule (see the module docstring): the census and the query side's
    coverage gap both apply it, so a file the census leaves out never makes an answer incomplete.
    """
    records = list(records)
    project_languages = {record.language for record in records if not in_test_directory(record.path)}
    if not project_languages:
        return records, 0
    kept = [
        record for record in records if record.language in project_languages or not in_test_directory(record.path)
    ]
    return kept, len(records) - len(kept)


def _files(tally: _Tally) -> int:
    return tally.covered + tally.uncovered


# -- the state -----------------------------------------------------------------


def _listing(languages: Iterable[str]) -> str:
    return ", ".join(languages)


def _files_phrase(count: int) -> str:
    return f"{count} file" if count == 1 else f"{count} files"


def _gap_phrase(entry: LanguageCoverage) -> str:
    """``ruby (1 file)``, or with a reason ``c (3 files, language pack not installed)``."""
    detail = _files_phrase(entry.uncovered) + (f", {entry.reason}" if entry.reason else "")
    return f"{entry.language} ({detail})"


def decide_state(census: Census, settings: CodegraphSettings) -> StateVerdict:
    """The state of a graph with *census* under *settings*; see the module docstring for the rules."""
    if settings.enabled is Enabled.FALSE:
        return StateVerdict(
            GraphState.UNAVAILABLE,
            f"[{SECTION}] {KEY_ENABLED} = false in {settings.enabled_source}: the code graph is turned off "
            "for this project",
            Rule.DISABLED,
        )
    main = census.main_language()
    main_coverage = census.coverage_for(main) if main is not None else None
    if main_coverage is not None and main_coverage.covered == 0:
        size = census.size_for(main)
        code_lines = size.code_lines if size is not None else 0
        all_code_lines = sum(entry.code_lines for entry in census.sizes)
        why = f" ({main_coverage.reason})" if main_coverage.reason else ""
        return StateVerdict(
            GraphState.UNAVAILABLE,
            f"the main language, {main} ({code_lines} of {all_code_lines} code lines), is not indexed: "
            f"no extractor reads {main} files{why}",
            Rule.MAIN_LANGUAGE_UNCOVERED,
        )
    if census.coverage_pct < settings.min_coverage_pct:
        source = settings.min_coverage_source or "the default"
        return StateVerdict(
            GraphState.UNAVAILABLE,
            f"coverage {_format_pct(census.coverage_pct)}% ({census.covered_files} of {census.total_files} "
            f"source files indexed) is below [{SECTION}] {KEY_MIN_COVERAGE_PCT} = "
            f"{_format_pct(settings.min_coverage_pct)} ({source})",
            Rule.COVERAGE_BELOW_FLOOR,
        )
    uncovered = [entry for entry in census.coverage if entry.uncovered > 0]
    covered = [entry.language for entry in census.coverage if entry.covered > 0]
    if uncovered:
        gaps = ", ".join(_gap_phrase(entry) for entry in uncovered)
        return StateVerdict(
            GraphState.PARTIAL,
            f"not indexed: {gaps}; indexed: {_listing(covered) or 'none'}; "
            "a symbol in a file that is not indexed answers 'not indexed'",
            Rule.LANGUAGES_UNCOVERED,
        )
    if not census.coverage:
        return StateVerdict(GraphState.AVAILABLE, "no source files were found under the root", Rule.ALL_COVERED)
    return StateVerdict(
        GraphState.AVAILABLE, f"every source language is indexed: {_listing(covered)}", Rule.ALL_COVERED
    )


def project_state(
    census: Census, kanban_root: str | os.PathLike[str], project_root: str | os.PathLike[str] | None
) -> StateVerdict:
    """The state of a graph with *census* under the project's own ``[codegraph]`` settings.

    An invalid setting is not raised: it is the ``config_invalid`` rule, an
    ``unavailable`` verdict whose reason is the refusal's message and remedy.
    """
    try:
        settings = resolve_settings(kanban_root, project_root)
    except CodegraphConfigError as exc:
        return StateVerdict(GraphState.UNAVAILABLE, f"{exc.message}. Remedy: {exc.remedy}", Rule.CONFIG_INVALID)
    return decide_state(census, settings)
