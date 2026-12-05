"""
test_entrypoint_workspace.py
=============================
Pure-bash unit tests for docker/entrypoint.sh under the workspace model.

The entrypoint enforces the launcher's mount contract before doing anything
else: $PGAI_AGENT_KANBAN_ROOT_PATH and $HOME must each name an existing
directory, and the directory presented as the kanban root must be an
install.sh-populated install rather than a raw repository checkout (fail
loud, naming the unmet condition, the offending path, and a remedy, if not).
Once satisfied, it `cd`s into the kanban root and `exec`s `bash -l` — there
is still no startup-mode dispatch; a container is a workspace, not a
supervised scheduler. See test_entrypoint_mount_contract.py for the
dedicated coverage of the three refusal conditions; this module focuses on
the cd + exec bash -l behavior of the satisfied-contract path.

On a terminal (stdin and stderr a tty) the shell is instead
`bash --rcfile team/scripts/lib/container_prompt.sh -i`, which reads the
login start-up files and then sets the container prompt; the tests at the
end run the entrypoint on a pseudo-terminal with a scratch home whose
~/.bashrc sets its own PS1 and read the prompt bash draws.

These tests invoke docker/entrypoint.sh directly via bash in a subprocess.
No docker daemon is required: the script only touches the filesystem and
environment, so its full logic (including the final `exec bash -l`) can be
exercised on any host by feeding the spawned login shell commands on stdin
and reading them back from stdout.

Test naming describes behavior, never bug IDs or scaffolding labels.
"""

from __future__ import annotations

import os
import pathlib
import pty
import select
import stat
import subprocess
import time

import pytest

from tests.unit.shell_harness import run_bash

# Path to docker/entrypoint.sh, resolved from this test file's location.
# team/tests/unit/test_entrypoint_workspace.py -> repo root is three levels up.
_ENTRYPOINT_ABS = (pathlib.Path(__file__).parent.parent.parent.parent / "docker" / "entrypoint.sh").resolve()


def _isolated_home(tmp_path: pathlib.Path) -> pathlib.Path:
    """Return a fresh, empty directory to use as HOME for exec'd login shells.

    `bash -l` sources /etc/profile and the user's own login dotfiles
    (~/.bash_profile, ~/.bashrc, ...). Tests that reach the final `exec
    bash -l` must never inherit the real operator HOME — an empty tmp
    directory guarantees no dotfile sourcing happens, keeping stdout limited
    to exactly what the test itself asked the shell to print and keeping the
    exec'd shell fully isolated from the operator's own shell configuration.
    """
    home = tmp_path / "isolated_home"
    home.mkdir()
    return home


def _install_shaped_root(tmp_path: pathlib.Path, name: str = "kanban-root") -> pathlib.Path:
    """Return a fresh directory shaped like an install.sh-populated kanban root.

    install.sh copies team/scripts/ (source layout) to scripts/ (install
    layout) at the kanban root, and pseudocron.py sits directly under
    team/scripts/ in the source tree — so scripts/pseudocron.py is the
    concrete artifact that distinguishes an install from a raw checkout.
    Tests below that exercise the satisfied-contract cd + exec path need a
    root shaped this way, or the install-vs-checkout condition refuses
    before the cd + exec behavior under test ever runs.
    """
    root = tmp_path / name
    (root / "scripts").mkdir(parents=True)
    (root / "scripts" / "pseudocron.py").write_text("# stub\n", encoding="utf-8")
    return root


# ---------------------------------------------------------------------------
# File sanity
# ---------------------------------------------------------------------------


def test_entrypoint_file_exists_in_repo() -> None:
    """docker/entrypoint.sh must exist at the expected path in the repo."""
    assert _ENTRYPOINT_ABS.exists(), (
        f"docker/entrypoint.sh not found at {_ENTRYPOINT_ABS!s}. " "This file must be committed to the repository."
    )


def test_entrypoint_is_executable() -> None:
    """docker/entrypoint.sh must have executable permission."""
    file_stat = _ENTRYPOINT_ABS.stat()
    is_executable = bool(file_stat.st_mode & (stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH))
    assert is_executable, f"docker/entrypoint.sh is not executable; current mode: {oct(file_stat.st_mode)}"


# ---------------------------------------------------------------------------
# Fail-loud on missing root
# ---------------------------------------------------------------------------


def test_unset_root_path_exits_one_naming_the_variable(tmp_path: pathlib.Path) -> None:
    """PGAI_AGENT_KANBAN_ROOT_PATH unset -> exit 1, error names the variable.

    The env var is unset inside the bash script text itself so the test is
    immune to whatever the parent test process happens to have exported.
    """
    result = run_bash(
        tmp_path,
        f"unset PGAI_AGENT_KANBAN_ROOT_PATH; bash {_ENTRYPOINT_ABS!s} < /dev/null",
    )

    assert result.returncode == 1, (
        f"expected exit 1; got {result.returncode}\n" f"stdout: {result.stdout!r}\nstderr: {result.stderr!r}"
    )
    assert "PGAI_AGENT_KANBAN_ROOT_PATH" in result.stderr, f"variable name not named in stderr:\n{result.stderr!r}"


def test_root_path_set_to_nonexistent_directory_exits_one_naming_it(
    tmp_path: pathlib.Path,
) -> None:
    """PGAI_AGENT_KANBAN_ROOT_PATH pointing at an absent directory -> exit 1, path named."""
    missing_root = tmp_path / "does-not-exist"

    result = run_bash(
        tmp_path,
        f"bash {_ENTRYPOINT_ABS!s} < /dev/null",
        extra_env={"PGAI_AGENT_KANBAN_ROOT_PATH": str(missing_root)},
    )

    assert result.returncode == 1, (
        f"expected exit 1; got {result.returncode}\n" f"stdout: {result.stdout!r}\nstderr: {result.stderr!r}"
    )
    assert str(missing_root) in result.stderr, f"missing root path not named in stderr:\n{result.stderr!r}"


def test_root_path_set_to_a_file_not_a_directory_exits_one(tmp_path: pathlib.Path) -> None:
    """PGAI_AGENT_KANBAN_ROOT_PATH pointing at a plain file (not a directory) -> exit 1."""
    not_a_dir = tmp_path / "root-is-a-file"
    not_a_dir.write_text("not a directory\n", encoding="utf-8")

    result = run_bash(
        tmp_path,
        f"bash {_ENTRYPOINT_ABS!s} < /dev/null",
        extra_env={"PGAI_AGENT_KANBAN_ROOT_PATH": str(not_a_dir)},
    )

    assert result.returncode == 1, (
        f"expected exit 1; got {result.returncode}\n" f"stdout: {result.stdout!r}\nstderr: {result.stderr!r}"
    )
    assert str(not_a_dir) in result.stderr, f"root path not named in stderr:\n{result.stderr!r}"


# ---------------------------------------------------------------------------
# cd + exec bash -l behavior
# ---------------------------------------------------------------------------


def test_valid_root_lands_the_shell_in_that_directory(tmp_path: pathlib.Path) -> None:
    """A valid root -> the exec'd shell's cwd is that root directory.

    Feeds `pwd` on stdin to the spawned login shell (bash -l reads commands
    from stdin when stdin is not a terminal) and asserts the printed cwd
    matches the target directory exactly.
    """
    root = _install_shaped_root(tmp_path)

    result = run_bash(
        tmp_path,
        f"bash {_ENTRYPOINT_ABS!s}",
        extra_env={
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(root),
            "HOME": str(_isolated_home(tmp_path)),
        },
        stdin="pwd\n",
    )

    assert result.returncode == 0, (
        f"expected exit 0; got {result.returncode}\n" f"stdout: {result.stdout!r}\nstderr: {result.stderr!r}"
    )
    printed_cwd = result.stdout.strip().splitlines()[-1] if result.stdout.strip() else ""
    assert printed_cwd == str(root), (
        f"shell did not land in the kanban root; expected {str(root)!r}, "
        f"got {printed_cwd!r}\nfull stdout: {result.stdout!r}"
    )


def test_valid_root_execs_a_login_shell(tmp_path: pathlib.Path) -> None:
    """The exec'd shell is a login shell (bash -l), not a plain interactive shell.

    `shopt login_shell` only reports on when bash was invoked with -l (or as
    a login shell via argv[0]). Confirms the entrypoint's contract literally:
    `exec bash -l`, not `exec bash`.
    """
    root = _install_shaped_root(tmp_path)

    result = run_bash(
        tmp_path,
        f"bash {_ENTRYPOINT_ABS!s}",
        extra_env={
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(root),
            "HOME": str(_isolated_home(tmp_path)),
        },
        stdin="shopt -q login_shell && echo IS_LOGIN_SHELL || echo NOT_LOGIN_SHELL\n",
    )

    assert result.returncode == 0, (
        f"expected exit 0; got {result.returncode}\n" f"stdout: {result.stdout!r}\nstderr: {result.stderr!r}"
    )
    assert "IS_LOGIN_SHELL" in result.stdout, f"exec'd shell is not a login shell:\nstdout: {result.stdout!r}"


def test_valid_root_replaces_the_process_not_a_subshell(tmp_path: pathlib.Path) -> None:
    """exec replaces the entrypoint process; the shell inherits entrypoint's PID.

    Confirms `exec bash -l` (process replacement) rather than a forked child
    shell. $$ inside the login shell must equal the PID the parent bash
    process reported for itself before the exec.
    """
    root = _install_shaped_root(tmp_path)

    result = run_bash(
        tmp_path,
        f'echo "PARENT_PID=$$"; exec bash {_ENTRYPOINT_ABS!s}',
        extra_env={
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(root),
            "HOME": str(_isolated_home(tmp_path)),
        },
        stdin='echo "CHILD_PID=$$"\n',
    )

    assert result.returncode == 0, (
        f"expected exit 0; got {result.returncode}\n" f"stdout: {result.stdout!r}\nstderr: {result.stderr!r}"
    )
    lines = [line for line in result.stdout.splitlines() if line.strip()]
    parent_pid = next((l for l in lines if l.startswith("PARENT_PID=")), None)
    child_pid = next((l for l in lines if l.startswith("CHILD_PID=")), None)
    assert (
        parent_pid is not None and child_pid is not None
    ), f"expected PARENT_PID and CHILD_PID markers in stdout:\n{result.stdout!r}"
    assert parent_pid.split("=", 1)[1] == child_pid.split("=", 1)[1], (
        "exec did not replace the process — the login shell has a different "
        f"PID than the shell that called entrypoint.sh: {parent_pid!r} vs {child_pid!r}"
    )


# ---------------------------------------------------------------------------
# The container prompt on a terminal
# ---------------------------------------------------------------------------


def _run_on_a_terminal(tmp_path: pathlib.Path, root: pathlib.Path, home: pathlib.Path, typed: str) -> str:
    """Run the entrypoint with a pseudo-terminal as stdin, stdout and stderr,
    type *typed* into it, and return everything the terminal showed."""
    master, slave = pty.openpty()
    env = dict(os.environ)
    env.update({"PGAI_AGENT_KANBAN_ROOT_PATH": str(root), "HOME": str(home), "TERM": "dumb"})
    proc = subprocess.Popen(
        ["bash", str(_ENTRYPOINT_ABS)],
        stdin=slave,
        stdout=slave,
        stderr=slave,
        env=env,
        cwd=tmp_path,
        start_new_session=True,
    )
    os.close(slave)
    os.write(master, typed.encode())
    shown = b""
    deadline = time.monotonic() + 30
    try:
        while time.monotonic() < deadline:
            ready, _, _ = select.select([master], [], [], 0.2)
            if not ready:
                if proc.poll() is not None:
                    break
                continue
            try:
                chunk = os.read(master, 4096)
            except OSError:  # EIO: the terminal's last writer exited
                break
            if not chunk:
                break
            shown += chunk
    finally:
        if proc.poll() is None:
            proc.kill()
        proc.wait(timeout=10)
        os.close(master)
    return shown.decode("utf-8", errors="replace")


def _home_with_its_own_prompt(tmp_path: pathlib.Path) -> pathlib.Path:
    """A scratch home whose ~/.bashrc sets its own PS1, read through ~/.bash_profile."""
    home = _isolated_home(tmp_path)
    (home / ".bashrc").write_text("PS1='user-prompt> '\n", encoding="utf-8")
    (home / ".bash_profile").write_text('source "$HOME/.bashrc"\n', encoding="utf-8")
    return home


_BLUE = "\x1b[34m"
_PURPLE = "\x1b[35m"
_RESET = "\x1b[0m"


@pytest.mark.parametrize(
    "cfg_text, name",
    [(None, "pgai-kanban"), ("[docker]\ncontainer_name = board-two\n", "board-two")],
    ids=["default-name", "container-name"],
)
def test_terminal_shell_shows_the_container_name_in_blue_and_the_directory_in_purple(
    tmp_path: pathlib.Path, cfg_text: str | None, name: str
) -> None:
    root = _install_shaped_root(tmp_path)
    if cfg_text is not None:
        (root / "kanban.cfg").write_text(cfg_text, encoding="utf-8")
    shown = _run_on_a_terminal(tmp_path, root, _home_with_its_own_prompt(tmp_path), "exit 0\n")

    assert f"[{_BLUE}{name}{_RESET} {_PURPLE}{root.name}{_RESET}]$ " in shown, repr(shown)
    assert "user-prompt> " not in shown, repr(shown)


@pytest.mark.parametrize(
    "value, drawn",
    [('"box(\\W)> "', "box(kanban-root)> "), ("none", "user-prompt> ")],
    ids=["configured", "none"],
)
def test_terminal_shell_shows_the_configured_prompt_or_the_users_under_none(
    tmp_path: pathlib.Path, value: str, drawn: str
) -> None:
    root = _install_shaped_root(tmp_path)
    (root / "kanban.cfg").write_text(f"[docker]\nshell_prompt = {value}\n", encoding="utf-8")
    shown = _run_on_a_terminal(tmp_path, root, _home_with_its_own_prompt(tmp_path), "exit 0\n")

    assert drawn in shown, repr(shown)
    assert _BLUE not in shown, repr(shown)


def test_piped_shell_keeps_the_users_prompt_and_stays_a_login_shell(tmp_path: pathlib.Path) -> None:
    """With stdin not a terminal the entrypoint still execs bash -l: no
    container prompt is set, so no script's output changes."""
    root = _install_shaped_root(tmp_path)
    result = run_bash(
        tmp_path,
        f"bash {_ENTRYPOINT_ABS!s}",
        extra_env={"PGAI_AGENT_KANBAN_ROOT_PATH": str(root), "HOME": str(_home_with_its_own_prompt(tmp_path))},
        stdin='shopt -q login_shell && echo LOGIN; printf "PS1=<%s>\\n" "$PS1"\n',
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines()[-2:] == ["LOGIN", "PS1=<user-prompt> >"], result.stdout
