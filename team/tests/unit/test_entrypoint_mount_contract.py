"""
test_entrypoint_mount_contract.py
==================================
Behavioral unit tests for docker/entrypoint.sh — the container startup
script that enforces the launcher's mount contract before landing the
operator in a shell.

The launcher (team/scripts/container-shell.sh) promises the entrypoint three
things: PGAI_AGENT_KANBAN_ROOT_PATH names an existing, bind-mounted kanban
root; HOME names an existing, bind-mounted operator home; and the directory
presented as the kanban root is one install.sh has populated, never a raw
repository checkout. This suite drives docker/entrypoint.sh directly as a
shell script against temporary directories — no container engine is started
— and covers each of the three refusals plus the satisfied-contract success
path, asserting on the dual-channel refusal each one prints (a stable error
key, a message naming the unmet condition and the offending path, and a
remedy runnable as printed) rather than the exit code alone.

Test naming describes behavior, never bug IDs or scaffolding labels.
"""

from __future__ import annotations

import os
import pathlib
import re

import pytest

from pgai_agent_kanban.lib.error_contract import parse_error_contract
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import run_bash

# ---------------------------------------------------------------------------
# Path resolution — anchored to the test file location.
# test file:  team/tests/unit/test_entrypoint_mount_contract.py
# team/:      team/tests/unit/../../../ = team/ (3 levels up)
# repo root:  team/../                  = repo root
# ---------------------------------------------------------------------------
_TEAM_DIR = pathlib.Path(__file__).parent.parent.parent
_REPO_ROOT = _TEAM_DIR.parent
_ENTRYPOINT = _REPO_ROOT / "docker" / "entrypoint.sh"


# ---------------------------------------------------------------------------
# Shared fixture builders
# ---------------------------------------------------------------------------


def _make_install_root(tmp_path: pathlib.Path, name: str = "install_root") -> pathlib.Path:
    """Build a directory shaped like an install.sh-populated kanban root.

    The distinguishing artifact install.sh always produces is
    scripts/pseudocron.py — install.sh copies team/scripts/ (source layout)
    to scripts/ (install layout) at the kanban root, and pseudocron.py sits
    directly under team/scripts/ in the source tree.
    """
    root = tmp_path / name
    (root / "scripts").mkdir(parents=True)
    (root / "scripts" / "pseudocron.py").write_text("# stub\n", encoding="utf-8")
    return root


def _make_checkout_root(tmp_path: pathlib.Path, name: str = "checkout_root") -> pathlib.Path:
    """Build a directory shaped like a raw repository checkout: helpers live
    at team/scripts/ instead of scripts/, exactly the layout a checkout
    mounted in an install's place produces.
    """
    root = tmp_path / name
    (root / "team" / "scripts").mkdir(parents=True)
    (root / "team" / "scripts" / "pseudocron.py").write_text("# stub\n", encoding="utf-8")
    return root


def _make_home(tmp_path: pathlib.Path, name: str = "home") -> pathlib.Path:
    home = tmp_path / name
    home.mkdir()
    return home


def _refusal(result, error_key: str) -> dict:
    """Assert *result* is a dual-channel refusal under *error_key*, exiting 1,
    whose remedy is runnable as printed; return its error/message/remedy.
    """
    assert result.returncode == 1, f"expected exit 1; got {result.returncode}\nstderr: {result.stderr!r}"
    contract = parse_error_contract(result.stderr)
    assert contract is not None, f"stderr carries no error/message/remedy block:\n{result.stderr!r}"
    assert contract["error"] == error_key, f"unexpected error key:\n{result.stderr!r}"
    assert contract["message"], f"empty message:\n{result.stderr!r}"
    assert not re.search(r"<[^<>]+>", contract["remedy"]), f"remedy carries a placeholder:\n{contract['remedy']!r}"
    return contract


# ---------------------------------------------------------------------------
# Condition 1 — PGAI_AGENT_KANBAN_ROOT_PATH
# ---------------------------------------------------------------------------


def test_missing_kanban_root_env_var_refuses_naming_variable_and_remedy(
    tmp_path: pathlib.Path,
) -> None:
    """No PGAI_AGENT_KANBAN_ROOT_PATH at all -> non-zero exit, variable named,
    a host-runnable remedy printed.
    """
    home = _make_home(tmp_path)

    result = run_bash(
        tmp_path,
        f"unset PGAI_AGENT_KANBAN_ROOT_PATH; bash {_ENTRYPOINT}",
        extra_env={"HOME": str(home)},
    )

    contract = _refusal(result, "entrypoint.kanban_root_missing")
    assert "PGAI_AGENT_KANBAN_ROOT_PATH" in contract["message"], f"variable not named:\n{result.stderr!r}"
    assert "container-shell.sh" in contract["remedy"], f"remedy names no host-runnable fix:\n{result.stderr!r}"
    assert "--kanban-root" in contract["remedy"], f"remedy names no kanban root:\n{result.stderr!r}"


def test_the_printed_launch_remedy_runs_from_a_clean_shell_and_passes_the_built_image_tag(
    tmp_path: pathlib.Path,
) -> None:
    """The kanban-root remedy, pasted into a clean host shell in a checkout,
    gets past the launcher's root bootstrap and runs the image docker/build.sh
    tags (a stub container engine records the call; nothing is started).
    """
    home = _make_home(tmp_path)
    (home / "pgai_agent_kanban").mkdir()
    refusal = run_bash(
        tmp_path,
        f"unset PGAI_AGENT_KANBAN_ROOT_PATH; bash {_ENTRYPOINT}",
        extra_env={"HOME": str(home)},
    )
    remedy = _refusal(refusal, "entrypoint.kanban_root_missing")["remedy"]

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    engine_log = tmp_path / "engine-calls.log"
    (bin_dir / "docker").write_text(
        '#!/usr/bin/env bash\nprintf \'%s\\n\' "$@" >> "${FAKE_ENGINE_LOG:?}"\nexit 0\n', encoding="utf-8"
    )
    (bin_dir / "docker").chmod(0o755)
    (tmp_path / "temp").mkdir()
    clean_env = build_scrubbed_env(
        home_dir=home,
        extra_path_dirs=[bin_dir],
        extra_env={"FAKE_ENGINE_LOG": str(engine_log), "PGAI_AGENT_KANBAN_TEMP_DIR": str(tmp_path / "temp")},
    )

    launched = run_bash(tmp_path, remedy, cwd=_REPO_ROOT, base_env=clean_env)

    assert launched.returncode == 0, f"remedy {remedy!r} failed:\n{launched.stderr}"
    assert "shell-env missing or broken" not in launched.stderr, launched.stderr
    argv = engine_log.read_text(encoding="utf-8").splitlines()
    # The managed-container lookup (the stub's empty answer reads as absent), the image
    # presence probe (its exit 0 reads as present), then the temporary run.
    assert argv[:7] == ["container", "inspect", "pgai-kanban", "image", "inspect", "pgai-kanban:latest", "run"], argv
    assert argv[-1] == "pgai-kanban:latest", f"the launcher ran {argv[-1]!r}, not the image docker/build.sh tags"
    assert f"PGAI_AGENT_KANBAN_ROOT_PATH={home / 'pgai_agent_kanban'}" in argv, argv


def test_kanban_root_pointing_at_absent_directory_refuses_naming_path(
    tmp_path: pathlib.Path,
) -> None:
    """PGAI_AGENT_KANBAN_ROOT_PATH set to a nonexistent directory -> non-zero
    exit, the offending path named.
    """
    home = _make_home(tmp_path)
    missing_root = tmp_path / "does-not-exist"

    result = run_bash(
        tmp_path,
        f"bash {_ENTRYPOINT}",
        extra_env={"HOME": str(home), "PGAI_AGENT_KANBAN_ROOT_PATH": str(missing_root)},
    )

    contract = _refusal(result, "entrypoint.kanban_root_missing")
    assert str(missing_root) in contract["message"], f"missing root path not named:\n{result.stderr!r}"


# ---------------------------------------------------------------------------
# Condition 1 — a root this user cannot read or write
#
# A stand-in ``id`` first on PATH answers ``id -u`` with another number, so
# the entrypoint sees itself as a container user whose id differs from the
# folder owner's -- the docker case -- while file permissions stay real.
# ---------------------------------------------------------------------------

_OTHER_UID = "4242"

_needs_non_root = pytest.mark.skipif(os.geteuid() == 0, reason="root reads and writes every folder")


def _other_uid_path(tmp_path: pathlib.Path) -> str:
    bin_dir = tmp_path / "id_bin"
    bin_dir.mkdir()
    (bin_dir / "id").write_text(
        f'#!/usr/bin/env bash\n[[ "$1" == -u ]] && {{ echo {_OTHER_UID}; exit 0; }}\nexec /usr/bin/id "$@"\n',
        encoding="utf-8",
    )
    (bin_dir / "id").chmod(0o755)
    return f"{bin_dir}:{os.environ.get('PATH', '/usr/bin:/bin')}"


@pytest.fixture
def closed_parent(tmp_path: pathlib.Path):
    """An install root inside a mode-000 parent; the mode is restored after."""
    parent = tmp_path / "closed"
    parent.mkdir()
    root = _make_install_root(parent)
    parent.chmod(0o000)
    yield parent, root
    parent.chmod(0o755)


@_needs_non_root
def test_root_behind_a_folder_this_user_cannot_search_names_both_ids_and_the_two_ways_out(
    tmp_path: pathlib.Path, closed_parent
) -> None:
    parent, root = closed_parent
    home = _make_home(tmp_path)

    result = run_bash(
        tmp_path,
        f"bash {_ENTRYPOINT}",
        extra_env={
            "HOME": str(home),
            "PGAI_AGENT_KANBAN_ROOT_PATH": str(root),
            "PATH": _other_uid_path(tmp_path),
        },
    )

    contract = _refusal(result, "entrypoint.kanban_root_access_denied")
    owner = str(os.getuid())
    assert f"uid {_OTHER_UID}" in contract["message"], result.stderr
    assert f"owned by uid {owner}" in contract["message"], result.stderr
    assert str(parent) in contract["message"] and str(root) in contract["message"], result.stderr
    assert "podman" in contract["message"], result.stderr
    assert contract["remedy"].startswith(f"docker/build.sh debian --uid {owner} && "), contract["remedy"]
    assert "container-shell.sh --kanban-root" in contract["remedy"], contract["remedy"]


@_needs_non_root
def test_readable_but_unwritable_root_is_refused_before_any_shell_starts(tmp_path: pathlib.Path) -> None:
    root = _make_install_root(tmp_path)
    home = _make_home(tmp_path)
    marker = tmp_path / "shell-started"
    (home / ".bash_profile").write_text(f"touch {marker}\n", encoding="utf-8")
    root.chmod(0o555)
    try:
        result = run_bash(
            tmp_path,
            f"bash {_ENTRYPOINT}",
            extra_env={
                "HOME": str(home),
                "PGAI_AGENT_KANBAN_ROOT_PATH": str(root),
                "PATH": _other_uid_path(tmp_path),
            },
            stdin="exit 0\n",
        )
    finally:
        root.chmod(0o755)

    contract = _refusal(result, "entrypoint.kanban_root_access_denied")
    assert f"uid {_OTHER_UID}" in contract["message"] and f"uid {os.getuid()}" in contract["message"], result.stderr
    assert not marker.exists(), "a login shell started before the refusal"


@_needs_non_root
def test_root_closed_to_its_own_owner_names_a_chmod_remedy_that_clears_it(tmp_path: pathlib.Path) -> None:
    root = _make_install_root(tmp_path)
    home = _make_home(tmp_path)
    root.chmod(0o555)
    env = {"HOME": str(home), "PGAI_AGENT_KANBAN_ROOT_PATH": str(root)}
    try:
        refused = run_bash(tmp_path, f"bash {_ENTRYPOINT}", extra_env=env, stdin="exit 0\n")
        remedy = _refusal(refused, "entrypoint.kanban_root_access_denied")["remedy"]
        assert remedy.startswith("chmod u+rwx "), remedy
        fixed = run_bash(tmp_path, f"{remedy} && bash {_ENTRYPOINT}", extra_env=env, stdin="pwd\n")
    finally:
        root.chmod(0o755)

    assert fixed.returncode == 0, fixed.stderr
    assert fixed.stdout.strip() == str(root), fixed.stdout


# ---------------------------------------------------------------------------
# Condition 2 — HOME
# ---------------------------------------------------------------------------


def test_missing_home_env_var_refuses_naming_variable_and_remedy(
    tmp_path: pathlib.Path,
) -> None:
    """A valid, install-shaped kanban root but no HOME at all -> non-zero
    exit, HOME named, a host-runnable remedy printed.
    """
    root = _make_install_root(tmp_path)

    result = run_bash(
        tmp_path,
        f"unset HOME; bash {_ENTRYPOINT}",
        extra_env={"PGAI_AGENT_KANBAN_ROOT_PATH": str(root)},
    )

    contract = _refusal(result, "entrypoint.home_missing")
    assert "HOME" in contract["message"], f"HOME not named:\n{result.stderr!r}"
    assert "container-shell.sh" in contract["remedy"], f"remedy does not point back at the launcher:\n{result.stderr!r}"
    assert str(root) in contract["remedy"], f"remedy does not name the mounted kanban root:\n{result.stderr!r}"


def test_home_pointing_at_absent_directory_refuses_naming_path(
    tmp_path: pathlib.Path,
) -> None:
    """HOME set to a nonexistent directory -> non-zero exit, the offending
    path named.
    """
    root = _make_install_root(tmp_path)
    missing_home = tmp_path / "no-such-home"

    result = run_bash(
        tmp_path,
        f"bash {_ENTRYPOINT}",
        extra_env={"PGAI_AGENT_KANBAN_ROOT_PATH": str(root), "HOME": str(missing_home)},
    )

    contract = _refusal(result, "entrypoint.home_missing")
    assert str(missing_home) in contract["message"], f"missing HOME path not named:\n{result.stderr!r}"


# ---------------------------------------------------------------------------
# Condition 3 — install, not a raw repository checkout
# ---------------------------------------------------------------------------


def test_checkout_mounted_as_kanban_root_refuses_naming_checkout_and_install_remedy(
    tmp_path: pathlib.Path,
) -> None:
    """A raw repository checkout (helpers at team/scripts/, none at scripts/)
    mounted in the install's place -> non-zero exit, the checkout condition
    named, and a remedy naming the install.sh invocation that populates a
    volume.
    """
    root = _make_checkout_root(tmp_path)
    home = _make_home(tmp_path)

    result = run_bash(
        tmp_path,
        f"bash {_ENTRYPOINT}",
        extra_env={"PGAI_AGENT_KANBAN_ROOT_PATH": str(root), "HOME": str(home)},
    )

    contract = _refusal(result, "entrypoint.root_is_checkout")
    assert str(root) in contract["message"], f"offending kanban-root path not named:\n{result.stderr!r}"
    assert "checkout" in contract["message"], f"message does not name the checkout condition:\n{result.stderr!r}"
    assert (
        "team/scripts" in contract["message"]
    ), f"message does not explain the checkout-vs-install layout difference:\n{result.stderr!r}"
    assert "install.sh" in contract["remedy"], f"remedy does not name the install.sh invocation:\n{result.stderr!r}"
    assert str(root) in contract["remedy"], f"remedy does not run from the mounted checkout:\n{result.stderr!r}"


def test_kanban_root_missing_install_artifact_refuses_even_without_checkout_layout(
    tmp_path: pathlib.Path,
) -> None:
    """A kanban root that is neither install-shaped nor checkout-shaped (e.g.
    an empty directory) still refuses -- the contract requires a positive
    install signal, not merely the absence of a checkout signal.
    """
    root = tmp_path / "empty_root"
    root.mkdir()
    home = _make_home(tmp_path)

    result = run_bash(
        tmp_path,
        f"bash {_ENTRYPOINT}",
        extra_env={"PGAI_AGENT_KANBAN_ROOT_PATH": str(root), "HOME": str(home)},
    )

    contract = _refusal(result, "entrypoint.root_not_install")
    assert str(root) in contract["message"], f"offending kanban-root path not named:\n{result.stderr!r}"
    assert "scripts/pseudocron.py" in contract["message"], f"message names no install signal:\n{result.stderr!r}"
    assert "install.sh" in contract["remedy"], f"remedy does not name the install.sh invocation:\n{result.stderr!r}"


# ---------------------------------------------------------------------------
# Satisfied contract — unchanged success path
# ---------------------------------------------------------------------------


def test_satisfied_contract_lands_in_kanban_root_via_login_shell(
    tmp_path: pathlib.Path,
) -> None:
    """All three conditions satisfied -> the script cd's into the kanban root
    and execs a login bash exactly as before.

    bash -l with no -c and non-interactive stdin still reads and runs
    commands from stdin, so feeding `pwd` proves both that the exec
    happened and that the working directory is the kanban root.
    """
    root = _make_install_root(tmp_path)
    home = _make_home(tmp_path)

    result = run_bash(
        tmp_path,
        f"bash {_ENTRYPOINT}",
        extra_env={"PGAI_AGENT_KANBAN_ROOT_PATH": str(root), "HOME": str(home)},
        stdin="pwd\n",
    )

    assert result.returncode == 0, f"expected exit 0; got {result.returncode}\nstderr: {result.stderr!r}"
    assert result.stdout.strip() == str(root), f"login shell did not land in the kanban root:\n{result.stdout!r}"


def test_satisfied_contract_produces_no_error_output(tmp_path: pathlib.Path) -> None:
    """The satisfied-contract path prints no refusal text -- a clean landing,
    not a warning-then-continue.
    """
    root = _make_install_root(tmp_path)
    home = _make_home(tmp_path)

    result = run_bash(
        tmp_path,
        f"bash {_ENTRYPOINT}",
        extra_env={"PGAI_AGENT_KANBAN_ROOT_PATH": str(root), "HOME": str(home)},
        stdin="exit 0\n",
    )

    assert result.returncode == 0, f"expected exit 0; got {result.returncode}\nstderr: {result.stderr!r}"
    assert "ERROR" not in result.stderr, f"unexpected error output:\n{result.stderr!r}"
    assert parse_error_contract(result.stderr) is None, f"unexpected refusal output:\n{result.stderr!r}"
