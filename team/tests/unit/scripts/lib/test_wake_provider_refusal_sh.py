"""Tests of scripts/lib/wake_provider_refusal.sh: what an operator sees when the provider will not run a task."""

from __future__ import annotations

import pathlib
import re

import pytest

from pgai_agent_kanban.ops.context import OpsContext
from pgai_agent_kanban.overwatch import inbox
from tests.fixtures.log_stub import make_log_stub_fragment
from tests.fixtures.scrubbed_subprocess_env import build_scrubbed_env
from tests.unit.shell_harness import run_bash

PROJECT = "project-a"
TASK = "CODER-20260110-001-add-login"
MODEL = "some-model"
NOTE = "[wake] Provider refusal:"

NOT_LOGGED_IN = "Not logged in · Please run /login"
FORBIDDEN = 'API Error: 403 {"type":"error","error":{"type":"permission_error","message":"Request not allowed"}}'
UNKNOWN_MODEL = 'API Error: 404 {"type":"error","error":{"type":"not_found_error","message":"model: some-model"}}'
CODEX_UNAUTHORIZED = '{"type":"error","message":"unexpected status 401 Unauthorized: bad key"}'
OUT_OF_CREDIT = "API Error: 400 Your credit balance is too low to access the API"
USAGE_LIMIT = "API Error: You have reached your usage limit"

# The wake's own load order for the libraries the stage needs.
LIBRARIES = """
set -euo pipefail
for lib in pp_run_ops atomic_write md_field overwatch_protocol wake_agent_block_scan wake_provider_refusal; do
    source "scripts/lib/${lib}.sh"
done
"""


def _status(state: str = "WORKING") -> str:
    """A task's status.md in the middle of its retries, both counts above zero."""
    return (
        f"# Status\n\n## Task\n{TASK}\n\n## Role\nCODER\n\n## Model\n{MODEL}\n\n## State\n{state}\n\n"
        "## Summary\nHalf done.\n\n## Blockers\nnone\n\n"
        "## Transient Retry\nreason_code: transient_api_error\nretry_count: 1\nretry_limit: 5\n\n"
        "## Zero Progress\nreason_code: clean_exit_no_progress\ncount: 1\ncap: 3\n\n## Needs Human\nno\n"
    )


class Lane:
    """One project with one task whose agent just exited, and the log of the wake batch it ran in."""

    def __init__(self, root: pathlib.Path, tmp_path: pathlib.Path) -> None:
        self.root = root
        self.tmp_path = tmp_path
        self.status = root / "projects" / PROJECT / "tasks" / TASK / "status.md"
        self.status.parent.mkdir()
        self.status.write_text(_status(), encoding="utf-8")
        self.record = root / "projects" / PROJECT / "provider-refusal.state"
        self.batch_log = tmp_path / "batch.log"
        self.batch_log.touch()
        self.wake_log = tmp_path / "wake.log"
        self.env: dict[str, str] = {}

    def wake_ends(self, output: str, *, before_dispatch: str = "", provider: str = "claude") -> None:
        """A wake dispatches the task, its provider prints *output*, and the stage runs, as its caller runs it.

        *before_dispatch* is what the batch log already held when the task was dispatched.
        """
        with self.batch_log.open("a", encoding="utf-8") as log:
            log.write(before_dispatch)
        start = self.batch_log.stat().st_size
        with self.batch_log.open("a", encoding="utf-8") as log:
            log.write(output + "\n")
        self.run(
            f'dispatch_record_append "$TASK_DIR" dispatched "$BATCH_LOG" {start}\n'
            f'wake_provider_refusal_settle {TASK} "$TASK_DIR/status.md" "$BATCH_LOG" >/dev/null || true',
            provider=provider,
        )

    def run(self, script: str, provider: str = "claude") -> None:
        env = build_scrubbed_env(
            home_dir=self.tmp_path,
            extra_env={
                "KANBAN_ROOT": str(self.root),
                "PGAI_AGENT_KANBAN_ROOT_PATH": str(self.root),
                "PGAI_AGENT_KANBAN_TEMP_DIR": str(self.tmp_path / "temp"),
                "ACTIVE_PROVIDER": provider,
                "AGENT": "coder",
                "SUBAGENT": "coder",
                "_CURRENT_PROJECT": PROJECT,
                "TASK_DIR": str(self.status.parent),
                "BATCH_LOG": str(self.batch_log),
                **self.env,
            },
        )
        text = LIBRARIES + make_log_stub_fragment(self.wake_log) + script
        result = run_bash(self.tmp_path, text, base_env=env)
        assert (result.returncode, result.stderr) == (0, "")

    @property
    def warnings(self) -> list[str]:
        text = self.wake_log.read_text(encoding="utf-8")
        return [line for line in text.splitlines() if "WARNING" in line]

    @property
    def open_entries(self) -> tuple[inbox.InboxEntry, ...]:
        return inbox.list_open(OpsContext(kanban_root=self.root), PROJECT)

    @property
    def sections(self) -> dict[str, str]:
        """The task's status.md, by section."""
        parts = re.split(r"^## (.+)\n", self.status.read_text(encoding="utf-8"), flags=re.MULTILINE)
        return {name: body.strip() for name, body in zip(parts[1::2], parts[2::2], strict=True)}

    @property
    def notes(self) -> list[str]:
        """The refusal notes in the task's Summary."""
        return [line for line in self.sections["Summary"].splitlines() if NOTE in line]


@pytest.fixture
def lane(two_project_root: pathlib.Path, tmp_path: pathlib.Path) -> Lane:
    return Lane(two_project_root, tmp_path)


@pytest.mark.rule("PROV-10")
@pytest.mark.parametrize(
    ("provider", "output", "label", "remedy"),
    [
        ("claude", NOT_LOGGED_IN, "auth", ["scripts/provider-status.sh", "log in"]),
        ("codex", CODEX_UNAUTHORIZED, "auth", ["scripts/provider-status.sh", "log in"]),
        ("claude", FORBIDDEN, "forbidden", [MODEL, "[models.claude]", "PGAI_CODER_MODEL"]),
        ("claude", UNKNOWN_MODEL, "model_not_found", [MODEL, "[models.claude]", "PGAI_CODER_MODEL"]),
    ],
    ids=["login-not-accepted", "key-not-accepted", "forbidden", "unknown-model"],
)
def test_the_first_refusal_is_in_the_wake_log_the_inbox_and_the_summary(
    lane: Lane, provider: str, output: str, label: str, remedy: list[str]
) -> None:
    lane.wake_ends(output, provider=provider)

    (warning,) = lane.warnings
    (entry,) = lane.open_entries
    (note,) = lane.notes
    for seen in (warning, f"{entry.question} {entry.meanwhile} {entry.how_to_answer}", note):
        assert [part for part in (provider, label, output, *remedy) if part not in seen] == []
    assert entry.entry_id in note
    assert "Half done." in lane.sections["Summary"]


@pytest.mark.rule("PROV-16")
def test_a_key_refused_on_a_key_based_codex_setup_names_its_key_variable_not_a_login(lane: Lane) -> None:
    codex_home = lane.tmp_path / "codex-home"
    codex_home.mkdir()
    (codex_home / "config.toml").write_text(
        'model_provider = "probe"\n\n[model_providers.probe]\nname = "Probe"\nenv_key = "PROBE_KEY"\n', encoding="utf-8"
    )
    lane.env = {"CODEX_HOME": str(codex_home), "PROBE_KEY": "probe-key-value-never-shown"}

    lane.wake_ends(CODEX_UNAUTHORIZED, provider="codex")

    (warning,) = lane.warnings
    (entry,) = lane.open_entries
    (note,) = lane.notes
    for seen in (warning, f"{entry.question} {entry.meanwhile} {entry.how_to_answer}", note):
        assert [part for part in ("codex", "auth", "PROBE_KEY", "secrets", "claude-env") if part not in seen] == []
        # The task ID ends in "add-login", so the advice is matched, not the bare word.
        advice = ("log in", "codex login", "login status", "login state", "probe-key-value-never-shown")
        assert not any(words in seen for words in advice), seen


@pytest.mark.rule("PROV-10")
def test_three_refusals_leave_one_note_and_one_open_entry(lane: Lane) -> None:
    for attempt in ("first", "second", "third"):
        lane.wake_ends(f"API Error: 401 {attempt} authentication_error")

    (note,) = lane.notes
    assert "401 third" in note
    assert len(lane.open_entries) == 1


@pytest.mark.rule("PROV-10")
def test_two_tasks_refused_the_same_way_share_one_open_entry(lane: Lane) -> None:
    lane.wake_ends(NOT_LOGGED_IN)
    (first,) = lane.open_entries
    other = lane.status.parent.with_name("CODER-20260110-002-add-logout")
    other.mkdir()
    (other / "status.md").write_text(_status(), encoding="utf-8")

    lane.run(
        f'dispatch_record_append "{other}" dispatched "$BATCH_LOG" 0\n'
        f'wake_provider_refusal_settle {other.name} "{other}/status.md" "$BATCH_LOG" >/dev/null'
    )

    assert lane.open_entries == (first,)
    assert first.entry_id in (other / "status.md").read_text(encoding="utf-8")


@pytest.mark.rule("PROV-10")
def test_each_provider_and_label_has_a_note_and_an_open_entry_of_its_own(lane: Lane) -> None:
    lane.wake_ends(NOT_LOGGED_IN)
    lane.wake_ends(FORBIDDEN)
    lane.wake_ends(CODEX_UNAUTHORIZED, provider="codex")

    assert len(lane.notes) == 3
    assert len(lane.open_entries) == 3


@pytest.mark.rule("PROV-10")
def test_a_refusal_changes_nothing_in_the_task_but_its_summary(lane: Lane) -> None:
    before = lane.sections

    lane.wake_ends(NOT_LOGGED_IN)

    after = lane.sections
    assert after.pop("Summary") != before.pop("Summary")
    assert after == before


@pytest.mark.rule("PROV-10")
@pytest.mark.parametrize(
    ("before_dispatch", "output"),
    [
        ("", f"The test prints 'API Error: 401' and '{NOT_LOGGED_IN}'.\nHTTP 403 Forbidden is handled."),
        (NOT_LOGGED_IN + "\n", "The agent stopped."),
        ("", NOT_LOGGED_IN + "\n" + "a line of work\n" * 60),
        ("", USAGE_LIMIT),
        ("", f"{FORBIDDEN}\n{OUT_OF_CREDIT}"),
    ],
    ids=["agent-prose", "earlier-task-in-the-log", "before-the-tail", "usage-limit", "billing-beside-it"],
)
def test_nothing_is_raised_without_a_refusal_of_the_provider_in_this_tasks_log_tail(
    lane: Lane, before_dispatch: str, output: str
) -> None:
    before = lane.status.read_bytes()

    lane.wake_ends(output, before_dispatch=before_dispatch)

    assert lane.warnings == []
    assert lane.open_entries == ()
    assert lane.status.read_bytes() == before
    assert not lane.record.exists()


@pytest.mark.rule("PROV-10")
@pytest.mark.parametrize("ended", ["left-working", "moved-its-own-state"])
def test_an_agent_that_ran_clears_the_record_of_the_refusal(lane: Lane, ended: str) -> None:
    lane.wake_ends(UNKNOWN_MODEL)
    recorded = lane.record.read_text(encoding="utf-8").splitlines()
    assert {"provider=claude", "label=model_not_found", f"task={TASK}"} <= set(recorded)

    if ended == "left-working":
        lane.wake_ends("The agent stopped half way.")
    else:
        lane.run("wake_provider_refusal_clear")

    assert not lane.record.exists()
