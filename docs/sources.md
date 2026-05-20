# Data sources

A reference for each upstream source the pipeline consumes: what it provides,
how to access it, observed quirks, and known limitations.

---

## Knesset ODATA — `KNS_*`

**URL.** `https://knesset.gov.il/Odata/ParliamentInfo.svc/`
**Access.** Public REST. `$format=json` returns JSON; XML is the default.
**Protocol.** OData v3, not v4.

### Endpoints used

- `KNS_PlenumSession` (note: `KNS_Plenum` returns 404).
- `KNS_CommitteeSession`.
- `KNS_DocumentPlenumSession`, `KNS_DocumentCommitteeSession`.
- `KNS_Bill`, `KNS_BillInitiator`.
- `KNS_Person`, `KNS_PersonToPosition`.
- `KNS_Vote`, `KNS_VoteIndividual`.

### OData v3 specifics

- Substring search uses `substringof('X', Name) eq true`. The OData v4
  `contains(...)` form returns HTTP 400.
- Pagination must terminate on an empty chunk, not on `len(chunk) < $top` —
  the server silently caps page size below the requested `$top`.
- `$inlinecount=allpages` returns the total in the `odata.count` field.
- The service intermittently returns HTTP 500; the helper retries with
  exponential backoff via `tenacity`.

### Field-level notes (verified by hand)

`KNS_Bill` has 20 fields. `SubmissionDate` is absent — use `LastUpdatedDate`
for ordering. `PublicationDate` and `SummaryLaw` are frequently null.

`KNS_BillInitiator` has 6 fields. `IsMainInitiator` is absent — use
`Ordinal` (1 = primary initiator, 2+ = co-initiators).

`KNS_Person` does not include English names or country-of-birth / year-of-
immigration data. These come from the optional IsraParlTweet integration.

`KNS_PersonToPosition` provides faction history, ministerial roles, and
committee memberships via `PositionID`. The mapping from `PositionID` to
role category is documented in [`schemas/raw_roster.md`](../schemas/raw_roster.md).

### Caching

All raw responses are cached on disk at
`data/raw/odata_cache/<sha1(url)>.json`. Re-runs skip cached requests;
`--force` rebuilds.

---

## `fs.knesset.gov.il` — plenum `.doc` host

The Knesset file server hosts plenary session transcripts as Microsoft
`.doc` files (`25_ptm_*.doc` — full session, `25_tor_*.doc` — per-topic
extract). The same host is sometimes the only source for recent committee
transcripts not yet present in the oknesset mirror.

### Access constraints

- **Geofencing.** Non-IL IP addresses receive HTTP 303 to a maintenance page.
  An Israeli VPN is required.
- **WAF.** Concurrency above 3 triggers HTTP 481 from the Reblaze WAF.
  Polite rate: concurrency 3, 0.2-second sleep between requests.

### Format

The `.doc` files are OOXML-disguised. Parsing logic lives in
[`scripts/helpers/_knesset_doc.py`](../scripts/helpers/_knesset_doc.py) and
is shared between plenum and committee sources.

---

## `production.oknesset.org` — Hasadna pipeline dumps

**URL.** `https://production.oknesset.org/pipelines/data/`
**Source.** Daily dumps of the `hasadna/knesset-data-pipelines` pipeline.

Acts as a CDN-style static mirror with no geofencing and no measurable rate
limit (concurrency 5 at 0.1 s works reliably).

Used for committee sessions and committee `.doc` files. The mirror's
pre-parsed CSVs use a different segmentation than the shared `.doc` parser,
so we download the original `.doc` and parse it ourselves to keep one parser
on one format.

The plenum side of the mirror does not help — its `FilePath` ultimately
points back to `fs.knesset.gov.il`.

### Coverage notes

- Committee `kns_committeesession.csv` lists sessions through 2025-10-28
  (≈8,000 K25 sessions). Recent months may lag.
- About 18% of K25 sessions are missing parsed CSV because of upstream
  parse errors. Fallback is to fetch the original `.doc` via `fs.knesset`,
  with the VPN constraint above.

---

## gov.il ministerial orders API

**Endpoint.**
`https://openapi-gc.digital.gov.il/pub/cio/govil/rest/collectors/v1/api/DataCollector/GetResults`
Azure API Management, not behind Cloudflare. Authentication is a public
`X-Client-Id` header (its value is exposed in
`https://www.gov.il/CollectorsWebApi/client-config.js` and does not rotate).

The pre-2026 approach of scraping `www.gov.il/he/collectors/...` directly
through `httpx` or `curl_cffi` runs into a Cloudflare Turnstile JavaScript
challenge. The API endpoint above bypasses that path entirely.

### Offices

One `OfficeId` per request; multi-office requests are silently ignored by
the API.

| `source_type` | `OfficeId` GUID                          | Ministry |
| --- | --- | --- |
| `moin`   | `bbdbfb50-7ef3-4e3b-9718-f40f011283c6` | Ministry of the Interior |
| `aliyah` | `27db3169-ab0e-490c-af70-6d03133cb1f3` | Ministry of Aliyah & Integration |
| `piba`   | `95b283ad-fc02-40e6-ac6f-8986acac6b86` | Population & Immigration Authority |

### Pagination and shape

- Page size parameter is `limit` (not `take` or `pageSize`). Maximum 1000.
- Volumes are modest — a few hundred per office across the K25 period; one
  request per office is typically sufficient.
- The publication date is in `tags.metaData["תאריך פרסום"][0].title` as
  `DD.MM.YYYY` (not ISO).

### Out of scope

The Reshumot official gazette (PDF-only archive of `Yalkut HaPirsumim`) is
not covered by this API and is currently not collected.

---

## Optional: IsraParlTweet (HuggingFace)

**URL.** `https://huggingface.co/datasets/guymorlan/IsraParlTweet`
**License.** CC-BY-4.0.

Provides MK-level metadata (gender, country of birth, year of immigration,
languages) that the Knesset ODATA `KNS_Person` table does not. Used in the
optional roster-enrichment stage to flag MKs who are themselves
Russian-speaking olim.

The associated 18 GB of linguistic features (Stanza lemmas, HeBERT
sentiment, sentence splits) is not used. Generic Hebrew sentiment scores
do not correlate with stance toward olim — verified manually on the
deprecated `knesset_sentiment.json`.

The corpus itself (1992–2023 plenary speeches) is also not used for the
K25 dataset; K25 speech data is collected directly from ODATA so that the
pipeline does not depend on the dataset being updated.

---

## Other sources considered but not used

| Source | Reason |
| --- | --- |
| Twitter / X | Tier pricing makes a Knesset-scale collection cost-prohibitive. |
| Mainstream Israeli media (Haaretz, Ynet, Israel Hayom, Maariv, …) | No public APIs; per-publisher anti-bot countermeasures; editorial paraphrasing makes quote-level attribution unreliable. |
| YouTube / podcast STT | High infrastructure cost for low expected hit-rate. |
| Knesset-DictaBERT embeddings (arXiv 2407.20581) | Possible fallback if keyword + LLM precision proves insufficient. |
| Tel Aviv University Knesset Corpus (arXiv 2405.18115) | Possible secondary corpus; not in MVP. |
