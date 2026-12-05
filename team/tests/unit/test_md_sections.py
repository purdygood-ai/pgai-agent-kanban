"""
test_md_sections.py
===================
``pgai_agent_kanban.lib.md_sections`` holds the section readers and a light
``read`` command line. These tests pin:

  * ``md_sections read`` prints the same stdout and exits with the same
    status as ``task_status read --raw`` (body mode) and
    ``task_status read --value`` for every reading option, alone and
    combined, on fixtures with fenced headings, CRLF, duplicate headings,
    empty and absent sections, an unreadable file and non-UTF-8 bytes;
  * the readers ``task_status`` exports are the md_sections objects, so the
    two modules can never disagree;
  * a command-line read imports no ``tempfile``, ``inspect`` or
    ``dataclasses`` and at most four package modules;
  * a usage error is one stderr line and exit 1, with task_status's text;
  * FILE is opened and named as task_status names it (``a//b/`` is ``a/b``),
    and an empty body-mode heading reads ``State`` as there;
  * ``read --records`` gives, per (file, section) pair, the status, stdout
    and stderr a single ``task_status read`` of that pair gives, under
    every reading option and mode, alone and mixed in one call, on the same
    fixtures; its usage errors are one stderr line, exit 1, no stdout;
  * ``md_field.sh``: one ``read_md_field`` call starts one process, python3,
    straight from the calling shell, and no dirname or realpath;
    ``read_md_fields`` fills an array with each pair's status and
    ``$(read_md_field ...)`` value in request order from that one start,
    a body holding tabs or newlines intact.

The comparison runs both command lines in-process through their ``main``;
the subprocess tests cover the real ``python3 -m`` start and the bash
library (test_read_md_field.py pins read_md_field's own contract). Fixtures
live under pytest's tmp_path; no kanban root is read or written.
"""

from __future__ import annotations

import itertools
import pathlib
import shlex
import shutil
import subprocess
import sys

import pytest

from pgai_agent_kanban import task_status
from pgai_agent_kanban.lib import md_sections
from tests.unit.shell_harness import run_bash

_TEAM_DIR = pathlib.Path(__file__).resolve().parents[2]
_MD_FIELD = _TEAM_DIR / "scripts" / "lib" / "md_field.sh"

_READING_OPTIONS = ("--exact-heading", "--free-spacing", "--comments", "--end-at-subheading", "--end-at-rule")

# Every combination of the reading options task_status accepts: --exact-heading
# and --free-spacing are refused together, so those combinations are left out.
_READINGS = [
    list(combo)
    for size in range(len(_READING_OPTIONS) + 1)
    for combo in itertools.combinations(_READING_OPTIONS, size)
    if not {"--exact-heading", "--free-spacing"} <= set(combo)
]

_DOCUMENT = (
    "# Task\n\n"
    "## State\n<!-- One of: BACKLOG, DONE -->\n**DONE**\n\n"
    "## Empty\n\n"
    "## Goal: inline value\nFirst line.\n### Detail\nSub body.\n---\nAfter rule.\n\n"
    "```\n## Fenced\ninside a fence\n```\n\n"
    "<!--\n## Commented\nhidden\n-->\n\n"
    "##Tight  Spacing\nspaced value\n\n"
    "  ## Indented\nindented value\n\n"
    "## Repeated\nfirst copy\n\n"
    "## Repeated\nsecond copy\n\n"
    "## Fenced\nreal fenced heading\n\n"
    "## Last\n"
)

_HEADINGS = (
    "State",
    "Empty",
    "Goal",
    "Fenced",
    "Commented",
    "Tight Spacing",
    "Indented",
    "Repeated",
    "Last",
    "Absent",
)

_FIXTURES = {
    "lf": _DOCUMENT.encode("utf-8"),
    "crlf": _DOCUMENT.replace("\n", "\r\n").encode("utf-8"),
    "non-utf8": _DOCUMENT.encode("utf-8").replace(b"first copy", b"first \xff\xfe copy"),
}


def _run_main(capsys, main, argv: list[str]) -> tuple[int, str]:
    """Run a module's ``main(argv)``; return (exit status, stdout)."""
    capsys.readouterr()
    try:
        status = main(argv)
    except SystemExit as exc:  # argparse usage errors
        status = exc.code
    return status, capsys.readouterr().out


def _both(capsys, argv: list[str]) -> tuple[tuple[int, str], tuple[int, str]]:
    """``task_status read ARGV`` and ``md_sections read ARGV``, in that order."""
    return (
        _run_main(capsys, task_status.main, ["read", *argv]),
        _run_main(capsys, md_sections.main, ["read", *argv]),
    )


@pytest.fixture(params=sorted(_FIXTURES))
def fixture_file(request, tmp_path: pathlib.Path) -> pathlib.Path:
    path = tmp_path / f"{request.param}.md"
    path.write_bytes(_FIXTURES[request.param])
    return path


# ---------------------------------------------------------------------------
# md_sections read matches task_status read
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("reading", _READINGS, ids=lambda r: "+".join(o.strip("-") for o in r) or "default")
def test_body_mode_matches_task_status_raw_for_every_heading(capsys, fixture_file, reading):
    for heading in _HEADINGS:
        for drop in ([], ["--drop-comments"]):
            argv = ["--raw", *drop, *reading, f"--section={heading}", "--", str(fixture_file)]
            expected, got = _both(capsys, argv)
            assert got == expected, f"argv={argv}"


@pytest.mark.parametrize("reading", _READINGS, ids=lambda r: "+".join(o.strip("-") for o in r) or "default")
def test_value_mode_matches_task_status_value_for_every_heading(capsys, fixture_file, reading):
    sections = [f"--section={heading}" for heading in _HEADINGS]
    for chosen in (sections, sections[:1], sections[-1:]):
        argv = ["--value", *reading, *chosen, "--", str(fixture_file)]
        expected, got = _both(capsys, argv)
        assert got == expected, f"argv={argv}"


def test_body_mode_without_raw_reads_as_task_status_raw(capsys, fixture_file):
    expected = _run_main(capsys, task_status.main, ["read", "--raw", "--section=Goal", "--", str(fixture_file)])
    assert _run_main(capsys, md_sections.main, ["read", "--section=Goal", "--", str(fixture_file)]) == expected
    assert expected[0] == 0 and expected[1].startswith("inline value\n")


@pytest.mark.parametrize("mode", [["--raw"], ["--value", "--section=State"]], ids=["body", "value"])
def test_unreadable_file_matches_task_status(capsys, tmp_path, mode):
    for target in (tmp_path / "missing.md", tmp_path):
        expected, got = _both(capsys, [*mode, "--", str(target)])
        assert got == expected == (1, "")


def test_absent_and_empty_sections_exit_three_and_zero(capsys, fixture_file):
    file = str(fixture_file)
    assert _run_main(capsys, md_sections.main, ["read", "--section=Absent", file]) == (3, "")
    assert _run_main(capsys, md_sections.main, ["read", "--section=Empty", file]) == (0, "\n")
    assert _run_main(capsys, md_sections.main, ["read", "--value", "--section=State", "--section=Absent", file]) == (
        3,
        "**DONE**\n\n",
    )


def test_non_utf8_byte_reads_as_replacement_character(capsys, tmp_path):
    path = tmp_path / "bad.md"
    path.write_bytes(_FIXTURES["non-utf8"])
    status, out = _run_main(capsys, md_sections.main, ["read", "--section=Repeated", str(path)])
    assert status == 0 and "�" in out


@pytest.mark.parametrize(
    "argv,message",
    [
        (["--value", "--raw", "--section=State"], "--value cannot be combined with --raw"),
        (["--section=State", "--section=Goal"], "several --section headings need --value"),
        (["--value", "--drop-comments", "--section=State"], "--drop-comments applies to --raw only"),
        (["--exact-heading", "--free-spacing"], "--exact-heading and --free-spacing cannot be combined"),
        (["--value"], "--value needs at least one --section"),
    ],
)
def test_usage_error_is_one_stderr_line_and_exit_one(capsys, fixture_file, argv, message):
    capsys.readouterr()
    assert md_sections.main(["read", *argv, str(fixture_file)]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert message in captured.err and captured.err.count("\n") == 1


def test_missing_file_argument_is_a_usage_error(capsys):
    capsys.readouterr()
    assert md_sections.main(["read", "--section=State"]) == 1
    assert "needs the FILE to read" in capsys.readouterr().err


@pytest.mark.parametrize("mode", [["--raw"], ["--value", "--section=State"]], ids=["body", "value"])
@pytest.mark.parametrize("shape", ["doubled-slash", "dot-component", "trailing-slash", "empty"])
def test_file_is_opened_and_named_as_task_status_names_it(capsys, tmp_path, monkeypatch, mode, shape):
    (tmp_path / "doc.md").write_text("## State\nDONE\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    target = {
        "doubled-slash": f"{tmp_path}//missing.md",
        "dot-component": "./doc.md",
        "trailing-slash": "doc.md/",
        "empty": "",
    }[shape]
    expected = _run_full(capsys, task_status.main, ["read", *mode, "--", target])
    assert _run_full(capsys, md_sections.main, ["read", *mode, "--", target]) == expected


def test_empty_body_mode_heading_reads_state_as_task_status_does(capsys, fixture_file):
    expected, got = _both(capsys, ["--raw", "--section=", "--", str(fixture_file)])
    assert got == expected and expected[0] == 0 and "**DONE**" in expected[1]


# ---------------------------------------------------------------------------
# read --records
# ---------------------------------------------------------------------------

_MODES = (["--raw"], ["--raw", "--drop-comments"], ["--value"])


def _run_full(capsys, main, argv: list[str]) -> tuple[int, str, str]:
    """Run a module's ``main(argv)``; return (exit status, stdout, stderr)."""
    capsys.readouterr()
    try:
        status = main(argv)
    except SystemExit as exc:  # argparse usage errors
        status = exc.code
    captured = capsys.readouterr()
    return status, captured.out, captured.err


def _records_files(tmp_path: pathlib.Path) -> list[str]:
    """Every fixture, then a missing file and a directory: the files a records call reads."""
    files = []
    for name, data in sorted(_FIXTURES.items()):
        path = tmp_path / f"{name}.md"
        path.write_bytes(data)
        files.append(str(path))
    return [*files, str(tmp_path / "missing.md"), str(tmp_path)]


def _assert_records_match_single_reads(capsys, specs: list[list[str]], files: list[str]) -> None:
    """``read --records`` over *specs* and *files* gives each pair's single-read status, stdout and stderr.

    Each spec is one ``--section=H`` and its options; the single read of a
    pair is ``task_status read`` -- what read_md_field ran -- with those
    options.
    """
    argv = ["read", "--records", "--", *[arg for spec in specs for arg in spec], "--", *files]
    status, out, err = _run_full(capsys, md_sections.main, argv)
    assert status == 0, err
    assert out.endswith("\0")
    records = out[:-1].split("\0")
    assert len(records) == len(files) * len(specs)
    expected_err = []
    pairs = [(file, spec) for file in files for spec in specs]
    for record, (file, spec) in zip(records, pairs, strict=True):
        section, options = spec[0], spec[1:]
        single = _run_full(capsys, task_status.main, ["read", *options, section, "--", file])
        rec_status, _, rec_out = record.partition("\t")
        assert (int(rec_status), rec_out) == single[:2], f"file={file} spec={spec}"
        expected_err.append(single[2])
    assert err == "".join(expected_err)


@pytest.mark.parametrize("reading", _READINGS, ids=lambda r: "+".join(o.strip("-") for o in r) or "default")
def test_records_match_single_reads_for_every_heading_and_mode(capsys, tmp_path, reading):
    specs = [[f"--section={heading}", *mode, *reading] for heading in _HEADINGS for mode in _MODES]
    _assert_records_match_single_reads(capsys, specs, _records_files(tmp_path))


def test_records_with_mixed_options_in_one_call_match_single_reads(capsys, tmp_path):
    combos = list(itertools.product(_READINGS, _MODES))
    specs = [
        [f"--section={_HEADINGS[index % len(_HEADINGS)]}", *mode, *reading]
        for index, (reading, mode) in enumerate(combos)
    ]
    _assert_records_match_single_reads(capsys, specs, _records_files(tmp_path))


def test_records_accept_a_separate_heading_and_no_leading_separator(capsys, fixture_file):
    file = str(fixture_file)
    spaced = _run_full(capsys, md_sections.main, ["read", "--records", "--section", "Goal", "--value", "--", file])
    joined = _run_full(capsys, md_sections.main, ["read", "--records", "--", "--section=Goal", "--value", "--", file])
    assert spaced == joined == (0, "0\tinline value\n\0", "")


def test_records_drop_a_nul_from_the_output(capsys, tmp_path):
    path = tmp_path / "nul.md"
    path.write_bytes(b"## Goal\na\x00b\n")
    got = _run_full(capsys, md_sections.main, ["read", "--records", "--", "--section=Goal", "--", str(path)])
    assert got == (0, "0\tab\n\0", "")


@pytest.mark.parametrize(
    "args,message",
    [
        (["--", "--", "FILE"], "needs at least one --section"),
        (["--", "--section=State"], "end the sections with '--'"),
        (["--", "--section=State", "--"], "needs at least one FILE"),
        (["--", "--value", "--section=State", "--", "FILE"], "--value must follow the --section"),
        (["--", "--section=State", "--bogus", "--", "FILE"], "unknown option '--bogus'"),
        (["--", "--section"], "--section needs a HEADING"),
        (["--", "--section=State", "--exact-heading", "--free-spacing", "--", "FILE"], "cannot be combined"),
        (["--", "--section=State", "--value", "--drop-comments", "--", "FILE"], "--drop-comments applies to --raw"),
        (["--", "--section=State", "--value", "--raw", "--", "FILE"], "--value cannot be combined with --raw"),
    ],
)
def test_records_usage_error_is_one_stderr_line_and_no_records(capsys, fixture_file, args, message):
    argv = ["read", "--records", *[str(fixture_file) if a == "FILE" else a for a in args]]
    status, out, err = _run_full(capsys, md_sections.main, argv)
    assert (status, out) == (1, "")
    assert message in err and err.count("\n") == 1, err


def test_records_named_after_another_option_is_a_usage_error(capsys, fixture_file):
    status, out, err = _run_full(capsys, md_sections.main, ["read", "--value", "--records", str(fixture_file)])
    assert (status, out) == (1, "")
    assert "--records must come straight after 'read'" in err


# ---------------------------------------------------------------------------
# task_status re-exports the readers
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "name",
    [
        "read_section",
        "section_regex",
        "section_value",
        "read_section_uncommented",
        "section_lines",
        "first_value_line",
        "is_horizontal_rule",
        "record_field",
        "read_state",
        "read_task_state",
        "EXIT_SECTION_ABSENT",
        "_section_pattern",
        "_split_heading_line",
        "_mask_inert_lines",
        "_SECTION_FLAGS",
        "_HTML_COMMENT_RE",
    ],
)
def test_task_status_exports_the_md_sections_reader(name):
    assert getattr(task_status, name) is getattr(md_sections, name)


def test_read_state_reads_the_state_value_uppercased(tmp_path):
    path = tmp_path / "status.md"
    path.write_text("## State\n<!-- One of: ... -->\n**done**\n", encoding="utf-8")
    assert md_sections.read_state(path) == "DONE"
    assert md_sections.read_state(str(path), upper=False) == "done"
    assert md_sections.read_state(tmp_path / "missing.md") == ""


# ---------------------------------------------------------------------------
# The real command-line start
# ---------------------------------------------------------------------------


def _start(*argv: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, *argv],
        cwd=str(_TEAM_DIR),
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


def test_command_line_read_imports_no_writer_modules(tmp_path):
    path = tmp_path / "status.md"
    path.write_text("## State\nWORKING\n", encoding="utf-8")

    result = _start(
        "-X", "importtime", "-m", "pgai_agent_kanban.lib.md_sections", "read", "--value", "--section=State", str(path)
    )

    assert result.returncode == 0 and result.stdout == "WORKING\n", result.stderr
    imported = [line.rsplit("|", 1)[-1].strip() for line in result.stderr.splitlines() if "|" in line]
    assert not {"tempfile", "inspect", "dataclasses"} & set(imported), imported
    package_modules = [name for name in imported if name.split(".")[0] == "pgai_agent_kanban"]
    assert len(package_modules) <= 4, package_modules


def test_command_line_exit_statuses(tmp_path):
    path = tmp_path / "doc.md"
    path.write_text("## Goal\nship it\n", encoding="utf-8")
    module = ("-m", "pgai_agent_kanban.lib.md_sections", "read")

    present = _start(*module, "--section=Goal", "--", str(path))
    absent = _start(*module, "--section=Absent", "--", str(path))
    unreadable = _start(*module, "--section=Goal", "--", str(tmp_path / "missing.md"))

    assert (present.returncode, present.stdout) == (0, "ship it\n")
    assert (absent.returncode, absent.stdout) == (3, "")
    assert (unreadable.returncode, unreadable.stdout) == (1, "")
    assert unreadable.stderr.startswith("cannot read ") and unreadable.stderr.count("\n") == 1


# ---------------------------------------------------------------------------
# md_field.sh: read_md_field's one start and read_md_fields
# ---------------------------------------------------------------------------

# A PATH directory whose python3, dirname and realpath each log one line
# (the program, the shell that started it) before running the real program,
# so a test sees every start of those programs without strace.
_LOGGED_PROGRAMS = ("python3", "dirname", "realpath")


def _start_logging_path(tmp_path: pathlib.Path) -> tuple[pathlib.Path, pathlib.Path]:
    """Return (bin directory, log file) for the logging programs of :data:`_LOGGED_PROGRAMS`."""
    bin_dir = tmp_path / "logging-bin"
    bin_dir.mkdir()
    log = tmp_path / "starts.log"
    for name in _LOGGED_PROGRAMS:
        real = shutil.which(name)
        assert real, f"{name} must be on PATH"
        wrapper = bin_dir / name
        wrapper.write_text(
            f"#!/bin/bash\nprintf '%s %s\\n' {name} \"$PPID\" >> {shlex.quote(str(log))}\n"
            f'exec {shlex.quote(real)} "$@"\n',
            encoding="utf-8",
        )
        wrapper.chmod(0o755)
    return bin_dir, log


def _md_field_script(body: str) -> str:
    return f"set -euo pipefail\nsource {shlex.quote(str(_MD_FIELD))}\n{body}"


@pytest.mark.parametrize(
    "call",
    [
        "read_md_field --value FILE State Goal",
        "read_md_field --drop-comments FILE State",
        "read_md_fields fields --section=State --value --section=Goal -- FILE FILE",
    ],
    ids=["read_md_field-value", "read_md_field-body", "read_md_fields"],
)
def test_one_call_starts_only_python3_from_the_calling_shell(tmp_path, call):
    path = tmp_path / "status.md"
    path.write_bytes(_FIXTURES["lf"])
    bin_dir, log = _start_logging_path(tmp_path)
    script = _md_field_script(
        f'PATH={shlex.quote(str(bin_dir))}:"$PATH"\n'
        f": > {shlex.quote(str(log))}\n"
        f"{call.replace('FILE', shlex.quote(str(path)))} > /dev/null || true\n"
        'echo "shell=$$"\n'
    )
    result = run_bash(tmp_path, script, timeout=60)
    assert result.returncode == 0, result.stderr
    shell_pid = result.stdout.strip().rpartition("shell=")[2]
    assert log.read_text(encoding="utf-8").splitlines() == [f"python3 {shell_pid}"], result.stderr


def test_sourcing_md_field_starts_no_program(tmp_path):
    bin_dir, log = _start_logging_path(tmp_path)
    script = (
        f'PATH={shlex.quote(str(bin_dir))}:"$PATH"\n'
        f"cd {shlex.quote(str(_TEAM_DIR))}\n"
        "source scripts/lib/md_field.sh\n"
        'printf "%s\\n" "$_PGAI_MD_FIELD_OWN_ROOT"\n'
    )
    result = run_bash(tmp_path, script, timeout=60)
    assert result.returncode == 0, result.stderr
    assert result.stdout == f"{_TEAM_DIR}\n"
    assert not log.exists() or log.read_text(encoding="utf-8") == ""


# Each pair read_md_fields is asked for: its heading and the options that
# follow its --section, which are also the read_md_field options that read
# the same pair alone.
_FIELD_PAIRS = (
    ("Goal", ""),
    ("Goal", "--value"),
    ("State", "--drop-comments"),
    ("Empty", "--value"),
    ("Absent", ""),
    ("Absent", "--value"),
    ("Repeated", "--end-at-rule"),
    ("Tight Spacing", "--free-spacing"),
    ("Tabbed", ""),
)


def test_read_md_fields_fills_the_array_as_single_reads_give_each_pair(tmp_path):
    good = tmp_path / "good.md"
    good.write_bytes(_FIXTURES["crlf"] + b"\r\n## Tabbed\r\na\tb\r\n\tc\r\n\r\nd\r\n")
    missing = tmp_path / "missing.md"
    files = [shlex.quote(str(good)), shlex.quote(str(missing))]
    specs = " ".join(f"{shlex.quote('--section=' + heading)} {options}" for heading, options in _FIELD_PAIRS)
    singles = "".join(
        f'rc=0; v="$(read_md_field {options} {file} {shlex.quote(heading)} 2>/dev/null)" || rc=$?\n'
        'printf "%s\\0%s\\0" "$rc" "$v"\n'
        for file in files
        for heading, options in _FIELD_PAIRS
    )
    script = _md_field_script(
        f"read_md_fields fields {specs} -- {' '.join(files)} 2>/dev/null\n"
        'printf "%s\\0" "${#fields[@]}" "${fields[@]}"\n'
        "printf 'SINGLES\\0'\n" + singles
    )
    result = run_bash(tmp_path, script, timeout=60)
    assert result.returncode == 0, result.stderr
    got, _, expected = result.stdout.partition("SINGLES\0")
    count, *fields = got.removesuffix("\0").split("\0")
    assert int(count) == len(fields) == 2 * len(files) * len(_FIELD_PAIRS)
    assert fields == expected.removesuffix("\0").split("\0")
    missing_fields = fields[len(fields) // 2 :]
    assert missing_fields == ["1", ""] * len(_FIELD_PAIRS)
    tabbed = fields[2 * (len(_FIELD_PAIRS) - 1) : 2 * len(_FIELD_PAIRS)]
    assert tabbed == ["0", "a\tb\n\tc\n\nd"]


def test_read_md_fields_prints_an_unreadable_file_once_per_section(tmp_path):
    missing = shlex.quote(str(tmp_path / "missing.md"))
    result = run_bash(
        tmp_path,
        _md_field_script(f"read_md_fields fields --section=State --section=Goal --value -- {missing}\n"),
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    lines = result.stderr.splitlines()
    assert len(lines) == 2 and all(line.startswith("cannot read ") and "missing.md" in line for line in lines)


@pytest.mark.parametrize(
    "call,needle",
    [
        ("read_md_fields", "must name the array to fill"),
        ("read_md_fields 'not a name' --section=State -- FILE", "must name the array to fill"),
        ("read_md_fields _rmf_target --section=State -- FILE", "must name the array to fill"),
        ("read_md_fields fields --section=State FILE", "end the sections with '--'"),
        ("read_md_fields fields --value --section=State -- FILE", "must follow the --section"),
    ],
    ids=["no-array", "bad-name", "reserved-name", "no-separator", "option-first"],
)
def test_read_md_fields_usage_error_returns_1_with_the_array_empty(tmp_path, call, needle):
    path = tmp_path / "doc.md"
    path.write_text("## State\nDONE\n", encoding="utf-8")
    script = _md_field_script(
        "fields=(stale)\n"
        f"rc=0; {call.replace('FILE', shlex.quote(str(path)))} || rc=$?\n"
        'printf "<rc=%s n=%s>" "$rc" "${#fields[@]}"\n'
    )
    result = run_bash(tmp_path, script, timeout=60)
    assert result.returncode == 0, result.stderr
    assert result.stdout in ("<rc=1 n=0>", "<rc=1 n=1>"), result.stdout
    assert needle in result.stderr and result.stderr.count("\n") == 1, result.stderr
    if "name the array" not in needle:
        assert result.stdout == "<rc=1 n=0>"


def test_read_md_fields_fills_a_caller_local_array_and_exports_nothing(tmp_path):
    path = shlex.quote(str(tmp_path / "doc.md"))
    (tmp_path / "doc.md").write_text("## State\nDONE\n", encoding="utf-8")
    script = _md_field_script(
        "before=\"$(env | LC_ALL=C sort)\"\n"
        f'reader() {{ local -a mine=(); read_md_fields mine --section=State --value -- {path}; echo "${{mine[*]}}"; }}\n'
        "reader\n"
        'echo "global=${mine[*]:-unset}"\n'
        '[[ "$before" == "$(env | LC_ALL=C sort)" ]] && echo same-env\n'
    )
    result = run_bash(tmp_path, script, timeout=60)
    assert result.returncode == 0, result.stderr
    assert result.stdout == "0 DONE\nglobal=unset\nsame-env\n"
