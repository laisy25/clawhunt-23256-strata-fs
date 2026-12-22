#!/usr/bin/env bash
# STRATA verifier entrypoint for Harbor 1.4 (shared mode).
#
# Harbor mounts the task's tests/ directory at /tests and runs this script in
# the task environment, with the agent workspace at /app and verifier logs at
# /logs/verifier.  reward.txt is 1 only when the five blocking criteria pass and
# the rubric score is at least 85 (see RUBRIC.md); rubric.json always carries the
# full breakdown for diagnosis.
set -uo pipefail

TESTS_DIR="${TESTS_DIR:-/tests}"
APP_DIR="${APP_DIR:-/app}"
LOG_DIR="${VERIFIER_LOG_DIR:-/logs/verifier}"
mkdir -p "$LOG_DIR"

export PYTHONDONTWRITEBYTECODE=1
export PYTHONIOENCODING=utf-8

python "$TESTS_DIR/verifier/run_verifier.py" \
  --submission "$APP_DIR" \
  --out "$LOG_DIR/rubric.json" \
  --reward-dir "$LOG_DIR"
rc=$?

if [ "$rc" -ne 0 ] || [ ! -s "$LOG_DIR/reward.txt" ]; then
  echo "STRATA verifier did not finish (exit=$rc); defaulting reward to 0" >&2
  printf '0\n' > "$LOG_DIR/reward.txt"
fi

printf 'STRATA reward: %s\n' "$(cat "$LOG_DIR/reward.txt")"
exit 0
