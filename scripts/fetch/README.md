# `scripts/fetch/`

Stages 02–07. Fetch raw inputs from upstream sources into `data/raw/` (or
`data/interim/` for derived side-inputs). Output contracts live in
[`schemas/`](../../schemas/).

Hello-world scripts (`NNa_*_hello.py`) issue a single request and print the
response shape — run them before a full fetch.

All scripts are idempotent: existing output → skip; `--force` rebuilds.
Raw ODATA responses are cached at
`data/raw/odata_cache/<sha1(url)>.json`; orders API responses at
`data/raw/orders_cache/<sha1(url)>.json`.

## Plenum — stage 2

| Script | Purpose | Output |
| --- | --- | --- |
| `02a_plenum_hello.py` | One request against `KNS_PlenumSession`; print structure. | stdout |
| `02_fetch_odata_plenum.py` | K25 plenum metadata: `KNS_PlenumSession` + `KNS_DocumentPlenumSession`. | `data/raw/plenum_sessions.parquet`, `data/raw/plenum_documents.parquet` |
| `02b_download_plenum_docs.py` | Download `.doc` files from `fs.knesset.gov.il` (requires Israeli VPN; `--group 31` = per-topic). | `data/raw/plenum_docs/<id>.doc` |
| `02c_parse_plenum_docs.py` | Parse `.doc` files via the shared parser into utterances. | `data/raw/plenum_speeches.parquet` |

## Committees — stage 3

| Script | Purpose | Output |
| --- | --- | --- |
| `03_fetch_oknesset_committees.py` | K25 committee-session metadata from the oknesset mirror (no geofence, no rate limit). | `data/raw/committee_sessions.parquet` |
| `03b_download_committee_docs.py` | Download `.doc` files from the oknesset mirror. | `data/raw/committee_docs/<id>.doc` |
| `03c_parse_committee_docs.py` | Parse via the shared parser. | `data/raw/committee_speeches.parquet` |

## Bills — stage 4

| Script | Purpose | Output |
| --- | --- | --- |
| `04a_bills_hello.py` | One request against `KNS_Bill`; verify the OData v3 `substringof` syntax. | stdout |
| `04_fetch_odata_bills.py` | K25 bills matching `bill_keywords` (from `configs/pipeline.yaml`) plus initiators via `KNS_BillInitiator`. | `data/raw/bills.parquet` |

## Roster — stage 5

| Script | Purpose | Output |
| --- | --- | --- |
| `05a_roster_hello.py` | One request against `KNS_Person` / `KNS_PersonToPosition`. | stdout |
| `05_fetch_odata_roster.py` | K25 roster: name, faction history, ministerial roles, committee memberships. | `data/raw/roster.parquet` |

## Ministerial orders — stage 6

Three offices via the public gov.il API
(`openapi-gc.digital.gov.il/.../DataCollector/GetResults`), authenticated by
a public `X-Client-Id` header — not behind Cloudflare.

| Script | Purpose | Output |
| --- | --- | --- |
| `06d_orders_api_hello.py` | One request per office; print `total` and a sample item. | stdout |
| `06_fetch_orders.py` | Bulk fetch via the API; JSON cache per request; one office per call (the API ignores multi-office queries). | `data/raw/orders.parquet` |

Shared helpers:

- `scripts/helpers/_orders_api.py` — `curl_cffi` client with `X-Client-Id`
  header, JSON cache, tenacity retries, and the office GUID directory.

## Deep Research seed — stage 7 (optional side-input)

A small auxiliary input produced by running an LLM "deep research" prompt
across multiple models and merging the outputs.

| Script | Purpose | Output |
| --- | --- | --- |
| `07_merge_dr.py` | Merge multiple DR runs by `sha1(mk + month + quote[:200])`. | `data/interim/dr_merged.parquet` |

URL verification of DR rows happens separately in
`scripts/verify/08_verify_urls.py`.
