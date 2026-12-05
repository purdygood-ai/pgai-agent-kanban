"""
test_container_prompt.py
========================
Unit tests for team/scripts/lib/container_prompt.sh, the start-up file the
container's entrypoint gives an interactive shell on a terminal.

Covered:
  - Read by an interactive shell, it runs the login start-up files of a
    scratch home first -- ~/.bash_profile, which sources ~/.bashrc and its
    own PS1 -- and then sets the container prompt, so the user's PS1 never
    shows.
  - The prompt: absent or empty kanban.cfg [docker] shell_prompt gives the
    container's name (container_name, else pgai-kanban) in blue and the
    directory in purple; none keeps the user's PS1; any other value is the
    PS1, with one pair of surrounding quotes removed; a quoted value keeps a
    '#' it holds, an unquoted one loses an inline comment.
  - Only the first of ~/.bash_profile, ~/.bash_login and ~/.profile is
    read, as bash -l reads them.
  - It leaves no function or variable of its own in the shell.
  - Sourced by a non-interactive shell it reads no start-up file and sets
    no PS1: it only defines container_prompt_ps1.

Every shell runs with a scratch HOME and a scratch kanban root under
tmp_path; nothing reads the operator's dotfiles or the live kanban root.
"""

from __future__ import annotations

import pathlib

import pytest

from tests.unit.shell_harness import run_bash

_TEAM_DIR = pathlib.Path(__file__).resolve().parent.parent.parent
_PROMPT_RC = _TEAM_DIR / "scripts" / "lib" / "container_prompt.sh"

_BLUE_NAME = "\\[\\e[34m\\]{name}\\[\\e[0m\\]"
_PURPLE_DIR = "\\[\\e[35m\\]\\W\\[\\e[0m\\]"


def _default_prompt(name: str = "pgai-kanban") -> str:
    return "[" + _BLUE_NAME.format(name=name) + " " + _PURPLE_DIR + "]\\$ "


def _scratch(tmp_path: pathlib.Path, cfg_text: str | None) -> tuple[pathlib.Path, pathlib.Path]:
    """(home, kanban root): a home whose ~/.bashrc sets its own PS1 and whose
    ~/.bash_profile sources it, and a root carrying *cfg_text* as kanban.cfg."""
    home = tmp_path / "home"
    home.mkdir()
    (home / ".bashrc").write_text("PS1='user-prompt> '\nUSER_BASHRC_READ=yes\n", encoding="utf-8")
    (home / ".bash_profile").write_text('source "$HOME/.bashrc"\n', encoding="utf-8")
    root = tmp_path / "kanban-root"
    root.mkdir()
    if cfg_text is not None:
        (root / "kanban.cfg").write_text(cfg_text, encoding="utf-8")
    return home, root


def _interactive(home: pathlib.Path, root: pathlib.Path, commands: str, tmp_path: pathlib.Path):
    """Run *commands* in `bash --rcfile container_prompt.sh -i`, as the entrypoint starts it."""
    return run_bash(
        tmp_path,
        f'exec bash --rcfile "{_PROMPT_RC}" -i',
        extra_env={"HOME": str(home), "PGAI_AGENT_KANBAN_ROOT_PATH": str(root)},
        stdin=commands + "\nexit 0\n",
    )


def _ps1(home: pathlib.Path, root: pathlib.Path, tmp_path: pathlib.Path) -> str:
    result = _interactive(home, root, 'printf "PS1=<%s>\\n" "$PS1"', tmp_path)
    assert result.returncode == 0, result.stderr
    lines = [line for line in result.stdout.splitlines() if line.startswith("PS1=<")]
    assert len(lines) == 1, result.stdout
    return lines[0][len("PS1=<") : -1]


@pytest.mark.parametrize(
    "cfg_text, expected",
    [
        (None, _default_prompt()),
        ("[docker]\nimage = pgai-kanban:latest\n", _default_prompt()),
        ("[docker]\nshell_prompt =\n", _default_prompt()),
        ("[docker]\ncontainer_name = board-two\n", _default_prompt("board-two")),
        ("[docker]\nshell_prompt = none\n", "user-prompt> "),
        ("[docker]\nshell_prompt = None\n", "user-prompt> "),
        ('[docker]\nshell_prompt = "[\\u \\W]\\$ "\n', "[\\u \\W]\\$ "),
        ("[docker]\nshell_prompt = '(box) '\n", "(box) "),
        ("[docker]\nshell_prompt = box>\n", "box>"),
        ('[docker]\nshell_prompt = "\\u@\\h:\\w # "\n', "\\u@\\h:\\w # "),
        ("[docker]\nshell_prompt = '; box # '  # trailing comment\n", "; box # "),
        ("[docker]\nshell_prompt = box> # a comment\n", "box>"),
        ("[docker]\r\nshell_prompt = \"a # b \"\r\n", "a # b "),
        ("[other]\nshell_prompt = wrong\n[docker]\nshell_prompt = right\nshell_prompt = later\n", "right"),
    ],
    ids=["no-cfg", "key-absent", "key-empty", "container-name", "none", "none-any-case", "double-quoted",
         "single-quoted", "bare", "quoted-hash", "quoted-hash-then-comment", "bare-then-comment", "crlf-quoted-hash",
         "first-in-docker-section"],
)
def test_prompt_is_set_after_the_users_start_up_files(
    tmp_path: pathlib.Path, cfg_text: str | None, expected: str
) -> None:
    home, root = _scratch(tmp_path, cfg_text)
    assert _ps1(home, root, tmp_path) == expected


def test_user_start_up_files_are_read_before_the_prompt(tmp_path: pathlib.Path) -> None:
    home, root = _scratch(tmp_path, None)
    result = _interactive(home, root, 'echo "BASHRC=${USER_BASHRC_READ:-no}"', tmp_path)
    assert result.returncode == 0, result.stderr
    assert "BASHRC=yes" in result.stdout, result.stdout


def test_only_the_first_login_file_is_read(tmp_path: pathlib.Path) -> None:
    home, root = _scratch(tmp_path, None)
    (home / ".bash_profile").unlink()
    (home / ".bash_login").write_text("LOGIN_FILE=bash_login\n", encoding="utf-8")
    (home / ".profile").write_text("LOGIN_FILE=profile\n", encoding="utf-8")
    result = _interactive(home, root, 'echo "LOGIN_FILE=${LOGIN_FILE:-none}"', tmp_path)
    assert result.returncode == 0, result.stderr
    assert "LOGIN_FILE=bash_login" in result.stdout, result.stdout


def test_the_start_up_file_leaves_nothing_of_its_own_in_the_shell(tmp_path: pathlib.Path) -> None:
    home, root = _scratch(tmp_path, None)
    result = _interactive(
        home,
        root,
        'declare -F | grep -c -e container_prompt -e read_ini; compgen -v | grep -c -e _container_prompt -e _INI_SCOPE',
        tmp_path,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.split() == ["0", "0"], result.stdout


def test_non_interactive_source_only_defines_the_function(tmp_path: pathlib.Path) -> None:
    home, root = _scratch(tmp_path, None)
    result = run_bash(
        tmp_path,
        f'PS1=unchanged; source "{_PROMPT_RC}"; echo "PS1=$PS1 BASHRC=${{USER_BASHRC_READ:-no}}"; '
        f'container_prompt_ps1 "{root}" "user> "',
        extra_env={"HOME": str(home)},
    )
    assert result.returncode == 0, result.stderr
    first, _, rest = result.stdout.partition("\n")
    assert first == "PS1=unchanged BASHRC=no", result.stdout
    assert rest == _default_prompt(), result.stdout
