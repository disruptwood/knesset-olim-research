"""Hebrew text normalization — single source of truth (CLAUDE.md #4).

Public entrypoint is `scripts/normalize/10_normalize_hebrew.py::normalize`,
which re-exports this function (Python imports cannot start with a digit, so
the implementation lives here). Do not duplicate the rules elsewhere.

Pipeline (per `schemas/records.md`):
    1. NFC unicode normalization
    2. Strip niqqud and cantillation (U+0591 – U+05C7)
    3. Final-form letters → regular (ך→כ ם→מ ן→נ ף→פ ץ→צ)
    4. Punctuation: gershayim ״ → "  and geresh ׳ → '
    5. Collapse all whitespace runs to single space; strip ends

`None` passes through to preserve parquet null semantics. Non-str raises
TypeError so an upstream contract violation surfaces early.
"""

from __future__ import annotations

import unicodedata

import polars as pl
import regex

_NIQQUD_PATTERN = r"[֑-ׇ]"
_WS_PATTERN = r"\s+"
_CHAR_MAP: dict[str, str] = {
    "ך": "כ",
    "ם": "מ",
    "ן": "נ",
    "ף": "פ",
    "ץ": "צ",
    "״": '"',
    "׳": "'",
}

_NIQQUD_RE = regex.compile(_NIQQUD_PATTERN)
_WS_RE = regex.compile(_WS_PATTERN)
_TRANSLATE = str.maketrans(_CHAR_MAP)


def normalize(text: str | None) -> str | None:
    if text is None:
        return None
    if not isinstance(text, str):
        raise TypeError(f"normalize() expected str|None, got {type(text).__name__}")
    text = unicodedata.normalize("NFC", text)
    text = _NIQQUD_RE.sub("", text)
    text = text.translate(_TRANSLATE)
    return _WS_RE.sub(" ", text).strip()


def normalize_expr(col: str | pl.Expr) -> pl.Expr:
    """Vectorized polars equivalent of `normalize()` — same rules, same order.

    Use on bulk DataFrames (committee_speeches has 1.6M rows). Behaves
    identically to the scalar `normalize()` on string inputs; null in → null
    out (polars semantics).
    """
    expr = pl.col(col) if isinstance(col, str) else col
    return (
        expr.str.normalize("NFC")
        .str.replace_all(_NIQQUD_PATTERN, "")
        .str.replace_many(_CHAR_MAP)
        .str.replace_all(_WS_PATTERN, " ")
        .str.strip_chars()
    )
