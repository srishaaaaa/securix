# Image for the SECURIX backend (works on Render or any Docker host).
# Python 3.12 because mediapipe doesn't support 3.13+.
FROM python:3.12-slim

# tesseract-ocr: needed by pytesseract (OCR)
# libzbar0:      needed by pyzbar (Aadhaar QR decoding)
# libgl1, libglib2.0-0: needed by the OpenCV build that mediapipe pulls in
RUN apt-get update && apt-get install -y --no-install-recommends \
        tesseract-ocr \
        libzbar0 \
        libgl1 \
        libglib2.0-0 \
    && rm -rf /var/lib/apt/lists/*

# glibc allocator tuning for a 512 MB instance: cap per-thread arenas (image
# endpoints run in worker threads) and hand large freed buffers straight
# back to the OS instead of keeping them cached after each document scan.
ENV MALLOC_ARENA_MAX=2 \
    MALLOC_MMAP_THRESHOLD_=131072 \
    MALLOC_TRIM_THRESHOLD_=131072

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .
# Face-matching models (YuNet detector + SFace recogniser, ~39 MB, Apache-2.0 from opencv_zoo).
# Without them the service falls back to the much weaker ORB matcher.
RUN mkdir -p models \
 && python -c "import urllib.request as u; b='https://github.com/opencv/opencv_zoo/raw/main/models/'; \
u.urlretrieve(b+'face_detection_yunet/face_detection_yunet_2023mar.onnx','models/yunet.onnx'); \
u.urlretrieve(b+'face_recognition_sface/face_recognition_sface_2021dec.onnx','models/sface.onnx')" \
 || echo "model download failed - ORB fallback will be used"
RUN mkdir -p uploads \
 && useradd --create-home --uid 10001 securix \
 && chown -R securix:securix /app
USER securix
ENV SECURIX_ENV=production

# Render sets $PORT; default to 8000 for local `docker run`.
# Production: run `alembic upgrade head` as a release step; secrets come from the environment / KMS.
# upgrade_v1_db.py is idempotent: creates missing tables / adds missing columns on a
# fresh or an older database before the API starts.
CMD ["sh", "-c", "python scripts/upgrade_v1_db.py && uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000}"]
