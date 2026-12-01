import { v4 as uuidv4 } from "uuid";

/**
 * Force-split a blank-line block that has no line break of its own (models
 * sometimes return the whole letter as one single line) into groups of `size`
 * sentences. Blocks with a line break, or with at most `size` sentences, are
 * returned unchanged.
 */
export function forceSplitSentences(block, size = 5) {
  const text = (block || "").trim();
  if (!text) return [];
  if (text.includes("\n")) return [text];
  const sentences = text.split(/(?<=[.!?])\s+/).filter((s) => s.trim());
  if (sentences.length <= size) return [text];
  const groups = [];
  for (let i = 0; i < sentences.length; i += size) {
    const group = sentences.slice(i, i + size).join(" ").trim();
    if (group) groups.push(group);
  }
  return groups;
}

export function splitIntoParagraphs(text, vendor) {
  if (!text) return [];
  // Split on blank lines (two or more line breaks with optional spaces),
  // then force-split line-break-free blocks every 5 sentences
  const rawParas = text.trim().split(/\n\s*\n/);
  return rawParas
    .flatMap((t) => forceSplitSentences(t))
    .map((t) => ({
      id: uuidv4(),
      vendor,
      text: t,
    }));
} 
