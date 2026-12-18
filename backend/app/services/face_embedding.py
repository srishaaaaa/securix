"""Embedding-based face matching (OpenCV YuNet detector + SFace recogniser).

SFace maps an aligned face to a 128-d embedding; two faces are the same
person when cosine similarity >= 0.363 (the operating point published with
the model, ~99.4% accuracy on LFW at that threshold). We map cosine to a
0-100 score with a sigmoid centred on that threshold so the existing
thresholds in the KYC flow keep their meaning.

If the model files are missing, `available()` is False and callers fall
back to the legacy ORB matcher; `METHOD` tells which one produced a score.
"""
import math
import os
import threading
from typing import Optional

import cv2
import numpy as np

MODEL_DIR = os.path.join(os.path.dirname(__file__), "..", "..", "models")
DET_PATH = os.path.abspath(os.path.join(MODEL_DIR, "yunet.onnx"))
REC_PATH = os.path.abspath(os.path.join(MODEL_DIR, "sface.onnx"))
COSINE_THRESHOLD = 0.363
METHOD = "sface-embedding"

_lock = threading.Lock()   # cv2 DNN objects are not thread-safe
_det = None
_rec = None
_failed = False
_MAX_SIDE = 1280


def available() -> bool:
    global _det, _rec, _failed
    if _failed:
        return False
    if _det is not None:
        return True
    if not (hasattr(cv2, "FaceDetectorYN") and os.path.exists(DET_PATH) and os.path.exists(REC_PATH)):
        _failed = True
        return False
    try:
        _det = cv2.FaceDetectorYN.create(DET_PATH, "", (320, 320), 0.7, 0.3, 5000)
        _rec = cv2.FaceRecognizerSF.create(REC_PATH, "")
        return True
    except Exception:
        _failed = True
        return False


def _decode(data) -> Optional[np.ndarray]:
    if isinstance(data, np.ndarray):
        return data
    return cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)


def embed(image) -> Optional[np.ndarray]:
    """Embedding of the largest face in an image (bytes or BGR array)."""
    if not available():
        return None
    img = _decode(image)
    if img is None or img.size == 0:
        return None
    h, w = img.shape[:2]
    scale = min(1.0, _MAX_SIDE / max(h, w))
    if scale < 1.0:
        img = cv2.resize(img, (int(w * scale), int(h * scale)))
        h, w = img.shape[:2]
    with _lock:
        _det.setInputSize((w, h))
        _, faces = _det.detect(img)
        if faces is None or len(faces) == 0:
            return None
        face = max(faces, key=lambda f: f[2] * f[3])
        aligned = _rec.alignCrop(img, face)
        return _rec.feature(aligned).copy()


def cosine(a: np.ndarray, b: np.ndarray) -> float:
    a = a.flatten(); b = b.flatten()
    d = float(np.linalg.norm(a) * np.linalg.norm(b))
    return float(a @ b / d) if d else 0.0


def cosine_to_score(c: float) -> float:
    return round(100.0 / (1.0 + math.exp(-(c - COSINE_THRESHOLD) * 12.0)), 1)


def match_score(emb_a: Optional[np.ndarray], emb_b: Optional[np.ndarray]) -> Optional[float]:
    if emb_a is None or emb_b is None:
        return None
    return cosine_to_score(cosine(emb_a, emb_b))


def best_match(frames: list, doc_emb: Optional[np.ndarray]) -> Optional[float]:
    """Median-of-frames score (robust to one bad/blurry frame, not gameable by one lucky one)."""
    if doc_emb is None:
        return None
    scores = [s for s in (match_score(embed(f), doc_emb) for f in frames[:5]) if s is not None]
    if not scores:
        return None
    return float(np.median(scores))
