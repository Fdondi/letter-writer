import React, { useEffect, useState } from "react";
import { useLocation } from "react-router-dom";
import { useJobSession } from "../contexts/JobSessionContext";
import { modeOfSlot } from "../utils/workMode";

/**
 * Renders `children` once the server session is on `mode` ("live" or "batch"). When it is on the
 * other route, the work there is parked and the page reloads into this URL with this route's work.
 */
export default function ModeGate({ mode, children }) {
  const session = useJobSession();
  const location = useLocation();
  const { workSlot, enterWorkMode } = session;
  const [ready, setReady] = useState(workSlot !== null && modeOfSlot(workSlot) === mode);
  const [error, setError] = useState(null);
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    let cancelled = false;
    setError(null);
    (async () => {
      try {
        const reloading = await enterWorkMode(mode, `${location.pathname}${location.search}`);
        if (!cancelled && !reloading) setReady(true);
      } catch (e) {
        if (!cancelled) setError(e?.message || String(e));
      }
    })();
    return () => {
      cancelled = true;
    };
    // Checked on entering the route (and on retry), not on every keystroke that changes enterWorkMode.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [mode, attempt]);

  if (ready) return children;
  if (error) {
    return (
      <div role="alert" style={{ padding: 20 }}>
        <div style={{ marginBottom: 10 }}>Could not switch to {mode === "batch" ? "the job pipeline" : "a new letter"}: {error}</div>
        <button type="button" onClick={() => setAttempt((n) => n + 1)}>
          Try again
        </button>
      </div>
    );
  }
  return <div style={{ padding: 20, opacity: 0.7 }}>Loading…</div>;
}
