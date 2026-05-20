#!/usr/bin/env python3
"""Stage 20 — keyword regex prefilter producing the candidate set for verification.

Reads:
  data/interim/records.parquet  (stage 11 output)
  data/raw/plenum_speeches.parquet, data/raw/committee_speeches.parquet
      (needed to find ±N same-speaker neighbours in the same session — the
      records schema doesn't carry session_id/utterance_order)

Writes:
  data/interim/candidates.parquet  (subset of records + match metadata)

Decision contract per row in the output:
  decision = 'pass'          — text contains a strong hit, or broad+anchor in
                               window (delegated to `match_keywords`). Applies
                               to speech, bill, and order rows.
  decision = 'context'       — same speaker, same session, within ±N utterances
                               of a 'pass' anchor (project rule: atom ≠ utterance)
  decision = 'media'         — pre-classified DR or manually-curated quote,
                               kept regardless of keyword match so the
                               downstream verification stage sees the seed
  decision = 'preclassified' — `source='vote'` rows whose `tone` is already
                               inherited from `bills_classified` (pass-through).
                               Votes without a known bill tone are dropped
                               here — they're not actionable in the final
                               without a manual bill classification

Text used for regex per record_type:
  speech → text (Hebrew, normalized)
  bill   → bill_title
  order  → concat(order_title, order_description)  (broader: title alone is too short)

`strong_hits`, `broad_hits`, `anchor_hits` — `|`-joined match substrings
(empty string when no hit); per-row, not aggregated.

Idempotent: skip if candidates.parquet exists; `--force` rebuilds.
"""

from __future__ import annotations

import sys
from pathlib import Path

import polars as pl
import yaml
from rich import print as rprint

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.helpers._hebrew_normalize import normalize_expr  # noqa: E402
from scripts.helpers._keyword_filter import match_keywords  # noqa: E402

CFG = yaml.safe_load((ROOT / "configs" / "pipeline.yaml").read_text(encoding="utf-8"))
INTERIM = ROOT / CFG["paths"]["interim"]
RAW = ROOT / CFG["paths"]["raw"]

IN_PATH = INTERIM / "records.parquet"
OUT_PATH = INTERIM / "candidates.parquet"

# Neighbour window for context expansion (±N same-speaker utterances). 3 is a
# pragmatic default per PLAN step 3 ("±2-5"); raise via env if needed.
WINDOW = 3


def _apply_match(text: str | None) -> dict:
    if not text:
        return {"strong": "", "broad": "", "anchors": "", "decision": "reject"}
    r = match_keywords(text)
    return {
        "strong": "|".join(r["strong"]),
        "broad": "|".join(r["broad"]),
        "anchors": "|".join(r["anchors"]),
        "decision": r["decision"],
    }


_MATCH_DTYPE = pl.Struct(
    [
        pl.Field("strong", pl.Utf8),
        pl.Field("broad", pl.Utf8),
        pl.Field("anchors", pl.Utf8),
        pl.Field("decision", pl.Utf8),
    ]
)


def _candidate_text() -> pl.Expr:
    """Pick the text we run the regex over per record_type.

    - speech: `text` (normalized Hebrew utterance)
    - bill:   `bill_title` (summaries are too long and noisy for prefilter)
    - order:  concatenated `order_title` + `\\n` + `order_description`
              (title alone may be a one-liner; description carries the body)
    - vote:   '' (votes go via the preclassified pass-through, no regex)
    """
    order_text = pl.concat_str(
        [
            pl.col("order_title").fill_null(""),
            pl.lit("\n"),
            pl.col("order_description").fill_null(""),
        ]
    )
    return (
        pl.when(pl.col("record_type") == "speech")
        .then(pl.col("text"))
        .when(pl.col("record_type") == "bill")
        .then(pl.col("bill_title"))
        .when(pl.col("record_type") == "order")
        .then(order_text)
        .otherwise(pl.lit(""))
    )


def _load_neighbour_index() -> pl.DataFrame:
    """Combined plenum+committee utterances with normalized speaker key
    and a thread_pos rank within (session_id, normalized speaker)."""
    plenum = pl.read_parquet(RAW / "plenum_speeches.parquet").select(
        ["utterance_id", "session_id", "utterance_order", "speaker_name"]
    )
    committee = pl.read_parquet(RAW / "committee_speeches.parquet").select(
        ["utterance_id", "session_id", "utterance_order", "speaker_name"]
    )
    raw = pl.concat([plenum, committee], how="vertical")
    raw = raw.with_columns(normalize_expr("speaker_name").alias("_spk_norm"))
    # Rank within (session_id, _spk_norm) by utterance_order; dense rank so
    # |Δpos|≤N matches "Nth nearest same-speaker line."
    raw = raw.with_columns(
        pl.col("utterance_order")
        .rank(method="ordinal")
        .over(["session_id", "_spk_norm"])
        .cast(pl.Int64)
        .alias("thread_pos"),
    )
    return raw.select(["utterance_id", "session_id", "_spk_norm", "thread_pos"])


def main() -> None:
    force = "--force" in sys.argv
    if OUT_PATH.exists() and not force:
        rprint(f"[yellow]skip[/yellow] {OUT_PATH} exists. Use --force to rebuild.")
        return
    if not IN_PATH.exists():
        rprint(f"[red]missing[/red] {IN_PATH} — run scripts/normalize/11_merge_records.py first")
        sys.exit(1)

    rprint(f"[bold cyan]reading[/bold cyan] {IN_PATH}")
    records = pl.read_parquet(IN_PATH)
    rprint(f"  rows: {records.height:,}")

    # --- 1. apply match_keywords row-by-row on the candidate text -----------
    rprint("[bold cyan]applying keyword regex[/bold cyan]")
    records = records.with_columns(_candidate_text().alias("_candidate_text"))
    records = records.with_columns(
        pl.col("_candidate_text")
        .map_elements(_apply_match, return_dtype=_MATCH_DTYPE)
        .alias("_match")
    )
    records = records.with_columns(
        pl.col("_match").struct.field("strong").alias("strong_hits"),
        pl.col("_match").struct.field("broad").alias("broad_hits"),
        pl.col("_match").struct.field("anchors").alias("anchor_hits"),
        pl.col("_match").struct.field("decision").alias("_keyword_decision"),
    ).drop("_match", "_candidate_text")

    n_pass = records.filter(pl.col("_keyword_decision") == "pass").height
    rprint(f"  keyword pass: [green]{n_pass:,}[/green] ({100 * n_pass / records.height:.3f}%)")

    # --- 2. anchors: speech/bill/order rows that passed; media + votes go via
    # pass-through branches.
    speech_anchors = records.filter(
        (pl.col("_keyword_decision") == "pass")
        & (pl.col("record_type") == "speech")
        & pl.col("source").is_in(["plenary", "committee"])
    )
    bill_anchors = records.filter(
        (pl.col("_keyword_decision") == "pass") & (pl.col("record_type") == "bill")
    )
    order_anchors = records.filter(
        (pl.col("_keyword_decision") == "pass") & (pl.col("record_type") == "order")
    )
    media_pass = records.filter(pl.col("source") == "media")
    # Votes with inherited tone (from bills_classified) pass through. Votes
    # without inherited tone are dropped — they're votes on non-classified
    # bills or non-bill items (motions, no-confidence) and aren't actionable
    # in the final without manual bill classification.
    vote_pass = records.filter(
        (pl.col("source") == "vote") & pl.col("tone").is_not_null()
    )
    rprint(
        f"  ↳ speech anchors: {speech_anchors.height:,}  "
        f"bill anchors: {bill_anchors.height:,}  "
        f"order anchors: {order_anchors.height:,}  "
        f"media pass-through: {media_pass.height:,}  "
        f"vote preclassified: {vote_pass.height:,}"
    )

    # --- 3. expand context neighbours for plenum/committee anchors --------
    neighbour_ids: pl.DataFrame
    if speech_anchors.height:
        rprint(f"[bold cyan]expanding ±{WINDOW} same-speaker neighbours[/bold cyan]")
        nbidx = _load_neighbour_index()
        anchor_pos = (
            speech_anchors.select(pl.col("source_native_id").alias("utterance_id"))
            .join(nbidx, on="utterance_id", how="inner")
            .rename({"thread_pos": "anchor_pos"})
        )
        peers = anchor_pos.join(nbidx, on=["session_id", "_spk_norm"], how="inner")
        peers = peers.filter((pl.col("thread_pos") - pl.col("anchor_pos")).abs() <= WINDOW)
        neighbour_ids = peers.select(
            pl.col("utterance_id_right").alias("source_native_id")
        ).unique()
        rprint(f"  expanded neighbour utterances: {neighbour_ids.height:,} (after dedup)")
    else:
        neighbour_ids = pl.DataFrame({"source_native_id": []}, schema={"source_native_id": pl.Utf8})

    # --- 4. assemble candidates ---------------------------------------------
    # order_anchors are independent atoms (no context-window expansion) —
    # treat them as anchors but they won't pull in neighbours since the
    # neighbour index only covers speeches.
    anchor_ids = pl.concat(
        [
            speech_anchors.select("record_id"),
            bill_anchors.select("record_id"),
            order_anchors.select("record_id"),
        ],
        how="vertical",
    )
    neighbour_records = (
        records.join(neighbour_ids, on="source_native_id", how="inner")
        .join(anchor_ids, on="record_id", how="anti")
        .with_columns(pl.lit("context").alias("decision"))
    )
    anchor_records = records.join(anchor_ids, on="record_id", how="semi").with_columns(
        pl.lit("pass").alias("decision")
    )
    media_records = media_pass.join(anchor_ids, on="record_id", how="anti").with_columns(
        pl.lit("media").alias("decision")
    )
    vote_records = vote_pass.join(anchor_ids, on="record_id", how="anti").with_columns(
        pl.lit("preclassified").alias("decision")
    )

    candidates = pl.concat(
        [anchor_records, neighbour_records, media_records, vote_records],
        how="diagonal_relaxed",
    ).drop("_keyword_decision")

    candidates = candidates.sort(["date", "record_type", "source_native_id"])
    candidates.write_parquet(OUT_PATH)

    rprint(f"\n[bold green]wrote[/bold green] {OUT_PATH}")
    rprint(
        f"  rows: {candidates.height:,}  ({100 * candidates.height / records.height:.2f}% of records)"
    )
    for r in (
        candidates.group_by("decision")
        .agg(pl.len().alias("n"))
        .sort("n", descending=True)
        .iter_rows(named=True)
    ):
        rprint(f"  {r['decision']:8} {r['n']:>10,}")


if __name__ == "__main__":
    main()
