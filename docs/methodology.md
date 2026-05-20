# Methodology

## Goal

Build a Knesset-25 dataset of statements and actions by Members of Knesset
relevant to repatriates from the former Soviet Union (Russian-speaking *olim*).
Records are categorised by stance: whether they expand or restrict eligibility,
rights, and integration support for olim.

The primary deliverable is a tabular dataset of individual records, not a
narrative summary. Precision is preferred over recall — an ambiguous or
weakly-relevant record is dropped rather than kept as noise.

## Records and weighting

Four record types are collected. Actions weigh more than words because they
have legal consequences.

| `record_type` | Default weight | Source |
| --- | --- | --- |
| `bill`   | 3 | Knesset ODATA |
| `vote`   | 2 | Knesset ODATA |
| `order`  | 2 | gov.il public API |
| `speech` | 1 | Plenum and committee transcripts |

Weights are applied in aggregations (per-MK, per-faction, per-year). They are
overrideable via `scripts/helpers/_stance.py::Weights`.

## Stance taxonomy

Each record receives one of three tone labels with respect to Russian-speaking
olim:

- `against` — restricts eligibility (e.g. narrowing the Law of Return,
  halachic conversion gating, passport restrictions for new olim) or
  significantly reduces integration support.
- `pro` — defends or expands eligibility, or provides integration support
  (language, employment, municipal services, elderly care).
- `neutral` / `mixed` — procedural, off-topic, or balanced.

A confidence score and a short rationale accompany each label. Records with
low confidence flow into the verification stage rather than the final
dataset.

A record can be restrictive on eligibility but supportive on integration (and
vice versa). These dimensions are tracked separately in
`affects_olim_how` and `fsu_specificity` rather than collapsed into a single
axis.

## Pipeline overview

```
raw upstream sources
        │
        ▼
┌─────────────────┐
│ fetch (02–07)   │  ODATA, oknesset, gov.il orders API
└─────────────────┘
        │  data/raw/*.parquet  + raw HTTP cache
        ▼
┌─────────────────┐
│ normalize (10–11)│ Hebrew NFC + niqqud strip + final forms;
│                  │ merge five raw tables into records.parquet
└──────────────────┘
        │  data/interim/records.parquet
        ▼
┌─────────────────┐
│ classify (20)   │  Hebrew keyword pre-filter
└─────────────────┘
        │  data/interim/candidates.parquet
        ▼
┌─────────────────┐
│ verify (41–42)  │  Build SQLite queue;
│                 │  LLM agents perform direct edits
└─────────────────┘
        │  data/interim/agent_fixes_log_*.parquet
        ▼
┌─────────────────┐
│ export (30–31)  │  Final flat CSV + JSONL + data card
└─────────────────┘
        ▼
   data/final/
```

## Hebrew normalisation

A single normalisation function, defined in
`scripts/helpers/_hebrew_normalize.py` and re-exported from
`scripts/normalize/10_normalize_hebrew.py`, is the only place text is
transformed. The pipeline:

1. Unicode NFC normalisation.
2. Strip niqqud (vowel points `U+05B1`–`U+05BC`, `U+05BD`–`U+05BF`,
   `U+05C1`–`U+05C2`, `U+05C4`–`U+05C7`).
3. Map final forms (`ך/ם/ן/ף/ץ`) to their medial counterparts.
4. Normalise gershayim and geresh punctuation.
5. Collapse whitespace.

The scalar version is used in per-row contexts; a Polars vector version
(`normalize_expr`) is used for the ≈1.6M-row committee corpus.

## Keyword pre-filter

`configs/keywords.yaml` defines two tiers of Hebrew lexical patterns:

- **strong** — terms with high topic specificity (`חוק השבות`,
  `סעיף הנכד`, `דור רביעי`, `סל קליטה`, `נתיב`, …).
- **broad** — looser markers that need a strong term nearby to fire.

Pre-filter logic (`scripts/helpers/_keyword_filter.py`):

1. Each utterance is scored against strong + broad regex patterns.
2. A direct match becomes an *anchor*.
3. Each anchor pulls in ±3 same-speaker utterances from the same session as
   *context*. The atomic unit is the speaker thread inside a session, not a
   single sentence.
4. Pre-classified media records (Deep Research seeds) pass through unchanged
   regardless of regex match — they have already been through human or LLM
   review upstream.

Output is `data/interim/candidates.parquet`, roughly 1% of the input corpus,
with one of three decisions per row: `pass` (anchor), `context` (neighbour
brought in by an anchor), or `media` (pre-classified pass-through).

## LLM verification

Candidates from the keyword pre-filter are placed in a SQLite work queue and
processed by an LLM agent that directly mutates canonical Parquet files
through a narrow set of helper commands. Every mutation is logged with the
full pre-state of the row.

Two engines (Claude and Codex) run concurrently against disjoint sets of
records, each with its own SQLite queue, audit log, and canonical writer
files. There are no cross-engine locks because the engines do not share
files.

Design and operational details: [`docs/verification.md`](verification.md).

## Aggregation

`scripts/helpers/_stance.py` provides:

- `load_bill_actions` / `load_vote_actions` / `load_quote_actions` — read
  one source into a uniform `action_row` schema (`person_id, faction, date,
  record_type, tone, weight, …`).
- `by_party`, `by_mk`, `by_year` — weighted aggregations with optional
  filters (`tone='against'`, `min_confidence`, date ranges).

The same module powers the `summary.md` and `counts_by_*.csv` outputs of the
export stage.

## Limitations

- **Recall is keyword-bounded.** The pipeline only LLM-verifies records that
  pass the Hebrew keyword pre-filter or arrive via the Deep Research seed.
  Statements that use no canonical olim terminology will be missed.
- **Bill ↔ vote coverage is partial.** Per-MK voting data is available
  through `KNS_VoteIndividual`, but the bill ↔ vote linkage in ODATA does
  not resolve cleanly for every bill of interest.
- **Translation drift.** Russian-language paraphrases from media sources do
  not always have a recoverable Hebrew original; cross-language deduplication
  by `(mk, ±7 days, semantic similarity)` is a known gap.
- **Plenum signal/noise.** Plenum speeches contain procedural and ideological
  one-minute interventions; the same speaker can appear pro and against in
  adjacent utterances. Committee transcripts are denser per record.
- **Single-pass LLM verdicts.** Each task receives one agent decision.
  Mitigations: a manual baseline overlay, audit-log spot checks, and
  one-command rollback (`_revert_fix.py`).
