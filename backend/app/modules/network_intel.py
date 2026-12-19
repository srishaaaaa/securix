"""Fraud Network Intelligence: a heterogeneous relationship graph (accounts, payees,
devices, IPs, phone numbers) built with NetworkX from the data SECURIX already holds.

Scoring = the money-flow indicators from modules/mules.py, plus confirmed-fraud and
customer-report links, plus identifier sharing. Sharing a device, IP or phone on its
own can NEVER lift an account above Low: families, offices and mobile carriers share
them all the time. Scores are investigation leads, not findings of guilt.
"""
from __future__ import annotations

import hashlib
import ipaddress
import time
from collections import defaultdict
from datetime import datetime, timedelta

import networkx as nx
from sqlalchemy import func
from sqlalchemy.orm import Session

from .. import models
from ..bank_models import BankAccount
from ..fraud_models import Beneficiary, Device, LoginEvent, RiskAssessment, ScamCheck, Transaction
from . import mules

WINDOW_DAYS = 90
MAX_SHARERS = 25          # an identifier on more accounts than this is shared infrastructure, not a link
IDENTIFIER_ONLY_CAP = 34  # stays Low
IDENT_POINTS = {"device": (15, "Shares a device with other accounts"), "ip": (5, "Shares a network address with other accounts"),
                "phone": (10, "Shares a phone number with other accounts")}
# proxies and home routers: not evidence of anything
_PRIVATE = [ipaddress.ip_network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "127.0.0.0/8", "169.254.0.0/16", "100.64.0.0/10")]
_CACHE: dict = {"key": None, "val": None, "at": 0.0}


def level_for(score: float) -> str:
    return "critical" if score >= 80 else "high" if score >= 60 else "medium" if score >= 35 else "low"


def _public_ip(ip: str | None) -> bool:
    try:
        a = ipaddress.ip_address(ip or "")
    except ValueError:
        return False
    return not (a.is_loopback or any(a in n for n in _PRIVATE if n.version == a.version))


def _hid(prefix: str, value: str) -> str:
    return f"{prefix}:{hashlib.sha256(value.encode()).hexdigest()[:12]}"


def invalidate():
    _CACHE.update(key=None, val=None, at=0.0)


def build(db: Session) -> dict:
    key = (db.query(func.count(Transaction.id), func.max(Transaction.ts)).one(), db.query(func.count(Device.id)).scalar(),
           db.query(func.count(ScamCheck.id)).scalar(), db.query(func.count(Beneficiary.id)).scalar())
    key = str(key)
    if _CACHE["key"] == key and time.monotonic() - _CACHE["at"] < 30:
        return _CACHE["val"]

    mx = db.query(func.max(Transaction.ts)).scalar() or datetime.utcnow()
    txns = db.query(Transaction).filter(Transaction.ts >= mx - timedelta(days=WINDOW_DAYS)).all()
    money = mules.analyse([{"sender": t.account_ref, "receiver": t.beneficiary_account_ref, "amount": t.amount, "ts": t.ts} for t in txns])

    cust_of: dict[str, str] = {}
    for t in txns:
        cust_of[t.account_ref] = t.customer_ref
    for a in db.query(BankAccount).all():
        cust_of[a.account_no] = a.customer_ref
    accounts_of: dict[str, set] = defaultdict(set)
    for acc, c in cust_of.items():
        accounts_of[c].add(acc)

    senders = set(cust_of)
    receivers = {t.beneficiary_account_ref for t in txns}
    sharers: dict[tuple, set] = defaultdict(set)   # (kind, value) -> accounts
    for d in db.query(Device).all():
        sharers[("device", d.device_hash)] |= accounts_of.get(d.customer_ref, set())
    for t in txns:
        if _public_ip(t.ip_address):
            sharers[("ip", t.ip_address)].add(t.account_ref)
    for ev in db.query(LoginEvent.customer_ref, LoginEvent.ip_address).filter(LoginEvent.ip_address.isnot(None)).all():
        if _public_ip(ev[1]):
            sharers[("ip", ev[1])] |= accounts_of.get(ev[0], set())
    for u in db.query(models.User).filter(models.User.customer_ref.isnot(None)).all():
        digits = "".join(ch for ch in (u.mobile or "") if ch.isdigit())[-10:]
        if len(digits) == 10:
            sharers[("phone", digits)] |= accounts_of.get(u.customer_ref, set())

    g = nx.MultiGraph()

    def account_node(a):
        if not g.has_node("acc:" + a):
            kind = "account" if a in senders else "payee"
            g.add_node("acc:" + a, kind=kind, ref=a, label=a[-12:], customer_ref=cust_of.get(a))

    flows: dict[tuple, dict] = {}
    for t in txns:
        account_node(t.account_ref)
        account_node(t.beneficiary_account_ref)
        f = flows.setdefault((t.account_ref, t.beneficiary_account_ref), {"amount": 0.0, "count": 0, "last": t.ts})
        f["amount"] += t.amount
        f["count"] += 1
        f["last"] = max(f["last"], t.ts)
    for (s, r), f in flows.items():
        g.add_edge("acc:" + s, "acc:" + r, kind="transfer", source="acc:" + s, target="acc:" + r,
                   amount=round(f["amount"], 2), count=f["count"], last=f["last"])

    for b in db.query(Beneficiary).all():          # saved payees with no payment yet
        for a in accounts_of.get(b.customer_ref, ()):
            if a in senders and b.beneficiary_account_ref in receivers and (a, b.beneficiary_account_ref) not in flows:
                account_node(a)
                account_node(b.beneficiary_account_ref)
                g.add_edge("acc:" + a, "acc:" + b.beneficiary_account_ref, kind="saved_payee", source="acc:" + a,
                           target="acc:" + b.beneficiary_account_ref, amount=0.0, count=0)

    shared = []
    ident_of: dict[str, set] = defaultdict(set)    # account -> {kind}
    peers: dict[str, dict] = defaultdict(lambda: defaultdict(set))
    for (kind, value), accs in sharers.items():
        if not 2 <= len(accs) <= MAX_SHARERS:
            continue
        nid = _hid({"device": "dev", "ip": "ip", "phone": "ph"}[kind], value)
        label = {"device": "device …" + value[-6:], "ip": value.rsplit(".", 1)[0] + ".x" if "." in value else "IPv6 address",
                 "phone": "phone ••••" + value[-4:]}[kind]
        g.add_node(nid, kind=kind, label=label, ref=nid)
        for a in accs:
            account_node(a)
            g.add_edge("acc:" + a, nid, kind="uses_" + kind, source="acc:" + a, target=nid, amount=0.0, count=0)
            ident_of[a].add(kind)
            peers[a][kind] |= accs - {a}
        shared.append({"type": "shared_" + kind, "node": nid, "label": label, "accounts": sorted(accs)})

    confirmed = {r[0] for r in db.query(Transaction.beneficiary_account_ref).join(
        RiskAssessment, RiskAssessment.subject_ref == Transaction.txn_ref).filter(RiskAssessment.investigation_status == "confirmed_fraud").all()}
    reporters: dict[str, set] = defaultdict(set)
    for c in db.query(ScamCheck).filter(ScamCheck.payee_account_no.isnot(None)).all():
        if c.customer_action == "reported":
            reporters[c.payee_account_no].add(c.customer_ref)
        if c.review_status == "confirmed_scam":
            confirmed.add(c.payee_account_no)

    accounts = [n[4:] for n in g.nodes if n.startswith("acc:")]
    behaviour: dict[str, list] = {}
    for a in accounts:
        inds = [dict(i) for i in money["scores"].get(a, {}).get("indicators", []) if i["code"] != "shared_device"]
        if a in confirmed:
            inds.append({"code": "confirmed_fraud", "points": 45, "label": "Received money later confirmed as fraud", "evidence": ""})
        if reporters.get(a):
            n = len(reporters[a])
            inds.append({"code": "scam_reports", "points": 40 if n >= 2 else 25, "label": "Reported as a scam by customers", "evidence": f"{n} customer(s)"})
        behaviour[a] = inds
    strong = {a for a, inds in behaviour.items() if sum(i["points"] for i in inds) >= 60}

    scores: dict[str, dict] = {}
    for a in accounts:
        inds = list(behaviour[a])
        fed_by = sorted({s for (s, r) in flows if r == a and s in strong and s != a})
        if fed_by:   # money flowing FROM a suspicious account; victims paying into one are not penalised
            inds.append({"code": "funds_from_suspicious", "points": 15, "label": "Receives money from a suspicious account", "evidence": f"{len(fed_by)} account(s)"})
        money_pts = sum(i["points"] for i in inds)
        cats = {i["code"] for i in inds}
        idents, ident_pts = [], 0
        for kind in sorted(ident_of.get(a, ())):
            pts, label = IDENT_POINTS[kind]
            ident_pts += pts
            idents.append({"code": "shared_" + kind, "points": pts, "label": label, "evidence": f"{len(peers[a][kind])} linked account(s)"})
        ident_pts = min(25, ident_pts)
        if not money_pts:
            score = min(IDENTIFIER_ONLY_CAP, ident_pts)
        else:
            score = min(100, money_pts + ident_pts)
            if len(cats) < 2 and not cats & {"confirmed_fraud"}:
                score = min(score, 55)   # one money pattern alone is not a high-risk lead
        all_inds = sorted(inds + idents, key=lambda i: -i["points"])
        note = None
        if idents and not money_pts:
            note = "Only shared identifiers - this is not evidence of fraud on its own."
        m = money["scores"].get(a, {})
        scores[a] = {"account": a, "score": float(score), "level": level_for(score), "indicators": all_inds, "note": note,
                     "in_total": m.get("in_total", 0), "out_total": m.get("out_total", 0),
                     "distinct_senders": m.get("distinct_senders", 0), "distinct_receivers": m.get("distinct_receivers", 0),
                     "reasons": [f"{i['label']}{' (' + i['evidence'] + ')' if i['evidence'] else ''}" for i in all_inds] or ["No suspicious patterns found."]}
    for n, d in g.nodes(data=True):
        if d["kind"] in ("account", "payee"):
            d["score"], d["level"] = scores[d["ref"]]["score"], scores[d["ref"]]["level"]
        else:   # an identifier is highlighted only when suspicious accounts use it
            worst = max((scores[nb[4:]]["score"] for nb in g.neighbors(n)), default=0)
            d["score"], d["level"] = worst, level_for(worst) if worst >= 35 else "low"

    # networks: suspicious accounts joined by money, an identifier or a common counterparty
    sus = {"acc:" + a for a, s in scores.items() if s["score"] >= 35}
    h = nx.Graph()
    h.add_nodes_from(sus)
    for n in sus:
        for nb in g.neighbors(n):
            h.add_edge(n, nb)
    networks = []
    for comp in nx.connected_components(h):
        members = sorted(comp & sus, key=lambda n: -g.nodes[n]["score"])
        if not members or (len(members) < 2 and g.nodes[members[0]]["score"] < 60):
            continue
        top = g.nodes[members[0]]["score"]
        score = min(100.0, top + min(10, 3 * (len(members) - 1)))
        labels = sorted({i["label"] for m in members for i in scores[m[4:]]["indicators"]})
        networks.append({"score": score, "level": level_for(score), "suspicious_accounts": [m[4:] for m in members], "size": len(comp),
                         "total_flow": round(sum(d["amount"] for u, v, d in g.subgraph(comp).edges(data=True) if d["kind"] == "transfer"), 0),
                         "reasons": labels})
    networks.sort(key=lambda c: (-c["score"], -len(c["suspicious_accounts"])))
    for i, c in enumerate(networks, 1):
        c["id"] = f"NET-{i:03d}"

    fan_in = defaultdict(set)
    for (s, r) in flows:
        fan_in[r].add(s)
    relationships = list(shared)
    relationships += [{"type": "common_recipient", "node": "acc:" + r, "label": f"{len(s)} accounts pay {r[-12:]}", "accounts": sorted(s)}
                      for r, s in fan_in.items() if len(s) >= 4]
    relationships += [{"type": "circular_transfer", "node": "acc:" + c[0], "label": " → ".join(x[-12:] for x in c + c[:1]), "accounts": c}
                      for c in money["cycles"][:20]]
    relationships += [{"type": "pass_through", "node": "acc:" + a, "label": f"{a[-12:]} receives and quickly forwards funds", "accounts": [a]}
                      for a, s in scores.items() if any(i["code"] == "rapid_pass_through" for i in s["indicators"])]
    relationships.sort(key=lambda r: -max((scores.get(a, {}).get("score", 0) for a in r["accounts"]), default=0))

    hubs = sorted((n for n in g.nodes if g.nodes[n]["score"] >= 35), key=lambda n: -g.degree(n))[:5]
    val = {"graph": g, "scores": scores, "networks": networks, "relationships": relationships,
           "hubs": [{"id": n, "label": g.nodes[n]["label"], "connections": g.degree(n), "level": g.nodes[n]["level"]} for n in hubs],
           "demo_nodes": {"acc:" + t.account_ref for t in txns if t.is_simulated} | {"acc:" + t.beneficiary_account_ref for t in txns if t.is_simulated}}
    _CACHE.update(key=key, val=val, at=time.monotonic())
    return val


def _node_dict(snap: dict, n: str) -> dict:
    d = snap["graph"].nodes[n]
    return {"id": n, "kind": d["kind"], "label": d["label"], "score": d["score"], "level": d["level"], "demo": n in snap["demo_nodes"]}


def payload(snap: dict, *, network: str | None = None, node: str | None = None, max_nodes: int = 90) -> dict:
    """Graph JSON for the UI: one network, one node's neighbourhood, or all suspicious areas."""
    g = snap["graph"]
    if node:
        seeds = {node}
    elif network:
        cl = next((c for c in snap["networks"] if c["id"] == network), None)
        seeds = {"acc:" + a for a in cl["suspicious_accounts"]} if cl else set()
    else:
        seeds = {n for n, d in g.nodes(data=True) if d["kind"] in ("account", "payee") and d["score"] >= 35}
    nodes = set(seeds)
    for s in seeds:
        if s in g:
            nodes |= set(g.neighbors(s))
    if len(nodes) > max_nodes:
        nodes = set(sorted(nodes, key=lambda n: (n not in seeds, -g.nodes[n]["score"]))[:max_nodes])
    edges = [{"source": d["source"], "target": d["target"], "kind": d["kind"], "amount": d["amount"], "count": d["count"]}
             for u, v, d in g.subgraph(nodes).edges(data=True)]
    return {"nodes": [_node_dict(snap, n) for n in nodes], "edges": edges}


def node_detail(db: Session, snap: dict, node_id: str) -> dict | None:
    g = snap["graph"]
    if node_id not in g:
        return None
    d = g.nodes[node_id]
    out = _node_dict(snap, node_id)
    conns = []
    for _, nb, e in g.edges(node_id, data=True):
        o = g.nodes[nb]
        conns.append({"id": nb, "label": o["label"], "kind": o["kind"], "level": o["level"], "relation": e["kind"],
                      "direction": "out" if e["source"] == node_id else "in", "amount": e["amount"], "count": e["count"]})
    out["connections"] = sorted(conns, key=lambda c: -c["amount"])
    if d["kind"] in ("account", "payee"):
        s = snap["scores"][d["ref"]]
        out.update({k: s[k] for k in ("account", "reasons", "indicators", "note", "in_total", "out_total", "distinct_senders", "distinct_receivers")})
        out["customer_ref"] = d.get("customer_ref")
        rows = db.query(Transaction).filter((Transaction.account_ref == d["ref"]) | (Transaction.beneficiary_account_ref == d["ref"])) \
            .order_by(Transaction.ts.desc()).limit(15).all()
        out["transactions"] = [{"txn_ref": t.txn_ref, "ts": t.ts, "from": t.account_ref, "to": t.beneficiary_account_ref, "amount": t.amount} for t in rows]
        out["last_logins"] = [{"ts": l.ts, "type": l.event_type, "success": l.success} for l in db.query(LoginEvent).filter(
            LoginEvent.customer_ref == d.get("customer_ref")).order_by(LoginEvent.ts.desc()).limit(5).all()] if d.get("customer_ref") else []
    else:
        out["reasons"] = [f"Used by {len(conns)} accounts. Sharing an identifier is a link to check, not proof of fraud."]
    return out


# ------------------------------------------------------------------ demo data
def seed_demo(db: Session) -> dict:
    """Clearly-simulated data: a mule network (fan-in, pass-through, a circular transfer, a shared
    device and IP) next to an innocent family that shares a device and IP and must stay Low."""
    if db.query(func.count(Transaction.id)).filter(Transaction.txn_ref.like("NETD-%")).scalar():
        return {"created": False, "detail": "Demo network is already loaded."}
    now = datetime.utcnow()
    base = now - timedelta(hours=20)
    n = 0

    def pay(src, dst, amount, ts, ip=None):
        nonlocal n
        n += 1
        db.add(Transaction(txn_ref=f"NETD-{n:04d}", customer_ref="NETC-" + src[-6:], account_ref=src, beneficiary_account_ref=dst,
                           amount=float(amount), channel="imps", ip_address=ip, ts=ts, is_simulated=True))

    def device(acc, h):
        db.add(Device(customer_ref="NETC-" + acc[-6:], device_hash=h, first_seen=now - timedelta(days=5), last_seen=now,
                      label="Demo device", is_simulated=True))

    ring_ip, home_ip = "203.0.113.50", "198.51.100.7"
    for i, amt in enumerate([18000, 22000, 15000, 24000, 19500, 21000]):
        pay(f"NETVICTIM{i + 1:02d}", "NETMULE01", amt, base + timedelta(minutes=18 * i))
    pay("NETMULE01", "NETMULE02", 62000, base + timedelta(minutes=110), ring_ip)
    pay("NETMULE01", "NETMULE03", 52000, base + timedelta(minutes=118), ring_ip)
    pay("NETMULE02", "NETMULE04", 58000, base + timedelta(minutes=140), ring_ip)
    pay("NETMULE04", "NETMULE01", 54000, base + timedelta(minutes=175), ring_ip)
    pay("NETMULE03", "NETCASHOUT", 50000, base + timedelta(minutes=160), ring_ip)
    pay("NETMULE01", "NETCASHOUT", 49000, base + timedelta(minutes=200), ring_ip)
    for acc in ("NETMULE01", "NETMULE02", "NETMULE03"):
        device(acc, "netdemo-device-ring")
    for i, acc in enumerate(("NETFAMILY01", "NETFAMILY02")):
        device(acc, "netdemo-device-home")
        for k in range(3):
            pay(acc, "NETGROCER1", 600 + 150 * k + i * 40, now - timedelta(days=4 * k + 2 + i, hours=3 * i), home_ip)
    db.commit()
    service_invalidate()
    return {"created": True, "transactions": n}


def service_invalidate():
    from . import service
    service.invalidate_network_cache()
    invalidate()
