"""Automatic quality control for clips Muse renders.

`check` is a drop-in `verify` hook for the runner: it returns the clip's VideoInfo when the
clip is usable and raises ValueError (short Vietnamese reason) when it is not, so the runner
treats it like a broken download and renders the scene again.

Rejected: no picture, too short, almost all black, almost no motion, heavy noise/glitches,
strobing brightness, or the picture jumping to another shot more than once (a Muse clip is one
continuous take; a jump inside it is a morph, the usual moment a face gets swapped). Silence is
only reported (scenes without dialogue are legitimately quiet). Metrics whose ffmpeg filter is
missing come back as None and never reject.
"""

from __future__ import annotations

import json
import re
import statistics
import subprocess
from functools import lru_cache
from pathlib import Path

from .media import VideoInfo, probe, require

BLACK_LIMIT = 0.7     # share of the clip that is black
FROZEN_LIMIT = 0.85   # share of the clip without motion
# Calibrated 2026-12-01 on ffmpeg test clips (testsrc2/mandelbrot), median signalstats TOUT:
# clean 0.0001-0.0004, light grain (noise=20) 0.0017, noise=30 0.0034, noise=40 0.0047, noise=60 0.0062.
NOISE_LIMIT = 0.005   # median share of temporal-outlier pixels: only egregious noise/glitch rejects
FLICKER_STEP = 8.0    # luma jump (0-255) between frames that counts as a flash; slow light changes stay < 5
FLICKER_LIMIT = 0.15  # share of frame steps that bounce (up then down) -> strobing picture
CUT_LIMIT = 1         # hard cuts tolerated inside one clip (quota is precious); two or more reject
CUT_SCORE = 10.0      # scdet threshold (0-100); ffmpeg's default
EDGE_SECONDS = 0.3    # cuts this close to the start/end are encoder hiccups, not jumps
DARK_LUMA = 20.0      # frames darker than this are fades/black, not flicker
MAX_SOFT_REJECTS = 1  # noise/flicker/cut re-renders per job (<job>.qc.json); then keep it, flagged
# A prompt asking for several shots (podcast + B-roll, montage) wants inner cuts: they are the brief.
MONTAGE_RE = re.compile(r"(?<!\w)(?:b[- ]?roll|montage|multi[- ]?shot|cắt xen|cut ?to)(?!\w)", re.IGNORECASE)
NEGATION_RE = re.compile(r"(?:không|no|without)\W+(?:\w+\W+)?$", re.IGNORECASE)


def _intervals(starts: list[float], ends: list[float], total: float) -> float:
    """Sum the covered time; a start with no matching end runs to the end of the clip."""
    covered = 0.0
    for i, start in enumerate(starts):
        end = ends[i] if i < len(ends) else total
        covered += max(0.0, min(end, total) - max(0.0, start))
    return covered


@lru_cache(maxsize=None)
def _filters(ffmpeg: str) -> frozenset[str]:
    """Names of the video filters this ffmpeg build has (empty when it cannot list them)."""
    try:
        out = subprocess.run([ffmpeg, "-hide_banner", "-filters"], capture_output=True, text=True,
                             encoding="utf-8", errors="replace", timeout=30).stdout
    except (OSError, subprocess.TimeoutExpired):
        return frozenset()
    return frozenset(m.group(1) for m in re.finditer(r"^\s*\S+\s+(\w+)\s+\S+->\S+", out, re.M))


def _bounces(luma: list[float]) -> set[int]:
    """Indexes of frame steps that are part of a flash: a big jump followed (within two steps)
    by a big jump the other way. A cut is a single jump and does not bounce."""
    steps = [b - a for a, b in zip(luma, luma[1:])]
    out: set[int] = set()
    for i, step in enumerate(steps):
        if abs(step) <= FLICKER_STEP or min(luma[i], luma[i + 1]) < DARK_LUMA:
            continue
        for j in range(i + 1, min(i + 3, len(steps))):
            if abs(steps[j]) > FLICKER_STEP and (steps[j] > 0) != (step > 0):
                out.update((i, j))
                break
    return out


def analyse(path: Path) -> dict:
    """One ffmpeg pass: black frames, frozen picture, noise, flicker, inner cuts and loudness."""
    info = probe(path)  # raises ValueError for files without a picture
    ffmpeg = require("ffmpeg")
    have = _filters(ffmpeg)
    chain = ["blackdetect=d=0.3:pix_th=0.10", "freezedetect=n=0.003:d=0.5"]
    stats = {"signalstats", "metadata"} <= have
    cuts_on = {"scdet", "metadata"} <= have
    if stats:
        chain += ["signalstats=stat=tout", "metadata=print:key=lavfi.signalstats.YAVG",
                  "metadata=print:key=lavfi.signalstats.TOUT"]
    if cuts_on:
        chain += [f"scdet=threshold={CUT_SCORE:g}", "metadata=print:key=lavfi.scd.time"]
    args = [ffmpeg, "-hide_banner", "-nostats", "-i", str(path), "-vf", ",".join(chain)]
    if info.has_audio:
        args += ["-af", "volumedetect"]
    args += ["-f", "null", "-"]
    try:
        proc = subprocess.run(args, capture_output=True, text=True, encoding="utf-8", errors="replace",
                              timeout=max(120.0, info.seconds * 6))
    except subprocess.TimeoutExpired:
        raise ValueError("kiểm tra video quá lâu") from None
    if proc.returncode != 0:
        raise ValueError(f"ffmpeg không đọc được video: {proc.stderr.strip()[-300:]}")
    err = proc.stderr
    total = info.seconds or 0.0

    black_starts = [float(x) for x in re.findall(r"black_start:\s*([0-9.]+)", err)]
    black_ends = [float(x) for x in re.findall(r"black_end:\s*([0-9.]+)", err)]
    freeze_starts = [float(x) for x in re.findall(r"freeze_start:\s*([0-9.]+)", err)]
    freeze_ends = [float(x) for x in re.findall(r"freeze_end:\s*([0-9.]+)", err)]
    mean = re.search(r"mean_volume:\s*(-?[0-9.]+|-inf)\s*dB", err)

    def ratio(covered: float) -> float:
        return round(min(1.0, covered / total), 3) if total > 0 else 0.0

    luma = [float(x) for x in re.findall(r"signalstats\.YAVG=([0-9.]+)", err)]
    tout = [float(x) for x in re.findall(r"signalstats\.TOUT=([0-9.eE+-]+)", err)]
    fps = info.fps or 24.0
    bounce = _bounces(luma) if stats and len(luma) > 2 else set()
    flash_times = {round((i + 1) / fps, 2) for i in bounce}
    cut_times = [float(x) for x in re.findall(r"lavfi\.scd\.time=([0-9.]+)", err)]
    cuts = None
    if cuts_on:
        cuts = sum(1 for t in cut_times
                   if EDGE_SECONDS <= t <= total - EDGE_SECONDS
                   and not any(abs(t - f) < 1.5 / fps for f in flash_times))

    mean_db = None
    if mean:
        mean_db = float("-inf") if mean.group(1) == "-inf" else float(mean.group(1))
    return {
        "seconds": round(total, 3), "width": info.width, "height": info.height, "fps": info.fps,
        "has_audio": info.has_audio,
        "black_ratio": ratio(_intervals(black_starts, black_ends, total)),
        "frozen_ratio": ratio(_intervals(freeze_starts, freeze_ends, total)),
        "noise": round(statistics.median(tout), 5) if tout else None,
        "flicker": round(len(bounce) / (len(luma) - 1), 3) if stats and len(luma) > 2 else None,
        "cuts": cuts,
        "mean_db": mean_db,
    }


def wants_cuts(prompt: str) -> bool:
    """True when the prompt itself asks for B-roll / montage / several shots ("không B-roll" does not)."""
    return any(not NEGATION_RE.search(prompt[max(0, m.start() - 20):m.start()])
               for m in MONTAGE_RE.finditer(prompt or ""))


def check(path: Path, min_seconds: float = 2.0, cuts_ok: bool = False) -> VideoInfo:
    """Runner verify hook: VideoInfo if the clip is usable, else ValueError with the reason.
    `cuts_ok` (the prompt wants several shots, see wants_cuts) lets inner cuts through."""
    report = analyse(path)
    if report["seconds"] < min_seconds:
        raise ValueError(f"video chỉ dài {report['seconds']:.1f} giây")
    if report["black_ratio"] > BLACK_LIMIT:
        raise ValueError("gần như toàn màn hình đen")
    if report["frozen_ratio"] > FROZEN_LIMIT:
        raise ValueError("gần như đứng hình, không chuyển động")
    flaw = soft_flaw({**report, "cuts": None} if cuts_ok else report)
    sidecar = path.with_suffix(".qc.json")
    rejected = _rejected(sidecar)
    reject = flaw is not None and rejected < MAX_SOFT_REJECTS
    try:
        sidecar.write_text(json.dumps({"rejected": rejected + (1 if reject else 0), "flaw": flaw,
                                       "noise": report["noise"], "flicker": report["flicker"],
                                       "cuts": report["cuts"]}, ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass
    if reject:
        raise ValueError(flaw)
    return VideoInfo(seconds=report["seconds"], width=report["width"], height=report["height"],
                     has_audio=report["has_audio"], fps=report["fps"])


def soft_flaw(report: dict) -> str | None:
    """Vietnamese reason for noise / flicker / inner cuts, or None. These limits come from
    synthetic clips, so they re-render a job at most MAX_SOFT_REJECTS times (quota)."""
    if report.get("noise") is not None and report["noise"] > NOISE_LIMIT:
        return "hình bị nhiễu/rè"
    if report.get("flicker") is not None and report["flicker"] > FLICKER_LIMIT:
        return "hình nhấp nháy"
    if report.get("cuts") is not None and report["cuts"] > CUT_LIMIT:
        return "cảnh bị cắt/nhảy hình giữa chừng"
    return None


def _rejected(sidecar: Path) -> int:
    try:
        return int(json.loads(sidecar.read_text(encoding="utf-8")).get("rejected") or 0)
    except (OSError, ValueError, AttributeError, TypeError):
        return 0


def flawed_clip(clip: Path) -> bool:
    """True when a kept clip still has a noise/flicker/cut flaw (its sidecar is current)."""
    sidecar = Path(clip).with_suffix(".qc.json")
    try:
        if sidecar.stat().st_mtime < Path(clip).stat().st_mtime:
            return False   # written for an earlier render of this job
        return bool(json.loads(sidecar.read_text(encoding="utf-8")).get("flaw"))
    except (OSError, ValueError, AttributeError):
        return False
