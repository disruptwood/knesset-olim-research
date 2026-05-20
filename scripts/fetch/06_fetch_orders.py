"""Stage 6 — bulk fetch of ministerial-order metadata via the gov.il
publications API.

Three offices (see `_orders_api.OFFICES`):

  1. `moin`   — Ministry of the Interior.
  2. `aliyah` — Ministry of Aliyah & Integration.
  3. `piba`   — Population & Immigration Authority.

Approach: one request per OfficeId covering 2022-11-01 → today with
`limit=1000`. The three offices return tens or hundreds of items each;
a single page is usually sufficient. Pagination via `skip` is implemented
in the helper for safety.

Cache: JSON at `data/raw/orders_cache/<sha1(url)>.json` (one entry per
URL).

Output: `data/raw/orders.parquet` per [`schemas/raw_orders.md`](
../../schemas/raw_orders.md).

Idempotency: skip if `orders.parquet` already exists; `--force` rebuilds
the Parquet from the JSON cache. To re-issue the API calls themselves,
also delete `data/raw/orders_cache/`.

Reshumot (the official gazette) is not covered by this API and remains in
the backlog.
"""

from __future__ import annotations

import hashlib
import re
import sys
from datetime import UTC, date, datetime
from pathlib import Path

import polars as pl
import yaml
from rich import print as rprint

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.helpers._orders_api import OFFICES, fetch_office  # noqa: E402

CFG = yaml.safe_load((ROOT / "configs" / "pipeline.yaml").read_text(encoding="utf-8"))
RAW = ROOT / CFG["paths"]["raw"]
CACHE = RAW / "orders_cache"
OUT_PATH = RAW / "orders.parquet"

DEFAULT_FROM = "2022-11-01"

_DDMMYYYY_RE = re.compile(r"^(\d{2})\.(\d{2})\.(\d{4})$")


def _sha1_id(*parts: str) -> str:
    return hashlib.sha1("|".join(parts).encode("utf-8")).hexdigest()[:12]


def _iso_date(raw: str | None) -> str | None:
    if not raw:
        return None
    m = _DDMMYYYY_RE.match(raw.strip())
    if m:
        d, mo, y = m.groups()
        return f"{y}-{mo}-{d}"
    # Fallback for any ISO-ish prefix the API might switch to.
    m2 = re.search(r"(\d{4}-\d{2}-\d{2})", raw)
    return m2.group(1) if m2 else None


def _absolutise(url: str | None) -> str:
    if not url:
        return ""
    if url.startswith("http"):
        return url
    if url.startswith("/"):
        return "https://www.gov.il" + url
    return url


def _row_from_item(item: dict, source_type: str, ministry_default: str) -> dict | None:
    title = (item.get("title") or "").strip()
    if not title:
        return None
    md = (item.get("tags") or {}).get("metaData") or {}
    date_node = (md.get("תאריך פרסום") or [{}])[0]
    office_node = (md.get("משרד") or [{}])[0]
    ministry = (office_node.get("title") or ministry_default).strip()
    url = _absolutise(item.get("url"))
    description = (item.get("description") or "").strip()
    return {
        "order_id": _sha1_id(source_type, url or title, title),
        "date": _iso_date(date_node.get("title")),
        "ministry": ministry,
        "minister_name": None,
        "order_title": title,
        "order_url": url,
        "source_type": source_type,
        "raw_text": description,
    }


SCHEMA = {
    "order_id": pl.Utf8,
    "date": pl.Utf8,
    "ministry": pl.Utf8,
    "minister_name": pl.Utf8,
    "order_title": pl.Utf8,
    "order_url": pl.Utf8,
    "source_type": pl.Utf8,
    "raw_text": pl.Utf8,
    "source_version": pl.Utf8,
    "ingested_at": pl.Utf8,
}


def main() -> None:
    force = "--force" in sys.argv
    if OUT_PATH.exists() and not force:
        rprint(f"[yellow]skip[/yellow] {OUT_PATH} exists. Use --force to rebuild.")
        return

    OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    today = date.today().isoformat()
    source_version = f"orders:{today}"
    ingested_at = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")

    rprint("[bold cyan]fetching orders via gov.il publications API[/bold cyan]")
    rprint(f"  date range: {DEFAULT_FROM} → {today}")

    all_rows: list[dict] = []
    per_office_total: dict[str, int] = {}

    for source_type, info in OFFICES.items():
        rprint(f"  [cyan]{source_type:8}[/cyan] {info['ministry']}")
        try:
            total, results = fetch_office(
                info["guid"],
                from_date=DEFAULT_FROM,
                to_date=today,
                cache_dir=CACHE,
            )
        except Exception as e:  # noqa: BLE001
            rprint(f"    [red]ERR[/red] {type(e).__name__}: {e}")
            per_office_total[source_type] = 0
            continue
        per_office_total[source_type] = total
        rprint(f"    total={total:>5}  fetched={len(results):>5}")
        for item in results:
            row = _row_from_item(item, source_type, info["ministry"])
            if row is not None:
                all_rows.append(row)

    # Dedup on order_id (same publication can surface across offices via shared units).
    seen: set[str] = set()
    deduped: list[dict] = []
    for r in all_rows:
        if r["order_id"] in seen:
            continue
        seen.add(r["order_id"])
        r["source_version"] = source_version
        r["ingested_at"] = ingested_at
        deduped.append(r)

    df = pl.DataFrame(deduped, schema=SCHEMA) if deduped else pl.DataFrame(schema=SCHEMA)
    df = df.sort(["source_type", "date", "order_id"], nulls_last=True)
    df.write_parquet(OUT_PATH)

    rprint(f"\n[bold green]wrote[/bold green] {OUT_PATH}  rows: {df.height:,}")
    if df.height:
        rprint("  by source_type:")
        for r in (
            df.group_by("source_type")
            .agg(pl.len().alias("n"))
            .sort("n", descending=True)
            .iter_rows(named=True)
        ):
            rprint(f"    {r['source_type']:8} {r['n']:>5,}")
        with_date = df.filter(pl.col("date").is_not_null()).height
        rprint(f"  rows with parsed date: {with_date:,} / {df.height:,}")
    if all(v == 0 for v in per_office_total.values()):
        rprint(
            "\n[yellow]warning[/yellow] all offices returned 0 — check API "
            "availability (curl_cffi blocked? X-Client-Id rotated?)."
        )


if __name__ == "__main__":
    main()
