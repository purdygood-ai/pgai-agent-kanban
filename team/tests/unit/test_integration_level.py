"""
test_integration_level.py — pgai_agent_kanban.lib.integration_level, the one
rule for reading a project's [testing] integration_tests.

Coverage:

  1. classify: blank or absent reads standard (default form); off, standard
     and full read as themselves after trimming blanks and one pair of
     matching quotes, in any case; anything else reads standard (invalid
     form). It never raises.
  2. display and warning: the --show forms (off, full, standard,
     standard (default), standard (invalid value 'fast'),
     standard (unreadable file)); a warning only for an invalid value or an
     unreadable file, naming the file, the value and the accepted set.
  3. read_level / read_project_level: no config file, project.cfg, the
     legacy PROJECT.cfg fallback, and a file that cannot be read.
  4. The CLI: prints the level, at most one warning line on stderr, exits 0
     for every value; a wrong argument list exits 2 with the usage line.

Every project directory is a throwaway under tmp_path.
"""

from __future__ import annotations

import os
import pathlib
import subprocess
import sys

import pytest

from pgai_agent_kanban.lib import integration_level as il
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env

_TEAM_DIR = pathlib.Path(__file__).resolve().parents[2]


# ---------------------------------------------------------------------------
# 1. classify
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "raw, level, form",
    [
        (None, "standard", il.FORM_DEFAULT),
        ("", "standard", il.FORM_DEFAULT),
        ("   ", "standard", il.FORM_DEFAULT),
        ('""', "standard", il.FORM_DEFAULT),
        ("off", "off", il.FORM_ACCEPTED),
        ("standard", "standard", il.FORM_ACCEPTED),
        ("full", "full", il.FORM_ACCEPTED),
        (" FULL ", "full", il.FORM_ACCEPTED),
        ("'Off'", "off", il.FORM_ACCEPTED),
        ("fast", "standard", il.FORM_INVALID),
        ("true", "standard", il.FORM_INVALID),
        ("full-ish", "standard", il.FORM_INVALID),
    ],
)
def test_classify_reads_every_value_without_raising(raw, level, form):
    resolved = il.classify(raw)
    assert (resolved.level, resolved.form) == (level, form)
    assert resolved.level in il.LEVELS


def test_the_accepted_set_and_default_are_the_documented_ones():
    assert il.LEVELS == ("off", "standard", "full")
    assert il.DEFAULT_LEVEL == "standard"
    assert (il.SECTION, il.KEY) == ("testing", "integration_tests")


# ---------------------------------------------------------------------------
# 2. display and warning
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "resolved, display",
    [
        (il.classify("off"), "off"),
        (il.classify("full"), "full"),
        (il.classify("standard"), "standard"),
        (il.classify(""), "standard (default)"),
        (il.classify("fast"), "standard (invalid value 'fast')"),
        (il.IntegrationLevel("standard", il.FORM_UNREADABLE, "", "/x/project.cfg"), "standard (unreadable file)"),
    ],
)
def test_display_gives_the_show_forms(resolved, display):
    assert resolved.display == display


def test_only_an_invalid_value_or_an_unreadable_file_warns():
    for raw in (None, "", "off", "standard", "full"):
        assert il.classify(raw, source="/x/project.cfg").warning == "", raw
    invalid = il.classify("fast", source="/x/project.cfg").warning
    assert "/x/project.cfg" in invalid and "'fast'" in invalid and "off, standard, full" in invalid
    assert "reading standard" in invalid and "\n" not in invalid
    unreadable = il.IntegrationLevel("standard", il.FORM_UNREADABLE, "", "/x/project.cfg").warning
    assert "cannot read /x/project.cfg" in unreadable and "reading standard" in unreadable


# ---------------------------------------------------------------------------
# 3. read_level / read_project_level
# ---------------------------------------------------------------------------


def test_no_config_file_reads_the_default(tmp_path):
    assert il.read_level(None) == il.IntegrationLevel("standard", il.FORM_DEFAULT)
    assert il.read_project_level(tmp_path).form == il.FORM_DEFAULT


def test_project_cfg_is_read_under_its_testing_section(tmp_path):
    (tmp_path / "project.cfg").write_text(
        "[release]\nintegration_tests = off\n\n[testing]\nintegration_tests = full  # public tag\n",
        encoding="utf-8",
    )
    resolved = il.read_project_level(tmp_path)
    assert (resolved.level, resolved.form, resolved.source) == ("full", il.FORM_ACCEPTED, str(tmp_path / "project.cfg"))


def test_a_legacy_project_cfg_answers_its_bare_line(tmp_path):
    (tmp_path / "PROJECT.cfg").write_text("integration_tests='off'\n", encoding="utf-8")
    assert il.read_project_level(tmp_path).level == "off"


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads a mode-000 file")
def test_an_unreadable_project_cfg_reads_standard_in_the_unreadable_form(tmp_path):
    cfg = tmp_path / "project.cfg"
    cfg.write_text("[testing]\nintegration_tests = full\n", encoding="utf-8")
    cfg.chmod(0o000)
    try:
        resolved = il.read_project_level(tmp_path)
    finally:
        cfg.chmod(0o644)
    assert (resolved.level, resolved.form, resolved.source) == ("standard", il.FORM_UNREADABLE, str(cfg))


# ---------------------------------------------------------------------------
# 4. The CLI
# ---------------------------------------------------------------------------


def _cli(tmp_path: pathlib.Path, *args: str) -> subprocess.CompletedProcess:
    env = build_scrubbed_env(
        home_dir=tmp_path / "home",
        extra_env={"PYTHONPATH": str(_TEAM_DIR), "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "tmp")},
    )
    return subprocess.run(
        [sys.executable, "-m", "pgai_agent_kanban.lib.integration_level", *args],
        capture_output=True,
        text=True,
        env=env,
        cwd=str(tmp_path),
        stdin=subprocess.DEVNULL,
        timeout=60,
    )


@pytest.mark.parametrize(
    "body, stdout, warnings",
    [
        (None, "standard\n", 0),
        ("[testing]\nintegration_tests = off\n", "off\n", 0),
        ("[testing]\nintegration_tests = full\n", "full\n", 0),
        ("[testing]\nintegration_tests = fast\n", "standard\n", 1),
    ],
    ids=["absent", "off", "full", "invalid"],
)
def test_cli_read_prints_the_level_and_at_most_one_warning(tmp_path, body, stdout, warnings):
    project = tmp_path / "proj"
    project.mkdir()
    if body is not None:
        (project / "project.cfg").write_text(body, encoding="utf-8")
    run = _cli(tmp_path, "read", str(project))
    assert (run.returncode, run.stdout) == (0, stdout), run.stderr
    assert len(run.stderr.splitlines()) == warnings, run.stderr


@pytest.mark.parametrize("args", [[], ["read"], ["show", "x"], ["read", "a", "b"]])
def test_cli_wrong_argument_list_prints_usage_and_exits_two(tmp_path, args):
    run = _cli(tmp_path, *args)
    assert run.returncode == 2
    assert "usage: python3 -m pgai_agent_kanban.lib.integration_level read PROJECT_ROOT" in run.stderr
