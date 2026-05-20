"""Hello-world for ODATA Bills endpoint.

Goal: confirm access works, discover actual field names, and see what a K25
immigration-related bill looks like. No parquet output — just stdout.

Project convention: before any stage that hits an external API, run a
hello-world first. This is it for bills.
"""
from __future__ import annotations

import json
import httpx
import yaml
from pathlib import Path
from rich import print as rprint

BASE = "https://knesset.gov.il/Odata/ParliamentInfo.svc"
cfg = yaml.safe_load(open(Path(__file__).resolve().parents[2] / "configs" / "pipeline.yaml"))
KEYWORDS = cfg["odata"]["bill_keywords"]

HEADERS = {"Accept": "application/json"}
TIMEOUT = httpx.Timeout(30.0, connect=10.0)


def run(path: str, params: dict, label: str) -> dict:
    url = f"{BASE}/{path}"
    rprint(f"\n[bold cyan]{label}[/bold cyan]  GET {path}?{httpx.QueryParams(params)}")
    r = httpx.get(url, params=params, headers=HEADERS, timeout=TIMEOUT)
    rprint(f"  status: {r.status_code}  bytes: {len(r.content)}")
    if r.status_code != 200:
        rprint(f"  [red]body[/red]: {r.text[:400]}")
        return {}
    data = r.json()
    return data


def main() -> None:
    # 1. Top-1 ping: does KNS_Bill exist, what fields?
    data = run("KNS_Bill", {"$top": 1, "$format": "json"}, "Ping KNS_Bill")
    rows = data.get("value", [])
    if rows:
        rprint(f"  [bold]fields ({len(rows[0])}):[/bold] {list(rows[0].keys())}")
        rprint(f"  sample: {json.dumps({k: str(v)[:60] for k, v in rows[0].items()}, ensure_ascii=False, indent=2)}")

    # 2. Does KnessetNum filter work for K25?
    data = run("KNS_Bill",
               {"$filter": "KnessetNum eq 25", "$top": 3, "$format": "json",
                "$orderby": "LastUpdatedDate desc"},
               "K25 bills, top 3 by LastUpdatedDate desc")
    rows = data.get("value", [])
    rprint(f"  got {len(rows)} bills")
    for r in rows:
        name = r.get("Name") or r.get("BillName") or "(no name field)"
        rprint(f"    BillID={r.get('BillID')} Pub={r.get('PublicationDate')} LastUpd={r.get('LastUpdatedDate')}")
        rprint(f"      Name: {name[:200]}")

    # 3. Filter by one immigration keyword: substringof (ODATA v3) — NOT contains (v4)
    kw = "עולים"
    data = run("KNS_Bill",
               {"$filter": f"substringof('{kw}', Name) eq true and KnessetNum eq 25",
                "$top": 5, "$format": "json", "$orderby": "LastUpdatedDate desc"},
               f"K25 bills with '{kw}' in Name (top 5)")
    rows = data.get("value", [])
    rprint(f"  got {len(rows)} matches")
    for r in rows:
        rprint(f"    BillID={r.get('BillID')} {r.get('SubmissionDate')}")
        rprint(f"      Name: {(r.get('Name') or '')[:200]}")

    # 4. For one of those bills — fetch its initiators
    if rows:
        bill_id = rows[0].get("BillID")
        if bill_id:
            data = run("KNS_BillInitiator",
                       {"$filter": f"BillID eq {bill_id}", "$format": "json"},
                       f"Initiators of BillID={bill_id}")
            initiators = data.get("value", [])
            rprint(f"  got {len(initiators)} initiators")
            if initiators:
                rprint(f"  [bold]fields ({len(initiators[0])}):[/bold] {list(initiators[0].keys())}")
                for it in initiators[:10]:
                    rprint(f"    PersonID={it.get('PersonID')} IsMain={it.get('IsMainInitiator')}")

    # 5. Total K25 bills count (just get it with $count? ODATA v3 uses $inlinecount)
    data = run("KNS_Bill",
               {"$filter": "KnessetNum eq 25", "$top": 0, "$format": "json",
                "$inlinecount": "allpages"},
               "K25 total bill count")
    if isinstance(data, dict):
        cnt = data.get("odata.count") or data.get("__count") or "?"
        rprint(f"  K25 total bills: {cnt}")

    # 6. Count K25 bills matching ANY of our keywords (sequential, OR-style)
    rprint(f"\n[bold]K25 counts per keyword:[/bold]")
    total_ids = set()
    for kw in KEYWORDS:
        data = run("KNS_Bill",
                   {"$filter": f"substringof('{kw}', Name) eq true and KnessetNum eq 25",
                    "$top": 200, "$format": "json", "$select": "BillID,Name"},
                   f"  ({kw})")
        hits = data.get("value", [])
        rprint(f"    [cyan]{kw:30}[/cyan] → {len(hits)} bills")
        for h in hits:
            total_ids.add(h.get("BillID"))
    rprint(f"\n[green]unique K25 bills matching any keyword: {len(total_ids)}[/green]")


if __name__ == "__main__":
    main()
