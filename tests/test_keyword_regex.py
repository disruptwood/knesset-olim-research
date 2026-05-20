"""TDD tests for Stage A keyword prefilter (`scripts/classify/20_keyword_filter.py`).

Target contract (to be implemented in step 6.1b):

    from scripts.helpers._keyword_filter import match_keywords

    match_keywords(text: str) -> dict[str, Any]

Returns a dict with keys:
    - "strong":  list[str] — substrings that matched `strong` group in configs/keywords.yaml
    - "broad":   list[str] — substrings that matched `broad` group
    - "anchors": list[str] — substrings that matched `anchors` group
    - "decision": "pass" | "reject"
        "pass"  if  (len(strong) >= 1)  OR
                    (len(broad) >= 1 AND len(anchors) >= 1 AND
                     min token-distance between some broad match and some anchor match
                     is <= anchor_window_tokens (default 30))
        "reject" otherwise.

Why `scripts/helpers/_keyword_filter.py` (underscore helper) and not
`scripts/classify/20_keyword_filter.py`: Python import names can't start with a
digit; per project convention shared logic lives in `scripts/helpers/_<name>.py`
helpers while `20_keyword_filter.py` is the thin CLI pipeline wrapper.

Passing None or non-str MUST raise TypeError (no silent coercion — classifier
input is always the normalized Hebrew text column from records.parquet, so a
None leak is a bug upstream we want to surface).
"""

from __future__ import annotations

from pathlib import Path

import polars as pl
import pytest

from scripts.helpers._keyword_filter import match_keywords  # noqa: E402  (TDD: import fails until 6.1b)


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


REPO = Path(__file__).resolve().parent.parent
DR_PATH = REPO / "data" / "interim" / "dr_verified.parquet"


@pytest.fixture(scope="module")
def dr_quotes() -> dict[str, str]:
    """Load one representative DR quote per subtopic (verified, Hebrew).

    These are *weak positives* — URL+substring verified but quote context
    not manually read. Use as coarse regression corpus for keyword recall.
    """
    if not DR_PATH.exists():
        pytest.skip(f"DR seed parquet missing at {DR_PATH}")
    df = pl.read_parquet(DR_PATH).filter(
        pl.col("verification_status").is_in(["verified", "verified_manual_chrome"])
        & (pl.col("quote_lang") == "he")
    )
    out: dict[str, str] = {}
    for sub in (
        "grandchildren_clause",
        "russian_pensions",
        "olim_benefits",
        "xenophobia",
        "translation_services",
        "credential_recognition",
        "darkon_differentiation",
        "army_service",
        "fourth_generation",
        "consular_timelines",
        "fsu_olim_belonging",
        "basic_immigration_law",
        "olim_contribution",
        "army_giyur",
        "mental_health",
        "who_is_jew",
    ):
        rows = df.filter(pl.col("topic_subtopic") == sub).sort(
            pl.col("quote_he").str.len_chars()
        )
        if rows.shape[0]:
            out[sub] = rows["quote_he"][0]
    return out


# ---------------------------------------------------------------------------
# POSITIVE CASES — from real DR quotes.
# Ones that current configs/keywords.yaml is expected to miss → xfail with
# the specific term absent from the regex (signal for step 6.1b).
# ---------------------------------------------------------------------------


def test_positive_grandchildren_short(dr_quotes):
    # "תעזבו את חוק השבות בשקט" — strong match on חוק השבות
    res = match_keywords(dr_quotes["grandchildren_clause"])
    assert res["decision"] == "pass"
    assert any("חוק" in s and "השבות" in s for s in res["strong"])


def test_positive_darkon_differentiation(dr_quotes):
    # "...סעיף הנכד..." — strong match
    res = match_keywords(dr_quotes["darkon_differentiation"])
    assert res["decision"] == "pass"
    assert any("סעיף" in s and "הנכד" in s for s in res["strong"])


def test_positive_fourth_generation(dr_quotes):
    # "דור רביעי" — strong
    res = match_keywords(dr_quotes["fourth_generation"])
    assert res["decision"] == "pass"
    assert any("דור" in s and "רביעי" in s for s in res["strong"])


def test_positive_fsu_olim_belonging(dr_quotes):
    # "...ביטול סעיף הנכד..." — strong
    res = match_keywords(dr_quotes["fsu_olim_belonging"])
    assert res["decision"] == "pass"
    assert len(res["strong"]) >= 1


def test_positive_basic_immigration_law(dr_quotes):
    # "...חוק השבות..." — strong
    res = match_keywords(dr_quotes["basic_immigration_law"])
    assert res["decision"] == "pass"
    assert len(res["strong"]) >= 1


def test_positive_olim_contribution_broad_plus_anchor(dr_quotes):
    # "...העלייה של ברית המועצות הצילה את מדינת ישראל..." — broad(עלייה) + anchor(ברית המועצות)
    res = match_keywords(dr_quotes["olim_contribution"])
    assert res["decision"] == "pass"
    # either strong (if regex grows) or the documented broad+anchor combo
    assert len(res["strong"]) >= 1 or (len(res["broad"]) >= 1 and len(res["anchors"]) >= 1)


def test_positive_consular_timelines_broad_plus_anchor(dr_quotes):
    # נתיב (broad) + רשות האוכלוסין וההגירה (anchor), co-occurring in one sentence
    res = match_keywords(dr_quotes["consular_timelines"])
    assert res["decision"] == "pass"
    assert len(res["anchors"]) >= 1


@pytest.mark.xfail(
    reason="6.1b signal: short quote has no keyword — need broader 'pensions+FSU' phrase or drop; current regex correctly rejects"
)
def test_positive_russian_pensions_short(dr_quotes):
    # "אז הם בסוג של מלכוד, אותם 17,000 איש במלכוד" — no keyword at all
    res = match_keywords(dr_quotes["russian_pensions"])
    assert res["decision"] == "pass"


@pytest.mark.xfail(
    reason="6.1b signal: bare עולים (without חדש) not in broad group; add `עולים` broad OR `מסלול\\s+GO` strong"
)
def test_positive_olim_benefits(dr_quotes):
    # "האם יש ביטוח בריאות מיידי לכל מי שמגיע במסלול GO?"
    res = match_keywords(dr_quotes["olim_benefits"])
    assert res["decision"] == "pass"


@pytest.mark.xfail(
    reason="6.1b signal: short xenophobic aside (יא גויה) — `גויה` feminine not covered by `גוי(ים)?`"
)
def test_positive_xenophobia_short(dr_quotes):
    res = match_keywords(dr_quotes["xenophobia"])
    assert res["decision"] == "pass"


@pytest.mark.xfail(
    reason="6.1b signal: translation_services quote has no FSU/aliyah keyword without context — topic_subtopic alone drives recall"
)
def test_positive_translation_services(dr_quotes):
    res = match_keywords(dr_quotes["translation_services"])
    assert res["decision"] == "pass"


@pytest.mark.xfail(
    reason="6.1b signal: credential_recognition short quote '10,000 איש' has no lexical anchor"
)
def test_positive_credential_recognition(dr_quotes):
    res = match_keywords(dr_quotes["credential_recognition"])
    assert res["decision"] == "pass"


@pytest.mark.xfail(
    reason="6.1b signal: army_service quote talks about grandchildren-of-Jews soldiers but uses neither `סעיף הנכד` nor FSU anchor; consider adding `סבא...יהודי` pattern or relying on Gemini"
)
def test_positive_army_service(dr_quotes):
    res = match_keywords(dr_quotes["army_service"])
    assert res["decision"] == "pass"


@pytest.mark.xfail(
    reason="6.1b signal: mental_health quote ('בדידות...שפה') has no keyword — needs `דוברי הרוסית` broadening or different source column"
)
def test_positive_mental_health(dr_quotes):
    res = match_keywords(dr_quotes["mental_health"])
    assert res["decision"] == "pass"


# ---------------------------------------------------------------------------
# NEGATIVE CASES — real false positives from CONTEXT.md 2026-04-21 revision
# ---------------------------------------------------------------------------


@pytest.mark.xfail(
    reason="Known FP (CONTEXT 2026-04-21 #6 Liberman): `חוק האזרחות` in Jordan Valley sovereignty context. 6.1b may demote it to broad+anchor (requires FSU anchor) to fix."
)
def test_negative_liberman_jordan_valley():
    # Synthetic but faithful to the documented false positive: Hebrew text about
    # applying Israeli law (חוק האזרחות) to Jordan Valley residents — nothing
    # about Russian/FSU olim, yet current regex fires strong.
    text = (
        "אנחנו צריכים להחיל את חוק האזרחות על תושבי בקעת הירדן. "
        "זו שאלה של ריבונות ישראלית בשטחים, לא של הגירה. "
        "הממשלה חייבת לפעול בנחישות מול ההתנגדות הבינלאומית."
    )
    res = match_keywords(text)
    assert res["decision"] == "reject"


def test_negative_russians_military_russia_ukraine():
    # `רוסים` is broad; in "הרוסים תקפו את קייב" the only potential anchor is geographic
    # but קייב (Kyiv) is not in the anchor list. No strong match. Must reject.
    text = "הרוסים תקפו את קייב אתמול בלילה. הצבא האוקראיני ספג אבדות כבדות בחזית המזרחית."
    res = match_keywords(text)
    assert len(res["strong"]) == 0
    assert res["decision"] == "reject"


def test_negative_olim_al_duchan():
    # עולים on the podium (parliamentary procedure), not immigrants. Bare עולים
    # without חדש must not be a strong match, and no FSU anchor → reject.
    text = "חברי הכנסת עולים על דוכן הנואמים אחד אחרי השני ומביעים את עמדתם על הצעת החוק."
    res = match_keywords(text)
    assert len(res["strong"]) == 0
    assert res["decision"] == "reject"


def test_negative_prices_rising():
    # "המחירים עולים" — verb "to rise". Must not be a strong match.
    text = "המחירים עולים והיוקר דוהר. הציבור חייב לקבל מענה מיידי מהממשלה."
    res = match_keywords(text)
    assert len(res["strong"]) == 0
    assert res["decision"] == "reject"


def test_negative_giyur_pure_religious_no_aliyah():
    # `גיור` is broad; the rabbinical/yeshiva context has no FSU/aliyah anchor.
    # Must reject.
    text = "הרב הראשי דיבר היום בישיבה על חשיבות הגיור על פי ההלכה והקפדה על מצוות."
    res = match_keywords(text)
    assert res["decision"] == "reject"


def test_negative_azrachut_kavod_fallen_soldiers():
    # "אזרחות כבוד לחללי מערכות ישראל" — honorary citizenship for fallen soldiers.
    # ODATA bill_keywords catches it (it's a bill), but the text itself does not
    # contain `חוק האזרחות` exactly. Must not strong-match.
    text = (
        "חוק הענקת אזרחות כבוד לחללי מערכות ישראל מעניק הכרה סמלית למשפחות שכולות. "
        "זה לא קשור למעמד אזרחי רגיל או לסוגיות הגירה."
    )
    res = match_keywords(text)
    assert len(res["strong"]) == 0
    assert res["decision"] == "reject"


def test_negative_english_only():
    text = "This is a speech about Israeli parliamentary procedure, nothing Hebrew at all."
    res = match_keywords(text)
    assert res["decision"] == "reject"
    assert len(res["strong"]) == 0
    assert len(res["broad"]) == 0


def test_negative_hebrew_without_keywords():
    text = "בוקר טוב, מזג האוויר נעים היום. אני מקווה שכולם נהנים מהשמש הנפלאה."
    res = match_keywords(text)
    assert res["decision"] == "reject"


# ---------------------------------------------------------------------------
# BOUNDARY CASES
# ---------------------------------------------------------------------------


def test_boundary_empty_string():
    res = match_keywords("")
    assert res["decision"] == "reject"
    assert res["strong"] == []
    assert res["broad"] == []
    assert res["anchors"] == []


def test_boundary_none_raises():
    with pytest.raises(TypeError):
        match_keywords(None)  # type: ignore[arg-type]


def test_boundary_non_string_raises():
    with pytest.raises(TypeError):
        match_keywords(12345)  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# BROAD + ANCHOR WINDOW SEMANTICS
# ---------------------------------------------------------------------------


def test_broad_without_anchor_rejects():
    # `עלייה` alone (broad) with no anchor — must reject.
    text = "העלייה היא תופעה חברתית חשובה וצריך להשקיע בה משאבים רבים."
    res = match_keywords(text)
    # broad registered, but no anchor → reject
    assert len(res["broad"]) >= 1
    assert len(res["anchors"]) == 0
    assert res["decision"] == "reject"


def test_broad_plus_anchor_in_window_passes():
    # `עלייה` (broad) co-occurs with `משרד העלייה` / `חוק השבות` within 30 tokens.
    # NOTE: `חוק השבות` is both strong AND anchor per keywords.yaml; its presence
    # alone would pass. This test's point is the combined behavior.
    text = "העלייה מרוסיה היא נכס למדינה, ומשרד העלייה והקליטה פועל לקלוט את העולים."
    res = match_keywords(text)
    assert res["decision"] == "pass"
    assert len(res["broad"]) >= 1
    assert len(res["anchors"]) >= 1


def test_broad_plus_anchor_outside_window_rejects():
    # Broad and anchor present in the SAME text but >30 tokens apart.
    # Contract: window is measured in whitespace-separated tokens; anchor must
    # be within 30 tokens of some broad match to count.
    filler = " ".join(["מילה"] * 40)  # 40 filler tokens between broad and anchor
    text = f"העלייה היא נושא חשוב {filler} ולכן משרד העלייה יטפל בזה"
    res = match_keywords(text)
    # Both groups have matches but too far apart.
    assert len(res["broad"]) >= 1
    assert len(res["anchors"]) >= 1
    # `משרד העלייה` is an anchor and there are no strong hits → must reject on window rule.
    assert len(res["strong"]) == 0
    assert res["decision"] == "reject"


# Coverage:
# - strong (5 positive DR tests): grandchildren / darkon / fourth_generation /
#   fsu_olim_belonging / basic_immigration_law
# - broad+anchor (2 positive DR + 2 synthetic): olim_contribution, consular_timelines,
#   test_broad_plus_anchor_in_window_passes, test_broad_plus_anchor_outside_window_rejects
# - xfail positives (7): russian_pensions, olim_benefits, xenophobia, translation_services,
#   credential_recognition, army_service, mental_health — each names the missing term for 6.1b
# - negatives (real FPs): liberman_jordan_valley (xfail — FP design gap),
#   russians_military, olim_al_duchan, prices_rising, giyur_religious_no_aliyah,
#   azrachut_kavod_fallen_soldiers
# - negatives (synthetic boundaries): english_only, hebrew_without_keywords,
#   empty_string, none_raises, non_string_raises
# - broad_without_anchor_rejects — documents reject path for broad-only hits
