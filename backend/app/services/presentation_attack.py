"""Presentation-attack (spoof / replay) indicators for a burst of webcam frames.

Heuristics only - complements, never replaces, the existing blink/motion
liveness and the MediaPipe challenge-response. Each indicator is independent
so that one noisy signal cannot decide the outcome alone:

  * screen_moire        periodic high-frequency energy in the FFT of the face
                        region (pixel-grid / moire of a phone or monitor)
  * static_frames       near-identical frames (a printed photo or frozen
                        video has no micro-motion)
  * flat_texture        very low local-binary-pattern diversity (print/screen
                        surfaces lack skin micro-texture)
  * replay_banding      low colour entropy + narrow dynamic range typical of
                        re-captured, re-compressed video
  * uniform_sharpness   every frame has identical sharpness (a looped clip is
                        replayed at constant focus)

Output `pad_score` is 0-100 where HIGHER = MORE SUSPICIOUS, with the list of
fired indicators. It is an uncalibrated heuristic: use it to trigger
re-verification, never as sole grounds to reject. Real anti-spoof deployments
should add a trained PAD model (e.g. Silent-Face-Anti-Spoofing) and be
evaluated per ISO/IEC 30107-3 (APCER/BPCER) on representative attacks.
"""
import cv2
import numpy as np

# indicator -> points toward pad_score
POINTS = {"screen_moire": 30, "static_frames": 30, "flat_texture": 20, "replay_banding": 10, "uniform_sharpness": 10}


def _decode(b: bytes):
    img = cv2.imdecode(np.frombuffer(b, np.uint8), cv2.IMREAD_COLOR)
    return img


def _moire_ratio(gray: np.ndarray) -> float:
    g = cv2.resize(gray, (128, 128)).astype(np.float32)
    g -= g.mean()
    f = np.abs(np.fft.fftshift(np.fft.fft2(g * np.outer(np.hanning(128), np.hanning(128)))))
    yy, xx = np.indices(f.shape)
    r = np.hypot(yy - 64, xx - 64)
    hi = f[(r > 30) & (r < 62)]
    lo_mean = f[(r > 4) & (r <= 30)].mean() + 1e-6
    return float(hi.max() / lo_mean)  # sharp isolated high-frequency peaks => grid


def _lbp_diversity(gray: np.ndarray) -> float:
    g = cv2.resize(gray, (96, 96))
    c = g[1:-1, 1:-1]
    code = np.zeros_like(c, dtype=np.uint8)
    for i, (dy, dx) in enumerate([(-1, -1), (-1, 0), (-1, 1), (0, 1), (1, 1), (1, 0), (1, -1), (0, -1)]):
        nb = g[1 + dy:95 + dy, 1 + dx:95 + dx]
        code |= ((nb >= c).astype(np.uint8) << i)
    hist = np.bincount(code.ravel(), minlength=256).astype(np.float64)
    p = hist / hist.sum()
    p = p[p > 0]
    return float(-(p * np.log2(p)).sum())  # entropy, bits (max 8)


def analyze_presentation_attack(frames_bytes: list[bytes]) -> dict:
    frames = [f for f in (_decode(b) for b in frames_bytes) if f is not None]
    if len(frames) < 1:
        return {"pad_score": 0.0, "indicators": [], "evaluated": False, "note": "no decodable frames"}

    grays = [cv2.cvtColor(f, cv2.COLOR_BGR2GRAY) for f in frames]
    fired: list[str] = []

    mid = grays[len(grays) // 2]
    if _moire_ratio(mid) > 38.0:
        fired.append("screen_moire")

    if len(grays) >= 3:
        small = [cv2.resize(g, (64, 64)).astype(np.float32) for g in grays]
        diffs = [float(np.mean(np.abs(small[i + 1] - small[i]))) for i in range(len(small) - 1)]
        if max(diffs) < 0.6:  # effectively identical frames
            fired.append("static_frames")
        sharp = [float(cv2.Laplacian(g, cv2.CV_64F).var()) for g in grays]
        if np.mean(sharp) > 1 and (np.std(sharp) / np.mean(sharp)) < 0.005:
            fired.append("uniform_sharpness")

    if _lbp_diversity(mid) < 4.2:
        fired.append("flat_texture")

    hsv = cv2.cvtColor(frames[len(frames) // 2], cv2.COLOR_BGR2HSV)
    hist = cv2.calcHist([hsv], [0, 1], None, [32, 32], [0, 180, 0, 256]).ravel()
    p = hist / hist.sum()
    ent = float(-(p[p > 0] * np.log2(p[p > 0])).sum())
    if ent < 3.0:
        fired.append("replay_banding")

    score = float(min(100, sum(POINTS[k] for k in fired)))
    return {"pad_score": score, "indicators": fired, "evaluated": True,
            "note": "Heuristic indicators; uncalibrated - use to trigger re-verification only."}
