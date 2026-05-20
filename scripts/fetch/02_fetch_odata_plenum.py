"""Fetch K25 plenum session metadata + their document links from ODATA.

Stage 3.2 (plenum metadata only). Does NOT download the .doc files themselves —
that's scripts/fetch/02b_download_plenum_docs.py (different host, different concern).

Writes two parquet files:
  - data/raw/plenum_sessions.parquet — one row per session (385 for K25)
  - data/raw/plenum_documents.parquet — one row per document (tor/ptm/pdf)

All raw JSON cached in data/raw/odata_cache/<sha1(url)>.json.
Idempotent: skip if outputs exist, --force rebuilds.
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

from scripts.helpers._odata import odata_get_all, parse_odata_date, now_ingested_at  # noqa: E402
CFG = yaml.safe_load(open(ROOT / "configs" / "pipeline.yaml"))
KNESSET_NUM = CFG["knesset"]["number"]
K25_START = CFG["knesset"]["sworn_in"]  # date: 2022-11-15

CACHE_DIR = ROOT / CFG["paths"]["raw"] / "odata_cache"
OUT_SESSIONS = ROOT / CFG["paths"]["raw"] / "plenum_sessions.parquet"
OUT_DOCS = ROOT / CFG["paths"]["raw"] / "plenum_documents.parquet"
CACHE_DIR.mkdir(parents=True, exist_ok=True)


def fetch_sessions() -> list[dict]:
    start = str(K25_START)  # "2022-11-15"
    flt = f"StartDate ge datetime'{start}T00:00:00'"
    return odata_get_all(
        "KNS_PlenumSession",
        {"$filter": flt, "$orderby": "StartDate"},
        CACHE_DIR,
    )


def fetch_documents(session_id: int) -> list[dict]:
    return odata_get_all(
        "KNS_DocumentPlenumSession",
        {"$filter": f"PlenumSessionID eq {session_id}"},
        CACHE_DIR,
    )


def main() -> None:
    force = "--force" in sys.argv
    if OUT_SESSIONS.exists() and OUT_DOCS.exists() and not force:
        rprint(f"[yellow]skip[/yellow] both outputs exist. Use --force to rebuild.")
        return

    rprint(f"[bold cyan]Fetch K{KNESSET_NUM} plenum sessions (since {K25_START})[/bold cyan]")

    # 1. Sessions.
    raw_sessions = fetch_sessions()
    rprint(f"  got {len(raw_sessions)} sessions")

    sessions = [
        {
            "session_id": str(s["PlenumSessionID"]),
            "number": int(s["Number"]) if s.get("Number") is not None else None,
            "knesset_number": int(s["KnessetNum"]) if s.get("KnessetNum") is not None else None,
            "name": s.get("Name"),
            "start_date": parse_odata_date(s.get("StartDate")),
            "finish_date": parse_odata_date(s.get("FinishDate")),
            "is_special_meeting": bool(s.get("IsSpecialMeeting")) if s.get("IsSpecialMeeting") is not None else None,
            "last_updated_date": parse_odata_date(s.get("LastUpdatedDate")),
        }
        for s in raw_sessions
    ]

    # 2. Documents per session.
    rprint(f"[bold cyan]Fetch documents per session[/bold cyan]")
    docs: list[dict] = []
    for i, s in enumerate(sessions, start=1):
        d_rows = fetch_documents(int(s["session_id"]))
        for d in d_rows:
            docs.append({
                "document_id": str(d["DocumentPlenumSessionID"]),
                "session_id": str(d["PlenumSessionID"]),
                "group_type_id": int(d["GroupTypeID"]) if d.get("GroupTypeID") is not None else None,
                "group_type_desc": d.get("GroupTypeDesc"),
                "application_desc": d.get("ApplicationDesc"),  # DOC/PDF/HTML
                "file_path": d.get("FilePath"),
                "last_updated_date": parse_odata_date(d.get("LastUpdatedDate")),
            })
        if i % 50 == 0:
            rprint(f"  {i}/{len(sessions)}  docs so far: {len(docs)}")
    rprint(f"  total documents: {len(docs)}")

    # 3. Write.
    pull_date = date.today().isoformat()
    ingested_at = now_ingested_at()
    source_version = f"odata:{pull_date}"

    sessions_schema = {
        "session_id": pl.Utf8,
        "number": pl.Int64,
        "knesset_number": pl.Int64,
        "name": pl.Utf8,
        "start_date": pl.Date,
        "finish_date": pl.Date,
        "is_special_meeting": pl.Boolean,
        "last_updated_date": pl.Date,
    }
    for s in sessions:
        s["source_version"] = source_version
        s["ingested_at"] = ingested_at
    sessions_schema.update({"source_version": pl.Utf8, "ingested_at": pl.Utf8})

    docs_schema = {
        "document_id": pl.Utf8,
        "session_id": pl.Utf8,
        "group_type_id": pl.Int64,
        "group_type_desc": pl.Utf8,
        "application_desc": pl.Utf8,
        "file_path": pl.Utf8,
        "last_updated_date": pl.Date,
    }
    for d in docs:
        d["source_version"] = source_version
        d["ingested_at"] = ingested_at
    docs_schema.update({"source_version": pl.Utf8, "ingested_at": pl.Utf8})

    sess_df = pl.DataFrame(sessions, schema=sessions_schema).sort("start_date")
    docs_df = pl.DataFrame(docs, schema=docs_schema).sort(["session_id", "document_id"])
    sess_df.write_parquet(OUT_SESSIONS)
    docs_df.write_parquet(OUT_DOCS)

    # 4. Summary.
    rprint(f"\n[bold green]wrote:[/bold green]")
    rprint(f"  {OUT_SESSIONS} — {sess_df.height} sessions")
    rprint(f"    date range: {sess_df['start_date'].min()} → {sess_df['start_date'].max()}")
    rprint(f"    special meetings: {sess_df.filter(pl.col('is_special_meeting')).height}")
    rprint(f"  {OUT_DOCS} — {docs_df.height} documents")
    by_type = (
        docs_df.group_by(["group_type_id", "group_type_desc", "application_desc"])
        .len()
        .sort("len", descending=True)
        .head(15)
    )
    rprint(f"  documents by (group_type, application):\n{by_type}")


if __name__ == "__main__":
    main()
