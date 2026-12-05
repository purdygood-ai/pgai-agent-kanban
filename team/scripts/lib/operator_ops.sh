#!/usr/bin/env bash
# team/scripts/lib/operator_ops.sh
# Shared prelude for operator CLI tools: an include guard and the path of
# the resolve_item shim.
#
# Source it with:
#   source "$(dirname "${BASH_SOURCE[0]}")/operator_ops.sh"
#
# DESIGN OVERVIEW
# ---------------
# This file holds no state-mutation logic and defines no op_* functions.
# Every operator state change -- the item verbs, the halt verbs and the
# queue-marker edits -- is Python, in pgai_agent_kanban.ops.write
# (team/pgai_agent_kanban/ops/write.py); the Functions block below maps each
# wrapper to its function. Sourcing this file gives a shell only the include
# guard and _OPERATOR_OPS_SHIM, the path of resolve_item_shim.py.
#
# Bash baseline: bash 5.1+ (RHEL 9 / Rocky 9).
#
# HALT operations
# ---------------
# halt, unhalt, halt_after, halt_global, unhalt_global are implemented in
# Python: pgai_agent_kanban.ops.write.  The halt*.sh CLI wrappers delegate
# directly to that module.  No bash op_halt* functions exist in this file.
#
# Functions
# ---------
#   No op_* functions are defined in this file.  The item verbs are
#   Python, in pgai_agent_kanban.ops.write (team/pgai_agent_kanban/ops/write.py),
#   and each CLI wrapper calls its function there directly:
#
#   wontdo.sh — wontdo_item()
#   delete.sh — delete_item()
#   close.sh  — close_item()
#   intake.sh — deposit_intake()
#
# Include guard
# -------------
# Double-sourcing is safe; the second source is a no-op.
#
# API stability
# -------------
# This module is a load-bearing foundation for all operator wrappers and the
# future REST adapter.  Add functions additively; do not rename or remove
# existing ones.

# ---------------------------------------------------------------------------
# Include guard: prevent double-loading in the same shell process.
# ---------------------------------------------------------------------------
if [[ -n "${_OPERATOR_OPS_SH_LOADED:-}" ]]; then
    return 0
fi
_OPERATOR_OPS_SH_LOADED=1

# ---------------------------------------------------------------------------
# Python resolve_item shim path.
# Callers resolve an item through the Python resolve_item() via this shim
# script.
# ---------------------------------------------------------------------------
_OPERATOR_OPS_SHIM="$(cd "${BASH_SOURCE[0]%/*}" && pwd)/resolve_item_shim.py"

# ---------------------------------------------------------------------------
# Queue/backlog marker edits
#
# The marker writers are Python: set_marker, remove_marker and their
# siblings in pgai_agent_kanban.ops.write, which reset, close, wontdo and
# delete all go through. No marker helper is defined in this file.
# ---------------------------------------------------------------------------


