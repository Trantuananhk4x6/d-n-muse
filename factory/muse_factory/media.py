"""ffprobe checks, clean-up and joining of clips into finished, smooth videos.

Why clips used to "stutter" when joined, and what this module does about it:
  * Muse renders 24 fps; converting to 30 fps duplicated every 4th frame -> judder.
    We keep the clips' own frame rate (the most common one wins).
  * Generated clips often open and close on a frozen frame. `freeze_bounds` finds those
    holds and `normalize_clip` trims them.
  * Generators ease the camera in at the start of a clip and slow it down at the end, so
    every join "breathes". `clip_stats` measures per-frame motion and `ease_bounds` trims
    those ramps (the hidden stutter frame-chaining alone does not fix).
  * Every clip comes out with a slightly different exposure and white balance.
    `color_offsets` pulls each clip toward the other clips of the same location.
  * Fast cuts make viewers dizzy. With transition "auto" each join gets a calm blend sized
    to what changes: a quarter second for a chained continuation (reads as one take), 0.6 s
    for a new angle in the same place, 1 s for a new place; trims never leave a shot shorter
    than MIN_KEEP. Audio always crossfades so joins never click.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from .errors import FactoryError

SIZES = {"9:16": (720, 1280), "16:9": (1280, 720), "1:1": (1080, 1080)}
SIZES_1080 = {"9:16": (1080, 1920), "16:9": (1920, 1080), "1:1": (1080, 1080)}
# light sharpening after the lanczos 1080p upscale. Measured (spikes/encode_audit.py, fine-detail
# energy vs the source): 5:5:0.6 = 1.21x, 5:5:0.9 + 3:3:0.35 = 1.42x (boosts Muse's grain and block
# noise: the "noisy" look), this = 1.07x at 0.6 dB PSNR cost; CAS / temporal denoise smoothed skin
SHARPEN = "unsharp=3:3:0.3:3:3:0.0"
# the film "look" a colourist would give the whole episode in one grade, plus a soft vignette and
# gradfun (debands skies and walls without adding noise). No synthetic grain: noise=alls=3 was the
# largest noise source in finished films (fine-detail energy 1.40-1.72x the source, spikes/encode_audit.py)
# and platforms re-encode grain into blocks; the user rejected the noisy look (2026-12-02)
_GRAIN = "vignette=angle=PI/5:mode=backward,gradfun=0.6"
LOOKS = {
    "dien-anh": "curves=all='0/0.03 0.3/0.27 0.7/0.73 1/0.96',colortemperature=temperature=5600:mix=0.25,"
                "eq=saturation=1.04:contrast=1.03," + _GRAIN,
    "lanh": "curves=all='0/0.02 0.25/0.21 0.5/0.5 0.75/0.79 1/0.97',colorbalance=rs=-0.03:gs=-0.01:bs=0.04:"
            "rh=0.04:gh=0.01:bh=-0.03,eq=saturation=0.94," + _GRAIN,
    "tu-nhien": _GRAIN,
    "off": "",
}
TRANSITIONS = {"auto": "auto", "cut": None, "fade": "fade", "black": "fadeblack", "slide": "smoothleft"}
MAX_TRIM = 1.2          # never trim more than this from either end of a clip
EASE_RATIO = 0.35       # frames moving slower than this share of the clip's typical motion = ease-in/out
MAX_EASE = 0.75         # trim at most this much of a speed ramp from either end
MIN_MOTION = 0.8        # clips calmer than this (mean luma change per frame) are left alone
COLOR_STRENGTH = 0.7    # how far a clip is pulled toward its location's look
# seamless: the frames already match, 2 frames of blend only hide leftover grain/colour; cut: a new
# angle in the same place is an editor's hard cut (3 blended frames ghosted both shots): 0 = the
# one-frame minimum below, which shows no blended frame while the sound gets a click-free micro fade
JOIN_SECONDS = {"seamless": 0.083, "cut": 0.0, "scene": 1.0}
PICKUP_FRAMES = 2       # a chained clip repeats its start image for a frame or two: pick up after them
TAIL_SECONDS = 2.5      # tail of the previous scene sent as a motion reference with a chained scene
MATCH_WINDOW = 1.0      # how far into a chained clip to look for the frame matching the previous one
MATCH_GAIN = 0.7        # skip ahead only when that frame is clearly closer than the opening frame
MIN_KEEP = 3.0          # every shot stays on screen at least this long after trims...
MAX_TRIM_SHARE = 0.2    # ...and trims never remove more than this share of it
CTA_HOLD = 2.0          # ads: hold the last frame this long so the call to action can be read
CHUNK = 24              # xfade this many clips per ffmpeg run, then xfade the chunks
# Encoding chain (measured: spikes/encode_audit.py, docs/decisions.md 2026-12-01). A Muse clip used to
# be x264-encoded at crf 18 3-4 times (normalize, xfade, xfade of chunks, finish), each pass costing
# 1-1.7 dB. Now only DELIVERY_X264 is really lossy.
# cached normalized parts (.norm): crf 4 = 54 dB vs the source at ~20 Mbps (~25 MB per 10 s clip at
# 720p); lossless would be ~46 Mbps for 0.5 dB more in the final, crf 8 loses 1.5 dB
NORM_X264 = ("-c:v", "libx264", "-preset", "veryfast", "-crf", "4")
# transient joins (xfade levels, the episode raw that finish_video reads): lossless, never played
MASTER_X264 = ("-c:v", "libx264", "-preset", "veryfast", "-qp", "0")
# the one lossy encode: plain 8-bit 4:2:0 H.264 High (plays everywhere, social uploads accept it);
# preset slow + tune film keep grain/skin texture instead of smearing it into blocks. The VBV cap never
# touched clean Muse footage (peak 14 Mbps) but holds LOOKS grain at ~17 Mbps instead of ~42
DELIVERY_X264 = ("-c:v", "libx264", "-preset", "slow", "-tune", "film", "-crf", "16",
                 "-maxrate", "20M", "-bufsize", "40M", "-profile:v", "high", "-pix_fmt", "yuv420p")
NORM_TAG = "m1"         # in .norm cache names: parts cached with older encode settings are not reused
FONT_CANDIDATES = ("C:/Windows/Fonts/segoeuib.ttf", "C:/Windows/Fonts/arialbd.ttf",
                   "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf")


@dataclass(frozen=True)
class VideoInfo:
    seconds: float
    width: int
    height: int
    has_audio: bool
    fps: float = 0.0


def require(tool: str) -> str:
    path = shutil.which(tool)
    if not path:
        raise FactoryError(f"Không thấy {tool}. Cài ffmpeg (winget install Gyan.FFmpeg) rồi mở lại terminal.")
    return path


def _rate(text: str | None) -> float:
    try:
        num, _, den = (text or "0/1").partition("/")
        return float(num) / float(den or 1) if float(den or 1) else 0.0
    except ValueError:
        return 0.0


def probe(path: Path) -> VideoInfo:
    """Raise ValueError if the file is not a playable video."""
    proc = subprocess.run(
        [require("ffprobe"), "-v", "error", "-print_format", "json", "-show_entries",
         "format=duration:stream=codec_type,width,height,avg_frame_rate,r_frame_rate", str(path)],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
    if proc.returncode != 0:
        raise ValueError(f"ffprobe không đọc được file: {proc.stderr.strip()[:300]}")
    data = json.loads(proc.stdout or "{}")
    streams = data.get("streams") or []
    video = next((s for s in streams if s.get("codec_type") == "video"), None)
    if not video:
        raise ValueError("file không có hình (không có video stream)")
    try:
        seconds = float((data.get("format") or {}).get("duration") or 0)
    except ValueError:
        seconds = 0.0
    return VideoInfo(seconds=seconds, width=int(video.get("width") or 0),
                     height=int(video.get("height") or 0),
                     has_audio=any(s.get("codec_type") == "audio" for s in streams),
                     fps=_rate(video.get("avg_frame_rate")) or _rate(video.get("r_frame_rate")))


def _ffmpeg(args: list[str], timeout: float, what: str, cwd: Path | None = None) -> None:
    proc = subprocess.run([require("ffmpeg"), "-hide_banner", "-loglevel", "error", "-y", *args],
                          capture_output=True, text=True, encoding="utf-8", errors="replace",
                          timeout=timeout, cwd=cwd)
    if proc.returncode != 0:
        raise FactoryError(f"ffmpeg {what} lỗi: {proc.stderr.strip()[-800:]}")


def house_fps(infos: list[VideoInfo]) -> int:
    """The frame rate most clips already have (so nothing gets duplicated)."""
    rates = [min((24, 25, 30, 50, 60), key=lambda r: abs(r - i.fps)) for i in infos if i.fps]
    return Counter(rates).most_common(1)[0][0] if rates else 24


def freeze_bounds(path: Path, seconds: float) -> tuple[float, float]:
    """(head, tail) seconds of frozen picture at the start / end of a clip."""
    proc = subprocess.run(
        [require("ffmpeg"), "-hide_banner", "-i", str(path), "-vf", "freezedetect=n=0.003:d=0.2",
         "-an", "-f", "null", "-"],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300)
    head, tail = _freeze_from_log(proc.stderr, seconds)
    if seconds - head - tail < 1.0:  # mostly static clip: keep it whole
        return 0.0, 0.0
    return round(head, 3), round(tail, 3)


@dataclass(frozen=True)
class ClipStats:
    seconds: float
    fps: float
    motion: tuple[float, ...]          # mean luma change per frame (signalstats YDIF)
    yuv: tuple[float, float, float]    # average Y, U, V of the clip
    freeze: tuple[float, float]        # frozen head / tail seconds


def _freeze_from_log(log: str, seconds: float) -> tuple[float, float]:
    starts = [float(x) for x in re.findall(r"freeze_start: ([0-9.]+)", log)]
    ends = [float(x) for x in re.findall(r"freeze_end: ([0-9.]+)", log)]
    head = tail = 0.0
    if starts and starts[0] <= 0.08 and ends:
        head = min(ends[0], MAX_TRIM)
    if starts and (len(ends) < len(starts) or ends[-1] >= seconds - 0.08):
        tail = min(max(0.0, seconds - starts[-1]), MAX_TRIM)
    return head, tail


def clip_stats(clip: Path, cache: Path | None = None) -> ClipStats:
    """One decode pass at low resolution: frozen ends, per-frame motion and average colour.
    Cached next to the normalised clips (keyed by the source's size and mtime)."""
    stat = clip.stat()
    key = cache / f"{clip.parent.parent.name}-{clip.stem}.stats.json" if cache else None
    stamp = [stat.st_size, stat.st_mtime]
    if key and key.is_file():
        try:
            data = json.loads(key.read_text(encoding="utf-8"))
            if data.get("stamp") == stamp:
                return ClipStats(data["seconds"], data["fps"], tuple(data["motion"]), tuple(data["yuv"]),
                                 tuple(data["freeze"]))
        except (ValueError, KeyError, TypeError):
            pass
    info = probe(clip)
    proc = subprocess.run(
        [require("ffmpeg"), "-hide_banner", "-nostats", "-i", str(clip), "-an", "-vf",
         "freezedetect=n=0.003:d=0.2,scale=320:-2,signalstats,metadata=mode=print:file=-", "-f", "null", "-"],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300)
    motion = [float(x) for x in re.findall(r"signalstats\.YDIF=([0-9.]+)", proc.stdout)]
    if len(motion) > 1:
        motion[0] = motion[1]  # the first frame has nothing to compare with
    avg = [re.findall(rf"signalstats\.{c}AVG=([0-9.]+)", proc.stdout) for c in "YUV"]
    yuv = tuple(sum(float(x) for x in vals) / len(vals) if vals else (16.0 if c == 0 else 128.0)
                for c, vals in enumerate(avg))
    stats = ClipStats(info.seconds, info.fps or 24.0, tuple(round(m, 3) for m in motion),
                      tuple(round(v, 2) for v in yuv), _freeze_from_log(proc.stderr, info.seconds))
    if key:
        key.parent.mkdir(parents=True, exist_ok=True)
        key.write_text(json.dumps({"stamp": stamp, "seconds": stats.seconds, "fps": stats.fps,
                                   "motion": stats.motion, "yuv": stats.yuv, "freeze": stats.freeze}),
                       encoding="utf-8")
    return stats


def ease_bounds(motion: list[float] | tuple[float, ...], fps: float) -> tuple[float, float]:
    """(head, tail) seconds where the picture moves much slower than the rest of the clip:
    the generator's speed ramp at the start and its slow-down at the end."""
    n = len(motion)
    if n < 24 or fps <= 0:
        return 0.0, 0.0
    smooth = [sum(motion[max(0, i - 1):i + 2]) / len(motion[max(0, i - 1):i + 2]) for i in range(n)]
    middle = sorted(smooth[n // 5: n - n // 5])
    typical = middle[len(middle) // 2]
    if typical < MIN_MOTION:
        return 0.0, 0.0  # a calm shot: slow ends are the shot itself
    limit = typical * EASE_RATIO
    cap = int(MAX_EASE * fps)
    head = next((i for i in range(min(cap, n)) if smooth[i] >= limit), min(cap, n))
    tail = next((i for i in range(min(cap, n)) if smooth[n - 1 - i] >= limit), min(cap, n))
    return round(head / fps, 3), round(tail / fps, 3)


def trim_bounds(stats: ClipStats, ease_tail: bool = True) -> tuple[float, float]:
    """Frozen frames and speed ramps to drop from each end, within a budget: at most
    MAX_TRIM_SHARE of the clip and never below MIN_KEEP seconds on screen. ease_tail=False
    keeps a slow ending (the last line or gesture of a shot before a cut)."""
    ease_head, slow_tail = ease_bounds(stats.motion, stats.fps)
    head = max(stats.freeze[0], ease_head)
    tail = max(stats.freeze[1], slow_tail if ease_tail else 0.0)
    budget = max(0.0, stats.seconds - max(MIN_KEEP, stats.seconds * (1 - MAX_TRIM_SHARE)))
    if head + tail > budget:
        scale = budget / (head + tail) if head + tail else 0.0
        head, tail = head * scale, tail * scale
    return round(head, 3), round(tail, 3)


def handover_tail(stats: ClipStats) -> float:
    """Seconds before the end of a clip where a chained next clip takes over. Generators ease
    camera and actors to rest in the last frames; a clip started from that resting frame begins
    from a standstill and the join reads as a hitch even when the pixels match. So the next
    clip is seeded from the last frame that still moves at speed (`last_frame`), and `assemble`
    cuts this clip at that same frame."""
    _head, slow = ease_bounds(stats.motion, stats.fps)
    tail = max(stats.freeze[1], slow)
    return round(max(0.0, min(tail, stats.seconds - MIN_KEEP)), 3)


def color_offsets(stats: list[ClipStats], groups: list[str]) -> list[tuple[float, float, float] | None]:
    """Per clip (dY, dU, dV) that pulls its average colour toward the median of the other
    clips shot in the same location. Gentle and capped: a lamp switched off stays dark."""
    out: list[tuple[float, float, float] | None] = []
    for i, (st, group) in enumerate(zip(stats, groups)):
        mates = [s.yuv for j, s in enumerate(stats) if groups[j] == group and group]
        if len(mates) < 2:
            out.append(None)
            continue
        ref = [sorted(m[c] for m in mates)[len(mates) // 2] for c in range(3)]
        caps = (12.0, 6.0, 6.0)
        delta = tuple(round(max(-cap, min(cap, (ref[c] - st.yuv[c]) * COLOR_STRENGTH)), 1)
                      for c, cap in enumerate(caps))
        out.append(delta if any(abs(d) >= 1.5 for d in delta) else None)
    return out


def normalize_clip(clip: Path, dest: Path, width: int, height: int, fps: int = 24,
                   trim: bool = True, bounds: tuple[float, float] | None = None,
                   color: tuple[float, float, float] | None = None) -> Path:
    """Re-encode one clip to the house format (near-lossless NORM_X264, constant fps, AAC 48 kHz stereo),
    trimming `bounds` (or frozen frames) at both ends and shifting its colour by `color`.
    Cached: skipped when dest is newer than the source."""
    if dest.is_file() and dest.stat().st_mtime >= clip.stat().st_mtime:
        return dest
    info = probe(clip)
    if bounds is not None:
        head, tail = bounds
    else:
        head, tail = freeze_bounds(clip, info.seconds) if trim else (0.0, 0.0)
    length = max(0.5, info.seconds - head - tail)
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.stem + ".tmp.mp4")
    video = (f"scale={width}:{height}:force_original_aspect_ratio=decrease,"
             f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2:color=black,setsar=1,fps={fps},format=yuv420p")
    if color:
        dy, du, dv = color
        video += (f",lutyuv=y='clip(val{dy:+.1f},0,255)':u='clip(val{du:+.1f},0,255)'"
                  f":v='clip(val{dv:+.1f},0,255)'")
    audio = (f"aresample=48000,aformat=channel_layouts=stereo,afade=t=in:d=0.04,"
             f"afade=t=out:st={max(0.0, length - 0.06):.3f}:d=0.06")
    args = ["-ss", f"{head:.3f}", "-t", f"{length:.3f}", "-i", str(clip)]
    if info.has_audio:
        args += ["-map", "0:v:0", "-map", "0:a:0"]
    else:  # silent clip: add a silent track so every piece has the same streams
        args += ["-f", "lavfi", "-t", f"{length:.3f}", "-i", "anullsrc=r=48000:cl=stereo",
                 "-map", "0:v:0", "-map", "1:a:0"]
    args += ["-vf", video, "-af", audio, *NORM_X264,
             "-r", str(fps), "-video_track_timescale", "90000", "-c:a", "aac", "-b:a", "192k",
             "-ar", "48000", "-ac", "2", "-movflags", "+faststart", str(tmp)]
    try:
        _ffmpeg(args, 600, "chuẩn hoá clip")
    except FactoryError:
        tmp.unlink(missing_ok=True)
        raise
    tmp.replace(dest)
    return dest


def concat_files(files: list[Path], dest: Path, loudnorm: bool, video: tuple[str, ...] | None = None) -> Path:
    """Join files that share one format with the concat demuxer: picture is copied, not
    re-encoded, so hours of film join quickly (`video` = encoder args to re-encode instead)."""
    if not files:
        raise FactoryError("Không có clip nào để nối")
    dest.parent.mkdir(parents=True, exist_ok=True)
    listing = dest.with_name(dest.stem + ".list.txt")
    quote = "'\\''"  # concat-list escaping for a single quote inside a path
    lines = ["file '" + f.resolve().as_posix().replace("'", quote) + "'" for f in files]
    listing.write_text("\n".join(lines) + "\n", encoding="utf-8")
    tmp = dest.with_name(dest.stem + ".tmp" + dest.suffix)
    if loudnorm:  # -14 LUFS: TikTok / Reels / YouTube level
        audio = ["-af", "loudnorm=I=-14:TP=-1.5:LRA=11", "-c:a", "aac", "-b:a", "192k", "-ar", "48000"]
    else:
        audio = ["-c:a", "copy"]
    try:
        _ffmpeg(["-f", "concat", "-safe", "0", "-i", str(listing), "-map", "0:v", "-map", "0:a",
                 *(video or ("-c:v", "copy")), *audio, "-movflags", "+faststart", str(tmp)],
                max(600, (120 if video else 20) * len(files)), "nối clip")
    except FactoryError:
        tmp.unlink(missing_ok=True)
        raise
    finally:
        listing.unlink(missing_ok=True)
    tmp.replace(dest)
    return dest


def _xfade(parts: list[Path], lengths: list[float], dest: Path, joins: list[tuple[str, float]],
           video: tuple[str, ...] = MASTER_X264) -> Path:
    """Blend picture and sound between consecutive parts in one ffmpeg run; joins[i] is the
    (xfade kind, seconds) between parts i and i+1. `video` = encoder args (intermediate by default)."""
    if len(parts) == 1:  # a lone clip left over at the end of a chunk
        shutil.copyfile(parts[0], dest)
        return dest
    args: list[str] = []
    for part in parts:
        args += ["-i", str(part)]
    graph, v, a, offset = [], "[0:v]", "[0:a]", 0.0
    for i in range(1, len(parts)):
        kind, d = joins[i - 1]
        offset += lengths[i - 1] - d
        graph.append(f"{v}[{i}:v]xfade=transition={kind}:duration={d:.3f}:offset={offset:.3f}[v{i}]")
        graph.append(f"{a}[{i}:a]acrossfade=d={d:.3f}:c1=tri:c2=tri[a{i}]")
        v, a = f"[v{i}]", f"[a{i}]"
    tmp = dest.with_name(dest.stem + ".tmp" + dest.suffix)
    try:
        _ffmpeg([*args, "-filter_complex", ";".join(graph), "-map", v, "-map", a,
                 *video, "-video_track_timescale", "90000",
                 "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-movflags", "+faststart", str(tmp)],
                60 * len(parts) + 300, "chuyển cảnh")
    except FactoryError:
        tmp.unlink(missing_ok=True)
        raise
    tmp.replace(dest)
    return dest


def assemble(clips: list[Path], dest: Path, aspect: str, transition: str = "fade", fade: float = 0.3,
             trim: bool = True, loudnorm: bool = True, joins: list[str] | None = None,
             groups: list[str] | None = None, master: bool = True) -> tuple[Path, list[tuple[float, float]]]:
    """Clean every clip, join with smooth transitions. Returns the video and each clip's
    (start, end) on the output timeline (used for subtitles).

    master: the result is an intermediate for finish_video (lossless, large); False = a
    deliverable, encoded once with DELIVERY_X264 (join_clips).

    joins: per gap "seamless" | "cut" | "scene" (used by transition "auto");
    groups: per clip location key; clips of one location get matched colour."""
    if not clips:
        raise FactoryError("Không có clip nào để nối")
    width, height = SIZES.get(aspect, SIZES["9:16"])
    fps = house_fps([probe(c) for c in clips])
    cache = dest.parent / ".norm"
    smart = transition == "auto"
    joins = list(joins or [])[:len(clips) - 1]
    joins += ["cut"] * (len(clips) - 1 - len(joins))
    stats = [clip_stats(c, cache) for c in clips] if (trim and smart) or groups else []
    colors = color_offsets(stats, groups) if groups and len(groups) == len(clips) else [None] * len(clips)
    parts = []
    prev_tail = 0.0
    for i, c in enumerate(clips):
        if trim and smart:
            # a slow ending is only trimmed when the next shot continues it; before a cut the
            # shot keeps its last beat (final words, a look) so nothing ends mid-action
            head, tail = trim_bounds(stats[i], ease_tail=False)
            if i + 1 < len(clips) and joins[i] == "seamless":
                tail = handover_tail(stats[i])  # exactly where the next clip was seeded (last_frame)
                head = min(head, max(0.0, stats[i].seconds - tail - MIN_KEEP))
            if i and joins[i - 1] == "seamless":  # its first frames repeat the previous clip's hand-over frame
                pickup = round(PICKUP_FRAMES / (stats[i].fps or fps), 3)
                # and Muse may replay the previous clip's last beat: start where the motion really continues
                match = match_head(clips[i - 1], stats[i - 1].seconds - prev_tail, c, stats[i].fps or fps)
                room = max(0.0, stats[i].seconds - tail - MIN_KEEP)
                head = round(min(max(head, pickup, match), max(room, pickup)), 3)
            prev_tail = tail
            bounds: tuple[float, float] | None = (head, tail)
        else:
            bounds = None
        sig = hashlib.sha1(repr((bounds, colors[i])).encode()).hexdigest()[:6]
        parts.append(normalize_clip(c, cache / f"{c.parent.parent.name}-{c.stem}-{fps}{'t' if trim else ''}-{sig}-{NORM_TAG}.mp4",
                                    width, height, fps, trim, bounds=bounds, color=colors[i]))
    lengths = [probe(p).seconds for p in parts]
    kind = TRANSITIONS.get(transition)
    specs: list[tuple[str, float]] = []
    for i in range(1, len(parts)):
        want, how = (JOIN_SECONDS.get(joins[i - 1], 1.0), "fade") if smart else (fade, kind or "fade")
        # never under one frame: a shorter xfade ends the video after the first clip (audio runs on)
        frame = round(1 / fps + 0.0005, 3)
        specs.append((how, max(frame, round(min(want, lengths[i - 1] / 4, lengths[i] / 4), 3))))
    dest.parent.mkdir(parents=True, exist_ok=True)
    if kind is None or len(parts) == 1:
        concat_files(parts, dest, loudnorm, video=None if master else DELIVERY_X264)
        timeline, t = [], 0.0
        for length in lengths:
            timeline.append((t, t + length))
            t += length
        return dest, timeline
    # chunked so hundreds of clips never hit file-handle or command-line limits
    level_parts, level_lengths = parts, lengths
    work = dest.parent / ".work"
    work.mkdir(exist_ok=True)
    level_specs = specs
    while len(level_parts) > CHUNK:
        merged, merged_len, bridges = [], [], []
        for n in range(0, len(level_parts), CHUNK):
            out = work / f"{dest.stem}-{len(level_parts)}-{n}.mp4"
            _xfade(level_parts[n:n + CHUNK], level_lengths[n:n + CHUNK], out, level_specs[n:n + CHUNK - 1])
            merged.append(out)
            merged_len.append(probe(out).seconds)
            if n + CHUNK < len(level_parts):
                bridges.append(level_specs[n + CHUNK - 1])  # the join between this chunk and the next
        level_parts, level_lengths, level_specs = merged, merged_len, bridges
    joined = work / f"{dest.stem}-joined.mp4"
    _xfade(level_parts, level_lengths, joined, level_specs, MASTER_X264 if master else DELIVERY_X264)
    if loudnorm:
        _ffmpeg(["-i", str(joined), "-c:v", "copy", "-af", "loudnorm=I=-14:TP=-1.5:LRA=11",
                 "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-movflags", "+faststart", str(dest)],
                1800, "chuẩn âm lượng")
    else:
        os.replace(joined, dest)
    timeline, t = [], 0.0
    for i, length in enumerate(lengths):
        timeline.append((t, t + length))
        t += length - (specs[i][1] if i < len(specs) else 0)
    for f in work.glob(f"{dest.stem}-*.mp4"):
        f.unlink(missing_ok=True)
    return dest, timeline


def join_clips(clips: list[Path], dest: Path, aspect: str, loudnorm: bool = True,
               transition: str = "fade", joins: list[str] | None = None) -> Path:
    """joins (per gap "seamless" | "cut" | "scene") switches to the smart edit: chained parts
    are cut at their hand-over frame instead of dissolved. The result is a deliverable."""
    return assemble(clips, dest, aspect, transition="auto" if joins else transition, loudnorm=loudnorm,
                    joins=joins, master=False)[0]


# ---- finishing: subtitles, music, title card, 1080p ---------------------------------
def _ts(seconds: float) -> str:
    ms = int(round(seconds * 1000))
    return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d},{ms % 1000:03d}"


def write_srt(entries: list[tuple[float, float, str]], path: Path) -> Path:
    blocks = [f"{i}\n{_ts(a)} --> {_ts(b)}\n{text}\n" for i, (a, b, text) in enumerate(entries, 1) if text]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(blocks), encoding="utf-8")
    return path


def _font() -> str | None:
    return next((f for f in FONT_CANDIDATES if Path(f).is_file()), None)


def finish_video(src: Path, dest: Path, *, aspect: str, srt: Path | None = None, burn: bool = False,
                 music: Path | None = None, music_db: float = -20, title: str = "",
                 upscale: bool = False, cta: str = "", look: str = "off") -> Path:
    """One pass of 'post-production' on a joined episode."""
    info = probe(src)
    work = dest.parent
    work.mkdir(parents=True, exist_ok=True)
    vf = []
    hold = CTA_HOLD if cta else 0.0
    if hold:  # freeze the closing product shot under the end card
        vf.append(f"tpad=stop_mode=clone:stop_duration={hold}")
        info = VideoInfo(info.seconds + hold, info.width, info.height, info.has_audio, info.fps)
    if upscale:
        w, h = SIZES_1080.get(aspect, SIZES_1080["9:16"])
        vf.append(f"scale={w}:{h}:flags=lanczos,{SHARPEN}")
    if LOOKS.get(look):
        vf.append(LOOKS[look])
    font = _font()
    if title and font:
        (work / "title.txt").write_text(title, encoding="utf-8")
        size = "h/30"
        vf.append(f"drawtext=fontfile='{font.replace(':', chr(92) + ':')}':textfile=title.txt:expansion=none:fontsize={size}:"
                  "fontcolor=white:borderw=3:bordercolor=black@0.6:x=(w-text_w)/2:y=h*0.12:"
                  "alpha='if(lt(t,0.3),0,if(lt(t,0.8),(t-0.3)/0.5,if(lt(t,2.6),1,if(lt(t,3.1),(3.1-t)/0.5,0))))'")
    if srt and burn:
        local = work / "subs.srt"
        if srt.resolve() != local.resolve():
            shutil.copyfile(srt, local)
        vf.append("subtitles=subs.srt:force_style='Fontname=Segoe UI,Bold=1,Fontsize=13,PrimaryColour=&H00FFFFFF,"
                  "OutlineColour=&H80000000,BorderStyle=1,Outline=2,Shadow=0,MarginV=60,Alignment=2'")
    end = max(0.0, info.seconds - 0.6)
    if cta and font:  # ad end card: appears 1.5 s before the held last frame and stays to the end
        (work / "cta.txt").write_text(cta, encoding="utf-8", newline="\n")
        start = max(0.0, info.seconds - hold - 1.5)
        vf.append(f"drawtext=fontfile='{font.replace(':', chr(92) + ':')}':textfile=cta.txt:expansion=none:fontsize=h/24:"
                  "fontcolor=white:box=1:boxcolor=0xF5B83D@0.92:boxborderw=28:x=(w-text_w)/2:y=h*0.78:"
                  f"alpha='if(lt(t,{start:.2f}),0,min(1,(t-{start:.2f})/0.35))'")
    vf.append(f"fade=t=in:d=0.35,fade=t=out:st={end:.3f}:d=0.6")
    args = ["-i", str(src.resolve())]
    pad = f"apad=pad_dur={hold}," if hold else ""   # sound runs under the held frame too
    if music:
        args += ["-stream_loop", "-1", "-i", str(music.resolve())]
        gain = 10 ** (music_db / 20)
        af = (f"[1:a]volume={gain:.4f},atrim=0:{info.seconds:.3f}[m];"
              f"[0:a]{pad}asplit=2[v1][v2];[m][v1]sidechaincompress=threshold=0.03:ratio=8:attack=20:release=400[duck];"
              f"[v2][duck]amix=inputs=2:duration=first:dropout_transition=0,loudnorm=I=-14:TP=-1.5:LRA=11,"
              f"afade=t=out:st={end:.3f}:d=0.6[aout]")
        maps = ["-filter_complex", f"[0:v]{','.join(vf)}[vout];{af}", "-map", "[vout]", "-map", "[aout]"]
    else:
        maps = ["-vf", ",".join(vf), "-af", f"{pad}loudnorm=I=-14:TP=-1.5:LRA=11,afade=t=out:st={end:.3f}:d=0.6"]
    tmp = dest.with_name(dest.stem + ".tmp" + dest.suffix)
    try:
        _ffmpeg([*args, *maps, *DELIVERY_X264,
                 "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-movflags", "+faststart", str(tmp.resolve())],
                max(900, info.seconds * 4), "hoàn thiện video", cwd=work)
    except FactoryError:
        tmp.unlink(missing_ok=True)
        raise
    tmp.replace(dest)
    return dest


def extract_audio(video: Path, dest: Path, start: float = 0.0, seconds: float | None = None) -> Path:
    """Cut a voice sample (mono MP3) out of a clip, e.g. to lock a character's voice."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    args = ["-ss", f"{start:.3f}", "-i", str(video)]
    if seconds:
        args += ["-t", f"{seconds:.3f}"]
    _ffmpeg([*args, "-vn", "-ac", "1", "-ar", "44100", "-c:a", "libmp3lame", "-q:a", "3", str(dest)],
            120, "tách giọng")
    return dest


def tail_clip(video: Path, dest: Path, seconds: float = TAIL_SECONDS) -> Path:
    """The last `seconds` of a clip (frozen ending dropped, no sound, at most 720 px wide), sent
    with the next chained scene so Muse sees how people and camera were moving, not one still."""
    info = probe(video)
    _, frozen = freeze_bounds(video, info.seconds)
    end = max(0.5, info.seconds - frozen)
    start = max(0.0, end - seconds)
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.stem + ".tmp.mp4")
    try:
        _ffmpeg(["-ss", f"{start:.3f}", "-t", f"{end - start:.3f}", "-i", str(video), "-an",
                 "-vf", "scale='min(720,iw)':-2,format=yuv420p", "-c:v", "libx264", "-preset", "veryfast",
                 "-crf", "20", "-movflags", "+faststart", str(tmp)], 120, "cắt đuôi cảnh trước")
    except FactoryError:
        tmp.unlink(missing_ok=True)
        raise
    tmp.replace(dest)
    return dest


def _gray_frames(path: Path, start: float, seconds: float, fps: float) -> list[bytes]:
    """Tiny 32x32 grey thumbnails of the frames in [start, start + seconds)."""
    proc = subprocess.run([require("ffmpeg"), "-hide_banner", "-loglevel", "error", "-ss", f"{max(0.0, start):.3f}",
                           "-t", f"{seconds:.3f}", "-i", str(path), "-an", "-vf",
                           f"fps={fps},scale=32:32,format=gray", "-f", "rawvideo", "-"],
                          capture_output=True, timeout=120)
    if proc.returncode != 0:
        return []
    raw = proc.stdout
    return [raw[i:i + 1024] for i in range(0, len(raw) - 1023, 1024)]


def match_head(prev: Path, prev_end: float, nxt: Path, fps: float, window: float = MATCH_WINDOW) -> float:
    """Seconds to skip at the start of a chained clip so it opens on the frame closest to the
    previous clip's last kept frame. Muse sometimes replays the last beat of the scene it
    continues (or eases in from a pose just before it); cutting there removes the stutter.
    0 when the opening frame is already the best match or nothing clearly matches better."""
    fps = fps or 24.0
    last = _gray_frames(prev, prev_end - 1.5 / fps, 1.5 / fps, fps)
    heads = _gray_frames(nxt, 0.0, window, fps)
    if not last or len(heads) < 2:
        return 0.0
    ref = last[-1]
    diffs = [sum(abs(a - b) for a, b in zip(ref, f)) / len(f) for f in heads]
    best = min(range(len(diffs)), key=diffs.__getitem__)
    if best == 0 or diffs[best] > diffs[0] * MATCH_GAIN:
        return 0.0
    return round(best / fps, 3)


def last_frame(video: Path, dest: Path) -> Path:
    """Save the hand-over frame of a clip as JPEG, to continue the next scene: the last frame
    before the picture freezes or eases to rest (see handover_tail), else the final frame."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    try:
        stats = clip_stats(video)
        at = stats.seconds - handover_tail(stats) - 1 / (stats.fps or 24.0)
    except (OSError, FactoryError, ValueError, subprocess.SubprocessError):
        stats, at = None, 0.0
    if stats and handover_tail(stats) > 0 and at > 0:
        try:
            _ffmpeg(["-ss", f"{at:.3f}", "-i", str(video), "-frames:v", "1", "-update", "1", "-q:v", "2", str(dest)],
                    120, "lấy khung bàn giao")
        except FactoryError:
            pass
        if dest.is_file():
            return dest
    _ffmpeg(["-sseof", "-0.25", "-i", str(video), "-update", "1", "-q:v", "2", str(dest)],
            120, "lấy khung cuối")
    if not dest.is_file():
        raise FactoryError("Không lấy được khung cuối")
    return dest
