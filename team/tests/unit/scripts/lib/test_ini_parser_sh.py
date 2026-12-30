"""Tests of team/scripts/lib/ini_parser.sh: what a config key reads as, in bash and in Python, and in a load scope."""

from __future__ import annotations

import pathlib
import shlex

import pytest

from pgai_agent_kanban.lib import ini
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import run_bash

STRICT = "set -euo pipefail\n"
LOAD_PARSER = STRICT + "source scripts/lib/ini_parser.sh\n"
LOAD_CONFIG_LOADER = STRICT + "source scripts/lib/config_loader.sh\n"
LOAD_REGISTRY = STRICT + "source scripts/lib/project_paths.sh; source scripts/lib/projects.sh\n"
DEFAULT = "the-default"


def bash_lines(tmp_path: pathlib.Path, script: str, *path_dirs: pathlib.Path, **env: object) -> list[str]:
    """The lines *script* prints; the test fails when it exits non-zero. Each *env* value is a shell variable."""
    env_map = {name: str(value) for name, value in env.items()}
    base = build_scrubbed_env(home_dir=tmp_path, extra_path_dirs=path_dirs, extra_env=env_map)
    result = run_bash(tmp_path, script, base_env=base)
    assert result.returncode == 0, result.stderr
    return result.stdout.splitlines()


def write_cfg(tmp_path: pathlib.Path, text: str | bytes) -> pathlib.Path:
    cfg = tmp_path / "some.cfg"
    cfg.write_bytes(text if isinstance(text, bytes) else text.encode("utf-8"))
    return cfg


def read_in_bash_and_python(
    tmp_path: pathlib.Path, cfg: pathlib.Path, keys: list[tuple[str, str]]
) -> dict[str, list[str]]:
    """What each reader answers for every (section, key) of *keys*, DEFAULT being the caller's default."""
    reads = "".join(
        f'value=$(read_ini "$CFG" {shlex.quote(section)} {shlex.quote(key)} {DEFAULT}); echo "$value"\n'
        for section, key in keys
    )
    script = f"{LOAD_PARSER}{{ {reads}}} | cat -v\n"  # cat -v: a byte that is not UTF-8 prints as text
    lines = [ini.read_line_value(cfg, section, key) for section, key in keys]
    return {
        "read_ini": bash_lines(tmp_path, script, CFG=cfg),
        "get_value": [ini.get_value(cfg, section, key, DEFAULT) for section, key in keys],
        "read_line_value": [DEFAULT if value is None else value for value in lines],
    }


def everywhere(values: list[str]) -> dict[str, list[str]]:
    """*values* as the answer of every reader."""
    return {"read_ini": values, "get_value": values, "read_line_value": values}


@pytest.mark.rule("CFG-01")
@pytest.mark.parametrize(
    ("text", "want"),
    [
        pytest.param("[s]\n \tk \t= \t two words \t\n", "two words", id="surrounding-blanks"),
        pytest.param("[s]\nk = 5  # note\n", "5", id="hash-comment"),
        pytest.param("[s]\nk = 5\t; note\n", "5", id="semicolon-comment"),
        pytest.param("[s]\r\nk = 5\r\n", "5", id="crlf"),
        pytest.param("[s]\nk = #378ADD  # blue\n", "#378ADD", id="value-starting-with-hash"),
        pytest.param("[s]\nk = # note\n", "", id="nothing-but-a-comment"),
        pytest.param("[s]\nk = a=b = c\n", "a=b = c", id="equals-sign-in-the-value"),
        pytest.param(b"[s]\n# caf\xe9\nk = 5\n", "5", id="byte-not-utf8-in-a-comment-line"),
        pytest.param(b"[s]\nk = 5  # caf\xe9 hours\n", "5", id="byte-not-utf8-in-an-inline-comment"),
        pytest.param(b"[s]  ; caf\xe9\nk = 5\n", "5", id="byte-not-utf8-in-a-comment-behind-the-header"),
        pytest.param("k = 5\n[s]\nother = 6\n", DEFAULT, id="key-above-the-first-header"),
        pytest.param("[s]\nother = 6\n", DEFAULT, id="key-absent"),
        pytest.param("[other]\nk = 6\n", DEFAULT, id="section-absent"),
    ],
)
def test_a_key_reads_as_its_bare_value_or_the_default(tmp_path, text, want):
    cfg = write_cfg(tmp_path, text)

    assert read_in_bash_and_python(tmp_path, cfg, [("s", "k")]) == everywhere([want])


@pytest.mark.rule("CFG-01")
def test_a_value_of_utf8_letters_reads_back_byte_for_byte(tmp_path):
    cfg = write_cfg(tmp_path, "[s]\ndisplay_name = café  # the shop\n")

    lines = bash_lines(tmp_path, LOAD_PARSER + 'read_ini "$CFG" s display_name; echo\n', CFG=cfg)

    assert lines == ["café"]


@pytest.mark.rule("CFG-01")
def test_a_key_of_a_dotted_section_is_read_from_that_section_alone(tmp_path):
    cfg = write_cfg(tmp_path, "[models]\nk = 1\n[modelsXclaude]\nk = 2\n[models.claude]\nk = 3\n")

    assert read_in_bash_and_python(tmp_path, cfg, [("models.claude", "k")]) == everywhere(["3"])


@pytest.mark.rule("CFG-01")
def test_every_key_of_a_missing_file_reads_as_the_default(tmp_path):
    assert read_in_bash_and_python(tmp_path, tmp_path / "missing.cfg", [("s", "k")]) == everywhere([DEFAULT])


@pytest.mark.rule("CFG-01")
def test_the_reader_of_quoted_values_drops_the_comment_after_an_unquoted_one(tmp_path):
    cfg = write_cfg(tmp_path, "[s]\nk = two words  # note\n")

    assert bash_lines(tmp_path, LOAD_PARSER + 'read_ini_quoted "$CFG" s k; echo\n', CFG=cfg) == ["two words"]


@pytest.mark.rule("CFG-02")
def test_bash_and_python_list_the_same_sections_and_keys(tmp_path):
    cfg = write_cfg(tmp_path, "[s]  # note\r\n# off = 1\r\n  k = 1\r\n\r\n[t.u]\r\n;off = 1\r\nk=2\r\n")
    parsed = ini.load(cfg)

    listed = bash_lines(tmp_path, LOAD_PARSER + 'list_ini_sections "$CFG"; echo ==; list_ini_keys "$CFG"\n', CFG=cfg)

    assert listed == ["s", "t.u", "==", "s\tk", "t.u\tk"]
    assert [(name, list(parsed[name])) for name in parsed.sections()] == [("s", ["k"]), ("t.u", ["k"])]


@pytest.mark.rule("CFG-02")
@pytest.mark.parametrize(
    ("text", "answers"),
    [
        pytest.param("[s]  # note\nk = 1\n", {("s", "k"): "1"}, id="header-with-a-comment"),
        pytest.param("[s]\na = 1\n    k = 2\n", {("s", "a"): "1", ("s", "k"): "2"}, id="indented-key-line"),
        pytest.param("[s]\na = 1\nstray\nk = 2\n", {("s", "a"): "1", ("s", "k"): "2"}, id="stray-line"),
        pytest.param("stray\n[s]\nk = 2\n", {("s", "k"): "2"}, id="stray-line-above-the-first-header"),
        pytest.param(
            "[s]\nk = 1\n[t]\nk = 2\n[s]\nk = 3\nlate = 4\n",
            {("s", "k"): "1", ("t", "k"): "2", ("s", "late"): "4"},
            id="section-written-twice",
        ),
        pytest.param("[s]\nk = 1\nk = 2\nz = 3\n", {("s", "k"): "1", ("s", "z"): "3"}, id="key-written-twice"),
        pytest.param(
            "[ s ]\nk = 1\n[t]  # see [s]\nk = 2\n",
            {("s", "k"): "1", ("t", "k"): "2"},
            id="header-with-inner-blanks-or-a-bracket-in-its-comment",
        ),
        pytest.param("[DEFAULT]\nk = 1\n[s]\nother = 2\n", {("s", "k"): DEFAULT}, id="section-named-default"),
        pytest.param("[s]\nk = 1\n    stray\n", {("s", "k"): "1"}, id="indented-stray-line-below-a-key"),
        pytest.param(
            "[s]\n    [t]\nk = 1\n", {("s", "k"): "1", ("t", "k"): DEFAULT}, id="indented-header-below-a-header"
        ),
    ],
)
def test_bash_and_python_read_a_file_to_the_same_answer(tmp_path, text, answers):
    cfg = write_cfg(tmp_path, text)

    assert read_in_bash_and_python(tmp_path, cfg, list(answers)) == everywhere(list(answers.values()))


# No document says whether such a line sets the key, so only the agreement of the readers is asserted.
@pytest.mark.rule("CFG-02")
@pytest.mark.parametrize(
    "text",
    [
        pytest.param("[s]\nPort = 1\n", id="key-in-another-case"),
        pytest.param("[s]\nport: 1\n", id="colon-in-place-of-the-equals-sign"),
    ],
)
def test_bash_and_python_agree_on_whether_an_unusual_line_sets_the_key(tmp_path, text):
    answers = read_in_bash_and_python(tmp_path, write_cfg(tmp_path, text), [("s", "port")])

    assert answers == everywhere(answers["read_ini"])


def registry_in_bash_and_python(tmp_path: pathlib.Path, registry: str) -> dict[str, list[tuple[str, str]]]:
    """Each listed project with its description, in listing order, as either registry reader gives them."""
    (tmp_path / "projects.cfg").write_text(registry, encoding="utf-8")
    script = LOAD_REGISTRY + (
        "names=$(projects_cfg_list)\n"
        'for name in $names; do echo "$name|$(projects_cfg_field "$name" description || true)"; done\n'
    )
    lines = bash_lines(tmp_path, script, PGAI_AGENT_KANBAN_ROOT_PATH=tmp_path)
    return {
        "bash": [tuple(line.split("|")) for line in lines],
        "python": [(entry.name, entry.options.get("description", "")) for entry in ini.projects_registry(tmp_path)],
    }


@pytest.mark.rule("CFG-02")
@pytest.mark.parametrize(
    ("registry", "want"),
    [
        pytest.param(
            "[project:one]\npriority = 1\ndescription = first\n"
            "[project:two]\npriority = 2\ndescription = middle\n"
            "[project:one]\npriority = 3\n"
            "[project:two]\ndescription = last\n",
            [("two", "last"), ("one", "first")],
            id="project-section-written-twice",
        ),
        pytest.param(
            "[project:one]\npriority = 2\ndescription = first\n"
            "[project:bad.name]\npriority = 0\ndescription = dotted\n"
            "[project:My_App]\npriority = 0\ndescription = capitals\n"
            "[project:]\npriority = 0\ndescription = nameless\n"
            "[project:two]\npriority = 1\ndescription = last\n",
            [("two", "last"), ("one", "first")],
            id="rejected-project-names",
        ),
        pytest.param(
            "[project:one]\npriority = 1\nstray\ndescription = first\n[project:two]\npriority = 2\n",
            [("one", "first"), ("two", "")],
            id="stray-line",
        ),
        pytest.param(
            "old-project:3\n[project:one]\npriority = 1\ndescription = first\n[project:two]\npriority = 2\n",
            [("one", "first"), ("two", "")],
            id="colon-line-above-the-first-section",
        ),
        pytest.param(
            "priority = 0\ndescription = top\n[project:one]\npriority = 1\n[project:two]\npriority = 2\n",
            [("one", ""), ("two", "")],
            id="setting-above-the-first-section",
        ),
        pytest.param(
            "[project:one]\npriority = 1\ndescription = first\n    and more words\n[project:two]\npriority = 2\n",
            [("one", "first"), ("two", "")],
            id="value-over-two-lines",
        ),
    ],
)
def test_bash_and_python_list_the_same_projects_with_the_same_values(tmp_path, registry, want):
    assert registry_in_bash_and_python(tmp_path, registry) == {"bash": want, "python": want}


@pytest.mark.rule("CFG-09")
@pytest.mark.parametrize("load", ["load_config", "config_export_tunables", "config_startup_prelude"])
def test_one_load_reads_the_config_file_once(tmp_path, recording_shims, load):
    cfg = tmp_path / "kanban.cfg"
    cfg.write_text("[chain]\npm_mode = manual\n[discovery]\nsettle_seconds = 7\n", encoding="utf-8")
    awk = recording_shims.add("awk", passthrough=True)
    argument = tmp_path if load == "config_startup_prelude" else cfg

    bash_lines(tmp_path, LOAD_CONFIG_LOADER + f'{load} "$ARGUMENT"\n', recording_shims.bin_dir, ARGUMENT=argument)

    assert len([call for call in awk.calls if str(cfg) in call]) == 1


# One key per reading rule: section, key, what it reads as.
SCOPE_CFG = (
    "above = 1\r\n[s]\r\n  k = 2  # note\r\ncolor = #378ADD\r\nempty =\r\npair = a=b\r\n"
    "[t]\r\nk = 3\r\n[s]\r\nk = 4\r\nlate = 5\r\n"
)
SCOPE_ANSWERS = {
    ("s", "k"): "2",
    ("s", "color"): "#378ADD",
    ("s", "empty"): "",
    ("s", "pair"): "a=b",
    ("s", "late"): "5",
    ("t", "k"): "3",
    ("s", "above"): DEFAULT,
    ("t", "late"): DEFAULT,
    ("absent", "k"): DEFAULT,
}


@pytest.mark.rule("CFG-09")
def test_a_value_read_inside_a_load_equals_a_per_key_read(tmp_path):
    cfg = write_cfg(tmp_path, SCOPE_CFG)
    reads = "".join(
        f'value=$(read_ini "$CFG" {section} {key} {DEFAULT}); echo "$value"\n'
        f'read_ini_into value "$CFG" {section} {key} {DEFAULT}; echo "$value"\n'
        for section, key in SCOPE_ANSWERS
    )

    lines = bash_lines(tmp_path, f'{LOAD_PARSER}{reads}ini_scope_open "$CFG"\n{reads}', CFG=cfg)

    per_key, inside = lines[: len(lines) // 2], lines[len(lines) // 2 :]
    assert inside == per_key == [value for value in SCOPE_ANSWERS.values() for _reader in range(2)]


@pytest.mark.rule("CFG-09")
def test_an_edit_is_seen_on_the_next_read_after_a_load_of_the_config(tmp_path):
    cfg = write_cfg(tmp_path, "[chain]\npm_mode = manual\n")
    script = """load_config "$CFG"
config_get chain pm_mode; echo
printf '[chain]\\npm_mode = automatic\\n' > "$CFG"
config_get chain pm_mode; echo
"""

    assert bash_lines(tmp_path, LOAD_CONFIG_LOADER + script, CFG=cfg) == ["manual", "automatic"]


@pytest.mark.rule("CFG-09")
def test_an_edit_during_a_load_is_seen_only_once_the_outermost_load_has_ended(tmp_path):
    cfg = write_cfg(tmp_path, "[s]\nk = before\n")
    script = """ini_scope_open "$CFG"
printf '[s]\\nk = after\\n' > "$CFG"
ini_scope_open "$CFG"
read_ini "$CFG" s k; echo
ini_scope_close "$CFG"
read_ini "$CFG" s k; echo
ini_scope_close "$CFG"
read_ini "$CFG" s k; echo
"""

    assert bash_lines(tmp_path, LOAD_PARSER + script, CFG=cfg) == ["before", "before", "after"]


@pytest.mark.rule("CFG-09")
def test_a_write_during_a_load_is_what_the_writer_reads_next(tmp_path):
    cfg = write_cfg(tmp_path, "[s]\nk = before\nother = 1\n")
    script = """ini_scope_open "$CFG"
write_ini "$CFG" s k after
read_ini "$CFG" s k; echo
read_ini "$CFG" s other; echo
"""

    assert bash_lines(tmp_path, LOAD_PARSER + script, CFG=cfg) == ["after", "1"]
