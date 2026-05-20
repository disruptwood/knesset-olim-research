# `raw_roster.parquet`

ODATA snapshot of the 25th Knesset MK roster: basic person data
(`KNS_Person`) plus the K25 position history (`KNS_PersonToPosition`) —
factions, committees, and ministerial roles. Used primarily to resolve
`PersonID` to a Hebrew name and current faction for bill initiators.

This is the ODATA source. Joins with IsraParlTweet (country of birth, year
of immigration, languages, English names), Hasadna `mk_individual.csv`,
and OpenSanctions happen in a separate enrichment stage so each script
keeps one purpose.

- **Written by:** `scripts/fetch/05_fetch_odata_roster.py`
- **Read by:** `scripts/normalize/11_merge_records.py`

## Columns

| Column | Type | Required | Description |
|---|---|---|---|
| `person_id_native` | `str` | yes | `KNS_Person.PersonID` as a string. Primary key. |
| `mk_name_he` | `str` | yes | `FirstName + " " + LastName` (Hebrew) |
| `first_name_he` | `str` | no | `KNS_Person.FirstName` |
| `last_name_he` | `str` | no | `KNS_Person.LastName` |
| `gender` | `str` | no | `M` or `F`, derived from `GenderDesc` |
| `email` | `str` | no | `KNS_Person.Email` (often null) |
| `is_current_odata` | `bool` | yes | `KNS_Person.IsCurrent` at fetch time |
| `k25_start_date` | `date` | no | Earliest `StartDate` from K25 MK positions (`PositionID IN (43, 61)`) |
| `k25_end_date` | `date` | no | Latest `FinishDate` (null if still serving) |
| `current_faction_he` | `str` | no | `FactionName` of the most recent K25 `PositionID=54` row |
| `current_faction_id` | `int` | no | `FactionID` of the same row |
| `factions_history` | `list[struct]` | no | All K25 faction rows: `[{faction_id, faction_name, start_date, end_date}]` |
| `minister_roles` | `list[struct]` | no | K25 ministerial / deputy roles: `[{position_id, position_desc, ministry_id, ministry_name, duty_desc, start_date, end_date}]` |
| `committee_roles` | `list[struct]` | no | K25 committee membership / chair roles |
| `source_version` | `str` | yes | `odata:YYYY-MM-DD` |
| `ingested_at` | `str` | yes | ISO 8601 |

## Contract

- A row is written only for `PersonID`s that have at least one
  `KNS_PersonToPosition` entry with `KnessetNum=25` and
  `PositionID IN (43, 61)` (MK).
- `person_id_native`, `mk_name_he`, `is_current_odata` are never null.
- Sort order: `mk_name_he ASC`.
- Expected size: ~120–130 MKs (120 standard + replacements via the Norway
  Law and resignations).

## PositionID category mapping

| PositionID | Description | Routed to |
|---|---|---|
| 43 | MK (M) | K25 membership |
| 61 | MK (F) | K25 membership |
| 54 | Faction member | `current_faction_*`, `factions_history` |
| 39 / 57 | Minister | `minister_roles` |
| 40 / 59 | Deputy Minister | `minister_roles` |
| 41 | Committee chair | `committee_roles` (chair) |
| 42 / 66 | Committee member | `committee_roles` |
| 67 | Acting committee member | `committee_roles` |
| 70 | Deputy Speaker | `minister_roles` (for simplicity) |
| 31 / 45 / 50 / 51 / 65 | PM / Deputy PM roles | `minister_roles` |

All other PositionIDs are ignored at this stage.
