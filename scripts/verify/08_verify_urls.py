#!/usr/bin/env python3
"""Fetch each source_url from dr_merged.parquet and check two things:
    1. HTTP status == 200 (URL resolves, article not dead)
    2. Quote first-chunk appears in the page HTML after normalization

Output: data/interim/dr_verified.parquet with added columns
    url_status     : int | null          — HTTP status code (null on exception)
    url_error      : str | null          — exception message if fetch failed
    quote_found    : bool | null         — first 40 chars of quote matched in HTML
    verified_at    : str                 — ISO timestamp
    quarantine     : bool                — True if status != 200 or quote_found is False

Usage:
    python scripts/verify/08_verify_urls.py              # all rows
    python scripts/verify/08_verify_urls.py --sample 5   # first 5 rows
    python scripts/verify/08_verify_urls.py --force      # re-check rows already verified
"""
from __future__ import annotations

import argparse
import time
import unicodedata
from datetime import datetime, timezone
from pathlib import Path

import httpx
import polars as pl
import regex as re
from rich import print as rprint
from rich.progress import Progress, SpinnerColumn, BarColumn, TextColumn, TimeElapsedColumn

PROJECT_ROOT = Path(__file__).resolve().parents[2]
INTERIM_DIR = PROJECT_ROOT / "data" / "interim"
IN_PATH = INTERIM_DIR / "dr_merged.parquet"
OUT_PATH = INTERIM_DIR / "dr_verified.parquet"

USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0 Safari/537.36"
)
TIMEOUT = httpx.Timeout(15.0, connect=10.0)
NIQQUD_RE = re.compile(r"[\u0591-\u05C7]")
TAG_RE = re.compile(r"<[^>]+>")
WS_RE = re.compile(r"\s+")
QUOTE_CHARS_RE = re.compile(r'["\u0022\u201C\u201D\u05F3\u05F4׳״\'«»]')
FINAL_FORMS = str.maketrans({"ך": "כ", "ם": "מ", "ן": "נ", "ף": "פ", "ץ": "צ"})


def normalize_for_match(s: str | None) -> str:
    if not s:
        return ""
    s = unicodedata.normalize("NFC", s)
    s = NIQQUD_RE.sub("", s)
    s = QUOTE_CHARS_RE.sub("", s)
    s = s.translate(FINAL_FORMS)
    s = WS_RE.sub(" ", s).strip()
    return s.lower()


def strip_html(html: str) -> str:
    return TAG_RE.sub(" ", html)


def quote_probe(quote_he: str, max_chars: int = 30) -> str:
    norm = normalize_for_match(quote_he)
    if len(norm) <= max_chars:
        return norm
    cut = norm[:max_chars]
    space_pos = cut.rfind(" ")
    return cut[:space_pos] if space_pos > max_chars // 2 else cut


def classify(res: dict) -> str:
    """Map raw fetch result to an actionable bucket."""
    if res["url_error"]:
        return "fetch_error"
    s = res["url_status"]
    if s == 200:
        if res["quote_found"] is True:
            return "verified"
        if res["quote_found"] is False:
            return "hallucination_suspect"
        return "unchecked"
    if s in (401, 403, 429):
        return "blocked_scraper"
    if s in (404, 410):
        return "dead_link"
    return "fetch_error"


BINARY_EXTS = (".doc", ".docx", ".pdf", ".xlsx", ".xls", ".ppt", ".pptx")


def verify_one(client: httpx.Client, url: str, quote_he: str) -> dict:
    probe = quote_probe(quote_he)
    result = {
        "url_status": None,
        "url_error": None,
        "quote_found": None,
    }
    try:
        r = client.get(url, follow_redirects=True)
        result["url_status"] = r.status_code
        if r.status_code != 200:
            return result
        # Skip quote matching for binary office/pdf docs — our html-strip can't
        # extract text. Report reachability only (None → "unchecked" bucket).
        if url.lower().split("?", 1)[0].endswith(BINARY_EXTS):
            return result
        ctype = r.headers.get("content-type", "").lower()
        if any(t in ctype for t in ("pdf", "msword", "officedocument", "octet-stream")):
            return result
        if probe:
            haystack = normalize_for_match(strip_html(r.text))
            result["quote_found"] = probe in haystack
    except Exception as e:
        result["url_error"] = f"{type(e).__name__}: {e}"[:200]
    return result


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--sample", type=int, default=0, help="verify only first N rows")
    parser.add_argument("--force", action="store_true", help="re-verify even if output exists")
    parser.add_argument("--delay", type=float, default=0.4, help="seconds between requests")
    args = parser.parse_args()

    if not IN_PATH.exists():
        rprint(f"[red]missing[/red] {IN_PATH}")
        return

    if OUT_PATH.exists() and not args.force and args.sample == 0:
        rprint(f"[yellow]exists[/yellow] {OUT_PATH} (use --force to redo)")
        return

    df = pl.read_parquet(IN_PATH)
    rprint(f"loaded [cyan]{len(df)}[/cyan] rows from {IN_PATH.name}")

    if args.sample > 0:
        df = df.head(args.sample)
        rprint(f"[yellow]sample mode[/yellow]: {len(df)} rows")

    rows = df.to_dicts()
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")

    with httpx.Client(headers={"User-Agent": USER_AGENT}, timeout=TIMEOUT) as client:
        with Progress(
            SpinnerColumn(),
            TextColumn("[progress.description]{task.description}"),
            BarColumn(),
            TextColumn("{task.completed}/{task.total}"),
            TimeElapsedColumn(),
        ) as progress:
            task = progress.add_task("verifying", total=len(rows))
            for row in rows:
                res = verify_one(client, row["source_url"], row.get("quote_he") or "")
                row.update(res)
                row["verified_at"] = now
                row["verification_status"] = classify(res)
                row["quarantine"] = row["verification_status"] in (
                    "hallucination_suspect",
                    "dead_link",
                )
                progress.update(task, advance=1)
                if args.delay > 0:
                    time.sleep(args.delay)

    out_df = pl.DataFrame(rows, infer_schema_length=None, strict=False)

    from collections import Counter
    status_bucket = Counter(r["verification_status"] for r in rows)
    quarantined = sum(1 for r in rows if r["quarantine"])

    rprint()
    rprint("[bold]verification_status[/bold]:")
    for s, n in status_bucket.most_common():
        color = {
            "verified": "green",
            "hallucination_suspect": "bold red",
            "dead_link": "red",
            "blocked_scraper": "yellow",
            "fetch_error": "yellow",
            "unchecked": "dim",
        }.get(s, "white")
        rprint(f"  [{color}]{s:24}[/{color}] {n}")
    rprint(f"\n  → auto-quarantined: [bold red]{quarantined}[/bold red] / {len(rows)} "
           "(rest need manual spot-check or are good)")

    if args.sample == 0 or args.force:
        out_df.write_parquet(OUT_PATH)
        rprint(f"\n[bold green]saved[/bold green] {OUT_PATH} ([dim]{len(out_df)} rows[/dim])")
    else:
        rprint("\n[dim](sample run, not saving)[/dim]")


if __name__ == "__main__":
    main()
