#!/usr/bin/env python
"""Release a comma-separated list of task_ids back to 'pending' status.

Used by cron_*.sh when an agent invocation fails — claimed tasks must be
returned to the queue so the next iteration retries them. Only releases
tasks currently in 'claimed' state (idempotent / safe to call twice).

Usage:
    python _release_batch.py --engine codex --task-ids a,b,c
"""

from __future__ import annotations

import argparse
import sqlite3
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
INTERIM = REPO / "data" / "interim"


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--engine", required=True, choices=["codex", "claude"])
    parser.add_argument("--task-ids", required=True, help="comma-separated")
    args = parser.parse_args()

    ids = [t.strip() for t in args.task_ids.split(",") if t.strip()]
    if not ids:
        print("no task_ids to release")
        return

    con = sqlite3.connect(INTERIM / f"verification_{args.engine}.sqlite")
    qm = ",".join("?" * len(ids))
    cur = con.execute(
        f"UPDATE tasks SET status='pending', claimed_by=NULL, claimed_at=NULL "
        f"WHERE task_id IN ({qm}) AND status='claimed'",
        ids,
    )
    con.commit()
    print(f"released {cur.rowcount} tasks back to pending")
    con.close()


if __name__ == "__main__":
    main()
