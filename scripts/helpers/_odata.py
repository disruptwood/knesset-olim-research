"""Shared ODATA client helpers for Knesset ParliamentInfo.svc (OData v3).

Kept deliberately small — just the plumbing that multiple fetch-scripts share:
  - file-based cache keyed by sha1(url)
  - tenacity retries on HTTPError/TimeoutException
  - pagination by empty-chunk termination (server silently caps $top)
  - OData v3 date parser (/Date(1234567890000)/) + ISO fallback

Each fetch-script imports from here and stays thin. Merge/enrichment logic
lives in its own stage — not here.
"""
from __future__ import annotations

import hashlib
import json
from datetime import date, datetime, timezone
from pathlib import Path

import httpx
from tenacity import retry, stop_after_attempt, wait_exponential, retry_if_exception_type

BASE_URL = "https://knesset.gov.il/Odata/ParliamentInfo.svc"
HEADERS = {"Accept": "application/json"}
TIMEOUT = httpx.Timeout(30.0, connect=10.0)


def cache_key(cache_dir: Path, path: str, params: dict) -> Path:
    qs = httpx.QueryParams(params)
    h = hashlib.sha1(f"{path}?{qs}".encode("utf-8")).hexdigest()
    return cache_dir / f"{h}.json"


@retry(
    stop=stop_after_attempt(5),
    wait=wait_exponential(multiplier=1, min=2, max=30),
    retry=retry_if_exception_type((httpx.HTTPError, httpx.TimeoutException)),
    reraise=True,
)
def _http_get(url: str, params: dict) -> dict:
    r = httpx.get(url, params=params, headers=HEADERS, timeout=TIMEOUT)
    r.raise_for_status()
    return r.json()


def odata_get(path: str, params: dict, cache_dir: Path, *, force: bool = False) -> dict:
    """GET with sha1(url) cache. Cache dir must exist."""
    cache_file = cache_key(cache_dir, path, params)
    if cache_file.exists() and not force:
        return json.loads(cache_file.read_text(encoding="utf-8"))
    data = _http_get(f"{BASE_URL}/{path}", params)
    cache_file.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return data


def odata_get_all(path: str, params: dict, cache_dir: Path, *, page: int = 100) -> list[dict]:
    """Paginate until empty chunk (ODATA may silently cap $top under 200)."""
    rows: list[dict] = []
    skip = 0
    while True:
        p = {**params, "$top": page, "$skip": skip, "$format": "json"}
        data = odata_get(path, p, cache_dir)
        chunk = data.get("value", [])
        if not chunk:
            break
        rows.extend(chunk)
        skip += len(chunk)
    return rows


def parse_odata_date(val) -> date | None:
    """Handle '/Date(1234567890000)/' (v3) or ISO string."""
    if val is None:
        return None
    if not isinstance(val, str):
        return None
    if val.startswith("/Date("):
        s = val[6:-2]
        for sign in ("+", "-"):
            idx = s.find(sign, 1)
            if idx > 0:
                s = s[:idx]
                break
        try:
            return datetime.fromtimestamp(int(s) / 1000, tz=timezone.utc).date()
        except ValueError:
            return None
    try:
        return datetime.fromisoformat(val.replace("Z", "+00:00")).date()
    except ValueError:
        return None


def now_ingested_at() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
