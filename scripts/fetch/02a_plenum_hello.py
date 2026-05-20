"""Hello-world for KNS_PlenumSession + related.

Goal: confirm endpoint shape, find field names, see how to get a document URL
for a plenum session, and estimate K25 session volume from 2022-11-15.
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
    # 1. Ping — what fields?
    data = run("KNS_PlenumSession", {"$top": 1, "$format": "json"}, "Ping KNS_PlenumSession")
    rows = data.get("value", [])
    if rows:
        rprint(f"  [bold]fields ({len(rows[0])}):[/bold] {list(rows[0].keys())}")
        rprint(f"  sample: {json.dumps({k: str(v)[:80] for k, v in rows[0].items()}, ensure_ascii=False, indent=2)}")

    # 2. K25 start = 2022-11-15. Count sessions since then.
    data = run("KNS_PlenumSession",
               {"$filter": "StartDate ge datetime'2022-11-15T00:00:00'",
                "$top": 0, "$format": "json", "$inlinecount": "allpages"},
               "K25 plenum session count (since 2022-11-15)")
    cnt = data.get("odata.count") or data.get("__count") or "?"
    rprint(f"  K25 plenum sessions: {cnt}")

    # 3. Latest 5 sessions.
    data = run("KNS_PlenumSession",
               {"$filter": "StartDate ge datetime'2022-11-15T00:00:00'",
                "$orderby": "StartDate desc", "$top": 5, "$format": "json"},
               "Latest 5 K25 plenum sessions")
    for r in data.get("value", []):
        rprint(f"    SessionID={r.get('PlenumSessionID') or r.get('SessionID')} "
               f"StartDate={r.get('StartDate')} "
               f"Num={r.get('Number')} "
               f"Name={str(r.get('Name') or r.get('Description') or '')[:80]}")

    # 4. Is there a KNS_DocumentPlenumSession? What does it contain?
    data = run("KNS_DocumentPlenumSession", {"$top": 3, "$format": "json"},
               "Ping KNS_DocumentPlenumSession")
    rows = data.get("value", [])
    if rows:
        rprint(f"  [bold]fields ({len(rows[0])}):[/bold] {list(rows[0].keys())}")
        for r in rows[:3]:
            rprint(f"    {json.dumps({k: str(v)[:60] for k, v in r.items()}, ensure_ascii=False)}")

    # 5. For one recent session — fetch its documents.
    latest = data.get("value", [])
    # Re-fetch the newest plenum session ID and its documents.
    sess = run("KNS_PlenumSession",
               {"$filter": "StartDate ge datetime'2024-01-01T00:00:00'",
                "$orderby": "StartDate desc", "$top": 1, "$format": "json"},
               "Newest 2024+ plenum session")
    sess_rows = sess.get("value", [])
    if sess_rows:
        sid = sess_rows[0].get("PlenumSessionID") or sess_rows[0].get("SessionID")
        if sid is not None:
            data = run("KNS_DocumentPlenumSession",
                       {"$filter": f"PlenumSessionID eq {sid}", "$format": "json"},
                       f"Documents of PlenumSessionID={sid}")
            for r in data.get("value", [])[:5]:
                rprint(f"    DocTypeID={r.get('GroupTypeID') or r.get('DocumentTypeID')} "
                       f"Name={str(r.get('Name') or r.get('ApplicationDesc') or '')[:60]} "
                       f"URL={str(r.get('FilePath') or r.get('Url') or '')[:100]}")


if __name__ == "__main__":
    main()
