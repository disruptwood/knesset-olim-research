# `raw_orders.parquet`

Ministerial orders and regulatory publications that may bear on
Russian-speaking olim. Source: the public gov.il publications API; manual
entry and Deep Research are explicitly avoided here because both hallucinate
dates and order numbers.

- Hello-world: `06d_orders_api_hello.py` issues one request per office and
  prints `total` plus a sample item. Writes nothing.
- Bulk fetch: `06_fetch_orders.py` paginates each office without applying a
  topic filter at this stage; narrowing happens in stage 20. JSON responses
  are cached at `data/raw/orders_cache/<sha1(url)>.json`.
- Output: `data/raw/orders.parquet`.

- **Written by:** `scripts/fetch/06_fetch_orders.py`
- **Read by:** `scripts/normalize/11_merge_records.py` (`from_orders`)

## Endpoint

```
https://openapi-gc.digital.gov.il/pub/cio/govil/rest/collectors/v1/
    api/DataCollector/GetResults
```

Hosted outside Cloudflare. Authentication is a public `X-Client-Id` header
(value in `scripts/helpers/_orders_api.CLIENT_ID`; does not rotate). This is
the same backend that powers the gov.il publications front-end, accessed
directly so we bypass the Cloudflare Turnstile challenge on the public site.

One `OfficeId` per request — multi-office queries are silently ignored.
Page size up to 1000 via `limit`; `skip` for further pages.

| `source_type` | Office GUID | Ministry |
| --- | --- | --- |
| `moin`   | `bbdbfb50-7ef3-4e3b-9718-f40f011283c6` | Ministry of the Interior |
| `aliyah` | `27db3169-ab0e-490c-af70-6d03133cb1f3` | Ministry of Aliyah & Integration |
| `piba`   | `95b283ad-fc02-40e6-ac6f-8986acac6b86` | Population & Immigration Authority |

The Reshumot gazette is not covered by this API and is currently not
collected.

## Columns

| Column | Type | Required | Description |
| --- | --- | --- | --- |
| `order_id` | `str` | yes | `sha1(source_type \| order_url \| order_title)[:12]` |
| `date` | `str` | no | ISO `YYYY-MM-DD` (publication date) |
| `ministry` | `str` | yes | Hebrew (from API metadata; falls back to per-`source_type` default) |
| `minister_name` | `str` | no | Always null — publications are institutional |
| `order_title` | `str` | yes | Hebrew, raw (normalisation happens in stage 11) |
| `order_url` | `str` | yes | Absolute URL on `www.gov.il` |
| `source_type` | `str` | yes | `moin` \| `aliyah` \| `piba` |
| `raw_text` | `str` | no | `description` from the API (short summary) |
| `source_version` | `str` | yes | `orders:<YYYY-MM-DD>` |
| `ingested_at` | `str` | yes | ISO 8601 UTC |

## Contract

- **Broad fetch.** No keyword narrowing at this stage; regex is applied in
  `20_keyword_filter.py`. The fetch optimises for recall.
- **Idempotency.** Existing `orders.parquet` → skip; `--force` rebuilds.
  To re-issue the underlying API calls, also clear
  `data/raw/orders_cache/`.
- **Deduplication.** By `order_id`. A single publication can theoretically
  surface under multiple offices via cross-listing.

## Downstream

- `11_merge_records.py::from_orders` writes one row per order into
  `records.parquet` with `record_type='order'`, `source='ministerial_order'`,
  `person_id='government'`. Hebrew title and description run through the
  shared Hebrew normaliser.
- `20_keyword_filter.py` applies the regex to
  `concat(order_title, order_description)`.
- Context-window expansion does **not** apply to orders: they are atomic
  documents, anchor-only.
