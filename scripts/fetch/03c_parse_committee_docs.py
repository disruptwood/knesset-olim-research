"""Parse downloaded K25 committee .doc files into utterances parquet.

Reads:
  - data/raw/committee_sessions.parquet    (session metadata from oknesset)
  - data/raw/committee_docs/<session_id>.doc

Writes:
  - data/raw/committee_speeches.parquet — one row per utterance

Uses scripts/helpers/_knesset_doc.py for .doc → utterance parsing (same markup
convention as plenum). Idempotent; --force rebuilds.
"""
from __future__ import annotations

import hashlib
import sys
from datetime import date
from pathlib import Path

import polars as pl
import yaml
from rich import print as rprint

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from scripts.helpers._knesset_doc import parse_doc, segments_to_utterances  # noqa: E402
from scripts.helpers._odata import now_ingested_at  # noqa: E402
CFG = yaml.safe_load(open(ROOT / "configs" / "pipeline.yaml"))
SESSIONS_PATH = ROOT / CFG["paths"]["raw"] / "committee_sessions.parquet"
DOCS_DIR = ROOT / CFG["paths"]["raw"] / "committee_docs"
OUT_PATH = ROOT / CFG["paths"]["raw"] / "committee_speeches.parquet"


def _uid(session_id: str, order: int) -> str:
    return hashlib.sha1(f"cmt|{session_id}|{order}".encode()).hexdigest()[:16]


def main() -> None:
    force = "--force" in sys.argv
    if OUT_PATH.exists() and not force:
        rprint(f"[yellow]skip[/yellow] {OUT_PATH} exists. Use --force to rebuild.")
        return

    if not SESSIONS_PATH.exists():
        rprint(f"[red]missing {SESSIONS_PATH}[/red] — run 03_fetch_oknesset_committees.py first")
        sys.exit(1)

    sessions = pl.read_parquet(SESSIONS_PATH).filter(pl.col("download_filename").is_not_null())
    rprint(f"[bold cyan]parsing[/bold cyan] {sessions.height} K25 committee docs")

    ingested_at = now_ingested_at()
    source_version = f"committee_parse:{date.today().isoformat()}"

    rows: list[dict] = []
    ok = missing = parse_fail = empty = 0
    for i, row in enumerate(sessions.iter_rows(named=True), start=1):
        sid = row["session_id"]
        path = DOCS_DIR / f"{sid}.doc"
        if not path.exists():
            missing += 1
            continue
        try:
            segs = parse_doc(path)
            utts = segments_to_utterances(segs)
        except Exception as e:
            parse_fail += 1
            if parse_fail <= 10:
                rprint(f"  [red]parse fail[/red] {sid}: {type(e).__name__}: {e}")
            continue
        if not utts:
            empty += 1
            continue
        ok += 1
        for u in utts:
            rows.append({
                "utterance_id": _uid(sid, u.order),
                "session_id": sid,
                "committee_id": row["committee_id"],
                "committee_name": row["committee_name"],
                "session_number": row["session_number"],
                "session_date": row["start_date"],
                "session_type_desc": row["type_desc"],
                "session_topics": row["topics"],
                "session_bill_names": row["bill_names"],
                "document_url": row["download_url"],
                "utterance_order": u.order,
                "topic": u.topic,
                "speaker_raw": u.speaker_raw,
                "speaker_name": u.speaker_name,
                "speaker_role": u.speaker_role,
                "is_chair": u.is_chair,
                "is_continuation": u.is_continuation,
                "text": u.text,
                "text_len": len(u.text),
            })
        if i % 500 == 0:
            rprint(
                f"  {i}/{sessions.height}  ok={ok} empty={empty} missing={missing} "
                f"fail={parse_fail}  utts={len(rows)}"
            )

    rprint(f"\n  parsed: {ok}  empty: {empty}  missing: {missing}  fail: {parse_fail}")
    rprint(f"  total utterances: {len(rows)}")

    schema = {
        "utterance_id": pl.Utf8,
        "session_id": pl.Utf8,
        "committee_id": pl.Utf8,
        "committee_name": pl.Utf8,
        "session_number": pl.Int64,
        "session_date": pl.Date,
        "session_type_desc": pl.Utf8,
        "session_topics": pl.Utf8,
        "session_bill_names": pl.Utf8,
        "document_url": pl.Utf8,
        "utterance_order": pl.Int64,
        "topic": pl.Utf8,
        "speaker_raw": pl.Utf8,
        "speaker_name": pl.Utf8,
        "speaker_role": pl.Utf8,
        "is_chair": pl.Boolean,
        "is_continuation": pl.Boolean,
        "text": pl.Utf8,
        "text_len": pl.Int64,
    }
    for r in rows:
        r["source_version"] = source_version
        r["ingested_at"] = ingested_at
    schema.update({"source_version": pl.Utf8, "ingested_at": pl.Utf8})

    df = pl.DataFrame(rows, schema=schema).sort(["session_date", "session_id", "utterance_order"])
    df.write_parquet(OUT_PATH)

    rprint(f"\n[bold green]wrote {OUT_PATH}[/bold green]")
    rprint(f"  rows: {df.height}")
    rprint(f"  chair: {df.filter(pl.col('is_chair')).height}   non-chair: {df.filter(~pl.col('is_chair')).height}")
    rprint(f"  unique speakers: {df['speaker_name'].n_unique()}")
    rprint(f"  unique committees: {df['committee_name'].n_unique()}")
    rprint(f"  total chars: {df['text_len'].sum()/1e6:.2f} M")
    rprint(f"  date range: {df['session_date'].min()} → {df['session_date'].max()}")
    # Top committees by utterance count
    top_cmt = (
        df.group_by("committee_name").len().sort("len", descending=True).head(10)
    )
    rprint(f"  top committees:\n{top_cmt}")


if __name__ == "__main__":
    main()
