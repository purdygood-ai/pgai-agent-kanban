"""Tests of pgai_agent_kanban/lib/integration_level.py: how a project's integration test level is read."""

from __future__ import annotations

import builtins
import errno
import io
import os
from pathlib import Path

import pytest

from pgai_agent_kanban.lib import integration_level


def _project(tmp_path: Path, cfg: str | None) -> Path:
    """A project folder whose project.cfg holds *cfg*; no project.cfg when *cfg* is None."""
    if cfg is not None:
        (tmp_path / "project.cfg").write_text(cfg, encoding="utf-8")
    return tmp_path


@pytest.mark.rule("TEST-20")
@pytest.mark.parametrize(
    ("written", "level"),
    [("off", "off"), ("standard", "standard"), ("full", "full"), ('"full"', "full"), ("'off'", "off"), ("OFF", "off")],
)
def test_an_accepted_value_reads_as_its_level_quoted_or_in_upper_case(tmp_path, written, level):
    read = integration_level.read_project_level(_project(tmp_path, f"[testing]\nintegration_tests = {written}\n"))
    assert (read.level, read.warning) == (level, "")


@pytest.mark.rule("TEST-20")
@pytest.mark.parametrize(
    "cfg",
    [None, "[project]\nproject_name = demo\n", "[testing]\npre_merge_command =\n", "[testing]\nintegration_tests =\n"],
    ids=["no project.cfg", "no section", "no key", "blank value"],
)
def test_an_absent_value_reads_standard_silently(tmp_path, capsys, cfg):
    assert integration_level.main(["read", str(_project(tmp_path, cfg))]) == 0
    assert capsys.readouterr() == ("standard\n", "")


@pytest.mark.rule("TEST-20")
def test_an_invalid_value_reads_standard_with_one_warning_and_no_refusal(tmp_path, capsys):
    assert integration_level.main(["read", str(_project(tmp_path, "[testing]\nintegration_tests = fast\n"))]) == 0
    out, err = capsys.readouterr()
    assert out == "standard\n"
    assert len(err.splitlines()) == 1
    assert "fast" in err and str(tmp_path / "project.cfg") in err


@pytest.mark.rule("TEST-20")
def test_a_config_that_cannot_be_read_reads_standard_with_one_warning(tmp_path):
    # A folder in the file's place fails every open, for root as well.
    unreadable = tmp_path / "project.cfg"
    unreadable.mkdir()
    read = integration_level.read_level(unreadable)
    assert read.level == "standard"
    assert len(read.warning.splitlines()) == 1
    assert str(unreadable) in read.warning


@pytest.mark.rule("TEST-20")
@pytest.mark.parametrize(
    ("cfg", "shown"),
    [
        ("[testing]\nintegration_tests = standard\n", "standard"),
        ("[testing]\n", "standard (default)"),
        ("[testing]\nintegration_tests = fast\n", "standard (invalid value 'fast')"),
    ],
    ids=["set", "default", "invalid"],
)
def test_the_shown_level_marks_the_default_and_an_invalid_value(tmp_path, cfg, shown):
    assert integration_level.read_project_level(_project(tmp_path, cfg)).display == shown


@pytest.mark.rule("CFG-04")
@pytest.mark.parametrize("value", ["on", "full off"], ids=["a switch word", "two levels"])
def test_a_value_outside_the_set_is_named_in_one_warning_and_the_default_is_used(tmp_path, capsys, value):
    assert integration_level.main(["read", str(_project(tmp_path, f"[testing]\nintegration_tests = {value}\n"))]) == 0
    out, err = capsys.readouterr()
    assert out == "standard\n"
    assert len(err.splitlines()) == 1
    assert "integration_tests" in err and f"'{value}'" in err


def _close_folder(patch: pytest.MonkeyPatch, folder: Path) -> None:
    """Refuse every look inside *folder*, as for a user who may not search it (root may search any)."""

    def refusing(real):
        def call(path, *args, **kwargs):
            if isinstance(path, (str, os.PathLike)) and folder in Path(path).parents:
                raise PermissionError(errno.EACCES, os.strerror(errno.EACCES), str(path))
            return real(path, *args, **kwargs)

        return call

    for module, name in ((os, "stat"), (os, "open"), (io, "open"), (builtins, "open")):
        patch.setattr(module, name, refusing(getattr(module, name)))


@pytest.mark.rule("TEST-20")
def test_a_project_folder_that_cannot_be_searched_reads_standard_with_one_warning(tmp_path, capsys):
    project = tmp_path / "closed"
    project.mkdir()
    _project(project, "[testing]\nintegration_tests = full\n")
    with pytest.MonkeyPatch.context() as patch:
        _close_folder(patch, project)
        status = integration_level.main(["read", str(project)])
    out, err = capsys.readouterr()
    assert (status, out) == (0, "standard\n")
    assert len(err.splitlines()) == 1
    assert str(project) in err
