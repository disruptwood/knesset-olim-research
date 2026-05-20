#!/usr/bin/env python
"""Atomic claim of up to N tasks of one record_type from the engine's SQLite queue.

Used by Phase 0b (manual quote batch) and Phase 1 cron (batch claim).

Usage:
    python _claim_next_batch.py --engine claude --record-type quote --max-size 25
    python _claim_next_batch.py --engine codex --record-type anchor --max-size 40
    python _claim_next_batch.py --engine codex   # auto: bills → anchors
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

CRON_ORDER = {
    "codex": [("bill", 1, True), ("order", 20, False), ("anchor", 40, True)],   # bill: 1 at a time, group_by_bill; order: 20 flat; anchor: 40 group_by_session
    "claude": [("quote", 25, False), ("anchor", 40, True)],
}


def claim(con: sqlite3.Connection, record_type: str, max_size: int, group_field: str | None) -> dict:
    cur = con.cursor()
    uuid = f"{record_type}-{int(time.time())}"
    cur.execute("BEGIN IMMEDIATE")
    try:
        # For anchors we group by session_id so a batch covers one or a few consecutive sessions.
        if group_field:
            order = f"priority, {group_field} NULLS LAST, task_id"
        else:
            order = "priority, task_id"
        rows = cur.execute(
            f"SELECT task_id, {group_field or 'NULL'} FROM tasks "
            f"WHERE record_type=? AND status='pending' "
            f"ORDER BY {order} LIMIT ?",
            (record_type, max_size),
        ).fetchall()
        if not rows:
            con.rollback()
            return {"task_ids": [], "claimed_by": uuid, "record_type": record_type}
        tids = [r[0] for r in rows]
        qmarks = ",".join("?" * len(tids))
        cur.execute(
            f"UPDATE tasks SET status='claimed', claimed_by=?, claimed_at=datetime('now') WHERE task_id IN ({qmarks})",
            (uuid, *tids),
        )
        con.commit()
        return {"task_ids": tids, "claimed_by": uuid, "record_type": record_type}
    except Exception:
        con.rollback()
        raise


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--engine", required=True, choices=["codex", "claude"])
    parser.add_argument("--record-type", default=None, choices=["bill", "vote", "quote", "anchor", "order"])
    parser.add_argument("--max-size", type=int, default=None)
    args = parser.parse_args()

    sqlite_path = INTERIM / f"verification_{args.engine}.sqlite"
    if not sqlite_path.exists():
        print(f"sqlite {sqlite_path} missing — run 41_build_queue.py first", file=sys.stderr)
        sys.exit(1)
    con = sqlite3.connect(sqlite_path)

    try:
        if args.record_type:
            group = "session_id" if args.record_type == "anchor" else None
            max_n = args.max_size or 25
            out = claim(con, args.record_type, max_n, group)
            print(json.dumps(out, ensure_ascii=False))
            return

        # Auto-pick by CRON_ORDER — choose the first record_type with pending tasks.
        for rt, default_bs, by_session in CRON_ORDER[args.engine]:
            n = con.execute("SELECT count(*) FROM tasks WHERE record_type=? AND status='pending'", (rt,)).fetchone()[0]
            if n == 0:
                continue
            group = "session_id" if by_session and rt == "anchor" else ("bill_id" if rt == "bill" else None)
            out = claim(con, rt, args.max_size or default_bs, group)
            print(json.dumps(out, ensure_ascii=False))
            return

        print(json.dumps({"task_ids": [], "claimed_by": None, "record_type": None}))
    finally:
        con.close()


if __name__ == "__main__":
    main()
