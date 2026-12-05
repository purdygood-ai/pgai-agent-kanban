#!/usr/bin/env bash
# Run the entry point once.
set -euo pipefail

say() {
    printf '%s\n' "$1"
}

say "running"
python3 -m app.main
