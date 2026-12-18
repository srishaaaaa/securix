"""SYNTHETIC DATA ONLY. Generates fictional customers/transactions with labelled
fraud scenarios for (a) training the legit-behaviour anomaly model, (b) the
evaluation harness, and (c) the clearly-labelled simulator that seeds the DB.
Nothing here is real customer data and results measured on it are NOT claims
about real-world accuracy.

Scenarios (label=fraud): ato_new_device, social_engineering (known device!),
card_testing_split, night_ato.  Hard negatives (label=legit): rent/large known
payee, phone upgrade, new-payee moderate amount, genuine large first payment,
travel.  Mule accounts receive fraud proceeds and forward them (chain + cycle).
"""
from __future__ import annotations

import math
import random
from collections import defaultdict
from datetime import datetime, timedelta

import numpy as np

from .risk_engine import Context, TxnInput, features

CITIES = {"Mumbai": (19.07, 72.88), "Delhi": (28.61, 77.21), "Bengaluru": (12.97, 77.59), "Chennai": (13.08, 80.27),
          "Kolkata": (22.57, 88.36), "Hyderabad": (17.38, 78.48), "Pune": (18.52, 73.86), "London": (51.5, -0.12)}
CITY_NAMES = list(CITIES)
START = datetime(2026, 1, 1, 0, 0)


def _ev(kind, ts, **kw):
    return {"kind": kind, "ts": ts, **kw}


def generate_events(seed: int = 7, n_customers: int = 120, days: int = 60, fraud_scale: float = 1.0):
    rng = random.Random(seed)
    events: list[dict] = []
    custs = []
    for i in range(n_customers):
        city = rng.choice(CITY_NAMES[:7])
        custs.append({
            "ref": f"CUST{i:04d}", "acc": f"ACC{i:04d}", "median": min(20000, max(300, rng.lognormvariate(math.log(1500), 0.8))),
            "city": city, "dev": f"dev-{seed}-{i:04d}-a", "night": rng.random() < 0.12, "bens": [],
        })
    mules = [{"ref": f"MULE{k:02d}", "acc": f"ACCM{k:02d}"} for k in range(6)]
    collector = "ACCCOLLECT"
    ext_accounts = [f"EXT{k:04d}" for k in range(400)]

    for c in custs:
        events.append(_ev("device", START - timedelta(days=200), customer_ref=c["ref"], device_hash=c["dev"], trusted=True, first_seen=START - timedelta(days=200)))
        k = rng.randint(3, 8)
        for j in range(k):
            acc = rng.choice(ext_accounts) if rng.random() > 0.3 else f"ACC{rng.randrange(n_customers):04d}"
            if acc == c["acc"]:
                acc = ext_accounts[j]
            c["bens"].append(acc)
            events.append(_ev("beneficiary", START - timedelta(days=rng.randint(30, 150)), customer_ref=c["ref"], beneficiary_account_ref=acc))
        if rng.random() < 0.25:
            d2 = c["dev"][:-1] + "b"
            c["dev2"] = d2
            events.append(_ev("device", START - timedelta(days=90), customer_ref=c["ref"], device_hash=d2, trusted=True, first_seen=START - timedelta(days=90)))

    tcount = [0]

    def txn(c, ts, acc, amount, label, scenario, dev=None, city=None, ip="10.0.0.1"):
        tcount[0] += 1
        lat, lon = CITIES[city or c["city"]]
        events.append(_ev("txn", ts, txn_ref=f"T{seed}-{tcount[0]:07d}", customer_ref=c["ref"], account_ref=c["acc"],
                          beneficiary_account_ref=acc, amount=round(amount, 0), device_hash=dev or c["dev"], lat=lat + rng.uniform(-.05, .05),
                          lon=lon + rng.uniform(-.05, .05), label=label, scenario=scenario, channel=rng.choice(["upi", "upi", "imps", "neft"])))

    def login(c, ts, success=True, etype="login", dev=None, city=None, score=None):
        lat, lon = CITIES[city or c["city"]]
        events.append(_ev("login", ts, customer_ref=c["ref"], device_hash=dev or c["dev"], success=success, event_type=etype,
                          lat=lat, lon=lon, geo_city=city or c["city"], label="legit", scenario="normal"))

    # ---- legitimate behaviour + hard negatives
    for c in custs:
        for d in range(days):
            day = START + timedelta(days=d)
            for _ in range(np.random.default_rng(rng.randrange(1 << 30)).poisson(0.8)):
                hr = (rng.gauss(14, 4) if not c["night"] else rng.gauss(23, 3)) % 24
                ts = day + timedelta(hours=hr, minutes=rng.randint(0, 59))
                dev = c["dev"] if rng.random() > 0.2 or "dev2" not in c else c["dev2"]
                login(c, ts - timedelta(minutes=2), dev=dev)
                ben = c["bens"][min(int(rng.expovariate(0.7)), len(c["bens"]) - 1)]
                amt = max(20, rng.lognormvariate(math.log(c["median"]), 0.55))
                txn(c, ts, ben, amt, "legit", "normal", dev=dev)
        # hard negatives
        if rng.random() < 0.7:  # monthly rent to a known payee
            ben = c["bens"][0]
            for m in (min(10, days // 4), min(40, days - 3)):
                ts = START + timedelta(days=m, hours=10, minutes=rng.randint(0, 50))
                login(c, ts - timedelta(minutes=3)); txn(c, ts, ben, c["median"] * rng.uniform(4, 8), "legit", "hn_rent")
        if rng.random() < 0.12:  # phone upgrade -> new device, normal-sized payment
            nd = c["dev"][:-1] + "n"; ts = START + timedelta(days=rng.randint(min(20, days // 2 - 1), days - 2), hours=15)
            events.append(_ev("device", ts - timedelta(minutes=5), customer_ref=c["ref"], device_hash=nd, trusted=False, first_seen=ts - timedelta(minutes=5)))
            login(c, ts - timedelta(minutes=4), dev=nd); txn(c, ts, c["bens"][1 % len(c["bens"])], c["median"], "legit", "hn_new_phone", dev=nd)
        if rng.random() < 0.15:  # new payee, moderate amount
            ts = START + timedelta(days=rng.randint(min(15, days // 2 - 1), days - 2), hours=13); acc = rng.choice(ext_accounts)
            events.append(_ev("beneficiary", ts - timedelta(minutes=6), customer_ref=c["ref"], beneficiary_account_ref=acc))
            login(c, ts - timedelta(minutes=8)); txn(c, ts, acc, c["median"] * rng.uniform(0.8, 2.5), "legit", "hn_new_payee")
        if rng.random() < 0.05:  # genuine large first payment (e.g. vehicle / tuition)
            ts = START + timedelta(days=rng.randint(min(25, days // 2 - 1), days - 2), hours=12); acc = rng.choice(ext_accounts)
            events.append(_ev("beneficiary", ts - timedelta(minutes=20), customer_ref=c["ref"], beneficiary_account_ref=acc))
            login(c, ts - timedelta(minutes=25)); txn(c, ts, acc, c["median"] * rng.uniform(8, 18), "legit", "hn_big_purchase")
        if rng.random() < 0.08:  # travelled to another city a day earlier, normal payment
            ts = START + timedelta(days=rng.randint(min(20, days // 2 - 1), days - 3), hours=11); city = rng.choice([x for x in CITY_NAMES[:7] if x != c["city"]])
            login(c, ts - timedelta(hours=20), city=city); login(c, ts - timedelta(minutes=2), city=city)
            txn(c, ts, c["bens"][0], c["median"], "legit", "hn_travel", city=city)

    # ---- fraud scenarios
    victims = rng.sample(custs, k=min(len(custs), int(n_customers * 0.28 * fraud_scale)))
    mule_hits = defaultdict(list)
    for vi, c in enumerate(victims):
        scen = ["ato_new_device", "social_engineering", "card_testing_split", "night_ato"][vi % 4]
        base = START + timedelta(days=rng.randint(min(30, days // 2 - 1), days - 2), hours=rng.randint(9, 20), minutes=rng.randint(0, 59))
        mule = rng.choice(mules)
        if scen == "ato_new_device":
            nd = f"atk-{seed}-{vi}"; city = rng.choice(CITY_NAMES)
            login(c, base - timedelta(hours=3), success=False, etype="login")
            login(c, base - timedelta(hours=2, minutes=50), etype="password_reset", dev=nd, city=city)
            events.append(_ev("device", base - timedelta(minutes=40), customer_ref=c["ref"], device_hash=nd, trusted=False, first_seen=base - timedelta(minutes=40)))
            login(c, base - timedelta(minutes=40), dev=nd, city=city)
            events.append(_ev("beneficiary", base - timedelta(minutes=20), customer_ref=c["ref"], beneficiary_account_ref=mule["acc"]))
            t = base
            for j in range(rng.randint(2, 4)):
                txn(c, t, mule["acc"], c["median"] * rng.uniform(6, 15) / (1 + j), "fraud", scen, dev=nd, city=city)
                mule_hits[mule["acc"]].append((t, c["acc"], c["median"] * 8)); t += timedelta(minutes=rng.randint(2, 9))
        elif scen == "social_engineering":
            events.append(_ev("beneficiary", base - timedelta(minutes=rng.randint(3, 15)), customer_ref=c["ref"], beneficiary_account_ref=mule["acc"]))
            if rng.random() < 0.5:
                events.append(_ev("login", base - timedelta(minutes=10), customer_ref=c["ref"], device_hash=c["dev"], success=True, event_type="remote_access_flag",
                                  lat=CITIES[c["city"]][0], lon=CITIES[c["city"]][1], geo_city=c["city"], label="fraud", scenario=scen))
            login(c, base - timedelta(minutes=12))
            txn(c, base, mule["acc"], c["median"] * rng.uniform(8, 20), "fraud", scen); mule_hits[mule["acc"]].append((base, c["acc"], c["median"] * 14))
        elif scen == "card_testing_split":
            nd = f"atk-{seed}-{vi}"
            events.append(_ev("device", base - timedelta(minutes=15), customer_ref=c["ref"], device_hash=nd, trusted=False, first_seen=base - timedelta(minutes=15)))
            login(c, base - timedelta(minutes=14), dev=nd)
            events.append(_ev("beneficiary", base - timedelta(minutes=5), customer_ref=c["ref"], beneficiary_account_ref=mule["acc"]))
            t = base
            for j in range(rng.randint(5, 8)):
                txn(c, t, mule["acc"], rng.uniform(900, 4999), "fraud", scen, dev=nd); mule_hits[mule["acc"]].append((t, c["acc"], 3000)); t += timedelta(minutes=rng.randint(1, 3))
        else:  # night_ato
            nd = f"atk-{seed}-{vi}"; night = base.replace(hour=rng.choice([1, 2, 3, 4]))
            login(c, night - timedelta(hours=1), etype="sim_change", dev=nd)
            events.append(_ev("device", night - timedelta(minutes=10), customer_ref=c["ref"], device_hash=nd, trusted=False, first_seen=night - timedelta(minutes=10)))
            login(c, night - timedelta(minutes=9), dev=nd)
            events.append(_ev("beneficiary", night - timedelta(minutes=4), customer_ref=c["ref"], beneficiary_account_ref=mule["acc"]))
            txn(c, night, mule["acc"], c["median"] * rng.uniform(10, 25), "fraud", scen, dev=nd); mule_hits[mule["acc"]].append((night, c["acc"], c["median"] * 17))

    # ---- mule behaviour: pass-through + a circular hop + shared device
    shared_dev = f"mule-shared-{seed}"
    for k, m in enumerate(mules):
        hits = sorted(mule_hits.get(m["acc"], []))
        events.append(_ev("device", START + timedelta(days=1), customer_ref=m["ref"], device_hash=shared_dev if k < 4 else f"mule-dev-{k}", trusted=False, first_seen=START + timedelta(days=1)))
        if hits:
            total = sum(1 for _ in hits)
            t_out = hits[-1][0] + timedelta(minutes=random.Random(k).randint(8, 50))
            nxt = mules[(k + 1) % 4]["acc"] if k < 4 else collector       # first four form a ring; the rest cash out
            tcount[0] += 1
            events.append(_ev("txn", t_out, txn_ref=f"T{seed}-{tcount[0]:07d}", customer_ref=m["ref"], account_ref=m["acc"], beneficiary_account_ref=nxt,
                              amount=float(round(0.92 * sum(h[2] for h in hits), 0)), device_hash=shared_dev if k < 4 else f"mule-dev-{k}", lat=19.07, lon=72.88,
                              label="mule_flow", scenario="mule_forward", channel="imps"))
            events.append(_ev("login", t_out - timedelta(minutes=1), customer_ref=m["ref"], device_hash=shared_dev if k < 4 else f"mule-dev-{k}", success=True,
                              event_type="login", lat=19.07, lon=72.88, geo_city="Mumbai", label="mule_flow", scenario="mule_forward"))
    events.sort(key=lambda e: (e["ts"], 0 if e["kind"] != "txn" else 1))
    return events


MULE_ACCOUNTS = {f"ACCM{k:02d}" for k in range(6)}


def replay(events):
    """Yield (TxnInput, Context, label, scenario) per txn in time order, with
    state built exactly as the DB loader does (no look-ahead)."""
    hist = defaultdict(list); devs = defaultdict(dict); trusted = defaultdict(set); bens = defaultdict(dict)
    logins = defaultdict(list); inbound = defaultdict(list); dev_customers = defaultdict(set)
    for e in events:
        k, cr = e["kind"], e["customer_ref"]
        if k == "device":
            devs[cr].setdefault(e["device_hash"], e["first_seen"]); dev_customers[e["device_hash"]].add(cr)
            if e.get("trusted"):
                trusted[cr].add(e["device_hash"])
        elif k == "beneficiary":
            bens[cr].setdefault(e["beneficiary_account_ref"], e["ts"])
        elif k == "login":
            logins[cr].append({"ts": e["ts"], "success": e["success"], "event_type": e["event_type"], "device_hash": e["device_hash"],
                               "lat": e.get("lat"), "lon": e.get("lon"), "risk_score": None})
            devs[cr].setdefault(e["device_hash"], e["ts"]); dev_customers[e["device_hash"]].add(cr)
        elif k == "txn":
            ts = e["ts"]
            senders = {s for (t, s) in inbound[e["beneficiary_account_ref"]] if ts - t <= timedelta(hours=24)}
            ctx = Context(history=list(hist[cr]), known_devices=dict(devs[cr]), trusted_devices=set(trusted[cr]),
                          beneficiary_added_at=dict(bens[cr]), recent_logins=[l for l in logins[cr] if ts - l["ts"] <= timedelta(hours=48)],
                          beneficiary_fan_in_24h=len(senders), device_customer_count=max(1, len(dev_customers[e["device_hash"]])))
            ti = TxnInput(e["txn_ref"], cr, e["account_ref"], e["beneficiary_account_ref"], e["amount"], ts, e["device_hash"], e.get("channel", "upi"), e.get("lat"), e.get("lon"))
            yield ti, ctx, e["label"], e["scenario"]
            hist[cr].append((ts, e["amount"], e["beneficiary_account_ref"])); inbound[e["beneficiary_account_ref"]].append((ts, e["account_ref"]))
            devs[cr].setdefault(e["device_hash"], ts); dev_customers[e["device_hash"]].add(cr)


_TRAIN = None


def training_matrix() -> np.ndarray:
    global _TRAIN
    if _TRAIN is None:
        rows = [features(ti, ctx) for ti, ctx, label, _ in replay(generate_events(seed=1, n_customers=100, days=50, fraud_scale=0.0))
                if label == "legit"]
        _TRAIN = np.array(rows)
    return _TRAIN
