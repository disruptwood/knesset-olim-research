"""Download K25 plenum .doc files from fs.knesset.gov.il.

Reads plenum_documents.parquet, filters by allowed group_type_ids (default:
31 = תור מליאה — per-topic transcript, primary corpus for K25). Downloads
each to data/raw/plenum_docs/<document_id>.doc. Idempotent: existing files
are skipped unless --force.

Rate-limited via asyncio.Semaphore(10). Retries on 5xx/timeout with backoff.

Flags:
  --force         Re-download existing files.
  --group TYPES   Comma-separated group_type_ids to download (default: 31).
                  Example: --group 31,28  to include דברי הכנסת as well.
  --limit N       Download first N after filter (for pilot runs).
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
IN_PATH = ROOT / CFG["paths"]["raw"] / "plenum_documents.parquet"
OUT_DIR = ROOT / CFG["paths"]["raw"] / "plenum_docs"
OUT_DIR.mkdir(parents=True, exist_ok=True)

CONCURRENCY = 3
PER_REQUEST_DELAY = 0.2  # seconds between tasks completing — gentle throttle
TIMEOUT = httpx.Timeout(60.0, connect=15.0)
HEADERS = {"User-Agent": "merkazim-research/0.1"}


def parse_args() -> tuple[bool, set[int], int | None]:
    force = "--force" in sys.argv
    groups = {31}
    limit: int | None = None
    for i, a in enumerate(sys.argv):
        if a == "--group" and i + 1 < len(sys.argv):
            groups = {int(x.strip()) for x in sys.argv[i + 1].split(",")}
        if a == "--limit" and i + 1 < len(sys.argv):
            limit = int(sys.argv[i + 1])
    return force, groups, limit


@retry(
    stop=stop_after_attempt(5),
    wait=wait_exponential(multiplier=2, min=3, max=60),
    retry=retry_if_exception_type((httpx.HTTPError, httpx.TimeoutException, RuntimeError)),
    reraise=True,
)
async def _fetch_one(client: httpx.AsyncClient, url: str) -> bytes:
    r = await client.get(url, timeout=TIMEOUT, headers=HEADERS, follow_redirects=True)
    r.raise_for_status()
    ct = r.headers.get("content-type", "")
    if "html" in ct.lower() or r.content[:4] == b"<!DO":
        # Geo-block / access-denied page, not the actual .doc.
        raise RuntimeError(f"got HTML response ({len(r.content)}B) — likely geoblock/ban")
    return r.content


async def download_one(
    client: httpx.AsyncClient, sem: asyncio.Semaphore,
    doc_id: str, url: str, force: bool,
) -> tuple[str, str, int]:
    out = OUT_DIR / f"{doc_id}.doc"
    if out.exists() and not force:
        return (doc_id, "skip", out.stat().st_size)
    async with sem:
        try:
            data = await _fetch_one(client, url)
        except Exception as e:
            return (doc_id, f"fail:{type(e).__name__}", 0)
        await asyncio.sleep(PER_REQUEST_DELAY)
    out.write_bytes(data)
    return (doc_id, "ok", len(data))


async def run(force: bool, groups: set[int], limit: int | None) -> None:
    if not IN_PATH.exists():
        rprint(f"[red]missing {IN_PATH}[/red] — run scripts/fetch/02_fetch_odata_plenum.py first")
        sys.exit(1)

    df = pl.read_parquet(IN_PATH)
    filt = df.filter(
        pl.col("group_type_id").is_in(list(groups))
        & pl.col("application_desc").eq("DOC")
        & pl.col("file_path").is_not_null()
    )
    if limit is not None:
        filt = filt.head(limit)
    rprint(
        f"[bold cyan]downloading group_type_ids={sorted(groups)}: "
        f"{filt.height} docs[/bold cyan]"
    )

    sem = asyncio.Semaphore(CONCURRENCY)
    stats = {"ok": 0, "skip": 0, "fail": 0, "bytes": 0}
    async with httpx.AsyncClient() as client:
        tasks = [
            download_one(client, sem, row["document_id"], row["file_path"], force)
            for row in filt.iter_rows(named=True)
        ]
        for i, coro in enumerate(asyncio.as_completed(tasks), start=1):
            doc_id, status, size = await coro
            if status == "ok":
                stats["ok"] += 1
                stats["bytes"] += size
            elif status == "skip":
                stats["skip"] += 1
                stats["bytes"] += size
            else:
                stats["fail"] += 1
                rprint(f"  [red]{doc_id}[/red] {status}")
            if i % 500 == 0:
                rprint(
                    f"  {i}/{len(tasks)}  ok={stats['ok']} skip={stats['skip']} "
                    f"fail={stats['fail']}  bytes={stats['bytes']/1e6:.1f}MB"
                )

    rprint(f"\n[bold green]done[/bold green]")
    rprint(f"  ok:   {stats['ok']}")
    rprint(f"  skip: {stats['skip']} (already present)")
    rprint(f"  fail: {stats['fail']}")
    rprint(f"  total on disk: {stats['bytes']/1e6:.1f} MB")
    rprint(f"  output: {OUT_DIR}")


if __name__ == "__main__":
    force, groups, limit = parse_args()
    asyncio.run(run(force, groups, limit))
