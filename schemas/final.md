# `mk_olim_statements.csv` and `mk_olim_statements.jsonl`

The final snapshot dataset, produced by `scripts/export/30_export_csv_jsonl.py`.

- **Input:** `data/interim/classified.parquet`
- **Outputs:**
  - `data/final/mk_olim_statements.csv` — flat CSV, UTF-8 BOM,
    pipe (`|`) delimiter to avoid collision with Hebrew text containing
    commas.
  - `data/final/mk_olim_statements.jsonl` — one JSON object per line with
    the same fields.
  - `data/final/schema.json` — JSON Schema (draft 2020-12).

## Inclusion criteria

A record reaches the final snapshot only if:

- `passes_prefilter = True` (always true for rows that survive
  `candidates.parquet`).
- `tone ∈ {pro, against, neutral}` — `off_topic` is dropped.
- `verification_status != 'human_rejected'`.

## Final columns

Flat. Null values are encoded as empty cells in CSV and `null` in JSONL.

| # | Column | Type | Description |
|---|---|---|---|
| 1 | `record_id` | str | SHA1 hash. |
| 2 | `record_type` | enum | `speech` \| `bill` \| `vote` \| `order`. |
| 3 | `date` | date | YYYY-MM-DD. |
| 4 | `year` | int | |
| 5 | `url` | url | Link to the upstream source. |
| 6 | `person_id` | str | Canonical MK ID. |
| 7 | `mk_name_he` | str | Hebrew. |
| 8 | `mk_name_en` | str | Transliteration, nullable. |
| 9 | `faction` | str | At the record date. |
| 10 | `party` | str | At the record date. |
| 11 | `is_coalition` | bool | At the record date, nullable. |
| 12 | `mk_is_russian_oleh` | bool | |
| 13 | `mk_cob` | str | ISO-3166 country of birth, nullable. |
| 14 | `mk_yoi` | int | Year of immigration, nullable. |
| 15 | `venue` | str | `plenary` or committee name (for speech). |
| 16 | `topic` | str | Nullable. |
| 17 | `text` | str | Normalised Hebrew — speech rows only. |
| 18 | `bill_id` | str | Bill rows only. |
| 19 | `bill_title` | str | Bill rows only. |
| 20 | `initiator_role` | enum | `main` \| `co` — bill rows only. |
| 21 | `order_title` | str | Order rows only. |
| 22 | `order_description` | str | Order rows only. |
| 23 | `affects_olim_how` | str | Order rows only. |
| 24 | `vote_id` | str | Vote rows only. |
| 25 | `vote_subject` | str | Vote rows only. |
| 26 | `vote_choice` | enum | `for` \| `against` \| `abstain` \| `absent`. |
| 27 | `keyword_hits` | str | Pipe-separated in CSV; array in JSONL. |
| 28 | `tone` | enum | `pro` \| `against` \| `neutral`. |
| 29 | `confidence` | enum | `high` \| `med` \| `low`. |
| 30 | `tone_rationale` | str | Short rationale. |
| 31 | `classifier_version` | str | E.g. `claude-cli-opus-4-7+prompt:v1`. |
| 32 | `verification_status` | enum | See below. |
| 33 | `source_version` | str | Provenance from the upstream fetch. |
| 34 | `ingested_at` | str | ISO 8601. |

### `verification_status` semantics

| Value | Meaning |
|---|---|
| `unverified` | Passed the automated pipeline; no human has reviewed it. |
| `auto_passed` | Passed an additional automated sanity check (URL verification, cross-source match). |
| `agent_verified` | Confirmed by an LLM verification agent without manual override. |
| `agent_disputed` | Two engines disagree; needs human review. |
| `human_verified` | A human opened the source, read context, and confirmed speaker + tone. |
| `human_rejected` | A human marked it as a misattribution, wrong fragment, or false positive. Excluded from the final snapshot but kept for audit. |

## Sort order

`date DESC` — newest records first.

## Additional files in `data/final/`

- `schema.json` — JSON Schema for the JSONL.
- `DATA_CARD.md` — ~300 words covering sources, licenses, coverage,
  classifier limitations, headline counts, and citation guidance.
- `summary.md` — aggregate tables (MK × tone, faction × tone,
  month × tone).
- `counts_by_year.csv`, `counts_by_mk.csv`, `counts_by_faction.csv` —
  small aggregate CSVs.

## JSONL vs CSV

JSONL is the source of truth for downstream code:

- `keyword_hits` is an array of strings (not pipe-separated).
- Dates and timestamps are ISO 8601 strings.
- Null is `null` rather than an empty cell.
- Each line is a self-contained valid JSON object terminated by `\n`.

CSV is the human/Excel format:

- UTF-8 BOM, pipe delimiter.
- Header row first.
- Null is an empty cell.
