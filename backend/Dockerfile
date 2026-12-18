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
RUN mkdir -p uploads \
 && useradd --create-home --uid 10001 securix \
 && chown -R securix:securix /app
USER securix
ENV SECURIX_ENV=production

# Render sets $PORT; default to 8000 for local `docker run`.
# Production: run `alembic upgrade head` as a release step; secrets come from the environment / KMS.
CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000}"]
