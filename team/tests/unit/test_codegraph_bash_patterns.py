"""
test_codegraph_bash_patterns.py
===============================
Unit tests for pgai_agent_kanban.codegraph.extractors.bash_patterns — the shared
bash definition and source patterns, and the pattern extractor for bash:

  - The lint patterns match exactly their documented set: a column-0
    lower-case ``name()``, and a line's leading ``source "`` or ``. "``.
  - The pattern extractor claims .sh and .bash files, and bash, sh and dash
    shebangs; its name (the file's extraction mode) is ``patterns``; a
    non-fallback bash extractor registered later takes those claims over.
    (Which one the shared registry holds is load_extractors' choice, tested
    in test_codegraph_extractors_base.py.)
  - Column-0, indented, leading-underscore and ``function name`` definitions
    become function nodes carrying file, lines and language; text in a
    comment, a quoted string or a here-document never does.
  - A function's doc is the first worded line of the comment block directly
    above it, ``#`` marks removed and whitespace collapsed; a blank line, code
    or the ``#!`` line ends the block, and a function with no such comment
    keeps an empty doc. Bash signatures stay empty.
  - ``source`` and ``.`` lines become sources edges carrying file and line,
    owned by the function whose body holds them.
  - Command names become calls edges (resolved to a same-file function, else
    an external node), including those inside command substitutions;
    keywords, assignments, declarations and case patterns never do, and the
    shared reading of a command word refuses reserved words and declarations
    however a reader came to see them as one.
  - ``bash <path>``, ``./<path>`` and ``python3 -m <module>`` become invokes edges.
  - A construct the file never closes is an error region, never a raise;
    its span runs from where it opened to the file's last line, and scan()
    gives the same errors and spans; a clean file has none.
  - The module imports and extracts with tree_sitter unimportable.
  - Every bash file in the repository's team/ tree reads clean.
"""

from __future__ import annotations

import pathlib
import subprocess
import sys
import textwrap

import pytest

from pgai_agent_kanban.codegraph.extractors.base import ExtractorRegistry, ExtractResult, Extractor
from pgai_agent_kanban.codegraph.extractors.bash_patterns import (
    CONVENTIONAL_FUNCTION_DEF_RE,
    EXTRACTOR,
    QUOTED_SOURCE_PREFIX_RE,
    BashPatternExtractor,
    command_word_reference,
    function_qualified_name,
    scan,
)
from pgai_agent_kanban.codegraph.model import CLEAN, ConfidenceKind, EdgeKind, NodeKind
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env

_TEAM_ROOT = pathlib.Path(__file__).resolve().parents[2]
_PATH = "bin/sample.sh"


def _extract(source: str, path: str = _PATH) -> ExtractResult:
    return EXTRACTOR.extract(path, textwrap.dedent(source).encode("utf-8"))


def _functions(result: ExtractResult) -> list[tuple[str, int, int]]:
    return [(node.name, node.line_start, node.line_end) for node in result.nodes if node.kind is NodeKind.FUNCTION]


def _edges(result: ExtractResult, kind: EdgeKind) -> list[tuple[str, str, int, bool]]:
    return [(edge.source, edge.target, edge.line, edge.resolved) for edge in result.edges if edge.kind is kind]


def _q(name: str) -> str:
    return function_qualified_name(_PATH, name)


# ---------------------------------------------------------------------------
# The lint patterns
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("line", "name"),
    [
        ("greet() {", "greet"),
        ("greet_user2()", "greet_user2"),
        ("  greet() {", None),
        ("_greet() {", None),
        ("Greet() {", None),
        ("greet () {", None),
        ("function greet {", None),
    ],
)
def test_conventional_definition_pattern_matches_only_column_zero_lower_case_names(line, name):
    match = CONVENTIONAL_FUNCTION_DEF_RE.match(line)
    assert (match.group(1) if match else None) == name, f"{line!r}"


@pytest.mark.parametrize(
    ("line", "matches"),
    [
        ('source "${DIR}/lib/common.sh"', True),
        ('  . "$HERE/helpers.sh"', True),
        ("source lib/common.sh", False),
        ('echo source "x"', False),
    ],
)
def test_quoted_source_prefix_matches_a_leading_source_or_dot_with_a_quoted_argument(line, matches):
    assert bool(QUOTED_SOURCE_PREFIX_RE.match(line)) is matches, f"{line!r}"


# ---------------------------------------------------------------------------
# Registration
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("path", "data"),
    [
        ("scripts/run.sh", b""),
        ("scripts/run.bash", b""),
        ("bin/tool", b"#!/bin/bash\n"),
        ("bin/tool", b"#!/usr/bin/env bash\n"),
        ("bin/tool", b"#!/bin/sh\n"),
        ("bin/tool", b"#!/bin/dash\n"),
    ],
)
def test_the_pattern_extractor_claims_bash_files(path, data):
    classification = ExtractorRegistry([EXTRACTOR]).classify(path, data)
    assert classification.extractor is EXTRACTOR, f"{path} {data!r} was not claimed by patterns: {classification}"
    assert classification.language == "bash"
    assert EXTRACTOR.name == "patterns"


def test_a_parser_backed_bash_extractor_registered_later_takes_the_claims_over():
    class _ParserBash(Extractor):
        name = "bash_parser"
        language = "bash"
        extensions = (".sh", ".bash")
        interpreters = ("bash", "sh", "dash")

        def extract(self, path: str, data: bytes) -> ExtractResult:
            return ExtractResult()

    reg = ExtractorRegistry()
    patterns = reg.register(BashPatternExtractor())
    assert reg.lookup("run.sh") is patterns
    parser_backed = reg.register(_ParserBash())
    assert reg.lookup("run.sh") is parser_backed
    assert reg.lookup("bin/tool", b"#!/bin/sh\n") is parser_backed
    # Registering the fallback again once the parser holds bash changes nothing.
    reg.register(BashPatternExtractor())
    assert reg.lookup("run.bash") is parser_backed


# ---------------------------------------------------------------------------
# Definitions
# ---------------------------------------------------------------------------

_DEFINITIONS = """\
#!/bin/bash
greet() {
    echo hi
}
  indented () {
    echo in
  }
_private() { :; }
function keyword_style {
    echo kw
}
function keyword_parens() {
    echo kp
}
Mixed_Case::name()
{
    echo mixed
}
"""


@pytest.mark.parametrize(
    ("name", "line_start", "line_end"),
    [
        ("greet", 2, 4),
        ("indented", 5, 7),
        ("_private", 8, 8),
        ("keyword_style", 9, 11),
        ("keyword_parens", 12, 14),
        ("Mixed_Case::name", 15, 18),
    ],
    ids=["column-0", "indented", "leading-underscore", "function-keyword", "function-keyword-parens", "brace-below"],
)
def test_definitions_become_function_nodes_with_file_lines_and_language(name, line_start, line_end):
    result = _extract(_DEFINITIONS)
    matches = [node for node in result.nodes if node.kind is NodeKind.FUNCTION and node.name == name]
    assert len(matches) == 1, f"expected one function {name!r}; functions: {_functions(result)}"
    node = matches[0]
    assert (node.qualified_name, node.file, node.language) == (_q(name), _PATH, "bash")
    assert (node.line_start, node.line_end) == (line_start, line_end)
    assert (_PATH, _q(name), line_start, True) in _edges(result, EdgeKind.DEFINES)


def test_the_script_node_spans_the_file_and_defines_its_functions():
    result = _extract(_DEFINITIONS)
    script = result.nodes[0]
    assert (script.kind, script.name, script.qualified_name) == (NodeKind.SCRIPT, "sample.sh", _PATH)
    assert (script.line_start, script.line_end) == (1, 18)
    assert len(_edges(result, EdgeKind.DEFINES)) == 6
    assert result.confidence is CLEAN


def test_a_function_defined_inside_another_is_defined_by_it():
    result = _extract("""\
        outer() {
            inner() { :; }
        }
        """)
    assert _functions(result) == [("outer", 1, 3), ("inner", 2, 2)]
    assert (_q("outer"), _q("inner"), 2, True) in _edges(result, EdgeKind.DEFINES)


@pytest.mark.parametrize(
    "source",
    [
        "# commented() { :; }\n",
        "echo 'quoted() { :; }'\n",
        'echo "double_quoted() { :; }"\n',
        "awk 'function in_awk(a) { return a }'\n",
        "cat <<'EOF'\nin_heredoc() { :; }\nEOF\n",
        "cat <<-EOF\n\tin_tab_heredoc() { :; }\n\tEOF\n",
        "python3 - <<EOF\nmain()\nEOF\n",
        'msg="spans\nmultiline() { :; }\nlines"\n',
    ],
    ids=[
        "comment",
        "single-quotes",
        "double-quotes",
        "awk-program",
        "heredoc",
        "tab-heredoc",
        "python-heredoc",
        "multiline-string",
    ],
)
def test_text_that_is_not_code_defines_nothing(source):
    result = _extract(source)
    assert _functions(result) == []
    assert result.confidence is CLEAN


# ---------------------------------------------------------------------------
# Header comments
# ---------------------------------------------------------------------------

_HEADER_COMMENTS = """\
#!/bin/bash
under_shebang() { :; }
# Print a greeting.
# More about the greeting.
greet() {
    echo hi
}

# Separated from its function by a blank line.

separated() { :; }
#
# ----------
##   Banner   heading
# shellcheck disable=SC2034
decorated() { :; }
# shellcheck disable=SC2034
directive_only() { :; }
outer() {
    # The nested helper.
    function inner { :; }
}
x=1 # a trailing comment
after_code() { :; }
"""


@pytest.mark.parametrize(
    ("name", "doc"),
    [
        ("under_shebang", ""),
        ("greet", "Print a greeting."),
        ("separated", ""),
        ("decorated", "Banner heading"),
        ("directive_only", ""),
        ("outer", ""),
        ("inner", "The nested helper."),
        ("after_code", ""),
    ],
    ids=[
        "shebang-above",
        "comment-block",
        "blank-line-between",
        "rules-and-directives-skipped",
        "directive-only",
        "code-above",
        "indented-nested",
        "trailing-comment-above",
    ],
)
def test_a_function_carries_the_first_line_of_the_comment_directly_above_it(name, doc):
    result = _extract(_HEADER_COMMENTS)
    matches = [node for node in result.nodes if node.kind is NodeKind.FUNCTION and node.name == name]
    assert len(matches) == 1, f"expected one function {name!r}; functions: {_functions(result)}"
    assert (matches[0].doc, matches[0].signature) == (doc, "")


def test_header_comment_docs_are_the_same_on_every_extraction_and_other_nodes_have_none():
    first, second = _extract(_HEADER_COMMENTS), _extract(_HEADER_COMMENTS)
    assert [node.doc for node in first.nodes] == [node.doc for node in second.nodes]
    others = [node for node in first.nodes if node.kind is not NodeKind.FUNCTION]
    assert others and all(node.doc == node.signature == "" for node in others)


# ---------------------------------------------------------------------------
# Sources
# ---------------------------------------------------------------------------


def test_source_and_dot_lines_become_sources_edges_with_file_and_line():
    result = _extract("""\
        source "${DIR}/lib/common.sh"
        . ./helpers.sh
        [ -f "$CONF" ] && source "$CONF"
        load() {
            source 'lib/extra.sh'
        }
        echo source not_a_source
        """)
    assert _edges(result, EdgeKind.SOURCES) == [
        (_PATH, "${DIR}/lib/common.sh", 1, False),
        (_PATH, "./helpers.sh", 2, False),
        (_PATH, "$CONF", 3, False),
        (_q("load"), "lib/extra.sh", 5, False),
    ]
    assert all(edge.file == _PATH for edge in result.edges)
    assert "source" not in {node.name for node in result.nodes}


def test_a_source_path_built_from_a_substitution_keeps_its_inner_quotes():
    result = _extract('source "$(dirname "${BASH_SOURCE[0]}")/lib/common.sh"\n')
    assert _edges(result, EdgeKind.SOURCES) == [(_PATH, '$(dirname "${BASH_SOURCE[0]}")/lib/common.sh', 1, False)]
    assert (_PATH, "dirname", 1, False) in _edges(result, EdgeKind.CALLS)


# ---------------------------------------------------------------------------
# Calls
# ---------------------------------------------------------------------------

_CALLS = """\
helper() { :; }
main() {
    helper "$1" | sort
    local value=$(compute arg)
    total=${total:-$(fallback_value)}
    if [[ -n "$x" && -f y ]]; then helper; fi
    case "$1" in
        start|go) helper ;;
        (stop) count=$(( $(tally) + 1 )) ;;
    esac
    cat <<EOF
$(in_unquoted_heredoc)
EOF
    cat <<'EOF'
$(in_quoted_heredoc)
EOF
}
main "$@"
"""


@pytest.mark.parametrize(
    ("source", "target", "line", "resolved"),
    [
        (_q("main"), _q("helper"), 3, True),
        (_q("main"), "sort", 3, False),
        (_q("main"), "compute", 4, False),
        (_q("main"), "fallback_value", 5, False),
        (_q("main"), _q("helper"), 6, True),
        (_q("main"), _q("helper"), 8, True),
        (_q("main"), "tally", 9, False),
        (_q("main"), "cat", 11, False),
        (_q("main"), "in_unquoted_heredoc", 12, False),
        (_PATH, _q("main"), 18, True),
    ],
)
def test_command_names_become_calls_edges(source, target, line, resolved):
    edges = _edges(_extract(_CALLS), EdgeKind.CALLS)
    assert (source, target, line, resolved) in edges, f"missing calls edge; calls: {edges}"


def test_keywords_assignments_declarations_and_patterns_are_not_calls():
    result = _extract(_CALLS)
    called = {target for _source, target, _line, _resolved in _edges(result, EdgeKind.CALLS)}
    for word in ("if", "then", "fi", "case", "esac", "local", "start", "go", "stop", "in_quoted_heredoc", "value"):
        assert word not in called, f"{word!r} was recorded as a call; calls: {sorted(called)}"
    externals = {node.name for node in result.nodes if node.kind is NodeKind.EXTERNAL}
    assert externals == {"sort", "compute", "fallback_value", "tally", "cat", "in_unquoted_heredoc"}


@pytest.mark.parametrize(
    ("word", "expected"),
    [
        ("helper", (EdgeKind.CALLS, "helper")),
        ("./run.sh", (EdgeKind.INVOKES, "./run.sh")),
        ("'./quoted.sh'", None),
        ("source", None),
        (".", None),
        ("declare", None),
        ("local", None),
        ("fi", None),
        ("then", None),
        ("in", None),
        ("[", None),
        ('"$cmd"', None),
    ],
)
def test_a_command_word_is_a_call_an_invocation_or_nothing(word, expected):
    assert command_word_reference(word) == expected


def test_a_name_defined_twice_yields_two_nodes_and_its_calls_resolve():
    result = _extract("""\
        say() { echo one; }
        say
        say() { echo two; }
        say
        """)
    assert [line for _s, target, line, resolved in _edges(result, EdgeKind.CALLS) if resolved] == [2, 4]
    say_nodes = [node for node in result.nodes if node.name == "say"]
    assert [node.line_start for node in say_nodes] == [1, 3]


# ---------------------------------------------------------------------------
# Invokes
# ---------------------------------------------------------------------------


def test_scripts_and_modules_run_become_invokes_edges():
    result = _extract("""\
        bash ./steps/build.sh --fast
        sh -e tools/check.sh
        bash -c 'echo inline'
        ./run.sh arg
        python3 -m pkg.tool --help
        python -m other.mod
        """)
    assert _edges(result, EdgeKind.INVOKES) == [
        (_PATH, "./steps/build.sh", 1, False),
        (_PATH, "tools/check.sh", 2, False),
        (_PATH, "./run.sh", 4, False),
        (_PATH, "pkg.tool", 5, False),
        (_PATH, "other.mod", 6, False),
    ]


# ---------------------------------------------------------------------------
# Confidence
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("source", "line", "last"),
    [
        ("first() { :; }\necho 'never closed\nsecond() { :; }\n", 2, 3),
        ('first() { :; }\necho "never closed\n', 2, 2),
        ("first() { :; }\nx=$(never closed\n", 2, 2),
        ("first() { :; }\ncat <<EOF\nbody\n", 2, 3),
    ],
    ids=["single-quote", "double-quote", "substitution", "heredoc"],
)
def test_a_construct_never_closed_is_one_error_region_and_earlier_definitions_stay(source, line, last):
    result = _extract(source)
    assert result.confidence.kind is ConfidenceKind.ERROR_NODES
    assert result.confidence.error_regions == 1
    assert len(result.diagnostics) == 1 and f"{_PATH}: line {line}:" in result.diagnostics[0], result.diagnostics
    assert result.error_lines == ((line, last),), "the region runs from where it opened to the file's last line"
    assert ("first", 1, 1) in _functions(result)
    found = scan(textwrap.dedent(source).encode("utf-8"))
    assert (found.errors, found.error_lines) == (tuple(d.split(": ", 1)[1] for d in result.diagnostics), ((line, last),))


def test_a_clean_file_carries_no_error_spans():
    assert _extract("first() { :; }\nfirst\n").error_lines == ()


@pytest.mark.parametrize("data", [b"", b"\x00\xff\xfe\x80garbage(", b"((((((((", b"$(" * 400, b"}}}fi done esac )"])
def test_malformed_input_never_raises(data):
    result = EXTRACTOR.extract(_PATH, data)
    assert result.nodes[0].kind is NodeKind.SCRIPT


# ---------------------------------------------------------------------------
# Standard library only
# ---------------------------------------------------------------------------


def test_the_module_imports_and_extracts_with_tree_sitter_unimportable(tmp_path):
    probe = textwrap.dedent("""\
        import sys
        sys.modules["tree_sitter"] = None
        sys.modules["tree_sitter_bash"] = None
        from pgai_agent_kanban.codegraph.extractors.base import REGISTRY
        from pgai_agent_kanban.codegraph.extractors.bash_patterns import EXTRACTOR
        result = EXTRACTOR.extract("run.sh", b"greet() { :; }\\n")
        print(REGISTRY.lookup("run.sh").name, [node.name for node in result.nodes])
        """)
    env = build_scrubbed_env(home_dir=tmp_path / "home", extra_env={"PYTHONPATH": str(_TEAM_ROOT)})
    completed = subprocess.run(
        [sys.executable, "-c", probe], capture_output=True, text=True, env=env, cwd=tmp_path, timeout=60
    )
    assert completed.returncode == 0, completed.stderr
    assert completed.stdout.strip() == "patterns ['run.sh', 'greet']"


# ---------------------------------------------------------------------------
# The repository's own bash
# ---------------------------------------------------------------------------


def test_every_bash_file_in_the_repository_reads_clean():
    paths = sorted(path for path in _TEAM_ROOT.rglob("*.sh") if path.is_file() and "fixtures" not in path.parts)
    assert paths, f"no bash files found under {_TEAM_ROOT}"
    unclean = {}
    for path in paths:
        result = EXTRACTOR.extract(path.relative_to(_TEAM_ROOT).as_posix(), path.read_bytes())
        if result.confidence is not CLEAN:
            unclean[str(path.relative_to(_TEAM_ROOT))] = result.diagnostics
    assert not unclean, f"bash files the pattern extractor could not read cleanly: {unclean}"
