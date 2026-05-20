# `records.parquet`

Unified schema produced by the `normalize` stage. All four record types
(`speech`, `bill`, `order`, `vote`) are combined into one flat table.
Hebrew text is normalised; MK roster information is attached.

- **Written by:** `scripts/normalize/11_merge_records.py`
  → `data/interim/records.parquet`
- **Read by:** `scripts/classify/20_keyword_filter.py`

## Common columns

| Column | Type | Required | Description |
|---|---|---|---|
| `record_id` | `str` | yes | `sha1(...)`-derived identifier: per type, includes `record_type` plus the natural key (`source_native_id`, `bill_id+initiator_person_id`, `order_id`, or `vote_id+person_id`). |
| `record_type` | `str` | yes | `speech` \| `bill` \| `order` \| `vote` |
| `source` | `str` | yes | `plenary` \| `committee` \| `bill_initiation` \| `ministerial_order` \| `vote` \| `media` |
| `source_native_id` | `str` | yes | Native ID in the upstream source. |
| `date` | `date` | yes | When the speech / submission / order / vote took place. |
| `year` | `int` | yes | Extracted from `date` for ease of aggregation. |
| `url` | `str` | yes | Best available link to the source. |
| `person_id` | `str` | yes | Canonical ID from `raw_roster.parquet`. Records that fail to resolve are diverted to `data/interim/records_unresolved.jsonl`. |
| `mk_name_he` | `str` | yes | From roster. |
| `mk_name_en` | `str` | no | From roster. |
| `faction` | `str` | no | At the record date. |
| `party` | `str` | no | At the record date. |
| `is_coalition` | `bool` | no | At the record date, when known. |
| `mk_is_russian_oleh` | `bool` | no | From roster enrichment. |
| `mk_cob` | `str` | no | Country of birth (ISO-3166), from roster enrichment. |
| `mk_yoi` | `int` | no | Year of immigration. |
| `source_version` | `str` | yes | Copied from the raw source. |
| `ingested_at` | `str` | yes | ISO 8601 — when the merge ran. |

## Type-specific columns — `record_type = speech`

| Column | Type | Description |
|---|---|---|
| `venue` | `str` | `plenary` or the committee name (Hebrew). |
| `topic` | `str` | Session topic (Hebrew). |
| `is_qa` | `bool` | Q&A session. |
| `is_chair` | `bool` | Speaker chaired the session. |
| `text_raw` | `str` | Original text. |
| `text` | `str` | Normalised text via the shared Hebrew normaliser. |

## Type-specific columns — `record_type = bill`

| Column | Type | Description |
|---|---|---|
| `bill_id` | `str` | ODATA `BillID`. |
| `bill_title` | `str` | Title (Hebrew), normalised. |
| `bill_summary` | `str` | Summary (Hebrew), normalised. |
| `initiator_role` | `str` | `main` \| `co`. |
| `bill_status` | `str` | `pending` \| `approved` \| … (status_id mapping applied here). |

## Type-specific columns — `record_type = order`

| Column | Type | Description |
|---|---|---|
| `order_title` | `str` | Normalised title (Hebrew). |
| `order_description` | `str` | Description (Hebrew), normalised. |
| `affects_olim_how` | `str` | Short rationale of impact (filled by LLM stage). |
| `direction_manual` | `str` | `pro` \| `against` \| `neutral` (filled by manual or LLM review). |
| `ministry` | `str` | Issuing ministry (Hebrew), normalised. |

## Type-specific columns — `record_type = vote`

| Column | Type | Description |
|---|---|---|
| `vote_id` | `str` | ODATA `VoteID`. |
| `vote_value` | `str` | `for` \| `against` \| `abstain` \| `absent`. |
| `linked_bill_id` | `str` | Bill ID, when the vote links to a bill in `bills_classified.parquet`; null for procedural votes. |
| `tone` | `str` | Inherited from `bills_classified.tone × vote_value` when linked; null otherwise. |

`tone` lives only on vote rows in this Parquet. For other record types,
`tone` is assigned in the classification stage and recorded in
`classified.parquet`.

## Contract

- Per `record_type`, the type-specific columns are required; columns
  belonging to other types are null.
- All `mk_*` fields come from `raw_roster.parquet` (ODATA-only until the
  roster-enrichment stage adds IsraParlTweet-sourced fields).
- Government bills (no initiator in ODATA) appear once with
  `person_id='government'` and null `mk_*` fields.
- Orders are institutional and have no MK attribution; they receive
  `person_id='government'`.
- Votes that cannot be cross-walked to the roster are diverted to
  `records_unresolved.jsonl`.
- Hebrew fields (`text`, `bill_title`, `bill_summary`, `order_title`,
  `topic`, `venue`, `mk_name_he`) have been run through
  `normalize_hebrew()`. For media records (Cyrillic-only), normalisation
  reduces to NFC + whitespace collapse.
- Sort order: `date ASC, record_type ASC`.

## Hebrew normalisation summary

Applied only to `text`, `bill_title`, `bill_summary`, `order_title` and
related Hebrew fields. The function:

1. NFC Unicode normalisation.
2. Strip niqqud (`U+0591`–`U+05C7`).
3. Map final forms (`ך → כ`, `ם → מ`, `ן → נ`, `ף → פ`, `ץ → צ`).
4. Normalise gershayim and geresh (`״ → "`, `׳ → '`).
5. Collapse repeated whitespace.

The original is preserved in `text_raw` for speech rows.
