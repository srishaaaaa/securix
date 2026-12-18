/** Always returns a plain string safe to render (FastAPI 422 details are arrays of objects). */
export function apiError(err, fallback) {
  const res = err?.response;
  if (!res) return "Can't reach the server. It may be waking up - wait about a minute and try again.";
  const d = res.data?.detail;
  if (typeof d === "string" && d) return d;
  if (Array.isArray(d) && d.length) {
    return d.map((x) => {
      const field = Array.isArray(x?.loc) ? x.loc.filter((p) => p !== "body").join(".") : "";
      const msg = String(x?.msg || "Invalid value").replace(/^Value error, /, "");
      return field ? `${field}: ${msg}` : msg;
    }).join(" · ");
  }
  if (res.status === 429) return "Too many attempts. Please wait a moment and try again.";
  return fallback;
}
