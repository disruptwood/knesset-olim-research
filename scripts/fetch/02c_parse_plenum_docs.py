"""Parse downloaded K25 plenum .doc files into utterances parquet.

Reads:
  - data/raw/plenum_sessions.parquet
  - data/raw/plenum_documents.parquet
  - data/raw/plenum_docs/<document_id>.doc

Writes:
  - data/raw/plenum_speeches.parquet — one row per utterance

Uses scripts/helpers/_knesset_doc.py for the .doc → utterance parse.

Idempotent: skip if output exists; --force rebuilds.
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
SESSIONS_PATH = ROOT / CFG["paths"]["raw"] / "plenum_sessions.parquet"
DOCS_PATH = ROOT / CFG["paths"]["raw"] / "plenum_documents.parquet"
DOCS_DIR = ROOT / CFG["paths"]["raw"] / "plenum_docs"
OUT_PATH = ROOT / CFG["paths"]["raw"] / "plenum_speeches.parquet"

ALLOWED_GROUPS = {31}  # תור מליאה (per-topic transcript)


def _uid(session_id: str, document_id: str, order: int) -> str:
    return hashlib.sha1(f"{session_id}|{document_id}|{order}".encode()).hexdigest()[:16]


def main() -> None:
    force = "--force" in sys.argv
    if OUT_PATH.exists() and not force:
        rprint(f"[yellow]skip[/yellow] {OUT_PATH} exists. Use --force to rebuild.")
        return

    if not SESSIONS_PATH.exists() or not DOCS_PATH.exists():
        rprint(f"[red]missing inputs[/red] — run 02_fetch_odata_plenum.py first")
        sys.exit(1)

    sessions = pl.read_parquet(SESSIONS_PATH).select(
        ["session_id", "number", "start_date"]
    )
    docs = pl.read_parquet(DOCS_PATH).filter(
        pl.col("group_type_id").is_in(list(ALLOWED_GROUPS))
        & pl.col("application_desc").eq("DOC")
    )
    merged = docs.join(sessions, on="session_id", how="left")
    rprint(f"[bold cyan]parsing[/bold cyan] {merged.height} docs (group_type_ids={sorted(ALLOWED_GROUPS)})")

    ingested_at = now_ingested_at()
    source_version = f"plenum_parse:{date.today().isoformat()}"

    rows: list[dict] = []
    ok = missing = parse_fail = empty = 0
    for i, row in enumerate(merged.iter_rows(named=True), start=1):
        doc_id = row["document_id"]
        path = DOCS_DIR / f"{doc_id}.doc"
        if not path.exists():
            missing += 1
            continue
        try:
            segs = parse_doc(path)
            utts = segments_to_utterances(segs)
        except Exception as e:
            parse_fail += 1
            if parse_fail <= 10:
                rprint(f"  [red]parse fail[/red] {doc_id}: {type(e).__name__}: {e}")
            continue
        if not utts:
            empty += 1
            continue
        ok += 1
        for u in utts:
            rows.append({
                "utterance_id": _uid(row["session_id"], doc_id, u.order),
                "session_id": row["session_id"],
                "session_number": row["number"],
                "session_date": row["start_date"],
                "document_id": doc_id,
                "document_url": row["file_path"],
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
        if i % 1000 == 0:
            rprint(f"  {i}/{merged.height}  ok={ok} empty={empty} missing={missing} fail={parse_fail}  utts={len(rows)}")

    rprint(f"\n  parsed: {ok}  empty: {empty}  missing: {missing}  fail: {parse_fail}")
    rprint(f"  total utterances: {len(rows)}")

    schema = {
        "utterance_id": pl.Utf8,
        "session_id": pl.Utf8,
        "session_number": pl.Int64,
        "session_date": pl.Date,
        "document_id": pl.Utf8,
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
    rprint(f"  chair vs speaker: chair={df.filter(pl.col('is_chair')).height}  non-chair={df.filter(~pl.col('is_chair')).height}")
    rprint(f"  unique speakers: {df['speaker_name'].n_unique()}")
    rprint(f"  unique topics: {df['topic'].n_unique()}")
    rprint(f"  total chars of text: {df['text_len'].sum()/1e6:.2f} M chars")
    rprint(f"  session_date range: {df['session_date'].min()} → {df['session_date'].max()}")


if __name__ == "__main__":
    main()
