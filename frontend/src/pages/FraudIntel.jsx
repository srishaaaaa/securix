import { useEffect, useMemo, useState } from "react";
import { Bar, BarChart, CartesianGrid, Legend, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { ShieldCheck, Search, FolderOpen, Network as NetworkIcon, FileSearch, ScrollText, Settings2, LayoutDashboard, Activity } from "lucide-react";
import { api } from "../api/client";
import { useAuth } from "../context/AuthContext";
import MuleGraph from "../components/fraud/MuleGraph";
import NetworkIntel from "../components/fraud/NetworkIntel";
import ScamReview from "../components/fraud/ScamReview";
import {
  Banner, Card, ErrorBox, Field, Kpi, Loading, Modal, RiskBadge, Tabs,
  btnDanger, btnGhost, btnPrimary, errMsg, fmtDt, inputCls, inr, useAsync,
} from "../components/fraud/ui";

// UI convenience only - the server enforces every permission.
const CAN = {
  admin: ["overview", "transactions", "network", "netintel", "scam", "kyc", "cases", "audit", "admin"],
  investigator: ["overview", "transactions", "network", "netintel", "scam", "kyc", "cases"],
  reviewer: ["overview", "transactions", "network", "netintel", "scam", "kyc", "cases"],
  compliance: ["overview", "transactions", "scam", "kyc", "cases", "audit"],
};
const COLORS = { low: "#047857", medium: "#c26a00", high: "#d61f45" };

function Overview() {
  const [days, setDays] = useState(30);
  const o = useAsync(() => api.fiOverview(days), [days]);
  if (o.loading) return <Loading />;
  if (o.error) return <ErrorBox error={o.error} onRetry={o.reload} />;
  const { kpis: k, trend, risk_distribution: dist, top_high_risk_accounts: top } = o.data;
  const total = dist.reduce((s, x) => s + x.count, 0) || 1;
  return (
    <div className="space-y-5">
      {o.data.data_source !== "live" && (
        <Banner tone="warn"><b>Showing {o.data.data_source} data.</b> Rows flagged "simulated" are synthetic (Admin → Simulation). No real customer data is shown.</Banner>
      )}
      <div className="flex items-center justify-end gap-2 text-sm">
        <label htmlFor="win">Window</label>
        <select id="win" value={days} onChange={(e) => setDays(+e.target.value)} className={`${inputCls} !w-auto`}>
          {[7, 30, 90].map((d) => <option key={d} value={d}>{d} days</option>)}
        </select>
      </div>
      <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
        <Kpi label="Transactions monitored" value={k.transactions_monitored.toLocaleString("en-IN")} />
        <Kpi label="Suspicious" value={k.suspicious_transactions} hint="medium + high" />
        <Kpi label="High-risk accounts" value={k.high_risk_accounts} />
        <Kpi label="Open alerts" value={k.open_alerts} />
        <Kpi label="Pending investigations" value={k.pending_investigations} />
        <Kpi label="Confirmed fraud cases" value={k.confirmed_fraud_cases} />
        <Kpi label="False positives (closed)" value={k.false_positive_cases} />
        <Kpi label="Avg scoring latency" value={k.avg_scoring_latency_ms ? `${k.avg_scoring_latency_ms} ms` : "—"} />
      </div>
      <div className="grid gap-5 lg:grid-cols-3">
        <Card title="Risk trend (per day)" className="lg:col-span-2">
          <div className="h-64">
            <ResponsiveContainer>
              <BarChart data={trend}>
                <CartesianGrid strokeDasharray="3 3" stroke="#e2e6ef" />
                <XAxis dataKey="date" tick={{ fontSize: 10 }} tickFormatter={(d) => d.slice(5)} />
                <YAxis tick={{ fontSize: 10 }} allowDecimals={false} />
                <Tooltip />
                <Legend />
                {["low", "medium", "high"].map((b) => <Bar key={b} dataKey={b} stackId="a" fill={COLORS[b]} name={b.toUpperCase()} />)}
              </BarChart>
            </ResponsiveContainer>
          </div>
        </Card>
        <Card title="Risk distribution">
          <ul className="space-y-3">
            {dist.map((d) => (
              <li key={d.band}>
                <div className="mb-1 flex justify-between text-sm"><RiskBadge band={d.band} /><span className="tabular-nums">{d.count} · {((d.count / total) * 100).toFixed(1)}%</span></div>
                <div className="h-2 rounded bg-white/[0.06]"><div className="h-2 rounded" style={{ width: `${(d.count / total) * 100}%`, background: COLORS[d.band] }} /></div>
              </li>
            ))}
          </ul>
        </Card>
      </div>
      <Card title="Accounts with most high-risk transactions">
        <table className="w-full text-left text-sm">
          <thead className="text-xs uppercase text-ink-500"><tr><th className="py-2">Customer</th><th>High-risk txns</th><th>Max score</th></tr></thead>
          <tbody>{top.map((t) => <tr key={t.customer_ref} className="border-t border-white/[0.06]"><td className="py-2 font-mono">{t.customer_ref}</td><td>{t.high_risk_txns}</td><td>{Math.round(t.max_score)}</td></tr>)}</tbody>
        </table>
        {!top.length && <p className="py-3 text-sm text-ink-500">No high-risk activity in this window.</p>}
      </Card>
    </div>
  );
}

function CaseCreate({ alert, txn, onClose, onCreated }) {
  const [title, setTitle] = useState(alert ? alert.title : `Review ${txn?.txn_ref}`);
  const [priority, setPriority] = useState("medium");
  const [err, setErr] = useState(null);
  const [busy, setBusy] = useState(false);
  const go = async (e) => {
    e.preventDefault(); setBusy(true); setErr(null);
    try {
      const c = await api.caseCreate({ title, priority, customer_ref: txn?.customer_ref, source_alert_id: alert?.id });
      if (txn) await api.caseEvidence(c.data.id, { kind: "transaction", ref: txn.txn_ref, description: "Flagged transaction" });
      onCreated(c.data);
    } catch (e2) { setErr(e2); } finally { setBusy(false); }
  };
  return (
    <Modal title="Open investigation case" onClose={onClose}>
      <form onSubmit={go} className="space-y-3">
        <Field label="Title"><input required minLength={3} value={title} onChange={(e) => setTitle(e.target.value)} className={inputCls} /></Field>
        <Field label="Priority">
          <select value={priority} onChange={(e) => setPriority(e.target.value)} className={inputCls}>{["low", "medium", "high", "urgent"].map((p) => <option key={p}>{p}</option>)}</select>
        </Field>
        <ErrorBox error={err} />
        <div className="flex justify-end gap-2"><button type="button" onClick={onClose} className={btnGhost}>Cancel</button><button disabled={busy} className={btnPrimary}>Create case</button></div>
      </form>
    </Modal>
  );
}

function TxnDetail({ txnRef, onClose, onCase }) {
  const d = useAsync(() => api.fiTransaction(txnRef), [txnRef]);
  return (
    <Modal title={`Transaction ${txnRef}`} onClose={onClose}>
      {d.loading ? <Loading /> : d.error ? <ErrorBox error={d.error} /> : (
        <div className="space-y-4 text-sm">
          <div className="flex flex-wrap items-center gap-3">
            <RiskBadge band={d.data.band} score={d.data.score} />
            <span>{inr(d.data.amount)} → <span className="font-mono">{d.data.beneficiary}</span></span>
            <span className="text-ink-500">{fmtDt(d.data.ts)}</span>
            {d.data.simulated && <span className="rounded bg-ink-300/15 px-2 py-0.5 font-mono text-[10px] uppercase">simulated</span>}
          </div>
          <p className="rounded-xl bg-void-900 p-3 text-ink-100">{d.data.explanation}</p>
          <div>
            <div className="mb-1 text-xs font-semibold uppercase tracking-wider text-ink-500">Indicators</div>
            <table className="w-full text-left">
              <thead className="text-xs text-ink-500"><tr><th>Signal</th><th>Category</th><th>Points</th><th>Evidence</th></tr></thead>
              <tbody>{d.data.indicators.map((i, n) => (
                <tr key={n} className="border-t border-white/[0.06]"><td className="py-1.5 pr-2">{i.label}</td><td className="font-mono text-xs">{i.category}</td><td>{i.points}</td><td className="text-xs text-ink-500">{i.evidence}</td></tr>
              ))}</tbody>
            </table>
          </div>
          <div className="grid grid-cols-2 gap-2 text-xs text-ink-500">
            <div>Rules score: <b>{d.data.components.rules_score}</b> · ML anomaly: <b>{d.data.components.ml_anomaly_score}</b></div>
            <div>Evidence categories: {d.data.components.evidence_categories.join(", ") || "none"}</div>
            <div>Model: {d.data.model_version} · {d.data.latency_ms} ms</div>
            <div>Caps applied: {[d.data.components.single_category_cap_applied && "single-category", d.data.components.trusted_context_cap_applied && "trusted-device"].filter(Boolean).join(", ") || "none"}</div>
          </div>
          <Banner tone="info"><b>Recommended action:</b> {d.data.recommended_action.replace(/_/g, " ")}. This is a recommendation; the bank's approved policy and a human decide.</Banner>
          <div className="flex justify-end"><button className={btnPrimary} onClick={() => onCase(d.data)}><FolderOpen className="h-4 w-4" />Open case</button></div>
        </div>
      )}
    </Modal>
  );
}

function Transactions({ openCase }) {
  const [f, setF] = useState({ q: "", band: "", status: "", min_amount: "", date_from: "", date_to: "", sort: "ts", order: "desc", suspicious_only: true, page: 1 });
  const params = useMemo(() => Object.fromEntries(Object.entries({ ...f, page_size: 15 }).filter(([, v]) => v !== "" && v !== false)), [f]);
  const t = useAsync(() => api.fiTransactions(params), [JSON.stringify(params)]);
  const [sel, setSel] = useState(null);
  const set = (k, v) => setF((p) => ({ ...p, [k]: v, page: k === "page" ? v : 1 }));
  const sortBy = (k) => setF((p) => ({ ...p, sort: k, order: p.sort === k && p.order === "desc" ? "asc" : "desc" }));
  const pages = t.data ? Math.max(1, Math.ceil(t.data.total / 15)) : 1;
  const th = (k, label) => (
    <th className="py-2"><button onClick={() => sortBy(k)} className="font-semibold uppercase" aria-label={`Sort by ${label}`}>{label}{f.sort === k ? (f.order === "desc" ? " ↓" : " ↑") : ""}</button></th>
  );
  return (
    <div className="space-y-4">
      <Card>
        <div className="grid gap-3 sm:grid-cols-3 lg:grid-cols-6">
          <Field label="Search">
            <div className="relative"><Search className="absolute left-2.5 top-2.5 h-4 w-4 text-ink-500" aria-hidden="true" />
              <input value={f.q} onChange={(e) => set("q", e.target.value)} placeholder="txn / customer / payee" className={`${inputCls} pl-8`} /></div>
          </Field>
          <Field label="Risk"><select value={f.band} onChange={(e) => set("band", e.target.value)} className={inputCls}><option value="">All</option><option value="high">High</option><option value="medium">Medium</option><option value="low">Low</option></select></Field>
          <Field label="Status"><select value={f.status} onChange={(e) => set("status", e.target.value)} className={inputCls}><option value="">Any</option>{["none", "open", "confirmed_fraud", "false_positive"].map((s) => <option key={s} value={s}>{s.replace("_", " ")}</option>)}</select></Field>
          <Field label="Min amount (₹)"><input type="number" min="0" value={f.min_amount} onChange={(e) => set("min_amount", e.target.value)} className={inputCls} /></Field>
          <Field label="From"><input type="date" value={f.date_from} onChange={(e) => set("date_from", e.target.value)} className={inputCls} /></Field>
          <Field label="To"><input type="date" value={f.date_to} onChange={(e) => set("date_to", e.target.value)} className={inputCls} /></Field>
        </div>
        <label className="mt-3 flex items-center gap-2 text-sm"><input type="checkbox" checked={f.suspicious_only} onChange={(e) => set("suspicious_only", e.target.checked)} />Only suspicious (medium &amp; high)</label>
      </Card>
      <ErrorBox error={t.error} />
      <Card title={`Live transaction monitoring${t.data ? ` · ${t.data.total}` : ""}`}>
        {t.loading ? <Loading /> : (
          <div className="overflow-x-auto">
            <table className="w-full min-w-[820px] text-left text-sm">
              <thead className="text-xs text-ink-500"><tr>{th("ts", "When")}<th>Txn</th><th>Customer</th>{th("amount", "Amount")}<th>Beneficiary</th>{th("score", "Risk")}<th>Indicators</th><th>Recommended</th><th>Status</th></tr></thead>
              <tbody>
                {t.data?.items.map((r) => (
                  <tr key={r.txn_ref} tabIndex={0} onClick={() => setSel(r.txn_ref)} onKeyDown={(e) => e.key === "Enter" && setSel(r.txn_ref)}
                    className="cursor-pointer border-t border-white/[0.06] hover:bg-white/[0.03] focus:bg-white/[0.05] focus:outline-none">
                    <td className="whitespace-nowrap py-2">{fmtDt(r.ts)}</td>
                    <td className="font-mono text-xs">{r.txn_ref.slice(-10)}</td>
                    <td className="font-mono text-xs">{r.customer_ref}</td>
                    <td>{inr(r.amount)}</td>
                    <td className="font-mono text-xs">{r.beneficiary}</td>
                    <td><RiskBadge band={r.band} score={r.score} /></td>
                    <td className="max-w-[16rem] text-xs text-ink-500">{r.indicators.join("; ") || "—"}</td>
                    <td className="text-xs">{r.recommended_action.replace(/_/g, " ")}</td>
                    <td className="text-xs">{r.status.replace("_", " ")}</td>
                  </tr>
                ))}
              </tbody>
            </table>
            {!t.data?.items.length && <p className="py-6 text-center text-sm text-ink-500">No transactions match these filters.</p>}
          </div>
        )}
        <div className="mt-3 flex items-center justify-between text-sm">
          <span className="text-ink-500">Page {f.page} of {pages}</span>
          <div className="flex gap-2"><button className={btnGhost} disabled={f.page <= 1} onClick={() => set("page", f.page - 1)}>Previous</button><button className={btnGhost} disabled={f.page >= pages} onClick={() => set("page", f.page + 1)}>Next</button></div>
        </div>
      </Card>
      {sel && <TxnDetail txnRef={sel} onClose={() => setSel(null)} onCase={(d) => { setSel(null); openCase({ txn: { txn_ref: d.txn_ref, customer_ref: d.customer_ref } }); }} />}
    </div>
  );
}

function Network({ openCase }) {
  const cl = useAsync(() => api.fiMuleClusters());
  const [focus, setFocus] = useState({});
  const [selected, setSelected] = useState(null);
  const g = useAsync(() => api.fiMuleGraph(focus), [JSON.stringify(focus)]);
  const sel = selected && g.data?.details?.[selected];
  return (
    <div className="space-y-4">
      <Banner tone="info">Scores are <b>investigation leads</b>, not findings of guilt: merchants, landlords and charities also receive from many accounts. Review the evidence before any action.</Banner>
      <div className="grid gap-5 lg:grid-cols-3">
        <Card title="Suspicious clusters">
          <button className={`${btnGhost} mb-3 w-full`} onClick={() => { setFocus({}); setSelected(null); }}>Show all suspicious accounts</button>
          {cl.loading ? <Loading /> : (
            <ul className="space-y-2">
              {cl.data?.clusters.map((c) => (
                <li key={c.id}>
                  <button onClick={() => setFocus({ cluster: c.id })} className={`w-full rounded-xl border p-3 text-left text-sm ${focus.cluster === c.id ? "border-accent bg-accent/5" : "border-white/[0.08]"}`}>
                    <b>{c.id}</b> · {c.suspicious_accounts.length} suspicious / {c.size} linked
                    <div className="text-xs text-ink-500">max score {Math.round(c.max_score)} · flow {inr(c.total_flow)}</div>
                  </button>
                </li>
              ))}
              {!cl.data?.clusters.length && <p className="text-sm text-ink-500">No clusters found.</p>}
            </ul>
          )}
          <h3 className="mb-2 mt-5 text-xs font-semibold uppercase tracking-wider text-ink-500">Top accounts</h3>
          <ul className="space-y-1.5">
            {cl.data?.accounts.slice(0, 8).map((a) => (
              <li key={a.account}>
                <button onClick={() => { setFocus({ account: a.account }); setSelected(a.account); }} className="flex w-full items-center justify-between rounded-lg px-2 py-1.5 text-sm hover:bg-white/[0.05]">
                  <span className="font-mono text-xs">{a.account}</span><RiskBadge band={a.tier} score={a.score} />
                </button>
              </li>
            ))}
          </ul>
        </Card>
        <Card title="Account relationship graph" className="lg:col-span-2">
          {g.loading ? <Loading /> : g.error ? <ErrorBox error={g.error} /> : !g.data.nodes.length
            ? <p className="text-sm text-ink-500">No suspicious relationships found in the current data.</p>
            : <MuleGraph graph={g.data} selected={selected} onSelect={setSelected} />}
          {sel && (
            <div className="mt-3 rounded-xl border border-white/[0.08] p-3 text-sm">
              <div className="flex items-center gap-2"><b className="font-mono">{sel.account}</b><RiskBadge band={sel.tier} score={sel.score} />{sel.cluster_id && <span className="text-xs">{sel.cluster_id}</span>}</div>
              <div className="mt-1 text-xs text-ink-500">In {inr(sel.in_total)} from {sel.distinct_senders} account(s) · out {inr(sel.out_total)} to {sel.distinct_receivers}</div>
              <ul className="mt-2 list-disc pl-5">{sel.indicators.map((i) => <li key={i.code}>{i.label} <span className="text-ink-500">({i.evidence})</span></li>)}</ul>
              <button className={`${btnGhost} mt-3`} onClick={() => openCase({ graph: sel.account })}><FolderOpen className="h-4 w-4" />Open case with graph snapshot</button>
            </div>
          )}
        </Card>
      </div>
    </div>
  );
}

function Kyc({ role }) {
  const [q, setQ] = useState("");
  const [band, setBand] = useState("");
  const l = useAsync(() => api.fiKycList({ q: q || undefined, band: band || undefined }), [q, band]);
  const [sel, setSel] = useState(null);
  const [detail, setDetail] = useState(null);
  const [err, setErr] = useState(null);
  const [img, setImg] = useState({});
  const open = async (id, extra) => {
    setSel(id); setErr(null); setImg({});
    try { setDetail((await api.fiKyc(id, extra)).data); } catch (e) { setErr(e); }
  };
  const unmask = () => {
    const reason = window.prompt("Reason for viewing unmasked identity data (logged, min 10 chars):");
    if (reason) open(sel, { unmask: true, reason });
  };
  const loadImg = async (kind) => {
    try { const r = await api.fiKycImage(sel, kind); setImg((p) => ({ ...p, [kind]: URL.createObjectURL(r.data) })); } catch (e) { setErr(e); }
  };
  const m = (label, v, bad) => (
    <div className="rounded-xl border border-white/[0.08] p-3">
      <div className="text-xs uppercase text-ink-500">{label}</div>
      <div className={`text-lg font-semibold ${bad ? "text-signal-crimson" : ""}`}>{v ?? "—"}{bad ? " ⚠" : ""}</div>
    </div>
  );
  return (
    <div className="space-y-4">
      <Card>
        <div className="flex flex-wrap gap-3">
          <input aria-label="Search verifications" placeholder="Search name / e-mail" value={q} onChange={(e) => setQ(e.target.value)} className={`${inputCls} !w-64`} />
          <select aria-label="Risk band" value={band} onChange={(e) => setBand(e.target.value)} className={`${inputCls} !w-40`}><option value="">All risk</option><option value="high">High</option><option value="medium">Medium</option><option value="low">Low</option></select>
        </div>
      </Card>
      <ErrorBox error={l.error} />
      <Card title="KYC investigations (identity data masked)">
        {l.loading ? <Loading /> : (
          <div className="overflow-x-auto">
            <table className="w-full min-w-[760px] text-left text-sm">
              <thead className="text-xs uppercase text-ink-500"><tr><th className="py-2">Customer</th><th>Document</th><th>Face</th><th>Liveness</th><th>Spoof</th><th>Trust</th><th>Risk</th><th>Status</th></tr></thead>
              <tbody>
                {l.data?.map((r) => (
                  <tr key={r.id} tabIndex={0} onClick={() => open(r.id)} onKeyDown={(e) => e.key === "Enter" && open(r.id)} className="cursor-pointer border-t border-white/[0.06] hover:bg-white/[0.03] focus:bg-white/[0.05] focus:outline-none">
                    <td className="py-2">{r.customer_name}</td>
                    <td className="font-mono text-xs">{r.document_type} {r.document_number}</td>
                    <td>{Math.round(r.face_match_score)}</td><td>{Math.round(r.liveness_score)}</td><td>{Math.round(r.pad_score)}</td><td>{Math.round(r.trust_score)}</td>
                    <td>{r.risk_band ? <RiskBadge band={r.risk_band} /> : "—"}</td><td>{r.status.replace("_", " ")}</td>
                  </tr>
                ))}
              </tbody>
            </table>
            {!l.data?.length && <p className="py-6 text-center text-sm text-ink-500">No verifications.</p>}
          </div>
        )}
      </Card>
      {sel && (
        <Modal title="KYC investigation" onClose={() => { setSel(null); setDetail(null); }}>
          {err && <ErrorBox error={err} />}
          {!detail ? <Loading /> : (
            <div className="space-y-4 text-sm">
              <div className="flex flex-wrap items-center gap-3"><b>{detail.customer_name}</b><span className="font-mono text-xs">{detail.email}</span>{detail.risk_band && <RiskBadge band={detail.risk_band} />}<span>{detail.status.replace("_", " ")}</span></div>
              <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
                {m("Document no.", detail.document_number)}{m("OCR confidence", Math.round(detail.ocr_confidence))}{m("Authenticity", Math.round(detail.authenticity_score))}
                {m("Forgery score", Math.round(detail.forgery_score), detail.forgery_score >= 60)}{m("Face match", Math.round(detail.face_match_score), detail.face_match_score < 40)}
                {m("Liveness", Math.round(detail.liveness_score), detail.liveness_score < 40)}{m("Spoof (PAD) score", Math.round(detail.pad_score), detail.pad_score >= 50)}
                {m("Synthetic-identity", Math.round(detail.synthetic_identity_score), detail.synthetic_identity_score >= 40)}
              </div>
              <div className="space-y-1">
                <div>Aadhaar QR: {detail.aadhaar_qr_present ? (detail.aadhaar_qr_signature_valid ? "signature valid" : "signature NOT valid") : "none"}{detail.aadhaar_qr_using_test_cert && detail.aadhaar_qr_present ? " (verified against the TEST certificate only)" : ""} · Duplicate identity: {detail.duplicate_identity ? "YES" : "no"} · Fraud-network link: {detail.fraud_network ? "YES" : "no"}</div>
                {[["Forgery", detail.forgery_indicators], ["Presentation attack", detail.pad_indicators], ["Synthetic identity", detail.synthetic_indicators]].map(([n, v]) => (v.length ? <div key={n}><b>{n}:</b> {v.join(", ").replace(/_/g, " ")}</div> : null))}
              </div>
              <div>
                <div className="mb-1 text-xs font-semibold uppercase tracking-wider text-ink-500">Trust score breakdown ({Math.round(detail.trust_score)})</div>
                <ul className="list-disc pl-5">{detail.trust_breakdown.map((b, i) => <li key={i}>{b.label} <span className="text-ink-500">({b.delta})</span></li>)}</ul>
              </div>
              {detail.fraud_notes && <p className="rounded-xl bg-void-900 p-3 text-ink-100">{detail.fraud_notes}</p>}
              <div className="flex flex-wrap gap-2">
                {detail.has_document && <button className={btnGhost} onClick={() => loadImg("document")}>View document image (logged)</button>}
                {detail.has_selfie && <button className={btnGhost} onClick={() => loadImg("selfie")}>View selfie (logged)</button>}
                {["admin", "compliance"].includes(role) && <button className={btnGhost} onClick={unmask}>Unmask identity data…</button>}
              </div>
              <div className="grid gap-3 sm:grid-cols-2">{["document", "selfie"].map((k) => (img[k] ? <img key={k} src={img[k]} alt={`${k} upload`} className="max-h-64 rounded-xl border" /> : null))}</div>
            </div>
          )}
        </Modal>
      )}
    </div>
  );
}

function CaseDetail({ id, role, onClose, onChanged }) {
  const c = useAsync(() => api.caseGet(id), [id]);
  const ass = useAsync(() => api.casesAssignees());
  const [note, setNote] = useState("");
  const [ev, setEv] = useState({ kind: "file_note", ref: "", description: "" });
  const [dec, setDec] = useState({ decision: "confirmed_fraud", rationale: "" });
  const [err, setErr] = useState(null);
  const act = async (fn) => { setErr(null); try { await fn(); await c.reload(); onChanged(); } catch (e) { setErr(e); } };
  const d = c.data;
  const closed = d?.status?.startsWith("closed");
  const canDecide = ["admin", "reviewer"].includes(role);
  const canWork = ["admin", "investigator", "reviewer"].includes(role);
  return (
    <Modal title={d ? `${d.case_ref} · ${d.title}` : "Case"} onClose={onClose}>
      {c.loading ? <Loading /> : c.error ? <ErrorBox error={c.error} /> : (
        <div className="space-y-4 text-sm">
          <div className="flex flex-wrap items-center gap-2">
            <span className="rounded-full bg-white/[0.07] px-3 py-1 font-semibold">{d.status.replace(/_/g, " ")}</span>
            <span>priority <b>{d.priority}</b></span><span>customer <span className="font-mono">{d.customer_ref || "—"}</span></span><span>assignee <b>{d.assigned_to?.name || "unassigned"}</b></span>
          </div>
          {d.source_alert && <Banner tone="info"><b>Source alert:</b> {d.source_alert.title} — {d.source_alert.internal_detail}</Banner>}
          {d.source_report && <Banner tone="warn"><b>Customer report {d.source_report.reference}</b> ({d.source_report.category}, {d.source_report.urgency}): {d.source_report.description}</Banner>}
          {d.decision && <Banner tone="good"><b>Decision: {d.decision.replace("_", " ")}</b> by {d.decision_by} — {d.decision_rationale}</Banner>}
          <ErrorBox error={err} />
          <div>
            <div className="mb-2 text-xs font-semibold uppercase tracking-wider text-ink-500">Timeline</div>
            <ol className="space-y-2 border-l-2 border-white/[0.1] pl-4">
              {d.timeline.map((e) => (
                <li key={e.id}>
                  <div className="text-xs text-ink-500">{fmtDt(e.at)} · {e.actor} · <b className="uppercase">{e.type}</b></div>
                  <div>{e.detail}</div>
                  {e.evidence && <div className="font-mono text-[11px] text-ink-500">evidence {e.evidence.kind}:{e.evidence.ref.slice(0, 24)} · sha256 {e.evidence.sha256.slice(0, 16)}…</div>}
                </li>
              ))}
            </ol>
          </div>
          {!closed && canWork && (
            <div className="space-y-4 border-t pt-4">
              <div className="flex flex-wrap items-end gap-2">
                <Field label="Assign to">
                  <select onChange={(e) => e.target.value && act(() => api.caseAssign(id, e.target.value))} className={inputCls} defaultValue="">
                    <option value="">Choose…</option>{ass.data?.map((a) => <option key={a.id} value={a.id}>{a.name} ({a.role})</option>)}
                  </select>
                </Field>
                <button className={btnGhost} onClick={() => act(() => api.caseStatus(id, "investigating", ""))}>Mark investigating</button>
                <button className={btnGhost} onClick={() => act(() => api.caseStatus(id, "escalated", window.prompt("Escalation note") || ""))}>Escalate</button>
              </div>
              <form onSubmit={(e) => { e.preventDefault(); act(async () => { await api.caseNote(id, note); setNote(""); }); }} className="flex gap-2">
                <input required value={note} onChange={(e) => setNote(e.target.value)} placeholder="Add investigation note" aria-label="Investigation note" className={inputCls} /><button className={btnPrimary}>Add note</button>
              </form>
              <form onSubmit={(e) => { e.preventDefault(); act(async () => { await api.caseEvidence(id, ev); setEv({ ...ev, ref: "", description: "" }); }); }} className="grid gap-2 sm:grid-cols-4">
                <select aria-label="Evidence type" value={ev.kind} onChange={(e) => setEv({ ...ev, kind: e.target.value })} className={inputCls}>{["file_note", "transaction", "alert", "verification", "graph_snapshot"].map((k) => <option key={k} value={k}>{k.replace("_", " ")}</option>)}</select>
                <input required aria-label="Evidence reference" value={ev.ref} onChange={(e) => setEv({ ...ev, ref: e.target.value })} placeholder={ev.kind === "file_note" ? "Note text" : "Reference id"} className={`${inputCls} sm:col-span-2`} />
                <button className={btnGhost}>Attach evidence</button>
              </form>
              {canDecide && (
                <form onSubmit={(e) => { e.preventDefault(); act(() => api.caseDecision(id, dec.decision, dec.rationale)); }} className="space-y-2 rounded-xl border border-white/[0.1] p-3">
                  <div className="text-xs font-semibold uppercase tracking-wider text-ink-500">Record decision (four-eyes: not the case opener)</div>
                  <div className="flex flex-wrap gap-2">
                    <select aria-label="Decision" value={dec.decision} onChange={(e) => setDec({ ...dec, decision: e.target.value })} className={`${inputCls} !w-auto`}><option value="confirmed_fraud">Confirmed fraud</option><option value="false_positive">False positive</option><option value="inconclusive">Inconclusive</option></select>
                    <input required minLength={10} aria-label="Rationale" value={dec.rationale} onChange={(e) => setDec({ ...dec, rationale: e.target.value })} placeholder="Rationale (min 10 chars)" className={`${inputCls} flex-1`} />
                    <button className={btnDanger}>Close case</button>
                  </div>
                </form>
              )}
            </div>
          )}
        </div>
      )}
    </Modal>
  );
}

function Cases({ role, creator, clearCreator }) {
  const [status, setStatus] = useState("");
  const [mine, setMine] = useState(false);
  const [q, setQ] = useState("");
  const l = useAsync(() => api.casesList({ status: status || undefined, mine: mine || undefined, q: q || undefined }), [status, mine, q]);
  const al = useAsync(() => api.fiAlerts({ status: "open", limit: 15 }));
  const [open, setOpen] = useState(null);
  const [mk, setMk] = useState(null);
  useEffect(() => { if (creator) setMk(creator); }, [creator]);
  return (
    <div className="space-y-4">
      <Card>
        <div className="flex flex-wrap items-center gap-3">
          <input aria-label="Search cases" placeholder="Search cases" value={q} onChange={(e) => setQ(e.target.value)} className={`${inputCls} !w-60`} />
          <select aria-label="Case status" value={status} onChange={(e) => setStatus(e.target.value)} className={`${inputCls} !w-52`}>
            <option value="">All statuses</option>{["open", "investigating", "escalated", "closed_confirmed_fraud", "closed_false_positive", "closed_inconclusive"].map((s) => <option key={s} value={s}>{s.replace(/_/g, " ")}</option>)}
          </select>
          <label className="flex items-center gap-2 text-sm"><input type="checkbox" checked={mine} onChange={(e) => setMine(e.target.checked)} />Assigned to me</label>
        </div>
      </Card>
      <div className="grid gap-5 lg:grid-cols-3">
        <Card title="Investigation cases" className="lg:col-span-2">
          {l.loading ? <Loading /> : (
            <ul className="space-y-2">
              {l.data?.map((c) => (
                <li key={c.id}>
                  <button onClick={() => setOpen(c.id)} className="w-full rounded-xl border border-white/[0.08] p-3 text-left hover:bg-white/[0.03]">
                    <div className="flex flex-wrap justify-between gap-2"><b className="font-mono">{c.case_ref}</b><span className="text-xs font-semibold uppercase">{c.status.replace(/_/g, " ")} · {c.priority}</span></div>
                    <div className="text-sm">{c.title}</div>
                    <div className="text-xs text-ink-500">{c.assigned_to?.name || "unassigned"} · updated {fmtDt(c.updated_at)}</div>
                  </button>
                </li>
              ))}
              {!l.data?.length && <p className="text-sm text-ink-500">No cases.</p>}
            </ul>
          )}
        </Card>
        <Card title="Open alerts (no case yet)">
          {al.loading ? <Loading /> : (
            <ul className="space-y-2">
              {al.data?.filter((a) => !a.case_id).slice(0, 10).map((a) => (
                <li key={a.id} className="rounded-xl border border-white/[0.08] p-2.5 text-sm">
                  <div className="flex items-center gap-2"><RiskBadge band={a.severity} /><span className="font-mono text-xs">{a.customer_ref}</span></div>
                  <div className="mt-1">{a.title}</div>
                  {role !== "compliance" && <button className="mt-1 text-xs underline" onClick={() => setMk({ alert: a })}>Open case</button>}
                </li>
              ))}
            </ul>
          )}
        </Card>
      </div>
      {open && <CaseDetail id={open} role={role} onClose={() => setOpen(null)} onChanged={() => { l.reload(); al.reload(); }} />}
      {mk && <CaseCreate alert={mk.alert} txn={mk.txn} onClose={() => { setMk(null); clearCreator(); }} onCreated={(c) => { setMk(null); clearCreator(); l.reload(); al.reload(); setOpen(c.id); }} />}
    </div>
  );
}

function Audit() {
  const [prefix, setPrefix] = useState("");
  const [page, setPage] = useState(1);
  const [ver, setVer] = useState(null);
  const a = useAsync(() => api.auditLog({ prefix: prefix || undefined, page, page_size: 25 }), [prefix, page]);
  const dec = useAsync(() => api.decisionsLog());
  const verify = async () => setVer((await api.auditVerify()).data);
  return (
    <div className="space-y-4">
      <Card title="Tamper-evident audit trail" action={<button className={btnGhost} onClick={verify}><ShieldCheck className="h-4 w-4" />Verify hash chain</button>}>
        {ver && <div className="mb-3" aria-live="polite"><Banner tone={ver.valid ? "good" : "bad"}>{ver.valid ? `Chain intact — ${ver.checked} entries verified.` : `CHAIN BROKEN at entry #${ver.broken_at_seq}: ${ver.reason}`}</Banner></div>}
        <select aria-label="Filter audit log" value={prefix} onChange={(e) => { setPrefix(e.target.value); setPage(1); }} className={`${inputCls} mb-3 !w-72`}>
          <option value="">All events</option><option value="access:">Access logs (views of sensitive data)</option><option value="case:">Case activity</option><option value="customer:">Customer actions</option>
          <option value="gateway:">Bank gateway calls</option><option value="admin:">Admin changes</option><option value="decision">KYC decisions</option><option value="login">Sign-ins</option>
        </select>
        {a.loading ? <Loading /> : (
          <div className="overflow-x-auto">
            <table className="w-full min-w-[720px] text-left text-sm">
              <thead className="text-xs uppercase text-ink-500"><tr><th className="py-2">#</th><th>When</th><th>Actor</th><th>Action</th><th>Detail</th><th>Hash</th></tr></thead>
              <tbody>
                {a.data?.items.map((r, i) => (
                  <tr key={`${r.seq}-${i}`} className="border-t border-white/[0.06] align-top">
                    <td className="py-2 font-mono text-xs">{r.seq ?? "—"}</td><td className="whitespace-nowrap">{fmtDt(r.at)}</td><td>{r.actor}</td>
                    <td className="font-mono text-xs">{r.action}</td><td className="max-w-md break-words text-xs text-ink-500">{r.detail}</td><td className="font-mono text-[10px] text-ink-500">{r.entry_hash}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
        <div className="mt-3 flex justify-between text-sm">
          <span className="text-ink-500">{a.data?.total ?? 0} entries</span>
          <div className="flex gap-2"><button className={btnGhost} disabled={page <= 1} onClick={() => setPage(page - 1)}>Previous</button><button className={btnGhost} disabled={!a.data || page * 25 >= a.data.total} onClick={() => setPage(page + 1)}>Next</button></div>
        </div>
      </Card>
      <Card title="Fraud decision history">
        {dec.loading ? <Loading /> : (
          <table className="w-full text-left text-sm">
            <thead className="text-xs uppercase text-ink-500"><tr><th className="py-2">Case</th><th>Customer</th><th>Decision</th><th>By</th><th>Rationale</th><th>Closed</th></tr></thead>
            <tbody>{dec.data?.map((d) => <tr key={d.case_ref} className="border-t border-white/[0.06]"><td className="py-2 font-mono text-xs">{d.case_ref}</td><td className="font-mono text-xs">{d.customer_ref}</td><td>{d.decision.replace("_", " ")}</td><td>{d.decided_by}</td><td className="max-w-xs text-xs text-ink-500">{d.rationale}</td><td>{fmtDt(d.closed_at)}</td></tr>)}</tbody>
          </table>
        )}
        {!dec.data?.length && !dec.loading && <p className="py-3 text-sm text-ink-500">No decisions recorded yet.</p>}
      </Card>
    </div>
  );
}

function AdminTab() {
  const staff = useAsync(() => api.staffList());
  const sim = useAsync(() => api.simStatus());
  const [nf, setNf] = useState({ full_name: "", email: "", role: "investigator", password: "" });
  const [msg, setMsg] = useState(null);
  const [err, setErr] = useState(null);
  const [busy, setBusy] = useState(false);
  const [seed, setSeed] = useState({ customers: 60, days: 45 });
  const [link, setLink] = useState("");
  const [conf, setConf] = useState("");
  const run = async (fn, ok) => {
    setErr(null); setMsg(null); setBusy(true);
    try { const r = await fn(); setMsg(typeof ok === "function" ? ok(r.data) : ok); staff.reload(); sim.reload(); } catch (e) { setErr(e); } finally { setBusy(false); }
  };
  return (
    <div className="grid gap-5 lg:grid-cols-2">
      <div className="lg:col-span-2"><ErrorBox error={err} />{msg && <Banner tone="good">{msg}</Banner>}</div>
      <Card title="Staff accounts (role-based access)">
        {staff.loading ? <Loading /> : (
          <ul className="mb-4 space-y-1 text-sm">{staff.data?.map((u) => <li key={u.id} className="flex justify-between border-b border-white/[0.06] py-1.5"><span>{u.name} <span className="text-ink-500">{u.email}</span></span><b className="text-xs uppercase">{u.role}</b></li>)}</ul>
        )}
        <form onSubmit={(e) => { e.preventDefault(); run(() => api.staffCreate(nf), "Staff account created."); }} className="grid gap-2">
          <input required aria-label="Full name" placeholder="Full name" value={nf.full_name} onChange={(e) => setNf({ ...nf, full_name: e.target.value })} className={inputCls} />
          <input required type="email" aria-label="E-mail" placeholder="E-mail" value={nf.email} onChange={(e) => setNf({ ...nf, email: e.target.value })} className={inputCls} />
          <select aria-label="Role" value={nf.role} onChange={(e) => setNf({ ...nf, role: e.target.value })} className={inputCls}>{["investigator", "reviewer", "compliance", "admin"].map((r) => <option key={r}>{r}</option>)}</select>
          <input required type="password" aria-label="Initial password" placeholder="Initial password (10+ chars, mixed case, digit)" autoComplete="new-password" value={nf.password} onChange={(e) => setNf({ ...nf, password: e.target.value })} className={inputCls} />
          <button disabled={busy} className={btnPrimary}>Create staff account</button>
        </form>
      </Card>
      <Card title="Simulation environment (synthetic data)">
        <Banner tone="warn">Everything seeded here is <b>fictional and flagged simulated</b>. It never touches the production bank integration and is disabled when SECURIX_ENV=production.</Banner>
        {sim.data && <p className="my-3 text-sm">Simulated txns: <b>{sim.data.simulated_transactions}</b> · real: <b>{sim.data.real_transactions}</b></p>}
        <div className="grid grid-cols-2 gap-2">
          <Field label="Customers"><input type="number" min="10" max="200" value={seed.customers} onChange={(e) => setSeed({ ...seed, customers: +e.target.value })} className={inputCls} /></Field>
          <Field label="Days"><input type="number" min="14" max="90" value={seed.days} onChange={(e) => setSeed({ ...seed, days: +e.target.value })} className={inputCls} /></Field>
        </div>
        <div className="mt-2 flex gap-2">
          <button disabled={busy} className={btnPrimary} onClick={() => run(() => api.simSeed(seed), (d) => `Seeded ${d.transactions} synthetic transactions, ${d.alerts} alerts.`)}>{busy ? "Working…" : "Seed synthetic data"}</button>
          <button disabled={busy} className={btnGhost} onClick={() => run(() => api.simWipe(), "Simulated data removed.")}>Wipe simulated data</button>
        </div>
        <div className="mt-4 space-y-2 border-t pt-3">
          <Field label="Link a registered customer login to a synthetic bank customer" hint="So the customer Security Centre has data to show.">
            <input type="email" placeholder="customer e-mail" value={link} onChange={(e) => setLink(e.target.value)} className={inputCls} />
          </Field>
          <button disabled={busy || !link} className={btnGhost} onClick={() => run(() => api.simLink(link), (d) => `Linked ${d.email} → ${d.customer_ref}`)}>Link customer</button>
        </div>
        <div className="mt-4 space-y-2 border-t pt-3">
          <Field label="Simulate the bank confirming a protection request" hint="Reference like SXP-2026-000001. Production uses the signed /bank/v1 callback.">
            <input value={conf} onChange={(e) => setConf(e.target.value)} className={inputCls} />
          </Field>
          <button disabled={busy || !conf} className={btnGhost} onClick={() => run(() => api.simBankConfirm(conf, "bank_confirmed"), "[SIMULATION] bank confirmation recorded.")}>Simulate bank confirmation</button>
        </div>
      </Card>
    </div>
  );
}

export default function FraudIntel() {
  const { user } = useAuth();
  const allowed = CAN[user.role] || ["overview"];
  const [tab, setTab] = useState("overview");
  const [creator, setCreator] = useState(null);
  const meta = {
    overview: ["Overview", LayoutDashboard], transactions: ["Transactions", Activity], network: ["Mule network", NetworkIcon], netintel: ["Fraud Network Intelligence", NetworkIcon], scam: ["ScamShield", ShieldCheck],
    kyc: ["KYC investigation", FileSearch], cases: ["Cases", FolderOpen], audit: ["Audit & compliance", ScrollText], admin: ["Admin", Settings2],
  };
  const tabs = allowed.map((id) => ({ id, label: meta[id][0] }));
  const openCase = (c) => {
    if (c.graph) {
      api.caseCreate({ title: `Mule-pattern review ${c.graph}`, priority: "high" })
        .then((r) => api.caseEvidence(r.data.id, { kind: "graph_snapshot", ref: c.graph, description: "Graph snapshot at time of review" }))
        .then(() => setTab("cases"))
        .catch((e) => window.alert(errMsg(e)));
    } else { setCreator(c); setTab("cases"); }
  };
  return (
    <div className="mx-auto max-w-[88rem] px-4 pb-20 pt-24 sm:px-6">
      <header className="mb-5">
        <h1 className="flex items-center gap-2 text-2xl font-semibold text-ink-50"><ShieldCheck className="h-6 w-6" aria-hidden="true" />Fraud Intelligence</h1>
        <p className="mt-1 text-sm text-ink-500">Signed in as <b>{user.full_name}</b> · role <b className="uppercase">{user.role}</b>. Every view of sensitive data is logged.</p>
      </header>
      <div className="space-y-5">
        <Tabs tabs={tabs} value={tab} onChange={setTab} />
        {tab === "overview" && <Overview />}
        {tab === "transactions" && <Transactions openCase={openCase} />}
        {tab === "network" && <Network openCase={openCase} />}
        {tab === "netintel" && <NetworkIntel openCase={openCase} />}
        {tab === "scam" && <ScamReview role={user.role} />}
        {tab === "kyc" && <Kyc role={user.role} />}
        {tab === "cases" && <Cases role={user.role} creator={creator} clearCreator={() => setCreator(null)} />}
        {tab === "audit" && <Audit />}
        {tab === "admin" && <AdminTab />}
      </div>
    </div>
  );
}
