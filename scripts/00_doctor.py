#!/usr/bin/env python3
"""Preflight checks. Run BEFORE anything that touches an external service.

Each check prints ✓ or ✗ with a short reason. Exit code 0 on full green,
1 otherwise so `make doctor` behaves like a gate in CI-ish setups.

Checks:
  1. Python 3.11+ and `uv` binary available
  2. .env present with HF_TOKEN non-empty
  3. HF_TOKEN valid — huggingface_hub.HfApi().whoami()
  4. Knesset ODATA reachable — GET /KNS_PlenumSession?$top=1&$format=json → 200 + valid JSON
  5. DR seed intact — data/interim/dr_verified.parquet has ≥90 verified rows
  6. claude CLI on PATH (`claude --version`)
  7. codex CLI on PATH (`codex --version`) — optional, used by the parallel
     Codex verification agent.

Usage:
    python scripts/00_doctor.py
    python scripts/00_doctor.py --skip-net    # skip checks 3-4 (offline debug)
"""
from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path

import httpx
from dotenv import load_dotenv
from rich import print as rprint

PROJECT_ROOT = Path(__file__).resolve().parent.parent
ENV_FILE = PROJECT_ROOT / ".env"
DR_SEED = PROJECT_ROOT / "data" / "interim" / "dr_verified.parquet"
ODATA_URL = "https://knesset.gov.il/Odata/ParliamentInfo.svc/KNS_PlenumSession?$top=1&$format=json"
HTTP_TIMEOUT = 10.0
DR_MIN_VERIFIED = 90
GOOD_DR_STATUSES = ("verified", "verified_manual_chrome")


def check_python_and_uv() -> tuple[bool, str]:
    v = sys.version_info
    if v < (3, 11):
        return False, f"python {v.major}.{v.minor}.{v.micro} < 3.11 required"
    if shutil.which("uv") is None:
        return False, f"python {v.major}.{v.minor}.{v.micro} ok, but `uv` not on PATH"
    return True, f"python {v.major}.{v.minor}.{v.micro} + uv on PATH"


def check_env_file() -> tuple[bool, str]:
    if not ENV_FILE.exists():
        return False, f"{ENV_FILE} missing"
    load_dotenv(ENV_FILE)
    missing = [k for k in ("HF_TOKEN",) if not os.getenv(k)]
    if missing:
        return False, f".env found but {', '.join(missing)} empty"
    return True, ".env has HF_TOKEN"


def check_hf_token() -> tuple[bool, str]:
    token = os.getenv("HF_TOKEN")
    if not token:
        return False, "HF_TOKEN empty (prerequisite check failed)"
    try:
        from huggingface_hub import HfApi
        info = HfApi().whoami(token=token)
    except Exception as e:
        return False, f"{type(e).__name__}: {str(e)[:120]}"
    name = info.get("name") or info.get("fullname") or "?"
    return True, f"whoami ok (user: {name})"


def check_claude_cli() -> tuple[bool, str]:
    if shutil.which("claude") is None:
        return False, "`claude` not on PATH (install Claude Code: https://claude.com/claude-code)"
    try:
        out = subprocess.run(
            ["claude", "--version"], capture_output=True, text=True, timeout=5
        )
    except Exception as e:
        return False, f"{type(e).__name__}: {str(e)[:120]}"
    if out.returncode != 0:
        return False, f"`claude --version` rc={out.returncode}: {out.stderr.strip()[:120]}"
    return True, f"claude CLI: {out.stdout.strip()[:80]}"


def check_codex_cli() -> tuple[bool, str]:
    if shutil.which("codex") is None:
        return False, "`codex` not on PATH (optional; `brew install --cask codex` or follow the Codex CLI install docs)"
    try:
        out = subprocess.run(
            ["codex", "--version"], capture_output=True, text=True, timeout=5
        )
    except Exception as e:
        return False, f"{type(e).__name__}: {str(e)[:120]}"
    if out.returncode != 0:
        return False, f"`codex --version` rc={out.returncode}: {out.stderr.strip()[:120]}"
    return True, f"codex CLI: {out.stdout.strip()[:80]}"


def check_odata() -> tuple[bool, str]:
    try:
        r = httpx.get(ODATA_URL, timeout=HTTP_TIMEOUT)
    except Exception as e:
        return False, f"{type(e).__name__}: {str(e)[:120]}"
    if r.status_code != 200:
        return False, f"HTTP {r.status_code}"
    try:
        data = r.json()
    except Exception as e:
        return False, f"200 but JSON parse failed: {type(e).__name__}"
    n = len(data.get("value", [])) if isinstance(data, dict) else 0
    return True, f"HTTP 200, JSON ok ({n} KNS_PlenumSession row)"


def check_dr_seed() -> tuple[bool, str]:
    if not DR_SEED.exists():
        return False, f"{DR_SEED.relative_to(PROJECT_ROOT)} missing"
    try:
        import polars as pl
        df = pl.read_parquet(DR_SEED)
    except Exception as e:
        return False, f"read_parquet failed: {type(e).__name__}: {str(e)[:100]}"
    if "verification_status" not in df.columns:
        return False, f"parquet has {len(df)} rows but no verification_status column"
    good = df.filter(pl.col("verification_status").is_in(GOOD_DR_STATUSES)).height
    if good < DR_MIN_VERIFIED:
        return False, f"{good} verified rows < {DR_MIN_VERIFIED} required"
    return True, f"{good}/{len(df)} rows verified"


def run(name: str, fn) -> bool:
    ok, msg = fn()
    mark = "[green]✓[/green]" if ok else "[red]✗[/red]"
    rprint(f"  {mark} [bold]{name:22}[/bold] {msg}")
    return ok


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--skip-net", action="store_true",
                    help="skip network checks (HF, Gemini, ODATA) for offline debug")
    args = ap.parse_args()

    rprint("[bold]preflight:[/bold] merkazim doctor\n")

    checks = [
        ("python + uv", check_python_and_uv),
        (".env", check_env_file),
        ("claude CLI", check_claude_cli),
        ("codex CLI", check_codex_cli),
    ]
    if not args.skip_net:
        checks += [
            ("HF_TOKEN", check_hf_token),
            ("ODATA", check_odata),
        ]
    checks.append(("DR seed", check_dr_seed))

    results = [run(name, fn) for name, fn in checks]
    passed = sum(results)
    total = len(results)

    rprint()
    if passed == total:
        rprint(f"[bold green]{passed}/{total} green[/bold green] — ready to fetch")
        return 0
    rprint(f"[bold red]{passed}/{total} green[/bold red] — fix red rows before fetching")
    return 1


if __name__ == "__main__":
    sys.exit(main())
