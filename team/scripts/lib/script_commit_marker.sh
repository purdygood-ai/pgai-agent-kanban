#!/usr/bin/env bash
# team/scripts/lib/script_commit_marker.sh
#
# The fixed marker every kanban script writes on a commit it makes directly
# on an RC branch, so the commit is told apart from one an operator placed
# there by hand. The marker is a git trailer in the commit message's last
# paragraph:
#
#   Kanban-Script-Commit: <step>
#
# The key is fixed and the same for every project; <step> names the writing
# step (for example measured-pace-refresh). OVERWATCH's resolution matrix
# reads the key through git's own trailer parser
# (operator_commit_in_rc_lineage, pgai_agent_kanban/overwatch/
# resolution_matrix.py, SCRIPT_COMMIT_TRAILER_KEY) and does not count a
# commit carrying it toward operator_commits_in_lineage. A commit made by
# hand never carries it, so it still counts.
#
# Public entry point
# -------------------
#   script_commit_trailer <step>
#       Prints the trailer line for <step>. Pass it to git commit as its own
#       -m paragraph, after the subject, so git reads it as a trailer:
#         git commit -m "<subject>" -m "$(script_commit_trailer measured-pace-refresh)"
#
# No dependencies; reads no globals. Safe to source more than once.

# Guard against double-sourcing.
if declare -F script_commit_trailer >/dev/null 2>&1; then
  return 0
fi

# The trailer key. resolution_matrix.SCRIPT_COMMIT_TRAILER_KEY holds the
# same string; tests/unit/test_resolution_matrix.py checks they agree.
SCRIPT_COMMIT_TRAILER_KEY="Kanban-Script-Commit"

# Usage: script_commit_trailer <step>
script_commit_trailer() {
  printf '%s: %s\n' "$SCRIPT_COMMIT_TRAILER_KEY" "${1:-script}"
}
