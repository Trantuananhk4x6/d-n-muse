"""Face likeness scoring for Muse Factory (CPU only, OpenCV YuNet + SFace from opencv_zoo).

POST /score {"people": {"Lan": [b64 jpg, ...], ...}, "frames": [b64 jpg, ...], "min_face": 80}
-> {"refs": {"Lan": 2, ...},                       # reference photos where a face was found
    "faces": [{"frame": 0, "size": 212, "best": "Lan", "score": 0.61, "scores": {"Lan": 0.61}}, ...]}
POST /detect {"images": [b64 jpg, ...], "min_face": 40}
-> {"images": [{"w": 1080, "h": 1920, "faces": [{"box": [x, y, w, h], "conf": 0.93, "size": 212,
     "sharp": 140.2, "frontal": 0.91, "feat": [128 floats]}, ...]}, ...]}
POST /crop {"image": b64, "rects": [[x, y, w, h, out_w, out_h], ...]}
-> {"crops": [b64 jpg, ...]}   # same orientation as /detect boxes (EXIF applied), edges extended outside the image
POST /crop {"image": b64} (no rects) -> {"face": b64 jpg | null, "size": 212}
    tight square portrait around the largest face (forehead to chin plus hair), used as the
    identity reference: one reference = one job, the face only, no clothes or background noise.
GET /health -> {"ok": true}

Scores are SFace cosine similarities (same person usually >= 0.36). Decisions stay in the factory.
"""

from __future__ import annotations

import base64
import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import cv2
import numpy as np

MODELS = os.environ.get("FACEQC_MODELS", "/models")
DETECT = os.path.join(MODELS, "face_detection_yunet_2023mar.onnx")
RECOG = os.path.join(MODELS, "face_recognition_sface_2021dec.onnx")
MAX_BODY = 64 * 1024 * 1024
DETECT_SIDE = 640         # YuNet finds faces of ~40-450 px; bigger portraits are scanned at this size
CROP_SCALE = 1.9    # crop side = largest face side x this
CROP_PX = 768       # longest side of a crop


def _image(b64: str) -> np.ndarray | None:
    try:
        data = np.frombuffer(base64.b64decode(b64), np.uint8)
        return cv2.imdecode(data, cv2.IMREAD_COLOR)
    except (ValueError, TypeError):
        return None


class Scorer:
    """One detector/recognizer per thread (OpenCV DNN objects are not thread-safe)."""

    def __init__(self) -> None:
        self.detector = cv2.FaceDetectorYN.create(DETECT, "", (320, 320), 0.8, 0.3, 50)
        self.recognizer = cv2.FaceRecognizerSF.create(RECOG, "")

    def detect(self, img: np.ndarray, min_face: int) -> tuple[np.ndarray, list[tuple[int, np.ndarray]], float, int]:
        """Faces of at least `min_face` original pixels as (size, YuNet row in `src` coordinates);
        original = (src - off) / scale. YuNet misses very large faces (a 1344x1792 portrait, a
        tight 768 px crop) and may then only report a tiny false face, so it retries on a copy
        whose longest side is DETECT_SIDE, then on a padded one (a face filling the frame)."""
        h, w = img.shape[:2]
        scale = min(1.0, DETECT_SIDE / max(h, w))
        small = img if scale == 1.0 else cv2.resize(img, (round(w * scale), round(h * scale)),
                                                    interpolation=cv2.INTER_AREA)
        pad = int(max(small.shape[:2]) * 0.35)
        padded = cv2.copyMakeBorder(small, pad, pad, pad, pad, cv2.BORDER_CONSTANT, value=(128, 128, 128))
        tries = [(img, 1.0, 0)] + ([(small, scale, 0)] if scale < 1.0 else []) + [(padded, scale, pad)]
        for src, k, off in tries:
            self.detector.setInputSize((src.shape[1], src.shape[0]))
            _, found = self.detector.detect(src)
            kept = [(int(min(f[2], f[3]) / k), f) for f in (found if found is not None else [])]
            kept = [(size, f) for size, f in kept if size >= min_face]
            if kept:
                return src, kept, k, off
        return img, [], 1.0, 0

    def faces(self, img: np.ndarray, min_face: int) -> list[tuple[int, np.ndarray]]:
        src, found, _scale, _off = self.detect(img, min_face)
        return [(size, self.recognizer.feature(self.recognizer.alignCrop(src, face))) for size, face in found]

    def describe(self, img: np.ndarray, min_face: int) -> list[dict]:
        """Every face with its box (original coordinates), sharpness, frontalness and embedding."""
        src, found, scale, off = self.detect(img, min_face)
        out = []
        for size, face in found:
            x, y, fw, fh = ((float(face[0]) - off) / scale, (float(face[1]) - off) / scale,
                            float(face[2]) / scale, float(face[3]) / scale)
            aligned = self.recognizer.alignCrop(src, face)
            gray = cv2.cvtColor(aligned, cv2.COLOR_BGR2GRAY)
            reye, leye, nose = face[4:6], face[6:8], face[8:10]
            dr, dl = float(np.linalg.norm(nose - reye)), float(np.linalg.norm(nose - leye))
            out.append({"box": [round(x, 1), round(y, 1), round(fw, 1), round(fh, 1)],
                        "conf": round(float(face[14]), 3), "size": size,
                        "sharp": round(float(cv2.Laplacian(gray, cv2.CV_64F).var()), 1),
                        "frontal": round(1.0 - abs(dr - dl) / max(dr + dl, 1e-6), 3),
                        "feat": [round(float(v), 5) for v in self.recognizer.feature(aligned).flatten()]})
        return out

    def portrait(self, body: dict) -> dict:
        """Square crop around the largest face (hair, ears and chin in), longest side CROP_PX."""
        img = _image(body.get("image") or "")
        if img is None:
            return {"face": None, "size": 0}
        h, w = img.shape[:2]
        _src, found, scale, off = self.detect(img, 60)
        if not found:
            return {"face": None, "size": 0}
        _size, f = max(found, key=lambda t: float(t[1][2]) * float(t[1][3]))
        x, y, fw, fh = ((float(f[0]) - off) / scale, (float(f[1]) - off) / scale, float(f[2]) / scale, float(f[3]) / scale)
        side = min(max(fw, fh) * CROP_SCALE, w, h)          # hair, ears and chin inside the frame
        cx, cy = x + fw / 2, y + fh * 0.42                      # a little headroom above the eyes
        left = int(min(max(cx - side / 2, 0), w - side))
        top = int(min(max(cy - side / 2, 0), h - side))
        out = img[top:top + int(side), left:left + int(side)]
        if out.shape[0] > CROP_PX:
            out = cv2.resize(out, (CROP_PX, CROP_PX), interpolation=cv2.INTER_AREA)
        ok, jpg = cv2.imencode(".jpg", out, [cv2.IMWRITE_JPEG_QUALITY, 93])
        return {"face": base64.b64encode(jpg.tobytes()).decode() if ok else None, "size": int(min(fw, fh))}

    def score(self, body: dict) -> dict:
        min_face = int(body.get("min_face") or 80)
        refs: dict[str, list[np.ndarray]] = {}
        for name, images in (body.get("people") or {}).items():
            feats = []
            for b64 in images:
                img = _image(b64)
                if img is not None:
                    found = self.faces(img, 40)
                    if found:  # the largest face of a reference photo is the person
                        feats.append(max(found, key=lambda f: f[0])[1])
            refs[name] = feats
        result = []
        for i, b64 in enumerate(body.get("frames") or []):
            img = _image(b64)
            if img is None:
                continue
            for size, feat in self.faces(img, min_face):
                scores = {name: max((float(self.recognizer.match(feat, r, cv2.FaceRecognizerSF_FR_COSINE))
                                     for r in feats), default=0.0)
                          for name, feats in refs.items() if feats}
                best = max(scores, key=scores.get) if scores else ""
                result.append({"frame": i, "size": size, "best": best,
                               "score": round(scores.get(best, 0.0), 3),
                               "scores": {k: round(v, 3) for k, v in scores.items()}})
        return {"refs": {k: len(v) for k, v in refs.items()}, "faces": result}


def crops(body: dict) -> list[str]:
    img = _image(body.get("image") or "")
    if img is None:
        raise ValueError("bad image")
    out = []
    for x, y, w, h, ow, oh in body.get("rects") or []:
        x, y, w, h, ow, oh = (int(round(v)) for v in (x, y, w, h, ow, oh))
        pad = max(0, -x, -y, x + w - img.shape[1], y + h - img.shape[0])
        src = cv2.copyMakeBorder(img, pad, pad, pad, pad, cv2.BORDER_REPLICATE) if pad else img
        part = src[y + pad:y + pad + h, x + pad:x + pad + w]
        part = cv2.resize(part, (ow, oh), interpolation=cv2.INTER_LANCZOS4 if ow > w else cv2.INTER_AREA)
        ok, jpg = cv2.imencode(".jpg", part, [cv2.IMWRITE_JPEG_QUALITY, 94])
        out.append(base64.b64encode(jpg.tobytes()).decode() if ok else "")
    return out


import threading  # noqa: E402

_local = threading.local()


def scorer() -> Scorer:
    if not hasattr(_local, "s"):
        _local.s = Scorer()
    return _local.s


class Handler(BaseHTTPRequestHandler):
    def _send(self, code: int, data: dict) -> None:
        raw = json.dumps(data).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self) -> None:  # noqa: N802
        self._send(200, {"ok": True}) if self.path == "/health" else self._send(404, {"error": "not found"})

    def do_POST(self) -> None:  # noqa: N802
        if self.path not in ("/score", "/detect", "/crop"):
            self._send(404, {"error": "not found"})
            return
        length = int(self.headers.get("Content-Length") or 0)
        if not 0 < length <= MAX_BODY:
            self._send(413, {"error": "body too large"})
            return
        try:
            body = json.loads(self.rfile.read(length))
            if self.path == "/crop":
                self._send(200, {"crops": crops(body)} if "rects" in body else scorer().portrait(body))
            elif self.path == "/detect":
                min_face = int(body.get("min_face") or 40)
                out = []
                for b64 in body.get("images") or []:
                    img = _image(b64)
                    out.append({"w": 0, "h": 0, "faces": []} if img is None else
                               {"w": img.shape[1], "h": img.shape[0], "faces": scorer().describe(img, min_face)})
                self._send(200, {"images": out})
            else:
                self._send(200, scorer().score(body))
        except Exception as exc:  # report, never crash the server
            self._send(400, {"error": str(exc)[:300]})

    def log_message(self, *_args) -> None:
        pass


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", 18630), Handler).serve_forever()
