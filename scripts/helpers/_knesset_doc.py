"""Parser for Knesset plenum/committee .doc files (OOXML disguised).

The actual format used by fs.knesset.gov.il for K25 is OOXML (zipped docx)
with a `.doc` extension. python-docx handles it if the file has `.docx`
extension (or we copy to tmp).

Document structure uses inline paired markers. Opening marker, content, closing
marker — may span across multiple paragraphs. Examples:

    << נושא >> topic title (may wrap across paragraphs) << נושא >>
    << הצח >> bill/legislation title << הצח >>
    << יור >> chair_name: << יור >>
    << דובר >> speaker_name_with_role: << דובר >>
    << דובר_המשך >> continuation label: << דובר_המשך >>
    << קריאה >> heckler_line << קריאה >>
    << אחרי_כן >> transition remark << אחרי_כן >>
    << סיום >> closing remark << סיום >>

Speaker/chair header is followed by body paragraphs (the speech itself) until
the next marker. We operate on flat text (paragraphs joined with \\n) to tolerate
multi-paragraph marker spans.

Public API:
    parse_doc(path) -> list[Segment]
    segments_to_utterances(segments) -> list[Utterance]
"""
from __future__ import annotations

import re
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path

from docx import Document

MARKER_TOKEN_RE = re.compile(r"<<\s*([\w\u0590-\u05FF\"'\-_]+?)\s*>>")

TOPIC_MARKERS = {"נושא", "הצח", "הצה"}
SPEAKER_MARKERS = {"יור", "דובר", "דובר_המשך", "שר", "חב"}
HECKLE_MARKERS = {"קריאה"}
META_MARKERS = {"אחרי_כן", "סיום", "הצבעה", "פתיחה"}


@dataclass
class Segment:
    kind: str           # topic | speaker | heckle | meta | preamble
    marker: str | None  # original tag, e.g. 'יור'
    header: str         # text between paired markers
    body: str           # text that follows until next marker (speaker body)
    order: int


@dataclass
class Utterance:
    order: int
    speaker_raw: str
    speaker_name: str
    speaker_role: str | None
    is_chair: bool
    is_continuation: bool
    text: str
    topic: str | None


def _as_docx(path: str | Path) -> str:
    p = Path(path)
    if p.suffix.lower() == ".docx":
        return str(p)
    tmp = Path(tempfile.gettempdir()) / f"{p.stem}.docx"
    shutil.copy(p, tmp)
    return str(tmp)


def _read_flat_text(path: str | Path) -> str:
    docx_path = _as_docx(path)
    doc = Document(docx_path)
    paras = [p.text for p in doc.paragraphs]
    return "\n".join(paras)


def _strip_colon(label: str) -> tuple[str, str | None]:
    """Parse speaker label into (name, role)."""
    s = label.strip()
    # Strip terminal colon (in Hebrew, colon after label)
    s = re.sub(r"\s*:\s*$", "", s).strip()
    # Pattern "name (role)"
    m = re.match(r"^(.+?)\s*\((.+)\)\s*$", s, re.DOTALL)
    if m:
        return m.group(1).strip(), m.group(2).strip()
    # Pattern "Title name" — move known titles into role slot.
    title_re = re.compile(
        r"^(היו\"ר|היו״ר|ה?שר[ה]?|השר[ה]?|הרב|סגן\s+שר[ה]?|סגנית\s+שר[ה]?|"
        r"ראש\s+הממשלה|נשיא\s+המדינה|מזכיר\s+הכנסת|"
        r"סגנית\s+מזכיר\s+הכנסת|סגן\s+מזכיר\s+הכנסת|"
        r"ד\"ר|פרופ'?)\s+(.+)$"
    )
    m = title_re.match(s)
    if m:
        return m.group(2).strip(), m.group(1).strip()
    return s, None


def parse_doc(path: str | Path) -> list[Segment]:
    """Parse a Knesset .doc into ordered segments (flat-text scan)."""
    text = _read_flat_text(path)

    # Find all marker occurrences as (pos, tag).
    marker_spans: list[tuple[int, int, str]] = []
    for m in MARKER_TOKEN_RE.finditer(text):
        marker_spans.append((m.start(), m.end(), m.group(1)))

    # Pair consecutive same-tag markers (open/close).
    segments: list[Segment] = []
    order = 0

    # Preamble: text before first marker (if any).
    if marker_spans:
        preamble_raw = text[: marker_spans[0][0]].strip()
        if preamble_raw:
            segments.append(Segment(
                kind="preamble", marker=None, header="", body=preamble_raw, order=order
            ))
            order += 1
    else:
        preamble_raw = text.strip()
        if preamble_raw:
            segments.append(Segment(
                kind="preamble", marker=None, header="", body=preamble_raw, order=order
            ))
        return segments

    # Pair markers greedily (same-tag = pair). Unpaired stragglers = ignore.
    used = [False] * len(marker_spans)
    pairs: list[tuple[int, int]] = []  # (open_idx, close_idx)
    for i, (_, _, tag_i) in enumerate(marker_spans):
        if used[i]:
            continue
        # find next unused marker with same tag
        for j in range(i + 1, len(marker_spans)):
            if used[j]:
                continue
            if marker_spans[j][2] == tag_i:
                pairs.append((i, j))
                used[i] = True
                used[j] = True
                break
    # Sort pairs by open position.
    pairs.sort(key=lambda x: marker_spans[x[0]][0])

    # Walk paired markers in order, build segments with body = text between
    # this pair's close and the next pair's open.
    for pi, (oi, ci) in enumerate(pairs):
        open_start, open_end, tag = marker_spans[oi]
        close_start, close_end, _ = marker_spans[ci]
        header = text[open_end:close_start].strip()
        # Body = text from close_end to next marker open (or EOF).
        next_open = (
            marker_spans[pairs[pi + 1][0]][0]
            if pi + 1 < len(pairs)
            else len(text)
        )
        body = text[close_end:next_open].strip()

        if tag in TOPIC_MARKERS:
            kind = "topic"
        elif tag in SPEAKER_MARKERS:
            kind = "speaker"
        elif tag in HECKLE_MARKERS:
            kind = "heckle"
        elif tag in META_MARKERS:
            kind = "meta"
        else:
            kind = "meta"  # unknown paired marker — keep as meta

        segments.append(Segment(
            kind=kind, marker=tag, header=header, body=body, order=order
        ))
        order += 1

    return segments


def segments_to_utterances(segments: list[Segment]) -> list[Utterance]:
    utterances: list[Utterance] = []
    current_topic: str | None = None
    u_order = 0
    for seg in segments:
        if seg.kind == "topic":
            current_topic = seg.header
            continue
        if seg.kind != "speaker":
            continue
        name, role = _strip_colon(seg.header)
        utterances.append(Utterance(
            order=u_order,
            speaker_raw=seg.header,
            speaker_name=name,
            speaker_role=role,
            is_chair=(seg.marker == "יור"),
            is_continuation=(seg.marker == "דובר_המשך"),
            text=seg.body,
            topic=current_topic,
        ))
        u_order += 1
    return utterances


if __name__ == "__main__":
    import sys
    from collections import Counter
    from rich import print as rprint

    for path in sys.argv[1:]:
        rprint(f"\n[bold cyan]{path}[/bold cyan]")
        segs = parse_doc(path)
        kinds = Counter(s.kind for s in segs)
        rprint(f"  segments: {len(segs)}  by kind: {dict(kinds)}")
        utts = segments_to_utterances(segs)
        rprint(f"  utterances: {len(utts)}")
        topics = [s.header for s in segs if s.kind == "topic"]
        if topics:
            rprint(f"  topics ({len(topics)}):")
            for t in topics[:6]:
                rprint(f"    • {t[:150].replace(chr(10),' / ')}")
        if utts:
            rprint(f"  speakers sample:")
            for u in utts[:4]:
                rprint(f"    [{u.order}] chair={u.is_chair} name='{u.speaker_name}' role='{u.speaker_role}'")
                rprint(f"       topic: {(u.topic or '')[:80]}")
                rprint(f"       text:  {u.text[:120].replace(chr(10),' ')}")
