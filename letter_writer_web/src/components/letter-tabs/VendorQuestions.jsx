import React from "react";
import { resolveQuoteSpan } from "../../utils/resolveQuoteSpan";

/**
 * The open questions a vendor's draft asks the user (INPUT_NEEDED feedback), shown in the letter
 * assembly. A question whose quote/matched_text is found in a displayed paragraph is anchored to
 * that paragraph (like the interactive flow's draft notes); the rest are whole-letter questions
 * in a collapsed-by-default section at the bottom of the vendor column, under the feedback.
 */

/** Split questions into those anchored to a paragraph and whole-letter ones. */
export function splitQuestionsByParagraph(paragraphs, questions) {
  const byParagraph = new Map();
  const whole = [];
  for (const q of questions || []) {
    const target = (paragraphs || []).find((p) => p && resolveQuoteSpan(p.text, q.quote, q.matched_text));
    if (target) {
      const list = byParagraph.get(target.id) || [];
      list.push(q);
      byParagraph.set(target.id, list);
    } else {
      whole.push(q);
    }
  }
  return { byParagraph, whole };
}

function QuestionItem({ q }) {
  return (
    <li style={{ marginBottom: 6 }}>
      {q.category && <span style={{ fontSize: 11, opacity: 0.7, marginRight: 6 }}>{q.category}</span>}
      <span>{q.user_instructions || q.observation || "—"}</span>
      {q.user_instructions && q.observation && <div style={{ opacity: 0.8 }}>{q.observation}</div>}
      {q.quote && (
        <div style={{ opacity: 0.75, fontStyle: "italic", marginTop: 2 }}>
          “{q.quote}”
        </div>
      )}
    </li>
  );
}

const noteStyle = {
  margin: "2px 0 6px",
  padding: "6px 8px",
  border: "1px solid var(--warning-border, #d97706)",
  borderLeftWidth: 3,
  background: "var(--warning-bg, #fffbeb)",
  color: "var(--text-color)",
  borderRadius: 4,
  fontSize: 12,
};

/** Questions anchored to one paragraph, rendered right under it. */
export function ParagraphQuestions({ questions }) {
  if (!questions || questions.length === 0) return null;
  return (
    <div data-testid="paragraph-questions" style={noteStyle}>
      <strong style={{ fontSize: 12 }}>Question{questions.length === 1 ? "" : "s"} for you</strong>
      <ul style={{ margin: "4px 0 0", paddingLeft: 16 }}>
        {questions.map((q) => (
          <QuestionItem key={q.id} q={q} />
        ))}
      </ul>
    </div>
  );
}

/** Whole-letter questions at the bottom of the vendor column, collapsed by default. */
export function VendorQuestionsSection({ questions }) {
  if (!questions || questions.length === 0) return null;
  return (
    <details
      data-testid="vendor-questions"
      style={{
        borderTop: "1px solid var(--border-color)",
        padding: "6px 12px",
        fontSize: 13,
        background: "var(--panel-bg)",
        color: "var(--text-color)",
        flexShrink: 0,
      }}
    >
      <summary style={{ cursor: "pointer", fontWeight: 600 }}>
        {questions.length} question{questions.length === 1 ? "" : "s"} for you
      </summary>
      <ul style={{ margin: "6px 0 2px", paddingLeft: 18 }}>
        {questions.map((q) => (
          <QuestionItem key={q.id} q={q} />
        ))}
      </ul>
    </details>
  );
}
