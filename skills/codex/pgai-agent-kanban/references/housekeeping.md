# Housekeeping: locks, disk, logs, backup, settings, reports

Read this when: a lane says `STUCK-LOCK` or a lock looks wedged; a HALT is in force that the operator did not set; disk is filling or the operator asks for a cleanup; an item is to be deleted or brought back; you need a log; the install is to be backed up; a setting does not seem to take effect, or you need to know which file a value or a credential goes in; the operator asks where something is in a project's code, wants a requirement drafted from a short brief, or wants a report.

`<root>` is the install root, `<name>` a project.

## Locks

A wake holds a lock while it works, and one wake may work up to `[wake] max_tasks_per_wake` tasks in a row (5 as shipped). A lock is a problem only when work is queued and its holder is gone or has stopped refreshing it.

```bash
bash scripts/release-locks.sh                     # every lock of every project: holder, age, verdict (it takes no --project)
bash scripts/release-locks.sh --release <lock>    # <lock> is the name the listing prints, without ".lock"
```

| Verdict | Means | Do |
|---|---|---|
| `held` | A live process on this host holds it: a wake is working. One wake may hold its lock for hours (`[wake] max_runtime_seconds`, 4 hours as shipped). | Nothing. Wait, or halt and wait. |
| `held-elsewhere` | Held by a process this host cannot see, such as one inside the kanban container. | Nothing from the host. If it must be released, do it inside the container (`container-shell.sh`). |
| `stale` | The holder is gone. | `--release <lock>`. |
| `unparseable` | The file has no readable holder record. That is not proof the holder is gone. | Release it only when `why.sh` prints the command for a `STUCK-LOCK`. |

- Releasing a dead holder's lock leaves an empty lock file behind. That is a released lock, taken again by the next wake. Do not delete it.
- A lock with a live holder is refused (exit 4). `--force` sends that process a termination signal, which stops a running wake mid-task: only on the operator's word, and usually a halt and a wait is the better answer. Exit 5 means it is still held after the force.
- When `why.sh` prints a `release-locks.sh` command for a `STUCK-LOCK`, run it as printed if it has no `--force`. If it has `--force`, a process still holds the lock but has not refreshed it for hours, and the command stops that process: show the operator the line and ask first. If the line says the holder is not running here, run it where the kanban runs, in the shell `container-shell.sh` opens. If the same lock wedges again, that is a defect to report with the lock's listing.

## Disk

Most cleanup already runs on the schedule: logs and the kanban's temp space are pruned daily and weekly, and after each release finished tasks, bugs, priority items and shipped requirements are moved to `<root>/archive/<name>/`, from where they can be restored. So start by looking, not deleting.

```bash
bash scripts/cleanup/purge-old-files.sh --project <name>                    # preview only: lists [WOULD PURGE] lines
bash scripts/cleanup/purge-old-files.sh --project <name> --days N           # another age; also --tasks-days, --logs-days, --bundles-days, --bugs-days, --priorities-days
bash scripts/cleanup/purge-old-files.sh --project <name> --archive --apply  # tar what goes to <root>/archive/purge-<timestamp>.tar.gz, then delete
bash scripts/cleanup/cleanup.sh --project <name> --dry-run                  # what the scheduled cleanup would do now
bash scripts/archive.sh --project <name> --dry-run                          # what the archive run would move
```

- **What takes the space.** Usually not the project folders: look at the upgrade backups in the operator's home folder (`~/pgai-kanban-backup-*.tar.gz`), `<root>/archive/`, `<root>/retired/`, the container images, and the kanban's temp space. No kanban script removes these on demand: show the sizes and let the operator delete. What is safe to tell them: of the backups keep the newest (each holds credentials; `[install] upgrade_backups_keep`, 3 as shipped, is how many the next upgrade keeps); a `<root>/retired/<timestamp>/` folder can go once the present version has proved itself; in `<root>/archive/` only the `purge-<timestamp>.tar.gz` files, never `archive/<name>/`, which `show.sh` and a restore read; `pgai-kanban:<tag>` images no longer used are removed with the container engine's own command.
- `purge-old-files.sh` deletes nothing without `--apply`. Without options it takes what is older than 30 days (tasks, shipped bundles, closed bugs and priority items) and log archives older than 7. Show the preview to the operator, and prefer `--archive --apply` to `--apply` alone. When the disk is too full to write that tar, `--apply` alone deletes without a copy: only on the operator's word. It keeps `BLOCKED` tasks (unless `--include-blocked`) and the work of an open release candidate.
- A task's age counts from the newest change in its folder or in any file there, so a finished task somebody edited stays longer.
- Purging old task folders does not change a release's cost figures; the roll-ups keep them.
- `bash scripts/archive.sh --project <name> --restore <id>` brings an archived item back. A restored task comes back closed, marked `[x]` in its queue; to have it run again, `bash scripts/reset.sh --project <name> --key <task id>`. If its release has shipped meanwhile, the release branch is gone and the task only blocks: file the work again as a new item.
- `bash scripts/delete.sh --project <name> --key <key> --dry-run` shows what a delete of one task or intake item would do. Without `--force` it refuses anything not in a closed state. A deleted task's folder goes to the archive and can be restored as above; an intake file is removed for good. With `--force` an unfinished task is first retired as `WONT-DO` and then archived, and an open intake file is simply gone, so `--force` is the operator's word only. `close.sh` keeps the record and is nearly always the better choice.
- The kanban's temp space is `<tmp_root>/<tmp_subdir>` from `kanban.cfg` `[paths]` (`/tmp/pgai_kanban_tmp` as shipped). Agents' worktrees live there: do not delete in it by hand.
- `docs/disk-hygiene.md` on the root has every option and the retention advice.

## Logs

| Where | What |
|---|---|
| `<root>/logs/cron-<role>.log` | Every wake of that role (`pm`, `coder`, `writer`, `tester`, `cm`), all projects, each line tagged with the project. |
| `<root>/logs/cron-overwatch-sweep.log`, `cron-cleanup.log`, `cron-cleanup-logs.log` | The sweep and the cleanup jobs. |
| `<root>/logs/pseudocron.log` | The bundled scheduler, when it is the one in use. |
| `projects/<name>/tasks/<task id>/logs/` | The agent's own log for that task. |
| `projects/<name>/logs/` | Per-project logs, such as `cm-push-watchdog.log`. |
| `<root>/logs/upgrade-<timestamp>-overwritten.txt` | Files an upgrade replaced. |

`bash scripts/show.sh --project <name> --key <key>` prints a task or intake item (archived ones too), `--file status` or `--file readme` one file of a task, and `show-test-report.sh --project <name> --key vX.Y.Z` a release's TESTER report.

## Backup, restore, move

```bash
bash scripts/export-kanban-config.sh --file <path>.tar.gz     # the root's settings files; secrets left out
bash scripts/import-kanban-config.sh --file <archive>         # --force to overwrite existing files
bash scripts/export-project.sh --project <name> --out <file>  # one project's kanban-side folder and its archived items
```

Moving one project to another install is a recipe of its own: `references/new-project.md`, "Move a project to another install".

`--include-secrets` puts credentials in the export; pass it only when the operator asks, and say that the archive must then be moved securely. Every upgrade also writes a full backup of the root (`references/upgrade.md`).

## Settings and which one wins

| File | Holds |
|---|---|
| `<root>/kanban.cfg` | Kanban behavior for the whole install. `kanban.cfg_example` beside it is refreshed by every upgrade and documents each key. |
| `projects/<name>/project.cfg` | One project. A key here wins over the same `[section]` key in `kanban.cfg` for that project. |
| `<root>/projects.cfg` | The registered projects. |
| `<root>/shell-env` | The environment the wakes run in: the root, `PATH`, a virtualenv. |
| `<root>/claude-env` | Tuning the provider CLI itself reads. |
| `<root>/secrets` | Credentials only. Never open it. |

- An exported variable wins over the `kanban.cfg` key it corresponds to. If `~/.config/pgai-kanban.cfg` exists it is read too and wins over the files above, so look there when a setting seems ignored.
- Write a switch as `true` or `false`, in lower case. An empty value reads as the default. Nearly every switch refuses any other word, `True` included, with an error that names the key, the value and the file. The printed remedy usually writes one fixed value, so check that it is the one the operator wants. What happens until the word is corrected depends on the key:
  - In `kanban.cfg`, every wake of every project stops: `[wake] stop_on_blocked` and `fetch_every_pass`; `[release] deferred_bugs` and `defer_piggyback`; `[providers] llm_thinking_enabled`, `prompt_files` and `stack_in_system_prompt`; `[dashboard] redraw_on_change`. The refusal is in `logs/cron-<role>.log`, and its remedy sets the default. (`stop_on_blocked = true` ends a project's batch at a task that ends `BLOCKED`; `false`, the default, goes on with the next independent task.)
  - `push_to_remote` in `project.cfg`: the word counts as `false`, but the remedy writes `true`. Releases still open and ship, only locally (`references/releases.md`, "A release that did not reach the remote"). Correcting it to `false` changes nothing in effect, so it is safe with a release open. Setting it to `true` is not: see the four keys below.
  - `enabled` in `projects.cfg`: the project is off. The remedy writes `false`, which keeps it off; to run the project, write `true`. `why.sh` and the skip line in the wake log both quote the word they found.
  - `[hooks]` in `project.cfg`: the wakes go on. The error (`project_paths.hook_flag.not_a_boolean`) is in the release's output, and its remedy writes the value that the word counts as:
    - `allow_in_repo_hooks` counts as `false`: a hook kept in the project's repository does not run, and the release goes on without it unless that hook is required.
    - `cm_release_pre_squash_hook_required`, `cm_release_pre_tag_hook_required` and `cm_release_post_tag_hook_required` count as `true`, whatever the word: `no` makes the hook required too. If no hook is found, the release halts (`references/releases.md`, "A release stopped"). For a hook that should not be required, write `false` in place of the remedy.
  - The other switches that refuse stop only their own function or use their default, and the wakes go on. With `[api] localhost_only` refused, the API answers on this machine only.
  - `[debug] verbose_mode` and `[training] reasoning_trace` in `project.cfg`: the switch stays off and the wakes go on. The error (`project_paths.switch_flag.not_a_boolean`) is in the wake log once per batch, and its remedy writes `false`; to turn the switch on, write `true` in place of the remedy.
- A change counts from the next wake at the latest, and nothing needs restarting, except the dashboard for a color or layout change. Four `[project]` keys must not be changed while a release is open or a task runs: the main file, "Stop and resume", "Editing settings by hand".
- Put each value in the file that owns it; a credential outside `secrets` loses its protection. That includes a credential a project's own tests need: the operator puts it in `<root>/secrets`, and every agent of every project inherits what that file exports, so it should hold only narrow credentials.

**The stop file.** `<root>/STOP` is the default; `[wake] stop_file` in `kanban.cfg`, or an exported `STOP_FILE`, names another path, which is then the only one read. While the file exists, every running wake stops at its next task boundary and no new one dispatches. No script creates or removes it. The recipe is in the main file under "Stop and resume".

**A HALT somebody else set.** An empty HALT file was set by a person on purpose. The file does not say who or why, and OVERWATCH never removes it. Find out who:

```bash
ls -l projects/<name>/HALT                                    # owner and time; for all projects the file is <root>/HALT
grep 'projects/<name>/HALT\s' logs/sentinel-writes.log        # who halted and unhalted; the last line counts
grep 'op=halt_global' logs/sentinel-writes.log                # the same for <root>/HALT
```

A line with `op=halt` or `op=halt_global` whose time matches the file's names the user (`user=`) and the command (`parent=`). No such line: the file was made by hand. An account that several people share names nobody, so ask the operator who it could be. That person is asked first, and the operator does the asking. Run `unhalt.sh` (`unhalt-global.sh` for the root) only when the operator, told whose halt it is, says so.

## Documents

An install carries only part of the manual. The installed documents sometimes point at checkout-only ones; open those under `<checkout>/`.

| Where | Documents |
|---|---|
| On the root | `docs/operator-commands.md` (every command, option and refusal), `docs/OPERATIONS.md` (procedures), `docs/dashboard.md`, `docs/cm-release-reference.md`, `docs/overwatch.md`, `docs/disk-hygiene.md`, `docs/operator-api.md` |
| Only in the checkout | `HOW_TO.md`, the root `README.md`, `docs/docker.md`, `docs/pseudocron.md`, `docs/quarantine-recovery.md`, `docs/operator-troubleshooting.md`, `docs/private-models.md` |

## The code graph

Each project with a dev tree has an index of its code. It answers where things are without reading the tree.

```bash
bash scripts/code-graph.sh --project <name> status              # available, partial, unavailable (<reason>) or not built
bash scripts/code-graph.sh --project <name> where <symbol>      # also: callers, callees, tests-for, docs-for
bash scripts/code-graph.sh --project <name> search "<words>"
bash scripts/code-graph.sh --project <name> health              # check and repair
```

Exit 3 means the graph is unavailable. Exit 4, `not indexed`, means the graph never read that symbol's definition; it is not proof that the symbol does not exist. `callers` and `tests-for` then still list the call sites the graph knows. Otherwise fall back to searching the dev tree (reading it is fine, changing it is not).

## Drafting a requirement from a short brief

```bash
bash scripts/po-agent.sh <brief.md> --output <folder>
```

The brief needs a `## Target Version` section with the version on a line of its own, as `vX.Y.Z`; without it the script exits 1 and calls no model.

This runs the PO agent once on the active provider, which spends tokens, and writes a full requirements document into `<folder>`; the last line printed is `DRAFT: <path>`. Nothing is written under `projects/`. Read the draft with the operator, correct its file name and version, then deposit it with `intake.sh`. Without `--output`, `po-agent.sh <brief.md> --project <name>` writes the requirement and queues it for planning in one step; use that form only when the operator asks for it.

## Reports

```bash
bash scripts/project-summary.sh --project <name> --days N     # what happened lately; --project all, --brief, --format text|md|json
bash scripts/agent-timing.sh --days N                         # average wake time per role and project
bash scripts/metrics-report.sh --reliability                  # runs of releases without operator help
bash scripts/metrics-report.sh --inbox                        # inbox figures
bash scripts/list-stale-requirements.sh --project <name>      # requirement files at or below the last release that never shipped
bash scripts/overwatch-revert.sh --project <name> --list      # what OVERWATCH changed; --show <timestamp> for one
```

`project-summary.sh --llm` replaces each item's one-line summary with one written by the active provider: one model call per item, so it costs tokens; use it only when asked. An item whose call fails keeps its plain line, with one `WARNING`.

`overwatch-revert.sh --project <name> <timestamp> --dry-run` previews undoing one OVERWATCH action; undo it only on the operator's word. For anything else, `docs/operator-commands.md` on the root lists every command with its options and refusals.
