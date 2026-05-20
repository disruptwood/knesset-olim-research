#!/usr/bin/env python
"""Build verification queues — two SQLite files, one per engine.

codex: bills + votes + orders + anchors with int(record_id[0],16) < 8
claude: quotes + anchors with int(record_id[0],16) >= 8

Idempotent: --force to recreate from scratch. Re-run after `make normalize
→ make classify` picks up new orders (insertions are INSERT OR IGNORE).
"""

from __future__ import annotations

import argparse
import sqlite3
from pathlib import Path

import polars as pl
from rich import print

REPO = Path(__file__).resolve().parents[2]
INTERIM = REPO / "data" / "interim"

SQLITE_CODEX = INTERIM / "verification_codex.sqlite"
SQLITE_CLAUDE = INTERIM / "verification_claude.sqlite"

SCHEMA = """
CREATE TABLE IF NOT EXISTS tasks (
    task_id          TEXT PRIMARY KEY,
    record_type      TEXT NOT NULL,
    source_id        TEXT NOT NULL,
    bill_id          TEXT,
    session_id       TEXT,
    priority         INTEGER NOT NULL,
    status           TEXT NOT NULL DEFAULT 'pending',
    claimed_by       TEXT,
    claimed_at       TEXT,
    completed_at     TEXT,
    final_action     TEXT
);
CREATE INDEX IF NOT EXISTS idx_tasks_status_priority ON tasks(status, priority);
CREATE INDEX IF NOT EXISTS idx_tasks_record_type ON tasks(record_type, status);
CREATE INDEX IF NOT EXISTS idx_tasks_bill_id ON tasks(bill_id);
CREATE INDEX IF NOT EXISTS idx_tasks_session_id ON tasks(session_id);
"""


def anchor_goes_to_codex(record_id: str) -> bool:
    """sha1[0] in 0-7 → codex, else claude; ~50/50 on uniform hex input."""
    return int(record_id[0], 16) < 8


def open_db(path: Path) -> sqlite3.Connection:
    con = sqlite3.connect(path)
    con.execute("PRAGMA journal_mode=WAL")
    con.executescript(SCHEMA)
    return con


def load_baseline() -> dict[str, str]:
    """source_id → manual_decision (keep|edit|remove|escalate). Empty dict if no baseline."""
    p = INTERIM / "manual_baseline.parquet"
    if not p.exists():
        print("[yellow]no manual_baseline.parquet — all tasks default to priority=0[/yellow]")
        return {}
    df = pl.read_parquet(p)
    return dict(zip(df["source_id"].to_list(), df["manual_decision"].to_list()))


def priority_for(decision: str | None) -> int:
    return {"keep": 1, "edit": 2, "escalate": 3}.get(decision or "", 0)


def upsert(con: sqlite3.Connection, rows: list[tuple]) -> int:
    """Insert tasks, on conflict (task_id) skip. Returns inserted count."""
    cur = con.cursor()
    before = cur.execute("SELECT count(*) FROM tasks").fetchone()[0]
    cur.executemany(
        "INSERT OR IGNORE INTO tasks "
        "(task_id, record_type, source_id, bill_id, session_id, priority) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        rows,
    )
    con.commit()
    after = cur.execute("SELECT count(*) FROM tasks").fetchone()[0]
    return after - before


def build_codex_tasks(baseline: dict) -> list[tuple]:
    """bills + votes + ½ anchors. Returns list of (task_id, record_type, source_id, bill_id, session_id, priority)."""
    rows: list[tuple] = []

    # bills
    bills = pl.read_parquet(INTERIM / "bills_classified.parquet")
    for b in bills.iter_rows(named=True):
        bid = str(b["bill_id"])
        if baseline.get(bid) == "remove":
            continue
        rows.append((f"bill:{bid}", "bill", bid, bid, None, priority_for(baseline.get(bid))))

    # votes
    votes_p = INTERIM / "votes_on_bills.parquet"
    if votes_p.exists():
        votes = pl.read_parquet(votes_p)
        for v in votes.iter_rows(named=True):
            vid = str(v["vote_id"])
            pid = str(v["person_id"])
            bid = str(v["bill_id"]) if v.get("bill_id") else None
            source_id = f"{vid}:{pid}"
            if baseline.get(source_id) == "remove":
                continue
            rows.append(
                (f"vote:{source_id}", "vote", source_id, bid, str(v.get("session_id") or v.get("source_native_id") or ""), priority_for(baseline.get(source_id)))
            )

    # anchors — half (codex side)
    cand = pl.read_parquet(INTERIM / "candidates.parquet")
    anchors = cand.filter((pl.col("record_type") == "speech") & (pl.col("decision") == "pass"))
    for a in anchors.iter_rows(named=True):
        rid = a["record_id"]
        if not anchor_goes_to_codex(rid):
            continue
        if baseline.get(rid) == "remove":
            continue
        rows.append((f"anchor:{rid}", "anchor", rid, None, str(a.get("source_native_id") or ""), priority_for(baseline.get(rid))))

    # orders — all keyword-passed (codex owns all orders, not split by hash)
    orders = cand.filter((pl.col("record_type") == "order") & (pl.col("decision") == "pass"))
    if orders.height == 0:
        print(f"[yellow]no order candidates yet — re-run after make normalize → make classify[/yellow]")
    for o in orders.iter_rows(named=True):
        rid = o["record_id"]
        if baseline.get(rid) == "remove":
            continue
        rows.append((f"order:{rid}", "order", rid, None, None, priority_for(baseline.get(rid))))

    return rows


def build_claude_tasks(baseline: dict) -> list[tuple]:
    """quotes + ½ anchors."""
    rows: list[tuple] = []

    # quotes
    quotes_p = INTERIM / "quotes_combined.parquet"
    if quotes_p.exists():
        quotes = pl.read_parquet(quotes_p)
        for q in quotes.iter_rows(named=True):
            qid = str(q["_dedup_key"])
            if baseline.get(qid) == "remove":
                continue
            rows.append((f"quote:{qid}", "quote", qid, None, None, priority_for(baseline.get(qid))))

    # anchors — other half (claude side)
    cand = pl.read_parquet(INTERIM / "candidates.parquet")
    anchors = cand.filter((pl.col("record_type") == "speech") & (pl.col("decision") == "pass"))
    for a in anchors.iter_rows(named=True):
        rid = a["record_id"]
        if anchor_goes_to_codex(rid):
            continue
        if baseline.get(rid) == "remove":
            continue
        rows.append((f"anchor:{rid}", "anchor", rid, None, str(a.get("source_native_id") or ""), priority_for(baseline.get(rid))))

    return rows


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--force", action="store_true", help="rm sqlite files first")
    args = parser.parse_args()

    if args.force:
        for p in (SQLITE_CODEX, SQLITE_CLAUDE):
            if p.exists():
                p.unlink()
                print(f"[red]removed[/red] {p}")

    baseline = load_baseline()

    con_codex = open_db(SQLITE_CODEX)
    con_claude = open_db(SQLITE_CLAUDE)

    codex_rows = build_codex_tasks(baseline)
    claude_rows = build_claude_tasks(baseline)

    n_codex = upsert(con_codex, codex_rows)
    n_claude = upsert(con_claude, claude_rows)

    print(f"[green]codex queue[/green]: {SQLITE_CODEX} (+{n_codex} new tasks)")
    print(f"[green]claude queue[/green]: {SQLITE_CLAUDE} (+{n_claude} new tasks)")

    for name, con in [("codex", con_codex), ("claude", con_claude)]:
        cur = con.cursor()
        by_type = cur.execute(
            "SELECT record_type, status, count(*) FROM tasks GROUP BY record_type, status ORDER BY record_type, status"
        ).fetchall()
        print(f"\n[bold]{name} queue[/bold]:")
        for rt, st, n in by_type:
            print(f"  {rt:8s} {st:18s} {n:>6}")


if __name__ == "__main__":
    main()
