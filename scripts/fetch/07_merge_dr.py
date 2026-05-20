#!/usr/bin/env python3
"""Merge Deep Research JSONL outputs (gpt/claude/gemini) into a single parquet.

Input:  data/raw/dr_{source}_{date}.jsonl  (one JSON per line)
Output: data/interim/dr_merged.parquet

Dedup key: sha1(normalize(mk_name_he) + date[:7] + quote_he[:200]).
No fuzzy match yet — add rapidfuzz pass later if dups slip through.
"""
from __future__ import annotations

import hashlib
import json
import unicodedata
from collections import Counter
from pathlib import Path

import polars as pl
import regex as re
from rich import print as rprint
from rich.table import Table

PROJECT_ROOT = Path(__file__).resolve().parents[2]
RAW_DIR = PROJECT_ROOT / "data" / "raw"
INTERIM_DIR = PROJECT_ROOT / "data" / "interim"

SOURCES = {
    "chatgpt": "dr_chatgpt_2026-04-19.jsonl",
    "claude": "dr_claude_2026-04-19.jsonl",
    "gemini": "dr_gemini_2026-04-19.jsonl",
}

NIQQUD_RE = re.compile(r"[\u0591-\u05C7]")
FINAL_FORMS = str.maketrans({"ך": "כ", "ם": "מ", "ן": "נ", "ף": "פ", "ץ": "צ"})


def normalize_he(s: str | None) -> str:
    if not s:
        return ""
    s = unicodedata.normalize("NFC", s)
    s = NIQQUD_RE.sub("", s)
    s = s.translate(FINAL_FORMS)
    s = re.sub(r'["\u0022\u05F3\u05F4׳״\']', "", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s.lower()


def dedup_key(rec: dict) -> str:
    mk = normalize_he(rec.get("mk_name_he"))
    date = (rec.get("date") or "")[:7]
    quote = normalize_he(rec.get("quote_he") or rec.get("quote_ru"))[:200]
    return hashlib.sha1(f"{mk}|{date}|{quote}".encode()).hexdigest()


def load_source(name: str, path: Path) -> list[dict]:
    if not path.exists():
        rprint(f"  [yellow]skip[/yellow] {name}: [dim]{path.name} not found[/dim]")
        return []
    records = []
    for i, line in enumerate(path.open(encoding="utf-8"), 1):
        line = line.strip()
        if not line:
            continue
        try:
            rec = json.loads(line)
        except json.JSONDecodeError as e:
            rprint(f"  [red]parse error[/red] {name}:{i} — {e}")
            continue
        rec["_source_dr"] = name
        records.append(rec)
    return records


def main() -> None:
    INTERIM_DIR.mkdir(parents=True, exist_ok=True)

    rprint("[bold cyan]loading sources[/bold cyan]")
    all_records: list[dict] = []
    per_source: dict[str, int] = {}
    for name, fname in SOURCES.items():
        recs = load_source(name, RAW_DIR / fname)
        per_source[name] = len(recs)
        rprint(f"  [cyan]{name}[/cyan]: {len(recs)} records")
        all_records.extend(recs)

    if not all_records:
        rprint("[red]nothing loaded, abort[/red]")
        return

    rprint("\n[bold cyan]deduplicating[/bold cyan]")
    seen: dict[str, dict] = {}
    for rec in all_records:
        k = dedup_key(rec)
        if k in seen:
            if rec["_source_dr"] not in seen[k]["_dup_sources"]:
                seen[k]["_dup_sources"].append(rec["_source_dr"])
        else:
            rec["_dup_sources"] = [rec["_source_dr"]]
            rec["_dedup_key"] = k
            seen[k] = rec

    merged = list(seen.values())
    rprint(f"  {len(all_records)} → [green]{len(merged)} unique[/green] "
           f"({len(all_records) - len(merged)} dups collapsed)")

    cross_val = sum(1 for r in merged if len(r["_dup_sources"]) >= 2)
    rprint(f"  [green]{cross_val}[/green] records confirmed by ≥2 sources")

    missing_url = sum(1 for r in merged if not r.get("source_url"))
    missing_date = sum(1 for r in merged if not r.get("date"))
    missing_quote = sum(1 for r in merged if not (r.get("quote_he") or r.get("quote_ru")))
    if missing_url or missing_date or missing_quote:
        rprint(f"  [yellow]missing url={missing_url} date={missing_date} "
               f"quote={missing_quote}[/yellow]")

    rprint("\n[bold cyan]coverage[/bold cyan]")
    mk_counter = Counter(r.get("mk_name_he", "???") for r in merged)
    topic_counter = Counter(
        f"{r.get('topic_category', '?')}/{r.get('topic_subtopic', '?')}" for r in merged
    )
    tone_counter = Counter(r.get("tone", "?") for r in merged)
    outlet_counter = Counter(r.get("outlet", "?") for r in merged)

    rprint(f"  unique MKs: [bold]{len(mk_counter)}[/bold]")
    rprint(f"  unique topic/subtopic pairs: [bold]{len(topic_counter)}[/bold]")

    t = Table(title="Top 10 MKs", show_header=True)
    t.add_column("MK", overflow="fold")
    t.add_column("Records", justify="right")
    for mk, n in mk_counter.most_common(10):
        t.add_row(mk, str(n))
    rprint(t)

    t = Table(title="Topic distribution")
    t.add_column("topic/subtopic", overflow="fold")
    t.add_column("n", justify="right")
    for topic, n in topic_counter.most_common(15):
        t.add_row(topic, str(n))
    rprint(t)

    t = Table(title="Tone")
    t.add_column("tone")
    t.add_column("n", justify="right")
    for tone, n in tone_counter.most_common():
        t.add_row(str(tone), str(n))
    rprint(t)

    t = Table(title="Top outlets")
    t.add_column("outlet", overflow="fold")
    t.add_column("n", justify="right")
    for outlet, n in outlet_counter.most_common(10):
        t.add_row(str(outlet), str(n))
    rprint(t)

    for rec in merged:
        rec["_dup_sources"] = ",".join(sorted(rec["_dup_sources"]))

    df = pl.DataFrame(merged, infer_schema_length=None, strict=False)
    out = INTERIM_DIR / "dr_merged.parquet"
    df.write_parquet(out)
    rprint(f"\n[bold green]saved[/bold green] {out} "
           f"([dim]{len(merged)} rows, {len(df.columns)} cols[/dim])")


if __name__ == "__main__":
    main()
