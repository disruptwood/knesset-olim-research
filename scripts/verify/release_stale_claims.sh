#!/usr/bin/env bash
# Release tasks stuck in 'claimed' state for > N hours back to 'pending'.
# Usage: release_stale_claims.sh [engine] [hours]   (defaults: codex 2)
set -euo pipefail
REPO="$(cd "$(dirname "$0")/../.." && pwd)"
ENGINE="${1:-codex}"
HOURS="${2:-2}"
SQLITE="$REPO/data/interim/verification_${ENGINE}.sqlite"

[ -f "$SQLITE" ] || { echo "no $SQLITE"; exit 1; }

N=$(sqlite3 "$SQLITE" "SELECT count(*) FROM tasks WHERE status='claimed' AND claimed_at < datetime('now', '-${HOURS} hours')")
echo "stale (>${HOURS}h) claimed tasks: $N"
[ "$N" -gt 0 ] && sqlite3 "$SQLITE" "UPDATE tasks SET status='pending', claimed_by=NULL, claimed_at=NULL WHERE status='claimed' AND claimed_at < datetime('now', '-${HOURS} hours')"
echo "done"
