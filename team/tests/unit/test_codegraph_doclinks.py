"""
test_codegraph_doclinks.py
==========================
Unit tests for pgai_agent_kanban.codegraph.doclinks — which Markdown docs name
a definition or a file in the graph, and which paths they name that are gone:

  - A doc file is a listed path matching doc_paths and not doc_exclude, with
    '*' matching across '/' and case counting. With the defaults the pydocs
    fixture's CHANGELOG.md and release-notes/notes.md are not selected;
    doc_exclude takes a doc and its mentions out; doc_links = false selects
    nothing. A doc over 1 MiB is skipped and counted without being opened;
    one of exactly 1 MiB is read. A symlink and a path leaving the root are
    not read; a doc that cannot be read raises DocLinkError naming it.
  - Code text is the inside of code spans and fenced blocks only: span runs
    of any length, spans across lines at the right line, unmatched and
    escaped backticks, backtick and tilde fences, info strings, unclosed
    fences. Tokens drop a leading './' and a trailing '.', and a token
    starting with '/', '~' or '$' is ignored.
  - On the pydocs fixture, docs/guide.md names a function by qualified name,
    a script by root-relative path, a script by a directory-boundary suffix,
    a file by unique base name and a function by unique bare name inside a
    fenced block: one mention each at its line. docs/prose.md names the same
    things in prose: none. docs/edge-cases.md's shared bare name, shared base
    name, three-letter name and '/' and '~' paths give nothing; its './' and
    trailing-'.' tokens give one mention each.
  - docs/paths.md's scripts/gone.sh is one unresolved mention; with
    team/scripts/gone.sh added it is a mention of that script's node; a path
    with an extension no indexed file has is neither. A path written after a
    shell variable ('$KANBAN_ROOT/bin/x.sh') is not unresolved; the same path
    written bare is. A path in the listing
    that is not indexed is neither. A token naming one thing by one rule and
    another by a second rule is not recorded.
  - The same inputs give the same sorted result, whatever order they come in,
    and a result holds paths, lines, hashes, tokens and targets only.

Each checkout is a copy of team/tests/fixtures/codegraph/pydocs in tmp_path,
cold-built into a throwaway kanban root under tmp_path for its indexed files
and nodes.
"""

from __future__ import annotations

import builtins
import dataclasses
import hashlib
import os
import pathlib
import shutil

import pytest

from pgai_agent_kanban.codegraph import builder, doclinks
from pgai_agent_kanban.codegraph.census import DocLinkSettings
from pgai_agent_kanban.codegraph.model import FileRecord, Node, NodeKind
from pgai_agent_kanban.codegraph.store import GraphStore

_FIXTURE = pathlib.Path(__file__).resolve().parents[1] / "fixtures" / "codegraph" / "pydocs"
_PROJECT = "sample"
_DEFAULTS = DocLinkSettings()


@pytest.fixture(autouse=True)
def _sandbox(monkeypatch, tmp_path):
    """Point the builder at a throwaway kanban root, and keep git from finding a repository above tmp_path."""
    kanban = tmp_path / "kanban"
    (kanban / "projects" / _PROJECT).mkdir(parents=True)
    monkeypatch.setenv("KANBAN_ROOT", str(kanban))
    monkeypatch.setenv("PGAI_AGENT_KANBAN_ROOT_PATH", str(kanban))
    monkeypatch.delenv("PGAI_PROJECT_ROOT", raising=False)
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))


@dataclasses.dataclass
class _Built:
    """A built copy of the fixture: its root, listing, indexed files and nodes."""

    root: pathlib.Path
    listing: tuple[str, ...]
    files: list[FileRecord]
    nodes: list[Node]

    def link(self, settings: DocLinkSettings = _DEFAULTS) -> doclinks.DocLinks:
        return doclinks.link_docs(self.root, self.listing, self.files, self.nodes, settings)


def _copy(tmp_path: pathlib.Path, name: str = "pydocs") -> pathlib.Path:
    root = tmp_path / name
    shutil.copytree(_FIXTURE, root)
    return root


def _build(tmp_path: pathlib.Path, root: pathlib.Path) -> _Built:
    result = builder.cold_build(_PROJECT, root, kanban_root=tmp_path / "kanban")
    assert result.built, result
    with GraphStore(result.graph) as store:
        files, nodes = store.files(), store.nodes()
    return _Built(root, builder.list_files(root).paths, files, nodes)


@pytest.fixture
def pydocs(tmp_path) -> _Built:
    """The pydocs fixture, copied and built."""
    return _build(tmp_path, _copy(tmp_path))


def _mentions(links: doclinks.DocLinks, doc: str) -> list[tuple[int, str, str, str, int]]:
    return [(m.line, m.token, m.target, m.target_file, m.target_line) for m in links.mentions if m.doc == doc]


def _unresolved(links: doclinks.DocLinks, doc: str) -> list[tuple[int, str]]:
    return [(u.line, u.path) for u in links.unresolved if u.doc == doc]


# -- doc files ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("path", "doc_paths", "doc_exclude", "expected"),
    [
        ("README.md", ("*.md",), (), True),
        ("docs/deep/guide.md", ("*.md",), (), True),
        ("docs/guide.MD", ("*.md",), (), False),
        ("docs/notes.txt", ("*.md",), (), False),
        ("docs/deep/guide.md", ("*.md",), ("docs/*",), False),
        ("CHANGELOG.md", _DEFAULTS.doc_paths, _DEFAULTS.doc_exclude, False),
        ("release-notes/notes.md", _DEFAULTS.doc_paths, _DEFAULTS.doc_exclude, False),
        ("release-notes/deep/notes.md", _DEFAULTS.doc_paths, _DEFAULTS.doc_exclude, False),
        ("docs/CHANGELOG.md", _DEFAULTS.doc_paths, _DEFAULTS.doc_exclude, True),
        ("guide.txt", ("*.md", "*.txt"), (), True),
    ],
)
def test_a_doc_path_matches_doc_paths_and_not_doc_exclude_with_star_crossing_slashes(
    path, doc_paths, doc_exclude, expected
):
    settings = DocLinkSettings(doc_paths=doc_paths, doc_exclude=doc_exclude)
    assert doclinks.is_doc_path(path, settings) is expected


def test_the_defaults_select_the_fixture_docs_but_not_the_changelog_or_release_notes(pydocs):
    links = pydocs.link()
    assert [doc.path for doc in links.docs] == [
        "README.md",
        "docs/edge-cases.md",
        "docs/guide.md",
        "docs/paths.md",
        "docs/prose.md",
    ]
    assert {"CHANGELOG.md", "release-notes/notes.md"} <= set(pydocs.listing)
    assert not {m.doc for m in links.mentions} & {"CHANGELOG.md", "release-notes/notes.md"}
    assert links.skipped == ()


def test_each_doc_records_the_sha256_and_line_count_of_its_bytes(pydocs):
    for doc in pydocs.link().docs:
        data = (pydocs.root / doc.path).read_bytes()
        assert doc.sha256 == hashlib.sha256(data).hexdigest()
        assert doc.lines == data.count(b"\n")


def test_doc_exclude_takes_a_doc_and_its_mentions_out(pydocs):
    links = pydocs.link(DocLinkSettings(doc_exclude=("docs/guide.md",)))
    assert "docs/guide.md" not in [doc.path for doc in links.docs]
    assert _mentions(links, "docs/guide.md") == []
    assert "CHANGELOG.md" in [doc.path for doc in links.docs]


def test_doc_links_off_selects_and_reads_nothing(pydocs, monkeypatch):
    monkeypatch.setattr(doclinks, "open", _refusing_open(set()), raising=False)
    assert pydocs.link(DocLinkSettings(doc_links=False)) == doclinks.DocLinks()
    assert doclinks.select_docs(pydocs.listing, DocLinkSettings(doc_links=False)) == []


def _refusing_open(refused: set[str]):
    """An ``open`` that raises for any file whose name is in *refused* (every file when it is empty)."""

    def _open(file, *args, **kwargs):
        if not refused or os.path.basename(os.fspath(file)) in refused:
            raise AssertionError(f"{file} was opened")
        return builtins.open(file, *args, **kwargs)

    return _open


def test_a_doc_over_one_mebibyte_is_skipped_and_counted_without_being_opened(tmp_path, monkeypatch):
    root = _copy(tmp_path)
    big = "Run `tools/deploy.sh`.\n" + "x" * doclinks.MAX_DOC_BYTES
    (root / "docs" / "big.md").write_text(big, encoding="utf-8")
    (root / "docs" / "edge.md").write_bytes(b"`tools/deploy.sh`\n".ljust(doclinks.MAX_DOC_BYTES, b"y"))
    built = _build(tmp_path, root)
    monkeypatch.setattr(doclinks, "open", _refusing_open({"big.md"}), raising=False)
    links = built.link()
    assert links.skipped == ("docs/big.md",)
    assert "docs/big.md" not in [doc.path for doc in links.docs]
    assert _mentions(links, "docs/big.md") == []
    assert "docs/edge.md" in [doc.path for doc in links.docs]
    assert _mentions(links, "docs/edge.md") == [(1, "tools/deploy.sh", "tools/deploy.sh", "tools/deploy.sh", 1)]


def test_a_symlinked_doc_and_a_path_leaving_the_root_are_not_read(pydocs, tmp_path):
    outside = tmp_path / "outside.md"
    outside.write_text("`tools/deploy.sh`\n", encoding="utf-8")
    (pydocs.root / "docs" / "linked.md").symlink_to(outside)
    listing = (*pydocs.listing, "docs/linked.md", "../outside.md")
    links = doclinks.link_docs(pydocs.root, listing, pydocs.files, pydocs.nodes, _DEFAULTS)
    paths = [doc.path for doc in links.docs]
    assert "docs/linked.md" not in paths and "../outside.md" not in paths


def test_a_doc_that_cannot_be_read_raises_doc_link_error_naming_it(pydocs, monkeypatch):
    def _open(file, *args, **kwargs):
        if os.path.basename(os.fspath(file)) == "paths.md":
            raise PermissionError(13, "Permission denied", os.fspath(file))
        return builtins.open(file, *args, **kwargs)

    monkeypatch.setattr(doclinks, "open", _open, raising=False)
    with pytest.raises(doclinks.DocLinkError) as caught:
        pydocs.link()
    assert caught.value.reason == "doc file docs/paths.md could not be read: Permission denied"


def test_a_doc_gone_since_the_listing_is_not_a_doc(pydocs):
    (pydocs.root / "docs" / "paths.md").unlink()
    links = pydocs.link()
    assert "docs/paths.md" not in [doc.path for doc in links.docs]
    assert _unresolved(links, "docs/paths.md") == []


# -- code text and tokens ----------------------------------------------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("plain prose only\n", []),
        ("one `span` here\n", [(1, "span")]),
        ("``a `tick` inside``\n", [(1, "a `tick` inside")]),
        ("two `a` and `b`\n", [(1, "a"), (1, "b")]),
        ("starts `on one\nline and ends` on the next\n", [(1, "on one"), (2, "line and ends")]),
        ("`open\n\nnever` closed across a blank line\n", []),
        ("an unmatched `` run then `real`\n", [(1, "real")]),
        ("an escaped \\`not code and `code`\n", [(1, "code")]),
        ("```bash\nrun x\n```\nafter `y`\n", [(2, "run x"), (4, "y")]),
        ("~~~\n`not a span` but code\n~~~\n", [(2, "`not a span` but code")]),
        ("````\n```\nstill code\n````\n", [(2, "```"), (3, "still code")]),
        ("```\nnever closed\n\nstill code\n", [(2, "never closed"), (3, ""), (4, "still code")]),
        ("```\nlast line\n", [(2, "last line")]),
        ("  ```\n  indented fence\n  ```\n", [(2, "  indented fence")]),
        ("```a`b`\nnot a fence, so prose\n", [(1, "b")]),
        ("line one\r\n`crlf`\r\n", [(2, "crlf")]),
    ],
)
def test_code_text_is_the_inside_of_code_spans_and_fenced_blocks(text, expected):
    assert list(doclinks.code_text(text)) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("`./tools/deploy.sh`", ["tools/deploy.sh"]),
        ("`././tools/deploy.sh`", ["tools/deploy.sh"]),
        ("`ops/backup.sh.`", ["ops/backup.sh"]),
        ("`/usr/local/bin/x.sh`", []),
        ("`~/bin/x.sh`", []),
        ("`~user`", []),
        ("`$KANBAN_ROOT/bin/run_report.sh`", []),
        ("`${KANBAN_ROOT}/bin/run_report.sh`", ["KANBAN_ROOT"]),
        ("`cd $HOME && ./tools/deploy.sh`", ["cd", "tools/deploy.sh"]),
        ("`./`", []),
        ("`...`", []),
        ("`lib/common.sh::greet`", ["lib/common.sh", "greet"]),
        ("`restock(levels, 12)`", ["restock", "levels", "12"]),
        ("`--dry-run`", ["--dry-run"]),
    ],
)
def test_tokens_drop_a_leading_dot_slash_and_a_trailing_dot_and_ignore_slash_tilde_and_dollar_starts(text, expected):
    assert [token for _, token in doclinks.tokens(text)] == expected


# -- mentions on the fixture -------------------------------------------------


def test_a_name_written_as_code_gives_one_mention_at_its_line(pydocs):
    assert _mentions(pydocs.link(), "docs/guide.md") == [
        (5, "inventory.pricing.discount", "inventory.pricing.discount", "inventory/pricing.py", 4),
        (7, "tools/deploy.sh", "tools/deploy.sh", "tools/deploy.sh", 1),
        (9, "bin/rotate_logs.sh", "ops/bin/rotate_logs.sh", "ops/bin/rotate_logs.sh", 1),
        (11, "backup.sh", "ops/backup.sh", "ops/backup.sh", 1),
        (16, "restock", "inventory.stock.restock", "inventory/stock.py", 4),
    ]


def test_the_same_names_in_prose_give_nothing(pydocs):
    links = pydocs.link()
    assert "docs/prose.md" in [doc.path for doc in links.docs]
    assert _mentions(links, "docs/prose.md") == []
    assert _unresolved(links, "docs/prose.md") == []


def test_shared_short_and_rooted_names_give_nothing_and_stripped_tokens_give_one_mention_each(pydocs):
    links = pydocs.link()
    assert _mentions(links, "docs/edge-cases.md") == [
        (19, "tools/deploy.sh", "tools/deploy.sh", "tools/deploy.sh", 1),
        (20, "ops/backup.sh", "ops/backup.sh", "ops/backup.sh", 1),
    ]
    assert _unresolved(links, "docs/edge-cases.md") == []


@pytest.mark.parametrize("token", ["tally", "helpers.sh", "tax", "stock.db"])
def test_a_token_naming_several_things_or_too_short_is_no_mention(pydocs, token):
    matcher = doclinks.DocMatcher(pydocs.files, pydocs.nodes, pydocs.listing)
    assert matcher.mention(token) is None
    assert matcher.unresolved(token) is False


@pytest.mark.parametrize(
    ("token", "target"),
    [
        ("inventory.pricing.tax", "inventory.pricing.tax"),
        ("inventory.stock.Ledger.tally", "inventory.stock.Ledger.tally"),
        ("lib/helpers.sh", "lib/helpers.sh"),
        ("tools/helpers.sh", "tools/helpers.sh"),
        ("inventory/stock.py", "inventory.stock"),
        ("stock.py", "inventory.stock"),
        ("test_stock.py", "tests.test_stock"),
        ("ship_release", "tools/deploy.sh::ship_release"),
        ("inventory", "inventory"),
    ],
)
def test_a_token_naming_exactly_one_thing_is_a_mention_of_it(pydocs, token, target):
    node = doclinks.DocMatcher(pydocs.files, pydocs.nodes, pydocs.listing).mention(token)
    assert node is not None and node.qualified_name == target


def test_a_token_one_rule_names_one_way_and_another_rule_another_way_is_no_mention():
    module = Node(NodeKind.MODULE, "config", "app.config", "app/config.py", 1, 3, "python")
    other = Node(NodeKind.FILE, "app.config", "etc/app.config", "etc/app.config", 1, 2, "ini")
    assert doclinks.DocMatcher(["app/config.py"], [module], ["app/config.py"]).mention("app.config") == module
    files = ["app/config.py", "etc/app.config"]
    assert doclinks.DocMatcher(files, [module, other], files).mention("app.config") is None


def test_an_external_name_is_never_a_mention():
    external = Node(NodeKind.EXTERNAL, "rsync_all", "rsync_all", "tools/run.sh", 4, 4, "bash")
    assert doclinks.DocMatcher(["tools/run.sh"], [external], ["tools/run.sh"]).mention("rsync_all") is None


# -- unresolved mentions -----------------------------------------------------


def test_a_path_no_listed_file_has_is_one_unresolved_mention_and_a_foreign_extension_is_neither(pydocs):
    links = pydocs.link()
    assert _unresolved(links, "docs/paths.md") == [(3, "scripts/gone.sh")]
    assert _mentions(links, "docs/paths.md") == []
    assert [(u.doc, u.path) for u in links.unresolved] == [("docs/paths.md", "scripts/gone.sh")]


def test_a_path_after_a_shell_variable_is_no_unresolved_mention_and_the_same_path_bare_still_is(tmp_path):
    root = _copy(tmp_path)
    (root / "docs" / "vars.md").write_text(
        "# Variables\n\nRun `$KANBAN_ROOT/bin/run_report.sh` nightly.\n\nOr `bin/run_report.sh` by hand.\n",
        encoding="utf-8",
    )
    links = _build(tmp_path, root).link()
    assert _unresolved(links, "docs/vars.md") == [(5, "bin/run_report.sh")]


def test_the_same_path_is_a_mention_once_an_indexed_file_ends_with_it(tmp_path):
    root = _copy(tmp_path)
    (root / "team" / "scripts").mkdir(parents=True)
    (root / "team" / "scripts" / "gone.sh").write_text("#!/usr/bin/env bash\necho synced\n", encoding="utf-8")
    links = _build(tmp_path, root).link()
    assert _mentions(links, "docs/paths.md") == [
        (3, "scripts/gone.sh", "team/scripts/gone.sh", "team/scripts/gone.sh", 1)
    ]
    assert _unresolved(links, "docs/paths.md") == []


@pytest.mark.parametrize(
    ("listing", "expected"),
    [
        ((), True),
        (("scripts/gone.sh",), False),
        (("vendor/scripts/gone.sh",), False),
        (("vendorscripts/gone.sh",), True),
    ],
)
def test_unresolved_checks_every_listed_file_by_equality_or_directory_boundary_suffix(listing, expected):
    files = ["tools/run.sh"]
    nodes = [Node(NodeKind.SCRIPT, "run.sh", "tools/run.sh", "tools/run.sh", 1, 2, "bash")]
    matcher = doclinks.DocMatcher(files, nodes, (*files, *listing))
    assert matcher.unresolved("scripts/gone.sh") is expected
    assert matcher.mention("scripts/gone.sh") is None


def test_a_listed_file_that_is_not_indexed_is_neither_a_mention_nor_unresolved(pydocs):
    matcher = doclinks.DocMatcher(pydocs.files, pydocs.nodes, (*pydocs.listing, "vendor/sync.sh"))
    assert matcher.mention("vendor/sync.sh") is None
    assert matcher.unresolved("vendor/sync.sh") is False


# -- determinism and what a result holds ----------------------------------------


def test_the_same_inputs_give_the_same_sorted_result_in_any_order(tmp_path):
    first = _build(tmp_path, _copy(tmp_path, "first"))
    second = _build(tmp_path, _copy(tmp_path, "second"))
    shuffled = doclinks.link_docs(
        second.root,
        tuple(reversed(second.listing)),
        list(reversed(second.files)),
        list(reversed(second.nodes)),
        _DEFAULTS,
    )
    links = first.link()
    assert links == first.link() == second.link() == shuffled
    assert list(links.docs) == sorted(links.docs, key=lambda d: d.path)
    assert list(links.mentions) == sorted(
        links.mentions, key=lambda m: (m.doc, m.line, m.token, m.target, m.target_file, m.target_line)
    )
    assert list(links.unresolved) == sorted(links.unresolved, key=lambda u: (u.doc, u.line, u.path))


def test_a_repeated_name_on_one_line_is_recorded_once(pydocs):
    (pydocs.root / "docs" / "twice.md").write_text("`tools/deploy.sh` or `tools/deploy.sh`\n", encoding="utf-8")
    links = doclinks.link_docs(pydocs.root, (*pydocs.listing, "docs/twice.md"), pydocs.files, pydocs.nodes, _DEFAULTS)
    assert _mentions(links, "docs/twice.md") == [(1, "tools/deploy.sh", "tools/deploy.sh", "tools/deploy.sh", 1)]


def test_a_result_holds_paths_lines_hashes_tokens_and_targets_only(pydocs):
    links = pydocs.link()
    for doc in links.docs:
        assert set(doc.to_dict()) == {"path", "sha256", "lines"}
    for mention in links.mentions:
        assert set(mention.to_dict()) == {"doc", "line", "token", "target", "target_file", "target_line"}
        assert mention.token in (pydocs.root / mention.doc).read_text(encoding="utf-8").splitlines()[mention.line - 1]
    for item in links.unresolved:
        assert set(item.to_dict()) == {"doc", "line", "path"}
