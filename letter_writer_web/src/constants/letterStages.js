/**
 * Letter stages (sections) a generated paragraph can belong to, plus the applicant's
 * past-employer names used for duplicate-mention warnings. Mirrors
 * letter_writer/letter_tagging.py on the backend (the LLM tags each paragraph with these).
 */

export const LETTER_STAGES = [
  "INTRO",
  "YOU_ARE_GREAT",
  "I_AM_GREAT",
  "WE_ARE_GREAT_TOGETHER",
  "CALL_TO_ACTION",
  "OUTRO",
];

export const STAGE_LABELS = {
  INTRO: "Intro",
  YOU_ARE_GREAT: "You are great",
  I_AM_GREAT: "I am great",
  WE_ARE_GREAT_TOGETHER: "We are great together",
  CALL_TO_ACTION: "Call to action",
  OUTRO: "Outro",
};

const STAGE_ALIASES = {
  intro: "INTRO",
  introduction: "INTRO",
  opening: "INTRO",
  "you are great": "YOU_ARE_GREAT",
  you_are_great: "YOU_ARE_GREAT",
  youaregreat: "YOU_ARE_GREAT",
  "your company": "YOU_ARE_GREAT",
  "i am great": "I_AM_GREAT",
  i_am_great: "I_AM_GREAT",
  iamgreat: "I_AM_GREAT",
  "my strengths": "I_AM_GREAT",
  "we are great together": "WE_ARE_GREAT_TOGETHER",
  we_are_great_together: "WE_ARE_GREAT_TOGETHER",
  wearegreattogether: "WE_ARE_GREAT_TOGETHER",
  fit: "WE_ARE_GREAT_TOGETHER",
  "call to action": "CALL_TO_ACTION",
  call_to_action: "CALL_TO_ACTION",
  calltoaction: "CALL_TO_ACTION",
  cta: "CALL_TO_ACTION",
  "next steps": "CALL_TO_ACTION",
  outro: "OUTRO",
  closing: "OUTRO",
  "sign off": "OUTRO",
  "sign-off": "OUTRO",
};

/** Past employers named in the applicant's CV; mentioning one twice in a letter warns. */
export const KNOWN_COMPANY_NAMES = [
  "Randstad",
  "Hoshii",
  "DeepImpact",
  "DoubleCloud",
  "Firebolt",
  "F-Trust",
  "Google",
  "Ascent",
  "Rulex",
];

/** Map a free-form stage label to a canonical LETTER_STAGES entry (or null). */
export function normalizeStage(value) {
  const key = (value ?? "")
    .toString()
    .trim()
    .toLowerCase()
    .replace(/[-_]+/g, " ")
    .replace(/\s+/g, " ");
  if (!key) return null;
  const upper = key.toUpperCase();
  if (LETTER_STAGES.includes(upper)) return upper;
  return STAGE_ALIASES[key] || null;
}

/** Canonical position of a stage for sorting; unknown/untagged stages go last. */
export function stageIndex(stage) {
  const idx = LETTER_STAGES.indexOf(stage);
  return idx === -1 ? LETTER_STAGES.length : idx;
}

export function stageLabel(stage) {
  if (!stage) return "Other";
  return STAGE_LABELS[stage] || stage;
}
