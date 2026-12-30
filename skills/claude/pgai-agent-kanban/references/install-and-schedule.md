# Install, schedule, dashboard

Read this when: installing for the first time; `provider-status.sh` shows no running scheduler; agent files or the skill are missing from the provider's home; the operator wants a faster or slower schedule; a wake must be fired by hand; someone asks for the dashboard or the REST API.

`<root>` is the install root, `<checkout>` the git clone of the kanban's source, `<tier>` one of `small`, `medium`, `large`.

## Before installing

The agents run unattended with the provider's permission prompts off. Install only on a machine where that is acceptable: a development box, a VPS or a container, never a production server, and with credentials that reach only what the projects need. Say this to the operator once before a first install, and say what it costs: from the moment a schedule is installed, every wake that finds work starts a provider session and spends the operator's provider usage, with nobody watching.

Needed on the machine: Python 3.12 or newer first on `PATH`, git, bash, curl, cron (or use the bundled scheduler below), tmux 3.1 or newer for the dashboard, and the provider's CLI installed and signed in by the operator (`claude`, run once and logged in; or `codex login`).

## First install

The clone and the package install use the network, so run them on the operator's word. `<repo-url>` comes from the operator.

```bash
git clone <repo-url> <checkout>
cd <checkout>
pip install -r requirements.txt --break-system-packages    # leave the flag off inside a virtualenv
./install.sh --add-claude-agents --add-claude-skills --wake-tier small
```

- The root is `~/pgai_agent_kanban`, or the directory `PGAI_AGENT_KANBAN_ROOT_PATH` names when it is exported.
- For Codex use `--add-codex-agents --add-codex-skills` (both pairs may be given). These options write agent files and skills into the provider's own home and replace files of the same name there, so on a machine whose provider home is already in use, ask first. Without them nothing is written there; `install-agents.sh` and `install-skills.sh` do it later.
- `--dry-run` shows what would be laid down. `./install.sh <tag>` installs that version instead of what the checkout has checked out.
- A directory that already holds `kanban.cfg`, `VERSION` or `scripts/` is refused. That is an existing install: use `references/upgrade.md`, not `--force`.
- `install.files-left-in-place` (exit 1): the folder already held files that differ from the shipped ones, and there was no terminal to ask. No `VERSION` is written and the install is not finished. The printed command finishes it with `--force`, which overwrites those files: show the operator the list first.
- `--no-system-cron` (or `--wake-tier none`) installs no crontab. Use it when the bundled scheduler or a container will drive the root.

When it worked:

```bash
cd <root>
cat VERSION                       # the version installed
bash scripts/provider-status.sh   # exit 0; the scheduler: line reads "scheduler: crontab"
```

The installer creates `kanban.cfg`, `shell-env` and `claude-env`. It does not create `secrets` (the operator copies `secrets_example` to `secrets`, mode 600, only for API-key use) and `projects.cfg` appears with the first project. The install's closing "Next steps" name older wake commands; to fire a wake by hand use `wake-now.sh` below.

Next: add a project (`references/new-project.md`), then file a requirement.

## The schedule

One scheduler per root. Check which one is in force:

```bash
bash scripts/provider-status.sh     # the scheduler: line (a note: line may follow it)
```

| The line reads | Means |
|---|---|
| `scheduler: crontab` | A crontab job runs a script under `<root>/scripts/`. Live. |
| `scheduler: bundled scheduler, running (pid N)` | The bundled scheduler drives the root. Live. |
| `scheduler: bundled scheduler, not running` | Nothing fires. This is what an install without a crontab shows, because every install carries the bundled scheduler's settings file whether or not it is used. |
| `scheduler: none configured` | Nothing fires, and the bundled scheduler's settings file is absent too. |

For either of the last two, `why.sh` says of waiting work that no wake fires on its own, and prints the commands that start one. The normal fix is the crontab below; start the bundled scheduler only where cron is not available. First rule out two cases in which both scripts can read so while wakes do fire, and never add a second schedule on top:

- The kanban runs in a container, whose scheduler may not be visible from the host. `bash scripts/container-status.sh` settles it: exit 0 means a live scheduler.
- A crontab line written by hand does not hold the unbroken text `<root>/scripts/`: `cd <root> && bash scripts/...`, or a quote that closes before `/scripts/` (`"<root>"/scripts/...`). It fires but is not recognized here. Quotes around the whole path are fine. `crontab -l` settles it.

**Cron** (the usual choice):

```bash
bash scripts/install-crontab.sh --wake-tier <tier> --dry-run   # show the lines
bash scripts/install-crontab.sh --wake-tier <tier> --yes       # install or change the tier
```

`small` fires each role every 5 minutes, `medium` every 2, `large` every minute. Only the kanban's own lines in the crontab are rewritten, after a backup of the crontab; other lines stay. Without `--yes` it asks, and with no terminal it exits 2 instead of asking. Changing the tier later is the same command; a run that changes no line says the crontab is unchanged and writes no backup. A smaller tier costs less idle load; a larger one hands work from role to role faster.

**The bundled scheduler** (a machine without cron, or a container):

```bash
bash scripts/install-pseudocron.sh --wake-tier <tier> --yes    # writes pseudocron.cfg and pseudocron.env; starts nothing
```

Starting it is a long-running process the operator supervises: `PGAI_AGENT_KANBAN_ROOT_PATH=<root> python3 <root>/scripts/pseudocron.py >> <root>/logs/pseudocron.log 2>&1`. A second start for the same root exits 3 (`pseudocron.already_running`). It runs in the foreground, and nothing starts it again after a reboot: the `scheduler:` line then reads `not running`, and queued work waits.

To have it start at boot, read `docs/pseudocron.md` in the checkout, "Running". It prints a minimal systemd unit and a tmux command; the kanban installs neither. The unit needs the root in its `Environment=` line, the user who owns the install, and a `python3` of 3.12 or newer in `ExecStart=`. Installing it is the operator's step. The scheduler is then started that way only, never by hand as well. Before such a service is stopped or restarted, halt and wait for the quiet test (main file).

**One wake by hand**, to test a new install or to avoid waiting:

```bash
bash scripts/wake-now.sh --agent pm     # pm, coder, cm, writer, tester or overwatch; --bg returns at once
bash scripts/wake-now.sh --all          # pm, coder, cm, writer and tester, in the background
```

A wake that finds work starts a provider session and spends tokens, so fire one only when the operator wants work to start.

**Nothing happens after intake on a new install.** Read `why.sh --project <name>`. If it says that no scheduler is set up or running, go by the table above. If it reads `none needed`, a schedule was found: read `logs/cron-pm.log` for the last firing.

## Agent files and skills in the provider's home

Each role runs through an agent file in the provider's home, and this skill lives there too. When a wake log says an agent is not found, or the operator's assistant has no kanban skill, they were never deployed or the provider was changed:

```bash
bash scripts/install-agents.sh --list                 # new, same or changed, per file
bash scripts/install-agents.sh --provider claude      # claude, codex or all
bash scripts/install-skills.sh --list
bash scripts/install-skills.sh --provider claude
```

A file the operator changed in the provider's home is left alone and the run exits 3; `--force` overwrites it, so ask first. A skill is never removed from the provider's home. An agent file is removed in one case: an earlier deploy put it there and the kanban no longer ships it.

## The dashboard

The dashboard is a tmux session and needs the operator's own terminal:

```bash
bash scripts/dashboard/create.sh    # build it and attach
bash scripts/dashboard/attach.sh    # attach again
bash scripts/dashboard/detach.sh    # leave it running
bash scripts/dashboard/kill.sh      # remove it; no kanban state is lost
```

When you need the same facts without a terminal, use `kanban-status.sh --project <name>` and `why.sh --details`. The board's colors are in the main file under "Words": a purple item waits on the operator, a red one is blocked. `docs/dashboard.md` on the root names every window.

## The REST API

```bash
bash scripts/api-server.sh start     # also: status, stop
```

`start` exits 0 once the server holds its port, or after 15 seconds with `still starting` (then run `status`); exit 1 means it did not start. The installer does not start it and it has no authentication. `kanban.cfg` `[api]` decides who reaches it: `host` (`127.0.0.1` as shipped), `localhost_only` (`true` as shipped), `allowed_origins`, `port`. Do not widen these unasked. `docs/operator-api.md` on the root lists the endpoints.
