"""Automatic quality control for clips Muse renders.

`check` is a drop-in `verify` hook for the runner: it returns the clip's VideoInfo when the
clip is usable and raises ValueError (short Vietnamese reason) when it is not, so the runner
treats it like a broken download and renders the scene again.

Rejected: no picture, too short, almost all black, almost no motion. Silence is only reported
(scenes without dialogue are legitimately quiet).
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

from .media import VideoInfo, probe, require

BLACK_LIMIT = 0.7     # share of the clip that is black
FROZEN_LIMIT = 0.85   # share of the clip without motion


def _intervals(starts: list[float], ends: list[float], total: float) -> float:
    """Sum the covered time; a start with no matching end runs to the end of the clip."""
    covered = 0.0
    for i, start in enumerate(starts):
        end = ends[i] if i < len(ends) else total
        covered += max(0.0, min(end, total) - max(0.0, start))
    return covered


def analyse(path: Path) -> dict:
    """One ffmpeg pass: black frames, frozen picture and loudness, as ratios of the clip."""
    info = probe(path)  # raises ValueError for files without a picture
    args = [require("ffmpeg"), "-hide_banner", "-nostats", "-i", str(path),
            "-vf", "blackdetect=d=0.3:pix_th=0.10,freezedetect=n=0.003:d=0.5"]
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

    mean_db = None
    if mean:
        mean_db = float("-inf") if mean.group(1) == "-inf" else float(mean.group(1))
    return {
        "seconds": round(total, 3), "width": info.width, "height": info.height, "fps": info.fps,
        "has_audio": info.has_audio,
        "black_ratio": ratio(_intervals(black_starts, black_ends, total)),
        "frozen_ratio": ratio(_intervals(freeze_starts, freeze_ends, total)),
        "mean_db": mean_db,
    }


def check(path: Path, min_seconds: float = 2.0) -> VideoInfo:
    """Runner verify hook: VideoInfo if the clip is usable, else ValueError with the reason."""
    report = analyse(path)
    if report["seconds"] < min_seconds:
        raise ValueError(f"video chỉ dài {report['seconds']:.1f} giây")
    if report["black_ratio"] > BLACK_LIMIT:
        raise ValueError("gần như toàn màn hình đen")
    if report["frozen_ratio"] > FROZEN_LIMIT:
        raise ValueError("gần như đứng hình, không chuyển động")
    return VideoInfo(seconds=report["seconds"], width=report["width"], height=report["height"],
                     has_audio=report["has_audio"], fps=report["fps"])
