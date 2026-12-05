"""
base.py — the extractor interface and the registry that maps a file to one extractor.

An extractor reads one file and returns what it defines and references::

    extract(path, data) -> ExtractResult(nodes, edges, diagnostics)

``path`` is the file's path relative to the checkout root (``/`` separators)
and ``data`` its raw bytes. An extractor never reads the filesystem itself and
never raises on malformed source: what it cannot read becomes diagnostics and a
lower :class:`~pgai_agent_kanban.codegraph.model.Confidence`.

The registry
------------
An :class:`ExtractorRegistry` maps a file to at most one extractor, by the
file's extension first and, when the extension names no language, by the
interpreter its ``#!`` line names. Each extension and each interpreter belongs
to one extractor; registering a second claim on either is refused.

A *fallback* extractor (``fallback = True``) is the exception: it claims only
what no other extractor claims, and a non-fallback extractor registering a claim
a fallback holds takes it over. That is how the bash pattern extractor covers
bash until a parser-backed bash extractor registers.

Interpreter names are compared after dropping the directory, any ``env``
wrapper with its flags and assignments, and a trailing version:
``#!/usr/bin/env -S python3.12 -u`` names ``python``.

:meth:`ExtractorRegistry.classify` reports a file no extractor claims as
uncovered together with its language, read from :data:`EXTENSION_LANGUAGES`
and :data:`INTERPRETER_LANGUAGES`. A file whose language neither table knows
(a document, a data file) is not source: it is neither covered nor uncovered.

:data:`REGISTRY` is the registry the builder uses; extractor modules add
themselves to it when imported. A project's own extractors never register
into it: :mod:`.plugins` registers them into a :meth:`~ExtractorRegistry.copy`
made for one build (:meth:`~ExtractorRegistry.holders` names the claims a
shipped extractor already holds).

Loading the extractors
----------------------
:func:`load_extractors` imports every module :data:`EXTRACTOR_MODULES` names,
in order, so each registers. A module may need a library outside the standard
library — the tree-sitter bash extractor needs ``tree_sitter`` and
``tree_sitter_bash``, the generic tree-sitter extractor ``tree_sitter`` and the
optional ``tree_sitter_language_pack``. When one of those will not import — it
is missing, or it is present and raises :class:`ImportError` while importing,
named or not — that module registers nothing and its languages stay with the
fallback extractor that claims them (bash stays with the pattern extractor, and
its files record the extraction mode ``patterns``), or uncovered when none does
(every language the generic extractor has a query for);
:func:`load_extractors` returns the reason. Any other import failure is a
broken extractor module and propagates.

:func:`skipped_language_reasons` turns those skips into the languages they
leave uncovered and why, for the census: with the generic extractor skipped,
every language with a query file in :data:`QUERY_DIR` is uncovered because the
``language pack not installed``. It reads the query file names alone, so it
needs neither library. A language no shipped query covers is not named.

Public API
----------
``ExtractResult``                    What one extraction returns.
``Extractor``                        The interface every extractor implements.
``ExtractorRegistry``                Extension and shebang lookup; ``register``, ``lookup``, ``classify``,
                                     ``copy``, ``restore``, ``claims``, ``holders``.
``Classification``                   One file's language and the extractor that claims it, if any.
``EXTENSION_LANGUAGES``              Known source extensions and their languages.
``INTERPRETER_LANGUAGES``            Known shebang interpreters and their languages.
``REGISTRY``                         The shared registry.
``EXTRACTOR_MODULES``                The extractor modules and the libraries each needs.
``load_extractors()``                Import them; the ones skipped for a missing library, with why.
``QUERY_DIR``                        The generic extractor's tag queries, one ``<language>.scm`` each.
``LANGUAGE_PACK_NOT_INSTALLED``      Why a query language is uncovered when the generic extractor is skipped.
``query_languages(query_dir)``       The languages with a query file.
``skipped_language_reasons(skipped)``  The languages skipped modules leave uncovered, with why.
``shebang_interpreter(data)``        The normalised interpreter a ``#!`` line names, or ``None``.
``normalise_interpreter(name)``      An interpreter name in the form the registry compares.
``line_count(data)``                 Lines in a file's content, as every extractor counts them.
"""

from __future__ import annotations

import abc
import dataclasses
import importlib
import os
import pathlib
import re
from collections.abc import Iterable, Mapping

from pgai_agent_kanban.codegraph.model import CLEAN, Confidence, Edge, Node

__all__ = [
    "EXTENSION_LANGUAGES",
    "INTERPRETER_LANGUAGES",
    "EXTRACTOR_MODULES",
    "LANGUAGE_PACK_NOT_INSTALLED",
    "QUERY_DIR",
    "REGISTRY",
    "Classification",
    "ExtractResult",
    "Extractor",
    "ExtractorRegistry",
    "line_count",
    "load_extractors",
    "normalise_interpreter",
    "query_languages",
    "shebang_interpreter",
    "skipped_language_reasons",
]

#: Source-file extensions (lower case, with the dot) and the language each names.
EXTENSION_LANGUAGES: Mapping[str, str] = {
    ".py": "python",
    ".pyi": "python",
    ".sh": "bash",
    ".bash": "bash",
    ".zsh": "zsh",
    ".ksh": "ksh",
    ".js": "javascript",
    ".mjs": "javascript",
    ".cjs": "javascript",
    ".jsx": "javascript",
    ".ts": "typescript",
    ".tsx": "typescript",
    ".go": "go",
    ".rs": "rust",
    ".c": "c",
    ".h": "c",
    ".cc": "cpp",
    ".cpp": "cpp",
    ".cxx": "cpp",
    ".hh": "cpp",
    ".hpp": "cpp",
    ".hxx": "cpp",
    ".java": "java",
    ".kt": "kotlin",
    ".kts": "kotlin",
    ".scala": "scala",
    ".cs": "csharp",
    ".swift": "swift",
    ".rb": "ruby",
    ".pl": "perl",
    ".pm": "perl",
    ".php": "php",
    ".lua": "lua",
    ".r": "r",
    ".ex": "elixir",
    ".exs": "elixir",
    ".erl": "erlang",
    ".hs": "haskell",
    ".clj": "clojure",
    ".dart": "dart",
    ".ps1": "powershell",
}

#: Normalised shebang interpreters (see :func:`normalise_interpreter`) and the language each names.
INTERPRETER_LANGUAGES: Mapping[str, str] = {
    "python": "python",
    "bash": "bash",
    "sh": "bash",
    "dash": "bash",
    "zsh": "zsh",
    "ksh": "ksh",
    "node": "javascript",
    "nodejs": "javascript",
    "ruby": "ruby",
    "perl": "perl",
    "php": "php",
    "lua": "lua",
    "rscript": "r",
    "pwsh": "powershell",
}

# The longest first line read for a shebang; longer lines are cut, not refused.
_SHEBANG_MAX_BYTES = 512
_TRAILING_VERSION_RE = re.compile(r"[\d.]+$")


def normalise_interpreter(name: str) -> str:
    """*name* as the registry compares it: base name, lower case, trailing version dropped.

    ``/usr/bin/python3.12`` gives ``python``; ``bash`` stays ``bash``.
    """
    base = pathlib.PurePosixPath(name.strip()).name.lower()
    return _TRAILING_VERSION_RE.sub("", base) or base


def shebang_interpreter(data: bytes) -> str | None:
    """The normalised interpreter *data*'s ``#!`` line names, or ``None`` when it has none.

    An ``env`` wrapper is read past, with its flags (``-S``, ``-i``) and
    ``NAME=value`` assignments: ``#!/usr/bin/env -S bash -e`` names ``bash``.
    """
    first_line = data[:_SHEBANG_MAX_BYTES].split(b"\n", 1)[0]
    first_line = first_line.removeprefix(b"\xef\xbb\xbf")
    if not first_line.startswith(b"#!"):
        return None
    words = first_line[2:].decode("utf-8", errors="replace").split()
    if not words:
        return None
    if normalise_interpreter(words[0]) == "env":
        words = [word for word in words[1:] if not word.startswith("-") and "=" not in word]
        if not words:
            return None
    return normalise_interpreter(words[0])


def line_count(data: bytes) -> int:
    """Lines in *data*, counting a final line without a newline; at least 1.

    An extractor uses it for the line a file-level node ends on.
    """
    count = data.count(b"\n")
    if data and not data.endswith(b"\n"):
        count += 1
    return max(count, 1)


@dataclasses.dataclass(frozen=True)
class ExtractResult:
    """What one extraction returns.

    ``diagnostics`` are plain-language notes about what the extractor could
    not read; they never stop a build. ``confidence`` summarises them for the
    file record and defaults to ``clean``.

    ``uncovered_reason`` is set when the extractor could not read the file at
    all: for a cause outside the file, one that holds for every file it reads
    the same way (its grammar would not load, say), or because a parser that
    does not recover from errors rejected the file. The builder then counts
    the file as not indexed, its record naming no extractor, and gives the
    reason on its language's coverage entry. Empty for a file the extractor
    read, however badly.

    ``error_lines`` holds the first and last line (1-based, inclusive) of each
    region the extractor could not read with certainty, one per error region
    its ``error-nodes(N)`` confidence counts; the builder records them so a
    question can say an answer is incomplete when the subject's name sits in
    one. Empty for a clean file, and for an extractor that does not track them.
    """

    nodes: tuple[Node, ...] = ()
    edges: tuple[Edge, ...] = ()
    diagnostics: tuple[str, ...] = ()
    confidence: Confidence = CLEAN
    uncovered_reason: str = ""
    error_lines: tuple[tuple[int, int], ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "nodes", tuple(self.nodes))
        object.__setattr__(self, "edges", tuple(self.edges))
        object.__setattr__(self, "diagnostics", tuple(self.diagnostics))
        object.__setattr__(self, "error_lines", tuple((int(first), int(last)) for first, last in self.error_lines))


class Extractor(abc.ABC):
    """One language's reader. Subclasses set the class attributes and implement :meth:`extract`.

    ``name``          stable identifier recorded on every file the extractor reads.
    ``language``      the language it reads (``python``, ``bash``, ...).
    ``extensions``    the extensions it claims, with or without the leading dot.
    ``interpreters``  the shebang interpreters it claims, in any form
                      :func:`normalise_interpreter` accepts.
    ``fallback``      true for an extractor that yields each claim to a
                      non-fallback extractor (see :meth:`ExtractorRegistry.register`).
    """

    name: str = ""
    language: str = ""
    extensions: tuple[str, ...] = ()
    interpreters: tuple[str, ...] = ()
    fallback: bool = False

    @abc.abstractmethod
    def extract(self, path: str, data: bytes) -> ExtractResult:
        """Read *data*, the content of *path*, and return its nodes, edges and diagnostics."""


@dataclasses.dataclass(frozen=True)
class Classification:
    """One file's language and the extractor that claims it.

    ``language`` is ``None`` for a file that is not source. A source file with
    no ``extractor`` is uncovered.
    """

    path: str
    language: str | None
    extractor: Extractor | None

    @property
    def is_source(self) -> bool:
        """True when the file is in a language the census counts."""
        return self.language is not None

    @property
    def covered(self) -> bool:
        """True when an extractor claims the file."""
        return self.extractor is not None

    @property
    def uncovered(self) -> bool:
        """True for a source file no extractor claims."""
        return self.is_source and self.extractor is None


def _normalise_extension(extension: str) -> str:
    """*extension* in lower case with exactly one leading dot."""
    return "." + extension.strip().lower().lstrip(".")


class ExtractorRegistry:
    """Maps a file to the one extractor that claims its extension or shebang interpreter."""

    def __init__(self, extractors: Iterable[Extractor] = ()) -> None:
        self._by_extension: dict[str, Extractor] = {}
        self._by_interpreter: dict[str, Extractor] = {}
        for extractor in extractors:
            self.register(extractor)

    def register(self, extractor: Extractor) -> Extractor:
        """Add *extractor* under each extension and interpreter it claims, and return it.

        A claim a fallback extractor holds passes to a non-fallback *extractor*;
        a fallback *extractor* skips every claim another extractor already holds.

        Raises:
            ValueError: the extractor has no name, language or claim, or an
                extension or interpreter it claims is already claimed by a
                non-fallback extractor while *extractor* is not a fallback
                either. Nothing is registered in either case.
        """
        if not extractor.name or not extractor.language:
            raise ValueError(f"extractor {type(extractor).__name__} must set both name and language")
        extensions = [_normalise_extension(ext) for ext in extractor.extensions]
        interpreters = [normalise_interpreter(name) for name in extractor.interpreters]
        if not extensions and not interpreters:
            raise ValueError(f"extractor {extractor.name!r} claims no extension and no interpreter")
        claims = [("extension", self._by_extension, ext) for ext in extensions]
        claims += [("interpreter", self._by_interpreter, name) for name in interpreters]
        for what, table, key in claims:
            holder = table.get(key)
            if holder is not None and holder is not extractor and not (holder.fallback or extractor.fallback):
                raise ValueError(
                    f"{what} {key!r} is already claimed by extractor {holder.name!r}; "
                    f"extractor {extractor.name!r} cannot claim it too"
                )
        for _what, table, key in claims:
            holder = table.get(key)
            if holder is None or holder is extractor or (holder.fallback and not extractor.fallback):
                table[key] = extractor
        return extractor

    def copy(self) -> ExtractorRegistry:
        """A new registry holding the same claims; registering into either leaves the other as it was."""
        duplicate = ExtractorRegistry()
        duplicate.restore(self)
        return duplicate

    def restore(self, other: ExtractorRegistry) -> None:
        """Replace every claim this registry holds with the claims *other* holds."""
        self._by_extension = dict(other._by_extension)
        self._by_interpreter = dict(other._by_interpreter)

    def claims(self) -> tuple[tuple[str, str, Extractor], ...]:
        """Every claim as ``(what, key, holder)``: ``extension`` claims, then ``interpreter`` ones, each by key."""
        return tuple(
            [("extension", key, holder) for key, holder in sorted(self._by_extension.items())]
            + [("interpreter", key, holder) for key, holder in sorted(self._by_interpreter.items())]
        )

    def holders(self, extractor: Extractor) -> tuple[tuple[str, str, Extractor], ...]:
        """Each claim of *extractor* another registered extractor already holds, as ``(what, key, holder)``."""
        wanted = [("extension", self._by_extension, _normalise_extension(ext)) for ext in extractor.extensions]
        wanted += [
            ("interpreter", self._by_interpreter, normalise_interpreter(name)) for name in extractor.interpreters
        ]
        held = []
        for what, table, key in wanted:
            holder = table.get(key)
            if holder is not None and holder is not extractor:
                held.append((what, key, holder))
        return tuple(held)

    def extractors(self) -> tuple[Extractor, ...]:
        """Every registered extractor, once each, in registration order."""
        seen: dict[int, Extractor] = {}
        for extractor in [*self._by_extension.values(), *self._by_interpreter.values()]:
            seen.setdefault(id(extractor), extractor)
        return tuple(seen.values())

    def classify(self, path: str, data: bytes = b"") -> Classification:
        """The language of *path* and the extractor that claims it.

        The extension decides when it is registered or names a known language;
        otherwise the ``#!`` line at the start of *data* decides.
        """
        extension = pathlib.PurePosixPath(path).suffix.lower()
        if extension:
            extractor = self._by_extension.get(extension)
            if extractor is not None:
                return Classification(path, extractor.language, extractor)
            language = EXTENSION_LANGUAGES.get(extension)
            if language is not None:
                return Classification(path, language, None)
        interpreter = shebang_interpreter(data)
        if interpreter is None:
            return Classification(path, None, None)
        extractor = self._by_interpreter.get(interpreter)
        if extractor is not None:
            return Classification(path, extractor.language, extractor)
        return Classification(path, INTERPRETER_LANGUAGES.get(interpreter), None)

    def lookup(self, path: str, data: bytes = b"") -> Extractor | None:
        """The extractor that claims *path*, or ``None`` when none does."""
        return self.classify(path, data).extractor


#: The registry the builder reads. Extractor modules register into it when imported.
REGISTRY = ExtractorRegistry()

_GENERIC_MODULE = "pgai_agent_kanban.codegraph.extractors.generic_treesitter"

#: Each extractor module :func:`load_extractors` imports, in order, with the top-level
#: names of the libraries outside the standard library it needs (empty: none).
EXTRACTOR_MODULES: tuple[tuple[str, frozenset[str]], ...] = (
    ("pgai_agent_kanban.codegraph.extractors.python_ast", frozenset()),
    ("pgai_agent_kanban.codegraph.extractors.bash_patterns", frozenset()),
    ("pgai_agent_kanban.codegraph.extractors.bash_treesitter", frozenset({"tree_sitter", "tree_sitter_bash"})),
    (_GENERIC_MODULE, frozenset({"tree_sitter", "tree_sitter_language_pack"})),
)

#: The directory holding the generic tree-sitter extractor's tag queries, one ``<language>.scm`` per language.
QUERY_DIR = pathlib.Path(__file__).resolve().with_name("queries")

#: Why a language with a shipped query file is uncovered when the generic extractor was skipped.
LANGUAGE_PACK_NOT_INSTALLED = "language pack not installed"


def load_extractors(modules: Iterable[tuple[str, Iterable[str]]] = EXTRACTOR_MODULES) -> dict[str, str]:
    """Import each of *modules* so it registers into :data:`REGISTRY`; safe to call again.

    Returns the modules that registered nothing because a library they need
    would not import, each with a plain-language reason (:func:`_skip_reason`)
    saying what becomes of the files the module would claim: they stay with
    whatever fallback extractor claims them, or, for the generic tree-sitter
    module, whose languages no fallback reads, they are not read at all. A
    need that is missing and
    one that is present but raises :class:`ImportError` while importing, with
    or without a ``name``, are both a need that would not import.

    Raises:
        ImportError: a module failed to import for any other reason — it is
            missing, or something it imports that it does not declare as a
            need is. That is a defect in the module, never a fallback.
    """
    skipped: dict[str, str] = {}
    for module, needs in modules:
        try:
            importlib.import_module(module)
        except ImportError as exc:
            missing = _failed_need(exc, frozenset(needs))
            if missing is None:
                raise
            skipped[module] = _skip_reason(module, missing, exc)
    return skipped


def _skip_reason(module: str, missing: str, exc: ImportError) -> str:
    """Why *module* registered nothing, and what becomes of the files it would claim.

    The generic tree-sitter module's languages (one per query file in
    :data:`QUERY_DIR`) have no fallback extractor, so its reason names them as
    not read; every other module's files stay with their fallback extractor.
    """
    why = f"{missing} would not import ({exc})"
    if module != _GENERIC_MODULE:
        return f"{why}; the files it would claim stay with their fallback extractor"
    languages = query_languages()
    if not languages:
        return f"{why}; the files it would claim are not read"
    return f"{why}; no fallback extractor reads its languages, so they are not read: {', '.join(languages)}"


def query_languages(query_dir: str | os.PathLike[str] = QUERY_DIR) -> tuple[str, ...]:
    """The languages with a tag query in *query_dir*, by file stem, sorted; empty when the directory is absent."""
    directory = pathlib.Path(query_dir)
    if not directory.is_dir():
        return ()
    return tuple(sorted(path.stem for path in directory.glob("*.scm") if path.is_file()))


def skipped_language_reasons(
    skipped: Mapping[str, str], query_dir: str | os.PathLike[str] = QUERY_DIR
) -> dict[str, str]:
    """The languages the extractor modules in *skipped* would have claimed, each with why it is uncovered.

    *skipped* is what :func:`load_extractors` returned. With the generic
    tree-sitter module among them, every language with a query file in
    *query_dir* maps to :data:`LANGUAGE_PACK_NOT_INSTALLED`; any other skip
    leaves its languages with a fallback extractor, so it names none.
    """
    if _GENERIC_MODULE not in skipped:
        return {}
    return dict.fromkeys(query_languages(query_dir), LANGUAGE_PACK_NOT_INSTALLED)


def _failed_need(exc: ImportError, needs: frozenset[str]) -> str | None:
    """The declared need *exc* shows would not import, or ``None`` when it is none of *needs*.

    A need failed when the error names it (a missing module, or one raised with
    ``name=``), or when the error was raised from inside the need's own code —
    a library present but broken may raise a bare ``ImportError`` with no name,
    or fail on a dependency of its own. The innermost such frame names the need.
    """
    named = (exc.name or "").split(".", 1)[0]
    if named in needs:
        return named
    failed = None
    tb = exc.__traceback__
    while tb is not None:
        package = str(tb.tb_frame.f_globals.get("__name__", "")).split(".", 1)[0]
        if package in needs:
            failed = package
        tb = tb.tb_next
    return failed
