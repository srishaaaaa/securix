import { useEffect, useMemo, useState } from "react";
import { api } from "../../api/client";
import { layout } from "./MuleGraph";
import { LevelBadge } from "./scam";
import { Banner, Card, ErrorBox, Kpi, Loading, btnGhost, btnPrimary, errMsg, fmtDt, inr, useAsync } from "./ui";

const FILL = { critical: "#8b0f2b", high: "#d61f45", medium: "#c26a00", low: "#6d7488" };
const KIND = { account: "Customer account", payee: "Payee account", device: "Device", ip: "Network address", phone: "Phone number" };
const RELATION = { transfer: "Money transfer", saved_payee: "Saved as payee", uses_device: "Uses device", uses_ip: "Uses address", uses_phone: "Uses phone" };
const REL_TITLE = {
  shared_device: "Shared device", shared_ip: "Shared network address", shared_phone: "Shared phone",
  common_recipient: "Many accounts pay one", circular_transfer: "Circular transfer", pass_through: "Receives and forwards",
};

/* shape says what the node is; colour and size say how risky */
function Shape({ kind, level, x, y, selected }) {
  const r = level === "low" ? 7 : level === "medium" ? 9 : 11;
  const c = { fill: FILL[level], stroke: selected ? "#0a1f44" : "#fff", strokeWidth: selected ? 4 : 1.5 };
  if (kind === "payee") return <rect x={x - r} y={y - r} width={r * 2} height={r * 2} rx="2" {...c} />;
  if (kind === "device") return <polygon points={`${x},${y - r - 2} ${x + r + 2},${y} ${x},${y + r + 2} ${x - r - 2},${y}`} {...c} />;
  if (kind === "ip") return <polygon points={`${x},${y - r - 2} ${x + r + 2},${y + r} ${x - r - 2},${y + r}`} {...c} />;
  if (kind === "phone") return <polygon points={`${x - r},${y} ${x - r / 2},${y - r} ${x + r / 2},${y - r} ${x + r},${y} ${x + r / 2},${y + r} ${x - r / 2},${y + r}`} {...c} />;
  return <circle cx={x} cy={y} r={r} {...c} />;
}

function Graph({ graph, selected, onSelect }) {
  const W = 900, H = 560;
  const [zoom, setZoom] = useState(1);
  const pos = useMemo(() => layout(graph.nodes, graph.edges, W, H), [graph]);
  useEffect(() => setZoom(1), [graph]);
  const near = useMemo(() => {
    if (!selected) return null;
    const s = new Set([selected]);
    graph.edges.forEach((e) => {
      if (e.source === selected) s.add(e.target);
      if (e.target === selected) s.add(e.source);
    });
    return s.size > 1 ? s : null;
  }, [graph, selected]);
  // frame the drawing around the nodes so small networks are not lost in the middle of the canvas
  const box = useMemo(() => {
    const pts = [...pos.values()];
    const xs = pts.map((p) => p.x), ys = pts.map((p) => p.y);
    const w = Math.max(320, Math.max(...xs) - Math.min(...xs) + 120), h = Math.max(220, Math.max(...ys) - Math.min(...ys) + 90);
    return { cx: (Math.max(...xs) + Math.min(...xs)) / 2, cy: (Math.max(...ys) + Math.min(...ys)) / 2, w, h };
  }, [pos]);
  const vw = box.w / zoom, vh = box.h / zoom;
  return (
    <div>
      <div className="mb-2 flex flex-wrap items-center gap-2 text-xs text-ink-500">
        <button className="rounded border px-2 py-0.5" onClick={() => setZoom((z) => Math.min(3, z + 0.25))} aria-label="Zoom in">＋</button>
        <button className="rounded border px-2 py-0.5" onClick={() => setZoom((z) => Math.max(0.6, z - 0.25))} aria-label="Zoom out">－</button>
        <span>● account · ■ payee · ◆ device · ▲ address · ⬢ phone · solid arrow = money · dashed = shared identifier</span>
      </div>
      <svg role="img" aria-label="Fraud relationship graph" viewBox={`${box.cx - vw / 2} ${box.cy - vh / 2} ${vw} ${vh}`} className="h-[32rem] w-full rounded-xl border border-white/[0.08] bg-void-900">
        <defs>
          <marker id="ni-arr" viewBox="0 0 10 10" refX="16" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
            <path d="M0 0L10 5L0 10z" fill="#5d667d" />
          </marker>
        </defs>
        {graph.edges.map((e, i) => {
          const a = pos.get(e.source), b = pos.get(e.target);
          if (!a || !b) return null;
          const money = e.kind === "transfer";
          const dim = near && !(e.source === selected || e.target === selected);
          return (
            <line key={i} x1={a.x} y1={a.y} x2={b.x} y2={b.y} stroke={money ? "#5d667d" : "#0b57d0"} strokeWidth={money ? 1.6 : 1.2}
              strokeDasharray={money ? undefined : "5 4"} markerEnd={money ? "url(#ni-arr)" : undefined} opacity={dim ? 0.12 : 0.75} />
          );
        })}
        {graph.nodes.map((n) => {
          const p = pos.get(n.id);
          return (
            <g key={n.id} tabIndex={0} role="button" aria-label={`${KIND[n.kind]} ${n.label}, ${n.level} risk`} style={{ cursor: "pointer" }}
              opacity={near && !near.has(n.id) ? 0.25 : 1} onClick={() => onSelect(n.id)} onKeyDown={(e) => (e.key === "Enter" || e.key === " ") && onSelect(n.id)}>
              <Shape kind={n.kind} level={n.level} x={p.x} y={p.y} selected={selected === n.id} />
              {(n.level !== "low" || selected === n.id || n.kind !== "account") && (
                <text x={p.x} y={p.y - 16} textAnchor="middle" fontSize="10" fill="#12264a" fontFamily="monospace">{n.label}</text>
              )}
            </g>
          );
        })}
      </svg>
    </div>
  );
}

function NodePanel({ id, onSelect }) {
  const n = useAsync(() => api.netNode(id), [id]);
  if (n.loading) return <Loading />;
  if (n.error) return <ErrorBox error={n.error} onRetry={n.reload} />;
  const d = n.data;
  return (
    <Card title={`${KIND[d.kind]} · ${d.account || d.label}`} action={<LevelBadge level={d.level} score={d.score} />}>
      {d.demo && <p className="mb-2 text-xs font-semibold uppercase text-signal-amber">Demo / simulated data</p>}
      {d.note && <Banner tone="info">{d.note}</Banner>}
      <h3 className="mt-2 text-xs font-semibold uppercase text-ink-500">Why this score</h3>
      <ul className="list-disc pl-5 text-sm text-ink-100">{d.reasons.map((r) => <li key={r}>{r}</li>)}</ul>
      {d.in_total !== undefined && (
        <p className="mt-2 text-sm text-ink-300">Received {inr(d.in_total)} from {d.distinct_senders} · sent {inr(d.out_total)} to {d.distinct_receivers}{d.customer_ref ? ` · customer ${d.customer_ref}` : ""}</p>
      )}
      <h3 className="mt-3 text-xs font-semibold uppercase text-ink-500">Connections ({d.connections.length})</h3>
      <ul className="max-h-56 divide-y divide-white/[0.06] overflow-y-auto text-sm">
        {d.connections.map((c, i) => (
          <li key={i}>
            <button className="flex w-full items-center justify-between gap-2 py-1.5 text-left hover:underline" onClick={() => onSelect(c.id)}>
              <span>{c.relation === "transfer" ? (c.direction === "out" ? "→ " : "← ") : ""}{c.label}{" "}
                <span className="text-xs text-ink-500">{RELATION[c.relation]}{c.count ? ` · ${c.count}× ${inr(c.amount)}` : ""}</span></span>
              <LevelBadge level={c.level} />
            </button>
          </li>
        ))}
      </ul>
      {d.transactions?.length > 0 && (
        <>
          <h3 className="mt-3 text-xs font-semibold uppercase text-ink-500">Recent transactions</h3>
          <ul className="max-h-48 overflow-y-auto text-xs text-ink-300">
            {d.transactions.map((t) => <li key={t.txn_ref}>{fmtDt(t.ts)} · {t.from.slice(-12)} → {t.to.slice(-12)} · {inr(t.amount)}</li>)}
          </ul>
        </>
      )}
    </Card>
  );
}

export default function NetworkIntel({ openCase }) {
  const sum = useAsync(() => api.netSummary());
  const [view, setView] = useState({}); // {} = all suspicious areas, {network} or {node}
  const g = useAsync(() => api.netGraph(view), [view]);
  const [sel, setSel] = useState(null);
  const [msg, setMsg] = useState("");
  const [busy, setBusy] = useState(false);
  const loadDemo = async () => {
    setBusy(true); setMsg("");
    try {
      const r = await api.netDemo();
      setMsg(r.data.created ? "Demo network loaded." : r.data.detail);
      setView({});
      sum.reload();
    } catch (e) { setMsg(errMsg(e)); } finally { setBusy(false); }
  };
  if (sum.loading && !sum.data) return <Loading />;
  if (sum.error) return <ErrorBox error={sum.error} onRetry={sum.reload} />;
  const s = sum.data;
  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="max-w-3xl"><h2 className="text-lg font-semibold text-ink-50">Fraud Network Intelligence</h2><p className="text-sm text-ink-500">{s.caveat}</p></div>
        {s.can_load_demo && <button className={btnGhost} disabled={busy} onClick={loadDemo}>{busy ? "Loading…" : "Load demo network"}</button>}
      </div>
      {s.demo_data_present && <Banner tone="warn"><b>This view includes demo / simulated data.</b></Banner>}
      {msg && <Banner>{msg}</Banner>}
      <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
        {["critical", "high", "medium", "low"].map((l) => <Kpi key={l} label={`${l} risk accounts`} value={s.counts[l]} />)}
      </div>
      <Card title={`Suspicious networks (${s.networks.length})`}>
        {!s.networks.length ? <p className="text-sm text-ink-500">No suspicious networks in the last {s.window_days} days.</p> : (
          <ul className="divide-y divide-white/[0.08]">
            {s.networks.map((n) => (
              <li key={n.id} className="flex flex-wrap items-center justify-between gap-2 py-2 text-sm">
                <div className="min-w-0 flex-1">
                  <span className="font-semibold text-ink-50">{n.id}</span>{" "}
                  <span className="text-ink-300">{n.suspicious_accounts.length} suspicious of {n.size} nodes · {inr(n.total_flow)} moved</span>
                  <div className="text-xs text-ink-500">{n.reasons.join(" · ")}</div>
                </div>
                <LevelBadge level={n.level} score={n.score} />
                <button className={btnPrimary} onClick={() => { setSel(null); setView({ network: n.id }); }}>Show graph</button>
                <button className={btnGhost} onClick={() => openCase({ graph: n.suspicious_accounts[0] })}>Open case</button>
              </li>
            ))}
          </ul>
        )}
      </Card>
      <div className="grid gap-5 xl:grid-cols-[2fr_1fr]">
        <Card title="Relationship graph" action={view.network || view.node ? <button className="text-xs underline" onClick={() => { setSel(null); setView({}); }}>Show all suspicious</button> : null}>
          {g.loading ? <Loading /> : g.error ? <ErrorBox error={g.error} onRetry={g.reload} /> : !g.data.nodes.length ? <p className="text-sm text-ink-500">Nothing to show yet.</p> : <Graph graph={g.data} selected={sel} onSelect={setSel} />}
        </Card>
        <div>{sel ? <NodePanel id={sel} onSelect={setSel} /> : <Card title="Investigation details"><p className="text-sm text-ink-500">Select a node to see its score, reasons, connections and transactions.</p></Card>}</div>
      </div>
      <div className="grid gap-5 lg:grid-cols-2">
        <Card title="Suspicious accounts">
          <ul className="max-h-80 divide-y divide-white/[0.06] overflow-y-auto">
            {s.accounts.map((a) => (
              <li key={a.account}>
                <button className="flex w-full items-center justify-between gap-2 py-2 text-left text-sm hover:underline" onClick={() => { setSel("acc:" + a.account); setView({ node: "acc:" + a.account }); }}>
                  <span><span className="font-mono">{a.account}</span><span className="block text-xs text-ink-500">{a.reasons[0]}</span></span>
                  <LevelBadge level={a.level} score={a.score} />
                </button>
              </li>
            ))}
          </ul>
        </Card>
        <Card title="Detected relationships">
          <ul className="max-h-80 divide-y divide-white/[0.06] overflow-y-auto">
            {s.relationships.map((r, i) => (
              <li key={i}>
                <button className="w-full py-2 text-left text-sm hover:underline" onClick={() => { setSel(r.node); setView({ node: r.node }); }}>
                  <span className="font-semibold text-ink-100">{REL_TITLE[r.type]}</span>
                  <span className="block text-xs text-ink-500">{r.label} · {r.accounts.length} account(s)</span>
                </button>
              </li>
            ))}
          </ul>
          {s.hubs.length > 0 && <p className="mt-3 text-xs text-ink-500">Most connected suspicious nodes: {s.hubs.map((h) => `${h.label} (${h.connections})`).join(", ")}</p>}
        </Card>
      </div>
    </div>
  );
}
