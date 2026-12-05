#!/usr/bin/env bash
# team/scripts/harness/lib/setup-matrix-cells-plain.sh
#
# The plain cell of harness/setup-matrix-check.sh: the default setup, an
# install.sh with no options into the cell's home, then the probe list. It
# is also the pattern for a cell group's file: define one function per
# cell, which adjusts the cell (setup-matrix-cell.sh, "A cell may change
# these") before its install and adds its own assertions after the probe
# list, and register each cell with setup_matrix_register_cell.

[[ -n "${_SETUP_MATRIX_CELLS_PLAIN_SH_LOADED:-}" ]] && return 0
_SETUP_MATRIX_CELLS_PLAIN_SH_LOADED=1

setup_matrix_cell_plain() {
    setup_matrix_probe_install || return 1
    setup_matrix_probe_list || return 1
}

setup_matrix_register_cell plain setup_matrix_cell_plain "defaults"
