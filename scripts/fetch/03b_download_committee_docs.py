"""Download K25 committee .doc files from oknesset.org mirror.

Reads committee_sessions.parquet, downloads each row's download_url into
data/raw/committee_docs/<session_id>.doc. Skips existing (idempotent).

oknesset.org (production.oknesset.org) is a static nginx mirror with no
observed rate limits — we can safely run at higher concurrency than
fs.knesset.gov.il. Default: concurrency=5, ~100 ms jitter.

Flags:
  --force           Re-download existing files
  --limit N         Only download first N (useful for pilot)
  --concurrency N   Override concurrency (default 5)
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import httpx
import polars as pl
import yaml
from rich import print as rprint
from tenacity import retry, stop_after_attempt, wait_exponential, retry_if_exception_type

ROOT = Path(__file__).resolve().parents[2]
CFG = yaml.safe_load(open(ROOT / "configs" / "pipeline.yaml"))
IN_PATH = ROOT / CFG["paths"]["raw"] / "committee_sessions.parquet"
OUT_DIR = ROOT / CFG["paths"]["raw"] / "committee_docs"
OUT_DIR.mkdir(parents=True, exist_ok=True)

CONCURRENCY = 5
PER_REQUEST_DELAY = 0.1
TIMEOUT = httpx.Timeout(120.0, connect=15.0)
HEADERS = {"User-Agent": "merkazim-research/0.1"}


def parse_args() -> tuple[bool, int | None, int]:
    force = "--force" in sys.argv
    limit: int | None = None
    conc = CONCURRENCY
    for i, a in enumerate(sys.argv):
        if a == "--limit" and i + 1 < len(sys.argv):
            limit = int(sys.argv[i + 1])
        if a == "--concurrency" and i + 1 < len(sys.argv):
            conc = int(sys.argv[i + 1])
    return force, limit, conc


@retry(
    stop=stop_after_attempt(5),
    wait=wait_exponential(multiplier=2, min=3, max=60),
    retry=retry_if_exception_type((httpx.HTTPError, httpx.TimeoutException)),
    reraise=True,
)
async def _fetch_one(client: httpx.AsyncClient, url: str) -> bytes:
    r = await client.get(url, timeout=TIMEOUT, headers=HEADERS, follow_redirects=True)
    r.raise_for_status()
    return r.content


async def download_one(
    client: httpx.AsyncClient, sem: asyncio.Semaphore,
    session_id: str, url: str, force: bool,
) -> tuple[str, str, int]:
    out = OUT_DIR / f"{session_id}.doc"
    if out.exists() and not force:
        return (session_id, "skip", out.stat().st_size)
    async with sem:
        try:
            data = await _fetch_one(client, url)
        except Exception as e:
            return (session_id, f"fail:{type(e).__name__}", 0)
        await asyncio.sleep(PER_REQUEST_DELAY)
    out.write_bytes(data)
    return (session_id, "ok", len(data))


async def run(force: bool, limit: int | None, concurrency: int) -> None:
    if not IN_PATH.exists():
        rprint(f"[red]missing {IN_PATH}[/red] — run 03_fetch_oknesset_committees.py first")
        sys.exit(1)

    df = pl.read_parquet(IN_PATH).filter(pl.col("download_url").is_not_null())
    if limit is not None:
        df = df.head(limit)
    rprint(f"[bold cyan]downloading {df.height} K25 committee DOCs (concurrency={concurrency})[/bold cyan]")

    sem = asyncio.Semaphore(concurrency)
    stats = {"ok": 0, "skip": 0, "fail": 0, "bytes": 0}
    async with httpx.AsyncClient() as client:
        tasks = [
            download_one(client, sem, row["session_id"], row["download_url"], force)
            for row in df.iter_rows(named=True)
        ]
        for i, coro in enumerate(asyncio.as_completed(tasks), start=1):
            sid, status, size = await coro
            if status == "ok":
                stats["ok"] += 1
                stats["bytes"] += size
            elif status == "skip":
                stats["skip"] += 1
                stats["bytes"] += size
            else:
                stats["fail"] += 1
                if stats["fail"] <= 10:
                    rprint(f"  [red]{sid}[/red] {status}")
            if i % 500 == 0:
                rprint(
                    f"  {i}/{len(tasks)}  ok={stats['ok']} skip={stats['skip']} "
                    f"fail={stats['fail']}  bytes={stats['bytes']/1e6:.1f}MB"
                )

    rprint(f"\n[bold green]done[/bold green]")
    rprint(f"  ok:   {stats['ok']}")
    rprint(f"  skip: {stats['skip']} (already present)")
    rprint(f"  fail: {stats['fail']}")
    rprint(f"  total on disk: {stats['bytes']/1e9:.2f} GB")
    rprint(f"  output: {OUT_DIR}")


if __name__ == "__main__":
    force, limit, conc = parse_args()
    asyncio.run(run(force, limit, conc))
