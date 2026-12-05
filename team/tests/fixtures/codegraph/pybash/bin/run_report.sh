#!/usr/bin/env bash
# Print the rectangle report, with a greeting first.
DIR="$(cd "$(dirname "$0")" && pwd)"
source "$DIR/../lib/common.sh"
source "$DIR/../lib/colors.sh"
# Greet, then print the report.
main() {
    greet "report"
    python3 -m shapes.report
}

main "$@"
