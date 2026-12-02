"""Face likeness check: does the face in a rendered clip still belong to the character?

Muse cannot be trusted to keep a face across hundreds of clips, so after each film clip the
Studio samples frames, sends them with the characters' own photos to the local `faceqc`
container (OpenCV YuNet + SFace, CPU) and gets cosine similarities back. A clip whose faces
clearly belong to nobody in the scene is rejected (ValueError -> the runner re-renders it);
every score is saved next to the clip (<job>.face.json) for the scene card.

Calibrated on 28 real Muse clips (2026-12-01): typical scores 0.15-0.45, OpenCV's same-person
line is 0.36, so Muse rarely keeps a face exactly. A hard threshold would reject a third of all
clips and burn quota, hence: reject only a clear miss (< REJECT_BELOW) and only once per job.

The check is optional: no container, no expected people or no large face -> pass. Quick videos,
batches and sample remakes are checked too when they were given library characters (cast.json).
"""

from __future__ import annotations

import base64
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

from .characters import face_refs
from .jsonfile import read_json, write_json
from .films import find_scene
from .library import Library
from .media import require
from . import identity, kinds

SAME_PERSON = 0.36     # SFace cosine: same person at or above this (OpenCV's calibrated threshold)
REJECT_BELOW = 0.18    # a clip whose typical face scores below this is clearly someone else
MAX_REJECTS = 1        # re-render a job at most this many times for its face (quota)
MIN_FACES = 4          # need this many large faces before judging (wide shots pass)
DRIFT_REJECT = 0.15    # first-half minus second-half score: the face turned into someone else
SWAP_TAIL = REJECT_BELOW + 0.04  # ... and the last third no longer resembles the character
WEAK_BELOW = 0.24      # passing clips below this (or drifting) are marked weak: never chain from them
FPS = 2.0              # frames sampled per second of clip
MIN_FACE_PX = 80       # faces smaller than this are too small to judge
SCAN_SIDE = 1920       # images are shrunk to this before scoring: enough to keep the faces of a 16:9
                       # two-shot above MIN_FACE_PX (640 dropped them all); faceqc itself rescans big portraits
JOB_RE = re.compile(r"^t(\d{2})-(s[0-9a-f]{6})(?:-b\d+)?$")
CAST_FILE = "cast.json"   # non-film batches: {job_id: [character ids]} next to clips/


class FaceQC:
    """HTTP client for the faceqc container; remembers for a minute when it is down."""

    def __init__(self, url: str = "http://127.0.0.1:18630", timeout: float = 120.0) -> None:
        self.url = url.rstrip("/")
        self.timeout = timeout
        self._down_until = 0.0

    def available(self) -> bool:
        if time.time() < self._down_until:
            return False
        try:
            with urllib.request.urlopen(self.url + "/health", timeout=3) as resp:
                return resp.status == 200
        except (OSError, urllib.error.URLError):
            self._down_until = time.time() + 60
            return False

    def score(self, people: dict[str, list[Path]], frames: list[Path]) -> dict:
        enc = lambda p: base64.b64encode(_scan_size(Path(p))).decode()  # noqa: E731
        body = json.dumps({"people": {n: [enc(p) for p in refs] for n, refs in people.items()},
                           "frames": [enc(f) for f in frames], "min_face": MIN_FACE_PX}).encode()
        req = urllib.request.Request(self.url + "/score", data=body, method="POST",
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
            return json.loads(resp.read())

    def _post(self, path: str, payload: dict) -> dict:
        req = urllib.request.Request(self.url + path, data=json.dumps(payload).encode(), method="POST",
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
            return json.loads(resp.read())

    def detect(self, images: list[Path], min_face: int = 40) -> list[dict]:
        """Per image {w, h, faces: [{box, conf, size, sharp, frontal, feat}]} (see faceqc /detect)."""
        enc = lambda p: base64.b64encode(Path(p).read_bytes()).decode()  # noqa: E731
        return self._post("/detect", {"images": [enc(p) for p in images], "min_face": min_face})["images"]

    def crop(self, image: Path, rects: list[tuple[float, ...]]) -> list[bytes]:
        """JPEG bytes for each (x, y, w, h, out_w, out_h) rectangle, in /detect coordinates."""
        data = self._post("/crop", {"image": base64.b64encode(Path(image).read_bytes()).decode(),
                                    "rects": [list(r) for r in rects]})
        return [base64.b64decode(c) for c in data["crops"]]


def _scan_size(image: Path) -> bytes:
    """JPEG bytes no larger than SCAN_SIDE on either side; smaller images keep their size.
    Faces too large for YuNet (a 1344x1792 portrait) are handled by faceqc's own rescan."""
    out = subprocess.run([require("ffmpeg"), "-hide_banner", "-loglevel", "error", "-i", str(image),
                          "-vf", f"scale='min({SCAN_SIDE},iw)':'min({SCAN_SIDE},ih)':force_original_aspect_ratio=decrease",
                          "-frames:v", "1", "-q:v", "2", "-f", "image2pipe", "-vcodec", "mjpeg", "-"],
                         capture_output=True, timeout=60)
    return out.stdout or image.read_bytes()


def save_cast(batch_folder: Path, jobs: dict[str, list[str]]) -> None:
    """Remember which library characters each job of a non-film batch should show."""
    path = batch_folder / CAST_FILE
    try:
        known = read_json(path)
    except (OSError, ValueError):
        known = {}
    if not isinstance(known, dict):
        known = {}
    known.update({job: list(cids) for job, cids in jobs.items()})
    batch_folder.mkdir(parents=True, exist_ok=True)
    write_json(path, {job: cids for job, cids in known.items() if cids})


def batch_people(lib: Library, batch_folder: Path, job: str) -> dict[str, list[Path]]:
    """Expected faces of a quick / batch / remake clip, from its batch's cast.json."""
    try:
        cids = (read_json(batch_folder / CAST_FILE) or {}).get(job) or []
    except (OSError, ValueError, AttributeError):
        return {}
    out: dict[str, list[Path]] = {}
    for cid in cids:
        if _exists(lib, cid):
            char = lib.character(cid)
            refs = face_refs(lib, char, 3)
            if refs:
                out[char["name"]] = [Path(r) for r in refs]
    return out


def sample_frames(clip: Path, folder: Path, fps: float = FPS, limit: int = 24) -> list[Path]:
    """JPEG frames at `fps`, longest side at most SCAN_SIDE (never enlarged)."""
    folder.mkdir(parents=True, exist_ok=True)
    subprocess.run([require("ffmpeg"), "-hide_banner", "-loglevel", "error", "-y", "-i", str(clip),
                    "-vf", f"fps={fps},scale='if(gt(iw,ih),min(iw,{SCAN_SIDE}),-2)':'if(gt(iw,ih),-2,min(ih,{SCAN_SIDE}))'",
                    "-frames:v", str(limit), "-q:v", "3", str(folder / "f%03d.jpg")],
                   capture_output=True, timeout=300)
    return sorted(folder.glob("f*.jpg"))


def expected_people(lib: Library, film: dict, scene: dict) -> dict[str, list[Path]]:
    """Name -> reference photos of everyone the scene should show (real photos first)."""
    ident = film.get("identity") or {}
    cast = {c["id"]: c for c in (lib.character(cid) for cid in film.get("cast") or [] if _exists(lib, cid))}
    by_name = {c["name"]: c for c in cast.values()}
    if ident.get("characters"):
        people = identity.scene_people(ident, scene)
    else:
        people = [{"name": n, "cid": by_name[n]["id"]} for n in scene.get("characters") or [] if n in by_name]
    out: dict[str, list[Path]] = {}
    for person in people:
        member = cast.get(person.get("cid") or "")
        if kinds.of(person, member) != kinds.HUMAN:
            continue   # the face model only knows human faces; a cat would always "fail"
        refs = face_refs(lib, member, 3) if member else identity.ref_paths(lib, film, person, "c")
        if refs:
            out[person["name"]] = [Path(r) for r in refs]
    return out


def _exists(lib: Library, cid: str) -> bool:
    try:
        lib.character(cid)
        return True
    except LookupError:
        return False


def _median(values: list[float]) -> float | None:
    values = sorted(values)
    return values[len(values) // 2] if values else None


def summarise(result: dict) -> dict:
    """Per-clip numbers: typical (median) and low (20th percentile) best score over large faces,
    plus `drift` (first-half minus second-half median of per-frame scores; None with < 2 frames
    in a half) and `tail` (median of the last third of frames) to catch a mid-clip face swap."""
    faces = result.get("faces") or []
    scores = sorted(f["score"] for f in faces)
    if not scores:
        return {"faces": 0, "median": None, "low": None, "drift": None, "tail": None}
    per_frame: dict[int, float] = {}
    for i, f in enumerate(faces):
        frame = int(f.get("frame", i))
        per_frame[frame] = max(per_frame.get(frame, -1.0), float(f["score"]))
    series = [per_frame[k] for k in sorted(per_frame)]
    half = len(series) // 2
    first, second = series[:half], series[half:]
    drift = (round(_median(first) - _median(second), 3)  # type: ignore[operator]
             if len(first) >= 2 and len(second) >= 2 else None)
    tail = _median(series[-max(1, len(series) // 3):])
    return {"faces": len(scores), "median": scores[len(scores) // 2],
            "low": scores[int(len(scores) * 0.2)], "drift": drift, "tail": tail,
            "refs": result.get("refs") or {}}


def judge(summary: dict, rejected: int = 0) -> str | None:
    """Vietnamese reason to re-render, or None when the clip passes."""
    if summary["faces"] < MIN_FACES or summary["median"] is None or rejected >= MAX_REJECTS:
        return None
    if summary["median"] < REJECT_BELOW:
        return f"mặt nhân vật không giống ảnh gốc (điểm {summary['median']:.2f}), dựng lại"
    drift, tail = summary.get("drift"), summary.get("tail")
    if drift is not None and tail is not None and drift >= DRIFT_REJECT and tail < SWAP_TAIL:
        return f"mặt nhân vật bị đổi giữa cảnh (điểm {tail + drift:.2f} → {tail:.2f}), dựng lại"
    return None


def is_weak(summary: dict) -> bool:
    """A passing clip whose face is doubtful: low typical score or drifting during the clip."""
    if summary["faces"] < MIN_FACES or summary["median"] is None:
        return False
    drift = summary.get("drift")
    return summary["median"] < WEAK_BELOW or (drift is not None and drift >= DRIFT_REJECT)


def weak_clip(clip: Path) -> bool:
    """True when the clip's face sidecar marks it weak (missing, unreadable or older than the
    clip, i.e. written for an earlier render while faceqc is now down -> False)."""
    sidecar = Path(clip).with_suffix(".face.json")
    try:
        if sidecar.stat().st_mtime < Path(clip).stat().st_mtime:
            return False
        data = json.loads(sidecar.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return bool(data.get("weak")) if isinstance(data, dict) else False


def check_clip(lib: Library, qc: FaceQC, clip: Path) -> dict | None:
    """Score one rendered clip; raise ValueError when its faces clearly drifted. Film clips
    know their people from the scene, other batches from their cast.json."""
    batch, job = clip.parent.parent.name, clip.stem
    m = JOB_RE.match(job)
    if batch.startswith("phim-") and m:
        try:
            film = lib.film(batch[5:])
            _e, _s, scene = find_scene(film, m.group(2))
        except LookupError:
            return None
        people = expected_people(lib, film, scene)
    elif not batch.startswith("phim-"):
        people = batch_people(lib, clip.parent.parent, job)
    else:
        return None
    if not people or not qc.available():
        return None
    with tempfile.TemporaryDirectory() as tmp:
        frames = sample_frames(clip, Path(tmp))
        if not frames:
            return None
        try:
            result = qc.score(people, frames)
        except (OSError, urllib.error.URLError, ValueError):
            return None  # the checker failing must never block a render
    sidecar = clip.with_suffix(".face.json")
    try:
        before = json.loads(sidecar.read_text(encoding="utf-8"))
        before = before if isinstance(before, dict) else {}
    except (OSError, ValueError):
        before = {}
    rejected = int(before.get("rejected") or 0)
    best = before.get("best") if isinstance(before.get("best"), dict) else None
    keep = best_path(clip)
    summary = {**summarise(result), "people": sorted(people), "checked": time.time()}
    reason = judge(summary, rejected)
    if reason:
        # the re-render may come out worse: keep the better-scoring of the two
        if best is None or not keep.is_file() or _summary_median(summary) > _summary_median(best):
            shutil.copyfile(clip, keep)
            best = {k: summary.get(k) for k in ("faces", "median", "low", "refs")}
        sidecar.write_text(json.dumps({**summary, "rejected": rejected + 1, "weak": False, "best": best},
                                      ensure_ascii=False), encoding="utf-8")
        raise ValueError(reason)
    summary["rejected"] = rejected
    summary["weak"] = is_weak(summary)    # passing but doubtful: never chain from it
    if best is not None and keep.is_file() and summary["median"] is not None and _summary_median(best) > _summary_median(summary):
        os.replace(keep, clip)            # the earlier render had the truer face
        summary.update(best, restored=True)
    keep.unlink(missing_ok=True)
    sidecar.write_text(json.dumps(summary, ensure_ascii=False), encoding="utf-8")
    return summary


def image_people_score(lib: Library, qc: FaceQC, film: dict, scene: dict, image: Path) -> float | None:
    """Keyframe check: the weakest expected person's best face score in a still image.
    None when there is nothing to judge (no people with photos, no large face, checker down)."""
    return refs_score(qc, expected_people(lib, film, scene), image)


def refs_score(qc: FaceQC, people: dict[str, list[Path]], image: Path) -> float | None:
    """The weakest person's best face score in a still (None: nobody to judge, no face, checker down)."""
    if not people or not qc.available():
        return None
    try:
        faces = qc.score(people, [image]).get("faces") or []
    except (OSError, urllib.error.URLError, ValueError):
        return None
    if not faces:
        return None
    return min(max((f["scores"].get(name, 0.0) for f in faces), default=0.0) for name in people)


def best_path(clip: Path) -> Path:
    """Where the better-faced earlier render of a job waits while it is re-rendered."""
    return clip.with_suffix(".best")


def _summary_median(summary: dict) -> float:
    value = summary.get("median")
    return float(value) if isinstance(value, (int, float)) else -1.0


def clip_score(clip: Path) -> float | None:
    """Typical face score of a finished clip (None = not checked or no large face)."""
    try:
        value = json.loads(clip.with_suffix(".face.json").read_text(encoding="utf-8")).get("median")
    except (OSError, ValueError, AttributeError):
        return None
    return round(float(value), 3) if isinstance(value, (int, float)) else None


def reset_clip(clip: Path) -> None:
    """A manual re-render starts the face check over (fresh retry budget, no kept take)."""
    clip.with_suffix(".face.json").unlink(missing_ok=True)
    best_path(clip).unlink(missing_ok=True)
