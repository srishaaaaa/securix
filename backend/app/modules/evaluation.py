"""Measured evaluation of the detection stack on SYNTHETIC labelled data.

Run:  python -m app.modules.evaluation            (writes docs/EVALUATION.md)

Reports precision / recall / FPR / FNR for the transaction engine at two
operating points, per-scenario recall, how many fraudulent payments occur before
the first alert in an incident, p50/p95 scoring latency, and mule-detection
precision/recall. Training uses seed=1 legit data; evaluation uses seed=7 (unseen).
These numbers show the pipeline behaves as designed - they are NOT predictions of
real-world performance. Re-run on the bank's anonymised, labelled history before
setting production thresholds.
"""
from __future__ import annotations

import json
import os
import statistics
import time
from collections import defaultdict

import numpy as np

from . import mules, risk_engine as engine, synthetic


def evaluate(seed: int = 7, n_customers: int = 120, days: int = 60) -> dict:
    events = synthetic.generate_events(seed=seed, n_customers=n_customers, days=days)
    rows = list(synthetic.replay(events))
    model = engine.get_model()
    X = np.array([engine.features(t, c) for t, c, _, _ in rows])
    ml = model.score_batch(X)
    results = [engine.assess(t, c, ml_score=float(m)) for (t, c, _, _), m in zip(rows, ml)]

    def metrics(flag):
        tp = fp = tn = fn = 0
        for (t, c, label, scen), r in zip(rows, results):
            if label not in ("fraud", "legit"):
                continue
            f = flag(r)
            if label == "fraud":
                tp, fn = tp + f, fn + (not f)
            else:
                fp, tn = fp + f, tn + (not f)
        prec = tp / (tp + fp) if tp + fp else 0.0
        rec = tp / (tp + fn) if tp + fn else 0.0
        return {"tp": tp, "fp": fp, "tn": tn, "fn": fn, "precision": round(prec, 3), "recall": round(rec, 3),
                "false_positive_rate": round(fp / (fp + tn), 4) if fp + tn else 0.0,
                "false_negative_rate": round(fn / (tp + fn), 3) if tp + fn else 0.0}

    op_alert = metrics(lambda r: r["band"] in ("medium", "high"))
    op_hold = metrics(lambda r: r["band"] == "high")

    per_scen = defaultdict(lambda: {"n": 0, "alerted": 0, "held": 0})
    for (t, c, label, scen), r in zip(rows, results):
        if label == "fraud":
            d = per_scen[scen]; d["n"] += 1; d["alerted"] += r["band"] != "low"; d["held"] += r["band"] == "high"
    per_scenario = {k: {**v, "recall_alert": round(v["alerted"] / v["n"], 3), "recall_hold": round(v["held"] / v["n"], 3)} for k, v in per_scen.items()}
    hard_neg = defaultdict(lambda: {"n": 0, "alerted": 0, "held": 0})
    for (t, c, label, scen), r in zip(rows, results):
        if label == "legit" and scen.startswith("hn_"):
            d = hard_neg[scen]; d["n"] += 1; d["alerted"] += r["band"] != "low"; d["held"] += r["band"] == "high"

    # detection latency in transactions: fraudulent payments that go through before the first alert in an incident
    incidents = defaultdict(list)
    for (t, c, label, scen), r in zip(rows, results):
        if label == "fraud":
            incidents[(t.customer_ref, scen, t.ts.date())].append(r["band"] != "low")
    before = []
    for flags in incidents.values():
        before.append(flags.index(True) if True in flags else len(flags))
    missed_incidents = sum(1 for f in incidents.values() if True not in f)

    # scoring latency (real per-call path incl. single-sample ML)
    sample = rows[::max(1, len(rows) // 300)][:300]
    lat = []
    for t, c, _, _ in sample:
        t0 = time.perf_counter(); engine.assess(t, c); lat.append((time.perf_counter() - t0) * 1000)
    lat.sort()

    # mule detection
    txns = [{"sender": e["account_ref"], "receiver": e["beneficiary_account_ref"], "amount": e["amount"], "ts": e["ts"]} for e in events if e["kind"] == "txn"]
    cust_acc = {e["customer_ref"]: e["account_ref"] for e in events if e["kind"] == "txn"}
    acc_dev = defaultdict(set)
    for e in events:
        if e["kind"] in ("device", "login") and e["customer_ref"] in cust_acc:
            acc_dev[cust_acc[e["customer_ref"]]].add(e["device_hash"])
    res = mules.analyse(txns, acc_dev)
    truth = synthetic.MULE_ACCOUNTS & set(res["scores"])
    flagged = {a for a, s in res["scores"].items() if s["score"] >= 35}
    mtp = len(flagged & truth)
    mule = {"mule_accounts_in_data": len(truth), "flagged": len(flagged), "true_positive": mtp,
            "precision": round(mtp / len(flagged), 3) if flagged else 0.0, "recall": round(mtp / len(truth), 3) if truth else 0.0,
            "false_positive_accounts": sorted(flagged - truth)[:10], "clusters": len(res["clusters"])}

    return {
        "dataset": {"seed": seed, "customers": n_customers, "days": days, "transactions_scored": len(rows),
                    "fraud_txns": sum(1 for r in rows if r[2] == "fraud"), "legit_txns": sum(1 for r in rows if r[2] == "legit"),
                    "synthetic": True},
        "operating_point_alert_on_medium_or_high": op_alert, "operating_point_hold_on_high": op_hold,
        "per_fraud_scenario": per_scenario, "hard_negatives": {k: {**v, "alert_rate": round(v["alerted"] / v["n"], 3)} for k, v in hard_neg.items()},
        "detection_latency": {"incidents": len(incidents), "missed_incidents": missed_incidents,
                              "fraud_payments_before_first_alert_median": statistics.median(before) if before else None,
                              "share_incidents_alerted_on_first_payment": round(sum(1 for b in before if b == 0) / len(before), 3) if before else None},
        "scoring_latency_ms": {"p50": round(lat[len(lat) // 2], 2), "p95": round(lat[int(len(lat) * .95)], 2), "max": round(lat[-1], 2)},
        "mule_detection": mule,
        "thresholds": {"medium": engine.THRESH_MEDIUM, "high": engine.THRESH_HIGH}, "model_version": engine.MODEL_VERSION,
    }


def to_markdown(r: dict) -> str:
    a, h, d = r["operating_point_alert_on_medium_or_high"], r["operating_point_hold_on_high"], r["dataset"]
    lines = ["# SECURIX detection evaluation (SYNTHETIC data)", "",
             "> Generated by `python -m app.modules.evaluation`. **Synthetic, labelled scenarios** - these figures show the pipeline "
             "behaves as designed; they are **not** estimates of real-world accuracy. Re-evaluate on the bank's anonymised labelled history "
             "and re-calibrate thresholds before any production use.", "",
             f"Model `{r['model_version']}`, thresholds medium≥{r['thresholds']['medium']}, high≥{r['thresholds']['high']}. "
             f"Evaluation set: {d['transactions_scored']} scored transactions ({d['fraud_txns']} fraud, {d['legit_txns']} legit), "
             f"{d['customers']} customers, {d['days']} days, seed {d['seed']} (model trained on a different seed, legit-only).", "",
             "## Transaction engine", "", "| Operating point | Precision | Recall | FPR | FNR | TP | FP | FN |", "|---|---|---|---|---|---|---|---|",
             f"| Alert on Medium+High (step-up/hold) | {a['precision']} | {a['recall']} | {a['false_positive_rate']} | {a['false_negative_rate']} | {a['tp']} | {a['fp']} | {a['fn']} |",
             f"| Hold on High only | {h['precision']} | {h['recall']} | {h['false_positive_rate']} | {h['false_negative_rate']} | {h['tp']} | {h['fp']} | {h['fn']} |", "",
             "### Recall by fraud scenario", "", "| Scenario | n | Alerted | Held (High) |", "|---|---|---|---|"]
    for k, v in sorted(r["per_fraud_scenario"].items()):
        lines.append(f"| {k} | {v['n']} | {v['recall_alert']} | {v['recall_hold']} |")
    lines += ["", "### Legitimate-but-unusual behaviour (hard negatives)", "", "| Scenario | n | Alert rate | Held |", "|---|---|---|---|"]
    for k, v in sorted(r["hard_negatives"].items()):
        lines.append(f"| {k} | {v['n']} | {v['alert_rate']} | {v['held']} |")
    dl, sl, m = r["detection_latency"], r["scoring_latency_ms"], r["mule_detection"]
    lines += ["", "## Detection latency", "",
              f"- Incidents: {dl['incidents']}; missed entirely: {dl['missed_incidents']}",
              f"- Median fraudulent payments that complete before the first alert: {dl['fraud_payments_before_first_alert_median']}",
              f"- Incidents alerted on the very first fraudulent payment: {dl['share_incidents_alerted_on_first_payment']}",
              f"- Scoring latency per transaction (single call, in-process, incl. ML): p50 {sl['p50']} ms, p95 {sl['p95']} ms, max {sl['max']} ms", "",
              "## Money-mule detection", "",
              f"- Mule accounts present: {m['mule_accounts_in_data']}; accounts flagged (score≥35): {m['flagged']}; true positives: {m['true_positive']}",
              f"- Precision {m['precision']}, recall {m['recall']}; clusters found: {m['clusters']}; false-positive accounts: {m['false_positive_accounts']}", "",
              "## How to read these numbers", "",
              "- Recall near 1.0 reflects that *synthetic* fraud is simpler and louder than real fraud (the generator injects the very signals the rules look for). Expect real recall to be lower; this suite mainly guards against regressions.",
              "- Genuine large first-time payments (`hn_big_purchase`) are always alerted **by design**: they get step-up authentication, not a block (the trusted-device cap prevents a hold).",
              "- `hn_rent`: the *first* big payment to a landlord/EMI payee is flagged because there is no earlier similar payment to learn from; repeats are not.",
              "- Mule precision is limited by busy legitimate accounts (shops, landlords) that receive from many payers. They surface as medium-tier leads for an investigator, never as findings.",
              "- Scoring latency is dominated by single-sample IsolationForest inference in Python; batch/ONNX scoring would cut it substantially if needed.", "",
              "## Not measured here", "",
              "- Demographic fairness of face matching, FAR/FRR of biometric/PAD models (needs labelled bio data; see docs/SECURITY.md).",
              "- Real fraud distributions, adversarial adaptation, seasonality. Synthetic fraud follows the generator's assumptions.", ""]
    return "\n".join(lines)


if __name__ == "__main__":
    r = evaluate()
    out = os.path.join(os.path.dirname(__file__), "..", "..", "..", "docs")
    os.makedirs(out, exist_ok=True)
    with open(os.path.join(out, "EVALUATION.md"), "w", encoding="utf-8") as f:
        f.write(to_markdown(r))
    with open(os.path.join(out, "evaluation.json"), "w", encoding="utf-8") as f:
        json.dump(r, f, indent=2, default=str)
    print(to_markdown(r).encode("ascii", "replace").decode())
