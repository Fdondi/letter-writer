import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { fetchWithHeartbeat } from "../utils/apiHelpers";
import { readOpportunityCache, writeOpportunityCache } from "../utils/opportunityCache";
import { vendorLabel } from "../utils/vendorLabels";
// Shared with the phone app: its Gradle build bakes this file into BuildConfig.SKIP_REASONS.
import SKIP_REASONS from "./skipReasons.json";

// Skip reasons that ask for a detail, with the prompt shown for it; the detail rides along in the reason text ("Not my field — data science", "Location — Zug").
const DETAIL_PROMPTS = {
  "Not my field": "Which field does it lean towards?",
  Location: "Which location have we seen too much of?",
};

/**
 * Jobs from the opportunity pipeline (OPPORTUNITY_PIPELINE_PLAN.md §4.8): triage alert proposals,
 * attach posting text, and craft the final letter from the drafts the desktop batch wrote.
 */
const lettersPending = (opp) => (opp?.vendors_pending || []).length > 0;

export const TABS = [
  // "approved" is the retired "needs text" wait: such jobs are reviewed again like proposals without text.
  { key: "proposed", label: "Proposed", statuses: ["proposed", "approved"] },
  { key: "rated", label: "Rated", statuses: ["rated"] },
  { key: "drafting", label: "Drafting", statuses: ["captured", "drafting", "failed"] },
  // Ready covers both: all letters in, and still waiting on one out at a vendor's batch API
  // (the desktop adds it when it comes) — the Ready tab splits them into sections (READY_SECTIONS).
  { key: "ready", label: "Ready", statuses: ["ready"] },
  { key: "applied", label: "Applied", statuses: ["done", "applied"] },
  { key: "skipped", label: "Skipped", statuses: ["skipped"] },
  { key: "archived", label: "Archived", statuses: ["archived"] },
];

/**
 * What each stage needs, driving the tab colors: "action" tabs wait on you (approve/send text/skip,
 * craft the letter), "auto" tabs the desktop advances on its own (rate, draft under the rolling 24h
 * cap, archive after 3 days — batch.py run_cycle), "parked" tabs nothing happens in.
 */
const TAB_CATEGORY = {
  proposed: { kind: "action", hint: "Nothing moves until you act: approve (or send the posting text), or skip." },
  rated: { kind: "auto", hint: "The desktop drafts the best-rated jobs under the rolling 24h cap; the rest archive after 3 days." },
  drafting: { kind: "auto", hint: "Queued jobs are rated on the next desktop wake and drafts finish on their own; a failed job needs Retry." },
  ready: { kind: "action", hint: "Drafts are waiting: open the job and craft the letter." },
  applied: { kind: "parked", hint: "Finished — nothing more happens here." },
  skipped: { kind: "parked", hint: "Skipped — one click brings it back to Proposed." },
  archived: { kind: "parked", hint: "The desktop leaves archived jobs alone unless you re-enable them." },
};

// Tab theme colors follow the card chips (Chip tones bad/good): red = action, green = automatic.
const TAB_THEMES = {
  action: { solid: "#dc2626", text: "#b91c1c", tint: "#fef2f2" },
  auto: { solid: "#16a34a", text: "#15803d", tint: "#f0fdf4" },
};

/** The Ready tab's sections: all letters in first, then the partially ready ones still waiting. */
export const READY_SECTIONS = [
  { key: "ready", label: "Ready", match: (opp) => !lettersPending(opp) },
  { key: "partially_ready", label: "Partially ready", match: lettersPending },
];

const STAGE_LABELS = {
  applied: "applied",
  received: "received",
  viewed: "viewed",
  forwarded: "sent to the client",
  screening: "screening",
  interview: "interview",
  final: "final round",
  offer: "offer",
};

/** Chips for how far an application got (job fit) and any praise (letter quality). */
export function outcomeChips(outcome) {
  if (!outcome || typeof outcome !== "object") return [];
  const chips = [];
  const stage = STAGE_LABELS[outcome.stage] || outcome.stage;
  if (stage) {
    const rounds = Number(outcome.interviews || 0);
    chips.push({ text: rounds > 1 ? `${stage} ×${rounds}` : stage, tone: "neutral" });
  }
  if (outcome.result === "rejected") chips.push({ text: "rejected", tone: "bad" });
  if (outcome.result === "offer") chips.push({ text: "offer", tone: "good" });
  if (outcome.result === "withdrawn") chips.push({ text: "withdrawn", tone: "neutral" });
  if (outcome.positive_feedback) {
    chips.push({ text: "praised", tone: "good", title: (outcome.feedback_quotes || []).join("\n") });
  }
  return chips;
}


const STATUS_LABELS = {
  proposed: "proposed",
  approved: "waiting for posting text",
  captured: "queued for the next desktop run",
  rated: "rated by the desktop — waiting for a drafting slot",
  drafting: "drafting on the desktop",
  failed: "failed",
  ready: "ready",
  done: "letter saved",
  applied: "applied",
  skipped: "skipped",
  archived: "archived — not drafted within the archive window",
};

/** The rating a job is sorted by: the user's override, else the desktop's computed score. */
export function effectiveFit(opp) {
  if (opp?.fit_score_user != null) return Number(opp.fit_score_user);
  if (opp?.fit_score != null) return Number(opp.fit_score);
  return null;
}

function fitStars(score) {
  const full = Math.round(score);
  return `${"★".repeat(full)}${"☆".repeat(5 - full)}`;
}

/**
 * Proposed-tab order: items rated above 3 first (highlighted green), then unrated ones — no text,
 * no color — then items rated below 3 (orange). A rating of exactly 3 is neutral: middle, no color.
 */
export function proposedRank(opp) {
  const score = effectiveFit(opp);
  if (score == null || score === 3) return 1;
  return score > 3 ? 0 : 2;
}

/** Jobs nobody acts on any more: their vendor errors stay on the card, out of the page's banner. */
const SETTLED_STATUSES = new Set(["done", "applied", "skipped", "archived"]);

export function inTab(tab, opp) {
  return tab.statuses.includes(opp.status) && (!tab.match || tab.match(opp));
}

export function tabForStatus(status, opp = {}) {
  return (TABS.find((t) => inTab(t, { ...opp, status })) || TABS[0]).key;
}


const buttonStyle = (primary = false, disabled = false) => ({
  padding: "6px 12px",
  border: primary ? "none" : "1px solid var(--border-color)",
  borderRadius: 4,
  backgroundColor: primary ? "#3b82f6" : "var(--button-bg)",
  color: primary ? "white" : "var(--button-text)",
  cursor: disabled ? "not-allowed" : "pointer",
  opacity: disabled ? 0.6 : 1,
  fontSize: 14,
});

/** Tab color by category: action with items is a solid red tint, action empty is dashed and faded, auto is green; the active tab goes solid. */
function tabStyle(tab, active, count) {
  const kind = TAB_CATEGORY[tab.key]?.kind || "parked";
  const theme = TAB_THEMES[kind];
  if (!theme) return buttonStyle(active);
  if (active) return { ...buttonStyle(true), backgroundColor: theme.solid, border: `1px solid ${theme.solid}` };
  if (kind === "action" && !count) return { ...buttonStyle(false), border: `1px dashed ${theme.solid}`, color: theme.text, opacity: 0.55 };
  return { ...buttonStyle(false), border: `1px solid ${theme.solid}`, color: theme.text, backgroundColor: theme.tint };
}

function Chip({ children, tone = "neutral" }) {
  const colors = {
    neutral: "var(--border-color)",
    good: "#16a34a",
    warn: "#d97706",
    bad: "#dc2626",
  };
  return (
    <span
      style={{
        display: "inline-block",
        padding: "1px 8px",
        marginRight: 6,
        marginBottom: 4,
        borderRadius: 10,
        border: `1px solid ${colors[tone]}`,
        fontSize: 12,
        whiteSpace: "nowrap",
      }}
    >
      {children}
    </span>
  );
}

/** The readable reason in a vendor error: its first line, without the Python exception class and
 *  without the repr/JSON dump that often follows ("…after 2 attempts: [ThinkChunk(…"). */
export function errorReason(raw) {
  let s = String(raw ?? "").trim().split("\n")[0].trim();
  s = s.replace(/^[A-Za-z_][\w.]*(Error|Exception):\s*/, "");
  const dump = s.search(/\s[[{]/);
  if (dump > 0) s = s.slice(0, dump).replace(/[\s:;,-]+$/, "");
  return s.length > 160 ? `${s.slice(0, 157)}…` : s;
}

/** Copy text to the clipboard; resolves false when the browser refuses (the UI then shows nothing). */
async function copyToClipboard(text) {
  try {
    await navigator.clipboard.writeText(text);
    return true;
  } catch {
    return false;
  }
}

/** Brief "copied" confirmation next to a click-to-copy element. */
function useCopied() {
  const [copied, setCopied] = useState(false);
  const copy = useCallback(
    async (text) => {
      if (await copyToClipboard(text)) {
        setCopied(true);
        setTimeout(() => setCopied(false), 1500);
      }
    },
    []
  );
  return [copied, copy];
}

/** The whole error text, in a popup; the text and the Copy button both copy it on click. */
function ErrorDetails({ title, error, onClose }) {
  const [copied, copy] = useCopied();
  useEffect(() => {
    const onKey = (e) => e.key === "Escape" && onClose();
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);
  return (
    <div
      onClick={onClose}
      style={{ position: "fixed", inset: 0, background: "rgba(0,0,0,0.4)", display: "flex", alignItems: "center", justifyContent: "center", zIndex: 1000 }}
    >
      <div
        role="dialog"
        aria-modal="true"
        aria-label={title}
        onClick={(e) => e.stopPropagation()}
        style={{
          background: "var(--card-bg)",
          color: "var(--text-color)",
          border: "1px solid var(--border-color)",
          borderRadius: 8,
          padding: 16,
          width: "min(800px, 90vw)",
          maxHeight: "80vh",
          display: "flex",
          flexDirection: "column",
          gap: 8,
        }}
      >
        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 12 }}>
          <strong>{title}</strong>
          <div style={{ display: "flex", gap: 6 }}>
            <button type="button" style={buttonStyle()} onClick={() => copy(error)}>
              {copied ? "Copied!" : "Copy"}
            </button>
            <button type="button" style={buttonStyle()} onClick={onClose}>
              Close
            </button>
          </div>
        </div>
        <pre
          onClick={() => copy(error)}
          title="Click to copy the full error"
          style={{ margin: 0, overflow: "auto", whiteSpace: "pre-wrap", overflowWrap: "anywhere", fontSize: 12, cursor: "copy" }}
        >
          {error}
        </pre>
      </div>
    </div>
  );
}

/** One failed vendor: the reason in plain sight — click it to copy the whole error — and the
 *  full error in a popup (also copyable) when the reason says less than the error. */
function FailedVendor({ vendor, error }) {
  const [open, setOpen] = useState(false);
  const [copied, copy] = useCopied();
  const full = String(error ?? "").trim();
  const reason = errorReason(full);
  return (
    <div style={{ display: "flex", gap: 6, alignItems: "baseline", flexWrap: "wrap", fontSize: 13 }}>
      <Chip tone="bad">{vendor} failed</Chip>
      <span
        role="button"
        tabIndex={0}
        onClick={() => copy(full)}
        onKeyDown={(e) => (e.key === "Enter" || e.key === " ") && copy(full)}
        title="Click to copy the full error"
        style={{ overflowWrap: "anywhere", flex: "1 1 200px", cursor: "copy", textDecoration: "underline dotted" }}
      >
        {reason}
      </span>
      {copied && <span style={{ fontSize: 12, color: "#16a34a" }}>copied</span>}
      {reason !== full && (
        <button type="button" style={{ ...buttonStyle(), padding: "1px 8px", fontSize: 12 }} onClick={() => setOpen(true)}>
          Details
        </button>
      )}
      {open && <ErrorDetails title={`${vendor} failed`} error={full} onClose={() => setOpen(false)} />}
    </div>
  );
}

/** A queued or rated job's rating: the desktop's weighted competence match, or the score you give it after reading the posting. */
function FitRating({ opp, busy, onAction }) {
  const effective = effectiveFit(opp);
  const overridden = opp.fit_score_user != null;
  const [value, setValue] = useState(effective != null ? String(effective) : "");
  const parsed = Number(value);
  const valid = value !== "" && Number.isFinite(parsed) && parsed >= 1 && parsed <= 5;
  return (
    <div data-testid={`fit-rating-${opp.id}`} style={{ marginTop: 8, display: "flex", gap: 6, alignItems: "center", flexWrap: "wrap" }}>
      <span style={{ fontSize: 13 }} title={overridden ? "Your rating (overrides the desktop's)" : "The desktop's weighted competence match"}>
        Fit:{" "}
        {effective != null ? (
          <span>
            <span style={{ fontSize: 12 }}>{fitStars(effective)}</span> {effective.toFixed(1)}
            {overridden && <span> (yours)</span>}
          </span>
        ) : (
          "not rated yet"
        )}
      </span>
      <input
        aria-label="Your fit rating"
        type="number"
        min={1}
        max={5}
        step={0.5}
        value={value}
        onChange={(e) => setValue(e.target.value)}
        style={{ width: 64, fontSize: 14, padding: 4 }}
      />
      <button type="button" disabled={busy || !valid} style={buttonStyle(true, busy || !valid)} onClick={() => onAction("rate", opp, { score: parsed })}>
        Save rating
      </button>
      {overridden && (
        <button type="button" disabled={busy} style={buttonStyle(false, busy)} onClick={() => onAction("rate", opp, { score: null })}>
          Reset to auto
        </button>
      )}
    </div>
  );
}

/** An archived job comes back to the rated queue, optionally with a new fit estimate. */
function Reenable({ opp, busy, onAction }) {
  const [value, setValue] = useState("");
  const parsed = Number(value);
  const valid = value === "" || (Number.isFinite(parsed) && parsed >= 1 && parsed <= 5);
  return (
    <div style={{ marginTop: 8, display: "flex", gap: 6, alignItems: "center", flexWrap: "wrap" }}>
      <input
        aria-label="New fit rating (optional)"
        type="number"
        min={1}
        max={5}
        step={0.5}
        placeholder="New fit (optional)"
        value={value}
        onChange={(e) => setValue(e.target.value)}
        style={{ width: 150, fontSize: 14, padding: 4 }}
      />
      <button
        type="button"
        disabled={busy || !valid}
        style={buttonStyle(true, busy || !valid)}
        onClick={() => onAction("reenable", opp, { score: value === "" ? null : parsed })}
      >
        Re-enable
      </button>
    </div>
  );
}

/** The open questions the desktop's drafts ask you (feedback items in INPUT_NEEDED): a chip with
 *  the count that expands on click to list them, each with its vendor and the quoted passage. */
function InputNeeded({ opp }) {
  const [open, setOpen] = useState(false);
  const items = Array.isArray(opp.input_needed) ? opp.input_needed : [];
  const count = Number(opp.input_needed_count) > 0 ? Number(opp.input_needed_count) : items.length;
  if (!count) return null;
  return (
    <span style={{ display: "inline-block" }}>
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        aria-expanded={open}
        title={open ? "Hide the questions" : "Show the questions the drafts ask you"}
        style={{
          padding: "1px 8px",
          marginRight: 6,
          marginBottom: 4,
          borderRadius: 10,
          border: "1px solid #d97706",
          background: "transparent",
          color: "inherit",
          fontSize: 12,
          whiteSpace: "nowrap",
          cursor: "pointer",
        }}
      >
        {count} questions for you
        <span style={{ marginLeft: 4 }}>{open ? "▴" : "▾"}</span>
      </button>
      {open && (
        <div style={{ margin: "2px 0 6px", fontSize: 13 }}>
          {items.length > 0 ? (
            <ul style={{ margin: 0, paddingLeft: 18 }}>
              {items.map((q, i) => (
                <li key={q.id || i} style={{ marginBottom: 6 }}>
                  <span style={{ fontSize: 11, opacity: 0.7 }}>
                    {vendorLabel(q.vendor)}
                    {q.category ? ` · ${q.category}` : ""}
                  </span>
                  <div>{q.user_instructions || q.observation || "—"}</div>
                  {q.user_instructions && q.observation && <div style={{ opacity: 0.8 }}>{q.observation}</div>}
                  {q.quote && (
                    <div style={{ opacity: 0.75, fontStyle: "italic", marginTop: 2 }}>
                      “{q.quote}”
                    </div>
                  )}
                </li>
              ))}
            </ul>
          ) : (
            <span style={{ opacity: 0.7 }}>Open the letter (Craft letter / Continue letter) to read them with the drafts.</span>
          )}
        </div>
      )}
    </span>
  );
}

function OpportunityCard({ opp, highlighted, busy, onAction }) {
  const [skipOpen, setSkipOpen] = useState(false);
  const [detailReason, setDetailReason] = useState(null);
  const [detailPrompt, setDetailPrompt] = useState("");
  const [detailText, setDetailText] = useState("");
  const [pasteOpen, setPasteOpen] = useState(false);
  const [pasteText, setPasteText] = useState("");
  const [guideOpen, setGuideOpen] = useState(false);
  const [incipit, setIncipit] = useState("");
  const [outline, setOutline] = useState("");
  const status = opp.status;
  const fit = opp.fit_summary || {};
  const fitScore = effectiveFit(opp);
  // Proposed-tab highlight by rating: green above 3, orange below 3; exactly 3 or unrated stays neutral.
  const ratingTone =
    ["proposed", "approved"].includes(status) ? (fitScore != null && fitScore > 3 ? "good" : fitScore != null && fitScore < 3 ? "warn" : null) : null;
  const failed = opp.vendors_failed || {};
  const meta = [opp.company, opp.location, opp.source].filter(Boolean).join(" · ");
  const title = opp.title || opp.url || "Untitled job";

  return (
    <div
      data-testid={`opportunity-${opp.id}`}
      data-rating-tone={ratingTone || ""}
      style={{
        padding: 14,
        marginBottom: 10,
        border: `1px solid ${highlighted ? "#3b82f6" : ratingTone === "good" ? "#16a34a" : ratingTone === "warn" ? "#d97706" : "var(--border-color)"}`,
        borderRadius: 8,
        backgroundColor: !highlighted && ratingTone === "good" ? "#f0fdf4" : !highlighted && ratingTone === "warn" ? "#fef3c7" : "var(--card-bg)",
      }}
    >
      <div style={{ display: "flex", justifyContent: "space-between", gap: 12, flexWrap: "wrap" }}>
        <div style={{ minWidth: 0, flex: "1 1 260px" }}>
          <div style={{ fontWeight: 600, overflowWrap: "anywhere" }}>
            {opp.url ? (
              <a href={opp.url} target="_blank" rel="noopener noreferrer" style={{ color: "var(--text-color)" }}>
                {title}
              </a>
            ) : (
              title
            )}
          </div>
          {meta && <div style={{ fontSize: 13, opacity: 0.8 }}>{meta}</div>}
          <div style={{ fontSize: 12, opacity: 0.7, marginTop: 2 }}>{status === "done" && opp.no_letter ? "no letter needed" : STATUS_LABELS[status] || status}</div>
          {["proposed", "approved"].includes(status) && fitScore != null && (
            <div
              data-testid={`fit-line-${opp.id}`}
              style={{ fontSize: 12, marginTop: 2, color: ratingTone === "good" ? "#15803d" : ratingTone === "warn" ? "#b45309" : undefined }}
            >
              Fit: <span style={{ fontSize: 12 }}>{fitStars(fitScore)}</span> {fitScore.toFixed(1)}
              {opp.fit_score_user != null && " (yours)"}
            </div>
          )}
        </div>
        <div style={{ display: "flex", gap: 6, flexWrap: "wrap", alignItems: "flex-start" }}>
          {(status === "proposed" || status === "skipped") && opp.has_capture && (
            <button type="button" disabled={busy} style={buttonStyle(true, busy)} onClick={() => onAction("approve", opp)}>
              Approve
            </button>
          )}
          {(status === "proposed" || status === "skipped") && opp.has_capture && (
            <button
              type="button"
              disabled={busy}
              style={buttonStyle(false, busy)}
              title="Write the opening and/or an outline the desktop's drafts will follow"
              onClick={() => setGuideOpen((v) => !v)}
            >
              Incipit / outline…
            </button>
          )}
          {["proposed", "approved", "skipped", "captured", "rated", "archived", "failed"].includes(status) && (
            <button
              type="button"
              disabled={busy}
              style={buttonStyle(false, busy)}
              title="Approve without drafting a cover letter: moves the job to Applied"
              onClick={() => onAction("done", opp, { no_letter: true })}
            >
              No letter needed
            </button>
          )}
          {status === "skipped" && (
            <button type="button" disabled={busy} style={buttonStyle(false, busy)} onClick={() => onAction("unskip", opp)}>
              Back to proposed
            </button>
          )}
          {["proposed", "approved", "captured", "rated", "archived", "failed", "ready"].includes(status) && (
            <button type="button" disabled={busy} style={buttonStyle(false, busy)} onClick={() => setSkipOpen((v) => !v)}>
              Skip
            </button>
          )}
          {["proposed", "approved", "rated", "archived", "failed"].includes(status) && (
            <button type="button" disabled={busy} style={buttonStyle(false, busy)} onClick={() => setPasteOpen((v) => !v)}>
              Paste text
            </button>
          )}
          {(status === "failed" || status === "ready") && (
            <button type="button" disabled={busy} style={buttonStyle(false, busy)} onClick={() => onAction("retry", opp)}>
              {status === "failed" ? "Retry" : "Draft again"}
            </button>
          )}
          {(status === "ready" || opp.in_progress) && (
            <button type="button" disabled={busy} style={buttonStyle(true, busy)} onClick={() => onAction("open", opp)}>
              {opp.in_progress ? "Continue letter" : "Craft letter"}
            </button>
          )}
          {opp.in_progress && (
            <button
              type="button"
              disabled={busy}
              style={buttonStyle(false, busy)}
              title="Discard the work on this letter here and load the desktop's drafts again"
              onClick={() => {
                if (window.confirm("Discard your work on this letter and load the desktop's drafts again?")) onAction("reload", opp);
              }}
            >
              Reload drafts
            </button>
          )}
        </div>
      </div>

      {(fit.matched?.length > 0 || fit.gaps?.length > 0) && (
        <div style={{ marginTop: 8 }}>
          {(fit.matched || []).map((s) => (
            <Chip key={`m-${s}`} tone="good">
              {s}
            </Chip>
          ))}
          {(fit.gaps || []).map((s) => (
            <Chip key={`g-${s}`} tone="warn">
              gap: {s}
            </Chip>
          ))}
        </div>
      )}
      {(status === "captured" || status === "rated") && <FitRating opp={opp} busy={busy} onAction={onAction} />}
      {status === "archived" && (
        <>
          {opp.archive_reason && <div style={{ fontSize: 12, opacity: 0.7, marginTop: 4 }}>{opp.archive_reason}</div>}
          <Reenable opp={opp} busy={busy} onAction={onAction} />
        </>
      )}
      {(opp.vendors_done?.length > 0 || Object.keys(failed).length > 0 || opp.vendors_pending?.length > 0 || opp.input_needed_count > 0) && (
        <div style={{ marginTop: 6, fontSize: 13 }}>
          {(opp.vendors_done || []).map((v) => (
            <Chip key={`d-${v}`} tone="good">
              {vendorLabel(v)}
            </Chip>
          ))}
          {(opp.vendors_pending || []).map((v) => (
            <span key={`p-${v}`} title="Still out at the vendor's batch API; the desktop adds it within a day.">
              <Chip>{vendorLabel(v)} letter coming</Chip>
            </span>
          ))}
          <InputNeeded opp={opp} />
          {Object.entries(failed).map(([v, err]) => (
            <FailedVendor key={`f-${v}`} vendor={vendorLabel(v)} error={err} />
          ))}
        </div>
      )}
      {status === "skipped" && opp.skip_reason && <div style={{ fontSize: 12, opacity: 0.7, marginTop: 4 }}>Skipped: {opp.skip_reason}</div>}
      {opp.history_note && status === "proposed" && <div style={{ fontSize: 12, opacity: 0.8, marginTop: 4 }}>{opp.history_note}</div>}
      {opp.has_capture && (status === "proposed" || status === "skipped") && (
        <div style={{ fontSize: 12, opacity: 0.8, marginTop: 4 }}>Posting text included: approving queues it for drafting.</div>
      )}
      {!opp.has_capture && (status === "proposed" || status === "approved") && (
        <div style={{ fontSize: 12, opacity: 0.8, marginTop: 4 }}>
          No posting text yet: open the posting in Firefox and send it with the Letter Writer Capture extension, or paste it. Either approves it.
        </div>
      )}
      {outcomeChips(opp.outcome).length > 0 && (
        <div style={{ marginTop: 6, fontSize: 13 }}>
          {outcomeChips(opp.outcome).map((c) => (
            <span key={c.text} title={c.title || undefined}>
              <Chip tone={c.tone}>{c.text}</Chip>
            </span>
          ))}
          {opp.document_id && <Chip>letter from this app</Chip>}
        </div>
      )}

      {skipOpen && (
        <div style={{ marginTop: 8, display: "flex", gap: 6, flexWrap: "wrap" }}>
          {SKIP_REASONS.map((reason) => (
            <button
              key={reason}
              type="button"
              disabled={busy}
              style={buttonStyle(false, busy)}
              onClick={() => {
                const prompt = DETAIL_PROMPTS[reason];
                if (prompt) {
                  setDetailReason(reason);
                  setDetailPrompt(prompt);
                  return;
                }
                setSkipOpen(false);
                onAction("skip", opp, { reason });
              }}
            >
              {reason}
            </button>
          ))}
        </div>
      )}
      {detailPrompt && (
        <div style={{ marginTop: 8, display: "flex", gap: 6, alignItems: "center", flexWrap: "wrap" }}>
          <input
            aria-label={detailPrompt}
            value={detailText}
            onChange={(e) => setDetailText(e.target.value)}
            placeholder={`${detailPrompt} (optional)`}
            style={{ fontSize: 14, padding: 6 }}
          />
          <button
            type="button"
            disabled={busy}
            style={buttonStyle(true, busy)}
            onClick={() => {
              const detail = detailText.trim();
              const reason = detailReason;
              setDetailPrompt("");
              setDetailReason(null);
              setSkipOpen(false);
              setDetailText("");
              onAction("skip", opp, { reason: detail ? `${reason} — ${detail}` : reason });
            }}
          >
            Confirm skip
          </button>
          <button
            type="button"
            disabled={busy}
            style={buttonStyle(false, busy)}
            onClick={() => {
              setDetailPrompt("");
              setDetailReason(null);
              setDetailText("");
            }}
          >
            Cancel
          </button>
        </div>
      )}
      {guideOpen && (
        <div style={{ marginTop: 8, display: "flex", flexDirection: "column", gap: 6 }}>
          <textarea
            aria-label="Incipit"
            value={incipit}
            onChange={(e) => setIncipit(e.target.value)}
            rows={3}
            placeholder="Incipit: how the letter should start (optional)"
            style={{ width: "100%", boxSizing: "border-box", fontSize: 14 }}
          />
          <textarea
            aria-label="Outline"
            value={outline}
            onChange={(e) => setOutline(e.target.value)}
            rows={5}
            placeholder="Outline: what each part of the letter says (optional)"
            style={{ width: "100%", boxSizing: "border-box", fontSize: 14 }}
          />
          <div>
            <button
              type="button"
              disabled={busy}
              style={buttonStyle(true, busy)}
              onClick={() => {
                onAction("approve", opp, { incipit, outline });
                setGuideOpen(false);
              }}
            >
              Approve with guidance
            </button>
          </div>
        </div>
      )}
      {pasteOpen && (
        <div style={{ marginTop: 8 }}>
          <textarea
            aria-label="Posting text"
            value={pasteText}
            onChange={(e) => setPasteText(e.target.value)}
            rows={6}
            placeholder="Paste the full job posting"
            style={{ width: "100%", boxSizing: "border-box", fontSize: 14 }}
          />
          <button
            type="button"
            disabled={busy || !pasteText.trim()}
            style={buttonStyle(true, busy || !pasteText.trim())}
            onClick={() => {
              onAction("capture", opp, { text: pasteText });
              setPasteOpen(false);
              setPasteText("");
            }}
          >
            Send to the desktop
          </button>
        </div>
      )}
    </div>
  );
}

/** Jobs a tab loads at a time; "Show more" loads the next ones. */
export const PAGE_SIZE = 10;

async function getJson(url) {
  const res = await fetch(url, { credentials: "include" });
  if (!res.ok) {
    const detail = await res.text();
    throw new Error(detail || `Failed to list jobs (${res.status})`);
  }
  return res.json();
}

/** Jobs per tab (`/api/opportunities/counts/`: counted in Firestore, not listed) and the jobs with a letter in progress. */
export function useOpportunityCounts() {
  // The last counts show at once; `load` refreshes them in the background.
  const [cached] = useState(() => readOpportunityCache("counts"));
  const [data, setData] = useState(cached || { counts: {}, in_progress: [] });
  const [loading, setLoading] = useState(false);
  const [loaded, setLoaded] = useState(cached !== null);
  const [error, setError] = useState(null);

  const load = useCallback(async () => {
    try {
      setLoading(true);
      setError(null);
      const body = await getJson("/api/opportunities/counts/");
      const next = { counts: body.counts || {}, in_progress: Array.isArray(body.in_progress) ? body.in_progress : [] };
      writeOpportunityCache("counts", next);
      setData(next);
    } catch (e) {
      setError(e?.message || "Failed to count jobs");
    } finally {
      setLoading(false);
      setLoaded(true);
    }
  }, []);

  useEffect(() => {
    load();
  }, [load]);

  const counts = useMemo(
    () => Object.fromEntries(TABS.map((t) => [t.key, t.statuses.reduce((n, s) => n + (data.counts[s] || 0), 0)])),
    [data]
  );
  return { counts, inProgress: data.in_progress, loading, loaded, error, load };
}

/** The newest jobs of tab `tabKey`, PAGE_SIZE at a time; `loadMore` appends the next page. */
export function useOpportunityPage(tabKey) {
  const cacheKey = `page:${tabKey}`;
  const empty = { items: [], next: null };
  const [page, setPage] = useState(() => readOpportunityCache(cacheKey) || empty);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState(null);
  // The tab on screen: a reply for a tab the user already left is dropped.
  const current = useRef(tabKey);

  const fetchPage = useCallback(
    async (after) => {
      const tab = TABS.find((t) => t.key === tabKey) || TABS[0];
      const query = new URLSearchParams({ status: tab.statuses.join(","), limit: String(PAGE_SIZE) });
      if (after) query.set("after", after);
      const body = await getJson(`/api/opportunities/?${query}`);
      return { items: Array.isArray(body.opportunities) ? body.opportunities : [], next: body.next || null };
    },
    [tabKey]
  );

  const run = useCallback(
    async (after, merge) => {
      try {
        setLoading(true);
        setError(null);
        const fetched = await fetchPage(after);
        if (current.current !== tabKey) return;
        setPage((prev) => {
          const next = merge(prev, fetched);
          writeOpportunityCache(cacheKey, next);
          return next;
        });
      } catch (e) {
        if (current.current === tabKey) setError(e?.message || "Failed to list jobs");
      } finally {
        if (current.current === tabKey) setLoading(false);
      }
    },
    [fetchPage, tabKey, cacheKey]
  );

  // A refresh goes back to the first page; "Show more" appends the next one.
  const load = useCallback(() => run(null, (_prev, fetched) => fetched), [run]);
  const loadMore = useCallback(() => {
    if (!page.next) return Promise.resolve();
    return run(page.next, (prev, fetched) => {
      const seen = new Set(prev.items.map((o) => o.id));
      return { items: [...prev.items, ...fetched.items.filter((o) => !seen.has(o.id))], next: fetched.next };
    });
  }, [run, page.next]);

  useEffect(() => {
    current.current = tabKey;
    setPage(readOpportunityCache(cacheKey) || empty);
    load();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [tabKey]);

  return { items: page.items, hasMore: Boolean(page.next), loading, error, setError, load, loadMore };
}

/** One job by id (a link to it), or null when it is gone or not the user's. */
export async function fetchOpportunity(id) {
  try {
    const body = await getJson(`/api/opportunities/${encodeURIComponent(id)}/`);
    return body.opportunity || null;
  } catch {
    return null;
  }
}

/** The stage a job list opens on: the highlighted job's, else the first with work in it. */
export function defaultStage(counts, highlighted = null) {
  if (highlighted) return tabForStatus(highlighted.status, highlighted);
  return (TABS.find((t) => !["applied", "skipped", "archived"].includes(t.key) && counts[t.key] > 0) || TABS[0]).key;
}

/** A job by hand: a link, optionally with the posting text (without it, it waits for its text). */
export function AddJobForm({ onAdded = null }) {
  const [manualUrl, setManualUrl] = useState("");
  const [manualText, setManualText] = useState("");
  const [error, setError] = useState(null);
  const [notice, setNotice] = useState(null);

  const addManual = async () => {
    if (!manualUrl.trim() && !manualText.trim()) return;
    setError(null);
    try {
      const result = await fetchWithHeartbeat("/api/opportunities/manual/", {
        method: "POST",
        body: JSON.stringify({ url: manualUrl.trim(), text: manualText.trim() }),
      });
      const payload = result?.data || result;
      setNotice(payload?.message || "Saved.");
      setManualUrl("");
      setManualText("");
      await onAdded?.();
    } catch (e) {
      setError(e?.message || "Failed to add the job");
    }
  };

  return (
    <details style={{ marginTop: 20 }}>
      <summary style={{ cursor: "pointer" }}>Add a job by hand</summary>
      <div style={{ display: "flex", flexDirection: "column", gap: 8, marginTop: 8 }}>
        <input
          aria-label="Job link"
          value={manualUrl}
          onChange={(e) => setManualUrl(e.target.value)}
          placeholder="https://…"
          style={{ fontSize: 14, padding: 6 }}
        />
        <textarea
          aria-label="Job posting text"
          value={manualText}
          onChange={(e) => setManualText(e.target.value)}
          rows={5}
          placeholder="Posting text (optional; without it the job waits for its text)"
          style={{ fontSize: 14 }}
        />
        <div>
          <button type="button" style={buttonStyle(true)} onClick={addManual}>
            Add
          </button>
        </div>
        {error && (
          <div role="alert" style={{ color: "var(--error-text, #b91c1c)" }}>
            {error}
          </div>
        )}
        {notice && <div style={{ opacity: 0.85 }}>{notice}</div>}
      </div>
    </details>
  );
}

/**
 * The jobs of one pipeline stage (`stage`), or every stage behind tabs when `stage` is not given.
 * `onOpened(sessionState, sessionId, opportunity, resumed)` runs once a job's letter is the session.
 */
export default function OpportunitiesPage({ onOpened = null, highlightId = null, stage = undefined, onHome = null }) {
  const jobCounts = useOpportunityCounts();
  const { counts } = jobCounts;
  const [notice, setNotice] = useState(null);
  const [busyId, setBusyId] = useState(null);
  const [tab, setTab] = useState(null);
  const singleStage = stage !== undefined && stage !== null;
  const activeTab = singleStage ? stage : tab || defaultStage(counts);

  const page = useOpportunityPage(activeTab);
  const { items, setError } = page;
  const loading = jobCounts.loading || page.loading;
  const error = page.error || jobCounts.error;
  const { load: loadCounts } = jobCounts;
  const { load: loadPage } = page;
  const load = useCallback(() => Promise.all([loadCounts(), loadPage()]), [loadCounts, loadPage]);

  const activeTabDef = TABS.find((t) => t.key === activeTab);
  const visible = activeTabDef ? items.filter((o) => inTab(activeTabDef, o)) : [];
  // Proposed tab: rated >3 first, unrated (no text) in the middle, rated <3 last.
  if (activeTab === "proposed") visible.sort((a, b) => proposedRank(a) - proposedRank(b));
  const stageLabel = TABS.find((t) => t.key === activeTab)?.label || "Jobs";

  // Every vendor error on the page (this tab's loaded jobs) in one banner with a counter — not one notification per error.
  // Settled jobs (applied, skipped, archived) keep their errors on the card but not in the banner.
  const vendorErrors = useMemo(() => {
    let count = 0;
    const jobs = new Set();
    for (const o of items) {
      if (SETTLED_STATUSES.has(o.status)) continue;
      const n = Object.keys(o.vendors_failed || {}).length;
      if (n > 0) {
        count += n;
        jobs.add(o.id);
      }
    }
    return { count, jobs: jobs.size };
  }, [items]);
  const [errorsDismissed, setErrorsDismissed] = useState(false);

  const onAction = async (action, opp, extra = {}) => {
    setBusyId(opp.id);
    setError(null);
    setNotice(null);
    try {
      if (action === "open" || action === "reload") {
        const result = await fetchWithHeartbeat(`/api/opportunities/${opp.id}/open/`, {
          method: "POST",
          body: JSON.stringify({ reload: action === "reload" }),
        });
        const payload = result?.data || result;
        if (typeof onOpened === "function") {
          onOpened(payload.session_state || {}, payload.session_id || null, payload.opportunity || opp, Boolean(payload.resumed));
        }
        return;
      }
      const body =
        action === "skip"
          ? { reason: extra.reason }
          : action === "capture"
            ? { text: extra.text }
            : action === "approve"
              ? { incipit: extra.incipit, outline: extra.outline }
            : action === "rate"
              ? { score: extra.score }
              : action === "reenable"
                ? { score: extra.score }
                : action === "done"
                  ? { no_letter: extra.no_letter }
                  : {};
      const result = await fetchWithHeartbeat(`/api/opportunities/${opp.id}/${action}/`, {
        method: "POST",
        body: JSON.stringify(body),
      });
      const payload = result?.data || result;
      if (payload?.message) setNotice(payload.message);
      await load();
    } catch (e) {
      setError(e?.message || `Failed to ${action} the job`);
    } finally {
      setBusyId(null);
    }
  };

  return (
    <div style={{ maxWidth: 900, width: "100%", margin: "0 auto", overflowY: "auto", minHeight: 0 }}>
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 12, marginBottom: 12, flexWrap: "wrap" }}>
        <div style={{ display: "flex", alignItems: "center", gap: 12, flexWrap: "wrap" }}>
          {typeof onHome === "function" && (
            <button type="button" onClick={onHome} style={buttonStyle(false)}>
              ← Home
            </button>
          )}
          <h2 style={{ margin: 0 }}>{singleStage ? `${stageLabel} (${counts[activeTab] || 0})` : "Jobs"}</h2>
        </div>
        <button type="button" onClick={load} disabled={loading} style={buttonStyle(true, loading)}>
          {loading ? "Refreshing…" : "Refresh"}
        </button>
      </div>

      {vendorErrors.count > 0 && !errorsDismissed && (
        <div
          role="alert"
          data-testid="vendor-error-banner"
          style={{
            marginBottom: 10,
            padding: "10px 12px",
            background: "var(--error-bg, #fef2f2)",
            border: "1px solid var(--error-border, #fecaca)",
            borderRadius: 6,
            color: "var(--error-text, #b91c1c)",
            fontSize: 13,
            display: "flex",
            justifyContent: "space-between",
            gap: 12,
            alignItems: "flex-start",
          }}
        >
          <span>
            {vendorErrors.count} vendor {vendorErrors.count === 1 ? "error" : "errors"} across {vendorErrors.jobs}{" "}
            {vendorErrors.jobs === 1 ? "job" : "jobs"} — the desktop tried another vendor for each; details on the cards below.
          </span>
          <button
            type="button"
            onClick={() => setErrorsDismissed(true)}
            aria-label="Dismiss vendor error summary"
            style={{ flexShrink: 0, border: "none", background: "transparent", color: "inherit", cursor: "pointer", fontSize: 16, lineHeight: 1 }}
          >
            ×
          </button>
        </div>
      )}

      {!singleStage && (
        <>
          <div role="tablist" style={{ display: "flex", gap: 6, flexWrap: "wrap", marginBottom: 6 }}>
            {TABS.map((t) => {
              const active = activeTab === t.key;
              return (
                <button
                  key={t.key}
                  role="tab"
                  type="button"
                  data-category={TAB_CATEGORY[t.key]?.kind || "parked"}
                  aria-selected={active}
                  title={TAB_CATEGORY[t.key]?.hint}
                  onClick={() => setTab(t.key)}
                  style={{
                    ...tabStyle(t, active, counts[t.key] || 0),
                    fontWeight: active ? 600 : 400,
                  }}
                >
                  {t.label} ({counts[t.key] || 0})
                </button>
              );
            })}
          </div>
          <div style={{ display: "flex", gap: 14, flexWrap: "wrap", marginBottom: 12, fontSize: 12, opacity: 0.75 }}>
            <span>
              <span style={{ display: "inline-block", width: 9, height: 9, borderRadius: 2, backgroundColor: "#dc2626", marginRight: 5 }} />
              needs your action
            </span>
            <span>
              <span style={{ display: "inline-block", width: 9, height: 9, borderRadius: 2, backgroundColor: "#16a34a", marginRight: 5 }} />
              the desktop proceeds on its own
            </span>
            <span>neutral: parked, nothing happens</span>
          </div>
        </>
      )}

      {error && (
        <div role="alert" style={{ marginBottom: 10, color: "var(--error-text, #b91c1c)" }}>
          {error}
        </div>
      )}
      {notice && <div style={{ marginBottom: 10, opacity: 0.85 }}>{notice}</div>}

      {visible.length === 0 && !loading && <div style={{ opacity: 0.7, padding: "12px 0" }}>Nothing here.</div>}
      {activeTab === "ready"
        ? READY_SECTIONS.map((section) => {
            const sectionItems = visible.filter((o) => section.match(o));
            return (
              <section key={section.key} data-testid={`ready-section-${section.key}`} style={{ marginBottom: 4 }}>
                <h3 style={{ margin: "0 0 8px", fontSize: 15, fontWeight: 600 }}>
                  {section.label} ({sectionItems.length})
                </h3>
                {sectionItems.map((opp) => (
                  <OpportunityCard key={opp.id} opp={opp} highlighted={opp.id === highlightId} busy={busyId === opp.id} onAction={onAction} />
                ))}
              </section>
            );
          })
        : visible.map((opp) => (
            <OpportunityCard key={opp.id} opp={opp} highlighted={opp.id === highlightId} busy={busyId === opp.id} onAction={onAction} />
          ))}

      {page.hasMore && (
        <button type="button" onClick={page.loadMore} disabled={loading} style={{ ...buttonStyle(false, loading), marginBottom: 12 }}>
          Show more
        </button>
      )}

      {(!singleStage || activeTab === "proposed" || activeTab === "waiting") && <AddJobForm onAdded={load} />}
    </div>
  );
}
