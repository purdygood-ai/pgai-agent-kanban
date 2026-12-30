"""Tests of pgai_agent_kanban/codegraph/dispatch.py: the build time box, failures that stop nothing, prompt blocks.

Each step is run through the module's command line, called in this process: its stdout is the prompt text.
"""

from __future__ import annotations

import os
import pathlib
import sqlite3

import pytest

from pgai_agent_kanban.codegraph import builder, census, dispatch, doc_list, query, repomap
from tests.fixtures.codegraph_checkout import set_codegraph, write_tree
from tests.fixtures.throwaway_repo import ThrowawayRepo

PROJECT = "project-a"

# Seven definitions beside the test, and four docs that name one of them in code text.
TREE = {
    "shapes.py": "def area(w, h):\n    return w * h\n\n\ndef volume(w, h, d):\n    return area(w, h) * d\n",
    "report.py": "from shapes import area, volume\n\n\ndef report():\n    return area(1, 2) + volume(1, 2, 3)\n",
    "extra.py": "def first():\n    return 1\n\n\ndef second():\n    return first()\n",
    "tests/test_shapes.py": "from shapes import area\n\n\ndef test_area():\n    assert area(1, 2) == 2\n",
    "docs/a.md": "Call `area` with a width and a height.\n",
    "docs/b.md": "`area` comes before `volume`.\n",
    "docs/c.md": "See `volume`.\n",
    "docs/d.md": "See `area`.\n",
    "docs/prose.md": "The area and the volume are explained here, as shapes.py computes them.\n",
}

# A project extractor whose read of a file never ends once the file says so.
STUCK_EXTRACTOR = """
import signal


class Slow(Extractor):
    name = "slow"
    language = "slow"
    extensions = (".slow",)

    def extract(self, path, data):
        if b"never ends" in data:
            signal.pause()
        return ExtractResult([Node(NodeKind.FILE, path, path, path, 1, line_count(data), self.language)], [])


EXTRACTOR = Slow()
"""


@pytest.fixture
def project_cfg(two_project_root: pathlib.Path) -> pathlib.Path:
    """The project's config file, naming the branch prefix the throwaway repository uses."""
    cfg = two_project_root / "projects" / PROJECT / "project.cfg"
    text = cfg.read_text(encoding="utf-8")
    cfg.write_text(
        text.replace("[project]\n", "[project]\nbranch_prefix = ai_\n"),
        encoding="utf-8",
    )
    return cfg


@pytest.fixture
def checkout(throwaway_repo: ThrowawayRepo) -> pathlib.Path:
    """A checkout on an RC branch that changed the two functions of shapes.py since the main branch."""
    write_tree(throwaway_repo.tree, TREE)
    throwaway_repo.git("add", "-A")
    throwaway_repo.git("commit", "-q", "-m", "tree")
    throwaway_repo.git("checkout", "-q", "-b", "ai_rc/v1.0.0")
    throwaway_repo.commit("shapes.py", TREE["shapes.py"].replace("return ", "return 1 * "))
    return throwaway_repo.tree


@pytest.fixture
def step(
    two_project_root: pathlib.Path,
    checkout: pathlib.Path,
    capsys: pytest.CaptureFixture[str],
):
    """Run the module's command line for the checkout: ``(exit code, stdout lines, stderr lines)``."""

    def run(*flags: str, root: pathlib.Path = checkout) -> tuple[int, list[str], list[str]]:
        capsys.readouterr()
        argv = [
            "--project",
            PROJECT,
            "--root",
            str(root),
            "--kanban-root",
            str(two_project_root),
            *flags,
        ]
        code = dispatch.main(argv)
        captured = capsys.readouterr()
        return code, captured.out.splitlines(), captured.err.splitlines()

    return run


# -- the build time box --------------------------------------------------------


@pytest.mark.rule("CG-06")
def test_a_build_past_the_time_box_is_unavailable_and_keeps_the_previous_graph_whole(
    two_project_root: pathlib.Path,
    project_cfg: pathlib.Path,
    checkout: pathlib.Path,
    step,
) -> None:
    extractors = project_cfg.parent / "codegraph" / "extractors"
    write_tree(extractors, {"slow.py": STUCK_EXTRACTOR})
    write_tree(checkout, {"data.slow": "short\n"})
    graph = pathlib.Path(builder.cold_build(PROJECT, checkout, kanban_root=two_project_root).graph)
    before = graph.read_bytes()
    write_tree(
        checkout,
        {"data.slow": "never ends\n", "shapes.py": "def renamed():\n    return 1\n"},
    )
    set_codegraph(two_project_root / "kanban.cfg", dispatch_build_seconds=2)

    code, out, err = step()

    assert code == 0
    assert len(out) == 1 and out[0].startswith("Code graph: unavailable (build exceeded 2 s)")
    assert err[-1].startswith("codegraph: unavailable (build exceeded 2 s)")
    assert graph.read_bytes() == before
    assert [path.name for path in graph.parent.iterdir()] == ["graph.sqlite"]
    # The kept graph still answers with what it held.
    found = query.where(PROJECT, "area", root=checkout, kanban_root=two_project_root)
    assert [hit["file"] for hit in found["hits"]] == ["shapes.py"]


@pytest.mark.rule("CG-06")
def test_a_build_past_the_time_box_leaves_no_build_process_though_it_ignores_the_first_signal(
    two_project_root: pathlib.Path, checkout: pathlib.Path, tmp_path: pathlib.Path
) -> None:
    pid_file = tmp_path / "build.pid"
    set_codegraph(two_project_root / "kanban.cfg", dispatch_build_seconds=1)
    stuck = [
        "bash",
        "-c",
        'trap "" TERM; echo $$ > "$0"; exec tail -f /dev/null',
        str(pid_file),
    ]

    result = dispatch.prepare(PROJECT, checkout, kanban_root=two_project_root, build_command=stuck)

    assert result.state_text == "unavailable (build exceeded 1 s)"
    with pytest.raises(ProcessLookupError):
        os.kill(int(pid_file.read_text(encoding="utf-8")), 0)


# -- a failure stops nothing ---------------------------------------------------


@pytest.mark.rule("CG-07")
@pytest.mark.parametrize(
    ("flags", "settings", "root", "names"),
    [
        pytest.param(
            ("--build-command", "false"),
            {},
            "repo",
            "exit status 1",
            id="the build fails",
        ),
        pytest.param(
            ("--build-command", "/no/such/build"),
            {},
            "repo",
            "/no/such/build",
            id="the build cannot start",
        ),
        pytest.param(
            (),
            {"enabled": "perhaps"},
            "repo",
            "enabled",
            id="a config value is not accepted",
        ),
        pytest.param((), {}, "no-such-root", "no-such-root", id="the root is refused"),
    ],
)
def test_a_failure_is_one_unavailable_sentence_with_its_reason_and_exit_0(
    project_cfg: pathlib.Path,
    checkout: pathlib.Path,
    step,
    flags: tuple[str, ...],
    settings: dict[str, str],
    root: str,
    names: str,
) -> None:
    set_codegraph(project_cfg, **settings)

    code, out, err = step(*flags, root=checkout.parent / root)

    assert code == 0
    assert len(out) == 1 and out[0].startswith("Code graph: unavailable (") and names in out[0]
    assert err[-1].startswith("codegraph: unavailable (") and names in err[-1]


@pytest.mark.rule("CG-07")
@pytest.mark.parametrize("value", ["soon", "0"], ids=["not a number", "not positive"])
def test_an_invalid_time_box_warns_once_and_the_graph_is_still_offered(
    two_project_root: pathlib.Path, step, value: str
) -> None:
    set_codegraph(two_project_root / "kanban.cfg", dispatch_build_seconds=value)

    code, out, err = step()

    assert code == 0
    assert out[0].startswith("Code graph: available")
    warnings = [line for line in err if "dispatch_build_seconds" in line]
    assert len(warnings) == 1 and str(two_project_root / "kanban.cfg") in warnings[0]
    assert dispatch.resolve_build_seconds(two_project_root)[0] == 60


@pytest.mark.rule("CG-07")
def test_a_graph_that_fails_while_it_is_read_back_is_unavailable_and_exits_0(
    step, monkeypatch: pytest.MonkeyPatch
) -> None:
    def damaged(*_args: object, **_kwargs: object) -> None:
        raise sqlite3.DatabaseError("the disk image is malformed")

    monkeypatch.setattr(query, "status", damaged)

    code, out, err = step()

    assert code == 0
    assert len(out) == 1 and out[0].startswith("Code graph: unavailable (") and "malformed" in out[0]
    assert err[-1].startswith("codegraph: unavailable (")


@pytest.mark.rule("CG-07")
@pytest.mark.parametrize("flags", [("--map",), ("--pack", "--task-readme", "README.md")], ids=["map", "pack"])
def test_a_block_that_cannot_be_made_is_left_out_with_its_reason_and_exit_0(
    step, monkeypatch: pytest.MonkeyPatch, flags: tuple[str, ...]
) -> None:
    def unreadable(*_args: object) -> None:
        raise PermissionError("project.cfg cannot be opened")

    monkeypatch.setattr(census, "resolve_budgets", unreadable)

    code, out, err = step(*flags)

    assert (code, out) == (0, [])
    assert "project.cfg cannot be opened" in err[-1]


# -- the blocks a prompt carries -----------------------------------------------

BLOCKS = {
    "map_budget_lines": ("--map",),
    "pack_budget_lines": ("--pack", "--task-readme"),
    "doc_list_budget_lines": ("--doc-list",),
}


@pytest.fixture
def block(
    two_project_root: pathlib.Path,
    project_cfg: pathlib.Path,
    checkout: pathlib.Path,
    tmp_path,
    step,
):
    """Build the checkout's graph, then run the block whose budget key is given, with that key set (or not)."""
    readme = tmp_path / "README.md"
    readme.write_text("# Task\n\n## Inputs\n- shapes.py\n- `report`\n- `second`\n", encoding="utf-8")
    assert builder.cold_build(PROJECT, checkout, kanban_root=two_project_root).built

    def run(key: str, value: object = None) -> tuple[list[str], list[str]]:
        set_codegraph(project_cfg, **({} if value is None else {key: value}))
        flags = BLOCKS[key]
        code, out, err = step(*flags, *([str(readme)] if "--task-readme" in flags else []))
        assert code == 0
        return out, err

    return run


@pytest.mark.rule("CG-08")
@pytest.mark.parametrize("key", BLOCKS)
def test_a_block_never_has_more_lines_than_its_budget(block, key: str) -> None:
    whole, _err = block(key)

    printed = {budget: len(block(key, budget)[0]) for budget in range(1, len(whole))}

    assert len(whole) > 5
    assert {budget: lines for budget, lines in printed.items() if lines > budget} == {}
    # The budget cuts the block; it does not drop it.
    assert printed[len(whole) - 1] > 0


@pytest.mark.rule("CG-08")
@pytest.mark.parametrize("key", BLOCKS)
def test_a_budget_of_0_leaves_the_block_out_of_the_projects_prompts(block, key: str) -> None:
    assert block(key)[0]

    assert block(key, 0)[0] == []


@pytest.mark.rule("CG-08")
def test_a_budget_that_is_not_a_whole_number_warns_and_uses_the_default(block, project_cfg: pathlib.Path) -> None:
    wrong = []
    for key in BLOCKS:
        expected, quiet = block(key)
        out, err = block(key, "plenty")
        warnings = [line for line in err if key in line and str(project_cfg) in line]
        if out != expected or len(warnings) != 1 or len(err) != len(quiet) + 1:
            wrong.append((key, out, err))

    assert wrong == []


# -- doc links -----------------------------------------------------------------


@pytest.mark.rule("CG-08")
@pytest.mark.parametrize("docs", ["turned off", "failing"])
def test_doc_links_change_neither_the_state_nor_the_coverage_nor_the_ranks(
    two_project_root: pathlib.Path,
    project_cfg: pathlib.Path,
    checkout: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    docs: str,
) -> None:
    where = {"root": checkout, "kanban_root": two_project_root}

    def build() -> tuple[str, dict[str, object]]:
        assert builder.cold_build(PROJECT, checkout, kanban_root=two_project_root).built
        status = query.status(PROJECT, **where)
        ranked = repomap.repo_map(PROJECT, **where)["entries"]
        return status["docs"]["state"], {
            "state": (status["state"], status["state_reason"]),
            "coverage": status["coverage"],
            "ranks": [(entry["qualified_name"], entry["rank"]) for entry in ranked],
        }

    linked_docs, linked = build()
    if docs == "turned off":
        set_codegraph(project_cfg, doc_links="false")
    else:

        def unreadable(*_args: object) -> None:
            raise OSError("a doc could not be read")

        monkeypatch.setattr(builder, "link_docs", unreadable)
    other_docs, other = build()

    assert linked_docs == "indexed" and other_docs != "indexed"
    assert other == linked


@pytest.mark.rule("CG-08")
def test_the_doc_list_leaves_out_a_doc_that_names_a_definition_only_in_prose(
    two_project_root: pathlib.Path, project_cfg: pathlib.Path, checkout: pathlib.Path
) -> None:
    builder.cold_build(PROJECT, checkout, kanban_root=two_project_root)

    listed = doc_list.doc_list_text(PROJECT, checkout, kanban_root=two_project_root).text

    assert "docs/a.md: " in listed
    assert "docs/prose.md" not in listed


@pytest.mark.rule("CG-08")
def test_a_doc_whose_name_holds_a_tab_or_a_line_break_is_one_line_of_the_doc_list() -> None:
    mentions = [
        {"doc": "docs/odd\nname.md", "line": 3, "token": "area"},
        {"doc": "docs/tab\there.md", "line": 5, "token": "area"},
        {"doc": "docs/a.md", "line": 7, "token": "area"},
    ]

    lines = doc_list.doc_lines(mentions)

    assert lines == ["docs/a.md: 7 area", "docs/odd\\nname.md: 3 area", "docs/tab\\there.md: 5 area"]
    assert all("\n" not in line and "\t" not in line for line in lines)
