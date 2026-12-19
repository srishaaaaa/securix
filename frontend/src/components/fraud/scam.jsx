import { RiskBadge } from "./ui";

const QUESTIONS = [
  ["asked_by_stranger", "Did someone you don't know, or a caller claiming to be an official, ask you to pay?"],
  ["feeling_rushed", "Are you being rushed or pressured?"],
  ["on_call", "Is someone on a call with you right now?"],
];

export function ScamQuestions({ form, setForm }) {
  return (
    <fieldset className="space-y-2 rounded-xl border border-white/[0.1] p-3 text-sm">
      <legend className="px-1 text-xs font-semibold uppercase tracking-wide text-ink-500">ScamShield safety check</legend>
      {QUESTIONS.map(([k, label]) => (
        <label key={k} className="flex items-start gap-2 text-ink-100">
          <input type="checkbox" className="mt-1" checked={!!form[k]} onChange={(e) => setForm({ ...form, [k]: e.target.checked })} />
          <span>{label}</span>
        </label>
      ))}
    </fieldset>
  );
}

/** Level is shown as text + icon; "critical" gets its own solid style and word. */
export function LevelBadge({ level, score }) {
  if (level !== "critical") return <span className="shrink-0 whitespace-nowrap"><RiskBadge band={level} score={score} /></span>;
  return (
    <span className="inline-flex shrink-0 items-center gap-1.5 whitespace-nowrap rounded-full bg-signal-crimson px-2.5 py-1 font-mono text-[11px] font-semibold tracking-wider text-paper">
      ⛔ CRITICAL{score !== undefined && score !== null ? ` ${Math.round(score)}` : ""}
    </span>
  );
}

export function ScamAdvice({ s }) {
  return (
    <div className="mt-3 rounded-lg border border-signal-amber/40 bg-paper/70 p-3 text-sm text-ink-100">
      <div className="flex flex-wrap items-center gap-2 font-semibold">ScamShield <LevelBadge level={s.level} score={s.score} /></div>
      <p className="mt-1">{s.summary}</p>
      {s.review_points && (
        <>
          <p className="mt-2 font-semibold">Before you go on, check:</p>
          <ul className="list-disc pl-5">{s.review_points.map((r) => <li key={r}>{r}</li>)}</ul>
        </>
      )}
    </div>
  );
}
