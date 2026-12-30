# Docker Workspace

Running pgai-agent-kanban in a container is running it in a **workspace**: the
right tools, the right environment, and a login shell sitting in the kanban root.
Nothing more. The container does not run a scheduler as PID 1 and does not
dispatch startup "modes." You start the container, you land in a shell, and from
there you drive the kanban with the same commands you would use on a host.

That is the interactive path, and the kanban stops when you leave the shell.
To run the kanban detached in one named container instead, with its scheduler
started for you and a soft stop, see
[Run the kanban in a container](#run-the-kanban-in-a-container).

**[The board-up path](#the-board-up-path) below is the whole procedure, in
order, from an empty machine to a running board.** Every step is a command with
a stated expected result. Follow it top to bottom; the reference sections after
it explain the choices each step glosses over.

This document lives in the repository checkout and is not copied into an
installed kanban root — see [Where this document lives](#where-this-document-lives)
for why, and for what it owns versus what `HOW_TO.md` owns.

If you are new to the kanban, read [README.md](../README.md) and
[HOW_TO.md](../HOW_TO.md) first. This document assumes you know what the kanban is
and how a release moves through the pipeline; it covers the container path only.

The four moving parts, in the order you do them:

1. **Build** an image with `scripts/container-build.sh <flavor>` from the
   installed root, which builds it from your checkout with the pinned CLI
   versions; before an install exists, board-up step 3 builds from the checkout
   itself.
2. **Populate the volume** on the host with `install.sh --no-system-cron`. The
   container refuses to start against anything else.
3. **Launch** an interactive workspace shell with `container-shell.sh`, naming
   the image you built.
4. **Start pseudocron and the dashboard yourself**, inside that shell, exactly as
   on a host — and start exactly one scheduler, because the host crontab and an
   in-container scheduler would be two heartbeats on one board.

---

## The board-up path

Nine steps, in order, on a machine that has nothing but a container engine, git,
a shell, and `python3` 3.12 or newer — `install.sh`, the image build and the
container scripts all run Python on the host. Each step states what to run and
what you should see. Nothing here assumes a variable you exported earlier in
some other terminal, a file you happened to create, or a directory that already
exists: every step either creates what it needs or names it explicitly.

**Under docker, your host user id must equal the image's.** The images run as
the `kanban` user, and docker maps no ids, so a host user whose id differs from
the image's cannot reach the mounted kanban root: the container refuses to start
with `entrypoint.kanban_root_access_denied`, naming both ids. Under docker the
build therefore uses your host user's id (`id -u`) by itself — in step 3 and in
every rebuild through `scripts/container-build.sh`, `container-up.sh` or
`container-shell.sh` — so the image fits the user who builds it; `--uid N` is
for building for another user. Under podman (`[docker] docker_exe = podman`,
see [Podman](#podman)) the image keeps uid 1000 and the launcher maps your host
user onto it. Check yours on the host:

```bash
id -u
```

`0` means you are root, and no image is built for root (`--uid 0` is refused):
create an ordinary user and run every step below as that user, from a checkout
it can read.

Two paths appear throughout, and they are different directories on purpose:

- **The checkout** — where you cloned this repository. It holds `docker/`,
  `install.sh`, and this document. Steps 1 through 5 run here, on the host.
- **The kanban root** — the directory `install.sh` populates, which becomes the
  container's volume. Steps 6 through 9 run against it, most of them inside the
  container.

### Step 1 — Clone the repository (host)

<!-- doc-lint: skip — clones from an operator-supplied remote into a new directory; the harness has no remote to clone and must not create host directories -->
```bash
git clone <repo-url> ~/develop/pgai-agent-kanban
cd ~/develop/pgai-agent-kanban
```

Expected: a checkout containing `install.sh` at its top level and a `docker/`
directory beside it. Everything in steps 2 through 5 runs from this directory,
which is what "the repository root" means everywhere below.

### Step 2 — Confirm a container engine answers (host)

<!-- doc-lint: skip — probes the operator's real container engine; the harness has no engine installed and a missing engine is not a documentation failure -->
```bash
docker version
```

Expected: client and server version blocks. If the server block is missing or
the command errors, the engine daemon is not running — fix that before going
further, because steps 3 and 6 both need it. On a podman host run `podman
version` instead, and see [Podman](#podman) for the one configuration line that
points the launcher at it.

### Step 3 — Build an image (host, repository root)

<!-- doc-lint: skip — image build requires a running Docker/podman daemon and the full source tree as build context; the harness cannot establish a daemon -->
```bash
docker/build.sh debian
```

Expected: a `build.sh: building flavor=debian …` line, then this warning,
because the kanban root is not exported until step 4:

```text
docker-use log: WARNING: PGAI_AGENT_KANBAN_ROOT_PATH is unset, so this run continues without a docker-use record. Fix: …
```

The build runs the same; it only leaves no line in the
[docker-use log](#the-docker-use-log). After it come the engine's own build
output and a closing `build.sh: built debian as pgai-kanban:debian
pgai-kanban:latest` line. Those two tags are what the later steps run: step 6
names `pgai-kanban:latest`, and so does `container-up.sh` by default. The
Debian flavor is the right default; see [Choosing a flavor](#choosing-a-flavor)
if you have a RHEL-lineage constraint, and [Build](#build) for the other
flavors and the script's options.

Under docker the build gives the image's user your host user's id; add
`--uid N` only to build for another user. Run it as an ordinary user, never as
root (see the prerequisite above).

Running the command from your own shell is the whole authorization it needs.
Only inside an agent wake does it print one `SKIPPED` line and exit `0` having
built nothing. The script loads the pinned CLI versions from
`docker/cli-versions.env` itself, so there is nothing to source first.

Once step 5 has populated the kanban root, build with
`scripts/container-build.sh` from that root instead; see [Build](#build).

### Step 4 — Choose the kanban root and export it (host)

<!-- doc-lint: skip — exports a site-specific path into the operator's own shell; the harness runs each fenced block in its own shell, where the export cannot persist to the next one -->
```bash
export PGAI_AGENT_KANBAN_ROOT_PATH="$HOME/pgai_agent_kanban"
```

Expected: no output. This one variable is the whole configuration of the
container path: it is the directory the next step populates, the directory the
launcher bind-mounts, and the directory the container's shell starts in. Put it
in your shell profile if you intend to come back to this workspace.

The directory does not have to exist yet — step 5 creates it.

### Step 5 — Populate the kanban root (host, repository root)

<!-- doc-lint: skip — install narrative requires a real target directory and a source tree; runs against site-specific host paths the harness cannot supply -->
```bash
./install.sh --no-system-cron --add-claude-agents
```

Expected: a stream of `[install] Installed: …` lines, ending in
`[install] Installation complete!` and a numbered **Next steps** block naming
your kanban root. Afterwards `$PGAI_AGENT_KANBAN_ROOT_PATH/scripts/pseudocron.py`
exists — that file is exactly what the container's entrypoint looks for to tell
an install from a raw checkout.

Both flags matter for the container path, for different reasons:

- `--no-system-cron` leaves the host crontab untouched — no writes, no probes —
  while still installing the pseudocron config the container will run. That is
  the whole point: the scheduler config lands on the volume and the host does
  not start ticking behind your back. See
  [One heartbeat](#one-heartbeat-pseudocron-in-the-container).
- `--add-claude-agents` writes the provider agent wrappers to `~/.claude/agents/`
  **on the host**. There is no in-container installer, and the launcher mounts
  your host `$HOME` — so the wrappers the agents run inside the container are
  the ones this flag put in your host home. Omit it and the container comes up
  fine and the agents have nothing to run. Use `--add-codex-agents` instead, or
  as well, if you drive the kanban with Codex.

`install.sh` is the fresh-install path only. To move an existing kanban root to
a newer version, run `upgrade.sh` against it on the host instead; the mounted
install updates in place.

### Step 6 — Launch the workspace shell (host)

<!-- doc-lint: skip — launching a container requires a built image and a running container engine; the harness has neither -->
```bash
team/scripts/container-shell.sh --image-tag pgai-kanban:latest
```

Expected: one resolution line on stderr, then the container's own prompt, with
the working directory already set to your kanban root:

```
container-shell.sh: started a temporary container (container 'pgai-kanban' is absent): engine=docker image=pgai-kanban:latest kanban_root=/home/you/pgai_agent_kanban home=/home/you
[pgai-kanban pgai_agent_kanban]$
```

Read that line before you type anything else. It names the engine, the image,
the volume and the home the container is about to use, and it is the cheapest
way to confirm you are about to run the ones you meant. The prompt — the
container's name in blue, the directory in purple — is how you tell this shell
from a host one; see [The container prompt](#the-container-prompt).

This step starts a temporary container because no detached kanban container
is running. When `container-up.sh` has one up, `container-shell.sh` opens its
shell in that container instead; see
[Open a shell in it](#open-a-shell-in-it).

With no `--image-tag` the launcher runs `kanban.cfg [docker] image`, else
`pgai-kanban:latest`, the tag step 3 built; naming it, as here, makes the
resolution line easy to check. Name `pgai-kanban:<flavor>` to run one flavor in
particular. `--image-tag` takes a kanban image built by `docker/build.sh` (or
`scripts/container-build.sh`), never a base image such as the one a flavor's
Dockerfile builds `FROM`: an image whose configured entrypoint is not
`/entrypoint.sh` is refused with exit `1` before anything starts
(`container_shell.not_kanban_image`, `container_up.not_kanban_image` from
`container-up.sh`), and the remedy builds the flavor built on that base (else
the first declared flavor) and starts it with
`scripts/container-up.sh --flavor FLAVOR --build`.

That invocation is the checkout's copy of the launcher. `install.sh` also
installs it into the kanban root, so from anywhere on the host this equivalent
works and needs no checkout:

<!-- doc-lint: skip — launching a container requires a built image and a running container engine; the harness has neither -->
```bash
"$PGAI_AGENT_KANBAN_ROOT_PATH/scripts/container-shell.sh" --image-tag pgai-kanban:latest
```

Those are the same script at two paths — `team/scripts/…` is the checkout
layout, `scripts/…` is the install layout. If the command instead prints a
refusal naming a missing path or a raw repository checkout, read
[The mount contract](#the-mount-contract-from-the-operators-side); each refusal
names its own remedy, and every one of them is fixed on the host, not in the
container.

**Everything from here runs inside that container shell.**

### Step 7 — Start exactly one scheduler (in the container)

<!-- doc-lint: skip — starts a real scheduler process inside a running container with a live tmux server; cannot run verbatim in the harness -->
```bash
tmux new -d -s pseudocron \
  "bash -c 'python3 \"$PGAI_AGENT_KANBAN_ROOT_PATH/scripts/pseudocron.py\" 2>&1 \
    | { trap \"\" HUP; exec tee -a \"$PGAI_AGENT_KANBAN_ROOT_PATH/logs/pseudocron.log\"; }; \
    exit \"\${PIPESTATUS[0]}\"'"
```

Expected: no output, and a detached tmux session named `pseudocron` now running
the scheduler. This is the command `container-up.sh` runs. The scheduler's
output goes to the session's pane — `tmux attach -t pseudocron` shows each line
as it is written, `Ctrl-b d` detaches — and is appended to
`logs/pseudocron.log`. The session ends with the scheduler's own exit status.

One session, one process, one heartbeat — the rule this step
exists to protect is in
[One heartbeat](#one-heartbeat-pseudocron-in-the-container), and it is the one
rule on the container path with no equivalent on a host.

The kanban root is already the working directory and
`PGAI_AGENT_KANBAN_ROOT_PATH` is already exported inside this shell; the
entrypoint did both before handing it to you. There is nothing to source first.
(`install.sh` writes a `shell-env` exporting the install's root; every kanban
script sources it itself, and the variable already exported here wins.)

### Step 8 — Confirm the heartbeat (in the container)

<!-- doc-lint: skip — tails a live scheduler log inside a running container; the log exists only once pseudocron is running -->
```bash
tail -f "$PGAI_AGENT_KANBAN_ROOT_PATH/logs/pseudocron.log"
```

Expected: two startup banner lines, `pseudocron starting: N jobs loaded from …`
and `pseudocron starting: N vars loaded from …`, then, each minute a job is
due, one `fired (minute=NN): <command>` line per job due that minute.

`vars loaded` counts the active lines in `pseudocron.env`, and a fresh install
logs `0`: the installed file sets nothing, and the jobs run on the scheduler's
own environment, which here is the container shell's. That is healthy. Four
readings of the output do mean the board will not move:

- **An `ERROR pseudocron` line** — the scheduler could not resolve the kanban
  root or find `pseudocron.cfg`, and exited.
- **A `pseudocron.already_running` or `pseudocron.lock_unavailable` error** —
  the scheduler's start was refused before it loaded anything:
  `already_running` (exit 3) when another scheduler already holds this root's
  lock, `lock_unavailable` (exit 1) when the lock could not be taken at all.
  Each error carries its own remedy.
- **`0 jobs loaded`** — `pseudocron.cfg` schedules nothing, so nothing fires.
- **The same `fired` line twice in one minute** — you have two heartbeats. Stop
  the second scheduler; see [One heartbeat](#one-heartbeat-pseudocron-in-the-container).

`Ctrl-c` stops the tail. It does not stop the scheduler — that is running in its
own tmux session.

### Step 9 — Bring the board up (in the container)

<!-- doc-lint: skip — builds and attaches a tmux session; requires a live tmux server and an interactive terminal the harness does not provide -->
```bash
scripts/dashboard/create.sh
```

Expected: the tmux dashboard builds and attaches, showing window 0 — header
across the top, per-project progress, a live log tail, and a queues column on
the right. `Ctrl-b d` detaches without stopping it; `scripts/dashboard/attach.sh`
re-attaches.

The board is now up and the scheduler is ticking. A fresh install has no
projects registered yet, so the queues render empty until you create one —
that is `HOW_TO.md`'s territory, and the commands are identical inside the
container and on a host.

Window 1 (`operator`) is the window to live in when the container shell is your
only terminal: it carries the whole board plus an interactive shell at the
bottom. See [dashboard.md](dashboard.md) for the window-by-window tour.

---

## Run the kanban in a container

The board-up path gives you an interactive shell, and the kanban stops when you
exit it. Three scripts instead run the kanban **detached**, in one named
container, with its scheduler started inside it:

| Script | What it does |
|---|---|
| `container-up.sh` | Runs a kanban image detached, as the container `pgai-kanban` (with `--build`, building the image first when it is missing); starts one scheduler inside it; confirms the scheduler's first heartbeat. |
| `container-status.sh` | Prints one status block (or JSON). Reads only. |
| `container-down.sh` | Soft stop: stops the scheduler, waits for running agents to finish, then stops and removes the container. |

`install.sh` puts them under the kanban root's `scripts/`; a checkout has the
same scripts under `team/scripts/`. The commands below use the installed paths
and assume board-up steps 1 to 5 are done: a kanban root populated by
`install.sh --no-system-cron`, and an image built in step 3 or with
`scripts/container-build.sh` (or let `container-up.sh --build` build it).
All three run on the host and act on the kanban root they resolve: an exported
`PGAI_AGENT_KANBAN_ROOT_PATH` when you have one, else the install they live in,
found through its own `shell-env`. That root is the one the container mounts.

A container belongs to the kanban root it was started for, which its
`PGAI_AGENT_KANBAN_ROOT_PATH` names. When the container of that name was started
for another install's root, `container-up.sh`, `container-down.sh`,
`container-shell.sh` and `container-status.sh` leave it as it is: each exits `1`
(`container_up.container_of_another_root`, and the same key under each script's
own prefix), naming that root, and the remedy is a container name of this
install's own, `[docker] container_name` in this root's `kanban.cfg` or
`--name`. A root reached through a symlink is the same root. A container that
names no root, or a root that is not on the host, is handled as before.
`container-shell.sh --new` does not look at the named container.

This path replaces steps 6 to 9. Do not also start a scheduler by hand; see
[One scheduler, one heartbeat](#one-scheduler-one-heartbeat) below.

### Cron or the container, never both

The host and the container are two ways to run one kanban, and exactly one runs
at a time: the host runs on cron, the container on pseudocron. `container-up.sh`
enforces that at start. **It refuses, with exit `1` and before any engine call,
while your crontab carries a wake line of this kanban root**: a job line that
runs `<root>/scripts/wake-batch.sh`, `<root>/scripts/wake.sh` or
`<root>/scripts/wake-now.sh`, the root being the one `container-up.sh` acts on.
The root counts written out, through a symlink, or as cron's shell expands it:
`$NAME` or `${NAME}` takes the value of the crontab's own `NAME=` line above
the job (the `$PGAI_AGENT_KANBAN_ROOT_PATH` form of `docs/OPERATIONS.md`), and
`$HOME` or a leading `~` your home folder. Quotes count as the shell reads
them, around the whole path or around the root alone (`"<root>"/scripts/wake-batch.sh`).
A line that changes into the root first counts too: `cd <root> && bash
scripts/wake-batch.sh` or `cd <root>; ./scripts/wake.sh`, with no other `cd`
between. A name the crontab does not assign above the line does not count.
Another kanban root's wake lines do not count, and neither do comments,
including a commented-out wake line, nor a relative `scripts/wake-batch.sh`
with no `cd` into the root before it. There is no override flag.

The refusal (error key `container_up.host_cron_wake_lines`) counts the wake
lines without printing them, because a crontab line can carry environment
assignments. Its remedy is a command of this shape, with your home directory
and kanban root filled in:

```
crontab -l > /home/you/crontab-before-container-up.bak && crontab -l | grep -Ev '^[[:space:]]*[@*[:digit:]].*([^/[:alnum:]._-](/home/you/pgai_agent_kanban)/scripts/(cleanup/cleanup\.sh|cleanup/cleanup_logs\.sh|overwatch-sweep\.sh|wake-batch\.sh|wake-now\.sh|wake\.sh)([^/[:alnum:]._-]|$)|[^/[:alnum:]._-]cd[[:space:]]+(/home/you/pgai_agent_kanban)[[:space:]]*(&&|;)(.*[^/[:alnum:]._-])?(\./)?scripts/(cleanup/cleanup\.sh|cleanup/cleanup_logs\.sh|overwatch-sweep\.sh|wake-batch\.sh|wake-now\.sh|wake\.sh)([^/[:alnum:]._-]|$))' | crontab -
```

It saves your crontab to `~/crontab-before-container-up.bak`, then reinstalls
it without this root's kanban job lines: its wake, `scripts/overwatch-sweep.sh`,
`scripts/cleanup/cleanup.sh` and `scripts/cleanup/cleanup_logs.sh` jobs, which
the container's pseudocron runs instead. Another kanban root's lines and every
other line are kept. When a crontab line reaches the root through another
spelling, a symlink or a variable say, the pattern names that spelling too.
A variable that another kanban root's lines also use under the same name
gives both roots' lines the same text, which `grep` cannot tell apart: the
pattern leaves those lines, `container-up.sh` refuses again, and you delete
them by hand with `crontab -e`. Run
`container-up.sh` again afterwards. A plain
`upgrade.sh` run does not put the lines back: without `--wake-tier` it changes
the crontab only to repair its `PATH` line. Only `upgrade.sh --wake-tier small`,
`medium` or `large`, or `install-crontab.sh`, reinstalls them. A kanban root
installed with `--no-system-cron` (step 5) leaves the crontab untouched, so
there is usually nothing to remove.

The check runs only when the container starts. The host side never looks for a
running container. If wake lines come back while the container runs,
`container-status.sh` reports them as an `ERROR` line, and nothing else does.

### Operator-only

`container-up.sh` and `container-down.sh` start and stop containers, and they
run when you type them: running one from your own shell is the authorization.
Inside an agent wake each prints one `SKIPPED` line and exits `0` having
touched nothing.

`container-status.sh` reads and never changes anything, so it runs anywhere,
inside an agent wake included.

### Bring it up

<!-- doc-lint: skip — starts a detached container and its scheduler; requires a built image and a running container engine the harness does not have -->
```bash
"$PGAI_AGENT_KANBAN_ROOT_PATH/scripts/container-up.sh"
```

In order, it:

1. Checks your crontab for this kanban root's wake lines, as above.
2. Resolves the container name (`[docker] container_name`, default
   `pgai-kanban`, or `--name`) and the image (`[docker] image`, default
   `pgai-kanban:latest`, `--image-tag`, or `--flavor FLAVOR` for
   `pgai-kanban:FLAVOR`). **Without `--build` it never builds or pulls.** A
   missing image is refused with exit `1` (`container_up.image_missing`), and
   for `pgai-kanban:latest` or `pgai-kanban:FLAVOR` the remedy is the same
   command with `--build`. `--build` first builds a missing `pgai-kanban` image
   with `scripts/container-build.sh`, and `--rebuild` builds it even when
   present; a failed build stops before the run. The build reads its checkout
   from `PGAI_DEV_TREE_PATH`, else `kanban.cfg [paths] dev_tree_path`, and is
   refused (`container_build.no_checkout`) when neither names one. Neither ever builds or pulls
   an image that is not a `pgai-kanban` name: that is refused
   (`container_up.image_not_buildable`). An image that is not a kanban image
   (its entrypoint is not `/entrypoint.sh`) is refused before the run
   (`container_up.not_kanban_image`).
3. Runs the image detached under that name (`run -d -i -t --init`), with the
   same mounts and environment as `container-shell.sh`: `$HOME`, the kanban
   root and the kanban's temp root at matching paths (see
   [The three standard mounts](#the-three-standard-mounts)), plus any `--mount`
   you add. `-i -t` keeps the
   entrypoint's login shell waiting instead of exiting. `--init` gives the
   container a reaping PID 1 (see [PID 1 must reap](#pid-1-must-reap)).
4. Starts exactly one scheduler inside it: the tmux session `pseudocron` running
   `scripts/pseudocron.py`, its output shown in the session's pane and appended
   to `logs/pseudocron.log`. That is the same command as step 7.
5. Waits for the scheduler's first heartbeat, a `fired (minute=NN)` line written
   after the start, for up to `--heartbeat-timeout` seconds (default `120`).
   Every scheduler of the root writes to that log, so it checks both: the
   heartbeat counts only while a scheduler of this root runs inside the
   container. pseudocron fires on the minute, so a healthy scheduler beats
   within about a minute.

Expected: a first line naming the engine, container, image and kanban root, and
a last line of the form
`container-up.sh: heartbeat confirmed at <time>; container 'pgai-kanban' is up`.

It is safe to run again. What it does depends on what it finds:

| Found | What `container-up.sh` does |
|---|---|
| No container of that name | Creates it and starts the scheduler. |
| A stopped container of that name | Removes it, recreates it, starts the scheduler. |
| A container of that name started for another install's root | Refuses (`container_up.container_of_another_root`) and leaves it as it is. |
| Running, with no scheduler | Starts the scheduler, unless the container's image is not a kanban image: that is refused (`container_up.not_kanban_image`), and the remedy brings the container down first. A `pseudocron` tmux session the last scheduler left open, because a job it started still runs, is closed first; the job goes on. |
| Running, with a live scheduler | Says so and exits `0`, starting nothing. If it runs a different image from the one requested, it says that too; bring it down first to switch images. |

If no heartbeat appears within the timeout, it exits `1`
(`container_up.heartbeat_unconfirmed`) and **leaves the container and its
scheduler running** for you to inspect. The remedy tails the scheduler log.
A fault shows there as an `ERROR pseudocron` line (an unresolved kanban root or
a missing `pseudocron.cfg`), as a `pseudocron.already_running` error (another
scheduler of this root, on the host say, holds its lock; its heartbeats do not
count) or a `pseudocron.lock_unavailable` error (the scheduler's start was
refused), or as `0 jobs loaded`. A `vars loaded` count of `0` is not one (see step 8).

`container-up.sh` starts the scheduler and nothing else. The dashboard is not
started.

| Flag | Effect |
|---|---|
| `-t, --image-tag TAG` | Image to run: a kanban image (`pgai-kanban:TAG`), never a base image. Default `[docker] image`, else `pgai-kanban:latest`. |
| `--flavor FLAVOR` | Short for `--image-tag pgai-kanban:FLAVOR`. Not with `--image-tag`. |
| `--build` | Build a missing `pgai-kanban` image with `scripts/container-build.sh` before starting it; `pgai-kanban:latest` is built from the first declared flavor and set to it. The build reads its checkout from `PGAI_DEV_TREE_PATH`, else `kanban.cfg [paths] dev_tree_path`, and is refused (`container_build.no_checkout`) when neither names one. |
| `--rebuild` | As `--build`, but build even when the image is present. |
| `--name NAME` | Container name. Default `[docker] container_name`, else `pgai-kanban`. |
| `--mount HOST:CONTAINER` | Extra bind mount. Repeatable. |
| `--heartbeat-timeout SECONDS` | How long to wait for the first heartbeat. Default `120`. |
| `--operator-approved` | Accepted and ignored: running the command is the authorization. |
| `-h, --help` | Print usage and exit `0`. |

Exit codes: `0` up with a confirmed heartbeat, already up, or skipped; `1`
refused (host wake lines, missing image, image not buildable, build failed,
not a kanban image, another install's container, missing kanban root or `$HOME`,
temp root not creatable, engine missing or an engine command failed) or no
heartbeat within the timeout;
`2` usage error.

### Open a shell in it

`container-shell.sh` is the way into the running container. Run it on the
host with no options:

<!-- doc-lint: skip — opens a shell in a running container; requires a container engine and the detached kanban container the harness does not have -->
```bash
"$PGAI_AGENT_KANBAN_ROOT_PATH/scripts/container-shell.sh"
```

It looks for the container `container-up.sh` manages — `--name`, else
`[docker] container_name`, else `pgai-kanban` — and, when that container is
running, opens a shell inside it in the kanban root, with the
[container prompt](#the-container-prompt). Its first line says so:

```
container-shell.sh: attached to running container 'pgai-kanban' (image pgai-kanban:latest): engine=docker kanban_root=/home/you/pgai_agent_kanban
```

Exiting that shell leaves the container and its scheduler running. Inside it,
`tmux attach -t pseudocron` shows the scheduler's output as it happens. A
running container whose image is not a kanban image is refused with exit `1`
before any shell opens (`container_shell.not_kanban_image`); the remedy stops
it with `container-down.sh` and starts a kanban image.

When the container is absent or stopped, `container-shell.sh` starts a
temporary one instead, as in board-up step 6, and its first line says it
started a temporary container. `--new` starts a temporary container even while
the managed one runs; that is a second container on the same kanban root, so
do not start a scheduler in it.

`--image-tag`, `--flavor`, `--build`, `--rebuild` and `--mount` shape a new
container and cannot apply to a running one. Given while the managed container
runs, without `--new`, any of them is refused with exit `2`, and the remedy is
the same command with `--new` added.

To open the same shell with the engine directly, give the kanban root as the
working directory and run the image's entrypoint:

<!-- doc-lint: skip — opens a shell in a running container; requires a container engine and the detached kanban container the harness does not have -->
```bash
docker exec -it -w "$PGAI_AGENT_KANBAN_ROOT_PATH" pgai-kanban /entrypoint.sh
```

That is the command `container-shell.sh` runs. Without `-w` the shell starts
in the image's own working directory, `/pgai_agent_kanban`, an empty folder
where `scripts/`, `logs/` and `projects/` do not exist. Running `bash -l` in
place of the entrypoint gives a shell with your own prompt rather than the
container's.

### PID 1 must reap

A container's PID 1 inherits every orphaned process in it, and only a PID 1
that reaps them keeps them from staying zombies. In a container whose PID 1
does not reap, every orphan stays a zombie for as long as the container runs,
and enough of them exhaust the host's process IDs. `container-up.sh` and
`container-shell.sh` pass `--init` for that reason: the engine's init runs as
PID 1 and reaps, and the entrypoint's shell runs as its child.

**A container you start by hand needs `--init` too, or an entrypoint that
reaps.** The image ships no init of its own: its entrypoint ends by exec'ing
a `bash` shell, so without `--init` PID 1 is that shell, or whatever command
replaces the entrypoint. The detached keep-alive pattern, where you start the
container in the background and exec into it as
[Open a shell in it](#open-a-shell-in-it) shows, looks like this:

<!-- doc-lint: skip — starts a detached container by hand; requires a built image and a running container engine the harness does not have -->
```bash
docker run -d -i -t --init --name kanban-by-hand \
    -v "$HOME:$HOME" -v "$PGAI_AGENT_KANBAN_ROOT_PATH:$PGAI_AGENT_KANBAN_ROOT_PATH" \
    -e "HOME=$HOME" -e "PGAI_AGENT_KANBAN_ROOT_PATH=$PGAI_AGENT_KANBAN_ROOT_PATH" \
    pgai-kanban:latest
```

A keep-alive command in place of the entrypoint, such as `sleep infinity` or
`tail -f /dev/null`, reaps nothing at all, so it needs `--init` as well. Under
podman, also pass `--userns=keep-id` (see [Podman](#podman)).

### One scheduler, one heartbeat

[One heartbeat](#one-heartbeat-pseudocron-in-the-container) applies unchanged:
one board, one scheduler. `container-up.sh` starts one and never a second; a run
against a container whose scheduler is live starts nothing. The rest is yours:

- Do not start pseudocron by hand inside this container, including in a shell
  `container-shell.sh` opens in it.
- Do not start one in a temporary container (`container-shell.sh --new`)
  against the same kanban root while this container runs. The running
  scheduler holds the root's scheduler lock, so that start is refused
  (`pseudocron.already_running`, exit 3); see [pseudocron.md](pseudocron.md),
  "Running".

When more than one scheduler runs inside the container, `container-up.sh`
prints a `WARNING` and `container-status.sh` prints an `ERROR` line. Neither
can see a scheduler in another container or on the host, apart from the
crontab check.

### Check it

<!-- doc-lint: skip — queries a container engine for a named container; the harness has no engine and the exit code reflects container state, not documentation truth -->
```bash
"$PGAI_AGENT_KANBAN_ROOT_PATH/scripts/container-status.sh"
```

It prints one block:

| Field | Shows |
|---|---|
| `container` | The container's name and state: `running`, `stopped` or `absent`. |
| `image` | The image it runs. |
| `uptime` | How long it has run. |
| `temp root` | The kanban's temp root and whether the container mounts it: `mounted`, `not mounted: on the container's own layer`, or `mount unknown: no container`. |
| `scheduler` | `running` with its pid, or `not running`. |
| `last heartbeat` | The age and time of the last `fired (minute=NN)` line in `logs/pseudocron.log`, or `none`. It is read even when the container is down, so it shows how long ago the board last beat. |
| `agent sessions` | How many agent sessions run in the container, then one line per session: role and task ID. |
| `host crontab` | How many of this kanban root's wake lines your crontab carries, or `no kanban wake lines`. Another kanban root's wake lines are not counted. |

`ERROR:` lines follow the block when your crontab has this root's wake lines while the
container runs, or when more than one scheduler runs in it. `--json` prints the
same report as one JSON object, and `--name NAME` reads a container other than
`[docker] container_name`.

A running container keeps the mounts it was started with. One started by an
earlier version of `container-up.sh` has no temp-root mount and shows
`not mounted` on the `temp root` line; run `container-down.sh`, then
`container-up.sh`, to restart it with the mount.

The exit code makes it usable as a check:

| Exit | Meaning |
|---|---|
| `0` | The container runs with a live scheduler. |
| `3` | It does not: absent, stopped, or running without a scheduler. |
| `1` | Error: kanban root missing, engine missing, an engine query failed, the container of that name started for another install's root, or the report could not be assembled. |
| `2` | Usage error. |

Exit `0` says only that the container and its scheduler run. It does not judge
the heartbeat's age or the `ERROR` lines. Read those yourself.

### Host commands while it runs

The kanban root is the same directory on the host and in the container, so
host commands such as `why.sh` and `release-locks.sh` read the board the
container runs. They cannot see the container's processes: a wake in the
container records its own pid in each lock it takes, and that pid means
nothing on the host. A lock whose recorded pid is not running on the host
while its flock is held is reported as **held by a process this host cannot
see**, never as `dead` or `stale`:

```
  held verdict: live (held by a process this host cannot see)
  verdict: held-elsewhere
  note: held by a process this host cannot see (another pid namespace, such as the kanban container): ...
```

The note names the recorded holder and task, and `why.sh` uses the same
wording. To act on such a lock, run the command where the kanban runs, in the
shell `scripts/container-shell.sh` opens. From the host, `release-locks.sh
--release` refuses it (`release_locks.orphan_holder`, exit `4`) and leaves
the lock in place.

### Bring it down: the soft stop

<!-- doc-lint: skip — stops and removes a running container; requires a running container engine the harness does not have -->
```bash
"$PGAI_AGENT_KANBAN_ROOT_PATH/scripts/container-down.sh"
```

By default the stop is soft: agents already running get time to finish.

1. **Scheduler first.** It sends `SIGTERM` to every pseudocron process in the
   container, the one in the tmux session `pseudocron` and any started by hand,
   and once they have exited it closes that tmux session if it is still open.
   The order matters: closing the session while the scheduler runs would hang
   up its pane, ending with it a wake driver the scheduler started there. After
   this no new wake starts. A scheduler still running about 5 seconds after
   `SIGTERM` makes it stop with exit `1`, and the remedy kills that process.
2. **Agents finish.** It waits until the container is idle: no agent session,
   no wake driver (`wake-batch.sh`, `wake.sh`, `wake-now.sh`) and no OVERWATCH
   sweep (`overwatch-sweep.sh`) still running. A driver finalizes its task after
   the agent exits and may start the next one, and a sweep stopped mid-repair
   leaves its project `HALT` behind. A session is a liveness record under the
   kanban root's `locks/task-liveness/` whose process runs in the container. The
   wait lasts at most `[docker] container_stop_timeout_seconds` (default
   `1800`). It prints a progress line naming what it waits for when the wait
   starts, and once every `--progress-interval` seconds (default `60`) after
   that. When the timeout runs out, it names what is still running and goes on
   to step 3 anyway.
3. **Stop and remove.** It stops the container, then removes it.

**`--now` skips step 2.** The scheduler is still stopped first. Then the
script names any agent sessions and wake drivers still running and stops and
removes the container at once, ending them. Use it when you accept cutting an
agent off.

A container that is already stopped is removed. One that does not exist is
reported and the script exits `0`.

`container_stop_timeout_seconds` takes whole seconds, digits only. Any other
value is refused with exit `2` (`container_down.stop_timeout_invalid`), and the
remedy resets it to `1800`.

| Flag | Effect |
|---|---|
| `--now` | Skip the wait for agent sessions. |
| `--name NAME` | Container name. Default `[docker] container_name`, else `pgai-kanban`. |
| `--progress-interval SECONDS` | Seconds between progress lines while waiting; at least `1`. Default `60`. |
| `--operator-approved` | Accepted and ignored: running the command is the authorization. |
| `-h, --help` | Print usage and exit `0`. |

Exit codes: `0` stopped and removed (after the wait, after the timeout, or at
once with `--now`), already absent, or skipped; `1` refused (kanban root
missing, the container started for another install's root, engine missing, or
an engine command failed; the container is left as it was at that point); `2` usage error or a malformed
`container_stop_timeout_seconds`.

### HALT is never touched

`container-up.sh` and `container-down.sh` never read, write or remove a `HALT`
file, and `container-status.sh` does not look at one. A soft stop ends the
container; it is not a pause. A `HALT` on the kanban root pauses the chain
inside the container exactly as it does on a host, and it stays until you
remove it.

### Configuration

The three scripts read the `[docker]` section of the kanban root's `kanban.cfg`.
The defaults, as `kanban.cfg_example` documents them:

```ini
[docker]
docker_exe = docker
container_name = pgai-kanban
image = pgai-kanban:latest
container_stop_timeout_seconds = 1800
# shell_prompt =
```

`docker_exe` picks the engine, as it does for the workspace launcher (see
[Podman](#podman)). Each script's flags override these values for one run.
`shell_prompt` sets the prompt of a shell inside the container; see
[The container prompt](#the-container-prompt).

---

## Where this document lives

This document ships in the repository checkout only. It is deliberately not on
`team/config/docs-manifest.txt`, so `install.sh` and `upgrade.sh` do not copy it
into a kanban root, and it will not be found under `$PGAI_AGENT_KANBAN_ROOT_PATH/docs/`.

That is not an oversight. Every step this document owns that happens before an
install exists — cloning, building an image from `docker/`, running `install.sh`
— can only be performed from a checkout, so a reader following this page
necessarily has one. The manifest's own membership rule is the set of `docs/`
paths cited from the governance files an install receives; nothing installed
cites this page. What does cite it — `README.md` and `HOW_TO.md` at the
repository root — is checkout-only for the same reason.

**What this document owns, and what `HOW_TO.md` owns.** The split is stated from
both sides and the two agree:

| Owned here | Owned by `HOW_TO.md` |
|---|---|
| The image build (`scripts/container-build.sh`), the flavors, and the pinned CLI versions | The `install.sh` command line and every flag it accepts |
| The volume-is-an-install rule and the mount contract | Configuring `kanban.cfg`, registering projects, daily operation |
| Launching the workspace shell and the launcher's flags; running the kanban detached with `container-up.sh`, `container-status.sh` and `container-down.sh` | The host install shapes (system cron, cron-less, container) |
| Starting pseudocron and the board *inside the container* | Starting them on a host, and everything the board shows |

`HOW_TO.md` describes the container install shape as "the cron-less shape, run
on the host" and hands the rest here. This document uses exactly that install
command in step 5 and does not restate its flag reference.

---

## What ships in `docker/`

| File | Purpose |
|---|---|
| `docker/build.sh` | Builds one flavor: `docker/build.sh <flavor>`. Loads the pinned CLI versions, uses the repository root as build context from any working directory, and tags `pgai-kanban:<flavor>` and `pgai-kanban:latest`. Repository only, never installed: from an installed root, `scripts/container-build.sh` runs it for you. See [Build](#build). |
| `docker/cli-versions.env` | The single source of the pinned provider-CLI versions every flavor installs. Two `KEY=value` lines: `CLAUDE_CODE_VERSION` and `CODEX_VERSION`. See [The pinned CLI versions](#the-pinned-cli-versions) below. |
| `docker/debian/Dockerfile` | Debian 12 flavor. Base `docker.io/library/python:3.12-bookworm`, with Node 20 copied in from a `docker.io/library/node:20-bookworm` build stage. |
| `docker/rocky9/Dockerfile` | Rocky Linux 9 flavor. Base `quay.io/rockylinux/rockylinux:9`, with EPEL enabled and the tool set installed from dnf. |
| `docker/claude-abliterated/Dockerfile` | Flavor for running private LLMs, on the third-party base `docker.io/t2fn/claude-abliterated:latest-amd64`. Declared like the other two: see [The claude-abliterated flavor](#the-claude-abliterated-flavor). |
| `docker/entrypoint.sh` | Startup shared by every flavor. Enforces the three-condition mount contract, `cd`s into the kanban root, and execs a `bash` shell, with the [container prompt](#the-container-prompt) on a terminal. It does nothing else. Its refusals print through the shared emitter `team/scripts/lib/error_contract.sh`, which every Dockerfile copies to the same path under the image root. |

Every flavor installs the Python packages of `requirements.txt` and
`requirements-test.txt`, and the optional code-graph language pack
(`requirements-codegraph-languages.txt`, binary wheels only). The pack's
grammars are not in the image: each is downloaded on first use.

Every base image is named with its registry host, so podman resolves it
without prompting at a terminal.

None of these files hold credentials or site paths. Everything site-specific —
the kanban install, your home directory, provider credentials — arrives at
runtime through mounts the launcher assembles.

---

## Choosing a flavor

The debian and rocky9 flavors produce a behaviorally equivalent workspace:
same entrypoint, same mount contract, same non-root `kanban` user at UID/GID
1000, same Node 20 and Python 3.12, same two pinned provider CLIs. The choice
affects image lineage, not your day-to-day flow. **If you have no preference,
pick Debian.**

| Flavor | Base image | Pick it when |
|---|---|---|
| **debian** (default) | `docker.io/library/python:3.12-bookworm` | You have no RHEL-lineage constraint. Smallest image, fastest build, and the flavor the board-up path builds. |
| **rocky9** | `quay.io/rockylinux/rockylinux:9` | Your shop standardizes on a RHEL-compatible base. Larger image; pulls its tool set from dnf with EPEL enabled, so the build takes noticeably longer. |
| **claude-abliterated** | `docker.io/t2fn/claude-abliterated:latest-amd64` (third-party, moving tag) | You run the kanban against private LLMs. See [The claude-abliterated flavor](#the-claude-abliterated-flavor). |

Two things worth knowing before you pick:

**Why rocky9 builds from quay.io and not Docker Hub.** The Rocky project's
current Rocky 9 images are published to `quay.io/rockylinux/rockylinux:9`. The
Docker Hub `rockylinux:9` tag is stale — a build from it starts from an older
snapshot of the distribution. The `FROM` line in `docker/rocky9/Dockerfile` names
the quay.io reference deliberately; do not "simplify" it back to the Hub tag.

**UID/GID is a build-time choice.** Every flavor creates the `kanban` user
at UID/GID 1000 by default. Under docker a build without `--uid` gives the
user your host user's id (`id -u`), since the two must be equal; root and id
1000 keep the default. `scripts/container-build.sh <flavor> --uid N --gid N`
builds for another user, passing `KANBAN_UID` and `KANBAN_GID` as build
arguments. See the prerequisite at the top of
[The board-up path](#the-board-up-path).

**Two kinds of flavor.** The *declared* flavors — the supported ones — are
listed, one per line, in `team/config/container-images.txt`: today `debian`,
`rocky9` and `claude-abliterated`. `scripts/container-build.sh --all`, a
harness's `--image all`, the cold-build lane and a scheduled deep-verify build these and only these,
and the pre-release check wants a `passed` deep-verify record of the version
being released. Any
other `docker/<flavor>/` directory holding a Dockerfile is *buildable*:
`scripts/container-build.sh` and the container-tier harnesses build it only
when you name it explicitly, and it is not a supported image (see
[Choosing which images a run builds](#choosing-which-images-a-run-builds)).

### The claude-abliterated flavor

`docker/claude-abliterated/` is the image for running the kanban against
private LLMs; how to point the provider CLI at your server is in
[private-models.md](private-models.md). It is declared in `team/config/container-images.txt`, so
`scripts/container-build.sh --all`, `--image all`, the cold-build lane and a
scheduled deep-verify build it exactly as they build the other two. Its base is a third-party image with a moving tag
(`docker.io/t2fn/claude-abliterated:latest-amd64`), so a change published on that side
can fail a deep-verify run with nothing changed in this repository: the run
records `failed` with the check `cold-build/<engine>/claude-abliterated`, files
a bug naming that check, and `deep-verify-freshness-check.sh` refuses with
`freshness_gate.hook_failed` until a later run passes.

It installs the same pinned CLIs and requirements files as the other two
flavors, takes Node from the base's own distribution (the `nodejs:20` module
stream where the base has module streams, else the distribution's `nodejs`
package), and fixes the `kanban` user at UID/GID 1000 (whatever account the base image ships at those ids is renamed)
because the launcher bind-mounts host paths at matching ids. Its build also
replaces the base image's packed shell and core utilities (`bash` and
`coreutils-single`) with the distribution's own packages, and fails if either
is still packed, so shells and basic commands start as fast as in the other
flavors. Build it alone
by name with `scripts/container-build.sh`, then run it with `--flavor`:

<!-- doc-lint: skip — image build requires a running Docker/podman daemon and the full source tree as build context; the harness cannot establish a daemon -->
```bash
"$PGAI_AGENT_KANBAN_ROOT_PATH/scripts/container-build.sh" claude-abliterated
"$PGAI_AGENT_KANBAN_ROOT_PATH/scripts/container-shell.sh" --flavor claude-abliterated
```

While the managed container runs, add `--new` to the second command.

The build tags the image `pgai-kanban:claude-abliterated` and leaves
`pgai-kanban:latest` on the image it already named, the one `container-up.sh`
runs by default. To make this flavor that default, build with `--latest`:

<!-- doc-lint: skip — image build requires a running Docker/podman daemon and the full source tree as build context; the harness cannot establish a daemon -->
```bash
"$PGAI_AGENT_KANBAN_ROOT_PATH/scripts/container-build.sh" claude-abliterated --latest claude-abliterated
```

---

## The pinned CLI versions

Every image installs two provider CLIs from npm. Their versions live in one
file — [`docker/cli-versions.env`](../docker/cli-versions.env) — and nowhere
else, this page included. The file holds exactly two `KEY=value` lines, the
Claude Code version from `@anthropic-ai/claude-code` and the Codex version
from `@openai/codex`:

```
CLAUDE_CODE_VERSION=<the pinned Claude Code version>
CODEX_VERSION=<the pinned Codex version>
```

Open the file to read the versions an image built from your checkout will
carry; a copy quoted here would go stale with the next bump.

**No Dockerfile carries a version of its own, and none carries a default.** Each
declares `ARG CLAUDE_CODE_VERSION` and `ARG CODEX_VERSION` with no value and
then refuses — before the npm download, naming the missing argument — if either
arrives unset or empty. A build invoked without both arguments does not quietly
install a floating "latest"; it stops.

That is why the build script reads the file itself and passes both values as
build arguments on every build (see [Build](#build)). Only a build you run by
hand, outside the script, has to load the file into its environment first, in
one line, from the repository root:

<!-- doc-lint: skip — the path is relative to the repository root and the harness does not change directory before executing a fenced command; running it verbatim from any other cwd is a false failure -->
```bash
set -a && . docker/cli-versions.env && set +a
```

`set -a` marks everything the dot-command defines for export, so the two
variables are visible to the `--build-arg` expansions that follow. The cold-build
lane reads the same file through `team/pgai_agent_kanban/container/cli_pins.py`,
which turns it into the identical `--build-arg` flags — the lane, the build
script and this document cannot drift apart, because there is only
one file to drift from.

### Bumping a pinned version

The order matters. Do these two steps in this order, never the other way around:

1. **Put the candidate version through the cold-build lane first.** Edit
   `docker/cli-versions.env` on a branch, then run the lane:

   <!-- doc-lint: skip — the cold-build lane builds every flavor under every installed container engine; the harness has no engine and no minutes to spend -->
   ```bash
   # From the kanban install, in your own interactive shell. Builds every
   # declared flavor under every engine present, with no layer cache and a
   # forced base-image re-pull.
   PGAI_CONTAINER_TIER=1 scripts/cold-build-now.sh --project <name> --image all
   ```

   The lane is part of the operator-only container tier; see
   [The container tier is operator-only](#the-container-tier-is-operator-only)
   below. The project must set `allow_in_repo_hooks = true` under `[hooks]` in
   its `project.cfg`, so the run reaches the repository's
   `.pgai/hooks/deep-verify.sh`, which connects it to the kanban's own hook;
   without the allowance the run reports that hook as found and not allowed and
   builds nothing.

   The lane is the only thing in this system that can see a bad pin. Each
   Dockerfile smoke-checks the installed CLIs in their own layer — `claude
   --version` and `codex --version` — so a version that publishes to npm but does
   not actually launch fails there, naming the CLI, rather than shipping as a
   working image.

2. **Only once the lane is green, land it as an ordinary RC.** There is no
   special release path for a version bump. It is a one-line diff that goes
   through the same pipeline as everything else.

The reason for the order is blast radius: a pin that cannot build is not one
broken flavor, it is every flavor at once, and it lands on an RC where the fast
suites cannot see it. A lane run costs minutes of wall clock. A release that
ships images nobody can build costs the next loop.

> Flags, freshness rules, and the rest of the deep-verify tier's command surface
> are in [operator-commands.md](operator-commands.md); the tier's doctrine —
> when the expensive gate runs and what each verdict is worth — is in
> [cm-release-reference.md](cm-release-reference.md), "The DEEP-VERIFY tier in full".
> This section owns only the pins policy.

---

## The container tier is operator-only

The harnesses that build images, pull base images, or start containers on the
host as a side effect of a test or a verification run are the container tier:
`run-cold-build-tests.sh`, `run-three-host-matrix.sh`,
`harness/strangers-path-check.sh`, the cold-build-lane part of
`harness/deep-verify-hook.sh` (the kanban's own deep-verify hook), and the
cold-build tests themselves. The hook's other part, the setup matrix
(`harness/setup-matrix-check.sh`), runs first on every run and is not in the
tier: it starts no container and needs no authorization
([operator-commands.md](operator-commands.md), "setup-matrix-check").
`deep-verify.sh` and `cold-build-now.sh` are not in it: they know no images and
hand `--image` and `--operator-approved` to the project's hook after a bare
`--`. The in-repo hook `.pgai/hooks/deep-verify.sh`, which the kanban's
repository carries and which runs only with `allow_in_repo_hooks = true` under
`[hooks]` in the project's `project.cfg`, is what connects a project whose dev
tree is the kanban's source to the kanban's hook ([OPERATIONS.md](OPERATIONS.md),
"The kanban's own hook"); the REST routes `POST /operations/deep-verify` and
`POST /operations/cold-build-now` reach the lane the same way. It is the
heaviest work the host does, so it runs only when the operator says so.
**Agents never invoke it.** A task that seems to need its coverage records that
in its status `## Summary` for the operator instead.

**The authorization is `PGAI_CONTAINER_TIER=1`, or `--operator-approved`.** Set
the variable in your own interactive shell, a crontab line you wrote, or the
environment you started the API server in; the value must be exactly `1`, and
for the two REST routes it is the server's environment that counts — no body
field grants it. Or pass `--operator-approved` on a harness's command line,
which authorizes that one run the same way. A harness that runs another harness
passes the authorization on by plain inheritance.

The three commands you type to build and run the kanban in a container —
`container-build.sh`, `container-up.sh` and `container-down.sh` — need
neither: typing one is the authorization. They accept the variable and
`--operator-approved` and ignore both. Inside an agent wake they skip with the
same `SKIPPED` line as a harness. `container-status.sh` and
`container-shell.sh` take no authorization.

<!-- doc-lint: skip — runs the container tier, which builds images and starts containers; the harness has no engine and is never authorized -->
```bash
# Example: run the cold-build lane through the kanban's deep-verify hook for
# one project, every declared image, from the kanban install.
PGAI_CONTAINER_TIER=1 bash scripts/deep-verify.sh --project <name> -- --image all

# The same run, authorized by flag instead of the variable.
bash scripts/deep-verify.sh --project <name> -- --operator-approved --image all
```

**An unauthorized call is skipped, not refused.** A harness does nothing, before
its first engine command, in two cases:

- Neither `PGAI_CONTAINER_TIER=1` nor `--operator-approved` was given.
- The invocation is inside an agent wake, with or without either. The wake
  bootstrap also removes the variable after sourcing `shell-env`, `claude-env`,
  `secrets` and `kanban.cfg`, so no agent inherits an operator's authorization.

It then prints one line and exits `0`:

```
deep-verify-hook.sh: SKIPPED key=container_tier.operator_only reason="container tier is operator-only: ..." operator_command="PGAI_CONTAINER_TIER=1 bash <path>/deep-verify-hook.sh --image all"
```

`operator_command` is the command you would run from your own shell. Nothing is
built, pulled or started. For `deep-verify-hook.sh` the skip covers its
cold-build lane only: the setup matrix has already run, and a failing cell
still makes the hook exit `1`. A harness run on its own writes no verdict; run
through `deep-verify.sh`, the kanban's hook prints, after its setup-matrix lines,
`DEEP-VERIFY-PARTIAL container tier not authorized`, so the run is recorded
`partial`, or `failed` when a setup-matrix cell failed — never a pass, and
never fresh for the pre-release check. Exit `0` is deliberate: an agent that
reaches for the tier finishes its task normally and never stalls an RC.
`--help` works without the authorization.

### Choosing which images a run builds

An authorized run builds only the images you select. A name is one of the two
[kinds of flavor](#choosing-a-flavor): a flavor
`team/config/container-images.txt` declares (today `debian`, `rocky9` and
`claude-abliterated`), or any other `docker/<flavor>/` directory holding a
Dockerfile, which is built only when named.

- `--image NAME` builds `NAME`, declared or not. Repeat the flag, or give a
  comma-separated list (`--image debian,rocky9`), for more than one.
- `--image all` builds every declared image and no undeclared one.
- With no `--image`, a harness run by another harness builds what the outer run
  selected. Otherwise `kanban.cfg [release] container_images` supplies the
  default, in the same vocabulary; an undeclared flavor named there is built
  too.
- With neither a flag nor a default, the harness lists both kinds of image,
  prints an example command, and exits `0` without building anything. Through
  `deep-verify.sh`, the kanban's hook prints
  `DEEP-VERIFY-PARTIAL no image selected` and the run is recorded `partial`,
  or `failed` when a setup-matrix cell failed.

A name that is neither declared nor a `docker/<flavor>/Dockerfile` is refused
before anything is built: error key `container_tier.unknown_image`, exit `3`, a
message listing the declared flavors and the other buildable ones, and a remedy
naming the same command with `--image all`. Through `deep-verify.sh` that exit
is a failed check named `hook`. Over REST, `POST /operations/cold-build-now`
selects images with its optional `image` body field — a list of names of either
kind, or `"all"` — and refuses an unknown name with the same error key before
anything is dispatched; `POST /operations/deep-verify` takes them as hook
arguments, `"args": ["--image", "all"]` ([operator-api.md](operator-api.md)).
A call that names no image builds the `kanban.cfg` default, and with no default
it builds nothing. A scheduled `deep-verify.sh --scheduled` run passes the
kanban's hook the words of its project's `project.cfg [hooks]
deep_verify_scheduled_args`, so that key carries `--image all`
([operator-commands.md](operator-commands.md)).

### The docker-use log

Every container-engine command the kanban issues goes through one shared
helper, which appends one line per event to
`$PGAI_AGENT_KANBAN_ROOT_PATH/logs/docker-use.log`:

```
<UTC timestamp> <EVENT> actor=<actor> task=<task-id|-> script=<name> images=<a,b|-> [key=value ...]
```

| Event | Meaning |
|---|---|
| `START` | A container-tier run, or a standalone engine command, began. |
| `FINISH` | It ended; adds `duration=<N>s exit=<code>`. |
| `SKIPPED` | A harness was called without authorization and did nothing. |
| `REFUSED` | A harness refused before building, such as an undeclared image; adds `reason=`. |

`actor` is `operator` for a call from outside any agent wake, and the agent role
(`coder`, `tester`, ...) inside one, or `agent` when the role is not known.
Agent attempts are logged too, so the log shows who reached for docker, not only
who ran it. Read-only probes outside a run (`docker info`, `docker ps`, ...) are
not recorded. The log is append-only and never blocks: a missing log directory
is created, and one that cannot be written produces a single warning while the
harness runs or skips exactly as it would have.

`scripts/why.sh --project <name> --details` carries a `== docker use ==`
section carrying the log's last line as `last docker use: <line>`, or
`no docker use recorded (<path>)` when there is none.

---

## Build

`scripts/container-build.sh` builds kanban images from the installed root: one
flavor, several, or every declared one, each tagged `pgai-kanban:<flavor>`.

<!-- doc-lint: skip — image build requires a running Docker/podman daemon and the full source tree as build context; the harness cannot establish a daemon -->
```bash
# One flavor.
"$PGAI_AGENT_KANBAN_ROOT_PATH/scripts/container-build.sh" debian

# Every declared flavor, in their listed order, with --latest: the rebuild after an upgrade.
# --latest keeps pgai-kanban:latest on the flavor the container runs (debian here;
# --list, run before the rebuild, names it); without it the default tag stays on
# the image built before the upgrade.
"$PGAI_AGENT_KANBAN_ROOT_PATH/scripts/container-build.sh" --all --latest debian

# Build nothing: each flavor, whether its image exists, and what latest names.
"$PGAI_AGENT_KANBAN_ROOT_PATH/scripts/container-build.sh" --list
```

It builds from the checkout: `--dev-tree DIR`, else `PGAI_DEV_TREE_PATH`, else
`kanban.cfg [paths] dev_tree_path`, resolved as `upgrade.sh` resolves it.
Before the first build it prints that checkout and its `VERSION` beside the
installed root's, and one `WARNING` line when they differ; the builds still
run.

**A build tags `pgai-kanban:<flavor>` and leaves `pgai-kanban:latest` where it
is.** `pgai-kanban:latest` is the image `container-up.sh` and
`container-shell.sh` run by default (`[docker] image`). When no image holds
it, it is set to the first flavor built. `--latest FLAVOR` points it at that
flavor's image after the builds, by tagging; nothing is rebuilt.

A flavor is any `docker/<flavor>/` directory of the checkout holding a
Dockerfile: today `debian`, `rocky9` and `claude-abliterated`, all three
declared. `--all` builds the declared ones (see
[Choosing a flavor](#choosing-a-flavor)); any other is built only when named.
An unknown flavor is refused with exit `2`
(`container_build.unknown_flavor`), and the remedy runs the command with
`--list`. A flavor that fails to build does not stop the rest: the closing lines
name each flavor as built or `FAILED`.

| Option | Effect |
|---|---|
| `--all` | Build every declared flavor, in the order `team/config/container-images.txt` lists them. |
| `--latest FLAVOR` | After the builds, tag `pgai-kanban:FLAVOR` as `pgai-kanban:latest`. |
| `--list` | Build nothing: print each flavor, whether it is declared, whether `pgai-kanban:FLAVOR` is in the image store, whether `pgai-kanban:latest` names it and when the image was created, then the flavor `pgai-kanban:latest` names. |
| `--dev-tree DIR` | The checkout to build from. Default `PGAI_DEV_TREE_PATH`, else `[paths] dev_tree_path`. |
| `--no-cache` | Build without the engine's layer cache. |
| `--engine docker\|podman` | Engine to build with. Default `[docker] docker_exe`, else `docker`. |
| `--uid N` | Build the image's `kanban` user with uid `N`. Without it a docker build uses your host user's id (`id -u`), and 1000 when that is 0 or 1000; podman keeps 1000. Give it to build for another user. |
| `--gid N` | Build the image's `kanban` group with gid `N` instead of 1000. |
| `--dry-run` | Print each build command, and the tag command `--latest` would run, and run nothing. |
| `--operator-approved` | Accepted and ignored: running the command is the authorization. |
| `-h, --help` | Print usage and exit `0`. |

**A real build is operator-only:** run it from your own shell. Inside an agent
wake it prints one `SKIPPED` line and exits `0` having built nothing.
`--help` and `--dry-run` start no engine command, so a preview runs anywhere:

<!-- doc-lint: skip — resolves a checkout from the operator's kanban.cfg or PGAI_DEV_TREE_PATH; the harness has neither -->
```bash
"$PGAI_AGENT_KANBAN_ROOT_PATH/scripts/container-build.sh" debian rocky9 --dry-run
```

It prints the checkout header, then one build command per flavor, each
tagging `pgai-kanban:<flavor>` and neither tagging `pgai-kanban:latest`.

The Dockerfiles use no docker-only syntax. On a podman host, set
`docker_exe = podman` (see [Podman](#podman)) or pass `--engine podman`; the
cold-build lane builds every declared flavor under both engines.

Exit codes: `0` all built, listed, printed or skipped; `1` a flavor failed or
the default tag could not be set, no checkout resolved (the remedy is the
command with `--dev-tree`), the engine not on `PATH`, or the image listing
failed; `2` usage error or unknown flavor.

The Debian build is the fastest; the Rocky 9 flavor pulls a larger base and
installs from dnf, so budget more time for it.

**Working in the checkout.** `scripts/container-build.sh` runs the checkout's
`docker/build.sh FLAVOR --tag FLAVOR` once per flavor; you can run
`docker/build.sh <flavor>` yourself from a checkout, as board-up step 3 does
before any install exists. It finds the Dockerfile and its build context, the
repository root, from its own location, loads the pinned CLI versions from
`docker/cli-versions.env`, and passes them as build arguments. Unlike
`container-build.sh`, it tags `pgai-kanban:latest` as well as
`pgai-kanban:<flavor>` unless you pass `--tag TAG`, which tags
`pgai-kanban:TAG` instead. It takes the same `--no-cache`, `--engine`,
`--uid`, `--gid` and `--dry-run` options, is operator-only in the same way, and
its `--help` lists the rest; it is never installed, because it needs the
repository as its build context.

---

## Populate the volume: the volume-is-an-install rule

The directory you mount as the kanban root must be one that **`install.sh` has
populated — never a raw clone of the kanban repository.** The two layouts differ:
an install puts helper scripts at `scripts/…`, while a repo checkout puts them at
`team/scripts/…`. The entrypoint, the launcher, and every in-container command in
this document assume the install layout (`scripts/pseudocron.py`,
`scripts/dashboard/create.sh`), so a repo checkout mounted in its place lands you
in a shell where none of the runbook commands resolve.

The entrypoint refuses to start in that case rather than dropping you into a
broken shell. Populate the volume on the host first:

<!-- doc-lint: skip — install narrative requires a real target directory and a source tree; runs against site-specific host paths the harness cannot supply -->
```bash
# On the host, from the repository root, before launching the container.
PGAI_AGENT_KANBAN_ROOT_PATH="$KANBAN_HOST_VOLUME" ./install.sh --no-system-cron
```

`--no-system-cron` leaves the host crontab exactly as it is — no writes, no
probes — while still installing the `pseudocron.cfg` the container will run. That
combination is the whole point: the scheduler config lands on the volume, and the
host does not start ticking behind your back. See
[One heartbeat: pseudocron in the container](#one-heartbeat-pseudocron-in-the-container)
for why that matters.

Upgrades work the same way: run `upgrade.sh` against the volume on the host, and
the mounted install updates in place.

---

## Launch a workspace shell

[`team/scripts/container-shell.sh`](../team/scripts/container-shell.sh) opens
an interactive shell in the kanban container. It first looks for the container
`container-up.sh` manages (`--name`, else `[docker] container_name`, else
`pgai-kanban`):

- **Running:** it opens a shell inside that container, in the kanban root, and
  says it attached; see [Open a shell in it](#open-a-shell-in-it).
- **Absent or stopped**, or with `--new`: it starts a temporary container. It
  takes one flag in the normal case, `--image-tag` or `--flavor`, naming the
  image to run.
  It resolves its paths from your environment, supplies the three standard
  mounts, exports the environment the entrypoint needs, and runs whichever
  container engine you configured. It passes `--init`, so the container has a
  reaping PID 1; see [PID 1 must reap](#pid-1-must-reap).

The rest of this section describes the temporary container.

The launcher exists at two paths and they are the same script: `team/scripts/container-shell.sh`
in a repository checkout, and `scripts/container-shell.sh` under the kanban root
`install.sh` produced. Run whichever one is in front of you.

<!-- doc-lint: skip — launching a container requires a built image and a running container engine; the harness has neither -->
```bash
# From the repository root, with PGAI_AGENT_KANBAN_ROOT_PATH exported.
team/scripts/container-shell.sh --image-tag pgai-kanban:latest
```

With no `--image-tag` the launcher runs `kanban.cfg [docker] image`, else
`pgai-kanban:latest`, as `container-up.sh` does; `--flavor FLAVOR` runs
`pgai-kanban:FLAVOR`. **`--image-tag` takes a kanban image
(`pgai-kanban:<tag>`), never a base image:** the launcher relies on the
image's entrypoint, which only an image built from `docker/` carries, and
refuses any other image before the run (`container_shell.not_kanban_image`,
exit `1`).

Without `--build` the launcher never builds or pulls. A missing image is
refused with exit `1` (`container_shell.image_missing`), and for
`pgai-kanban:latest` or `pgai-kanban:FLAVOR` the remedy is the same command
with `--build`, which builds it with `scripts/container-build.sh` and then
starts it; `--rebuild` builds it even when present. Neither builds or pulls an
image that is not a `pgai-kanban` name.

Before it starts the container, the launcher prints one line naming what it
resolved and why it started a temporary container:

```
container-shell.sh: started a temporary container (container 'pgai-kanban' is absent): engine=docker image=pgai-kanban:latest kanban_root=… home=…
```

Read that line. It is the cheapest way to confirm you are about to run the image
and the volume you meant to.

### The three standard mounts

The launcher always applies three bind mounts, plus one for each registered
project's dev tree outside them, at **matching host and container paths** so
nothing needs translating on either side:

| Mounted | Why |
|---|---|
| `$HOME` | Your login shell sources your real dotfiles, and the provider CLI reads your real credentials and agent wrappers from `~/.claude`. |
| `$PGAI_AGENT_KANBAN_ROOT_PATH` | The kanban install the container works against. |
| The kanban's temp root | Task worktrees, wake records and test scratch, kept on the host's filesystem rather than the container's own writable layer. |

It exports `HOME`, `PGAI_AGENT_KANBAN_ROOT_PATH` and `PGAI_AGENT_KANBAN_TEMP_DIR`
into the container to match, and the image's entrypoint `cd`s into the kanban
root before handing you the shell.

Each registered project's dev tree is mounted too, with nothing to pass, since
a wake of the project needs it: the tree its `dev_tree_path` names (a blank one
takes `kanban.cfg [paths] dev_tree_path`), at its resolved path, and once more at
the path as configured when a symlink makes the two differ. A tree inside a
folder already mounted (your home, the kanban root, a `--mount` target) gets no
mount of its own, and neither does one that is not a directory on the host or
whose path holds a `:`. These mounts come after the exported variables and
before any `--mount`. Mounts are fixed when a container starts: a project
registered later reaches the container after `container-down.sh` and
`container-up.sh`.

The temp root is the path the kanban root's settings resolve:
`PGAI_AGENT_KANBAN_TEMP_DIR` when set, else `kanban.cfg [paths] tmp_root` /
`tmp_subdir`, else `/tmp/pgai_kanban_tmp`. The launcher creates it on the host
(mode `700`) when it is absent; one it cannot create is refused before anything
starts (`container_mounts.temp_root_unavailable`). The remedy exports
`PGAI_AGENT_KANBAN_TEMP_DIR` naming the first of `~/.cache/pgai_kanban_tmp` and
`~/pgai_kanban_tmp` that you can create or use. When neither is usable, it
exports a new private directory made by `mktemp -d` under `${TMPDIR:-/tmp}` if
that is writable, and otherwise lists your home and `${TMPDIR:-/tmp}` with
`ls -ld` and asks you to export a directory you can write, naming no path as
creatable. Each form says to run the launcher again from the same shell.
Because both sides see the same temp root, host commands such as
`cleanup.sh --temp-only` act on the files the container writes.

The home mount is why step 5 passes `--add-claude-agents` on the host: the agent
wrappers the container runs are the ones in your host `~/.claude/agents/`,
because that directory *is* the one inside the container.

### What the container isolates, and what it does not

Agents run with the provider's permission checks and sandbox off (README.md,
"Security"). The container limits where that reaches; it does not remove it.
`container-shell.sh` and `container-up.sh` apply the same mounts.

- **Isolated:** the host's system files, packages and processes, and every
  path outside the mounts. The image runs as an unprivileged user, and
  anything changed outside the mounts is discarded when the container exits.
- **Not isolated:** your whole home directory, mounted read-write — SSH keys,
  provider credentials in `~/.claude`, other checkouts, dotfiles, and
  anything else under it — the kanban root, `secrets` included, the
  kanban's temp root, and each registered project's dev tree. An agent
  in the container can read and change all of it, exactly as on the host.
  Each `--mount` adds another such path.
- **Not isolated:** the network. The container runs on the engine's default
  network, with the same outbound access as the host.

To narrow what the container exposes, launch it as a dedicated OS user whose
home holds only what the kanban needs; the container then mounts that home,
not yours. For a hard boundary, use a VM.

### The container is disposable; the mounts are not

A temporary container runs with `--rm`. **When you exit the shell, the
container is deleted.** That is deliberate, and it is safe for one reason: every
piece of durable state lives on the bind-mounted paths, not in the container.
Your task folders, queues, logs, `HALT` flags, release state, config files,
credentials and task worktrees are all on the host filesystem, reached through
the mounts.

The practical consequences:

- **Relaunching returns you to the same board.** Exit mid-release, run
  `container-shell.sh` again, and the queues, task states and logs are exactly
  where you left them. Nothing is "in" the container to lose.
- **The scheduler and the board do not survive the exit.** Both run as processes
  inside the container, so leaving the shell ends them. Steps 7 and 9 are what
  you re-run on the next launch; nothing they produced is lost, because all of
  it was written to the volume.
- **Anything you install inside the container is gone at exit.** A `dnf install`,
  a `pip install` outside the mounted paths, an edit to a file baked into the
  image — all discarded. If you need a tool permanently, add it to the flavor's
  Dockerfile and rebuild. That is the supported path.
- **A wedged container is not a wedged install.** Exit it and start another.

### Flags

`--help` prints the full set.

| Flag | Effect |
|---|---|
| `--new` | Always start a temporary container, even while the managed one runs. |
| `--name NAME` | The managed container to attach to. Default `[docker] container_name`, else `pgai-kanban`. |
| `-t, --image-tag TAG` | Image for a temporary container: a kanban image (`pgai-kanban:TAG`), never a base image. Default `[docker] image`, else `pgai-kanban:latest`. |
| `--flavor FLAVOR` | Short for `--image-tag pgai-kanban:FLAVOR`, for example `--flavor rocky9`. Not with `--image-tag`. |
| `--build` | Build a missing `pgai-kanban` image with `scripts/container-build.sh` before starting it; `pgai-kanban:latest` is built from the first declared flavor and set to it. The build reads its checkout from `PGAI_DEV_TREE_PATH`, else `kanban.cfg [paths] dev_tree_path`, and is refused (`container_build.no_checkout`) when neither names one. |
| `--rebuild` | As `--build`, but build even when the image is present. |
| `--mount HOST:CONTAINER` | Add an extra bind mount to a temporary container. Repeatable. |
| `--kanban-root PATH` | Override `PGAI_AGENT_KANBAN_ROOT_PATH`. |
| `-h, --help` | Print usage and exit. |

An unknown flag, a missing flag value, or a `--mount` value without a colon exits
2 with the usage text, and so do `--flavor` with `--image-tag`, and
`--image-tag`, `--flavor`, `--build`, `--rebuild` or `--mount` without `--new`
while the managed container runs. A missing kanban root or `$HOME` exits 1,
naming the missing path, before the engine is ever called. A temporary
container's image that is missing, not buildable or failing to build also
exits 1, and so does an image, new or already running, that is not a kanban
image. Otherwise the exit status is the shell's own.

### The container prompt

A shell on a terminal inside the kanban container shows the container's own
prompt, so it cannot be mistaken for a host shell: by default the container's
name (`[docker] container_name`, else `pgai-kanban`) in blue and the current
directory in purple, for example `[pgai-kanban scripts]$ `. It is the same for
every user and every flavor.

The prompt comes from the image's entrypoint, not from `shell-env`. On a
terminal, `docker/entrypoint.sh` starts the shell with the start-up file
`team/scripts/lib/container_prompt.sh`, which reads the start-up files a login
shell reads (`/etc/profile`, then the first of `~/.bash_profile`,
`~/.bash_login` and `~/.profile`) and only then sets `PS1`. Whatever prompt your
own files set, the container's is the one shown. The shell
`container-shell.sh` opens in the running container gets the same prompt,
because it runs the same entrypoint. A shell reading piped or closed input is a
plain `bash -l`, so no script's output changes.

Change it with one key in the kanban root's `kanban.cfg`, for example:

```ini
[docker]
shell_prompt = "\u@\h \W\$ "
```

A value is used as `PS1`, with bash prompt escapes; one pair of surrounding
quotes is removed, so a value can end in a space. A value holding `#` must be
quoted (`shell_prompt = "\u@\h:\w # "`): unquoted, a blank then `#` starts a
comment. `shell_prompt = none` keeps the prompt your own start-up files set.
Unset or empty gives the default.
`kanban.cfg_example` carries the key, commented, with the default written out.
An existing `kanban.cfg` is never rewritten, so an install shows the default
until you add the key.

Every process in the container also has `PGAI_KANBAN_CONTAINER=1` in its
environment, which your own start-up files can test. A shell you open by hand
with the engine's `exec` and `bash -l` gets that variable and your own prompt.

### Podman

The launcher resolves its container engine from `kanban.cfg`:

```ini
[docker]
docker_exe = docker
```

RedHat-lineage shops that standardize on podman set `docker_exe = podman`. The
launcher passes flags both engines share (`run --rm -it --init -v -e`, and
`exec -it -w` when it attaches), with one engine-specific addition. The images run as the unprivileged `kanban` user, and
rootless podman — the default on Rocky 9 — maps the operator's own files to
container root rather than to that user, so the in-container user could not
write the bind-mounted install. When the resolved engine is podman, the mounts
helper (`team/scripts/lib/container_mounts.sh`) therefore adds a user-namespace
mapping to the run arguments, so the in-container user owns the operator's
files. Under docker the arguments carry no mapping and are unchanged. Under
podman, `--init` also needs the engine's init binary (`catatonit`) on the host.
An absent `[docker]` section or a blank value falls back
to `docker` with no error; a configured value that is not an executable on `PATH`
fails loud, naming both the `docker_exe` key and the offending value. See
`team/scripts/lib/docker_engine.sh` for the resolution rules. `container-up.sh`,
`container-down.sh` and `container-status.sh` resolve the engine from the same
key, and `scripts/container-build.sh` uses it as its default for `--engine`.

---

## The mount contract, from the operator's side

[`docker/entrypoint.sh`](../docker/entrypoint.sh) checks three conditions before
it gives you a shell, in this order. Each failure exits 1 and prints a
three-line block on stderr: `error:` a stable key, `message:` what is wrong and
the offending path, and `remedy:` one command you run **on the host**, from the
root of a pgai-agent-kanban checkout. It never starts a degraded shell and lets you
discover the problem later. For example, with an empty directory mounted as
the kanban root (message shortened):

```text
error:   entrypoint.root_not_install
message: entrypoint.sh refused: '/srv/empty' is not an install.sh-populated kanban install: scripts/pseudocron.py is missing. ...
remedy:  PGAI_AGENT_KANBAN_ROOT_PATH="$HOME/pgai_agent_kanban" ./install.sh --no-system-cron && PGAI_AGENT_KANBAN_ROOT_PATH="$HOME/pgai_agent_kanban" team/scripts/container-shell.sh --kanban-root "$HOME/pgai_agent_kanban" --image-tag pgai-kanban:latest
```

Every remedy that starts the launcher has the same shape: the root both
exported and passed as `--kanban-root`, and `--image-tag pgai-kanban:latest`,
the default tag (see [Build](#build)). Run from a
checkout in a shell that exports nothing, it gets past the launcher's root
bootstrap. If you built under another tag, name that one instead.

You will normally never see any of these, because `container-shell.sh` satisfies
all three. They fire when you invoke the container engine directly, when you
point the launcher at the wrong directory, or when a mount silently did not
happen.

| Error key | What it means | Printed remedy |
|---|---|---|
| `entrypoint.kanban_root_missing` | `PGAI_AGENT_KANBAN_ROOT_PATH` is unset or names no directory — usually a mount that did not happen. | `PGAI_AGENT_KANBAN_ROOT_PATH="$HOME/pgai_agent_kanban" team/scripts/container-shell.sh --kanban-root "$HOME/pgai_agent_kanban" --image-tag pgai-kanban:latest` — install.sh's default; name your own install if it lives elsewhere. |
| `entrypoint.kanban_root_access_denied` | The kanban root exists, but its owner and mode deny this container user read, write or search on it, or it cannot search a folder above it. Under docker this is usually a host user id that differs from the image's; the message names both ids. | When the folder belongs to another ordinary uid: `docker/build.sh debian --uid <owner uid> --gid <group id>` followed by the launch command, rebuilding the image for those ids (a group id of 0 or one that cannot be read is left out; podman is named as the other way out). When it belongs to root (uid 0), for which no image is built: install and launch as an ordinary host user, the same remedy as `entrypoint.root_not_install`. When it belongs to the container user and its mode denies it: `chmod u+rwx <folder>`. |
| `entrypoint.kanban_root_read_only` | The kanban root's owner and mode let this container user read, write and search it, yet a write is refused: the root is mounted read-only (a bind mount given `:ro`, or a read-only file system). No mode change can lift that, so no `chmod` is suggested. | `PGAI_AGENT_KANBAN_ROOT_PATH=<kanban-root> team/scripts/container-shell.sh --kanban-root <kanban-root> --image-tag pgai-kanban:latest`: the launcher mounts the root writable. The message adds `--volume <kanban-root>:<kanban-root>` — the bind mount without `:ro` — for driving the engine by hand. |
| `entrypoint.home_missing` | `HOME` is unset or names no directory, so the login shell would source no dotfiles and the provider CLI would find no credentials. | `PGAI_AGENT_KANBAN_ROOT_PATH=<kanban-root> team/scripts/container-shell.sh --kanban-root <kanban-root> --image-tag pgai-kanban:latest`, with the kanban root the container was given. The launcher mounts and exports your host `$HOME`; the message adds `-v "$HOME:$HOME" -e "HOME=$HOME"` for driving the engine by hand. |
| `entrypoint.root_is_checkout` | You mounted a git checkout: helpers were found at `team/scripts/` (checkout layout) instead of `scripts/` (install layout). | `cd <checkout> && PGAI_AGENT_KANBAN_ROOT_PATH="$HOME/pgai_agent_kanban" ./install.sh --no-system-cron && PGAI_AGENT_KANBAN_ROOT_PATH="$HOME/pgai_agent_kanban" team/scripts/container-shell.sh --kanban-root "$HOME/pgai_agent_kanban" --image-tag pgai-kanban:latest`, with the mounted checkout's path: install from it, then mount the install. |
| `entrypoint.root_not_install` | The mounted directory is neither an install nor a checkout — an empty directory, a wrong path, or a partial copy. | The same install-then-launch command without the `cd`, run from the root of any checkout. |

The last two are the same check reported two ways. The entrypoint looks for
`scripts/pseudocron.py`, and when it is absent it tells you which of the two
situations you are in so the fix is unambiguous.

---

## One heartbeat: pseudocron in the container

The workspace container gives you a shell; it does not schedule anything.
Starting the scheduler is your job — and the rule that matters here has no equivalent on a
host:

> **A host crontab plus an in-container scheduler is two heartbeats on one
> board.**

The kanban root is bind-mounted at the *same path* inside the container as
outside it. A crontab on the host and a pseudocron inside the container are not
two independent systems; they are two schedulers firing wake jobs at the same
install, the same queues, the same task folders. Work gets pulled twice, agents
collide, and the logs read like a haunting. The ritual below exists to guarantee
exactly one heartbeat.

The ritual is for the workspace shell. On the detached path `container-up.sh`
performs it for you: it refuses to start while the host crontab carries this
kanban root's wake lines, and it starts one scheduler and never a second. See
[Run the kanban in a container](#run-the-kanban-in-a-container).

**1. Keep the host crontab off.** You already did this if you installed the
volume with `--no-system-cron`, which leaves the host crontab untouched. Confirm
it on the host:

<!-- doc-lint: skip — reads the invoking operator's real crontab and is expected to exit non-zero on a host with none installed; the harness must not treat either outcome as a verdict -->
```bash
crontab -l
```

"no crontab for …" is the answer you want. If a kanban crontab is installed
instead, back it up and remove it before going further — see
[pseudocron.md](pseudocron.md), which owns the host-side procedure.

**2. Start exactly one scheduler, by hand, inside the workspace shell.** This is
step 7 of the board-up path. Run it in the container, where
`PGAI_AGENT_KANBAN_ROOT_PATH` is already set and the working directory is the
kanban root:

<!-- doc-lint: skip — starts a real scheduler process inside a running container with a live tmux server; cannot run verbatim in the harness -->
```bash
tmux new -d -s pseudocron \
  "bash -c 'python3 \"$PGAI_AGENT_KANBAN_ROOT_PATH/scripts/pseudocron.py\" 2>&1 \
    | { trap \"\" HUP; exec tee -a \"$PGAI_AGENT_KANBAN_ROOT_PATH/logs/pseudocron.log\"; }; \
    exit \"\${PIPESTATUS[0]}\"'"
```

One session, one process: the command `container-up.sh` runs, with the
scheduler's output in the session's pane and appended to the log. If you launch a second workspace shell against the same
volume, do not start a second pseudocron in it: the first holds the kanban
root's scheduler lock, so the second start is refused
(`pseudocron.already_running`, exit 3) before it fires anything.

**3. Confirm the single heartbeat.** In the container:

<!-- doc-lint: skip — tails a live scheduler log inside a running container; the log exists only once pseudocron is running -->
```bash
tail -f "$PGAI_AGENT_KANBAN_ROOT_PATH/logs/pseudocron.log"
```

On startup pseudocron logs two banner lines — `pseudocron starting: N jobs loaded
from …` and `pseudocron starting: N vars loaded from …`. A `vars loaded` count
of `0` is what a fresh install logs, not a fault: the installed `pseudocron.env`
sets nothing and the jobs run on the scheduler's own environment. Each minute a
job is due, the scheduler then logs one `fired (minute=NN)` line per job due
that minute. One line per job due is a healthy board; the same job fired twice
in one minute is the problem this section exists to prevent.

Because these are the ordinary host commands, everything [pseudocron.md](pseudocron.md)
says applies unchanged — the wake logs under `logs/`, the per-agent wake locks,
and the `HALT` file on the volume all behave identically inside the container.

---

## The dashboard

Also yours to start, with the same command as on a host, inside the workspace
shell:

<!-- doc-lint: skip — builds and attaches a tmux session; requires a live tmux server and an interactive terminal the harness does not provide -->
```bash
scripts/dashboard/create.sh
```

`Ctrl-b d` detaches without stopping it; `scripts/dashboard/attach.sh`
re-attaches. The dashboard reads the mounted volume, so it survives the container
exactly as the scheduler does: kill the container and the tmux session dies with
it, but nothing it was displaying is lost. See [dashboard.md](dashboard.md).

---

## Related documents

- [dashboard.md](dashboard.md) — the tmux dashboard, window by window.
- [operator-commands.md](operator-commands.md) — `cold-build-now.sh` and the rest of the deep-verify command surface.
- [HOW_TO.md](../HOW_TO.md) — install, configure, and daily operation on a host.
- [pseudocron.md](pseudocron.md) — the scheduler you start inside the shell, from the host's side.
- [operator-troubleshooting.md](operator-troubleshooting.md) — when something looks wrong.

The last two, like this document, ship in the repository checkout only.
