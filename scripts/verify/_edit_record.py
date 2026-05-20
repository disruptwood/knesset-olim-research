#!/usr/bin/env python
"""Single writer for canonical Parquet files (per engine) plus an audit log.

Usage:
    python _edit_record.py confirm --engine E --task-id T
    python _edit_record.py fix --engine E --task-id T --field F --new-value V --reason '...'
    python _edit_record.py delete --engine E --task-id T --reason '...'
    python _edit_record.py rewrite-quote --engine E --task-id T --new-text T [--new-source-url U] --reason '...'
    python _edit_record.py classify-anchor --engine E --task-id T --tone X --fsu Y [--final-text T] [--final-record-id R] --reason '...'
    python _edit_record.py classify-order --engine E --task-id T --tone X --fsu Y --direction-manual D --reason '...'
    python _edit_record.py escalate --engine E --task-id T --reason '...'

Engine guard: --engine codex accepts only bill/vote/order tasks and anchors
with int(record_id[0], 16) < 8; --engine claude accepts quote tasks and
anchors with >= 8.

Idempotency: a previously applied (task_id, action, new_value_json) is a no-op.

Bill delete cascades: every vote with the same bill_id is marked
excluded_by_agent=True in votes_on_bills.parquet, the vote tasks are set
to cascade_excluded in the Codex SQLite queue, and a single audit row is
written with cascade_triggered=True.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sqlite3
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import polars as pl
from rich import print

REPO = Path(__file__).resolve().parents[2]
INTERIM = REPO / "data" / "interim"

SQLITE = {"codex": INTERIM / "verification_codex.sqlite", "claude": INTERIM / "verification_claude.sqlite"}
AUDIT = {"codex": INTERIM / "agent_fixes_log_codex.parquet", "claude": INTERIM / "agent_fixes_log_claude.parquet"}

ALLOWED_FIELDS = {
    "bill": {"tone", "fsu_specificity", "affects_olim_how", "main_initiator_person_id", "bill_status", "duplicate_of"},
    "vote": {"mk_stance_vs_olim", "vote_for_option_he", "is_keep_round"},
    "quote": {"tone", "mk_name_he", "person_id", "rendering_type", "duplicate_of"},
}
ENUM_VALUES = {
    "tone": {"pro", "against", "neutral"},
    "fsu_specificity": {"fsu_specific", "general_immigration"},
    "rendering_type": {"direct_quote", "paraphrase"},
    "mk_stance_vs_olim": {"pro", "against", "abstain"},
    "direction_manual": {"restricts", "expands", "neutral"},
}

AUDIT_SCHEMA = {
    "log_id": pl.Utf8, "engine": pl.Utf8, "task_id": pl.Utf8, "record_type": pl.Utf8, "source_id": pl.Utf8,
    "action": pl.Utf8, "field": pl.Utf8, "old_value_json": pl.Utf8, "new_value_json": pl.Utf8,
    "old_row_json": pl.Utf8, "target_parquet": pl.Utf8, "agent_reason": pl.Utf8, "agent_uuid": pl.Utf8,
    "used_codex": pl.Boolean, "cascade_triggered": pl.Boolean, "cascade_affected_count": pl.Int64,
    "applied_at": pl.Utf8, "reverted_at": pl.Utf8, "revert_reason": pl.Utf8,
}


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def atomic_write_parquet(df: pl.DataFrame, target: Path) -> None:
    """Write parquet via temp file + os.replace so partial writes never leave
    the target corrupt. Prevents the audit/canonical-corruption class of bug
    seen on claude side 2026-05-17."""
    tmp = target.with_suffix(f".tmp.{os.getpid()}")
    df.write_parquet(tmp)
    os.replace(tmp, target)


def anchor_engine(record_id: str) -> str:
    return "codex" if int(record_id[0], 16) < 8 else "claude"


def parse_task_id(task_id: str) -> tuple[str, str]:
    """task_id like 'bill:2196875' / 'vote:39255:30058' / 'quote:abc' / 'anchor:<rid>' / 'order:<oid>'."""
    record_type, _, source_id = task_id.partition(":")
    if record_type not in {"bill", "vote", "quote", "anchor", "order"} or not source_id:
        raise ValueError(f"bad task_id format: {task_id}")
    return record_type, source_id


def assert_engine_owns(engine: str, record_type: str, source_id: str) -> None:
    expected: str
    if record_type in {"bill", "vote", "order"}:
        expected = "codex"
    elif record_type == "quote":
        expected = "claude"
    elif record_type == "anchor":
        expected = anchor_engine(source_id)
    else:
        raise ValueError(f"unknown record_type {record_type}")
    if expected != engine:
        raise SystemExit(f"[red]engine guard[/red]: task {record_type}:{source_id} belongs to '{expected}', got --engine {engine}")


def target_parquet_for(engine: str, record_type: str) -> Path:
    if record_type == "bill":
        return INTERIM / "bills_classified.parquet"
    if record_type == "vote":
        return INTERIM / "votes_on_bills.parquet"
    if record_type == "quote":
        return INTERIM / "quotes_combined.parquet"
    if record_type in {"anchor", "order"}:
        return INTERIM / f"classified_{engine}.parquet"
    raise ValueError(record_type)


def primary_key_for(record_type: str) -> tuple[str, ...]:
    return {
        "bill": ("bill_id",),
        "vote": ("vote_id", "person_id"),
        "quote": ("_dedup_key",),
        "anchor": ("record_id",),
        "order": ("record_id",),
    }[record_type]


def find_row_index(df: pl.DataFrame, record_type: str, source_id: str) -> int | None:
    pk = primary_key_for(record_type)
    if len(pk) == 1:
        col = pk[0]
        if col not in df.columns:
            return None
        idx = df.with_row_count("_i").filter(pl.col(col).cast(pl.Utf8) == source_id).select("_i").to_series().to_list()
    else:
        vid, pid = source_id.split(":", 1)
        if not all(c in df.columns for c in pk):
            return None
        idx = (
            df.with_row_count("_i")
            .filter((pl.col(pk[0]).cast(pl.Utf8) == vid) & (pl.col(pk[1]).cast(pl.Utf8) == pid))
            .select("_i").to_series().to_list()
        )
    return idx[0] if idx else None


def read_audit(engine: str) -> pl.DataFrame:
    p = AUDIT[engine]
    if not p.exists():
        return pl.DataFrame(schema=AUDIT_SCHEMA)
    return pl.read_parquet(p)


def append_audit(engine: str, row: dict) -> None:
    df = read_audit(engine)
    new = pl.DataFrame([row], schema=AUDIT_SCHEMA)
    out = pl.concat([df, new], how="vertical_relaxed") if df.height else new
    atomic_write_parquet(out, AUDIT[engine])


def is_idempotent_dup(engine: str, task_id: str, action: str, new_value_json: str) -> bool:
    df = read_audit(engine)
    if df.is_empty():
        return False
    hits = df.filter(
        (pl.col("task_id") == task_id) &
        (pl.col("action") == action) &
        (pl.col("new_value_json") == new_value_json) &
        (pl.col("reverted_at").is_null())
    )
    return hits.height > 0


def update_task_status(engine: str, task_id: str, final_action: str) -> None:
    con = sqlite3.connect(SQLITE[engine])
    con.execute(
        "UPDATE tasks SET status='done', final_action=?, completed_at=? WHERE task_id=?",
        (final_action, now_iso(), task_id),
    )
    con.commit()
    con.close()


def cascade_bill_votes(bill_id: str, agent_uuid: str, reason: str) -> int:
    """Mark all votes of bill_id excluded in votes_on_bills + cascade_excluded in codex sqlite."""
    votes_p = INTERIM / "votes_on_bills.parquet"
    if not votes_p.exists():
        return 0
    v = pl.read_parquet(votes_p)
    if "excluded_by_agent" not in v.columns:
        v = v.with_columns(pl.lit(False).alias("excluded_by_agent"))
    mask = pl.col("bill_id").cast(pl.Utf8) == bill_id
    n = v.filter(mask).height
    v = v.with_columns(pl.when(mask).then(pl.lit(True)).otherwise(pl.col("excluded_by_agent")).alias("excluded_by_agent"))
    atomic_write_parquet(v, votes_p)

    con = sqlite3.connect(SQLITE["codex"])
    con.execute(
        "UPDATE tasks SET status='cascade_excluded', final_action='cascade_excluded_via_bill_delete', completed_at=? "
        "WHERE bill_id=? AND record_type='vote'",
        (now_iso(), bill_id),
    )
    con.commit()
    con.close()
    return n


def ensure_column(df: pl.DataFrame, col: str, default) -> pl.DataFrame:
    if col not in df.columns:
        return df.with_columns(pl.lit(default).alias(col))
    return df


def mutate_canonical(engine: str, record_type: str, source_id: str, mutator) -> tuple[Path, dict]:
    """Read target parquet, find row, snapshot old, apply mutator, write back. Returns (path, old_row_dict)."""
    p = target_parquet_for(engine, record_type)
    if not p.exists():
        if record_type in {"anchor", "order"}:
            schema = {
                "record_id": pl.Utf8, "record_type": pl.Utf8, "tone": pl.Utf8, "fsu_specificity": pl.Utf8,
                "direction_manual": pl.Utf8, "affects_olim_how": pl.Utf8, "final_text": pl.Utf8,
                "final_record_id": pl.Utf8, "excluded_by_agent": pl.Boolean, "classifier_engine": pl.Utf8,
                "classified_at": pl.Utf8,
            }
            atomic_write_parquet(pl.DataFrame(schema=schema), p)
        else:
            raise SystemExit(f"target parquet {p} missing and not auto-creatable for record_type={record_type}")
    df = pl.read_parquet(p)
    idx = find_row_index(df, record_type, source_id)
    old_row: dict = {}
    if idx is not None:
        old_row = df.row(idx, named=True)
    df, old_row = mutator(df, idx, old_row)
    atomic_write_parquet(df, p)
    return p, old_row


def cmd_confirm(args) -> None:
    record_type, source_id = parse_task_id(args.task_id)
    assert_engine_owns(args.engine, record_type, source_id)
    new_val = json.dumps({"confirmed": True})
    if is_idempotent_dup(args.engine, args.task_id, "confirm", new_val):
        print(f"[yellow]idempotent[/yellow]: {args.task_id} already confirmed")
        return
    applied = now_iso()
    log_id = hashlib.sha1(f"{args.task_id}|confirm|{applied}|{args.engine}".encode()).hexdigest()
    append_audit(args.engine, {
        "log_id": log_id, "engine": args.engine, "task_id": args.task_id, "record_type": record_type,
        "source_id": source_id, "action": "confirm", "field": None, "old_value_json": None,
        "new_value_json": new_val, "old_row_json": None,
        "target_parquet": target_parquet_for(args.engine, record_type).name,
        "agent_reason": args.reason or "", "agent_uuid": args.agent_uuid, "used_codex": False,
        "cascade_triggered": False, "cascade_affected_count": 0,
        "applied_at": applied, "reverted_at": None, "revert_reason": None,
    })
    update_task_status(args.engine, args.task_id, "confirm")
    print(f"[green]confirmed[/green] {args.task_id}")


def cmd_fix(args) -> None:
    record_type, source_id = parse_task_id(args.task_id)
    assert_engine_owns(args.engine, record_type, source_id)
    allowed = ALLOWED_FIELDS.get(record_type, set())
    if args.field not in allowed:
        raise SystemExit(f"field '{args.field}' not allowed for {record_type}; allowed: {sorted(allowed)}")
    if args.field in ENUM_VALUES and args.new_value not in ENUM_VALUES[args.field]:
        raise SystemExit(f"invalid value '{args.new_value}' for {args.field}; allowed: {sorted(ENUM_VALUES[args.field])}")
    new_val = json.dumps(args.new_value)
    if is_idempotent_dup(args.engine, args.task_id, "fix:" + args.field, new_val):
        print(f"[yellow]idempotent[/yellow]: {args.task_id} field={args.field} already set")
        return

    captured_old: dict[str, object] = {}

    def mutator(df, idx, old_row):
        if idx is None:
            raise SystemExit(f"row not found: {record_type} source_id={source_id}")
        captured_old["old_value"] = old_row.get(args.field)
        captured_old["old_row"] = old_row
        df_new = df.with_columns(
            pl.when(pl.arange(0, df.height) == idx)
            .then(pl.lit(args.new_value))
            .otherwise(pl.col(args.field))
            .alias(args.field)
        )
        return df_new, old_row

    p, old_row = mutate_canonical(args.engine, record_type, source_id, mutator)
    applied = now_iso()
    log_id = hashlib.sha1(f"{args.task_id}|fix:{args.field}|{applied}|{args.engine}".encode()).hexdigest()
    append_audit(args.engine, {
        "log_id": log_id, "engine": args.engine, "task_id": args.task_id, "record_type": record_type,
        "source_id": source_id, "action": "fix", "field": args.field,
        "old_value_json": json.dumps(captured_old.get("old_value"), default=str),
        "new_value_json": new_val,
        "old_row_json": json.dumps(captured_old.get("old_row", {}), default=str),
        "target_parquet": p.name, "agent_reason": args.reason or "", "agent_uuid": args.agent_uuid,
        "used_codex": False, "cascade_triggered": False, "cascade_affected_count": 0,
        "applied_at": applied, "reverted_at": None, "revert_reason": None,
    })
    update_task_status(args.engine, args.task_id, "fix")
    print(f"[green]fixed[/green] {args.task_id}.{args.field} → {args.new_value}")


def cmd_delete(args) -> None:
    record_type, source_id = parse_task_id(args.task_id)
    assert_engine_owns(args.engine, record_type, source_id)
    new_val = json.dumps({"excluded_by_agent": True})
    if is_idempotent_dup(args.engine, args.task_id, "delete", new_val):
        print(f"[yellow]idempotent[/yellow]: {args.task_id} already deleted")
        return

    captured_old: dict[str, object] = {}
    cascade_n = 0

    def mutator(df, idx, old_row):
        df = ensure_column(df, "excluded_by_agent", False)
        if idx is None:
            print(f"[yellow]warn[/yellow]: row not found in canonical; marking task only", file=sys.stderr)
            return df, {}
        captured_old["old_row"] = old_row
        df_new = df.with_columns(
            pl.when(pl.arange(0, df.height) == idx)
            .then(pl.lit(True))
            .otherwise(pl.col("excluded_by_agent"))
            .alias("excluded_by_agent")
        )
        return df_new, old_row

    p, old_row = mutate_canonical(args.engine, record_type, source_id, mutator)

    if record_type == "bill":
        cascade_n = cascade_bill_votes(source_id, args.agent_uuid, args.reason or "")

    applied = now_iso()
    log_id = hashlib.sha1(f"{args.task_id}|delete|{applied}|{args.engine}".encode()).hexdigest()
    append_audit(args.engine, {
        "log_id": log_id, "engine": args.engine, "task_id": args.task_id, "record_type": record_type,
        "source_id": source_id, "action": "delete", "field": None,
        "old_value_json": json.dumps({"excluded_by_agent": False}),
        "new_value_json": new_val,
        "old_row_json": json.dumps(captured_old.get("old_row", {}), default=str),
        "target_parquet": p.name, "agent_reason": args.reason or "", "agent_uuid": args.agent_uuid,
        "used_codex": False, "cascade_triggered": cascade_n > 0, "cascade_affected_count": cascade_n,
        "applied_at": applied, "reverted_at": None, "revert_reason": None,
    })
    update_task_status(args.engine, args.task_id, "delete")
    msg = f"[red]deleted[/red] {args.task_id}"
    if cascade_n:
        msg += f" (cascade: {cascade_n} votes excluded)"
    print(msg)


def cmd_rewrite_quote(args) -> None:
    record_type, source_id = parse_task_id(args.task_id)
    if record_type != "quote":
        raise SystemExit(f"rewrite-quote only for record_type=quote, got {record_type}")
    assert_engine_owns(args.engine, record_type, source_id)
    payload = {"new_text": args.new_text, "new_source_url": args.new_source_url}
    new_val = json.dumps(payload, ensure_ascii=False)
    if is_idempotent_dup(args.engine, args.task_id, "rewrite-quote", new_val):
        print(f"[yellow]idempotent[/yellow]: {args.task_id} already rewritten with same text")
        return

    captured: dict[str, object] = {}

    def mutator(df, idx, old_row):
        if idx is None:
            raise SystemExit(f"quote row not found: {source_id}")
        captured["old_row"] = old_row
        captured["old_text"] = old_row.get("quote_he")
        df_new = df.with_columns(
            pl.when(pl.arange(0, df.height) == idx)
            .then(pl.lit(args.new_text))
            .otherwise(pl.col("quote_he"))
            .alias("quote_he")
        )
        if args.new_source_url and "source_url" in df.columns:
            df_new = df_new.with_columns(
                pl.when(pl.arange(0, df.height) == idx)
                .then(pl.lit(args.new_source_url))
                .otherwise(pl.col("source_url"))
                .alias("source_url")
            )
        return df_new, old_row

    p, _ = mutate_canonical(args.engine, record_type, source_id, mutator)
    applied = now_iso()
    log_id = hashlib.sha1(f"{args.task_id}|rewrite-quote|{applied}|{args.engine}".encode()).hexdigest()
    append_audit(args.engine, {
        "log_id": log_id, "engine": args.engine, "task_id": args.task_id, "record_type": record_type,
        "source_id": source_id, "action": "rewrite-quote", "field": "quote_he",
        "old_value_json": json.dumps(captured.get("old_text"), ensure_ascii=False),
        "new_value_json": new_val,
        "old_row_json": json.dumps(captured.get("old_row", {}), default=str, ensure_ascii=False),
        "target_parquet": p.name, "agent_reason": args.reason or "", "agent_uuid": args.agent_uuid,
        "used_codex": False, "cascade_triggered": False, "cascade_affected_count": 0,
        "applied_at": applied, "reverted_at": None, "revert_reason": None,
    })
    update_task_status(args.engine, args.task_id, "rewrite-quote")
    print(f"[green]rewrote[/green] {args.task_id}")


def cmd_classify_anchor(args) -> None:
    record_type, source_id = parse_task_id(args.task_id)
    if record_type != "anchor":
        raise SystemExit(f"classify-anchor only for record_type=anchor, got {record_type}")
    assert_engine_owns(args.engine, record_type, source_id)
    if args.tone not in ENUM_VALUES["tone"]:
        raise SystemExit(f"bad tone: {args.tone}")
    if args.fsu not in ENUM_VALUES["fsu_specificity"]:
        raise SystemExit(f"bad fsu: {args.fsu}")
    payload = {"tone": args.tone, "fsu_specificity": args.fsu, "final_text": args.final_text, "final_record_id": args.final_record_id}
    new_val = json.dumps(payload, ensure_ascii=False)
    if is_idempotent_dup(args.engine, args.task_id, "classify-anchor", new_val):
        print(f"[yellow]idempotent[/yellow]: {args.task_id} already classified with same payload")
        return

    p = target_parquet_for(args.engine, record_type)
    if p.exists():
        df = pl.read_parquet(p)
    else:
        df = pl.DataFrame(schema={
            "record_id": pl.Utf8, "record_type": pl.Utf8, "tone": pl.Utf8, "fsu_specificity": pl.Utf8,
            "direction_manual": pl.Utf8, "affects_olim_how": pl.Utf8, "final_text": pl.Utf8,
            "final_record_id": pl.Utf8, "excluded_by_agent": pl.Boolean, "classifier_engine": pl.Utf8,
            "classified_at": pl.Utf8,
        })

    existing_idx = find_row_index(df, "anchor", source_id)
    applied = now_iso()
    new_row = {
        "record_id": source_id, "record_type": "anchor", "tone": args.tone, "fsu_specificity": args.fsu,
        "direction_manual": None, "affects_olim_how": None,
        "final_text": args.final_text, "final_record_id": args.final_record_id,
        "excluded_by_agent": False, "classifier_engine": args.engine, "classified_at": applied,
    }
    if existing_idx is None:
        df = pl.concat([df, pl.DataFrame([new_row], schema=df.schema)], how="vertical_relaxed")
    else:
        # replace row
        df = df.with_row_count("_i").with_columns([
            pl.when(pl.col("_i") == existing_idx).then(pl.lit(v)).otherwise(pl.col(k)).alias(k)
            for k, v in new_row.items() if k in df.columns
        ]).drop("_i")
    atomic_write_parquet(df, p)

    log_id = hashlib.sha1(f"{args.task_id}|classify-anchor|{applied}|{args.engine}".encode()).hexdigest()
    append_audit(args.engine, {
        "log_id": log_id, "engine": args.engine, "task_id": args.task_id, "record_type": record_type,
        "source_id": source_id, "action": "classify-anchor", "field": None, "old_value_json": None,
        "new_value_json": new_val, "old_row_json": None,
        "target_parquet": p.name, "agent_reason": args.reason or "", "agent_uuid": args.agent_uuid,
        "used_codex": False, "cascade_triggered": False, "cascade_affected_count": 0,
        "applied_at": applied, "reverted_at": None, "revert_reason": None,
    })
    update_task_status(args.engine, args.task_id, "classify-anchor")
    print(f"[green]classified anchor[/green] {args.task_id} tone={args.tone} fsu={args.fsu}")


def cmd_classify_order(args) -> None:
    record_type, source_id = parse_task_id(args.task_id)
    if record_type != "order":
        raise SystemExit(f"classify-order only for record_type=order, got {record_type}")
    assert_engine_owns(args.engine, record_type, source_id)
    if args.tone not in ENUM_VALUES["tone"]:
        raise SystemExit(f"bad tone: {args.tone}")
    if args.fsu not in ENUM_VALUES["fsu_specificity"]:
        raise SystemExit(f"bad fsu: {args.fsu}")
    if args.direction_manual not in ENUM_VALUES["direction_manual"]:
        raise SystemExit(f"bad direction-manual: {args.direction_manual}")
    payload = {"tone": args.tone, "fsu_specificity": args.fsu, "direction_manual": args.direction_manual}
    new_val = json.dumps(payload, ensure_ascii=False)
    if is_idempotent_dup(args.engine, args.task_id, "classify-order", new_val):
        print(f"[yellow]idempotent[/yellow]: {args.task_id} already classified")
        return
    # same shape as anchor but with direction_manual
    p = target_parquet_for(args.engine, "order")
    # delegate to a simple append for now
    applied = now_iso()
    if p.exists():
        df = pl.read_parquet(p)
    else:
        df = pl.DataFrame(schema={
            "record_id": pl.Utf8, "record_type": pl.Utf8, "tone": pl.Utf8, "fsu_specificity": pl.Utf8,
            "direction_manual": pl.Utf8, "affects_olim_how": pl.Utf8, "final_text": pl.Utf8,
            "final_record_id": pl.Utf8, "excluded_by_agent": pl.Boolean, "classifier_engine": pl.Utf8,
            "classified_at": pl.Utf8,
        })
    new_row = {
        "record_id": source_id, "record_type": "order", "tone": args.tone, "fsu_specificity": args.fsu,
        "direction_manual": args.direction_manual, "affects_olim_how": None, "final_text": None,
        "final_record_id": None, "excluded_by_agent": False, "classifier_engine": args.engine,
        "classified_at": applied,
    }
    df = pl.concat([df, pl.DataFrame([new_row], schema=df.schema)], how="vertical_relaxed")
    atomic_write_parquet(df, p)
    log_id = hashlib.sha1(f"{args.task_id}|classify-order|{applied}|{args.engine}".encode()).hexdigest()
    append_audit(args.engine, {
        "log_id": log_id, "engine": args.engine, "task_id": args.task_id, "record_type": record_type,
        "source_id": source_id, "action": "classify-order", "field": None, "old_value_json": None,
        "new_value_json": new_val, "old_row_json": None,
        "target_parquet": p.name, "agent_reason": args.reason or "", "agent_uuid": args.agent_uuid,
        "used_codex": False, "cascade_triggered": False, "cascade_affected_count": 0,
        "applied_at": applied, "reverted_at": None, "revert_reason": None,
    })
    update_task_status(args.engine, args.task_id, "classify-order")
    print(f"[green]classified order[/green] {args.task_id}")


def cmd_escalate(args) -> None:
    record_type, source_id = parse_task_id(args.task_id)
    assert_engine_owns(args.engine, record_type, source_id)
    applied = now_iso()
    log_id = hashlib.sha1(f"{args.task_id}|escalate|{applied}|{args.engine}".encode()).hexdigest()
    append_audit(args.engine, {
        "log_id": log_id, "engine": args.engine, "task_id": args.task_id, "record_type": record_type,
        "source_id": source_id, "action": "escalate", "field": None, "old_value_json": None,
        "new_value_json": json.dumps({"escalated": True}), "old_row_json": None,
        "target_parquet": target_parquet_for(args.engine, record_type).name,
        "agent_reason": args.reason or "", "agent_uuid": args.agent_uuid, "used_codex": False,
        "cascade_triggered": False, "cascade_affected_count": 0,
        "applied_at": applied, "reverted_at": None, "revert_reason": None,
    })
    con = sqlite3.connect(SQLITE[args.engine])
    con.execute("UPDATE tasks SET status='escalated', final_action='escalate', completed_at=? WHERE task_id=?",
                (applied, args.task_id))
    con.commit()
    con.close()
    print(f"[magenta]escalated[/magenta] {args.task_id}")


def main() -> None:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="action", required=True)

    def add_common(p):
        p.add_argument("--engine", required=True, choices=["codex", "claude"])
        p.add_argument("--task-id", required=True)
        p.add_argument("--reason", default="")
        p.add_argument("--agent-uuid", default=os.environ.get("AGENT_UUID", f"manual-{int(time.time())}"))

    p_confirm = sub.add_parser("confirm"); add_common(p_confirm); p_confirm.set_defaults(func=cmd_confirm)

    p_fix = sub.add_parser("fix"); add_common(p_fix)
    p_fix.add_argument("--field", required=True)
    p_fix.add_argument("--new-value", required=True)
    p_fix.set_defaults(func=cmd_fix)

    p_del = sub.add_parser("delete"); add_common(p_del); p_del.set_defaults(func=cmd_delete)

    p_rq = sub.add_parser("rewrite-quote"); add_common(p_rq)
    p_rq.add_argument("--new-text", required=True)
    p_rq.add_argument("--new-source-url", default=None)
    p_rq.set_defaults(func=cmd_rewrite_quote)

    p_ca = sub.add_parser("classify-anchor"); add_common(p_ca)
    p_ca.add_argument("--tone", required=True)
    p_ca.add_argument("--fsu", required=True)
    p_ca.add_argument("--final-text", default=None)
    p_ca.add_argument("--final-record-id", default=None)
    p_ca.set_defaults(func=cmd_classify_anchor)

    p_co = sub.add_parser("classify-order"); add_common(p_co)
    p_co.add_argument("--tone", required=True)
    p_co.add_argument("--fsu", required=True)
    p_co.add_argument("--direction-manual", required=True)
    p_co.set_defaults(func=cmd_classify_order)

    p_es = sub.add_parser("escalate"); add_common(p_es); p_es.set_defaults(func=cmd_escalate)

    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
