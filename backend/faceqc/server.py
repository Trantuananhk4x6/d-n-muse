"""Face likeness scoring for Muse Factory (CPU only, OpenCV YuNet + SFace from opencv_zoo).

POST /score {"people": {"Lan": [b64 jpg, ...], ...}, "frames": [b64 jpg, ...], "min_face": 80}
-> {"refs": {"Lan": 2, ...},                       # reference photos where a face was found
    "faces": [{"frame": 0, "size": 212, "best": "Lan", "score": 0.61, "scores": {"Lan": 0.61}}, ...]}
POST /crop {"image": b64} -> {"face": b64 jpg | null, "size": 212}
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

    def faces(self, img: np.ndarray, min_face: int) -> list[tuple[int, np.ndarray]]:
        h, w = img.shape[:2]
        self.detector.setInputSize((w, h))
        _, found = self.detector.detect(img)
        out = []
        for face in found if found is not None else []:
            size = int(min(face[2], face[3]))
            if size < min_face:
                continue
            aligned = self.recognizer.alignCrop(img, face)
            out.append((size, self.recognizer.feature(aligned)))
        return out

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


    def crop(self, body: dict) -> dict:
        img = _image(body.get("image") or "")
        if img is None:
            return {"face": None, "size": 0}
        h, w = img.shape[:2]
        self.detector.setInputSize((w, h))
        _, found = self.detector.detect(img)
        faces = [f for f in (found if found is not None else []) if min(f[2], f[3]) >= 60]
        if not len(faces):
            return {"face": None, "size": 0}
        x, y, fw, fh = (float(v) for v in max(faces, key=lambda f: f[2] * f[3])[:4])
        side = min(max(fw, fh) * CROP_SCALE, w, h)          # hair, ears and chin inside the frame
        cx, cy = x + fw / 2, y + fh * 0.42                      # a little headroom above the eyes
        left = int(min(max(cx - side / 2, 0), w - side))
        top = int(min(max(cy - side / 2, 0), h - side))
        out = img[top:top + int(side), left:left + int(side)]
        if out.shape[0] > CROP_PX:
            out = cv2.resize(out, (CROP_PX, CROP_PX), interpolation=cv2.INTER_AREA)
        ok, jpg = cv2.imencode(".jpg", out, [cv2.IMWRITE_JPEG_QUALITY, 93])
        return {"face": base64.b64encode(jpg.tobytes()).decode() if ok else None, "size": int(min(fw, fh))}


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
        if self.path not in ("/score", "/crop"):
            self._send(404, {"error": "not found"})
            return
        length = int(self.headers.get("Content-Length") or 0)
        if not 0 < length <= MAX_BODY:
            self._send(413, {"error": "body too large"})
            return
        try:
            body = json.loads(self.rfile.read(length))
            self._send(200, scorer().crop(body) if self.path == "/crop" else scorer().score(body))
        except Exception as exc:  # report, never crash the server
            self._send(400, {"error": str(exc)[:300]})

    def log_message(self, *_args) -> None:
        pass


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", 18630), Handler).serve_forever()
