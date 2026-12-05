#!/usr/bin/env bash
# Print the restock list.
source "$(dirname "$0")/../lib/log.sh"

run_report() {
    log_step "restock report"
    python3 -m inventory.report
}

run_report
