"""TDD tests for stage 10 Hebrew normalize.

Target contract (`scripts/normalize/10_normalize_hebrew.py::normalize` —
re-exported from `scripts.helpers._hebrew_normalize` because Python import
names cannot start with a digit, same convention as `_keyword_filter.py` ↔
`20_keyword_filter.py`):

    normalize(text: str | None) -> str | None

Pipeline (per `schemas/records.md`):
    1. NFC unicode normalization
    2. Strip niqqud (֑-ׇ)
    3. Final forms → regular (ך→כ ם→מ ן→נ ף→פ ץ→צ)
    4. Punctuation: gershayim ״ → " and geresh ׳ → '
    5. Collapse whitespace runs to single space; strip ends

Behaviour:
    - None in  → None out  (preserve parquet null semantics)
    - ""  in  → ""  out
    - non-str → TypeError (treat as a bug upstream)
    - idempotent: normalize(normalize(x)) == normalize(x)
"""

from __future__ import annotations

import unicodedata

import pytest

from scripts.helpers._hebrew_normalize import normalize

# --------------------------------------------------------------------------
# 1. NFC normalization
# --------------------------------------------------------------------------


def test_nfc_combines_decomposed_alef_patah():
    # Hebrew "אַ" can appear as composed (single codepoint sequence) or
    # decomposed (base alef + combining patah). After NFC + niqqud strip,
    # both must collapse to bare alef.
    composed = "אַבא"  # NFC form
    decomposed = unicodedata.normalize("NFD", composed)
    assert normalize(composed) == normalize(decomposed)
    assert normalize(decomposed) == "אבא"


# --------------------------------------------------------------------------
# 2. Niqqud removal — full vowel range ֑-ׇ
# --------------------------------------------------------------------------


def test_niqqud_single_patah_stripped():
    assert normalize("בַּית") == "בית"


def test_niqqud_full_pointing_stripped():
    # שָׁלוֹם with kamatz, shin-dot, holam, dagesh — all in ֑-ׇ.
    # Final-mem also gets folded to regular mem (rule 3 runs after rule 2).
    assert normalize("שָׁלוֹם") == "שלומ"


def test_niqqud_cantillation_stripped():
    # Cantillation marks (te'amim, ֑-֯) are inside our range
    # and must also be removed.
    s = "וְ֑הָיָה"
    assert normalize(s) == "והיה"


def test_niqqud_all_codepoints_at_boundaries_stripped():
    # Probe both ends of the range to make sure the regex spans it.
    low = "֑"  # etnachta
    high = "ׇ"  # qamats qatan
    assert normalize(f"א{low}ב{high}ג") == "אבג"


# --------------------------------------------------------------------------
# 3. Final-forms → regular
# --------------------------------------------------------------------------


def test_final_kaf_to_regular():
    # "מלך" → "מלכ" (final kaf → regular)
    assert normalize("מלך") == "מלכ"


def test_final_mem_to_regular():
    assert normalize("שלום") == "שלומ"


def test_final_nun_to_regular():
    assert normalize("בן") == "בנ"


def test_final_pe_to_regular():
    assert normalize("כסף") == "כספ"


def test_final_tsadi_to_regular():
    assert normalize("ארץ") == "ארצ"


def test_final_forms_combined():
    s = "ךםןףץ"
    assert normalize(s) == "כמנפצ"


# --------------------------------------------------------------------------
# 4. Gershayim / Geresh → ASCII
# --------------------------------------------------------------------------


def test_gershayim_to_ascii_quote():
    # ראש"י (initials marker) — ״ (U+05F4) ↔ "
    assert normalize("רא״י") == 'רא"י'


def test_geresh_to_ascii_apostrophe():
    # ׳ (U+05F3) ↔ '
    assert normalize("ז׳קוב") == "ז'קוב"


def test_gershayim_in_common_acronym():
    # יו״ר ("yoshev rosh" — chairman) — heavily used in plenum/committee text.
    # After normalize: final-resh stays (resh is not a final-form letter),
    # gershayim → ASCII quote.
    assert normalize("יו״ר") == 'יו"ר'


# --------------------------------------------------------------------------
# 5. Whitespace collapse
# --------------------------------------------------------------------------


def test_multiple_spaces_collapsed():
    assert normalize("שלום    עולם") == "שלומ עולמ"


def test_tabs_and_newlines_collapsed_to_space():
    assert normalize("שלום\tעולם\nכאן") == "שלומ עולמ כאנ"


def test_leading_and_trailing_whitespace_stripped():
    assert normalize("   שלום   ") == "שלומ"


# --------------------------------------------------------------------------
# 6. Empty / None / wrong type
# --------------------------------------------------------------------------


def test_empty_string_returns_empty():
    assert normalize("") == ""


def test_none_returns_none():
    # Parquet hebrew columns are nullable — preserve null instead of coercing
    # to "" so downstream filters don't conflate "missing" with "blank".
    assert normalize(None) is None


def test_non_string_raises_typeerror():
    with pytest.raises(TypeError):
        normalize(123)  # type: ignore[arg-type]


def test_bytes_raises_typeerror():
    with pytest.raises(TypeError):
        normalize(b"abc")  # type: ignore[arg-type]


# --------------------------------------------------------------------------
# 7. Idempotency + no-op cases
# --------------------------------------------------------------------------


def test_idempotent_on_clean_text():
    s = "אני אוהב את הארץ"
    # Has final-nun and final-tsadi — first pass changes them, second is no-op.
    once = normalize(s)
    twice = normalize(once)
    assert once == twice == "אני אוהב את הארצ"


def test_ascii_only_unchanged_except_whitespace():
    assert normalize("hello  world") == "hello world"


def test_realistic_plenum_line():
    # A line resembling what comes out of `_knesset_doc.py`: niqqud-less but
    # has gershayim, final-letters, mixed whitespace.
    raw = "  גבירתי   היו״ר,   אני\tמבקש לפתוח דיון.  "
    out = normalize(raw)
    assert out == 'גבירתי היו"ר, אני מבקש לפתוח דיונ.'


# --------------------------------------------------------------------------
# 8. Combined pipeline sanity
# --------------------------------------------------------------------------


def test_combined_all_rules():
    # decomposed alef-patah + niqqud + final-form + gershayim + extra spaces
    raw = "אַ֑ב   יו״ר   ךסוף"
    out = normalize(raw)
    # After NFC + niqqud strip: "אב יו״ר ךסוף"
    # After final-forms: "אב יו״ר כסופ"
    # After gershayim:   "אב יו\"ר כסופ"
    # After whitespace:  same (already single-spaced after strip)
    assert out == 'אב יו"ר כסופ'
