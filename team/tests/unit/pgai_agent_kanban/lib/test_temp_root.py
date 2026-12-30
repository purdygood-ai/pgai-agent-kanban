"""Tests of pgai_agent_kanban/lib/temp_root.py: the root the Python resolver gives for each configuration."""

from __future__ import annotations

import pathlib

import pytest

from pgai_agent_kanban.lib import temp_root
from tests.fixtures.temp_root_cases import TEMP_ROOT_CASES, set_up_case


@pytest.mark.rule("TEST-02")
def test_the_python_resolver_answers_every_case_of_the_shared_table(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
):
    wrong = {}
    for case in TEMP_ROOT_CASES:
        sandbox = tmp_path / case.id
        setup = set_up_case(case, sandbox)
        with monkeypatch.context() as patch:
            for name in ("PGAI_AGENT_KANBAN_ROOT_PATH", "KANBAN_ROOT", "PGAI_AGENT_KANBAN_TEMP_DIR"):
                patch.delenv(name, raising=False)
            for name, value in {**setup.env, "HOME": str(sandbox / "home")}.items():
                patch.setenv(name, value)
            patch.chdir(sandbox)
            # The install the resolver sits in is found from its own path.
            patch.setattr(temp_root, "__file__", str(setup.install / "pgai_agent_kanban/lib/temp_root.py"))
            answers = (
                temp_root.resolve_temp_root(setup.kanban_root),
                temp_root.resolve_temp_root(setup.kanban_root, honour_override=False),
            )
        expected = (setup.expected, setup.expected_ignoring_override)
        if answers != expected:
            wrong[case.id] = (answers, expected)

    assert TEMP_ROOT_CASES and wrong == {}


def _install(path: pathlib.Path, install_id: str = "") -> str:
    """A kanban root at *path*, holding *install_id* when one is given; its canonical path."""
    path.mkdir(parents=True)
    (path / "kanban.cfg").write_text("[paths]\n", encoding="utf-8")
    if install_id:
        (path / temp_root.INSTALL_ID_FILE).write_text(f"{install_id}\n", encoding="utf-8")
    return str(path.resolve())


@pytest.mark.rule("CLEAN-17")
@pytest.mark.parametrize(
    ("named_root", "named_id", "own_id", "expected"),
    [
        pytest.param("own", "id-own", "id-own", temp_root.OWNER_OWN, id="this install where it is"),
        pytest.param("gone", "id-own", "id-own", temp_root.OWNER_MOVED, id="this install before it moved"),
        pytest.param("new", "id-own", "id-own", temp_root.OWNER_MOVED, id="a new install at the old path"),
        pytest.param("copy", "id-own", "id-own", temp_root.OWNER_FOREIGN, id="a copy that holds the same id"),
        pytest.param("own", "id-other", "id-own", temp_root.OWNER_FOREIGN, id="another id at this path"),
        pytest.param("own", "id-own", "", temp_root.OWNER_FOREIGN, id="an id while this install has none"),
        pytest.param("own", "", "id-own", temp_root.OWNER_OWN, id="no id, this path"),
        pytest.param("new", "", "id-own", temp_root.OWNER_FOREIGN, id="no id, another path that exists"),
        pytest.param("gone", "", "id-own", temp_root.OWNER_NONE, id="no id, a path that is gone"),
        pytest.param("", "", "id-own", temp_root.OWNER_NONE, id="nothing named"),
    ],
)
def test_a_marker_is_this_installs_by_its_id_wherever_the_install_is_now(
    tmp_path: pathlib.Path, named_root: str, named_id: str, own_id: str, expected: str
):
    own = _install(tmp_path / "own", own_id)
    paths = {
        "own": own,
        "gone": str(tmp_path / "gone"),
        "new": _install(tmp_path / "new", "id-new"),
        "copy": _install(tmp_path / "copy", "id-own"),
        "": "",
    }

    assert temp_root.marker_verdict(paths[named_root], named_id, own, own_id) == expected


@pytest.mark.rule("CLEAN-17")
def test_the_folder_lookup_writes_an_install_id_only_to_name_a_new_folder_of_its_own(tmp_path: pathlib.Path):
    temp = tmp_path / "temp"
    first, second = tmp_path / "first", tmp_path / "second"
    _install(first)
    _install(second)

    alone = temp_root.project_temp_dir(temp, "app", first)
    (temp / "projects/app").mkdir(parents=True)
    (temp / "projects/app" / temp_root.PROJECT_OWNER_MARKER).write_text(f"{first.resolve()}\n", encoding="utf-8")
    beside = temp_root.project_temp_dir(temp, "app", second)

    assert alone == str(temp / "projects/app")
    assert not (first / temp_root.INSTALL_ID_FILE).exists()
    second_id = temp_root.install_id(second)
    assert len(second_id) == 16
    assert beside == f"{temp}/projects/app@{temp_root._root_hash(second_id)}"
    assert temp_root.project_temp_dir(temp, "app", second) == beside
