#!/usr/bin/env bash
# Format the Go sources.

format() {
    gofmt -w server
}

format
