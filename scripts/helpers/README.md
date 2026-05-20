# `scripts/helpers/`

Shared importable modules. Names start with `_` and are imported via the
absolute path `scripts.helpers._<name>`. Scripts in other groups add the
project root to `sys.path` with a three-line shim — see
[`scripts/fetch/02_fetch_odata_plenum.py`](../fetch/02_fetch_odata_plenum.py)
for the canonical pattern.

| Module | What it provides | Used by |
| --- | --- | --- |
| [`_odata.py`](_odata.py) | OData v3 client: file cache by `sha1(url)`, tenacity retries, pagination by empty-chunk termination (the server silently caps `$top`), OData v3 date parser. | `scripts/fetch/0[2345]_*.py` |
| [`_knesset_doc.py`](_knesset_doc.py) | Parser for plenum / committee `.doc` files (OOXML-disguised): segments by inline markers, splices cross-paragraph topic and speaker markers, emits utterances. | `02c_parse_plenum_docs.py`, `03c_parse_committee_docs.py` |
| [`_hebrew_normalize.py`](_hebrew_normalize.py) | Hebrew normalisation: `normalize(str)` and `normalize_expr(col)` (Polars-vectorised). Pipeline: NFC → strip niqqud (`֑-ׇ`) → final-form fold → gershayim/geresh → whitespace collapse. Re-exported via `scripts/normalize/10_normalize_hebrew.py`. | `tests/test_hebrew_normalize.py`, `normalize/{10,11}_*.py`, `classify/20_keyword_filter.py` |
| [`_keyword_filter.py`](_keyword_filter.py) | Stage-A regex pre-filter: `strong` / `broad` terms plus anchor-window context (30 tokens). Loads `configs/keywords.yaml` at import time. | `tests/test_keyword_regex.py`, `classify/20_keyword_filter.py` |
| [`_orders_api.py`](_orders_api.py) | gov.il `DataCollector/GetResults` client via `curl_cffi`: `X-Client-Id` header, JSON cache, tenacity retries, office GUID directory. | `fetch/06_fetch_orders.py`, `fetch/06d_orders_api_hello.py` |
| [`_stance.py`](_stance.py) | Action-row schema, dedup rules, default weights (bill=3, vote=2, quote=1), aggregations (`by_party`, `by_mk`, `by_year`). | `export/` summaries |

## Conventions

- **One script ≠ one helper.** A helper exists because logic is shared
  across multiple fetch / normalise / classify scripts.
- **No leading-digit prefixes.** Numeric prefixes are reserved for
  pipeline stages.
- **No side-effects at import** beyond reading config files (see
  `_keyword_filter._load_patterns`).
- Helpers do not import pipeline scripts; the arrow only points outward.
