"""
test_ini_parser_bash.py
=======================
Behavioral unit tests for team/scripts/lib/ini_parser.sh.

Tests source the shell script and invoke read_ini / write_ini via the bash
harness.  All INI files are written to tmp_path (pytest-managed); no bare
/tmp paths are used.

Behavioral requirements under test:
  read_ini:
    - Returns the value for an existing key (with leading/trailing whitespace stripped)
    - Returns a default (or empty string) when the section or key is absent
    - Handles values containing '=' characters
    - Handles section names with dots (e.g. [project.foo])
    - Ignores comment lines (# and ;) and blank lines
    - Strips an inline comment (whitespace then # or ;) from a value; what is
      left, when it is # or ; then whitespace then text ("pm = # note"), reads
      as empty; a value beginning with # or ; not followed by whitespace
      ("#378ADD", a lone "#") is kept
    - Strips the carriage return of a CRLF-saved file from every value
    - Returns exit 1 and writes to stderr for unreadable files
    - Missing file is not an error — returns default

  read_ini_quoted:
    - Answers every read_ini case above exactly as read_ini does
    - A value opening with a quote that closes on the line is the text
      between the quotes, '#' and ';' kept, the rest of the line dropped
    - An unclosed quote reads as read_ini reads it
    - Absent key or file gives the default; an unreadable file returns 1
      with a message naming read_ini_quoted

  list_ini_sections / list_ini_keys:
    - Enumerate every section header and every "<section>\t<key>" line under
      the same comment / CRLF rules read_ini applies

  write_ini:
    - Updates an existing key's value in-place
    - Adds a new key under an existing section
    - Creates a new section when it does not exist
    - Creates the file when it does not exist

  load scope (ini_scope_open / ini_scope_close / ini_scope_drop) and read_ini_into:
    - Inside a scope read_ini_into and read_ini give read_ini's file answer and
      status for every read_ini case above plus duplicate keys, keys above the
      first header, repeated sections, quoted values and escape-bearing keys;
      outside one read_ini_into gives the same answer
    - Inside a scope list_ini_sections / list_ini_keys print what they print
      from the file; missing and unreadable files keep their output, message
      and status
    - Opening starts one awk program; reads inside the scope start none
    - Outside a scope an edit between two reads is seen; inside one it is not
      until the last close; write_ini drops the writer's copy
    - Sourcing prints nothing, and sourcing again keeps an open scope
"""

from __future__ import annotations

import os
import pathlib

import pytest

from pgai_agent_kanban.reports.process_starts import summarise
from tests.fixtures.binary_guard import require_binary
from tests.unit.shell_harness import BashResult, run_bash

_LIB = "scripts/lib/ini_parser.sh"


def _source(func_call: str) -> str:
    """Return a bash snippet that sources ini_parser.sh then calls func_call."""
    return f"source {_LIB} && {func_call}"


def _write_ini_file(path: pathlib.Path, content: str) -> None:
    """Write INI content to a file at path."""
    path.write_text(content, encoding="utf-8")


# ---------------------------------------------------------------------------
# read_ini — basic value retrieval
# ---------------------------------------------------------------------------


# (file_content, section, key, default, expected) -- read_ini's answers.
_READ_INI_CASES = [
        ("[section]\nkey = hello\n", "section", "key", "", "hello"),  # known key
        (
            "[section]\nkey =   spaced value   \n",
            "section",
            "key",
            "",
            "spaced value",
        ),  # strips leading/trailing whitespace from value
        ("[section]\nother_key = value\n", "section", "missing_key", "", ""),  # absent key
        (
            "[section]\nother = x\n",
            "section",
            "missing_key",
            "fallback",
            "fallback",
        ),  # absent key, supplied default echoed
        ("[other_section]\nkey = val\n", "missing_section", "key", "", ""),  # absent section
        ("[section]\nkey = a=b=c\n", "section", "key", "", "a=b=c"),  # '=' preserved in value
        (
            "[section]\n# this is a comment\nkey = real_value\n",
            "section",
            "key",
            "",
            "real_value",
        ),  # '#' comment lines ignored
        (
            "[section]\n; another comment style\nkey = value\n",
            "section",
            "key",
            "",
            "value",
        ),  # ';' comment lines ignored
        ("[project.foo]\nbar = baz\n", "project.foo", "bar", "", "baz"),  # dotted section names
        (
            "[wake]\nmax_runtime_seconds = 300 # five min\n",
            "wake",
            "max_runtime_seconds",
            "",
            "300",
        ),  # inline '#' comment after the value is stripped
        (
            "[wake]\npause_between_tasks = 7 ; semicolon note\n",
            "wake",
            "pause_between_tasks",
            "",
            "7",
        ),  # inline ';' comment after the value is stripped
        (
            "[dashboard]\ndashboard_status_glyph = #\n",
            "dashboard",
            "dashboard_status_glyph",
            "",
            "#",
        ),  # a value that IS '#' is a value, not a comment
        (
            "[dashboard]\ndashboard_status_glyph = # # marker\n",
            "dashboard",
            "dashboard_status_glyph",
            "",
            "#",
        ),  # leading '#' kept, the later whitespace-prefixed comment stripped
        ("[models.claude]\npm = # note\n", "models.claude", "pm", "", ""),  # '#' note alone: empty
        ("[models.claude]\npm = ; note\n", "models.claude", "pm", "", ""),  # ';' note alone: empty
        ("[models.claude]\npm = # note\n", "models.claude", "pm", "fallback", ""),  # empty, not the default
        ("[a]\nk = v1 # note\n", "a", "k", "", "v1"),  # value then note
        ("[a]\nc = #378ADD\n", "a", "c", "", "#378ADD"),  # marker then non-blank: a value
        ("[a]\r\npm = # note\r\ng = #\r\n", "a", "pm", "", ""),  # CRLF: note alone still empty
        ("[a]\r\npm = # note\r\ng = #\r\n", "a", "g", "", "#"),  # CRLF: lone '#' still a value
        (
            "[section]\nurl = http://host/path#fragment\n",
            "section",
            "url",
            "",
            "http://host/path#fragment",
        ),  # '#' with no whitespace before it is part of the value
        (
            "[wake]\r\nmax_runtime_seconds = 21600\r\nstop_on_blocked = true\r\n",
            "wake",
            "stop_on_blocked",
            "",
            "true",
        ),  # CRLF line endings: no trailing \r in the value
        (
            "[wake]\r\nmax_runtime_seconds = 300 # six h\r\n",
            "wake",
            "max_runtime_seconds",
            "",
            "300",
        ),  # CRLF and an inline comment together
]


@pytest.mark.parametrize("file_content, section, key, extra_args, expected", _READ_INI_CASES)
def test_read_ini(
    tmp_path: pathlib.Path,
    file_content: str,
    section: str,
    key: str,
    extra_args: str,
    expected: str,
) -> None:
    """read_ini resolves values by section/key, honoring comments, dots, '=' in values, and defaults."""
    cfg = tmp_path / "test.cfg"
    _write_ini_file(cfg, file_content)
    args = f"'{cfg}' {section} {key}" + (f" {extra_args}" if extra_args else "")
    result = run_bash(tmp_path, _source(f"read_ini {args}"))
    assert result.returncode == 0
    assert result.stdout.strip() == expected


def test_read_ini_missing_file_returns_default_not_error(tmp_path: pathlib.Path) -> None:
    """read_ini returns the default value (not an error) when the file is absent."""
    absent = tmp_path / "does_not_exist.cfg"
    result = run_bash(tmp_path, _source(f"read_ini '{absent}' section key default_val"))
    assert result.returncode == 0
    assert result.stdout.strip() == "default_val"


def test_read_ini_multiple_sections_reads_correct_section(tmp_path: pathlib.Path) -> None:
    """read_ini reads from the correct section when multiple sections exist."""
    cfg = tmp_path / "test.cfg"
    _write_ini_file(
        cfg,
        "[alpha]\nkey = alpha_val\n\n[beta]\nkey = beta_val\n",
    )
    result_alpha = run_bash(tmp_path, _source(f"read_ini '{cfg}' alpha key"))
    result_beta = run_bash(tmp_path, _source(f"read_ini '{cfg}' beta key"))
    assert result_alpha.stdout.strip() == "alpha_val"
    assert result_beta.stdout.strip() == "beta_val"


def test_read_ini_blank_value_is_distinguishable_from_missing(
    tmp_path: pathlib.Path,
) -> None:
    """read_ini returns an empty string for an explicitly blank value (not missing)."""
    cfg = tmp_path / "test.cfg"
    _write_ini_file(cfg, "[section]\nkey =\n")
    result = run_bash(tmp_path, _source(f"read_ini '{cfg}' section key FALLBACK"))
    assert result.returncode == 0
    # Key is present with a blank value; default should NOT be echoed.
    assert result.stdout.strip() == ""


def test_read_ini_crlf_section_header_still_matches(tmp_path: pathlib.Path) -> None:
    """A section header ending in \\r ([wake]\\r\\n) is matched by its bare name."""
    cfg = tmp_path / "crlf.cfg"
    cfg.write_bytes(b"[paths]\r\ndev_tree_path = /srv/tree\r\n\r\n[wake]\r\nmax_tasks_per_wake = 2\r\n")
    result = run_bash(tmp_path, _source(f"read_ini '{cfg}' wake max_tasks_per_wake"))
    assert result.returncode == 0
    assert result.stdout == "2"
    result = run_bash(tmp_path, _source(f"read_ini '{cfg}' paths dev_tree_path"))
    assert result.stdout == "/srv/tree"


# ---------------------------------------------------------------------------
# read_ini_quoted — read_ini keeping a quoted value whole
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("file_content, section, key, extra_args, expected", _READ_INI_CASES)
def test_read_ini_quoted_reads_an_unquoted_value_as_read_ini_does(
    tmp_path: pathlib.Path,
    file_content: str,
    section: str,
    key: str,
    extra_args: str,
    expected: str,
) -> None:
    """Every read_ini case answers byte-for-byte the same through read_ini_quoted."""
    cfg = tmp_path / "test.cfg"
    _write_ini_file(cfg, file_content)
    args = f"'{cfg}' {section} {key}" + (f" {extra_args}" if extra_args else "")
    result = run_bash(
        tmp_path,
        _source(f'plain="$(read_ini {args})"; quoted="$(read_ini_quoted {args})"; '
                '[[ "$plain" == "$quoted" ]] && printf "%s" "$quoted"'),
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == expected


@pytest.mark.parametrize(
    "file_content, expected",
    [
        ('[docker]\nshell_prompt = "\\u@\\h:\\w # "\n', "\\u@\\h:\\w # "),
        ("[docker]\nshell_prompt = '; box # '  # trailing comment\n", "; box # "),
        ('[docker]\nshell_prompt = "a ; b" ; note\n', "a ; b"),
        ('[docker]\nshell_prompt = "it\'s # here"\n', "it's # here"),
        ('[docker]\r\nshell_prompt = "a # b "\r\n', "a # b "),
        ('[docker]\nshell_prompt = ""\n', ""),
        ('[docker]\nshell_prompt = "unclosed # cut\n', '"unclosed'),
        ("[docker]\nshell_prompt = box> # a comment\n", "box>"),
        ('[other]\nshell_prompt = "wrong"\n[docker]\nshell_prompt = "right"\nshell_prompt = "later"\n', "right"),
    ],
    ids=["double-quoted-hash", "single-quoted-then-comment", "quoted-semicolon", "other-quote-inside", "crlf",
         "empty-quotes", "unclosed-quote", "unquoted-comment", "first-in-section"],
)
def test_read_ini_quoted_keeps_a_quoted_value_whole(tmp_path: pathlib.Path, file_content: str, expected: str) -> None:
    """A quoted value is the text between its quotes, '#' and ';' kept; what follows is dropped."""
    cfg = tmp_path / "test.cfg"
    cfg.write_bytes(file_content.encode("utf-8"))
    result = run_bash(tmp_path, _source(f"read_ini_quoted '{cfg}' docker shell_prompt FALLBACK"))
    assert result.returncode == 0, result.stderr
    assert result.stdout == expected


def test_read_ini_quoted_answers_the_default_for_an_absent_key_or_file(tmp_path: pathlib.Path) -> None:
    cfg = tmp_path / "test.cfg"
    _write_ini_file(cfg, "[docker]\nimage = x\n")
    result = run_bash(tmp_path, _source(f"read_ini_quoted '{cfg}' docker shell_prompt FALLBACK"))
    assert (result.returncode, result.stdout) == (0, "FALLBACK")
    result = run_bash(tmp_path, _source(f"read_ini_quoted '{tmp_path / 'absent.cfg'}' docker shell_prompt FALLBACK"))
    assert (result.returncode, result.stdout) == (0, "FALLBACK")


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads a file whatever its mode")
def test_read_ini_quoted_unreadable_file_returns_1_naming_itself(tmp_path: pathlib.Path) -> None:
    cfg = tmp_path / "locked.cfg"
    cfg.write_text('[docker]\nshell_prompt = "x"\n', encoding="utf-8")
    cfg.chmod(0)
    result = run_bash(tmp_path, _source(f"read_ini_quoted '{cfg}' docker shell_prompt FALLBACK"))
    assert result.returncode == 1
    assert result.stdout == ""
    assert result.stderr == f"read_ini_quoted: cannot read file: {cfg}\n"


# ---------------------------------------------------------------------------
# list_ini_sections / list_ini_keys — enumeration under the same rules
# ---------------------------------------------------------------------------


def test_list_ini_sections_enumerates_headers_in_file_order(tmp_path: pathlib.Path) -> None:
    """list_ini_sections prints every header, bare name only, in file order."""
    cfg = tmp_path / "test.cfg"
    _write_ini_file(cfg, "# lead comment\n[alpha]\nk = v\n[ beta.sub ] # trailing\n\n[gamma]\n")
    result = run_bash(tmp_path, _source(f"list_ini_sections '{cfg}'"))
    assert result.returncode == 0
    assert result.stdout.splitlines() == ["alpha", "beta.sub", "gamma"]


def test_list_ini_keys_enumerates_section_tab_key(tmp_path: pathlib.Path) -> None:
    """list_ini_keys prints <section>\\t<key> per key line, skipping comments and blanks."""
    cfg = tmp_path / "test.cfg"
    _write_ini_file(
        cfg,
        "orphan = 1\n[alpha]\n# comment = not a key\nk1 = v\n  k2=v # note\n\n[beta]\n; also comment\nk3 =\nnot_a_key_line\n",
    )
    result = run_bash(tmp_path, _source(f"list_ini_keys '{cfg}'"))
    assert result.returncode == 0
    assert result.stdout.splitlines() == ["\torphan", "alpha\tk1", "alpha\tk2", "beta\tk3"]


def test_list_ini_keys_and_sections_strip_crlf(tmp_path: pathlib.Path) -> None:
    """Enumeration of a CRLF file carries no \\r in section or key names."""
    cfg = tmp_path / "crlf.cfg"
    cfg.write_bytes(b"[wake]\r\nmax_tasks_per_wake = 2\r\n[chain]\r\npm_mode = manual\r\n")
    sections = run_bash(tmp_path, _source(f"list_ini_sections '{cfg}'"))
    keys = run_bash(tmp_path, _source(f"list_ini_keys '{cfg}'"))
    assert sections.stdout.splitlines() == ["wake", "chain"]
    assert keys.stdout.splitlines() == ["wake\tmax_tasks_per_wake", "chain\tpm_mode"]
    assert "\r" not in sections.stdout and "\r" not in keys.stdout


def test_list_ini_missing_file_prints_nothing_and_exits_zero(tmp_path: pathlib.Path) -> None:
    """A missing file is not an error for either enumerator."""
    absent = tmp_path / "does_not_exist.cfg"
    for fn in ("list_ini_sections", "list_ini_keys"):
        result = run_bash(tmp_path, _source(f"{fn} '{absent}'"))
        assert result.returncode == 0, fn
        assert result.stdout == "", fn


# ---------------------------------------------------------------------------
# write_ini — update and creation
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "initial_content, write_section, write_key, write_value, read_section, read_key, expected",
    [
        (
            "[section]\nkey = old_value\n",
            "section",
            "key",
            "new_value",
            "section",
            "key",
            "new_value",
        ),  # replaces existing key's value in-place
        (
            "[section]\nexisting = val\n",
            "section",
            "new_key",
            "inserted",
            "section",
            "new_key",
            "inserted",
        ),  # inserts a new key under an existing section
        (
            "[other]\nkey = val\n",
            "newsection",
            "newkey",
            "newvalue",
            "newsection",
            "newkey",
            "newvalue",
        ),  # appends a new [section] and key when the section is absent
    ],
)
def test_write_ini(
    tmp_path: pathlib.Path,
    initial_content: str,
    write_section: str,
    write_key: str,
    write_value: str,
    read_section: str,
    read_key: str,
    expected: str,
) -> None:
    """write_ini updates existing keys, adds new keys, and creates sections as needed."""
    cfg = tmp_path / "test.cfg"
    _write_ini_file(cfg, initial_content)
    run_bash(tmp_path, _source(f"write_ini '{cfg}' {write_section} {write_key} {write_value}"))
    result = run_bash(tmp_path, _source(f"read_ini '{cfg}' {read_section} {read_key}"))
    assert result.stdout.strip() == expected


def test_write_ini_creates_file_when_absent(tmp_path: pathlib.Path) -> None:
    """write_ini creates the file from scratch when it does not yet exist."""
    cfg = tmp_path / "created.cfg"
    assert not cfg.exists()
    run_bash(tmp_path, _source(f"write_ini '{cfg}' section key created_value"))
    assert cfg.exists()
    result = run_bash(tmp_path, _source(f"read_ini '{cfg}' section key"))
    assert result.stdout.strip() == "created_value"


def test_write_ini_preserves_other_keys_in_section(tmp_path: pathlib.Path) -> None:
    """write_ini does not disturb other keys when updating one key."""
    cfg = tmp_path / "test.cfg"
    _write_ini_file(cfg, "[section]\nfoo = foo_val\nbar = bar_val\n")
    run_bash(tmp_path, _source(f"write_ini '{cfg}' section foo updated_foo"))
    result_bar = run_bash(tmp_path, _source(f"read_ini '{cfg}' section bar"))
    assert result_bar.stdout.strip() == "bar_val"


def test_write_ini_preserves_other_sections(tmp_path: pathlib.Path) -> None:
    """write_ini does not disturb keys in unrelated sections."""
    cfg = tmp_path / "test.cfg"
    _write_ini_file(cfg, "[alpha]\nkey = aval\n\n[beta]\nkey = bval\n")
    run_bash(tmp_path, _source(f"write_ini '{cfg}' alpha key updated_aval"))
    result_beta = run_bash(tmp_path, _source(f"read_ini '{cfg}' beta key"))
    assert result_beta.stdout.strip() == "bval"


def test_write_ini_idempotent_when_called_twice(tmp_path: pathlib.Path) -> None:
    """write_ini calling twice with the same value yields the same final value."""
    cfg = tmp_path / "test.cfg"
    _write_ini_file(cfg, "[section]\nkey = initial\n")
    run_bash(tmp_path, _source(f"write_ini '{cfg}' section key stable"))
    run_bash(tmp_path, _source(f"write_ini '{cfg}' section key stable"))
    result = run_bash(tmp_path, _source(f"read_ini '{cfg}' section key"))
    assert result.stdout.strip() == "stable"


# ---------------------------------------------------------------------------
# Load scope and read_ini_into
# ---------------------------------------------------------------------------

_LIB_PATH = pathlib.Path(__file__).resolve().parents[2] / "scripts" / "lib" / "ini_parser.sh"

# Cases the scope must answer exactly as the file does, on top of _READ_INI_CASES.
_SCOPE_CASES = [
    ("[s]\nk = first\nk = second\n", "s", "k", "", "first"),  # duplicate key: first occurrence wins
    ("k = above\n[s]\nj = 1\n", "s", "k", "dflt", "dflt"),  # a key above the first header is never found
    ("k = above\n[s]\nj = 1\n", "", "k", "dflt", "dflt"),  # not even under the empty section name
    ("[s]\na = 1\n[t]\nk = t\n[s]\nk = again\n", "s", "k", "", "again"),  # a repeated section is searched again
    ("[s]\nk = one\n[t]\n[s]\nk = two\n", "s", "k", "", "one"),  # first occurrence across repeated sections
    ("[s]\r\n  k  =  crlf value  \r\n", "s", "k", "", "crlf value"),  # CRLF and surrounding whitespace
    ("[s]\n# k = commented\n; k = also\nk = real ; note\n", "s", "k", "", "real"),  # comment, inline comment
    ("[s]\nk = \"quoted value\"\nq = 'single'\n", "s", "k", "", '"quoted value"'),  # quotes are kept
    ("[s]\nk = \"quoted value\"\nq = 'single'\n", "s", "q", "", "'single'"),
    ("[ s ] # note\nk = spaced header\n", "s", "k", "", "spaced header"),  # header whitespace and trailer
    ("[s]\nk =\n", "s", "k", "FALLBACK", ""),  # a blank value is found, not defaulted
    ("[s]\nnot a key line\nk = v\n", "s", "k", "", "v"),  # a line without '=' is skipped
    ("[s]\n = empty key\n", "s", "", "", "empty key"),  # a line with an empty key answers the empty key
    ("[s]\na\tb = tab key\n", "s", "a\\tb", "", "tab key"),  # awk -v reads the key's escapes
    ("[s]\nk = v\n", "s", "k", "trailing\n", "v"),
    ("[s]\nj = v\n", "s", "k", "default ends in a newline\n", "default ends in a newline\n"),
    ("", "s", "k", "empty file", "empty file"),
]

# Prints, NUL-separated: read_ini's output and status from the file, then
# read_ini_into's outside a scope, then read_ini_into's and read_ini's inside one.
_PARITY = r"""
source "$INI_LIB"
f="$INI_FILE"
st=0; plain=$(read_ini "$f" "$INI_SECTION" "$INI_KEY" "$INI_DEFAULT" && printf x) || st=$?
printf '%s\0%s\0' "${plain%x}" "$st"
st=0; read_ini_into out "$f" "$INI_SECTION" "$INI_KEY" "$INI_DEFAULT" || st=$?
printf '%s\0%s\0' "$out" "$st"
ini_scope_open "$f"
st=0; read_ini_into into "$f" "$INI_SECTION" "$INI_KEY" "$INI_DEFAULT" || st=$?
printf '%s\0%s\0' "$into" "$st"
st=0; scoped=$(read_ini "$f" "$INI_SECTION" "$INI_KEY" "$INI_DEFAULT" && printf x) || st=$?
printf '%s\0%s\0' "${scoped%x}" "$st"
ini_scope_close "$f"
"""


def _scope_run(tmp_path: pathlib.Path, body: str, **env: str) -> BashResult:
    """Run *body* under ``set -euo pipefail`` with INI_LIB naming the library."""
    script = f"set -euo pipefail\n{body}"
    return run_bash(tmp_path, script, extra_env={"INI_LIB": str(_LIB_PATH), **env}, cwd=tmp_path)


def _parity(tmp_path: pathlib.Path, cfg: pathlib.Path, section: str, key: str, default: str) -> list[str]:
    env = {"INI_FILE": str(cfg), "INI_SECTION": section, "INI_KEY": key, "INI_DEFAULT": default}
    result = _scope_run(tmp_path, _PARITY, **env)
    assert result.returncode == 0, result.stderr
    fields = result.stdout.split("\0")
    assert fields[-1] == "" and len(fields) == 9, fields
    return fields[:8]


@pytest.mark.parametrize("file_content, section, key, default, expected", _READ_INI_CASES + _SCOPE_CASES)
def test_read_ini_into_gives_read_inis_answer_in_and_out_of_a_scope(
    tmp_path: pathlib.Path,
    file_content: str,
    section: str,
    key: str,
    default: str,
    expected: str,
) -> None:
    """read_ini_into and an in-scope read_ini answer as read_ini does reading the file."""
    cfg = tmp_path / "test.cfg"
    cfg.write_bytes(file_content.encode("utf-8"))
    plain, plain_st, out, out_st, into, into_st, scoped, scoped_st = _parity(tmp_path, cfg, section, key, default)
    assert (plain, plain_st) == (expected, "0")
    assert (out, out_st) == (plain, plain_st)
    assert (into, into_st) == (plain, plain_st)
    assert (scoped, scoped_st) == (plain, plain_st)


def test_a_missing_file_answers_the_default_in_and_out_of_a_scope(tmp_path: pathlib.Path) -> None:
    """A file missing at the open answers as missing: default, empty lists, status 0."""
    absent = tmp_path / "absent.cfg"
    assert _parity(tmp_path, absent, "s", "k", "dflt") == ["dflt", "0"] * 4
    body = (
        'source "$INI_LIB"\nini_scope_open "$INI_FILE"\n'
        'list_ini_sections "$INI_FILE"; list_ini_keys "$INI_FILE"; printf done\n'
    )
    result = _scope_run(tmp_path, body, INI_FILE=str(absent))
    assert (result.returncode, result.stdout, result.stderr) == (0, "done", "")


# Every reader of an unreadable file, with its status and its stderr.
_UNREADABLE = r"""
source "$INI_LIB"
f="$INI_FILE"
readers() {
    st=0; read_ini "$f" s k d >/dev/null 2>>"$1" || st=$?; printf '%s ' "$st"
    st=0; read_ini_into v "$f" s k d 2>>"$1" || st=$?; printf '%s[%s] ' "$st" "$v"
    st=0; list_ini_sections "$f" 2>>"$1" || st=$?; printf '%s ' "$st"
    st=0; list_ini_keys "$f" 2>>"$1" || st=$?; printf '%s|' "$st"
}
readers "$INI_ERR_PLAIN"
ini_scope_open "$f"
readers "$INI_ERR_SCOPED"
ini_scope_close "$f"
"""


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads a file whatever its mode")
def test_an_unreadable_file_keeps_status_1_and_its_messages_in_a_scope(tmp_path: pathlib.Path) -> None:
    """Every reader of an unreadable file returns 1 with the same message, scope or no scope."""
    cfg = tmp_path / "locked.cfg"
    cfg.write_text("[s]\nk = v\n", encoding="utf-8")
    cfg.chmod(0)
    plain_err, scoped_err = tmp_path / "plain.err", tmp_path / "scoped.err"
    result = _scope_run(
        tmp_path, _UNREADABLE, INI_FILE=str(cfg), INI_ERR_PLAIN=str(plain_err), INI_ERR_SCOPED=str(scoped_err)
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == "1 1[] 1 1|" * 2
    expected = "".join(
        f"{name}: cannot read file: {cfg}\n" for name in ("read_ini", "read_ini", "list_ini_sections", "list_ini_keys")
    )
    assert plain_err.read_text(encoding="utf-8") == expected
    assert scoped_err.read_text(encoding="utf-8") == expected


_LISTS = r"""
source "$INI_LIB"
f="$INI_FILE"
list_ini_sections "$f" > "$INI_OUT.sections.plain"
list_ini_keys "$f" > "$INI_OUT.keys.plain"
ini_scope_open "$f"
list_ini_sections "$f" > "$INI_OUT.sections.scoped"
list_ini_keys "$f" > "$INI_OUT.keys.scoped"
ini_scope_close "$f"
"""


@pytest.mark.parametrize(
    "file_content",
    [
        "orphan = 1\n[alpha]\n# comment = not a key\nk1 = v\n  k2=v # note\n\n[beta]\n; also comment\nk3 =\nnot_a_key\n",
        "[wake]\r\nmax_tasks_per_wake = 2\r\n[chain]\r\npm_mode = manual\r\n",
        "# lead\n[alpha]\nk = v\n[ beta.sub ] # trailing\n\n[gamma]\n[alpha]\nk = again\n = no key\n",
        "",
    ],
)
def test_lists_print_the_same_inside_a_scope(tmp_path: pathlib.Path, file_content: str) -> None:
    """list_ini_sections and list_ini_keys print byte-identical output from a scope's copy."""
    cfg = tmp_path / "test.cfg"
    cfg.write_bytes(file_content.encode("utf-8"))
    out = tmp_path / "out"
    result = _scope_run(tmp_path, _LISTS, INI_FILE=str(cfg), INI_OUT=str(out))
    assert (result.returncode, result.stdout, result.stderr) == (0, "", "")
    for kind in ("sections", "keys"):
        plain = pathlib.Path(f"{out}.{kind}.plain").read_bytes()
        assert pathlib.Path(f"{out}.{kind}.scoped").read_bytes() == plain, kind


_COUNTED = r"""
PATH="$INI_BIN"
source "$INI_LIB"
f="$INI_FILE"
ini_scope_open "$f"
printf 'open:%s\n' "$(<"$INI_COUNT")"
for _ in 1 2 3; do
    read_ini_into a "$f" alpha k
    read_ini_into b "$f" beta missing dflt
    read_ini "$f" alpha k >/dev/null
    list_ini_sections "$f" >/dev/null
    list_ini_keys "$f" >/dev/null
done
printf 'reads:%s\n' "$(<"$INI_COUNT")"
printf 'answers:%s,%s\n' "$a" "$b"
ini_scope_close "$f"
read_ini "$f" alpha k >/dev/null
printf 'closed:%s\n' "$(<"$INI_COUNT")"
"""


def test_opening_starts_one_awk_and_reads_in_scope_run_no_program(tmp_path: pathlib.Path) -> None:
    """With only a counting awk on PATH, the open runs it once and in-scope reads never."""
    awk = require_binary("awk", label="ini-parser")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    count = tmp_path / "awk.count"
    count.write_text("", encoding="utf-8")
    shim = bin_dir / "awk"
    shim.write_text(f'#!/bin/bash\nprintf x >> "{count}"\nexec "{awk.path}" "$@"\n', encoding="utf-8")
    shim.chmod(0o755)
    cfg = tmp_path / "test.cfg"
    cfg.write_text("[alpha]\nk = v\n[beta]\nj = w\n", encoding="utf-8")
    result = _scope_run(tmp_path, _COUNTED, INI_FILE=str(cfg), INI_COUNT=str(count), INI_BIN=str(bin_dir))
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == ["open:x", "reads:x", "answers:v,dflt", "closed:xx"]


def _trace(tmp_path: pathlib.Path, body: str, cfg: pathlib.Path) -> tuple[BashResult, str]:
    strace = require_binary("strace", label="ini-parser")
    out = tmp_path / "trace.txt"
    command = f'"{strace.path}" -f -e trace=process -o "{out}" bash -c "$INI_BODY"'
    result = _scope_run(tmp_path, command, INI_FILE=str(cfg), INI_BODY=body)
    if not out.exists() and "ptrace" in result.stderr:
        print(f"\n[ini-parser] SKIP — strace cannot trace on this host: {result.stderr.strip()}", flush=True)
        pytest.skip("strace cannot trace on this host")
    return result, out.read_text(encoding="utf-8")


_IN_SCOPE_READS = r"""
source "$INI_LIB"
f="$INI_FILE"
ini_scope_open "$f"
ini_scope_open "$f"
for _ in 1 2 3; do
    read_ini_into a "$f" alpha k
    read_ini_into b "$f" alpha missing dflt
    read_ini "$f" alpha k >/dev/null
    list_ini_sections "$f" >/dev/null
    list_ini_keys "$f" >/dev/null
done
ini_scope_close "$f"
ini_scope_close "$f"
printf '%s,%s' "$a" "$b"
"""


def test_a_scope_starts_one_process_under_strace(tmp_path: pathlib.Path) -> None:
    """The open is one process start (awk); every read inside the scope starts none."""
    cfg = tmp_path / "test.cfg"
    cfg.write_text("[alpha]\nk = v\n", encoding="utf-8")
    result, trace = _trace(tmp_path, _IN_SCOPE_READS, cfg)
    assert result.returncode == 0, result.stderr
    assert result.stdout == "v,dflt"
    report = summarise(trace)
    assert report.process_starts == 1, trace
    assert dict(report.programs) == {"bash": 1, "awk": 1}, trace


def test_the_strace_check_sees_read_ini_into_read_the_file_outside_a_scope(tmp_path: pathlib.Path) -> None:
    """The same trace without a scope counts an awk per read_ini_into."""
    cfg = tmp_path / "test.cfg"
    cfg.write_text("[alpha]\nk = v\n", encoding="utf-8")
    body = 'source "$INI_LIB"\nread_ini_into a "$INI_FILE" alpha k\nread_ini_into b "$INI_FILE" alpha k\nprintf %s "$a$b"'
    result, trace = _trace(tmp_path, body, cfg)
    assert (result.returncode, result.stdout) == (0, "vv"), result.stderr
    assert dict(summarise(trace).programs).get("awk") == 2, trace


_EDITS = r"""
source "$INI_LIB"
f="$INI_FILE"
edit() { printf '[s]\nk = %s\n' "$1" > "$f"; }
edit one; printf 'plain:%s,' "$(read_ini "$f" s k)"
edit two; printf '%s|' "$(read_ini "$f" s k)"
ini_scope_open "$f"
edit three; read_ini_into v "$f" s k; printf 'scoped:%s,%s,' "$v" "$(read_ini "$f" s k)"
ini_scope_open "$f"; ini_scope_close "$f"
read_ini_into v "$f" s k; printf 'nested-close:%s|' "$v"
ini_scope_close "$f"
read_ini_into v "$f" s k; printf 'closed:%s,' "$v"
ini_scope_close "$f"
edit four; read_ini_into v "$f" s k; printf '%s' "$v"
"""


def test_an_edit_is_seen_outside_a_scope_and_after_its_last_close(tmp_path: pathlib.Path) -> None:
    """Outside a scope each read sees the file as it is; inside, the open's copy answers."""
    cfg = tmp_path / "test.cfg"
    result = _scope_run(tmp_path, _EDITS, INI_FILE=str(cfg))
    assert result.returncode == 0, result.stderr
    assert result.stdout == "plain:one,two|scoped:two,two,nested-close:two|closed:three,four"


_WRITES = r"""
source "$INI_LIB"
f="$INI_FILE"
ini_scope_open "$f"
read_ini_into v "$f" s k; printf 'before:%s|' "$v"
write_ini "$f" s k written
read_ini_into v "$f" s k; printf 'after:%s,%s,' "$v" "$(read_ini "$f" s k)"
read_ini_into v "$f" s new dflt; printf '%s|' "$v"
printf '[s]\nk = edited\n' > "$f"
read_ini_into v "$f" s k; printf 'dropped:%s|' "$v"
ini_scope_open "$f"
printf '[s]\nk = unseen\n' > "$f"
read_ini_into v "$f" s k; printf 'reopened:%s|' "$v"
( write_ini "$f" s k in-subshell )
read_ini_into v "$f" s k; printf 'subshell-write:%s|' "$v"
ini_scope_close "$f"; ini_scope_close "$f"
read_ini_into v "$f" s k; printf 'closed:%s' "$v"
"""


def test_write_ini_drops_the_writers_copy(tmp_path: pathlib.Path) -> None:
    """After write_ini, reads in the writing shell see the file until a new open copies it."""
    cfg = tmp_path / "test.cfg"
    cfg.write_text("[s]\nk = original\n", encoding="utf-8")
    result = _scope_run(tmp_path, _WRITES, INI_FILE=str(cfg))
    assert result.returncode == 0, result.stderr
    assert result.stdout == (
        "before:original|after:written,written,dflt|dropped:edited|reopened:edited|"
        "subshell-write:edited|closed:in-subshell"
    )


def test_sourcing_prints_nothing_and_sourcing_again_keeps_an_open_scope(tmp_path: pathlib.Path) -> None:
    """Sourcing is silent, and a second source (from a function too) leaves the copy in place."""
    cfg = tmp_path / "test.cfg"
    cfg.write_text("[s]\nk = copied\n", encoding="utf-8")
    body = (
        'source "$INI_LIB"\nini_scope_open "$INI_FILE"\n'
        "printf '[s]\\nk = edited\\n' > \"$INI_FILE\"\n"
        'resource() { source "$INI_LIB"; }\nsource "$INI_LIB"; resource\n'
        'read_ini_into v "$INI_FILE" s k\nprintf %s "$v"\n'
    )
    result = _scope_run(tmp_path, body, INI_FILE=str(cfg))
    assert (result.returncode, result.stdout, result.stderr) == (0, "copied", "")
