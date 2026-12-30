# Operator Commands

The command reference for running a live pgai-agent-kanban install. This is the
page a stranger uses to operate the system: what each operator script does, the
flags it takes, and when to reach for it. `HOW_TO.md`, in the repository
checkout, is the narrative manual; this page is the command surface in one place.

Paths are live-install paths (`$KANBAN_ROOT/scripts/...`). Keys are unique only
within a project, so every command that targets a task or intake item needs
both the project and `--key`. `--project` falls back to `$PGAI_PROJECT_NAME`
where that command's flag table says so; there is no environment-variable
fallback for the key.

## Before anything

Nothing needs sourcing first. Every script under `scripts/` finds its kanban
root itself — from `--kanban-root DIR`, an exported
`PGAI_AGENT_KANBAN_ROOT_PATH` or `KANBAN_ROOT`, or else the `shell-env` of the
install it lives in — and sources that root's `shell-env` and `claude-env`
before it does anything else. Every operator verb accepts `--kanban-root DIR`
anywhere on its command line, through the shared start-up
(`scripts/lib/env_bootstrap.sh`), and lists it in its `--help`.

The examples write the install's path as `$KANBAN_ROOT`. Set it once in your
shell, or type the path in its place:

```bash
export KANBAN_ROOT=~/pgai_agent_kanban    # adjust to your install path
```

The few examples that run `python3 -m` directly read the root from that
variable, so they need it exported.

---

## Shared design philosophy

The operator scripts are power tools for an operator who has already HALTed the
project when an agent might be mid-task. They assume you mean what you typed and
otherwise do exactly what they are told:

- **Assume intent.** The scripts exist so you don't open files and flip
  statuses, checkboxes, and blockers by hand.
- **Refuse only an unidentifiable target.** The one refusal common to every
  command is a key that does not resolve to a single item: not found, or
  ambiguous (zero or multiple matches). That is "cannot act — target
  undefined," not "won't act." Three commands add a data-safety refusal of
  their own: `reset` refuses a `WORKING` task because re-queuing it would race a
  live agent; `release-locks` refuses to free a lock whose recorded holder pid
  is verifiably still running, because two processes believing they hold the
  same lock is worse than a wait (`--force` overrides it); and `delete` refuses
  an item that is not in a closed state (`DONE`, `WONT-DO` or `DUPLICATE`),
  because deleting it ends its work (`--force` overrides it). Apart from those, the
  tools do not second-guess you — anything else that might be unwise gets a
  one-line warning and proceeds. You HALT first when an agent may be working;
  the scripts do not police that for you.
- **No confirmation prompts.** The command is the confirmation. (`--yes` exists
  on the wrappers for the few paths that still prompt; `--force` overrides a
  safety guard where one is documented.)
- **No cascades.** Each command touches its own artifact only. Composition is
  you running several commands deliberately.

Each command declares its **own** flag vocabulary. The scripts share the parsing
mechanism, not a single global flag set: every command accepts exactly the flags it
uses and rejects anything else with a uniform `unknown argument: --X (see <command> --help)`
line, and a flag that takes a value but was typed without one with
`--X needs a value (see <command> --help)`. `--project` typed with an empty value (`--project ""`,
`--project=`) gets that same refusal, exit 1, before anything is read or written, rather than falling
back to `PGAI_PROJECT_NAME` or every project; an empty value of any other flag is a value. Each section below lists the flags that command actually
accepts; `--help`/`-h` prints that same per-command list and exits 0 on every
wrapper.

---

## intake — drop an intake file into a project, routed by filename

`intake.sh` deposits a staged intake file — a bug, priority, or requirement you
have written or `scp`'d to `/tmp` — into the right project intake directory. It
routes by the file's **name**, copies it in, and sets mode 644. It saves you the
destination-path typing; it replaces `cp /tmp/BUG-XXXX.md projects/<p>/bugs/ &&
chmod 644 ...` with one command.

```bash
scripts/intake.sh --project my-app /tmp/BUG-0400-widget-crash.md
scripts/intake.sh --project my-app /tmp/PRIORITY-0007-faster-boot.md
scripts/intake.sh --project my-app /tmp/v0.89.0-new-dashboard.md
```

| Flag | Required | Effect |
|---|---|---|
| `--project <name>` | yes | Project the file is destined for. Falls back to `$PGAI_PROJECT_NAME`. |
| `--file <path>` or `<file>` | yes | Path to the staged intake file, given with `--file` or as the positional argument. Copied, not moved — the source is left in place. |
| `--help`/`-h` | no | Print usage and exit 0. |

**Routing** is by filename prefix (case-sensitive, mirroring the existing intake
filename conventions):

| Filename pattern | Destination |
|---|---|
| `BUG-*` | `projects/<name>/bugs/` |
| `PRIORITY-*` | `projects/<name>/priority/` |
| `vX.Y.Z-*.md` (version-prefixed) | `projects/<name>/requirements/` |

A name that routes is still refused when discovery would reject it: a
`PRIORITY-*` name must be `PRIORITY-NNNN-<slug>.md`, and a requirements name
`vX.Y.Z-<slug>.md` on a project whose workflow uses semver versions (any
`v<digit>...md` name on a label-versioned one).

**BUG-\* numbering.** A `BUG-*` draft's number is claimed atomically, with the
same claim bug filers use, so no two bugs share a number. The name must follow
the ledger filename contract — `BUG-NNNN-<slug>.md`, lower-case kebab slug, an
optional `-YYYYMMDD-` after the number — or it is refused before anything is
written. A number is taken when a live bug holds it or an archived one does — a
bug file in `archive/<name>/bugs/` under the kanban root. A free number is
deposited as named. A taken one is deposited under the next free number above
the highest taken, live or archived: the file is renamed, its
`# BUG-NNNN-<slug>` title line and `**Bug ID:**` line are rewritten to match,
and the printed `intake: deposited <path>` line names the new file.
`PRIORITY-*` and requirements files that pass the checks below are deposited as named.

**It does not check headings or the shape of the body.** It reads a body for
two checks only: a `BUG-*` draft's, to refuse one that reports the same defect
as a live bug or copies a closed one, and a requirements file's
`## Target Version`, to refuse one that names another version than the file
name. Every other content check stays with the discovery pipeline: a malformed
file still routes here, then the pipeline rejects it and, if it keeps rejecting
it, quarantines it into `projects/<name>/rejected/` (see
[Quarantined intake](#quarantined-intake)). `intake.sh` neither duplicates nor
pre-empts that.

**Refusals.** `intake.sh` refuses — copying nothing — when:

- **Unroutable name.** The filename matches none of `BUG-*`, `PRIORITY-*`, or
  `vX.Y.Z-*` and cannot be routed.
- **Not a bare file name.** The name carries `..`, a backslash, a URL-encoded
  separator or a NUL byte, whatever its prefix — exit 2,
  `intake.filename_not_bare`. The remedy renames the staged file to a bare
  example name that keeps its own prefix, so it routes to the same directory
  (`PRIORITY-0050-a%2Fb.md` becomes `PRIORITY-0050-example.md`, for example),
  and re-runs `intake.sh`.
- **Malformed BUG name.** A `BUG-*` name breaks the ledger filename contract —
  an uppercase letter or a dot in the slug, for example. The message carries
  the text discovery prints for a malformed name; the remedy renames the draft
  and re-runs `intake.sh`.
- **Malformed PRIORITY name.** A `PRIORITY-*` name breaks the same contract
  (a space in the slug, or a number shorter than four digits) — exit 2,
  `intake.priority_filename_malformed`. The remedy renames the file to a valid
  name and re-runs `intake.sh`.
- **Malformed requirements name.** A requirements name discovery would skip
  for the project's version semantics (`v1.2-bad.md` or `v1.2.3.md` on a semver
  project) — exit 2, `intake.requirements_filename_malformed`. The message names
  the shape the project needs; the remedy renames the file and re-runs
  `intake.sh`.
- **Taken or released version.** On a semver project, a requirements file whose
  version (from its name, or a dotted `## Target Version`) is at or below the
  last release, or at or below the Active RC while an RC is open
  (`intake.requirements_version_released`), or is already carried
  in the name of another file in `requirements/` or
  `archive/<name>/requirements/`, whatever its status
  (`intake.requirements_version_taken`) — exit 2. The remedy renames the file
  to the next free patch version above the last release, the Active RC and
  every held version, rewriting a dotted
  `## Target Version`, and re-runs `intake.sh`. A file whose
  `## Target Version` is `auto` or `next-patch` is not checked.
- **Target Version differs from the name.** A requirements file whose
  `## Target Version` names another version than its `vX.Y.Z-<slug>.md` name
  (`v0.3.0` in `v0.2.0-login.md`) — exit 2,
  `requirements.target_version_mismatch`. The message names both versions; the
  remedy renames the file to the version the section names (or, on a semver
  project, sets a section that is not three numbers, such as `v0.4`, to the
  name's version) and re-runs `intake.sh`. An empty section, the name's own
  version, `auto` or `next-patch` is deposited.
- **Same defect as a live bug, or a copy of a closed one.** A `BUG-*` draft
  whose body cites a live bug (`open`, `running` or `needs-operator`) as the
  defect it reports (`same defect as BUG-NNNN`, `duplicate of BUG-NNNN`,
  `recurrence of BUG-NNNN`), or whose slug differs from that bug's only by
  re-file markers (`again`, `second`, a trailing counter); or a draft that
  copies a closed bug's file with the same slug and body — exit 5,
  `intake.same_defect`. The message names that bug's ID; the remedy prints the
  `cat` of its file. The full rule is in the generated `intake` block below.
- **Existing target.** A `PRIORITY-*` or requirements file of the same name
  already exists in the destination; `intake.sh` will not clobber an in-flight
  item.

---

## reset — return tasks and intake items to a re-pickable state

`reset.sh` is the unified dispatcher for all reset paths. Mode is resolved
entirely from the `--key` — the key prefix is self-identifying:

- **Task key** (`ROLE-YYYYMMDD-NNN`, e.g. `CODER-20260611-002`) → agent-task
  reset; the role is in the prefix.
- **Intake key** → intake reset; the item type is inferred from the prefix:
  `BUG-*` → bug, `PRIORITY-*` → priority, a version or other string →
  requirement.

```bash
# Agent-task resets (key carries the role in its prefix)
scripts/reset.sh --project my-app --key PM-20260611-001
scripts/reset.sh --project my-app --key CODER-20260611-002
scripts/reset.sh --project my-app --key WRITER-20260611-005
scripts/reset.sh --project my-app --key TESTER-20260611-006
scripts/reset.sh --project my-app --key CM-20260611-008

# Throw away the work on an unmerged feature branch instead of resuming it
scripts/reset.sh --project my-app --key CODER-20260611-002 --discard-branch

# Intake resets (type inferred from key prefix)
scripts/reset.sh --project my-app --key BUG-0042
scripts/reset.sh --project my-app --key PRIORITY-0007
scripts/reset.sh --project my-app --key v0.1.2
```

| Flag | Required | Effect |
|---|---|---|
| `--project <name>` | yes | Project the item lives in. |
| `--key <key>` | yes | Task key (`ROLE-YYYYMMDD-NNN`) or intake key (`BUG-NNNN`, `PRIORITY-NNNN`, version). The prefix selects the reset mode. |
| `--keep-artifacts` | no | Agent resets only: preserve `artifacts/` (default: clear them, except a saved patch of uncommitted work in `artifacts/block-evidence/` and the journal of a plan run that never finished). |
| `--force` | no | Agent resets only: clear a stale worktree (registration and/or on-disk path left by a prior run) before resetting. Without `--force`, a detected stale worktree causes a warning with the manual removal recipe and exits 2. With `--force`, reset.sh first saves the worktree's uncommitted changes to `artifacts/block-evidence/dirty.patch` (unless `--discard-branch`), then performs the cleanup itself (git worktree remove, prune, rm -rf) narrating each step to stderr, then completes the reset. Use `--force` as the standard corpse-clearing step when a prior run left a zombie worktree. |
| `--discard-branch` | no | Agent resets only: delete the task's feature branch even when it holds unmerged commits, warning `discarding N commits at <hash>` (default: keep it and resume from it), and delete a saved patch of uncommitted work with the rest of `artifacts/`. `--force` alone never discards the branch. |
| `--help`/`-h` | no | Print usage and exit 0. |

**Agent-task reset** returns the task to freshly-materialized state:
`status.md` regenerated to `BACKLOG`, `artifacts/` cleared (`--keep-artifacts`
opts out; a saved patch of uncommitted work and the record of a stopped plan run are kept) and task `logs/` cleared, the queue marker flipped to `[ ]`, the
task's feature branch (`<branch_prefix>feature/<task-id>`) deleted if it holds
no unmerged work, and stale worktrees pruned. The README (the work definition)
and queue position are untouched. A task of any role that still has a
worktree left by an earlier run is refused by a plain reset; `--force` tears
that worktree down and then resets.
Clearing removes a link in `artifacts/` or `logs/` itself, never what it
points at, and an entry it cannot remove is one warning naming it; the reset
still completes.

**Committed work is kept by default.** When the feature branch holds commits
that no other branch, tag or remote-tracking ref reaches (the dev tree's
`HEAD` never counts, even when it is detached at them), the reset keeps the branch and the task's `logs/progress.log`, prints
the branch's tip and commit count to stderr, and appends a line to the progress
log naming the kept tip. The regenerated `status.md` carries `## Resume Mode`
`branch`, so the requeued task's next dispatch attaches the branch at its tip
and resumes from it. The rest of `logs/` and (without `--keep-artifacts`)
`artifacts/` are still cleared.

A saved patch of uncommitted work is kept the same way: every file of it in
`artifacts/block-evidence/` (`dirty.patch`, `untracked.txt`,
`dirty.patch.sha256`, and the numbered `dirty-2.patch` set a later save
writes) stays, one stderr line names each patch, and the regenerated
`status.md` names it under `## Next Recommended Step`. Everything else in
`artifacts/`, triage history included, is cleared.

The record of a PM task's plan run that stopped before its tickets were all
written is kept too: the journal `.materializing.<hash>` stays when no receipt
`.materialized.<hash>` of the same plan lies beside it, so the next plan of
that version, in this PM task or another, replaces the unstarted tickets the
run left (`team/pm-agent/README.md`, "One plan per PM task"). A receipt and
`plan.json` are cleared as before, `--discard-branch` keeps the journal, and
`--keep-artifacts` keeps everything.

**`--discard-branch`** deletes an unmerged feature branch instead, warning
`discarding N commits at <hash>` with the real count and tip, deletes a saved
patch with the rest of `artifacts/` (one line names it), and clears
`logs/` in full; the task then starts from scratch. Use it only when the work
on the branch is not wanted. `--force` alone does not discard: its
stale-worktree cleanup keeps an unmerged branch the same way.

**Stale-worktree corpse clearing:** if a prior run left a zombie worktree
(registration in `.git/worktrees/` and/or an on-disk directory), bare reset
refuses with exit 2, says how many uncommitted paths the worktree holds, and
prints the three-command removal recipe (which discards them; it also clears
an entry git has locked). Re-run with `--force` to have reset.sh clear the
corpse automatically in one call.

**A forced reset saves uncommitted work first.** Before it removes the
worktree, `--force` saves the changes nobody committed into the task's
`artifacts/block-evidence/` as `dirty.patch`, `untracked.txt` and
`dirty.patch.sha256` (an earlier save stays; the new one is numbered), and
prints the number of paths saved and the patch's path; the reset then keeps
the patch as above. Ignored files and a worktree whose creation stopped half
way are not saved, and neither is a virtual environment (a folder holding
`pyvenv.cfg`) when git tracks no file in its folder; otherwise only its
installed packages (`lib/python3.*` below it) are left out. It stops with exit
1, `reset.uncommitted_not_saved`, before it removes anything when an untracked
file is over the 5 MB save limit, a folder is a git repository of its own, or
the patch cannot be written: move the named file or folder out of the
worktree, or pass `--discard-branch`, which saves nothing and prints how many
uncommitted paths it discards. A folder git no longer reads as a worktree is named as not
saved and moved aside whole, to `<path>.leftover-<UTC time>`, with nothing in it deleted; the
output names the new place. A saved worktree is renamed to `<path>.removed` and deleted, folders
without write permission included, so a reset stopped half way and run again saves nothing twice.

**Commits on a detached HEAD are kept too.** When the worktree's HEAD is
detached and reaches commits no branch or tag holds, `--force` first puts
them on the task's feature branch (or, when that branch has moved elsewhere,
on a new `<feature-branch>-detached-<hash>` branch), prints the branch, count
and tip, and the reset resumes from the branch. `--discard-branch` keeps
nothing and prints how many such commits it discards. A detached HEAD whose
commits cannot be read stops the reset with exit 1,
`reset.detached_commits_not_kept`, before anything is removed.

**Intake reset** flips the item's `## Status` back to its open value so
discovery bundles it again; only a bug or priority key also clears its
backlog-cache marker, and a requirement key's reset touches no queue file. A
bug or priority also has a version in its `## Fixed In` emptied (the heading
stays), so the release that fixes it again records its own, and one that was
`needs-operator` has its open inbox entries closed. A requirement key
additionally clears the PM materializer's idempotence marker — without that, PM
silently skips a re-opened requirement.

Resetting a `BLOCKED` task is also how you un-gate a project early: while the
project's `BLOCKED` + Needs Human tasks are systemic -- two or more sharing one
Block Record `reason_code` blocked within `[wake] block_storm_window` seconds
back from now, or one whose `reason_code` is on `[wake] systemic_block_reasons`
-- the project dispatches no new tasks for any role but OVERWATCH. The agent
catch-all `agent_unclassified` never forms a storm, and a lone task-local block
holds only the tasks that depend on it. Every hold lifts by itself no later
than `[wake] block_hold_cap` seconds after the block that began it, and the
held wake's log line ends "not dispatching new tasks until <time>" with the
lift time. Reset the blocked tasks once their cause is fixed and dispatch
resumes at the next wake, without waiting for the cap.

**Exit codes:** `0` reset completed · `1` usage error, or a forced cleanup
that could not save the uncommitted work or left the worktree registered · `2` ambiguous key,
`WORKING`-state refusal or stale-worktree refusal without
`--force` (agent resets only) · `3` key not found · `4` `--force` aborted
because the on-disk worktree path is an active mount target (the blocking mount
is named in stderr; no partial cleanup occurs).

---

## show — print an item's content (read-only)

`show.sh` emits a task's `status.md` or `README.md`, or an intake item's file,
to stdout. It never modifies anything.

```bash
scripts/show.sh --project my-app --key CODER-20260611-002                 # status.md (example task key)
scripts/show.sh --project my-app --key CODER-20260611-002 --file readme    # README.md (example task key)
scripts/show.sh --project my-app --key BUG-0042                      # intake file
```

| Flag | Effect |
|---|---|
| `--project <name>` | Project the item lives in. Required unless `$PGAI_PROJECT_NAME` is set. |
| `--key <key>` | Task folder name or intake key. Required. |
| `--file status\|readme` | For task keys: which file to emit (default `status`). Ignored for single-file intake items. |
| `--help`/`-h` | Print usage and exit 0. |

**Exit codes:** `0` content emitted · `1` usage error · `3` key not found.

---

## show-readme — print a task's README (read-only)

`show-readme.sh` prints a task's `README.md` — the task's spec — to stdout. It
never modifies anything. It takes task keys only: a bug, priority or
requirement key is refused with a line pointing you at `show.sh`, which prints
that item's own file.

```bash
$KANBAN_ROOT/scripts/show-readme.sh --project my-app --key CODER-20260611-002   # example project and task key
```

Usage: `show-readme.sh --project <name> --key <task-key> [--help]`

| Flag | Effect |
|---|---|
| `--project <name>` | Project the task lives in. Falls back to `$PGAI_PROJECT_NAME` when omitted. |
| `--key <task-key>` | Task folder name. Required. |
| `--help`/`-h` | Print usage and exit 0. |

**Exit codes:** `0` README emitted · `1` usage error, or the key names a bug,
priority or requirement · `3` key not found.

`show.sh --file readme` prints the same file. Over REST the read is
`GET /projects/{project}/tasks/{key}/readme`.

---

## show-test-report — print a TESTER verification report (read-only)

`show-test-report.sh` prints the `report.md` from a TESTER verification task to
stdout. It saves you from hand-typing the full artifact path: instead of
`cat projects/<p>/tasks/TESTER-…-verify-…/artifacts/report.md`, you name the
project and a key. Like `show`, it is strictly read-only — no file is created,
modified, or deleted.

```bash
scripts/show-test-report.sh --project my-app --key TESTER-20260611-031   # task key
scripts/show-test-report.sh --project my-app --key v0.93.1               # RC version
```

| Flag | Effect |
|---|---|
| `--project <name>` | Project the report lives in. Required; falls back to `$PGAI_PROJECT_NAME` when unset. |
| `--key <key>` | RC version (`vX.Y.Z`) or TESTER task key (`TESTER-YYYYMMDD-NNN`, or a unique prefix). Required. |
| `--help`/`-h` | Print usage and exit 0. |

**Key resolution** is self-identifying — the key's shape selects the path:

- **TESTER task key** (`TESTER-YYYYMMDD-NNN`, or a unique prefix): resolves to
  that task via the shared resolver and prints its `artifacts/report.md`. The
  key must resolve to a single TESTER task.
- **RC version** (`vX.Y.Z`, e.g. `v0.93.1`): finds the TESTER tasks whose name
  encodes that version (the `TESTER-…-verify-X-Y-Z` naming convention, dots
  replaced by dashes) and prints the report of the **latest** one — the
  lexically greatest folder name, so the most recent date first, then the
  highest task number on that date. This is the common case: name the
  released version and read the report that verified it.

**Exit codes:** `0` report emitted · `1` usage error or missing argument · `2`
ambiguous key (multiple tasks matched a prefix; the first match is still
printed) · `3` key not found — no matching TESTER task, the key does not resolve
to a TESTER task, or its `artifacts/report.md` is absent.

| Exit | Meaning |
|---|---|
| `0` | Report emitted to stdout. |
| `1` | Usage error, missing/invalid argument, or configuration error. |
| `2` | Ambiguous key — multiple tasks matched the prefix; the first match is printed. |
| `3` | Key not found — no matching TESTER task, the key is not a TESTER task, or `report.md` is absent. |

---

## show-queues — the queue-state pane, outside tmux (read-only)

`dashboard/show-queues.sh` prints the queue-state pane: one line per agent
(`pm`, `coder`, `writer`, `tester`, `cm`) with its done count, its working and
blocked indicators, and the currently-working task underneath. It is a
dashboard renderer promoted to an operator verb — the same script the tmux
queues pane and `why.sh --details` call, never a second copy of the rendering —
so running it in a plain terminal answers "what does the board say right now"
without starting tmux. Strictly read-only.

```bash
scripts/dashboard/show-queues.sh --project my-app              # compact summary
scripts/dashboard/show-queues.sh --project my-app --details    # per-agent, per-state listing
scripts/dashboard/show-queues.sh --project my                  # abbreviation: resolves to my-app
scripts/dashboard/show-queues.sh --details                     # every registered project in turn
```

| Flag | Required | Effect |
|---|---|---|
| `--project <name>` | no | Project to render. Resolved by exact match, then by unambiguous hyphen-boundary prefix — the same exact-then-prefix rule every other operator key uses. Omit it and compact mode falls back to the first registered project (the historical dashboard-pane behavior), while `--details` mode iterates every registered project in turn; omitting it is a mode, not a mistake. |
| `--details` | no | Per-agent, per-state task listing instead of the compact one-line-per-agent summary. |
| `--kanban-root <path>` | no | Render against a different kanban root. Dashboard-internal plumbing; the REST twin deliberately does not expose it. |
| `--help`/`-h` | no | Print usage and exit 0. |

The first output line is `Active provider: <name>`, so the operator can see
which provider the lane is configured against before reading the counts.

A `--project` value that resolves to nothing — a typo, or a name that was never
registered — refuses with a machine key and a runnable remedy naming the
registered projects, and renders no board at all. A board of zeros would read
exactly like a real board for a quiet project, and a read-only display has no
plausible answer for a project it cannot find.

**Exit codes:** `0` summary emitted · `1` usage error (an undeclared flag was
supplied), or a `--project` that resolves to no registered project.

---

## task-status — read and write a task's status.md fields

`task-status.sh` reads and writes the fields of a task's `status.md`. Agents
use it to change state instead of hand-editing; an operator uses its read mode
to ask what a task's state, or any other section, says right now. It is a thin
wrapper: every argument goes unchanged to the Python module
`pgai_agent_kanban.task_status`, so the script and `python3 -m` are the same
command and print the same output. `--project`/`--key` resolve the task folder
from the kanban root and work from any directory; a `status.md` path given
instead is read relative to the current directory, so the by-path examples
below assume you are in `$KANBAN_ROOT`.

It has four forms. The examples name the task once, in a variable:

```bash
KEY=CODER-20260611-002-add-login    # the task's folder name under tasks/
```

Read a task:

```bash
scripts/task-status.sh read --project my-app --key "$KEY"                       # ## State, uppercased
scripts/task-status.sh read --project my-app --key "$KEY" --section Summary     # one section's body
scripts/task-status.sh read "projects/my-app/tasks/$KEY/status.md"              # by path
scripts/task-status.sh --read-state "projects/my-app/tasks/$KEY/status.md"      # ## State only, by path
```

Write a task:

```bash
scripts/task-status.sh --project my-app --key "$KEY" --state BLOCKED \
    --needs-human yes --blockers "dev tree missing"
scripts/task-status.sh set-section --project my-app --key "$KEY" \
    --section "Next Recommended Step" --body "Re-run once the dev tree is restored."
```

The same calls through the module, with the install root on `PYTHONPATH`:

```bash
PYTHONPATH="$KANBAN_ROOT" python3 -m pgai_agent_kanban.task_status read --project my-app --key "$KEY"
PYTHONPATH="$KANBAN_ROOT" python3 -m pgai_agent_kanban.task_status set-section --project my-app \
    --key "$KEY" --section Artifacts --body "artifacts/report.md"
```

| Form | Writes | Effect |
|---|---|---|
| `read (STATUS_FILE \| --project P --key K) [--section HEADING]` | nothing | With no `--section`, or `--section State`, prints the `## State` value uppercased. With any other heading (named without `## `) prints that section's body. An absent section prints an empty line and exits 0; an absent `status.md` is refused. |
| `--read-state STATUS_FILE` | nothing | Prints the `## State` value uppercased, or an empty line when the file or the value is absent, and always exits 0. Needs no `--project`/`--key`; do not combine it with the write flags. |
| `--project P --key K --state STATE [--needs-human yes\|no] [--summary TEXT] [--blockers TEXT]` | `## State`, plus each section whose flag is given | Validates `STATE` against `BACKLOG\|WAITING\|WORKING\|BLOCKED\|DONE\|WONT-DO` and writes atomically. A section whose flag is omitted is untouched. |
| `set-section (STATUS_FILE \| --project P --key K) --section HEADING --body TEXT` | that one section | Replaces one section's body atomically, preserving every other section byte-for-byte. The section must already exist. `State` is refused here — change it with `--state`, which validates it — and a `Needs Human` body must be `yes` or `no`. |

`--help`/`-h` prints the top-level flags and exits 0; `read --help` and
`set-section --help` print each subcommand's own flags.

The two read forms differ only on a missing file: `--read-state` prints an
empty line and exits 0, so a shell caller can test it without an error branch;
`read` refuses, because a task named by `--project`/`--key` whose `status.md`
is missing is a fault worth seeing.

Neither write form creates a task folder or a missing section. A write touches
only what it names; every other section is preserved byte-for-byte. One
exception: a `--state BACKLOG`, `WAITING` or `BLOCKED` write for a task whose
queue line is closed also opens that line (`[x]` becomes `[ ]`, `[W]` or
`[B]`), so the next wake sees the task; a line that is not closed keeps its
marker. When the queue file cannot be written, the state is still written and
one `warning:` line names the file.

**Exit codes:** `0` written, or the value printed · `1` bad input — a missing
`--project` or `--key`, an invalid state or `--needs-human` value, a missing
`status.md` or section, or a missing or conflicting `read`/`set-section`
target. A refusal prints a machine `error` key, a plain-language `message`,
and a runnable `remedy` to stderr, and writes nothing.

---

## close — close an item by key

`close.sh` closes an item identified by `--key`. It performs the close and
refuses only when `--state` is not a closed state, when a `duplicate` close
names no surviving item, or when it cannot resolve the key to a single target.
The target's type and state do not matter — `close` does its function on
whatever the key resolves to.

```bash
scripts/close.sh --project my-app --key BUG-NNNN --state wont-do \
                 --note 'subsumed by PRIORITY-0099'
scripts/close.sh --project my-app --key CODER-20260611-002   # closes the task as DONE
```

| Flag | Effect |
|---|---|
| `--project <name>` | Project the item lives in. Falls back to `$PGAI_PROJECT_NAME`; required when that is unset. |
| `--key <key>` | Item key: an intake key (`BUG-0001`, `PRIORITY-0042`, a requirement version) or an agent task ID. Required. |
| `--state <state>` | Closed state for intake items: `done` (default), `wont-do` or `duplicate`. These are the only closed states. An item that another item subsumes closes as `wont-do`, with a `--note` saying why. An item that reports the same defect as another closes as `duplicate`, with a `--note` naming the surviving item (`--note 'duplicate of BUG-NNNN'`). Any other value is refused: see "Refused states" below. On an agent task, `wont-do` closes the task as `WONT-DO`; `done`, `duplicate` or no `--state` closes it as `DONE`. |
| `--note <text>` | Free-form note recorded in the item's or task's `## Close Note` section. For an intake `duplicate`, required, and it must name an existing bug, priority or requirement other than the item being closed. |
| `--dry-run` | Report what would change without writing. |
| `--help`/`-h` | Print usage and exit 0. |

**What close does by target type:**

- **Intake item** (bug, priority, requirement): sets `## Status` to the
  `--state` value, records the optional `--note`, and flips the queue/backlog
  marker to `[x]`.
- **Agent task**: sets `## State` to `DONE`, or to `WONT-DO` with
  `--state wont-do` (the same write [`wontdo`](#wontdo--retire-a-task-as-wont-do)
  makes); `done` and `duplicate` both close it as `DONE`. Either way it records
  the optional `--note` in `## Close Note`, clears `## Blockers` to `none` and
  `## Needs Human` to `no`, and flips the queue marker to `[x]`. The printed
  line, `close: <key> closed (status: <state>)`, names the state written.
  A task closed `DONE` is not checked again by the completion gate: close
  writes the task's `logs/finalize.record`, so the next wake keeps it `DONE`
  even when its feature branch was never merged, and the branch stays as it
  is. Resetting and dispatching the task again removes the record, so a later
  agent `DONE` is gated as usual.
  When the task still has a worktree, the next wake saves the worktree's
  uncommitted changes in the task's `artifacts/block-evidence/` (`dirty.patch`,
  `untracked.txt`, `dirty.patch.sha256`; `git apply` restores them) before it
  removes the worktree, and keeps the feature branch. A worktree whose changes
  cannot all be saved stays, with a warning naming the reason in each wake's log.

`close` refuses in only three cases: a `--state` value that is not a closed
state, a `duplicate` close whose `--note` names no surviving item, or a key it
cannot resolve. A key that matches nothing or matches more than one item is a
resolution failure. `close` never refuses because of the target's type or
current state.

**Refused states.** `--state` is checked before the key is resolved, for agent
tasks too. Any value other than `done`, `wont-do` or `duplicate` is refused
with exit 1 and the dual-channel `close.invalid_state` error, and nothing is
written. That includes `superseded`, which is not a kanban state. The remedy
names your `--project` and `--key`, so it runs as printed. Example output for
`--project my-app --key BUG-NNNN --state superseded`:

```text
error:   close.invalid_state
message: close.sh: 'superseded' is not a kanban state (valid: done | wont-do | duplicate); an item another item subsumed closes as 'wont-do' with a note saying why.
remedy:  close.sh --project my-app --key BUG-NNNN --state wont-do --note 'superseded by another item'
```

Any other unknown value gets a different message and a remedy that closes
the item as `done`:

```text
message: close.sh: invalid --state value: <value> (valid: done | wont-do | duplicate)
```

**A duplicate needs a pointer.** On an intake item, `--state duplicate` without
a `--note` naming an existing bug, priority or requirement other than the item
itself is refused with exit 1 and the dual-channel
`close.duplicate_pointer_missing` error, and nothing is written. Its remedy
lists the item's intake folder, so you can find the surviving item's name.

An existing file whose `## Status` already says `superseded` is not rewritten.
The board, `GET /board`, discovery and the bug backlog cache all read it as
`wont-do`. It is drawn as closed and never offered for bundling again.

**Exit codes:** `0` closed (or `--help` / `--dry-run`) · `1` usage error,
refused `--state`, or a `duplicate` with no pointer · `2` ambiguous key (zero
or multiple matches) · `3` key not found · `4` state mutation failed.

---

## delete — remove a task or intake item

`delete.sh` removes an item by key, guarded by a terminal-state check. A task
leaves the board: its folder moves to the project's archive,
`archive/<project>/tasks/`, with a row in the archive ledger, and its queue
line moves to the archive's queue file of the same name, marked `[x]`,
so the tasks that wait on it are released and the release still counts what it
fixed. A deleted TESTER task or approval gate still decides the release as it
did before the delete: the release reads its report or its answer from the
archive, and a task that waits on a deleted gate stays held. A folder name the
archive already holds gets `-2`, `-3` and so on, and its archived queue line
carries that name. Bring a task back with
`scripts/archive.sh --project my-app --restore <task key>`: it comes back with
its queue line, still `DONE` or `WONT-DO` and marked `[x]`, so it does not run
until `scripts/reset.sh --project my-app --key <task key>` puts it back to work.
A delete that stopped after the folder moved (its queue line still live) is
finished by running the same command again, which removes the line. A
task may be deleted while its session is open: when the session ends, what it
and the wake left in the task folder goes to the archived folder (a file the
archived folder already holds is kept, the new one beside it as
`<name>.after-delete`; a `*.jsonl` record gets the new lines appended), the
worktree's uncommitted work is saved there as `artifacts/block-evidence/dirty.patch`,
and the worktree is removed. A task deleted, retired or closed while a wake
prepares it is not started. An intake file (bug, priority, requirement) is removed, not
archived; a bug or priority waiting on an operator's answer has its open inbox
entries closed first.

```bash
scripts/delete.sh --project my-app --key CODER-20260611-002 --dry-run   # preview (example task key)
scripts/delete.sh --project my-app --key CODER-20260611-002             # delete (example task key)
scripts/delete.sh --project my-app --key CODER-20260611-002 --force     # override guard (example task key)
```

| Flag | Effect |
|---|---|
| `--project <name>` | Project the item lives in. Falls back to `$PGAI_PROJECT_NAME`; required when that is unset. |
| `--key <key>` | Task folder name or intake file base name. Required. |
| `--force` | Bypass the guard and delete regardless of state. An unfinished task is retired first: its `## State` becomes `WONT-DO`, then it moves to the archive. An intake file has no undo. |
| `--dry-run` | Report what the same run without `--dry-run` would do, key resolution and guard included, removing nothing. |
| `--help`/`-h` | Print usage and exit 0. |

**Guard:** deletion is refused unless the item is `DONE`, `WONT-DO` or `DUPLICATE` (the retired `SUPERSEDED` reads as `WONT-DO`). Use
`--force` to bypass it: a task can be restored from the archive, an intake file cannot.
When the archive cannot be written, the task stays where it was and the command exits 4.

---

## wontdo — retire a task as WONT-DO

`wontdo.sh` marks an agent task `WONT-DO`, retiring it cleanly without marking it
`DONE`.

```bash
scripts/wontdo.sh --project my-app --key CODER-20260611-002
scripts/wontdo.sh --project my-app --key CODER-20260611-002 --note 'superseded by the next ticket'   # example task key and reason
```

| Flag | Effect |
|---|---|
| `--project <name>` | Project the task lives in. Falls back to `$PGAI_PROJECT_NAME`; required when that is unset. |
| `--key <task-id>` | Task ID (the folder name under `tasks/`; the role is in the prefix). Required. |
| `--note <text>` | Why the task is retired, recorded in its `status.md` under `## Close Note` (created after `## State`). Optional; without it only the state change is written. |
| `--help`/`-h` | Print usage and exit 0. |

The agents-decide-`DONE` invariant is enforced: no argument combination can make
`wontdo.sh` produce `DONE`. It retires; it never completes.

When the task still has a worktree, the wake saves its uncommitted changes
in the task's `artifacts/block-evidence/` before it removes the worktree (when
the task's session ends, or on the next wake when none is open), as it does for
a [closed](#close--close-an-item-by-key) task; the feature branch is kept.

---

## halt, unhalt, halt-global, unhalt-global, halt-after — stop and resume the wake loop

These wrappers manage the signal files that pause task dispatch. A HALT blocks
discovery and dispatch at iteration start; in-flight agents finish their current
task (HALT is not a kill). Wakes stay cheap while halted — they check and exit.

```bash
scripts/halt.sh          --project my-app    # stop this project now
scripts/unhalt.sh        --project my-app    # resume this project
scripts/halt-global.sh                       # stop ALL projects (no args)
scripts/unhalt-global.sh                     # resume ALL projects (no args)
scripts/halt-after.sh    --project my-app --key rc      # stop after current RC ships
scripts/halt-after.sh    --project my-app --key coder   # stop after CODER work drains
scripts/halt-after.sh    --project my-app --until v2.20.1   # stop after v2.20.1 (or later) ships
```

**`halt.sh`** creates the per-project HALT signal at
`projects/<name>/HALT`, stopping that one project's wake loop cleanly.
**`unhalt.sh`** removes it and lets the project resume. Both are **unchanged**:
they remain per-project and take `--project`, falling back to
`$PGAI_PROJECT_NAME` — there is no global mode on
`halt.sh` (the global pair below is its own command for that reason). Use a
project HALT to quarantine one project while the others keep working.

**`halt-global.sh`** creates the global HALT at `${KANBAN_ROOT}/HALT`, which
discovery honors to stop **every** project at the next wake. **`unhalt-global.sh`**
removes it so all projects resume. Both take **no arguments** — no `--project`,
no `--key`, no prompt — because a global halt has no project to scope to and is
fully reversible. Both are **idempotent**: `halt-global.sh` on an already-set
HALT and `unhalt-global.sh` with no HALT present each exit 0 with an
informational message rather than an error. `--help`/`-h` prints the no-arg
usage. Use them rather than a manual `touch ${KANBAN_ROOT}/HALT` /
`rm ${KANBAN_ROOT}/HALT`; reach for the global pair before an upgrade.

> **There is deliberately no global halt-after command.** `halt-after` is bound to a
> specific project's release candidate — "drain *this* project's current RC, then
> halt" — so it has no global meaning. The absence of the script enforces that
> constraint by design; do not expect (or add) a global halt-after.

**`halt-after.sh`** arms the soft-drain signal: "stop, but only after X
finishes," without watching for the moment. The drain token is set with `--key`
(default `rc`). Supported tokens: `rc`, `rc:vX.Y.Z`, `pm`, `coder`, `writer`, `tester`, `cm`.

- **`rc`** captures the in-flight RC version at arm time and drains until that
  version (or higher) shows as Last Released.
- **Agent tokens** drain until no task of that role is `WORKING`, `BACKLOG`, or
  `WAITING`. Conservative by design: never halts early while queued work exists.

| Flag | Required | Effect |
|---|---|---|
| `--project <name>` | yes | Project to arm. Falls back to `$PGAI_PROJECT_NAME`. |
| `--key <token>` | no | Drain token (default `rc`). One of `rc`, `rc:vX.Y.Z`, `pm`, `coder`, `writer`, `tester`, `cm`. |
| `--until vX.Y.Z` | no | Arm the versioned `rc:vX.Y.Z` token directly. `rc` scope only. A leading `v` is optional and normalised, exactly as `defer.sh --until` handles it. |
| `--help`/`-h` | no | Print usage and exit 0. |

**`--until` names a release boundary the project has not reached yet.** It
writes the same `rc:vX.Y.Z` token a bare `rc` arm captures for itself from the
in-flight RC — one token, two ways to fill it in, byte-identical on disk. The
difference is which boundary you can name: a capture can only bind to the RC
that is in flight right now ("stop after this one"), while `--until` says "keep
shipping RCs until a release at or past `vX.Y.Z` lands, then park." The drain is
monotonic and latching — `>=`, not string equality — so a token armed at
`v2.20.1` still drains if the project jumps straight from v2.20.0 to v2.20.2.

**`--until` is `rc` scope only.** The five role tokens drain on task state and
have no version boundary for a version to bind to, so combining `--until` with
one of them refuses rather than silently ignoring one of the two flags.

**Promotion happens at RC close, not the moment the drain is satisfied.** Every
token — bare `rc`, versioned `rc:vX.Y.Z`, and all five role tokens — waits for
the project's Active RC to read `none` before a satisfied drain may convert
HALT-AFTER into HALT. A satisfied drain observed mid-RC is latched, not lost, and
converts on the first evaluation after the RC closes. Arming `--key coder` in the
middle of a release therefore lets that release finish and ship before the chain
parks, rather than freezing it with a half-built RC on the branch. The invariant,
its latch, and CM's ship-time spend of a version-pinned sentinel are in
`team/roles/CM.md`, "HALT-AFTER (soft halt)".

When the drain condition is met and the RC has closed, the signal promotes itself
atomically: HALT-AFTER is removed and HALT is created. Then `unhalt.sh` (or
`rm HALT`) when you are ready to resume.

**Refusals.** `halt-after.sh` refuses dual-channel — a stable `error` key, a
plain-language `message`, a runnable `remedy` — and arms nothing when it does. A
refused invocation writes no sentinel and touches no existing one; the state on
disk afterwards is byte-identical to the state before it. There are four, and
the scope check runs first, before the project is even resolved.

| Refusal | Cause | Operator-facing message |
|---|---|---|
| `halt-after.until_scope_mismatch` | `--until` given with a `--key` naming anything but `rc`. Honouring it would mean either ignoring `--until` or silently promoting the scope to `rc`, and both reinterpret the arm request instead of obeying it. | `halt-after.sh: --until targets a release boundary; scope 'coder' has none.` |
| `halt-after.project_required` | No project named and no `$PGAI_PROJECT_NAME`. The sentinel, its drain evaluation, and its promotion audit entry are all per-project, so there is no location to write to. | `halt-after.sh: no project named -- the HALT-AFTER sentinel is always per-project. Pass --project or set $PGAI_PROJECT_NAME.` |
| `halt-after.until_malformed` | `--until` is not well-formed `vX.Y.Z`, an empty value included. Refused at write time so a typo never reaches disk, and never resolved to a guessed version. | `halt-after.sh: --until value '2.9' is not well-formed semver (expected vX.Y.Z).` |
| `halt-after.token_invalid` | `--key` is not a token the drain reader accepts (`rc`, `pm`, `coder`, `writer`, `tester`, `cm` in any case, or `rc:vX.Y.Z`). | `halt-after.sh: unsupported drain token 'rcc' (supported, any case: cm, coder, pm, rc, tester, writer, or rc:vX.Y.Z); nothing was written.` |

The `'coder'`, `'2.9'` and `'rcc'` values above are the offending input quoted back —
your own value appears in its place. Each refusal exits 1, except
`halt-after.token_invalid`, which exits 2.

---

## why — one verdict per project, with its cause, its remedy, and an exit code

`why.sh` is the diagnostics front door. Run it with no arguments and it reports
the project `$PGAI_PROJECT_NAME` names when that is set. Only when neither
`--project` nor `$PGAI_PROJECT_NAME` is given does it walk every registered
project in `projects.cfg` priority order. Either way it prints one verdict line
per project — the verdict word, the cause, and the remedy in the same
sentence — and exits with the worst verdict's code. Where there is something
to run, the remedy is a command printed runnable: the `task-status.sh` command
for `BLOCKED`, the unhalt, `rm -f`, edit, `git clone` or `sed -i` command for
`HALTED`, the `release-locks.sh` command for `STUCK-LOCK`, and on `IDLE` the
approve, reject, cancel-RC or version-ceiling command. Where nothing is needed it starts
`none needed`; a stalled `RUNNING` and a disabled project get a step to take
rather than a command. `--project` names one project and wins over
`$PGAI_PROJECT_NAME`. `--details` opens the diagnostic pane behind that one
project's verdict.

```bash
scripts/why.sh                               # $PGAI_PROJECT_NAME's line if set, else every project's
scripts/why.sh --project my-app              # one project's verdict line
scripts/why.sh --project my-app --details    # that line, plus the full diagnostic pane
```

The verb is read-only and side-effect-free: it creates nothing, removes
nothing, and mutates no config or task state. Running it twice leaves every
file under every project root byte-identical.

| Flag | Required | Effect |
|---|---|---|
| `--project <name>` | no | Report this project only; wins over `$PGAI_PROJECT_NAME`. Omitted, it falls back to `$PGAI_PROJECT_NAME`; every registered project is walked only when neither is set. |
| `--details` | no | Print the diagnostic pane below the verdict line. Needs a project — `--project` or `$PGAI_PROJECT_NAME`. |
| `--help`/`-h` | no | Print usage and exit 0. |

**Where the posture report lives.** `--project` is optional: a bare
`scripts/why.sh` is the normal invocation. The deferral-posture report — four
`field=value (tier)` lines — is printed inside `--details`, under
`== posture ==`. To read the posture back, run `scripts/why.sh --project my-app
--details`; `scripts/why.sh --project my-app` on its own prints that project's
verdict line.

### The five verdicts

Exactly five verdict words exist. Never a sixth, never two at once. Each line
the verb prints carries the word, the cause, and the remedy together, so the
table below is what the sentence is telling you and what you do about it.

| Verdict | What it means | What you do next |
|---|---|---|
| `RUNNING` | A task is in `WORKING` state for this project, or a task reached `DONE` or `WONT-DO` while its agent session still runs and holds the lane; that line also says when the wake stops the session ("When a session outlives its finished task" in `docs/OPERATIONS.md`). The line names the task, its state, and the whole minutes it has held that state — never a bare "RUNNING" with no evidence attached. | Nothing, while the elapsed figure stays under the 60-minute stall threshold. Past it, the word stays `RUNNING` but the line says so and the exit code changes — see the stalled row below. |
| `RUNNING`, stalled | The same verdict word, past `60` minutes in one state. A task pinned that long has missed roughly thirty wake windows without a state transition: churn or a hang, not scheduling jitter. At any age, a `WORKING` task whose liveness record names an agent process that has exited reads stalled too: the wake could not record the state the agent's exit called for, and the cause names the project's latest refusal when that refusal names the task. | Read the named task's `status.md` and its agent log. If it is genuinely stuck, set it to `BLOCKED` with the obstacle named so a human can reset it; if it is hung, file a bug. For an exited agent, apply the printed remedy, if any; the next wake's stale-active sweep requeues the task. |
| `BLOCKED` | No task is `WORKING`, and at least one non-terminal task is in `BLOCKED` state. The line names that task. | Read the named task's `status.md` `## Blockers` for the obstacle and resolve it, then return the task to `BACKLOG` with the printed command, `task-status.sh --project <name> --key <task-id> --state BACKLOG --needs-human no`. OVERWATCH's block triage may also requeue a block it classifies as recoverable, and the wake returns a `Needs Human: no` block once its blocker clears. |
| `HALTED` | A project-scoped `HALT` file is present at `projects/<name>/HALT`, or the fleet-wide one at the kanban root, or the operator stop file (`[wake] stop_file`, default `<kanban root>/STOP`), or the active provider is paused at its usage limit, or the project is held for a missing dev tree — its `project.cfg` does not exist, sets no `dev_tree_path` under `[project]`, or sets it blank or to a path that is not a directory, while its workflow needs a repository, or the temp root a wake would use is unusable — another user's folder, not a directory, not writable by this user, or absent under a parent this user cannot write — or every wake refuses to start: a value in `kanban.cfg` that `load_config` does not accept, or a `secrets` file that fails `bash -n` — any of them, together or alone. A missing dev tree holds that project alone; an unusable temp root or a refused setting holds every project. Nothing can be dequeued regardless of task state, which is why this outranks `RUNNING` and `BLOCKED`. The line names each stop present: each HALT with its reason — for a HALT that carries the `# error:`, `# message:` and `# remedy:` lines a release or the OVERWATCH runaway stop writes, its error key and message, each joined to one line, and its own remedy ahead of the unhalt command; for any other HALT its first non-blank line, or that no reason was recorded — the stop file's path, and the paused provider with the time the pause ends, for a missing dev tree which of the three cases holds and the `project.cfg` path, for an unusable temp root the folder and what is wrong with it, and for a wake that refuses to start the refusal's error key and message — the setting, its value and the `kanban.cfg` path (a refusal that is one `ERROR: load_config:` line is that line), or the `secrets` path and line number, never a line of the file. | Only the operator removes a `HALT`. Resolve the underlying issue (the remedy a HALT file carries, printed first), then run the unhalt command the line prints: `unhalt.sh --project <name>` for the project's, `unhalt-global.sh` for the fleet-wide one. For the stop file, remove it with the printed `rm -f` command. A provider pause needs nothing: dispatch resumes by itself at the printed time, or sooner once the limit has reset if you remove the printed pause marker. For a missing dev tree, run the printed edit (or `git clone`) command; the next firing runs the project. For an unusable temp root, set `[paths] tmp_root` in `kanban.cfg` to a folder this user owns with the printed `sed -i` command (an exported `PGAI_AGENT_KANBAN_TEMP_DIR` wins over it and needs the same fix). For a wake that refuses to start, run the refusal's own remedy the line prints (for an `ERROR:` line, the edit command that opens `kanban.cfg`); the next firing starts. See "When the chain halts" in `docs/OPERATIONS.md` for the full response procedure. |
| `STUCK-LOCK` | No task is `WORKING` or `BLOCKED`, but work is queued (`BACKLOG`/`WAITING`) and this project's own lock is stale (past the reaper's own age threshold — `kanban.cfg` `[locks] stale_lock_reap_after_wake_periods`) or carries no provenance record at all (an empty lock file no process holds is a released lock, not a stuck one). The queued work has nowhere to go; the line carries the `release-locks` remedy inline. | Run the printed `scripts/release-locks.sh --release <name>` command (add `--force` when the line says so — the recorded holder pid is still alive). If it recurs, inspect that holder's exit behavior. |
| `IDLE` | Nothing is running and nothing is blocked, and no lock is stuck. Three different situations reach this word, and the line's text names which one. | Depends on which: **disabled** (`enabled=false` in `projects.cfg`, or a value there other than exactly `true` or `false`, such as `True` or `on`, which is refused; the line quotes the value the file holds) — set `enabled=true` to re-enable the project; **queued but not picked up** (tasks in `BACKLOG`/`WAITING`, no stuck lock) — nothing to do, the next scheduled wake firing takes them, unless no wake fires on its own: with no scheduler set up for the root the line names the installed `install-crontab.sh`, `install-pseudocron.sh` and `wake-now.sh --all`, and with the bundled scheduler configured (`pseudocron.cfg`) but not running it says so and prints the command that starts it (`PGAI_AGENT_KANBAN_ROOT_PATH=<root> python3 <root>/scripts/pseudocron.py`), with `pseudocron.md` (in the repository checkout), `install-crontab.sh` and `wake-now.sh --all` as the other ways; or unless the active provider's tool is not installed where the wake runs, when it names the provider and `provider-status.sh`; or unless the line names a rejected approval gate: a queued task waits on a `HUMAN-APPROVE` gate in `WONT-DO`, so the release will not proceed — run the printed `cm/cancel-rc.sh --project <name> --key vX.Y.Z` to cancel the RC; or a pending one: a queued `HUMAN-APPROVE` gate whose own prerequisites are met, so the release waits on a person and no wake advances it — approve with the printed `close.sh --project <name> --key HUMAN-APPROVE-vX.Y.Z-NNN`, or reject with the printed `wontdo.sh ... --note '<reason>'`, the commands the human-review window prints; **no non-terminal tasks at all** — when a requirements, priority or bug file is waiting in intake the line names it (or counts several by folder) and nothing is needed, the next PM wake picks it up — unless no wake fires on its own, when the line names the missing or stopped scheduler with the same commands as for queued tasks; a waiting requirements file discovery skips on every pass is named instead, and never as picked up next: on a project with semver versions a name that is not `vX.Y.Z-<slug>.md` (`v0.1.0.md`), with the reason and the printed `mv` to the name `intake.sh` would propose (`v0.1.0-request.md`), and on a project with label versions a file whose `## Target Version` is `auto`, `next-patch` or absent, as holding no label, with no command: write a label there; an open RC holds that intake, so an RC opened by hand with nothing planned is named while a file waits, with the printed `cm/cancel-rc.sh --project <name> --key vX.Y.Z --yes` that cancels it, and an RC whose release task was finished without a release (retired, closed or deleted) is named whether or not a file waits, with the printed `reset.sh --project <name> --key <release task>` that puts the release task back when it is still in `tasks/`, and the cancel command; a bug the deferral rule holds back is named as deferred, since it never opens a release of its own; a file a version ceiling holds — the version discovery would give it exceeds `max_major`, `max_minor` or `max_patch` in `project.cfg`, or a ceiling there is unreadable — is named with that ceiling, its value and the refused version, since no PM wake picks it up while the ceiling stands: raise the ceiling with the printed `set-version-ceiling.sh --project <name> --patch N` (or `--minor N`, `--major N`) command, or, for a ceiling that cannot be read, correct the `project.cfg` line the remedy names (it prints a `grep -n` command that shows every ceiling line); a bug or priority file at `needs-operator` is named with the open operator-inbox entry that names it, and the printed `inbox.sh --project <name> answer --id INBOX-NNNN --answer TEXT` answers it and returns the item to `open` (with no entry naming it, the printed `reset.sh --project <name> --key BUG-NNNN` reopens it); files discovery quarantined in `rejected/` are counted, and the printed `list-rejected.sh --project <name>` shows each one's reason and recovery command; with nothing pending at all, queue work (a requirements document, a priority file, or a bug report) when there is something for this lane to do. |

**Precedence, highest first:** disabled in `projects.cfg` → `IDLE`; a
project-scoped or fleet-wide `HALT`, the stop file, a provider pause, a missing dev tree, an unusable temp root or a `kanban.cfg` setting or `secrets` file every wake refuses to start on → `HALTED`; a `WORKING` task, or a finished task whose session still runs → `RUNNING`; a `BLOCKED`
task → `BLOCKED`; queued work plus a stale or unprovenanced project lock →
`STUCK-LOCK`; otherwise `IDLE`. The order is fixed in one place
(`team/pgai_agent_kanban/ops/verdict.py`), so a halted project with a `WORKING` task
reads `HALTED` every time, not sometimes.

**Two extra `HALTED` lines, when OVERWATCH is resolving.** On a project that has
opted into autonomous block resolution, the verdict word and the exit code are
unchanged — nothing can be dequeued either way — but the cause reads
`OVERWATCH resolving (lane A, attempt 1) for vX.Y.Z` while a lane is executing,
and reports the recorded `## OVERWATCH Decision` afterwards, so long as that
decision is about this HALT: written no earlier than the HALT file now
present, and then either a resolution-lane decision whose version still
matches the project's `Active RC`, or a decision-wake decision on
`halt:<name>`. A decision about an
RC that has since shipped or been cancelled, a task, or an earlier HALT is
never shown as the explanation of a later halt; the line falls back to the
HALT file's own reason.
What the lanes are and what authorises each is `team/roles/OVERWATCH.md`,
"Autonomous Block Resolution"; the operator walkthrough is `docs/OPERATIONS.md`,
"When OVERWATCH resolves a halt for you."

**Where the elapsed figure comes from.** `status.md` carries no "entered this
state at" field, so time-in-state is measured from the task's `status.md`
mtime — the same proxy the dashboard and `kanban-status.sh` already display
elapsed time from. Any edit to any other field in that file resets the clock,
which makes the figure a conservative under-count of true time-in-state, never
an over-count.

### Exit codes

The codes are stable, and they are ordered by ascending severity so that a
plain numeric comparison is a severity comparison.

| Code | Verdict | Meaning |
|---|---|---|
| `0` | `RUNNING` | Healthy. The active task is `WORKING`, its agent running, and within the stall threshold, or a finished task's session is still running and the wake will stop it. |
| `1` | — | **Pre-flight refusal: no verdict was reached at all.** Either no project was named and none could be walked, or a `--details` section refused (an unparseable campaign file, an invalid `[release]` value, or a malformed refusal ledger). Distinct from every code below — a refusal means the verb could not answer, not that the answer was bad. |
| `2` | `IDLE` | Nothing is `WORKING` or `BLOCKED`, and no lock is stuck. Covers all three IDLE causes above; the printed line names which. |
| `3` | `RUNNING` | Stalled: `WORKING` past the 60-minute threshold, or `WORKING` with its agent process exited. The one case where the verdict word stays `RUNNING` but the exit code is not the healthy `0`. |
| `4` | `BLOCKED` | No task is `WORKING`; a task is `BLOCKED`. |
| `5` | `HALTED` | A project-scoped `HALT` file, the fleet-wide one at the kanban root, the operator stop file, an active provider usage-limit pause, a missing dev tree, an unusable temp root or a refusal every wake stops on before it starts is holding dispatch. |
| `6` | `STUCK-LOCK` | No task is `WORKING` or `BLOCKED`, work is queued, and this project's lock is stale or unprovenanced. |

**All-projects aggregation.** When neither `--project` nor `$PGAI_PROJECT_NAME`
names a project, the process exit code is the **maximum** numeric code produced
across every project walked. Because the codes ascend by severity, a plain max
*is* the worst-verdict rule: one halted project among nine healthy ones exits
`5`.

Code `1` is the one value never folded into that maximum. The walk only visits
names that are registered in `projects.cfg`, so a mid-walk pre-flight failure
for one of them is a tree-consistency problem rather than a bad verdict — the
whole invocation refuses at `1` instead of averaging the failure into a
per-project result. A monitor that treats `1` as "below 4, therefore fine" has
it backwards: `1` means the answer is missing.

**Watching it from cron.** Nothing else is needed to automate against this —
the codes above are the whole contract.

```cron
# Every 15 minutes: page only when a lane needs a human (BLOCKED=4, HALTED=5, STUCK-LOCK=6).
# Exit 1 is escalated too: it means no verdict was reached, which is not good news.
*/15 * * * * out=$($HOME/pgai_agent_kanban/scripts/why.sh 2>&1); rc=$?; [ "$rc" -ge 4 ] || [ "$rc" -eq 1 ] && printf '%s\n' "$out" | mail -s "kanban lanes need attention (exit $rc)" ops@example.com
```

A quieter channel is the usual home for `3` (a stalled lane is worth knowing
about but rarely worth waking someone), and `0` and `2` are ordinary operation.

### What `--details` shows

`--details` is additive: the verdict line prints first, unchanged, and the pane
prints below it. Seven sections, each answering a different question.

| Section | The question it answers |
|---|---|
| `== locks ==` | *Is something holding this project, and for how long?* Every lock file under `<kanban_root>/locks/` that names this project, then every lock in the project's own `<kanban_root>/projects/<name>/locks/` folder, with how long it has been held — `held: <duration> (since <acquired_at>) by <holder> pid <pid> — <task>`, where the task reads `chain, no task yet` until the chain dispatches one — a `held verdict:` of `live`, `long (Nm past floor)` against the stale-age threshold, or `dead (pid N not running)` (a lock whose recorded pid is not running here while its flock is held reads `live` or `long (...)` followed by `(held by a process this host cannot see)`, with a `note:` line naming the recorded holder and task), and its full provenance record — `holder`, `pid`, `op`, and `task`. The duration comes from the `acquired_at` the lock recorded when it was taken, never the file's mtime; a lock taken before that field existed reads `acquired_at not recorded (pre-upgrade lock)` and gets no verdict. A lock with no readable record reads `(no provenance recorded)`; a project with no locks held reads `no locks held for this project`. |
| `== queue tails (last 5, raw markers) ==` | *What is at the end of each queue, and does the queue agree with the tasks?* The last five entries of every `*_backlog.md` under the project's `tasks/queues/`, each shown with its **raw** marker character alongside that task's real `status.md` `## State`. A marker that disagrees with the task's actual state is therefore visible as a disagreement, not silently resolved one way or the other. A queue with no entries says `(no entries)`; a project with no queues directory says `no queues found for this project`. |
| `== show-queues --details ==` | *What does the dashboard's queue pane say right now?* `show-queues.sh --project <name> --details` embedded verbatim — called, never copied, so the two renderings cannot drift. |
| `== posture ==` | *What standing posture is in force?* `HALT`/`HALT-AFTER` (a version-pinned `HALT-AFTER` token also renders its until target), the four resolved deferral-posture lines with the tier each value came from, the project's Active RC, and every pending requirements bundle with its `## Status` (`no pending bundles` when there are none). This is where the deferral-posture report lives now. |
| `== discovery skip reason ==` | *Why did discovery or a gate last refuse for this project?* The project's most recent refusal, read back from its refusal ledger — see below. |
| `== docker use ==` | *When did this install last reach for docker?* The last line of `<kanban_root>/logs/docker-use.log` as `last docker use: <line>`, or `no docker use recorded (<path>)` when there is none. The log is the install's, not the project's; see "deep-verify, cold-build-now" for what it records. |
| `== providers ==` | *Can a wake reach its providers?* One line per provider in `kanban.cfg [providers] available`, the active one marked `*`: its CLI version, login state and method, the default model and effort, and how many agent sessions of it run now — or `not installed` when its CLI is not on the wake's `PATH`, or `tool unknown (the wake environment could not be loaded), login unknown` when no CLI could be looked for, with one `warning:` line saying why — with a `paused:` line under it while its usage-limit pause is in force. Then one `scheduler:` line naming what drives the root — `crontab`, `bundled scheduler` or `none configured` — and, for the bundled scheduler, `running (pid N)` or `not running`, with the age of its last `fired` line in `logs/pseudocron.log` when there is one; a `note:` line follows when each tool was judged on the caller's `PATH` only. A stopped or absent scheduler, or a running bundled scheduler whose environment this host cannot read, is a state on that line, never a `warning:`. The same report `provider-status.sh` prints in full, so no account or credential appears. Install-wide, not per project. |

**The most recent refusal is queryable, and "none" is not the same answer as
"unreadable."** A dual-channel refusal records itself as the most-recent-refusal
entry of the project in scope — the project the emitter is given, else
`PGAI_PROJECT_NAME` — at `projects/<name>/refusal-ledger.md`. A refusal with no
project in scope is recorded in no ledger: one raised at the kanban root or
before a project is resolved, and the project resolver's own
`project_resolve.not_found` and `project_resolve.ambiguous` refusals. The ledger
file holds exactly one record and is overwritten on each new refusal — it
answers "right now," not "ever"; the wake log already keeps the history.
`== discovery skip reason ==` reads that record back and prints its timestamp,
the surface that raised it, and the refusal's own three fields: `error`,
`message`, and `remedy`. A project that has never recorded one reads
`no discovery/gate refusal recorded for this project`.

A ledger file that exists but does not parse is a **different answer**, and the
verb keeps the two apart deliberately. A record with no recognizable header, or
one missing any of its six required fields, is malformed: `--details` refuses at
exit `1`, names the ledger by path in a diagnostic on stderr, and prints no pane
at all — rather than reporting an absence of refusals it cannot actually
confirm. An unreadable ledger reads as unusable, never as "none." Never take a
missing pane for a clean lane.

That last point generalises to the whole pane. Every section is computed before
anything is printed, so a section that refuses means **nothing** from
`--details` prints — never a half-rendered pane with the failure buried in the
middle of it.

### Refusals

`why.sh` refuses dual-channel — a stable `error` key, a plain-language
`message`, a runnable `remedy` — and prints no report when it does.

| Refusal | Cause |
|---|---|
| `why.project_not_found` | The named project has no directory. Reporting there would answer confidently about a project that was never resolved. |
| `why.details_requires_project` | `--details` given with no project named and no `$PGAI_PROJECT_NAME`. `--project` is optional for the verdict walk; `--details` reports one project's resolved posture and has nothing to resolve against with none named. |
| `defer_posture.campaign_unparseable`, `defer_posture.campaign_malformed_until` | Under `--details`: the campaign file on disk has no parseable `until=` line, or its value is not semver. The refusal names the file by path, and no posture is printed on top of it. |
| `defer_posture.invalid_deferred_bugs`, `defer_posture.invalid_deferred_bug_level`, `defer_posture.invalid_defer_piggyback` | Under `--details`: a `[release]` value at the tier the precedence chain actually landed on is outside its accepted set. A bad value at a tier that was never consulted is not read and cannot refuse. |

### The same verdicts over HTTP

`GET /verdicts` on the operator REST API returns these verdicts as JSON. Both
surfaces resolve through the same verdict engine, so a dashboard and a terminal
cannot disagree about what a lane's verdict is. `GET /verdicts?project=NAME&details=true`
returns the `--details` pane the same way — `posture`, `release_locks` and
`queue_tails` as JSON, resolved through the same functions the text pane above
calls, and refusing without a project exactly as `--details` does. The
most-recent-refusal and docker-use sections stay CLI-only. The endpoint, its
response shape, and the parity guarantee are in [`docs/operator-api.md`](operator-api.md) —
the verdict vocabulary and the exit-code table above are not repeated there.

---

## release-locks — read lock provenance, release a wedged lock

`release-locks.sh` is the operator surface over the advisory-flock lock files
under `$KANBAN_ROOT/locks/` and each project's own
`$KANBAN_ROOT/projects/<name>/locks/` folder. With no flags it lists every lock with its recorded
provenance — who holds it, its pid, what it is doing, and on behalf of which
task — and a `held`/`held-elsewhere`/`stale`/`unparseable` verdict for each. With `--release` it
frees one named lock. Before this verb, a wedged lock had no operator-facing
surface at all: the recourse was to find the file by hand, guess whether the
recorded pid was still alive, and delete it.

```bash
scripts/release-locks.sh                                    # list every lock (read-only)
scripts/release-locks.sh --release repo-wake-my-app         # release that lock
scripts/release-locks.sh --release repo-wake-my-app --force # signal a live holder to release it
```

| Flag | Required | Effect |
|---|---|---|
| `--release <name>` | no | Release the named lock. A lock's name is its file's basename with the trailing `.lock` stripped; a `.lock` you typed by habit is stripped for you. Resolved by exact match, then by unambiguous hyphen-boundary prefix — the same exact-then-prefix rule every other operator key uses. Omit the flag entirely for read-only listing. |
| `--force` | no | Release the lock even when its recorded holder pid is still alive — by sending that pid SIGTERM so its own exit path releases the lock, then waiting up to twice `kill_grace_seconds` plus 10 seconds (70 seconds at the default) for it to. The pid is signalled only while the lock's flock is held and the pid is verified as its holder: its start time matches the record's `pid_start`, or it holds the lock file open. The live holder's file is never replaced or removed. Ignored when `--release` is not given. |
| `--help`/`-h` | no | Print usage and exit 0. |

**It takes no `--project`.** `locks/` is a single kanban-root-wide directory
shared by every project's wake, repo, and OVERWATCH acquisitions, and every
project's own `locks/` folder is listed beside it, so there is no project to
scope a lock to.

**The listing shows how long each lock has been held** with the same `held:` line and `held verdict:` the `why.sh --details` locks section prints (see that row above), computed from the lock's recorded `acquired_at`.

**The verdict is evidence, not inference.** `held` means the recorded pid
answered `kill -0`, is the process the record names (its start time matches the
record's `pid_start`, when the record carries one) and something holds the
lock's flock; `stale` means one of those failed — a record whose pid answers
while nothing holds the flock is listed as a leftover of a dead holder, and
released without signalling anyone; `held-elsewhere` means the recorded pid
is not running here but something holds the flock — held by a process this
host cannot see, such as a wake in the kanban container seen from the host,
never reported as `dead` or `stale`; `unparseable` means the lock file
carries no readable provenance record. The listing always names the pid and the
check performed, so you see the basis for the word. Every lock file is listed
whatever its verdict — an unparseable record is reported by path, never silently
dropped and never assumed stale, because a garbled or empty record is no
evidence that a holder is dead.

**A `held-elsewhere` lock is acted on where the kanban runs.** Its listing
reads `held verdict: live (held by a process this host cannot see)` (or
`long (...)` in place of `live`), and its `note:` line names the recorded
holder and task and suggests running the command in the shell
`scripts/container-shell.sh` opens; `why.sh` uses the same wording. `--release` refuses it from here (`release_locks.orphan_holder`, exit
`4`) and leaves the file in place. See "Host commands while it runs" in
`docker.md` in the repository checkout.

**What "release" actually does.** This process never held the lock's flock, so it
cannot close that file descriptor. For a *dead* holder it atomically replaces the
lock file with a fresh, empty one: the kernel released that flock the instant the
process exited, so the swap is a formality that clears the stale-looking record
and the next acquirer's recovery sweep finishes the removal. For a *live* holder,
`--force` never touches the file. Replacing or unlinking it would not stop the
holder — its flock lives on on the old inode — it would only hand the *path* to
the next acquirer, which would flock a brand-new inode while the old chain kept
running: two chains each believing they hold "the" lock, driving one project's
dev tree and queue files at once. Instead the script sends the recorded pid
SIGTERM, so the holder's own exit path releases the lock and removes the file,
and waits up to twice `kill_grace_seconds` (`[wake]` in `kanban.cfg`, or the
`KILL_GRACE_SECONDS` override; default 30) plus 10 seconds — 70 seconds at
the default — for that to happen: a stopping wake first stops its provider's
process group, SIGKILL coming `kill_grace_seconds` after SIGTERM, and only
then releases its lock. A holder that lets go exits the script 0. One still alive and still holding after the wait —
or one this account cannot signal at all — is reported dual-channel
(`release_locks.holder_not_released`, exit 5) with the file still untouched;
escalating to `kill -KILL` is your call, and the remedy prints the exact
command. A killed holder's record is cleared by the next acquirer (dead pid) or
by re-running `--release` without `--force`.

The wake chain's own stale-lock classifier applies the same rule: a lock whose
holder pid is alive is never deleted on age. A live holder whose lock has aged
past the stale-lock threshold — the chain refreshes its lock's mtime while a
task runs, so this means it has stopped refreshing — is narrated as overdue
(`lock.provenance.holder_overdue`) and deferred to, and that narration's remedy
is this verb's `--force`.

**Re-releasing depends on whether the file is still there.** A dead holder's
lock this verb cleared keeps its emptied file until the next acquirer removes
it; releasing it again reports it already gone, swaps nothing, and exits 0. A
holder's own release removes the lock file, so once a holder has let go —
`--force` included — a second `--release` of the same name finds no lock and
refuses `release_locks.not_found`, exit 3.

**Exit codes:** `0` listing printed, or release succeeded (including a re-release
of a lock whose emptied file is still in place) · `1` usage error · `2` `--release` name matched
more than one lock (every candidate is named) · `3` `--release` name matched no
lock · `4` the target's recorded holder pid is alive, or dead while another
process holds its flock, and `--force` was not given
· `5` `--force` signalled the live holder but it still holds the lock after
that wait, or it could not be signalled, or its pid could not be
verified as the holder (`release_locks.holder_unverified`; nobody is
signalled). The last four refuse
dual-channel (`release_locks.ambiguous`, `release_locks.not_found`,
`release_locks.holder_alive` or `release_locks.orphan_holder`,
`release_locks.holder_not_released`) and change
nothing; the two live-holder refusals name the holder's `holder`, `pid`, `op`
and `task`, and its lock file stays in place.

**Over HTTP, the two modes are two routes.** `GET /release-locks` is the
listing — the same provenance and verdict per lock, read-only, and it refuses
`422` if `release` or `force` is supplied so a GET can never free a lock.
`POST /operations/release-locks` with a body of `{"release": "<name>"}` (plus
`"force": true` to pass a live holder) is the release: the same name
resolution, and the same refusals reaching the caller as JSON `error`,
`message` and `remedy` with the exit code the CLI would have used. Both
routes and the script share one implementation,
`pgai_agent_kanban.ops.locks` (`list_locks` and `release_lock`), so the
three surfaces list, refuse and release identically.

**Reading locks in context** is `scripts/why.sh --project my-app --details`,
whose `== locks ==` section prints the same provenance for the locks naming one
project — a lock carrying no provenance record at all also gets an extra
`⚠️ VIOLATION` line there, the same evidence the `STUCK-LOCK` verdict above acts
on. Reach for `release-locks.sh` when you want the whole root-wide set, or when
you intend to free one.

---

## defer, undefer — arm and clear the deferral posture

Where HALT stops the chain, the deferral posture only changes *what* the chain
picks up: a deferred bug waits instead of opening a release of its own. The
founding rule, the four `[release]` keys, and the precedence order these verbs
sit on top of are in `team/SOP-core.md` under "Deferral Posture" — read the law
there; this section is the command surface. These two verbs set and clear the
highest precedence tier, the campaign file. Reading the whole chain back is
`why.sh --details`, one section above.

```bash
scripts/defer.sh   --project my-app --until v2.14.0   # arm the campaign
scripts/why.sh     --project my-app --details         # what posture is in force, and from where
scripts/undefer.sh --project my-app                   # clear the campaign early
```

**`defer.sh`** writes `projects/<name>/DEFER-LOW-BUGS` carrying the validated
`until=` target. A leading `v` on `--until` is optional and normalised, exactly
as `halt-after.sh --until` handles it. Arming a project that already carries a
campaign file overwrites the target — exactly one campaign file exists
afterwards, holding the most recently armed value. The write is atomic, and a
refusal writes nothing at all: the state on disk after a refused arm is
byte-identical to the state before it.

| Flag | Required | Effect |
|---|---|---|
| `--project <name>` | yes | Project to arm. Falls back to `$PGAI_PROJECT_NAME`. |
| `--until vX.Y.Z` | yes | The release the campaign runs until. Well-formed semver; a leading `v` is optional. |
| `--help`/`-h` | no | Print usage and exit 0. |

**`undefer.sh`** removes that file. It is the early exit, not the normal one:
the campaign is spent for you when a release at or past the `until=` target
ships, which is the promise you made when you armed it. Reach for `undefer.sh`
when you have changed your mind before then. It is idempotent — a project with
no campaign file reports there was nothing to clear and exits 0, because
clearing an already-clear posture is not an error.

| Flag | Required | Effect |
|---|---|---|
| `--project <name>` | yes | Project to clear. Falls back to `$PGAI_PROJECT_NAME`. |
| `--help`/`-h` | no | Print usage and exit 0. |

**Reading the posture back** is `scripts/why.sh --project my-app --details`.
The `== posture ==` section of that pane prints the resolved posture and names
the tier every value came from. Four tiers is exactly the number at which
reading the files yourself stops being reliable, and the value of that section
is that the answer it gives is the answer discovery actually acted on.

```
deferred_bugs=true (campaign file)
deferred_bug_level=low (campaign file)
defer_piggyback=true (default)
until=v2.14.0 (campaign file: /home/you/pgai_agent_kanban/projects/my-app/DEFER-LOW-BUGS)
```

Every tier reads as one of four words: `campaign file`, `project.cfg`,
`kanban.cfg`, `default`. With no campaign armed the last line reads
`until=(none) (default)`.

**Refusals.** Both verbs refuse dual-channel — a stable `error` key, a
plain-language `message`, a runnable `remedy` — and write nothing when they do.
The read side's refusals are in the `why.sh` section above.

| Refusal | Verbs | Cause |
|---|---|---|
| `defer.project_required`, `undefer.project_required` | both | No project named and no `$PGAI_PROJECT_NAME`. A posture is always per-project: its cfg tiers and its campaign file both live under one project's directory. |
| `project_resolve.not_found`, `project_resolve.ambiguous` | both | The name matches no registered project, or is a prefix of several. The name is resolved first: an exact name, then an unambiguous prefix. |
| `defer.project_not_found`, `undefer.project_not_found` | both | The name is registered in `projects.cfg` (or the root has no `projects.cfg`) but has no folder under `projects/`. Arming there would write a file nothing ever reads. |
| `defer.until_required` | `defer.sh` | No `--until`. A campaign always names the release it runs until — a file with no target is the silently-off state the design forbids. |
| `defer.until_malformed` | `defer.sh` | `--until` is not well-formed `vX.Y.Z`. Refused at write time so it never reaches disk. |

---

## deep-verify, cold-build-now — run the expensive verification tier

`deep-verify.sh` runs one project's **deep-verify hook** at the commit under
test, appends one record to that project's deep-verify ledger, and files one
bug per failed check. Nothing is built in: what the hook checks is the
project's business, and a project with no hook prints
`deep-verify hook: none configured` and exits 0 having run and recorded
nothing. Where a hook lives, what it receives, its result lines and its four
verdicts are `docs/OPERATIONS.md`, "Project deep-verify hooks"; this section
owns the flags and exit codes.

`cold-build-now.sh` is a named alias for the kanban's own run: it passes
`--project` on, with `--image` and `--operator-approved` after a bare `--`, so
they reach the project's hook. Reach for it when "run the cold build now" is
what you mean; reach for `deep-verify.sh` when you mean the tier.

The tier does not run during RC verification. When it runs, why the freshness
of its result is itself a risk input, and what each verdict is worth all live in
`docs/cm-release-reference.md`, "The DEEP-VERIFY tier in full".

```bash
# Run the project's hook now, outside any RC
scripts/deep-verify.sh --project my-app

# Words after a bare -- go to the hook unchanged
scripts/deep-verify.sh --project my-app -- --quick 'two words'

# The scheduled dispatch mode — what the weekly cron/pseudocron entry invokes.
# No --project: fans out over every active registered project.
scripts/deep-verify.sh --scheduled
```

**The kanban's own hook runs two parts.** For a project whose dev tree is the
kanban's source, the kanban's repository carries the in-repo hook
`.pgai/hooks/deep-verify.sh`, which connects the project to
`team/scripts/harness/deep-verify-hook.sh`; it runs only when the project's
`project.cfg` allows in-repo hooks:

```ini
# projects/<name>/project.cfg
[hooks]
allow_in_repo_hooks = true
```

Every run first runs the **setup matrix** (`setup-matrix-check.sh`, the next
section). It starts no container and needs no authorization. `--cell NAME`
(repeatable) runs only the cells named, and `--no-matrix` leaves the matrix
out; either makes the run `partial` (`DEEP-VERIFY-PARTIAL matrix: …`).

Then it runs the **cold-build lane**, the kanban's container checks. The lane
is the container tier, so it needs its authorization, `PGAI_CONTAINER_TIER=1`
(or `--operator-approved`, after the `--`), from your own shell or a crontab
line you wrote; inside an agent wake neither counts. The authorization and
everything it guards are described once, in `docker.md` in the repository
checkout ("The container tier is operator-only").

```bash
# The matrix alone: no authorization, so the lane does not run (recorded partial, or failed if a matrix cell fails)
scripts/deep-verify.sh --project pgai-agent-kanban

# One cell of the matrix
scripts/deep-verify.sh --project pgai-agent-kanban -- --cell plain

# The matrix, then the lane for every declared image
PGAI_CONTAINER_TIER=1 scripts/deep-verify.sh --project pgai-agent-kanban -- --image all

# The lane alone
PGAI_CONTAINER_TIER=1 scripts/deep-verify.sh --project pgai-agent-kanban -- --no-matrix --image all

# The matrix and the lane, under the lane's narrow name
PGAI_CONTAINER_TIER=1 scripts/cold-build-now.sh --project pgai-agent-kanban --image all
```

Without the authorization, or inside an agent wake, the lane prints
`DEEP-VERIFY-PARTIAL container tier not authorized` and the tier's `SKIPPED`
line, builds nothing, and the run is recorded `partial` — or `failed` when a
setup-matrix cell failed — neither of which satisfies the pre-release check.
With no `--image` and no `kanban.cfg [release] container_images` default, the
lane prints `DEEP-VERIFY-PARTIAL no image selected` and the run is recorded
`partial`, or `failed` when a setup-matrix cell failed. The hook's own
options, result lines and exit codes are its `--help`.

| Flag | Command | Required | Effect |
|---|---|---|---|
| `--project <name>` | both | yes, except with `--scheduled` alone | Project whose hook runs and whose ledger the record is filed under. `deep-verify.sh` falls back to `$PGAI_PROJECT_NAME`; `cold-build-now.sh` wants the flag spelled out. |
| `--scheduled` | `deep-verify.sh` | no | Weekly off-hours dispatch mode. Resolves the hook first, then self-gates on the project's ledger age and off-hours window before anything costly happens; a due run passes the hook `project.cfg [hooks] deep_verify_scheduled_args`. With `--project`, evaluates that one project; without it, fans out over every active project in `projects.cfg`. |
| `--dry-run` | `deep-verify.sh` | no | Print the resolution line and the hook command it would run; run and write nothing. |
| `-- HOOK-ARGUMENTS` | `deep-verify.sh` | no | Every word after a bare `--` goes to the hook unchanged. `--image` and `--operator-approved` are hook options: given before the `--` they are refused, nothing runs, and the remedy is the same command with them after the `--`. |
| `--image NAME` | `cold-build-now.sh` | no | Passed to the hook after `--`. For the kanban's own hook: a flavor `team/config/container-images.txt` declares, or any other `docker/<flavor>/Dockerfile` named explicitly; repeatable; `all` builds every declared image and no undeclared one. Default: `kanban.cfg [release] container_images`. |
| `--operator-approved` | `cold-build-now.sh` | no | Passed to the hook after `--`: operator authorization for this run, the same as `PGAI_CONTAINER_TIER=1`. Has no effect inside an agent wake. |
| `--help`/`-h` | both | no | Print usage and exit 0. Needs no authorization. |

**Exit codes.** Both verbs share them. `0` when the verdict is `passed` or
`partial`, and when nothing ran: no hook configured, a hook skipped as missing
or not executable, `--dry-run`, or a `--scheduled` run that was not due — none
of those writes a record. `1` when the verdict is `failed` or `timed-out` (a
bug per failed check is filed or cited), when the record could not be written,
or on a refusal: `--image` or `--operator-approved` before the bare `--`, an
unregistered `--project`, a non-executable in-repo hook, an unwritable log
folder, an unreadable result, or a `[release] deep_verify` or
`[hooks] deep_verify_scheduled_args` value outside its form. A hook's own exit code is never passed through: the kanban's
hook refusing an undeclared image (`container_tier.unknown_image`, its exit 3)
is a failed check named `hook`.

**Who reached for docker.** Every run of the kanban's hook, every skip and every
image refusal appends one line to `$KANBAN_ROOT/logs/docker-use.log`:

```
<UTC timestamp> <EVENT> actor=<operator|agent role> task=<task-id|-> script=<name> images=<a,b|-> [key=value ...]
```

A run writes `START` and then `FINISH`, which adds `duration=` and `exit=`. An
unauthorized call writes `SKIPPED`, and an undeclared image writes `REFUSED`
with a `reason=`. Agent attempts are logged with their role and task, so the log
shows who reached for docker, not only who ran it. The log is append-only and
never blocks: when it cannot be written, the verb warns once and carries on.
`scripts/why.sh --project my-app --details` carries an `== docker use ==`
section showing the log's last line.

**Where the record goes.** `$KANBAN_ROOT/projects/<name>/deep-verify-ledger.md`,
one append-only block per run that ran a hook: time, version, commit, verdict,
the hook's path and source, the hook arguments, the failed check names, each
partial reason and each note line. It is kanban process state, a sibling of
`release-state.md`; it is never committed into a dev tree. Reading it back is
the `deep-verify-status` read verb (`scripts/deep-verify-status.sh --project
my-app`, or `GET /deep-verify-status` on the REST API): the configured cadence,
every entry, and the newest one, through one shared resolver. Older cold-build
records are shown with their verdict as written. It reads; it never runs a
hook.

**A failed check files its own bug.** Each failed check is one bug in the
project's `bugs/` directory naming the check, its reason and its log, or a
citation of the open, running or needs-operator bug already naming that check
("What a failed check becomes" in the OPERATIONS.md chapter). The kanban's hook
names its checks `setup-matrix/<cell>` for a failing setup-matrix cell,
`cold-build/<engine>/<flavor>` for a pair that failed to build and
`cold-test/<test id>` for a failing cold test; a reason of the host — an
engine absent, a registry unreachable — is a partial line and files nothing.
Filing touches nothing else — not `release-state.md`, not a task, not a queue,
not a HALT file — so a run that fires while an RC is open leaves that RC alone.

### The scheduled trigger's per-project switch

Two `[release]` keys, set in a project's own `project.cfg` or kanban-wide in
`kanban.cfg`. Each resolves per project in the same order: the project's
`project.cfg` value, else the `kanban.cfg` value, else the default below. So
`deep_verify = off` in `kanban.cfg` turns the scheduled trigger off for every
project that does not set its own value. They govern the `--scheduled` trigger
only; on-demand runs and the pre-release check ignore both.

| Key | Accepted values | Default | Effect |
|---|---|---|---|
| `deep_verify` | `weekly`\|`off` (or `true`\|`false`) | `weekly` | `off` turns the weekly trigger off — a scheduled invocation for that project then narrates one line and exits 0, starting no hook. The boolean spellings are aliases of the word spellings: `true`=`weekly`, `false`=`off`. |
| `deep_verify_offhours_window` | `HH:MM-HH:MM` (UTC) | `03:00-03:59` | The daily window in which a scheduled run may fire. Absent or blank in one file means the next one applies; a malformed value is treated the same way, with one warning line naming the file and the value. It never refuses. |

```ini
# projects/<name>/project.cfg — or kanban.cfg, for every project
[release]
deep_verify = weekly
deep_verify_offhours_window = 03:00-03:59
```

The default is opt-out rather than opt-in on purpose: a lane that runs only when
someone remembers to enable it is a lane that stops running. Set `off` for a
project that ships no container images. An alias is a recognized spelling, not a
guess: a `deep_verify` value outside the accepted set is never guessed into a
mode — in `project.cfg` the scheduled invocation refuses dual-channel
(`deep_verify.invalid_schedule_mode`) and runs nothing, and in `kanban.cfg` the
configuration load refuses, naming the file and the key.

Put both keys under `[release]`, as the block above shows — that is the only
section either one is read from, in either file. An INI key belongs to the
nearest section header above it, so a key appended at the end of the file, or
written under any other section, is never seen and the next source applies
instead: the `kanban.cfg` value, else the default. The resolver warns on stderr
when it finds a deep-verify key outside `[release]`, naming the file, the
section it landed in, `[release]`, and what applies instead; move the key under
`[release]` to make it take effect. The warning is advisory only — nothing
refuses and nothing exits non-zero.

**Wiring the weekly firing is an operator step on this lineage.** The
`--scheduled` mode is shipped and self-gating, but no deep-verify entry ships in
`team/scripts/cron-suggested.template.txt` or
`team/scripts/pseudocron.cfg.example` yet, so a fresh install schedules nothing
until you add one. Under cron, one weekly line covers every project, because
cron expresses the cadence directly in its day-of-week field:

```cron
# --- Deep-Verify tier (weekly, Sundays at 03:15) ---
15 3 * * 0 PGAI_CONTAINER_TIER=1 $KANBAN_ROOT/scripts/deep-verify.sh --scheduled >> $KANBAN_ROOT/logs/cron-deep-verify.log 2>&1
```

Under pseudocron, whose job table matches minute-of-hour alone, the same entry
fires hourly and the script's own due-check supplies the "once a week" half —
every firing outside the off-hours window, or within a week of the scheduled
slot (the window's opening) the last run belongs to, costs nothing:

```
15  PGAI_CONTAINER_TIER=1 scripts/deep-verify.sh --scheduled >> logs/cron-deep-verify.log 2>&1
```

Either way, no `--project`: one entry fans out over every active registered
project, and a project with no hook costs one line. Give each project its hook
arguments in its own `project.cfg [hooks] deep_verify_scheduled_args`, not
after a `--` on the shared line, which every project's hook would receive. For
the kanban's own project that is the image selection:

```ini
# projects/<name>/project.cfg
[hooks]
deep_verify_scheduled_args = --image all
```

Drop it only if `kanban.cfg [release] container_images` is set, because with
neither a due firing builds nothing and records `partial`, or `failed` when
a setup-matrix cell failed. The `PGAI_CONTAINER_TIER=1` prefix is your
authorization for the kanban's hook, written into an entry you own; without it
every due firing of that hook is recorded `partial`, or `failed` on a firing
whose setup-matrix cell failed, and the pre-release freshness gate later
refuses promotion for lack of a `passed` record. Both cron and pseudocron run
the line through a shell, so the prefix works as printed.

---

## setup-matrix-check — install the kanban in each setup a machine can have

`team/scripts/harness/setup-matrix-check.sh` installs the kanban from a checkout
into one throwaway setup, a **cell**, per row of the setup matrix, runs the same
short list of real commands (the **probe list**) in each, and prints one line
per cell. It calls no model, makes no network call and starts no container
engine: `claude`, `codex`, `docker`, `podman` and `crontab` are stub tools inside
each cell, and `tmux` runs on a server socket inside the cell. Nothing outside a
cell's scratch folder is read or written, so the real home, the real crontab
and the live kanban root are untouched. It reports and refuses nothing: no
merge, dispatch or release waits on it.

Run it from a checkout, never from inside the live kanban root; it tests that
checkout's tree. The kanban's own deep-verify hook runs it with `--deep-verify`
on every run ("deep-verify, cold-build-now" above).

```bash
# Every cell
bash team/scripts/harness/setup-matrix-check.sh

# One cell, keeping its scratch folder to inspect
bash team/scripts/harness/setup-matrix-check.sh --cell two-installs --keep
```

| Flag | Effect |
|---|---|
| `--cell NAME` | Run only this cell (repeatable). Without it every cell runs, in registry order. |
| `--keep` | Leave each cell's scratch folder in place and print `KEPT <cell> <path>`. Without it every scratch folder is removed when the run ends. |
| `--deep-verify` | For each failing cell also print one deep-verify fail line, check name `setup-matrix/<cell>`; for each skipped cell, one partial line. |
| `--help`/`-h` | Print usage, the cells and the probe list, and exit 0. |

**The cells.** `plain` (defaults), `space-in-root`, `two-installs`,
`root-option`, `foreign-cwd`, `no-terminal`, `cron-path`, `old-python`,
`commented-settings`, `project-variants`, `container-commands` and
`upgrade-from-public`. What each one sets up and asserts beyond the probe list
is in `--help`. Inside an agent wake `container-commands` is `SKIPPED` by
design, and `upgrade-from-public` is `SKIPPED` when the checkout's `VERSION`
is not newer than the last public version.

**Output.** One line per cell, then a summary:

```
PASS <cell>
FAIL <cell> :: <first failing probe> exit <code> :: <cell log>
SKIPPED <cell> :: <reason> :: <cell log>
setup-matrix-check: <N> cell(s), <P> passed, <F> failed[, <S> skipped]
```

A probe fails when its exit code is not the one the probe list expects, or its
output holds a line matching `Traceback`, `unbound variable`, `command not
found`, `No such file or directory` or `/dev/tty`. A cell stops at its first
failing probe, and its log names the reason. Cell folders go under
`<temp root>/harness/setup-matrix-check/run.XXXXXX/`; logs go to
`$PGAI_DEEP_VERIFY_LOG_DIR/setup-matrix-<cell>.log` when that is set. A run
with no failing cell and no `--keep` leaves the temp root as it found it.

**Exit codes.** `0` every cell that ran passed (a skipped cell is ignored);
`1` one or more cells failed; `2` usage error, an unknown option or cell name,
and nothing ran.

**Adding a cell.** Write a function for it in a cell-group file,
`team/scripts/harness/lib/setup-matrix-cells-<group>.sh`, and register it with
`setup_matrix_register_cell`; the plain cell's file is the pattern. A new group
file is also added to `SETUP_MATRIX_CELL_LIBS` in the harness. List the cell
under "Cells" in the harness's `--help`.

---

## deep-verify-freshness-check — refuse promotion without a fresh green lane

`deep-verify-freshness-check.sh` is the pre-release gate: it reads a project's
deep-verify ledger and answers one question — does the record already there still
speak for the version you are about to promote to a public tag? It is read-only.
It writes nothing, and it never starts the lane on your behalf.

```bash
scripts/deep-verify-freshness-check.sh --project my-app --version v0.7.17
```

| Flag | Required | Effect |
|---|---|---|
| `--project <name>` | yes | Project whose ledger is read. Falls back to `$PGAI_PROJECT_NAME`. |
| `--version vX.Y.Z` | yes | The tag about to be promoted. Must be well-formed semver with the `v` prefix. |
| `--help`/`-h` | no | Print usage and exit 0. |

**Exit 0** means the most recent record is `passed` (or an older `built`), for
exactly `--version`, and no older than the freshness window —
`PGAI_DEEP_VERIFY_FRESHNESS_WINDOW_DAYS`, default 7 days, matching the tier's
weekly cadence. **Exit 1** covers every other case, each with its own greppable
key: `freshness_gate.no_record` (never run), `freshness_gate.hook_failed`,
`freshness_gate.hook_partial` and `freshness_gate.hook_timed_out` (the last hook
run was not green), `freshness_gate.failed_to_build` and
`freshness_gate.could_not_attempt` (an older cold-build record that was not
green), `freshness_gate.stale_record` (green, but wrong version and/or past the
window), plus `freshness_gate.ledger_unreadable` and
`freshness_gate.unregistered_project` for a malformed ledger and an unregistered
project name. All speak the dual-channel error contract, so the remedy line names
the command to run next.

What each refusal means and what to do about it is the walkthrough in
[promotion-playbook.md](promotion-playbook.md), step 0 — this command exists to
be that step.

---

## set-integration-tests — choose how much of the integration suite a project runs

`set-integration-tests.sh` reads and sets `[testing] integration_tests` in a
project's `project.cfg`, the level the project's gated test run follows:

| Level | What the gated run includes |
|---|---|
| `off` | Unit tests only; the integration suite is not run. |
| `standard` | The default: integration without its slow tier. |
| `full` | Everything, the slow tier included — the level for the verification before a public release. |

```bash
scripts/set-integration-tests.sh --project my-app --show                # off, standard, full, standard (default), or standard (invalid value '<v>')
scripts/set-integration-tests.sh --project my-app --level off           # speed over the next few release candidates
scripts/set-integration-tests.sh --project my-app --level full --dry-run
```

`--project` resolves by exact name, then by unambiguous prefix. `--level` takes
the three words in any case and writes them in lower case: an existing line is
rewritten in place, a missing one is added to `[testing]`, and a missing
`[testing]` section is appended with it. Every other line, comment and the
file's mode are kept. `--show` after `--level` prints the new level;
`--dry-run` prints the planned change and writes nothing. It is the same verb
as `set-version-ceiling.sh` in shape and exit codes: `0` success, `1` a usage
error, an unknown or ambiguous project, a level outside the three
(`set_integration_tests.invalid_level`, dual-channel) or a failed write, `2` a
project with no `project.cfg`, `3` no kanban root. Its REST twin is
`POST /operations/set-integration-tests` ([operator-api.md](operator-api.md)).

The level is reported, never enforced: the gated run prints it and records the
tests it left out, and the release records what the TESTER reported. No level
refuses a release, a merge, a ship or a dispatch. What each level runs and how
it is recorded: `docs/cm-release-reference.md`, "The integration test level in
full".

---

## cm-release --decide-only — the ship-policy decision, without the release

`--decide-only` runs the release script's preflight and its ship-policy matrix,
with the project's ship posture applied, prints the decision a full run would
reach, and stops. It writes nothing, except that a trigger-8 HALT records its
window of three releases, as a full run does. Run it before a release to see whether the
RC would ship, under which Status, or which HALT it would stop on.

```bash
scripts/cm/release.sh --project my-app --decide-only
```

| Flag | Required | Effect |
|---|---|---|
| `--project <name>` | yes | Project whose Active RC is decided. Falls back to `$PGAI_PROJECT_NAME`. |
| `--decide-only` | yes | Stop after the ship-policy decision and write nothing but a trigger-8 window record. Cannot be combined with `--force`, `--reason` or `--overwatch-lane-b-ship`. |

**The output.** Narration goes to stderr. Stdout carries one line:

```
ship-policy: decision=<SHIP-…|REQUEUE-VERIFICATION|VERIFICATION-PENDING|HALT> posture=<matrix|always> trigger=<n|none> notes_status=<…>
```

| Field | Value |
|---|---|
| `decision` | The decision a full run would reach: `SHIP-FUNCTIONAL`, `SHIP-KNOWN-BUGS`, `SHIP-NON-FUNCTIONAL`, `SHIP-KNOWN-ISSUE`, `REQUEUE-VERIFICATION` (verification did not run and the RC's one requeue is available), `VERIFICATION-PENDING` (that requeue is spent and the requeued TESTER task is still `BACKLOG`, `WORKING` or `WAITING`), or `HALT`. |
| `posture` | The project's resolved ship posture. An absent or unrecognized `ship_posture` reads `matrix`; here the resolver prints its warning but writes no operator inbox entry. |
| `trigger` | On `HALT`, the trigger number of the stop: `2`, `3` or `8`. `none` on `REQUEUE-VERIFICATION` and `VERIFICATION-PENDING`. On a ship, each trigger the `always` posture shipped through, comma-separated in the order they fired (`8,2`); `none` when nothing would have stopped. |
| `notes_status` | The release-notes `## Status` value the ship would stamp; `none` on `HALT`, `REQUEUE-VERIFICATION` and `VERIFICATION-PENDING`. |

On `HALT` the line is followed, also on stdout, by the would-be HALT's
dual-channel contract. Its `error:` line is the key a full run would write to
the project's HALT file.

Three examples. A clean RC on a `matrix` lane:

```
ship-policy: decision=SHIP-FUNCTIONAL posture=matrix trigger=none notes_status=FUNCTIONAL
```

A report that fires trigger 2, on a `matrix` lane (message abbreviated
here; the remedy of a trigger 2 or 3 stop ends with the forced ship, and the
HALT file, the HALT Event and the inbox entry of the full run hold the same
remedy):

```
ship-policy: decision=HALT posture=matrix trigger=2 notes_status=none
error:   cm-release.trigger-2.systemic-risk-high
message: Trigger 2: TESTER report systemic_risk=high for <version> (task <tester-task>) and the finding is not clear to ship: …
remedy:  Read <report path> for the high-risk findings, fix or triage them, re-run TESTER, then re-invoke scripts/cm/release.sh. Or ship <version> as it is: the operator runs `<kanban root>/scripts/cm/release.sh --project <name> --force --reason "write your reason here"` in a shell, outside any agent wake, with a reason of their own in place of the sample text; the reason is recorded in release-state.md and the release notes are stamped SHIPPED-BY-OPERATOR-OVERRIDE.
```

The same report on an `always` lane:

```
ship-policy: decision=SHIP-NON-FUNCTIONAL posture=always trigger=2 notes_status=NON-FUNCTIONAL
```

**Exit codes.**

| Exit | Meaning | Stdout |
|---|---|---|
| `0` | The decision is a `SHIP-*` decision. | The decision line. |
| `3` | The decision is `HALT`. No HALT file is written. | The decision line, then `error:`, `message:` and `remedy:`. |
| `4` | The decision is `REQUEUE-VERIFICATION` or `VERIFICATION-PENDING`. Nothing is requeued. | The decision line. |
| `1` | No decision was reached: the same preflight failures a full run exits 1 on (no project context, no RC branch, a `release-state.md` that disagrees with the branch), or the override-flag refusal below. | Nothing. |

**It writes nothing.** No fetch, push or checkout; no commit, branch or tag; no
HALT file; no `release-state.md` change; no bug filed; no release-notes stamp;
no refusal-ledger record. Where a full run checks out the RC branch to read its
`release-notes/` for the trigger-8 pattern check, the decider reads them from
the dev tree when the RC branch is already checked out, and otherwise from a
scratch copy extracted under the framework temp directory and removed on exit.
Where a full run would file a bug or record an Auto-Ship Event, the decider
narrates on stderr what the full run would write. It reads local refs only:
on a lane that pushes to origin it validates the RC branch locally, as a
`push_to_remote = false` lane does.

**What it cannot see.** The decider stops at the end of the ship-policy step.
Every gate a full run reaches later — the pre-squash hook, the release-notes
stamp guard, the squash pollution guard, the squash and fidelity gate, the
pre-tag hook, tag and push failures — is out of its sight. Exit 0 means the
ship policy would ship this RC, not that the release will complete.

**It runs inside an agent wake.** Unlike `--force`, the decider is not refused
under `PGAI_AGENT_WAKE_ACTIVE=1`, so the same command answers an operator at a
shell and an automated caller alike.

**The refusal.**

| Refusal | What it means | What to do next |
|---|---|---|
| `cm-release.decide-only.override-flag-refused` | `--decide-only` was combined with `--force`, `--reason` or `--overwatch-lane-b-ship`. The decider reports the decision the unforced release reaches, so it takes no override flag. Refused before any project or repository state is read: exit 1, stderr only, nothing recorded | Drop the override flags and run the decider alone. The printed remedy is runnable as printed for the project you asked about: `Run the decider alone: release.sh --project <name> --decide-only`, where `<name>` is the `--project` you passed, or `PGAI_PROJECT_NAME` when that supplied it. With neither set, the remedy reads `Run the decider alone, replacing PROJECT_NAME with the project to decide for: release.sh --project PROJECT_NAME --decide-only`. The upper-case `PROJECT_NAME` placeholder can never match a real project, because project names are lower-case |

**How it relates to `--force`, posture by posture.** The decider always
reports the unforced decision. What `--force` can then do with it depends on
the posture:

| The decider reports | Under `matrix` | Under `always` |
|---|---|---|
| `decision=REQUEUE-VERIFICATION` or `VERIFICATION-PENDING` | Not a stop; `--force` has nothing to pass. The full run returns the TESTER task to `BACKLOG` once and exits 4, re-exits 4 while that task is unfinished, then ships `NON-FUNCTIONAL` with "Verification did not run" and an inbox entry. | The same. |
| `decision=HALT trigger=2` or `trigger=3` | `--force --reason` passes it; the release ships `SHIPPED-BY-OPERATOR-OVERRIDE` and leaves an `## Operator Override` record. | Does not occur. The decider reports `SHIP-NON-FUNCTIONAL` with that trigger, and the full run ships that way with no flag, leaving an `## Auto-Ship Event` record. `--force` changes nothing. |
| `decision=HALT trigger=8` | Out of `--force`'s reach; the pattern is repaired, not passed. | Does not occur. The decider reports a ship with `8` in `trigger`; the full run files a bug naming the pattern and ships. |

The ship posture's key, what an unset value resolves to, and the records an
auto-ship leaves are in `docs/OPERATIONS.md`, "Ship posture — shipping through a
ship-policy stop."

---

## cm-release --force — pass a ship-policy stop, on the record

`cm/release.sh` refuses to ship a release the ship-policy matrix stopped. `--force`,
carrying a mandatory written `--reason`, passes two of those stops and only those
two. It is the operator's last say on a release decision: loud, single-invocation,
and permanently recorded in two places.

```bash
scripts/cm/release.sh --project my-app \
  --force --reason "Failing lane is a known upstream outage, not a defect in this tree."
```

| Flag | Required | Effect |
|---|---|---|
| `--project <name>` | yes | Project whose Active RC is being shipped. Falls back to `$PGAI_PROJECT_NAME`. |
| `--force` | no | Pass an in-scope ship-policy stop instead of halting on it. Never valid alone — `--reason` is mandatory whenever `--force` is present. |
| `--reason "<text>"` | with `--force` | Why this release must ship despite the stop. Free text, copied verbatim into the permanent record. |
| `--help`/`-h` | no | Print usage and exit 0. `--force` and `--reason` are listed there under "Operator-only options", with the refusal inside an agent wake; an unforced invocation behaves as if the flags did not exist. |

**What it reaches.** Triggers 2 and 3 under `ship_posture = matrix` — the matrix's
judgement calls about *this* release's own findings, and its only rows that halt:

| Trigger | Stop |
|---|---|
| 2 | `systemic_risk = high` and the finding is not clear to ship |
| 3 | `SHIP-WITH-SERIOUS-CONCERNS` with a finding at `Fix Effort: large` |

Every other stop is out of reach by enumeration, not by omission: the
three-consecutive-`NON-FUNCTIONAL` pattern guard, the release-notes stamp guards,
the squash pollution guard, and every mechanical gate outside the matrix — a
squash conflict whose RC cannot be cancelled, the fidelity gate, hook failures. Those say the machinery or the chain is in a bad state, which an
opinion about a finding's severity cannot fix.

A TESTER report problem is not a stop, so there is nothing to pass. A `BLOCKED`
TESTER task, or one `DONE` with no report, is returned to `BACKLOG` once
(exit 4), and the release ships `NON-FUNCTIONAL` with "Verification did not run"
if verification still does not run. A TESTER state, or TESTER values, the matrix
has no row for ships `KNOWN-BUGS` and files a bug.

On a project whose ship posture is `always`, triggers 2 and 3 never halt — the
release ships `NON-FUNCTIONAL` and records an `## Auto-Ship Event` instead — so
`--force` has nothing to pass there and leaves no `## Operator Override` record.
Run `--decide-only` first to see which stop, if any, the release is heading for.

**The two records a forced ship leaves.** The release notes are stamped
`SHIPPED-BY-OPERATOR-OVERRIDE` under `## Status`, in place of the ordinary decision,
and the project's `release-state.md` gains an appended block:

```
## Operator Override
Timestamp: 2026-01-31T04:15:09Z
Version: vX.Y.Z
Stop Overridden: cm-release.trigger-2.systemic-risk-high
Reason: Failing lane is a known upstream outage, not a defect in this tree.
```

**It is an invocation, not a mode.** Nothing is written to `project.cfg` or any
file a later run reads back — the `release-state.md` block is a record of what
happened, not a switch. The very next invocation, run without the flag, applies
the matrix normally.

**Refusals.** An operator usually meets this command refused. There are four ways,
and the first three fire before any project or repository state is touched — before
the RC branch is even discovered — so a refused invocation ships nothing, writes no
HALT file, and leaves `release-state.md` and every release-notes file exactly as it
found them.

| Refusal | What it means | What to do next |
|---|---|---|
| `--reason` with no value — `ERROR: --reason requires a value`, then the usage block | The flag was the last argument, or the next token was swallowed as its value | Re-run with the reason quoted and immediately after the flag: `--reason "<text>"` |
| `cm-release.operator-force.reason-required` | `--force` was given with no `--reason`, or with an empty or whitespace-only one. An override with no attributed reason would make its own permanent record a lie, so the reason is refused rather than defaulted | Re-run with both flags: `scripts/cm/release.sh --project <name> --force --reason "<why this must ship>"` |
| `cm-release.operator-force.agent-wake-refused` | `--force` was passed while `PGAI_AGENT_WAKE_ACTIVE=1` — the positive signal an agent wake exports, never inferred from a TTY or a parent process name. The override is operator-only and must not be reachable from an automated invocation | Run it from an interactive operator shell, outside any wake or cron invocation. Unsetting the variable to get around the refusal defeats the guarantee the record depends on |
| No message of its own — the release HALTs exactly as it would have unforced | `--force` was aimed at a stop it does not reach; the flag was simply a no-op | Read the HALT's own remedy line and fix the cause. These stops are repaired, not passed. `team/roles/CM.md`'s trigger table names, per trigger, which is which |

The matrix itself, its rows, and the two records a known-issue ship leaves are in
`team/roles/CM.md`, "Ship policy."

---

## cm-release, cm-open-rc --detailed-exit — tell the stops apart by exit code

Without the flag, a release HALT, a release refused at its approval gate and a
refused open all exit 1, the same code as any pre-condition or git error. `--detailed-exit` gives each its own code, for
a scripted caller such as the wake's scripted CM path. Agents never pass it.

```bash
scripts/cm/release.sh --project my-app --detailed-exit
scripts/cm/open-rc.sh --project my-app --detailed-exit v1.5.0   # example version
```

| Script | Stop | Without the flag | With `--detailed-exit` |
|---|---|---|---|
| `release.sh` | Any HALT, the trigger-5 HALT a squash conflict raises when the RC cannot be cancelled included | `1` | `7` |
| `release.sh` | The RC's approval gate (its HUMAN-APPROVE task) is not `DONE` (`cm-release.approval-gate-not-done`); nothing is changed | `1` | `9` |
| `release.sh --decide-only` | The decision is `HALT` | `3` | `3` |
| `open-rc.sh` | Another RC is already open (`cm-open-rc.active-rc-exists`): Active RC names a version this run cannot resume | `1` | `8` |

Only the code changes, and the `open-rc.sh` rollback line that names it
(`FAILED (exit 1)` or `FAILED (exit 8)`). A HALT still writes the project's HALT file, the
`release-state.md` HALT Event and the operator inbox entry; the open refusal
still records itself in the project's `refusal-ledger.md` and changes nothing else. Every other status keeps its meaning: `release.sh` `0`,
`1`, `4` (verification requeued or pending), `5` (squash conflict, RC
cancelled) and `6` (tag already on the remote); `open-rc.sh` `0` and `1`.

**In a diagnosis session.** With `PGAI_CM_DIAGNOSIS=1` set, both scripts refuse
before reading or writing anything and exit `1`, flag or no flag
(`cm-release.diagnosis-session-refused`, `cm-open-rc.diagnosis-session-refused`).
The message points at the task's own `logs/release.log` or `logs/open-rc.log`,
which holds the wake's run, and the remedy prints that file.
`--help` still runs, and so does `release.sh --decide-only`.

The full exit table, and how both scripts resume an interrupted run, are in
`docs/cm-release-reference.md`, "Re-entry, the close marker and the exit codes
in full." Each script's `--help` is the authority on its codes.

---

## unwind-rc — fully unwind an in-flight release candidate

`unwind-rc.sh` rewinds an in-flight release candidate across all state stores. It
is the operator escape hatch when an RC must be abandoned entirely. HALT the
project (or the whole kanban) first; the unwind refuses without a HALT in place.

```bash
scripts/unwind-rc.sh --project my-app --key v0.7.17 --dry-run   # print the plan
scripts/unwind-rc.sh --project my-app --key v0.7.17             # execute; asks "Type 'yes' to continue"
scripts/unwind-rc.sh --project my-app --key v0.7.17 --confirm   # execute without the prompt
```

| Flag | Effect |
|---|---|
| `--project <name>` | Project name (must match `projects/<name>/` and `projects.cfg`). Falls back to `$PGAI_PROJECT_NAME`; required when that is unset. |
| `--key vX.Y.Z` | RC version to unwind. Must match the project's Active RC unless `--force` is given. Required. |
| `--dry-run` | Print the unwind plan and exit without modifying state. |
| `--confirm` | Answer the confirmation prompt non-interactively, for a caller with no terminal on stdin. Bypasses no check. |
| `--force` | Skip the Active-RC-version mismatch check. On the CLI it also answers the prompt, so a scripted recovery can pass it alone. It does not bypass the HALT, project-existence, version-format or shipped-tag checks. |

Run `--dry-run` first to read the plan. Confirming and forcing are separate
decisions: `--confirm` says yes to the plan and skips nothing, and `--force` is
the only way past the Active-RC check. Over REST the split is strict — every
live call carries `confirm: true`, and `force` never stands in for it; see
`unwind-rc` under "Mutations (POST)" in [operator-api.md](operator-api.md).

---

## cancel-rc — abandon an RC branch and reset release-state

`cm/cancel-rc.sh` deletes an in-flight RC's branch and resets the project's
`release-state.md` so it records no Active RC. It retires each approval gate
of the version (`HUMAN-APPROVE-<version>-NNN`) by rewriting the gate's README to
add a `## Retired` section, so no later cut of the version counts it; the gate's
`status.md` and State are left as they are. It leaves every other task folder,
queue files and intake files alone; to unwind those as well, use `unwind-rc`
above.
The full footprint — what it touches and what it leaves — is in its generated
block under [Verb Reference](#verb-reference-generated).

```bash
scripts/cm/cancel-rc.sh --project my-app --key v0.7.17          # execute; asks "Proceed with cancellation of ...? [y/N]"
scripts/cm/cancel-rc.sh --project my-app --key v0.7.17 --yes    # execute without the prompt
```

| Flag | Effect |
|---|---|
| `--project <name>` | Project name. Falls back to `$PGAI_PROJECT_NAME`; required when that is unset. |
| `--key vX.Y.Z` | RC version to cancel. Must match the project's Active RC unless `--force` is given. Required. |
| `--yes` | Answer the confirmation prompt. |
| `--force` | Skip only the Active-RC match check. The named RC's branch and per-RC record are cleaned up, and `release-state.md`, which then names a different RC, is left unchanged. It does not answer the prompt: without `--yes` the command still asks. |

Confirmation and `--force` stay separate here too. Over REST the confirmation
field is `yes: true`, required on every live call; `force` never stands in for
it.

---

## verify-rc-state — check a project's RC state for self-consistency (read-only)

`verify-rc-state.sh` walks a project's state stores and reports where they
disagree with each other: `release-state.md` against the dev tree's branches and
tags, queue entries against task folders on disk, each task's `status.md` state
against its queue marker, cross-task `## Prerequisites` references, and the bundle
invariants. It is the companion to `unwind-rc.sh` — run it after an unwind, and
any time a lane's state looks wrong — and it is strictly read-only.

**Its project is a positional argument, not a `--project` flag.** This is the one
operator verb that takes it that way; typing `--project my-app` here is an
undeclared flag and refuses.

```bash
scripts/verify-rc-state.sh my-app              # warnings and errors only
scripts/verify-rc-state.sh my-app --verbose    # every check, including the passes
scripts/verify-rc-state.sh my                  # abbreviation: resolves to my-app
```

| Argument / flag | Required | Effect |
|---|---|---|
| `<project>` | yes | Positional. Project name, resolved by exact match, then by unambiguous hyphen-boundary prefix — the same exact-then-prefix rule every other operator key uses. |
| `--verbose` | no | Print every check, `OK` included. Without it, only `WARN` and `ERROR` findings and the summary line are printed. |
| `--help`/`-h` | no | Print usage and exit 0. |

Findings print as `[OK]`, `[WARN]`, or `[ERROR]` lines, closing with a summary:

```
verify-rc-state: 0 errors, 14 warnings, 89 ok
```

**Exit codes:** `0` no `ERROR` findings — warnings do not affect the exit code ·
`1` one or more `ERROR` findings · `2` pre-flight failure: no project named, a
name that resolves to no registered project, or an undeclared flag. A missing
or unresolvable project name refuses with a machine key and a runnable remedy,
and prints no findings and no summary line — an unresolved name gets no report
rather than an empty one.

The unwind-and-verify playbook that pairs this verb with `unwind-rc.sh` is in
[OPERATIONS.md](OPERATIONS.md), "Verifying clean state with verify-rc-state.sh."

---

## overwatch-attach-fix-rewrite — unstick a declined OVERWATCH Lane A recovery

`overwatch-attach-fix-rewrite.sh` appends a dated, OVERWATCH-attributed
`## Fix (OVERWATCH rewrite)` block to a bug file: it names the approach that was
implemented and regressed as FORBIDDEN, states the correct direction on its own
terms, and reproduces the ground-truth references verbatim. That block is step
(a) of OVERWATCH's Lane A recovery playbook (`team/roles/OVERWATCH.md`,
"Lane A — bad-fix regression").

**When you reach for it.** A Lane A classification declines its own drill when
the blamed bug does not yet carry that block. The decline is visible as an
`## OVERWATCH Decision` event in the project's `release-state.md` carrying the
key `overwatch.lane-a-rewrite-missing`, and it is not self-clearing: steps
(b)–(e) — unwind, cancel, delete the bundle document, clear the ship-policy HALT
— do not run, and every later firing declines the same way until the rewrite is
attached. Run this verb to attach it. The decline writes no ledger entry, so it
never spends Lane A's single attempt; the next OVERWATCH firing re-classifies
the block and runs the drill.

The two judgment calls are yours. `--forbidden-approach` and
`--correct-direction` are never derived automatically — the whole point of the
block is that a human (or a reasoning-tier agent) has decided which fix was
actually wrong and which is right.

```bash
scripts/overwatch-attach-fix-rewrite.sh --project my-app --kanban-root "$KANBAN_ROOT" \
  --bug-id BUG-NNNN \
  --forbidden-approach "<what was implemented and caused the regression>" \
  --correct-direction "<the correct fix, stated on its own terms>" \
  --ground-truth-ref "<verbatim reference>"
```

| Flag | Required | Effect |
|---|---|---|
| `--project <name>` | yes | Project name as registered in `projects.cfg`. Its `bugs/` directory is where the bug is resolved. |
| `--kanban-root <path>` | yes | Kanban root path. |
| `--bug-id BUG-NNNN` | yes | Short bug id to resolve within the project's `bugs/` directory. Use the id the Lane A decline blamed. |
| `--forbidden-approach "<text>"` | yes | Names, unambiguously, the approach that was implemented and produced the regression. |
| `--correct-direction "<text>"` | yes | States the correct fix on its own terms, not merely the opposite of the forbidden approach. |
| `--ground-truth-ref "<ref>"` | at least one | A verbatim reference the correct direction depends on — a git ref, the exact shipped text being changed. Repeatable; pass the flag once per reference. |
| `--timestamp <iso8601>` | no | ISO 8601 UTC timestamp override. Tests only; defaults to the current time. |
| `--help`/`-h` | no | Print usage and exit 0. |

**Exit 0** means the block was appended. **Exit 1** covers bad input, no bug file
matching `--bug-id`, and the fail-loud preconditions — a bug file with no
existing `## Fix` section, an empty or blank `--forbidden-approach` or
`--correct-direction`, no `--ground-truth-ref` or a blank one. A refused invocation prints its reason to stderr and
writes nothing, so the bug file is left exactly as it was found.

The append never edits in place: the original `## Fix` section is preserved
above the new block, a timestamped copy of the file lands under
`projects/<name>/overwatch/backups/`, and the action is recorded in that
project's OVERWATCH action log. Nothing guards against a second run — it appends
another block — and one attached rewrite already satisfies the precondition.

---

## remove-project — unregister a project, or delete it with --force

`remove-project.sh` takes a project out of the kanban. By default it only
unregisters: the project's entry leaves `projects.cfg`, and `projects/<name>/`
stays on disk, so `add-project` can register it again. `--force` also deletes
the project directory, and that cannot be undone. It also deletes the project's
temp subtree, the temp folder its `temp_dir` setting names (when that folder is
inside the temp root, outside `projects/`, and no other project's `temp_dir`
folder holds it or lies in it), its wake-batch guard and lock-starvation
records under `locks/` and the task-liveness records of its tasks;
`--dry-run --force` lists them.

```bash
scripts/remove-project.sh --project my-app --dry-run   # print the plan
scripts/remove-project.sh --project my-app             # unregister; keep projects/my-app/
scripts/remove-project.sh --project my-app --force     # unregister and delete projects/my-app/
```

| Flag | Effect |
|---|---|
| `--project <name>` | Project name. Not resolved by prefix, so a project that is no longer registered can still be named. Falls back to `$PGAI_PROJECT_NAME`; required when that is unset. |
| `--force` | Also delete `projects/<name>/`. Does not bypass the Active-RC refusal. |
| `--dry-run` | Print the plan and exit without changing anything. |

**A project with an RC in flight is never removed.** When the project's
`release-state.md` records an Active RC, its Active RC field does not
validate, or the file cannot be read or decoded as UTF-8, the command refuses before changing anything: exit 2,
`remove_project.active_rc` (or `remove_project.release_state_invalid`).
`--force` does not get past it, and neither does `--dry-run`, which refuses
the same way. Ship or cancel the RC first, then re-run.

Unregistering a project that is already unregistered succeeds, so the default
form can be repeated safely. Over REST, `force: true` additionally requires a
`confirm` string equal to `remove-project <project>`; see `remove-project`
under "Mutations (POST)" in [operator-api.md](operator-api.md).

---

## install-skills — install staged skills into the provider CLI homes

`install-skills.sh` copies every skill in a source directory into the skill
homes Claude Code and Codex read. A skill is a directory `<skill-name>/`
holding a `SKILL.md`, plus any `scripts/`, `references/` or `assets/` beside
it. The default source is the staging directory, `$KANBAN_ROOT/skills/`.

```bash
scripts/install-skills.sh --list                              # each skill's state per provider (read-only)
scripts/install-skills.sh --dry-run                           # the install plan; writes nothing
scripts/install-skills.sh                                     # install into every provider home
scripts/install-skills.sh --provider claude --force           # overwrite changed claude copies
scripts/install-skills.sh --dir ./my-skills --provider codex  # a flat directory, codex only
```

| Flag | Effect |
|---|---|
| `--dir DIR` | Source directory. Default `$KANBAN_ROOT/skills`. Laid out `<provider>/<skill-name>/SKILL.md`, or, with one `--provider`, flat: `<skill-name>/SKILL.md` for that provider. |
| `--provider P` | `claude`, `codex` or `all` (default `all`): which homes to install into. |
| `--claude-home DIR` | The claude skill home. Default `$CLAUDE_CONFIG_DIR/skills`, or `~/.claude/skills` when `CLAUDE_CONFIG_DIR` is unset. |
| `--codex-home DIR` | The codex skill home. Default `$CODEX_HOME/skills`, or `~/.codex/skills` when `CODEX_HOME` is unset. |
| `--list` | Print each skill as `new`, `same`, `changed` or `invalid` per provider; write nothing. Does not combine with `--dry-run` or `--force`. |
| `--json` | With `--list` only: print the list as JSON, the same object `GET /skills` returns. |
| `--dry-run` | Print the install plan; write nothing. |
| `--force` | Overwrite a changed skill in a provider home. |
| `--help`/`-h` | Print usage and exit 0. |

**States.** Each source skill is compared with `<home>/<skill-name>/`. `new`:
no copy there. `same`: every source file is in the home copy, byte-identical.
`changed`: a source file is missing or differs in the home copy — any file,
not only `SKILL.md`. `invalid`: its `SKILL.md` breaks a front-matter rule; it
is listed with the rule and never installed. A file only the home copy has is
not a difference. On the default staging directory each skill is also marked
`shipped` or `operator-added`.

**Install removes nothing.** A `new` skill is copied as a whole directory and
a `same` one is left alone. A `changed` one is left as is and reported,
because you may have edited your copy; `--force` writes the differing files
over it. Anything that exists only in a provider home stays. An install skips
a provider whose CLI binary (`claude`, `codex`) is not on `PATH`, with a
one-line notice; `--list` lists every requested provider either way.

**Exit codes:** `0` everything installed or was already the same for at least
one provider, the list or plan was printed, or help was shown · `1` a skill file could not be written
into a provider home; skills written before it stay written · `2` usage
error: an unknown argument, an option without its value, an unknown provider,
`--json` without `--list`, `--list` with `--dry-run` or `--force`, a `--dir`
that does not exist, or a flat `--dir` without one `--provider` · `3` a
changed skill was left as is because `--force` was not given
(`skills_install.changed_left`); the remedy is the same command with
`--force`, and `--dry-run` predicts the same code. `3` also when every
requested provider was skipped for its missing CLI binary, so nothing was
installed (`skills_install.nothing_installed`). Exits 1, 2 and 3 print
`error`, `message` and `remedy` on stderr. An invalid skill is reported but
does not change the exit code.

### The staging directory

`$KANBAN_ROOT/skills/<provider>/<skill-name>/` holds the skills this verb
installs. `install.sh` and `upgrade.sh` deposit the skills the kanban ships
there and record them in `$KANBAN_ROOT/.installed-skills`. Every other skill
in the staging directory is yours: install and upgrade never write, rename or
delete it, even with `--force`. Neither script writes a provider home by
itself: this verb does, and `--add-claude-skills` and `--add-codex-skills`
on `install.sh` or `upgrade.sh` run it with `--provider <p> --force` after the
deposit (`install.sh --help`, `scripts/upgrade.sh --help`).

### Adding your own skill

1. Create `$KANBAN_ROOT/skills/<provider>/<skill-name>/SKILL.md`. Its front
   matter carries `name`, equal to the directory name, and a non-empty
   `description` under 500 characters; the instructions follow in Markdown.
   Put any `scripts/`, `references/` or `assets/` beside it. For both CLIs,
   create it under `claude/` and under `codex/`.
2. Run `scripts/install-skills.sh --list`. The skill shows as `new` and
   `operator-added`; `invalid` names the rule it broke.
3. Run `scripts/install-skills.sh` to install it.

```bash
# Example: a claude skill named release-check
mkdir -p "$KANBAN_ROOT/skills/claude/release-check"
cat > "$KANBAN_ROOT/skills/claude/release-check/SKILL.md" <<'EOF'
---
name: release-check
description: Check a project's release state before shipping.
---

# Release check

Run scripts/release-state.sh --project my-app and report the Active RC.
EOF
scripts/install-skills.sh --list --provider claude
scripts/install-skills.sh --provider claude
```

A skill kept outside the staging directory installs the same way, with
`--dir` naming that directory (a flat one with one `--provider`). Over HTTP, `GET /skills` lists the staging
directory read-only; see the Structured reads table in
[operator-api.md](operator-api.md).

---

## install-agents — redeploy the installed version's provider agent files

`install-agents.sh` deploys the agent files of the installed version into the
provider agent homes and touches nothing else. The source is
`$KANBAN_ROOT/subagents/`, where `install.sh` and `upgrade.sh` stage them; the
same files go to every provider. Reach for it when a provider home has lost
its agent files, for example after it was recreated to repair a login: an
`upgrade.sh` to the version already installed is refused, and that refusal
names this command when an `--add-*-agents` flag was passed.

```bash
scripts/install-agents.sh --list                       # each agent file's state per provider (read-only)
scripts/install-agents.sh --dry-run                    # the deploy plan; writes nothing
scripts/install-agents.sh                              # deploy into every provider home
scripts/install-agents.sh --provider codex             # one provider only
scripts/install-agents.sh --provider claude --force    # overwrite changed claude copies
```

| Flag | Effect |
|---|---|
| `--provider P` | `claude`, `codex` or `all` (default `all`): which homes to deploy into. |
| `--claude-home DIR` | The claude agent home. Default `$CLAUDE_CONFIG_DIR/agents`, or `~/.claude/agents` when `CLAUDE_CONFIG_DIR` is unset. |
| `--codex-home DIR` | The codex agent home. Default `$CODEX_HOME/agents`, or `~/.codex/agents` when `CODEX_HOME` is unset. |
| `--list` | Print each agent file as `new`, `same` or `changed` per provider; write nothing. Does not combine with `--dry-run` or `--force`. |
| `--json` | With `--list` only: print the list as JSON, the same object `GET /agents` returns. |
| `--dry-run` | Print the deploy plan; write nothing. |
| `--force` | Overwrite a changed agent file in a provider home. |
| `--help`/`-h` | Print usage and exit 0. |

**States.** Each agent file named in `subagents/MANIFEST.txt` is compared
with `<home>/<name>.md`: `new`, no copy there; `same`, byte-identical;
`changed`, the home copy differs.

**A deploy never prompts.** A `new` file is copied and a `same` one left
alone. A `changed` one is kept and reported, because you may have edited it;
`--force` overwrites it. A file an earlier deploy recorded in
`$KANBAN_ROOT/.installed-subagents` that the manifest no longer names is
removed, the same record `install.sh` and `upgrade.sh` keep. One record
serves both homes: a name the manifest dropped stays in it while either home
still holds the file, so a deploy to one provider and then the other removes
it from both. A deploy skips a provider whose CLI binary is not on `PATH`,
with a warning; `--list` lists every requested provider either way.

**Exit codes:** `0` every file deployed or already the same for at least one
provider, the list or plan was printed, or help was shown · `1` no staged agent files, or an agent home
could not be created or written · `2` usage error · `3` a changed file was
left as is because `--force` was not given; the remedy is the same command
with `--force`, and `--dry-run` predicts the same code. `3` also when every
requested provider was skipped for its missing CLI binary, so nothing was
deployed (`install_agents.nothing_deployed`). Exits 1, 2 and 3 print
`error`, `message` and `remedy` on stderr.

---

## provider-status — each provider as a wake sees it (read-only)

`provider-status.sh` prints one block per provider in `kanban.cfg [providers]
available`, the active one marked `*`. It answers "can the kanban reach its
providers" without a dispatch and without a model call.

```bash
scripts/provider-status.sh          # one block per provider
scripts/provider-status.sh --json   # the same report as one JSON object
```

Each block holds:

- **tool** and **version** — the CLI found on the wake's `PATH`, or `not
  installed`, which is a fact of the report, not an error of the command;
  `unknown (the wake environment could not be loaded)` when the CLI was not
  looked for (see "It sees what a wake sees" below). `--json` carries
  `tool_state` — `found`, `missing` or `unknown` — beside `installed`.
  A CLI that is not also on the `PATH` the scheduled wakes run with (the
  crontab job line's `PATH=` with `shell-env` sourced over it, or the bundled
  scheduler's environment) reads `tool: <path> (not on the scheduler's
  PATH)`, followed by a `remedy:` line naming the `export PATH="<folder>:$PATH"`
  line to add to `shell-env`; when the scheduler's `PATH` cannot be read, the
  CLI is judged on the caller's `PATH` alone (see the `scheduler:` line below);
- **login** — `logged in`, `not logged in` or `unknown`, and the method, from the
  CLI's own status command (`claude auth status`, `codex login status`). A
  key-based Codex provider is the exception: when the Codex configuration
  file a wake reads (`$CODEX_HOME/config.toml`, else `~/.codex/config.toml`)
  has a `model_provider` naming a `[model_providers.<id>]` table with an
  `env_key`, `codex login status` is not asked and the line reads
  `key provider (<VARIABLE> set)`, or names the variable and the root's
  `secrets` and `claude-env` to export it in when it is unset or empty
  (`--json` state `key-provider`). A configuration file that is not valid TOML
  leaves the login check as it is and adds one `warning:` naming the file;
- **paused** — only while the provider's usage-limit pause is in force
  (`provider-pause/<provider>.pause` with its `resumes_at` ahead, the marker
  `why.sh` reads): `paused: at its usage limit until <resumes_at>
  (<signature>); dispatch resumes by itself then`. The marker is read, never
  changed; an ended one changes nothing. `--json` carries `paused_until` on
  every provider (the `resumes_at` text, or `null`);
- **model** and **effort** — what a dispatch would use: the section default
  plus each role that differs, with the `PGAI_<ROLE>_MODEL` and
  `PGAI_<ROLE>_EFFORT` overrides counted for the active provider;
- **sessions** — the agent sessions of that provider running now on this
  host, with role, task ID and pid.

After the blocks, one **`scheduler:`** line states which scheduler drives the
root: `scheduler: crontab`, `scheduler: none configured`, or
`scheduler: bundled scheduler, running (pid N)` / `not running`, followed by
`, last fired <age> ago` when `logs/pseudocron.log` holds a `fired` line.
`crontab` means a crontab job line of this root runs a wake, OVERWATCH sweep
or cleanup script under `<root>/scripts/`: the root written out, in quotes
(`"<root>"/scripts/...` too), through `$HOME`, `~` or a variable the crontab
sets above the line, or changed into first (`cd <root> && bash
scripts/wake-batch.sh`). A comment, another root's line, a relative
`scripts/...` with no `cd` before it, and a line that names the root but runs
none of those scripts do not count. `container-up.sh`, the dashboard's
schedule and the upgrade's crontab Python check read the crontab by the same
rule. When the scheduler's `PATH` was not read because no scheduler is set up, or
because `pseudocron.env` sets no `PATH` and the bundled scheduler is either not
running or running in a process whose environment this host cannot read
(another user's, or one in another pid namespace), a `note:` line says each
tool is judged on the caller's `PATH` only. None of these is a fault, so none
prints a `warning:`; a `warning:` stays for a `PATH` that
cannot be read for a fault, such as the root's `shell-env` failing to apply.
`--json` carries the same state in a top-level `scheduler` object.

**It sees what a wake sees.** The CLIs are asked after `shell-env`,
`claude-env` and `secrets` are loaded by the code the wake uses, so a token
exported from `secrets` counts. A plain shell can therefore disagree with
this command; this command is the one that matches a dispatch. When `secrets` or `claude-env` has a syntax error, or
the script that loads them does not finish in time, no tool is looked for:
each reads `tool: unknown (the wake environment could not be loaded)` with
its login `unknown` (`--json` `tool_state` and login state `unknown`), the
active provider reads not ready, and one `warning:` says why — for a syntax
error the refusal's error key, message and remedy, never a line of the file.

**No credential is printed.** Only the login state and a method from a fixed
list appear, and the version number alone. An account name, email address or
any part of a key or token never does; of a key variable only whether it is
set is asked. No model is called, no server is contacted and nothing is
written: a ready key-based provider is configured, not proven to answer. A
server that refuses the key or cannot be reached shows in the wake's own log
and refusal.

**Exit codes:** `0` the active provider is installed, logged in (a key-based
Codex provider: its key variable set and non-empty), on the scheduler's
`PATH` and not paused · `3` it is not (not installed, its tool unknown
because the wake environment could not be loaded, logged out, login
unknown, key variable unset or empty, not on the scheduler's `PATH`, or
paused at its usage limit) · `2` usage error. A pause on a provider that is
not active shows its line and leaves the exit code alone. Exit 3 makes it
usable as a check before switching providers or after a login
repair. `why.sh --details` shows one line per provider and the `scheduler:`
line from the same report under `== providers ==`, and `GET /providers`
returns the `--json` object.

---

## code-graph — where a symbol is defined, what calls it, what it calls

`code-graph.sh` answers from a project's code graph: an index of a checkout's
definitions and their call, import and source relationships, kept in a cache
outside the checkout. It never writes inside the checkout root. What the
graph indexes, its three states, what the repo map and context pack contain,
which doc mentions it records, and its `[codegraph]` keys are in
[OPERATIONS.md](OPERATIONS.md), "Code graph".

```bash
scripts/code-graph.sh --project my-app status                       # state, coverage, sizes; never builds
scripts/code-graph.sh --project my-app extractors --json            # which extractors read the root; never builds
scripts/code-graph.sh --project my-app search rect                  # definitions whose name contains rect, best first
scripts/code-graph.sh --project my-app search 'rect area' --kind method --limit 5   # both words, methods only, at most 5
scripts/code-graph.sh --project my-app where main                   # where main is defined
scripts/code-graph.sh --project my-app callers main --depth 2       # two levels of callers
scripts/code-graph.sh --project my-app file lib/common.sh           # what one file defines
scripts/code-graph.sh --project my-app impact                       # what the checkout's changes touch
scripts/code-graph.sh --project my-app impact --changed lib/common.sh lib/util.sh --depth 1   # two named files, one caller level
scripts/code-graph.sh --project my-app impact --tests-only          # only the covering test files
scripts/code-graph.sh --project my-app map --budget-lines 40        # the repo map, at most 40 lines
scripts/code-graph.sh --project my-app pack --symbol main --file lib/common.sh   # one symbol and one file's definitions
scripts/code-graph.sh --project my-app docs-for main                # the docs that mention main
scripts/code-graph.sh --project my-app docs-for --file lib/common.sh   # the docs that mention the file or a definition in it
scripts/code-graph.sh --project my-app docs-for --for-changes       # the docs that mention what the checkout's changes touch
scripts/code-graph.sh --project my-app docs-for --unresolved        # every path a doc names that no file has
scripts/code-graph.sh --project my-app refresh                      # re-read the files that changed
scripts/code-graph.sh --project my-app --root /path/to/worktree rebuild   # example path: a task worktree
scripts/code-graph.sh --project my-app health                       # check the dev-tree graph, repair it, record it
scripts/code-graph.sh --project my-app health --no-repair --json   # check and record only; print the record
```

| Subcommand | What it does |
|---|---|
| `search TEXT` | The definitions whose name or qualified name contains every word of TEXT, ASCII letter case ignored, best first. See **search** below. |
| `where SYMBOL` | Where SYMBOL is defined. |
| `callers SYMBOL` | What calls, sources or invokes SYMBOL, each at its call site. |
| `callees SYMBOL` | What SYMBOL calls, sources or invokes, each at its definition. |
| `file PATH` | The definitions in one file, relative to the root or absolute inside it. |
| `tests-for SYMBOL` | The tests that reach SYMBOL. |
| `impact` | What a change touches: the changed symbols, their callers to `--depth`, and the tests that cover any of them. See **impact** below. |
| `map` | The repo map: the root's most-referenced definitions by rank, grouped by file, within `--budget-lines`. See **map and pack** below. |
| `pack` | The context pack of each `--symbol` and `--file`: each definition with its signature, doc line, direct callers, callees and tests, within `--budget-lines`. See **map and pack** below. |
| `docs-for` | The docs that mention a symbol, a file or a change, or every path a doc names that no file has, in one of four forms. See **docs-for** below. |
| `status` | The state and its reason, the root and commit, files indexed of files seen, node and edge counts, each language's coverage and size, the test figures, the docs line, and when the graph was last built and refreshed, then the last health check's `health:` line, read from its record. Never builds. |
| `extractors` | Every registered extractor, shipped or the project's own, with the extensions and interpreters it claims; each language in the root no extractor reads, with why; and each project plugin that failed to load or register. Reads the registry and the root, not the graph, so it answers whatever the graph's state. Never builds. |
| `refresh` | Bring the graph in step with the checkout: re-read files whose content changed, add new files, drop removed ones. With no readable graph, a full build. |
| `rebuild` | Drop the graph and build it again from nothing. |
| `health` | Check the project's dev-tree graph with five probes, repair it within the build time box, and record the verdict. See **health** below. |

The first ten are questions. A question asked of a root with no graph
builds it first, with a note on stderr, then answers. A question never
refreshes a graph that exists, so run `refresh` after the checkout changes.

| Flag | Effect |
|---|---|
| `--project NAME` | Project name. Default `$PGAI_PROJECT_NAME`. |
| `--root PATH` | The checkout root to read. Default the project's `[project] dev_tree_path`. Each root has its own graph. |
| `--json` | Print the result as JSON, the same document the REST twin returns. |
| `--depth N` | How many call levels `callers`, `callees` and `tests-for` walk. Default 1. For `impact`, how many caller levels it walks: default 2, and 0 lists only the changed symbols and their tests. |
| `--changed PATH...` | `impact`, `docs-for --for-changes`: the changed files, one or more after one flag, relative to the root or absolute inside it. Every definition in a named file counts as changed. A second `--changed` is refused (exit 2). |
| `--base REF` | `impact`, `docs-for --for-changes` without `--changed`: the ref git diffs against. Default: see **impact** below. Not read when `--changed` is given. |
| `--tests-only` | `impact`: print only the covering test files. Not with `--json`. |
| `--budget-lines N` | `map`, `pack`: the most lines to print, the coverage line included; a whole number of at least 1. Default: the project's `map_budget_lines` or `pack_budget_lines` when it is positive, else 200 for `map` and 150 for `pack`. |
| `--symbol NAME` | `pack`: a symbol to pack, by name or qualified name. Repeatable. |
| `--file PATH` | `pack`: a file whose definitions to pack, relative to the root or absolute inside it. Repeatable. `docs-for`: the one file whose mentions to list. |
| `--for-changes` | `docs-for`: list the docs that mention a changed symbol or file, the change read from `--changed`, else from git against `--base`. |
| `--unresolved` | `docs-for`: list every path a doc names that no file in the checkout has. |
| `--no-repair` | `health`: probe and record only; build nothing. |
| `--kind KIND` | `search`: keep only definitions of this kind, one of `function`, `method`, `class`, `test`, `module`, `script`. Repeatable; every kind given is kept. Default: all six. |
| `--limit N` | `search`: the most hits to print, a whole number from 1 to 200. Default 20. |
| `--help`/`-h` | Print usage and exit 0. |

Flags may come before or after the subcommand, `--no-repair` included; `--no-repair` exits 2 only with a subcommand other than `health`.

**Output.** A question prints one line per hit, `kind name file:line
[confidence]`, then one coverage line naming every source language in the
root. For example:

```text
function area shapes/geometry.py:4 [clean]
method area shapes/geometry.py:21 [clean]
coverage: python 100% bash 100%
```

Confidence is `clean`, `error-nodes(N)` (the parser recovered from N error
regions) or `unparsed`. Where a language is not indexed, the coverage line
counts what was left out: `coverage: python 100% bash 100% ruby 0% (1 file
not indexed)`. A few lines can stand in for hits or follow them:

- `no indexed file calls greet` — the answer is empty, and every file that could change it was read.
- `incomplete: <reason>` — a file the graph does not read could add a hit, and the reason names it.
- `not indexed: <reason>` — the symbol or file is not in the graph (exit 4). For `callers` and `tests-for`, the call sites the graph knows of the name follow it, one hit line each. When near names exist, `similar: ...` follows.
- `unavailable: <reason>` — the graph is not offered for this project (exit 3).

`status` prints one `label: value` line per figure, each language as
`python: ast, 4 of 4 files indexed (100%), 52 lines, 29 code lines`. `bash:
patterns, ...` there means the tree-sitter bindings would not import and bash
is read by the pattern fallback. `c: no extractor (language pack not
installed), ...` means the optional language pack is absent
([OPERATIONS.md](OPERATIONS.md), "The optional language pack"). A
`plugin failed: <plugin> (<stage>): <error>` line names a project plugin that
failed in the last build ([OPERATIONS.md](OPERATIONS.md), "Project-side
extractors"). `refresh` and `rebuild` print what the build did, then one
`skipped: <module> (<reason>)` line per extractor module that registered
nothing because a library it needs would not import, then the same
`plugin failed:` lines, then the coverage line. The reason names the library
and what becomes of the module's files: they stay with their fallback
extractor (the bash tree-sitter module's files go to the pattern extractor),
or, for the generic tree-sitter module, whose languages no fallback reads, it
names those languages as not read.

`extractors` prints one line per registered extractor, then one per
uncovered language (`uncovered: none` when there is none), then one
`plugin failed:` line per plugin module that failed to load or register. For
example:

```text
extractor: python_ast (python): shipped, extensions .py .pyi, interpreters python
extractor: foo_lines (foo): project, plugin foo_lines, extensions .foo
uncovered: ruby, no extractor, 1 file
uncovered: c, no extractor (language pack not installed), 6 files
```

`--json` prints `{project, root, extractors, uncovered, plugin_failures}`.
Each `extractors` entry has `name`, `language`, `source` (`shipped` or
`project`), `plugin` (the module a project extractor came from), `mode`,
`extensions` and `interpreters`.

**search.** Finds a definition when you know only part of its name; when
you know the exact name, `where` answers it directly. A definition matches
when its name or qualified name contains every whitespace-separated word of
TEXT, ASCII letter case ignored. TEXT is one argument, so quote several words:
`search 'rect area'`. Only `function`, `method`, `class`, `test`, `module` and
`script` definitions are listed. Hits come best first, ASCII letter case
ignored here too: an exact qualified name, an exact name, a name that
starts with the first word, then shorter names. Each further word only
removes hits; it never reorders them.

It prints one `kind qualified_name file:line` line per hit, the signature
after it when the graph has one, at most `--limit` of them (default 20);
then `more: N not shown` when the limit cut the list; then the coverage line.
For example, `search rect --limit 3` on a small Python and bash checkout:

```text
class shapes.geometry.Rectangle shapes/geometry.py:14 class Rectangle
method shapes.geometry.Rectangle.area shapes/geometry.py:21 def area(self)
method shapes.geometry.Rectangle.__init__ shapes/geometry.py:17 def __init__(self, width, height)
more: 2 not shown
coverage: python 100% bash 100%
```

A TEXT no definition matches prints what `where` prints for the same text,
`not indexed: <reason>` with `similar: ...` when near names exist (exit 4).
When definitions match but `--kind` removes every one, the reason names the
kinds asked. A graph that is unavailable prints `unavailable: <reason>`
(exit 3), as for every question. `--json` prints the document
`GET /projects/{name}/codegraph/search` returns; its fields are in
[operator-api.md](operator-api.md).

**impact.** Given the files a change touched, `impact` names the definitions
whose lines changed, their callers to `--depth` (default 2) over call,
import, `source` and invoke edges, and every test that reaches any of them or
imports a changed module. Cycles terminate: each symbol is listed once, at
its nearest depth.

With no `--changed`, the changed files and lines come from `git diff` in the
root against the base, untracked files and uncommitted edits included. The
default base is the merge base of `HEAD` with the project's RC branch
(`rc/vX.Y.Z`, with the project's prefix) while an RC is active, else with its
main branch. A task worktree therefore sees its own work, never the RC's
other commits. `--base REF` diffs against any ref git resolves instead.

The text output is three sections, then the coverage line. For example:

```text
changed:
module c chain/c.py:1 [clean]
function step_c chain/c.py:6 [clean]
not indexed: tools/chain_report.rb
callers (depth 2):
function step_b chain/b.py:6 [clean]
tests:
test test_step_c tests/test_c.py:4 [clean]
incomplete: 2 changed symbols in 1 indexed file, ...
coverage: python 100% ruby 0% (1 file not indexed); changed but not indexed: tools/chain_report.rb
```

An empty section prints `(none)`. A changed file the graph does not read is
listed as `not indexed: PATH`, a deleted one as `deleted: PATH`, and the
coverage line ends naming the files not indexed.

`--tests-only` prints each covering test file once, nearest the change first,
one path per line, for a test runner to take. It prints nothing when no test
covers the change. When the graph cannot answer, its `unavailable:` or
`not built:` line goes to stderr.
The same list fills `{tests_for_changes}` in a project's targeted test
command; see [OPERATIONS.md](OPERATIONS.md), "Project test runners".

**map and pack.** Both read the rank, signature and doc line each definition
was given at build time, so they open no source file. The budget is a hard
cut: the output never has more lines than `--budget-lines`, and the coverage
line is always the last. What each contains and how the budgets resolve are
in [OPERATIONS.md](OPERATIONS.md), "The repo map and the context pack".

`map` keeps the highest-ranked definitions that fit and prints one
`kind qualified_name file:line` line for each, then the signature when the
graph has one. Files are ordered by their best-ranked definition, and each
file's definitions by rank. For example, `map --budget-lines 6` on a small
Python and bash checkout:

```text
function shapes.geometry.area shapes/geometry.py:4 def area(width, height)
class shapes.geometry.Rectangle shapes/geometry.py:14 class Rectangle
function shapes.geometry.perimeter shapes/geometry.py:9 def perimeter(width, height)
function lib/common.sh::log_info lib/common.sh:4
function shapes.report.main shapes/report.py:11 def main()
coverage: python 100% bash 100%
```

`pack` prints each definition the names reach, highest rank first, as a
`map` line followed by indented `doc:` (only when the graph has one),
`callers:`, `callees:` and `tests:` lines, then a `docs:` line naming each
`<doc>:<line>` that mentions the definition, only when a doc does. Each list
shows at most ten, then `and N more`; a hit list with none shows `(none)`.
One `not indexed:` line names every symbol or file the graph does not hold,
then the coverage line closes the pack.
When the budget is too small, the lowest-ranked entries are dropped whole.
For example, `pack --symbol greet --symbol no_such_symbol --file notes.txt`:

```text
function lib/common.sh::greet lib/common.sh:8
  doc: Log a greeting for the name in $1.
  callers: bin/run_report.sh::main bin/run_report.sh:8, tests/test_common.sh tests/test_common.sh:5
  callees: lib/common.sh::log_info lib/common.sh:4
  tests: tests/test_common.sh tests/test_common.sh:5
not indexed: no_such_symbol (symbol), notes.txt (file)
coverage: python 100% bash 100%
```

`--json` prints the result with every entry's `rank`, its full hit lists (not
cut at ten), the budget used and where it came from (`budget.source`), and
`truncated` when the budget left definitions out.

**docs-for.** Lists where the project's Markdown docs name something the
graph holds. It reads the doc mentions the last build or `refresh` recorded,
so `refresh` after editing a doc. Which files are docs and what counts as a
mention are in [OPERATIONS.md](OPERATIONS.md), "Doc links". Give exactly one
form:

| Form | Lists |
|---|---|
| `docs-for SYMBOL` | Each mention of every definition whose name or qualified name is SYMBOL. |
| `docs-for --file PATH` | Each mention of the file itself or of any definition in it. PATH is relative to the root or absolute inside it. |
| `docs-for --for-changes [--changed PATH...] [--base REF]` | Each mention of a changed symbol or a changed file, the change read exactly as `impact` reads it; then each unresolved path that equals a path the change deleted or renamed away, or ends it at a directory boundary (`src/gone.rs` for a deleted `core/src/gone.rs`). |
| `docs-for --unresolved` | Every path a doc names that no file in the checkout has. |

It prints one line per mention, `doc <doc>:<line> <token> -> <kind>
<qualified_name> <file>:<line>` (the token as the doc writes it, then the
definition it names), and one line per unresolved path, `unresolved
<doc>:<line> <path>`. Then come the docs line, `docs: N files, M mentions, U
unresolved`, which counts the whole root's doc tables rather than this
answer, and the coverage line. For example, `docs-for restock` and
`docs-for --unresolved` on a small Python and bash checkout whose docs are
under `manual/`:

```text
doc manual/guide.md:16 restock -> function inventory.stock.restock inventory/stock.py:4
docs: 5 files, 8 mentions, 1 unresolved
coverage: python 100% bash 100%
```

```text
unresolved manual/paths.md:3 scripts/gone.sh
docs: 5 files, 8 mentions, 1 unresolved
coverage: python 100% bash 100%
```

An answer with no mention prints the docs and coverage lines alone and exits
0. A SYMBOL or `--file` the graph does not hold prints `not indexed:
<reason>` (exit 4); the change and unresolved forms never do. When the docs
are off or not indexed, it prints `unavailable: <reason>` (exit 3). `status`
prints the same docs line, or `docs: off` with `doc_links = false`, or
`docs: not indexed (<reason>)` when the last doc pass failed or the graph
cannot answer; a `refresh` runs the doc pass again. `--json` prints the
document `GET /projects/{name}/codegraph/docs-for` returns; its fields are in
[operator-api.md](operator-api.md).

**health.** Runs, on demand, the probes and repairs OVERWATCH's hourly sweep
runs for every project; you never need to run it yourself. Unlike the sweep,
it removes no orphan caches and leaves the operator inbox alone. It checks the
project's dev-tree root only and refuses `--root` (exit 2). It writes the record to
`$KANBAN_ROOT/projects/<name>/codegraph/health.json`, then prints the verdict
line, one line per probe in order (`ok`, `repaired`, `failed: <reason>` or
`not run`), and one line per repair tried, or `repairs: none`. For example,
after a commit the graph had not yet read:

```text
health: repaired, checked 2026-11-11T03:00:00+00:00
built: ok
current: repaired
answers: ok
plugins: ok
headroom: ok
repair: refresh for current: ok (refresh: the graph is available, 0.4 s)
```

The verdicts, probes and repair bound are in [overwatch.md](overwatch.md),
"The code-graph health check". `--no-repair` probes and records without
building, so a fault a repair would fix reads `degraded`. `--json` prints
the record exactly as `health.json` holds it. `status` prints the same
`health:` line from the stored record, or `health: not checked`, and never
probes.

| Exit | Meaning |
|---|---|
| `0` | Answered, an empty answer included; `search` found at least one match; `status` reported; `extractors` listed; `refresh` or `rebuild` built; `health` found the graph `healthy`, `repaired` or `not applicable`, or another build of the root in progress. A failed project plugin's files count as not indexed, so the exit code is the one that coverage gives: `3` when they leave the main language unread. |
| `2` | Usage error: an unknown flag (`code-graph.sh: unknown argument: --X (see code-graph.sh --help)`), a bad subcommand or argument, a malformed or unknown project, a root that is not a directory, or no kanban root in the environment. For `impact` also: a root that is not a git checkout, a `--base` that names no commit (or no default base found), `--changed` given twice, or `--json` with `--tests-only`. For `map` and `pack` also: a `--budget-lines` that is not a whole number of at least 1. For `pack` also: no `--symbol` and no `--file`. For `health` also: `--root`, or `--no-repair` with another subcommand (with `health` it is accepted before or after the subcommand). For `search` also: a blank TEXT, a `--kind` it does not list, or a `--limit` that is not a whole number from 1 to 200, refused before anything is read or built; `--kind` or `--limit` with another subcommand. For `docs-for` also: no form or more than one, `--changed` or `--base` without `--for-changes`, and for `--for-changes` read from git, what `impact` refuses. |
| `3` | The graph is unavailable for this project, and the reason is printed. Either `[codegraph]` settings or the coverage rule it out (nothing is built), no checkout root is configured, or the build failed. `status` exits 3 for an unavailable project too. `extractors` exits 3 only when no usable checkout root is configured. `health` exits 3 when the verdict is `degraded`. `docs-for` also exits 3 when the docs are off (`doc_links = false`) or not indexed. |
| `4` | The symbol or file is not indexed: no file the graph reads defines it, or the file is in a language no extractor reads. A symbol in a file the graph does not read answers `not indexed`, never an empty list of callers; for `callers` and `tests-for` the call sites the graph knows follow the `not indexed:` line. `impact` exits 4 only when every changed file is not indexed; one indexed or deleted file answers 0. `pack` exits 4 only when every name given is not indexed; one indexed name answers 0. `docs-for` exits 4 only in the SYMBOL and `--file` forms. `search` exits 4 when no definition of the kinds asked matches TEXT. |

Refusals print `error`, `message` and `remedy` on stderr.

**Where the cache lives.** Each checkout root gets one directory,
`$KANBAN_ROOT/projects/<name>/codegraph/roots/<root-hash>/`, where
`<root-hash>` is the first 16 hex digits of the sha256 of the root's absolute
path. A built root's graph is the SQLite file `graph.sqlite` in that
directory, and `roots/index.tsv` lists each built root's hash, path, the
commit the graph was built from (empty outside git) and when it was last built
or refreshed. An unavailable build writes `verdict.json` in the directory
instead: the root, commit, time, state and census, with no `graph.sqlite` and
no `roots/index.tsv` line. The dashboard's code-graph rows and
`GET /agent-metrics` read it for an unavailable project's census
(`census_source: last_build`). Worktree teardown and the cleanup sweep remove
a `verdict.json`-only cache all the same.

**Rebuilding.** `refresh` is the everyday step. It reads only what changed and
leaves the graph a full build of the same files would. Run `rebuild` when you
want the graph rebuilt from nothing. The cache is disposable: deleting
`$KANBAN_ROOT/projects/<name>/codegraph/roots/` loses nothing but time, because
the next question or `refresh` builds it again. Its sibling
`codegraph/extractors/` holds the project's own extractors and is not cache.

Over HTTP, every subcommand except `refresh` and `rebuild` has a read-only
`GET /projects/{name}/codegraph/...` route that returns the `--json`
document; `/codegraph/search` takes TEXT as `q` and each `--kind` as a
`kind`, and `/codegraph/health` returns the stored record and never probes or
repairs. See the Structured reads table in [operator-api.md](operator-api.md).

---

## Operator tools — reports, recovery, configuration and housekeeping

The scripts in this section are operator tools that are not census verbs, so
none of them has a block in the generated reference below. A few front a
read-only REST endpoint, and their entries say which. Each entry gives the
tool's purpose, a usage line naming every flag it accepts, and an example you
can run as printed once `shell-env` is sourced. A value marked *example* — a
project name such as `my-app`, a release tag, a timestamp, a path — stands in
for your own.

Tools that delete or overwrite something say exactly what they change, and
show the safe form first: a dry run where the tool has one, otherwise the
command that inspects without writing. Run the safe form, read its output, then
run the real one.

### Reports and inspection

#### agent-timing.sh — average wake time per role

Reads the wake logs' `elapsed=` lines and prints a plain-text table of average
wake time per agent role and project: role, project, average seconds, wake
count, total seconds. Read-only.

```text
Usage: agent-timing.sh [--days N] [--all-time] [--kanban-root <path>] [--help]
```

- `--days N` — only wakes from the last N days. Default: 7.
- `--all-time` — every wake in the logs, whatever its age.
- `--kanban-root <path>` — read a different kanban root than
  `$PGAI_AGENT_KANBAN_ROOT_PATH`.

```bash
$KANBAN_ROOT/scripts/agent-timing.sh --days 30
```

#### measure-starts.sh — count what one batch or one pane starts

Runs one wake batch or one dashboard pane's standalone command once under
`strace -f` and reports what it started: the process starts (forks and clones
that made a process; threads are not counted), every program started, by name
and count, and the Python starts, grouped by the module or script each ran.
Needs `strace` on the host. How to set up a run and read the report:
[OPERATIONS.md](OPERATIONS.md), "Measuring what a batch or a pane starts".

```text
measure-starts.sh --kanban-root DIR --batch ROLE PROJECT [options]
measure-starts.sh --kanban-root DIR --pane WINDOW.PANE [options]
```

- `--kanban-root DIR` — the root the command runs against. Required. Use a
  throwaway root, never a live install: a batch writes its log and ledgers
  under it.
- `--batch ROLE PROJECT` — one batch of `scripts/wake/claude.sh
  --agent=ROLE` for `PROJECT` alone, as `wake-batch.sh` starts it. With
  `DIR/HALT` present it is a halted batch: it loads the start-up path and
  exits at the HALT test.
- `--pane WINDOW.PANE` — one run of that pane's standalone command from the
  dashboard window census. `WINDOW` is the tmux window index or its name
  (`1` or `operator`), `PANE` the pane index (`1.3`). A pane the census does
  not list, or one whose command is an interactive shell, is refused.
- `--variant NAME` — with `--pane`: the census variant of a window with two
  layouts, `merged` or `split` for window 1 (operator) and `release` or
  `document` for window 14 (drill-N). Default: the first in census order,
  `merged` and `release`.
- `--project NAME` — with `--pane`: the project a drill pane renders.
- `--scripts-dir DIR` — the scripts directory whose `wake/claude.sh` or
  `dashboard/` script is run. Default: the one `measure-starts.sh` is in.
- `--timeout SECONDS` — end the run after this long. Default: 300. The
  report then says `timed out` and counts up to that point.
- `--json` — one JSON object instead of the text report.
- `--show-output` — pass the command's own output to stderr. Default:
  discarded.

Exactly one of `--batch` and `--pane` is given. The command runs from `DIR`
with stdin empty, in the calling shell's environment minus every `PGAI_*`
variable but `PGAI_AGENT_KANBAN_TEMP_DIR`, and with
`PGAI_AGENT_KANBAN_ROOT_PATH` and `KANBAN_ROOT` set to `DIR`.

Exit codes: `0` measured (the command's own status is in the report), `1`
usage error, `2` target refused and nothing run, `3` `strace` is not
installed and nothing run. Without `strace` it prints one line and exits 3:

```text
measure-starts.sh: strace is not installed, so nothing was measured; install it with: sudo dnf install -y strace
```

Measure a halted CODER batch in a throwaway root:

```bash
S="$(mktemp -d -p "$PGAI_AGENT_KANBAN_TEMP_DIR" sandbox-XXXXXX)"
mkdir -p "$S/projects/demo" && touch "$S/HALT"
cp "$KANBAN_ROOT/kanban.cfg_example" "$S/kanban.cfg"
$KANBAN_ROOT/scripts/measure-starts.sh --kanban-root "$S" --batch coder demo --json
```

#### project-summary.sh — historical audit report for a project

Reads a project's bugs, priorities, requirements, release notes and task
status files, live and archived (`archive/<project>/`, each item counted once;
each folder's `README.md` and template file are skipped by exact name), and
prints one report: version and release history, requirements
shipped and queued, bug counts by status and severity, priorities, bundles and
recent activity. Read-only. With `--llm` each item's prose summary is one
model call of the active provider's CLI with the `[models.<provider>] summary`
model, run in the wake environment and billed as a wake is; it needs no key
variable of its own. The default offline mode builds every one-liner from file
metadata.

```text
Usage: project-summary.sh [--project <name>|all] [--days N] [--brief] [--all] [--llm] [--format text|md|json] [--output FILE] [--kanban-root <path>] [--help]
```

- `--project <name>` — the project to report on; required when more than one
  is registered. `--project all` adds one section per project plus totals.
- `--days N` — limit the "recent" sections to the last N days.
- `--brief` — counts only. `--all` — no truncation in any section.
- `--llm` — one model call per item, through the active provider's CLI
  (`[providers] active`) built by the provider library as a wake turn is, in
  the wake environment: `shell-env`, `claude-env`, then `AI_AUTH_MODE` and
  `secrets`. The model is `[models.<provider>] summary`, else that section's
  `default`; both empty, no model option is passed and the CLI chooses. A
  call that fails or does not answer within 60 seconds prints one WARNING and
  the item keeps its offline one-liner. With no CLI of the active provider on
  the wake's `PATH` the run refuses before reading any item and exits 1
  (`project_summary.provider_cli_missing`), as it does for a `secrets` or
  `claude-env` with a syntax error. Without `--llm` no `secrets` is read and
  no CLI starts.
- `--format` — `text` (default), `md` or `json`. `--output FILE` writes there
  instead of stdout.

```bash
$KANBAN_ROOT/scripts/project-summary.sh --project my-app --brief   # example project  # doc-lint: skip
```

#### verdict-report.sh — the `why` verdicts as key=value blocks

Prints the same verdict `why.sh` reaches, as machine-readable `key=value`
blocks — one per project, separated by a blank line — instead of `why.sh`'s
sentence. It and `GET /verdicts` resolve through the same function, so a script
reading this output and a REST caller always agree. Read-only.

```text
Usage: verdict-report.sh [--project <name>] [--details] [--help]
```

- No flags — the block of the project `$PGAI_PROJECT_NAME` names, when it is
  set. Only when neither `--project` nor `$PGAI_PROJECT_NAME` is given, every
  registered project, in `projects.cfg` priority order.
- `--project <name>` — that project's block only. A registered project with no
  directory on disk gets an `error=project directory not found` block rather
  than a false `IDLE`.
- `--details` — also print one block per release lock, queue-tail entry and
  pending requirements bundle, plus one posture block. Needs a project:
  `--project`, or `$PGAI_PROJECT_NAME` when `--project` is omitted. With
  neither set it refuses and exits `1`.

```bash
$KANBAN_ROOT/scripts/verdict-report.sh                              # $PGAI_PROJECT_NAME's block if set, else every project's
$KANBAN_ROOT/scripts/verdict-report.sh --project my-app --details   # example project
```

#### collect-reasoning-traces.sh — bundle an agent's task notes

Gathers the task-notes files one agent type wrote to the per-project
task-notes folders (`projects/<name>/logs/training/<agent-type>/`) and prints
them, newest first, as one markdown bundle on stdout, each trace headed by its
project, agent type, filename and timestamp. Read-only; an empty result is not
an error.

```text
Usage: collect-reasoning-traces.sh <agent-type> [--last N] [--project <name>] [--help]
```

- `<agent-type>` — `coder`, `cm`, `tester`, `writer`, `pm` and so on;
  case-insensitive.
- `--last N` — the N most recent traces. Default: 10.
- `--project <name>` — one project only. Default: every registered project.

```bash
$KANBAN_ROOT/scripts/collect-reasoning-traces.sh coder --last 5 > coder-traces.md
```

#### log-filter.sh — colour and de-noise a log for live reading

A filter for watching a wake log: it drops empty and duplicate adjacent lines
and colours errors and `BLOCKED` red, warnings and `WORKING` yellow, `DONE`
green and `WAITING` dim. It reads stdin or a log file named as its argument and
writes to stdout. `TERM=dumb` turns colour off; `PGAI_LOG_FILTER_VERBOSE=1`
turns the noise filter off.

```text
Usage: log-filter.sh [--kanban-root <path>] [--help] [<logfile>]
```

Any other `--` option is ignored rather than refused.

```bash
tail -n 200 -f "$(ls -t "$KANBAN_ROOT"/logs/agents/*.log | head -1)" | "$KANBAN_ROOT/scripts/log-filter.sh"
```

#### list-stale-requirements.sh — find orphaned requirements files

Lists requirements files whose target version is at or below the project's
live version and which have no matching release notes — files that never
shipped and never will as they stand. Each one prints with a recovery hint: the
other project it probably belongs to, when one matches, or deletion if it is
obsolete. Bundle files are never listed. Read-only; moving or deleting a file
it names is your call.

```text
Usage: list-stale-requirements.sh [--project <name>] [--kanban-root <path>] [--no-color] [--help]
```

`NO_COLOR` in the environment also turns colour off.

```bash
$KANBAN_ROOT/scripts/list-stale-requirements.sh --no-color
```

#### claude_session_usage — one Claude session's usage and cost, by part

Reads one Claude CLI session's own records, under `$CLAUDE_CONFIG_DIR/projects`
(default `$HOME/.claude/projects`), and prints its turns, tokens, five-minute
and one-hour cache writes and cost for the wrapper, the role agent and other
subagents, plus a session total. Read-only. It is the reader that fills each
Claude call's `dispatches` entry in `tokens.json`; what it counts and how it
prices is in [OPERATIONS.md](OPERATIONS.md), "The session reader".

```text
usage: python3 -m pgai_agent_kanban.lib.claude_session_usage
       [-h] --role ROLE [--kanban-root PATH] [--pricing-table PATH] SESSION_ID
```

- `SESSION_ID` — the session to read: a `session_id` from a task's
  `tokens.json` `dispatches` entry, its `logs/dispatch-sessions.txt` or its
  `logs/dispatch.jsonl`. Letters, digits, `.`, `_` and `-` only.
- `--role ROLE` — the dispatched role, such as `coder`. Required. A subagent
  whose `agentType` is `ROLE`, in any case, is the role agent; every other
  subagent is in `other_agents`.
- `--kanban-root PATH` — price from `PATH/scripts/lib/token_pricing.json`.
  Default: `$PGAI_AGENT_KANBAN_ROOT_PATH`; with neither set and no
  `--pricing-table`, the run exits `2`.
- `--pricing-table PATH` — price from this `token_pricing.json` instead.

It prints one JSON object on one line: `wrapper`, `role_agent`,
`other_agents` and `total`, each with `turns`, `input`, `output`,
`cache_read`, `cache_write_5m`, `cache_write_1h` and `cost_usd`, and
`cost_source` — `cli` when the total is the CLI's own `cost-state` figure,
`estimated` when it is priced. Exit codes: `0` report printed, `1` no session
records for the id (one line on stderr, nothing on stdout), `2` usage error,
including no kanban root (no `--kanban-root`, `PGAI_AGENT_KANBAN_ROOT_PATH`
unset) and no `--pricing-table`.

Every option, output key and exit code, from an install and from a repository
checkout's root:

```bash
PYTHONPATH="$KANBAN_ROOT" python3 -m pgai_agent_kanban.lib.claude_session_usage --help
python3 team/pgai_agent_kanban/lib/claude_session_usage.py --help
```

Report a task's first call (the task key is an example):

```bash
KEY=CODER-20260611-002-add-login    # example task
SID="$(cut -f1 "$KANBAN_ROOT/projects/my-app/tasks/$KEY/logs/dispatch-sessions.txt" | head -n 1)"
PYTHONPATH="$KANBAN_ROOT" python3 -m pgai_agent_kanban.lib.claude_session_usage "$SID" --role coder
```

#### canary-subagent-prompt.sh — check the CLI's subagent system-prompt flag

Checks, with one model call, whether the installed Claude CLI's hidden
`--append-subagent-system-prompt-file` flag puts a file into a subagent's
system prompt. Run it before setting `kanban.cfg` `[providers]
stack_in_system_prompt = true`, and again after every `claude update`: the
flag is hidden from `claude --help`, so only a run shows whether it still
works. What the key does: [OPERATIONS.md](OPERATIONS.md), "The governance
stack in the system prompt".

```text
USAGE:
  canary-subagent-prompt.sh [--kanban-root PATH] [--timeout SECONDS]
```

- `--kanban-root PATH` — the kanban root whose `logs/` receives the memo and
  whose `shell-env`, `claude-env`, `kanban.cfg` auth mode and `secrets` file
  are loaded. Default: `$PGAI_AGENT_KANBAN_ROOT_PATH`, else the script's own
  install root.
- `--timeout SECONDS` — how long the model call may take. Default: 300.
- `-h`, `--help` — show the help and exit 0.

It first loads the environment a wake gives its provider CLI, by the code
the wake runs: the root's `shell-env`, then its `claude-env`
(`lib/env_bootstrap.sh`), then `AI_AUTH_MODE` and the root's `secrets`
(`wake_secrets_source`, `lib/wake_secrets.sh`). `AI_AUTH_MODE` is a set,
non-empty value in the caller's environment, else `kanban.cfg` `[providers]
ai_auth_mode`, else `oauth`, exported before `secrets` is sourced. The CLI
calls run in that environment, so the model call has the credentials and
settings the wake's provider calls have, in either auth mode. Whatever
`secrets` prints goes to stderr; no value either file sets is printed, logged
or written. The Claude CLI is used whatever `[providers] active` says.

It runs `claude --version`, then one `claude -p` call with `--session-id`,
the flag naming a scratch file that holds a nonce line, and an inline
`--agents` throwaway agent asked to repeat that line from its system prompt.
Neither prompt carries the nonce. It then reads the session's records under
`$CLAUDE_CONFIG_DIR/projects` (default `$HOME/.claude/projects`) with the
session reader. The scratch folder is removed when the run ends.

**PASS** means the nonce is in the subagent's answer, the wrapper's only tool
call is its one subagent call, and the subagent made no tool call. **FAIL**
means the run completed and any of those does not hold, including a CLI that
refuses the flag as an unknown option. It prints `CLI version: <claude
--version>`, `Verdict: PASS|FAIL`, each FAIL reason and `Memo: <path>`.

On a verdict it replaces the memo `<kanban root>/logs/canary-subagent-prompt.json`
with one JSON object: `cli_version`, `verdict`, `time` (UTC), `session_id` and
`reasons`. With the key `true`, each wake batch reads this memo and warns when
it is missing, not `PASS`, or for another CLI version.

Exit codes: `0` PASS (memo written), `1` FAIL (memo written), `2` the canary
could not run, or a usage error — one line on stderr and the memo left as it
was. "Could not run" is no kanban root, a `claude-env` or `secrets` under it
with a bash syntax error (the refusal, `env_bootstrap.claude_env_syntax_error`
or `wake_secrets.syntax_error`, is on stderr and no CLI starts), no `claude`
on PATH, `claude --version` failing, no scratch folder, a `claude -p` that
cannot start, runs past `--timeout` or exits non-zero other
than by refusing the flag, or no wrapper record for the session id. A non-zero
exit is reported with the CLI's own reason: its standard output's last
non-empty line, else its standard error's. A CLI that is not logged in is
named as such, with the remedy: log in, or put the login in
`<kanban root>/secrets`; with `ANTHROPIC_BASE_URL` set and
`ANTHROPIC_AUTH_TOKEN` empty (a private model server with no token), set
`ANTHROPIC_AUTH_TOKEN` there instead, any value if the server asks for none.

```bash
$KANBAN_ROOT/scripts/canary-subagent-prompt.sh
```

#### cost-report.sh — what one project's agent runs cost

Prints a project's token cost for a day, week, month, year, date range or RC:
the total, the split by agent and by model, and a comparison with the
subscription prices in `scripts/lib/token_pricing.json`. It reads the
roll-ups `pm-agent/aggregate_tokens.py` writes, rebuilding one first when it
is missing or older than the task records it is built from; it changes
nothing else. Its REST twin is `GET /costs` (`project`, `month`, `day`, `rc`).

```text
Usage: cost-report.sh [--month YYYY-MM] [--day YYYY-MM-DD] [--rc <version>]
                      [--week [YYYY-Www|current]] [--year [YYYY|current]]
                      [--since YYYY-MM-DD] [--until YYYY-MM-DD]
                      [--last N] [--last-N-days N]
                      [--project <name>] [--csv]
                      [--kanban-root <path>] [-h|--help]
```

- Scope — at most one of `--month`, `--day`, `--rc`, `--week`, `--year`,
  `--last` (alias `--last-N-days`), or `--since` with or without `--until`.
  Default: the current month to date. `--week` and `--year` with no value, or
  `current`, run from the start of the period to today; `--last 1` is today
  only. Days are UTC days.
- `--project <name>` — the project to report on. Required unless
  `$PGAI_PROJECT_NAME` is set.
- `--csv` — CSV rows in a stable column order instead of the text report.
- `--kanban-root <path>` — read a different kanban root than
  `$PGAI_AGENT_KANBAN_ROOT_PATH`.

A scope with no data prints a message and exits 0; a usage error exits 1.

```bash
$KANBAN_ROOT/scripts/cost-report.sh --project my-app --last 7          # example project
$KANBAN_ROOT/scripts/cost-report.sh --project my-app --week 2026-W19 --csv   # example project and week
```

#### metrics-report.sh — RC and day metrics, reliability streaks, inbox counts

Prints the metrics the release machinery records: one RC's or one UTC day's
rollup as JSON, the cumulative `history.csv`, every RC rollup as JSON Lines,
a live tail of RC closes, each project's Hands-off and Clean reliability
streaks, and each project's open operator-inbox count. It changes nothing,
except that an `--rc` or `--day` rollup that is missing or stale is built
first; a missing `--rc` rollup only for a release a task record or
`release-state/<version>.json` names. `GET /projects/{name}/reliability` returns the same
`reliability.json` that `--reliability --format json` prints.

```text
Usage: metrics-report.sh --rc <version> | --day <YYYY-MM-DD> | --csv | --format jsonl | --tail
                         [--project <name>] [--kanban-root <path>]
       metrics-report.sh --reliability [--format json] [--now <iso>] [--project <name>] [--kanban-root <path>]
       metrics-report.sh --inbox [--project <name>] [--kanban-root <path>]
       metrics-report.sh -h|--help
```

- `--rc <version>`, `--day <YYYY-MM-DD>` — print that rollup as JSON. The
  day output adds `inbox_open`, the project's open inbox count.
- `--csv` — print `history.csv`. `--format jsonl` — one JSON object per RC.
  `--tail` — follow `history.csv` with `tail -f`; Ctrl-C stops it.
- `--reliability` — the streak lines the rc-metrics pane shows, for every
  registered project, or one with `--project`. With `--format json` and a
  project, print that project's `reliability.json` as stored. `--now <iso>`
  counts the streak hours to that time instead of now.
- `--inbox` — `<project>: <N> open`, one line per project, or one with
  `--project`.
- `--project <name>` — required (or `$PGAI_PROJECT_NAME`) for every mode but
  `--reliability` and `--inbox`.
- `--kanban-root <path>` — read a different kanban root than
  `$PGAI_AGENT_KANBAN_ROOT_PATH`.

Exit codes: `0` success, `1` usage or configuration error, `2` the requested
data was not found.

```bash
$KANBAN_ROOT/scripts/metrics-report.sh --reliability
$KANBAN_ROOT/scripts/metrics-report.sh --rc v1.4.0 --project my-app   # example release and project
```

#### kanban-status.sh — one project's status in one screen, no tmux

Prints a one-shot status view of a project: version, active RC and last
release, HALT state, the working task, each role's queue counts, a progress
bar, blocked tasks, the quarantined intake count and the resolved
`ship_posture`. It reads only: an absent or unrecognized `ship_posture` reads
as `matrix` and warns on stderr, and the operator inbox question is left to
the OVERWATCH sweep and the release. Its REST twin is `GET /status` (`project`, `no_color`).

```text
Usage: kanban-status.sh --project <name> [--kanban-root <path>] [--no-color] [-h|--help]
```

- `--project <name>` — required unless `$PGAI_PROJECT_NAME` is set. A name no
  `projects.cfg` entry matches is refused on stderr with exit 1, and nothing
  is read.
- `--no-color` — no ANSI colour codes. `TERM=dumb` or `NO_COLOR=1` does the
  same.
- `--kanban-root <path>` — read a different kanban root.

```bash
$KANBAN_ROOT/scripts/kanban-status.sh --project my-app --no-color   # example project
```

#### api-server.sh — start, stop and check the REST API server

Manages the operator REST API: `start` runs the server in its own process
group, writing a pidfile under the kanban root and a log under the framework
temp root. Nothing starts it automatically. It fronts no single endpoint; it
serves all of them, as [operator-api.md](operator-api.md) describes.

```text
Usage: api-server.sh [--kanban-root <path>] <start|stop|status> [--help]
```

- `start` — start the server.
- `stop` — stop it, tracked or orphaned, after checking that the process's
  command line names `pgai_agent_kanban.api.main` and, for an untracked
  server, this kanban root. An unrelated process on the port, or another
  install's server, is refused with exit 1 and nothing is signalled. Then
  confirms the port is free.
- `status` — `running (pid <N>)`; a line naming the process that holds the
  port without a pidfile; or `not running`, with exit 1. Another install's
  server on the port is named with its root, also with exit 1.
- `--kanban-root <path>` — act on a different kanban root.

The port is `PGAI_API_PORT` when set, else `kanban.cfg` `[api] port`, else
8300.

```bash
$KANBAN_ROOT/scripts/api-server.sh status
```

### Quarantined intake

The discovery pipeline moves a bug or priority file it keeps rejecting into the
project's `rejected/` directory, `projects/<name>/rejected/`, beside a
`<filename>.reason` sidecar recording why and where it came from. The hidden
`priority/.rejected/`, `bugs/.rejected/` and `requirements/.rejected/`
directories are the legacy location, used only when discovery has no project
name. The two tools below find and restore quarantined files in either
location; `quarantine-recovery.md`, in the repository checkout, is the full
guide.

#### list-rejected.sh — list quarantined intake files

Prints, per project and directory, each quarantined file with its quarantine
time and the reason it was rejected, followed by the `recover-rejected.sh`
line that restores it. Read-only. Over REST the same listing is
`GET /rejected`.

```text
Usage: list-rejected.sh [--project <name>] [--help]
```

Without `--project` it covers every project. It colours its output only when writing straight to a terminal; `NO_COLOR=1` turns colour off there too.

```bash
$KANBAN_ROOT/scripts/list-rejected.sh --project my-app   # example project
```

#### recover-rejected.sh — return a quarantined file to its queue

Moves one quarantined file back to the intake directory it came from and clears
that file's entry in the rejection counter, so discovery considers it afresh.
It searches `projects/<name>/rejected/` first, then the legacy
`priority/.rejected/`, `bugs/.rejected/` and `requirements/.rejected/`
directories. A file in `rejected/` goes back to the intake directory its
`.reason` sidecar records or, with no usable sidecar, to `bugs/` for a `BUG-`
name and `priority/` for a `PRIORITY-` name; a file in `<dir>/.rejected/` goes
back to `<dir>/`. When the origin cannot be told, the script refuses with
`recover_rejected.origin_unknown` and moves nothing.

```text
Usage: recover-rejected.sh --project <name> --file <filename> [--rename <new-name>] [--help]
```

- `--file` — the file's base name, exactly as `list-rejected.sh` prints it.
- `--rename` — restore it under a corrected name, given as a plain base name
  (no `/`, not `.` or `..`); any other value is refused with
  `recover_rejected.rename_not_basename` and nothing moves. Without it the file
  goes back under the name that was rejected, and the next discovery run
  rejects it again; the script never guesses a name for you.

```bash
$KANBAN_ROOT/scripts/recover-rejected.sh --project my-app \
  --file PRIORITY-7-faster-boot.md --rename PRIORITY-0007-faster-boot.md   # example project and filenames
```

### Waking an agent and the workspace container

#### wake.sh — run one task per project for one agent, now

Runs a wake for one agent that processes at most one task per registered
project, the projects at the same time, and then exits. It is `wake-batch.sh`
with `--max-tasks=1` put in front of your arguments, so the same HALT, lock
and queue rules apply as on a scheduled firing; it runs in the foreground
until every project's task finishes. To fire a wake and return at once, run
`wake-now.sh --agent ROLE --bg`, or `wake-now.sh --all` for every pipeline
agent (the `wake-now` verb in the generated reference below); without `--bg`,
`wake-now.sh --agent ROLE` also runs in the foreground.

```text
Usage: wake.sh --agent=<pm|coder|writer|tester|cm|po> [--max-tasks=N] [--help]
```

`--max-tasks=N` raises the one-task-per-project limit. A bare agent name
(`wake.sh coder`) still works but prints a deprecation warning.

```bash
$KANBAN_ROOT/scripts/wake.sh --agent=coder
```

#### container-shell.sh — interactive shell in the kanban container

Opens an interactive shell in the kanban container, in the kanban root, with
the container's prompt. It is the way into the running container:

- **The managed container runs** (the one `container-up.sh` starts: `--name`,
  else `kanban.cfg [docker] container_name`, else `pgai-kanban`) — it opens the
  shell inside that container with the engine's `exec`, and its first line says
  it attached and names the container.
- **Otherwise** — it starts a temporary container, removed when the shell
  exits, with `$HOME`, the kanban root and the kanban's temp root
  bind-mounted at the same paths inside it, and its first line says it started
  a temporary container. The temp root is `PGAI_AGENT_KANBAN_TEMP_DIR`, else
  `kanban.cfg [paths] tmp_root` / `tmp_subdir`, else `/tmp/pgai_kanban_tmp`;
  it is created on the host (mode 700) when absent and exported into the
  container as `PGAI_AGENT_KANBAN_TEMP_DIR`.

The engine is `kanban.cfg [docker] docker_exe` (docker by default, podman when
set). Without `--build` or `--rebuild` it builds and pulls nothing, and a
temporary container's missing image is refused with the same command plus
`--build` as the remedy; `scripts/container-build.sh` builds images ahead of
time.

```text
Usage: container-shell.sh [OPTIONS]
```

- `--new` — start a temporary container even while the managed one runs.
- `--name` — the managed container to attach to.
- `-t`, `--image-tag` — the image for a temporary container, a `pgai-kanban`
  image, never a base image. Default: `kanban.cfg [docker] image`, else
  `pgai-kanban:latest`.
- `--flavor FLAVOR` — short for `--image-tag pgai-kanban:FLAVOR`; not with
  `--image-tag`.
- `--build` — when the image is missing, build it with
  `scripts/container-build.sh` first, then start it: `pgai-kanban:FLAVOR` from
  that flavor; `pgai-kanban:latest` from the first declared flavor, which then
  holds the tag. A present image is not rebuilt, and only a `pgai-kanban`
  image is ever built. The build reads its checkout from `PGAI_DEV_TREE_PATH`,
  else `kanban.cfg [paths] dev_tree_path`, and is refused
  (`container_build.no_checkout`) when neither names one.
- `--rebuild` — as `--build`, but build even when the image is present.
- `--mount` — an extra bind mount for a temporary container; repeat it for
  more than one.
- `--kanban-root PATH` — override `PGAI_AGENT_KANBAN_ROOT_PATH`.

`--image-tag`, `--flavor`, `--build`, `--rebuild` and `--mount` apply only to
a new container: given while the managed container runs, without `--new`, any
of them is refused with exit 2 and a remedy that adds `--new`.

Exit codes: the shell's own status, or `0` when skipped inside an agent wake;
`1` a missing path, a temp root that cannot be created, no engine, a failed
state query, a temporary container's image missing, not buildable or failing
to build, or an image that is not a
kanban image (its entrypoint is not `/entrypoint.sh`); `2` usage error.

```bash
$KANBAN_ROOT/scripts/container-shell.sh
$KANBAN_ROOT/scripts/container-shell.sh --new --flavor debian --build
```

The five commands below build the kanban's images and run the kanban in one
long-running container. Each prints its full usage with `--help`; the
walkthrough, the mount contract and the cron-or-container rule are in
`docker.md` in the repository checkout. The four `container-*.sh` scripts are
installed under `scripts/` and run the engine `kanban.cfg [docker] docker_exe`
names (docker by default, podman when set); each `--name` defaults to
`kanban.cfg [docker] container_name`, else `pgai-kanban`. `docker/build.sh`
ships in the repository checkout only.

#### container-build.sh — build kanban images from the checkout

Builds kanban images from the installed root. For each flavor it runs the
checkout's `docker/build.sh FLAVOR --tag FLAVOR`, which tags the image
`pgai-kanban:FLAVOR` and leaves `pgai-kanban:latest` where it is. The checkout
is `--dev-tree DIR`, else `PGAI_DEV_TREE_PATH`, else
`kanban.cfg [paths] dev_tree_path`, as `upgrade.sh` resolves it. Before the first build it prints
the checkout and its `VERSION` beside the installed root's `VERSION`, and one
`WARNING` line when they differ; the builds still run. A flavor that fails
does not stop the rest, and the closing lines name each flavor as built or
`FAILED`. Operator-only: inside an agent wake it prints one `SKIPPED` line and
exits 0. See `docker.md`, "Build".

```text
Usage: container-build.sh FLAVOR [FLAVOR ...] [OPTIONS]
       container-build.sh --all [OPTIONS]
       container-build.sh --list [--dev-tree DIR] [--engine docker|podman]
```

- `FLAVOR` — a `docker/FLAVOR/` folder of the checkout holding a Dockerfile
  (`debian`, `rocky9`, `claude-abliterated`), built in the order given.
- `--all` — every flavor the checkout's `team/config/container-images.txt`
  declares, in its order: today all three. A flavor it does not declare is
  built only when named.
- `--latest FLAVOR` — after the builds, point `pgai-kanban:latest` at
  `pgai-kanban:FLAVOR` by tagging that image; nothing is rebuilt.
- `--list` — build nothing: print each flavor, whether it is declared, whether
  `pgai-kanban:FLAVOR` exists, whether `pgai-kanban:latest` names it and when
  the image was created, then the flavor `pgai-kanban:latest` names.
- `--dev-tree DIR` — the checkout to build from.
- `--no-cache`, `--engine docker|podman`, `--uid N`, `--gid N` — passed to
  `docker/build.sh` (below). `--engine` defaults to
  `kanban.cfg [docker] docker_exe`, else `docker`. Without `--uid` a docker
  build uses your host user's id; `--uid` builds for another user.
- `--dry-run` — print each build command, and the tag command `--latest` would
  run, and run nothing.
- `--operator-approved` — accepted and ignored.

**The default tag.** Without `--latest`, `pgai-kanban:latest` stays on the
image it names. When no image holds it, it is set to the first flavor built.

Exit codes: `0` every flavor built, listed, printed or skipped; `1` a flavor
failed or the default tag could not be set, no checkout, engine not on `PATH`,
or the image listing failed; `2` usage error or unknown flavor. `--help` and
`--dry-run` start no engine command.

```bash
$KANBAN_ROOT/scripts/container-build.sh --all --latest debian   # every declared flavor, default tag kept on the flavor the container runs: the rebuild after an upgrade
$KANBAN_ROOT/scripts/container-build.sh claude-abliterated --latest claude-abliterated
$KANBAN_ROOT/scripts/container-build.sh --list
```

#### container-up.sh — run the kanban in its container and start the scheduler

Starts the kanban detached in one named container, starts the scheduler (the
tmux session `pseudocron`) inside it, and waits for the scheduler's first
heartbeat. A container already running with a live scheduler is reported and
left alone; a stopped one of that name is removed and recreated. It refuses
while the invoking user's crontab carries wake lines of this kanban root: the
host runs on cron or the container on pseudocron, never both. Operator-only: inside an agent
wake it prints one `SKIPPED` line and exits 0. See `docker.md`, "Bring
it up".

```text
Usage: container-up.sh [OPTIONS]
```

- `-t`, `--image-tag TAG` — the image to run, a `pgai-kanban` image, never a
  base image. Default: `kanban.cfg [docker] image`, else `pgai-kanban:latest`.
- `--flavor FLAVOR` — short for `--image-tag pgai-kanban:FLAVOR`; not with
  `--image-tag`.
- `--build` — when the image is missing, build it with
  `scripts/container-build.sh` first, then start it: `pgai-kanban:FLAVOR` from
  that flavor; `pgai-kanban:latest` from the first declared flavor, which then
  holds the tag. A present image is not rebuilt, and only a `pgai-kanban`
  image is ever built. The build reads its checkout from `PGAI_DEV_TREE_PATH`,
  else `kanban.cfg [paths] dev_tree_path`, and is refused
  (`container_build.no_checkout`) when neither names one. Without it nothing
  is built or pulled, and a missing image's remedy is the same command with
  `--build`.
- `--rebuild` — as `--build`, but build even when the image is present.
- `--name NAME` — the container name.
- `--mount HOST:CONTAINER` — an extra bind mount; repeatable.
- `--heartbeat-timeout SECONDS` — how long to wait for the first heartbeat.
  Default: 120.
- `--operator-approved` — accepted and ignored.

Exit codes: `0` running with a confirmed heartbeat, already running, or
skipped; `1` refused (this root's host cron wake lines, missing kanban root or `$HOME`,
temp root not creatable, missing image, image not buildable, build failed, not
a kanban image, engine failure) or no heartbeat within the timeout; `2` usage
error.

```bash
$KANBAN_ROOT/scripts/container-up.sh
$KANBAN_ROOT/scripts/container-up.sh --flavor rocky9 --build   # first start: build the image, then run it
```

#### container-down.sh — soft-stop the kanban container

Stops the scheduler so no new wake starts, waits for the agent sessions and
wake drivers already running in the container to finish, then stops and
removes the container. The wait lasts at most
`kanban.cfg [docker] container_stop_timeout_seconds` (default 1800); when it
elapses, whatever is still running is named and the container is stopped
anyway. An absent container is reported and exits 0. A HALT file is never
written or removed. Operator-only: inside an agent wake it prints one `SKIPPED`
line and exits 0. See `docker.md`, "Bring it down: the soft stop".

```text
Usage: container-down.sh [OPTIONS]
```

- `--now` — skip the wait: stop the scheduler, then stop and remove the
  container at once, ending any agent session or wake driver still running.
- `--name NAME` — the container name.
- `--progress-interval SECONDS` — seconds between progress lines while
  waiting (whole seconds, at least 1). Default: 60.
- `--operator-approved` — accepted and ignored.

Exit codes: `0` stopped and removed, absent, or skipped; `1` refused (kanban
root missing, engine missing, or an engine command failed); `2` usage error or
a malformed `container_stop_timeout_seconds`.

```bash
$KANBAN_ROOT/scripts/container-down.sh
```

#### container-status.sh — the kanban container's status (read-only)

Prints one block: the container's state (running, stopped or absent), image,
uptime, the kanban's temp root and whether the container mounts it, whether
the scheduler runs, the age of its last heartbeat, the agent
sessions running in it, and whether the host crontab carries this kanban
root's wake lines — an `ERROR` line when it does while the container runs;
another kanban root's wake lines are not counted. It changes
nothing and runs anywhere, inside an agent wake included. A container started
by an earlier version shows its temp root `not mounted` until restarted with
`container-down.sh`, then `container-up.sh`. See `docker.md`, "Check it".

```text
Usage: container-status.sh [OPTIONS]
```

- `--json` — print the report as one JSON object instead of the block.
- `--name NAME` — the container name.

Exit codes: `0` running with a live scheduler; `3` absent, stopped, or running
without a scheduler; `1` error (kanban root missing, engine missing, an engine
query failed, or the report could not be assembled); `2` usage error.

```bash
$KANBAN_ROOT/scripts/container-status.sh --json
```

#### docker/build.sh — build a kanban image

Builds `docker/<flavor>/Dockerfile` with the repository root as build context,
passing the pinned CLI versions from `docker/cli-versions.env` as build
arguments, and tags the image `pgai-kanban:<flavor>` and `pgai-kanban:latest`.
Run it from the checkout; it is never installed. From the installed root,
`scripts/container-build.sh` runs it for you, one flavor at a time. A real
build is operator-only: inside an agent wake it prints one `SKIPPED` line and
exits 0. See `docker.md`, "Build".

```text
Usage: build.sh FLAVOR [OPTIONS]
```

- `FLAVOR` — a `docker/<flavor>/` directory holding a Dockerfile, such as
  `debian`, `rocky9` or `claude-abliterated`.
- `--tag TAG` — tag `pgai-kanban:TAG` instead of `pgai-kanban:latest`;
  `pgai-kanban:<flavor>` is always added.
- `--repository NAME` — tag into `NAME` instead of `pgai-kanban`
  (`NAME:<flavor>` and `NAME:latest` or `NAME:TAG`), so a test build leaves
  your `pgai-kanban` images untouched.
- `--no-cache` — build without the engine's layer cache.
- `--engine docker|podman` — the engine to build with. Default: when
  `PGAI_AGENT_KANBAN_ROOT_PATH` is exported, `[docker] docker_exe` in that
  root's `kanban.cfg` when set; otherwise `docker`.
- `--uid N` / `--gid N` — build the image's user or group with id `N`. Without
  `--uid` a docker build uses your host user's id (`id -u`), and 1000 when that
  is 0 or 1000; podman keeps 1000. Give `--uid` to build for another user.
  Without `--gid` the group keeps 1000.
- `--dry-run` — print the build command and run nothing.
- `--operator-approved` — accepted and ignored.

Exit codes: `0` built, printed or skipped; `1` pinned versions unreadable or
engine not on `PATH`; `2` usage error or unknown flavor; otherwise the
engine's own exit status when the build fails.

```bash
docker/build.sh debian --dry-run
```

### Long commands

#### run-detached.sh — start a long command detached, then wait on it in bounded calls

Starts any command in the background, fully detached from the caller, and
waits on it in calls that each return after a bounded number of seconds — by
default inside a 120-second tool timeout, so no call needs a timeout of its
own. The command runs in the current directory with the caller's environment;
its stdout and stderr go together to the job's `output.log`. Each job has a
name, unique within the task. It is available to agents and operators alike;
why a wait stays short, the job directory and the two documented runner lines
are in [OPERATIONS.md](OPERATIONS.md), "Long commands: waiting inside the
prompt cache".

```text
Usage: run-detached.sh start [--name N] [--wait] [--seconds S] [--lines L] -- COMMAND [ARG...]
       run-detached.sh wait NAME [--seconds S] [--lines L]
       run-detached.sh status NAME
       run-detached.sh tail NAME [--lines L]
       run-detached.sh stop NAME [--grace S]
       run-detached.sh --help
```

The five forms:

- `start` — starts COMMAND (everything after `--`) and prints its state line.
  With `--wait` it then waits exactly as `wait` does. A name that is still
  running is refused; the directory of a finished, stopped or lost job of that
  name is replaced.
- `wait` — returns as soon as the job ends, or when the wait bound is reached.
  While the job runs it prints the state line and the newest output line; once
  the job has finished, stopped or been lost, the state line and the last
  `--lines` lines.
- `status` — prints the state line.
- `tail` — prints the last `--lines` lines of the output.
- `stop` — when the job is alive, records `stopped`, sends SIGTERM to the
  job's process group and SIGKILL after the grace, then stops anything still
  carrying the job's `PGAI_DETACHED_RUN` value, such as a child that left the
  group. A job that has already ended is not signalled. Then it prints the
  state line.

Flags:

- `--name N` — letters, digits, `.`, `_` and `-`, at most 40 characters.
  Default: generated as `r<N>`.
- `--wait` — (`start`) wait after starting, exactly as `wait` does.
- `--seconds S` — the wait bound, a whole number from 1 to 3600. Default:
  `kanban.cfg [testing] detached_wait_seconds`, else 110. A bound above 110
  needs a tool timeout of at least the bound plus 60 seconds.
- `--lines L` — lines printed from the end of the output, 1 to 400.
  Default: 60.
- `--grace S` — (`stop`) seconds from SIGTERM to SIGKILL, 0 to 120.
  Default: 10.

Every printed line is cut at 500 characters, and one call prints at most
24 KB.

The state line takes one of four shapes:

```text
run NAME: running elapsed=Ss log=PATH
run NAME: finished exit=N elapsed=Ss log=PATH
run NAME: stopped exit=N elapsed=Ss log=PATH
run NAME: lost log=PATH
```

`lost` means no exit status was recorded and neither the job's supervisor nor
its group leader is alive.

| Exit code | Meaning |
|---|---|
| `0` | `wait`, `status`, `start` or `stop` while the job is still running; `tail`. A wait that reaches its bound is a normal exit 0, never an error |
| the command's own status | `wait`, `status`, `start --wait` or `stop` once the job has finished or been stopped; 128 plus the signal number for a job a signal ended |
| `64` | usage error |
| `65` | `start`: a job of that name is still running |
| `66` | no job of that name |
| `67` | the job is lost |
| `71` | the job directory or supervisor could not be created, or `stopped` could not be written |
| `1` | the kanban root could not be resolved; the message names the `shell-env` file to fix |

A command can itself exit with any of these numbers, so the state line, not
the exit code, tells a runner error from the command's own status. Every
runner error from 64 to 71 also prints an `error`, `message` and `remedy`
block on stderr.

```bash
# Example: from a dev tree root, start the gated suites, then wait until the
# state line no longer reads running.
$KANBAN_ROOT/scripts/run-detached.sh start --name gated --wait -- bash team/scripts/run-gated-suites.sh
$KANBAN_ROOT/scripts/run-detached.sh wait gated
$KANBAN_ROOT/scripts/run-detached.sh stop gated   # to abandon the run instead
```

### Probes in a throwaway root

#### sandbox-run.sh — run a command in a throwaway kanban root

Makes a throwaway kanban root, then runs a command in it with every live name
removed and nothing else the caller was given removed. A shell inside a wake
inherits variables that hold resolved paths of the live install — the live
names — and each one outranks the root names for the code that reads it, so a
command started with a scratch root that still carries one acts on the live
install. Use this command for any probe, a command run by hand against a
scratch copy; agents follow
[test-authoring-guidelines.md](test-authoring-guidelines.md), "Live-install
safety".

```text
Usage: sandbox-run.sh --new [--slug WORD]
       sandbox-run.sh --root DIR [--home] -- COMMAND [ARG...]
       sandbox-run.sh --help
```

- `--new` — makes a new sandbox root under the kanban temp root, at
  `<temp root>/harness/WORD/run.XXXXXX`, holding `tmp/`, the marker file
  `.pgai-sandbox-root` and a crontab stand-in, and prints its path as the only
  line on stdout.
- `--slug WORD` — with `--new`: the folder under `harness/` the root is made
  in. Default: `sandbox`. Letters, digits, `.`, `_` and `-`, starting with a
  letter or digit.
- `--root DIR -- COMMAND [ARG...]` — runs COMMAND in sandbox root DIR with the
  environment below. The exit status is COMMAND's: 127 when it cannot be
  found, 126 when it cannot be started.
- `--home` — with `--root`: also sets `HOME` to `DIR/home` (created) and
  removes `CLAUDE_CONFIG_DIR` and `PGAI_PROJECT_NAME`. Use it for a probe of
  `install.sh` or `upgrade.sh`, which write under `$HOME`.
- `-h`, `--help` — prints the options and the live names, and changes
  nothing.

The command started with `--root DIR` gets:

- every live name removed. The list is kept once, in
  `pgai_agent_kanban/lib/sandbox_env.py`; `--help` prints it;
- `KANBAN_ROOT` and `PGAI_AGENT_KANBAN_ROOT_PATH` set to `DIR`, and
  `PGAI_AGENT_KANBAN_TEMP_DIR` set to `DIR/tmp`;
- `PGAI_CRONTAB_CMD` set to `DIR/.sandbox/crontab`, a stand-in that records
  each call in `DIR/.sandbox/crontab-calls.log` and keeps the sandbox's own
  crontab in `DIR/.sandbox/crontab.txt`. It never runs the real `crontab`, so
  your crontab is unchanged;
- every other variable as the caller had it, `PATH`, `PGAI_AGENT_ROLE` and
  `PGAI_GIT_BOUNDARY_GUARD_EVIDENCE_FILE` among them. It never empties the
  whole environment, which would also remove the names the git boundary guard
  needs.

Refusals print the three-part error on stderr; nothing is made and no command
is started.

| Key | Cause | Exit |
|---|---|---|
| `sandbox_run.not_a_sandbox` | `DIR` is not a directory holding `.pgai-sandbox-root`: `--new` did not make it, and it may be a live install. A live install has no marker, so it can never be the target. The remedy makes a new sandbox and runs the same command there. | `1` |
| `sandbox_run.usage` | A command line it cannot read: an unknown argument, `--new` with `--root`, `--slug` without `--new`, `--home` without `--root`, or no command after `--`. | `2` |

A script started with a root and an inherited live path that disagree refuses
with `env.live_path_mismatch` and prints its own command line run through
`sandbox-run.sh` as the remedy: [OPERATIONS.md](OPERATIONS.md), "Environment:
Source-Then-Fail-Loud".

```bash
# Example: a cleanup dry run in a new sandbox root instead of the live install.
S="$($KANBAN_ROOT/scripts/sandbox-run.sh --new)"
$KANBAN_ROOT/scripts/sandbox-run.sh --root "$S" -- bash $KANBAN_ROOT/scripts/cleanup/cleanup.sh --temp-only --dry-run
```

### Releases and pushing

#### cm/finalize-release.sh — push a finished release by hand

The operator's manual publish step after CM has tagged a release. It commits
any release-notes polish that arrived after the release ran (together with a
regenerated `CHANGELOG.md`), then pushes the main branch and the release tag,
and creates a GitHub release when the `gh` CLI is installed and signed in. It
asks for confirmation before pushing. Run it from your own terminal, not from
inside an agent session.

It publishes only for a project registered in `projects.cfg` whose
`project.cfg` names `dev_tree_path` and does not set `push_to_remote = false`;
any other project finalizes locally and contacts no remote. The remote is the
`GIT_REMOTE_NAME` environment variable when set; otherwise the project's own
`project.cfg` `git_remote_name`; otherwise `origin` when that key is absent or
blank. An invalid `git_remote_name` stops the script before any git command,
refused `git_remote_name.invalid` with a remedy naming the fix. Set
`GIT_REMOTE_NAME` on the command line only to override the project's
configured remote for one run.

**Late release-notes polish (Step 2b).** When `release-notes/<version>.md`
has uncommitted changes that arrived after `cm/release.sh` ran, the script
commits that polish together with a regenerated `CHANGELOG.md` and moves the
local release tag onto the new commit, so the tag carries the polished notes.
Anything else that is staged stays staged and out of that commit.
With no pending polish the step does nothing. Before staging anything it
refuses, committing nothing, in three cases:

- HEAD in the dev tree is not the main branch
  (`cm-finalize-release.polish-off-main`): the commit would land on a branch
  the push does not carry. The remedy checks out the main branch and re-runs.
- The tag cannot follow the polish (`cm-finalize-release.polish-would-strand-tag`):
  the tag is not on the main branch's tip, or — for a project that pushes — it
  is already on the remote, so moving it would change a published release.
  The remedy saves the polish as a patch, discards it from the working tree,
  and re-runs; polish belongs before `cm/release.sh`, or in the next release.
- The `CHANGELOG.md` render fails (`cm-finalize-release.changelog-render-failed`).
  The render writes to a scratch file and replaces `CHANGELOG.md` only on
  success, so a failed render leaves the old file byte-for-byte and nothing
  is committed.

```text
Usage: cm/finalize-release.sh [--project <name>] [-y|--yes] [<version-tag>] [--help]
```

- `--project` — falls back to `$PGAI_PROJECT_NAME`; with neither, it refuses.
- `-y`/`--yes` — skip the confirmation prompt.
- `<version-tag>` — the release tag exactly as it exists locally, branch prefix
  included (`ai_v1.5.0` under the `ai_` prefix). Omitted, it uses the newest
  release tag on the local main branch, whatever is checked out (the remote's
  main branch when there is no local one, or when it holds everything the
  local one does).

```bash
$KANBAN_ROOT/scripts/cm/finalize-release.sh --project my-app ai_v1.5.0   # example project and tag
GIT_REMOTE_NAME=upstream $KANBAN_ROOT/scripts/cm/finalize-release.sh --project my-app   # example remote name
```

#### cm/push-watchdog.sh — push what a release left unpushed

For every registered project (or one), pushes local main-branch commits the
remote lacks and release tags (`<branch_prefix>vX.Y.Z`) missing from the
remote, each tag by its explicit ref; no other tag is ever pushed. Once main
is on the remote, it also retries the RC-branch delete a `## Push Lag Event`
lists as still on the remote: only `<branch_prefix>rc/<Version>` for that
event's own version, on that remote; any other listed branch is logged as
skipped, and no other remote branch is deleted. When the event names an
`RC Tip`, the delete is leased on the branch's remote tip and runs only while
that tip is the `RC Tip` commit or an ancestor of it; a branch that gained a
commit is logged as kept. It uses each
project's `git_remote_name` (`origin` when absent or blank). It skips a
halted project, a local-only project (`push_to_remote = false`) and one it
cannot resolve to a dev tree — those last two with one log line each — before
running any git command. Every action and failure is logged to
`projects/<name>/logs/cm-push-watchdog.log`, and a run exits 0 whatever its
pushes do, so a network failure never mails you from cron. `--project` takes a
registered name or an unambiguous prefix; any other name exits 1 with the
`project_resolve.not_found` (or `project_resolve.ambiguous`) block before any
git command runs. The shipped crontab templates do
not include it; add a line yourself if you want it.

```text
Usage: cm/push-watchdog.sh [--dry-run] [--project <name>] [--kanban-root DIR] [--help]
```

```bash
$KANBAN_ROOT/scripts/cm/push-watchdog.sh --dry-run --project my-app   # example project; report only
$KANBAN_ROOT/scripts/cm/push-watchdog.sh --project my-app             # push
```

#### regenerate-changelog.sh — rebuild a CHANGELOG from release notes

Rebuilds a project's `CHANGELOG.md` the way the release renders it: the
release's changelog writer over every `release-notes/v*.md`, newest version
first, the `PUBLISHED` manifest and the project's bug ledger, so the result is
byte-identical to the release's own render of the same notes. It reads
`release-notes/` from the project's dev tree (`dev_tree_path` in
`project.cfg`), where the release writes it, and from the kanban project
folder's `projects/<name>/release-notes/` only when the dev tree has none; it
stops with an error naming both when neither exists. It writes `CHANGELOG.md`
beside the `release-notes/` it read unless `--output` names another path. Like
the release, it writes a Public ID the writer assigns back to its bug file.

Each release's date is the writer's one rule: its `**Release Date:**` line,
else its `**Date:**` line, else `unknown` with one warning to stderr naming
the file. A notes file with neither line still renders.

```text
Usage: regenerate-changelog.sh --project <name> [--output <path>] [--help]
```

```bash
$KANBAN_ROOT/scripts/regenerate-changelog.sh --project my-app --output ./CHANGELOG-preview.md   # example project
```

### Configuration backup and restore

#### export-kanban-config.sh — archive the root configuration

Writes a `.tar.gz` of the kanban root's own configuration — `kanban.cfg`,
`projects.cfg`, `shell-env`, `claude-env`, `pseudocron.cfg`, `pseudocron.env`
and a leftover `active-provider` file the kanban no longer reads, whichever are
present — plus
a `MANIFEST` naming the kanban version and what was included. It reads those
files and changes none of them. The archive is created mode 0600. The
`secrets` file is left out unless you pass `--include-secrets`, which prints a
warning: an archive made that way holds credentials, so move it securely and
never commit it.

```text
Usage: export-kanban-config.sh [--file <path>] [--include-secrets] [--help]
```

Without `--file` the archive is `./kanban-config-export-<UTC timestamp>.tar.gz`.

```bash
$KANBAN_ROOT/scripts/export-kanban-config.sh --file "$HOME/kanban-config.tar.gz"   # example path
```

#### import-kanban-config.sh — restore the root configuration

Restores the files an `export-kanban-config.sh` archive's `MANIFEST` lists into
the kanban root (`secrets` only when the archive includes it). It restores only
the names the export writes: any other `MANIFEST` entry is refused, naming it,
before anything is written. When it writes
`shell-env` it sets the root that file exports as its default to this kanban
root (the archive's names the exporting root), says so, and tells you to
re-source it.

**What it changes.** It writes each listed file into the kanban root. Without
`--force` it first checks every destination, and if any already exists it
lists them all and exits 1 having written nothing; on a root where none exists
it restores them straight away. `--force` overwrites existing files, copying
each one to `<file>.bak-<UTC timestamp>` first. There is no dry-run flag: list
the archive with `tar` to see what it holds, and run without `--force` to see
what it would overwrite.

```text
Usage: import-kanban-config.sh --file <archive> [--force] [--help]
```

```bash
tar -tzf "$HOME/kanban-config.tar.gz"                                                # example path; list contents
$KANBAN_ROOT/scripts/import-kanban-config.sh --file "$HOME/kanban-config.tar.gz"           # restore; refuses to overwrite
$KANBAN_ROOT/scripts/import-kanban-config.sh --file "$HOME/kanban-config.tar.gz" --force   # overwrite, backing up each file
```

#### export-project.sh — archive one project

Writes a `.tar.gz` of a registered project's whole `projects/<name>/` tree
plus, when it exists, its `archive/<name>/` tree with `ARCHIVE-LEDGER.tsv`,
and a `MANIFEST` carrying the kanban version, the project's folder
(`project_root`) and its `projects.cfg` section. It reads the project and changes nothing. A name `projects.cfg`
does not register exits 2. Not
exposed over HTTP: [operator-api.md](operator-api.md), "export-project and
import-project — the one intentional non-parity".

```text
Usage: export-project.sh [--project NAME] [--out FILE] [--kanban-root DIR] [-h|--help]
```

- `--project NAME` — the project to export. Default: `$PGAI_PROJECT_NAME`.
- `--out FILE` — the archive path. Default:
  `./<name>-export-<UTC timestamp>.tar.gz`.
- `--kanban-root DIR` — act on a different kanban root.

```bash
$KANBAN_ROOT/scripts/export-project.sh --project my-app --out "$HOME/my-app.tar.gz"   # example project and path
```

#### import-project.sh — restore a project from its archive

Extracts an `export-project.sh` archive into `projects/<name>/`, and into
`archive/<name>/` when the export carries the project's archive. An imported
project resumes where it left off. `dev_tree_path` and `git_repo_url` are
kept when the recorded dev tree is a git checkout on this host; otherwise
both are blanked and a `NOTICE:` says why. They are also blanked when another
project registered in this kanban root, parked or not, names that checkout,
and the `NOTICE:` names that project; a restore of a still-registered project
under its own name keeps them. The next steps a blanking `NOTICE:` suggests
follow the imported `push_to_remote`, as `create-project.sh`'s do: a project
that pushes is told to run `init-project-git-repo.sh`, a local-only one to
create its base branch in its dev tree, with nothing pushed. A value that is
neither `true` nor `false` pushes nothing, so it gets the local step, which
names the value. Not exposed over
HTTP, for the reason `export-project.sh` gives.

**What it changes.** It writes `projects/<final-name>/` (and
`archive/<name>/`), where `<final-name>` is `--name` when given. Without
`--force`, a destination that already exists is refused with exit 4 before
anything is extracted. `--force` moves the existing directory to
`<dir>.bak-<UTC timestamp>` and deletes nothing; no other project is
touched. The work files record absolute paths into the project's folder, so
the `MANIFEST`'s `project_root` is replaced with `projects/<final-name>/` in
`project.cfg`, `requirements/*.md` and in each task's `README.md`, `status.md`
and every `artifacts/*plan*.json` (a plan whose own `.materialized.<hash>`
receipt sits beside it is left as it is, and an unfinished run's
`.materializing.<hash>` record is renamed to the rewritten plan's hash); in a
plan it rewrites, the import also sets a `project_name` naming the original
project to `<final-name>`. A path in the backslash-quoted form of a PM
ticket's command is written in that form. The paths are changed before the
project is registered. Every other byte is kept,
one that is not UTF-8 included, and one line says how many files changed; nothing is
rewritten when the two folders are the same, and an archive with no
`project_root` changes no paths and prints one `WARNING:`. Without
`--register`, `projects.cfg` is not changed: a `NOTICE:`
prints the entry to add by hand. There is no dry-run flag: list the archive
with `tar`, then run without `--force`.

```text
Usage: import-project.sh --archive PATH [--name NEWNAME] [--register] [--force] [--kanban-root DIR] [-h|--help]
```

- `--archive PATH` — the archive to import. Required.
- `--name NEWNAME` — import under a different project name.
- `--register` — add the project to `projects.cfg` from the archive's
  `MANIFEST`.
- `--force` — replace an existing destination, backing it up first.
- `--kanban-root DIR` — act on a different kanban root.

```bash
tar -tzf "$HOME/my-app.tar.gz"                                                     # example path; list contents
$KANBAN_ROOT/scripts/import-project.sh --archive "$HOME/my-app.tar.gz" --register           # restore and register; refuses to overwrite
$KANBAN_ROOT/scripts/import-project.sh --archive "$HOME/my-app.tar.gz" --register --force   # replace, backing up the existing folder
```

### Cleanup and disk hygiene

#### cleanup/cleanup_logs.sh — prune agent logs and bound the cron logs

Deletes `*.log` files under `$KANBAN_ROOT/logs/agents` that are both under
1024 bytes and at least two whole days old — wake logs with nothing in them —
then bounds the logs:

- each `logs/cron-*.log` larger than `[cleanup] cron_log_max_bytes` (default
  52428800; `PGAI_CLEANUP_CRON_LOG_MAX_BYTES`) is renamed to `.1`, older copies
  shifting, and at most `cron_log_keep` (default 4; `PGAI_CLEANUP_CRON_LOG_KEEP`)
  copies are kept; it is only renamed, so the next cron firing opens a new file;
- `logs/pseudocron.log` is bounded the same way, but copied to `.1` and emptied
  in place, as the running scheduler keeps it open;
- only the `batch_log_keep` newest `logs/agents/*.log` (default 20000;
  `PGAI_CLEANUP_BATCH_LOG_KEEP`) are kept.

It then runs the temp purge (`cleanup.sh --temp-only`), so a sweep skipped for
a held lock is retried the next day. The suggested crontab runs it daily.

**What it changes.** With no arguments it deletes and renames; there is no
confirmation. `--dry-run` (or `DRY_RUN=1` in the environment) lists each file
it would delete or rename and each temp entry it would remove, and changes
nothing.

```text
Usage: cleanup_logs.sh [OPTIONS]
```

```bash
$KANBAN_ROOT/scripts/cleanup/cleanup_logs.sh --dry-run   # list only
$KANBAN_ROOT/scripts/cleanup/cleanup_logs.sh             # delete
```

#### cleanup/purge-old-files.sh — retention purge

Removes files past their retention window: DONE and WONT-DO task folders,
rotated log archives, shipped requirements bundles, and closed bug and priority
files. A task the active RC's bundle references is never purged, and BLOCKED
tasks are kept unless you opt in.

**What it changes.** Nothing by default: without `--apply` it is a dry run that
prints each eligible item tagged `[WOULD PURGE]`. With `--apply` it deletes them
and prints each one tagged `[PURGED]`, and `--archive` first tars everything it
is about to delete to `$KANBAN_ROOT/archive/purge-<timestamp>.tar.gz`, aborting
the whole purge if the tar fails. Every item line also goes to the run log,
`$KANBAN_ROOT/logs/purge-<timestamp>.log`. It needs Python 3.12 or later and
refuses on an older `python3` before listing anything.

```text
Usage: cleanup/purge-old-files.sh [--days N] [--tasks-days N] [--logs-days N] [--bundles-days N] [--bugs-days N] [--priorities-days N] [--project <name>] [--include-blocked] [--apply] [--archive] [--verbose] [--quiet] [--help]
```

- `--days N` — retention for every category. Default: 30.
- `--tasks-days`, `--logs-days`, `--bundles-days`, `--bugs-days`,
  `--priorities-days` — per-category retention. Defaults: 30, 7, 30, 30, 30.
- `--project <name>` — one project only. Default: every project.
- `--include-blocked` — purge BLOCKED task folders too.
- `--verbose` — also print the `[SKIP]` lines for items kept. `--quiet` — no
  item lines, the summary only.

```bash
$KANBAN_ROOT/scripts/cleanup/purge-old-files.sh --project my-app                   # example project; dry run
$KANBAN_ROOT/scripts/cleanup/purge-old-files.sh --project my-app --archive --apply  # archive, then delete
```

#### cleanup-stale-artifact-only-branches.sh — delete empty feature branches

Finds local feature branches left behind by artifact-only tasks — tasks whose
whole deliverable sits in the task folder — that are DONE and carry no commit
of their own beyond the merge-base with the RC branch. Main, develop and RC
branches, prefixed or not, are never candidates.

It works on the git repository in the **current directory**, so run it from
inside the project's dev tree. `--project-root` names the kanban project
folder holding the tasks to scan; without it the script uses
`$PGAI_PROJECT_ROOT`, then the kanban root. The RC branch is the newest
`<branch_prefix>rc/*` branch, then the newest `rc/*`; `--rc` names one.

**What it changes.** Nothing by default: it prints the candidates. With
`--apply` it deletes each one with `git branch -D`. It refuses `--apply`
(exit 2) when a candidate is checked out in a worktree, and exits 3 when it
cannot find an RC branch. It never pushes or fetches.

```text
Usage: cleanup-stale-artifact-only-branches.sh [--apply] [--kanban-root <dir>] [--project-root <dir>] [--rc <branch>] [--help]
```

```bash
cd /srv/checkouts/my-app   # example: the project's dev tree
$KANBAN_ROOT/scripts/cleanup-stale-artifact-only-branches.sh --project-root "$KANBAN_ROOT/projects/my-app"           # list
$KANBAN_ROOT/scripts/cleanup-stale-artifact-only-branches.sh --project-root "$KANBAN_ROOT/projects/my-app" --apply   # delete
```

### Undoing an OVERWATCH action

#### overwatch-revert.sh — restore files from an OVERWATCH backup

Every OVERWATCH action that edits a file first copies it to
`projects/<name>/overwatch/backups/<timestamp>/`. This tool puts the files from
one firing's backup back.

**What it changes.** For the timestamp you name, it copies each backed-up file
back over the file at its original path, newest action first, so a file two
actions touched ends at its content before the firing, and it appends a revert
record to the project's OVERWATCH `actions.log`. The operator inbox is the
exception: only the entries the firing added are removed, so later entries and
answers stay. It runs under the project's repo lock, refusing while another
holder has it, and refuses, restoring nothing, when a target was written after
the firing, unless `--force`. It never deletes a backup, and running it twice
is a logged no-op. `--list` and `--show` only read, and `--dry-run` prints what
would be restored without writing.

```text
Usage: overwatch-revert.sh --project <name> [--kanban-root <path>] [--dry-run] [--force] <timestamp>
       overwatch-revert.sh --project <name> --list
       overwatch-revert.sh --project <name> --show <timestamp>
       overwatch-revert.sh --help
```

`--project` may be left out when `OVERWATCH_PROJECT` is set.

```bash
$KANBAN_ROOT/scripts/overwatch-revert.sh --project my-app --list                            # example project
$KANBAN_ROOT/scripts/overwatch-revert.sh --project my-app --show 2026-05-10T12:00:00Z       # example timestamp
$KANBAN_ROOT/scripts/overwatch-revert.sh --project my-app --dry-run 2026-05-10T12:00:00Z
$KANBAN_ROOT/scripts/overwatch-revert.sh --project my-app 2026-05-10T12:00:00Z              # restore
```

### Workflow plugins

#### validate-workflow.sh — check a workflow plugin before enabling it

Runs the four plugin contract checks against one workflow type: the manifest
(`workflow.cfg` present, required fields set, `status = ready`), every `wf_*`
hook defined in `workflow.sh`, no hook still carrying the scaffold's
`NOT IMPLEMENTED` stub, and valid capability values. Run it after writing a
plugin and before relying on it. Exit 0 means it passes; exit 1 prints the
check that failed and why. Read-only.

```text
Usage: validate-workflow.sh --type <name> [--workflows-dir <dir>] [--help]
```

`--workflows-dir` defaults to `$KANBAN_ROOT/workflows/`.

```bash
$KANBAN_ROOT/scripts/validate-workflow.sh --type release
```

### One-time migrations

Each of these converts state an older install left behind. Both are safe to
re-run, and both have a dry run.

#### migrate/projects-cfg.sh — convert a colon-format projects.cfg to INI

**What it changes.** When `$KANBAN_ROOT/projects.cfg` is still in the old
colon format, it copies it to `projects.cfg.colon-format-backup` and rewrites
`projects.cfg` as INI in place, keeping each project's priority and colour.
An INI file is left untouched. It refuses (exit 2) when that backup already
exists, unless you pass `--force`, which overwrites the backup.

```text
Usage: migrate/projects-cfg.sh [--force] [--dry-run] [--help]
```

```bash
$KANBAN_ROOT/scripts/migrate/projects-cfg.sh --dry-run   # preview
$KANBAN_ROOT/scripts/migrate/projects-cfg.sh             # convert
```

#### migrate/bug-status-done.sh — close items stuck at `running` after they shipped

**What it changes.** For every requirements bundle whose target version has a
tag in the project's dev tree, it rewrites `## Status` from `running` to
`done` in each bug or priority file the bundle lists that a `DONE` task of
that version claims, live or archived. An item the release did not fix is
left alone and reported as `carried (no DONE task claims it)`. Files at any
other status, and files no shipped bundle lists, are left alone. Each project
needs `dev_tree_path` set in its `project.cfg`. Its usage lives in its header
comment.

```text
Usage: migrate/bug-status-done.sh [--dry-run]
```

```bash
$KANBAN_ROOT/scripts/migrate/bug-status-done.sh --dry-run   # preview  # doc-lint: skip
$KANBAN_ROOT/scripts/migrate/bug-status-done.sh             # rewrite  # doc-lint: skip
```

---

## Internal checks

`install.sh` copies every script under the kanban's `scripts/` tree into
`$KANBAN_ROOT/scripts/`, so the install also carries the checks, runners and
helpers the release machinery and the agents use. They are listed here so you
can tell them apart from the operator tools above. Day-to-day operation needs
none of them; the three container-tier runners are the only ones that wait on
you, because agents never run that tier. In the "Who runs it" column, *unit runner* and
*integration runner* are the pre-flight stages of `run-unit-tests.sh` and
`run-integration-tests.sh` (both run on every TESTER verification, the integration runner at every integration level but `off`), and
*pre-merge* is `run-unit-tests.sh --pre-merge`, which CODER and WRITER run
before merging.

**Gates and checks**

| Script | What it checks | Who runs it |
|---|---|---|
| `audit_coding_standards.sh` | One check per directive in the coding standard, reusing the lints that already cover a directive; writes a PASS / FINDINGS / MANUAL-REVIEW-REQUIRED verdict per directive to a results file. | On demand, for a standards audit; no runner calls it. |
| `check_breakage_class.py` | That every Python file parses, every shell script tokenizes, and every first-party import resolves; a failure stops the test run, because results from a tree that cannot compile carry no signal. | Unit and integration runners. |
| `check_docs_citations.py` | That every `docs/` page the installed governance files cite is listed in the docs manifest, so no citation dangles on an installed root. | Unit runner, pre-merge, and CODER/WRITER before merging. |
| `coder-stale-literal-check.sh` | Which tests and recorded fixtures still contain a literal that a diff changed in production code. | CODER, for the `## Stale Literal Risks` section of its status. |
| `generate-icd.sh` | Not a check: regenerates the REST interface description (`docs/api/icd.json`) from the API's own schema. | CODER, after changing a REST request or response model; the ICD freshness lint regenerates the same way to compare. |

**Lints**

| Script | What it checks | Who runs it |
|---|---|---|
| `lint_api_parity.py` | Every operator verb in the census against the tree: each declared REST twin, script and flag/body model exists and matches. | Unit runner. |
| `lint_api_route_docs.py` | That every REST route has a hand-written row and a curl example in `docs/operator-api.md`, and that the page's list of routes that start a process matches the verb census. | Unit runner. |
| `lint_api_route_impl.py` | That a verb's REST route and its script call the same Python function, and that the count of shell-only verbs never rises. | Unit and integration runners, pre-merge. |
| `lint_bash_shared_blocks.py` | A copy of a bash block that lives once in `team/scripts/lib/` (the dashboard `--help` prelude, the OVERWATCH project resolution and bug numbering, the test runners' refusals and `--workers` flag contract, the verify harness, the checkout walk, the release verbs' repository load, the wake entry points' argument loop, the coloured status-line logger), pasted back into a script. | Unit runner, through its unit test. |
| `lint_block_record_sites.py` | Code that sets a task `BLOCKED` without writing its `## Block Record`. | Unit runner. |
| `lint_config_key_coverage.py` | That the `kanban.cfg` and `project.cfg` keys the code reads, the keys their templates (and the `project.cfg` `create-project.sh` writes) scaffold, and the keys the Key Registries accept agree, with each key's stated default, section and commented value matching its registry. | Unit runner. |
| `lint_container_engine_free.py` | That no test in the per-RC suites invokes or probes docker or podman. | Unit and integration runners. |
| `lint_dashboard_hardcode_colors.py` | Raw ANSI or tmux colour literals in the dashboard code instead of the shared palette. | Unit runner. |
| `lint_dashboard_network_git_gate.py` | Any network git command (`fetch`, `pull`, `push`, `clone`, `ls-remote`) in the dashboard scripts. | Unit and integration runners. |
| `lint_doc_command_truth.py` | That every script or verb a document cites exists and answers `--help`, that documented config keys and defaults match the key registries, that dashboard window references match the window census, and that every installed script is named in an operator doc or in this section. | Unit runner, pre-merge. |
| `lint_docker_helper_path.py` | Code that reaches a container engine without the shared helper that logs each use. | Unit and integration runners. |
| `lint_dockerfile_static.py` | The shipped Dockerfiles, as plain text and with no engine, for the shapes that have broken the cold-build lane. | Unit runner. |
| `lint_docstring_coverage.py` | Kanban Python modules, public functions, classes and methods with no docstring, and `add_argument` calls with no `help=`. | Unit runner. |
| `lint_dual_channel_pair.py` | That every error-contract call supplies a real `error`, `message` and `remedy`. | Unit and integration runners. |
| `lint_echo_pipe_grep_q.py` | `echo … \| grep -q` pipelines, which race under `pipefail`; the count may fall but never rise. | Unit and integration runners, pre-merge. |
| `lint_engine_size_dupe.py` | That the decomposed engine files stay under their size limit and no shell function name is defined twice. | Unit and integration runners, pre-merge. |
| `lint_env_bootstrap.py` | That bash and Python entry points resolve the kanban root through the shared bootstrap, and that a bash entry point's source of the bootstrap prelude stops the script when the prelude fails. | Unit and integration runners, pre-merge. |
| `lint_gate_census_compliance.py` | That every gate or refusal carries its census class, the dual-channel error contract and an indexed census anchor. | Unit runner. |
| `lint_governance_byte_budgets.sh` | Each role's assembled governance size against its `kanban.cfg [governance]` budget; reports only. | Unit and integration runners. |
| `lint_halt_scope_writers.py` | Code that creates the fleet-wide root `HALT` file from a function not named as a global halt. | Unit runner. |
| `lint_help_presence.py` | That every operator-facing script answers `--help` or `-h`, apart from a listed set of internal helpers. | Unit and integration runners. |
| `lint_hygiene.py` | The registered hygiene classes, among them provenance: bug IDs, task IDs and version citations in shipped code and prose. | Unit and integration runners; CODER and WRITER before merging; CM over release notes. |
| `lint_icd_compat.py` | That the current REST interface description still contains everything each supported earlier version did. | Unit and integration runners. |
| `lint_icd_freshness.py` | That the checked-in REST interface description matches a fresh regeneration. | Unit and integration runners. |
| `lint_inline_python.py` | Python embedded in bash scripts; the count may fall but never rise. | Unit and integration runners, pre-merge. |
| `lint_lib_function_dedupe.py` | Shell function names defined in more than one `lib/*.sh` file. | `audit_coding_standards.sh`; the runners use `lint_engine_size_dupe.py` instead. |
| `lint_operator_verb_manifest.py` | That the operator verb census matches the scripts and routes it describes, and that every registered API route is covered by a manifest row or by a route entry with a reason in `team/config/operator_verb_census_exempt.txt`. | Unit runner. |
| `lint_orphan_tests.py` | Test files no gated runner collects. | Unit runner. |
| `lint_python_duplicates.py` | Copy-pasted Python function bodies and private copies of shared helpers; the count may fall but never rise. | Unit and integration runners, pre-merge. |
| `lint_python_import_completeness.py` | That every third-party Python import is declared in the requirements files. | Unit runner. |
| `lint_raw_marker_read.py` | Discovery code that decides by reading a queue-marker character instead of the task's own state. | Unit runner. |
| `lint_rc_empty_commits.py` | Non-merge commits on a release branch that change no file. | Integration runner, and the wake's completion gate for each finished task. |
| `lint_runnable_remedy.py` | Error-contract remedies that still carry an angle-bracket placeholder instead of a runnable command. | Unit runner. |
| `lint_section_parsers.py` | Code that finds a markdown `## ` section by matching its heading itself instead of calling the one section reader (`task_status.read_section` or `read_md_field`); sites that read no value are listed in `team/config/section-parser-allowlist.txt`, a value-reading site never is. Reports only. | Unit and integration runners, pre-merge. |
| `lint_skip_bug_gate.sh` | That every skipped test citing a follow-up bug names a bug file that exists. | Unit and integration runners. |
| `lint_status_writer_bypass.py` | Scripts and `pgai_agent_kanban` package modules that edit a task's `## State`, `## Needs Human`, `## Summary` or `## Blockers` directly instead of through the status writer. | Unit runner. |
| `lint_temp_names.py` | That every temp name the code creates is on the temp-name list (`pgai_agent_kanban/lib/temp_names.py`) and every listed name is made by the code or declared, naming each creator whose name is built from a variable unless a `VARIABLE_NAME_SITES` entry of the list accepts it; one entry accepts one call site, so a further identical command in its file is still named. | Unit and integration runners. |
| `lint_test_anti_patterns.py` | The two worst test anti-patterns in the TESTER guidelines, in tests and runtime scripts. | Unit and integration runners. |
| `lint_tester_report_census.py` | Code that parses a TESTER report itself instead of calling the one report parser. | Unit runner. |
| `lint_tracked_ignored.py` | Tracked files that a `.gitignore` rule matches, and tracked generated files (logs, locks, coverage output). | Pre-merge. |
| `lint_upgrade_no_temp_copy_guard.py` | That `upgrade.sh` carries no temp-copy guard variables. | Unit runner. |

**Test runners**

| Script | What it checks | Who runs it |
|---|---|---|
| `run-unit-tests.sh` | The unit suite, after its pre-flight lints; `--files` runs named test files only, `--pre-merge` runs the whole-tree checks for a branch about to merge. | TESTER through `run-gated-suites.sh`; CODER and WRITER with `--files` and `--pre-merge`. |
| `run-integration-tests.sh` | The integration suite, after its pre-flight lints, without its slow tier; `--full` includes the slow tier, `--count` prints how many tests a run selects, `--files` runs named test files only. | TESTER through `run-gated-suites.sh`; CODER and WRITER with `--files`. |
| `run-detached.sh` | Not a check: starts a long command detached and waits on it in calls bounded by `--seconds`, else `kanban.cfg [testing] detached_wait_seconds`, else 110 s; `--help` lists its forms and exit codes. | Any agent or operator running a command that may outlast one tool call. |
| `run-gated-suites.sh` | Both suites at once, splitting the `kanban.cfg [testing] workers` budget, each writing its own exit and findings file, at the project's integration level (`--integration off\|standard\|full`; `off` runs unit alone); writes the level record `integration.level`; `--start` then `--wait` run it detached for a run longer than one tool call. | TESTER, once per RC. |
| `run-cold-build-tests.sh` | The cold-build lane: builds each selected image under each available engine and runs the `tests/cold/` modules against them. | The kanban's own deep-verify hook, run by the operator (container tier); inside an agent wake it skips. |
| `run-gated-tests.sh` | The docker-gated tests against the shipped images. | The operator only (container tier); inside an agent wake it skips. |
| `run-three-host-matrix.sh` | The unit and integration suites on three constructed hosts: the dev tree, an install with no git, a container with no tmux. | The operator only (container tier); inside an agent wake it skips. |

**Verifiers**

| Script | What it checks | Who runs it |
|---|---|---|
| `verify-blocked-task-guard.sh` | That the wake holds dispatch for a project only while its human-gated blocks are systemic. | On demand, as a regression check. |
| `verify-config-loader.sh` | That the config loader loads a valid `kanban.cfg`, treats optional keys as optional, and refuses bad values. | On demand, as a regression check. |
| `verify-install-policy.sh` | `install.sh`'s re-run safety on an existing install, by read-only inspection and a dry run. | On demand, as a regression check. |
| `verify-perproject-devtree-gate.sh` | That the wake's dev-tree presence check is scoped per project. | On demand, as a regression check. |
| `verify-perproject-devtree.sh` | That task worktrees are created in, and torn down from, each project's own dev tree. | On demand, as a regression check. |
| `verify-temp-root-relocation.sh` | That a relocated framework temp root is honoured end to end. It edits the kanban root's `kanban.cfg` and runs both full suites, restoring the file on exit. | On demand, as a regression check. |
| `verify-test-order-independence.sh` | That unit tests give the same results when run in a different order. | On demand. |
| `verify-visibility-pane-widths.sh` | The visibility dashboard's pane widths at several terminal widths, on a private tmux server. | On demand, as a regression check. |
| `verify-worktree-isolation.sh` | The task-worktree lifecycle — create, merge, tear down — against a synthetic repository. | On demand, as a regression check. |

**Helpers in subfolders**

| Script | What it does | Who runs it |
|---|---|---|
| cm/promote_bundled_items.py | Moves each bug or priority file a shipped bundle lists from `running` to `done`, but only when a DONE task claims its fix. | CM's release, and the document workflow's finalize step. |
| `cleanup/test-cleanup.sh` | Lists folders older than 60 minutes and owned by you that the kanban's tests may have leaked: `pgai-test-run.*` scratch roots in `test-runs/` under the kanban temp root, where the unit runner makes them, and directly in the system temp folder or the kanban temp root, where earlier versions made them; and `tmp.*` folders directly in the kanban temp root; removes them with `--delete`. The scheduled temp purge (`cleanup/cleanup.sh`) also removes a `test-runs/pgai-test-run.*` scratch root older than one day that no process works in. Never removed: another program's `/tmp/tmp.*`, another user's folders, anything newer than 60 minutes, a `pgai-test-run.*` scratch root whose runner (named in its `.runner-record`) is still running, and — while any wake lock is held (`locks/repo-wake-*.lock` or `locks/wake-batch-*.lock` naming a running holder) — every listed folder, since a running task may own it; it says how many it left and why, and a later run removes them. Lock files are only read. It also lists the private tmux servers killed test runs left running — a server on a `pgai-test-<pid>-<hex>` socket in your tmux directory or a per-test tmux directory whose `<pid>` is no live process — and with `--delete` ends each and removes its socket, at any age and also while a wake lock is held; a server whose test process is alive, or on a socket under any other name, is never ended. The scheduled temp purge ends such servers once they are older than one day. | On demand, after interrupted test runs. |
| `cleanup/test-stale-artifact-branches.sh` | Smoke tests for `cleanup-stale-artifact-only-branches.sh`. | On demand. |
| `migrations/migrate_v2.22.5_to_v2.23.0.sh` | Seeds the commented `overwatch_resolve` key into every existing project's `project.cfg`. | `upgrade.sh`, through `migrations/run-migrations.sh`, when an upgrade crosses that version. |
| `migrations/migrate_v2.24.7_to_v2.24.8.sh` | Seeds the OVERWATCH queue file into every existing project. | `upgrade.sh`, through `migrations/run-migrations.sh`, when an upgrade crosses that version. |
| `migrations/migrate_v2.50.9_to_v2.51.0.sh` | Rewrites kanban.cfg's `ship_posture = matrix` to `always` and `stop_on_blocked = true` to `false`, printing each revert line; never writes `project.cfg`. | `upgrade.sh`, through `migrations/run-migrations.sh`, when an upgrade crosses that version. |
| `migrations/migrate_v2.53.1_to_v2.53.2.sh` | Seeds the kanban's own `[testing]` runner commands (`targeted_test_command`, `pre_merge_command`), each only when missing, into the `project.cfg` of every registered project whose dev tree is the kanban's own source tree (the repository the script sits in; from an installed root, the configured dev tree): the same directory once symlinks are resolved, or another checkout of the same git repository. The registered name plays no part. Every other project is reported as a skip; no other file is written. The keys and what they add to tickets: `docs/OPERATIONS.md`, "Project test runners". | `upgrade.sh`, through `migrations/run-migrations.sh`, when an upgrade crosses that version. |
| `migrations/migrate_v3.5.6_to_v3.5.7.sh` | Keeps every registered project's ship posture now that `[release] ship_posture` alone sets it: writes `ship_posture = always` into kanban.cfg when the key is absent there, and writes the posture a project ran under before the upgrade into its own `project.cfg` only when it would otherwise resolve to another (typically `matrix` for a lane that pushes to origin). Prints each file written with the edit that reverts it, and one line per unchanged project; leaves retired `ship_posture_confirm_remote` lines in place. `--project <name>` limits the run to that project's own file and never writes kanban.cfg; `--dry-run` previews without writing. The key and its resolution: `docs/OPERATIONS.md`, "Ship posture — shipping through a ship-policy stop". | `upgrade.sh`, through `migrations/run-migrations.sh`, when an upgrade crosses that version. |

---

## Verb Reference (generated)

Every block below is generated by `team/scripts/generate_operator_verb_docs.py` from the operator verb census (`team/config/operator_verbs.manifest`, read through its sanctioned Python reader `team/pgai_agent_kanban/lib/operator_verb_manifest.py`): the **Script**, **Mutates state**, **Idempotence**, **Class** and **REST twin** facts are the verb's census row, and the invocation and flag vocabulary are that verb's own `--help` output. Adding a census row and regenerating is the only edit a new verb needs to appear here. Everything between the `OPERATOR-VERBS-GENERATED` section marker pair -- including the per-verb markers inside it -- is regenerated on every render and must not be hand-edited; run the generator and commit the result instead. Run `python3 team/scripts/generate_operator_verb_docs.py --check` to verify this section still matches the census and every verb's own `--help` output without writing anything; the gated runners run that check as a doc-truth pre-flight, so a census row edited without regenerating is reported.

Each block's **Implementation** line names where the verb's logic lives. `module:<function>` means the script is a thin wrapper over that Python function, and the REST route calls the same function. `shell` means the script itself is the implementation. Three verbs are `shell` by design because their whole job is to start a process: `wake-now`, which fires `wake-batch.sh` for one agent or every pipeline agent and returns; `cold-build-now`, which validates `--project` and execs `deep-verify.sh` for that project; and `deep-verify`, which starts the cold-build lane and reaches every decision around the launch — the scheduled due-check, the ledger, verdict classification and failure-path bug filing — as a `pgai_agent_kanban.deep_verify` function through `pp_run_ops`. The launcher list and each reason are in `team/config/api-route-impl-launchers.txt`, explained under "Launchers" in [operator-api.md](operator-api.md).

<!-- OPERATOR-VERBS-GENERATED:BEGIN section=verb-reference -->
<!-- OPERATOR-VERBS-GENERATED:BEGIN verb=halt -->
#### `halt`

Generated from `scripts/halt.sh --help` and this verb's census row. Do not hand-edit between these markers; run `python3 team/scripts/generate_operator_verb_docs.py` (from the repo root) and commit the result instead.

- **Script:** `scripts/halt.sh`
- **Mutates state:** yes
- **Idempotence:** idempotent
- **Class:** action
- **REST twin:** `POST /operations/halt`
- **Implementation:** `module:pgai_agent_kanban.ops.write.halt`

```text
Usage: halt.sh [OPTIONS]

Create the HALT signal for a project, stopping the wake loop cleanly.

Options:
  --project NAME     Project name (default: $PGAI_PROJECT_NAME)
  --kanban-root DIR  Kanban root to act on, anywhere on the command line (default: $PGAI_AGENT_KANBAN_ROOT_PATH, else this install's shell-env)
  --help, -h         Show this help and exit
```
<!-- OPERATOR-VERBS-GENERATED:END verb=halt -->

<!-- OPERATOR-VERBS-GENERATED:BEGIN verb=unhalt -->
#### `unhalt`

Generated from `scripts/unhalt.sh --help` and this verb's census row. Do not hand-edit between these markers; run `python3 team/scripts/generate_operator_verb_docs.py` (from the repo root) and commit the result instead.

- **Script:** `scripts/unhalt.sh`
- **Mutates state:** yes
- **Idempotence:** idempotent
- **Class:** action
- **REST twin:** `POST /operations/unhalt`
- **Implementation:** `module:pgai_agent_kanban.ops.write.unhalt`

```text
Usage: unhalt.sh [OPTIONS]

Remove the HALT signal for a project, allowing the wake loop to resume.

Options:
  --project NAME     Project name (default: $PGAI_PROJECT_NAME)
  --kanban-root DIR  Kanban root to act on, anywhere on the command line (default: $PGAI_AGENT_KANBAN_ROOT_PATH, else this install's shell-env)
  --help, -h         Show this help and exit
```
<!-- OPERATOR-VERBS-GENERATED:END verb=unhalt -->

<!-- OPERATOR-VERBS-GENERATED:BEGIN verb=halt-global -->
#### `halt-global`

Generated from `scripts/halt-global.sh --help` and this verb's census row. Do not hand-edit between these markers; run `python3 team/scripts/generate_operator_verb_docs.py` (from the repo root) and commit the result instead.

- **Script:** `scripts/halt-global.sh`
- **Mutates state:** yes
- **Idempotence:** idempotent
- **Class:** action
- **REST twin:** `POST /operations/halt-global`
- **Implementation:** `module:pgai_agent_kanban.ops.write.halt_global`

```text
Usage: halt-global.sh [OPTIONS]

Create the global HALT — stops all projects at next wake.

Options:
  --kanban-root DIR  Kanban root to act on, anywhere on the command line (default: $PGAI_AGENT_KANBAN_ROOT_PATH, else this install's shell-env)
  --help, -h         Show this help and exit

  Global HALT is created at ${KANBAN_ROOT}/HALT.
  Idempotent.  Reverse with unhalt-global.sh.
```
<!-- OPERATOR-VERBS-GENERATED:END verb=halt-global -->

<!-- OPERATOR-VERBS-GENERATED:BEGIN verb=unhalt-global -->
#### `unhalt-global`

Generated from `scripts/unhalt-global.sh --help` and this verb's census row. Do not hand-edit between these markers; run `python3 team/scripts/generate_operator_verb_docs.py` (from the repo root) and commit the result instead.

- **Script:** `scripts/unhalt-global.sh`
- **Mutates state:** yes
- **Idempotence:** idempotent
- **Class:** action
- **REST twin:** `POST /operations/unhalt-global`
- **Implementation:** `module:pgai_agent_kanban.ops.write.unhalt_global`

```text
Usage: unhalt-global.sh [OPTIONS]

Remove the global HALT — resumes all projects at next wake.

Options:
  --kanban-root DIR  Kanban root to act on, anywhere on the command line (default: $PGAI_AGENT_KANBAN_ROOT_PATH, else this install's shell-env)
  --help, -h         Show this help and exit

  Global HALT is removed from ${KANBAN_ROOT}/HALT.
  Idempotent.  Set global HALT with halt-global.sh.
```
<!-- OPERATOR-VERBS-GENERATED:END verb=unhalt-global -->

<!-- OPERATOR-VERBS-GENERATED:BEGIN verb=halt-after -->
#### `halt-after`

Generated from `scripts/halt-after.sh --help` and this verb's census row. Do not hand-edit between these markers; run `python3 team/scripts/generate_operator_verb_docs.py` (from the repo root) and commit the result instead.

- **Script:** `scripts/halt-after.sh`
- **Mutates state:** yes
- **Idempotence:** idempotent
- **Class:** action
- **REST twin:** `POST /operations/halt-after`
- **Implementation:** `module:pgai_agent_kanban.ops.write.halt_after`

```text
Usage: halt-after.sh [OPTIONS]

Arm the HALT-AFTER soft-drain signal for a project.

Options:
  --project NAME     Project name (default: $PGAI_PROJECT_NAME)
  --key TOKEN        Drain event token: rc (default), rc:vX.Y.Z, pm, coder, writer, tester or cm; any other token is refused (exit 2)
  --until vX.Y.Z     Release version boundary (a leading 'v' is optional)
  --kanban-root DIR  Kanban root to act on, anywhere on the command line (default: $PGAI_AGENT_KANBAN_ROOT_PATH, else this install's shell-env)
  --help, -h         Show this help and exit

The --key flag sets the drain event token (default: rc).
Supported tokens: rc  rc:vX.Y.Z  pm  coder  writer  tester  cm (any case)
Any other token is refused (exit 2) and nothing is written.
--until vX.Y.Z arms the versioned rc:vX.Y.Z token directly (rc scope only).
```
<!-- OPERATOR-VERBS-GENERATED:END verb=halt-after -->

<!-- OPERATOR-VERBS-GENERATED:BEGIN verb=defer -->
#### `defer`

Generated from `scripts/defer.sh --help` and this verb's census row. Do not hand-edit between these markers; run `python3 team/scripts/generate_operator_verb_docs.py` (from the repo root) and commit the result instead.

- **Script:** `scripts/defer.sh`
- **Mutates state:** yes
- **Idempotence:** idempotent
- **Class:** action
- **REST twin:** `POST /operations/defer`
- **Implementation:** `module:pgai_agent_kanban.ops.write.defer`

```text
Usage: defer.sh [OPTIONS]

Arm the DEFER-LOW-BUGS deferral campaign for a project, until the named release ships.

Options:
  --project NAME     Project name (default: $PGAI_PROJECT_NAME)
  --until vX.Y.Z     Release version boundary (a leading 'v' is optional)
  --kanban-root DIR  Kanban root to act on, anywhere on the command line (default: $PGAI_AGENT_KANBAN_ROOT_PATH, else this install's shell-env)
  --help, -h         Show this help and exit

Writes PROJECT_ROOT/DEFER-LOW-BUGS carrying the validated until= target.
See undefer.sh to clear the campaign and why.sh to see the posture it produces.
```
<!-- OPERATOR-VERBS-GENERATED:END verb=defer -->

<!-- OPERATOR-VERBS-GENERATED:BEGIN verb=undefer -->
#### `undefer`

Generated from `scripts/undefer.sh --help` and this verb's census row. Do not hand-edit between these markers; run `python3 team/scripts/generate_operator_verb_docs.py` (from the repo root) and commit the result instead.

- **Script:** `scripts/undefer.sh`
- **Mutates state:** yes
- **Idempotence:** idempotent
- **Class:** action
- **REST twin:** `POST /operations/undefer`
- **Implementation:** `module:pgai_agent_kanban.ops.write.undefer`

```text
Usage: undefer.sh [OPTIONS]

Clear the DEFER-LOW-BUGS deferral campaign for a project (idempotent).

Options:
  --project NAME     Project name (default: $PGAI_PROJECT_NAME)
  --kanban-root DIR  Kanban root to act on, anywhere on the command line (default: $PGAI_AGENT_KANBAN_ROOT_PATH, else this install's shell-env)
  --help, -h         Show this help and exit

Running this against a project with no campaign file in force succeeds
and reports there was nothing to clear.
```
<!-- OPERATOR-VERBS-GENERATED:END verb=undefer -->

<!-- OPERATOR-VERBS-GENERATED:BEGIN verb=deep-verify -->
#### `deep-verify`

Generated from `scripts/deep-verify.sh --help` and this verb's census row. Do not hand-edit between these markers; run `python3 team/scripts/generate_operator_verb_docs.py` (from the repo root) and commit the result instead.

- **Script:** `scripts/deep-verify.sh`
- **Mutates state:** yes
- **Idempotence:** non-idempotent
- **Class:** action
- **REST twin:** `POST /operations/deep-verify`
- **Implementation:** `shell`

```text
Usage: deep-verify.sh [OPTIONS]

Run a project's deep-verify hook, record the verdict and file one bug per failed check.

Options:
  --project NAME     Project name (default: $PGAI_PROJECT_NAME)
  --dry-run          Print the resolution line and the hook command it would run; run and write nothing
  --kanban-root DIR  Kanban root to act on, anywhere on the command line (default: $PGAI_AGENT_KANBAN_ROOT_PATH, else this install's shell-env)
  --help, -h         Show this help and exit
  --scheduled        Weekly, off-hours mode for cron/pseudocron: run only when due
                     (see below); without --project, every active project.
  -- HOOK-ARGUMENTS  Every word after a bare -- is passed to the hook unchanged.

Form: deep-verify.sh --project NAME [--scheduled] [--dry-run] [-- HOOK-ARGUMENTS...]

--image and --operator-approved are hook options (the kanban's own hook reads
them), not options of this command: given before the bare -- they are refused,
nothing runs, and the remedy printed is the same command with them after --.

The hook is the first of: project.cfg [hooks] deep_verify_hook (a path,
absolute or relative to the dev tree); projects/<name>/hooks/deep-verify.sh;
<dev tree>/.pgai/hooks/deep-verify.sh when [hooks] allow_in_repo_hooks = true.
The first line printed names it: 'deep-verify hook: <path> (source:
cfg|kanban-side|in-repo)' or 'deep-verify hook: none configured' (then
nothing runs, nothing is recorded, exit 0).

The hook runs with the commit under test as its working directory
(PGAI_DEV_TREE_PATH, else the project's dev tree), in its own process
group under [hooks] deep_verify_hook_timeout_seconds (default 3600), with
PGAI_PROJECT_NAME, PGAI_PROJECT_ROOT, PGAI_DEV_TREE_PATH, PGAI_KANBAN_ROOT,
PGAI_DEEP_VERIFY_VERSION, PGAI_DEEP_VERIFY_COMMIT and PGAI_DEEP_VERIFY_LOG_DIR
(a new folder for the run under projects/<name>/logs/deep-verify/, where its
output is saved). Its output is shown prefixed '[hook deep-verify] '.

Result lines it prints decide the verdict: 'DEEP-VERIFY-FAIL <check> ::
<reason> :: <log path>', 'DEEP-VERIFY-PARTIAL <reason>', 'DEEP-VERIFY-NOTE
<text>'. passed = exit 0 and neither fail nor partial lines; failed = fail
lines, or a non-zero exit (one check named 'hook'); partial = partial lines
and no failed check; timed-out = the limit passed (one check named 'hook').
Each run that ran the hook appends one record to
$KANBAN_ROOT/projects/<name>/deep-verify-ledger.md, and each failed check
files one bug in the project's bugs/ folder, or cites the open, running or
needs-operator bug already naming that check.

--scheduled resolves the hook first: with none it prints the resolution line
and stops, at no cost. It then reads [release] deep_verify (weekly|off;
true|false are aliases) and deep_verify_offhours_window from project.cfg,
then kanban.cfg, then the default (weekly; 03:00-03:59); a run that is not
due starts nothing and exits 0 after one narration line. A due run passes
the hook project.cfg [hooks] deep_verify_scheduled_args (default empty),
split as POSIX shell words, ahead of any words after --. Without --project
it runs once per active project and exits 1 when any of those runs did.

Example: scripts/deep-verify.sh --project my-app -- --quick 'two words'

Exit codes: 0 = verdict passed or partial, or no hook configured, the
hook skipped as missing or not executable, --dry-run, or a scheduled run
not due (no record written); 1 = verdict failed or timed-out (a bug per
failed check filed or cited), or the record could not be written, or
refused: --image or --operator-approved before the bare --, unregistered
--project, a non-executable in-repo hook, a python3 older than 3.12, an
unwritable log folder, an unreadable result, an unrecognized [release]
deep_verify value, or [hooks] deep_verify_scheduled_args that is not shell
words.
```
<!-- OPERATOR-VERBS-GENERATED:END verb=deep-verify -->

<!-- OPERATOR-VERBS-GENERATED:BEGIN verb=cold-build-now -->
#### `cold-build-now`

Generated from `scripts/cold-build-now.sh --help` and this verb's census row. Do not hand-edit between these markers; run `python3 team/scripts/generate_operator_verb_docs.py` (from the repo root) and commit the result instead.

- **Script:** `scripts/cold-build-now.sh`
- **Mutates state:** yes
- **Idempotence:** non-idempotent
- **Class:** action
- **REST twin:** `POST /operations/cold-build-now`
- **Implementation:** `shell`

```text
Usage: cold-build-now.sh [OPTIONS]

Run the cold-build lane on demand, outside any RC.

Options:
  --project NAME     Project name (default: $PGAI_PROJECT_NAME)
  --kanban-root DIR  Kanban root to act on, anywhere on the command line (default: $PGAI_AGENT_KANBAN_ROOT_PATH, else this install's shell-env)
  --help, -h         Show this help and exit
  --image NAME       Passed to the project's deep-verify hook (repeatable): a
                     flavor declared in team/config/container-images.txt,
                     any other docker/<flavor>/Dockerfile named explicitly,
                     or all (the declared images only). Default: kanban.cfg
                     [release] container_images.
  --operator-approved  Passed to the hook: operator authorization, same as
                     PGAI_CONTAINER_TIER=1.

A named alias for deep-verify.sh: it passes --project NAME on, with
--image and --operator-approved after a bare --, so they reach the
project's deep-verify hook. The kanban's own hook
(harness/deep-verify-hook.sh) runs the setup matrix first, then the
cold-build lane for the images named; deep-verify.sh records the verdict in
$KANBAN_ROOT/projects/<name>/deep-verify-ledger.md and files one bug per
failed check. With no hook for the project nothing runs (exit 0).

Operator-only: without PGAI_CONTAINER_TIER=1 or --operator-approved, or
from inside an agent wake, the kanban's hook runs no lane and the run is
recorded partial -- or failed when a setup-matrix cell failed, since the
matrix runs first on every run. Operator form, e.g.:
  PGAI_CONTAINER_TIER=1 scripts/cold-build-now.sh --project pgai-agent-kanban --image all

Exit codes: deep-verify.sh's own -- 0 = verdict passed or partial, or no
hook configured or the hook skipped (no record); 1 = verdict failed or
timed-out (a bug per failed check filed or cited), the record could not
be written, or refused (e.g. --project not a registered project).
```
<!-- OPERATOR-VERBS-GENERATED:END verb=cold-build-now -->

<!-- OPERATOR-VERBS-GENERATED:BEGIN verb=wake-now -->
#### `wake-now`

Generated from `scripts/wake-now.sh --help` and this verb's census row. Do not hand-edit between these markers; run `python3 team/scripts/generate_operator_verb_docs.py` (from the repo root) and commit the result instead.

- **Script:** `scripts/wake-now.sh`
- **Mutates state:** yes
- **Idempotence:** non-idempotent
- **Class:** action
- **REST twin:** `POST /operations/wake-now`
- **Implementation:** `shell`

```text
Usage: wake-now.sh [OPTIONS]

Fire one or all agents immediately (--sleep=0).

Options:
  --agent ROLE       Agent to fire: pm|coder|cm|writer|tester, or overwatch (runs overwatch-sweep.sh)
  --all              Fire all pipeline agents backgrounded (pm coder cm writer tester), each detached into its own session
  --bg               Background the agent process, detached into its own session, instead of running in foreground
  --kanban-root DIR  Kanban root to act on, anywhere on the command line (default: $PGAI_AGENT_KANBAN_ROOT_PATH, else this install's shell-env)
  --help, -h         Show this help and exit
```
<!-- OPERATOR-VERBS-GENERATED:END verb=wake-now -->

<!-- OPERATOR-VERBS-GENERATED:BEGIN verb=show -->
#### `show`

Generated from `scripts/show.sh --help` and this verb's census row. Do not hand-edit between these markers; run `python3 team/scripts/generate_operator_verb_docs.py` (from the repo root) and commit the result instead.

- **Script:** `scripts/show.sh`
- **Mutates state:** no
- **Idempotence:** read-only
- **Class:** read
- **REST twin:** `GET /show`
- **Implementation:** `module:pgai_agent_kanban.ops.read.get_task_status`

```text
Usage: show.sh [OPTIONS]

Emit a task or intake item's content to stdout (read-only).

Options:
  --project NAME     Project name (default: $PGAI_PROJECT_NAME)
  --key KEY          Arbitrary key or identifier
  --file PATH        File path
  --kanban-root DIR  Kanban root to act on, anywhere on the command line (default: $PGAI_AGENT_KANBAN_ROOT_PATH, else this install's shell-env)
  --help, -h         Show this help and exit

         value: status (default) or readme
                status -> tasks/<KEY>/status.md
                readme -> tasks/<KEY>/README.md
                Ignored for intake keys (single-file items).

Behavior:
  Task key:   emits status.md (default) or README.md via --file
  Intake key: emits the intake .md file directly
  Unknown key: non-zero exit with a clear error message

Exit codes:
  0  Content emitted to stdout
  1  Usage error or missing argument
  3  Key not found
```
<!-- OPERATOR-VERBS-GENERATED:END verb=show -->

<!-- OPERATOR-VERBS-GENERATED:BEGIN verb=show-queues -->
#### `show-queues`

Generated from `scripts/dashboard/show-queues.sh --help` and this verb's census row. Do not hand-edit between these markers; run `python3 team/scripts/generate_operator_verb_docs.py` (from the repo root) and commit the result instead.

- **Script:** `scripts/dashboard/show-queues.sh`
- **Mutates state:** no
- **Idempotence:** read-only
- **Class:** read
- **REST twin:** `GET /show-queues`
- **Implementation:** `module:pgai_agent_kanban.ops.read.get_queues`

```text
Usage: show-queues.sh [OPTIONS]

Render the queue-state pane for one or every registered project (read-only).

Options:
  --project NAME     Project name (default: $PGAI_PROJECT_NAME)
  --kanban-root PATH Override the kanban root path (default: $PGAI_AGENT_KANBAN_ROOT_PATH)
  --help, -h         Show this help and exit

No flags:   compact one-line-per-agent queue summary (pm/coder/writer/
            tester/cm) plus the currently-working task, if any.
--details:  per-agent, per-state task listing for --project, or every
            registered project in turn when --project is omitted.

This is the same renderer the dashboard's queues pane and why.sh
--details call -- there is exactly one implementation.

Exit codes:
  0  Queue summary emitted to stdout
  1  Usage error (an undeclared flag was supplied), --project names
     no registered project, or (compact mode) neither --project nor
     PGAI_PROJECT_NAME names one -- refusal on stderr, nothing on stdout
```
<!-- OPERATOR-VERBS-GENERATED:END verb=show-queues -->

<!-- OPERATOR-VERBS-GENERATED:BEGIN verb=why -->
#### `why`

Generated from `scripts/why.sh --help` and this verb's census row. Do not hand-edit between these markers; run `python3 team/scripts/generate_operator_verb_docs.py` (from the repo root) and commit the result instead.

- **Script:** `scripts/why.sh`
- **Mutates state:** no
- **Idempotence:** read-only
- **Class:** read
- **REST twin:** `GET /verdicts`
- **Implementation:** `module:pgai_agent_kanban.ops.verdict.resolve_verdicts`

```text
Usage: why.sh [OPTIONS]

Report why a project's lane stopped moving (every registered project's when neither --project nor $PGAI_PROJECT_NAME names one), or its deferral posture with --details.

Options:
  --project NAME     Project to report (default: $PGAI_PROJECT_NAME; with neither set, every registered project)
  --details          Also print the full diagnostic pane: locks, queue tails, posture and refusals (needs --project or $PGAI_PROJECT_NAME)
  --kanban-root DIR  Kanban root to act on, anywhere on the command line (default: $PGAI_AGENT_KANBAN_ROOT_PATH, else this install's shell-env)
  --help, -h         Show this help and exit

With no --project: report the project $PGAI_PROJECT_NAME names when
it is set. Only when neither --project nor $PGAI_PROJECT_NAME is
given, walk every registered project in projects.cfg priority order
and print one verdict line each (RUNNING / BLOCKED / HALTED /
STUCK-LOCK / IDLE), exiting with the worst verdict's code.

--details: needs a project, named by --project or, when --project
is omitted, by $PGAI_PROJECT_NAME; with neither set it refuses.
Prints that project's verdict line, then the full diagnostic pane
below it: every lock held for this project
(held duration/provenance), the last five entries of every task queue
with their raw markers, the show-queues --details pane embedded
verbatim, the whole posture in force (HALT/HALT-AFTER, the resolved
deferral posture and its tiers, the Active RC, and every pending
requirements bundle with its ## Status), the project's most
recent discovery/gate refusal, the install's last docker use
(the last line of logs/docker-use.log), and one line per agent
provider: CLI version, login, model, effort and running sessions
(provider-status.sh prints the full report).
```
<!-- OPERATOR-VERBS-GENERATED:END verb=why -->

<!-- OPERATOR-VERBS-GENERATED:BEGIN verb=release-locks -->
#### `release-locks`

Generated from `scripts/release-locks.sh --help` and this verb's census row. Do not hand-edit between these markers; run `python3 team/scripts/generate_operator_verb_docs.py` (from the repo root) and commit the result instead.

- **Script:** `scripts/release-locks.sh`
- **Mutates state:** yes
- **Idempotence:** idempotent
- **Class:** action
- **REST twin:** `POST /operations/release-locks`
- **Implementation:** `module:pgai_agent_kanban.ops.locks.release_lock`

```text
Usage: release-locks.sh [OPTIONS]

List every advisory lock under the kanban root's locks/ directory and each project's locks/ folder with its provenance, or release one named lock.

Options:
  --release NAME     Release the named lock (see Behavior)
         value: a lock's name (its lock-file basename with the
                trailing .lock stripped), or an unambiguous prefix of
                one. Ambiguous or unmatched names refuse rather than
                guessing.
  --force            Override safety guards
  --kanban-root DIR  Kanban root to act on, anywhere on the command line (default: $PGAI_AGENT_KANBAN_ROOT_PATH, else this install's shell-env)
  --help, -h         Show this help and exit

  (--force overrides the refusal to release a lock whose recorded
   holder pid is still alive: the holder is sent SIGTERM so its own
   exit path releases the lock, and this script waits up to twice
   kill_grace_seconds plus 10 seconds for it to; a lock that changed
   hands since it was read is reported let go and nobody is
   signalled. A holder is signalled only while the lock's flock is
   held and its pid is verified: the start time in the record
   matches, or the pid holds the lock file open. A record whose
   flock is free is a dead holder's leftover, cleared without a
   signal. The live holder's file is never replaced or removed.
   Ignored when --release is not given.)

Behavior:
  No flags:        list every lock file with how long it has been
                   held (from its recorded acquired_at), its
                   provenance, and a held, held-elsewhere, stale or
                   unparseable verdict (read-only); held-elsewhere
                   means held by a process this host cannot see.
  --release NAME:  release the named lock. A dead holder's file is
                   swapped for an empty one once its flock is free.
                   Refuses if the recorded holder pid is alive, or
                   if it is dead but another process still holds the
                   flock, unless --force is given, in which case the
                   holder (or the processes holding the flock) is
                   signalled (see above).

Exit codes:
  0  listing printed, or release succeeded (a re-release of an
     already-released lock also exits 0)
  1  usage error
  2  --release name matches more than one lock (candidates named)
  3  --release name matches no lock
  4  --release target's holder pid is alive (or dead while another
     process holds its flock) and --force was not given
  5  --release --force signalled the live holder, but the lock is still
     held after twice kill_grace_seconds plus 10 seconds (by the holder,
     or by a process that inherited its lock descriptor), or it could
     not be signalled, or its pid could not be verified as the holder
```
<!-- OPERATOR-VERBS-GENERATED:END verb=release-locks -->

<!-- OPERATOR-VERBS-GENERATED:BEGIN verb=unwind-rc -->
#### `unwind-rc`

Generated from `scripts/unwind-rc.sh --help` and this verb's census row. Do not hand-edit between these markers; run `python3 team/scripts/generate_operator_verb_docs.py` (from the repo root) and commit the result instead.

- **Script:** `scripts/unwind-rc.sh`
- **Mutates state:** yes
- **Idempotence:** idempotent
- **Class:** action
- **REST twin:** `POST /operations/unwind-rc`
- **Implementation:** `module:pgai_agent_kanban.cm.unwind.unwind_rc`

```text
Usage: unwind-rc.sh [OPTIONS]

Fully unwind an in-flight release candidate across all state stores.

Options:
  --project NAME     Project name (default: $PGAI_PROJECT_NAME)
  --key KEY          Arbitrary key or identifier
  --dry-run          Report what would happen without making changes
  --force            Override safety guards
  --kanban-root DIR  Kanban root to act on, anywhere on the command line (default: $PGAI_AGENT_KANBAN_ROOT_PATH, else this install's shell-env)
  --help, -h         Show this help and exit

  (--key: RC version to unwind, format vX.Y.Z; must match Active RC in release-state.md)
  (--confirm: answers the confirmation prompt non-interactively; bypasses no pre-flight check)
  (--force: skips Active-RC-version mismatch check and the prompt; does not bypass existence or tag checks)
```
<!-- OPERATOR-VERBS-GENERATED:END verb=unwind-rc -->

<!-- OPERATOR-VERBS-GENERATED:BEGIN verb=verify-rc-state -->
#### `verify-rc-state`

Generated from `scripts/verify-rc-state.sh --help` and this verb's census row. Do not hand-edit between these markers; run `python3 team/scripts/generate_operator_verb_docs.py` (from the repo root) and commit the result instead.

- **Script:** `scripts/verify-rc-state.sh`
- **Mutates state:** no
- **Idempotence:** read-only
- **Class:** read
- **REST twin:** `GET /verify-rc-state`
- **Implementation:** `module:pgai_agent_kanban.ops.rc_state.verify_rc_state`

```text
Usage: verify-rc-state.sh [OPTIONS]

Read-only consistency checker for kanban project RC state.

Options:
  --kanban-root DIR  Kanban root to act on, anywhere on the command line (default: $PGAI_AGENT_KANBAN_ROOT_PATH, else this install's shell-env)
  --help, -h         Show this help and exit
  --verbose          Print every check (OK, WARN, ERROR); by default only WARN/ERROR and the summary line print

Usage: verify-rc-state.sh PROJECT [--verbose]

Arguments:
  PROJECT      Project name; resolved by exact match then unambiguous
               prefix against projects.cfg.

Checks performed:
  a. release-state.md consistency (Active RC format, timestamps, Last Released).
  b. Queue <-> folder consistency (open queue entries have matching task folders).
  c. status.md state <-> queue marker consistency.
  d. Cross-task Prerequisites references resolve to existing task folders.
  e. release-state.md <-> git branch consistency.
  f. Bundle invariants (PRIORITY/BUG files referenced in requirements bundles exist, live or archived).

Output format:
  [OK]    <message>
  [WARN]  <message>
  [ERROR] <message>
  verify-rc-state: N errors, N warnings, N ok

Exit codes:
  0   No ERRORs found (WARN findings do not affect exit code).
  1   One or more ERROR findings.
  2   Pre-flight failure (bad arguments, project not found, etc.).

Configuration:
  PGAI_AGENT_KANBAN_ROOT_PATH
                        Path to the kanban live install root; when unset,
                        read from this install's shell-env (no fallback path).
  PGAI_DEV_TREE_PATH    Path to the dev tree git clone
                        (derived from project config when not set).
```
<!-- OPERATOR-VERBS-GENERATED:END verb=verify-rc-state -->

<!-- OPERATOR-VERBS-GENERATED:BEGIN verb=reset -->
#### `reset`

Generated from `scripts/reset.sh --help` and this verb's census row. Do not hand-edit between these markers; run `python3 team/scripts/generate_operator_verb_docs.py` (from the repo root) and commit the result instead.

- **Script:** `scripts/reset.sh`
- **Mutates state:** yes
- **Idempotence:** idempotent
- **Class:** action
- **REST twin:** `POST /operations/reset`
- **Implementation:** `module:pgai_agent_kanban.ops.write.reset_item`

```text
Usage: reset.sh [OPTIONS]

Reset agent tasks or intake items to re-pickable state (operator power tool).

Options:
  --project NAME     Project the item lives in (required; $PGAI_PROJECT_NAME is not read)
  --key KEY          Arbitrary key or identifier
  --keep-artifacts   Preserve the task's artifacts/ contents (default: clear them, keeping a saved patch of uncommitted work and the journal of a plan run that never finished; agent-task resets only)
  --force            Override safety guards
  --discard-branch   Delete the task's feature branch even when it holds unmerged commits, and a saved patch of uncommitted work (default: keep both and resume; agent-task resets only)
  --kanban-root DIR  Kanban root to act on, anywhere on the command line (default: $PGAI_AGENT_KANBAN_ROOT_PATH, else this install's shell-env)
  --help, -h         Show this help and exit
  (--force is the stale-worktree cleanup flag: clears any residual
   worktree registration and on-disk path before resetting the task,
   first saving the worktree's uncommitted changes to the task's
   artifacts/block-evidence/dirty.patch (not with --discard-branch);
   a file it cannot save stops it with exit 1 before anything is
   removed.  Without --force a detected stale worktree causes a
   warning and non-zero exit.  Agent-task resets only.)
  (A feature branch holding commits no other branch has is kept by
   default: the reset prints its tip and commit count, keeps the
   task's logs/progress.log, and the next dispatch resumes from the
   branch.  --discard-branch deletes it instead, printing
   'discarding N commits at <hash>'.  A fully merged branch is always
   deleted.  Agent-task resets only.)

         value: full item key (see formats):
                 Agent task:   ROLE-YYYYMMDD-NNN[-slug] (role in prefix)
                 Bug intake:   BUG-NNNN
                 Priority:     PRIORITY-NNNN
                 Requirement:  version string (e.g. v0.1.2)

Examples:
  reset.sh --project pgai-agent-kanban --key ROLE-YYYYMMDD-NNN-some-slug
  reset.sh --project pgai-agent-kanban --key ROLE-YYYYMMDD-NNN
  reset.sh --project pgai-agent-kanban --key ROLE-YYYYMMDD-NNN --discard-branch
  reset.sh --project pgai-agent-kanban --key BUG-NNNN
  reset.sh --project pgai-agent-kanban --key PRIORITY-NNNN
  reset.sh --project pgai-agent-kanban --key v0.1.2

Exit codes:
  0  reset completed
  1  usage error or missing argument; or --force could not save the
     uncommitted work, or left the worktree registered
  2  ambiguous key; WORKING state refusal (agent-task resets only); or
     stale worktree detected without --force (recipe printed to stderr)
  3  key not found
  4  --force aborted: on-disk worktree path is a mount target
     (blocking mount name printed to stderr)
```
<!-- OPERATOR-VERBS-GENERATED:END verb=reset -->

<!-- OPERATOR-VERBS-GENERATED:BEGIN verb=close -->
#### `close`

Generated from `scripts/close.sh --help` and this verb's census row. Do not hand-edit between these markers; run `python3 team/scripts/generate_operator_verb_docs.py` (from the repo root) and commit the result instead.

- **Script:** `scripts/close.sh`
- **Mutates state:** yes
- **Idempotence:** idempotent
- **Class:** action
- **REST twin:** `POST /operations/close`
- **Implementation:** `module:pgai_agent_kanban.ops.write.close_item`

```text
Usage: close.sh [OPTIONS]

Close/resolve an item (bug/priority/requirement/task) by setting its terminal status.

Options:
  --project NAME     Project name (default: $PGAI_PROJECT_NAME)
  --key KEY          Arbitrary key or identifier
  --state STATE      Closed state: done|wont-do|duplicate (default: done)
  --note TEXT        Free-form text recorded in the item's or task's ## Close Note section (for duplicate, names the surviving item)
  --dry-run          Report what would happen without making changes
  --kanban-root DIR  Kanban root to act on, anywhere on the command line (default: $PGAI_AGENT_KANBAN_ROOT_PATH, else this install's shell-env)
  --help, -h         Show this help and exit

         value: terminal state for intake items (default: done):
                 done        — item resolved/addressed
                 wont-do     — item intentionally not addressed
                               (an item another item subsumed closes
                               as wont-do with a --note saying why)
                 duplicate   — item reports the same defect as another;
                               --note names the surviving item
  For agent tasks: --state wont-do sets WONT-DO (as wontdo.sh does);
  no --state, done or duplicate sets DONE. The printed line names the
  state written; --note is recorded in ## Close Note either way.
  An intake file with no ## Status section gets one (after ## Title,
  else after the first heading) before the state is written.
  Any intake status closes, needs-operator included; closing a
  needs-operator item also closes its open operator-inbox entries.

  close.sh performs the close operation and refuses in three cases only:
    - --state is not a closed state (done|wont-do|duplicate):
      close.invalid_state, exit 1, nothing written;
    - --state duplicate without a --note naming an existing item other
      than this one: close.duplicate_pointer_missing, exit 1, nothing
      written;
    - the key cannot be resolved to a single target: ambiguous (exit 2)
      or not found (exit 3).

Examples:
  close.sh --project myproject --key BUG-NNNN --state wont-do \
           --note 'subsumed by PRIORITY-NNNN'
  close.sh --project myproject --key BUG-NNNN --state duplicate \
           --note 'duplicate of BUG-NNNN'

Exit codes:
  0  Item closed (or --help shown, or --dry-run reported)
  1  Usage error, missing argument, --state not done|wont-do|duplicate,
     or duplicate without a pointer
  2  Ambiguous key — key matches zero or multiple items
  3  Key not found
  4  State mutation failed
```
<!-- OPERATOR-VERBS-GENERATED:END verb=close -->

<!-- OPERATOR-VERBS-GENERATED:BEGIN verb=wontdo -->
#### `wontdo`

Generated from `scripts/wontdo.sh --help` and this verb's census row. Do not hand-edit between these markers; run `python3 team/scripts/generate_operator_verb_docs.py` (from the repo root) and commit the result instead.

- **Script:** `scripts/wontdo.sh`
- **Mutates state:** yes
- **Idempotence:** idempotent
- **Class:** action
- **REST twin:** `POST /operations/wontdo`
- **Implementation:** `module:pgai_agent_kanban.ops.write.wontdo_item`

```text
Usage: wontdo.sh [OPTIONS]

Mark a task as WONT-DO, retiring it cleanly without marking it DONE.

Options:
  --project NAME     Project name (default: $PGAI_PROJECT_NAME)
  --key KEY          Arbitrary key or identifier
  --note TEXT        Why the task is retired, recorded in its status.md under ## Close Note (optional)
  --kanban-root DIR  Kanban root to act on, anywhere on the command line (default: $PGAI_AGENT_KANBAN_ROOT_PATH, else this install's shell-env)
  --help, -h         Show this help and exit

This script produces WONT-DO only and cannot set DONE through any
argument combination.  Use close.sh to mark a task as DONE.

Example:
  wontdo.sh --project myproject --key HUMAN-APPROVE-vX.Y.Z-NNN \
            --note 'rejected: the verification report shows a regression'
```
<!-- OPERATOR-VERBS-GENERATED:END verb=wontdo -->

<!-- OPERATOR-VERBS-GENERATED:BEGIN verb=delete -->
#### `delete`

Generated from `scripts/delete.sh --help` and this verb's census row. Do not hand-edit between these markers; run `python3 team/scripts/generate_operator_verb_docs.py` (from the repo root) and commit the result instead.

- **Script:** `scripts/delete.sh`
- **Mutates state:** yes
- **Idempotence:** non-idempotent
- **Class:** action
- **REST twin:** `POST /operations/delete`
- **Implementation:** `module:pgai_agent_kanban.ops.write.delete_item`

```text
Usage: delete.sh [OPTIONS]

Delete a task or intake item by key, with a terminal-state safety guard.

Options:
  --project NAME     Project name (default: $PGAI_PROJECT_NAME)
  --key KEY          Arbitrary key or identifier
  --force            Override safety guards
  --dry-run          Report what would happen without making changes
  --kanban-root DIR  Kanban root to act on, anywhere on the command line (default: $PGAI_AGENT_KANBAN_ROOT_PATH, else this install's shell-env)
  --help, -h         Show this help and exit

Guard: deletion is refused unless the item is in a terminal state:
DONE, WONT-DO or DUPLICATE (or the retired SUPERSEDED, read as WONT-DO).
Use --force to bypass the guard; an unfinished task is retired (WONT-DO) first.
A deleted task moves to the project's archive, and archive.sh restores it
(archive.sh --help says how); a deleted intake file is removed, with no undo.
Use --dry-run to preview: it applies the same guard and refusals as the
real run and removes nothing.
```
<!-- OPERATOR-VERBS-GENERATED:END verb=delete -->

<!-- OPERATOR-VERBS-GENERATED:BEGIN verb=intake -->
#### `intake`

Generated from `scripts/intake.sh --help` and this verb's census row. Do not hand-edit between these markers; run `python3 team/scripts/generate_operator_verb_docs.py` (from the repo root) and commit the result instead.

- **Script:** `scripts/intake.sh`
- **Mutates state:** yes
- **Idempotence:** non-idempotent
- **Class:** action
- **REST twin:** `POST /operations/intake`
- **Implementation:** `module:pgai_agent_kanban.ops.write.deposit_intake`

```text
Usage: intake.sh [OPTIONS]

Deposit a staged intake file into the correct project intake directory.

Options:
  --project NAME     Project name (default: $PGAI_PROJECT_NAME)
  --file PATH        File path
  --kanban-root DIR  Kanban root to act on, anywhere on the command line (default: $PGAI_AGENT_KANBAN_ROOT_PATH, else this install's shell-env)
  --help, -h         Show this help and exit

  <source_file> may also be supplied as a positional argument instead of --file.

Routing by filename prefix (case-sensitive):
  BUG-*        -> projects/<name>/bugs/
  PRIORITY-*   -> projects/<name>/priority/
  v[0-9]*.md   -> projects/<name>/requirements/
  (any other)  -> REFUSED; nothing is copied

Copy semantics:
  - Source file is NOT moved or deleted (copy only).
  - Deposited copy is always mode 644.
  - Copy is atomic (temp + link into place); discovery never sees a partial file.
  - PRIORITY-* and requirements: REFUSED if the target already exists
    (no clobber), or if an archived item in archive/<name>/priority/ or
    archive/<name>/requirements/ holds the name (exit 3; the message
    names the archived path).

BUG-* numbering:
  - The name must be BUG-NNNN-<slug>.md (lower-case kebab slug, optional
    -YYYYMMDD- after the number); any other BUG-* name is REFUSED (exit 2)
    before anything is written.
  - The number is claimed atomically. Free: deposited as named. Taken
    (a live bug or one in archive/<name>/bugs/ holds it): deposited as
    the next free number, with the '# BUG-NNNN-<slug>' title line and
    '**Bug ID:**' line rewritten to match; the printed path names the
    new file.
  - A draft reporting the same defect as a live bug (open, running or
    needs-operator) is REFUSED (exit 5) before anything is written; the
    message names that bug's ID. Same defect: the body cites the bug as
    the defect it reports ('same defect as BUG-NNNN', 'duplicate of
    BUG-NNNN', 'recurrence of BUG-NNNN'), or the slug differs from its
    slug only by re-file markers at its start or end:
      re-file words: again, redux, recurring, repeat, repeats,
                     repeated, repeating, refile, refiles, refiled,
                     refiling
      ordinals:      second, third, ... tenth, 2nd, 3rd, ...
      a counter:     one trailing number (the -3 in lock-leak-3)
    Two slugs that end in two different numbers name two defects:
    login-returns-404 and login-returns-500 are distinct.
    Every other word or number names the defect: pane-shows-3-columns
    and pane-shows-4-columns are distinct, and so are slugs differing
    by first, once or another. An ID mentioned in passing, or a remark
    on another bug's status, is not a citation.
  - A draft that is a copy of a closed bug's file (done, wont-do or
    duplicate) is REFUSED the same way (exit 5), naming the closed bug:
    the same slug, and the same body apart from the title and
    '**Bug ID:**' lines and the Status, Fixed In, Close Note and
    Operator Answers sections. The same slug with a changed body is
    deposited as a new bug.

PRIORITY-* names:
  - The name must be PRIORITY-NNNN-<slug>.md (lower-case kebab slug,
    optional -YYYYMMDD- after the number), the name discovery accepts;
    any other PRIORITY-* name is REFUSED (exit 2,
    intake.priority_filename_malformed) before anything is written.

Requirements files:
  - The name must be one discovery plans for the project's version
    semantics: vX.Y.Z-<slug>.md on a semver project, any v<digit>...md
    name on a label one. Any other is REFUSED (exit 2,
    intake.requirements_filename_malformed) before anything is written.
  - The vX.Y.Z in a vX.Y.Z-<slug>.md name is the target version. A
    '## Target Version' naming a different version is REFUSED (exit 2)
    before anything is written; the message names both. Leave the
    section empty (or vX.Y.Z) to take the name's version, or write
    auto / next-patch for the next free patch.
  - On a semver project a version at or below the last release, or
    at or below the Active RC while an RC is open
    (intake.requirements_version_released), or one another file in
    requirements/ or archive/<name>/requirements/ already carries,
    whatever its status (intake.requirements_version_taken), is
    REFUSED (exit 2) before anything is written; the remedy renames
    the file to the next free patch version. auto / next-patch is
    not checked.

NOTE: intake.sh does NOT validate file contents or check headings
(a BUG-* draft's body is read only for the same-defect check above,
a requirements file's only for its '## Target Version').
The discovery pipeline checks names again afterwards and quarantines a
file it keeps rejecting into
projects/<name>/rejected/ (legacy fallback: <intake>/.rejected/);
list-rejected.sh and recover-rejected.sh find and restore it.

Examples:
  intake.sh --project myproject $PGAI_AGENT_KANBAN_TEMP_DIR/BUG-NNNN-some-slug.md
  intake.sh --project myproject --file $PGAI_AGENT_KANBAN_TEMP_DIR/PRIORITY-NNNN-urgent.md

Exit codes:
  0  File deposited (prints the deposited path)
  1  Usage error, source file problem, or destination directory missing
  2  Refused: unknown intake prefix, not a bare file name, a BUG-* or
     PRIORITY-* name off the ledger filename contract, or a
     requirements file whose name discovery would skip, whose
     '## Target Version' differs from its name's version, or whose
     version is taken, already released or at or below the Active RC
  3  PRIORITY-* or requirements target already exists (no clobber),
     live or archived
  4  Filesystem error during copy
  5  Refused: the BUG-* draft reports the same defect as a live bug
     or is a copy of a closed bug's file (the message names its ID);
     nothing is written
```
<!-- OPERATOR-VERBS-GENERATED:END verb=intake -->

<!-- OPERATOR-VERBS-GENERATED:BEGIN verb=set-version-ceiling -->
#### `set-version-ceiling`

Generated from `scripts/set-version-ceiling.sh --help` and this verb's census row. Do not hand-edit between these markers; run `python3 team/scripts/generate_operator_verb_docs.py` (from the repo root) and commit the result instead.

- **Script:** `scripts/set-version-ceiling.sh`
- **Mutates state:** yes
- **Idempotence:** idempotent
- **Class:** action
- **REST twin:** `POST /operations/set-version-ceiling`
- **Implementation:** `module:pgai_agent_kanban.ops.write.set_version_ceiling`

```text
Usage: set-version-ceiling.sh [OPTIONS]

Read, set, or lift (none) max_patch / max_minor / max_major ceilings in a project's project.cfg.

Options:
  --project NAME     Project name (default: $PGAI_PROJECT_NAME)
  --show             Print the max_patch, max_minor and max_major values in effect (after any change): a number, the default marked (default) when the key is absent, or none
  --patch N          Set max_patch to the non-negative integer N
  --minor N          Set max_minor to the non-negative integer N
  --major N          Set max_major to the non-negative integer N
  --no-patch         Write max_patch = none: no patch ceiling (wins over --patch; deleting the line instead restores the default 21)
  --no-minor         Write max_minor = none: no minor ceiling (wins over --minor; deleting the line instead restores the default 13)
  --no-major         Write max_major = none: no major ceiling (wins over --major; deleting the line instead restores the default 0)
  --dry-run          Report what would happen without making changes
  --kanban-root DIR  Kanban root to act on, anywhere on the command line (default: $PGAI_AGENT_KANBAN_ROOT_PATH, else this install's shell-env)
  --help, -h         Show this help and exit
```
<!-- OPERATOR-VERBS-GENERATED:END verb=set-version-ceiling -->

<!-- OPERATOR-VERBS-GENERATED:BEGIN verb=set-integration-tests -->
#### `set-integration-tests`

Generated from `scripts/set-integration-tests.sh --help` and this verb's census row. Do not hand-edit between these markers; run `python3 team/scripts/generate_operator_verb_docs.py` (from the repo root) and commit the result instead.

- **Script:** `scripts/set-integration-tests.sh`
- **Mutates state:** yes
- **Idempotence:** idempotent
- **Class:** action
- **REST twin:** `POST /operations/set-integration-tests`
- **Implementation:** `module:pgai_agent_kanban.ops.write.set_integration_tests`

```text
Usage: set-integration-tests.sh [OPTIONS]

Read or set the integration test level (off, standard or full) in a project's project.cfg.

Options:
  --project NAME     Project name (default: $PGAI_PROJECT_NAME)
  --show             Print the level in effect (after any change): off, standard or full, standard (default) when the key is absent, or standard (invalid value '<v>')
  --level LEVEL      Set [testing] integration_tests to off (unit tests only), standard (without the slow tier) or full (everything; before a public release)
  --dry-run          Report what would happen without making changes
  --kanban-root DIR  Kanban root to act on, anywhere on the command line (default: $PGAI_AGENT_KANBAN_ROOT_PATH, else this install's shell-env)
  --help, -h         Show this help and exit
```
<!-- OPERATOR-VERBS-GENERATED:END verb=set-integration-tests -->

<!-- OPERATOR-VERBS-GENERATED:BEGIN verb=switch-provider -->
#### `switch-provider`

Generated from `scripts/switch-provider.sh --help` and this verb's census row. Do not hand-edit between these markers; run `python3 team/scripts/generate_operator_verb_docs.py` (from the repo root) and commit the result instead.

- **Script:** `scripts/switch-provider.sh`
- **Mutates state:** yes
- **Idempotence:** idempotent
- **Class:** action
- **REST twin:** `POST /operations/switch-provider`
- **Implementation:** `module:pgai_agent_kanban.ops.write.switch_provider`

```text
Usage: switch-provider.sh [OPTIONS]

Switch the active LLM provider for the kanban framework.

Options:
  --kanban-root DIR  Kanban root to act on, anywhere on the command line (default: $PGAI_AGENT_KANBAN_ROOT_PATH, else this install's shell-env)
  --help, -h         Show this help and exit

  --provider accepts: claude, codex  (required)
```
<!-- OPERATOR-VERBS-GENERATED:END verb=switch-provider -->

<!-- OPERATOR-VERBS-GENERATED:BEGIN verb=create-project -->
#### `create-project`

Generated from `scripts/create-project.sh --help` and this verb's census row. Do not hand-edit between these markers; run `python3 team/scripts/generate_operator_verb_docs.py` (from the repo root) and commit the result instead.

- **Script:** `scripts/create-project.sh`
- **Mutates state:** yes
- **Idempotence:** non-idempotent
- **Class:** action
- **REST twin:** `POST /operations/create-project`
- **Implementation:** `module:pgai_agent_kanban.ops.projects.create_project`

```text
Usage: create-project.sh [OPTIONS]

Bootstrap a new project under $KANBAN_ROOT/projects/<name>/.

Options:
  --project NAME     Project name (default: $PGAI_PROJECT_NAME)
  --dry-run          Report what would happen without making changes
  --kanban-root DIR  Kanban root to act on, anywhere on the command line (default: $PGAI_AGENT_KANBAN_ROOT_PATH, else this install's shell-env)
  --help, -h         Show this help and exit

  --workflow-type TYPE workflow_type: any registered ready plugin type (default: release)
  --max-patch N        max_patch ceiling (default: 21)
  --max-minor N        max_minor ceiling (default: 13)
  --max-major N        max_major ceiling (default: 0)
  --git-remote NAME    git_remote_name (default: origin)
  --priority INT       registry priority (default: next available)
  --color '#RRGGBB'    registry display color (default: next unused)
  --dev-tree PATH      dev_tree_path (alias: --dev-tree-path; default: empty, edit manually)
  --git-repo URL       git_repo_url (alias: --git-repo-url; default: empty, edit manually)
  --no-migrate         skip auto-migration of projects.cfg (not recommended)

Note: when --dev-tree names a path that does not currently exist, the
script WARNs (naming the path) but still writes the value and exits 0.
```
<!-- OPERATOR-VERBS-GENERATED:END verb=create-project -->

<!-- OPERATOR-VERBS-GENERATED:BEGIN verb=add-project -->
#### `add-project`

Generated from `scripts/add-project.sh --help` and this verb's census row. Do not hand-edit between these markers; run `python3 team/scripts/generate_operator_verb_docs.py` (from the repo root) and commit the result instead.

- **Script:** `scripts/add-project.sh`
- **Mutates state:** yes
- **Idempotence:** idempotent
- **Class:** action
- **REST twin:** `POST /operations/add-project`
- **Implementation:** `module:pgai_agent_kanban.ops.projects.add_project`

```text
Usage: add-project.sh [OPTIONS]

Register an existing on-disk project directory in projects.cfg.

Options:
  --project NAME     Project name (default: $PGAI_PROJECT_NAME)
  --dry-run          Report what would happen without making changes
  --kanban-root DIR  Kanban root to act on, anywhere on the command line (default: $PGAI_AGENT_KANBAN_ROOT_PATH, else this install's shell-env)
  --help, -h         Show this help and exit

  --priority INT       registry priority (default: next available)
  --color '#RRGGBB'    registry display color (default: next unused)
  --no-migrate         skip auto-migration of projects.cfg (not recommended)
```
<!-- OPERATOR-VERBS-GENERATED:END verb=add-project -->

<!-- OPERATOR-VERBS-GENERATED:BEGIN verb=remove-project -->
#### `remove-project`

Generated from `scripts/remove-project.sh --help` and this verb's census row. Do not hand-edit between these markers; run `python3 team/scripts/generate_operator_verb_docs.py` (from the repo root) and commit the result instead.

- **Script:** `scripts/remove-project.sh`
- **Mutates state:** yes
- **Idempotence:** idempotent
- **Class:** action
- **REST twin:** `POST /operations/remove-project`
- **Implementation:** `module:pgai_agent_kanban.ops.projects.remove_project`

```text
Usage: remove-project.sh [OPTIONS]

Unregister a project from projects.cfg; with --force also delete the directory.

Options:
  --project NAME     Project name (default: $PGAI_PROJECT_NAME)
  --force            Override safety guards
  --dry-run          Report what would happen without making changes
  --kanban-root DIR  Kanban root to act on, anywhere on the command line (default: $PGAI_AGENT_KANBAN_ROOT_PATH, else this install's shell-env)
  --help, -h         Show this help and exit
```
<!-- OPERATOR-VERBS-GENERATED:END verb=remove-project -->

<!-- OPERATOR-VERBS-GENERATED:BEGIN verb=ship-rc -->
#### `ship-rc`

Generated from `scripts/ship-rc.sh --help` and this verb's census row. Do not hand-edit between these markers; run `python3 team/scripts/generate_operator_verb_docs.py` (from the repo root) and commit the result instead.

- **Script:** `scripts/ship-rc.sh`
- **Mutates state:** yes
- **Idempotence:** non-idempotent
- **Class:** action
- **REST twin:** `POST /operations/ship-rc`
- **Implementation:** `module:pgai_agent_kanban.cm.ship.ship_rc`

```text
Usage: ship-rc.sh --project <name> --key vX.Y.Z [--dry-run] [--help]

Ship a release candidate by squash-merging it directly into main (single-lane).

--key is REQUIRED, and so is --project unless PGAI_PROJECT_NAME is set (the
fallback). Positional invocation is not supported.

Arguments:
  --project <name>  Required unless PGAI_PROJECT_NAME is set (the fallback).
                    Project name; drives project resolution via the pp layer.
  --key vX.Y.Z      Required. Release version in format vX.Y.Z (e.g. v0.5.0).
  --dry-run         Print the plan (project, version, branch names, the approval
                    gate's state) and exit 0, or report the Active RC refusal
                    below and exit 1. No git operations are performed.
                    Safe to use from the API.
  --kanban-root DIR  Kanban root to act on, anywhere on the command line (default: $PGAI_AGENT_KANBAN_ROOT_PATH, else this install's shell-env)
  --help            Print this help and exit 0.

Active RC guard
---------------
A version that is not the open release candidate is refused with
ship_rc.active_rc_mismatch while release-state.md names another version as
its Active RC: the message names both versions, and nothing changes (no
branch, tag or state file). --dry-run reports the same refusal. Shipping the
Active RC, or shipping while Active RC is none, goes ahead.

Approval gate
-------------
The approval gate is applied as cm/release.sh applies it: an RC whose
HUMAN-APPROVE task is not DONE (pending, or WONT-DO: rejected) is refused
with cm-release.approval-gate-not-done before any branch or tag changes.
The remedy approves the gate with close.sh, then re-runs this command, or
cancels the RC with cm/cancel-rc.sh. An RC with no gate is not held.

Branch and tag prefixing
------------------------
When the project's project.cfg sets [project] branch_prefix (e.g. "ai_"),
ALL git refs operated on by this script are prefixed:

  rc branch:     ai_rc/<version>    (instead of rc/<version>)
  main:          ai_main            (instead of main)
  tag:           ai_v<version>      (instead of v<version>)

When branch_prefix is empty or absent (the common case for pure-AI shops),
this script behaves identically to the earlier un-prefixed version.

The script will error pre-flight if it cannot resolve the project context
or if the prefixed RC branch does not exist locally and on the project's git
remote.

Git remote
----------
Every remote step (the RC branch check, the fetch, taking the remote's main in,
the push of main and the release tag, the RC branch delete) uses the
project's git remote: project.cfg [project] git_remote_name, origin when
absent or blank. A name that is not a valid remote name is refused with
git_remote_name.invalid. A project with push_to_remote = false contacts no
remote; each skipped step is narrated.

Environment variables
---------------------
  REPO_ROOT                    Override the repository root directory (default:
                               per-project dev_tree_path from project.cfg, then
                               global PGAI_DEV_TREE_PATH, then script's parent-parent)
  PGAI_AGENT_KANBAN_ROOT_PATH  Path to kanban root (when unset, read from this install's shell-env)
```
<!-- OPERATOR-VERBS-GENERATED:END verb=ship-rc -->

<!-- OPERATOR-VERBS-GENERATED:BEGIN verb=rc-metrics -->
#### `rc-metrics`

Generated from `scripts/dashboard/show-metrics.sh --help` and this verb's census row. Do not hand-edit between these markers; run `python3 team/scripts/generate_operator_verb_docs.py` (from the repo root) and commit the result instead.

- **Script:** `scripts/dashboard/show-metrics.sh`
- **Mutates state:** no
- **Idempotence:** read-only
- **Class:** read
- **REST twin:** `GET /metrics`
- **Implementation:** `module:pgai_agent_kanban.lib.metrics.show_metrics`

```text
show-metrics.sh
Historical RC metrics viewer for the pgai kanban dashboard.

Reads metrics from:
  projects/<name>/metrics/history.csv   (default view, all projects)
  projects/<name>/metrics/rc/v*.json    (--per-agent view, single project)

Usage:
  show-metrics.sh [options]

Options:
  --project <name>          Project name (default: all registered projects)
  --last <N>                Show last N rows (default: 10)
  --history-csv <path>      Override CSV path (for testing; implies single-project mode)
  --per-agent               Show per-agent token breakdown for most recent RC
  --kanban-root <path>      Override kanban root directory
  --no-color                Disable ANSI color output
  -h, --help                Show this help and exit

Default CSV columns:  rc | wall_time | blocked | input | output | cache_read | cache_write | tasks
Per-agent columns:    agent | input | output | cache_read | cache_write | invocations

Wall time shows '--' when opened_at/closed_at/wall_time_minutes
are not yet populated in history.csv.

Blocked shows the merged blocked-interval minutes for the row's RC, a
real 0 for a clean run, or a single '-' when the row's history.csv
entry carries no value for that column -- the table then prints one
footer line explaining when the column started being tracked.

Numbers are formatted with commas for readability (e.g. 5,644,879).

Environment:
  PGAI_AGENT_KANBAN_ROOT_PATH  Kanban root override
  NO_COLOR                            Set non-empty to disable colors
  TERM=dumb                           Also disables colors
```
<!-- OPERATOR-VERBS-GENERATED:END verb=rc-metrics -->

<!-- OPERATOR-VERBS-GENERATED:BEGIN verb=agent-metrics -->
#### `agent-metrics`

Generated from `scripts/dashboard/agent-metrics.sh --help` and this verb's census row. Do not hand-edit between these markers; run `python3 team/scripts/generate_operator_verb_docs.py` (from the repo root) and commit the result instead.

- **Script:** `scripts/dashboard/agent-metrics.sh`
- **Mutates state:** no
- **Idempotence:** read-only
- **Class:** read
- **REST twin:** `GET /agent-metrics`
- **Implementation:** `module:pgai_agent_kanban.lib.metrics.compute_agent_averages`

```text
agent-metrics.sh
Standalone per-agent, per-project averages renderer for the pgai kanban.

The CLI twin of show-metrics.sh's per-agent view: that view renders a
single RC's raw per-agent token breakdown, while this script averages wall
time, tokens, and task count per agent, per project, and totals tokens and
tasks, across a SPAN of SHIPPED per-RC metrics rollups
(projects/<name>/metrics/rc/v*.json). Only rollups whose outcome is
"shipped" count; cancelled ones enter no figure and are counted in a
footer line instead. Figures are per agent PER PROJECT -- never blended
across projects -- and a missing or malformed rollup file is skipped
without taking a slot in the span.

Usage:
  agent-metrics.sh [options]

Options:
  --project <name>       Project to report on (default: all registered projects)
  --window <N>           Newest N shipped RCs (default: 10)
  --last <N>             Newest N shipped RCs (the same span as --window N)
  --all                  Every shipped RC
  --since <vX.Y.Z>       Every shipped RC at or above vX.Y.Z (semver order;
                         the leading "v" is optional)
  --kanban-root <path>   Override the kanban root directory
  --no-color             Disable ANSI color output
  -h, --help             Show this help and exit

  --window, --last, --all and --since choose the span. They are
  mutually exclusive: give at most one. With none, the span is
  --window 10.

Output, one block per project:
  === Agent Metrics: <project> (<span>) ===
  Agent  Avg Wall (min/task)  Avg Tokens (/RC)  Avg Tasks (/RC)  Total Tokens  Total Tasks
  <one row per agent>
  window: <N> shipped RCs (<M> cancelled excluded)

  The header span reads "last N RCs", "all shipped RCs" or "shipped RCs
  since vX.Y.Z", and the footer label "window", "all" or "since vX.Y.Z"
  to match. N is the number of shipped RCs used, M the cancelled (or
  otherwise unshipped) rollups inside the span's range; the footer prints
  even when M is 0.

  Averages print with exactly one decimal and thousands separators
  (2.0, 4.7, 41,000.0); totals as thousands-separated integers. Avg Tokens
  and Avg Tasks are means per invocation RC (the RCs an agent was actually
  invoked in). Avg Wall is a mean per TASK, pooled from each invocation
  RC's own per-agent wall-clock data, and prints '--' when none of an
  agent's invocation RCs carry it. An agent with no invocation in the span
  has no row.

Then one CODE GRAPH block covering every project above. A project with a
graph prints its name, then stacked, labelled rows (example values):
  === CODE GRAPH (<span>) ===
  <project>
    graph     state       nodes    edges     files         refreshed
              available   61,924   306,578   1,862/1,862   1h ago
    coverage  python 100% · bash 100%
    health    healthy, checked 38m ago
    docs      files   mentions   unresolved
              316     16,079     369
    queries   total   pm   coder   writer   tester
              147     50   93      2        2

  graph is the state ("available" or "partial"), nodes, edges, files
  indexed over files seen and the age of the last build or refresh;
  coverage is per language; health the last health check of the dev-tree
  graph, read from projects/<name>/codegraph/health.json alone: "healthy,
  checked 14m ago", "repaired, checked 14m ago", "degraded (<reason>)",
  "n/a" (not applicable) or "not checked" (no record); docs the docs the
  graph indexed ("off" under doc_links = false, or "not indexed"); queries
  the span's code-graph query total, then its totals by role.

  A project with no graph prints one line, its name and its state:
  "<project>  unavailable (<reason>)" or "<project>  not built" (no cache
  yet), followed by its health when that is neither "not checked" nor
  "n/a". The rows are those GET /agent-metrics returns as code_graph, each
  carrying its health text as "health", its docs figures as "docs" and its
  per-role totals as "queries_by_role", read from each project's dev-tree
  code-graph cache and health record. No line is wider than the agent
  table's header, and no value is cut at that width: a long coverage
  list, health or reason wraps onto continuation lines.

Environment:
  PGAI_AGENT_KANBAN_ROOT_PATH  Kanban root override
  NO_COLOR                     Set non-empty to disable colors
  TERM=dumb                    Also disables colors

Exit codes:
  0  Report printed (also when metrics files are missing or malformed for
     a project -- that block renders '(no metrics yet)')
  1  Usage error: unknown argument, a --project with no value or an empty
     one, more than one span flag, --window or --last not a positive
     integer, or --since not of the form vX.Y.Z

Read-only: never writes kanban state, never builds or refreshes a code
graph, and never runs git. The arithmetic and rounding live in
pgai_agent_kanban.lib.agent_metrics, the rendering in
pgai_agent_kanban.lib.metrics.agents (reached through pp_run_ops, the
same compute_agent_averages GET /agent-metrics calls); this script
resolves the project list and validates arguments.
```
<!-- OPERATOR-VERBS-GENERATED:END verb=agent-metrics -->

<!-- OPERATOR-VERBS-GENERATED:BEGIN verb=cancel-rc -->
#### `cancel-rc`

Generated from `scripts/cm/cancel-rc.sh --help` and this verb's census row. Do not hand-edit between these markers; run `python3 team/scripts/generate_operator_verb_docs.py` (from the repo root) and commit the result instead.

- **Script:** `scripts/cm/cancel-rc.sh`
- **Mutates state:** yes
- **Idempotence:** idempotent
- **Class:** action
- **REST twin:** `POST /operations/cancel-rc`
- **Implementation:** `module:pgai_agent_kanban.cm.cancel.cancel_rc`

```text
Usage: cancel-rc.sh --project <name> --key vX.Y.Z [--yes] [--force] [--help]

Cancel an active release candidate branch and reset release-state.md.

--key is REQUIRED, and so is --project unless PGAI_PROJECT_NAME is set (the
fallback). Positional invocation is not supported.

Arguments:
  --project <name>  project name; drives project resolution via the pp layer
  --key vX.Y.Z      RC version to cancel (format: vX.Y.Z, e.g. v0.15.4)
  --yes             skip the interactive confirmation prompt
  --force           bypass only the Active-RC-matches-version check; the
                    prompt still runs unless --yes is also given. The RC
                    branch and its per-RC record are cleaned up and
                    release-state.md, which then names a different RC,
                    is left unchanged
  --kanban-root DIR  Kanban root to act on, anywhere on the command line (default: $PGAI_AGENT_KANBAN_ROOT_PATH, else this install's shell-env)
  --help            print this message and exit 0

FOOTPRINT — what this script touches vs. leaves alone. <remote> is the
project's git remote: project.cfg [project] git_remote_name, origin when
that key is absent or blank.

  TOUCHES:
    worktrees on rc/<version>    each linked worktree checked out on it is
                                 removed (git worktree remove --force) before
                                 any branch is deleted; never the main worktree
    <remote>/rc/<version>        deleted (git push <remote> --delete) only when
                                 push_to_remote is true, blank or absent (in a
                                 registered project with a dev_tree_path),
                                 PGAI_AGENT_ROLE is cm (any case) or unset, and
                                 the branch is present on <remote>; otherwise
                                 skipped with a line saying why
    local rc/<version>           deleted (git branch -D)
    release-state.md             Active RC / RC Opened At / RC Opened By Task
                                 reset to 'none'
    main branch (local)          checked out; when push_to_remote=true, <remote>'s main
                                 is taken in: a fast-forward, or a merge commit when
                                 local main holds commits of its own;
                                 first reset (git reset --keep) to the commit before
                                 the commits an unfinished release of <version> left
                                 on it, unless its tag holds them or they cannot be
                                 told from other work (one WARNING); before that,
                                 the files of rc/<version> a killed release left
                                 staged on it, exactly as the RC has them, go back
                                 (git restore); checked out before any delete
    HUMAN-APPROVE-<version>-NNN  each approval gate of the version is retired:
                                 its README gains a ## Retired section, so no
                                 later cut of the version counts it; its
                                 status.md and State are left as they are

  DOES NOT TOUCH:
    main branch on <remote>      never pushed. With push_to_remote=true the
                                 push-lag check or the next release pushes
                                 it; with push_to_remote=false the operator
                                 pushes it by hand
    git tags                     never created, moved, or deleted
    release-state.md ## Last Released field
                                 read before the rewrite and written back
                                 unchanged (canonical value comes from the
                                 git tag; cancel never clears it)
    other task folders, status.md
                                 not modified; caller must mark tasks WONT-DO
    queue files                  coder_backlog.md, cm_backlog.md, etc. not modified
    requirements/ files          not renamed or deleted
    priority/ files              not modified
    bugs/ files                  not modified
    artifacts/                   not modified
    dev tree source files        not modified

  NOTE: For a full unwind (task folders, queue markers, requirements file,
  priority files, bug files) use the top-level
  scripts/unwind-rc.sh instead.

  NOTE: To re-run the CM release step without deleting the rc branch, reset
  the CM release task by its task ID (CM-YYYYMMDD-NNN-release-X-Y-Z, listed by
  scripts/dashboard/show-queues.sh --project <name> --details):
  reset.sh --project <name> --key <cm-task-id>

Configuration:
  PGAI_PROJECT_NAME   fallback project name (when --project flag not used)
  REPO_ROOT           override path to the repository root
  PGAI_AGENT_KANBAN_ROOT_PATH
                      path to the kanban root; when unset, read from this install's shell-env
                      (no fallback path)
```
<!-- OPERATOR-VERBS-GENERATED:END verb=cancel-rc -->

<!-- OPERATOR-VERBS-GENERATED:BEGIN verb=release-state -->
#### `release-state`

Generated from `scripts/release-state.sh --help` and this verb's census row. Do not hand-edit between these markers; run `python3 team/scripts/generate_operator_verb_docs.py` (from the repo root) and commit the result instead.

- **Script:** `scripts/release-state.sh`
- **Mutates state:** no
- **Idempotence:** read-only
- **Class:** read
- **REST twin:** `GET /release-state`
- **Implementation:** `module:pgai_agent_kanban.ops.read.get_release_state`

```text
Usage: release-state.sh [OPTIONS]

Print a project's release-state.md fields (read-only).

Options:
  --project NAME     Project name (default: $PGAI_PROJECT_NAME)
  --kanban-root DIR  Kanban root to act on, anywhere on the command line (default: $PGAI_AGENT_KANBAN_ROOT_PATH, else this install's shell-env)
  --help, -h         Show this help and exit

Prints the four validated fields -- active_rc, rc_opened_at,
rc_opened_by_task, last_released -- one 'key=value' line each,
resolved through the SAME validating loader GET /release-state
calls (never a second, independent parse of release-state.md).

Exit codes:
  0  Fields printed
  1  Usage error
  2  Project not found
  3  release-state.md failed schema validation (dual-channel
     error/message/remedy block printed to stderr)
```
<!-- OPERATOR-VERBS-GENERATED:END verb=release-state -->

<!-- OPERATOR-VERBS-GENERATED:BEGIN verb=deep-verify-status -->
#### `deep-verify-status`

Generated from `scripts/deep-verify-status.sh --help` and this verb's census row. Do not hand-edit between these markers; run `python3 team/scripts/generate_operator_verb_docs.py` (from the repo root) and commit the result instead.

- **Script:** `scripts/deep-verify-status.sh`
- **Mutates state:** no
- **Idempotence:** read-only
- **Class:** read
- **REST twin:** `GET /deep-verify-status`
- **Implementation:** `module:pgai_agent_kanban.ops.read.get_deep_verify_status`

```text
Usage: deep-verify-status.sh [OPTIONS]

Print a project's DEEP-VERIFY ledger entries and current status (read-only).

Options:
  --project NAME     Project name (default: $PGAI_PROJECT_NAME)
  --kanban-root DIR  Kanban root to act on, anywhere on the command line (default: $PGAI_AGENT_KANBAN_ROOT_PATH, else this install's shell-env)
  --help, -h         Show this help and exit

Prints the project's resolved cadence (mode: weekly|off, from
[release] deep_verify in project.cfg, else kanban.cfg, else the
default weekly), the most recent verdict, and every ledger
record -- resolved through the SAME functions GET /deep-verify-status
calls (never a second, independent parse of the ledger).

A hook run's record shows its hook, source, arguments, failed
checks, partial reasons and notes; an older cold-build record shows
its verdict as written (built, say) with its images and detail.

Read-only: never runs the deep-verify hook and never writes a
ledger record. To run a verification pass, use deep-verify.sh.

Exit codes:
  0  Status printed
  1  Usage error
  2  Project not found
  3  Malformed ledger, or an unrecognized deep_verify config value
     (dual-channel error/message/remedy block printed to stderr)
```
<!-- OPERATOR-VERBS-GENERATED:END verb=deep-verify-status -->

<!-- OPERATOR-VERBS-GENERATED:BEGIN verb=archive -->
#### `archive`

Generated from `scripts/archive.sh --help` and this verb's census row. Do not hand-edit between these markers; run `python3 team/scripts/generate_operator_verb_docs.py` (from the repo root) and commit the result instead.

- **Script:** `scripts/archive.sh`
- **Mutates state:** yes
- **Idempotence:** idempotent
- **Class:** action
- **REST twin:** `POST /operations/archive`
- **Implementation:** `module:pgai_agent_kanban.archive.run.run_archive`

```text
Usage: archive.sh [OPTIONS]

Move a project's finished items beyond archive_count into $KANBAN_ROOT/archive/<project>/, preview it, restore one item, or reconcile queue lines.

Options:
  --project NAME     Project to archive (required)
  --dry-run          Print the planned moves per category; change nothing
  --count N          Keep the newest N items per category (tasks: per role) live (default: archive_count)
  --restore ID       Move one archived item back, with its queue lines and logs
  --reconcile-queues Move live queue lines naming items no longer live to the archive
  --kanban-root DIR  Kanban root to act on, anywhere on the command line (default: $PGAI_AGENT_KANBAN_ROOT_PATH, else this install's shell-env)
  --help, -h         Show this help and exit

Without --dry-run or --restore the run plans, then moves: only finished items older
than the newest N per category (tasks: per role) move, with their queue lines and
training logs, and each move is recorded in archive/<project>/ARCHIVE-LEDGER.tsv.
Nothing is deleted.
The run then moves any legacy projects/<p>/tasks/archive/requirements/ files into
archive/<project>/requirements/ (PRIORITY-NNNN items into priority/), one ledger row each.
--restore is not combined with --dry-run or --count.

--reconcile-queues runs instead of an archive run: each live tasks/queues/*_backlog.md
line naming an archived, not-live item, or a [x] line whose task folder is in neither
the live project nor the archive, moves to archive/<project>/tasks/queues/<same file>.
Lines naming live items are never touched; a second run moves nothing. Add --dry-run
to list what would move (and what is left, with why) first. Not combined with --count.

Examples:
  archive.sh --project pgai-agent-kanban --dry-run
  archive.sh --project pgai-agent-kanban --restore BUG-NNNN
  archive.sh --project pgai-agent-kanban --reconcile-queues --dry-run

Exit codes:
  0  finished (or nothing to move), dry run printed, item restored, or help shown
  1  refused before anything moved (error / message / remedy on stderr)
  2  stopped at a failing item; earlier moves are in the ledger
  3  skipped: the project's repo lock is held by another process
```
<!-- OPERATOR-VERBS-GENERATED:END verb=archive -->

<!-- OPERATOR-VERBS-GENERATED:BEGIN verb=inbox -->
#### `inbox`

Generated from `scripts/inbox.sh --help` and this verb's census row. Do not hand-edit between these markers; run `python3 team/scripts/generate_operator_verb_docs.py` (from the repo root) and commit the result instead.

- **Script:** `scripts/inbox.sh`
- **Mutates state:** yes
- **Idempotence:** non-idempotent
- **Class:** action
- **REST twin:** `POST /operations/inbox-answer`
- **Implementation:** `module:pgai_agent_kanban.overwatch.inbox.answer_entry`

```text
Usage: inbox.sh [OPTIONS]

List, answer and close the questions in a project's operator inbox.

Options:
  --project NAME     Project whose inbox to use (required; $PGAI_PROJECT_NAME is not read)
  --id ID            Entry ID for answer and close, e.g. INBOX-0001 (case and leading zeros ignored)
  --answer TEXT      The answer to record (answer only)
  --kanban-root DIR  Kanban root to act on, anywhere on the command line (default: $PGAI_AGENT_KANBAN_ROOT_PATH, else this install's shell-env)
  --help, -h         Show this help and exit

Commands:
  list                          Print the open entries (## Open), then the
                                closed ones (## Done).
  answer --id ID --answer TEXT  Record an answer on an open entry; it stays
                                open until closed. A second answer replaces
                                the first. Answering an entry about a bug
                                or priority also appends the answer to the
                                item's ## Operator Answers section and returns
                                a needs-operator item to open.
  close --id ID                 Move an open entry to Done, keeping its answer.

Examples:
  inbox.sh --project pgai-agent-kanban list
  inbox.sh --project pgai-agent-kanban answer --id INBOX-0001 --answer keep
  inbox.sh --project pgai-agent-kanban close --id INBOX-0001

The same inbox over HTTP: GET /projects/{name}/inbox and
POST /operations/inbox-answer (docs/operator-api.md).

Exit codes:
  0  Done
  1  --project names no registered project
  2  Bad input (command, flag, answer or entry ID), an entry already
     closed, or the inbox lock stayed busy
  3  The entry or the project directory does not exist
  4  The inbox file or its lock could not be read or written
Every refusal prints error/message/remedy on stderr and writes nothing.
```
<!-- OPERATOR-VERBS-GENERATED:END verb=inbox -->

<!-- OPERATOR-VERBS-GENERATED:BEGIN verb=install-skills -->
#### `install-skills`

Generated from `scripts/install-skills.sh --help` and this verb's census row. Do not hand-edit between these markers; run `python3 team/scripts/generate_operator_verb_docs.py` (from the repo root) and commit the result instead.

- **Script:** `scripts/install-skills.sh`
- **Mutates state:** yes
- **Idempotence:** idempotent
- **Class:** read
- **REST twin:** `GET /skills`
- **Implementation:** `module:pgai_agent_kanban.lib.skills_install.list_skills`

```text
Usage: install-skills.sh [OPTIONS]

Copy every skill (a directory holding a SKILL.md) under a source directory into the provider CLI skill homes.

Options:
  --dir DIR          Source directory (default: $KANBAN_ROOT/skills)
  --provider P       claude, codex or all (default: all)
  --claude-home DIR  The claude skill home (default: $CLAUDE_CONFIG_DIR/skills or ~/.claude/skills)
  --codex-home DIR   The codex skill home (default: $CODEX_HOME/skills or ~/.codex/skills)
  --list             Print each skill as new, same, changed or invalid per provider; write nothing
  --json             With --list: print the list as JSON (the GET /skills object)
  --dry-run          Print the install plan; write nothing
  --force            Overwrite a changed skill in a provider home
  --kanban-root DIR  Kanban root to act on, anywhere on the command line (default: $PGAI_AGENT_KANBAN_ROOT_PATH, else this install's shell-env)
  --help, -h         Show this help and exit

--dir is laid out <provider>/<skill-name>/SKILL.md, or, with one --provider, a flat
<skill-name>/SKILL.md directory for that provider. A new skill is copied as a whole
directory; a changed one is left as is and reported unless --force is given. Nothing is
removed from a provider home. An install skips a provider whose CLI binary is not on
PATH, with a one-line notice, and exits 3 when that leaves nothing installed; --list
lists every requested provider.

Examples:
  install-skills.sh --list
  install-skills.sh --dry-run
  install-skills.sh --dir ./my-skills --provider codex

Exit codes:
  0  installed or already the same for at least one provider, list or plan printed, or help shown
  1  a skill file could not be written (error / message / remedy on stderr)
  2  usage error (error / message / remedy on stderr)
  3  a changed skill was left as is (re-run with --force to overwrite it), or every
     requested provider was skipped for its missing CLI binary, so nothing was installed
```
<!-- OPERATOR-VERBS-GENERATED:END verb=install-skills -->

<!-- OPERATOR-VERBS-GENERATED:BEGIN verb=install-agents -->
#### `install-agents`

Generated from `scripts/install-agents.sh --help` and this verb's census row. Do not hand-edit between these markers; run `python3 team/scripts/generate_operator_verb_docs.py` (from the repo root) and commit the result instead.

- **Script:** `scripts/install-agents.sh`
- **Mutates state:** yes
- **Idempotence:** idempotent
- **Class:** read
- **REST twin:** `GET /agents`
- **Implementation:** `module:pgai_agent_kanban.lib.agents_install.list_agents`

```text
Usage: install-agents.sh [OPTIONS]

Deploy the installed version's provider agent files ($KANBAN_ROOT/subagents) into the provider CLI agent homes.

Options:
  --provider P       claude, codex or all (default: all)
  --claude-home DIR  The claude agent home (default: $CLAUDE_CONFIG_DIR/agents or ~/.claude/agents)
  --codex-home DIR   The codex agent home (default: $CODEX_HOME/agents or ~/.codex/agents)
  --list             Print each agent file as new, same or changed per provider; write nothing
  --json             With --list: print the list as JSON (the GET /agents object)
  --dry-run          Print the deploy plan; write nothing
  --force            Overwrite a changed agent file in a provider home
  --kanban-root DIR  Kanban root to act on, anywhere on the command line (default: $PGAI_AGENT_KANBAN_ROOT_PATH, else this install's shell-env)
  --help, -h         Show this help and exit

The files are the ones install.sh and upgrade.sh staged for the installed version; the
same files go to every provider. A new file is copied; a changed one is left as is and
reported unless --force is given. It never prompts. A deploy skips a provider whose CLI
binary is not on PATH, with a warning, and exits 3 when that leaves nothing deployed;
--list lists every requested provider.

Examples:
  install-agents.sh --list
  install-agents.sh --dry-run
  install-agents.sh --provider codex

Exit codes:
  0  deployed or already the same for at least one provider, list or plan printed, or help shown
  1  no staged agent files, an agent home could not be written, or python3 is older than 3.12
     (error / message / remedy on stderr)
  2  usage error (error / message / remedy on stderr)
  3  a changed agent file was left as is (re-run with --force to overwrite it), or every
     requested provider was skipped for its missing CLI binary, so nothing was deployed
```
<!-- OPERATOR-VERBS-GENERATED:END verb=install-agents -->

<!-- OPERATOR-VERBS-GENERATED:BEGIN verb=provider-status -->
#### `provider-status`

Generated from `scripts/provider-status.sh --help` and this verb's census row. Do not hand-edit between these markers; run `python3 team/scripts/generate_operator_verb_docs.py` (from the repo root) and commit the result instead.

- **Script:** `scripts/provider-status.sh`
- **Mutates state:** no
- **Idempotence:** read-only
- **Class:** read
- **REST twin:** `GET /providers`
- **Implementation:** `module:pgai_agent_kanban.ops.provider_status.provider_status`

```text
Usage: provider-status.sh [OPTIONS]

Show each agent provider as a wake sees it: CLI and version, login state and method, model and effort, running sessions.

Options:
  --json             Print the report as one JSON object
  --kanban-root DIR  Kanban root to act on, anywhere on the command line (default: $PGAI_AGENT_KANBAN_ROOT_PATH, else this install's shell-env)
  --help, -h         Show this help and exit

One block per provider in kanban.cfg [providers] available, the active one marked.
The tools are asked in the environment a wake has (shell-env, claude-env and secrets
loaded first) through their own status commands: claude auth status, codex login
status. Only the login state and method are printed, never an account, email address
or credential. Sessions are the liveness records whose process runs on this host.
A key-based Codex provider -- the Codex config.toml a wake reads ($CODEX_HOME, else
~/.codex) has a model_provider naming a [model_providers.<id>] table with an env_key --
has no Codex login: its login reads "key provider (<VARIABLE> set)" (--json state
key-provider) and it is ready when that variable is set and non-empty in the wake
environment; unset or empty, the line names it and the secrets and claude-env files to
export it in. Its value is never printed. A config.toml that is not valid TOML leaves
the codex login check as it is and adds one warning naming the file.
A tool missing from the PATH the scheduled wakes run with (the crontab job line's PATH=
with shell-env sourced over it, or the bundled scheduler's environment) is marked
"(not on the scheduler's PATH)" with the shell-env export PATH line that fixes it.
A scheduler: line states which scheduler drives the root (crontab, bundled scheduler
or none configured) and whether the bundled scheduler runs, with its last fired age.
A provider whose usage-limit pause is in force gets a paused: line naming the time
dispatch resumes (--json: paused_until); the pause marker is read, never changed.
When shell-env, claude-env or secrets cannot be loaded, each tool reads "unknown (the
wake environment could not be loaded)" and its login unknown (--json tool_state
unknown), with one warning: line naming why and, for a refusal, its remedy.
No model is called, no server is contacted; nothing is written.

Examples:
  provider-status.sh
  provider-status.sh --json

Exit codes:
  0  the active provider is installed, logged in (key-based: its key variable set), on
     the scheduler's PATH and not paused
  3  it is not (not installed, tool unknown because the wake environment could not be
     loaded, not logged in, login unknown, key variable unset or empty, not on the
     scheduler's PATH, or paused at its usage limit)
  2  usage error
```
<!-- OPERATOR-VERBS-GENERATED:END verb=provider-status -->

<!-- OPERATOR-VERBS-GENERATED:BEGIN verb=code-graph -->
#### `code-graph`

Generated from `scripts/code-graph.sh --help` and this verb's census row. Do not hand-edit between these markers; run `python3 team/scripts/generate_operator_verb_docs.py` (from the repo root) and commit the result instead.

- **Script:** `scripts/code-graph.sh`
- **Mutates state:** yes
- **Idempotence:** idempotent
- **Class:** read
- **REST twin:** `GET /projects/{name}/codegraph/status`
- **Implementation:** `module:pgai_agent_kanban.codegraph.query.status`

```text
Usage: code-graph.sh [OPTIONS]

Ask a project's code graph where a symbol is defined, what calls it and what it calls.

Options:
  --project NAME     Project name (default: $PGAI_PROJECT_NAME)
  --root PATH        Checkout root to read (default: the project's [project] dev_tree_path)
  --json             Print the result as JSON (the document the REST twin returns)
  --depth N          Call levels callers, callees and tests-for walk (default 1);
                     caller levels impact walks (default 2, 0 allowed)
  --changed PATH...  impact, docs-for --for-changes: the changed files, one or
                     more after the flag
  --base REF         impact, docs-for --for-changes without --changed: diff
                     against REF (default: the merge base with the project's RC
                     branch, else its main branch)
  --tests-only       impact: print only the covering test files, one per line
  --budget-lines N   map, pack: the most lines to print, the coverage line
                     included (default: the project's [codegraph] map_budget_lines
                     when positive, else 200; pack_budget_lines, else 150)
  --symbol NAME      pack: a symbol to pack, by name or qualified name; repeatable
  --file PATH        pack: a file whose definitions to pack (relative to the
                     root); repeatable. docs-for: the docs that mention the file
                     or a definition in it
  --for-changes      docs-for: the docs that mention a changed symbol or file
                     (the change from --changed, else git against --base)
  --unresolved       docs-for: every path a doc names that no file in the
                     checkout has
  --no-repair        health: probe and record only; build nothing
  --kind KIND        search: keep only this kind (function, method, class, test,
                     module, script); repeatable
  --limit N          search: the most hits to print, 1 to 200 (default 20)
  --kanban-root DIR  Kanban root to act on, anywhere on the command line (default: $PGAI_AGENT_KANBAN_ROOT_PATH, else this install's shell-env)
  --help, -h         Show this help and exit

Subcommands:
  search TEXT        The definitions whose name or qualified name contains every
                     word of TEXT, best first
  where SYMBOL       Where SYMBOL is defined
  callers SYMBOL     What calls, sources or invokes SYMBOL, each at its call site
  callees SYMBOL     What SYMBOL calls, sources or invokes, each at its definition
  file PATH          The definitions in one file (relative to the root)
  tests-for SYMBOL   The tests that reach SYMBOL
  impact             What a change touches: changed symbols, their callers, covering tests
  map                The repo map: the most-referenced definitions by rank, by file
  pack               The context pack of each --symbol and --file: definition,
                     doc line, direct callers, callees and tests
  docs-for           The docs that mention a symbol, a file or a change, in one
                     of four forms: docs-for SYMBOL, docs-for --file PATH,
                     docs-for --for-changes [--changed PATH...] [--base REF],
                     docs-for --unresolved
  status             The graph's state and reason, coverage and size figures, last build
  extractors         The registered extractors (shipped or project), the extensions each
                     claims, and the languages present with no extractor
  refresh            Bring the graph in step with the checkout, re-reading changed files
  rebuild            Drop the graph and build it again from nothing
  health             Check the dev-tree graph with five probes, repair it within
                     the build time box, and record the verdict

A question prints one 'kind name file:line [confidence]' line per hit,
then a coverage line such as 'coverage: python 100% bash 100%'. A question
on a root with no graph builds it first; status and extractors never build.

impact prints three sections, 'changed:', 'callers (depth N):' and 'tests:',
one hit line each ('not indexed: PATH' for a changed file the graph does
not read), then the coverage line. With --tests-only it prints only the
test file paths, nothing when no test covers the change.

search prints one 'kind qualified_name file:line' line per hit, the signature
after it when the graph has one, best first; then 'more: N not shown' when
--limit cut the list; then the coverage line. Quote a TEXT of several words.
No match prints what where prints for the same text.

map prints one 'kind qualified_name file:line' line per definition, the
signature after it when the graph has one, highest rank first and grouped
by file, then the coverage line, never more lines than --budget-lines.

pack prints, highest rank first, each named symbol's or file definition's
'kind qualified_name file:line' line and signature, then indented 'doc:',
'callers:', 'callees:' and 'tests:' lines, and a 'docs:' line naming each
'<doc>:<line>' that mentions the definition when a doc does; then one
'not indexed:' line naming each name the graph does not hold, then the
coverage line. The lowest-ranked entries are dropped whole to stay within
--budget-lines.

docs-for prints one 'doc <doc>:<line> <token> -> <kind> <qualified_name>
<file>:<line>' line per mention and one 'unresolved <doc>:<line> <path>'
line per path a doc names that no file has, then the docs line ('docs: N
files, M mentions, U unresolved') and the coverage line. It takes exactly
one form; none, or more than one, exits 2.

extractors prints one 'extractor:' line per registered extractor, one
'uncovered:' line per language no extractor reads (with the reason status
gives it), and one 'plugin failed:' line per project plugin that failed.

health prints the verdict line ('health: <verdict>, checked <UTC time>'),
one line per probe (built, current, answers, plugins, headroom: ok,
repaired, 'failed: <reason>' or not run) and one line per repair tried;
--json prints the health record. It checks the project's dev-tree root only
(no --root). status prints the same health line read from that record,
'health: not checked' when there is none, and never probes.

Exit codes:
  0  answered (status or extractors reported; refresh or rebuild built the graph;
     health: healthy, repaired, not applicable or build in progress)
  2  usage error: an unknown flag, a bad subcommand, argument or project, or no
     kanban root (search: a blank TEXT, an unknown --kind or a --limit outside 1 to 200)
  3  the graph is unavailable for this project, or building it failed (the reason is
     printed); health: degraded; docs-for: also the docs are off or not indexed
  4  the symbol or file is not indexed (impact: every changed file is not;
     pack: every name given is not; search: no definition matches TEXT;
     docs-for: the SYMBOL or --file is not)
```
<!-- OPERATOR-VERBS-GENERATED:END verb=code-graph -->
<!-- OPERATOR-VERBS-GENERATED:END section=verb-reference -->

---

## See also

- `HOW_TO.md` (repository checkout) — the narrative operator manual (setup, projects,
  workflows, the dashboard, stopping the system).
- [operator-api.md](operator-api.md) — every verb's REST twin, the verb
  census that governs the set, and the published contract (ICD).
- [OPERATIONS.md](OPERATIONS.md) — diagnosing and recovering from stuck
  states: "Why is this lane not moving?" for a lane that has stopped
  advancing, "When the chain halts" for CM's nine autonomous halt
  triggers and what clears each one.
- `quarantine-recovery.md` (repository checkout) — recovering a quarantined
  project.
