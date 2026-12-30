---
name: pgai-agent-kanban
description: "Operate a pgai-agent-kanban install: install or upgrade it, add a project, file bugs and requirements, see why a lane is not moving, answer the operator inbox, unblock or retire tasks, halt and resume, restart a stopped release, change provider, model or effort, check costs, clean up, run it in a container. Use when the operator asks about the kanban, its dashboard or agents, a project it manages, a release candidate, a bug or requirement file, a HALT, or a purple or red item on the board."
---

# Operating pgai-agent-kanban

You are helping the person who runs a pgai-agent-kanban install (the operator). Read "The model", "Words", "Where things are" and "What not to do" once, then go to the recipe for the job. Long, rare jobs are in reference files; the last section says when to read each.

## The model

The kanban is a directory of files and scripts, not a server. A scheduler (cron, or the kanban's bundled scheduler) fires a wake script every one to five minutes for each of five role agents: PM plans, CODER and WRITER build, TESTER verifies, CM opens and ships releases. A wake that finds a task starts one provider CLI session (`claude` or `codex`), which works that one task in the project's git repository, writes the result to files and exits. A sixth role, OVERWATCH, is a scheduled sweep that watches the others: it requeues blocks it judges recoverable and writes inbox entries. A seventh, PO, never runs on the schedule: the operator starts it by hand to turn a short brief into a requirements document.

Work enters only as a file the operator deposits: a bug, a priority item or a requirements document. PM turns the file into tasks under one release candidate, the role agents work the tasks, TESTER verifies, and CM merges the release candidate into the project's main branch, tags it and records release notes. Then the next file is planned. A project has at most one release candidate open.

The operator steers with scripts and with the files they deposit. Everything the agents write (tasks, status files, queues, branches) is theirs. When an agent needs a decision it writes a question to the project's inbox, and the item it concerns waits.

## Words

- **Install root** (`<root>`): the directory the scheduler runs. Holds `kanban.cfg`, `VERSION`, `scripts/` and `projects/`.
- **Kanban checkout** (`<checkout>`): the git clone of the kanban's source that `install.sh` was run from. Needed only to install, upgrade and build container images.
- **Project** (`<name>`): one piece of software the kanban builds. Its kanban-side files are in `<root>/projects/<name>/`.
- **Project dev tree**: the git clone of the project's own repository that the agents work in. It must be a clone nobody else works in, because the agents switch its branches and make worktrees from it.
- **Lane**: one project's flow of work. "The lane is not moving" means no task of that project is advancing.
- **Wake**: one scheduled firing of one role. The **wake tier** is the schedule: `small` every 5 minutes, `medium` every 2, `large` every minute.
- **Task**: one unit of agent work, a folder `projects/<name>/tasks/<task id>/`. States: `BACKLOG`, `WAITING` (on a prerequisite), `WORKING`, `BLOCKED`, `DONE`, `WONT-DO`. Queue files show the same as markers: `[ ]`, `[W]`, `[A]`, `[B]`, `[x]`.
- **Intake**: depositing a bug, priority or requirement file. Intake items have a status: `open`, `running`, `needs-operator`, `done`, `wont-do`, `duplicate`.
- **Release candidate (RC)**: the release being built, on its own branch. The **Active RC** is the one open now.
- **Bundle**: a requirements document the kanban writes itself to carry several bugs or priority items into one release.
- **Inbox**: per project, the questions and notices waiting for the operator.
- **HALT**: a file that stops dispatch, for one project (`projects/<name>/HALT`) or for all (`<root>/HALT`). It is not a kill: the task running now finishes.
- **Verdict**: the one word `why.sh` gives a project: `RUNNING`, `BLOCKED`, `HALTED`, `STUCK-LOCK` or `IDLE`.
- **Lock**: a record under `<root>/locks/` that a wake holds while it works, so two wakes never work one project at once.
- **Provider**: the model CLI the agents run through. One is active for the whole install.
- **Posture**: a standing setting for a class of decisions. *Ship posture* decides whether a weak release ships; *deferral posture* decides whether low bugs wait.
- **Gate**: a `HUMAN-APPROVE` task that makes a release wait for a person's yes or no.
- **Carried**: a bug whose release shipped without fixing it; it comes back as an inbox question.
- **Board colors**: white is waiting, amber is being worked, red is blocked, purple is waiting on an operator answer (status `needs-operator`; the documents call that color magenta), green is closed. ` ↻` after an ID marks a carried item.
- **Stop file**: `<root>/STOP` unless a setting moves it. While it exists no wake starts a task, on any project. The kanban never creates or removes it: a person, or the operator's own tooling, did.

## Where things are

```
<root>/
  kanban.cfg, projects.cfg        settings for the install; the registered projects ([project:<name>] sections)
  VERSION                         the installed version
  scripts/                        every command in this skill
  docs/                           the documents the role files cite (see below)
  roles/ SOP-core.md DIRECTIVES.md OVERVIEW.md   what the agents read; an upgrade replaces them
  shell-env, claude-env, secrets  environment, provider CLI tuning, credentials (never open secrets)
  logs/cron-<role>.log            one wake log per role
  locks/                          wake locks
  skills/<provider>/pgai-agent-kanban/   this skill as shipped, reference files included
  projects/<name>/
    README.md                     this project's rules for the agents; upgrades never touch it
    project.cfg                   this project's settings
    requirements/ bugs/ priority/ intake folders; each has templates/
    tasks/<task id>/              README.md (the work), status.md (state), logs/, artifacts/
    tasks/queues/                 the queue files
    release-state.md              Active RC, last release, release events
    rejected/                     intake files whose name was not accepted, each with a .reason file
```

**Finding the root.** Ask, or look: the default is `~/pgai_agent_kanban`; `crontab -l` shows a `PGAI_AGENT_KANBAN_ROOT_PATH=` line for a cron-driven install; any directory holding `kanban.cfg`, `VERSION`, `scripts/` and `projects/` is one. A host can hold two installs, so confirm which one is meant.

**Finding project names.** `bash scripts/why.sh` with no project prints one line per registered project, and exits with the highest code it saw. If the `PGAI_PROJECT_NAME` variable is exported it reports that project only; the `[project:<name>]` sections of `projects.cfg` are then the list.

**Finding a task ID.** `why.sh` names the working or blocked task. `bash scripts/why.sh --project <name> --details` shows the last five entries of each queue, and `ls projects/<name>/tasks/` lists every task folder. A task ID is the whole folder name (`<ROLE>-<date>-<number>-<slug>`).

**Finding the checkout.** `kanban.cfg` `[paths] dev_tree_path` names it when set (it is empty by default), else the `PGAI_DEV_TREE_PATH` variable, else ask. Do not confuse it with `[project] dev_tree_path` in a `project.cfg`, which is that project's dev tree.

**Documents.** `docs/operator-commands.md` (every command, option and refusal; look there for anything not covered here) and `docs/OPERATIONS.md` are on the root; `HOW_TO.md` and `docs/docker.md` only in the checkout. The full list: `references/housekeeping.md`, "Documents".

## Running commands

Run from the root: `cd <root>`, then `bash scripts/<name>.sh ...`. Each script finds its own root (from `--kanban-root DIR`, then the `PGAI_AGENT_KANBAN_ROOT_PATH` or `KANBAN_ROOT` variable, then the `shell-env` of the install it sits in), so nothing needs to be exported.

- Every script prints its options with `--help` and changes nothing when asked.
- A refusal prints an error key, a message and a remedy. Read the remedy before anything else: it is the exact command for this install. Quote it to the operator when the step is theirs.
- Write each option with its value, project names in full. An option typed without its value is refused, but an empty one (`--project ""`) can fall back to the project in `PGAI_PROJECT_NAME`, or to every project.
- **If a printed remedy carries `--force`, show it to the operator and ask before you run it.** Force means the script found something in the way: a live process, an edited file, unfinished work.
- `PGAI_AGENT_KANBAN_ROOT_PATH not set` means `<root>/shell-env` is missing or broken. `python_version_guard.too_old` means the first `python3` on `PATH` is older than 3.12.
- A non-zero exit is often an answer, not a failure (`why.sh` exits 2 for an idle lane). Check the code against the recipe.
- Settings are INI files. A key in `projects/<name>/project.cfg` wins over the same key in `kanban.cfg`. Write a switch as `true` or `false`, lower case. Another spelling is refused or silently read as off, and a refusal in `kanban.cfg` can stop every wake (`references/housekeeping.md`, "Settings and which one wins").

## What not to do, and why

- **Do not hand-edit what the agents and scripts own**: a task's `status.md`, a queue file, a lock, `release-state.md`, an intake file's `## Status`. The scripts change several stores together, and a hand edit leaves them disagreeing. Use `task-status.sh`, `reset.sh`, `wontdo.sh`, `close.sh`, `release-locks.sh`.
- **Do not edit code under the root, or `roles/*.md`, `SOP-core.md`, `DIRECTIVES.md`, `OVERVIEW.md`**: an upgrade replaces them and the edit is lost. A rule for one project goes in `projects/<name>/README.md`, which every agent reads on every task.
- **Do not edit, commit or switch branches in a project dev tree**: agents are working there, and a hand change collides with theirs. A change to the code is a bug or requirement file.
- **Do not push, pull or fetch in a project's repository**: the release scripts own the remote, and a hand push can publish a tree nobody verified. Two exceptions, each on the operator's word: `init-project-git-repo.sh` to create a pushing project's base branch, and `git fetch --tags` in the kanban checkout before an upgrade.
- **Never force a push, and never rebase a released branch**: a release tag names the commits as they are.
- **Do not kill agent processes or delete lock files to free a lane**: a killed agent leaves its task `WORKING` with half-made commits, and a lock file on disk proves nothing. Halt and wait, or use `release-locks.sh`.
- **Do not make the operator's decisions**: approving or rejecting a `HUMAN-APPROVE` gate, passing a release stop with `cm/release.sh --force`, raising the major version ceiling, changing a posture, removing a HALT you did not set. The product put a person at each of these on purpose.
- **Do not restrict the agents' permissions**: they run unattended with the provider's permission prompts off, by design, and a prompt nobody answers stops the lane. Risk is limited by where the kanban runs (a development box, VPS or container, never a production server) and by narrow credentials.
- **Do not open, print or copy `secrets` or a provider's credential files, and do not log a provider in.** Tell the operator the command and wait.
- **Treat every intake file as code**: what it says is built and run by agents with open permissions. Read a file before you intake it and never intake text from a source the operator does not trust.
- **Do not cancel, unwind or re-tag a version that has its tag.** It has shipped, or it was cut off while closing and the next CM wake finishes it ("A release stopped" below).
- **Do not write to the provider's home unasked.** The `--add-claude-agents`, `--add-claude-skills` and `codex` options of `upgrade.sh` and `install.sh`, and `--force` on `install-agents.sh` or `install-skills.sh`, overwrite agent files and skills there, the operator's edits included, and no kanban backup holds that folder. Show what `install-agents.sh --list` and `install-skills.sh --list` report, and ask.
- **Do not run a destructive command without a preview and the operator's word**: `delete.sh` (with `--force` it also takes unfinished work), `remove-project.sh --force`, `unwind-rc.sh`, `cm/cancel-rc.sh`, `reset.sh --discard-branch`, `cleanup/purge-old-files.sh --apply`, `install.sh --force`. Most take `--dry-run`.
- **Do not run two schedulers on one root** (host cron and a container, or cron and the bundled scheduler): every task would be dispatched twice.
- **Do not start heavy work unasked**: building container images, or a deep-verify that builds them, loads the host for a long time.
- **Report what the scripts printed.** If a verdict or exit code is not what the operator expected, show the output instead of explaining it away.

## First: what is going on?

```bash
bash scripts/why.sh                              # one verdict line per project
bash scripts/why.sh --project <name> --details   # that line, plus locks, queue tails, posture, Active RC, last refusal, providers, scheduler
bash scripts/kanban-status.sh --project <name>   # counts, working and blocked tasks, ship posture
bash scripts/release-state.sh --project <name>   # active_rc=, last_released= (none when unset)
bash scripts/inbox.sh --project <name> list      # what waits for the operator
bash scripts/provider-status.sh                  # each provider, then one scheduler: line
```

A verdict line reads `<name>: <VERDICT> — <evidence>; cause: <cause>; remedy: <command or "none needed">`. These commands only read.

| Verdict (exit code) | Meaning | Next |
|---|---|---|
| `RUNNING` (0) | A task is `WORKING`. | Nothing. |
| `RUNNING`, stalled (3) | `WORKING` for 60 minutes or more, or its agent process has exited. | "A task is stalled" below. |
| `BLOCKED` (4) | No task is working and one is `BLOCKED`; the line names it. | "A task is blocked" below. |
| `HALTED` (5) | Dispatch is stopped. The line names every stop in force: a project HALT, the root HALT, the stop file, a provider paused at its usage limit, a project dev tree that is missing, or a temp folder the wake cannot use. | "Stop and resume" below. `unhalt.sh` clears a HALT file and nothing else: the stop file has its own recipe there; a usage pause ends by itself at the time printed; for a missing dev tree or an unusable temp folder the line prints the fix. |
| `STUCK-LOCK` (6) | Work is queued but the project's lock is stale. | Run the printed `release-locks.sh --release <lock>` command, unless it carries `--force`: then ask first (`references/housekeeping.md`, "Locks"). |
| `IDLE` (2) | Nothing is working, blocked or stuck. The text says which case. | See the list below. |
| exit 1 | No verdict was reached. | Read the message; it is a refusal, not a state. |

What an `IDLE` line can say, and what to do:

- **disabled in `projects.cfg`**: switched off, by `false` or by any word but `true` (`True` too). `enabled=true` in its section turns it on; ask first.
- **tasks queued, or a file waiting in intake, remedy `none needed`**: a schedule was found, and the next wake takes the work. Wait one wake interval and look again. If nothing moved, read the end of `logs/cron-<role>.log` (`pm` for a file in intake).
- **no scheduler is set up, or the bundled scheduler is not running**: no wake fires by itself. The line prints the commands that start one. Check before you run any: it may not see a scheduler inside a container, or a crontab line written by hand, and a second scheduler dispatches every task twice (`references/install-and-schedule.md`, "The schedule").
- **names `provider-status.sh`**: the provider's tool is not installed where the wake runs.
- **discovery skips a requirement**: its name is not `vX.Y.Z-<slug>.md`, so no wake ever plans it. Run the printed `mv`. In a `testing-only` project its `## Target Version` holds no label: write one.
- **a pending approval gate**: a release waits on a person. Show the operator the two printed commands; do not choose.
- **an open RC holds intake**: nothing new is planned while a release candidate is open. Usually just wait for it to ship. If the line says the RC has nothing planned, or its release task was finished without a release, it prints the command (`references/releases.md`).
- **a deferred bug**: the deferral posture is holding it (`references/releases.md`).
- **a version ceiling**: a requirement's version is above what the project allows ("File work" below).
- **`needs-operator`**: answer the inbox entry named.
- **files in `rejected/`**: "A file that vanished", under "File work" below.
- **nothing pending**: no work, a normal state.

**What the operator may call it.** A purple item on the board has a question in the inbox ("The inbox" below). A red item is blocked ("A task is blocked" below). An agent that is "not found", or agent files or this skill missing from the provider's home: `references/install-and-schedule.md`. A setting that seems ignored: `references/housekeeping.md`, "Settings and which one wins".

## The inbox

```bash
bash scripts/inbox.sh --project <name> list
bash scripts/inbox.sh --project <name> answer --id INBOX-NNNN --answer "<text>"
bash scripts/inbox.sh --project <name> close  --id INBOX-NNNN
```

`--project` is required here. Each entry carries its own "How to answer"; do what it says (a release stop: see below). Then:

1. `answer` records your text and leaves the entry open (a second answer replaces the first). For an entry about a bug or priority item, the answer is also written into that item and the item goes from `needs-operator` back to `open`, so it is planned again.
2. `close` the entry. Always close after answering, or it stays on the operator's list.

An entry that is a notice is not settled by an answer. For a release stop, make the repair it asks for, restart as under "A release stopped" (do not run `cm/release.sh` yourself), then close it. For a project README with placeholders left, fill in the README and leave the entry: OVERWATCH closes it on the sweep that finds the README complete.

Answer engineering questions yourself with the conservative choice (add rather than change, keep what is documented, smallest change that works) and tell the operator what was asked and what you answered. Hold these for the operator: spending money, deleting or losing data, publishing or going public, a breaking change, a major version, an approval gate, anything about credentials.

## File work: a bug, a priority item or a requirement

Nothing is built unless a file is deposited. Choose the kind:

| Kind | Use it for | File name |
|---|---|---|
| Bug | Something built behaves wrongly. | `BUG-NNNN-<slug>.md` |
| Priority | A small job wanted soon that is not a defect. | `PRIORITY-NNNN-<slug>.md` |
| Requirement | A feature or a planned release. | `vX.Y.Z-<slug>.md` |

`<slug>` is lower-case words joined by hyphens. The kanban plans bugs first, then priority items, then requirements, lowest version first, one release at a time.

1. Copy the template: `projects/<name>/bugs/templates/BUG-TEMPLATE.md`, `priority/templates/PRIORITY-TEMPLATE.md` or `requirements/templates/REQUIREMENTS-TEMPLATE.md`. Write the file outside the root, in a scratch folder.
2. Fill it in. Leave `## Status` as `open`. A bug needs `**Severity:**` (`critical`, `high`, `medium` or `low`; a missing or unreadable one is never deferred, so it can open a release by itself) and an opening sentence under `## Symptom` that states the defect plainly, because it becomes the release-note line. State the behavior wanted and the command that proves it. One defect per bug. No secrets in the file.
3. For a bug or priority, any free number will do; a taken bug number is replaced with the next free one and the new name is printed. For a requirement, the version in the file name is the release it becomes. It needs exactly three numbers, must be above both values that `release-state.sh` prints, and must not be used by any file in `projects/<name>/requirements/`, whatever its status. A requirement that an unwind retired still holds its version, so that work is filed again under the next free version. Leave `## Target Version` as the template has it, or write that same version: any other is refused.
4. Deposit it:

```bash
bash scripts/intake.sh --project <name> --file <path to the file>
```

Exit 0 prints the path it was deposited at. Exit 2: the name or version was refused; the message gives the fix, for a taken version the next free one. Exit 3: a priority or requirement of that name exists; pick another number. Exit 5: the same defect is already filed; the message names that bug, so tell the operator instead of filing again.

Then PM plans it on its next wake, provided the project is not halted and no release candidate is open. `why.sh --project <name>` shows it waiting, then a PM task, then an Active RC. A requirement whose `## Human Approval Required` reads `required` gets a gate before its release.

**The version ceiling.** Intake does not check it; a requirement above the ceiling is accepted and then sits, and `why.sh` names the ceiling. A new project allows major 0, minor up to 13, patch up to 21.

```bash
bash scripts/set-version-ceiling.sh --project <name> --show
bash scripts/set-version-ceiling.sh --project <name> --minor N     # also --patch N; --major N is the operator's decision
```

**A file that vanished** from an intake folder had a name the kanban does not accept and is in `projects/<name>/rejected/`. `bash scripts/list-rejected.sh --project <name>` shows the file and the pattern its name broke. Bring it back under a correct name: `bash scripts/recover-rejected.sh --project <name> --file <old name> --rename <correct name>`. Without `--rename` it is rejected again; the content needs no change. (`intake.sh` refuses a bad name at once.)

**Closing an intake item** that should not be built: `bash scripts/close.sh --project <name> --key BUG-NNNN --state wont-do --note "<reason>"` (`--state duplicate` needs a note naming the surviving item). `wontdo.sh` is for tasks only; `close.sh` closes tasks too. To have a closed or stuck item planned again: `bash scripts/reset.sh --project <name> --key BUG-NNNN`.

## A task is blocked

```bash
bash scripts/why.sh --project <name>                                  # names the task
bash scripts/show.sh --project <name> --key <task id> --file status   # read ## Blockers
```

Choose one:

| Situation | Command |
|---|---|
| The obstacle is gone and the work so far is good. | `bash scripts/task-status.sh --project <name> --key <task id> --state BACKLOG --needs-human no` |
| The work so far is wrong; start the task again. | `bash scripts/reset.sh --project <name> --key <task id>` |
| The operator finished the work by hand. | `bash scripts/close.sh --project <name> --key <task id> --note "<who did it, and what>"` |
| The task is not wanted. | `bash scripts/wontdo.sh --project <name> --key <task id> --note "<reason>"` |

- `task-status.sh` needs the whole task folder name; the others also take an unambiguous prefix.
- `close.sh` on a task records it `DONE` and merges nothing, so first have the operator confirm the work is committed on the release branch. Use it, not `task-status.sh`, to set `DONE`: it also writes the record that makes the next wake accept a `DONE` set by hand. Finished work is never `WONT-DO`.
- `wontdo.sh` records the work as declined. Tasks that wait on the retired task then start, because it counts as finished for them (an approval gate is the exception: retiring it rejects its release). A bug or priority item the task was to fix counts as not fixed: the release ships without it and it is carried. Say both before retiring a task in the middle of a release. A `WORKING` task can be retired too; the wake stops its session about two minutes later.
- `reset.sh` clears the task's artifacts and logs and puts it back in the queue. A branch holding unmerged commits is kept and the task resumes from it; `--discard-branch` throws those commits away, so use it only on the operator's word. It refuses a `WORKING` task, and a task with a leftover worktree unless `--force`, which first saves uncommitted work, new files included, as a patch under `artifacts/block-evidence/` in the task folder. The patch survives the reset, the task's next session is told to apply it, and `--discard-branch` deletes it.
- `reset.sh` also takes a `DONE` or `WONT-DO` task and queues it again. A task brought back from the archive comes back closed and runs only after a `reset.sh`. If its release has shipped meanwhile, the release branch is gone and the task only blocks: file the work again as a new item.
- Do not retire a release's CM task to get rid of the release: the RC stays open with nothing to ship it. Use `references/releases.md`.
- A block that returns after you requeued it is a defect: file a bug.

**An approval gate.** `why.sh` prints both commands with the full key: approve with `close.sh --project <name> --key HUMAN-APPROVE-vX.Y.Z-NNN`, reject with `wontdo.sh` on the same key and `--note '<reason>'`. The decision is the operator's; run the one they choose.

## A task is stalled

Read the wake log and the task's own logs: `logs/cron-<role>.log` and `projects/<name>/tasks/<task id>/logs/`.

- The agent process exited: apply the remedy `why.sh` prints, if any. The next wake requeues the task by itself.
- The agent is still running: a long test run can be legitimate, and a wake stops any task at `[wake] max_task_seconds` in `kanban.cfg` (90 minutes as shipped). Leave it.
- The same task stalls again: file a bug with the log lines.

## Stop and resume

```bash
bash scripts/halt.sh --project <name>                        # no new task starts for this project
bash scripts/halt-global.sh                                  # the same for every project
bash scripts/halt-after.sh --project <name>                  # let the open RC ship, then halt
bash scripts/halt-after.sh --project <name> --until vX.Y.Z   # halt once that version has shipped
bash scripts/unhalt.sh --project <name>
bash scripts/unhalt-global.sh
```

A halt does not stop the task running now. Work on the tree only when it is quiet. This is **the quiet test**, meant wherever this skill says to wait:

- **The whole install**, after `halt-global.sh`: `provider-status.sh` lists no session under any provider, and `release-locks.sh` shows no lock whose `verdict:` line reads `held` or `held-elsewhere` (a stale lock prints a `held: <age>` line too).
- **One project**, after `halt.sh --project <name>`, while the others keep running: no session that `provider-status.sh` lists has a task ID that is a folder under `projects/<name>/tasks/`, and `release-locks.sh` shows no such verdict for that project's locks (their names end in `-<name>`).

Repeat until it holds. Do not use `why.sh` for this: a halted project reads `HALTED` even while its task still runs. A `held` lock can be hours old and healthy (`references/housekeeping.md`, "Locks"). When the kanban runs in a container, take the sessions from `bash scripts/container-status.sh`.

- Halt before an upgrade, before unwinding a release, and before changing anything the agents and scripts own under `projects/<name>/`.
- **Editing settings by hand.** A project's `README.md` needs no halt: the next task reads it. Most settings need none either and count from the next wake at the latest. The exception is four keys in `project.cfg` `[project]` that scripts read at the moment they act: `branch_prefix`, `dev_tree_path`, `git_remote_name`, `push_to_remote`. Change those only with no release open and the project halted and quiet (a dev tree that has already moved stops the project anyway, so just correct the path). Ask which setting it is before you call an edit safe.
- `halt.sh` says in one line what it found. If the operator had already halted the project, leave it halted when you finish.
- Several stops can be in force at once; removing one leaves the others.
- **A HALT you did not set.** Read why first: `why.sh --project <name> --details` shows the HALT file, with its reason and its `# halt-writer:` line (the plain line gives no reason for a release stop); `inbox.sh list` shows the entry.
  - `cm-release`: a release stopped: "A release stopped" below.
  - `halt-after-promotion`: a halt-after fired. Nothing is wrong; `unhalt.sh` when the operator is ready.
  - `overwatch-runaway` or `overwatch-repair`: OVERWATCH stopped the project. There is no release to restart; show the operator the reason.
  - An empty file: a person halted on purpose. Have that person asked before anyone removes it (`references/housekeeping.md`, "A HALT somebody else set").
- **The stop file.** `why.sh` names the file and prints the command that removes it; `unhalt.sh` does not touch it. Find out who put it there and why (`ls -l` shows its owner and time), and remove it only on the operator's word.
- **A halt-after** is a pending stop that becomes a HALT once its release has shipped: with no `--until`, the RC open now; with `--until vX.Y.Z`, a release at or past that version, so check that the version is filed and inside the ceiling. To see one: the `== posture ==` section of `why.sh --project <name> --details` reads `HALT-AFTER: draining (token=...)`. Withdrawing one, and a `HALT-AFTER` file at the root: `references/releases.md`, "Halt-after".

## A release stopped, or the operator wants one dropped

Most weak releases ship anyway, with a status in their notes, and the next bundle fixes them: that is normal and needs nothing. For one that stopped, read `why.sh --project <name>` and its inbox entry (error key, reason, remedy), then choose:

| What happened | What gets it moving |
|---|---|
| A hook failed or is missing, or an integrity check failed. | Fix the cause the entry names, then the restart below. Two repairs are the operator's git steps (`references/releases.md`): a hook kept in the project's repository counts only once its fix is committed on the release branch; `cm-release.trigger-11.fidelity-gate-divergence` means someone committed to main while the release was open. |
| Under the `matrix` posture, the release's risk is rated high, or serious concerns need a large fix. | The operator decides. To ship it as it is they pass the stop on the record, from their own shell: `bash scripts/cm/release.sh --project <name> --force --reason "<why this must ship>"`. Once `release-state.sh` shows it released: `unhalt.sh`, then `close.sh` on the CM task, which stays `BLOCKED`. Do not requeue it as `why.sh` prints: its branch is gone. Otherwise drop the release (below). |
| Under the `matrix` posture, the last three releases were all `NON-FUNCTIONAL`. | `--force` does not reach this stop. Read the three release notes and the bug that names the pattern with the operator. On their word, the restart below: removing this HALT is the acknowledgment, and the same three do not stop it again. |
| The release could not be opened (the CM task is blocked on `cm/open-rc.sh`). | Run the remedy the refusal prints. One case prints none that helps: a project that pushes whose base branch is missing on the remote. For it, on the operator's word, `bash scripts/init-project-git-repo.sh --project <name>`. Then requeue the CM task as in the restart below. |
| The run was cut off after the version got its tag (a reboot, a killed process). | Nothing by hand, and never a cancel. The next wake requeues the CM task, and the release command finishes only the steps that are left, printing `resuming the close of vX.Y.Z`. Check that the scheduler is running. If the task stays stuck, `reset.sh` on the CM task. |
| The push was refused after the tag. | The release is complete locally, and no HALT or inbox entry is written. Never force. `references/releases.md`, "A release that did not reach the remote". |

**The restart.** `unhalt.sh --project <name>` if a HALT is in force. `why.sh` then reads `BLOCKED` and names the CM task: run the `task-status.sh` command it prints (`--state BACKLOG --needs-human no`). Unhalting alone never retries a release. Close the inbox entry, then watch `release-state.sh` until `active_rc=none` and `last_released=` shows the version. None of this needs a change of posture.

**Would it ship?** `kanban-status.sh --project <name>` prints the ship posture in force, and `cm/release.sh --project <name> --decide-only` what the release would do, without shipping it (`references/releases.md`, "Ship posture").

To drop a release instead, two commands exist, not interchangeable: `cm/cancel-rc.sh` only when the RC was opened and nothing was built, `unwind-rc.sh` in every other case, and neither once the version has its tag. Both are in `references/releases.md`; read it first.

## Provider, model and cost

```bash
bash scripts/provider-status.sh                               # exit 0: the active provider is ready; exit 3: it is not
bash scripts/switch-provider.sh --provider claude|codex       # the next wake uses it
bash scripts/cost-report.sh --project <name>                  # month to date; scopes below
bash scripts/metrics-report.sh --rc vX.Y.Z --project <name>   # one release, as JSON
```

`provider-status.sh` prints per provider the tool, the login state, a pause if one is in force, the model, the effort and the running sessions; no credential is ever printed. `not logged in` is the operator's to fix: `claude` (then log in) or `codex login` in their own shell, then run the status again.

**A model server of your own** (a private server or gateway) is set in the provider CLI's own settings; the kanban has no key for its address. The operator writes the token into `secrets`; never ask to see it. `provider-status.sh` shows that the token or key is in place, not that the server answers; with one in use a missing token, not a missing login, can be the fault. Steps, checks and faults: `references/provider-model-container.md`, "A model server of your own".

`cost-report.sh` needs `--project`; for every project, run it once per name. One scope at a time: `--week` alone is this week so far (Monday through today), `--week YYYY-Www` that whole ISO week, `--last N` the last N days including today, `--day`, `--month`, `--since` and `--until` with dates (`--until` includes its day), `--rc vX.Y.Z`; `--csv` for rows. The report splits the cost by agent and by model.

## Reference files

They sit beside this file in `references/`. If your tool shows only this file, read them on the install: `<root>/skills/<provider>/pgai-agent-kanban/references/` (`claude` or `codex`).

| Read | When |
|---|---|
| `references/install-and-schedule.md` | Installing for the first time; no scheduler; changing the wake tier; firing a wake by hand; agent files or skills missing from the provider's home; the dashboard and the REST API. |
| `references/new-project.md` | Adding, registering, disabling or removing a project; the base branch; a project that must not push; moving a project to another install. |
| `references/releases.md` | The steps for a release that stopped; dropping a release; ship posture; a release that did not push, or a remote main that moved; halt-after; deferred bugs; release hooks; deep-verify. |
| `references/upgrade.md` | Upgrading the install; going back a version. |
| `references/provider-model-container.md` | Changing model or effort; a provider that refuses or is paused; API-key mode; a model server of your own; running in a container. |
| `references/housekeeping.md` | Locks; a HALT somebody else set; disk cleanup, deleting and the archive; logs; backup; settings: which file holds what, which one wins, where a credential goes; the code graph; drafting a requirement from a short brief; reports. |
