#!/usr/bin/env python3
"""Hebrew text normalisation — canonical entry point.

Implementation lives in `scripts/helpers/_hebrew_normalize.py` (Python
module names cannot start with a digit). This file re-exports `normalize`
so that the project-wide contract — Hebrew normalisation goes through one
function only — is preserved.

CLI (sanity check):
    echo "שָׁלוֹם, יו״ר!" | uv run python scripts/normalize/10_normalize_hebrew.py
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.helpers._hebrew_normalize import normalize  # noqa: E402

__all__ = ["normalize"]


def _cli() -> None:
    data = sys.stdin.read()
    out = normalize(data)
    sys.stdout.write(out or "")


if __name__ == "__main__":
    _cli()
