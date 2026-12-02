"""Lyrics and the sung melody of a song (Vietnamese).

A song with a singer gets lyrics per section (the writer, or the user's own text) and a vocal
melody built from them: Vietnamese is one syllable per word, so every word is one note. The
melody follows the tones the way Vietnamese songwriters do, so the words stay understandable
when sung: sắc / ngã climb, huyền / nặng / hỏi fall, ngang stays. Strong beats land on chord
tones, line ends resolve. Identical chorus lines get the identical melody (seeded by text).

Each line takes LINE_BARS bars; intro and outro stay instrumental. The melody drives the guide
track (synth), the karaoke highlight in the recording booth, the pitch correction of a
recorded voice (vocal.py) and the lip-sync prompts of the music video.
"""

from __future__ import annotations

import random
import re
import unicodedata
import zlib

from . import synth
from .client import ApiError, MuseClient
from .errors import FactoryError, vi_reason
from .writer import extract_json

LINE_BARS = 2
MAX_SYLLABLES = 16
MAX_LINES = 8                         # per section
WORD = re.compile(r"[0-9A-Za-zÀ-ỹĐđ]+")
TONE_MARKS = {"̀": "huyen", "́": "sac", "̉": "hoi", "̃": "nga", "̣": "nang"}
TONE_STEP = {"ngang": 0, "huyen": -1, "sac": 1, "hoi": -1, "nga": 1, "nang": -2}
VOICES = {"nu": ("Giọng nữ", 69), "nam": ("Giọng nam", 57)}     # label, centre of the singing range (MIDI)
LEVEL_VI = {"low": "lắng", "mid": "vừa", "high": "cao trào"}

LYRICS_PROMPT = """Bạn là nhạc sĩ viết lời bài hát tiếng Việt. Viết lời cho bài hát "{title}" theo ý tưởng:
"{brief}"
Cảm xúc: {mood}. Nhịp {bpm} BPM, mỗi câu hát dài {bars} ô nhịp.
Các đoạn cần lời (số câu ghi bên cạnh):
{rows}
Trả về DUY NHẤT JSON: {{"sections": [{{"i": số thứ tự đoạn, "lines": ["câu 1", "câu 2"]}}]}}
Quy tắc:
- Mỗi đoạn đúng số câu đã ghi; mỗi câu {lo}-{hi} chữ (tiếng), câu điệp khúc có thể ngắn hơn để ngân.
- Gieo vần chân: chữ cuối câu 2 và câu 4 cùng vần; cuối câu ưu tiên thanh bằng (không dấu hoặc dấu huyền) để dễ ngân.
- Các lần ĐIỆP KHÚC dùng y hệt cùng một lời; câu đầu điệp khúc là câu hook dễ nhớ, nói đúng chủ đề.
- Phiên khúc kể chuyện bằng hình ảnh cụ thể; cầu nối đổi góc nhìn, dẫn vào điệp khúc cuối.
- Lời giản dị, tự nhiên như bài hát Việt thật; không tiếng Anh, không ký hiệu, không đánh số, không ghi tên đoạn."""


# ---- syllables and tones ---------------------------------------------------------------------
def syllables(line: str) -> list[str]:
    return WORD.findall(line or "")


def tone(syllable: str) -> str:
    for ch in unicodedata.normalize("NFD", syllable or ""):
        if ch in TONE_MARKS:
            return TONE_MARKS[ch]
    return "ngang"


def clean_line(text: object) -> str:
    line = re.sub(r"^\s*(\d+[.)]|[-*•])\s*", "", str(text or ""))
    line = re.sub(r"[\"“”«»\[\]{}()<>#*_]", "", line).strip(" ,.;:-")
    words = line.split()
    return " ".join(words[:MAX_SYLLABLES])


# ---- which sections are sung, and how many lines --------------------------------------------
def sung_sections(score: dict) -> list[int]:
    """Indexes of sections that carry lyrics: all but a calm intro / outro."""
    secs = score.get("sections") or []
    out = []
    for i, s in enumerate(secs):
        edge = (i == 0 or i == len(secs) - 1) and len(secs) > 2 and s.get("level") == "low"
        if not edge and s.get("bars", 0) >= LINE_BARS:
            out.append(i)
    return out


def ensure_verse(score: dict) -> dict:
    """A song with a singer needs a verse before its chorus: a short form that kept only the
    chorus has its first long chorus split into a verse and a chorus."""
    secs = score.get("sections") or []
    if any(secs[i]["level"] != "high" for i in sung_sections(score)):
        return score
    for i, s in enumerate(secs):
        if s["level"] == "high" and s["bars"] >= 8:
            half = s["bars"] // 2
            verse = {**s, "name": "Phiên khúc", "level": "mid", "bars": half}
            return {**score, "sections": secs[:i] + [verse, {**s, "bars": s["bars"] - half}] + secs[i + 1:]}
    return score


def slots(section: dict) -> int:
    return max(1, min(MAX_LINES, int(section.get("bars") or 0) // LINE_BARS))


def syllable_range(bpm: float) -> tuple[int, int]:
    return (5, 8) if bpm < 80 else (6, 10) if bpm < 108 else (7, 12)


def fit_lines(lines: list[str], n: int) -> list[str]:
    """Exactly n lines: extra dropped, missing ones repeat the section's lines (a refrain)."""
    lines = [x for x in lines if syllables(x)]
    if not lines:
        return []
    return [lines[k % len(lines)] for k in range(n)]


def clean_sections(raw: object, score: dict) -> list[list[str]]:
    """Writer JSON -> lines per score section ([] for instrumental ones). Choruses missing
    lyrics borrow those of an earlier section with the same name."""
    secs = score["sections"]
    sung = set(sung_sections(score))
    by_index: dict[int, list[str]] = {}
    items = raw.get("sections") if isinstance(raw, dict) else raw
    for n, item in enumerate(items or []):
        if isinstance(item, dict):
            try:
                i = int(item.get("i", n))
            except (TypeError, ValueError):
                i = n
            lines = item.get("lines") or []
        else:
            i, lines = n, item
        if isinstance(lines, str):
            lines = lines.splitlines()
        if 0 <= i < len(secs) and isinstance(lines, list):
            by_index[i] = [clean_line(x) for x in lines if clean_line(x)]
    out: list[list[str]] = []
    for i, s in enumerate(secs):
        if i not in sung:
            out.append([])
            continue
        lines = by_index.get(i) or next((out[j] for j in range(i) if secs[j].get("name") == s.get("name") and out[j]), [])
        out.append(fit_lines(lines, slots(s)))
    return out


def from_text(text: str, score: dict) -> list[list[str]]:
    """The user's own lyrics: paragraphs -> sections by role. The chorus paragraph (one written
    twice, else the second) goes to every big section; the others fill the verses and the
    bridge in order, cycling when the song has more verses than paragraphs."""
    blocks = [[clean_line(x) for x in b.splitlines() if clean_line(x)]
              for b in re.split(r"\n\s*\n", (text or "").strip())]
    blocks = [b for b in blocks if b]
    if not blocks:
        raise FactoryError("Lời bài hát đang trống")
    if len(blocks) == 1 and len(blocks[0]) > 4:          # one long block: cut into fours
        flat = blocks[0]
        blocks = [flat[k:k + 4] for k in range(0, len(flat), 4)]
    seen = [b for k, b in enumerate(blocks) if b not in blocks[:k]]
    repeated = [b for b in seen if blocks.count(b) > 1]
    chorus = repeated[0] if repeated else seen[1] if len(seen) > 1 else seen[0]
    verses = [b for b in seen if b is not chorus] or [chorus]
    secs = score["sections"]
    out: list[list[str]] = [[] for _ in secs]
    nxt = 0
    for i in sung_sections(score):
        if secs[i].get("level") == "high":
            lines = chorus
        else:
            lines = verses[nxt % len(verses)]
            nxt += 1
        out[i] = fit_lines(lines, slots(secs[i]))
    return out


def fallback_sections(score: dict) -> list[list[str]]:
    """No writer: hummed lines so the singer still has a melody (the user edits them)."""
    sung = set(sung_sections(score))
    hum = {"high": "Ô ô ô ô ô ô ô ô", "mid": "La la la la la la", "low": "Hừm hừm hừm hừm"}
    return [[hum[s["level"]]] * slots(s) if i in sung else [] for i, s in enumerate(score["sections"])]


def write(client: MuseClient, score: dict, brief: str) -> tuple[list[list[str]], str]:
    """(lines per section, warning)."""
    secs = score["sections"]
    rows = "\n".join(f"{i}. {secs[i].get('name') or 'Đoạn'} ({LEVEL_VI[secs[i]['level']]}): {slots(secs[i])} câu"
                     for i in sung_sections(score))
    lo, hi = syllable_range(score["bpm"])
    try:
        text = client.chat(LYRICS_PROMPT.format(title=score.get("title") or "Bài hát", brief=brief[:800],
                                                mood=score.get("mood") or "theo ý tưởng", bpm=score["bpm"],
                                                bars=LINE_BARS, rows=rows, lo=lo, hi=hi))
        out = clean_sections(extract_json(text), score)
        if any(out):
            return out, ""
        raise FactoryError("AI trả lời không có lời bài hát")
    except (ApiError, FactoryError) as exc:
        return fallback_sections(score), f"AI chưa viết được lời ({vi_reason(str(exc))}), hãy sửa lời rồi bấm Cập nhật."


# ---- melody ---------------------------------------------------------------------------------
def scale_of(score: dict) -> tuple[int, ...]:
    style = synth.STYLES.get(score.get("style") or "", {})
    name = style.get("scale") or ("minor" if score.get("minor") else "major")
    if name == "penta" and score.get("minor"):
        name = "penta_minor"
    return synth.SCALES[name]


def _rhythm(n: int, rng: random.Random) -> tuple[int, list[int]]:
    """(start, lengths) in 16ths inside a 2-bar line (32 sixteenths, the last 4 for breath)."""
    budget = 28
    if n <= 1:
        return 0, [16]
    per = max(1, min(4, (budget - 6) // (n - 1)))
    if per == 3:
        lengths = [4 if k % 2 == 0 else 2 for k in range(n - 1)]
    elif per == 2 and rng.random() < 0.35:
        lengths = [3 if k % 2 == 0 else 1 for k in range(n - 1)]   # a little lilt
    else:
        lengths = [per] * (n - 1)
    used = sum(lengths)
    if used > budget - 2:                                           # too many words: squeeze
        lengths = [1] * (n - 1)
        used = n - 1
    last = max(2, min(8, budget - used))
    start = 0 if used + last >= 22 else (2 if rng.random() < 0.6 else 0)   # short lines start on a pickup
    return start, lengths + [last]


def _chord_degrees(chord: str, key: int, minor: bool, scale: tuple[int, ...]) -> list[int]:
    root, intervals = synth.parse_chord(chord, key, minor)
    degs = []
    for iv in intervals[:3]:
        pc = (root + iv - key) % 12
        if pc in scale:
            degs.append(scale.index(pc))
    return degs or [0]


def _nearest(deg: int, choices: list[int], size: int) -> int:
    best = deg
    for d in range(0, size + 1):
        for cand in (deg - d, deg + d):
            if cand % size in choices:
                return cand
    return best


def melody(score: dict, sections: list[list[str]], voice: str = "nu") -> list[dict]:
    """Every sung line with its notes: {"text", "section", "start", "end", "notes": [{t, d, midi, syl}]}."""
    bpm, key, minor = score["bpm"], score["key"], bool(score.get("minor"))
    scale = scale_of(score)
    size = len(scale)
    sixteenth = 15.0 / bpm
    bar = 240.0 / bpm
    centre = VOICES.get(voice, VOICES["nu"])[1]
    tonic = centre - 4 - ((centre - 4 - key) % 12)                  # the key's tonic just under the centre

    def to_midi(deg: int) -> int:
        o, i = divmod(deg, size)
        return tonic + scale[i] + 12 * o

    out: list[dict] = []
    t0 = 0.0
    for si, sec in enumerate(score["sections"]):
        lines = sections[si] if si < len(sections) else []
        chords = sec.get("chords") or ["i" if minor else "I"]
        high = sec["level"] == "high"
        lo, hi = (0, size + 3) if high else (-2, size + 1)
        for li, line in enumerate(lines[:slots(sec)]):
            words = syllables(line)[:MAX_SYLLABLES]
            if not words:
                continue
            rng = random.Random(zlib.crc32(f"{score.get('seed', 1)}|{sec.get('name')}|{li}|{line}".encode()))
            start = t0 + li * LINE_BARS * bar
            first_bar = li * LINE_BARS
            at, lengths = _rhythm(len(words), rng)
            deg = (4 if high else 2) + rng.choice((0, 0, 1, -1))
            notes = []
            for k, (word, length) in enumerate(zip(words, lengths)):
                chord = chords[(first_bar + at // 16) % len(chords)]
                tones = _chord_degrees(chord, key, minor, scale)
                if k:
                    step = TONE_STEP[tone(word)]
                    deg += step if step else rng.choice((0, 0, 1, -1))
                if at % 8 == 0 or k == len(words) - 1:              # strong beats and the line end: chord tones
                    deg = _nearest(deg, tones, size)
                if deg < lo or deg > hi:                            # stay in the singer's range
                    deg = _nearest(lo + 2 if deg < lo else hi - 2, tones, size)
                if k == len(words) - 1 and li == len(lines) - 1:
                    deg = _nearest(deg, [0], size)                  # the section ends home
                notes.append({"t": round(start + at * sixteenth, 3),
                              "d": round(length * sixteenth * (0.98 if k == len(words) - 1 else 0.9), 3),
                              "midi": to_midi(deg), "syl": word})
                at += length
            out.append({"text": " ".join(words), "section": si, "start": round(start, 3),
                        "end": round(start + LINE_BARS * bar, 3), "notes": notes})
        t0 += sec["bars"] * bar
    return out


def lines_between(lines: list[dict], start: float, end: float) -> list[dict]:
    """Sung lines that sound inside [start, end)."""
    return [ln for ln in lines if ln["notes"] and ln["notes"][0]["t"] < end and ln["notes"][-1]["t"] >= start - 0.01]


def text_of(sections: list[list[str]], score: dict) -> str:
    """Lyrics as editable text: one paragraph per sung section, headed by its name."""
    out = []
    for i, lines in enumerate(sections):
        if lines:
            out.append("\n".join(lines))
    return "\n\n".join(out)


def cues(lines: list[dict], origin: float = 0.0) -> list[tuple[float, float, str]]:
    """Subtitle cues for the lyrics: each line from its first note to the next line."""
    out = []
    for k, ln in enumerate(lines):
        a = ln["notes"][0]["t"] - 0.15
        nxt = lines[k + 1]["notes"][0]["t"] - 0.2 if k + 1 < len(lines) else ln["end"]
        b = max(a + 0.8, min(nxt, ln["notes"][-1]["t"] + ln["notes"][-1]["d"] + 0.8))
        out.append((round(a - origin, 3), round(b - origin, 3), ln["text"]))
    return out
