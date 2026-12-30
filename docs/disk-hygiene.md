# Disk Hygiene

Operator guide for `scripts/cleanup/purge-old-files.sh`: why the kanban accumulates filesystem state, what the script does, how to run it safely, every CLI flag, recommended retention values, the safety guarantees you can rely on, and how to wire it into cron.

If you only ever read one section, read **Quick start**. The script is dry-run by default; you can preview every change before anything is deleted.

The temp purge that `scripts/cleanup/cleanup.sh` runs over the framework temp root is described under **The temp purge**, near the end. After it come **Log bounds** (cron-log rotation and the batch-log cap), **Unregistered projects** (what cleanup removes for a project `projects.cfg` no longer lists) and **The unit-test scratch root**.

## Overview

The kanban is an autonomous system. It runs on a wake-script schedule, and every wake produces filesystem state — task folders, status files, artifact directories, debug logs. None of that state is wrong; the framework needs it during the work and shortly after. Over weeks of operation, though, it accumulates faster than most VPS disks can absorb without help.

A representative load looks like this:

- **Task folders** under `projects/<name>/tasks/<task-id>/` — any folder whose name has the shared task-ID shape (e.g. `CODER-20260412-001-add-login-endpoint`, with or without the legacy `CLAUDE-` prefix). Every agent invocation creates one (with a `README.md`, a `status.md`, an `artifacts/` directory, a `logs/` directory). At roughly 23 RCs per day with about 10 tasks per RC, that is ~230 task folders per day per project. Thirty days in, you are looking at 7,000+ folders per project.
- **Log archives** under `projects/<name>/logs/` and `$KANBAN_ROOT/logs/` — `cleanup.sh` rotates daily debug logs into per-day archive directories and deletes archived ones once they are older than its log retention (default 30 days); up to that age they accumulate.
- **Shipped requirement bundles** under `projects/<name>/requirements/` — `vX.Y.Z-bugfix-bundle-*.md` and `vX.Y.Z-priority-bundle-*.md` files remain after the release ships.
- **Closed bug and priority files** under `projects/<name>/bugs/` and `priority/` — operator-authored intake files persist after their target release ships.
- **Pre-upgrade backup tarballs** in `$HOME` — every `upgrade.sh` run writes `pgai-kanban-backup-YYYYMMDD-HHMMSS.tar.gz`, a mode-600 copy of the whole kanban root that holds `secrets`, `claude-env` and `shell-env`, so each old tarball is one more copy of the credentials. A run that ends before its deposit starts has changed nothing and removes its own tarball again; one that fails after keeps it. Once an upgrade has stamped `VERSION` it keeps only the newest `[install] upgrade_backups_keep` (default `3`) of this root's tarballs and deletes the older ones; neither `cleanup.sh` nor this script touches them.
- **Engine build cache** — a cold image build (the deep-verify image lane, `scripts/run-cold-build-tests.sh`, `scripts/cold-build-now.sh`) builds with `--no-cache`, so the docker build cache records and podman untagged layer images it makes are never reused; the cold-build lane removes the ones each build made when the build ends, passed, failed or interrupted, by record ID under docker and as untagged images under podman, and keeps the cache and images that were there before. A docker whose buildx cannot list its cache (`docker buildx du --format json`) keeps those records, and the run prints one line naming the build cache size left; `docker builder prune` reclaims it by hand.

Left alone, this state will eventually fill the disk and stall the chain. The recovery from a full disk mid-RC-cycle is unpleasant and typically results in heavier-than-necessary cleanup performed in a hurry. `scripts/cleanup/purge-old-files.sh` exists so you can stay ahead of disk pressure on a planned cadence rather than reacting to it.

The script is purely additive. It does not replace `scripts/cleanup/cleanup.sh` — see "Relationship to scripts/cleanup/cleanup.sh" below.

## Quick start

Every command in this guide runs from the kanban root:

<!-- doc-lint: skip — changes into the live kanban root, which the harness tempdir does not provide -->
```bash
cd "${PGAI_AGENT_KANBAN_ROOT_PATH:-$HOME/pgai_agent_kanban}"
```

Nothing needs exporting first. The script takes the root from `--kanban-root` when given, else from the root variables, else from the `shell-env` of the install it sits in, which `install.sh` writes; the full order is in the header of `scripts/lib/env_bootstrap.sh`. `--help` answers with no root at all.

Preview what would be purged with all defaults — safe, no deletions:

```bash
scripts/cleanup/purge-old-files.sh
```

The output is grouped by project and category. Each candidate is tagged `[WOULD PURGE]`. Nothing is deleted. Read the preview, decide you are comfortable, then run the same command with `--apply`:

```bash
scripts/cleanup/purge-old-files.sh --apply
```

That is the entire daily workflow. Everything else in this guide is tuning.

## Full CLI reference

Every flag, every default, with at least one example for each.

### `--days N`

Default retention in days for all categories except log archives. Files older than this many days become candidates for purge. Default: `30`.

```bash
# Use a 14-day cutoff for everything except logs
scripts/cleanup/purge-old-files.sh --days 14
```

Per-category overrides (below) take precedence over `--days` when both are set.

### `--tasks-days N`

Override retention for task folders. Default: `30`.

```bash
# Keep task folders for two weeks only
scripts/cleanup/purge-old-files.sh --tasks-days 14 --apply
```

A task folder is eligible only if its `status.md` reports a terminal state (`DONE` or `WONT-DO`) and the newest change in the folder — the folder itself or any file in it — is past the threshold. `BLOCKED` folders are preserved unless you explicitly opt in with `--include-blocked`.

### `--logs-days N`

Override retention for log archive files under `projects/<name>/logs/*/archive/` and `$KANBAN_ROOT/logs/`. Default: `7`.

```bash
# Keep log archives for three days
scripts/cleanup/purge-old-files.sh --logs-days 3 --apply
```

Logs default to a much shorter retention than other categories because they accumulate the fastest and have the least long-term value. The 7-day default is preserved even when you set `--days` alone; pass `--logs-days` explicitly to change it.

### `--bundles-days N`

Override retention for shipped requirement bundles under `projects/<name>/requirements/`. Default: `30`.

```bash
# Keep shipped bundles for 60 days
scripts/cleanup/purge-old-files.sh --bundles-days 60 --apply
```

A bundle is eligible only if its filename matches `*-bugfix-bundle-*.md` or `*-priority-bundle-*.md`, the matching release-notes file for the target version exists (i.e. the bundle shipped), and the bundle mtime is past the threshold. A misnamed file or an unshipped bundle is never purged.

### `--bugs-days N`

Override retention for closed bug files under `projects/<name>/bugs/`. Default: `30`.

```bash
# Keep bug history for a quarter
scripts/cleanup/purge-old-files.sh --bugs-days 90 --apply
```

A bug file is eligible only if its `## Status` field is `done` or `wont-do` and the file mtime is past the threshold. Open bugs are never purged.

### `--priorities-days N`

Override retention for closed priority files under `projects/<name>/priority/`. Default: `30`.

```bash
# Keep priority history for a quarter
scripts/cleanup/purge-old-files.sh --priorities-days 90 --apply
```

Same rule as bugs: terminal state plus mtime past threshold.

### `--project NAME`

Limit the purge to a single project. Without this flag, every project under `projects/` is processed. Default: all projects.

```bash
# Only touch one project (pgai-chomp-man is the Chomp-Man demo's; name one of yours)
scripts/cleanup/purge-old-files.sh --project pgai-chomp-man --apply
```

If the named project does not exist, the script exits with an error and changes nothing.

### `--kanban-root DIR`

Purge the kanban root at `DIR`. It wins over every other source of the root, so it runs with nothing exported and from any directory. Default: the root variables, else the `shell-env` of the install the script sits in, in the order the header of `scripts/lib/env_bootstrap.sh` states. A `DIR` that is not a directory is refused (`purge_old_files.kanban_root_missing`, exit 1) before anything is read or deleted.

```bash
# Preview a purge of the default install root
scripts/cleanup/purge-old-files.sh --kanban-root "$HOME/pgai_agent_kanban"
```

### `--include-blocked`

Also purge task folders whose status is `BLOCKED`. This is an explicit opt-in because `BLOCKED` means a human needs to look at it; deleting `BLOCKED` work silently is almost always wrong.

```bash
# Aggressive cleanup: also purge old BLOCKED tasks (rare)
scripts/cleanup/purge-old-files.sh --include-blocked --apply
```

Use this only when you have already triaged outstanding `BLOCKED` work and decided the old ones are abandonable.

### `--apply`

Actually delete the candidates. Without this flag, every run is a dry-run.

```bash
scripts/cleanup/purge-old-files.sh --apply
```

This is the only way to make the script delete anything. If `--apply` is not on the command line, the script will not touch a file.

### `--archive`

Before deleting, copy every candidate into a single tarball at `$KANBAN_ROOT/archive/purge-YYYYMMDDTHHMMSSZ.tar.gz`. If the tar step fails, the run aborts and nothing is deleted.

```bash
# Archive everything before deleting — cheap insurance
scripts/cleanup/purge-old-files.sh --archive --apply
```

The tarball preserves the relative path from `$KANBAN_ROOT`. To restore an item, extract the tarball into `$KANBAN_ROOT`:

```bash
cd "$KANBAN_ROOT"
tar -xzf archive/purge-20260517T030000Z.tar.gz
```

In dry-run mode, `--archive` causes the planned tarball path to appear in the summary so you know where the file would be written. No tarball is created in dry-run.

### `--verbose`

Show every file considered, including `[SKIP]` entries (too recent, wrong state, active-RC guard, a prerequisite of an unfinished task). Useful when you want to confirm the script is seeing a file you expected it to purge.

```bash
scripts/cleanup/purge-old-files.sh --verbose
```

### `--quiet`

Suppress per-file output. Only the run banner and final summary are printed. Useful inside cron.

```bash
scripts/cleanup/purge-old-files.sh --quiet --apply
```

`--verbose` and `--quiet` are mutually exclusive.

### `--help` / `-h`

Print the usage text and exit.

## Per-category retention guidance

Defaults are conservative — they err on the side of keeping things. Tighten or relax them based on the disk you have and the history you want to keep.

| Category   | Default | Tighter (low disk)         | Looser (long history)     |
|------------|---------|----------------------------|---------------------------|
| Tasks      | 30 days | `--tasks-days 14`          | `--tasks-days 60`         |
| Logs       | 7 days  | `--logs-days 3`            | `--logs-days 14`          |
| Bundles    | 30 days | `--bundles-days 14`        | `--bundles-days 90`       |
| Bugs       | 30 days | `--bugs-days 14`           | `--bugs-days 90`          |
| Priorities | 30 days | `--priorities-days 14`     | `--priorities-days 90`    |

Notes on tuning:

- **Tasks dominate volume.** They are the largest single source of files and grow linearly with chain throughput. If you only tune one number, tune `--tasks-days`.
- **Logs dominate file count.** Daily-rotated archives accumulate quickly. Seven days is a sensible default; three is usually safe if you do not debug from week-old logs.
- **Bugs and priorities are intake history.** They are tiny on disk but valuable for context. Most operators set these to 90 days even when they tighten everything else.
- **Bundles are stable after ship.** Once a bundle has shipped (its release-notes exists), it is unlikely to be read again. Thirty days is fine; longer if you cross-reference shipped bundles during retros.

A common combined invocation:

```bash
scripts/cleanup/purge-old-files.sh \
    --tasks-days 14 \
    --logs-days 3 \
    --bundles-days 30 \
    --bugs-days 90 \
    --priorities-days 90 \
    --archive --apply
```

That keeps the working set tight, log churn aggressive, and intake history broad — with an archive tarball you can mine if you need to.

## Safety guarantees

The script is built around the assumption that an operator will run it half-asleep at some point, so the destructive paths are gated and the guards are explicit. These are the guarantees you can rely on.

### Dry-run is the default

Running `scripts/cleanup/purge-old-files.sh` with no flags shows you a preview. Nothing is deleted. The word `DRY-RUN` appears in the banner so you cannot miss it. To actually delete files, you must type `--apply` on the command line. There is no environment variable, config file setting, or alias that flips the default — `--apply` is the only way.

This is the single most important safety property. It exists because the cost of an unintended apply is much higher than the cost of running the preview an extra time.

### Active-RC defense

Even when a task folder is old, the script refuses to touch it if the project has an active RC and the task is referenced by that RC's open requirement bundle. This prevents purging the working set during a stalled release cycle.

In practice: if `rc/v0.24.8` is still open and its requirements bundle still mentions `CODER-20260315-002-add-login-endpoint`, that task folder will be skipped even if it is 90 days old. The script logs the skip so you can see it happened.

You do not configure this guard. It is always on.

### BLOCKED tasks are preserved

A task folder whose `status.md` reports state `BLOCKED` is never purged unless you pass `--include-blocked` explicitly. `BLOCKED` is the kanban's signal that a human needs to look at something; deleting `BLOCKED` work would discard the signal along with the work.

If you want to clean up old `BLOCKED` folders, triage them first (mark as `WONT-DO` if abandoned, or unblock and let the chain consume them), then run the script normally.

### Tasks an unfinished task waits on are preserved

A finished task folder is kept while a task that is not `DONE` or `WONT-DO` names it under `## Prerequisites`, even with `--include-blocked`: the wake reads a prerequisite with no folder as unmet, so the waiting task would never start. With `--verbose` the run prints one `[SKIP]` line naming the waiting task. Once nothing unfinished names the folder, a later run purges it as usual. If the list of waited-on tasks cannot be read, the run purges no task folder, says so on one line, and still purges the other categories.

### Recent work is preserved

The retention check uses file mtime, not creation time, and the threshold applies to the folder's most recent modification. A task folder that was touched yesterday is not eligible regardless of when it was created. This is the guard that protects in-flight work from a too-aggressive `--tasks-days` value.

### Static files are skipped

The script never traverses `.git/`, `hooks/`, or `workflows/`. It never touches `README.md`, `PROJECT.cfg`, or `release-state.md`. These are framework structure, not state, and they are out of scope for any purge run.

Shipped bundles also get a secondary guard: the script only treats a `*-bugfix-bundle-*.md` or `*-priority-bundle-*.md` file as a shipped bundle if the matching `release-notes/<vX.Y.Z>.md` exists. A misnamed file that happens to match the pattern but has not actually shipped is left alone.

### Archive mode is recoverable insurance

With `--archive`, every candidate is copied into `$KANBAN_ROOT/archive/purge-TIMESTAMP.tar.gz` before any deletion. If `tar` fails, the run aborts before any file is removed. If you realize after the fact that you wanted something, extract the tarball and put it back.

The archive itself is a candidate for future purges only after 90 days, so you have a long window to retrieve.

### Audit log

Every run writes a log to `$KANBAN_ROOT/logs/purge-YYYYMMDDTHHMMSSZ.log`. The log records every file considered and every action taken, with greppable tags (`[WOULD PURGE]`, `[PURGED]`, `[SKIP]`, `[PURGED dir]`). If you ever need to answer "what did the purge do last Sunday?", the log answers it.

To count what shipped:

```bash
grep -c '^\[PURGED\]' "$KANBAN_ROOT/logs/purge-20260517T030000Z.log"
```

## Cron integration

If your disk pressure justifies it, schedule a weekly purge under cron. The recommended pattern is Sunday early-morning UTC, with `--archive` for safety:

```cron
# Weekly purge, Sunday 03:00 UTC, archive before delete
0 3 * * 0 PGAI_AGENT_KANBAN_ROOT_PATH=$HOME/pgai_agent_kanban \
    $HOME/pgai_agent_kanban/scripts/cleanup/purge-old-files.sh --archive --apply \
    >> $HOME/pgai_agent_kanban/logs/cron-purge.log 2>&1
```

A few notes on running under cron:

- **Name the root on the cron line.** Cron starts with a minimal environment. With the variable unset the script falls back to the install's `shell-env`, and stops with `env_bootstrap.kanban_root_unset` when that file does not export the root; exporting it on the line, as above, does not depend on the file.
- **Use the absolute path to the script.** Cron's `PATH` does not include your kanban root.
- **Redirect both stdout and stderr** (`>> ... 2>&1`) so the cron log captures the summary line and any error messages.
- **Append, do not overwrite.** Use `>>` so successive cron runs leave history rather than stomping each other.
- **Pair with `--quiet` if the cron log is noisy** — the per-file lines are redundant once you trust the run, and the summary is always printed regardless.

The cron entry is not added by default. It is operator-initiated because your disk pressure and history-retention preferences are not the framework's call to make.

## Relationship to `scripts/cleanup/cleanup.sh`

The kanban ships two disk-management scripts. They are complementary, not redundant.

| Script | Cadence | Scope | What it does |
|---|---|---|---|
| `scripts/cleanup/cleanup.sh` | Weekly under cron (Sundays at 04:00), hourly under pseudocron; its temp purge also runs through `cleanup_logs.sh` (daily under cron, hourly under pseudocron) | Logs, briefs, framework temp | Rotates per-project debug logs into archive directories; deletes log files and archived debug logs past `PGAI_CLEANUP_RETENTION_DAYS`; reports terminal task folders past `PGAI_CLEANUP_TASK_RETENTION_DAYS` but never deletes a task folder; leaves shipped requirements to `scripts/archive.sh`; removes the bookkeeping of unregistered projects (see "Unregistered projects" below); sweeps the framework temp directory per project and by age (see "The temp purge" below). Its companion `cleanup_logs.sh` also rotates the cron logs and `logs/pseudocron.log` and caps the batch-log count (see "Log bounds" below). |
| `scripts/cleanup/purge-old-files.sh` | Weekly or monthly (operator-initiated) | Tasks, log archives, shipped bundles, closed bugs, closed priorities — per project, configurable | Removes the broader categories of accumulated state with per-category retention, active-RC defense, BLOCKED preservation, and an optional archive tarball. |

In practice:

- **`cleanup.sh` is housekeeping.** It runs on the installed schedule (weekly under cron, hourly under pseudocron), keeps daily churn from getting out of hand, and rotates log files into archives. You set it up once and forget it.
- **`purge-old-files.sh` is gardening.** It runs on your schedule, with broader scope, and gives you preview-before-commit control over what gets removed.

You want both. `cleanup.sh` keeps the daily firehose tame; `purge-old-files.sh` periodically clears the archive directories on its shorter cutoff, plus the shipped bundles and the closed intake files that `cleanup.sh` does not address.

If you have to pick one, pick `cleanup.sh` — log rotation is non-negotiable. But once `cleanup.sh` is running, `purge-old-files.sh` is the tool that keeps your disk usage flat over a quarter rather than climbing.

## The temp purge

`scripts/cleanup/cleanup.sh` sweeps the framework temp root (`PGAI_AGENT_KANBAN_TEMP_DIR`, default `/tmp/pgai_kanban_tmp`) per project and by age, after ending the tmux servers killed test runs left running. Step 6 of a full run and a `--temp-only` run do the same sweep. The log cleanup, `scripts/cleanup/cleanup_logs.sh`, runs it too: the next day under cron, the next hour under pseudocron. A sweep skipped because a lock was held is also retried by the first wake that ends with no lock held (step 5). Flags are in each script's `--help`.

Preview it before the first sweep on a long-running install. That sweep clears everything aged that earlier runs left, which can be many gigabytes:

```bash
scripts/cleanup/cleanup.sh --temp-only --dry-run
```

### What one sweep does

The temp root holds two kinds of entry. **Project subtrees** are the temp folders of registered projects (`PP_TEMP_DIR`, default `<temp root>/projects/<name>`, or `<temp root>/projects/<name>@<hash>` when another install sharing the temp root owns the plain folder); for a project whose `project.cfg` `temp_dir` points elsewhere, its default folder is swept too when it exists, since it still holds the project's worktrees. **Install-wide entries** are every other top-level entry. Before either, the sweep ends the tmux servers killed test runs left running.

1. **Leftover test tmux servers first.** A test's private tmux server runs on a socket named `pgai-test-<pid>-<hex>`, `<pid>` being the test process that started it, and a test run killed before its teardown leaves the server running. The sweep looks in your tmux directory (`$TMUX_TMPDIR/tmux-<uid>`, `/tmp` when `TMUX_TMPDIR` is unset) and in each per-test tmux directory (`tmx-*/tmux-<uid>` under `/tmp/pgai_kanban_tmp`, or under `PGAI_TEST_TMUX_ROOT` when set). A server on such a socket whose `<pid>` is no live process is ended (`tmux kill-server`) and its socket removed once it is older than 1 day, the name list's default age rule. A server's age is its socket file's modification time, which tmux sets when the server starts. Kept: a younger leftover, a server whose `<pid>` is a live process, a socket you do not own, and every server on a socket under any other name. Each server ended (`would end` in a dry run) or kept for its age is logged by name. This step runs whatever lock is held, and a failure is one warning line that changes neither the sweep nor the run's exit status.
2. **Each project subtree, on its own.** The sweep probes that project's chain lock (`locks/repo-wake-<id>.lock`) with a non-blocking `flock` and releases it at once. Held: that subtree alone is skipped. Free: it is swept. A folder several projects use, because one project's `temp_dir` names another's folder, is swept once, for the first project in `projects.cfg`, and judged by the tasks and locks of each of them: a `WORKING`, `BLOCKED` or `TESTING` task of any of them keeps its worktree, the chain lock of any of them skips the folder, and while it is swept a lock taken anywhere under `locks/` stops it. The purge never holds a chain lock while it sweeps, and never releases or takes over one another process holds, so a wake that wants the lock gets it at once. The lock is probed again before each removal and just before the folder is deleted: once a wake has taken it, the rest of that subtree is kept, the log says the lock is held, and the summary names the subtree as `chain lock taken during the sweep`.
3. **The install-wide entries, once per run.** They are swept only when no lock under `locks/` is held at that instant; otherwise they wait for the next run or the retry of step 5. A lock taken part-way stops that sweep the same way, and the summary reads `install-wide entries: stopped`. Their `worktrees/` entries, every project's when `[paths] worktree_base` is shared, are judged against every registered project's tasks; a `worktrees/<project>/` folder is kept and each worktree in it is judged against that project's tasks. A run over every project (no `--project`) sweeps in the first project's pass, and the later passes log that the sweep already ran.
4. **One summary line** ends the sweep, logged and written to the run's summary log as `temp_purge:`. A dry run says `would remove`; each skip names the op its lock holder recorded. Its last field counts the leftover tmux servers. With one project's chain lock held, both that subtree and the install-wide entries are skipped:

   ```text
   removed 12 item(s); project subtrees swept: alpha; skipped: beta (chain lock held, op=wake-chain:beta); install-wide entries: skipped (a lock under <kanban root>/locks is held: <lock path>, op=wake-chain:beta); leftover tmux servers: ended 0, kept 0 younger than the age rule
   ```

5. **A skipped sweep is retried when a wake ends; seven skips in a row raise one inbox entry.** Each scheduled run that skips the install-wide entries, `cleanup.sh` or `cleanup_logs.sh`, adds one to a count kept in `logs/temp-purge-install-skip.streak` at the kanban root. While that file exists, every wake, after it has given back its chain locks, checks the locks: with none held under `locks/` it runs the same sweep as `cleanup.sh --temp-only`, with every rule above, so the subtrees and entries a scheduled run skipped go as soon as the locks are free. A wake that finds no streak file does nothing more than that one check. A retry that is skipped again adds nothing to the count. The seventh skip in a row writes one operator inbox entry, source `temp-purge`, to the project whose lock was held last, and none again while the streak lasts. A completed install-wide sweep, scheduled or retried, ends the streak; a dry run counts nothing and starts no retry. Nothing waits on the entry, and the run's exit status is the same with or without it. Its `How to answer` says the next wake that ends with no lock held sweeps by itself and names the command that lists the held locks; close it as [OPERATIONS.md](OPERATIONS.md) "The operator inbox" shows.

### Age

An entry's age is the time since the newest modification time of the entry and of everything under it; symlinks are not followed. A folder that holds one freshly written file is young, however old the folder is. An entry goes only once its age is past its rule.

### What goes and what stays

| Entry | Rule |
|---|---|
| A listed name of class `self` or `purge` | Removed once older than its age rule: 1 day unless the name list says otherwise (`unwind-rc-*-backup-*` is 14 days). |
| `pollution/`, the files the wake moved out of a project's dev tree | Kept at any age while the operator-inbox entry announcing the move is open; once it is closed, removed by the `purge` rule. |
| A listed name of class `keep` (`.kanban-root`, `api`, `doc`, `projects`, `provider_claude`, `provider_codex`) | Kept at any age. |
| `worktrees/<task>` | Kept at any age while the task's `## State` is `WORKING`, `BLOCKED` or `TESTING` (at the install-wide root, in any registered project); any other worktree is removed once older than 1 day. |
| `detached/<task>/<name>/` (a detached runner job) | Kept while its supervisor or job group leader is alive, by the pid and start time the runner recorded. Otherwise removed 1 day after its `exit` file, or, with no `exit`, 1 day after the time in `started`. |
| `wakeup/` entries | `wakeup/stop` is kept at any age; the rest are removed once older than 1 day. |
| `token_capture/` entries | Removed once older than 1 day. |
| `test-runs/pgai-test-run.*` (a unit-test scratch root) | Kept while the runner its `.runner-record` names is still running, or a process works inside it; otherwise removed once older than 1 day. Any other `test-runs/` entry is judged as an unlisted name. |
| Agent scratch: an unlisted entry in a project subtree | Removed once older than `[cleanup] scratch_max_days` (default `7`); `0` keeps it at any age. |
| An unlisted install-wide entry, provider session folders (`claude-*`, `codex-*`, `gemini-*`) and agent `sandbox-*` and `tester*-*` folders included | Kept at any age. |

The temp root, the project subtrees and the container folders themselves (`worktrees`, `wakeup`, `token_capture`, `detached`, `test-runs`) are never removed. Two more guards hold everywhere:

- **The stop file is kept.** Neither the stop file the wake checks, wherever `[wake] stop_file` puts it, nor `<temp root>/wakeup/stop` is ever removed; the rest of the entry that holds one is swept as usual.
- **Processes are stopped first.** A directory goes only after every process working inside it is stopped: SIGTERM, then SIGKILL after `KILL_GRACE_SECONDS` (default 30), each logged with its pid and command. A directory an operator's terminal is working in is kept, and the log says why.

`scratch_max_days` is a `kanban.cfg [cleanup]` key; `PGAI_CLEANUP_SCRATCH_MAX_DAYS` in the environment wins over it. A value that is not a whole number keeps agent scratch for that run and logs a warning.

Not handled by the purge:

- The operating system's own `/tmp` cleaner can still remove an old `BLOCKED` task's worktree, since worktrees live under the temp root.
- Dashboard state is not in the temp tree: it lives in `<kanban root>/logs/dashboard/` ([dashboard.md](dashboard.md), "Where dashboard state lives"). A `dashboard` folder an older install left in the temp root is a `purge` name, removed once older than 1 day.
- Cron logs, `logs/pseudocron.log` and the batch-log count are bounded by `cleanup_logs.sh` ("Log bounds" below).
- The subtree of a project no longer registered is removed by `cleanup.sh` Step 2c ("Unregistered projects" below), not by the purge.

### The name list

`team/pgai_agent_kanban/lib/temp_names.py` holds `TEMP_NAMES`, one entry for each top-level name the kanban's scripts and runners make under the temp root or a project subtree: its pattern, the file that creates it, its class and its age rule. The purge removes a listed name only by its entry, and an unlisted install-wide name never.

| Class | Meaning |
|---|---|
| `self` | The creator removes it when its run ends; the purge takes what a killed run left. |
| `purge` | The creator leaves it for the purge. |
| `container` | A long-lived folder; its entries are swept by that container's rule (the table above), never the folder. |
| `keep` | Never removed. |

A pattern matches a top-level name exactly, or, when it holds `*`, `?` or `[`, as a shell glob over the whole name (`*` matches dots too). Exact patterns are tried before globs, so a fixed name is never answered by a broader glob.

**Adding a name.** When a script you write makes a new top-level temp name:

1. Add an entry to `TEMP_NAMES`, in its class's group. For example, `_entry("new-tool.*", "team/scripts/new-tool.sh", SELF)`. Pass `age_days=N` for a rule other than 1 day, and a note when the name needs one.
2. Choose the class by who removes it: `SELF` when the script deletes it on exit, `PURGE` when it leaves it behind on purpose, `KEEP` only for state that must outlast every run.
3. For a name nothing in the code makes any more but older installs still hold, keep the entry with `DECLARED` as its creator and a note saying where the name comes from.
4. Run the lint below.

Never list provider session folders: being unlisted is what keeps them.

### The name-list lint

From a dev tree's root:

```bash
python3 team/scripts/lint_temp_names.py
```

It derives the names the code creates and compares them with the list. The creators it finds are the first argument of `pgai_mktemp`, `pgai_mktemp_d` and `pgai_temp_subdir` in bash under `team/scripts` and `team/verification`, fixed names joined to the temp root, and Python `tempfile` calls given `dir=` of the temp root. Both gated runners run it as a quality lint — once, in the unit runner, when `run-gated-suites.sh` starts both: findings are recorded under the temp root's `lint/` (`temp_names_unit.json`, or `temp_names_integration.json` from an integration runner started on its own) and never change a run's exit status. The lint itself exits 0 whatever it finds; `--help` lists its flags.

| Finding | Means | Clear it by |
|---|---|---|
| `unlisted` | The code makes a name the list does not hold. | Adding the name, as above. |
| `uncreated` | A list entry no code makes. | Removing the entry, or setting its creator to `DECLARED` with a note when the name is still made outside the code. |
| `unresolved` | A call site, by file and line, whose name is built from a variable. | Giving the call a literal name, or, when the variable name is deliberate and every name it can make is listed, adding a `VariableSite(file, statement, reason)` to `VARIABLE_NAME_SITES` in the name list, the statement copied from the line the finding names. |
| `unused` | A `VARIABLE_NAME_SITES` entry that accepts no variable-name call site: either it matches none (its code moved or changed), or it is surplus, every call site in its file with its command being already accepted by another entry. | For an entry matching no call site, updating its statement to the site's current command, or removing it when the site is gone; for a surplus entry, removing it. |

## Log bounds

The log cleanup, `scripts/cleanup/cleanup_logs.sh` (daily under cron, hourly under pseudocron), bounds the cron logs, the pseudocron log and the batch logs after its small-log prune and before the temp purge. Everything is a rename, a copy or a delete inside the kanban root, as the user cleanup runs as: no root, no `logrotate`, no compression.

Preview it; `--dry-run` names every rename, copy and deletion and changes nothing:

```bash
scripts/cleanup/cleanup_logs.sh --dry-run
```

**Cron logs.** Each `logs/cron-*.log` at the kanban root larger than `cron_log_max_bytes` is renamed to `.1`; an existing `.1` moves to `.2`, and so on. At most `cron_log_keep` rotated copies are kept (`.1` is the newest); an older one is deleted. The log is only renamed, never copied or truncated, so:

- a firing still writing to it finishes in the renamed file;
- the next cron firing (`>>`) opens a new `cron-*.log`;
- the dashboard's log panes (`tail -F`) follow the new file by name.

**The pseudocron log.** `logs/pseudocron.log` rotates under the same rule as `logs/cron-*.log`: the same `cron_log_max_bytes` and `cron_log_keep`, the same `.1` ... `.N` shift. The one difference is that the running scheduler keeps it open and never reopens it, and its heartbeat is read from that name, so it is copied to `.1` and emptied in place rather than renamed. The scheduler's next line lands at the start of the emptied file; a line written between the copy and the emptying is lost.

**Batch logs.** Of the `*.log` files directly in `logs/agents/`, only the newest `batch_log_keep` by modification time are kept; the rest are deleted, oldest first. The cap counts what the age and trivial-size purges ("Log retention (two-tier model)" in [OPERATIONS.md](OPERATIONS.md)) left, and adds to them.

| `kanban.cfg [cleanup]` key | Environment override | Default | Limits |
|---|---|---|---|
| `cron_log_max_bytes` | `PGAI_CLEANUP_CRON_LOG_MAX_BYTES` | `52428800` (50 MiB) | `0` turns rotation off |
| `cron_log_keep` | `PGAI_CLEANUP_CRON_LOG_KEEP` | `4` | at least `1` |
| `batch_log_keep` | `PGAI_CLEANUP_BATCH_LOG_KEEP` | `20000` | `0` turns the cap off |

A value that is not a whole number, or a `cron_log_keep` below 1, prints a `WARNING` and its default is used. A rename, copy or deletion that fails prints a `WARNING` naming the file; the temp purge still runs and the job then exits 1, so its cron log shows a failed run.

## Log bounds on a pseudocron host

A pseudocron install runs both cleanup scripts every hour: `cleanup.sh` at minute 0 and `cleanup_logs.sh` at minute 15, from the two active lines every tier template carries (`pseudocron.md` in the repository checkout, "Maintenance jobs"). Every bound is a size, a count or an age, so hourly runs enforce the same limits a cron run does, with less overshoot between runs. Under cron the same table holds at the crontab's cadence.

| Log | What bounds it | When, under pseudocron |
|---|---|---|
| `logs/cron-*.log` — every job's output, the cleanup jobs' own included | Renamed to `.1` once larger than `cron_log_max_bytes`, at most `cron_log_keep` copies kept ("Log bounds" above) | Hourly, minute 15 |
| `logs/pseudocron.log` | The same rule, copied to `.1` and emptied in place | Hourly, minute 15 |
| `logs/agents/*.log` — the batch logs | Trivial logs (smaller than `PGAI_CLEANUP_TRIVIAL_LOG_BYTES`, older than `PGAI_CLEANUP_TRIVIAL_LOG_HOURS`) deleted, and every log past `PGAI_CLEANUP_RETENTION_DAYS` | Hourly, minute 0 (`cleanup.sh` Steps 0 and 1) |
| | Logs under 1024 bytes and two or more whole days old deleted; only the newest `batch_log_keep` kept | Hourly, minute 15 |
| `logs/debug/<agent>.log`, kanban-wide and per project | Moved to `logs/debug/archive/<YYYYMMDD>-<agent>.log` once last written on an earlier UTC day; archives deleted past `PGAI_CLEANUP_RETENTION_DAYS` | The first run after each UTC midnight, minute 0 (`cleanup.sh` Step 4) |
| `cleanup.sh` summary logs (`logs/agents/cleanup-*.log`) and `purge-old-files.sh` audit logs (`logs/purge-*.log`) | Deleted past `PGAI_CLEANUP_RETENTION_DAYS`. An hourly full run writes one summary log per project, so 24 a day per project are kept until they reach that age | Hourly, minute 0 (`cleanup.sh` Steps 1 and 4) |

Neither cleanup script bounds `actions.log`, the per-task logs under `projects/<name>/tasks/<task-id>/logs/`, or the host activity log `logs/activity.log`, which is append-only. A task's logs leave the live project with its task folder, through the archive or `purge-old-files.sh`. A log not in the table is not bounded by either cleanup script.

On a host whose `pseudocron.cfg` predates the active cleanup lines, neither script runs and none of these bounds applies until the two lines are uncommented (`pseudocron.md`, "Maintenance jobs").

## Unregistered projects

A project taken out of `projects.cfg` by hand, or removed without `remove-project.sh --force`, leaves bookkeeping that nothing else reads. Step 2c of a full `cleanup.sh` run removes it. `--trivial-only` and `--temp-only` runs skip the step; it is kanban-wide, so in a run over every project the first pass does the work.

For a project name not in `projects.cfg`, Step 2c removes:

- `locks/wake-batch-<agent>-<project>.record` and `.lock`, the project read from the `op` the record or lock carries, never from the file name; a record whose batch is still running is kept;
- `locks/lock-starvation/<project>/`;
- `locks/overwatch-<project>.lock`, `locks/overwatch-runaway-<project>.lock`, and `locks/operator-inbox-<project>.lock` in `locks/` and in `projects/<project>/locks/` (the only file it removes inside a project folder);
- the `locks/task-liveness/` records of tasks only that project holds, once their agent is dead;
- `locks/wake-idle-<agent>-<project>.stamp` and `locks/wake-halt-<agent>-<project>.stamp`;
- `locks/repo-wake-<id>.lock` when no registered project resolves to that id;
- the project's temp subtree, `<temp root>/projects/<project>/` or `<temp root>/projects/<project>@<hash>/` (the project name is the folder name before `@`), once nothing in it changed for a day and no process runs inside it, and only when its owner marker names this install (below).

**Another install's temp subtree is kept.** Several installs may share one temp root. When a project's temp subtree is created, it gets an owner marker, `.kanban-root`, holding the kanban root and the install id of the install that made it. The install id is one random line in the kanban root's `.install-id`, written the first time the install marks a folder and kept by `upgrade.sh`; it does not change when the install is moved, so a moved install keeps its folders and their worktrees, rewriting the kanban root in each marker the next time it uses the folder, and a new install at the old path does not own them. A copy of an install has the same id at two paths; the kanban root in the marker then decides. A marker written before markers held an id names only a kanban root and is read as that install's; it gets the id the next time that install uses the folder. A second install with a project of the same name uses its own folder, `projects/<project>@<hash>`, the hash taken from its install id, so the two never share one. Step 2c removes a subtree only when its marker names this install. A subtree whose marker names another install is that install's: it is kept, with one line naming it. A subtree with no marker, or one that cannot be read or names no root, is kept too, with one line giving the `rm -rf` command that removes it by hand once no install uses it. `scripts/cleanup/test-cleanup.sh` likewise never lists a folder inside a subtree whose marker names another install.

**A held lock is kept.** A lock file goes only when a non-blocking `flock` on it is granted, and the flock is held across the delete. A lock another process holds is kept and logged with its holder; the next run tries again.

**What is never touched:** anything of a registered project, install-wide records (those that name no project), and anything else in a project folder. When `projects.cfg` cannot be read or registers no project, nothing is removed.

The step logs one line per item removed or kept, with the reason a kept item stayed, and the run's summary block includes an `unregistered_projects:` line. `scripts/cleanup/cleanup.sh --dry-run` lists what it would remove.

## The unit-test scratch root

`run-unit-tests.sh` keeps the unit suite out of the temp-root folders wakes and the dashboard use. Every run that starts pytest first makes its own scratch root, `<temp root>/test-runs/pgai-test-run.XXXXXX`, making `test-runs/` when it is missing (inside `PGAI_TEST_TEMP_PARENT` instead when that names an existing folder outside the live temp root or inside `test-runs/`, so a run started from inside another run's tests nests in it). Each pytest launch gets `PGAI_AGENT_KANBAN_TEMP_DIR`, `TMPDIR` and `PGAI_TEST_TEMP_PARENT` naming it.

- **What lands there.** The pytest basetemp, every `tmp_path` and `mktemp` file, the fake crontab, and the temp root of any fixture kanban root that would otherwise resolve to the live one (no `[paths]`, or `tmp_root = /tmp`): both resolvers, `pgai_temp_dir` and `resolve_temp_root`, rebase it under `PGAI_TEST_TEMP_PARENT`.
- **What stays at the live temp root.** The runner's own outputs: the `*.exit` files, `lint/*.json`, the findings file, the green ledger, durations and coverage.
- **Green removes, red keeps.** After a run that exits 0 the scratch root is removed. After any other exit it is kept for inspection, and one `[gated-runner] scratch root kept for inspection` line names it and the `rm -rf` that removes it. The scheduled temp purge removes a kept scratch root once it is older than one day and no process works inside it ("What goes and what stays", above). `scripts/cleanup/test-cleanup.sh` also looks in the system temp folder, for scratch roots earlier versions left there.
- **No scratch root, no run.** When it cannot be made, the run stops before pytest with exit 2.
- **Leftover tmux servers are ended.** On every exit, targeted and `--pre-merge` runs included, the unit and integration runners end each leftover `pgai-test-*` tmux server, at any age, in the directories the temp purge searches ("What one sweep does", above): one whose `<pid>` is no live process is ended and its socket removed. They then remove the stale `pgai-*` sockets in your tmux directory that have no live server and are at least a minute old, and print one `[gated-runner] tmux_socket_sweep:` line with both counts. `scripts/cleanup/test-cleanup.sh` does the same for leftover servers, at any age and also while a wake lock is held: its dry run prints one `Would end leftover tmux server` line for each, and `--delete` ends each and prints `Ended leftover tmux server`. A server whose `<pid>` is a live process, or on a socket under any other name, is never ended. Neither changes its exit code.

The integration runner does not make a scratch root. The replay line each run prints is in [test-authoring-guidelines.md](test-authoring-guidelines.md), "The two gated test scripts".

### The live temp check

Around the suite the unit runner lists the live temp root's top level and its `projects/` folder, before pytest starts and after it ends, whatever its exit code. A new entry that no wake, dashboard, cron or agent in a concurrent wake makes is a test writing the live root by literal path, and is reported by full path on a `[pgai-live-temp]` line. Accepted, never reported: at the top level a name on the name list, a provider session folder, or an agent's scratch folder — `sandbox-XXXXXX`, or a role word (`tester`, `coder`, `writer`, `overwatch`, `pm`, `po`, `cm`) with an optional task sequence number, required for the two-letter roles, then `-` and more, such as `tester055-bugs-wxLv`, or — while `projects.cfg` registers a project — a registered project's runner scratch root `pgai_<name>_tmp`, such as `pgai_myapp_tmp` (never `pgai_kanban_tmp`); under `projects/` a project registered in `projects.cfg`.

`kanban.cfg [testing] live_temp_check` decides what follows:

| Value | Effect |
|---|---|
| `warn` (default) | One quality finding per entry, recorded like the other post-suite checks; the run's exit code stays pytest's. |
| `fail` | The same findings, and the run exits 1. |
| `off` | No listing is taken. |

Any other value prints one warning line and acts as `warn`. A `--pre-merge` run takes no listing. To fix a finding, make the test use `tmp_path` or its own `PGAI_AGENT_KANBAN_TEMP_DIR`, then remove the entry.

## Troubleshooting

**The script says "PGAI_AGENT_KANBAN_ROOT_PATH is not set."**
Export the variable to point at your kanban install root before running. Under cron, set it on the same line as the command (see the cron example above).

**The script says "projects directory not found."**
Your `$PGAI_AGENT_KANBAN_ROOT_PATH` is set but the path does not contain a `projects/` directory. Verify the variable points at a real kanban install.

**Dry-run shows zero candidates but I know there are old files.**
Two common causes: (1) the files are inside the retention window — check the threshold value in the banner; (2) the files are protected by active-RC defense or BLOCKED preservation — run with `--verbose` to see `[SKIP]` lines that explain why.

**`--apply` ran but the summary shows zero items.**
Nothing was eligible. This is success, not failure. The run log under `$KANBAN_ROOT/logs/purge-*.log` confirms.

**I ran `--apply` and want something back.**
If you ran with `--archive`, extract from `$KANBAN_ROOT/archive/purge-TIMESTAMP.tar.gz`. If you did not, the file is gone. Going forward, always pair `--apply` with `--archive` when you are uncertain.

**A task folder I expected to be purged is still there.**
Check three things: (1) is the task's `status.md` actually in a terminal state (`DONE` or `WONT-DO`)? (2) is the newest change in the folder — the folder itself or any file in it — actually past the threshold? (3) is the project's active RC still open and does its bundle reference the task? Any one of these will protect the folder.
