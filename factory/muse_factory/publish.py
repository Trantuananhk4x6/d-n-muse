"""Per-episode publish package ("Gói đăng bài"): a cover image picked from the best frame of
the finished episode with the title drawn on it, plus a caption (hook title, description,
hashtags, call to action) written by Muse, with a template fallback."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

from .client import ApiError, MuseClient
from .errors import FactoryError
from .jsonfile import write_json
from .library import Library
from .media import _ffmpeg, _font, probe, require

COVER_SIZES = {"9:16": (1080, 1920), "16:9": (1920, 1080), "1:1": (1080, 1080)}
AI_NOTE = "Nội dung có sử dụng AI."
CANDIDATES = (0.15, 0.30, 0.45, 0.60, 0.75)

CAPTION_PROMPT = """Viết nội dung đăng bài mạng xã hội (TikTok, Reels, YouTube Shorts) cho tập {ep} của phim "{title}".
Thể loại: {genre}. Tên tập: {ep_title}. Tóm tắt: {summary}
Vài câu thoại trong tập: {lines}
Yêu cầu: tiếng Việt tự nhiên, gây tò mò, không spoil cú lật cuối tập, không nói quá sự thật.
Trả về JSON: {{"title": "tiêu đề giật tít, tối đa 70 ký tự", "description": "2-4 dòng ngắn",
"hashtags": ["8-12 hashtag liên quan, không dấu cách"], "cta": "1 câu kêu gọi xem tập tiếp"}}"""


def _paths(final_dir: Path, e_no: int) -> tuple[Path, Path, Path]:
    stem = f"tap{e_no:02d}"
    return final_dir / f"{stem}.mp4", final_dir / f"{stem}-cover.jpg", final_dir / f"{stem}-post.json"


# ---- cover -------------------------------------------------------------------------------
def _frame_score(video: Path, t: float) -> float:
    """Higher is better: mid brightness, colourful, sharp (low blur). Robust to missing filters."""
    def stats(vf: str) -> str:
        proc = subprocess.run(
            [require("ffmpeg"), "-hide_banner", "-loglevel", "info", "-ss", f"{t:.3f}", "-i", str(video),
             "-frames:v", "1", "-vf", vf, "-f", "null", "-"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
        return proc.stderr if proc.returncode == 0 else ""

    out = stats("signalstats,blurdetect,metadata=print") or stats("signalstats,metadata=print")
    def num(key: str) -> float | None:
        m = re.search(rf"{re.escape(key)}=([0-9.]+)", out)
        return float(m.group(1)) if m else None
    yavg, sat, blur = num("lavfi.signalstats.YAVG"), num("lavfi.signalstats.SATAVG"), num("lavfi.blur")
    if yavg is None:
        return -10.0
    score = 1.0 - abs(yavg - 118) / 118          # not too dark, not blown out
    score += min(sat or 0.0, 60) / 120           # some colour helps a thumbnail
    if blur is not None:
        score -= min(blur, 20) / 10              # blurdetect: lower = sharper
    return score


def best_frame_time(video: Path) -> float:
    seconds = probe(video).seconds
    times = [max(0.0, seconds * f) for f in CANDIDATES] if seconds > 1 else [0.0]
    return max(times, key=lambda t: _frame_score(video, t))


def best_frame(final_dir: Path, e_no: int) -> tuple[Path, float]:
    """The finished episode may have subtitles burned in, so prefer the episode's clean clips
    (clips/tNN-*.mp4, middle frame of a few of them); fall back to the finished episode."""
    clips = sorted(p for p in (final_dir.parent / "clips").glob(f"t{e_no:02d}-*.mp4")
                   if not re.search(r"-b\d+$", p.stem))  # skip extra takes
    picks = []
    for clip in clips[::max(1, len(clips) // 6)][:6]:
        try:
            picks.append((clip, probe(clip).seconds * 0.5))
        except ValueError:
            continue
    if picks:
        return max(picks, key=lambda cp: _frame_score(cp[0], cp[1]))
    video = _paths(final_dir, e_no)[0]
    return video, best_frame_time(video)


def _wrap(title: str, width: int, lines: int = 2) -> str:
    words, rows, cur = title.split(), [], ""
    for w in words:
        if cur and len(cur) + 1 + len(w) > width:
            rows.append(cur)
            cur = w
        else:
            cur = f"{cur} {w}".strip()
    if cur:
        rows.append(cur)
    if len(rows) > lines:
        rows = rows[:lines]
        rows[-1] = rows[-1][: max(1, width - 1)].rstrip() + "…"
    return "\n".join(rows)


def make_cover(final_dir: Path, e_no: int, title: str, aspect: str) -> Path:
    video, cover, _post = _paths(final_dir, e_no)
    if not video.is_file():
        raise FactoryError(f"Tập {e_no} chưa xuất xong")
    w, h = COVER_SIZES.get(aspect, COVER_SIZES["9:16"])
    source, t = best_frame(final_dir, e_no)
    vf = [f"scale={w}:{h}:force_original_aspect_ratio=increase", f"crop={w}:{h}", "setsar=1"]
    for k in range(10):  # thin stacked bands = a soft dark gradient over the lower 45 %
        start = 0.55 + k * 0.045
        vf.append(f"drawbox=x=0:y=ih*{start:.3f}:w=iw:h=ih*{1 - start:.3f}:color=black@0.09:t=fill")
    font = _font()
    if font:
        wide = w > h
        size = 84 if wide else 92
        text = _wrap(title.strip() or f"Tập {e_no}", 30 if wide else 19, 2 if wide else 3)
        lines = text.count("\n") + 1
        spacing, bottom = 18, int(h * 0.08)
        # newline="\n": on Windows a "\r\n" would be drawn as an extra blank line
        (final_dir / "cover-title.txt").write_text(text, encoding="utf-8", newline="\n")
        (final_dir / "cover-label.txt").write_text(f"TẬP {e_no}", encoding="utf-8", newline="\n")
        ff = font.replace(":", "\\:")
        title_top = h - bottom - lines * size - (lines - 1) * spacing
        vf.append(f"drawtext=fontfile='{ff}':textfile=cover-title.txt:fontsize={size}:fontcolor=white:"
                  f"line_spacing={spacing}:borderw=4:bordercolor=black@0.55:x=(w-text_w)/2:y={title_top}")
        label = int(size * 0.48)
        vf.append(f"drawtext=fontfile='{ff}':textfile=cover-label.txt:fontsize={label}:"
                  f"fontcolor=0xF5B83D:borderw=3:bordercolor=black@0.5:x=(w-text_w)/2:y={title_top - label - 30}")
    tmp = cover.with_name(cover.stem + ".tmp.jpg")
    try:
        _ffmpeg(["-ss", f"{t:.3f}", "-i", str(source.resolve()), "-frames:v", "1", "-vf", ",".join(vf),
                 "-q:v", "2", str(tmp.resolve())], 120, "tạo ảnh bìa", cwd=final_dir)
    except FactoryError:
        tmp.unlink(missing_ok=True)
        raise
    tmp.replace(cover)
    return cover


# ---- caption -----------------------------------------------------------------------------
def _tag(text: str) -> str:
    tag = re.sub(r"[\s#]+", "", str(text))
    return f"#{tag}" if tag else ""


def _fallback(film: dict, e_no: int) -> dict:
    from .writer import GENRES
    episodes = film.get("episodes") or []
    ep = episodes[e_no - 1] if 0 < e_no <= len(episodes) else {}
    genre = GENRES.get(film.get("genre") or "", ("Phim ngắn",))[0]
    from .films import episode_title   # local: films imports nothing from here, keep it that way
    title = f"{film['title']} - {episode_title(e_no, ep.get('title') or '')}"
    desc = [ep.get("summary") or f"Tập {e_no} của {film['title']}.", "Xem đến cuối để biết chuyện gì xảy ra!"]
    tags = [_tag(film["title"].title()), _tag(genre.title()), "#PhimNgan", "#PhimHay", "#ShortDrama",
            "#XuHuong", "#Review", "#PhimViet"]
    return {"title": title[:70], "description": "\n".join(desc), "hashtags": [t for t in tags if t],
            "cta": f"Theo dõi để xem tập {e_no + 1} nhé!"}


def write_caption(client: MuseClient, film: dict, e_no: int, final_dir: Path | None = None) -> dict:
    """Muse writes the caption; any failure falls back to a template. Always labelled as AI."""
    from .writer import GENRES, _chat
    episodes = film.get("episodes") or []
    ep = episodes[e_no - 1] if 0 < e_no <= len(episodes) else {}
    lines = "; ".join(f"{s.get('speaker')}: {s.get('dialogue')}" for s in (ep.get("scenes") or [])[:6]
                      if s.get("dialogue"))[:600]
    base = _fallback(film, e_no)
    try:
        data = _chat(client, CAPTION_PROMPT.format(
            ep=e_no, title=film["title"], genre=GENRES.get(film.get("genre") or "", ("Tự do",))[0],
            ep_title=ep.get("title") or "", summary=ep.get("summary") or "", lines=lines or "(không có)"))
        desc = data.get("description")
        if isinstance(desc, list):
            desc = "\n".join(str(d) for d in desc)
        tags = [_tag(t) for t in data.get("hashtags") or [] if _tag(t)]
        post = {"title": str(data.get("title") or base["title"]).strip()[:70],
                "description": str(desc or base["description"]).strip()[:600],
                "hashtags": list(dict.fromkeys(tags + base["hashtags"]))[:12] if len(tags) < 8 else tags[:12],
                "cta": str(data.get("cta") or base["cta"]).strip()[:150]}
    except (ApiError, FactoryError):
        post = base
    if AI_NOTE not in post["description"]:
        post["description"] = f"{post['description'].rstrip()}\n{AI_NOTE}"
    if final_dir is not None:
        write_json(_paths(final_dir, e_no)[2], post)
    return post


def package(lib: Library, client: MuseClient, film: dict, final_dir: Path, e_no: int) -> dict:
    episodes = film.get("episodes") or []
    title = episodes[e_no - 1]["title"] if 0 < e_no <= len(episodes) else film["title"]
    cover = make_cover(final_dir, e_no, title, film.get("aspect") or "9:16")
    post = write_caption(client, film, e_no, final_dir)
    return {"cover": str(cover), "post": post}


def load(final_dir: Path, e_no: int) -> dict | None:
    from .jsonfile import read_json
    _video, cover, post = _paths(final_dir, e_no)
    if not post.is_file():
        return None
    try:
        data = read_json(post)
    except (OSError, ValueError):
        return None
    return {**data, "cover": cover if cover.is_file() else None}  # type: ignore[dict-item]
