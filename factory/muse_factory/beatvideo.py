"""Videos made from sound.

Music video ("mv"): a library song is cut into shots on bar lines (shorter shots where the
song is big, longer where it is calm), the writer gives every shot a picture that fits its
section, Muse renders each shot (the matching slice of the song rides along as [音频1] so the
motion follows the rhythm, library characters are locked), and the clips are cut to exactly
their shot length and laid on the song: every cut lands on a beat.

Voice video ("gn"): a voice recording is split at its pauses into pieces of at most 9 s; each
piece is one Muse clip of the speaker saying exactly that audio ([音频1], lip sync), and the
original recording runs under the joined clips, so picture and voice stay in sync.

Singer ("singer" in an mv project, a song with lyrics): shots that carry a sung line show the
singer (the first locked character) singing exactly those words. "voice" = lip sync to the
tuned recorded voice ([音频1] = that slice of the dry vocal, the finished mix plays under the
video); "muse" = Muse sings it ([音频1] = the guide: accompaniment + melody), and the singing
of every clip is pulled out, tuned to the key and mixed over the instrumental (`muse_vocal`).

Face lock ("khoá mặt", like films): a clip keeps the face it starts from far better than a face
it has to draw from reference photos, so every music-video shot that shows a library character
(named in the shot, or the singer singing) and every voice piece that does not continue the
previous one starts from a still drawn from the face photos (`draw_keyframe`, redrawn while the
face checker finds it drifted). Voice videos re-anchor on a fresh still every MAX_CHAIN pieces.

A project lives next to its batch: output/<mv|gn>-<id>/project.json.
"""

from __future__ import annotations

import math
import os
import re
import time
from pathlib import Path
from typing import Callable

from . import audio, lyrics, vocal
from .characters import _wait_image, lock_block
from .client import ApiError, MuseClient, reference_for_api
from .errors import FactoryError, vi_reason
from .jobs import JobSpec
from .jsonfile import read_json, write_json
from .media import SIZES, _ffmpeg, finish_video, probe, write_srt
from .writer import extract_json

KINDS = {"mv": "Video theo nhạc", "gn": "Video theo giọng nói"}
SINGERS = {"": "Không ai hát", "muse": "AI ca sĩ hát", "voice": "Hát nhép giọng đã thu"}
PROJECT = "project.json"
SHOT_MAX = 9.5          # a shot fits one Muse clip (10 s) with a little slack
PACES = {"cham": (5.5, 9.0), "vua": (3.2, 6.5), "nhanh": (1.8, 4.0)}   # shot seconds: big .. calm sections
MAX_CLIPS = 120
WRITE_CHUNK = 24        # shots per writer call
LEVEL_VI = {"low": "đoạn lắng, nhẹ", "mid": "đoạn vừa, đang lên", "high": "cao trào, bùng nổ"}
FPS = 24
CAMERAS = ("cận mặt, nhìn vào ống kính", "trung cảnh ngang ngực", "cận mặt hơi nghiêng 3/4",
           "trung cảnh, máy đẩy chậm vào", "cận mặt, máy trượt ngang nhẹ")
MAX_CHAIN = 4           # voice pieces chained from the previous frame before a fresh face-locked start
KEY_TRIES = 3           # redraw a face-lock still whose face drifted (best kept), when faces can be scored
KEY_MATCH = 0.36
KEYFRAME_PROMPT = ("Ảnh tĩnh điện ảnh, ảnh chụp thật sắc nét: khung hình mở đầu của một cảnh quay, khung {aspect}. "
                   "Gương mặt rõ, đủ sáng, nhìn thấy trọn khuôn mặt. {body}")
FRAME_LINE = ("KHUNG MỞ ĐẦU: video bắt đầu đúng từ khung hình [图1] (cùng người, cùng gương mặt, cùng trang phục, "
              "cùng bối cảnh) rồi mới chuyển động; gương mặt giữ y như [图1] suốt cảnh.")
_SING = re.compile(r"(?<!\w)(hát|ca sĩ|hát nhép|lip ?sync|trình diễn|biểu diễn|cover|rap)(?!\w)", re.IGNORECASE)


def project_path(batch_folder: Path) -> Path:
    return batch_folder / PROJECT


def read_project(batch_folder: Path) -> dict:
    return read_json(project_path(batch_folder))  # type: ignore[return-value]


def save_project(batch_folder: Path, project: dict) -> dict:
    write_json(project_path(batch_folder), project)
    return project


# ---- music video: shots on the beat ------------------------------------------------------
def cut_plan(grid: dict, pace: str = "vua", start: float = 0.0, end: float | None = None,
             max_clips: int = MAX_CLIPS) -> list[dict]:
    """Shots (start, end, energy, level, section) that begin and end on bar lines and never
    cross a section change. Busy sections get short shots, calm ones long shots."""
    seconds = float(grid["seconds"])
    end = seconds if end is None or end <= 0 else min(seconds, end)
    bars = [b for b in grid.get("bars") or [] if b < end - 0.5]
    if not bars:
        raise FactoryError("Bài nhạc chưa có nhịp, hãy phân tích lại")
    start_bar = min(bars, key=lambda b: (b < start - 0.25, abs(b - start)))
    lines = [b for b in bars if b >= start_bar - 1e-6]
    bar_len = (lines[-1] - lines[0]) / (len(lines) - 1) if len(lines) > 1 else 240.0 / float(grid.get("bpm") or 120)
    sections = grid.get("sections") or [{"start": 0.0, "end": seconds, "energy": 0.5, "level": "mid", "name": ""}]
    levels = grid.get("levels") or []
    all_bars = grid.get("bars") or []

    def section_at(t: float) -> dict:
        return next((s for s in sections if s["start"] - 1e-3 <= t < s["end"]), sections[-1])

    def energy_at(t: float) -> float:
        k = max(0, min(len(levels) - 1, next((i for i, b in enumerate(all_bars) if b > t + 1e-3), len(all_bars)) - 1))
        return float(levels[k]) if levels else float(section_at(t).get("energy") or 0.5)

    stretch = 1.0
    for _ in range(8):
        hi, lo = (x * stretch for x in PACES.get(pace, PACES["vua"]))
        shots: list[dict] = []
        i = 0
        stop = len(lines)
        while i < stop:
            t0 = lines[i]
            sec = section_at(t0)
            e = energy_at(t0)
            want = lo - (lo - hi) * e          # calm -> lo (long), big -> hi (short)
            n = max(1, int(want / bar_len + 0.3))   # lean short: a chorus shot of 1.7 bars -> 1 bar
            while n > 1 and n * bar_len > SHOT_MAX:
                n -= 1
            j = i + 1
            while j < stop and j - i < n and section_at(lines[j]) is sec:
                j += 1
            t1 = lines[j] if j < stop else end
            if t1 - t0 > SHOT_MAX:             # very slow songs: a bar longer than one clip
                t1 = t0 + bar_len / 2 if bar_len / 2 <= SHOT_MAX else t0 + SHOT_MAX
                lines.insert(i + 1, t1)
                stop += 1
                j = i + 1
            if t1 - t0 >= 0.6:
                shots.append({"start": round(t0, 3), "end": round(t1, 3), "energy": round(e, 2),
                              "level": sec.get("level") or audio.level_name(e), "section": sec.get("name") or ""})
            elif shots:                       # a scrap at the very end joins the last shot
                shots[-1]["end"] = round(t1, 3)
            i = j
        if len(shots) <= max_clips:
            break
        stretch *= len(shots) / max_clips * 1.05
    for n, s in enumerate(shots, start=1):
        s["i"] = n
    return shots[:max_clips]


SHOTS_PROMPT = """Bạn là đạo diễn MV. Ý tưởng video: "{brief}"
{cast}Bài nhạc {bpm} BPM. Viết đúng {n} cảnh quay (cảnh {first} đến {last}), mỗi cảnh một câu tiếng Việt
2-3 dòng: ai/cái gì, làm gì, ở đâu, ánh sáng, góc máy và chuyển động máy. Mỗi cảnh hợp với đoạn nhạc của nó:
{rows}
Quy tắc: cao trào thì hành động mạnh, máy chuyển động nhanh, cảnh rộng hoặc cận cực; đoạn lắng thì chậm, tĩnh,
chi tiết cảm xúc. Câu chuyện đi theo thứ tự, liền mạch, không lặp cảnh. Gọi nhân vật đúng tên. Không chữ, không
logo. {sing}
Trả về DUY NHẤT JSON: {{"shots": ["cảnh {first}", "..."]}}"""


def write_shots(client: MuseClient, brief: str, shots: list[dict], cast: list[str], bpm: float,
                sing: bool, sung: dict[int, str] | None = None) -> tuple[list[str], str]:
    """(one picture per shot, warning). Chunked; any chunk that fails gets the fallback.
    `sung` = shot number -> the words sung in it (songs with a singer)."""
    out: list[str] = []
    warning = ""
    sung = sung or {}
    cast_line = f"Nhân vật: {', '.join(cast)} (đã có ảnh khoá mặt).\n" if cast else ""
    if sung:
        singer = cast[0] if cast else "ca sĩ"
        sing_line = (f"Cảnh có ghi 'hát' là lúc {singer} đang hát đúng câu đó: quay {singer} cận hoặc trung cảnh, thấy rõ "
                     f"miệng, biểu cảm theo lời; các cảnh khác là hình ảnh minh hoạ câu chuyện của lời bài hát.")
    else:
        sing_line = ("Nhân vật chính hát nhép theo bài ở các cảnh cận và trung." if sing
                     else "Không ai hát hay nói, chỉ có hình ảnh theo nhạc.")
    for k in range(0, len(shots), WRITE_CHUNK):
        part = shots[k:k + WRITE_CHUNK]
        rows = "\n".join(f"{s['i']}. {s['end'] - s['start']:.1f}s, {s['section']} ({LEVEL_VI[s['level']]})"
                         + (f', hát: "{sung[s["i"]]}"' if s["i"] in sung else "") for s in part)
        try:
            data = extract_json(client.chat(SHOTS_PROMPT.format(
                brief=brief[:900], cast=cast_line, bpm=round(bpm), n=len(part), first=part[0]["i"],
                last=part[-1]["i"], rows=rows, sing=sing_line)))
            texts = [str(x).strip() for x in data.get("shots") or [] if str(x).strip()]
        except (ApiError, FactoryError) as exc:
            texts = []
            warning = f"AI chưa viết được cảnh ({vi_reason(str(exc))}), đã dùng ý tưởng gốc cho các cảnh."
        for n, s in enumerate(part):
            out.append(texts[n][:900] if n < len(texts) else fallback_shot(brief, s, len(out)))
    return out, warning


def fallback_shot(brief: str, shot: dict, n: int) -> str:
    moves = {"low": ("máy đứng yên, chuyển động chậm, ánh sáng dịu", "cận chi tiết cảm xúc, máy trôi nhẹ"),
             "mid": ("trung cảnh, máy trượt ngang theo nhân vật", "máy đẩy chậm vào, nhịp đều"),
             "high": ("góc rộng, máy bay vòng nhanh quanh nhân vật", "cận mạnh, máy rung theo nhịp, chuyển động dứt khoát")}
    move = moves[shot["level"]][n % 2]
    return f"{brief[:500].rstrip(' .!?')}. {move[0].upper()}{move[1:]}."


def sung_words(lines: list[dict], shot: dict) -> str:
    """The words sung inside one shot (whole lines that start in it, or the line running through it)."""
    inside = [ln for ln in lines if shot["start"] - 0.05 <= ln["notes"][0]["t"] < shot["end"] - 0.3]
    if not inside:
        inside = [ln for ln in lyrics.lines_between(lines, shot["start"], shot["end"])][:1]
    return " / ".join(ln["text"] for ln in inside)


def singer_line(who: str, words: str, mode: str, voice_label: str, bpm: float) -> str:
    if mode == "voice":
        return (f"CA SĨ HÁT NHÉP: {who} đang hát, khẩu hình khớp từng chữ với giọng hát trong [音频1]: «{words}». "
                f"Miệng mở rõ theo nguyên âm, ngân dài ở cuối câu, hơi thở và cảm xúc theo giọng hát; ngoài {who} "
                f"không ai hát hay nói.")
    return (f"CA SĨ HÁT: {who} cất tiếng hát thật ({voice_label.lower()}, hát hay, tròn vành rõ chữ) đúng lời: «{words}». "
            f"[音频1] là nhạc đệm có giai điệu mẫu của đoạn này: hát đúng giai điệu, đúng nhịp {round(bpm)} BPM "
            f"của [音频1], ngân dài cuối câu. Chỉ nghe tiếng hát của {who}, rõ và gần micro; ngoài {who} không ai hát hay nói.")


def mv_specs(project: dict, shots: list[dict], texts: list[str], people: list, mode: str,
             song: Path, refs_dir: Path, aspect: str, rhythm: bool, *, lines: list[dict] | None = None,
             singer_ref: Path | None = None, keyframes: dict[int, Path] | None = None) -> list[JobSpec]:
    """One job per shot: picture + rhythm + lock; [音频1] = that slice of the song.
    With a singer, sung shots send `singer_ref` (guide or dry voice) instead and sing the words."""
    specs = []
    sing = bool(project.get("sing"))
    singer = project.get("singer") or ""
    who = (project.get("cast") or ["Ca sĩ"])[0]
    voice_label = lyrics.VOICES.get(project.get("voice") or "nu", lyrics.VOICES["nu"])[0]
    faces, locks = lock_block(people, 0, mode)
    for shot, text in zip(shots, texts):
        length = shot["end"] - shot["start"]
        refs: list[str] = []
        lines_out = [text]
        words = sung_words(lines or [], shot) if singer and lines else ""
        if words and singer_ref is not None:
            ref = audio.cut(singer_ref, refs_dir / f"hat-{shot['i']:03d}.m4a", shot["start"], length, fade=0.02)
            refs.append(str(ref))
            lines_out.append(singer_line(who, words, singer, voice_label, float(project.get("bpm") or 0)))
        elif singer and lines:
            if rhythm:
                ref = audio.cut(song, refs_dir / f"nhac-{shot['i']:03d}.m4a", shot["start"], length, fade=0.02)
                refs.append(str(ref))
            lines_out.append(f"NHẠC DẠO: {'[音频1] là đoạn nhạc của cảnh này, ' if rhythm else ''}không ai hát hay nói ở "
                             f"cảnh này; chuyển động người và máy quay theo nhịp {round(project.get('bpm') or 0)} BPM "
                             f"({LEVEL_VI[shot['level']]}).")
        elif rhythm:
            ref = audio.cut(song, refs_dir / f"nhac-{shot['i']:03d}.m4a", shot["start"], length, fade=0.02)
            refs.append(str(ref))
            lines_out.append(f"NHỊP NHẠC: [音频1] là đoạn nhạc của cảnh này ({round(project.get('bpm') or 0)} BPM, "
                             f"{LEVEL_VI[shot['level']]}): chuyển động người và máy quay theo đúng nhịp [音频1]."
                             + (" Nhân vật hát nhép khớp lời trong [音频1]." if sing else
                                " [音频1] chỉ để bắt nhịp, không ai hát hay nói."))
        else:
            lines_out.append(f"NHỊP: {round(project.get('bpm') or 0)} BPM, {LEVEL_VI[shot['level']]}; chuyển động theo nhịp.")
        frame = (keyframes or {}).get(shot["i"])
        shot_faces, shot_locks = (lock_block(people, 1, mode) if frame else (faces, locks))
        if frame:
            refs.append(str(frame))
            lines_out.insert(1, FRAME_LINE)
        lines_out.extend(shot_locks)
        lines_out.append("Không chữ, không phụ đề, không logo, không hình mờ.")
        specs.append(JobSpec(job_id=f"c{shot['i']:03d}", prompt="\n\n".join([lines_out[0], "\n".join(lines_out[1:])]),
                             aspect=aspect, duration=min(10, max(3, math.ceil(length + 0.6))),
                             images=tuple(refs) + tuple(shot_faces), order=shot["i"]))
    return specs


# ---- face lock -------------------------------------------------------------------------------
def named(text: str, names: list[str]) -> list[str]:
    """Cast names written in a shot (whole words, any case)."""
    low = (text or "").lower()
    return [n for n in names if n and re.search(rf"(?<!\w){re.escape(n.lower())}(?!\w)", low)]


def mv_face_targets(shots: list[dict], texts: list[str], cast: list[str], lines: list[dict] | None,
                    singer: str) -> dict[int, list[str]]:
    """Shot number -> the cast members it shows: those named in its picture, plus the singer
    (first cast member) in every shot where a line is sung. Shots without the cast: none."""
    out: dict[int, list[str]] = {}
    for shot, text in zip(shots, texts):
        who = named(text, cast)
        if singer and cast and lines and sung_words(lines, shot) and cast[0] not in who:
            who.insert(0, cast[0])
        if who:
            out[shot["i"]] = who
    return out


def voice_anchors(count: int, chain: bool) -> list[int]:
    """Voice pieces (1-based) that start fresh from a face-locked still instead of the previous
    piece's last frame: the first, then one every MAX_CHAIN + 1 pieces (all of them unchained)."""
    if not chain:
        return list(range(1, count + 1))
    return [n for n in range(1, count + 1) if (n - 1) % (MAX_CHAIN + 1) == 0]


def anchor_line(names: list[str], token: str) -> str:
    who = ", ".join(names)
    return (f"NGOẠI HÌNH CỐ ĐỊNH CẢ VIDEO: {who} giữ y nguyên kiểu tóc, màu tóc, trang phục, phụ kiện và trang điểm "
            f"như trong {token} (trừ khi cảnh ghi rõ đổi trang phục); chỉ lấy người trong {token}, không lấy bối "
            f"cảnh, ánh sáng hay tư thế của {token}.")


def pick_anchor(jobs: dict[int, tuple[str, list]]) -> int | None:
    """The shot whose still sets the look for all the others: the one showing the most people
    (earliest on a tie), so every character's hair and outfit appear in it."""
    return max(sorted(jobs), key=lambda i: len(jobs[i][1]), default=None) if jobs else None


def draw_keyframe(client: MuseClient, body: str, people: list, mode: str, aspect: str, dest: Path, *,
                  score: Callable[[Path], float | None] | None = None, anchor: tuple[Path, list[str]] | None = None,
                  poll: Callable[[float], object] = time.sleep, timeout: float = 600) -> tuple[Path, float | None]:
    """A first frame drawn by Muse from the face photos; with `score` (face likeness, None =
    cannot judge) a drifted still is redrawn up to KEY_TRIES times and the best one kept.
    `anchor` = (the project's first still, who is in it): its hair and outfit are copied, so a
    character looks the same in every shot, not only the same face."""
    faces, locks = lock_block(people, 0, mode)
    names = [x[0] for x in people]
    shared = [n for n in (anchor[1] if anchor else []) if n in names]
    if anchor and shared:
        faces = [*faces, str(anchor[0])]
        locks = [*locks, anchor_line(shared, f"[图{len(faces)}]")]
    prompt = KEYFRAME_PROMPT.format(aspect=aspect, body="\n".join([body.strip(), *locks]))
    dest.parent.mkdir(parents=True, exist_ok=True)
    refs = [reference_for_api(r, dest.parent) for r in faces]
    best: tuple[float, Path] | None = None
    for attempt in range(1, (KEY_TRIES if score else 1) + 1):
        out = dest.with_name(f"{dest.stem}-thu{attempt}{dest.suffix}")
        _wait_image(client, client.create_image(prompt, refs, aspect), out, poll, timeout)
        value = score(out) if score else None
        if value is None:
            best = (-1.0, out)
            break
        if best is None or value > best[0]:
            best = (value, out)
        if value >= KEY_MATCH:
            break
    assert best is not None
    best[1].replace(dest)
    for extra in dest.parent.glob(f"{dest.stem}-thu*"):
        extra.unlink(missing_ok=True)
    return dest, (best[0] if best[0] >= 0 else None)


# ---- voice video: lip-synced pieces --------------------------------------------------------
def split_sentences(text: str) -> list[str]:
    parts = re.split(r"(?<=[.!?…;:])\s+|\n+", (text or "").strip())
    return [p.strip() for p in parts if p.strip()]


def assign_lines(pieces: list[tuple[float, float]], transcript: str) -> list[str]:
    """Spread the transcript over the pieces by time (more seconds = more words)."""
    sentences = split_sentences(transcript)
    if not sentences or not pieces:
        return [""] * len(pieces)
    total_chars = sum(len(s) for s in sentences)
    total_time = pieces[-1][1] - pieces[0][0] or 1.0
    out: list[list[str]] = [[] for _ in pieces]
    seen = 0
    for s in sentences:
        mid = (seen + len(s) / 2) / total_chars * total_time + pieces[0][0]
        k = next((i for i, (a, b) in enumerate(pieces) if a <= mid < b), len(pieces) - 1)
        out[k].append(s)
        seen += len(s)
    return [" ".join(x) for x in out]


def voice_specs(pieces: list[tuple[float, float]], lines: list[str], voice: Path, refs_dir: Path,
                speaker: str, scene: str, people: list, mode: str, aspect: str, chain: bool,
                keyframes: dict[int, Path] | None = None) -> list[JobSpec]:
    """One lip-synced job per piece. A piece with a face-lock still starts from it ([图1]); the
    others continue from the previous piece's last frame when `chain` (also [图1])."""
    specs = []
    prev = ""
    keyframes = keyframes or {}
    anchors = set(voice_anchors(len(pieces), chain))
    for n, ((a, b), said) in enumerate(zip(pieces, lines), start=1):
        ref = audio.cut(voice, refs_dir / f"giong-{n:03d}.m4a", a, b - a)
        frame = keyframes.get(n)
        linked = chain and n > 1 and n not in anchors
        faces, locks = lock_block(people, 1 if linked or frame else 0, mode)
        who = speaker or "Nhân vật chính"
        words = f' Lời: "{said}".' if said else ""
        lines = [f"{scene.strip() or 'Một người nói chuyện tự nhiên với người xem.'} Góc máy: {CAMERAS[(n - 1) % len(CAMERAS)]}.",
                 f"NÓI THEO GIỌNG: {who} nói đúng lời trong [音频1], khẩu hình khớp từng âm tiết, bắt đầu nói ngay "
                 f"khung đầu và ngừng khi [音频1] ngừng; giọng, nhịp và cảm xúc như [音频1].{words} Ngoài {who} "
                 f"không ai nói, không nhạc nền.", *([FRAME_LINE] if frame else []), *locks,
                 "Biểu cảm và cử chỉ tay tự nhiên theo lời nói. Không chữ, không phụ đề, không logo."]
        job = f"p{n:03d}"
        specs.append(JobSpec(job_id=job, prompt="\n\n".join([lines[0], "\n".join(lines[1:])]), aspect=aspect,
                             duration=min(10, max(2, math.ceil(b - a + 0.3))),
                             images=(str(ref), *([str(frame)] if frame else []), *faces),
                             order=n, after=prev if linked else "", chain=linked))
        prev = job
    return specs


# ---- AI singer: the voice Muse sang in each clip ---------------------------------------------
def muse_vocal(clips: list[Path | None], spans: list[tuple[float, float]], sung: list[bool], score: dict,
               instrumental: Path, dest: Path, seconds: float, *, strength: float = 0.8) -> Path | None:
    """Pull the singing out of every sung clip (from the same head the picture uses), tune it
    to the song's key, lay it at its shot's time and mix it over the instrumental."""
    work = dest.parent / ".hat"
    work.mkdir(parents=True, exist_ok=True)
    pcs = vocal.scale_pcs(int(score.get("key") or 0), lyrics.scale_of(score))
    pieces: list[tuple[Path, float]] = []
    try:
        for n, (clip, (a, b), on) in enumerate(zip(clips, spans, sung), start=1):
            if not on or clip is None:
                continue
            raw = vocal.clip_voice(clip, work / f"{n:03d}.wav", head_skip(clip, b - a), b - a)
            if not vocal.has_voice(raw):
                continue
            pieces.append((vocal.tune(raw, work / f"{n:03d}-chinh.wav", b - a, strength, notes=None, pcs=pcs), a))
        if not pieces:
            return None
        voice = vocal.place(pieces, seconds, work / "giong.wav")
        return vocal.mix_song(instrumental, voice, dest, seconds)
    finally:
        for f in work.glob("*"):
            f.unlink(missing_ok=True)


# ---- assembly --------------------------------------------------------------------------------
def _frames(t: float) -> int:
    return int(round(t * FPS))


def exact_part(clip: Path, dest: Path, frames: int, aspect: str, head: float = 0.0) -> Path:
    """Exactly `frames` frames of a clip (house size, 24 fps, no sound); a clip shorter than
    that holds its last frame."""
    if dest.is_file() and dest.stat().st_mtime >= clip.stat().st_mtime:
        return dest
    width, height = SIZES.get(aspect, SIZES["9:16"])
    vf = (f"scale={width}:{height}:force_original_aspect_ratio=increase,crop={width}:{height},setsar=1,"
          f"fps={FPS},tpad=stop_mode=clone:stop_duration=4,trim=end_frame={frames},setpts=PTS-STARTPTS,format=yuv420p")
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.stem + ".tmp.mp4")
    _ffmpeg(["-ss", f"{head:.3f}", "-i", str(clip), "-an", "-vf", vf, "-c:v", "libx264", "-preset", "medium",
             "-crf", "18", "-r", str(FPS), "-video_track_timescale", "90000", str(tmp)], 600, "cắt cảnh theo nhịp")
    tmp.replace(dest)
    return dest


def head_skip(clip: Path, length: float) -> float:
    """Skip Muse's slow first frames when the clip has room to spare (music videos only)."""
    try:
        spare = probe(clip).seconds - length
    except ValueError:
        return 0.0
    return round(max(0.0, min(0.4, spare - 0.05)), 3)


def assemble(clips: list[Path | None], spans: list[tuple[float, float]], sound: Path, dest: Path,
             aspect: str, *, skip_head: bool, music_bed: Path | None = None,
             srt_lines: list[str] | None = None, burn: bool = False, polish: bool = False,
             cues: list[tuple[float, float, str]] | None = None) -> Path:
    """Clips cut to exactly their spans, joined, with `sound` (the song / the voice) from the
    first span's start. A missing clip is covered by the previous one held a little longer."""
    if not any(clips):
        raise FactoryError("Chưa có cảnh nào dựng xong")
    work = dest.parent / ".beat"
    parts: list[Path] = []
    origin = spans[0][0]
    last: Path | None = None
    for n, (clip, (a, b)) in enumerate(zip(clips, spans), start=1):
        frames = _frames(b - origin) - _frames(a - origin)
        if frames <= 0:
            continue
        src = clip or last
        if src is None:
            src = next(c for c in clips if c)
        head = head_skip(src, b - a) if skip_head and clip else 0.0
        parts.append(exact_part(src, work / f"{n:03d}-{src.stem}-{frames}-{int(head * 1000)}.mp4", frames, aspect, head))
        last = clip or last
    listing = work / "list.txt"
    listing.write_text("".join(f"file '{p.resolve().as_posix()}'\n" for p in parts), encoding="utf-8")
    total = (_frames(spans[-1][1] - origin)) / FPS
    joined = work / "joined.mp4"
    end = max(0.0, total - 0.5)
    _ffmpeg(["-f", "concat", "-safe", "0", "-i", str(listing), "-ss", f"{origin:.3f}", "-t", f"{total:.3f}",
             "-i", str(sound), "-map", "0:v", "-map", "1:a", "-vf", f"fade=t=in:d=0.2,fade=t=out:st={end:.3f}:d=0.5",
             "-af", f"aresample=48000,afade=t=in:d=0.05,afade=t=out:st={end:.3f}:d=0.5",
             "-c:v", "libx264", "-preset", "medium", "-crf", "18", "-c:a", "aac", "-b:a", "192k",
             "-shortest", "-movflags", "+faststart", str(joined)], 1800, "ghép video theo âm thanh")
    srt = None
    if cues:                              # lyrics: times already relative to the first span
        srt = write_srt([(max(0.0, a), b, t) for a, b, t in cues if b > 0 and a < total], dest.with_suffix(".srt"))
    elif srt_lines and any(srt_lines):
        srt = write_srt([(a - origin, b - origin, text) for (a, b), text in zip(spans, srt_lines)],
                        dest.with_suffix(".srt"))
    dest.parent.mkdir(parents=True, exist_ok=True)
    if not polish and music_bed is None and not (burn and srt):
        os.replace(joined, dest)          # a song keeps its own mastering (no second loudnorm)
    else:                                 # a voice: music bed ducked under it, subtitles, -14 LUFS
        finish_video(joined, dest, aspect=aspect, srt=srt, burn=burn and srt is not None, music=music_bed,
                     music_db=-22)
    for p in work.glob("*"):
        p.unlink(missing_ok=True)
    return dest
