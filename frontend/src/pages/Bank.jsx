import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { Landmark, ShieldCheck, CheckCircle2, Circle, Send, FlaskConical, Download, Trash2, Lock } from "lucide-react";
import { api } from "../api/client";
import { ScamAdvice, ScamQuestions } from "../components/fraud/scam";
import { apiError } from "../utils/apiError";
import { Banner, Card, ErrorBox, Field, Kpi, Loading, Modal, RiskBadge, Tabs, btnDanger, btnGhost, btnPrimary, fmtDt, inputCls, inr, useAsync } from "../components/fraud/ui";

const TABS = [
  { id: "home", label: "Home" }, { id: "pay", label: "Pay & transfer" }, { id: "statement", label: "Statement" },
  { id: "payees", label: "Payees" }, { id: "cards", label: "Cards" }, { id: "demo", label: "Demo lab" },
];
const STATUS_STYLE = {
  completed: ["Completed", "text-signal-emerald"], pending_confirmation: ["Needs your confirmation", "text-signal-amber"],
  held_for_review: ["Held for security review", "text-signal-crimson"], rejected: ["Blocked after review", "text-signal-crimson"], cancelled: ["Cancelled", "text-ink-500"],
};
const StatusPill = ({ s }) => { const [t, c] = STATUS_STYLE[s] || [s, "text-ink-500"]; return <span className={`text-xs font-semibold ${c}`}>{t}</span>; };

function DemoRibbon() {
  return (
    <div className="mb-4 flex flex-wrap items-center gap-x-3 gap-y-1 rounded-lg border border-accent/30 bg-accent/10 px-4 py-2 text-xs text-ink-100">
      <span className="font-bold uppercase tracking-wide text-accent">Demo bank</span>
      <span>All money, accounts and payees here are simulated. SECURIX's fraud checks run for real on every payment; nothing connects to a real bank.</span>
    </div>
  );
}

function PasswordModal({ title, onConfirm, onClose, busy, error, children }) {
  const [pw, setPw] = useState("");
  return (
    <Modal title={title} onClose={onClose}>
      {children}
      <form onSubmit={(e) => { e.preventDefault(); onConfirm(pw); }} className="mt-4 space-y-3">
        <Field label="Confirm with your password" hint="Extra confirmation for payments our system paused. (A real bank would use its own PIN, OTP or biometric step.)">
          <input type="password" autoComplete="current-password" required value={pw} onChange={(e) => setPw(e.target.value)} className={inputCls} />
        </Field>
        <ErrorBox error={error} />
        <div className="flex justify-end gap-2"><button type="button" onClick={onClose} className={btnGhost}>Back</button><button disabled={busy || !pw} className={btnPrimary}>Confirm payment</button></div>
      </form>
    </Modal>
  );
}

/* ------------------------------------------------------------ onboarding */
function Onboarding({ ov, reload }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const k = ov.kyc.status;
  const steps = [
    { label: "Create your login", done: true, text: "Done." },
    { label: "Verify your identity", done: k === "approved", text: k === "approved" ? "Identity verified." : ov.kyc.label + "." },
    { label: "Open your account", done: false, text: "Your savings account opens instantly once verification is approved." },
  ];
  const open = async () => {
    setBusy(true); setError("");
    try { await api.bankOpen(); reload(); } catch (e) { setError(apiError(e, "Could not open the account.")); } finally { setBusy(false); }
  };
  return (
    <Card title="Open your account">
      <ol className="space-y-4">
        {steps.map((s, i) => (
          <li key={s.label} className="flex items-start gap-3">
            {s.done ? <CheckCircle2 className="mt-0.5 h-5 w-5 text-signal-emerald" aria-hidden="true" /> : <Circle className="mt-0.5 h-5 w-5 text-ink-500" aria-hidden="true" />}
            <div><div className="text-sm font-semibold text-ink-50">{i + 1}. {s.label}</div><div className="text-sm text-ink-300">{s.text}</div></div>
          </li>
        ))}
      </ol>
      <ErrorBox error={error} />
      <div className="mt-5 flex flex-wrap gap-2">
        {k !== "approved" && <Link to="/verify" className={btnPrimary}>{k === "not_started" ? "Start identity verification" : "Continue verification"}</Link>}
        {k === "under_review" && <span className="self-center text-sm text-ink-300">A reviewer must approve it (staff: Fraud intelligence → KYC).</span>}
        <button onClick={open} disabled={busy || k !== "approved"} className={btnPrimary}>Open my account</button>
      </div>
    </Card>
  );
}

/* ------------------------------------------------------------ home */
function Home({ ov, reload, goTab }) {
  const a = ov.account;
  const [target, setTarget] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const confirm = async (pw) => {
    setBusy(true); setError("");
    try { await api.bankConfirm(target.payment_ref, pw); setTarget(null); reload(); } catch (e) { setError(apiError(e, "Could not confirm.")); } finally { setBusy(false); }
  };
  const cancel = async (p, notMe) => { try { await api.bankCancel(p.payment_ref, notMe); reload(); } catch (e) { setError(apiError(e, "Could not cancel.")); } };
  return (
    <div className="space-y-5">
      <div className="rounded-2xl bg-[#0a1f44] p-6 text-paper">
        <div className="flex flex-wrap items-start justify-between gap-4">
          <div>
            <div className="text-xs uppercase tracking-wide text-paper/60">Savings account · {a.masked}</div>
            <div className="mt-2 text-4xl font-bold tabular-nums">{inr(a.balance).replace("₹", "₹ ")}</div>
            <div className="mt-1 text-sm text-paper/70">Available balance (simulated)</div>
          </div>
          <div className="text-right text-sm text-paper/80">
            <div className="font-semibold">{a.holder}</div><div>A/C {a.account_no}</div><div>IFSC {a.ifsc}</div>
          </div>
        </div>
        <div className="mt-5 flex gap-2"><button onClick={() => goTab("pay")} className="inline-flex items-center gap-2 rounded-lg bg-paper px-4 py-2 text-sm font-semibold text-[#0a1f44]"><Send className="h-4 w-4" />Pay or transfer</button>
          <button onClick={() => goTab("statement")} className="rounded-lg border border-paper/40 px-4 py-2 text-sm font-semibold text-paper">View statement</button></div>
      </div>

      {ov.attention.length > 0 && (
        <Banner tone="warn">
          <div className="font-semibold">Needs your attention</div>
          {ov.attention.map((p) => (
            <div key={p.payment_ref} className="mt-3 rounded-lg bg-paper/70 p-3 text-sm text-ink-100">
              <div className="flex flex-wrap items-center justify-between gap-2"><span className="font-semibold">{inr(p.amount)} to {p.payee_name}</span><StatusPill s={p.status} /></div>
              <p className="mt-1">{p.explanation}</p>
              {p.case_ref && <p className="mt-1 text-xs text-ink-500">Reference {p.case_ref}. No money has left your account.</p>}
              <div className="mt-2 flex flex-wrap gap-2">
                {p.status === "pending_confirmation" && <button className={btnPrimary} onClick={() => { setError(""); setTarget(p); }}>It's genuine — confirm</button>}
                <button className={btnGhost} onClick={() => cancel(p, false)}>Cancel payment</button>
                <button className={btnDanger} onClick={() => cancel(p, true)}>This wasn't me</button>
              </div>
            </div>
          ))}
        </Banner>
      )}

      <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
        <Kpi label="Spent today" value={inr(ov.spent_today)} hint={`of ${inr(a.daily_limit)} limit`} />
        <Kpi label="Open security alerts" value={ov.security.open_alerts} />
        <Kpi label="This device" value={ov.security.this_device_trusted ? "Trusted" : ov.security.this_device_known ? "Known" : "New"} />
        <Kpi label="Cards" value={ov.cards.length} hint={ov.cards[0] ? ov.cards[0].status : ""} />
      </div>

      <Card title="Recent transactions" action={<button className="text-xs underline" onClick={() => goTab("statement")}>See all</button>}>
        <Txns rows={ov.recent} />
      </Card>
      <p className="flex items-center gap-2 text-xs text-ink-500"><ShieldCheck className="h-4 w-4" aria-hidden="true" />Protected by SECURIX. We never ask for your PIN or OTP. <Link to="/security" className="underline">Open Security Centre</Link></p>
      {target && <PasswordModal title="Confirm this payment" onConfirm={confirm} onClose={() => setTarget(null)} busy={busy} error={error}>
        <p className="text-sm text-ink-100">{inr(target.amount)} to <b>{target.payee_name}</b>.</p><p className="mt-2 text-sm text-ink-300">{target.explanation}</p></PasswordModal>}
    </div>
  );
}

function Txns({ rows }) {
  if (!rows.length) return <p className="text-sm text-ink-500">No transactions yet.</p>;
  return (
    <div className="overflow-x-auto">
      <table className="w-full text-sm">
        <thead><tr className="text-left text-xs uppercase tracking-wide text-ink-500"><th className="py-2 pr-3">Date</th><th className="pr-3">Description</th><th className="pr-3 text-right">Debit</th><th className="pr-3 text-right">Credit</th><th className="text-right">Balance</th></tr></thead>
        <tbody>
          {rows.map((r) => (
            <tr key={r.id} className="border-t border-white/[0.08]">
              <td className="whitespace-nowrap py-2 pr-3 text-ink-300">{fmtDt(r.ts)}</td><td className="pr-3 text-ink-100">{r.description}</td>
              <td className="pr-3 text-right tabular-nums text-signal-crimson">{r.debit ? inr(r.debit) : ""}</td>
              <td className="pr-3 text-right tabular-nums text-signal-emerald">{r.credit ? inr(r.credit) : ""}</td>
              <td className="text-right tabular-nums text-ink-100">{inr(r.balance)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

/* ------------------------------------------------------------ pay */
function Outcome({ r, onChanged }) {
  const [pwOpen, setPwOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [cur, setCur] = useState(r);
  useEffect(() => setCur(r), [r]);
  const tone = cur.status === "completed" ? "good" : cur.status === "pending_confirmation" ? "warn" : cur.status === "held_for_review" || cur.status === "rejected" ? "bad" : "info";
  const confirm = async (pw) => {
    setBusy(true); setError("");
    try { const res = await api.bankConfirm(cur.payment_ref, pw); setCur({ ...cur, ...res.data }); setPwOpen(false); onChanged(); } catch (e) { setError(apiError(e, "Could not confirm.")); } finally { setBusy(false); }
  };
  const cancel = async (notMe) => { try { const res = await api.bankCancel(cur.payment_ref, notMe); setCur({ ...cur, ...res.data }); onChanged(); } catch (e) { setError(apiError(e, "Could not cancel.")); } };
  return (
    <Banner tone={tone}>
      <div className="flex flex-wrap items-center justify-between gap-2"><span className="font-semibold">{cur.message}</span><span className="flex items-center gap-2"><RiskBadge band={cur.risk_band} score={cur.risk_score} /></span></div>
      <p className="mt-2 text-sm">{cur.explanation}</p>
      {cur.indicators?.length > 0 && (
        <ul className="mt-2 list-disc space-y-1 pl-5 text-sm">{cur.indicators.slice(0, 5).map((i) => <li key={i.code}><b>{i.label}</b>{i.evidence ? <span className="text-ink-500"> — {i.evidence}</span> : null}</li>)}</ul>
      )}
      {cur.case_ref && <p className="mt-2 text-xs">Case reference <b>{cur.case_ref}</b>: our fraud team has been notified. The payment is held and no money has left your account.</p>}
      {cur.resolution_note && <p className="mt-2 text-sm font-medium">{cur.resolution_note}</p>}
      {cur.scamshield && cur.scamshield.action !== "allow" && ["pending_confirmation", "held_for_review"].includes(cur.status) && <ScamAdvice s={cur.scamshield} />}
      <p className="mt-2 text-xs text-ink-500">{cur.policy_note || "SECURIX recommends; the bank's policy and its staff decide."}</p>
      {["pending_confirmation", "held_for_review"].includes(cur.status) && (
        <div className="mt-3 flex flex-wrap gap-2">
          {cur.status === "pending_confirmation" && <button className={btnPrimary} onClick={() => { setError(""); setPwOpen(true); }}><Lock className="h-4 w-4" />I know this person — confirm</button>}
          <button className={btnGhost} onClick={() => cancel(false)}>Cancel payment</button>
          <button className={btnDanger} onClick={() => cancel(true)}>This wasn't me</button>
        </div>
      )}
      <ErrorBox error={error && !pwOpen ? error : null} />
      {pwOpen && <PasswordModal title="Confirm this payment" onConfirm={confirm} onClose={() => setPwOpen(false)} busy={busy} error={error}><p className="text-sm text-ink-100">{inr(cur.amount)} to <b>{cur.payee_name}</b>.</p></PasswordModal>}
    </Banner>
  );
}

function Pay({ onChanged }) {
  const payees = useAsync(() => api.bankPayees());
  const [form, setForm] = useState({ payee_id: "", amount: "", channel: "upi", remark: "", asked_by_stranger: false, feeling_rushed: false, on_call: false });
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [result, setResult] = useState(null);
  const submit = async (e) => {
    e.preventDefault(); setBusy(true); setError(""); setResult(null);
    try { const r = await api.bankPay({ ...form, amount: Number(form.amount) }); setResult(r.data); onChanged(); } catch (err) { setError(apiError(err, "Payment failed.")); } finally { setBusy(false); }
  };
  if (payees.loading) return <Loading />;
  const list = payees.data || [];
  return (
    <div className="grid gap-5 lg:grid-cols-[1fr_1.2fr]">
      <Card title="Send money">
        {list.length === 0 ? <p className="text-sm text-ink-300">Add a payee first (Payees tab), or try the Demo lab.</p> : (
          <form onSubmit={submit} className="space-y-3">
            <Field label="Pay to"><select required className={inputCls} value={form.payee_id} onChange={(e) => setForm({ ...form, payee_id: e.target.value })}>
              <option value="">Choose a payee…</option>{list.map((p) => <option key={p.id} value={p.id}>{p.name} · {p.masked}</option>)}</select></Field>
            <div className="grid grid-cols-2 gap-3">
              <Field label="Amount (₹)"><input required type="number" min="1" max="1000000" step="0.01" className={inputCls} value={form.amount} onChange={(e) => setForm({ ...form, amount: e.target.value })} /></Field>
              <Field label="Mode"><select className={inputCls} value={form.channel} onChange={(e) => setForm({ ...form, channel: e.target.value })}><option value="upi">UPI</option><option value="imps">IMPS</option><option value="neft">NEFT</option><option value="rtgs">RTGS</option></select></Field>
            </div>
            <Field label="Remark (optional)"><input maxLength={120} className={inputCls} value={form.remark} onChange={(e) => setForm({ ...form, remark: e.target.value })} /></Field>
            <ScamQuestions form={form} setForm={setForm} />
            <ErrorBox error={error} />
            <button disabled={busy || !form.payee_id || !form.amount} className={btnPrimary}><Send className="h-4 w-4" />{busy ? "Checking safety…" : "Pay now"}</button>
          </form>
        )}
        <p className="mt-3 text-xs text-ink-500">Every payment is risk-checked before it leaves your account. Money is simulated.</p>
      </Card>
      <div>{result ? <Outcome r={result} onChanged={onChanged} /> : <Card title="What happens when you press Pay"><ul className="list-disc space-y-2 pl-5 text-sm text-ink-300">
        <li><b className="text-ink-100">Low risk:</b> the payment goes through immediately.</li>
        <li><b className="text-ink-100">Medium risk:</b> we show a scam warning and ask you to confirm with your password.</li>
        <li><b className="text-ink-100">High risk:</b> the payment is held, a fraud investigator is alerted, and you are told why. No money moves until they decide.</li></ul></Card>}</div>
    </div>
  );
}

/* ------------------------------------------------------------ statement */
function Statement() {
  const [q, setQ] = useState("");
  const [applied, setApplied] = useState("");
  const st = useAsync(() => api.bankStatement(applied), [applied]);
  const csv = async () => {
    const r = await api.bankStatementCsv();
    const url = URL.createObjectURL(r.data);
    const a = document.createElement("a"); a.href = url; a.download = "securix-demo-statement.csv"; a.click(); URL.revokeObjectURL(url);
  };
  return (
    <Card title="Account statement" action={<button className={btnGhost} onClick={csv}><Download className="h-4 w-4" />Download CSV</button>}>
      <form onSubmit={(e) => { e.preventDefault(); setApplied(q); }} className="mb-3 flex gap-2">
        <input className={inputCls} placeholder="Search description or reference" value={q} onChange={(e) => setQ(e.target.value)} /><button className={btnGhost}>Search</button></form>
      {st.loading ? <Loading /> : st.error ? <ErrorBox error={st.error} onRetry={st.reload} /> : <Txns rows={st.data} />}
    </Card>
  );
}

/* ------------------------------------------------------------ payees */
function Payees() {
  const list = useAsync(() => api.bankPayees());
  const [form, setForm] = useState({ name: "", account_no: "" });
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [res, setRes] = useState(null);
  const add = async (e) => {
    e.preventDefault(); setBusy(true); setError(""); setRes(null);
    try { const r = await api.bankAddPayee(form); setRes(r.data); setForm({ name: "", account_no: "" }); list.reload(); } catch (err) { setError(apiError(err, "Could not add the payee.")); } finally { setBusy(false); }
  };
  const remove = async (id) => { await api.bankRemovePayee(id); list.reload(); };
  return (
    <div className="grid gap-5 lg:grid-cols-2">
      <Card title="Add a payee">
        <form onSubmit={add} className="space-y-3">
          <Field label="Payee name"><input required minLength={2} className={inputCls} value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} /></Field>
          <Field label="Account number" hint="Another demo customer's number starts with SXB. Try any 6-20 letters/digits for an external payee."><input required className={inputCls} value={form.account_no} onChange={(e) => setForm({ ...form, account_no: e.target.value })} /></Field>
          <ErrorBox error={error} />
          <button disabled={busy} className={btnPrimary}>Add payee</button>
        </form>
        {res && <div className="mt-4"><Banner tone={res.risk_band === "low" ? "good" : res.risk_band === "medium" ? "warn" : "bad"}>
          <div className="flex items-center gap-2 font-semibold">Payee added <RiskBadge band={res.risk_band} /></div>
          {res.warnings.length > 0 ? <ul className="mt-2 list-disc pl-5 text-sm">{res.warnings.map((w) => <li key={w}>{w}</li>)}</ul> : <p className="mt-1 text-sm">No concerns found for this account.</p>}
        </Banner></div>}
      </Card>
      <Card title="Your payees">
        {list.loading ? <Loading /> : (list.data || []).length === 0 ? <p className="text-sm text-ink-500">No payees yet.</p> : (
          <ul className="divide-y divide-white/[0.08]">{list.data.map((p) => (
            <li key={p.id} className="flex items-center justify-between gap-3 py-3 text-sm"><div><div className="font-semibold text-ink-50">{p.name}</div>
              <div className="text-xs text-ink-500">{p.masked}{p.internal ? ` · Demo Bank customer ${p.verified_name || ""}` : ""} · added {fmtDt(p.added_at)}</div></div>
              <button aria-label={`Remove ${p.name}`} className={btnGhost} onClick={() => remove(p.id)}><Trash2 className="h-4 w-4" /></button></li>))}</ul>)}
      </Card>
    </div>
  );
}

/* ------------------------------------------------------------ cards */
function Cards() {
  const cards = useAsync(() => api.bankCards());
  const act = async (id, action) => { await api.bankCardAction(id, action); cards.reload(); };
  if (cards.loading) return <Loading />;
  return (
    <div className="grid gap-5 md:grid-cols-2">
      {(cards.data || []).map((c) => (
        <div key={c.id} className="space-y-3">
          <div className={`rounded-2xl p-5 text-paper ${c.status === "active" ? "bg-gradient-to-br from-[#0a1f44] to-[#0b57d0]" : "bg-slate-500"}`}>
            <div className="flex justify-between text-xs uppercase tracking-wide text-paper/70"><span>SECURIX Demo Bank</span><span>{c.network} {c.kind}</span></div>
            <div className="mt-8 font-mono text-lg tracking-widest">{c.masked}</div>
            <div className="mt-4 text-xs text-paper/70">{c.status === "active" ? "Active" : "Blocked"} · limit {inr(c.daily_limit)}/day</div>
          </div>
          <Card title="Card controls">
            <div className="space-y-2 text-sm">
              <button className={c.status === "active" ? btnDanger : btnPrimary} onClick={() => act(c.id, c.status === "active" ? "block" : "unblock")}>{c.status === "active" ? "Block card" : "Unblock card"}</button>
              <label className="flex items-center justify-between"><span>Online payments</span><input type="checkbox" checked={c.online_enabled} onChange={(e) => act(c.id, e.target.checked ? "online_on" : "online_off")} /></label>
              <label className="flex items-center justify-between"><span>International use</span><input type="checkbox" checked={c.international_enabled} onChange={(e) => act(c.id, e.target.checked ? "international_on" : "international_off")} /></label>
            </div>
          </Card>
        </div>
      ))}
    </div>
  );
}

/* ------------------------------------------------------------ demo lab */
function DemoLab({ onChanged }) {
  const sc = useAsync(() => api.bankScenarios());
  const [running, setRunning] = useState("");
  const [out, setOut] = useState(null);
  const [error, setError] = useState("");
  const run = async (key) => {
    setRunning(key); setError(""); setOut(null);
    try { const r = await api.bankRunScenario(key); setOut(r.data); onChanged(); } catch (e) { setError(apiError(e, "Scenario failed.")); } finally { setRunning(""); }
  };
  const reset = async () => { await api.bankReset(); setOut(null); onChanged(); };
  if (sc.loading) return <Loading />;
  return (
    <div className="space-y-5">
      <Banner tone="info">Each story runs a real payment through SECURIX's live risk engine using clearly simulated data. Watch what the customer sees here, and open <b>Fraud intelligence → Cases</b> as a staff admin in another window to see the investigator's side.</Banner>
      <div className="grid gap-4 md:grid-cols-2">
        {(sc.data || []).map((s) => (
          <Card key={s.key} title={s.title}>
            <p className="text-sm text-ink-100">{s.story}</p><p className="mt-2 text-xs text-ink-500">{s.teaches}</p>
            <button disabled={!!running} onClick={() => run(s.key)} className={`${btnPrimary} mt-3`}><FlaskConical className="h-4 w-4" />{running === s.key ? "Running…" : "Run this story"}</button>
          </Card>
        ))}
      </div>
      <ErrorBox error={error} />
      {out && (
        <Card title={`Result: ${out.scenario.title}`}>
          <Outcome r={out.result} onChanged={onChanged} />
          {out.steps.length > 1 && <p className="mt-3 text-sm text-ink-300">Steps: {out.steps.map((s, i) => `#${i + 1} ${s.risk_band}`).join(" → ")}</p>}
          <div className="mt-3 grid gap-3 text-sm sm:grid-cols-2">
            <div className="rounded-lg border border-white/[0.1] p-3"><div className="text-xs font-semibold uppercase text-ink-500">Customer sees</div><p className="mt-1 text-ink-100">{out.customer_sees}</p></div>
            <div className="rounded-lg border border-white/[0.1] p-3"><div className="text-xs font-semibold uppercase text-ink-500">Staff sees</div><p className="mt-1 text-ink-100">{out.staff_sees}{out.case_ref ? ` Case ${out.case_ref}.` : ""}</p></div>
          </div>
        </Card>
      )}
      <div className="flex justify-end"><button className={btnGhost} onClick={reset}>Reset my demo (balance & history)</button></div>
    </div>
  );
}

/* ------------------------------------------------------------ page */
export default function Bank() {
  const ov = useAsync(() => api.bankOverview());
  const [tab, setTab] = useState("home");
  return (
    <div className="mx-auto max-w-6xl px-4 py-8 sm:px-6">
      <div className="mb-3 flex items-center gap-3"><Landmark className="h-7 w-7 text-accent" aria-hidden="true" />
        <div><h1 className="text-2xl font-bold text-ink-50">Net banking</h1><p className="text-sm text-ink-500">SECURIX Demo Bank · fraud protection built into every payment</p></div></div>
      <DemoRibbon />
      {ov.loading && !ov.data ? <Loading /> : ov.error ? <ErrorBox error={ov.error} onRetry={ov.reload} /> : !ov.data.account ? (
        <Onboarding ov={ov.data} reload={ov.reload} />
      ) : (
        <>
          <Tabs tabs={TABS} value={tab} onChange={setTab} />
          <div className="mt-5">
            {tab === "home" && <Home ov={ov.data} reload={ov.reload} goTab={setTab} />}
            {tab === "pay" && <Pay onChanged={ov.reload} />}
            {tab === "statement" && <Statement key={ov.data.account.balance} />}
            {tab === "payees" && <Payees />}
            {tab === "cards" && <Cards />}
            {tab === "demo" && <DemoLab onChanged={ov.reload} />}
          </div>
        </>
      )}
    </div>
  );
}
