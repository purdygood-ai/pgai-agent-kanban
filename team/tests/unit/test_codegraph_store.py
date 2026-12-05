"""
test_codegraph_store.py
=======================
Unit tests for pgai_agent_kanban.codegraph.store — the SQLite store, schema v3:

  - A new store has the files, nodes, edges and meta tables with the defined
    columns (nodes carry rank, signature and doc), indexes on node name,
    qualified name, file and rank, the three doc tables with theirs, and
    schema version 3 recorded in meta. The doc tables add no object to, and
    change no row of, the tables the previous schema had.
  - The store opens only at a path whose directory already exists, reopens its
    own file with the data intact, and refuses a file of any other schema
    version (a store of the previous schema, which has no doc tables,
    included), or not a store at all, with a remedy naming the file. Opened with durable=False it skips
    the per-transaction sync and keeps its data the same.
  - Nodes, edges and file records written are read back equal; removing a file
    path removes everything it owns and nothing else, from the search index
    too; replace_file swaps one file's records in one transaction and refuses
    records another file owns. A node's signature and doc read back; a node
    built without them reads back empty.
  - Ranks: set_ranks gives every node the rank of its qualified name (0 for a
    name it does not hold) and ranks() reads the pairs back highest first,
    ties by name; writing ranks leaves the search index consistent. links()
    counts the edges of each kind from each source to each target.
  - Symbol search returns the same results through FTS5 and through the LIKE
    path for the same query, and a store built without FTS5 answers alike.
  - Doc tables: a new store's are empty; replace_docs writes all three whole
    and they read back ordered by doc path, line and token; a second write
    replaces the first; a doc path given twice or a mention of a doc not given
    is refused and changes nothing; writing them changes no file, node, edge,
    meta or search answer, and removing or replacing a source file leaves them.

Every store lives under pytest's tmp_path.
"""

from __future__ import annotations

import sqlite3

import pytest

from pgai_agent_kanban.codegraph.model import (
    UNPARSED,
    Confidence,
    DocFile,
    DocMention,
    Edge,
    FileRecord,
    Node,
    UnresolvedMention,
)
from pgai_agent_kanban.codegraph.store import (
    SCHEMA_VERSION,
    SEARCH_FTS5,
    SEARCH_LIKE,
    GraphStore,
    StoreSchemaError,
    fts5_trigram_available,
)

_HOST_HAS_FTS = fts5_trigram_available(sqlite3.connect(":memory:"))
_needs_fts = pytest.mark.skipif(not _HOST_HAS_FTS, reason="host SQLite lacks FTS5 with the trigram tokenizer")


def _record(path: str, language: str = "python", **overrides) -> FileRecord:
    fields = dict(
        path=path,
        language=language,
        sha256="ab" * 32,
        lines=20,
        code_lines=15,
        is_test=False,
        extractor="python_ast",
        confidence=Confidence.from_error_count(0),
    )
    fields.update(overrides)
    return FileRecord(**fields)


def _fn(name: str, qualified: str, file: str, line: int = 1, kind: str = "function") -> Node:
    return Node(kind, name, qualified, file, line, line + 3, "python")


# A small graph over three files, used by the read-back, removal and search tests.
_FILES = {
    "pkg/parser.py": (
        [
            _fn("parser", "pkg.parser", "pkg/parser.py", 1, "module"),
            _fn("parse_args", "pkg.parser.parse_args", "pkg/parser.py", 3),
            _fn("Parser", "pkg.parser.Parser", "pkg/parser.py", 10, "class"),
            _fn("parse", "pkg.parser.Parser.parse", "pkg/parser.py", 12, "method"),
            _fn("load_100%", "pkg.parser.load_100%", "pkg/parser.py", 30),
        ],
        [
            Edge("pkg.parser.Parser.parse", "pkg.parser.parse_args", "calls", 13, True, "pkg/parser.py"),
            Edge("pkg.parser", "os.path.join", "imports", 1, False, "pkg/parser.py"),
        ],
    ),
    "pkg/cli.py": (
        [
            _fn("main", "pkg.cli.main", "pkg/cli.py", 5),
            _fn("parseArgs", "pkg.cli.parseArgs", "pkg/cli.py", 20),
            _fn("x", "pkg.cli.x", "pkg/cli.py", 40),
            _fn('say"hi', 'pkg.cli.say"hi', "pkg/cli.py", 44),
        ],
        [
            Edge("pkg.cli.main", "pkg.parser.parse_args", "calls", 6, True, "pkg/cli.py"),
            Edge("pkg.cli.main", "print", "calls", 7, False, "pkg/cli.py"),
        ],
    ),
    "tests/test_parser.py": (
        [_fn("test_parse_args", "tests.test_parser.test_parse_args", "tests/test_parser.py", 4, "test")],
        [Edge("tests.test_parser.test_parse_args", "pkg.parser.parse_args", "tests", 4, True, "tests/test_parser.py")],
    ),
}


def _populate(store: GraphStore) -> None:
    for path, (nodes, edges) in _FILES.items():
        store.replace_file(_record(path, is_test=path.startswith("tests/")), nodes, edges)


@pytest.fixture()
def store(tmp_path):
    with GraphStore(tmp_path / "graph.sqlite") as opened:
        _populate(opened)
        yield opened


def _columns(conn: sqlite3.Connection, table: str) -> list[str]:
    return [row[1] for row in conn.execute(f"PRAGMA table_info({table})")]


def _indexed_columns(conn: sqlite3.Connection, table: str) -> set[str]:
    columns = set()
    for index in conn.execute(f"PRAGMA index_list({table})"):
        columns.update(row[2] for row in conn.execute(f"PRAGMA index_info({index[1]})"))
    return columns


# ---------------------------------------------------------------------------
# Schema
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("fts", [None, False])
def test_new_store_has_the_current_schema(tmp_path, fts):
    path = tmp_path / "graph.sqlite"
    GraphStore(path, fts=fts).close()
    conn = sqlite3.connect(path)
    tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    assert {"files", "nodes", "edges", "meta"} <= tables
    assert _columns(conn, "files")[:6] == ["path", "language", "sha256", "lines", "code_lines", "is_test"]
    assert _columns(conn, "nodes") == [
        "id",
        "kind",
        "name",
        "qualified_name",
        "file",
        "line_start",
        "line_end",
        "language",
        "rank",
        "signature",
        "doc",
    ]
    assert set(_columns(conn, "edges")) >= {"source", "target", "kind", "line", "resolved", "file"}
    assert {"name", "qualified_name", "file", "rank"} <= _indexed_columns(conn, "nodes")
    assert _columns(conn, "doc_files") == ["path", "sha256", "lines"]
    assert _columns(conn, "doc_mentions") == ["doc", "line", "token", "target", "target_file", "target_line"]
    assert _columns(conn, "doc_unresolved") == ["doc", "line", "path"]
    assert {"target", "target_file"} <= _indexed_columns(conn, "doc_mentions")
    meta = dict(conn.execute("SELECT key, value FROM meta"))
    assert meta["schema_version"] == "3" == str(SCHEMA_VERSION)
    conn.close()


# The objects the previous schema created, by name: the doc tables add none.
_PREVIOUS_OBJECTS = {
    "meta",
    "files",
    "nodes",
    "edges",
    "nodes_name",
    "nodes_qualified_name",
    "nodes_file",
    "nodes_rank",
    "edges_source",
    "edges_target",
    "edges_file",
    "sqlite_autoindex_meta_1",
    "sqlite_autoindex_files_1",
}
_SEARCH_OBJECTS = {
    "node_search",
    "node_search_config",
    "node_search_data",
    "node_search_docsize",
    "node_search_idx",
    "nodes_search_insert",
    "nodes_search_delete",
    "nodes_search_update",
}


@pytest.mark.parametrize("fts", [None, False])
def test_the_doc_tables_are_the_only_objects_the_schema_adds(tmp_path, fts):
    path = tmp_path / "graph.sqlite"
    with GraphStore(path, fts=fts) as opened:
        search = opened.search_mode
    conn = sqlite3.connect(path)
    objects = conn.execute("SELECT name, tbl_name FROM sqlite_master").fetchall()
    conn.close()
    expected = _PREVIOUS_OBJECTS | (_SEARCH_OBJECTS if search == SEARCH_FTS5 else set())
    assert {name for name, table in objects if not table.startswith("doc_")} == expected
    doc_tables = {table for _, table in objects if table.startswith("doc_")}
    assert doc_tables == {"doc_files", "doc_mentions", "doc_unresolved"}


def test_store_reports_its_schema_version(store):
    assert store.schema_version() == SCHEMA_VERSION


@_needs_fts
def test_new_store_on_an_fts_host_builds_the_search_index(tmp_path):
    with GraphStore(tmp_path / "g.sqlite") as opened:
        assert opened.search_mode == SEARCH_FTS5
        assert opened.get_meta("search") == SEARCH_FTS5


def test_store_built_without_fts_has_no_search_index(tmp_path):
    path = tmp_path / "g.sqlite"
    with GraphStore(path, fts=False) as opened:
        assert opened.search_mode == SEARCH_LIKE
    conn = sqlite3.connect(path)
    assert conn.execute("SELECT count(*) FROM sqlite_master WHERE name = 'node_search'").fetchone()[0] == 0
    conn.close()


# ---------------------------------------------------------------------------
# Opening
# ---------------------------------------------------------------------------


def test_store_never_creates_its_directory(tmp_path):
    missing = tmp_path / "cache" / "roots"
    with pytest.raises(FileNotFoundError, match="does not exist"):
        GraphStore(missing / "graph.sqlite")
    assert not missing.exists()


def test_reopened_store_keeps_its_data_and_search_mode(tmp_path):
    path = tmp_path / "graph.sqlite"
    with GraphStore(path) as first:
        _populate(first)
        counts, mode = first.counts(), first.search_mode
    with GraphStore(path, fts=False) as second:
        assert second.counts() == counts
        assert second.search_mode == mode


@pytest.mark.parametrize(("durable", "synchronous"), [(True, 2), (False, 0)])
def test_a_store_opened_not_durable_skips_the_per_transaction_sync_and_keeps_its_data(tmp_path, durable, synchronous):
    path = tmp_path / "graph.sqlite"
    with GraphStore(path, durable=durable) as first:
        _populate(first)
        counts = first.counts()
        assert first._conn.execute("PRAGMA synchronous").fetchone()[0] == synchronous
    with GraphStore(path) as second:
        assert second.counts() == counts


@pytest.mark.parametrize("version", [SCHEMA_VERSION - 1, SCHEMA_VERSION + 1], ids=["previous", "next"])
def test_store_of_another_schema_version_is_refused_with_a_remedy(tmp_path, version):
    path = tmp_path / "graph.sqlite"
    GraphStore(path).close()
    conn = sqlite3.connect(path)
    conn.execute("UPDATE meta SET value = ? WHERE key = 'schema_version'", (str(version),))
    conn.commit()
    conn.close()
    with pytest.raises(StoreSchemaError, match=f"found schema version {version}") as caught:
        GraphStore(path)
    assert str(path) in str(caught.value)
    assert "rm -f" in str(caught.value)


def test_a_store_of_the_previous_schema_without_doc_tables_is_refused_naming_its_version(tmp_path):
    path = tmp_path / "graph.sqlite"
    GraphStore(path).close()
    conn = sqlite3.connect(path)
    conn.executescript("DROP TABLE doc_files; DROP TABLE doc_mentions; DROP TABLE doc_unresolved;")
    conn.execute("UPDATE meta SET value = ? WHERE key = 'schema_version'", (str(SCHEMA_VERSION - 1),))
    conn.commit()
    conn.close()
    with pytest.raises(StoreSchemaError, match=f"found schema version {SCHEMA_VERSION - 1}") as caught:
        GraphStore(path)
    assert caught.value.found == f"found schema version {SCHEMA_VERSION - 1}"


@pytest.mark.parametrize("content", [b"not a database at all, just text\n" * 8, None], ids=["text", "foreign-db"])
def test_file_that_is_not_a_code_graph_store_is_refused(tmp_path, content):
    path = tmp_path / "graph.sqlite"
    if content is None:
        conn = sqlite3.connect(path)
        conn.execute("CREATE TABLE other (x)")
        conn.commit()
        conn.close()
    else:
        path.write_bytes(content)
    with pytest.raises(StoreSchemaError, match="unreadable"):
        GraphStore(path)


def test_empty_file_gets_the_schema(tmp_path):
    path = tmp_path / "graph.sqlite"
    path.touch()
    with GraphStore(path) as opened:
        assert opened.schema_version() == SCHEMA_VERSION


# ---------------------------------------------------------------------------
# Writing and reading back
# ---------------------------------------------------------------------------


def test_nodes_edges_and_file_records_read_back_equal(store):
    for path, (nodes, edges) in _FILES.items():
        assert store.nodes(path) == sorted(nodes, key=lambda n: n.line_start)
        assert store.edges(path) == sorted(edges, key=lambda e: e.line)
        assert store.get_file(path) == _record(path, is_test=path.startswith("tests/"))
    assert [r.path for r in store.files()] == sorted(_FILES)
    assert store.counts() == {"files": 3, "nodes": 10, "edges": 5}


def test_uncovered_file_record_reads_back(store):
    record = FileRecord("src/main.rs", "rust", "cd" * 32, 50, 41, False, None, UNPARSED)
    store.put_file(record)
    assert store.get_file("src/main.rs") == record
    assert store.get_file("absent.py") is None


def test_add_nodes_and_edges_append(tmp_path):
    with GraphStore(tmp_path / "g.sqlite") as opened:
        node = _fn("f", "m.f", "m.py")
        edge = Edge("m.f", "m.g", "calls", 2, False, "m.py")
        opened.add_nodes([node])
        opened.add_edges([edge])
        assert opened.nodes() == [node]
        assert opened.edges() == [edge]


def test_a_nodes_signature_and_doc_read_back_and_default_to_empty(tmp_path):
    described = Node("function", "area", "m.area", "m.py", 1, 2, "python", "def area(w, h)", "The area of a box.")
    plain = _fn("perimeter", "m.perimeter", "m.py", 5)
    with GraphStore(tmp_path / "g.sqlite") as opened:
        opened.replace_file(_record("m.py"), [described, plain], [])
        assert opened.nodes("m.py") == [described, plain]
        assert (plain.signature, plain.doc) == ("", "")
        assert opened.find_nodes("area")[0].signature == "def area(w, h)"


def test_exact_lookups_by_symbol_source_and_target(store):
    assert [n.qualified_name for n in store.find_nodes("parse_args")] == ["pkg.parser.parse_args"]
    assert [n.name for n in store.find_nodes("pkg.parser.Parser.parse")] == ["parse"]
    assert {e.file for e in store.edges_to("pkg.parser.parse_args")} == {
        "pkg/cli.py",
        "pkg/parser.py",
        "tests/test_parser.py",
    }
    assert [e.target for e in store.edges_from("pkg.cli.main")] == ["pkg.parser.parse_args", "print"]


def test_meta_values_are_set_and_replaced(store):
    store.set_meta("census", '{"commit": "a"}')
    store.set_meta("census", '{"commit": "b"}')
    assert store.get_meta("census") == '{"commit": "b"}'
    assert store.get_meta("unset") is None


@pytest.mark.parametrize("key", ["schema_version", "search"])
def test_store_owned_meta_keys_cannot_be_set(store, key):
    with pytest.raises(ValueError, match="maintained by the store"):
        store.set_meta(key, "x")
    assert store.schema_version() == SCHEMA_VERSION


# ---------------------------------------------------------------------------
# Ownership: removal and replacement
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("method", [None, SEARCH_LIKE])
def test_remove_file_removes_everything_the_path_owns_and_nothing_else(store, method):
    before = {path: (store.nodes(path), store.edges(path)) for path in _FILES if path != "pkg/parser.py"}
    assert store.remove_file("pkg/parser.py") == (5, 2)
    assert store.get_file("pkg/parser.py") is None
    assert store.nodes("pkg/parser.py") == []
    assert store.edges("pkg/parser.py") == []
    assert all(n.file != "pkg/parser.py" for n in store.search_symbols("parse", limit=None, method=method))
    for path, (nodes, edges) in before.items():
        assert store.nodes(path) == nodes
        assert store.edges(path) == edges
    assert store.remove_file("pkg/parser.py") == (0, 0)


def test_replace_file_swaps_one_files_records(store):
    new_record = _record("pkg/cli.py", sha256="ef" * 32, lines=3, code_lines=2)
    new_node = _fn("run", "pkg.cli.run", "pkg/cli.py", 1)
    store.replace_file(new_record, [new_node], [])
    assert store.get_file("pkg/cli.py") == new_record
    assert store.nodes("pkg/cli.py") == [new_node]
    assert store.edges("pkg/cli.py") == []
    assert store.search_symbols("parseArgs") == []
    assert len(store.nodes("pkg/parser.py")) == 5


@_needs_fts
def test_search_index_stays_consistent_with_nodes_after_removal_and_replacement(store):
    store.remove_file("pkg/parser.py")
    store.replace_file(_record("pkg/cli.py"), [_fn("run", "pkg.cli.run", "pkg/cli.py")], [])
    conn = sqlite3.connect(store.path)
    # FTS5's integrity-check raises when the index disagrees with the nodes table.
    conn.execute("INSERT INTO node_search (node_search, rank) VALUES ('integrity-check', 1)")
    conn.close()


def test_replace_file_refuses_records_another_file_owns_and_changes_nothing(store):
    before = (store.counts(), store.nodes("pkg/cli.py"))
    stray = _fn("other", "pkg.other.other", "pkg/other.py")
    with pytest.raises(ValueError, match="owned by other files: pkg/other.py"):
        store.replace_file(_record("pkg/cli.py"), [stray], [])
    assert (store.counts(), store.nodes("pkg/cli.py")) == before


# ---------------------------------------------------------------------------
# Ranks and links
# ---------------------------------------------------------------------------


def test_a_node_has_rank_zero_until_ranks_are_set(store):
    assert {r for _, r in store.ranks()} == {0.0}


def test_set_ranks_gives_each_node_the_rank_of_its_qualified_name(store):
    store.add_nodes([_fn("parse_args", "pkg.parser.parse_args", "pkg/cli.py", 50)])
    store.set_ranks({"pkg.parser.parse_args": 0.5, "pkg.cli.main": 0.25, "pkg.cli.x": 0.25, "absent": 0.9})
    pairs = store.ranks()
    assert pairs[:3] == [("pkg.parser.parse_args", 0.5), ("pkg.cli.main", 0.25), ("pkg.cli.x", 0.25)]
    assert {name for name, r in pairs[3:] if r != 0.0} == set()
    assert len(pairs) == len(store.qualified_names()) == 10
    conn = sqlite3.connect(store.path)
    shared = conn.execute("SELECT rank FROM nodes WHERE qualified_name = 'pkg.parser.parse_args'").fetchall()
    conn.close()
    assert shared == [(0.5,), (0.5,)], "nodes sharing a qualified name share its rank"
    store.set_ranks({"pkg.cli.x": 1.0})
    assert store.ranks()[0] == ("pkg.cli.x", 1.0) and store.ranks()[1][1] == 0.0, "a new set replaces the old"


@pytest.mark.parametrize("method", [None, SEARCH_LIKE])
def test_writing_ranks_leaves_symbol_search_unchanged(store, method):
    before = store.search_symbols("parse", limit=None, method=method)
    store.set_ranks({name: 1.0 / (i + 1) for i, name in enumerate(store.qualified_names())})
    assert store.search_symbols("parse", limit=None, method=method) == before
    if store.search_mode == SEARCH_FTS5:
        conn = sqlite3.connect(store.path)
        conn.execute("INSERT INTO node_search (node_search, rank) VALUES ('integrity-check', 1)")
        conn.close()


def test_links_count_the_edges_of_each_kind_between_each_pair(store):
    store.add_edges(
        [
            Edge("pkg.cli.main", "pkg.parser.parse_args", "calls", 9, True, "pkg/cli.py"),
            Edge("pkg.cli.main", "pkg.parser.parse_args", "imports", 1, True, "pkg/cli.py"),
        ]
    )
    assert sorted(store.links()) == [
        ("pkg.cli.main", "pkg.parser.parse_args", "calls", 2),
        ("pkg.cli.main", "pkg.parser.parse_args", "imports", 1),
        ("pkg.cli.main", "print", "calls", 1),
        ("pkg.parser", "os.path.join", "imports", 1),
        ("pkg.parser.Parser.parse", "pkg.parser.parse_args", "calls", 1),
        ("tests.test_parser.test_parse_args", "pkg.parser.parse_args", "tests", 1),
    ]


# ---------------------------------------------------------------------------
# Symbol search
# ---------------------------------------------------------------------------

_QUERIES = [
    "parse",
    "PARSE",
    "parse_args",
    "e_a",
    "pkg.parser.Parser.parse",
    "parser.Par",
    "100%",
    "_",
    "x",
    'say"hi',
    "nothing_like_this",
    "  main  ",
]


@_needs_fts
@pytest.mark.parametrize("query", _QUERIES)
def test_search_returns_the_same_results_through_fts5_and_like(store, query):
    through_fts = store.search_symbols(query, limit=None, method=SEARCH_FTS5)
    through_like = store.search_symbols(query, limit=None, method=SEARCH_LIKE)
    assert through_fts == through_like
    assert store.search_symbols(query, limit=None) == through_fts


@pytest.mark.parametrize("query", _QUERIES)
def test_store_without_fts_answers_like_a_store_with_it(tmp_path, store, query):
    with GraphStore(tmp_path / "like-only.sqlite", fts=False) as like_only:
        _populate(like_only)
        assert like_only.search_symbols(query, limit=None) == store.search_symbols(query, limit=None)


@pytest.mark.parametrize("method", [None, SEARCH_LIKE])
def test_search_matches_substrings_ignoring_case_best_first(store, method):
    names = [n.qualified_name for n in store.search_symbols("parse", limit=None, method=method)]
    assert names[0] == "pkg.parser.Parser.parse"  # exact name, shortest
    assert set(names) == {
        "pkg.parser",
        "pkg.parser.parse_args",
        "pkg.parser.Parser",
        "pkg.parser.Parser.parse",
        "pkg.parser.load_100%",
        "pkg.cli.parseArgs",
        "tests.test_parser.test_parse_args",
    }


@pytest.mark.parametrize("method", [None, SEARCH_LIKE])
def test_search_treats_like_wildcards_literally(store, method):
    assert [n.name for n in store.search_symbols("100%", method=method)] == ["load_100%"]
    assert {n.name for n in store.search_symbols("e_a", method=method)} == {"parse_args", "test_parse_args"}


def test_search_exact_qualified_name_ranks_first_and_limit_caps(store):
    assert store.search_symbols("pkg.parser.Parser", limit=1)[0].qualified_name == "pkg.parser.Parser"
    assert len(store.search_symbols("pkg", limit=3)) == 3


@pytest.mark.parametrize("query", ["", "   "])
def test_blank_query_matches_nothing(store, query):
    assert store.search_symbols(query) == []


def test_search_refuses_an_unknown_method(store):
    with pytest.raises(ValueError, match="not one of"):
        store.search_symbols("parse", method="regex")


def test_search_refuses_fts5_on_a_store_without_the_index(tmp_path):
    with GraphStore(tmp_path / "g.sqlite", fts=False) as like_only:
        with pytest.raises(ValueError, match="no FTS5 search index"):
            like_only.search_symbols("parse", method=SEARCH_FTS5)


# ---------------------------------------------------------------------------
# Doc tables
# ---------------------------------------------------------------------------

_DOCS = [
    DocFile("docs/guide.md", "11" * 32, 40),
    DocFile("README.md", "22" * 32, 12),
    DocFile("docs/empty.md", "33" * 32, 3),
]
# Given out of order on purpose: the store reads them back sorted.
_MENTIONS = [
    DocMention("docs/guide.md", 9, "parse_args", "pkg.parser.parse_args", "pkg/parser.py", 3),
    DocMention("README.md", 4, "pkg/cli.py", "pkg.cli", "pkg/cli.py", 1),
    DocMention("docs/guide.md", 2, "pkg.parser.Parser", "pkg.parser.Parser", "pkg/parser.py", 10),
    DocMention("docs/guide.md", 2, "main", "pkg.cli.main", "pkg/cli.py", 5),
]
_UNRESOLVED = [
    UnresolvedMention("docs/guide.md", 30, "scripts/gone.sh"),
    UnresolvedMention("README.md", 7, "lib/old.py"),
    UnresolvedMention("README.md", 7, "lib/moved.py"),
]


def _dump(path) -> dict[str, list[tuple]]:
    conn = sqlite3.connect(path)
    tables = ("meta", "files", "nodes", "edges")
    dump = {table: conn.execute(f"SELECT * FROM {table} ORDER BY rowid").fetchall() for table in tables}
    conn.close()
    return dump


def test_a_new_stores_doc_tables_are_empty(tmp_path):
    with GraphStore(tmp_path / "g.sqlite") as opened:
        assert (opened.doc_files(), opened.doc_mentions(), opened.unresolved_mentions()) == ([], [], [])
        assert opened.doc_counts() == {"doc_files": 0, "doc_mentions": 0, "doc_unresolved": 0}


def test_doc_tables_are_written_whole_and_read_back_by_doc_line_and_token(store):
    store.replace_docs(_DOCS, _MENTIONS, _UNRESOLVED)
    assert [d.path for d in store.doc_files()] == ["README.md", "docs/empty.md", "docs/guide.md"]
    assert store.doc_files() == sorted(_DOCS, key=lambda d: d.path)
    assert [(m.doc, m.line, m.token) for m in store.doc_mentions()] == [
        ("README.md", 4, "pkg/cli.py"),
        ("docs/guide.md", 2, "main"),
        ("docs/guide.md", 2, "pkg.parser.Parser"),
        ("docs/guide.md", 9, "parse_args"),
    ]
    assert set(store.doc_mentions()) == set(_MENTIONS)
    assert store.unresolved_mentions() == [
        UnresolvedMention("README.md", 7, "lib/moved.py"),
        UnresolvedMention("README.md", 7, "lib/old.py"),
        UnresolvedMention("docs/guide.md", 30, "scripts/gone.sh"),
    ]
    assert store.doc_counts() == {"doc_files": 3, "doc_mentions": 4, "doc_unresolved": 3}


def test_the_same_doc_rows_in_any_order_give_byte_identical_tables(tmp_path):
    def doc_rows(path, docs, mentions, unresolved):
        with GraphStore(path) as opened:
            opened.replace_docs(docs, mentions, unresolved)
        conn = sqlite3.connect(path)
        tables = ("doc_files", "doc_mentions", "doc_unresolved")
        rows = {table: conn.execute(f"SELECT rowid, * FROM {table} ORDER BY rowid").fetchall() for table in tables}
        conn.close()
        return rows

    forward = doc_rows(tmp_path / "a.sqlite", _DOCS, _MENTIONS, _UNRESOLVED)
    backward = doc_rows(tmp_path / "b.sqlite", _DOCS[::-1], _MENTIONS[::-1], _UNRESOLVED[::-1])
    assert forward == backward


def test_writing_the_doc_tables_again_replaces_the_earlier_rows(store):
    store.replace_docs(_DOCS, _MENTIONS, _UNRESOLVED)
    kept = DocFile("docs/guide.md", "44" * 32, 41)
    mention = DocMention("docs/guide.md", 9, "parse_args", "pkg.parser.parse_args", "pkg/parser.py", 3)
    store.replace_docs([kept], [mention], [])
    assert store.doc_files() == [kept]
    assert store.doc_mentions() == [mention]
    assert store.unresolved_mentions() == []
    store.replace_docs([], [], [])
    assert store.doc_counts() == {"doc_files": 0, "doc_mentions": 0, "doc_unresolved": 0}


@pytest.mark.parametrize(
    ("docs", "mentions", "unresolved", "message"),
    [
        (_DOCS + [DocFile("README.md", "55" * 32, 1)], [], [], "more than one doc file for: README.md"),
        (_DOCS[:1], [_MENTIONS[1]], [], "not given doc files for: README.md"),
        (_DOCS[:1], [], [UnresolvedMention("notes.md", 1, "a/b.py")], "not given doc files for: notes.md"),
    ],
    ids=["repeated-doc", "mention-of-a-doc-not-given", "unresolved-of-a-doc-not-given"],
)
def test_doc_rows_a_doc_does_not_own_are_refused_and_change_nothing(store, docs, mentions, unresolved, message):
    store.replace_docs(_DOCS, _MENTIONS, _UNRESOLVED)
    before = (store.doc_files(), store.doc_mentions(), store.unresolved_mentions())
    with pytest.raises(ValueError, match=message):
        store.replace_docs(docs, mentions, unresolved)
    assert (store.doc_files(), store.doc_mentions(), store.unresolved_mentions()) == before


@pytest.mark.parametrize("method", [None, SEARCH_LIKE])
def test_writing_the_doc_tables_changes_no_graph_row_count_or_search_answer(store, method):
    before = (_dump(store.path), store.counts(), store.search_symbols("parse", limit=None, method=method))
    store.replace_docs(_DOCS, _MENTIONS, _UNRESOLVED)
    after = (_dump(store.path), store.counts(), store.search_symbols("parse", limit=None, method=method))
    assert after == before


def test_removing_or_replacing_a_source_file_leaves_the_doc_tables(store):
    store.replace_docs(_DOCS, _MENTIONS, _UNRESOLVED)
    before = (store.doc_files(), store.doc_mentions(), store.unresolved_mentions())
    store.remove_file("pkg/parser.py")
    store.replace_file(_record("pkg/cli.py"), [], [])
    assert (store.doc_files(), store.doc_mentions(), store.unresolved_mentions()) == before


def test_doc_tables_survive_reopening_the_store(tmp_path):
    path = tmp_path / "g.sqlite"
    with GraphStore(path) as first:
        first.replace_docs(_DOCS, _MENTIONS, _UNRESOLVED)
        written = (first.doc_files(), first.doc_mentions(), first.unresolved_mentions())
    with GraphStore(path) as second:
        assert (second.doc_files(), second.doc_mentions(), second.unresolved_mentions()) == written
