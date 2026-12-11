"""Ghép mặt thật: put a character's real face back into a rendered clip.

Muse redraws faces: rendered faces score ~0.16 against the real photos where the same person
needs 0.36, and a correct first frame drifts away within 1.5 s (docs/findings.md), so no prompt
fixes it. After a clip renders, its frames go through the local `faceswap` container
(backend/faceswap: YuNet detector, ArcFace embedder, face swapper + optional restorer, CPU).

The policy lives here, not in the container:
- faces are tracked across frames (box overlap) so a person keeps one identity for the whole
  clip, short detection gaps are filled and landmarks are smoothed (no jitter, no flicker);
- tracks are matched to the people the scene should show (film scene / batch cast.json),
  including cast members that will not be swapped, so their face is never given to someone else;
- only library characters whose owner ticked `face_consent` get their real face; passers-by,
  background people and ambiguous matches are left exactly as rendered.

In place, the original render is kept as <job>.raw.mp4 and <job>.swap.json records the result
(clip_mtime makes a second call on the same render a no-op).
"""

from __future__ import annotations

import base64
import itertools
import json
import os
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Callable

from . import faces, identity, kinds
from .films import find_scene
from .jsonfile import read_json
from .library import Library
from .media import probe, require

URL = "http://127.0.0.1:18640"
CHUNK = 8               # frames per request: ~3 MB of 1080p JPEG each way, keeps the container's memory flat
MIN_FACE_PX = 48        # smaller faces stay as rendered: a swap there is invisible and unstable
TRACK_IOU = 0.3         # a face in a later frame overlapping the last box this much is the same face
MAX_GAP = 3             # frames a face may go undetected (blink, blur) and keep its track; the gap is filled
MIN_SHARE = 0.2         # faces present in fewer than this share of frames are passers-by: left alone
PROMINENT = 0.45        # faces smaller than this share of the largest face are background people: left alone
ASSIGN_MIN = 0.20       # ArcFace cosine needed to name a face when the clip shows more faces than cast
ASSIGN_MARGIN = 0.05    # two readings closer than this (sum of cosines) are a coin flip: those faces are skipped
SAMPLE = 12             # embeddings per track used for its median similarity
EMB_EVERY = 4           # ArcFace only on every 4th frame (~0.2 s each on CPU): tracks follow boxes, names need a few
SMOOTH = (1.0, 2.0, 1.0)  # landmark weights over the previous, current and next frame
CRF = 14                # x264 quality of the re-encoded clip (near-lossless at 1080p; the join re-encodes later)
# inswapper paints the face at 128 px, so at 720p+ it looks smeared ("nhòe"). The swapped frame keeps
# its low frequencies (face shape = identity) and takes the fine detail (lashes, lip edges, skin) back
# from Muse's own render of the same frame: sharp again, SFace 0.743 -> 0.734 at sigma 1.5 (2026-12-03).
DETAIL_SIGMA = 1.5      # 0 = off
ENHANCE = False         # GFPGAN after the swap: sharper but scored ~0.05 lower and doubled the time (measured 2026-12-02)


class FaceSwap:
    """HTTP client for the faceswap container; remembers for a minute when it is down."""

    def __init__(self, url: str = URL, timeout: float = 300.0) -> None:
        self.url = url.rstrip("/")
        self.timeout = timeout
        self._down_until = 0.0
        self.info: dict = {}

    def available(self) -> bool:
        if time.time() < self._down_until:
            return False
        try:
            with urllib.request.urlopen(self.url + "/health", timeout=3) as resp:
                self.info = json.loads(resp.read() or b"{}")
                return resp.status == 200
        except (OSError, urllib.error.URLError, ValueError):
            self._down_until = time.time() + 60
            return False

    def _post(self, path: str, payload: dict) -> dict:
        req = urllib.request.Request(self.url + path, data=json.dumps(payload).encode(), method="POST",
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
            return json.loads(resp.read())

    def embed(self, images: list[Path]) -> list[float] | None:
        return self._post("/embed", {"images": [_b64(p) for p in images]}).get("embedding")

    def faces(self, frames: list[Path], emb: bool = True) -> list[list[dict]]:
        data = self._post("/faces", {"frames": [_b64(p) for p in frames], "min_face": MIN_FACE_PX, "emb": emb})
        return [f.get("faces") or [] for f in data["frames"]]

    def swap(self, frames: list[Path], edits: list[list[dict]], enhance: bool) -> list[bytes | None]:
        data = self._post("/swap", {"frames": [_b64(p) for p in frames], "edits": edits,
                                    "enhance": enhance, "quality": 95})
        return [base64.b64decode(f) if f else None for f in data["frames"]]


def _b64(path: Path) -> str:
    return base64.b64encode(Path(path).read_bytes()).decode()


# ---- who should be on screen ---------------------------------------------------------------
def real_refs(lib: Library, char: dict) -> list[Path]:
    """The character's real face: analysed crops, else the raw photos (never Muse's angles)."""
    folder = lib.char_dir(char["id"])
    analysis = char.get("analysis")
    if analysis and analysis.get("checked") and analysis.get("status") != "offline":
        return faces.subject_refs(analysis, folder, "face")[:4]
    return [folder / p for p in char.get("photos") or [] if (folder / p).is_file()][:4]


def may_swap(char: dict | None) -> bool:
    return bool(char and char.get("face_consent") is True and kinds.of(char) == kinds.HUMAN)


def clip_cast(lib: Library, clip: Path) -> list[dict]:
    """People the clip should show: [{name, cid, refs, swap}] (film scene or batch cast.json).
    Non-human characters are left out: the face models only know human faces."""
    from .likeness import CAST_FILE, JOB_RE
    batch, job = clip.parent.parent.name, clip.stem
    entries: list[tuple[dict, dict | None]] = []      # (identity entry, library character)
    film: dict | None = None
    if batch.startswith("phim-"):
        m = JOB_RE.match(job)
        if not m:
            return []
        try:
            film = lib.film(batch[5:])
            scene = find_scene(film, m.group(2))[2]
        except LookupError:
            return []
        cast = {c["id"]: c for c in (_char(lib, cid) for cid in film.get("cast") or []) if c}
        ident = film.get("identity") or {}
        if ident.get("characters"):
            people = identity.scene_people(ident, scene)
        else:
            by_name = {c["name"]: c for c in cast.values()}
            people = [{"name": n, "cid": by_name[n]["id"]} for n in scene.get("characters") or [] if n in by_name]
        entries = [(p, cast.get(p.get("cid") or "")) for p in people]
    else:
        try:
            cids = (read_json(clip.parent.parent / CAST_FILE) or {}).get(job) or []
        except (OSError, ValueError, AttributeError):
            return []
        for cid in cids:
            char = _char(lib, cid)
            if char:
                entries.append(({"name": char["name"], "cid": cid}, char))
    out = []
    for entry, member in entries:
        if kinds.of(entry, member) != kinds.HUMAN:
            continue
        if member:
            refs = real_refs(lib, member)
        elif film:
            refs = [Path(p) for p in identity.ref_paths(lib, film, entry, "c")]
        else:
            refs = []
        if refs:
            out.append({"name": entry["name"], "cid": member["id"] if member else None, "refs": refs,
                        "swap": may_swap(member)})
    return out


def _char(lib: Library, cid: str) -> dict | None:
    try:
        return lib.character(cid)
    except LookupError:
        return None


# ---- tracking and matching -------------------------------------------------------------------
def iou(a: list[float], b: list[float]) -> float:
    ax, ay, aw, ah = a
    bx, by, bw, bh = b
    w = min(ax + aw, bx + bw) - max(ax, bx)
    h = min(ay + ah, by + bh) - max(ay, by)
    inter = max(0.0, w) * max(0.0, h)
    union = aw * ah + bw * bh - inter
    return inter / union if union > 0 else 0.0


def cosine(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    na = sum(x * x for x in a) ** 0.5
    nb = sum(y * y for y in b) ** 0.5
    return dot / (na * nb) if na and nb else 0.0


def build_tracks(frames: list[list[dict]]) -> list[dict[int, dict]]:
    """Faces linked frame to frame by box overlap; each track maps frame index -> face."""
    tracks: list[dict[int, dict]] = []
    for i, found in enumerate(frames):
        taken: set[int] = set()
        for face in sorted(found, key=lambda f: -min(f["box"][2], f["box"][3])):
            if min(face["box"][2], face["box"][3]) < MIN_FACE_PX:
                continue
            best, best_iou = None, TRACK_IOU
            for t, track in enumerate(tracks):
                last = max(track)
                if t in taken or last >= i or i - last > MAX_GAP + 1:
                    continue
                value = iou(track[last]["box"], face["box"])
                if value >= best_iou:
                    best, best_iou = t, value
            if best is None:
                tracks.append({i: face})
                taken.add(len(tracks) - 1)
            else:
                tracks[best][i] = face
                taken.add(best)
    return tracks


def track_kps(track: dict[int, dict]) -> dict[int, list[list[float]]]:
    """Landmarks for every frame of the track's span: gaps interpolated, then smoothed."""
    known = sorted(track)
    raw: dict[int, list[list[float]]] = {}
    for a, b in zip(known, known[1:] + [known[-1]]):
        raw[a] = track[a]["kps"]
        for f in range(a + 1, b):
            t = (f - a) / (b - a)
            raw[f] = [[pa[0] + (pb[0] - pa[0]) * t, pa[1] + (pb[1] - pa[1]) * t]
                      for pa, pb in zip(track[a]["kps"], track[b]["kps"])]
    out = {}
    for f in raw:
        parts = [(w, raw[f + d]) for w, d in zip(SMOOTH, (-1, 0, 1)) if f + d in raw]
        total = sum(w for w, _ in parts)
        out[f] = [[round(sum(w * k[j][0] for w, k in parts) / total, 2),
                   round(sum(w * k[j][1] for w, k in parts) / total, 2)] for j in range(5)]
    return out


def _median(values: list[float]) -> float:
    values = sorted(values)
    return values[len(values) // 2] if values else 0.0


def assign(tracks: list[dict[int, dict]], frame_count: int, people: dict[str, list[float]]) -> dict[int, str]:
    """Track index -> person name. Only prominent, lasting faces are candidates. When there are no
    more candidates than people, every candidate is somebody in the cast; with more, a face needs
    ASSIGN_MIN. The best joint reading must beat any reading that names a face differently by
    ASSIGN_MARGIN, otherwise those faces are skipped."""
    if not tracks or not people:
        return {}
    size = {t: _median([min(f["box"][2], f["box"][3]) for f in tr.values()]) for t, tr in enumerate(tracks)}
    largest = max(size.values())
    cands = [t for t, tr in enumerate(tracks)
             if len(tr) >= MIN_SHARE * frame_count and size[t] >= PROMINENT * largest]
    cands = sorted(cands, key=lambda t: -size[t] * len(tracks[t]))[:4]
    names = list(people)
    sim: dict[tuple[int, str], float] = {}
    for t in cands:
        items = list(tracks[t].values())
        step = max(1, len(items) // SAMPLE)
        embs = [f["emb"] for f in items[::step] if f.get("emb")]
        for n in names:
            sim[(t, n)] = _median([cosine(e, people[n]) for e in embs]) if embs else -1.0
    strict = len(cands) > len(names)
    floor = ASSIGN_MIN if strict else -1.0
    readings: list[tuple[int, float, dict[int, str]]] = []
    for perm in itertools.permutations(names + [None] * len(cands), len(cands)):
        mapping = {t: n for t, n in zip(cands, perm) if n is not None}
        if any(sim[(t, n)] < floor or sim[(t, n)] < 0 for t, n in mapping.items()):
            continue
        readings.append((len(mapping), sum(sim[(t, n)] for t, n in mapping.items()), mapping))
    if not readings:
        return {}
    readings = list({tuple(sorted(r[2].items())): r for r in readings}.values())
    readings.sort(key=lambda r: (-r[0], -r[1]))
    count, total, best = readings[0]
    sure = dict(best)
    for c, other_total, other in readings[1:]:
        if c == count and total - other_total < ASSIGN_MARGIN:
            for t in list(sure):
                if other.get(t) != sure[t]:
                    sure.pop(t)
    # the same person leaving and coming back is a second track that never overlaps the first
    for t in cands:
        if t in best:
            continue
        ranked = sorted(names, key=lambda n: -sim[(t, n)])
        n = ranked[0]
        gap = sim[(t, n)] - (sim[(t, ranked[1])] if len(ranked) > 1 else -1.0)
        mine = [u for u, m in sure.items() if m == n]
        if (sim[(t, n)] >= ASSIGN_MIN and gap >= ASSIGN_MARGIN and mine
                and not any(set(tracks[t]) & set(range(min(tracks[u]), max(tracks[u]) + 1)) for u in mine)):
            sure[t] = n
    return sure


# ---- the clip ----------------------------------------------------------------------------------
def _frames(clip: Path, folder: Path) -> list[Path]:
    folder.mkdir(parents=True, exist_ok=True)
    subprocess.run([require("ffmpeg"), "-hide_banner", "-loglevel", "error", "-y", "-i", str(clip),
                    "-fps_mode", "passthrough", "-q:v", "1", str(folder / "f%05d.jpg")],
                   capture_output=True, timeout=600, check=True)
    return sorted(folder.glob("f*.jpg"))


def detail_filter(sigma: float) -> str:
    """ffmpeg graph: [0] swapped frames, [1] the original render -> [v] = blur(swap) + highpass(render)."""
    return (f"[0:v]format=yuv444p,gblur=sigma={sigma}[low];[1:v]format=yuv444p,split[r1][r2];"
            f"[r2]gblur=sigma={sigma}[rb];[r1][rb]blend=all_mode=grainextract[high];"
            "[low][high]blend=all_mode=grainmerge,format=yuv420p[v]")


def _encode(folder: Path, clip: Path, dest: Path, fps: float) -> None:
    has_audio = probe(clip).has_audio
    cmd = [require("ffmpeg"), "-hide_banner", "-loglevel", "error", "-y", "-framerate", f"{fps or 24:.6f}",
           "-i", str(folder / "f%05d.jpg"), "-i", str(clip)]
    if DETAIL_SIGMA > 0:   # low frequencies from the swap, fine detail from the render (see DETAIL_SIGMA)
        cmd += ["-filter_complex", detail_filter(DETAIL_SIGMA), "-map", "[v]"]
    else:
        cmd += ["-map", "0:v"]
    if has_audio:
        cmd += ["-map", "1:a", "-c:a", "copy"]
    cmd += ["-c:v", "libx264", "-preset", "medium", "-crf", str(CRF), "-pix_fmt", "yuv420p",
            "-movflags", "+faststart", str(dest)]
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=900)
    if proc.returncode != 0:
        raise ValueError(f"ffmpeg không ghép lại được clip: {proc.stderr.strip()[-300:]}")


def raw_path(clip: Path) -> Path:
    return clip.with_suffix(".raw.mp4")


def sidecar_path(clip: Path) -> Path:
    return clip.with_suffix(".swap.json")


def swap_clip(lib: Library, fs: FaceSwap, clip: Path, *, dest: Path | None = None, enhance: bool = ENHANCE,
              cast: list[dict] | None = None, log: Callable[[str], None] = lambda _m: None) -> dict | None:
    """Swap consented cast members' real faces into `clip`. In place (dest None) the render is
    kept as <job>.raw.mp4. Returns the summary, or None when there was nothing to do (no consented
    person in the scene, container down, this render already done)."""
    clip = Path(clip)
    cast = clip_cast(lib, clip) if cast is None else cast
    if not any(p["swap"] for p in cast):
        return None
    sidecar = sidecar_path(dest or clip)
    if dest is None:
        try:
            if read_json(sidecar).get("clip_mtime") == clip.stat().st_mtime_ns:
                return None
        except (OSError, ValueError, AttributeError):
            pass
    if not fs.available():
        return None
    people = {}
    for p in cast:
        emb = fs.embed(p["refs"])
        if emb:
            people[p["name"]] = emb
    if not any(p["swap"] and p["name"] in people for p in cast):
        return None
    started = time.time()
    with tempfile.TemporaryDirectory() as tmp:
        frames = _frames(clip, Path(tmp) / "f")
        found: list[list[dict]] = [[] for _ in frames]
        for want in (True, False):
            idx = [i for i in range(len(frames)) if (i % EMB_EVERY == 0) == want]
            for k in range(0, len(idx), CHUNK):
                part = idx[k:k + CHUNK]
                for i, got in zip(part, fs.faces([frames[i] for i in part], emb=want)):
                    found[i] = got
        tracks = build_tracks(found)
        named = assign(tracks, len(frames), people)
        swap_to = {p["name"] for p in cast if p["swap"]}
        edits: dict[int, list[dict]] = {}
        for t, name in named.items():
            if name not in swap_to:
                continue
            for f, kps in track_kps(tracks[t]).items():
                edits.setdefault(f, []).append({"kps": kps, "source": people[name]})
        summary = {"people": sorted({named[t] for t in named if named[t] in swap_to}), "frames": len(frames),
                   "swapped_frames": len(edits), "tracks": len(tracks), "named": len(named),
                   "model": fs.info.get("swapper"), "enhancer": fs.info.get("enhancer") if enhance else None,
                   "licence": fs.info.get("licence")}
        if edits:
            todo = sorted(edits)
            for i in range(0, len(todo), CHUNK):
                part = todo[i:i + CHUNK]
                for f, data in zip(part, fs.swap([frames[f] for f in part], [edits[f] for f in part], enhance)):
                    if data:
                        frames[f].write_bytes(data)
            out = Path(tmp) / "out.mp4"
            _encode(Path(tmp) / "f", clip, out, probe(clip).fps)
            if dest is None:
                os.replace(clip, raw_path(clip))
                os.replace(out, clip)
            else:
                dest.parent.mkdir(parents=True, exist_ok=True)
                os.replace(out, dest)
    summary["seconds"] = round(time.time() - started, 1)
    target = dest or clip
    if target.is_file():
        summary["clip_mtime"] = target.stat().st_mtime_ns
    sidecar.write_text(json.dumps(summary, ensure_ascii=False), encoding="utf-8")
    log(f"Ghép mặt thật: {', '.join(summary['people']) or 'không ai'} ({len(edits)}/{len(frames)} khung)")
    return summary
