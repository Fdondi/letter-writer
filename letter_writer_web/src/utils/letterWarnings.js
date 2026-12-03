/**
 * Structured letter analysis: which key competences each paragraph addresses and which
 * past-employer companies it mentions, plus duplicate warnings.
 *
 * When the LLM tagged the paragraph (stage/companies/competences present) the tags are
 * authoritative for competences; company mentions fall back to (and are cross-checked
 * with) a word-boundary text match against KNOWN_COMPANY_NAMES. Untagged paragraphs
 * (user-typed, legacy) use the crude text match for both.
 *
 * Warnings: a key competence addressed in more than one paragraph, or a company
 * mentioned more than once. A competence/company never mentioned is NOT a warning —
 * not all of them must appear in the letter.
 */
import { KNOWN_COMPANY_NAMES, stageIndex, stageLabel } from "../constants/letterStages";

const norm = (s) => (s ?? "").toString().trim().toLowerCase().replace(/\s+/g, " ");

function escapeRegExp(s) {
  return s.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}

/** Case-insensitive whole-word occurrences of `name` in `text`. */
export function countWordOccurrences(text, name) {
  if (!text || !name) return 0;
  try {
    const re = new RegExp(`(?<![a-zA-Z0-9])(${escapeRegExp(name)})(?![a-zA-Z0-9])`, "gi");
    return (text.match(re) || []).length;
  } catch {
    return 0;
  }
}

/**
 * Analyze paragraphs -> { competenceCounts, companyCounts, warnings }.
 * competenceCounts: { requirement: { count, paragraphIds } }
 * companyCounts:    { company: { count, paragraphIds } }
 * warnings:         [{ type: "competence_twice" | "company_twice", key, count, paragraphIds }]
 */
export function analyzeParagraphs(paragraphs, requirements = [], companyNames = KNOWN_COMPANY_NAMES) {
  const competenceCounts = {};
  (Array.isArray(requirements) ? requirements : []).forEach((req) => {
    const t = (req ?? "").trim();
    if (t) competenceCounts[t] = { count: 0, paragraphIds: [] };
  });
  const companyCounts = {};
  (Array.isArray(companyNames) ? companyNames : []).forEach((name) => {
    const t = (name ?? "").trim();
    if (t) companyCounts[t] = { count: 0, paragraphIds: [] };
  });

  (Array.isArray(paragraphs) ? paragraphs : []).forEach((p) => {
    if (!p) return;
    const pid = p.id || null;
    const structuredComp = Array.isArray(p.competences) ? p.competences.map(norm) : null;
    Object.keys(competenceCounts).forEach((req) => {
      const hit = structuredComp ? structuredComp.includes(norm(req)) : countWordOccurrences(p.text || "", req) > 0;
      if (hit) {
        competenceCounts[req].count += 1;
        if (pid) competenceCounts[req].paragraphIds.push(pid);
      }
    });
    const structuredCo = Array.isArray(p.companies) ? p.companies.map(norm) : null;
    Object.keys(companyCounts).forEach((name) => {
      const textN = countWordOccurrences(p.text || "", name);
      const tagN = structuredCo && structuredCo.includes(norm(name)) ? 1 : 0;
      const n = Math.max(textN, tagN);
      if (n > 0) {
        companyCounts[name].count += n;
        if (pid) companyCounts[name].paragraphIds.push(pid);
      }
    });
  });

  const warnings = [];
  Object.entries(competenceCounts).forEach(([req, v]) => {
    if (v.count > 1) warnings.push({ type: "competence_twice", key: req, count: v.count, paragraphIds: v.paragraphIds });
  });
  Object.entries(companyCounts).forEach(([name, v]) => {
    if (v.count > 1) warnings.push({ type: "company_twice", key: name, count: v.count, paragraphIds: v.paragraphIds });
  });
  return { competenceCounts, companyCounts, warnings };
}

/** Flat { requirement: count } map, the shape existing competenceCounts consumers expect. */
export function competenceCountsMap(analysis) {
  const out = {};
  Object.entries(analysis?.competenceCounts || {}).forEach(([k, v]) => {
    out[k] = v.count;
  });
  return out;
}

/** Group paragraphs into section rows by stage, in canonical order; untagged last. */
export function groupParagraphsByStage(paragraphs) {
  const groups = new Map();
  (Array.isArray(paragraphs) ? paragraphs : []).forEach((p, index) => {
    const stage = p?.stage || null;
    if (!groups.has(stage)) groups.set(stage, []);
    groups.get(stage).push({ paragraph: p, index });
  });
  return [...groups.entries()]
    .sort((a, b) => stageIndex(a[0]) - stageIndex(b[0]))
    .map(([stage, items]) => ({ stage, label: stageLabel(stage), items }));
}

/** Human-readable warning lines, e.g. "Google mentioned 2 times" / "Python addressed in 2 paragraphs". */
export function warningText(w) {
  if (w.type === "company_twice") return `${w.key} mentioned ${w.count} times`;
  if (w.type === "competence_twice") return `${w.key} addressed in ${w.count} paragraphs`;
  return `${w.key} (${w.count})`;
}
