# `plenum_speeches.parquet`

Parsed utterances from K25 plenary sessions. Source: `fs.knesset.gov.il`
(`25_tor_*.doc` — per-topic transcript for each agenda item). Parser:
[`scripts/helpers/_knesset_doc.py`](../scripts/helpers/_knesset_doc.py)
(shared with the committee path).

- **Written by:** `scripts/fetch/02c_parse_plenum_docs.py`
- **Read by:** `scripts/normalize/11_merge_records.py`,
  `scripts/classify/20_keyword_filter.py`

## Columns

| Column | Type | Required | Description |
|---|---|---|---|
| `utterance_id` | `str` | yes | `sha1(session_id + "|" + document_id + "|" + order)[:16]` |
| `session_id` | `str` | yes | `KNS_PlenumSession.PlenumSessionID` |
| `session_number` | `int` | no | Plenary session number within K25 |
| `session_date` | `date` | yes | `StartDate.date()` |
| `document_id` | `str` | yes | `KNS_DocumentPlenumSession.DocumentPlenumSessionID` |
| `document_url` | `str` | no | `FilePath` on `fs.knesset.gov.il` |
| `utterance_order` | `int` | yes | 0-based order within a single tor-doc |
| `topic` | `str` | no | Nearest `<<נושא>>` or `<<הצח>>` topic marker |
| `speaker_raw` | `str` | yes | As written in the marker |
| `speaker_name` | `str` | yes | Parsed name |
| `speaker_role` | `str` | no | Role — for plenum usually chair, minister, or "ועדה" chair |
| `is_chair` | `bool` | yes | `marker == "יור"` |
| `is_continuation` | `bool` | yes | `marker == "דובר_המשך"` |
| `text` | `str` | yes | Utterance text |
| `text_len` | `int` | yes | `len(text)` |
| `source_version` | `str` | yes | `plenum_parse:YYYY-MM-DD` |
| `ingested_at` | `str` | yes | ISO 8601 |

## Contract

- One row = one utterance by one speaker.
- `(session_id, document_id, utterance_order)` is unique.
- One tor-doc ≈ one agenda item. One day ≈ 30–100 tor-docs.
- Sort order: `session_date ASC, session_id ASC, utterance_order ASC`.

## Volume

- Filter: `GroupTypeID=31` (per-topic plenary), `ApplicationDesc=DOC`.
- ~385 K25 sessions × ~40 tor-docs ≈ 15,000 documents.
- Hundreds of thousands of utterances after parsing.

## Differences from `committee_speeches`

- No `committee_name` / `committee_id` — the plenary is a single venue.
- `speaker_role` here typically reflects Knesset role or ministerial title;
  committee transcripts more often record faction.
- Coverage is current up to the latest fetch; committees lag by several
  months on the oknesset mirror.

## Known limitations

- `fs.knesset.gov.il` rate-limits aggressive fetches (HTTP 481 from the
  Reblaze WAF) and geofences non-IL traffic (HTTP 303 to a maintenance
  page). `02b_download_plenum_docs.py` runs at concurrency 3 with a
  0.2-second delay and assumes an Israeli VPN.
- A small fraction of `.doc` files (~1–2%) fail to parse or are empty stubs.
- Plenary speakers include non-MKs (the President, non-MK ministers,
  invited guests); roster filtering is applied in the merge stage.
