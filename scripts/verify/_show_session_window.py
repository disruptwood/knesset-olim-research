#!/usr/bin/env python
"""Print an anchor plus ±N neighbouring utterances by the same speaker in the same session.

The atomic unit for stance classification is the speaker thread in a
session, not a single utterance.

Usage:
    python _show_session_window.py --record-id 5b8d469c... --window 10
"""

from __future__ import annotations

import argparse
from pathlib import Path

import polars as pl

REPO = Path(__file__).resolve().parents[2]


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--record-id", required=True)
    parser.add_argument("--window", type=int, default=10)
    args = parser.parse_args()

    rec = pl.read_parquet(REPO / "data/interim/records.parquet")
    target = rec.filter(pl.col("record_id") == args.record_id)
    if target.is_empty():
        print(f"record {args.record_id} not found")
        return
    t = target.row(0, named=True)
    session_id = t.get("source_native_id")
    speaker = t.get("mk_name_he")
    if not session_id or not speaker:
        print(f"missing session_id or speaker for {args.record_id}")
        return

    # All utterances by the same speaker in the same session.
    session_speaker = (
        rec.filter((pl.col("source_native_id") == session_id) & (pl.col("mk_name_he") == speaker))
        .sort("date")  # date sorts within session
        .with_row_index("_pos")
    )
    # Each utterance carries _pos in sort order; we offset around the anchor.
    anchor_pos_row = session_speaker.filter(pl.col("record_id") == args.record_id)
    if anchor_pos_row.is_empty():
        print(f"anchor {args.record_id} not found among speaker in session")
        return
    anchor_pos = anchor_pos_row.row(0, named=True)["_pos"]

    lo = max(0, anchor_pos - args.window)
    hi = anchor_pos + args.window + 1
    window = session_speaker.filter((pl.col("_pos") >= lo) & (pl.col("_pos") < hi))

    print(f"=== SESSION {session_id} ===  speaker: {speaker}  window ±{args.window}  anchor at pos {anchor_pos}")
    print(f"venue: {t.get('venue')}  topic: {t.get('topic')}  date: {t.get('date')}")
    print()
    for r in window.iter_rows(named=True):
        marker = ">>" if r["record_id"] == args.record_id else "  "
        print(f"{marker} [{r['_pos']:>3}] {r.get('record_id')}")
        text = r.get("text") or ""
        print(f"     {text}")
        print()


if __name__ == "__main__":
    main()
