# Pseudocron — Scheduling Without cron

Pseudocron drives the autonomous chain on hosts where cron is unavailable or
unwanted — containers, restricted shells, or a box where you don't want the
framework touching the system crontab. It is a small foreground Python loop
that fires the same wake jobs the crontab would, on the same tiers.

Use exactly one scheduler at a time. If cron is installed, pseudocron is
redundant; if you are testing pseudocron, remove the crontab first:

```bash
crontab -l > ~/crontab-backup.txt && crontab -r
```

Note that a fresh `install.sh` installs a crontab by default: pass
`--no-system-cron` when pseudocron is your scheduler. Over an existing
install, `install.sh --force` and `upgrade.sh` leave the crontab untouched
unless you pass `--wake-tier`, except that `upgrade.sh` puts a 3.12+ python3
folder first on the managed block's `PATH` line when the kanban cron jobs
would find an older one there. `upgrade.sh` always keeps `pseudocron.cfg` as
it is; `install.sh --force` keeps it too unless you pass `--wake-tier`.

## Setup

`install.sh` (or `scripts/install-pseudocron.sh`) puts three files in place:

- `pseudocron.cfg` — the job table: the crontab tier's jobs, with the two
  cleanup jobs hourly (see "Maintenance jobs" below)
- `pseudocron.env` — environment for dispatched jobs
- `scripts/pseudocron.py` — the loop

Every job runs on the scheduler's own environment, inherited from whatever
launched it, with `pseudocron.env`'s variables laid over it. The installed
file sets nothing, so the jobs get the launch environment unchanged; edit it
only for a value that environment lacks. **Literal values only — no `$VAR`
references.** The parser performs no shell expansion; a value like
`$HOME/pgai_agent_kanban` is passed through as a literal dollar-sign string.
The two that most often need setting, for a scheduler a system init starts:

```ini
HOME=/home/you
PATH=/home/you/.local/bin:/usr/local/bin:/usr/bin:/bin
```

Leave `PGAI_AGENT_KANBAN_ROOT_PATH` out of the file: the scheduler needs it in
its launch environment (see "Running" below), and the jobs inherit it from
there.

`HOME` is how the provider CLI finds its credential store (e.g. `~/.claude`
for OAuth); `PATH` must include wherever the provider CLI and your Python
live. API keys stay in the `secrets` file (chmod 600) — the wake scripts
source it per run; do not copy credentials into `pseudocron.env`.

## The ROOT-RELATIVE command contract

Commands in `pseudocron.cfg` are ROOT-RELATIVE. Each job's command is a
plain relative path starting from the kanban root — for example:

```
0 scripts/wake-batch.sh --agent=pm --sleep=0 >> logs/cron-pm.log 2>&1
```

No absolute paths. No `__KANBAN_ROOT__` placeholder. No `$VAR` expansion.
The command is the literal string the parser reads; `pseudocron.py` runs
it verbatim, and the paths inside it resolve because the loop launches
each job with `cwd` set to the resolved kanban root.

This is a runtime guarantee, not a config-time trick. `pseudocron.py`
resolves the root once at startup via `resolve_kanban_root()`
(`PGAI_AGENT_KANBAN_ROOT_PATH`) and then invokes every dispatched job as:

```python
subprocess.Popen(["bash", "-c", command], env=child_env, cwd=root)
```

Because `cwd=root` is applied to every fire, `scripts/wake-batch.sh` and
`logs/cron-pm.log` resolve against the current install location — not the
location where pseudocron was installed, and not the shell that launched
pseudocron. The install is relocation-safe: bind-mounting the root at a
different path inside a container, moving it to another disk, or renaming
the directory does not require touching `pseudocron.cfg`.

The literal-only cfg parser is preserved by design. If you need a value
expanded (a `HOME`, a `PATH`, a per-role model override), put it in
`pseudocron.env` where the env parser reads it as a key/value pair. Do
not try to `$VAR`-substitute inside cfg lines; the parser will pass the
dollar-sign literal through and the job will fail at run time.

Templates ship this form. `team/templates/install/pseudocron-{small,
medium,large}.cfg.example` all use ROOT-RELATIVE commands, and
`install-pseudocron.sh` writes the chosen tier template into
`$PGAI_AGENT_KANBAN_ROOT_PATH/pseudocron.cfg` — no placeholder
substitution step. When you author a new custom job by hand, write it in
the same form and it will inherit the same relocation guarantee.

### Migrating an existing absolute-path pseudocron.cfg

Earlier releases wrote `pseudocron.cfg` by substituting a
`__KANBAN_ROOT__` placeholder with the install-time absolute path,
freezing that host's directory layout into every command line. Those
cfgs still work in place — the parser is literal-only and pseudocron
executes whatever command string it reads — but they break the moment
the install moves. Bind-mounting the root at a new path in a container,
relocating the disk, or renaming the top-level directory leaves every
scheduled command pointing at the old, now-nonexistent path.

To migrate an existing absolute-path cfg to the relocation-safe
ROOT-RELATIVE form, regenerate it from the current tier template:

```bash
team/scripts/install-pseudocron.sh --wake-tier <small|medium|large> --yes
```

Passing `--wake-tier` explicitly over an existing `pseudocron.cfg` backs
the file up to `~/.pseudocron.cfg.before-install-<timestamp>.bak` and
rewrites it from the tier template (a file the rewrite would not change is
left alone):

- **Kept:** an opt-in line the template ships commented out and you
  enabled (the same text, or a job writing to the same `>> <log>`) stays
  enabled in its place. Your own jobs and comments are kept as written, in
  their order, after the template under
  `# --- Operator lines kept from the previous pseudocron.cfg ---`.
- **Replaced:** the wake lines and every other template line become the
  new tier's, in ROOT-RELATIVE form.
- **Dropped:** the old tier's kanban jobs (a script under `scripts/` that
  a shipped template schedules, or a `wake*.sh` dispatcher, absolute-path
  forms included) and the shipped templates' comments. The script lists
  each dropped job line in its output with the backup path.

A rerun with the same tier changes nothing, and `--dry-run` prints the
merged file and the lines it would drop. `pseudocron.env` is not touched —
operator customizations there are preserved.

A kept job of your own still carries its old absolute path. Rewrite each
one in `pseudocron.cfg` to the ROOT-RELATIVE form — drop the leading
absolute prefix that used to precede `scripts/` or `logs/`, and leave the
rest of the line intact.

## Maintenance jobs

Cleanup runs out of the box: every tier template ends with two active
cleanup lines under `MAINTENANCE JOBS`:

```
0 scripts/cleanup/cleanup.sh >> logs/cron-cleanup.log 2>&1
30 scripts/cleanup/cleanup_logs.sh >> logs/cron-cleanup-logs.log 2>&1
```

A job line has only a minute field, so each fires once an hour:

- **Minute 0, the full cleanup.** `cleanup.sh` with no `--project` runs
  once per project registered in `projects.cfg`. Its steps include the
  trivial-log purge, log retention, debug-log rotation and the temp purge.
- **Minute 30, the log cleanup.** `cleanup_logs.sh` prunes small stale
  agent logs, rotates `logs/cron-*.log` and `logs/pseudocron.log`, caps the
  batch-log count, then runs the temp purge.

Hourly is more often than the crontab tiers (a weekly full cleanup, a daily
log cleanup), and both scripts' headers call it safe: every step acts by age
or after a lock probe, so a run with nothing due removes nothing. Running
more often does not shorten any retention. What each run bounds, and what it
never touches, is in [disk-hygiene.md](disk-hygiene.md#log-bounds-on-a-pseudocron-host).

**To stop one, comment its line out.** `pseudocron.py` reads
`pseudocron.cfg` once, at startup, so restart it after any edit.

**A `pseudocron.cfg` written by an older template** carries both lines
commented out, and `upgrade.sh` never changes the file. On such a host no
cleanup runs until you act. Uncomment the two lines and restart pseudocron,
or regenerate the file from the tier template as "Migrating an existing
absolute-path pseudocron.cfg" above describes; your own jobs are kept.

## Running

`pseudocron.py` takes **no options**. It reads `pseudocron.cfg` and
`pseudocron.env` from the kanban root named by
`PGAI_AGENT_KANBAN_ROOT_PATH`, which is **required in the environment
pseudocron is launched from and has no default**: with it unset,
`pseudocron.py` exits 1 naming the variable. Setting it in
`pseudocron.env` is not enough — that file configures the jobs pseudocron
dispatches, and is found through the root, not the other way round.

```bash
export PGAI_AGENT_KANBAN_ROOT_PATH=/home/you/pgai_agent_kanban
python3 "$PGAI_AGENT_KANBAN_ROOT_PATH/scripts/pseudocron.py" >> "$PGAI_AGENT_KANBAN_ROOT_PATH/logs/pseudocron.log" 2>&1
```

It is a foreground process; wrap it in tmux, a container entrypoint, or
systemd. In tmux, use the session command `container-up.sh` runs in the
kanban container: the scheduler's output shows in the session's pane
(`tmux attach -t pseudocron`) and is appended to `logs/pseudocron.log`, and
the session ends with the scheduler's exit status. On a host, also pass the
variable into the session with `-e`, because a tmux server that is already
running does not see what you exported in your own shell:

```bash
tmux new -d -s pseudocron -e PGAI_AGENT_KANBAN_ROOT_PATH="$PGAI_AGENT_KANBAN_ROOT_PATH" \
  "bash -c 'python3 \"$PGAI_AGENT_KANBAN_ROOT_PATH/scripts/pseudocron.py\" 2>&1 \
    | { trap \"\" HUP; exec tee -a \"$PGAI_AGENT_KANBAN_ROOT_PATH/logs/pseudocron.log\"; }; \
    exit \"\${PIPESTATUS[0]}\"'"
```

On startup it prints two banner lines — `N jobs loaded` (the tier's job
count) and `N vars loaded` (the active lines in `pseudocron.env`). A fresh
install logs `0 vars loaded`, and that is not a fault: the installed file sets
nothing, and the jobs run on the scheduler's own environment. A fault shows as
an `ERROR pseudocron` line (an unresolved kanban root or a missing
`pseudocron.cfg`, and the scheduler exits) or as `0 jobs loaded` (nothing is
scheduled). Each minute a job is due, it then logs one
`<timestamp> fired (minute=NN): <command>` heartbeat line per job due that
minute.

A minimal systemd unit, for container/service deployments. Its
`Environment=` line is what supplies the required root:

```ini
[Unit]
Description=pgai-agent-kanban pseudocron
After=network.target

[Service]
Environment=PGAI_AGENT_KANBAN_ROOT_PATH=/home/you/pgai_agent_kanban
ExecStart=/usr/bin/python3 /home/you/pgai_agent_kanban/scripts/pseudocron.py
Restart=on-failure
User=you

[Install]
WantedBy=multi-user.target
```

## Verifying it is the sole driver

```bash
crontab -l                        # "no crontab" — nothing else is ticking
tail -f logs/pseudocron.log       # fired lines at the tier cadence
tail -f logs/cron-pm.log          # the jobs land in the same wake logs cron used
```

The wake logs are identical between schedulers by design — pseudocron
dispatches the same `wake-batch.sh` commands the crontab lines contain.

## Stopping

Send SIGINT/SIGTERM (Ctrl-C, `tmux kill-session -t pseudocron`, or
`systemctl stop`); it logs a shutdown line and exits cleanly. Jobs already
dispatched run to completion — the per-agent wake locks and the HALT file
behave exactly as under cron.
