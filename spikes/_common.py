"""Shared helpers for the phase-0 measuring scripts.

Read-only: nothing under output/ is written; frames go to a temp folder, results to spikes/out/.
Run from the repo root, e.g. `python spikes/first_frame_test.py --limit 20`.
"""

from __future__ import annotations

import json
import re
import statistics
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "factory"))

from muse_factory import films  # noqa: E402
from muse_factory.config import load_settings  # noqa: E402
from muse_factory.library import Library  # noqa: E402
from muse_factory.likeness import FaceQC  # noqa: E402
from muse_factory.media import require  # noqa: E402

OUT = ROOT / "spikes" / "out"
for stream in (sys.stdout, sys.stderr):
    stream.reconfigure(encoding="utf-8")  # type: ignore[union-attr]


@dataclass(frozen=True)
class Job:
    film: dict
    scene: dict
    job: str
    clip: Path
    kind: str          # what [图1] was: "keyframe" | "chain" | "" (no start image)
    ref: Path | None   # the [图1] file itself (keyframe, or the previous clip's hand-over frame)


def setup() -> tuple[Library, FaceQC]:
    lib, qc = Library(load_settings(ROOT)), FaceQC()
    if not qc.available():
        sys.exit("faceqc (127.0.0.1:18630) chưa chạy: bật backend rồi thử lại.")
    return lib, qc


def film_jobs(lib: Library, only: str = "") -> list[Job]:
    """Every rendered scene clip with the start image it was given. A start image newer than
    the clip is ignored (it was redrawn after the render, so it is not what Muse saw)."""
    jobs: list[Job] = []
    for film in lib.films():
        if only and film["id"] != only:
            continue
        batch = lib.root / f"phim-{film['id']}"
        for e_no, episode in enumerate(film.get("episodes") or [], start=1):
            prev = ""
            for scene in episode.get("scenes") or []:
                job = films.base_job(e_no, scene)
                clip = batch / "clips" / f"{job}.mp4"
                if clip.is_file():
                    made = clip.stat().st_mtime
                    keyframe = films.keyframe_path(lib, film, scene)
                    handover = batch / "frames" / f"{prev}.jpg"
                    kind, ref = "", None
                    if keyframe and keyframe.stat().st_mtime <= made:
                        kind, ref = "keyframe", keyframe
                    elif prev and handover.is_file() and handover.stat().st_mtime <= made:
                        kind, ref = "chain", handover
                    jobs.append(Job(film, scene, job, clip, kind, ref))
                prev = job
    return jobs


def ffmpeg(*args: str, timeout: int = 300) -> subprocess.CompletedProcess:
    return subprocess.run([require("ffmpeg"), "-hide_banner", "-y", *args], capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=timeout)


def head_frames(clip: Path, folder: Path, count: int) -> list[Path]:
    """The first `count` frames of a clip, every frame, full size."""
    folder.mkdir(parents=True, exist_ok=True)
    ffmpeg("-i", str(clip), "-frames:v", str(count), "-fps_mode", "passthrough", "-q:v", "2", str(folder / "h%03d.jpg"))
    return sorted(folder.glob("h*.jpg"))


def spread_frames(clip: Path, folder: Path, start: float, count: int = 12) -> list[Path]:
    """`count` frames, two per second, after `start` seconds: the clip's steady state."""
    folder.mkdir(parents=True, exist_ok=True)
    ffmpeg("-ss", f"{start}", "-i", str(clip), "-vf", "fps=2", "-frames:v", str(count), "-q:v", "2",
           str(folder / "s%03d.jpg"))
    return sorted(folder.glob("s*.jpg"))


def ssim(a: Path, b: Path, side: int = 480) -> float | None:
    """Structural similarity of two pictures on a common gray `side`x`side` grid (1.0 = identical).
    Both are squeezed to the same square, so a different crop or aspect lowers the score."""
    graph = f"[0:v]scale={side}:{side},format=gray[x];[1:v]scale={side}:{side},format=gray[y];[x][y]ssim"
    log = ffmpeg("-i", str(a), "-i", str(b), "-lavfi", graph, "-frames:v", "1", "-f", "null", "-").stderr
    m = re.search(r"All:([0-9.]+)", log)
    return float(m.group(1)) if m else None


def face_series(qc: FaceQC, people: dict[str, list[Path]], frames: list[Path]) -> list[dict[str, float]]:
    """Per frame: every person's best score over the faces found (missing = no face seen)."""
    rows: list[dict[str, float]] = [{} for _ in frames]
    if not people or not frames:
        return rows
    for face in qc.score(people, frames).get("faces") or []:
        row = rows[face["frame"]]
        for name, score in face["scores"].items():
            row[name] = max(row.get(name, -1.0), score)
    return rows


def med(values: list[float | None]) -> float | None:
    kept = [v for v in values if v is not None]
    return round(statistics.median(kept), 3) if kept else None


def fmt(value: float | None) -> str:
    return "  -  " if value is None else f"{value:5.3f}"


def save(name: str, data: object) -> Path:
    OUT.mkdir(parents=True, exist_ok=True)
    path = OUT / name
    path.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    return path
