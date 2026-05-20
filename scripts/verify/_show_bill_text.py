#!/usr/bin/env python
"""Read-only dump of a bill's title + summary from bills.parquet.

The full bill text (DOCX) must be fetched via WebFetch on the knesset URL.

Usage:
    python _show_bill_text.py --bill-id 2196875
"""

from __future__ import annotations

import argparse
from pathlib import Path

import polars as pl

REPO = Path(__file__).resolve().parents[2]


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--bill-id", required=True)
    args = parser.parse_args()

    raw = pl.read_parquet(REPO / "data/raw/bills.parquet")
    rows = raw.filter(pl.col("bill_id") == args.bill_id)
    if rows.is_empty():
        print(f"bill {args.bill_id} not in data/raw/bills.parquet")
        return
    # may be multiple rows (per initiator)
    r0 = rows.row(0, named=True)
    print(f"=== BILL {args.bill_id} ===")
    print(f"title:     {r0.get('bill_title')}")
    print(f"status:    {r0.get('sub_type_desc')}")
    print(f"updated:   {r0.get('last_updated_date')}")
    print(f"url:       {r0.get('url')}")
    print(f"keywords:  {r0.get('matched_keywords')}")
    print()
    summary = r0.get('bill_summary') or ""
    if summary:
        print("--- bill_summary ---")
        print(summary)
    else:
        print("(no bill_summary in bills.parquet — open knesset_url via WebFetch for the explanatory note)")

    # initiators
    inits = rows.select(["initiator_person_id_native", "initiator_role", "initiator_ordinal"]).unique().sort("initiator_ordinal")
    if not inits.is_empty():
        print()
        print("--- initiators ---")
        for r in inits.iter_rows(named=True):
            print(f"  #{r['initiator_ordinal']} person_id_native={r['initiator_person_id_native']} role={r['initiator_role']}")


if __name__ == "__main__":
    main()
