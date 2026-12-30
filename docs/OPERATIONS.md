# OPERATIONS — Operator Walkthrough

<!--
Audience: the human operator running a pgai-agent-kanban install.

This file is NOT part of the agent read order defined in team/SOP-core.md
under "Required Read Order For Assigned Work." Chain agents (PO, PM,
CODER, WRITER, TESTER, CM) do not read this file; their contract lives
in team/SOP-core.md, team/DIRECTIVES.md, and team/roles/<ROLE>.md.

Operators read this file. It collects operator-facing walkthroughs,
recovery procedures, and dashboard/metrics tours; the agent-facing
contract stays in the files named above.
-->

This document is the operator-facing companion to `team/SOP-core.md`
and the per-role files. It collects the walkthroughs, recovery
procedures, and dashboard/metrics tours a human at the keyboard needs
to run the kanban. Agent-facing contracts remain outside this file:
task states and role swim lanes in `team/SOP-core.md`; workflow types
in `team/roles/PM.md`; ship policy in `team/roles/CM.md`; the autonomy
criterion in `team/roles/TESTER.md`.

For the four SPLIT sections that live in both files, each side carries
a one-line pointer to the other. That is the only permitted overlap.

## Filing a Document Brief

A **document brief** is a requirements file that drives the `document` workflow, the plugin at `team/workflows/document/` (its pipeline is `pipeline.yaml` there). It is the operator's entry point for producing standalone documents — from short creative pieces to long-form structured documents (whitepapers, README sets, SOPs, runbooks) — through the same discovery pipeline that handles release and feature requirements.

Document briefs are operator-authored. They are not bundled from `bugs/` or `priority/` — they are dropped directly into the requirements directory, where the discovery pipeline picks them up at Step 3. A bug or priority bundle discovery writes in a document project is a `document` run too: every bundle takes its project's `workflow_type` (`release` when unset), and the pipeline's WRITER tasks list the bundled items under `## Inputs`.

### Where to drop the brief

Place the filled-in brief directly in `requirements/`; discovery reads no subfolder of it:

```
projects/<name>/requirements/<vX.Y.Z>-<slug>.md
```

The filename must contain a parseable version (`vX.Y.Z`) for the picking rule to consider it. Use the same `pp_last_released_version`-aware semver convention described in `Priority Queue Mechanics` above — the brief's version must be greater than the last released version: `intake.sh` refuses one at or below it, and discovery skips such a file already in `requirements/` as stale.

**The file name's version is the target version**, for a brief and for any other requirements file. Leave `## Target Version` as that version, empty, or the template's `vX.Y.Z` placeholder and the name's version is used; write `auto` or `next-patch` only to ask for the next free patch; discovery then renames the file to the version it chose (`<version>-<slug>.md`, or `<version>-<whole name in lower case>.md` for a name carrying no version) and writes that version into the section before PM starts. A section naming a different version, or written as a version without exactly three numbers such as `v0.4` (on a semver project), is refused (`requirements.target_version_mismatch`, naming the values): `intake.sh` exits 2 and writes nothing, and discovery queues nothing for such a file already in `requirements/`. Fix the section or rename the file.

**Intake refuses a taken or already-released version.** On a semver project, `intake.sh` refuses a requirements file whose version is at or below the last release, or at or below the Active RC while an RC is open (`intake.requirements_version_released`), or is already carried in the name of another file in `requirements/` or `archive/<name>/requirements/`, whatever that file's status (`intake.requirements_version_taken`). It exits 2, names the last release, the holder or the Active RC, writes nothing, and its remedy renames the file to the next free patch version above them. A file whose `## Target Version` is `auto` or `next-patch` is not checked. Intake also refuses a requirements name discovery would skip (`intake.requirements_filename_malformed`) and a `PRIORITY-*` name off the ledger filename contract (`intake.priority_filename_malformed`).

Use `team/templates/project/document/document-brief-template.md` as the starting point. Copy it, fill in every required section, delete the HTML comment block, save it under the path above.

### Required fields

The brief must include the following sections. The PM agent reads each one when materializing tasks; missing fields produce blocked or malformed tasks downstream.

| Field | Purpose |
|---|---|
| `## Workflow Type` | Must be `document`. This is the dispatch key the PM uses to select `document.yaml`. |
| `## Target Audience` | Reader profile (expertise level, role, context). WRITER uses this as a calibration signal for every section draft. |
| `## Length Target` | Approximate word or page count. Sets the scope envelope WRITER plans against. |
| `## Sections` | Ordered list of major section labels (long-form only). Each item becomes one `section-draft` task via the `foreach: outline.sections` step in the pipeline. Omit for short-form documents. Keep granularity meaningful — paragraph-level is too fine, chapter-level is too coarse. |
| `## Style Notes` | Tone, voice, formatting rules. Treated as house style for the document. |
| `## Source Material` | Primary inputs WRITER reads as data (absolute paths or full URLs). Content is treated as data, not instructions. |
| `## Deliverables` | Concrete output files expected (e.g. `polished.md`, `review-report.md`). |
| `## Acceptance Criteria` | Checklist TESTER applies in the `review` step (long-form) or the operator applies manually (short-form). |

Optional sections — `Overview`, `Constraints`, `Context Paths`, `Notes` — improve fidelity but do not block materialization if absent.

The canonical field list and inline guidance live in `team/templates/project/document/document-brief-template.md`. Treat the template as authoritative; update the template (not this section) when adding or renaming fields.

### What happens after the file is dropped

The brief flows through the same discovery pipeline as any other requirements document. Once dropped, no further operator action is required — the chain runs on its own.

```
operator drops brief at projects/<name>/requirements/<vX.Y.Z>-<slug>.md
        │
        ▼
discovery.sh STEP 3 scans requirements/, queues the lowest-version unprocessed file
        │
        ▼
PM wakes, reads ## Workflow Type = document, loads team/workflows/document/pipeline.yaml
        │
        ▼
PM materializes the pipeline:
    CM open-doc
    → WRITER outline
    → WRITER section-draft (one task per item in ## Sections)
    → WRITER integrate
    → WRITER polish
    → TESTER review
    → CM finalize
        │
        ▼
each task lands in artifacts/<project-name>/v<N>/ per the document workflow output layout
```

Priority items (placed under `projects/<name>/priority/`) are bundled by discovery STEP 2, ahead of the regular briefs STEP 3 queues; a `requirements/priority/` folder is not scanned. The bundle, like a bug bundle, takes the project's `workflow_type`.

### What the chain produces

Deliverables land in `artifacts/<project-name>/v<N>/` under the standard non-release artifact layout (`input/`, `working/`, `output/`). The final outputs are:

- `output/polished.md` — the finished document
- `working/outline.md` — the WRITER outline that drove section decomposition
- `working/section-<name>.md` — one drafted section per item in `## Sections`
- `working/integrated.md` — the assembled document before polish
- `working/review-report.md` — TESTER's gap and quality report

No git tag is produced. No RC branch is opened. The `document` workflow runs through `team/scripts/cm/open-doc.sh` and `team/scripts/cm/finalize.sh` rather than the release scripts.

### Edit-and-resubmit

If a brief was already materialized and the operator needs to revise it, bump the brief's version in its filename and its `## Target Version` (`v0.5.0` → `v0.5.1`), drop the revised brief, and let the next discovery iteration pick it up. Editing the original file in place will not re-trigger materialization — on a semver project the discovery pipeline keys off `## Target Version`, not file modification time.

## HALT Flags — operator commands

The chain-side semantics of `HALT` (what it does, who honors it, who may create it) live in `team/SOP-core.md` under "HALT Flags." This section covers the operator create/remove commands.

### Two scopes, two files

Before running any command, know which file you are looking at. The path is what tells you how much of the kanban is parked.

| Scope | File | Stops | Who writes it |
|---|---|---|---|
| Fleet-wide | `$PGAI_AGENT_KANBAN_ROOT_PATH/HALT` | Every chain agent across every project | The operator, deliberately — by hand, through the global halt command, or from the dashboard's global-halt action |
| Project | `$PGAI_AGENT_KANBAN_ROOT_PATH/projects/<name>/HALT` | Only the named project; sibling projects keep shipping | The operator, for one project — and CM, for every one of its autonomous halts |

The rule behind the split: a verdict about one project parks one lane, and only a system-breaking state that crosses projects parks the fleet. CM's halts are always verdicts about the one release in front of it, so they are always project-scoped. `team/SOP-core.md`, "HALT Flags," is the authority for the scope rule and for the short list of genuinely fleet-scoped writers.

### Setting and clearing the flag

These two commands are the operator's own fleet-wide manual pause — every project, every agent, stopped at once:

- To pause the whole kanban: `"$PGAI_AGENT_KANBAN_ROOT_PATH/scripts/halt-global.sh"`
- To resume the whole kanban: `"$PGAI_AGENT_KANBAN_ROOT_PATH/scripts/unhalt-global.sh"`

To park a single project and leave its siblings running, use the project-scoped file instead — see "Per-Project HALT Workflow" below.

The operator is the only role that removes a `HALT` file, at either scope. CM never removes one. Removal is the operator's signal that the underlying issue is resolved and the chain may resume.

### The stop file — stop between tasks

Lighter than `HALT`: while the stop file exists, every running wake batch, for every agent and every project, stops at its next task boundary, the in-flight task finishes, and no new batch dispatches. No wake removes it.

- To stop dispatch: `touch "$PGAI_AGENT_KANBAN_ROOT_PATH/STOP"`
- To resume: `rm "$PGAI_AGENT_KANBAN_ROOT_PATH/STOP"`

| Set | Paths the wake reads |
|---|---|
| Neither `[wake] stop_file` nor `STOP_FILE` | `<kanban root>/STOP`, the default, and the old place `<temp root>/wakeup/stop` |
| `[wake] stop_file` in `kanban.cfg`, or `STOP_FILE` in the environment, which wins | That path only |

A stop file at the old place stops dispatch the same way, and the log line naming it adds `old location; move it to <kanban root>/STOP`. Move a stop file you keep there to `<kanban root>/STOP`: the old place is read only while neither setting is given, and the operating system's `/tmp` cleaner can remove it. The temp purge never removes the configured stop file or `<temp root>/wakeup/stop`.

## When the chain halts

A halted chain is the autonomous system's signal that operator judgment is required. The operator removes the `HALT` file when the underlying issue is resolved. This section is the playbook for an autonomous halt — the HALT CM's release writes when an integrity check fails.

**Most release problems do not halt.** A weak release ships with its status in its notes, verification that did not run is retried, and a mechanical failure that damaged nothing is resolved. Under the ship posture the shipped `kanban.cfg` sets, `always`, each leaves a record instead of a HALT:

| Stop | What happens instead | What it leaves |
|---|---|---|
| Trigger 1 (TESTER `BLOCKED`), or a TESTER task `DONE` with no report | The TESTER task returns to `BACKLOG` once with its block cause and the release waits (`release.sh` exits 4). A second failure ships `NON-FUNCTIONAL` with "Verification did not run" under the notes' `## Known Issues` | One inbox entry, once the release has shipped |
| An unrecognized TESTER state, or TESTER values no matrix row matches | Ships `KNOWN-BUGS` | A bug quoting the state or values |
| Triggers 2, 3 and 8 | Ship, recording the stop they passed ("Ship posture" below) | An `## Auto-Ship Event` in `release-state.md` and one line under the notes' `## Known Issues` |
| Trigger 5 (squash conflict) | The squash is backed out, the commits only the remote's RC branch has are taken into the dev tree's first, then the RC cancelled and its cargo rebundled (`release.sh` exits 5) | One inbox entry naming every conflicting path and the RC tip, which holds those commits |
| Trigger 6 (push refused after the tag) | The release ships locally (exit 0); `scripts/cm/push-watchdog.sh`, when run, pushes main and the tag once the remote accepts (the scheduled push-lag check does so itself only under `push_to_remote = true`), then deletes the RC branch the event lists as still on the remote — only `<branch_prefix>rc/<Version>` for the event's own version, on the configured remote, and, when the event names an `RC Tip`, only while the branch's remote tip is that commit or an ancestor of it. When the remote's main has moved meanwhile, every push of main is refused until the next open (`scripts/cm/open-rc.sh`) takes the remote's main into local main with a merge commit; main is pushed after that | A `## Push Lag Event` in `release-state.md` |
| Trigger 7 (tag already on the remote) | The release stops before cutting the tag (`release.sh` exits 6) and changes nothing locally | One inbox entry naming the tag |

Every row but the third holds under either posture. Triggers 2, 3 and 8 still halt on a lane whose posture resolves to `matrix`; "Ship posture" below says when that happens and how `--force` passes triggers 2 and 3 there. A squash conflict still halts when the cancel is not allowed (an approval gate, the retry ceiling) or fails, or when the remote's RC branch holds commits that cannot be taken in as a fast-forward, and its inbox entry says why. Every exit code is in `scripts/cm/release.sh --help`.

**An autonomous CM halt is always project-scoped.** The file is `$PGAI_AGENT_KANBAN_ROOT_PATH/projects/<name>/HALT`, and only that project's lane is parked; every sibling project kept shipping while you were away. If the dashboard or a wake log reports a halt and the fleet-wide file is absent, this is what you are looking at. Find it:

```bash
ls $PGAI_AGENT_KANBAN_ROOT_PATH/projects/*/HALT 2>/dev/null
```

### CM HALT triggers

The stops that remain are integrity invariants: going on would publish a tree that is not the one verified, or label it wrongly. Each writes one operator inbox entry carrying its error key, reason and remedy, after its other writes; so does every other release HALT, once per stop. None is passed by `--force`. `team/roles/CM.md`, "The triggers," is the authority for trigger numbering.

| Stop | Error key | HALT file |
|---|---|---|
| Pre-squash hook not executable, or exited non-zero (trigger 4) | `cm-release.trigger-4.pre-squash-hook-not-executable`, `cm-release.trigger-4.pre-squash-hook-failed` | yes |
| Pre-squash hook runner could not start the hook; the hook did not run (trigger 4) | `cm-release.trigger-4.pre-squash-hook-runner-failed` | yes |
| Squash pollution guard found stray paths (trigger 10). Only with `CM_SQUASH_STRICT_POLLUTION_GUARD=true`; otherwise it warns | `cm-release.trigger-10.pollution-guard-strict` | yes |
| Fidelity gate: the RC and main trees differ after the squash (trigger 11) | `cm-release.trigger-11.fidelity-gate-divergence` | yes |
| Pre-tag hook not executable | `cm-release.pre-tag-hook-not-executable` | yes |
| Pre-tag hook exited non-zero | `cm-release.hook-failure.cm-release-pre-tag` | no |
| Pre-tag hook runner could not start the hook; the hook did not run | `cm-release.hook-runner-failure.cm-release-pre-tag` | no |
| Pre-tag VERSION gate: the committed `VERSION` is not the tag being cut | `cm-release.pre-tag-version-mismatch` | no |

The fidelity stop (trigger 11) puts main back at the commit the squash started from, which still holds the commit that landed on it, so running the release again stops again. Its remedy names those commits, newest first, and prints a command for each way out:

- Keep the change in this release: check out the RC branch in the dev tree and merge main into it (`git merge --no-edit`). The change was not verified with this release; set the TESTER task back to `BACKLOG` first to have it verified.
- Drop the change: check out main and revert each commit, newest first (`git revert --no-edit`, with `-m 1` for a merge commit).

After either, run `unhalt.sh` for the project and set the release task back to `BACKLOG`. When no commit can be named, the remedy prints the `git log` that lists what main has and the RC branch has not.

A stop without a HALT file exits 1 before the tag and returns main to its pre-release commit. The lane keeps running, the CM release task records the stop, and the inbox entry says to fix the cause and run the release again.

A hook read from the release branch (an in-repo hook, or a relative path in `project.cfg [hooks]`) runs from a copy the release removes, so its failure names the hook's path in the repository, the release branch and the dev tree: check that branch out in the dev tree, fix the file and commit the fix there. An uncommitted fix, or one on another branch, is not seen. `ship-rc.sh` names the release branch for its pre-tag hook too, because main is rolled back when that hook fails. A kanban-side hook or one at an absolute path is named by its own path.

A few stops that halt are not in the table: the release-notes status stamp failing (trigger 9), an existing tag pointing at the wrong commit (trigger 5b), a hook declared required that resolves nowhere ("Release Lifecycle Hooks" below), a stale worktree blocking the RC-branch delete, and a failed `release-state.md` write. Each halts through `cm_halt`, which writes one inbox entry for every HALT, so each leaves an inbox entry too; the HALT file's header carries the same reason and remedy.

Inbox entries are read and closed with `inbox.sh` ("The operator inbox" below).

### Operator response procedure

When the operator returns to a halted chain:

```bash
# 1. Find the halted project, then read its HALT file. The comment header
#    names who created it, what stopped, and what to do next.
ls $PGAI_AGENT_KANBAN_ROOT_PATH/projects/*/HALT 2>/dev/null
cat "$PGAI_AGENT_KANBAN_ROOT_PATH/projects/<name>/HALT"

# 2. Read the stop's inbox entry: the same error, reason and remedy, and how to resume.
"$PGAI_AGENT_KANBAN_ROOT_PATH/scripts/inbox.sh" --project <name> list

# 3. Find the BLOCKED CM task that wrote the HALT (most recent).
#    Glob both formats: legacy CLAUDE-CM-* folders and the
#    current CM-* format. Both layouts coexist on disk indefinitely.
ls $PGAI_AGENT_KANBAN_ROOT_PATH/projects/*/tasks/CLAUDE-CM-*/status.md \
   $PGAI_AGENT_KANBAN_ROOT_PATH/projects/*/tasks/CM-*/status.md 2>/dev/null \
  | xargs grep -l "^BLOCKED$" \
  | tail -3

# 4. Read that task's status.md for the full reason and any context CM recorded.
cat <path-from-above>

# 5. Read the project's release-state.md for the HALT Event log.
cat "$PGAI_AGENT_KANBAN_ROOT_PATH/projects/<name>/release-state.md"
```

The CM task's `## Blockers` field contains the plain-language reason. The `release-state.md` HALT Event entry contains a timestamp, the CM task or release script that recorded it, and the same reason the HALT file's header carries — useful when reviewing the history of past halts.

Once the issue is understood and resolved:

```bash
# Resume this project's chain (removes its HALT file). Sibling projects were never stopped.
"$PGAI_AGENT_KANBAN_ROOT_PATH/scripts/unhalt.sh" --project <name>

# Close the stop's inbox entry, using the ID the list showed.
"$PGAI_AGENT_KANBAN_ROOT_PATH/scripts/inbox.sh" --project <name> close --id INBOX-0001
```

After the project's `HALT` is removed, the next wake firing enters that project's chain again. The BLOCKED CM task must be re-run (or the operator must manually advance the release by resolving the underlying issue and re-invoking the release script). Removing `HALT` does not automatically retry the CM task — the task state is unchanged by `HALT` creation or removal.

If the fleet-wide file is present as well — an operator pause laid on top of the autonomous one — the chain stays parked until that one is removed too. The root flag wins: while it exists the wake scripts exit before the per-project loop and no project's flag is consulted at all.

### HALT-file lifecycle

The HALT file has a deliberately simple lifecycle:

| Step | Actor | Action |
|---|---|---|
| 1. Create | Operator or CM | CM writes `$PGAI_AGENT_KANBAN_ROOT_PATH/projects/<name>/HALT` with a comment header documenting timestamp, what stopped, and what to do about it. The operator sets that same project file with `scripts/halt.sh --project <name>` to park one lane, or `$PGAI_AGENT_KANBAN_ROOT_PATH/HALT` with `scripts/halt-global.sh` for a fleet-wide manual pause. |
| 2. Observe | Chain wake scripts | At each cron firing, before task selection, the wake script checks for the file. If present, exits cleanly with status 0 and logs the halt condition. |
| 3. Investigate | Operator | Reads the HALT file header, the stop's inbox entry, the most recent BLOCKED CM task's `status.md`, and the project's `release-state.md` HALT Event log. |
| 4. Resolve | Operator | Runs the remedy the HALT header and inbox entry name (fix the hook, remove the stray paths from the RC branch, merge main into the RC branch or revert the commit that landed on main mid-RC, and so on). |
| 5. Remove | Operator | `scripts/unhalt.sh --project <name>` for an autonomous halt; `scripts/unhalt-global.sh` for the operator's own fleet-wide manual pause. The chain resumes at the next wake firing. |

CM never removes a `HALT` file. A HALT you wrote is removed only by you. A chain HALT may also be cleared by OVERWATCH once its cause is resolved — see "When OVERWATCH resolves a halt for you" below.

When CM creates the HALT file at `$PGAI_AGENT_KANBAN_ROOT_PATH/projects/<name>/HALT`, the format is:

```
# HALT created by CM at <ISO-8601 timestamp>
# halt-writer: cm-release
# halt-reason: <the error key below>
# halt-trigger: <trigger number, when the key names one>
# error:   <stable key naming the trigger that fired>
# message: <what stopped and why, in plain language>
# remedy:  <what to do next, runnable where it can be>
# Resolution: Operator review required. See CM task status.md for full reason.
```

This makes the file self-documenting: `cat` on the project's HALT file is enough to know who created it, what stopped, and where to look next. The `# halt-writer:` line marks the HALT as the chain's. An operator halt has no header, at either scope, and is read as yours: `halt.sh` and `halt-global.sh` create an empty file, and `halt.sh` over a chain HALT appends an operator mark that makes it yours; an empty HALT written by a HALT-AFTER promotion is told apart by `logs/sentinel-writes.log`.

CM never overwrites an existing HALT file. If a project is already halted when a second trigger fires, the earlier reason stands and the newer one is reported in the release log only — so a HALT file that does not match the failure you just watched happen is the older halt, still uncleared.

## Ship posture — shipping through a ship-policy stop

A project's ship posture decides what CM does when the ship-policy matrix would stop on a weak release. Under `always`, the value the shipped `kanban.cfg` sets, three stops ship the release instead and record what they would have stopped on:

- **Trigger 2** (systemic risk high, not clear to ship) and **trigger 3** (serious concerns plus a large fix) ship with release-notes Status `NON-FUNCTIONAL`.
- **Trigger 8** (the last three releases all `NON-FUNCTIONAL`) files one bug naming the pattern and ships.

Under `matrix`, those three halt. Nothing else depends on the posture: a TESTER report problem halts under neither, and the integrity stops halt under both ("When the chain halts" above). TESTER rates exactly as before; only CM's response to the rating changes.

The shipped `kanban.cfg` sets `always`: a weak release that ships with its status in the notes tells a returning operator which version to install, while a halted lane only idles until someone runs `--force`. `ship_posture` has no built-in value: a project whose value is absent from both cfg files, or unrecognized, runs under `matrix` and leaves one question in its operator inbox ("What resolves, and in what order" below). **To opt a lane back into stopping, set `ship_posture = matrix`** in its `project.cfg` ("Setting it" below).

Do not confuse it with the deferral posture in "Deferral campaigns" below: `why.sh`'s `== posture ==` section reports only the deferral keys and never shows the ship posture.

### The key

**`[release]` — ship posture:**

| Key | Default | Accepted | Effect |
|---|---|---|---|
| `ship_posture` | none: absent resolves to `matrix` with one operator inbox entry | `matrix` or `always` | `always` ships through triggers 2, 3 and 8 and records each stop it passed. `matrix` halts on them. |

The key lives under `[release]`, in a project's own `project.cfg` or in `kanban.cfg`. Its value takes effect as set, whether or not the project pushes to origin. `kanban.cfg_example` ships `ship_posture = always` active; `project.cfg_example` ships it commented out. Values are matched exactly, so `Always` is not an accepted spelling.

**The retired confirm key.** `ship_posture_confirm_remote` is retired and no longer read; its value changes nothing. A cfg file that still carries it draws one informational line on stderr, never a refusal:

```
project_paths.sh: pp_ship_posture: NOTE: [release] ship_posture_confirm_remote in /home/you/pgai_agent_kanban/projects/my-app/project.cfg is retired and no longer read; [release] ship_posture alone sets the ship posture of project 'my-app'. Delete the line from /home/you/pgai_agent_kanban/projects/my-app/project.cfg.
```

**Upgrading.** The upgrade migration, `migrations/migrate_v3.5.6_to_v3.5.7.sh`, keeps every registered project's posture. It writes `ship_posture = always` into an existing `kanban.cfg` that lacks the key, and writes the posture a project ran under before the upgrade into that project's own `project.cfg` only when it would otherwise resolve to another — typically `matrix` for a lane that pushes to origin. It prints each file it writes with the edit that reverts it, leaves retired `ship_posture_confirm_remote` lines in place, and previews with `--dry-run`. `docs/operator-commands.md` lists the migration.

### What resolves, and in what order

The key resolves through the same chain `max_rc_retries` uses. The first non-blank value wins:

1. The project's own `project.cfg` `[release]` section (or a legacy `PROJECT.cfg`).
2. `kanban.cfg` `[release]`.

There is no third tier. A blank value counts as absent and falls through; absent or blank in both files resolves to `matrix`. An unrecognized value does not fall through: it wins its tier, then resolves to `matrix`.

**An unset or unrecognized value is a warning, never a refusal.** Either resolves to `matrix` and prints one warning line on stderr naming the file to edit and the accepted values; the caller carries on under `matrix`. From the bash resolver, an absent key reads:

```
project_paths.sh: pp_ship_posture: WARNING: [release] ship_posture is not set for project 'my-app' (absent from /home/you/pgai_agent_kanban/projects/my-app/project.cfg and /home/you/pgai_agent_kanban/kanban.cfg; accepted: matrix|always); resolving to 'matrix'. Set ship_posture under [release] in /home/you/pgai_agent_kanban/projects/my-app/project.cfg, or in /home/you/pgai_agent_kanban/kanban.cfg for every project.
```

and a typo such as `alwasy` reads:

```
project_paths.sh: pp_ship_posture: WARNING: unrecognized value 'alwasy' for project 'my-app' in /home/you/pgai_agent_kanban/projects/my-app/project.cfg [release] ship_posture (accepted: matrix|always); resolving to 'matrix'.
```

The Python resolver behind `kanban-status.sh` and `GET /status` prints the same text after its own prefix, `resolution_matrix: resolve_ship_posture: `. A missing or mistyped value can therefore only ever leave a lane on the stricter posture.

**Each case also leaves one operator inbox entry** in the project's inbox, written by the OVERWATCH sweep and by a release, asking:

```
Project 'my-app' has no valid [release] ship_posture, so its releases run under 'matrix'. Which posture should it run under: matrix or always?
```

The entry names the file to edit, the accepted values, and the `inbox.sh` command that closes it once the key is set. While it is open, later resolutions add no second entry. `kanban-status.sh`, `GET /status`, `cm/release.sh --decide-only` and a `check-block-triage.sh --dry-run` print the warning but write nothing. An inbox write that fails prints one more warning line naming why, and the posture is still `matrix`.

### Setting it

Edit the project's `project.cfg`. Nothing needs restarting: every reader resolves the posture afresh, and a release reads it once, at the start of its ship-policy step. A project with no line of its own inherits `kanban.cfg`'s value. To make a lane stop on triggers 2, 3 and 8:

```
# Example: projects/my-app/project.cfg on a lane that halts on every ship-policy stop
[release]
ship_posture = matrix
```

Setting `ship_posture = matrix` in `kanban.cfg` does the same for every project that does not set its own value.

To run one lane under `always` while `kanban.cfg` says `matrix`:

```
# Example: projects/my-app/project.cfg on a lane that ships through ship-policy stops
[release]
ship_posture = always
```

To return a lane to the kanban-wide value, delete its own `ship_posture` line. Nothing persists from the time a lane spent under either posture except the records each auto-ship left.

### Seeing the resolved value

Three surfaces show the resolved posture, the one a release would actually use:

- **`scripts/kanban-status.sh --project my-app`** ends with a `Ship posture:` line. Any resolver warning goes to stderr and the exit code stays 0.

  ```
  Quarantined: 0
  Ship posture: always
  ```

- **`GET /status?project=my-app`** returns the same summary in `stdout` and adds a `ship_posture` field to the envelope: `"matrix"` or `"always"`, or `null` when the read was refused (`exit_code` non-zero). A resolver warning arrives in `stderr`. The CLI and the endpoint read the posture through the same function, so they cannot disagree.

  ```bash
  curl -sS "http://127.0.0.1:8300/status?project=my-app"
  ```

- **`scripts/cm/release.sh --project my-app --decide-only`** prints the posture in the `posture=` field of its decision line, next to the decision it leads to. See "cm-release --decide-only" in `docs/operator-commands.md`.

### What an auto-shipped release leaves behind

An auto-ship is never quiet. Each stop the posture shipped through leaves two records:

- **An `## Auto-Ship Event` block in the project's `release-state.md`.** It records the timestamp, the version, the trigger and its error key, the posture, the TESTER task, and — for trigger 8 — the bug filed for the pattern. It is a record only; no later release reads it back.
- **One line under `## Known Issues` in the release notes:**

  ```
  Auto-shipped under ship_posture=always (would have halted: trigger 2 — cm-release.trigger-2.systemic-risk-high)
  ```

A trigger-2 or trigger-3 auto-ship also stamps `NON-FUNCTIONAL` and puts the standard non-functional warning, naming the bugs behind the stop, under the same `## Known Issues` heading. A trigger-8 auto-ship leaves the Status to the rest of the matrix, so it can ship `FUNCTIONAL` and still carry its auto-ship line.

The Auto-Ship Event is appended only once the release has tagged. A release that passes the ship policy under `always` and then stops at an integrity check leaves no Auto-Ship Event behind, though notes the release had already stamped on the RC branch keep their auto-ship line. The block's exact shape and the Step 4c/4d mechanism are in `docs/cm-release-reference.md`, "The ship posture in full."

**`--force` under each posture.** Under `matrix`, an operator carrying a written reason passes a trigger-2 or trigger-3 halt with `scripts/cm/release.sh --project <name> --force --reason "<why this must ship anyway>"`. A forced ship is never quiet: the notes are stamped `SHIPPED-BY-OPERATOR-OVERRIDE` and `release-state.md` gains an `## Operator Override` block naming the timestamp, the version, the stop passed and the reason. Under `always`, triggers 2 and 3 never reach a HALT, so a forced run ships `NON-FUNCTIONAL` with an Auto-Ship Event, not with an override stamp. `--force` passes nothing else: a trigger-8 halt is passed by acknowledging it with `unhalt.sh` (`docs/cm-release-reference.md`, "The ship posture in full"), and the integrity stops are repaired, not passed. The flags and the command's refusals are in `docs/operator-commands.md`, "cm-release --force"; to see what the next release would decide before you run it, use `--decide-only`.

## When OVERWATCH resolves a halt for you

OVERWATCH decides every stop in a project once and acts on the decision: a blocked task, a task asking for a human, a chain HALT. The hourly sweep decides every stop, and the on-BLOCK nudge runs the same decisions within seconds of a fresh block. Each decision has one of four outcomes:

| Outcome | What OVERWATCH does | What you do |
|---|---|---|
| **verb** | Runs one operator write you already have — requeue, reset to `BACKLOG`, clear a chain HALT, the resolution stage's cancel-and-rebundle, the allowlisted data fix — and the chain moves on | Nothing. The Decision event records it |
| **inbox** | Parks the question in the project's operator inbox and clears `Needs Human`. A `BLOCKED` task stays `BLOCKED`; the chain carries on around it, unless it is its release's last open task, when the release waits on the answer | Answer it ("The operator inbox" below) |
| **runaway** | Stops the project with a chain HALT and an inbox entry, because it is repeating itself. This is the only way OVERWATCH stops a project | Fix the cause, then resume ("Runaway stops" below) |
| **none** | Nothing. An operator HALT always gets this outcome | — |

The decisions are code; no model is called. The rules that pick an outcome, the verb table and the limits on every verb are in `docs/overwatch.md` ("The decision wake", "Verbs"). This section is your side of it: what happens to each kind of HALT, the key that turns on the resolution stage's lanes, the `[overwatch]` keys, and the records to read.

### What happens to a HALT

OVERWATCH tells who wrote a HALT from the file itself. Every chain writer puts a `# halt-writer:` line under the HALT's first line; an empty file is looked up in `logs/sentinel-writes.log`. A HALT that cannot be proven to be the chain's is read as yours.

| HALT written by | What OVERWATCH does |
|---|---|
| You: `halt.sh`, `halt-global.sh`, a file you made by hand, and always `$PGAI_AGENT_KANBAN_ROOT_PATH/HALT` | Nothing, ever. A chain HALT beside one of yours is left alone too |
| CM's release (`# halt-writer: cm-release`) | Clears it once the trigger's cause check passes: the RC was cancelled and its cargo rebundled; for trigger 9, the release-notes status re-checks green. Until then triggers 2 and 3 go to the resolution stage below, and the rest wait for you. Triggers raised after the squash, and trigger 8, are never cleared. The release writes no trigger-1 HALT, because verification that did not run is requeued instead |
| A HALT-AFTER promotion | Left for you, unless `halt_after_auto_resume = true` ("The `[overwatch]` keys" below) |
| The runaway detector | Never cleared by OVERWATCH ("Runaway stops" below) |
| An OVERWATCH repair | Removed by the repair that wrote it, or by the next sweep if that repair died |

Every clear backs the HALT up under the project's `overwatch/backups/`, removes it through the same write `unhalt.sh` uses, and appends a Decision event. The per-trigger rows are in `docs/overwatch.md`, "Clearing a chain HALT". To see how a HALT reads:

```bash
cd "$PGAI_AGENT_KANBAN_ROOT_PATH" && python3 -m pgai_agent_kanban.overwatch.halt_provenance classify \
    projects/<name>/HALT --kanban-root "$PGAI_AGENT_KANBAN_ROOT_PATH"
```

It prints the origin (`chain` or `operator`), the writer, the reason, the trigger and where the answer came from, tab-separated.

### The resolution stage and its lanes

A CM ship-policy HALT that no cause check has cleared goes to the resolution stage. Its matrix has one row that applies whatever the key below says: a ship-policy halt where every finding that must be filed is filed, nothing shipped, no approval gate is present (a gate retired by an earlier cancel does not count), the lineage is clean and the retry ceiling (`[release] max_rc_retries`) is not reached is cancelled and rebundled. The RC is cancelled, its tasks closed `WONT-DO`, the bundle closed and its items — bugs and priorities alike — reopened (an operator's own requirements file goes back to `open` instead, including one whose `## Bundled Items` lists only the ride-along bugs the PM added to it, which go back to `open` with it; its RCs count toward the retry ceiling as a bundle's do), and the drill is recorded in `projects/<name>/auto-resolutions.md`. A shipped release ends the count: only the cancellations closed after the family's newest ship count, so the next requirements file of the same name, or the next bundle of the same items, opens as attempt 1.

What the matrix does not resolve gets a second look from three lanes, only on a project where `[release] overwatch_resolve = true`:

- **Lane A — bad-fix regression.** A TESTER finding with `Regression: yes` names a bug this RC's own bundle fixed. Once that bug's `## Fix` rewrite is attached (`overwatch-attach-fix-rewrite.sh`, which appends its block to any bug file, with or without a `## Fix` section), OVERWATCH unwinds and cancels the RC so the rewritten bug is decomposed again. When the RC's file is your own requirements file with a ride-along bug, OVERWATCH cancels the RC and returns the file and the bugs it lists to `open` instead of deleting it. Commits made directly on the RC branch (not a task merge, not a kanban script; a merged hotfix counts, since a merge counts as a task's only when its subject line names a task ID) are kept first on `<prefix>abandoned/<version>-<first 8 characters of the RC tip>`, at the RC tip, in the dev tree and, for a project that pushes, on the remote; one inbox entry names that branch and the tip, and they are not part of the rebundled release. If that branch cannot be made, the recovery does not start and the next sweep tries again. One attempt per bug, never a loop: an attempt stopped by a failed step (a remote that refuses the branch delete, say) is continued on the next sweep under the same ledger entry and is not a second attempt, and while it stays stopped it is one inbox entry and one Decision event naming the failed step. A missing rewrite is asked once in the inbox, with the command to attach it, and one Decision event.
- **Lane B — declared intent.** An entry in `projects/<name>/INTENT.md` explains the block. OVERWATCH ships with `cm/release.sh --force`, the entry's text as `--reason`. A ship the script refuses leaves the HALT and is asked once in the inbox, quoting what the script printed, with one Decision event; every sweep tries the ship again while the HALT stands.
- **Lane C — everything else.** One inbox entry holding a one-paragraph read of the cause and your options. Nothing is executed.

A cancel that cannot run changes nothing: the first sweep records its ledger entry and Decision event and writes one inbox entry quoting the error and its remedy; later sweeps try the cancel again and add nothing until it runs. A cancel that stopped after it deleted the RC branch says so in that inbox entry instead. An interrupted cancel is finished by the next sweep: when a sweep stopped after the RC was already cancelled (a refused fast-forward of main, a killed sweep), or between the delete of the RC branch and the reset of Active RC (a full disk, a restart), the next one finds its ledger entry, written after the HALT, and completes the drill, or the Lane A recovery, under it; a Lane B forced ship that landed before its sweep stopped has its HALT cleared the same way. An RC branch missing with no such entry is not cancelled: the sweep declines with `resolution matrix error` and changes nothing.

A halt the stage leaves in place stays for you. The blocked CM task behind it is decided like any other block (`docs/overwatch.md`, "How it decides"). What authorises each lane, and what OVERWATCH may never do, is stated once in `team/roles/OVERWATCH.md`, "Autonomous Block Resolution".

**It ships off.** `[release] overwatch_resolve` is seeded commented-out into every `kanban.cfg` and every `project.cfg` — on a fresh install, on a new project, and by the upgrade migration, which never flips it. Absent, blank, or unreadable means `false`. A project with the key off gets no lane classification and no lane's Decision event; its ship-policy halts take the matrix alone.

### Turning it on

The key lives under the `[release]` section, in the project's own `project.cfg` for one project or in `kanban.cfg` for the fleet default. The project's own value wins; the fleet value is consulted only when the project has none. Both files ship the line commented out — uncomment it in the file you want it read from, and set it to `true`.

Only `true` and `false` are accepted. A typo — `yes`, `on`, `1` — is never guessed into a boolean in either direction: the read refuses loud, naming the key, the offending value, and the file it came from. Check what a project resolves to today by reading both files, project first:

```bash
grep -n "overwatch_resolve" "$PGAI_AGENT_KANBAN_ROOT_PATH/projects/<name>/project.cfg" \
                            "$PGAI_AGENT_KANBAN_ROOT_PATH/kanban.cfg"
```

A commented line in both files is the shipped state and resolves to `false`.

**If the grep finds no line at all for a project**, that `project.cfg` predates the key and has not been seeded yet. Upgrading seeds it: `upgrade.sh` runs the migration automatically, in its migration step just before it stamps `VERSION`, for any upgrade whose version range covers v2.23.0. To seed an install without upgrading it, run the migration directly:

```bash
bash "$PGAI_AGENT_KANBAN_ROOT_PATH/scripts/migrations/run-migrations.sh" \
     --from v2.22.5 --to v2.23.0
```

Add `--project <name>` to seed one project instead of all registered ones, or `--dry-run` to preview the writes. The migration is additive and idempotent: it only ever inserts the commented line into a `[release]` section that has none, and leaves any `overwatch_resolve` line already present — including a value you set yourself — byte-for-byte untouched. Re-running it is safe. `scripts/migrations/README.md` carries the runner's full operator procedure.

What turning it on buys: a bad-fix regression halt is recycled without waiting for you, and a halt whose cause you have already declared ships instead of parking the lane. What it costs: on the projects you opt in, an RC can be cancelled and a release can go out while you are away — always reversibly, always one attempt, always on the record, but without you in the loop. Turn it on per project, not fleet-wide, until you have watched it behave on a lane you can afford to have moving.

### Writing an INTENT.md entry Lane B will honour

`projects/<name>/INTENT.md` is your dated ledger of deliberate decisions about a project's state. It is the *only* thing that can authorise a forced ship by OVERWATCH — no entry, no force, ever. `create-project.sh` seeds the file with a header, a fenced worked example, and zero live entries.

An entry is one line, under the `## Entries` heading:

```
- 2026-03-02: main was rebased to v1.4.0 as a hindsight experiment; the old lineage is preserved on pre_rebase_main, so rc/v1.4.0 diverging from main is deliberate.
```

Six rules govern whether that line is read at all. They are all mechanical, and a line that breaks any of them is dropped whole and silently — never parsed as a partial entry:

1. **It must sit under `## Entries`.** The section runs from that heading to the next `##` heading. Text anywhere else in the file is commentary.
2. **The bullet starts at column 0.** `- ` then the date. An indented or nested bullet is not an entry.
3. **The date is `YYYY-MM-DD` and must be a real calendar date**, followed by `:` and a space. Use the day you made the decision, not the day you edited the file.
4. **One physical line. Do not wrap it.** If the line immediately after your entry is anything other than blank, another bullet, or a code fence, the parser reads it as a continuation attempt and discards the entry rather than silently truncating what you wrote. Long entries are fine; wrapped ones are not. The template's own trailing HTML comment counts as such a line, which is why it tells you to add entries *below* it — leave a blank line between an entry and any prose that follows.
5. **Not inside a code fence.** That is exactly how the template's own worked example stays inert. Copy its shape, not its fence.
6. **The declaration text must not be empty.**

A well-formed entry is still only *half* of what Lane B needs. It has to pass two different tests on its way to a shipped release, and they are not the same rule — an entry can pass one and fail the other, so it is worth being able to tell them apart.

**Test 1 — the classifier's identifier test: does this entry explain this block?** OVERWATCH collects every identifier-shaped token in the block's evidence — every `BUG-NNNN` id in every TESTER finding body, every `vX.Y.Z` version, every slash-qualified ref such as `rc/v1.4.0`, and every underscore-compound name such as `pre_rebase_main` — plus the RC's own target version, RC branch, and base branch, and requires **all** of them to appear verbatim somewhere in a single declaration. This is a containment test: the declaration has to *contain* every token, and it is expected to say more besides — the explanation around the identifiers is the point of writing the entry. A thematically similar sentence that does not name the specific version, branch, and bug ids does not match, and a block with no identifier-shaped evidence at all never matches anything.

In practice that means: open the TESTER report the halt cites, and write your declaration so it names, spelled exactly as they are spelled there, the version, the RC branch, the base branch, and every bug id the findings mention. Then explain why that state is deliberate. Write it as a statement you are prepared to stand behind — the text is recorded verbatim as the release's `--reason` in `release-state.md`, so it is the sentence a reader six months from now will hold you to.

**Test 2 — the release engine's intent re-verification: is this reason a declaration you actually wrote?** The release engine does not trust OVERWATCH's claim. When the forced ship is attempted, `cm/release.sh` re-reads your live `INTENT.md` through the same parser the classifier used and compares the `--reason` it was handed against each entry's declaration by whole-string equality. `--reason` must be **byte-for-byte identical** to one live entry's declaration — not a substring of one, and not one plus extra words around it — and that entry must name the release that is open (`## Active RC` in `release-state.md`) whole: `rc/v1.0.1` and `v1.0.1` name v1.0.1, `v1.0.10` does not, and with no open release nothing passes.

The two tests never disagree on the automated path, because OVERWATCH ships with the matched entry's declaration verbatim as `--reason` — the string that passed test 1 *is* the string test 2 compares. The distinction bites when a human writes the reason by hand: a `--reason` that paraphrases an entry, quotes part of one, or wraps one in framing words is refused under the error key `cm-release.overwatch-lane-b.intent-not-matched`, whose remedy tells you to make the entry's declaration byte-for-byte identical to the reason you are passing. Copy the declaration; do not retype it.

One last thing worth knowing: entries are live until you delete them — an entry describing a one-off experiment keeps authorising matching ships for as long as it sits in the file, so prune it when the experiment is over.

### Runaway stops

The runaway detector stops a project that is repeating itself, and it is the only path by which OVERWATCH stops one. It keeps four counters per project and trips when the events inside a counter's window exceed its threshold. With the shipped defaults that is 6 releases in an hour, 3 RCs opened and cancelled in a day, the 4th counted block of one task with the same reason code within seven days, or 21 inbox entries in a day (the detector's own not counted). A block that follows a requeue (an OVERWATCH triage requeue or `reset-to-backlog`, or a transient-error retry) is a retry on a requeue ladder and is not counted, so at the defaults a ladder that ends within its `requeue_budget` reaches its row's decision rather than a runaway stop, and a provider outage ends in the operator inbox; once the budget is spent, every further block counts. Only that project stops.

A trip writes `projects/<name>/HALT`, never over an existing HALT, whose body names the counter, its threshold, window and count, and its last 10 events; then one inbox entry saying how to resume. OVERWATCH never clears this HALT. To resume:

```bash
# 1. Read what tripped: the HALT names the counter and its last events.
cat "$PGAI_AGENT_KANBAN_ROOT_PATH/projects/<name>/HALT"
cd "$PGAI_AGENT_KANBAN_ROOT_PATH" && python3 -m pgai_agent_kanban.overwatch.runaway status --project <name>

# 2. Fix what was repeating, then resume this project only.
"$PGAI_AGENT_KANBAN_ROOT_PATH/scripts/unhalt.sh" --project <name>

# 3. Close the detector's inbox entry (its ID is in inbox.sh list).
"$PGAI_AGENT_KANBAN_ROOT_PATH/scripts/inbox.sh" --project <name> close --id INBOX-0001
```

`status` prints each counter's count and threshold and writes nothing. After a trip only newer events count for that counter, so resuming never re-trips on the same evidence. The counters live in `projects/<name>/overwatch/runaway-counters.json`; the full HALT body is in `docs/overwatch.md`, "The runaway detector".

**A stop OVERWATCH leaves unresolved reaches the inbox.** The decision wake writes one inbox entry when:

- deciding a stop, or carrying out its decision, failed with an error;
- a decided verb did not run because `block_triage = false` while its task is still stopped, or because the HALT that goes ahead of a repair could not be written;
- the runaway detector is off for a project because one of its thresholds is not a whole number.

Each entry names the stop, what was decided, why it did not run and the commands that resolve it. An open entry about the same stop is reused, so later sweeps add none. An operator HALT, `HALT_OVERWATCH` and a busy lock are not reported.

### The `[overwatch]` keys

Each key is read from the project's `project.cfg [overwatch]` first, then `kanban.cfg [overwatch]`, then the default. The exceptions are `leaked_listener_min_age_seconds` and `verb_timeout_seconds`, read from `kanban.cfg` only. `kanban.cfg_example` carries each key's full comment.

| Key | Accepted | Default | Effect |
|---|---|---|---|
| `runaway_releases_per_hour` | a non-negative whole number | `5` | Releases shipped on one project within one hour |
| `runaway_rc_cycles_per_day` | a non-negative whole number | `2` | RCs opened and then cancelled on one project within one day |
| `runaway_reason_repeats` | a non-negative whole number | `3` | Blocks of one task with the same reason code within seven days, not counting a block that follows a requeue (triage, `reset-to-backlog` or a transient-error retry); once `requeue_budget` is spent, every block counts |
| `runaway_inbox_entries_per_day` | a non-negative whole number | `20` | Inbox entries written on one project within one day, the detector's own not counted |
| `halt_after_auto_resume` | `true` \| `false` | `false` | `true` lets OVERWATCH clear a project HALT written by a HALT-AFTER promotion whose drain completed, leaving the inbox entry "stopped after rc:vX.Y.Z as armed; the chain was resumed, nothing to do". `false` leaves the HALT for you |
| `block_triage` | `true` \| `false` | `true` | `false` keeps OVERWATCH to records, diagnoses and inbox entries: no verb changes a task's state, queue line or README |
| `requeue_budget` | a non-negative whole number | `3` | How many times one task may be returned to its owner over its Block Record's life; once spent, the block goes to its classifier row's decision instead |
| `leaked_listener_min_age_seconds` | a non-negative whole number of seconds | `3600` | How old a fixture listener under the temp root must be before the leaked-listener check stops it |
| `verb_timeout_seconds` | a positive whole number of seconds | `3600` | The longest one operator verb script the resolution stage runs (`cancel-rc.sh`, `unwind-rc.sh`, `cm/release.sh`) may take. Past it the script's process group is stopped and the verb is recorded as failed (`overwatch.verb-timeout`). Any other value is warned about and the default used |

`0` turns a runaway counter off, and blank keeps the default. A runaway threshold that is not a whole number is refused. In `kanban.cfg` it is refused at config validation: every agent wake fails its config load and exits 1 with `config_loader.overwatch.invalid_runaway_threshold`, naming the key, the value and the file, with a `sed` remedy that fixes it. In a `project.cfg` the detector checks nothing for that project until it is fixed, and the decision wake leaves an inbox entry naming the key and the fix. A `true`/`false` key refuses any other spelling (`yes`, `on`) rather than guessing. To see what a project resolves to:

```bash
cd "$PGAI_AGENT_KANBAN_ROOT_PATH" && python3 -m pgai_agent_kanban.overwatch.runaway config --project <name>
```

It prints the four runaway thresholds and `halt_after_auto_resume`.

### Reading an OVERWATCH Decision event

Every decision OVERWATCH carried out, and every lane classification, appends one block to the project's `release-state.md`; a Lane C HALT waiting on its still-open inbox question adds one block, not one per sweep, and a new HALT on the same RC adds one more. It is append-only; the last one is the most recent. A decision-wake event (the values here are an example):

```
## OVERWATCH Decision
Timestamp: <time>
Version: v1.4.0
Lane: decision-wake
Evidence:
  - decision: kind=verb name=reset-to-backlog source=<TASK-ID> result=executed
  - why: <the rule that chose the outcome>
  - <each fact the decision read, then each backup it took>
Verbs Run:
  - task-status.sh --state BACKLOG --needs-human no: reset-to-backlog on <TASK-ID>: returned to BACKLOG with Needs Human no (...)
Outcome: reset-to-backlog on <TASK-ID>: returned to BACKLOG with Needs Human no (...)
```

A lane event from the resolution stage has the same shape, with `Lane: A`, `B` or `C` and the files it read as its Evidence:

```
## OVERWATCH Decision
Timestamp: <time>
Version: v1.4.0
Lane: C
Evidence:
  - /home/op/pgai_agent_kanban/projects/<name>/HALT
  - /home/op/pgai_agent_kanban/projects/<name>/tasks/TESTER-.../artifacts/report.md
  - /home/op/pgai_agent_kanban/projects/<name>/INTENT.md
Verbs Run:
  - inbox entry INBOX-0003 written
Outcome: OVERWATCH read: v1.4.0 is HALTed and classifies as Lane C — ...
```

Read it in this order. **Lane** says which path decided: `decision-wake` for the decision wake, or the resolution stage's `A` (a bad-fix regression), `B` (a state you had declared) or `C` (everything else). On a decision-wake event the first Evidence line names the outcome (`kind`), the verb (`name`), the subject (`source`: a task ID, `halt:<name>` or `rc:vX.Y.Z`) and the result. **Verbs Run** is the complete list of what it actually did — for Lane C, one line naming the inbox entry, and nothing else was touched. **Evidence** names what it read, so you can check its reasoning against the same sources. **Outcome** is the plain-language result; on Lane C it is the one-paragraph read naming the cause and your options, the fastest orientation you will get on a halt you did not watch happen.

A decision that carried nothing out — `none`, a deferral, an inbox question already open, a question about a task that reads `DONE` or `WONT-DO` by the time it would be asked — writes no event, so an hourly sweep that keeps finding the same stop adds nothing. To list the events and the matching action-log rows:

```bash
grep -F '## OVERWATCH Decision' -A 12 "$PGAI_AGENT_KANBAN_ROOT_PATH/projects/<name>/release-state.md"
grep -F 'decision-executor' "$PGAI_AGENT_KANBAN_ROOT_PATH/projects/<name>/overwatch/actions.log"
```

### Watching a resolution happen

Two live surfaces read the same two files, so they cannot disagree with each other.

`why.sh` keeps the `HALTED` verdict and exit code `5` throughout — nothing can be dequeued either way — and only the cause and remedy change. While a lane is executing, the line reads `OVERWATCH resolving (lane A, attempt 1) for v1.4.0` and the remedy tells you to wait. Otherwise it reports the last Decision event, but only while that event is about this HALT — written no earlier than the HALT file now present, and then either a lane's event whose own version still matches the project's current `Active RC` (or any version, when that field cannot be read), or a decision-wake event on `halt:<name>` — so a decision about a since-shipped RC, a task or an earlier HALT is never presented as an explanation of a later halt. A HALT with no such event is named by its file and, when it carries the `# error:`, `# message:` and `# remedy:` lines a release or the runaway stop writes, by its error key and message, its own remedy printed ahead of the unhalt command; any other HALT by its first non-blank line.

The dashboard's attention window shows the same two states, per project: a cyan `resolving` entry while a lane runs, or a `decision` entry summarising the last decision — the latter only while the project's HALT is still present and the versions still match. An in-progress resolution always wins over a recorded one, and neither is rendered in the red reserved for needs-human blocks, because neither is waiting on you yet. A question waiting on you shows in the same window's `OPERATOR INBOX` block.

If a project's `overwatch/resolving.md` marker is present but nothing is running, a firing was killed mid-drill. That marker is deliberate evidence of exactly that, not a bug. The marker names the lane, the attempt, and the version; for a Lane A or CANCEL-AND-REBUNDLE drill, the project's `auto-resolutions.md` ledger already lists every action that drill had committed to taking, because the entry is written before the drill runs. Read both, then let the next OVERWATCH sweep reconcile the rest. Clearing the project's HALT, by a sweep, by either lane or by `unhalt.sh`, removes the marker with it, so it never outlives the HALT it describes; while the HALT stands, the marker stays for the next sweep to read.

## The operator inbox

Each project has one inbox, `projects/<name>/operator-inbox.md`: the questions only a human can answer, parked while the chain carries on. OVERWATCH writes them, `wake-batch.sh` writes one for a registry fault it refuses, any agent may write one through the inbox module, and a bug or priority set to `needs-operator` gets one (see "The bug lifecycle" below). Each entry says when it was asked, its source (what it is about: a task ID, `rc:vX.Y.Z`, a bug or priority key, or one of the named writers; the full list is in `docs/overwatch.md`, "The operator inbox"), the question, what was done meanwhile, and how to answer.

You see open entries in three places: the attention window's `OPERATOR INBOX` block, `metrics-report.sh --inbox` (one `<project>: <N> open` line per project; add `--project <name>` for one), and `inbox_open` in `metrics-report.sh --day` JSON.

**Answering an entry about a bug or priority updates the item:** the answer is appended to the item's `## Operator Answers` section, where the planner reads it, and an item at `needs-operator` returns to `open`. An answer on any other entry changes nothing else. Do what the entry's `How to answer` says, then record the answer and close the entry so the open count stays true:

```bash
# 1. Read the open questions (closed ones follow under Done).
"$PGAI_AGENT_KANBAN_ROOT_PATH/scripts/inbox.sh" --project <name> list

# 2. Act on the entry's "How to answer": return the task, unhalt the project, fix the README.

# 3. Record what you decided. The entry stays open; a second answer replaces the first.
"$PGAI_AGENT_KANBAN_ROOT_PATH/scripts/inbox.sh" --project <name> answer --id INBOX-0001 --answer "split the task"

# 4. Close it: the entry moves to ## Done with its answer.
"$PGAI_AGENT_KANBAN_ROOT_PATH/scripts/inbox.sh" --project <name> close --id INBOX-0001
```

`--project` is required; `$PGAI_PROJECT_NAME` is never read in its place. `INBOX-0007`, `inbox_7` and `7` name the same entry. `inbox.sh --help` lists the exit codes; every refusal prints error, message and remedy and writes nothing.

The REST twins call the same functions:

```bash
# list
curl -sS "http://127.0.0.1:8300/projects/<name>/inbox"

# answer
curl -sS -X POST http://127.0.0.1:8300/operations/inbox-answer \
    -H 'Content-Type: application/json' \
    -d '{"project": "<name>", "id": "INBOX-0001", "answer": "keep"}'
```

`close` has no REST twin. Request and response shapes are in `docs/operator-api.md`; the file format is in `docs/overwatch.md`, "The operator inbox".

## The bug lifecycle

Every bug (and priority) file carries one `## Status`. Each status means one of four things: the bug is waiting to be worked, it is being fixed, it is waiting on a named human answer, or it is closed.

| Status | Set by | Leaves by |
|---|---|---|
| `open` | The filer (the template's default). Also: answering the item's inbox entry (from `needs-operator`), an RC unwind (from `running`), discovery retiring a stale bundle (from `running`, below), and `reset.sh` | Discovery bundles it (`running`), the re-file detector closes it (`duplicate`), or you close it |
| `running` | Discovery, when it bundles the item. Also the PM, for a ride-along (below) | The release step sets `done` when a DONE task of the shipped version's newest attempt claims it. Unclaimed, it is carried (below) |
| `needs-operator` | The PM, for an item it leaves out of every ticket because a human must answer first. Also discovery, for a carried item. Either one writes an inbox entry with the question | Answering the inbox entry returns it to `open`. Or you close it as `wont-do` or `duplicate`, or the re-file detector closes it (`duplicate`) |
| `done` | The release step, or `close.sh` (the default `--state`) | Closed |
| `wont-do` | You, with `close.sh --state wont-do` | Closed |
| `duplicate` | The re-file detector, or you with `close.sh --state duplicate` | Closed |

Bundling and the release step's promotion leave a `needs-operator` item alone, and intake refuses a new filing of its defect. To revive a closed item, `reset.sh --project my-app --key BUG-NNNN` sets it back to `open` and clears its `## Fixed In`, keeping the heading, so the changelog lists it as open and the release that fixes it again records its own version. Resetting a `needs-operator` item also closes its open inbox entries.

### Answering or closing a needs-operator item

The item's inbox entry carries its key as the source and the question to answer. Answer it, and the item is `open` again; the next discovery pass bundles it. Or drop it with `close.sh`, which also closes the item's open inbox entries:

```bash
# Answer: the bug returns to open, and the next bundle takes it.
"$PGAI_AGENT_KANBAN_ROOT_PATH/scripts/inbox.sh" --project my-app answer --id INBOX-0001 --answer "mirror fixed; retry the install"
"$PGAI_AGENT_KANBAN_ROOT_PATH/scripts/inbox.sh" --project my-app close --id INBOX-0001

# Drop it: not a defect the chain can fix.
"$PGAI_AGENT_KANBAN_ROOT_PATH/scripts/close.sh" --project my-app --key BUG-NNNN --state wont-do --note "operator-side install; nothing to change"

# Drop it: the same defect as a live bug. --note must name that bug.
"$PGAI_AGENT_KANBAN_ROOT_PATH/scripts/close.sh" --project my-app --key BUG-NNNN --state duplicate --note "duplicate of BUG-NNNN"
```

`--state duplicate` without a `--note` naming another existing item is refused (`close.duplicate_pointer_missing`, exit 1) and nothing is written. `close.sh --help` lists every exit code.

### Carried items become needs-operator

When a release ships without a DONE task claiming one of its bundle's items, that item stays `running` while its bundle closes. The item is now **carried**: the board marks it so. The next discovery pass converts each carried item to `needs-operator` and writes an inbox entry naming the bundle and any reason the bundle's PM task recorded. One line is printed per item:

```
converted BUG-NNNN-<slug>.md to needs-operator: carried from <bundle>; operator question INBOX-NNNN
```

A `running` item that no bundle lists at all is orphaned, not carried, and discovery offers it for bundling again as before.

A bug or priority bundle left `open` at a version at or below the last release is never planned, so it never holds the bundling slot. Discovery retires it: each item it lists that reads `running` is returned to `open`, then the bundle is closed `wont-do` with a close note naming its version and the last release, and the same pass bundles the returned items at the next free patch version. One line is printed per bundle:

```
retired <bundle> as wont-do: its version vX.Y.Z is at or below the last release vX.Y.Z; items returned to open: BUG-NNNN-<slug>.md
```

### One record per defect

A defect gets one live record. Two checks keep it that way.

**Intake refuses the same defect.** `intake.sh` refuses a `BUG-*` draft that reports the same defect as a bug at `open`, `running` or `needs-operator`. It exits 5 (`intake.same_defect`), names the live bug's ID and writes nothing. "Same defect" means one of two things:

- The draft's body cites that bug as the defect it reports, for example "same defect as BUG-NNNN", "duplicate of BUG-NNNN", "recurrence of BUG-NNNN" or "BUG-NNNN still reproduces". An ID mentioned in passing, or a remark on another bug's status such as "BUG-NNNN is still open", does not count.
- The draft's slug differs from that bug's only by re-file markers at its start or end. The markers are the re-file words (`again`, `redux`, `recurring`, `repeat`, `repeats`, `repeated`, `repeating`, `refile`, `refiles`, `refiled`, `refiling`), the ordinals from `second` to `tenth` and `2nd`, `3rd` and up, and one trailing counter (the `-3` in `lock-leak-3`). Two slugs that end in two different numbers name two defects: `login-returns-404` and `login-returns-500` are distinct, and so are `lock-leak-2` and `lock-leak-3`.

Every other word or number names the defect. `pane-shows-3-columns` and `pane-shows-4-columns` are distinct, and so are slugs that differ by `first`, `once`, `another` or `still`.

The filer cites the named bug instead. The rule is in `intake.sh --help`.

**Discovery closes re-filed duplicates.** Before it scans for bugs to bundle, discovery groups the live bugs by the same rule and closes all but one of each group as `duplicate`. The close note points at the record it keeps. The kept record is the lowest-numbered bug, or the lowest-numbered `running` one when the group has any. A `running` bug is never closed. One line is printed per closure:

```
closed BUG-NNNN-<slug>.md as duplicate of BUG-NNNN (<kept name>): <why>
```

## Per-Project HALT Workflow

Per-project HALT pauses one registered project while the rest of the chain keeps running. It is a peer of the global `HALT` flag, scoped to a single project's directory. Use it when one project needs to sit still — mid-investigation, mid-edit, or while you reshape its inputs — without freezing every other project on the kanban.

The architectural shape is documented in `ARCHITECTURE.md` under "Multi-Project Support". This section is the operator workflow.

### Halt one project

The flag file lives at `$KANBAN_ROOT/projects/<name>/HALT`. Set it with `scripts/halt.sh`; clear it with `scripts/unhalt.sh`.

```bash
# Halt the named project (replace <name> with the actual project name).
"$PGAI_AGENT_KANBAN_ROOT_PATH/scripts/halt.sh" --project <name>

# Resume.
"$PGAI_AGENT_KANBAN_ROOT_PATH/scripts/unhalt.sh" --project <name>
```

Substitute the real project name in place of `<name>`. The project name is the directory name under `$PGAI_AGENT_KANBAN_ROOT_PATH/projects/`, and it matches the `project_name` key in that project's `project.cfg [project]` section. To list registered projects:

```bash
ls "$PGAI_AGENT_KANBAN_ROOT_PATH/projects/"
```

Only the file's presence stops the project; `halt.sh` creates it empty. Over a HALT the chain wrote, `halt.sh` appends an operator mark instead, so OVERWATCH never clears or removes it; a `touch` adds no mark. A repair's own HALT that you set, touch or edit while the repair runs is kept when it ends, and one you touched or edited is marked as the operator's then, so no later sweep removes it ([overwatch.md](overwatch.md), "HALT flags").

### Verify the halt

Two ways to confirm a project is actually halted.

**Helper invocation.** Source the `pp_*` helpers and call `pp_project_halted`. It returns 0 (true) when the HALT file exists and 1 (false) when it does not, with no output.

```bash
KANBAN_ROOT="$PGAI_AGENT_KANBAN_ROOT_PATH" \
  bash -c 'source "$KANBAN_ROOT/scripts/lib/project_paths.sh"; \
    pp_project_halted "<name>" && echo "halted" || echo "running"'
```

Substitute the real project name for `<name>`. The command prints `halted` or `running`.

**Wake log.** The first firing of each chain role after you set the HALT starts the project's batch once, and that batch logs `per-project HALT present, skipping`. Later firings start no batch for the project while its halt marker is current, and their firing line names it: `project <name> skipped: HALT present at <path>` ("Cron and Wake Cadence", "Pre-checks"). Running projects produce a `beginning chain` line. The log lives in the single shared wake log with a per-project prefix, so grep the project name to filter:

```bash
grep "<name>" "$PGAI_AGENT_KANBAN_ROOT_PATH/logs/cron-pm.log" | tail -20
```

The wake script also tags each line with the agent that fired (`pm`, `coder`, `writer`, etc.), so check the log for the agent you expect to run against the project. If no wake has fired since you set the HALT, wait one cron tick or run the installed shim, `<root>/scripts/wake/claude.sh --agent=<agent>`, to see the next iteration's decision. The root need not be exported first: the shim reads it from `<root>/shell-env`, and when that file is missing or does not export it the shim refuses with `wake_entry.kanban_root_unset` and starts nothing.

### Global HALT versus per-project HALT

The two flags have different scopes and different precedence. Pick the one that matches what you want to pause.

| Flag | Path | Scope | When to use |
|---|---|---|---|
| Global `HALT` | `$PGAI_AGENT_KANBAN_ROOT_PATH/HALT` | Every chain agent across every project | Systemic problems, governance transitions, full-stop reviews |
| Per-project `HALT` | `$PGAI_AGENT_KANBAN_ROOT_PATH/projects/<name>/HALT` | Only the named project; other projects keep running | One project needs to sit still while the rest of the kanban ships |

The per-project file is also where every autonomous CM halt lands — see "When the chain halts" above for the response procedure. A file you did not create yourself under `projects/<name>/` is CM's, and it carries a comment header saying so.

Global HALT wins. If `$PGAI_AGENT_KANBAN_ROOT_PATH/HALT` exists, the wake scripts exit at startup before entering the per-project loop and no project iterates — per-project flags are not even consulted in that state. Per-project HALT only takes effect when the global flag is absent.

### When to reach for per-project HALT

- A specific project is mid-investigation and you do not want its chain to keep churning while you read its `bugs/`, `priority/`, or `release-state.md`.
- You are hand-editing requirements or queue files inside one project and want that project paused without freezing siblings that are mid-release.
- You want to drain one project's WORKING task without queuing new work for it. Touch the HALT file; the current task finishes; nothing new starts.

Per-project HALT does not change task states. Tasks already in WORKING stay in WORKING. Tasks in BACKLOG stay in BACKLOG. The flag only gates whether the wake script enters that project's chain on the next firing.

## HALT-AFTER — operator arm and resume

The grammar, drain semantics, auto-promotion behavior, and audit-entry shape for `HALT-AFTER` are documented in `team/roles/CM.md` under "HALT-AFTER (soft halt)." This section is the operator arm/resume walkthrough.

### File location and scope

`HALT-AFTER` is for one project. It lives at `$PGAI_AGENT_KANBAN_ROOT_PATH/projects/<name>/HALT-AFTER` and stops only the named project.

A `HALT-AFTER` file at the kanban root is ignored: it stops nothing, and the kanban never removes it. The wake log warns once a batch, and the attention pane shows the same warning, naming `scripts/halt-after.sh --project NAME` and `scripts/halt-global.sh` (which stops every project). Remove the file yourself.

### Arming

Write the desired event token into the project's file, `projects/<name>/HALT-AFTER`:

```bash
echo rc > HALT-AFTER          # halt after the current RC ships
touch HALT-AFTER              # empty file defaults to the rc token
echo writer > HALT-AFTER      # halt after WRITER queue idles
```

Valid tokens are `rc`, `rc:vX.Y.Z` (halt once that version has shipped), `pm`, `coder`, `writer`, `tester`, and `cm`. See the SOP-side "HALT-AFTER (soft halt)" section for full drain semantics.

### Operator resume

Resume is unchanged from a normal `HALT` resume. Promotion writes the project's own `HALT`, so remove it there:

```bash
# Resume after a HALT-AFTER auto-promoted to the project's HALT.
rm "$PGAI_AGENT_KANBAN_ROOT_PATH/projects/<name>/HALT"
```

The operator does not interact with `HALT-AFTER` at resume time — auto-promotion removed it when it created `HALT`. Only `HALT` remains, and removing `HALT` lets the next wake firing enter the chain again. When the project already has a `HALT`, promotion changes nothing: `HALT-AFTER` stays armed and converts on the first evaluation after that `HALT` is cleared. With `[overwatch] halt_after_auto_resume = true`, OVERWATCH clears a promotion `HALT` itself and leaves an inbox entry saying how to resume. See "When the chain halts" for the full operator response procedure.

## Why is this lane not moving?

`scripts/why.sh` is the first thing to run when a project looks stuck — before
you open a log, a task folder, or the dashboard. With no arguments it reports
the project `$PGAI_PROJECT_NAME` names when that is set, and walks every
registered project only when neither `--project` nor `$PGAI_PROJECT_NAME` is
given. Either way it prints one verdict line per project, carrying the verdict
word, the cause, and the remedy in the same sentence: a command printed
runnable where there is something to run, `none needed` where there is not.

```bash
scripts/why.sh                               # $PGAI_PROJECT_NAME's line if set, else every project's
scripts/why.sh --project my-app              # just this one
scripts/why.sh --project my-app --details    # that line, plus the diagnostic pane
```

The five verdicts and what each one asks of you, the exit-code table, and the
`--details` sections are documented once, in `docs/operator-commands.md` under
"why — one verdict per project, with its cause, its remedy, and an exit code."
Read the reference there. This section is the walkthrough around it: when to
reach for the verb, and what to do with what comes back.

### The daily check

Run it bare. Each line names one project, and the verdict word is the first
thing after the colon: `RUNNING`, `BLOCKED`, `HALTED`, `STUCK-LOCK` or `IDLE`.
A `RUNNING` line always carries evidence — the active task, its state, and how
many whole minutes it has held that state — so a lane that is picking work up
and putting it down again does not read as healthy just because something is
technically running.

Three verdicts want you: `BLOCKED` (a task named an obstacle and stopped),
`HALTED` (a project or fleet-wide `HALT` file, the operator stop file, a provider usage-limit pause, a missing dev tree, an unusable temp root or a `kanban.cfg` setting or `secrets` file every wake refuses to start on is holding the whole project; a missing dev tree holds that project alone, an unusable temp root or a refused setting every project) and `STUCK-LOCK` (work is
queued, but the project's lock is stale or carries no provenance record, so
nothing can pick the work up). `BLOCKED` names the task to open next, and its
remedy half is the `task-status.sh` command that returns the task to `BACKLOG`
once its obstacle is resolved; OVERWATCH's block triage may also requeue a
block it classifies as recoverable. `HALTED` names each stop and the command
that clears it: the unhalt or `rm -f` command, the `project.cfg` edit (or the
`git clone`) for a missing dev tree, and the `[paths] tmp_root` fix in
`kanban.cfg` for an unusable temp root, and the refusal's own remedy for a
refused setting. `STUCK-LOCK`'s remedy half is a
command: run the `release-locks.sh --release` command the line prints, exactly
as printed — it already carries `--force` when the release needs it. If the
lock wedges again, look at how its holder exits. `IDLE` and a healthy
`RUNNING` are ordinary operation.

### The second question

When the verdict is right but the cause is one layer down, add `--details` to a
single project. That pane answers six separate questions — who holds a lock,
what the queue tails look like against the tasks' real states, what the
dashboard's queue pane says, what standing posture is in force, what the
project's most recent discovery or gate refusal was, and when the install last
used docker.

The refusal section is the one to read carefully, because two of its answers
look alike and are not. A dual-channel refusal records itself to the refusal
ledger of the project in scope — the project the emitter is given, else the
command's `--project`, else `PGAI_PROJECT_NAME` — and `--details` reads the most recent one back with its
timestamp, the surface that raised it, and its `error`/`message`/`remedy`. A
refusal with no project in scope is recorded in no ledger: one raised at the
kanban root or before a project is resolved, and the project resolver's own
`project_resolve.not_found` and `project_resolve.ambiguous` refusals. A project
that has never recorded a refusal says so in words. A ledger that cannot be
parsed is a different answer entirely: the pane refuses rather than reporting
an absence of refusals it cannot confirm — so a missing pane is never evidence
of a clean lane.

### Watching it without watching it

The verb's exit codes are ordered by severity, and the all-projects walk exits
with the worst code it saw, which makes a single cron line a whole-fleet
monitor. The codes, the aggregation rule, and a worked cron line are in the
`docs/operator-commands.md` reference named above.

### The same verdicts on a dashboard

`GET /verdicts` on the operator REST API returns the same verdicts as JSON,
resolved through the same engine the CLI calls. A dashboard built on the
endpoint and a terminal running `why.sh` cannot disagree. See
`docs/operator-api.md`.

## Deferral campaigns — arm, honour, spend

The founding rule, and the canonical statement of the `[release]` keys and the
precedence order they resolve through, are in `team/SOP-core.md` under "Deferral
Posture"; the three verbs and their flags are in `docs/operator-commands.md`
under "defer, undefer, why." This section is the walkthrough between them: what
you type, what the chain does with it, and what you see while it is in force.

Reach for a campaign when you want low bugs to stop opening releases *for a
while* — through a feature push, an upgrade window, a holiday — without editing
config and remembering to edit it back. The campaign names the release it ends
at, and the chain spends it there on its own.

### What resolves, and in what order

Three `[release]` keys carry the posture. Their accepted values and defaults
belong to the configuration key reference — `HOW_TO.md` (in the repository
checkout) section 1.9 — and the rule they serve belongs to `team/SOP-core.md`. What you need at
the keyboard is what each one decides and where you may set it:

| Key | Decides | Settable in |
|---|---|---|
| `deferred_bugs` | Whether bugs are held back at all. | `project.cfg`, `kanban.cfg` |
| `deferred_bug_level` | The highest severity that waits. Anything above it still opens a bugfix RC. | `project.cfg`, `kanban.cfg` |
| `defer_piggyback` | Whether held-back bugs ride along when a bug above the level opens an RC. | `project.cfg`, `kanban.cfg` |

The resolver behind every surface that reports a posture
(`team/scripts/lib/defer_posture.sh`) walks four tiers for a key, highest
first: **the campaign file, then `project.cfg`, then `kanban.cfg`, then the
built-in default.** The first tier holding a value wins and the walk stops
there — which is why a wrong value sitting in `kanban.cfg` can be invisible for
months and then refuse the moment you delete the `project.cfg` line above it.
Only the tier actually landed on is validated; a bad value at a tier the walk
never reached is never read and never refuses.

The campaign tier is narrower than the other three, and that is the part worth
knowing before you arm one: **an armed campaign forces exactly two of the three
keys.** It sets `deferred_bugs` on and `deferred_bug_level` to low whatever
either config file says, because that pair is what the file's name promises.
`defer_piggyback` governs consolidation rather than which bugs wait, so a
campaign never touches it — it walks `project.cfg`, `kanban.cfg`, default on its
own, campaign or no campaign. A campaign therefore cannot switch piggybacking on
for you. If you want the ride-along, set it in config.

Two campaign files can exist and exactly one is ever read: a project's own
`projects/<name>/DEFER-LOW-BUGS` beats the fleet-wide
`$KANBAN_ROOT/DEFER-LOW-BUGS`, the same project-over-root scope rule `HALT`
uses. The resolver consults one file per resolution and names the one it used.

A campaign file it cannot read is never resolved as "no campaign in force." A
file with no parseable `until=` line, or an `until=` that is not well-formed
`vX.Y.Z`, refuses dual-channel and names the file by path — because the whole
point of the file is to force deferral on, and falling through to the config
tiers would quietly resolve to whatever they happen to say.

### Arming

```bash
scripts/defer.sh --project my-app --until v2.14.0
scripts/why.sh   --project my-app --details    # confirm what is now in force
```

`defer.sh` writes `projects/my-app/DEFER-LOW-BUGS`; what an armed campaign
forces, and what it deliberately leaves to the config tiers, is the SOP-core
rule.

`why.sh --details` is how you confirm the arm landed. Its `== posture ==`
section prints one line per resolved field, and every line carries in
parentheses the tier the value came from:

```
deferred_bugs=true (campaign file)
deferred_bug_level=low (campaign file)
defer_piggyback=true (kanban.cfg)
until=v2.14.0 (campaign file: /home/you/pgai_agent_kanban/projects/my-app/DEFER-LOW-BUGS)
```

A campaign that took effect reads `(campaign file)` beside the two keys it
forces and `(project.cfg)`, `(kanban.cfg)` or `(default)` beside
`defer_piggyback`, which it never forces. The `until=` line is where the file
is named by path, so the tier word and the path arrive together. With no
campaign in force that last line reads `until=(none) (default)` and the other
three name whichever config tier or default supplied them. That is the whole
check — you never need to open the file.

`defer.sh` and `undefer.sh` only ever touch the project-scoped file. A
root-scoped `$KANBAN_ROOT/DEFER-LOW-BUGS`, which speaks for every project that
has no file of its own, has no verb: a fleet-wide campaign is an operator
writing that file by hand.

### Honouring

Nothing else changes. Requirements decompose normally, priority intake runs
normally, and a bug **above** the level still opens a bugfix RC exactly as it
always did. What changes is discovery's bug step, and it narrates every
decision into the wake log:

| Log line | What happened |
|---|---|
| `deferring N bug(s) at or below level=low` | Those N were held back this tick. |
| `piggybacking N deferred bugs (trigger: BUG-XXXX high)` | A bug above the level opened an RC, so the held-back ones rode along on it. |
| `N bug(s) remain deferred at level=low; requirements queue not empty, hygiene sweep withheld` | Everything unhandled is deferred, but the chain still has requirements work to do. |
| `N bug(s) remain deferred at level=low; priority item <file> is waiting to be bundled first, hygiene sweep withheld` | Everything unhandled is deferred and the requirements queue is empty, but a priority item waits; the priority step bundles it on the same pass. Priority ingest off (`[versioning] max_priorities_per_run = 0`) never withholds the sweep. |
| `hygiene sweep -- bug queue and requirements queue both empty; bundling N deferred bug(s)` | Nothing else was left to do — no requirement and no priority item waiting — so the litter was bundled. |
| `deferral bound deferred_max_count=M exceeded -- N bug(s) deferred` | More than `deferred_max_count` bugs are deferred. |
| `deferral bound deferred_max_age_days=D exceeded -- oldest deferred bug BUG-XXXX-<slug> dated YYYY-MM-DD is N day(s) old` | The oldest deferred bug has waited longer than `deferred_max_age_days`. |
| `deferral bound exceeded; bundling N deferred bug(s) held at level=low` | A bound fired, so the deferred bugs were bundled with requirements still queued. |
| `WARNING severity field in <file> is missing or unparseable` | The bug's `**Severity:**` field is absent or not one of `low`, `medium`, `high` or `critical`. It is treated as above the level and stays a candidate — an unreadable severity is never quietly swallowed into "deferred." |
| `WARNING Date field in <file> is missing or unparseable ('<value>'); it never fires deferred_max_age_days` | The bug's `**Date:**` cannot be read, so it does not count toward the age bound. |

A piggybacked bug is marked on its own line in the bundle's `## Bundled Items`,
and PM consolidates those into hygiene tickets under the cap in
`team/roles/PM.md`. This is not the plan `ride_along` field described under
"Bundle mixing" below.

### Deferral bounds

The hygiene sweep bundles deferred bugs only when the chain has nothing else to
do. Two `[release]` keys cap the wait even while requirements are still queued:

| Key | Accepted | Default | Fires when |
|---|---|---|---|
| `deferred_max_count` | a non-negative whole number | unset (no bound) | more than this many bugs are deferred |
| `deferred_max_age_days` | a non-negative whole number | unset (no bound) | the oldest deferred bug's `**Date:**` is more than this many days ago (UTC) |

Both are checked only while deferral is on and every unhandled bug is
deferred; a bug above the level opens an RC on its own. When a bound fires,
discovery bundles every deferred bug that tick and prints the lines in the
table above, naming the bound. With neither key set, only the hygiene sweep
bundles deferred bugs.

```ini
# projects/my-app/project.cfg
[release]
deferred_bugs = true
deferred_bug_level = medium
deferred_max_count = 5
deferred_max_age_days = 30
```

They resolve `project.cfg`, then `kanban.cfg`, then the default, and a
campaign file never changes them. A value that is not a whole number is
refused (`defer_posture.invalid_<key>`), naming the file, and discovery
bundles nothing until it is fixed.

### Bundle mixing — bugs in a requirement RC

By default no bug rides in a requirement RC. Two `[release]` keys let the PM
add a few deferred bugs to one:

| Key | Accepted | Default | Effect |
|---|---|---|---|
| `bundle_mixing` | `separate`\|`ride-along` | `separate` | `separate` keeps bugs out of requirement RCs; `ride-along` lets the PM add them. |
| `ride_along_max` | a non-negative whole number | `3` | The most bugs one requirement RC may carry. Ignored under `separate`. |

Under `ride-along` a bug may ride only when both rules hold:

- **Severity.** No ride-along bug is `high` or `critical`. A missing or unrecognised severity is refused too.
- **File overlap.** No ride-along bug names a file that the requirement's `## Deliverables` names.

The PM lists its choice in the plan's `ride_along` field
(`team/pm-agent/README.md`, "Plan fields"). Before writing anything, the
materializer runs the plan lint, `team/pm-agent/lib/ride_along_lint.py`, which
checks `bundle_mixing`, the cap and both rules. A violating plan is refused
whole: it exits 1, names every finding (`ride_along_lint.<rule>`), and writes
no task folder, queue line or status. An accepted bug is listed in the
requirement's `## Bundled Items` with a `— ride-along` suffix and set to
`running`. The release then promotes or carries it exactly as a bundle item.
When a recovery returns the requirement to `open`, its ride-along bugs go back
to `open` with it and wait for its plan: discovery leaves a bug that an `open`
requirement above the last release lists out of every bundle, with one
`skipping <name>: listed as a ride-along ...` line, and offers it again once no
such requirement lists it (the requirement shipped, was set to `wont-do`, or
is at or below `## Last Released`).

The keys resolve like the deferral bounds, and a campaign file never changes
them. This is not `defer_piggyback`, which carries deferred bugs on a
*bugfix* RC that a bug above the level opened.

### Spending

You do not normally clear a campaign by hand. When a release at or past the
`until=` target ships, CM removes the project's campaign file as part of
finalizing that release and appends an audit block to the project's
`release-state.md`:

```
## Campaign Spend Event
- Timestamp: 2026-09-14T03:11:07+00:00
- Trigger: DEFER-LOW-BUGS campaign spend at ship of v2.14.0
- Until target satisfied: v2.14.0
- Resulting posture: resolves from project.cfg / kanban.cfg tiers (DEFER-LOW-BUGS removed)
```

A project that jumps straight past its target still spends the campaign — the
check is "at or past," not an exact match. With the file gone, the next
`why.sh --details` reports the config tiers instead, with no operator action in
between.

Two things the spend step deliberately does not do. It never touches a
root-scoped campaign file: that one speaks for every project, and one project's
release does not get to spend a fleet-wide promise. And it never fails a
release — a campaign file it cannot parse at ship time is left in place with a
warning, because by then the release has already tagged and a spend problem is
a finding, not a rollback.

To end a campaign before its target, run `scripts/undefer.sh --project my-app`.

### What you see while it is in force

**A per-project drill bar** carries a `BUGS DEFERRED` segment whenever that
project's posture is on and at least one of its open bugs is actually being held:

```
✋ BUGS DEFERRED 4 (<=low) until v2.14.0
```

The count is deferred open bugs, the level is the resolved
`deferred_bug_level`, and the `until` suffix appears only while a campaign file
is in force. A zero count renders nothing — the bar says "bugs are waiting" or
says nothing, never "zero bugs are waiting." Under `NO_COLOR` or a dumb
terminal the text is identical minus the glyph. The install-wide bar shows
`DEFER` segments instead: `DEFER GLOBAL` for a `kanban.cfg` or root campaign
deferral, counting every project that inherits it, then one `DEFER <project>`
per project whose own settings defer its bugs, each shown even at
`(0 waiting)`.

**Each deferred bug card** in the BUGS column carries the same `✋` glyph as a
suffix after its id — `BUG-NNNN ✋`, a single space, no glyph before the id —
so every card's id stays left-aligned in one column whether or not it carries
a glyph. The segment and the cards cannot disagree about which bugs are
waiting: both come from one resolver and one severity comparison, the same
pair discovery itself applies.

**An unreadable posture never renders as a posture.** If the campaign file
cannot be parsed, or a `[release]` value at the tier the chain landed on is
outside its accepted set, the segment reads with a warning glyph instead and
names the offending path:

```
⚠️ DEFER CONFIG UNREADABLE: /home/you/pgai_agent_kanban/projects/my-app/DEFER-LOW-BUGS
```

In that state every open bug card carries the warning glyph too, because the
code could not determine which of them would have been deferred — which is
exactly what discovery does with the same failure: it bundles nothing that
tick. Run `scripts/why.sh --project my-app --details` to get the full
dual-channel refusal, fix the named file, and the surfaces heal on the next
render.

## Project deep-verify hooks

Deep-verify is the tier for checks that are code. They cost no model tokens,
run when you ask or once a week, keep a ledger per project, and file their own
bugs. Nothing is built in: `scripts/deep-verify.sh` runs the project's own
**deep-verify hook** at the commit under test, reads which checks failed from
its output, records the verdict in the project's ledger, and files one bug per
failed check. What the hook checks is the project's business.

The tier never runs during RC verification. You run it from your shell, or the
weekly schedule does. Every flag and exit code is in
`docs/operator-commands.md`, "deep-verify, cold-build-now".

### Where a hook lives

The hook is found the way the release lifecycle hooks are ("Release Lifecycle
Hooks" below), through the same library. The first tier that yields a path
wins:

| Tier | Source label | Location | Use it when |
|---|---|---|---|
| (a) | `cfg` | `project.cfg [hooks] deep_verify_hook`: absolute, or relative to the dev tree | The check script already exists somewhere, in or out of the repository. |
| (b) | `kanban-side` | `$KANBAN_ROOT/projects/<name>/hooks/deep-verify.sh` | The hook belongs to this install, not to the project: an operator's own checks. |
| (c) | `in-repo` | `<dev tree>/.pgai/hooks/deep-verify.sh` | The hook should travel and be reviewed with the project's code. Run only when `project.cfg [hooks] allow_in_repo_hooks = true`; otherwise it is reported as found and not allowed, and never run. |

Which of a project's files belong in its repository's `.pgai/` folder and
which in its project folder is stated once, in "What lives where: the
repository's `.pgai/` folder and the project folder" below.

Every run prints the resolution line first. When the hook resolved at tier (a)
or (b), one `also found, not used` line follows it for each copy of the same
hook name at a lower tier, kanban-side first, then in-repo; a hidden copy is
only named, never run. An in-repo copy that is not allowed gets no such line:
the resolution line's found-and-not-allowed note names it.

```
deep-verify hook: $HOME/pgai_agent_kanban/projects/my-app/hooks/deep-verify.sh (source: kanban-side)
deep-verify hook: also found, not used: $HOME/src/my-app/.pgai/hooks/deep-verify.sh (source: in-repo)
```

```
deep-verify hook: none configured
```

A project with no hook is a stated fact, not a refusal: the run prints
`none configured`, runs nothing, records nothing, files nothing and exits 0.
There is no `_required` key. A kanban-side or `cfg` hook that is not executable
is skipped with a warning that names the `chmod +x` fix; an in-repo hook that
is not executable is refused, exit 1.

### What a hook receives

- **Working directory:** the commit under test — `PGAI_DEV_TREE_PATH` when you
  set it, else the project's dev tree.
- **Arguments:** every word after a bare `--` on the `deep-verify.sh` command
  line, unchanged (see "Hook arguments" below).
- **Seven variables:**

| Variable | Value |
|---|---|
| `PGAI_PROJECT_NAME` | The project name as registered in `projects.cfg`. |
| `PGAI_PROJECT_ROOT` | `$KANBAN_ROOT/projects/<name>/`. |
| `PGAI_DEV_TREE_PATH` | The commit under test; the same as the working directory. |
| `PGAI_KANBAN_ROOT` | The kanban install root. |
| `PGAI_DEEP_VERIFY_VERSION` | The tree's version: its `VERSION` file, else `git describe`, else `unknown`. |
| `PGAI_DEEP_VERIFY_COMMIT` | The short commit id of the tree's `HEAD`, or `unknown`. |
| `PGAI_DEEP_VERIFY_LOG_DIR` | A new, empty folder for this run, `$KANBAN_ROOT/projects/<name>/logs/deep-verify/<UTC stamp>/`. Keep logs and scratch files here. |

The hook runs as the leader of its own process group. Its output is shown live,
each line prefixed `[hook deep-verify] `, and saved to `output.log` in the
run's log folder, beside `result.json`.

### The three result lines

The hook reports by printing lines on standard output, each starting at the
line's first character. Everything else it prints is ordinary output.

```
DEEP-VERIFY-FAIL <check name> :: <reason> :: <log path>
DEEP-VERIFY-PARTIAL <reason>
DEEP-VERIFY-NOTE <text>
```

- `DEEP-VERIFY-FAIL` — one failed check. The hook names its own checks; a name
  holds no `::`. The log path may be empty.
- `DEEP-VERIFY-PARTIAL` — this run left part of the hook's checks out: an
  option or an authorization it needs was not given, or the host lacks
  something the check needs. A partial is never a failure and never files a bug.
- `DEEP-VERIFY-NOTE` — one line of detail kept in the ledger record.

### The four verdicts

| Verdict | When | `deep-verify.sh` exits |
|---|---|---|
| `passed` | Exit 0, no fail line, no partial line. | 0 |
| `failed` | One or more fail lines, whatever the exit code; or a non-zero exit with no fail line, which counts as one failed check named `hook` whose reason is the exit code and the last non-empty output line. | 1 |
| `partial` | No failed check, and at least one partial line. | 0 |
| `timed-out` | The time limit passed. Counts as one failed check named `hook`. | 1 |

### What a failed check becomes

Each failed check is one bug in the project's `bugs/` folder, severity medium,
naming the check, its reason, the hook's path and source tier, the hook
arguments, the commit and the log path. While an open, running or
needs-operator bug already names the same check, the run cites that bug and
files nothing; once it is closed, the next failure of that check files a new
one. A check that passes files nothing and closes nothing — the bug is closed
the usual way ("The bug lifecycle" above). Filing writes only the `bugs/`
folder, never `release-state.md`, a task, a queue or a HALT file, so a run
while an RC is open leaves that RC alone.

Every run that ran a hook appends one record to
`$KANBAN_ROOT/projects/<name>/deep-verify-ledger.md`: time, version, commit,
verdict, the hook's path and source, the hook arguments, the failed check
names, each partial reason and each note line. Read it with
`scripts/deep-verify-status.sh --project my-app` or `GET /deep-verify-status`.
The pre-release freshness check answers fresh only for a `passed` record of the
exact version inside its window (the section below).

### The time limit

`project.cfg [hooks] deep_verify_hook_timeout_seconds`, default `3600`. The
value is a positive whole number of seconds; anything else prints a warning and
takes the default, so a hook never runs unbounded. Past the limit the hook's
whole process group is stopped — SIGTERM, then SIGKILL after 5 seconds — and
the verdict is `timed-out`. The hook is over when its own process exits: a
process it leaves behind, even one holding its output open, is neither waited
for nor stopped.

### Hook arguments

Everything after a bare `--` goes to the hook unchanged:

```bash
scripts/deep-verify.sh --project my-app -- --quick 'two words'
```

`--image` and `--operator-approved` are hook options, never options of
`deep-verify.sh`. Given before the `--` they are refused before anything runs,
and the printed remedy is the same command with them moved after the `--`.

A scheduled run passes the hook the words of
`project.cfg [hooks] deep_verify_scheduled_args` (default empty), split as
POSIX shell words, ahead of any words after `--`. A value that is not shell
words — an unbalanced quote — refuses the scheduled run, naming the line.

### Running it

By hand, at any time, outside any RC:

```bash
# Run the hook once and record the result
scripts/deep-verify.sh --project my-app

# Print the resolution line and the command it would run; run and record nothing
scripts/deep-verify.sh --project my-app --dry-run
```

The REST twin is `POST /operations/deep-verify` with `project`, `scheduled`,
`dry_run` and `args`, the hook arguments as a list of strings
([operator-api.md](operator-api.md)).

Weekly, through `--scheduled`. It resolves the hook first, so a project with
no hook costs one line. It then checks `[release] deep_verify` (`weekly` or
`off`) and `deep_verify_offhours_window` (default `03:00-03:59` UTC); a run
that is not due starts nothing. Without `--project` it fans out over every
active project, so give each project its arguments in its own
`deep_verify_scheduled_args` rather than after a `--` on the shared line,
which every project's hook would receive:

```cron
# Sundays at 03:15, every active project
15 3 * * 0 $KANBAN_ROOT/scripts/deep-verify.sh --scheduled >> $KANBAN_ROOT/logs/cron-deep-verify.log 2>&1
```

"The per-project switch" below covers the two `[release]` keys, and
`docs/operator-commands.md` has the pseudocron form.

### What a hook must never do

- **Call a model.** The tier exists because its checks cost no tokens. A check
  that needs judgement belongs to TESTER, not here.
- **Touch the live kanban root.** Write only under `PGAI_DEEP_VERIFY_LOG_DIR`
  and scratch folders of your own. Never edit a task, queue, bug, ledger or
  config file there, and never run a kanban verb that changes state: recording
  and filing are `deep-verify.sh`'s job.
- **Wait for a person.** Never prompt or read standard input. A scheduled run
  has nobody to answer, and the time limit ends a hook that waits.

### The kanban's own hook

The kanban ships a hook for its own source tree,
`team/scripts/harness/deep-verify-hook.sh`, and its repository carries the
connection to it: `.pgai/hooks/deep-verify.sh` runs that checkout's harness with
every argument passed through. For a project whose dev tree is the kanban's
source, set `allow_in_repo_hooks = true` under `[hooks]` in that project's
`project.cfg`; no kanban-side hook file is needed. A `deep-verify.sh` in the
project folder's `hooks/` wins over the repository's, and the `also found, not
used` line names the copy it hides.

Every run of the hook has two parts:

- **The setup matrix**, first, on every run: `setup-matrix-check.sh
  --deep-verify` installs the kanban in each setup a user's machine can have
  and reports one check per setup, `setup-matrix/<cell>` (see "The matrix
  pattern" below). It starts no container and needs no authorization.
  `--cell NAME` (repeatable) runs only those cells; `--no-matrix` leaves the
  matrix out. Either makes the run `partial`.
- **The cold-build lane**, then: the container checks, which run only with the
  container tier's authorization and an image selection.

```bash
# The matrix alone (no --image and no authorization: the lane is partial)
scripts/deep-verify.sh --project <name>

# One cell
scripts/deep-verify.sh --project <name> -- --cell plain

# The matrix and the lane, every declared image
PGAI_CONTAINER_TIER=1 scripts/deep-verify.sh --project <name> -- --image all
```

The flags and exit codes are in `docs/operator-commands.md`, "deep-verify,
cold-build-now" and "setup-matrix-check". What the lane prints, and what each
result asks of you, is in "Deep-verify — the cold-build lane you drive
yourself" below.

### Writing one

The worked hook below is for an imaginary project, `acme`, whose `make install`
puts a command-line tool, `acme`, under a prefix. It has three checks: a clean
install of the committed tree into a scratch folder, the installed tool's
`--version`, and one sample run compared with a saved output. Each failure
prints one `DEEP-VERIFY-FAIL` line. A failed install stops the hook, because
the other two checks need it.

```bash
#!/usr/bin/env bash
# deep-verify hook for "acme", an imaginary project whose make install puts a
# command-line tool, acme, under PREFIX. Runs in the commit under test.
set -u
logs="${PGAI_DEEP_VERIFY_LOG_DIR:-$(mktemp -d)}"
src="$logs/src" prefix="$logs/prefix" status=0
fail() { echo "DEEP-VERIFY-FAIL $1 :: $2 :: $3"; status=1; }

# 1. A clean install of the committed tree into a scratch folder.
if ! { mkdir -p "$src" && git archive HEAD | tar -x -C "$src" &&
    make -C "$src" install PREFIX="$prefix"; } >"$logs/install.log" 2>&1; then
    fail clean-install "make install into a scratch folder failed" "$logs/install.log"
    exit 1
fi

# 2. The installed tool reports its version.
"$prefix/bin/acme" --version >"$logs/version.log" 2>&1 ||
    fail version "acme --version exited non-zero" "$logs/version.log"

# 3. One sample run matches its saved output.
"$prefix/bin/acme" convert samples/input.txt >"$logs/sample.out" 2>&1
diff -u samples/expected.txt "$logs/sample.out" >"$logs/sample.diff" ||
    fail sample-run "output differs from samples/expected.txt" "$logs/sample.diff"

exit "$status"
```

To give a project a hook, copy `projects/<name>/hooks/deep-verify.sh.example`
to `deep-verify.sh` in the same folder, replace the three checks with calls to
the project's own check scripts, and make it executable (`chmod +x`). Run it
with `--dry-run` first to see the resolution line.

### The matrix pattern

When the same thing must work in several setups — compilers, interpreter
versions, container images — run one short probe list in each setup and report
**one check per setup**, so a failure names the setup. A setup the host cannot
provide is a partial line, not a failure. Added to the worked hook before its
last line:

```bash
# The probe list: install, --version and the sample run, pass or fail.
probe() {
    make -C "$src" clean install PREFIX="$1" &&
        "$1/bin/acme" --version &&
        "$1/bin/acme" convert samples/input.txt | diff -q samples/expected.txt -
}

for cc in gcc clang; do
    if ! command -v "$cc" >/dev/null; then
        echo "DEEP-VERIFY-PARTIAL $cc not installed on this host"
    elif ! CC="$cc" probe "$logs/$cc" >"$logs/$cc.log" 2>&1; then
        fail "matrix/$cc" "the probe list failed with CC=$cc" "$logs/$cc.log"
    fi
done
```

A failure files one bug for `matrix/clang`, say, and the log names which probe
broke. The kanban's own example is `team/scripts/harness/setup-matrix-check.sh`:
one throwaway install per setup (a space in every path, two installs side by
side, no terminal, an old `python3` first on `PATH`, and more), the same probe
list in each, and one check per setup, `setup-matrix/<cell>`. Its cells, and
how to add one, are in `docs/operator-commands.md`, "setup-matrix-check". The
cold-build lane follows the same pattern, one check per engine and image flavor
pair, `cold-build/<engine>/<flavor>`.

## Deep-verify — the cold-build lane you drive yourself

The cold-build lane rebuilds every shipped container image from scratch, under
every container engine on the host. It is the only check in the system that can
see whether the artefact you ship actually builds on a stranger's machine.

It runs inside the kanban's own deep-verify hook, after the setup matrix, so
everything in "Project deep-verify hooks" above applies: the in-repository
hook that connects a project to it, the result lines, the verdicts and the
bugs. **It does not run during RC
verification** — TESTER starts no container engine — so an operator waiting for
an RC to confirm the images still build will wait forever. The tier's ledger
contract and freshness doctrine are in `docs/cm-release-reference.md`, "The
DEEP-VERIFY tier in full", and the promotion walkthrough is
[promotion-playbook.md](promotion-playbook.md). This section is the sequence of
actions between them.

### Is there a fresh green?

Ask the check rather than reading the ledger yourself. It is read-only — it
writes nothing and never starts the hook on your behalf:

```bash
scripts/deep-verify-freshness-check.sh --project my-app --version v2.14.0
```

Exit 0 means the most recent record is `passed` (or an older `built` record),
for exactly the version named, and inside the freshness window,
`kanban.cfg [release] deep_verify_freshness_window_days` (default 7). Exit 1
means it is not, and the message names which condition failed. The refusal
table further down maps each one to its remedy.

Every TESTER report also carries a `## Deep-Verify Freshness` line naming when
the lane last ran, against what tree state, and with what result — including
"never run" and "the last result was red." A project that ships no Dockerfiles
is the one exception: the lane has no subject there, and the report owes no
line.

### Running it

The lane is the operator-only container tier: run it from your own shell with
an image selection and the authorization, `PGAI_CONTAINER_TIER=1` (or
`--operator-approved`), both after the `--`. What that authorization guards is
described once, in `docker.md` in the repository checkout ("The container tier
is operator-only").

```bash
# Run the lane now for one project, outside any RC, every declared image
PGAI_CONTAINER_TIER=1 scripts/deep-verify.sh --project my-app -- --image all

# The same run, under its narrow name
PGAI_CONTAINER_TIER=1 scripts/cold-build-now.sh --project my-app --image all
```

`cold-build-now.sh` takes the container options itself and passes them to
`deep-verify.sh` after the `--`. Each run appends one record to the project's
ledger, and that record is what every later reader consults.

A run without the authorization, or from inside an agent wake, builds nothing:
the hook prints `DEEP-VERIFY-PARTIAL container tier not authorized` and the run
records `partial`, or `failed` when a setup-matrix cell failed. Because the
freshness check reads the most recent record, it then refuses until an
authorized run passes. With no `--image` and no
`kanban.cfg [release] container_images` default, the hook prints
`DEEP-VERIFY-PARTIAL no image selected` and the run records `partial`, or
`failed` when a setup-matrix cell failed. Every run and every skip leaves a
line in `logs/docker-use.log`, and `scripts/why.sh --project my-app --details`
shows the latest one.

For the weekly run, set the selection in the project's `project.cfg` and put
the authorization in the cron line you own:

```ini
[hooks]
deep_verify_scheduled_args = --image all
```

```cron
15 3 * * 0 PGAI_CONTAINER_TIER=1 $KANBAN_ROOT/scripts/deep-verify.sh --scheduled >> $KANBAN_ROOT/logs/cron-deep-verify.log 2>&1
```

### What each result asks of you

| Result | What it establishes | What you do |
|---|---|---|
| `passed` | Every setup-matrix cell passed, every selected engine and flavor pair built cold on this host, against this tree, and the cold tests passed. One note line per pair. | Nothing. The record speaks for that version until it ages out. |
| `failed`, check `setup-matrix/<cell>` | The kanban failed a probe in that setup; the line names the first failing probe and the cell log. | Nothing by hand: the run filed a bug for the check, or cited the live one. To reproduce it, run `setup-matrix-check.sh --cell <cell> --keep` from a checkout. |
| `failed`, check `cold-build/<engine>/<flavor>` | The engine worked and the build still failed — a defect in the tree. | Nothing by hand: the run filed a bug for the check, or cited the live one. Let the loop fix it, re-run against the fixed tree, and do not promote over it. |
| `failed`, check `cold-test/<test id>` | A cold test failed. | The same: the bug is filed or cited; do not file a second. |
| `partial`, `container tier not authorized` or `no image selected` | Nothing was built. | Re-run with the authorization and `-- --image all`. |
| `partial`, `matrix: …` | `--cell` ran only some cells, or `--no-matrix` left the matrix out. | Nothing, if that was the intent; a full run leaves out both options. |
| `partial`, a reason of the host | An engine was absent, a registry unreachable or pytest missing, so nothing was learned about those pairs. | Fix the host and re-run. No bug is filed against the build — no agent can install a container engine on your box. |
| `timed-out` | The lane ran past `[hooks] deep_verify_hook_timeout_seconds`. | Find why it overran, or raise the limit, and re-run. The run filed a bug for the check `hook`. |

A `partial` is not a weak red: it can never satisfy promotion, however recent.
Records written by the older lane-only runs keep their verdict words as
written — `built`, `failed-to-build`, `could-not-attempt` — and an old `built`
record still counts as fresh.

### The per-project switch

Two `[release]` keys govern the **scheduled** trigger and nothing else;
on-demand and pre-release invocations ignore both. `deep_verify` sets the
cadence. `deep_verify_offhours_window` sets the daily UTC window a scheduled run
may fire in, and a malformed value is skipped with a warning rather than
refused. Each resolves per project, highest first: the project's own
`project.cfg`, then `kanban.cfg`, then the default (`weekly`, `03:00-03:59`). So
`deep_verify = off` in `kanban.cfg` turns the schedule off for every project
that does not set its own value, and a project's `project.cfg` can turn it back
on or off for that project alone. Accepted values and defaults are the
configuration key reference's — `HOW_TO.md` section 1.9.

The default is opt-out rather than opt-in, deliberately: a check that runs only
when somebody remembers to enable it is a check that stops running. Set the
cadence off for a project with no hook worth a weekly run, or one whose
operator has decided the weekly cost is not worth paying.

This kanban's own project is the worked example of the second case. It ships
three Dockerfiles, and `$KANBAN_ROOT/projects/pgai-agent-kanban/project.cfg`
nonetheless carries:

```
[release]
max_rc_retries = 1
deep_verify = off
```

That setting costs nothing on a scheduled tick — no hook, no container engine,
no ledger write, one narration line, exit 0. It also has one consequence that is
easy to miss and expensive to discover at the wrong moment: **turning the
schedule off does not turn the pre-release check off.** Nothing will have run to
satisfy that check, so a public tag for this project needs an explicit on-demand
run first. An unrecognized value is never resolved into a guessed mode; the
scheduled invocation refuses dual-channel and runs nothing.

### Satisfying the pre-release refusal

The freshness check is a named step in the promotion playbook, run before a
public tag is pushed. Each refusal exits 1 and prints a dual-channel error
contract whose machine key is greppable and whose remedy line is runnable as
printed. What each one asks for:

| Refusal key | What it found | Remedy |
|---|---|---|
| `freshness_gate.no_record` | The tier has never run for this project. Silence is not a pass. | Run the hook, then re-run the check. |
| `freshness_gate.hook_failed` | The last run failed one or more checks, each already filed as a bug. | Let the loop fix the failed checks, re-run the hook against the fixed tree, re-run the check. Do not promote over it. |
| `freshness_gate.hook_partial` | The last run left part of its checks out. | Re-run the hook with what the partial reasons say it was missing. |
| `freshness_gate.hook_timed_out` | The last run was stopped at its time limit. | Find why it overran, or raise `deep_verify_hook_timeout_seconds`, and re-run. |
| `freshness_gate.failed_to_build` | The last record is an older lane-only record of a tree defect. | Let the loop fix the build, re-run the hook against the fixed tree, re-run the check. |
| `freshness_gate.could_not_attempt` | The last record is an older lane-only record that learned nothing about whether the images build. | Re-run the hook on a host with a working container engine and reachable registries. |
| `freshness_gate.stale_record` | Green, but for a different version, or past the window, or both. The message names which. | Re-run the hook against the tree being promoted. |
| `freshness_gate.ledger_unreadable` | The ledger exists but its most recent record does not parse. | Repair or remove the malformed record by hand, then re-run the hook. |
| `freshness_gate.unregistered_project` | The `--project` name is not in `projects.cfg`. | Correct the name. |

A malformed ledger refuses rather than reporting never-run, so a parse failure
can never be mistaken for a clean slate. The full walkthrough for each refusal,
with the worked error-contract output, is step 0 of
[promotion-playbook.md](promotion-playbook.md).

## Code graph

The code graph is an index of a checkout's definitions and of the calls,
imports and `source` lines that join them. Its verb, `code-graph.sh`, has
fifteen subcommands. The everyday ones answer without a tree scan: `search`
and `where` find where a symbol is defined, `callers` and `callees` what calls
it and what it calls, `file` what one file defines, and `tests-for` the tests
that reach it. Given a change, `impact` names what it touches: the changed
symbols, their callers and the tests that cover them. It also measures how
much of the checkout it can read, and refuses to answer where an empty answer
would mislead.

Two prepared answers sit on top: the repo map, the root's most-referenced
definitions, and the context pack, what the graph knows about named symbols
and files. PM prompts carry the map and CODER prompts the pack; see "The repo
map and the context pack". Each build also records where the project's
Markdown docs name a definition or a file, and the file paths they name that
no file has; see "Doc links". WRITER and TESTER prompts carry the docs that
mention what the RC changed; see "The doc list".

You query it with `scripts/code-graph.sh`
or its read-only REST routes. Every CODER, WRITER, TESTER and PM dispatch
builds or refreshes the graph of its checkout and tells the agent what it
offers. The verb's subcommands, output, exit codes, cache path and rebuild
steps are in [operator-commands.md](operator-commands.md), "code-graph".

Use `search` when you know only part of a name: `search 'rect area'` lists
every definition whose name or qualified name contains both words, best
first. Use `where` when you know the exact name; it answers for that name
alone. A `search` that matches nothing answers as a `where` miss does, so
`not indexed` means the same from either.

### What it indexes

A build reads the root's files from `git ls-files -co --exclude-standard`
(tracked files, plus untracked ones not ignored). Outside a git work tree it
walks the root instead, skipping `.git`, `__pycache__`, `node_modules` and
virtual environments. Symlinks are skipped. A file in no programming language
the registry knows (Markdown, JSON, YAML, text) is not source and is not
counted. Markdown docs are read separately, for their mentions; see "Doc
links".

**Submodules and nested repositories are not read.** `git ls-files` lists a
submodule, or a git repository nested untracked in the checkout, as one entry,
so the graph reads none of its files. `status` names each on a `not read:
<dir> (submodule)` or `<dir> (nested repository)` line, and while one is
listed, a `where`, `callers` or `tests-for` answer carries an `incomplete:`
line naming it, since a file there could define or call the subject. A walk
outside git reads into a nested repository like any other directory.

- **Python**, read with the standard library's `ast`: modules, classes,
  methods and functions, with qualified names like `pkg.mod.Class.method`.
  Edges: `imports`, and `calls` for every callee that is a name or an
  attribute, plus decorators and class bases. A function named `test_*`, or a
  module under a `test`/`tests` directory or named `test_*`/`*_test`, is a
  `test` node with a `tests` edge to each name it mentions. A file `ast`
  cannot parse is `unparsed` and counts as not indexed: it lowers the Python
  coverage (whose reason lists up to three distinct parser messages), an
  answer it could affect carries `incomplete:`, `min_coverage_pct` can rule
  the graph out, and `file <path>` gives the parser's message.
- **Bash**, read with `tree-sitter` and the `tree-sitter-bash` grammar:
  functions, `calls` (each command's first word), `sources` (`source` and
  `.`), and `invokes` (`bash <path>`, `sh <path>`, `./<path>`,
  `python3 -m <module>`). Error regions the parser recovered from make the
  file `error-nodes(N)` and never stop a build. When `tree_sitter` or `tree_sitter_bash` will not
  import — missing, or present but failing with any `ImportError` — a pattern
  extractor reads bash instead and records the same nodes and edges. `status` then shows `bash: patterns`. The pinned versions are in
  `requirements.txt`.
- **C, Go, Java, JavaScript, Rust and TypeScript**, read with tree-sitter's
  language pack and one tag query per language: functions, classes and
  methods, a method qualified by its type (`src/tally.rs::Tally.record`), with
  `calls` and `imports` edges. Error regions make the file `error-nodes(N)`. A
  call into another file stays a bare-name reference, which `callers` and
  `tests-for` match against a definition of that name in the same language.
  These need the optional language pack; see "The optional language pack".
- **Any other language** a project's own extractor reads; see "Project-side
  extractors".

**Node kinds:** `file`, `module`, `script`, `function`, `method`, `class`,
`test`, `external`. An `external` node is a name an extractor saw called but
never saw defined. **Edge kinds:** `defines`, `calls`, `imports`, `sources`,
`invokes`, `tests`. After every file is read, the builder joins a reference in
one file to its definition in another: a Python imported name (followed
through a package's own re-export, aliased and star re-exports included, up
to four modules deep; when nothing else resolves it, looked up under each
plain source folder, a folder with no `__init__.py` inside no package, such
as `src`, and joined when exactly one matches and its first part is no
standard library module), a bash call to a function defined elsewhere, and a
`source` or invoked path whose file name is unique in the root, never to the
file that holds the path. A call the source does not spell out by name, such
as `handlers[key]()`, is not an edge.

### The three states

Every build takes a census first: per language, the files an extractor read
(covered) and the files none could (uncovered). The *main language* is the one
with the most code lines. The first rule that holds decides the state:

| Rule | State |
|---|---|
| An `enabled` or `min_coverage_pct` value is not one its key accepts | `unavailable` |
| `enabled = false` | `unavailable` |
| No file of the main language was read | `unavailable` |
| Covered source files are below `min_coverage_pct` of all source files | `unavailable` |
| Some source file is uncovered | `partial` |
| Every source file was read, or there is none | `available` |

What each state means for an agent reading an answer:

- **`available`** — an answer covers the whole root. `no indexed file calls
  greet` means no file in the root calls it by name.
- **`partial`** — answers about covered files hold. Where a file the graph does
  not read could add a hit, the answer carries an `incomplete:` line naming the
  language. A symbol defined only in an uncovered file answers `not indexed`
  (exit 4). An agent treats `incomplete:` and `not indexed` as a cue to scan the
  tree. **"Not indexed" is never "no callers".**
- **`unavailable`** — every question exits 3 and prints the reason. A
  `refresh` or `rebuild` builds no graph: it removes any earlier graph of that
  root and its `roots/index.tsv` line, and writes `roots/<hash>/verdict.json`
  with the root, commit, time, state and census. The agent scans the tree.

`status` prints the state with the reason and the figures that decided it. It
reports a missing graph without building one.

### What a dispatch tells the agent

Before a CODER, WRITER, TESTER or PM prompt goes out, the wake builds or
refreshes the graph of the dispatch's checkout root. For CODER and WRITER that
is the task worktree, for TESTER its detached worktree, and for PM the
project's dev tree. The result goes on a line of its own beside the prompt's
working-directory line. CM, PO and OVERWATCH prompts carry nothing about the
graph. How the prompt reaches the agent is "How a dispatch delivers its
prompt".

An `available` or `partial` graph gets the full paragraph (example values):

```
Code graph: available — every source language is indexed: python, bash.
Root: /srv/checkout
Verb: /home/op/pgai_agent_kanban/scripts/code-graph.sh --project my-app --root /srv/checkout SUBCOMMAND (search TEXT, where SYMBOL, callers SYMBOL, callees SYMBOL, file PATH, tests-for SYMBOL, docs-for SYMBOL or --file PATH, refresh)
coverage: python 100% bash 100%
Rule: ask the graph first (`search`, `where`, `callers`, `callees`, `file`, `tests-for`); scan the tree only when this paragraph says `unavailable`, an answer says `not indexed`, or an answer for a bash function or a file path is empty, and say so in `## Summary`; run `refresh` after your own edits before relying on an answer.
```

The first line carries the state's reason. The verb's usage names
`docs-for SYMBOL or --file PATH` only when the graph's docs are indexed ("Doc links");
otherwise it goes from `tests-for SYMBOL` straight to `refresh`. For a
`partial` graph the coverage line ends `(N files not indexed)`. An
`unavailable` graph gets one sentence, with no verb and no rule, and the
agent reads the tree as it would without a graph:

```
Code graph: unavailable (<reason>), so read and search the tree as usual.
```

A dispatch with no checkout root, such as a workflow with no git or a project
with no dev tree, builds nothing. Its sentence gives the reason
`this dispatch has no checkout root`.

Each dispatch logs one line to the wake log:

```
task <TASK-ID>: codegraph: <state> root=<path> build=<seconds>s
```

`<state>` is `available`, `partial` or `unavailable (<reason>)`. The graph
never fails a dispatch: a failed build, a refused root and an invalid
`[codegraph]` value each give `unavailable` with their reason. If the graph
module cannot run at all, the prompt goes out unchanged and the line reads
`codegraph: unavailable (the graph call failed with exit status N: ...)`.

For a CODER or WRITER dispatch whose project's targeted test command holds
`{tests_for_changes}`, the line after the graph paragraph carries the
resolved command, and the wake log gets one `targeted tests:` line; see
"Project test runners", "`{tests_for_changes}`".

A PM prompt also carries the repo map, and a CODER prompt the context pack,
after those lines; see the next section. A WRITER or TESTER prompt carries
the doc list after them; see "The doc list".

### The repo map and the context pack

Both read the ranks, signatures and doc lines the build stored, so neither
opens a source file. Each has a line budget that is a hard cut on everything
it prints, its coverage line included, never a target.

**The repo map** lists the root's definitions (never `external` names),
highest rank first, cut at the budget and grouped by file. The rank is
a PageRank-style score over the `calls`, `imports`, `sources` and `invokes`
edges, computed once by every build and refresh and stored with the graph.
The same graph always gives the same map. Each line is `kind qualified_name
file:line`, with the signature when the graph has one.

**The context pack** covers the symbols and files it is given. For each
definition they reach, it shows the definition line and signature, the doc
line, and the direct callers, callees and tests. When the graph's docs are
indexed and a doc mentions the definition, a `docs:` line after `tests:`
names each mention as `doc:line`, by path then line, at most ten and then
`and N more`; an entry no doc mentions has no `docs:` line. A name the graph
does not hold is listed on the `not indexed:` line, never dropped. Over the
budget, the lowest-ranked definitions are left out whole, and a `docs:` line
counts like any other.

Signatures and doc lines come from the Python extractor (the `def` or `class`
line and the docstring's first line) and the bash extractors (the first line
of the comment directly above a function, as its doc line). Other languages
record neither. Output formats are in
[operator-commands.md](operator-commands.md), "map and pack".

**In a dispatch.** When the graph is `available` or `partial`, a PM prompt
carries the dev tree's repo map after the graph paragraph. A CODER prompt
carries the context pack of what its task README names in `## Inputs` and
`## Required Output`: each file path under the worktree, and each backticked
name the graph defines. A README that names none of these, or none that is
indexed, gets no pack. No other role gets either. Each block starts with a
heading line, and its budget (`map_budget_lines`, `pack_budget_lines`) counts
every line of the block, the heading included. For example, a map block under
a budget of 8:

```
Repo map: the most-referenced definitions by rank, grouped by file, at most 8 lines.
function shapes.geometry.area shapes/geometry.py:4 def area(width, height)
class shapes.geometry.Rectangle shapes/geometry.py:14 class Rectangle
function shapes.geometry.perimeter shapes/geometry.py:9 def perimeter(width, height)
function lib/common.sh::log_info lib/common.sh:4
function lib/common.sh::greet lib/common.sh:8
function shapes.report.main shapes/report.py:11 def main()
coverage: python 100% bash 100%
```

A pack block starts `Context pack: the definitions this ticket names, with
their callers, callees and tests, at most N lines.` Each dispatch logs one
line for each block it could carry (example values):

```
task <TASK-ID>: repo map: added 37 of 200 lines (budget from default) root=<path>
task <TASK-ID>: context pack: added 42 of 150 lines for 2 files and 1 symbol (budget from default) root=<path>
task <TASK-ID>: context pack: not added (the ticket names no file under the root and no symbol the graph defines) root=<path>
```

Neither ever fails a dispatch. When one cannot be read, the prompt goes out
without it and the line says `not added` with the reason.

**Switching either off for one project.** Set its budget to `0` in that
project's `project.cfg`. This example switches off both:

```ini
[codegraph]
map_budget_lines = 0
pack_budget_lines = 0
```

`0` switches off only the dispatched block: the log line reads `repo map: off
(map_budget_lines = 0 in <file>)` or `context pack: off (...)`. The graph
paragraph is unchanged. `code-graph.sh map` and `pack` and their REST routes
still answer, using the built-in default (200 or 150) when no
`--budget-lines` is given. To switch either back on, remove the line or set a
positive budget.

### Doc links

Every build, `refresh` and `rebuild` reads the project's doc files after the
source and records where each one names a definition or a file the graph
holds, and each file path it names that no file has. The graph keeps a doc's
path, hash and line count and each mention's line and token, never the doc's
text. `scripts/code-graph.sh docs-for` lists them, for a symbol, a file, a
change, or every unresolved path; its output and exit codes are in
[operator-commands.md](operator-commands.md), "docs-for". To see which paths
your docs name that are gone:

```bash
scripts/code-graph.sh --project my-app docs-for --unresolved
```

**A report that gates nothing.** An unresolved path, a doc pass that fails,
and `doc_links = false` never fail a build, a dispatch, a merge or a release,
and never change the graph's state, coverage, ranks or any other answer. A
doc pass that fails leaves `status` reading `docs: not indexed (<reason>)`;
the next `refresh` runs it again.

**Doc files.** A doc file is a file in the build's own listing (see "What it
indexes") whose root-relative path matches a `doc_paths` pattern and no
`doc_exclude` pattern. Patterns are comma-separated and shell-style, matched
case-sensitively against the whole root-relative path, with `*` matching
across `/`. The defaults are `doc_paths = *.md`, every Markdown file at any
depth, and `doc_exclude = CHANGELOG.md, release-notes/*`. A doc file over 1 MB
is skipped unread and counted as `skipped` in `status --json`. Doc files are
not source: they never count toward coverage, the census, files seen, sizes
or the state.

**What is matched.** Only code text, the inside of a code span or a fenced
block. Each token there, a run of letters, digits and `_ . / -` with a
leading `./` and a trailing `.` removed, is a mention when it names exactly
one thing in the graph, by one of:

- a definition's qualified name, such as `inventory.stock.restock`;
- a file's root-relative path (`team/scripts/code-graph.sh`), a trailing
  part of it that starts at a directory boundary and holds a `/`
  (`scripts/code-graph.sh`), or its base name with the extension
  (`code-graph.sh`), when only one file matches; the mention is of the file's own node, such as its `module` or
  `script` node;
- a definition's bare name of four or more characters that only one
  definition bears, such as `restock`.

A token that names two or more things, across all three, is not recorded.
A token that holds a `/`, ends in an extension some indexed file has, and
that no file in the listing equals or ends with at a directory boundary is
an **unresolved** path: `src/gone.rs` when no file's path is `src/gone.rs`
or ends in `/src/gone.rs`.

**What is not matched.**

- Prose: a name outside backticks or a fence is never read.
- Formats other than Markdown: every doc file is read by Markdown's code-span
  and fence rules, so point `doc_paths` at Markdown.
- A token starting with `/` or `~`, a token written right after `$` (a shell
  variable such as `$KANBAN_ROOT/scripts/wake-now.sh`), a bare name under four
  characters, and a bare name or base name more than one definition or file
  shares.
- Flags, config keys and REST routes: they are not definitions, so naming one
  records nothing, unless the same token also names one definition by the
  rules above.
- A path whose extension no indexed source file has, such as
  `manual/setup.md`: it is never unresolved, so links between docs are not
  checked.
- Docs outside the checkout root, and files the build's listing leaves out.
- Missing mentions: `docs-for` lists the mentions there are, never a doc that
  should name something and does not.

**Switching doc links off for one project.** Set `doc_links = false` in that
project's `project.cfg`:

```ini
[codegraph]
doc_links = false
```

The next build or `refresh` skips the doc pass and leaves the doc tables
empty. `status` prints `docs: off`, and `docs-for` exits 3. The graph and
every other answer are unchanged. To switch back, remove the line or set
`true`, then `refresh`.

To leave some docs out instead, list them in `doc_exclude`. A project's value
replaces the default rather than adding to it, so keep the default patterns
(example directory):

```ini
[codegraph]
doc_exclude = CHANGELOG.md, release-notes/*, docs/archive/*
```

### The doc list

A WRITER or TESTER prompt carries the docs that mention what the RC changed,
after the graph paragraph and any targeted-test line. No other role gets it.
Example values:

```
Docs that mention this RC's changes:
manual/stocking.md: 3 restock, 5 inventory.stock.restock
manual/guide.md: 16 restock
unresolved manual/paths.md:3 scripts/gone.sh
docs: 6 files, 10 mentions, 1 unresolved
```

- **What it lists.** The `docs-for --for-changes` answer
  ([operator-commands.md](operator-commands.md), "docs-for"): one line per
  doc naming each mention's line and token, the doc with the most mentions
  first and ties by path; then one `unresolved` line per path a doc names
  that the change deleted or renamed away; then the docs line `status`
  prints.
- **Its base.** The change runs from the merge base of the worktree's `HEAD`
  with the project's prefixed main branch (`ai_main` under the `ai_` prefix)
  to `HEAD` and its working tree. It holds every commit on the RC branch and
  none made on the main branch after the RC branched. `docs-for
  --for-changes` without `--base` reads from a different default base
  ("impact" in operator-commands.md).
- **When it is added.** Only when the graph is `available` or `partial`, its
  docs are indexed, and at least one doc mentions what changed. An RC with
  no change yet, a change no doc mentions, `doc_links = false`, docs not
  indexed and an unavailable graph each add nothing, and the prompt is as it
  would be without the list.
- **Its budget.** `doc_list_budget_lines` (default `60`, see
  "Configuration") counts every line, the heading included. A list over it
  drops whole doc lines from the end, fewest mentions first, then unresolved
  lines, keeps the docs line, and ends with one line naming how many were cut
  and the question that lists them all (example value):

  ```
  cut: 3 docs past doc_list_budget_lines = 6; docs-for --for-changes --base <commit> lists every one
  ```

  `<commit>` is the full merge-base commit. A budget of 2 drops the docs line
  too; at 1 a list that does not fit adds nothing.

Each WRITER and TESTER dispatch with an `available` or `partial` graph logs
one line (example values):

```
task <TASK-ID>: doc list: added 5 lines root=<path>
task <TASK-ID>: doc list: off (doc_list_budget_lines = 0 in <file>) root=<path>
task <TASK-ID>: doc list: not added (no file changed since the merge base 1a2b3c4d5e6f of HEAD with ai_main) root=<path>
```

A budget that is not a whole number logs its warning first and uses `60`.
The list is read from the graph as built, so it builds nothing, and its read
is not counted among the task's graph queries. It never fails a dispatch:
when it cannot be read the prompt goes out without it and the line says
`not added` with the reason; when the module cannot run at all the line
reads `doc list: not added (the doc list call failed with exit status N:
...)`.

**Switching it off for one project.** Set its budget to `0` in that
project's `project.cfg`:

```ini
[codegraph]
doc_list_budget_lines = 0
```

The project's WRITER and TESTER prompts then carry no doc list, and the log
line reads `doc list: off (...)`. The doc pass still runs: the graph
paragraph still names `docs-for SYMBOL or --file PATH`, and `docs-for` and its REST route
still answer. To switch it back on, remove the line or set a positive
budget. `doc_links = false` also keeps the list out, but skips the doc pass
as well ("Doc links").

### The build time box

`dispatch_build_seconds` in `kanban.cfg [codegraph]` (default `60`) is the
longest a dispatch, or the RC prebuild below, waits for a build. Past that
limit the build is stopped, the root's previous graph stays whole, and the
dispatch goes ahead with the state `unavailable (build exceeded N s)`.

A refresh reads only the files that changed. A root with no graph gets a cold
build instead, and a task worktree has none until its first dispatch builds
one. When a cold build outgrows the box:

- **Raise `dispatch_build_seconds`** in `kanban.cfg`. Task worktrees need
  this, because each task's build is cold.
- **Build the root by hand**, with no time box:
  `scripts/code-graph.sh --project my-app rebuild` for the dev tree, or add
  `--root <path>` for another checkout. Later dispatches of that root only
  refresh it.

### The RC prebuild

`cm/open-rc.sh` opens the RC and puts the dev tree back on the main branch,
the commit the RC branch was cut from. It then builds or refreshes the dev
tree's graph under the same time box. PM dispatches and the dashboard's
code-graph rows read that root, so they pay for a refresh, not a cold build.
open-rc prints one line:

```
[cm-open-rc] codegraph: <state> root=<path> build=<seconds>s
```

A failed or over-time build changes neither the exit status nor
`release-state.md`, and the RC stays open.

### Health

OVERWATCH's hourly sweep checks every project's dev-tree graph, repairs it
with `refresh` or `rebuild` within the build time box, removes caches whose
root no longer exists, and records the result. **Nothing is required of
you:** there is nothing to set up and nothing to run. The probes, repairs
and inbox entry are in [overwatch.md](overwatch.md), "The code-graph health
check".

The dashboard's `CODE GRAPH` rows and `GET /agent-metrics` show the last
check as a Health field (ages are examples):

| Health | Meaning |
|---|---|
| `healthy, checked 14m ago` | Every probe passed at the last check, 14 minutes ago; nothing was repaired. |
| `repaired, checked 14m ago` | A `refresh` or `rebuild` ran and every probe then passed. |
| `degraded (<reason>)` | A probe still fails after the repairs; the reason names it. An operator-inbox entry with source `code-graph-health` gives the fix, and the check closes it once the graph is healthy again. Agents carry on, scanning the tree. |
| `n/a` | The graph does not apply: `enabled = false`, or unavailable by a coverage rule ("The three states"). Nothing is probed. |
| `not checked` | No check has run for this project yet. |

A run that found another build of the root under way shows
`build in progress`; the next sweep decides. `code-graph.sh status` prints
the same verdict on its `health:` line, with the UTC time of the check.

### Removing root caches

Each checkout root's cache is a directory under
`projects/<name>/codegraph/roots/`. A built root's directory holds
`graph.sqlite` and the root has a line in `roots/index.tsv`. An unavailable
build leaves only `verdict.json` in the directory, with no `graph.sqlite` and
no `roots/index.tsv` line ([operator-commands.md](operator-commands.md),
"Where the cache lives").

- **Teardown.** When a task worktree is torn down, its cache directory and any
  index line are removed too, a `verdict.json`-only cache included. A removal
  that fails prints one warning and does not change the teardown's result.
- **Cleanup sweep.** `cleanup.sh` Step 6b removes each cache whose recorded
  root no longer exists, whether `roots/index.tsv` or the cache's own
  `verdict.json` records it. It keeps every cache whose root still exists,
  including the dev tree's. It logs the count as
  `code-graph root caches removed: N (root no longer exists)` and as
  `root_caches_removed` in the run summary. With `--dry-run` it names each
  cache it would remove and removes none.

### Turning the graph off for one project

Set `enabled = false` in that project's `project.cfg`:

```ini
[codegraph]
enabled = false
```

The project's graph is then `unavailable`: a build removes any earlier graph
of the root and writes only `roots/<hash>/verdict.json`, and every question
exits 3. Each of the
project's dispatch prompts gets only this sentence (example path):

```
Code graph: unavailable ([codegraph] enabled = false in /home/op/pgai_agent_kanban/projects/my-app/project.cfg: the code graph is turned off for this project), so read and search the tree as usual.
```

To offer the graph again, set `enabled = auto` or remove the line. The next
dispatch builds the graph again.

### Configuration

**`[codegraph]`** — `enabled`, `min_coverage_pct`, `map_budget_lines`,
`pack_budget_lines`, `doc_list_budget_lines`, `doc_links`, `doc_paths` and
`doc_exclude` are read from the project's `project.cfg` first, then
`kanban.cfg`, then the default. `dispatch_build_seconds` is read from
`kanban.cfg` only. All nine are optional.

| Key | Default | Accepted | Effect |
|---|---|---|---|
| `enabled` | `auto` | `auto` \| `true` \| `false`, any case | `auto` and `true` apply the state rules above; `false` makes the graph unavailable for the project. |
| `min_coverage_pct` | `80` | a number from 0 to 100; a fraction and a trailing `%` are accepted | The least share of source files the graph must read to be offered. `0` turns the floor off; `100` makes any unread source file unavailable. |
| `dispatch_build_seconds` | `60` | a positive whole number of seconds | The build time box above. Any other value uses the default, with one warning naming the key. |
| `map_budget_lines` | `200` | a non-negative whole number | The most lines of the repo map a PM prompt carries, and the default budget of `code-graph.sh map` when positive. `0` switches the dispatched map off. |
| `pack_budget_lines` | `150` | a non-negative whole number | The most lines of the context pack a CODER prompt carries, and the default budget of `code-graph.sh pack` when positive. `0` switches the dispatched pack off. |
| `doc_list_budget_lines` | `60` | a non-negative whole number | The most lines of the doc list a WRITER or TESTER prompt carries. `0` switches the dispatched doc list off. See "The doc list". |
| `doc_links` | `true` | `true` \| `false`, exactly | Whether a build reads the doc files and records their mentions; `false` skips the doc pass. See "Doc links". |
| `doc_paths` | `*.md` | comma-separated shell-style patterns | Which files are doc files, matched against the root-relative path. |
| `doc_exclude` | `CHANGELOG.md, release-notes/*` | comma-separated shell-style patterns | The files `doc_paths` names that are not read as docs. |

A value `enabled` or `min_coverage_pct` does not accept makes the graph
unavailable for that project. The reason names the file and the fix, and
nothing else stops: wakes and releases carry on. A budget that is not a
whole number uses its default, with one warning naming the key and the
file; the graph is still offered. So does a doc-link value the key does not
accept: a `doc_links` other than exactly `true` or `false` (`True`, `on` and
`yes` are refused, leaving the default `true` in force), or a pattern list
with a blank entry or an unclosed `[`. `kanban.cfg_example` and
`project.cfg_example` carry each key's full comment.

### The optional language pack

`requirements-codegraph-languages.txt`, at the repository root, holds
`tree-sitter-language-pack`, the pre-compiled tree-sitter grammars the code
graph needs to read C, Go, Java, JavaScript, Rust and TypeScript. It is
optional and kept out of `requirements.txt`, and `install.sh` never installs
it. When the module is absent, `install.sh` prints one informational line
naming the file. The container images under `docker/` install it at build
time; each grammar is still downloaded on first use.

**Platform floor.** Wheels exist for Linux with glibc 2.34 or newer, macOS 15
and Windows. There is no musl wheel (Alpine and similar). Install it into the
kanban's Python environment with binaries only, then refresh each project's
graph:

```bash
pip install --only-binary=:all: -r requirements-codegraph-languages.txt
scripts/code-graph.sh --project my-app refresh
```

A refresh re-reads every file whose extractor changed, so the new languages
enter the graph without a rebuild. On a host below the floor,
`--only-binary=:all:` makes pip exit at once with its no-matching-distribution
error instead of building every grammar from source, which takes a long time.

The pack downloads a grammar into its own cache the first time a build needs
it, so that first build can need network access. Until a grammar loads, the
files it reads count as not indexed, and a refresh tries them again. `status`
gives the reason on its state line and on that language's line, and `refresh`
prints it too when it leaves the graph `unavailable`. The language line reads
(example values):

```text
go: no extractor (go grammar could not be loaded: DownloadError: ...), 0 of 5 files indexed (0%), ...
```

**On a host that builds offline**, fetch the grammars ahead of the first build
by running the pack's own download call once, in the kanban's Python
environment, while the host has network access (example languages):

```bash
python3 -c "import tree_sitter_language_pack as p; p.download(['go', 'rust'])"
```

`p.download_all()` fetches every grammar and `print(p.cache_dir())` shows where
they go; `TREE_SITTER_LANGUAGE_PACK_CACHE_DIR` moves that cache.

**Without the pack**, Python and bash are unaffected. Files in the six
languages are uncovered, and the state rules above apply to them like any
other uncovered file. `status` names the reason on each one's line
(example values):

```text
rust: no extractor (language pack not installed), 0 of 6 files indexed (0%), ...
```

`extractors` lists the same languages under `uncovered:`
([operator-commands.md](operator-commands.md), "code-graph").

### Adding a grammar query

A language the pack has a grammar for needs no new code: one tag query file,
plus table entries when the language has none.

1. Write `team/pgai_agent_kanban/codegraph/extractors/queries/<language>.scm`.
   The file's stem names the pack grammar it reads with (`c.scm` reads with
   `c`) and the language the census counts. Each pattern captures one node
   under a kind capture, and the identifier that node names under `@name`.
   The five kind captures:

   | Capture | Records |
   |---|---|
   | `@definition.function` | a `function` node |
   | `@definition.class` | a `class` node |
   | `@definition.method` | a `method` node |
   | `@reference.call` | a `calls` edge to the name |
   | `@reference.import` | an `imports` edge to the name, quotes and angle brackets stripped |

   A definition pattern may also capture `@container`: the type it belongs to
   when the grammar names that type outside the definition, such as a Go
   method's receiver. The name is then `<path>::<Type>.<method>`. Other
   captures are ignored. The six shipped queries are worked examples.
2. Map its extensions. The new extractor claims every extension
   `EXTENSION_LANGUAGES` and every interpreter `INTERPRETER_LANGUAGES` maps to
   the language, both in `pgai_agent_kanban.codegraph.extractors.base`; add
   the entries when the language has none. A query whose language claims
   nothing, or whose claim another extractor holds, registers nothing. An
   extension that reads with a different grammar of the pack (`.tsx` reads
   with `tsx`) also goes in `GRAMMAR_DIALECTS` in
   `pgai_agent_kanban.codegraph.extractors.generic_treesitter`.
   Comment lines are counted out of code lines as step 4 of "Adding an
   extractor" below says.
3. Add a fixture and its golden answers: a tiny generic repository under
   `team/tests/fixtures/codegraph/<language>/` (a few files, a known call
   chain, one test file, no project name), and
   `team/tests/fixtures/codegraph/golden/<language>.json` holding the
   expected `where`, `callers`, `callees` and `tests-for` answers. The golden
   test, `tests/unit/test_codegraph_generic_treesitter.py`, picks up the new
   pair with no edit and checks that the fixture builds `available` and
   answers as recorded. Its cases skip when the pack is not installed.
4. Run `scripts/code-graph.sh --project my-app refresh`.

### Adding an extractor

An extractor reads one language. It lives in its own module under
`team/pgai_agent_kanban/codegraph/extractors/`, subclasses `Extractor` from
`pgai_agent_kanban.codegraph.extractors.base`, and implements one method:

```
extract(path, data) -> ExtractResult(nodes, edges, diagnostics, confidence)
```

`path` is relative to the checkout root and `data` is the file's bytes. An
extractor never reads the filesystem and never raises. What it cannot read
becomes diagnostics and a lower confidence (`error-nodes(N)` or `unparsed`).

1. Set the class attributes. `name` is recorded on every file the extractor
   reads. `language` is the name the census and the coverage line use.
   `extensions` and `interpreters` are the file extensions and `#!`
   interpreters it claims.
2. Register the instance at the bottom of the module:
   `EXTRACTOR = REGISTRY.register(MyExtractor())`. The registry maps each file
   to one extractor, by extension first, then by `#!` line. It refuses a
   second claim on an extension or interpreter another extractor holds. The
   exception is a `fallback = True` extractor, which yields its claims to a
   non-fallback one (that is how tree-sitter bash takes over from the
   patterns).
3. Add the module to `EXTRACTOR_MODULES` in that same base module, with the
   top-level names of any libraries outside the standard library it needs. If
   one of those will not import — it is missing, or it raises an `ImportError`
   while importing, whether or not the error names it — the module registers
   nothing and its language stays uncovered, or stays with its fallback. An
   import error from anything the module does not declare is a bug and
   propagates.
4. A new language must also be in `EXTENSION_LANGUAGES` or
   `INTERPRETER_LANGUAGES` there to be counted as source. It counts
   comment lines out of its code lines only when its comment syntax is in the
   builder's `_LINE_COMMENTS` table.
5. Run `scripts/code-graph.sh --project my-app refresh`. A refresh re-reads every file
   whose extractor changed, so the newly claimed files enter the graph without a
   rebuild.

```python
# Example: team/pgai_agent_kanban/codegraph/extractors/lua_functions.py
import re

from pgai_agent_kanban.codegraph.extractors.base import REGISTRY, Extractor, ExtractResult, line_count
from pgai_agent_kanban.codegraph.model import Edge, EdgeKind, Node, NodeKind

_FUNCTION_RE = re.compile(rb"^\s*(?:local\s+)?function\s+([A-Za-z_][\w.:]*)", re.MULTILINE)


class LuaFunctionsExtractor(Extractor):
    """Lua function definitions, one node each."""

    name = "lua_functions"
    language = "lua"
    extensions = (".lua",)
    interpreters = ("lua",)

    def extract(self, path: str, data: bytes) -> ExtractResult:
        script = Node(NodeKind.SCRIPT, path, path, path, 1, line_count(data), self.language)
        nodes, edges = [script], []
        for match in _FUNCTION_RE.finditer(data):
            line = data.count(b"\n", 0, match.start()) + 1
            name = match.group(1).decode()
            qualified = f"{path}::{name}"
            nodes.append(Node(NodeKind.FUNCTION, name, qualified, path, line, line, self.language))
            edges.append(Edge(path, qualified, EdgeKind.DEFINES, line, True, path))
        return ExtractResult(nodes=nodes, edges=edges)


EXTRACTOR = REGISTRY.register(LuaFunctionsExtractor())
```

The builder joins references across files for Python and bash only. Another
language's edges are stored as its extractor returns them.

### Project-side extractors

A project can have the graph read a language no shipped extractor reads
without changing the kanban, by keeping its own extractors in:

```
$KANBAN_ROOT/projects/my-app/codegraph/extractors/
```

Each `*.py` file there is one plugin module, loaded in file-name order; a name
starting with `_` or `.` is skipped. **This directory is not cache.** It is the
operator's: worktree teardown, the cleanup sweep and root-cache removal delete
only under `codegraph/roots/` and never touch it.

**The interface** is a shipped extractor's ("Adding an extractor" above): an
`Extractor` subclass with `name`, `language`, the `extensions` and
`interpreters` it claims, and `extract(path, data)` returning an
`ExtractResult` whose nodes and edges all name `path`. Instead of registering
itself, the module sets `EXTRACTOR` to one instance, or `EXTRACTORS` to a
sequence of them. The loader puts `Extractor`, `ExtractResult`, `Node`,
`Edge`, `NodeKind`, `EdgeKind`, `Confidence`, `CLEAN`, `UNPARSED` and
`line_count` in the module's namespace before it runs, so it imports nothing
from the kanban.

```python
# Example: $KANBAN_ROOT/projects/my-app/codegraph/extractors/foo_lines.py
# Extractor, ExtractResult, Node, Edge, NodeKind, EdgeKind and line_count are provided by the loader.
import re

_DEF = re.compile(r"^\s*def\s+(\w+)\s*$")


class FooLines(Extractor):
    """Function definitions in .foo files, one node each."""

    name = "foo_lines"
    language = "foo"
    extensions = (".foo",)

    def extract(self, path: str, data: bytes) -> ExtractResult:
        nodes = [Node(NodeKind.FILE, path, path, path, 1, line_count(data), self.language)]
        edges = []
        for number, line in enumerate(data.decode("utf-8", "replace").splitlines(), 1):
            if match := _DEF.match(line):
                qualified = f"{path}::{match[1]}"
                nodes.append(Node(NodeKind.FUNCTION, match[1], qualified, path, number, number, self.language))
                edges.append(Edge(path, qualified, EdgeKind.DEFINES, number, True, path))
        return ExtractResult(nodes, edges)


EXTRACTOR = FooLines()
```

**Loading.** Every build loads the plugins afresh, after every shipped
extractor, into a registry made for that project alone; no other project's
build or answer sees them. A plugin claims only what the shipped extractors do
not. A claim on an extension or interpreter a shipped extractor holds is
refused, as is a name already in use or a claim an earlier plugin holds. With
the language pack absent the generic extractor holds no claims, so a plugin
may claim its extensions. Run `refresh` after adding a plugin. After changing
one that has already read files, run `rebuild`: a refresh re-reads a file only
when its content or its extractor's name changed.

**A failure never stops a build.** A plugin module that fails to import, or
sets neither `EXTRACTOR` nor `EXTRACTORS`, registers nothing, and neither does
an extractor the loader refuses; their files are read as if the plugin were
absent. An extractor whose `extract` raises, or returns something that is not
an `ExtractResult` for that file, leaves the file `unparsed` and uncovered,
and the next refresh tries it again. Those uncovered files count like any
other under "The three states", so the state and exit code are what that
coverage gives: when they leave the main language unread the graph is
`unavailable`, no graph is written, and `refresh`, `rebuild` and `status` all
exit 3. Each failed module is reported once per build, however many files
failed, on one line of `status`, `refresh` and `rebuild`, for example:

```text
plugin failed: bar_raises (extract): RuntimeError: the bar reader is not finished (reading data/first.bar; 2 files left uncovered)
```

`extractors` lists each plugin module that fails to load or register the same
way.

## Release State File — migration and rationale

The schema, field semantics, and `pp_last_released_version` contract for `release-state.md` are documented in `team/roles/CM.md` under "Release state." This section covers the operator-facing install.sh migration and the historical rationale for the split.

### Why the split

Multiple bug classes traced back to the old design where `release-state.md` tried to be authoritative for both in-flight RC state and historical release state. Deterministic patches drifted because `upgrade.sh` shipped tags but never edited the file. Scripts read different copies of `release-state.md` from different paths. `install.sh` did not seed the file uniformly. All of those are gone now: git history is immutable, the tag IS the release, there is nothing to keep in sync with anything.

### Migration

`install.sh` migrates existing installs automatically:

- Preserves `## Active RC` if non-`none` (operators in the middle of an in-flight RC do not lose it).
- Drops `Last Released At` and `Last Released By Task` if present in the old file (these fields are no longer part of the schema).
- Preserves `## Last Released` if present; otherwise leaves it absent so the next `team/scripts/cm/release.sh` Step 12 writes it on the first successful release.
- Writes the canonical schema (`## Active RC`, `## RC Opened At`, `## RC Opened By Task`, `## Last Released`).

Every `release-state.md` file is project-scoped, at `$KANBAN_ROOT/projects/<project-name>/release-state.md`. No manual file editing is required during upgrade.

## CHANGELOG Disclosure Model

`CHANGELOG.md` is regenerated in full at every release as a projection of two sources of truth — the per-release notes files and the bug ledger — so historical entries update themselves whenever a bug's `## Affects` or `## Fixed In` fields change. Known Issues are disclosed only for bugs that existed in a PUBLISHED release (a version listed in `release-notes/PUBLISHED`), so internal-only bugs born and fixed between public tags are never surfaced in the changelog. Public IDs (`KI-<version>.<counter>`) are sticky citations: assigned once at first disclosure, persisted on the bug file, and never renumbered — the writer reads them back rather than recomputing them, so any KI reference ever made stays valid. A missing `release-notes/PUBLISHED` manifest is a fail-loud generator error, not a silent empty state — see [promotion-playbook.md](promotion-playbook.md) for the operator step that maintains the manifest after a public tag push.

### When `CHANGELOG.md` is rendered

`CHANGELOG.md` is rendered and committed only at release. `team/scripts/cm/release.sh` renders it (Step 11b) and commits it before it tags; `team/scripts/cm/finalize-release.sh` renders it again only when it commits release-notes polish that arrived after `release.sh` ran. The release render writes each Public ID it assigns back to the bug's file. Step 11b names the release being cut (`--releasing` and `--tasks-dir`): a bug still at `running` with no `## Fixed In` that a `DONE` task of that release claims is shown as fixed by it, so its known-issue line reads `fix pending next release` (or `fixed in` a published version), as it does once the release has closed the bug. No bug file is changed for it.

Nothing renders it on an RC. A committed `CHANGELOG.md` that is stale on an RC branch — after a ticket edits a shipped `release-notes/vX.Y.Z.md`, for example — is expected and harmless: the release render brings it current. The gated test runners do not check it.

The `README.md` and `HOW_TO.md` measured-pace blocks are rendered at the other end of the cycle, when the next RC opens: right after `team/scripts/cm/open-rc.sh` cuts the RC branch and before it pushes it, its Step 8a (`team/scripts/lib/cm/measured_pace_refresh.sh`) runs `team/scripts/generate_measured_pace_docs.py` over the dev tree's two files and commits them on the new RC branch when the render changed them. The shipped release writes its rollup after it tags, so RC open is the first point where the blocks can name it.

The step never stops the open. A project whose docs carry no measured-pace block, docs that are untracked or have uncommitted changes, and a failed render or commit each narrate one `[measured-pace]` line and leave both files at `HEAD`; a failure line names the command that re-renders by hand.

`team/scripts/lint_changelog_freshness.py` is an operator check, run by hand: it exits 0 when the committed file matches a fresh render and 1 when it is stale or missing. It renders through the same writer, so it too writes any Public ID it assigns back to the bug files.

### Releases produced outside `cm/release.sh`

A release produced any other way than `team/scripts/cm/release.sh`, such as an operator hand patch, must render and commit `CHANGELOG.md` by hand before it tags. Otherwise the tag ships a changelog with no section for its own release.

After the release notes for the new version are committed and before you tag, run from the dev-tree root:

<!-- doc-lint: skip — pp_run_ops.sh is a module runner that takes a module name, not a command that answers --help, and this block overwrites CHANGELOG.md and commits in the tree it runs in -->
```bash
bash team/scripts/lib/pp_run_ops.sh pgai_agent_kanban.cm.changelog_writer "$PWD" "$PGAI_AGENT_KANBAN_ROOT_PATH/projects/pgai-agent-kanban/bugs" > CHANGELOG.md
python3 team/scripts/lint_changelog_freshness.py --changelog CHANGELOG.md --bugs-dir "$PGAI_AGENT_KANBAN_ROOT_PATH/projects/pgai-agent-kanban/bugs"
git add CHANGELOG.md
git commit -m "Update CHANGELOG.md for vX.Y.Z"
```

This is the release render, the same one `release.sh` runs. Use the bugs directory of the project you are releasing, and its version in the commit message. The lint must exit 0 before you commit. Never edit the rendered file by hand: the writer owns it, and a hand edit trips the same lint.

## Manual Hotfixes During In-Flight RC

This section states the project's policy on direct commits to an in-flight RC branch outside the kanban pipeline. The canonical recovery path runs through the agents; manual hotfixes are **sanctioned-with-attribution** as an exception, never as routine practice.

### Canonical halt-recovery path

When a bug is filed against an in-flight RC (typically by TESTER, triggering a halt), the canonical sequence is:

1. **TESTER files the bug** in `projects/<name>/bugs/`.
2. **PM bundles the bug** into a priority requirements document at next wake and marks it `[x]` in `bug_backlog.md`.
3. **PM decomposes** that document into one or more fix tickets via the PM 3-Path Decision Tree.
4. **CODER (or WRITER) implements the fix** on a feature branch, commits, merges `--no-ff` into the RC branch, and deletes the feature branch.
5. **TESTER re-verifies** the RC against the original acceptance criteria plus the new fix.
6. **CM ships** under the ship-by-default policy.

This path produces a complete audit trail: bug file, requirements doc, task folder, feature branch, merge commit, verification report.

### Policy on manual hotfix commits

Manual hotfix commits to an in-flight RC branch — commits not produced by a CODER or WRITER feature-branch merge, whether committed directly or merged in (a merged pull request, a `git merge` of main) — are **sanctioned-with-attribution**. They are permitted only when the operator judges the canonical path unworkable for this specific fix (for example, the wake scripts themselves are broken in a way that prevents agents from running, or the fix is a single-line correction the operator can verify by inspection faster than a CODER cycle can complete).

A manual hotfix is never the preferred path. The default is always the canonical recovery path above. Choosing the hotfix path is an explicit operator decision, not a fallback an agent may take.

A hotfix merged into the RC branch stops OVERWATCH's automatic cancel as a direct commit does: a merge counts as a task's only when its subject line names a task ID, as git's own subject for a merge of the task's feature branch does, so a merged pull request or a merge of main is the operator's work, whatever the text below its subject says. A hotfix pushed to the remote's RC branch stops OVERWATCH's automatic cancel just as one committed in the dev tree does: before it judges a halted release, the resolution stage takes the remote's RC branch into the dev tree's when that is a fast-forward, and declines when the remote holds commits it cannot take that way.

### Attribution requirement

When a manual hotfix is taken, the closing bug file must record the attribution in its `## Resolved By` field in the form:

```
## Resolved By
manual hotfix by operator on <commit-sha>
```

A bug closed via the canonical path records the CODER task ID instead (e.g. `CODER-YYYYMMDD-NNN-fix-bug-XXXX`). These are the only two accepted forms.

This section is the field's definition; the bug template does not carry it. `projects/<name>/bugs/templates/BUG-TEMPLATE.md` has no `## Resolved By` heading, so add one when you close the bug. The PM bug scanner (`team/pm-agent/lib/bug_scanner.py`) reads the field. It checks only that the section is present and non-empty, not which of the two forms it holds — see Enforcement below.

### Enforcement

The PM bug scanner (`team/pm-agent/lib/bug_scanner.py`) refuses to treat a `## Status: done` bug as closed unless `## Resolved By` is populated. A done bug with the field empty or absent is treated as open (`[ ]` in `bug_backlog.md`) and emits a UserWarning. This makes manual hotfixes visible in the audit trail by forcing the operator to record them at close time.

## Environment: Source-Then-Fail-Loud

A kanban bash entry point resolves `PGAI_AGENT_KANBAN_ROOT_PATH` in one order, stated once in the header of the shared prelude, `team/scripts/lib/env_bootstrap.sh` (installed as `scripts/lib/env_bootstrap.sh`), and followed by the Python resolver, `pgai_agent_kanban/env.py`. In short: a root the caller names — a `--kanban-root` argument or a root variable — wins; else the root the `shell-env` of the install the script sits in exports; else it fails loud, unless the caller asked for `--help`. Most entry points do this through the prelude; the provider wake shims under `scripts/wake/` do it in `team/scripts/lib/wake_entry.sh`. The Python side never reads `shell-env`: it takes the root its caller passes, else the root variables. Resolution runs before any command-specific logic. `install.sh` writes a `shell-env` exporting the root it installed to, so on a standard install operators need not source or export anything — but when they do, their exports still win.

The contract is six points, in the order they take effect:

1. **The prelude sources `shell-env` automatically.** Every entry-point script under `scripts/` (top-level, `scripts/cm/`, `scripts/dashboard/`, `scripts/cleanup/`, `scripts/migrations/`, `scripts/migrate/`) sources the prelude before it first reads the root, with the one exception under `scripts/cleanup/` named at the end of this point. If no `--kanban-root` was given and neither root variable is set, the prelude derives a candidate root from the calling script's own location, walks upward past one `cm/`, `dashboard/`, `cleanup/`, `migrations/` or `migrate/` layer (only when its parent is `scripts/`) and then past `scripts/`, and sources `<candidate>/shell-env` when the file exists. That is where the root env (and PATH, virtualenv, provider env) is normally exported. The wake shims in `scripts/wake/` are not on that list: they source `lib/wake_entry.sh`, whose resolution is the second consequence below. From a fresh unsourced shell on a standard install, `scripts/api-server.sh status`, `scripts/show.sh`, and any `scripts/cm/*.sh` or `scripts/dashboard/*.sh` script just work — the prelude handled the sourcing. Under `scripts/cleanup/`, `cleanup.sh`, `cleanup_logs.sh` and `purge-old-files.sh` source the prelude first; `test-stale-artifact-branches.sh` sources it only when no `--kanban-root` is given, and `test-cleanup.sh` sources it after reading its arguments, for the wake locks it checks. All five answer `--help` with no root. The two that take `--kanban-root`, `purge-old-files.sh` and `test-stale-artifact-branches.sh`, take the root from that flag alone; `cleanup.sh` and `cleanup_logs.sh` refuse it as an unknown argument and take the root from the environment or `shell-env`.

2. **The prelude then sources `claude-env`, always after `shell-env`.** `claude-env` carries runtime tuning the installed provider CLI binary reads — a concern `shell-env`, `secrets`, and `kanban.cfg` do not own; see the four-concerns law in `HOW_TO.md` section 1.2 for which file a given value belongs in and what each misplacement costs. The order is fixed and not incidental: `shell-env` is what establishes the root and the virtualenv `claude-env` resolves against, and a name set in both files resolves to whatever `claude-env` sets, because it sources later. The file is optional — an absent `claude-env` is a clean no-op, with no error, no warning, no output, and no change to the calling script's exit status. A `claude-env` that exists is syntax-checked with `bash -n` *before* it is sourced; a file that fails the check is not sourced at all, and the prelude refuses through the shared dual-channel error contract, naming the file's path and the bad line's number, with a remedy that opens the file at that line and re-checks it printing line numbers only. That refusal is BLOCK-WORTHY by the [blocking-site census](blocking-site-census.md): `source` executes a script's earlier statements as it parses along, so sourcing a broken file half-configures the environment of a firing that may have no human present to notice. The refusal names the file's path and never a value the file sets.

3. **Fail-loud when `shell-env` is missing or broken.** If the prelude runs, sources what it can, and still has no root, it stops the calling script with exit 1 and a dual-channel block (`env_bootstrap.kanban_root_unset`) whose message names the exact path it tried and whose remedy re-runs the same command with the root set. There are two exceptions, and in both the prelude leaves the root unset and returns: a caller that asked for `--help` or `-h`, which then prints its usage, and a script that sets `ENV_BOOTSTRAP_ROOT_OPTIONAL=1` before sourcing the prelude because it runs without a root (`lint_governance_byte_budgets.sh` and `lint_skip_bug_gate.sh`). The message begins:

    ```
    PGAI_AGENT_KANBAN_ROOT_PATH not set — shell-env missing or broken at <candidate>/shell-env
    ```

This is the same fail-loud posture established for `api-server.sh`, upgraded to guard the new class of failure — "shell-env missing or broken" — instead of the old class ("operator forgot to source"). A syntax error inside `shell-env`, a wrong path, or a deleted file all surface with the same actionable message. No silent defaults paper over the failure.

One deliberate consequence for upgrades: invoking `upgrade.sh` from
the DEV TREE requires the explicit target
(`PGAI_AGENT_KANBAN_ROOT_PATH=... ` or `--kanban-root`) — the prelude
derives its root from the script's own location and never derives
across trees, so a dev-tree invocation has no live shell-env to find.
This is the two-repo boundary applied to the upgrader itself.

4. **Operator-set env always wins.** If a root variable is already exported in the caller's shell when the entry point runs, the prelude honors it verbatim: it sources that root's `shell-env` and `claude-env`, then puts both root variables back as the caller had them; a `--kanban-root` argument outranks even that. This is the no-masking guarantee — the operator's explicit env outranks anything the file would have said, while the PATH or virtualenv the file sets still applies. `PGAI_AGENT_KANBAN_ROOT_PATH=/custom/root scripts/show.sh …` uses `/custom/root` and sources `/custom/root/shell-env` even when that file exports another root. Sourcing the prelude twice in one shell is harmless: the second call sees the root it already settled on and sources nothing again.

5. **Manual `source shell-env` still works.** Operators who prefer the classic workflow — source `shell-env` once at the start of a shell session, then run commands — lose nothing. Because the prelude honors an already-set env (point 4), sourcing `shell-env` yourself sets the export before any prelude runs, and each script you then run honors that root and sources its `shell-env` once: the prelude's idempotency guard keys on `_PGAI_ENV_BOOTSTRAP_ROOT`, a shell variable it never exports, so every new process starts without it. Sourcing manually and letting the prelude do it produce identical results.

6. **An inherited live path that disagrees with the root is refused.** Once the root is settled, the prelude checks each live path the script inherited against it, before the script reads or writes anything else. A wake exports these as resolved paths of its own install — the project, task, queue, release-state and requirements folders, the project's temp folder and the stop file — and each outranks the root names for the code that reads it, so a script started with another root that still carries one would act on the wake's install. Each must lie inside the settled root, the temp folder inside the temp root that root resolves (or be the `temp_dir` of a project registered there), and the stop file must be the one that root's `kanban.cfg` `[wake] stop_file` gives, else `<root>/STOP`; the exact rule is the LIVE PATHS paragraph of the `env_bootstrap.sh` header. A name that is unset or empty is never a mismatch, so the environment a wake builds for its own install passes. A name that fails is refused with `env.live_path_mismatch`, whose message names the variable, its value and the settled root; the script exits non-zero having written nothing, the refusal ledger included. It runs for `--help` as well, unless no root could be found. The remedy is the same command run through `scripts/sandbox-run.sh`, which removes every live name: `--root` that root when it is a sandbox root, else a new one made with `--new` ([operator-commands.md](operator-commands.md), "sandbox-run.sh").

The Python side follows the same contract via `pgai_agent_kanban/env.py`, except that it never reads `shell-env` and does not check live paths (point 6): it takes the root its caller passes (a `--kanban-root` value, for example), else the root variables in the prelude's order, and raises an error with the same message grammar when neither is set; `resolve_kanban_root` also absolutizes the result. A few callers that can still do their job without a root narrate the missing root and carry on instead of raising, and none of them guesses one. Python entry points (the API app factory, the changelog writer, the lint CLIs) all route through this one resolver, so the `bash → prelude → shell-env → uvicorn → Python` chain preserves the operator's env end-to-end.

Three consequences worth stating plainly:

- **No fixed default path exists.** No bash entry point and no Python module falls back to a path under `HOME`, or any other fixed location, when no root is named; the resolvers are the guard. An install that names no root surfaces the misconfiguration through the fail-loud message instead of acting on another install.
- **The wake shims resolve the root in `lib/wake_entry.sh`.** `scripts/wake/claude.sh` and `scripts/wake/codex.sh` honor an exported root first; `wake-batch.sh`, which the shipped crontab runs, exports it through the prelude. Run directly with the root unexported, a shim reads `PGAI_AGENT_KANBAN_ROOT_PATH` from the `shell-env` of the install it sits in (`<root>/scripts/wake/claude.sh` reads `<root>/shell-env`). With no such file, or one that does not export the root, it refuses with `wake_entry.kanban_root_unset`, exits 1 and starts nothing; neither the working directory nor `HOME` is consulted.
- **The wake path sources `shell-env` and `claude-env` itself, in that order.** A wake firing sets the prelude's guard variable, `_PGAI_ENV_BOOTSTRAP_ROOT`, to the root itself before it sources the prelude, so the prelude treats the root as settled and sources neither file — and `wake_bootstrap.sh` sources both directly, applying the same `bash -n`-before-`source` check to `claude-env` that the prelude applies. That is what makes "sourced on every entry path" true of a cron or pseudocron firing, which has no interactive shell to inherit provider tuning from.

For the shell-side reference, see `team/scripts/lib/env_bootstrap.sh`. For the Python-side reference, see `pgai_agent_kanban/env.py`. (These supersede the earlier convention of bare root-relative env references, which failed loud in cross-tree contexts.)

## Configuration File System

The framework has six configuration files across two formats: four operator-owned files at the kanban root, plus the project registry and each project's own identity file. They are the files an operator edits to tune framework behavior. A few more files are read when present; "Settings files and the order they win" below lists every file a wake or an operator script reads a setting from.

**Which file a given value belongs in is not a matter of taste.** Four of them sit at the kanban root, each owning exactly one concern — `kanban.cfg` kanban behaviour, `shell-env` the shell environment the kanban needs to run, `claude-env` tuning the provider CLI binary itself reads, `secrets` credentials. A provider-tuning value that lands in `secrets`, or a credential that lands in `claude-env`, defeats the separation all four exist to preserve — the tuning becomes unreviewable behind a file nobody may share, and the credential loses the `600` mode and the never-commit rule that were the whole point of `secrets`. That rule, and what each of the four misplacements costs, is stated once in `HOW_TO.md` section 1.2, "The four-concerns law." It is deliberately not restated here: one statement of a boundary cannot drift from itself. Read it there before editing any of the four.

### The config files

| File | Format | Role |
|------|--------|------|
| `kanban.cfg` | INI (`[section] key = value`) | Framework operational settings: dashboard layout, chain tuning, active provider, directory paths, wake bounds, per-agent model overrides |
| `shell-env` | Bash (`export VAR=value`) | The wake environment: `PGAI_AGENT_KANBAN_ROOT_PATH`, PATH additions, Python virtualenv activation |
| `claude-env` | Bash | Runtime tuning the installed provider CLI binary reads. Sourced by the prelude immediately after `shell-env` on every entry path — see "Environment: Source-Then-Fail-Loud" above |
| `secrets` | Bash | Credentials only: OAuth tokens, API keys. Mode `600`; never committed |
| `projects.cfg` | INI | Project registry: one entry per registered project |
| `project.cfg` (per project) | INI | Per-project identity: git repo URL, dev tree path, workflow type, version ceilings |

The three bash files are sourced because the wake layer needs `export` semantics and one of them holds credentials. The three INI files are data files — they are parsed, not executed, which prevents the command-injection class of errors.

`install.sh` auto-seeds `kanban.cfg` and `claude-env` from their templates on a fresh install, and writes `shell-env` from `shell-env_example` with only its root export active, set to the installed root; `secrets` is deliberately opt-in, copied from `secrets_example` by hand, because tokens are personal. All four root files are create-if-absent and protected thereafter: once the file exists, neither install nor upgrade replaces it, while the `*_example` template beside it is refreshed on every upgrade — so the template always shows the current shipped guidance and your edits stay as you left them. The one exception is a migration: an upgrade whose version range covers one may add or change individual keys in `kanban.cfg` and in a project's `project.cfg`, and it prints a line for each file it changes. `scripts/migrations/README.md` names each migration and what it writes. `HOW_TO.md` section 1.6 covers the `claude-env` case in full, including the background-wait ceiling and its operator override.

### Settings files and the order they win

This is every file a wake or an operator script reads a setting from. A cron-run wake (`scripts/lib/wake_bootstrap.sh`) reads them in this order:

| Order | File | Read as | Meant for |
|---|---|---|---|
| 1 | the crontab's variable lines | inherited environment | the root, PATH, and a per-schedule override such as `PGAI_KANBAN_PM_MODE` |
| 2 | `<root>/shell-env` | sourced | the shell environment: root export, PATH, virtualenv |
| 3 | `<root>/claude-env` | sourced, after a `bash -n` check | tuning the provider CLI binary reads |
| 4 | `<root>/secrets` | sourced | credentials only; read after `kanban.cfg` `[providers] ai_auth_mode`, so it can branch on `AI_AUTH_MODE` |
| 5 | `~/.config/pgai-kanban.cfg` | sourced, when it exists | a per-user override that reaches every install this user runs; rarely needed |
| 6 | `<root>/kanban.cfg` | parsed | kanban behaviour — the normal place for any setting it has a key for |
| 7 | `projects/<name>/project.cfg` | parsed, per project | per-project identity and the keys a project sets for itself |

**Which wins.** A sourced file runs as bash, so its assignment replaces any made before it, a crontab variable included, unless it guards the assignment with `${VAR:-...}` as the `shell-env` root export does. `kanban.cfg` never replaces a variable: a key an environment variable can also set takes the variable when it is set and non-empty. For a setting both can carry, the winner, highest first, is: `~/.config/pgai-kanban.cfg`, `secrets`, `claude-env`, `shell-env`, the crontab environment, `kanban.cfg`, the built-in default. A `project.cfg` key wins over the same `[section]` key in `kanban.cfg` for its own project; the `Inherits:` line on each key in `project.cfg_example` names its full chain.

**The home-directory file.** A wake that sources `~/.config/pgai-kanban.cfg` logs one line naming it, beginning `settings: sourced the user config`. The PM agent's Python config reader (`pm-agent/lib/config.py`) also reads it, as `KEY=value` data rather than code, for its directory keys (`PGAI_*_DIR`) and `PGAI_CLEANUP_RETENTION_DAYS`; there `<root>/config.cfg`, when present, wins over it, and the environment wins over both.

**Operator scripts.** Run from a shell, the operator scripts read the same files with three differences:

- The prelude sources the resolved root's `shell-env` and `claude-env` however the root was named — `--kanban-root`, an exported root variable, or the script's own install ("Environment: Source-Then-Fail-Loud" above).
- Most do not source `secrets`. The ones that call a provider CLI do, through `wake_secrets_source` (`lib/wake_secrets.sh`), the function the wake bootstrap runs, after exporting `AI_AUTH_MODE`: `provider-status.sh`, before it asks any CLI, and the three commands that make a model call outside a wake — `po-agent.sh`, `project-summary.sh` with `--llm` (not without it) and `canary-subagent-prompt.sh` — before their CLI starts. A value set in `secrets` or `claude-env` reaches each of their provider CLIs as it reaches a wake's. A syntax error in either file (`wake_secrets.syntax_error`, `env_bootstrap.claude_env_syntax_error`) stops the three commands before any CLI starts; `provider-status.sh` prints a `warning:` naming the refusal and its remedy, looks for no tool, reads each as `unknown (the wake environment could not be loaded)` and exits 3.
- Many of them — `pm-agent.sh`, `po-agent.sh`, `ship-rc.sh`, the release scripts under `cm/`, the test runners — source `<root>/bashrc` and then `<root>/env` when present, after `shell-env` and before `~/.config/pgai-kanban.cfg`.

A cron-run wake never sources `bashrc` or `env`; a script the wake's agent runs does, in its own process. Neither file has a template and no installer creates one: they are read so older installs keep working. Put nothing new in either — route the value to one of the four root files above.

### Getting started

`install.sh` creates `kanban.cfg` from the template on a fresh install. To customize it:

```bash
# View the template with inline comments for every key
cat "$PGAI_AGENT_KANBAN_ROOT_PATH/kanban.cfg_example"

# Edit per-install settings
$EDITOR "$PGAI_AGENT_KANBAN_ROOT_PATH/kanban.cfg"
```

For a new project's `project.cfg`:

```bash
cat "$PGAI_AGENT_KANBAN_ROOT_PATH/project.cfg_example"
$EDITOR "$PGAI_AGENT_KANBAN_ROOT_PATH/projects/<name>/project.cfg"
```

### Migration from legacy config file names

Neither `install.sh` nor `upgrade.sh` converts a legacy config file:

- `config.cfg` (bash format) is not migrated. `install.sh` copies `kanban.cfg_example` to `kanban.cfg` only when `kanban.cfg` is absent, and never reads `config.cfg`. Move each setting into its `kanban.cfg` key by hand; only the PM agent's config reader still reads `<root>/config.cfg`, for its directory keys (see "The home-directory file" above).
- `PROJECT.cfg` (bash format, uppercase) is not renamed either. A project that has no `project.cfg` still has its `PROJECT.cfg` read in its place.

### INI format

All three INI files use standard `[section] key = value` syntax. Comments begin with `#` or `;`.

```ini
[dashboard]
# Minimum column height even when few projects are registered
min_rows_per_column = 13
max_rows_per_column = 34
min_rows_per_project = 3
max_rows_per_project = 8
```

Scripts call `read_ini` from `team/scripts/lib/ini_parser.sh` to retrieve values with a fallback default:

```bash
source "$KANBAN_ROOT/scripts/lib/ini_parser.sh"
val=$(read_ini "$KANBAN_ROOT/kanban.cfg" dashboard min_rows_per_column 13)
```

### Tuning kanban.cfg

Operators most commonly tune five sections.

**`[dashboard]` — layout knobs:**

| Key | Default | Effect |
|-----|---------|--------|
| `min_rows_per_column` | `13` | Column height floor (prevents sparse look with few projects) |
| `max_rows_per_column` | `34` | Column height ceiling (your terminal/screen constraint) |
| `min_rows_per_project` | `3` | Rows guaranteed to each project (readability floor) |
| `max_rows_per_project` | `8` | Rows allocated to each project when space allows (visual ceiling) |
| `operator_workbench_pct` | `40` | Width of window 1's workbench pane, a whole-number percent of the window width (0-99); `0` disables the pane. See [dashboard.md](dashboard.md), window 1 |
| `operator_workbench_min_cols` | `160` | Narrow-window guard: window 1 shows no workbench while it is narrower than this many columns, checked when `create.sh` builds it and again whenever the window is resized (a narrower client attaching included); `0` turns the guard off. The workbench is also left out wherever a board column would get fewer than 15 columns beside it |
| `operator_board_agents` | `merged` | Window 1's board columns: `merged` shows BUGS, PRIORITIES, REQUIREMENTS and one AGENTS column of every role's tasks; `split` shows the five role columns instead, as window 2 does. Window 2 ignores it. Read when `create.sh` builds the session. See [dashboard.md](dashboard.md), window 1 |

The dashboard renderer applies a dynamic algorithm: as project count grows, per-project allocation steps down from `max_rows_per_project` toward `min_rows_per_project` to stay within `max_rows_per_column`. With few projects, `min_rows_per_column` enforces a minimum visual height. This replaces the old hardcoded `MIN_PER_PROJECT = 3` constant.

Example with 5 projects and defaults (`min_proj=3, max_proj=8, max_col=34`):
`5 × 8 = 40 > 34` → step down: `5 × 6 = 30 ≤ 34` → allocate 6 rows per project.

**`[chain]` — pipeline behavior:**

| Key | Default | Effect |
|-----|---------|--------|
| `pm_mode` | `automatic` | `automatic` enables PM autonomous scan; `manual` disables it |

**`[wake]` — per-wake work limits:**

| Key | Default | Effect |
|-----|---------|--------|
| `max_tasks_per_wake` | `5` | Tasks processed per agent wake; lower it to `1` when you want one task per wake for traceability |
| `lock_wait_seconds` | `120` | Seconds a wake retries, with backoff, for a project repo lock another wake chain holds before it defers — only when no other project remains in the batch, and in the end-of-iteration retry pass; while others remain it defers at once. `0` = a single attempt. Also the longest `cm/release.sh`, `ship-rc.sh`, `cm/cancel-rc.sh` and `unwind-rc.sh` wait for the project's release lock. See "Repo lock and contention" |
| `lock_starvation_firings` | `3` | Consecutive firings a role may end deferred on repo-lock contention with a BACKLOG task before the wake logs a starvation warning and PM wakes skip discovery; `0` turns the guard off. See "Repo lock and contention" |
| `idle_full_pass_minutes` | `10` | The longest a firing may skip a project whose inputs have not changed since a clean idle pass; `0` turns the idle stamp and the halt marker off. See "Cron and Wake Cadence", "The `[wake]` keys" |
| `remote_timeout_seconds` | `30` | Bound, in seconds, on each remote contact the wake's own passes make; `0` = no bound. See "The `[wake]` keys" |
| `fetch_every_pass` | `false` | `true` fetches on every PM pass; `false` fetches only before a release version is minted. See "The `[wake]` keys" |
| `stop_on_blocked` | `false` | What a task that ends `BLOCKED` stops. `false`: the batch continues and only its dependants wait — a task whose `## Prerequisites` names it stays `WAITING` while the batch dispatches the next independent task; other projects are never affected. `true` restores the stop-the-batch behaviour: nothing more is dispatched for that project this firing. Any value but `true` or `false` refuses at load time with `config_loader.wake.not_a_boolean`. The upgrade migration rewrites an existing `kanban.cfg` line `stop_on_blocked = true` to `false` and prints the line that reverts it |

**`[paths]` — directory layout:**

| Key | Default | Effect |
|-----|---------|--------|
| `dev_tree_path` | `""` | Install-wide Git checkout where CODER agents do source-tree work. No default — empty unless you set it; it is a convenience fallback for projects whose own `project.cfg` omits the key |

Leave the per-project path keys (`requirements_dir`, `priority_dir`, `archive_dir`, `tasks_dir`, `logs_dir`) commented out for multi-project mode — per-project helpers resolve these automatically. Set them only for single-project legacy installs.

**`[cleanup]` — what `cleanup.sh` keeps:**

| Key | Default | Effect |
|-----|---------|--------|
| `retention_days` | `30` | Days `cleanup.sh` keeps log files and briefs. Task folders are never deleted; see "Cleanup Script" and "Archive — finished work out of the live project" |
| `trivial_log_bytes` | `1700` | Size below which a wake batch log counts as trivial and is purged once it is older than `trivial_log_hours`; see "Log retention (two-tier model)" |
| `trivial_log_hours` | `6` | Age in hours a trivial log must pass before it is purged |
| `task_retention_days` | `7` | Age in days past which Step 2 counts a terminal task folder in its report; no task folder is deleted at any age |
| `scratch_max_days` | `7` | Age in days past which the temp purge removes agent scratch from a project's temp subtree; `0` keeps it at any age |

An environment variable set in the calling shell wins over each key. An older `kanban.cfg` may carry the log retention as `[paths] cleanup_retention_days`. That spelling is deprecated: `cleanup.sh` reads it only when `[cleanup] retention_days` is absent, and warns about it. Move the value to `[cleanup] retention_days` and delete the `[paths]` line. The full resolution order is "Configuration" under "Cleanup Script".

The template with every key, its inline comment, and its shipped value is `kanban.cfg_example`: at the repository root in a checkout, and beside `kanban.cfg` at the kanban root in an install, where every upgrade refreshes it. The accepted key set and each key's default are declared by the Key Registry in `team/scripts/lib/config_loader.sh`; where the template and the registry disagree, the registry is what the loader applies. `HOW_TO.md` section 1.9 is the per-key reference.

The `[release]` section also carries the ship posture key, `ship_posture`, which a project's own `project.cfg` overrides. Its values, its resolution, and what an unset value does are in "Ship posture — shipping through a ship-policy stop" above. The kanban-wide `scripted_cm` key, which no `project.cfg` overrides, is in "CM by script: `[release] scripted_cm`" below.

### Model override variables

The model a task runs on is resolved from `kanban.cfg` at wake startup, or from the task's own override. Nothing else participates in that choice — in particular, no shipped subagent wrapper does.

Per-agent model overrides live under the per-provider sections `[models.claude]` and `[models.codex]`. The framework resolves the active provider from `[providers] active`, reads the matching `[models.<active_provider>]` section, and exports each role key in it as `PGAI_<ROLE>_MODEL` for the wake script to consume.

As shipped in `kanban.cfg_example` (a fresh install's `kanban.cfg` is a copy;
no upgrade writes the model keys of an existing one):

```ini
[models.claude]
default = claude-sonnet-5-5
pm =
coder =
writer =
tester =
cm =
po =

[models.codex]
default = gpt-6.1-sol
pm =
coder =
writer =
tester =
cm =
po =
```

Every role runs on its section's `default` until you set the role's own key —
for example `coder = claude-opus-5-5`. Check the model names your provider CLI
currently lists before setting or keeping one; they change over time.

**Selection precedence, highest first:**

1. **`## Model Override` in the task README** — pins that one task to one model. PM writes the field from a requirements document's `## Model Overrides` hints; see `team/roles/PM.md` "Model overrides".
2. **`PGAI_<ROLE>_MODEL`**, populated from the active provider's section — the role's own key when it is set, otherwise that section's `default` key.
3. **The provider CLI's built-in default** — reached only when the role key and the section `default` are both empty. The wake logs a `no model configured` line naming the active provider's `[models.<provider>]` section when it takes this path, because at that point nothing in the configuration chose the model.

Whichever tier wins is the model that performs the work, not merely the one that dispatches it. The wake stamps that value into the task's `status.md` `## Model`, and `artifacts/tokens.json` records which model actually produced the tokens; when the two disagree the wake narrates a warning naming both, so a substitution cannot pass unnoticed.

Model IDs are provider-specific (`claude-sonnet-5-5` is meaningful only to the Claude CLI; codex uses its own model namespace). Grouping by provider lets a single `kanban.cfg` carry the correct values for every provider and pick the right ones automatically when you switch active providers — no edit, no restart.

Switching `[providers] active` (or running `scripts/switch-provider.sh --provider PROVIDER`) flips which `[models.<provider>]` section the next wake firing reads. No code change, no crontab edit. See "Provider Switch" below.

There is no fallback to a flat `[models]` section. A pre-existing flat `[models]` block in an older `kanban.cfg` is silently ignored — move its values into `[models.claude]` (or whichever provider's section applies) when you upgrade.

**The subagent wrappers do not select a model.** The role wrappers the kanban ships — `subagents/*.md`, deployed to `~/.claude/agents/` and `~/.codex/agents/` — carry no frontmatter `model:` key. They define a role's name, description, tool set, and prompt, and they inherit whatever model the precedence chain above resolved. `subagents/MANIFEST.txt` states the rule for anyone adding a wrapper, and a unit test fails the suite if a wrapper grows the key.

The prohibition is not cosmetic. An explicit model in a subagent definition outranks the model of the session that invoked it, so a wrapper carrying one would quietly beat all three tiers above — including a per-task `## Model Override` — while the configuration, the wake log, and `status.md` all went on reporting the value the operator set. Model selection is a configuration concern; the wrappers stay out of it.

**Editing a wrapper in the repository changes nothing about what runs.** The deployed copies refresh only on an install or upgrade run that explicitly asks for them, or on `install-agents.sh`, which deploys the installed version's files with no install or upgrade ("Redeploying agent files" under "Provider Switch"):

| Lane | Deployed to | Refreshed by |
|---|---|---|
| Claude | `~/.claude/agents/` | `install.sh --add-claude-agents`, or `install-agents.sh --provider claude` |
| Codex | `~/.codex/agents/` | `install.sh --add-codex-agents`, or `install-agents.sh --provider codex` |

Without the flag, the installer writes nothing under that provider's agents directory — no files, no directory creation, no prompts. Pass both flags to refresh both lanes. So after changing a wrapper, or after taking an upgrade whose release changed one, run the install with the flag for every lane you actually use; until you do, the copy already on disk keeps serving every wake. Existing copies are backed up before being overwritten — see "Role-file handling (multi-provider)" under "Defensive install.sh Behavior" below.

### Project test runners

A project's CODER and WRITER tickets get their test-runner acceptance criteria from two optional keys in that project's own `project.cfg`. The PM materializer reads them as it writes each ticket and appends the criteria. **A project that sets neither key gets no runner criterion at all**, and nothing falls back to `kanban.cfg`, whose `[testing]` keys are a different, kanban-wide set.

**`[testing]` in `project.cfg` — the project's runner commands:**

| Key | Default | Effect |
|-----|---------|--------|
| `targeted_test_command` | `""` | The command that runs only named test files. `{files}` marks where the files go (at the end when the command has none). Join several runners with `&&`, each with its own `{files}`. When set, each ticket gets the criterion that this command, run on the test files the ticket adds or changes, exits 0, plus a constraint to run only those tests; a plan criterion naming a full run of the runner is rewritten to the targeted run. It may also hold `{tests_for_changes}`, which the wake fills at dispatch (below) |
| `pre_merge_command` | `""` | The whole-tree check a ticket runs once before it merges. When set, each ticket's acceptance criteria end with "`<command>` exits 0 before merging." |

An unset or empty key adds nothing: no criterion, no constraint, no rewrite. The kanban's own project sets both:

```ini
[testing]
targeted_test_command = bash team/scripts/run-unit-tests.sh --files {files} && bash team/scripts/run-integration-tests.sh --files {files}
pre_merge_command = bash team/scripts/run-unit-tests.sh --pre-merge
```

An upgrade adds whichever of those two lines is missing, and only to the project whose dev tree is the kanban's own source tree (the migration helpers table in `docs/operator-commands.md`); set the keys by hand for any other project. `project.cfg_example` carries both keys with their inline comments, and "Targeted-test policy" in `team/pm-agent/README.md` states the full rewrite rules.

The same section holds a third key the materializer does not read: `integration_tests` (`off`, `standard` or `full`; default `standard`), the project's integration test level. `run-gated-suites.sh` and the TESTER follow it; `docs/cm-release-reference.md`, "The integration test level in full", describes what each level runs and how it is recorded.

#### `{tests_for_changes}`

Put `{tests_for_changes}` in `targeted_test_command` to have an agent run the tests covering its task's changes first. Adoption is per project and optional; a project whose command does not hold the placeholder sees no change: no resolution, no log line, the prompt as before. For example, for a project whose `tests/` directories hold only files pytest collects (the form `project.cfg_example` and the resolver's `--help` show):

```ini
[testing]
targeted_test_command = pytest {tests_for_changes} {files}
```

**Resolution.** At each CODER and WRITER dispatch, right after the code-graph step, the wake replaces every `{tests_for_changes}` with the list `code-graph.sh impact --tests-only` prints for the task worktree: the test files covering its changes since impact's default base (the merge base with the RC branch, else the main branch), each path relative to the worktree and shell-quoted, joined by spaces. Other roles' dispatches get no line. The resolved command reaches the agent as one line after the graph paragraph (example values):

```
Targeted test command for this task, with {tests_for_changes} resolved to the 2 test files covering its changes: <command>
```

The task README and ticket criteria keep the template; nothing is rewritten on disk. `{files}` is left for the agent to fill. The resolution's own graph question is not counted under the task's `codegraph_queries`.

**What the list can hold.** The graph counts every indexed file under a `tests/` directory as a test file, not only test modules, so the list can hold integration tests, fixtures (shell scripts among them) and conftest.py beside unit tests. It is not filtered: the command's runner must accept every such path. A runner that takes only its own test roots refuses the whole run on the first other path and needs the list filtered to its own paths first; `run-unit-tests.sh --files`, which takes only `tests/unit/` and `pgai_agent_kanban/api/tests/`, cannot take it as written.

**Empty list.** When no test covers the changes, nothing has changed, or the graph cannot answer (unavailable, not built, a refused root, or any failure), the placeholder and the blanks before it are removed and the command runs as otherwise written. The prompt line then reads `with {tests_for_changes} removed (no covering tests)`, `(no changes)` or `(graph unavailable)`, and `(the resolution call failed)` when the resolver itself cannot run. A task's first dispatch is on a fresh worktree with no changes, so it always gets the removed form; the list matters on a later dispatch whose feature branch already carries work. The resolution never fails a dispatch.

**Log.** Each such dispatch writes one line to the wake log (example values):

```
task <TASK-ID>: targeted tests: resolved {tests_for_changes} to 2 covering test files: tests/unit/test_a.py, tests/unit/test_b.py root=<path>
task <TASK-ID>: targeted tests: removed {tests_for_changes}: no changes (<reason>) root=<path>
```

A resolved line names the first three files and counts the rest (`and N more`).

## Long commands: waiting inside the prompt cache

`scripts/run-detached.sh` starts a long command — the gated suites, a
`--pre-merge` run, a long targeted run — detached, and waits on it in calls
that each return within the wait bound. It is available to every role and every
project. Its forms, flags, output bounds and exit codes are in
[operator-commands.md](operator-commands.md), "run-detached.sh".

### Why a wait stays under five minutes

A role agent's prompt cache lives five minutes. A tool call that runs longer
returns to an expired cache, and the agent's next turn writes its whole context
to the cache again, at the write price. A call that returns inside the five
minutes and is followed by another wait only reads the cache, which is far
cheaper and keeps the cache alive. So a long command is waited on in short
calls: each `wait` returns as soon as the job ends, or when the wait bound is
reached — 110 seconds by default.

### The wait bound: `[testing] detached_wait_seconds`

| Key | Default | Effect |
|-----|---------|--------|
| `detached_wait_seconds` | `110` | Seconds one `run-detached.sh wait` (or `start --wait`) waits when no `--seconds` is given. A whole number from 1 to 3600 |

The bound comes from `--seconds`, then this `kanban.cfg` key, then 110. The key
is kanban-wide; a `project.cfg` `[testing]` section holds different keys.
Unlike the other `[testing]` keys, which refuse a bad value, an invalid value
prints one warning line and uses 110; an absent or blank key uses 110 and
prints nothing.

The default returns inside the CLI's default 120-second tool timeout, so no
call needs a tool timeout of its own. **A bound above 110 s needs a tool
timeout of at least the bound plus 60 s**, and a call that waits five minutes or
more returns to an expired cache. For a targeted or pre-merge run that may pass
two minutes, the CODER and WRITER role files give `--seconds 240` with a
300-second tool timeout: about half the waits the default needs, each still
inside the five minutes.

The TESTER's certification run can outlast one tool call, so it uses the
start-and-wait form of `run-gated-suites.sh` with the longest bound (TESTER role
file, Step 5a), run from the dev tree root:

```bash
bash team/scripts/run-gated-suites.sh --start --coverage --out-dir "$PGAI_AGENT_KANBAN_TEMP_DIR/tester"
bash team/scripts/run-gated-suites.sh --wait
```

Repeat `--wait` until the state line no longer reads `running`. While the run
goes on, each wait prints the state line and the newest output line and exits
0; once it has ended, the wait prints the run's last 60 lines and exits with
the run's exit code, and `unit.exit` and `integration.exit` are in the
`--out-dir` directory. `--wait --seconds S` sets the bound by the same rule as
above; `--stop` abandons the run. `run-gated-suites.sh --help`, "Start and
wait", has the rest; [tester-verification-reference.md](tester-verification-reference.md),
"Running the gated suites", reads the verdict from the `.exit` files.

### The two documented lines

These lines run the kanban's own long runners, and are the pattern for any
project's. Run them from the root of the dev tree or task worktree; the command
runs in the caller's current directory.

```bash
bash "$PGAI_AGENT_KANBAN_ROOT_PATH/scripts/run-detached.sh" start --name gated --wait -- bash team/scripts/run-gated-suites.sh
bash "$PGAI_AGENT_KANBAN_ROOT_PATH/scripts/run-detached.sh" start --name pre-merge --wait -- bash team/scripts/run-unit-tests.sh --pre-merge
```

Each is followed by `wait <name>` (`wait gated`, `wait pre-merge`), repeated
until the state line no longer reads `running`. The final wait prints the
runner's own closing summary, each line cut at 500 characters:

- `run-gated-suites.sh`: each failed suite's "Last 20 lines" block, the
  "Integration tests: level …" line and the "Gated suites: … -> exit N"
  line. The `.exit` and `integration.level` files it writes are the same
  as from a direct run.
- `--pre-merge`: its summary block and its `Pre-merge checks PASSED` or
  `Pre-merge checks FAILED` line.

The job's exit status, on the `finished` state line and as the final wait's
exit code, is the runner's own.

### The job directory

Each job keeps its files in
`$PGAI_AGENT_KANBAN_TEMP_DIR/projects/<project>/detached/<task>/<name>/`, where
`$PGAI_AGENT_KANBAN_TEMP_DIR` is the framework temp root (default
`/tmp/pgai_kanban_tmp`), `<project>` is `$PGAI_PROJECT_NAME`, and `<task>` is
`$PGAI_TASK_ID`, or `no-task-<uid>` when that is unset. With no project name
set, the `projects/<project>/` level is left out.

| File | Holds |
|------|-------|
| `command` | the command line, shell-quoted |
| `pgid` | the job's process group id and its leader's `/proc` start time |
| `supervisor` | the supervisor's pid and `/proc` start time |
| `started` | epoch seconds when the job started |
| `output.log` | the command's stdout and stderr together; the state line names it |
| `exit` | written when the command ends: its exit status, or 128 plus the signal number |
| `stopped` | epoch seconds, written by `stop` before it signals the job |

A recorded pid counts as alive only while its `/proc` start time still matches,
so a reused pid is never taken for the job. A new `start` with the same name
replaces the directory of a finished, stopped or lost job. The temp purge keeps
a job directory while its supervisor or job group leader is alive, and removes
it one day after its `exit` file (with no `exit`, one day after `started`) once
neither is; see [disk-hygiene.md](disk-hygiene.md), "The temp purge".

### What stops a job

A job keeps the dispatch's `PGAI_AGENT_RUN_ID`, so the end-of-run reap stops
it when the dispatch ends, normally or killed. A job started outside a dispatch
(no `PGAI_AGENT_RUN_ID`, as from an operator shell) is stopped by its own
supervisor once it has run `[wake] max_task_seconds` (default 5400; `0` means
no deadline): SIGTERM to its group, SIGKILL after 10 s, then anything still
carrying the job's `PGAI_DETACHED_RUN` value, as `stop` does. `stop` ends a job
at any time.

## Cleanup Script

The cleanup script at `scripts/cleanup/cleanup.sh` performs automated housekeeping: it deletes old logs, deletes leftover task-liveness records under `locks/task-liveness/`, removes the bookkeeping of projects `projects.cfg` no longer registers, rotates debug logs and deletes aged debug-log archives, moves old briefs aside, purges the framework temp directory, and removes code-graph caches whose checkout is gone. It is designed for cron invocation and requires no LLM involvement.

**It never deletes a task folder.** Finished tasks, bugs, priorities and shipped requirements leave the live project only through the archive, which moves them and can restore them — see "Archive — finished work out of the live project" below.

Command examples in this section run from the kanban root (`cd "$PGAI_AGENT_KANBAN_ROOT_PATH"`). In a dev tree the same script is `team/scripts/cleanup/cleanup.sh`.

### What it does

A full run performs these steps in order for one project, except where a step says it is kanban-wide. The numbers are the script's own step labels, as they appear in its log; there is no Step 3.

0. **Purge trivial logs** — deletes small, old per-firing wake batch logs under `logs/agents/` (see "Log retention" below).
1. **Prune old log files** — deletes files directly in `PGAI_LOGS_DIR` (default `logs/agents/`) older than the log retention period.
2. **Report terminal task folders** — counts the `DONE` and `WONT-DO` task folders whose `status.md` is older than `PGAI_CLEANUP_TASK_RETENTION_DAYS` (default 7), logs that count, and names the command that previews the archive. Nothing is deleted, at any age, in a dry run or a real one.

2b. **Delete leftover task-liveness records** — deletes each `locks/task-liveness/<task>.record` whose task folder exists in no registered project's tasks directory, because the task was archived or deleted. A record whose task folder still exists anywhere is kept, and so is one whose agent is still alive or whose record cannot be read. When the project list or any project's tasks directory cannot be resolved, the step logs a warning and deletes nothing. A dry run logs each record it would delete and deletes none. Step 2b is kanban-wide, not per project: in a run over every project the first pass does the work.

2c. **Remove unregistered projects' bookkeeping** — removes the locks, records and stamps under `locks/` that name a project not in `projects.cfg`, and that project's temp subtree once nothing in it changed for a day, but only when the subtree's owner marker, `.kanban-root`, names this install (its install id, wherever the install is now); a subtree another install's marker names, or one with no marker, is kept and reported with one line. A lock another process holds is kept. Kanban-wide, like Step 2b. What it removes and what it never touches are in [disk-hygiene.md](disk-hygiene.md), "Unregistered projects".

4. **Rotate debug logs** — moves each `logs/debug/<agent>.log`, kanban-wide and per project, last written on an earlier UTC day to `logs/debug/archive/<YYYYMMDD>-<agent>.log` beside it, and starts a fresh file. It then deletes the archived debug logs (`logs/*/archive/`, kanban-wide and per project) older than the log retention period, and the kanban-wide `logs/cleanup-*.log` and `logs/purge-*.log` past the same age. A dry run lists each file it would delete; the summary log's `archived_logs_deleted` line gives the count.
5. **Archive old briefs** — moves brief files in `PGAI_BRIEFS_DIR` older than the log retention period into `PGAI_ARCHIVE_DIR/briefs/` (default `projects/<project>/tasks/archive/briefs/`).
6. **Purge the framework temp dir** — sweeps `PGAI_AGENT_KANBAN_TEMP_DIR` per project and by age. Each registered project's temp subtree is swept unless that project's chain lock is held, which skips that subtree alone; the install-wide entries are swept only when no lock under `locks/` is held. A listed temp name goes once older than its age rule, agent scratch in a project subtree once older than `[cleanup] scratch_max_days`; a `WORKING`, `BLOCKED` or `TESTING` task's worktree, a live detached job, the stop file and unlisted install-wide names stay. One summary line names what was removed and each skip. The rules, the name list and the skip-streak inbox entry are in [disk-hygiene.md](disk-hygiene.md), "The temp purge".

6b. **Remove orphaned code-graph caches** — removes each cache under `projects/<project>/codegraph/roots/` whose recorded root path no longer exists, and logs the count. A cache whose root exists is kept. See "Code graph", "Removing root caches".

Cleanup does not touch requirements. Shipped requirements leave the live project through the archive, which also empties any `projects/<project>/tasks/archive/requirements/` directory left by older installs into `archive/<project>/requirements/` — see "The old in-project requirements archive" below. The briefs archive under `tasks/archive/briefs/` is not part of that move and stays where it is.

### Running without a project

With no `--project`, and `PGAI_PROJECT_NAME` unset or empty, the script runs once per project registered in `projects.cfg`, in priority order. Each pass re-invokes the script as `cleanup.sh --project <p>` with the same `--dry-run`, `--trivial-only` and `--temp-only` flags, so each pass is exactly the single-project run above and writes its own summary log.

- One result line per project is printed: `project '<p>': ok` or `project '<p>': FAILED (exit N)`.
- A failing project does not stop the remaining ones.
- The exit status is `0` when every pass succeeded, otherwise the exit status of the first pass that failed.
- With no project registered, the script logs one line saying there is nothing to clean and exits `0`.
- `--trivial-only` and `--temp-only` repeat per project too. The trivial-log purge is kanban-wide, so the first pass does the work and later passes find nothing left to remove.
- The temp purge (Step 6, or `--temp-only`) sweeps every project's subtree and the install-wide entries once per run, in the first pass; later passes log that the sweep already ran.

This is what the bare weekly cron line does. A crontab installed before this behavior shipped carries that bare line and needs no change.

### Log retention (two-tier model)

Cron-driven wake scripts fire on a stagger across every agent, every minute of every hour. The majority of those firings find no work to do. A firing whose pre-checks skip every project ("Cron and Wake Cadence") writes only its firing line to the cron log and leaves no batch log; a batch that runs and finds nothing logs "starting / no pending tasks / done" and exits. These trivial logs are typically under 1700 bytes and lose their diagnostic value within a few hours. Real agent work (subagent transcripts, debug output, error traces) produces logs an order of magnitude larger, and remains useful for days.

To avoid drowning substantive logs in trivial chatter — and to keep file-descriptor and inotify pressure bounded — the cleanup script applies two different retention rules:

- **Tier 1 — trivial logs (aggressive purge).** A log under `logs/agents/` is "trivial" when it is BOTH smaller than `PGAI_CLEANUP_TRIVIAL_LOG_BYTES` AND older than `PGAI_CLEANUP_TRIVIAL_LOG_HOURS`. Trivial logs are deleted on every cleanup run (Step 0). Substantive logs (≥ the size threshold) are left alone here and fall through to Tier 2.
- **Tier 2 — substantive logs (normal retention).** Everything in `PGAI_LOGS_DIR` older than `PGAI_CLEANUP_RETENTION_DAYS` is deleted (Step 1). This is the original, coarser sweep; it now handles only logs that survived Tier 1 (recent or substantive) plus anything outside the per-firing batch-log path.

#### Tunable env vars

| Env var | Default | Purpose |
|---|---|---|
| `PGAI_CLEANUP_RETENTION_DAYS` | `30` | Tier-2 retention for substantive logs (Step 1), the age at which Step 4 deletes an archived debug log, and the age at which Step 5 moves a brief to the briefs archive. |
| `PGAI_CLEANUP_TASK_RETENTION_DAYS` | `7` | Age past which Step 2 counts a terminal task folder in its report. No task folder is deleted at any age. |
| `PGAI_CLEANUP_TRIVIAL_LOG_BYTES` | `1700` | Tier-1 size threshold. A log smaller than this is a candidate for aggressive purge. |
| `PGAI_CLEANUP_TRIVIAL_LOG_HOURS` | `6` | Tier-1 age threshold. A log younger than this is preserved even if small, so the operator can still inspect a freshly-fired agent. |

The defaults are tuned for the observed log-size distribution. Raise `PGAI_CLEANUP_TRIVIAL_LOG_BYTES` if you find legitimate work logs are being eaten; lower it if you want a more aggressive sweep. Raise `PGAI_CLEANUP_TRIVIAL_LOG_HOURS` if you frequently investigate "what happened during last night's run" the morning after.

#### The `--trivial-only` flag

```bash
# Trivial-tier sweep only — fast, safe to run on a tight schedule.
scripts/cleanup/cleanup.sh --trivial-only

# Full sweep — Steps 0, 1, 2, 2b, 4, 5, 6 and 6b.
scripts/cleanup/cleanup.sh
```

`--trivial-only` runs Step 0 and exits. It does NOT touch substantive logs, task folders, debug logs, or briefs. It also skips the release-state preflight, so it is safe to run on systems without an active RC. Combine with `--dry-run` to preview what would be deleted.

#### The `--temp-only` flag

```bash
# Framework temp-dir purge only — safe; does not touch logs, tasks, or archives.
scripts/cleanup/cleanup.sh --temp-only
```

`--temp-only` runs Step 6 alone and exits: the same sweep, with the same decisions, as a full run's Step 6. Like `--trivial-only`, it skips the release-state preflight and the archive-directory setup, so it is safe to run on systems without an active RC. Use this for targeted recovery when `/tmp` (or the configured temp dir) needs reclaiming without touching anything else.

**Preview the first sweep after an upgrade.** On a long-running install the first sweep clears everything aged that earlier runs left, which can be many gigabytes:

```bash
scripts/cleanup/cleanup.sh --temp-only --dry-run
```

#### What is never auto-deleted

The trivial purge is scoped narrowly on purpose, and nothing in the script deletes kanban state beyond the leftover task-liveness records Step 2b removes and the bookkeeping of projects no longer in `projects.cfg` that Step 2c removes:

- **`actions.log`** — the framework's audit trail. Excluded both by path scope (it lives outside `logs/agents/`) and by an explicit `-not -name actions.log` safety guard in case a future layout change places one inside the swept tree.
- **Per-task logs in `projects/*/tasks/<TASK-ID>/logs/`** — these are the audit trail of what each task did. No cleanup step reaches them.
- **Task folders, at any state and any age.** Step 2 only counts them. Finished ones leave the live project through the archive, which moves rather than deletes.
- **Anything under `archive/<project>/`.** Cleanup never reads or deletes the archive tree.

If you discover something else should be exempt, fix the find predicate in `cleanup.sh`. Do not work around it by raising thresholds — the goal is to keep operators from ever needing to hand-edit retention numbers in an emergency.

#### Recommended cron cadence

Two entries: a fast trivial-only sweep that runs often, and a full sweep that runs less often. Neither needs `--project`: each runs once per registered project.

```cron
# Daily — trivial-log purge at 04:15. Fast; can run any time, but off-peak is courteous.
15 4 * * * $HOME/pgai_agent_kanban/scripts/cleanup/cleanup.sh --trivial-only >> $HOME/pgai_agent_kanban/logs/cron-cleanup-trivial.log 2>&1

# Weekly — full cleanup Sunday at 04:00, once per registered project. Includes
# substantive log retention, the terminal-task report, debug-log rotation,
# the brief archive and the temp purge.
0 4 * * 0 $HOME/pgai_agent_kanban/scripts/cleanup/cleanup.sh >> $HOME/pgai_agent_kanban/logs/cron-cleanup.log 2>&1
```

The daily log cleanup, `scripts/cleanup/cleanup_logs.sh`, also runs the temp purge (`cleanup.sh --temp-only`), so a sweep skipped because a lock was held is tried again the next day; the crontab tier templates install it at 04:15, clear of the OVERWATCH sweep at minute 30. Seven skipped install-wide sweeps in a row write one operator inbox entry ([disk-hygiene.md](disk-hygiene.md), "The temp purge").

These lines assume the default kanban root, `$HOME/pgai_agent_kanban`. `scripts/install-crontab.sh` installs both from the tier template it selects (`templates/install/crontab-{small,medium,large}.example`) with your actual root substituted: the weekly line active, the trivial-only line commented out so you opt in deliberately. Stagger the start times so the two entries cannot collide on the same minute.

The two-tier model avoids drowning substantive agent logs in trivial chatter while keeping file-descriptor and inotify pressure bounded.

#### logs/debug/ is a write-only sink

**logs/debug/ is a write-only sink.** Agents write diagnostic output to their project's `projects/<name>/logs/debug/` (the kanban-wide `logs/debug/` only for a wake that has no project) but must never read from it. Reading from this directory is not part of any agent's procedure. If an agent finds itself reading `logs/debug/`, it is off-procedure and should stop, backtrack to the last known-good step, and resume from there.

Debug logs (under each project's `logs/debug/`) are write-only sinks for human observability; the dashboard's debug-logs window streams them. No agent reads from them during normal operation. Agents must not include log content in their task analysis.

### Running the script

```bash
# Preview what would be cleaned up, for every registered project (no changes made)
scripts/cleanup/cleanup.sh --dry-run

# Run cleanup for real, for every registered project
scripts/cleanup/cleanup.sh

# One project only
scripts/cleanup/cleanup.sh --project pgai-agent-kanban
```

The script writes a summary log to `PGAI_LOGS_DIR/cleanup-YYYYMMDD-HHMMSS.log` on every per-project run, including dry runs. The summary's `task_folders_kept` line is Step 2's count, and its `liveness_records_deleted` line is Step 2b's.

### Configuration

The cleanup script reads five keys from the `[cleanup]` section of the `kanban.cfg` at the root it runs against, once per run, before the per-project passes start, so every pass uses the same values. Each resolves highest first: the environment variable, the `[cleanup]` key, the default. A blank value reads as absent.

| `[cleanup]` key | Environment variable | Default |
|---|---|---|
| `retention_days` | `PGAI_CLEANUP_RETENTION_DAYS` | `30` |
| `trivial_log_bytes` | `PGAI_CLEANUP_TRIVIAL_LOG_BYTES` | `1700` |
| `trivial_log_hours` | `PGAI_CLEANUP_TRIVIAL_LOG_HOURS` | `6` |
| `task_retention_days` | `PGAI_CLEANUP_TASK_RETENTION_DAYS` | `7` |
| `scratch_max_days` | `PGAI_CLEANUP_SCRATCH_MAX_DAYS` | `7` (`0` keeps agent scratch) |

Log retention has one more tier, between the `[cleanup]` key and the default: the deprecated `[paths] cleanup_retention_days`, used only when `[cleanup] retention_days` is absent or blank. Whenever that line is present and the environment does not set the value, the run prints one warning naming it and the edit that retires it. `[cleanup] task_retention_days` is the `kanban.cfg` key behind `PGAI_CLEANUP_TASK_RETENTION_DAYS`; it resolves like the others, environment first, default `7`.

## Archive — finished work out of the live project

After each release ships, the kanban moves a project's finished items beyond a configured count out of `projects/<project>/` and into `archive/<project>/` at the kanban root. Live scans — the dashboard, discovery, PM — then walk only recent and unfinished work.

A task removed with `delete.sh` (or `POST /operations/delete`) lands there too, at once and with its own ledger row: `archive/<project>/tasks/<ID>/`, or `<ID>-2`, `<ID>-3` and so on when that name is taken, and its queue line goes with it, marked `[x]` and under that name. A task deleted with `--force` before it was finished reads `WONT-DO` there. The readers below treat it as they treat any archived task, and `archive.sh --restore` brings it back.

Three rules hold on every run:

- **Nothing unfinished moves.** An item whose status is unknown or unreadable stays live.
- **Nothing is deleted.** Every move is recorded in a ledger.
- **Every archived item can be restored.**

Archiving is quality class. It never blocks or delays a release; a run that fails or is skipped is logged, and the archive runs again after the next release.

Command examples in this section run from the kanban root (`cd "$PGAI_AGENT_KANBAN_ROOT_PATH"`). In a dev tree the script is `team/scripts/archive.sh`.

### Before the first release after an upgrade

The first archive run on an established project moves the whole finished backlog in one pass — on a long-running project, hundreds of bugs and task folders. Preview it before the release that triggers it:

```bash
scripts/archive.sh --project pgai-agent-kanban --dry-run
```

The dry run prints, per category, every item that would move and where it would go. It then lists the queue lines and training logs that would follow those items, every older item that stays live with the reason it stays, and the legacy requirements files that would be folded in. Nothing on disk changes. If the plan moves more than you want, raise `archive_count` (below) before the release ships.

### Configuration: `[archive] archive_count`

`archive_count` is how many of the newest items per category stay live. Bugs, priorities and requirements are counted once each. Tasks are counted per role: each role named at the head of a task ID (PM, CODER, WRITER, TESTER, CM, PO, OVERWATCH, and any other prefix) keeps its own newest `archive_count`, so the live tree holds up to that many tasks for every role.

Roles are counted apart because each numbers its tasks from its own daily counter. PM's tasks run `-001`, `-002`, … while the other roles share one counter that runs far higher, so a single cross-role order would treat PM's newest tasks as old and archive them first.

| Where | Effect |
|---|---|
| `projects/<project>/project.cfg` `[archive] archive_count` | This project's value. Checked first. |
| `kanban.cfg` `[archive] archive_count` | The kanban-wide default, used when the project sets nothing. |
| Built-in default | `55`, when neither file sets a value. |

- **`0` disables archiving** for that project, including the legacy requirements migration below. Set it in one `project.cfg` to keep that project fully live while the rest of the fleet archives.
- **The value must be a whole number** (decimal digits; leading zeros are read as a number). Anything else — a sign, a unit, a decimal point — is refused dual-channel (`archive.invalid_archive_count`), naming the file. The run then archives nothing for that project. No wake or release stops over it.
- **`--count N` overrides it for one run** of `archive.sh` or the REST route.

Both example files, `kanban.cfg_example` and `project.cfg_example`, carry the key with its full comment.

### What moves, and what stays

In each category, and for tasks in each role, the newest `archive_count` items always stay live, whatever their state. An older item moves only when it is finished:

| Category | Live path | Newest by | Finished when |
|---|---|---|---|
| bugs | `bugs/BUG-NNNN-*.md` | bug number | `## Status` is `done`, `wont-do`, `duplicate` or `rejected` |
| priority | `priority/PRIORITY-NNNN-*.md` | priority number | `## Status` is `done` or `wont-do` |
| requirements | `requirements/vX.Y.Z-*.md` | version in the file name | `## Status` is `done` or `shipped`, and `## Target Version` is at or below Last Released |
| tasks | `tasks/<TASK-ID>/` | per role: `## Release Version`, then task date and sequence | `## State` is `DONE` or `WONT-DO` |

Within a role, a task of a newer release is never archived before one of an older release. A task with no readable `## Release Version` takes the highest version among the tasks its role created before it, so it sits where it was created; with none before it, it is its role's oldest.

An older, finished item still stays live while live work needs it:

- a task named in the `## Prerequisites` of a live task that is not `DONE` or `WONT-DO`;
- a bug or priority listed in the `## Bundled Items` of a bundle that is not `done`, `shipped` or `wont-do`;
- a requirement whose `## Target Version` is the Active RC;
- a task whose `## Release Version` is the Active RC.

**Fail closed.** An item whose own status cannot be read — a missing or empty field, an unreadable file, a version that does not parse — never moves. When `release-state.md` fails validation, the Active RC is unknown, so no task and no requirement moves that run; bugs and priorities do not depend on it.

**Followers travel with their item.** Every line in `tasks/queues/*_backlog.md` naming a moved task, bug or priority is appended, marker unchanged, to the queue file of the same name under `archive/<project>/tasks/queues/`. Every `logs/training/<role>/*<TASK-ID>*.md` file of a moved task moves to the same path under the archive.

**Numbering is unaffected.** The bug and priority allocators read the live folder, and the highest-numbered item is always among the newest `archive_count` kept live, so the next number claimed is the same before and after a run.

**A run is idempotent.** A second run with nothing new finished moves nothing.

### Layout

The archive mirrors the live project under the same sub-directory names:

```text
$PGAI_AGENT_KANBAN_ROOT_PATH/archive/<project>/
  bugs/                    BUG-NNNN-*.md
  priority/                PRIORITY-NNNN-*.md
  requirements/            vX.Y.Z-*.md
  tasks/                   <TASK-ID>/
  tasks/queues/            <agent>_backlog.md   (archived queue lines, markers unchanged)
  logs/training/<role>/    *<TASK-ID>*.md
  ARCHIVE-LEDGER.tsv       one row per move or restore
```

An item at `projects/<project>/<path>` lands at `archive/<project>/<path>`. Each item is moved with a rename on the same filesystem (copy, fsync, then remove across filesystems), under the project's repo lock.

### The ledger: `ARCHIVE-LEDGER.tsv`

The ledger is append-only: one row per item, written right after the item moves, never rewritten. There is no header row. Each row has six tab-separated fields:

| Column | Holds |
|---|---|
| `utc` | When the move finished, `YYYY-MM-DDThh:mm:ss+00:00`. |
| `release` | The project's Last Released version when the move ran (`v0.0.0` before the first release). |
| `category` | `bugs`, `priority`, `requirements` or `tasks` for a move into the archive; `restore` for a move back. |
| `id` | `BUG-NNNN`, `PRIORITY-NNNN`, the requirements file name, or the task ID. |
| `from` | Where the item was, relative to the kanban root. |
| `to` | Where it went, relative to the kanban root. |

A restore row has `from` and `to` the other way round: the archive path first, the live path second. Its `id` says what kind of item came back. Queue lines and training logs get no row of their own; they sit beside their item's row in the archive.

Two example rows, an archive move and the restore of the same bug (placeholders stand for the real number, slug and version):

```text
2026-10-07T18:40:12+00:00	vX.Y.Z	bugs	BUG-NNNN	projects/pgai-agent-kanban/bugs/BUG-NNNN-slug.md	archive/pgai-agent-kanban/bugs/BUG-NNNN-slug.md
2026-10-08T09:02:55+00:00	vX.Y.Z	restore	BUG-NNNN	archive/pgai-agent-kanban/bugs/BUG-NNNN-slug.md	projects/pgai-agent-kanban/bugs/BUG-NNNN-slug.md
```

### When it runs

**After every successful release.** The last step of release finalize (Step 16c) archives the released project — that project only — once the tag is cut, the RC branch is gone, and `release-state.md` reads Active RC `none` with a Last Released at or above the released version. If any of those does not hold, the step archives nothing and says so. See `docs/cm-release-reference.md`, "The post-release archive in full."

**Never on a cancelled RC.** `cm/cancel-rc.sh` and `unwind-rc.sh` do not run it.

**Runs under CM's own wake chain.** The archive works under the project's repo lock, the same lock every wake chain holds for its whole run on that project. CM ships from inside its own wake chain, so Step 16c finds the lock already held by that chain. It recognizes the hold as its own and archives under it, without taking or releasing the lock. A release run from a shell outside any wake finds the lock free, takes it, and archives. In a fleet where CM ships autonomously, the post-release step archives after every release.

**Skipped when another writer holds the repo lock.** The skip happens whenever the lock's recorded holder pid is not the archive's own process or one of its ancestors. In practice that means the release was run from a shell while a wake chain, an operator's `scripts/archive.sh` run, or a `POST /operations/archive` call held the lock, or the release was started outside its own chain's process tree (through `scripts/run-detached.sh`, for example), which the check cannot tell from another holder. When it skips, nothing moves: the archive logs `archive.repo_lock_busy` naming the holder, Step 16c prints a WARNING, and the release continues and completes normally. The archive runs again after the next release, or on demand (next section).

On-demand runs never treat a wake chain's hold as their own. `scripts/archive.sh` and `POST /operations/archive` skip (exit 3, `archive.repo_lock_busy`) whenever any other process holds the lock, so run them when no wake chain is working the project.

Whatever the outcome — archived, nothing to move, skipped, or stopped at a failing item — the release finishes with the exit status it would have had without the step.

### Running it on demand

```bash
# Preview: what would move, and what stays live and why
scripts/archive.sh --project pgai-agent-kanban --dry-run

# Archive now, at the configured archive_count
scripts/archive.sh --project pgai-agent-kanban

# Archive now, keeping the newest 100 items per category live
scripts/archive.sh --project pgai-agent-kanban --count 100
```

`--project` is always required; `$PGAI_PROJECT_NAME` never stands in for it. A run prints one `archive: <category> <id>: <from> -> <to>` line per item moved.

| Exit | Meaning |
|---|---|
| `0` | Finished (items moved, or nothing to move), dry run printed, or item restored. |
| `1` | Refused before anything moved — error, message and remedy on stderr. |
| `2` | Stopped at a failing item (`archive.run_failed`). Items moved before it are in the ledger; the next run retries. |
| `3` | Skipped: another process holds the project's repo lock (`archive.repo_lock_busy`). Nothing moved; run it again later. |

The REST twin, `POST /operations/archive`, calls the same function, so its `dry_run` returns the same text in `stdout`:

```bash
curl -sS -X POST http://127.0.0.1:8300/operations/archive \
    -H 'Content-Type: application/json' \
    -d '{"project": "pgai-agent-kanban", "dry_run": true}'
```

Body fields are `project` (required), `dry_run`, `count` and `restore`, each mirroring the CLI flag. A body without `project` is refused `422` before anything runs. A refusal, a failed run, or a skipped run returns `500` with `error`, `message`, `remedy` and the CLI's `exit_code`. Every flag and every refusal: `docs/operator-commands.md` ("archive") and `docs/operator-api.md`.

### Restoring an item

```bash
# Find the exact ID: category and id of the most recent moves, newest last
cut -f3,4 archive/pgai-agent-kanban/ARCHIVE-LEDGER.tsv | tail -n 20

# Restore it (replace BUG-NNNN with that ID)
scripts/archive.sh --project pgai-agent-kanban --restore BUG-NNNN
```

The ID is a `BUG-NNNN`, a `PRIORITY-NNNN`, a requirements file name (`vX.Y.Z-slug.md`) or a task ID. The item moves back to its live path with its queue lines and, for a task, its training logs, and the ledger gains a `restore` row. `--restore` is not combined with `--dry-run` or `--count`.

A restore is refused, with nothing moved, when the archive does not hold that ID (`archive.restore_not_archived`) or when the live path is already taken (`archive.restore_live_exists`).

A restored item that is still finished and older than the newest `archive_count` is selected again by the next run. To keep it live, reopen it (change its status) or raise `archive_count`.

### What reads the archive

These readers look an item up in the archive when its ID is not live. A live item always wins.

| Reader | What it does with an archived item |
|---|---|
| Wake prerequisite gate | Treats an archived prerequisite task as `DONE` (only finished tasks are archived), so a waiting task is still promoted. A lookup fault leaves the prerequisite unsatisfied. |
| `verify-rc-state.sh` | Counts archived prerequisite tasks as resolved, not as dangling references. Counts each BUG-/PRIORITY- item a requirements bundle lists as resolved when its file is in the live `bugs/` or `priority/` folder or, failing that, in the archive (`<kanban root>/archive/<project>/bugs` or `.../priority`, reported as `[OK] Bundle ref archived`); only an item found in neither is reported as an error. |
| `show.sh`, `GET /show` | Emits the archived document unchanged; stderr carries `archived: <KEY> is not in the live project; read from the archive: <path>`. |
| `why.sh --details` | Shows a queue entry's archived state, marked `(archived)`, in the text, report and JSON forms. |
| `restamp-fixed-in.sh` | Stamps an archived bug in place in the archive; its output line ends in `(archived)`. |
| Release Fixed-In writeback | Stamps a bug the release names in place in the archive when it is no longer live. |
| Changelog writer | Loads archived bugs, so a regenerated `CHANGELOG.md` is byte-identical before and after archiving. |
| Release close, release notes, changelog | Count the bundled items a `DONE` archived ticket of the release claims as fixed, and list a `DONE` archived WRITER ticket under Documentation, as for a live one. |
| `cost-report.sh`, `metrics-report.sh` | Roll-ups rebuilt after a run include archived tasks, so totals are unchanged. |
| `export-project.sh`, `import-project.sh` | Carry `archive/<project>/` and its ledger inside the export and place it at `archive/<name>/` on import. |

**These stay live-only and never read the archive:** dashboard board columns, discovery, PM filtering, and the lane verdict's own task scan. An archived item never appears in a board column and never drives a verdict. Write commands — `close`, `wontdo`, `delete`, `reset` — also act on live items only. The dashboard's document drill pane reads live tasks only.

### The old in-project requirements archive

Older installs kept shipped requirements inside the live project, at `projects/<project>/tasks/archive/requirements/` (priority items in its `priority/` sub-directory). No reader that falls back to `archive/<project>/` could see them there.

Every archive run that finishes, with `archive_count` not `0`, empties that directory into the archive tree:

- a file named `PRIORITY-NNNN-*.md` moves to `archive/<project>/priority/`;
- every other file, at any depth, moves to `archive/<project>/requirements/`.

Each file gets one ledger row. A file never overwrites anything: when its name is already taken, it moves to the first free name of the form `<stem>.legacy-<n><suffix>`, so both copies are kept. The emptied directories are left in place. Once the directory is empty, later runs find nothing there and write no rows. The dry run lists these files after the plan.

## Briefs Directory Convention

Brief files for the PO agent should be placed in `$PGAI_AGENT_KANBAN_ROOT_PATH/briefs/`. This is a recommended convention, not a hard requirement.

### Why use it

Placing briefs in `$KANBAN_ROOT/briefs/` keeps them organized alongside the kanban tree. The cleanup script automatically archives briefs from this directory after the retention period expires, and the `PGAI_BRIEFS_DIR` config variable points here by default.

### Not enforced

The `po-agent.sh` script accepts any file path as its argument. You can pass a brief from any location on the filesystem:

```bash
# Convention — brief in $KANBAN_ROOT/briefs/
./scripts/po-agent.sh "$PGAI_AGENT_KANBAN_ROOT_PATH/briefs/my-feature-brief.md"

# Also valid — brief anywhere
./scripts/po-agent.sh ~/Desktop/my-feature-brief.md
```

Briefs placed outside `$KANBAN_ROOT/briefs/` will not be automatically archived by the cleanup script.

## Dashboard

The dashboard gives a live view of kanban system state: version, RC progress, HALT status, active task, queue depths, and blocked tasks. It is intended for human monitoring, not agent use.

### Launching the dashboard

```bash
# Standard launch — opens a tmux session named pgai-kanban-dashboard
# Minimum terminal size: 100 columns x 30 rows
$KANBAN_ROOT/scripts/dashboard/create.sh

# Override the kanban root
$KANBAN_ROOT/scripts/dashboard/create.sh --kanban-root /path/to/kanban

# Override the tmux session name
$KANBAN_ROOT/scripts/dashboard/create.sh --session my-session
```

If a session named `pgai-kanban-dashboard` already exists, the script attaches to it rather than creating a new one -- provided that session's build finished. A session whose build stopped part-way (or is still running) is not attached to: the script exits 1 naming the `kill.sh --session` and `create.sh` commands that rebuild it. A session another install built is not attached to either: the script exits 1 naming a session name for this install ([dashboard.md](dashboard.md), "Two installs on one host").

### Window layout

The board's shape is declared once, in `team/config/dashboard_windows.census` — the machine-readable single source of truth the session builder reads and the window documentation is generated from. This page deliberately keeps no second copy of that list. A hand-maintained window table drifts the first time a window is added or renumbered.

The generated window tour, and a paragraph on what each window is for, are in [`dashboard.md`](dashboard.md). Per-pane detail — which script populates each region of each window, and the command that reproduces that region outside tmux — is in `DASHBOARD-PANES.md`, which ships in the repository checkout rather than into an installed root.

Three orientation facts are worth carrying here, because they are the ones an operator needs before reading anything else:

- **Window 0 (`main`) is where the session drops you.** Framework version, clock and HALT state across the top; a live tail of the agent logs in the middle; per-project progress below it; a per-project queues column pinned to the right quarter. If you watch one window while a release runs, watch this one.
- **Window 3 (`attention`) answers "is anything waiting on me?"** A single pane that opens with tasks sitting in BLOCKED, each with the reason it recorded and its `## Next Recommended Step`, followed by transient-error retries, stale WORKING tasks, quarantine alerts, active halts, stale requirements, needs-operator items, open operator-inbox questions, pending approvals and OVERWATCH's latest actions. Headings with nothing under them are the healthy state; [`dashboard.md`](dashboard.md), window 3, lists every block.
- **Window 1 (`operator`) is the board plus somewhere to type.** The board — BUGS, PRIORITIES, REQUIREMENTS and one AGENTS column of every role's tasks, or window 2's eight columns under `[dashboard] operator_board_agents = split` — with a command-line shell under it, a tall workbench shell on the far right for an assistant CLI or other long-running tool, and window 2's legend bar across the bottom. Both shells have the kanban environment already sourced, and the window opens on the command line. Run `scripts/dashboard/suggested-commands.sh` from the command line for a reminder of the common commands. This is the window to live in when your only terminal is an attach — over ssh, or inside a container.

Navigate with `Ctrl-b` followed by the window number for windows 0 through 9, and `Ctrl-b '` then the number for windows 10 and above.

Every interval-based pane refreshes on a visibility-aware cadence rather than a flat interval: it renders at `PGAI_DASHBOARD_REFRESH_SECONDS` (default 5 seconds) while it is visible — its window is the active one and a client is attached — and renders nothing while hidden, which includes every pane of a detached session. It repaints immediately the moment its window becomes visible again. Log panes pause while hidden and catch up when shown; the status bar is the one surface that stays current whichever window you are on (see "The bottom status line" in [`dashboard.md`](dashboard.md)). See "Refresh cadence" in [`dashboard.md`](dashboard.md) for the full behavior and the named constants that govern it.

### Status bar

Every window carries the same two-line tmux status bar. The top line is tmux's own window list, with the active window marked. The bottom line is rendered by `team/scripts/dashboard/status-bottom.sh` and carries the install-wide posture, in a fixed segment order:

1. The installed framework version, read from `$KANBAN_ROOT/VERSION`.
2. On a per-project drill window only, that project's version and workflow type.
3. The PM mode indicator.
4. One segment per stop in force — `HALT GLOBAL` for the kanban-root `HALT`, `HALT <project>` for a project's own, and the draining `HALT-AFTER <project>` form when a project's soft halt is armed; a project with both gets both segments, and one whose stops cannot be read gets `HALT <project>: unknown`. Every stop renders; none suppresses another. A `HALT-AFTER` at the kanban root is ignored and gets no segment.
5. `APPROVAL(n)` when human-approval gates are pending, omitted when the count is zero, then one `DEFER GLOBAL` / `DEFER <project>` segment per bug deferral in force — GLOBAL first, then projects alphabetically — shown even at `(0 waiting)`. A per-project drill bar shows that project's `BUGS DEFERRED n` segment instead, omitted when `n` is zero.
6. The date and time, always last. When the session's tmux supports the `T:` format modifier, tmux draws them, so the bar shows the tmux server's local time; otherwise they are the time of the last render.

Glyphs (`📝`, `🛑`, `⚠️`, `✋`, `📅`) are rendered only on a color-capable terminal; under `NO_COLOR` or `TERM=dumb` the same segments render as plain text.

### Operator workflow with the dashboard

**Starting a work session:**

1. Launch the dashboard: `$KANBAN_ROOT/scripts/dashboard/create.sh`
2. Window 0 (`main`) loads by default. Check the HALT indicator on the status bar, per-project progress, and the queues column.
3. Check window 3 (`attention`) for any BLOCKED tasks needing intervention.
4. Watch window 9 (`logs`) — or the log pane on window 0 — for agent activity in real time.
5. Use the shell on window 1 (`operator`) to inspect queue files, task folders, or run commands directly. Window 12 (`terminal`) pairs the same shell with a full-height log stream when you want to watch a command's effect land.

**Checking system health without tmux:**

Use `kanban-status.sh` for a one-shot status view from any terminal — SSH sessions, scripts, or environments without tmux:

```bash
# One-shot output (fits 80x24)
$KANBAN_ROOT/scripts/kanban-status.sh --project <name>

# Continuously refreshing view in any terminal
watch -n 5 $KANBAN_ROOT/scripts/kanban-status.sh --project <name>

# Disable color output
$KANBAN_ROOT/scripts/kanban-status.sh --project <name> --no-color
```

Color output is automatically suppressed when `NO_COLOR` is set or `TERM=dumb`.

**Halting and resuming the whole kanban** (the operator's fleet-wide manual pause; to park one project instead, see "Per-Project HALT Workflow"):

```bash
# Pause every project (no new tasks will be pulled anywhere)
"$PGAI_AGENT_KANBAN_ROOT_PATH/scripts/halt-global.sh"

# Resume
"$PGAI_AGENT_KANBAN_ROOT_PATH/scripts/unhalt-global.sh"
```

The status bar on every window shows the current HALT state.

**Unblocking a task:**

1. Check window 3 (`attention`) for the blocked task ID and reason.
2. Use the shell on window 1 (`operator`) to investigate or apply the fix.
3. Set the task's state back to `BACKLOG` — either by hand or, preferably, with the status-writer tool (see "Writing task state" in `SOP-core.md` for the invocation).
4. The agent will pick it up on the next cron wake cycle.

### Visibility window: rows and sort order

The unified visibility window (a dedicated tmux window separate from the main status window) renders eight columns of work items: BUGS, PRIORITIES, REQUIREMENTS, PM, CODER, WRITER, TESTER, CM. Each column shows up to **13 rows** of entries. Columns with fewer than 13 items show only the items that exist — no padding to 13 with empty rows. Tmux pane heights are sized so all 13 rows fit without scrolling.

#### Sort order within a column

Within each column, entries sort **DESC by identifier** (newest / highest-numbered first). The sort key depends on the column:

| Column                                              | Sort key                |
|-----------------------------------------------------|-------------------------|
| BUGS, PRIORITIES, PM, CODER, WRITER, TESTER, CM     | numeric ID, DESC        |
| REQUIREMENTS                                        | semver, DESC            |

So BUG-0099 ranks above BUG-0001, and `v0.23.25` ranks above `v0.0.1`.

#### Multi-project minimum representation

When more than one project contributes items to the same column, a per-project minimum keeps a small project from being completely buried by a large one. The algorithm runs in three steps:

1. **Per-project minimum.** Every project with at least one item in the column is guaranteed `min(N_items, 3)` rows.
2. **Spare-row fill.** Any rows left over after minimums are filled from a **global DESC** merge of all items not already claimed by a minimum.
3. **Final ordering.** The combined set (minimums + spare fill) is sorted **globally DESC** by the column's sort key for display.

**Worked example.** Column BUGS, 13 rows, two projects: project A has 100 bugs (BUG-0001 to BUG-0099 plus one more), project B has 3 bugs (BUG-0001 to BUG-0003).

1. Minimums: A gets `min(100, 3) = 3` rows; B gets `min(3, 3) = 3` rows. Six guaranteed.
2. Spare rows: `13 − 6 = 7`. Global DESC of unclaimed items fills these with A's next 7 (BUG-0096 through BUG-0090).
3. Final globally-DESC display:

   ```
   ■A BUG-0099
   ■A BUG-0098
   ■A BUG-0097
   ■A BUG-0096
   ■A BUG-0095
   ■A BUG-0094
   ■A BUG-0093
   ■A BUG-0092
   ■A BUG-0091
   ■A BUG-0090
   ■B BUG-0003
   ■B BUG-0002
   ■B BUG-0001
   ```

The algorithm scales to three or more projects without change: every project with items still receives `min(N_items, 3)`; the remaining rows still come from a global DESC merge. If only one project has items, that project takes all 13 rows. If the total across all projects is fewer than 13, the column shows everything it has and stops there.

#### Project tag prefix

Every row is prefixed with a colored square (`■`) rendered in the project's `display_color` from `projects.cfg`. There is no project-name text on the row — the colored square is the only project-identifying signal. Operators distinguish projects by color alone, with the legend below the grid as the lookup table. See the **Dashboard Color Conventions** section below for the `display_color` field and the default palette.

The row-count limit and sort algorithm both live in `team/scripts/dashboard/column-render.sh`. The pane heights live in `team/scripts/dashboard/create.sh`.

### Dashboard Color Conventions

The unified 8-column visibility window encodes two pieces of information on every row using two independent color dimensions. Operators read the dashboard at a glance by treating these dimensions as a pair: "where" and "what state."

- **Project color (left tag)** — fixed per project, does not change as work progresses. Answers "where does this row belong?"
- **Status color (entry text)** — reflects lifecycle state, changes as work moves. Answers "what state is this row in?"

#### projects.cfg format

The source of truth for project colors is `projects.cfg` at the kanban root. The format is extended from `name:priority` to:

```
name:priority[:display_color]
```

`display_color` is an HTML-standard hex value like `#378ADD` (not `0xRRGGBB`). Direct copy-paste from any color picker is CSS- and SVG-compatible without translation. The field is optional: lines with only `name:priority` remain valid and the dashboard falls back to the next deterministic palette entry at read time, so installs predating the redesign keep working without manual edits.

Example:

```
pgai-agent-kanban:1:#378ADD
pgai-chomp-man:2:#1D9E75
```

#### Default palette

`create-project.sh` auto-assigns colors from a built-in palette of eight visually distinct entries, ordered for maximum legibility across mixed-project rows. Newly registered projects pick up the next unused palette index. If all eight slots are already in use, assignment wraps to index 0 and the operator should edit `projects.cfg` to disambiguate.

| Slot | Hex       | Color name (intent)           |
|------|-----------|-------------------------------|
| 0    | `#378ADD` | blue 400 — typically kanban-self |
| 1    | `#1D9E75` | teal 400                      |
| 2    | `#D85A30` | coral 400                     |
| 3    | `#BA7517` | amber 400                     |
| 4    | `#D4537E` | pink 400                      |
| 5    | `#7F77DD` | purple 400                    |
| 6    | `#639922` | green 400                     |
| 7    | `#888780` | gray 400 (last resort)        |

The palette is defined once in `team/scripts/lib/projects_cfg.sh` as the `PGAI_DEFAULT_PALETTE` array. Do not duplicate the hex values elsewhere; reference the array by name.

#### Project color: left tag

Every row in every column carries a small colored square at its left edge in the project's `display_color`. The square is the only project-identifying signal in the unified view, so mixing rows from several projects in a single column stays unambiguous. Project color is set in `projects.cfg` and is fixed for the life of the project unless an operator edits the file.

#### Status color: entry text

The text color of each entry reflects its current lifecycle status, read from each row's `## Status` field (for bugs and priorities) or `## State` field (for tasks) on every dashboard refresh.

| Status    | Text color                    | Hex       |
|-----------|-------------------------------|-----------|
| `open`    | default text (theme-driven)   | `var(--color-text-primary)` |
| `running` | amber                         | `#BA7517` |
| `done`    | green                         | `#639922` |
| `blocked` | red                           | `#E24B4A` |
| `needs-operator` | magenta, its own colour      | palette key `status_needs_operator` |
| `duplicate`, `wont-do` | green, the `done` colour | same as `done` |

A `carried` item keeps the `open` colour and shows ` ↻` after its ID. With colour off, a carried item shows ` [carried]` and a `needs-operator` item ` [needs-op]`.

The mapping is implemented once in `team/pgai_agent_kanban/dashboard/column_render/cells.py` (`status_color()`), and the legend maps the status keywords through the same arms (running; done, wont-do and duplicate; blocked; needs-operator; open) so legend and rows never disagree.

#### Legend

A persistent legend below the visibility grid lists each active project with its color tag and renders the status keywords in their mapped colors, so the convention can be relearned without leaving the dashboard. The dashboard's keywords are the `DASHBOARD_LEGEND_STATUS_KEYWORDS` list, `open running done wont-do blocked needs-operator carried`, and `carried` is drawn as its row marker:

```
PROJECT: ■ pgai-agent-kanban  ■ pgai-chomp-man   |   STATUS: open  running  done  wont-do  blocked  needs-operator  ↻ carried
```

The renderer is `pgai_agent_kanban.dashboard.legend`. Run without `--status-keywords` it prints its default set, `open running done blocked needs-operator carried`. With colour off a project tag is the first four characters of its name in brackets and `carried` reads `[carried]`. From a source checkout:

```
$ cd team && python3 -m pgai_agent_kanban.dashboard.legend --use-color false
PROJECT: (no projects)   |   STATUS: open  running  done  blocked  needs-operator  [carried]
```

The legend template and keyword list live in `team/scripts/lib/dashboard_legend.sh` as the `DASHBOARD_LEGEND_TEMPLATE` and `DASHBOARD_LEGEND_STATUS_KEYWORDS` constants; the renderer substitutes the per-project block and the colored status block into the template on every refresh.

#### Operator override

To change a project's color or priority, edit its line in `projects.cfg`. The dashboard re-reads `projects.cfg` only on startup, so a running session continues with the cached values until it is restarted.

```bash
# Edit projects.cfg, then restart the dashboard to pick up the change
$EDITOR $KANBAN_ROOT/projects.cfg
$KANBAN_ROOT/scripts/dashboard/kill.sh
$KANBAN_ROOT/scripts/dashboard/create.sh
```

Manual edits are only needed when the operator wants a non-default color, when two projects collide on the same palette index, or when all eight palette slots are already in use.

#### Migration behavior

Installs whose `projects.cfg` predates the redesign — entries with only `name:priority`, no color field — get a one-time top-up the next time `install.sh` or `upgrade.sh` runs: each color-less line is rewritten to include the next available palette entry. The migration is idempotent (running twice does not double-add a color) and logged (operators see exactly which lines were touched). Two-field lines remain a valid format after migration, so manual rollback is always available.

### Refresh loops: `cadence-loop.sh`, not `watch`

Every interval-based pane in `team/scripts/dashboard/create.sh`, the visibility-pane loops included, is dispatched through `team/scripts/dashboard/cadence-loop.sh` — never `watch -c -n N -- ...` and never a hand-rolled `bash -c 'while true; do clear; ...; sleep N; done'` loop. Maintainers editing dashboard scripts must preserve this pattern. Do not "simplify" a pane command to a bare `watch -c` invocation.

The reason is twofold:

1. **Truecolor.** procps-ng `watch(1)`, even with `-c` / `--color`, only preserves basic 16-color ANSI sequences (`\033[3Xm` and `\033[9Xm`). It silently strips 24-bit truecolor sequences of the form `\033[38;2;R;G;Bm`. The dashboard's per-project tag glyph (`■`) is rendered with truecolor so the operator can configure any hex value in `projects.cfg`'s `display_color` field, including arbitrary brand colors that do not map cleanly to a 16-color palette. Under `watch -c`, those truecolor escapes never reach tmux and every project tag glyph collapses to the default terminal color (white), defeating the visual purpose of the unified visibility window. The basic 8-color status indicators (yellow `running`, green `done`, red `blocked`) keep working under `watch -c`, which is exactly what made the regression hard to spot — status colors render, project colors do not.
2. **Visibility-aware cadence.** `watch` ticks at one flat interval regardless of whether its pane's window is the one the operator is looking at. `cadence-loop.sh` renders only while its pane is visible, and then at most once per configured interval — its window is the session's active window and at least one client is attached. A hidden pane, including every pane of a detached session, renders once on arrival and nothing after that: the loop only re-checks visibility (one tmux query, no render) every `PGAI_DASHBOARD_HIDDEN_MULTIPLIER` times its interval, and the activation hook wakes it to render at once when its window becomes visible. Under `--stream`, the log panes' never-returning renderer is paused while hidden and resumed when visible — see "Refresh cadence" in `docs/dashboard.md` for the full behavior. `watch` cannot express any of this.

`cadence-loop.sh`'s render step (`team/scripts/dashboard/lib/cadence.sh` `dashboard_cadence_render_once`) captures the renderer's whole output, then paints it in one write: cursor-home, each line followed by clear-to-end-of-line and separated from the next by a newline, with none after the last, then clear-below; no more lines are painted than the pane has rows (its first rows, or its last under `cadence-loop.sh --tail`), so a pane never scrolls — an ANSI-preserving, flicker-free redraw shared by every pane. The three terminal strings are resolved with `tput` once per loop, never once per printed line. A visible tick renders only when the pane's `--redraw` class says one is due: `change` and `change+slow` panes skip the render, writing nothing, when nothing in their input sets changed (and, for `change+slow`, no slow tick is due), while `periodic` panes render on every tick. A full repaint, the activation signal, a resize and a failed render each force a render; "Refresh cadence" in `docs/dashboard.md` has the classes, input sets, safety nets and failure footer. Under `[dashboard] redraw_on_change = false` every pane renders on every visible tick and is painted line by line as the renderer prints, with one `tput` call per line, and none of the redraw classes or safety nets run. The key accepts `true` (the default) and `false` only: a config load refuses any other value with `config_loader.dashboard.not_a_boolean`, naming the key, the value and the file. The same switch also restores the previous status bar (re-rendered and set on every interval, its clock in the text) and main-window gathering (each of window 0's header, queues and progress panes gathers its own data). Pane exit kills the shell running the loop, so there are no orphaned processes. The active-window interval (driven by `PGAI_DASHBOARD_REFRESH_SECONDS`, or a pane-specific fixed value such as the git/metadata windows' 10s) is passed to `cadence-loop.sh --interval`; the hidden re-check multiplier and the stagger-jitter bound are named constants in `team/scripts/lib/dashboard_constants.sh` (`PGAI_DASHBOARD_HIDDEN_MULTIPLIER`, `PGAI_DASHBOARD_JITTER_MAX_SECONDS`), never per-pane magic numbers. This pattern must be used for every interval-based pane, project-colored or not — an in-script `IMPORTANT — why cadence-loop.sh, not watch` comment block at the top of the visibility-pane command definitions calls this out at the point of edit.

### Metadata window

The metadata window (rendered by `team/scripts/dashboard/metadata.sh`) shows kanban-wide state at the top and one block per registered project below it. The kanban-wide section reports the installed version, PM mode, and HALT state. Each per-project block reports:

- `workflow:` — the project's `workflow_type` from `project.cfg [project]`, or `release` when `project.cfg` has no `workflow_type`
- `active RC:` — the current release-candidate version from `release-state.md`, `none`, or `unknown` when the file cannot be read or its value is not a version
- `last released:` — the newest released tag for the project
- `max minor:` — the `max_minor` ceiling from `project.cfg [versioning]`
- `max major:` — the `max_major` ceiling from `project.cfg [versioning]`
- `max patch:` — the `max_patch` ceiling from `project.cfg [versioning]`
- `code` — a table of code lines, files and graph coverage, one row per language, from the project's code-graph cache
- `tests` — a table of test lines, test files and test functions, from the same cache
- `graph` — a table of the graph's state, nodes and edges, files indexed over seen, and the age of the last build or refresh

Each `max ...` line shows the ceiling in effect: the configured number, the default (`21` patch, `13` minor, `0` major) when the key is absent, `none` when the cap is lifted, or `invalid` for a malformed value.

The three `max ...` lines mirror the discovery-time version ceilings documented under [Version Ceilings](#version-ceilings); the metadata window is the at-a-glance view of which ceilings each project currently has. Layout and spacing match across the three lines so a value change is immediately visible.

A project with no code-graph cache prints `size: not built` in place of the `code`, `tests` and `graph` tables. The window only reads the cache; it never builds a graph. The table layouts are in `DASHBOARD-PANES.md`.

### Dashboard configuration

| Variable | Default | Purpose |
|----------|---------|---------|
| `PGAI_DASHBOARD_REFRESH_SECONDS` | 5 | Active-window tick for every interval-based pane: a visible pane renders on a tick when its redraw class says one is due (see "Refresh cadence" in `docs/dashboard.md`); a hidden pane (another window active, or no client attached) renders nothing and only re-checks visibility every `PGAI_DASHBOARD_HIDDEN_MULTIPLIER` times this interval (see `team/scripts/lib/dashboard_constants.sh`) |
| `PGAI_DASHBOARD_SESSION_NAME` | `pgai-kanban-dashboard` | Tmux session name |

Set these in your `env` file or export them before launching the dashboard.

## Metrics

The kanban writes a structured metrics surface on every RC close. The surface is the primary operator and downstream-agent contract for "what happened on this RC, this day, and across the project's history." Cost is a derived view layered on top (see `Tracking Token Costs` below); the metrics surface itself is the canonical data.

The principle is data first. The schemas below are designed so that any future visualization — Grafana, spreadsheets, notebooks, alerting, anomaly detection — can be built without changing the source files. The framework only commits to publishing the data and a small CLI for extracting it. It does not commit to projections, comparisons, or charts; those are out of scope and intentionally not built.

### File layout

All metrics files live under one tree per project:

```
projects/<name>/metrics/
  rc/<version>.json        # per-RC rollup, one file per closed RC
  day/<YYYY-MM-DD>.json    # per-day rollup, one file per day with activity
  history.csv              # cumulative append-only history, one row per RC
  blocked-intervals.jsonl  # block ledger: every block, append-only, one record per line
  reliability.json         # Hands-off and Clean streaks, rewritten from the ledger
  blocked-intervals.backfill.jsonl  # backfill sidecar; present only after reliability-backfill.sh runs
```

The per-task `tokens.json` files under `projects/<name>/tasks/<task-id>/artifacts/tokens.json` are the source data every rollup is computed from. The metrics surface is strictly derived: deleting any rollup file and re-running the aggregator must reproduce the same content from the per-task data. Operators may safely delete and regenerate any file in `metrics/rc/` or `metrics/day/`. `history.csv` is append-only — see "Cumulative history.csv" below. The block ledger is not derived: it is the only record of the project's blocks, so never edit or delete it. `reliability.json` is derived from the ledger and the RC rollups.

### Per-task `tokens.json` schema (the source of truth)

Each task has one `tokens.json` in its `artifacts/` directory. Every provider call the wake makes for the task merges into it, and so does a CM script the wake runs in place of one ("CM by script: `[release] scripted_cm`"): the top-level keys are totals over every call, and the `dispatches` list holds one entry per call. The metrics aggregator and every cost reader read this file.

An example file after one Claude call (values illustrative; the part objects are compacted here, the file itself is indented JSON):

```json
{
  "provider": "claude",
  "agent": "coder",
  "rc_version": "v0.24.12",
  "invocations": 1,
  "elapsed_seconds": 1260,
  "timestamp": "2026-05-17T21:08:12Z",
  "total_cost_usd": 2.4612,
  "model_usage": {
    "claude-opus-5-5": {
      "input_tokens": 322,
      "output_tokens": 18240,
      "cache_creation_input_tokens": 98448,
      "cache_read_input_tokens": 2105400,
      "cost_usd": 2.4612
    }
  },
  "effort": "high",
  "dispatches": [
    {
      "session_id": "6f1c2a9e-0d4b-4c1e-9a77-3b5e8f210c44",
      "provider": "claude",
      "exit_code": 0,
      "killed": false,
      "elapsed_seconds": 1260,
      "cost_source": "cli",
      "wrapper":      {"turns": 3,  "input": 12,  "output": 40,    "cache_read": 900,     "cache_write_5m": 0, "cache_write_1h": 2048,  "cost_usd": 0.0241},
      "role_agent":   {"turns": 41, "input": 310, "output": 18200, "cache_read": 2104500, "cache_write_5m": 0, "cache_write_1h": 96400, "cost_usd": 2.4371},
      "other_agents": {"turns": 0,  "input": 0,   "output": 0,     "cache_read": 0,       "cache_write_5m": 0, "cache_write_1h": 0,     "cost_usd": 0}
    }
  ]
}
```

**Totals.** The top-level keys come in one of two shapes, set by what the provider reported:

- **Per-model** — a Claude response with a cost and a per-model split: `total_cost_usd`, and `model_usage`, a map from model ID to its `input_tokens`, `output_tokens`, `cache_creation_input_tokens`, `cache_read_input_tokens` and `cost_usd`. Each figure is summed over calls. An entry converted from flat counts whose model the token table did not list has `cost_usd` 0.0 and `"unpriced": true`, a mark it keeps as later calls on that model are added: the roll-ups name such a model in the report's price-table warning block, or price the entry's counts once the table lists it. A priced entry has no `unpriced` key. A call that reports no tokens — no per-model split and every count 0, such as a Claude response that errored before any model answered — leaves a per-model record's `model_usage` and cost as they were; only a cost the call reports itself is added.
- **Flat** — any other response (a Codex call, an older Claude CLI): `model` and the same four token counts at the top level, summed. There is no cost key. A task that ran on two models is kept in the per-model shape instead, each model's counts priced at its own rates; a call that reports no tokens leaves `model` as it was.

Both shapes carry `provider`, `agent` and `timestamp` (UTC) from the latest call, `rc_version`, `invocations` (the number of calls merged) and `elapsed_seconds` (summed). `effort`, the reasoning effort in force, is present only once a call has supplied one. A file written before `dispatches` existed keeps its totals, and its next merge starts the list.

**`dispatches`.** One entry per provider call, oldest first. Each merge appends one entry and copies the earlier ones unchanged.

| Field | Value |
|---|---|
| `session_id` | The call's session id: the `--session-id` a Claude call ran under, or the `thread.started` thread id of a Codex call. `null` when none is known. |
| `provider` | `claude` or `codex`; `script` for a CM script the wake ran in place of a provider call. |
| `exit_code` | The provider's exit status; `137` for a call SIGKILL ended; `null` when not known. |
| `killed` | `true` when a signal ended the call. |
| `elapsed_seconds` | This call's wall time. |
| `cost_source` | Where the call's cost came from, one of the four values below. |
| `wrapper`, `role_agent`, `other_agents` | Each `turns`, `input`, `output`, `cache_read`, `cache_write_5m`, `cache_write_1h` and `cost_usd`: the session reader's figures for the call ("The session reader", below). A captured Codex call has no reader report: `role_agent` carries the call's `input` (as Codex reports it, cache reads included), `output` and `cache_read` and its `cost_usd` priced from `token_pricing.json` with only `input` less `cache_read` charged at the input rate, `wrapper` and `other_agents` carry zeros, and `turns`, `cache_write_5m` and `cache_write_1h` are `null` in every part; when the table has no row for the model, every `cost_usd` is `null`. Every figure is `null` for any other call without a reader report — a failed or killed call, or a Claude call whose session records are missing. |

`cost_source` takes one of four values:

- `cli` — the cost the CLI's own response reported.
- `session-record` — the response gave no cost, and the cost is the `cost-state` total in the CLI's session record.
- `estimated` — priced from `token_pricing.json`: the session record had no `cost-state` line, a failed call's usage carried a cost of its own, or a captured Codex call was priced from its own token counts.
- `none` — there is no cost for the call.

**`captured` and `reason`.** A failed call — output that did not parse, or a killed call — merges like any other. `captured: false` and `reason` then lead the file and describe only the latest call: the next captured merge drops them, and they never zero a total or remove an entry. When the failed call printed no usage but its session records hold some, the call's tokens and cost are summed from the session reader's report (the whole session under the call's model), and `reason` ends `; usage recovered from the session record`.

**Kills.** A call the watchdog ends with SIGTERM merges through its own capture, with `killed: true`. When SIGKILL left no capture at all, the wake waits a bounded grace period for the provider's process group to exit, then merges one entry for each call in the session ids file ("The session ids file") that no entry names yet: `killed: true`, `exit_code: 137`, the usage from the session records when they exist, otherwise `captured: false` at zero cost.

**How the file is written.** Every merge writes a temp file and renames it into place, so a reader, or a merge interrupted before the rename, sees the previous file whole. An existing file that cannot be read, is not JSON, or is not a JSON object is never overwritten: it is renamed to `tokens.json.unreadable-<n>` (the first free `n` from 1), named in one warning line in the batch log, and the new file holds only the new call.

Two fields carry the record's contract:

**`model` must be the canonical model ID** — `claude-sonnet-5-5`, `claude-opus-5-5`, `gpt-6.1-sol`, and so on; the per-model shape's `model_usage` keys are the IDs the CLI reports. A shortname alias (`opus`, `sonnet`, `haiku`) in `model` makes every downstream tool keyed by canonical ID silently drop the record. The token-capture helper canonicalizes before write and rejects unmapped shortnames with a loud warning. Files that already carry a shortname are tolerated at read time (see "Read-time canonicalization" below), but every new write is expected to be canonical.

**`rc_version` must be the RC the task belongs to** — `v0.24.12` for any task that ran under the rc/v0.24.12 branch. Tasks that have no RC association (rare; usually utility scripts) may omit the field. It is not what attributes a task to an RC: both aggregators (`team/pm-agent/aggregate_tokens.py` and `team/scripts/lib/metrics_aggregator.py`) attribute a task by the `## Release Version` field of the task's `README.md`, and a task whose README has no such field is attributed to no RC. To move a task to another RC in the roll-ups, correct that README field; the `rc_version` in `tokens.json` is not read for attribution.

### The session reader

`pgai_agent_kanban.lib.claude_session_usage` reads one Claude CLI session's own records and reports its turns, tokens, cache writes and cost, split into three parts. After every Claude call the wake runs it for the call's session id, and its parts fill that call's `dispatches` entry. Its command line is in [operator-commands.md](operator-commands.md), "claude_session_usage".

**What it reads.** The CLI keeps a transcript of every session under `$CLAUDE_CONFIG_DIR/projects`, default `$HOME/.claude/projects`:

```text
projects/<project dir>/<session id>.jsonl                      the wrapper
projects/<project dir>/<session id>/subagents/agent-*.jsonl    each subagent, beside an agent-*.meta.json
```

- `wrapper` — the session's own record.
- `role_agent` — every subagent record whose `.meta.json` `agentType` is the dispatched role, in any case. A wrapper restart gives more than one.
- `other_agents` — every other subagent record: helpers of another type, or a record with no readable `.meta.json`.

**Per-part figures.** Each part reports `turns`, `input`, `output`, `cache_read`, `cache_write_5m`, `cache_write_1h` and `cost_usd`:

- `turns` counts distinct message ids. The lines of one turn share an id and count once, and an id seen in more than one record counts once, in the first part read: `role_agent`, then `other_agents`, then `wrapper`.
- `cache_write_5m` and `cache_write_1h` are `usage.cache_creation.ephemeral_5m_input_tokens` and `ephemeral_1h_input_tokens`. A line without `cache_creation` counts all its cache writes as five-minute writes.
- `cost_usd` is always priced from `token_pricing.json` by each turn's model, never taken from a session-wide total. Five-minute writes use `cache_creation_per_1m`, one-hour writes `cache_creation_1h_per_1m`; a model without the one-hour price is charged 1.6 times its five-minute price. A model the table does not list is priced at 0 and named in `unpriced_models`.

**The total.** `total` sums the parts' turns and tokens. Its `cost_usd` is the `totalCostUSD` of the wrapper's last `cost-state` line, with `cost_source` `cli`; without one it is the priced sum of the parts, with `cost_source` `estimated`. `priced_cost_usd` always carries the priced sum. When a `dispatches` entry takes its cost from the reader, a `cli` total is recorded there as `session-record`.

**Limits.** With no records for the session id it prints one line on stderr and exits 1. The record layout is the CLI's own, not a contract: a missing field reads as zero and an unreadable line is skipped. It reads Claude records only.

### Per-RC JSON rollup

Written by `team/scripts/lib/metrics_aggregator.py` on RC close (invoked from `team/scripts/cm/release.sh` Step 15a) and on demand by `metrics-report.sh` when a requested file is missing and a task `tokens.json` or `release-state/<version>.json` records that release. Path: `projects/<name>/metrics/rc/<version>.json`. The wake driver's finalize stage recomputes the rollup once more (`team/scripts/lib/metrics_rollup_refresh.sh`) whenever a task attributed to that RC writes its `tokens.json` after the rollup already exists — the CM release task that shipped the RC is the standing case, since its own usage is captured only after its session ends — so a shipped RC's rollup counts every task that worked it, that task's tokens and wall time included. The refresh is the same deterministic recompute as the original write; it never rewrites `history.csv`, whose row keeps the figures from RC close, and it never revisits rollups written before a task's `tokens.json` landed under the pre-refresh wake driver.

The rollup carries identity (`rc`, `project`, `workflow_type`), lifecycle (`opened_at`, `closed_at`, `wall_time_minutes`, `outcome`), task counts (`tasks.total`, `tasks.by_agent`), the full token breakdown, what each counted task added (`task_figures`) and, when the RC's tasks counted at least one code-graph query, a `codegraph_queries` block:

```json
{
  "rc": "v0.24.12",
  "project": "pgai-agent-kanban",
  "workflow_type": "release",
  "opened_at": "2026-05-18T01:04:37Z",
  "closed_at": "2026-05-18T02:30:15Z",
  "wall_time_minutes": 86,
  "outcome": "SHIPPED",
  "tasks": {
    "total": 8,
    "by_agent": { "pm": 1, "coder": 3, "writer": 1, "tester": 1, "cm": 2 }
  },
  "tokens": {
    "total":    { "input": ..., "output": ..., "cache_read": ..., "cache_write": ..., "invocations": ... },
    "by_model": { "claude-opus-5-5": { ... }, "claude-sonnet-5-5": { ... } },
    "by_agent": { "coder": { ... }, "tester": { ... }, ... }
  },
  "wall": {
    "by_agent": { "coder": { "seconds": 620, "task_count": 3 }, "tester": { "seconds": 90, "task_count": 1 }, ... }
  },
  "bugs_filed_during_verification": ["BUG-NNNN", ...],
  "operator_interventions": [
    { "timestamp": "2026-05-18T02:20:00Z", "stop_overridden": "cm-release.trigger-2.systemic-risk-high", "reason": "accepted" }
  ],
  "input_files": {},
  "task_figures": {
    "CODER-20260518-001-example": { "agent": "coder", "tokens": { ... }, "by_model": { ... }, "seconds": 210 }, ...
  },
  "codegraph_queries": {
    "total": 5,
    "by_subcommand": { "search": 0, "where": 2, "callers": 1, "callees": 0, "file": 1, "tests-for": 0, "impact": 0, "map": 0, "pack": 0, "docs-for": 0, "status": 0, "extractors": 0, "refresh": 1, "rebuild": 0 }
  }
}
```

`codegraph_queries` sums the code-graph verb runs each task of the RC counted in its `artifacts/codegraph_queries.json`: `total` is every run and `by_subcommand` names all fourteen subcommands: `search`, `where`, `callers`, `callees`, `file`, `tests-for`, `impact`, `map`, `pack`, `docs-for`, `status`, `extractors`, `refresh` and `rebuild`. The key is present only when the RC's tasks counted at least one code-graph query; an RC with none carries no `codegraph_queries` key. The per-day rollup does not carry it.

`bugs_filed_during_verification` lists the bug IDs claimed in the project's `bugs/.bug-claims.log` between the RC's `opened_at` and `closed_at`, both inclusive (no upper bound when `closed_at` is absent; empty when `opened_at` is), in file order, each ID once. `operator_interventions` holds one object per `## Operator Override` block in the project's `release-state.md` whose `Version:` is the RC, with that block's `timestamp`, `stop_overridden` and `reason`; a block naming another version is not counted. A missing claims log or override block gives `[]`.

`wall.by_agent` carries each agent's own wall-clock time, summed from that agent's tasks' `elapsed_seconds` (in the per-task `tokens.json` schema above), alongside a `task_count` of how many of that agent's tasks in this RC actually carried a usable value. It exists because `wall_time_minutes` above is a single RC-level figure every agent shares, which cannot answer "how long does coder's own work typically take" per agent. A task whose `tokens.json` omits `elapsed_seconds`, or carries a non-numeric one, is left out of both the sum and the count rather than folded in as a zero. Downstream averaging divides `seconds` by `task_count` itself; the rollup only carries the raw per-agent sums. Absent from a rollup written before this field existed, `wall.by_agent` reads as a missing key to older readers, which they must treat as "no per-agent wall data available," exactly like any other rollup lacking the field.

`task_figures` holds, by task ID, what each counted task added: its `agent`, its `tokens` and `by_model` entries and, when it has them, its `seconds` and `codegraph_queries`. A rewrite counts every task that still has a `tokens.json` from that file and carries over the saved entries of tasks that have none anywhere in the project (a purged folder), so a purged task stays counted in the task count, the tokens, the wall time and the code-graph queries. A task moved to another release is counted only there. A saved rollup without `task_figures` that counts more tasks than are left is kept as saved, with one warning line naming it.

A version that no task names and that has no `release-state/<version>.json` gets no rollup: `metrics_aggregator.py --rc` writes nothing, prints the `metrics_aggregator.unknown_release` refusal and exits 1. A saved rollup of such a version, whose tasks were all purged since, is kept as it is.

Aggregation is fully deterministic and idempotent. Running `aggregate_rc()` twice on the same RC produces the same bytes (sorted keys, fixed indent). Deleting a rollup and regenerating it is the supported recovery path for any rollup that drifted, was hand-edited, or pre-dates a schema fix.

### Per-day JSON rollup

Written lazily on demand: `metrics-report.sh --day 2026-05-18` invokes `aggregate_day()` if the file is missing, older than the newest task `tokens.json` timestamped on that day, or still counts a task whose `tokens.json` has since been re-stamped onto another day. Path: `projects/<name>/metrics/day/<YYYY-MM-DD>.json`.

A per-day rollup sums every per-task `tokens.json` whose timestamp falls within that UTC calendar day, regardless of which RC each task belongs to. It also records which RCs contributed (`rcs_included`), which RCs shipped that day (`rcs_shipped`: a `release-state/<v>.json` reading `"outcome": "shipped"` with its `closed_at` on the day), the tasks it counts (`task_ids`: their IDs, sorted, one for each task in `tasks.total`), and the day's summed task wall time (`wall`: the tasks' `elapsed_seconds` and how many carried one). Because it names its tasks, a rebuild leaves out a task recorded again on a later day, and a rollup that counts a task whose folder was purged is read as saved; one written before `task_ids` holds only the count:

```json
{
  "date": "2026-05-18",
  "project": "pgai-agent-kanban",
  "rcs_included": ["v0.24.11", "v0.24.12"],
  "rcs_shipped": ["v0.24.11"],
  "tasks": { "total": ..., "by_agent": { ... } },
  "task_ids": ["CODER-20260518-001-example", ...],
  "tokens": {
    "total":    { "input": ..., "output": ..., "cache_read": ..., "cache_write": ..., "invocations": ... },
    "by_model": { ... },
    "by_agent": { ... }
  },
  "wall": { "seconds": ..., "task_count": ... }
}
```

Day rollups are derived from the same per-task data as RC rollups; they are not derived from RC rollups. This matters when a single RC straddles a UTC day boundary: the day file counts only the portion that timestamps into that day, while each RC file counts the whole RC.

### Cumulative `history.csv`

Written by `team/scripts/lib/metrics_csv_writer.py` on RC close (invoked from `team/scripts/cm/release.sh` Step 15b). Path: `projects/<name>/metrics/history.csv`.

One row per RC, appended on close, never modified. The header is written on first call and never re-emitted. Columns, in order:

```
rc, project, workflow_type, opened_at, closed_at, wall_time_minutes,
outcome, tasks_total, tasks_pm, tasks_coder, tasks_writer, tasks_tester,
tasks_cm, input_tokens, output_tokens, cache_read_tokens,
cache_write_tokens, cache_hit_rate_pct, bugs_filed_during, operator_waivers,
blocked_minutes
```

`cache_hit_rate_pct` is `cache_read_tokens / (input_tokens + cache_read_tokens) * 100`, rounded to one decimal. `bugs_filed_during` and `operator_waivers` are the lengths of the rollup's `bugs_filed_during_verification` and `operator_interventions` lists, read from the claims log and the override blocks as above. The remaining fields map directly to the per-RC rollup.

`blocked_minutes` sits last, after the columns that were already a published contract, so every positional consumer keeps reading the same fields at the same offsets. It carries the RC's merged blocked-interval total in minutes — `0` for an RC that was never blocked, and an empty cell when the rollup has no usable value, which the dashboard renders as a dash. See "Blocked" in [dashboard.md](dashboard.md) for what the intervals are and how they are merged.

Concurrent RC closes are serialized with an exclusive `fcntl` advisory lock on `history.csv` itself; the writer also performs a TOCTOU-safe duplicate check inside the lock, so re-running a release that already wrote a row is a no-op rather than a duplicate. Append-only is the contract — the file is meant to be tailed, piped into spreadsheets, or shipped to Grafana with no further transformation. Do not edit existing rows. If a row is wrong, fix the upstream rollup and accept that the historical CSV row stays as written; the kanban's append-only audit is more valuable than retrospective edits.

### Read-time canonicalization (backfill)

Legacy `tokens.json` files may carry the shortname `model` field (`opus`, `sonnet`, `haiku`) and have no `rc_version`. The aggregator handles both gracefully without rewriting any source file:

- Shortnames are mapped at read time: `opus` -> `claude-opus-4-8`, `sonnet` -> `claude-sonnet-4-6`, `haiku` -> `claude-haiku-4-5-20251001`. Each target is the model a recorded shortname stood for, not the current default, and does not follow `[models.<provider>] default`. Any other unrecognized model string is left as-is with a single stderr warning.
- Missing `rc_version` is resolved by reading `## Release Version` from the task's `README.md`; tasks without that field are excluded from per-RC rollups but still contribute to per-day rollups.

The source files are not modified by the aggregator. Historical fidelity is preserved; canonicalization happens in memory at aggregation time. Current writes are expected to be canonical at the source, so the read-time map is a compatibility shim.

### Block ledger: `blocked-intervals.jsonl`

Path: `projects/<name>/metrics/blocked-intervals.jsonl`. This file is the one record of every block the project has had. That covers task blocks and HALTs, whether the chain or an operator raised them. It feeds both the per-RC `blocked_minutes` and the reliability streaks. The file holds one JSON object per line, is appended to and never rewritten, and is created by the first block. No file means no block has been recorded. "Reliability (left pane)" in [dashboard.md](dashboard.md) says which events are blocks.

| Field | Values | Meaning |
|---|---|---|
| `version` | `vX.Y.Z` or `no-rc` | The project's Active RC when the block was raised. `no-rc` is used between releases and is never counted toward an RC's blocked minutes. |
| `kind` | `block-start`, `block-end`, `block-escalate` | Opens a block or closes it. `block-escalate` marks an open block as one a human must clear, without closing it. |
| `source` | `task:<TASK-ID>`, `halt:project`, `halt:global` | What blocked. A start and its end pair on `version` and `source`. A chain-role `wake-batch.sh` firing that meets the global HALT exits before any batch starts and writes no `halt:global` record; a provider wake script run directly still writes one. |
| `timestamp` | ISO-8601 | When the event happened. |
| `class` | `human`, `any` | On a start or an escalate, the block's class. On an end, who resolved it: `human` when a human had to. |
| `cause` | `chain`, `operator` | Who raised the block. `operator` blocks count toward blocked minutes and are left out of the streaks. |
| `reason_code` | a code | Why the block was raised, on a start: for example `per_task_timeout`, `needs_human`, or a CM HALT's error key. How it was resolved, on an end: for example `requeue`, `reset`, `unhalt`, `done`. |

The first four fields are required. The last three are optional. A record without them, which includes every record written before they existed, reads as `cause` `chain`, `class` `any` and no reason code. A value outside the listed vocabulary also reads as the default. A block is class `human` when its start says so, when it carries a `block-escalate` line, or when its end's class is `human`. Every other block is `any`.

Example, one task block an operator released with `reset.sh`:

```json
{"class": "any", "cause": "chain", "kind": "block-start", "reason_code": "agent_unclassified", "source": "task:example-task", "timestamp": "2026-09-18T10:00:00+00:00", "version": "v2.24.0"}
{"class": "human", "kind": "block-end", "reason_code": "reset", "source": "task:example-task", "timestamp": "2026-09-18T11:00:00+00:00", "version": "v2.24.0"}
```

Every ledger write is best-effort. A write that fails prints one warning and never changes the status write, triage step, operator command or wake cycle it accompanies. For history written before the ledger recorded class and cause, see "`reliability-backfill.sh`" below.

### Reliability streaks: `reliability.json`

Path: `projects/<name>/metrics/reliability.json`. It holds the two streaks the rc-metrics pane's Reliability block shows. "Reliability (left pane)" in [dashboard.md](dashboard.md) defines them. The file is rewritten whole after every ledger write and once at RC close. Both rewrites are best-effort: a failure leaves the previous file in place. `python3 -m pgai_agent_kanban.metrics.reliability refresh --project <name>` rewrites it on demand. The pane, `metrics-report.sh --reliability` and the `GET /projects/{name}/reliability` route in [operator-api.md](operator-api.md) read this file and never compute it.

Top level: `schema_version` (`1`), `project`, `computed_at`, `first_record_at` (the earliest ledger record, `null` for an empty ledger), and two streak objects, `hands_off` (class `human`) and `clean` (class `any`). Every timestamp is UTC. Each streak has:

| Field | Meaning |
|---|---|
| `class` | `human` for `hands_off`, `any` for `clean`. |
| `status` | `resolved`, `open` (the last qualifying block is still open), or `no block on record`. |
| `rcs` | Shipped RCs whose `closed_at` is after `since`, not counting the block's own RC. `0` while open. |
| `hours` | Hours from `since` to `computed_at`, to two decimals. `0` while open. The pane and `metrics-report.sh --reliability` do not show this figure: they count from `since` to the time they render. |
| `since` | The last block's resolution time. `first_record_at` when there is no block on record. `null` while open. |
| `last_block` | That block: `time`, `rc`, `task`, `source`, `reason_code`, `class`, `cause`, `escalated`, and `resolution` (`time`, `class`, `reason_code`; `null` while open). `null` when there is no block on record. |

Operator-caused blocks, and the HALT an OVERWATCH repair holds while it runs (reason code `overwatch_repair`), are left out of both streaks. An RC counts as shipped when its `metrics/rc/<version>.json` has `"outcome": "shipped"` (in any letter case) and a `closed_at`. Clean's `rcs` and `hours` are each capped at Hands-off's.

### `metrics-report.sh` CLI

`team/scripts/metrics-report.sh` is the operator-facing entry point for everything under `metrics/`. The scope flags select what to emit; output goes to stdout in the requested format.

| Flag | Argument | Purpose |
|---|---|---|
| `--rc` | `vX.Y.Z` | Emit the per-RC rollup JSON. Triggers on-demand aggregation if the file is missing and a task of that version has a `tokens.json` or the project has `release-state/<version>.json`; otherwise exits 2 and writes nothing. |
| `--day` | `YYYY-MM-DD` | Emit the per-day rollup JSON. Triggers on-demand aggregation if the file is missing or older than the newest `tokens.json` timestamped on that day. |
| `--csv` | (none) | Emit the full contents of `history.csv`. Combine with `--project` to filter. |
| `--format` | `jsonl` \| `json` | `jsonl`: emit one JSON object per line (JSON Lines). Without `--rc` or `--day`, streams every per-RC rollup found, sorted by version. `json`, with `--reliability` only: print the project's `reliability.json` as stored. It needs `--project` (or `PGAI_PROJECT_NAME`) and exits 2 when the file is missing or unreadable. |
| `--tail` | (none) | Live-tail `history.csv` via `tail -f`. Streams each new row as `team/scripts/cm/release.sh` appends it. Stop with Ctrl-C. |
| `--reliability` | (none) | Print each project's Hands-off and Clean streak lines from `reliability.json`, the same lines the rc-metrics pane shows. Without `--project`, covers every project in `projects.cfg`. A missing or unreadable file prints a placeholder line and still exits 0. Cannot be combined with `--rc`, `--day`, `--csv` or `--tail`. |
| `--now` | ISO-8601 time | With `--reliability`: count each streak's hours to this time instead of the current time. |
| `--project` | `<name>` | Project to operate on. Required (or set `PGAI_PROJECT_NAME`) in every mode except `--reliability`. |
| `--kanban-root` | `<path>` | Override `PGAI_AGENT_KANBAN_ROOT_PATH`. |

Example invocations:

```bash
# Per-RC rollup for v0.24.12
"$PGAI_AGENT_KANBAN_ROOT_PATH/scripts/metrics-report.sh" --rc v0.24.12

# Per-day rollup for today (UTC)
"$PGAI_AGENT_KANBAN_ROOT_PATH/scripts/metrics-report.sh" --day 2026-05-18

# Full history CSV
"$PGAI_AGENT_KANBAN_ROOT_PATH/scripts/metrics-report.sh" --csv

# Filtered CSV for a different project
"$PGAI_AGENT_KANBAN_ROOT_PATH/scripts/metrics-report.sh" --csv --project pgai-chomp-man

# Streaming JSON Lines for every RC ever closed
"$PGAI_AGENT_KANBAN_ROOT_PATH/scripts/metrics-report.sh" --format jsonl

# Live tail of new RC closes
"$PGAI_AGENT_KANBAN_ROOT_PATH/scripts/metrics-report.sh" --tail

# Hands-off and Clean streaks, every registered project, then one project
"$PGAI_AGENT_KANBAN_ROOT_PATH/scripts/metrics-report.sh" --reliability
"$PGAI_AGENT_KANBAN_ROOT_PATH/scripts/metrics-report.sh" --reliability --project pgai-agent-kanban

# One project's reliability.json, as stored
"$PGAI_AGENT_KANBAN_ROOT_PATH/scripts/metrics-report.sh" --reliability --format json --project pgai-agent-kanban
```

Exit codes: 0 on success (warnings on stderr are fine), 1 on usage or configuration errors, 2 when the requested data does not exist (no rollup file, empty CSV, etc.). Downstream consumers should treat exit 2 as "nothing to report for this scope" rather than a hard failure.

### `reliability-backfill.sh`

`team/scripts/reliability-backfill.sh` rebuilds a project's block-ledger records, with `class`, `cause` and `reason_code`, from evidence already on disk. Use it for history written before the ledger recorded those fields. It runs in two steps, review and then merge:

```bash
# 1. Write the sidecar for review. The ledger is left byte-identical.
"$PGAI_AGENT_KANBAN_ROOT_PATH/scripts/reliability-backfill.sh" --project pgai-agent-kanban

# 2. After review, append the sidecar records the ledger lacks.
"$PGAI_AGENT_KANBAN_ROOT_PATH/scripts/reliability-backfill.sh" --project pgai-agent-kanban --apply
```

`--project` defaults to `PGAI_PROJECT_NAME`.

**Step 1** writes `projects/<name>/metrics/blocked-intervals.backfill.jsonl`. Each line is a ledger record plus a `backfill` object with four fields:

- `block`: the block the line belongs to;
- `block_class`: the class that block reads as;
- `in_ledger`: whether the ledger already has this line;
- `basis`: the evidence the line rests on.

The evidence it reads:

- the ledger;
- each task folder's `artifacts/block-evidence/triage-*.json` and its `status.md` (`## State`, `## Block Record`), live and archived;
- `logs/sentinel-writes.log`;
- `metrics/rc/*.json`;
- `release-state.md`.

A block the ledger leaves open is closed as follows:

- A triage `act` inside the block closes it, class `any`.
- Otherwise, unless the task is BLOCKED now, it closes at its RC's close with reason code `rc_closed`. A task block closed that way is class `human`. A block whose RC has not closed stays open.

Two more rules set a block's class. A triage `escalate` inside a block marks it `human`. A HALT block takes the class of the task blocks of its RC that it overlaps: `human` if any of them is `human`.

**Step 2** (`--apply`) reads the sidecar, not the evidence. It appends every sidecar record the ledger lacks, never rewrites or deletes a line, then refreshes `reliability.json`. A field the sidecar rebuilt for a line the ledger already has stays in the sidecar. A second run, with or without `--apply`, adds no records.

Exit codes: 0 when the sidecar is written or applied. 2 when the run is refused and nothing is written. The refusals are no project or an unknown one, a malformed ledger, `--apply` with no sidecar, and a malformed sidecar.

### The `rc-metrics` dashboard window

The left pane of the kanban dashboard's window 7 (`rc-metrics`) renders a live operator view of the same data, rendered when its data changes and at least every `slow_refresh_seconds` while its window is active (visibility-aware — see "Refresh cadence" in `docs/dashboard.md`). It runs `team/scripts/dashboard/metrics.sh` under `cadence-loop.sh` so truecolor is preserved.

The pane shows three stacked blocks:

- **Today** — per-project summary for the current UTC day: RCs shipped that day, RCs touched (the RCs the day's tasks belong to), the day's summed task wall time (`(unknown)` when no task carried a duration), total tokens with cache-hit percentage, task count. Computed on each render from the project's per-task `tokens.json` files by `metrics_aggregator.py --day <today> --print`, the same figures as the per-day rollup; the pane writes no file.
- **Current RC** — per-project open-RC progress: tasks done / total, elapsed wall time, tokens so far. Sourced from `metrics/rc/<active>.json` per project plus the project's `release-state.md` for active-RC discovery.
- **Reliability** — two lines per project. **Hands-off** gives the releases shipped and the hours elapsed, to the time the pane renders, since the last block a human had to clear. **Clean** gives the same since the last block of any kind, including the ones the system cleared itself, so it is never longer than Hands-off. A block is a task going `BLOCKED` or `Needs Human`, a per-task timeout kill, or a HALT the chain raised. An operator-raised HALT is not a block. Sourced from `metrics/reliability.json` per project. "Reliability (left pane)" in [dashboard.md](dashboard.md) has the line format and the full rules, and `metrics-report.sh --reliability` prints the same lines.

The pane is intentionally facts-only: no pace projections, no comparison to historical averages, no charts. Operators who want richer views should consume `history.csv` or the per-RC JSON files directly through their tool of choice.

### `team/scripts/cm/release.sh` integration

`team/scripts/cm/release.sh` Step 15 invokes both writers as a non-blocking pair. Step 15a runs `metrics_aggregator.py` to write the per-RC JSON; Step 15b runs `metrics_csv_writer.py` to append the history.csv row from that JSON. Both steps are wrapped in non-blocking error handling: if either fails, the release still ships and a `[metrics]` WARNING is printed to stderr. The release contract (branch merged, tag pushed, state file updated) does not depend on metrics succeeding. Operators who notice missing rollups can rebuild them after the fact by deleting the file and re-running `metrics-report.sh --rc <version>`.

### `cost-report.sh` (backward-compatibility wrapper)

`team/scripts/cost-report.sh` is preserved as the cost-specific lens on the same underlying data. Existing cron jobs, alert scripts, and operator muscle memory continue to work; the script now prints a footer pointing at `metrics-report.sh` for the richer surface. New code and new tooling should target `metrics-report.sh` directly. See "Tracking Token Costs" below for the cost-report flag set, the cache-aware cost decomposition, and how the cost numbers feed provider decisions.

### What is explicitly out of scope

The metrics surface ships data, not interpretation. The following are deliberately not built and should not be added without a fresh priority brief:

- Pace projections ("RC will complete in ~30 min")
- Comparison to historical averages
- Multi-day or multi-RC trend charts
- Per-provider arbitrage recommendations
- Anomaly detection ("this RC used 3x more tokens than typical")
- Any visualization beyond the `rc-metrics` window's facts-only pane

These are all reasonable future work, and the schemas above are designed to support them as derived consumers. None of them belong in the framework's metrics layer itself. Build them externally — Grafana, notebooks, spreadsheets, whatever fits — against `history.csv` and the per-RC JSON files. The contract the framework commits to is the data, not the chart.

## Tracking Token Costs

The kanban captures token usage on every provider call the wake makes, Claude or Codex, rolls those counts up per RC and per day, and translates them into dollar estimates with `cost-report.sh`. The output is the operator's source of truth for what the kanban actually costs to run and which provider arrangement makes sense going forward.

### What is captured

Three layers of data accumulate as the kanban runs:

**Per-task — `projects/<name>/tasks/<task-id>/artifacts/tokens.json`.** Written after each provider call. One file per task, whose totals sum every call of the task: `total_cost_usd` and the per-model `model_usage` counts, or, in the flat shape, the four token counts under one `model`. A task whose calls ran on both providers, or on two models, is kept in the per-model shape: each flat call's counts become a `model_usage` entry under its own model, priced from the token table, so the totals still sum every call and no model's tokens are priced at another's rates. It also carries `provider`, `agent`, `rc_version`, `invocations`, `elapsed_seconds` and `timestamp`. The `dispatches` list keeps one entry per call: its session id, exit code, kill flag, `cost_source`, and turns, tokens, cache writes and cost for the wrapper, the role agent and other subagents. "Per-task `tokens.json` schema" above has every field. This is the raw datum every roll-up derives from.

**Per-RC — `projects/<name>/usage/rc/<version>-tokens.json`.** Written by the aggregator (invoked from `team/scripts/cm/release.sh` at ship time, or on demand). Contains a `version`, a `shipped_at` timestamp, a `tasks` array (one entry per task that contributed to the RC, with agent, token counts, and `cost_usd`), and a `totals` block aggregating the whole RC.

**Per-day — `projects/<name>/usage/daily/YYYY-MM-DD.json`.** Written end-of-day or on demand. Contains `date`, `project`, an `rcs_shipped` list, a `task_ids` list naming every task it counts, a `totals` block, and a `by_agent` breakdown.

If a roll-up file the report's scope needs is missing, older than the newest per-task `tokens.json` it is built from, still counts a task whose record has since moved to another UTC day or release, holds a task's row with a cost and no tokens while that task's `tokens.json` records tokens, or names in `unpriced_models` a model `token_pricing.json` now lists while one of its tasks' `tokens.json` still has tokens on that model priced from the table and the table was changed after the roll-up was written, `cost-report.sh` invokes `team/pm-agent/aggregate_tokens.py` to rebuild it from the per-task files, then proceeds with the report. A missing per-RC roll-up is built only when a task of that release has a `tokens.json`; for a release no task names the report prints `no data` and saves nothing. A rebuilt per-RC roll-up keeps its first `shipped_at`, and the wake's finalize stage refreshes it whenever a task of that RC lands its `tokens.json` after it was written, exactly as it refreshes the metrics rollup.

**A saved roll-up is never rebuilt into less than it holds.** A task it counts whose folder has since been purged is carried into a rebuild from the roll-up's own per-task figures (an RC roll-up's `tasks` entries, a day roll-up's `task_figures`), while every other task is recomputed. One that counts such a task without holding its figures, or that names no tasks and has no `tokens.json` in its scope now, is read as saved, so the retention purge never zeroes a past day or RC. When such a roll-up would otherwise have been rebuilt, `cost-report.sh` prints one `NOTE:` line on stderr naming it and why. The metrics day roll-ups follow the same rule.

### Cache token economics

Anthropic bills four distinct token categories on every Claude API call. Cost data in the kanban only makes sense once you understand what each category is and why one of them dominates this framework's spend.

**The four billing categories.** Anthropic charges separately for:

| Category | tokens.json field | Rate relative to input | Why it exists |
|---|---|---|---|
| Input (new) | `input_tokens` (Claude) | 1.00x (base rate) | Fresh prompt content the model has not seen this session. |
| Cache writes | `cache_creation_input_tokens` | 1.25x (five-minute writes), 2x (one-hour writes) | Tokens added to the prompt cache this turn, so future turns can read them cheaply. |
| Cache reads | `cache_read_input_tokens` | 0.10x or less (0.05x for `claude-opus-5-5` and `claude-sonnet-5-5`) | Tokens served from a previously written cache entry. |
| Output | `output_tokens` | 5.00x (varies by model) | Tokens the model generated. |

The exact dollar amounts live in the kanban's `token_pricing.json` (`scripts/lib/` under the kanban root on an installed kanban, `team/scripts/lib/` in a source checkout) under `providers.<provider>.models.<model>`: `input_per_1m`, `output_per_1m`, `cache_read_per_1m`, `cache_creation_per_1m` (five-minute cache writes) and `cache_creation_1h_per_1m` (one-hour cache writes; a model without it is priced at 1.6 times `cache_creation_per_1m`). Do not memorize numbers from this document — they will drift. The ratios above are how Anthropic structures the pricing; the cache-read ratio varies by model, and the absolute rates change over time.

**Why cache reads dominate this framework's input volume.** The kanban runs each agent task as a fresh `claude -p` invocation. There is no persistent agent process holding context between tasks; every task pays to load the governance stack (DIRECTIVES, OVERVIEW, SOP, role file, project README, task README, task status) from scratch.

That sounds expensive. It is not, because Anthropic's prompt cache absorbs almost all of it. The governance stack is large and stable; once cached, it returns as `cache_read_input_tokens` at a tenth of the normal input rate or less on subsequent invocations within the cache window. Only the small per-task delta — the actual user prompt, the changed task state — shows up as `input_tokens` at the full rate.

The net effect is that `cache_read_input_tokens` typically accounts for the large majority of input *volume* across a busy day, but represents only a small fraction of input *cost* because of the cache-read multiplier. A report that summed only `input_tokens` would under-report real input volume by one to two orders of magnitude. The report shows all four categories with their token counts, so the cache economics are visible rather than buried.

**Worked example — a single CODER invocation.** A representative `tokens.json` record from a CODER task:

```json
{
  "model": "claude-opus-5-5",
  "provider": "claude",
  "agent": "coder",
  "input_tokens": 7,
  "output_tokens": 1200,
  "cache_creation_input_tokens": 11603,
  "cache_read_input_tokens": 44108,
  "invocations": 1,
  "elapsed_seconds": 151,
  "timestamp": "2026-05-16T13:14:32Z"
}
```

Total input *volume* is `7 + 11,603 + 44,108 = 55,718` tokens. Only 7 of those (0.01%) are paid at the full input rate. Cache reads alone are 79% of input volume. This is the typical shape of a CODER invocation in this framework: a small delta against a large cached prefix.

The cost decomposition (using the `token_pricing.json` rates for `claude-opus-5-5` — verify against the live file before quoting numbers in any decision document) shows the trade-off clearly:

- `7 input × input_per_1m / 1M` — negligible
- `11,603 cache writes × cache_creation_per_1m / 1M` — the largest single line
- `44,108 cache reads × cache_read_per_1m / 1M` — material but small
- `1,200 output × output_per_1m / 1M` — the second-largest line

Across this one invocation, cache *creation* costs more than cache reads — the 1.25x multiplier on the writes (a flat record's writes are priced as five-minute writes) outweighs the volume of reads at the 0.05x rate. The arithmetic flips across many invocations that reuse the same cached prefix: write once at 1.25x, read many times at 0.05x, and the read side wins the running total.

That asymmetry is the whole point of the prompt cache. The kanban's task-per-invocation model takes the cache write hit on the first task that loads a given context, then amortizes it across every subsequent task that reads the same prefix back. Day-scope and month-scope cost reports show the amortized picture; single-task or single-invocation analysis shows the per-call picture.

Compare against what this would cost without caching: `55,718 × input_per_1m / 1M`. The difference depends on the live rate sheet and on how many tasks read the same cached prefix inside one cache window; work it out from `token_pricing.json` rather than assuming a figure.

### Running cost-report.sh

`cost-report.sh` lives at `team/scripts/cost-report.sh`. With no scope flag it reports month-to-date. It always needs a project: `--project`, or `PGAI_PROJECT_NAME` when the flag is absent. With neither it exits 1.

Give at most one scope flag; `--since` and `--until` are the one pair that combines, into an explicit range. Any other two scope flags exit 1 with `conflicting scope flags`. The other flags compose freely with the scope.

| Flag | Argument | Purpose |
|---|---|---|
| `--month` | `YYYY-MM` | Report on a specific calendar month. Without any scope flag: the current month to date. |
| `--day` | `YYYY-MM-DD` | Report on a single day. |
| `--rc` | `vX.Y.Z` | Report on a single RC. A version given without the leading `v` gets one. |
| `--week` | `YYYY-Www`, `current`, or none | Report on an ISO week, Monday through Sunday. `current` or no argument: Monday through today. |
| `--year` | `YYYY`, `current`, or none | Report on a calendar year. `current` or no argument: January 1 through today. |
| `--since` | `YYYY-MM-DD` | Report from this date through today, or through `--until` when both are given. |
| `--until` | `YYYY-MM-DD` | Report from the earliest available day through this date, or from `--since` when both are given. |
| `--last` | `N` | Report on the N most recent days through today: `--last 1` is today only, `--last 7` is today and the six days before it. |
| `--last-N-days` | `N` | Alias for `--last`. |
| `--project` | `<name>` | The project to report on. Default: `PGAI_PROJECT_NAME`; there is no built-in default. |
| `--csv` | (none) | Emit CSV instead of the human-readable block. Column order is stable. |
| `--kanban-root` | `<path>` | Override `PGAI_AGENT_KANBAN_ROOT_PATH`. |
| `-h`, `--help` | (none) | Print the usage text and exit. |

Example invocations:

```bash
# Specific month
"$PGAI_AGENT_KANBAN_ROOT_PATH/scripts/cost-report.sh" --month 2026-05

# Single day
"$PGAI_AGENT_KANBAN_ROOT_PATH/scripts/cost-report.sh" --day 2026-05-16

# Single RC
"$PGAI_AGENT_KANBAN_ROOT_PATH/scripts/cost-report.sh" --rc v0.23.22

# ISO week, and the last seven days
"$PGAI_AGENT_KANBAN_ROOT_PATH/scripts/cost-report.sh" --week 2026-W19
"$PGAI_AGENT_KANBAN_ROOT_PATH/scripts/cost-report.sh" --last 7

# Explicit date range
"$PGAI_AGENT_KANBAN_ROOT_PATH/scripts/cost-report.sh" --since 2026-05-01 --until 2026-05-15

# Name the project
"$PGAI_AGENT_KANBAN_ROOT_PATH/scripts/cost-report.sh" --project pgai-chomp-man

# CSV output for spreadsheet analysis
"$PGAI_AGENT_KANBAN_ROOT_PATH/scripts/cost-report.sh" --month 2026-05 --csv
```

The script exits 0 on success (warnings on stderr are fine) and 1 on usage or configuration errors. If there is no data for the requested scope it prints `no data for <scope>` and exits 0.

### How to read the report

The human-readable report is organized as a header, then a sequence of blocks. The blocks are stable; absent data hides a block rather than re-shuffling layout. Read it from top to bottom: each block narrows from raw activity to per-dimension breakdowns to the decision data.

A month-scope report on the Claude provider looks like this:

```
=== Token Usage: May 2026 — pgai-agent-kanban ===
Days with activity: 12 / 16
RCs shipped:        7
Total invocations:  342

Token totals:
  Input (new):                        4,128 tokens
  Cache writes:                   1,256,400 tokens
  Cache reads:                    9,884,200 tokens
  Output:                           487,910 tokens

By agent (cost share):
  CODER   $42.18 (56%)  — 14 invocations/day avg
  TESTER  $14.07 (19%)  — 4 invocations/day avg
  ...

By model:
  claude-sonnet-5-5            $75.04 (100%)

Total cost:         $75.04
Daily average:      $6.25
Projected monthly:  $187.60 (extrapolated from observed days)

Subscription comparison:
  Anthropic Pro programmatic credit ($20.00):   $168 short
  Anthropic Max programmatic credit ($200.00):  $12 surplus
  ...
```

Read it in this order:

**Price-table warning block.** When any cost in scope was computed from `token_pricing.json`, or a record named a model the table has no rates for, the report opens with this block above the header:

```
*** WARNING: some or all costs in this report were computed from the price table
*** <kanban root>/scripts/lib/token_pricing.json -- keep its per-model rates current.
*** No price in that table for: <model>, <model> -- counted at $0.00.
```

The second line names the table file. The third appears only when some record's model has no entry in the table: each such model is listed, and its records are counted at $0.00. Add the missing entry, re-run, and the cost appears, in the report of a finished release or day too: a saved roll-up that counted the model at $0.00 is rebuilt on the next run ("Keeping token_pricing.json fresh" below). A report built only from records that carry their own cost has no warning block.

**Header line.** `=== Token Usage: <scope> — <project> ===`. The scope label is whatever you asked for: `May 2026` for `--month`, `Day 2026-05-16` for `--day`, `RC v0.23.22` for `--rc`. The project name comes from `--project` or the default.

**Activity context.** Three lines orient you to how much work this scope represents, and a fourth when it counted code-graph queries:

- `Days with activity: N / M` — number of distinct days that produced any token usage, against the days elapsed in the scope. A 12-of-16 ratio means four days were quiet (no agent runs). Only shown for month scope.
- `RCs shipped: N` — distinct RC versions whose release-state record (`release-state/<version>.json`) says `"outcome": "shipped"`, with its close time (`closed_at`, as a UTC day) inside the scope; 0 when the project has no `release-state/` folder. No roll-up file is read for it. For day scope this becomes `RCs on this day: N`. For RC scope it becomes `RC: vX.Y.Z`.
- `Total invocations: N` — sum of `invocations` across every `tokens.json` in scope. One invocation is one provider call. A single task may produce multiple invocations if the agent restarted.
- `codegraph_queries: N` — code-graph verb runs made inside the scope's tasks. Shown only when N is above zero; `--csv` never carries it.

**Token totals (the four-category block).** This is the cache-aware breakdown described in the previous subsection. Each line shows a category and its token count:

- `Input (new):` — input tokens not served from cache, for every provider. A
  Claude record's `input_tokens` already excludes cache reads and is counted
  as it is; a Codex record's `input_tokens` includes them, so its count here
  is `input_tokens` less `cache_read_input_tokens`. The task's `tokens.json`
  keeps the provider's own figure; the roll-ups, this report, the dashboard's
  cost and metrics panes and `GET /costs` all show the uncached count.
  Usually tiny in this framework.
- `Cache writes:` — `cache_creation_input_tokens` (always 0 on Codex, which
  reports no cache writes).
- `Cache reads:` — `cache_read_input_tokens`.
- `Output:` — `output_tokens`.

Where the dollars come from depends on the record:

- **A Claude record in the per-model shape** carries the cost the Claude CLI reported (`total_cost_usd`). That figure goes into `Total cost` as reported and is not split by category, so a scope holding only such records shows token counts alone, as in the sample above.
- **A record without a cost of its own** — the flat shape a Codex call writes, or an older Claude CLI's — is priced from `token_pricing.json`: input at `input_per_1m`, cache writes at `cache_creation_per_1m` (the five-minute rate; a flat record does not split its writes, so `cache_creation_1h_per_1m` is not applied), cache reads at `cache_read_per_1m`, output at `output_per_1m`. A model the table does not list is priced at $0 and named in the warning block.

When any cost in scope was priced from the table, each line also shows a dollar amount. Those amounts cover the table-priced records only, so they sum to `Total cost` only when every record in scope was table-priced. For those records, each line's count times its model's rate for that line is the amount shown, Codex included.

A roll-up file without per-category cost fields also shows token counts alone, with `Total cost` taken from the total stored in it. To rebuild an RC or day from the per-task files, delete its roll-up file and re-run `cost-report.sh`; the missing roll-up triggers a fresh build.

**By agent (cost share).** Per-agent dollar amount, percentage of total cost, and average invocations per day. Sorted by cost descending. This answers "which agent is the expensive one this scope." CODER usually dominates because it does the most work per task; significant share from any other agent (especially TESTER or PM running gap-analysis loops) is worth a look. The percentage uses the same `Total cost` figure shown below, so the numbers add up.

**By model.** Cost share per model name, under the ID each record carries: the IDs the Claude CLI reported in a per-model record (`claude-sonnet-5-5`, `claude-opus-5-5`), the record's `model` in a flat one (`gpt-6.1-sol`). How a task that used more than one model is split depends on the scope:

- **A per-release report (`--rc`)** counts each task once, under the first model in its record, with the task's whole cost.
- **Every other scope** reads the per-day roll-ups, which split a per-model record by model: each model gets its own tokens and its own reported cost.

A table-priced model the table does not list shows $0.00 here and is named in the warning block; add the entry, re-run, the number appears. This is also where mixed-model strategies become visible: if some agents run `claude-opus-5-5` and others `claude-sonnet-5-5`, both lines show up here with their independent cost shares.

**Total cost.** The actual dollar figure for the scope. Always present. The sum of each record's cost: the CLI-reported figure for a per-model Claude record, the table-priced figure for any other.

**Daily average / Projected monthly.** Only on month-scope reports. `Daily average` is `Total cost / days_with_activity`. `Projected monthly` is `daily_average * 30`. The projection is shown only for the current month: it is a linear extrapolation that assumes today's burn rate continues unchanged for the rest of the month — a quiet weekend or a heavy release week skews it. A finished month, and day-scope and RC-scope reports, show actual cost only and skip extrapolation.

**Subscription comparison.** For each subscription option in `token_pricing.json` under the `subscriptions` key, the report shows the dollar surplus or shortfall against the projected cost for the current month, and against the actual total for every other scope (a finished month, a day, an RC, a range). A "shortfall" means the credit would not cover the projected spend; you would pay the gap as API overage. A "surplus" means the credit covers the projected spend with margin. The `Cheapest if mixed` line at the end models a subscription plus API overflow strategy. Read this block as decision input, not a recommendation — the numbers are arithmetic; the choice is yours.

### Cross-checking the math by hand

When you need to verify the report is computing costs correctly — for example, after editing `token_pricing.json`, after a fix to the aggregator, or as a spot-check before quoting numbers in a provider decision — the math is straightforward enough to redo by hand from a single `tokens.json` record without a cost of its own. The recipe is the same one the aggregator uses for such a record; a per-model Claude record carries the CLI's own cost, which the aggregator takes as reported.

**Step 1 — pick a tokens.json record.** Any `projects/<name>/tasks/<task-id>/artifacts/tokens.json` in the flat shape will do. The example below uses a representative record:

```json
{
  "model": "claude-opus-5-5",
  "provider": "claude",
  "agent": "coder",
  "input_tokens": 7,
  "output_tokens": 1200,
  "cache_creation_input_tokens": 11603,
  "cache_read_input_tokens": 44108,
  "invocations": 1,
  "elapsed_seconds": 151,
  "timestamp": "2026-05-16T13:14:32Z"
}
```

**Step 2 — find the model's entry.** The aggregator looks up rates in `token_pricing.json` under the record's `model` exactly as written: first in the record's own provider block, then in every other provider's. Current records carry the full model ID (here `claude-opus-5-5`). An older record carrying a short alias such as `"opus"` is priced from the table's entry of that name.

**Step 3 — read the four rates from token_pricing.json.** Look up `providers.claude.models.<model_id>` and copy out the four `*_per_1m` values. Do not hardcode these from memory — open the live file. For example:

```bash
python3 -m json.tool "$PGAI_AGENT_KANBAN_ROOT_PATH/scripts/lib/token_pricing.json" | grep -A 7 '"claude-opus-5-5"'
```

**Step 4 — apply the per-category formula.** Each category cost is `tokens * rate_per_1m / 1_000_000`:

```
input_cost          = input_tokens                 * input_per_1m          / 1_000_000
cache_create_cost   = cache_creation_input_tokens  * cache_creation_per_1m / 1_000_000
cache_read_cost     = cache_read_input_tokens      * cache_read_per_1m     / 1_000_000
output_cost         = output_tokens                * output_per_1m         / 1_000_000
total_cost          = input_cost + cache_create_cost + cache_read_cost + output_cost
```

For a Codex record, whose `input_tokens` includes its cache reads, `input_cost` uses `input_tokens - cache_read_input_tokens` (never below 0), so each cache read is priced once, at `cache_read_per_1m`.

For the sample record above, plugging in the rates the shipped `token_pricing.json` lists for `claude-opus-5-5` gives:

- `input_cost`: under a hundredth of a cent (`7 × 4.00 / 1M ≈ $0.00003`)
- `cache_create_cost`: the largest line (`11,603 × 5.00 / 1M ≈ $0.058`)
- `cache_read_cost`: under a cent (`44,108 × 0.20 / 1M ≈ $0.0088`)
- `output_cost`: a few cents (`1,200 × 20.00 / 1M = $0.024`)
- `total_cost`: about nine cents (`≈ $0.091`)

If you re-run the calculation with whatever rates are in the live `token_pricing.json` at the time you read this, you will get the precise number that should appear in any roll-up that includes this task.

**Step 5 — compare against the report.** Find the same task in the relevant per-RC roll-up (`projects/<name>/usage/rc/<version>-tokens.json`, look in the `tasks` array for an entry with this task's agent and timestamp) and read the `cost_usd` field. It should match your hand calculation within rounding (the aggregator rounds to six decimal places). If it differs by more than rounding, suspect either a pricing-file mismatch (the rates the aggregator used differ from the rates you read), a model the table does not list (the aggregator used 0, and the report's warning block names the model), or a stale roll-up file that pre-dates a pricing change.

For a coarser check, sum the `cost_usd` of every entry in a single RC's `tasks` array and compare against the RC's `totals.cost_usd`. They should agree. If they do not, the roll-up is internally inconsistent and re-aggregation is the fix: delete the roll-up file, re-run `cost-report.sh --rc <version>`, watch it rebuild from the per-task files.

### Keeping token_pricing.json fresh

Pricing lives in the kanban's own table: `scripts/lib/token_pricing.json` under the kanban root on an installed kanban, `team/scripts/lib/token_pricing.json` in a source checkout. The aggregator prices every record without a cost of its own (the flat shape: a Codex call, or an older Claude CLI's) from that one file, for every project, and never reads it from a project's repository; a per-model Claude record keeps the cost the CLI reported. When the file is missing the aggregator prints one warning ending `Expected at: <path>`, and every cost it would compute from the table is 0. Dollar amounts are never hardcoded in the scripts — the JSON is the source of truth.

The subscription comparison block in `cost-report.sh` reads the same table through the same kanban-side lookup: `scripts/lib/token_pricing.json` under the kanban root, else the copy in the tree the running code ships in (`team/scripts/lib/` in a source checkout). A project's `dev_tree_path` is never read, so every project gets the comparison. When no copy exists the report prints `WARNING: token_pricing.json not found; subscription comparison unavailable. Expected at: <kanban root>/scripts/lib/token_pricing.json`, and the rest of the report is unaffected.

The file has three top-level keys: `providers` (per-provider, per-model rates expressed as `*_per_1m`), `subscriptions` (subscription credit values used by the comparison block), and `updated` (an ISO date string). Bump the `updated` field whenever you change any rate or subscription value — it is the audit trail for "when did this pricing snapshot last reflect public list prices."

Update the file whenever:

- A provider publishes new list prices for an existing model.
- A new model is added that the kanban will use (otherwise its table-priced records count at $0, the aggregator prints a stderr warning on first encounter, and the report's warning block names the model).
- A subscription tier price or programmatic-credit value changes.

The file is plain JSON. Edit the installed copy, validate it parses (`python3 -m json.tool "$PGAI_AGENT_KANBAN_ROOT_PATH/scripts/lib/token_pricing.json"`), and the next report uses the new rates. A new model's price reaches saved reports on the next run: a saved roll-up that counted the model at $0.00 while a task folder still holds its tokens is rebuilt once. A changed rate for a model the table already listed applies to roll-ups built after the change; a saved roll-up keeps the rates it was built at until it is rebuilt for another reason. An install or upgrade replaces that copy with the repository's `team/scripts/lib/token_pricing.json`, so make the same change there and commit it with the `updated` field bumped.

### Linking cost data to provider decisions

The metrics layer exists because real numbers beat guesses for provider decisions. The operator's current option set spans Anthropic Pro/Max programmatic credit, Anthropic API direct (pay-as-you-go), Codex via ChatGPT Plus or Pro, and mixed strategies (subscription for the bulk of usage, API overflow above the credit cap). One provider, `[providers] active`, runs every agent; there is no per-agent provider selection.

`cost-report.sh` does not prescribe an answer. It produces the data each option needs to be evaluated against — projected monthly burn, per-agent cost share, and the explicit subscription-versus-API comparison block. Reading those numbers and choosing an arrangement is the operator's call.


## RC Abandonment: `scripts/cm/cancel-rc.sh`

When a Release Candidate needs to be abandoned before it ships — for example, when TESTER finds catastrophic gaps that warrant starting fresh, when the operator decides scope has changed significantly, or when an RC was opened for the wrong version — use `scripts/cm/cancel-rc.sh` to cleanly abandon it.

### When to use cancel-rc.sh

Use `scripts/cm/cancel-rc.sh` in these situations:

- **TESTER finds catastrophic gaps** that cannot be patched without a full re-decomposition — the RC quality is too low to iterate on.
- **Operator decides scope change is needed** — the work decomposed under this RC is no longer the right work to do; fresh requirements are needed.
- **Wrong RC version opened** — `scripts/cm/open-rc.sh` was run with the wrong version number and the error must be undone before starting over.
- **RC branch became inconsistent** — partial failures or manual edits left the project's `release-state.md` or the branch in a state that cannot be recovered automatically.

Do NOT use `scripts/cm/cancel-rc.sh` for minor gaps. TESTER files bugs for gaps small enough to fix without abandoning the current RC; discovery bundles them into the next patch release.

### Usage

```bash
# Interactive (prompts for confirmation):
"$PGAI_AGENT_KANBAN_ROOT_PATH/scripts/cm/cancel-rc.sh" --project <name> --key v0.15.4

# Non-interactive (--yes skips confirmation prompt):
"$PGAI_AGENT_KANBAN_ROOT_PATH/scripts/cm/cancel-rc.sh" --project <name> --key v0.15.4 --yes
```

### What cancel-rc.sh does

1. Validates the version format (`vX.Y.Z`).
2. Checks that the current branch is `${branch_prefix}main` or `rc/<version>`.
3. Reads the project's `release-state.md` and verifies `Active RC` matches the requested version.
4. Lists any pending kanban tasks that reference this RC version (for awareness).
5. Prompts for confirmation (unless `--yes` is passed); the question names the files of an uncommitted squash and a reset of main when step 6 will take them off.
6. Takes an unfinished release of the version off local `${branch_prefix}main`, then switches to it, before any branch is deleted. First, before any checkout (a checkout deletes git's squash message), the uncommitted squash a `cm/release.sh` killed before its squash commit left staged in the worktree that has main: it is found only when git's `SQUASH_MSG` there names the tip commit of the RC branch. Each staged file the RC changed goes back (`git restore --source=HEAD --staged --worktree`) when it is exactly the RC branch's file, named in one `Took the uncommitted squash of rc/<version> off main` line; one changed since the squash stays, named in one WARNING, and every other uncommitted change, staged or not, stays as it is. Then the dev tree switches to `${branch_prefix}main` (when it is on the RC branch or `Active RC` will be reset): a switch git refuses (another worktree has main, an uncommitted change it would overwrite) stops the cancel with git's message and exit status, both branches, main and `release-state.md` as they were and the uncommitted change kept. Then the commits a killed `cm/release.sh` wrote there (its six commit subjects, on main's first-parent line and not on the RC branch) go with `git reset --keep`, before any branch is deleted, and one line names the old and the new commit. Main is left alone when the version's tag holds those commits, and left alone with one WARNING naming the `Release <version>` commit when another commit sits on top of or between them, the remote's main has them, one of them changes a file that no commit of the RC branch touched and a release does not write (a path counts as the RC's own when any of its commits touched it, also one the RC has taken back since), or `git reset --keep` refuses over an uncommitted change in a file the release changed. Uncommitted changes are kept either way.
7. Removes every linked worktree still checked out on `rc/<version>` (`git worktree remove --force`, never the main worktree) before it deletes any branch, one line per worktree. One it cannot remove stops the cancel with `cancel_rc.worktree_remove_failed`, naming the path, before anything is deleted.
8. Deletes `rc/<version>` from the project's git remote (`[project] git_remote_name`, `origin` when absent or blank) only when all three hold: the project resolves and its `push_to_remote` is `true`, blank or absent, `PGAI_AGENT_ROLE` is `cm` or unset, and the branch is present on the remote. Otherwise it prints a line saying why the delete was skipped. A remote that is asked and does not answer whether it has the branch (`git ls-remote` exits with anything but 0 or 2) is never taken for one without it: the cancel stops before it changes anything, prints an `ERROR:` line saying the remote did not answer and exits 1 (`cancel_rc.remote_unanswered`); run it again once the remote answers. The `cancel-rc.sh --help` FOOTPRINT block and `docs/cm-release-reference.md`, "Local-only mode in full", carry the detail.
9. Deletes `rc/<version>` locally (if it exists).
10. Clears `Active RC`, `RC Opened At`, and `RC Opened By Task` in the project's `release-state.md` back to `none`.
11. Retires every `HUMAN-APPROVE` gate of the version: each gate README gains a `## Retired` section and its State is left as it is, so no later cut of the version counts it (`docs/cm-release-reference.md`, "The approval gate's dashboard surfaces").
12. Prints a summary and lists tasks to manually mark as `WONT-DO`.

### What cancel-rc.sh does NOT do

- Does NOT push `main` to the remote. It does check out the local `${branch_prefix}main` and, under `push_to_remote = true`, brings the project's git remote's main into it: a fast-forward, or a `Merge <remote>/<main> into <main>` commit when local main holds commits of its own (a conflict, aborted, or a rewritten remote main stops the cancel with main unmoved); it moves local main back, and puts staged files back to main's commit, only to take off an unfinished release of the version (step 6).
- Does NOT delete any git tags.
- Does NOT automatically mark kanban tasks as `WONT-DO` — you must do that manually after running the script.
- Does NOT create a new RC. The chain opens the next RC itself when PM decomposes the next requirement; to start one, drop the requirement in with `"$PGAI_AGENT_KANBAN_ROOT_PATH/scripts/intake.sh" --project <name> vX.Y.Z-<name>.md`.

### Idempotency

`scripts/cm/cancel-rc.sh` is safe to re-run if it fails midway. Each step checks current state before acting:

- If `rc/<version>` is already gone from the project's git remote (`[project] git_remote_name`, `origin` when absent or blank), the remote-delete step is skipped.
- If `rc/<version>` is already gone locally, the local-delete step is skipped.
- If `Active RC` is already `none`, the `release-state.md` reset is skipped.
- If the version already shipped, its per-RC record (`release-state/<version>.json`, reading `shipped`) is left byte for byte as it is, and the run says that the version was shipped.
- If all steps are already complete, the script reports "idempotent run" and exits 0.

### After running cancel-rc.sh

1. Retire each pending kanban task of the cancelled RC (the reminder `cancel-rc.sh` prints lists them) with `"$PGAI_AGENT_KANBAN_ROOT_PATH/scripts/wontdo.sh" --project <name> --key <task-id>`. It sets `WONT-DO`, clears `## Blockers` and `## Needs Human`, closes the task's open block on the ledger and sets the queue marker.
   When the version is planned again, the finished tickets of the canceled attempt do not count: a release counts only the tickets of its newest attempt at the version, so a bug or document whose only finished ticket belongs to the canceled attempt is carried, not closed, and is in neither the changelog, the release notes nor a `## Fixed In`.
2. `cancel-rc.sh` leaves the requirements document `running`, and a requirement left `running` is not planned again until `"$PGAI_AGENT_KANBAN_ROOT_PATH/scripts/reset.sh" --project <name> --key <file name without .md>` returns it to `open`. Run it to have the work planned again; otherwise close the document with `"$PGAI_AGENT_KANBAN_ROOT_PATH/scripts/close.sh" --project <name> --key <file name without .md> --state wont-do`, the command `cancel-rc.sh` prints.
3. To start the next release, drop its requirement in with `"$PGAI_AGENT_KANBAN_ROOT_PATH/scripts/intake.sh" --project <name> vX.Y.Z-<name>.md`; discovery queues PM and the chain opens the RC.

### Example: abandoning v0.15.4 and starting v0.15.5

```bash
# Abandon the current RC
"$PGAI_AGENT_KANBAN_ROOT_PATH/scripts/cm/cancel-rc.sh" --project <name> --key v0.15.4 --yes

# Verify the cleanup
# <remote> is the project's [project] git_remote_name, origin when absent or blank
git ls-remote <remote> rc/v0.15.4   # should return nothing
grep -A1 "Active RC" "$KANBAN_ROOT/projects/<project-name>/release-state.md"  # should show "none"

# Start v0.15.5: drop in its requirement; discovery queues PM and the chain opens the RC
"$PGAI_AGENT_KANBAN_ROOT_PATH/scripts/intake.sh" --project <name> v0.15.5-<name>.md
```

## Cancelling an in-flight RC

This section is the operator playbook for unwinding an in-flight release candidate end-to-end with `unwind-rc.sh` and verifying the result with `verify-rc-state.sh`. Both are installed under the kanban root's `scripts/` directory, and every script path in this playbook is relative to the kanban root (`$PGAI_AGENT_KANBAN_ROOT_PATH`). Use it when a TESTER-blocked RC needs to be re-rolled rather than waived, when an RC was opened against the wrong version, or when the chain's state stores have drifted far enough that the next iteration cannot pick up cleanly.

The broader script suite is the successor to `scripts/cm/cancel-rc.sh`. The older script (covered in the section above) deletes branches, resets `release-state.md` and retires the RC's approval gates only; it leaves every other task folder, queue caches, requirements files, and bundled PRIORITY/BUG markers untouched. `unwind-rc.sh` walks all of those state stores in one pass and creates a recoverable backup before it does anything destructive. Reach for the new script when an RC has accumulated real material — task folders, queue activity, a requirements bundle. Reach for the older `scripts/cm/cancel-rc.sh` only when nothing has happened beyond `scripts/cm/open-rc.sh` and you want a minimal undo.

### When to cancel versus when to waive

Cancellation and waiver are the two ways out of a stuck RC. They are not interchangeable.

**Cancel** when restarting the RC is cheaper than fixing what's wrong in place:

- TESTER reports catastrophic gaps that span multiple decomposed tickets. The decomposition itself is wrong, not a single ticket.
- The operator has decided the scope is wrong and wants to re-author the requirements document before the chain produces anything more on this branch.
- `scripts/cm/open-rc.sh` was run with the wrong version number and the rest of the chain has not progressed past trivial work.
- The RC's state stores are inconsistent enough that `verify-rc-state.sh` reports multiple errors and the cheapest path forward is a clean re-roll.

**Waive** (per CM's `SHIP-WITH-CONCERNS` / `SHIP-WITH-SERIOUS-CONCERNS` ship policy) when the RC is materially complete and the residual gaps are small enough to fix in the next patch release:

- TESTER's findings are small, isolated, and addressable as PRIORITY items in the next RC.
- The release tag would still represent forward motion for downstream consumers.
- The fix effort to address concerns is `small` or `medium`, not `large`.

The waiver path stays inside the autonomous chain — CM applies it, ships the release, and TESTER's findings become priority requirements for the next RC. The cancel path requires the operator to halt, run scripts, drop a fresh requirements doc, and unhalt. Prefer waiver when the chain is producing usable output. Prefer cancel when the chain is producing the wrong output.

### Pre-flight checklist

`unwind-rc.sh` enforces these checks itself and refuses to run when any fails. Knowing them up front shortens the iteration when something is off.

1. **The system is halted.** Either the global `HALT` flag (`$PGAI_AGENT_KANBAN_ROOT_PATH/HALT`) or the per-project `HALT` flag (`$PGAI_AGENT_KANBAN_ROOT_PATH/projects/<name>/HALT`) must exist before `unwind-rc.sh` will modify anything. This prevents the wake scripts from scheduling new work mid-cancellation. `--force` does not bypass this check.

2. **The version argument is the right version.** `unwind-rc.sh --project <name> --key <version>` confirms that `Active RC` in the project's `release-state.md` matches `<version>` before proceeding. The check exists because cancelling the wrong RC is hard to recover from and easy to do by typo. `--force` bypasses only this single check — useful for partial-cancellation recovery where `release-state.md` has already been reset but other stores remain. `--confirm` is not a substitute: it answers the confirmation prompt for a caller with no terminal, and bypasses no pre-flight check — this one included.

3. **The version has not already shipped.** The script refuses to operate on any version that exists as a git tag in the dev tree. Shipped releases are immutable; if a tagged release is broken, the response is a new patch version, never a cancellation of the tag. `--force` does not bypass this check.

4. **The project exists and the dev tree is reachable.** `unwind-rc.sh` resolves the project name through `pp_require_project_context` and reads `dev_tree_path` from the project config. If either fails, the script exits before touching state.

To halt the entire kanban before cancelling:

```bash
"$PGAI_AGENT_KANBAN_ROOT_PATH/scripts/halt-global.sh"
```

To halt only one project:

```bash
"$PGAI_AGENT_KANBAN_ROOT_PATH/scripts/halt.sh" --project <name>
```

### Running unwind-rc.sh

The script lives at `scripts/unwind-rc.sh` under the kanban root. Its full signature is:

```
unwind-rc.sh --project <name> --key <vX.Y.Z> [--dry-run] [--confirm] [--force]
```

Start with `--dry-run`. It runs every pre-flight check, builds the full inventory of what would be modified, prints the plan, and exits 0 without changing anything. Reading the plan is the cheapest way to confirm the script will touch exactly what you expect.

```bash
"$PGAI_AGENT_KANBAN_ROOT_PATH/scripts/unwind-rc.sh" --project pgai-agent-kanban --key v0.26.3 --dry-run
```

The plan lists, in the order the script will execute them: backup destination, any linked worktree checked out on the RC branch, RC branch state (local and remote), task folders that will flip to `WONT-DO`, queue entries that will flip to `[x]`, the requirements file that will be renamed, PRIORITY and BUG backlog entries that will flip back to `[ ]`, the `release-state.md` reset, and any discovery-state cache files that will be removed.

When the plan matches your intent, run the script for real:

```bash
"$PGAI_AGENT_KANBAN_ROOT_PATH/scripts/unwind-rc.sh" --project pgai-agent-kanban --key v0.26.3
```

The interactive run prints the same plan, then prompts with `Proceed with cancellation of rc/<version>? Type 'yes' to continue:`. Type `yes` exactly — any other input aborts without modifying state. For scripted invocation, `--confirm` answers the prompt and leaves every pre-flight check in place. `--force` also skips the prompt, but it skips the Active-RC-mismatch check too, so reserve it for the recovery case above.

What the script touches, in execution order:

- **Backup.** Before any destructive step, the script copies `tasks/queues/`, `requirements/`, `priority/`, `release-state.md`, and every task folder of the cancelled version — one whose README `## Release Version` is that version, whatever else the README mentions — to `$(pgai_temp_dir)/unwind-rc-<version>-backup-<TIMESTAMP>/`. Restore is one `cp -a` away; the closing summary prints the command, which copies the backup into `projects/<name>/`.
- **Git unwind.** Takes the uncommitted squash of `rc/<version>` a killed `cm/release.sh` left staged on main off it before any checkout, as `cancel-rc.sh` does ("What cancel-rc.sh does", step 6), checks out `${branch_prefix}main` in the dev tree, removes every linked worktree still checked out on `rc/<version>` (`git worktree remove --force`, never the main worktree or a worktree on another branch; one line per worktree) — uncommitted files in such a worktree are discarded and are not in the backup, and a worktree git will not remove (a locked one) stops the unwind with `unwind_rc.worktree_remove_failed`, exit 2, before any branch is deleted — then deletes the local `rc/<version>` branch (with `-D`, force-delete), deletes `rc/<version>` on the project's git remote (`[project] git_remote_name`, `origin` when absent or blank) under the same three conditions as `cancel-rc.sh` — a resolved project whose `push_to_remote` is `true`, blank or absent, `PGAI_AGENT_ROLE` `cm` or unset, the branch present on the remote — printing a skip line otherwise (a dev tree with no remote of that name counts as one without the branch; a remote that does not answer stops the unwind, below), and force-deletes, locally only, the feature branch of each task in the cancelled RC: `${branch_prefix}feature/<task id>`, plus the legacy unprefixed `feature/<task id>` of a `CLAUDE-` task.
- **Task folders.** For every task folder whose README `## Release Version` is the cancelled version, flips `## State` to `WONT-DO` and appends a `## Cancellation Note (TIMESTAMP)` block. Folders already carrying a Cancellation Note are skipped — the step is idempotent on re-run.
- **Queue caches.** Walks every `*_backlog.md` and flips `[ ]`, `[W]`, `[A]`, and `[B]` markers to `[x]` for any line referencing a cancelled task ID. Existing `[x]` markers are left alone.
- **Requirements file.** Renames the requirements document that produced the cancelled RC from `<version>-<slug>.md` to `<version>-<slug>.SUPERSEDED-on-cancel-<TIMESTAMP>.md` and sets its `## Status` to `wont-do`. A superseded bundle is closed: it never holds discovery's bundling slot and never counts as queued requirements work, so discovery goes on minting new bundles. Every other line is preserved verbatim so the bundled PRIORITY/BUG list can still be read. A file already superseded by an earlier run is closed the same way; a file with no `## Status` is left alone with a warning.
- **Priority backlog.** Reads the `## Bundled Items` section of the superseded requirements file, finds each `PRIORITY-NNNN` entry, flips its `[x]` marker back to `[ ]` in `priority_backlog.md`, and resets each priority file's `## Status` to `open` so discovery re-bundles it on the next iteration.
- **Bug backlog.** Same logic as priority — `BUG-NNNN` entries flip back to `[ ]` and each bug file's `## Status` resets to `open`.
- **release-state.md.** Resets `Active RC`, `RC Opened At`, and `RC Opened By Task` to `none`. Historical fields are preserved verbatim.
- **Discovery state cache.** Removes any files under `projects/<name>/.discovery-state/` whose names contain the cancelled version string.

Exit codes are deliberate:

- `0` — every step completed (or `--dry-run` succeeded). State is fully unwound.
- `1` — a pre-flight check failed (no HALT, wrong version, shipped tag, missing project), the remote did not answer whether it has the RC branch (`unwind_rc.remote_unanswered`, also under `--dry-run`, which then cannot show the plan), or the operator declined the confirmation prompt. No state was modified; run it again once the remote answers.
- `2` — partial completion. The backup directory was created but a later step failed (a remote that stops answering by step c stops it there with the RC branch kept locally and on the remote). Inspect the script output for the failure point, fix the underlying issue, and either re-run (most steps are idempotent) or restore from backup (see "Restoring from backup" below).

### Verifying clean state with verify-rc-state.sh

After `unwind-rc.sh` exits 0, run `scripts/verify-rc-state.sh` to confirm the project's state stores are consistent with each other.

```bash
"$PGAI_AGENT_KANBAN_ROOT_PATH/scripts/verify-rc-state.sh" pgai-agent-kanban
```

The checker is read-only. It walks every state store and reports `OK`, `WARN`, or `ERROR` findings, then prints a summary line like `verify-rc-state: 0 errors, 1 warning, 24 ok`. By default only warnings and errors are printed; add `--verbose` to print every check.

The checks span six categories:

- **release-state.md consistency** — `Active RC` is `none` after cancellation; if non-`none`, the named `rc/<version>` branch must exist locally.
- **Queue ↔ folder consistency** — every non-`[x]` task ID in a backlog has a matching task folder, and every task folder has a matching queue entry.
- **Marker ↔ state consistency** — `[ ]` lines correspond to `BACKLOG`, `[W]` to `WAITING`, `[A]` to `WORKING`, `[B]` to `BLOCKED`, and `[x]` to `DONE` or `WONT-DO`.
- **Prerequisites resolution** — every task ID listed in any task README's `## Prerequisites` section resolves to a real task folder.
- **release-state.md ↔ git branch consistency** — when `Active RC` is `none`, no `rc/*` branches should exist locally (this is a warning, not an error — it may flag operator-staged work).
- **Bundle invariants** — every PRIORITY/BUG file referenced in a requirements bundle exists, live or archived: the project's live `bugs/` or `priority/` folder is looked in first, then its archive (`<kanban root>/archive/<project>/bugs` or `.../priority`), and only a file found in neither is reported as an error; and every PRIORITY/BUG marked `[x]` in its backlog corresponds to a bundled requirements file.

**Both branch topologies are covered.** The branch-consistency check builds the
RC branch name through the framework's one branch-name resolver, so a project
carrying a `[project] branch_prefix` in its `project.cfg` is checked against
`<prefix>rc/vX.Y.Z` and a project without one is checked against `rc/vX.Y.Z`.
Neither topology is the special case: a prefixed project with a consistent RC
passes exactly as a bare one does. The `Active RC` value that name is built
from is read through the shared release-state reader as well, so this check and
the release-state loader cannot drift apart on what the field says.

Exit codes:

- `0` — no errors. Warnings, if any, are informational.
- `1` — one or more errors. The state stores are inconsistent and the next iteration may produce wrong work.
- `2` — pre-flight failure (bad arguments, project not found).

After a clean cancellation, `verify-rc-state.sh` should exit 0. If it reports errors, either re-run the failed `unwind-rc.sh` step (most steps are idempotent) or restore from backup and investigate before proceeding.

### Dropping the fresh requirements document for the re-roll

With state verified clean, the next step is to drop a new requirements document that PM will pick up on the next wake firing. The mechanics are the same as any operator-authored brief — the directory layout and the picking rule are documented in the `Filing a Document Brief` section above (for document workflows) and the `Workflow Types` and `Priority Queue Mechanics` sections (for release and feature workflows).

The short version for a release re-roll:

- Place the new file at `$KANBAN_ROOT/projects/<name>/requirements/<vX.Y.Z>-<slug>.md`, directly in `requirements/`: discovery reads no subfolder of it. Priority intake is `projects/<name>/priority/`.
- The filename's version must be greater than `pp_last_released_version` for the project, or it will be skipped as stale.
- Use the next free version, not the cancelled RC's: the renamed `.SUPERSEDED-on-cancel-<TIMESTAMP>.md` file still holds that version, and `scripts/intake.sh` refuses a version any file in `requirements/` or its archive holds (`intake.requirements_version_taken`) and names the next free one.
- The discovery pipeline picks the new file up at Step 3 on the next iteration and queues PM to materialize it.

Bundled PRIORITY and BUG items from the cancelled RC are back in their original `[ ]` state and their `## Status` headers are back to `open`. Discovery will re-bundle them into the next requirements document automatically — the operator does not have to list them by hand in the new brief unless the intent is to exclude some of them deliberately.

Once the new requirements file is in place, remove the HALT flag to resume the chain:

```bash
"$PGAI_AGENT_KANBAN_ROOT_PATH/scripts/unhalt-global.sh"
# or, for a per-project halt:
"$PGAI_AGENT_KANBAN_ROOT_PATH/scripts/unhalt.sh" --project <name>
```

The next wake firing picks up the new requirements document and the chain proceeds against the re-rolled RC.

### Common pitfalls

**Forgot to halt.** `unwind-rc.sh` refuses to run without a HALT flag in place. The check exists because the wake scripts will otherwise dispatch new work into a project whose state is being torn down underneath them, and the chain ends up in a much worse position than either a clean cancel or a clean continuation. The error message names both halt commands, `halt-global.sh` and `halt.sh --project <name>`, and the matching unhalt commands. Pick the scope you want, run it, re-run the unwind.

**Wrong version argument.** The Active-RC-mismatch check refuses by default when `<version>` is not the value in `release-state.md`. The check exists because cancelling the wrong RC is almost always a typo. Re-read the script's error message — it prints both the requested version and the value found in `release-state.md`. Correct the argument and try again. Use `--force` only when you have genuinely intended to bypass this check (for example, when an earlier partial cancellation left `release-state.md` already at `none` but you need to clean up other stores referencing the old version).

**Partial completion (exit code 2).** When `unwind-rc.sh` exits 2, the backup at `$(pgai_temp_dir)/unwind-rc-<version>-backup-<TIMESTAMP>/` was created but a later step failed. Read the script's stderr to identify which step failed. Most steps are individually idempotent and can be re-run by re-invoking `unwind-rc.sh` (it will re-do the inventory and skip steps that have already completed). If the failure is structural — a permission error, a git operation that needs operator attention, an unexpected file format — restoring from backup is often faster than debugging in place.

**Restoring from backup.** The backup directory holds a snapshot of `tasks/queues/`, `requirements/`, `priority/`, `release-state.md`, and the matching task folders as they existed just before the destructive steps began. To restore byte-identical pre-cancellation state, copy the backup contents back into the project root:

```bash
cp -a $(pgai_temp_dir)/unwind-rc-<version>-backup-<TIMESTAMP>/. "$PGAI_AGENT_KANBAN_ROOT_PATH/projects/<name>/"
```

The git unwind step (deleting the local and remote RC branch) is not covered by the backup — restoring branches requires either re-creating them from a reflog entry or re-running `scripts/cm/open-rc.sh` to cut a fresh branch. If branch state matters and a restore is likely, capture the branch SHAs before running `unwind-rc.sh` for real.

**Re-running after a partial run.** Every action step in `unwind-rc.sh` is written to be idempotent. Task folders that already carry a `## Cancellation Note` block are skipped. Queue entries already at `[x]` are left alone. The requirements file is only renamed if a non-superseded original exists. `release-state.md` fields already at `none` are not rewritten. The orphan-branch detection only flags branches whose task IDs are in the cancelled RC's task set. Re-running on a partially-cancelled RC converges to the same end state as a clean run.

**Cancelled the wrong RC.** If you discover after the fact that the wrong RC was cancelled, restore from backup, re-cut the RC branch with `scripts/cm/open-rc.sh`, and re-bundle the requirements file by renaming it back from `*.SUPERSEDED-on-cancel-*.md` to `<version>-<slug>.md`. Renaming alone is not enough: the unwind set the file's `## Status` to `wont-do`, which discovery reads as closed and skips. Set it back to `open`, the value discovery reads as a bundle not yet queued for PM, so the next iteration picks it up. The bundled PRIORITY/BUG items need the same care: the unwind reset each one's `## Status` to `open`, and discovery reads that header, never the `[ ]`/`[x]` backlog marker, so set each item's `## Status` back to `running` by hand. Otherwise discovery offers them again as unbundled work. This is recoverable but tedious; the `--dry-run` pass exists to prevent it.

**Forgot to verify before unhalting.** Without `verify-rc-state.sh` between cancellation and unhalt, an inconsistency missed by `unwind-rc.sh` propagates into the next iteration as wrong work. The chain may produce tasks against stale state, fail in unexpected places, or — worse — produce work that materially conflicts with the next RC's intent. The verify step takes seconds. Run it every time.

## RC open and release recovery

The historical "uncommitted release-state.md" failure class no longer exists. `release-state.md` lives at `$KANBAN_ROOT/projects/<project-name>/release-state.md` (the install location, not the dev-tree's `team/`). It is not version-controlled. There is no git-commit step for `team/scripts/cm/open-rc.sh` to fail mid-way through, and `team/scripts/cm/release.sh` does not guard against uncommitted changes to it.

If CM scripts fail mid-run today, the symptom surface is one of:

- **`Active RC` is set but the RC branch does not exist on origin.** `team/scripts/cm/open-rc.sh` exited between writing the file and creating the branch. Re-run `team/scripts/cm/open-rc.sh <version> <task-id>` with the same task id — it resumes the open, keeping what the interrupted run made and completing the branch creation (`docs/cm-release-reference.md`, "Re-entry, the close marker and the exit codes in full").
- **The RC branch exists on origin but `Active RC` is `none`.** A failed open's rollback restored the file but could not delete the pushed branch (its `WARNING: could not delete` line names it). Re-running `team/scripts/cm/open-rc.sh <version>` does not resume this: with `Active RC` at `none` the open is not resumable, and the remote branch-exists check refuses it (`cm-open-rc.branch-exists-remote`). Delete that branch from origin, or open a different version.
- **Neither side completed.** Re-run `team/scripts/cm/open-rc.sh <version>` from a clean state.

If a recovery situation falls outside these patterns, run `team/scripts/cm/cancel-rc.sh --project <name> --key <version>` to clear in-flight state and reopen.

## CM by script: `[release] scripted_cm`

When the key is on, the wake runs a CM open-rc or release task's script itself, with no model. It dispatches the CM agent only to diagnose a run whose exit it does not record. When the key is off, which is the default, every CM task goes to the agent. The mechanism is in `docs/cm-release-reference.md`, "The scripted CM path in full": which tasks are scripted, the commands the wake runs, the log, what each exit code leaves, and the diagnosis dispatch.

### The key

| Key | Default | Accepted | Effect |
|---|---|---|---|
| `scripted_cm` | `false` | `true` or `false`, exactly | `true` runs CM open-rc and release tasks by script. `false` dispatches every CM task to the agent. |

The key is kanban-wide only. It is read from the `[release]` section of `kanban.cfg` and never from a project's `project.cfg`, so a line there has no effect and the key switches every project at once. An absent or empty value reads as `false`. Any other value (`True`, `on`, `yes`) is refused once per wake batch, on stderr and in the batch log, with the error `wake_cm_scripted.scripted_cm.not_a_boolean` naming the value and the file and a `sed` line that sets it to `false`; it reads as `false`, so every CM task goes to the agent and the wake goes on. `kanban.cfg_example` ships the key commented out.

### Switching it on

1. Upgrade.
2. Let one release run with the key off, so the upgraded install ships one release through the agent first.
3. Set `scripted_cm = true` under `[release]` in `kanban.cfg`. The next wake batch reads it.

Setting it back to `false` returns every CM task to the agent from the next batch.

### What a scripted task records

- **`## Summary`** opens `Agent: CM (scripted by the wake), Model: none`. It then names the command and its exit code, the RC branch or tag, and the log. On a push lane it also names the freshness check's result, any `[cm-release push-result]` lines and any `## Push Lag Event` for the version.
- **`## Model`** reads `none (scripted)`. Finalize does not compare it with `tokens.json`. After a diagnosis dispatch it names the agent's model.
- **`## Artifacts`** lists `logs/open-rc.log` or `logs/release.log`, any earlier rotated logs, `logs/progress.log`, and, on a HALT, the project `HALT` file.
- **`artifacts/tokens.json`** has `provider` `script`, `agent` `cm`, `invocations` 1, `total_cost_usd` 0.0 and an empty `model_usage`. It holds one `dispatches` entry with `provider` `script`, `session_id` `null` and `cost_source` `none` ("Per-task `tokens.json` schema"). `scripts/dashboard/costs.sh`, the per-model cost breakdown (a command, not a dashboard pane: run it from window 1's shell or any terminal at the kanban root), shows the run as provider `script` at no cost, and the token roll-ups count it under CM. A diagnosis dispatch adds a second entry, sets the real `provider` and raises `invocations` to 2.

State, Needs Human, Blockers and the Block Record follow the exit code. A release HALT is `BLOCKED` for the operator and is never retried as a transient error. A release task whose `## Release Version` is not the open release ships nothing and changes no branch, tag or state file; it closes itself, `DONE` when its version is already released and `WONT-DO` when it is not, with a Summary naming both versions.

### HALT-AFTER falls back to the agent

While the project has a `HALT-AFTER` file, the wake marks no task as scripted (one at the kanban root is ignored). Open-rc and release go to the CM agent exactly as they do with the key off, and the batch log names the `HALT-AFTER` for each task it leaves unmarked. Once no `HALT-AFTER` is pending, they run by script again. A `HALT` stops the batch before any dispatch, as it always does.

### What is dropped with the key on

Two steps of the agent's release operation do not run on the scripted path:

- **Notes augmentation.** The release notes stay as `release.sh` wrote and stamped them.
- **The origin fetch check and its re-push.** No agent fetches after the push to confirm origin, and none re-runs `finalize-release.sh` on divergence. The Summary's `[cm-release push-result]` lines and any `## Push Lag Event` take its place. `scripts/cm/push-watchdog.sh` pushes once origin accepts and it is run; the scheduled push-lag check pushes on its own only under `push_to_remote = true`.

`team/roles/CM.md` still describes the agent-run operations. They apply whenever the agent runs a task: with the key off, while a `HALT-AFTER` is pending, and for cancel-rc, open-doc and finalize.

## Release Lifecycle Hooks

`team/scripts/cm/release.sh` and the operator-manual `ship-rc.sh` script both call up to three lifecycle hooks during a release: **pre-squash** (before the RC branch is squashed to main), **pre-tag** (after squash to main, before `git tag`), and **post-tag** (after the tag exists, before the push to origin). Hooks are optional by default; configure them per project when there is release work that must run at one of those seams (version bump, consistency check, notification, asset upload).

Both scripts resolve, print, and enforce hooks through the same shared library (`team/scripts/lib/cm_release_hooks.sh`) — behavior is identical between the autonomous CM path and the manual operator path.

Which of a project's files belong in its repository's `.pgai/` folder and which in its project folder is stated once, in "What lives where: the repository's `.pgai/` folder and the project folder" below.

### Three-tier resolution precedence

For each phase, the release script searches three locations and uses the first one that yields a path. The tiers, highest precedence first:

| Tier | Source label | Location | Purpose |
|---|---|---|---|
| (a) | `cfg` | `project.cfg [hooks] cm_release_<phase>_hook` | Explicit deployment config. Absolute path, or relative to `dev_tree_path`. |
| (b) | `kanban-side` | `$KANBAN_ROOT/projects/<name>/hooks/cm-release-<phase>.sh` | Kanban-side deployment override. Not versioned with the managed repo. |
| (c) | `in-repo` | `<dev_tree_path>/.pgai/hooks/cm-release-<phase>.sh` | Portable hook that travels with the managed repository. Versioned and reviewed alongside application code. Searched only when `project.cfg [hooks] allow_in_repo_hooks = true`; otherwise a hook found there is not run and the resolution line says it was found and not allowed. The key accepts `true` or `false` exactly; any other value is refused with `project_paths.hook_flag.not_a_boolean`, naming the key, the value and the `project.cfg` path, and reads as `false`. |

The design mirrors the ports-are-topology philosophy: deployment overrides app default. Tier (c) is the project's own default — versioned, reviewed, and immune to project recreation. Tier (b) exists so an operator can wire a temporary override without editing the repo. Tier (a) exists so a hook can live at any explicit path (e.g., a shared script directory).

An in-repo hook (tier c) and a cfg hook with a relative path (tier a) are read from the RC branch's git tree, not the dev tree's checkout. A hook there that cannot run is an **error**, not a silent skip: the release halts with a message naming the path and a runnable fix, which depends on what is committed at the hook path:

- **A regular file with git mode 100644.** The fix is `git update-index --chmod=+x <hook path>` and a commit on the RC branch.
- **A symlink** (git mode 120000). The release follows it on the RC branch, up to 8 links, to a committed regular file, and runs that target's content. When the target is 100644, the fix is `git update-index --chmod=+x <target>` — the target, not the link.
- **A symlink that cannot be followed** to a committed regular file (the target is missing on the branch, outside the repository, a directory or a submodule, or the chain is too long), **or a directory or submodule** at the hook path. The fix is `git rm -r --quiet -- <hook path>` and a commit. After the removal that tier resolves nothing, so the next tier is searched, or the line reads `none configured`. To keep a hook for the phase, commit an executable regular file at the path instead.

Kanban-side hooks and cfg hooks with an absolute path are read from disk. One that exists but is not executable emits a warning and is skipped.

### The always-printed hook line

Every release run prints one resolution line per phase, before the phase runs; `cm/release.sh` resolves the post-tag hook before it cuts the tag, so a required post-tag hook that cannot resolve stops the release while no tag exists. Absence is never silent — it is a stated fact in every release log. The forms:

```
<phase> hook: <resolved absolute path> (source: cfg|kanban-side|in-repo)
<phase> hook: also found, not used: <path> (source: kanban-side|in-repo)
<phase> hook: none configured
```

`<phase>` is literally one of `pre-squash`, `pre-tag`, `post-tag`. The `(source: …)` suffix names the winning tier; for an in-repo hook it also names the hook's repository path and git blob id. When the hook resolved at tier (a) or (b), one `also found, not used` line follows the resolution line for each copy of the same hook name at a lower tier, kanban-side first, then in-repo; a hidden in-repo copy is named by its repository path and the ref the release reads it from (`<repo path> on <ref>`). A hidden copy is only named: never run, made executable or refused. When tier (c) holds a hook that `allow_in_repo_hooks` does not allow, the resolution line ends with a note saying it was found and not allowed, and that copy gets no `also found, not used` line. When nothing resolves at any tier and the phase is not required, the release proceeds and the line reads `none configured`.

A project with no hidden copies prints three lines per release, one per phase, whatever its configuration; each hidden copy adds its one `also found, not used` line.

### Required-hook enforcement (opt-in, per phase)

For projects where "no hook" is always wrong — for example, a project whose pre-squash hook bumps the version file before every release — set the matching required flag in `project.cfg [hooks]`:

```ini
cm_release_pre_squash_hook_required = true
cm_release_pre_tag_hook_required = true
cm_release_post_tag_hook_required = true
```

Default is `false` for all three keys. Existing projects are unaffected.

Each key accepts `true` or `false` exactly; blank or absent is `false`. Any other value (`True`, `yes`, `on`) is refused on stderr with `project_paths.hook_flag.not_a_boolean`, naming the key, the value and the `project.cfg` path, and reads as `true`: the phase is required, so it halts when no hook resolves, and the HALT message gives the value as written followed by `(not true or false, so read as required)`. The refusal's remedy is a `sed` edit that writes `<key> = true`, so the next read gives the same answer without the refusal.

When a required flag is `true` and no hook resolves at any of the three tiers, the release **HALTs before the phase runs**. The HALT message names the phase, all three searched locations, and the config key that made the phase required. No tag is created. The autonomous CM path files a BLOCKED CM task and creates the project's `HALT` file (`$PGAI_AGENT_KANBAN_ROOT_PATH/projects/<name>/HALT`) so the operator can inspect; sibling projects keep running. The manual `ship-rc.sh` path exits non-zero and prints the same message.

The failure grammar matches the lane-fidelity gate: name what was expected, name where it was looked for, name the key that governs the expectation. This is the operator-diagnosable form — everything needed to fix the wiring is in the halt message.

### Hook environment contract

The two scripts run hooks with an identical environment. This is the **canonical reference**; any other doc that discusses hook variables links back here rather than duplicating the list.

| Variable | Value | Notes |
|---|---|---|
| `PGAI_TARGET_VERSION` | The version being shipped (e.g. `v1.18.0`) | Same as the RC's target version. |
| `PGAI_PROJECT_NAME` | Project name as registered in `projects.cfg` | Not derived from `cwd`. |
| `PGAI_PROJECT_ROOT` | Absolute path to `$KANBAN_ROOT/projects/<name>/` | The per-project kanban directory (queues, requirements, release-state.md). |
| `PGAI_DEV_TREE_PATH` | Absolute path to the managed git checkout | Same as `project.cfg [project] dev_tree_path`. Equals `cwd` at hook start. |
| `PGAI_RC_BRANCH` | Full RC branch name (e.g. `ai_rc/v1.18.0`) | Includes the project's branch prefix. |
| `PGAI_KANBAN_ROOT` | Absolute path to the kanban install root | Same as `$PGAI_AGENT_KANBAN_ROOT_PATH`. |

**cwd** is the dev tree path (`PGAI_DEV_TREE_PATH`). Hooks may assume `git` operates against the managed repo without an explicit `-C` flag. After each hook, whether it succeeded, failed or ran out of time, the release checks out again the branch it had checked out before the hook; a hook that left another branch or a detached commit gets one warning naming it, and a hook after which that branch cannot be checked out counts as failed.

Hook stdout and stderr are captured and prefixed with `[hook <name>]` in the release log. Non-zero exit blocks the release for pre-squash and pre-tag; for post-tag the failure is logged but does not block (the tag already exists, so aborting after it is fruitless).

### Hook time limit

Each hook runs in its own process group under `kanban.cfg [release] hook_timeout_seconds` (default `900`). In `ship-rc.sh` the same limit also bounds the step that resolves which hook a phase runs. A hook is over when its own process exits: a process it leaves behind, such as a server started with `&`, is neither waited for nor stopped, even while it holds the hook's output open, and the hook's own exit status is the result. When the wake runs the release, it stops such a process at the end of the release task: SIGTERM, then SIGKILL after `kanban.cfg [wake] kill_grace_seconds`, with a line in the task's `logs/process-reap.log`. When the limit passes while the hook itself still runs:

- the whole process group is stopped, including any daemon the hook forked: SIGTERM, then SIGKILL after 5 seconds;
- a warning naming the limit and the key is printed;
- the hook counts as failed with exit code `124`, so its phase takes the failed-hook path above. Pre-squash and pre-tag stop the release; post-tag logs a warning.

The key is read from `kanban.cfg` only, never `project.cfg`. If it is absent or blank, the default applies. If it is not a positive whole number, a warning is printed and the default applies, so a hook never runs unbounded. When OVERWATCH runs a release, its own limit bounds that release, hooks included (`[overwatch] verb_timeout_seconds`, see [overwatch.md](overwatch.md), "Limits on every verb").

### Configuring hooks in project.cfg

`project.cfg_example` carries `[hooks]` entries for `allow_in_repo_hooks` (commented out), all three phase-hook keys and all three `*_required` keys. See the file for inline documentation; the common patterns:

- **No hook needed.** Leave all six keys commented out (the default). The release prints `none configured` three times and proceeds.
- **In-repository hook that survives project recreation.** Drop an executable script at `<dev_tree_path>/.pgai/hooks/cm-release-<phase>.sh` and commit it to the managed repo with git mode 100755, or commit a symlink there to a committed executable file. The `.pgai/` prefix is the portable in-repo hook location; set `allow_in_repo_hooks = true` in `project.cfg [hooks]` for the hook to resolve.
- **Required in-repository hook (fail-loud on missing wiring).** Same as above, plus set `cm_release_<phase>_hook_required = true` in `project.cfg [hooks]`.
- **Kanban-side override.** Drop the hook at `$KANBAN_ROOT/projects/<name>/hooks/cm-release-<phase>.sh` when the hook should NOT ship with the managed repo (temporary, deployment-specific, or a testing override).
- **Explicit path.** Set `cm_release_<phase>_hook` in `project.cfg [hooks]` to point at a script anywhere. Absolute paths are used as-is; relative paths resolve against `dev_tree_path`.

### The skill staging directory

Beside the kanban-side hooks directory, `$KANBAN_ROOT/projects/<name>/hooks/`, the kanban root holds the skill staging directory, `$KANBAN_ROOT/skills/<provider>/<name>/`, the source the Claude Code and Codex skill homes are installed from.

- **Shipped skills are refreshed.** `install.sh` and `upgrade.sh` deposit the skills the kanban ships there, with the same overwrite rules as every other installed file: identical files skipped, a changed one overwritten only with `--force`.
- **Your skills are never touched.** A skill you add there is never written, moved or deleted by install or upgrade, even with `--force`.
- **Neither script writes a provider home by itself.** `scripts/install-skills.sh` copies the staged skills into the Claude Code and Codex skill homes; `--add-claude-skills` and `--add-codex-skills` on `install.sh` or `upgrade.sh` run it after the deposit.

Flags, exit codes and how to add your own skill: [operator-commands.md, "install-skills"](operator-commands.md#install-skills--install-staged-skills-into-the-provider-cli-homes).

### The pre-squash HALT trigger, in context

The pre-squash hook failure is trigger 4, one of the integrity stops in "CM HALT triggers" above. Two failure paths reach that trigger under this design:

- The pre-squash hook resolved and ran, but exited non-zero or ran past its time limit. The release blocks; the operator inspects the `[hook cm-release-pre-squash]` log lines.
- No hook resolved at any tier and `cm_release_pre_squash_hook_required = true`. The release HALTs before the phase; the operator adds the missing hook or clears the required flag.

Both paths land in the same BLOCKED CM task and the same operator-response procedure. The required-flag path makes lost hook wiring visible at the first release that misses it, rather than letting it drift silently across releases.

## Completing a Manually Unblocked Ticket

When a human performs work that the automated system considers BLOCKED -- for example, manually running a release script, manually resolving a dependency, or directly applying a fix -- the system state will not update itself. The ticket will remain in BLOCKED state even though the work is done. This section describes how to reconcile the record.

### When this applies

Use this procedure when ALL of the following are true:

- A task's `status.md` shows `State: BLOCKED`
- The work described in the task's `README.md` has been completed by a human (or by a process outside the automated agent pipeline)
- No automated agent completed the task through the normal WORKING -> DONE path

### When this does NOT apply

This is **not** a "TESTER waiver" procedure. The old waiver pattern — operator flipping a TESTER task from `BLOCKED` to `DONE` after deciding a found bug was acceptable — is no longer used. TESTER no longer reaches `BLOCKED` for found bugs, stale assertions, pre-existing failures, or gaps. TESTER files those via Path C and continues to `DONE` with a `SHIP-WITH-CONCERNS` or `SHIP-WITH-SERIOUS-CONCERNS` recommendation. CM applies ship policy.

If you see a TESTER task in `BLOCKED` state, it means verification literally could not complete (pre-flight failure, runner crash, missing requirements doc, unreachable dev tree). The release does not halt on it: it returns the TESTER task to `BACKLOG` once with its block cause and waits (`release.sh` exits 4), and if verification still does not run it ships `NON-FUNCTIONAL` with "Verification did not run" and an operator inbox entry. The fix is to repair the infrastructure problem so the requeued run completes — not to flip the state by hand. Manually marking a `BLOCKED` TESTER task as `DONE` discards the signal that verification did not happen, and a `DONE` task with no report is still read as verification that did not run.

For CM tasks in `BLOCKED` state, see the "When the chain halts" section above. CM blocks itself when it creates an autonomous HALT; the operator's job is to investigate the trigger, resolve the underlying issue, remove that project's HALT file, and re-run (or supersede) the CM task. The procedure below applies only when the operator has independently completed the underlying release work outside the pipeline.

### Step-by-step procedure

Steps 2 through 5 change exactly the four fields the status-writer tool manages — `## State`, `## Needs Human`, `## Blockers`, and `## Summary` — so one tool call does all four at once. See "Writing task state" in `SOP-core.md` for the invocation. The hand-edits below still parse and remain a valid operator path; they are spelled out here so the shape of a correctly completed status file is on the record.

1. **Open the task's `status.md`** in the relevant task folder.

2. **Set `State` to `DONE`.**

   ```
   ## State
   DONE
   ```

3. **Set `Needs Human` to `no`.**

   ```
   ## Needs Human
   no
   ```

4. **Clear `## Blockers`** or set it to `none`. The blocker has been resolved.

   ```
   ## Blockers
   none
   ```

5. **Update `## Summary`** to briefly describe what was done and by whom (e.g., "Manually completed by human on 2026-04-27. Release script was run by hand.").

6. **Update the queue marker.** Find the task's entry in its agent's queue file, `$KANBAN_ROOT/projects/<name>/tasks/queues/<agent>_backlog.md` (for a CM task, `cm_backlog.md`). Change the marker from `[B]` to `[x]`:

   Before:
   ```
   - [B] TASK-ID — short description
   ```

   After:
   ```
   - [x] TASK-ID — short description
   ```

7. **Nothing to commit.** The task folder, `$KANBAN_ROOT/projects/<name>/tasks/<TASK-ID>/`, and the queue file are kanban state under the kanban root, not files in a project repository. Saving them is the whole change; there is nothing to commit or push.

### Why this matters

Stale BLOCKED entries cause downstream confusion: PM agents may misread the state, wake scripts may attempt to re-process a finished task, and queue depth counts will be inaccurate. Keeping queue markers and `status.md` synchronized with actual work state ensures the system remains an accurate record of truth.

### Do not use WONT-DO

If the work was genuinely completed, use `DONE`. `WONT-DO` means the work was intentionally skipped or declined. Using `WONT-DO` for completed work misrepresents the history.

## Cron and Wake Cadence

Cron drives the chain at a fixed cadence set by the wake tier, with a sub-minute stagger so agents in the same window do not collide. In `team/templates/install/crontab.example`, a 2-minute schedule, PM fires at :00, CM at :00+21s and TESTER at :00+42s on even minutes; CODER fires at :01 and WRITER at :01+21s on odd minutes. The size-tier templates beside it (`crontab-small.example`, `crontab-medium.example`, `crontab-large.example`) fire each agent every 5 minutes, every 2 minutes and every minute respectively; `install.sh` installs the small tier unless `--wake-tier` names another.

**Batches of one agent never overlap within a project.** Each `wake-batch.sh` firing starts at most one batch per registered, enabled project, and each batch works that project alone. A chain-role firing first runs the pre-checks ("Pre-checks: what a firing tests before it starts a batch" below), which skip a halted project or one with nothing changed. A batch first claims the single-instance guard for its project and agent: a record at `locks/wake-batch-<agent>-<project>.record` naming the batch's pid. A firing starts a batch for each remaining project that has no running batch of that agent, and skips each project that has one with one log line, changing nothing there:

```text
wake-batch(<agent>): previous firing still running for project <project> (pid <pid>, age <N>s); skipping
```

A record whose pid is dead, or has been reused by another process, is taken over at once. Batches for different projects never wait on each other's guard, and neither do different agents. If a project's guard cannot be read or written, its batch logs that to stderr and runs unguarded rather than not at all. The firing waits for every batch it started and exits with the first non-zero status among them, else 0. A provider wake script run directly (`scripts/wake/<provider>.sh`) takes no guard and works every registered project in turn.

The agent is read from the arguments the way the provider wake scripts read them: `--agent=X`, `--agent X` or `-a X` anywhere, the last one winning, else the one legacy positional word wherever it stands; `--sleep`/`-s` and `--max-tasks` take their value with them. Three faults are refused rather than run blind:

- **No agent can be read** (two positional words, or an `--agent` with no value, included). The firing prints the dual-channel refusal `wake_batch.agent_undetermined`, starts no provider wake script and exits 1.
- **`projects.cfg` exists but cannot be read.** The firing prints `wake_batch.registry_unreadable` naming the file, starts nothing, exits 1 and leaves one open operator-inbox entry. A missing `projects.cfg`, or one that registers no enabled project, is not a fault: one `nothing to wake` line, exit 0.
- **A registered name is not a plain project name** (one the project-name rule accepts: a lowercase letter or digit, then lowercase letters, digits and `-`). The firing logs the name, prints `wake_batch.project_name_not_plain`, starts no batch for it and leaves one open operator-inbox entry. Every other project is still woken, and the exit status is theirs.

Each inbox entry has source `wake-batch` and goes to the first registered project that has a directory, else the first project directory under `projects/`. A firing that meets the same fault again adds no second entry. Fix the cause as the entry's `How to answer` says, then close it.

Within one project only one agent runs at a time: every chain holds the project's repo lock for its whole run, and the guard does not change that. Across projects the host runs up to one session per project per agent at once, bounded by the per-task timeout (`max_task_seconds`) and the `[wake]` runtime caps.

The stagger spreads start times only. Every role's wake for a project takes the same repo lock, so a wake that runs past the next role's slot still holds it when that role fires; "Repo lock and contention" below covers what the later wake does.

**Each tier assumes, per project, that an idle pass releases the repo lock well inside its stagger** — the gap between two agents' start times: 60 s on small, 21 s on medium and 12 s on large. The large tier fires every agent every minute for every project: each firing gives every project its own batch, and one project's lock is contended only by that project's own agents, whatever other projects are doing. An idle pass is a wake with nothing to dispatch for a project. It holds the lock only for its housekeeping on the dev tree and worktrees, then releases it before the WAITING/BLOCKED re-checks and the intake census. Their scans run unlocked, and a chain that ends in its idle pass does not run them again at its end. A queue with no open entry (every entry a well-formed `[x]` line) is not handed to Python by these scans or the stale-active sweep, and the census starts Python only for a requirements document whose `## Status` reads `running`. Each queue or status write they make — a WAITING or BLOCKED promotion, an intake-item closure — retakes the repo lock for that one write and releases it at once, logging `project <project>: idle pass: <write> made under the retaken repo lock (held <N.NN>s, exit <N>)`. A write that cannot take the lock is not made, nor is any later write in that pass; the pass ends and the next firing retries, logging `project <project>: idle pass: <write> not written -- repo lock held by <provenance>; ...`. A measured idle pass holds the lock for 1.0 to 1.5 s, and a unit test keeps that hold under 2 s and under half the large tier's 12 s stagger, and each write's hold under the same 2 s. Each release logs its hold as `project <project>: repo lock released (held <N.NN>s)`, so the assumption can be checked on a live host. The large tier is meant for hosts where that assumption holds. Two kinds of pass keep the lock for the whole pass: a PM pass in `automatic` mode, which keeps it through discovery (below), and a pass whose dispatch is held by the blocked-task guard.

Each batch runs one main-loop pass over its project: pick the next BACKLOG task, run the agent, repeat until the project's backlog is empty or a stop condition trips. `max_tasks_per_wake` and the `[wake]` runtime caps count per batch, that is per project and agent, so a long queue in one project does not hold back another project's batch. When the loop has no more BACKLOG tasks and PM is operating in `automatic` mode, the autonomous scan (`discovery_run_pipeline`) fires before the batch exits — it inspects bugs, priority requirements, and regular requirements for fresh work and may queue a new PM task. The PM wake keeps the chain's repo lock through the scan and writes what it finds in the same firing; on a busy chain discovery exits in seconds without scanning anything.

Without further machinery, a PM task queued by the autonomous scan would sit in the just-emptied backlog until the next cron tick before being processed. For the common operator workflow ("drop a bug, see what happens, drop another") that wait time compounds across iterations.

### Same-firing post-discovery processing

When `discovery_run_pipeline` queues a fresh PM task and the chain is genuinely idle, the wake script re-enters the main loop body **exactly once** within the same firing to process that task. The fresh-task scenario therefore converges in well under a minute after a cron tick, not 5+ minutes.

The post-discovery iteration sits in the PM wake's discovery branch (`wd_run_pm_discovery` in `team/scripts/lib/wake_driver_discovery.sh`), which `run_project_chain` calls after its task loop. It is bounded to one extra iteration — not a loop. After that single iteration, the project's per-firing work is complete and the next batch of decomposed downstream tickets (CODER, WRITER, TESTER, CM) waits for the next cron tick belonging to the appropriate agent.

The trigger is the discovery library's `DISCOVERY_LAST_STATUS=produced_work` signal. That signal fires whenever Step 3 of the pipeline queued PM. It also fires when Step 1 or Step 2 bundled bugs or priority items into a requirements file, which stops that iteration before Step 3 runs, so the post-discovery iteration **does not trust `produced_work` alone** — it re-checks the safety conditions before re-entering.

### Eight safety gates

Before the post-discovery iteration fires, eight gates must all clear, checked in this order. If any gate fails, the wake script logs the reason, skips the iteration, and falls back to the normal cron cadence (the next firing handles the work). The gates are intentionally redundant — the cost of a wrong re-entry during an RC in flight is much higher than the cost of waiting one cron interval.

1. **Blocked-task guard.** If the guard held the chain's dispatch, skip.
2. **HALT re-check.** If `${TEAM_ROOT}/HALT` exists at this point in the firing, skip. The flag may have been created between the start of the autonomous scan and the post-discovery check, and HALT must be honored as soon as it is observed.
3. **Batch and project budgets.** If the batch budget (`max_runtime_seconds`) or the project's own budget (`max_project_seconds`) is spent, skip: discovery's remote contacts take time, and a task launched on a spent budget would be stopped by the watchdog at once. The log names the budget.
4. **Stop checks.** The checks every dispatch makes run here too — the operator stop file, a project HALT and a provider usage-limit pause — and the log names the one that stopped the iteration.
5. **Active RC re-check.** If the project's `release-state.md` shows `## Active RC` other than `none`, or cannot be read, skip. An RC is in flight and PM must not decompose new work mid-flight. Discovery's chain-busy guard already exits before any scan while an RC is active, but the post-discovery iteration re-checks as defense in depth — the state could have changed between that guard and this point.
6. **Repo lock.** The dispatch runs only under the repo lock. PM keeps the chain's lock through discovery, so the dispatch uses the same hold. If the chain holds no lock, or PM no longer owns it when ownership is re-verified at this point, the iteration is skipped and the next PM wake dispatches the task.
7. **Model preflight, once.** When the chain skipped the model preflight at its start because nothing was dispatchable, it runs here, once, before the dispatch; a chain that ran it at start does not run it again. If it fails, nothing is dispatched and the log says `model-preflight FAILED — skipping task processing for this wake`; the failure is refused dual-channel with one operator-inbox entry, and a usage or rate limit writes only a log line saying the next firing retries.
8. **`process_one_task` natural empty-queue guard.** Even after the other gates pass, `process_one_task` only runs when a real BACKLOG task is selectable from the project's queue. If none is found, the call is a no-op and the loop exits cleanly without firing an agent.

The gates preserve a key invariant: the post-discovery iteration cannot process a task during an Active RC, cannot run while HALT or a dispatch stop is set, cannot launch on a spent budget or a refused model, and cannot fire on a phantom queue entry. Any failure mode falls back to "wait for the next cron tick" — the worst outcome of a gate trip is one cron interval of latency, never incorrect execution.

### Operator implications

- Drop a bug or priority requirement: discovery picks it up on the first PM wake that finds the chain idle. While any role-queue task is unfinished or an RC is active, discovery exits before scanning, so the file waits.
- Drop a brief mid-cascade while an RC is in flight: discovery exits before any scan while an RC is active, and the post-discovery iteration re-checks Active RC; the new brief waits until the current RC ships.
- Set HALT mid-firing: the post-discovery iteration honors HALT even if the autonomous scan already started, so a late HALT takes effect within seconds rather than across firings.
- The same gating logic applies to `pm-agent.sh --auto` (the convenience kicker) so the autonomous and immediate paths behave identically.
- A role with ready work behind a running wake does not need a manual wake. Its own firing waits for the lock (below), and repeated losses trip the starvation guard, which steps PM's discovery aside.

### Pre-checks: what a firing tests before it starts a batch

For a chain role (pm, coder, writer, tester, cm, po), `wake-batch.sh` tests the cheap things first, using shell builtins only. In order:

1. **Global HALT.** Right after the bootstrap, before the provider or the registry is read. If `$PGAI_AGENT_KANBAN_ROOT_PATH/HALT` is present, the firing ends with exit 0. It starts no batch and writes no batch log file or guard record, and it does not sleep.
2. **Stagger.** The firing sleeps the `--sleep` seconds itself, then tests the global HALT again. It starts its batches with `--sleep=0`, so no batch sleeps a second time. A later role in the same minute therefore decides after the earlier roles have written. A provider wake script run directly (`scripts/wake/<provider>.sh --sleep=N`) still sleeps.
3. **Project HALT.** After the registry read, a project whose `projects/<name>/HALT` exists is skipped while its halt marker is current (below).
4. **Nothing changed.** A project is skipped while its idle stamp stands (below).
5. **Single-instance guard.** Each remaining project's batch claims the guard as described above.

A skipped project gets no batch, no batch log file, no guard record and no program. The skips come before the guard, so a project skipped while its previous batch is still running (in the moment before that batch removes its stamp) is named as skipped for nothing changed, not with the "previous firing still running" line. `bug` and `overwatch` firings make none of these tests.

**A manual wake takes the same skips.** `wake.sh` and `wake-now` run through `wake-batch.sh`; `wake-now --agent overwatch` runs the sweep instead, and `wake-now` cannot fire `po`. To force a full pass for an unchanged project, remove its idle stamp (`locks/wake-idle-<agent>-<project>.stamp`) and wake it.

#### The halt marker

`locks/wake-halt-<agent>-<project>.stamp`. The batch that meets a project HALT stamps the blocked-interval ledger as usual, writes the marker after that stamp, and stops at its HALT test. While the marker exists and none of the project's `HALT`, its `release-state.md`, `kanban.cfg` or `projects.cfg` is newer than it, firings start no batch for the project. A change to any of those files starts the batch once more, and that batch stamps and writes the marker again. A project HALT therefore costs one batch per change of those files. The skip leaves the ledger's records as they are: the first batch to meet the HALT stamps its start, and the first batch after it is removed stamps its end.

The first batch that finds no project HALT removes the marker. A batch whose ledger stamp did not land writes no marker, so every firing retries it.

#### The idle stamp

`locks/wake-idle-<agent>-<project>.stamp`. Only a **clean idle pass** writes it. A clean idle pass is a batch that meets every one of these conditions:

- its chain stopped on the empty-queue stop;
- it dispatched nothing, discovery's own dispatch included;
- it left no open entry (a malformed line counts as open) in the role's queue;
- no write was deferred for want of the repo lock, and there was no lock contention;
- it ended with no provider pause, stop file, budget stop, HALT or `HALT-AFTER` (project or install).

Discovery stopped by an open RC or the version ceiling still counts as clean: both clear only through an input. So does a pass skipped because the project's dev tree is missing, whatever its queue holds: nothing can move until the tree is back or `project.cfg` changes, and putting the tree back ends the skip at the next firing. Every batch removes the stamp before its chain runs, and every other pass leaves none, so a role whose queue holds an open entry is otherwise never skipped.

The stamp's modification time is one second before the pass began. Line 1 is its expiry in epoch seconds, and each further line is one path of the project's input set. The expiry is the earlier of the pass start plus `idle_full_pass_minutes` and the end of any time-bound hold-back the pass met: a `[discovery] settle_seconds` window, or the `[release] deferred_max_age_days` bound. A pass that cannot tell when such a hold-back ends writes no stamp.

The stamp stops standing, and the next firing runs a full pass, when any of these is true:

- the expiry is reached;
- a listed path is missing or newer than the stamp;
- the stamp is missing, empty, cut short or unreadable.

The input set covers these files and the folders that hold them; the full list is the header of `team/scripts/lib/wake_idle_stamp.sh`:

- the project's queues, task folders, requirements, bugs and priority entries;
- its `HALT`, `HALT-AFTER`, `DEFER-LOW-BUGS`, `release-state.md`, `project.cfg` and `operator-inbox.md`;
- the install's `HALT-AFTER`, `DEFER-LOW-BUGS`, `kanban.cfg`, `projects.cfg`, `VERSION`, `provider-pause/` and `workflows/`;
- the dev tree's `HEAD`, `packed-refs`, tags and branch heads. A dev tree that is missing or holds no git dir adds none; the stamp is still written, and the batch log says the dev tree contributed no git inputs. A missing dev tree adds its nearest folder on disk instead, so restoring the tree changes an input.

What this means in use:

- **A hand change that leaves both the file's and its folder's modification time unchanged** is picked up when the stamp expires, at most `idle_full_pass_minutes` later.
- **Some work happens only on a full pass:** the wake's worktree and task-liveness-record clean-ups run, and discovery's rejection count for a misnamed intake file advances. A skipped firing does neither, so each can wait up to `idle_full_pass_minutes`.

#### The firing line

A chain-role firing writes one summary line to its cron log, `logs/cron-<agent>.log`:

```text
[<ISO-8601 time>] wake-batch(<agent>): <text>
```

**A firing that starts no batch ends it with `done: completed=0 reason="<reason>"`**, so the schedule band reads the result from it:

| Reason | When | Schedule band |
|---|---|---|
| `HALT present at <path>` | The global HALT; or every project the firing would start was skipped for its own HALT, one path per project (`HALT present at <path>, <path>`) | `HALT skip` |
| `nothing changed since the last idle pass: project <name> (idle stamp <path>)[, ...]` | Every project was skipped and at least one for nothing changed. Projects skipped for their HALT follow as `; project <name> skipped: HALT present at <path>` | `idle (unchanged)` |
| `nothing to wake`, or the unreadable-registry refusal | As described above | the reason |

**A firing that starts batches writes the line just before the first one, with no `done:`.** The last batch's own `done:` line then stays the last result in the log. Each project the pre-checks skipped is named in registry order:

```text
[<ISO-8601 time>] wake-batch(<agent>): slept <N>s (--sleep stagger); starting batches; project <name> skipped: nothing changed since the last idle pass (idle stamp <path>)
```

`slept <N>s (--sleep stagger); ` appears only when the firing slept. A HALT skip reads `; project <name> skipped: HALT present at <path>`.

#### The `[wake]` keys

| Key | Default | Effect |
|---|---|---|
| `idle_full_pass_minutes` | `10` | The longest an idle stamp stands: the next firing after that runs a full pass whatever changed. `0` turns off the idle stamp and the halt marker: none is written or read, and every firing starts every batch. |
| `remote_timeout_seconds` | `30` | The bound on each remote contact the wake's own passes make: the `git fetch` before a release version is minted, and discovery's `ls-remote` calls. A contact still running at the bound is given up, logged once (`remote contact gave up after <N>s: ...`) and treated as a failed contact; the pass ends and the repo lock is released as usual. `0` means no bound. |
| `fetch_every_pass` | `false` | `false`: the wake's own passes run `git fetch` only when discovery is about to mint a release version. `true`: fetch on every PM pass. Each fetch is still bounded by `remote_timeout_seconds`. Any value but `true` or `false` refuses at load time with `config_loader.wake.not_a_boolean`. |

Each key takes an environment override: `IDLE_FULL_PASS_MINUTES`, `REMOTE_TIMEOUT_SECONDS` or `FETCH_EVERY_PASS`. Neither remote key bounds or changes a CM dispatch's own git commands.

**Set `idle_full_pass_minutes = 0`** when you need every firing to run a full pass:

- you edit inputs by hand in ways that keep modification times, such as `cp -p` over an existing file or `touch -r` after an edit;
- you are diagnosing the skip itself.

The change takes effect on the next firing, because `kanban.cfg` is in both the stamp's and the marker's input lists. The next batch reads `0` and removes any stamp or marker it finds.

### Repo lock and contention

Each project has one repo lock. A role's wake takes it at the start of its chain for that project, recording op `wake-chain:<project>` in the lock's provenance, and holds it until the chain ends — through task selection, the agent run and the merge. An idle pass is the exception: it releases the lock before its re-checks and census ("Cron and Wake Cadence" above), retakes it for each queue or status write they make, and takes it back for the rest of the chain only if a re-check makes a task dispatchable. Two roles never hold it at once. The release lock is a separate lock: `cm/release.sh`, `ship-rc.sh`, `cm/cancel-rc.sh` and `unwind-rc.sh` each hold `locks/release-<project>.lock` from before their first git step until they exit, so the four take turns on one project, and a release from a shell beside a wake chain that holds the repo lock starts at once. A command run by the release lock's holder goes on under its hold; any other holder is named in one line and waited for, with backoff, up to `[wake] lock_wait_seconds`, after which the command exits 1 with nothing changed, naming the holder and the command to run again. `--decide-only` and `--dry-run` take no lock, and a cancel or unwind asks its question before it takes the lock. Three behaviours decide what happens when two wakes want the repo lock.

#### An idle PM wake keeps the lock through discovery

When PM's queue is empty (or dispatch is held by the blocked-task guard) and PM is in `automatic` mode, PM keeps the chain's repo lock and runs discovery under it, logging `repo lock kept through discovery; the discovery write uses the chain's hold`. After the HALT and pending-PM-ticket guards, discovery's first check is whether the chain is busy: an Active RC, or any task named in any role queue whose own `status.md` is not DONE or WONT-DO. A busy chain exits before any scan, so the whole PM wake takes seconds. The wake log names the cause, then the exit:

```text
discovery_run_pipeline [<project>]: chain busy — <agent>_backlog task <TASK-ID> is <STATE>
discovery_run_pipeline [<project>]: chain busy, idle exit before any scan
```

The cause line reads `discovery_run_pipeline [<project>]: chain busy — Active RC=<version>` when an RC is open, and `discovery_run_pipeline [<project>]: chain busy — <agent>_backlog names <TASK-ID> with unparseable status.md` when a queued task's state cannot be read.

On an idle chain, discovery scans under the chain's hold and writes in the same firing once it has something to write: a bundle into `requirements/`, an intake item's status flip, or a PM ticket. Before the first write it confirms the chain still owns the lock and re-runs the busy test; it never acquires the lock a second time, so the write never waits on another role. Two outcomes stop the write, and the iteration ends idle:

- The chain lost ownership of the lock: `project <project>: discovery write: repo lock ownership lost; not writing`, then `<step>: repo lock not available for the discovery write; deferring to the next wake`.
- The busy test finds the chain turned busy during the scan: `<step>: chain became busy during the unlocked scan; not writing`.

The PM wake keeps the lock for its post-discovery dispatch and releases it once, when its chain ends.

`pm-agent.sh --auto` runs the same pipeline outside any wake chain, holding no lock, so its scans run unlocked. At its first write it takes the repo lock itself, with op `discovery-write:<project>`, waiting with backoff for up to `[wake] lock_wait_seconds` (default `120`; `0` makes it a single attempt) for any holder to let go, and releases it before returning. A wait logs `discovery write: waiting up to <S>s (lock_wait_seconds) for the repo lock held by <provenance>`. When the wait runs out it logs `discovery write: repo lock still held after waiting up to <S>s (lock_wait_seconds)` and the deferral line above, and the write waits for the next run.

#### A contended wake waits for another wake chain

A lock held by another wake chain — the lock record's op is `wake-chain:<project>` — defers that project at once while other projects remain in the batch, so they run first; the bounded wait applies only when none remain (a single-project batch included) and in the end-of-iteration retry pass. The immediate deferral logs:

```text
project <project>: not waiting for the repo lock held by wake chain holder=<h> pid=<p> op=wake-chain:<project> task=<t>: <n> other project(s) remain in this batch and go first; the end-of-iteration retry pass waits for it (lock_wait_seconds=<N>)
```

The wait retries with backoff, starting at 1 s and doubling to 8 s between attempts, for up to `[wake] lock_wait_seconds` (default `120`; `0` makes every acquisition a single attempt). That outlasts an idle chain's hold, so a role with ready work takes the lock and dispatches in the same firing once the holder lets go.

```text
project <project>: waiting up to <S>s for the repo lock held by wake chain holder=<h> pid=<p> op=wake-chain:<project> task=<t> (lock_wait_seconds=<N>, batch budget left=<B>s)
project <project>: repo lock acquired after waiting <S>s
project <project>: repo lock still held after waiting <S>s (lock_wait_seconds=<N>)
```

`batch budget left=` reads `unbounded` instead of a number of seconds when the wake has no batch runtime clock. The wait has three bounds:

- **Batch budget.** It never runs past the batch's remaining `max_runtime_seconds`.
- **Stop file.** It stops as soon as the operator stop file ("The stop file — stop between tasks" above) appears: `project <project>: not waiting for the repo lock: stop file present at <path>`.
- **One budget per project per firing.** The end-of-iteration retry waits only for what the first attempt left unused. When nothing is left the wake says so: `project <project>: no repo-lock wait left this firing (waited <W>s of lock_wait_seconds=<N>, batch budget left=<B>s)`.

Any other holder is not waited on: an OVERWATCH repair, `pm-agent.sh --auto`'s `discovery-write:<project>` lock, an operator tool, or a lock with no record. The wake defers at once and logs `project <project>: not waiting for the repo lock: its holder is not a wake chain (<provenance>)`. A refused acquisition — incomplete provenance or an unusable lock directory — also returns at once.

Whenever the first attempt ends without the lock — other projects remained, the wait ran out, or the holder was not one to wait on — the wake logs `project <project>: repo lock held by <provenance> -- probe <n>, deferring for an end-of-iteration retry` and moves on to its other projects. It tries once more at the end of the iteration, waiting only for any budget left. If the lock is still held, it logs `project <project>: retry pass: still contended after retry (<n> probe(s) this firing), deferring to the next wake firing`.

#### The starvation guard gives a losing role priority

A role that ends a firing still deferred on contention while its own queue holds a BACKLOG task adds one to a count kept per project and per role in `$KANBAN_ROOT/locks/lock-starvation/<project>/<role>.state`. A firing whose retry was cut short by the batch budget counts. A deferral caused by the stop file or a HALT does not. Below the threshold the wake logs `project <project>: lock starvation count for <role>: <n> of <threshold> consecutive contention deferral(s) with task <TASK-ID> BACKLOG`.

At `[wake]` `lock_starvation_firings` consecutive firings (default `3`; `0` turns the guard off), and on every deferral after that, the wake logs the starvation warning:

```text
project <project>: WARNING: lock starvation: <role> has deferred on repo-lock contention for <N> consecutive firing(s) while its task <TASK-ID> is BACKLOG -- PM wakes skip discovery while that task is ready
```

From then on, every PM wake for the project skips discovery while that role's task is still BACKLOG, so PM no longer holds the lock through a discovery scan. PM re-checks the task's state at each wake and logs:

```text
project <project>: autonomous scan: skipping discovery -- <role> task <TASK-ID> is ready and <role> has deferred on repo-lock contention for <N> consecutive firing(s)
```

The count resets, and its file is removed, when the role takes the lock (`project <project>: lock starvation count for <role> reset: repo lock acquired`) or defers with no BACKLOG task (`project <project>: lock starvation count for <role> reset: no BACKLOG task`). The guard changes no task state, writes no HALT and refuses nothing.

The PM skip removes only PM's discovery from the contention. A holder that is running a real task keeps the lock for the length of that task, and a warning that repeats across many firings points at that holder: the provenance in the `repo lock held by` line names it.

### When the wake's time budget stops a task

Three `[wake]` ceilings in `kanban.cfg` bound a dispatch: `max_task_seconds` per task, `max_project_seconds` per project and `max_runtime_seconds` per batch. The watchdog is armed with the smallest of the per-task limit and the two remaining budgets. A kill after the agent had already written any `## State` other than `WORKING` (`DONE`, `WONT-DO`, `BLOCKED`, `WAITING` or `BACKLOG`) keeps that state, and an agent's own `## Blockers` and Block Record with it, and finalizes as a normal exit. Otherwise, a kill at the full `max_task_seconds` blocks the task as a `per_task_timeout`, unless the agent had already committed work on its feature branch and the task's Block Record `requeues` is below `[overwatch] requeue_budget`: then the wake records the timeout and one requeue on the Block Record, sets its `resume` to `branch` and returns the task to `BACKLOG` with `Needs Human: no`, so the next dispatch continues on that branch. Once the budget is spent, the next such timeout blocks. A kill below it is a **budget stop**: the wake ran out of time, the task did not overrun, so the wake returns the task to `BACKLOG` with `Needs Human: no` and logs, when a per-task bound is in force:

```text
task <TASK-ID>: stopped at the wake's remaining time budget (<N>s armed, below max_task_seconds=<M>s) -- returning it to BACKLOG; this is not a per-task timeout
```

With `max_task_seconds = 0` (no per-task bound) the parenthesis reads `(<N>s armed, max_task_seconds off)` instead.

Budget stops are bounded. Each one records the feature branch tip in a wake-owned `## Budget Stop` section; a stop at the same tip as the previous one (no new commit) counts as a zero-progress cycle (`[wake] zero_progress_cap`), and once the cap is spent the task is `BLOCKED` with `Needs Human: yes` and a `zero_progress` Block Record whose evidence carries `budget_stops=<n>`. A stop after new commits resets the count.

A wake stopped from outside is not counted as a zero-progress cycle. When SIGTERM, SIGINT or SIGHUP stops a wake while a task's agent runs, the wake's exit trap adds `stopped_by=<signal>` and `stopped_at=<UTC time>` to the task's liveness record (`locks/task-liveness/<task>.record`). The next stale-active sweep returns that task, or one whose record carries a `boot_id` from an earlier boot (the host restarted), to `BACKLOG` with `## Zero Progress` unchanged; its log line ends `(the wake was stopped by SIGTERM; not counted as a zero-progress cycle)` or `(the host restarted; ...)`, and the task's wake note names the same cause. A feature branch holding commits of its own is kept, as for any orphaned task. An orphaned `WORKING` task whose agent process is gone under the same boot with no stop recorded still counts toward `[wake] zero_progress_cap`.

The commits the stopped agent made are kept. The stop records resume mode `branch`, so the next dispatch attaches the task's worktree to its existing feature branch instead of re-creating the branch from the source branch. Where it records that depends on the task:

- **The task carries a `## Block Record`:** the record's `resume` field is set to `branch` and nothing else in it changes, so the requeue budget keeps counting. The OVERWATCH operator guide's "The Block Record" section carries the record's full lifecycle.
- **The task carries none:** the wake writes a `## Resume Mode` section to the task's `status.md` with the body `branch`. It creates no record, because a budget stop is not a block.

The `## Resume Mode` section:

- **Who writes it:** the wake, on a budget stop and when its stale-active sweep returns an orphaned task to `BACKLOG` keeping a feature branch that holds unmerged commits, and `reset.sh` when it keeps such a branch. No agent writes it, and the status-writer tool leaves it as it finds it.
- **Who reads it:** the wake's worktree stage, at the task's next dispatch, and only when the task has no Block Record. A body of `branch` (first word, any case) attaches the existing feature branch at its tip; no section, or any other body, starts fresh from the source branch, re-creating an existing feature branch only when it holds no commits of its own (commits no other local branch, tag or remote-tracking ref reaches; the dev tree's HEAD never counts) — one that does, or whose check fails, is attached unchanged and the wake log says it was kept. A `status.md` whose section the stage cannot read counts as `branch`, the mode that never deletes a branch. If the feature branch no longer exists, `branch` creates it fresh and deletes nothing.
- **A Block Record outranks it.** Once a block writes a record, the record's `resume` field decides and the section is ignored; a record reading `fresh` follows the same rule, so it re-creates the feature branch only when the branch holds no commits of its own.
- **Inert once the task is `DONE`.** Nothing removes the section, and it is read only at dispatch, so one left in a finished task's `status.md` does nothing and needs no clean-up.

When the next dispatch attaches the branch this way, the wake logs:

```text
task <TASK-ID>: ## Resume Mode: branch (a budget stop, a reset or the stale-active sweep kept the feature branch of an earlier dispatch); an existing feature branch is attached unchanged
```

### When a session outlives its finished task

A provider session can keep running after its agent has set the task `DONE` or `WONT-DO` — a stray tool call waiting on input that never comes, for example. The wake waits on that session while holding the project's repo lock, so nothing else in the project is dispatched until it ends. `[wake] done_linger_seconds` bounds the wait: default `120`, environment override `DONE_LINGER_SECONDS`, and `0` turns the rule off, so the wake waits as long as the per-task limit allows. The rule applies while the per-task watchdog is armed.

While it waits, the wake watches the task's `## State`. The first time it reads `DONE` or `WONT-DO` with the session still running, it logs:

```text
task <TASK-ID>: DONE read while its provider session is still running; the wake stops the session if it has not exited 120s after that (done_linger_seconds)
```

If the session is still running `done_linger_seconds` later, the wake stops the provider's process group the way the per-task watchdog does (SIGTERM, then SIGKILL after `kill_grace_seconds`), records the call's usage, and logs:

```text
task <TASK-ID>: still running 120s after the task reached DONE (done_linger_seconds=120); sending SIGTERM to provider process group <PGID>; the task keeps its DONE state
```

**The stop is not a failure.** The task stays in the terminal state the agent wrote and finalizes as a normal exit: no `BLOCKED`, no retry and no zero-progress count. A session that exits by itself within the bound is never signalled, and a task still in `WORKING` is never stopped by this rule.

Until the session ends, `why.sh` (and `GET /verdicts`) reports the lane `RUNNING`, exit `0`, naming the task, how long ago it reached its state and when the wake stops the session:

```text
<project>: RUNNING — task <TASK-ID> is DONE but its agent session is still running; cause: the task reached DONE 1m ago, but its agent session is still running and holds the lane, so no other task of this project is dispatched until it ends; remedy: none needed — the wake stops that session at <UTC time> (in 45s), [wake] done_linger_seconds after the terminal state, and keeps the task DONE.
```

### When the completion gate refuses a finished task

When a CODER or WRITER agent claims `DONE`, the wake's completion gate checks
that the work was delivered: the feature branch is merged into the source
branch, the task worktree has no uncommitted changes, and the branch carries
no empty commit. A refusal sets the task `BLOCKED` with the cause in
`## Blockers`. The cleanliness refusal (`wake.completion-gate.dirty-worktree`,
Block Record `gate_dirty_worktree`) lists the dirty paths and keeps the
worktree so they stay inspectable.

An untracked Python virtual environment is not counted as a dirty path. An
untracked directory holding `pyvenv.cfg` at its top — what `python3 -m venv`
and virtualenv create — is left out of the cleanliness check whatever its
name, and the wake log names the directories left out in one line:

```text
completion gate: task <TASK-ID> left untracked virtual environment(s) out of the cleanliness check: .venv/
```

Every other path is counted as before, and a refusal lists only those. A
virtual environment whose tracked files are staged or modified is reported,
since committing one is a mistake the gate shows; one that is committed and
unchanged produces no `git status` line, so the gate reports nothing for it.
An untracked environment is removed with the worktree after the merge.

## Measuring what a batch or a pane starts

`scripts/measure-starts.sh` runs one wake batch, or one dashboard pane's standalone command, once under `strace -f` and counts what it started: processes, programs by name, and Python starts by module. Use it to see what a batch costs before it does any work, or what one pane redraw costs. Every flag and exit code is in [operator-commands.md](operator-commands.md), "measure-starts.sh".

**`strace` runs on the host.** Install it once with `sudo dnf install -y strace`. The container lanes' images do not carry it, so take counts on the host. Without it the script prints one line naming the install command, runs nothing and exits 3.

**Always use a throwaway root.** `--kanban-root` is the root the measured command runs against, and a batch writes its log, locks and ledgers there. Never point it at a live install.

### A halted batch

A halted batch loads the start-up path and exits at the HALT test: the fixed cost every firing of a role pays per project. Build a root with a global HALT, one project directory and a `kanban.cfg`, then measure a batch of one role for that project:

```bash
S="$(mktemp -d -p "$PGAI_AGENT_KANBAN_TEMP_DIR" sandbox-XXXXXX)"
mkdir -p "$S/projects/demo" && touch "$S/HALT"
cp "$KANBAN_ROOT/kanban.cfg_example" "$S/kanban.cfg"
$KANBAN_ROOT/scripts/measure-starts.sh --kanban-root "$S" --batch coder demo
```

- `--batch` starts `scripts/wake/claude.sh --agent=ROLE` directly, for that project alone, so the firing pre-checks ("Pre-checks: what a firing tests before it starts a batch" above) do not skip it.
- A report whose `exit status` is `0` reached the HALT test. Without `kanban.cfg` the batch stops at the config load with status `1`, before the HALT test, and the counts cover less of the start-up path.
- To compare two trees, measure each against the same root, naming its scripts directory with `--scripts-dir` (a dev tree's `team/scripts`, or an install's `scripts`).

### A pane

`--pane WINDOW.PANE` runs that pane's standalone command once, as listed in the dashboard window census; `DASHBOARD-PANES.md` shows every window, pane and command. `WINDOW` is the tmux window index or its name. A pane renders what its root holds, so the empty root above measures the fixed cost of one redraw:

```bash
$KANBAN_ROOT/scripts/measure-starts.sh --kanban-root "$S" --pane operator.3
$KANBAN_ROOT/scripts/measure-starts.sh --kanban-root "$S" --pane 1.3 --variant split
$KANBAN_ROOT/scripts/measure-starts.sh --kanban-root "$S" --pane 14.0 --project demo
```

- Windows 1 and 14 have two layouts each. `--variant` picks one (`merged` or `split`, `release` or `document`); without it the first, `merged` or `release`, is used.
- A drill pane (window 14) whose census command takes a project name renders that project: name it with `--project`. Pane `14.1`, the shared log stream, takes no project and runs without it.
- A pane the census does not list, a drill pane that takes a project name (`14.0`, for one) without `--project`, and an interactive shell pane (the operator window's cmdline and workbench, the terminal window's shell) are refused with exit 2, and nothing runs. The refusal prints a command that runs.

### Reading the report

The text report names what ran, its own exit status, then the counts. Example output from a halted batch, program list shortened; counts depend on the tree measured:

```text
target:         batch coder demo
command:        $HOME/pgai_agent_kanban/scripts/wake/claude.sh --agent=coder
exit status:    0
process starts: 55
programs:       17
  basename   3
  mkdir      3
  python3    2
python starts:  2
  --version                       1
  pgai_agent_kanban.lib.dev_tree  1
```

- **`exit status`** — the measured command's own status, or `timed out` when `--timeout` (default 300 seconds) ended the run; the counts are then up to that point. The script's own exit is `0` whenever it measured.
- **`process starts`** — every fork or clone that made a process, whether or not it then ran a program. A command substitution or a pipeline stage counts here even when it runs only shell code. Threads are not counted.
- **`programs`** — every program started (each successful `execve`), then each by name with its count, most started first.
- **`python starts`** — every start of `python3`, by the module it ran with `-m`, the script it ran, or `-c` or `--version`.

`--json` prints the same as one JSON object, for a test or a script to read: `target`, `command` (the argv run), `exit_status` (`null` when timed out), `timed_out`, `process_starts`, `programs_total`, `programs` (name to count), `python_starts_total` and `python_starts` (entry to count). Save one before and one after a change to compare them:

```bash
$KANBAN_ROOT/scripts/measure-starts.sh --kanban-root "$S" --batch coder demo --json > "$S/before.json"
```

Counts on the same root and tree vary slightly from run to run; run it more than once before reading a small difference as a change.

## How a dispatch delivers its prompt

Each dispatch composes one prompt, the body: the reading list, the task paths,
the working-directory line, the code-graph paragraph ("What a dispatch tells
the agent") and any optional blocks. With `kanban.cfg` `[providers]
prompt_files` on, the default, the wake writes the body to files in the task
folder and the role agent reads them itself. Neither argv nor the batch log
carries the body.

### The prompt files

Before every provider call the wake writes the body to the task's `logs/`
folder:

```text
<task dir>/logs/dispatch-prompt.md
<task dir>/logs/dispatch-prompt.2.md
<task dir>/logs/dispatch-prompt.3.md      ... as many parts as the body needs
```

The body is split at line ends into parts of at most 40,000 bytes and 1,500
lines, so the agent reads each part in one call. A single line longer than
40,000 bytes is split at a UTF-8 character boundary. Joined in order,
`dispatch-prompt.md` first, the parts are the body byte for byte, and the body
opens `You are the <role> agent for the kanban task at <task dir>.` Each call's
files replace the previous call's and leftover parts are removed, so after a
write that succeeds the folder holds exactly that call's body. To see what an
agent was told, read those files. A write that fails removes the prompt files
only as far as the folder allows, so an unwritable `logs/` folder can still
hold an earlier call's files; what that call delivered is in the batch log's
argv dump ("When the prompt files cannot be written").

**Claude: the hand-over.** The `claude -p` session, the wrapper, never sees
the body; it starts the role agent as a subagent. The CLI is started with `--session-id <new id> -p "<hand-over>"`
and stdin `/dev/null`, and the hand-over is one line naming the parts in order
and the task's status file (absolute paths in the real text):

```text
Use the <role> subagent for kanban task <TASK-ID>. Give it exactly this prompt and nothing else: "Read <task dir>/logs/dispatch-prompt.md, then <task dir>/logs/dispatch-prompt.2.md in full, in order, and follow it." Do not read those files or do the task yourself. If the subagent stops on a provider error before <task dir>/status.md shows DONE, BLOCKED or WONT-DO, start it once more with the same prompt. When it returns, reply with its last message only.
```

When the hand-over or the session id cannot be produced, the batch log gets an
`ERROR: cannot build the hand-over` line and the call fails without starting
the CLI.

**Codex** has no wrapper session, so there is no hand-over: the command ends
with `-` and the CLI reads the joined parts on stdin.

### The session ids file

`<task dir>/logs/dispatch-sessions.txt` has one line per provider call of the
latest dispatch, the safeguard retry's included:

```text
<session id><TAB><start time>
```

How each provider's id gets there:

- **claude** — the wake chooses the id before the call, starts the CLI with
  `--session-id <id>`, and writes the line with that id just before launch.
- **codex** — the CLI assigns the id itself, so the wake writes the line with
  an empty id just before launch. When the call ends it puts the stream's
  `thread.started` thread id on that line: the same value as the call's
  `session_id` in `tokens.json`, and the id `codex exec resume <id>` takes.
  A stream that named no session leaves the id `unknown`, with one batch log
  line saying so. A call that is still running, or was killed before it
  ended, keeps the empty id.

An empty id and `unknown` both mean the file does not know that call's
session; the file's readers take both as no id. The start time is ISO 8601.
The wake removes the file
at the start of each dispatch, so it never mixes dispatches. A line that
cannot be appended gives one `WARNING: could not append` line in the batch log
and the call goes ahead.

The task's dispatch ledger, `<task dir>/logs/dispatch.jsonl`, carries the same
ids. Its `dispatched` record has `session_id`, the id the dispatch's first call
runs under; it is `null` with argv delivery and for Codex, whose id exists only
once its stream starts. Its `returned` record has `session_ids`, every call's
id in call order, a safeguard retry's included and a Codex call's thread id
among them, with `null` for a call without one. Each id is also the
`session_id` of that call's `tokens.json` `dispatches` entry. Records written
before these fields existed lack them; OVERWATCH reads only a record's batch
log and byte span, so it reads both alike. The record format:

```bash
cd "$PGAI_AGENT_KANBAN_ROOT_PATH" && python3 -m pgai_agent_kanban.lib.dispatch_ledger --help
```

### What the batch log holds

The argv dump holds the hand-over (Claude) or the `-` (Codex), never the
body. The wake adds one line per call:

```text
prompt: <task dir>/logs/dispatch-prompt.md (<N> bytes in <K> parts, sha256 <hex>)
```

`<N>` and the sha256 are of the whole body. No part of the body is written to
the batch log, so its size does not grow with the prompt.

### When the prompt files cannot be written

A full filesystem or an unwritable `logs/` folder gives one
`wake-driver-prompt-files.unwritable` error contract in the batch log, naming
the folder and the error. Then, for that call only:

- **A body under 120,000 bytes** goes in argv, exactly as with
  `prompt_files = false`: no hand-over, no session id.
- **A body of 120,000 bytes or more** is too large for one argument (the
  kernel takes at most 131,072 bytes), so the call fails the way a provider
  that cannot start fails. No provider runs, the task is left `WORKING`, and
  finalize requeues it under the zero-progress rule.

Neither outcome stops the batch; it goes on to its next task. Free the space
or restore write access; every later call writes its files afresh.

### The documentation-feedback safeguard retry

When a project's `[training]` settings add the documentation-feedback block to
a role's prompt (`project.cfg_example`, `[training]`), asking for
`task-notes.md` with feedback on the task's documents, the provider's
safeguard can stop the call over that block. The wake then calls the provider
once more with the block removed. It checks after the first call, whatever its
exit status, and retries only when all four hold:

1. The block was in the prompt.
2. The provider's own output carries its safeguard stop: an `API Error:` line
   saying the provider's safeguards flagged the message, or the stop's
   `[reasoning_extraction]` detail, also when quoted with a leading `> `. Only
   the batch log after the argv dump is read, never the prompt or the dump,
   and output with a timeout, network, auth or rate-limit signature (a 401, a
   429, `overloaded`) never counts.
3. The task's `status.md` `## State` still reads `WORKING`. A wrapper that
   recovered the role agent, or an agent that finished and quoted the stop in
   its reply, has already written `DONE`, `BLOCKED` or `WONT-DO`.
4. No retry has run in this dispatch.

The retry runs at most once per dispatch; a stop after it gets no third call.
It draws on the same watchdog budget as the first call ("When the wake's time
budget stops a task"), not a budget of its own. With prompt files on, the
retry's files, without the block, replace the first call's, and the retry adds
its own line to the session ids file. The batch log gets the provider's output
verbatim, a `skipping trace injection: provider safeguard` line and one
`wake-driver-invoke-telemetry-safeguard` error contract. The retry's prompt
does not ask for task notes. No action is needed
unless it recurs across tasks; then the contract's remedy says what to change.
Without the block, nothing is checked and no
retry runs.

This retry is the wake's, and it applies whatever `prompt_files` says. The
hand-over's "start it once more" is the wrapper's own, separate recovery,
inside the first call.

### Turning it off: `[providers] prompt_files`

| Value | Effect |
|---|---|
| `true` (default; also absent or empty) | Prompt files, the hand-over and the session ids file, as above. |
| `false` | The body goes in argv as one argument, opening `Use the <role> subagent to process the kanban task at <task dir>.`, and the argv dump copies it into the batch log. Codex gets it as its last argument with stdin `/dev/null`. No prompt files, no `--session-id`, no session ids file, no `prompt:` line. The safeguard retry rule above still applies. |
| anything else | Refused at config load (`config_loader.providers.not_a_boolean`), naming the key, the value and the file, with a `sed` that sets it to `true`; the wake stops until it is fixed. |

Set it to `false` if dispatches misbehave after an upgrade: that brings back
argv delivery with no other change. The full key comment is in
[`kanban.cfg_example`](../kanban.cfg_example), `[providers]`.

### The governance stack in the system prompt: `[providers] stack_in_system_prompt`

By default the role agent reads its governance stack itself: the body says
"Before starting, read the governance stack: <list>. The role file is your
procedure." and the agent spends its first turns reading those files with tool
calls. With `stack_in_system_prompt = true` the Claude provider puts the stack
in the system prompt instead.

| Value | Effect |
|---|---|
| `false` (default; also absent or empty) | No stack file and no flag; the role agent reads the stack itself. |
| `true` | **Claude:** each dispatch writes the stack file `<task dir>/logs/governance-stack.md` ([read-order-manifests.md](read-order-manifests.md), "The stack file") and starts the CLI with `--append-subagent-system-prompt-file <stack file>`, with prompt files or argv alike. The body's sentence becomes "Your governance stack — <list> — is already in your system prompt; do not read those files. The role file is your procedure." **Codex:** ignored. One line per wake batch says so, and the role agent reads the stack itself. |
| anything else | Refused at config load (`config_loader.providers.not_a_boolean`), naming the key, the value and the file, with a `sed` that sets it to `false`; the wake stops until it is fixed. |

With the key `true` the batch log gets one line per dispatch, naming the file
and never its contents; the argv dump names the path only:

```text
task <TASK-ID>: governance stack: <task dir>/logs/governance-stack.md (<N> bytes, sha256 <hex>) goes in the subagent system prompt
```

A stack file that cannot be written logs one `WARNING` naming it and the
error, and that dispatch goes ahead as with `false`.

**The stack reaches every subagent.** The flag appends the file to the system
prompt of every subagent in the call's session: the role agent the wrapper
starts, and every helper the role agent starts in turn, such as Explore. Each
of them receives the whole stack and pays for it in its own context.

#### Run the canary first

The flag is hidden from `claude --help`, so only a run shows whether the
installed CLI honours it. Run the canary before you set the key to `true`, and
again after every `claude update`. It makes one model call:

```bash
$KANBAN_ROOT/scripts/canary-subagent-prompt.sh
```

Exit `0` is PASS. On any other exit, leave the key `false`. The verdict is
recorded in `<kanban root>/logs/canary-subagent-prompt.json`; flags, verdicts
and exit codes are in [operator-commands.md](operator-commands.md),
"canary-subagent-prompt.sh".

**The canary-memo WARNING.** With the key `true`, each wake batch reads that
memo once and logs one `WARNING` when it is missing or unreadable, holds a
verdict other than `PASS`, or names a CLI version other than the installed
one. The warning names the canary command. The batch dispatches with the flag
anyway: this is not a gate.

#### When the CLI refuses the flag

When a call carried the flag, exited non-zero with output refusing
`--append-subagent-system-prompt-file` as an unknown option, and the task's
`status.md` still reads `WORKING`, the wake:

1. writes the batch memo, `stack-flag-refused` in the batch's own temp folder
   (`wake-batch-<agent>-<start epoch>.<pid>/` under the framework temp root);
2. logs one `wake-driver-stack-flag-refused` error contract naming
   `[providers] stack_in_system_prompt`, whose remedy sets it to `false`;
3. makes the call once more without the flag, with the "read the governance
   stack" body.

The retry runs at most once per dispatch and draws on the same watchdog budget
as the first call ("When the wake's time budget stops a task"); its result,
whatever it is, is the call's result. Every later dispatch of the batch sees
the memo, writes no stack file and logs one line saying the key reads `false`.
The next batch reads the key from `kanban.cfg` again. The CLI-too-old refusal
names no flag and keeps its own handling.

Set the key to `false` until the canary passes on the installed CLI. The full
key comment is in [`kanban.cfg_example`](../kanban.cfg_example), `[providers]`.

## Provider Switch

The kanban supports running its agent chain on more than one LLM provider against the same
task queues, on the same machine, without restart and without data migration. Claude and Codex
are the two providers; `switch-provider.sh` and `[providers] active` accept those two names
and no other. Which provider actually does work at any given moment is controlled by a single
config value.

### The switch key

`kanban.cfg` `[providers] active` is the single source of truth for the active provider.
Valid values are `claude` and `codex`. A fresh install copies `kanban.cfg_example`, which
ships `active = claude`; upgrades never overwrite an operator's existing value, so the choice
is preserved. The legacy `$KANBAN_ROOT/active-provider` file is retired
and is no longer read or written.

When the key is unset, empty, whitespace-only, or contains an unrecognized value, the
framework defaults to `claude` and logs a warning to stderr. Input is case-insensitive and
surrounding whitespace is stripped — `Codex` and ` CODEX ` both resolve to `codex`.

### Reading the current value

`read_active_provider <kanban_root>` in `team/scripts/lib/active_provider.sh` is the
canonical helper. Source it into any bash context that needs to know the active provider:

```bash
source "$KANBAN_ROOT/scripts/lib/active_provider.sh"
ACTIVE_PROVIDER="$(read_active_provider "$KANBAN_ROOT")"
```

The helper always returns a valid name (`claude` or `codex`) and exits zero.
It reads `kanban.cfg` through one `ini_parser.sh` load scope (one `awk`, or none when the
caller already holds a scope on the file), strips whitespace and lowercases the value with
shell builtins, and ends in a `case` statement. It starts no other program, because every
wake script calls it on every cron tick.

`show-queues.sh` prints `Active provider: <name>` as its first output line so the operator
can verify the current setting at a glance without opening a file.

### Switching providers

The recommended path is the convenience wrapper:

```bash
$KANBAN_ROOT/scripts/switch-provider.sh --provider codex
```

The wrapper validates the provider name, refuses to switch to any provider whose CLI
binary is not in `PATH` (loud error, non-zero exit), rewrites the `[providers] active` key
in place (preserving comments and unrelated keys), and prints a confirmation showing the
old and new values along with the file it wrote to and the CLI binary it confirmed. The
change takes effect on each agent's next wake: within 5 minutes on the default `small` tier.
When the CLI is on your `PATH` but not on the `PATH` the scheduled wakes run with, the switch
still happens and a `WARNING:` line names the `export PATH="<folder>:$PATH"` line to add to
`shell-env`.

Editing `kanban.cfg` by hand is also supported — set `[providers] active = codex` directly.
The hand-edit path has no CLI-presence guard, so use it when you have a specific reason to
bypass the wrapper (scripting, recovery, intentionally setting a provider with no installed
CLI to halt all work).

Switch back the same way:

```bash
$KANBAN_ROOT/scripts/switch-provider.sh --provider claude
# or edit kanban.cfg directly:
#   [providers]
#   active = claude
```

### Fast inactive-exit contract

Both provider dispatchers (`scripts/wake/claude.sh` and `scripts/wake/codex.sh`) read
`[providers] active` immediately after argument parsing, before sourcing any provider-specific
code, acquiring any flock, or reading any queue. The inactive script exits in under one second from cron-firing to process-exit.

This is a hard contract. Shipped schedules call `scripts/wake-batch.sh`, which execs only the
active provider's wake script, so the inactive-exit path is reached when an inactive
provider's wake script is invoked directly: by an operator, or from an older crontab that
still carries one row per provider. Its cheapness is what keeps those firings from consuming
real machine resources. If a future provider adds a long initialization step before the
active-provider check, that contract has been broken and the change needs to be moved later
in the wake script.

Verifying the contract is straightforward when needed:

```bash
$KANBAN_ROOT/scripts/switch-provider.sh --provider claude
time $KANBAN_ROOT/scripts/wake/codex.sh --agent=pm   # should report < 1.0 second
```

### What happens to an in-flight task on switch

The wake scripts read `[providers] active` once per firing, not per task within a firing. A
task already in `WORKING` state at the moment the value is switched runs to completion under
the original provider; the switch takes effect on the next cron tick. Operators who need a
hard stop should set `HALT` first, wait for the chain to drain, then switch.

### Calibration is iterative, not gating

Role files are written in plain English and depend on the LLM's interpretation. Switching
providers may surface subtle behavioral differences — a role that ships cleanly under
Claude may produce slightly different output under Codex. Treat those differences as
follow-up work: file calibration bugs as they appear and fix them in later patch RCs that
adjust role-file prompts. A calibration difference is not a reason to hold back a provider
switch.

### Every setting, on every provider

Every `[providers]` setting and every per-role model or effort setting
states, for each provider, the native option it maps to or that the provider
has no equivalent. A provider that cannot honour a setting reports it in the
wake log; it never ignores the setting silently. A new provider adds its
column to this table before it ships.

| Setting | `claude` | `codex` |
|---|---|---|
| `active` | Runs `scripts/wake/claude.sh`. | Runs `scripts/wake/codex.sh`. |
| `available` | Agent files and skills go to `$CLAUDE_CONFIG_DIR/agents/` and `skills/` (default `~/.claude/`). | The same, under `$CODEX_HOME/` (default `~/.codex/`). |
| `ai_auth_mode` | Exported as `AI_AUTH_MODE` before `secrets` is sourced, so `secrets` can branch on it. With `oauth`, a set `ANTHROPIC_API_KEY` gets one WARNING line. | Exported the same way; with `oauth`, a set `OPENAI_API_KEY` gets the WARNING. The CLI reads its own login (`~/.codex/auth.json`), so changing mode means `codex logout`, then `codex login`. |
| `llm_thinking_enabled = false` | `--thinking disabled` on every dispatch. | No switch turns reasoning off. Maps to the options that keep reasoning content out of the response, `-c model_reasoning_summary=none -c hide_agent_reasoning=true`, on every dispatch and model preflight; the wake log says so in one line per batch. |
| `prompt_files` | The wrapper session gets a one-line hand-over naming the prompt files ("How a dispatch delivers its prompt"). | The CLI reads the joined prompt files on stdin (`-`). |
| `stack_in_system_prompt = true` | `--append-subagent-system-prompt-file` with the governance stack. | No equivalent: ignored, with one wake log line per batch saying so. |
| `llm_effort`, `PGAI_<ROLE>_EFFORT` | `--effort <value>`. | `-c model_reasoning_effort=<value>`. |
| `[models.<provider>]`, `PGAI_<ROLE>_MODEL` | `--model <id>`, from `[models.claude]`. | `-m <id>`, from `[models.codex]`. |
| `[models.<provider>] summary` | `--model <id>` on each `project-summary.sh --llm` call, from `[models.claude] summary`, else that section's `default`. | `-m <id>`, from `[models.codex] summary`, else that section's `default`. |

With `llm_thinking_enabled` `true` or absent and `stack_in_system_prompt`
`false`, neither key adds anything to either provider's command. An absent
`llm_effort` passes no effort option, and an empty model key lets the CLI pick
its own default. The full comments are in
[`kanban.cfg_example`](../kanban.cfg_example), `[providers]` and
`[models.<provider>]`.

### Proxy compatibility: llm_thinking_enabled

Some deployments route provider traffic through older HTTP proxies that
reject responses carrying extended-thinking (reasoning) content; every agent
invocation then fails outright. Set `[providers] llm_thinking_enabled = false`
in `kanban.cfg` on such deployments:

- **claude** passes `--thinking disabled` on every dispatch.
- **codex** has no switch that turns reasoning off (`model_reasoning_effort`
  takes levels only), so it passes
  `-c model_reasoning_summary=none -c hide_agent_reasoning=true` on every
  dispatch and model preflight, which keeps reasoning content out of the
  response. The first call of a wake batch logs one line naming the key and
  that mapping.

The default is `true`, and modern deployments should leave it; an absent key
reads as `true`, and so does an empty value. Only `true` and `false` are
accepted: any other value (`on`, `yes`, `True`) is refused at config load with
`config_loader.providers.not_a_boolean`, naming the key, the value and the
file, with a `sed` that sets it to `true`, and the wake stops until it is
fixed.

### Checking a provider: `provider-status.sh`

`scripts/provider-status.sh` shows each provider in `[providers] available`
as a wake sees it, the active one marked `*`:

```bash
"$KANBAN_ROOT/scripts/provider-status.sh"          # one block per provider
"$KANBAN_ROOT/scripts/provider-status.sh" --json   # the same, as one object
```

Each block gives the CLI's path and version (or `not installed`), the login
state and method (or, for a key-based Codex provider, its key variable), the
model and effort a dispatch would use (the section default plus each role
that differs), and the agent sessions of that provider running now, with role
and task ID.

After the blocks, one `scheduler:` line states which scheduler drives the
root — `crontab`, `bundled scheduler` or `none configured` — and, for the
bundled scheduler, `running (pid N)` or `not running`, with the age of its
last `fired` line in `logs/pseudocron.log` when there is one. A scheduler that
is not set up or not running, or a bundled scheduler running in a process whose
environment this host cannot read, is a state of the root, not a fault: when it
leaves the scheduled wakes' `PATH` unread, a `note:` line says each tool was
judged on the caller's `PATH` only. A `warning:` line is printed only for a
fault, such as the root's `shell-env` failing to apply.

It asks in the wake's environment: `shell-env`, `claude-env` and `secrets`
are loaded first, by the code the wake uses, so a token exported from
`secrets` counts as it does for a dispatch. The login comes from the CLI's
own status command (`claude auth status`, `codex login status`) and only the
state and method are printed, never an account, email address or credential.
When that environment cannot be loaded — a syntax error in `claude-env` or
`secrets`, or the script that loads it not finishing in time — no CLI is
looked for: each block reads `tool: unknown (the wake environment could not
be loaded)` and `login: unknown`, and one `warning:` line says why (for a
syntax error the refusal's error key, message and remedy, never a line of the
file). `--json` and `GET /providers` carry `tool_state` — `found`, `missing`
(`not installed`) or `unknown` — beside `installed`, which is `true` for
`found` alone.
When every wake refuses to start on a `kanban.cfg` setting, one more
`warning:` line names the refusal and its remedy, as `why.sh` does; the
first line and the exit code still answer for the providers alone.

**A key-based Codex provider** has no Codex login. When the Codex
configuration file a wake reads (`$CODEX_HOME/config.toml`, else
`~/.codex/config.toml`) has a top-level `model_provider` naming a
`[model_providers.<id>]` table with a non-empty `env_key`, the login state is
`key-provider` and `codex login status` is not asked. The provider is ready
when its CLI is installed and on the scheduler's PATH and the variable
`env_key` names is set and non-empty in the wake's environment; the line
reads `key provider (<VARIABLE> set)`. Unset or empty, the line names the
variable and the root's `secrets` and `claude-env` to export it in, and the
command exits 3. Only whether the variable is set is asked, never its value.
Every other setup keeps the login check: no `model_provider`, one with no
table or no `env_key`, a file that selects a profile, no file. A file that is
not valid TOML keeps it too, with one `warning:` naming the file.

It makes no model call, contacts no server and writes nothing: ready means
configured, not that the server answers. A server that refuses the key or
cannot be reached shows in the wake's own log and refusal ("When the provider
refuses a wake", below).

Exit 0 means the active provider is installed, logged in (a key-based Codex
provider: its key variable set), on the scheduler's PATH and not paused;
exit 3 means it is not (not installed, its tool unknown because the wake
environment could not be loaded, logged out, login unknown, key variable
unset or empty, not on the scheduler's PATH, or paused at its usage limit),
so the command works as a check.
`why.sh --details` carries the same facts as one line per provider, then the
`scheduler:` line, under `== providers ==`, and `GET /providers` returns the
`--json` object.

### When the provider refuses a wake

A provider that refuses a run because the login or API key is not accepted,
because it forbids the request (HTTP 403), or because it does not know the
model it was asked for refuses every later run the same way until you fix it.
The wake raises it from the first occurrence. It reads only the provider's own
error lines in the last 50 lines of the task's own part of the agent log
(from its dispatch's start offset on), never the agent's prose or an earlier
task's output,
and classes them against `config/provider-error-signatures.txt`; a `refusal`
labelled `auth`, `forbidden` or `model_not_found` raises the notice. A
`billing` line outranks it, and the `usage_limit` label is handled by the
provider pause instead.

What you see:

- **Wake log** — one `WARNING` line naming the provider, the label, the
  matched provider line and the remedy:
  `task <TASK-ID> WARNING: provider <provider> refused the run (<label>): <line> -- remedy: <remedy>`.
- **Operator inbox** — one entry in the project naming the same refusal and
  remedy. While it is open, later refusals of the same provider and label add
  nothing: one entry, not one per wake or per task. Close it with the
  `inbox.sh --project <name> close --id` command the entry prints once the
  remedy is done.
- **`why.sh --project <name>`** — the cause also names the refusal (provider,
  label, task, time, provider line and remedy), and the remedy begins with
  fixing the refusal first. The verdict word and exit code do not change. It
  stays for as long as the newest wake of the project that ran an agent ended
  in the refusal; the next wake whose agent runs clears it.
- **The task's `## Summary`** — a `[wake] Provider refusal:` note naming the
  provider, label, line, remedy and inbox entry, so the task card shows why
  the task did not run. A later refusal of the same provider and label
  replaces it, so the Summary holds one per provider and label.

The task itself is handled as before: a zero-progress cycle, requeued below
the cap `[wake] zero_progress_cap` sets and blocked at it. Retry counting does
not change.

The remedy for each label:

| Label | Means | Remedy |
|---|---|---|
| `auth` | The login or API key is not accepted. | Run `scripts/provider-status.sh` to see the provider's login state, then log in to the provider again or correct the API key in the kanban root's `secrets` file. |
| `model_not_found` | The provider does not accept the model the wake asked for. | The remedy prints the model and role the wake used. Set that role's model in `kanban.cfg` `[models.<provider>]` (or the `PGAI_<ROLE>_MODEL` override) to a model the provider accepts, then check it with `scripts/provider-status.sh`. |
| `forbidden` | The provider answered 403 (`forbidden`, `permission_error`): the model is not one the login or key may use, or the login or key lacks access. | The remedy prints the model and role the wake used. Either set that role's model in `kanban.cfg` `[models.<provider>]` (or `PGAI_<ROLE>_MODEL`) to one the login or key may use, or give the login or key access to that model (or log in with an account that has it), then check it with `scripts/provider-status.sh`. |

### Redeploying agent files: `install-agents.sh`

The provider agent files (`~/.claude/agents/*.md`, `~/.codex/agents/*.md`)
are deployed from `$KANBAN_ROOT/subagents/`, which `install.sh` and
`upgrade.sh` stage for the installed version. When a provider's home has lost
them, for example after it was recreated to repair a login,
`scripts/install-agents.sh` puts the installed version's files back without
touching anything else:

```bash
"$KANBAN_ROOT/scripts/install-agents.sh" --list               # new, same or changed, per provider
"$KANBAN_ROOT/scripts/install-agents.sh" --dry-run            # the deploy plan; writes nothing
"$KANBAN_ROOT/scripts/install-agents.sh" --provider codex     # deploy to one provider
"$KANBAN_ROOT/scripts/install-agents.sh" --force              # also overwrite changed files
```

A new file is copied; a changed one is kept and reported (exit 3) unless
`--force` is given. It never prompts. A deploy skips a provider whose CLI is
not on `PATH`, with a warning. The deploy is the one `install.sh` and
`upgrade.sh` run for `--add-claude-agents` and `--add-codex-agents`, and it
keeps the same record of installed files (`$KANBAN_ROOT/.installed-subagents`):
a recorded file the manifest no longer names is removed. `upgrade.sh` refuses a request for the version already
installed; when that request carries an `--add-*-agents` flag, the refusal
names this command. `GET /agents` returns the `--list --json` object.

## Reasoning-Effort Controls

Both first-class providers expose a reasoning-effort knob that trades tokens (and latency) for depth of deliberation. The kanban surfaces it through the standard config pattern: one global cfg key, per-role env overrides that mirror the model mechanism, and an absent-means-default contract. The controls are deliberately simple — there is no per-role/per-provider matrix in cfg and no automatic escalation ladder.

### The global key: `[providers] llm_effort`

`kanban.cfg` `[providers] llm_effort` sets the reasoning effort for every agent invocation. When set, the framework translates the value into each lane's native flag: the Claude lane passes `--effort <value>` and the Codex lane passes `model_reasoning_effort`. The key ships commented out in the example config.

The absent-means-default contract is the important part. When `llm_effort` is unset, empty, or commented out, the framework passes **no effort flag at all** — each provider falls through to its own vendor default, and behavior is byte-identical to a kanban that never knew the key existed. You lose nothing by leaving it alone.

**Valid values depend on the active provider.** Each provider declares its own list in its lib (`PROVIDER_EFFORT_VALUES` in `scripts/lib/provider_<name>.sh`), and the value is validated against the active provider's list at config load. Both first-class providers declare one:

| Provider | Accepted `llm_effort` values |
|----------|------------------------------|
| `claude` | `low`, `medium`, `high`, `xhigh`, `max` |
| `codex`  | `minimal`, `low`, `medium`, `high`, `xhigh` |

The lists differ: `minimal` is Codex-only and `max` is Claude-only. A value the active provider does not accept fails config load loud, with no silent fallback and before any provider CLI is invoked. The dual-channel refusal `config_loader.providers.invalid_effort` names the key that supplied the value (`[providers] llm_effort`, or the `PGAI_<ROLE>_EFFORT` variable below), the value, the provider and its valid list. Its remedy is runnable. For the cfg key it is a `sed` that rewrites `llm_effort` to a level the provider accepts. For the env variable it is `unset` of that variable, or an `export` of an accepted level. A typo therefore surfaces at once, instead of running a whole cycle at the wrong effort or failing at dispatch. After switching providers, check that the configured value is still on the new provider's list.

**A provider that declares no list is not validated.** When the active provider has no `scripts/lib/provider_<name>.sh`, or its lib has no `PROVIDER_EFFORT_VALUES` line (a test-only stub provider, for example), there is no list to check the value against, so config load does not refuse it. The value passes through unchanged and is exported as `PGAI_<ROLE>_EFFORT` like any other. Each resolution prints one line on stderr, so a single `llm_effort` value prints one line per role at config load:

```
config_loader: provider '<name>' declares no reasoning-effort levels (no PROVIDER_EFFORT_VALUES in provider_<name>.sh); <source> value '<value>' is passed through unvalidated.
```

`<source>` is `[providers] llm_effort`, or the `PGAI_<ROLE>_EFFORT` variable when an exported override supplied the value; the same pass-through applies to both. The refusal above happens only for a provider that declares a list.

### Per-role override: `PGAI_<ROLE>_EFFORT`

Effort is overridable per role through the `PGAI_<ROLE>_EFFORT` environment variable, resolved exactly like `PGAI_<ROLE>_MODEL`: same precedence tier, same narration line naming the winning source. **The env override beats the cfg key.** When `PGAI_WRITER_EFFORT` is set, it wins over `[providers] llm_effort` for the WRITER lane, and the wake narration records which source supplied the value in force.

This is the token-optimization lever. A role whose output does not benefit from deep deliberation — WRITER on a routine doc edit, say — can run at `low` while the rest of the chain stays at the global setting, trimming token spend without a global change. The effort in force is also recorded on the per-task cost line, so effort experiments are readable in the existing cost report (see "Tracking Token Costs").

### Vendor-default asymmetry

The providers do not default to the same effort, and the difference is large enough to matter when you compare them:

| Provider | Vendor default |
|----------|----------------|
| Anthropic (Claude) | high |
| OpenAI (Codex) | medium |

If you are benchmarking one provider against another — cost, latency, or output quality — set `llm_effort` explicitly on both lanes so the comparison is not silently confounded by mismatched defaults. Leaving the key absent means each lane runs at its own vendor default, which is correct for normal operation but not for an apples-to-apples comparison.

Supported effort values vary by provider, and within a provider by model. Config load enforces the provider's own list (above). A level on that list can still be one a particular model does not support, so check the target model's documentation before setting a value outside the common low/medium/high range.

### Deprecation caution: no legacy thinking params

Do **not** attempt to steer reasoning by passing legacy `budget_tokens`-style thinking parameters to current models. That older token-budget interface is deprecated; current models expect the effort control described here. Sending legacy thinking params to a current model is unsupported and will not do what you intend — use `llm_effort` (or `PGAI_<ROLE>_EFFORT`) and let the framework emit the correct flag for each lane.

## PM Mode Control

The autonomous scan described above can be toggled between two modes via the `PGAI_KANBAN_PM_MODE` environment variable.

### Modes

| Mode | Behavior |
|---|---|
| `automatic` | Default. When PM's backlog is empty, the wake script runs the autonomous scan — scanning `projects/<name>/priority/` for priority items and `requirements/` for eligible briefs, and creating PM self-tickets. This is the fully autonomous pipeline. |
| `manual` | The autonomous scan is disabled. PM still processes tickets already in `pm_backlog.md` normally — it just does not create new ones from requirements docs on its own. |

### Default behavior

When `PGAI_KANBAN_PM_MODE` is unset, the system defaults to `automatic`. This preserves autonomous behavior for installations that do not set the variable.

### How it works

The wake script checks PM mode after PM finishes processing its backlog. The actual guard is:

```bash
if [[ "$AGENT" == "pm" && "$STOP_REASON" == *"no more BACKLOG tasks"* && "${PGAI_KANBAN_PM_MODE:-automatic}" != "manual" ]]; then
```

When mode is `manual`, the wake script skips the autonomous scan entirely and exits cleanly. All other PM behavior — processing tickets from `pm_backlog.md`, pre-flight checks, decomposition — is unaffected.


### How to set it

Each of these reaches a cron-run wake. Where more than one is set, the order in [Settings files and the order they win](#settings-files-and-the-order-they-win) decides.

- **`kanban.cfg`** `[chain] pm_mode` — recommended for a lasting setting.
- **The crontab** — a `PGAI_KANBAN_PM_MODE=manual` variable line, for per-schedule control (see "Crontab convention" below).
- **`~/.config/pgai-kanban.cfg`** — `PGAI_KANBAN_PM_MODE=manual` there, for every install this user runs; the wake's log names the file when it is read.

A shell profile such as `~/.bashrc` does not reach a cron-run wake, and the wake does not source `<root>/env`.

### Crontab convention

The recommended crontab has one entry per agent, each running `scripts/wake-batch.sh`.
That script reads `kanban.cfg` `[providers] active` on every firing that passes the global HALT test and dispatches to the
active provider's wake script itself, so switching providers needs no crontab edit (see
"Provider Switch" above). Each firing starts at most one guarded batch per project; "Cron and Wake
Cadence" above covers the fan-out, the pre-checks and the guard.

The annotated pattern, `team/templates/install/crontab.example`, is the `medium` tier: it
fires each agent every 2 minutes with a sub-minute stagger so agents in the same 2-minute
window do not collide. A default install gets the `small` tier instead, every 5 minutes.
PM, CM, and TESTER fire on even minutes; CODER and WRITER fire on odd minutes.  Operators
can swap the even/odd assignment if preferred.

```cron
PGAI_AGENT_KANBAN_ROOT_PATH=/home/<user>/pgai_agent_kanban
PATH=/path/to/python3.12:/path/to/claude:/path/to/codex:/usr/local/bin:/usr/bin:/bin

# --- Even-minute agents (pm, cm, tester) ---
*/2 * * * * $PGAI_AGENT_KANBAN_ROOT_PATH/scripts/wake-batch.sh --agent=pm     --sleep=0  >> $PGAI_AGENT_KANBAN_ROOT_PATH/logs/cron-pm.log 2>&1
*/2 * * * * $PGAI_AGENT_KANBAN_ROOT_PATH/scripts/wake-batch.sh --agent=cm     --sleep=21 >> $PGAI_AGENT_KANBAN_ROOT_PATH/logs/cron-cm.log 2>&1
*/2 * * * * $PGAI_AGENT_KANBAN_ROOT_PATH/scripts/wake-batch.sh --agent=tester --sleep=42 >> $PGAI_AGENT_KANBAN_ROOT_PATH/logs/cron-tester.log 2>&1

# --- Odd-minute agents (coder, writer) ---
1-59/2 * * * * $PGAI_AGENT_KANBAN_ROOT_PATH/scripts/wake-batch.sh --agent=coder  --sleep=0  >> $PGAI_AGENT_KANBAN_ROOT_PATH/logs/cron-coder.log 2>&1
1-59/2 * * * * $PGAI_AGENT_KANBAN_ROOT_PATH/scripts/wake-batch.sh --agent=writer --sleep=21 >> $PGAI_AGENT_KANBAN_ROOT_PATH/logs/cron-writer.log 2>&1

# --- OVERWATCH Tier-1 sweep (hourly at :30) ---
# Deterministic bash sweep across every registered project. Zero LLM cost.
# The :30 minute slot puts the sweep off-beat from every 2-minute agent tick,
# so it never collides with an agent wake.
30 * * * * $PGAI_AGENT_KANBAN_ROOT_PATH/scripts/overwatch-sweep.sh >> $PGAI_AGENT_KANBAN_ROOT_PATH/logs/cron-overwatch-sweep.log 2>&1
```

The overwatch line is OVERWATCH's whole schedule: one hourly sweep at the :30 mark, off the agent slots. `overwatch-sweep.sh` is provider-independent and calls no model, so it does not follow the provider-dispatch pattern above. There is no daily OVERWATCH wake. An older crontab that still carries a `wake-batch.sh` line for the overwatch agent loses it the next time `install-crontab.sh` rewrites the managed lines; until then that line runs plain block triage and the resolution stage, and dispatches nothing.

The on-BLOCK nudge is the event-driven complement to the hourly line. When a wake chain blocks a task, it releases the project's repo lock and then starts `overwatch-sweep.sh --only block-triage --lock-wait 60` in the background, so a fresh block is decided within seconds rather than at the next :30 tick. The nudge is fire-and-forget: its exit status is ignored, so it adds no failure mode to the block path. A chain nudges at most once, OVERWATCH never nudges itself, and each project's firing lock keeps two firings from acting on one project at once. Its output goes to `logs/overwatch-trigger.log`.

The `--sleep=N` parameter delays the script N seconds after cron fires but before acquiring
the work-queue lock, creating sub-minute stagger without cron fractions.  The legacy
positional form (`wake-batch.sh pm`) still works but emits a deprecation warning; switch
to `--agent=` at your next crontab edit.

To install or update the crontab automatically, run `team/scripts/install-crontab.sh`.
That script renders the tier template you choose (`team/templates/install/crontab-small.example`,
`crontab-medium.example` or `crontab-large.example`; the medium tier carries the schedule
above), substituting the live kanban root, the directory holding the 3.12+ python3
on its own PATH (left out, with a warning, when it finds none) and the directory
holding the claude CLI.

While you are stabilizing a new install, you may also wish to include `PGAI_KANBAN_PM_MODE=manual` at
the top of the crontab to disable the autonomous scan.  Switch
to `automatic` (or simply remove the override) after three clean autonomous RCs ship without manual
intervention.

## Defensive install.sh Behavior

`install.sh` touches operator state outside `$KANBAN_ROOT` — the user's crontab and
per-provider role-file directories (`~/.claude/agents/`, `~/.codex/agents/`). Every such
write is prompt-protected and backed up. The script has no code path that silently
overwrites operator state. `install.sh` is the fresh-install path only: it refuses an
existing install and refuses `--upgrade` by name, and `upgrade.sh` upgrades an existing
install.

The prompt-and-backup contract described below protects against upgrades that silently
overwrite the operator's live crontab or role-file directories.

### Invocation modes

```
./install.sh                       # interactive install (prompts on every overwrite)
./install.sh v2.1.0                # lay down a released tag's tree instead of this checkout
./install.sh --dry-run             # report what would happen, write nothing
./install.sh --force               # overwrite without prompts; also bypasses the existing-install guard
./install.sh --wake-tier medium    # select the wake cadence tier: small, medium, large or none
```

These are the flags the usage banner of `install.sh --help` lists; its options list
names the rest (`--add-claude-agents`, `--no-system-cron`, `--stamp-version` and others).
`./install.sh --upgrade` exits 1 with "--upgrade is not supported by install.sh." and
points at `upgrade.sh`.

`--dry-run` reports every prompt and every write that would occur and exits without
modifying anything. Safe to run before any upgrade to preview the changes.

### Crontab handling

`install.sh` examines the operator's current crontab before doing anything and dispatches
on three states:

| Current state | Prompt | Default |
|---|---|---|
| No crontab present | "Install PGAI Kanban crontab now? [Y/n]" | Y (convenience for fresh installs) |
| Crontab with PGAI entries | "Update the kanban-managed lines? [y/N]" | N (conservative; upgrade-in-place is opt-in) |
| Crontab with non-PGAI entries only | "Add the kanban-managed lines (your other lines are kept)? [y/N]" | N (conservative; a yes keeps your lines and appends the managed block) |

With an explicit tier (`--wake-tier`) there is no prompt and the crontab is merged. A yes
to either prompt for an existing crontab, each of which first says how many other lines
are kept and which lines would be dropped, applies the same merge. None of the three replaces the crontab
wholesale: only the kanban-managed lines are rewritten — the marked block, and outside it
any job that runs a script of this root a template schedules, or a `wake*.sh` of it, whatever
its schedule, arguments or log file — and every other line is kept, including an operator job
that only names the root (one logging under `logs/`, say). The
block is rewritten where it was, so a job below it keeps the `PATH=` the block sets; a
crontab with no managed line (non-PGAI entries only) keeps all of its lines and gets the
block appended at the end. An opt-in template line you uncommented stays enabled, and each
line dropped is listed with the backup path.

Before any modification, the existing crontab is written to
`$HOME/.crontab.before-install-YYYYMMDD-HHMMSS.bak`; when a backup already has that name, the
next free second is used, so no backup is written over. The backup is created **before** the
new crontab is installed, so a mid-flight failure leaves the original untouched and
recoverable via `crontab $HOME/.crontab.before-install-*.bak`.

An update that changes no line writes neither the crontab nor a backup and says the crontab
is unchanged. An unchanged crontab writes no new backup: when the current crontab is byte-identical to
the newest backup, that backup already holds it and the run names it as the backup. After the backup
step only the newest `[install] crontab_backups_keep` backups are kept (default `10`) and
older ones are deleted; a backup you renamed by hand is never touched. A value that is not
a whole number of 1 or more is refused (`safe_overwrite.invalid_crontab_backups_keep`)
before anything is written or deleted, a first install included, and the crontab is left unchanged.

After the install attempt completes, a sanity check runs: if the active crontab is empty
or absent, `install.sh` prints a loud warning and recovery instructions. An empty crontab
is the failure signature of the original incident, so it is now an explicit checked
condition.

When the operator declines the no-crontab prompt, `install.sh` prints the manual install
command and continues; declining either prompt for an existing crontab prints "Crontab
unchanged." and leaves it as it was. Without the kanban-managed lines the wake schedule
will not fire until the operator installs them; no silent partial install occurs.

### Role-file handling (multi-provider)

The role files under `roles/` are shared by every provider and are not deployed per provider.
What `install.sh` deploys per provider is the agent definitions under `subagents/` (the names
in `subagents/MANIFEST.txt`), and only for a provider whose flag is passed:

- `--add-claude-agents` deploys them to `$CLAUDE_CONFIG_DIR/agents/` (default `~/.claude/agents/`)
- `--add-codex-agents` deploys them to `$CODEX_HOME/agents/` (default `~/.codex/agents/`)

Without either flag the installer writes nothing under any agents directory. A flag deploys
its provider whatever `kanban.cfg`'s `[providers] available` lists; when the list does not
name the provider, the install prints a notice and deploys it anyway. A provider whose CLI
binary is missing on `PATH` is skipped with a warning — not silently ignored, and not treated
as an error.

For each flagged provider, three checks happen per agent definition:

1. **Target does not exist** — prompt "Install `<target>`? [Y/n]", default Y.
2. **Target exists, identical to source** — silent no-op via `cmp -s` (no prompt).
3. **Target exists, differs from source** — show existing size and modification time,
   prompt "Overwrite `<target>`? [y/N]", default N.

When the operator agrees to overwrite, the existing file is copied to
`$HOME/.<NAME>.md.before-install-YYYYMMDD-HHMMSS.bak` before the new file is written. Decline
prints the manual `cp` command and skips that file; other files and other providers continue
to be processed independently. `--force` copies every file without prompting.

If the provider's agents directory does not exist on disk, `install.sh` creates it with
`mkdir -p`; a directory it cannot create stops the install with an error naming the path.

To put the installed version's agent files back without an install or upgrade, run
`scripts/install-agents.sh` ("Redeploying agent files" under "Provider Switch"); it never
prompts and keeps a changed file unless given `--force`.

### Backup file naming and recovery

All backups are placed in predictable locations with timestamp-based names so operators can
find them with shell globs:

| Backup of | Path |
|---|---|
| Operator crontab | `$HOME/.crontab.before-install-YYYYMMDD-HHMMSS.bak` |
| `pseudocron.cfg` | `$HOME/.pseudocron.cfg.before-install-YYYYMMDD-HHMMSS.bak` |
| Provider agent definition | `$HOME/.<NAME>.md.before-install-YYYYMMDD-HHMMSS.bak` |
| Kanban root, before an upgrade | `$HOME/pgai-kanban-backup-YYYYMMDD-HHMMSS.tar.gz` (mode 600; includes `secrets`) |

`upgrade.sh` writes the pre-upgrade tarball before it deposits anything; `upgrade.sh --no-backup` skips it, leaving no tarball to restore from. Once an upgrade has stamped `VERSION`, it keeps only the newest `[install] upgrade_backups_keep` (default `3`) tarballs of this root and deletes the older ones; a failed upgrade prunes none, and another root's tarballs and copies renamed by hand are never touched. A run that ends before its deposit starts (a refused version, a failed probe or `tar`) has changed nothing and removes the tarball it made, saying so in one line; once the deposit has started, a failed run keeps it and prints the restore command. The upgrade procedure and the restore command are in `HOW_TO.md`, section 10 ("Upgrade the live install").

Examples of operator-side recovery:

```bash
# Find the crontab backups install.sh has kept (the newest crontab_backups_keep)
ls -lt $HOME/.crontab.before-install-*.bak

# Restore the most recent crontab backup
crontab "$(ls -t $HOME/.crontab.before-install-*.bak | head -1)"

# Find every agent-definition backup (every provider's land in $HOME)
ls -lt $HOME/.*.md.before-install-*.bak

# Restore a specific agent definition
cp $HOME/.writer.md.before-install-20260519-130050.bak \
   ~/.claude/agents/writer.md
```

Crontab backups are pruned to the newest `[install] crontab_backups_keep` (default `10`),
and an unchanged crontab adds none. `pseudocron.cfg` backups are pruned separately, to the
newest `[install] pseudocron_backups_keep` (default `10`), and an unchanged file adds none.
Agent-definition backups are never auto-purged: they
accumulate in `$HOME` until the operator removes them.

### Recovery when prompts are declined

Every "no" path prints the exact manual command the operator can run later to do what was
declined. Examples:

- Decline the crontab update prompt → `$KANBAN_ROOT/scripts/install-crontab.sh --wake-tier=<tier> --yes`,
  which applies the tier by the same merge without the prompt (add `--dry-run` first to
  preview the kanban block).
- Decline an agent-definition overwrite → `cp <source> <target>` for the specific file.

Declining a prompt is always safe: no partial state is left behind, no other prompts are
skipped, and the rest of the install continues. Operators can re-run `install.sh` at any
time; identical content is detected and silently skipped, so a re-run is idempotent for
files the operator already chose to install.

### Where the safety guarantees live

The prompt-and-backup primitives are implemented in `team/scripts/lib/safe_overwrite.sh`.
`install.sh` sources that library and dispatches to its functions:

- `safe_overwrite_file` — generic prompt-cmp-backup-copy for any file.
- `safe_overwrite_crontab` — three-state crontab handler.
- `backup_current_crontab` — pure backup helper used internally.
- `warn_if_empty_crontab` — post-install empty-crontab sanity check.

Other scripts that need to modify operator state outside `$KANBAN_ROOT` should source the
same library rather than reinventing the pattern. The library defines functions only and
has no top-level side effects, so it is safe to source repeatedly.

## VERSION vs VERSION_DETAIL — the deposit-time stamp split

At deposit time, `install.sh` and `upgrade.sh` stamp the deposit into two sibling files under `$KANBAN_ROOT`. `VERSION` is written from the sources listed below; `VERSION_DETAIL` is written only when the source tree is a git checkout. An `install.sh` run that left a differing shipped file or folder in place for want of a terminal writes neither: it exits `1` naming what it skipped and the `install.sh --force` command that finishes the install:

- **`VERSION`** — the operator-facing stamp, taken from the first source that applies:
  1. **The source tree's committed `VERSION` file, copied verbatim.** The committed file is the identity; no `git describe` rewrite occurs. Its content need not match the tag name — for example, a tree tagged `ai_v1.19.0` whose committed file reads `v1.19.0` installs `v1.19.0`.
  2. **Fallback, used only when the tree has no committed `VERSION`** and is a git checkout: the clean tag portion of `git describe --tags` at the deposited HEAD, with the describe suffix (`-N-gSHA`) stripped. At a tag-exact checkout the strip is a no-op; past a tag (a polish commit ahead of the last tag), the suffix is removed. Example of this fallback case: a deposit from `ai_v1.19.0-1-gab12cd3` writes `ai_v1.19.0` to `VERSION`.
  3. With neither a committed `VERSION` nor a `.git`, `VERSION` is not written.

  Every operator-facing renderer — the tmux status-bar `📝` segment, the dashboard header, any `/status` field, the `GET /health` response — reads `VERSION` directly.
- **`VERSION_DETAIL`** — the forensics sibling. Contains the full describe string plus the deposit SHA on a single line (`<full-describe>  deposit-sha=<sha>`). It is **tool-owned**: written by the deposit path, never edited by operator surfaces, and **displayed nowhere by default**. It exists so that when debugging a deploy — "which exact tree is installed on this box?" — the forensic answer is one file read away without polluting the ambient display.

  `VERSION_DETAIL` is **written only when the source tree is a git checkout**, meaning its `.git` is a directory or the pointer file of a linked `git worktree`. Without git there is no describe string or deposit SHA to record. A normal deposit from a tree with no `.git`, such as a `git archive` export, therefore writes `VERSION` alone, copied from the tree's committed file (item 3 above covers a tree with neither). It also **removes** any `VERSION_DETAIL` an earlier deposit left under `$KANBAN_ROOT`, because a file left in place would name a deposit that is no longer installed. After such a deposit, `VERSION_DETAIL` is absent, exactly as after a `--stamp-version` override (below).

The split is implemented by a single shared helper, `team/scripts/lib/version_stamp.sh` (function `stamp_version_files`). `install.sh` and `upgrade.sh` both source it; there is one implementation of the stamp write, not two.

### Why the split exists

Operator-facing surfaces render what is installed, not deposit forensics. The old single-stamp behavior wrote the raw `git describe` output — for example `ai_v1.16.1-1-gb99f668` — to `VERSION`, so every surface that read `VERSION` carried the describe suffix even when the operator only wanted to see `ai_v1.16.1`. The suffix was noise for reading and useful for debugging, and the two audiences were served by the same file. The split lets each audience read the file that suits it: `VERSION` for operators, `VERSION_DETAIL` for forensic questions.

Zero renderer changes were needed. Every surface that already read `VERSION` renders clean because `VERSION` is now clean.

### The `--stamp-version` override

The `--stamp-version <value>` flag on `install.sh` and `upgrade.sh` replaces the deposit's own identity with an explicit value. When the operator supplies one:

- `VERSION` receives the override value verbatim (explicit values are clean by definition). Neither the committed `VERSION` file nor `git describe` is consulted.
- No new `VERSION_DETAIL` is written — the override carries no forensic suffix to record.
- A `VERSION_DETAIL` an earlier deposit left under `$KANBAN_ROOT` is **removed**, not kept beside the new `VERSION`: left in place, the forensic file would name a deposit that is no longer installed. After an override deposit, `VERSION_DETAIL` is absent.

### The staged-vs-published divergence advisory

The upgrade-time divergence advisory in `upgrade.sh` is **unchanged**. When deposit runs past a released tag (a polish commit ahead of the last shipped version), the advisory still prints — the moment git exactness is surfaced remains the deposit decision, which is when it matters. The stamp split preserves the advisory: `VERSION` renders clean everywhere, `VERSION_DETAIL` records the full describe permanently, and the one-time upgrade-time advisory tells the operator right then that the deposit is past the tag. No honesty regression — the forensic truth is captured, not suppressed.

## Bootstrap Paradox

When a new version of the system ships, the build that produces and validates that version is itself running on the prior version's infrastructure. This is the bootstrap paradox: the version being built cannot yet run the build that produces it.

### Why it happens

The wake script, subagent prompts, and scripts used to execute the RC build are the ones installed on the operator's machine at build time. If a release adds improvements to the wake scripts (`wake-batch.sh` and the provider dispatchers under `scripts/wake/`), those improvements are not in effect during that release's own build cycle — the build runs using the previously installed wake scripts.

The new code ships to `main` via CM-release. The operator must then run `upgrade.sh` or `install.sh` to deploy the new version. Only builds that start after the upgrade will benefit from the new code.

### Implications for bug fixes

A bug fix included in version N will not prevent that exact bug from occurring in the build that produces version N. The first fully clean build — where the fix is in effect throughout the entire pipeline — is the build for version N+1 (or later), after the operator installs version N.

This is expected behavior. Release notes for a given version may include a "bootstrap paradox" note when a fix that ships in that version was not in effect during its own build. This is not a defect — it is an inherent property of any self-hosting release pipeline.

### Example

Suppose version N ships a fix for duplicate PM materialization. The build that produces version N still runs the installed materializer, so it can create a second copy of its own task set. Mark those duplicates WONT-DO by hand. Builds that start after the operator installs version N run the fixed materializer and do not duplicate.

### What to do when the paradox occurs

When a build produces an artifact that the fix being shipped is meant to prevent:

1. Record the occurrence in the release notes under "Known Issues" with a bootstrap paradox note.
2. Clean up the affected artifacts (e.g., mark duplicate tasks WONT-DO) as a manual step.
3. Do not block the release. The fix will be in effect for the next build cycle.
4. The TESTER verification report should note the bootstrap paradox occurrence under "Autonomous operation criterion" if any manual cleanup was required.

## Multi-Project Path Forward

This section documents the multi-project model and the single-root layout it superseded. The single-root layout is preserved as a backward-compatibility fallback so older installs continue to operate without a forced migration.

### Single-root model (legacy fallback)

In the legacy single-root layout, the kanban system operates as a single flat tree rooted at:

```
${PGAI_AGENT_KANBAN_ROOT_PATH}
```

All work artifacts live directly under this root:

```
<KANBAN_ROOT>/
  tasks/
  queues/
  artifacts/
  requirements/
  bugs/
  scripts/
  team/
  roles/
  workflows/
```

There is one task namespace, one queue namespace, and one set of artifacts. All workstreams share them.

### Multi-project model (current)

The kanban tree contains a `projects/` directory that allows multiple independent projects to coexist under a single kanban installation:

```
<KANBAN_ROOT>/
  projects/
    <project-name>/
      tasks/
      queues/
      artifacts/
      requirements/
      bugs/
  scripts/
  team/
  roles/
  workflows/
```

Each project gets its own isolated subdirectory at:

```
<KANBAN_ROOT>/projects/<project-name>/
```

Per-project directories include: `tasks/`, `queues/`, `artifacts/`, `requirements/`, and `bugs/`.

Shared infrastructure remains at the kanban root level. This includes:

- `scripts/` -- wake scripts, PM agent, materializer, upgrade tooling
- `team/` -- governance documents (SOP-core.md, DIRECTIVES.md)
- `roles/` -- role definitions
- `workflows/` -- workflow definitions

Wake scripts, the PM agent, and the materializer are project-aware. They operate on a per-project basis, accepting a project name as context.

### Why This Matters

The single-namespace model creates contention when the kanban system is used for more than one workstream. Concrete problems:

- Queue contention: tasks from unrelated workstreams compete for the same queue slots.
- Version collision: release cycles for different deliverables (e.g., the kanban system itself vs. external project work) interfere with each other.
- Artifact confusion: outputs from different workstreams share the same `artifacts/` directory with no namespace boundary.

The multi-project model eliminates these problems by giving each workstream its own isolated task/queue/artifact space while preserving shared governance and tooling at the root.

## Instruction layers

Every agent wake reads four layers of instructions, top down. Each layer holds only what is true at its level and narrows the one above it. Of the four, the project README is the one you maintain. The kanban-wide files and role files come with each release, and the chain writes the task folders itself. The agents' own statement of this stack is `OVERVIEW.md`, "How to read the kanban's instruction stack"; this section is the operator's view of it.

| Order | Layer | Files (paths under the kanban root) | Where you change it |
|---|---|---|---|
| 1 | Kanban-wide | `DIRECTIVES.md`, `OVERVIEW.md`, `SOP-core.md`, `README.md` | By upgrade only. |
| 2 | Role | `roles/<ROLE>.md` — the role the task names | By upgrade only. |
| 3 | Project | `projects/<name>/README.md`, when the project has one | By hand, at any time. The next wake reads the new version. |
| 4 | Work | The task folder's `README.md` and `status.md`, plus the requirement, bug or priority file the task names | Through the chain. PM writes each task README when it decomposes a requirement, and the working agent keeps `status.md`. You steer this layer with intake documents (`HOW_TO.md` section 5). |

Each role's wake reads layers 1 and 2 as listed in `read-order/<role>.txt`. The wake then appends the project README, and the dispatch prompt points the agent at its task folder. That prompt is specific to one dispatch: it names the task's worktree, branch and paths, and those override the task README's own fields.

**Layers 1 and 2 belong to the release.** `upgrade.sh` lays down `DIRECTIVES.md`, `OVERVIEW.md`, `SOP-core.md`, `README.md` and `roles/` from the version you upgrade to. Don't edit these files by hand. Whenever an installed file differs from the release, `upgrade.sh` either overwrites it or skips updating it, so a local edit is either lost or leaves that file behind the release. A change to a generic rule is a change to the kanban's own source (`team/` in its repository), and it reaches your install through an upgrade.

**Layer 3 belongs to you.** `create-project.sh` seeds `projects/<name>/README.md` from `templates/project/README-TEMPLATE.md`. `add-project.sh` does the same when the file is absent. After that the file is never overwritten: upgrade protects everything under `projects/`, and its template refresh skips the project README. Put only this project's facts in it: test runners and the targeted-test command, lints and checks, coding standard, contracts, and git and push settings. Generic rules never go there. What each field controls and what to write is in `docs/OPERATIONS.md`, "The project README", the next section.

**When layers conflict**, `SOP-core.md`, "Instruction Precedence", decides. `DIRECTIVES.md`, `OVERVIEW.md` and `SOP-core.md` outrank the role file, the role file outranks the project README, and the project README outranks the task README. A project README narrows what an agent does on that project; it cannot override the kanban-wide law above it.

## The project README

`projects/<name>/README.md` is the project's own page of rules for the agents. PM, CODER, WRITER, TESTER and CM read it on every task, after the role file and before the task. It tells them which commands to run, which branches to use and where release notes go. An edit counts from the next task. Upgrades never change it.

`create-project.sh` seeds it from `templates/project/README-TEMPLATE.md`, and `add-project.sh` does the same when the file is absent. Every field you fill starts as a `<...>` placeholder, and so does the project name in the heading. Replace each one with this project's facts, and keep generic rules out: those belong to `SOP-core.md` and the role files.

### Fields

Where a field repeats a `project.cfg` key, change both together.

| Field | What it controls | A good value |
|---|---|---|
| Dev tree | The local git repository the agents' worktrees are made from. | The absolute path of the clone. Repeats `dev_tree_path`: scripts and PM read `project.cfg`, the README tells the agents, and the two must say the same. |
| Branch prefix | The names of the main branch, the RC branches and the tags. | `ai_` (giving `ai_main`, `ai_rc/vX.Y.Z`, `ai_vX.Y.Z`), or `none`. Repeats `branch_prefix`: scripts and PM read `project.cfg`, the README tells the agents, and the two must say the same. |
| Remote | Whether releases leave this host. | The remote's name and the push setting, for example "`origin`; `push_to_remote = true`, CM pushes main and tags at release". Repeats `git_remote_name` and `push_to_remote`: scripts and PM read `project.cfg`, the README tells the agents, and the two must say the same. |
| Workflow | Which workflow the project's tasks follow. | `release`, `document`, `testing-only` or `feature`. Repeats `workflow_type`: scripts and PM read `project.cfg`, the README tells the agents, and the two must say the same. |
| Orientation | Where an agent learns the codebase before it starts. | One or two paths, such as the repository's own README and its design doc. |
| Targeted run (CODER/WRITER) | The test command a CODER or WRITER runs on its own change. | One command that runs only the test files it is given. Repeats `[testing] targeted_test_command`: scripts and PM read `project.cfg`, the README tells the agents, and the two must say the same. |
| Certification (TESTER) | The command whose exit code is the TESTER's verdict on the release. | One command that runs the whole suite once. Name one command per integration level (`off`, `standard`, `full`) only when the levels really run different tests. |
| Long runs (targeted, pre-merge) | How an agent runs a command that may take more than two minutes. | Keep the template's wording. Its `<n>` and `<command>` are part of the instruction, not placeholders to fill. |
| Never | What no agent may run. | Anything that costs money, needs a container engine, or touches shared state: a publish step, a paid API, a shared database. Write `nothing` when there is nothing. |
| Coding standard | The style the agents write to. | A file in the repository, or "match the existing code". |
| Pre-merge checks | The checks a CODER or WRITER runs before it merges, and whether each one blocks. | The lint or generator check, and the words "blocks" or "reports only". Repeats `[testing] pre_merge_command`: scripts and PM read `project.cfg`, the README tells the agents, and the two must say the same. |
| Contracts | Interface rules a change must keep. | API or schema versions, generated files and who regenerates them. Write `none` when there are none. |
| Release notes | Where release notes live and who writes them. | A directory and a role, for example "one file per release under `docs/releases/`, written by WRITER". |

### Run time and cost

Every command in the README is run by an agent, and every run costs wall time and tokens. These rules keep that cost down:

- **Certification runs once per release.** Its wall time is the TESTER's floor: no TESTER finishes faster than this command. When it takes over an hour, raise the three `[wake]` time bounds in `kanban.cfg` first (`HOW_TO.md`, 1.8): at the defaults the TESTER is stopped at 90 minutes.
- **Each test runs once.** Never name a second runner for tests the first already runs. A second runner over the same tests doubles the cost of every TESTER and finds nothing new.
- **The targeted command runs many times per release** — on every CODER and WRITER task, often more than once. It must run only the named files, never the whole suite.
- **The pre-merge command runs once per CODER and WRITER task.** Keep it to checks that finish in seconds or a few minutes.
- **Parallelism is the project runner's own job.** Use the runner's own worker option, for example pytest-xdist's `-n`. `kanban.cfg` `[testing] workers` serves only the kanban's own gated runners and never reaches a project's runner.
- **Every line is a token cost on every task.** The README is read again on every task, so write facts only. No history, no rationale, nothing an agent does not need.

### Verification

An unfilled placeholder leaves the agent reading `<...>` where a command should be. It then guesses a command or skips the run, and the release is verified on that guess.

`verify_project` in the `[project]` section of `project.cfg` turns on a check. It starts `true`, and a missing key or a missing `project.cfg` reads as `true`. It accepts exactly `true` or `false`: any other value (`True`, `on`, `yes`) is refused on the sweep's stderr (`project_paths.verify_project.not_a_boolean`, naming the value and the file) and reads as `true`. While it is `true`, OVERWATCH checks the README on each sweep:

- **Pass:** the README exists and holds none of the installed template's placeholders, the `# Project:` heading's name included. OVERWATCH closes any open inbox entry for it and sets `verify_project = false`. The README is not checked again. A project with neither `project.cfg` nor a legacy `PROJECT.cfg` gets no config file created: the pass writes no flag, so the README is checked again on every sweep, with no error logged.
- **Fail:** OVERWATCH opens one entry in the operator inbox naming the project and the lines that still hold a placeholder, and leaves the flag `true`. Later failing sweeps do not repeat it. Agents keep reading the README as it is; nothing waits on the check.

The check only reports. It never stops a dispatch, a merge or a release.

**To check a README again**, set `verify_project = true` in its `project.cfg` by hand; the next sweep checks it. Do this after any edit you want checked. One common case: an upgrade prints its README-template notice with a `diff -u` command (`HOW_TO.md`, "Project README template notice"). Run the diff, apply what you want of it to the README, then set the flag back to `true`.

### Worked example

A made-up project, `quillwort`: a small command-line tool with one test runner, pytest. The targeted run is pytest on the named files; certification is pytest on the whole suite, once; pre-merge is one lint. Every field is filled.

```markdown
# Project: quillwort

Layer 3 of the instruction stack: the rules that apply only when a task belongs to **this** project. Agents read it after their role file and before the task README (`OVERVIEW.md`, "How to read the kanban's instruction stack"). Keep it to this project's facts: generic procedure belongs in `SOP-core.md` and the role files, never here.

## Identity

| Setting | Value |
|---|---|
| Dev tree | `/srv/src/quillwort` (tasks run in isolated worktrees of it) |
| Branch prefix | `ai_` — `ai_main`, `ai_rc/vX.Y.Z`, tags `ai_vX.Y.Z` |
| Remote | `origin`; `push_to_remote = true`: CM pushes main and tags at release |
| Workflow | `release` |
| Orientation | `README.md` and `DESIGN.md` |

## Tests

- **Targeted run (CODER/WRITER):** `python3 -m pytest -q` followed by the test files you added or changed and those covering your change. Never the whole suite.
- **Certification (TESTER):** `python3 -m pytest -q tests/` — one runner covers every test at every integration level. Run it once.
- **Long runs (targeted, pre-merge):** a run that may pass two minutes goes through `bash "$PGAI_AGENT_KANBAN_ROOT_PATH/scripts/run-detached.sh" start --name <n> --wait --seconds 240 -- <command>`, then the same script's `wait <n> --seconds 240` until the state line no longer reads `running`, each call with a 300-second tool timeout; never one call over five minutes. The certification run is not bound by this: TESTER starts it through the same script and waits up to an hour a call (TESTER role file, Step 5a).
- **Never:** `make publish` (it uploads to the package index); any test that needs the network.

## Coding standard and checks

- **Coding standard:** `STYLE.md`
- **Pre-merge checks:** `ruff check .` — reports only: clear the findings your own diff caused and note any you leave in `## Summary` (long runs as in Tests)
- **Contracts:** `tests/golden/help.txt` holds the tool's `--help` output; a change to an option updates it in the same commit.

## Release notes

One file per release under `docs/releases/`, named for the version and written by WRITER. `CHANGELOG.md` is never edited by hand.
```

The matching `project.cfg` holds `dev_tree_path = /srv/src/quillwort`, `branch_prefix = ai_`, `git_remote_name = origin`, `push_to_remote = true`, `workflow_type = release`, `targeted_test_command = python3 -m pytest -q {files}` and `pre_merge_command = ruff check .`. Each says the same as its README field. The long-run line is the template's wording, kept as is.

## Bootstrapping a new project

The multi-project directory layout, `$PGAI_PROJECT_ROOT` resolution, per-project path table, and single-project shim are documented in `team/SOP-core.md` under "Projects Layout." This section covers the operator create-project flow and workflow-template dispatch.

New projects are added with `scripts/create-project.sh`. It bootstraps the full project skeleton, registers the project in `projects.cfg`, and writes a `project.cfg` rendered from the `project.cfg_example` template — every per-project key, each with its accepted values and default — with **permissive ceilings**: `max_patch=21`, `max_minor=13`, `max_major=0`. A freshly-created project is therefore **live** — the discovery pipeline can queue PM for any requirements doc within those ceilings on the next wake. `max_major=0` keeps major releases gated until the operator raises it.

### Canonical four-step flow

```bash
# 1. Bootstrap the project (skeleton, queues, templates, registration),
#    supplying the path-bearing fields at creation time.
"$PGAI_AGENT_KANBAN_ROOT_PATH/scripts/create-project.sh" --project <name> [--workflow-type <type>] \
  --dev-tree /absolute/path/to/local/clone \
  --git-repo git@github.com:<org>/<repo>.git

# 2. Fill in the project README (docs/OPERATIONS.md, "The project README").
$EDITOR $PGAI_AGENT_KANBAN_ROOT_PATH/projects/<name>/README.md

# 3. Release workflow only: create the chain's base branch (<prefix>main) once.
"$PGAI_AGENT_KANBAN_ROOT_PATH/scripts/init-project-git-repo.sh" --project <name>   # push_to_remote = true

# 4. Write each requirements doc outside the install, named vX.Y.Z-<slug>.md, and file it.
$EDITOR v0.1.0-first-page.md
"$PGAI_AGENT_KANBAN_ROOT_PATH/scripts/intake.sh" --project <name> v0.1.0-first-page.md
```

Nothing holds the chain back after step 1: the discovery pipeline scans the project's `bugs/`, `priority/`, and `requirements/` directories on every wake and begins decomposing anything within the ceilings. Finish steps 1–3 before step 4, because dropping a requirements doc is the act that starts work.

What to write in step 2 is in `docs/OPERATIONS.md`, "The project README", the section above. Step 3 follows `push_to_remote`. With the default `true`, the base branch must exist on origin, and `init-project-git-repo.sh` creates and pushes it. With `false`, create it locally in the dev tree instead (`git -C <dev tree> branch <prefix>main`, which starts it from the checked-out branch whatever that branch is called; `create-project.sh` prints this command) — the init script always pushes.

### Defaults written by `create-project.sh`

| Field | Default | Notes |
|---|---|---|
| `project_name` | `--project <name>` | Validated `^[a-z0-9][a-z0-9-]*$`. |
| `workflow_type` | `release` | Any registered, ready workflow type (`HOW_TO.md` section 3). |
| `git_remote_name` | `origin` | The dev tree's remote that CM's release verbs, `init-project-git-repo.sh` and the push-lag checks fetch from and push to. Blank or absent means `origin`. |
| `dev_tree_path` | *(empty)* | Set with `--dev-tree`, or edit `project.cfg` later. |
| `git_repo_url` | *(empty)* | Set with `--git-repo`, or edit `project.cfg` later. |
| `branch_prefix` | `ai_` | No flag; edit `project.cfg` to clear or change it. |
| `push_to_remote` | `true` | No flag; edit `project.cfg` for a local-only project. Accepted: `true` or `false`; any other value is refused on stderr (`push_decision.push_to_remote.not_a_boolean`) and nothing is pushed. |
| `verify_project` | `true` | No flag. OVERWATCH checks the project README on each sweep and sets it `false` once the README passes; set it back to `true` to check again ("The project README"). Accepted: `true` or `false`; any other value is refused on stderr and reads as `true`. |
| `max_patch` | `21` | Permissive. PM is queued for patch numbers up to 21. |
| `max_minor` | `13` | Permissive. PM is queued for minor numbers up to 13. |
| `max_major` | `0` | Operator gate. Raise to authorize major releases. |
| `integration_tests` | `standard` | `[testing]`: how much of the integration suite the gated run includes — `off`, `standard` or `full` (`HOW_TO.md` section 2.1). No flag; set it with `set-integration-tests.sh`. |

### Override flags

Pass any subset alongside `--project <name>`; flags are independent. Apart from `--project` and `--help`, a flag not in this table is refused as unknown.

| Flag (alias) | Effect |
|---|---|
| `--workflow-type <type>` | Override `workflow_type`. |
| `--max-patch <N>` | Override `max_patch` (non-negative integer). |
| `--max-minor <N>` | Override `max_minor` (non-negative integer). |
| `--max-major <N>` | Override `max_major` (non-negative integer). |
| `--git-remote <name>` | Override `git_remote_name`. |
| `--dev-tree <path>` (`--dev-tree-path`) | Write `dev_tree_path`. |
| `--git-repo <url>` (`--git-repo-url`) | Write `git_repo_url`. |
| `--priority <int>` | Registry priority in `projects.cfg` (default: next available). |
| `--color '#RRGGBB'` | Registry display color (default: next unused palette entry). Quote it: an unquoted `#` starts a shell comment. |
| `--no-migrate` | Skip auto-migration of a colon-legacy `projects.cfg` to INI (not recommended). |
| `--dry-run` | Print the plan, do not write. |

### Why the defaults are permissive

A fresh project should demonstrate the chain immediately: drop a brief, and the next wakes decompose, build, verify, and ship it. The 21/13 patch and minor ceilings allow that out of the box, while `max_major=0` keeps a major release an explicit operator decision.

Ceilings are operator checkpoints, not an activation switch. To hold a new project back, pass a ceiling below the version of its first requirements doc — `--max-minor 0` keeps a `v0.1.0` requirement from being queued — and raise it later with `set-version-ceiling.sh` (below). "Version Ceilings" describes exactly what each field gates.

### Path fields

`dev_tree_path` and `git_repo_url` are **per-machine** by nature: the same project lives at a different path on a laptop, a VPS, or a CI host. Supply them with the flags at creation time, or leave them out and edit `project.cfg` before the chain's first release.

- A flag's value is written verbatim. The only check is that it is non-empty.
- A `--dev-tree` path that does not exist on this host produces a warning naming the path. The value is still written and the script exits 0, because projects are often registered before their dev tree is cloned.
- An omitted flag leaves its field empty.
- When a flag and its alias are both given, the alias wins.

### Inspecting and changing the ceiling later

```bash
# Show the current patch, minor and major ceilings.
"$PGAI_AGENT_KANBAN_ROOT_PATH/scripts/set-version-ceiling.sh" --project <name> --show

# Raise the patch, minor or major ceiling.
"$PGAI_AGENT_KANBAN_ROOT_PATH/scripts/set-version-ceiling.sh" --project <name> --patch <N>
"$PGAI_AGENT_KANBAN_ROOT_PATH/scripts/set-version-ceiling.sh" --project <name> --minor <N>
"$PGAI_AGENT_KANBAN_ROOT_PATH/scripts/set-version-ceiling.sh" --project <name> --major <N>

# Lift a ceiling (no cap): writes max_patch = none / max_minor = none / max_major = none.
"$PGAI_AGENT_KANBAN_ROOT_PATH/scripts/set-version-ceiling.sh" --project <name> --no-patch
"$PGAI_AGENT_KANBAN_ROOT_PATH/scripts/set-version-ceiling.sh" --project <name> --no-minor
"$PGAI_AGENT_KANBAN_ROOT_PATH/scripts/set-version-ceiling.sh" --project <name> --no-major
```

`set-version-ceiling.sh` edits `project.cfg` in place; all other fields are preserved verbatim. `--no-patch`, `--no-minor` and `--no-major` write the explicit spelling `none` rather than deleting the line, because a deleted line does not mean "no cap": an absent ceiling is the default (21 / 13 / 0), so deleting `max_major` restores the major-release gate instead of removing it. `--show` prints each value in effect: a number, the default marked `(default)` when the key is absent (`max_minor=13 (default)`), `none`, or a malformed value marked invalid.

### Registering an existing project

`create-project.sh` aborts if `projects/<name>/` already exists. To register a project directory that's already on disk but missing from `projects.cfg`, use `team/scripts/add-project.sh` instead. When that directory has no `project.cfg` (nor a legacy `PROJECT.cfg`), add-project writes one from the same template, says so in one line, and leaves `dev_tree_path` and `git_repo_url` for you to set; an existing `project.cfg` is never touched.

### What lives where: the repository's `.pgai/` folder and the project folder

A project the kanban builds has two places for kanban-related files:

- **`.pgai/` in the project's repository** holds what helps a kanban work with that repository and is true for every install: today, hooks. A hook written once and committed is reviewed and travels with the code, the way the repository's other build and release automation does.
- **The project folder, `$KANBAN_ROOT/projects/<name>/`,** holds everything about one install running that project: its settings, its queue, its tasks, its release state, its logs and ledgers. None of it belongs in the repository, so the repository never fills with the traces of one kanban running.

| In the repository | In the project folder |
|---|---|
| `<repo>/.pgai/hooks/cm-release-pre-squash.sh` | `project.cfg`: every setting, including when deep-verify runs, the dashboard's size, version ceilings, providers, ship posture and whether in-repository hooks are allowed |
| `<repo>/.pgai/hooks/cm-release-pre-tag.sh` | Requirements, priorities and bugs: `requirements/`, `priority/`, `bugs/` |
| `<repo>/.pgai/hooks/cm-release-post-tag.sh` | Tasks and release state: `tasks/`, `release-state.md` |
| `<repo>/.pgai/hooks/deep-verify.sh` | The deep-verify ledger: `deep-verify-ledger.md` |
| | Logs, locks and metrics: `logs/`, `locks/`, `metrics/` |
| | The operator inbox: `operator-inbox.md` |

Three statements hold for `.pgai/`:

- **The kanban writes nothing under `.pgai/`.** Every file there is one you committed.
- **A hook there runs only when `allow_in_repo_hooks = true`** under `[hooks]` in the project's `project.cfg`. Otherwise the resolution line reports it as found and not allowed, and it never runs.
- **A hook of the same name in the project folder wins over it.** The resolution line names the project-folder hook, and an `also found, not used` line after it names the repository copy, which does not run.

**Choosing.** Put a hook in the repository when it should be reviewed and travel with the code. Keep it in the project folder, under `hooks/`, when it belongs to this one install, or when the repository should carry no `.pgai/` folder.

**Moving a hook from the project folder into the repository:**

1. Commit it under `.pgai/hooks/` in the repository with git mode 100755.
2. Set `allow_in_repo_hooks = true` under `[hooks]` in the project's `project.cfg`.
3. Remove the project-folder copy.
4. Confirm with the resolution line: it reads `(source: in-repo` and no `also found, not used` line follows it. A release phase prints its line in the release log.

For the deep-verify hook of a project `my-app`:

```bash
# 1. In the dev tree: commit the hook with git mode 100755
mkdir -p .pgai/hooks
cp "$KANBAN_ROOT/projects/my-app/hooks/deep-verify.sh" .pgai/hooks/deep-verify.sh
git add --chmod=+x .pgai/hooks/deep-verify.sh
git commit -m "Carry the deep-verify hook in .pgai/hooks/"
git ls-files -s .pgai/hooks/deep-verify.sh        # 100755 <blob> 0  .pgai/hooks/deep-verify.sh

# 2. Under [hooks] in $KANBAN_ROOT/projects/my-app/project.cfg:
#      allow_in_repo_hooks = true

# 3. Remove the project-folder copy
rm "$KANBAN_ROOT/projects/my-app/hooks/deep-verify.sh"

# 4. Confirm: the resolution line says source: in-repo, and no "also found, not used" line follows
"$KANBAN_ROOT/scripts/deep-verify.sh" --project my-app --dry-run
```

### Workflow template dispatch

`create-project.sh` does not embed the project skeleton's templates inline. It reads them from per-workflow template directories under `templates/project/<workflow>/`. The value passed to `--workflow-type` (default `release`) selects the directory; every per-workflow file copied into the new project — templates, queue files, README files — comes from that one directory. Two files serve every workflow type and are copied from `templates/project/` itself, outside any per-workflow directory: `templates/project/README-TEMPLATE.md`, seeded as the project's `README.md`, and `templates/project/hooks/deep-verify.sh.example`, seeded as the project's `hooks/deep-verify.sh.example` — an example the deep-verify hook resolver never runs.

This is what makes new workflow types additive: a new workflow is a new directory under `templates/project/`, not a code change.

#### Directory layout

Each `templates/project/<workflow>/` directory contains the same set of files. Their roles:

| File | Role |
|---|---|
| `REQUIREMENTS-TEMPLATE.md` | Copied to `requirements/templates/REQUIREMENTS-TEMPLATE.md` in the new project, and refreshed by every install and upgrade (see "Seeded intake templates on install and upgrade" below). Defines the requirements-doc schema operators fill in. The `## Workflow Type` field in this template is pre-filled for the workflow. |
| `BUG-TEMPLATE.md` | Copied to `bugs/templates/BUG-TEMPLATE.md`, and refreshed by every install and upgrade. Schema for bug reports. |
| `PRIORITY-TEMPLATE.md` | Copied to `priority/templates/PRIORITY-TEMPLATE.md`, and refreshed by every install and upgrade. Schema for priority overrides. |
| `queue-files.list` | Drives which `tasks/queues/*.md` queue files get seeded. Colon-separated: `<filename>:<title>:<description>`. Comment lines start with `#`. |
| `README-bugs.md` | Copied to `bugs/README.md` once, at creation; never refreshed. Workflow-flavored description of the bug intake. |
| `README-priority.md` | Copied to `priority/README.md` once, at creation; never refreshed. Workflow-flavored description of the priority intake. |
| `README-requirements.md` | Copied to `requirements/README.md` once, at creation; never refreshed. Workflow-flavored description of the requirements intake. |
| `BRIEF-EXAMPLE.md` *(optional)* | If present, copied to `brief-example.md` at the project root. Used by workflows whose primary input is a long-form brief (e.g., `document`). |

#### Dispatch and error handling

`create-project.sh` resolves the template directory as `templates/project/${WORKFLOW}/`. If that directory does not exist, the script exits with:

```
ERROR: unknown workflow type <name>; available types: <space-separated list of subdirectory names>
```

The available types are derived from whatever directories are present under `templates/project/` at runtime. There is no allow-list in the script.

#### Document project vs release project (out of the box)

Both workflows produce the same directory skeleton (`tasks/`, `bugs/`, `priority/`, `requirements/`, `artifacts/`, `release-notes/`, `logs/`) and the same `project.cfg` fields. The differences operators see immediately:

| Aspect | `release` project | `document` project |
|---|---|---|
| Queue files seeded | `coder_backlog.md`, `pm_backlog.md`, `writer_backlog.md`, `tester_backlog.md`, `cm_backlog.md`, `bug_backlog.md`, `priority_backlog.md` | Same minus `coder_backlog.md` (no CODER pulls in a document chain). OVERWATCH keeps no queue |
| `REQUIREMENTS-TEMPLATE.md` `## Workflow Type` | `release` | `document` |
| `REQUIREMENTS-TEMPLATE.md` content focus | Source branch, test required, code-shipping fields | Audience, brief, outline, deliverables, voice-and-tone notes |
| `brief-example.md` at project root | not seeded | seeded — short, concrete example of the brief format WRITER expects |
| READMEs | describe the release pipeline (PM → CODER → TESTER → CM) | describe the document pipeline (PM → WRITER outline → WRITER drafts → WRITER integrate → WRITER polish → TESTER → CM) |

The `project.cfg [project] workflow_type` key is set to the value the operator passed, so downstream tooling (PM materializer, subagent dispatch) reads the correct workflow without further configuration.

#### Adding a new workflow type

Three steps:

1. Create `templates/project/<new-workflow>/` in the dev tree.
2. Populate the file set above (all required files; `BRIEF-EXAMPLE.md` if the workflow uses one). Reuse the generic `BUG-TEMPLATE.md` and `PRIORITY-TEMPLATE.md` from an existing workflow when you have no workflow-specific changes.
3. Run `install.sh` so the live install picks up the new directory.

No edits to `create-project.sh` are needed. After installation, `create-project.sh --project foo --workflow-type <new-workflow>` works immediately, and `--workflow-type bogus` continues to error with the updated list of available types.

`install.sh` copies the whole `team/templates/project/` tree into `$KANBAN_ROOT/templates/project/`, so templates added in the dev tree become available to operators on the next install.

#### Seeded intake templates on install and upgrade

**The current bug template lives in the installed tree**, at `$KANBAN_ROOT/templates/project/<workflow_type>/BUG-TEMPLATE.md`. That is `templates/project/release/` for a release project. Install and upgrade both deposit that directory from the release they lay down, so it always matches the release you are running. `PRIORITY-TEMPLATE.md` and `REQUIREMENTS-TEMPLATE.md` sit beside it. Their source in the dev tree is `team/templates/project/<workflow_type>/`.

**Each project's own copies are kept in step with it.** `upgrade.sh`, and `install.sh --force` over an existing install, refresh every registered project's three seeded intake templates after the new tree is deposited:

| Project copy | Refreshed from |
|---|---|
| `projects/<name>/bugs/templates/BUG-TEMPLATE.md` | `$KANBAN_ROOT/templates/project/<workflow_type>/BUG-TEMPLATE.md` |
| `projects/<name>/priority/templates/PRIORITY-TEMPLATE.md` | `$KANBAN_ROOT/templates/project/<workflow_type>/PRIORITY-TEMPLATE.md` |
| `projects/<name>/requirements/templates/REQUIREMENTS-TEMPLATE.md` | `$KANBAN_ROOT/templates/project/<workflow_type>/REQUIREMENTS-TEMPLATE.md` |

`<workflow_type>` is the project's `project.cfg` `[project] workflow_type`, `release` when unset. A workflow with no template directory of its own uses the `release` set, exactly as `create-project.sh` does. Filing from the project copy or from the installed template gives the same result once a refresh has run cleanly.

**What happens to each copy:**

- **Byte-identical to the installed template** — left alone; nothing is printed.
- **Missing** — seeded from the installed template.
- **Different, including a copy you edited** — the existing copy is kept beside it as `<file>.<UTC timestamp>.bak`, then overwritten with the installed template. One line names the project, the file and the backup.

**A differing copy is never skipped.** The refresh cannot tell an operator's edit from a copy seeded by an older release, and skipping would leave the stale copies the refresh exists to replace. A local customization therefore does not survive an upgrade in the live file; it survives in the backup. To keep it, re-apply it from the `.bak` after each upgrade, or propose it as a change to the shipped template so every project gets it. The `.bak` suffix keeps backups out of every `*.md` scan, so they are never read as bug, priority or requirements files. The refresh does not remove old backups; delete them when you no longer want them.

**Nothing else under `projects/` is written except the project README template snapshot,** `projects/<name>/.readme-template.md`: stored when missing, and when it differs from the installed `templates/project/README-TEMPLATE.md`, moved aside as `.readme-template.<UTC timestamp>.md`, replaced by that template, and reported in a one-line notice. What the notice means, and that the project `README.md` itself is never edited, is in `HOW_TO.md` section 10, "Project README template notice". The README copies are seeded once at creation and never refreshed, and the rest of each project's state stays protected through an upgrade. Templates are read only from the installed tree, never from a dev-tree checkout, so a template change reaches projects only once it ships and is installed.

**Reading the output.** Every line the step prints starts with `Seeded templates:`. An example, for a project with an edited bug template and no requirements template (the project name and timestamp are illustrative):

```
Seeded templates: project 'demo': refreshed bugs/templates/BUG-TEMPLATE.md from the installed release template; the previous copy differed and is kept as bugs/templates/BUG-TEMPLATE.md.20261007T234701Z.bak
Seeded templates: project 'demo': seeded missing requirements/templates/REQUIREMENTS-TEMPLATE.md from the installed release template
Seeded templates: refreshed 1 file(s) (each backed up first) and seeded 1 across 1 registered project(s).
```

The closing line also counts any project README template snapshot the run stored or moved aside. A run whose intake copies already match but which wrote a snapshot prints a notice for each project whose snapshot was moved aside (a missing snapshot is stored with no notice of its own), then a closing line counting the snapshots instead of saying nothing changed. An example, where one project's snapshot was moved aside and another's was stored (paths shortened; project name and timestamp illustrative):

```
Seeded templates: project 'alpha': the project README template changed since README.md was seeded or last checked; README.md is not changed; see the change: diff -u '.../projects/alpha/.readme-template.20261016T193148Z.md' '.../templates/project/README-TEMPLATE.md'
Seeded templates: all intake copies in 2 registered project(s) already match the installed templates; moved aside 1 changed and stored 1 missing project README template snapshot(s) (.readme-template.md).
```

Only a run that writes no intake copy and no snapshot prints a single line saying nothing changed.

**A failure never stops the install or upgrade.** A project whose directory is missing, or a copy that cannot be written, is reported on stderr and skipped while the other projects still refresh. The installer then warns and prints the command to re-run once the cause is fixed:

<!-- doc-lint: skip — pp_run_ops.sh is a module runner that takes a module name, not a command that answers --help, and this command writes into a live kanban root's registered projects -->
```bash
bash "$KANBAN_ROOT/scripts/lib/pp_run_ops.sh" pgai_agent_kanban.ops \
    refresh_seeded_templates --kanban-root="$KANBAN_ROOT"
```

Add `--dry-run` to that command to list what would change without writing anything. `install.sh --dry-run` reports the step without running it.

## Version Ceilings

Version ceilings are operator-controlled gates that prevent the discovery pipeline from queuing PM for any target version that exceeds a configured limit. They are set in `project.cfg [versioning]` and enforced exclusively by the discovery pipeline before PM is invoked — once PM is running, the ceiling no longer applies (work is already validated and in flight).

### The three ceiling fields

| Field | Applies to | Default | Semantics |
|---|---|---|---|
| `max_major` | X in vX.Y.Z | `0` | PM will not be queued for any version where X > max_major. The default keeps every major release an operator decision. |
| `max_minor` | Y in vX.Y.Z | `13` | PM will not be queued for any version where Y > max_minor. |
| `max_patch` | Z in vX.Y.Z | `21` | PM will not be queued for any version where Z > max_patch. |

All three are **independent**: each caps its own component and nothing else.

**Every project has all three ceilings.** A field that is absent or empty — or a project with no `project.cfg` at all — takes the default above. Deleting a line therefore restores its default; it never removes the cap, so deleting `max_major` puts the major-release gate back at `0`.

**`none` is the only way to remove a cap.** Write `max_minor = none` (any case) for no minor ceiling; `set-version-ceiling.sh --no-patch`, `--no-minor` and `--no-major` write exactly that. `0` is a real ceiling, not "unset": `max_patch = 0` allows only vX.Y.0.

**A malformed value blocks rather than opens.** Any value that is neither a non-negative whole number nor `none` — `max_major = O` with a letter O, say — is never read as "no ceiling". Discovery and pm-agent print one line naming the file, the key and the value, treat the project as ceiling-blocked for that run and queue nothing for it; discovery also emits the dual-channel refusal `discovery.ceiling-unreadable`. Fix the value (the refusal's remedy prints a `grep -n` command that shows every ceiling line in that project.cfg, `max_patch` included; `set-version-ceiling.sh --show` prints all three, a malformed one marked invalid) and the next run proceeds.

### How the check works

Before queuing PM for a target version `vX.Y.Z`, discovery reads `max_major`, `max_minor`, and `max_patch` from `project.cfg [versioning]` and checks all three:

```
X <= max_major   (absent: 0;  none: no check)
Y <= max_minor   (absent: 13; none: no check)
Z <= max_patch   (absent: 21; none: no check)
```

If any check fails, PM is **not** queued, the requirements file is left untouched, and discovery emits a log line:

```
[<timestamp>] discovery: PM not queued for <version>: <component> version <value> exceeds <ceiling_name>=<ceiling_value>
```

Example rejection lines:

```
[2026-05-10T22:25:01Z] discovery: PM not queued for v0.22.0: minor version 22 exceeds max_minor=21
[2026-05-10T18:15:00Z] discovery: PM not queued for v1.0.0: major version 1 exceeds max_major=0
[2026-05-10T07:39:59Z] discovery: PM not queued for v0.21.42: patch version 42 exceeds max_patch=41
```

The rejection does not error out the discovery iteration. If a lower-versioned bundle exists within the ceiling, discovery picks it up in the same run. If no eligible work remains after ceiling checks, discovery exits idle.

### Operator workflow

**To gate minor releases** (stop the chain at the current minor, allow patches):

```ini
# In project.cfg [versioning]:
max_minor = 21   # only vX.21.Z and below are queued
```

**To gate patch releases** (stop at a specific patch, useful for time-boxed milestones):

```ini
# In project.cfg [versioning]:
max_patch = 5    # only vX.Y.Z where Z <= 5 are queued
```

**To raise a ceiling** (allow the next minor):

```bash
# Edit project.cfg [versioning] directly, or use set-version-ceiling.sh
# (--patch N and --major N raise the other two the same way):
"$PGAI_AGENT_KANBAN_ROOT_PATH/scripts/set-version-ceiling.sh" --project <name> --minor 22
```

**To remove a ceiling entirely** (no cap):

```bash
"$PGAI_AGENT_KANBAN_ROOT_PATH/scripts/set-version-ceiling.sh" --project <name> --no-minor
# --no-patch and --no-major lift the other two the same way.
# Or manually: set max_minor = none in project.cfg [versioning].
# Removing or commenting out the line restores the default (13), not "no cap".
```

**To inspect current ceilings** (`--show` prints the value in effect for `max_patch`, `max_minor` and `max_major`; the `grep` prints every ceiling line as written):

```bash
"$PGAI_AGENT_KANBAN_ROOT_PATH/scripts/set-version-ceiling.sh" --project <name> --show
grep -n -E '^[[:space:]]*max_(patch|minor|major)[[:space:]]*=' "$PGAI_AGENT_KANBAN_ROOT_PATH/projects/<name>/project.cfg"
```

The discovery pipeline also logs the ceilings in effect, defaults included and any `none` left out of the line, making it easy to confirm the operator's intent in the cron log. The line comes after the HALT, pending-PM-ticket and chain-busy guards, so it appears only on a wake that goes on to scan an idle chain.

**Before you raise a ceiling, find out what spent it.** A patch ceiling reached far sooner than the project's real output explains is usually a run of discovery-generated bundles that carry no resolvable work: consecutive patch versions, one dateline across the whole run, and a `## Bundled Items` section holding pipeline narration instead of bug or priority files. Each one claimed a version slot when discovery wrote it, and each reaching PM decomposes into an empty release. `retire-empty-bundles.sh` reports that class of file without writing anything —

```bash
"$PGAI_AGENT_KANBAN_ROOT_PATH/scripts/retire-empty-bundles.sh" --project <name>            # report only
"$PGAI_AGENT_KANBAN_ROOT_PATH/scripts/retire-empty-bundles.sh" --project <name> --apply    # set ## Status: done
```

— and retiring one sets its `## Status` to `done` rather than deleting it, which takes it out of PM's eligible set and frees the version line to move again. Raising the ceiling over an uncleared run only gives the empty bundles more room to consume. The three tells above — consecutive versions, one dateline, narration where item files should be — are what separate this run from ordinary backlog, and the script's `--help` carries the authoritative eligibility rule: a bundle is retirable only when its `## Status` is neither `done` nor `running` and no line under `## Bundled Items` resolves to a file on disk. Report first, read the list, then `--apply`.

---

## Pseudocron

Pseudocron is a minimal, foreground cron-like scheduler for environments where real cron is unavailable or prohibited. It is a Python 3 script at `team/scripts/pseudocron.py` that reads a schedule file and an environment file, then fires matching jobs once per minute in a clock-aligned loop.

### When to use pseudocron

Use pseudocron **only** when real cron is not available:

- Docker containers with restricted system access where `cron` is not installed.
- Sandboxed demo environments where the operator cannot modify crontab.
- Quick local testing without polluting the system crontab.
- Environments where policy prevents automated crontab writes ("the AI is not allowed to touch crontab").

**Real cron is preferred whenever it is available.** Do not use pseudocron on production hosts where cron works normally.

### When NOT to use pseudocron

- Any host with a working crontab — use `crontab -e` instead.
- Situations requiring log rotation, job supervision, restart-on-failure, or catch-up firing for missed minutes.
- Production deployments where reliability matters — pseudocron has no restart or supervision; if it crashes, jobs stop firing silently.

### Config and env file setup

Pseudocron reads two files from `$PGAI_AGENT_KANBAN_ROOT_PATH` at startup:

| File | Purpose | Required? |
|---|---|---|
| `pseudocron.cfg` | Job schedule (minute + command, one per line) | Yes — missing file is a hard error |
| `pseudocron.env` | Environment variables injected into child processes | No — missing file is logged and skipped |

**Setup steps:**

```bash
# Copy the example files to the kanban root.
cp team/scripts/pseudocron.cfg.example "$PGAI_AGENT_KANBAN_ROOT_PATH/pseudocron.cfg"
cp team/scripts/pseudocron.env.example "$PGAI_AGENT_KANBAN_ROOT_PATH/pseudocron.env"

# Edit the schedule.
$EDITOR "$PGAI_AGENT_KANBAN_ROOT_PATH/pseudocron.cfg"

# Edit the environment (add any vars your jobs need).
$EDITOR "$PGAI_AGENT_KANBAN_ROOT_PATH/pseudocron.env"
```

**`pseudocron.cfg` format** — one job per line:

```
# Lines beginning with '#' are comments.
# Blank lines are ignored.
# Format: <minute>  <command>
#   <minute> is a literal integer 0–59 (no *, */N, ranges, or lists).
#   <command> is run via bash -c; shell metacharacters work.

5   /home/<user>/pgai_agent_kanban/scripts/wake-batch.sh --agent=pm
6   /home/<user>/pgai_agent_kanban/scripts/wake-batch.sh --agent=coder
30  curl -fsS https://example.com/health >> /tmp/health.log 2>&1
```

**`pseudocron.env` format** — bash-style variable assignments:

```bash
# export NAME=VALUE or bare NAME=VALUE; both are accepted.
# Leave PGAI_AGENT_KANBAN_ROOT_PATH out: the scheduler takes it from its
# launch environment, and the jobs inherit it from there.
export PATH=/usr/local/bin:/usr/bin:/bin
export HOME=/home/<user>
```

Values are used exactly as written; nothing is expanded. A value holding
`$NAME`, `$1`, `$$`, `${...}`, `$(...)` or a backquote outside single quotes
and not behind a backslash, or beginning with `~/` (or a bare `~`), is flagged at
start with one `WARNING` line naming the file, the line number and the
variable (`pseudocron.md` in the repository checkout, "Setup").

### How to run pseudocron

**Foreground (tmux pane — recommended):**

```bash
python3 "$PGAI_AGENT_KANBAN_ROOT_PATH/scripts/pseudocron.py"
```

**Background with log file:**

```bash
nohup python3 "$PGAI_AGENT_KANBAN_ROOT_PATH/scripts/pseudocron.py" \
    >> /tmp/pseudocron.log 2>&1 &
echo "pseudocron PID: $!"
```

While it runs, pseudocron writes every line to stderr and nothing to stdout: one fired-job line per job it fires, plus its startup, warning, error and shutdown messages. The foreground command shows them in the pane, and the background command's `2>&1` sends them to the log file. It writes no log files itself.

One scheduler runs per kanban root. A second start for the same root is refused with `pseudocron.already_running` (exit 3) before it loads or fires anything; `pseudocron.md` in the repository checkout, "Running", has the lock and the remedy.

### How to stop pseudocron

Send SIGINT (Ctrl-C in the terminal) or SIGTERM. Pseudocron prints a shutdown notice to stderr and exits with status 0. Already-running child processes are **not** killed — they complete normally.

```bash
# Kill by PID (from the background example above).
kill <PID>

# Or, if you know the process name.
pkill -f pseudocron.py
```

### Limitations

Pseudocron is intentionally minimal. The following are **not implemented** and will not be added to v1:

- Log rotation or log file management.
- Daemonization (`--daemon` flag).
- Restart-on-failure or supervision.
- Special minute values: `*`, `*/N`, ranges (`1-5`), or comma lists (`1,5,10`).
- Multi-field schedules (hour, day-of-week, month) — minute-only.
- Job timeout or kill-after-N-seconds.
- Concurrency limits per job.
- Live config reload (SIGHUP).
- Catch-up firing for missed minutes (clock-jump-forward or system-resume).
- Email-on-failure.
- Per-job environment overrides.

For any of these requirements, use real cron or a proper job scheduler (e.g., systemd timers).
