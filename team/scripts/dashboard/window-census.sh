#!/usr/bin/env bash
# window-census.sh
# Operator CLI over the dashboard window census
# (team/config/dashboard_windows.census). Prints the window list the
# tmux dashboard (create.sh) builds, read through the shared bash reader
# (team/scripts/lib/dashboard_window_census.sh) rather than re-parsing the
# census file itself.
#
# Usage:
#   window-census.sh --list
#   window-census.sh --panes <tmux_index> [<variant>]
#   window-census.sh --redraw <tmux_index> [<variant>]
#   -h, --help    Show this help and exit
#
# Flags:
#   --list                     Print "<tmux_index> <name> [variant]" one
#                              window per line, in tmux creation order.
#   --panes <tmux_index> [<variant>]
#                              Print "<pane_seq> <script>" one pane per
#                              line for the named window. <variant>
#                              defaults to "-" (the only variant most
#                              windows have; operator needs "merged" or
#                              "split", drill-N "release" or "document").
#   --redraw <tmux_index> [<variant>]
#                              Print "<pane_seq> <redraw>" one pane per
#                              line for the named window: when a visible
#                              pane re-renders ("change", "change+slow",
#                              "periodic"), or "-" for a pane with no
#                              refresh loop. <variant> defaults as for
#                              --panes.
#
# Exit codes:
#   0  success
#   1  usage error (unknown flag, missing argument)
#   2  no window matches the requested tmux_index/variant

set -euo pipefail
# -h/--help prints the header comment above and exits 0 before anything
# else runs: no kanban root is resolved and no argument is read as data.
# shellcheck source=../lib/header_help.sh
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/../lib/header_help.sh"
header_help_exit_if_requested "${BASH_SOURCE[0]}" "$@"

SCRIPT_DIR="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"
# shellcheck source=../lib/dashboard_window_census.sh
source "${SCRIPT_DIR}/../lib/dashboard_window_census.sh"

_usage() {
  # shellcheck source=../lib/header_help.sh
  source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/../lib/header_help.sh"
  header_help_print "${BASH_SOURCE[0]}"
}

if [[ $# -eq 0 ]]; then
  _usage
  exit 1
fi

case "$1" in
  --list)
    kind_idx=0
    while IFS=$'\t' read -r kind idx name variant _count; do
      [[ "$kind" == "W" ]] || continue
      if [[ "$variant" == "-" ]]; then
        echo "${idx} ${name}"
      else
        echo "${idx} ${name} [${variant}]"
      fi
    done < "$(dwc_census_path)"
    ;;
  --panes)
    if [[ $# -lt 2 ]]; then
      echo "ERROR: --panes requires <tmux_index>" >&2
      _usage
      exit 1
    fi
    target_index="$2"
    target_variant="${3:-"-"}"
    lines="$(dwc_pane_scripts "$target_index" "$target_variant")"
    if [[ -z "$lines" ]]; then
      echo "ERROR: no panes found for tmux_index=${target_index} variant=${target_variant}" >&2
      exit 2
    fi
    echo "$lines"
    ;;
  --redraw)
    if [[ $# -lt 2 ]]; then
      echo "ERROR: --redraw requires <tmux_index>" >&2
      _usage
      exit 1
    fi
    target_index="$2"
    target_variant="${3:-"-"}"
    lines="$(dwc_pane_redraw "$target_index" "$target_variant")"
    if [[ -z "$lines" ]]; then
      echo "ERROR: no panes found for tmux_index=${target_index} variant=${target_variant}" >&2
      exit 2
    fi
    echo "$lines"
    ;;
  *)
    echo "ERROR: Unknown argument: $1" >&2
    _usage
    exit 1
    ;;
esac
