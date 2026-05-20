# `raw_bills.parquet`

Bills related to immigration, citizenship, and repatriation, with initiator
information. Used for `record_type = bill`. Filtered by a union of
`substringof(<kw>, Name)` matches against keywords listed in
`configs/pipeline.yaml::odata.bill_keywords`, combined with
`KnessetNum eq 25`.

Initiator names and factions are **not** stored in this file — they are
resolved during enrichment via a join with `raw_roster.parquet` on
`initiator_person_id_native`. One script, one purpose.

- **Written by:** `scripts/fetch/04_fetch_odata_bills.py`
- **Read by:** `scripts/normalize/11_merge_records.py`

## Columns

| Column | Type | Required | Description |
|---|---|---|---|
| `bill_id` | `str` | yes | `KNS_Bill.BillID` as a string |
| `bill_title` | `str` | yes | `KNS_Bill.Name` (Hebrew) |
| `bill_summary` | `str` | no | `KNS_Bill.SummaryLaw` (Hebrew, frequently null) |
| `last_updated_date` | `date` | yes | `KNS_Bill.LastUpdatedDate`; the only reliable date — `SubmissionDate` does not exist in the schema |
| `publication_date` | `date` | no | `KNS_Bill.PublicationDate` (null if not yet published) |
| `knesset_number` | `int` | yes | `KNS_Bill.KnessetNum`; filtered to `== 25` |
| `status_id` | `int` | no | `KNS_Bill.StatusID` (raw int; the human-readable mapping is applied downstream) |
| `sub_type_desc` | `str` | no | `KNS_Bill.SubTypeDesc` (private / government / committee) |
| `initiator_person_id_native` | `str` | yes | `KNS_BillInitiator.PersonID` |
| `initiator_role` | `str` | yes | `main` if `Ordinal==1`, else `co` |
| `initiator_ordinal` | `int` | yes | `KNS_BillInitiator.Ordinal` (signature order) |
| `initiator_is_initiator` | `bool` | yes | `KNS_BillInitiator.IsInitiator` |
| `matched_keywords` | `list[str]` | yes | Which keywords matched against `Name` |
| `url` | `str` | yes | `https://main.knesset.gov.il/Activity/Legislation/Laws/Pages/LawBill.aspx?t=lawsuggestionssearch&lawitemid=<BillID>` |
| `source_version` | `str` | yes | `odata:YYYY-MM-DD` |
| `ingested_at` | `str` | yes | ISO 8601 |

## Contract

- One row = one initiator of one bill. A bill with five initiators (one
  primary plus four co-initiators) yields five rows.
- A bill with no initiators in `KNS_BillInitiator` (typical for government
  bills) is written as a single row with `initiator_person_id_native=null`,
  `initiator_role="government"`, `initiator_ordinal=null`,
  `initiator_is_initiator=null`.
- `bill_id`, `bill_title`, `last_updated_date`, `knesset_number`,
  `matched_keywords`, `url` are never null.
- `matched_keywords` has at least one element, otherwise the bill is not
  written to the file.
- Sort order:
  `last_updated_date ASC, bill_id ASC, initiator_ordinal ASC NULLS LAST`.
