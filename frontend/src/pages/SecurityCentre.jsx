import { useEffect, useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { ShieldCheck, ShieldAlert, Eye, Smartphone, LifeBuoy, FileWarning, Lock, CheckCircle2 } from "lucide-react";
import { api } from "../api/client";
import { Banner, Card, ErrorBox, Field, Kpi, Loading, Modal, RiskBadge, Tabs, btnDanger, btnGhost, btnPrimary, fmtDt, inputCls, inr, useAsync } from "../components/fraud/ui";

const STATUS = {
  secure: { Icon: ShieldCheck, text: "Your account looks secure", tone: "good" },
  watch: { Icon: Eye, text: "Worth a quick look", tone: "warn" },
  attention: { Icon: ShieldAlert, text: "Action needed", tone: "bad" },
};
const CATEGORIES = [
  ["unauthorized_transfer", "Money sent that I did not authorise"], ["upi_scam", "UPI / QR / collect-request scam"], ["phishing", "Phishing, fake website or SMS link"],
  ["fake_support_call", "Fake bank / support call or screen-sharing"], ["identity_theft", "Identity theft"], ["suspicious_login", "Suspicious login or password change"],
  ["card_fraud", "Card fraud"], ["other", "Something else"],
];
const PROTECT = {
  account_hold: { title: "Hold my account", text: "Ask the bank to place a security hold on your account." },
  txn_restriction: { title: "Restrict payments", text: "Ask the bank to temporarily stop outgoing payments." },
  card_block: { title: "Block my card", text: "Ask the bank to block your debit/credit card." },
};
const PROT_STATUS = {
  submitted: "Submitted — waiting for the bank to pick it up", sent_to_bank: "Sent to the bank — not active until they confirm",
  bank_confirmed: "Confirmed by your bank — protection is active", bank_declined: "Bank could not apply this — contact your bank",
};

function PasswordPrompt({ title, onConfirm, onClose, busy, error, children }) {
  const [pw, setPw] = useState("");
  return (
    <Modal title={title} onClose={onClose}>
      {children}
      <form onSubmit={(e) => { e.preventDefault(); onConfirm(pw); }} className="mt-4 space-y-3">
        <Field label="Confirm with your password" hint="Sensitive actions need re-authentication. (In the bank app this is your bank's own PIN/OTP/biometric step.)">
          <input type="password" autoComplete="current-password" required value={pw} onChange={(e) => setPw(e.target.value)} className={inputCls} />
        </Field>
        <ErrorBox error={error} />
        <div className="flex justify-end gap-2"><button type="button" onClick={onClose} className={btnGhost}>Cancel</button><button disabled={busy || !pw} className={btnPrimary}>Confirm</button></div>
      </form>
    </Modal>
  );
}

function Overview({ goTab }) {
  const ov = useAsync(() => api.scOverview());
  const pay = useAsync(() => api.scRecentPayments());
  if (ov.loading) return <Loading />;
  if (ov.error) return <ErrorBox error={ov.error} onRetry={ov.reload} />;
  const o = ov.data, st = STATUS[o.status];
  return (
    <div className="space-y-5">
      <Banner tone={st.tone}><span className="flex items-center gap-2 font-semibold"><st.Icon className="h-5 w-5" aria-hidden="true" />{st.text}</span><span className="mt-1 block">{o.risk.explanation}</span></Banner>
      <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
        <Kpi label="Open alerts" value={o.open_alerts} /><Kpi label="Devices" value={o.devices.total} hint={`${o.devices.unconfirmed} not confirmed`} />
        <Kpi label="Identity" value={o.identity.status.replace("_", " ")} /><Kpi label="Account risk" value={<RiskBadge band={o.risk.band} />} />
      </div>
      <Card title="What to do next">
        <ul className="space-y-2">
          {o.recommendations.map((r) => (
            <li key={r.id} className="flex items-start gap-2 text-sm text-ink-100"><CheckCircle2 className="mt-0.5 h-4 w-4 shrink-0 text-ink-500" aria-hidden="true" />
              <span>{r.text}{r.id === "review_alerts" && <button className="ml-2 underline" onClick={() => goTab("alerts")}>Review</button>}
                {r.id === "review_devices" && <button className="ml-2 underline" onClick={() => goTab("devices")}>Review</button>}
                {r.id === "complete_kyc" && <Link className="ml-2 underline" to="/verify">Verify now</Link>}</span></li>))}
        </ul>
      </Card>
      <Card title="Recent payments we checked">
        {pay.loading ? <Loading /> : (
          <div className="overflow-x-auto"><table className="w-full text-left text-sm"><thead className="text-xs uppercase text-ink-500"><tr><th className="py-2">When</th><th>To</th><th>Amount</th><th>Check</th></tr></thead>
            <tbody>{(pay.data || []).map((p) => <tr key={p.txn_ref} className="border-t border-white/[0.06]"><td className="py-2">{fmtDt(p.ts)}</td><td>{p.payee}</td><td>{inr(p.amount)}</td><td>{p.risk_band ? <RiskBadge band={p.risk_band} /> : "—"}</td></tr>)}</tbody></table>
            {!pay.data?.length && <p className="py-4 text-sm text-ink-500">No payments yet.</p>}</div>)}
      </Card>
    </div>
  );
}

function Alerts({ goTab }) {
  const al = useAsync(() => api.scAlerts());
  const [busy, setBusy] = useState(null), [msg, setMsg] = useState(null), [err, setErr] = useState(null);
  const respond = async (id, response) => {
    setBusy(id); setErr(null);
    try { const r = await api.scRespondAlert(id, response); setMsg(response === "not_me" ? { ...r.data } : { ok: true }); al.reload(); } catch (e) { setErr(e); } finally { setBusy(null); }
  };
  if (al.loading) return <Loading />;
  return (
    <div className="space-y-4">
      <ErrorBox error={al.error || err} />
      {msg?.report_reference && <Banner tone="warn"><div aria-live="polite"><b>We opened fraud report {msg.report_reference}.</b> {msg.next_step} <button className="underline" onClick={() => goTab("emergency")}>Go to Emergency protection</button></div></Banner>}
      {!al.data?.length && <Card><p className="text-sm text-ink-500">No security alerts. We'll tell you here if something looks unusual.</p></Card>}
      {al.data?.map((a) => (
        <Card key={a.id}>
          <div className="flex flex-wrap items-center gap-2"><RiskBadge band={a.severity} /><h3 className="font-semibold text-ink-50">{a.title}</h3>{a.simulated && <span className="rounded bg-ink-300/15 px-2 py-0.5 text-[10px] font-mono uppercase">simulated data</span>}</div>
          <p className="mt-2 text-sm text-ink-100">{a.message}</p>
          {a.why?.length > 0 && <div className="mt-3"><div className="text-xs font-semibold uppercase tracking-wider text-ink-500">Why we flagged it</div><ul className="mt-1 list-disc pl-5 text-sm text-ink-100">{a.why.map((w, i) => <li key={i}>{w.label}{w.detail ? <span className="text-ink-500"> — {w.detail}</span> : null}</li>)}</ul></div>}
          <div className="mt-3 flex flex-wrap items-center gap-2 text-xs text-ink-500"><span>{fmtDt(a.created_at)}</span>
            {a.status === "open" ? (<><button disabled={busy === a.id} onClick={() => respond(a.id, "me")} className={btnGhost}>This was me</button><button disabled={busy === a.id} onClick={() => respond(a.id, "not_me")} className={btnDanger}>This wasn't me</button></>)
              : <span className="rounded-full bg-white/[0.06] px-2.5 py-1 font-medium text-ink-100">{a.status === "acknowledged_ok" ? "You confirmed this was you" : a.status === "reported_not_me" ? "Reported — under investigation" : "Closed"}</span>}</div>
        </Card>))}
    </div>
  );
}

function Devices() {
  const d = useAsync(() => api.scDevices());
  const [act, setAct] = useState(null), [busy, setBusy] = useState(false), [err, setErr] = useState(null), [note, setNote] = useState(null);
  const run = async (pw) => {
    setBusy(true); setErr(null);
    try {
      const r = act.kind === "remove" ? await api.scRemoveDevice(act.id, pw) : await api.scTrustDevice(act.id, pw);
      if (act.kind === "remove") setNote(r.data.note);
      setAct(null); d.reload();
    } catch (e) { setErr(e); } finally { setBusy(false); }
  };
  if (d.loading) return <Loading />;
  return (
    <div className="space-y-4">
      <ErrorBox error={d.error} />{note && <Banner tone="info">{note}</Banner>}
      {d.data?.map((x) => (
        <Card key={x.id}><div className="flex flex-wrap items-center justify-between gap-3">
          <div><div className="flex items-center gap-2 font-semibold text-ink-50"><Smartphone className="h-4 w-4" aria-hidden="true" />{x.label} <span className="font-mono text-xs text-ink-500">…{x.device_hash_tail}</span></div>
            <div className="mt-1 text-xs text-ink-500">First seen {fmtDt(x.first_seen)} · last active {fmtDt(x.last_seen)}</div></div>
          <div className="flex items-center gap-2">
            {x.revoked ? <span className="text-sm text-ink-500">Removed</span> : x.trusted ? <span className="rounded-full bg-signal-emerald/10 px-2.5 py-1 text-xs font-semibold text-signal-emerald ring-1 ring-signal-emerald/30">✓ Trusted</span>
              : <><span className="rounded-full bg-signal-amber/10 px-2.5 py-1 text-xs font-semibold text-signal-amber ring-1 ring-signal-amber/30">▲ Not confirmed</span><button className={btnGhost} onClick={() => setAct({ kind: "trust", id: x.id })}>It's mine</button></>}
            {!x.revoked && <button className={btnGhost} onClick={() => setAct({ kind: "remove", id: x.id })}>Remove</button>}
          </div></div></Card>))}
      {act && <PasswordPrompt title={act.kind === "remove" ? "Remove this device?" : "Mark this device as yours?"} busy={busy} error={err} onClose={() => { setAct(null); setErr(null); }} onConfirm={run}>
        <p className="text-sm text-ink-100">{act.kind === "remove" ? "It will no longer be treated as yours. We will also ask your bank to end any live sessions on it." : "Only do this if you recognise the device."}</p></PasswordPrompt>}
    </div>
  );
}

function Activity_() {
  const a = useAsync(() => api.scLoginActivity()), b = useAsync(() => api.scBeneficiaryWarnings());
  return (
    <div className="space-y-5">
      <Card title="Payee warnings">{b.loading ? <Loading /> : !b.data?.length ? <p className="text-sm text-ink-500">None of your saved payees look unusual.</p> :
        <ul className="space-y-2">{b.data.map((w, i) => <li key={i} className="flex flex-wrap items-start gap-2 text-sm"><RiskBadge band={w.band} /><span><b>{w.payee}</b> — {w.reasons.join("; ")}</span></li>)}</ul>}</Card>
      <Card title="Sign-in activity">{a.loading ? <Loading /> : (<div className="overflow-x-auto"><table className="w-full text-left text-sm"><thead className="text-xs uppercase text-ink-500"><tr><th className="py-2">When</th><th>Event</th><th>Where</th><th>Result</th><th>Check</th></tr></thead>
        <tbody>{a.data?.map((r) => <tr key={r.id} className="border-t border-white/[0.06]"><td className="py-2">{fmtDt(r.ts)}</td><td>{r.event_type.replace(/_/g, " ")}</td><td>{r.city || "—"}</td><td>{r.success ? "Success" : "Failed"}</td><td>{r.risk_band ? <RiskBadge band={r.risk_band} /> : "—"}{r.reasons?.length ? <div className="mt-1 text-xs text-ink-500">{r.reasons.join("; ")}</div> : null}</td></tr>)}</tbody></table></div>)}</Card>
    </div>
  );
}

function ReportFraud() {
  const [f, setF] = useState({ category: "", description: "", amount: "", txn_ref: "" });
  const [tri, setTri] = useState(null), [res, setRes] = useState(null), [err, setErr] = useState(null), [busy, setBusy] = useState(false);
  const hist = useAsync(() => api.scReports());
  useEffect(() => {
    if (f.description.trim().length < 15) { setTri(null); return; }
    const t = setTimeout(() => api.scTriage(f.description, f.amount ? Number(f.amount) : null).then((r) => setTri(r.data)).catch(() => {}), 500);
    return () => clearTimeout(t);
  }, [f.description, f.amount]);
  const submit = async (e) => {
    e.preventDefault(); setBusy(true); setErr(null);
    try { const r = await api.scReport({ category: f.category || null, description: f.description, amount: f.amount ? Number(f.amount) : null, txn_ref: f.txn_ref || null }); setRes(r.data); hist.reload(); setF({ category: "", description: "", amount: "", txn_ref: "" }); }
    catch (e2) { setErr(e2); } finally { setBusy(false); }
  };
  return (
    <div className="grid gap-5 lg:grid-cols-2">
      <Card title="Report fraud">
        <form onSubmit={submit} className="space-y-3">
          <Field label="What happened?"><textarea required minLength={10} rows={5} value={f.description} onChange={(e) => setF({ ...f, description: e.target.value })} className={inputCls} placeholder="Describe what happened, when, and how you were contacted." /></Field>
          {tri && <Banner tone={tri.urgency === "normal" ? "info" : "warn"}><div aria-live="polite">Looks like: <b>{tri.label}</b>{tri.urgency !== "normal" && <> · urgency <b>{tri.urgency}</b></>}. <span className="text-ink-500">(Automatic suggestion — you can change it.)</span>
            <ul className="mt-1 list-disc pl-5">{tri.advice.map((a, i) => <li key={i}>{a}</li>)}</ul></div></Banner>}
          <Field label="Category"><select value={f.category} onChange={(e) => setF({ ...f, category: e.target.value })} className={inputCls}><option value="">Let SECURIX suggest</option>{CATEGORIES.map(([v, l]) => <option key={v} value={v}>{l}</option>)}</select></Field>
          <div className="grid grid-cols-2 gap-3"><Field label="Amount lost (₹), if any"><input type="number" min="0" value={f.amount} onChange={(e) => setF({ ...f, amount: e.target.value })} className={inputCls} /></Field>
            <Field label="Payment reference, if known"><input value={f.txn_ref} maxLength={64} onChange={(e) => setF({ ...f, txn_ref: e.target.value })} className={inputCls} /></Field></div>
          <ErrorBox error={err} />
          <button disabled={busy} className={btnPrimary}><FileWarning className="h-4 w-4" />Submit report</button>
        </form>
        {res && <div className="mt-4" aria-live="polite"><Banner tone="good"><b>Reference {res.reference}</b> · {res.category_label} · {res.status.replace("_", " ")}<ul className="mt-1 list-disc pl-5">{res.advice.map((a, i) => <li key={i}>{a}</li>)}</ul></Banner></div>}
      </Card>
      <Card title="My reports & complaint tracking">
        {hist.loading ? <Loading /> : !hist.data?.length ? <p className="text-sm text-ink-500">You haven't reported anything.</p> :
          <ul className="space-y-3">{hist.data.map((r) => <li key={r.reference} className="rounded-xl border border-white/[0.08] p-3 text-sm"><div className="flex flex-wrap justify-between gap-2"><b className="font-mono">{r.reference}</b><span className="rounded-full bg-white/[0.06] px-2.5 py-0.5 text-xs font-semibold">{r.status.replace("_", " ")}</span></div><div className="text-ink-100">{r.category}{r.amount ? ` · ${inr(r.amount)}` : ""}</div><div className="text-xs text-ink-500">Filed {fmtDt(r.created_at)}</div></li>)}</ul>}
      </Card>
    </div>
  );
}

function Emergency() {
  const [kind, setKind] = useState(null), [reason, setReason] = useState(""), [busy, setBusy] = useState(false), [err, setErr] = useState(null), [done, setDone] = useState(null);
  const list = useAsync(() => api.scProtections());
  const submit = async (pw) => {
    setBusy(true); setErr(null);
    try { const r = await api.scProtect({ kind, reason, current_password: pw }); setDone(r.data); setKind(null); setReason(""); list.reload(); } catch (e) { setErr(e); } finally { setBusy(false); }
  };
  return (
    <div className="space-y-5">
      <Banner tone="warn"><b>Think you're being scammed right now?</b> Hang up on any caller, don't share OTP/PIN, and ask for protection below. SECURIX sends the request to your bank — <b>nothing is active until your bank confirms it</b>.</Banner>
      <div className="grid gap-3 sm:grid-cols-3">{Object.entries(PROTECT).map(([k, v]) => (
        <Card key={k}><LifeBuoy className="h-5 w-5 text-ink-500" aria-hidden="true" /><h3 className="mt-2 font-semibold text-ink-50">{v.title}</h3><p className="mt-1 text-sm text-ink-500">{v.text}</p><button onClick={() => setKind(k)} className={`${btnDanger} mt-3`}>Request</button></Card>))}</div>
      {done && <Banner tone="info"><div aria-live="polite"><b>Request {done.reference} recorded.</b> {done.note}</div></Banner>}
      <Card title="My protection requests">{list.loading ? <Loading /> : !list.data?.length ? <p className="text-sm text-ink-500">No requests yet.</p> :
        <ul className="space-y-2">{list.data.map((r) => <li key={r.reference} className="rounded-xl border border-white/[0.08] p-3 text-sm"><div className="flex flex-wrap justify-between gap-2"><span><b className="font-mono">{r.reference}</b> · {PROTECT[r.kind]?.title || r.kind.replace(/_/g, " ")}</span><span className="font-semibold">{PROT_STATUS[r.status] || r.status}</span></div><div className="text-xs text-ink-500">{r.note} · {fmtDt(r.created_at)}</div></li>)}</ul>}</Card>
      {kind && <PasswordPrompt title={PROTECT[kind].title} busy={busy} error={err} onClose={() => { setKind(null); setErr(null); }} onConfirm={submit}>
        <p className="text-sm text-ink-100">{PROTECT[kind].text}</p><div className="mt-3"><Field label="Anything we should tell the bank? (optional)"><textarea rows={3} maxLength={1000} value={reason} onChange={(e) => setReason(e.target.value)} className={inputCls} /></Field></div></PasswordPrompt>}
    </div>
  );
}

export default function SecurityCentre() {
  const [tab, setTab] = useState("overview");
  const probe = useAsync(() => api.scOverview());
  const tabs = useMemo(() => [{ id: "overview", label: "Overview" }, { id: "alerts", label: "Alerts", count: probe.data?.open_alerts }, { id: "devices", label: "Devices" }, { id: "activity", label: "Activity & payees" }, { id: "report", label: "Report fraud" }, { id: "emergency", label: "Emergency protection" }], [probe.data]);
  return (
    <div className="mx-auto max-w-5xl px-4 pb-20 pt-24 sm:px-6">
      <header className="mb-5"><h1 className="flex items-center gap-2 text-2xl font-semibold text-ink-50"><Lock className="h-6 w-6" aria-hidden="true" />Security Centre</h1><p className="mt-1 text-sm text-ink-500">Protection from SECURIX, working alongside your bank. We explain every warning — and never ask for your PIN or OTP.</p></header>
      {probe.error?.response?.status === 409 ? <Banner tone="info">Your SECURIX login isn't linked to a bank customer profile yet. In production the bank links this automatically; in the demo environment an administrator links it from the Fraud intelligence → Admin tab.</Banner> : (
        <div className="space-y-5"><Tabs tabs={tabs} value={tab} onChange={setTab} />
          {tab === "overview" && <Overview goTab={setTab} />}{tab === "alerts" && <Alerts goTab={setTab} />}{tab === "devices" && <Devices />}
          {tab === "activity" && <Activity_ />}{tab === "report" && <ReportFraud />}{tab === "emergency" && <Emergency />}</div>)}
    </div>
  );
}
