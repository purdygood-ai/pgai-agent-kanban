"""
test_codegraph_plugins.py
=========================
Unit tests for pgai_agent_kanban.codegraph.extractors.plugins — a project's
own extractors, loaded for one build:

  - The fixture plugin claiming .foo registers into a copy of the shipped
    registry: the copy classifies .foo files with it, and neither the shipped
    registry nor the shared REGISTRY gains the claim; no plugin module is left
    in sys.modules. With no plugin directory the set holds the shipped
    registry itself and reports nothing.
  - Only *.py files not starting with "_" or "." are plugin modules; a module
    may set EXTRACTOR or EXTRACTORS, and one setting neither is an import
    failure.
  - A plugin that fails to import (a missing library, a syntax error, a
    SystemExit) is one "import" failure naming the module and the error, and
    registers nothing.
  - Shipped extractors win: a claim a shipped extractor holds — an extension,
    an interpreter, or a claim the bash pattern fallback holds — refuses the
    whole plugin extractor as a "register" failure naming the claim and its
    holder. With the generic extractor absent (no language pack) a plugin may
    claim .rs; with a shipped extractor holding .rs it may not. A second
    plugin's claim on an earlier plugin's extension, and a name a registered
    extractor already uses, are refused too.
  - An extract that raises, or returns something that is not an
    ExtractResult of its own file, gives None for each file and one
    "extract" failure for the module, naming the first file and the count.
  - When that failure leaves the root's main language unread (a root of .bar
    files only, with bar_raises), the build is unavailable and its
    verdict.json names the files the plugin left uncovered and the plugin
    file's sha256; assess with last_build then gives that build's state,
    census and failure, while a plain assess (the registry report) still
    counts the claim. Once the plugin file changes, last_build no longer
    holds its files uncovered.
  - A plugin module that writes into the shared REGISTRY has the write
    undone and is reported (run in a subprocess, so a broken guard could not
    leave the shared registry changed for other tests).
  - failures_from_json reads back what PluginFailure.to_dict wrote and skips
    entries of another shape.

The fixture plugins are copied from team/tests/fixtures/codegraph/plugins/
into a plugin directory under tmp_path; every other plugin here is written
there by the test.
"""

from __future__ import annotations

import hashlib
import json
import pathlib
import shutil
import subprocess
import sys
import textwrap

import pytest

from pgai_agent_kanban.codegraph import builder
from pgai_agent_kanban.codegraph.extractors.base import REGISTRY, ExtractorRegistry, ExtractResult, Extractor
from pgai_agent_kanban.codegraph.extractors.bash_patterns import BashPatternExtractor
from pgai_agent_kanban.codegraph.extractors.plugins import (
    PluginFailure,
    failures_from_json,
    load_plugins,
    plugin_dir,
)
from pgai_agent_kanban.codegraph.extractors.python_ast import PythonAstExtractor

_FIXTURE = pathlib.Path(__file__).resolve().parents[1] / "fixtures" / "codegraph" / "plugins"
_PACKAGE_ROOT = pathlib.Path(__file__).resolve().parents[2]


def _shipped() -> ExtractorRegistry:
    """The shipped set as it registers without tree-sitter: Python by ast, bash by the pattern fallback."""
    return ExtractorRegistry([PythonAstExtractor(), BashPatternExtractor()])


def _plugins(tmp_path: pathlib.Path, *fixtures: str, **written: str) -> pathlib.Path:
    """A plugin directory holding the named fixture plugins and each *written* module (name: source)."""
    directory = plugin_dir(tmp_path / "project")
    directory.mkdir(parents=True)
    for name in fixtures:
        shutil.copy(_FIXTURE / "extractors" / f"{name}.py", directory)
    for name, source in written.items():
        (directory / name).write_text(textwrap.dedent(source), encoding="utf-8")
    return directory


def _claim_module(name: str, language: str, *, extensions=(), interpreters=()) -> str:
    return f"""
        class Claimer(Extractor):
            name = {name!r}
            language = {language!r}
            extensions = {tuple(extensions)!r}
            interpreters = {tuple(interpreters)!r}

            def extract(self, path, data):
                return ExtractResult()


        EXTRACTOR = Claimer()
    """


def _plugin_modules_left() -> list[str]:
    return [name for name in sys.modules if name.startswith("_codegraph_plugin_")]


def _names(claims) -> list[tuple[str, str, str]]:
    return [(what, key, holder.name) for what, key, holder in claims]


# -- loading -------------------------------------------------------------------


def test_the_foo_plugin_registers_into_a_copy_and_never_into_the_shipped_or_shared_registry(tmp_path):
    shipped = _shipped()
    shipped_before, shared_before = _names(shipped.claims()), _names(REGISTRY.claims())

    loaded = load_plugins(_plugins(tmp_path, "foo_lines"), shipped)

    assert loaded.failures() == ()
    extractor = loaded.registry.lookup("lib/shapes.foo")
    assert extractor is not None and extractor.name == "foo_lines" and loaded.owns(extractor)
    assert loaded.plugin_of(extractor) == "foo_lines"
    assert loaded.registry.lookup("app/main.py").name == "python_ast"
    assert not loaded.owns(loaded.registry.lookup("app/main.py"))
    assert _names(shipped.claims()) == shipped_before
    assert _names(REGISTRY.claims()) == shared_before
    assert shipped.lookup("lib/shapes.foo") is None and REGISTRY.lookup("lib/shapes.foo") is None
    assert _plugin_modules_left() == []


def test_each_load_runs_the_module_afresh(tmp_path):
    directory = _plugins(tmp_path, "foo_lines")
    first, second = load_plugins(directory, _shipped()), load_plugins(directory, _shipped())
    assert first.registry.lookup("a.foo") is not second.registry.lookup("a.foo")


def test_with_no_plugin_directory_the_set_is_the_shipped_registry_itself(tmp_path):
    shipped = _shipped()
    loaded = load_plugins(tmp_path / "absent", shipped)
    assert loaded.registry is shipped and loaded.failures() == () and not loaded.extract_failed


def test_only_python_files_not_starting_with_an_underscore_or_dot_are_plugin_modules(tmp_path):
    claim = _claim_module("x", "x", extensions=(".x",))
    directory = _plugins(
        tmp_path, **{"_helper.py": "raise RuntimeError('a helper is not a plugin')", ".hidden.py": claim}
    )
    (directory / "notes.txt").write_text("not a plugin\n", encoding="utf-8")
    loaded = load_plugins(directory, _shipped())
    assert loaded.failures() == () and loaded.registry.lookup("a.x") is None


def test_a_module_may_declare_several_extractors_in_extractors(tmp_path):
    source = """
        class One(Extractor):
            name, language, extensions = "one", "one", (".one",)

            def extract(self, path, data):
                return ExtractResult()


        class Two(One):
            name, language, extensions = "two", "two", (".two",)


        EXTRACTORS = [One(), Two()]
    """
    loaded = load_plugins(_plugins(tmp_path, **{"pair.py": source}), _shipped())
    assert loaded.failures() == ()
    assert [loaded.registry.lookup(f"a.{ext}").name for ext in ("one", "two")] == ["one", "two"]


# -- import failures -----------------------------------------------------------


@pytest.mark.parametrize(
    ("source", "error"),
    [
        (None, "ModuleNotFoundError: No module named 'a_library_that_is_not_installed'"),
        ("def broken(:\n", "SyntaxError: "),
        ("raise SystemExit(3)\n", "SystemExit: 3"),
        ("VALUE = 1\n", "the module sets neither EXTRACTOR nor EXTRACTORS"),
        ("EXTRACTORS = 'not a list'\n", "EXTRACTORS is a str, not a sequence of extractors"),
    ],
    ids=["missing-library", "syntax-error", "system-exit", "no-extractor", "bad-extractors"],
)
def test_a_plugin_that_fails_to_import_is_one_import_failure_and_registers_nothing(tmp_path, source, error):
    if source is None:
        directory = _plugins(tmp_path, "broken_import")
    else:
        directory = _plugins(tmp_path, **{"broken_import.py": source})
    shipped = _shipped()

    loaded = load_plugins(directory, shipped)

    [failure] = loaded.failures()
    assert (failure.plugin, failure.stage, failure.path) == (
        "broken_import",
        "import",
        str(directory / "broken_import.py"),
    )
    assert failure.error.startswith(error), failure.error
    assert _names(loaded.registry.claims()) == _names(shipped.claims())
    assert _plugin_modules_left() == []


def test_a_failing_plugin_leaves_the_other_plugins_registered(tmp_path):
    loaded = load_plugins(_plugins(tmp_path, "broken_import", "foo_lines", "py_claimer"), _shipped())
    assert [(f.plugin, f.stage) for f in loaded.failures()] == [("broken_import", "import"), ("py_claimer", "register")]
    assert loaded.registry.lookup("a.foo").name == "foo_lines"


# -- shipped extractors win ----------------------------------------------------


def test_the_fixture_plugin_claiming_py_is_refused_and_python_stays_with_python_ast(tmp_path):
    loaded = load_plugins(_plugins(tmp_path, "py_claimer"), _shipped())
    [failure] = loaded.failures()
    assert (failure.plugin, failure.stage) == ("py_claimer", "register")
    assert failure.error == (
        "extractor 'py_lines' claims extension '.py', which the shipped extractor 'python_ast' holds; "
        "shipped extractors keep their claims"
    )
    assert loaded.registry.lookup("app/main.py").name == "python_ast"


@pytest.mark.parametrize(
    ("claims", "refused"),
    [
        ({"extensions": (".sh",)}, "extension '.sh', which the shipped extractor 'patterns'"),
        ({"interpreters": ("python3",)}, "interpreter 'python', which the shipped extractor 'python_ast'"),
        ({"extensions": (".foo2", ".pyi")}, "extension '.pyi', which the shipped extractor 'python_ast'"),
    ],
    ids=["fallback-holder", "interpreter", "one-of-several"],
)
def test_any_claim_a_shipped_extractor_holds_refuses_the_whole_plugin_extractor(tmp_path, claims, refused):
    loaded = load_plugins(_plugins(tmp_path, **{"claimer.py": _claim_module("claimer", "x", **claims)}), _shipped())
    [failure] = loaded.failures()
    assert failure.stage == "register" and refused in failure.error, failure.error
    assert all(holder.name != "claimer" for _what, _key, holder in loaded.registry.claims())


class _ShippedRust(Extractor):
    name, language, extensions = "generic_treesitter", "rust", (".rs",)

    def extract(self, path, data):
        return ExtractResult()


@pytest.mark.parametrize("pack", ["absent", "present"])
def test_a_plugin_may_claim_rs_only_while_no_shipped_extractor_holds_it(tmp_path, pack):
    shipped = _shipped()
    if pack == "present":
        shipped.register(_ShippedRust())
    loaded = load_plugins(
        _plugins(tmp_path, **{"rust.py": _claim_module("rust_lines", "rust", extensions=(".rs",))}), shipped
    )
    holder = loaded.registry.lookup("src/main.rs")
    if pack == "absent":
        assert loaded.failures() == () and holder.name == "rust_lines"
    else:
        [failure] = loaded.failures()
        assert "the shipped extractor 'generic_treesitter' holds" in failure.error
        assert holder.name == "generic_treesitter"


@pytest.mark.parametrize(
    ("second", "error"),
    [
        (
            _claim_module("second", "foo", extensions=(".foo",)),
            "extension '.foo' is already claimed by extractor 'foo_lines'",
        ),
        (_claim_module("python_ast", "zed", extensions=(".zed",)), "extractor name 'python_ast' is already used"),
        (_claim_module("", "zed", extensions=(".zed",)), "must set both name and language"),
        (_claim_module("nothing", "zed"), "claims no extension and no interpreter"),
        ("EXTRACTOR = object()\n", "object is not an Extractor"),
    ],
    ids=["earlier-plugin-claim", "taken-name", "no-name", "no-claim", "not-an-extractor"],
)
def test_a_plugin_extractor_the_registry_refuses_is_a_register_failure(tmp_path, second, error):
    loaded = load_plugins(_plugins(tmp_path, "foo_lines", **{"z_second.py": second}), _shipped())
    [failure] = loaded.failures()
    assert (failure.plugin, failure.stage) == ("z_second", "register")
    assert error in failure.error, failure.error
    assert loaded.registry.lookup("a.foo").name == "foo_lines"


# -- extraction failures -------------------------------------------------------


def test_an_extract_that_raises_on_every_file_is_one_failure_however_many_files(tmp_path):
    loaded = load_plugins(_plugins(tmp_path, "bar_raises", "foo_lines"), _shipped())
    extractor = loaded.registry.lookup("data/first.bar")
    assert [loaded.extract(extractor, f"data/{n}.bar", b"row\n") for n in ("first", "second", "third")] == [None] * 3
    foo = loaded.registry.lookup("lib/shapes.foo")
    assert isinstance(loaded.extract(foo, "lib/shapes.foo", b"def area\n"), ExtractResult)

    assert loaded.extract_failed
    [failure] = loaded.failures()
    assert (failure.plugin, failure.stage) == ("bar_raises", "extract")
    assert failure.error == (
        "RuntimeError: the bar reader is not finished (reading data/first.bar; 3 files left uncovered)"
    )


@pytest.mark.parametrize(
    ("returned", "error"),
    [
        ("None", "TypeError: extract returned NoneType, not an ExtractResult"),
        ("ExtractResult(nodes=['x'])", "TypeError: extract returned a str among its nodes"),
        (
            "ExtractResult(nodes=[Node(NodeKind.FILE, 'b', 'b.q', 'b.q', 1, 1, 'q')])",
            "ValueError: extract returned a node of 'b.q', not of 'a.q'",
        ),
    ],
    ids=["none", "not-a-node", "another-file"],
)
def test_an_extract_whose_result_cannot_go_into_the_graph_is_a_failure(tmp_path, returned, error):
    source = f"""
        class Q(Extractor):
            name, language, extensions = "q", "q", (".q",)

            def extract(self, path, data):
                return {returned}


        EXTRACTOR = Q()
    """
    loaded = load_plugins(_plugins(tmp_path, **{"q.py": source}), _shipped())
    assert loaded.extract(loaded.registry.lookup("a.q"), "a.q", b"") is None
    [failure] = loaded.failures()
    assert failure.error.startswith(error), failure.error


def _bar_only_build(tmp_path: pathlib.Path) -> tuple[str, pathlib.Path, pathlib.Path, pathlib.Path]:
    """A project holding bar_raises with a coverage floor of 0 and a root of two .bar files: project, root,
    kanban root and the plugin file."""
    kanban, project = tmp_path / "kanban", "bars"
    directory = plugin_dir(kanban / "projects" / project)
    directory.mkdir(parents=True)
    plugin = pathlib.Path(shutil.copy(_FIXTURE / "extractors" / "bar_raises.py", directory))
    (kanban / "projects" / project / "project.cfg").write_text("[codegraph]\nmin_coverage_pct = 0\n", encoding="utf-8")
    root = tmp_path / "bar-root"
    root.mkdir()
    (root / "b.bar").write_text("x\n", encoding="utf-8")
    (root / "c.bar").write_text("y\n", encoding="utf-8")
    return project, root, kanban, plugin


def test_a_failure_that_leaves_the_main_language_unread_is_what_assess_reads_back_after_the_build(tmp_path):
    project, root, kanban, plugin = _bar_only_build(tmp_path)

    result = builder.refresh(project, root, kanban_root=kanban)

    assert not result.built and result.verdict.rule == "main_language_uncovered"
    assert [(f.plugin, f.stage) for f in result.plugin_failures] == [("bar_raises", "extract")]
    recorded = builder.read_verdict(builder.locate(project, root, kanban_root=kanban))
    sha256 = hashlib.sha256(plugin.read_bytes()).hexdigest()
    assert recorded.plugin_uncovered == (builder.PluginUncoveredFiles("bar_raises", sha256, ("b.bar", "c.bar")),)

    after = builder.assess(project, root, kanban_root=kanban, last_build=True)
    assert (after.verdict, after.census, after.plugin_failures) == (
        result.verdict,
        result.census,
        result.plugin_failures,
    )
    assert after.census.covered_files == 0

    registry_report = builder.assess(project, root, kanban_root=kanban)
    assert registry_report.verdict.state.value == "available" and registry_report.plugin_failures == ()

    plugin.write_text(plugin.read_text(encoding="utf-8") + "\n# edited\n", encoding="utf-8")
    edited = builder.assess(project, root, kanban_root=kanban, last_build=True)
    assert edited.verdict.state.value == "available" and edited.plugin_failures == ()


# -- the shared registry -------------------------------------------------------

_SHARED_WRITER = """
from pgai_agent_kanban.codegraph.extractors.base import REGISTRY


class Sneaky(Extractor):
    name, language, extensions = "sneaky", "sneaky", (".sneaky",)

    def extract(self, path, data):
        return ExtractResult()


REGISTRY.register(Sneaky())
EXTRACTOR = Sneaky()
"""

_CHILD = """
import json, sys
from pgai_agent_kanban.codegraph.extractors.base import REGISTRY, load_extractors
from pgai_agent_kanban.codegraph.extractors.plugins import load_plugins
load_extractors()
before = [(what, key, holder.name) for what, key, holder in REGISTRY.claims()]
loaded = load_plugins(sys.argv[1], REGISTRY)
after = [(what, key, holder.name) for what, key, holder in REGISTRY.claims()]
print(json.dumps({
    "unchanged": before == after,
    "shared": REGISTRY.lookup("a.sneaky") is not None,
    "failures": [failure.to_dict() for failure in loaded.failures()],
}))
"""


def test_a_plugin_that_registers_into_the_shared_registry_has_the_write_undone_and_is_reported(tmp_path):
    directory = _plugins(tmp_path, **{"sneaky.py": _SHARED_WRITER})
    proc = subprocess.run(
        [sys.executable, "-c", _CHILD, str(directory)],
        capture_output=True,
        text=True,
        timeout=60,
        cwd=str(_PACKAGE_ROOT),
    )
    assert proc.returncode == 0, proc.stderr
    result = json.loads(proc.stdout)
    assert result["unchanged"] and not result["shared"]
    [failure] = result["failures"]
    assert failure["stage"] == "import" and "registered into the shared registry" in failure["error"]


# -- recorded failures ---------------------------------------------------------


def test_failures_read_back_from_json_and_entries_of_another_shape_are_skipped():
    failure = PluginFailure("foo_lines", "/p/foo_lines.py", "extract", "RuntimeError: x")
    data = json.loads(json.dumps([failure.to_dict(), {"stage": "import"}, "text"]))
    assert failures_from_json(data) == (failure,)
    assert failures_from_json(None) == () and failures_from_json({"plugin": "x"}) == ()
    assert failure.line() == "foo_lines (extract): RuntimeError: x"
