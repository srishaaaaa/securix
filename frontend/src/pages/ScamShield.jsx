import { useState } from "react";
import { Link } from "react-router-dom";
import { ShieldAlert, Search, MessageSquareWarning, Flag } from "lucide-react";
import { api } from "../api/client";
import { apiError } from "../utils/apiError";
import { LevelBadge, ScamAdvice, ScamQuestions } from "../components/fraud/scam";
import { Banner, Card, ErrorBox, Field, Loading, btnDanger, btnPrimary, fmtDt, inputCls, inr, useAsync } from "../components/fraud/ui";

function useSubmit(fn) {
  const [state, setState] = useState({ busy: false, error: "", result: null });
  const run = async (arg) => {
    setState({ busy: true, error: "", result: null });
    try {
      const r = await fn(arg);
      setState({ busy: false, error: "", result: r.data });
      return r.data;
    } catch (e) {
      setState({ busy: false, error: apiError(e, "Something went wrong."), result: null });
      return null;
    }
  };
  return [state, run];
}

function PaymentCheck({ payees, onDone }) {
  const [form, setForm] = useState({ payee_account_no: "", amount: "", remark: "", message: "", asked_by_stranger: false, feeling_rushed: false, on_call: false });
  const [s, run] = useSubmit(api.scamAnalyze);
  const submit = async (e) => {
    e.preventDefault();
    if (await run({ ...form, amount: Number(form.amount), message: form.message || null })) onDone();
  };
  const set = (k) => (e) => setForm({ ...form, [k]: e.target.value });
  return (
    <Card title="Check a payment before you make it">
      <form onSubmit={submit} className="space-y-3">
        <Field label="Recipient account number">
          <input required pattern="[A-Za-z0-9]{6,20}" list="payee-list" className={inputCls} value={form.payee_account_no} onChange={set("payee_account_no")} />
          <datalist id="payee-list">{payees.map((p) => <option key={p.id} value={p.account_no}>{p.name}</option>)}</datalist>
        </Field>
        <div className="grid grid-cols-2 gap-3">
          <Field label="Amount (₹)"><input required type="number" min="1" max="1000000" className={inputCls} value={form.amount} onChange={set("amount")} /></Field>
          <Field label="Remark"><input maxLength={120} className={inputCls} value={form.remark} onChange={set("remark")} /></Field>
        </div>
        <ScamQuestions form={form} setForm={setForm} />
        <ErrorBox error={s.error} />
        <button disabled={s.busy} className={btnPrimary}><Search className="h-4 w-4" />{s.busy ? "Checking…" : "Check this payment"}</button>
        <p className="text-xs text-ink-500">This only checks. No money moves.</p>
      </form>
      {s.result && (
        <div className="mt-4" role="status">
          <ScamAdvice s={s.result} />
          {s.result.indicators.length > 0 && (
            <ul className="mt-2 list-disc pl-5 text-sm text-ink-300">
              {s.result.indicators.map((i) => <li key={i.code}>{i.label}{i.evidence ? ` — ${i.evidence}` : ""}</li>)}
            </ul>
          )}
        </div>
      )}
    </Card>
  );
}

function MessageCheck() {
  const [text, setText] = useState("");
  const [s, run] = useSubmit(api.scamMessage);
  return (
    <Card title="Check a suspicious message">
      <form onSubmit={(e) => { e.preventDefault(); run(text); }} className="space-y-3">
        <Field label="Paste the message you received" hint="Analysed only when you press the button, and not stored. SECURIX cannot see your calls, SMS or chats.">
          <textarea required minLength={5} maxLength={4000} rows={5} className={inputCls} value={text} onChange={(e) => setText(e.target.value)} />
        </Field>
        <ErrorBox error={s.error} />
        <button disabled={s.busy} className={btnPrimary}><MessageSquareWarning className="h-4 w-4" />{s.busy ? "Checking…" : "Check message"}</button>
      </form>
      {s.result && (
        <div className="mt-4">
          <Banner tone={s.result.level === "low" ? "info" : s.result.level === "medium" ? "warn" : "bad"}>
            <div className="flex flex-wrap items-center gap-2 font-semibold"><LevelBadge level={s.result.level} score={s.result.score} />{s.result.summary}</div>
            {s.result.flags.length > 0 && <ul className="mt-2 list-disc pl-5">{s.result.flags.map((f) => <li key={f.code}>{f.label}</li>)}</ul>}
          </Banner>
        </div>
      )}
    </Card>
  );
}

function ReportScam({ recent, onDone }) {
  const [form, setForm] = useState({ payment_ref: "", payee_account_no: "", description: "" });
  const [s, run] = useSubmit(api.scamReport);
  const seen = new Set();
  const payments = recent.filter((r) => r.payment_ref && !seen.has(r.payment_ref) && seen.add(r.payment_ref));
  const submit = async (e) => {
    e.preventDefault();
    const body = { description: form.description, payment_ref: form.payment_ref || null, payee_account_no: form.payee_account_no || null };
    if (await run(body)) {
      setForm({ payment_ref: "", payee_account_no: "", description: "" });
      onDone();
    }
  };
  return (
    <Card title="Report a suspected scam">
      <form onSubmit={submit} className="space-y-3">
        <Field label="Which payment? (optional)">
          <select className={inputCls} value={form.payment_ref} onChange={(e) => setForm({ ...form, payment_ref: e.target.value })}>
            <option value="">Not about a payment I made</option>
            {payments.map((r) => <option key={r.id} value={r.payment_ref}>{inr(r.amount)} to {r.payee_name} · {fmtDt(r.created_at)}</option>)}
          </select>
        </Field>
        {!form.payment_ref && (
          <Field label="Scammer's account number (optional)">
            <input pattern="[A-Za-z0-9]{6,20}" className={inputCls} value={form.payee_account_no} onChange={(e) => setForm({ ...form, payee_account_no: e.target.value })} />
          </Field>
        )}
        <Field label="What happened?">
          <textarea required minLength={10} maxLength={2000} rows={4} className={inputCls} value={form.description} onChange={(e) => setForm({ ...form, description: e.target.value })} />
        </Field>
        <ErrorBox error={s.error} />
        <button disabled={s.busy} className={btnDanger}><Flag className="h-4 w-4" />{s.busy ? "Sending…" : "Report scam"}</button>
      </form>
      {s.result && <div className="mt-4"><Banner tone="good">{s.result.message}</Banner></div>}
    </Card>
  );
}

export default function ScamShield() {
  const st = useAsync(() => api.scamStatus());
  const d = st.data;
  return (
    <div className="mx-auto max-w-6xl px-4 pb-20 pt-24 sm:px-6">
      <header className="mb-4">
        <h1 className="flex items-center gap-2 text-2xl font-bold text-ink-50"><ShieldAlert className="h-7 w-7 text-accent" aria-hidden="true" />ScamShield</h1>
        <p className="mt-1 text-sm text-ink-500">Stop and check before a scammer gets your money. Demo bank: all money is simulated.</p>
      </header>
      {!d && st.loading ? <Loading /> : !d ? <ErrorBox error={st.error} onRetry={st.reload} /> : (
        <div className="space-y-5">
          <Banner tone={d.waiting.length ? "warn" : "good"}>
            {d.waiting.length ? (
              <><b>{d.waiting.length} payment(s) waiting.</b> {d.waiting.map((p) => `${inr(p.amount)} to ${p.payee_name}`).join(", ")}. <Link to="/bank" className="underline">Review in Net banking</Link></>
            ) : (
              <><b>No payments are waiting.</b> {d.scope_note}</>
            )}
          </Banner>
          <div className="grid gap-5 lg:grid-cols-2">
            {d.has_account ? <PaymentCheck payees={d.payees} onDone={st.reload} /> : (
              <Card title="Check a payment"><p className="text-sm text-ink-300">Open your demo account in <Link to="/bank" className="underline">Net banking</Link> to check payments and report scams.</p></Card>
            )}
            <MessageCheck />
            {d.has_account && <ReportScam recent={d.recent} onDone={st.reload} />}
            <Card title="Stay safe">
              <ul className="list-disc space-y-2 pl-5 text-sm text-ink-100">{d.tips.map((t) => <li key={t}>{t}</li>)}</ul>
            </Card>
          </div>
          <Card title="Your recent checks">
            {!d.recent.length ? <p className="text-sm text-ink-500">Nothing yet. Payments you make and checks you run appear here.</p> : (
              <ul className="divide-y divide-white/[0.08]">
                {d.recent.map((r) => (
                  <li key={r.id} className="flex flex-wrap items-center justify-between gap-2 py-2 text-sm">
                    <span className="text-ink-100">{r.source === "precheck" ? "Check" : r.source === "report" ? "Report" : "Payment"} · {r.amount ? inr(r.amount) : "—"} {r.payee_name || r.payee_account || ""}</span>
                    <span className="flex items-center gap-3 text-xs text-ink-500">{fmtDt(r.created_at)}{r.report_ref ? ` · ${r.report_ref}` : ""}<LevelBadge level={r.level} score={r.score} /></span>
                  </li>
                ))}
              </ul>
            )}
          </Card>
        </div>
      )}
    </div>
  );
}
