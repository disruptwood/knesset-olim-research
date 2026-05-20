#!/usr/bin/env python
"""Read-only task card. Prints to stdout everything the agent needs to know
before deciding on a record.

Usage:
    python _show_record.py --task-id bill:2196875 --engine codex
    python _show_record.py --task-id quote:abc123 --engine claude
    python _show_record.py --task-id anchor:5b8d... --engine codex
"""

from __future__ import annotations

import argparse
import sqlite3
from pathlib import Path

import polars as pl

REPO = Path(__file__).resolve().parents[2]
INTERIM = REPO / "data" / "interim"


def show_bill(bill_id: str) -> None:
    bills = pl.read_parquet(INTERIM / "bills_classified.parquet")
    row = bills.filter(pl.col("bill_id") == bill_id)
    if row.is_empty():
        print(f"(not found in bills_classified.parquet)")
        return
    r = row.row(0, named=True)
    print(f"=== BILL {bill_id} ===")
    print(f"name_he:           {r['bill_name_he']}")
    print(f"initiator:         {r.get('main_initiator_name_he')} ({r.get('main_initiator_faction')})")
    print(f"co_initiators:     {r.get('co_initiators_summary')}")
    print(f"current tone:      {r.get('tone')}")
    print(f"fsu_specificity:   {r.get('fsu_specificity')}")
    print(f"affects_olim_how:  {r.get('affects_olim_how')}")
    print(f"keywords_matched:  {r.get('keywords_matched')}")
    print(f"last_updated:      {r.get('last_updated_date')}")
    print(f"knesset_url:       {r.get('knesset_url')}")
    # try to add summary from raw bills.parquet
    raw = pl.read_parquet(REPO / "data/raw/bills.parquet").filter(pl.col("bill_id") == bill_id).head(1)
    if not raw.is_empty():
        rr = raw.row(0, named=True)
        print(f"bill_title_raw:    {rr.get('bill_title')}")
        if rr.get('bill_summary'):
            print(f"bill_summary:      {rr.get('bill_summary')}")


def show_vote(source_id: str) -> None:
    vote_id, _, person_id = source_id.partition(":")
    v = pl.read_parquet(INTERIM / "votes_on_bills.parquet").filter(
        (pl.col("vote_id").cast(pl.Utf8) == vote_id) & (pl.col("person_id").cast(pl.Utf8) == person_id)
    )
    if v.is_empty():
        print(f"(not found)")
        return
    r = v.row(0, named=True)
    print(f"=== VOTE {source_id} ===")
    print(f"bill_id:           {r.get('bill_id')}")
    print(f"vote_subject:      {r.get('vote_subject') or r.get('vote_title')}")
    print(f"mk_name_he:        {r.get('mk_name_he')}")
    print(f"faction:           {r.get('faction_at_vote')}")
    print(f"vote_choice:       {r.get('vote_choice')}")
    print(f"inherited tone:    {r.get('bill_tone')}")
    print(f"mk_stance_vs_olim: {r.get('mk_stance_vs_olim')}")
    print(f"vote_datetime:     {r.get('vote_datetime')}")


def show_quote(dedup_key: str) -> None:
    q = pl.read_parquet(INTERIM / "quotes_combined.parquet").filter(pl.col("_dedup_key") == dedup_key)
    if q.is_empty():
        print(f"(not found)")
        return
    r = q.row(0, named=True)
    print(f"=== QUOTE {dedup_key} ===")
    print(f"mk:                {r.get('mk_name_he')} / {r.get('mk_name_en')}")
    print(f"faction:           {r.get('faction_he')}")
    print(f"date:              {r.get('date')}")
    print(f"topic:             {r.get('topic_category')} / {r.get('topic_subtopic')}")
    print(f"current tone:      {r.get('tone')}")
    print(f"rendering_type:    {r.get('rendering_type')}")
    print(f"outlet:            {r.get('outlet')}")
    print(f"source_url:        {r.get('source_url')}")
    print(f"url_status:        {r.get('url_status')}  quote_found:{r.get('quote_found')}")
    print()
    print("--- quote_he ---")
    print(r.get('quote_he'))
    if r.get('context_he'):
        print("--- context_he ---")
        print(r.get('context_he'))


def show_anchor(record_id: str) -> None:
    cand = pl.read_parquet(INTERIM / "candidates.parquet").filter(pl.col("record_id") == record_id)
    if cand.is_empty():
        print(f"(not found in candidates)")
        return
    r = cand.row(0, named=True)
    print(f"=== ANCHOR {record_id} ===")
    print(f"source:            {r.get('source')}  source_native_id:{r.get('source_native_id')}")
    print(f"mk_name_he:        {r.get('mk_name_he')} ({r.get('faction')})")
    print(f"date:              {r.get('date')}")
    print(f"venue:             {r.get('venue')}")
    print(f"topic:             {r.get('topic')}")
    print(f"strong_hits:       {r.get('strong_hits')}")
    print(f"broad_hits:        {r.get('broad_hits')}")
    print(f"anchor_hits:       {r.get('anchor_hits')}")
    print(f"is_qa:             {r.get('is_qa')}  is_chair:{r.get('is_chair')}")
    print()
    print("--- text ---")
    print(r.get('text'))


def show_order(record_id: str) -> None:
    cand = pl.read_parquet(INTERIM / "candidates.parquet").filter(pl.col("record_id") == record_id)
    if cand.is_empty():
        # fallback: maybe candidates hasn't been rebuilt yet — try records.parquet
        rec_p = INTERIM / "records.parquet"
        if rec_p.exists():
            rec = pl.read_parquet(rec_p).filter(pl.col("record_id") == record_id)
            if not rec.is_empty():
                r = rec.row(0, named=True)
                print(f"=== ORDER {record_id} (records.parquet — pre-classify) ===")
                print(f"order_id (native): {r.get('source_native_id')}")
                print(f"ministry:          {r.get('ministry')}")
                print(f"date:              {r.get('date')}")
                print(f"url:               {r.get('url')}")
                print(f"--- order_title ---")
                print(r.get("order_title"))
                print(f"--- order_description ---")
                print(r.get("order_description"))
                return
        print(f"(not found in candidates or records)")
        return
    r = cand.row(0, named=True)
    print(f"=== ORDER {record_id} ===")
    print(f"order_id (native): {r.get('source_native_id')}")
    print(f"ministry:          {r.get('ministry')}")
    print(f"date:              {r.get('date')}")
    print(f"url:               {r.get('url')}")
    print(f"current tone:      {r.get('tone')}")
    print(f"direction_manual:  {r.get('direction_manual')}")
    print(f"affects_olim_how:  {r.get('affects_olim_how')}")
    print(f"strong_hits:       {r.get('strong_hits')}")
    print(f"broad_hits:        {r.get('broad_hits')}")
    print(f"anchor_hits:       {r.get('anchor_hits')}")
    print()
    print("--- order_title ---")
    print(r.get("order_title"))
    print("--- order_description ---")
    print(r.get("order_description"))


def show_task_meta(task_id: str, engine: str) -> None:
    p = INTERIM / f"verification_{engine}.sqlite"
    if not p.exists():
        return
    con = sqlite3.connect(p)
    row = con.execute(
        "SELECT record_type, source_id, bill_id, session_id, priority, status, claimed_by, final_action "
        "FROM tasks WHERE task_id=?", (task_id,)
    ).fetchone()
    con.close()
    if not row:
        print(f"(task {task_id} not in {engine} sqlite)")
        return
    rt, sid, bid, ssid, prio, status, claimer, fa = row
    print(f"[task meta] type={rt} status={status} priority={prio} claimed_by={claimer} final={fa}")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--task-id", required=True)
    parser.add_argument("--engine", required=True, choices=["codex", "claude"])
    args = parser.parse_args()

    show_task_meta(args.task_id, args.engine)
    print()
    record_type, _, source_id = args.task_id.partition(":")
    if record_type == "bill":
        show_bill(source_id)
    elif record_type == "vote":
        show_vote(source_id)
    elif record_type == "quote":
        show_quote(source_id)
    elif record_type == "anchor":
        show_anchor(source_id)
    elif record_type == "order":
        show_order(source_id)
    else:
        print(f"unknown record_type {record_type}")


if __name__ == "__main__":
    main()
