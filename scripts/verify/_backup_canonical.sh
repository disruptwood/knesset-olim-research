#!/usr/bin/env bash
# Snapshot every canonical Parquet file into
# data/interim/_pre_llm_backup_<datetime>/. Run once, before Phase 0a.
set -euo pipefail

cd "$(dirname "$0")/../.."

TS=$(date -u +%Y-%m-%dT%H-%M-%SZ)
DEST="data/interim/_pre_llm_backup_${TS}"
mkdir -p "$DEST"

COPIED=0
for f in \
  bills_classified.parquet \
  votes_on_bills.parquet \
  quotes_combined.parquet \
  candidates.parquet \
  classified_codex.parquet \
  classified_claude.parquet \
; do
  src="data/interim/$f"
  if [ -f "$src" ]; then
    cp "$src" "$DEST/$f"
    COPIED=$((COPIED + 1))
    echo "copied $f"
  fi
done

if [ $COPIED -eq 0 ]; then
  echo "WARN: nothing to back up — data/interim/ is empty?" >&2
  rmdir "$DEST"
  exit 1
fi

echo
echo "backup → $DEST"
echo "$COPIED files saved"
