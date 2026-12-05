"""
test_codegraph_extractors_base.py
=================================
Unit tests for pgai_agent_kanban.codegraph.extractors.base — the extractor
interface and the registry that maps a file to one extractor:

  - The registry returns the one extractor registered for a file's extension,
    or, when the extension names no language, for the interpreter its #! line
    names (through env, flags and a trailing version).
  - A source file no extractor claims is reported uncovered together with its
    language; a file in no known language is not source at all.
  - A second claim on an extension or interpreter is refused and registers
    nothing; an extractor with no name, language or claim is refused.
  - A fallback extractor yields each claim to a non-fallback extractor
    registered after it, and skips the claims one registered before it holds.
  - claims() lists every claim with its holder; a copy() takes new claims
    without changing the original, and restore() puts a registry's claims
    back; holders() names each claim of an extractor another one holds,
    fallback or not.
  - load_extractors registers the shipped extractors into the shared
    registry: bash goes to tree-sitter when tree_sitter and tree_sitter_bash
    both import, and stays with the pattern extractor (extraction mode
    ``patterns``) when either is made unimportable — missing, or present and
    raising a bare ImportError with no name — with the reason returned; the
    generic tree-sitter module is skipped too whenever tree_sitter or the
    optional tree_sitter_language_pack will not import; an import failure a
    module does not declare propagates, named or not. A skip's reason says
    its files stay with their fallback extractor, except the generic
    module's, which says its languages are not read and names them.
  - skipped_language_reasons: with the generic module skipped, every language
    with a shipped query file reads "language pack not installed", read from
    the query file names alone; any other skip, or none, names no language.
  - line_count counts a final line without a newline and is at least 1.
  - ExtractResult carries nodes, edges and diagnostics as tuples, clean by
    default, and the interface cannot be instantiated without extract().

Every registry here is a fresh ExtractorRegistry holding test-only
extractors; the shared REGISTRY is written only by load_extractors, in a
subprocess of its own.
"""

from __future__ import annotations

import importlib.util
import json
import pathlib
import subprocess
import sys
import textwrap

import pytest

from pgai_agent_kanban.codegraph.extractors import base
from pgai_agent_kanban.codegraph.extractors.base import (
    LANGUAGE_PACK_NOT_INSTALLED,
    QUERY_DIR,
    REGISTRY,
    ExtractorRegistry,
    ExtractResult,
    Extractor,
    line_count,
    load_extractors,
    normalise_interpreter,
    query_languages,
    shebang_interpreter,
    skipped_language_reasons,
)
from pgai_agent_kanban.codegraph.model import CLEAN, Confidence, Edge, Node
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env

_TEAM_ROOT = pathlib.Path(__file__).resolve().parents[2]
_TREE_SITTER_MODULE = "pgai_agent_kanban.codegraph.extractors.bash_treesitter"
_GENERIC_MODULE = "pgai_agent_kanban.codegraph.extractors.generic_treesitter"


def _expected_skips(*blocked: str) -> set[str]:
    """The shipped modules load_extractors skips with each of *blocked* unimportable, in this interpreter."""
    skips = {_TREE_SITTER_MODULE} if {"tree_sitter", "tree_sitter_bash"} & set(blocked) else set()
    pack_blocked = {"tree_sitter", "tree_sitter_language_pack"} & set(blocked)
    if pack_blocked or importlib.util.find_spec("tree_sitter_language_pack") is None:
        skips.add(_GENERIC_MODULE)
    return skips


class _FakePython(Extractor):
    name = "fake_python"
    language = "python"
    extensions = (".py", "pyi")
    interpreters = ("python3",)

    def extract(self, path: str, data: bytes) -> ExtractResult:
        return ExtractResult()


class _FakeShell(Extractor):
    name = "fake_shell"
    language = "bash"
    extensions = (".sh",)
    interpreters = ("bash", "/bin/sh")

    def extract(self, path: str, data: bytes) -> ExtractResult:
        return ExtractResult()


@pytest.fixture()
def registry():
    reg = ExtractorRegistry()
    python, shell = _FakePython(), _FakeShell()
    reg.register(python)
    reg.register(shell)
    return reg, python, shell


# ---------------------------------------------------------------------------
# Lookup
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("path", "data", "which"),
    [
        ("pkg/mod.py", b"", "python"),
        ("pkg/stubs.PYI", b"", "python"),
        ("scripts/run.sh", b"", "shell"),
        ("scripts/run.sh", b"#!/usr/bin/env python3\n", "shell"),
        ("bin/tool", b"#!/usr/bin/env python3\nprint(1)\n", "python"),
        ("bin/tool", b"#!/usr/bin/python3.12 -u\n", "python"),
        ("bin/tool", b"#!/usr/bin/env -S bash -e\n", "shell"),
        ("bin/tool", b"#!/usr/bin/env LC_ALL=C sh\n", "shell"),
        ("bin/tool", b"\xef\xbb\xbf#!/bin/bash\n", "shell"),
        ("notes.txt", b"#!/bin/sh\necho hi\n", "shell"),
    ],
    ids=[
        "extension",
        "extension-any-case",
        "shell-extension",
        "extension-beats-shebang",
        "env-shebang",
        "versioned-interpreter",
        "env-split-flags",
        "env-assignment",
        "byte-order-mark",
        "unknown-extension-falls-to-shebang",
    ],
)
def test_registry_returns_the_one_extractor_claiming_the_file(registry, path, data, which):
    reg, python, shell = registry
    expected = python if which == "python" else shell
    assert reg.lookup(path, data) is expected
    classification = reg.classify(path, data)
    assert classification.covered and not classification.uncovered
    assert classification.language == expected.language


@pytest.mark.parametrize(
    ("path", "data", "language"),
    [
        ("src/main.rs", b"", "rust"),
        ("web/app.TS", b"", "typescript"),
        ("bin/serve", b"#!/usr/bin/env node\n", "javascript"),
        ("bin/report", b"#!/usr/bin/ruby2.7\n", "ruby"),
    ],
)
def test_unclaimed_source_file_is_uncovered_with_its_language(registry, path, data, language):
    reg, _, _ = registry
    classification = reg.classify(path, data)
    assert classification.extractor is None
    assert classification.uncovered
    assert classification.language == language


@pytest.mark.parametrize(
    ("path", "data"),
    [("README.md", b"# Title\n"), ("Makefile", b"all:\n"), ("bin/blob", b"#!\n"), ("bin/x", b"#!/usr/bin/env\n")],
)
def test_file_in_no_known_language_is_not_source(registry, path, data):
    reg, _, _ = registry
    classification = reg.classify(path, data)
    assert classification.language is None
    assert not classification.is_source
    assert not classification.uncovered and not classification.covered


def test_extractors_lists_each_registered_extractor_once(registry):
    reg, python, shell = registry
    assert reg.extractors() == (python, shell)


def test_shared_registry_is_a_registry():
    assert isinstance(REGISTRY, ExtractorRegistry)


# ---------------------------------------------------------------------------
# Registration refusals
# ---------------------------------------------------------------------------


def test_second_claim_on_an_extension_is_refused_and_registers_nothing(registry):
    reg, python, _ = registry

    class _Rival(_FakePython):
        name = "rival"
        extensions = (".py", ".pyw")
        interpreters = ()

    with pytest.raises(ValueError, match=r"extension '\.py' is already claimed by extractor 'fake_python'"):
        reg.register(_Rival())
    assert reg.lookup("a.py") is python
    assert reg.lookup("a.pyw") is None


def test_second_claim_on_an_interpreter_is_refused(registry):
    reg, _, _ = registry

    class _Rival(_FakeShell):
        name = "rival"
        extensions = ()
        interpreters = ("/usr/bin/sh",)

    with pytest.raises(ValueError, match=r"interpreter 'sh' is already claimed by extractor 'fake_shell'"):
        reg.register(_Rival())


def test_registering_the_same_extractor_twice_is_harmless(registry):
    reg, python, shell = registry
    reg.register(python)
    assert reg.extractors() == (python, shell)


class _FallbackShell(_FakeShell):
    name = "fallback_shell"
    extensions = (".sh", ".bash")
    interpreters = ("bash", "dash")
    fallback = True


def test_a_later_non_fallback_extractor_takes_over_a_fallbacks_claims():
    reg = ExtractorRegistry()
    fallback = reg.register(_FallbackShell())
    assert reg.lookup("run.sh") is fallback
    assert reg.lookup("bin/tool", b"#!/bin/bash\n") is fallback

    shell = reg.register(_FakeShell())
    assert reg.lookup("run.sh") is shell
    assert reg.lookup("bin/tool", b"#!/bin/bash\n") is shell
    assert reg.lookup("bin/tool", b"#!/bin/sh\n") is shell
    # Claims the newcomer does not make stay with the fallback.
    assert reg.lookup("run.bash") is fallback
    assert reg.lookup("bin/tool", b"#!/bin/dash\n") is fallback


def test_claims_lists_each_extension_then_each_interpreter_with_its_holder(registry):
    reg, python, shell = registry
    assert reg.claims() == (
        ("extension", ".py", python),
        ("extension", ".pyi", python),
        ("extension", ".sh", shell),
        ("interpreter", "bash", shell),
        ("interpreter", "python", python),
        ("interpreter", "sh", shell),
    )


def test_a_copy_takes_new_claims_without_changing_the_original_and_restore_puts_claims_back(registry):
    reg, python, _shell = registry
    before = reg.claims()
    duplicate = reg.copy()
    newcomer = duplicate.register(_FallbackShell())
    assert duplicate.lookup("run.bash") is newcomer and reg.lookup("run.bash") is None
    assert reg.claims() == before and duplicate.lookup("pkg/mod.py") is python

    reg.register(_FallbackShell())
    assert reg.claims() != before
    reg.restore(duplicate.copy())
    assert reg.claims() == duplicate.claims()


def test_holders_names_each_claim_another_extractor_holds_whether_or_not_it_is_a_fallback(registry):
    reg, python, shell = registry
    fallback = _FallbackShell()
    assert reg.holders(fallback) == (("extension", ".sh", shell), ("interpreter", "bash", shell))
    reg.register(fallback)
    assert reg.holders(_FallbackShell()) == (
        ("extension", ".sh", shell),
        ("extension", ".bash", fallback),
        ("interpreter", "bash", shell),
        ("interpreter", "dash", fallback),
    )
    assert reg.holders(python) == ()


def test_a_fallback_registered_later_skips_held_claims_and_takes_the_rest(registry):
    reg, _, shell = registry
    fallback = reg.register(_FallbackShell())
    assert reg.lookup("run.sh") is shell
    assert reg.lookup("bin/tool", b"#!/bin/bash\n") is shell
    assert reg.lookup("run.bash") is fallback
    assert reg.lookup("bin/tool", b"#!/bin/dash\n") is fallback


def test_a_second_fallback_never_displaces_the_first():
    reg = ExtractorRegistry()
    first = reg.register(_FallbackShell())
    second = type("_SecondFallback", (_FallbackShell,), {"name": "second_fallback"})()
    reg.register(second)
    assert reg.lookup("run.sh") is first
    assert reg.extractors() == (first,)


@pytest.mark.parametrize(
    "attrs",
    [{"name": ""}, {"language": ""}, {"extensions": (), "interpreters": ()}],
    ids=["no-name", "no-language", "no-claim"],
)
def test_incomplete_extractor_is_refused(attrs):
    incomplete = type("_Incomplete", (_FakePython,), attrs)()
    with pytest.raises(ValueError):
        ExtractorRegistry().register(incomplete)


# ---------------------------------------------------------------------------
# Interpreter parsing
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "expected"),
    [("python3", "python"), ("/usr/bin/python3.12", "python"), ("bash", "bash"), ("Rscript", "rscript")],
)
def test_normalise_interpreter(name, expected):
    assert normalise_interpreter(name) == expected


@pytest.mark.parametrize("data", [b"", b"print(1)\n", b"# !/bin/bash\n", b"\n#!/bin/bash\n"])
def test_data_without_a_leading_shebang_names_no_interpreter(data):
    assert shebang_interpreter(data) is None


@pytest.mark.parametrize(
    ("data", "expected"),
    [(b"", 1), (b"one", 1), (b"one\n", 1), (b"one\ntwo", 2), (b"one\ntwo\n", 2), (b"\n\n", 2)],
)
def test_line_count_counts_a_final_line_without_a_newline(data, expected):
    assert line_count(data) == expected


# ---------------------------------------------------------------------------
# Loading the shipped extractors
# ---------------------------------------------------------------------------

# Runs in a fresh interpreter: blocks each module named after the first argument the
# way the first argument names ("sys.modules", or "shim", which finds a stand-in first
# on PYTHONPATH that raises a bare ImportError), loads the extractors, and prints who
# claims a bash file, a sh shebang and a Python file, then the skipped modules.
_LOAD_PROBE = textwrap.dedent("""\
    import json, sys
    if sys.argv[1] == "sys.modules":
        for blocked in sys.argv[2:]:
            sys.modules[blocked] = None
    from pgai_agent_kanban.codegraph.extractors.base import REGISTRY, load_extractors
    skipped = load_extractors()
    print(json.dumps({
        "sh": REGISTRY.lookup("scripts/run.sh").name,
        "shebang": REGISTRY.lookup("bin/tool", b"#!/bin/sh\\n").name,
        "py": REGISTRY.lookup("pkg/mod.py").name,
        "skipped": skipped,
        "again": load_extractors() == skipped,
    }))
    """)


def _load_in_subprocess(tmp_path: pathlib.Path, *blocked: str, how: str = "sys.modules") -> dict:
    """Load the shipped extractors in a fresh interpreter with each of *blocked* made unimportable *how*.

    ``sys.modules`` blocks a module the way a missing one fails, with a named
    ModuleNotFoundError; ``shim`` puts a package of that name first on the path
    whose import raises a bare ImportError, the way a present but broken library fails.
    """
    path = [str(_TEAM_ROOT)]
    if how == "shim":
        shim = tmp_path / "shim"
        for name in blocked:
            (shim / name).mkdir(parents=True)
            (shim / name / "__init__.py").write_text(f'raise ImportError("{name} made unimportable by a test shim")\n')
        path.insert(0, str(shim))
    env = build_scrubbed_env(home_dir=tmp_path / "home", extra_env={"PYTHONPATH": ":".join(path)})
    completed = subprocess.run(
        [sys.executable, "-c", _LOAD_PROBE, how, *blocked],
        capture_output=True,
        text=True,
        env=env,
        cwd=tmp_path,
        timeout=60,
    )
    assert completed.returncode == 0, completed.stderr
    return json.loads(completed.stdout)


@pytest.mark.parametrize("how", ["sys.modules", "shim"], ids=["missing", "bare-import-error"])
@pytest.mark.parametrize(
    "blocked",
    [("tree_sitter",), ("tree_sitter_bash",), ("tree_sitter", "tree_sitter_bash")],
    ids=["tree_sitter", "tree_sitter_bash", "both"],
)
def test_with_tree_sitter_unimportable_bash_stays_with_the_pattern_extractor(tmp_path, blocked, how):
    loaded = _load_in_subprocess(tmp_path, *blocked, how=how)
    assert (loaded["sh"], loaded["shebang"], loaded["py"]) == ("patterns", "patterns", "python_ast"), loaded
    assert set(loaded["skipped"]) == _expected_skips(*blocked), loaded
    reason = loaded["skipped"][_TREE_SITTER_MODULE]
    assert any(reason.startswith(f"{name} would not import") for name in blocked), loaded
    assert reason.endswith("; the files it would claim stay with their fallback extractor"), loaded
    if _GENERIC_MODULE in loaded["skipped"]:
        assert "fallback extractor reads" in loaded["skipped"][_GENERIC_MODULE], loaded
    assert loaded["again"], loaded


_NOT_READ = "; no fallback extractor reads its languages, so they are not read: "


@pytest.mark.parametrize("how", ["sys.modules", "shim"], ids=["missing", "bare-import-error"])
def test_with_the_language_pack_unimportable_the_generic_skip_says_its_languages_are_not_read(tmp_path, how):
    loaded = _load_in_subprocess(tmp_path, "tree_sitter_language_pack", how=how)
    assert set(loaded["skipped"]) == _expected_skips("tree_sitter_language_pack"), loaded
    reason = loaded["skipped"][_GENERIC_MODULE]
    assert reason.startswith("tree_sitter_language_pack would not import"), reason
    assert reason.endswith(_NOT_READ + ", ".join(query_languages())), reason
    assert "stay with their fallback extractor" not in reason


def test_a_generic_skip_with_no_query_language_says_its_files_are_not_read(monkeypatch):
    monkeypatch.setattr(base, "query_languages", lambda: ())
    reason = base._skip_reason(_GENERIC_MODULE, "tree_sitter_language_pack", ImportError("absent"))
    assert reason == "tree_sitter_language_pack would not import (absent); the files it would claim are not read"


def test_with_tree_sitter_importable_bash_goes_to_tree_sitter(tmp_path):
    for needed in ("tree_sitter", "tree_sitter_bash"):
        if importlib.util.find_spec(needed) is None:
            pytest.skip(f"{needed} is not installed in this interpreter; requirements.txt lists it")
    loaded = _load_in_subprocess(tmp_path)
    assert (loaded["sh"], loaded["shebang"], loaded["py"]) == ("bash_treesitter", "bash_treesitter", "python_ast")
    assert set(loaded["skipped"]) == _expected_skips() and loaded["again"], loaded


@pytest.fixture()
def probe_modules(tmp_path, monkeypatch):
    """Importable test modules, each importing a library: one it declares, one it does not.

    The ``*_broken`` variants import a library that is present but raises a bare
    ImportError, with no name, while importing.
    """
    package = tmp_path / "probe_extractor_pkg"
    package.mkdir()
    (package / "__init__.py").write_text("")
    (package / "declared.py").write_text("import absent_parser_library\n")
    (package / "undeclared.py").write_text("import absent_helper_library\n")
    (package / "declared_broken.py").write_text("import broken_parser_library\n")
    (package / "undeclared_broken.py").write_text("import broken_helper_library\n")
    for library in ("broken_parser_library", "broken_helper_library"):
        (tmp_path / library).mkdir()
        (tmp_path / library / "__init__.py").write_text(f'raise ImportError("{library} is broken")\n')
    monkeypatch.syspath_prepend(str(tmp_path))  # Also invalidates the import system's directory caches.
    importlib.invalidate_caches()
    yield "probe_extractor_pkg.declared", "probe_extractor_pkg.undeclared"
    for name in [name for name in sys.modules if name.split(".", 1)[0] == "probe_extractor_pkg"]:
        del sys.modules[name]


@pytest.mark.parametrize(
    ("module", "library"),
    [
        ("probe_extractor_pkg.declared", "absent_parser_library"),
        ("probe_extractor_pkg.declared_broken", "broken_parser_library"),
    ],
    ids=["missing", "bare-import-error"],
)
def test_a_declared_library_that_will_not_import_skips_its_module_with_the_reason(probe_modules, module, library):
    skipped = load_extractors([(module, {library})])
    assert list(skipped) == [module]
    assert f"{library} would not import" in skipped[module]
    assert "fallback" in skipped[module]


@pytest.mark.parametrize(
    ("which", "needs"),
    [
        ("undeclared", {"absent_parser_library"}),
        ("undeclared_broken", {"broken_parser_library"}),
        ("missing", set()),
    ],
    ids=["undeclared-library", "undeclared-library-bare-import-error", "missing-module"],
)
def test_an_import_failure_the_module_does_not_declare_propagates(probe_modules, which, needs):
    module = {
        "undeclared": probe_modules[1],
        "undeclared_broken": "probe_extractor_pkg.undeclared_broken",
        "missing": "probe_extractor_pkg.no_such_module",
    }[which]
    with pytest.raises(ImportError):
        load_extractors([(module, needs)])


def test_a_skipped_generic_module_leaves_each_shipped_query_language_uncovered_for_want_of_the_pack():
    shipped = sorted(path.stem for path in QUERY_DIR.glob("*.scm"))
    assert "c" in shipped
    assert query_languages() == tuple(shipped)
    reasons = skipped_language_reasons({_GENERIC_MODULE: "tree_sitter_language_pack would not import"})
    assert reasons == dict.fromkeys(shipped, LANGUAGE_PACK_NOT_INSTALLED)
    assert LANGUAGE_PACK_NOT_INSTALLED == "language pack not installed"
    assert "ruby" not in reasons


def test_the_skip_reasons_read_the_query_file_names_alone(tmp_path):
    (tmp_path / "rust.scm").write_text("(this is not read)", encoding="utf-8")
    (tmp_path / "notes.txt").write_text("not a query", encoding="utf-8")
    assert skipped_language_reasons({_GENERIC_MODULE: "why"}, tmp_path) == {"rust": LANGUAGE_PACK_NOT_INSTALLED}
    assert query_languages(tmp_path / "absent") == ()


@pytest.mark.parametrize(
    "skipped", [{}, {_TREE_SITTER_MODULE: "tree_sitter_bash would not import"}], ids=["none", "bash-tree-sitter"]
)
def test_a_skip_that_leaves_its_languages_with_a_fallback_names_no_language(skipped):
    assert skipped_language_reasons(skipped) == {}


# ---------------------------------------------------------------------------
# The interface
# ---------------------------------------------------------------------------


def test_extract_result_holds_tuples_and_defaults_to_clean():
    node = Node("function", "f", "m.f", "m.py", 1, 2, "python")
    edge = Edge("m.g", "m.f", "calls", 5, True, "m.py")
    result = ExtractResult([node], [edge], ["line 9: unreadable"])
    assert result.nodes == (node,)
    assert result.edges == (edge,)
    assert result.diagnostics == ("line 9: unreadable",)
    assert result.confidence is CLEAN
    assert ExtractResult(confidence=Confidence.from_error_count(1)).confidence.error_regions == 1


def test_extractor_without_extract_cannot_be_instantiated():
    class _NoExtract(Extractor):
        name = "none"
        language = "python"
        extensions = (".py",)

    with pytest.raises(TypeError):
        _NoExtract()
