# Face swap for Muse Factory (CPU only, onnxruntime): YuNet detector (opencv_zoo, MIT) + ArcFace
# w600k_r50 embedder + inswapper_128 swapper (insightface, non-commercial research only) + optional
# GFPGAN 1.4 enhancer (Apache-2.0 code, third-party parts non-commercial). ONNX files from the
# FaceFusion mirror on HuggingFace (facefusion/models-3.0.0), checked by exact size.
#
# FACESWAP_SWAPPERS / FACESWAP_ENHANCERS = which files to bake in (space separated, "" = none);
# FACESWAP_MODEL / FACESWAP_ENHANCER (runtime env) pick one of them.
# Swapper speed per face on an i5-12500H (8 threads, busy host): fp32 ~2.0 s, the int8 copy made by
# quantize.py ~0.7 s (AVX-VNNI), same identity; fp16 was slower than fp32 on CPU, so it is not shipped.
# GFPGAN is baked in but only loaded when FACESWAP_ENHANCER=gfpgan_1.4 (+~0.6 GB peak).

# Stage 1: download + pull inswapper's emap matrix (last ONNX initializer) out with the onnx package,
# which the runtime image does not need.
FROM python:3.11-slim AS models
ARG FACESWAP_SWAPPERS="inswapper_128"
ARG FACESWAP_ENHANCERS="gfpgan_1.4"
RUN pip install --no-cache-dir "onnx==1.17.0" "numpy==1.26.4"
RUN FACESWAP_SWAPPERS="$FACESWAP_SWAPPERS" FACESWAP_ENHANCERS="$FACESWAP_ENHANCERS" python - <<'EOF'
import os, urllib.request
import numpy as np, onnx
from onnx import numpy_helper
os.makedirs("/models", exist_ok=True)
SIZES = {   # exact byte sizes of the mirror files (a wrong size = LFS pointer or truncated download)
    "inswapper_128.onnx": 555303150,
    "arcface_w600k_r50.onnx": 174388474, "gfpgan_1.4.onnx": 340299087,
}
HF = "https://huggingface.co/facefusion/models-3.0.0/resolve/main/"
ZOO = "https://github.com/opencv/opencv_zoo/raw/main/models/face_detection_yunet/"
swappers = os.environ["FACESWAP_SWAPPERS"].split()
names = ["arcface_w600k_r50"] + swappers + os.environ["FACESWAP_ENHANCERS"].split()
for name in names:
    dest = f"/models/{name}.onnx"
    urllib.request.urlretrieve(HF + name + ".onnx", dest)
    assert os.path.getsize(dest) == SIZES[name + ".onnx"], f"{dest}: {os.path.getsize(dest)} bytes"
dest = "/models/face_detection_yunet_2023mar.onnx"
urllib.request.urlretrieve(ZOO + "face_detection_yunet_2023mar.onnx", dest)
assert os.path.getsize(dest) > 100_000, f"{dest} looks like a Git LFS pointer, not a model"
for name in swappers:
    if name.startswith("inswapper"):   # FaceFusion: get_static_model_initializer = graph.initializer[-1]
        emap = numpy_helper.to_array(onnx.load(f"/models/{name}.onnx").graph.initializer[-1])
        assert emap.shape == (512, 512), emap.shape
        np.save(f"/models/{name}.emap.npy", emap.astype(np.float32))
EOF

FROM python:3.11-slim AS runtime
RUN pip install --no-cache-dir "numpy==1.26.4" "opencv-python-headless==4.10.0.84" "onnxruntime==1.20.1"

# Stage 2: int8 swapper (static QDQ quantization, calibrated on public sample photos).
FROM runtime AS quant
RUN pip install --no-cache-dir "onnx==1.17.0"
COPY --from=models /models /models
COPY quantize.py /build/quantize.py
RUN python /build/quantize.py /models

FROM runtime
COPY --from=quant /models /models
COPY server.py /app/server.py
ENV FACESWAP_MODEL=inswapper_128_int8 FACESWAP_ENHANCER=
# one malloc arena per request thread would keep ~300 MB of freed buffers resident
ENV MALLOC_ARENA_MAX=2
EXPOSE 18640
CMD ["python", "/app/server.py"]
