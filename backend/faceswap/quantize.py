"""Build step: int8 (QDQ, per-channel Conv) copy of inswapper_128 for CPUs with AVX-VNNI/AVX2.

Measured on an i5-12500H: ~3x faster than fp32 (0.7 s vs 2.0 s per face under load), swapped face
ArcFace similarity to the source 0.82 vs 0.85, PSNR 32 dB against the fp32 output.
Activation ranges come from public sample photos (insightface t1.jpg, OpenCV lena/messi5): aligned
128 px face crops with flips and brightness changes, each paired with another face's latent.
Usage: python quantize.py /models   (needs onnx + onnxruntime + opencv; writes inswapper_128_int8.onnx)
"""

from __future__ import annotations

import os
import sys
import urllib.request

import cv2
import numpy as np
import onnxruntime as ort
from onnxruntime.quantization import (CalibrationDataReader, CalibrationMethod, QuantFormat, QuantType,
                                      quantize_static)

PHOTOS = [
    "https://raw.githubusercontent.com/deepinsight/insightface/master/python-package/insightface/data/images/t1.jpg",
    "https://raw.githubusercontent.com/opencv/opencv/4.x/samples/data/lena.jpg",
    "https://raw.githubusercontent.com/opencv/opencv/4.x/samples/data/messi5.jpg",
]
ARCFACE_112_V2 = np.array([[0.34191607, 0.46157411], [0.65653393, 0.45983393], [0.50022500, 0.64050536],
                           [0.37097589, 0.82469196], [0.63151696, 0.82325089]])
ARCFACE_128 = np.array([[0.36167656, 0.40387734], [0.63696719, 0.40235469], [0.50019687, 0.56044219],
                        [0.38710391, 0.72160547], [0.61507734, 0.72034453]])


def warp(img: np.ndarray, kps: np.ndarray, template: np.ndarray, size: int) -> np.ndarray:
    matrix = cv2.estimateAffinePartial2D(kps, template * size, method=cv2.RANSAC, ransacReprojThreshold=100)[0]
    return cv2.warpAffine(img, matrix, (size, size), borderMode=cv2.BORDER_REPLICATE, flags=cv2.INTER_AREA)


def main(models: str) -> None:
    det = cv2.FaceDetectorYN.create(os.path.join(models, "face_detection_yunet_2023mar.onnx"), "", (320, 320), 0.8, 0.3, 50)
    arcface = ort.InferenceSession(os.path.join(models, "arcface_w600k_r50.onnx"), providers=["CPUExecutionProvider"])
    emap = np.load(os.path.join(models, "inswapper_128.emap.npy"))
    targets, latents = [], []
    for url in PHOTOS:
        img = cv2.imdecode(np.frombuffer(urllib.request.urlopen(url, timeout=60).read(), np.uint8), cv2.IMREAD_COLOR)
        det.setInputSize((img.shape[1], img.shape[0]))
        found = det.detect(img)[1]
        for f in found if found is not None else []:
            if min(f[2], f[3]) < 30:
                continue
            kps = f[4:14].reshape(5, 2).astype(np.float32)
            crop112 = warp(img, kps, ARCFACE_112_V2, 112)
            emb = arcface.run(None, {"input": (crop112 / 127.5 - 1)[:, :, ::-1].transpose(2, 0, 1)[None].astype(np.float32)})[0]
            emb = emb.reshape(1, -1) / np.linalg.norm(emb)
            latents.append((emb @ emap).astype(np.float32))
            crop = warp(img, kps, ARCFACE_128, 128).astype(np.float32)
            for variant in (crop, crop[:, ::-1], np.clip(crop * 0.7, 0, 255), np.clip(crop * 1.25 + 10, 0, 255)):
                targets.append((variant[:, :, ::-1] / 255.0).transpose(2, 0, 1)[None].astype(np.float32))
    assert len(latents) >= 4, f"only {len(latents)} calibration faces"
    feeds = [{"target": t, "source": latents[(i // 4 + 1 + i % 3) % len(latents)]} for i, t in enumerate(targets)]
    print(f"calibrating on {len(latents)} faces, {len(feeds)} samples", flush=True)

    class Reader(CalibrationDataReader):
        def __init__(self) -> None:
            self.it = iter(feeds)

        def get_next(self) -> dict | None:
            return next(self.it, None)

    out = os.path.join(models, "inswapper_128_int8.onnx")
    quantize_static(os.path.join(models, "inswapper_128.onnx"), out, Reader(), quant_format=QuantFormat.QDQ,
                    per_channel=True, weight_type=QuantType.QInt8, activation_type=QuantType.QUInt8,
                    op_types_to_quantize=["Conv"], calibrate_method=CalibrationMethod.MinMax,
                    extra_options={"CalibMovingAverage": True})
    assert os.path.getsize(out) > 100_000_000, os.path.getsize(out)


if __name__ == "__main__":
    main(sys.argv[1])
