"""Stage A keyword prefilter — helper module.

Loads `configs/keywords.yaml` once at import, exposes `match_keywords(text)`
which returns `{"strong": [...], "broad": [...], "anchors": [...], "decision": "pass"|"reject"}`.
Decision rule: pass if >=1 strong, or >=1 broad with >=1 anchor within
`anchor_window_tokens` (30) whitespace-tokens of some broad hit.
"""

from __future__ import annotations

from pathlib import Path

import regex
import yaml

_CFG_PATH = Path(__file__).resolve().parents[2] / "configs" / "keywords.yaml"
_WINDOW = 30


def _load_patterns() -> tuple[list[regex.Pattern], list[regex.Pattern], list[regex.Pattern]]:
    cfg = yaml.safe_load(_CFG_PATH.read_text(encoding="utf-8"))
    flags = regex.IGNORECASE
    strong = [regex.compile(p, flags) for p in cfg.get("strong", [])]
    broad = [regex.compile(p, flags) for p in cfg.get("broad", [])]
    anchors = [regex.compile(p, flags) for p in cfg.get("anchors", [])]
    return strong, broad, anchors


_STRONG, _BROAD, _ANCHORS = _load_patterns()


def _find_hits(text: str, patterns: list[regex.Pattern]) -> list[tuple[int, int, str]]:
    """Return [(start_char, end_char, matched_substring), ...]."""
    hits: list[tuple[int, int, str]] = []
    for pat in patterns:
        for m in pat.finditer(text):
            hits.append((m.start(), m.end(), m.group(0)))
    return hits


def _char_to_token_index(text: str) -> list[int]:
    """For each char position in text, the whitespace-token index it belongs to.

    Token index advances on transitions from whitespace to non-whitespace.
    Whitespace chars get the same index as the following token (doesn't matter —
    window distance is computed on token indices of match starts).
    """
    idx = [0] * (len(text) + 1)
    t = -1
    prev_ws = True
    for i, ch in enumerate(text):
        if ch.isspace():
            prev_ws = True
        else:
            if prev_ws:
                t += 1
            prev_ws = False
        idx[i] = max(t, 0)
    idx[len(text)] = max(t, 0)
    return idx


def _overlaps_any(span: tuple[int, int], others: list[tuple[int, int, str]]) -> bool:
    s, e = span
    return any(not (e <= os or s >= oe) for os, oe, _ in others)


def _within_window(
    broad_hits: list[tuple[int, int, str]],
    anchor_hits: list[tuple[int, int, str]],
    text: str,
) -> bool:
    if not broad_hits or not anchor_hits:
        return False
    # A broad hit that's subsumed by an anchor hit is not an independent signal.
    independent = [h for h in broad_hits if not _overlaps_any((h[0], h[1]), anchor_hits)]
    if not independent:
        return False
    ctt = _char_to_token_index(text)
    broad_tokens = [ctt[s] for s, _, _ in independent]
    anchor_tokens = [ctt[s] for s, _, _ in anchor_hits]
    for bt in broad_tokens:
        for at in anchor_tokens:
            if abs(bt - at) <= _WINDOW:
                return True
    return False


def match_keywords(text: str) -> dict:
    if not isinstance(text, str):
        raise TypeError(f"match_keywords() expected str, got {type(text).__name__}")

    strong_hits = _find_hits(text, _STRONG)
    broad_hits = _find_hits(text, _BROAD)
    anchor_hits = _find_hits(text, _ANCHORS)

    strong = [h[2] for h in strong_hits]
    broad = [h[2] for h in broad_hits]
    anchors = [h[2] for h in anchor_hits]

    if strong:
        decision = "pass"
    elif broad and anchors and _within_window(broad_hits, anchor_hits, text):
        decision = "pass"
    else:
        decision = "reject"

    return {
        "strong": strong,
        "broad": broad,
        "anchors": anchors,
        "decision": decision,
    }
