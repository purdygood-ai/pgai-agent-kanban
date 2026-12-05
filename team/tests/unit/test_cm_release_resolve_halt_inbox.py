"""
test_cm_release_resolve_halt_inbox.py
=====================================
cm_release_resolve_squash_conflict (team/scripts/lib/cm/release_resolve.sh)
HALTs on trigger 5 when the cancel-and-rebundle module could not cancel the
RC. The module writes its own inbox entry about that HALT, so the HALT
passes --no-inbox when the module reported one, and --inbox (cm_halt writes
the entry) when the module wrote none or failed.

cm_release_record_push_lag (same file) appends one Push Lag Event per
version: called a second time for the same version it still narrates the
refused push but appends nothing, and an earlier version's event does not
stop this version's. Its notice promises the push-lag check's retry only
when the project's push_to_remote reads "true" (pp_push_lag_setting, the
check's own rule); for any other value, or when the setting cannot be read,
it promises none and names push-watchdog.sh.

git, pp_run_ops and cm_halt are shell stubs; nothing outside tmp_path is
touched.
"""

from __future__ import annotations

import pathlib
import textwrap

import pytest

from tests.unit.shell_harness import run_bash

_TEAM = pathlib.Path(__file__).resolve().parents[2]
_LIB = _TEAM / "scripts" / "lib" / "cm" / "release_resolve.sh"


def _run(tmp_path: pathlib.Path, module_out: str, module_rc: int):
    out_file = tmp_path / "module.out"
    out_file.write_text(module_out + "\n", encoding="utf-8")
    script = textwrap.dedent(f"""\
        set -uo pipefail
        source {str(_LIB)!r}
        git() {{
          case "$*" in
            *"diff --name-only"*) echo "src/a.txt" ;;
          esac
          return 0
        }}
        pp_run_ops() {{ cat {str(out_file)!r}; return {module_rc}; }}
        pgai_emit_error_contract() {{ :; }}
        cm_halt() {{ echo "HALT: key=$1 flag=${{4:-none}}"; exit 1; }}
        PROJECT_NAME=demo ACTIVE_RC=v1.2.3 KANBAN_ROOT={str(tmp_path)!r} REPO_ROOT={str(tmp_path)!r}
        RC_BRANCH=rc/v1.2.3 MAIN_BRANCH=main MAIN_SHA=abc1234 RC_SHA=def5678
        cm_release_resolve_squash_conflict 1
    """)
    return run_bash(tmp_path, script, timeout=30)


@pytest.mark.parametrize(
    "module_out, module_rc, flag",
    [
        ("outcome=halt\nreason=no row matched\nentry_id=INBOX-0004", 0, "--no-inbox"),
        ("outcome=halt\nreason=no row matched\nentry_id=none", 0, "--inbox"),
        ("", 1, "--inbox"),
    ],
)
def test_trigger_5_halt_writes_an_entry_only_when_the_module_wrote_none(tmp_path, module_out, module_rc, flag):
    result = _run(tmp_path, module_out, module_rc)
    assert result.returncode == 1, result.stderr
    assert f"HALT: key=cm-release.trigger-5.squash-conflict flag={flag}" in result.stdout, result.stdout


def test_push_lag_recorded_twice_for_one_version_appends_one_event(tmp_path):
    state = tmp_path / "release-state.md"
    earlier = (
        "# Release State\n\n## Active RC\nnone\n\n## Last Released\nv1.2.3\n\n"
        "## Push Lag Event\nTimestamp: 2026-01-01T00:00:00Z\nVersion: v1.2.2\nRemote: origin\n"
        "Not On Remote:\n  - main (push failed)\nRetry: push-watchdog.sh --project demo\n"
    )
    state.write_text(earlier, encoding="utf-8")
    script = textwrap.dedent(f"""\
        set -euo pipefail
        source {str(_LIB)!r}
        pgai_emit_error_contract() {{ echo "NOTICE: $1"; }}
        PROJECT_NAME=demo ACTIVE_RC=v1.2.3 KANBAN_ROOT={str(tmp_path)!r} RELEASE_STATE={str(state)!r}
        RC_BRANCH=rc/v1.2.3 MAIN_BRANCH=main RELEASE_TAG=v1.2.3
        _CM_PUSH_MAIN_OUTCOME=FAILED _CM_PUSH_TAGS_OUTCOME=PUSHED _CM_RC_ORIGIN_DELETE_OUTCOME=deleted
        cm_release_record_push_lag origin
        cp "$RELEASE_STATE" "$RELEASE_STATE.first"
        echo SECOND
        cm_release_record_push_lag origin
    """)
    result = run_bash(tmp_path, script, timeout=60)

    assert result.returncode == 0, result.stdout + result.stderr
    first_out, second_out = result.stdout.split("SECOND\n")
    assert first_out.splitlines() == [
        "NOTICE: cm-release.trigger-6.push-lag",
        "[cm-release] Push Lag Event appended to release-state.md.",
    ], result.stdout
    first = (tmp_path / "release-state.md.first").read_text(encoding="utf-8")
    assert first.startswith(earlier), "an earlier version's event does not stop this version's"
    assert first.count("## Push Lag Event") == 2, first
    assert first.count("Version: v1.2.3") == 1, first
    assert state.read_text(encoding="utf-8") == first, "the second call appends nothing"
    assert second_out.splitlines()[0] == "NOTICE: cm-release.trigger-6.push-lag", second_out
    assert "Push Lag Event (Version: v1.2.3); not appended again." in second_out, second_out


@pytest.mark.parametrize(
    "setting_stub, promised",
    [
        ('pp_push_lag_setting() { echo true; }', True),
        ('pp_push_lag_setting() { echo unset; }', False),
        ('pp_push_lag_setting() { echo yes; }', False),
        ("", False),
    ],
    ids=["true", "absent", "other", "unreadable"],
)
def test_push_lag_notice_promises_a_retry_only_for_an_explicit_true(tmp_path, setting_stub, promised):
    script = textwrap.dedent(f"""\
        set -euo pipefail
        source {str(_LIB)!r}
        {setting_stub}
        pgai_emit_error_contract() {{ echo "MESSAGE: $2"; echo "REMEDY: $3"; }}
        PROJECT_NAME=demo ACTIVE_RC=v1.2.3 KANBAN_ROOT=/k RELEASE_STATE={str(tmp_path / "absent.md")!r}
        RC_BRANCH=rc/v1.2.3 MAIN_BRANCH=main RELEASE_TAG=v1.2.3
        _CM_PUSH_MAIN_OUTCOME=FAILED _CM_PUSH_TAGS_OUTCOME=FAILED _CM_RC_ORIGIN_DELETE_OUTCOME=deleted
        cm_release_record_push_lag origin
    """)
    result = run_bash(tmp_path, script, timeout=30)

    assert result.returncode == 0, result.stdout + result.stderr
    message = next(line for line in result.stdout.splitlines() if line.startswith("MESSAGE: "))
    assert "REMEDY: /k/scripts/cm/push-watchdog.sh --project demo" in result.stdout
    if promised:
        assert message.endswith("No HALT was written: the push-lag check pushes main and the tag once origin accepts.")
    else:
        assert "the push-lag check pushes main" not in message, message
        assert "No HALT was written: nothing retries the push automatically" in message, message
        assert message.endswith("once origin accepts, run /k/scripts/cm/push-watchdog.sh --project demo."), message
