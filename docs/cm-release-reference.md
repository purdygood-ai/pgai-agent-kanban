# CM Release Reference

The long-form reference behind eleven passages of `team/roles/CM.md`.
The role file carries the procedure CM performs on a wake — the
operations, the ship-policy matrix, the twelve-row HALT trigger table, the
release lifecycle steps. This document carries the mechanism behind those
procedures: the resolution rules, the token tables, the edge cases, and
the contracts CM reads about but never executes by hand.

Each section below is named after the role-file passage that points to
it, so it is always one hop away. The four exceptions are the
last four: the integration test level record, the post-release archive, the
scripts' re-entry and exit codes, and the wake's scripted CM path are mechanisms
CM never performs or checks by hand, so the role file carries no passage for them. Nothing here is new
law — each passage is the long form of a rule the role file states in
short form, or the mechanism behind one.

This document is not on any role's read-order manifest, by design: no
role in the catalog has the governance byte headroom to absorb it, and a
named pointer keeps it reachable without spending that headroom.

## Contents

| Section | Named from `team/roles/CM.md` |
|---|---|
| Local-only mode in full | "Local-only mode: `push_to_remote = false`" |
| Historical release state in full | "Release state" |
| The approval gate's dashboard surfaces | "The human approval gate" |
| HALT is reserved for system-breaking states | "HALT is reserved for system-breaking states" |
| The release-notes status stamp in full | "The status stamp (Step 4e)" and "Augmenting the auto-generated notes" |
| The known-issue ship in full | "The known-issue ship leaves two records" |
| The ship posture in full | "Ship policy" |
| Release hooks in full | "Release hooks" |
| HALT-AFTER in full | "HALT-AFTER (soft halt)" |
| The DEEP-VERIFY tier in full | "The DEEP-VERIFY tier" |
| Bundled item status promotion in full | "Bundled item status promotion" |
| The integration test level in full | none (Step 13d records it; nothing for CM to decide) |
| The post-release archive in full | none (finalize Step 16c; nothing for CM to do) |
| Re-entry, the close marker and the exit codes in full | none (a re-run resumes on its own, and CM never passes `--detailed-exit`) |
| The scripted CM path in full | none (the wake runs the script; the CM agent only diagnoses a failed run) |

---

## Local-only mode in full

**Only a resolved project pushes.** `cm/open-rc.sh`, `cm/release.sh`, `cm/finalize-release.sh`, `ship-rc.sh`, `cm/cancel-rc.sh` and `unwind-rc.sh` each decide once, before any git command, through the shared push-decision resolver the OVERWATCH push-lag check and the CM push watchdog also use. A push needs a project registered in `projects.cfg` whose own `project.cfg` (a legacy `PROJECT.cfg` also counts) names `dev_tree_path`. `REPO_ROOT`, an inherited `PGAI_DEV_TREE_PATH` and every other fallback repository are never consulted for this decision, so none of them can make a project pushable.

For a resolved project, `[project] push_to_remote` decides. It is a boolean defaulting to `true`: absent, blank or `true` means push, so a registered project with no key still pushes, and `false` opts out. Any other value (`True`, `on`, `yes`) is refused on stderr with `push_decision.push_to_remote.not_a_boolean`, naming the value and the file with a remedy that sets the key to `false`, the answer the refusal acted on, and a message saying that `push_to_remote = true` is the value that pushes; nothing is pushed. A `cm/release.sh` run that skips its push on such a value ships locally and writes one operator inbox entry, source `rc:<version>`, naming the value and the file, saying that main and the tag were not pushed, giving both accepted values, and saying that once the value is `true` the scheduled push-lag check pushes them. In bash, `pp_push_to_remote <project>` prints the resolver's answer as `true` or `false`. `cm/open-rc.sh`, `cm/release.sh` and `cm/finalize-release.sh` take the decision through `pp_push_policy`; `ship-rc.sh`, `cm/cancel-rc.sh` and `unwind-rc.sh` take it in Python from the same resolver, `unwind-rc.sh` through the very call `cm/cancel-rc.sh` makes.

An unresolved project (not registered, no `project.cfg`, or no `dev_tree_path` in it) pushes nothing and contacts no remote. The script logs one line naming the missing piece, then runs exactly as it does for `push_to_remote = false`:

```
<site-tag> skipped-unresolved-project: project '<name>': missing <piece>: <detail>; nothing pushed and no remote contacted
```

`<site-tag>` is `[cm-open-rc]`, `[cm-release]`, `[cm-finalize-release]`, `[ship-rc]`, `[cm-cancel-rc]` or `[unwind-rc]`. `<piece>` is `registration`, `project-cfg` or `dev-tree-path`. The gate fails closed: in `cm/open-rc.sh`, `cm/release.sh` and `cm/finalize-release.sh`, a resolver that cannot run reads as unresolved with piece `resolver`, never as push.

When `false`, all release work still happens locally — squash, fidelity gate, tag, RC branch creation, notes generation and commits, bundled-item promotion — but **no origin operation runs at all**: no RC-branch push, no main or tag push, no origin-side RC deletion, no notes-augmentation push. The same holds for an unresolved project. Each skipped push logs `[push_to_remote=false] skipping <remote> push for <project>: <command>`, where `<remote>` is the project's git remote (`[project] git_remote_name`, `origin` by default), and each script logs a push-policy header at startup (for an unresolved project, the `skipped-unresolved-project` line in its place), so the output shows local-only **by design, not by failure**.

Operators use it for demo runs, customer environments whose policy forbids an agent writing to their origin, and self-contained installs with no outbound git access. Origin-sync does not apply in this mode — origin is intentionally behind — so CM marks `DONE` once the local script exits 0 and distribution is operator-driven. Any revival of the push-watchdog must skip these projects.

**`unwind-rc.sh` narrates its own shape.** Its only remote calls go to `<remote>`, the project's git remote (`[project] git_remote_name`, `origin` by default): the plan's `git ls-remote --exit-code --heads <remote> <rc>` check for the RC branch and step c's `git push <remote> --delete <rc>`. A project that does not push runs neither, in a dry run and a confirmed run alike, and every local step runs the same whether the project pushes or not. The decision is taken as soon as the project name resolves, before the repository is, so its push-policy or skip line prints even when a later check refuses. For `push_to_remote = false` it logs:

```
[unwind-rc] Push policy: push_to_remote=false — skipping <remote> operations. Local cleanup only.
```

The plan then lists the remote branch as `[skipped — push_to_remote=false]`, and step c logs `[push_to_remote=false] skipping <remote> push for <name>: git push <remote> --delete <rc> (Step c)`. For an unresolved project the `[unwind-rc] skipped-unresolved-project` line replaces the policy line, the plan reads `[skipped — unresolved project]`, and step c's skip line is tagged `[unresolved project]` instead of `[push_to_remote=false]`. A project that pushes gets no push-policy line: the plan checks `<remote>` and step c deletes the RC branch there when it exists, with no extra narration.

## Historical release state in full

Historical release state is git tags on the dev tree's prefixed main branch, and the canonical answer to "what version are we at" comes from one helper: `pp_last_released_version "<project>"` in `scripts/lib/project_paths.sh`, which reads `dev_tree_path` from `project.cfg`, makes a best-effort tag fetch, and returns the highest strict-semver tag carrying the project's branch prefix: the higher of the highest merged into `<remote>/<prefix>main` (`<remote>` is the project's `git_remote_name`) and the highest merged into the local `<prefix>main`, so a release tag on local main that never reached the remote still counts; when neither holds one, the highest among all local tags. When no tag matches, or the project has no git dev tree, it returns `## Last Released` from `release-state.md` if that is a well-formed `vX.Y.Z`, and `v0.0.0` only when neither exists. A matching tag always wins, and the helper never changes the caller's cwd; its header comment carries each step.

Do not parse `## Last Released` as a general version answer and do not run `git tag` inline; both bypass the one place dev-tree resolution lives. The release raises `## Last Released` to the version it ships and never lowers it. `## Last Released` feeds `pgai_agent_kanban.halt_after.drain` evaluating the `rc:vX.Y.Z` drain and is the helper's fallback when no tag matches; the role file's "Release state" section carries that field's four-field schema and lifecycle.

## The approval gate's dashboard surfaces

A pending `HUMAN-APPROVE` gate surfaces on four dashboard surfaces at once, any one enough to notice it: a yellow `✋ APPROVAL(n)` status-bar segment (`[APPROVAL(n)]` under `NO_COLOR`), dashboard window 13 (`human-review`), the attention pane and its web-UI tab, and the `HUMAN-APPROVE` queue in `show-queues.sh --details`. All clear on the next render after the gate resolves. A gate that does not count (below) is never shown as pending.

The operator approves with `scripts/close.sh` — advancing the gate to `DONE` and unblocking CM-release — or rejects with `scripts/wontdo.sh`; both are copy-pasteable from the `human-review` window.

**A gate belongs to one cut.** Each cut whose requirement asks for approval gets its own `HUMAN-APPROVE-<version>-NNN` task, listing that cut's contents; a later cut of the same version never reuses an earlier cut's folder. Only the gate of the RC's current cut counts. An earlier cut's gate, approved or rejected, neither releases nor holds a later cut, whether that cut was opened by a task or by hand. The placement rules in full are the `pgai_agent_kanban.cm.approval_gate` module docstring, "Which gates count".

**Cancelling retires the cut's gates.** `scripts/cm/cancel-rc.sh` retires every gate of the version it cancels: the gate's README gains a `## Retired` section naming the moment and the cancelled RC branch, and its State is left as it is. No reader counts a retired gate — not `release.sh`, `ship-rc`, the wake's prerequisite check, `why.sh`, the human-review window, the attention pane, the status bar or `GET /approvals`. A task still waiting on one belongs to the cancelled cut and stays held.

**Only `DONE` releases.** A rejected (`WONT-DO`) or undecided gate of the current cut is never a met prerequisite: the wake leaves the release task `WAITING`, for the agent-run and the scripted release alike, and approving an undecided gate is all that task needs. Both paths that ship also refuse on their own with `cm-release.approval-gate-not-done`, changing nothing: `cm/release.sh` before the squash (exit 9 under `--detailed-exit`, below), and `ship-rc` — `scripts/ship-rc.sh` and `POST /operations/ship-rc` — before any branch or tag.

**After a refusal there is one path.** The refusal's remedy approves each undecided gate with `scripts/close.sh`, then gives the one next step for how the release was run:

- **The wake's scripted release** (the release task `BLOCKED` after exit 9, "What each exit leaves" below): return the release task to the queue with `scripts/reset.sh`, and the wake runs the release. The task's Next Recommended Step is this remedy word for word.
- **`cm/release.sh` run by hand:** re-run it.
- **`ship-rc.sh`:** re-run it for the version.

```bash
# Example: approve the gate, then requeue the wake's release task (its id is in the remedy).
scripts/close.sh --project my-app --key HUMAN-APPROVE-v1.8.0-003
scripts/reset.sh --project my-app --key <release task id>
```

The remedy ends with the cancel command, the way to abandon the release instead. When every counted gate is `WONT-DO`, the cancel is the whole remedy, and `scripts/why.sh --project <name>` names the rejected gate and the same next step:

```bash
scripts/cm/cancel-rc.sh --project my-app --key v1.8.0   # example version
```

Apart from retiring its gates, `cancel-rc.sh` leaves task folders alone; retire the RC's pending tasks, the waiting release task included, with `scripts/wontdo.sh`.

Operators set `required` where a human must inspect the RC — user-facing changes, security-sensitive updates, breaking changes — and leave `auto` for routine patches and internal tooling.

An absent or blank `## Human Approval Required` reads as `auto`. Any value other than `auto` or `required` — `yes`, `true`, `required.` — reads as `required`, and the materializer prints one stderr warning naming the value, so a sign-off asked for in another spelling still gets its gate.

## HALT is reserved for system-breaking states

Three classes of finding are system-breaking, and nothing else on a report is. A **breakage-class suite failure** — a gated runner exiting non-zero from a syntax error, compile failure, or unresolved first-party import, or a pytest failure the report classifies as a real defect — produced no trustworthy pass signal. A **destructive-path failure** damaged or corrupted state: a fidelity-gate failure, a pre-squash or pre-tag hook failure, a destructive test failure. **Verification unable to run at all** is not one of them: CM cannot ship on inputs it could not obtain, yet it never halts: `release.sh` requeues verification once (exit 4), then ships `NON-FUNCTIONAL` with "Verification did not run". And **a defect too severe for the next bugfix iteration to absorb** — high systemic risk, or serious concerns with a large-fix finding — is the "loop is unhealthy" signal, not the "there are known bugs" signal.

The mechanical release-failure triggers in the role file's "The triggers" stand independently of all three. A squash conflict is one of them, and it halts only when the cancel is not allowed: otherwise `release.sh` cancels the RC and rebundles its cargo (exit 5).

## The release-notes status stamp in full

Step 4e runs after the matrix has been applied and after the pre-squash hook, but **before the squash that carries the RC into main** — stamping before the squash is what gets the corrected status onto main. Only the stamp time is at issue; the decision time is unchanged.

Where the notes file holds the placeholder under a `## Status` heading, Step 4e replaces it with the decided value and commits the stamped file on the RC branch, changing nothing beyond that value and the two section bodies described below. Where no WRITER-authored file exists it is a silent no-op, and the later auto-generation writes fresh notes with the correct status after the squash. Where `## Status` holds a value other than the decision's instead of the placeholder — stamped by hand, or empty — it logs that it is replacing that value and stamps the decision's in its place. Where it already reads the decision's value — a re-run — it logs "already complete" and leaves the file as written.

After stamping it verifies the placeholder is gone and a `## Status` heading remains, and HALTs (trigger 9) if the placeholder survived, if the stamp step exited non-zero, or if the file has no recognizable heading at all; on any of those the script stops before mutating branches, so a surviving placeholder never ships. CM does not invoke Step 4e — it is internal to the release script — but a trigger-9 HALT means inspecting `release-notes/<version>.md` by hand.

**The augmentation template's sections.** Where a project README names the structured template at `templates/project/release/RELEASE-NOTES-TEMPLATE.md`, the augmented notes carry a **Summary** paragraph, **What Shipped**, **Bugs Resolved**, **Bugs Skipped**, and **Known Issues**, each reading `None.` when empty. Not all five are the author's to write: **Bugs Skipped** never is — it is rendered at release time, below — and **Known Issues** is written for the author on a `KNOWN-ISSUE` decision. Commit and push the augmentation through `scripts/cm/finalize-release.sh`, never a direct `git push origin main`: the finalize script performs the same commit and push from inside a subshell where the PreToolUse protected-branch hook does not apply, so the augmentation reaches origin without weakening the guardrail.

**Bugs Skipped is rendered, not authored.** The section is no longer a gap summary CM copies out of the TESTER report by hand, on either of the two paths a notes file can reach the tag by. `cm_release_apply_ship_policy` builds the block once on every release, whether or not a WRITER draft exists: it resolves every bug, gap, and stale-assertion finding in the report to a bug file and a rationale, excludes anything the Known-Issues block already covers so no bug appears under both, and renders a table — header, separator, and one row per finding. Each row carries the substance from the bug's own `Symptom` text, its public identifier or `internal-only`, its severity, and the finding's own rationale; every cell passes through the internal-identifier scrub, so a rationale quoting an earlier finding cannot re-leak that finding's kanban task ID. Unlike the Known-Issues body, the render is independent of the ship decision, because a release can carry deferred bugs under any status.

Both paths place that one block, and neither recomputes it or scrubs it a second time. Where a WRITER draft holding the placeholder is waiting on the RC branch, Step 4e writes the block into it in the same write as the status stamp, replacing the `## Bugs Skipped` body wholesale — whatever an author typed there — and appending the section where the notes carry no such heading at all. Where no draft exists, the auto-generation step (`cm_release_generate_notes`) emits `## Bugs Skipped` as a section of its own, between `## Other Changes` and `## Known Issues`, holding the same block. That is the path every release without a WRITER draft takes, and it is the reason the augmentation step has no Bugs-Skipped table left to type.

The one case the render does not cover is a report with no qualifying finding, and there the two paths differ. On the auto-generated path the generator writes a literal `None` and no author text is involved at all. On the WRITER-draft path the block is empty and the authored section — typically `None.` — is left exactly as written, unscrubbed. That is why the template still instructs the author to describe bugs by substance and never to type a kanban task identifier. The guarantee is that a hand-typed identifier cannot reach the shipped table; it is not a licence to type one.

Two further limits are worth knowing. Each path renders once: the stamp's render fires only on a live stamp, so a re-run over already-stamped notes leaves the table as the first run left it, and the generator's idempotency guard is the same shape, skipping generation entirely once the notes file is committed on the main branch's HEAD. And `## Bugs Resolved` has no equivalent render on either path — it remains fully hand-authored.

**Notes are final once stamped, committed, and tagged.** The immutability rule applies to the notes as they exist **after** the Step 4e stamp and after the tag. It does not apply to WRITER's `PENDING-RELEASE` placeholder — stamping that is the managed CM write that *produces* the canonical notes, not an edit of them. Once stamped, committed, tagged, and pushed, the notes must not be edited: they are the permanent record of that release. A typo, omission, or factual error found afterwards is filed as a bug and corrected in the next release's notes as an errata entry. An edit after the tag leaves the notes disagreeing with what the tag shipped.

## The known-issue ship in full

A `KNOWN-ISSUE` decision is the ship policy's answer to a high-risk finding this release did not cause and cannot cheaply fix: the release goes out, and the finding goes on the record twice. The role file's "The known-issue ship leaves two records" states the two records; this section is the mechanism behind them.

**Resolving the causing bugs.** Every finding in the TESTER report whose *own* `Systemic Risk` is `high` is a cause, not just the first — by the time the decision is `KNOWN-ISSUE`, each of them has already cleared the regression, integrity, and fix-effort test. Each such finding's `Filed As` field is read for a bug identifier and matched against a bug file in the project's `bugs/` directory. A `Filed As` value that resolves to no file on disk is reported as a warning and skipped; no path is ever fabricated, so the list only names bugs that can actually be marked. A decision that resolves no bug file at all still ships, with a warning that no marker was written.

**The notes bullets.** Each bullet renders the bug's substance, never the bare internal ticket ID: the first sentence of the bug's own `Symptom` section, its public identifier where one has been assigned, and the fixed note that no workaround is available — bug files carry no machine-readable workaround field, so none is guessed. A bug with no `Symptom` text renders as an unresolved defect with that absence stated. Where the notes carry no `## Known Issues` heading at all, the section is appended rather than dropped.

**Why the two records land together.** The status stamp and the known-issues body are one write to one file. There is no intermediate state in which the status changed but the prose did not, which is why the caller's existing placeholder guard covers both halves without a second check.

**The marker is write-once and uncommitted.** `## Known Issue Carry Forward` is stamped onto each resolved bug file only where the field is absent or empty; a file that already carries a value is left exactly as it is, so a re-run never clobbers an earlier release's marker. The write lands under `projects/<name>/bugs/` — kanban process state, not a path inside the dev tree — so it is not part of the release commit, on the same reasoning as the `## Fixed In` writeback. A marker-write error is logged and the release continues: the notes already carry the record, and a missing marker costs ordering in the next bundle, not correctness.

**What reads it.** The discovery bundler partitions its item list so every item carrying a non-empty marker leads, each group in the order it arrived. It never writes the field, and it never inspects the version the field names — only whether a value is there. A marker whose value is blank is treated as unmarked and left in place rather than promoted or dropped, and a marker cannot make an item eligible that the pipeline's own status and cache checks did not already admit.

## The ship posture in full

The `[release] ship_posture` key decides how Steps 4c and 4d answer a matrix HALT. Under `always`, the value the shipped `kanban.cfg` sets, triggers 2, 3 and 8 ship instead of halting, and each leaves an `## Auto-Ship Event` in `release-state.md` and one line under the release notes' `## Known Issues`. Under `matrix`, they halt. The key, its project.cfg-over-kanban.cfg chain and what an unset value resolves to are `docs/OPERATIONS.md`, "Ship posture — shipping through a ship-policy stop." This section is the mechanism inside the release script.

**The read.** Step 4c opens by resolving the posture once, through `pp_ship_posture`, which applies the chain and always answers `matrix` or `always`. A resolver that is unavailable or fails reads as `matrix`. Under `always` the step prints:

```
  Ship posture:         always — triggers 2, 3, 8 ship and record what they would have stopped on
```

Under `matrix` it prints nothing, and nothing below prints a line or changes a value: the release's output, exit code, HALT file and `release-state.md` writes are exactly what they are without a posture.

**Step 4c — the pattern stop.** When the last three shipped releases are all `NON-FUNCTIONAL`, `matrix` HALTs on `cm-release.trigger-8.last-3-rcs-non-functional`. Under `always` the step instead files one bug naming the pattern, quoting the three releases and their statuses, through `pgai_agent_kanban.cm.ship_policy_bug_filer` — or cites the open bug that already records it. It then records an Auto-Ship Event carrying that bug and carries on to Step 4d. A filer that files nothing is narrated, and the event is recorded without a bug: a bug filer never stops a release.

*Which releases it reads.* The guard reads the dev tree's `release-notes/` through the shared reader, `pgai_agent_kanban.cm.notes_status_section non-functional-pattern`, and orders the notes files by semantic version. Two kinds of file are not shipped releases and are passed over:

- the active RC's own notes;
- any file whose `## Status` still shows `PENDING-RELEASE`.

Each remaining file's Status is its first visible value: HTML comments are removed, so the template's guidance comment above the value never hides it, and Markdown emphasis around the value is ignored. With fewer than three shipped releases the check passes. Its output ends with a `NON-FUNCTIONAL pattern window: a.md,b.md,c.md` line naming the three files it read.

*Passing the stop.* `--force` does not cover trigger 8; the stop is passed by acknowledgment instead. When the guard HALTs, it first records the window of three releases in `projects/<name>/release-state/non-functional-pattern-halted-window`. The operator's `unhalt.sh --project <name>` is the acknowledgment. The next run that reads the same three releases prints `Pattern already halted on this window (…) and the HALT was cleared — continuing.` and goes on to Step 4d. That run neither halts nor files a bug, under either posture. A newer `NON-FUNCTIONAL` release forms a new window, which HALTs again. A `--decide-only` run that reports the HALT records the window too, since CM then writes that HALT by hand; it is the one thing such a run writes. A window that cannot be written is narrated as a warning, and the HALT still fires. Until the record is fixed, the next run halts on the same window again.

**Step 4d — the matrix stops.** The matrix returns `HALT` on two rows only, and the script names the one that fired:

| Trigger | Condition | Error key |
|---|---|---|
| 2 | Systemic risk `high`, and the finding is not clear to ship | `cm-release.trigger-2.systemic-risk-high` |
| 3 | `ship-with-serious-concerns` with a large fix | `cm-release.trigger-3.serious-concerns-large-fix` |

A TESTER report problem halts under neither posture:

- **Verification did not run** — the TESTER task is `BLOCKED`, or `DONE` with no report. The TESTER task returns to `BACKLOG` once with its block cause, and the release exits 4 without shipping. A re-run while that task is still `BACKLOG`, `WORKING` or `WAITING` exits 4 again and writes nothing. Once it is `BLOCKED` or `WONT-DO` again, or `DONE` with no report, the release ships `NON-FUNCTIONAL` with "Verification did not run" under `## Known Issues` and one operator inbox entry.
- **Input the matrix cannot place** — a TESTER state it has no row for (`WORKING`, `WONT-DO`, a typo) before the RC's requeue is spent, TESTER values no row matches, or a TESTER-task lookup that failed. The release ships `KNOWN-BUGS` and files one bug quoting the state or values.

Under `matrix`, triggers 2 and 3 HALT, and `--force` passes them (`docs/operator-commands.md`, "cm-release --force"). Under `always`, they are shipped through instead: the decision becomes `SHIP-NON-FUNCTIONAL`, which stamps Status `NON-FUNCTIONAL`, and the event is recorded:

```
  Ship posture:         always — trigger 2 (cm-release.trigger-2.systemic-risk-high) ships NON-FUNCTIONAL instead of halting
  Ship decision:       SHIP-NON-FUNCTIONAL
[cm-release] Auto-Ship Event recorded for trigger 2 (appended to release-state.md after Step 12's field update).
```

**The Known Issues body after a trigger-2 or trigger-3 auto-ship.** `pgai_agent_kanban.cm.stop_bug_files` resolves the bugs behind the stop from the TESTER report: for trigger 2, every finding whose own `Systemic Risk` is `high`; for trigger 3, every finding whose own `Fix Effort` is `large`. Each finding's `Filed As` value is matched to a bug file, and one that resolves to no file is narrated and skipped. The bugs feed the same bullet renderer the known-issue ship uses, beneath the non-functional warning:

```
This release is shipped non-functional. Do not use in production. Fix expected in the next patch.
The findings behind this status are tracked for a fix in the next release:
- **<public id>** — <first sentence of the bug's Symptom> — No workaround available.
```

A bug with no public identifier renders as `- <symptom> (internal-only, not yet disclosed) — No workaround available.` With no bug resolved, the second line reads `The findings behind this status are tracked on the project's internal bug ledger.` and no bullets follow. Bugs named here are kept out of `## Bugs Skipped`. The `## Known Issue Carry Forward` marker stays exclusive to a `SHIP-KNOWN-ISSUE` decision; an auto-ship writes none.

**The release-notes line.** Every stop the posture shipped through adds one line, in the order the stops fired, to the top of the notes' `## Known Issues` body:

```
Auto-shipped under ship_posture=always (would have halted: trigger N — <error key>)
```

`pgai_agent_kanban.cm.auto_ship_notes` owns the wording and placement. The lines go ahead of whatever the section already says — the non-functional warning, a known-issue block, an author's own text — separated from it by one blank line. A body that says nothing (empty, or only `None` or `None.` around HTML comments) is replaced by the lines; a file with no `## Known Issues` heading gets the section appended at its end; and a line the section already carries is not added again, so a re-run leaves the file byte-identical.

Both notes paths place the lines before their commit: Step 4e, right after the status stamp on WRITER-authored notes, and Step 11a, on generated notes. They are placed whatever the Status, because a trigger-8 auto-ship can ship `FUNCTIONAL`. A notes file that cannot be updated is a warning naming the command that adds the lines by hand, never an exit: by that point the release has passed every gate.

**The Auto-Ship Event.** Events are recorded during Steps 4c and 4d but appended to `release-state.md` only in Step 12's post-write block, right after any `## Operator Override` event, through `pgai_agent_kanban/cm/write_rc_state.py auto-ship-event`. A release that clears the ship policy under `always` and then halts at a mechanical gate therefore leaves no event behind, because it did not ship. Each event is a block of its own, appended after everything already in the file, in the order the stops fired. An example, with placeholder values:

```
## Auto-Ship Event
Timestamp: 2026-10-06T04:12:33Z
Version: vX.Y.Z
Trigger: 8
Error Key: cm-release.trigger-8.last-3-rcs-non-functional
Ship Posture: always
TESTER Task: <tester-task-id>
Filed Bug: BUG-NNNN
```

The fields always appear in that order, one `Label: value` line each. `Filed Bug` appears only when a bug was filed or cited, which in practice means trigger 8. No existing byte of the file changes, so a second event is a second block and never overwrites the first.

Like `## Operator Override`, the event is a record only: no later release reads it back, and the release-state loader's `--validate` returns the same result for a file with appended events as for one without. The writer refuses an empty or multi-line value, a trigger that is not a positive whole number, and a `release-state.md` that does not exist. If the append fails, the release has already been tagged, so the script prints a warning carrying the exact `pgai_agent_kanban/cm/write_rc_state.py auto-ship-event` command that appends the event by hand, and the remaining steps run.

**Under `--decide-only`.** The posture branch runs the same way, with three differences: the bug filer is replaced by a narration of the bug a full run would file or cite; each event is narrated (`[cm-release] decide-only: a full run records an Auto-Ship Event for trigger N; nothing is written.`) rather than recorded; and the run ends after Step 4d, before any notes stamp. The triggers the posture shipped through appear in the decision line's `trigger=` field. The decider's output contract is `docs/operator-commands.md`, "cm-release --decide-only."

## Release hooks in full

Each phase runs at most one hook, the first found in three tiers, highest first:

- **(a) cfg** — the phase's key under `project.cfg [hooks]`: `cm_release_pre_squash_hook`, `cm_release_pre_tag_hook` or `cm_release_post_tag_hook`. A value beginning with `/` is absolute; anything else resolves against `dev_tree_path` from the same `project.cfg`, read from the RC branch.
- **(b) kanban-side** — `$KANBAN_ROOT/projects/<name>/hooks/cm-release-<phase>.sh`, outside the managed repository.
- **(c) in-repo** — `<dev_tree_path>/.pgai/hooks/cm-release-<phase>.sh`, committed in the project's own repository and read from the RC branch.

**An in-repo hook runs only when the project allows it.** Tier (c) is searched only when `project.cfg [hooks] allow_in_repo_hooks = true`. The key accepts `true` or `false` exactly and defaults to `false`: absent, blank or `false` leaves the in-repo hook unrun, so code committed in the repository runs with the release's environment and rights only when the project opts in. Any other value (`True`, `yes`, `on`) is refused on stderr with `project_paths.hook_flag.not_a_boolean`, naming the key, the value and the `project.cfg` path, and reads as `false`: the in-repo hook is not run and the release goes on. The refusal's remedy is a `sed` edit that writes `allow_in_repo_hooks = false`. The release log records the choice on the phase's resolution line. An allowed in-repo hook's line names its repository path, the RC branch and its git blob id, and when `cm/release.sh` runs it, its `running hook <name> (in-repo <path> on <rc_branch>, blob <id>)...` line repeats them. A hook found at tier (c) without the allowance is not run, not refused and not made executable: the note `(in-repo hook <path> found and not allowed: …)` ends whichever resolution line is printed — a resolved cfg or kanban-side hook's line, or `<phase> hook: none configured` — and a required phase that halts for want of a hook names the unallowed hook and the key in its HALT message.

**Kanban-side tiers are not affected by the key.** A hook configured at tier (a) or (b) resolves and runs exactly as configured, whatever `allow_in_repo_hooks` says, and a hook found there wins over any in-repo hook.

Which of a project's files belong in its repository's `.pgai/` folder and which in its project folder is stated once in `docs/OPERATIONS.md`, "What lives where: the repository's `.pgai/` folder and the project folder".

A cfg hook with an absolute path and a kanban-side hook are read from disk at phase time: a missing file logs `hook <name>: not present, skipping` and the release proceeds, and a non-executable one logs a warning and is skipped. A hook read from the RC branch that cannot run — not committed with git mode 100755, or a symlink that reaches no committed file — stops the release with a runnable fix.

The three phases exist because the work each enables can only be done meaningfully at that point:

- **pre-squash** — on the RC branch after verification, before the squash. Version-file bumps, manifest regeneration, CHANGELOG entries; its commits are on the RC and become part of what gets squashed. Blocking.
- **pre-tag** — after the squash and the fidelity gate, before `git tag`. Final consistency checks across the merged state, artifacts that depend on main being current. Blocking.
- **post-tag** — after the tag exists locally, before the best-effort push. Notifications, asset uploads, downstream triggers; the local release is already complete. Non-blocking.

Hook authors owe four things — exit 0 on success and non-zero on failure; **idempotence**, because CM may re-invoke a hook on an operator retry and re-running must not fail when the work is already done; speed, targeting sub-30-second runtime; and staying inside the project's own dev tree or kanban directory with no global side effects. A hook that mutates a sibling project's tree or hangs for minutes is a project defect, and the bug is filed against the project, not the framework.

The operator-facing reference — the three-tier resolution model, the always-printed resolution line, the `cm_release_<phase>_hook_required` fail-loud flag, and the hook environment contract shared by `cm/release.sh` and `ship-rc.sh` — is `docs/OPERATIONS.md`, "Release Lifecycle Hooks."

## HALT-AFTER in full

`HALT-AFTER` is the soft variant: the chain keeps running until a named event drains, then auto-promotes itself to a regular `HALT`. `HALT` stops the chain at the next wake firing; `HALT-AFTER` lets it keep firing until the drain condition is met, so use it to let in-flight work finish instead of freezing immediately. It does **not** gate wakes while draining — that is the whole point of the soft variant.

The file's contents are the event token. Six are supported.

| Token | Drains when |
|---|---|
| `rc` | The RC that was in flight at arm time ships (its version tags on main), regardless of whether a follow-on RC opens immediately |
| `pm` | No PM task in the project's queues is `WORKING`, `BACKLOG`, or `WAITING` |
| `coder` | No CODER task in the project's queues is `WORKING`, `BACKLOG`, or `WAITING` |
| `writer` | No WRITER task in the project's queues is `WORKING`, `BACKLOG`, or `WAITING` |
| `tester` | No TESTER task in the project's queues is `WORKING`, `BACKLOG`, or `WAITING` |
| `cm` | No CM task in the project's queues is `WORKING`, `BACKLOG`, or `WAITING` |

The role tokens count queued work, not just running work: a `BACKLOG` or
`WAITING` task of that role holds the drain open, so a role token never halts
the chain early on a momentary gap between two tasks. A task stuck `WAITING` on
a prerequisite that will never resolve holds it open too — remove the stuck task
to let the drain through.

`rc` means "the current RC": when the file is created (or first evaluated) holding it, the arm-time RC version is captured from `release-state.md` and recorded alongside the token as `rc:v0.40.0`. The drain compares the shipped version against that recorded one; it does **not** test for RC-idle. Back-to-back RCs do not defer it — if v0.40.0 was in flight at arm time and v0.40.1 opens the moment v0.40.0 tags, the sentinel still promotes on v0.40.0's ship, because that is the version the token bound to. With no RC in flight at arm time there is no version to bind, so arm `rc` only while the RC you want to halt after is actually in flight — or name the boundary directly with `halt-after.sh --until vX.Y.Z`, which writes the identical `rc:vX.Y.Z` token up front and can therefore name a version the project has not reached yet. `--until` is `rc` scope only; its flag surface and three refusals are `docs/operator-commands.md`, the halt-family section. The five role tokens are narrower: wait until the named role has no in-flight work.

The `rc:vX.Y.Z` drain is **monotonic and latching**. `pgai_agent_kanban.halt_after.drain` reads `## Last Released` and compares it with semver `>=`, not string equality, so the token drains as soon as its own version *or any later one* has shipped: captured at `rc:v0.44.2`, it drains when the field reads `v0.44.2`, `v0.44.3`, or higher. Drain evaluation does not always run in the narrow window between one version tagging and the next landing, and `>=` makes it immune to that race; the same semantics tolerate an absent or empty field on a project that has never shipped, returning False until a release populates it.

The file is parsed with `.strip().lower()`: whitespace stripped, token lowercased, an empty or whitespace-only file defaulting to `rc`, an unrecognized token logged as a warning and treated as absent — the chain continues and no promotion fires until the file holds a valid token. Use the exact lowercase spellings above.

When the drain condition is met **and the project's Active RC reads `none`**, the chain auto-promotes in the project: create the project's `HALT`, remove `HALT-AFTER`, append an audit entry to the project's `release-state.md`. The chain is then hard-halted exactly as if the operator had set `HALT` directly. When the project already has a `HALT`, the promotion changes nothing — `HALT-AFTER` stays armed and converts on the first evaluation after that `HALT` is cleared. HALT-AFTER is for one project: a `HALT-AFTER` at the kanban root is ignored — it drains nothing, the kanban never removes it, and the wake log warns once a batch. A drain satisfied while an RC is still open is latched and converts at RC close instead — that invariant, and CM's own ship-time spend of a version-pinned sentinel at Step 12c, are in the role file's "HALT-AFTER (soft halt)". The audit entry's shape:

```
## HALT Event
- Timestamp: 2026-05-29T01:23:45+00:00
- Trigger: HALT-AFTER rc:v0.39.6 auto-promotion
- Event drained: rc (until v0.39.6 shipped)
- Promoted: HALT-AFTER → HALT
```

`Trigger` names the token that was draining, verbatim — a version-pinned promotion reads `rc:v0.39.6`, not a bare `rc`. `Event drained` records the concrete condition that resolved, in one of three forms: `rc (until vX.Y.Z shipped)` for the versioned family, composed through the one shared "until vX.Y.Z" phrase the status bar and the arm confirmation also read, so none of the three can drift; `rc (Active RC cleared)` for a bare `rc`; and `<role> (no WORKING <ROLE> tasks found)` for the five role tokens. `Promoted` is always the literal `HALT-AFTER → HALT`.

The operator arm and resume walkthrough is `docs/OPERATIONS.md`, "HALT-AFTER — operator arm and resume."

## Push Lag Event

When the remote refuses a push the release makes after the tag (main, the tag, or the RC branch delete), the release still ships and appends one event to `release-state.md`:

```
## Push Lag Event
Timestamp: 2026-12-24T10:00:00Z
Version: vX.Y.Z
Remote: origin
RC Tip: <40-character commit>
Not On Remote:
  - ai_main (push failed)
  - refs/tags/ai_vX.Y.Z (push failed)
  - ai_rc/vX.Y.Z (still on origin; deletion failed)
Retry: <root>/scripts/cm/push-watchdog.sh --project <name>
```

Only what was refused is listed. `RC Tip` is the RC commit the release squashed, written only when the RC branch delete was refused and that commit is known. `scripts/cm/push-watchdog.sh` reads the event once the remote accepts: it pushes main and the tag, then deletes the listed RC branch, only while the branch's tip on the remote is the `RC Tip` commit or an ancestor of it, leased on that tip. A branch that gained a commit since is kept, and the watchdog logs it. An event without `RC Tip` is retried by name. One event is written per version.

The RC branch delete itself follows the same rule (Steps 10 and 11): the remote branch is deleted only at the squashed commit or an ancestor of it, and the local branch only at the squashed commit. Otherwise the remote branch is kept and the local one renamed to `unshipped/<rc branch>-<short sha>`, and one line and one operator inbox entry name the branch and its commit.

## The DEEP-VERIFY tier in full

Cold-build is the only lane that can see whether the shipped artefact builds on a stranger's machine, and a sweep rebuilds every image whether or not anything container-shaped changed. Hence the tier's rule:

> **Run the expensive gate when it can learn something; skip it, loudly, when it cannot.**

Both halves bind: re-confirming a tree already confirmed learns nothing, and a skip nobody records is indistinguishable from a pass.

**Shape.** Cold-build has left per-RC verification entirely — an RC runs the fast suites only and TESTER starts no container engine. `scripts/deep-verify.sh` is one generic mechanism with nothing built in: it runs the project's own deep-verify hook at the commit under test, records the verdict and files one bug per failed check (`docs/OPERATIONS.md`, "Project deep-verify hooks"). The kanban's own hook, `team/scripts/harness/deep-verify-hook.sh`, runs the setup matrix and then the cold-build lane; the kanban's repository carries it as the in-repo hook `.pgai/hooks/deep-verify.sh`, which runs that script of the checkout it is run in, and a project whose dev tree is the kanban's source uses it once `allow_in_repo_hooks = true` is set under `[hooks]` in that project's `project.cfg`. Every run that ran a hook appends one record to `$KANBAN_ROOT/projects/<name>/deep-verify-ledger.md`: timestamp, tree state exercised (version and commit), verdict, the hook and its arguments, the failed checks, partial reasons and notes. That ledger is append-only kanban process state, a sibling of `release-state.md`, never committed into a dev tree, read only through `scripts/lib/deep_verify_ledger.sh`.

**What the kanban's hook runs.** First, on every run, the setup matrix: `harness/setup-matrix-check.sh --deep-verify` installs the kanban from the tree under test in twelve throwaway setups (a space in every path, two installs side by side, no terminal, an old `python3`, an upgrade from the last public version, and others), runs the same probe list in each, and reports one check per setup, `setup-matrix/<cell>`. It calls no model and starts no container, so it needs no authorization; `--cell NAME` runs only the cells named and `--no-matrix` leaves it out, either making the run `partial`. Its cells and flags are `docs/operator-commands.md`, "setup-matrix-check".

Then the cold-build lane: `scripts/run-cold-build-tests.sh` collects the whole of `team/tests/cold/` as a directory rather than naming modules one at a time, so an expensive suite joins the tier by being dropped there. Six modules live in it:

| Module | What it exercises |
|---|---|
| `test_docker_cold_build.py` | The Dockerfile cold-build sweep: every flavor under every installed engine, no cache, base image force-repulled. |
| `test_docker_build_fixture.py` | `docker build` against each `docker/<flavor>/` Dockerfile, parametrized over every flavor the run selects (by default every flavor `team/config/container-images.txt` declares). |
| `test_dashboard_smoke_container.py` | The in-container dashboard smoke harness — `dashboard/create.sh --no-tmux` inside each built flavor image, asserting no pane's external command comes back missing. |
| `test_dashboard_operator_window.py` | Operator-window geometry and teardown, statically and again inside a live tmux session in a built image. |
| `test_container_shell_launcher.py` | The workspace-container launcher's own contract: flag validation, required-path failures, and which engine binary it resolves and execs. |
| `test_strangers_path_check_harness.py` | The stranger's-path harness (`harness/strangers-path-check.sh`) reads its commands from the shipped documents: a broken flag seeded into the documented install step, in a scratch copy of the Docker guide, makes the harness fail and cite the document and line the command came from. |

Every module that needs a real engine carries its own absence guard and emits a narrated skip when none answers, the same way the cold-build sweep does — a host without docker or podman records a conscious skip rather than a failure. The launcher module needs no such guard: it drives `container-shell.sh` against a stub engine placed first on `PATH` and asserts on the invocation the launcher assembles, so it starts nothing.

**The per-RC gated sweep runs none of them.** `run-unit-tests.sh` and `run-integration-tests.sh` do not reach `team/tests/cold/` with their pytest arguments, and both refuse — before collection — any module in the per-RC sweep set that invokes or probes a container engine, naming the file and pointing at this tier as the one lane entitled to do it. The guarantee that buys is about cost, not capability: an RC verified on a host with a working container engine builds no images, starts no containers, and costs the same wall clock as an RC verified on a host with no engine installed at all. Nothing is weakened by sitting in the tier — every assertion in the table above still runs, on the tier's own three triggers rather than on every pre-merge check.

**Verdicts** of a hook run are `passed`, `failed`, `partial` and `timed-out` (`docs/OPERATIONS.md`, "The four verdicts"). Each failed check files a bug into the project's `bugs/`, or cites the open bug already naming that check, and never touches whatever RC is open: the finding belongs to the loop, not to whichever RC happened to be open when the run fired. The kanban's hook maps core's "an unusable build blocks; an unavailable build environment does not" onto them: a pair that failed to build is the failed check `cold-build/<engine>/<flavor>`, a failing cold test is `cold-test/<test id>`, and a reason of the host — an engine absent, a registry unreachable, pytest missing — is a partial line, never a failure, so it files nothing and does not satisfy the pre-release check. Older records keep the cold-build lane's own verdicts as written: `built`, which still satisfies the pre-release check, and `failed-to-build` and `could-not-attempt`, which do not.

**Three triggers**, and no others — no per-RC mode, no diff-triggered mode:

| Trigger | Invocation | When it fires |
|---|---|---|
| **Scheduled** | `PGAI_CONTAINER_TIER=1 deep-verify.sh --scheduled` — one operator-written cron entry, no `--project`, fanning out over every active project; each project's hook gets its `project.cfg [hooks] deep_verify_scheduled_args` (`--image all` for the kanban's own) | Weekly, off-hours. Self-gating: a project with no hook costs one line, and nothing runs unless the clock is inside its off-hours window and this project's last ledger record is from a scheduled slot at least seven days back (a slot is one opening of the window, so a record stamped when last week's run ended still comes due at the same minute a week on). A ledger whose last record cannot be read is named with the reason and treated as never deep-verified. |
| **Pre-release** | `deep-verify-freshness-check.sh --project <name> --version <vX.Y.Z>` | A named promotion-playbook step before the public tag is pushed. A public tag never ships without a fresh green lane. |
| **On demand** | `PGAI_CONTAINER_TIER=1 deep-verify.sh --project <name> -- --image all`, alias `PGAI_CONTAINER_TIER=1 cold-build-now.sh --project <name> --image all` | Whenever an operator runs it from their own shell. |

Pre-release is a **check, not a run**: it reads the ledger, decides whether the record there still speaks for the version being promoted, writes nothing, and never starts the hook on the operator's behalf. The remedy for its refusal is the on-demand verb, printed with the authorization prefix and, after a bare `--`, the project's `deep_verify_scheduled_args`, so it runs as printed from the operator's shell.

**Scheduled and on-demand runs are the operator's.** The kanban's hook runs the container tier, which is operator-only: it runs the lane only with `PGAI_CONTAINER_TIER=1` in the invoking environment or `--operator-approved` after the `--`, and never inside an agent wake, CM's included. An unauthorized or in-wake call prints `DEEP-VERIFY-PARTIAL container tier not authorized` and one `SKIPPED` line keyed `container_tier.operator_only`, runs no lane, and the run is recorded `partial` — or `failed` when a setup-matrix cell failed — neither of which can satisfy the pre-release check. A run also needs an image selection (`--image NAME`, `--image all`, or the `kanban.cfg [release] container_images` default); with none it builds nothing and is recorded `partial` with `no image selected`, or `failed` when a setup-matrix cell failed. Every run and every skip is recorded in `logs/docker-use.log`, and `why.sh --details` shows the latest line. The flags, exit codes and log format are `docs/operator-commands.md`, "deep-verify, cold-build-now."

**The per-project switch.** Two `project.cfg [release]` keys govern the scheduled trigger alone; on-demand and pre-release ignore both, and both are read from `[release]` and no other section. `deep_verify` takes `weekly` (default) or `off`, with `true` and `false` accepted as aliases of those two words, and `off` costs nothing — no hook, no ledger write, one narration line, exit 0. `deep_verify_offhours_window` takes `HH:MM-HH:MM` in UTC, default `03:00-03:59`, falling back to that default when absent, blank, or malformed rather than refusing. Opt-out is deliberate: a lane enabled only when somebody remembers to enable it stops running. An alias is a recognized spelling, not a guess: a value outside the accepted set is never resolved into a guessed mode — the scheduled invocation refuses dual-channel and runs nothing. A key written outside `[release]` is invisible to the resolver, so `pp_deep_verify_mode` and `pp_deep_verify_offhours_window` look for it elsewhere in the file before falling back and warn on stderr, naming the section it was found in, `[release]`, the default applied, and the remedy — a warning, not a refusal.

**Freshness is a risk input, not bookkeeping.** A byte-identical tree can stop building because something upstream moved — an image tag retagged, a package pulled — so a green from eleven days ago is a materially weaker claim about today's tree than one from this morning. Every TESTER report therefore carries a mandatory `## Deep-Verify Freshness` line naming when the lane last ran, against what tree state, with what result, including "never run" and "the last result was red"; it states the fact without re-deriving the verdict, and the fact alone moves neither the recommendation nor systemic risk. The pre-release check enforces it: a record satisfies promotion only when it is `passed` (or an older `built`), for exactly the version being promoted, and no older than `PGAI_DEEP_VERIFY_FRESHNESS_WINDOW_DAYS` (default 7, matching the weekly cadence). Anything else refuses, and silence refuses loudest — never-run never buys a promotion.

**No silent skips.** Wherever the lane did not run, whatever would have reported it says so instead: the freshness line whatever its content, the scheduled invocation naming the project it skipped and why (including the next due time when a week simply has not passed), the pre-release check naming the condition that failed. Nothing in this tier may imply a green lane that did not run.

Flags for all three verbs and the walkthrough for each refusal: `docs/operator-commands.md` and `docs/promotion-playbook.md`.

## Bundled item status promotion in full

Every bug and priority item moves `open -> running -> done`. The bundler in `scripts/lib/discovery.sh` writes `open -> running` when it generates a bundle file; `cm/release.sh` writes `running -> done` as the last release-state mutation on its success path, closing the lifecycle invariant. Items at any other value are skipped.

By then the squash commit exists, the fidelity gate has passed, the RC branch is deleted, `release-state.md` is cleared, and the tag has been created locally. The script finds the RC's bundle file in the project's `requirements/` by glob (`<active-rc>-*.md`, the first match in code-point order), reads its `## Bundled Items` section, and for each absolute path at `running` asks whether some `DONE` task of the version's newest attempt (a ticket of an attempt that was canceled and planned again does not count) names in its README that item's `BUG-NNNN` / `PRIORITY-NNNN` identifier — only then does it rewrite `## Status` from `running` to `done`. Closing an item is a claim its fix shipped, so an item with no such reference (a withdrawn fix ticket, or one that never reached `DONE`) stays `running` and is named in the post-ship report as carried rather than closed. The release notes and `CHANGELOG.md` apply the same rule: a carried item is not listed in the notes, under any section. The next discovery pass converts each carried item to `needs-operator` with an operator-inbox question, and answering that question returns the item to `open` for bundling (`docs/OPERATIONS.md`, "Carried items become needs-operator"). Missing files are logged and skipped, no other field is touched, and the bundle requirements file's own `## Status` promotes to `done` regardless of how many items were carried — the release still ships. No matching bundle file means a warning and everything left at `running`, recoverable by an operator-run migration script.

Because the promotion is last and the script runs under `set -euo pipefail`, a non-zero exit means no status was updated and an exit 0 means every item reached `done` or was logged as skipped or carried — the exit code is authoritative, and CM verifies nothing by hand. The `[Step 13c]` block in stdout, ending in `Bundled items: N promoted, M skipped (not running), K missing, J carried (unfixed)`, confirms the lifecycle closed cleanly and states the carried count.

## The integration test level in full

**The slow tier.** A test marked `@pytest.mark.slow` (registered in `team/pyproject.toml`) is too costly for every release candidate's gated run. Both gated runners deselect it by default with `-m "not quarantine and not slow"`. `run-integration-tests.sh --full` runs it (`-m "not quarantine"`), and `run-integration-tests.sh --count` collects only and prints how many tests a run would select. A `--full` result and a default result never reuse each other's green-ledger record.

**The three levels.** `[testing] integration_tests` in the project's `project.cfg` sets how much of the integration suite the gated run includes:

| Level | What runs |
|---|---|
| `off` | Unit tests only; the integration suite is not run and its worker goes to the unit suite. |
| `standard` | The default. The integration suite without the slow tier — the every-RC run. |
| `full` | Everything, the slow tier included — the level for the verification before a public tag ([promotion-playbook.md](promotion-playbook.md), step 0a). |

An absent key reads `standard` silently; any other value, or an unreadable `project.cfg`, reads `standard` with one warning line. `run-gated-suites.sh` takes the first that is set: `--integration off|standard|full`, then `PGAI_INTEGRATION_TESTS`, then the project's key, then `standard`. The wake exports `PGAI_INTEGRATION_TESTS` to every dispatch, and a TESTER's prompt names the level. `set-integration-tests.sh` reads and sets the key (`docs/operator-commands.md`).

**The level record.** Every `run-gated-suites.sh` run writes one line, `<level> <not-run count>`, to `integration.level` in its output directory, and, when `PGAI_TASKS_DIR` and `PGAI_TASK_ID` name an existing task folder, to its `artifacts/integration-level.txt`. The count is `0` at `full`, the tests the run deselected for the slow tier at `standard`, and the whole integration suite, slow tier included, at `off`; it reads `unknown` when it cannot be taken. The run's closing summary prints the matching `Integration tests: level ...` line before `Gated suites: ...`.

**The per-RC record.** At Step 13d, `cm/release.sh` reads the level the TESTER verified at from the first of these that reads:

1. the TESTER task's `artifacts/integration-level.txt`;
2. the TESTER report's `## Integration Tests` field, `<level>; <N|unknown> not run`;
3. neither: `not reported`.

It records `integration_tests` in the per-RC JSON, `projects/<name>/release-state/<version>.json` — for example `{"level": "standard", "not_run": 69}` — with `not_run` `null` when the count is `unknown` or nothing was reported. The closing summary prints one of these lines (example values):

```
  - Verification: integration tests at level standard, 69 not run.
  - Verification: integration tests not reported.
```

**Reporting only.** No level, and no suite a level left out, refuses a release, a merge, a ship decision or a dispatch. The ship-policy matrix, the release-notes status and the exit codes never read the record, nothing is written to the release notes or `release-state.md`, and an unreadable source reads as the next one down.

## The post-release archive in full

**It is the last step of release finalize.** Step 16c runs after the `## Fixed In` stamp (Step 16b) and before the closing "Local release preparation complete" summary. It moves the released project's finished items beyond `[archive] archive_count` into `$KANBAN_ROOT/archive/<project>/`, for that project only. The helper is `_cm_release_archive_finished_items` in `scripts/lib/cm/release_archive.sh`. It calls the same `run_archive` function as `scripts/archive.sh` and `POST /operations/archive`, passing the kanban root explicitly so the run can act only on that root.

**It is quality class: a failure is logged and the release completes.** Whatever the archive does — moves items, finds nothing to move, is skipped, or stops at a failing item — the release finishes with the exit status it would have had without the step. Step 16c writes no HALT, changes no exit code, and writes no `release-state.md` field. A run that did not finish is narrated and runs again at the next release's Step 16c, or on demand through `scripts/archive.sh --project <name>`.

**It runs only once the RC is closed.** Three conditions must all hold: the local RC branch is gone, `release-state.md` reads `## Active RC` `none`, and `## Last Released` is at or above the version being released (compared as semver), since the release raises that field and never lowers it. If any one fails, or the state cannot be read, nothing is archived and the step says why. The RC's own tasks only count as finished once the release has closed it.

**It is skipped on a cancelled RC.** `cm/cancel-rc.sh` and `unwind-rc.sh` never reach release finalize, so a cancelled RC archives nothing and leaves `archive/<name>/` as it was.

**Inside CM's wake it works under the chain's own repo lock.** The archive works under the project's repo lock, which the wake chain holds for its whole run on that project. A release run inside CM's wake therefore reaches Step 16c with the lock already held by its own chain. Step 16c passes `--accept-chain-lock` to `run_archive`, so the archive checks the lock's recorded holder pid. When that pid is the archive's own process or one of its ancestors, the hold is the release's own chain: the archive, and the legacy requirements migration that follows it, run under that hold without taking or releasing the lock, and the chain's lock record is left as it was. A release run from a shell outside any wake finds the lock free and takes it itself.

**It is skipped whenever the recorded holder is not one of its own process ancestors.** Examples: a wake chain working the project while the release runs from a shell, an operator's `scripts/archive.sh` run, a `POST /operations/archive` call, or the release's own chain when the release was started outside that chain's process tree (through `scripts/run-detached.sh`, for example), which the ancestry check cannot recognize. The archive reports `archive.repo_lock_busy` with the holder's four provenance fields, moves nothing, and exits 3. It also skips when it cannot read its own process ancestry, because the check answers "not this chain" rather than guess. Either way the release completes. `scripts/archive.sh` and `POST /operations/archive` never pass the flag, so they skip whenever any other process holds the lock.

Every line the archive prints is prefixed `[Step 16c] [archive] `. Step 16c then closes with one of these lines:

| Archive result | Closing line |
|---|---|
| Finished (exit 0), items moved or none to move | `[Step 16c] Archive finished for <project>.` |
| RC not closed (not run) | `[Step 16c] WARNING: the RC is not closed (...) -- nothing archived; release continues.` |
| Repo lock held by a holder that is not the archive's own ancestor (exit 3) | `[Step 16c] WARNING: archive skipped for <project>: the project's repo lock is held by holder=<holder> pid=<pid> op=<op> task=<task> (as the lock records it), and that pid is not the archive's own process or one of its ancestors (...); nothing moved; release continues.` |
| Refused (exit 1) | `[Step 16c] WARNING: archive refused for <project> (exit 1; ...); nothing moved; release continues.` |
| Stopped at a failing item (exit 2, or any other code) | `[Step 16c] WARNING: archive exited <N> for <project> (...); items moved before the failure are in the ledger; release continues.` |

Each WARNING line ends with the on-demand command. What the archive selects, its layout, the ledger and restore are in `docs/OPERATIONS.md`, "Archive — finished work out of the live project."

## Re-entry, the close marker and the exit codes in full

`cm/release.sh` and `cm/open-rc.sh` both finish an interrupted run when they are simply run again — a kill, a crash, a lost host. Re-entry acts only on the state an interrupted run left behind; with nothing to resume, every output and exit is that of a first run. `--detailed-exit` gives a scripted caller, such as the wake's scripted CM path, distinct codes for the stops it must tell apart; agents never pass it. `cm/release.sh`, `ship-rc.sh`, `cm/cancel-rc.sh` and `unwind-rc.sh` each hold the project's release lock, `locks/release-<project>.lock`, from before their first git step until they exit, so no two of them change one project's branches at once; a command that waited reads the branches, tag and `release-state.md` after it has the lock, and one still refused after `[wake] lock_wait_seconds` exits 1 (`cm-release.release-lock-busy`, or `<verb>.release_lock_busy` for the three Python verbs) with nothing changed (`docs/OPERATIONS.md`, "Repo lock and contention"). The `--help` text of each script is the authority on its codes, and `docs/blocking-site-census.md` carries each refusal below — the close's Active RC mismatch, the two `--detailed-exit` codes, the approval-gate refusal and the two diagnosis-session refusals — under its own row.

### Release re-entry

Before the tag, the RC branch still exists, so a re-run takes the ordinary path, with one check before the squash (Step 6): a commit on the prefixed main branch and not on the RC branch whose subject is `Release <version>` and whose tree is identical to the RC branch's as it is now is the interrupted run's own squash, so Steps 6 and 7 are logged as already complete and nothing is merged or committed. A commit on main's first-parent line and not on the RC branch whose subject is none of the six a release writes (`Release`, the release notes, their polish, `CHANGELOG.md`, `VERSION` and the `README.md` reference) is one the release did not make. With none, a later failure rolls main back to the squash commit's parent; with one, it rolls main back no further than main's head as Step 6 found it. The fidelity gate is skipped only on such a resume, when Step 6 found the interrupted run's squash with the RC branch's present tree, and then only when nothing those commits changed is left on main — each path they touch is as on the RC branch, or as just before the oldest of them; anything left stops with trigger 11, as on a first run. A squash the run makes itself is always compared. An RC that changed since the interrupted run (a commit gained, a feature taken back, a file renamed) no longer matches that tree: when main is ahead of the RC branch, Step 6 first takes the interrupted run's commits off main by the rule `cm/cancel-rc.sh` applies, with one line naming the commit main was at and the commit it goes back to, and the RC is squashed as it is now onto main as it was before the interrupted run, once. A commit the release did not make keeps them on main with one WARNING, and the gate then stops with trigger 11. When the version's tag already holds them — the interrupted run made the tag — main and the tag stay and the release stops with trigger 5b, naming the tag and `git tag -d`; once the tag is deleted, the next run ships the RC as it is. After the tag, Step 11 has deleted the RC branch, and Step 2 of the preflight would stop on "no RC branch". Just before that stop, `cm_release_resume_close` (`scripts/lib/cm/release_resume.sh`) checks whether the release is **resumable** — the re-run is the same command, `scripts/cm/release.sh --project <name>`. A run killed after the tag and before Step 11 leaves the RC branch in place; when Step 2 finds it, `cm_release_resume_tagged_rc` takes the RC as already tagged when the tag and the tree say so, whichever of `cm/release.sh` and `ship-rc.sh` made the tag: its tag is at the head of the prefixed main branch, and main holds the RC's own `Release <version>` commit with the RC branch's tree as it is now (the Step 6 test above). A missing close marker (`ship-rc.sh` writes none) is written fresh, with no finished step. The run then prints one line, checks out main and continues through `cm_release_resume_close`: no pre-tag step runs, no release file is committed and main never moves back. When either does not hold, the ordinary path runs, so an RC that changed since stops at Step 6 with trigger 5b and the tag stays on main.

- no local `<prefix>rc/*` branch, or an RC branch already tagged as above;
- a close marker, `projects/<name>/release-state/<version>.closing`, whose version's tag `<prefix><version>` exists and points at the head of the prefixed main branch. The resume picks the marker that passes this test; markers of other versions are named in one stderr NOTE and left alone, and two markers whose tags both sit at main's head are a stderr NOTE naming them, then the stop;
- `## Active RC` reads that version or `none`.

A resumable release prints `[cm-release] resuming the close of <version>`, takes the version from the marker's file name, restores the state the marker saved, and runs only the post-tag steps the marker does not list as finished, in their usual order (`cm_release_close_steps` in `scripts/lib/cm/release_close.sh` names them). The closing summary removes the marker and the run exits 0, with the same tag, main, release-state fields, records and metrics an uninterrupted run leaves.

Anything else takes the stop as before: a tag that is absent or not at main's head, no marker, or a marker that cannot be read (one stderr WARNING first). A marker whose version's tag exists but is not at main's head can never be resumed, so before the stop it gets one operator inbox entry naming the version, the finished steps and the steps not done, and a stderr NOTE; the marker records the entry, so it is written once per marker. A `--decide-only` run never resumes and writes nothing.

**Uncommitted changes in the dev tree are set aside.** Just before Step 4a checks out the RC branch, staged and unstaged changes to tracked files go into a git stash whose message names the project and the version (`scripts/lib/cm/release_set_aside.sh`), with one line naming it; `release-notes/<version>.md`, untracked files and a `--decide-only` run are left alone. On every exit, after any rollback, the stash is put back with one line, so the release neither ships nor deletes the changes and its exit status is the same as in a clean tree. The stash is found by its message, so the next run of a version puts back a stash a killed run left, and a stash of the operator's own is never touched. A stash that does not apply to the tree the release leaves is kept, its conflict cleared from the tree, and one operator inbox entry names its commit and the `git stash apply` command that applies it.

An ignored file is never in that stash, and git writes over one without a word when a branch tracks a file in its place. So before the release checks out the RC branch, each ignored file of the dev tree that the RC branch or main tracks a file in the place of (an ignored folder counts file by file) is copied under the dev tree's git folder, in `kept-ignored-files/` (`pgai_agent_kanban.cm.ignored_files`). On every exit, after any rollback, a file that is gone is put back with one line, the copy of an unchanged file is removed, and the copy of a file the release replaced is kept in a folder named for the time, with one line naming it in a form that can be pasted into a shell. `open-rc.sh`, `ship-rc.sh`, `cancel-rc.sh` and `unwind-rc.sh` keep ignored files the same way, and the next of these commands settles a copy a killed run left. None of it stops a command or changes its exit status: a copy that cannot be made is one WARNING, a run with no such file prints nothing and makes no folder, and `--decide-only` copies nothing.

**Nothing is applied twice.** Each step that appends or decrements — the Auto-Resolve Event, the Operator Override event, the Auto-Ship Events, the unverified-ship inbox entry, the campaign spend, and the Push Lag Event — first looks for its own record and does nothing when it is there. A step killed after its effect and before the marker recorded it therefore runs again harmlessly. When the interrupted run removed the `DEFER-LOW-BUGS` campaign file but recorded no spend, the resume writes back the text the marker saved, so the spend happens once.

**Step 12 refuses another version's RC.** Step 12 writes `release-state.md` only while `## Active RC` reads the releasing version or `none`; the resume checks the same before any step runs. Any other version refuses with `cm-release.close-active-rc-mismatch`: exit 1 (with or without `--detailed-exit`, since it is not a HALT), one operator inbox entry naming the marker, no HALT file, and no other file changed, so the marker still lists what finished. Clear the conflict and run the release again.

**`ship-rc` refuses another version's RC too.** While `## Active RC` names a different version, `scripts/ship-rc.sh` and `POST /operations/ship-rc` refuse with `ship_rc.active_rc_mismatch`, naming both versions, before any branch, tag or state file changes; `--dry-run` reports the same refusal. Shipping would otherwise reset the RC fields to `none` and leave the open RC with no record. Ship or cancel the open RC first, or delete the leftover RC branch. An Active RC of `none` or of the version being shipped goes ahead.

### The close marker

`projects/<name>/release-state/<version>.closing` is JSON, read and written only by `pgai_agent_kanban.cm.close_marker`, whose docstring carries the layout. Every write is atomic: a killed write leaves the previous complete marker, or none. It shares `release-state/` with the per-RC `<version>.json` records but never matches their glob.

**What it holds.** What the post-tag steps would otherwise read from the release's memory: the verification and ship-posture results, the TESTER task id, the auto-resolve log, the Operator Override and Auto-Ship events, the campaign file's text, the fidelity-gate and step outcomes the closing summary reads, the running-bug snapshot once Step 13c has taken it, and the post-tag steps finished, in the order they ended.

**Its lifetime.**

| When | What happens |
|---|---|
| Just before `git tag`, once every pre-tag stop has passed (or where a re-run reports the tag already at main) | Written fresh: an empty finished list, no snapshot. A failed `git tag` removes it again, so a release stopped before the tag leaves none |
| A re-run that finds the RC tagged at main's head with no marker (`ship-rc.sh` made the tag) | Written fresh: an empty finished list and no saved values |
| As each post-tag step ends | The step is added to the finished list; Step 13c saves the bug snapshot before promoting anything |
| After the closing summary's last line | Removed, just before `exit 0` |
| A HALT after the tag | Left in place |

A write that fails is one stderr WARNING naming the marker; it never fails the release.

**What OVERWATCH does with it.** OVERWATCH's stale-Active-RC check (row 3 of `scripts/lib/overwatch-checks/README.md`) resets `## Active RC` to `none` when the version's tag exists and its RC branch does not. A marker for that version means the close is unfinished, so the check first looks up the CM release task for the version (`CM-*-release-X-Y-Z` for `vX.Y.Z`, in the project's `tasks/` and in its archive):

- **The task is open** — any state but `DONE` or `WONT-DO`, or one that cannot be read. The check leaves the RC alone: no reset, no inbox entry, no action row, one stderr narration.
- **Nobody will finish the close** — every match `DONE` or `WONT-DO`, archived, or no such task. The check writes one operator inbox entry naming the marker (later passes over the same marker reuse it), then resets as it does without a marker.

It leaves the marker in place. A reset to `none` keeps the release resumable while the tag is at main's head: the next `release.sh` run finishes the close. A marker whose tag is not at main's head (main has moved on) gets, whatever `## Active RC` reads, the same once-per-marker inbox entry the release writes, naming the steps not done, in place of the entry above; that is the only case in which the check reads the marker's contents. Under `--dry-run` with a marker present the check writes nothing.

### Open-RC re-entry

An open is **resumable** when `## Active RC` names the version given and `## RC Opened By Task` names the task id given; with no task id, the script's default, `cm/open-rc.sh (manual)`, must match. Re-run with the same arguments:

```bash
scripts/cm/open-rc.sh --project my-app v1.5.0 CM-YYYYMMDD-NNN-open-rc   # example project, version and task id
```

The run prints `[cm-open-rc] resuming the open of <version> (RC Opened By Task: <task-id>)` and runs every step a first open runs, except that it:

- passes the local and remote branch-exists refusals for that version's branch (the tag and version guards still apply);
- rewrites `release-state.md` with the `## RC Opened At` it already holds;
- keeps and checks out an existing local RC branch rather than cutting it again;
- skips the measured-pace refresh when the kept branch already carries its commit;
- keeps an `in_progress` per-RC record for the version byte for byte, attempt included;
- does not push a remote branch already at the local branch's commit.

It then exits 0, as a first open does. A failed resumed run rolls back only what it created: a branch, remote branch or record that existed at run start is kept, and `release-state.md`'s fields go back to their content at run start, every block appended to the file since kept. Any other Active RC — another version, another task id — still refuses with `cm-open-rc.active-rc-exists`. The helper is `scripts/lib/cm/open_rc_resume.sh`.

### Exit codes

`cm/release.sh`:

| Exit | Without `--detailed-exit` | With `--detailed-exit` |
|---|---|---|
| 0 | Released (a push lag included), or `--help`; under `--decide-only`, a `SHIP-*` decision | The same |
| 1 | A HALT, a pre-condition error or a git failure; under `--decide-only`, no decision reached; the diagnosis-session refusal; the close's Active RC mismatch; the approval-gate refusal; the release lock still held after `lock_wait_seconds` | The same, except that a HALT exits 7 and the approval-gate refusal 9 |
| 3 | `--decide-only`: the decision is HALT | The same |
| 4 | Not shipped yet: verification requeued, or still pending | The same |
| 5 | Not shipped: squash conflict, RC cancelled and its cargo rebundled. When the cancel is not allowed, the trigger-5 HALT exits 1 instead. Also: the release task this run is for (`PGAI_CM_SCRIPTED_RELEASE_TASK`, else `PGAI_TASK_ID`, a `CM-*` task) names a `## Release Version` that is not the Active RC and is not released; nothing changes and the task is set `WONT-DO` | The same; that HALT exits 7 |
| 6 | Not shipped: the release tag is already on the remote. Also: the release task this run is for names a `## Release Version` that is already released (its tag exists) while another release is open (the Active RC names another version), or while none is open (Active RC `none` and no RC branch, checked at Step 2 after an interrupted close is resumed); nothing changes and the task closes `DONE` | The same |
| 7 | Not used | A HALT. The HALT file, the `release-state.md` HALT Event and the operator inbox entry are written as for 1 |
| 9 | Not used | Refused before the squash: the RC's approval gate (its current cut's HUMAN-APPROVE task) is not `DONE` (`cm-release.approval-gate-not-done`). Nothing is written but the refusal-ledger record; under `--decide-only` the refusal exits 1 |

`cm/open-rc.sh`:

| Exit | Without `--detailed-exit` | With `--detailed-exit` |
|---|---|---|
| 0 | Opened (first or resumed), or `--help` | The same |
| 1 | A validation failure, a pre-condition error or a mid-sequence git error (rollback attempted); another RC already open (`cm-open-rc.active-rc-exists`); the diagnosis-session refusal | The same, except that another open RC exits 8 |
| 8 | Not used | Another RC is already open: Active RC names a version this run cannot resume. The refusal is recorded in the project's `refusal-ledger.md`; nothing else was changed |

The flag changes only the code and the `open-rc.sh` rollback line that names it (`--- scripts/cm/open-rc.sh FAILED (exit 8)` in place of `(exit 1)`): every other line printed and every file written is the same as without it.

### The diagnosis-session refusal

A session started with `PGAI_CM_DIAGNOSIS=1` is looking into a run the wake already made, and a second run would write over it. Both scripts therefore refuse before they read or write any project or repository state, and exit 1 with or without `--detailed-exit`. The error key is `cm-release.diagnosis-session-refused` or `cm-open-rc.diagnosis-session-refused`, printed on stderr only. The message names the task's own operation log, `$KANBAN_ROOT/projects/<project>/tasks/<task id>/logs/release.log` or `logs/open-rc.log` for the session's `PGAI_TASK_ID`, where the wake's scripted run wrote every command's output, and the remedy prints that file (`tail -n 200`). Without both a project (`--project`, else `PGAI_PROJECT_NAME`) and `PGAI_TASK_ID`, the remedy prints the newest such log of the project's tasks, or of every project's tasks when no project is known.

`--help` still runs for both, and so does `release.sh --decide-only`, which writes nothing.

## The scripted CM path in full

With `kanban.cfg [release] scripted_cm = true`, the wake runs a CM task's script itself instead of dispatching the CM agent, and dispatches the agent only to diagnose a run whose exit it does not record. The key, what a scripted task records and the switch-on order are in `docs/OPERATIONS.md`, "CM by script: `[release] scripted_cm`". The code is `scripts/lib/wake_cm_scripted.sh` (marking, and the run inside the dispatch) and `pgai_agent_kanban.cm.scripted_run` (commands, log, outcome); the module's docstring is the authority on the outcome table below.

### Which tasks are scripted

A task is a **scripted operation** when all three hold:

- `## Role` is CM, dispatched to the `cm` subagent;
- a `## Constraints` line names `cm_operation: open-rc` or `cm_operation: release`;
- `## Workflow Type` is `release` or absent.

`cancel-rc`, `open-doc`, `finalize` and CM tasks of any other workflow type stay agent-run. While the project has a `HALT-AFTER` file, no task is marked (one at the kanban root is ignored) and a scripted operation goes to the agent, exactly as with the key off. The batch log carries one line when a task is marked and one when a `HALT-AFTER` keeps it unmarked.

### The commands

The wake runs the commands in the task's dispatch body in place of the provider. They run inside the same watchdog and time budget, under the repo lock the chain already holds, and in the task environment (`PGAI_TASK_ID`, `PGAI_AGENT_WAKE_ACTIVE=1`, the CM git boundary). Paths are absolute, so the working directory does not matter. Arguments in this order:

```text
open-rc:  <kanban root>/scripts/cm/open-rc.sh --project <project> --detailed-exit <version> <task id>

release:  <kanban root>/scripts/deep-verify-freshness-check.sh --project <project> --version <version>
              (only when the project pushes: project.cfg [project] push_to_remote
               absent, blank or anything but false; and first)
          <kanban root>/scripts/cm/release.sh --project <project> --detailed-exit
```

`<version>` is the task README's `## Release Version`; a release task without one uses `release-state.md`'s `## Active RC`. The freshness check's result goes into the Summary. It never stops the release or changes the outcome, and its exit code is not the run's. To print a task's commands without running them, use `python3 "$KANBAN_ROOT/pgai_agent_kanban/cm/scripted_run.py" commands --kanban-root "$KANBAN_ROOT" --project <project> --task-id <task id> --operation release` (or `open-rc`).

### The log and its rotation

Every command's stdout and stderr go to the task's `logs/open-rc.log` or `logs/release.log`. Each command is framed by a `[scripted-run] $ <command>` line before it and a `[scripted-run] <name> exit=<n>` line after it. Before a run, an earlier log is renamed `<name>.previous-RUN-<n>`, using the first free `n` from 1, the same way the wake rotates `artifacts/report.md`. Nothing is overwritten. `logs/progress.log` gets a start line, one line per command, an exit line and an outcome line. The wake's own lines about the run go to the batch log.

### What each exit leaves

The outcome is read from the operation script's exit code (`--detailed-exit` codes, "Exit codes" above):

| Exit | Outcome |
|---|---|
| 0 | `DONE`: the RC branch opened, or the release tagged. |
| 6 | `DONE`: the tag is already on the remote and nothing changed locally. The Summary names the operator inbox entry. For a task whose version is already released while another release is open, or while none is open, the Summary carries the log's `[cm-release] Leftover release task:` sentence instead. |
| 4 | `WAITING`, which `release.sh` set when it requeued verification. The wake confirms the state; it does not set it. |
| 5 | `WONT-DO`, which `release.sh` set when the squash conflicted and the RC was cancelled and rebundled, or when the task's version is neither released nor the open release (the Summary then carries the log's `[cm-release] Leftover release task:` sentence). Confirmed, not set. |
| 7 | A release HALT. The task is `BLOCKED` with Needs Human `yes` and Blocked By Agent `HUMAN`. Blockers carries the error key, message and remedy from the project `HALT` file, or from the log's HALT block when the file carries none. The Block Record is `agent_unclassified` with owner CM. The inbox entry the HALT wrote is the operator's notice, and Next Recommended Step names the remedy and the unhalt command. Finalize never reclassifies this block as transient, so a HALT is never retried. |
| 9 | `release.sh` refused at the approval gate: the RC's HUMAN-APPROVE task is not `DONE`, and nothing was changed. The task is `BLOCKED` with Needs Human `yes` and Blocked By Agent `HUMAN`. Blockers carries the error key, message and remedy of the refusal from the log. The Block Record is `agent_unclassified` with owner CM. No HALT file or inbox entry is written. Next Recommended Step is the remedy word for word: approve the gate with `close.sh`, then return this task to the queue with `reset.sh` and the wake releases, or cancel the RC ("The approval gate's dashboard surfaces" above). |
| 124 | The watchdog stopped the run. The wake's timeout path records the state and no agent runs (`docs/OPERATIONS.md`, "When the wake's time budget stops a task"). A later dispatch picks up where the run stopped through the scripts' re-entry ("Re-entry, the close marker and the exit codes in full" above). |
| any other | A diagnosis dispatch (below). This covers 1, 2, `open-rc.sh`'s 8 (another RC is open), 126, and 127 for a missing script. It also covers a 4 or 5 that finds the task not `WAITING` or `WONT-DO`. |

A recorded outcome (0, 4, 5, 6, 7, 9) writes State, Needs Human, Summary, Blockers and the Block Record through the status writer. It writes Artifacts, Next Recommended Step and `## Model` directly, as an agent would. In the dispatch ledger, the `returned` record carries the script's exit code, and the `dispatched` record's session id is corrected to `null` because no provider session ran.

### The diagnosis dispatch

On any other exit, the wake dispatches the CM agent in the same dispatch body and within the remaining budget:

- `## Model` is stamped with the resolved model.
- The prompt is the ordinary CM task prompt with the diagnosis reminder, which says no operation script is run and the diagnosis is done once the state the role file gives the exit is written with its cause, plus one paragraph. That paragraph names the command, the exit code and the log, and tells the agent to read the log, record the task's state with the cause in `## Summary`, and not run `open-rc.sh` or `release.sh`.
- The agent runs with `PGAI_CM_DIAGNOSIS=1` exported for that call alone. Both scripts refuse under it ("The diagnosis-session refusal" above), so a diagnosis agent records state and never re-runs the operation.

The agent's usage merges into `tokens.json` as a second `dispatches` entry after the script's entry. The top-level `provider` becomes the real provider and `invocations` becomes 2. Whatever block the agent leaves is never reclassified as transient either.
