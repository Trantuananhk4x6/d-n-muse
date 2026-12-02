"""Real instruments for the music engine: a small curated set of CC0 recordings (Versilian
Studios' VCSL and VSCO 2 Community Edition: upright piano, string sections, pizzicato, harp, flute, horn,
glockenspiel, đàn tranh, snare, hi-hat, claps, shaker, toms, cymbals, timpani).

`install` downloads it once (~160 MB from GitHub, kept as ~30 MB of mono 24 kHz WAV under
output/nhac-cu/); after that synth.note / synth.drum play these instead of the synthesised
voices. A pitched note is the nearest recorded note, resampled. Without the set (offline, not
installed yet) the synthesised instruments are used, so a song always renders.
"""

from __future__ import annotations

import array
import json
import re
import urllib.parse
import urllib.request
import wave
from functools import lru_cache
from pathlib import Path
from typing import Callable

from .media import _ffmpeg

SR = 24000            # the music engine's sample rate
FOLDER_NAME = "nhac-cu"
LICENSE = "CC0 1.0 — Versilian Studios VCSL và VSCO 2 Community Edition"
REPOS = {"vcsl": "https://raw.githubusercontent.com/sgossner/VCSL/master/",
         "vsco": "https://raw.githubusercontent.com/sgossner/VSCO-2-CE/master/"}
MAX_SECONDS = {"violins": 8.0, "cellos": 8.0, "flute": 6.0, "horn": 6.0, "piano": 6.0, "tranh": 5.0, "harp": 5.0, "crash": 4.0,
               "swell": 3.0, "timpani": 4.0, "bassdrum": 3.0}
DEFAULT_SECONDS = 3.0
# VSCO strings, woodwinds, horn, the đàn tranh and the glockenspiel name their notes an octave below the pitch they
# sound (measured with an FFT pitch check of every converted sample: +12.0 semitones median)
OCTAVE_FIX = {"violins": 12, "cellos": 12, "pizz": 12, "tranh": 12, "glock": 12, "flute": 12, "horn": 12}
SIZE_MB = 160
# how long each one-shot rings in a song: the recordings carry long room tails (a closed hi-hat
# of 1.5 s), which smear into a wash once several hits overlap
HIT_SECONDS = {"hat": 0.16, "openhat": 0.55, "shaker": 0.22, "rim": 0.22, "snare": 0.5, "clap": 0.42,
               "tom": 0.9, "crash": 3.2, "swell": 2.2, "bassdrum": 1.6, "timpani": 2.6}

# kind -> (repo, folder, files); the note is read from each file name
PITCHED = {
    "piano": ("vsco", "Keys/Upright Nr1", (
        "UR1_C2_mf_RR1.wav", "UR1_C3_mf_RR1.wav", "UR1_C4_mf_RR1.wav", "UR1_C5_mf_RR1.wav", "UR1_C6_mf_RR1.wav",
        "UR1_C7_mf_RR1.wav", "UR1_G1_mf_RR1.wav", "UR1_G2_mf_RR1.wav", "UR1_G3_mf_RR1.wav", "UR1_G4_mf_RR1.wav",
        "UR1_G5_mf_RR1.wav", "UR1_G6_mf_RR1.wav", "UR1_G7_mf_RR1.wav",
    )),
    "violins": ("vsco", "Strings/Violin Section/susVib", (
        "VlnEns_susVib_A2_v1.wav", "VlnEns_susVib_A3_v1.wav", "VlnEns_susVib_B2_v1.wav", "VlnEns_susVib_B4_v1.wav",
        "VlnEns_susVib_C4_v1.wav", "VlnEns_susVib_D3_v1.wav", "VlnEns_susVib_D5_v1.wav", "VlnEns_susVib_E4_v1.wav",
        "VlnEns_susVib_F#3_v1.wav", "VlnEns_susVib_G2_v1.wav", "VlnEns_susVib_G4_v1.wav",
    )),
    "cellos": ("vsco", "Strings/Cello Section/susvib", (
        "susvib_A2_v1_1.wav", "susvib_B1_v1_1.wav", "susvib_B3_v1_1.wav", "susvib_C1_v1_1.wav",
        "susvib_C3_v1_1.wav", "susvib_D2_v1_1.wav", "susvib_D4_v1_1.wav", "susvib_E1_v1_1.wav",
        "susvib_E3_v1_1.wav", "susvib_F2_v1_1.wav", "susvib_F4_v1_1.wav", "susvib_G1_v1_1.wav",
        "susvib_G3_v1_1.wav",
    )),
    "pizz": ("vsco", "Strings/Violin Section/Pizz", (
        "VlnEns_Pizz_A2_v2_rr1.wav", "VlnEns_Pizz_A3_v2_rr1.wav", "VlnEns_Pizz_B2_v2_rr1.wav",
        "VlnEns_Pizz_B4_v2_rr1.wav", "VlnEns_Pizz_C4_v2_rr1.wav", "VlnEns_Pizz_D3_v2_rr1.wav",
        "VlnEns_Pizz_D5_v2_rr1.wav", "VlnEns_Pizz_E4_v2_rr1.wav", "VlnEns_Pizz_F#3_v2_rr1.wav",
        "VlnEns_Pizz_G2_v2_rr1.wav", "VlnEns_Pizz_G4_v2_rr1.wav",
    )),
    "harp": ("vsco", "Strings/Harp", (
        "KSHarp_A2_mf.wav", "KSHarp_A4_mf.wav", "KSHarp_A6_mf.wav", "KSHarp_B1_mf.wav", "KSHarp_B3_mf.wav",
        "KSHarp_B5_mf.wav", "KSHarp_B6_mf.wav", "KSHarp_C3_mf.wav", "KSHarp_C5_mf.wav", "KSHarp_D2_mf.wav",
        "KSHarp_D4_mf.wav", "KSHarp_D6_mf.wav", "KSHarp_D7_f.wav", "KSHarp_E1_f.wav", "KSHarp_E3_mf.wav",
        "KSHarp_E5_mf.wav", "KSHarp_F2_mf.wav", "KSHarp_F4_mf.wav", "KSHarp_F6_mf.wav", "KSHarp_F7_f.wav",
        "KSHarp_G1_mp.wav", "KSHarp_G3_mf.wav", "KSHarp_G5_mf.wav",
    )),
    "flute": ("vsco", "Woodwinds/Flute/susvib", (
        "LDFlute_susvib_A3_v1_1.wav", "LDFlute_susvib_A4_v1_1.wav", "LDFlute_susvib_A5_v1_1.wav",
        "LDFlute_susvib_C4_v1_1.wav", "LDFlute_susvib_C5_v1_1.wav", "LDFlute_susvib_C6_v1_1.wav",
        "LDFlute_susvib_E4_v1_1.wav", "LDFlute_susvib_E5_v1_1.wav",
    )),
    "horn": ("vsco", "Brass/F Horn/sus", (
        "MOHorn_sus_A#1_v2_1.wav", "MOHorn_sus_A2_v2_1.wav", "MOHorn_sus_C1_v2_1.wav", "MOHorn_sus_C3_v2_1.wav",
        "MOHorn_sus_D#1_v2_1.wav", "MOHorn_sus_D2_v2_1.wav", "MOHorn_sus_F2_v2_1.wav", "MOHorn_sus_G1_v2_1.wav",
    )),
    "glock": ("vsco", "Percussion/Glock", (
        "glock_medium_C5.wav", "glock_medium_C6.wav", "glock_medium_C7.wav", "glock_medium_G4.wav",
        "glock_medium_G5.wav", "glock_medium_G6.wav",
    )),
    "tranh": ("vcsl", "Chordophones/Zithers/Dan Tranh/Normal", (
        "B1_mf_1.wav", "B3_mf_1.wav", "B4_mf_1.wav", "C#2_mf_1.wav", "C#3_mf_1.wav", "C#4_mf_1.wav",
        "D#2_mf_1.wav", "D#3_mf_1.wav", "D#4_mf_1.wav", "F#2_mf_1.wav", "F#3_mf_1.wav", "F#4_mf_1.wav",
        "G#2_mf_1.wav", "G#3_mf_1.wav", "G#4_mf_1.wav", "b2_mf_1.wav",
    )),
}

HITS = {
    "snare": ("vcsl", "Membranophones/Struck Membranophones/Snare Drum, Modern 1", (
        "Snare2_HitSN_v6_rr1_Mid.wav", "Snare2_HitSN_v6_rr2_Mid.wav",
    )),
    "rim": ("vcsl", "Membranophones/Struck Membranophones/Snare Drum, Modern 1", (
        "Snare2_stick_v1_rr1_Mid.wav",
    )),
    "hat": ("vcsl", "Idiophones/Struck Idiophones/Hi-Hat Cymbal", (
        "HiHat_HitC_v3_rr1_Mid.wav", "HiHat_HitC_v3_rr2_Mid.wav",
    )),
    "openhat": ("vcsl", "Idiophones/Struck Idiophones/Hi-Hat Cymbal", (
        "HiHat_HitO_rr1_Mid.wav",
    )),
    "clap": ("vcsl", "Idiophones/Struck Idiophones/Claps", (
        "Clap_rr1.wav", "Clap_rr2.wav",
    )),
    "shaker": ("vcsl", "Idiophones/Struck Idiophones/Shaker, Small", (
        "Mid_ShakerDouble_Down_rr1.wav", "Mid_ShakerDouble_Up_rr1.wav",
    )),
    "tom": ("vcsl", "Membranophones/Struck Membranophones/Tom 1/Mallet", (
        "TomH_HitM_v3_rr1_Mid.wav",
    )),
    "crash": ("vcsl", "Idiophones/Struck Idiophones/Suspended Cymbal 1", (
        "susCymb1_hit_f1.wav",
    )),
    "swell": ("vcsl", "Idiophones/Struck Idiophones/Suspended Cymbal 1", (
        "susCymb1_cresc_2s.wav",
    )),
    "bassdrum": ("vcsl", "Membranophones/Struck Membranophones/Bass Drum 1", (
        "BDrumNew_hit_v5_rr1_Sum.wav",
    )),
    "timpani": ("vcsl", "Membranophones/Struck Membranophones/Timpani 1/Hit", (
        "Timpani3_Hit_v4_rr1_Sum.wav",
    )),
}


_NOTE = re.compile(r"(?<![A-Za-z])([A-Ga-g])(#|b)?(\d)(?=[_.])")
_PC = {"c": 0, "d": 2, "e": 4, "f": 5, "g": 7, "a": 9, "b": 11}
_folder: Path | None = None


def note_midi(filename: str) -> int:
    """MIDI number of the note written in a sample's file name (C4 = 60)."""
    m = _NOTE.search(filename)
    if not m:
        raise ValueError(filename)
    pc = _PC[m.group(1).lower()] + {"#": 1, "b": -1}.get(m.group(2) or "", 0)
    return 12 * (int(m.group(3)) + 1) + pc


def setup(folder: Path | None) -> None:
    """Where the converted set lives (Studio: output/nhac-cu)."""
    global _folder
    _folder = folder
    _manifest.cache_clear()
    _samples.cache_clear()


@lru_cache(maxsize=1)
def _manifest() -> dict:
    if _folder is None:
        return {}
    try:
        return json.loads((_folder / "manifest.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def ready() -> bool:
    return bool(_manifest().get("complete"))


def missing() -> list[str]:
    """Instruments added to the set after it was downloaded (fetched by installing again)."""
    data = _manifest()
    have = set(data.get("pitched") or {}) | set(data.get("hits") or {})
    return [k for k in (*PITCHED, *HITS) if k not in have] if data.get("complete") else []


def status() -> dict:
    data = _manifest()
    return {"ready": bool(data.get("complete")), "instruments": sorted(data.get("pitched") or {}),
            "hits": sorted(data.get("hits") or {}), "missing": missing(), "license": LICENSE, "size_mb": SIZE_MB}


def _jobs() -> list[tuple[str, str, str, str]]:
    jobs = [(kind, "pitched", repo, f"{base}/{name}") for kind, (repo, base, names) in PITCHED.items()
            for name in names]
    return jobs + [(kind, "hits", repo, f"{base}/{name}") for kind, (repo, base, names) in HITS.items()
                   for name in names]


def install(dest: Path, progress: Callable[[int, int], object] = lambda done, total: None,
            fetch: Callable[[str, Path], object] | None = None) -> dict:
    """Download + convert the set into dest. Resumable: files already converted are kept."""
    jobs = _jobs()
    dest.mkdir(parents=True, exist_ok=True)
    raw_dir = dest / "_tai"
    raw_dir.mkdir(exist_ok=True)
    fetch = fetch or _download
    out: dict = {"pitched": {}, "hits": {}, "license": LICENSE}
    for i, (kind, group, repo, path) in enumerate(jobs):
        name = path.rsplit("/", 1)[1]
        target = dest / kind / (re.sub(r"[^0-9A-Za-z#._-]", "_", name).rsplit(".", 1)[0] + ".wav")
        if not target.is_file():
            raw = raw_dir / f"{kind}-{i}{Path(name).suffix}"
            fetch(REPOS[repo] + urllib.parse.quote(path), raw)
            target.parent.mkdir(exist_ok=True)
            seconds = MAX_SECONDS.get(kind, DEFAULT_SECONDS)
            part = target.with_name(target.stem + ".part.wav")
            _ffmpeg(["-i", str(raw), "-af", "silenceremove=start_periods=1:start_threshold=-48dB,"
                     f"afade=t=out:st={seconds - 0.25:.2f}:d=0.25", "-t", f"{seconds:.2f}", "-ac", "1",
                     "-ar", str(SR), "-c:a", "pcm_s16le", str(part)], 120, "chuyển mẫu nhạc cụ")
            part.replace(target)
            raw.unlink(missing_ok=True)
        entry = target.relative_to(dest).as_posix()
        if group == "pitched":
            out["pitched"].setdefault(kind, []).append([note_midi(name) + OCTAVE_FIX.get(kind, 0), entry])
        else:
            out["hits"].setdefault(kind, []).append(entry)
        progress(i + 1, len(jobs))
    out["complete"] = True
    tmp = dest / "manifest.tmp"
    tmp.write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
    tmp.replace(dest / "manifest.json")
    try:
        raw_dir.rmdir()
    except OSError:
        pass
    if _folder is not None and dest.resolve() == _folder.resolve():
        setup(dest)
    return out


def _download(url: str, dest: Path) -> None:
    req = urllib.request.Request(url, headers={"User-Agent": "muse-factory"})
    tmp = dest.with_name(dest.name + ".part")
    with urllib.request.urlopen(req, timeout=120) as resp, open(tmp, "wb") as f:
        while chunk := resp.read(1 << 16):
            f.write(chunk)
    tmp.replace(dest)


@lru_cache(maxsize=256)
def _samples(rel: str) -> tuple[array.array, float]:
    """A converted sample as 16-bit ints plus the factor that brings its peak to 0.9."""
    assert _folder is not None
    with wave.open(str(_folder / rel), "rb") as w:
        data = array.array("h", w.readframes(w.getnframes()))
    peak = max(1, max(data, default=1), -min(data, default=-1))
    return data, 0.9 / peak


def has(kind: str) -> bool:
    data = _manifest()
    return bool(data.get("complete")) and (kind in (data.get("pitched") or {}) or kind in (data.get("hits") or {}))


def pitched(kind: str, midi: int, n: int) -> tuple[float, ...] | None:
    """Note `midi` of an instrument, `n` samples long (the nearest recording, resampled), with
    a short release so a cut note does not click. None when the instrument is not installed."""
    rows = (_manifest().get("pitched") or {}).get(kind) if ready() else None
    if not rows:
        return None
    base, rel = min(rows, key=lambda r: (abs(r[0] - midi), r[0] < midi))
    data, gain = _samples(rel)
    ratio = 2 ** ((midi - base) / 12)
    last = len(data) - 1
    if ratio == 1.0:
        out = [x * gain for x in data[:n]]
    else:
        out = []
        for i in range(n):
            pos = i * ratio
            j = int(pos)
            if j >= last:
                break
            a = data[j]
            out.append((a + (data[j + 1] - a) * (pos - j)) * gain)
    out += [0.0] * (n - len(out))
    fade = min(n, int(0.06 * SR))
    for k in range(fade):
        out[n - fade + k] *= 1 - k / fade
    return tuple(out)


def hit(kind: str, variant: int = 0) -> tuple[float, ...] | None:
    """A one-shot percussion sound (variant picks a round-robin take)."""
    rows = (_manifest().get("hits") or {}).get(kind) if ready() else None
    if not rows:
        return None
    data, gain = _samples(rows[variant % len(rows)])
    n = min(len(data), int(HIT_SECONDS.get(kind, 1.0) * SR))
    tail = max(1, int(n * 0.35))           # natural decay into silence over the last third
    return tuple(x * gain * (1.0 if i < n - tail else (n - i) / tail) for i, x in enumerate(data[:n]))
