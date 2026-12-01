"""Voice match: bring a rendered clip's voice to the pitch of the character's real voice.

Muse mostly ignores an uploaded voice sample ([音频1]): a deep 99 Hz speaker came back at
123-162 Hz in every clip. Until Muse clones voices, the closest cheap fix is to shift the clip's
pitch to the speaker's own median pitch with ffmpeg rubberband, keeping formants (measured on
Anh Nhâm, 2026-12-01: pitch 130 -> 104 Hz, timbre similarity to the real voice 0.949 -> 0.968).

The caller names the reference per line (films: the character's uploaded/locked voice, else the
voice the film captured from that speaker's first line); a clip is only touched when its pitch is
off by more than TOLERANCE, and the shift is capped. Pure stdlib + ffmpeg.
"""

from __future__ import annotations

import array
import math
import subprocess
from pathlib import Path
from typing import Callable

from .media import _ffmpeg, require

RATE = 8000            # analysis sample rate: plenty for 70-400 Hz voices, cheap in pure Python
FRAME, HOP = 240, 160  # 30 ms frames every 20 ms
MIN_HZ, MAX_HZ = 70, 400
MAX_FRAMES = 80        # voiced frames analysed per file (evenly spread): ~2 s per clip
TOLERANCE = 0.06       # leave clips within 6 % of the real pitch alone
MAX_SHIFT = 0.25       # never shift by more than 25 % (about 4 semitones)


def _samples(path: Path, seconds: float = 30.0) -> array.array:
    out = subprocess.run([require("ffmpeg"), "-v", "error", "-i", str(path), "-t", str(seconds), "-vn",
                          "-ac", "1", "-ar", str(RATE), "-f", "s16le", "-"], capture_output=True, timeout=120)
    data = array.array("h")
    data.frombytes(out.stdout[: len(out.stdout) // 2 * 2])
    return data


def median_pitch(path: Path) -> float | None:
    """Median fundamental frequency (Hz) of the voiced frames; None without a clear voice."""
    x = _samples(path)
    starts = range(0, len(x) - FRAME, HOP)
    energy = [(math.sqrt(sum(v * v for v in x[s:s + FRAME:4]) / (FRAME / 4)), s) for s in starts]
    if not energy:
        return None
    loud = sorted(e for e, _s in energy)
    floor = max(600.0, loud[int(len(loud) * 0.4)])          # skip silence and room tone
    voiced = [s for e, s in energy if e >= floor]
    step = max(1, len(voiced) // MAX_FRAMES)
    lo, hi = RATE // MAX_HZ, RATE // MIN_HZ
    pitches: list[float] = []
    for s in voiced[::step]:
        f = x[s:s + FRAME]
        mean = sum(f) / FRAME
        f = [v - mean for v in f]
        zero = sum(v * v for v in f)
        if not zero:
            continue
        best_lag, best = 0, 0.0
        for lag in range(lo, hi + 1):
            c = sum(f[i] * f[i + lag] for i in range(FRAME - lag))
            if c > best:
                best_lag, best = lag, c
        if best_lag and best / zero > 0.45:
            pitches.append(RATE / best_lag)
    if len(pitches) < 10:
        return None
    pitches.sort()
    return pitches[len(pitches) // 2]


def shift_ratio(real: float | None, clip: float | None) -> float | None:
    """Pitch factor to apply to the clip, or None when it is close enough / unknown."""
    if not real or not clip:
        return None
    ratio = real / clip
    if abs(ratio - 1) <= TOLERANCE:
        return None
    return round(min(1 + MAX_SHIFT, max(1 - MAX_SHIFT, ratio)), 3)


def shifted(clip: Path, ratio: float, folder: Path) -> Path:
    """The clip with its audio pitch-shifted (formants kept), cached next to the clips."""
    dest = folder / f"{clip.stem}-giong{ratio:.3f}.mp4"
    if dest.is_file() and dest.stat().st_mtime >= clip.stat().st_mtime:
        return dest
    folder.mkdir(parents=True, exist_ok=True)
    _ffmpeg(["-i", str(clip), "-c:v", "copy", "-af", f"rubberband=pitch={ratio}:formant=preserved:pitchq=quality",
             "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", str(dest)], 600, "khớp giọng nhân vật")
    return dest


def _clip_pitch(clip: Path) -> float | None:
    """median_pitch, remembered next to the clip (<job>.pitch) until the clip changes."""
    memo = clip.with_suffix(".pitch")
    stamp = str(clip.stat().st_mtime)
    try:
        saved, value = memo.read_text(encoding="utf-8").split()
        if saved == stamp:
            return float(value) or None
    except (OSError, ValueError):
        pass
    pitch = median_pitch(clip)
    memo.write_text(f"{stamp} {pitch or 0}", encoding="utf-8")
    return pitch


def match_clips(scenes: list[dict], clips: list[Path],
                voice_for: Callable[[dict, Path], Path | None]) -> list[Path]:
    """Clips whose line has a reference voice (voice_for(scene, clip), None = leave it) moved to
    that voice's pitch, so one character keeps one voice across every scene."""
    out: list[Path] = []
    for scene, clip in zip(scenes, clips):
        ref = voice_for(scene, clip) if scene.get("dialogue") and scene.get("speaker") else None
        ratio = shift_ratio(_clip_pitch(ref), _clip_pitch(clip)) if ref and ref.is_file() else None
        out.append(shifted(clip, ratio, clip.parent / "giong") if ratio else clip)
    return out
