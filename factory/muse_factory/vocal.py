"""The singer's voice: pitch correction and the vocal mix (stdlib + ffmpeg rubberband).

A recorded or uploaded voice is aligned to the song (the booth measures its own latency),
cleaned, tuned and mixed over the instrumental:

- `tune_plan` reads the pitch of every sung note (normalised autocorrelation, pure Python) and
  moves it towards the written melody note when the singer is near it, else to the nearest
  note of the key: a late or improvised syllable never gets dragged to a wrong note.
  `strength` 0..1 = how far (0.5 natural, 1 = hard tune).
- `snap_plan` does the same without a melody (Muse's own singing in a music video): short
  windows of the voice snap to the key.
- `render_tuned` applies a plan: the voice is cut into segments, each shifted with rubberband
  (formants kept, so the voice stays the singer's) and stitched back with 12 ms crossfades.
- `auto_offset`: the browser's latency figure is only an estimate; the take is shifted so the
  syllable onsets (rises of the voice's energy) line up best with the written notes.
- `mix_song`: vocal chain (high-pass, de-ess, compression, presence, plate reverb), the
  instrumental ducks a little under the voice, -14 LUFS (two-pass linear loudnorm).
"""

from __future__ import annotations

import math
import operator
import shutil
import subprocess
from pathlib import Path

from . import audio, synth
from .errors import FactoryError
from .media import _ffmpeg, require

RATE = 11025              # analysis rate: enough for 70-1000 Hz voices
MIN_HZ, MAX_HZ = 70.0, 1000.0
WINDOW = 0.04             # analysis frame (s)
VOICED = 0.6              # normalised autocorrelation needed to call a frame sung
QUIET = 250               # int16 RMS below this = silence
NEAR = 160                # cents: closer than this to the written note -> that note
SKIP = 10                 # cents: already in tune
MAX_SHIFT = 700           # cents
FADE = 0.012              # crossfade between segments
MIN_SEG = 0.06
WINDOW_SECONDS = 5.0      # one ffmpeg run per ~5 s of voice
STRENGTHS = {"nhe": 0.45, "vua": 0.75, "chuan": 1.0}
SNAP_STEP = 0.1
VOCAL_CHAIN = ("highpass=f=85,deesser=i=0.35:m=0.5:f=0.5,"
               "acompressor=threshold=-21dB:ratio=3.2:attack=6:release=140:makeup=2.5,"
               "equalizer=f=280:t=q:w=1.1:g=-2.5,equalizer=f=3300:t=q:w=1.3:g=2.5,highshelf=f=9500:g=2")
PLATE = "aecho=0.8:0.72:41|89|137|193|271:0.3|0.24|0.18|0.12|0.08,lowpass=f=6500,highpass=f=220"


def hz(midi: float) -> float:
    return 440.0 * 2 ** ((midi - 69) / 12)


def cents(f: float, target: float) -> float:
    return 1200 * math.log2(f / target)


# ---- pitch -----------------------------------------------------------------------------------
def pitch(samples, at: float, rate: int = RATE) -> float | None:
    """Fundamental (Hz) of the frame starting at `at` s, None when unvoiced or silent."""
    w = int(WINDOW * rate)
    lo, hi = int(rate / MAX_HZ), int(rate / MIN_HZ) + 1
    a = int(at * rate)
    if a < 0 or a + w + hi > len(samples):
        return None
    x = [float(v) for v in samples[a:a + w + hi]]
    head = x[:w]
    energy = sum(map(operator.mul, head, head))
    if energy / w < QUIET * QUIET:
        return None
    nsdf = [0.0] * (hi + 1)
    for lag in range(lo, hi + 1):
        tail = x[lag:lag + w]
        r = sum(map(operator.mul, head, tail))
        m = energy + sum(map(operator.mul, tail, tail))
        nsdf[lag] = 2 * r / m if m else 0.0
    best = max(nsdf[lo:hi + 1])
    if best < VOICED:
        return None
    lag = next((k for k in range(lo + 1, hi) if nsdf[k] >= 0.88 * best and nsdf[k] >= nsdf[k - 1]
                and nsdf[k] >= nsdf[k + 1]), max(range(lo + 1, hi), key=lambda k: nsdf[k]))
    y0, y1, y2 = nsdf[lag - 1], nsdf[lag], nsdf[lag + 1]
    den = y0 - 2 * y1 + y2
    shift = 0.5 * (y0 - y2) / den if den else 0.0
    return rate / (lag + max(-0.5, min(0.5, shift)))


def span_pitch(samples, a: float, b: float, rate: int = RATE, *, steady: float = 0.0) -> float | None:
    """Median pitch of the middle of [a, b). With `steady` (cents), None when the readings
    spread wider than that (a slide between two notes)."""
    length = b - a - WINDOW
    if length <= 0:
        found = [pitch(samples, a, rate)]
    else:
        found = [pitch(samples, a + length * f, rate) for f in (0.2, 0.45, 0.7)]
    found = sorted(f for f in found if f)
    if not found:
        return None
    if steady and (len(found) < 2 or cents(found[-1], found[0]) > steady):
        return None
    return found[len(found) // 2]


def scale_pcs(key: int, scale: tuple[int, ...]) -> list[int]:
    return sorted((key + s) % 12 for s in scale)


def nearest_in_key(f: float, pcs: list[int]) -> float:
    m = 69 + 12 * math.log2(f / 440.0)
    base = math.floor(m)
    cands = [base + d for d in range(-2, 4) if (base + d) % 12 in pcs]
    return hz(min(cands, key=lambda c: abs(c - m)))


def _ratio(f: float, target: float, strength: float) -> float | None:
    c = cents(f, target)
    c -= 1200 * round(c / 1200)               # the singer's own octave
    if abs(c) < SKIP:
        return None
    shift = max(-MAX_SHIFT, min(MAX_SHIFT, -c * strength))
    return 2 ** (shift / 1200)


def tune_plan(samples, notes: list[dict], pcs: list[int], strength: float, rate: int = RATE) -> list[tuple[float, float, float]]:
    """(start, end, pitch ratio) for every note that needs moving."""
    plan = []
    for k, n in enumerate(notes):
        a = n["t"]
        b = a + n["d"] + 0.08
        if k + 1 < len(notes):
            b = min(b + 0.25, notes[k + 1]["t"]) if notes[k + 1]["t"] > a else b
        f = span_pitch(samples, a, b, rate)
        if not f:
            continue
        written = hz(n["midi"])
        c = cents(f, written)
        c -= 1200 * round(c / 1200)
        target = written if abs(c) <= NEAR else nearest_in_key(f, pcs)
        r = _ratio(f, target, strength)
        if r:
            plan.append((round(a, 3), round(b, 3), r))
    return plan


def snap_plan(samples, seconds: float, pcs: list[int], strength: float, rate: int = RATE) -> list[tuple[float, float, float]]:
    """No melody known: every short window of voice moves to the nearest note of the key."""
    plan = []
    t = 0.0
    while t + SNAP_STEP <= seconds:
        f = span_pitch(samples, t, t + SNAP_STEP, rate, steady=60)
        r = _ratio(f, nearest_in_key(f, pcs), strength) if f else None
        if r:
            if plan and plan[-1][1] >= t - 1e-6 and abs(cents(plan[-1][2], r)) < 15:
                plan[-1] = (plan[-1][0], round(t + SNAP_STEP, 3), plan[-1][2])
            else:
                plan.append((round(t, 3), round(t + SNAP_STEP, 3), r))
        t += SNAP_STEP
    return plan


def tile(plan: list[tuple[float, float, float]], seconds: float) -> list[tuple[float, float, float]]:
    """The plan as consecutive segments covering [0, seconds) (ratio 1 between notes)."""
    segs: list[tuple[float, float, float]] = []
    t = 0.0
    for a, b, r in sorted(plan):
        a, b = max(a, t), min(b, seconds)
        if b - a < MIN_SEG:
            continue
        if a - t > 0:
            segs.append((t, a, 1.0))
        segs.append((a, b, r))
        t = b
    if seconds - t > 0:
        segs.append((t, seconds, 1.0))
    merged: list[tuple[float, float, float]] = []
    for a, b, r in segs:                      # tiny pieces join their neighbour
        if merged and (b - a < MIN_SEG or abs(cents(merged[-1][2], r)) < 4):
            merged[-1] = (merged[-1][0], b, merged[-1][2])
        else:
            merged.append((a, b, r))
    if len(merged) > 1 and merged[0][1] - merged[0][0] < MIN_SEG:
        merged[1] = (merged[0][0], merged[1][1], merged[1][2])
        merged.pop(0)
    return merged


def _windows(segs: list[tuple[float, float, float]]) -> list[list[tuple[float, float, float]]]:
    out: list[list[tuple[float, float, float]]] = [[]]
    for s in segs:
        out[-1].append(s)
        if s[1] - out[-1][0][0] >= WINDOW_SECONDS and s[2] == 1.0:
            out.append([])
    return [w for w in out if w]


def render_tuned(src: Path, dest: Path, plan: list[tuple[float, float, float]], seconds: float) -> Path:
    """Apply a tuning plan to a mono WAV (44.1 kHz): shifted segments crossfaded into place."""
    segs = tile(plan, seconds)
    work = dest.parent / (dest.stem + ".parts")
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True)
    parts = []
    try:
        for n, win in enumerate(_windows(segs)):
            w0, w1 = win[0][0], win[-1][1]
            part = work / f"{n:04d}.wav"
            if all(r == 1.0 for _a, _b, r in win):
                _ffmpeg(["-ss", f"{w0:.4f}", "-t", f"{w1 - w0:.4f}", "-i", str(src), "-c:a", "pcm_s16le", str(part)],
                        120, "chỉnh cao độ giọng hát")
            else:
                graph = [f"[0:a]asplit={len(win)}" + "".join(f"[i{k}]" for k in range(len(win)))]
                for k, (a, b, r) in enumerate(win):
                    end = b - w0 + (FADE if k + 1 < len(win) else 0.0)
                    length = end - (a - w0)
                    chain = f"[i{k}]atrim=start={a - w0:.4f}:end={end:.4f},asetpts=PTS-STARTPTS"
                    if r != 1.0:
                        chain += (f",rubberband=pitch={r:.5f}:formant=preserved:pitchq=consistency:transients=smooth,"
                                  f"apad,atrim=end={length:.4f}")
                    graph.append(chain + f"[s{k}]")
                last = "[s0]"
                for k in range(1, len(win)):
                    graph.append(f"{last}[s{k}]acrossfade=d={FADE}:c1=tri:c2=tri[x{k}]")
                    last = f"[x{k}]"
                _ffmpeg(["-ss", f"{w0:.4f}", "-t", f"{w1 - w0 + FADE:.4f}", "-i", str(src), "-filter_complex",
                         ";".join(graph), "-map", last, "-c:a", "pcm_s16le", str(part)], 300, "chỉnh cao độ giọng hát")
            parts.append(part)
        listing = work / "list.txt"
        listing.write_text("".join(f"file '{p.resolve().as_posix()}'\n" for p in parts), encoding="utf-8")
        tmp = dest.with_name(dest.stem + ".tmp.wav")
        _ffmpeg(["-f", "concat", "-safe", "0", "-i", str(listing), "-af", f"apad,atrim=end={seconds:.4f}",
                 "-c:a", "pcm_s16le", str(tmp)], 300, "ghép giọng hát")
        tmp.replace(dest)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    return dest


# ---- alignment -------------------------------------------------------------------------------
ALIGN_HOP = 0.01          # 10 ms energy frames
ALIGN_SEARCH = 0.35       # look this far either way (s)
ALIGN_GAIN = 1.2          # a shift must beat "no shift" by this much to be trusted
ALIGN_LAG = 0.0           # measured: the energy rise lands in the frame where the syllable starts


def onset_curve(samples, rate: int = RATE) -> list[float]:
    """Rises of the log energy every 10 ms: where syllables start."""
    hop = max(1, int(rate * ALIGN_HOP))
    out, prev = [], None
    for a in range(0, len(samples) - hop, hop):
        frame = samples[a:a + hop]
        level = math.log10(1.0 + sum(map(operator.mul, frame, frame)) / hop)
        out.append(max(0.0, level - prev) if prev is not None else 0.0)
        prev = level
    # keep only the clear peaks (a syllable start), so a slow swell does not smear the match
    width = 6
    return [v if v >= 0.3 and v == max(out[max(0, k - width):k + width + 1]) else 0.0 for k, v in enumerate(out)]


def auto_offset(samples, notes: list[dict], rate: int = RATE) -> float:
    """Seconds the voice runs late against the melody (negative = early), 0 when unsure."""
    curve = onset_curve(samples, rate)
    if not curve or not notes:
        return 0.0
    frame = max(1, int(rate * ALIGN_HOP)) / rate          # the real frame length (110 samples = 9.98 ms)
    starts = [int(round((n["t"] + ALIGN_LAG) / frame)) for n in notes]
    reach = int(ALIGN_SEARCH / frame)

    def score(d: int) -> float:
        total = 0.0
        for f in starts:
            k = f + d
            if 1 <= k < len(curve) - 1:
                total += max(curve[k - 1], curve[k], curve[k + 1])
        return total

    base = score(0)
    best = max(range(-reach, reach + 1), key=lambda d: (score(d), -abs(d)))
    if score(best) <= max(base * ALIGN_GAIN, 1e-9):
        return 0.0
    return round(best * frame, 3)


# ---- intake ------------------------------------------------------------------------------------
def prepare(raw: Path, dest: Path, seconds: float, offset: float = 0.0, *, denoise: bool = True) -> Path:
    """Any recording -> mono 44.1 kHz WAV aligned to the song: `offset` s of the take come
    before the song's 0 (recorder latency) and are dropped; a negative offset pads silence."""
    af = ["highpass=f=70"]
    if denoise:
        af.append("afftdn=nr=10:nf=-45")
    if offset < 0:
        af.insert(0, f"adelay={int(-offset * 1000)}")
    af.append(f"apad,atrim=end={seconds:.4f}")
    args = (["-ss", f"{offset:.4f}"] if offset > 0 else []) + ["-i", str(raw), "-vn", "-ac", "1", "-ar", "44100",
                                                              "-af", ",".join(af), "-c:a", "pcm_s16le"]
    dest.parent.mkdir(parents=True, exist_ok=True)
    _ffmpeg([*args, str(dest)], 600, "nhận giọng hát")
    return dest


def has_voice(path: Path) -> bool:
    proc = subprocess.run([require("ffmpeg"), "-hide_banner", "-i", str(path), "-af", "volumedetect", "-f", "null", "-"],
                          capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300)
    for line in proc.stderr.splitlines():
        if "max_volume" in line:
            try:
                return float(line.split(":")[1].split()[0]) > -40
            except (IndexError, ValueError):
                return True
    return True


def tune(raw_wav: Path, dest: Path, seconds: float, strength: float, *, notes: list[dict] | None,
         pcs: list[int]) -> Path:
    """Tune a prepared voice: to the melody when known, else to the key. strength 0 = untouched."""
    if strength <= 0:
        shutil.copyfile(raw_wav, dest)
        return dest
    samples = audio.decode(raw_wav, RATE, "", seconds + 1)
    plan = tune_plan(samples, notes, pcs, strength) if notes else snap_plan(samples, seconds, pcs, strength)
    if not plan:
        shutil.copyfile(raw_wav, dest)
        return dest
    return render_tuned(raw_wav, dest, plan, seconds)


def mix_song(instrumental: Path, voice: Path, dest: Path, seconds: float, *, voice_db: float = 0.0) -> Path:
    """Vocal chain + plate reverb over the instrumental (ducked ~2 dB under the voice), mastered."""
    gain = 10 ** (voice_db / 20)
    graph = (f"[1:a]{VOCAL_CHAIN},volume={1.05 * gain:.3f},asplit=3[dry][send][sc];"
             f"[send]{PLATE},volume=0.42[wet];"
             f"[0:a]aformat=channel_layouts=stereo,volume=0.82[inst];"
             f"[sc]aformat=channel_layouts=stereo[scs];"
             f"[inst][scs]sidechaincompress=threshold=0.06:ratio=2.2:attack=25:release=300[duck];"
             f"[dry]pan=stereo|c0=c0|c1=c0[d2];[wet]pan=stereo|c0=c0|c1=0.92*c0,adelay=delays=0|11[w2];"
             f"[duck][d2][w2]amix=inputs=3:duration=first:normalize=0,"
             f"acompressor=threshold=-14dB:ratio=2:attack=15:release=250,alimiter=limit=0.93[out]")
    mixed = dest.with_name(dest.stem + ".mix.wav")
    tmp = dest.with_name(dest.stem + ".tmp" + dest.suffix)
    dest.parent.mkdir(parents=True, exist_ok=True)
    try:
        _ffmpeg(["-i", str(instrumental), "-i", str(voice), "-filter_complex", graph, "-map", "[out]",
                 "-t", f"{seconds:.3f}", "-ar", "44100", "-c:a", "pcm_s16le", str(mixed)], 900, "trộn giọng hát")
        _ffmpeg(["-i", str(mixed), "-af", synth.loudness_filter(mixed) + ",alimiter=limit=0.89:level=false",
                 "-ar", "44100", "-c:a", "aac", "-b:a", "224k", str(tmp)], 600, "master bài hát")
    finally:
        mixed.unlink(missing_ok=True)
    tmp.replace(dest)
    return dest


# ---- Muse's own singing (music video "AI ca sĩ") ---------------------------------------------
def clip_voice(clip: Path, dest: Path, start: float, seconds: float) -> Path:
    """The singing in a rendered clip: band-limited, denoised, mono 44.1 kHz."""
    _ffmpeg(["-ss", f"{start:.3f}", "-t", f"{seconds:.3f}", "-i", str(clip), "-vn", "-ac", "1", "-ar", "44100",
             "-af", f"highpass=f=110,lowpass=f=9000,afftdn=nr=12:nf=-40,loudnorm=I=-18:TP=-2:LRA=9,"
                    f"aresample=44100,afade=t=out:st={max(0.0, seconds - 0.08):.3f}:d=0.08,apad,atrim=end={seconds:.4f}",
             "-c:a", "pcm_s16le", str(dest)], 120, "lấy giọng hát từ cảnh")
    return dest


def place(pieces: list[tuple[Path, float]], seconds: float, dest: Path) -> Path:
    """Mono voice pieces laid at their song times on one silent track."""
    if not pieces:
        raise FactoryError("Chưa có đoạn hát nào")
    args, graph = [], []
    for k, (path, at) in enumerate(pieces):
        args += ["-i", str(path)]
        graph.append(f"[{k}:a]afade=t=in:d=0.03,adelay={int(at * 1000)}[p{k}]")
    graph.append("".join(f"[p{k}]" for k in range(len(pieces))) +
                 f"amix=inputs={len(pieces)}:duration=longest:normalize=0,apad,atrim=end={seconds:.4f}[out]")
    _ffmpeg([*args, "-filter_complex", ";".join(graph), "-map", "[out]", "-ac", "1", "-ar", "44100",
             "-c:a", "pcm_s16le", str(dest)], 600, "xếp giọng hát")
    return dest
