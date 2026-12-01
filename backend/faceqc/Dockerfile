# Face likeness scorer for Muse Factory: CPU-only OpenCV (YuNet detector + SFace recognizer,
# models from github.com/opencv/opencv_zoo; YuNet MIT, SFace Apache-2.0).
FROM python:3.11-slim
RUN pip install --no-cache-dir "opencv-python-headless==4.10.0.84" \
 && python - <<'EOF'
import os, urllib.request
os.makedirs("/models", exist_ok=True)
base = "https://github.com/opencv/opencv_zoo/raw/main/models/"
for path in ("face_detection_yunet/face_detection_yunet_2023mar.onnx",
             "face_recognition_sface/face_recognition_sface_2021dec.onnx"):
    dest = "/models/" + path.split("/")[-1]
    urllib.request.urlretrieve(base + path, dest)
    assert os.path.getsize(dest) > 100_000, f"{dest} looks like a Git LFS pointer, not a model"
EOF
COPY server.py /app/server.py
EXPOSE 18630
CMD ["python", "/app/server.py"]
