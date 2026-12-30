# Releases: stopped, dropped, weak, unpushed, deferred

Read this when: a release stopped or the chain wrote a HALT; a release run was cut off; the operator wants a release dropped; a release shipped but is weak, or did not reach the remote; bugs are waiting and not being picked up; someone asks for a deep-verify. The main file's table "A release stopped" chooses the case; this file has the steps.

`<root>` is the install root, `<name>` the project, `vX.Y.Z` a version. The version of the open release candidate is the `active_rc=` value of `release-state.sh`.

## Look first

```bash
bash scripts/release-state.sh --project <name>                 # active_rc=, rc_opened_at=, rc_opened_by_task=, last_released=
bash scripts/why.sh --project <name> --details
bash scripts/inbox.sh --project <name> list
bash scripts/show-test-report.sh --project <name> --key vX.Y.Z # TESTER's report for that release
bash scripts/verify-rc-state.sh <name>                         # the project name is positional; read-only
```

`verify-rc-state.sh` compares the stores that must agree (release state, queues, task folders, branches) and ends with `verify-rc-state: N errors, N warnings, N ok`; exit 1 means at least one error. `projects/<name>/release-state.md` is the history: read it, never edit it.

## A weak release is normal

A release ships with a status in its notes (`release-notes/<version>.md` in the project's repository):

| Status | Meaning |
|---|---|
| `FUNCTIONAL` | Clean. |
| `KNOWN-BUGS` | Shipped with bugs filed and listed; they enter the next bundle. |
| `KNOWN-ISSUE` | Shipped carrying one named finding, written under `## Known Issues`. |
| `NON-FUNCTIONAL` | Shipped, but may be unusable until the next patch; `## Known Issues` says why. |
| `SHIPPED-BY-OPERATOR-OVERRIDE` | The operator passed a stop with a written reason. |

TESTER never blocks a release for bugs it found; it files them and the next bundle fixes them. So for a weak release, do nothing but tell the operator the status. File a bug only for a defect TESTER did not file.

**Ship posture** decides the three cases where a weak release could stop instead: the release's risk is rated high, serious concerns need a large fix, or the last three releases were all `NON-FUNCTIONAL`. The key is `ship_posture` under `[release]`, in `projects/<name>/project.cfg` or else `kanban.cfg`:

- `always` (what the shipped `kanban.cfg` sets): ship, and record what was passed as an `## Auto-Ship Event` in `release-state.md` and a line in the notes.
- `matrix`: halt on those three. A project with no value in either file runs as `matrix` and gets one inbox entry asking.

The value is matched exactly, in lower case. Changing it is the operator's decision. `kanban-status.sh --project <name>` prints the posture in force.

Whether the open release would ship right now:

```bash
bash scripts/cm/release.sh --project <name> --decide-only
```

It ships nothing and prints one line: `ship-policy: decision=<...> posture=<matrix|always> trigger=<n|none> notes_status=<...>`. The decision is a `SHIP-...` word (exit 0), `HALT` (exit 3), or `REQUEUE-VERIFICATION` or `VERIFICATION-PENDING` (exit 4: TESTER's verification has not run yet). Exit 1 is a pre-condition error with no decision line. Its only write is the record of a three-`NON-FUNCTIONAL` window it would halt on.

## A release stopped

The inbox entry is the place to start: every release HALT writes one, with an error key, the reason and the remedy. (A refused push writes neither a HALT nor an entry; see "A release that did not reach the remote".) What the common entries mean, with the error key that the entry or the release's output shows:

| The entry says | What happened | What to do |
|---|---|---|
| Verification did not run | TESTER was blocked; it was retried once and the release shipped `NON-FUNCTIONAL`. | Close the entry; file a bug for the cause if it will recur. |
| A squash conflict, naming paths | The release was canceled by the kanban and its work bundled again (`cm-release.squash-conflict.rebundled`), or, where that was not possible, a HALT (`cm-release.trigger-5.squash-conflict`). | Usually nothing; close the entry. If it also halted, the entry says why. |
| The tag is already on the remote | The release stopped before tagging and changed nothing (`cm-release.trigger-7.tag-exists-on-remote`, no HALT). | The operator decides what that remote tag is and whether this release is dropped (below). |
| A hook failed, or an integrity check | A project HALT (a pre-squash hook: `cm-release.trigger-4.pre-squash-hook-failed`), or a stop without one that the CM task records while the lane keeps running (a pre-tag hook: `cm-release.hook-failure.cm-release-pre-tag`). | The steps below. For `cm-release.trigger-11.fidelity-gate-divergence`: "Main moved while the release was open" below. |
| A required hook was not found | A project HALT, as a rule before the tag (`cm-release.hook-required-missing.` and the phase: `pre-squash`, `pre-tag` or `post-tag`). The entry names the setting, its value and the three places searched. A value that is not `true` or `false` counts as required. | Ask the operator which they want: the hook put in place, executable ("Release hooks" below), or its `cm_release_<phase>_hook_required` set to `false`, or, if the entry says that a hook in the repository was found and not run, `allow_in_repo_hooks = true`. Then the steps below. |
| High risk, serious concerns, or three `NON-FUNCTIONAL` releases in a row | A ship-posture stop under `matrix`: a project HALT (`cm-release.trigger-2.systemic-risk-high`, `cm-release.trigger-3.serious-concerns-large-fix`, `cm-release.trigger-8.last-3-rcs-non-functional`). | "Passing a posture stop" below. |
| OVERWATCH decided to clear a HALT and could not remove it | It settled the stop, in some cases by shipping the release, but could not write the HALT's backup or delete the file. It tries again at every sweep and keeps one entry. | Show the operator the entry: they repair the folder it names, or have the HALT cleared with the `unhalt.sh` command it prints. |

Steps for a stop that needs repair:

1. Read the reason: the inbox entry, or `why.sh --project <name> --details`, whose `== posture ==` section shows the HALT file with its error, message and remedy (the plain `why.sh` line only says that CM wrote a HALT). For more, the blocked CM task (`show.sh --project <name> --key <task id> --file status`).
2. Fix the cause. A failing release hook is the project's own script; if the fix is a code change in the project, it cannot be built while this release candidate is open, so choose between a fix the operator makes to the hook and unwinding the release. Where a hook's fix must be saved to count: "Release hooks" below.
3. If a HALT is in force: `bash scripts/unhalt.sh --project <name>`.
4. Requeue the CM task. `why.sh --project <name>` now reads `BLOCKED` and prints the command: `bash scripts/task-status.sh --project <name> --key <CM task id> --state BACKLOG --needs-human no`. Removing a HALT never retries a release by itself. The entry may say to re-run `cm/release.sh` instead: do not, because a release run by hand leaves the CM task `BLOCKED` after it ships.
5. `bash scripts/inbox.sh --project <name> close --id INBOX-NNNN`.
6. After the next CM wake, `release-state.sh` shows `active_rc=none` and the version as `last_released=`. If it stops again with the same key, stop requeuing and tell the operator.

**A release that could not be opened.** When `cm/open-rc.sh` refuses, nothing was changed and the CM task is blocked with the refusal in its `## Blockers`. Run the remedy the refusal prints, then requeue the CM task with the command in step 4. The fix alone does not retry the open.

- A missing base branch depends on the project. One that does not push is refused with `cm-open-rc.main-branch-missing` and one printed `git branch` command. One that pushes, with `<prefix>main` missing on the remote, is refused with `remote_main.git_failed` or git's own error, and nothing printed fixes it: on the operator's word run `bash scripts/init-project-git-repo.sh --project <name>`, which creates the branch and pushes it.
- For a conflict with the remote's main, the inbox entry names the files.

**Main moved while the release was open** (`cm-release.trigger-11.fidelity-gate-divergence`, a HALT). Somebody committed to `<prefix>main` before the release ran, so main holds a change that the release branch lacks. Nothing was tagged or pushed. The printed remedy gives a choice and no steps. The operator decides:

- **Ship with that change in it.** TESTER verified the release without it, and nothing verifies the merged result before it ships unless TESTER runs again (below): say so before they choose. These are the operator's own git steps, not a kanban command. Keep the project halted, wait for the quiet test, then in the project dev tree:

  ```bash
  git switch <prefix>rc/vX.Y.Z
  git log --oneline <prefix>rc/vX.Y.Z..<prefix>main   # what the merge brings in; `Release vX.Y.Z` is the stopped run's own commit
  git merge --no-ff <prefix>main
  ```

  No push is needed. If the merge conflicts, `git merge --abort` takes it back; show the operator. Then steps 3 to 6 above.

  To have the merged result tested first, reset this release's TESTER task after the merge, before step 3: `bash scripts/reset.sh --project <name> --key <TESTER task id>`. It clears the old report and queues the task again. The CM task lists the TESTER task as a prerequisite, so once requeued it reads `WAITING` until TESTER is done, and then runs by itself. This costs one more full TESTER run.
- **Drop the release** ("Dropping a release" below). The other change stays on main.

## Passing a posture stop

These three stops exist only under `ship_posture = matrix`; under `always` the release ships and records an `## Auto-Ship Event`. None of them needs the posture changed.

| Stop | What passes it |
|---|---|
| The release's risk is rated high, or serious concerns need a large fix | The operator's written override: `bash scripts/cm/release.sh --project <name> --force --reason "<why this must ship>"`. |
| The last three releases were all `NON-FUNCTIONAL` | Acknowledgment, not force: clearing the HALT that the stop wrote. |

- **The override** is the operator's, run from their own shell: inside an agent's wake it is refused, and without a reason it is refused. It passes those two stops and nothing else; aimed at any other stop it does nothing and the release halts as before. The notes are stamped `SHIPPED-BY-OPERATOR-OVERRIDE` and `release-state.md` gains an `## Operator Override` block with the reason. It is one run, not a setting. Afterwards:
  1. Check that `release-state.sh` shows `active_rc=none` and the version as `last_released=`. If not, the release did not ship: leave the HALT.
  2. `unhalt.sh --project <name>`.
  3. Close the CM release task, which a forced ship leaves `BLOCKED`: `bash scripts/close.sh --project <name> --key <CM task id> --note "shipped by operator override"`. Do not run the requeue that `why.sh` prints for it: the release branch is gone, so the task only blocks again.
  4. Close the inbox entry.
- **The three-in-a-row stop** says the chain keeps shipping broken work, so read before acknowledging: the three release notes under `release-notes/` in the project's repository, and the bug that names the pattern. Then, on the operator's word, `unhalt.sh --project <name>` and requeue the CM task (step 4 above). The stop recorded the three releases it halted on; with the HALT cleared, a run over the same three does not halt again. A further `NON-FUNCTIONAL` release makes a new window and stops again.
- Never run the override, or clear a posture HALT, on your own judgment.

## Dropping a release

Two commands exist. Choose by what the release candidate holds:

| | `cm/cancel-rc.sh` | `unwind-rc.sh` |
|---|---|---|
| Use when | The RC was opened and nothing was built (wrong version, opened by mistake). | Tasks exist or work was done. This is the usual case. |
| Removes the RC branch (on the remote too, if the project pushes) and clears the Active RC | yes | yes |
| Retires the RC's tasks and queue entries | no, you do it | yes |
| Retires the requirement | no, it stays `running` | yes |
| Returns bundled bugs and priority items to `open` | no | yes |
| Makes a backup first | no | yes |
| Refuses without a HALT | no | yes |

A version that already has its tag is past dropping. `unwind-rc.sh` refuses it. `cm/cancel-rc.sh` does not look for a tag: it would clear the Active RC and delete the RC branch while the tag and the released commits stay on main, so never run it on such a version. If `release-state.sh` still shows a tagged version as `active_rc=`, the release was cut off while closing ("A release cut off after its tag" below). The answer to a bad shipped release is a new patch release.

**Unwind** (on the operator's word):

```bash
bash scripts/halt.sh --project <name>
bash scripts/provider-status.sh                                      # wait until this project is quiet: "the quiet test" in the main file
bash scripts/unwind-rc.sh --project <name> --key vX.Y.Z --dry-run    # prints the whole plan, changes nothing
bash scripts/unwind-rc.sh --project <name> --key vX.Y.Z --confirm
bash scripts/verify-rc-state.sh <name>                               # must end with 0 errors
# to build that work after all: file the replacement requirement here, under the next free version (below)
bash scripts/unhalt.sh --project <name>
```

- It first copies the queues, requirements, priority items, release state and the RC's task folders to a backup folder and prints the path and the `cp -a` command that restores them. Branches are not in the backup, and uncommitted files in a worktree on the RC branch are discarded.
- The requirement is renamed `<file>.SUPERSEDED-on-cancel-<timestamp>.md` with status `wont-do`: it is retired, not returned. To build that work, file a requirement again before unhalting, under the next free version: the retired file still holds its number, and intake refuses a version that any file in `requirements/` uses, naming the next free one. Bundled bugs and priority items need nothing, they are bundled again by themselves.
- The RC branch is deleted on the remote only for a project that pushes: `push_to_remote` is `true`, blank or missing.
- Exit 1: a check refused and nothing changed (no HALT, the version has a tag, the Active RC is a different version, or the remote did not answer). Exit 2: it stopped partway; run it again, since every step is safe to repeat, or restore the backup.
- `--confirm` answers the question for a caller with no terminal. `--force` also skips the check that the version is the Active RC; it is for finishing an unwind that stopped partway, not for convenience.

**Cancel** (on the operator's word; halt first and wait for the quiet test, so no wake acts meanwhile):

```bash
bash scripts/cm/cancel-rc.sh --project <name> --key vX.Y.Z --yes     # without --yes it asks
```

Afterwards the tidying is yours: retire each task it lists with `wontdo.sh --project <name> --key <task id> --note "<reason>"`, then either have the requirement planned again with `reset.sh --project <name> --key <its file name without .md>` or close it with `close.sh --project <name> --key <the same> --state wont-do --note "<reason>"`.

`why.sh` sometimes prints a `cancel-rc.sh` command itself (an RC with nothing planned, or a release whose approval gate was rejected). When that release candidate has tasks, the unwind above does the whole job where the cancel leaves the tidying.

## A release cut off after its tag

A reboot or a killed process can stop a release after the tag exists and before its closing steps (release state, bug promotion, the push, the archive). `release-state.sh` may still show the version as `active_rc=`.

- Do not cancel it, do not unwind it, and do not delete the tag. The release is made; only its closing is unfinished.
- Normally nothing is done by hand: the next wake finds the interrupted CM task and requeues it, CM runs the release command again, and that run prints `resuming the close of vX.Y.Z` and does only the steps that are left.
- Check that this happens: `provider-status.sh` for the `scheduler:` line (a reboot can leave the bundled scheduler or a container down), then `why.sh --project <name>` after a wake.
- If the CM task stays stuck: `bash scripts/reset.sh --project <name> --key <CM task id>`.
- An inbox entry that names a version, its finished steps and its steps not done means main has moved past that tag and the close can no longer be resumed: show it to the operator.

## A release that did not reach the remote

A push refused after the tag leaves the release shipped locally and a `## Push Lag Event` in `projects/<name>/release-state.md` (version, remote, what is not on the remote, the retry command). No HALT and no inbox entry is written. Who retries depends on the project's `push_to_remote`:

- `push_to_remote = true` written in `project.cfg`: the OVERWATCH sweep pushes main and the release tags by itself once the remote accepts. Usually just wait.
- The key absent: nothing retries by itself; `push-watchdog.sh` is run by hand.
- `push_to_remote = false`: the project does not push, and there is nothing to retry.
- Any other word (`no`, `on`, `True`): refused with `push_decision.push_to_remote.not_a_boolean`. The release still ships, but only locally: nothing is pushed or retried, and no `## Push Lag Event` is written. The printed remedy sets the key to `true`. Use it only for a project that should push, and then `push-watchdog.sh` pushes what the remote lacks; otherwise write `false`.

The scripts that push are for the operator's own terminal, so give them the command:

```bash
bash scripts/cm/push-watchdog.sh --dry-run --project <name>   # report only
bash scripts/cm/push-watchdog.sh --project <name>             # push main and the release tags the remote lacks
bash scripts/cm/finalize-release.sh --project <name>          # commit late release-notes edits, push main and the tag, asks first
```

`push-watchdog.sh` skips a halted project and a project that does not push, and logs to `projects/<name>/logs/cm-push-watchdog.log`. `finalize-release.sh` also creates a GitHub release when the `gh` tool is installed and signed in and the tag reached the remote: that is a publication, so say so before the operator runs it. Never push by hand instead.

**The remote's main moved after the release had fetched it** (someone pushed to it meanwhile). Every plain push of main is then refused, and that is expected. (A commit that was there before the release ran stops the release instead: "Main moved while the release was open" above.) Never force the push, and never rebase: the release tag names the commits as they are. The release is complete locally and nothing is lost. The next release that opens fetches the remote's main and takes it into the local main, as a fast-forward or a merge commit, and main is pushed after that. If that merge conflicts, the open stops and one inbox entry names the files. An operator who will not wait does it themselves, with no release open, in this order: `halt.sh --project <name>`; wait for the quiet test; merge the remote's main into the local main as an ordinary merge; `unhalt.sh --project <name>`; then `push-watchdog.sh --project <name>`. The unhalt comes before the watchdog because the watchdog skips a halted project. That is their step, not yours.

## Halt-after

`halt-after.sh --project <name>` arms a pending stop for one project: a `HALT-AFTER` file that becomes that project's HALT once its release has shipped (the main file says what each form waits for and how to see one).

- Arming again replaces the target.
- No script withdraws one. Before it fires, the operator removes `projects/<name>/HALT-AFTER`; `why.sh --project <name> --details` then reads `HALT/HALT-AFTER: none in force`. Once it has fired it is an ordinary HALT, written by `halt-after-promotion`, and `unhalt.sh` clears it.
- A project can hold a HALT and a halt-after at once; `why.sh --details` shows a line for each. The halt-after can still fire after the HALT is cleared, so ask whether it is still wanted.
- It is for one project only. A `HALT-AFTER` file placed at the root by hand is ignored: it stops nothing, the wake log and the board's attention pane warn about it, and it stays until the operator removes it. To stop everything, use `halt-global.sh`.

## An approval gate

A requirement whose `## Human Approval Required` is `required` gets a `HUMAN-APPROVE` task; the release waits while it is undecided. `why.sh` prints both commands: `close.sh --project <name> --key HUMAN-APPROVE-vX.Y.Z-NNN` approves, `wontdo.sh` with the same key and `--note '<reason>'` rejects. A rejected gate means that release will not proceed; drop it as above. The decision is the operator's.

## Bugs that wait: the deferral posture

Three keys under `[release]`, read from `projects/<name>/project.cfg`, else `kanban.cfg`:

| Key | As shipped | Decides |
|---|---|---|
| `deferred_bugs` | `false` | Whether bugs are held back at all. |
| `deferred_bug_level` | `low` | The highest severity that waits (`low`, `medium` or `high`; `critical` never waits). |
| `defer_piggyback` | `true` | Whether held bugs ride along when a higher bug opens a release. |

Held bugs are released when a bug above the level opens a release, when a bound is passed (`deferred_max_count`, `deferred_max_age_days`), or when nothing else is queued. A campaign holds low bugs until a named version has shipped, without editing settings:

```bash
bash scripts/defer.sh --project <name> --until vX.Y.Z
bash scripts/undefer.sh --project <name>
bash scripts/why.sh --project <name> --details      # the "== posture ==" section shows each value and where it came from
```

To have waiting bugs picked up now, clear the campaign or set `deferred_bugs = false`. That section of `why.sh` shows a HALT or a pending halt-after and the deferral posture; the ship posture is in `kanban-status.sh`.

## Release hooks

A project can run its own script before the squash into main, before the tag and after the tag (`.../cm-release-pre-squash.sh`, `.../cm-release-pre-tag.sh`, `.../cm-release-post-tag.sh`). A hook is found in this order: a path in `project.cfg` `[hooks]`, then `projects/<name>/hooks/`, then `.pgai/hooks/` in the project's repository, which runs only with `[hooks] allow_in_repo_hooks = true`. Each release prints which one it used. A failing pre-squash or pre-tag hook stops the release (above); a failing post-tag hook is only logged. `[hooks] cm_release_pre_squash_hook_required`, `cm_release_pre_tag_hook_required` and `cm_release_post_tag_hook_required`, all `false` by default, make a hook required: with `true`, the release halts when that hook is not found.

Where a fix must be saved depends on where the hook is:

- **Under `projects/<name>/hooks/`, or at an absolute `[hooks]` path:** it is read from disk, so saving the file is enough.
- **In the repository, or at a relative `[hooks]` path:** it is read from the release branch as committed, so a fix that is only saved fails again. Committing it is the operator's own git step, not a kanban command. Halt the project if the stop did not, wait for the quiet test, then in the project dev tree:

  ```bash
  git switch <prefix>rc/vX.Y.Z
  # correct the hook file in the repository, for example under .pgai/hooks/
  git add <hook file>
  git commit -m "Fix the release hook"
  ```

  No push is needed. The commit ships with the release and TESTER has not verified it, so say so. The stop may name a temporary copy of the hook under the kanban's temp folder: correct the file in the repository, not that copy. When the hook is merely not executable, the halt message prints the commands.

- **Already fixed on `<prefix>main`:** that does not reach this release, and main then holds a commit the release branch lacks, which leads to the divergence stop next (`cm-release.trigger-11.fidelity-gate-divergence`). Do not commit the fix a second time: merge main into the release branch with the steps of "Main moved while the release was open". That one merge brings the fix in and settles both. If the fix was pushed from another clone, the dev tree's own main may not hold it yet: then name `<remote>/<prefix>main`, which every run of a pushing project fetches first, in place of `<prefix>main` in those steps.

The hook's own output is on the lines that begin `[hook cm-release-` in the release's output (look in the CM task's `logs/`); read it before the next try.

Then the restart (step 3 onward under "A release stopped").

## Deep-verify

Deep-verify runs the project's own `deep-verify.sh` hook against the current commit: slow checks written as code. It calls no model and stops nothing; each failed check becomes one bug in the project's queue.

```bash
bash scripts/deep-verify.sh --project <name> --dry-run          # which hook would run, or "none configured"
bash scripts/deep-verify.sh --project <name>                    # verdict: passed, failed, partial or timed-out
bash scripts/deep-verify.sh --project <name> -- <hook options>  # words after -- go to the hook unchanged
bash scripts/deep-verify-status.sh --project <name>             # recorded runs and verdicts
```

`partial` means the hook left checks out; only `passed` counts as a fresh full run. Exit 0 covers passed, partial and no hook; exit 1 failed or timed-out. A run can take a long time, and a hook that builds container images also needs `PGAI_CONTAINER_TIER=1` set in the operator's own shell, so run it only when asked. `projects/<name>/hooks/deep-verify.sh.example` is a starting point for writing one.
