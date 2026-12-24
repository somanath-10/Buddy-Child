#!/bin/sh
# Runs once, when a new data directory is made. See guard-data.sh.
set -eu
: > "$PGDATA/buddy-musl-data"
