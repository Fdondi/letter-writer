import React, { useEffect, useState } from "react";
import { Navigate, useLocation, useNavigate, useParams, useSearchParams } from "react-router-dom";
import OpportunitiesPage, { TABS, defaultStage, fetchOpportunity, useOpportunityCounts } from "../components/OpportunitiesPage";
import { BATCH_HOME, reloadInto } from "../utils/workMode";

/**
 * `/jobs/:stage`: one stage of the job pipeline (batch route). Opening a job's letter makes it the
 * session in its own slot on the server, so the page reloads into it pristine.
 */
export default function JobsPage() {
  const navigate = useNavigate();
  const { stage } = useParams();
  const [searchParams] = useSearchParams();
  const highlightId = searchParams.get("id");

  if (!TABS.some((t) => t.key === stage)) return <PickStage highlightId={highlightId} />;

  return (
    <OpportunitiesPage
      stage={stage}
      highlightId={highlightId}
      onHome={() => navigate("/")}
      onOpened={(_sessionState, _sessionId, opportunity, resumed) => {
        const title = opportunity?.title || "the job";
        reloadInto(`${BATCH_HOME}/${stage}`, {
          openLetter: true,
          forceAssembly: true,
          notice: resumed ? `Continuing the letter for ${title}` : `Opened the drafts for ${title}`,
        });
      }}
    />
  );
}

/** The old `/opportunities?id=…` links. */
export function LegacyJobsRedirect() {
  const location = useLocation();
  return <Navigate to={`${BATCH_HOME}${location.search}`} replace />;
}

/** `/jobs`: the highlighted job's stage, else the first with work. */
function PickStage({ highlightId }) {
  const { loaded, counts } = useOpportunityCounts();
  // undefined while the linked job loads; null when there is none (or it is gone).
  const [highlighted, setHighlighted] = useState(highlightId ? undefined : null);
  useEffect(() => {
    if (highlightId) fetchOpportunity(highlightId).then(setHighlighted);
  }, [highlightId]);
  if (!loaded || highlighted === undefined) return <div style={{ padding: 20, opacity: 0.7 }}>Loading…</div>;
  const stage = defaultStage(counts, highlighted);
  const query = highlightId ? `?id=${encodeURIComponent(highlightId)}` : "";
  return <Navigate to={`${BATCH_HOME}/${stage}${query}`} replace />;
}
