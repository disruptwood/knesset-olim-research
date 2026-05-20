#!/usr/bin/env bash
# Phase 1 cron: claims one batch from claude queue, runs agent, exits.
# Single-instance via PID lockfile. Priority: quotes → anchors.

set -uo pipefail

export PATH="/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:$PATH"

REPO="$(cd "$(dirname "$0")/../.." && pwd)"
cd "$REPO"

LOCK="$REPO/data/interim/cron_claude.pid"
LOGDIR="$REPO/data/interim/agent_logs"
mkdir -p "$LOGDIR"
LOG="$LOGDIR/cron_claude_$(date +%Y%m%d).log"
SQLITE="$REPO/data/interim/verification_claude.sqlite"

if [ -f "$LOCK" ]; then
  pid=$(cat "$LOCK" 2>/dev/null || true)
  if [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null; then
    echo "[$(date -u +%FT%TZ)] cron_claude: already running pid=$pid, skip" >> "$LOG"
    exit 0
  fi
  rm -f "$LOCK"
fi
echo $$ > "$LOCK"
trap 'rm -f "$LOCK"' EXIT

{
  echo "==== $(date -u +%FT%TZ) cron_claude start pid=$$ ===="

  if [ ! -f "$SQLITE" ]; then
    echo "no sqlite $SQLITE — run 41_build_queue.py first"
    exit 0
  fi

  N_QUOTE=$(sqlite3 "$SQLITE" "SELECT count(*) FROM tasks WHERE record_type='quote' AND status='pending'")
  N_ANCHOR=$(sqlite3 "$SQLITE" "SELECT count(*) FROM tasks WHERE record_type='anchor' AND status='pending'")
  echo "pending: quote=$N_QUOTE anchor=$N_ANCHOR"

  if [ "$N_QUOTE" -gt 0 ]; then
    CLAIM=$(uv run python scripts/verify/_claim_next_batch.py --engine claude --record-type quote --max-size 25)
    IDS=$(echo "$CLAIM" | jq -r '.task_ids | join(",")')
    MODE=quotes
  elif [ "$N_ANCHOR" -gt 0 ]; then
    CLAIM=$(uv run python scripts/verify/_claim_next_batch.py --engine claude --record-type anchor --max-size 40)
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
  uv run python scripts/verify/42_run_agent.py --batch "$IDS" --mode "$MODE"
  rc=$?
  if [ "$rc" -ne 0 ]; then
    echo "[fail] agent exit rc=$rc — releasing batch back to pending"
    uv run python scripts/verify/_release_batch.py --engine claude --task-ids "$IDS"
    if [ "$rc" -eq 42 ]; then
      echo "==== $(date -u +%FT%TZ) cron_claude RATE-LIMITED, propagating rc=42 ===="
      exit 42
    fi
  fi

  echo "==== $(date -u +%FT%TZ) cron_claude done rc=$rc ===="
} >> "$LOG" 2>&1
exit ${rc:-0}
