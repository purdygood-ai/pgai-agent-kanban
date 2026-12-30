# overwatch-checks/

## Purpose

This directory holds detection modules for OVERWATCH — the autonomous watchdog
that observes the kanban system for structural anomalies and stale state.

Each module is a sourced bash script that implements a single named check.
Checks emit findings to the action log via `overwatch_log_action` (defined in
`../overwatch_lib.sh`) and return 0 on success, non-zero when a halt-worthy
condition is detected.

## Current Check Catalog

Seventeen modules ship in this directory. See `team/roles/OVERWATCH.md` for the
role-level view of what each check protects against — this README is the
module-level view.

| # | Module | Projects | Scope | Auto-fix path |
|---|---|---|---|---|
| 1 | `check-bare-tmp-litter.sh` | every project | Bare `/tmp` top-level entries owned by the framework user, created within a known task-session window, not yet reported by the wake bracket | **REPORT-ONLY** — never deletes; snapshot-dedup so each entry is flagged once |
| 2 | `check-empty-files.sh` | every project | Zero-byte **report** files in `bugs/` or `priority/`. Dotfiles are never scanned at any size — a leading `.` marks protocol machinery (claim-lock sentinels, the claim ledger, similar in-flight state), not a report | Rename to `.empty.orphan` and file one bug naming the files; when that bug cannot be filed, the renames are undone. Separately prunes claim-lock-shaped `.empty.orphan` residue. Every other `.empty.orphan` stays put as evidence |
| 3 | `check-stale-active-rc.sh` | every project | `release-state.md` Active RC after tag shipped | Reset RC fields to `none`. A closing RC is left alone: while a close marker (`release-state/<version>.closing`) for the version exists, the check does not reset the Active RC unless the CM release task for it is no longer open — once that task is `DONE`, `WONT-DO`, archived or absent, one operator-inbox entry naming the marker, then the reset. Any close marker whose tag is not at the prefixed main branch's head, whatever Active RC reads, gets one operator-inbox entry naming the version and the steps not done, once per marker. An Active RC opened by hand (`RC Opened By Task: cm/open-rc.sh (manual)`), untagged, with every queued task `DONE` or `WONT-DO` and a requirements file still `open`, gets one operator-inbox entry asking the operator to cancel it with `cancel-rc.sh`, and changes no file. An untagged Active RC the chain opened whose release task was finished without a release (its CM release task `DONE`, `WONT-DO`, archived or absent, read before the queues) with every queued task `DONE` or `WONT-DO` gets one operator-inbox entry naming the release task by name, its `reset.sh --project <name> --key <task>` when the task is in `tasks/`, and the `cm/cancel-rc.sh --project <name> --key vX.Y.Z --yes` that clears it, and changes no file; every queue entry's state is read in one Python start |
| 4 | `check-blocked-tasks.sh` | every project | `BLOCKED` tasks that carry no `## Block Record`, so block triage cannot see them | **REPORT-ONLY** — narrates each one with its `Needs Human` value; never writes |
| 5 | `check-tester-orphan-files.sh` | every project | Bug-shaped `vX.Y.Z-*.md` files in `priority/` | Copy to `bugs/BUG-NNNN`, rename original to `.orphan` |
| 6 | `check-cache-marker-drift.sh` | every project | `[x]` markers in backlog caches whose file is `open` | Flip marker to `[ ]` |
| 7 | `check-orphan-rc-branches.sh` | every project | Local `rc/vX.Y.Z` branches whose tag shipped | Delete the local branch at the commit the shipped tag is proven to hold (`git update-ref -d` with that commit, so a tip that moved is kept), and delete it on the remote too only when the project's push decision is `push`, leased on that commit (a remote branch at another commit is kept, logged with both commits, and named in one operator-inbox entry); otherwise keep the branch and file one bug |
| 8 | `check-push-lag.sh` | every project | Local `main`/tags ahead of origin | **See gate below** |
| 9 | `check-readme-bundled.sh` | every project | PM tasks with README-shaped inputs | Mark `WONT-DO`, file bug |
| 10 | `check-transient-api-error.sh` | every project | `BLOCKED` tasks with transient-error log tails, classed on the provider's own error lines (`API Error:` lines, JSON error events: the wake's `agent_block_provider_lines`), so signature words in the agent's own reply neither requeue a task nor stop one requeuing; only a span with no provider line, under a block whose `## Block Record` `reason_code` is not `agent_unclassified`, is classed on the whole tail | Requeue to `BACKLOG` once the backoff window has passed (5, 10, then 20 min after the block, `transient_backoff_due`; inside it the task is left as found and a `transient-requeue-backoff` row is logged), below the shared `[wake] transient_retry_cap` ceiling; at the ceiling file one bug through intake and set `Needs Human: yes`, leaving the task `BLOCKED` for the decision wake, which applies the `transient_api_error` row's decision (`reset-to-backlog` once, then an inbox question that clears `Needs Human`); residue companion prunes empty per-task worktrees |
| 11 | `check-leaked-listeners.sh` | every project | Processes with cwd under framework temp root | `SIGTERM` and log a listener whose task is not `WORKING` and that is at least `[overwatch] leaked_listener_min_age_seconds` old; every other listener is reported on stderr and left alone. Files no bug |
| 12 | `check-version-divergence.sh` | kanban-only | Installed `VERSION` vs dev tree `git describe` | **REPORT-ONLY** — never auto-fix |
| 13 | `check-stale-worktrees.sh` | every project | `git worktree list` entries for finished (`DONE` / `WONT-DO`) tasks older than threshold; a `BLOCKED` task's worktree is never a candidate | Under `overwatch_halt_first_fix`, after re-reading the task's state: `git worktree remove` (never `--force`) and `git worktree prune` for a worktree with nothing to lose. One holding uncommitted or untracked changes is kept and reported (`worktree-kept:holds-work`, judged by `pgai_agent_kanban.overwatch.worktree_residue`); branch-carrying worktrees (commits on no `main` / `<branch_prefix>main` / `rc/*` / `<branch_prefix>rc/*`) bug-file |
| 14 | `check-block-triage.sh` | every project | Run by the sweep (the on-BLOCK nudge included) for a project with a `release-state.md`: every stop of the project -- its `HALT`, an RC-level failure CM's release HALTed on, every `BLOCKED` task, every `BACKLOG` / `WAITING` task with `Needs Human: yes`. Run any other way: `BLOCKED` tasks carrying a `## Block Record`, whatever their `Needs Human` value | Under the sweep, the decision wake decides each stop once and carries the outcome out: an operator verb, an operator-inbox question, a runaway stop, or nothing. See "check-block-triage: the decision wake" below. Run any other way (the overwatch wake, a direct run, a project with no `release-state.md`): classify the record (`block-classifier.yaml`) and carry out the decision through the block-triage executor (`pgai_agent_kanban.overwatch.block_triage`): escalate (`Needs Human: yes` + one-paragraph `## OVERWATCH Diagnosis`; the task stays `BLOCKED`), record a first cool-down, or — for an action with a handler — `## Triage Note`, attempts +1, `cooldown_until`, then `promote_blocked_to_backlog` / `transition_task_state` (a recomputed completion gate that passes closes the task as `DONE`; stale worktree residue is cleared before a requeue; an allowlisted operator data verb runs with validated typed arguments before a requeue), or hand a `ship_policy_halt` block to the existing resolution stage, writing nothing of the task. Every write runs under `overwatch_halt_first_fix` after per-task backups and an evidence file, and logs `block-triage:<reason_code>:<action>`. An already-escalated block epoch is left alone. `[overwatch] block_triage = false` keeps it to records and diagnoses. See "check-block-triage: the safety envelope" below |
| 15 | `check-changelog-drift.sh` | kanban-only | `CHANGELOG.md` on the main branch (`<branch_prefix>main`) differs from a fresh regeneration by `changelog_writer.py` against the bug ledger; skipped silently when the dev tree's HEAD is on any other branch | Under `overwatch_halt_first_fix`, holding the project's repo lock and only while Active RC still reads `none`: install the regenerated file and commit it to the main branch. A held lock, an active RC, or a HALT narrates the skip and changes nothing; the next sweep retries |
| 16 | `check-code-graph-health.sh` | every project | The dev-tree code graph of a project with `[codegraph] enabled`: not built, behind the dev tree's `HEAD`, failing its own `map`/`where` question, listing a failing extractor plugin, or with a cold build at 80% or more of `[codegraph] dispatch_build_seconds`; also the project's caches whose root no longer exists. A project the graph does not apply to (`enabled = false`, or unavailable by a coverage rule) is `not applicable` | Through `pgai_agent_kanban.codegraph.health` (`pp_run_ops`): sweep the vanished-root caches, then `refresh`, then `rebuild`, through the graph's own verbs, at most one of each per run within `dispatch_build_seconds`; a build of the same root already running is never doubled (`build in progress`). `repaired` and `degraded` each log one action-log row. What a repair cannot fix (`degraded`) opens one operator-inbox entry with source `code-graph-health`, which the check closes once the graph is healthy again. Under `HALT` or `HALT_OVERWATCH` it reports without repairing or sweeping. Writes only under the project's `codegraph/` directory, its inbox and the action log; always returns 0 |
| 17 | `check-project-readme.sh` | every project | The project README (`projects/<name>/README.md`) of a project whose `[project] verify_project` is `true` (absent, any value but `false`, or a project with neither `project.cfg` nor a legacy `PROJECT.cfg` reads `true`): missing, or holding a placeholder the installed `README-TEMPLATE.md` holds. With the flag `false` it prints `verified` and does nothing else: no Python, the README not opened | **REPORT-ONLY** for the README itself. Through `check_project_readme --apply` (`pgai_agent_kanban.ops`, `pp_run_ops`): a failure opens one operator-inbox entry with source `project-readme` (kept, not repeated, on later failures), leaves the flag `true` and logs one `project-readme-unverified` row; a pass closes that entry and writes `verify_project = false` into the config file the flag was read from. On a project with neither `project.cfg` nor a legacy `PROJECT.cfg` a pass closes the entry, creates no file and writes no flag, ending its sweep line `; verify_project not written: no project.cfg or PROJECT.cfg`; the flag still reads `true`, so the check runs again on every sweep, with no error row. Setting the flag back to `true` by hand re-arms it. Under `HALT` or `HALT_OVERWATCH` it checks without `--apply`: no inbox entry, no flag written. A module failure is one stderr line and one `project-readme-error` row, the flag unchanged. Refuses nothing; always returns 0 |

Modules are sourced in lexical order by the OVERWATCH sweep
(`team/scripts/overwatch-sweep.sh`). Ordering matters only for logging
determinism — the checks are independent of each other.

**Projects** is the scope a module declares in its header. A module with
the line `# OVERWATCH-CHECK-SCOPE: kanban-only` checks something only the
kanban's own source has (its `changelog_writer`, its installed `VERSION`),
so the sweep runs it only for the kanban's own project: the one whose dev
tree (`project.cfg` `dev_tree_path`, else `PGAI_DEV_TREE_PATH`) holds
`install.sh` and `team/pgai_agent_kanban/__init__.py`. For every other
project the module is neither sourced nor run; the sweep prints one
`not applicable` line, logs a `check-not-applicable` row naming the check,
and counts it neither ok nor error. A module with no such line, or
`per-project`, runs for every project. Calling a check function directly
applies no scope.

## check-block-triage: the decision wake

When `overwatch-sweep.sh` runs the check -- the hourly firing, and the
on-BLOCK nudge's `--only block-triage` -- the sweep sets
`OVERWATCH_DECISION_WAKE=1`, and for a project with a `release-state.md` the
check runs the decision-wake module `pgai_agent_kanban.overwatch.decision_wake`
through `pp_run_ops` instead of the block-triage loop described in the next
section. The module finds every stop of the project, gathers what
`pgai_agent_kanban.overwatch.decide` reads for it, decides it once, and
hands the outcome to `pgai_agent_kanban.overwatch.decision_executor`:

| Stop | Decided |
|---|---|
| the project's `HALT` | an operator's: `none`, never touched; a chain HALT: `clear-chain-halt` once a cause check passes, else the resolution stage |
| an RC-level failure (a chain HALT CM's release wrote on a trigger) | as a chain HALT, keyed on the trigger: cleared when its row's cause check passes (`rc-cancelled`, `task-reset`, `notes-status-green`), else the resolution stage |
| every `BLOCKED` task | from its `## Block Record` and classifier row: an operator verb (block triage's own handlers, `reset-to-backlog`, an allowlisted operator data verb, the resolution stage), an operator-inbox question, or `none` (a cool-down, the transient handler's own retries) |
| every `BACKLOG` / `WAITING` task with `Needs Human: yes` | an operator-inbox question; `Needs Human` is cleared |
| the project itself, when a runaway counter trips with nothing stopped | the runaway stop: a project HALT naming the counter, and one inbox entry |

The HALT is decided first, so a chain HALT cleared now lets the task
decisions run in the same firing. Every write runs under the Python
HALT-first protocol and the project's repo lock
(`pgai_agent_kanban.overwatch.halt_first`), with backups, an
`## OVERWATCH Decision` event in `release-state.md` and an action-log row
`overwatch-revert.sh` can undo; a present `HALT` defers every task write,
and `HALT_OVERWATCH` or a repo lock held past `--lock-wait` stops the run
(one `decision-wake-declined` row). A firing that finds the same stop again
writes nothing. A block whose row waits one window before its first action
(`provider_refusal`) has that window recorded by block triage's record step.
`[overwatch] block_triage = false` leaves every task verb unrun. The check
prints one stderr line per stop:
`check-block-triage: <subject>: decision-wake <item>: <outcome> [<verb>] -> <result> (<detail>)`.
`--dry-run` decides and narrates only, writing one `decision-wake-dry-run`
row per stop. A project with no `release-state.md` has nowhere to record
and count its decisions, so block triage runs there as before.

## check-block-triage: the safety envelope

Run any other way -- by the overwatch wake (`run_overwatch_block_triage`),
directly, or for a project with no `release-state.md` -- the check runs
block triage, described here and below.

`check-block-triage.sh` is the one check that acts on blocked tasks. The
module decides nothing itself: `pgai_agent_kanban.overwatch.block_triage plan`
lists every `[B]` task that reads `BLOCKED` and carries a `## Block Record`
with the outcome the classifier's decision leads to, and `apply` makes the
writes for one task. Around each task with something to write, the check:

1. runs under `overwatch_halt_first_fix` — `HALT_OVERWATCH` (flag file or
   env var) or a held per-project repo lock leaves the task unchanged, logs
   a `block-triage-refused` row (the lock row names the holder), and stops
   the run; a present `HALT` (the fleet-wide one, or the project's own)
   leaves the task unchanged with a `fix-deferred` row and moves on to the
   next task;
2. backs up `status.md` and the queue file with `overwatch_backup_file`
   under `backups/<firing timestamp>/<task id>/`;
3. calls `apply`, which writes an evidence file under the task's
   `artifacts/block-evidence/` before anything else, then its own
   `status.md` / `README.md` writes;
4. performs the state mutation `apply` names (none, `promote` or
   `transition:<STATE>`) only through `promote_blocked_to_backlog` or
   `transition_task_state`;
5. logs `block-triage:<reason_code>:<action>` with the `status.md` backup.

A task the plan names `defer` (a `ship_policy_halt` block) takes steps 1, 3
and 5 only: nothing of the task is written, so no backup is taken, `apply`
runs with `--defer-only` (it writes nothing unless the plan under the lock
is still `defer`), and the row's backup path is `none`. It is the one task
that still runs under the project's `HALT`: step 1 passes
`--ship-policy-resolution`, because the resolution stage exists to resolve
the HALT CM wrote. The fleet-wide `HALT` defers it like any other.

It never commits, merges, checks out, pushes or deletes a branch, and never
resets a task; the one repository write it makes is clearing a stale
worktree registration (`git worktree remove` without `--force`, then
`git worktree prune`), which deletes no branch and no commit. The check
resolves the worktree base with `worktree.sh`'s `pgai_worktree_base` and
passes it to the executor as `--worktree-base`. An action
the executor has no handler for fails closed: it escalates a task whose
`Needs Human` is `yes`, and leaves a task whose `Needs Human` is `no` to the
handler that recorded the block.
`--dry-run` narrates what would happen and writes nothing.

### Requeue classes and verification

The executor performs `requeue_owner` for three reason codes:

| reason_code | What the requeue does | Attempts / window | Verified on the next block by |
|---|---|---|---|
| `per_task_timeout` | snapshots the commits the feature branch holds ahead of the source branch to `artifacts/block-evidence/commits-ahead-<UTC>.txt` (read-only git), then requeues with `resume: branch` and the note "previous attempt was killed at Ns"; a snapshot that cannot be taken escalates | 1 | `next_outcome_not_timeout` |
| `provider_refusal` | after a first 15-minute cool-down, requeues and resets the `## Zero Progress` count to 0 | 3; 15, 30, then 60 min | `zero_progress_not_readvanced` |
| `zero_progress` | requeues with a note | 1 | `zero_progress_not_readvanced` |

Each requeue appends a `pending` entry to the task's
`artifacts/block-evidence/verification.json`. When the task blocks again,
the entry is verified against the new block: passed restarts the block
epoch (the new block is a new incident, classified on its own); failed
escalates with the failed verification in the diagnosis, unless the same
failure came back and the row still allows an attempt (a provider that
keeps refusing); a provider refusal still refusing after 3 escalates naming
a fleet-level cause (authentication, model or usage limit). A task still
`BLOCKED` on the block occurrence an action was taken on escalates: the
same block is never acted on twice.

### Gate and worktree classes

Four git-facing reason codes are acted on with facts read from the dev tree
when the decision is made (read-only git), each once per block epoch:

| reason_code | What triage does | Stays with a human when | Verified on the next block by |
|---|---|---|---|
| `gate_merge_not_found` | (a) the feature branch is already an ancestor of its source branch: the completion gate's checks are recomputed read-only (no ref moves, no reflog grows), a `--no-ff` merge commit bringing the branch in is required, `Needs Human` -> `no`, `Blockers` -> `none`, and the task transitions to `DONE`; (b) otherwise, a conflict-free `merge-tree --write-tree` requeues the CODER/WRITER owner with `resume: branch` and the note "merge only, then re-complete" | a merge-tree conflict (the diagnosis names the paths), another owner role, an ancestor with no merge commit or a dirty worktree, or a second refusal | `gate_passes` |
| `gate_dirty_worktree` | saves the worktree's uncommitted changes to `artifacts/block-evidence/dirty.patch` (tracked changes plus every untracked file as a new-file diff; `git apply` restores them), lists the untracked files in `untracked.txt` and the patch hash in `dirty.patch.sha256`, commits nothing, and requeues the owner with `resume: branch`, the Triage Note naming the patch and its hash | the worktree is gone or no longer dirty, or a second refusal | `gate_passes` |
| `gate_empty_commit` | requeues the owner with `resume: branch` and a note quoting the empty commits' shas | no sha can be quoted, or a second refusal | `gate_passes` |
| `worktree_create_failed` | a registered worktree claiming the task's worktree path or feature branch, inside the worktree base, is listed in `artifacts/block-evidence/worktree-residue-<UTC>.txt`, removed (`git worktree remove`, never `--force`) and pruned; the task is requeued so the next dispatch retries the create | the source (RC) branch is missing; the residue's HEAD reaches a commit no other branch, tag or remote-tracking ref holds; the residue is outside the worktree base, locked, or holds uncommitted changes; or the next create fails again. Nothing is removed in any of these | `next_create_succeeds` |

A recomputed gate that passes settles its verification at once (`passed`);
the other actions leave a `pending` entry, failed by another gate refusal
(`gate_passes`) or another failed create (`next_create_succeeds`).

### Operator data actions

`agent_operator_data_action` is acted on with `run_allowlisted_verb` only
for a verb on the allowlist (`pgai_agent_kanban.overwatch.allowlisted_verbs`;
the typed-argument validators are `ACTION_VERBS` in
`pgai_agent_kanban.overwatch.block_record`). Every Block Record value is
untrusted: the arguments are re-validated when the decision is made and
again immediately before the run, and the verb runs in-process with each
typed argument passed as its own value — no shell, no command string.

| verb | Arguments | Targets that must check out | What runs |
|---|---|---|---|
| `restamp-fixed-in` (`restamp-fixed-in.sh`) | `project`, `version` (`vX.Y.Z`), `bugs` (comma-separated `BUG-NNNN`) | the project is registered in `projects.cfg` by its exact name and has a `bugs/` ledger; every bug resolves to exactly one file there and is `done` | the script's own body (`pgai_agent_kanban.cm.fixed_in_restamp`): stamps `## Fixed In` on each named bug whose value is empty, never overwriting a set value |

The verb runs once, then again; the re-run must report 0 changes, or the
block escalates. Both runs' output goes to
`artifacts/block-evidence/verb-<verb>-<UTC>.txt`, and the owner is requeued
with a Triage Note naming both results. A record naming no verb (a
prose-only remedy), a verb not on the allowlist, an invalid argument, an
unknown project, or a bug that is missing or not done escalates, and
nothing runs. Once per block epoch; verified on the next block by
`rerun_reports_no_changes` (failed when the task asks for an operator data
action again).

### Ship-policy deferral

`ship_policy_halt` is handed to the existing resolution stage
(`pgai_agent_kanban.overwatch.resolution_stage`, the same stage the
overwatch wake runs) — no new authority, and the stage's own ceiling. It is
planned only while the project's `HALT` carries the CM ship-policy header;
otherwise the task is skipped and stays with a human. `apply` runs the stage
once and the `block-triage:ship_policy_halt:defer_to_resolution_stage` row
reports its decision: verified when the stage executed and appended a
`## OVERWATCH Decision` event to `release-state.md`; a decline leaves the
task with a human, unchanged. Every other write is the stage's own (its
`resolution-stage` action-log row, its Decision event, its ledger entry and
its drill); triage writes no evidence, Block Record, Triage Note, diagnosis
or state.

`transient_api_error` stays with the transient-error handlers (this
directory's `check-transient-api-error.sh` and the wake's auto-retry, both
behind `transient_backoff_due`): below the `## Transient Retry` ceiling the
block is skipped, at it the block escalates.

## check-push-lag: the `push_to_remote` gate

Two checks in this directory touch origin: `check-push-lag` pushes `main` and
tags, and `check-orphan-rc-branches` deletes a proven orphan RC branch on the
remote. Both are gated on the project's push decision, which reads the
per-project `push_to_remote` key from `project.cfg`. With
`push_to_remote = false` neither contacts a remote, so neither writes to one:
`check-push-lag` measures no tag lag against origin and pushes nothing. The
push-lag gate below is the reactivation prerequisite for the OVERWATCH
surface.

- **`push_to_remote = false`** (local-first posture) — local-ahead state on
  `main` and unpushed tags are by design. The check contacts no remote: no
  `ls-remote`, `fetch` or `push`, and tag lag against origin is not measured.
  It compares local `main` with its remote-tracking ref (two local refs) and,
  when `main` is ahead, logs `staged-by-design` to the action log. It changes
  nothing and never pushes. Without this gate the pre-modernization behavior
  would force-push deliberately staged work to the public repo.
- **`push_to_remote` absent** (or any value other than `true`) — the same as
  `false` for this check: no remote is contacted and nothing is pushed.
- **`push_to_remote = true`** (remote-mode posture) — the only setting under
  which this check contacts origin or pushes: it reads origin's tags with
  `ls-remote`, and when it finds lag, after the HALT-first protocol and the
  per-repo flock check, OVERWATCH pushes `main` and missing tags to origin.
  When the remote cannot be listed (`ls-remote` exits non-zero), the check
  logs one `remote-unreachable` row naming the remote and the git error,
  measures no tag lag and pushes nothing, neither `main` nor any tag.
- **Unresolved project** — the project is not registered in `projects.cfg`,
  has no `project.cfg` of its own, or that file names no `dev_tree_path` (a
  no-git project, a half-built config, or a sandbox root a test builds). The
  check declines before any git call: one stderr line with the status
  `skipped-unresolved-project` names the missing piece, no remote is
  contacted, and it exits 0. It never falls back to `PGAI_DEV_TREE_PATH`,
  which names one global checkout; pushing that checkout's tags under another
  project's `push_to_remote` setting would publish the wrong repository's
  refs.

The decision comes from the shared push-decision resolver
(`pp_push_decision` in `scripts/lib/push_decision.sh`, over
`pgai_agent_kanban.lib.push_decision`), which `check-orphan-rc-branches` and
the CM push watchdog (`scripts/cm/push-watchdog.sh`) also use. The resolver
answers `push` for an absent `push_to_remote` key, and the watchdog and
`check-orphan-rc-branches` act on that answer. `check-push-lag` is stricter:
it pushes only on an explicit `push_to_remote = true`.

Behavioral fixtures cover both modes. `staged-by-design` is a first-class
action-log outcome distinct from a successful push — the log is the operator's
audit trail for telling the local-first pattern from a real replay of CM's
work.

Every check other than `check-push-lag` and `check-orphan-rc-branches` is safe
to run regardless of `push_to_remote` and never contacts a remote. Those two
write to origin only when the project's push decision is `push`
(`check-push-lag` only on an explicit `push_to_remote = true`); with
`push_to_remote = false` neither contacts a remote, so neither writes to one:
`check-push-lag` measures no tag lag against origin and pushes nothing.

## Module Naming Convention

```
check-<slug>.sh
```

Examples:
- `check-empty-files.sh`
- `check-push-lag.sh`
- `check-transient-api-error.sh`

The exported function name mirrors the slug with underscores:
`overwatch_check_<slug_with_underscores>` (e.g. `overwatch_check_push_lag`).

## Module Contract

Every module in this directory must:

1. Be sourceable without side effects (no top-level commands that alter state).
2. Export a single function named `overwatch_check_<slug>` where `<slug>`
   matches the filename's slug (with hyphens replaced by underscores).
3. Accept zero arguments. All context is read from the environment. The
   driver sets:
   - `KANBAN_ROOT` — absolute path to the kanban installation.
   - `OVERWATCH_PROJECT` — the project name currently being swept.
   - Any check-specific optional variables (documented in the module header).
4. Return 0 when no issue is detected; return non-zero when an anomaly is
   detected and logged. REPORT-ONLY checks return 0 in all cases.
5. Use `overwatch_log_action` to record findings — never write directly to
   actions.log.
6. Back up any state file before modifying it via `overwatch_backup_file`.
   The backup lands under
   `$PGAI_PROJECT_ROOT/overwatch/backups/<TIMESTAMP>/<basename>` and is
   referenced by relative path in the action-log entry.
7. Never mutate kanban task state (`status.md`, queue files) outside the
   narrow auto-fix scope declared in the module's header. Anything outside
   scope is bug-file.

Modules should also honor two conventions used across the current set:

- Support a `--dry-run` mode when invoked directly (scans and logs findings
  but does not apply any auto-fix). Sourced use goes through the driver,
  which owns dry-run selection at the sweep level.
- Emit stderr diagnostics for internal errors (missing dependencies,
  unreadable state) and return 1. The driver treats these as sweep-level
  failures without aborting the rest of the modules.

## When Modules Are Invoked

OVERWATCH fires two ways, both through the sweep: the hourly cron line and
the on-BLOCK nudge (below). No model is ever asked to decide anything.

The sweep runner `team/scripts/overwatch-sweep.sh` iterates every
registered project (aggregation form — no `--project` argument) and, for each,
sources every `check-*.sh` file in this directory in lexical order and invokes
the exported function with `OVERWATCH_PROJECT` set to the current project --
except a `kanban-only` module on any project but the kanban's own, which it
skips as not applicable (see **Projects** under the catalog). Per-
project sweep logs land under `projects/<name>/logs/overwatch/sweep.log`.

The driver manages the per-firing flock, HALT/HALT_OVERWATCH checks, and
state-dir bootstrapping before calling any module. Individual modules must not
touch those primitives themselves.

A project with its own `projects/<name>/HALT` is still swept: its read-only
scans, reports and bug filing run, and the sweep logs one
`sweep-fixes-deferred` row for it. Every fix a module attempts goes through
`overwatch_halt_first_fix`, which defers it while any HALT is present — the
fleet-wide one or a project HALT OVERWATCH did not create — returning
sentinel `5` with a `fix-deferred` row ("fix deferred: HALT present") and
nothing changed. The only fixes that run under a project HALT are those
whose subject is that HALT: the decision wake clearing a chain HALT whose
cause is resolved, or handing it to the resolution stage (an operator HALT
is decided `none` and never touched), and block triage handing a
`ship_policy_halt` task to the resolution stage.

The cron tier runs the sweep with no options. Two options serve event-driven
callers and operators:

- `--only <check-slug>` runs a single module (`--only block-triage` runs
  `check-block-triage.sh`) for every registered project. A slug that names no
  module is refused dual-channel (exit 2) with the available slugs listed, and
  nothing is swept.
- `--lock-wait <seconds>` makes a module that finds a project's repo lock held
  keep retrying it with backoff for up to that many seconds
  (`overwatch_halt_first_fix`, through `OVERWATCH_LOCK_WAIT_SECONDS`) before it
  declines and leaves the task unchanged. The default, 0, declines at once.

The on-BLOCK nudge uses both: when a wake chain has blocked a task, it runs
`overwatch-sweep.sh --only block-triage --lock-wait 60` in the background after
it has released the project's repo lock (`fire_block_triage_nudge`,
`team/scripts/lib/wake_project.sh`), so the decision wake decides the new
block -- and every other stop of the project -- inside that firing, and the
sweep's output is appended to `logs/overwatch-trigger.log` under the kanban
root.

No schedule runs the overwatch wake (`wake-batch.sh --agent=overwatch`), and
`wake-now.sh --agent overwatch` runs the sweep instead. Run by hand, the wake
runs one module directly: `run_overwatch_block_triage`
(`team/scripts/lib/wake_project.sh`) runs `check-block-triage.sh` for each
project before the wake takes that project's repo lock, as block triage
(`OVERWATCH_DECISION_WAKE` unset), logging to
`logs/overwatch-block-triage.log`; then the resolution stage runs and the
wake stops. OVERWATCH keeps no queue file and dispatches no model.

## Adding a New Check

1. Create `check-<slug>.sh` in this directory following the contract above.
2. Add a corresponding entry to the module header documenting scope,
   auto-fix path (if any), and required/optional environment variables. A
   check that only makes sense for the kanban's own repository also carries
   `# OVERWATCH-CHECK-SCOPE: kanban-only` there.
3. Update the catalog table above and the role-level entry in
   `team/roles/OVERWATCH.md` under the Whitelist section.
4. Test that `bash -n check-<slug>.sh` passes.
5. Test that sourcing the file produces no output.
6. Verify the check function returns 0 on a clean system.
7. Add a fixture under `tests/` exercising both the detection path and the
   auto-fix (or bug-file) path.
8. A bug the check files (`overwatch_deposit_bug`) opens with its
   `**Severity:** <rating>` line before `## Status`, rated by "Rating a
   Finding" in `SOP-core.md`; `overwatch_deposit_bug` adds the `**Date:**` line.

New auto-fix scopes require review at the role level — the whitelist is
deliberately conservative. When in doubt, ship the module as bug-file only and
add the auto-fix path in a follow-up once fixtures prove it safe.
