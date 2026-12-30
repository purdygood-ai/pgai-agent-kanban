# Provider, model, effort, model server, container

Read this when: no agent starts; a provider refuses, is logged out or is paused; the operator wants another provider, model or effort; the operator wants API-key use, or a model server of their own; the kanban runs, or should run, in a container.

`<root>` is the install root, `<provider>` is `claude` or `codex`, `<role>` one of `pm`, `coder`, `writer`, `tester`, `cm`, `po`.

## Is the provider ready?

```bash
bash scripts/provider-status.sh          # exit 0 ready, exit 3 not ready
bash scripts/provider-status.sh --json
```

One block per provider, then one `scheduler:` line. In each block:

| Line | Reads | If it is wrong |
|---|---|---|
| tool | The CLI's path and version; `(not on the scheduler's PATH)` when the scheduler cannot find it. | Not installed: the operator installs the CLI. Not on the scheduler's `PATH`: the line prints the `export PATH` line to add to `<root>/shell-env`. |
| login | `logged in`, `not logged in` or `unknown`, and the method. For Codex with a key of its own: `key provider (<VARIABLE> set)`, or the same with `not set or empty` and the files to export it in. | The operator logs in from their own shell: `claude` (then log in) or `codex login`. You do not. With a model server of your own the fix is the token or key, not a login (below). |
| paused | Only while a usage-limit pause is in force, with the time it ends. | Nothing: dispatch resumes by itself at that time. |
| model, effort | What the next dispatch would use. | Below. |
| sessions | The agent sessions running now, each with its role and task ID. | Half of "the quiet test" in the main file, for the whole install or for one project. |

A `warning:` line that names a syntax error in `secrets` or `claude-env` means no tool was asked, and the provider reads not ready: the operator corrects that file, at the line the message gives. The tools then read `not installed`; ignore that until the file is corrected. Wakes load the same two files and stop on the same error. For `secrets`, leave a printed `bash -n` command to the operator: its output shows the bad line.

One provider is active for every project: `kanban.cfg` `[providers] active`.

## A provider that refuses

A provider that rejects a run keeps rejecting until the cause is fixed, so the kanban says so once: a `WARNING` line in the wake log, one inbox entry in the project, and the refusal inside the cause of `why.sh --project <name>`. The label tells you whose job the fix is:

| Label | Means | Fix |
|---|---|---|
| `auth` | The login or API key is not accepted. | The operator logs in again, or corrects the key in `<root>/secrets`. For Codex with a key of its own, the remedy names the variable to correct and no login. |
| `model_not_found` | The provider does not know the model asked for. | The remedy prints the model and role. Set that role's model (below) to one the provider accepts. |
| `forbidden` | The login or key may not use that model. | Set a model it may use, or the operator gives the account access. |

After the fix: `provider-status.sh`, then close the inbox entry with the command it prints. The refusal leaves `why.sh` after the next wake whose agent runs. A usage limit is not a refusal; it is the pause above.

**The check before a task.** A wake dispatches nothing while this check fails: the tasks stay queued, the wake log reads `model-preflight FAILED`, and one inbox entry for that project and role (source `wake`) gives the fix. The entry carries no error key: `wake.model_preflight_failed` is in the wake log only. The next wake checks again. For Claude it asks only whether the CLI is logged in, and new enough when an earlier run found it too old for the model. For Codex it is one short model call, and a pass is remembered for an hour as shipped (`[wake] model_preflight_ttl_seconds`). Change the model only when the remedy says so; a timeout or a lost network is not the model's fault.

## Change the provider

```bash
bash scripts/provider-status.sh                        # is the other provider installed and logged in?
bash scripts/install-agents.sh --provider <provider>   # its agent files, if not yet in its home
bash scripts/switch-provider.sh --provider <provider>
```

`switch-provider.sh` refuses when that CLI is not on `PATH`. The next wake uses the new provider; a task already running finishes on the old one. A setting one provider has no equivalent for is reported, not dropped silently (`docs/OPERATIONS.md`, "Every setting, on every provider").

When the other provider is to use a model server of the operator's own, set that up first: address, key and model names ("A model server of your own" below). Then the three commands above, then the real call described there, which runs on the active provider. To keep tasks off the server until that call has worked, `halt-global.sh` first: a halt does not stop `po-agent.sh`.

## Change a model

Edit `<root>/kanban.cfg`. Each provider has its own section:

```ini
[models.claude]
default = <model name>
pm =
coder =
writer =
tester =
cm =
po =
```

`[models.codex]` has the same keys. Both also take `summary`, which is not a role: it is the model `project-summary.sh --llm` uses, and empty means `default`. A role key left empty uses `default`. The model a task gets is, first match wins: a `## Model Override` in that task's README, the role's key, the section's `default`, the CLI's own default. Model names are the provider's identifiers; take them from the operator, not from memory. An exported `PGAI_<ROLE>_MODEL` variable (role in capitals) wins over the file.

The change counts from the next wake. Check with `provider-status.sh`; a wrong name shows up as a `model_not_found` refusal on the first task.

## Change the effort

`kanban.cfg` `[providers] llm_effort` sets it for every role; it ships commented out, which leaves the CLI's own default. Accepted values: for `claude`, `low`, `medium`, `high`, `xhigh`, `max`; for `codex`, `minimal`, `low`, `medium`, `high`, `xhigh`. For one role, export `PGAI_<ROLE>_EFFORT` in `<root>/shell-env`; it wins over the file. Higher effort costs more tokens per task, so say so when asked to raise it.

## API-key use

`kanban.cfg` `[providers] ai_auth_mode` is `oauth` (the CLI's own login, as shipped) or `apikey`. With `apikey` the operator copies `<root>/secrets_example` to `<root>/secrets`, sets mode 600 and puts the key there. You may set `ai_auth_mode`; you never open or write `secrets`.

## A model server of your own

The kanban never talks to a model itself. Every model call is a run of the provider CLI, in the environment made of `<root>/shell-env`, `<root>/claude-env` and `<root>/secrets`. So a private server or a gateway is set in that CLI's own settings, and no kanban key holds its address. It then serves every project on the install.

| | Claude CLI | Codex CLI |
|---|---|---|
| Address | `<root>/claude-env`: `export ANTHROPIC_BASE_URL="https://models.example.com"` | `base_url` in the CLI's `config.toml` (below) |
| Token or key | `<root>/secrets`: `export ANTHROPIC_AUTH_TOKEN="<token>"`. It is used in place of the `claude` login, whatever `ai_auth_mode` says. | `<root>/secrets`: `export PRIVATE_MODEL_KEY="<key>"`, the variable `env_key` names |
| Model names | `kanban.cfg` `[models.claude]` | `kanban.cfg` `[models.codex]` |

Codex reads `$CODEX_HOME/config.toml` when that variable is set, else `~/.codex/config.toml`:

```toml
model_provider = "private"

[model_providers.private]
name = "Private server"
base_url = "https://models.example.com/v1"
wire_api = "responses"
env_key = "PRIVATE_MODEL_KEY"
```

The CLI refuses the table without `name`, and refuses `wire_api = "chat"`: the server must offer the Responses API.

- **Who writes what.** The operator writes the token or key into `secrets`; you never ask for it, open the file or put the value anywhere else. `claude-env`, `kanban.cfg` and the CLI's `config.toml` hold no secret, and you may edit them on the operator's word. `config.toml` is in the provider's home, so their own Codex sessions use the server too.
- **`ANTHROPIC_API_KEY` is not the variable for this.** It is for `ai_auth_mode = apikey`; in the shipped `oauth` mode the `secrets` template unsets it. Have the operator use `ANTHROPIC_AUTH_TOKEN` and take the other line out.
- **Model names.** Set `default`, and every role key that is filled in, to names the server knows. The shipped names are the public provider's.
- **A server that asks for no key** still needs the variable, with any value. Without it the Claude CLI reports itself logged out; without `env_key` the Codex status reads `not logged in`. Either way the provider is not ready.
- **Where it can be.** Anywhere the machine that runs the wakes can reach. From inside the kanban's container, a server on the host's own `127.0.0.1` cannot be reached on the default network.
- **Cost.** The cost report uses public prices or what the CLI reports, not what the server costs.

**Check it.** First the settings, then one real call. The status shows no server address; for Claude it shows only that the CLI counts as logged in.

```bash
bash scripts/provider-status.sh                          # exit 0 ready, exit 3 not ready, exit 2 usage error; contacts no server
bash scripts/po-agent.sh <brief.md> --output <folder>    # one model session; then look for it in the server's own request log
```

The brief needs a `## Target Version` section with the version on a line of its own, as `vX.Y.Z`; without it `po-agent.sh` exits 1 and makes no call.

`canary-subagent-prompt.sh` is a check for one setting, not for the server. Run it before `kanban.cfg` `[providers] stack_in_system_prompt` is set to `true`, and after each update of the Claude CLI. It makes one model call with the Claude CLI, whichever provider is active: exit 0 `PASS`, exit 1 `FAIL` (leave the setting `false`), exit 2 it could not run.

| What the operator sees | Cause | Fix |
|---|---|---|
| `key provider (<VARIABLE> set)`, exit 0 | Codex is configured. Whether the server answers and takes the key is not known yet. | The real call above. |
| `key provider (<VARIABLE> not set or empty: ...)`, exit 3 | The wakes do not get the key. | The operator exports the variable in the file the line names. |
| `not logged in` for Codex with a server configured | The table was not used: `model_provider` names no table, the table has no `env_key`, or the file sets a top-level `profile`. A `warning:` that names `config.toml` means it is not valid TOML. | Correct `config.toml`. |
| `not logged in` for Claude with a server configured | `ANTHROPIC_AUTH_TOKEN` is not exported. The printed remedy still speaks of a login. | The operator exports the token in `secrets`. |
| `model-preflight FAILED` for Codex, tasks stay queued | The server did not answer in time, or refused the key. The inbox entry names the variable. | The server, the network, the key. The next wake checks again. |
| An `auth` or `model_not_found` refusal | The server refused the token, or does not know the model name. | The token, or the names in `[models.<provider>]`. |
| `API Error: Connection error` in a Claude task's log | The server cannot be reached. The wake blocks the task as a passing error and OVERWATCH requeues it, up to a limit. | The address in `claude-env`, the server, the network. |
| `claude` or `codex` typed by hand goes elsewhere, or is logged out | A plain shell does not load the kanban's files. | Nothing. `provider-status.sh` shows what a wake gets. |

`docs/private-models.md` in the checkout (not on the root) also lists everything else that contacts the network, and how to switch off each CLI's own update check and usage reporting.

## How long a task may run

`kanban.cfg` `[wake]`: `max_task_seconds` (5400 as shipped) is when a wake stops a task, `usage_limit_pause_seconds` how long a usage-limit pause lasts, `zero_progress_cap` how many wakes without progress before a task is blocked. Raise the first only when a project's certification run really needs longer.

## Running in a container

A host install with cron is the usual setup; the container is an option. The container holds the scheduler and the agents; the root stays on the host as a mounted directory, so every command in this skill still runs from the host. One rule decides most questions: one root, one scheduler. `docs/docker.md` in the kanban checkout (not on the root) is the full guide.

```bash
bash scripts/container-build.sh --list                      # the flavors, which images exist, what the default tag names
bash scripts/container-up.sh --flavor <flavor> --build      # build the image if missing, start the container with its scheduler, wait for the first heartbeat
bash scripts/container-status.sh                            # exit 0: running with a live scheduler; exit 3: not
bash scripts/container-shell.sh                             # a shell inside it
bash scripts/container-down.sh                              # soft stop: scheduler first, then waits for running agents, then removes it
```

- **What it needs.** A container engine (docker or podman) on the host, installed by the operator; `[docker] docker_exe` names it. The container mounts the operator's home folder, the root, the kanban's temp folder and each project's dev tree at the same paths as on the host. So the provider login made on the host is the one the agents use, with no second login inside, and the agents can reach everything in that home folder: say so before a first start.
- **Which flavor.** `debian` when the operator has no preference (the smallest image and the fastest build); `rocky9` for a shop that standardizes on a RHEL-compatible base. `container-build.sh --list` shows what the checkout declares, and `docs/docker.md` in the checkout describes the others.
- **First time.** Install on the host with `./install.sh --no-system-cron` so no host crontab exists, then `container-up.sh --flavor <flavor> --build`.
- **Moving from host cron.** First `halt-global.sh` and wait for the quiet test (main file), so no host wake is still working when the container's scheduler starts. `container-up.sh` refuses (exit 1) while the user's crontab carries this root's wake lines. Its remedy is one command that saves the crontab to a backup file and removes only this root's kanban lines. It edits the operator's crontab, so show it and run it on their word, then run `container-up.sh` again. When `container-status.sh` exits 0, `unhalt-global.sh`.
- **Moving back to host cron.** `container-down.sh`, then `install-crontab.sh --wake-tier <tier> --yes`.
- Without `--flavor` the image named in `kanban.cfg` `[docker]` is started. Without `--build` a missing image is refused, printing the same command with `--build`. `--rebuild` builds even when the image exists. Only the kanban's own images are started.
- Building reads the kanban checkout. `container-up.sh` has no option to name it: its `--build` finds the checkout from `PGAI_DEV_TREE_PATH` or `kanban.cfg` `[paths] dev_tree_path`, and is refused when neither is set. Then build first with `bash scripts/container-build.sh <flavor> --dev-tree <checkout>` and start with `container-up.sh --flavor <flavor>`. `container-build.sh --list` needs the checkout too: add `--dev-tree <checkout>` when neither is set. A build is heavy work for the host: do it only when asked. A refusal about the wrong file owner names the `--uid`, and where it matters the `--gid`, to build with.
- `container-down.sh` waits for running agents up to `[docker] container_stop_timeout_seconds` (1800 as shipped); `--now` skips the wait and cuts running tasks off. When the wait runs out it names what still runs and stops the container anyway, which also cuts the task off; a task may run longer than the wait (90 minutes against 30, as shipped). To be certain: `halt-global.sh`, wait until `container-status.sh` lists no session, then `container-down.sh`, and `unhalt-global.sh` after the next start. It never writes or removes a HALT, so a halted install is still halted when the container comes back.
- The host cannot see processes inside the container. `container-status.sh` lists the agent sessions running there (role and task), and `release-locks.sh` on the host shows a lock held inside as `held-elsewhere`; release such a lock from inside (`container-shell.sh`), not from the host.
- A container command that prints one `SKIPPED` line and exits 0 was run inside an agent's wake, where container commands are switched off. Run it from the operator's shell.
- After an upgrade, rebuild the images with the command the upgrade prints (`container-build.sh --all --latest <flavor> --dev-tree <checkout>`), then `container-up.sh`.
- `[docker]` in `kanban.cfg` also names the engine (`docker_exe`), the container (`container_name`), the image (`image`) and the shell prompt (`shell_prompt`).
