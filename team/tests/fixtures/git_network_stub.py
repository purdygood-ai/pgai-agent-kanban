"""
git_network_stub.py
====================
Test-only ``git`` PATH-shadowing interceptor for dashboard render-path fixtures.

WHY THIS EXISTS
---------------
A full dashboard refresh must be proven — not just code-inspected — never to
reach the network via git.  The only reliable way to prove
"zero network-capable git invocations" behaviorally is to put a stand-in
``git`` binary first on ``PATH`` that recognizes the network-capable verbs
(``fetch``, ``pull``, ``push``, ``clone``, ``ls-remote``), logs any such
invocation to a file, and returns an offline-safe result WITHOUT ever
touching the network.  Every other git invocation (``tag``, ``log``,
``status``, ``rev-parse``, ``branch``, etc.) delegates unchanged to the real
git binary so callers still see faithful local repository state.

This module formalizes a technique repeatedly built ad hoc in scratch
directories for one-off manual verification.  Promoting it to a shared, importable fixture
module makes the same interception available to permanent pytest coverage
(the network-stub and missing-tree fixtures built on it) instead of
living only in throwaway reasoning-trace scratch space.

HOW THE STUB DETECTS A NETWORK-CAPABLE INVOCATION
--------------------------------------------------
The stub inspects its own argv token-by-token (not a static text scan) and
flags an invocation the moment ANY argument exactly equals one of the five
network-capable git subcommand names.  This mirrors real git argument
parsing more faithfully than a regex over the command line: it fires for
``git -C "$dev_tree" ls-remote --tags origin``, ``git fetch origin --tags
--quiet``, etc., using the identical detection semantics regardless of
leading flags or path arguments.

USAGE
-----
    from tests.fixtures.git_network_stub import install_git_network_stub

    def test_something(tmp_path):
        log_file = tmp_path / "git-network-calls.log"
        env_overrides = install_git_network_stub(tmp_path / "stub-bin", log_file)
        result = subprocess.run([...], env={**os.environ, **env_overrides})
        assert log_file.read_text() == ""   # zero network calls
"""

from __future__ import annotations

import os
import shlex
import stat
from pathlib import Path

from tests.fixtures.real_command import real_command

# Git subcommands forbidden anywhere under team/scripts/dashboard/.
NETWORK_CAPABLE_VERBS: tuple[str, ...] = (
    "ls-remote",
    "fetch",
    "pull",
    "push",
    "clone",
)


def install_git_network_stub(
    bin_dir: Path,
    log_file: Path,
    *,
    succeed_verbs: tuple[str, ...] = (),
    fail_stderr: str = "",
    hang_verbs: tuple[str, ...] = (),
    hang_seconds: int = 600,
) -> dict[str, str]:
    """Write a network-intercepting ``git`` stub into *bin_dir*.

    Parameters
    ----------
    bin_dir:
        Directory to create (if absent) and place the stub ``git`` script
        into.  Caller should pass a path under pytest's ``tmp_path`` — never
        a bare ``/tmp`` path.
    log_file:
        Path the stub appends one line to per intercepted network-capable
        invocation.  The file is NOT pre-created here; callers assert on its
        absence or empty content to prove zero network calls, and on its
        content when a violation is deliberately planted.
    succeed_verbs:
        Network-capable verbs (a subset of ``NETWORK_CAPABLE_VERBS``) the
        stub answers with exit 0 instead of 1. They are still logged and
        still never reach any network -- the stub does nothing but log them.
        For a script under test that must get past a ``fetch`` to reach the
        ``push`` the test asserts on. Default: every network verb fails.
    fail_stderr:
        Text the stub writes to stderr (one line) when it fails a network
        verb, standing in for git's own error message -- for a script under
        test that must report that text. Default: a failing verb writes
        nothing.
    hang_verbs:
        Network-capable verbs the stub answers like a remote that never
        responds: it logs the invocation, sleeps *hang_seconds* (no CPU is
        spent), then -- only if nothing stopped it -- logs
        ``answered after <N>s: git ...`` and fails or succeeds as above. For
        proving a caller gives up on a contact. Default: none.
    hang_seconds:
        How long a hanging verb sleeps before answering. Default: 600.

    Returns
    -------
    dict[str, str]
        Environment overrides — a single ``PATH`` key with *bin_dir*
        prepended to the inherited ``PATH`` — for callers to merge into the
        subprocess environment (e.g. ``{**os.environ, **overrides}``).

    Skips (via the shared availability guard)
    ------------------------------------------
    When no ``git`` answers to delegate to. The stub hands over to git's
    own binary (``real_command("git")``), never to the first ``git`` on
    ``PATH``: in a wake that is the git-boundary guard, which would look git
    up on PATH again, find this stub, and hand back to it forever. Without a
    real git to fall back on, every ordinary (non-network) git call the
    dashboard makes would also break, producing false-positive test failures that have nothing to do
    with what the caller is actually checking -- absent means a narrated
    skip here, consistent with every other guarded binary in this test
    estate, never a raised exception.
    """
    unknown = sorted((set(succeed_verbs) | set(hang_verbs)) - set(NETWORK_CAPABLE_VERBS))
    if unknown:
        raise ValueError(
            f"succeed_verbs/hang_verbs {unknown} are not network-capable verbs; "
            f"choose from {list(NETWORK_CAPABLE_VERBS)}"
        )
    real_git = real_command("git")

    bin_dir.mkdir(parents=True, exist_ok=True)
    stub_path = bin_dir / "git"

    verb_pattern = "|".join(NETWORK_CAPABLE_VERBS)
    succeed_pattern = "|".join(succeed_verbs) or "''"
    hang_pattern = "|".join(hang_verbs) or "''"
    fail_line = f"printf '%s\\n' {shlex.quote(fail_stderr)} >&2" if fail_stderr else ":"
    stub_script = f"""#!/usr/bin/env bash
# Test-only git interceptor (network-stub fixture).
# Logs any network-capable invocation ({", ".join(NETWORK_CAPABLE_VERBS)})
# to LOG_FILE and returns WITHOUT reaching the network: exit 0 for a verb in
# the succeed list ({", ".join(succeed_verbs) or "none"}), else an
# offline-safe failure; a verb in the hang list ({", ".join(hang_verbs) or "none"})
# first sleeps {hang_seconds}s, like a remote that never answers. Every other
# invocation delegates unchanged to the real git binary.
set -u
REAL_GIT={real_git!r}
LOG_FILE={str(log_file)!r}
for _arg in "$@"; do
  case "$_arg" in
    {verb_pattern})
      printf '%s\\n' "git $*" >> "$LOG_FILE"
      case "$_arg" in
        {hang_pattern})
          sleep {int(hang_seconds)}
          printf '%s\\n' "answered after {int(hang_seconds)}s: git $*" >> "$LOG_FILE"
          ;;
      esac
      case "$_arg" in
        {succeed_pattern}) exit 0 ;;
      esac
      {fail_line}
      exit 1
      ;;
  esac
done
exec "$REAL_GIT" "$@"
"""
    stub_path.write_text(stub_script, encoding="utf-8")
    stub_path.chmod(stub_path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)

    existing_path = os.environ.get("PATH", "")
    return {"PATH": f"{bin_dir}{os.pathsep}{existing_path}"}
