#!/usr/bin/env python
"""Build a per-batch brief (one short line per task) for injection into the
agent prompt (`--append-system-prompt` for Claude, initial prompt for Codex).

Usage:
    python _build_batch_brief.py --engine codex --batch bill:X,vote:Y:Z --mode bill-and-votes
    python _build_batch_brief.py --engine claude --batch quote:A,quote:B --mode quotes
"""

from __future__ import annotations

import argparse
from pathlib import Path

import polars as pl

REPO = Path(__file__).resolve().parents[2]
INTERIM = REPO / "data" / "interim"


def brief_bill(bill_id: str, bills: pl.DataFrame) -> str:
    row = bills.filter(pl.col("bill_id") == bill_id)
    if row.is_empty():
        return f"  (bill {bill_id} not in bills_classified)"
    r = row.row(0, named=True)
    name = (r.get("bill_name_he") or "")[:80]
    init = r.get("main_initiator_name_he") or ""
    return f"  bill:{bill_id} — {name} | init={init} | tone={r.get('tone')} fsu={r.get('fsu_specificity')}"


def brief_vote(source_id: str, votes: pl.DataFrame) -> str:
    vid, _, pid = source_id.partition(":")
    row = votes.filter((pl.col("vote_id").cast(pl.Utf8) == vid) & (pl.col("person_id").cast(pl.Utf8) == pid))
    if row.is_empty():
        return f"  (vote {source_id} not in votes_on_bills)"
    r = row.row(0, named=True)
    return f"  vote:{source_id} — bill={r.get('bill_id')} | {r.get('mk_name_he')} ({r.get('faction_at_vote')}) → {r.get('vote_choice')}"


def brief_quote(dedup_key: str, quotes: pl.DataFrame) -> str:
    row = quotes.filter(pl.col("_dedup_key") == dedup_key)
    if row.is_empty():
        return f"  (quote {dedup_key} not in quotes_combined)"
    r = row.row(0, named=True)
    q = (r.get("quote_he") or "")[:80]
    return f"  quote:{dedup_key} — {r.get('mk_name_he')} | {r.get('outlet')} | tone={r.get('tone')} | «{q}…»"


def brief_anchor(record_id: str, cand: pl.DataFrame) -> str:
    row = cand.filter(pl.col("record_id") == record_id)
    if row.is_empty():
        return f"  (anchor {record_id} not in candidates)"
    r = row.row(0, named=True)
    text = (r.get("text") or "")[:80]
    return f"  anchor:{record_id[:16]}… — {r.get('mk_name_he')} | session={r.get('source_native_id')} | hits={r.get('anchor_hits')} | «{text}…»"


def brief_order(record_id: str, cand: pl.DataFrame) -> str:
    row = cand.filter(pl.col("record_id") == record_id)
    if row.is_empty():
        return f"  (order {record_id} not in candidates)"
    r = row.row(0, named=True)
    title = (r.get("order_title") or "")[:80]
    return f"  order:{record_id[:16]}… — {r.get('ministry')} | {r.get('date')} | hits={r.get('anchor_hits')} | «{title}…»"


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--engine", required=True, choices=["codex", "claude"])
    parser.add_argument("--batch", required=True, help="comma-separated task_ids")
    parser.add_argument("--mode", required=True, choices=["bill-and-votes", "quotes", "anchors", "orders"])
    args = parser.parse_args()

    task_ids = [t.strip() for t in args.batch.split(",") if t.strip()]

    # lazy-load only what's needed
    bills = quotes = votes = cand = None
    bill_ids = [t.split(":", 1)[1] for t in task_ids if t.startswith("bill:")]
    vote_ids = [t.split(":", 1)[1] for t in task_ids if t.startswith("vote:")]
    quote_ids = [t.split(":", 1)[1] for t in task_ids if t.startswith("quote:")]
    anchor_ids = [t.split(":", 1)[1] for t in task_ids if t.startswith("anchor:")]
    order_ids = [t.split(":", 1)[1] for t in task_ids if t.startswith("order:")]

    if bill_ids:
        bills = pl.read_parquet(INTERIM / "bills_classified.parquet")
    if vote_ids:
        votes = pl.read_parquet(INTERIM / "votes_on_bills.parquet")
    if quote_ids:
        quotes = pl.read_parquet(INTERIM / "quotes_combined.parquet")
    if anchor_ids or order_ids:
        cand = pl.read_parquet(INTERIM / "candidates.parquet")

    print(f"TASK BATCH (engine={args.engine}, mode={args.mode}, N={len(task_ids)}):")
    print()
    for t in task_ids:
        if t.startswith("bill:"):
            print(brief_bill(t.split(":", 1)[1], bills))
        elif t.startswith("vote:"):
            print(brief_vote(t.split(":", 1)[1], votes))
        elif t.startswith("quote:"):
            print(brief_quote(t.split(":", 1)[1], quotes))
        elif t.startswith("anchor:"):
            print(brief_anchor(t.split(":", 1)[1], cand))
        elif t.startswith("order:"):
            print(brief_order(t.split(":", 1)[1], cand))
    print()
    if args.mode == "bill-and-votes":
        print("Process the bill first (read knesset_url via web tool or curl), then each of its votes.")
        print("If you delete the bill, its votes cascade automatically.")
    elif args.mode == "quotes":
        print("For each quote: WebFetch source_url, locate quote_he, then call _edit_record.py.")
    elif args.mode == "anchors":
        print("For each anchor: _show_session_window.py --window 10, then call _edit_record.py.")
        print("If a session contains multiple anchors, read the protocol once and decide on all of them.")
    elif args.mode == "orders":
        print("For each order: _show_record.py for the text, optional WebFetch order_url for context,")
        print("then classify-order --tone T --fsu F --direction-manual D, or delete if not about repatriates.")


if __name__ == "__main__":
    main()
