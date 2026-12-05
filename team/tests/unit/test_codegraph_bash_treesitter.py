"""
test_codegraph_bash_treesitter.py
=================================
Unit tests for pgai_agent_kanban.codegraph.extractors.bash_treesitter — the bash
extractor read with tree-sitter and the tree-sitter-bash grammar:

  - Importing it makes the shared registry hand .sh and .bash files, and bash,
    sh and dash shebangs, to it (extraction mode ``bash_treesitter``) instead of
    the pattern extractor.
  - Function definitions become function nodes carrying file, lines and
    language; text in a comment, a quoted string or a here-document never does.
  - The first word of each command becomes a calls edge (resolved to a
    same-file function, else an external node), including commands inside
    substitutions; keywords, assignments and declarations never do.
  - ``source`` and ``.`` become sources edges; ``bash <path>``, ``sh <path>``,
    ``./<path>`` and ``python3 -m <module>`` become invokes edges; each edge
    carries its line and starts from the function whose body holds it.
  - A file with parse errors keeps what the parser recovered and records
    error-nodes(N), N the count of error regions; a clean file records clean;
    nothing it is given makes it raise.
  - A function's doc is the first line of the comment block directly above
    it; a function with none keeps an empty doc.
  - On clean files it yields exactly the pattern extractor's nodes and edges,
    header-comment docs included (on the pybash fixture too), and over the
    repository's scripts its function-definition count is within 1% of the
    pattern extractor's, and every function the pattern extractor finds in
    a file there the tree finds too.
  - Inside an error region the scanner's definitions and calls are used:
    functions after a misread line are found, their calls kept, no word of
    a comment or here-document becomes a call, and the result carries each
    region's line span.

Which extractor the shared registry picks when tree_sitter cannot be imported
is tested with load_extractors in test_codegraph_extractors_base.py.
"""

from __future__ import annotations

import pathlib
import textwrap

import pytest

pytest.importorskip("tree_sitter", reason="the tree-sitter bash extractor needs tree_sitter (requirements.txt)")
pytest.importorskip(
    "tree_sitter_bash", reason="the tree-sitter bash extractor needs tree_sitter_bash (requirements.txt)"
)

from pgai_agent_kanban.codegraph.extractors import bash_patterns  # noqa: E402
from pgai_agent_kanban.codegraph.extractors.base import REGISTRY, ExtractResult  # noqa: E402
from pgai_agent_kanban.codegraph.extractors.bash_patterns import function_qualified_name  # noqa: E402
from pgai_agent_kanban.codegraph.extractors.bash_treesitter import EXTRACTOR, BashTreeSitterExtractor  # noqa: E402
from pgai_agent_kanban.codegraph.model import CLEAN, ConfidenceKind, EdgeKind, NodeKind  # noqa: E402

_TEAM_ROOT = pathlib.Path(__file__).resolve().parents[2]
_PYBASH = _TEAM_ROOT / "tests" / "fixtures" / "codegraph" / "pybash"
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
def test_the_shared_registry_hands_bash_files_to_tree_sitter_once_it_is_imported(path, data):
    classification = REGISTRY.classify(path, data)
    assert classification.extractor is EXTRACTOR, f"{path} {data!r} was not claimed by tree-sitter: {classification}"
    assert classification.language == "bash"
    assert (EXTRACTOR.name, EXTRACTOR.fallback) == ("bash_treesitter", False)
    assert isinstance(EXTRACTOR, BashTreeSitterExtractor)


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
        'msg="spans\nmultiline() { :; }\nlines"\n',
    ],
    ids=["comment", "single-quotes", "double-quotes", "awk-program", "heredoc", "multiline-string"],
)
def test_text_that_is_not_code_defines_nothing(source):
    result = _extract(source)
    assert _functions(result) == []
    assert result.confidence is CLEAN


_HEADER_COMMENTS = """\
#!/bin/bash
# The first line of the block.
#   The second line.
documented() {
    echo doc
}

undocumented() { :; }
outer() {
    # The nested helper.
    inner() { :; }
}
"""


@pytest.mark.parametrize(
    ("name", "doc"),
    [
        ("documented", "The first line of the block."),
        ("undocumented", ""),
        ("outer", ""),
        ("inner", "The nested helper."),
    ],
    ids=["comment-block", "no-comment", "code-above", "indented-nested"],
)
def test_a_function_carries_the_first_line_of_the_comment_directly_above_it(name, doc):
    result = _extract(_HEADER_COMMENTS)
    matches = [node for node in result.nodes if node.kind is NodeKind.FUNCTION and node.name == name]
    assert len(matches) == 1, f"expected one function {name!r}; functions: {_functions(result)}"
    assert (matches[0].doc, matches[0].signature) == (doc, "")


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
    if ! declare -F maybe >/dev/null; then :; fi
    diff <(left_side) <(right_side)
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
        (_q("main"), "left_side", 12, False),
        (_q("main"), "right_side", 12, False),
        (_PATH, _q("main"), 14, True),
    ],
)
def test_the_first_word_of_each_command_becomes_a_calls_edge(source, target, line, resolved):
    edges = _edges(_extract(_CALLS), EdgeKind.CALLS)
    assert (source, target, line, resolved) in edges, f"missing calls edge; calls: {edges}"


def test_keywords_assignments_and_declarations_are_not_calls():
    result = _extract(_CALLS)
    called = {target for _source, target, _line, _resolved in _edges(result, EdgeKind.CALLS)}
    for word in ("if", "then", "fi", "case", "esac", "local", "declare", "start", "go", "stop", "value", "total"):
        assert word not in called, f"{word!r} was recorded as a call; calls: {sorted(called)}"
    externals = {node.name for node in result.nodes if node.kind is NodeKind.EXTERNAL}
    assert externals == {"sort", "compute", "fallback_value", "tally", "diff", "left_side", "right_side"}


def test_a_name_defined_twice_yields_two_nodes_and_its_calls_resolve_to_the_nearest_above():
    result = _extract("""\
        say() { echo one; }
        say
        say() { echo two; }
        say
        """)
    assert [line for _s, target, line, resolved in _edges(result, EdgeKind.CALLS) if resolved] == [2, 4]
    assert [node.line_start for node in result.nodes if node.name == "say"] == [1, 3]


# ---------------------------------------------------------------------------
# Sources and invokes
# ---------------------------------------------------------------------------


def test_source_and_dot_become_sources_edges_with_line_and_owner():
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


def test_scripts_and_modules_run_become_invokes_edges_with_line_and_owner():
    result = _extract("""\
        bash ./steps/build.sh --fast
        sh -e tools/check.sh
        bash -c 'echo inline'
        ./run.sh arg
        python3 -m pkg.tool --help
        deploy() {
            python -m other.mod
        }
        """)
    assert _edges(result, EdgeKind.INVOKES) == [
        (_PATH, "./steps/build.sh", 1, False),
        (_PATH, "tools/check.sh", 2, False),
        (_PATH, "./run.sh", 4, False),
        (_PATH, "pkg.tool", 5, False),
        (_q("deploy"), "other.mod", 7, False),
    ]
    assert "./run.sh" not in {target for _s, target, _l, _r in _edges(result, EdgeKind.CALLS)}


# ---------------------------------------------------------------------------
# Confidence
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("source", "regions", "kept", "call"),
    [
        ("first() { :; }\necho 'never closed\nsecond() { :; }\n", 1, ["first"], (_PATH, "echo", 2)),
        ("first() { :; }\nif true; then\n  echo hi\nsecond() { helper; }\n", 1, ["first", "second"], None),
        (
            "first() { :; }\nfoo ) bar\nsecond() { helper; }\nbaz ) qux\nthird() { :; }\n",
            2,
            ["first", "second", "third"],
            (_q("second"), "helper", 3),
        ),
    ],
    ids=["unclosed-quote", "missing-fi", "two-stray-parens"],
)
def test_parse_errors_keep_recovered_nodes_and_count_error_regions(source, regions, kept, call):
    result = _extract(source)
    assert result.confidence.kind is ConfidenceKind.ERROR_NODES, result.diagnostics
    assert result.confidence.error_regions == regions, result.diagnostics
    assert str(result.confidence) == f"error-nodes({regions})"
    assert len(result.diagnostics) == regions
    assert all(diagnostic.startswith(f"{_PATH}: line ") for diagnostic in result.diagnostics), result.diagnostics
    assert [name for name, _start, _end in _functions(result)] == kept
    assert (_PATH, _q("first"), 1, True) in _edges(result, EdgeKind.DEFINES)
    if call is not None:
        calls = [(source, target, line) for source, target, line, _resolved in _edges(result, EdgeKind.CALLS)]
        assert call in calls, f"recovered call {call} missing; calls: {calls}"


# The grammar misreads the parameter expansion on line 7 and recovers over the rest of the file.
_MISREAD = """\
#!/bin/bash
first() {
    echo first
}
note() {
    local rest="$1"
    marker="${rest%%\\]*}"
    # the `comment_word` step reads prose as if it ran
    cat <<EOT
heredoc_word runs nothing
EOT
}
after_one() {
    echo one
}
after_two() {
    first
}
"""


def test_functions_and_calls_inside_an_error_region_are_read_by_the_scanner():
    result = _extract(_MISREAD)
    assert result.confidence.kind is ConfidenceKind.ERROR_NODES, result.diagnostics
    assert _functions(result) == [("first", 2, 4), ("note", 5, 12), ("after_one", 13, 15), ("after_two", 16, 18)]
    calls = [(source, target, line) for source, target, line, _resolved in _edges(result, EdgeKind.CALLS)]
    assert (_q("after_two"), _q("first"), 17) in calls
    assert len(result.error_lines) == result.confidence.error_regions
    assert any(first <= 17 <= last for first, last in result.error_lines), result.error_lines


def test_no_word_in_a_comment_or_here_document_inside_an_error_region_becomes_a_call():
    result = _extract(_MISREAD)
    targets = {target for _source, target, _line, _resolved in _edges(result, EdgeKind.CALLS)}
    for word in ("the", "comment_word", "step", "reads", "prose", "heredoc_word", "runs", "nothing"):
        assert not any(target.split("::")[-1] == word for target in targets), (word, targets)


def test_a_clean_file_carries_no_error_spans():
    assert _extract(_CALLS).error_lines == ()


def test_a_missing_token_is_a_region_named_by_what_was_expected():
    result = _extract("first() { :; }\nif true; then\n  echo hi\nsecond() { helper; }\n")
    assert result.diagnostics == (f"{_PATH}: line 5: the parser expected 'fi' here and read on",)


def test_a_clean_file_records_clean():
    result = _extract(_CALLS)
    assert result.confidence is CLEAN
    assert result.diagnostics == ()


@pytest.mark.parametrize(
    "data",
    [b"", b"\x00\xff\xfe\x80garbage(", b"((((((((", b"$(" * 400, b"}}}fi done esac )", b"f() {" * 300],
    ids=["empty", "binary", "open-parens", "deep-substitutions", "stray-closers", "deep-functions"],
)
def test_malformed_input_never_raises(data):
    result = EXTRACTOR.extract(_PATH, data)
    assert result.nodes[0].kind is NodeKind.SCRIPT
    assert result.confidence.kind in (ConfidenceKind.CLEAN, ConfidenceKind.ERROR_NODES)


# ---------------------------------------------------------------------------
# Agreement with the pattern extractor
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "source", [_DEFINITIONS, _CALLS, _HEADER_COMMENTS], ids=["definitions", "calls", "header-comments"]
)
def test_on_a_clean_file_both_extractors_yield_the_same_graph(source):
    data = source.encode("utf-8")
    from_tree = EXTRACTOR.extract(_PATH, data)
    from_patterns = bash_patterns.EXTRACTOR.extract(_PATH, data)
    assert sorted(node.to_dict().items() for node in from_tree.nodes) == sorted(
        node.to_dict().items() for node in from_patterns.nodes
    )
    assert sorted(edge.to_dict().items() for edge in from_tree.edges) == sorted(
        edge.to_dict().items() for edge in from_patterns.edges
    )
    assert from_tree.confidence is from_patterns.confidence is CLEAN


def test_on_the_pybash_fixture_both_extractors_give_each_function_the_same_doc():
    docs = {}
    for path in sorted(_PYBASH.rglob("*.sh")):
        rel, data = path.relative_to(_PYBASH).as_posix(), path.read_bytes()
        for extractor in (EXTRACTOR, bash_patterns.EXTRACTOR):
            found = [
                (n.qualified_name, n.doc) for n in extractor.extract(rel, data).nodes if n.kind is NodeKind.FUNCTION
            ]
            docs.setdefault(extractor.name, []).extend(found)
    assert docs["bash_treesitter"] == docs["patterns"]
    assert dict(docs["patterns"]) == {
        "bin/run_report.sh::main": "Greet, then print the report.",
        "lib/common.sh::log_info": "",
        "lib/common.sh::greet": "Log a greeting for the name in $1.",
    }


def test_over_the_repository_scripts_function_counts_are_within_one_percent_of_the_patterns():
    paths = sorted(path for path in (_TEAM_ROOT / "scripts").rglob("*.sh") if path.is_file())
    assert paths, f"no bash files found under {_TEAM_ROOT / 'scripts'}"
    counts = {"tree": 0, "patterns": 0}
    for path in paths:
        rel, data = path.relative_to(_TEAM_ROOT).as_posix(), path.read_bytes()
        counts["tree"] += len(_functions(EXTRACTOR.extract(rel, data)))
        counts["patterns"] += len(_functions(bash_patterns.EXTRACTOR.extract(rel, data)))
    assert counts["patterns"] > 0
    assert abs(counts["tree"] - counts["patterns"]) <= 0.01 * counts["patterns"], counts


def test_over_the_repository_scripts_every_function_the_patterns_find_the_tree_finds_too():
    paths = sorted(path for path in (_TEAM_ROOT / "scripts").rglob("*.sh") if path.is_file())
    assert paths, f"no bash files found under {_TEAM_ROOT / 'scripts'}"
    missing = {}
    for path in paths:
        rel, data = path.relative_to(_TEAM_ROOT).as_posix(), path.read_bytes()
        tree = {(name, start) for name, start, _end in _functions(EXTRACTOR.extract(rel, data))}
        patterns = {(name, start) for name, start, _end in _functions(bash_patterns.EXTRACTOR.extract(rel, data))}
        if patterns - tree:
            missing[rel] = sorted(patterns - tree)
    assert missing == {}
