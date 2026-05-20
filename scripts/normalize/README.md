# `scripts/normalize/`

Stages 10–11. Hebrew normalisation and merging the raw sources into a
single `records.parquet`.

| Script | Purpose | Input → Output |
| --- | --- | --- |
| `10_normalize_hebrew.py` | Re-exports the canonical `normalize(text)` from [`scripts/helpers/_hebrew_normalize.py`](../helpers/_hebrew_normalize.py). Python cannot import modules whose names start with a digit, so the logic lives in the helper; this file is a thin re-export and a stdin/stdout CLI for manual checks. Pipeline: NFC → strip niqqud (`֑-ׇ`) → final-form fold (`ך/ם/ן/ף/ץ`) → gershayim/geresh → whitespace collapse. | string → string |
| `11_merge_records.py` | Merges five sources into `records.parquet` per [`schemas/records.md`](../../schemas/records.md). `person_id` resolution: name-match on the normalised `mk_name_he` for speeches/media; direct PersonID for bills. Government bills keep `person_id='government'`; unresolved speakers are diverted to `records_unresolved.jsonl`. | `raw/{plenum,committee,bills}.parquet` + `interim/dr_merged.parquet` → `interim/records.parquet` |

## Conventions

- Hebrew normalisation **only** through `normalize()` in this module.
  Polars-vectorised normalisation for bulk DataFrames goes through
  `normalize_expr(col)` from the same helper; both versions share rules.
- Idempotency: existing output → skip; `--force` rebuilds.
