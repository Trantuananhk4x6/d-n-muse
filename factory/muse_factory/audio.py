"""Audio analysis with ffmpeg + stdlib only: the beat grid, bars and sections of a song (to cut
a music video on the beat) and the speech pieces of a voice recording (one Muse clip each).

Beat tracking follows Ellis (2007): an onset-strength envelope (log-energy flux of the full
band plus a high band), a global tempo from its autocorrelation with a perceptual prior around
120 BPM, then dynamic programming that places beats on strong onsets spaced about one period
apart. Downbeats come from bass energy (kick drums land on beat 1 and 3 of a 4/4 bar).
"""

from __future__ import annotations

import math
import re
import subprocess
from array import array
from pathlib import Path

from .errors import FactoryError
from .media import _ffmpeg, require

RATE = 11025              # analysis sample rate
HOP = 256                 # one envelope frame = 23 ms
FPS = RATE / HOP
LOW_RATE = 1000           # bass band, for downbeats
MIN_BPM, MAX_BPM = 60.0, 180.0
MAX_SECONDS = 15 * 60     # longer files are analysed up to here
AUDIO_EXTS = {".mp3", ".wav", ".m4a", ".aac", ".ogg", ".flac", ".opus", ".wma", ".mp4", ".webm", ".mov"}


def seconds_of(path: Path) -> float:
    proc = subprocess.run([require("ffprobe"), "-v", "error", "-show_entries", "format=duration",
                           "-of", "default=nw=1:nk=1", str(path)],
                          capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
    try:
        return float(proc.stdout.strip())
    except ValueError:
        raise FactoryError("Không đọc được file âm thanh") from None


def decode(path: Path, rate: int = RATE, filters: str = "", seconds: float = MAX_SECONDS) -> array:
    """Mono signed 16-bit samples."""
    args = [require("ffmpeg"), "-hide_banner", "-loglevel", "error", "-t", f"{seconds:.3f}", "-i", str(path),
            "-vn", "-ac", "1", "-ar", str(rate)]
    if filters:
        args += ["-af", filters]
    proc = subprocess.run(args + ["-f", "s16le", "-"], capture_output=True, timeout=600)
    if proc.returncode != 0 or not proc.stdout:
        raise FactoryError("Không đọc được file âm thanh: " + proc.stderr.decode("utf-8", "replace")[-300:])
    samples = array("h")
    samples.frombytes(proc.stdout[:len(proc.stdout) // 2 * 2])
    return samples


# ---- beats ------------------------------------------------------------------------------
def frame_energy(samples: array, hop: int = HOP) -> list[float]:
    return [sum(x * x for x in samples[i:i + hop]) / hop for i in range(0, len(samples) - hop + 1, hop)]


def raw_flux(samples: array, hop: int = HOP) -> list[float]:
    """Positive log-energy change per frame, full band + high band (more of it = busier music)."""
    high = array("h", (max(-32768, min(32767, b - a)) for a, b in zip(samples, samples[1:])))
    full = [math.log1p(e) for e in frame_energy(samples, hop)]
    hi = [math.log1p(e) for e in frame_energy(high, hop)]
    n = min(len(full), len(hi))
    return [0.0] + [max(0.0, full[i] - full[i - 1]) + max(0.0, hi[i] - hi[i - 1]) for i in range(1, n)]


def onset_envelope(samples: array, hop: int = HOP, raw: list[float] | None = None) -> list[float]:
    """Onset strength: the flux minus its local mean, so only real attacks remain."""
    raw = raw_flux(samples, hop) if raw is None else raw
    win = 16
    out, acc = [], 0.0
    for i, x in enumerate(raw):       # subtract a moving average: only real attacks remain
        acc += x - (raw[i - win] if i >= win else 0.0)
        out.append(max(0.0, x - acc / min(i + 1, win)))
    return out


def tempo(env: list[float], fps: float = FPS) -> float:
    """Beats per minute, preferring tempos near 120 (half / double tempo ambiguity)."""
    n = len(env)
    if n < fps * 4:
        return 120.0
    # widen the onset spikes: a period between two whole frames must not split its peak
    kernel = (1, 2, 3, 2, 1)
    env = [sum(k * env[i + j - 2] for j, k in enumerate(kernel) if 0 <= i + j - 2 < n) / 9 for i in range(n)]
    best, best_lag = -1.0, 0
    scores = {}
    for lag in range(int(fps * 60 / MAX_BPM), int(fps * 60 / MIN_BPM) + 2):
        if lag >= n:
            break
        ac = sum(a * b for a, b in zip(env, env[lag:])) / (n - lag)
        bpm = fps * 60 / lag
        scores[lag] = ac
        weighted = ac * math.exp(-0.5 * (math.log2(bpm / 120.0) / 0.9) ** 2)
        if weighted > best:
            best, best_lag = weighted, lag
    if not best_lag:
        return 120.0
    a, b, c = scores.get(best_lag - 1, 0.0), scores[best_lag], scores.get(best_lag + 1, 0.0)
    shift = 0.5 * (a - c) / (a - 2 * b + c) if (a - 2 * b + c) < 0 else 0.0   # parabolic peak
    return round(fps * 60 / (best_lag + max(-0.5, min(0.5, shift))), 2)


def track_beats(env: list[float], period: float, tightness: float = 100.0) -> list[int]:
    """Frame index of every beat (dynamic programming over onset strength)."""
    n = len(env)
    if not n:
        return []
    mean = sum(env) / n
    sd = math.sqrt(sum((x - mean) ** 2 for x in env) / n) or 1.0
    local = [x / sd for x in env]
    lo, hi = max(1, round(period / 2)), max(2, round(period * 2))
    penalty = {d: -tightness * math.log(d / period) ** 2 for d in range(lo, hi + 1)}
    score, back = local[:], [-1] * n
    for t in range(n):
        best, arg = 0.0, -1
        for d in range(lo, min(hi, t) + 1):
            s = score[t - d] + penalty[d]
            if s > best or arg < 0:
                best, arg = s, t - d
        if arg >= 0 and best > 0:
            score[t] = local[t] + best
            back[t] = arg
    tail = range(max(0, n - int(period)), n)
    t = max(tail, key=lambda i: score[i])
    beats = []
    while t >= 0:
        beats.append(t)
        t = back[t]
    beats.reverse()
    return beats


def fill_grid(times: list[float], period: float, seconds: float) -> list[float]:
    """Beats before the first detected one and after the last, on the same period
    (intros and fade-outs often have no clear onsets)."""
    if not times:
        return [round(i * period, 3) for i in range(int(seconds / period) + 1)]
    head = []
    t = times[0] - period
    while t >= -0.05:
        head.append(max(0.0, t))
        t -= period
    tail = []
    t = times[-1] + period
    while t < seconds - 0.05:
        tail.append(t)
        t += period
    return [round(x, 3) for x in head[::-1] + times + tail]


def downbeat_phase(beats: list[float], bass: array, rate: int = LOW_RATE) -> int:
    """Which of the first four beats starts a bar: the one whose class has the most bass."""
    energy = [0.0] * 4
    win = int(0.08 * rate)
    for i, t in enumerate(beats):
        a = int(t * rate)
        energy[i % 4] += sum(x * x for x in bass[a:a + win]) / max(1, win)
    # beat 1 and beat 3 both carry kicks: of each pair, the louder is the downbeat
    pair = max((0, 1), key=lambda p: energy[p] + energy[p + 2])
    return pair if energy[pair] >= energy[pair + 2] else pair + 2


def _spread(values: list[float]) -> list[float]:
    """0 .. 1 between the 10th and 95th percentile (a few peaks do not flatten the rest)."""
    if not values:
        return []
    ordered = sorted(values)
    low, high = ordered[int(len(ordered) * 0.1)], ordered[min(len(ordered) - 1, int(len(ordered) * 0.95))]
    span = (high - low) or 1.0
    return [max(0.0, min(1.0, (v - low) / span)) for v in values]


def bar_levels(samples: array, bars: list[float], seconds: float, env: list[float] | None = None,
               rate: int = RATE) -> list[float]:
    """Energy of each bar, 0 (calmest) .. 1 (biggest): loudness plus how busy it is (`env` = raw flux).
    Mastered songs are almost equally loud everywhere; a chorus is still the busiest part."""
    edges = bars + [seconds]
    rms, busy = [], []
    for a, b in zip(edges, edges[1:]):
        seg = samples[int(a * rate):int(b * rate):4]   # every 4th sample is plenty for loudness
        rms.append(math.sqrt(sum(x * x for x in seg) / len(seg)) if len(seg) else 0.0)
        frames = (env or [])[int(a * FPS):int(b * FPS)]
        busy.append(sum(frames) / len(frames) if frames else 0.0)
    loud, active = _spread(rms), _spread(busy)
    if env is None:
        return [round(x, 3) for x in loud]
    return [round(0.5 * x + 0.5 * y, 3) for x, y in zip(loud, active)]


SECTION_NAMES = {"low": "Đoạn lắng", "mid": "Đoạn vừa", "high": "Cao trào"}


def level_name(energy: float) -> str:
    return "high" if energy >= 0.66 else "mid" if energy >= 0.33 else "low"


def find_sections(levels: list[float], bars: list[float], seconds: float, phrase: int = 4) -> list[dict]:
    """Group bars into sections where the loudness clearly changes, on phrase lines (4 bars)."""
    if not levels:
        return [{"start": 0.0, "end": round(seconds, 3), "energy": 0.5, "level": "mid", "name": "Cả bài"}]
    cuts = [0]
    for k in range(phrase, len(levels) - phrase + 1, phrase):
        before = levels[max(cuts[-1], k - phrase * 2):k]
        after = levels[k:k + phrase]
        jump = abs(sum(after) / len(after) - sum(before) / len(before))
        if jump >= 0.18 or k - cuts[-1] >= phrase * 4:
            cuts.append(k)
    cuts.append(len(levels))
    edges = [0.0] + bars[1:] + [seconds]     # the first section starts with the song
    out = []
    for a, b in zip(cuts, cuts[1:]):
        if b <= a:
            continue
        energy = round(sum(levels[a:b]) / (b - a), 3)
        level = level_name(energy)
        out.append({"start": round(edges[a], 3), "end": round(edges[b], 3), "energy": energy,
                    "level": level, "name": SECTION_NAMES[level], "bars": b - a})
    if out:
        out[0]["name"] = "Mở đầu" if out[0]["level"] != "high" else out[0]["name"]
        if len(out) > 1 and out[-1]["level"] != "high":
            out[-1]["name"] = "Kết"
    return out


def analyse(path: Path) -> dict:
    """Seconds, tempo, beats, bars (downbeats), per-bar loudness and sections of a song."""
    seconds = min(seconds_of(path), MAX_SECONDS)
    if seconds < 3:
        raise FactoryError("Bài nhạc quá ngắn (dưới 3 giây)")
    samples = decode(path)
    flux = raw_flux(samples)
    env = onset_envelope(samples, raw=flux)
    bpm = tempo(env)
    period = FPS * 60 / bpm
    beats = fill_grid([round(f / FPS, 3) for f in track_beats(env, period)], 60 / bpm, seconds)
    bass = decode(path, LOW_RATE, "lowpass=f=150,lowpass=f=150")
    phase = downbeat_phase(beats, bass)
    bars = beats[phase::4]
    if phase and beats[0] > 0.3:            # a pickup before the first full bar
        bars = [0.0] + bars
    levels = bar_levels(samples, bars, seconds, flux)
    return {"seconds": round(seconds, 3), "bpm": bpm, "beats": beats, "bars": bars, "levels": levels,
            "sections": find_sections(levels, bars, seconds)}


# ---- speech ----------------------------------------------------------------------------
_SILENCE = re.compile(r"silence_(start|end): (-?[\d.]+)")
PIECE_MAX = 9.0           # one Muse clip (10 s max) per piece, with slack for the clip head
PIECE_MIN = 2.0


def silences(path: Path, noise_db: float = -35.0, min_gap: float = 0.25) -> list[tuple[float, float]]:
    proc = subprocess.run([require("ffmpeg"), "-hide_banner", "-i", str(path), "-af",
                           f"silencedetect=noise={noise_db}dB:d={min_gap}", "-f", "null", "-"],
                          capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=600)
    out, start = [], None
    for kind, value in _SILENCE.findall(proc.stderr):
        if kind == "start":
            start = max(0.0, float(value))
        elif start is not None:
            out.append((start, float(value)))
            start = None
    return out


def speech_pieces(seconds: float, gaps: list[tuple[float, float]], longest: float = PIECE_MAX,
                  shortest: float = PIECE_MIN) -> list[tuple[float, float]]:
    """Split a recording into back-to-back pieces (no gaps, so the original voice can run
    under the joined clips) of at most `longest` seconds, cutting in the middle of pauses;
    a sentence longer than that is cut at its longest pause, or evenly when it has none."""
    cuts = sorted({round((a + b) / 2, 3) for a, b in gaps if 0.3 < (a + b) / 2 < seconds - 0.3})
    pieces: list[tuple[float, float]] = []
    start = 0.0
    while seconds - start > longest:
        fits = [c for c in cuts if start + shortest <= c <= start + longest]
        if fits:   # the latest pause that keeps the piece within one clip
            end = max(fits)
        else:
            end = start + min(longest, max(shortest, (seconds - start) / math.ceil((seconds - start) / longest)))
        pieces.append((round(start, 3), round(end, 3)))
        start = end
    pieces.append((round(start, 3), round(seconds, 3)))
    if len(pieces) > 1 and pieces[-1][1] - pieces[-1][0] < shortest:   # a scrap at the end
        a, _ = pieces[-2]
        if seconds - a <= longest + 1.0:
            pieces[-2:] = [(a, round(seconds, 3))]
    return pieces


def cut(src: Path, dest: Path, start: float, seconds: float, fade: float = 0.0) -> Path:
    """One slice of a song / voice as M4A (an audio reference for Muse)."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    af = [f"afade=t=in:d={fade}", f"afade=t=out:st={max(0.0, seconds - fade):.3f}:d={fade}"] if fade else []
    _ffmpeg(["-ss", f"{start:.3f}", "-t", f"{seconds:.3f}", "-i", str(src), "-vn", "-ac", "2", "-ar", "44100",
             *(["-af", ",".join(af)] if af else []), "-c:a", "aac", "-b:a", "160k", str(dest)], 120, "cắt âm thanh")
    return dest
