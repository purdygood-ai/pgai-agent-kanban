---
name: pgai-agent-kanban
description: "Operate a pgai-agent-kanban install: see why a lane is or is not moving, halt and resume, file bugs and requirements, answer operator-inbox questions, unblock or retire tasks, inspect releases and costs, check or switch the provider, run it in a container, upgrade it. Use whenever the operator asks about the kanban, its dashboard, its agents (PM, CODER, WRITER, TESTER, CM, OVERWATCH), a project it manages, a release candidate, a bug or requirement file, HALT, or a purple/red item on the board."
---

# Operating pgai-agent-kanban

The kanban is a software shop in a box: cron wakes five role agents every one to five minutes (the wake tier), they pull tasks from per-project queues, and a release candidate (RC) ships when its tasks are done. The operator steers it with files and scripts, never by editing agent output. Your job when the operator asks for something is to pick the right verb, run it, and report what changed.

## Before anything

Find the install root (the directory holding `kanban.cfg`, `scripts/`, `projects/`; often `~/pgai_agent_kanban`) and work from it. The commands below are relative to it, and each script finds its own environment:

```bash
cd ~/pgai_agent_kanban      # the install root
```

A script takes the root from `--kanban-root DIR`, then `PGAI_AGENT_KANBAN_ROOT_PATH`, then `KANBAN_ROOT`, then its own install's `shell-env` (`install.sh` writes one on a fresh root); on `PGAI_AGENT_KANBAN_ROOT_PATH not set`, check that file first. Operator commands need Python 3.12+ first on `PATH`; an older one is refused (`python_version_guard.too_old`). `~/.config/pgai-kanban.cfg`, when present, wins over `kanban.cfg`; the full order is in `docs/OPERATIONS.md`, "Settings files and the order they win". Run scripts as `bash "$KANBAN_ROOT/scripts/<name>.sh" ...`; every one prints its flags with `--help`.

Two trees exist and must not be confused:

- **Live install** (the install root): what cron runs. `projects/<name>/` holds that project's queues, tasks, bugs, requirements, inbox and release state. `install.sh` and `upgrade.sh` overwrite the code here wholesale, so never hand-edit code under it.
- **Dev tree**: the kanban's own git checkout, registered like any other project. Never edit it by hand either; code changes, including fixes to the kanban itself, go through intake and are built by the agents.

**Security** (`README.md`, "Security"): agents run unattended with the provider's permission checks and sandbox off, by design; never "fix" that by restricting permissions. The operator limits risk with a sandbox, a development box, container or VPS (never a production server) and narrow keys; a release-workflow requirement whose `## Human Approval Required` section reads `required` gets a HUMAN-APPROVE task before its release: approve with `close.sh --project <name> --key HUMAN-APPROVE-vX.Y.Z-NNN`, reject with `wontdo.sh` on the same key and `--note '<reason>'`. The release waits while it is undecided and does not proceed once rejected; `why` prints the command for either case. Never approve one yourself: it is the operator's decision. The REST API (`scripts/api-server.sh start`) is not started by the installer and has no authentication; `[api] host`, `localhost_only` (default `true`) and `allowed_origins` in `kanban.cfg` decide who reaches it.

## First question: what is going on?

```bash
bash scripts/why.sh --project <name>              # one verdict line + cause + remedy
bash scripts/why.sh --details --project <name>    # locks, queue tails, posture, RC, refusals
bash scripts/kanban-status.sh --project <name>    # one-shot status, no tmux
bash scripts/release-state.sh --project <name>    # active RC, last released
bash scripts/inbox.sh --project <name> list       # open operator questions
bash scripts/provider-status.sh                   # each provider: tool, login, model, sessions; exit 3 when the active one is not ready
```

`why` exit codes: 0 running, 2 idle, 3 stalled (WORKING 60 min or more), 4 blocked, 5 halted, 6 stuck lock, 1 could not answer; with no project, every project and the worst code. HALTED covers the project HALT, the fleet HALT, the operator stop file (`<root>/STOP` by default) and a provider usage-limit pause, which ends by itself at the time named. Read the remedy before doing anything else; it names the exact command. `verdict-report.sh` is the `key=value` form. `why --details` ends with one line per provider.

The dashboard is tmux: `scripts/dashboard/create.sh` builds it, `attach.sh` reattaches, `kill.sh` tears it down. Windows 0-13 are fixed (`docs/dashboard.md` names each), then one drill window per project. A graph reads `available`, `partial`, `unavailable (<reason>)` or `not built`. Board colours: white open, amber running, green settled, red blocked or HALT, magenta (purple) `needs-operator` (an inbox question waits); ` ↻` after an ID marks a carried item, its bundle shipped without fixing it.

## The everyday situations

**A purple item or "needs-operator".** A bug or task is waiting on an answer in that project's inbox and is excluded from bundling until answered.
```bash
bash scripts/inbox.sh --project <name> list
bash scripts/inbox.sh --project <name> answer --id INBOX-NNNN --answer "<decision>"
bash scripts/inbox.sh --project <name> close  --id INBOX-NNNN
```
Answering flips the item back to open. Pick the engineering answer (additive over breaking, documented behaviour wins, no shipped field changes meaning) and tell the operator what was asked and what you answered; hold only real design or spending decisions for them.

**The operator wants work done: a feature, a change, a fix.** Nothing happens unless a file is deposited. Write it from the project's template, then intake it; the PM plans it on the next wake.
```bash
ls projects/<name>/requirements/templates/ projects/<name>/bugs/templates/ projects/<name>/priority/templates/
bash scripts/intake.sh --project <name> --file /path/to/vX.Y.Z-slug.md      # requirement
bash scripts/intake.sh --project <name> --file /path/to/BUG-NNNN-<slug>.md   # bug (a taken number gets the next free one)
bash scripts/intake.sh --project <name> --file /path/to/PRIORITY-NNNN-<slug>.md
```
Routing is by filename prefix. A requirement's version is the one in its file name (`vX.Y.Z-<slug>.md`): a `## Target Version` that names another version is refused, and only `auto` or `next-patch` there asks for the next patch. The version must be above the project's last released version and within its ceiling (`max_major`, `max_minor`, `max_patch` in `projects/<name>/project.cfg`; change with `scripts/set-version-ceiling.sh --project <name> --minor N`). A bug reporting the same defect as a live bug, or a copy of a closed bug's file, is refused (exit 5) naming that ID. Write the behaviour and the fix in the file; never a history, never other projects' names.

**The operator wants a new project.** First ask the user for each field of the project README, in the order of the field table in `docs/OPERATIONS.md`, "The project README": dev tree; branch prefix; remote and whether to push; workflow; orientation; targeted run (CODER/WRITER); certification (TESTER), one command, or one per integration level when the levels run different tests; long runs (keep the template's wording, ask nothing); never; coding standard; pre-merge checks and whether each blocks; contracts; release notes. Ask too for the repository URL (`--git-repo`). Never invent a value the user did not give: ask. Then create the project from the answers and halt it:
```bash
bash scripts/create-project.sh --project <name> --dev-tree <path> [--git-repo <url>] [--git-remote <name>] [--workflow-type <type>]
bash scripts/add-project.sh --project <name>       # instead: register a project directory that already exists
bash scripts/halt.sh --project <name>
bash scripts/set-integration-tests.sh --project <name> --level off|standard|full
```
Write `projects/<name>/README.md` from the answers with no placeholder left. While `verify_project` in `project.cfg` `[project]` is `true` (a new project starts `true`), OVERWATCH checks the README on each sweep: a placeholder left opens one operator-inbox entry and blocks nothing; a pass closes it and sets the flag `false`, and the check stops. Set by hand in `projects/<name>/project.cfg` what no flag set: `branch_prefix` and `push_to_remote` in `[project]` (they default to `ai_` and `true`), `targeted_test_command` and `pre_merge_command` in `[testing]`, and after `add-project.sh` the `[project]` values too. Unhalt last. `create-project.sh` also prints its own `Next steps`: tell the user which of them remain. `remove-project.sh --project <name>` takes a project off the board and out of the wakes and deletes nothing; with `--force` it also deletes `projects/<name>/`, so use `--force` only on the operator's word.

**A task is BLOCKED.** Read its blockers, supply what it asked for, requeue it. Never edit its status file by hand.
```bash
bash scripts/show.sh --project <name> --key <TASK-ID>
bash scripts/task-status.sh --project <name> --key <TASK-ID> --state BACKLOG --needs-human no
bash scripts/wontdo.sh --project <name> --key <TASK-ID>          # retire it instead
bash scripts/reset.sh  --project <name> --key <TASK-ID>          # fresh start; refuses a WORKING task
```
`reset` keeps a feature branch that holds unmerged commits and the task resumes from it on its next dispatch; `--discard-branch` deletes it instead and prints the discarded commit count and tip. A fully merged branch is always deleted. With a `BUG-NNNN` or `PRIORITY-NNNN` key, or a requirement's version, `reset` puts that intake item back to open for the PM to plan again.
OVERWATCH retries transient provider errors on its own ladder; a block that keeps coming back is a bug to file, not a status to flip repeatedly.

**Stop or resume a project.**
```bash
bash scripts/halt.sh --project <name>              # stop this project's wakes now
bash scripts/unhalt.sh --project <name>
bash scripts/halt-global.sh                        # stop every project; unhalt-global.sh resumes
bash scripts/halt-after.sh --project <name>        # finish the RC in flight, then halt
bash scripts/halt-after.sh --project <name> --until vX.Y.Z   # halt once vX.Y.Z has shipped
```
A halt is the only way to make the tree safe to touch. Halt before an upgrade, before a hand edit of anything under `projects/<name>/`, and before `reset`. OVERWATCH may clear a HALT the chain wrote, never yours; `halt.sh` over a chain HALT marks it yours and says so. A HALT-AFTER becomes a HALT at its own scope once its event drains and no RC is open.

**The lane says STUCK-LOCK or a lock looks wedged.**
```bash
bash scripts/release-locks.sh                    # every lock, provenance, verdict
bash scripts/release-locks.sh --release <lock>   # frees a dead holder only
```
Never delete lock files or `[A]` queue markers by hand. If the holder pid is alive, wait or halt.

**A release is weak, stopped, or the operator wants to see what shipped.**
```bash
bash scripts/release-state.sh --project <name>
bash scripts/verify-rc-state.sh <name>                        # positional project
bash scripts/cm/release.sh --project <name> --decide-only     # which ship-policy trigger would fire
bash scripts/cm/cancel-rc.sh --project <name> --key vX.Y.Z --yes   # drop the RC branch (remote too unless push_to_remote = false)
bash scripts/unwind-rc.sh --project <name> --key vX.Y.Z --confirm  # also tasks, queues, intake
```
Releases ship by default with a status (FUNCTIONAL, KNOWN-BUGS, NON-FUNCTIONAL) in `release-notes/vX.Y.Z.md` in the project's repo; a weak release is normal and gets fixed by the next bundle. With `push_to_remote = true` (the default) the release pushes `<branch_prefix>main` and its tag (`main` itself under an empty prefix); `false` keeps it local. Hooks (`cm-release-pre-squash.sh`, `cm-release-pre-tag.sh`, `cm-release-post-tag.sh`, `deep-verify.sh`) are found in this order: a path in `project.cfg` `[hooks]`, then `projects/<name>/hooks/`, then `.pgai/hooks/` in the project's repo, which runs only with `[hooks] allow_in_repo_hooks = true`. The repo's `.pgai/` is for what every install of the project shares (hooks written once and kept with the code); settings, queues, state and logs of this install stay under `projects/<name>/` (`docs/OPERATIONS.md`, "What lives where"). A hook hidden by a higher place is printed as `also found, not used`.

**Bugs are piling up or not being picked up.** Deferral is a posture: while `[release] deferred_bugs = true`, bugs at or below `deferred_bug_level` wait until a higher bug, a bound, a ride-along or the hygiene sweep bundles them. Lower the level, or set `deferred_bugs = false`, to release them. `scripts/defer.sh --until vX.Y.Z` / `undefer.sh` arm and clear a low-bug campaign; `why --details` shows the posture.

**No agent starts, or the operator wants another provider.** One provider is active for every project (`kanban.cfg` `[providers] active`); the next wake firing uses it.
```bash
bash scripts/provider-status.sh                         # installed? logged in? which model and effort? what is running?
bash scripts/switch-provider.sh --provider claude|codex
bash scripts/install-agents.sh [--provider claude|codex] [--force]   # redeploy the installed version's agent files; --list shows new/same/changed
bash scripts/install-skills.sh [--provider claude|codex] [--force]   # the same for the skills
```
Logging in is the operator's (`claude` or `codex login` in their own shell). Never write a provider's credential file, and never copy one provider's key into another's. Settings a provider has no equivalent for are reported, not silently dropped: `docs/OPERATIONS.md`, "Every setting, on every provider".

**The kanban runs in a container.** The schedule is the host's cron or the container's own scheduler, never both: `container-up.sh` refuses while the host crontab carries wake lines of its own kanban root.
```bash
bash scripts/container-up.sh --flavor <flavor> --build   # build the image when it is missing, start it detached with its scheduler, wait for the first heartbeat
bash scripts/container-build.sh --all --latest <flavor>   # rebuild every declared flavor after an upgrade, keeping the default tag on the flavor the container runs; --list shows flavors and what is built
bash scripts/container-status.sh    # state, image, heartbeat age, agent sessions; exit 3 when it is not running
bash scripts/container-shell.sh     # a shell in the running container; a temporary one when none runs (--new forces that)
bash scripts/container-down.sh      # soft stop: waits for running agents, then removes it (--now skips the wait)
```
Without `--flavor`, `container-up.sh` starts the image `kanban.cfg` `[docker]` names; without `--build` a missing image is refused with the same command plus `--build`, and `--rebuild` builds even when it exists. `container-build.sh` (and so `--build`) builds from the checkout `PGAI_DEV_TREE_PATH` or `kanban.cfg [paths] dev_tree_path` names, and is refused when neither is set; `--latest <flavor>` moves the default tag. Only kanban images (`pgai-kanban:<flavor>`) are started: a base image given as `--image-tag` is refused. `[docker]` also names the engine (`docker_exe`), the container (`container_name`) and the shell prompt (`shell_prompt`). A soft stop never writes or removes a HALT. A host or VPS install is the usual setup; the container is an option, and image builds are heavy work on the host: build, or run a deep-verify that builds images, only when the operator asks.

**The operator wants a project checked in depth (deep-verify).** Deep-verify runs the project's own `deep-verify.sh` hook against the current commit: slow checks written as code, such as installing from nothing in several setups. It calls no model and stops nothing; each failed check becomes one bug in the project's queue (cited, not filed twice, while that bug is open), and the lane fixes it like any other.
```bash
bash scripts/deep-verify.sh --project <name> --dry-run          # which hook would run; "none configured" when there is none
bash scripts/deep-verify.sh --project <name>                    # run it; verdict passed, failed, partial or timed-out
bash scripts/deep-verify.sh --project <name> -- <hook options>  # words after -- go to the hook unchanged
bash scripts/deep-verify-status.sh --project <name>             # every recorded run and its verdict
```
`partial` means the hook said it left checks out; only `passed` counts as a fresh run before a public release. A hook prints `DEEP-VERIFY-FAIL <check> :: <reason> :: <log>` per failed check and `DEEP-VERIFY-PARTIAL <reason>` for what it skipped; `projects/<name>/hooks/deep-verify.sh.example` is a starting point and `docs/OPERATIONS.md`, "Project deep-verify hooks", the guide. For the kanban's own source the hook options are `--cell <name>` (one setup of its matrix) and `--image all` (also build and test the container images: operator-only, heavy).

**The operator asks where something is in a project's code.** Each project has a code graph of its dev tree.
```bash
bash scripts/code-graph.sh status --project <name>           # available, partial, unavailable (<reason>) or not built
bash scripts/code-graph.sh where <symbol> --project <name>   # also: callers, callees, tests-for, docs-for, search "<words>"
bash scripts/code-graph.sh health --project <name>           # probe and repair; rebuild starts again from nothing
```

**Cost and pace.**
```bash
bash scripts/metrics-report.sh --rc vX.Y.Z --project <name>   # one RC (JSON)
bash scripts/metrics-report.sh --reliability                  # hands-off and clean streaks
bash scripts/cost-report.sh --project <name> [--rc vX.Y.Z | --week | --last N]
```
Missing roll-ups are rebuilt first; `cost-report` (default: month to date) also stale ones.
The integration test level trades test time for coverage: `off` runs unit tests only (speed over a few RCs), `standard`, the default, leaves out the slow tier on every RC, and `full` runs everything and is the level before a public release. `set-integration-tests.sh` sets it (`--show` prints it); it is reported, never a gate.

**Upgrade the live install.** Only when no wake chain is running: halt every project, confirm no `locks/repo-wake-*.lock` exists, then from the install:
```bash
bash scripts/upgrade.sh <tag> --force [--wake-tier <tier>] [--add-claude-agents --add-codex-agents] [--add-claude-skills --add-codex-skills]
```
Without the agent or skill flags `~/.claude` and `~/.codex` are not written; differing ones are warned with the refresh command. Without `--wake-tier` the crontab is left alone while the python3 the kanban cron jobs run — the first on their crontab `PATH` line with the root's `shell-env` sourced over it — is 3.12+. When it is older, a managed-block `PATH` line gets the folder of the upgrade's own 3.12+ python3 put first; when that cannot fix it, the upgrade exits 1 (`upgrade.cron-python-too-old`) printing the fix — a `shell-env` edit when `shell-env` puts the old python3 first — the rest in place. With `--wake-tier` only the kanban's lines are rewritten. `pseudocron.cfg` is always kept (`scripts/install-pseudocron.sh --wake-tier <tier> --yes` changes it). `install.sh --force` over a live root keeps both unless given `--wake-tier`. A failed migration exits non-zero with `VERSION` unchanged: fix the cause, re-run the same command. The installed version again is refused, since an upgrade only moves forward: `install-agents.sh` and `install-skills.sh` redeploy agent files and skills without one. Unhalt last.

## Rules that are not negotiable

- Never edit code in the live install or the dev tree by hand. Intake a bug or requirement.
- Never hand-edit a task's `status.md`, a queue file, a lock or a `[A]` marker. Use `task-status`, `reset`, `wontdo`, `close`, `release-locks`.
- Halt before touching anything under `projects/<name>/` by hand and before an upgrade.
- Never push, pull or fetch in a project's repository on the kanban's behalf; the kanban's own scripts own the remote.
- Prompts and governance (`roles/*.md`, `SOP-core.md`, `DIRECTIVES.md`, `OVERVIEW.md`) are operator patches made during a planned stop, never tickets.
- Read `--help` before a destructive verb (`delete`, `remove-project --force`, `cancel-rc`, `unwind-rc`). `cancel-rc`, `unwind-rc`, `upgrade` and the cron installers prompt without `--yes`, `--confirm`, `--force`, `--yes`.
- Report outcomes as the scripts print them. If a verdict or exit code is not what the operator expected, say so with the output.

## Where the detail is

- `docs/operator-commands.md`: every verb, flag and refusal.
- `docs/OPERATIONS.md`: HALT scopes, the inbox, deferral, ship posture, deep-verify, cleanup, settings files, metrics.
- `docs/dashboard.md`: windows, panes, keys.
- `docs/docker.md`: flavors, the container commands, what the container isolates.
- `projects/<name>/README.md`: that project's runners, lints and conventions.
- `SOP-core.md`, `OVERVIEW.md`: how the agents think, if the operator asks why an agent did something.
