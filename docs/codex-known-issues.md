# Codex Lane — Known Issues

The Codex/OpenAI lane is exercised — a managed project has shipped
end-to-end on Codex with OAuth — and is **experimental**.
Claude remains the supported production provider. Before running the Codex
lane, know these rough edges:

- **Task dispatch.** The Codex CLI occasionally fails to launch or to
  return a parseable result for a dispatched task. The wake layer marks the
  task BLOCKED; a `reset` re-runs it cleanly. This is the most common
  failure and is recoverable, not destructive.
- **Patch application.** Applying large or complex diffs is less reliable
  than on the production lane. A task may leave partial work in its
  worktree; the worktree teardown contains it, and a reset re-derives the
  change from scratch.
- **Provider errors in the wake log.** Only the result text of a Codex run
  reaches the wake log, not its raw event stream. Every `error` and
  `turn.failed` event of that stream is copied into the result text — its
  JSON line, then an `ERROR: <message>` line — so a usage limit records the
  provider pause and a 429 or 5xx stream error takes the transient retry,
  as on the Claude lane.
- **Authentication switching.** Hot-switching between API-key and OAuth
  authentication requires operator attention. Verify the lane authenticates
  (run one small task and watch the wake log) before leaving it unattended.
- **Pricing coverage.** A Codex record carries no cost of its own, so
  cost reporting prices it from `token_pricing.json`. If a Codex model you
  run is not listed there, its cost reports as zero and the cost report's
  warning block names the model. Add rows for your models before relying on
  cost data.

**Recommendation:** exercise the Codex lane on a managed project first, and
do not run the self-build unattended on Codex. Switch providers with
`scripts/switch-provider.sh`. Ordinary wake log lines read `wake(<agent>):`
and do not name the provider; only the inactive-provider exit and the two
HALT exits (`HALT` and `HALT_OVERWATCH`) carry the `wake-claude(<agent>):` /
`wake-codex(<agent>):` prefix. To see which lane is live, read
`[providers] active` in `kanban.cfg`, or the `Active provider:` line
`show-queues.sh` prints first.

Hardening the Codex lane to supported status is roadmap work — see
[ROADMAP.md](../ROADMAP.md).
