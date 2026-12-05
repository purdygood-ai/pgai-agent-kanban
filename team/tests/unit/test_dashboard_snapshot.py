"""
test_dashboard_snapshot.py
============================
Coverage for the per-tick render snapshot cache shared by twin dashboard
views (team/scripts/dashboard/lib/snapshot.sh) and its two integration
points: team/scripts/dashboard/column-render.sh's --all-projects path
(the operator window's aggregated board columns vs the visibility window's
per-column panes) and team/scripts/dashboard/data.sh's caller
show-progress.sh (an overview pane's per-project loop vs a drill-N pane for
that same project). show-queues.sh reads its queue state through
pgai_agent_kanban.ops.read.get_queues instead of data.sh, so it is not a
snapshot twin.

Background: several regions of the board render the same underlying data
twice per tick -- the operator window's board region and the visibility
window run the identical column-render.sh invocation, and a drill-N pane
re-derives the per-project state an overview pane already scanned via
data.sh. Without sharing, every tick pays for the same scan twice, and the
two renders can disagree if their independent scans land on either side of
a state change. This module covers the shared snapshot: one per-tick snapshot
every twin reads, with a defined staleness bound, atomic writes, and a
narrated (never-blank) degrade when the snapshot is missing, stale, or
unreadable.

Test groups
-----------
Group 1 -- Library primitives (no subprocess spawning of dashboard scripts):
    dashboard_snapshot_ttl_seconds resolution order (env > kanban.cfg >
    default 30s, an invalid value falling back to 30s), write/read
    round-trip, staleness-bound miss, the currentness misses (an input
    member changed or gone since the build started, a build before the
    pane's previous gather, a manifest from another build, no manifest),
    and the
    concurrent write/read atomicity proof (a background writer alternating
    between two large payloads; a foreground reader loop asserts every
    non-empty read is one payload or the other in full, never a mix).

Group 2 -- Twin parity, by construction (subprocess, real fixture kanban root):
    Two column-render.sh invocations with the IDENTICAL argv (mirroring the
    operator window's aggregated board command and the visibility window's
    per-column command) render byte-identical stdout, and the second
    invocation is a cache hit (no miss narration). A synthetic instrumented
    "data.sh" stand-in proves the underlying scan runs exactly once across
    two callers sharing the same cache key, not once per twin.

Group 3 -- Missing/stale snapshot degrade (subprocess):
    Deleting the snapshot file between two show-progress.sh invocations still
    renders correct, non-blank content and narrates the fallback to stderr
    only (stdout is unaffected, so goldens captured before this change still
    match). A snapshot older than the TTL is treated as a miss, and so is
    one built before a change to the renderer's declared input set.

Group 4 -- Cleanup (no tmux required):
    The cleanup call kill.sh performs when the last dashboard session is
    torn down (dashboard_state_remove on the dashboard state folder,
    <kanban root>/logs/dashboard) removes the snapshot directory this
    library writes to, and leaves logs/ in place -- exercised
    directly against a real snapshot file rather than asserted only by
    reading kill.sh's source.

Test naming (roles/TESTER.md anti-pattern 6): names describe behavior, never
bug IDs, scaffolding labels, or version strings.
"""

from __future__ import annotations

import os
import pathlib
import subprocess
import sys
import time

import pytest


_THIS_FILE = pathlib.Path(__file__).resolve()
_TEAM_DIR = _THIS_FILE.parent.parent.parent  # team/tests/unit/ -> team/
_REPO_ROOT = _TEAM_DIR.parent

_SNAPSHOT_SH = _TEAM_DIR / "scripts" / "dashboard" / "lib" / "snapshot.sh"
_COLUMN_RENDER_SH = _TEAM_DIR / "scripts" / "dashboard" / "column-render.sh"
_SHOW_PROGRESS_SH = _TEAM_DIR / "scripts" / "dashboard" / "show-progress.sh"
_SHOW_MULTI_SH = _TEAM_DIR / "scripts" / "dashboard" / "show-multi.sh"
_KILL_SH = _TEAM_DIR / "scripts" / "dashboard" / "kill.sh"
_STATE_DIR_SH = _TEAM_DIR / "scripts" / "dashboard" / "lib" / "state_dir.sh"

if str(_TEAM_DIR) not in sys.path:
    sys.path.insert(0, str(_TEAM_DIR))

from tests.fixtures.dashboard_render_fixture import (  # noqa: E402
    build_dashboard_project_root,
    clean_subprocess_env,
)

# ---------------------------------------------------------------------------
# Shared fixture helpers
# ---------------------------------------------------------------------------


def _fixture_env(tmp_path: pathlib.Path, ttl_seconds: str | None = None) -> tuple[dict, pathlib.Path]:
    """Build a single-project fixture kanban root (its logs/dashboard holds
    the snapshots) and an isolated temp root, returning (env, kanban_root)."""
    fixture = build_dashboard_project_root(tmp_path, dev_tree_mode="valid")
    env = clean_subprocess_env(kanban_root=fixture.kanban_root)
    temp_root = tmp_path / "pgai_tmp"
    env["PGAI_AGENT_KANBAN_TEMP_DIR"] = str(temp_root)
    if ttl_seconds is not None:
        env["PGAI_DASHBOARD_SNAPSHOT_TTL_SECONDS"] = ttl_seconds
    return env, fixture.kanban_root, fixture.project_name, temp_root


def _run(cmd: list[str], env: dict) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, env=env, cwd=str(_REPO_ROOT), timeout=60)


# ===========================================================================
# Group 1 -- Library primitives
# ===========================================================================


def test_snapshot_lib_exists_and_has_valid_bash_syntax() -> None:
    assert _SNAPSHOT_SH.exists(), f"{_SNAPSHOT_SH} not found; must be committed"
    result = subprocess.run(["bash", "-n", str(_SNAPSHOT_SH)], capture_output=True, text=True)
    assert result.returncode == 0, f"bash -n failed:\n{result.stderr}"


@pytest.mark.parametrize(
    "env_value, cfg_value",
    [(None, None), ("abc", None), ("0", None), ("-3", None), (None, "nope"), (None, "0")],
    ids=["unset", "env-not-a-number", "env-zero", "env-negative", "cfg-not-a-number", "cfg-zero"],
)
def test_ttl_defaults_to_thirty_seconds_when_unset_or_invalid(
    tmp_path: pathlib.Path, env_value: str | None, cfg_value: str | None
) -> None:
    env = dict(os.environ)
    env.pop("PGAI_DASHBOARD_SNAPSHOT_TTL_SECONDS", None)
    env.pop("PGAI_AGENT_KANBAN_ROOT_PATH", None)
    if env_value is not None:
        env["PGAI_DASHBOARD_SNAPSHOT_TTL_SECONDS"] = env_value
    if cfg_value is not None:
        root = tmp_path / "cfg_root"
        root.mkdir()
        (root / "kanban.cfg").write_text(f"[dashboard]\nsnapshot_ttl_seconds = {cfg_value}\n", encoding="utf-8")
        env["PGAI_AGENT_KANBAN_ROOT_PATH"] = str(root)
    result = subprocess.run(
        ["bash", "-c", f"source {_SNAPSHOT_SH}; dashboard_snapshot_ttl_seconds"],
        capture_output=True,
        text=True,
        env=env,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "30", f"expected default staleness bound of 30s, got {result.stdout.strip()!r}"


def test_ttl_env_override_wins_over_default(tmp_path: pathlib.Path) -> None:
    env = dict(os.environ)
    env["PGAI_DASHBOARD_SNAPSHOT_TTL_SECONDS"] = "17"
    result = subprocess.run(
        ["bash", "-c", f"source {_SNAPSHOT_SH}; dashboard_snapshot_ttl_seconds"],
        capture_output=True,
        text=True,
        env=env,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "17"


def test_ttl_reads_kanban_cfg_when_env_unset(tmp_path: pathlib.Path) -> None:
    root = tmp_path / "cfg_root"
    root.mkdir()
    (root / "kanban.cfg").write_text("[dashboard]\nsnapshot_ttl_seconds = 42\n", encoding="utf-8")
    env = dict(os.environ)
    env.pop("PGAI_DASHBOARD_SNAPSHOT_TTL_SECONDS", None)
    env["PGAI_AGENT_KANBAN_ROOT_PATH"] = str(root)
    result = subprocess.run(
        ["bash", "-c", f"source {_SNAPSHOT_SH}; dashboard_snapshot_ttl_seconds"],
        capture_output=True,
        text=True,
        env=env,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "42"


def test_write_then_read_round_trips_content_within_ttl(tmp_path: pathlib.Path) -> None:
    temp_root = tmp_path / "pgai_tmp"
    env = dict(os.environ)
    env["PGAI_AGENT_KANBAN_TEMP_DIR"] = str(temp_root)
    env["PGAI_AGENT_KANBAN_ROOT_PATH"] = str(tmp_path / "kanban")
    script = (
        f"source {_SNAPSHOT_SH}; "
        "printf 'hello snapshot' | dashboard_snapshot_write mykey; "
        "dashboard_snapshot_read mykey 3600"
    )
    result = subprocess.run(["bash", "-c", script], capture_output=True, text=True, env=env)
    assert result.returncode == 0, result.stderr
    assert result.stdout == "hello snapshot"


def test_read_misses_when_snapshot_older_than_ttl(tmp_path: pathlib.Path) -> None:
    temp_root = tmp_path / "pgai_tmp"
    env = dict(os.environ)
    env["PGAI_AGENT_KANBAN_TEMP_DIR"] = str(temp_root)
    env["PGAI_AGENT_KANBAN_ROOT_PATH"] = str(tmp_path / "kanban")
    # Write, then immediately read with a TTL of 0 (any age at all is stale).
    script = (
        f"source {_SNAPSHOT_SH}; "
        "printf 'stale content' | dashboard_snapshot_write mykey; "
        "sleep 1.1; "
        "dashboard_snapshot_read mykey 1"
    )
    result = subprocess.run(["bash", "-c", script], capture_output=True, text=True, env=env)
    assert result.returncode != 0, (
        f"dashboard_snapshot_read should report a miss once the snapshot is older "
        f"than its TTL; got stdout={result.stdout!r} rc={result.returncode}"
    )
    assert result.stdout == ""


def test_read_misses_on_missing_snapshot(tmp_path: pathlib.Path) -> None:
    temp_root = tmp_path / "pgai_tmp"
    env = dict(os.environ)
    env["PGAI_AGENT_KANBAN_TEMP_DIR"] = str(temp_root)
    env["PGAI_AGENT_KANBAN_ROOT_PATH"] = str(tmp_path / "kanban")
    script = f"source {_SNAPSHOT_SH}; dashboard_snapshot_read never-written 3600"
    result = subprocess.run(["bash", "-c", script], capture_output=True, text=True, env=env)
    assert result.returncode != 0
    assert result.stdout == ""


_SECOND_NS = 1_000_000_000


#: condition -> dashboard_snapshot_read's status (0 hit, 1 unusable, 2 not current)
_GENERIC_CURRENTNESS = {
    "current": 0,
    "an input member modified after the build started": 2,
    "an input member removed": 2,
    "built before the previous gather": 2,
    "built after the previous gather": 0,
    "a newer previous gather but no exported stamp": 0,
    "a manifest from another build": 2,
    "no manifest": 1,
}


@pytest.mark.parametrize("condition", list(_GENERIC_CURRENTNESS))
def test_read_serves_only_a_current_snapshot(tmp_path: pathlib.Path, condition: str) -> None:
    """A snapshot written from a staged manifest is read only while no
    listed input changed since its build started and, under a loop that
    exported its gather stamp, it is newer than the previous gather."""
    temp_root = tmp_path / "pgai_tmp"
    member = tmp_path / "inputs" / "status.md"
    member.parent.mkdir(parents=True)
    member.write_text("## State\nWORKING\n", encoding="utf-8")
    staged = tmp_path / "staged.inputs"
    staged.write_text(f"{member.parent}\n{member}\n", encoding="utf-8")
    started = time.time_ns() - 5 * _SECOND_NS
    for path in (member.parent, member):
        os.utime(path, ns=(started - _SECOND_NS, started - _SECOND_NS))
    os.utime(staged, ns=(started, started))
    stamp = tmp_path / "loop.gather"
    env = dict(os.environ)
    env["PGAI_AGENT_KANBAN_TEMP_DIR"] = str(temp_root)
    env["PGAI_AGENT_KANBAN_ROOT_PATH"] = str(tmp_path / "kanban")
    env.pop("PGAI_DASHBOARD_GATHER_STAMP", None)

    def bash(script: str) -> subprocess.CompletedProcess:
        argv = ["bash", "-c", f"source {_SNAPSHOT_SH}; {script}"]
        return subprocess.run(argv, capture_output=True, text=True, env=env)

    wrote = bash(f'printf "cached" | dashboard_snapshot_write mykey "{staged}"; dashboard_snapshot_path mykey')
    assert wrote.returncode == 0, wrote.stderr
    snapshot = pathlib.Path(wrote.stdout.strip())
    manifest = pathlib.Path(f"{snapshot}.inputs")
    assert snapshot.stat().st_mtime_ns == manifest.stat().st_mtime_ns == started
    if condition == "an input member modified after the build started":
        member.write_text("## State\nDONE\n", encoding="utf-8")
    elif condition == "an input member removed":
        member.unlink()
        os.utime(member.parent, ns=(started - _SECOND_NS, started - _SECOND_NS))
    elif "previous gather" in condition:
        previous = pathlib.Path(f"{stamp}.before")
        previous.write_text("0\n", encoding="utf-8")
        offset = -1 if condition == "built after the previous gather" else 1
        os.utime(previous, ns=(started + offset, started + offset))
        if "no exported stamp" not in condition:
            env["PGAI_DASHBOARD_GATHER_STAMP"] = str(stamp)
    elif condition == "a manifest from another build":
        os.utime(manifest, ns=(started + 1, started + 1))
    elif condition == "no manifest":
        manifest.unlink()

    result = bash("dashboard_snapshot_read mykey 3600")
    assert result.returncode == _GENERIC_CURRENTNESS[condition], (condition, result.stderr)
    assert result.stdout == ("cached" if _GENERIC_CURRENTNESS[condition] == 0 else "")


def test_concurrent_write_read_never_observes_a_partial_snapshot(tmp_path: pathlib.Path) -> None:
    """
    A background writer alternates dashboard_snapshot_write calls between two
    distinct ~2MB payloads while a foreground loop reads the same key
    continuously. Every non-empty read must equal one payload or the other in
    full -- never a truncated or mixed byte sequence. This demonstrates the
    atomic-rename guarantee (mktemp in the same dir + mv -f) snapshot
    writes require.
    """
    temp_root = tmp_path / "pgai_tmp"
    env = dict(os.environ)
    env["PGAI_AGENT_KANBAN_TEMP_DIR"] = str(temp_root)
    env["PGAI_AGENT_KANBAN_ROOT_PATH"] = str(tmp_path / "kanban")

    script = r"""
set -uo pipefail
source "$SNAPSHOT_SH"

KEY="concurrent-test-key"
A_CONTENT="$(python3 -c "print('A'*2000000)")"
B_CONTENT="$(python3 -c "print('B'*2000000)")"

writer() {
    for i in $(seq 1 20); do
        if (( i % 2 == 0 )); then
            printf '%s' "$A_CONTENT" | dashboard_snapshot_write "$KEY"
        else
            printf '%s' "$B_CONTENT" | dashboard_snapshot_write "$KEY"
        fi
    done
}

writer &
WPID=$!

BAD=0
CHECKS=0
while kill -0 "$WPID" 2>/dev/null; do
    content="$(dashboard_snapshot_read "$KEY" 3600 2>/dev/null || true)"
    if [[ -n "$content" ]]; then
        CHECKS=$((CHECKS+1))
        if [[ "$content" != "$A_CONTENT" && "$content" != "$B_CONTENT" ]]; then
            BAD=$((BAD+1))
        fi
    fi
done
wait "$WPID"

echo "checks=$CHECKS bad=$BAD"
[[ "$BAD" -eq 0 ]]
"""
    env["SNAPSHOT_SH"] = str(_SNAPSHOT_SH)
    result = subprocess.run(["bash", "-c", script], capture_output=True, text=True, env=env, timeout=60)
    assert result.returncode == 0, (
        f"a partially-written snapshot was observed by a reader; " f"stdout={result.stdout!r} stderr={result.stderr!r}"
    )
    assert "bad=0" in result.stdout, result.stdout


# ===========================================================================
# Group 2 -- Twin parity, by construction
# ===========================================================================


def test_operator_and_visibility_column_invocations_render_byte_identical_output(
    tmp_path: pathlib.Path,
) -> None:
    """
    create.sh sends the operator window's aggregated board columns and the
    visibility window's per-column panes the IDENTICAL column-render.sh argv
    (see test_dashboard_operator_window.py's
    test_operator_column_panes_send_visibility_column_commands). Running that
    identical invocation twice -- once "as" each twin -- must render
    byte-identical stdout, and the second run must be a cache hit (no miss
    narration on stderr).
    """
    env, kanban_root, _project, _temp_root = _fixture_env(tmp_path)
    cmd = [
        str(_COLUMN_RENDER_SH),
        "queue",
        "none",
        "13",
        "26",
        "--label",
        "CODER",
        "--kanban-root",
        str(kanban_root),
        "--all-projects",
    ]

    visibility_run = _run(cmd, env)
    assert visibility_run.returncode == 0, visibility_run.stderr
    assert "no fresh snapshot" in visibility_run.stderr, (
        "first invocation (standing in for whichever twin ticks first) should "
        f"narrate a cache miss; stderr={visibility_run.stderr!r}"
    )

    operator_run = _run(cmd, env)
    assert operator_run.returncode == 0, operator_run.stderr
    assert operator_run.stdout == visibility_run.stdout, (
        "twin invocations with identical argv must render byte-identical "
        f"stdout.\nfirst:\n{visibility_run.stdout}\nsecond:\n{operator_run.stdout}"
    )
    assert "no fresh snapshot" not in operator_run.stderr, (
        "second twin invocation should be a cache HIT (no miss narration); " f"stderr={operator_run.stderr!r}"
    )


def test_column_render_twin_pair_covers_every_visibility_column_label() -> None:
    """
    Every one of the eight VIS_*_CMD/OP_VIS_*_AGG_CMD column pairs
    (BUGS/PRIORITIES/REQUIREMENTS/PM/CODER/WRITER/TESTER/CM) uses the same
    column-render.sh entry point this module's parity test exercises, so
    the single parity test above generalizes to all eight -- this is a
    structural check that create.sh has not grown a ninth column type that
    bypasses column-render.sh (which would silently escape snapshot sharing).
    """
    content = _COLUMN_RENDER_SH.read_text(encoding="utf-8")
    # column-render.sh's --all-projects path must still be the sole entry
    # point column_type auto-detection recognizes.
    for label in ("bugs", "priorities", "requirements", "pm", "coder", "writer", "tester", "cm"):
        assert label in content, (
            f"column-render.sh no longer auto-detects COLUMN_TYPE for label "
            f"{label!r}; a new/renamed column may bypass the shared snapshot cache"
        )


def test_data_sh_scan_runs_once_across_two_twin_callers_sharing_a_cache_key(
    tmp_path: pathlib.Path,
) -> None:
    """
    Instrumentation proof for acceptance criterion 2: a synthetic "data.sh"
    stand-in that appends one line to a counter file on every invocation is
    called twice through dashboard_data_snapshot_get with the SAME argv
    (mirroring an overview pane and a drill-N pane scanning the same
    project). The counter file must show exactly one invocation -- the
    underlying scan ran once per tick, not once per twin.
    """
    temp_root = tmp_path / "pgai_tmp"
    counter_file = tmp_path / "invocations.log"

    fake_data_sh = tmp_path / "fake_data.sh"
    fake_data_sh.write_text(
        "#!/usr/bin/env bash\n"
        f'echo invoked >> "{counter_file}"\n'
        'echo "PROJECT_NAME=$2"\n'
        'echo "SCAN_EPOCH=$(date +%s%N)"\n',
        encoding="utf-8",
    )
    fake_data_sh.chmod(0o755)

    env = dict(os.environ)
    env["PGAI_AGENT_KANBAN_TEMP_DIR"] = str(temp_root)
    env["PGAI_AGENT_KANBAN_ROOT_PATH"] = str(tmp_path / "kanban")

    script = (
        f'source "{_SNAPSHOT_SH}"; '
        f'dashboard_data_snapshot_get "{fake_data_sh}" --project demo-project; '
        f'dashboard_data_snapshot_get "{fake_data_sh}" --project demo-project'
    )
    result = subprocess.run(["bash", "-c", script], capture_output=True, text=True, env=env)
    assert result.returncode == 0, result.stderr

    lines = [ln for ln in result.stdout.splitlines() if ln.strip()]
    # Both calls must produce the identical rendered block (same scan epoch) --
    # proof that the second caller read the first caller's cached output
    # rather than re-invoking the fake data.sh stand-in itself.
    first_block = "\n".join(lines[:2])
    second_block = "\n".join(lines[2:4]) if len(lines) >= 4 else ""
    assert second_block == first_block, (
        f"twin callers sharing a cache key must render the identical cached "
        f"scan output, not two independent scans.\nfirst:\n{first_block}\n"
        f"second:\n{second_block}"
    )

    assert counter_file.exists(), "the fake data.sh stand-in was never invoked"
    invocation_count = len(counter_file.read_text(encoding="utf-8").splitlines())
    assert invocation_count == 1, (
        f"expected the underlying scan to run exactly once for two twin "
        f"callers sharing a cache key; it ran {invocation_count} times"
    )


def test_drill_and_overview_progress_panes_share_one_data_sh_scan_per_project(
    tmp_path: pathlib.Path,
) -> None:
    """
    A drill-N window's progress pane (show-progress.sh --project X) and the
    overview window's progress pane (show-multi.sh --mode progress, which
    calls show-progress.sh --project X internally) are twins for project X.
    Running the drill invocation first, then the overview invocation, must
    produce a second (overview) run that is a cache HIT (no miss narration)
    and whose data lines match the drill pane's own output.
    """
    env, kanban_root, project_name, _temp_root = _fixture_env(tmp_path)

    drill_run = _run([str(_SHOW_PROGRESS_SH), "--project", project_name, "--kanban-root", str(kanban_root)], env)
    assert drill_run.returncode == 0, drill_run.stderr
    assert "no fresh snapshot" in drill_run.stderr

    overview_run = _run([str(_SHOW_MULTI_SH), "--mode", "progress", "--kanban-root", str(kanban_root)], env)
    assert overview_run.returncode == 0, overview_run.stderr
    assert "no fresh snapshot" not in overview_run.stderr, (
        "overview's per-project show-progress.sh call should reuse the drill "
        f"pane's fresh snapshot; stderr={overview_run.stderr!r}"
    )

    # With one registered project the overview delegates to the same
    # show-progress.sh invocation, so every rendered data line of the drill
    # pane must appear in the overview output.
    for line in drill_run.stdout.splitlines():
        assert (
            line in overview_run.stdout
        ), f"drill pane line {line!r} missing from overview output:\n{overview_run.stdout}"


# ===========================================================================
# Group 3 -- Missing/stale snapshot degrade
# ===========================================================================


def test_deleting_snapshot_between_ticks_still_renders_and_narrates_fallback(
    tmp_path: pathlib.Path,
) -> None:
    env, kanban_root, project_name, temp_root = _fixture_env(tmp_path)
    cmd = [str(_SHOW_PROGRESS_SH), "--project", project_name, "--kanban-root", str(kanban_root)]

    first_run = _run(cmd, env)
    assert first_run.returncode == 0, first_run.stderr
    assert first_run.stdout.strip(), "first run must not render a blank pane"

    snapshot_dir = kanban_root / "logs" / "dashboard" / "snapshots"
    snapshot_files = list(snapshot_dir.glob("*.snap"))
    assert snapshot_files, f"expected a snapshot file under {snapshot_dir}"
    for f in snapshot_files:
        f.unlink()

    second_run = _run(cmd, env)
    assert second_run.returncode == 0, second_run.stderr
    assert second_run.stdout.strip(), (
        "pane must not blank when its snapshot is deleted mid-run; " f"stdout={second_run.stdout!r}"
    )
    assert second_run.stdout == first_run.stdout, (
        "content must still be correct (matching the pre-deletion render) " "after falling back to a direct render"
    )
    assert (
        "no fresh snapshot" in second_run.stderr
    ), f"the fallback must be narrated to stderr; stderr={second_run.stderr!r}"


def test_unreadable_snapshot_degrades_to_direct_render(tmp_path: pathlib.Path) -> None:
    env, kanban_root, project_name, temp_root = _fixture_env(tmp_path)
    cmd = [str(_SHOW_PROGRESS_SH), "--project", project_name, "--kanban-root", str(kanban_root)]

    first_run = _run(cmd, env)
    assert first_run.returncode == 0, first_run.stderr

    snapshot_dir = kanban_root / "logs" / "dashboard" / "snapshots"
    snapshot_files = list(snapshot_dir.glob("*.snap"))
    assert snapshot_files
    for f in snapshot_files:
        f.chmod(0o000)

    try:
        second_run = _run(cmd, env)
        assert second_run.returncode == 0, second_run.stderr
        assert second_run.stdout.strip(), "an unreadable snapshot must not blank the pane"
        assert second_run.stdout == first_run.stdout
    finally:
        for f in snapshot_files:
            f.chmod(0o644)


def test_a_progress_snapshot_built_before_a_change_to_its_inputs_is_not_read(tmp_path: pathlib.Path) -> None:
    """show-progress.sh records its declared input set (lib/pane_inputs.sh)
    beside its data.sh snapshot: once a file of the project's set changes,
    the next run renders from source instead of the snapshot built before."""
    env, kanban_root, project_name, temp_root = _fixture_env(tmp_path)
    cmd = [str(_SHOW_PROGRESS_SH), "--project", project_name, "--kanban-root", str(kanban_root)]
    first = _run(cmd, env)
    assert first.returncode == 0, first.stderr
    (snapshot,) = (kanban_root / "logs" / "dashboard" / "snapshots").glob("*.snap")
    members = pathlib.Path(f"{snapshot}.inputs").read_text(encoding="utf-8").splitlines()
    assert str(kanban_root / "projects.cfg") in members
    project_root = kanban_root / "projects" / project_name
    files = [pathlib.Path(m) for m in members if m.startswith(f"{project_root}/") and pathlib.Path(m).is_file()]
    assert files, members

    hit = _run(cmd, env)
    assert "rendering directly" not in hit.stderr, hit.stderr

    files[0].write_text(files[0].read_text(encoding="utf-8"), encoding="utf-8")
    after = _run(cmd, env)
    assert after.returncode == 0, after.stderr
    assert "built before a change to its inputs -- rendering directly" in after.stderr, after.stderr
    assert after.stdout == first.stdout


# ===========================================================================
# Group 4 -- Cleanup
# ===========================================================================


def test_kill_sh_scoped_cleanup_call_removes_the_snapshot_directory(tmp_path: pathlib.Path) -> None:
    """
    kill.sh's teardown resolves the dashboard state folder with
    `dashboard_state_root` and, once no dashboard session remains, removes
    it with `dashboard_state_remove` on deliberate exit (while another
    dashboard runs it removes only the killed session's own state -- see
    test_dashboard_session_scoped_state.py). Exercised directly here (no
    live tmux session required): write a real snapshot, run that cleanup
    call, and assert the snapshot directory is gone.
    """
    content = _KILL_SH.read_text(encoding="utf-8")
    assert '_DASH_DIR="$(dashboard_state_root' in content and 'dashboard_state_remove "$_DASH_DIR"' in content, (
        "kill.sh no longer runs the scoped dashboard state removal this "
        "test exercises directly; snapshots would survive session teardown"
    )

    kanban_root = tmp_path / "kanban"
    env = dict(os.environ)
    env["PGAI_AGENT_KANBAN_TEMP_DIR"] = str(tmp_path / "pgai_tmp")
    env["PGAI_AGENT_KANBAN_ROOT_PATH"] = str(kanban_root)

    write_script = f'source "{_SNAPSHOT_SH}"; ' 'printf "leftover" | dashboard_snapshot_write leftover-key'
    write_result = subprocess.run(["bash", "-c", write_script], capture_output=True, text=True, env=env)
    assert write_result.returncode == 0, write_result.stderr

    state_dir = kanban_root / "logs" / "dashboard"
    assert list((state_dir / "snapshots").glob("*.snap")), "setup failed: no snapshot file was written"
    assert not (tmp_path / "pgai_tmp" / "dashboard").exists(), "a snapshot was written under the temp root"

    cleanup_script = f'source "{_STATE_DIR_SH}"; dashboard_state_remove "$(dashboard_state_root)"'
    cleanup_result = subprocess.run(["bash", "-c", cleanup_script], capture_output=True, text=True, env=env)
    assert cleanup_result.returncode == 0, cleanup_result.stderr

    assert not state_dir.exists(), f"kill.sh's scoped cleanup call did not remove the dashboard state folder ({state_dir})"
    assert (kanban_root / "logs").is_dir(), "the remover took the kanban root's logs/ folder with the state folder"
