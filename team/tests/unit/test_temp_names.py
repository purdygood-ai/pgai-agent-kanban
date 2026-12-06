"""
test_temp_names.py
==================
The temp name list (team/pgai_agent_kanban/lib/temp_names.py):

  1. Every pattern on the purge list the name list replaced (the allowlist
     temp_purge.sh carried, frozen below) is in the table, and so are the
     names that list did not hold: verify-pane-widths, verify-pane-widths.*,
     unwind-rc-*-backup-* and detached.
  2. Every entry has a pattern, a creator (a file that exists, or
     "declared"), one of the four classes and a whole-day age rule; the
     default is one day and unwind-rc-*-backup-* has fourteen. Every
     accepted variable-name site names a file in the tree holding its
     statement, and states a reason.
  3. worktrees, wakeup, token_capture, detached and test-runs are the
     containers, test-runs made by the unit runner's scratch-root helper
     with the default age rule;
     dashboard (the dashboard state's old folder) is purge with the default
     age rule; the names the wake, the gated runners and the
     provider adapters make are listed with their class.
  4. Provider session folders, agent sandboxes and any other name no entry
     matches are reported as unlisted.
  5. Exact and glob matching give the answers the replaced allowlist's bash
     matcher gave (an exact match, else [[ name == pattern ]] for a glob),
     name for name, run in real bash.
  6. pollution is a purge name kept while its operator-inbox notice is
     open: a file the wake's sweep quarantines (tests/fixtures/
     dev_tree_sandbox.py) is still under pollution/ after a real
     cleanup.sh --temp-only run with its dates a year back, and the next
     run after the entry is closed removes the folder.
"""

from __future__ import annotations

import pathlib
import subprocess
import time

import pytest

from pgai_agent_kanban.lib import temp_names
from pgai_agent_kanban.lib.temp_names import (
    CLASSES,
    CONTAINER,
    DECLARED,
    DEFAULT_AGE_DAYS,
    KEEP,
    PURGE,
    SELF,
    TEMP_NAMES,
    UNLISTED,
    VARIABLE_NAME_SITES,
    TempName,
    lookup,
    name_class,
    pattern_matches,
)
from pgai_agent_kanban.ops.context import OpsContext
from pgai_agent_kanban.overwatch import inbox
from tests.fixtures import dev_tree_sandbox as dts
from tests.unit.shell_harness import run_bash

_TEAM_DIR = pathlib.Path(__file__).resolve().parents[2]

# The purge list temp_purge.sh carried before the name list replaced it.
_PURGE_LIST_TODAY = (
    "cm-release-hook.*",
    "crontab_seam",
    "crontab_seam.*",
    "dashboard",
    "disc_*",
    "e2e",
    "e2e.*",
    "e2e-artifacts",
    "export-project",
    "collect_traces*",
    "listener_presuite_snapshot.*",
    "pgai_tmp.*",
    "pollution",
    "pytest",
    "reset-archive",
    "scratch",
    "sentinel_presuite_snapshot.*",
    "tests",
    "test_tmp",
    "tmp.*",
    "tmp_cleanliness_snapshot.*",
    "token_capture",
    "wakeup",
    "worktrees",
)

# Names the replaced allowlist accepted: every exact entry, and
# names each glob entry matches, at its edges (empty suffix, dots, dashes).
_ACCEPTED_TODAY = (
    *(pattern for pattern in _PURGE_LIST_TODAY if "*" not in pattern),
    "cm-release-hook.a1B2c3",
    "crontab_seam.Xy12Zq",
    "crontab_seam.",
    "disc_rejected.k3J9aa",
    "disc_",
    "e2e.Q1w2E3",
    "collect_traces",
    "collect_traces.Ab12Cd",
    "listener_presuite_snapshot.Zz9Yy8",
    "pgai_tmp.Aa11Bb",
    "sentinel_presuite_snapshot.r4T5y6",
    "tmp.pgai-agent-kanban",
    "tmp.proj-a",
    "tmp.",
    "tmp_cleanliness_snapshot.u7I8o9",
)

# Names the replaced allowlist rejected that stay unlisted:
# provider session folders, agent-made folders, near misses of listed
# names, and a name differing only in letter case.
_REJECTED_TODAY = (
    "claude-1000",
    "claude-abc123",
    "codex-Xy12Zq",
    "codex-session-7",
    "gemini-a1b2",
    "gemini-cli-tmp",
    "sandbox-Ab12Cd",
    "tester1-verify",
    "tester-run-2",
    "operator-notes.txt",
    "Dashboard",
    "dashboard2",
    "worktrees.old",
    "e2e-other",
    "tmp",
    "xtmp.foo",
    "pgai_tmp",
    "crontab_seamx",
    "disc",
    "collect_trace",
    "pgai_kanban_tmp",
)

_PROVIDER_SESSION_NAMES = tuple(n for n in _REJECTED_TODAY if n.startswith(("claude-", "codex-", "gemini-")))


def _entry(pattern: str) -> TempName:
    found = [entry for entry in TEMP_NAMES if entry.pattern == pattern]
    assert len(found) == 1, f"expected one entry with pattern {pattern!r}, found {len(found)}"
    return found[0]


# The replaced allowlist's matcher, as temp_purge.sh ran it: an exact match,
# else a [[ name == pattern ]] glob match for a pattern holding * ? or [.
_BASH_MATCHER = """
allowed() {
    local name="$1" pattern
    for pattern in "${PATTERNS[@]}"; do
        [[ "$name" == "$pattern" ]] && return 0
        if [[ "$pattern" == *[\\*\\?\\[]* ]]; then
            # shellcheck disable=SC2254
            [[ "$name" == $pattern ]] && return 0
        fi
    done
    return 1
}
"""


def _bash_answers(tmp_path: pathlib.Path, names: tuple[str, ...]) -> dict[str, bool]:
    """The replaced allowlist's answer for each of *names*, from its matcher run in real bash."""
    patterns = " ".join("'" + pattern + "'" for pattern in _PURGE_LIST_TODAY)
    script = (
        f"PATTERNS=({patterns})\n" + _BASH_MATCHER + 'for name in "$@"; do\n'
        '  if allowed "$name"; then printf "yes\\t%s\\n" "$name"; '
        'else printf "no\\t%s\\n" "$name"; fi\n'
        "done\n"
    )
    script_file = tmp_path / "answers.sh"
    script_file.write_text(script, encoding="utf-8")
    quoted = " ".join("'" + name.replace("'", "'\\''") + "'" for name in names)
    result = run_bash(tmp_path, f"bash {script_file} {quoted}")
    assert result.returncode == 0, result.stderr
    answers = {}
    for line in result.stdout.splitlines():
        verdict, _, name = line.partition("\t")
        answers[name] = verdict == "yes"
    return answers


def test_every_pattern_on_todays_purge_list_is_in_the_table() -> None:
    patterns = {entry.pattern for entry in TEMP_NAMES}
    assert [p for p in _PURGE_LIST_TODAY if p not in patterns] == []


def test_the_purge_keeps_no_name_list_of_its_own(tmp_path) -> None:
    result = run_bash(
        tmp_path,
        "source scripts/lib/temp_purge.sh; "
        "declare -p _TEMP_PURGE_ALLOWLIST >/dev/null 2>&1 && echo allowlist; "
        "declare -F temp_purge_basename_allowed >/dev/null && echo matcher; true",
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.split() == []


@pytest.mark.parametrize(
    ("pattern", "temp_class", "age_days"),
    [
        ("verify-pane-widths", PURGE, 1),
        ("verify-pane-widths.*", PURGE, 1),
        ("unwind-rc-*-backup-*", PURGE, 14),
        ("detached", CONTAINER, 1),
    ],
)
def test_names_the_purge_did_not_list_are_in_the_table(pattern: str, temp_class: str, age_days: int) -> None:
    entry = _entry(pattern)
    assert (entry.temp_class, entry.age_days) == (temp_class, age_days)


def test_unwind_backups_match_the_name_unwind_rc_makes() -> None:
    entry = lookup("unwind-rc-v3.21.0-backup-20261118T120000")
    assert entry is not None and entry.pattern == "unwind-rc-*-backup-*"
    assert entry.max_age.days == 14


def test_every_entry_has_a_pattern_creator_class_and_age_rule() -> None:
    problems = []
    for entry in TEMP_NAMES:
        if not entry.pattern.strip():
            problems.append(f"{entry}: blank pattern")
        if entry.temp_class not in CLASSES:
            problems.append(f"{entry.pattern}: class {entry.temp_class!r} is not one of {CLASSES}")
        if not isinstance(entry.age_days, int) or entry.age_days < 1:
            problems.append(f"{entry.pattern}: age rule {entry.age_days!r} is not a whole number of days")
        if not entry.creator.strip():
            problems.append(f"{entry.pattern}: blank creator")
        elif entry.declared and not entry.note:
            problems.append(f"{entry.pattern}: a declared creator says where the name came from in its note")
    assert problems == []


def test_every_named_creator_is_a_file_in_the_tree() -> None:
    missing = [
        f"{entry.pattern}: {entry.creator}"
        for entry in TEMP_NAMES
        if not entry.declared and not (_TEAM_DIR / entry.creator.removeprefix("team/")).is_file()
    ]
    assert missing == []


def test_every_accepted_variable_name_site_is_in_its_file_and_states_a_reason() -> None:
    problems = []
    for site in VARIABLE_NAME_SITES:
        path = _TEAM_DIR / site.file.removeprefix("team/")
        if not path.is_file():
            problems.append(f"{site.file}: not a file in the tree")
        elif " ".join(site.statement.split()) not in " ".join(path.read_text(encoding="utf-8").split()):
            problems.append(f"{site.file}: holds no statement {site.statement!r}")
        if not site.reason.strip():
            problems.append(f"{site.file}: {site.statement!r} states no reason")
    assert VARIABLE_NAME_SITES and problems == []


def test_patterns_are_unique() -> None:
    patterns = [entry.pattern for entry in TEMP_NAMES]
    assert sorted(p for p in set(patterns) if patterns.count(p) > 1) == []


def test_the_default_age_rule_is_one_day_and_only_unwind_backups_differ() -> None:
    assert DEFAULT_AGE_DAYS == 1
    assert {entry.pattern for entry in TEMP_NAMES if entry.age_days != DEFAULT_AGE_DAYS} == {"unwind-rc-*-backup-*"}


def test_the_containers_are_worktrees_wakeup_token_capture_detached_and_test_runs() -> None:
    containers = {entry.pattern for entry in TEMP_NAMES if entry.temp_class == CONTAINER}
    assert containers == {"worktrees", "wakeup", "token_capture", "detached", "test-runs"}


def test_test_runs_is_a_container_the_scratch_root_helper_makes_with_the_default_age_rule() -> None:
    entry = lookup("test-runs")
    assert entry is not None and entry.pattern == "test-runs"
    expected = (CONTAINER, DEFAULT_AGE_DAYS, "team/scripts/lib/gated_runner_lint.sh")
    assert (entry.temp_class, entry.age_days, entry.creator) == expected
    assert "pgai-test-run.*" in entry.note


def test_dashboard_is_purge_with_the_default_age_rule() -> None:
    entry = lookup("dashboard")
    assert entry is not None
    assert (entry.temp_class, entry.age_days) == (PURGE, DEFAULT_AGE_DAYS)


@pytest.mark.parametrize(
    ("name", "temp_class"),
    [
        ("wake-idle-holds-coder-pgai-agent-kanban.123", SELF),
        ("pgai_call_ids.a1B2c3", SELF),
        ("done_linger_stamp.a1B2c3", SELF),
        ("green-ledger", PURGE),
        ("provider_claude", KEEP),
        ("provider_codex", KEEP),
    ],
)
def test_names_the_wake_runners_and_providers_make_are_listed(name: str, temp_class: str) -> None:
    assert name_class(name) == temp_class


def test_the_change_querys_git_index_copy_is_removed_by_the_module_that_makes_it() -> None:
    entry = lookup("git-index-a1B2c3")
    assert entry is not None and entry.pattern == "git-index-*"
    assert (entry.creator, entry.temp_class) == ("team/pgai_agent_kanban/codegraph/changes.py", SELF)


def test_the_pseudocron_merge_scratch_file_is_removed_by_the_installer_that_makes_it() -> None:
    entry = lookup("install-pseudocron-merge.AbC123")
    assert entry is not None and entry.pattern == "install-pseudocron-merge.*"
    assert (entry.creator, entry.temp_class) == ("team/scripts/install-pseudocron.sh", SELF)


@pytest.mark.parametrize("name", _PROVIDER_SESSION_NAMES)
def test_no_provider_session_name_matches_any_entry(name: str) -> None:
    assert [entry.pattern for entry in TEMP_NAMES if pattern_matches(entry.pattern, name)] == []
    assert lookup(name) is None


@pytest.mark.parametrize("pattern", temp_names.PROVIDER_SESSION_PATTERNS)
def test_no_entry_is_a_provider_session_pattern(pattern: str) -> None:
    prefix = pattern.rstrip("*")
    assert [entry.pattern for entry in TEMP_NAMES if entry.pattern.startswith(prefix)] == []


@pytest.mark.parametrize("name", _REJECTED_TODAY)
def test_a_name_no_entry_matches_is_unlisted(name: str) -> None:
    assert lookup(name) is None
    assert name_class(name) == UNLISTED


def test_exact_and_glob_matching_give_todays_answers(tmp_path) -> None:
    corpus = _ACCEPTED_TODAY + _REJECTED_TODAY
    bash = _bash_answers(tmp_path, corpus)
    todays_entries = tuple(entry for entry in TEMP_NAMES if entry.pattern in _PURGE_LIST_TODAY)

    assert set(bash) == set(corpus)
    assert [name for name in _ACCEPTED_TODAY if not bash[name]] == []
    assert [name for name in _REJECTED_TODAY if bash[name]] == []
    differ = [name for name in corpus if (lookup(name, todays_entries) is not None) != bash[name]]
    assert differ == []


@pytest.mark.parametrize("name", _ACCEPTED_TODAY)
def test_a_name_accepted_today_is_answered_by_an_entry_from_todays_list(name: str) -> None:
    entry = lookup(name)
    assert entry is not None and entry.pattern in _PURGE_LIST_TODAY


@pytest.mark.parametrize(
    ("name", "pattern"),
    [
        ("crontab_seam", "crontab_seam"),
        ("pre-merge-integration.exit", "pre-merge-integration.exit"),
        ("pre-merge-guard-x1y2", "pre-merge-guard-*"),
        ("pre-merge-a1b2", "pre-merge-*"),
        ("verify-pane-widths", "verify-pane-widths"),
        ("verify-pane-widths.Ab12Cd", "verify-pane-widths.*"),
    ],
)
def test_an_exact_pattern_answers_before_a_glob_that_also_matches(name: str, pattern: str) -> None:
    entry = lookup(name)
    assert entry is not None and entry.pattern == pattern


@pytest.mark.parametrize(
    ("pattern", "name", "expected"),
    [
        ("dashboard", "dashboard", True),
        ("dashboard", "dashboard.x", False),
        ("tmp.*", "tmp.", True),
        ("tmp.*", "tmp", False),
        ("disc_*", "disc_a.b-c", True),
        ("e2e?", "e2e1", True),
        ("e2e?", "e2e", False),
        ("snap[ab]", "snapb", True),
        ("snap[ab]", "snapc", False),
        ("snap[!ab]", "snapc", True),
        ("dash.board", "dashXboard", False),
    ],
)
def test_pattern_matches_is_exact_or_shell_glob(pattern: str, name: str, expected: bool) -> None:
    assert pattern_matches(pattern, name) is expected


def test_a_custom_table_is_looked_up_in_place_of_the_list() -> None:
    table = (TempName("only-*", DECLARED, PURGE, note="a test entry"),)
    assert lookup("only-this", table) is table[0]
    assert name_class("dashboard", table) == UNLISTED


# ---------------------------------------------------------------------------
# 6. pollution is kept while its operator-inbox notice is open
# ---------------------------------------------------------------------------


def _cleanup_temp_only(tmp_path: pathlib.Path, sb: dts.DevTreeSandbox):
    (sb.root / "logs" / "agents").mkdir(parents=True, exist_ok=True)
    env = {
        "PGAI_AGENT_KANBAN_ROOT_PATH": str(sb.root),
        "KANBAN_ROOT": str(sb.root),
        "PGAI_AGENT_KANBAN_TEMP_DIR": str(sb.temp),
        "PGAI_TASKS_DIR": "",
        "PGAI_PROJECT_ROOT": "",
        "PGAI_PROJECT_NAME": "",
        "HOME": str(sb.root / "home"),
        "STOP_FILE": "",
        "PGAI_CLEANUP_SCRATCH_MAX_DAYS": "",
    }
    return run_bash(tmp_path, "bash scripts/cleanup/cleanup.sh --temp-only", extra_env=env, timeout=90)


def _set_back_a_year(path: pathlib.Path) -> None:
    stamp = f"@{int(time.time() - 366 * 86400)}"
    subprocess.run(["find", str(path), "-exec", "touch", "-h", "-d", stamp, "{}", "+"], check=True, timeout=30)


def test_a_quarantined_file_outlives_a_year_old_purge_while_its_inbox_entry_is_open(tmp_path: pathlib.Path) -> None:
    assert lookup("pollution").temp_class == PURGE
    sb = dts.make(tmp_path)
    dispatched = dts.dispatch(sb, during=f"echo stray > '{sb.repo}/stray.txt'")
    quarantined = sb.pollution / dts.TASK_ID / "stray.txt"
    assert quarantined.is_file(), f"{dispatched.stdout}\n{dispatched.stderr}\n{dts.wake_log(sb)}"
    (entry,) = inbox.list_open(OpsContext(kanban_root=sb.root), dts.PROJECT)
    _set_back_a_year(sb.pollution)

    kept = _cleanup_temp_only(tmp_path, sb)

    assert kept.returncode == 0, kept.stdout + kept.stderr
    assert quarantined.is_file(), "the purge removed a quarantined file while its inbox entry was open\n" + kept.stdout
    assert f"operator-inbox entry {entry.entry_id} of project {dts.PROJECT} is open" in kept.stdout, kept.stdout

    inbox.close_entry(OpsContext(kanban_root=sb.root), dts.PROJECT, entry.entry_id)
    removed = _cleanup_temp_only(tmp_path, sb)

    assert removed.returncode == 0, removed.stdout + removed.stderr
    assert not sb.pollution.exists(), "once the entry is closed the folder follows its age rule\n" + removed.stdout
