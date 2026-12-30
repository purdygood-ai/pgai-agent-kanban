# Priority Items

Operator-authored out-of-cycle requests (not bugs). Bundled by the discovery
pipeline (Step 2).

Naming: `PRIORITY-NNNN-<slug>.md`. `## Status`: `open` | `running` |
`needs-operator` | `done` | `wont-do` | `duplicate`.
Cache: `tasks/queues/priority_backlog.md`.

`## Category` field classifies the change for release notes generation.
Valid values: `feature` | `bugfix` | `breaking` | `deprecation` | `removal` |
`docs` | `misc`. Default: `misc` (used when field is absent).
