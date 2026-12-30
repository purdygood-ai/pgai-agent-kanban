# docs/ — Operator Documentation Index

Every operator-facing page lives here. Nothing important is reachable
only by directory listing. Start at the row that matches the task in
front of you.

## Routing table

| Page | When to read it |
|---|---|
| [OPERATIONS.md](OPERATIONS.md) | The operator walkthrough — HALT commands, dashboard/metrics tours, RC recovery, provider switch, project bootstrap. Companion to `team/SOP-core.md`; NOT part of the agent read order. |
| [operator-api.md](operator-api.md) | Start or query the localhost HTTP API; wire up the UI or a `curl` client. **Experimental** — full automated coverage; contract published (current ICD version in [`api/ICD_VERSION`](api/ICD_VERSION)); operator field-testing in progress; surfaces may be refined. |
| [operator-api.md § 9 ICD](operator-api.md#9-icd--the-published-api-contract) | The published API contract (`docs/api/icd.json`): version semantics, pinning guidance, regeneration command, additive-only promise, and the supported-version table. |
| [operator-commands.md](operator-commands.md) | Every operator command, every flag, worked examples. |
| [OPERATIONS.md § Code graph](OPERATIONS.md#code-graph) | The code graph: what it indexes, what `scripts/code-graph.sh` answers, what a dispatch tells the agent, its cache and its `[codegraph]` keys. |
| [../team/workflows/README.md](../team/workflows/README.md) | The workflow-type plugin surface — manifest, hooks, optional `pipeline.yaml`. |
| [creating-a-workflow.md](creating-a-workflow.md) | Author a new workflow-type plugin end-to-end (live-operator and contributor paths). |
| [tutorial-first-workflow.md](tutorial-first-workflow.md) | The worked companion to `creating-a-workflow.md`: build and run a throwaway workflow type once. |
| [read-order-manifests.md](read-order-manifests.md) | The per-role governance manifests (`read-order/<role>.txt`): format, resolution, the composer contract, the byte budgets, and how to add or remove a document from a role's wake. |
| [pseudocron.md](pseudocron.md) | Run the chain on a host where cron is unavailable or unwanted. |
| [docker.md](docker.md) | Run the kanban in a container workspace (Debian, Rocky Linux 9 and claude-abliterated flavors), and what the container does and does not isolate. |
| [private-models.md](private-models.md) | Point the Claude or Codex CLI at a model server of your own: what to set and in which file, what leaves the machine, and how to check it. |
| [codex-known-issues.md](codex-known-issues.md) | Rough edges in the experimental Codex/OpenAI lane. |
| [po-briefs.md](po-briefs.md) | The PO agent's operator guide — briefs, draft mode, batch workflow. |
| [overwatch.md](overwatch.md) | OVERWATCH condensed: the decision wake (verb, inbox, runaway, none), the operator inbox, the runaway detector, HALT provenance and chain-HALT clearing. |
| [operator-troubleshooting.md](operator-troubleshooting.md) | Six common symptoms (slow chain, slow dashboard, RC stuck, near-identical bundles piling up, work vanished, a heavy co-hosted workload) and enabling debug logs. |
| [quarantine-recovery.md](quarantine-recovery.md) | Recover files quarantined by intake. |
| [disk-hygiene.md](disk-hygiene.md) | Log rotation, artifact cleanup, worktree pruning. |
| [dashboard.md](dashboard.md), [DASHBOARD-PANES.md](DASHBOARD-PANES.md) | The tmux dashboard: metrics window and the pane inventory. |
| [projects-cfg.md](projects-cfg.md) | The project registry format. |
| [public-contract.md](public-contract.md) | Stable-surface guarantees: what changes only with a major version. |
| [coding-standards.md](coding-standards.md) | The authoritative coding-standards directives — every code-producing role in the shop, and every project the kanban builds, follows this list. |
| [test-authoring-guidelines.md](test-authoring-guidelines.md) | How tests in this kanban are written and judged: the six authoring anti-patterns, the contracts binding a test that reaches outside its own process, the skip-cites-a-real-bug rule, the test-fidelity checklist, the canonical live-install safety rule for state-mutating scripts an agent invokes by hand, and the two gated test scripts. Agent-facing; named from `team/roles/TESTER.md` and `team/roles/CODER.md`. |
| [inherited-environment-exposure-survey.md](inherited-environment-exposure-survey.md) | How widely the inherited-subprocess-environment shape appears across `team/tests/`, the commands that reproduce the count, and why the figure is an exposure count rather than a defect count. Read it before proposing work against the environment-coupling class; the rule it supports is anti-pattern 2 in `test-authoring-guidelines.md`. |
| [cm-release-reference.md](cm-release-reference.md) | The long-form reference behind eleven passages of `team/roles/CM.md`: local-only mode, historical release state, the approval gate's dashboard surfaces, the system-breaking HALT classes, the release-notes status stamp, the known-issue ship, the ship posture, release hooks, HALT-AFTER, the DEEP-VERIFY tier, and bundled-item promotion. It also carries two mechanisms the role file has no passage for: the post-release archive, and the CM scripts' re-entry, close marker and exit codes. Agent-facing; named from the role file. |
| [tester-verification-reference.md](tester-verification-reference.md) | The long-form reference behind six passages of `team/roles/TESTER.md`: deep-verify freshness reporting in full, the Path C document shapes, the anti-patterns list, autonomous-criterion expectations, CODER's `## Stale Literal Risks` section, and verification scope. |
| [hybrid-shop-setup.md](hybrid-shop-setup.md) | Configure a shop where humans and agents share the same repo. |
| [promotion-playbook.md](promotion-playbook.md) | Promote an internal release to the public repository: the operator's explicit step after the chain ships. |
| [blocking-site-census.md](blocking-site-census.md) | Every gate, guard and refusal in the shipped code, its class, and the Locator Index the census lint reads. |
| [quickref/](quickref/) | Printable HTML cheat sheets: the kanban overview and the two demo walkthroughs. |
| [../release-notes/](../release-notes/) | One file per shipped version; `## Status` stamped `FUNCTIONAL`, `KNOWN-BUGS`, or `NON-FUNCTIONAL` at release time. |

## Upgrades

`upgrade.sh` runs two phases: a stable Phase-1 bootstrap in the installed
tree, then Phase-2 in the dev tree. Both the top-level
[README.md](../README.md) (Feature census) and
[pseudocron.md](pseudocron.md) cover the crontab prompt and the
`--wake-tier` flag. If an upgrade wedges the install, see
[operator-troubleshooting.md](operator-troubleshooting.md) first.
The settings that accept only `true` or `false`, and what another spelling
does now, are listed with a command that finds such spellings in
[HOW_TO.md, "Settings are read more strictly"](../HOW_TO.md#settings-are-read-more-strictly)
in the source checkout.

## Release notes

The `../release-notes/` directory carries one file per shipped version.
`## Status` is stamped `FUNCTIONAL`, `KNOWN-BUGS`, or `NON-FUNCTIONAL` at
release time — see the top-level [CHANGELOG.md](../CHANGELOG.md) for the
canonical release history.

## Not in this index

The install-and-daily-operation walkthrough lives at
[../HOW_TO.md](../HOW_TO.md); architecture lives at
[../ARCHITECTURE.md](../ARCHITECTURE.md). Both are top-level, not under
`docs/`, because they are read before you dig into the docs tree.
