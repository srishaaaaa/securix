"""Money-mule network analysis (Phase 4) using NetworkX.

Works on a list of transaction dicts {sender, receiver, amount, ts} plus an
optional {account: set(device_hashes)} map for shared-device links.
Output = per-account *suspicion* with evidence + clusters + a graph for the UI.
An account with a high score is a LEAD FOR AN INVESTIGATOR, not a finding of
guilt: salary accounts, merchants and charities also have high fan-in.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta

import networkx as nx

FORWARD_WINDOW = timedelta(hours=3)     # mules forward within hours, not days
FAN_IN_WINDOW = timedelta(days=7)


def _pass_through(g_in: list, g_out: list) -> tuple[float, float, float | None]:
    """Returns (share of received value forwarded within 3h, share of the account's
    OUTFLOW that follows an inflow within 3h, median minutes-to-forward).
    Ordinary accounts spend all day independent of what they receive, so the
    second number stays low for them; mule accounts only move money right after it lands."""
    received = sum(a for _, a in g_in)
    total_out = sum(a for _, a in g_out)
    if received <= 0 or not g_out:
        return 0.0, 0.0, None
    fwd, delays = 0.0, []
    for to, amt in g_out:
        prior = [t for t, _ in g_in if timedelta(0) <= to - t <= FORWARD_WINDOW]
        if prior:
            fwd += amt
            delays.append((to - max(prior)).total_seconds() / 60)
    delays.sort()
    return min(1.0, fwd / received), (fwd / total_out if total_out else 0.0), (delays[len(delays) // 2] if delays else None)


ROUND_TRIP_WINDOW = timedelta(hours=48)


def _is_round_trip(g: "nx.MultiDiGraph", cyc: list) -> bool:
    """A cycle only counts if value actually travels around it: each hop follows the
    previous within 48h and carries a similar amount (60%-120%). Static graph cycles
    between ordinary customers who occasionally pay each other are NOT round-tripping."""
    k = len(cyc)
    for start in range(k):                     # the cycle may "begin" at any member
        order = cyc[start:] + cyc[:start]
        hops = [sorted(((d["ts"], d["amount"]) for d in (g.get_edge_data(order[i], order[(i + 1) % k]) or {}).values())) for i in range(k)]
        if any(not h for h in hops):
            continue
        for t0, a0 in hops[0]:
            t_prev, a_prev, ok = t0, a0, True
            for h in hops[1:]:
                nxt = next(((t, a) for t, a in h if timedelta(0) <= t - t_prev <= ROUND_TRIP_WINDOW and 0.6 * a_prev <= a <= 1.2 * a_prev), None)
                if not nxt:
                    ok = False
                    break
                t_prev, a_prev = nxt
            if ok:
                return True
    return False


def _max_distinct_senders(inflows: list) -> int:
    ev = sorted((ts, s) for ts, _, s in inflows)
    best, j = 0, 0
    for i in range(len(ev)):
        while ev[i][0] - ev[j][0] > FAN_IN_WINDOW:
            j += 1
        best = max(best, len({s for _, s in ev[j:i + 1]}))
    return best


def analyse(txns: list[dict], account_devices: dict[str, set] | None = None, min_score: float = 0.0) -> dict:
    account_devices = account_devices or {}
    g = nx.MultiDiGraph()
    inflow, outflow = defaultdict(list), defaultdict(list)
    for t in txns:
        s, r, a, ts = t["sender"], t["receiver"], float(t["amount"]), t["ts"]
        g.add_edge(s, r, amount=a, ts=ts)
        inflow[r].append((ts, a, s)); outflow[s].append((ts, a, r))
    simple = nx.DiGraph()
    for u, v, d in g.edges(data=True):
        e = simple.get_edge_data(u, v) or {"amount": 0.0, "count": 0}
        simple.add_edge(u, v, amount=e["amount"] + d["amount"], count=e["count"] + 1)

    # cycles (bounded length - A->B->C->A style round-tripping)
    in_cycle: dict[str, list] = defaultdict(list)
    cycles: list = []
    try:
        for cyc in nx.simple_cycles(simple, length_bound=5):
            if len(cyc) >= 3 and _is_round_trip(g, cyc):
                cycles.append(cyc)
                for n in cyc:
                    in_cycle[n].append(cyc)
    except Exception:
        pass

    dev_groups: dict[str, set] = defaultdict(set)
    for acc, ds in account_devices.items():
        for d in ds:
            dev_groups[d].add(acc)
    shared_dev_peers = defaultdict(set)
    for d, accs in dev_groups.items():
        if len(accs) >= 2:
            for a in accs:
                shared_dev_peers[a] |= (accs - {a})

    scores: dict[str, dict] = {}
    for acc in set(inflow) | set(outflow):
        ins = [(ts, a) for ts, a, _ in inflow[acc]]
        outs = [(ts, a) for ts, a, _ in outflow[acc]]
        senders = {s for _, _, s in inflow[acc]}
        receivers = {r for _, _, r in outflow[acc]}
        inds = []

        def add(code, pts, label, ev):
            inds.append({"code": code, "points": pts, "label": label, "evidence": ev})

        burst = _max_distinct_senders(inflow[acc])
        if burst >= 4:
            add("fan_in", 20 if burst < 6 else 28, "Receives from several unrelated accounts in a short period", f"{burst} distinct senders within 7 days")
        share, out_share, med_min = _pass_through(ins, outs)
        if share >= 0.7 and out_share >= 0.7 and ins:
            add("rapid_pass_through", 35, "Money is forwarded within hours of arriving",
                f"{share*100:.0f}% of received value forwarded within 3 h (median {med_min:.0f} min); {out_share*100:.0f}% of outflow follows an inflow")
        if len(receivers) >= 3 and len(outs) >= 3:
            add("fan_out", 12, "Sends to many different accounts", f"{len(receivers)} distinct recipients")
        if acc in in_cycle:
            add("circular_flow", 25, "Part of a circular transfer pattern", f"{len(in_cycle[acc])} cycle(s), e.g. {' -> '.join(in_cycle[acc][0][:4])}")
        peers = shared_dev_peers.get(acc, set())
        if peers:
            add("shared_device", 20, "Shares a device with other accounts", f"{len(peers)} linked account(s)")
        repeat = [r for r in receivers if sum(1 for _, _, rr in outflow[acc] if rr == r) >= 3]
        if repeat and len(ins) >= 1:
            add("repeated_transfers", 8, "Repeated transfers to the same account", f"{len(repeat)} recipient(s) paid 3+ times")
        cats = len({i["code"] for i in inds})
        score = min(100.0, sum(i["points"] for i in inds))
        if cats < 2:
            score = min(score, 45.0)   # one pattern alone is never a strong mule lead
        scores[acc] = {"account": acc, "score": round(score, 1), "indicators": inds,
                       "in_total": round(sum(a for _, a in ins), 0), "out_total": round(sum(a for _, a in outs), 0),
                       "distinct_senders": len(senders), "distinct_receivers": len(receivers)}
        scores[acc]["tier"] = "high" if score >= 60 else "medium" if score >= 35 else "low"

    # clusters: components over suspicious accounts and their direct counterparties
    sus = {a for a, s in scores.items() if s["score"] >= max(35.0, min_score)}
    u = nx.Graph()
    for a in sus:
        u.add_node(a)
        for nb in set(simple.successors(a)) | set(simple.predecessors(a)):
            u.add_edge(a, nb)
        for p in shared_dev_peers.get(a, ()):
            u.add_edge(a, p, kind="shared_device")
    clusters = []
    for comp in nx.connected_components(u):
        members_sus = sorted(comp & sus)
        if len(members_sus) >= 1 and (len(members_sus) >= 2 or any(scores[m]["score"] >= 60 for m in members_sus)):
            clusters.append({"id": f"CL-{len(clusters)+1:03d}", "suspicious_accounts": members_sus, "size": len(comp),
                             "max_score": max(scores[m]["score"] for m in members_sus),
                             "total_flow": round(sum(d["amount"] for x, y, d in simple.edges(data=True) if x in comp and y in comp), 0)})
    clusters.sort(key=lambda c: -c["max_score"])
    for i, cl in enumerate(clusters, 1):
        cl["id"] = f"CL-{i:03d}"
        for m in cl["suspicious_accounts"]:
            scores[m]["cluster_id"] = cl["id"]
    return {"scores": scores, "clusters": clusters, "graph": simple, "cycles": cycles, "shared_device_peers": shared_dev_peers}


def graph_payload(result: dict, focus: set[str] | None = None, max_nodes: int = 120) -> dict:
    """JSON graph for the UI. `focus` limits to those accounts + 1 hop."""
    g: nx.DiGraph = result["graph"]
    scores = result["scores"]
    nodes = set(g.nodes)
    if focus:
        nodes = set(focus)
        for a in list(focus):
            if a in g:
                nodes |= set(g.successors(a)) | set(g.predecessors(a))
    if len(nodes) > max_nodes:  # keep most suspicious
        nodes = set(sorted(nodes, key=lambda n: -scores.get(n, {}).get("score", 0))[:max_nodes])
    out_nodes = [{"id": n, "score": scores.get(n, {}).get("score", 0), "tier": scores.get(n, {}).get("tier", "low"),
                  "cluster_id": scores.get(n, {}).get("cluster_id")} for n in nodes]
    edges = [{"source": u, "target": v, "amount": d["amount"], "count": d["count"], "kind": "transfer"}
             for u, v, d in g.edges(data=True) if u in nodes and v in nodes]
    seen = set()
    for a, peers in result["shared_device_peers"].items():
        for p in peers:
            k = tuple(sorted((a, p)))
            if a in nodes and p in nodes and k not in seen:
                seen.add(k); edges.append({"source": k[0], "target": k[1], "amount": 0, "count": 0, "kind": "shared_device"})
    return {"nodes": out_nodes, "edges": edges}
