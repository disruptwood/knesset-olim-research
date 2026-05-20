"""Fetch K25 bills (immigration/citizenship keywords) + their initiators from ODATA.

Stage 4.2. Pre-req: scripts/fetch/04a_bills_hello.py already confirmed endpoint shape,
field names, OData v3 syntax (substringof, not contains). See schemas/raw_bills.md
for contract and docs/research.md for ODATA quirks.

Flow:
  1. For each keyword in configs/pipeline.yaml::odata.bill_keywords, query
     KNS_Bill with substringof(<kw>, Name) eq true and KnessetNum eq 25.
     Record which keywords matched which BillIDs.
  2. Deduplicate by BillID, keep union.
  3. For each unique BillID, GET KNS_BillInitiator?BillID eq <id>.
  4. Explode to rows (one per initiator; bills with no initiators → single
     "government" row).
  5. Write data/raw/bills.parquet.

All raw JSON responses cached in data/raw/odata_cache/<sha1(url)>.json.
Idempotent: if data/raw/bills.parquet exists, skip. Use --force to rebuild.
"""
from __future__ import annotations

import sys
from datetime import date
from pathlib import Path

import polars as pl
import yaml
from rich import print as rprint

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from scripts.helpers._odata import odata_get, odata_get_all, parse_odata_date, now_ingested_at  # noqa: E402
CFG = yaml.safe_load(open(ROOT / "configs" / "pipeline.yaml"))
KEYWORDS: list[str] = CFG["odata"]["bill_keywords"]
KNESSET_NUM = CFG["knesset"]["number"]

CACHE_DIR = ROOT / CFG["paths"]["raw"] / "odata_cache"
OUT_PATH = ROOT / CFG["paths"]["raw"] / "bills.parquet"
CACHE_DIR.mkdir(parents=True, exist_ok=True)
OUT_PATH.parent.mkdir(parents=True, exist_ok=True)


def fetch_bills_for_keyword(kw: str) -> list[dict]:
    flt = f"substringof('{kw}', Name) eq true and KnessetNum eq {KNESSET_NUM}"
    return odata_get_all("KNS_Bill", {"$filter": flt, "$orderby": "BillID"}, CACHE_DIR)


def fetch_initiators(bill_id: int) -> list[dict]:
    flt = f"BillID eq {bill_id}"
    return odata_get_all("KNS_BillInitiator", {"$filter": flt, "$orderby": "Ordinal"}, CACHE_DIR)


def bill_url(bill_id: str) -> str:
    return (
        "https://main.knesset.gov.il/Activity/Legislation/Laws/Pages/LawBill.aspx"
        f"?t=lawsuggestionssearch&lawitemid={bill_id}"
    )


def main() -> None:
    force = "--force" in sys.argv
    if OUT_PATH.exists() and not force:
        rprint(f"[yellow]skip[/yellow] {OUT_PATH} already exists. Use --force to rebuild.")
        return

    rprint(f"[bold cyan]Fetch K25 bills by {len(KEYWORDS)} keywords[/bold cyan]")

    # Phase 1: collect bills per keyword.
    bills_by_id: dict[int, dict] = {}
    matched_keywords: dict[int, list[str]] = {}
    for kw in KEYWORDS:
        rows = fetch_bills_for_keyword(kw)
        rprint(f"  [cyan]{kw:30}[/cyan] → {len(rows)} bills")
        for row in rows:
            bid = row["BillID"]
            bills_by_id.setdefault(bid, row)
            matched_keywords.setdefault(bid, []).append(kw)

    rprint(f"[green]unique K25 bills: {len(bills_by_id)}[/green]")

    # Phase 2: fetch initiators per bill.
    rprint("[bold cyan]Fetching initiators[/bold cyan]")
    initiators_by_bill: dict[int, list[dict]] = {}
    bills_no_initiator = 0
    for i, bid in enumerate(bills_by_id.keys(), start=1):
        ins = fetch_initiators(bid)
        initiators_by_bill[bid] = ins
        if not ins:
            bills_no_initiator += 1
        if i % 10 == 0:
            rprint(f"  {i}/{len(bills_by_id)}")
    rprint(f"  bills without KNS_BillInitiator rows: {bills_no_initiator}")

    # Phase 3: explode to rows.
    pull_date = date.today().isoformat()
    ingested_at = now_ingested_at()
    source_version = f"odata:{pull_date}"

    rows: list[dict] = []
    for bid, bill in bills_by_id.items():
        common = {
            "bill_id": str(bid),
            "bill_title": bill.get("Name"),
            "bill_summary": bill.get("SummaryLaw"),
            "last_updated_date": parse_odata_date(bill.get("LastUpdatedDate")),
            "publication_date": parse_odata_date(bill.get("PublicationDate")),
            "knesset_number": bill.get("KnessetNum"),
            "status_id": bill.get("StatusID"),
            "sub_type_desc": bill.get("SubTypeDesc"),
            "matched_keywords": sorted(set(matched_keywords[bid])),
            "url": bill_url(str(bid)),
            "source_version": source_version,
            "ingested_at": ingested_at,
        }
        ins_list = initiators_by_bill.get(bid, [])
        if not ins_list:
            rows.append({
                **common,
                "initiator_person_id_native": None,
                "initiator_role": "government",
                "initiator_ordinal": None,
                "initiator_is_initiator": None,
            })
            continue
        for ins in ins_list:
            ordinal = ins.get("Ordinal")
            rows.append({
                **common,
                "initiator_person_id_native": str(ins["PersonID"]) if ins.get("PersonID") is not None else None,
                "initiator_role": "main" if ordinal == 1 else "co",
                "initiator_ordinal": ordinal,
                "initiator_is_initiator": ins.get("IsInitiator"),
            })

    # Phase 4: write parquet.
    schema = {
        "bill_id": pl.Utf8,
        "bill_title": pl.Utf8,
        "bill_summary": pl.Utf8,
        "last_updated_date": pl.Date,
        "publication_date": pl.Date,
        "knesset_number": pl.Int64,
        "status_id": pl.Int64,
        "sub_type_desc": pl.Utf8,
        "initiator_person_id_native": pl.Utf8,
        "initiator_role": pl.Utf8,
        "initiator_ordinal": pl.Int64,
        "initiator_is_initiator": pl.Boolean,
        "matched_keywords": pl.List(pl.Utf8),
        "url": pl.Utf8,
        "source_version": pl.Utf8,
        "ingested_at": pl.Utf8,
    }
    df = pl.DataFrame(rows, schema=schema).sort(
        ["last_updated_date", "bill_id", "initiator_ordinal"],
        nulls_last=True,
    )
    df.write_parquet(OUT_PATH)

    # Summary.
    rprint(f"\n[bold green]wrote {OUT_PATH}[/bold green]")
    rprint(f"  rows: {df.height}  unique bills: {df['bill_id'].n_unique()}")
    rprint(f"  initiator_role dist: {df.group_by('initiator_role').len().to_dict(as_series=False)}")
    rprint(f"  last_updated_date range: {df['last_updated_date'].min()} → {df['last_updated_date'].max()}")
    mk_counts = df.group_by("matched_keywords").len().sort("len", descending=True).head(10)
    rprint(f"  top keyword combos:\n{mk_counts}")


if __name__ == "__main__":
    main()
