#!/usr/bin/env bash
# Phase 1 cron: claims one batch from the codex queue, runs the agent, exits.
# Suggested crontab entry:
#   */15 * * * * /path/to/repo/scripts/verify/cron_codex.sh
#
# Single-instance via a PID lockfile. Exits cleanly when the queue is empty.
# Priority order: bills → orders → anchors (matches CRON_ORDER in _claim_next_batch.py).

set -uo pipefail

# cron has minimal PATH on macOS — make tools findable
export PATH="/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:$PATH"

REPO="$(cd "$(dirname "$0")/../.." && pwd)"
cd "$REPO"

LOCK="$REPO/data/interim/cron_codex.pid"
LOGDIR="$REPO/data/interim/agent_logs"
mkdir -p "$LOGDIR"
LOG="$LOGDIR/cron_codex_$(date +%Y%m%d).log"
SQLITE="$REPO/data/interim/verification_codex.sqlite"

# single-instance lock
if [ -f "$LOCK" ]; then
  pid=$(cat "$LOCK" 2>/dev/null || true)
  if [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null; then
    echo "[$(date -u +%FT%TZ)] cron_codex: already running pid=$pid, skip" >> "$LOG"
    exit 0
  fi
  rm -f "$LOCK"
fi
echo $$ > "$LOCK"
trap 'rm -f "$LOCK"' EXIT

{
  echo "==== $(date -u +%FT%TZ) cron_codex start pid=$$ ===="

  if [ ! -f "$SQLITE" ]; then
    echo "no sqlite $SQLITE — run 41_build_queue.py first"
    exit 0
  fi

  N_BILL=$(sqlite3 "$SQLITE" "SELECT count(*) FROM tasks WHERE record_type='bill' AND status='pending'")
  N_ORDER=$(sqlite3 "$SQLITE" "SELECT count(*) FROM tasks WHERE record_type='order' AND status='pending'")
  N_ANCHOR=$(sqlite3 "$SQLITE" "SELECT count(*) FROM tasks WHERE record_type='anchor' AND status='pending'")
  echo "pending: bill=$N_BILL order=$N_ORDER anchor=$N_ANCHOR"

  if [ "$N_BILL" -gt 0 ]; then
    # Five bills per cluster: sharing one prompt cuts agent_prompt overhead
    # roughly fivefold and lets Codex reuse cached_input_tokens across bills.
    # If you hit a rate or context limit, lower this to 3.
    CLAIM=$(uv run python scripts/verify/_claim_bills_batch.py --engine codex --next 5)
    IDS=$(echo "$CLAIM" | jq -r '[.batches[].task_ids[]] | join(",")')
    MODE=bill-and-votes
  elif [ "$N_ORDER" -gt 0 ]; then
    CLAIM=$(uv run python scripts/verify/_claim_next_batch.py --engine codex --record-type order --max-size 20)
    IDS=$(echo "$CLAIM" | jq -r '.task_ids | join(",")')
    MODE=orders
  elif [ "$N_ANCHOR" -gt 0 ]; then
    CLAIM=$(uv run python scripts/verify/_claim_next_batch.py --engine codex --record-type anchor --max-size 40)
    IDS=$(echo "$CLAIM" | jq -r '.task_ids | join(",")')
    MODE=anchors
  else
    echo "queue empty, nothing to do"
    exit 0
  fi

  if [ -z "$IDS" ] || [ "$IDS" = "null" ]; then
    echo "claim returned empty (race?), exit"
    exit 0
  fi

  N=$(echo "$IDS" | tr , '\n' | wc -l | tr -d ' ')
  echo "running $MODE batch: $N tasks"
  uv run python scripts/verify/42_run_agent_codex.py --batch "$IDS" --mode "$MODE"
  rc=$?
  if [ "$rc" -ne 0 ]; then
    echo "[fail] agent exit rc=$rc — releasing batch back to pending"
    uv run python scripts/verify/_release_batch.py --engine codex --task-ids "$IDS"
    if [ "$rc" -eq 42 ]; then
      echo "==== $(date -u +%FT%TZ) cron_codex RATE-LIMITED, propagating rc=42 ===="
      exit 42
    fi
  fi

  echo "==== $(date -u +%FT%TZ) cron_codex done rc=$rc ===="
} >> "$LOG" 2>&1
exit ${rc:-0}
