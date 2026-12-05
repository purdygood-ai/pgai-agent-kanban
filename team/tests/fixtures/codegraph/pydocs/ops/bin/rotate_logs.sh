#!/usr/bin/env bash
# Keep the last seven days of logs.
find logs -name '*.log' -mtime +7 -delete
