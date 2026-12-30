# Projects: add, register, disable, remove

Read this when: the operator wants a new project on the kanban; a project folder exists but is not registered; a project must not push to a remote; a project is to be switched off, removed, or moved to another install.

`<root>` is the install root, `<name>` the project name (lower-case letters, digits and hyphens), `<prefix>` the project's branch prefix.

## What a project is made of

- `projects/<name>/project.cfg`: settings the scripts read (where the code is, branch names, whether to push, test commands, version ceilings).
- `projects/<name>/README.md`: the same facts, plus the project's rules, in words for the agents. Every agent reads it on every task. Where a README field repeats a `project.cfg` key, the two must say the same.
- A project dev tree: a git clone of the project's repository, used by the agents only. The agents switch branches and create worktrees in it, so it must not be the clone a person works in. If the operator has one clone, ask them to make a second for the kanban.

## 1. Ask first

Ask the operator for each of these and do not invent a value they did not give. An invented test command is worse than a missing one: the release is then verified on a guess.

| Ask | Goes to |
|---|---|
| Absolute path of the dev tree (the kanban's own clone) | `--dev-tree`, README "Dev tree" |
| Repository URL, or "no remote" | `--git-repo`; left out for a project with no remote |
| Branch prefix (`ai_` by default): `ai_` gives `ai_main`, `ai_rc/vX.Y.Z` and tags `ai_vX.Y.Z`; none gives `main` and plain tags | `project.cfg` `[project] branch_prefix`, README |
| Remote name, and whether releases are pushed | `--git-remote`, `project.cfg` `[project] push_to_remote`, README "Remote" |
| Workflow (see below) | `--workflow-type`, README |
| Orientation: one or two files an agent reads to learn the code | README |
| Targeted run: one command that runs only the test files it is given (CODER and WRITER run it many times) | `project.cfg` `[testing] targeted_test_command`, README |
| Certification: the one command that runs the whole suite once (TESTER's verdict) | README |
| Never: what no agent may run (anything that costs money, publishes, or touches shared state), or `nothing` | README |
| Coding standard: a file in the repository, or "match the existing code" | README |
| Pre-merge checks, and for each whether it blocks or only reports | `project.cfg` `[testing] pre_merge_command`, README |
| Contracts: interface rules a change must keep, or `none` | README |
| Release notes: where they live and who writes them | README |

If the project has no tests yet, say so in the README and make the first test, with the command that runs it, part of the first requirement.

**A folder that is not in git yet.** A `release` project needs a git repository with at least one commit, and a second clone of it for the agents. Making both is the operator's step. Private data stays out of the first commit: the agents read what the clone holds.

**"Nothing may leave this machine."** `push_to_remote = false` stops the pushes only. The agents still send what they read to the model provider; only a model server of the operator's own avoids that (`references/provider-model-container.md`). Say so before you create the project. `docs/private-models.md` in the checkout, "What leaves the machine", lists the rest.

The README's "Long runs" line is kept as the template has it; its `<n>` and `<command>` are part of the instruction.

**Workflow.** `release` (the default): software with release candidates, tags and release notes. `document`: prose deliverables written by WRITER; no git repository needed. `testing-only`: TESTER runs the project's suites read-only against a ref and reports; nothing is changed or released. `feature`: work tickets share one branch per requirement. When unsure, it is `release`.

## 2. Create it and halt it

```bash
bash scripts/create-project.sh --project <name> --dev-tree <absolute path> --git-repo <url> --dry-run
bash scripts/create-project.sh --project <name> --dev-tree <absolute path> --git-repo <url> [--git-remote <remote>] [--workflow-type <type>]
bash scripts/halt.sh --project <name>
```

A project with no remote (local only) is created without `--git-repo`: `bash scripts/create-project.sh --project <name> --dev-tree <absolute path>`. Step 3 then sets `push_to_remote = false`, the README's "Remote" field says so in words (for example `none; push_to_remote = false, nothing is pushed`), and step 5 takes its second form. The first of the printed "Next steps" is then to set `git_repo_url`: ignore it for a local-only project.

A created project is live at once, so the halt keeps any file deposited early from being planned against an empty README. `create-project.sh` exits 2 when `projects/<name>/` already exists; a dev tree path that does not exist yet only warns.

## 3. Set what no option sets

Edit `projects/<name>/project.cfg`:

- `[project] branch_prefix` (written as `ai_`) and `push_to_remote` (written as `true`), when the operator chose otherwise.
- `[testing] targeted_test_command` and `pre_merge_command`.

A credential the project's tests need (a test database password, an API key) goes in `<root>/secrets`, and the operator puts it there, not you. Every agent of every project inherits what that file exports, so it should hold only narrow, test-only credentials. Never write one into the README, `project.cfg` or an intake file.

Then set the test level, which trades test time for coverage: `off` runs unit tests only, `standard` (the default) leaves out the slow tier, `full` runs everything and is the level before a public release.

```bash
bash scripts/set-integration-tests.sh --project <name> --level standard    # off, standard or full; --show prints it
```

## 4. Write the README

Fill `projects/<name>/README.md` from the answers until no `<...>` placeholder is left except in the "Long runs" line. Facts only: every line is read again on every task. While `[project] verify_project` is `true` (a new project starts so), OVERWATCH checks the README on each sweep: a placeholder left opens one inbox entry and stops nothing; a pass closes the entry by itself (do not close it by hand) and sets the key to `false`. Set it back to `true` to have an edited README checked again.

## 5. The base branch (release workflow)

Releases are cut from `<prefix>main`, which must exist before the first release candidate opens. `create-project.sh` prints its own "Next steps"; read them against the operator's answer about pushing, because they are written for the setting as created (`push_to_remote = true`).

**The project pushes.** On the operator's word, since it writes to their remote:

```bash
bash scripts/init-project-git-repo.sh --project <name>
```

It creates `<prefix>main` from the dev tree's current commit when missing and pushes it to the project's remote. It is safe to run twice. Exit 3 (`init_project_git_repo.no_first_commit`) means the repository has no commit yet.

**The project must not push.** First make sure `push_to_remote = false` is in `project.cfg`, spelled exactly so: a release pushes when the key is missing or blank, and any other word is refused with an error whose printed remedy sets the key to `true`. Then ignore the printed `init-project-git-repo.sh` step, because that script always pushes, and create the branch locally:

```bash
git -C <project dev tree> branch <prefix>main
```

With no prefix the base branch is `main` itself and there is nothing to create when it exists. If this step is missed, the first release candidate is refused with `cm-open-rc.main-branch-missing` and the refusal prints the exact command. Running it is not enough: the CM task that tried to open the release is blocked and must be requeued (`references/releases.md`, "A release that could not be opened").

## 6. Unhalt, then file the first requirement

```bash
bash scripts/unhalt.sh --project <name>
bash scripts/why.sh --project <name>      # IDLE, nothing pending
```

Tell the operator which of the printed "Next steps" remain. The first requirement must fit the ceiling a new project has: major 0, minor up to 13, patch up to 21 (`set-version-ceiling.sh --project <name> --show`).

## Other project jobs

**Register a project folder that already exists** (restored or copied in):

```bash
bash scripts/add-project.sh --project <name>      # --dry-run first
```

It writes `README.md` and `project.cfg` only when they are absent; afterwards check the `[project]` values by hand as in step 3.

**Switch a project off without removing it.** In `<root>/projects.cfg`, set `enabled=false` in the `[project:<name>]` section; `why.sh` then reads `IDLE`, disabled. `enabled=true` turns it back on, spelled exactly so: with `True` it stays off. A halt is the better tool for a short pause, because `why.sh` and the board show it as a stop.

**Remove a project.**

```bash
bash scripts/remove-project.sh --project <name> --dry-run           # preview of the unregister
bash scripts/remove-project.sh --project <name>                     # unregister; deletes nothing
bash scripts/remove-project.sh --project <name> --dry-run --force   # lists everything a delete would remove
bash scripts/remove-project.sh --project <name> --force             # also deletes projects/<name>/, its temp files and lock records
```

It is refused (exit 2, `remove_project.active_rc`) while a release candidate is open, even with `--force`: let the release ship or unwind it first (`references/releases.md`). `remove_project.release_state_invalid` (exit 2) means `release-state.md` cannot be read, so an open release might be hidden: show the operator the message. The project's dev tree and repository are never touched. `--force` only on the operator's word.

**Move a project to another install.** The project must never be live on two installs at once.

1. On the old install, bring it to rest with no release open: `bash scripts/halt-after.sh --project <name>` lets an open RC ship first; with none open, `bash scripts/halt.sh --project <name>`. Wait for the quiet test (main file, "Stop and resume"). An open RC's branch may exist only in the old dev tree, and `remove-project.sh` refuses while one is open.
2. `bash scripts/export-project.sh --project <name> --out <file>` writes one archive holding `projects/<name>/` and the project's archived items. It only reads. Getting the file to the other machine is the operator's step.
3. On the new install: `bash scripts/import-project.sh --archive <file> --register`. `--name <new name>` imports it under another name. A project folder of that name already there is refused (exit 4) unless `--force`, which moves the old one aside. Without `--register` it prints the `projects.cfg` entry to add by hand.
4. Have the project's repository cloned on the new machine, then set `[project] dev_tree_path` and `git_repo_url` in `projects/<name>/project.cfg`: the import blanks both, with a notice, when the recorded path is not a git checkout there. Step 2 of that notice makes the base branch and follows the imported `push_to_remote`: with `true` or no value, `init-project-git-repo.sh`, which pushes, so on the operator's word; with `false`, a `git branch` command to run in the dev tree, and nothing is pushed. Any other word gets the `git branch` step too, and the step names the word: correct it to `true` or `false`.
5. `bash scripts/why.sh --project <name>` on the new install. The HALT traveled in the archive; `bash scripts/unhalt.sh --project <name>` when the operator is ready.
6. On the old install: `bash scripts/remove-project.sh --project <name>`, or leave it halted until the operator is sure.

Do not copy `projects/<name>/` across by hand: its work files hold absolute paths, which the import rewrites, and nothing registers it. Do not run `create-project.sh` on the new install for it: that starts an empty project without the queue and history.
