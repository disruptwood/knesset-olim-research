#!/usr/bin/env python
"""Filter agent_fixes_log_*.parquet by time, action, or record_type.

Without --engine, both audit logs are concatenated.

Usage:
    python _show_recent_fixes.py --since '1 hour ago'
    python _show_recent_fixes.py --engine codex --action delete
    python _show_recent_fixes.py --since '2026-05-17T00:00:00Z' --record-type bill
"""

from __future__ import annotations

import argparse
import subprocess
from pathlib import Path

import polars as pl

REPO = Path(__file__).resolve().parents[2]
INTERIM = REPO / "data" / "interim"


def parse_since(s: str) -> str:
    """Accept ISO 8601 or human '1 hour ago' via `date -d` if available."""
    if "T" in s and s.endswith("Z"):
        return s
    # try gnu date / bsd date
    try:
        out = subprocess.check_output(["date", "-u", "-v-1H", "+%Y-%m-%dT%H:%M:%SZ"] if "ago" in s else ["date", "-u", "-d", s, "+%Y-%m-%dT%H:%M:%SZ"], text=True).strip()
        return out
    except Exception:
        # fallback: interpret '1 hour ago' simply
        import datetime as _dt
        if "hour" in s:
            n = int(s.split()[0])
            return (_dt.datetime.now(_dt.timezone.utc) - _dt.timedelta(hours=n)).strftime("%Y-%m-%dT%H:%M:%SZ")
        if "day" in s:
            n = int(s.split()[0])
            return (_dt.datetime.now(_dt.timezone.utc) - _dt.timedelta(days=n)).strftime("%Y-%m-%dT%H:%M:%SZ")
        return s


def load(engine: str | None) -> pl.DataFrame:
    engines = [engine] if engine else ["codex", "claude"]
    dfs = []
    for e in engines:
        p = INTERIM / f"agent_fixes_log_{e}.parquet"
        if p.exists():
            dfs.append(pl.read_parquet(p))
    if not dfs:
        return pl.DataFrame()
    return pl.concat(dfs, how="vertical_relaxed")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--engine", default=None, choices=["codex", "claude"])
    parser.add_argument("--since", default=None)
    parser.add_argument("--action", default=None)
    parser.add_argument("--record-type", default=None)
    parser.add_argument("--task-id", default=None)
    parser.add_argument("--limit", type=int, default=50)
    args = parser.parse_args()

    df = load(args.engine)
    if df.is_empty():
        print("(no audit logs yet)")
        return

    if args.since:
        cutoff = parse_since(args.since)
        df = df.filter(pl.col("applied_at") >= cutoff)
    if args.action:
        df = df.filter(pl.col("action") == args.action)
    if args.record_type:
        df = df.filter(pl.col("record_type") == args.record_type)
    if args.task_id:
        df = df.filter(pl.col("task_id") == args.task_id)

    df = df.sort("applied_at", descending=True).head(args.limit)
    if df.is_empty():
        print("(no matches)")
        return

    print(f"=== {df.height} fixes ===")
    for r in df.iter_rows(named=True):
        engine = r.get("engine") or "?"
        action = r["action"]
        if r.get("field"):
            action = f"{action}:{r['field']}"
        cascade = f" cascade={r['cascade_affected_count']}" if r.get("cascade_triggered") else ""
        print(f"[{r['applied_at']}] {engine:6s} {action:25s} {r['task_id']:40s}{cascade}")
        if r.get("agent_reason"):
            print(f"        reason: {r['agent_reason']}")
        if r.get("old_value_json") and r.get("new_value_json"):
            print(f"        {r['old_value_json']} → {r['new_value_json']}")
    print()
    print(f"by action:")
    for row in df.group_by("action").len().sort("len", descending=True).iter_rows(named=True):
        print(f"  {row['action']:25s} {row['len']}")


if __name__ == "__main__":
    main()
