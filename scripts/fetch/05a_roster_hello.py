"""Hello-world for KNS_Person + KNS_PersonToPosition.

Goal: discover field names, see what a real K25 MK row looks like, and figure
out how to filter for Knesset-25 members (there's no direct KnessetNum column
on KNS_Person — membership comes from KNS_PersonToPosition / KNS_KnessetDates).
"""
from __future__ import annotations

import json
import httpx
from rich import print as rprint

BASE = "https://knesset.gov.il/Odata/ParliamentInfo.svc"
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
    return r.json()


def main() -> None:
    # 1. Ping KNS_Person — what fields exist?
    data = run("KNS_Person", {"$top": 1, "$format": "json"}, "Ping KNS_Person")
    rows = data.get("value", [])
    if rows:
        rprint(f"  [bold]fields ({len(rows[0])}):[/bold] {list(rows[0].keys())}")
        rprint(f"  sample: {json.dumps({k: str(v)[:60] for k, v in rows[0].items()}, ensure_ascii=False, indent=2)}")

    # 2. A known K25 MK — PersonID 30722 appears in our bills (likely Malinovsky or similar).
    for pid in (30722, 563, 30842, 30123):
        data = run("KNS_Person",
                   {"$filter": f"PersonID eq {pid}", "$format": "json"},
                   f"Lookup PersonID={pid}")
        rows = data.get("value", [])
        for r in rows:
            rprint(f"    PersonID={r.get('PersonID')} "
                   f"{r.get('FirstName','')} {r.get('LastName','')} "
                   f"| {r.get('FirstNameEng','')} {r.get('LastNameEng','')}")

    # 3. KNS_PersonToPosition — schema?
    data = run("KNS_PersonToPosition", {"$top": 3, "$format": "json"}, "Ping KNS_PersonToPosition")
    rows = data.get("value", [])
    if rows:
        rprint(f"  [bold]fields ({len(rows[0])}):[/bold] {list(rows[0].keys())}")
        for r in rows[:3]:
            rprint(f"    {json.dumps({k: str(v)[:40] for k, v in r.items()}, ensure_ascii=False)}")

    # 4. Positions for PersonID=30722 — to see faction history & knesset membership.
    data = run("KNS_PersonToPosition",
               {"$filter": "PersonID eq 30722", "$format": "json",
                "$orderby": "StartDate desc"},
               "Positions of PersonID=30722")
    rows = data.get("value", [])
    rprint(f"  got {len(rows)} positions")
    for r in rows[:5]:
        rprint(f"    KnessetNum={r.get('KnessetNum')} PositionID={r.get('PositionID')} "
               f"FactionID={r.get('FactionID')} {r.get('StartDate')} → {r.get('FinishDate')}")

    # 5. Does KNS_PersonToPosition carry KnessetNum? If yes — filter K25 members via
    # distinct PersonID where KnessetNum == 25.
    data = run("KNS_PersonToPosition",
               {"$filter": "KnessetNum eq 25", "$top": 5, "$format": "json",
                "$inlinecount": "allpages"},
               "Sanity: KNS_PersonToPosition KnessetNum=25 count")
    cnt = data.get("odata.count") or data.get("__count") or "?"
    rprint(f"  K25 position rows total: {cnt}")

    # 6. Position catalog — KNS_Position has names like 'חבר כנסת', 'שר', 'יו״ר ועדה'.
    data = run("KNS_Position", {"$top": 20, "$format": "json"}, "Position catalog (top 20)")
    for r in data.get("value", [])[:20]:
        rprint(f"    PositionID={r.get('PositionID')} {r.get('Description')}")

    # 7. Faction catalog — KNS_Faction (has Hebrew/English names).
    data = run("KNS_Faction", {"$top": 5, "$format": "json"}, "Faction catalog (ping)")
    rows = data.get("value", [])
    if rows:
        rprint(f"  [bold]fields ({len(rows[0])}):[/bold] {list(rows[0].keys())}")
        for r in rows[:5]:
            rprint(f"    FactionID={r.get('FactionID')} KnessetNum={r.get('KnessetNum')} Name={r.get('Name')}")


if __name__ == "__main__":
    main()
