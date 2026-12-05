#!/usr/bin/env bash
# Build the server binary.

build() {
    go build -o bin/greeter ./server
}

build
