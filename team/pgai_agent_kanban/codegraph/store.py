"""
store.py — the code graph's SQLite store, schema version 3.

A :class:`GraphStore` is opened at a path its caller passes. The parent
directory must already exist: choosing and creating the cache location is the
caller's job, never the store's. A new file gets the schema; an existing one
must carry schema version :data:`SCHEMA_VERSION` in ``meta``, else opening it
raises :class:`StoreSchemaError` — the cache is disposable, so the remedy is
to delete it and build again.

Schema v3
---------
``meta``    ``key``/``value`` text pairs: ``schema_version`` (``3``), ``search``
            (``fts5`` or ``like``) and whatever the builder records (the census).
``files``   one row per file seen: ``path`` (key), ``language``, ``sha256``,
            ``lines``, ``code_lines``, ``is_test``, plus ``extractor`` (NULL for an
            uncovered file) and ``confidence`` (``clean``, ``error-nodes(N)``,
            ``unparsed``).
``nodes``   ``id``, ``kind``, ``name``, ``qualified_name``, ``file``, ``line_start``,
            ``line_end``, ``language``, ``rank`` (see "Ranks"; ``0`` until ranked),
            ``signature`` and ``doc`` (empty when the extractor records neither);
            indexed on ``name``, ``qualified_name``, ``file`` and ``rank``.
``edges``   ``id``, ``source``, ``target``, ``kind``, ``line``, ``resolved``, ``file``
            (the path whose extraction produced the edge); indexed on ``source``,
            ``target`` and ``file``.
``node_search``  an FTS5 trigram index over ``nodes.name`` and
            ``nodes.qualified_name``, kept in step by triggers (an update of
            any other column leaves it alone). Created only when the host
            SQLite has FTS5 with the trigram tokenizer; ``meta.search`` records
            which.

The doc tables hold what the build's doc pass found in the checkout's
Markdown docs. They never hold document text, and ``files``, ``nodes`` and
``edges`` hold the same rows whether or not they are filled:

``doc_files``       one row per doc file read: ``path`` (key), ``sha256``, ``lines``.
``doc_mentions``    one row per mention: ``doc`` (the doc's path), ``line``, ``token``
                    (as written), and the definition it names as ``target`` (a
                    qualified name), ``target_file`` and ``target_line`` (its
                    ``line_start``); indexed on ``target`` and ``target_file``.
``doc_unresolved``  one row per unresolved mention: ``doc``, ``line``, ``path`` (as written).

Ranks
-----
``nodes.rank`` is the node's :mod:`~pgai_agent_kanban.codegraph.rank` score,
written whole by :meth:`GraphStore.set_ranks` once a build has settled the
graph. It is not part of :class:`~.model.Node`: a node read back carries its
signature and doc, and its rank is read through :meth:`GraphStore.ranks`.
:meth:`GraphStore.links` gives the edge counts the rank is computed from.

Symbol search
-------------
:meth:`GraphStore.search_symbols` matches nodes whose name or qualified name
contains the query, ignoring ASCII case. Two paths answer it — the FTS5 index
narrows the candidates, the ``LIKE`` path scans — and both apply the same
final predicate and ordering, so they return the same rows for the same query.
A query shorter than three characters always takes the ``LIKE`` path, because
the trigram index cannot match it.

Ownership
---------
A file path owns its ``files`` row, the nodes whose ``file`` is that path and
the edges whose ``file`` is that path. :meth:`GraphStore.remove_file` deletes
all three; :meth:`GraphStore.replace_file` swaps them in one transaction.

A doc path owns its ``doc_files`` row and the ``doc_mentions`` and
``doc_unresolved`` rows whose ``doc`` is that path. The doc tables are written
whole: :meth:`GraphStore.replace_docs` replaces all three in one transaction,
because a mention in an unchanged doc can appear or vanish when a source file
changes. :meth:`GraphStore.doc_files`, :meth:`GraphStore.doc_mentions` and
:meth:`GraphStore.unresolved_mentions` read them back ordered by doc path, line
and token. ``remove_file`` and ``replace_file`` never touch them.

Public API
----------
``GraphStore(path, *, fts=None, durable=True)``  open or create a store; also a context manager.
``SCHEMA_VERSION``                   the schema this module writes and reads.
``StoreSchemaError``                 an existing file that is not a store of ``SCHEMA_VERSION``.
``fts5_trigram_available(conn)``     whether a connection's SQLite can build the search index.
"""

from __future__ import annotations

import collections
import os
import pathlib
import sqlite3
from collections.abc import Iterable, Mapping
from types import TracebackType

from pgai_agent_kanban.codegraph.model import (
    Confidence,
    DocFile,
    DocMention,
    Edge,
    FileRecord,
    Node,
    UnresolvedMention,
)

__all__ = ["SCHEMA_VERSION", "SEARCH_FTS5", "SEARCH_LIKE", "GraphStore", "StoreSchemaError", "fts5_trigram_available"]

#: The schema version this module creates and accepts.
SCHEMA_VERSION = 3
#: ``meta.search`` value for a store with the FTS5 trigram index.
SEARCH_FTS5 = "fts5"
#: ``meta.search`` value for a store searched by ``LIKE`` alone.
SEARCH_LIKE = "like"

# The trigram tokenizer matches nothing shorter than this.
_TRIGRAM_MIN_CHARS = 3

_BASE_SCHEMA = """
CREATE TABLE meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE files (
    path       TEXT PRIMARY KEY,
    language   TEXT NOT NULL,
    sha256     TEXT NOT NULL,
    lines      INTEGER NOT NULL,
    code_lines INTEGER NOT NULL,
    is_test    INTEGER NOT NULL,
    extractor  TEXT,
    confidence TEXT NOT NULL
);
CREATE TABLE nodes (
    id             INTEGER PRIMARY KEY,
    kind           TEXT NOT NULL,
    name           TEXT NOT NULL,
    qualified_name TEXT NOT NULL,
    file           TEXT NOT NULL,
    line_start     INTEGER NOT NULL,
    line_end       INTEGER NOT NULL,
    language       TEXT NOT NULL,
    rank           REAL NOT NULL DEFAULT 0,
    signature      TEXT NOT NULL DEFAULT '',
    doc            TEXT NOT NULL DEFAULT ''
);
CREATE TABLE edges (
    id       INTEGER PRIMARY KEY,
    source   TEXT NOT NULL,
    target   TEXT NOT NULL,
    kind     TEXT NOT NULL,
    line     INTEGER NOT NULL,
    resolved INTEGER NOT NULL,
    file     TEXT NOT NULL
);
CREATE INDEX nodes_name ON nodes (name);
CREATE INDEX nodes_qualified_name ON nodes (qualified_name);
CREATE INDEX nodes_file ON nodes (file);
CREATE INDEX nodes_rank ON nodes (rank);
CREATE INDEX edges_source ON edges (source);
CREATE INDEX edges_target ON edges (target);
CREATE INDEX edges_file ON edges (file);
CREATE TABLE doc_files (
    path   TEXT PRIMARY KEY,
    sha256 TEXT NOT NULL,
    lines  INTEGER NOT NULL
);
CREATE TABLE doc_mentions (
    doc         TEXT NOT NULL,
    line        INTEGER NOT NULL,
    token       TEXT NOT NULL,
    target      TEXT NOT NULL,
    target_file TEXT NOT NULL,
    target_line INTEGER NOT NULL
);
CREATE TABLE doc_unresolved (
    doc  TEXT NOT NULL,
    line INTEGER NOT NULL,
    path TEXT NOT NULL
);
CREATE INDEX doc_mentions_target ON doc_mentions (target);
CREATE INDEX doc_mentions_target_file ON doc_mentions (target_file);
"""

_SEARCH_SCHEMA = """
CREATE VIRTUAL TABLE node_search USING fts5 (
    name, qualified_name, content='nodes', content_rowid='id', tokenize='trigram'
);
CREATE TRIGGER nodes_search_insert AFTER INSERT ON nodes BEGIN
    INSERT INTO node_search (rowid, name, qualified_name) VALUES (new.id, new.name, new.qualified_name);
END;
CREATE TRIGGER nodes_search_delete AFTER DELETE ON nodes BEGIN
    INSERT INTO node_search (node_search, rowid, name, qualified_name)
        VALUES ('delete', old.id, old.name, old.qualified_name);
END;
CREATE TRIGGER nodes_search_update AFTER UPDATE OF name, qualified_name ON nodes BEGIN
    INSERT INTO node_search (node_search, rowid, name, qualified_name)
        VALUES ('delete', old.id, old.name, old.qualified_name);
    INSERT INTO node_search (rowid, name, qualified_name) VALUES (new.id, new.name, new.qualified_name);
END;
"""

_NODE_COLUMNS = "kind, name, qualified_name, file, line_start, line_end, language, signature, doc"
_EDGE_COLUMNS = "source, target, kind, line, resolved, file"
_FILE_COLUMNS = "path, language, sha256, lines, code_lines, is_test, extractor, confidence"
_DOC_FILE_COLUMNS = "path, sha256, lines"
_DOC_MENTION_COLUMNS = "doc, line, token, target, target_file, target_line"
_DOC_UNRESOLVED_COLUMNS = "doc, line, path"

# The shared tail of both search paths: the same predicate and the same total
# order, so the two paths cannot disagree. Named parameters: contains, query,
# prefix, limit (the FTS path adds match).
_SEARCH_TAIL = """
    (n.name LIKE :contains ESCAPE '\\' OR n.qualified_name LIKE :contains ESCAPE '\\')
ORDER BY
    (n.qualified_name = :query) DESC,
    (lower(n.name) = lower(:query)) DESC,
    (n.name LIKE :prefix ESCAPE '\\') DESC,
    length(n.name), n.name, n.qualified_name, n.file, n.line_start, n.id
LIMIT :limit
"""
_SEARCH_LIKE_SQL = f"SELECT {_NODE_COLUMNS} FROM nodes AS n WHERE {_SEARCH_TAIL}"
_SEARCH_FTS_SQL = (
    f"SELECT {_NODE_COLUMNS} FROM nodes AS n WHERE n.id IN "
    f"(SELECT rowid FROM node_search WHERE node_search MATCH :match) AND {_SEARCH_TAIL}"
)


class StoreSchemaError(RuntimeError):
    """An existing file is not a code-graph store of :data:`SCHEMA_VERSION`.

    ``path`` is the file, ``found`` the version (or problem) read from it. The
    message carries the remedy: the store is a disposable cache, so delete it
    and build again.
    """

    def __init__(self, path: pathlib.Path, found: str) -> None:
        self.path = path
        self.found = found
        super().__init__(
            f"{path} is not a code-graph store of schema version {SCHEMA_VERSION} ({found}). "
            f"The store is a disposable cache: delete it (rm -f '{path}') and build the graph again."
        )


def fts5_trigram_available(conn: sqlite3.Connection) -> bool:
    """True when *conn*'s SQLite can create an FTS5 table with the trigram tokenizer."""
    try:
        conn.execute("CREATE VIRTUAL TABLE temp.codegraph_fts_probe USING fts5 (x, tokenize='trigram')")
    except sqlite3.OperationalError:
        return False
    conn.execute("DROP TABLE temp.codegraph_fts_probe")
    return True


def _escape_like(text: str) -> str:
    """*text* with LIKE wildcards and the escape character escaped by backslash."""
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _fts_phrase(text: str) -> str:
    """*text* as one quoted FTS5 phrase, so operators and punctuation inside it are literal."""
    return '"' + text.replace('"', '""') + '"'


def _mention_order(mention: DocMention) -> tuple[str, int, str, str, str, int]:
    """The order :meth:`GraphStore.doc_mentions` reads mentions back in."""
    return (mention.doc, mention.line, mention.token, mention.target, mention.target_file, mention.target_line)


def _node_from_row(row: sqlite3.Row) -> Node:
    return Node(
        kind=row["kind"],
        name=row["name"],
        qualified_name=row["qualified_name"],
        file=row["file"],
        line_start=row["line_start"],
        line_end=row["line_end"],
        language=row["language"],
        signature=row["signature"],
        doc=row["doc"],
    )


def _edge_from_row(row: sqlite3.Row) -> Edge:
    return Edge(
        source=row["source"],
        target=row["target"],
        kind=row["kind"],
        line=row["line"],
        resolved=bool(row["resolved"]),
        file=row["file"],
    )


def _file_from_row(row: sqlite3.Row) -> FileRecord:
    return FileRecord(
        path=row["path"],
        language=row["language"],
        sha256=row["sha256"],
        lines=row["lines"],
        code_lines=row["code_lines"],
        is_test=bool(row["is_test"]),
        extractor=row["extractor"],
        confidence=Confidence.parse(row["confidence"]),
    )


class GraphStore:
    """One code graph in one SQLite file. See the module docstring for the schema.

    ``fts`` applies only when the file is new: ``None`` builds the search index
    when the host SQLite supports it, ``True`` requires it, ``False`` never
    builds it. An existing store keeps the search mode it was created with.

    ``durable=False`` skips the disk sync after each transaction (SQLite's
    ``synchronous = OFF``) for this connection. It is for a store being
    filled in a scratch file that its writer syncs and renames into place
    once complete: a crash part-way can leave that scratch file unreadable.

    Raises:
        FileNotFoundError: the parent directory of *path* does not exist.
        StoreSchemaError: *path* exists but is not a code-graph store of :data:`SCHEMA_VERSION`.
        RuntimeError: ``fts=True`` on a host whose SQLite lacks FTS5 trigram support.
    """

    def __init__(self, path: str | os.PathLike[str], *, fts: bool | None = None, durable: bool = True) -> None:
        self.path = pathlib.Path(path)
        if not self.path.parent.is_dir():
            raise FileNotFoundError(
                f"code-graph store directory {self.path.parent} does not exist; "
                "the caller creates the cache directory before opening the store"
            )
        is_new = not self.path.exists() or self.path.stat().st_size == 0
        self._conn = sqlite3.connect(self.path)
        self._conn.row_factory = sqlite3.Row
        try:
            if not durable:
                self._conn.execute("PRAGMA synchronous = OFF")
            if is_new:
                self._search = self._create_schema(fts)
            else:
                self._search = self._check_schema()
        except BaseException:
            self._conn.close()
            raise

    # -- lifecycle ---------------------------------------------------------

    def close(self) -> None:
        """Close the connection. The store is unusable afterwards."""
        self._conn.close()

    def __enter__(self) -> GraphStore:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()

    def _create_schema(self, fts: bool | None) -> str:
        available = fts5_trigram_available(self._conn)
        if fts is True and not available:
            raise RuntimeError(
                f"SQLite {sqlite3.sqlite_version} at {self.path} lacks FTS5 with the trigram tokenizer; "
                "open the store with fts=None to fall back to LIKE search"
            )
        search = SEARCH_FTS5 if available and fts is not False else SEARCH_LIKE
        with self._conn:
            self._conn.executescript("BEGIN;" + _BASE_SCHEMA + (_SEARCH_SCHEMA if search == SEARCH_FTS5 else ""))
            self._conn.executemany(
                "INSERT INTO meta (key, value) VALUES (?, ?)",
                [("schema_version", str(SCHEMA_VERSION)), ("search", search)],
            )
        return search

    def _check_schema(self) -> str:
        try:
            rows = dict(self._conn.execute("SELECT key, value FROM meta").fetchall())
        except sqlite3.DatabaseError as exc:
            raise StoreSchemaError(self.path, f"unreadable: {exc}") from None
        version = rows.get("schema_version")
        if version != str(SCHEMA_VERSION):
            raise StoreSchemaError(self.path, f"found schema version {version or 'none'}")
        search = rows.get("search", SEARCH_LIKE)
        if search == SEARCH_FTS5 and not fts5_trigram_available(self._conn):
            raise StoreSchemaError(self.path, "built with an FTS5 index this host's SQLite cannot read")
        return search

    # -- meta ----------------------------------------------------------------

    @property
    def search_mode(self) -> str:
        """``fts5`` when the store carries the search index, ``like`` otherwise."""
        return self._search

    def schema_version(self) -> int:
        """The schema version recorded in ``meta``."""
        return int(self.get_meta("schema_version") or 0)

    def get_meta(self, key: str) -> str | None:
        """The ``meta`` value for *key*, or ``None`` when unset."""
        row = self._conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return None if row is None else row["value"]

    def set_meta(self, key: str, value: str) -> None:
        """Set ``meta`` *key* to *value*. ``schema_version`` and ``search`` are the store's own."""
        if key in {"schema_version", "search"}:
            raise ValueError(f"meta key {key!r} is maintained by the store and cannot be set")
        with self._conn:
            self._conn.execute(
                "INSERT INTO meta (key, value) VALUES (?, ?) ON CONFLICT (key) DO UPDATE SET value = excluded.value",
                (key, value),
            )

    # -- writing -------------------------------------------------------------

    def _put_file(self, record: FileRecord) -> None:
        self._conn.execute(
            f"INSERT OR REPLACE INTO files ({_FILE_COLUMNS}) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                record.path,
                record.language,
                record.sha256,
                record.lines,
                record.code_lines,
                int(record.is_test),
                record.extractor,
                str(record.confidence),
            ),
        )

    def _put_nodes(self, nodes: Iterable[Node]) -> None:
        self._conn.executemany(
            f"INSERT INTO nodes ({_NODE_COLUMNS}) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                (n.kind.value, n.name, n.qualified_name, n.file, n.line_start, n.line_end, n.language)
                + (n.signature, n.doc)
                for n in nodes
            ),
        )

    def _put_edges(self, edges: Iterable[Edge]) -> None:
        self._conn.executemany(
            f"INSERT INTO edges ({_EDGE_COLUMNS}) VALUES (?, ?, ?, ?, ?, ?)",
            ((e.source, e.target, e.kind.value, e.line, int(e.resolved), e.file) for e in edges),
        )

    def _delete_owned(self, path: str) -> tuple[int, int]:
        nodes = self._conn.execute("DELETE FROM nodes WHERE file = ?", (path,)).rowcount
        edges = self._conn.execute("DELETE FROM edges WHERE file = ?", (path,)).rowcount
        self._conn.execute("DELETE FROM files WHERE path = ?", (path,))
        return nodes, edges

    def put_file(self, record: FileRecord) -> None:
        """Insert *record*, replacing any record for the same path. Nodes and edges are untouched."""
        with self._conn:
            self._put_file(record)

    def add_nodes(self, nodes: Iterable[Node]) -> None:
        """Insert *nodes*."""
        with self._conn:
            self._put_nodes(nodes)

    def add_edges(self, edges: Iterable[Edge]) -> None:
        """Insert *edges*."""
        with self._conn:
            self._put_edges(edges)

    def remove_file(self, path: str) -> tuple[int, int]:
        """Delete everything *path* owns: its file record, its nodes and its edges.

        Returns ``(nodes_removed, edges_removed)``; a path the store does not
        hold removes nothing and returns ``(0, 0)``.
        """
        with self._conn:
            return self._delete_owned(path)

    def replace_file(self, record: FileRecord, nodes: Iterable[Node], edges: Iterable[Edge]) -> None:
        """Replace everything ``record.path`` owns with *record*, *nodes* and *edges*, in one transaction.

        Raises:
            ValueError: a node or edge names a different file than *record*;
                nothing is changed.
        """
        nodes = tuple(nodes)
        edges = tuple(edges)
        strays = sorted({item.file for item in (*nodes, *edges) if item.file != record.path})
        if strays:
            raise ValueError(
                f"replace_file({record.path!r}) was given nodes or edges owned by other files: {', '.join(strays)}"
            )
        with self._conn:
            self._delete_owned(record.path)
            self._put_file(record)
            self._put_nodes(nodes)
            self._put_edges(edges)

    def replace_docs(
        self,
        docs: Iterable[DocFile],
        mentions: Iterable[DocMention],
        unresolved: Iterable[UnresolvedMention],
    ) -> None:
        """Replace the three doc tables whole with *docs*, *mentions* and *unresolved*, in one transaction.

        Every earlier doc row goes, whatever its path; empty arguments leave
        the tables empty. Rows are written in the order the readers return
        them, so the same arguments always give the same tables.

        Raises:
            ValueError: two *docs* share a path, or a mention or unresolved
                mention names a doc not in *docs*; nothing is changed.
        """
        docs = sorted(docs, key=lambda d: d.path)
        mentions = sorted(mentions, key=_mention_order)
        unresolved = sorted(unresolved, key=lambda u: (u.doc, u.line, u.path))
        paths = [d.path for d in docs]
        repeated = sorted({path for path, count in collections.Counter(paths).items() if count > 1})
        if repeated:
            raise ValueError(f"replace_docs was given more than one doc file for: {', '.join(repeated)}")
        known = set(paths)
        strays = sorted({item.doc for item in (*mentions, *unresolved) if item.doc not in known})
        if strays:
            raise ValueError(
                f"replace_docs was given mentions of docs it was not given doc files for: {', '.join(strays)}"
            )
        with self._conn:
            for table in ("doc_files", "doc_mentions", "doc_unresolved"):
                self._conn.execute(f"DELETE FROM {table}")
            self._conn.executemany(
                f"INSERT INTO doc_files ({_DOC_FILE_COLUMNS}) VALUES (?, ?, ?)",
                ((d.path, d.sha256, d.lines) for d in docs),
            )
            self._conn.executemany(
                f"INSERT INTO doc_mentions ({_DOC_MENTION_COLUMNS}) VALUES (?, ?, ?, ?, ?, ?)",
                ((m.doc, m.line, m.token, m.target, m.target_file, m.target_line) for m in mentions),
            )
            self._conn.executemany(
                f"INSERT INTO doc_unresolved ({_DOC_UNRESOLVED_COLUMNS}) VALUES (?, ?, ?)",
                ((u.doc, u.line, u.path) for u in unresolved),
            )

    def set_ranks(self, ranks: Mapping[str, float]) -> None:
        """Store *ranks*, by qualified name, as every node's rank, in one transaction.

        Each node takes the rank of its qualified name; a node whose name
        *ranks* does not hold takes ``0``.
        """
        with self._conn:
            self._conn.execute("UPDATE nodes SET rank = 0")
            self._conn.executemany(
                "UPDATE nodes SET rank = ? WHERE qualified_name = ?", ((r, name) for name, r in ranks.items())
            )

    # -- reading -------------------------------------------------------------

    def qualified_names(self) -> list[str]:
        """Every distinct node qualified name, sorted."""
        return [r[0] for r in self._conn.execute("SELECT DISTINCT qualified_name FROM nodes ORDER BY qualified_name")]

    def links(self) -> list[tuple[str, str, str, int]]:
        """``(source, target, kind, count)``: how many edges of each kind run from each source to each target.

        In no set order. Counted in Python over one scan, which is several times
        faster than SQLite grouping the unindexed triple.
        """
        cursor = self._conn.cursor()
        cursor.row_factory = None  # plain tuples, hashable as counter keys
        counts = collections.Counter(cursor.execute("SELECT source, target, kind FROM edges"))
        return [(source, target, kind, count) for (source, target, kind), count in counts.items()]

    def ranks(self) -> list[tuple[str, float]]:
        """``(qualified_name, rank)`` for each distinct qualified name, highest rank first, ties by name."""
        rows = self._conn.execute(
            "SELECT DISTINCT qualified_name, rank FROM nodes ORDER BY rank DESC, qualified_name"
        )
        return [(r[0], r[1]) for r in rows]

    def get_file(self, path: str) -> FileRecord | None:
        """The file record for *path*, or ``None`` when the store does not hold it."""
        row = self._conn.execute(f"SELECT {_FILE_COLUMNS} FROM files WHERE path = ?", (path,)).fetchone()
        return None if row is None else _file_from_row(row)

    def files(self) -> list[FileRecord]:
        """Every file record, ordered by path."""
        return [_file_from_row(r) for r in self._conn.execute(f"SELECT {_FILE_COLUMNS} FROM files ORDER BY path")]

    def nodes(self, file: str | None = None) -> list[Node]:
        """Every node, or only those *file* owns; ordered by file, start line and insertion."""
        sql = f"SELECT {_NODE_COLUMNS} FROM nodes"
        params: tuple[str, ...] = ()
        if file is not None:
            sql += " WHERE file = ?"
            params = (file,)
        return [_node_from_row(r) for r in self._conn.execute(sql + " ORDER BY file, line_start, id", params)]

    def edges(self, file: str | None = None) -> list[Edge]:
        """Every edge, or only those *file* owns; ordered by file, line and insertion."""
        sql = f"SELECT {_EDGE_COLUMNS} FROM edges"
        params: tuple[str, ...] = ()
        if file is not None:
            sql += " WHERE file = ?"
            params = (file,)
        return [_edge_from_row(r) for r in self._conn.execute(sql + " ORDER BY file, line, id", params)]

    def find_nodes(self, symbol: str) -> list[Node]:
        """Nodes whose name or qualified name is exactly *symbol*, ordered by file and line."""
        rows = self._conn.execute(
            f"SELECT {_NODE_COLUMNS} FROM nodes WHERE name = ? OR qualified_name = ? ORDER BY file, line_start, id",
            (symbol, symbol),
        )
        return [_node_from_row(r) for r in rows]

    def edges_from(self, source: str) -> list[Edge]:
        """Edges whose source is the qualified name *source*, ordered by file and line."""
        rows = self._conn.execute(
            f"SELECT {_EDGE_COLUMNS} FROM edges WHERE source = ? ORDER BY file, line, id", (source,)
        )
        return [_edge_from_row(r) for r in rows]

    def edges_to(self, target: str) -> list[Edge]:
        """Edges whose target is the qualified name *target*, ordered by file and line."""
        rows = self._conn.execute(
            f"SELECT {_EDGE_COLUMNS} FROM edges WHERE target = ? ORDER BY file, line, id", (target,)
        )
        return [_edge_from_row(r) for r in rows]

    def edges_under(self, prefix: str) -> list[Edge]:
        """Edges whose target is the qualified name *prefix* or a name inside it (``prefix.rest``), by file and line."""
        # "/" is the character after ".", so the range holds exactly the targets that start with "prefix.".
        rows = self._conn.execute(
            f"SELECT {_EDGE_COLUMNS} FROM edges WHERE target = ? OR (target >= ? AND target < ?) "
            "ORDER BY file, line, id",
            (prefix, f"{prefix}.", f"{prefix}/"),
        )
        return [_edge_from_row(r) for r in rows]

    def counts(self) -> dict[str, int]:
        """``{"files": N, "nodes": N, "edges": N}``."""
        return {
            table: self._conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
            for table in ("files", "nodes", "edges")
        }

    def doc_files(self) -> list[DocFile]:
        """Every doc file, ordered by path."""
        rows = self._conn.execute(f"SELECT {_DOC_FILE_COLUMNS} FROM doc_files ORDER BY path")
        return [DocFile(path=r["path"], sha256=r["sha256"], lines=r["lines"]) for r in rows]

    def doc_mentions(self) -> list[DocMention]:
        """Every mention, ordered by doc path, line and token, then by the definition it names."""
        rows = self._conn.execute(
            f"SELECT {_DOC_MENTION_COLUMNS} FROM doc_mentions "
            "ORDER BY doc, line, token, target, target_file, target_line, rowid"
        )
        return [
            DocMention(
                doc=r["doc"],
                line=r["line"],
                token=r["token"],
                target=r["target"],
                target_file=r["target_file"],
                target_line=r["target_line"],
            )
            for r in rows
        ]

    def unresolved_mentions(self) -> list[UnresolvedMention]:
        """Every unresolved mention, ordered by doc path, line and the path as written."""
        rows = self._conn.execute(
            f"SELECT {_DOC_UNRESOLVED_COLUMNS} FROM doc_unresolved ORDER BY doc, line, path, rowid"
        )
        return [UnresolvedMention(doc=r["doc"], line=r["line"], path=r["path"]) for r in rows]

    def doc_counts(self) -> dict[str, int]:
        """``{"doc_files": N, "doc_mentions": N, "doc_unresolved": N}``."""
        return {
            table: self._conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
            for table in ("doc_files", "doc_mentions", "doc_unresolved")
        }

    def search_symbols(self, query: str, *, limit: int | None = 50, method: str | None = None) -> list[Node]:
        """Nodes whose name or qualified name contains *query*, ignoring ASCII case.

        Ordered best first: an exact qualified name, an exact name, a name that
        starts with *query*, then shorter names, then by name, qualified name,
        file and line. ``limit`` caps the result; ``None`` returns every match.

        ``method`` picks the path: ``None`` uses the store's search mode,
        ``"fts5"`` the search index, ``"like"`` a scan. Both paths return the
        same rows. A query shorter than three characters always scans. A blank
        query matches nothing.

        Raises:
            ValueError: ``method`` is not ``None``, ``"fts5"`` or ``"like"``, or
                is ``"fts5"`` on a store without the search index.
        """
        if method not in (None, SEARCH_FTS5, SEARCH_LIKE):
            raise ValueError(f"search method {method!r} is not one of: {SEARCH_FTS5}, {SEARCH_LIKE}")
        if method == SEARCH_FTS5 and self._search != SEARCH_FTS5:
            raise ValueError(f"store {self.path} has no FTS5 search index; search it with method='like'")
        query = query.strip()
        if not query:
            return []
        escaped = _escape_like(query)
        params = {
            "contains": f"%{escaped}%",
            "prefix": f"{escaped}%",
            "query": query,
            "limit": -1 if limit is None else limit,
        }
        use_fts = (method or self._search) == SEARCH_FTS5 and len(query) >= _TRIGRAM_MIN_CHARS
        if use_fts:
            params["match"] = _fts_phrase(query)
            rows = self._conn.execute(_SEARCH_FTS_SQL, params)
        else:
            rows = self._conn.execute(_SEARCH_LIKE_SQL, params)
        return [_node_from_row(r) for r in rows]
