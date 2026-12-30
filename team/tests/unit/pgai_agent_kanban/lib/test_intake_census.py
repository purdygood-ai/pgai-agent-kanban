"""Tests of pgai_agent_kanban/lib/intake_census.py: which paths under a task's ``## Inputs`` cite a document."""

from __future__ import annotations

import pathlib
import subprocess

import pytest

from pgai_agent_kanban.lib import intake_census


@pytest.mark.rule("DISC-15")
@pytest.mark.parametrize(
    ("inputs", "named"),
    [
        pytest.param("- see /tmp/x and /k/b.md", ["/k/b.md"], id="one-word-path-after-a-word-that-is-no-path"),
        pytest.param("- `/my k/a.md` (the brief)", ["/my k/a.md"], id="spaced-path-in-backticks"),
        pytest.param("- /my k/a.md, /my k/b.md", ["/my k/a.md", "/my k/b.md"], id="two-spaced-paths-on-one-line"),
        pytest.param("- see /tmp/x and /my k/b.md.", ["/my k/b.md"], id="spaced-path-after-a-word-that-is-no-path"),
        pytest.param("- /s/my (old) link/r/a.md", ["/s/my (old) link/r/a.md"], id="spaced-path-with-brackets"),
        pytest.param('- "/k/a.md"\n- /my k/b.md\n', ["/k/a.md", "/my k/b.md"], id="one-path-per-line"),
    ],
)
def test_every_absolute_md_path_is_named_with_its_spaces_and_without_its_wrapping(inputs, named):
    found = intake_census.citing_paths(inputs)

    assert [path for path in named if path not in found] == []
    assert all(path.startswith("/") and path.endswith(".md") for path in found)


@pytest.mark.rule("DISC-15")
@pytest.mark.parametrize("folder", ["my link", "my (old) link"])
def test_a_task_naming_the_document_through_a_link_with_a_space_cites_it(tmp_path, folder):
    real = tmp_path / "kanban" / "projects" / "demo" / "requirements" / "v0.1.0-check.md"
    real.parent.mkdir(parents=True)
    real.write_text("# Check\n", encoding="utf-8")
    (tmp_path / folder).symlink_to(tmp_path / "kanban")
    linked = tmp_path / folder / "projects" / "demo" / "requirements" / "v0.1.0-check.md"

    assert intake_census.cites(f"- {linked}\n", str(real))
    assert not intake_census.cites(f"- {linked.with_name('v0.1.0-other.md')}\n", str(real))


def _task(tasks: pathlib.Path, name: str, inputs: str, state: str = "DONE") -> pathlib.Path:
    folder = tasks / name
    folder.mkdir(parents=True)
    (folder / "README.md").write_text(f"# T\n\n## Role\nTESTER\n\n## Inputs\n{inputs}\n", encoding="utf-8")
    (folder / "status.md").write_text(f"# Status\n\n## State\n{state}\n", encoding="utf-8")
    return folder / "README.md"


@pytest.mark.rule("DISC-15")
def test_a_document_no_task_names_counts_no_citing_task(tmp_path):
    req = tmp_path / "requirements" / "v0.1.0-check.md"
    _task(tmp_path / "tasks", "TESTER-20260101-001-check", f"- {req.with_name('v0.1.0-other.md')}")

    assert intake_census.sibling_census(tmp_path / "tasks", str(req)) == "ok:0"


@pytest.mark.rule("DISC-15")
def test_a_long_inputs_section_is_read_once_per_task_and_starts_no_process(tmp_path, monkeypatch):
    req = tmp_path / "my kanban" / "requirements" / "v0.1.0-check.md"
    lines = [f"- /my kanban/notes/n{index} and /my kanban/other/o{index}.md, see `/x y/z{index}`" for index in range(2000)]
    readme = _task(tmp_path / "tasks", "TESTER-20260101-001-check", "\n".join([*lines, f"- {req}"]))
    reads: list[pathlib.Path] = []
    real_read_text = pathlib.Path.read_text

    def counting_read_text(self, *args, **kwargs):
        reads.append(self)
        return real_read_text(self, *args, **kwargs)

    def no_process(*args, **kwargs):
        raise AssertionError(f"the census started a process: {args}")

    monkeypatch.setattr(pathlib.Path, "read_text", counting_read_text)
    monkeypatch.setattr(subprocess, "Popen", no_process)

    assert intake_census.sibling_census(tmp_path / "tasks", str(req)) == "ok:1"
    assert reads.count(readme) == 1
