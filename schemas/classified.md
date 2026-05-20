# `classified.parquet` (and intermediate `candidates.parquet`)

Two files share this schema: the keyword pre-filter output and the
LLM-classified output. The fields `tone`, `confidence`, `tone_rationale`,
`classifier_version`, and `classified_at` are populated only in the
classified version.

- **Written by:**
  - `scripts/classify/20_keyword_filter.py` → `data/interim/candidates.parquet`
  - LLM verification stage → `data/interim/classified.parquet`
- **Read by:** export stage (`scripts/export/...`).

## Columns

Inherits every column from `records.parquet` (see
[`records.md`](records.md)) and adds:

| Column | Type | Filled at stage | Description |
|---|---|---|---|
| `keyword_hits` | `list[str]` | pre-filter | Surface forms that matched. |
| `keyword_groups` | `list[str]` | pre-filter | Groups the hits belong to, e.g. `["strong"]` or `["broad", "anchors"]`. |
| `passes_prefilter` | `bool` | pre-filter | Rows with `False` do not appear in `candidates.parquet`. |
| `tone` | `str` | classify | `pro` \| `against` \| `neutral` \| `off_topic`. |
| `confidence` | `str` | classify | `high` \| `med` \| `low`. |
| `tone_rationale` | `str` | classify | One-sentence rationale (English). |
| `classifier_version` | `str` | classify | E.g. `claude-cli-opus-4-7+prompt:v1`. |
| `classified_at` | `str` | classify | ISO 8601 timestamp. |
| `from_cache` | `bool` | classify | True if the result came from the local LLM cache. |

## Contract

### `candidates.parquet` (pre-filter)

- All rows have `passes_prefilter = True`.
- `keyword_hits` has at least one element.
- `keyword_groups`: if a `strong` term matched, the list contains
  `"strong"`. If only `broad` + `anchors` matched, the list contains
  `["broad", "anchors"]`.
- Order rows skip the regex stage. They are written with `keyword_hits=[]`,
  `keyword_groups=["manual"]`, `passes_prefilter=True`.

### `classified.parquet` (post-classification)

- `tone`, `confidence`, `tone_rationale`, `classifier_version`, and
  `classified_at` are filled.
- Order rows pass through the classifier as well, for taxonomy
  consistency. Any pre-existing `direction_manual` is supplied as a hint.
- `from_cache=True` if the result came from
  `data/interim/llm_cache.sqlite`. Cache invalidation is driven by the
  `PROMPT_VERSION` field in the prompt file.

## Cache

`data/interim/llm_cache.sqlite`:

```sql
CREATE TABLE cache (
    key TEXT PRIMARY KEY,
    prompt_version TEXT NOT NULL,
    text_hash TEXT NOT NULL,
    model TEXT NOT NULL,
    tone TEXT NOT NULL,
    confidence TEXT NOT NULL,
    rationale TEXT NOT NULL,
    cached_at TEXT NOT NULL
);
CREATE INDEX idx_prompt_version ON cache(prompt_version);
```

The `text` fed to the cache key is not the entire utterance but a
canonicalised representation:

- For speech: first 2000 characters of `text` plus `topic` context.
- For bill: `bill_title + "\n\n" + (bill_summary or "")`, truncated to
  2000 characters.
- For order: `order_title + "\n\n" + affects_olim_how`.

This stabilises the cache against metadata-only edits that do not change
the substance of a record.
