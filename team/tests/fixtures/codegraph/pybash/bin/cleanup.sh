#!/usr/bin/env bash
# Remove generated output, then print the report again.
DIR="$(cd "$(dirname "$0")" && pwd)"
. "$DIR/../lib/common.sh"

log_info "cleaning"
remove_output build
bash "$DIR/run_report.sh"
