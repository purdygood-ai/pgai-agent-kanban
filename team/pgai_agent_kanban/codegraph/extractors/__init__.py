"""
pgai_agent_kanban.codegraph.extractors — per-language readers and the registry that picks one per file.

``base`` holds the :class:`~.base.Extractor` interface, :class:`~.base.ExtractResult`,
and :class:`~.base.ExtractorRegistry` with the shared :data:`~.base.REGISTRY`.
Each language extractor is its own module here and registers itself into
:data:`~.base.REGISTRY` when imported; ``generic_treesitter`` registers one
extractor per tag query under ``queries/``.
"""
