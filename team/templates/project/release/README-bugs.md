# Bug Reports

Filed by TESTER or operators. Used by the discovery pipeline (Step 1) to
produce patch RCs.

Naming: `BUG-NNNN-<slug>.md` or, date optional, `BUG-NNNN-YYYYMMDD-<slug>.md`
— sequential numbering, never reused.

`## Status` field is authoritative: `open` | `running` | `needs-operator` |
`done` | `wont-do` | `duplicate`. Cache is in `tasks/queues/bug_backlog.md`.

`## Category` field classifies the change; in the release notes a bug report
is listed under Bug Fixes whatever its Category names.
Valid values: `feature` | `bugfix` | `breaking` | `deprecation` | `removal` |
`docs` | `misc`. Default: `misc` (used when field is absent).
