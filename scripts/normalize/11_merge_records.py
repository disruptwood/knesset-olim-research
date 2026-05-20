#!/usr/bin/env python3
"""Stage 11 — merge raw sources into the unified `records.parquet`.

Inputs:
  data/raw/plenum_speeches.parquet      → speech / plenary
  data/raw/committee_speeches.parquet   → speech / committee
  data/raw/bills.parquet                → bill   / bill_initiation
  data/raw/orders.parquet               → order  / ministerial_order
  data/interim/dr_verified.parquet      → speech / media (Hebrew quotes)
  data/interim/liza_doc_records.parquet → speech / media (Russian quotes)
  data/interim/votes_enriched.parquet   → vote   / vote
      + data/interim/bills_classified.parquet (tone inheritance, optional)

Output:
  data/interim/records.parquet  (schema → schemas/records.md)
  data/interim/records_unresolved.jsonl  (rows dropped because no person_id)

Person_id resolution:
  - Plenum/committee: speaker_name (normalized) → roster.person_id_native
  - Bills: initiator_person_id_native is already the native PersonID (direct)
  - DR/Liza: mk_name_he / speaker_name_he (normalized) → roster.person_id_native
  - Orders: synthesised 'government' (orders are institutional — no MK)
  - Votes: votes_enriched.person_id == roster.person_id_native → 'odata_<id>'
Non-MK speakers (guests, ministers from outside the Knesset, officials) drop
out — that's intentional.

Vote tone inheritance:
  - votes whose bill is present in bills_classified get tone pre-filled
    (vote_value × bill.tone → vote-row tone), matching the rule documented
    in PLAN.md §B. Bills with no manual classification leave tone=null;
    those rows still land in records.parquet, but the export stage drops
    null-tone votes (they're not in the final until bills_classified grows).

Roster enrichment is partial: ODATA-only (mk_name_he, current_faction_he).
`mk_is_russian_oleh`, `mk_cob`, `mk_yoi` need IsraParlTweet metadata.csv from
stage 12_enrich_roster.py (TODO) — populated as null for now.

Idempotent: skip if records.parquet exists. `--force` rebuilds.
"""

from __future__ import annotations

import hashlib
import json
import sys
from datetime import UTC, datetime
from pathlib import Path

import polars as pl
import yaml
from rich import print as rprint

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.helpers._hebrew_normalize import normalize, normalize_expr  # noqa: E402

CFG = yaml.safe_load((ROOT / "configs" / "pipeline.yaml").read_text(encoding="utf-8"))
RAW = ROOT / CFG["paths"]["raw"]
INTERIM = ROOT / CFG["paths"]["interim"]

OUT_PATH = INTERIM / "records.parquet"
UNRESOLVED_PATH = INTERIM / "records_unresolved.jsonl"

# StatusID → string label. Cluster of 5 ints seen in K25 bills; the public
# OData service has no KNS_BillStatus endpoint, so we keep them as ints-as-
# strings for stable downstream filtering. Human-readable mapping is stretch
# (see records.md note).
STATUS_ID_TO_LABEL: dict[int, str] = {
    104: "104",
    118: "118",
    122: "122",
    150: "150",
    177: "177",
}


def _now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _sha1_expr(prefix: str, *cols: str) -> pl.Expr:
    """Build a sha1 over '|'-joined columns; nulls become 'null' to keep ID stable."""
    parts: list[pl.Expr] = [pl.lit(prefix)]
    for c in cols:
        parts.append(pl.col(c).cast(pl.Utf8).fill_null("null"))
    joined = pl.concat_str(parts, separator="|")
    return joined.map_elements(
        lambda s: hashlib.sha1(s.encode("utf-8")).hexdigest(),
        return_dtype=pl.Utf8,
    )


def _date_to_iso() -> pl.Expr:
    """Return an Expr that converts the current frame's `date_src` to ISO Utf8.

    Accepts either pl.Date or pl.Utf8 — Utf8 is passed through unchanged
    (DR/Liza store dates as 'YYYY-MM-DD' strings).
    """
    raise NotImplementedError  # use _coerce_date inline


def _coerce_date(df: pl.DataFrame, src: str, out: str = "date") -> pl.DataFrame:
    """Add `out` column as ISO-date string; preserve nulls."""
    col = df[src]
    if col.dtype == pl.Date or col.dtype == pl.Datetime:
        return df.with_columns(pl.col(src).cast(pl.Utf8).alias(out))
    if col.dtype == pl.Utf8:
        return df.with_columns(pl.col(src).alias(out))
    return df.with_columns(pl.col(src).cast(pl.Utf8).alias(out))


def _year_from_iso() -> pl.Expr:
    """Pull `YYYY` from an ISO-date Utf8 column called `date`."""
    return pl.col("date").str.slice(0, 4).cast(pl.Int64, strict=False).alias("year")


# ---------------------------------------------------------------------------
# Roster lookup
# ---------------------------------------------------------------------------


def load_roster() -> pl.DataFrame:
    """Return a roster DataFrame keyed by person_id_native + normalized name.

    Columns: person_id_native, person_id, mk_name_he_norm, mk_name_he,
             faction, party, mk_name_en, is_coalition, mk_is_russian_oleh,
             mk_cob, mk_yoi.
    """
    df = pl.read_parquet(RAW / "roster.parquet").select(
        ["person_id_native", "mk_name_he", "current_faction_he"]
    )
    return df.with_columns(
        normalize_expr("mk_name_he").alias("mk_name_he_norm"),
        ("odata_" + pl.col("person_id_native")).alias("person_id"),
        pl.col("current_faction_he").alias("faction"),
        pl.col("current_faction_he").alias("party"),
        pl.lit(None, dtype=pl.Utf8).alias("mk_name_en"),
        pl.lit(None, dtype=pl.Boolean).alias("is_coalition"),
        pl.lit(None, dtype=pl.Boolean).alias("mk_is_russian_oleh"),
        pl.lit(None, dtype=pl.Utf8).alias("mk_cob"),
        pl.lit(None, dtype=pl.Int64).alias("mk_yoi"),
    )


ROSTER_COLS = [
    "person_id",
    "mk_name_he",
    "mk_name_en",
    "faction",
    "party",
    "is_coalition",
    "mk_is_russian_oleh",
    "mk_cob",
    "mk_yoi",
]


# ---------------------------------------------------------------------------
# Output schema (column order matters for parquet readers).
# ---------------------------------------------------------------------------


COMMON_COLS = [
    "record_id",
    "record_type",
    "source",
    "source_native_id",
    "date",
    "year",
    "url",
    "person_id",
    "mk_name_he",
    "mk_name_en",
    "faction",
    "party",
    "is_coalition",
    "mk_is_russian_oleh",
    "mk_cob",
    "mk_yoi",
    "source_version",
    "ingested_at",
]
SPEECH_COLS = ["venue", "topic", "is_qa", "is_chair", "text_raw", "text"]
BILL_COLS = ["bill_id", "bill_title", "bill_summary", "initiator_role", "bill_status"]
ORDER_COLS = [
    "order_title",
    "order_description",
    "affects_olim_how",
    "direction_manual",
    "ministry",
]
VOTE_COLS = ["vote_id", "vote_value", "linked_bill_id", "tone"]
ALL_COLS = COMMON_COLS + SPEECH_COLS + BILL_COLS + ORDER_COLS + VOTE_COLS

NULL_SPEECH_EXPRS = [
    pl.lit(None, dtype=pl.Utf8).alias("venue"),
    pl.lit(None, dtype=pl.Utf8).alias("topic"),
    pl.lit(None, dtype=pl.Boolean).alias("is_qa"),
    pl.lit(None, dtype=pl.Boolean).alias("is_chair"),
    pl.lit(None, dtype=pl.Utf8).alias("text_raw"),
    pl.lit(None, dtype=pl.Utf8).alias("text"),
]
NULL_BILL_EXPRS = [
    pl.lit(None, dtype=pl.Utf8).alias("bill_id"),
    pl.lit(None, dtype=pl.Utf8).alias("bill_title"),
    pl.lit(None, dtype=pl.Utf8).alias("bill_summary"),
    pl.lit(None, dtype=pl.Utf8).alias("initiator_role"),
    pl.lit(None, dtype=pl.Utf8).alias("bill_status"),
]
NULL_ORDER_EXPRS = [pl.lit(None, dtype=pl.Utf8).alias(c) for c in ORDER_COLS]
NULL_VOTE_EXPRS = [pl.lit(None, dtype=pl.Utf8).alias(c) for c in VOTE_COLS]


# ---------------------------------------------------------------------------
# Source transforms
# ---------------------------------------------------------------------------


def _attach_roster_by_name(
    df: pl.DataFrame, roster: pl.DataFrame, name_col: str
) -> tuple[pl.DataFrame, pl.DataFrame]:
    """Inner-join on normalized name. Returns (matched, unmatched)."""
    df = df.with_columns(normalize_expr(name_col).alias("_name_norm"))
    matched = df.join(roster, left_on="_name_norm", right_on="mk_name_he_norm", how="inner").drop(
        "_name_norm"
    )
    unmatched = df.join(
        roster.select("mk_name_he_norm"),
        left_on="_name_norm",
        right_on="mk_name_he_norm",
        how="anti",
    ).drop("_name_norm")
    return matched, unmatched


def from_plenum(roster: pl.DataFrame, ingested_at: str) -> tuple[pl.DataFrame, pl.DataFrame]:
    df = pl.read_parquet(RAW / "plenum_speeches.parquet")
    rprint(f"  [cyan]plenum[/cyan]: {df.height:,} utterances")
    matched, unmatched = _attach_roster_by_name(df, roster, "speaker_name")
    matched = _coerce_date(matched, "session_date")
    matched = matched.with_columns(
        pl.lit("speech", dtype=pl.Utf8).alias("record_type"),
        pl.lit("plenary", dtype=pl.Utf8).alias("source"),
        pl.col("utterance_id").alias("source_native_id"),
        pl.col("document_url").alias("url"),
        _sha1_expr("speech", "utterance_id").alias("record_id"),
        _year_from_iso(),
        pl.col("source_version"),
        pl.lit(ingested_at).alias("ingested_at"),
        pl.lit("plenary", dtype=pl.Utf8).alias("venue"),
        normalize_expr("topic").alias("topic"),
        pl.lit(False).alias("is_qa"),
        pl.col("is_chair").cast(pl.Boolean),
        pl.col("text").alias("text_raw"),
        normalize_expr("text").alias("text"),
        *NULL_BILL_EXPRS,
        *NULL_ORDER_EXPRS,
        *NULL_VOTE_EXPRS,
    )
    return matched.select(ALL_COLS), unmatched.select(["speaker_name"]).with_columns(
        pl.lit("plenary").alias("source")
    )


def from_committee(roster: pl.DataFrame, ingested_at: str) -> tuple[pl.DataFrame, pl.DataFrame]:
    df = pl.read_parquet(RAW / "committee_speeches.parquet")
    rprint(f"  [cyan]committee[/cyan]: {df.height:,} utterances")
    matched, unmatched = _attach_roster_by_name(df, roster, "speaker_name")
    matched = _coerce_date(matched, "session_date")
    matched = matched.with_columns(
        pl.lit("speech", dtype=pl.Utf8).alias("record_type"),
        pl.lit("committee", dtype=pl.Utf8).alias("source"),
        pl.col("utterance_id").alias("source_native_id"),
        pl.col("document_url").alias("url"),
        _sha1_expr("speech", "utterance_id").alias("record_id"),
        _year_from_iso(),
        pl.col("source_version"),
        pl.lit(ingested_at).alias("ingested_at"),
        normalize_expr("committee_name").alias("venue"),
        normalize_expr("topic").alias("topic"),
        pl.lit(False).alias("is_qa"),
        pl.col("is_chair").cast(pl.Boolean),
        pl.col("text").alias("text_raw"),
        normalize_expr("text").alias("text"),
        *NULL_BILL_EXPRS,
        *NULL_ORDER_EXPRS,
        *NULL_VOTE_EXPRS,
    )
    return matched.select(ALL_COLS), unmatched.select(["speaker_name"]).with_columns(
        pl.lit("committee").alias("source")
    )


def from_bills(roster: pl.DataFrame, ingested_at: str) -> tuple[pl.DataFrame, pl.DataFrame]:
    df = pl.read_parquet(RAW / "bills.parquet")
    rprint(f"  [cyan]bills[/cyan]: {df.height:,} bill-initiator rows")

    # Government bills: initiator_person_id_native is null → keep with synthetic
    # person_id = 'government' so we don't lose them.
    gov = df.filter(pl.col("initiator_person_id_native").is_null())
    mks = df.filter(pl.col("initiator_person_id_native").is_not_null())

    # Resolve MK initiators against roster.
    matched = mks.join(
        roster, left_on="initiator_person_id_native", right_on="person_id_native", how="inner"
    )
    unmatched = (
        mks.join(
            roster.select("person_id_native"),
            left_on="initiator_person_id_native",
            right_on="person_id_native",
            how="anti",
        )
        .select(["bill_id", "initiator_person_id_native"])
        .with_columns(pl.lit("bill_initiation").alias("source"))
    )

    # Government bills: stamp synthetic roster fields.
    if gov.height:
        gov_stamped = gov.with_columns(
            pl.lit("government", dtype=pl.Utf8).alias("person_id"),
            pl.lit(None, dtype=pl.Utf8).alias("mk_name_he"),
            pl.lit(None, dtype=pl.Utf8).alias("mk_name_en"),
            pl.lit(None, dtype=pl.Utf8).alias("faction"),
            pl.lit(None, dtype=pl.Utf8).alias("party"),
            pl.lit(None, dtype=pl.Boolean).alias("is_coalition"),
            pl.lit(None, dtype=pl.Boolean).alias("mk_is_russian_oleh"),
            pl.lit(None, dtype=pl.Utf8).alias("mk_cob"),
            pl.lit(None, dtype=pl.Int64).alias("mk_yoi"),
        )
        combined = pl.concat([matched, gov_stamped], how="diagonal_relaxed")
    else:
        combined = matched

    combined = _coerce_date(combined, "last_updated_date")

    # bill_status: map known IDs, fall back to str(id)
    status_label = (
        pl.col("status_id")
        .cast(pl.Int64, strict=False)
        .replace_strict(
            STATUS_ID_TO_LABEL,
            default=pl.col("status_id").cast(pl.Utf8, strict=False),
            return_dtype=pl.Utf8,
        )
    )
    # Fill initiator_person_id_native for government rows so source_native_id is stable.
    pid_for_id = pl.col("initiator_person_id_native").fill_null("government")
    combined = combined.with_columns(
        pl.lit("bill", dtype=pl.Utf8).alias("record_type"),
        pl.lit("bill_initiation", dtype=pl.Utf8).alias("source"),
        pl.concat_str([pl.col("bill_id"), pid_for_id], separator=":").alias("source_native_id"),
        pl.col("url"),
        _sha1_expr("bill", "bill_id", "initiator_person_id_native").alias("record_id"),
        _year_from_iso(),
        pl.col("source_version"),
        pl.lit(ingested_at).alias("ingested_at"),
        *NULL_SPEECH_EXPRS,
        pl.col("bill_id").cast(pl.Utf8),
        normalize_expr("bill_title").alias("bill_title"),
        normalize_expr("bill_summary").alias("bill_summary"),
        pl.col("initiator_role"),
        status_label.alias("bill_status"),
        *NULL_ORDER_EXPRS,
        *NULL_VOTE_EXPRS,
    )
    return combined.select(ALL_COLS), unmatched


def from_dr(roster: pl.DataFrame, ingested_at: str) -> tuple[pl.DataFrame, pl.DataFrame]:
    df = pl.read_parquet(INTERIM / "dr_verified.parquet").filter(
        ~pl.col("quarantine").fill_null(False)
    )
    rprint(f"  [cyan]dr_verified[/cyan]: {df.height:,} non-quarantined quotes")
    matched, unmatched = _attach_roster_by_name(df, roster, "mk_name_he")
    matched = (
        _coerce_date(matched, "date", out="date_iso").drop("date").rename({"date_iso": "date"})
    )
    matched = matched.with_columns(
        pl.lit("speech", dtype=pl.Utf8).alias("record_type"),
        pl.lit("media", dtype=pl.Utf8).alias("source"),
        pl.col("_dedup_key").alias("source_native_id"),
        pl.col("source_url").alias("url"),
        _sha1_expr("speech_dr", "_dedup_key").alias("record_id"),
        _year_from_iso(),
        (pl.lit("dr_verified:") + pl.col("verified_at").fill_null("unknown")).alias(
            "source_version"
        ),
        pl.lit(ingested_at).alias("ingested_at"),
        pl.col("outlet").fill_null("media").alias("venue"),
        pl.col("topic_subtopic").alias("topic"),
        pl.lit(False).alias("is_qa"),
        pl.lit(False).alias("is_chair"),
        pl.col("quote_he").alias("text_raw"),
        normalize_expr("quote_he").alias("text"),
        *NULL_BILL_EXPRS,
        *NULL_ORDER_EXPRS,
        *NULL_VOTE_EXPRS,
    )
    return matched.select(ALL_COLS), unmatched.select(["mk_name_he"]).with_columns(
        pl.lit("media_dr").alias("source")
    )


def from_liza(roster: pl.DataFrame, ingested_at: str) -> tuple[pl.DataFrame, pl.DataFrame]:
    df = pl.read_parquet(INTERIM / "liza_doc_records.parquet")
    rprint(f"  [cyan]liza_doc[/cyan]: {df.height:,} chunks")
    matched, unmatched = _attach_roster_by_name(df, roster, "speaker_name_he")
    matched = matched.rename({"chunk_date_iso": "date"})
    matched = matched.with_columns(
        pl.lit("speech", dtype=pl.Utf8).alias("record_type"),
        pl.lit("media", dtype=pl.Utf8).alias("source"),
        pl.col("chunk_id").alias("source_native_id"),
        pl.col("url"),
        _sha1_expr("speech_liza", "chunk_id").alias("record_id"),
        _year_from_iso(),
        (pl.lit("liza:") + pl.col("extractor_version").fill_null("unknown")).alias(
            "source_version"
        ),
        pl.lit(ingested_at).alias("ingested_at"),
        pl.lit("liza_doc", dtype=pl.Utf8).alias("venue"),
        pl.col("subtopic").alias("topic"),
        pl.lit(False).alias("is_qa"),
        pl.lit(False).alias("is_chair"),
        pl.col("quote_ru").alias("text_raw"),
        # quote_ru is Russian — normalize_expr is a no-op on Cyrillic except
        # whitespace collapse, which is the intended behaviour.
        normalize_expr("quote_ru").alias("text"),
        *NULL_BILL_EXPRS,
        *NULL_ORDER_EXPRS,
        *NULL_VOTE_EXPRS,
    )
    return matched.select(ALL_COLS), unmatched.select(["speaker_name_he"]).with_columns(
        pl.lit("media_liza").alias("source")
    )


def from_orders(_roster: pl.DataFrame, ingested_at: str) -> tuple[pl.DataFrame, pl.DataFrame]:
    """Read raw orders and stamp them with order/ministerial_order metadata.

    Orders are institutional documents — they don't tie to a single MK roster
    entry. We stamp every row with synthetic `person_id='government'` so the
    record survives (matching how government bills are handled in from_bills).

    Empty source is a normal state (Cloudflare blocked the fetch) — return
    empty frame with the right schema rather than crash.
    """
    orders_path = RAW / "orders.parquet"
    if not orders_path.exists():
        rprint("  [cyan]orders[/cyan]: missing data/raw/orders.parquet — skip")
        empty = pl.DataFrame(schema={c: pl.Utf8 for c in ALL_COLS})
        empty_un = pl.DataFrame(schema={"order_id": pl.Utf8, "source": pl.Utf8})
        return empty, empty_un

    df = pl.read_parquet(orders_path)
    rprint(f"  [cyan]orders[/cyan]: {df.height:,} raw orders")
    if df.height == 0:
        empty = pl.DataFrame(schema={c: pl.Utf8 for c in ALL_COLS})
        empty_un = pl.DataFrame(schema={"order_id": pl.Utf8, "source": pl.Utf8})
        return empty, empty_un

    # raw_text → order_description (Hebrew body text, normalized later via
    # normalize_expr). order_title is the canonical Hebrew title.
    df = df.with_columns(
        pl.lit("order", dtype=pl.Utf8).alias("record_type"),
        pl.lit("ministerial_order", dtype=pl.Utf8).alias("source"),
        pl.col("order_id").alias("source_native_id"),
        pl.col("order_url").alias("url"),
        _sha1_expr("order", "order_id").alias("record_id"),
        pl.col("date").fill_null("").alias("date"),
        pl.col("source_version"),
        pl.lit(ingested_at).alias("ingested_at"),
        # synthetic roster — orders are institutional
        pl.lit("government", dtype=pl.Utf8).alias("person_id"),
        pl.lit(None, dtype=pl.Utf8).alias("mk_name_he"),
        pl.lit(None, dtype=pl.Utf8).alias("mk_name_en"),
        pl.lit(None, dtype=pl.Utf8).alias("faction"),
        pl.lit(None, dtype=pl.Utf8).alias("party"),
        pl.lit(None, dtype=pl.Boolean).alias("is_coalition"),
        pl.lit(None, dtype=pl.Boolean).alias("mk_is_russian_oleh"),
        pl.lit(None, dtype=pl.Utf8).alias("mk_cob"),
        pl.lit(None, dtype=pl.Int64).alias("mk_yoi"),
        # nulls for other record_type families
        *NULL_SPEECH_EXPRS,
        *NULL_BILL_EXPRS,
        *NULL_VOTE_EXPRS,
        # order-specific (overrides NULL_ORDER_EXPRS implicit because we set them
        # directly here)
        normalize_expr("order_title").alias("order_title"),
        normalize_expr("raw_text").alias("order_description"),
        pl.lit(None, dtype=pl.Utf8).alias("affects_olim_how"),
        pl.lit(None, dtype=pl.Utf8).alias("direction_manual"),
        normalize_expr("ministry").alias("ministry"),
    )
    df = _coerce_date(df, "date")
    df = df.with_columns(_year_from_iso())

    return df.select(ALL_COLS), pl.DataFrame(schema={"order_id": pl.Utf8, "source": pl.Utf8})


# Bills-classified columns we depend on for vote-tone inheritance. Defensive:
# the file may not exist yet on a fresh checkout.
_BILLS_CLASSIFIED_PATH = INTERIM / "bills_classified.parquet"


def _vote_tone_expr() -> pl.Expr:
    """vote_value × bill_tone → tone for the vote-row.

    Rules from PLAN.md §B: all rules require the bill to be in
    bills_classified (i.e. `_bill_tone` not null). Votes on bills we have
    not classified leave tone=null — they ride along in records.parquet
    but the export stage filters them out.

      for      × against (anti-olim bill)  → against
      against  × against                   → pro
      for      × pro     (pro-olim bill)   → pro
      against  × pro                       → against
      abstain | absent  (bill classified)  → neutral
      _bill_tone null                      → null
    """
    bt = pl.col("_bill_tone")
    vv = pl.col("vote_value")
    return (
        pl.when(bt.is_null())
        .then(pl.lit(None, dtype=pl.Utf8))
        .when(vv.is_in(["abstain", "absent"]))
        .then(pl.lit("neutral"))
        .when((vv == "for") & (bt == "against"))
        .then(pl.lit("against"))
        .when((vv == "against") & (bt == "against"))
        .then(pl.lit("pro"))
        .when((vv == "for") & (bt == "pro"))
        .then(pl.lit("pro"))
        .when((vv == "against") & (bt == "pro"))
        .then(pl.lit("against"))
        .otherwise(pl.lit(None, dtype=pl.Utf8))
        .alias("tone")
    )


def from_votes(roster: pl.DataFrame, ingested_at: str) -> tuple[pl.DataFrame, pl.DataFrame]:
    """Per-MK ballots → records.parquet, tone inherited from bills_classified.

    Input is `votes_enriched.parquet` from the adhoc votes pipeline. The
    `person_id` column there is either the roster's ODATA person_id_native
    (matched ballot) or the raw oknesset ballot_mk_id (unmatched). We treat
    only matched rows as resolvable — others go into the unresolved log,
    matching how plenum/committee speakers are dropped on miss.
    """
    votes_path = INTERIM / "votes_enriched.parquet"
    if not votes_path.exists():
        rprint("  [cyan]votes[/cyan]: missing data/interim/votes_enriched.parquet — skip")
        empty = pl.DataFrame(schema={c: pl.Utf8 for c in ALL_COLS})
        empty_un = pl.DataFrame(schema={"vote_id": pl.Utf8, "source": pl.Utf8})
        return empty, empty_un

    df = pl.read_parquet(votes_path)
    rprint(f"  [cyan]votes[/cyan]: {df.height:,} ballots (votes_enriched)")

    # Map ballot's resolved person_id (string roster.person_id_native) → records
    # format 'odata_<id>'. Rows whose person_id is the raw ballot_mk_id (no
    # roster match) are dropped to unresolved.
    roster_ids = roster.select(
        pl.col("person_id_native"),
        pl.col("person_id").alias("_records_person_id"),
        pl.col("mk_name_he").alias("_roster_mk_name_he"),
        pl.col("faction").alias("_roster_faction"),
    )
    df = df.join(roster_ids, left_on="person_id", right_on="person_id_native", how="left")

    unmatched = df.filter(pl.col("_records_person_id").is_null()).select(
        pl.col("vote_id").cast(pl.Utf8),
        pl.lit("vote").alias("source"),
    )
    matched = df.filter(pl.col("_records_person_id").is_not_null())

    # Inherit tone from bills_classified via item_id == bill_id. linked_bill_id
    # is only set when the join succeeded — votes on non-bill items (motions,
    # amendments, no-confidence) leave it null.
    if _BILLS_CLASSIFIED_PATH.exists():
        bc = pl.read_parquet(_BILLS_CLASSIFIED_PATH).select(
            pl.col("bill_id"),
            pl.col("tone").alias("_bill_tone"),
        )
        rprint(f"    bills_classified rows: {bc.height} (used for tone inheritance)")
        matched = matched.join(bc, left_on="item_id", right_on="bill_id", how="left")
        matched = matched.with_columns(
            pl.when(pl.col("_bill_tone").is_not_null())
            .then(pl.col("item_id"))
            .otherwise(pl.lit(None, dtype=pl.Utf8))
            .alias("linked_bill_id"),
        )
    else:
        rprint("    [yellow]bills_classified.parquet missing[/yellow] — all vote tones will be null")
        matched = matched.with_columns(
            pl.lit(None, dtype=pl.Utf8).alias("_bill_tone"),
            pl.lit(None, dtype=pl.Utf8).alias("linked_bill_id"),
        )

    # vote_value: votes_enriched.vote_choice already maps Hebrew result_desc to
    # for/against/abstain/absent. Reuse directly.
    matched = matched.with_columns(
        pl.col("vote_choice").alias("vote_value"),
    )
    matched = matched.with_columns(_vote_tone_expr())

    # Date column: votes_enriched.vote_date is pl.Date; coerce to Utf8 ISO.
    matched = _coerce_date(matched, "vote_date")
    matched = matched.with_columns(_year_from_iso())

    matched = matched.with_columns(
        pl.lit("vote", dtype=pl.Utf8).alias("record_type"),
        pl.lit("vote", dtype=pl.Utf8).alias("source"),
        pl.col("vote_id").alias("source_native_id"),
        # No canonical per-vote URL on Knesset (oknesset only). Best we have:
        pl.concat_str(
            [pl.lit("https://oknesset.org/votes/view/"), pl.col("vote_id")]
        ).alias("url"),
        _sha1_expr("vote", "vote_id", "_records_person_id").alias("record_id"),
        pl.col("_records_person_id").alias("person_id"),
        pl.col("_roster_mk_name_he").alias("mk_name_he"),
        pl.lit(None, dtype=pl.Utf8).alias("mk_name_en"),
        pl.col("faction_at_vote").alias("faction"),
        pl.col("faction_at_vote").alias("party"),
        pl.lit(None, dtype=pl.Boolean).alias("is_coalition"),
        pl.lit(None, dtype=pl.Boolean).alias("mk_is_russian_oleh"),
        pl.lit(None, dtype=pl.Utf8).alias("mk_cob"),
        pl.lit(None, dtype=pl.Int64).alias("mk_yoi"),
        pl.col("classifier_version").alias("source_version"),
        pl.lit(ingested_at).alias("ingested_at"),
        *NULL_SPEECH_EXPRS,
        *NULL_BILL_EXPRS,
        *NULL_ORDER_EXPRS,
        # vote_id, vote_value, linked_bill_id already on the frame; cast types
        pl.col("vote_id").cast(pl.Utf8).alias("vote_id"),
    )

    return matched.select(ALL_COLS), unmatched


def main() -> None:
    force = "--force" in sys.argv
    if OUT_PATH.exists() and not force:
        rprint(f"[yellow]skip[/yellow] {OUT_PATH} exists. Use --force to rebuild.")
        return

    INTERIM.mkdir(parents=True, exist_ok=True)
    ingested_at = _now()
    rprint(f"[bold cyan]merging records[/bold cyan]  ingested_at={ingested_at}")

    roster = load_roster()
    rprint(f"  roster: {roster.height} MKs")

    pieces: list[pl.DataFrame] = []
    unresolved_pieces: list[pl.DataFrame] = []
    for transform in (
        from_plenum,
        from_committee,
        from_bills,
        from_dr,
        from_liza,
        from_orders,
        from_votes,
    ):
        kept, drop = transform(roster, ingested_at)
        rprint(
            f"  ↳ kept: [green]{kept.height:,}[/green]   unresolved: [yellow]{drop.height:,}[/yellow]"
        )
        pieces.append(kept)
        unresolved_pieces.append(drop)

    df = pl.concat(pieces, how="diagonal_relaxed").sort(
        ["date", "record_type"], descending=[False, False], nulls_last=True
    )
    df.write_parquet(OUT_PATH)
    rprint(f"\n[bold green]wrote[/bold green] {OUT_PATH}")
    rprint(f"  rows: {df.height:,}, cols: {len(df.columns)}")

    # Persist unresolved (so 12_enrich_roster can target the worst-offender names).
    if any(p.height for p in unresolved_pieces):
        with UNRESOLVED_PATH.open("w", encoding="utf-8") as f:
            for piece in unresolved_pieces:
                for row in piece.iter_rows(named=True):
                    f.write(json.dumps(row, ensure_ascii=False) + "\n")
        n_un = sum(p.height for p in unresolved_pieces)
        rprint(f"  unresolved log → {UNRESOLVED_PATH} ({n_un:,} rows)")

    # --- quick distribution sanity ---
    rprint("\n[bold]by record_type:[/bold]")
    for r in (
        df.group_by("record_type")
        .agg(pl.len().alias("n"))
        .sort("n", descending=True)
        .iter_rows(named=True)
    ):
        rprint(f"  {r['record_type']:8} {r['n']:>10,}")

    rprint("\n[bold]by source:[/bold]")
    for r in (
        df.group_by("source")
        .agg(pl.len().alias("n"))
        .sort("n", descending=True)
        .iter_rows(named=True)
    ):
        rprint(f"  {r['source']:18} {r['n']:>10,}")

    rprint(f"\n[bold]date range:[/bold] {df['date'].min()} → {df['date'].max()}")

    # Touch the normalize import so linters don't strip it; also serves as a
    # sanity probe that the scalar path is wired (used in tests + verify).
    _ = normalize("")


if __name__ == "__main__":
    main()
