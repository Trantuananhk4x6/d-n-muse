"""Face swap for Muse Factory (CPU only: OpenCV YuNet + onnxruntime ArcFace / inswapper / GFPGAN).

A dumb, fast tool: the factory decides who is swapped, tracks faces across frames and smooths
landmarks. Pipeline follows FaceFusion (face_helper WARP_TEMPLATE_SET, face_swapper, face_enhancer).

GET /health -> {"ok": true, "swapper": "inswapper_128_int8", "embedder": "arcface_w600k_r50",
                "enhancer": "gfpgan_1.4" | null, "detector": "yunet_2023mar", "threads": 8,
                "licence": {model: text, ...}}
POST /embed {"images": [b64 jpg, ...]}
-> {"embedding": [512 floats] | null, "found": n}
    largest face per image; normalized ArcFace embeddings averaged, then normalized again.
POST /faces {"frames": [b64 jpg, ...], "min_face": 40, "emb": true}
-> {"frames": [{"w": 1920, "h": 1080, "faces": [{"box": [x, y, w, h], "kps": [[x, y] x5],
     "conf": 0.93, "emb": [512 floats, 5 decimals] | null}, ...]}, ...]}
    kps order (YuNet): eye on the image left, eye on the image right, nose, mouth left, mouth right.
    emb only for faces >= EMBED_MIN px ("emb": false skips ArcFace, ~0.1-0.25 s per face).
POST /swap {"frames": [b64 jpg, ...], "edits": [[{"kps": [[x, y] x5], "source": [512 floats]}, ...], ...],
            "enhance": false, "quality": 95, "boost": 1, "blur": 0.3, "padding": [0, 0, 0, 0]}
-> {"frames": [b64 jpg | null, ...]}
    edits[i] = faces to replace in frames[i] (kps from the caller, maybe smoothed: never re-detected);
    [] -> null (frame unchanged, nothing re-encoded). source = an /embed embedding.
    boost = FaceFusion pixel boost (1|2|4: the 128 px swapper runs on 128 x boost px tiles);
    blur/padding = feathered box mask (FaceFusion face_mask_blur / face_mask_padding, % per side).
    enhance = GFPGAN on each swapped face, blended 80 % with a feathered box mask (needs FACESWAP_ENHANCER).

Env: FACESWAP_MODEL (swapper, default inswapper_128_int8; inswapper_128 = fp32, ~3x slower),
FACESWAP_ENHANCER ("" = none, not loaded; gfpgan_1.4), FACESWAP_THREADS (intra-op, default min(8, cpus)),
FACESWAP_JOBS (requests computed at once, default 1, others wait), FACESWAP_MODELS (dir, /models). Bad input -> 400 {"error": ...}.
"""

from __future__ import annotations

import base64
import ctypes
import json
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import cv2
import numpy as np
import onnxruntime as ort

MODELS = os.environ.get("FACESWAP_MODELS", "/models")
SWAPPER = os.environ.get("FACESWAP_MODEL", "inswapper_128_int8")
ENHANCER = os.environ.get("FACESWAP_ENHANCER", "") or None
THREADS = int(os.environ.get("FACESWAP_THREADS") or min(8, os.cpu_count() or 4))  # 12-16 was slower
# requests running models at once: each GFPGAN pass holds ~0.3 GB of activations
BUSY = threading.BoundedSemaphore(int(os.environ.get("FACESWAP_JOBS") or 1))
PORT = 18640
MAX_BODY = 96 * 1024 * 1024
DETECT_SIDE = 640          # YuNet scans a copy this long (11 ms vs 140 ms at 1080p), finds ~40-450 px faces
REFINE_FACE = 160          # each found face is re-detected on a native crop where it is <= this many px
EMBED_MIN = 48             # /faces runs ArcFace only on faces at least this big
ENHANCE_BLEND = 0.8        # FaceFusion face_enhancer_blend default (80)

INSIGHTFACE = "non-commercial research only (insightface)"
LICENCE = {
    "inswapper_128": INSIGHTFACE,
    "inswapper_128_int8": INSIGHTFACE + "; int8 copy made at build time (quantize.py)",
    "arcface_w600k_r50": INSIGHTFACE + ", buffalo_l recognizer",
    "gfpgan_1.4": "Apache-2.0 (TencentARC/GFPGAN code); bundled StyleGAN2 ops under the NVIDIA "
                  "Source Code License and DFDNet parts under CC BY-NC-SA 4.0: non-commercial",
    "yunet_2023mar": "MIT (opencv_zoo)",
}
# Swappers: add a new entry (and its file in the Dockerfile) to offer another one.
SWAPPERS = {
    "inswapper_128": {"type": "inswapper", "template": "arcface_128", "size": 128, "emap": "inswapper_128"},
    "inswapper_128_int8": {"type": "inswapper", "template": "arcface_128", "size": 128, "emap": "inswapper_128"},
}
ENHANCERS = {"gfpgan_1.4": {"template": "ffhq_512", "size": 512}}

WARP_TEMPLATES = {  # FaceFusion face_helper.WARP_TEMPLATE_SET (fractions of the crop side)
    "arcface_112_v2": np.array([[0.34191607, 0.46157411], [0.65653393, 0.45983393], [0.50022500, 0.64050536],
                                [0.37097589, 0.82469196], [0.63151696, 0.82325089]]),
    "arcface_128": np.array([[0.36167656, 0.40387734], [0.63696719, 0.40235469], [0.50019687, 0.56044219],
                             [0.38710391, 0.72160547], [0.61507734, 0.72034453]]),
    "ffhq_512": np.array([[0.37691676, 0.46864664], [0.62285697, 0.46912813], [0.50123859, 0.61331904],
                          [0.39308822, 0.72541100], [0.61150205, 0.72490465]]),
}
try:  # give freed request buffers back to the OS (each request runs on a new thread)
    _trim = ctypes.CDLL("libc.so.6").malloc_trim
except (OSError, AttributeError):
    _trim = None
DTYPES = {"tensor(float)": np.float32, "tensor(float16)": np.float16, "tensor(double)": np.float64}


# ---------------------------------------------------------------- geometry (FaceFusion face_helper)

def warp(img: np.ndarray, kps: np.ndarray, template: str, size: int) -> tuple[np.ndarray, np.ndarray]:
    matrix = cv2.estimateAffinePartial2D(kps, WARP_TEMPLATES[template] * size,
                                         method=cv2.RANSAC, ransacReprojThreshold=100)[0]
    crop = cv2.warpAffine(img, matrix, (size, size), borderMode=cv2.BORDER_REPLICATE, flags=cv2.INTER_AREA)
    return crop, matrix


def box_mask(size: int, blur: float, padding: list[float]) -> np.ndarray:
    """FaceFusion create_box_mask: ones with a zeroed border (padding % per side), Gaussian-feathered."""
    amount = int(size * 0.5 * blur)
    area = max(amount // 2, 1)
    top, right, bottom, left = (max(area, int(size * p / 100)) for p in padding)
    mask = np.ones((size, size), np.float32)
    mask[:top, :] = 0
    mask[-bottom:, :] = 0
    mask[:, :left] = 0
    mask[:, -right:] = 0
    return cv2.GaussianBlur(mask, (0, 0), amount * 0.25) if amount > 0 else mask


def paste_back(frame: np.ndarray, crop: np.ndarray, mask: np.ndarray, matrix: np.ndarray) -> np.ndarray:
    """FaceFusion paste_back: inverse-warp crop + mask into their bounding box only."""
    h, w = frame.shape[:2]
    inverse = cv2.invertAffineTransform(matrix)
    ch, cw = crop.shape[:2]
    corners = np.array([[0, 0], [cw, 0], [cw, ch], [0, ch]], np.float64)
    pts = corners @ inverse[:, :2].T + inverse[:, 2]
    x1, y1 = np.clip(np.floor(pts.min(axis=0)).astype(int), 0, [w, h])
    x2, y2 = np.clip(np.ceil(pts.max(axis=0)).astype(int), 0, [w, h])
    if x2 <= x1 or y2 <= y1:
        return frame
    inverse[0, 2] -= x1
    inverse[1, 2] -= y1
    size = (int(x2 - x1), int(y2 - y1))
    alpha = cv2.warpAffine(mask, inverse, size).clip(0, 1)[..., None]
    face = cv2.warpAffine(crop, inverse, size, borderMode=cv2.BORDER_REPLICATE)
    out = frame.copy()
    region = out[y1:y2, x1:x2]
    out[y1:y2, x1:x2] = (region * (1 - alpha) + face * alpha).astype(frame.dtype)
    return out


# ---------------------------------------------------------------- models

def session(name: str) -> ort.InferenceSession:
    opts = ort.SessionOptions()
    opts.intra_op_num_threads = THREADS
    opts.inter_op_num_threads = 1
    opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
    # The arena keeps every peak buffer: with it the three models need ~2.3 GB, without ~1.2 GB, same speed.
    opts.enable_cpu_mem_arena = False
    opts.enable_mem_pattern = False
    return ort.InferenceSession(os.path.join(MODELS, name + ".onnx"), opts, providers=["CPUExecutionProvider"])


def run(sess: ort.InferenceSession, feeds: dict[str, np.ndarray]) -> np.ndarray:
    """InferenceSession.run is thread-safe; inputs cast to the declared type (fp16 models)."""
    typed = {i.name: feeds[i.name].astype(DTYPES.get(i.type, np.float32)) for i in sess.get_inputs() if i.name in feeds}
    return sess.run(None, typed)[0].astype(np.float32)


class Models:
    def __init__(self) -> None:
        if SWAPPER not in SWAPPERS:
            raise SystemExit(f"FACESWAP_MODEL={SWAPPER} unknown (have {', '.join(SWAPPERS)})")
        if ENHANCER and ENHANCER not in ENHANCERS:
            raise SystemExit(f"FACESWAP_ENHANCER={ENHANCER} unknown (have {', '.join(ENHANCERS)})")
        self.opts = SWAPPERS[SWAPPER]
        # Largest first: loading briefly holds the protobuf next to the weights (~2x the file).
        self.swapper = session(SWAPPER)
        self.enhancer = session(ENHANCER) if ENHANCER else None
        self.embedder = session("arcface_w600k_r50")
        self.emap = (np.load(os.path.join(MODELS, self.opts["emap"] + ".emap.npy"))
                     if self.opts["type"] == "inswapper" else None)
        self.swap_inputs = {i.name for i in self.swapper.get_inputs()}
        self.enhance_inputs = {i.name for i in self.enhancer.get_inputs()} if self.enhancer else set()

    def health(self) -> dict:
        names = ["yunet_2023mar", "arcface_w600k_r50", SWAPPER] + ([ENHANCER] if ENHANCER else [])
        return {"ok": True, "swapper": SWAPPER, "embedder": "arcface_w600k_r50", "enhancer": ENHANCER,
                "detector": "yunet_2023mar", "threads": THREADS, "licence": {n: LICENCE.get(n, "?") for n in names}}

    def embed(self, img: np.ndarray, kps: np.ndarray) -> np.ndarray:
        """FaceFusion calculate_face_embedding -> normalized 512-d ArcFace embedding."""
        crop, _ = warp(img, kps, "arcface_112_v2", 112)
        x = (crop / 127.5 - 1)[:, :, ::-1].transpose(2, 0, 1)[None]
        emb = run(self.embedder, {"input": x}).ravel()
        return emb / max(float(np.linalg.norm(emb)), 1e-9)

    def latent(self, source: np.ndarray) -> np.ndarray:
        """FaceFusion prepare_source_embedding (inswapper): emb @ emap / |emb| (weight 0.5 = no balance)."""
        source = source.reshape(1, -1).astype(np.float32)
        return (source @ self.emap) / max(float(np.linalg.norm(source)), 1e-9)

    def swap(self, frame: np.ndarray, kps: np.ndarray, latent: np.ndarray, boost: int,
             blur: float, padding: list[float]) -> np.ndarray:
        size = self.opts["size"]
        side = size * boost
        crop, matrix = warp(frame, kps, self.opts["template"], side)
        mask = box_mask(side, blur, padding)
        # FaceFusion implode_pixel_boost: boost x boost interleaved sub-images of `size` px each
        tiles = crop.reshape(size, boost, size, boost, 3).transpose(1, 3, 0, 2, 4).reshape(boost * boost, size, size, 3)
        outs = []
        for tile in tiles:
            x = (tile[:, :, ::-1] / 255.0).transpose(2, 0, 1)[None]
            y = run(self.swapper, {"source": latent, "target": x})[0].transpose(1, 2, 0)
            outs.append(y.clip(0, 1)[:, :, ::-1] * 255)
        swapped = np.stack(outs).reshape(boost, boost, size, size, 3).transpose(2, 0, 3, 1, 4).reshape(side, side, 3)
        return paste_back(frame, swapped.astype(np.float32), mask, matrix)

    def enhance(self, frame: np.ndarray, kps: np.ndarray, blur: float) -> np.ndarray:
        opts = ENHANCERS[ENHANCER]
        crop, matrix = warp(frame, kps, opts["template"], opts["size"])
        mask = box_mask(opts["size"], blur, [0, 0, 0, 0])
        x = ((crop[:, :, ::-1] / 255.0 - 0.5) / 0.5).transpose(2, 0, 1)[None]
        feeds = {"input": x}
        if "weight" in self.enhance_inputs:
            feeds["weight"] = np.array([1.0])
        y = run(self.enhancer, feeds)[0].clip(-1, 1)
        y = (((y + 1) / 2).transpose(1, 2, 0) * 255.0).round().astype(np.uint8)[:, :, ::-1]
        pasted = paste_back(frame, y, mask, matrix)
        return cv2.addWeighted(frame, 1 - ENHANCE_BLEND, pasted, ENHANCE_BLEND, 0)


# ---------------------------------------------------------------- detection (same trick as faceqc)

_local = threading.local()


def detector() -> cv2.FaceDetectorYN:
    """One YuNet per thread (OpenCV DNN objects are not thread-safe)."""
    if not hasattr(_local, "det"):
        _local.det = cv2.FaceDetectorYN.create(os.path.join(MODELS, "face_detection_yunet_2023mar.onnx"),
                                               "", (320, 320), 0.8, 0.3, 50)
    return _local.det


def _yunet(src: np.ndarray) -> np.ndarray:
    det = detector()
    det.setInputSize((src.shape[1], src.shape[0]))
    found = det.detect(src)[1]
    return found.copy() if found is not None else np.zeros((0, 15), np.float32)


def _scan(img: np.ndarray) -> np.ndarray:
    """Coarse YuNet rows (x, y, w, h, 5 x kps, conf) in original coordinates: the DETECT_SIDE copy,
    then a padded copy (a face filling the frame), then the full image (faces too small for the copy)."""
    h, w = img.shape[:2]
    scale = min(1.0, DETECT_SIDE / max(h, w))
    small = img if scale == 1.0 else cv2.resize(img, (round(w * scale), round(h * scale)),
                                                interpolation=cv2.INTER_AREA)
    pad = int(max(small.shape[:2]) * 0.35)
    padded = cv2.copyMakeBorder(small, pad, pad, pad, pad, cv2.BORDER_CONSTANT, value=(128, 128, 128))
    tries = [(small, scale, 0), (padded, scale, pad)] + ([(img, 1.0, 0)] if scale < 1.0 else [])
    for src, k, off in tries:
        rows = _yunet(src)
        if len(rows):
            rows[:, 0:2] -= off
            rows[:, 4:14] -= off
            rows[:, :14] /= k
            return rows
    return rows


def _refine(img: np.ndarray, row: np.ndarray) -> np.ndarray:
    """Coarse landmarks are only DETECT_SIDE-pixel accurate (3 px at 1080p): re-detect on a native crop
    (2x the box, shrunk so the face is <= REFINE_FACE px) and keep the face nearest its centre."""
    x, y, fw, fh = (float(v) for v in row[:4])
    size = max(fw, fh)
    cx, cy = x + fw / 2, y + fh / 2
    x0, y0 = int(max(cx - size, 0)), int(max(cy - size, 0))
    x1, y1 = int(min(cx + size, img.shape[1])), int(min(cy + size, img.shape[0]))
    if x1 - x0 < 16 or y1 - y0 < 16:
        return row
    k = min(1.0, REFINE_FACE / size)
    crop = img[y0:y1, x0:x1]
    if k < 1.0:
        crop = cv2.resize(crop, (max(1, round((x1 - x0) * k)), max(1, round((y1 - y0) * k))),
                          interpolation=cv2.INTER_AREA)
    found = _yunet(crop)
    if not len(found):
        return row
    found[:, 0:2] = found[:, 0:2] / k + [x0, y0]
    found[:, 2:4] /= k
    found[:, 4:14] = found[:, 4:14] / k + np.tile([x0, y0], 5)
    dist = np.hypot(found[:, 0] + found[:, 2] / 2 - cx, found[:, 1] + found[:, 3] / 2 - cy)
    best = int(np.argmin(dist))
    return found[best] if dist[best] < 0.3 * size else row


def detect(img: np.ndarray, min_face: int) -> list[dict]:
    """Faces >= min_face px in original coordinates (box, 5 landmarks, confidence)."""
    faces = []
    for row in _scan(img):
        if min(float(row[2]), float(row[3])) < min_face:
            continue
        row = _refine(img, row)
        faces.append({"box": [float(v) for v in row[:4]], "kps": row[4:14].reshape(5, 2).astype(np.float32),
                      "conf": float(row[14])})
    return faces


# ---------------------------------------------------------------- endpoints

def _image(b64: str) -> np.ndarray:
    try:
        img = cv2.imdecode(np.frombuffer(base64.b64decode(b64), np.uint8), cv2.IMREAD_COLOR)
    except (ValueError, TypeError):
        img = None
    if img is None:
        raise ValueError("bad image")
    return img


def _kps(value) -> np.ndarray:
    kps = np.asarray(value, np.float32)
    if kps.shape != (5, 2) or not np.isfinite(kps).all():
        raise ValueError("kps must be 5 [x, y] pairs")
    return kps


def _source(value) -> np.ndarray:
    emb = np.asarray(value, np.float32).ravel()
    if emb.shape != (512,) or not np.isfinite(emb).all() or not np.linalg.norm(emb) > 0:
        raise ValueError("source must be 512 finite floats")
    return emb


def embed(m: Models, body: dict) -> dict:
    embs = []
    for b64 in body.get("images") or []:
        img = _image(b64)
        faces = detect(img, 40)
        if faces:
            face = max(faces, key=lambda f: f["box"][2] * f["box"][3])
            embs.append(m.embed(img, face["kps"]))
    if not embs:
        return {"embedding": None, "found": 0}
    mean = np.mean(embs, axis=0)
    mean /= max(float(np.linalg.norm(mean)), 1e-9)
    return {"embedding": [round(float(v), 6) for v in mean], "found": len(embs)}


def faces(m: Models, body: dict) -> dict:
    min_face = int(body.get("min_face") or 40)
    want_emb = bool(body.get("emb", True))
    out = []
    for b64 in body.get("frames") or []:
        img = _image(b64)
        found = []
        for f in detect(img, min_face):
            emb = m.embed(img, f["kps"]) if want_emb and min(f["box"][2], f["box"][3]) >= EMBED_MIN else None
            found.append({"box": [round(v, 1) for v in f["box"]],
                          "kps": [[round(float(x), 2), round(float(y), 2)] for x, y in f["kps"]],
                          "conf": round(f["conf"], 3),
                          "emb": None if emb is None else [round(float(v), 5) for v in emb]})
        out.append({"w": img.shape[1], "h": img.shape[0], "faces": found})
    return {"frames": out}


def swap(m: Models, body: dict) -> dict:
    frames = body.get("frames") or []
    edits = body.get("edits") or []
    if len(edits) != len(frames):
        raise ValueError("edits must have one list per frame")
    enhance = bool(body.get("enhance", False))
    if enhance and m.enhancer is None:
        raise ValueError("enhance requested but FACESWAP_ENHANCER is off")
    quality = min(100, max(50, int(body.get("quality") or 95)))
    boost = int(body.get("boost") or 1)
    if boost not in (1, 2, 4):
        raise ValueError("boost must be 1, 2 or 4")
    blur = min(1.0, max(0.0, float(body.get("blur", 0.3))))
    padding = [float(p) for p in body.get("padding") or [0, 0, 0, 0]]
    if len(padding) != 4:
        raise ValueError("padding must be [top, right, bottom, left]")
    # validate everything before any work
    jobs = [[(_kps(e.get("kps")), _source(e.get("source"))) for e in frame_edits or []] for frame_edits in edits]
    latents: dict[bytes, np.ndarray] = {}
    out: list[str | None] = []
    for b64, job in zip(frames, jobs):
        if not job:
            out.append(None)
            continue
        img = _image(b64)
        for kps, source in job:  # swap every face first, then enhance (FaceFusion processor order)
            key = source.tobytes()
            if key not in latents:
                latents[key] = m.latent(source)
            img = m.swap(img, kps, latents[key], boost, blur, padding)
        if enhance:
            for kps, _ in job:
                img = m.enhance(img, kps, blur)
        ok, jpg = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, quality])
        out.append(base64.b64encode(jpg.tobytes()).decode() if ok else None)
    return {"frames": out}


ROUTES = {"/embed": embed, "/faces": faces, "/swap": swap}


class Handler(BaseHTTPRequestHandler):
    models: Models

    def _send(self, code: int, data: dict) -> None:
        raw = json.dumps(data).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self) -> None:  # noqa: N802
        self._send(200, self.models.health()) if self.path == "/health" else self._send(404, {"error": "not found"})

    def do_POST(self) -> None:  # noqa: N802
        route = ROUTES.get(self.path)
        if route is None:
            self._send(404, {"error": "not found"})
            return
        length = int(self.headers.get("Content-Length") or 0)
        if not 0 < length <= MAX_BODY:
            self._send(413 if length else 400, {"error": "body too large" if length else "empty body"})
            return
        try:
            body = json.loads(self.rfile.read(length))
            if not isinstance(body, dict):
                raise ValueError("body must be a JSON object")
            with BUSY:
                result = route(self.models, body)
        except Exception as exc:  # report, never crash the server
            self._send(400, {"error": str(exc)[:300]})
            return
        finally:
            body = None
            if _trim:
                _trim(0)
        self._send(200, result)

    def log_message(self, *_args) -> None:
        pass


if __name__ == "__main__":
    Handler.models = Models()
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
