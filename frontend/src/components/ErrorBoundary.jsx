import { Component } from "react";

/** Turns a render crash into a visible, recoverable message instead of a blank page. */
export default class ErrorBoundary extends Component {
  state = { error: null };
  static getDerivedStateFromError(error) { return { error }; }
  componentDidCatch(error, info) { console.error("UI crash:", error, info?.componentStack); }
  render() {
    if (!this.state.error) return this.props.children;
    return (
      <div style={{ minHeight: "100vh", display: "grid", placeItems: "center", padding: 24, background: "#f1f5fa", color: "#0a1f44", fontFamily: "Inter, sans-serif" }}>
        <div style={{ maxWidth: 480, background: "#fff", border: "1px solid #d9e2ef", borderRadius: 12, padding: 28 }}>
          <h1 style={{ margin: 0, fontSize: 20 }}>This page could not be displayed</h1>
          <p style={{ color: "#5b6b86", lineHeight: 1.5 }}>
            Something went wrong while loading this screen. If you use a page-translation or
            auto-fill browser extension, turn it off for this site and reload.
          </p>
          <pre style={{ whiteSpace: "pre-wrap", fontSize: 12, color: "#b3163a" }}>{String(this.state.error?.message || this.state.error).slice(0, 300)}</pre>
          <button onClick={() => { window.location.href = "/"; }} style={{ background: "#0b57d0", color: "#fff", border: 0, borderRadius: 8, padding: "10px 18px", fontWeight: 600, cursor: "pointer" }}>
            Back to home
          </button>
        </div>
      </div>
    );
  }
}
