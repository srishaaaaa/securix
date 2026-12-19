import { useState } from "react";
import { api } from "../../api/client";
import { LevelBadge } from "./scam";
import { Banner, Card, ErrorBox, Field, Loading, Modal, btnDanger, btnGhost, btnPrimary, errMsg, fmtDt, inputCls, inr, useAsync } from "./ui";

const nice = (s) => (s || "—").replace(/_/g, " ");

function Detail({ id, canDecide, onClose }) {
  const d = useAsync(() => api.scamCheck(id), [id]);
  const [note, setNote] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const decide = async (decision) => {
    setBusy(true); setError("");
    try {
      await api.scamDecide(id, decision, note);
      d.reload();
    } catch (e) { setError(errMsg(e)); } finally { setBusy(false); }
  };
  const c = d.data;
  const short = busy || note.trim().length < 10;
  return (
    <Modal title="ScamShield investigation" onClose={onClose}>
      {d.loading ? <Loading /> : d.error ? <ErrorBox error={d.error} /> : (
        <div className="space-y-4 text-sm">
          <div className="flex flex-wrap items-center gap-3"><LevelBadge level={c.level} score={c.score} /><b>{c.amount ? inr(c.amount) : "No amount"}</b><span>customer {c.customer_ref}</span><span>review: {nice(c.review_status)}</span></div>
          <div>
            Recipient: <span className="font-mono">{c.payee_account_full || "—"}</span> {c.payee_name}
            {c.recipient && <div className="text-xs text-ink-500">Network score {Math.round(c.recipient.mule_score)} · {c.recipient.reporters} customer report(s) · {c.recipient.confirmed} confirmed fraud</div>}
          </div>
          <div>
            <b>Scam indicators</b>
            <ul className="list-disc pl-5">
              {c.indicators.length ? c.indicators.map((i) => <li key={i.code}>{i.label}{i.evidence ? ` — ${i.evidence}` : ""} <span className="text-ink-500">(+{i.points})</span></li>) : <li>None (customer report)</li>}
            </ul>
          </div>
          {c.payment && <p>Payment status: <b>{nice(c.payment.status)}</b>{c.case_ref ? ` · case ${c.case_ref}` : ""}</p>}
          {c.report && <Banner><b>Customer report {c.report.reference}:</b> {c.report.description}</Banner>}
          {c.audit_trail.length > 0 && (
            <div><b>Audit trail</b><ul className="text-xs text-ink-500">{c.audit_trail.map((a, i) => <li key={i}>{fmtDt(a.at)} · {a.action} · {a.detail}</li>)}</ul></div>
          )}
          {c.review_status !== "pending" ? <p>Decision note: {c.review_note || "Recorded through the linked case."}</p> : canDecide ? (
            <div className="space-y-2 border-t pt-3">
              <Field label="Decision note (10+ characters, recorded with the decision)"><textarea rows={3} className={inputCls} value={note} onChange={(e) => setNote(e.target.value)} /></Field>
              <ErrorBox error={error} />
              <div className="flex flex-wrap gap-2">
                <button className={btnDanger} disabled={short} onClick={() => decide("confirmed_scam")}>Confirm scam</button>
                <button className={btnPrimary} disabled={short} onClick={() => decide("genuine")}>Genuine</button>
                <button className={btnGhost} disabled={short} onClick={() => decide("inconclusive")}>Inconclusive</button>
              </div>
              <p className="text-xs text-ink-500">For a held payment: Genuine releases it, Confirm scam blocks it, Inconclusive cancels it.</p>
            </div>
          ) : <p className="text-ink-500">A reviewer or admin records the decision.</p>}
        </div>
      )}
    </Modal>
  );
}

export default function ScamReview({ role }) {
  const [review, setReview] = useState("pending");
  const list = useAsync(() => api.scamFlagged(review ? { review } : {}), [review]);
  const [sel, setSel] = useState(null);
  return (
    <Card title="ScamShield: flagged payments and reports" action={
      <select aria-label="Review status" className={`${inputCls} !w-44`} value={review} onChange={(e) => setReview(e.target.value)}>
        <option value="pending">Pending review</option>
        <option value="confirmed_scam">Confirmed scam</option>
        <option value="genuine">Genuine</option>
        <option value="">All</option>
      </select>
    }>
      {list.loading ? <Loading /> : list.error ? <ErrorBox error={list.error} onRetry={list.reload} /> : !list.data.length ? <p className="text-sm text-ink-500">Nothing flagged.</p> : (
        <div className="overflow-x-auto">
          <table className="w-full min-w-[760px] text-left text-sm">
            <thead className="text-xs uppercase text-ink-500"><tr><th className="py-2">When</th><th>Customer</th><th>Recipient</th><th>Amount</th><th>Risk</th><th>Main reason</th><th>Customer did</th><th>Payment</th><th></th></tr></thead>
            <tbody>
              {list.data.map((c) => (
                <tr key={c.id} className="border-t border-white/[0.06]">
                  <td className="whitespace-nowrap py-2">{fmtDt(c.created_at)}</td>
                  <td>{c.customer_ref}</td>
                  <td className="font-mono text-xs">{c.payee_account || "—"}</td>
                  <td>{c.amount ? inr(c.amount) : "—"}</td>
                  <td><LevelBadge level={c.level} score={c.score} /></td>
                  <td>{c.indicators[0]?.label || (c.report_ref ? "Customer report" : "—")}</td>
                  <td>{nice(c.customer_action)}</td>
                  <td>{c.source === "precheck" ? "check only" : nice(c.payment_status)}</td>
                  <td><button className={btnGhost} onClick={() => setSel(c.id)}>Investigate</button></td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {sel && <Detail id={sel} canDecide={role === "admin" || role === "reviewer"} onClose={() => { setSel(null); list.reload(); }} />}
    </Card>
  );
}
