"""Music library (output/nhac/<id>/): songs made by the AI composer or uploaded by the user,
each with its beat grid, bars and sections so videos can be cut on the beat.

AI songs: the writer (Claude when it has a key, else Muse chat) turns a brief into a score
(style, tempo, key, sections with energy and chords); synth.py plays and masters it. The
beat grid of a composed song is exact. Uploaded songs are analysed (audio.analyse).

Songs with a singer ("sing"): lyrics per section (writer or the user's own text, lyrics.py), a
tone-aware vocal melody, the instrumental without its lead hook (nhac.m4a) and a guide with the
melody on top (giai-dieu.m4a). A take recorded in the booth or uploaded (giong-thu.*) is aligned,
tuned to the melody and mixed (vocal.py) into bai-hat.m4a; track["vocal"] tracks that work.
"""

from __future__ import annotations

import random
import re
import shutil
import time
from pathlib import Path

from . import audio, lyrics, synth, vocal
from .client import ApiError, MuseClient
from .errors import FactoryError, vi_reason
from .jsonfile import read_json, write_json
from .library import new_id
from .writer import extract_json

FOLDER = "nhac"
MAX_UPLOAD = 200 * 1024 * 1024
MIN_SECONDS, MAX_SECONDS = 15, 300
LEVELS = ("low", "mid", "high")
_SAFE = re.compile(r"[^0-9A-Za-zÀ-ỹ ._-]+")

SCORE_PROMPT = """Bạn là nhạc sĩ phối khí nhạc nền cho video. Soạn khung bài nhạc KHÔNG LỜI theo yêu cầu:
"{brief}"
Thời lượng khoảng {seconds} giây.{style_line}
Trả về DUY NHẤT JSON:
{{"title": "tên bài ngắn, tiếng Việt", "style": "{styles}", "bpm": số, "key": "A".."G" (có thể thêm #),
 "minor": true|false, "mood": "một câu mô tả cảm xúc",
 "sections": [{{"name": "Mở đầu|Phiên khúc|Điệp khúc|Cầu nối|Kết", "bars": 4|8|12|16, "level": "low|mid|high",
               "chords": ["Am", "F", "C", "G"]}}]}}
Quy tắc: mở đầu và kết nhẹ (low), điệp khúc là cao trào (high), phiên khúc vừa (mid), có ít nhất một cao trào.
Mỗi đoạn 2-8 hợp âm hợp giọng (mỗi hợp âm một ô nhịp, lặp lại nếu ít hơn số ô nhịp); dùng tên hợp âm chuẩn
(C, Am, F#m, Bb, G7, Dsus4, Cmaj7). Điệp khúc nên dùng cùng vòng hợp âm mỗi lần để dễ nhớ."""

# chord loops by mood (roman numerals, played in the song's key)
LOOPS = {
    "major": [["I", "V", "vi", "IV"], ["I", "vi", "IV", "V"], ["IV", "V", "iii", "vi"]],
    "minor": [["i", "VI", "III", "VII"], ["i", "iv", "VI", "V"], ["VI", "VII", "i", "i"]],
}
MAJOR_ROMAN = {"I": "I", "ii": "ii", "iii": "iii", "IV": "IV", "V": "V", "vi": "vi"}
TEMPLATE = [("Mở đầu", 4, "low"), ("Phiên khúc", 8, "mid"), ("Điệp khúc", 8, "high"), ("Phiên khúc", 8, "mid"),
            ("Điệp khúc", 8, "high"), ("Cầu nối", 4, "low"), ("Điệp khúc", 8, "high"), ("Kết", 4, "low")]
MOOD_STYLE = [("dangian", "dân tộc|dân ca|đàn tranh|truyền thống|cổ truyền|quê hương|làng quê|áo dài|cổ trang"),
              ("piano", "piano mộc|độc tấu|solo piano|sâu lắng|tĩnh lặng|thiền"),
              ("lofi", "lofi|thư giãn|học bài|chill|cà phê|mưa"), ("edm", "edm|sôi động|quẩy|nhảy|club|gym|tập"),
              ("cinematic", "điện ảnh|hùng|sử thi|trailer|kịch tính|bi tráng|phim"),
              ("acoustic", "acoustic|guitar|mộc|du lịch|dã ngoại|nhẹ nhàng"),
              ("ballad", "ballad|buồn|tình cảm|lãng mạn|cưới|kỷ niệm|cảm động|piano"),
              ("vui", "tết|lễ hội|vui|trẻ em|thiếu nhi|năm mới|khai trương"), ("pop", "pop|tươi|trẻ trung|quảng cáo")]


class MusicLibrary:
    def __init__(self, output_dir: Path) -> None:
        self.root = output_dir / FOLDER

    def dir(self, tid: str) -> Path:
        if not re.fullmatch(r"[0-9a-z]{4,16}", tid or ""):
            raise LookupError(tid)
        return self.root / tid

    def tracks(self) -> list[dict]:
        out = []
        for path in sorted(self.root.glob("*/track.json")):
            try:
                out.append(read_json(path))
            except (OSError, ValueError):
                continue
        return sorted(out, key=lambda t: -t.get("created", 0))

    def track(self, tid: str) -> dict:
        path = self.dir(tid) / "track.json"
        if not path.is_file():
            raise LookupError(tid)
        return read_json(path)  # type: ignore[return-value]

    def update(self, tid: str, **changes: object) -> dict:
        track = {**self.track(tid), **changes}
        write_json(self.dir(tid) / "track.json", track)
        return track

    def file(self, track: dict) -> Path:
        path = self.dir(track["id"]) / (track.get("file") or "")
        if not track.get("file") or not path.is_file():
            raise FactoryError("Bài nhạc chưa sẵn sàng")
        return path

    def new(self, **fields: object) -> dict:
        tid = new_id()
        folder = self.dir(tid)
        folder.mkdir(parents=True, exist_ok=True)
        track = {"id": tid, "created": time.time(), "status": "working", "step": "", "error": None, **fields}
        write_json(folder / "track.json", track)
        return track

    def delete(self, tid: str) -> None:
        shutil.rmtree(self.dir(tid), ignore_errors=True)

    def add_upload(self, filename: str, stream, size: int) -> dict:
        ext = Path(filename).suffix.lower()
        if ext not in audio.AUDIO_EXTS:
            raise FactoryError("Nhạc phải là MP3, WAV, M4A, AAC, OGG, FLAC (hoặc video có tiếng)")
        if not 0 < size <= MAX_UPLOAD:
            raise FactoryError("File nhạc tối đa 200 MB")
        name = _SAFE.sub("", Path(filename).stem).strip()[:60] or "Bài nhạc"
        track = self.new(name=name, source="upload", step="Đang tải lên")
        dest = self.dir(track["id"]) / f"goc{ext}"
        left = size
        with dest.open("wb") as fh:
            while left > 0:
                chunk = stream.read(min(1 << 20, left))
                if not chunk:
                    break
                fh.write(chunk)
                left -= len(chunk)
        if left:
            self.delete(track["id"])
            raise FactoryError("Tải nhạc lên bị ngắt giữa chừng")
        return self.update(track["id"], file=dest.name, step="Đang nghe nhịp")

    def analyse(self, tid: str) -> dict:
        """Beat grid + sections of an uploaded song (CPU, a few seconds)."""
        track = self.track(tid)
        try:
            info = audio.analyse(self.file(track))
        except FactoryError as exc:
            self.update(tid, status="failed", step="", error=str(exc)[:300])
            raise
        return self.update(tid, status="ready", step="", error=None, **info)


# ---- composing ------------------------------------------------------------------------------
def guess_style(brief: str) -> str:
    text = (brief or "").lower()
    return next((style for style, words in MOOD_STYLE if re.search(words, text)), "pop")


def _key(value: object) -> int:
    text = str(value or "").strip()
    if not text or text[0].upper() not in synth.NOTE_NAMES:
        return 9
    pc = synth.NOTE_NAMES[text[0].upper()] + (1 if "#" in text[1:3] else -1 if text[1:2] == "b" else 0)
    return pc % 12


def fit_bars(sections: list[dict], target_bars: int) -> list[dict]:
    """Stretch / shrink the form to about `target_bars`: repeat or drop middle sections,
    keeping the intro, the outro and at least one high section."""
    secs = [dict(s) for s in sections]
    total = lambda: sum(s["bars"] for s in secs)  # noqa: E731
    middle = secs[1:-1] if len(secs) > 2 else secs
    # a longer song repeats verse -> chorus pairs (never five choruses in a row)
    cycle = [s for s in middle if s["level"] != "low"] or middle
    if len(cycle) > 1 and cycle[0]["level"] == "high":
        cycle = cycle[1:] + cycle[:1]
    guard = 0
    while total() < target_bars - 2 and cycle and guard < 40:
        secs.insert(len(secs) - 1 if len(secs) > 2 else len(secs), dict(cycle[guard % len(cycle)]))
        guard += 1
    while total() > target_bars + 2 and len(secs) > 3 and guard < 80:
        guard += 1
        idx = next((i for i in range(len(secs) - 2, 0, -1)
                    if not (secs[i]["level"] == "high" and sum(x["level"] == "high" for x in secs) == 1)), None)
        if idx is None:
            break
        secs.pop(idx)
    inner = secs[1:-1] if len(secs) > 2 else secs
    while total() < target_bars - 2 and guard < 120:   # fine tune: lengthen the middle (verses first)
        guard += 1
        grow = sorted((s for s in inner if s["bars"] < 16), key=lambda s: (s["level"] == "high", s["bars"]))
        if not grow:
            break
        grow[0]["bars"] += 4 if target_bars - total() >= 3 else 2
    overflow = total() - target_bars
    for s in secs[::-1]:                      # ... or shorten long sections
        while overflow >= 3 and s["bars"] > 4:
            s["bars"] -= 4 if overflow >= 4 else 2
            overflow = total() - target_bars
    for s in (secs[0], secs[-1]) if len(secs) > 2 else ():   # very short songs: 2-bar intro / outro
        if total() - target_bars >= 2 and s["bars"] > 2:
            s["bars"] = 2
    return secs


def normalize_score(raw: dict, style: str, seconds: float, seed: int) -> dict:
    """Muse / Claude's score -> a playable one inside our ranges."""
    style = style if style in synth.STYLES else (raw.get("style") if raw.get("style") in synth.STYLES else "pop")
    lo, hi = synth.STYLES[style]["bpm"]
    try:
        bpm = int(round(float(raw.get("bpm") or 0)))
    except (TypeError, ValueError):
        bpm = 0
    bpm = bpm if lo <= bpm <= hi else (lo + hi) // 2
    minor = raw.get("minor") if isinstance(raw.get("minor"), bool) else synth.STYLES[style]["minor"]
    sections = []
    for s in raw.get("sections") or []:
        if not isinstance(s, dict):
            continue
        level = s.get("level") if s.get("level") in LEVELS else "mid"
        try:
            bars = max(2, min(16, int(s.get("bars") or 8)))
        except (TypeError, ValueError):
            bars = 8
        chords = [str(c)[:8] for c in s.get("chords") or [] if str(c).strip()][:8]
        sections.append({"name": str(s.get("name") or "")[:30], "bars": bars, "level": level, "chords": chords})
    if len(sections) < 2 or not any(s["level"] == "high" for s in sections):
        return fallback_score(str(raw.get("title") or ""), style, seconds, seed, minor=minor, bpm=bpm, key=_key(raw.get("key")))
    bar = 240.0 / bpm
    target = max(4, round((seconds - synth.TAIL) / bar))
    return {"title": str(raw.get("title") or "")[:60], "style": style, "bpm": bpm, "key": _key(raw.get("key")),
            "minor": minor, "mood": str(raw.get("mood") or "")[:200], "seed": seed,
            "sections": fit_bars(sections, target)}


def fallback_score(brief: str, style: str, seconds: float, seed: int, *, minor: bool | None = None,
                   bpm: int = 0, key: int | None = None) -> dict:
    """A sound pop form without the writer: intro, verses, choruses, bridge, outro."""
    rng = random.Random(seed)
    lo, hi = synth.STYLES[style]["bpm"]
    bpm = bpm if lo <= bpm <= hi else rng.randint(lo, hi)
    minor = synth.STYLES[style]["minor"] if minor is None else minor
    loops = LOOPS["minor" if minor else "major"]
    verse, chorus = rng.choice(loops), rng.choice(loops)
    sections = [{"name": n, "bars": b, "level": lvl, "chords": chorus if lvl == "high" else verse}
                for n, b, lvl in TEMPLATE]
    target = max(4, round((seconds - synth.TAIL) / (240.0 / bpm)))
    return {"title": brief[:60] or "Nhạc nền", "style": style, "bpm": bpm,
            "key": rng.choice((0, 2, 4, 5, 7, 9)) if key is None else key, "minor": minor, "mood": "",
            "seed": seed, "sections": fit_bars(sections, target)}


def plan_score(client: MuseClient, brief: str, style: str, seconds: float, seed: int) -> tuple[dict, str]:
    """(score, warning). The writer picks tempo, key and chords; a failure falls back."""
    style_line = (f"\nPhong cách bắt buộc: {style} ({synth.STYLES[style]['label']})." if style in synth.STYLES
                  else "\nTự chọn phong cách hợp nhất.")
    try:
        text = client.chat(SCORE_PROMPT.format(brief=brief[:800], seconds=int(seconds), style_line=style_line,
                                               styles="|".join(synth.STYLES)))
        raw = extract_json(text)
        chosen = style if style in synth.STYLES else str(raw.get("style") or guess_style(brief))
        return normalize_score(raw, chosen, seconds, seed), ""
    except (ApiError, FactoryError) as exc:
        chosen = style if style in synth.STYLES else guess_style(brief)
        return (fallback_score(brief, chosen, seconds, seed),
                f"AI chưa soạn được ({vi_reason(str(exc))}), đã dùng khung bài chuẩn.")


def score_grid(score: dict) -> dict:
    """Exact beats, bars, levels and sections of a composed song."""
    beat = 60.0 / score["bpm"]
    bars, sections, levels, t = [], [], [], 0.0
    energy = {"low": 0.2, "mid": 0.55, "high": 0.9}
    for s in score["sections"]:
        start = t
        for _ in range(s["bars"]):
            bars.append(round(t, 3))
            levels.append(energy[s["level"]])
            t += 4 * beat
        sections.append({"start": round(start, 3), "end": round(t, 3), "energy": energy[s["level"]],
                         "level": s["level"], "name": s.get("name") or audio.SECTION_NAMES[s["level"]],
                         "bars": s["bars"]})
    seconds = t + synth.TAIL
    sections[-1]["end"] = round(seconds, 3)
    beats = [round(i * beat, 3) for i in range(int(seconds / beat) + 1)]
    return {"seconds": round(seconds, 3), "bpm": float(score["bpm"]), "beats": beats, "bars": bars,
            "levels": levels, "sections": sections}


GUIDE = "giai-dieu.m4a"
SUNG = "bai-hat.m4a"
TAKE = "giong-thu"
DRY = "giong-chinh.wav"
MAX_TAKE = 300 * 1024 * 1024


def compose(lib: MusicLibrary, client: MuseClient, tid: str) -> dict:
    """Write the score (and lyrics), play it, master it (background chore)."""
    track = lib.track(tid)
    try:
        lib.update(tid, step="AI đang soạn khung bài")
        score, warning = plan_score(client, track.get("brief") or "", track.get("style") or "",
                                    float(track.get("want_seconds") or 60), int(track.get("seed") or 1))
        extra: dict = {}
        if track.get("sing"):
            score = lyrics.ensure_verse({**score, "vocal": True})
            if (track.get("lyrics_text") or "").strip():
                sections, note = lyrics.from_text(track["lyrics_text"], score), ""
            else:
                lib.update(tid, step="AI đang viết lời bài hát", score=score)
                sections, note = lyrics.write(client, score, track.get("brief") or "")
            warning = " ".join(x for x in (warning, note) if x)
            extra = {"lyrics": sections, "lines": lyrics.melody(score, sections, track.get("voice") or "nu")}
        lib.update(tid, step="Đang chơi nhạc cụ", score=score, warning=warning,
                   name=track.get("name") or score["title"] or "Nhạc nền", **extra)
        folder = lib.dir(tid) / "stems"
        stems, seconds = synth.render_stems(score, folder)
        lib.update(tid, step="Đang trộn và master")
        synth.master(stems, lib.dir(tid) / "nhac.m4a", seconds, score["style"])
        if extra:
            lib.update(tid, step="Đang làm giai điệu mẫu cho ca sĩ")
            _guide(lib, tid, stems, extra["lines"], seconds, score["style"])
        shutil.rmtree(folder, ignore_errors=True)
        return lib.update(tid, status="ready", step="", error=None, file="nhac.m4a", **score_grid(score))
    except Exception as exc:  # shown on the track with a retry button
        lib.update(tid, status="failed", step="", error=vi_reason(str(exc))[:300])
        raise


def _guide(lib: MusicLibrary, tid: str, stems: dict, lines: list[dict], seconds: float, style: str) -> None:
    folder = lib.dir(tid) / "stems"
    with_melody = {**stems, "melody": synth.melody_stem(lines, seconds, folder)}
    synth.master(with_melody, lib.dir(tid) / GUIDE, seconds, style)
    lib.update(tid, guide=GUIDE)


def set_lyrics(lib: MusicLibrary, tid: str, text: str, voice: str = "") -> dict:
    """New lyrics for a composed song: melody, instrumental (no lead hook) and guide again; a
    recorded voice is re-tuned to the new melody (background chore)."""
    track = lib.track(tid)
    score = lyrics.ensure_verse({**(track.get("score") or {}), "vocal": True})
    voice = voice if voice in lyrics.VOICES else track.get("voice") or "nu"
    sections = lyrics.from_text(text, score)
    lines = lyrics.melody(score, sections, voice)
    lib.update(tid, status="working", step="Đang làm lại giai điệu theo lời mới", sing=True, voice=voice,
               score=score, lyrics=sections, lines=lines, lyrics_text=text[:6000])
    folder = lib.dir(tid) / "stems"
    try:
        stems, seconds = synth.render_stems(score, folder)
        synth.master(stems, lib.dir(tid) / "nhac.m4a", seconds, score["style"])
        _guide(lib, tid, stems, lines, seconds, score["style"])
    except Exception as exc:
        lib.update(tid, status="failed", step="", error=vi_reason(str(exc))[:300])
        raise
    finally:
        shutil.rmtree(folder, ignore_errors=True)
    track = lib.update(tid, status="ready", step="", error=None, **score_grid(score))
    if (track.get("vocal") or {}).get("take"):
        return sing(lib, tid)
    return track


def check_lyrics(track: dict, text: str) -> None:
    """Raise before the chore starts: only composed songs get lyrics, and text is needed."""
    if not (track.get("score") or {}).get("sections"):
        raise FactoryError("Chỉ bài do AI soạn mới thêm lời được")
    lyrics.from_text(text, track["score"])


def save_take(lib: MusicLibrary, tid: str, filename: str, stream, size: int, offset: float, strength: str) -> dict:
    """A recorded / uploaded voice for this song (streamed to disk); `sing` processes it."""
    track = lib.track(tid)
    if track.get("status") != "ready":
        raise FactoryError("Bài nhạc chưa sẵn sàng")
    ext = Path(filename).suffix.lower()
    if ext not in audio.AUDIO_EXTS:
        raise FactoryError("Giọng hát phải là MP3, WAV, M4A, AAC, OGG, WEBM (hoặc video có tiếng)")
    if not 0 < size <= MAX_TAKE:
        raise FactoryError("File giọng hát tối đa 300 MB")
    for old in lib.dir(tid).glob(TAKE + ".*"):
        old.unlink(missing_ok=True)
    dest = lib.dir(tid) / f"{TAKE}{ext}"
    left = size
    with dest.open("wb") as fh:
        while left > 0 and (chunk := stream.read(min(1 << 20, left))):
            fh.write(chunk)
            left -= len(chunk)
    if left:
        dest.unlink(missing_ok=True)
        raise FactoryError("Tải giọng hát lên bị ngắt giữa chừng")
    state = {"take": dest.name, "offset": round(max(-2.0, min(5.0, offset)), 3),
             "strength": strength if strength in vocal.STRENGTHS else "vua", "status": "working",
             "step": "Đang chờ", "error": None}
    return lib.update(tid, vocal=state)


def sing(lib: MusicLibrary, tid: str, *, offset: float | None = None, strength: str | None = None) -> dict:
    """Align, tune and mix the saved take (background chore)."""
    track = lib.track(tid)
    state = dict(track.get("vocal") or {})
    if not state.get("take"):
        raise FactoryError("Chưa có giọng hát cho bài này")
    if offset is not None:
        state["offset"] = round(max(-2.0, min(5.0, offset)), 3)
    if strength in vocal.STRENGTHS:
        state["strength"] = strength
    folder = lib.dir(tid)

    def say(step: str) -> None:
        state.update(status="working", step=step, error=None)
        lib.update(tid, vocal=dict(state))
    try:
        seconds = float(track.get("seconds") or audio.seconds_of(lib.file(track)))
        say("Đang căn giọng hát vào nhạc")
        raw = vocal.prepare(folder / state["take"], folder / "giong.wav", seconds, float(state.get("offset") or 0))
        if not vocal.has_voice(raw):
            raise FactoryError("File gần như không có tiếng, hãy thu lại gần micro hơn")
        score = track.get("score") or {}
        pcs = vocal.scale_pcs(int(score.get("key") or 0), lyrics.scale_of(score)) if score else list(range(12))
        notes = [n for line in track.get("lines") or [] for n in line["notes"]]
        if notes and not state.get("aligned"):       # once per take: a manual nudge later is kept
            say("Đang căn giọng khớp từng chữ với giai điệu")
            shift = vocal.auto_offset(audio.decode(raw, vocal.RATE, "", seconds + 1), notes)
            state.update(aligned=True, auto_shift=shift)
            if shift:
                state["offset"] = round(float(state.get("offset") or 0) + shift, 3)
                raw = vocal.prepare(folder / state["take"], raw, seconds, state["offset"])
        say("Đang chỉnh cao độ theo giai điệu")
        vocal.tune(raw, folder / DRY, seconds, vocal.STRENGTHS[state.get("strength") or "vua"],
                   notes=notes or None, pcs=pcs)
        say("Đang trộn giọng với nhạc và master")
        vocal.mix_song(lib.file(track), folder / DRY, folder / SUNG, seconds)
        state.update(status="ready", step="", error=None, file=SUNG, dry=DRY, made=time.time())
        return lib.update(tid, vocal=state)
    except Exception as exc:
        state.update(status="failed", step="", error=vi_reason(str(exc))[:300])
        lib.update(tid, vocal=state)
        raise


def drop_vocal(lib: MusicLibrary, tid: str) -> dict:
    folder = lib.dir(tid)
    for name in (SUNG, DRY, "giong.wav"):
        (folder / name).unlink(missing_ok=True)
    for old in folder.glob(TAKE + ".*"):
        old.unlink(missing_ok=True)
    return lib.update(tid, vocal=None)


def sung_file(lib: MusicLibrary, track: dict) -> Path | None:
    """The finished song with the singer's voice, when there is one."""
    state = track.get("vocal") or {}
    path = lib.dir(track["id"]) / SUNG
    return path if state.get("status") == "ready" and path.is_file() else None


def dry_file(lib: MusicLibrary, track: dict) -> Path | None:
    """The tuned voice alone (lip-sync reference for the music video)."""
    state = track.get("vocal") or {}
    path = lib.dir(track["id"]) / DRY
    return path if state.get("status") == "ready" and path.is_file() else None


def new_song(lib: MusicLibrary, brief: str, style: str, seconds: object, name: str = "", *,
             sing: bool = False, voice: str = "nu", lyrics_text: str = "") -> dict:
    brief = (brief or "").strip()[:800]
    lyrics_text = (lyrics_text or "").strip()[:6000] if sing else ""
    if not brief and lyrics_text:
        brief = "Bài hát theo lời: " + " / ".join(lyrics_text.splitlines()[:2])[:200]
    if not brief:
        raise FactoryError("Hãy mô tả bài nhạc bạn muốn (cảm xúc, dùng cho video gì)")
    try:
        want = max(MIN_SECONDS, min(MAX_SECONDS, int(float(seconds))))  # type: ignore[arg-type]
    except (TypeError, ValueError):
        want = 60
    style = style if style in synth.STYLES else ""
    extra = {"sing": True, "voice": voice if voice in lyrics.VOICES else "nu", "lyrics_text": lyrics_text} if sing else {}
    return lib.new(name=(name or "").strip()[:60], source="ai", brief=brief, style=style, want_seconds=want,
                   seed=random.randint(1, 10 ** 6), step="Đang chờ", **extra)


def styles() -> list[dict]:
    return [{"key": k, "label": v["label"]} for k, v in synth.STYLES.items()]
