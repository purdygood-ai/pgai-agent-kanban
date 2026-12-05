"""
pgai_agent_kanban.codegraph — an index of a checkout's definitions and their relationships.

The code graph answers three questions faster than a tree scan: where a symbol is
defined, what calls it, and what it calls. It is built from a checkout root,
stored in a disposable per-root SQLite cache, and refuses to answer where the
languages it cannot read would make an empty answer misleading.

This package holds:

``model``       the records every other module passes around: :class:`~.model.Node`,
                :class:`~.model.Edge`, :class:`~.model.FileRecord`, the per-file
                :class:`~.model.Confidence`, the :class:`~.model.Census` and the
                :class:`~.model.GraphState`.
``extractors``  the :class:`~.extractors.base.Extractor` interface every language
                extractor implements and the :class:`~.extractors.base.ExtractorRegistry`
                that maps one file to at most one extractor by extension or shebang.
``store``       :class:`~.store.GraphStore`, the SQLite store (schema version 3) that
                every writer and reader of a graph goes through.
``rank``        :func:`~.rank.rank`: each node's PageRank-style rank over the graph's
                reference edges, computed once per build and stored with the node.
``builder``     :func:`~.builder.cold_build`, :func:`~.builder.refresh` and
                :func:`~.builder.rebuild`: a checkout root's graph in the per-project
                cache, with references resolved across files; :func:`~.builder.remove_root`
                and :func:`~.builder.sweep_missing_roots` take root caches out of it.
``query``       :func:`~.query.where`, :func:`~.query.callers`, :func:`~.query.callees`,
                :func:`~.query.file`, :func:`~.query.tests_for` and :func:`~.query.status`:
                one JSON-ready result per question, read from the cached graph.
``search``      :func:`~.search.search`: the definitions whose name or qualified name contains every
                word of a text, best first and cut at a limit, in the same result envelope.
``impact``      :func:`~.impact.impact`: the symbols a set of changed files changes, their
                callers to a depth, and the tests that cover them, in the same result envelope.
``repomap``     :func:`~.repomap.repo_map`: the root's most-referenced definitions by stored rank,
                grouped by file and cut at a line budget, in the same result envelope.
``pack``        :func:`~.pack.pack`: the context pack of named symbols and files -- each definition's
                signature, doc line, direct callers, callees and tests -- cut at a line budget by rank.
``changes``     :func:`~.changes.changed_since`: the files a checkout changed since a base and
                their changed line ranges, read from git, for impact given no list; the default
                base is the merge base with the project's RC branch, else its main branch.
``dispatch``    :func:`~.dispatch.prepare`: a root's graph built or refreshed within the
                build time box, its state, and the text a task prompt carries about it.
``ticket_names``  :func:`~.ticket_names.ticket_names`: the files under a root and the backticked
                identifiers a task README's ``## Inputs`` and ``## Required Output`` name, for the
                context pack a CODER prompt carries.
``targeted``    :func:`~.targeted.resolve`: ``{tests_for_changes}`` in a targeted test command
                replaced by the tests covering a checkout's changes, or removed when there are none.
``doclinks``    :func:`~.doclinks.link_docs`: a root's Markdown doc files, each one's hash and line count,
                the definitions and files its code text names and the paths it names that no file has.
``docs_for``    :func:`~.docs_for.docs_for`: the docs that mention a symbol, a file or a change, and the
                paths docs name that no file has, read from the doc tables in the same result envelope.

Everything here imports only the standard library.
"""
