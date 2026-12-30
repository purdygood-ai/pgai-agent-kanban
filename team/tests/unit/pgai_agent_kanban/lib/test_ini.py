"""Tests of pgai_agent_kanban/lib/ini.py: what Python says of a disabled project, and how one setting is changed.

The bash reader answers the same questions in tests/unit/scripts/lib/test_projects_cfg_sh.py; the expected
answers here are the same rule's.
"""

from __future__ import annotations

import pathlib
import subprocess

import pytest

from pgai_agent_kanban.lib import ini


def write_registry(root: pathlib.Path, subject_lines: str, above: str = "") -> pathlib.Path:
    """A root whose registry holds ``subject``, its section holding *subject_lines*, and a plain ``neighbor``."""
    text = f"{above}[project:subject]\npriority = 1\n{subject_lines}\n[project:neighbor]\npriority = 2\n"
    (root / "projects.cfg").write_text(text, encoding="utf-8")
    return root


def working(root: pathlib.Path) -> dict[str, bool]:
    return {name: ini.project_enabled(root, name) for name in ("subject", "neighbor")}


@pytest.mark.rule("CFG-08")
def test_only_true_or_nothing_enables_a_project_and_any_other_word_is_not_recognized():
    # The value as written, then: enabled, recognized.
    want = {
        None: (True, True),
        "": (True, True),
        "true": (True, True),
        "true  # running": (True, True),
        "false": (False, True),
        "false  # parked": (False, True),
        "True": (False, False),
        "False": (False, False),
        "on": (False, False),
        "yes": (False, False),
    }

    assert {raw: ini.parse_project_enabled(raw) for raw in want} == want


@pytest.mark.rule("CFG-08")
@pytest.mark.parametrize(
    "setting",
    [
        pytest.param("    enabled = false", id="indented"),
        pytest.param("# set enabled = true to resume\nenabled = false", id="comment-line-above"),
    ],
)
def test_a_disabled_project_is_off_without_a_warning_and_its_neighbor_is_on(tmp_path, capsys, setting):
    root = write_registry(tmp_path, setting)

    assert working(root) == {"subject": False, "neighbor": True}
    assert capsys.readouterr().err == ""


@pytest.mark.rule("CFG-08")
@pytest.mark.parametrize(
    ("above", "setting"),
    [
        pytest.param("", "parked by the operator\nenabled = false", id="note-line-above"),
        pytest.param("old-project:3\n", "enabled = false", id="stray-line-above-the-first-section"),
    ],
)
def test_a_line_that_is_no_setting_leaves_a_disabled_project_off_and_its_neighbor_on(tmp_path, above, setting):
    assert working(write_registry(tmp_path, setting, above)) == {"subject": False, "neighbor": True}


@pytest.mark.rule("CFG-08")
@pytest.mark.parametrize("value", ["on", "yes", "True", "False"])
def test_another_spelling_is_refused_once_the_project_is_off_and_the_remedy_clears_it(tmp_path, capsys, value):
    root = write_registry(tmp_path, f"enabled={value}")

    assert [working(root), working(root)] == [{"subject": False, "neighbor": True}] * 2
    lines = capsys.readouterr().err.splitlines()
    assert len(lines) == 3
    assert lines[0].split() == ["error:", ini.PROJECT_ENABLED_NOT_A_BOOLEAN]
    assert "subject" in lines[1] and f"'{value}'" in lines[1] and str(root / "projects.cfg") in lines[1]
    remedy = lines[2].removeprefix("remedy:").strip()
    assert subprocess.run(["bash", "-c", remedy], check=False).returncode == 0
    assert working(root) == {"subject": False, "neighbor": True}
    assert ini.parse_project_enabled(ini.projects_registry(root)[0].options["enabled"]) == (False, True)
    assert capsys.readouterr().err == ""


@pytest.mark.rule("CFG-08")
def test_a_disabled_project_is_still_in_the_listing(tmp_path):
    root = write_registry(tmp_path, "enabled = false")

    assert [entry.name for entry in ini.projects_registry(root)] == ["subject", "neighbor"]


@pytest.mark.rule("CFG-08")
@pytest.mark.parametrize(
    "registry",
    [
        pytest.param(None, id="missing"),
        pytest.param("", id="empty"),
        pytest.param(
            "# no project yet\npriority = 1\nenabled = true\n",
            id="no-section",
        ),
    ],
)
def test_a_registry_with_no_project_section_lists_none(tmp_path, registry):
    if registry is not None:
        (tmp_path / "projects.cfg").write_text(registry, encoding="utf-8")

    assert ini.projects_registry(tmp_path) == []


@pytest.mark.rule("CFG-02")
def test_a_key_written_twice_gives_its_first_value_and_one_notice_however_often_it_is_read(tmp_path, capsys):
    cfg = tmp_path / "kanban.cfg"
    cfg.write_text("[providers]\nactive = claude\nactive = codex\nother = 1\n", encoding="utf-8")

    values = [ini.get_value(cfg, "providers", key) for key in ("active", "other", "active")]

    assert values == ["claude", "1", "claude"]
    [notice] = capsys.readouterr().err.splitlines()
    assert "duplicate key active" in notice
    assert str(cfg) in notice


@pytest.mark.rule("CFG-02")
@pytest.mark.parametrize(
    "text", [pytest.param(None, id="absent"), pytest.param("dev_tree_path = /srv/tree\n", id="no-section-header")]
)
def test_a_project_cfg_absent_or_without_a_header_gives_the_default_and_no_notice(tmp_path, capsys, text):
    cfg = tmp_path / "project.cfg"
    if text is not None:
        cfg.write_text(text, encoding="utf-8")

    assert ini.get_value(cfg, "project", "dev_tree_path", "none") == "none"
    assert ini.fault_notice(cfg) is None
    assert capsys.readouterr().err == ""


@pytest.mark.rule("CFG-02")
def test_load_still_refuses_a_section_written_twice_and_the_notice_names_the_file(tmp_path):
    cfg = tmp_path / "kanban.cfg"
    cfg.write_text("[s]\nk = 1\n[s]\nk = 2\n", encoding="utf-8")

    with pytest.raises(ini.DUPLICATE_ERRORS):
        ini.load(cfg)
    assert ini.fault_notice(cfg) == ini.fault_notice(cfg) == ini.first_duplicate(cfg)


@pytest.mark.rule("CFG-02")
def test_a_value_holding_a_byte_that_is_not_utf8_reads_and_prints_back_as_that_byte(tmp_path, capsysbinary):
    cfg = tmp_path / "kanban.cfg"
    cfg.write_bytes(b"[paths]\ntmp_root = /donn\xe9es\n")

    value = ini.read_line_value(cfg, "paths", "tmp_root")
    status = ini.main(["get", str(cfg), "paths", "tmp_root"])

    assert value is not None and value.encode("utf-8", "surrogateescape") == b"/donn\xe9es"
    assert status == 0
    assert capsysbinary.readouterr().out == b"paths\ttmp_root\tset\t/donn\xe9es\n"


@pytest.mark.rule("CFG-02")
@pytest.mark.parametrize(
    ("above", "subject_lines", "below"),
    [
        pytest.param(b"# caf\xe9 notes\n", b"", b"", id="comment-above-the-first-section"),
        pytest.param(b"", b"description = caf\xe9\n", b"", id="description"),
        pytest.param(b"", b"", b"[project:caf\xe9]\npriority = 0\n", id="section-name"),
        pytest.param(b"", b"description = caf\xc3\xa9\n", b"", id="valid-utf8"),
    ],
)
def test_a_registry_byte_that_is_not_utf8_costs_no_other_project_or_value(tmp_path, above, subject_lines, below):
    (tmp_path / "projects.cfg").write_bytes(
        above
        + b"[project:subject]\npriority = 1\n"
        + subject_lines
        + b"[project:neighbor]\npriority = 2\nenabled = false\n"
        + below
    )

    entries = ini.projects_registry(tmp_path)

    assert [(entry.name, entry.priority) for entry in entries] == [("subject", 1), ("neighbor", 2)]
    assert working(tmp_path) == {"subject": True, "neighbor": False}
    if subject_lines == b"description = caf\xc3\xa9\n":
        assert entries[0].options["description"] == "café"


@pytest.mark.rule("VER-03", "PROV-02", "TEST-20")
@pytest.mark.parametrize(
    ("line", "delimiter", "changed"),
    [
        pytest.param("max_patch = 21  # agreed until March", "=", "max_patch=40  # agreed until March", id="hash"),
        pytest.param("max_patch = 21\t; ask first", " = ", "max_patch = 40\t; ask first", id="semicolon"),
        pytest.param("max_patch = # set me", " = ", "max_patch = 40 # set me", id="only-a-comment"),
        pytest.param("max_patch = a#b", "=", "max_patch=40", id="hash-inside-the-value"),
        pytest.param("max_patch = #378ADD  # colour", "=", "max_patch=40  # colour", id="value-starting-with-a-hash"),
    ],
)
def test_a_changed_setting_keeps_the_comment_that_stood_beside_its_value(line, delimiter, changed):
    text = f"# notes\n[versioning]\n{line}\nmax_minor = 13\n"

    after = ini.set_line_value(text, "versioning", "max_patch", "40", delimiter=delimiter)

    assert after == text.replace(line, changed)
    assert ini.strip_inline_comment(changed.partition("=")[2]) == "40"


@pytest.mark.rule("VER-03", "PROV-02", "TEST-20")
@pytest.mark.parametrize(
    ("before", "after"),
    [
        pytest.param(
            "[a]\r\nkey = 1\r\nother = 2\r\n", "[a]\r\nkey = 9\r\nother = 2\r\n", id="changed-line-keeps-crlf"
        ),
        pytest.param("[a]\nkey = 1\nother = 2\n", "[a]\nkey = 9\nother = 2\n", id="lf-file-stays-lf"),
        pytest.param(
            "[a]\nkey = 1\r\nother = 2\n[b]\r\n", "[a]\nkey = 9\r\nother = 2\n[b]\r\n", id="mixed-endings-kept"
        ),
        pytest.param("[a]\r\nother = 2\r\n", "[a]\r\nother = 2\r\nkey = 9\r\n", id="added-after-a-crlf-line"),
        pytest.param("[a]\r\n", "[a]\r\nkey = 9\r\n", id="added-after-a-crlf-header"),
        pytest.param("[a]\r\nother = 2\n", "[a]\r\nother = 2\nkey = 9\n", id="added-after-an-lf-line"),
        pytest.param("[b]\r\nx = 1\r\n", "[b]\r\nx = 1\r\n\r\n[a]\r\nkey = 9\r\n", id="section-added-crlf"),
    ],
)
def test_a_changed_or_added_setting_keeps_the_line_endings_of_the_file(before, after):
    assert ini.set_line_value(before, "a", "key", "9") == after


@pytest.mark.rule("VER-03", "PROV-02", "TEST-20")
def test_an_absent_key_is_added_with_no_comment_and_every_other_line_kept():
    text = "[a]\nother = 2  # a note\n\n[b]\nkey = 1  # not this one\n"

    after = ini.set_line_value(text, "a", "key", "9")

    assert after == "[a]\nother = 2  # a note\nkey = 9\n\n[b]\nkey = 1  # not this one\n"


@pytest.mark.rule("VER-03", "PROV-02", "TEST-20")
def test_a_settings_file_is_read_with_its_line_endings_untranslated(tmp_path):
    cfg = tmp_path / "project.cfg"
    cfg.write_bytes(b"[a]\r\nkey = 1\r\nother = 2\n")

    text = ini.read_text_as_written(cfg)

    assert text == "[a]\r\nkey = 1\r\nother = 2\n"
    assert ini.read_line_value(cfg, "a", "key") == "1"
