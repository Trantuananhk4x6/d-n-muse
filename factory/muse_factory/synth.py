"""A small stdlib music engine: a score (tempo, key, sections with chords and energy) becomes
instrument stems (mono WAV), which ffmpeg mixes and masters (sidechain pump, reverb, stereo
width, compression, -14 LUFS). Background music without vocals, royalty-free by construction.

Every note is synthesised once and cached (wavetables, FM electric piano, additive piano,
Karplus-Strong guitar), then placed on the timeline with C-speed list operations, so a
three-minute song renders in seconds without numpy.
"""

from __future__ import annotations

import json
import math
import operator
import random
import struct
import subprocess
import wave
from functools import lru_cache
from pathlib import Path

from . import instruments
from .media import _ffmpeg, require

SR = 24000
TABLE = 2048
MASK = TABLE - 1
TAIL = 2.5                     # seconds after the last bar for ringing notes
NOTE_NAMES = {"C": 0, "D": 2, "E": 4, "F": 5, "G": 7, "A": 9, "B": 11}
SCALES = {"major": (0, 2, 4, 5, 7, 9, 11), "minor": (0, 2, 3, 5, 7, 8, 10),
          "penta": (0, 2, 4, 7, 9), "penta_minor": (0, 3, 5, 7, 10)}

# key -> Vietnamese label, tempo range, instruments, drum / bass / keys patterns
STYLES: dict[str, dict] = {
    "lofi": {"label": "Lofi thư giãn", "bpm": (70, 88), "drums": "boombap", "bass": "sub", "keys": "ep",
             "pad": "soft", "lead": "ep", "swing": 0.14, "warm": True, "minor": True},
    "pop": {"label": "Pop tươi sáng", "bpm": (98, 122), "drums": "pop", "bass": "pulse", "keys": "pluck8",
            "pad": "saw", "lead": "lead", "swing": 0.0, "minor": False},
    "edm": {"label": "EDM sôi động", "bpm": (120, 128), "drums": "four", "bass": "offbeat", "keys": "pluck16",
            "pad": "supersaw", "lead": "square", "swing": 0.0, "pump": True, "minor": True},
    "cinematic": {"label": "Điện ảnh hùng tráng", "bpm": (64, 90), "drums": "epic", "bass": "drone",
                  "keys": "piano4", "pad": "strings", "lead": "strings", "arp": "harp", "horns": True,
                  "verse_lead": True, "swing": 0.0, "minor": True},
    "acoustic": {"label": "Acoustic mộc", "bpm": (82, 108), "drums": "soft", "bass": "root5", "keys": "strum",
                 "pad": "soft", "lead": "flute", "swing": 0.08, "minor": False},
    "ballad": {"label": "Ballad cảm xúc", "bpm": (60, 76), "drums": "ballad", "bass": "sub", "keys": "piano8",
               "pad": "strings", "lead": "piano", "verse_lead": True, "swing": 0.0, "minor": False},
    "vui": {"label": "Vui tươi, lễ hội", "bpm": (108, 128), "drums": "pop", "bass": "pulse", "keys": "pizz8",
            "pad": "saw", "lead": "glock", "swing": 0.0, "minor": False, "scale": "penta"},
    "dangian": {"label": "Dân tộc Việt (đàn tranh, sáo)", "bpm": (70, 96), "drums": "soft", "bass": "root5",
                "keys": "tranh", "pad": "soft", "lead": "flute", "verse_lead": True, "swing": 0.0, "minor": False,
                "scale": "penta"},
    "piano": {"label": "Piano mộc, sâu lắng", "bpm": (60, 80), "drums": "none", "bass": "drone", "keys": "piano8",
              "pad": "strings", "lead": "piano", "verse_lead": True, "swing": 0.0, "minor": False, "quiet_pad": True},
}


# ---- building blocks ----------------------------------------------------------------------
def _table(harmonics: list[tuple[int, float]]) -> list[float]:
    t = [sum(a * math.sin(2 * math.pi * k * i / TABLE) for k, a in harmonics) for i in range(TABLE)]
    peak = max(abs(x) for x in t) or 1.0
    return [x / peak for x in t]


SINE = _table([(1, 1.0)])
SAW = _table([(k, 1 / k) for k in range(1, 17)])
SOFTSAW = _table([(k, 1 / k ** 1.3) for k in range(1, 7)])
SQUARE = _table([(k, 1 / k) for k in range(1, 12, 2)])
TRI = _table([(k, (-1) ** ((k - 1) // 2) / k ** 2) for k in range(1, 10, 2)])


def freq(midi: float) -> float:
    return 440.0 * 2 ** ((midi - 69) / 12)


def osc(table: list[float], hz: float, n: int, cents: float = 0.0, phase: float = 0.0) -> list[float]:
    inc = hz * 2 ** (cents / 1200) * TABLE / SR
    return [table[int(phase + i * inc) & MASK] for i in range(n)]


@lru_cache(maxsize=256)
def envelope(n: int, attack: float, decay: float, sustain: float, release: float) -> tuple[float, ...]:
    """Linear attack, exponential decay to sustain, linear release over the last `release` s."""
    a, r = max(1, int(attack * SR)), max(1, int(release * SR))
    k = 1 / max(1e-4, decay * SR)
    out = []
    for i in range(n):
        v = i / a if i < a else sustain + (1 - sustain) * math.exp(-(i - a) * k)
        if i > n - r:
            v *= (n - i) / r
        out.append(v)
    return tuple(out)


def shape(x: list[float], env: tuple[float, ...], gain: float = 1.0) -> list[float]:
    return [a * b * gain for a, b in zip(x, env)]


def lowpass(x: list[float], cutoff: float) -> list[float]:
    alpha = 1 - math.exp(-2 * math.pi * cutoff / SR)
    y, out = 0.0, []
    for v in x:
        y += alpha * (v - y)
        out.append(y)
    return out


def noise(n: int, seed: int) -> list[float]:
    rng = random.Random(seed)
    return [rng.uniform(-1, 1) for _ in range(n)]


def highpass(x: list[float]) -> list[float]:
    return [b - a for a, b in zip([0.0] + x, x)]


# ---- instruments (cached per pitch and length) -------------------------------------------
# synth voices played by a real recording when the instrument set is installed (instruments.py)
REAL = {"piano": "piano", "bell": "glock", "glock": "glock", "pizz": "pizz", "harp": "harp", "tranh": "tranh",
        "flute": "flute", "whistle": "flute", "horn": "horn"}
# voices that only exist as recordings: what plays them without the set
STAND_IN = {"pizz": "pluck", "harp": "guitar", "tranh": "guitar", "glock": "bell", "flute": "whistle",
            "horn": "strings"}
REAL_HITS = ("snare", "rim", "hat", "openhat", "clap", "shaker", "tom", "crash", "bassdrum", "timpani")
HIT_STAND_IN = {"bassdrum": "kick", "timpani": "tom"}


def note(kind: str, midi: int, n: int) -> tuple[float, ...]:
    return _note(kind, midi, n, instruments.ready())


@lru_cache(maxsize=512)
def _note(kind: str, midi: int, n: int, real: bool) -> tuple[float, ...]:
    if real:
        inst = ("cellos" if midi < 55 else "violins") if kind == "strings" else REAL.get(kind)
        sound = instruments.pitched(inst, midi, n) if inst else None
        if sound is not None:
            return tuple(x * 0.7 for x in sound)
    kind = STAND_IN.get(kind, kind)
    hz = freq(midi)
    if kind == "ep":                     # FM electric piano: bright attack, mellow body
        out = []
        w = 2 * math.pi * hz / SR
        for i in range(n):
            t = i / SR
            out.append(math.sin(w * i + 1.8 * math.exp(-t * 5) * math.sin(w * i)) * math.exp(-t * 1.6))
        return tuple(shape(out, envelope(n, 0.004, 9, 1.0, 0.08), 0.7))
    if kind == "piano":                  # additive, upper partials die first
        out = [0.0] * n
        for k, (amp, dec) in enumerate(((1.0, 1.3), (0.45, 2.2), (0.25, 3.4), (0.12, 5.0), (0.06, 7.0)), start=1):
            inc = hz * k * (1 + 0.0004 * k * k) * TABLE / SR
            out = [o + amp * SINE[int(i * inc) & MASK] * math.exp(-i / SR * dec) for i, o in enumerate(out)]
        return tuple(shape(out, envelope(n, 0.002, 9, 1.0, 0.12), 0.45))
    if kind in ("guitar", "pluckbass"):  # Karplus-Strong string
        period = max(2, int(SR / hz))
        rng = random.Random(midi)
        buf = [rng.uniform(-1, 1) for _ in range(period)]
        out, damp = [], 0.996 if kind == "guitar" else 0.992
        for i in range(n):
            j = i % period
            v = buf[j]
            buf[j] = damp * 0.5 * (v + buf[(j + 1) % period])
            out.append(v)
        return tuple(shape(lowpass(out, 3200 if kind == "guitar" else 900), envelope(n, 0.001, 9, 1.0, 0.05), 0.8))
    if kind in ("pluck", "bell"):        # synth pluck / mallet
        table = SOFTSAW if kind == "pluck" else SINE
        body = [a + 0.5 * b for a, b in zip(osc(table, hz, n), osc(SINE, hz * (2 if kind == "pluck" else 3.01), n))]
        dec = 0.18 if kind == "pluck" else 0.5
        return tuple(shape(lowpass(body, 4200), envelope(n, 0.003, dec, 0.0, 0.05), 0.5))
    if kind in ("soft", "saw", "supersaw", "strings"):   # pads: detuned voices, slow attack
        table = {"soft": TRI, "saw": SOFTSAW, "supersaw": SAW, "strings": SAW}[kind]
        spread = {"soft": (-6, 6), "saw": (-8, 8), "supersaw": (-14, -5, 5, 14), "strings": (-7, 0, 7)}[kind]
        mix = [0.0] * n
        for c, cents in enumerate(spread):
            mix = list(map(operator.add, mix, osc(table, hz, n, cents, phase=c * 311.0)))
        cutoff = {"soft": 1400, "saw": 2600, "supersaw": 5200, "strings": 2200}[kind]
        attack = {"soft": 0.25, "saw": 0.08, "supersaw": 0.02, "strings": 0.45}[kind]
        return tuple(shape(lowpass(mix, cutoff), envelope(n, attack, 0.6, 0.8, 0.35), 0.5 / len(spread)))
    if kind in ("sub", "drone"):
        body = [a + 0.25 * b for a, b in zip(osc(SINE, hz, n), osc(TRI, hz * 2, n))]
        return tuple(shape(body, envelope(n, 0.008 if kind == "sub" else 0.4, 0.4, 0.75, 0.06), 0.8))
    if kind in ("saw", "square", "whistle", "lead"):     # leads with delayed vibrato
        table = {"square": SQUARE, "whistle": SINE}.get(kind, SOFTSAW)
        out, ph = [], 0.0
        base = hz * TABLE / SR
        for i in range(n):
            vib = 1 + 0.005 * min(1.0, i / (0.25 * SR)) * math.sin(2 * math.pi * 5.2 * i / SR)
            ph += base * vib
            out.append(table[int(ph) & MASK])
        return tuple(shape(lowpass(out, 3800), envelope(n, 0.02, 0.3, 0.7, 0.08), 0.42))
    raise ValueError(kind)


def drum(kind: str, variant: int = 0) -> tuple[float, ...]:
    return _drum(kind, variant, instruments.ready())


@lru_cache(maxsize=64)
def _drum(kind: str, variant: int, real: bool) -> tuple[float, ...]:
    if real and kind in REAL_HITS:
        sound = instruments.hit(kind, variant)
        if sound is not None:
            return sound
    if real and kind == "riser":                # a cymbal swell peaking on the downbeat
        sound = instruments.hit("swell")
        if sound is not None:
            return sound[:int(1.8 * SR)]
    kind = HIT_STAND_IN.get(kind, kind)
    if kind == "kick":
        n = int(0.42 * SR)
        out, ph = [], 0.0
        for i in range(n):
            t = i / SR
            ph += 2 * math.pi * (45 + 85 * math.exp(-t * 32)) / SR
            out.append(math.sin(ph) * math.exp(-t * 7.5))
        click = noise(int(0.004 * SR), 1)
        return tuple(o + (0.3 * click[i] if i < len(click) else 0.0) for i, o in enumerate(out))
    if kind in ("snare", "rim"):
        n = int((0.24 if kind == "snare" else 0.08) * SR)
        nz = highpass(noise(n, 2))
        return tuple(0.7 * nz[i] * math.exp(-i / SR * (17 if kind == "snare" else 45))
                     + 0.5 * math.sin(2 * math.pi * 190 * i / SR) * math.exp(-i / SR * 28) for i in range(n))
    if kind == "clap":
        n = int(0.3 * SR)
        nz = highpass(noise(n, 3))
        def amp(t: float) -> float:
            bursts = sum(math.exp(-(t - s) * 180) for s in (0.0, 0.011, 0.022) if t >= s)
            return bursts + (math.exp(-(t - 0.022) * 12) if t >= 0.022 else 0.0)
        return tuple(0.6 * nz[i] * amp(i / SR) for i in range(n))
    if kind in ("hat", "openhat", "shaker"):
        dur, dec = {"hat": (0.06, 70), "openhat": (0.32, 9), "shaker": (0.11, 30)}[kind]
        n = int(dur * SR)
        nz = highpass(highpass(noise(n, 4 if kind != "shaker" else 5)))
        att = int(0.012 * SR) if kind == "shaker" else 1
        return tuple(0.35 * nz[i] * min(1.0, i / att) * math.exp(-i / SR * dec) for i in range(n))
    if kind == "crash":
        n = int(2.2 * SR)
        nz = highpass(noise(n, 6))
        return tuple(0.28 * nz[i] * math.exp(-i / SR * 2.0) for i in range(n))
    if kind == "tom":
        n = int(0.7 * SR)
        out, ph = [], 0.0
        for i in range(n):
            t = i / SR
            ph += 2 * math.pi * (78 + 40 * math.exp(-t * 14)) / SR
            out.append(math.sin(ph) * math.exp(-t * 5))
        return tuple(out)
    if kind == "riser":                      # noise swell into a big section
        n = int(1.8 * SR)
        nz = lowpass(highpass(noise(n, 7)), 6000)
        return tuple(0.3 * nz[i] * (i / n) ** 2 for i in range(n))
    raise ValueError(kind)


# ---- harmony --------------------------------------------------------------------------------
def parse_chord(name: str, key: int, minor: bool) -> tuple[int, tuple[int, ...]]:
    """'Am', 'F#', 'Bb7', 'Csus4', 'Gmaj7' or a roman numeral ('vi', 'IV') -> (root pc, intervals)."""
    s = (name or "").strip()
    roman = {"i": 0, "ii": 1, "iii": 2, "iv": 3, "v": 4, "vi": 5, "vii": 6}
    low = s.lower().rstrip("°o7")
    if low in roman:
        scale = SCALES["minor" if minor else "major"]
        root = (key + scale[roman[low]]) % 12
        third = (scale[(roman[low] + 2) % 7] - scale[roman[low]]) % 12
        return root, (0, third, 7)
    if not s or s[0].upper() not in NOTE_NAMES:
        return key, (0, 3 if minor else 4, 7)
    root = NOTE_NAMES[s[0].upper()]
    rest = s[1:]
    if rest.startswith(("#", "♯")):
        root, rest = root + 1, rest[1:]
    elif rest.startswith(("b", "♭")) and not rest.startswith("b5"):
        root, rest = root - 1, rest[1:]
    quality = rest.lower()
    if quality.startswith("sus2"):
        iv = (0, 2, 7)
    elif quality.startswith("sus"):
        iv = (0, 5, 7)
    elif quality.startswith("dim"):
        iv = (0, 3, 6)
    elif quality.startswith("m") and not quality.startswith("maj"):
        iv = (0, 3, 7, 10) if "7" in quality else (0, 3, 7)
    else:
        iv = (0, 4, 7, 11) if "maj7" in quality else (0, 4, 7, 10) if "7" in quality else (0, 4, 7)
    return root % 12, iv


def voicing(root: int, intervals: tuple[int, ...], low: int = 55, high: int = 70) -> list[int]:
    """Chord tones folded into one octave window (smooth voice leading between chords)."""
    notes = []
    for iv in intervals:
        m = 48 + (root + iv) % 12
        while m < low:
            m += 12
        while m > high:
            m -= 12
        notes.append(m)
    return sorted(notes)


# ---- arrangement -----------------------------------------------------------------------------
class Mix:
    def __init__(self, seconds: float) -> None:
        self.n = int(seconds * SR)
        self.stems: dict[str, list[float]] = {}

    def add(self, stem: str, at: float, sound: tuple[float, ...] | list[float], gain: float = 1.0) -> None:
        buf = self.stems.setdefault(stem, [0.0] * self.n)
        a = int(at * SR)
        if a >= self.n or a < 0:
            return
        b = min(self.n, a + len(sound))
        part = sound[:b - a]
        if gain == 1.0:
            buf[a:b] = map(operator.add, buf[a:b], part)
        else:
            buf[a:b] = [x + gain * y for x, y in zip(buf[a:b], part)]


DRUMS = {   # 16th-step positions per bar
    "four": {"kick": (0, 4, 8, 12), "clap": (4, 12), "openhat": (2, 6, 10, 14)},
    "pop": {"kick": (0, 7, 8, 10), "snare": (4, 12), "hat": (0, 2, 4, 6, 8, 10, 12, 14)},
    "boombap": {"kick": (0, 7, 10), "snare": (4, 12), "hat": (0, 2, 4, 6, 8, 10, 12, 14)},
    "soft": {"kick": (0, 8), "rim": (4, 12), "shaker": tuple(range(0, 16, 2))},
    "ballad": {"kick": (0, 8, 10), "snare": (4, 12), "hat": (0, 4, 8, 12)},
    "epic": {"timpani": (0, 6, 8, 11, 14), "bassdrum": (0, 8), "kick": (0, 8)},
    "none": {},
}


def melody(rng: random.Random, scale: tuple[int, ...], key: int, bars: int = 2) -> list[tuple[float, float, int]]:
    """A short hook (beat offset, length in beats, scale degree), reused in every big section
    so the song has something to remember."""
    rhythms = [(1, 0.5, 0.5, 1, 1), (0.5, 0.5, 1, 0.5, 0.5, 1), (1.5, 0.5, 1, 1), (0.75, 0.75, 0.5, 1, 1)]
    out, t, deg = [], 0.0, rng.choice((0, 2, 4))
    for _bar in range(bars):
        for length in rng.choice(rhythms):
            step = rng.choice((-1, 1, 1, 2, -2, 0)) if out else 0
            deg = max(-2, min(len(scale) + 2, deg + step))
            out.append((t, length * 0.9, deg))
            t += length
    out[-1] = (out[-1][0], out[-1][1], 0)   # resolve home
    return out


def degree_midi(deg: int, scale: tuple[int, ...], key: int, octave: int = 72) -> int:
    o, i = divmod(deg, len(scale))
    return octave + key + scale[i] + 12 * o


def lead_voicing(prev: list[int] | None, root: int, intervals: tuple[int, ...],
                 low: int = 52, high: int = 74) -> list[int]:
    """The chord placed so every voice moves as little as possible from the previous chord, the
    way a pianist or a string section changes chords (no block jumps between bars)."""
    base = voicing(root, intervals)
    if not prev:
        return base
    cands = []
    for inv in range(len(base)):
        v = sorted(base[inv:] + [m + 12 for m in base[:inv]])
        for shift in (-12, 0, 12):
            c = [m + shift for m in v]
            if low <= c[0] and c[-1] <= high:
                cands.append(c)

    def cost(c: list[int]) -> int:
        n = min(len(c), len(prev))
        return sum(abs(a - b) for a, b in zip(c[:n], prev[:n])) + 3 * abs(len(c) - len(prev))
    return min(cands, key=cost) if cands else base


# one bar of a sung line: (onset, length) in beats; slow songs move in eighths, fast ones breathe
RHYTHMS = {
    "busy": (((0, 0.5), (0.5, 0.5), (1, 1), (2, 1), (3, 1)), ((0, 1.5), (1.5, 0.5), (2, 0.5), (2.5, 0.5), (3, 1)),
             ((0, 0.75), (0.75, 0.75), (1.5, 0.5), (2, 1), (3, 1)), ((0.5, 0.5), (1, 0.5), (1.5, 0.5), (2, 2))),
    "calm": (((0, 1.5), (1.5, 0.5), (2, 2)), ((0, 1), (1, 1), (2, 2)), ((0.5, 0.5), (1, 1.5), (2.5, 1.5)),
             ((0, 2), (2, 1), (3, 1))),
}
CADENCE = ((0, 1), (1, 3))
LEAD_CENTER = {"flute": 76, "whistle": 76, "glock": 84, "bell": 79, "tranh": 69, "piano": 72, "strings": 72,
               "ep": 72, "lead": 72, "square": 72, "horn": 62}


def phrase_melody(rng: random.Random, scale: tuple[int, ...], key: int, chords: list[set[int]],
                  center: int, busy: bool) -> list[tuple[float, float, int]]:
    """A singable line (beat offset, length, midi) over the bars of a section, in 4-bar phrases:
    motif, the motif again, an answer, a cadence held long. Strong beats land on chord tones
    nearest the previous note (stepwise, singable), weak beats move by scale steps, the line
    rises through a phrase and falls into its cadence; the last note of the section is home."""
    notes = [m for m in range(center - 14, center + 15) if (m - key) % 12 in scale]
    pool = RHYTHMS["busy" if busy else "calm"]
    motif, answer = rng.choice(pool), rng.choice(pool)
    cur = min(notes, key=lambda m: abs(m - center))
    out: list[tuple[float, float, int]] = []
    for b, pcs in enumerate(chords):
        pos = b % 4
        rhythm = CADENCE if pos == 3 else answer if pos == 2 else motif
        for i, (at, length) in enumerate(rhythm):
            last = b == len(chords) - 1 and i == len(rhythm) - 1
            if at in (0, 2) or pos == 3:
                tones = [m for m in notes if m % 12 in pcs] or notes
                if last:
                    tones = [m for m in notes if (m - key) % 12 == 0] or tones
                aim = cur + (2 if pos < 2 else -2 if pos == 3 else 0)
                cur = min(tones, key=lambda m: abs(m - aim) + (0.6 if m == cur else 0.0))
            else:
                idx = min(range(len(notes)), key=lambda k: abs(notes[k] - cur))
                step = rng.choice((-1, 1, 1, 2, -2))
                if cur > center + 7:
                    step = -abs(step)
                elif cur < center - 5:
                    step = abs(step)
                cur = notes[max(0, min(len(notes) - 1, idx + step))]
            out.append((b * 4 + at, length * 0.92, cur))
    return out


def reverb_ir(dest: Path, seconds: float = 2.2, rt60: float = 1.9) -> Path:
    """A stereo room impulse (decorrelated decaying noise, darker as it fades, a few early
    reflections after a short pre-delay) for ffmpeg's afir: a smooth hall instead of echoes."""
    rng = random.Random(1)
    n = int(seconds * SR)
    pre = int(0.018 * SR)
    chans = []
    for c in range(2):
        out, lp = [0.0] * n, 0.0
        for i in range(pre, n):
            t = (i - pre) / SR
            cut = 0.55 - 0.4 * min(1.0, t / rt60)          # high end dies first
            lp += cut * (rng.uniform(-1, 1) - lp)
            out[i] = lp * math.exp(-6.9 * t / rt60)
        for k, (at, g) in enumerate(((0.011, 0.5), (0.019, 0.35), (0.029, 0.28), (0.041, 0.2))):
            out[pre + int((at + 0.003 * c * (k % 2)) * SR)] += g
        chans.append(out)
    # unit energy per channel: convolved (afir irnorm=-1) the hall comes back at the level of what
    # went in, so REVERB_WET and the sends read as real proportions of the dry sound
    norms = [math.sqrt(sum(x * x for x in ch)) or 1.0 for ch in chans]
    with wave.open(str(dest), "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes(struct.pack(f"<{2 * n}h", *(int(x / norms[c] * 32767) for pair in zip(*chans)
                                                   for c, x in enumerate(pair))))
    return dest


def render_stems(score: dict, folder: Path) -> tuple[dict[str, Path], float]:
    """Synthesise every stem of a normalised score into folder/<stem>.wav."""
    style = STYLES[score["style"]]
    bpm, key, minor = score["bpm"], score["key"], score["minor"]
    beat = 60.0 / bpm
    bar = 4 * beat
    total_bars = sum(s["bars"] for s in score["sections"])
    seconds = total_bars * bar + TAIL
    mix = Mix(seconds)
    rng = random.Random(score.get("seed", 7))
    scale = SCALES[style.get("scale") or ("minor" if minor else "major")]
    swing = style.get("swing", 0.0)
    center = LEAD_CENTER.get(style.get("lead") or "", 72)
    lines: dict[tuple, list[tuple[float, float, int]]] = {}   # one melody per section kind: choruses repeat
    prev_tones: list[int] | None = None

    def step_time(bar_start: float, step: int) -> float:
        t = bar_start + step * beat / 4
        return t + (swing * beat / 2 if step % 4 == 2 else 0.0)

    t0 = 0.0
    prev_level = "low"
    for si, sec in enumerate(score["sections"]):
        level = sec["level"]
        chords = [parse_chord(c, key, minor) for c in sec["chords"]] or [parse_chord("i" if minor else "I", key, minor)]
        rising = si + 1 < len(score["sections"]) and score["sections"][si + 1]["level"] == "high" and level != "high"
        if level == "high" and prev_level != "high" and si and style["drums"] != "none":
            mix.add("drums", t0, drum("crash"), 0.9)
        elif si and level != "low" and style["drums"] != "none":
            mix.add("drums", t0, drum("crash"), 0.45)         # a lighter mark on every new section
        line: list[tuple[float, float, int]] = []
        if style.get("lead") and (level == "high" or (level == "mid" and style.get("verse_lead"))):
            sig = (sec["name"], tuple(sec["chords"]), sec["bars"], level)
            if sig not in lines:
                pcs = [{(r + i) % 12 for i in ivs} for r, ivs in (chords[b % len(chords)] for b in range(sec["bars"]))]
                lines[sig] = phrase_melody(random.Random(f"{score.get('seed', 7)}-{sig}"), scale, key, pcs,
                                           center + (0 if level == "high" else -3), busy=bpm < 100)
            line = lines[sig]
        for b in range(sec["bars"]):
            bs = t0 + b * bar
            root, iv = chords[b % len(chords)]
            tones = prev_tones = lead_voicing(prev_tones, root, iv)
            n_bar = int(bar * SR)
            # pad: the whole bar (quiet in calm sections, gone in the busiest acoustic ones)
            pad_gain = {"low": 0.6, "mid": 0.65, "high": 0.8}[level] * (0.45 if style.get("quiet_pad") else 1.0)
            for m in tones:
                mix.add("pad", bs, note(style["pad"], m, n_bar + int(0.4 * SR)), pad_gain)
            # keys pattern
            keys = style["keys"]
            if keys == "ep":
                for at, length in ((0, 1.5), (1.5, 1.0), (2.5, 1.5)) if level != "low" else ((0, 3.5),):
                    for m in tones:
                        mix.add("keys", bs + at * beat + rng.uniform(0, 0.012), note("ep", m, int(length * beat * SR)), 0.6)
            elif keys.startswith("piano"):
                per = 8 if keys == "piano8" or level == "high" else 4
                seq = tones + [tones[0] + 12] + tones[1:][::-1]
                for k in range(per if level != "low" else 4):
                    m = seq[k % len(seq)] + (12 if level == "high" and k % 4 == 3 else 0)
                    mix.add("keys", bs + k * (4 / per) * beat, note("piano", m, int(1.6 * beat * SR)), 0.75)
            elif keys in ("pizz8", "tranh"):      # plucked strings: broken chords in eighths
                inst = "pizz" if keys == "pizz8" else "tranh"
                seq = tones + [tones[0] + 12, tones[1] + 12, tones[2] + 12 if len(tones) > 2 else tones[0] + 12]
                order = (0, 2, 1, 3, 2, 4, 3, 1) if level != "low" else (0, 2, 4, 2)
                per = len(order)
                for k, idx in enumerate(order):
                    m = seq[idx % len(seq)]
                    mix.add("keys", step_time(bs, k * 16 // per) + rng.uniform(0, 0.008),
                            note(inst, m, int((1.2 if inst == "tranh" else 0.5) * beat * SR)),
                            rng.uniform(0.55, 0.7) if k % 2 else 0.75)
            elif keys.startswith("pluck"):
                per = 16 if keys == "pluck16" and level == "high" else 8
                seq = tones + [tones[0] + 12, tones[1] + 12]
                if level != "low":
                    for k in range(per):
                        m = seq[(k * 2 + (k // 4)) % len(seq)]
                        mix.add("keys", step_time(bs, k * 16 // per), note("pluck", m, int(0.45 * beat * SR)), 0.5)
            elif keys == "strum":
                pattern = ((0, 1), (1, 1), (1.5, -1), (2.5, -1), (3, 1), (3.5, -1)) if level != "low" else ((0, 1), (2, 1))
                strings = [tones[0] - 12] + tones + [tones[1] + 12]
                for at, direction in pattern:
                    order = strings if direction > 0 else strings[::-1]
                    for k, m in enumerate(order):
                        mix.add("keys", bs + at * beat + k * 0.012, note("guitar", m, int(1.4 * beat * SR)),
                                0.45 if direction > 0 else 0.3)
            # arpeggio layer (harp) where the song breathes
            if style.get("arp") and level != "high":
                up = tones + [tones[0] + 12, tones[1] + 12]
                for k in range(8):
                    m = up[k % len(up)] + (12 if k >= len(up) else 0)
                    mix.add("keys", bs + k * beat / 2, note(style["arp"], m, int(1.5 * beat * SR)), 0.45)
            # bass
            bass = style["bass"]
            low_root = 36 + root % 12
            if low_root > 43:
                low_root -= 12
            hits: tuple[tuple[float, float, int], ...]
            if bass == "drone" or level == "low":
                hits = ((0, 4, 0),)
            elif bass == "sub":
                hits = ((0, 1.75, 0), (2, 1.5, 0), (3.5, 0.5, 7)) if level == "high" else ((0, 2, 0), (2, 2, 0))
            elif bass == "pulse":
                hits = tuple((k * 0.5, 0.42, 0) for k in range(8))
            elif bass == "offbeat":
                hits = tuple((k + 0.5, 0.4, 0) for k in range(4))
            else:  # root5
                hits = ((0, 1.8, 0), (2, 1.8, 7))
            kind = {"drone": "drone", "root5": "pluckbass"}.get(bass, "sub")
            bass_gain = {"low": 0.45, "mid": 0.8, "high": 0.95}[level]   # intros breathe, choruses hit
            for at, length, iv5 in hits:
                mix.add("bass", bs + at * beat, note(kind, low_root + iv5, int(length * beat * SR)), bass_gain)
            # drums (none in calm sections except a little time-keeping)
            pattern = DRUMS[style["drums"]]
            if level != "low" or style["drums"] in ("boombap", "soft"):
                for kind, steps in pattern.items():
                    if level == "low" and kind not in ("hat", "shaker", "rim"):
                        continue
                    if level == "mid" and style["drums"] == "epic" and kind == "timpani":
                        steps = (0, 8)
                    if level == "mid" and style["drums"] == "ballad" and kind == "snare":
                        steps = (12,)
                    for st in steps:
                        vel = rng.uniform(0.82, 1.0) * (0.6 if level == "low" else 1.0)
                        if kind in ("hat", "shaker"):          # a groove leans on the beat, offbeats lighter
                            vel *= 1.0 if st % 4 == 0 else 0.72 if st % 2 == 0 else 0.55
                        mix.add("kick" if kind == "kick" else "drums", step_time(bs, st), drum(kind, st // 2), vel)
                    if kind == "snare" and level != "low" and style["drums"] in ("pop", "boombap", "ballad"):
                        for st in (7, 15) if b % 2 else (15,):   # ghost notes: the snare breathes between hits
                            mix.add("drums", step_time(bs, st), drum("snare", 1), 0.16)
                fill_bar = b % 4 == 3 and not (rising and b == sec["bars"] - 1)
                if fill_bar and level != "low" and style["drums"] in ("pop", "boombap", "ballad", "epic", "soft"):
                    kind = "tom" if style["drums"] in ("ballad", "epic") else "snare"
                    for k, st in enumerate((12, 13, 14, 15) if style["drums"] != "soft" else (14, 15)):
                        mix.add("drums", step_time(bs, st), drum(kind, k), 0.3 + 0.12 * k)
                if level == "high" and style["drums"] in ("four", "pop"):
                    for st in range(1, 16, 2):
                        mix.add("drums", step_time(bs, st), drum("hat"), 0.35)
            # fill / riser into a big section
            if rising and b == sec["bars"] - 1:
                if style["drums"] in ("four", "pop", "boombap"):
                    for k in range(8, 16):
                        mix.add("drums", bs + (8 + (k - 8)) * beat / 4, drum("snare"), 0.25 + 0.06 * (k - 8))
                if style["drums"] != "none":
                    mix.add("drums", bs + bar - 1.8, drum("riser"), 0.8)
            # the melody: chorus line in the big sections, a softer verse line; a singer owns the tune
            for at, length, m in ([] if score.get("vocal") else line):
                if int(at // 4) == b:
                    mix.add("lead", bs + (at % 4) * beat + rng.uniform(0, 0.01),
                            note(style["lead"], m, int(length * beat * SR)),
                            (0.8 if level == "high" else 0.5) * rng.uniform(0.9, 1.0))
            # horns: long chord tones under the big sections (film scores)
            if style.get("horns") and level == "high":
                for m in voicing(root, iv, 48, 62)[:2] + [48 + root % 12]:
                    mix.add("brass", bs, note("horn", m, n_bar + int(0.2 * SR)), 0.6)
        t0 += sec["bars"] * bar
        prev_level = level
    # final chord rings out
    root, iv = parse_chord(score["sections"][-1]["chords"][0] if score["sections"][-1]["chords"] else "I", key, minor)
    for m in voicing(root, iv):
        mix.add("pad", t0, note(style["pad"], m, int(TAIL * SR)), 0.6)

    folder.mkdir(parents=True, exist_ok=True)
    return {name: _write_stem(buf, folder / f"{name}.wav") for name, buf in mix.stems.items()}, seconds


def _write_stem(buf: list[float], path: Path) -> Path:
    peak = max(1e-6, max(abs(x) for x in buf))
    scale_to = 0.89 / peak * 32767
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes(struct.pack(f"<{len(buf)}h", *(int(x * scale_to) for x in buf)))
    return path


def melody_stem(lines: list[dict], seconds: float, folder: Path) -> Path:
    """The sung melody played on a soft lead (the guide the singer follows in the booth)."""
    mix = Mix(seconds)
    for line in lines:
        for n in line.get("notes") or []:
            mix.add("melody", n["t"], note("whistle", n["midi"], int(max(0.12, n["d"]) * SR)), 0.9)
    folder.mkdir(parents=True, exist_ok=True)
    buf = mix.stems.get("melody") or [0.0] * mix.n
    return _write_stem(buf, folder / "melody.wav")


STEM_MIX = {   # gain, left, right, reverb send, high-pass Hz (keeps the low end for kick and bass)
    "kick": (0.95, 1.0, 1.0, 0.0, 0), "drums": (0.6, 0.85, 1.0, 0.12, 0), "bass": (0.8, 1.0, 1.0, 0.0, 0),
    "pad": (0.42, 1.0, 1.0, 0.5, 150), "keys": (0.62, 1.0, 0.8, 0.32, 110), "lead": (0.5, 0.9, 1.0, 0.4, 180),
    "brass": (0.5, 1.0, 0.85, 0.5, 90),
    "melody": (0.85, 1.0, 1.0, 0.4, 180),
}
REVERB_WET = 0.25   # shared hall level: a 1.9 s tail sums ~5 dB over its input, so pad (send 0.5) sits ~13 dB under


def master(stems: dict[str, Path], dest: Path, seconds: float, style: str) -> Path:
    """Mix the stems into a finished stereo M4A: pan, reverb, sidechain pump, glue, -14 LUFS."""
    names = [n for n in STEM_MIX if n in stems]
    pump = STYLES[style].get("pump") and "kick" in stems
    graph, outs, sends = [], [], []
    if pump:
        graph.append(f"[{names.index('kick')}:a]asplit=2[kick_main][kick_sc0];[kick_sc0]pan=stereo|c0=c0|c1=c0[kick_sc]")
    for i, name in enumerate(names):
        gain, left, right, send, cut = STEM_MIX[name]
        src = "[kick_main]" if pump and name == "kick" else f"[{i}:a]"
        chain = f"{src}volume={gain}" + (f",highpass=f={cut}" if cut else "") + f",pan=stereo|c0={left}*c0|c1={right}*c0"
        if name == "pad":
            chain += ",adelay=delays=0|13"          # Haas widening
        if send:   # dry on, a copy into the shared hall
            graph.append(f"{chain},asplit=2[dry{i}][snd{i}0]")
            graph.append(f"[snd{i}0]volume={send}[snd{i}]")
            sends.append(f"[snd{i}]")
            chain = f"[dry{i}]anull"
        if pump and name == "pad":
            graph.append(f"{chain}[pre_{name}]")
            graph.append(f"[pre_{name}][kick_sc]sidechaincompress=threshold=0.04:ratio=7:attack=4:release=170[s{i}]")
        else:
            graph.append(f"{chain}[s{i}]")
        outs.append(f"[s{i}]")
    if sends:   # one hall for everything: the instruments sound like they share a room
        graph.append(f"{''.join(sends)}amix=inputs={len(sends)}:duration=longest:normalize=0[sendmix]")
        graph.append(f"[sendmix][{len(names)}:a]afir=irnorm=-1,volume={REVERB_WET}[hall]")
        outs.append("[hall]")
    warm = ",lowpass=f=8800" if STYLES[style].get("warm") else ""
    end = max(0.0, seconds - 2.2)
    graph.append(f"{''.join(outs)}amix=inputs={len(outs)}:duration=longest:normalize=0,"
                 f"acompressor=threshold=-16dB:ratio=2.5:attack=12:release=220:makeup=1.5{warm},"
                 f"alimiter=limit=0.93,afade=t=in:d=0.03,afade=t=out:st={end:.3f}:d=2.2[out]")
    args: list[str] = []
    for name in names:
        args += ["-i", str(stems[name])]
    dest.parent.mkdir(parents=True, exist_ok=True)
    mixed = dest.with_name(dest.stem + ".mix.wav")
    tmp = dest.with_name(dest.stem + ".tmp" + dest.suffix)
    ir = dest.with_name(dest.stem + ".hall.wav")
    if sends:
        args += ["-i", str(reverb_ir(ir))]
    try:
        _ffmpeg([*args, "-filter_complex", ";".join(graph), "-map", "[out]", "-c:a", "pcm_s16le",
                 "-t", f"{seconds:.3f}", str(mixed)], 600, "trộn nhạc")
        # after the loudness move a true-peak-safe limiter: sharp plucks (đàn tranh) overshot 0 dBTP in AAC
        _ffmpeg(["-i", str(mixed), "-af", loudness_filter(mixed) + ",alimiter=limit=0.7:attack=2:release=60:level=false",
                 "-ar", "44100", "-c:a", "aac", "-b:a", "192k", str(tmp)], 600, "chuẩn âm lượng nhạc")
    finally:
        mixed.unlink(missing_ok=True)
        ir.unlink(missing_ok=True)
    tmp.replace(dest)
    return dest


def loudness_filter(path: Path, target: float = -14.0) -> str:
    """Two-pass loudnorm in linear mode: the whole song moves to -14 LUFS by one gain, so a
    quiet verse stays quieter than the chorus (one-pass loudnorm flattens the build)."""
    proc = subprocess.run([require("ffmpeg"), "-hide_banner", "-i", str(path), "-af",
                           f"loudnorm=I={target}:TP=-1.5:LRA=20:print_format=json", "-f", "null", "-"],
                          capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=600)
    try:
        stats = json.loads(proc.stderr[proc.stderr.rindex("{"):proc.stderr.rindex("}") + 1])
        return (f"loudnorm=I={target}:TP=-1.5:LRA=20:linear=true:measured_I={stats['input_i']}:"
                f"measured_TP={stats['input_tp']}:measured_LRA={stats['input_lra']}:"
                f"measured_thresh={stats['input_thresh']}:offset={stats['target_offset']}")
    except (ValueError, KeyError):
        return f"loudnorm=I={target}:TP=-1.5:LRA=20"
