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

from .characters import crop_name, face_refs
from .jsonfile import read_json, write_json
from .films import find_scene
from .library import Library
from .media import require
from . import identity

SAME_PERSON = 0.36     # SFace cosine: same person at or above this (OpenCV's calibrated threshold)
REJECT_BELOW = 0.18    # a clip whose typical face scores below this is clearly someone else
MAX_REJECTS = 1        # re-render a job at most this many times for its face (quota)
MIN_FACES = 4          # need this many large faces before judging (wide shots pass)
FPS = 2.0              # frames sampled per second of clip
MIN_FACE_PX = 80       # faces smaller than this are too small to judge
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
        enc = lambda p: base64.b64encode(Path(p).read_bytes()).decode()  # noqa: E731
        body = json.dumps({"people": {n: [enc(p) for p in refs] for n, refs in people.items()},
                           "frames": [enc(f) for f in frames], "min_face": MIN_FACE_PX}).encode()
        req = urllib.request.Request(self.url + "/score", data=body, method="POST",
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
            return json.loads(resp.read())

    def crop(self, photo: Path) -> bytes | None:
        """Tight portrait crop (JPEG) around the largest face of a photo; None = no face."""
        body = json.dumps({"image": base64.b64encode(Path(photo).read_bytes()).decode()}).encode()
        req = urllib.request.Request(self.url + "/crop", data=body, method="POST",
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
            face = json.loads(resp.read()).get("face")
        return base64.b64decode(face) if face else None


def crop_faces(lib: Library, qc: FaceQC, cid: str) -> dict:
    """Make the missing face crops of a character's photos (mat-photoN.jpg). Photos without a
    clear face (a product, a pet seen from behind) simply get none. No faceqc -> no-op."""
    char = lib.character(cid)
    folder = lib.char_dir(cid)
    # "" = checked, no clear face in that photo (remembered so it is not sent again)
    faces = {p: c for p, c in (char.get("faces") or {}).items() if c == "" or (folder / c).is_file()}
    todo = [p for p in char.get("photos") or [] if p not in faces and (folder / p).is_file()]
    if not todo or not qc.available():
        return char
    for photo in todo:
        try:
            raw = qc.crop(folder / photo)
        except (OSError, urllib.error.URLError, ValueError):
            return char  # the checker failing must never block anything
        if raw:
            (folder / crop_name(photo)).write_bytes(raw)
        faces[photo] = crop_name(photo) if raw else ""
    fresh = lib.character(cid)  # photos may have changed meanwhile
    return lib.update_character(cid, faces={p: c for p, c in faces.items() if p in (fresh.get("photos") or [])})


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
    """JPEG frames at `fps`, longest side 720 px."""
    folder.mkdir(parents=True, exist_ok=True)
    subprocess.run([require("ffmpeg"), "-hide_banner", "-loglevel", "error", "-y", "-i", str(clip),
                    "-vf", f"fps={fps},scale='if(gt(iw,ih),720,-2)':'if(gt(iw,ih),-2,720)'",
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


def summarise(result: dict) -> dict:
    """Per-clip numbers: typical (median) and low (20th percentile) best score over large faces."""
    scores = sorted(f["score"] for f in result.get("faces") or [])
    if not scores:
        return {"faces": 0, "median": None, "low": None}
    return {"faces": len(scores), "median": scores[len(scores) // 2],
            "low": scores[int(len(scores) * 0.2)], "refs": result.get("refs") or {}}


def judge(summary: dict, rejected: int = 0) -> str | None:
    """Vietnamese reason to re-render, or None when the clip passes."""
    if summary["faces"] < MIN_FACES or summary["median"] is None or rejected >= MAX_REJECTS:
        return None
    if summary["median"] < REJECT_BELOW:
        return f"mặt nhân vật không giống ảnh gốc (điểm {summary['median']:.2f}), dựng lại"
    return None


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
        if best is None or not keep.is_file() or _median(summary) > _median(best):
            shutil.copyfile(clip, keep)
            best = {k: summary.get(k) for k in ("faces", "median", "low", "refs")}
        sidecar.write_text(json.dumps({**summary, "rejected": rejected + 1, "best": best},
                                      ensure_ascii=False), encoding="utf-8")
        raise ValueError(reason)
    summary["rejected"] = rejected
    if best is not None and keep.is_file() and summary["median"] is not None and _median(best) > _median(summary):
        os.replace(keep, clip)            # the earlier render had the truer face
        summary.update(best, restored=True)
    keep.unlink(missing_ok=True)
    sidecar.write_text(json.dumps(summary, ensure_ascii=False), encoding="utf-8")
    return summary


def best_path(clip: Path) -> Path:
    """Where the better-faced earlier render of a job waits while it is re-rendered."""
    return clip.with_suffix(".best")


def _median(summary: dict) -> float:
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


def check_angles(lib: Library, qc: FaceQC, cid: str) -> dict:
    """Score Muse's drawn angles against the user's real photos; a drifted one stops being
    used as a face reference (characters.angle_drifted). No faceqc or no real face -> no-op."""
    char = lib.character(cid)
    folder = lib.char_dir(cid)
    crops = char.get("faces") or {}
    real = [folder / n for p in char.get("photos") or [] for n in (crops.get(p), p)
            if n and (folder / n).is_file()][:6]
    drawn = [a["file"] for a in char.get("angles") or [] if (folder / a["file"]).is_file()]
    if not real or not drawn or not qc.available():
        return char
    try:
        result = qc.score({"x": real}, [folder / n for n in drawn])
    except (OSError, urllib.error.URLError, ValueError):
        return char
    if not (result.get("refs") or {}).get("x"):
        return char                       # no face in the real photos (a product, a pet's back)
    scores: dict[str, float | None] = {n: None for n in drawn}
    for face in result.get("faces") or []:
        name = drawn[face["frame"]] if 0 <= face.get("frame", -1) < len(drawn) else None
        if name is not None:
            scores[name] = max(scores[name] or 0.0, float(face.get("score") or 0.0))
    return lib.update_character(cid, angle_scores=scores)
