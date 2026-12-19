import { useEffect, useMemo, useState } from "react";

const TIER = { high: { fill: "#d61f45", r: 11 }, medium: { fill: "#c26a00", r: 9 }, low: { fill: "#6d7488", r: 6 } };

/** Small deterministic force layout (no external graph dependency). */
export function layout(nodes, edges, w, h) {
  const pos = new Map(
    nodes.map((n, i) => {
      const a = (i / Math.max(1, nodes.length)) * Math.PI * 2;
      return [n.id, { x: w / 2 + Math.cos(a) * w * 0.3, y: h / 2 + Math.sin(a) * h * 0.3, vx: 0, vy: 0 }];
    })
  );
  const links = edges.filter((e) => pos.has(e.source) && pos.has(e.target));
  for (let it = 0; it < 260; it++) {
    const cool = 1 - it / 260;
    for (let i = 0; i < nodes.length; i++) {
      for (let j = i + 1; j < nodes.length; j++) {
        const a = pos.get(nodes[i].id), b = pos.get(nodes[j].id);
        let dx = a.x - b.x, dy = a.y - b.y;
        const d2 = dx * dx + dy * dy + 0.01, d = Math.sqrt(d2);
        const f = (2600 / d2) * cool;
        dx /= d; dy /= d;
        a.vx += dx * f; a.vy += dy * f; b.vx -= dx * f; b.vy -= dy * f;
      }
    }
    for (const e of links) {
      const a = pos.get(e.source), b = pos.get(e.target);
      const dx = b.x - a.x, dy = b.y - a.y, d = Math.sqrt(dx * dx + dy * dy) + 0.01, f = (d - 90) * 0.02 * cool;
      a.vx += (dx / d) * f; a.vy += (dy / d) * f; b.vx -= (dx / d) * f; b.vy -= (dy / d) * f;
    }
    for (const p of pos.values()) {
      p.vx += (w / 2 - p.x) * 0.002; p.vy += (h / 2 - p.y) * 0.002;
      p.x = Math.min(w - 20, Math.max(20, p.x + p.vx));
      p.y = Math.min(h - 20, Math.max(20, p.y + p.vy));
      p.vx *= 0.6; p.vy *= 0.6;
    }
  }
  return pos;
}

function Shape({ tier, x, y, selected }) {
  const t = TIER[tier] || TIER.low, r = t.r;
  const common = { fill: t.fill, stroke: selected ? "#0a1f44" : "#fff", strokeWidth: selected ? 3 : 1.5 };
  // shape encodes tier as well as colour: diamond = high, square = medium, circle = low
  if (tier === "high") return <polygon points={`${x},${y - r - 3} ${x + r + 3},${y} ${x},${y + r + 3} ${x - r - 3},${y}`} {...common} />;
  if (tier === "medium") return <rect x={x - r} y={y - r} width={r * 2} height={r * 2} rx="2" {...common} />;
  return <circle cx={x} cy={y} r={r} {...common} />;
}

export default function MuleGraph({ graph, selected, onSelect }) {
  const W = 760, H = 520;
  const [zoom, setZoom] = useState(1);
  const pos = useMemo(() => layout(graph.nodes, graph.edges, W, H), [graph]);
  useEffect(() => setZoom(1), [graph]);
  const vw = W / zoom, vh = H / zoom;
  const maxAmt = Math.max(1, ...graph.edges.map((e) => e.amount || 0));
  return (
    <div>
      <div className="mb-2 flex flex-wrap items-center gap-2 text-xs text-ink-500">
        <button className="rounded border px-2 py-0.5" onClick={() => setZoom((z) => Math.min(3, z + 0.25))} aria-label="Zoom in">＋</button>
        <button className="rounded border px-2 py-0.5" onClick={() => setZoom((z) => Math.max(0.6, z - 0.25))} aria-label="Zoom out">－</button>
        <span>Legend: ◆ high · ■ medium · ● low · solid arrow = transfer · dashed = shared device</span>
      </div>
      <svg
        role="img"
        aria-label="Account relationship graph"
        viewBox={`${(W - vw) / 2} ${(H - vh) / 2} ${vw} ${vh}`}
        className="h-[28rem] w-full rounded-xl border border-white/[0.08] bg-void-900"
      >
        <defs>
          <marker id="arr" viewBox="0 0 10 10" refX="10" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
            <path d="M0 0L10 5L0 10z" fill="#8a91a5" />
          </marker>
        </defs>
        {graph.edges.map((e, i) => {
          const a = pos.get(e.source), b = pos.get(e.target);
          if (!a || !b) return null;
          const dev = e.kind === "shared_device";
          return (
            <line key={i} x1={a.x} y1={a.y} x2={b.x} y2={b.y} stroke={dev ? "#08408f" : "#8a91a5"}
              strokeWidth={dev ? 1.5 : 0.8 + (e.amount / maxAmt) * 3} strokeDasharray={dev ? "5 4" : undefined}
              markerEnd={dev ? undefined : "url(#arr)"} opacity="0.75" />
          );
        })}
        {graph.nodes.map((n) => {
          const p = pos.get(n.id);
          return (
            <g key={n.id} tabIndex={0} role="button" aria-label={`Account ${n.id}, ${n.tier} suspicion, score ${Math.round(n.score)}`}
              onClick={() => onSelect(n.id)} onKeyDown={(e) => (e.key === "Enter" || e.key === " ") && onSelect(n.id)} style={{ cursor: "pointer" }}>
              <Shape tier={n.tier} x={p.x} y={p.y} selected={selected === n.id} />
              {(n.tier !== "low" || selected === n.id) && (
                <text x={p.x} y={p.y - 17} textAnchor="middle" fontSize="10" fill="#12264a" fontFamily="monospace">{n.id.slice(-8)}</text>
              )}
            </g>
          );
        })}
      </svg>
    </div>
  );
}
