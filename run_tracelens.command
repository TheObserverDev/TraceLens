#!/usr/bin/env bash
# Double-click on macOS to launch TraceLens in your default browser
DIR="$(cd "$(dirname "$0")" && pwd)"
exec "$DIR/run_tracelens.sh" "$@"
