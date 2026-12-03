import React, { useEffect, useState } from "react";
import { Navigate, useLocation, useNavigate } from "react-router-dom";
import { AddJobForm, TABS, useOpportunityCounts } from "../components/OpportunitiesPage";
import { useJobSession } from "../contexts/JobSessionContext";
import { BATCH_HOME, LIVE, LIVE_HOME, modeOfSlot, reloadInto } from "../utils/workMode";

// Stages whose jobs need nothing from the user come last and look quieter.
const QUIET_STAGES = new Set(["applied", "skipped", "archived"]);

const cardStyle = {
  display: "block",
  width: "100%",
  textAlign: "left",
  padding: "14px 16px",
  border: "1px solid var(--border-color)",
  borderRadius: 8,
  backgroundColor: "var(--card-bg, var(--panel-bg))",
  color: "var(--text-color)",
  cursor: "pointer",
  fontSize: 15,
  boxSizing: "border-box",
};

function liveLabel(summary) {
  if (!summary?.in_progress) return null;
  const parts = [summary.company_name, summary.job_title].filter((s) => s && !/^unknown/i.test(s));
  return parts.length ? parts.join(" — ") : "the letter you were writing";
}

/**
 * `/`: the two routes of the app. A new letter written here and now (live), or the jobs the
 * desktop pipeline works on (batch), one entry per stage. Each route keeps its own work.
 */
export default function HomePage() {
  const navigate = useNavigate();
  const location = useLocation();
  const session = useJobSession();
  const { inProgress: inProgressJobs, loading, error, load, counts } = useOpportunityCounts();
  const [opening, setOpening] = useState(false);
  const [openError, setOpenError] = useState(null);
  const { workSlot, liveSummary, refreshWorkMode, hasUnsavedComposeInput, ensurePhaseSessionReady } = session;

  useEffect(() => {
    refreshWorkMode().catch((e) => console.warn("Could not read the current mode:", e));
  }, [refreshWorkMode]);

  // Older extension builds open `/?capture=…`: that fills a new letter.
  if (new URLSearchParams(location.search).has("capture")) {
    return <Navigate to={`${LIVE_HOME}${location.search}`} replace />;
  }

  const onLive = workSlot !== null && modeOfSlot(workSlot) === LIVE;
  const continuing = liveLabel(liveSummary) || (onLive && hasUnsavedComposeInput ? "the job details you entered" : null);

  const openNewLetter = async () => {
    // Back to a letter already under way on this route: reload so it reopens where it was.
    if (onLive && liveSummary?.in_progress) {
      setOpening(true);
      try {
        if (hasUnsavedComposeInput) await ensurePhaseSessionReady();
      } catch (e) {
        console.warn("Could not save the job details before reopening the letter:", e);
      }
      reloadInto(LIVE_HOME, { openLetter: true });
      return;
    }
    navigate(LIVE_HOME);
  };

  const inProgress = inProgressJobs.filter((o) => !QUIET_STAGES.has(TABS.find((t) => t.statuses.includes(o.status))?.key));

  return (
    <div data-testid="home-page" style={{ maxWidth: 720, width: "100%", margin: "0 auto", overflowY: "auto", minHeight: 0 }}>
      <button type="button" onClick={openNewLetter} disabled={opening} style={{ ...cardStyle, borderColor: "#3b82f6", padding: "18px 16px" }}>
        <div style={{ fontSize: 18, fontWeight: 600 }}>New letter</div>
        <div style={{ fontSize: 13, opacity: 0.8, marginTop: 4 }}>
          {continuing ? `Continue: ${continuing}` : "Paste a job posting and write the letter now."}
        </div>
      </button>

      <hr style={{ border: "none", borderTop: "1px solid var(--border-color)", margin: "24px 0 16px" }} />

      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "baseline", gap: 12, marginBottom: 10 }}>
        <h2 style={{ margin: 0, fontSize: 18 }}>Job pipeline</h2>
        <button type="button" onClick={load} disabled={loading} style={{ fontSize: 13, background: "none", border: "none", color: "var(--text-color)", opacity: 0.7, cursor: "pointer" }}>
          {loading ? "Refreshing…" : "Refresh"}
        </button>
      </div>
      {(error || openError) && (
        <div role="alert" style={{ marginBottom: 10, color: "var(--error-text, #b91c1c)" }}>
          {openError || error}
        </div>
      )}

      <nav aria-label="Pipeline stages" style={{ display: "flex", flexDirection: "column", gap: 6 }}>
        {TABS.map((t) => {
          const n = counts[t.key] || 0;
          const quiet = QUIET_STAGES.has(t.key);
          return (
            <button
              key={t.key}
              type="button"
              onClick={() => navigate(`${BATCH_HOME}/${t.key}`)}
              style={{
                ...cardStyle,
                padding: "10px 16px",
                display: "flex",
                justifyContent: "space-between",
                opacity: quiet || n === 0 ? 0.65 : 1,
                fontWeight: !quiet && n > 0 ? 600 : 400,
              }}
            >
              <span>{t.label}</span>
              <span>{n}</span>
            </button>
          );
        })}
      </nav>

      {inProgress.length > 0 && (
        <div style={{ marginTop: 16 }}>
          <div style={{ fontSize: 13, opacity: 0.8, marginBottom: 6 }}>Letters in progress</div>
          {inProgress.map((o) => (
            <button
              key={o.id}
              type="button"
              disabled={opening}
              onClick={async () => {
                setOpening(true);
                try {
                  await session.openPipelineLetter(o.id);
                } catch (e) {
                  setOpening(false);
                  setOpenError(e?.message || "Could not open the letter");
                }
              }}
              style={{ ...cardStyle, padding: "8px 16px", marginBottom: 6, fontSize: 14 }}
            >
              {[o.company, o.title].filter(Boolean).join(" — ") || o.url || "Untitled job"}
            </button>
          ))}
        </div>
      )}

      <AddJobForm onAdded={load} />
    </div>
  );
}
