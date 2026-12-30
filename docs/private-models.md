# Private model servers

The kanban never talks to a model itself: every model call is a run of the
provider CLI (`claude` or `codex`) in the environment a wake builds from the
root's `shell-env`, `claude-env` and `secrets`. To use a model server of your
own, point that CLI at it. The kanban needs no setting for the server's
address.

Checked against Claude CLI 2.1.296 and Codex CLI 0.162.1, the versions pinned
in `docker/cli-versions.env`. Re-check the names below after a CLI upgrade.

## Claude CLI at a private server

| What | Where | Example |
|---|---|---|
| Server address | `claude-env` | `export ANTHROPIC_BASE_URL="https://models.example.com"` |
| Token | `secrets` | `export ANTHROPIC_AUTH_TOKEN="YOUR-SERVER-TOKEN-HERE"` |
| Model names | `kanban.cfg [models.claude]` | `default = my-model` |

The CLI sends the token as an `Authorization: Bearer` header and uses it in
place of the `claude login` credentials, in either `ai_auth_mode`. Both lines
ship commented out in `claude-env_example` and `secrets_example`.

## Codex CLI at a private server

The provider entry goes in the Codex configuration file a wake reads:
`$CODEX_HOME/config.toml`, else `~/.codex/config.toml`.

```toml
model_provider = "private"

[model_providers.private]
name = "Private server"
base_url = "https://models.example.com/v1"
wire_api = "responses"
env_key = "PRIVATE_MODEL_KEY"
```

The CLI refuses a table without `name`. `env_key` names the variable that
holds the key; the CLI sends its value as an `Authorization: Bearer` header.
Export that variable in `secrets`:

```bash
export PRIVATE_MODEL_KEY="YOUR-SERVER-KEY-HERE"
```

The model names go in `kanban.cfg [models.codex]`. Codex 0.162.1 refuses
`wire_api = "chat"` and posts to `<base_url>/responses`, so the server must
offer the Responses API.

## A server that asks for no key

Set a token anyway, with any value; the server can ignore it.

- **Claude:** without `ANTHROPIC_AUTH_TOKEN` (or a `claude login`), the CLI
  reports itself logged out and the wake refuses to dispatch. With
  `ANTHROPIC_BASE_URL` set and `ANTHROPIC_AUTH_TOKEN` empty, the refusal, its
  log line and its inbox entry name `ANTHROPIC_AUTH_TOKEN` and the root's
  `secrets` and `claude-env` as the place to set it, any value if the server
  asks for none, and ask for no login.
- **Codex:** the CLI itself needs no key when the table has no `env_key`, but
  then `provider-status.sh` asks `codex login status`, which answers
  `Not logged in`, and reports the provider not ready; keep `env_key` and
  give its variable any value.

## Where the server can be

Anywhere the host that runs the wakes can reach: another machine, the same
network, a tunnel, or the host itself. A server on the loopback address
(`127.0.0.1`) of a host that runs the kanban in a container is not reachable
from that container on the default network
([docker.md](docker.md#what-the-container-isolates-and-what-it-does-not)).

## What leaves the machine

| Where | What it contacts |
|---|---|
| Wake dispatch, and the commands that call a model outside a wake (`po-agent.sh`, `project-summary.sh --llm`, `canary-subagent-prompt.sh`) | The provider CLI, at its configured address only |
| The Codex model check before a wake dispatches | The same address, through the same CLI |
| The login check (`claude auth status`, `codex login status`, the key-variable check) | Nothing: local |
| Release steps | The project's git remote; nothing with `push_to_remote = false` in `project.cfg` |
| The code graph, first use of a language | Downloads that language's grammar once; to build offline, fetch the grammars ahead of time ("On a host that builds offline" in [OPERATIONS.md § Code graph](OPERATIONS.md#code-graph)) |
| Image builds ([docker.md § Build](docker.md#build)) | Need the network, on the build host |
| The provider CLI's own update check and usage reporting | The CLI's, not the kanban's: see below |

The CLIs' own traffic is theirs to switch off:

- **Claude:** in `claude-env`, `export DISABLE_AUTOUPDATER=1` turns off its
  automatic updates, and `export CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1`
  stops usage reporting and other nonessential traffic (`claude auth status
  --json` then shows `"analyticsDisabled": true`).
- **Codex:** in its `config.toml`, `[analytics]` with `enabled = false` turns
  analytics off. Its help names no switch for the update check.

## How to check

**The configuration.** `provider-status.sh` asks each CLI in the environment a
wake has ([OPERATIONS.md § Checking a provider](OPERATIONS.md#checking-a-provider-provider-statussh)):

<!-- doc-lint: skip — requires a live kanban root with a configured provider -->
```bash
"$PGAI_AGENT_KANBAN_ROOT_PATH/scripts/provider-status.sh"
```

For Codex at a key-based provider the login line reads
`key provider (PRIVATE_MODEL_KEY set)` and the command exits 0. With the
variable unset or empty the line names it and the files to export it in, and
the command exits 3. This shows the configuration, not that the server
answers: the status contacts no server.

**The traffic.** Run one model call of each kind and look for it in the
private server's own request log:

<!-- doc-lint: skip — requires a live kanban root and a reachable model server -->
```bash
"$PGAI_AGENT_KANBAN_ROOT_PATH/scripts/po-agent.sh" my-brief.md --output ./drafts
"$PGAI_AGENT_KANBAN_ROOT_PATH/scripts/project-summary.sh" --project my-project --llm
```

The first is a PO draft: it writes the expanded document to `./drafts/` and
creates no ticket. The second makes one call per summarized item.

**The code.** In a checkout of the kanban repository, this prints nothing: no
product code names a public provider address.

<!-- doc-lint: skip — runs in a repository checkout, and git grep exits 1 when it finds nothing -->
```bash
git grep -nE 'api\.anthropic\.com|api\.openai\.com' -- 'team/*.py' 'team/*.sh' ':!team/tests' ':!team/pgai_agent_kanban/api/tests'
```

## Two things to know

- A provider CLI you type by hand in a shell does not get the kanban's
  settings unless that shell sources the same `shell-env`, `claude-env` and
  `secrets`.
- The cost report compares with public prices (`token_pricing.json`, or the
  cost the CLI reports), not with what your server costs
  ([OPERATIONS.md § Tracking Token Costs](OPERATIONS.md#tracking-token-costs)).
