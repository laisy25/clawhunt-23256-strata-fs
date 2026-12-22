#!/bin/bash
# Reference solution entrypoint (Harbor oracle agent).
# Harbor copies solution/ to /solution and runs this script in the task workdir.
set -euo pipefail

SOLUTION_DIR="${SOLUTION_DIR:-/solution}"
APP_DIR="${APP_DIR:-/app}"

cp -r "$SOLUTION_DIR/strata/." "$APP_DIR/strata/"
cp "$SOLUTION_DIR/tests/test_optimized.py" "$APP_DIR/tests/test_optimized.py"

echo "STRATA reference solution applied to $APP_DIR"
