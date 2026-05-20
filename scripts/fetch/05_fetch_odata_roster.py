"""Fetch K25 MK roster from ODATA (KNS_Person + KNS_PersonToPosition).

Stage 4.3. Pre-req: scripts/fetch/05a_roster_hello.py confirmed field shapes.
See schemas/raw_roster.md for contract and mapping of PositionID → category.

Flow:
  1. Paginate KNS_PersonToPosition?$filter=KnessetNum eq 25 — all ~542 position
     rows for K25. Cache raw per page.
  2. Derive the set of K25 MKs = distinct PersonID with PositionID in (43, 61).
  3. For each such PersonID, GET KNS_Person (for name, gender, email).
  4. Aggregate positions per PersonID:
       - factions_history (PositionID=54)
       - current_faction_* (the 54-row with FinishDate IS NULL or latest)
       - minister_roles (39,40,57,59,70,45,50,65,31,51)
       - committee_roles (41,42,66,67)
       - k25_start/end_date (min/max on PositionID in 43,61)
  5. Write data/raw/roster.parquet.

All raw JSON responses cached in data/raw/odata_cache/<sha1(url)>.json.
Idempotent: skip if out exists unless --force.
"""
from __future__ import annotations

import sys
from datetime import date
from pathlib import Path

import polars as pl
import yaml
from rich import print as rprint

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from scripts.helpers._odata import odata_get, odata_get_all, parse_odata_date, now_ingested_at  # noqa: E402
CFG = yaml.safe_load(open(ROOT / "configs" / "pipeline.yaml"))
KNESSET_NUM = CFG["knesset"]["number"]

CACHE_DIR = ROOT / CFG["paths"]["raw"] / "odata_cache"
OUT_PATH = ROOT / CFG["paths"]["raw"] / "roster.parquet"
CACHE_DIR.mkdir(parents=True, exist_ok=True)

MK_POSITIONS = {43, 61}  # חבר/ת הכנסת
FACTION_POSITION = 54     # חבר/ת סיעה
MINISTER_POSITIONS = {39, 40, 57, 59, 70, 45, 50, 65, 31, 51}
COMMITTEE_POSITIONS = {41, 42, 66, 67}


def _gender(desc: str | None) -> str | None:
    if desc == "זכר":
        return "M"
    if desc == "נקבה":
        return "F"
    return None


def _latest_or_active(positions: list[dict]) -> dict | None:
    """Pick the position row with FinishDate IS NULL first, else max StartDate."""
    if not positions:
        return None
    active = [p for p in positions if parse_odata_date(p.get("FinishDate")) is None]
    pool = active or positions
    return max(pool, key=lambda p: parse_odata_date(p.get("StartDate")) or date.min)


def main() -> None:
    force = "--force" in sys.argv
    if OUT_PATH.exists() and not force:
        rprint(f"[yellow]skip[/yellow] {OUT_PATH} already exists. Use --force to rebuild.")
        return

    rprint(f"[bold cyan]Fetch K{KNESSET_NUM} roster from ODATA[/bold cyan]")

    # 1. All K25 position rows.
    positions = odata_get_all(
        "KNS_PersonToPosition",
        {"$filter": f"KnessetNum eq {KNESSET_NUM}", "$orderby": "PersonID,StartDate"},
        CACHE_DIR,
    )
    rprint(f"  K{KNESSET_NUM} position rows: {len(positions)}")

    # 2. Distinct PersonIDs with MK position (43/61) — these are the K25 members.
    k25_person_ids: set[int] = set()
    by_person: dict[int, list[dict]] = {}
    for row in positions:
        pid = row.get("PersonID")
        if pid is None:
            continue
        pid = int(pid)
        by_person.setdefault(pid, []).append(row)
        if row.get("PositionID") in MK_POSITIONS:
            k25_person_ids.add(pid)

    rprint(f"  distinct K{KNESSET_NUM} MKs (PositionID in 43/61): {len(k25_person_ids)}")

    # 3. Fetch KNS_Person for each.
    rprint("[bold cyan]Fetching KNS_Person[/bold cyan]")
    persons: dict[int, dict] = {}
    for i, pid in enumerate(sorted(k25_person_ids), start=1):
        data = odata_get("KNS_Person", {"$filter": f"PersonID eq {pid}", "$format": "json"}, CACHE_DIR)
        rows = data.get("value", [])
        if rows:
            persons[pid] = rows[0]
        if i % 25 == 0:
            rprint(f"  {i}/{len(k25_person_ids)}")
    missing = k25_person_ids - persons.keys()
    if missing:
        rprint(f"  [red]MKs missing from KNS_Person: {len(missing)} — {sorted(missing)[:5]}…[/red]")

    # 4. Aggregate.
    pull_date = date.today().isoformat()
    ingested_at = now_ingested_at()
    source_version = f"odata:{pull_date}"

    rows: list[dict] = []
    for pid in sorted(k25_person_ids):
        person = persons.get(pid, {})
        pos_rows = by_person.get(pid, [])

        mk_pos = [p for p in pos_rows if p.get("PositionID") in MK_POSITIONS]
        faction_pos = [p for p in pos_rows if p.get("PositionID") == FACTION_POSITION]
        minister_pos = [p for p in pos_rows if p.get("PositionID") in MINISTER_POSITIONS]
        committee_pos = [p for p in pos_rows if p.get("PositionID") in COMMITTEE_POSITIONS]

        mk_starts = [parse_odata_date(p.get("StartDate")) for p in mk_pos]
        mk_starts = [d for d in mk_starts if d is not None]
        mk_ends = [parse_odata_date(p.get("FinishDate")) for p in mk_pos]
        has_open_end = any(p.get("FinishDate") is None for p in mk_pos)
        mk_ends_real = [d for d in mk_ends if d is not None]

        active_faction = _latest_or_active(faction_pos)

        factions_history = [
            {
                "faction_id": int(p["FactionID"]) if p.get("FactionID") is not None else None,
                "faction_name": p.get("FactionName"),
                "start_date": parse_odata_date(p.get("StartDate")),
                "end_date": parse_odata_date(p.get("FinishDate")),
            }
            for p in faction_pos
        ]
        minister_roles = [
            {
                "position_id": p.get("PositionID"),
                "position_desc": None,  # filled below via position catalog if needed
                "ministry_id": int(p["GovMinistryID"]) if p.get("GovMinistryID") is not None else None,
                "ministry_name": p.get("GovMinistryName"),
                "duty_desc": p.get("DutyDesc"),
                "start_date": parse_odata_date(p.get("StartDate")),
                "end_date": parse_odata_date(p.get("FinishDate")),
            }
            for p in minister_pos
        ]
        committee_roles = [
            {
                "position_id": p.get("PositionID"),
                "committee_id": int(p["CommitteeID"]) if p.get("CommitteeID") is not None else None,
                "committee_name": p.get("CommitteeName"),
                "start_date": parse_odata_date(p.get("StartDate")),
                "end_date": parse_odata_date(p.get("FinishDate")),
            }
            for p in committee_pos
        ]

        first_name = person.get("FirstName")
        last_name = person.get("LastName")
        name_he = " ".join(x for x in (first_name, last_name) if x)

        rows.append({
            "person_id_native": str(pid),
            "mk_name_he": name_he or f"<unknown PersonID={pid}>",
            "first_name_he": first_name,
            "last_name_he": last_name,
            "gender": _gender(person.get("GenderDesc")),
            "email": person.get("Email") if person.get("Email") not in (None, "None") else None,
            "is_current_odata": bool(person.get("IsCurrent")),
            "k25_start_date": min(mk_starts) if mk_starts else None,
            "k25_end_date": None if has_open_end else (max(mk_ends_real) if mk_ends_real else None),
            "current_faction_he": active_faction.get("FactionName") if active_faction else None,
            "current_faction_id": (
                int(active_faction["FactionID"])
                if active_faction and active_faction.get("FactionID") is not None
                else None
            ),
            "factions_history": factions_history,
            "minister_roles": minister_roles,
            "committee_roles": committee_roles,
            "source_version": source_version,
            "ingested_at": ingested_at,
        })

    # 5. Polars schema.
    faction_struct = pl.Struct([
        pl.Field("faction_id", pl.Int64),
        pl.Field("faction_name", pl.Utf8),
        pl.Field("start_date", pl.Date),
        pl.Field("end_date", pl.Date),
    ])
    minister_struct = pl.Struct([
        pl.Field("position_id", pl.Int64),
        pl.Field("position_desc", pl.Utf8),
        pl.Field("ministry_id", pl.Int64),
        pl.Field("ministry_name", pl.Utf8),
        pl.Field("duty_desc", pl.Utf8),
        pl.Field("start_date", pl.Date),
        pl.Field("end_date", pl.Date),
    ])
    committee_struct = pl.Struct([
        pl.Field("position_id", pl.Int64),
        pl.Field("committee_id", pl.Int64),
        pl.Field("committee_name", pl.Utf8),
        pl.Field("start_date", pl.Date),
        pl.Field("end_date", pl.Date),
    ])
    schema = {
        "person_id_native": pl.Utf8,
        "mk_name_he": pl.Utf8,
        "first_name_he": pl.Utf8,
        "last_name_he": pl.Utf8,
        "gender": pl.Utf8,
        "email": pl.Utf8,
        "is_current_odata": pl.Boolean,
        "k25_start_date": pl.Date,
        "k25_end_date": pl.Date,
        "current_faction_he": pl.Utf8,
        "current_faction_id": pl.Int64,
        "factions_history": pl.List(faction_struct),
        "minister_roles": pl.List(minister_struct),
        "committee_roles": pl.List(committee_struct),
        "source_version": pl.Utf8,
        "ingested_at": pl.Utf8,
    }
    df = pl.DataFrame(rows, schema=schema).sort("mk_name_he")
    df.write_parquet(OUT_PATH)

    rprint(f"\n[bold green]wrote {OUT_PATH}[/bold green]")
    rprint(f"  MKs: {df.height}")
    rprint(f"  is_current_odata=True: {df.filter(pl.col('is_current_odata')).height}")
    rprint(f"  with current_faction: {df.filter(pl.col('current_faction_he').is_not_null()).height}")
    n_ministers = df.filter(pl.col("minister_roles").list.len() > 0).height
    rprint(f"  with minister/deputy roles: {n_ministers}")
    top_factions = (
        df.group_by("current_faction_he")
        .len()
        .sort("len", descending=True)
        .head(15)
    )
    rprint(f"  top factions:\n{top_factions}")


if __name__ == "__main__":
    main()
