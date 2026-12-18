"""Benchmark the face matcher on LFW (pairs.txt, 10 folds, 6000 pairs).
Usage: python scripts/eval_face_lfw.py <lfw_home_dir> [max_pairs]"""
import json, os, sys, time
import cv2, numpy as np
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from app.services import face_embedding as fe, face as legacy

home = sys.argv[1]; limit = int(sys.argv[2]) if len(sys.argv) > 2 else 10**9
root = os.path.join(home, "lfw_funneled")
lines = open(os.path.join(home, "pairs.txt")).read().split("\n")[1:]
pairs = []
for l in lines:
    p = l.split()
    if len(p) == 3: pairs.append((f"{p[0]}/{p[0]}_{int(p[1]):04d}.jpg", f"{p[0]}/{p[0]}_{int(p[2]):04d}.jpg", 1))
    elif len(p) == 4: pairs.append((f"{p[0]}/{p[0]}_{int(p[1]):04d}.jpg", f"{p[2]}/{p[2]}_{int(p[3]):04d}.jpg", 0))
# interleave so a limited run keeps both classes
same = [x for x in pairs if x[2]]; diff = [x for x in pairs if not x[2]]
pairs = [x for t in zip(same, diff) for x in t][:limit]
cache = {}
def emb(rel):
    if rel not in cache:
        cache[rel] = fe.embed(open(os.path.join(root, rel), "rb").read())
    return cache[rel]
def orb(rel_a, rel_b):
    ca = legacy.detect_face(open(os.path.join(root, rel_a), "rb").read())[1]
    cb = legacy.detect_face(open(os.path.join(root, rel_b), "rb").read())[1]
    return legacy.face_similarity(ca, cb) if ca is not None and cb is not None else None
res = {"sface": [], "orb": []}
t = time.time()
for a, b, y in pairs:
    ea, eb = emb(a), emb(b)
    res["sface"].append((None if ea is None or eb is None else fe.cosine(ea, eb), y))
    res["orb"].append((orb(a, b), y))
def stats(rows, thr, name):
    ok = [(s, y) for s, y in rows if s is not None]
    nf = len(rows) - len(ok)
    pred = [(s >= thr, y) for s, y in ok]
    # no-face pairs are treated as a rejection (fail-safe)
    tp = sum(p and y for p, y in pred); fp = sum(p and not y for p, y in pred)
    tn = sum((not p) and not y for p, y in pred); fn = sum((not p) and y for p, y in pred)
    pos = sum(y for _, y in rows); neg = len(rows) - pos
    fn += sum(1 for s, y in rows if s is None and y); tn += sum(1 for s, y in rows if s is None and not y)
    return {"method": name, "pairs": len(rows), "no_face_pairs": nf, "threshold": thr,
            "accuracy": round((tp + tn) / len(rows), 4), "FAR": round(fp / max(neg, 1), 4), "FRR": round(fn / max(pos, 1), 4)}
out = [stats(res["sface"], fe.COSINE_THRESHOLD, "sface (cosine)")]
# orb scores are 0-100; use the KYC match threshold of 60
out.append(stats(res["orb"], 60.0, "orb (legacy)"))
print(json.dumps(out, indent=1), f"\n{time.time()-t:.0f}s")
json.dump(out, open(os.path.join(os.path.dirname(__file__), "..", "..", "docs", "face_eval.json"), "w"), indent=1)
