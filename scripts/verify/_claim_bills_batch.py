#!/usr/bin/env python
"""Claim N bill clusters (one bill + all its votes) from the Codex SQLite queue.

Phase 0a (manual). Prints JSON of the form
`{"batches": [{"bill_id": X, "task_ids": [...]}, ...]}` after an atomic
`UPDATE status='claimed'`.

Usage:
    python _claim_bills_batch.py --engine codex --first 2 > /tmp/batches.json
    python _claim_bills_batch.py --engine codex --next 28 > /tmp/batches.json
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
INTERIM = REPO / "data" / "interim"


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--engine", default="codex", choices=["codex"])
    parser.add_argument("--first", type=int, default=None)
    parser.add_argument("--next", dest="next_n", type=int, default=None)
    parser.add_argument("--bill-id", default=None, help="claim specific bill_id")
    args = parser.parse_args()

    sqlite_path = INTERIM / f"verification_{args.engine}.sqlite"
    con = sqlite3.connect(sqlite_path)
    cur = con.cursor()
    uuid = f"manual-{int(time.time())}"

    # 1) Pick bill_ids of pending bills.
    cur.execute("BEGIN IMMEDIATE")
    try:
        if args.bill_id:
            bill_ids = [args.bill_id] if cur.execute(
                "SELECT 1 FROM tasks WHERE task_id=? AND status='pending'", (f"bill:{args.bill_id}",)
            ).fetchone() else []
        else:
            n = args.first if args.first is not None else (args.next_n or 1)
            rows = cur.execute(
                "SELECT source_id FROM tasks "
                "WHERE record_type='bill' AND status='pending' "
                "ORDER BY priority, source_id LIMIT ?",
                (n,),
            ).fetchall()
            bill_ids = [r[0] for r in rows]

        if not bill_ids:
            print(json.dumps({"batches": []}))
            con.rollback()
            return

        batches = []
        for bid in bill_ids:
            tids = [r[0] for r in cur.execute(
                "SELECT task_id FROM tasks WHERE status='pending' AND (task_id=? OR bill_id=?)",
                (f"bill:{bid}", bid),
            ).fetchall()]
            if not tids:
                continue
            qmarks = ",".join("?" * len(tids))
            cur.execute(
                f"UPDATE tasks SET status='claimed', claimed_by=?, claimed_at=datetime('now') WHERE task_id IN ({qmarks})",
                (uuid, *tids),
            )
            batches.append({"bill_id": bid, "task_ids": tids})

        con.commit()
        print(json.dumps({"batches": batches, "claimed_by": uuid}, ensure_ascii=False))
    except Exception as e:
        con.rollback()
        print(f"error: {e}", file=sys.stderr)
        raise
    finally:
        con.close()


if __name__ == "__main__":
    main()
