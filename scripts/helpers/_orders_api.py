"""Shared helpers for the gov.il publications API (stage 6).

The earlier scraping approach hit Cloudflare Turnstile on
`www.gov.il/he/collectors/...` even with realistic headers and Chrome JA3
via `curl_cffi`. The portal's own front-end calls a public API that lives
on a separate Azure API Management host outside Cloudflare:

    https://openapi-gc.digital.gov.il/pub/cio/govil/rest/collectors/v1/
        api/DataCollector/GetResults

Authentication is a single `X-Client-Id` header. The value is exposed in
`https://www.gov.il/CollectorsWebApi/client-config.js` and does not rotate
per session. Without it the API returns HTTP 500.

Observed behaviour:

  - `OfficeId=A&OfficeId=B&OfficeId=C` is accepted but only the first
    value is used. Query one office at a time.
  - The page-size parameter is `limit` (not `take` / `pageSize` / `top`),
    capped at 1000.
  - Publication date is at
    `results[i].tags.metaData["תאריך פרסום"][0].title` in `DD.MM.YYYY`.
  - `results[i].url` is relative (`/he/pages/...`); prepend
    `https://www.gov.il`. The PDF/HTML behind it is still Cloudflare-
    protected, which is fine for our purposes — we keep the URL and
    classify by title / description.
  - Transient 500s happen on heavy queries; the retry typically succeeds
    on the next attempt.

Responses are cached at `data/raw/orders_cache/<sha1(url)>.json`.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from urllib.parse import urlencode

import certifi
from curl_cffi import requests
from tenacity import (
    retry,
    retry_if_exception_type,
    retry_if_result,
    stop_after_attempt,
    wait_exponential,
)

API_BASE = (
    "https://openapi-gc.digital.gov.il/pub/cio/govil/rest/collectors/v1/api"
)
GET_RESULTS = f"{API_BASE}/DataCollector/GetResults"
GET_OFFICES = f"{API_BASE}/DataCollector/GetOfficesList"

# Publicly exposed in www.gov.il/CollectorsWebApi/client-config.js; not a secret.
CLIENT_ID = "9KFgciHHGDyNiqz5MdQS0eK2ApeJYMc6YnElUICpN1atirZc"

HEADERS = {
    "X-Client-Id": CLIENT_ID,
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "he-IL,he;q=0.9,en;q=0.7",
    "Origin": "https://www.gov.il",
    "Referer": "https://www.gov.il/",
}

# Three ministry/authority offices relevant to rus-olim orders. GUIDs from
# GetOfficesList (2026-05-17).
OFFICES: dict[str, dict[str, str]] = {
    "moin": {
        "guid": "bbdbfb50-7ef3-4e3b-9718-f40f011283c6",
        "ministry": "משרד הפנים",
    },
    "aliyah": {
        "guid": "27db3169-ab0e-490c-af70-6d03133cb1f3",
        "ministry": "משרד העלייה והקליטה",
    },
    "piba": {
        "guid": "95b283ad-fc02-40e6-ac6f-8986acac6b86",
        "ministry": "רשות האוכלוסין וההגירה",
    },
}

# `drushim` = job postings, not orders. Keep the other three.
COLLECTOR_TYPES = ("reports", "rfp", "publicsharing")

PAGE_LIMIT = 1000


def _cache_path(cache_dir: Path, url: str) -> Path:
    return cache_dir / f"{hashlib.sha1(url.encode('utf-8')).hexdigest()}.json"


def _is_transient_500(resp) -> bool:
    return resp.status_code == 500


@retry(
    stop=stop_after_attempt(4),
    wait=wait_exponential(multiplier=1, min=2, max=20),
    retry=(
        retry_if_exception_type(Exception)
        | retry_if_result(_is_transient_500)
    ),
    reraise=True,
)
def _http_get(url: str):
    return requests.get(
        url,
        impersonate="chrome120",
        headers=HEADERS,
        timeout=60,
        verify=certifi.where(),
    )


def _build_url(office_guid: str, from_date: str, to_date: str, skip: int, limit: int) -> str:
    params: list[tuple[str, str]] = []
    for ct in COLLECTOR_TYPES:
        params.append(("CollectorType", ct))
    params.append(("culture", "he"))
    params.append(("FromDate", from_date))
    params.append(("ToDate", to_date))
    params.append(("OfficeId", office_guid))
    params.append(("skip", str(skip)))
    params.append(("limit", str(limit)))
    return f"{GET_RESULTS}?{urlencode(params)}"


def fetch_office(
    office_guid: str,
    from_date: str,
    to_date: str,
    cache_dir: Path,
    *,
    force: bool = False,
) -> tuple[int, list[dict]]:
    """Fetch all publications for one office in [from_date, to_date].

    Returns (total_reported_by_api, results_list). Pages via skip until we
    have `total` or hit a safety cap.
    """
    cache_dir.mkdir(parents=True, exist_ok=True)
    collected: list[dict] = []
    skip = 0
    total: int | None = None

    while True:
        url = _build_url(office_guid, from_date, to_date, skip, PAGE_LIMIT)
        cp = _cache_path(cache_dir, url)
        if cp.exists() and not force:
            payload = json.loads(cp.read_text(encoding="utf-8"))
        else:
            r = _http_get(url)
            r.raise_for_status()
            payload = r.json()
            cp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        page = payload.get("results") or []
        if total is None:
            total = int(payload.get("total") or 0)
        collected.extend(page)
        if len(page) < PAGE_LIMIT or len(collected) >= total:
            break
        skip += PAGE_LIMIT
        if skip > 20000:  # safety guard
            break

    return total or 0, collected
