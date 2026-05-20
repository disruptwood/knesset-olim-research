"""Hello-world for the gov.il publications API.

Goal: confirm that one request to `DataCollector/GetResults` returns
parseable JSON with `total` + `results[]`, and that the shape we depend on
(`title`, `url`, `tags.metaData['תאריך פרסום']`) is present. No Parquet
output — stdout only. Run before bulk fetch.

The API lives on `openapi-gc.digital.gov.il` and is not behind Cloudflare,
unlike the front-end at `www.gov.il/he/collectors/publications` which
serves a Turnstile JavaScript challenge. The single required header is
`X-Client-Id`; its value is exposed in
`www.gov.il/CollectorsWebApi/client-config.js` and does not rotate. See
`scripts/helpers/_orders_api.py` for details.
"""

from __future__ import annotations

import sys
from datetime import date
from pathlib import Path

from rich import print as rprint

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.helpers._orders_api import OFFICES, fetch_office  # noqa: E402

CACHE = ROOT / "data" / "raw" / "orders_cache"


def main() -> None:
    rprint("[bold cyan]gov.il publications API — hello[/bold cyan]")
    rprint(f"  cache: {CACHE}")
    today = date.today().isoformat()
    for slug, info in OFFICES.items():
        rprint(f"\n  [cyan]{slug}[/cyan]  {info['ministry']}  ({info['guid']})")
        total, results = fetch_office(
            info["guid"],
            from_date="2022-11-01",
            to_date=today,
            cache_dir=CACHE,
        )
        rprint(f"    total reported: {total}   fetched: {len(results)}")
        if not results:
            rprint("    [yellow]empty[/yellow] — date range or office maps to no rows")
            continue
        item = results[0]
        md = (item.get("tags") or {}).get("metaData") or {}
        promoted = (item.get("tags") or {}).get("promotedMetaData") or {}
        date_node = (md.get("תאריך פרסום") or [{}])[0]
        type_node = (promoted.get("סוג") or [{}])[0]
        rprint(f"    sample title: {item.get('title')!r}")
        rprint(f"    sample url:   {item.get('url')}")
        rprint(f"    sample date:  {date_node.get('title')}")
        rprint(f"    sample type:  {type_node.get('title')}")


if __name__ == "__main__":
    main()
