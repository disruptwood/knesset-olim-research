# `committee_speeches.parquet`

Parsed utterances from K25 committee sessions. Source: the
`production.oknesset.org` mirror, which hosts pre-downloaded Knesset `.doc`
files (OOXML-disguised). Parser:
[`scripts/helpers/_knesset_doc.py`](../scripts/helpers/_knesset_doc.py),
segmenting on markers like `<<נושא>>`, `<<הצח>>`, `<<יור>>`, `<<דובר>>`,
`<<קריאה>>`, `<<אחרי_כן>>`.

- **Written by:** `scripts/fetch/03c_parse_committee_docs.py`
- **Read by:** `scripts/normalize/11_merge_records.py`,
  `scripts/classify/20_keyword_filter.py`

## Columns

| Column | Type | Required | Description |
|---|---|---|---|
| `utterance_id` | `str` | yes | `sha1("cmt|" + session_id + "|" + order)[:16]` |
| `session_id` | `str` | yes | `KNS_CommitteeSession.CommitteeSessionID` |
| `committee_id` | `str` | yes | `KNS_CommitteeSession.CommitteeID` |
| `committee_name` | `str` | no | Committee name (Hebrew) |
| `session_number` | `int` | no | Session number within the committee |
| `session_date` | `date` | yes | `StartDate.date()` |
| `session_type_desc` | `str` | no | `TypeDesc` |
| `session_topics` | `str` | no | Topics list as a JSON-like string from the oknesset master CSV |
| `session_bill_names` | `str` | no | Names of bills discussed (string) |
| `document_url` | `str` | no | URL of the `.doc` on the oknesset mirror |
| `utterance_order` | `int` | yes | 0-based order within the file |
| `topic` | `str` | no | Nearest preceding `<<נושא>>` topic marker |
| `speaker_raw` | `str` | yes | Speaker line verbatim from the marker |
| `speaker_name` | `str` | yes | Parsed name (role stripped) |
| `speaker_role` | `str` | no | Parsed role (faction, chair, ministerial title) |
| `is_chair` | `bool` | yes | `marker == "יור"` |
| `is_continuation` | `bool` | yes | `marker == "דובר_המשך"` |
| `text` | `str` | yes | Utterance text (Hebrew, markup stripped) |
| `text_len` | `int` | yes | `len(text)` |
| `source_version` | `str` | yes | `committee_parse:YYYY-MM-DD` |
| `ingested_at` | `str` | yes | ISO 8601 |

## Contract

- One row = one utterance by one speaker.
- `(session_id, utterance_order)` is unique.
- Sort order: `session_date ASC, session_id ASC, utterance_order ASC`.
- The mirror is updated daily, but parsed files lag the live source by
  6–8 months. Recent sessions need a fallback to `fs.knesset.gov.il` with
  the polite-rate constraint.

## Volume

- ~1.6M utterances across roughly 6,700 sessions covering the K25 period.
- ~200 MB of text.
- ~66 committees, tens of thousands of unique `speaker_name`s. Most
  speakers are invited experts or officials, not MKs; roster filtering
  happens in the merge stage.
