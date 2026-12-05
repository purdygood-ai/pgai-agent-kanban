#!/usr/bin/env bash
# Snapshot the stock database.
snapshot_db() {
    cp stock.db "stock.db.$(date +%s)"
}

snapshot_db
