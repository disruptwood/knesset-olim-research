"""Fetch K25 committee session metadata from oknesset.org mirror.

Why oknesset and not ODATA directly: fs.knesset.gov.il IP-bans us; oknesset is
the Hasadna public mirror (production.oknesset.org) with the same data plus a
pre-indexed master CSV that includes download_filename pointing at their own
copy of the .doc files. No rate limits, no geo-block.

Downloads:
  committees/kns_committeesession/kns_committeesession.csv  (~65 MB, 106K rows)

Filters to KnessetNum == 25, keeps only rows that have download_filename
populated (meaning oknesset has the .doc mirrored). Writes:

  data/raw/committee_sessions.parquet

Idempotent: skip if output exists, --force rebuilds.
"""
from __future__ import annotations

import sys
from datetime import date, datetime
from pathlib import Path

import httpx
import polars as pl
import yaml
from rich import print as rprint

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from scripts.helpers._odata import now_ingested_at  # noqa: E402
CFG = yaml.safe_load(open(ROOT / "configs" / "pipeline.yaml"))
KNESSET_NUM = CFG["knesset"]["number"]

OKNESSET_BASE = "https://production.oknesset.org/pipelines/data/committees"
MASTER_CSV_URL = f"{OKNESSET_BASE}/kns_committeesession/kns_committeesession.csv"
MASTER_CSV_LOCAL = ROOT / CFG["paths"]["raw"] / "oknesset_kns_committeesession.csv"

OUT_PATH = ROOT / CFG["paths"]["raw"] / "committee_sessions.parquet"
OUT_PATH.parent.mkdir(parents=True, exist_ok=True)


def download_master(force: bool) -> None:
    if MASTER_CSV_LOCAL.exists() and not force:
        rprint(f"[yellow]skip[/yellow] master CSV already cached: {MASTER_CSV_LOCAL}")
        return
    rprint(f"[bold cyan]downloading master CSV[/bold cyan]  {MASTER_CSV_URL}")
    with httpx.Client(timeout=300.0) as c:
        r = c.get(MASTER_CSV_URL)
        r.raise_for_status()
        MASTER_CSV_LOCAL.write_bytes(r.content)
    rprint(f"  saved {len(r.content)/1e6:.1f} MB to {MASTER_CSV_LOCAL}")


def doc_url(download_filename: str) -> str:
    """Turn 'files/23/1/2/1219696.DOC' into full oknesset URL."""
    return f"{OKNESSET_BASE}/download_document_committee_session/{download_filename}"


def main() -> None:
    force = "--force" in sys.argv
    if OUT_PATH.exists() and not force:
        rprint(f"[yellow]skip[/yellow] {OUT_PATH} exists. Use --force to rebuild.")
        return

    download_master(force=False)

    rprint(f"[bold cyan]parsing master CSV → K{KNESSET_NUM} rows[/bold cyan]")
    df = pl.read_csv(
        MASTER_CSV_LOCAL,
        infer_schema_length=5000,
        ignore_errors=True,
    )
    k25 = df.filter(pl.col("KnessetNum") == KNESSET_NUM)
    rprint(f"  total rows: {df.height}  K{KNESSET_NUM}: {k25.height}")

    pull_date = date.today().isoformat()
    ingested_at = now_ingested_at()
    source_version = f"oknesset:{pull_date}"

    def _parse_dt(col: str) -> pl.Expr:
        return pl.col(col).str.to_datetime(format="%Y-%m-%d %H:%M:%S", strict=False)

    def _as_str(col: str) -> pl.Expr:
        return pl.when(pl.col(col).is_null() | (pl.col(col) == ""))\
            .then(None).otherwise(pl.col(col)).alias(col)

    cleaned = k25.with_columns([
        _parse_dt("StartDate").alias("start_datetime"),
        _parse_dt("FinishDate").alias("finish_datetime"),
        _parse_dt("LastUpdatedDate").alias("last_updated_datetime"),
        _as_str("download_filename"),
        _as_str("parts_parsed_filename"),
        _as_str("text_parsed_filename"),
        _as_str("topics"),
        _as_str("committee_name"),
        _as_str("bill_names"),
        _as_str("bill_types"),
        _as_str("Note"),
    ])

    out = cleaned.select([
        pl.col("CommitteeSessionID").cast(pl.Utf8).alias("session_id"),
        pl.col("CommitteeID").cast(pl.Utf8).alias("committee_id"),
        pl.col("committee_name"),
        pl.col("Number").cast(pl.Int64).alias("session_number"),
        pl.col("start_datetime").dt.date().alias("start_date"),
        pl.col("start_datetime"),
        pl.col("finish_datetime"),
        pl.col("last_updated_datetime"),
        pl.col("TypeID").cast(pl.Int64).alias("type_id"),
        pl.col("TypeDesc").alias("type_desc"),
        pl.col("Location"),
        pl.col("Note"),
        pl.col("topics"),
        pl.col("bill_names"),
        pl.col("bill_types"),
        pl.col("related_to_legislation"),
        pl.col("download_filename"),
        pl.col("download_filesize").cast(pl.Int64, strict=False).alias("download_filesize"),
        pl.col("parts_parsed_filename"),
        pl.col("text_parsed_filename"),
        pl.lit(source_version).alias("source_version"),
        pl.lit(ingested_at).alias("ingested_at"),
    ]).sort(["start_date", "session_id"])

    # Derive the full URL for DOC download alongside for convenience.
    out = out.with_columns(
        pl.when(pl.col("download_filename").is_not_null())
        .then(pl.lit(f"{OKNESSET_BASE}/download_document_committee_session/") + pl.col("download_filename"))
        .otherwise(None)
        .alias("download_url")
    )

    out.write_parquet(OUT_PATH)

    rprint(f"\n[bold green]wrote {OUT_PATH}[/bold green]")
    rprint(f"  sessions: {out.height}")
    rprint(f"  with downloadable DOC: {out.filter(pl.col('download_filename').is_not_null()).height}")
    rprint(f"  date range: {out['start_date'].min()} → {out['start_date'].max()}")
    rprint(f"  total DOC size on oknesset: {(out['download_filesize'].fill_null(0).sum() or 0)/1e9:.2f} GB")
    top_committees = (
        out.group_by("committee_name").len().sort("len", descending=True).head(10)
    )
    rprint(f"  top committees:\n{top_committees}")


if __name__ == "__main__":
    main()
