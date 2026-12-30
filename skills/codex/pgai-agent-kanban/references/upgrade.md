# Upgrade, and the way back

Read this when: the operator wants a newer version of the kanban installed, an upgrade failed, or they want the previous version back.

`<root>` is the install root. `<checkout>` is the git clone of the kanban's source: `kanban.cfg` `[paths] dev_tree_path` names it when set, else the `PGAI_DEV_TREE_PATH` variable, else ask the operator. `<tag>` is the version to install, a git tag in that checkout.

## What an upgrade does

`upgrade.sh` replaces the kanban's own files under the root (scripts, role files, documents, templates) with those of a newer version, runs the migrations between the two versions, and stamps `VERSION` last.

- **Kept as they are:** `kanban.cfg`, `projects.cfg`, `secrets`, `shell-env`, `claude-env`, `pseudocron.cfg`, `pseudocron.env`, every `project.cfg`, every project `README.md`, and the work under `projects/`. A migration may add or change single keys in a `.cfg` file and prints a line for each file it changes.
- **Refreshed in each project:** the three intake templates (`bugs/templates/BUG-TEMPLATE.md`, `priority/templates/PRIORITY-TEMPLATE.md`, `requirements/templates/REQUIREMENTS-TEMPLATE.md`). A template that differs, an operator's edit included, is first kept beside itself as `<file>.<UTC timestamp>.bak` and then overwritten, with one line naming it.
- **Replaced:** every shipped file, including one that was edited by hand. This is why role files are never edited in place.
- **A backup is made first:** `~/pgai-kanban-backup-<timestamp>.tar.gz`, the root without `logs/` and `locks/`. It contains `secrets`, so do not copy it elsewhere or open it. The newest three are kept (`[install] upgrade_backups_keep`). It does not hold the provider's home (the agent files and skills deployed there).
- **It only moves forward.** Naming the installed version is refused; naming an older one is refused and points at the way back below.

## The upgrade

Do it only when no agent is working, because a task that is running reads the files being replaced. `upgrade.sh` does not wait for it: it names a running wake's project, task and pid in a warning and goes on, and it does not refuse when nothing is halted. So halt first and wait for quiet. A halt loses no work: each running task finishes, and the rest stays queued.

```bash
cd <root>
cat VERSION                                       # the installed version
bash scripts/halt-global.sh
bash scripts/provider-status.sh                   # repeat both until the whole install is quiet
bash scripts/release-locks.sh                     # ("the quiet test" in the main file)
bash scripts/dashboard/kill.sh                    # if a dashboard is up; it loses nothing
git -C <checkout> fetch --tags                    # network: on the operator's word
git -C <checkout> tag --sort=-v:refname           # newest first; choose <tag> with the operator
bash scripts/upgrade.sh <tag> --dev-tree <checkout> --force
cat VERSION                                       # now the new version
bash scripts/provider-status.sh
bash scripts/unhalt-global.sh
```

- Run the install's own `scripts/upgrade.sh`, as shown. It reads the tag from the checkout without changing what the checkout has checked out, so this is safe even when the checkout is also a project the kanban builds.
- `--force` replaces shipped files that were edited by hand without asking (the old copies are in the backup and are listed afterwards). The operator's word for the upgrade must cover that, so say it when you ask. It is needed by a caller with no terminal: without it the upgrade asks about every shipped item that differs from the new version, whole folders such as `scripts/` included, edited or not, so expect it to ask every time. With nobody to ask, those items are skipped, and the run stops before `VERSION` is stamped (`upgrade.partial-deposit`) and prints the same command with `--force`. `--force` also moves files the new version no longer ships into `retired/<timestamp>/` under the root.
- Without a version (`bash scripts/upgrade.sh --dev-tree <checkout> --force`) it installs whatever the checkout has checked out, and the same version again is allowed. Use that form only when the operator has put the checkout where they want it.
- Do not add `--add-claude-agents`, `--add-claude-skills` or the `codex` pair unasked. Without them the provider's home is left alone, and each agent file or skill there that is missing or differs is reported by name with the command that refreshes it. With them, the agent files and skills of the same name in the provider's home are overwritten, the operator's own edits included, and the backup above does not hold that folder. So upgrade without them, show the operator what was reported (`install-agents.sh --list` and `install-skills.sh --list` show the same per file), and refresh on their word: `install-agents.sh --provider <provider>` and `install-skills.sh --provider <provider>` leave an edited file alone and exit 3, and `--force` overwrites it. Agents keep running on out-of-date agent files meanwhile, so do ask.
- Add `--wake-tier <tier>` only to change the schedule. Without it the crontab is left alone.
- If a HALT was already in place before you started, leave it: remove only the stop you set.

When it worked, the output ends with a summary and a line `upgraded <old> -> <new> (from tag <tag>)`. Tell the operator:

- the `Backup tarball:` path;
- the `Overwritten:` line (every installed file that differed from the new version and was replaced, hand-edited ones among them, so a long list is normal; it is in `logs/upgrade-<timestamp>-overwritten.txt` and the old copies are in the backup);
- the `Retired:` and `Orphans:` lines;
- any agent file, skill or project README template reported as different, with the command printed for it;
- the `Container images:` line, when the install runs in a container.

Then read the log of the first wake (`logs/cron-pm.log`). The settings files are kept as they were, so a value the new version refuses shows up there with its remedy. Until it is fixed it can stop every wake, or keep one project off: look in `why.sh` for a project that reads disabled and should not (`enabled=True` in `projects.cfg` is refused; write `true`). A refused `[hooks]` switch does not show there: it first shows in a release, and can halt it (`references/housekeeping.md`, "Settings and which one wins").

## When it stops

| It prints | Meaning | Do |
|---|---|---|
| `dev_tree_path not configured.` | No checkout was named. | Pass `--dev-tree <checkout>`. |
| Refused: the target is the installed version | An upgrade only moves forward. | Nothing to upgrade. To redeploy agent files or skills: `install-agents.sh`, `install-skills.sh`. |
| Refused: the target is older | As above. | "Going back" below. |
| `upgrade.partial-deposit` | Shipped items that differ from the new version were skipped: there was no terminal and no `--force`, or somebody answered no. It does not mean that a file was edited here. Items the install did not have may have been added. `VERSION` is unchanged and no migration ran. | Stay halted. Show the operator the printed command, which carries `--force`; run it on their word. |
| A migration failed | `VERSION` still names the old version. | Fix the cause it names and run the same command again. |
| `upgrade.cron-python-too-old` | The `python3` the cron jobs would run is older than 3.12. | Apply the fix it prints and run the same command again. |
| A manual-bootstrap instruction (copy the checkout's `upgrade.sh` over the installed one, then retry) | The installed upgrader is too old to hand over to the new one. | Do exactly what it prints. |
| `Your pre-upgrade backup is at: ...` and `Restore with: tar -xzf ...` | The run stopped after the deposit started, so files may have been replaced. A run refused before the deposit (the same or an older version) changed nothing: it removes its backup instead and says so in one line. | Go by the error above them. `upgrade.partial-deposit`: finish it as its row says. Restore ("Going back" below) only when files were replaced and the upgrade cannot be finished. |

Stay halted until the upgrade has either finished or been undone.

## Going back

Two ways, for two situations. Both are done halted, with no agent running, and on the operator's word.

**The upgrade replaced files and cannot be finished, or just finished and is unwanted, and nothing has run since.** Restore the backup. The failure message prints the exact command; its form is:

```bash
tar -xzf <backup tarball> -C <parent directory of the root>
```

This puts every backed-up file back as it was. It is only right while the kanban is still halted from the upgrade: once agents have worked, the backup's project state is older than the truth.

**The new version has been running and the operator wants the previous one.** Lay the older version's code over the root from the checkout, keeping settings, projects and schedule:

```bash
cd <checkout>
PGAI_AGENT_KANBAN_ROOT_PATH=<root> ./install.sh <older tag> --force
```

- `install.sh` makes no backup. Have the operator copy the root first (it holds `secrets`, so the copy stays on the machine).
- Files that only the newer version shipped are moved to `retired/<timestamp>/` under the root, not deleted. The wake schedule is kept unless `--wake-tier` is given.
- The provider's home is not touched, so it keeps the newer version's agent files and skills. To make them match, pass the `--add-claude-agents`, `--add-claude-skills` or `codex` options the operator installs with, on their word: they overwrite as described above.
- Keys that the newer version's migrations added to the `.cfg` files stay there; tell the operator so.
- A container install: rebuild the images from the older version before the container is started again.

After either: `cat VERSION`, `bash scripts/provider-status.sh`, then unhalt and watch `bash scripts/why.sh` for one wake.

## A container install

Stop the container first (`bash scripts/container-down.sh`, which waits for running agents), run the upgrade on the host as above, rebuild the images with the command the `Container images:` line prints, then start the container again (`references/provider-model-container.md`).
