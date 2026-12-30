"""Tests of team/pgai_agent_kanban/overwatch/block_triage.py: the requeue of a blocked task."""

from __future__ import annotations

import datetime
import json
import pathlib

import pytest

from pgai_agent_kanban.overwatch.block_record import read_block_record, write_block_record
from pgai_agent_kanban.overwatch.block_triage import (
    ACTION_HANDLERS,
    ApplyResult,
    HandlerRefused,
    TriageContext,
    apply_task,
)
from pgai_agent_kanban.task_status import read_section, write_task_status

_TASK = "CODER-20260115-002-step"
_SPENT_RETRIES = "reason_code: transient_api_error\nretry_count: 3\nretry_limit: 3\nprovider: claude\nlast_error: none"


class BlockedTask:
    """One task of project-a that blocks and is looked at by triage, on a clock the test moves."""

    def __init__(self, root: pathlib.Path, now: datetime.datetime) -> None:
        self.root = root
        self.now = now
        self.project = root / "projects" / "project-a"
        self.status = self.project / "tasks" / _TASK / "status.md"
        self.status.parent.mkdir(parents=True)
        (self.status.parent / "README.md").write_text(
            f"# Task: {_TASK}\n\n## Role\nCODER\n\n## Source Branch\nai_main\n\n## Feature Branch\nai_feature/step\n",
            encoding="utf-8",
        )

    def block(self, code: str, *, no_progress: int = 0, transient_retry: str = "none") -> None:
        """The task blocks for *code*, a minute after whatever came before."""
        self.now += datetime.timedelta(minutes=1)
        record = self.status.read_text(encoding="utf-8").partition("## Block Record")[2] if self.status.exists() else ""
        self.status.write_text(
            "# Status\n\n## State\nBLOCKED\n\n## Blockers\nstuck\n\n## Needs Human\nyes\n\n"
            f"## Zero Progress\nreason_code: none\ncount: {no_progress}\nlimit: 3\ndetail: none\n\n"
            f"## Transient Retry\n{transient_retry}\n" + (f"\n## Block Record{record}" if record else ""),
            encoding="utf-8",
        )
        write_block_record(self.status, code, "CODER", now=self.now)

    def triage(self, handlers=None) -> ApplyResult:
        """What triage does about the block, once every cool-down of the table (an hour at most) is over."""
        for _ in range(2):  # the first look at some reasons only starts their cool-down
            self.now += datetime.timedelta(hours=2)
            queue = self.project / "tasks" / "queues" / "coder_backlog.md"
            result = apply_task(
                self.status, queue, project="project-a", kanban_root=self.root, now=self.now, handlers=handlers
            )
            if result.outcome != "record":
                break
        return result


@pytest.fixture
def task(two_project_root: pathlib.Path, fixed_clock) -> BlockedTask:
    return BlockedTask(two_project_root, fixed_clock.now)


@pytest.mark.rule("BLOCK-05")
@pytest.mark.parametrize(
    ("first", "then"),
    [("zero_progress", "per_task_timeout"), ("provider_refusal", "zero_progress")],
)
def test_a_requeued_task_that_blocks_for_a_new_reason_gets_that_reasons_own_requeue(task, throwaway_repo, first, then):
    cfg = task.project / "project.cfg"  # a timed-out task's commits are looked up in the dev tree
    cfg.write_text(cfg.read_text(encoding="utf-8").replace("/dev/null", str(throwaway_repo.tree)), encoding="utf-8")
    task.block(first, no_progress=3)
    assert task.triage().mutation == "promote"

    task.block(then, no_progress=3)
    result = task.triage()

    assert (result.outcome, result.reason_code, result.mutation) == ("act", then, "promote")


@pytest.mark.rule("BLOCK-05")
def test_spent_transient_retries_do_not_cost_a_new_reason_its_requeue(task):
    task.block("zero_progress", no_progress=3, transient_retry=_SPENT_RETRIES)

    assert task.triage().mutation == "promote"


@pytest.mark.rule("BLOCK-05")
@pytest.mark.parametrize(
    ("count", "limit", "outcome"),
    [
        pytest.param(1, 2, "skip", id="below-the-cap"),
        pytest.param(2, 2, "escalate", id="at-a-cap-below-the-default"),
        pytest.param(3, 5, "skip", id="below-a-cap-above-the-default"),
    ],
)
def test_a_transient_block_is_given_to_a_human_only_at_the_cap_its_retries_were_counted_against(
    task, count, limit, outcome
):
    retries = _SPENT_RETRIES.replace("retry_count: 3", f"retry_count: {count}")
    task.block("transient_api_error", transient_retry=retries.replace("retry_limit: 3", f"retry_limit: {limit}"))

    result = task.triage()

    assert (result.outcome, result.mutation) == (outcome, "none")


@pytest.mark.rule("OVW-08")
def test_a_task_whose_blocks_alternate_between_reasons_is_requeued_only_until_the_requeue_budget_is_spent(task):
    mutations = []
    for reason in ["zero_progress", "provider_refusal"] * 2:
        task.block(reason, no_progress=3)
        mutations.append(task.triage().mutation)

    assert mutations == ["promote", "promote", "promote", "none"]


@pytest.mark.rule("BLOCK-11")
def test_the_triage_requeue_closes_the_tasks_blocked_interval(task):
    task.block("zero_progress", no_progress=3)
    ledger = task.project / "metrics" / "blocked-intervals.jsonl"
    opened = ledger.read_text(encoding="utf-8").splitlines()
    assert [json.loads(line)["kind"] for line in opened] == ["block-start"]

    assert task.triage().mutation == "promote"

    start, end = (json.loads(line) for line in ledger.read_text(encoding="utf-8").splitlines())
    assert end["kind"] == "block-end"
    assert (end["source"], end["version"]) == (start["source"], start["version"]) == (f"task:{_TASK}", "no-rc")
    assert datetime.datetime.fromisoformat(end["timestamp"]) == task.now


@pytest.mark.rule("OVW-21")
def test_a_task_whose_worktree_holds_a_repository_of_its_own_is_returned_with_the_rest_saved_and_the_folder_named(
    task, throwaway_repo, tmp_path, monkeypatch
):
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "gitconfig"))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    cfg = task.project / "project.cfg"
    cfg.write_text(cfg.read_text(encoding="utf-8").replace("/dev/null", str(throwaway_repo.tree)), encoding="utf-8")
    worktree = tmp_path / "worktrees" / _TASK
    throwaway_repo.git("worktree", "add", "-q", "-b", "ai_feature/step", str(worktree))
    plugin = worktree / "plugin"
    plugin.mkdir()
    throwaway_repo.git("-C", str(plugin), "init", "-q")
    (plugin / "a.txt").write_text("plugin\n", encoding="utf-8")
    throwaway_repo.git("-C", str(plugin), "add", "a.txt")
    throwaway_repo.git(
        "-C", str(plugin), "-c", "user.name=T", "-c", "user.email=t@example.invalid", "commit", "-qm", "a"
    )
    (worktree / "notes.txt").write_text("not committed\n", encoding="utf-8")
    task.block("gate_dirty_worktree")
    write_block_record(task.status, "gate_dirty_worktree", "CODER", [f"worktree={worktree}"], now=task.now)

    result = task.triage()

    assert (result.outcome, result.mutation) == ("act", "promote")
    evidence = task.status.parent / "artifacts" / "block-evidence"
    assert b"+not committed\n" in (evidence / "dirty.patch").read_bytes()
    listed = (evidence / "untracked.txt").read_text(encoding="utf-8").splitlines()
    assert [line.split("\t")[0] for line in listed if "\t" in line] == ["plugin/"]
    note = (task.status.parent / "README.md").read_text(encoding="utf-8").partition("## Triage Note")[2]
    assert "1 not saved" in note


def _operator_writes_while_the_handler_runs(state: str, *, refuse: bool = False) -> dict:
    """The block-triage handlers, with the operator's own state write landing while the requeue's handler runs."""
    requeue = ACTION_HANDLERS["requeue_owner:zero_progress"]

    def handler(ctx: TriageContext):
        write_task_status(ctx.status_file, state=state, needs_human="no", project="project-a", key=_TASK)
        if refuse:
            raise HandlerRefused("the evidence folder is read-only")
        return requeue(ctx)

    return {**ACTION_HANDLERS, "requeue_owner:zero_progress": handler}


@pytest.mark.rule("OVW-23")
@pytest.mark.parametrize("state", ["DONE", "BACKLOG"])
def test_a_task_the_operator_moves_while_its_requeue_runs_is_left_as_the_operator_left_it(task, state):
    task.block("zero_progress", no_progress=3)
    readme = task.status.parent / "README.md"
    before = readme.read_text(encoding="utf-8")

    result = task.triage(_operator_writes_while_the_handler_runs(state))

    assert (result.outcome, result.mutation) == ("skip", "none")
    assert state in result.detail
    text = task.status.read_text(encoding="utf-8")
    assert read_section(text, "State").strip() == state
    if state == "BACKLOG":  # a reset keeps the record; a close removes it
        record = read_block_record(text, task.status)
        assert (record.attempts, record.requeues) == (0, 0)
    assert readme.read_text(encoding="utf-8") == before
    assert any((task.status.parent / "artifacts" / "block-evidence").iterdir())


@pytest.mark.rule("OVW-23")
def test_a_refused_requeue_of_a_task_the_operator_closed_meanwhile_raises_no_question_on_it(task):
    task.block("zero_progress", no_progress=3)

    result = task.triage(_operator_writes_while_the_handler_runs("DONE", refuse=True))

    assert (result.outcome, result.mutation) == ("skip", "none")
    text = task.status.read_text(encoding="utf-8")
    assert read_section(text, "Needs Human").strip() == "no"
    assert read_section(text, "OVERWATCH Diagnosis") is None
