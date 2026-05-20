"""Stance statistics library.

Reads the verified evidence files produced by the LLM stage:

* ``data/interim/bills_classified.parquet``    — bills with tone
  (pro/against); one row per bill, attributed to its main initiator.
* ``data/interim/votes_on_bills.parquet``      — MK votes on bills;
  ``mk_stance_vs_olim`` is already derived from ``(bill_tone, vote_choice)``.
* ``data/interim/quotes_combined.parquet``     — media quotes with `tone`.
* ``data/interim/classified_codex.parquet``    — anchors (plenum / committee
  speeches) and orders verified by the Codex engine.
* ``data/interim/classified_claude.parquet``   — anchors verified by Claude.
* ``data/interim/candidates.parquet``          — join source for anchors and
  orders (`mk_name_he`, faction, date, url, ministry).

Anchors are physically split between the two engines; aggregations
concatenate the two files via ``pl.concat([codex, claude])``. Orders live
only in the Codex file. Every source has an ``excluded_by_agent: bool``
column; rows where it is True are dropped by default.

This module projects every source into a single ``action_row`` schema and
provides flexible filters and group-bys. It performs no disk writes —
only reads, in-memory polars DataFrames, and aggregations.

Action-row schema:

    evidence_type        : 'bill_initiation' | 'bill_vote' | 'speech_quote'
                         | 'speech_anchor'   | 'ministerial_order'
    stance               : 'pro' | 'against' | 'neutral'
    mk_name_he           : str | None  (null for orders — institutional)
    mk_person_id         : str | None  (votes / anchors only)
    party_raw            : str | None  (as in the source, whitespace trimmed;
                                        for orders, the ministry name)
    party                : str | None  (canonical short label; see FACTION_CANON)
    date                 : str | None  (YYYY-MM-DD or empty for month-only)
    year                 : int | None
    source_id            : str         (unique key within the type)
    source_url           : str | None
    confidence           : str | None  ('high'/'med'/'low' for bills,
                                        binned numeric for quotes)
    verification_status  : str | None  (classifier_engine for anchors/orders)
    subtype              : str | None  (fsu_specificity for bills/anchors,
                                        rendering_type for quotes,
                                        vote stage for votes,
                                        direction_manual for orders)
    weight               : f64         (Weights.for_type × dedup multiplier)
    dedup_count          : u32         (how many source rows folded into this row)
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Iterable

import polars as pl

# ─────────────────────────────────────────────────────────────────────────────
# Default paths
# ─────────────────────────────────────────────────────────────────────────────

ROOT = Path(__file__).resolve().parents[2]
INTERIM = ROOT / "data" / "interim"

BILLS_FP = INTERIM / "bills_classified.parquet"
VOTES_FP = INTERIM / "votes_on_bills.parquet"
QUOTES_FP = INTERIM / "quotes_combined.parquet"
CLASSIFIED_CODEX_FP = INTERIM / "classified_codex.parquet"
CLASSIFIED_CLAUDE_FP = INTERIM / "classified_claude.parquet"
CANDIDATES_FP = INTERIM / "candidates.parquet"

# ─────────────────────────────────────────────────────────────────────────────
# Constants
# ─────────────────────────────────────────────────────────────────────────────

EVIDENCE_BILL = "bill_initiation"
EVIDENCE_VOTE = "bill_vote"
EVIDENCE_QUOTE = "speech_quote"           # media (manually-curated + DR seed)
EVIDENCE_ANCHOR = "speech_anchor"         # Knesset plenary/committee speeches
EVIDENCE_ORDER = "ministerial_order"
EVIDENCE_TYPES: tuple[str, ...] = (
    EVIDENCE_BILL,
    EVIDENCE_VOTE,
    EVIDENCE_QUOTE,
    EVIDENCE_ANCHOR,
    EVIDENCE_ORDER,
)

# Short aliases for CLI / API input
EVIDENCE_ALIASES: dict[str, str] = {
    "bill": EVIDENCE_BILL,
    "bills": EVIDENCE_BILL,
    "bill_initiation": EVIDENCE_BILL,
    "vote": EVIDENCE_VOTE,
    "votes": EVIDENCE_VOTE,
    "bill_vote": EVIDENCE_VOTE,
    "quote": EVIDENCE_QUOTE,
    "quotes": EVIDENCE_QUOTE,
    "speech_quote": EVIDENCE_QUOTE,
    "media": EVIDENCE_QUOTE,
    "media_quote": EVIDENCE_QUOTE,
    "anchor": EVIDENCE_ANCHOR,
    "anchors": EVIDENCE_ANCHOR,
    "speech": EVIDENCE_ANCHOR,
    "speech_anchor": EVIDENCE_ANCHOR,
    "knesset_speech": EVIDENCE_ANCHOR,
    "order": EVIDENCE_ORDER,
    "orders": EVIDENCE_ORDER,
    "ministerial_order": EVIDENCE_ORDER,
}

STANCE_PRO = "pro"
STANCE_AGAINST = "against"
STANCE_NEUTRAL = "neutral"

# Canonical faction labels. Key = short English label used in reports;
# value = every spelling seen in the source data.
FACTION_CANON: dict[str, list[str]] = {
    "Likud": ["הליכוד"],
    "Religious Zionism": [
        "הציונות הדתית",
        "הציונות הדתית בראשות בצלאל סמוטריץ'",
    ],
    "Noam": ["נעם", "נועם", "נעם - בראשות אבי מעוז"],
    "Shas": [
        "ש\"ס",
        "שס",
        'התאחדות הספרדים שומרי תורה תנועתו של מרן הרב עובדיה יוסף זצ"ל',
    ],
    "United Torah Judaism": ["יהדות התורה"],
    "Otzma Yehudit": [
        "עוצמה יהודית",
        "עוצמה יהודית בראשות איתמר בן גביר",
    ],
    "Yesh Atid": ["יש עתיד"],
    "Labor": ["העבודה"],
    "National Unity": [
        "המחנה הממלכתי",
        "כחול לבן - המחנה הממלכתי",
    ],
    "Yisrael Beiteinu": ["ישראל ביתנו"],
    "National Right": ["הימין הממלכתי"],
}

_FACTION_REVERSE: dict[str, str] = {}
for _canon, _variants in FACTION_CANON.items():
    for _v in _variants:
        _FACTION_REVERSE[" ".join(_v.split())] = _canon


def canon_faction(raw: str | None) -> str | None:
    """Map a raw faction string to a canonical label.

    Unknown labels are returned trimmed but otherwise unchanged.
    """
    if raw is None:
        return None
    trimmed = " ".join(raw.split())
    if not trimmed:
        return None
    return _FACTION_REVERSE.get(trimmed, trimmed)


# ─────────────────────────────────────────────────────────────────────────────
# Weights and query options
# ─────────────────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Weights:
    """Per-evidence weights, applied multiplicatively to each action row.

    Defaults reflect the project's "actions over words" rule: initiating
    legislation or issuing a ministerial order weighs more than casting a
    vote, which weighs more than a speech.
    """

    bill_initiation: float = 3.0
    ministerial_order: float = 3.0
    bill_vote: float = 2.0
    speech_quote: float = 1.0
    speech_anchor: float = 1.0

    def for_type(self, evidence_type: str) -> float:
        return {
            EVIDENCE_BILL: self.bill_initiation,
            EVIDENCE_VOTE: self.bill_vote,
            EVIDENCE_QUOTE: self.speech_quote,
            EVIDENCE_ANCHOR: self.speech_anchor,
            EVIDENCE_ORDER: self.ministerial_order,
        }[evidence_type]


# Quote dedup modes — one interview is often split into N rows.
QUOTE_DEDUP_NONE = "none"                              # each row = one action
QUOTE_DEDUP_COLLAPSE = "by_mk_url_tone"                # collapse to unique (mk, url, tone)
QUOTE_DEDUP_FRACTIONAL = "fractional_by_mk_url_tone"   # each row × 1/N within the group

# Vote dedup modes — one bill often goes through several voting rounds.
VOTE_DEDUP_NONE = "none"                          # each round = one action
VOTE_DEDUP_PER_MK_BILL = "per_mk_bill_strongest"  # one row per (MK, bill_id),
                                                  # keeping the strongest stance


@dataclass
class StanceQuery:
    """Query specification consumed by :func:`load_actions`."""

    # Evidence types to include
    types: tuple[str, ...] = EVIDENCE_TYPES

    # Weights
    weights: Weights = field(default_factory=Weights)

    # Whether to count neutral stances (default: only pro / against)
    include_neutral: bool = False

    # Dedup modes
    quote_dedup: str = QUOTE_DEDUP_COLLAPSE
    vote_dedup: str = VOTE_DEDUP_NONE

    # Filters
    parties: tuple[str, ...] | None = None      # canonical party labels
    mk_names: tuple[str, ...] | None = None     # by mk_name_he
    ministries: tuple[str, ...] | None = None   # by ministry (for orders)
    date_from: str | None = None                # 'YYYY-MM-DD' inclusive
    date_to: str | None = None                  # 'YYYY-MM-DD' inclusive
    min_bill_confidence: str | None = None      # 'high' / 'med' / 'low' / None
    exclude_quote_statuses: tuple[str, ...] = ("hallucination_confirmed",)
    exclude_quote_renderings: tuple[str, ...] = ("bill_cosponsor", "action")
    exclude_quarantined: bool = True
    exclude_agent_excluded: bool = True         # excluded_by_agent==True → drop

    # Paths (overridable for tests or alternative datasets)
    bills_path: Path = BILLS_FP
    votes_path: Path = VOTES_FP
    quotes_path: Path = QUOTES_FP
    classified_codex_path: Path = CLASSIFIED_CODEX_FP
    classified_claude_path: Path = CLASSIFIED_CLAUDE_FP
    candidates_path: Path = CANDIDATES_FP

    def with_(self, **kw) -> "StanceQuery":
        """Immutable-style override."""
        return replace(self, **kw)


# ─────────────────────────────────────────────────────────────────────────────
# Loaders
# ─────────────────────────────────────────────────────────────────────────────


_ACTION_COLUMNS: tuple[str, ...] = (
    "evidence_type",
    "stance",
    "mk_name_he",
    "mk_person_id",
    "party_raw",
    "party",
    "date",
    "year",
    "source_id",
    "source_url",
    "confidence",
    "verification_status",
    "subtype",
    "weight",
    "dedup_count",
)


def _empty_actions() -> pl.DataFrame:
    return pl.DataFrame(
        schema={
            "evidence_type": pl.Utf8,
            "stance": pl.Utf8,
            "mk_name_he": pl.Utf8,
            "mk_person_id": pl.Utf8,
            "party_raw": pl.Utf8,
            "party": pl.Utf8,
            "date": pl.Utf8,
            "year": pl.Int64,
            "source_id": pl.Utf8,
            "source_url": pl.Utf8,
            "confidence": pl.Utf8,
            "verification_status": pl.Utf8,
            "subtype": pl.Utf8,
            "weight": pl.Float64,
            "dedup_count": pl.UInt32,
        }
    )


def _bin_confidence(c: float | None) -> str | None:
    """Bin a numeric confidence (used for quotes) into 'high' / 'med' / 'low'."""
    if c is None:
        return None
    if c >= 0.9:
        return "high"
    if c >= 0.7:
        return "med"
    return "low"


def load_bill_actions(opts: StanceQuery) -> pl.DataFrame:
    """Project `bills_classified.parquet` to action rows (one per bill's main initiator)."""
    if not opts.bills_path.exists():
        raise FileNotFoundError(f"bills source missing: {opts.bills_path}")
    df = pl.read_parquet(opts.bills_path)

    if opts.exclude_agent_excluded and "excluded_by_agent" in df.columns:
        df = df.filter(~pl.col("excluded_by_agent").fill_null(False))

    if opts.min_bill_confidence:
        order = {"high": 3, "med": 2, "low": 1}
        cutoff = order[opts.min_bill_confidence]
        df = df.filter(
            pl.col("classification_confidence").replace_strict(order, default=0) >= cutoff
        )

    # Bills are already labelled — tone is 'pro' | 'against', no neutral.
    df = df.filter(pl.col("tone").is_in(["pro", "against"]))

    actions = df.select(
        pl.lit(EVIDENCE_BILL).alias("evidence_type"),
        pl.col("tone").alias("stance"),
        pl.col("main_initiator_name_he").alias("mk_name_he"),
        pl.col("main_initiator_person_id").alias("mk_person_id"),
        pl.col("main_initiator_faction").alias("party_raw"),
        pl.col("last_updated_date").cast(pl.Utf8).alias("date"),
        pl.col("last_updated_date").dt.year().alias("year"),
        (pl.lit("bill:") + pl.col("bill_id")).alias("source_id"),
        pl.col("knesset_url").alias("source_url"),
        pl.col("classification_confidence").alias("confidence"),
        pl.col("verification_status"),
        pl.col("fsu_specificity").alias("subtype"),
    )
    actions = _attach_party_and_weight(actions, opts.weights.bill_initiation)
    return actions.select(list(_ACTION_COLUMNS))


def load_vote_actions(opts: StanceQuery) -> pl.DataFrame:
    """Project `votes_on_bills.parquet` to action rows (one per MK vote)."""
    if not opts.votes_path.exists():
        raise FileNotFoundError(f"votes source missing: {opts.votes_path}")
    df = pl.read_parquet(opts.votes_path)

    if opts.exclude_agent_excluded and "excluded_by_agent" in df.columns:
        df = df.filter(~pl.col("excluded_by_agent").fill_null(False))

    # Normalise stance to 'pro' | 'against' | 'neutral'.
    df = df.with_columns(
        pl.when(pl.col("mk_stance_vs_olim").is_in(["pro", "against"]))
        .then(pl.col("mk_stance_vs_olim"))
        .otherwise(pl.lit(STANCE_NEUTRAL))
        .alias("_stance")
    )

    # Voting stage becomes the subtype (vote_subject if present, else vote_title).
    df = df.with_columns(
        pl.coalesce([pl.col("vote_subject"), pl.col("vote_title")]).alias("_stage")
    )

    actions = df.select(
        pl.lit(EVIDENCE_VOTE).alias("evidence_type"),
        pl.col("_stance").alias("stance"),
        pl.col("mk_name_he"),
        pl.col("person_id").alias("mk_person_id"),
        pl.col("faction_at_vote").alias("party_raw"),
        pl.col("vote_date").cast(pl.Utf8).alias("date"),
        pl.col("vote_date").dt.year().alias("year"),
        (pl.lit("vote:") + pl.col("vote_id") + pl.lit(":") + pl.col("person_id"))
            .alias("source_id"),
        (pl.lit("https://main.knesset.gov.il/Activity/plenum/Pages/Vote.aspx?VotID=")
            + pl.col("vote_id")).alias("source_url"),
        pl.lit(None, dtype=pl.Utf8).alias("confidence"),
        pl.col("verification_status"),
        pl.col("_stage").alias("subtype"),
    )
    actions = _attach_party_and_weight(actions, opts.weights.bill_vote)

    if opts.vote_dedup == VOTE_DEDUP_PER_MK_BILL:
        # bill_id is easier to read off the source frame than to parse out of vote_id.
        bill_lookup = df.select(
            pl.col("vote_id"),
            pl.col("bill_id"),
            pl.col("person_id"),
        )
        # Rebuild source_id keyed on (person_id, bill_id) and collapse.
        merged = actions.join(
            bill_lookup,
            left_on=pl.col("source_id").str.extract(r"vote:(\d+):"),
            right_on=pl.col("vote_id"),
            how="left",
        )
        merged = merged.with_columns(
            (pl.lit("bill:") + pl.col("bill_id") + pl.lit(":") + pl.col("mk_person_id"))
                .alias("source_id")
        )
        actions = _collapse_strongest(
            merged.drop(["vote_id", "bill_id", "person_id"]),
            group_keys=("source_id",),
        )

    return actions.select(list(_ACTION_COLUMNS))


def load_quote_actions(opts: StanceQuery) -> pl.DataFrame:
    """Project `quotes_combined.parquet` to action rows (one per media quote)."""
    if not opts.quotes_path.exists():
        raise FileNotFoundError(f"quotes source missing: {opts.quotes_path}")
    df = pl.read_parquet(opts.quotes_path)

    if opts.exclude_agent_excluded and "excluded_by_agent" in df.columns:
        df = df.filter(~pl.col("excluded_by_agent").fill_null(False))

    if opts.exclude_quarantined and "quarantine" in df.columns:
        df = df.filter(~pl.col("quarantine").fill_null(False))

    if opts.exclude_quote_statuses:
        df = df.filter(~pl.col("verification_status").is_in(list(opts.exclude_quote_statuses)))

    if opts.exclude_quote_renderings:
        df = df.filter(~pl.col("rendering_type").is_in(list(opts.exclude_quote_renderings)))

    # Tone can be pro / against / neutral. Neutral filtering happens in _apply_filters.
    df = df.filter(pl.col("tone").is_in(["pro", "against", "neutral"]))

    actions = df.select(
        pl.lit(EVIDENCE_QUOTE).alias("evidence_type"),
        pl.col("tone").alias("stance"),
        pl.col("mk_name_he"),
        pl.lit(None, dtype=pl.Utf8).alias("mk_person_id"),
        pl.col("faction_he").alias("party_raw"),
        pl.col("date"),
        pl.col("date").str.slice(0, 4).cast(pl.Int64, strict=False).alias("year"),
        (pl.lit("quote:") + pl.col("_dedup_key")).alias("source_id"),
        pl.col("source_url"),
        pl.col("confidence").map_elements(_bin_confidence, return_dtype=pl.Utf8)
            .alias("confidence"),
        pl.col("verification_status"),
        pl.col("rendering_type").alias("subtype"),
    )
    actions = _attach_party_and_weight(actions, opts.weights.speech_quote)

    if opts.quote_dedup == QUOTE_DEDUP_COLLAPSE:
        actions = _collapse_by_url_tone(actions, fractional=False)
    elif opts.quote_dedup == QUOTE_DEDUP_FRACTIONAL:
        actions = _collapse_by_url_tone(actions, fractional=True)
    # QUOTE_DEDUP_NONE — passthrough.

    return actions.select(list(_ACTION_COLUMNS))


def _load_classified_for(record_type: str, opts: StanceQuery) -> pl.DataFrame:
    """Read classified_{codex,claude}.parquet, filter by record_type + agent-exclude.

    Concatenates whichever files exist (anchors live in BOTH, orders only in codex).
    Returns the raw classified rows (still need join with candidates).
    """
    parts: list[pl.DataFrame] = []
    for fp in (opts.classified_codex_path, opts.classified_claude_path):
        if not fp.exists():
            continue
        df = pl.read_parquet(fp).filter(pl.col("record_type") == record_type)
        if opts.exclude_agent_excluded and "excluded_by_agent" in df.columns:
            df = df.filter(~pl.col("excluded_by_agent").fill_null(False))
        if df.height:
            parts.append(df)
    if not parts:
        return pl.DataFrame(schema={
            "record_id": pl.Utf8,
            "record_type": pl.Utf8,
            "tone": pl.Utf8,
            "fsu_specificity": pl.Utf8,
            "direction_manual": pl.Utf8,
            "classifier_engine": pl.Utf8,
        })
    return pl.concat(parts, how="vertical_relaxed")


def _candidates_join(classified: pl.DataFrame, opts: StanceQuery,
                     select_cols: list[str]) -> pl.DataFrame:
    """Left-join classified rows with candidates.parquet to pull metadata."""
    if not opts.candidates_path.exists():
        raise FileNotFoundError(f"candidates source missing: {opts.candidates_path}")
    cand = pl.read_parquet(opts.candidates_path).select(["record_id", *select_cols])
    return classified.join(cand, on="record_id", how="left")


def load_anchor_actions(opts: StanceQuery) -> pl.DataFrame:
    """Project anchor rows from both engines into action rows.

    Anchors are Knesset speeches (plenum + committee) that survived the
    keyword pre-filter and were verified by one of the two LLM engines
    (split by hash). For aggregations they are concatenated via
    ``pl.concat([codex, claude])``.
    """
    classified = _load_classified_for("anchor", opts)
    if classified.is_empty():
        return _empty_actions()

    df = _candidates_join(
        classified, opts,
        ["mk_name_he", "person_id", "faction", "date", "url"],
    )
    df = df.filter(pl.col("tone").is_in(["pro", "against", "neutral"]))

    actions = df.select(
        pl.lit(EVIDENCE_ANCHOR).alias("evidence_type"),
        pl.col("tone").alias("stance"),
        pl.col("mk_name_he"),
        pl.col("person_id").alias("mk_person_id"),
        pl.col("faction").alias("party_raw"),
        pl.col("date"),
        pl.col("date").str.slice(0, 4).cast(pl.Int64, strict=False).alias("year"),
        (pl.lit("anchor:") + pl.col("record_id")).alias("source_id"),
        pl.col("url").alias("source_url"),
        pl.lit(None, dtype=pl.Utf8).alias("confidence"),
        pl.col("classifier_engine").alias("verification_status"),
        pl.col("fsu_specificity").alias("subtype"),
    )
    actions = _attach_party_and_weight(actions, opts.weights.speech_anchor)
    return actions.select(list(_ACTION_COLUMNS))


def load_order_actions(opts: StanceQuery) -> pl.DataFrame:
    """Project ministerial-order rows into action rows.

    Orders are institutional publications with no MK attribution
    (``mk_name_he`` is null). The ministry name rides in ``party_raw``;
    ``canon_faction`` passes it through unchanged.
    """
    classified = _load_classified_for("order", opts)
    if classified.is_empty():
        return _empty_actions()

    df = _candidates_join(
        classified, opts,
        ["date", "url", "ministry"],
    )
    df = df.filter(pl.col("tone").is_in(["pro", "against", "neutral"]))

    if opts.ministries:
        df = df.filter(pl.col("ministry").is_in(list(opts.ministries)))

    actions = df.select(
        pl.lit(EVIDENCE_ORDER).alias("evidence_type"),
        pl.col("tone").alias("stance"),
        pl.lit(None, dtype=pl.Utf8).alias("mk_name_he"),
        pl.lit(None, dtype=pl.Utf8).alias("mk_person_id"),
        pl.col("ministry").alias("party_raw"),
        pl.col("date"),
        pl.col("date").str.slice(0, 4).cast(pl.Int64, strict=False).alias("year"),
        (pl.lit("order:") + pl.col("record_id")).alias("source_id"),
        pl.col("url").alias("source_url"),
        pl.lit(None, dtype=pl.Utf8).alias("confidence"),
        pl.col("classifier_engine").alias("verification_status"),
        pl.col("direction_manual").alias("subtype"),
    )
    actions = _attach_party_and_weight(actions, opts.weights.ministerial_order)
    return actions.select(list(_ACTION_COLUMNS))


def _attach_party_and_weight(actions: pl.DataFrame, weight: float) -> pl.DataFrame:
    """Append canonical party, weight, and dedup_count and reorder columns."""
    return actions.with_columns(
        pl.col("party_raw")
            .map_elements(canon_faction, return_dtype=pl.Utf8)
            .alias("party"),
        pl.lit(weight, dtype=pl.Float64).alias("weight"),
        pl.lit(1, dtype=pl.UInt32).alias("dedup_count"),
    ).select(list(_ACTION_COLUMNS))


def _collapse_by_url_tone(actions: pl.DataFrame, *, fractional: bool) -> pl.DataFrame:
    """Collapse quote action rows to unique (mk_name_he, source_url, stance).

    * fractional=False: one row per group with weight unchanged from the
      representative row, and dedup_count = N.
    * fractional=True: every row is kept but its weight is divided by N.
      Per-group sums match the collapsed view (one interview = one action)
      while each individual quote remains visible.
    """
    if actions.is_empty():
        return actions

    group_keys = ["mk_name_he", "source_url", "stance"]
    grp = actions.group_by(group_keys).agg(pl.len().alias("_n"))

    if fractional:
        joined = actions.join(grp, on=group_keys, how="left")
        return joined.with_columns(
            (pl.col("weight") / pl.col("_n")).alias("weight"),
            pl.col("_n").cast(pl.UInt32).alias("dedup_count"),
        ).drop("_n")

    # No fractioning: keep the earliest-dated row as the group representative.
    first = actions.sort(["mk_name_he", "source_url", "stance", "date"]).group_by(
        group_keys, maintain_order=True
    ).head(1)
    return first.join(grp, on=group_keys, how="left").with_columns(
        pl.col("_n").cast(pl.UInt32).alias("dedup_count"),
    ).drop("_n")


def _collapse_strongest(actions: pl.DataFrame, *, group_keys: Iterable[str]) -> pl.DataFrame:
    """For vote dedup: one row per group_keys, keeping the strongest stance.

    Strength order: against > pro > neutral. ``dedup_count`` records the
    number of source rows collapsed.
    """
    if actions.is_empty():
        return actions
    keys = list(group_keys)
    order = {"against": 3, "pro": 2, "neutral": 1}
    ranked = actions.with_columns(
        pl.col("stance").replace_strict(order, default=0).alias("_rank")
    )
    cnt = ranked.group_by(keys).agg(pl.len().alias("_n"))
    pick = ranked.sort(keys + ["_rank"], descending=[False] * len(keys) + [True]).group_by(
        keys, maintain_order=True
    ).head(1)
    return pick.join(cnt, on=keys, how="left").with_columns(
        pl.col("_n").cast(pl.UInt32).alias("dedup_count"),
    ).drop(["_rank", "_n"])


# ─────────────────────────────────────────────────────────────────────────────
# Post-filters
# ─────────────────────────────────────────────────────────────────────────────


def _apply_filters(actions: pl.DataFrame, opts: StanceQuery) -> pl.DataFrame:
    out = actions
    if not opts.include_neutral:
        out = out.filter(pl.col("stance").is_in(["pro", "against"]))
    if opts.parties:
        out = out.filter(pl.col("party").is_in(list(opts.parties)))
    if opts.mk_names:
        out = out.filter(pl.col("mk_name_he").is_in(list(opts.mk_names)))
    if opts.date_from:
        out = out.filter(pl.col("date") >= opts.date_from)
    if opts.date_to:
        out = out.filter(pl.col("date") <= opts.date_to)
    return out


def _add_month(actions: pl.DataFrame) -> pl.DataFrame:
    """Add a ``month`` column (``YYYY-MM`` substring) for monthly aggregations."""
    return actions.with_columns(
        pl.col("date").str.slice(0, 7).alias("month")
    )


# ─────────────────────────────────────────────────────────────────────────────
# Public API: unified loader
# ─────────────────────────────────────────────────────────────────────────────


def resolve_types(types: Iterable[str]) -> tuple[str, ...]:
    """Map a list of CLI / API type strings (with aliases) to canonical EVIDENCE_* values."""
    out: list[str] = []
    for t in types:
        canon = EVIDENCE_ALIASES.get(t.lower())
        if canon is None:
            raise ValueError(
                f"Unknown evidence type: {t!r}. Allowed: {sorted(EVIDENCE_ALIASES)}"
            )
        if canon not in out:
            out.append(canon)
    return tuple(out)


def load_actions(opts: StanceQuery | None = None) -> pl.DataFrame:
    """Load the configured sources and produce a single action-row frame.

    Returns a frame with the columns listed in :data:`_ACTION_COLUMNS`,
    after every filter and dedup mode from ``opts`` has been applied.
    Aggregation functions in this module take its output as input.
    """
    opts = opts or StanceQuery()
    types = resolve_types(opts.types)

    frames: list[pl.DataFrame] = []
    if EVIDENCE_BILL in types:
        frames.append(load_bill_actions(opts))
    if EVIDENCE_VOTE in types:
        frames.append(load_vote_actions(opts))
    if EVIDENCE_QUOTE in types:
        frames.append(load_quote_actions(opts))
    if EVIDENCE_ANCHOR in types:
        frames.append(load_anchor_actions(opts))
    if EVIDENCE_ORDER in types:
        frames.append(load_order_actions(opts))

    if not frames:
        return _empty_actions()
    out = pl.concat(frames, how="vertical_relaxed")
    return _apply_filters(out, opts)


# ─────────────────────────────────────────────────────────────────────────────
# Aggregations
# ─────────────────────────────────────────────────────────────────────────────


def group_counts(
    actions: pl.DataFrame,
    by: Iterable[str] = ("party",),
    *,
    include_neutral: bool = False,
) -> pl.DataFrame:
    """Group by `by` and pivot stance counts to wide form.

    Columns of the returned DataFrame:
        <by...>, n_against, n_pro, [n_neutral], w_against, w_pro, [w_neutral],
        n_total, w_total, w_net (= w_pro − w_against), score_per_action.

    `score_per_action` is the normalised net score (`w_net / w_total`) in
    [-1, 1] — -1 if all weight is `against`, +1 if all weight is `pro`.
    """
    by_cols = list(by)
    if actions.is_empty():
        empty_schema = {c: pl.Utf8 for c in by_cols}
        for s in ["against", "pro"] + (["neutral"] if include_neutral else []):
            empty_schema[f"n_{s}"] = pl.UInt32
            empty_schema[f"w_{s}"] = pl.Float64
        empty_schema["n_total"] = pl.UInt32
        empty_schema["w_total"] = pl.Float64
        empty_schema["w_net"] = pl.Float64
        empty_schema["score_per_action"] = pl.Float64
        return pl.DataFrame(schema=empty_schema)

    stances = ["against", "pro"]
    if include_neutral:
        stances.append("neutral")

    aggs: list[pl.Expr] = []
    for s in stances:
        aggs.append(pl.col("stance").eq(s).sum().cast(pl.UInt32).alias(f"n_{s}"))
        aggs.append(
            pl.when(pl.col("stance") == s)
            .then(pl.col("weight"))
            .otherwise(0.0)
            .sum()
            .alias(f"w_{s}")
        )

    out = actions.group_by(by_cols).agg(aggs)
    out = out.with_columns(
        pl.sum_horizontal([f"n_{s}" for s in stances]).alias("n_total"),
        pl.sum_horizontal([f"w_{s}" for s in stances]).alias("w_total"),
        (pl.col("w_pro") - pl.col("w_against")).alias("w_net"),
    )
    out = out.with_columns(
        pl.when(pl.col("w_total") > 0)
        .then(pl.col("w_net") / pl.col("w_total"))
        .otherwise(0.0)
        .alias("score_per_action")
    )

    return out.sort(["w_net", "n_against"], descending=[False, True])


def by_party(actions: pl.DataFrame, **kw) -> pl.DataFrame:
    return group_counts(actions, by=("party",), **kw)


def by_mk(actions: pl.DataFrame, **kw) -> pl.DataFrame:
    return group_counts(actions, by=("mk_name_he", "party"), **kw)


def by_party_and_type(actions: pl.DataFrame, **kw) -> pl.DataFrame:
    return group_counts(actions, by=("party", "evidence_type"), **kw)


def by_mk_and_type(actions: pl.DataFrame, **kw) -> pl.DataFrame:
    return group_counts(actions, by=("mk_name_he", "party", "evidence_type"), **kw)


def by_year(actions: pl.DataFrame, **kw) -> pl.DataFrame:
    return group_counts(actions, by=("year",), **kw)


def by_month(actions: pl.DataFrame, **kw) -> pl.DataFrame:
    """Monthly aggregation, grouped by the ``YYYY-MM`` prefix of `date`."""
    return group_counts(_add_month(actions), by=("month",), **kw)


def by_type(actions: pl.DataFrame, **kw) -> pl.DataFrame:
    """Split by evidence type (bill / vote / quote / anchor / order)."""
    return group_counts(actions, by=("evidence_type",), **kw)


def by_topic(actions: pl.DataFrame, **kw) -> pl.DataFrame:
    """Group by ``subtype``: fsu_specificity for bills/anchors,
    rendering_type for quotes, vote stage for votes, direction_manual for orders."""
    return group_counts(actions, by=("evidence_type", "subtype"), **kw)


def by_ministry(actions: pl.DataFrame, **kw) -> pl.DataFrame:
    """For orders: ``party_raw`` holds the ministry. Filters to order rows."""
    only_orders = actions.filter(pl.col("evidence_type") == EVIDENCE_ORDER)
    return group_counts(only_orders, by=("party_raw",), **kw).rename(
        {"party_raw": "ministry"}
    )


# ─────────────────────────────────────────────────────────────────────────────
# Source metadata — used in report headers and audit notes
# ─────────────────────────────────────────────────────────────────────────────


def source_summary(opts: StanceQuery | None = None) -> dict[str, dict]:
    """Return raw and post-filter row counts per evidence type.

    For anchors and orders, ``path`` is the combined list of input files
    and ``raw_rows`` sums the relevant record type across both
    ``classified_*`` files.
    """
    opts = opts or StanceQuery()
    out: dict[str, dict] = {}

    if opts.bills_path.exists():
        raw = pl.read_parquet(opts.bills_path)
        out[EVIDENCE_BILL] = {
            "path": str(opts.bills_path.relative_to(ROOT)),
            "raw_rows": raw.height,
            "after_module": load_bill_actions(opts).pipe(
                lambda d: _apply_filters(d, opts)
            ).height,
        }
    if opts.votes_path.exists():
        raw = pl.read_parquet(opts.votes_path)
        out[EVIDENCE_VOTE] = {
            "path": str(opts.votes_path.relative_to(ROOT)),
            "raw_rows": raw.height,
            "after_module": load_vote_actions(opts).pipe(
                lambda d: _apply_filters(d, opts)
            ).height,
        }
    if opts.quotes_path.exists():
        raw = pl.read_parquet(opts.quotes_path)
        out[EVIDENCE_QUOTE] = {
            "path": str(opts.quotes_path.relative_to(ROOT)),
            "raw_rows": raw.height,
            "after_module": load_quote_actions(opts).pipe(
                lambda d: _apply_filters(d, opts)
            ).height,
        }

    cls_paths = [p for p in (opts.classified_codex_path, opts.classified_claude_path)
                 if p.exists()]
    if cls_paths:
        anchor_raw = 0
        order_raw = 0
        for fp in cls_paths:
            df = pl.read_parquet(fp)
            anchor_raw += df.filter(pl.col("record_type") == "anchor").height
            order_raw += df.filter(pl.col("record_type") == "order").height
        path_label = " + ".join(str(p.relative_to(ROOT)) for p in cls_paths)
        out[EVIDENCE_ANCHOR] = {
            "path": path_label,
            "raw_rows": anchor_raw,
            "after_module": load_anchor_actions(opts).pipe(
                lambda d: _apply_filters(d, opts)
            ).height,
        }
        out[EVIDENCE_ORDER] = {
            "path": path_label,
            "raw_rows": order_raw,
            "after_module": load_order_actions(opts).pipe(
                lambda d: _apply_filters(d, opts)
            ).height,
        }

    return out
