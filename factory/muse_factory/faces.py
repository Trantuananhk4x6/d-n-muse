"""Character photo analysis: find the character's own face in every uploaded photo and cut clean
references from it.

Raw uploads are poor references for Muse: selfies with a warehouse behind, group photos where the
character is one of nine faces, two friends cheek to cheek. Muse then mixes faces or picks the
wrong person. Here the local `faceqc` container (OpenCV YuNet + SFace) finds every face, the
character is the face that recurs across the photos (or the one the user clicked), and each photo
gives a tight face crop ("mat-") and a head-and-shoulders crop ("vai-"), ranked by face size,
sharpness and frontalness. `characters.face_refs` sends those crops first.

Subject-agnostic: no human face in any photo (a cat, a product) -> nothing is cropped or rejected,
the character keeps using its photos as before. faceqc down -> status "offline", same fallback.
"""

from __future__ import annotations

import math
import time
from pathlib import Path
from typing import Protocol

MATCH = 0.36        # SFace cosine: same person (OpenCV's calibrated line)
LOOSE = 0.28        # same person across very different photos (light, age, angle)
MIN_FACE = 60       # px: smaller faces are too blurry to be a reference
MAX_CANDIDATES = 8  # faces offered for "this is the character" when photos hold several people
FACE_OUT = 768      # face crop: square side in px
BUST_OUT = (768, 1024)
FRAME_FACE = 0.26   # opening frame from a real photo: face height / frame height
FRAME_LONG = 1280   # opening frame: long side in px


class Detector(Protocol):
    def available(self) -> bool: ...
    def detect(self, images: list[Path], min_face: int = 40) -> list[dict]: ...
    def crop(self, image: Path, rects: list[tuple[float, ...]]) -> list[bytes]: ...


def cosine(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    return dot / (na * nb) if na and nb else 0.0


def pick_subject(images: list[dict], chosen: tuple[int, int] | None = None
                 ) -> tuple[tuple[int, int] | None, list[tuple[int | None, float]], bool]:
    """-> (anchor (image, face), per image (face index or None, similarity), ambiguous).

    The anchor is the chosen face, else the face that best recurs in the other photos
    (ties -> the larger face). Ambiguous: another person recurs about as well."""
    cands = [(i, j) for i, im in enumerate(images) for j, f in enumerate(im["faces"]) if f["size"] >= MIN_FACE]
    if not cands:
        return None, [(None, 0.0)] * len(images), False
    feat = lambda c: images[c[0]]["faces"][c[1]]["feat"]  # noqa: E731

    def support(c: tuple[int, int]) -> float:
        return sum(max((cosine(feat(c), g["feat"]) for g in im["faces"] if g["size"] >= MIN_FACE), default=0.0)
                   for k, im in enumerate(images) if k != c[0])

    if chosen and chosen in cands:
        anchor = chosen
    else:
        anchor = max(cands, key=lambda c: (round(support(c), 1), images[c[0]]["faces"][c[1]]["size"]))
    others = [c for c in cands if cosine(feat(c), feat(anchor)) < LOOSE]
    best = support(anchor)
    ambiguous = not chosen and any(support(c) >= best * 0.8 for c in others) if others else False
    if not chosen and len(images) == 1 and others:
        ambiguous = True                    # one photo, several people: nothing to compare against
    per: list[tuple[int | None, float]] = []
    for i, im in enumerate(images):
        if i == anchor[0]:
            per.append((anchor[1], 1.0))
            continue
        scored = [(j, cosine(f["feat"], feat(anchor))) for j, f in enumerate(im["faces"]) if f["size"] >= MIN_FACE]
        j, sim = max(scored, key=lambda x: x[1], default=(None, 0.0))
        per.append((j, sim) if j is not None and sim >= LOOSE else (None, sim))
    return anchor, per, ambiguous


def quality(face: dict) -> float:
    """0..1: big, frontal, sharp faces make the best references."""
    return round(0.45 * min(face["size"] / 300, 1.0) + 0.30 * face["frontal"]
                 + 0.25 * min(face["sharp"] / 250, 1.0), 3)


def _fit(cx: float, top: float, w: float, h: float, img_w: int, img_h: int) -> tuple[float, float, float, float]:
    """Rectangle (w x h) centred on cx from `top`, shrunk to the image and shifted inside it."""
    scale = min(1.0, img_w / w, img_h / h)
    w, h = w * scale, h * scale
    x = min(max(cx - w / 2, 0.0), img_w - w)
    y = min(max(top, 0.0), img_h - h)
    return x, y, w, h


def _intrudes(rect: tuple[float, float, float, float], others: list[list[float]]) -> bool:
    """Another face lies more than 15 % inside the rectangle."""
    rx, ry, rw, rh = rect
    for ox, oy, ow, oh in others:
        ix = max(0.0, min(rx + rw, ox + ow) - max(rx, ox))
        iy = max(0.0, min(ry + rh, oy + oh) - max(ry, oy))
        if ix * iy > 0.15 * ow * oh:
            return True
    return False


def _shrink(make, start: float, low: float, others: list[list[float]]) -> tuple[float, float, float, float]:
    """Largest rectangle from make(scale), scale in [low, start], that keeps other faces out."""
    scale = start
    rect = make(scale)
    while others and _intrudes(rect, others) and scale > low:
        scale = max(low, scale * 0.9)
        rect = make(scale)
    return rect


def face_rect(box: list[float], img_w: int, img_h: int, others: list[list[float]] = ()) -> tuple[float, ...]:
    """Tight square around the face with hair and chin, other people's faces kept out."""
    x, y, w, h = box
    side = max(w, h)

    def make(k: float) -> tuple[float, float, float, float]:
        rx, ry, rw, rh = _fit(x + w / 2, y + h * 0.45 - k * side / 2, k * side, k * side, img_w, img_h)
        s = min(rw, rh)
        return rx, ry, s, s
    return (*_shrink(make, 1.7, 1.15, list(others)), FACE_OUT, FACE_OUT)


def bust_rect(box: list[float], img_w: int, img_h: int, others: list[list[float]] = ()) -> tuple[float, ...]:
    """Head and shoulders, 3:4, other people's faces kept out."""
    x, y, w, h = box

    def make(k: float) -> tuple[float, float, float, float]:
        bw = k * w
        rx, ry, rw, rh = _fit(x + w / 2, y - 0.25 * k * h, bw, bw * 4 / 3, img_w, img_h)
        rw = min(rw, rh * 3 / 4)
        return rx, ry, rw, rw * 4 / 3
    return (*_shrink(make, 3.4, 1.6, list(others)), *BUST_OUT)


def frame_rect(box: list[float], img_w: int, img_h: int, aspect: str,
               others: list[list[float]] = ()) -> tuple[float, ...]:
    """An opening video frame of `aspect` ("9:16") cut from a real photo: the face about a
    quarter of the frame height, eyes in the upper third, other people's faces kept out.
    Output long side FRAME_LONG px."""
    x, y, w, h = box
    aw, ah = (int(v) for v in aspect.split(":"))

    def make(k: float) -> tuple[float, float, float, float]:
        fh = k * h / FRAME_FACE
        return _fit(x + w / 2, y + h / 2 - 0.36 * fh, fh * aw / ah, fh, img_w, img_h)
    rect = _shrink(make, 1.0, 0.55, list(others))
    out = (FRAME_LONG, round(FRAME_LONG * ah / aw)) if aw >= ah else (round(FRAME_LONG * aw / ah), FRAME_LONG)
    return (*rect, *out)


def analyze(folder: Path, photos: list[str], qc: Detector, chosen: tuple[int, int] | None = None) -> dict:
    """Analyse a character's photos in `folder`; writes crops there and returns the analysis dict
    (stored as character["analysis"]). Never raises for a missing face: that is a valid result."""
    paths = [folder / p for p in photos if (folder / p).is_file()]
    base = {"checked": time.time(), "photos": [], "crops": [], "candidates": [], "warnings": [], "subject": None}
    if not qc.available():
        return {**base, "status": "offline", "human": False}
    images = qc.detect(paths) if paths else []
    anchor, per, ambiguous = pick_subject(images, chosen) if images else (None, [], False)
    if anchor is None:
        _drop_stale(folder, set())
        return {**base, "status": "no-face", "human": False}
    out = {**base, "status": "done", "human": True, "subject": list(anchor)}
    for n, (path, im, (j, sim)) in enumerate(zip(paths, images, per), start=1):
        faces = [f for f in im["faces"] if f["size"] >= MIN_FACE]
        row = {"file": path.name, "faces": len(faces), "match": round(sim, 3), "quality": 0.0, "size": 0}
        if j is not None:
            face = im["faces"][j]
            others = [f["box"] for k, f in enumerate(im["faces"]) if k != j]
            # where the character is, for an opening frame cut from the real photo (frame_rect)
            row.update(quality=quality(face), size=face["size"], box=face["box"], img=[im["w"], im["h"]],
                       others=others)
            jpg_face, jpg_bust = qc.crop(path, [face_rect(face["box"], im["w"], im["h"], others),
                                                bust_rect(face["box"], im["w"], im["h"], others)])
            for kind, prefix, data in (("face", "mat", jpg_face), ("bust", "vai", jpg_bust)):
                if data:
                    name = f"{prefix}-{n}.jpg"
                    _write(folder / name, data)
                    out["crops"].append({"file": name, "kind": kind, "from": path.name, "quality": row["quality"]})
        out["photos"].append(row)
    out["crops"].sort(key=lambda c: -c["quality"])
    # faces the user can click to say "this one is the character"
    every = sorted(((i, k, f) for i, im in enumerate(images) for k, f in enumerate(im["faces"]) if f["size"] >= MIN_FACE),
                   key=lambda x: -x[2]["size"])[:MAX_CANDIDATES]
    if any(r["faces"] > 1 for r in out["photos"]) or ambiguous:
        for i, k, f in every:
            name = f"ung-vien-{i + 1}-{k + 1}.jpg"
            data = qc.crop(paths[i], [(*face_rect(f["box"], images[i]["w"], images[i]["h"])[:4], 256, 256)])[0]
            if data:
                _write(folder / name, data)
                out["candidates"].append({"file": name, "photo": i, "face": k, "chosen": (i, k) == anchor})
    out["warnings"] = warnings(out, ambiguous)
    _drop_stale(folder, {c["file"] for c in out["crops"]} | {c["file"] for c in out["candidates"]})
    return out


def _write(path: Path, data: bytes) -> None:
    """Replace a crop in one step: a render reading it at that moment never sees half a file."""
    tmp = path.with_suffix(".tmp")
    tmp.write_bytes(data)
    tmp.replace(path)


def _drop_stale(folder: Path, keep: set[str]) -> None:
    """Remove old crops only after the new ones are written: renders queued meanwhile still
    find their reference files (deleting first made them fail as "file not found")."""
    for old in [*folder.glob("mat-*.jpg"), *folder.glob("vai-*.jpg"), *folder.glob("ung-vien-*.jpg")]:
        if old.name not in keep:
            old.unlink(missing_ok=True)


def warnings(analysis: dict, ambiguous: bool) -> list[str]:
    tips: list[str] = []
    if ambiguous:
        tips.append("Ảnh có nhiều người và chưa chắc ai là nhân vật. Bấm vào đúng khuôn mặt bên dưới.")
    crowded = [r["file"] for r in analysis["photos"] if r["faces"] > 1]
    if crowded and not ambiguous:
        tips.append(f"{len(crowded)} ảnh có nhiều người: đã tự cắt riêng mặt nhân vật.")
    missing = [r["file"] for r in analysis["photos"] if r["size"] == 0]
    if missing:
        tips.append(f"{len(missing)} ảnh không thấy rõ mặt nhân vật: không dùng làm mẫu mặt.")
    good = [r for r in analysis["photos"] if r["quality"] >= 0.6]
    if len(good) < 2:
        tips.append("Nên thêm 2-3 ảnh rõ mặt, chính diện, đủ sáng, chỉ một người để giống hơn.")
    return tips


def subject_refs(analysis: dict | None, folder: Path, kind: str = "face") -> list[Path]:
    """Crops of the given kind, best first (empty when not analysed or not a human face)."""
    if not analysis or not analysis.get("human"):
        return []
    return [folder / c["file"] for c in analysis.get("crops") or []
            if c["kind"] == kind and (folder / c["file"]).is_file()]


def image_score(qc: object, refs: list[Path], image: Path) -> float | None:
    """Best similarity of the largest face in `image` to the subject refs; None if no face."""
    if not refs:
        return None
    result = qc.score({"x": refs}, [image])  # type: ignore[attr-defined]
    faces = result.get("faces") or []
    if not faces:
        return None
    return max(faces, key=lambda f: f["size"])["score"]
