import { useCallback, useEffect, useRef, useState } from "react";
import { ShieldAlert, AlertTriangle, CheckCircle2, Loader2, X } from "lucide-react";

/** Pull a readable message out of an axios error (FastAPI returns {detail}). */
export function errMsg(e) {
  if (typeof e === "string") return e;
  const d = e?.response?.data?.detail;
  if (typeof d === "string") return d;
  if (Array.isArray(d)) return d.map((x) => x.msg).join("; ");
  return e?.message || "Something went wrong.";
}

export function useAsync(fn, deps = []) {
  const [state, setState] = useState({ data: null, loading: true, error: null });
  const fnRef = useRef(fn);
  fnRef.current = fn;
  const load = useCallback(() => {
    setState((s) => ({ ...s, loading: true, error: null }));
    return fnRef.current()
      .then((r) => setState({ data: r.data, loading: false, error: null }))
      .catch((e) => setState({ data: null, loading: false, error: e }));
  }, []);
  // eslint-disable-next-line react-hooks/exhaustive-deps
  useEffect(() => { load(); }, deps);
  return { ...state, reload: load };
}

const RISK = {
  high: { label: "HIGH", Icon: ShieldAlert, cls: "bg-signal-crimson/10 text-signal-crimson ring-signal-crimson/30", shape: "◆" },
  medium: { label: "MEDIUM", Icon: AlertTriangle, cls: "bg-signal-amber/10 text-signal-amber ring-signal-amber/30", shape: "▲" },
  low: { label: "LOW", Icon: CheckCircle2, cls: "bg-signal-emerald/10 text-signal-emerald ring-signal-emerald/30", shape: "●" },
};

/** Risk is always conveyed by text + icon, never colour alone. */
export function RiskBadge({ band, score }) {
  const c = RISK[band] || RISK.low;
  const { Icon } = c;
  return (
    <span className={`inline-flex items-center gap-1.5 rounded-full px-2.5 py-1 font-mono text-[11px] font-semibold tracking-wider ring-1 ring-inset ${c.cls}`}>
      <Icon className="h-3.5 w-3.5" aria-hidden="true" />
      <span>{c.label}</span>
      {score !== undefined && score !== null && <span className="opacity-80">{Math.round(score)}</span>}
    </span>
  );
}

export function Card({ title, action, children, className = "" }) {
  return (
    <section className={`rounded-2xl border border-white/[0.08] bg-paper p-5 shadow-sm ${className}`}>
      {(title || action) && (
        <header className="mb-4 flex items-center justify-between gap-3">
          {title && <h2 className="text-sm font-semibold uppercase tracking-[0.12em] text-ink-300">{title}</h2>}
          {action}
        </header>
      )}
      {children}
    </section>
  );
}

export function Kpi({ label, value, hint }) {
  return (
    <div className="rounded-2xl border border-white/[0.08] bg-paper p-4">
      <div className="text-[11px] font-medium uppercase tracking-[0.12em] text-ink-500">{label}</div>
      <div className="mt-1 text-2xl font-semibold text-ink-50 tabular-nums">{value ?? "—"}</div>
      {hint && <div className="mt-0.5 text-xs text-ink-500">{hint}</div>}
    </div>
  );
}

export function Banner({ tone = "info", children }) {
  const cls = {
    info: "border-accent/30 bg-accent/5 text-ink-100",
    warn: "border-signal-amber/40 bg-signal-amber/10 text-ink-100",
    bad: "border-signal-crimson/40 bg-signal-crimson/10 text-ink-100",
    good: "border-signal-emerald/40 bg-signal-emerald/10 text-ink-100",
  }[tone];
  return <div role={tone === "bad" ? "alert" : "status"} className={`rounded-xl border px-4 py-3 text-sm ${cls}`}>{children}</div>;
}

export function Loading({ label = "Loading…" }) {
  return <div className="flex items-center gap-2 py-8 text-sm text-ink-500" role="status"><Loader2 className="h-4 w-4 animate-spin" />{label}</div>;
}

export function ErrorBox({ error, onRetry }) {
  if (!error) return null;
  return (
    <Banner tone="bad">
      {errMsg(error)}
      {onRetry && <button onClick={onRetry} className="ml-3 underline">Retry</button>}
    </Banner>
  );
}

export function Tabs({ tabs, value, onChange }) {
  return (
    <div role="tablist" aria-label="Sections" className="flex flex-wrap gap-1 rounded-2xl border border-white/[0.08] bg-paper p-1">
      {tabs.map((t) => (
        <button key={t.id} role="tab" aria-selected={value === t.id} onClick={() => onChange(t.id)}
          className={`rounded-xl px-3.5 py-2 text-sm font-medium transition focus:outline-none focus-visible:ring-2 focus-visible:ring-accent ${value === t.id ? "bg-accent text-white" : "text-ink-300 hover:bg-white/[0.05]"}`}>
          {t.label}{t.count ? <span className="ml-1.5 rounded-full bg-white/20 px-1.5 text-[11px]">{t.count}</span> : null}
        </button>
      ))}
    </div>
  );
}

export function Field({ label, children, hint }) {
  return (
    <label className="block text-sm">
      <span className="mb-1 block font-medium text-ink-100">{label}</span>
      {children}
      {hint && <span className="mt-1 block text-xs text-ink-500">{hint}</span>}
    </label>
  );
}

export const inputCls = "w-full rounded-xl border border-white/[0.12] bg-paper px-3 py-2 text-sm text-ink-50 placeholder:text-ink-500 focus:border-accent focus:outline-none focus:ring-2 focus:ring-accent/30";
export const btnPrimary = "inline-flex items-center justify-center gap-2 rounded-xl bg-accent px-4 py-2 text-sm font-semibold text-white transition hover:bg-accent-strong disabled:opacity-50 focus:outline-none focus-visible:ring-2 focus-visible:ring-accent focus-visible:ring-offset-2";
export const btnGhost = "inline-flex items-center justify-center gap-2 rounded-xl border border-white/[0.14] px-3.5 py-2 text-sm font-medium text-ink-100 transition hover:bg-white/[0.05] disabled:opacity-50 focus:outline-none focus-visible:ring-2 focus-visible:ring-accent";
export const btnDanger = "inline-flex items-center justify-center gap-2 rounded-xl bg-signal-crimson px-4 py-2 text-sm font-semibold text-white transition hover:opacity-90 disabled:opacity-50 focus:outline-none focus-visible:ring-2 focus-visible:ring-signal-crimson focus-visible:ring-offset-2";

export function Modal({ title, onClose, children }) {
  useEffect(() => {
    const k = (e) => e.key === "Escape" && onClose();
    window.addEventListener("keydown", k);
    return () => window.removeEventListener("keydown", k);
  }, [onClose]);
  return (
    <div className="fixed inset-0 z-50 flex items-end justify-center bg-black/40 p-0 sm:items-center sm:p-4" onClick={onClose}>
      <div role="dialog" aria-modal="true" aria-label={title} onClick={(e) => e.stopPropagation()}
        className="max-h-[90vh] w-full overflow-y-auto rounded-t-2xl bg-paper p-5 shadow-xl sm:max-w-2xl sm:rounded-2xl">
        <div className="mb-4 flex items-center justify-between">
          <h3 className="text-base font-semibold text-ink-50">{title}</h3>
          <button onClick={onClose} aria-label="Close" className="rounded-lg p-1.5 hover:bg-white/[0.06]"><X className="h-4 w-4" /></button>
        </div>
        {children}
      </div>
    </div>
  );
}

export const inr = (n) => (n === null || n === undefined ? "—" : "₹" + Number(n).toLocaleString("en-IN", { maximumFractionDigits: 0 }));
export const fmtDt = (s) => (s ? new Date(s.endsWith("Z") || s.includes("+") ? s : s + "Z").toLocaleString("en-IN", { dateStyle: "medium", timeStyle: "short" }) : "—");
