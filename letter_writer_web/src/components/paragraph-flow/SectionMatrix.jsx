import React from "react";
import ParagraphOptionCard from "./ParagraphOptionCard";
import { feedbackTopicLabel, vendorNoteColor } from "../../constants/feedbackTopics";
import { LETTER_STAGES, stageLabel } from "../../constants/letterStages";
import { analyzeParagraphs, warningText } from "../../utils/letterWarnings";
import { baseParagraphs, isStrongNote, PARAGRAPH_FEEDBACK_TOPICS } from "../../utils/paragraphFlow";

/**
 * Cross-vendor section matrix: one column per draft (vendor), one row per letter stage,
 * so the same section lines up across vendors by meaning. Each cell holds that vendor's
 * paragraph option(s) for the stage (regenerated variants nested under their root).
 * Paragraphs keep all card actions and can still be dragged into the final letter,
 * where they can be moved to any row.
 */
export default function SectionMatrix({
  drafts,
  vendorColors = {},
  usedIds,
  vendors,
  regeneratingIds,
  requirements = [],
  onRetryDraft,
  onDismissDraft,
  onUse,
  onDiscard,
  onRestore,
  onRegenerate,
  onRetryFeedback,
}) {
  // Stage rows in canonical order; an "Other" row appears only when untagged paragraphs exist.
  const rows = React.useMemo(() => {
    const hasOther = drafts.some((d) => d.status === "ready" && baseParagraphs(d).some((p) => !p.stage));
    const out = LETTER_STAGES.map((stage) => ({ stage, label: stageLabel(stage) }));
    if (hasOther) out.push({ stage: null, label: stageLabel(null) });
    return out;
  }, [drafts]);

  // Per-draft duplicate warnings (company mentioned twice / competence addressed twice).
  const perDraftWarnings = React.useMemo(() => {
    const map = {};
    for (const d of drafts) {
      if (d.status !== "ready") continue;
      map[d.id] = analyzeParagraphs(baseParagraphs(d), requirements).warnings;
    }
    return map;
  }, [drafts, requirements]);

  const card = (draft, paragraph) => (
    <ParagraphOptionCard
      key={paragraph.id}
      paragraph={paragraph}
      vendor={draft.vendor}
      color={vendorColors[draft.vendor]}
      used={usedIds.has(paragraph.id)}
      vendors={vendors}
      regenerating={regeneratingIds.has(paragraph.id)}
      onUse={() => onUse(draft, paragraph)}
      onDiscard={() => onDiscard(draft, paragraph)}
      onRestore={() => onRestore(draft, paragraph)}
      onRegenerate={(opts) => onRegenerate(draft, paragraph, opts)}
      onRetryFeedback={(topics) => onRetryFeedback(draft, paragraph, topics)}
    />
  );

  const columns = Math.max(drafts.length, 1);

  return (
    <div
      data-testid="section-matrix"
      style={{
        display: "grid",
        gridTemplateColumns: `minmax(110px, 150px) repeat(${columns}, minmax(230px, 1fr))`,
        gap: 8,
        alignItems: "start",
        minHeight: 0,
      }}
    >
      <div style={{ fontSize: 11, color: "var(--secondary-text-color)", alignSelf: "end", paddingBottom: 6 }}>
        section ↓ / vendor →
      </div>
      {drafts.map((d) => (
        <div
          key={d.id}
          data-testid={`matrix-col-${d.vendor}`}
          style={{
            padding: "6px 10px",
            background: vendorColors[d.vendor] || "var(--header-bg)",
            borderRadius: 6,
            color: "var(--text-color)",
          }}
        >
          <div style={{ display: "flex", alignItems: "baseline", gap: 8, flexWrap: "wrap" }}>
            <strong style={{ textTransform: "capitalize" }}>{d.vendor}</strong>
            {d.model && <span style={{ fontSize: 11, opacity: 0.85 }}>{d.model}</span>}
            {d.kind === "continuation" && (
              <span style={{ fontSize: 11, opacity: 0.85 }}>
                {d.letterComplete ? "next paragraph · says the letter is complete" : "next paragraph"}
              </span>
            )}
          </div>
          {(perDraftWarnings[d.id] || []).length > 0 && (
            <div
              data-testid={`matrix-warnings-${d.vendor}`}
              style={{
                marginTop: 4,
                padding: "4px 8px",
                border: "1px solid var(--warning-border, #d97706)",
                background: "var(--warning-bg, #fffbeb)",
                color: "var(--text-color)",
                borderRadius: 4,
                fontSize: 12,
              }}
            >
              {(perDraftWarnings[d.id] || []).map((w, i) => (
                <div key={`${w.type}-${w.key}-${i}`}>Warning: {warningText(w)}</div>
              ))}
            </div>
          )}
        </div>
      ))}

      {drafts.length === 0 && (
        <>
          <div />
          <div style={{ fontSize: 12, color: "var(--secondary-text-color)", padding: 8 }}>
            Pick paragraphs into the letter, then use <strong>Generate another</strong>: a vendor not used yet
            writes the next paragraph after what you picked.
          </div>
        </>
      )}

      {rows.map((row) => (
        <React.Fragment key={row.stage ?? "other"}>
          <div
            data-testid="stage-row"
            style={{
              fontSize: 11,
              fontWeight: 700,
              textTransform: "uppercase",
              letterSpacing: 0.4,
              color: "var(--secondary-text-color)",
              borderBottom: "1px solid var(--border-color)",
              paddingTop: 6,
            }}
          >
            {row.label}
          </div>
          {drafts.map((d) => (
            <div
              key={d.id}
              data-testid={`cell-${row.stage ?? "other"}-${d.id}`}
              style={{ minWidth: 0, display: "flex", flexDirection: "column", gap: 8 }}
            >
              {d.status === "ready" &&
                baseParagraphs(d)
                  .filter((p) => (p.stage || null) === row.stage)
                  .map((p) => (
                    <React.Fragment key={p.id}>
                      {card(d, p)}
                      {d.paragraphs
                        .filter((v) => v.parentId === p.id)
                        .map((v) => (
                          <div key={v.id} style={{ marginLeft: 12 }}>
                            {card(d, v)}
                          </div>
                        ))}
                    </React.Fragment>
                  ))}
            </div>
          ))}
        </React.Fragment>
      ))}

      {drafts
        .filter((d) => d.status === "loading")
        .map((d) => (
          <div
            key={`loading-${d.id}`}
            style={{ gridColumn: "1 / -1", fontSize: 12, color: "var(--secondary-text-color)", padding: 8 }}
          >
            {d.kind === "letter" ? `Writing a draft… (${d.vendor})` : `Writing the next paragraph… (${d.vendor})`}
          </div>
        ))}
      {drafts
        .filter((d) => d.status === "error")
        .map((d) => (
          <div
            key={`error-${d.id}`}
            style={{
              gridColumn: "1 / -1",
              fontSize: 12,
              color: "var(--error-text)",
              padding: 8,
              border: "1px solid var(--warning-border)",
              borderRadius: 4,
              background: "var(--warning-bg)",
            }}
          >
            {d.vendor}: {d.error || "Failed"}
            <div style={{ display: "flex", gap: 6, marginTop: 6 }}>
              <button type="button" onClick={() => onRetryDraft?.(d)}>
                Retry
              </button>
              <button type="button" onClick={() => onDismissDraft?.(d)}>
                Dismiss
              </button>
            </div>
          </div>
        ))}
      {drafts
        .filter((d) => d.status === "ready")
        .map((d) => (
          <div key={`notes-${d.id}`} style={{ gridColumn: "1 / -1" }}>
            <WholeLetterNotes draft={d} />
          </div>
        ))}
    </div>
  );
}

function WholeLetterNotes({ draft }) {
  const rows = [];
  for (const topic of PARAGRAPH_FEEDBACK_TOPICS) {
    for (const it of draft.wholeLetterNotes?.[topic] || []) rows.push({ ...it, topic });
  }
  if (rows.length === 0) return null;
  const strong = rows.filter(isStrongNote).length;
  return (
    <details
      style={{
        fontSize: 12,
        border: "1px solid var(--border-color)",
        borderRadius: 4,
        padding: "4px 8px",
        background: "var(--card-bg)",
      }}
    >
      <summary style={{ cursor: "pointer" }}>
        Notes on the whole {draft.kind === "letter" ? "letter" : "paragraph"} ({draft.vendor}, {rows.length}
        {strong ? `, ${strong} to consider` : ""})
      </summary>
      <ul style={{ margin: "4px 0 0", paddingLeft: 16 }}>
        {rows.map((it) => (
          <li key={it.id} style={{ opacity: isStrongNote(it) ? 1 : 0.55, marginBottom: 2 }}>
            <strong style={{ color: vendorNoteColor(it.topic) }}>{feedbackTopicLabel(it.topic)}:</strong>{" "}
            {it.observation}
          </li>
        ))}
      </ul>
    </details>
  );
}
